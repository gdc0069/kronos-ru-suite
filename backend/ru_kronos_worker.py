#!/usr/bin/env python3
"""
Kronos RU 天然橡胶主力合约（KQ.m@SHFE.ru）三周期（15m / 1H / 1D）推演 + Gemini 精准研判引擎
核心配置：
1. 标的：上期所天然橡胶主力连续合约（KQ.m@SHFE.ru，自动映射当前主力合约如 SHFE.ru2705）
2. 三周期协同：15m 定微结构与买点 + 1H 定主趋势与波段 + 1D 定大方向与边界
3. 原始多路径蒙特卡洛采样设计：1H×7路（预测16根）/ 15m×5路（预测12根）/ 1D×5路（预测5根）
4. 接入 Gemini（默认 gemini-3.5-flash-lite，自动回退 gemini-helium）综合量化与预测输出精准结论
5. 严格程序级风控护栏（RU 5元/吨跳动取整、止损止盈几何校验、四态唯一操作定性、精简结果导向）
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
RU_DEFAULT_SYMBOL = "KQ.m@SHFE.ru"
TICK_SIZE = 5.0  # 上期所天然橡胶最小变动价位：5 元/吨

LLM_SYSTEM_PROMPT = """你是顶级实战派上期所天然橡胶（RU 主力合约）多周期期货×期权量化交易决策专家。
你会收到经过精确预计算的七大决策输入：
1) 三周期量化指标（1D 大方向 / 1H 主操作周期 / 15m 进场择时：均线、Donchian 通道、量比、持仓量变化、MACD、RSI、ATR）；
2) 价格空间位置（当前价在 1H 通道内的分位、距 R1/S1 的点数与 ATR 倍数、区间宽度）；
3) 三周期 Kronos-base 蒙特卡洛预测分布与路径拐点（15m 未来3H×5路、1H 未来16H×7路、1D 未来5日×5路 的 P25/P50/P75）；
4) 三周期共振摘要（量化 vs Kronos 方向一致性、放量破位熔断状态 `breakout_conflict`、预期波幅）；
5) 上期所/上期能源四维盘后上下文 `shfe_market_context`（RU/NR/BR 主力强弱与跨品种价差、前20席位龙虎榜净多空边际变化、注册仓单增减、当月产区季节性物候）；
6) 期权链微结构 `options_context`（DTE、活跃带 Call Wall / Put Wall 及持仓占比、Max Pain 最大痛点、PCR、平值 IV、右偏/左偏 IV Skew、负 Gamma 逼空红线 `gamma_trigger` 与高胜率垂直价差参考）；
7) 近期历史信号履约反馈 `recent_signals_feedback`（用于识别 Kronos 连续均值回归误判或前次边界已被突破，及时动态修正策略）。

你的任务：在内部严格执行以下【七维精准决策矩阵】完成综合研判，推演出**未来大概率主路径 vs 尾部风险路径**，**绝对不要输出冗长推导过程或枯燥指标堆砌**，只直接交付清晰、果断、按移动端实战分级样式排版的**最终结论、期货策略与期权策略**。

【内部七维精准决策矩阵（只在脑中执行，严禁长篇复述）】
1. 多周期权重与分工（大周期定势 → 主周期定策略 → 小周期定买点）：
   - 1D（大方向过滤器）：日线与 Kronos 1D 同向时，严禁逆大势重仓开单；若 Kronos 1D P50 与期权 Max Pain / Put Wall 重合，则该区域为中线强引力目标区。
   - 1H（主交易级别）：决定核心操作定性（`stance`）、止损结构位与目标 T1/T2。
   - 15m（精准择时器）：利用 15m 结构与 Kronos 15m 拐点，明确是“等反抽/回踩滞涨企稳后介入”还是“顺势跟随”，拒绝在通道 80%+ 极值位盲目追单。
2. 期权微结构 + 量仓四维共振过滤：
   - **Call Wall 压制与负 Gamma 逼空红线**：当现价逼近活跃带 Call Wall（如 21000）且上方存在右偏 Call Skew、RU-BR 价差逼近 3000、仓单大增时，主路径优先判定为“冲高遇阻回落 / 均值回归”；但必须明确标出 `gamma_trigger`（Call Wall + 50 点）作为尾部逼空翻多红线——一旦放量增仓实体站稳 `gamma_trigger`，严禁硬扛空单或裸卖 Call。
   - **放量增仓破位熔断**：当 `breakout_conflict.active == true`（强放量增仓突破与 Kronos 反向顶牛）时，**严禁输出 `BOTH`（高抛低吸）或逆突破方向的单边反手单**，必须强制降级为 `FLAT`（空仓观望，置信度 <= 55）。
   - **期权策略匹配**：DTE > 30 天时优先用垂直价差（Bear Call Spread / Bull Put Spread）对冲 Theta/Vega 并锁死尾部最大亏损；持期货多单遇 Call Wall 可提示备兑（Covered Call）；处于逼空区则严禁裸卖 Call。
3. 唯一操作定性 `stance`（四选一，严禁自相矛盾）：
   - `LONG`（做多）：只做多、不做空。
   - `SHORT`（做空）：只做空、不做多（含“逢高遇阻试空”主基调）。
   - `BOTH`（多空均可）：1D/1H 震荡且区间空间充足（R1-S1 >= 2×ATR）、无破位熔断，贴边高抛低吸（严禁半山腰给进场价）。
   - `FLAT`（空仓观望）：放量增仓破位熔断、三周期严重撕裂或无盈亏比空间，不开仓，只给向上/向下破位确认价。
4. 点位精修标准：
   - 所有非 0 价格必须是 5 的整数倍；做多满足 `stop_loss < entry_low <= entry_high < tp1 <= tp2`，做空满足 `stop_loss > entry_high >= entry_low > tp1 >= tp2`。
   - 止损设在结构失效位/期权墙外侧留 0.5~1.1×ATR 或 50~65 点缓冲，避开整数关口扫损毛刺。

