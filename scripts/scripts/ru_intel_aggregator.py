#!/usr/bin/env python3
"""
Kronos RU 五维综合战报聚合与推送引擎（期货量化 + Kronos三周期 + 价差 + 仓单/席位 + 期权微结构）
特点：
1. 零第三方依赖（复用 backend/shfe_market_context.py 与 backend/ru_options_context.py，彻底修复 AkShare 仓单/龙虎榜失效与价格滞后问题）
2. 优先读取 Supabase public.ru_signals 最新推演（含 options_context / path_forecast / market_context），缺失时自动补采官方数据
3. 输出并推送「未来大概率路径（主路径% vs 尾部路径%）+ 期权结构与价差策略 + 重要位置盯盘清单 + 五维打分归因」
"""

import argparse
import datetime as dt
import html
import json
import os
import sys
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# 引入 backend 公共模块（零重复造轮子）
REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from ru_options_context import fetch_ru_options_context, normalize_ru_contract  # noqa: E402
from shfe_market_context import fetch_shfe_market_context  # noqa: E402

SHANGHAI_TZ = dt.timezone(dt.timedelta(hours=8))


def supabase_headers(key: str, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    key = key.strip()
    headers = {"apikey": key}
    if not key.startswith("sb_"):
        headers["Authorization"] = f"Bearer {key}"
    if extra:
        headers.update(extra)
    return headers


def http_json(
    url: str,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 20,
) -> Any:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body) if body else {}


def to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(str(val).replace(",", "").strip())
    except Exception:
        return None


def fmt(val: Any, suffix: str = "", signed: bool = False) -> str:
    if val is None or val == "":
        return "N/A"
    fv = to_float(val)
    if fv is not None:
        if abs(fv - round(fv)) < 1e-6:
            s = f"{int(round(fv)):+d}" if signed else f"{int(round(fv))}"
        else:
            s = f"{fv:+.1f}" if signed else f"{fv:.1f}"
        return f"{s}{suffix}"
    return f"{val}{suffix}"


def fetch_latest_kronos_signal(sb_url: str, sb_key: str, table: str) -> Dict[str, Any]:
    if not sb_url or not sb_key:
        return {}
    url = f"{sb_url.rstrip('/')}/rest/v1/{table}?select=*&order=created_at.desc&limit=1"
    headers = supabase_headers(sb_key, {"Accept": "application/json"})
    try:
        rows = http_json(url, headers=headers)
        return rows[0] if isinstance(rows, list) and rows else {}
    except Exception as exc:
        print(f"[WARN] Supabase {table} fetch failed: {exc}", file=sys.stderr)
        return {}


def resolve_market_snapshot(kronos: Dict[str, Any], mock: bool = False) -> Dict[str, Any]:
    """优先复用 ru_signals.market_context，缺失时实时回源 SHFE/INE 官方日报。"""
    mc = kronos.get("market_context")
    if isinstance(mc, dict) and mc.get("available"):
        return mc
    if mock:
        return {
            "available": True,
            "quotes_date": dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d"),
            "receipts_date": dt.datetime.now(SHANGHAI_TZ).strftime("%Y%m%d"),
            "ru_br_spread": 2910.0,
            "ru_nr_spread": 2860.0,
            "ru_01_05": -185.0,
            "ru_05_09": 20.0,
            "ru_warrant_tons": 49670.0,
            "ru_warrant_chg": 5100.0,
            "top20_net_long": -6376.0,
            "top20_net_long_chg": 6578.0,
            "top20_bias": "边际偏多",
            "seasonality": "国内停割 + 泰南旺产高峰 + 冬储博弈",
        }
    raw = fetch_shfe_market_context(dt.datetime.now(SHANGHAI_TZ))
    if not raw.get("available"):
        return {"available": False}
    spreads = raw.get("cross_spreads", {}) or {}
    ranks = raw.get("top20_ranks", {}) or {}
    receipts = raw.get("receipts", {}) or {}
    ru_dom = (raw.get("dominants", {}) or {}).get("RU", {}) or {}
    ru_c = str(ru_dom.get("contract", "")).upper()
    ru_rank = ranks.get(ru_c, {}) if ru_c else next((v for k, v in ranks.items() if k.startswith("RU")), {})
    ru_rec = next((v for v in receipts.values() if v.get("code") == "RU"), {})
    return {
        "available": True,
        "quotes_date": raw.get("quotes_date"),
        "receipts_date": raw.get("receipts_date"),
        "ru_contract": ru_c,
        "ru_settle": ru_dom.get("settle"),
        "ru_close": ru_dom.get("close"),
        "ru_br_spread": spreads.get("RU_minus_BR"),
        "ru_nr_spread": spreads.get("RU_minus_NR"),
        "ru_01_05": spreads.get("RU_01_minus_05"),
        "ru_05_09": spreads.get("RU_05_minus_09"),
        "ru_warrant_tons": ru_rec.get("total_warrant"),
        "ru_warrant_chg": ru_rec.get("daily_change"),
        "top20_net_long": ru_rank.get("top20_net_long"),
        "top20_net_long_chg": ru_rank.get("top20_net_long_chg"),
        "top20_bias": ru_rank.get("bias"),
        "seasonality": raw.get("seasonality", ""),
    }


