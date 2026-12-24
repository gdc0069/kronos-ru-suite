#!/usr/bin/env python3
"""
Kronos RU 天然橡胶主力合约 V2 高精度多周期推演 + 大模型研判引擎
升级特性：
1. 三周期联动（15m 微结构 + 1H 主趋势 + 1D 大方向），吃满 Kronos 512 历史上下文窗口
2. 提高蒙特卡洛采样数（1H×7 / 15m×5 / 1D×5），输出 16 根 1H + 16 根 15m + 5 根 1D 预测分布（P25/P50/P75）
3. 单次加载 Kronos 权重复用三周期，兼顾速度与内存
4. 接入 Gemini（默认 gemini-helium，不开启 google_search 防免费版 429）与 DeepSeek（deepseek-chat）双引擎专业研判 + 自动回退
5. 严格程序级风控护栏（RU 5元/吨跳动取整、止损止盈几何校验、盈亏比核验、<=220字战报）
"""

import argparse
import gc
import json
import math
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv

SHANGHAI_TZ = timezone(timedelta(hours=8))
RU_MAIN_SYMBOL = "KQ.m@SHFE.ru"
TICK_SIZE = 5.0  # 上期所天然橡胶最小变动价位：5 元/吨

LLM_SYSTEM_PROMPT = """你是一位拥有 15 年实盘经验的上期所天然橡胶（RU）主力合约右侧趋势交易专家。
你的任务：基于程序提供的三周期（15m / 1H / 1D）客观技术指标、量仓配合数据、以及 Kronos 金融 K 线基础模型的多路径蒙特卡洛推演分布，给出冷静、严谨、可直接下单执行的单向持仓策略与精确点位。

严格交易与输出纪律（必须遵守）：
1. 只做右侧趋势确认：禁止左侧盲目猜底摸顶。只有大周期不强烈逆势、1H 结构明确、且量仓配合（优先“增仓上行”或“增仓杀跌”）时才直接输出 direction="LONG" 或 "SHORT"。
2. 橡胶假突破极多：若出现缩量（量比<1.0）、减仓反弹/减仓阴跌、或 15m/1H/1D 方向与 Kronos 预测打架，必须输出 direction="WAIT"（不立刻市价追单），但**严禁只写空泛观望——必须给出最贴合当前 Kronos 节奏的首选右侧条件单具体点位**（例如“放量增仓破S1做空”或“反抽压力带滞涨做空”或“放量站稳R1做多”的精确进场区间、止损、T1/T2 止盈）。
3. 严控盈亏比与最小跳动：无论 LONG/SHORT 还是 WAIT 下的首选条件策略，按 T1 计算的盈亏比必须 >= 1.6；所有价格（entry_low/entry_high/stop_loss/tp1/tp2/r1/r2/s1/s2）必须是 5 的整数倍（RU 最小变动价位 5 元/吨）。
4. 几何逻辑严格自洽：
   - 做多/条件多：stop_loss < entry_low <= entry_high < tp1 < tp2
   - 做空/条件空：stop_loss > entry_high >= entry_low > tp1 > tp2
5. 手机端精简战报 summary_text 必须控制在 **260~295 个中文字符（约 280 字，严禁超过 300 字）**，信息高密度、无客套，必须完整包含：
   - 走势节奏研判（结合三周期量仓状态 + Kronos 15m/1H/1D 先抑后扬/冲高回落节奏）；
   - 首选策略（明确右侧触发条件 + 进场区间 + 止损位 + 出场 T1/T2 + 盈亏比）；
   - 备选预案（另一侧破位或反抽触发价与防守位）；
   - 关键位 R1/R2 | S1/S2 与完整仓位风控纪律（单笔仓位、到 T1 减半移保本、夜盘跳空注意）。

必须严格只输出符合指定 Schema 的 JSON 对象，不要输出任何 Markdown 解释或额外文字。"""

LLM_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "direction": {"type": "string", "enum": ["LONG", "SHORT", "WAIT"]},
        "confidence": {"type": "integer", "description": "0-95 综合置信度"},
        "entry_low": {"type": "number", "description": "建议入场下沿（5的倍数）"},
        "entry_high": {"type": "number", "description": "建议入场上沿（5的倍数）"},
        "stop_loss": {"type": "number", "description": "止损价（5的倍数）"},
        "tp1": {"type": "number", "description": "第一止盈位（5的倍数）"},
        "tp2": {"type": "number", "description": "第二止盈位（5的倍数）"},
        "r1": {"type": "number", "description": "第一阻力位（5的倍数）"},
        "r2": {"type": "number", "description": "第二阻力位（5的倍数）"},
        "s1": {"type": "number", "description": "第一支撑位（5的倍数）"},
        "s2": {"type": "number", "description": "第二支撑位（5的倍数）"},
        "risk_note": {"type": "string", "description": "核心风险与仓位纪律（<=65字）"},
        "summary_text": {"type": "string", "description": "精简交易战报（目标约280字，严格260-295字）"},
    },
    "required": [
        "direction",
        "confidence",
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
        "summary_text",
    ],
}