【输出风格硬性纪律（严格对齐客户端卡片：大概率路径 + 策略 1 和 2 + 期权策略）】
- **零废话、零过程**：严禁指标流水账、表格或免责声明。
- **结构清晰**：
  - `path_headline`：1 句高度凝练的大概率路径标题（≤32字，如：`冲高20800-21000遇阻回落，中线回归20000-20070`）。
  - `primary_prob`：主路径概率整数（55~85）。
  - `primary_path`：1~2 句主路径演绎节奏（如：`短线借增仓试探20800~21000 Call Wall遇阻→小时线拐头下探20350→1~2周着陆20000~20070痛点共振区`）。
  - `alt_path`：1 句尾部风险路径与红线（如：`放量增仓实体站稳21050触发负Gamma逼空，脉冲至21350~21500，空单须无条件止损`）。
  - `option_plan`：1 句可直接执行的期权配合方案（带具体行权价、净权利金/风控特征，无期权数据时写“期权数据暂缺，以期货风控为准”）。
  - `trend_outlook`：严格 1 句话点明现价空间位置与禁忌（若为 `BOTH` 必须包含“高抛低吸”或“多空均可”）。
  - `trading_plan`：**严格只写 1 和 2 两条编号策略**（1. 主推高性价比策略；2. 右侧条件/破位应对策略，含关注区间、止损、T1/T2 与失效红线）。

严格只输出符合指定 Schema 的 JSON 对象，不要输出 Markdown 代码块或额外文字。"""

LLM_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "stance": {
            "type": "string",
            "enum": ["LONG", "SHORT", "BOTH", "FLAT"],
            "description": "唯一操作定性：LONG=做多，SHORT=做空，BOTH=多空均可(高抛低吸)，FLAT=空仓观望",
        },
        "confidence": {"type": "integer", "description": "0-95 综合置信度"},
        "path_headline": {
            "type": "string",
            "description": "一句话大概率路径主结论（<=32字）",
        },
        "primary_prob": {
            "type": "integer",
            "description": "主路径概率（55-85 整数）",
        },
        "primary_path": {
            "type": "string",
            "description": "1-2句主路径分阶段演进节奏（含关键节点价位）",
        },
        "alt_path": {
            "type": "string",
            "description": "1句尾部风险路径与明确触发红线（如负Gamma逼空价位）",
        },
        "option_plan": {
            "type": "string",
            "description": "1句具体可执行的期权策略建议（含行权价与风控）",
        },
        "trend_outlook": {
            "type": "string",
            "description": "1句直给当前价空间分位与核心禁忌（不写指标分析过程）",
        },
        "trading_plan": {
            "type": "string",
            "description": "严格1和2两条编号策略（关注区间、止损、T1/T2与失效红线）",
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
        "path_headline",
        "primary_prob",
        "primary_path",
        "alt_path",
        "option_plan",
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


def generate_mock_data() -> Tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """生成高仿真 RU 主力合约 15m + 1H + 1D 三周期测试数据，用于 --mock 离线联调。"""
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

    df_1h = _make_series(420, 60, 18600.0, 18.0)
    last_p = float(df_1h["close"].iloc[-1])
    df_15m = _make_series(280, 15, last_p - 400.0, 9.0)
    df_15m.loc[df_15m.index[-1], "close"] = last_p
    df_1d = _make_series(120, 1440, 17500.0, 35.0)
    df_1d.loc[df_1d.index[-1], "close"] = last_p
    return "SHFE.ru2705", df_15m, df_1h, df_1d


def fetch_ru_from_tqsdk(
    tq_user: str,
    tq_pass: str,
    mode: str,
    symbol: str = RU_DEFAULT_SYMBOL,
    bars_15m: int = 280,
    bars_1h: int = 432,
    bars_1d: int = 120,
) -> Tuple[str, pd.DataFrame, pd.DataFrame, pd.DataFrame, Dict[str, Any]]:
    """通过天勤 TqSdk 免费账号一次性拉取 RU 主力连续 15m/1H/1D K 线及实时期权链并释放连接。"""
    from tqsdk import TqApi, TqAuth
    from ru_options_context import fetch_ru_options_context

    need_underlying = symbol.startswith("KQ.m@")
    options_ctx: Dict[str, Any] = {"available": False}
    api = TqApi(auth=TqAuth(tq_user, tq_pass))
    try:
        quote = api.get_quote(symbol) if need_underlying else None
        klines_15m = api.get_kline_serial(symbol, 900, data_length=bars_15m)
        klines_1h = api.get_kline_serial(symbol, 3600, data_length=bars_1h)
        klines_1d = api.get_kline_serial(symbol, 86400, data_length=bars_1d)

        deadline = time.time() + 25.0
        while time.time() < deadline:
            api.wait_update(deadline=deadline)
            ok_15m = (klines_15m["datetime"] > 0).sum() >= min(100, bars_15m // 2)
            ok_1h = (klines_1h["datetime"] > 0).sum() >= min(120, bars_1h // 2)
            ok_1d = (klines_1d["datetime"] > 0).sum() >= min(40, bars_1d // 2)
            ok_sym = (not need_underlying) or bool(quote and quote.underlying_symbol)
            if ok_15m and ok_1h and ok_1d and ok_sym:
                break

        contract_name = (
            quote.underlying_symbol if (need_underlying and quote and quote.underlying_symbol) else symbol
        )
        raw_15m = klines_15m.copy()
        raw_1h = klines_1h.copy()
        raw_1d = klines_1d.copy()

        # 同会话顺带拉取实时期权链（失败自动降级 SHFE 官方期权日报）
        valid_1h = raw_1h[(raw_1h["datetime"] > 0) & raw_1h["close"].notna()]
        spot_est = float(valid_1h["close"].iloc[-1]) if not valid_1h.empty else 0.0
        if spot_est > 0:
            options_ctx = fetch_ru_options_context(
                contract_name, spot_est, api=api, now_cst=now_shanghai(), mock=False
            )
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

    return contract_name, df_15m, df_1h, df_1d, options_ctx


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
    """汇总 15m / 1H / 1D 三周期技术面、关键支撑阻力位及价格空间分位。"""
    t15 = analyze_single_timeframe(df_15m, "15m")
    t1h = analyze_single_timeframe(df_1h, "1H")
    t1d = analyze_single_timeframe(df_1d, "1D")

    # 综合三周期技术分（1H为主 55%，1D定方向 25%，15m定节奏 20%）
    mtf_score = int(round(0.55 * t1h["score"] + 0.25 * t1d["score"] + 0.20 * t15["score"]))

    last_close = t1h["last_price"]
    atr_1h = max(t1h["atr_14"], 30.0)
    recent_80_high = float(df_1h["high"].tail(80).max())
    recent_80_low = float(df_1h["low"].tail(80).min())
    d_high_20 = float(df_1d["high"].tail(20).max())
    d_low_20 = float(df_1d["low"].tail(20).min())

    r1_raw = max(t1h["dc_high_20"], last_close + 1.2 * atr_1h)
    r2_raw = max(recent_80_high, d_high_20, r1_raw + 1.3 * atr_1h)
    s1_raw = min(t1h["dc_mid_20"], last_close - 1.2 * atr_1h)
    s2_raw = min(t1h["dc_low_20"], recent_80_low, d_low_20, s1_raw - 1.3 * atr_1h)

    r1 = round_tick(r1_raw)
    r2 = round_tick(r2_raw)
    s1 = round_tick(s1_raw)
    s2 = round_tick(s2_raw)

    # 价格空间位置特征（辅助 Gemini 精准判断贴边低多/高空或半山腰规避）
    dc_span = max(t1h["dc_high_20"] - t1h["dc_low_20"], 5.0)
    ch_pct = round(max(0.0, min(100.0, (last_close - t1h["dc_low_20"]) / dc_span * 100.0)), 1)
    dist_r1 = round(r1 - last_close, 1)
    dist_s1 = round(last_close - s1, 1)
    range_width = round(r1 - s1, 1)
    price_position = {
        "channel_20_percentile_pct": ch_pct,
        "dist_to_r1_pts": dist_r1,
        "dist_to_r1_atr": round(dist_r1 / atr_1h, 2),
        "dist_to_s1_pts": dist_s1,
        "dist_to_s1_atr": round(dist_s1 / atr_1h, 2),
        "r1_s1_width_pts": range_width,
        "r1_s1_width_atr": round(range_width / atr_1h, 2),
    }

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
        "r1": r1,
        "r2": r2,
        "s1": s1,
        "s2": s2,
        "price_position": price_position,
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
    单次加载 Kronos 权重，对 15m / 1H / 1D 三个周期按原始采样设计（1H×7 / 15m×5 / 1D×5）执行多路径蒙特卡洛推演。
    """
    specs = [
        ("15m", df_15m, cfg["lookback_15m"], cfg["pred_len_15m"], cfg["samples_15m"], timedelta(minutes=15), 0.0018),
        ("1H", df_1h, cfg["lookback_1h"], cfg["pred_len_1h"], cfg["samples_1h"], timedelta(hours=1), 0.0025),
        ("1D", df_1d, cfg["lookback_1d"], cfg["pred_len_1d"], cfg["samples_1d"], timedelta(days=1), 0.0050),
    ]
    max_batch = max(1, cfg.get("batch_size", 10))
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
                safe_lb = min(lookback, len(df_tf), max(60, max_ctx - pred_len - 4))
                use_df = df_tf.tail(safe_lb).reset_index(drop=True)
                x_df = use_df[["open", "high", "low", "close", "volume"]].copy()
                x_ts = use_df["timestamps"]
                last_ts = x_ts.iloc[-1]
                y_ts = pd.Series([last_ts + step_td * (i + 1) for i in range(pred_len)])
                last_p = float(use_df["close"].iloc[-1])

                n_samples = max(1, samples)
                close_paths: List[List[float]] = []
                t0 = time.time()
                while len(close_paths) < n_samples:
                    cur_batch = min(max_batch, n_samples - len(close_paths))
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
    path_headline: str = "",
    primary_prob: int = 0,
    option_plan: str = "",
) -> str:
    """组装移动端极简策略卡片（大概率路径标题 + 区间定位 + 策略 1/2 + 期权策略，兼容老版 APK 徽章）。"""
    parts: List[str] = []
    if path_headline:
        prob_tag = f" {primary_prob}%" if primary_prob > 0 else ""
        parts.append(f"【大概率路径{prob_tag}】{path_headline.strip()}")

    outlook_clean = (trend_outlook or "").strip()
    plan_clean = (trading_plan or "").strip()
    if stance == "BOTH" and ("高抛低吸" not in outlook_clean and "多空均可" not in outlook_clean):
        outlook_clean = f"【高抛低吸】{outlook_clean}" if outlook_clean else "【高抛低吸】区间边界操作："
    if outlook_clean:
        parts.append(outlook_clean)
    if plan_clean:
        parts.append(plan_clean)
    if option_plan and option_plan.strip():
        parts.append(f"【期权策略】{option_plan.strip()}")

    return "\n\n".join(parts).strip() or STANCE_LABELS.get(stance, STANCE_LABELS["FLAT"])