def resolve_options_snapshot(
    kronos: Dict[str, Any], contract: str, last_px: Optional[float], mock: bool = False
) -> Dict[str, Any]:
    """优先复用 ru_signals.options_context，缺失时自动回源 SHFE 官方期权日报。"""
    oc = kronos.get("options_context")
    if isinstance(oc, dict) and oc.get("available"):
        return oc
    if last_px and last_px > 0:
        return fetch_ru_options_context(contract, last_px, now_cst=dt.datetime.now(SHANGHAI_TZ), mock=mock)
    return {"available": False}


def compute_five_dim_score(
    kronos: Dict[str, Any],
    mctx: Dict[str, Any],
    octx: Dict[str, Any],
    last_px: Optional[float],
) -> Tuple[int, str, List[str], Optional[float]]:
    """五维加权综合打分（-100 极空 ~ +100 极多），返回 (total_score, label, notes, kronos_numeric_score)。"""
    score = 0
    notes: List[str] = []

    # 1. 价差估值（RU-BR）
    ru_br = to_float(mctx.get("ru_br_spread"))
    if ru_br is not None:
        if ru_br >= 2900:
            score -= 15
            notes.append(f"RU-BR={ru_br:.0f}逼近3000高估压制线")
        elif ru_br <= 1600:
            score += 12
            notes.append(f"RU-BR={ru_br:.0f}低位具替代支撑")

    # 2. 注册仓单日变
    w_chg = to_float(mctx.get("ru_warrant_chg"))
    if w_chg is not None:
        if w_chg >= 1000:
            score -= 15
            notes.append(f"RU仓单大增+{w_chg:.0f}吨，交割压力抬头")
        elif w_chg <= -800:
            score += 15
            notes.append(f"RU仓单去化{w_chg:.0f}吨，近月存支撑")

    # 3. 龙虎榜前20席位边际流向
    net_chg = to_float(mctx.get("top20_net_long_chg"))
    net_pos = to_float(mctx.get("top20_net_long"))
    if net_chg is not None:
        if net_chg >= 2000:
            score += 15
            notes.append(f"前20席位净多增仓+{net_chg:.0f}手(短线资金进攻)")
        elif net_chg <= -2000:
            score -= 15
            notes.append(f"前20席位净空扩大{net_chg:.0f}手(主力压盘)")
        elif net_pos is not None and net_pos < -12000:
            score -= 8

    # 4. Kronos 三周期方向与置信度
    k_bias = str(kronos.get("kronos_bias", "NEUTRAL")).upper()
    conf = to_float(kronos.get("confidence")) or 50.0
    k_num = 0.0
    if k_bias == "BULL":
        k_num = round(conf / 100.0, 2)
        score += int(round(30 * (conf / 100.0)))
        notes.append(f"Kronos看涨({kronos.get('kronos_consensus', '')})")
    elif k_bias == "BEAR":
        k_num = round(-conf / 100.0, 2)
        score -= int(round(30 * (conf / 100.0)))
        notes.append(f"Kronos全周期看跌({kronos.get('kronos_consensus', '')})")

    # 5. 期权微结构（Call Wall 压制 / Max Pain 引力 / Gamma 逼空）
    if octx.get("available") and last_px:
        regime = str(octx.get("gamma_regime", ""))
        cw = to_float(octx.get("call_wall"))
        mp = to_float(octx.get("max_pain"))
        if regime == "GAMMA_SQUEEZE_UP":
            score += 25
            notes.append(f"已破{octx.get('gamma_trigger')}逼空红线(负Gamma加速)")
        elif regime == "CALL_WALL_PINNING":
            score -= 20
            notes.append(f"逼近{int(cw)} Call Wall({octx.get('call_wall_oi')}手)强压制")
        elif regime == "PUT_WALL_SUPPORT":
            score += 18
            notes.append(f"回踩{octx.get('put_wall')} Put Wall托底")

        if mp is not None and last_px - mp >= 400:
            score -= 10
            notes.append(f"现价高于痛点{int(mp)}达{int(last_px - mp)}点(均值回归引力)")
        elif mp is not None and mp - last_px >= 400:
            score += 10
            notes.append(f"现价低于痛点{int(mp)}达{int(mp - last_px)}点(修复引力)")

    score = max(-100, min(100, score))
    if score <= -30:
        label = "偏空（逢高空/熊市价差占优）"
    elif score >= 30:
        label = "偏多（防逼空/回踩顺势多占优）"
    else:
        label = "多空博弈（严守关键位高抛低吸）"
    return score, label, notes, k_num


