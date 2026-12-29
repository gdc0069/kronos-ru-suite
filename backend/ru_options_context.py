#!/usr/bin/env python3
"""
上期所天然橡胶（RU）期权链微结构与 Greeks 分析模块（零第三方数值依赖）
功能：
1. 双源自动抓取主力期权链：
   - 优先：天勤 TqSdk 实时盘口（盘中实时价格/持仓/成交量/到期日）
   - 兜底：上期所官方盘后期权日报（shfe.com.cn option kx{YYYYMMDD}.dat）
2. 纯标准库 Black-76 定价与牛顿-二分隐含波动率（IV）、Delta、Gamma 计算
3. 提取核心期权结构指标：
   - Call Wall / Put Wall（最大持仓阻力与支撑墙及占比）
   - Max Pain（期权最大痛点，卖方总赔付最小点）
   - PCR(OI) / 平值 IV / Call Skew（右偏逼空溢价识别）
   - Gamma Regime（Call Wall 压制 Pinning / 负 Gamma 逼空红线 / Put Wall 托底）
   - 自动匹配高胜率期权垂直价差方案（Bear Call Spread / Bull Put Spread）
"""

import calendar
import datetime
import json
import math
import re
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

SHANGHAI_TZ = datetime.timezone(datetime.timedelta(hours=8))
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://www.shfe.com.cn/",
}
CONTRACT_MULTIPLIER = 10.0  # 上期所 RU 期权合约乘数：10 吨/手
RISK_FREE_RATE = 0.02
TICK_SIZE = 5.0


def _round_tick(price: float) -> float:
    if price is None or math.isnan(price) or math.isinf(price):
        return 0.0
    return float(round(price / TICK_SIZE) * TICK_SIZE)


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in ("-", "--", "nan", "NaN", "None"):
        return None
    try:
        v = float(s)
        return None if (math.isnan(v) or math.isinf(v)) else v
    except ValueError:
        return None


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_pdf(x: float) -> float:
    return math.exp(-0.5 * x * x) / math.sqrt(2.0 * math.pi)


def black76_price_greeks(
    f_price: float,
    strike: float,
    t_years: float,
    r: float,
    sigma: float,
    is_call: bool,
) -> Tuple[float, float, float, float]:
    """Black-76 期货期权定价，返回 (price, delta, gamma, vega)。"""
    if f_price <= 0 or strike <= 0 or t_years <= 0 or sigma <= 0:
        intrinsic = max(0.0, f_price - strike) if is_call else max(0.0, strike - f_price)
        delta = (1.0 if f_price > strike else 0.0) if is_call else (-1.0 if f_price < strike else 0.0)
        return intrinsic, delta, 0.0, 0.0

    sqrt_t = math.sqrt(t_years)
    vol_t = sigma * sqrt_t
    df = math.exp(-r * t_years)
    d1 = (math.log(f_price / strike) + 0.5 * sigma * sigma * t_years) / vol_t
    d2 = d1 - vol_t

    nd1 = _norm_cdf(d1)
    nd2 = _norm_cdf(d2)
    pdf1 = _norm_pdf(d1)

    if is_call:
        price = df * (f_price * nd1 - strike * nd2)
        delta = df * nd1
    else:
        price = df * (strike * (1.0 - nd2) - f_price * (1.0 - nd1))
        delta = -df * (1.0 - nd1)

    gamma = df * pdf1 / (f_price * vol_t)
    vega = df * f_price * pdf1 * sqrt_t
    return price, delta, gamma, vega


def implied_volatility_b76(
    market_price: float,
    f_price: float,
    strike: float,
    t_years: float,
    r: float,
    is_call: bool,
) -> Optional[float]:
    """用二分法反推 Black-76 隐含波动率（小数形式，如 0.238 表示 23.8%）。"""
    if market_price <= 0 or f_price <= 0 or strike <= 0 or t_years <= 0:
        return None
    df = math.exp(-r * t_years)
    intrinsic = df * (max(0.0, f_price - strike) if is_call else max(0.0, strike - f_price))
    if market_price <= intrinsic + 1e-6:
        return None

    lo, hi = 0.03, 2.00
    p_lo = black76_price_greeks(f_price, strike, t_years, r, lo, is_call)[0]
    p_hi = black76_price_greeks(f_price, strike, t_years, r, hi, is_call)[0]
    if market_price < p_lo or market_price > p_hi:
        return None

    for _ in range(40):
        mid = 0.5 * (lo + hi)
        p_mid = black76_price_greeks(f_price, strike, t_years, r, mid, is_call)[0]
        if abs(p_mid - market_price) < 0.05:
            return mid
        if p_mid < market_price:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


