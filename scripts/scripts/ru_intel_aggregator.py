import datetime as dt
import html
import json
import os
import sys
import urllib.error
import urllib.request

import akshare as ak
import pandas as pd

# 基础配置
SUPABASE_URL = os.environ["SUPABASE_URL"].rstrip("/")
SUPABASE_READ_KEY = os.environ["SUPABASE_KEY"]
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", SUPABASE_READ_KEY)
SIGNALS_TABLE = os.environ.get("SUPABASE_TABLE", "ru_signals")
REPORTS_TABLE = os.environ.get("SUPABASE_REPORTS_TABLE", "ru_intel_reports")

# 推送配置
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
OPENCLAW_HOOK_URL = os.environ.get("OPENCLAW_HOOK_URL", "")
OPENCLAW_HOOK_TOKEN = os.environ.get("OPENCLAW_HOOK_TOKEN", "")

# 标的配置
TARGET_CONTRACT = os.environ.get("TARGET_CONTRACT", "RU2705").upper()
NEAR_CONTRACT = os.environ.get("NEAR_CONTRACT", "RU0").upper()
BR_CONTRACT = os.environ.get("BR_CONTRACT", "BR0").upper()
POSITION_SIDE = os.environ.get("POSITION_SIDE", "SHORT").upper()
POSITION_COST = float(os.environ.get("POSITION_COST", "20000"))


def supabase_headers(key, extra=None):
    headers = {"apikey": key}
    if key.startswith("eyJ"):
        headers["Authorization"] = f"Bearer {key}"
    if extra:
        headers.update(extra)
    return headers


def http_json(url, method="GET", headers=None, payload=None, timeout=20):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body) if body else {}


def pick(record, *keys, default=None):
    for k in keys:
        if k in record and record[k] not in (None, ""):
            return record[k]
    return default


def to_float(val):
    try:
        return float(str(val).replace(",", "").strip())
    except Exception:
        return None


def recent_dates(days=7):
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).date()
    return [(today - dt.timedelta(days=i)).strftime("%Y%m%d") for i in range(days)]


# 1. 读取 Supabase 最新 Kronos 量化信号
def fetch_kronos_signal():
    url = f"{SUPABASE_URL}/rest/v1/{SIGNALS_TABLE}?select=*&order=created_at.desc&limit=1"
    headers = supabase_headers(SUPABASE_READ_KEY, {"Accept": "application/json"})
    try:
        rows = http_json(url, headers=headers)
        return rows[0] if rows else {}
    except Exception as e:
        print(f"[WARN] Supabase ru_signals fetch failed: {e}", file=sys.stderr)
        return {}


# 2. 抓取行情、月差与天胶/合成胶价差
def fetch_spread_metrics():
    def last_close(symbol):
        try:
            df = ak.futures_zh_daily_sina(symbol=symbol)
            if df is not None and not df.empty:
                return to_float(df.iloc[-1]["close"])
        except Exception as e:
            print(f"[WARN] Price fetch failed for {symbol}: {e}", file=sys.stderr)
        return None

    target_px = last_close(TARGET_CONTRACT)
    near_px = last_close(NEAR_CONTRACT)
    br_px = last_close(BR_CONTRACT)

    ru_br_spread = round(near_px - br_px, 1) if (near_px and br_px) else None
    cal_spread = round(target_px - near_px, 1) if (target_px and near_px) else None
    return {
        "target_price": target_px,
        "near_price": near_px,
        "br_price": br_px,
        "ru_br_spread": ru_br_spread,
        "calendar_spread": cal_spread,
    }


# 3. 抓取上期所天胶仓单日报
def fetch_shfe_receipt():
    fn = getattr(ak, "futures_warehouse_receipt_shfe", None) or getattr(
        ak, "futures_shfe_warehouse_receipt", None
    )
    if fn is None:
        return {"date": None, "tons": None, "change": None}

    for d in recent_dates(7):
        try:
            res = fn(date=d)
            if isinstance(res, dict):
                df = None
                for k, v in res.items():
                    if "天然橡胶" in str(k) or str(k).lower() == "ru":
                        df = v
                        break
                if df is None or df.empty:
                    continue
                total_row = df[df.astype(str).apply(lambda r: r.str.contains("总计|合计").any(), axis=1)]
                row = total_row.iloc[-1] if not total_row.empty else df.iloc[-1]
                nums = [to_float(x) for x in row.values if to_float(x) is not None]
                tons = nums[-2] if len(nums) >= 2 else (nums[-1] if nums else None)
                chg = nums[-1] if len(nums) >= 2 else None
                return {"date": d, "tons": tons, "change": chg}
        except Exception:
            continue
    return {"date": None, "tons": None, "change": None}


