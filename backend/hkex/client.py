"""yfinance client for Hong Kong-listed shares (H-shares and HK equities).

Symbol format used by this app:
  HK0700   →  Tencent     (0700.HK on Yahoo Finance)
  HK9988   →  Alibaba HK  (9988.HK)
  HK2318   →  Ping An     (2318.HK)
"""

import hashlib
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)


# ── symbol helpers ────────────────────────────────────────────────────────────

def to_yf_symbol(symbol: str) -> str:
    """HK0700 → 0700.HK"""
    s = symbol.upper()
    if s.startswith("HK"):
        return f"{s[2:]}.HK"
    if s.endswith(".HK"):
        return s
    return symbol


def to_app_symbol(yf_sym: str) -> str:
    """0700.HK → HK0700"""
    if yf_sym.upper().endswith(".HK"):
        return f"HK{yf_sym[:-3]}"
    return yf_sym


# ── OHLC ─────────────────────────────────────────────────────────────────────

def fetch_ohlc(symbol: str, start: str, end: str) -> list[dict]:
    """Return OHLC rows in HKD, compatible with the ohlc table schema."""
    import yfinance as yf

    yf_sym = to_yf_symbol(symbol)
    ticker = yf.Ticker(yf_sym)
    hist = ticker.history(start=start, end=end, auto_adjust=True)

    rows = []
    for dt, row in hist.iterrows():
        rows.append({
            "date":         dt.strftime("%Y-%m-%d"),
            "open":         float(row["Open"]),
            "high":         float(row["High"]),
            "low":          float(row["Low"]),
            "close":        float(row["Close"]),
            "volume":       float(row["Volume"]),
            "vwap":         None,
            "transactions": None,
        })
    return rows


# ── news ──────────────────────────────────────────────────────────────────────

def fetch_news(symbol: str, start: str, end: str) -> list[dict]:
    """Fetch recent news for an HK-listed stock via yfinance."""
    import yfinance as yf

    yf_sym = to_yf_symbol(symbol)
    ticker = yf.Ticker(yf_sym)

    try:
        raw_news = ticker.news or []
    except Exception as e:
        logger.warning("yfinance news failed for %s: %s", symbol, e)
        return []

    start_ts = datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
    end_ts   = datetime.strptime(end,   "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + 86400

    articles = []
    for item in raw_news:
        # yfinance 0.2.x wraps everything under item["content"]
        content  = item.get("content", item)
        news_id  = content.get("id") or item.get("id", "")
        title    = content.get("title", "")
        summary  = content.get("summary", "") or content.get("description", "")
        pub_str  = content.get("pubDate") or content.get("displayTime", "")
        provider = (content.get("provider") or {}).get("displayName", "")
        url      = (content.get("canonicalUrl") or content.get("clickThroughUrl") or {}).get("url", "")

        if not pub_str:
            continue

        try:
            pub_dt = datetime.fromisoformat(pub_str.replace("Z", "+00:00"))
            pub_ts = pub_dt.timestamp()
        except ValueError:
            continue

        if not (start_ts <= pub_ts <= end_ts):
            continue

        if not news_id:
            news_id = hashlib.sha256((url or title + pub_str).encode()).hexdigest()[:40]

        articles.append({
            "id":            news_id,
            "title":         title,
            "description":   summary,
            "publisher":     provider,
            "author":        None,
            "published_utc": pub_str,
            "article_url":   url,
            "amp_url":       None,
            "tickers":       [symbol],
            "insights":      None,
        })

    return articles


# ── stock info / search ───────────────────────────────────────────────────────

def get_stock_info(symbol: str) -> dict | None:
    """Return {symbol, name, sector} for a single HK ticker, or None."""
    import yfinance as yf

    yf_sym = to_yf_symbol(symbol)
    try:
        info = yf.Ticker(yf_sym).info
        name = info.get("longName") or info.get("shortName") or ""
        if not name:
            return None
        return {
            "symbol": symbol.upper(),
            "name":   name,
            "sector": info.get("sector"),
        }
    except Exception:
        return None


def search_tickers(query: str) -> list[dict]:
    """Look up an HK stock by code (HK0700 or bare 4-digit number)."""
    q = query.strip().upper()

    # Direct lookup: HK0700
    if q.startswith("HK") and q[2:].isdigit():
        info = get_stock_info(q)
        return [info] if info else []

    # Bare numeric: pad to 4 digits and try as HK code
    if q.isdigit() and len(q) <= 5:
        padded = q.zfill(4)
        info = get_stock_info(f"HK{padded}")
        return [info] if info else []

    return []