def save_report_to_supabase(sb_url: str, sb_key: str, table: str, row: Dict[str, Any]) -> None:
    if not sb_url or not sb_key:
        return
    url = f"{sb_url.rstrip('/')}/rest/v1/{table}"
    headers = supabase_headers(sb_key, {"Content-Type": "application/json", "Prefer": "return=minimal"})
    try:
        http_json(url, method="POST", headers=headers, payload=row)
        print(f"[OK] Saved 5D report to Supabase table '{table}'.")
    except Exception as exc:
        print(f"[WARN] Failed saving report to Supabase: {exc}", file=sys.stderr)


def push_to_telegram(bot_token: str, chat_id: str, html_msg: str) -> None:
    if not (bot_token and chat_id):
        print("[WARN] Telegram credentials missing, skip direct push.", file=sys.stderr)
        return
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    res = http_json(
        url,
        method="POST",
        headers={"Content-Type": "application/json"},
        payload={
            "chat_id": chat_id,
            "text": html_msg,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    if not res.get("ok"):
        raise RuntimeError(f"Telegram sendMessage failed: {res}")
    print("[OK] Direct Telegram 5D path notification sent.")


def push_to_openclaw(hook_url: str, hook_token: str, chat_id: str, plain_report: str) -> bool:
    if not hook_url:
        return False
    headers = {"Content-Type": "application/json"}
    if hook_token:
        headers["Authorization"] = f"Bearer {hook_token}"
    payload = {
        "message": "收到最新天然橡胶五维综合推演战报（含期权结构与大概率路径）：\n\n" + plain_report,
        "deliver": True,
        "channel": "telegram",
        "to": chat_id,
    }
    try:
        http_json(hook_url, method="POST", headers=headers, payload=payload)
        print("[OK] Dispatched 5D report to OpenClaw webhook.")
        return True
    except Exception as exc:
        print(f"[WARN] OpenClaw webhook failed, falling back to Telegram: {exc}", file=sys.stderr)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="RU 五维综合战报（含期权与大概率路径）聚合与推送")
    parser.add_argument("--mock", action="store_true", help="离线模拟验证")
    parser.add_argument("--dry-run", action="store_true", help="仅打印战报，不写库不推送")
    args = parser.parse_args()

    sb_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    sb_read_key = os.environ.get("SUPABASE_KEY", os.environ.get("SUPABASE_SERVICE_KEY", ""))
    sb_service_key = os.environ.get("SUPABASE_SERVICE_KEY", sb_read_key)
    signals_table = os.environ.get("SUPABASE_TABLE", "ru_signals")
    reports_table = os.environ.get("SUPABASE_REPORTS_TABLE", "ru_intel_reports")

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "")
    oc_url = os.environ.get("OPENCLAW_HOOK_URL", "")
    oc_token = os.environ.get("OPENCLAW_HOOK_TOKEN", "")

    pos_side = os.environ.get("POSITION_SIDE", "").upper().strip()
    pos_cost = to_float(os.environ.get("POSITION_COST"))

    if args.mock:
        kronos = {
            "contract": "SHFE.ru2705",
            "bar_time": "2026-12-29 14:00",
            "direction": "BOTH",
            "confidence": 68,
            "last_price": 20640.0,
            "r1": 20820.0,
            "r2": 21015.0,
            "s1": 20420.0,
            "s2": 18990.0,
            "kronos_bias": "BEAR",
            "kronos_consensus": "1H 7/7跌·15m 5/5跌·1D 5/5跌",
            "kronos_pred_close": 20350.0,
            "summary_text": "【大概率路径 75%】冲高20800-21000遇阻回落，中线回归20000-20070",
            "risk_note": "站稳21050触发负Gamma逼空红线，空单无条件止损。",
            "path_forecast": {
                "headline": "冲高20800-21000遇阻回落，中线回归20000-20070",
                "primary_prob": 75,
                "primary_path": "借增仓试探20800~21000 Call Wall遇阻→1H回落20350→1~2周着陆20000~20070",
                "alt_prob": 25,
                "alt_path": "放量增仓实体站稳21050触发负Gamma逼空，脉冲至21350~21500",
                "option_plan": "Bear Call：卖RU2705C21000(953)+买C21500(780)，净收≈173点(1730元/手)",
            },
        }
    else:
        kronos = fetch_latest_kronos_signal(sb_url, sb_read_key, signals_table)

    raw_contract = str(kronos.get("contract") or os.environ.get("TARGET_CONTRACT", "RU2705"))
    target_contract = normalize_ru_contract(raw_contract).upper()
    mctx = resolve_market_snapshot(kronos, mock=args.mock)
    last_px = to_float(kronos.get("last_price")) or to_float(mctx.get("ru_close")) or to_float(mctx.get("ru_settle"))
    octx = resolve_options_snapshot(kronos, target_contract, last_px, mock=args.mock)

    total_score, label, notes, k_num = compute_five_dim_score(kronos, mctx, octx, last_px)
    pf = kronos.get("path_forecast") if isinstance(kronos.get("path_forecast"), dict) else {}

    r1 = fmt(kronos.get("r1"))
    s1 = fmt(kronos.get("s1"))
    k_target = fmt(kronos.get("kronos_pred_close"))
    k_cons = str(kronos.get("kronos_consensus") or "N/A")

    now_str = dt.datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M")
    trade_date = str(mctx.get("quotes_date") or mctx.get("receipts_date") or now_str[:10])
    notes_str = "；".join(notes) if notes else "各维度暂未触发极端阈值"

    # 持仓参考（仅当配置了有效方向和成本）
    pnl_line = ""
    if pos_side in ("LONG", "SHORT") and pos_cost and last_px:
        diff = round((pos_cost - last_px) if pos_side == "SHORT" else (last_px - pos_cost), 1)
        pnl_line = f"持仓参考({pos_side}@{pos_cost:.0f}): {diff:+.0f} 点\n"

    # 路径区块
    primary_prob = pf.get("primary_prob") or 70
    alt_prob = pf.get("alt_prob") or (100 - int(primary_prob))
    path_headline = pf.get("headline") or label
    primary_path = pf.get("primary_path") or str(kronos.get("summary_text", ""))[:160]
    alt_path = pf.get("alt_path") or str(kronos.get("risk_note", ""))
    opt_plan = pf.get("option_plan") or (octx.get("suggested_strategy", {}) or {}).get("brief", "期权暂缺")

    # 期权摘要行
    if octx.get("available"):
        opt_line_plain = (
            f"Call Wall={octx.get('call_wall')}({octx.get('call_wall_oi')}手) | "
            f"Put Wall={octx.get('put_wall')}({octx.get('put_wall_oi')}手) | "
            f"MaxPain={octx.get('max_pain')} | 逼空红线={octx.get('gamma_trigger')}\n"
            f"  DTE={octx.get('dte')}天 | 活跃PCR={octx.get('pcr_oi')} | ATM IV={octx.get('atm_iv')}% ({octx.get('skew_label')})"
        )
    else:
        opt_line_plain = "暂未获取有效期权链数据"

    plain_report = (
        f"【Kronos RU 五维综合路径战报 | {now_str}】\n"
        f"合约: {target_contract} | 现价: {fmt(last_px)} | 综合分: {total_score:+d}/100\n"
        f"定性: {label}\n"
        f"{pnl_line}\n"
        f"▶ 主路径 ({primary_prob}%): {path_headline}\n"
        f"  推演: {primary_path}\n"
        f"▶ 尾部风险 ({alt_prob}%): {alt_path}\n\n"
        f"【期权微结构】\n  {opt_line_plain}\n"
        f"  策略参考: {opt_plan}\n\n"
        f"【期货与现货四维】\n"
        f"1) 价差: RU-BR={fmt(mctx.get('ru_br_spread'))} | RU-NR={fmt(mctx.get('ru_nr_spread'))} | 01-05={fmt(mctx.get('ru_01_05'))}\n"
        f"2) 仓单({fmt(mctx.get('receipts_date'))}): {fmt(mctx.get('ru_warrant_tons'), '吨')} (日变 {fmt(mctx.get('ru_warrant_chg'), signed=True)})\n"
        f"3) 前20席位: 净多 {fmt(mctx.get('top20_net_long'))} (日变 {fmt(mctx.get('top20_net_long_chg'), signed=True)} · {mctx.get('top20_bias') or 'N/A'})\n"
        f"4) Kronos: {k_cons} | R1={r1} / S1={s1} / 1H目标={k_target}\n"
        f"归因: {notes_str}"
    )

    h = html.escape
    html_report = (
        f"🛰 <b>Kronos RU 五维路径战报</b> <code>{h(now_str)}</code>\n"
        f"📌 <code>{h(target_contract)}</code> 现价 <b>{h(fmt(last_px))}</b> ｜ 综合 <b>{total_score:+d}/100</b>\n"
        + (f"💼 <code>{h(pnl_line.strip())}</code>\n" if pnl_line else "")
        + f"\n🧭 <b>主路径（{primary_prob}%）</b>：{h(path_headline)}\n"
        f"• {h(primary_path)}\n"
        f"⚠️ <b>尾部风险（{alt_prob}%）</b>：{h(alt_path)}\n"
        f"\n🎯 <b>期权微结构</b>\n"
        f"• Call Wall <code>{h(fmt(octx.get('call_wall')))}</code>({h(fmt(octx.get('call_wall_oi')))}手) ｜ "
        f"MaxPain <code>{h(fmt(octx.get('max_pain')))}</code> ｜ 逼空红线 <code>{h(fmt(octx.get('gamma_trigger')))}</code>\n"
        f"• DTE <code>{h(fmt(octx.get('dte')))}天</code> ｜ PCR <code>{h(fmt(octx.get('pcr_oi')))}</code> ｜ "
        f"IV <code>{h(fmt(octx.get('atm_iv'), '%'))}</code>\n"
        f"• <b>期权方案</b>：{h(opt_plan)}\n"
        f"\n📊 <b>期货四维快照</b>\n"
        f"• 价差：RU-BR <code>{h(fmt(mctx.get('ru_br_spread')))}</code> ｜ RU-NR <code>{h(fmt(mctx.get('ru_nr_spread')))}</code>\n"
        f"• 仓单：<code>{h(fmt(mctx.get('ru_warrant_tons'), '吨'))}</code>（日变 <code>{h(fmt(mctx.get('ru_warrant_chg'), signed=True))}</code>）\n"
        f"• 前20：净多 <code>{h(fmt(mctx.get('top20_net_long')))}</code>（日变 <code>{h(fmt(mctx.get('top20_net_long_chg'), signed=True))}</code>）\n"
        f"• Kronos：<code>{h(k_cons)}</code> ｜ R1 <code>{h(r1)}</code> / S1 <code>{h(s1)}</code> / 目标 <code>{h(k_target)}</code>\n"
        f"\n💡 <b>核心归因</b>：{h(notes_str)}"
    )

    if args.dry_run:
        print(plain_report)
        return 0

    save_report_to_supabase(
        sb_url,
        sb_service_key,
        reports_table,
        {
            "trade_date": trade_date,
            "target_contract": target_contract,
            "last_price": last_px,
            "ru_br_spread": to_float(mctx.get("ru_br_spread")),
            "calendar_spread": to_float(mctx.get("ru_01_05")),
            "shfe_receipt_tons": to_float(mctx.get("ru_warrant_tons")),
            "shfe_receipt_change": to_float(mctx.get("ru_warrant_chg")),
            "top20_net_pos": to_float(mctx.get("top20_net_long")),
            "top20_net_change": to_float(mctx.get("top20_net_long_chg")),
            "kronos_score": k_num,
            "total_score": total_score,
            "signal_label": label,
            "report_text": plain_report,
            "raw_payload": {
                "kronos": {k: v for k, v in kronos.items() if k != "kronos_paths"},
                "market_context": mctx,
                "options_context": octx,
                "path_forecast": pf,
            },
        },
    )

    if not push_to_openclaw(oc_url, oc_token, tg_chat, plain_report):
        push_to_telegram(tg_token, tg_chat, html_report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
