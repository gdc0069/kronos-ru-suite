#!/usr/bin/env python3
"""
RU 主力合约重要位置定时检测 & 大方向路径追踪文字推送器（超轻量，不加载 PyTorch/Kronos，5秒完成）
工作流程：
1. 读取 Supabase public.ru_signals 最新基准（大概率主路径/尾部红线、R1/S1/SL/TP1、Call Wall / Put Wall / Max Pain / Gamma Trigger）
2. 优先通过 TqSdk 极速拉取最新盘口 + 15m 量仓结构（失败自动降级新浪实时期货行情）
3. 检测是否触及或突破重要位置（逼空红线、Call Wall 压制区、R1/S1、Max Pain 中线目标、止损/止盈位）
4. 基于 Supabase public.ru_alert_events 执行冷却去重（默认普通预警 90 分钟、红线破位 30 分钟内不重复刷屏）
5. 推送高密度中文文字预警至 Telegram，并写入 ru_alert_events 供移动端看板实时展示
"""

import argparse
import datetime as dt
import html
import json
import math
import os
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ru_options_context import normalize_ru_contract  # noqa: E402

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))


def now_cst() -> dt.datetime:
    return dt.datetime.now(SHANGHAI_TZ)


def is_ru_trading_time(now: dt.datetime) -> bool:
    """判断北京时间是否处于上期所天然橡胶交易时段（日盘 09:00-11:30 / 13:30-15:00，夜盘 21:00-23:00）。"""
    wd = now.weekday()  # 0=Mon .. 6=Sun
    hm = now.hour * 100 + now.minute
    if wd == 5 or wd == 6:
        return False
    return (858 <= hm <= 1135) or (1328 <= hm <= 1505) or (2058 <= hm <= 2305)


def to_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    try:
        fv = float(v)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    except Exception:
        return None


def sb_headers(key: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    key = key.strip()
    h = {"apikey": key}
    if not key.startswith("sb_"):
        h["Authorization"] = f"Bearer {key}"
    if extra:
        h.update(extra)
    return h


def http_json(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 15,
) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def fetch_latest_signal(sb_url: str, sb_key: str) -> Dict[str, Any]:
    url = f"{sb_url.rstrip('/')}/rest/v1/ru_signals?select=*&order=created_at.desc&limit=1"
    rows = http_json(url, headers=sb_headers(sb_key, {"Accept": "application/json"}))
    return rows[0] if isinstance(rows, list) and rows else {}


def was_recently_alerted(
    sb_url: str, sb_key: str, contract: str, event_key: str, cooldown_minutes: int
) -> bool:
    if not sb_url or not sb_key:
        return False
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=cooldown_minutes)).isoformat()
    qs = urllib.parse.urlencode(
        {
            "select": "id,created_at",
            "contract": f"eq.{contract}",
            "event_key": f"eq.{event_key}",
            "created_at": f"gte.{since}",
            "limit": "1",
        }
    )
    url = f"{sb_url.rstrip('/')}/rest/v1/ru_alert_events?{qs}"
    try:
        rows = http_json(url, headers=sb_headers(sb_key, {"Accept": "application/json"}))
        return isinstance(rows, list) and len(rows) > 0
    except Exception as exc:
        print(f"[去重警告] 查询 ru_alert_events 失败: {exc}", file=sys.stderr)
        return False


def save_alert_event(sb_url: str, sb_key: str, row: Dict[str, Any], max_rows: int = 30) -> None:
    if not sb_url or not sb_key:
        return
    base = f"{sb_url.rstrip('/')}/rest/v1/ru_alert_events"
    headers = sb_headers(sb_key, {"Content-Type": "application/json", "Prefer": "return=minimal"})
    try:
        http_json(base, method="POST", headers=headers, payload=row)
        # 仅保留最新 max_rows 条，避免免费表膨胀
        existing = http_json(
            f"{base}?select=id&order=created_at.desc,id.desc&limit=80",
            headers=sb_headers(sb_key, {"Accept": "application/json"}),
        )
        if isinstance(existing, list) and len(existing) > max_rows:
            del_ids = [str(x["id"]) for x in existing[max_rows:] if "id" in x]
            if del_ids:
                http_json(
                    f"{base}?id=in.({','.join(del_ids)})",
                    method="DELETE",
                    headers=headers,
                )
    except Exception as exc:
        print(f"[写库警告] 写入 ru_alert_events 失败: {exc}", file=sys.stderr)


