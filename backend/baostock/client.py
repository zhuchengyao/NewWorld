"""BaoStock client for Chinese A-shares (Shanghai/Shenzhen).

Symbol format used by this app:
  SH600519  →  Kweichow Moutai (Shanghai)
  SZ000858  →  Wuliangye (Shenzhen)

BaoStock internally uses sh.600519 / sz.000858.
News is fetched via AkShare (Eastmoney).
"""

import hashlib
import logging
from contextlib import contextmanager
from datetime import datetime

import baostock as bs

logger = logging.getLogger(__name__)

_OHLC_FIELDS = "date,open,high,low,close,volume,amount"


# ── symbol helpers ────────────────────────────────────────────────────────────

def to_bs_code(symbol: str) -> str:
    """SH600519 → sh.600519"""
    s = symbol.upper()
    if s.startswith("SH"):
        return f"sh.{s[2:]}"
    if s.startswith("SZ"):
        return f"sz.{s[2:]}"
    return symbol.lower()


def to_num_code(symbol: str) -> str:
    """SH600519 → 600519"""
    s = symbol.upper()
    if s.startswith(("SH", "SZ")):
        return s[2:]
    return s


# ── session ───────────────────────────────────────────────────────────────────

@contextmanager
def _session():
    bs.login()
    try:
        yield
    finally:
        bs.logout()


# ── OHLC ─────────────────────────────────────────────────────────────────────

def fetch_ohlc(symbol: str, start: str, end: str) -> list[dict]:
    """Return OHLC rows compatible with the ohlc table schema."""
    code = to_bs_code(symbol)
    rows = []

    with _session():
        rs = bs.query_history_k_data_plus(
            code,
            _OHLC_FIELDS,
            start_date=start,
            end_date=end,
            frequency="d",
            adjustflag="2",   # 前复权 (forward-adjusted)
        )
        while rs.next():
            d = dict(zip(rs.fields, rs.get_row_data()))
            try:
                vol = float(d["volume"]) if d["volume"] else None
                amt = float(d["amount"]) if d["amount"] else None
                vwap = (amt / vol) if vol and amt and vol > 0 else None
                rows.append({
                    "date": d["date"],
                    "open":   float(d["open"])  if d["open"]  else None,
                    "high":   float(d["high"])  if d["high"]  else None,
                    "low":    float(d["low"])   if d["low"]   else None,
                    "close":  float(d["close"]) if d["close"] else None,
                    "volume": vol,
                    "vwap":   vwap,
                    "transactions": None,
                })
            except (ValueError, ZeroDivisionError):
                continue

    return rows


# ── news (AkShare / Eastmoney) ────────────────────────────────────────────────

def fetch_news(symbol: str, start: str, end: str) -> list[dict]:
    """Fetch A-share news from Eastmoney via AkShare."""
    import akshare as ak

    code = to_num_code(symbol)
    try:
        df = ak.stock_news_em(symbol=code)
    except Exception as e:
        logger.warning("AkShare news failed for %s: %s", symbol, e)
        return []

    # Column name map (Chinese)
    col = {
        "title":     "新闻标题",
        "body":      "新闻内容",
        "published": "发布时间",
        "publisher": "文章来源",
        "url":       "新闻链接",
    }

    start_dt = datetime.strptime(start, "%Y-%m-%d")
    end_dt   = datetime.strptime(end,   "%Y-%m-%d")

    articles = []
    for _, row in df.iterrows():
        pub_str = str(row.get(col["published"], ""))
        try:
            pub_dt = datetime.strptime(pub_str[:10], "%Y-%m-%d")
        except ValueError:
            continue
        if not (start_dt <= pub_dt <= end_dt):
            continue

        url   = str(row.get(col["url"],   ""))
        title = str(row.get(col["title"], ""))
        if not url and not title:
            continue

        news_id  = hashlib.sha256((url or title + pub_str).encode()).hexdigest()[:40]
        pub_utc  = pub_str.replace(" ", "T") + "+08:00" if len(pub_str) >= 16 else pub_str + "T00:00:00+08:00"

        articles.append({
            "id":            news_id,
            "title":         title,
            "description":   str(row.get(col["body"], "")),
            "publisher":     str(row.get(col["publisher"], "东方财富")),
            "author":        None,
            "published_utc": pub_utc,
            "article_url":   url,
            "amp_url":       None,
            "tickers":       [symbol],
            "insights":      None,
        })

    return articles


# ── stock info / search ───────────────────────────────────────────────────────

def get_stock_info(symbol: str) -> dict | None:
    """Return {symbol, name, sector} for a single A-share, or None."""
    code = to_bs_code(symbol)
    with _session():
        rs = bs.query_stock_basic(code=code)
        if rs.next():
            d = dict(zip(rs.fields, rs.get_row_data()))
            if d.get("status") == "1":   # only active stocks
                return {
                    "symbol": symbol.upper(),
                    "name":   d.get("code_name", ""),
                    "sector": None,
                }
    return None


def search_tickers(query: str) -> list[dict]:
    """Search A-share stocks by code prefix or Chinese name."""
    from datetime import date

    q = query.strip().upper()
    results = []

    # Direct code lookup: SH600519 or SZ000858
    if (q.startswith("SH") or q.startswith("SZ")) and q[2:].isdigit():
        info = get_stock_info(q)
        if info:
            return [info]

    # Pure numeric: try both exchanges
    if q.isdigit() and len(q) == 6:
        for prefix in ("SH", "SZ"):
            info = get_stock_info(f"{prefix}{q}")
            if info:
                results.append(info)
        if results:
            return results

    # Full text / partial scan via query_all_stock
    today = date.today().strftime("%Y-%m-%d")
    with _session():
        rs = bs.query_all_stock(day=today)
        while rs.next():
            d = dict(zip(rs.fields, rs.get_row_data()))
            code = d.get("code", "")      # sh.600519
            name = d.get("code_name", "")

            if code.startswith("sh."):
                sym = f"SH{code[3:]}"
            elif code.startswith("sz."):
                sym = f"SZ{code[3:]}"
            else:
                continue

            if q.lower() in name.lower() or q in sym:
                results.append({"symbol": sym, "name": name, "sector": None})
            if len(results) >= 10:
                break

    return results