def normalize_ru_contract(contract: str) -> str:
    """将 SHFE.ru2705 / RU2705 / ru2705 规范为小写短代码如 ru2705。"""
    s = (contract or "").strip()
    if "." in s:
        s = s.split(".")[-1]
    m = re.search(r"(ru\d{4})", s, flags=re.I)
    return m.group(1).lower() if m else "ru2705"


def estimate_ru_option_expiry(short_contract: str, now_date: datetime.date) -> datetime.date:
    """
    估算上期所 RU 期权到期日：交割月前一个月的倒数第 5 个交易日（近似倒数第 5 个工作日）。
    例如 ru2705 -> 2027年4月倒数第5个工作日（2027-04-26）。
    """
    m = re.match(r"ru(\d{2})(\d{2})", short_contract.lower())
    if not m:
        return now_date + datetime.timedelta(days=90)
    yy = 2000 + int(m.group(1))
    mm = int(m.group(2))
    exp_y, exp_m = (yy - 1, 12) if mm == 1 else (yy, mm - 1)
    last_day = calendar.monthrange(exp_y, exp_m)[1]
    workdays = [
        datetime.date(exp_y, exp_m, d)
        for d in range(1, last_day + 1)
        if datetime.date(exp_y, exp_m, d).weekday() < 5
    ]
    if len(workdays) >= 5:
        return workdays[-5]
    return datetime.date(exp_y, exp_m, max(1, last_day - 5))


def _fetch_shfe_option_json(base_date: datetime.date, max_backtrack: int = 7) -> Tuple[str, Dict[str, Any]]:
    last_err = ""
    for offset in range(max_backtrack + 1):
        d = base_date - datetime.timedelta(days=offset)
        if d.weekday() >= 5 and offset > 0:
            continue
        ds = d.strftime("%Y%m%d")
        url = f"https://www.shfe.com.cn/data/tradedata/option/dailydata/kx{ds}.dat"
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=8) as resp:
                txt = resp.read().decode("utf-8", errors="replace")
            if txt and txt.lstrip().startswith("{"):
                return ds, json.loads(txt)
        except Exception as exc:
            last_err = str(exc)
    raise RuntimeError(last_err or "未获取到上期所期权日报")


def _extract_rows_from_shfe(
    short_contract: str, base_date: datetime.date
) -> Tuple[str, List[Dict[str, Any]]]:
    trade_date, payload = _fetch_shfe_option_json(base_date)
    raw_list = payload.get("o_curinstrument", [])
    rows: List[Dict[str, Any]] = []
    target_lower = short_contract.lower()

    for r in raw_list:
        under = str(r.get("UNDERLYINGINSTRID", "")).strip().lower()
        inst = str(r.get("INSTRUMENTID", "")).strip()
        if under != target_lower and not inst.lower().startswith(target_lower):
            continue
        strike = _to_float(r.get("STRIKEPRICE"))
        if strike is None or strike <= 0:
            m_k = re.search(r"[CP](\d+)$", inst, flags=re.I)
            strike = float(m_k.group(1)) if m_k else None
        if not strike:
            continue

        opt_type = str(r.get("OPTIONSTYPE", "")).strip()
        if opt_type == "1" or re.search(r"C\d+$", inst, flags=re.I):
            side = "C"
        elif opt_type == "2" or re.search(r"P\d+$", inst, flags=re.I):
            side = "P"
        else:
            continue

        px = (
            _to_float(r.get("CLOSEPRICE"))
            or _to_float(r.get("SETTLEMENTPRICE"))
            or _to_float(r.get("PRESETTLEMENTPRICE"))
            or 0.0
        )
        rows.append(
            {
                "symbol": f"SHFE.{inst}",
                "strike": float(strike),
                "side": side,
                "price": float(px),
                "oi": float(_to_float(r.get("OPENINTEREST")) or 0.0),
                "oi_chg": float(_to_float(r.get("OPENINTERESTCHG")) or 0.0),
                "volume": float(_to_float(r.get("VOLUME")) or 0.0),
                "exchange_delta": _to_float(r.get("DELTA")),
                "expire_date": None,
            }
        )
    return trade_date, rows