def fetch_live_snapshot_tqsdk(
    tq_user: str, tq_pass: str, contract: str, call_wall: Optional[int] = None
) -> Dict[str, Any]:
    """通过 TqSdk 极速获取实时盘口、15m 量仓状态及 Call Wall 期权现价。"""
    from tqsdk import TqApi, TqAuth

    short_c = normalize_ru_contract(contract)
    full_sym = f"SHFE.{short_c}"
    api = TqApi(auth=TqAuth(tq_user, tq_pass))
    try:
        q = api.get_quote(full_sym)
        k15 = api.get_kline_serial(full_sym, 900, data_length=25)
        q_cw = api.get_quote(f"{full_sym}C{call_wall}") if call_wall else None
        q_cw2 = api.get_quote(f"{full_sym}C{call_wall + 500}") if call_wall else None

        deadline = time.time() + 10.0
        while time.time() < deadline:
            api.wait_update(deadline=deadline)
            lp = to_float(getattr(q, "last_price", None))
            if lp and lp > 0 and (k15["datetime"] > 0).sum() >= 10:
                break

        last_px = to_float(getattr(q, "last_price", None)) or to_float(getattr(q, "settlement", None)) or 0.0
        day_high = to_float(getattr(q, "highest", None)) or last_px
        day_low = to_float(getattr(q, "lowest", None)) or last_px
        pre_settle = to_float(getattr(q, "pre_settlement", None)) or last_px
        oi = to_float(getattr(q, "open_interest", None)) or 0.0
        pre_oi = to_float(getattr(q, "pre_open_interest", None)) or oi

        valid = k15[(k15["datetime"] > 0) & k15["close"].notna()]
        vol_ratio_15m = 1.0
        oi_delta_15m = 0.0
        candle_note = "平稳"
        if len(valid) >= 6:
            last_bar = valid.iloc[-1]
            prev_vols = valid["volume"].iloc[:-1].tail(20)
            avg_v = float(prev_vols.mean()) if len(prev_vols) > 0 else 1.0
            vol_ratio_15m = round(float(last_bar["volume"]) / max(avg_v, 1.0), 2)
            oi_delta_15m = round(float(last_bar["close_oi"]) - float(valid["close_oi"].iloc[-2]), 0)

            o_p, h_p, l_p, c_p = (
                float(last_bar["open"]),
                float(last_bar["high"]),
                float(last_bar["low"]),
                float(last_bar["close"]),
            )
            bar_rng = max(h_p - l_p, 5.0)
            upper_wick = (h_p - max(o_p, c_p)) / bar_rng
            lower_wick = (min(o_p, c_p) - l_p) / bar_rng
            if upper_wick >= 0.45 and c_p <= h_p - 15:
                candle_note = "15m长上影遇阻"
            elif lower_wick >= 0.45 and c_p >= l_p + 15:
                candle_note = "15m长下影承接"
            elif c_p > o_p and vol_ratio_15m >= 1.3 and oi_delta_15m > 0:
                candle_note = "15m放量增仓阳线"
            elif c_p < o_p and vol_ratio_15m >= 1.3 and oi_delta_15m > 0:
                candle_note = "15m放量增仓阴线"

        cw_px = to_float(getattr(q_cw, "last_price", None)) if q_cw else None
        cw2_px = to_float(getattr(q_cw2, "last_price", None)) if q_cw2 else None
        spread_credit = round(cw_px - cw2_px, 1) if (cw_px and cw2_px and cw_px > cw2_px) else None

        return {
            "source": "TqSdk实时",
            "contract": full_sym,
            "price": last_px,
            "day_high": day_high,
            "day_low": day_low,
            "chg_pct": round((last_px - pre_settle) / max(pre_settle, 1.0) * 100.0, 2),
            "day_oi_chg": round(oi - pre_oi, 0),
            "vol_ratio_15m": vol_ratio_15m,
            "oi_delta_15m": oi_delta_15m,
            "candle_note": candle_note,
            "cw_option_px": cw_px,
            "cw_spread_credit": spread_credit,
        }
    finally:
        api.close()


