#!/usr/bin/env python3
"""
Kronos RU 天然橡胶加权合约（KQ.i@SHFE.ru）1H 高精度单周期推演 + Gemini 研判引擎
核心配置：
1. 标的：上期所天然橡胶加权指数合约（KQ.i@SHFE.ru，持仓量加权，避免换月跳空）
2. 单周期聚焦 1H：拉取 400 根已收盘 1H K 线作为 Kronos-base (102.3M) 上下文窗口
3. 高密度蒙特卡洛采样：20 路独立采样（分批并行推理），输出未来 16 根 1H 预测分布（P25/P50/P75）
4. 接入 Gemini（默认 gemini-3.5-flash-lite，自动回退 gemini-helium）专业研判
5. 严格程序级风控护栏（RU 5元/吨跳动取整、止损止盈几何校验、盈亏比核验、~280字精简战报）
"""

import argparse
import gc
import json
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv

SHANGHAI_TZ = timezone(timedelta(hours=8))
RU_DEFAULT_SYMBOL = "KQ.i@SHFE.ru"
TICK_SIZE = 5.0  # 上期所天然橡胶最小变动价位：5 元/吨

LLM_SYSTEM_PROMPT = """你是一位实战派上期所天然橡胶（RU 加权合约 KQ.i@SHFE.ru）1H 交易决策专家。
你会收到两类数据：
1) 1H 周期量化指标（均线、Donchian 通道、量比、持仓量变化、MACD、RSI、ATR 与关键支撑阻力位）；
2) Kronos-base（回看 400 根 1H K 线、20 路蒙特卡洛采样）对未来 16 根 1H K 线的路径轨迹与 P25/P50/P75 分布。

你的任务：在内部自行完成综合研判，**绝对不要输出任何分析推理过程**，只直接交付清晰、果断、精简扼要的**最终结论与交易思路**。

核心决策规则（必须严格遵守，杜绝含糊与自相矛盾）：
1. 必须先在 `stance` 中给出唯一且明确的操作定性（四选一）：
   - `LONG`（做多）：多头结构或回踩企稳看涨占优，**只做多、不做空**。
   - `SHORT`（做空）：空头结构或冲高回落看跌占优，**只做空、不做多**。
   - `BOTH`（多空均可）：明确区间震荡，上下沿边界清晰，**适合高抛低吸（低多 + 高空都能做）**。
   - `FLAT`（空仓观望）：方向彻底混乱或当前无盈亏比空间，**不开仓，只等关键位突破**。
2. 禁止“又要观望又要做多又要做空”的混乱表述：
   - 若 `stance="LONG"`：`trading_plan` 只写做多思路（进场区间、止损、目标 T1/T2），禁止顺带写反手做空。
   - 若 `stance="SHORT"`：`trading_plan` 只写做空思路（进场区间、止损、目标 T1/T2），禁止顺带写反手做多。
   - 若 `stance="BOTH"`：`trading_plan` 必须分行清晰写出「低多：进场/止损/目标」与「高空：进场/止损/目标」。
   - 若 `stance="FLAT"`：`trading_plan` 只写明确不开仓以及向上突破/向下跌破的触发观察位，entry/stop_loss/tp1/tp2 填 0。
3. 风格硬性要求（极简结果导向，不限字数但不准废话）：
   - **严禁复述指标数值与分析过程**（禁止写“因为量比2.16、均线多头排列、MACD红柱、AI与指标存在分歧”这类过程说明）。
   - `trend_outlook`：1~2 句直接说清未来 16 小时具体怎么走（如先抑后扬/冲高回落/区间震荡、关键转折区与目标区间）。
   - `trading_plan`：用短句分点换行（如 `• 进场：...` / `• 止损：...` / `• 目标：...`），让人 3 秒看懂怎么下单。
4. 价格与几何纪律：
   - 所有非 0 价格必须是 5 的整数倍（RU 最小变动价位 5 元/吨）。
   - 做多参数满足 `stop_loss < entry_low <= entry_high < tp1 <= tp2`；做空参数满足 `stop_loss > entry_high >= entry_low > tp1 >= tp2`；主策略盈亏比尽量 >= 1.5。

严格只输出符合指定 Schema 的 JSON 对象，不要输出 Markdown 或额外文字。"""

LLM_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "stance": {
            "type": "string",
            "enum": ["LONG", "SHORT", "BOTH", "FLAT"],
            "description": "唯一操作定性：LONG=做多，SHORT=做空，BOTH=多空均可(高抛低吸)，FLAT=空仓观望",
        },
        "confidence": {"type": "integer", "description": "0-95 综合置信度"},
        "trend_outlook": {
            "type": "string",
            "description": "1-2句直给未来16H具体走势与节奏结论（不写指标分析过程）",
        },
        "trading_plan": {
            "type": "string",
            "description": "分点换行的精简交易思路结果（只给可执行结论，不写推理过程）",
        },
        "entry_low": {"type": "number", "description": "主策略入场下沿（5的倍数；FLAT填0）"},
        "entry_high": {"type": "number", "description": "主策略入场上沿（5的倍数；FLAT填0）"},
        "stop_loss": {"type": "number", "description": "主策略止损价（5的倍数；FLAT填0）"},
        "tp1": {"type": "number", "description": "主策略第一止盈位（5的倍数；FLAT填0）"},
        "tp2": {"type": "number", "description": "主策略第二止盈位（5的倍数；FLAT填0）"},
        "r1": {"type": "number", "description": "第一阻力位（5的倍数）"},
        "r2": {"type": "number", "description": "第二阻力位（5的倍数）"},
        "s1": {"type": "number", "description": "第一支撑位（5的倍数）"},
        "s2": {"type": "number", "description": "第二支撑位（5的倍数）"},
        "risk_note": {"type": "string", "description": "一句最简风控执行纪律（不写分析过程）"},
    },
    "required": [
        "stance",
        "confidence",
        "trend_outlook",
        "trading_plan",
        "entry_low",
        "entry_high",
        "stop_loss",
        "tp1",
        "tp2",
        "r1",
        "r2",
        "s1",
        "s2",
        "risk_note",
    ],
}