def _extract_rows_from_tqsdk(
    api: Any, contract: str, spot_price: float
) -> Tuple[List[Dict[str, Any]], Optional[datetime.date]]:
    """通过已建立的 TqApi 实例快速拉取标的期权链实时盘口（仅聚焦现价 ±2500 活跃区间）。"""
    short_c = normalize_ru_contract(contract)
    full_under = f"SHFE.{short_c}"
    symbols: List[str] = []

    try:
        if hasattr(api, "query_options"):
            queried = api.query_options(underlying_symbol=full_under, expired=False)
            if queried:
                symbols = [str(s) for s in queried]
    except Exception:
        symbols = []

    if not symbols:
        # 按 RU 标准 250 元行权间距构造现价 ±2500 活跃行权价网格
        center = int(round(spot_price / 250.0) * 250)
        for k in range(max(10000, center - 2500), center + 2750, 250):
            symbols.append(f"{full_under}C{k}")
            symbols.append(f"{full_under}P{k}")
    else:
        # 过滤至现价 ±2750 范围，避免订阅过多深度虚实值导致超时
        filtered = []
        for s in symbols:
            m = re.search(r"([CP])(\d+)$", s, flags=re.I)
            if m:
                k = float(m.group(2))
                if abs(k - spot_price) <= 2750:
                    filtered.append(s)
        if filtered:
            symbols = filtered

    quotes: Dict[str, Any] = {}
    for s in symbols:
        try:
            quotes[s] = api.get_quote(s)
        except Exception:
            continue
    if not quotes:
        return [], None

    deadline = time.time() + 6.0
    while time.time() < deadline:
        api.wait_update(deadline=deadline)
        ready = sum(
            1
            for q in quotes.values()
            if (_to_float(getattr(q, "open_interest", None)) is not None)
            and (
                (_to_float(getattr(q, "last_price", None)) or 0) > 0
                or (_to_float(getattr(q, "settlement", None)) or 0) > 0
                or (_to_float(getattr(q, "pre_settlement", None)) or 0) > 0
            )
        )
        if ready >= max(6, int(len(quotes) * 0.65)):
            break

    rows: List[Dict[str, Any]] = []
    expire_dt: Optional[datetime.date] = None
    for sym, q in quotes.items():
        m = re.search(r"([CP])(\d+)$", sym, flags=re.I)
        if not m:
            continue
        side = m.group(1).upper()
        strike = float(m.group(2))
        px = (
            _to_float(getattr(q, "last_price", None))
            or _to_float(getattr(q, "settlement", None))
            or _to_float(getattr(q, "pre_settlement", None))
            or 0.0
        )
        oi = float(_to_float(getattr(q, "open_interest", None)) or 0.0)
        pre_oi = _to_float(getattr(q, "pre_open_interest", None))
        oi_chg = (oi - pre_oi) if pre_oi is not None else 0.0
        vol = float(_to_float(getattr(q, "volume", None)) or 0.0)

        exp_ts = _to_float(getattr(q, "expire_datetime", None))
        if exp_ts and exp_ts > 1e8 and expire_dt is None:
            try:
                expire_dt = datetime.datetime.fromtimestamp(exp_ts, tz=SHANGHAI_TZ).date()
            except Exception:
                pass

        rows.append(
            {
                "symbol": sym,
                "strike": strike,
                "side": side,
                "price": float(px),
                "oi": oi,
                "oi_chg": float(oi_chg),
                "volume": vol,
                "exchange_delta": None,
                "expire_date": expire_dt,
            }
        )
    return rows, expire_dt