def fetch_live_snapshot_sina(contract: str) -> Dict[str, Any]:
    """兜底新浪实时期货接口（零依赖）。"""
    short_c = normalize_ru_contract(contract).upper()
    url = f"https://hq.sinajs.cn/list=nf_{short_c}"
    req = urllib.request.Request(
        url,
        headers={
            "Referer": "https://finance.sina.com.cn/",
            "User-Agent": "Mozilla/5.0",
        },
    )
    with urllib.request.urlopen(req, timeout=8) as resp:
        txt = resp.read().decode("gbk", errors="replace")
    parts = txt.split('"')[1].split(",") if '"' in txt else []
    if len(parts) < 15:
        raise RuntimeError("新浪实时期货返回格式异常")
    last_px = to_float(parts[8]) or to_float(parts[6]) or 0.0
    day_high = to_float(parts[3]) or last_px
    day_low = to_float(parts[4]) or last_px
    pre_settle = to_float(parts[10]) or last_px
    return {
        "source": "新浪实时兜底",
        "contract": f"SHFE.{short_c.lower()}",
        "price": last_px,
        "day_high": day_high,
        "day_low": day_low,
        "chg_pct": round((last_px - pre_settle) / max(pre_settle, 1.0) * 100.0, 2),
        "day_oi_chg": 0.0,
        "vol_ratio_15m": 1.0,
        "oi_delta_15m": 0.0,
        "candle_note": "实时报价",
        "cw_option_px": None,
        "cw_spread_credit": None,
    }


