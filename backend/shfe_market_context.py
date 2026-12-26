#!/usr/bin/env python3
"""
上期所（SHFE）& 上期能源（INE）橡胶全维市场上下文抓取模块（零第三方依赖）。
供 ru_kronos_worker.py 在调用 Gemini 研判前自动注入：
1. RU / NR / BR 主力行情、持仓变化、跨品种价差（RU-NR / RU-BR）与 RU 期限结构；
2. 主力合约前 20 会员成交持仓龙虎榜（净多空边际变化与核心席位动向）；
3. 每日注册仓单（自动兼容 2025-11-18 后新版 SHFE 统一 HTML 仓单表与旧版 .dat）；
4. 当前月份天然橡胶全球产区物候与季节性提示。

所有网络请求内置短超时与安全降级：即使交易所官网临时不可达，绝不阻塞主推演流程。
"""

import datetime
import json
import urllib.request
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Tuple

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/html, */*;q=0.8",
    "Referer": "https://www.shfe.com.cn/",
}

RECEIPT_KEYWORDS = [
    ("BR", ("丁二烯橡胶", "合成橡胶")),
    ("NR", ("20号胶", "二十号胶")),
    ("RU", ("天然橡胶",)),
]

MONTHLY_SEASONALITY: Dict[int, str] = {
    1: "国内全面停割、泰南旺产尾声；关注节前轮胎备货与青岛累库节奏",
    2: "泰北/越南逐步进入落叶停割期；节后复工与高库存消化博弈",
    3: "全球供给低谷期，云南 3 月下旬关注试割物候与春季去库拐点",
    4: "国内云南/海南陆续开割、东南亚仍低产；主力 RU05→RU09 换月",
    5: "国内外全面开割，新胶增量预期压制盘面，盯天气扰动与出口",
    6: "国内外供给爬坡、高温淡季临近，关注青岛去库放缓拐点",
    7: "国内进入旺产、老胶仓单压力初现，9-1 跨年价差交易升温",
    8: "旺产期 + RU09→RU01 换月核心月，老胶压制 09 而 01 对应纯新胶",
    9: "金九银十需求验证期，老胶向 RU11 集中，防国庆长假提保跳空",
    10: "全球高产峰期 + 泰南雨季强降雨炒作窗口，老胶注销倒计时",
    11: "RU11 老胶集中强制注销（仓单结构性清零），云南下旬开始停割",
    12: "国内停割 + 泰南旺产高峰 + 冬储博弈，RU01→RU05 主力切换，仓单处于注销后低位弹性期",
}


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s in ("-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _http_get(url: str, timeout: int = 8) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _fetch_latest(url_builder, base_date: datetime.date, max_backtrack: int = 7) -> Tuple[str, str]:
    last_err = ""
    for offset in range(max_backtrack + 1):
        d = base_date - datetime.timedelta(days=offset)
        if d.weekday() >= 5 and offset > 0:
            continue
        ds = d.strftime("%Y%m%d")
        urls = url_builder(ds)
        if isinstance(urls, str):
            urls = [urls]
        for u in urls:
            try:
                txt = _http_get(u)
                if txt and len(txt.strip()) > 20:
                    return ds, txt
            except Exception as exc:
                last_err = str(exc)
    raise RuntimeError(last_err or "未获取到有效官方日报")


class _ReceiptHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: List[Dict[str, Any]] = []
        self._in_table = False
        self._in_tr = False
        self._in_cell = False
        self._cell_tag = ""
        self._cell_text: List[str] = []
        self._cur_tr_class = ""
        self._cur_row: List[Dict[str, str]] = []
        self._cur_table: Dict[str, Any] = {}

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        amap = {k: (v or "") for k, v in attrs}
        if tag == "table":
            self._in_table = True
            self._cur_table = {"title": "", "rows": []}
        elif self._in_table and tag == "tr":
            self._in_tr = True
            self._cur_tr_class = amap.get("class", "")
            self._cur_row = []
        elif self._in_tr and tag in ("td", "th"):
            self._in_cell = True
            self._cell_tag = tag
            self._cell_text = []

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self._in_cell and tag in ("td", "th"):
            self._cur_row.append({"tag": self._cell_tag, "text": "".join(self._cell_text).strip()})
            self._in_cell = False
        elif self._in_tr and tag == "tr":
            if "special_row_type" in self._cur_tr_class and self._cur_row:
                self._cur_table["title"] = self._cur_row[0]["text"]
            elif self._cur_row and not all(c["tag"] == "th" for c in self._cur_row):
                self._cur_table["rows"].append([c["text"] for c in self._cur_row])
            self._in_tr = False
        elif self._in_table and tag == "table":
            if self._cur_table.get("title"):
                self.tables.append(self._cur_table)
            self._in_table = False


def _parse_receipts(text: str) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    if text.lstrip().startswith("{"):
        rows = json.loads(text).get("o_cursor", [])
        for r in rows:
            varname = str(r.get("VARNAME", "")).split("$")[0].strip()
            code = next((c for c, kws in RECEIPT_KEYWORDS if any(k in varname for k in kws)), None)
            if not code:
                continue
            wh = str(r.get("WHABBRNAME", "")).split("$")[0].strip()
            reg = str(r.get("REGNAME", "")).split("$")[0].strip()
            if "总计" in wh or "总计" in reg or str(r.get("ROWSTATUS", "")) == "2":
                out[f"{code}({varname})"] = {
                    "code": code,
                    "variety": varname,
                    "total_warrant": _to_float(r.get("WRTWGHTS")),
                    "daily_change": _to_float(r.get("WRTCHANGE")),
                }
        return out

    parser = _ReceiptHTMLParser()
    parser.feed(text)
    for tbl in parser.tables:
        title = tbl.get("title", "")
        code = next((c for c, kws in RECEIPT_KEYWORDS if any(k in title for k in kws)), None)
        if not code:
            continue
        for row in tbl.get("rows", []):
            if "总计" in "".join(row):
                nums = [_to_float(x) for x in row if _to_float(x) is not None]
                if nums:
                    out[f"{code}({title})"] = {
                        "code": code,
                        "variety": title,
                        "total_warrant": nums[-2] if len(nums) >= 2 else nums[-1],
                        "daily_change": nums[-1] if len(nums) >= 2 else None,
                    }
    return out


def _parse_quotes(text: str, wanted: Tuple[str, ...]) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, float]]:
    rows = json.loads(text).get("o_curinstrument", [])
    by_prod: Dict[str, List[Dict[str, Any]]] = {p: [] for p in wanted}
    ru_months: Dict[str, float] = {}
    for r in rows:
        pid = str(r.get("PRODUCTID", "")).strip().lower().split("_")[0]
        if not pid:
            pid = str(r.get("PRODUCTGROUPID", "")).strip().lower()
        dm = str(r.get("DELIVERYMONTH", "")).strip()
        if pid not in by_prod or not dm.isdigit():
            continue
        close_p = _to_float(r.get("CLOSEPRICE"))
        if pid == "ru" and close_p is not None:
            ru_months[dm[-2:]] = close_p
        by_prod[pid].append({
            "contract": f"{pid.upper()}{dm}",
            "close": close_p,
            "settle": _to_float(r.get("SETTLEMENTPRICE")),
            "chg_close": _to_float(r.get("ZD1_CHG")),
            "volume": _to_float(r.get("VOLUME")) or 0.0,
            "open_interest": _to_float(r.get("OPENINTEREST")) or 0.0,
            "oi_chg": _to_float(r.get("OPENINTERESTCHG")) or 0.0,
        })
    doms: Dict[str, Dict[str, Any]] = {}
    for p, lst in by_prod.items():
        if lst:
            doms[p.upper()] = max(lst, key=lambda x: (x["open_interest"], x["volume"]))
    return doms, ru_months


def _parse_rank_for_contracts(text: str, target_contracts: List[str]) -> Dict[str, Dict[str, Any]]:
    wanted = {c.upper() for c in target_contracts if c}
    rows = json.loads(text).get("o_cursor", [])
    acc: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        inst = str(r.get("INSTRUMENTID", "")).strip().upper()
        if inst not in wanted:
            continue
        rk = _to_float(r.get("RANK"))
        if rk is None or not (1 <= int(rk) <= 20):
            continue
        item = acc.setdefault(
            inst,
            {"contract": inst, "top20_long": 0.0, "top20_long_chg": 0.0, "top20_short": 0.0, "top20_short_chg": 0.0},
        )
        item["top20_long"] += _to_float(r.get("CJ2")) or 0.0
        item["top20_long_chg"] += _to_float(r.get("CJ2_CHG")) or 0.0
        item["top20_short"] += _to_float(r.get("CJ3")) or 0.0
        item["top20_short_chg"] += _to_float(r.get("CJ3_CHG")) or 0.0

    for item in acc.values():
        net = round(item["top20_long"] - item["top20_short"], 1)
        net_chg = round(item["top20_long_chg"] - item["top20_short_chg"], 1)
        item["top20_net_long"] = net
        item["top20_net_long_chg"] = net_chg
        item["bias"] = (
            "边际偏多" if net_chg > 500 else ("边际偏空" if net_chg < -500 else "边际中性")
        )
    return acc


def fetch_shfe_market_context(
    now_cst: Optional[datetime.datetime] = None,
) -> Dict[str, Any]:
    """
    一键抓取最新可用交易日的上期所/上期能源橡胶四维上下文（行情/跨品种价差/前20龙虎榜/注册仓单/季节性）。
    永不抛异常中断主流程。
    """
    now = now_cst or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    base_date = now.date()
    ctx: Dict[str, Any] = {
        "available": False,
        "seasonality": MONTHLY_SEASONALITY.get(base_date.month, ""),
        "quotes_date": None,
        "dominants": {},
        "cross_spreads": {},
        "top20_ranks": {},
        "receipts_date": None,
        "receipts": {},
    }

    try:
        shfe_date, shfe_kx = _fetch_latest(
            lambda ds: [
                f"https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{ds}.dat",
                f"https://tsite.shfe.com.cn/data/dailydata/kx/kx{ds}.dat",
            ],
            base_date,
        )
        shfe_doms, ru_months = _parse_quotes(shfe_kx, ("ru", "br"))
        ctx["quotes_date"] = shfe_date
        ctx["dominants"].update(shfe_doms)
        ctx["available"] = True
    except Exception as exc:
        ctx["shfe_quote_warning"] = str(exc)
        ru_months = {}

    try:
        _, ine_kx = _fetch_latest(
            lambda ds: f"https://www.ine.cn/data/tradedata/future/dailydata/kx{ds}.dat",
            base_date,
        )
        ine_doms, _ = _parse_quotes(ine_kx, ("nr",))
        ctx["dominants"].update(ine_doms)
    except Exception as exc:
        ctx["ine_quote_warning"] = str(exc)

    ru_p = ctx["dominants"].get("RU", {}).get("close")
    nr_p = ctx["dominants"].get("NR", {}).get("close")
    br_p = ctx["dominants"].get("BR", {}).get("close")
    if ru_p is not None and nr_p is not None:
        ctx["cross_spreads"]["RU_minus_NR"] = round(ru_p - nr_p, 1)
    if ru_p is not None and br_p is not None:
        ctx["cross_spreads"]["RU_minus_BR"] = round(ru_p - br_p, 1)
    if "01" in ru_months and "05" in ru_months:
        ctx["cross_spreads"]["RU_01_minus_05"] = round(ru_months["01"] - ru_months["05"], 1)
    if "05" in ru_months and "09" in ru_months:
        ctx["cross_spreads"]["RU_05_minus_09"] = round(ru_months["05"] - ru_months["09"], 1)

    try:
        shfe_targets = [
            ctx["dominants"].get("RU", {}).get("contract", ""),
            ctx["dominants"].get("BR", {}).get("contract", ""),
        ]
        _, shfe_pm = _fetch_latest(
            lambda ds: [
                f"https://www.shfe.com.cn/data/tradedata/future/dailydata/pm{ds}.dat",
                f"https://tsite.shfe.com.cn/data/dailydata/kx/pm{ds}.dat",
            ],
            base_date,
        )
        ctx["top20_ranks"].update(_parse_rank_for_contracts(shfe_pm, shfe_targets))
    except Exception as exc:
        ctx["shfe_rank_warning"] = str(exc)

    try:
        nr_target = [ctx["dominants"].get("NR", {}).get("contract", "")]
        if nr_target[0]:
            _, ine_pm = _fetch_latest(
                lambda ds: f"https://www.ine.cn/data/tradedata/future/dailydata/pm{ds}.dat",
                base_date,
            )
            ctx["top20_ranks"].update(_parse_rank_for_contracts(ine_pm, nr_target))
    except Exception as exc:
        ctx["ine_rank_warning"] = str(exc)

    try:
        rec_date, rec_txt = _fetch_latest(
            lambda ds: [
                f"https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{ds}/ZH/all.html",
                f"https://www.shfe.com.cn/data/tradedata/future/dailydata/{ds}dailystock.dat",
            ],
            base_date,
        )
        ctx["receipts_date"] = rec_date
        ctx["receipts"] = _parse_receipts(rec_txt)
    except Exception as exc:
        ctx["receipts_warning"] = str(exc)

    return ctx