def _build_mock_option_rows(short_contract: str, spot_price: float, dte: int) -> List[Dict[str, Any]]:
    """生成贴合 RU2705 真实结构的离线仿真期权链，用于 --mock 联调。"""
    t_yr = max(dte, 1) / 365.0
    center = int(round(spot_price / 250.0) * 250)
    strikes = list(range(center - 1500, center + 2000, 250))
    call_wall_k = int(round((spot_price + 360) / 250.0) * 250)
    put_wall_k = int(round((spot_price - 640) / 250.0) * 250)

    rows: List[Dict[str, Any]] = []
    for k in strikes:
        # 右偏波动率曲面（虚值 Call IV 抬升）
        iv_c = 0.233 + max(0.0, (k - spot_price) / 10000.0) * 0.09
        iv_p = 0.236 + max(0.0, (spot_price - k) / 10000.0) * 0.02
        c_px, c_d, _, _ = black76_price_greeks(spot_price, k, t_yr, RISK_FREE_RATE, iv_c, True)
        p_px, p_d, _, _ = black76_price_greeks(spot_price, k, t_yr, RISK_FREE_RATE, iv_p, False)

        c_oi = 3190.0 if k == call_wall_k else (950.0 if k == put_wall_k else 420.0)
        p_oi = 382.0 if k == put_wall_k else (240.0 if abs(k - spot_price) <= 500 else 65.0)
        rows.append(
            {
                "symbol": f"SHFE.{short_contract}C{k}",
                "strike": float(k),
                "side": "C",
                "price": round(c_px, 1),
                "oi": c_oi,
                "oi_chg": 210.0 if k == call_wall_k else 15.0,
                "volume": c_oi * 0.35,
                "exchange_delta": c_d,
                "expire_date": None,
            }
        )
        rows.append(
            {
                "symbol": f"SHFE.{short_contract}P{k}",
                "strike": float(k),
                "side": "P",
                "price": round(p_px, 1),
                "oi": p_oi,
                "oi_chg": 25.0 if k == put_wall_k else 5.0,
                "volume": p_oi * 0.25,
                "exchange_delta": p_d,
                "expire_date": None,
            }
        )
    return rows