def round_tick(price: float) -> float:
    """按 RU 最小变动价位 5 元/吨取整。"""
    if price is None or math.isnan(price) or math.isinf(price):
        return 0.0
    return float(round(price / TICK_SIZE) * TICK_SIZE)


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def generate_mock_data() -> Tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """生成高仿真 RU 15m + 1H + 1D 三周期测试数据，用于 --mock 离线联调。"""
    rng = np.random.default_rng(42)

    def _make_series(n: int, step_minutes: int, base_price: float, drift_last: float) -> pd.DataFrame:
        base_time = now_shanghai().replace(minute=0, second=0, microsecond=0) - timedelta(
            minutes=step_minutes * n
        )
        times = [base_time + timedelta(minutes=step_minutes * i) for i in range(n)]
        prices = [base_price]
        sigma = 18.0 if step_minutes == 15 else (35.0 if step_minutes == 60 else 110.0)
        for i in range(1, n):
            drift = drift_last if i > n - 14 else 1.2
            prices.append(max(14000.0, round_tick(prices[-1] + drift + rng.normal(0, sigma))))
        opens = [prices[0]] + prices[:-1]
        closes = prices
        highs = [round_tick(max(o, c) + abs(rng.normal(sigma * 0.7, sigma * 0.4))) for o, c in zip(opens, closes)]
        lows = [round_tick(min(o, c) - abs(rng.normal(sigma * 0.7, sigma * 0.4))) for o, c in zip(opens, closes)]
        vol_base = 6500 if step_minutes == 15 else (18000 if step_minutes == 60 else 140000)
        vols = [int(max(500, rng.normal(vol_base, vol_base * 0.25))) for _ in range(n)]
        vols[-1] = int(np.mean(vols[-21:-1]) * 1.65)
        ois = [int(168000 + i * 20 + rng.normal(0, 350)) for i in range(n)]
        ois[-1] = ois[-2] + 2800
        return pd.DataFrame(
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

    df_1h = _make_series(512, 60, 18600.0, 18.0)
    last_p = float(df_1h["close"].iloc[-1])
    df_15m = _make_series(480, 15, last_p - 400.0, 9.0)
    df_15m.loc[df_15m.index[-1], "close"] = last_p
    df_1d = _make_series(120, 1440, 17500.0, 35.0)
    df_1d.loc[df_1d.index[-1], "close"] = last_p
    return "SHFE.ru2705", df_15m, df_1h, df_1d


def fetch_ru_from_tqsdk(
    tq_user: str,
    tq_pass: str,
    mode: str,
    bars_15m: int = 480,
    bars_1h: int = 512,
    bars_1d: int = 120,
) -> Tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """通过天勤 TqSdk 免费账号一次性拉取 RU 主力连续 15m / 1H / 1D 三周期 K 线并释放连接。"""
    from tqsdk import TqApi, TqAuth

    api = TqApi(auth=TqAuth(tq_user, tq_pass))
    try:
        quote = api.get_quote(RU_MAIN_SYMBOL)
        klines_15m = api.get_kline_serial(RU_MAIN_SYMBOL, 900, data_length=bars_15m)
        klines_1h = api.get_kline_serial(RU_MAIN_SYMBOL, 3600, data_length=bars_1h)
        klines_1d = api.get_kline_serial(RU_MAIN_SYMBOL, 86400, data_length=bars_1d)

        deadline = time.time() + 25.0
        while time.time() < deadline:
            api.wait_update(deadline=deadline)
            ok_15m = (klines_15m["datetime"] > 0).sum() >= min(100, bars_15m // 2)
            ok_1h = (klines_1h["datetime"] > 0).sum() >= min(120, bars_1h // 2)
            ok_1d = (klines_1d["datetime"] > 0).sum() >= min(40, bars_1d // 2)
            if ok_15m and ok_1h and ok_1d and quote.underlying_symbol:
                break

        underlying = quote.underlying_symbol or RU_MAIN_SYMBOL
        raw_15m = klines_15m.copy()
        raw_1h = klines_1h.copy()
        raw_1d = klines_1d.copy()
    finally:
        api.close()
        gc.collect()

    def _clean(df: pd.DataFrame) -> pd.DataFrame:
        df = df[(df["datetime"] > 0) & df["close"].notna()].copy()
        ts = (
            pd.to_datetime(df["datetime"], unit="ns", utc=True)
            .dt.tz_convert("Asia/Shanghai")
            .dt.tz_localize(None)
        )
        return pd.DataFrame(
            {
                "timestamps": ts,
                "open": df["open"].astype(float),
                "high": df["high"].astype(float),
                "low": df["low"].astype(float),
                "close": df["close"].astype(float),
                "volume": df["volume"].astype(float),
                "close_oi": df["close_oi"].astype(float),
            }
        ).reset_index(drop=True)

    df_15m = _clean(raw_15m)
    df_1h = _clean(raw_1h)
    df_1d = _clean(raw_1d)

    # 盘中巡检时剔除刚开盘未走完的 1H / 15m K 线，避免信号重绘
    if mode == "intraday":
        now_cn = now_shanghai()
        if len(df_1h) > 40:
            last_ts = df_1h["timestamps"].iloc[-1].to_pydatetime().replace(tzinfo=SHANGHAI_TZ)
            if 0 <= (now_cn - last_ts).total_seconds() / 60.0 < 45:
                df_1h = df_1h.iloc[:-1].reset_index(drop=True)
        if len(df_15m) > 40:
            last_ts15 = df_15m["timestamps"].iloc[-1].to_pydatetime().replace(tzinfo=SHANGHAI_TZ)
            if 0 <= (now_cn - last_ts15).total_seconds() / 60.0 < 12:
                df_15m = df_15m.iloc[:-1].reset_index(drop=True)

    return underlying, df_15m, df_1h, df_1d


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


def compute_mtf_indicators(
    df_15m: pd.DataFrame, df_1h: pd.DataFrame, df_1d: pd.DataFrame
) -> Dict[str, Any]:
    """汇总 15m / 1H / 1D 三周期技术面与关键支撑阻力位。"""
    t15 = analyze_single_timeframe(df_15m, "15m")
    t1h = analyze_single_timeframe(df_1h, "1H")
    t1d = analyze_single_timeframe(df_1d, "1D")

    # 综合三周期技术分（1H为主 55%，1D定方向 25%，15m定节奏 20%）
    mtf_score = int(round(0.55 * t1h["score"] + 0.25 * t1d["score"] + 0.20 * t15["score"]))

    last_close = t1h["last_price"]
    atr_1h = t1h["atr_14"]
    recent_80_high = float(df_1h["high"].tail(80).max())
    recent_80_low = float(df_1h["low"].tail(80).min())
    d_high_20 = float(df_1d["high"].tail(20).max())
    d_low_20 = float(df_1d["low"].tail(20).min())

    r1_raw = max(t1h["dc_high_20"], last_close + 1.2 * atr_1h)
    r2_raw = max(recent_80_high, d_high_20, r1_raw + 1.3 * atr_1h)
    s1_raw = min(t1h["dc_mid_20"], last_close - 1.2 * atr_1h)
    s2_raw = min(t1h["dc_low_20"], recent_80_low, d_low_20, s1_raw - 1.3 * atr_1h)

    # 盘中触发条件：1H 或 15m 突破 Donchian 通道，或三周期综合动量较强且放量
    triggered = (
        (t1h["donchian_signal"] != "NONE")
        or (t15["donchian_signal"] != "NONE" and t15["vol_ratio"] >= 1.35)
        or (abs(mtf_score) >= 30 and t1h["vol_ratio"] >= 1.2)
    )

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
        "tech_score": mtf_score,
        "triggered": triggered,
        "r1": round_tick(r1_raw),
        "r2": round_tick(r2_raw),
        "s1": round_tick(s1_raw),
        "s2": round_tick(s2_raw),
        "tf": {"15m": t15, "1H": t1h, "1D": t1d},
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


def run_mtf_kronos_forecast(
    df_15m: pd.DataFrame,
    df_1h: pd.DataFrame,
    df_1d: pd.DataFrame,
    repo_dir: str,
    model_id: str,
    tokenizer_id: str,
    cfg: Dict[str, Any],
    mock: bool = False,
) -> Dict[str, Any]:
    """
    单次加载 Kronos 权重，对 15m / 1H / 1D 三个周期分别执行多路径蒙特卡洛推演。
    """
    specs = [
        ("15m", df_15m, cfg["lookback_15m"], cfg["pred_len_15m"], cfg["samples_15m"], timedelta(minutes=15), 0.0018),
        ("1H", df_1h, cfg["lookback_1h"], cfg["pred_len_1h"], cfg["samples_1h"], timedelta(hours=1), 0.0025),
        ("1D", df_1d, cfg["lookback_1d"], cfg["pred_len_1d"], cfg["samples_1d"], timedelta(days=1), 0.0050),
    ]

    results: Dict[str, Dict[str, Any]] = {}

    if mock:
        rng = np.random.default_rng(17)
        for tf_name, df_tf, _lb, pred_len, samples, _step, thresh_pct in specs:
            last_p = float(df_tf["close"].iloc[-1])
            sigma = 16.0 if tf_name == "15m" else (30.0 if tf_name == "1H" else 95.0)
            drift = 14.0 if tf_name == "15m" else (24.0 if tf_name == "1H" else 65.0)
            all_paths = []
            for _ in range(samples):
                cur = last_p
                arr = []
                for _s in range(pred_len):
                    cur = round_tick(cur + rng.normal(drift, sigma))
                    arr.append(cur)
                all_paths.append(arr)
            results[tf_name] = _summarize_paths(all_paths, last_p, tf_name, thresh_pct)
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
            for tf_name, df_tf, lookback, pred_len, samples, step_td, thresh_pct in specs:
                # 确保 lookback + pred_len 不超过模型上下文限制，留出安全余量
                safe_lb = min(lookback, len(df_tf), max(60, max_ctx - pred_len - 4))
                use_df = df_tf.tail(safe_lb).reset_index(drop=True)
                x_df = use_df[["open", "high", "low", "close", "volume"]].copy()
                x_ts = use_df["timestamps"]
                last_ts = x_ts.iloc[-1]
                y_ts = pd.Series([last_ts + step_td * (i + 1) for i in range(pred_len)])
                last_p = float(use_df["close"].iloc[-1])

                # 使用官方 predict_batch 将全部采样路径合并为单次并行矩阵推理（保留全部独立轨迹，CPU 提速 3-4 倍）
                n_samples = max(1, samples)
                t0 = time.time()
                pred_dfs = predictor.predict_batch(
                    df_list=[x_df] * n_samples,
                    x_timestamp_list=[x_ts] * n_samples,
                    y_timestamp_list=[y_ts] * n_samples,
                    pred_len=pred_len,
                    T=cfg["temperature"],
                    top_p=cfg["top_p"],
                    sample_count=1,
                    verbose=False,
                )
                close_paths: List[List[float]] = [
                    [round_tick(float(v)) for v in pdf["close"].tolist()]
                    for pdf in pred_dfs
                ]
                del pred_dfs
                results[tf_name] = _summarize_paths(close_paths, last_p, tf_name, thresh_pct)
                print(
                    f"[Kronos {tf_name}] 回看{safe_lb}根 预测{pred_len}根×{n_samples}并行({time.time() - t0:.1f}s) -> "
                    f"{results[tf_name]['short_label']}({results[tf_name]['rhythm']}) "
                    f"目标P50={results[tf_name]['pred_close']} [P25={results[tf_name]['pred_p25']}, P75={results[tf_name]['pred_p75']}]",
                    flush=True,
                )
                gc.collect()

        del predictor, model, tokenizer
        gc.collect()

    k1h = results["1H"]
    k15 = results["15m"]
    k1d = results["1D"]

    # 三周期 Kronos 综合方向
    votes = {"BULL": 0, "BEAR": 0}
    for w, res in [(2, k1h), (1, k15), (1, k1d)]:
        if res["bias"] in votes:
            votes[res["bias"]] += w

    if votes["BULL"] >= 3 and votes["BEAR"] == 0:
        overall_bias = "BULL"
    elif votes["BEAR"] >= 3 and votes["BULL"] == 0:
        overall_bias = "BEAR"
    elif k1h["bias"] != "NEUTRAL" and votes[k1h["bias"]] > votes["BEAR" if k1h["bias"] == "BULL" else "BULL"]:
        overall_bias = k1h["bias"]
    else:
        overall_bias = "NEUTRAL"

    consensus_str = f"1H {k1h['short_label']}·15m {k15['short_label']}·1D {k1d['short_label']}"

    return {
        "kronos_ran": True,
        "kronos_bias": overall_bias,
        "kronos_consensus": consensus_str,
        "kronos_pred_close": k1h["pred_close"],
        "kronos_pred_high": k1h["pred_high"],
        "kronos_pred_low": k1h["pred_low"],
        "kronos_paths": k1h["paths"],  # 16 根 1H 预测轨（兼容手机端直接绘图）
        "mtf": results,
    }


def build_rule_baseline(
    contract: str, mode: str, ind: Dict[str, Any], kronos: Dict[str, Any]
) -> Dict[str, Any]:
    """规则引擎基准方案（作为无大模型或 API 超时时的零故障兜底）。"""
    p = ind["last_price"]
    atr = ind["atr_14"]
    score = ind["tech_score"]
    k_bias = kronos["kronos_bias"]
    k1h = kronos["mtf"]["1H"]

    direction = "WAIT"
    if score >= 28 and k_bias != "BEAR":
        direction = "LONG"
    elif score <= -28 and k_bias != "BULL":
        direction = "SHORT"

    confidence = min(90, max(30, 48 + abs(score) // 2))
    if (direction == "LONG" and k_bias == "BULL") or (direction == "SHORT" and k_bias == "BEAR"):
        confidence = min(94, confidence + 14)
    elif direction == "WAIT":
        confidence = min(55, max(32, 50 - abs(score) // 3))

    if direction == "LONG":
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
    elif direction == "SHORT":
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
    else:
        entry_low = ind["s1"]
        entry_high = ind["r1"]
        stop_loss = ind["s2"]
        tp1 = ind["r1"]
        tp2 = ind["r2"]
        rr_ratio = 0.0

    dir_cn = {"LONG": "右侧做多", "SHORT": "右侧做空", "WAIT": "观望等待"}[direction]
    risk_note = (
        "橡胶假突破多且夜盘易跳空，单笔仓位≤15%，破止损无条件离场。"
        if direction != "WAIT"
        else "三周期量仓未完全共振，耐心等待放量突破R1或跌破S1再跟进。"
    )

    if direction in ("LONG", "SHORT"):
        summary = (
            f"【{contract} | {dir_cn}】现价{int(p)}，{kronos['kronos_consensus']}({k1h['rhythm']}→{int(k1h['pred_close'])})。\n"
            f"入场:{int(entry_low)}-{int(entry_high)} 止损:{int(stop_loss)} 止盈:T1 {int(tp1)}/T2 {int(tp2)} 盈亏比1:{rr_ratio}\n"
            f"关键位:R1 {int(ind['r1'])}/R2 {int(ind['r2'])} | S1 {int(ind['s1'])}/S2 {int(ind['s2'])}\n"
            f"量仓:{ind['oi_price_state']}/量比{ind['vol_ratio']}x/RSI{ind['rsi_14']}。\n"
            f"风险:{risk_note}"
        )
    else:
        summary = (
            f"【{contract} | {dir_cn}】现价{int(p)}，{kronos['kronos_consensus']}({k1h['rhythm']}→{int(k1h['pred_close'])})。\n"
            f"震荡整理，关注放量破R1 {int(ind['r1'])}做多或破S1 {int(ind['s1'])}跟空。\n"
            f"关键位:R1 {int(ind['r1'])}/R2 {int(ind['r2'])} | S1 {int(ind['s1'])}/S2 {int(ind['s2'])}\n"
            f"量仓:{ind['oi_price_state']}/量比{ind['vol_ratio']}x/RSI{ind['rsi_14']}。\n"
            f"风险:{risk_note}"
        )

    return {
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
        "summary_text": summary[:220],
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


def _call_deepseek(api_key: str, base_url: str, model_name: str, user_prompt: str) -> Dict[str, Any]:
    """调用 DeepSeek OpenAI 兼容接口输出严格 JSON。"""
    endpoint = f"{base_url.rstrip('/')}/chat/completions"
    resp = requests.post(
        endpoint,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": model_name,
            "messages": [
                {"role": "system", "content": LLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": user_prompt
                    + "\n\n请严格输出 JSON 对象，包含字段：direction, confidence, entry_low, entry_high, stop_loss, tp1, tp2, r1, r2, s1, s2, risk_note, summary_text。",
                },
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": 900,
        },
        timeout=45,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {resp.text[:240]}")
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    return _extract_json_object(content)


def _validate_and_merge_llm(
    llm_out: Dict[str, Any], baseline: Dict[str, Any], last_price: float, llm_tag: str
) -> Dict[str, Any]:
    """程序级风控护栏：对大模型输出做 5元/吨取整、几何顺序校验、盈亏比复核与字数截断。"""
    direction = str(llm_out.get("direction", baseline["direction"])).upper()
    if direction not in ("LONG", "SHORT", "WAIT"):
        direction = baseline["direction"]

    confidence = int(max(10, min(95, int(llm_out.get("confidence", baseline["confidence"])))))
    entry_low = round_tick(float(llm_out.get("entry_low", baseline["entry_low"])))
    entry_high = round_tick(float(llm_out.get("entry_high", baseline["entry_high"])))
    if entry_low > entry_high:
        entry_low, entry_high = entry_high, entry_low

    stop_loss = round_tick(float(llm_out.get("stop_loss", baseline["stop_loss"])))
    tp1 = round_tick(float(llm_out.get("tp1", baseline["tp1"])))
    tp2 = round_tick(float(llm_out.get("tp2", baseline["tp2"])))

    r1 = round_tick(float(llm_out.get("r1", baseline["r1"]))) or baseline["r1"]
    r2 = round_tick(float(llm_out.get("r2", baseline["r2"]))) or baseline["r2"]
    s1 = round_tick(float(llm_out.get("s1", baseline["s1"]))) or baseline["s1"]
    s2 = round_tick(float(llm_out.get("s2", baseline["s2"]))) or baseline["s2"]

    # 校验方向与止损/止盈的几何合法性（支持 WAIT 下的条件多/条件空精确点位与真实盈亏比计算）
    rr_ratio = 0.0
    entry_mid = (entry_low + entry_high) / 2.0
    valid_long = (stop_loss > 0) and (stop_loss < entry_low) and (tp1 > entry_high) and (tp2 >= tp1)
    valid_short = (stop_loss > entry_high) and (tp1 > 0) and (tp1 < entry_low) and (tp2 <= tp1)

    if direction == "LONG":
        if not valid_long or abs(entry_mid - last_price) > last_price * 0.06:
            return baseline
        rr_ratio = round((tp1 - entry_mid) / max(entry_mid - stop_loss, 5.0), 2)
    elif direction == "SHORT":
        if not valid_short or abs(entry_mid - last_price) > last_price * 0.06:
            return baseline
        rr_ratio = round((entry_mid - tp1) / max(stop_loss - entry_mid, 5.0), 2)
    else:
        # WAIT 模式下，若大模型给出了合法的条件多/条件空点位，保留精确进出场与盈亏比供手机宫格直接显示
        if valid_long and abs(entry_mid - last_price) <= last_price * 0.08:
            rr_ratio = round((tp1 - entry_mid) / max(entry_mid - stop_loss, 5.0), 2)
        elif valid_short and abs(entry_mid - last_price) <= last_price * 0.08:
            rr_ratio = round((entry_mid - tp1) / max(stop_loss - entry_mid, 5.0), 2)
        else:
            entry_low = baseline["entry_low"]
            entry_high = baseline["entry_high"]
            stop_loss = baseline["stop_loss"]
            tp1 = baseline["tp1"]
            tp2 = baseline["tp2"]
            rr_ratio = baseline["rr_ratio"]

    risk_note = str(llm_out.get("risk_note", baseline["risk_note"])).strip() or baseline["risk_note"]
    summary = str(llm_out.get("summary_text", baseline["summary_text"])).strip() or baseline["summary_text"]
    tag_suffix = f"[{llm_tag}]"
    max_len = 310
    if tag_suffix not in summary:
        if len(summary) + len(tag_suffix) > max_len:
            summary = summary[: max_len - len(tag_suffix) - 1] + "…" + tag_suffix
        else:
            summary = summary + tag_suffix
    elif len(summary) > max_len:
        summary = summary[: max_len - 1] + "…"

    return {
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
        "risk_note": risk_note[:80],
        "summary_text": summary,
        "llm_tag": llm_tag,
    }


def _merge_dual_llm(
    g_plan: Dict[str, Any],
    d_plan: Dict[str, Any],
    contract: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
) -> Dict[str, Any]:
    """融合 Gemini 与 DeepSeek 双模型独立研判：同向取共振，分歧强制转观望防假突破。"""
    dir_map = {"LONG": "多", "SHORT": "空", "WAIT": "观望"}
    g_dir, d_dir = g_plan["direction"], d_plan["direction"]
    g_conf, d_conf = g_plan["confidence"], d_plan["confidence"]

    r1 = round_tick((g_plan["r1"] + d_plan["r1"]) / 2.0)
    r2 = round_tick((g_plan["r2"] + d_plan["r2"]) / 2.0)
    s1 = round_tick((g_plan["s1"] + d_plan["s1"]) / 2.0)
    s2 = round_tick((g_plan["s2"] + d_plan["s2"]) / 2.0)

    if g_dir == d_dir:
        direction = g_dir
        confidence = min(95, int(round((g_conf + d_conf) / 2.0)) + (6 if direction != "WAIT" else 0))

        # 优先采用带有效盈亏比的条件策略点位（两者同向则取稳健均值，WAIT 时优选高盈亏比方案）
        g_is_short = g_plan["stop_loss"] > g_plan["entry_high"] > g_plan["tp1"] > 0
        d_is_short = d_plan["stop_loss"] > d_plan["entry_high"] > d_plan["tp1"] > 0
        g_is_long = 0 < g_plan["stop_loss"] < g_plan["entry_low"] <= g_plan["entry_high"] < g_plan["tp1"]
        d_is_long = 0 < d_plan["stop_loss"] < d_plan["entry_low"] <= d_plan["entry_high"] < d_plan["tp1"]

        if (g_is_long and d_is_long) or (g_is_short and d_is_short):
            entry_low = round_tick((g_plan["entry_low"] + d_plan["entry_low"]) / 2.0)
            entry_high = round_tick((g_plan["entry_high"] + d_plan["entry_high"]) / 2.0)
            if entry_low > entry_high:
                entry_low, entry_high = entry_high, entry_low
            stop_loss = round_tick((g_plan["stop_loss"] + d_plan["stop_loss"]) / 2.0)
            tp1 = round_tick((g_plan["tp1"] + d_plan["tp1"]) / 2.0)
            tp2 = round_tick((g_plan["tp2"] + d_plan["tp2"]) / 2.0)
            entry_mid = (entry_low + entry_high) / 2.0
            if g_is_long:
                rr_ratio = round((tp1 - entry_mid) / max(entry_mid - stop_loss, 5.0), 2)
                cond_side = "条件多"
            else:
                rr_ratio = round((entry_mid - tp1) / max(stop_loss - entry_mid, 5.0), 2)
                cond_side = "条件空"
        else:
            pick = d_plan if d_plan["rr_ratio"] >= g_plan["rr_ratio"] else g_plan
            entry_low, entry_high = pick["entry_low"], pick["entry_high"]
            stop_loss, tp1, tp2, rr_ratio = pick["stop_loss"], pick["tp1"], pick["tp2"], pick["rr_ratio"]
            cond_side = "条件空" if stop_loss > entry_high else ("条件多" if stop_loss < entry_low else "待突破")

        tag = "G+D共振"
        risk_note = d_plan["risk_note"] if len(d_plan["risk_note"]) >= len(g_plan["risk_note"]) else g_plan["risk_note"]
        k15, k1h, k1d = kronos["mtf"]["15m"], kronos["mtf"]["1H"], kronos["mtf"]["1D"]
        alt_plan = (
            f"放量增仓破S1 {int(s1)}跟空或站稳R1 {int(r1)}转多"
            if direction == "WAIT"
            else (f"跌破{int(stop_loss)}无条件止损离场" if direction == "LONG" else f"站上{int(stop_loss)}无条件止损离场")
        )
        if direction in ("LONG", "SHORT"):
            summary = (
                f"【{contract} {dir_map[direction]}·双模共振】现价{int(ind['last_price'])}，"
                f"Gemini({g_conf}%)与DeepSeek({d_conf}%)同向看{dir_map[direction]}。\n"
                f"走势研判：1H {ind['oi_price_state']}（量比{ind['vol_ratio']}x/RSI {ind['rsi_14']}）；"
                f"Kronos-base预测15m {k15['short_label']}({k15['rhythm']}→{int(k15['pred_close'])})、"
                f"1H {k1h['short_label']}({k1h['rhythm']}→{int(k1h['pred_close'])})、1D {k1d['short_label']}({int(k1d['pred_close'])})。\n"
                f"执行策略：进场{int(entry_low)}-{int(entry_high)}，止损{int(stop_loss)}，出场T1 {int(tp1)}/T2 {int(tp2)}（盈亏比1:{rr_ratio}）；{alt_plan}。\n"
                f"关键位：R1 {int(r1)}/R2 {int(r2)} | S1 {int(s1)}/S2 {int(s2)}。\n"
                f"风控：{risk_note} 单笔仓位≤15%，到T1平半仓移保本。[{tag}]"
            )
        else:
            summary = (
                f"【{contract} 观望·{cond_side}预案】现价{int(ind['last_price'])}，"
                f"Gemini({g_conf}%)与DeepSeek({d_conf}%)共振等待右侧确认。\n"
                f"走势研判：1H {ind['oi_price_state']}（量比{ind['vol_ratio']}x/RSI {ind['rsi_14']}）；"
                f"Kronos-base预测15m {k15['short_label']}({k15['rhythm']}→{int(k15['pred_close'])})、"
                f"1H {k1h['short_label']}({k1h['rhythm']}→{int(k1h['pred_close'])})、1D {k1d['short_label']}({int(k1d['pred_close'])})。\n"
                f"首选{cond_side}：进场{int(entry_low)}-{int(entry_high)}，止损{int(stop_loss)}，出场T1 {int(tp1)}/T2 {int(tp2)}（盈亏比1:{rr_ratio}）。备选：{alt_plan}。\n"
                f"关键位：R1 {int(r1)}/R2 {int(r2)} | S1 {int(s1)}/S2 {int(s2)}。\n"
                f"风控：{risk_note} 严禁缩量追单，单笔≤15%，到T1平半移保本。[{tag}]"
            )
    else:
        # 双模型方向分歧：自动降级为观望，但保留优先方案的精确条件进出场点位
        direction = "WAIT"
        confidence = min(50, min(g_conf, d_conf))
        pick = d_plan if (d_plan["rr_ratio"] > g_plan["rr_ratio"]) else g_plan
        if pick["rr_ratio"] > 0:
            entry_low, entry_high = pick["entry_low"], pick["entry_high"]
            stop_loss, tp1, tp2, rr_ratio = pick["stop_loss"], pick["tp1"], pick["tp2"], pick["rr_ratio"]
            cond_side = "条件空" if stop_loss > entry_high else "条件多"
        else:
            entry_low, entry_high, stop_loss, tp1, tp2, rr_ratio = s1, r1, s2, r1, r2, 0.0
            cond_side = "待确认"
        tag = "G+D分歧"
        k15, k1h, k1d = kronos["mtf"]["15m"], kronos["mtf"]["1H"], kronos["mtf"]["1D"]
        risk_note = f"双模型分歧(Gemini看{dir_map[g_dir]}{g_conf}% vs DeepSeek看{dir_map[d_dir]}{d_conf}%)，未共振不赌方向。"
        summary = (
            f"【{contract} 观望·双模分歧】现价{int(ind['last_price'])}，"
            f"Gemini看{dir_map[g_dir]}({g_conf}%) vs DeepSeek看{dir_map[d_dir]}({d_conf}%)。\n"
            f"走势研判：1H {ind['oi_price_state']}（量比{ind['vol_ratio']}x/RSI {ind['rsi_14']}）；"
            f"Kronos-base预测15m {k15['short_label']}({int(k15['pred_close'])})、1H {k1h['short_label']}({k1h['rhythm']}→{int(k1h['pred_close'])})、1D {k1d['short_label']}({int(k1d['pred_close'])})。\n"
            f"参考{cond_side}：进场{int(entry_low)}-{int(entry_high)}，止损{int(stop_loss)}，出场T1 {int(tp1)}/T2 {int(tp2)}（盈亏比1:{rr_ratio}）；未放量增仓前暂观望。\n"
            f"关键位：R1 {int(r1)}/R2 {int(r2)} | S1 {int(s1)}/S2 {int(s2)}。\n"
            f"风控：{risk_note} 单笔≤15%，破止损无条件离场。[{tag}]"
        )

    if len(summary) > 310:
        summary = summary[: 310 - len(tag) - 3] + "…[" + tag + "]"

    return {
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
        "risk_note": risk_note[:80],
        "summary_text": summary,
        "llm_tag": tag,
    }


def run_llm_synthesis(
    contract: str,
    mode: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    baseline: Dict[str, Any],
    provider: str,
) -> Dict[str, Any]:
    """纯 Gemini 研判引擎（默认 gemini-3.5-flash-lite，失败自动回退 gemini-helium，不再调用 DeepSeek）。"""
    if provider == "none":
        return baseline

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    gemini_fb = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-helium").strip()

    if not gemini_key:
        print("[LLM] 未配置 GEMINI_API_KEY，已安全降级为本地多周期量化规则。", flush=True)
        return baseline

    context_payload = {
        "contract": contract,
        "mode": mode,
        "bar_time_cst": ind["bar_time"],
        "last_price": ind["last_price"],
        "tick_size": 5,
        "key_levels_baseline": {"r1": ind["r1"], "r2": ind["r2"], "s1": ind["s1"], "s2": ind["s2"]},
        "multi_timeframe_indicators": ind["tf"],
        "multi_timeframe_kronos_forecast": {
            tf: {k: v for k, v in data.items() if k != "paths"}
            for tf, data in kronos["mtf"].items()
        },
        "rule_engine_baseline": {
            "direction": baseline["direction"],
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
        "请对以下上期所天然橡胶主力（RU）三周期实时指标与 Kronos-base 蒙特卡洛预测分布做专业研判：\n"
        + json.dumps(context_payload, ensure_ascii=False, indent=2)
    )

    models = [gemini_model] + ([gemini_fb] if gemini_fb and gemini_fb != gemini_model else [])
    for m in models:
        try:
            print(f"[LLM] 调用 Gemini:{m}...", flush=True)
            raw = _call_gemini(gemini_key, m, user_prompt)
            plan = _validate_and_merge_llm(raw, baseline, ind["last_price"], "Gemini")
            print(
                f"[LLM Gemini 研判成功] 模型={m} 方向={plan['direction']}({plan['confidence']}%) | {plan['summary_text']}",
                flush=True,
            )
            return plan
        except Exception as exc:
            print(f"[LLM 警告] Gemini:{m} 失败: {exc}", file=sys.stderr, flush=True)

    print("[LLM] Gemini 调用全部失败，已安全降级为本地多周期量化规则。", flush=True)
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
    parser = argparse.ArgumentParser(description="Kronos RU 天然橡胶主力 V2 多周期推演与大模型研判")
    parser.add_argument("--mode", choices=["intraday", "review", "manual"], default="intraday")
    parser.add_argument("--force", action="store_true", help="忽略初筛条件，强制运行多周期 Kronos 并入库")
    parser.add_argument("--allow-duplicate", action="store_true", help="允许对同一根 K 线重复推演并覆盖写入")
    parser.add_argument("--mock", action="store_true", help="使用本地模拟三周期数据离线联调")
    parser.add_argument("--dry-run", action="store_true", help="仅打印结果，不写入 Supabase")
    parser.add_argument(
        "--llm",
        choices=["gemini", "none"],
        default=None,
        help="覆盖环境变量 LLM_PROVIDER（仅支持 gemini 或 none）",
    )
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent / ".env")

    cfg = {
        "lookback_1h": int(os.getenv("LOOKBACK_1H", "480")),
        "pred_len_1h": int(os.getenv("PRED_LEN_1H", "16")),
        "samples_1h": int(os.getenv("SAMPLES_1H", "7")),
        "lookback_15m": int(os.getenv("LOOKBACK_15M", "360")),
        "pred_len_15m": int(os.getenv("PRED_LEN_15M", "16")),
        "samples_15m": int(os.getenv("SAMPLES_15M", "5")),
        "lookback_1d": int(os.getenv("LOOKBACK_1D", "100")),
        "pred_len_1d": int(os.getenv("PRED_LEN_1D", "5")),
        "samples_1d": int(os.getenv("SAMPLES_1D", "5")),
        "temperature": float(os.getenv("TEMPERATURE", "0.75")),
        "top_p": float(os.getenv("TOP_P", "0.9")),
    }

    if args.mock:
        contract, df_15m, df_1h, df_1d = generate_mock_data()
    else:
        tq_user = os.getenv("TQ_USER", "").strip()
        tq_pass = os.getenv("TQ_PASS", "").strip()
        if not tq_user or not tq_pass:
            print("[ERROR] 请配置 TQ_USER 和 TQ_PASS", file=sys.stderr)
            return 1
        contract, df_15m, df_1h, df_1d = fetch_ru_from_tqsdk(
            tq_user,
            tq_pass,
            mode=args.mode,
            bars_15m=max(480, cfg["lookback_15m"] + 40),
            bars_1h=max(512, cfg["lookback_1h"] + 32),
            bars_1d=max(120, cfg["lookback_1d"] + 20),
        )

    ind = compute_mtf_indicators(df_15m, df_1h, df_1d)
    print(
        f"[行情] {contract} @ {ind['bar_time']} 现价={ind['last_price']} "
        f"1H通道={ind['donchian_signal']} 量比={ind['vol_ratio']} "
        f"量仓={ind['oi_price_state']} 综合分={ind['tech_score']} 触发={ind['triggered']}"
    )

    should_run = args.force or (args.mode in ("review", "manual")) or ind["triggered"]
    if not should_run:
        print("[跳过] 盘中三周期均无右侧突破/量仓异动，跳过推演。")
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

    kronos = run_mtf_kronos_forecast(
        df_15m=df_15m,
        df_1h=df_1h,
        df_1d=df_1d,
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
    print("[成功] V2 多周期研判信号已同步写入 Supabase (public.ru_signals)。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