def round_tick(price: float) -> float:
    """按 RU 最小变动价位 5 元/吨取整。"""
    if price is None or math.isnan(price) or math.isinf(price):
        return 0.0
    return float(round(price / TICK_SIZE) * TICK_SIZE)


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def generate_mock_data(bars_1h: int = 400) -> Tuple[str, pd.DataFrame]:
    """生成高仿真 RU 加权合约 1H 测试数据，用于 --mock 离线联调。"""
    rng = np.random.default_rng(42)
    n = max(120, bars_1h)
    base_time = now_shanghai().replace(minute=0, second=0, microsecond=0) - timedelta(hours=n)
    times = [base_time + timedelta(hours=i) for i in range(n)]
    prices = [18600.0]
    sigma = 35.0
    for i in range(1, n):
        drift = 18.0 if i > n - 14 else 1.2
        prices.append(max(14000.0, round_tick(prices[-1] + drift + rng.normal(0, sigma))))
    opens = [prices[0]] + prices[:-1]
    closes = prices
    highs = [round_tick(max(o, c) + abs(rng.normal(sigma * 0.7, sigma * 0.4))) for o, c in zip(opens, closes)]
    lows = [round_tick(min(o, c) - abs(rng.normal(sigma * 0.7, sigma * 0.4))) for o, c in zip(opens, closes)]
    vol_base = 18000
    vols = [int(max(500, rng.normal(vol_base, vol_base * 0.25))) for _ in range(n)]
    vols[-1] = int(np.mean(vols[-21:-1]) * 1.65)
    ois = [int(168000 + i * 20 + rng.normal(0, 350)) for i in range(n)]
    ois[-1] = ois[-2] + 2800
    df_1h = pd.DataFrame(
        {
            "timestamps": pd.to_datetime([t.replace(tzinfo=None) for t in times]),
            "open": opens,
            "high": highs,
            "low": lows,
            "close": closes,
            "volume": vols,
            "close_oi": ois,
        }
    )
    return RU_DEFAULT_SYMBOL, df_1h


def fetch_ru_from_tqsdk(
    tq_user: str,
    tq_pass: str,
    mode: str,
    symbol: str = RU_DEFAULT_SYMBOL,
    bars_1h: int = 400,
) -> Tuple[str, pd.DataFrame]:
    """通过天勤 TqSdk 免费账号拉取 RU 加权合约（KQ.i@SHFE.ru）1H K 线并释放连接。"""
    from tqsdk import TqApi, TqAuth

    # 多拉 2 根用于盘中剔除未收盘 K 线后仍精确保留 bars_1h 根
    fetch_len = max(120, bars_1h + 2)
    need_underlying = symbol.startswith("KQ.m@")

    api = TqApi(auth=TqAuth(tq_user, tq_pass))
    try:
        quote = api.get_quote(symbol) if need_underlying else None
        klines_1h = api.get_kline_serial(symbol, 3600, data_length=fetch_len)

        deadline = time.time() + 25.0
        while time.time() < deadline:
            api.wait_update(deadline=deadline)
            ok_1h = (klines_1h["datetime"] > 0).sum() >= bars_1h
            ok_sym = (not need_underlying) or bool(quote and quote.underlying_symbol)
            if ok_1h and ok_sym:
                break

        contract_name = (quote.underlying_symbol if (need_underlying and quote and quote.underlying_symbol) else symbol)
        raw_1h = klines_1h.copy()
    finally:
        api.close()
        gc.collect()

    df_1h = raw_1h[(raw_1h["datetime"] > 0) & raw_1h["close"].notna()].copy()
    ts = (
        pd.to_datetime(df_1h["datetime"], unit="ns", utc=True)
        .dt.tz_convert("Asia/Shanghai")
        .dt.tz_localize(None)
    )
    df_1h = pd.DataFrame(
        {
            "timestamps": ts,
            "open": df_1h["open"].astype(float),
            "high": df_1h["high"].astype(float),
            "low": df_1h["low"].astype(float),
            "close": df_1h["close"].astype(float),
            "volume": df_1h["volume"].astype(float),
            "close_oi": df_1h["close_oi"].astype(float),
        }
    ).reset_index(drop=True)

    # 盘中巡检时剔除刚开盘未走完的 1H K 线，避免信号重绘
    if mode == "intraday" and len(df_1h) > 40:
        now_cn = now_shanghai()
        last_ts = df_1h["timestamps"].iloc[-1].to_pydatetime().replace(tzinfo=SHANGHAI_TZ)
        if 0 <= (now_cn - last_ts).total_seconds() / 60.0 < 45:
            df_1h = df_1h.iloc[:-1].reset_index(drop=True)

    # 精确截取最新 bars_1h (400) 根 1H K 线
    if len(df_1h) > bars_1h:
        df_1h = df_1h.tail(bars_1h).reset_index(drop=True)

    return contract_name, df_1h