def analyze_options_chain(
    short_contract: str,
    spot_price: float,
    rows: List[Dict[str, Any]],
    dte: int,
    source: str,
    trade_date: str,
) -> Dict[str, Any]:
    """根据期权链原始报价计算全套微结构指标与期权策略参考。"""
    if not rows or spot_price <= 0:
        return {"available": False, "source": source, "contract": short_contract.upper()}

    t_years = max(dte, 1) / 365.0
    by_strike: Dict[float, Dict[str, Any]] = {}
    total_call_oi = 0.0
    total_put_oi = 0.0
    total_call_vol = 0.0
    total_put_vol = 0.0

    for r in rows:
        k = float(r["strike"])
        side = r["side"]
        is_call = side == "C"
        px = float(r.get("price") or 0.0)
        oi = float(r.get("oi") or 0.0)
        oi_chg = float(r.get("oi_chg") or 0.0)
        vol = float(r.get("volume") or 0.0)

        iv = implied_volatility_b76(px, spot_price, k, t_years, RISK_FREE_RATE, is_call) if px > 0 else None
        use_iv = iv if iv is not None else 0.24
        theo_px, delta, gamma, _ = black76_price_greeks(
            spot_price, k, t_years, RISK_FREE_RATE, use_iv, is_call
        )
        if r.get("exchange_delta") is not None and iv is None:
            delta = float(r["exchange_delta"])

        entry = by_strike.setdefault(k, {"strike": k, "C": None, "P": None})
        entry[side] = {
            "symbol": r["symbol"],
            "price": round(px if px > 0 else theo_px, 1),
            "oi": int(round(oi)),
            "oi_chg": int(round(oi_chg)),
            "volume": int(round(vol)),
            "iv_pct": round(iv * 100.0, 2) if iv is not None else None,
            "delta": round(delta, 3),
            "gamma": round(gamma, 6),
        }
        if is_call:
            total_call_oi += oi
            total_call_vol += vol
        else:
            total_put_oi += oi
            total_put_vol += vol

    if total_call_oi + total_put_oi <= 0:
        return {"available": False, "source": source, "contract": short_contract.upper()}

    strikes = sorted(by_strike.keys())
    pcr_oi = round(total_put_oi / total_call_oi, 3) if total_call_oi > 0 else 0.0
    call_put_ratio = round(total_call_oi / total_put_oi, 2) if total_put_oi > 0 else 0.0

    # Call Wall（优先现价上方或平值附近；若无则取全局最大 Call OI）
    call_items = [
        (k, v["C"]) for k, v in by_strike.items() if v["C"] is not None and v["C"]["oi"] > 0
    ]
    put_items = [
        (k, v["P"]) for k, v in by_strike.items() if v["P"] is not None and v["P"]["oi"] > 0
    ]
    if not call_items or not put_items:
        return {"available": False, "source": source, "contract": short_contract.upper()}

    # 区分「活跃 Gamma 交易带（现价 ±8% 约 ±1650点）」与「全链宏观期权墙」
    # 深度虚值（如 23000 Call / 18000 Put）Gamma 很低，真正主导 1~2 周短中线压制/托底的是活跃带最大持仓墙
    active_band = max(1500.0, round(spot_price * 0.08 / 250.0) * 250.0)
    near_calls = [x for x in call_items if (spot_price - 250) <= x[0] <= (spot_price + active_band)]
    near_puts = [x for x in put_items if (spot_price - active_band) <= x[0] <= (spot_price + 250)]

    above_calls = [x for x in call_items if x[0] >= spot_price - 250]
    below_puts = [x for x in put_items if x[0] <= spot_price + 250]

    # 活跃带 Call Wall / Put Wall（短中线核心 Gamma 压制与支撑墙）
    cw_k, cw_data = max(near_calls or above_calls or call_items, key=lambda x: x[1]["oi"])
    near_call_total = sum(x[1]["oi"] for x in near_calls) if near_calls else total_call_oi
    near_put_total = sum(x[1]["oi"] for x in near_puts) if near_puts else total_put_oi
    near_pcr_oi = round(near_put_total / near_call_total, 3) if near_call_total > 0 else pcr_oi
    cw_share = round(cw_data["oi"] / max(near_call_total, 1.0) * 100.0, 1)

    higher_near_calls = [x for x in (near_calls or above_calls) if x[0] > cw_k]
    cw2_k, _ = (
        max(higher_near_calls, key=lambda x: x[1]["oi"]) if higher_near_calls else (cw_k + 500.0, None)
    )

    pw_k, pw_data = max(near_puts or below_puts or put_items, key=lambda x: x[1]["oi"])
    pw_share = round(pw_data["oi"] / max(near_put_total, 1.0) * 100.0, 1)

    # 全链宏观极值墙（用于识别远端大边界）
    macro_cw_k, macro_cw_data = max(above_calls or call_items, key=lambda x: x[1]["oi"])
    macro_pw_k, macro_pw_data = max(below_puts or put_items, key=lambda x: x[1]["oi"])

    # Max Pain：同时计算活跃带痛点与全链痛点
    def _calc_max_pain(target_strikes: List[float]) -> Tuple[float, float]:
        best_k = target_strikes[0]
        best_pay = float("inf")
        sub_set = set(target_strikes)
        for s_k in target_strikes:
            payout = 0.0
            for k in sub_set:
                v = by_strike[k]
                if v["C"] and s_k > k:
                    payout += (s_k - k) * v["C"]["oi"] * CONTRACT_MULTIPLIER
                if v["P"] and s_k < k:
                    payout += (k - s_k) * v["P"]["oi"] * CONTRACT_MULTIPLIER
            if payout < best_pay:
                best_pay = payout
                best_k = s_k
        return best_k, best_pay

    active_strikes = [k for k in strikes if abs(k - spot_price) <= active_band] or strikes
    best_mp_k, best_mp_payout = _calc_max_pain(active_strikes)
    full_mp_k, _ = _calc_max_pain(strikes)

    # ATM IV 与 IV Skew
    atm_k = min(strikes, key=lambda k: abs(k - spot_price))
    atm_ivs = [
        by_strike[atm_k][side]["iv_pct"]
        for side in ("C", "P")
        if by_strike[atm_k][side] and by_strike[atm_k][side]["iv_pct"] is not None
    ]
    atm_iv = round(sum(atm_ivs) / len(atm_ivs), 2) if atm_ivs else 23.5

    otm_call_ivs = [
        v["C"]["iv_pct"]
        for k, v in by_strike.items()
        if spot_price + 500 <= k <= spot_price + 2000
        and v["C"]
        and v["C"]["iv_pct"] is not None
        and v["C"]["oi"] >= 20
    ]
    otm_put_ivs = [
        v["P"]["iv_pct"]
        for k, v in by_strike.items()
        if spot_price - 2000 <= k <= spot_price - 500
        and v["P"]
        and v["P"]["iv_pct"] is not None
        and v["P"]["oi"] >= 20
    ]
    otm_call_iv = round(sum(otm_call_ivs) / len(otm_call_ivs), 2) if otm_call_ivs else atm_iv
    otm_put_iv = round(sum(otm_put_ivs) / len(otm_put_ivs), 2) if otm_put_ivs else atm_iv
    call_skew = round(otm_call_iv - atm_iv, 2)
    put_skew = round(otm_put_iv - atm_iv, 2)

    if call_skew >= 0.45:
        skew_label = f"右偏(+{call_skew:.2f}%,上方存逼空溢价)"
    elif put_skew >= 0.60:
        skew_label = f"左偏(+{put_skew:.2f}%,下方避险溢价)"
    else:
        skew_label = "微笑均衡"

    # Gamma 临界红线与 Regime
    gamma_trigger = _round_tick(cw_k + 50.0)
    put_break_trigger = _round_tick(pw_k - 50.0)
    if spot_price >= gamma_trigger:
        gamma_regime = "GAMMA_SQUEEZE_UP"
        gamma_regime_label = f"已破 Call Wall({int(cw_k)}) 逼空红线，警惕负 Gamma 加速上冲"
    elif (cw_k - 400.0) <= spot_price < gamma_trigger and cw_share >= 18.0:
        gamma_regime = "CALL_WALL_PINNING"
        gamma_regime_label = f"逼近 {int(cw_k)} Call Wall({cw_data['oi']}手/占{cw_share}%) 强压制区"
    elif pw_k <= spot_price <= (pw_k + 300.0):
        gamma_regime = "PUT_WALL_SUPPORT"
        gamma_regime_label = f"贴近 {int(pw_k)} Put Wall({pw_data['oi']}手) 托底支撑区"
    else:
        gamma_regime = "RANGE_NEUTRAL"
        gamma_regime_label = f"位于 Put Wall({int(pw_k)}) ~ Call Wall({int(cw_k)}) 区间内"

    # 自动匹配高胜率期权策略参考（熊市看涨价差 / 牛市看跌价差）
    suggested_strategy: Dict[str, Any] = {}
    prot_call_k = _round_tick(cw_k + 500.0)
    prot_call = by_strike.get(prot_call_k, {}).get("C")
    if prot_call is None:
        # 找上方最近可保护腿
        cands = [k for k in strikes if k >= cw_k + 250 and by_strike[k]["C"]]
        if cands:
            prot_call_k = cands[0]
            prot_call = by_strike[prot_call_k]["C"]

    if gamma_regime == "GAMMA_SQUEEZE_UP":
        suggested_strategy = {
            "name": "防逼空警告（禁裸卖Call）",
            "short_leg": "",
            "long_leg": f"{short_contract.upper()}C{int(cw_k)}",
            "net_credit": 0.0,
            "max_loss": 0.0,
            "brief": f"已站上 {int(gamma_trigger)} 负Gamma区，严禁裸卖Call；若持期货空单须止损或买 C{int(cw_k)} 锁尾险。",
        }
    elif prot_call is not None and (gamma_regime == "CALL_WALL_PINNING" or (near_pcr_oi < 0.55 and spot_price >= best_mp_k + 150)):
        sell_px = float(cw_data["price"])
        buy_px = float(prot_call["price"])
        net_credit = round(max(0.0, sell_px - buy_px), 1)
        width = float(prot_call_k - cw_k)
        max_loss_pts = round(max(0.0, width - net_credit), 1)
        suggested_strategy = {
            "name": "熊市看涨价差 (Bear Call)",
            "short_leg": f"{short_contract.upper()}C{int(cw_k)}",
            "long_leg": f"{short_contract.upper()}C{int(prot_call_k)}",
            "net_credit": net_credit,
            "net_credit_cny": int(round(net_credit * CONTRACT_MULTIPLIER)),
            "max_loss_cny": int(round(max_loss_pts * CONTRACT_MULTIPLIER)),
            "breakeven": _round_tick(cw_k + net_credit),
            "brief": (
                f"卖 {short_contract.upper()}C{int(cw_k)}({sell_px:.0f}) + 买 C{int(prot_call_k)}({buy_px:.0f})，"
                f"净收≈{net_credit:.0f}点({int(round(net_credit * CONTRACT_MULTIPLIER))}元/手)，"
                f"最大亏锁死{int(round(max_loss_pts * CONTRACT_MULTIPLIER))}元/手，不破{int(cw_k)}全吃权利金。"
            ),
        }
    else:
        prot_put_k = _round_tick(pw_k - 500.0)
        prot_put = by_strike.get(prot_put_k, {}).get("P")
        if prot_put is None:
            cands = [k for k in reversed(strikes) if k <= pw_k - 250 and by_strike[k]["P"]]
            if cands:
                prot_put_k = cands[0]
                prot_put = by_strike[prot_put_k]["P"]
        if prot_put is not None:
            sell_px = float(pw_data["price"])
            buy_px = float(prot_put["price"])
            net_credit = round(max(0.0, sell_px - buy_px), 1)
            width = float(pw_k - prot_put_k)
            max_loss_pts = round(max(0.0, width - net_credit), 1)
            suggested_strategy = {
                "name": "牛市看跌价差 (Bull Put)",
                "short_leg": f"{short_contract.upper()}P{int(pw_k)}",
                "long_leg": f"{short_contract.upper()}P{int(prot_put_k)}",
                "net_credit": net_credit,
                "net_credit_cny": int(round(net_credit * CONTRACT_MULTIPLIER)),
                "max_loss_cny": int(round(max_loss_pts * CONTRACT_MULTIPLIER)),
                "breakeven": _round_tick(pw_k - net_credit),
                "brief": (
                    f"卖 {short_contract.upper()}P{int(pw_k)}({sell_px:.0f}) + 买 P{int(prot_put_k)}({buy_px:.0f})，"
                    f"净收≈{net_credit:.0f}点({int(round(net_credit * CONTRACT_MULTIPLIER))}元/手)，"
                    f"守住{int(pw_k)}支撑墙全吃权利金。"
                ),
            }

    # 精选现价周边核心行权价供模型与日志查看
    focus_strikes = [k for k in strikes if abs(k - spot_price) <= 1250]
    strikes_top = []
    for k in focus_strikes:
        c = by_strike[k]["C"]
        p = by_strike[k]["P"]
        strikes_top.append(
            {
                "strike": int(k),
                "call_oi": c["oi"] if c else 0,
                "call_iv": c["iv_pct"] if c else None,
                "call_px": c["price"] if c else None,
                "call_delta": c["delta"] if c else None,
                "put_oi": p["oi"] if p else 0,
                "put_iv": p["iv_pct"] if p else None,
                "put_px": p["price"] if p else None,
            }
        )

    return {
        "available": True,
        "source": source,
        "trade_date": trade_date,
        "contract": short_contract.upper(),
        "spot_price": _round_tick(spot_price),
        "dte": int(dte),
        "total_call_oi": int(round(total_call_oi)),
        "total_put_oi": int(round(total_put_oi)),
        "pcr_oi": near_pcr_oi,
        "full_pcr_oi": pcr_oi,
        "call_to_put_ratio": round(near_call_total / max(near_put_total, 1.0), 2),
        "call_wall": int(cw_k),
        "call_wall_oi": cw_data["oi"],
        "call_wall_oi_chg": cw_data["oi_chg"],
        "call_wall_share_pct": cw_share,
        "call_wall_delta": cw_data["delta"],
        "call_wall_iv": cw_data["iv_pct"],
        "call_wall_2": int(cw2_k),
        "macro_call_wall": int(macro_cw_k),
        "macro_call_wall_oi": macro_cw_data["oi"],
        "put_wall": int(pw_k),
        "put_wall_oi": pw_data["oi"],
        "put_wall_oi_chg": pw_data["oi_chg"],
        "put_wall_share_pct": pw_share,
        "macro_put_wall": int(macro_pw_k),
        "macro_put_wall_oi": macro_pw_data["oi"],
        "max_pain": int(best_mp_k),
        "full_max_pain": int(full_mp_k),
        "max_pain_payout_wan": round(best_mp_payout / 10000.0, 1),
        "atm_strike": int(atm_k),
        "atm_iv": atm_iv,
        "otm_call_iv": otm_call_iv,
        "otm_put_iv": otm_put_iv,
        "call_skew": call_skew,
        "skew_label": skew_label,
        "gamma_trigger": int(gamma_trigger),
        "put_break_trigger": int(put_break_trigger),
        "gamma_regime": gamma_regime,
        "gamma_regime_label": gamma_regime_label,
        "suggested_strategy": suggested_strategy,
        "strikes_top": strikes_top,
    }


