#!/usr/bin/env python3
"""
Kronos RU 天然橡胶主力合约量化巡检与推演引擎（GCP e2-micro 低内存优化版）
流程：TqSdk 拉取 KQ.m@SHFE.ru -> 右侧趋势初筛 -> 按需加载 Kronos-mini 推演 -> 写入 Supabase
"""

import argparse
import gc
import json
import math
import os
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
RU_MAIN_SYMBOL = "KQ.m@SHFE.ru"
TICK_SIZE = 5.0  # 上期所天然橡胶最小变动价位：5 元/吨


def round_tick(price: float) -> float:
    """按 RU 最小变动价位 5 元/吨取整。"""
    if price is None or math.isnan(price) or math.isinf(price):
        return 0.0
    return float(round(price / TICK_SIZE) * TICK_SIZE)


def now_shanghai() -> datetime:
    return datetime.now(SHANGHAI_TZ)


def generate_mock_data() -> Tuple[str, pd.DataFrame, pd.DataFrame]:
    """生成高仿真 RU 1H + 日线测试数据，用于 --mock 离线联调。"""
    rng = np.random.default_rng(42)
    n_1h = 300
    base_time = now_shanghai().replace(minute=0, second=0, microsecond=0) - timedelta(hours=n_1h)
    times = [base_time + timedelta(hours=i) for i in range(n_1h)]

    prices = [17100.0]
    for i in range(1, n_1h):
        drift = 12.0 if i > n_1h - 12 else 1.5
        step = drift + rng.normal(0, 35.0)
        prices.append(max(14000.0, round_tick(prices[-1] + step)))

    opens = [prices[0]] + prices[:-1]
    closes = prices
    highs = [round_tick(max(o, c) + abs(rng.normal(25, 15))) for o, c in zip(opens, closes)]
    lows = [round_tick(min(o, c) - abs(rng.normal(25, 15))) for o, c in zip(opens, closes)]
    vols = [int(max(800, rng.normal(18000, 4500))) for _ in range(n_1h)]
    vols[-1] = int(np.mean(vols[-21:-1]) * 1.75)  # 模拟末根放量突破
    ois = [int(165000 + i * 35 + rng.normal(0, 400)) for i in range(n_1h)]
    ois[-1] = ois[-2] + 3200  # 模拟增仓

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

    n_1d = 60
    d_times = [base_time.date() - timedelta(days=n_1d - i) for i in range(n_1d)]
    d_close = np.linspace(16400, closes[-1], n_1d)
    df_1d = pd.DataFrame(
        {
            "timestamps": pd.to_datetime(d_times),
            "open": [round_tick(x - 30) for x in d_close],
            "high": [round_tick(x + 160) for x in d_close],
            "low": [round_tick(x - 150) for x in d_close],
            "close": [round_tick(x) for x in d_close],
            "volume": [120000] * n_1d,
            "close_oi": [170000] * n_1d,
        }
    )
    return "SHFE.ru2705", df_1h, df_1d