def analyze_single_timeframe(df: pd.DataFrame, tf_name: str) -> Dict[str, Any]:
    """计算单个周期的完整右侧技术指标与量仓配合状态。"""
    close = df["close"]
    high = df["high"]
    low = df["low"]
    vol = df["volume"]
    oi = df["close_oi"]

    dc_high_20 = high.shift(1).rolling(20).max()
    dc_low_20 = low.shift(1).rolling(20).min()
    dc_mid_20 = (dc_high_20 + dc_low_20) / 2.0

    ema20 = close.ewm(span=20, adjust=False).mean()
    ema60 = close.ewm(span=60, adjust=False).mean()

    vol_ma20 = vol.shift(1).rolling(20).mean()
    vol_ratio = (vol / vol_ma20.replace(0, np.nan)).fillna(1.0)

    oi_delta_1 = oi - oi.shift(1)
    oi_pct_5 = ((oi / oi.shift(5).replace(0, np.nan)) - 1.0) * 100.0
    price_delta_1 = close - close.shift(1)

    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_hist = 2.0 * (dif - dea)

    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_14 = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)
    atr_14 = tr.rolling(14).mean().bfill()

    last_close = float(close.iloc[-1])
    last_dc_h = float(dc_high_20.iloc[-1])
    last_dc_l = float(dc_low_20.iloc[-1])
    last_dc_m = float(dc_mid_20.iloc[-1])
    last_ema20 = float(ema20.iloc[-1])
    last_ema60 = float(ema60.iloc[-1])
    last_vol_ratio = float(vol_ratio.iloc[-1])
    last_oi_delta = float(oi_delta_1.iloc[-1]) if pd.notna(oi_delta_1.iloc[-1]) else 0.0
    last_oi_pct5 = float(oi_pct_5.iloc[-1]) if pd.notna(oi_pct_5.iloc[-1]) else 0.0
    last_p_delta = float(price_delta_1.iloc[-1]) if pd.notna(price_delta_1.iloc[-1]) else 0.0
    last_macd = float(macd_hist.iloc[-1])
    prev_macd = float(macd_hist.iloc[-2])
    last_rsi = float(rsi_14.iloc[-1])
    last_atr = max(float(atr_14.iloc[-1]), 30.0)

    if last_close > last_dc_h:
        donchian_signal = "BREAK_UP"
    elif last_close < last_dc_l:
        donchian_signal = "BREAK_DOWN"
    else:
        donchian_signal = "NONE"

    # 中国期货核心量仓配合判定
    if last_p_delta >= 0 and last_oi_delta > 0:
        oi_price_state = "增仓上行(多头主动)"
    elif last_p_delta >= 0 and last_oi_delta <= 0:
        oi_price_state = "减仓反弹(空头回补)"
    elif last_p_delta < 0 and last_oi_delta > 0:
        oi_price_state = "增仓杀跌(空头主动)"
    else:
        oi_price_state = "减仓阴跌(多头平仓)"

    if last_close > last_ema20 > last_ema60:
        ema_trend = "BULL_ALIGN"
    elif last_close < last_ema20 < last_ema60:
        ema_trend = "BEAR_ALIGN"
    else:
        ema_trend = "MIXED"

    # 单周期右侧趋势分
    score = 0
    if donchian_signal == "BREAK_UP":
        score += 32
    elif donchian_signal == "BREAK_DOWN":
        score -= 32

    if ema_trend == "BULL_ALIGN":
        score += 14
    elif ema_trend == "BEAR_ALIGN":
        score -= 14

    if last_macd > 0 and last_macd >= prev_macd:
        score += 14
    elif last_macd < 0 and last_macd <= prev_macd:
        score -= 14

    if last_rsi >= 56:
        score += 10
    elif last_rsi <= 44:
        score -= 10

    if last_vol_ratio >= 1.3 and last_oi_delta > 0:
        score += 15 if last_p_delta >= 0 else -15

    return {
        "timeframe": tf_name,
        "bars_count": len(df),
        "bar_time": df["timestamps"].iloc[-1].strftime("%Y-%m-%d %H:%M"),
        "last_price": round_tick(last_close),
        "donchian_signal": donchian_signal,
        "dc_high_20": round_tick(last_dc_h),
        "dc_low_20": round_tick(last_dc_l),
        "dc_mid_20": round_tick(last_dc_m),
        "ema20": round_tick(last_ema20),
        "ema60": round_tick(last_ema60),
        "ema_trend": ema_trend,
        "vol_ratio": round(last_vol_ratio, 2),
        "oi_change": round(last_oi_delta, 1),
        "oi_change_pct5": round(last_oi_pct5, 2),
        "oi_price_state": oi_price_state,
        "macd_hist": round(last_macd, 2),
        "macd_expanding": abs(last_macd) > abs(prev_macd),
        "rsi_14": round(last_rsi, 1),
        "atr_14": round_tick(last_atr),
        "score": int(score),
    }


def compute_1h_indicators(df_1h: pd.DataFrame) -> Dict[str, Any]:
    """汇总 1H 单周期技术面与关键支撑阻力位。"""
    t1h = analyze_single_timeframe(df_1h, "1H")
    score_1h = int(t1h["score"])

    last_close = t1h["last_price"]
    atr_1h = t1h["atr_14"]
    recent_80_high = float(df_1h["high"].tail(80).max())
    recent_80_low = float(df_1h["low"].tail(80).min())
    recent_120_high = float(df_1h["high"].tail(120).max())
    recent_120_low = float(df_1h["low"].tail(120).min())

    r1_raw = max(t1h["dc_high_20"], last_close + 1.2 * atr_1h)
    r2_raw = max(recent_80_high, recent_120_high, r1_raw + 1.3 * atr_1h)
    s1_raw = min(t1h["dc_mid_20"], last_close - 1.2 * atr_1h)
    s2_raw = min(t1h["dc_low_20"], recent_80_low, recent_120_low, s1_raw - 1.3 * atr_1h)

    # 盘中触发条件：1H 突破 Donchian 通道，或 1H 动量较强且放量
    triggered = (t1h["donchian_signal"] != "NONE") or (abs(score_1h) >= 30 and t1h["vol_ratio"] >= 1.2)

    return {
        "bar_time": t1h["bar_time"],
        "last_price": last_close,
        "donchian_signal": t1h["donchian_signal"],
        "dc_high_20": t1h["dc_high_20"],
        "dc_low_20": t1h["dc_low_20"],
        "dc_mid_20": t1h["dc_mid_20"],
        "vol_ratio": t1h["vol_ratio"],
        "oi_change": t1h["oi_change"],
        "oi_change_pct": t1h["oi_change_pct5"],
        "oi_price_state": t1h["oi_price_state"],
        "macd_hist": t1h["macd_hist"],
        "rsi_14": t1h["rsi_14"],
        "atr_14": atr_1h,
        "tech_score": score_1h,
        "triggered": triggered,
        "r1": round_tick(r1_raw),
        "r2": round_tick(r2_raw),
        "s1": round_tick(s1_raw),
        "s2": round_tick(s2_raw),
        "tf": {"1H": t1h},
    }