def evaluate_key_level_alerts(
    signal: Dict[str, Any], snap: Dict[str, Any], always_brief: bool = False
) -> List[Dict[str, Any]]:
    """根据当前实时价、15m量仓与最新信号关键位，判定应推送的重要位置事件。"""
    p = float(snap["price"])
    if p <= 0:
        return []

    opt = signal.get("options_context") if isinstance(signal.get("options_context"), dict) else {}
    pf = signal.get("path_forecast") if isinstance(signal.get("path_forecast"), dict) else {}
    stance = str(signal.get("direction", "WAIT")).upper()

    cw = to_float(opt.get("call_wall"))
    pw = to_float(opt.get("put_wall"))
    mp = to_float(opt.get("max_pain"))
    gt = to_float(opt.get("gamma_trigger")) or (cw + 50.0 if cw else None)
    pbt = to_float(opt.get("put_break_trigger")) or (pw - 50.0 if pw else None)

    r1 = to_float(signal.get("r1"))
    s1 = to_float(signal.get("s1"))
    sl = to_float(signal.get("stop_loss"))
    tp1 = to_float(signal.get("tp1"))
    k1h_p50 = to_float(signal.get("kronos_pred_close"))

    today_tag = now_cst().strftime("%Y%m%d")
    events: List[Dict[str, Any]] = []

    def _add(
        code: str,
        severity: str,
        trigger_lv: float,
        title: str,
        path_status: str,
        action: str,
    ) -> None:
        events.append(
            {
                "event_key": f"{today_tag}:{code}:{int(round(trigger_lv))}",
                "event_type": code,
                "severity": severity,
                "trigger_level": round(trigger_lv, 1),
                "title": title,
                "path_status": path_status,
                "action": action,
            }
        )

    # 1. 最高优先级：突破期权负 Gamma 逼空红线
    if gt and p >= gt:
        _add(
            "GAMMA_SQUEEZE_BREAK",
            "CRITICAL",
            gt,
            f"突破负Gamma逼空红线 {int(gt)}",
            "触发尾部风险路径（逼空翻多预警）",
            "严禁硬扛空单或裸卖Call！观察15m/1H是否放量增仓实体站稳，确认则空单无条件止损，上方直指"
            + (f" {int(cw + 500)}" if cw else "下一阻力位"),
        )
    # 2. 进入 Call Wall 强压制高空检验区
    elif cw and (cw - 120.0) <= p < (gt or cw + 50.0):
        _add(
            "CALL_WALL_ZONE",
            "HIGH",
            cw,
            f"进入 {int(cw)} Call Wall 压制区",
            "吻合主路径冲高遇阻检验节点",
            f"严禁追多！紧盯 {snap['candle_note']} 与15m缩量滞涨信号，右侧拐头可分批试空或部署熊市看涨价差（防守红线 {int(gt or cw + 50)}）。",
        )

    # 3. 触及 1H 通道上轨 R1（与 Call Wall 间隔 >= 80 点时单独提醒）
    if r1 and (not cw or abs(r1 - cw) >= 80) and (r1 - 45.0) <= p <= (r1 + 55.0):
        _add(
            "R1_BOUNDARY",
            "HIGH",
            r1,
            f"触及 1H 阻力位 R1({int(r1)})",
            "主路径上沿试探节点",
            f"观察15m是否滞涨受阻（当前：{snap['candle_note']}，量比 {snap['vol_ratio_15m']}x）；若缩量滞涨可轻仓博回调，放量增仓直破则取消空单。",
        )

    # 4. 跌破或回踩 1H 下轨 S1
    if s1 and (s1 - 80.0) <= p <= (s1 + 45.0):
        if p < s1:
            _add(
                "S1_BREAK_DOWN",
                "HIGH",
                s1,
                f"下破 1H 支撑位 S1({int(s1)})",
                "主路径回调加速确认",
                f"空头趋势延续，顺势看向 1H 中位 {int(k1h_p50 or s1 - 100)} 及痛点区 {int(mp or s1 - 300)}，空单止损可下移保护利润。",
            )
        else:
            _add(
                "S1_SUPPORT_TEST",
                "INFO",
                s1,
                f"回踩 1H 支撑位 S1({int(s1)})",
                "抵达通道下沿检验位",
                f"关注 {snap['candle_note']}：若企稳可短多博反抽，放量跌破则确认向中线痛点回归。",
            )

    # 5. 抵达期权最大痛点 / 中线回归目标区
    if mp and abs(p - mp) <= 85.0:
        _add(
            "MAX_PAIN_TARGET",
            "HIGH",
            mp,
            f"抵达期权最大痛点 {int(mp)} 共振区",
            "主路径中线目标兑现区",
            "空单/熊市价差进入核心兑现区，建议分批止盈落袋，严禁在痛点与Put Wall附近盲目追空。",
        )

    # 6. 跌破 Put Wall 下沿红线
    if pbt and p <= pbt:
        _add(
            "PUT_WALL_BREAK",
            "CRITICAL",
            pbt,
            f"跌破 Put Wall 支撑红线 {int(pbt)}",
            "下行空间打开（警惕加速杀跌）",
            "多单与牛市看跌价差须严格止损/对冲，勿盲目左侧抄底。",
        )

    # 7. 触及最新策略止损/T1止盈
    if stance == "SHORT":
        if sl and sl > 0 and p >= sl:
            _add("SL_HIT", "CRITICAL", sl, f"触发空单防守止损 {int(sl)}", "原空头策略失效", "严格按纪律离场观望，禁止扛单。")
        elif tp1 and tp1 > 0 and p <= tp1:
            _add("TP1_HIT", "HIGH", tp1, f"触及空单第一目标 T1({int(tp1)})", "主路径第一阶段兑现", "建议平仓50%~60%锁定利润，剩余推保本损。")
    elif stance == "LONG":
        if sl and sl > 0 and p <= sl:
            _add("SL_HIT", "CRITICAL", sl, f"触发多单防守止损 {int(sl)}", "原多头策略失效", "严格按纪律离场观望，禁止扛单。")
        elif tp1 and tp1 > 0 and p >= tp1:
            _add("TP1_HIT", "HIGH", tp1, f"触及多单第一目标 T1({int(tp1)})", "主路径第一阶段兑现", "建议平仓50%~60%锁定利润，剩余推保本损。")

    # 8. 定时路径播报模式（即使未撞线也可主动汇报当前大方向进度）
    if not events and always_brief:
        headline = pf.get("headline") or "维持最新推演基准"
        _add(
            "PATH_CHECKPOINT",
            "INFO",
            p,
            f"定时大方向路径巡检（现价 {int(p)}）",
            f"运行于既定区间内 · 主路径({pf.get('primary_prob', 70)}%): {headline}",
            f"重点盯防：上方 R1={int(r1 or 0)} / CallWall={int(cw or 0)} / 逼空线={int(gt or 0)}；下方 S1={int(s1 or 0)} / 痛点={int(mp or 0)}。",
        )

    return events