def fetch_ru_from_tqsdk(
    tq_user: str, tq_pass: str, mode: str, lookback_1h: int = 320
) -> Tuple[str, pd.DataFrame, pd.DataFrame]:
    """通过天勤 TqSdk 免费账号拉取 RU 主力连续 1H 与日线 K 线，并立刻释放连接。"""
    from tqsdk import TqApi, TqAuth  # 延迟导入，便于 --mock 环境免依赖运行

    api = TqApi(auth=TqAuth(tq_user, tq_pass))
    try:
        quote = api.get_quote(RU_MAIN_SYMBOL)
        klines_1h = api.get_kline_serial(RU_MAIN_SYMBOL, 3600, data_length=lookback_1h)
        klines_1d = api.get_kline_serial(RU_MAIN_SYMBOL, 86400, data_length=60)

        deadline = time.time() + 20.0
        while time.time() < deadline:
            api.wait_update(deadline=deadline)
            valid_1h = (klines_1h["datetime"] > 0).sum()
            valid_1d = (klines_1d["datetime"] > 0).sum()
            if valid_1h >= 60 and valid_1d >= 20 and quote.underlying_symbol:
                break

        underlying = quote.underlying_symbol or RU_MAIN_SYMBOL
        df_1h = klines_1h.copy()
        df_1d = klines_1d.copy()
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
        out = pd.DataFrame(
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
        return out

    df_1h = _clean(df_1h)
    df_1d = _clean(df_1d)

    # 盘中整点 +1 分钟触发时，若最后一根 K 线刚刚开盘（不足 45 分钟），剔除未收盘 K 线防重绘
    if mode == "intraday" and len(df_1h) > 30:
        last_ts = df_1h["timestamps"].iloc[-1].to_pydatetime().replace(tzinfo=SHANGHAI_TZ)
        elapsed_min = (now_shanghai() - last_ts).total_seconds() / 60.0
        if 0 <= elapsed_min < 45:
            df_1h = df_1h.iloc[:-1].reset_index(drop=True)

    return underlying, df_1h, df_1d


def compute_indicators(df_1h: pd.DataFrame, df_1d: pd.DataFrame) -> Dict[str, Any]:
    """纯 NumPy/Pandas 计算橡胶右侧趋势确认指标与关键支撑阻力位。"""
    df = df_1h.copy()
    close = df["close"]
    high = df["high"]
    low = df["low"]
    vol = df["volume"]
    oi = df["close_oi"]

    # Donchian(20) 通道（使用前 20 根极值，严格右侧突破判定）
    dc_high_20 = high.shift(1).rolling(20).max()
    dc_low_20 = low.shift(1).rolling(20).min()
    dc_mid_20 = (dc_high_20 + dc_low_20) / 2.0

    # 成交量比
    vol_ma20 = vol.shift(1).rolling(20).mean()
    vol_ratio = (vol / vol_ma20.replace(0, np.nan)).fillna(1.0)

    # 持仓量 OI 变化
    oi_delta_1 = oi - oi.shift(1)
    oi_pct_5 = ((oi / oi.shift(5).replace(0, np.nan)) - 1.0) * 100.0

    # MACD(12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_hist = 2.0 * (dif - dea)

    # RSI(14)
    delta = close.diff()
    gain = delta.clip(lower=0.0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0.0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi_14 = (100.0 - (100.0 / (1.0 + rs))).fillna(50.0)

    # ATR(14)
    prev_close = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_close).abs(),
            (low - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_14 = tr.rolling(14).mean().bfill()

    last_close = float(close.iloc[-1])
    last_dc_h = float(dc_high_20.iloc[-1])
    last_dc_l = float(dc_low_20.iloc[-1])
    last_dc_m = float(dc_mid_20.iloc[-1])
    last_vol_ratio = float(vol_ratio.iloc[-1])
    last_oi_delta = float(oi_delta_1.iloc[-1]) if pd.notna(oi_delta_1.iloc[-1]) else 0.0
    last_oi_pct5 = float(oi_pct_5.iloc[-1]) if pd.notna(oi_pct_5.iloc[-1]) else 0.0
    last_macd = float(macd_hist.iloc[-1])
    prev_macd = float(macd_hist.iloc[-2])
    last_rsi = float(rsi_14.iloc[-1])
    last_atr = max(float(atr_14.iloc[-1]), 40.0)

    # 判定 Donchian 突破状态
    if last_close > last_dc_h:
        donchian_signal = "BREAK_UP"
    elif last_close < last_dc_l:
        donchian_signal = "BREAK_DOWN"
    else:
        donchian_signal = "NONE"

    # 日线趋势背景（EMA20）
    d_ema20 = float(df_1d["close"].ewm(span=20, adjust=False).mean().iloc[-1])
    daily_bull = last_close >= d_ema20

    # 右侧初筛打分（正分偏多，负分偏空）
    score = 0
    if donchian_signal == "BREAK_UP":
        score += 35
    elif donchian_signal == "BREAK_DOWN":
        score -= 35

    if last_macd > 0 and last_macd >= prev_macd:
        score += 18
    elif last_macd < 0 and last_macd <= prev_macd:
        score -= 18

    if last_rsi >= 56:
        score += 12
    elif last_rsi <= 44:
        score -= 12

    if daily_bull:
        score += 10
    else:
        score -= 10

    # 放量 + 增仓强化当前动量方向
    vol_oi_boost = (last_vol_ratio >= 1.3) and (last_oi_delta > 0)
    if vol_oi_boost:
        score += 15 if score >= 0 else -15

    # 是否触发盘中 Kronos 推演：突破通道 或 显著放量动量共振
    triggered = (donchian_signal != "NONE") or (abs(score) >= 35 and last_vol_ratio >= 1.25)

    # 关键位 R1/R2/S1/S2（融合 1H 近期波段 + 日线高低点 + ATR 扩展，按 5 元/吨取整）
    recent_60_high = float(high.tail(60).max())
    recent_60_low = float(low.tail(60).min())
    d_high_20 = float(df_1d["high"].tail(20).max())
    d_low_20 = float(df_1d["low"].tail(20).min())

    r1_raw = max(last_dc_h, last_close + 1.2 * last_atr)
    r2_raw = max(recent_60_high, d_high_20, r1_raw + 1.2 * last_atr)
    s1_raw = min(last_dc_m, last_close - 1.2 * last_atr)
    s2_raw = min(last_dc_l, recent_60_low, d_low_20, s1_raw - 1.2 * last_atr)

    return {
        "bar_time": df["timestamps"].iloc[-1].strftime("%Y-%m-%d %H:%M"),
        "last_price": round_tick(last_close),
        "donchian_signal": donchian_signal,
        "dc_high_20": round_tick(last_dc_h),
        "dc_low_20": round_tick(last_dc_l),
        "dc_mid_20": round_tick(last_dc_m),
        "vol_ratio": round(last_vol_ratio, 2),
        "oi_change": round(last_oi_delta, 1),
        "oi_change_pct": round(last_oi_pct5, 2),
        "macd_hist": round(last_macd, 2),
        "rsi_14": round(last_rsi, 1),
        "atr_14": round_tick(last_atr),
        "daily_bull": daily_bull,
        "tech_score": score,
        "triggered": triggered,
        "r1": round_tick(r1_raw),
        "r2": round_tick(r2_raw),
        "s1": round_tick(s1_raw),
        "s2": round_tick(s2_raw),
    }


def run_kronos_forecast(
    df_1h: pd.DataFrame,
    repo_dir: str,
    model_id: str,
    tokenizer_id: str,
    lookback: int,
    pred_len: int,
    sample_count: int,
    temperature: float,
    top_p: float,
    mock: bool = False,
) -> Dict[str, Any]:
    """
    低内存运行 Kronos-mini：顺序采样 sample_count 次（每次 sample_count=1），
    峰值内存降低约 60%，同时获取多路径共识与中位轨迹。
    """
    last_price = float(df_1h["close"].iloc[-1])

    if mock:
        rng = np.random.default_rng(7)
        paths = []
        for _ in range(sample_count):
            cur = last_price
            arr = []
            for _s in range(pred_len):
                cur = round_tick(cur + rng.normal(28.0, 32.0))
                arr.append(cur)
            paths.append(arr)
        return _summarize_kronos_paths(paths, last_price)

    repo_path = Path(repo_dir)
    if not repo_path.exists():
        raise FileNotFoundError(f"未找到 Kronos 代码目录: {repo_path}，请先执行 setup_gcp.sh")

    if str(repo_path) not in sys.path:
        sys.path.insert(0, str(repo_path))

    import torch
    from model import Kronos, KronosPredictor, KronosTokenizer

    torch.set_num_threads(2)

    tokenizer = KronosTokenizer.from_pretrained(tokenizer_id)
    model = Kronos.from_pretrained(model_id)
    max_ctx = 2048 if "2k" in tokenizer_id.lower() or "mini" in model_id.lower() else 512
    predictor = KronosPredictor(model, tokenizer, device="cpu", max_context=max_ctx)

    use_df = df_1h.tail(min(lookback, len(df_1h))).reset_index(drop=True)
    x_df = use_df[["open", "high", "low", "close", "volume"]].copy()
    x_ts = use_df["timestamps"]
    last_ts = x_ts.iloc[-1]
    y_ts = pd.Series([last_ts + timedelta(hours=i + 1) for i in range(pred_len)])

    close_paths: List[List[float]] = []
    with torch.inference_mode():
        for _ in range(max(1, sample_count)):
            pred_df = predictor.predict(
                df=x_df,
                x_timestamp=x_ts,
                y_timestamp=y_ts,
                pred_len=pred_len,
                T=temperature,
                top_p=top_p,
                sample_count=1,
                verbose=False,
            )
            closes = [round_tick(float(v)) for v in pred_df["close"].tolist()]
            close_paths.append(closes)
            del pred_df
            gc.collect()

    del predictor, model, tokenizer
    gc.collect()
    return _summarize_kronos_paths(close_paths, last_price)


def _summarize_kronos_paths(paths: List[List[float]], last_price: float) -> Dict[str, Any]:
    mat = np.array(paths, dtype=float)  # shape: [sample_count, pred_len]
    n_samples, pred_len = mat.shape
    end_prices = mat[:, -1]

    # 判定每条路径方向（波动超过 0.25% 记为有效涨跌）
    thresh = last_price * 0.0025
    bull_cnt = int(np.sum(end_prices > last_price + thresh))
    bear_cnt = int(np.sum(end_prices < last_price - thresh))

    if bull_cnt > bear_cnt and bull_cnt >= math.ceil(n_samples / 2):
        bias = "BULL"
        consensus = f"{bull_cnt}/{n_samples}看涨"
    elif bear_cnt > bull_cnt and bear_cnt >= math.ceil(n_samples / 2):
        bias = "BEAR"
        consensus = f"{bear_cnt}/{n_samples}看跌"
    else:
        bias = "NEUTRAL"
        consensus = f"{bull_cnt}涨/{bear_cnt}跌"

    median_curve = np.median(mat, axis=0)
    high_curve = np.max(mat, axis=0)
    low_curve = np.min(mat, axis=0)

    chart_points = []
    for idx in range(pred_len):
        chart_points.append(
            {
                "step": idx + 1,
                "close": round_tick(float(median_curve[idx])),
                "high": round_tick(float(high_curve[idx])),
                "low": round_tick(float(low_curve[idx])),
            }
        )

    return {
        "kronos_ran": True,
        "kronos_bias": bias,
        "kronos_consensus": consensus,
        "kronos_pred_close": round_tick(float(median_curve[-1])),
        "kronos_pred_high": round_tick(float(np.max(high_curve))),
        "kronos_pred_low": round_tick(float(np.min(low_curve))),
        "kronos_paths": chart_points,
    }


def build_trade_plan(
    contract: str,
    mode: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
) -> Dict[str, Any]:
    """融合右侧硬指标与 Kronos 推演，生成交易计划与 <=220 字精简战报。"""
    p = ind["last_price"]
    atr = ind["atr_14"]
    score = ind["tech_score"]
    k_bias = kronos["kronos_bias"]

    # 综合决策：严格右侧 + Kronos 不反向才出强信号
    direction = "WAIT"
    if score >= 30 and k_bias != "BEAR":
        direction = "LONG"
    elif score <= -30 and k_bias != "BULL":
        direction = "SHORT"

    confidence = min(92, max(25, 45 + abs(score) // 2))
    if (direction == "LONG" and k_bias == "BULL") or (direction == "SHORT" and k_bias == "BEAR"):
        confidence = min(95, confidence + 15)
    elif direction == "WAIT":
        confidence = min(55, max(30, 50 - abs(score) // 3))

    # 入场、止损、止盈与盈亏比（单向持仓，全按 5 元/吨取整）
    if direction == "LONG":
        entry_low = round_tick(p - 0.35 * atr)
        entry_high = round_tick(p + 0.15 * atr)
        entry_mid = (entry_low + entry_high) / 2.0
        stop_loss = round_tick(min(ind["dc_mid_20"], p - 1.35 * atr))
        if stop_loss >= entry_low:
            stop_loss = round_tick(entry_low - max(1.2 * atr, 80.0))
        risk = max(entry_mid - stop_loss, 50.0)
        tp1 = round_tick(max(entry_mid + 1.8 * risk, kronos.get("kronos_pred_close") or 0))
        tp2 = round_tick(entry_mid + 2.8 * risk)
        rr_ratio = round((tp1 - entry_mid) / risk, 2)
    elif direction == "SHORT":
        entry_low = round_tick(p - 0.15 * atr)
        entry_high = round_tick(p + 0.35 * atr)
        entry_mid = (entry_low + entry_high) / 2.0
        stop_loss = round_tick(max(ind["dc_mid_20"], p + 1.35 * atr))
        if stop_loss <= entry_high:
            stop_loss = round_tick(entry_high + max(1.2 * atr, 80.0))
        risk = max(stop_loss - entry_mid, 50.0)
        pred_c = kronos.get("kronos_pred_close") or entry_mid
        tp1 = round_tick(min(entry_mid - 1.8 * risk, pred_c))
        tp2 = round_tick(entry_mid - 2.8 * risk)
        rr_ratio = round((entry_mid - tp1) / risk, 2)
    else:
        entry_low = ind["s1"]
        entry_high = ind["r1"]
        stop_loss = ind["s2"]
        tp1 = ind["r1"]
        tp2 = ind["r2"]
        rr_ratio = 0.0

    dir_cn = {"LONG": "右侧做多", "SHORT": "右侧做空", "WAIT": "观望等待"}[direction]
    oi_tag = f"增仓{int(ind['oi_change'])}" if ind["oi_change"] >= 0 else f"减仓{int(abs(ind['oi_change']))}"
    risk_note = "橡胶假突破频繁且夜盘易跳空，单笔仓位≤15%，破止损无条件离场。"
    if direction == "WAIT":
        risk_note = "方向与量仓未形成右侧共振，耐心等突破R1或跌破S1后再介入。"

    # 严格控制 <= 220 字
    if direction in ("LONG", "SHORT"):
        summary = (
            f"【{contract} 1H | {dir_cn}】现价{int(p)}，"
            f"Kronos({kronos['kronos_consensus']}→{int(kronos['kronos_pred_close'] or p)})。\n"
            f"入场:{int(entry_low)}-{int(entry_high)} 止损:{int(stop_loss)} "
            f"止盈:T1 {int(tp1)}/T2 {int(tp2)} 盈亏比:1:{rr_ratio}\n"
            f"关键位:R1 {int(ind['r1'])}/R2 {int(ind['r2'])} | S1 {int(ind['s1'])}/S2 {int(ind['s2'])}\n"
            f"量仓:量比{ind['vol_ratio']}x/{oi_tag}/RSI{ind['rsi_14']}。\n"
            f"风险:{risk_note}"
        )
    else:
        summary = (
            f"【{contract} 1H | {dir_cn}】现价{int(p)}，"
            f"Kronos({kronos['kronos_consensus']}→{int(kronos['kronos_pred_close'] or p)})。\n"
            f"区间震荡，关注突破R1 {int(ind['r1'])}追多或跌破S1 {int(ind['s1'])}跟空。\n"
            f"关键位:R1 {int(ind['r1'])}/R2 {int(ind['r2'])} | S1 {int(ind['s1'])}/S2 {int(ind['s2'])}\n"
            f"量仓:量比{ind['vol_ratio']}x/{oi_tag}/RSI{ind['rsi_14']}。\n"
            f"风险:{risk_note}"
        )

    if len(summary) > 220:
        summary = summary[:217] + "..."

    return {
        "bar_time": ind["bar_time"],
        "contract": contract,
        "timeframe": "1H",
        "mode": mode,
        "direction": direction,
        "confidence": int(confidence),
        "last_price": p,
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
        "summary_text": summary,
        "risk_note": risk_note,
    }


def push_to_supabase(url: str, service_key: str, payload: Dict[str, Any]) -> None:
    """直接调用 Supabase PostgREST 写入，自动兼容新版 sb_secret_ 与传统 service_role JWT 密钥。"""
    endpoint = f"{url.rstrip('/')}/rest/v1/ru_signals"
    key = service_key.strip()
    headers = {
        "apikey": key,
        "Content-Type": "application/json",
        "Prefer": "return=minimal",
    }
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
    if resp.status_code not in (200, 201, 204):
        raise RuntimeError(f"Supabase 写入失败 ({resp.status_code}): {resp.text}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Kronos RU 天然橡胶主力合约监控与推演")
    parser.add_argument("--mode", choices=["intraday", "review", "manual"], default="intraday")
    parser.add_argument("--force", action="store_true", help="忽略初筛条件，强制运行 Kronos 并入库")
    parser.add_argument("--mock", action="store_true", help="使用本地模拟数据测试，不连天勤/模型")
    parser.add_argument("--dry-run", action="store_true", help="仅打印结果，不写入 Supabase")
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent / ".env")

    if args.mock:
        contract, df_1h, df_1d = generate_mock_data()
    else:
        tq_user = os.getenv("TQ_USER", "").strip()
        tq_pass = os.getenv("TQ_PASS", "").strip()
        if not tq_user or not tq_pass:
            print("[ERROR] 请在 backend/.env 中配置 TQ_USER 和 TQ_PASS", file=sys.stderr)
            return 1
        contract, df_1h, df_1d = fetch_ru_from_tqsdk(tq_user, tq_pass, mode=args.mode)

    ind = compute_indicators(df_1h, df_1d)
    print(
        f"[行情] {contract} @ {ind['bar_time']} 现价={ind['last_price']} "
        f"Donchian={ind['donchian_signal']} 量比={ind['vol_ratio']} "
        f"OI变化={ind['oi_change']} RSI={ind['rsi_14']} 触发={ind['triggered']}"
    )

    should_run_kronos = args.force or (args.mode in ("review", "manual")) or ind["triggered"]
    if not should_run_kronos:
        print("[跳过] 盘中无右侧突破/异动，未启动 Kronos-mini，节约内存与配额。")
        return 0

    kronos = run_kronos_forecast(
        df_1h=df_1h,
        repo_dir=os.getenv("KRONOS_REPO_DIR", str(Path(__file__).resolve().parent / "Kronos")),
        model_id=os.getenv("KRONOS_MODEL_ID", "NeoQuasar/Kronos-mini"),
        tokenizer_id=os.getenv("KRONOS_TOKENIZER_ID", "NeoQuasar/Kronos-Tokenizer-2k"),
        lookback=int(os.getenv("LOOKBACK_BARS", "240")),
        pred_len=int(os.getenv("PRED_LEN", "8")),
        sample_count=int(os.getenv("SAMPLE_COUNT", "3")),
        temperature=float(os.getenv("TEMPERATURE", "0.8")),
        top_p=float(os.getenv("TOP_P", "0.9")),
        mock=args.mock,
    )

    record = build_trade_plan(contract, args.mode, ind, kronos)
    print("\n--- 精简战报（字数:", len(record["summary_text"]), "）---")
    print(record["summary_text"])
    print("------------------------------------------\n")

    if args.dry_run:
        print("[DRY-RUN] 完整记录 JSON：")
        print(json.dumps(record, ensure_ascii=False, indent=2))
        return 0

    sb_url = os.getenv("SUPABASE_URL", "").strip()
    sb_key = os.getenv("SUPABASE_SERVICE_KEY", "").strip()
    if not sb_url or not sb_key:
        print("[ERROR] 请在 backend/.env 中配置 SUPABASE_URL 和 SUPABASE_SERVICE_KEY", file=sys.stderr)
        return 1

    push_to_supabase(sb_url, sb_key, record)
    print("[成功] 信号已同步写入 Supabase (public.ru_signals)。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