def compact_market_context(market_ctx: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """提炼四维现货/价差/仓单/席位摘要供 Supabase 入库与移动端展示。"""
    if not market_ctx or not market_ctx.get("available"):
        return {"available": False}
    spreads = market_ctx.get("cross_spreads", {}) or {}
    ranks = market_ctx.get("top20_ranks", {}) or {}
    receipts = market_ctx.get("receipts", {}) or {}
    ru_dom = (market_ctx.get("dominants", {}) or {}).get("RU", {}) or {}
    ru_contract = str(ru_dom.get("contract", "")).upper()
    ru_rank = ranks.get(ru_contract, {}) if ru_contract else next(
        (v for k, v in ranks.items() if k.startswith("RU")), {}
    )
    ru_rec = next((v for v in receipts.values() if v.get("code") == "RU"), {})
    return {
        "available": True,
        "quotes_date": market_ctx.get("quotes_date"),
        "receipts_date": market_ctx.get("receipts_date"),
        "ru_contract": ru_contract,
        "ru_settle": ru_dom.get("settle"),
        "ru_br_spread": spreads.get("RU_minus_BR"),
        "ru_nr_spread": spreads.get("RU_minus_NR"),
        "ru_01_05": spreads.get("RU_01_minus_05"),
        "ru_05_09": spreads.get("RU_05_minus_09"),
        "ru_warrant_tons": ru_rec.get("total_warrant"),
        "ru_warrant_chg": ru_rec.get("daily_change"),
        "top20_net_long": ru_rank.get("top20_net_long"),
        "top20_net_long_chg": ru_rank.get("top20_net_long_chg"),
        "top20_bias": ru_rank.get("bias"),
        "seasonality": market_ctx.get("seasonality", ""),
    }


def compact_options_context(options_ctx: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """提炼期权微结构摘要（移除冗长全链，保留客户端看板与风控所需全部核心字段）。"""
    if not options_ctx or not options_ctx.get("available"):
        return {"available": False}
    keep_keys = [
        "available", "source", "trade_date", "contract", "spot_price", "dte",
        "total_call_oi", "total_put_oi", "pcr_oi", "full_pcr_oi", "call_to_put_ratio",
        "call_wall", "call_wall_oi", "call_wall_oi_chg", "call_wall_share_pct",
        "call_wall_delta", "call_wall_iv", "call_wall_2", "macro_call_wall",
        "put_wall", "put_wall_oi", "put_wall_oi_chg", "put_wall_share_pct", "macro_put_wall",
        "max_pain", "full_max_pain", "max_pain_payout_wan",
        "atm_strike", "atm_iv", "call_skew", "skew_label",
        "gamma_trigger", "put_break_trigger", "gamma_regime", "gamma_regime_label",
        "suggested_strategy",
    ]
    return {k: options_ctx[k] for k in keep_keys if k in options_ctx}


def build_key_watch_levels(
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    options_ctx: Optional[Dict[str, Any]],
    plan_levels: Dict[str, Any],
) -> List[Dict[str, Any]]:
    """生成有序重要盯盘位置清单，供客户端看板与 ru_key_level_watcher.py 定时推送使用。"""
    levels: List[Dict[str, Any]] = []
    seen = set()

    def _add(lv: Any, tag: str, label: str, priority: str = "HIGH") -> None:
        try:
            v = round_tick(float(lv))
        except Exception:
            return
        if v <= 0 or (tag, v) in seen:
            return
        seen.add((tag, v))
        levels.append({"level": int(v), "tag": tag, "label": label, "priority": priority})

    if options_ctx and options_ctx.get("available"):
        _add(options_ctx.get("gamma_trigger"), "GAMMA_BREAK", f"负Gamma逼空翻多红线(破Call Wall+50)", "CRITICAL")
        _add(
            options_ctx.get("call_wall"),
            "CALL_WALL",
            f"Call Wall强压制({options_ctx.get('call_wall_oi', 0)}手)",
            "HIGH",
        )
        _add(options_ctx.get("max_pain"), "MAX_PAIN", "期权最大痛点(中线引力位)", "HIGH")
        _add(
            options_ctx.get("put_wall"),
            "PUT_WALL",
            f"Put Wall托底支撑({options_ctx.get('put_wall_oi', 0)}手)",
            "HIGH",
        )

    _add(plan_levels.get("r1") or ind.get("r1"), "R1", "1H通道上轨阻力R1", "HIGH")
    _add(plan_levels.get("s1") or ind.get("s1"), "S1", "1H通道下轨支撑S1", "HIGH")
    if plan_levels.get("stop_loss", 0) > 0:
        _add(plan_levels["stop_loss"], "SL", "策略防守止损位", "CRITICAL")
    if plan_levels.get("tp1", 0) > 0:
        _add(plan_levels["tp1"], "TP1", "策略第一目标位T1", "HIGH")
    k1d = (kronos.get("mtf") or {}).get("1D") or {}
    if k1d.get("pred_close"):
        _add(k1d["pred_close"], "KRONOS_1D_P50", "Kronos日线5日中位目标", "INFO")

    levels.sort(key=lambda x: x["level"], reverse=True)
    return levels


def build_default_path_forecast(
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    options_ctx: Optional[Dict[str, Any]],
    market_ctx: Optional[Dict[str, Any]],
    stance: str,
) -> Dict[str, Any]:
    """基于三周期 Kronos + 期权墙 + 四维现货构造确定性的未来大概率路径基准。"""
    p = int(round(ind["last_price"]))
    r1 = int(round(ind["r1"]))
    s1 = int(round(ind["s1"]))
    k1h_p50 = int(round(kronos["mtf"]["1H"]["pred_close"]))
    k1d_p50 = int(round(kronos["mtf"]["1D"]["pred_close"]))
    k_bias = kronos["kronos_bias"]
    opt_ok = bool(options_ctx and options_ctx.get("available"))
    cw = int(options_ctx["call_wall"]) if opt_ok else r1
    gt = int(options_ctx["gamma_trigger"]) if opt_ok else int(round_tick(r1 + 50))
    mp = int(options_ctx["max_pain"]) if opt_ok else k1d_p50
    pw = int(options_ctx["put_wall"]) if opt_ok else s1
    opt_brief = (options_ctx.get("suggested_strategy", {}) or {}).get("brief", "") if opt_ok else ""

    if k_bias == "BEAR" or (opt_ok and options_ctx.get("gamma_regime") == "CALL_WALL_PINNING"):
        prob = 72 if (opt_ok and k_bias == "BEAR") else 65
        target_low = min(mp, k1d_p50)
        target_high = max(mp, k1d_p50)
        headline = f"冲高{min(r1, cw)}-{cw}遇阻回落，中线回归{target_low}-{target_high}"
        primary_path = (
            f"短线借惯性试探 {min(r1, cw)}~{cw} 强压区滞涨 → "
            f"1H 拐头回测 {k1h_p50} → 1~2周向痛点/日线中位 {target_low}~{target_high} 均值回归。"
        )
        alt_path = f"若放量增仓实体站稳 {gt}，触发负Gamma挤压脉冲至 {int(round_tick(cw + 500))}，空单须立即止损。"
        regime = "冲高遇阻/均值回归"
    elif k_bias == "BULL" or (opt_ok and options_ctx.get("gamma_regime") == "PUT_WALL_SUPPORT"):
        prob = 70 if (opt_ok and k_bias == "BULL") else 64
        headline = f"回踩{s1}企稳走强，上看{max(r1, k1h_p50)}-{cw}"
        primary_path = (
            f"短线回踩 {s1} 附近获支撑 → 顺势推升测试 1H 目标 {k1h_p50} → 中线剑指 {cw} 期权阻力墙。"
        )
        alt_path = f"若放量跌破 {int(round_tick(min(s1, pw) - 50))}，多头结构破坏转弱下探 {int(round(ind['s2']))}。"
        regime = "回踩企稳/震荡上行"
    else:
        prob = 62
        headline = f"{s1}-{r1} 区间拉锯，等待破位方向选择"
        primary_path = f"价格在 {s1}~{r1} 间反复震荡消化筹码，1H 中位锚定 {k1h_p50}、期权痛点 {mp}。"
        alt_path = f"向上放量破 {gt} 转逼空走强；向下放量破 {int(round_tick(s1 - 50))} 转单边回调。"
        regime = "区间震荡博弈"

    return {
        "headline": headline,
        "primary_prob": prob,
        "primary_path": primary_path,
        "alt_prob": 100 - prob,
        "alt_path": alt_path,
        "option_plan": opt_brief or "期权数据暂缺，以期货关键位风控为主。",
        "regime": regime,
    }


def stance_to_direction(stance: str) -> str:
    """将四态定性映射为数据库 direction 字段：LONG / SHORT / BOTH / WAIT(对应 FLAT)。"""
    st = (stance or "FLAT").upper().strip()
    if st in ("LONG", "SHORT", "BOTH"):
        return st
    return "WAIT"


def detect_breakout_conflict(ind: Dict[str, Any], kronos: Dict[str, Any]) -> Dict[str, Any]:
    """
    放量增仓真突破 vs Kronos 反向顶牛熔断检测：
    当 1H 出现 Donchian 破位 + 强放量(量比>=1.8) + 显著增仓(单根>=3000手或5根增仓>=2.5%)，
    却与 Kronos 综合方向相反时，严禁降级为 BOTH 高抛低吸或逆势反手，必须强制熔断为 FLAT 观望。
    """
    dc_sig = str(ind.get("donchian_signal", "NONE")).upper()
    vol_ratio = float(ind.get("vol_ratio", 0.0) or 0.0)
    oi_chg = float(ind.get("oi_change", 0.0) or 0.0)
    oi_pct = float(ind.get("oi_change_pct", 0.0) or 0.0)
    k_bias = str(kronos.get("kronos_bias", "NEUTRAL")).upper()

    strong_flow = (vol_ratio >= 1.8) and (oi_chg >= 3000.0 or oi_pct >= 2.5)
    if dc_sig == "BREAK_UP" and strong_flow and k_bias == "BEAR":
        return {
            "active": True,
            "type": "BULL_BREAKOUT_VS_KRONOS_BEAR",
            "blocked_stances": ["BOTH", "SHORT"],
            "max_confidence": 55,
            "warning": "放量增仓向上突破与模型看跌顶牛，触发熔断观望：严禁逆势挂边界空单，待站稳确认或回踩企稳后再顺势应对。",
        }
    if dc_sig == "BREAK_DOWN" and strong_flow and k_bias == "BULL":
        return {
            "active": True,
            "type": "BEAR_BREAKOUT_VS_KRONOS_BULL",
            "blocked_stances": ["BOTH", "LONG"],
            "max_confidence": 55,
            "warning": "放量增仓向下破位与模型看涨顶牛，触发熔断观望：严禁逆势挂边界多单，待反抽受阻或跌破确认后再顺势应对。",
        }
    return {
        "active": False,
        "type": "NONE",
        "blocked_stances": [],
        "max_confidence": 95,
        "warning": "",
    }


def build_rule_baseline(
    contract: str,
    mode: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    options_ctx: Optional[Dict[str, Any]] = None,
    market_ctx: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """规则引擎基准方案（作为无大模型或 API 超时时的零故障兜底）。"""
    p = ind["last_price"]
    atr = ind["atr_14"]
    score = ind["tech_score"]
    k_bias = kronos["kronos_bias"]
    k1h = kronos["mtf"]["1H"]
    conflict = detect_breakout_conflict(ind, kronos)

    stance = "FLAT"
    if conflict["active"]:
        stance = "FLAT"
    elif score >= 28 and k_bias != "BEAR":
        stance = "LONG"
    elif score <= -28 and k_bias != "BULL":
        stance = "SHORT"
    elif (ind["r1"] - ind["s1"]) >= max(2.0 * atr, 220.0):
        stance = "BOTH"

    direction = stance_to_direction(stance)

    confidence = min(90, max(35, 50 + abs(score) // 2))
    if conflict["active"]:
        confidence = min(conflict["max_confidence"], 50)
    elif (stance == "LONG" and k_bias == "BULL") or (stance == "SHORT" and k_bias == "BEAR"):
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
        if conflict["active"]:
            if conflict["type"] == "BULL_BREAKOUT_VS_KRONOS_BEAR":
                trend_outlook = f"资金放量增仓上破但短线波动加剧，暂保持空仓观察 {int(ind['r1'])} 站稳与 {int(ind['s1'])} 回踩表现。"
                trading_plan = (
                    f"• 当前触发破位熔断，暂不开仓，严禁逆势挂高空单\n"
                    f"• 若放量站稳 {int(ind['r1'])} 上方或缩量回踩 {int(ind['s1'])} 企稳，再顺势低多"
                )
            else:
                trend_outlook = f"资金放量增仓下破但短线波动加剧，暂保持空仓观察 {int(ind['s1'])} 承压与 {int(ind['r1'])} 反抽表现。"
                trading_plan = (
                    f"• 当前触发破位熔断，暂不开仓，严禁逆势挂低多单\n"
                    f"• 若放量跌破 {int(ind['s1'])} 下方或缩量反抽 {int(ind['r1'])} 受阻，再顺势高空"
                )
            risk_note = conflict["warning"]
        else:
            trend_outlook = f"方向暂不明朗（{k1h['rhythm']}），缺乏高盈亏比单边空间。"
            trading_plan = (
                f"• 当前不开仓，保持空仓等待方向选择\n"
                f"• 站稳 {int(ind['r1'])} 上方再看多，跌破 {int(ind['s1'])} 下方再看空"
            )
            risk_note = "无明确优势不开仓，严防假突破与夜盘跳空。"

    path_fc = build_default_path_forecast(ind, kronos, options_ctx, market_ctx, stance)
    summary = _format_conclusion_text(
        stance,
        trend_outlook,
        trading_plan,
        ind["r1"],
        ind["r2"],
        ind["s1"],
        ind["s2"],
        path_headline=path_fc["headline"],
        primary_prob=path_fc["primary_prob"],
        option_plan=path_fc["option_plan"],
    )

    plan_out = {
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
        "path_forecast": path_fc,
        "llm_tag": "规则引擎",
    }
    path_fc["key_watch_levels"] = build_key_watch_levels(ind, kronos, options_ctx, plan_out)
    return plan_out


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
    llm_out: Dict[str, Any],
    baseline: Dict[str, Any],
    last_price: float,
    llm_tag: str,
    conflict: Optional[Dict[str, Any]] = None,
    ind: Optional[Dict[str, Any]] = None,
    kronos: Optional[Dict[str, Any]] = None,
    options_ctx: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """程序级风控护栏：5元/吨取整、几何校验、放量破位熔断、四态定性映射与极简结果格式化（不限字数不截断）。"""
    stance = str(llm_out.get("stance", baseline.get("stance", "FLAT"))).upper().strip()
    if stance not in ("LONG", "SHORT", "BOTH", "FLAT"):
        stance = baseline.get("stance", "FLAT")

    confidence = int(max(10, min(95, int(llm_out.get("confidence", baseline["confidence"])))))

    # 放量增仓破位熔断护栏：即使模型试图输出 BOTH 高抛低吸或逆突破反手，程序级强制降级为 FLAT
    conflict_triggered = False
    if conflict and conflict.get("active"):
        confidence = min(confidence, int(conflict.get("max_confidence", 55)))
        if stance in conflict.get("blocked_stances", []):
            stance = "FLAT"
            conflict_triggered = True

    direction = stance_to_direction(stance)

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

    base_pf = dict(baseline.get("path_forecast") or {})
    p_headline = str(llm_out.get("path_headline", "")).strip() or base_pf.get("headline", "")
    raw_prob = llm_out.get("primary_prob")
    try:
        p_prob = int(max(50, min(88, int(raw_prob)))) if raw_prob is not None else int(base_pf.get("primary_prob", 65))
    except Exception:
        p_prob = int(base_pf.get("primary_prob", 65))
    p_primary = str(llm_out.get("primary_path", "")).strip() or base_pf.get("primary_path", "")
    p_alt = str(llm_out.get("alt_path", "")).strip() or base_pf.get("alt_path", "")
    p_opt = str(llm_out.get("option_plan", "")).strip() or base_pf.get("option_plan", "")

    path_forecast = {
        "headline": p_headline,
        "primary_prob": p_prob,
        "primary_path": p_primary,
        "alt_prob": 100 - p_prob,
        "alt_path": p_alt,
        "option_plan": p_opt,
        "regime": base_pf.get("regime", ""),
    }

    if conflict_triggered:
        # 被熔断拦截时，改用安全观望方案，避免残余逆势挂单指令出现在战报中
        summary = baseline["summary_text"]
        risk_note = conflict["warning"]
        path_forecast["primary_prob"] = min(55, path_forecast["primary_prob"])
        path_forecast["alt_prob"] = 100 - path_forecast["primary_prob"]
    elif trend_outlook and trading_plan:
        if conflict and conflict.get("active") and conflict.get("warning") not in risk_note:
            risk_note = conflict["warning"]
        summary = _format_conclusion_text(
            stance,
            trend_outlook,
            trading_plan,
            r1,
            r2,
            s1,
            s2,
            path_headline=p_headline,
            primary_prob=p_prob,
            option_plan=p_opt,
        )
    else:
        summary = baseline["summary_text"]

    merged = {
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
        "path_forecast": path_forecast,
        "llm_tag": llm_tag,
    }
    if ind and kronos:
        path_forecast["key_watch_levels"] = build_key_watch_levels(ind, kronos, options_ctx, merged)
    else:
        path_forecast["key_watch_levels"] = base_pf.get("key_watch_levels", [])
    return merged


def run_llm_synthesis(
    contract: str,
    mode: str,
    ind: Dict[str, Any],
    kronos: Dict[str, Any],
    baseline: Dict[str, Any],
    provider: str,
    market_ctx: Optional[Dict[str, Any]] = None,
    options_ctx: Optional[Dict[str, Any]] = None,
    recent_signals: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """纯 Gemini 三周期精准研判引擎（默认 gemini-3.5-flash-lite，失败自动回退 gemini-helium）。"""
    if provider == "none":
        return baseline

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
    gemini_fb = os.getenv("GEMINI_FALLBACK_MODEL", "gemini-helium").strip()

    if not gemini_key:
        print("[LLM] 未配置 GEMINI_API_KEY，已安全降级为本地多周期量化规则。", flush=True)
        return baseline

    def _pick_waypoints(tf_data: Dict[str, Any], steps: Tuple[int, ...]) -> List[Dict[str, Any]]:
        pts = tf_data.get("paths", [])
        if not pts:
            return []
        target_steps = set(steps) | {len(pts)}
        return [pt for pt in pts if pt["step"] in target_steps]

    k15 = kronos["mtf"]["15m"]
    k1h = kronos["mtf"]["1H"]
    k1d = kronos["mtf"]["1D"]
    t15, t1h, t1d = ind["tf"]["15m"], ind["tf"]["1H"], ind["tf"]["1D"]
    last_p = ind["last_price"]
    atr_1h = max(ind["atr_14"], 30.0)
    conflict = detect_breakout_conflict(ind, kronos)

    def _score_dir(sc: int) -> str:
        return "BULL" if sc >= 15 else ("BEAR" if sc <= -15 else "NEUTRAL")

    alignment_summary = {
        "quant_direction_by_tf": {
            "1D": _score_dir(t1d["score"]),
            "1H": _score_dir(t1h["score"]),
            "15m": _score_dir(t15["score"]),
            "mtf_weighted_score": ind["tech_score"],
        },
        "kronos_direction_by_tf": {
            "1D": k1d["bias"],
            "1H": k1h["bias"],
            "15m": k15["bias"],
            "kronos_overall_bias": kronos["kronos_bias"],
        },
        "breakout_conflict": conflict,
        "kronos_1h_expected_move_pts": round(k1h["pred_close"] - last_p, 1),
        "kronos_1h_expected_move_atr": round((k1h["pred_close"] - last_p) / atr_1h, 2),
        "kronos_1h_p25_p75_spread_pts": round(k1h["pred_p75"] - k1h["pred_p25"], 1),
        "kronos_15m_early_bias": k15["rhythm"],
        "kronos_1d_macro_bias": f"{k1d['short_label']}({k1d['rhythm']}→{int(k1d['pred_close'])})",
    }

    context_payload = {
        "contract": contract,
        "mode": mode,
        "bar_time_cst": ind["bar_time"],
        "last_price": last_p,
        "tick_size": 5,
        "key_levels_baseline": {"r1": ind["r1"], "r2": ind["r2"], "s1": ind["s1"], "s2": ind["s2"]},
        "price_position": ind["price_position"],
        "alignment_summary": alignment_summary,
        "shfe_market_context": market_ctx or {"available": False},
        "options_context": options_ctx or {"available": False},
        "recent_signals_feedback": recent_signals or [],
        "indicators_mtf": ind["tf"],
        "kronos_mtf_forecast": {
            tf: {k: v for k, v in data.items() if k != "paths"}
            for tf, data in kronos["mtf"].items()
        },
        "kronos_waypoints": {
            "15m": _pick_waypoints(k15, (1, 4, 8, 12)),
            "1H": _pick_waypoints(k1h, (1, 4, 8, 12, 16)),
            "1D": _pick_waypoints(k1d, (1, 3, 5)),
        },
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
        f"请综合以下上期所天然橡胶主力合约（{contract}）三周期（15m/1H/1D）量化指标、Kronos-base 路径分布、"
        "上期所四维行情/龙虎榜/仓单上下文、期权链微结构（Call/Put Wall、Max Pain、PCR、IV Skew、负Gamma红线）与近期历史信号反馈，"
        "按七维决策矩阵严格研判，直接交付未来大概率路径预测（主路径% vs 尾部风险）、唯一操作定性、期货策略与期权策略：\n"
        + json.dumps(context_payload, ensure_ascii=False, indent=2)
    )

    models = [gemini_model] + ([gemini_fb] if gemini_fb and gemini_fb != gemini_model else [])
    for m in models:
        try:
            print(f"[LLM] 调用 Gemini:{m}...", flush=True)
            raw = _call_gemini(gemini_key, m, user_prompt)
            plan = _validate_and_merge_llm(
                raw,
                baseline,
                ind["last_price"],
                "Gemini",
                conflict=conflict,
                ind=ind,
                kronos=kronos,
                options_ctx=options_ctx,
            )
            print(
                f"[LLM Gemini 研判成功] 模型={m} 定性={plan['stance']}({plan['confidence']}%) | "
                + plan["summary_text"].replace("\n", " / "),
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
    options_ctx: Optional[Dict[str, Any]] = None,
    market_ctx: Optional[Dict[str, Any]] = None,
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
        "options_context": compact_options_context(options_ctx),
        "path_forecast": plan.get("path_forecast") or {},
        "market_context": compact_market_context(market_ctx),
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


def fetch_recent_signals_from_supabase(
    url: str, api_key: str, current_price: float, limit: int = 3
) -> List[Dict[str, Any]]:
    """拉取最近 N 条历史信号并与当前价对比，辅助 Gemini 识别 Kronos 均值回归偏差并动态修偏。"""
    base = url.rstrip("/")
    endpoint = f"{base}/rest/v1/ru_signals"
    headers = _supabase_headers(api_key)
    try:
        resp = requests.get(
            endpoint,
            headers=headers,
            params={
                "select": "id,bar_time,contract,direction,confidence,last_price,entry_low,entry_high,kronos_bias,kronos_pred_close",
                "order": "created_at.desc,id.desc",
                "limit": str(limit),
            },
            timeout=10,
        )
        if resp.status_code != 200:
            return []
        rows = resp.json()
        if not isinstance(rows, list):
            return []
        feedback = []
        for r in rows:
            sig_p = float(r.get("last_price") or 0)
            pred_c = float(r.get("kronos_pred_close") or 0)
            feedback.append({
                "id": r.get("id"),
                "bar_time": r.get("bar_time"),
                "direction": r.get("direction"),
                "signal_price": sig_p,
                "kronos_bias": r.get("kronos_bias"),
                "kronos_pred_close": pred_c,
                "actual_move_since_signal_pts": round(current_price - sig_p, 1) if sig_p > 0 else 0.0,
                "pred_error_pts": round(current_price - pred_c, 1) if pred_c > 0 else 0.0,
            })
        return feedback
    except Exception as exc:
        print(f"[历史反馈警告] 拉取近期信号失败（忽略继续）: {exc}", file=sys.stderr, flush=True)
        return []


def push_to_supabase(url: str, service_key: str, payload: Dict[str, Any], max_history: int = 5) -> None:
    """直接调用 Supabase PostgREST 写入，自动按同 K 线去重并仅保留最新 max_history 条。"""
    base = url.rstrip("/")
    endpoint = f"{base}/rest/v1/ru_signals"
    headers = _supabase_headers(service_key)
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=15)
    if (
        resp.status_code == 400
        and payload.get("direction") == "BOTH"
        and ("23514" in resp.text or "direction" in resp.text)
    ):
        # 兼容尚未执行 supabase/migrate_add_both_direction.sql 的旧表约束，自动降级为 WAIT 重试
        fallback_payload = dict(payload)
        fallback_payload["direction"] = "WAIT"
        print(
            "[兼容提示] Supabase 仍为旧版 direction 约束（不含 BOTH），已自动兼容写入 WAIT。"
            "建议在 SQL Editor 执行 supabase/migrate_add_both_direction.sql 以正式启用 BOTH 状态。",
            file=sys.stderr,
            flush=True,
        )
        resp = requests.post(endpoint, headers=headers, json=fallback_payload, timeout=15)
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
    parser = argparse.ArgumentParser(description="Kronos RU 天然橡胶主力合约三周期推演与 Gemini 精准研判")
    parser.add_argument("--mode", choices=["intraday", "review", "manual"], default="intraday")
    parser.add_argument("--force", action="store_true", help="忽略初筛条件，强制运行三周期 Kronos 并入库")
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

    ru_symbol = os.getenv("RU_SYMBOL", RU_DEFAULT_SYMBOL).strip() or RU_DEFAULT_SYMBOL
    cfg = {
        "lookback_1h": int(os.getenv("LOOKBACK_1H", "360")),
        "pred_len_1h": int(os.getenv("PRED_LEN_1H", "16")),
        "samples_1h": int(os.getenv("SAMPLES_1H", "7")),
        "lookback_15m": int(os.getenv("LOOKBACK_15M", "240")),
        "pred_len_15m": int(os.getenv("PRED_LEN_15M", "12")),
        "samples_15m": int(os.getenv("SAMPLES_15M", "5")),
        "lookback_1d": int(os.getenv("LOOKBACK_1D", "100")),
        "pred_len_1d": int(os.getenv("PRED_LEN_1D", "5")),
        "samples_1d": int(os.getenv("SAMPLES_1D", "5")),
        "batch_size": int(os.getenv("KRONOS_BATCH_SIZE", "10")),
        "temperature": float(os.getenv("TEMPERATURE", "0.75")),
        "top_p": float(os.getenv("TOP_P", "0.9")),
    }

    options_ctx: Dict[str, Any] = {"available": False}
    if args.mock:
        contract, df_15m, df_1h, df_1d = generate_mock_data()
        from ru_options_context import fetch_ru_options_context

        options_ctx = fetch_ru_options_context(
            contract, float(df_1h["close"].iloc[-1]), now_cst=now_shanghai(), mock=True
        )
    else:
        tq_user = os.getenv("TQ_USER", "").strip()
        tq_pass = os.getenv("TQ_PASS", "").strip()
        if not tq_user or not tq_pass:
            print("[ERROR] 请配置 TQ_USER 和 TQ_PASS", file=sys.stderr)
            return 1
        contract, df_15m, df_1h, df_1d, options_ctx = fetch_ru_from_tqsdk(
            tq_user,
            tq_pass,
            mode=args.mode,
            symbol=ru_symbol,
            bars_15m=max(280, cfg["lookback_15m"] + 40),
            bars_1h=max(400, cfg["lookback_1h"] + 32),
            bars_1d=max(120, cfg["lookback_1d"] + 20),
        )

    ind = compute_mtf_indicators(df_15m, df_1h, df_1d)
    print(
        f"[行情] {contract} (15m×{len(df_15m)} / 1H×{len(df_1h)} / 1D×{len(df_1d)}) @ {ind['bar_time']} "
        f"现价={ind['last_price']} 1H通道={ind['donchian_signal']} 量比={ind['vol_ratio']} "
        f"量仓={ind['oi_price_state']} 综合分={ind['tech_score']} 触发={ind['triggered']}",
        flush=True,
    )

    should_run = args.force or (args.mode in ("review", "manual")) or ind["triggered"]
    if not should_run:
        print("[跳过] 盘中三周期均无右侧突破/量仓异动，跳过推演。", flush=True)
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

    market_ctx: Dict[str, Any] = {"available": False}
    if not args.mock:
        try:
            from shfe_market_context import fetch_shfe_market_context

            market_ctx = fetch_shfe_market_context(now_shanghai())
            if market_ctx.get("available"):
                print(
                    f"[四维上下文] 日报={market_ctx.get('quotes_date')} "
                    f"价差={market_ctx.get('cross_spreads')} 仓单日期={market_ctx.get('receipts_date')}",
                    flush=True,
                )
        except Exception as exc:
            print(f"[四维上下文警告] 抓取上期所日报失败（降级继续）: {exc}", file=sys.stderr, flush=True)

        if not options_ctx.get("available"):
            try:
                from ru_options_context import fetch_ru_options_context

                options_ctx = fetch_ru_options_context(contract, ind["last_price"], now_cst=now_shanghai(), mock=False)
            except Exception as exc:
                print(f"[期权上下文警告] 抓取期权链失败（降级继续）: {exc}", file=sys.stderr, flush=True)

    if options_ctx.get("available"):
        print(
            f"[期权微结构] 来源={options_ctx.get('source')} DTE={options_ctx.get('dte')}天 "
            f"CallWall={options_ctx.get('call_wall')}({options_ctx.get('call_wall_oi')}手) "
            f"PutWall={options_ctx.get('put_wall')}({options_ctx.get('put_wall_oi')}手) "
            f"MaxPain={options_ctx.get('max_pain')} PCR={options_ctx.get('pcr_oi')} "
            f"ATM_IV={options_ctx.get('atm_iv')}% Gamma红线={options_ctx.get('gamma_trigger')}",
            flush=True,
        )

    baseline = build_rule_baseline(
        contract, args.mode, ind, kronos, options_ctx=options_ctx, market_ctx=market_ctx
    )

    recent_signals: List[Dict[str, Any]] = []
    if not args.mock and sb_url and sb_key:
        recent_signals = fetch_recent_signals_from_supabase(sb_url, sb_key, ind["last_price"], limit=3)

    llm_provider = args.llm or os.getenv("LLM_PROVIDER", "gemini").strip().lower()
    final_plan = run_llm_synthesis(
        contract,
        args.mode,
        ind,
        kronos,
        baseline,
        llm_provider,
        market_ctx=market_ctx,
        options_ctx=options_ctx,
        recent_signals=recent_signals,
    )

    record = build_final_record(
        contract,
        args.mode,
        ind,
        kronos,
        final_plan,
        options_ctx=options_ctx,
        market_ctx=market_ctx,
    )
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
    print("[成功] 三周期主力合约推演信号已同步写入 Supabase (public.ru_signals)。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