def push_telegram_alert(bot_token: str, chat_id: str, html_text: str) -> None:
    if not (bot_token and chat_id):
        print("[WARN] Telegram 凭证未配置，跳过推送。", file=sys.stderr)
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    res = http_json(
        url,
        method="POST",
        headers={"Content-Type": "application/json"},
        payload={
            "chat_id": chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    if not res.get("ok"):
        raise RuntimeError(f"Telegram 推送失败: {res}")


def main() -> int:
    parser = argparse.ArgumentParser(description="RU 重要位置定时检测与大方向路径文字推送")
    parser.add_argument("--force", action="store_true", help="忽略交易时段检查强制检测")
    parser.add_argument("--always-brief", action="store_true", help="未触发阈值时也推送路径进度简报")
    parser.add_argument("--mock", action="store_true", help="离线模拟触发验证")
    parser.add_argument("--mock-price", type=float, default=20960.0, help="--mock 时模拟的实时价格")
    parser.add_argument("--dry-run", action="store_true", help="仅打印预警内容，不写库不发 Telegram")
    args = parser.parse_args()

    now = now_cst()
    if not args.mock and not args.force and not is_ru_trading_time(now):
        print(f"[休市跳过] 当前北京时间 {now.strftime('%Y-%m-%d %H:%M')} 非上期所 RU 交易时段。")
        return 0

    sb_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    sb_key = os.environ.get("SUPABASE_SERVICE_KEY", os.environ.get("SUPABASE_KEY", ""))
    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    cooldown_normal = int(os.environ.get("ALERT_COOLDOWN_MIN", "90"))
    cooldown_critical = int(os.environ.get("ALERT_CRITICAL_COOLDOWN_MIN", "30"))

    if args.mock:
        signal = {
            "contract": "SHFE.ru2705",
            "bar_time": "2026-12-29 14:00",
            "direction": "BOTH",
            "last_price": 20640.0,
            "r1": 20820.0,
            "r2": 21015.0,
            "s1": 20420.0,
            "s2": 18990.0,
            "stop_loss": 21065.0,
            "tp1": 20350.0,
            "kronos_pred_close": 20350.0,
            "options_context": {
                "available": True,
                "call_wall": 21000,
                "call_wall_oi": 3190,
                "put_wall": 19000,
                "max_pain": 20000,
                "gamma_trigger": 21050,
                "put_break_trigger": 18950,
            },
            "path_forecast": {
                "headline": "冲高20800-21000遇阻回落，中线回归20000-20070",
                "primary_prob": 75,
                "alt_prob": 25,
            },
        }
        snap = {
            "source": "Mock实时",
            "contract": "SHFE.ru2705",
            "price": args.mock_price,
            "day_high": max(args.mock_price, 20985.0),
            "day_low": 20590.0,
            "chg_pct": 1.97,
            "day_oi_chg": 4200.0,
            "vol_ratio_15m": 1.48,
            "oi_delta_15m": -620.0,
            "candle_note": "15m长上影遇阻",
            "cw_option_px": 1065.0,
            "cw_spread_credit": 185.0,
        }
    else:
        if not sb_url or not sb_key:
            print("[ERROR] 缺少 SUPABASE_URL 或 SUPABASE_SERVICE_KEY", file=sys.stderr)
            return 1
        signal = fetch_latest_signal(sb_url, sb_key)
        if not signal:
            print("[跳过] Supabase ru_signals 暂无基准记录。")
            return 0
        contract = str(signal.get("contract") or "SHFE.ru2705")
        opt = signal.get("options_context") if isinstance(signal.get("options_context"), dict) else {}
        cw_int = int(opt["call_wall"]) if opt.get("call_wall") else None
        tq_user = os.environ.get("TQ_USER", "").strip()
        tq_pass = os.environ.get("TQ_PASS", "").strip()
        if tq_user and tq_pass:
            try:
                snap = fetch_live_snapshot_tqsdk(tq_user, tq_pass, contract, call_wall=cw_int)
            except Exception as exc:
                print(f"[盘口警告] TqSdk 失败，降级新浪实时: {exc}", file=sys.stderr)
                snap = fetch_live_snapshot_sina(contract)
        else:
            snap = fetch_live_snapshot_sina(contract)

    print(
        f"[巡检] {snap['contract']} 现价={snap['price']} ({snap['chg_pct']:+.2f}%) "
        f"日内[{snap['day_low']}, {snap['day_high']}] 15m量比={snap['vol_ratio_15m']}x "
        f"15m仓差={snap['oi_delta_15m']:+.0f} 形态={snap['candle_note']} ({snap['source']})",
        flush=True,
    )

    events = evaluate_key_level_alerts(signal, snap, always_brief=args.always_brief)
    if not events:
        print("[平稳] 未触及重要位置或红线，本次不推送。")
        return 0

    pf = signal.get("path_forecast") if isinstance(signal.get("path_forecast"), dict) else {}
    opt = signal.get("options_context") if isinstance(signal.get("options_context"), dict) else {}
    now_str = now.strftime("%m-%d %H:%M")

    # 按严重级别排序，单次巡检最多合并或推送最高优先级前 2 条防刷屏
    sev_rank = {"CRITICAL": 0, "HIGH": 1, "INFO": 2}
    events.sort(key=lambda e: sev_rank.get(e["severity"], 9))

    sent_cnt = 0
    for ev in events[:2]:
        cd = cooldown_critical if ev["severity"] == "CRITICAL" else cooldown_normal
        if not args.mock and not args.dry_run and was_recently_alerted(sb_url, sb_key, snap["contract"], ev["event_key"], cd):
            print(f"[冷却跳过] {ev['event_key']} 在过去 {cd} 分钟内已推送。")
            continue

        icon = "🚨" if ev["severity"] == "CRITICAL" else ("🎯" if ev["severity"] == "HIGH" else "🧭")
        opt_extra = ""
        if snap.get("cw_spread_credit"):
            opt_extra = f"\n📐 Call Wall 熊差实时净收约 <code>{snap['cw_spread_credit']}</code> 点"

        plain_msg = (
            f"[{ev['severity']}] {snap['contract']} {ev['title']} ({now_str})\n"
            f"现价: {int(round(snap['price']))} ({snap['chg_pct']:+.2f}%) | 15m: {snap['candle_note']} 量比{snap['vol_ratio_15m']}x 仓差{snap['oi_delta_15m']:+.0f}\n"
            f"路径状态: {ev['path_status']}\n"
            f"主路径({pf.get('primary_prob', 70)}%): {pf.get('headline', '-')}\n"
            f"应对: {ev['action']}"
        )

        h = html.escape
        html_msg = (
            f"{icon} <b>RU 重要位置预警 · {h(ev['title'])}</b> <code>{h(now_str)}</code>\n\n"
            f"📌 <code>{h(snap['contract'])}</code> 现价 <b>{int(round(snap['price']))}</b>（<code>{snap['chg_pct']:+.2f}%</code>）\n"
            f"⚡ 15m盘口：<code>{h(snap['candle_note'])}</code> ｜ 量比 <code>{snap['vol_ratio_15m']}x</code> ｜ 仓差 <code>{snap['oi_delta_15m']:+.0f}</code>{opt_extra}\n"
            f"🧭 <b>路径判定</b>：{h(ev['path_status'])}\n"
            f"🗺 <b>大方向基准（{pf.get('primary_prob', 70)}%）</b>：{h(str(pf.get('headline') or '-'))}\n"
            f"🛡 <b>执行建议</b>：{h(ev['action'])}\n"
            f"📍 关键边界：逼空线 <code>{opt.get('gamma_trigger', '-')}</code> ｜ CW <code>{opt.get('call_wall', '-')}</code> ｜ "
            f"R1 <code>{int(to_float(signal.get('r1')) or 0)}</code> ｜ S1 <code>{int(to_float(signal.get('s1')) or 0)}</code> ｜ 痛点 <code>{opt.get('max_pain', '-')}</code>"
        )

        if args.dry_run:
            print("\n--- [DRY-RUN 重要位置文字推送] ---")
            print(plain_msg)
            print("-----------------------------------")
        else:
            push_telegram_alert(tg_token, tg_chat, html_msg)
            save_alert_event(
                sb_url,
                sb_key,
                {
                    "contract": snap["contract"],
                    "event_key": ev["event_key"],
                    "event_type": ev["event_type"],
                    "severity": ev["severity"],
                    "price": round(float(snap["price"]), 2),
                    "trigger_level": ev["trigger_level"],
                    "path_status": ev["path_status"],
                    "message_text": plain_msg,
                    "meta": {
                        "source": snap["source"],
                        "vol_ratio_15m": snap["vol_ratio_15m"],
                        "oi_delta_15m": snap["oi_delta_15m"],
                        "candle_note": snap["candle_note"],
                        "cw_spread_credit": snap.get("cw_spread_credit"),
                    },
                },
            )
            print(f"[已推送] {ev['event_key']} -> Telegram & Supabase(ru_alert_events)", flush=True)
        sent_cnt += 1

    print(f"[完成] 本次共触发/处理 {sent_cnt} 条重要位置预警。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
