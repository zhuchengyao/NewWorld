"""Market router: dispatches data fetching to the correct source by symbol format.

Symbol conventions:
  US equities  →  AAPL, TSLA, NVDA  (no prefix)
  A-shares     →  SH600519, SZ000858
  H-shares     →  HK0700, HK9988
"""


def _market(symbol: str) -> str:
    s = symbol.upper()
    if s.startswith(("SH", "SZ")):
        return "CN_A"
    if s.startswith("HK") and s[2:].replace(".", "").isdigit():
        return "CN_H"
    return "US"


def is_chinese(symbol: str) -> bool:
    return _market(symbol) in ("CN_A", "CN_H")


def fetch_ohlc(symbol: str, start: str, end: str) -> list[dict]:
    market = _market(symbol)
    if market == "CN_A":
        from backend.baostock.client import fetch_ohlc as _f
    elif market == "CN_H":
        from backend.hkex.client import fetch_ohlc as _f
    else:
        from backend.polygon.client import fetch_ohlc as _f
    return _f(symbol, start, end)


def fetch_news(symbol: str, start: str, end: str) -> list[dict]:
    market = _market(symbol)
    if market == "CN_A":
        from backend.baostock.client import fetch_news as _f
    elif market == "CN_H":
        from backend.hkex.client import fetch_news as _f
    else:
        from backend.polygon.client import fetch_news as _f
    return _f(symbol, start, end)


def get_stock_info(symbol: str) -> dict | None:
    """Return {symbol, name, sector} from the appropriate data source."""
    market = _market(symbol)
    if market == "CN_A":
        from backend.baostock.client import get_stock_info as _f
    elif market == "CN_H":
        from backend.hkex.client import get_stock_info as _f
    else:
        return None
    return _f(symbol)


def _has_chinese(s: str) -> bool:
    return any("\u4e00" <= c <= "\u9fff" for c in s)


def search_tickers(query: str, limit: int = 10) -> list[dict]:
    """Search across all markets, routing by query format."""
    q = query.strip().upper()

    # Explicit A-share prefix
    if q.startswith(("SH", "SZ")):
        from backend.baostock.client import search_tickers as _f
        return _f(query)[:limit]

    # Explicit HK prefix
    if q.startswith("HK"):
        from backend.hkex.client import search_tickers as _f
        return _f(query)[:limit]

    # Chinese characters → A-share name search
    if _has_chinese(query):
        from backend.baostock.client import search_tickers as _f
        return _f(query)[:limit]

    # 6-digit numeric → likely A-share code
    if q.isdigit() and len(q) == 6:
        from backend.baostock.client import search_tickers as _f
        results = _f(query)
        if results:
            return results[:limit]

    # Short numeric (≤5 digits) → could be HK code
    if q.isdigit() and len(q) <= 5:
        from backend.hkex.client import search_tickers as _f
        results = _f(query)
        if results:
            return results[:limit]

    # Default: Polygon (US)
    from backend.polygon.client import search_tickers as _f
    return _f(query, limit=limit)