def fetch_ru_options_context(
    contract: str,
    spot_price: float,
    api: Any = None,
    now_cst: Optional[datetime.datetime] = None,
    mock: bool = False,
) -> Dict[str, Any]:
    """
    一键获取天然橡胶主力期权链微结构分析。永不抛异常中断主流程。
    优先使用传入的 TqSdk 实时会话，失败或非盘中自动降级至上期所官方期权日报。
    """
    now = now_cst or datetime.datetime.now(SHANGHAI_TZ)
    short_c = normalize_ru_contract(contract)
    est_exp = estimate_ru_option_expiry(short_c, now.date())
    est_dte = max(1, (est_exp - now.date()).days)

    if mock:
        rows = _build_mock_option_rows(short_c, spot_price, est_dte)
        return analyze_options_chain(
            short_c, spot_price, rows, est_dte, source="MockOptions", trade_date=now.strftime("%Y%m%d")
        )

    # 1. 优先尝试 TqSdk 实时盘口
    if api is not None:
        try:
            tq_rows, exp_dt = _extract_rows_from_tqsdk(api, contract, spot_price)
            total_oi = sum(float(r.get("oi") or 0) for r in tq_rows)
            if len(tq_rows) >= 6 and total_oi > 0:
                dte = max(1, (exp_dt - now.date()).days) if exp_dt else est_dte
                return analyze_options_chain(
                    short_c,
                    spot_price,
                    tq_rows,
                    dte,
                    source="TqSdk实时期权链",
                    trade_date=now.strftime("%Y%m%d"),
                )
        except Exception as exc:
            print(f"[期权警告] TqSdk 实时期权链抓取失败，将自动回退 SHFE 日报: {exc}", flush=True)

    # 2. 兜底抓取上期所官方期权日报
    try:
        trade_date, shfe_rows = _extract_rows_from_shfe(short_c, now.date())
        if shfe_rows:
            return analyze_options_chain(
                short_c,
                spot_price,
                shfe_rows,
                est_dte,
                source="SHFE官方期权日报",
                trade_date=trade_date,
            )
    except Exception as exc:
        return {"available": False, "contract": short_c.upper(), "warning": str(exc)}

    return {"available": False, "contract": short_c.upper(), "warning": "未获取到有效期权数据"}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="RU 主力期权链微结构快速验证")
    parser.add_argument("--contract", default="SHFE.ru2705")
    parser.add_argument("--spot", type=float, default=20640.0)
    parser.add_argument("--mock", action="store_true")
    args = parser.parse_args()
    res = fetch_ru_options_context(args.contract, args.spot, mock=args.mock)
    print(json.dumps(res, ensure_ascii=False, indent=2))