# 4. 抓取上期所 RU 龙虎榜前20持仓
def fetch_shfe_rank():
    fn = getattr(ak, "futures_rank_table_shfe", None) or getattr(
        ak, "get_shfe_rank_table", None
    )
    if fn is None:
        return {"date": None, "long_total": None, "short_total": None, "net": None, "net_chg": None}

    for d in recent_dates(7):
        try:
            res = fn(date=d, vars_list=["RU"])
            if not isinstance(res, dict) or not res:
                continue
            df = res.get(TARGET_CONTRACT.lower()) or res.get(TARGET_CONTRACT)
            if df is None:
                ru_dfs = [v for k, v in res.items() if str(k).lower().startswith("ru") and isinstance(v, pd.DataFrame) and not v.empty]
                if not ru_dfs:
                    continue
                df = ru_dfs[0]

            cols = {c: str(c) for c in df.columns}
            long_col = next((c for c in cols if "long_open_interest" == c or ("买" in c and "增" not in c)), None)
            long_chg_col = next((c for c in cols if "long_open_interest_chg" == c or ("买" in c and "增" in c)), None)
            short_col = next((c for c in cols if "short_open_interest" == c or ("卖" in c and "增" not in c)), None)
            short_chg_col = next((c for c in cols if "short_open_interest_chg" == c or ("卖" in c and "增" in c)), None)

            if not (long_col and short_col):
                continue

            sub = df.head(20)
            long_sum = pd.to_numeric(sub[long_col], errors="coerce").sum()
            short_sum = pd.to_numeric(sub[short_col], errors="coerce").sum()
            long_chg = pd.to_numeric(sub[long_chg_col], errors="coerce").sum() if long_chg_col else 0.0
            short_chg = pd.to_numeric(sub[short_chg_col], errors="coerce").sum() if short_chg_col else 0.0
            return {
                "date": d,
                "long_total": round(float(long_sum), 0),
                "short_total": round(float(short_sum), 0),
                "net": round(float(long_sum - short_sum), 0),
                "net_chg": round(float(long_chg - short_chg), 0),
            }
        except Exception:
            continue
    return {"date": None, "long_total": None, "short_total": None, "net": None, "net_chg": None}


# 5. 四维加权综合打分（-100 极空 ~ +100 极多）
def score_intelligence(kronos, spread, receipt, rank):
    score = 0
    notes = []

    if spread["ru_br_spread"] is not None:
        if spread["ru_br_spread"] > 3000:
            score -= 15
            notes.append("RU-BR高溢价压制天胶上方空间")
        elif spread["ru_br_spread"] < 1500:
            score += 10
            notes.append("RU-BR价差偏低，下方有替代支撑")

    if receipt["change"] is not None:
        if receipt["change"] > 500:
            score -= 15
            notes.append("上期所仓单明显回升，交割压力增加")
        elif receipt["change"] < -500:
            score += 15
            notes.append("仓单加速去化，近月存逼仓支撑")

    if rank["net"] is not None:
        if rank["net"] < -15000 and (rank["net_chg"] or 0) < 0:
            score -= 20
            notes.append("前20席位净空扩大，主力压盘明显")
        elif rank["net"] > 10000 and (rank["net_chg"] or 0) > 0:
            score += 20
            notes.append("前20席位净多增仓，资金推涨积极")

    k_score = to_float(pick(kronos, "score", "signal_score"))
    if k_score is not None:
        if k_score <= -0.3:
            score -= 30
            notes.append("Kronos量化偏空")
        elif k_score >= 0.3:
            score += 30
            notes.append("Kronos量化偏多")

    if score <= -35:
        label = "偏空（逢高空/持有空单占优）"
    elif score >= 35:
        label = "偏多（警惕空单回撤/锁仓防守）"
    else:
        label = "震荡博弈（轻仓高抛低吸，严守点位）"

    return max(-100, min(100, score)), label, notes


def save_report_to_supabase(row):
    url = f"{SUPABASE_URL}/rest/v1/{REPORTS_TABLE}"
    headers = supabase_headers(
        SUPABASE_SERVICE_KEY,
        {"Content-Type": "application/json", "Prefer": "return=minimal"},
    )
    try:
        http_json(url, method="POST", headers=headers, payload=row)
        print(f"[OK] Saved report to Supabase table '{REPORTS_TABLE}'.")
    except Exception as e:
        print(f"[WARN] Failed saving report to Supabase: {e}", file=sys.stderr)


def push_to_openclaw(plain_report):
    if not OPENCLAW_HOOK_URL:
        return False
    headers = {"Content-Type": "application/json"}
    if OPENCLAW_HOOK_TOKEN:
        headers["Authorization"] = f"Bearer {OPENCLAW_HOOK_TOKEN}"
    payload = {
        "message": (
            "收到最新 GitHub Actions 天然橡胶四维量化战报，请简明解读重点变化并给出针对我 RU2705 空单的操作提示：\n\n"
            + plain_report
        ),
        "deliver": True,
        "channel": "telegram",
        "to": TELEGRAM_CHAT_ID,
    }
    try:
        http_json(OPENCLAW_HOOK_URL, method="POST", headers=headers, payload=payload)
        print("[OK] Dispatched report to OpenClaw webhook.")
        return True
    except Exception as e:
        print(f"[WARN] OpenClaw webhook failed, falling back to Telegram: {e}", file=sys.stderr)
        return False