def _summarize_paths(
    paths: List[List[float]], last_price: float, tf_name: str, thresh_pct: float
) -> Dict[str, Any]:
    mat = np.array(paths, dtype=float)  # [sample_count, pred_len]
    n_samples, pred_len = mat.shape
    end_prices = mat[:, -1]

    thresh = last_price * thresh_pct
    bull_cnt = int(np.sum(end_prices > last_price + thresh))
    bear_cnt = int(np.sum(end_prices < last_price - thresh))

    majority = math.ceil(n_samples * 0.55)
    if bull_cnt > bear_cnt and bull_cnt >= majority:
        bias = "BULL"
        short_lbl = f"{bull_cnt}/{n_samples}涨"
    elif bear_cnt > bull_cnt and bear_cnt >= majority:
        bias = "BEAR"
        short_lbl = f"{bear_cnt}/{n_samples}跌"
    else:
        bias = "NEUTRAL"
        short_lbl = f"{bull_cnt}涨{bear_cnt}跌"

    p25_curve = np.percentile(mat, 25, axis=0)
    p50_curve = np.percentile(mat, 50, axis=0)
    p75_curve = np.percentile(mat, 75, axis=0)
    max_curve = np.max(mat, axis=0)
    min_curve = np.min(mat, axis=0)

    # 前半段（前 25% 步数）与终点对比，判断节奏（先抑后扬 / 单边拉升 / 冲高回落）
    early_idx = max(0, min(pred_len - 1, pred_len // 4 - 1))
    early_close = float(p50_curve[early_idx])
    end_close = float(p50_curve[-1])
    if early_close < last_price and end_close > last_price + thresh:
        rhythm = "先抑后扬"
    elif early_close > last_price and end_close < last_price - thresh:
        rhythm = "冲高回落"
    elif end_close > last_price + thresh:
        rhythm = "震荡上行"
    elif end_close < last_price - thresh:
        rhythm = "震荡下行"
    else:
        rhythm = "窄幅震荡"

    chart_points = []
    for idx in range(pred_len):
        chart_points.append(
            {
                "step": idx + 1,
                "close": round_tick(float(p50_curve[idx])),
                "high": round_tick(float(p75_curve[idx])),
                "low": round_tick(float(p25_curve[idx])),
            }
        )

    return {
        "timeframe": tf_name,
        "samples": n_samples,
        "pred_len": pred_len,
        "bias": bias,
        "short_label": short_lbl,
        "rhythm": rhythm,
        "pred_p25": round_tick(float(p25_curve[-1])),
        "pred_close": round_tick(float(end_close)),
        "pred_p75": round_tick(float(p75_curve[-1])),
        "pred_high": round_tick(float(np.max(max_curve))),
        "pred_low": round_tick(float(np.min(min_curve))),
        "paths": chart_points,
    }


def run_1h_kronos_forecast(
    df_1h: pd.DataFrame,
    repo_dir: str,
    model_id: str,
    tokenizer_id: str,
    cfg: Dict[str, Any],
    mock: bool = False,
) -> Dict[str, Any]:
    """
    加载 Kronos 权重，对 1H 单周期执行多路径蒙特卡洛推演（默认回看 400 根、采样 20 路、预测 16 根）。
    """
    lookback = cfg["lookback_1h"]
    pred_len = cfg["pred_len_1h"]
    n_samples = max(1, cfg["samples_1h"])
    batch_size = max(1, min(n_samples, cfg.get("batch_size", 10)))
    thresh_pct = 0.0025

    if mock:
        rng = np.random.default_rng(17)
        last_p = float(df_1h["close"].iloc[-1])
        all_paths = []
        for _ in range(n_samples):
            cur = last_p
            arr = []
            for _s in range(pred_len):
                cur = round_tick(cur + rng.normal(24.0, 30.0))
                arr.append(cur)
            all_paths.append(arr)
        k1h = _summarize_paths(all_paths, last_p, "1H", thresh_pct)
    else:
        repo_path = Path(repo_dir)
        if not repo_path.exists():
            raise FileNotFoundError(f"未找到 Kronos 代码目录: {repo_path}")
        if str(repo_path) not in sys.path:
            sys.path.insert(0, str(repo_path))

        import torch
        from model import Kronos, KronosPredictor, KronosTokenizer

        cpu_threads = min(4, max(2, os.cpu_count() or 2))
        torch.set_num_threads(cpu_threads)

        tokenizer = KronosTokenizer.from_pretrained(tokenizer_id)
        model = Kronos.from_pretrained(model_id)
        max_ctx = 2048 if "2k" in tokenizer_id.lower() or "mini" in model_id.lower() else 512
        predictor = KronosPredictor(model, tokenizer, device="cpu", max_context=max_ctx)

        with torch.inference_mode():
            # 确保 lookback + pred_len 不超过模型上下文限制，留出安全余量
            safe_lb = min(lookback, len(df_1h), max(60, max_ctx - pred_len - 4))
            use_df = df_1h.tail(safe_lb).reset_index(drop=True)
            x_df = use_df[["open", "high", "low", "close", "volume"]].copy()
            x_ts = use_df["timestamps"]
            last_ts = x_ts.iloc[-1]
            y_ts = pd.Series([last_ts + timedelta(hours=i + 1) for i in range(pred_len)])
            last_p = float(use_df["close"].iloc[-1])

            # 分批调用官方 predict_batch（例如 20 路分 2×10 并行），兼顾 CPU 速度与峰值内存安全
            close_paths: List[List[float]] = []
            t_total = time.time()
            total_batches = math.ceil(n_samples / batch_size)
            for b_idx in range(total_batches):
                cur_batch = min(batch_size, n_samples - len(close_paths))
                t0 = time.time()
                pred_dfs = predictor.predict_batch(
                    df_list=[x_df] * cur_batch,
                    x_timestamp_list=[x_ts] * cur_batch,
                    y_timestamp_list=[y_ts] * cur_batch,
                    pred_len=pred_len,
                    T=cfg["temperature"],
                    top_p=cfg["top_p"],
                    sample_count=1,
                    verbose=False,
                )
                for pdf in pred_dfs:
                    close_paths.append([round_tick(float(v)) for v in pdf["close"].tolist()])
                del pred_dfs
                print(
                    f"[Kronos 1H] 批次 {b_idx + 1}/{total_batches} 完成 "
                    f"({len(close_paths)}/{n_samples}路, 本批 {time.time() - t0:.1f}s)",
                    flush=True,
                )
                gc.collect()

            k1h = _summarize_paths(close_paths, last_p, "1H", thresh_pct)
            print(
                f"[Kronos 1H] 回看{safe_lb}根 预测{pred_len}根×{n_samples}路(总计{time.time() - t_total:.1f}s) -> "
                f"{k1h['short_label']}({k1h['rhythm']}) "
                f"目标P50={k1h['pred_close']} [P25={k1h['pred_p25']}, P75={k1h['pred_p75']}]",
                flush=True,
            )

        del predictor, model, tokenizer
        gc.collect()

    consensus_str = f"1H {k1h['short_label']}({k1h['rhythm']})"

    return {
        "kronos_ran": True,
        "kronos_bias": k1h["bias"],
        "kronos_consensus": consensus_str,
        "kronos_pred_close": k1h["pred_close"],
        "kronos_pred_high": k1h["pred_high"],
        "kronos_pred_low": k1h["pred_low"],
        "kronos_paths": k1h["paths"],  # 16 根 1H 预测轨（兼容手机端直接绘图）
        "mtf": {"1H": k1h},
    }


STANCE_LABELS = {
    "LONG": "做多（只做多，不做空）",
    "SHORT": "做空（只做空，不做多）",
    "BOTH": "多空均可（区间高抛低吸）",
    "FLAT": "空仓观望（暂不开仓，等破位）",
}


def _format_conclusion_text(
    stance: str,
    trend_outlook: str,
    trading_plan: str,
    r1: float,
    r2: float,
    s1: float,
    s2: float,
) -> str:
    """组装极简结果型交易结论，不限字数不截断，零过程废话。"""
    stance_label = STANCE_LABELS.get(stance, STANCE_LABELS["FLAT"])
    outlook_clean = (trend_outlook or "").strip()
    plan_clean = (trading_plan or "").strip()
    lines = [
        f"【操作结论】{stance_label}",
        f"【走势研判】{outlook_clean}",
        "【交易思路】",
        plan_clean,
        f"【关键点位】阻力 {int(r1)} / {int(r2)} ｜ 支撑 {int(s1)} / {int(s2)}",
    ]
    return "\n".join(lines).strip()


def build_rule_baseline(
    contract: str, mode: str, ind: Dict[str, Any], kronos: Dict[str, Any]
) -> Dict[str, Any]:
    """规则引擎基准方案（作为无大模型或 API 超时时的零故障兜底）。"""
    p = ind["last_price"]
    atr = ind["atr_14"]
    score = ind["tech_score"]
    k_bias = kronos["kronos_bias"]
    k1h = kronos["mtf"]["1H"]

    stance = "FLAT"
    if score >= 28 and k_bias != "BEAR":
        stance = "LONG"
    elif score <= -28 and k_bias != "BULL":
        stance = "SHORT"
    elif (ind["r1"] - ind["s1"]) >= max(2.0 * atr, 220.0):
        stance = "BOTH"

    direction = stance if stance in ("LONG", "SHORT") else "WAIT"

    confidence = min(90, max(35, 50 + abs(score) // 2))
    if (stance == "LONG" and k_bias == "BULL") or (stance == "SHORT" and k_bias == "BEAR"):
        confidence = min(94, confidence + 14)
    elif stance in ("BOTH", "FLAT"):
        confidence = min(68, max(40, 55 - abs(score) // 4))

    if stance == "LONG":
        entry_low = round_tick(p - 0.35 * atr)
        entry_high = round_tick(p + 0.15 * atr)
        entry_mid = (entry_low + entry_high) / 2.0
        stop_loss = round_tick(min(ind["dc_mid_20"], p - 1.35 * atr))
        if stop_loss >= entry_low:
            stop_loss = round_tick(entry_low - max(1.2 * atr, 85.0))
        risk = max(entry_mid - stop_loss, 50.0)
        tp1 = round_tick(max(entry_mid + 1.8 * risk, k1h["pred_close"]))
        tp2 = round_tick(max(tp1 + 1.0 * risk, k1h["pred_p75"]))
        rr_ratio = round((tp1 - entry_mid) / risk, 2)
        trend_outlook = f"偏多运行（{k1h['rhythm']}），未来16H目标指向 {int(k1h['pred_close'])} 一线。"
        trading_plan = (
            f"• 进场：{int(entry_low)}–{int(entry_high)} 企稳分批接多\n"
            f"• 止损：{int(stop_loss)}\n"
            f"• 目标：T1 {int(tp1)} / T2 {int(tp2)}（盈亏比 1:{rr_ratio}）"
        )
        risk_note = "单笔仓位≤15%，破止损无条件离场，到 T1 减半移保本。"
    elif stance == "SHORT":
        entry_low = round_tick(p - 0.15 * atr)
        entry_high = round_tick(p + 0.35 * atr)
        entry_mid = (entry_low + entry_high) / 2.0
        stop_loss = round_tick(max(ind["dc_mid_20"], p + 1.35 * atr))
        if stop_loss <= entry_high:
            stop_loss = round_tick(entry_high + max(1.2 * atr, 85.0))
        risk = max(stop_loss - entry_mid, 50.0)
        tp1 = round_tick(min(entry_mid - 1.8 * risk, k1h["pred_close"]))
        tp2 = round_tick(min(tp1 - 1.0 * risk, k1h["pred_p25"]))
        rr_ratio = round((entry_mid - tp1) / risk, 2)
        trend_outlook = f"偏空承压（{k1h['rhythm']}），未来16H下看 {int(k1h['pred_close'])} 一线。"
        trading_plan = (
            f"• 进场：{int(entry_low)}–{int(entry_high)} 反抽滞涨分批试空\n"
            f"• 止损：{int(stop_loss)}\n"
            f"• 目标：T1 {int(tp1)} / T2 {int(tp2)}（盈亏比 1:{rr_ratio}）"
        )
        risk_note = "单笔仓位≤15%，破止损无条件离场，到 T1 减半移保本。"
    elif stance == "BOTH":
        entry_low = ind["s1"]
        entry_high = ind["r1"]
        stop_loss = 0.0
        tp1 = 0.0
        tp2 = 0.0
        rr_ratio = 0.0
        mid_target = round_tick((ind["s1"] + ind["r1"]) / 2.0)
        trend_outlook = f"未来16H以 {int(ind['s1'])}–{int(ind['r1'])} 区间震荡为主（{k1h['rhythm']}）。"
        trading_plan = (
            f"• 低多：回踩 {int(ind['s1'])} 附近企稳轻仓接多，止损 {int(ind['s2'])}，目标 {int(mid_target)} / {int(ind['r1'])}\n"
            f"• 高空：反抽 {int(ind['r1'])} 附近滞涨轻仓试空，止损 {int(ind['r2'])}，目标 {int(mid_target)} / {int(ind['s1'])}"
        )
        risk_note = "区间震荡严禁追涨杀跌，贴边轻仓操作，破位立即止损。"
    else:
        entry_low = 0.0
        entry_high = 0.0
        stop_loss = 0.0
        tp1 = 0.0
        tp2 = 0.0
        rr_ratio = 0.0
        trend_outlook = f"方向暂不明朗（{k1h['rhythm']}），缺乏高盈亏比单边空间。"
        trading_plan = (
            f"• 当前不开仓，保持空仓等待方向选择\n"
            f"• 站稳 {int(ind['r1'])} 上方再看多，跌破 {int(ind['s1'])} 下方再看空"
        )
        risk_note = "无明确优势不开仓，严防假突破与夜盘跳空。"

    summary = _format_conclusion_text(
        stance, trend_outlook, trading_plan, ind["r1"], ind["r2"], ind["s1"], ind["s2"]
    )

    return {
        "stance": stance,
        "direction": direction,
        "confidence": int(confidence),
        "entry_low": entry_low,
        "entry_high": entry_high,
        "stop_loss": stop_loss,
        "tp1": tp1,
        "tp2": tp2,
        "rr_ratio": rr_ratio,
        "r1": ind["r1"],
        "r2": ind["r2"],
        "s1": ind["s1"],
        "s2": ind["s2"],
        "risk_note": risk_note,
        "summary_text": summary,
        "llm_tag": "规则引擎",
    }


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    return json.loads(text)


def _call_gemini(api_key: str, model_name: str, user_prompt: str) -> Dict[str, Any]:
    """使用官方 google-genai SDK (Interactions API) 调用 Gemini 结构化 JSON，不开启 google_search。"""
    from google import genai

    client = genai.Client(api_key=api_key)
    interaction = client.interactions.create(
        model=model_name,
        system_instruction=LLM_SYSTEM_PROMPT,
        input=user_prompt,
        store=False,
        response_format={
            "type": "text",
            "mime_type": "application/json",
            "schema": LLM_JSON_SCHEMA,
        },
    )
    return _extract_json_object(interaction.output_text or "")


def _validate_and_merge_llm(
    llm_out: Dict[str, Any], baseline: Dict[str, Any], last_price: float, llm_tag: str
) -> Dict[str, Any]:
    """程序级风控护栏：5元/吨取整、几何校验、四态定性映射与极简结果格式化（不限字数不截断）。"""
    stance = str(llm_out.get("stance", baseline.get("stance", "FLAT"))).upper().strip()
    if stance not in ("LONG", "SHORT", "BOTH", "FLAT"):
        stance = baseline.get("stance", "FLAT")

    direction = stance if stance in ("LONG", "SHORT") else "WAIT"
    confidence = int(max(10, min(95, int(llm_out.get("confidence", baseline["confidence"])))))

    entry_low = round_tick(float(llm_out.get("entry_low", 0) or 0))
    entry_high = round_tick(float(llm_out.get("entry_high", 0) or 0))
    if entry_low > 0 and entry_high > 0 and entry_low > entry_high:
        entry_low, entry_high = entry_high, entry_low

    stop_loss = round_tick(float(llm_out.get("stop_loss", 0) or 0))
    tp1 = round_tick(float(llm_out.get("tp1", 0) or 0))
    tp2 = round_tick(float(llm_out.get("tp2", 0) or 0))

    r1 = round_tick(float(llm_out.get("r1", baseline["r1"]) or 0)) or baseline["r1"]
    r2 = round_tick(float(llm_out.get("r2", baseline["r2"]) or 0)) or baseline["r2"]
    s1 = round_tick(float(llm_out.get("s1", baseline["s1"]) or 0)) or baseline["s1"]
    s2 = round_tick(float(llm_out.get("s2", baseline["s2"]) or 0)) or baseline["s2"]

    rr_ratio = 0.0
    entry_mid = (entry_low + entry_high) / 2.0 if (entry_low > 0 and entry_high > 0) else 0.0
    valid_long = (
        entry_low > 0
        and stop_loss > 0
        and stop_loss < entry_low <= entry_high < tp1
        and (tp2 == 0 or tp2 >= tp1)
    )
    valid_short = (
        entry_low > 0
        and tp1 > 0
        and stop_loss > entry_high >= entry_low > tp1
        and (tp2 == 0 or tp2 <= tp1)
    )

    if stance == "LONG":
        if valid_long and abs(entry_mid - last_price) <= last_price * 0.08:
            if tp2 < tp1:
                tp2 = tp1
            rr_ratio = round((tp1 - entry_mid) / max(entry_mid - stop_loss, 5.0), 2)
        else:
            entry_low = baseline["entry_low"]
            entry_high = baseline["entry_high"]
            stop_loss = baseline["stop_loss"]
            tp1 = baseline["tp1"]
            tp2 = baseline["tp2"]
            rr_ratio = baseline["rr_ratio"]
    elif stance == "SHORT":
        if valid_short and abs(entry_mid - last_price) <= last_price * 0.08:
            if tp2 <= 0 or tp2 > tp1:
                tp2 = tp1
            rr_ratio = round((entry_mid - tp1) / max(stop_loss - entry_mid, 5.0), 2)
        else:
            entry_low = baseline["entry_low"]
            entry_high = baseline["entry_high"]
            stop_loss = baseline["stop_loss"]
            tp1 = baseline["tp1"]
            tp2 = baseline["tp2"]
            rr_ratio = baseline["rr_ratio"]
    elif stance == "BOTH":
        if valid_long and abs(entry_mid - last_price) <= last_price * 0.08:
            rr_ratio = round((tp1 - entry_mid) / max(entry_mid - stop_loss, 5.0), 2)
        elif valid_short and abs(entry_mid - last_price) <= last_price * 0.08:
            rr_ratio = round((entry_mid - tp1) / max(stop_loss - entry_mid, 5.0), 2)
        else:
            entry_low = s1
            entry_high = r1
            stop_loss = 0.0
            tp1 = 0.0
            tp2 = 0.0
            rr_ratio = 0.0
    else:  # FLAT
        entry_low = 0.0
        entry_high = 0.0
        stop_loss = 0.0
        tp1 = 0.0
        tp2 = 0.0
        rr_ratio = 0.0

    trend_outlook = str(llm_out.get("trend_outlook", "")).strip()
    trading_plan = str(llm_out.get("trading_plan", "")).strip()
    risk_note = str(llm_out.get("risk_note", baseline["risk_note"])).strip() or baseline["risk_note"]

    if trend_outlook and trading_plan:
        summary = _format_conclusion_text(stance, trend_outlook, trading_plan, r1, r2, s1, s2)
    else:
        summary = baseline["summary_text"]

    return {
        "stance": stance,
        "direction": direction,
        "confidence": confidence,
        "entry_low": entry_low,
        "entry_high": entry_high,
        "stop_loss": stop_loss,
        "tp1": tp1,
        "tp2": tp2,
        "rr_ratio": rr_ratio,
        "r1": r1,
        "r2": r2,
        "s1": s1,
        "s2": s2,
        "risk_note": risk_note,
        "summary_text": summary,
        "llm_tag": llm_tag,
    }


def run_llm_synthesis(
    contract: str,
    mode: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    baseline: Dict[str, Any],
    provider: str,
) -> Dict[str, Any]:
    """纯 Gemini 研判引擎（默认 gemini-3.5-flash-lite，失败自动回退 gemini-helium）。"""
    if provider == "none":
        return baseline

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    gemini_fb = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-helium").strip()

    if not gemini_key:
        print("[LLM] 未配置 GEMINI_API_KEY，已安全降级为本地 1H 量化规则。", flush=True)
        return baseline

    k1h = kronos["mtf"]["1H"]
    paths = k1h.get("paths", [])
    waypoints = [pt for pt in paths if pt["step"] in (1, 4, 8, 12, len(paths))]

    context_payload = {
        "contract": contract,
        "timeframe": "1H",
        "mode": mode,
        "bar_time_cst": ind["bar_time"],
        "last_price": ind["last_price"],
        "tick_size": 5,
        "key_levels_baseline": {"r1": ind["r1"], "r2": ind["r2"], "s1": ind["s1"], "s2": ind["s2"]},
        "indicators_1h": ind["tf"]["1H"],
        "kronos_1h_forecast": {k: v for k, v in k1h.items() if k != "paths"},
        "kronos_1h_waypoints": waypoints,
        "rule_engine_baseline": {
            "stance": baseline["stance"],
            "confidence": baseline["confidence"],
            "entry_low": baseline["entry_low"],
            "entry_high": baseline["entry_high"],
            "stop_loss": baseline["stop_loss"],
            "tp1": baseline["tp1"],
            "tp2": baseline["tp2"],
            "rr_ratio": baseline["rr_ratio"],
        },
    }
    user_prompt = (
        f"请综合以下上期所天然橡胶加权合约（{contract}）1H 量化数据与 Kronos-base（回看400根、{k1h['samples']}路采样、预测{k1h['pred_len']}根1H）路径分布，直接给出最终操作定性、走势研判与精简交易思路（严禁输出分析过程）：\n"
        + json.dumps(context_payload, ensure_ascii=False, indent=2)
    )

    models = [gemini_model] + ([gemini_fb] if gemini_fb and gemini_fb != gemini_model else [])
    for m in models:
        try:
            print(f"[LLM] 调用 Gemini:{m}...", flush=True)
            raw = _call_gemini(gemini_key, m, user_prompt)
            plan = _validate_and_merge_llm(raw, baseline, ind["last_price"], "Gemini")
            print(
                f"[LLM Gemini 研判成功] 模型={m} 定性={plan['stance']}({plan['confidence']}%) | "
                + plan["summary_text"].replace("\n", " / "),
                flush=True,
            )
            return plan
        except Exception as exc:
            print(f"[LLM 警告] Gemini:{m} 失败: {exc}", file=sys.stderr, flush=True)

    print("[LLM] Gemini 调用全部失败，已安全降级为本地 1H 量化规则。", flush=True)
    return baseline


def build_final_record(
    contract: str,
    mode: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    plan: Dict[str, Any],
) -> Dict[str, Any]:
    return {
        "bar_time": ind["bar_time"],
        "contract": contract,
        "timeframe": "1H",
        "mode": mode,
        "direction": plan["direction"],
        "confidence": int(plan["confidence"]),
        "last_price": ind["last_price"],
        "entry_low": plan["entry_low"],
        "entry_high": plan["entry_high"],
        "stop_loss": plan["stop_loss"],
        "tp1": plan["tp1"],
        "tp2": plan["tp2"],
        "rr_ratio": plan["rr_ratio"],
        "r1": plan["r1"],
        "r2": plan["r2"],
        "s1": plan["s1"],
        "s2": plan["s2"],
        "donchian_signal": ind["donchian_signal"],
        "oi_change": ind["oi_change"],
        "oi_change_pct": ind["oi_change_pct"],
        "vol_ratio": ind["vol_ratio"],
        "macd_hist": ind["macd_hist"],
        "rsi_14": ind["rsi_14"],
        "atr_14": ind["atr_14"],
        "kronos_ran": kronos["kronos_ran"],
        "kronos_bias": kronos["kronos_bias"],
        "kronos_consensus": kronos["kronos_consensus"],
        "kronos_pred_close": kronos["kronos_pred_close"],
        "kronos_pred_high": kronos["kronos_pred_high"],
        "kronos_pred_low": kronos["kronos_pred_low"],
        "kronos_paths": kronos["kronos_paths"],
        "summary_text": plan["summary_text"],
        "risk_note": plan["risk_note"],
    }


def _supabase_headers(service_key: str) -> Dict[str, str]:
    key = service_key.strip()
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    return headers


def has_existing_bar_in_supabase(
    url: str, service_key: str, contract: str, bar_time: str, mode: str
) -> bool:
    """检查 Supabase 是否已存在相同合约、同 K 线时间、同模式的推演记录，避免重复跑 Kronos。"""
    base = url.rstrip("/")
    endpoint = f"{base}/rest/v1/ru_signals"
    headers = _supabase_headers(service_key)
    try:
        resp = requests.get(
            endpoint,
            headers=headers,
            params={
                "select": "id",
                "contract": f"eq.{contract}",
                "bar_time": f"eq.{bar_time}",
                "mode": f"eq.{mode}",
                "limit": "1",
            },
            timeout=15,
        )
        if resp.status_code == 200:
            rows = resp.json()
            return isinstance(rows, list) and len(rows) > 0
    except Exception as exc:
        print(f"[去重警告] 查询 Supabase 历史记录失败（将继续执行推演）: {exc}", file=sys.stderr, flush=True)
    return False


def push_to_supabase(url: str, service_key: str, payload: Dict[str, Any], max_history: int = 5) -> None:
    """直接调用 Supabase PostgREST 写入，自动按同 K 线去重并仅保留最新 max_history 条。"""
    base = url.rstrip("/")
    endpoint = f"{base}/rest/v1/ru_signals"
    headers = _supabase_headers(service_key)
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
    if resp.status_code not in (200, 201, 204):
        raise RuntimeError(f"Supabase 写入失败 ({resp.status_code}): {resp.text}")

    # 自动去重（同 contract + bar_time 仅保留最新一条）并裁剪超出 max_history (5) 条的旧记录
    try:
        q_resp = requests.get(
            f"{endpoint}?select=id,contract,bar_time&order=created_at.desc,id.desc&limit=50",
            headers=headers,
            timeout=15,
        )
        if q_resp.status_code == 200:
            rows = q_resp.json()
            seen_keys = set()
            kept = 0
            delete_ids: List[str] = []
            for r in rows:
                if "id" not in r:
                    continue
                key_pair = (str(r.get("contract", "")), str(r.get("bar_time", "")))
                if key_pair in seen_keys or kept >= max_history:
                    delete_ids.append(str(r["id"]))
                else:
                    seen_keys.add(key_pair)
                    kept += 1
            if delete_ids:
                del_resp = requests.delete(
                    f"{endpoint}?id=in.({','.join(delete_ids)})",
                    headers=headers,
                    timeout=15,
                )
                if del_resp.status_code in (200, 204):
                    print(
                        f"[清理] 已删除 {len(delete_ids)} 条重复/旧记录，Supabase 仅保留最新 {kept} 条不重复 K 线记录。",
                        flush=True,
                    )
    except Exception as exc:
        print(f"[清理警告] 历史记录去重裁剪失败（不影响新信号写入）: {exc}", file=sys.stderr, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Kronos RU 天然橡胶加权合约 1H 高精度推演与 Gemini 研判")
    parser.add_argument("--mode", choices=["intraday", "review", "manual"], default="intraday")
    parser.add_argument("--force", action="store_true", help="忽略初筛条件，强制运行 1H Kronos 并入库")
    parser.add_argument("--allow-duplicate", action="store_true", help="允许对同一根 K 线重复推演并覆盖写入")
    parser.add_argument("--mock", action="store_true", help="使用本地模拟 1H 数据离线联调")
    parser.add_argument("--dry-run", action="store_true", help="仅打印结果，不写入 Supabase")
    parser.add_argument(
        "--llm",
        choices=["gemini", "none"],
        default=None,
        help="覆盖环境变量 LLM_PROVIDER（仅支持 gemini 或 none）",
    )
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent / ".env")

    ru_symbol = os.getenv("RU_SYMBOL", RU_DEFAULT_SYMBOL).strip() or RU_DEFAULT_SYMBOL
    cfg = {
        "lookback_1h": int(os.getenv("LOOKBACK_1H", "400")),
        "pred_len_1h": int(os.getenv("PRED_LEN_1H", "16")),
        "samples_1h": int(os.getenv("SAMPLES_1H", "20")),
        "batch_size": int(os.getenv("KRONOS_BATCH_SIZE", "10")),
        "temperature": float(os.getenv("TEMPERATURE", "0.75")),
        "top_p": float(os.getenv("TOP_P", "0.9")),
    }

    if args.mock:
        contract, df_1h = generate_mock_data(bars_1h=cfg["lookback_1h"])
    else:
        tq_user = os.getenv("TQ_USER", "").strip()
        tq_pass = os.getenv("TQ_PASS", "").strip()
        if not tq_user or not tq_pass:
            print("[ERROR] 请配置 TQ_USER 和 TQ_PASS", file=sys.stderr)
            return 1
        contract, df_1h = fetch_ru_from_tqsdk(
            tq_user,
            tq_pass,
            mode=args.mode,
            symbol=ru_symbol,
            bars_1h=cfg["lookback_1h"],
        )

    ind = compute_1h_indicators(df_1h)
    print(
        f"[行情] {contract} (1H×{len(df_1h)}根) @ {ind['bar_time']} 现价={ind['last_price']} "
        f"1H通道={ind['donchian_signal']} 量比={ind['vol_ratio']} "
        f"量仓={ind['oi_price_state']} 技术分={ind['tech_score']} 触发={ind['triggered']}",
        flush=True,
    )

    should_run = args.force or (args.mode in ("review", "manual")) or ind["triggered"]
    if not should_run:
        print("[跳过] 盘中 1H 无右侧突破/量仓异动，跳过推演。", flush=True)
        return 0

    sb_url = os.getenv("SUPABASE_URL", "").strip()
    sb_key = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
    if (
        not args.dry_run
        and not args.mock
        and not args.allow_duplicate
        and args.mode != "manual"
        and sb_url
        and sb_key
        and has_existing_bar_in_supabase(sb_url, sb_key, contract, ind["bar_time"], args.mode)
    ):
        print(
            f"[去重跳过] Supabase 已存在同 K 线记录 ({contract} @ {ind['bar_time']}, mode={args.mode})，"
            "跳过重复推演与重复入库。",
            flush=True,
        )
        return 0

    kronos = run_1h_kronos_forecast(
        df_1h=df_1h,
        repo_dir=os.getenv("KRONOS_REPO_DIR", str(Path(__file__).resolve().parent / "Kronos")),
        model_id=os.getenv("KRONOS_MODEL_ID", "NeoQuasar/Kronos-base"),
        tokenizer_id=os.getenv("KRONOS_TOKENIZER_ID", "NeoQuasar/Kronos-Tokenizer-base"),
        cfg=cfg,
        mock=args.mock,
    )

    baseline = build_rule_baseline(contract, args.mode, ind, kronos)
    llm_provider = args.llm or os.getenv("LLM_PROVIDER", "gemini").strip().lower()
    final_plan = run_llm_synthesis(contract, args.mode, ind, kronos, baseline, llm_provider)

    record = build_final_record(contract, args.mode, ind, kronos, final_plan)
    print(f"\n--- 精简战报（来源: {final_plan['llm_tag']} | 字数: {len(record['summary_text'])}）---")
    print(record["summary_text"])
    print("------------------------------------------\n")

    if args.dry_run:
        print("[DRY-RUN] 完整记录 JSON：")
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0

    if not sb_url or not sb_key:
        print("[ERROR] 请配置 SUPABASE_URL 和 SUPABASE_SERVICE_KEY", file=sys.stderr)
        return 1

    push_to_supabase(sb_url, sb_key, record)
    print("[成功] 1H 加权合约推演信号已同步写入 Supabase (public.ru_signals)。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