def push_to_telegram(html_msg):
    if not (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID):
        print("[WARN] Telegram credentials missing, skip direct push.", file=sys.stderr)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    res = http_json(
        url,
        method="POST",
        headers={"Content-Type": "application/json"},
        payload={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": html_msg,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    if not res.get("ok"):
        raise RuntimeError(f"Telegram sendMessage failed: {res}")
    print("[OK] Direct Telegram notification sent.")


def fmt(val, suffix=""):
    return f"{val}{suffix}" if val is not None else "N/A"


def main():
    kronos = fetch_kronos_signal()
    spread = fetch_spread_metrics()
    receipt = fetch_shfe_receipt()
    rank = fetch_shfe_rank()

    total_score, label, notes = score_intelligence(kronos, spread, receipt, rank)

    last_px = spread["target_price"] or to_float(pick(kronos, "close", "last_price", "price"))
    r1 = pick(kronos, "r1", "resistance_1", "p90", default="N/A")
    s1 = pick(kronos, "s1", "support_1", "p10", default="N/A")
    target = pick(kronos, "target", "p50", "target_price", default="N/A")
    k_score = to_float(pick(kronos, "score", "signal_score"))
    k_advice = pick(kronos, "advice", "summary", "signal", default="N/A")

    pnl_hint = "N/A"
    if last_px is not None:
        diff = round((POSITION_COST - last_px) if POSITION_SIDE == "SHORT" else (last_px - POSITION_COST), 1)
        pnl_hint = f"{'+' if diff >= 0 else ''}{diff} 点（成本 {POSITION_COST:.0f}）"

    now_str = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    trade_date = rank["date"] or receipt["date"] or now_str[:10]
    notes_str = "；".join(notes) if notes else "各维度暂未触发极端阈值"

    plain_report = (
        f"【Kronos RU 四维综合战报 | {now_str}】\n"
        f"合约: {TARGET_CONTRACT} | 最新价: {fmt(last_px)}\n"
        f"综合评分: {total_score:+d}/100 → {label}\n"
        f"持仓浮盈亏({POSITION_SIDE}): {pnl_hint}\n\n"
        f"1) 宏观与价差: RU-BR={fmt(spread['ru_br_spread'])} | 远近月差={fmt(spread['calendar_spread'])}\n"
        f"2) 上期所仓单({fmt(receipt['date'])}): {fmt(receipt['tons'], '吨')} (日变 {fmt(receipt['change'])})\n"
        f"3) 龙虎榜前20({fmt(rank['date'])}): 净持仓 {fmt(rank['net'])} (日变 {fmt(rank['net_chg'])})\n"
        f"4) Kronos量化: 评分 {fmt(k_score)} | R1={r1} / S1={s1} / 目标={target}\n"
        f"模型建议: {k_advice}\n"
        f"核心归因: {notes_str}"
    )

    html_report = (
        f"🛰 <b>Kronos RU 四维量化战报</b> <code>{html.escape(now_str)}</code>\n\n"
        f"📌 合约：<code>{html.escape(TARGET_CONTRACT)}</code> | 最新价：<code>{html.escape(fmt(last_px))}</code>\n"
        f"🧭 综合判断：<b>{total_score:+d}/100</b> · {html.escape(label)}\n"
        f"💼 持仓参考({html.escape(POSITION_SIDE)})：<code>{html.escape(pnl_hint)}</code>\n\n"
        f"<b>1. 价差结构</b>：RU-BR <code>{html.escape(fmt(spread['ru_br_spread']))}</code> ｜ 远近月差 <code>{html.escape(fmt(spread['calendar_spread']))}</code>\n"
        f"<b>2. 交易所仓单</b>：<code>{html.escape(fmt(receipt['tons'], '吨'))}</code>（日变 <code>{html.escape(fmt(receipt['change']))}</code>）\n"
        f"<b>3. 龙虎榜前20</b>：净持仓 <code>{html.escape(fmt(rank['net']))}</code>（日变 <code>{html.escape(fmt(rank['net_chg']))}</code>）\n"
        f"<b>4. Kronos点位</b>：R1 <code>{html.escape(str(r1))}</code> ｜ S1 <code>{html.escape(str(s1))}</code> ｜ 目标 <code>{html.escape(str(target))}</code>\n\n"
        f"💡 <b>归因</b>：{html.escape(notes_str)}"
    )

    save_report_to_supabase(
        {
            "trade_date": str(trade_date),
            "target_contract": TARGET_CONTRACT,
            "last_price": last_px,
            "ru_br_spread": spread["ru_br_spread"],
            "calendar_spread": spread["calendar_spread"],
            "shfe_receipt_tons": receipt["tons"],
            "shfe_receipt_change": receipt["change"],
            "top20_net_pos": rank["net"],
            "top20_net_change": rank["net_chg"],
            "kronos_score": k_score,
            "total_score": total_score,
            "signal_label": label,
            "report_text": plain_report,
            "raw_payload": {
                "kronos": kronos,
                "spread": spread,
                "receipt": receipt,
                "rank": rank,
            },
        }
    )

    if not push_to_openclaw(plain_report):
        push_to_telegram(html_report)


if __name__ == "__main__":
    main()
