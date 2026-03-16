"""Bulk-fetch OHLC history for all Chinese A-share and HK-listed stocks.

Usage:
    python -m backend.cn_bulk_fetch              # fetch both markets
    python -m backend.cn_bulk_fetch --market a   # A-shares only
    python -m backend.cn_bulk_fetch --market hk  # HK stocks only
    python -m backend.cn_bulk_fetch --days 730   # history window (default 730)
    python -m backend.cn_bulk_fetch --resume     # skip already-fetched symbols

Behaviour:
  - A-shares  : BaoStock query_all_stock() for full symbol list;
                BaoStock query_history_k_data_plus() for OHLC.
  - HK stocks : ak.stock_hk_spot_em() for symbol list (works in mainland);
                if that fails, falls back to scanning a known code range via yfinance.
                ak.stock_hk_hist() for per-symbol OHLC.
  - Checkpoint: symbols whose last_ohlc_fetch >= today are skipped when --resume.
  - Rate-limit: 0.3 s delay between requests to avoid bans.
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import date, timedelta

import baostock as bs

from backend.database import get_conn, init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

_DELAY = 0.3   # seconds between API calls
_OHLC_FIELDS = "date,open,high,low,close,volume,amount"


# ─── symbol list helpers ──────────────────────────────────────────────────────

def _get_a_share_symbols() -> list[tuple[str, str]]:
    """Return [(symbol, name), ...] for all A-share stocks via BaoStock.

    Uses yesterday's date because query_all_stock returns 0 results for today
    if the market hasn't opened yet.
    """
    yesterday = (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
    log.info("Fetching A-share stock list for %s …", yesterday)

    bs.login()
    try:
        rs = bs.query_all_stock(day=yesterday)
        rows: list[tuple[str, str]] = []
        while rs.next():
            d = dict(zip(rs.fields, rs.get_row_data()))
            code = d.get("code", "")      # sh.600519
            name = d.get("code_name", "")
            # Only keep tradeable A-shares (6xxxxx SH, 0/3xxxxx SZ)
            if code.startswith("sh.") and code[3:].startswith("6"):
                rows.append((f"SH{code[3:]}", name))
            elif code.startswith("sz.") and (
                code[3:].startswith("0") or code[3:].startswith("3")
            ):
                rows.append((f"SZ{code[3:]}", name))
    finally:
        bs.logout()

    log.info("A-share list: %d symbols", len(rows))
    return rows


def _get_hk_symbols() -> list[tuple[str, str]]:
    """Return [(symbol, name), ...] for all HK-listed stocks.

    Primary: ak.stock_hk_spot_em() — works from mainland China.
    Fallback: scan code range 0001–9999 via yfinance (slow, use sparingly).
    """
    import akshare as ak
    import pandas as pd

    # ── primary: AkShare Eastmoney ──────────────────────────────────────────
    try:
        log.info("Fetching HK stock list via AkShare …")
        df = ak.stock_hk_spot_em()
        # Columns include: 代码, 名称
        code_col = next((c for c in df.columns if "代码" in c), None)
        name_col = next((c for c in df.columns if "名称" in c), None)
        if code_col and name_col:
            symbols = []
            for _, row in df.iterrows():
                code = str(row[code_col]).zfill(5)   # '700' → '00700'
                name = str(row[name_col])
                symbols.append((f"HK{code}", name))
            log.info("HK list via AkShare: %d symbols", len(symbols))
            return symbols
    except Exception as e:
        log.warning("ak.stock_hk_spot_em() failed (%s); using yfinance fallback", e)

    # ── fallback: yfinance probe over known code ranges ─────────────────────
    # Main Board: 0001-6999, GEM: 8001-8600, HKEX ETFs/REITs included
    # We only probe codes that actually have yfinance data (skips empties fast).
    import yfinance as yf

    log.info("Probing HK codes via yfinance (this takes a while) …")
    ranges = list(range(1, 7000)) + list(range(8001, 8650))
    symbols: list[tuple[str, str]] = []
    for n in ranges:
        sym = f"HK{n:04d}"
        yf_sym = f"{n:04d}.HK"
        try:
            info = yf.Ticker(yf_sym).info
            name = info.get("longName") or info.get("shortName") or ""
            if name:
                symbols.append((sym, name))
                log.debug("  found %s — %s", sym, name)
        except Exception:
            pass
        time.sleep(0.05)

    log.info("HK list via yfinance probe: %d symbols", len(symbols))
    return symbols


# ─── OHLC fetch helpers ───────────────────────────────────────────────────────

def _fetch_a_ohlc(bs_code: str, start: str, end: str) -> list[dict]:
    """Fetch A-share OHLC while a BaoStock session is already open."""
    rs = bs.query_history_k_data_plus(
        bs_code,
        _OHLC_FIELDS,
        start_date=start,
        end_date=end,
        frequency="d",
        adjustflag="2",
    )
    rows = []
    while rs.next():
        d = dict(zip(rs.fields, rs.get_row_data()))
        try:
            vol = float(d["volume"]) if d["volume"] else None
            amt = float(d["amount"]) if d["amount"] else None
            vwap = (amt / vol) if vol and amt and vol > 0 else None
            rows.append({
                "date":         d["date"],
                "open":         float(d["open"])  if d["open"]  else None,
                "high":         float(d["high"])  if d["high"]  else None,
                "low":          float(d["low"])   if d["low"]   else None,
                "close":        float(d["close"]) if d["close"] else None,
                "volume":       vol,
                "vwap":         vwap,
                "transactions": None,
            })
        except (ValueError, ZeroDivisionError):
            continue
    return rows


def _fetch_hk_ohlc(hk_code: str, start: str, end: str) -> list[dict]:
    """Fetch HK stock OHLC via AkShare stock_hk_hist().

    hk_code: '09988' (5-digit, zero-padded, no 'HK' prefix)
    Columns: 日期, 开盘, 收盘, 最高, 最低, 成交量, 成交额, ...
    """
    import akshare as ak
    import pandas as pd

    try:
        df = ak.stock_hk_hist(
            symbol=hk_code,
            period="daily",
            start_date=start.replace("-", ""),
            end_date=end.replace("-", ""),
            adjust="qfq",
        )
    except Exception as e:
        log.debug("  ak.stock_hk_hist(%s) failed: %s", hk_code, e)
        return []

    if df is None or df.empty:
        return []

    col_map = {
        "日期": "date",
        "开盘": "open",
        "最高": "high",
        "最低": "low",
        "收盘": "close",
        "成交量": "volume",
        "成交额": "amount",
    }
    df = df.rename(columns=col_map)

    rows = []
    for _, row in df.iterrows():
        try:
            vol = float(row["volume"]) if "volume" in row and row["volume"] else None
            amt = float(row["amount"]) if "amount" in row and row["amount"] else None
            vwap = (amt / vol) if vol and amt and vol > 0 else None
            rows.append({
                "date":         str(row["date"])[:10],
                "open":         float(row["open"])  if row["open"]  else None,
                "high":         float(row["high"])  if row["high"]  else None,
                "low":          float(row["low"])   if row["low"]   else None,
                "close":        float(row["close"]) if row["close"] else None,
                "volume":       vol,
                "vwap":         vwap,
                "transactions": None,
            })
        except (ValueError, ZeroDivisionError, KeyError):
            continue
    return rows


# ─── database helpers ─────────────────────────────────────────────────────────

def _upsert_ticker(symbol: str, name: str) -> None:
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO tickers (symbol, name)
               VALUES (?, ?)
               ON CONFLICT (symbol) DO UPDATE SET name = EXCLUDED.name
               WHERE tickers.name IS NULL OR tickers.name = ''""",
            (symbol, name),
        )
        conn.commit()
    finally:
        conn.close()


def _already_fetched_today(symbol: str, today: str) -> bool:
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT last_ohlc_fetch FROM tickers WHERE symbol = ?", (symbol,)
        ).fetchone()
    finally:
        conn.close()
    if row and row.get("last_ohlc_fetch") and row["last_ohlc_fetch"] >= today:
        return True
    return False


def _store_ohlc(symbol: str, rows: list[dict], end: str) -> int:
    if not rows:
        return 0
    conn = get_conn()
    try:
        n = 0
        for row in rows:
            conn.execute(
                """INSERT INTO ohlc
                   (symbol, date, open, high, low, close, volume, vwap, transactions)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT DO NOTHING""",
                (symbol, row["date"], row["open"], row["high"], row["low"],
                 row["close"], row["volume"], row["vwap"], row["transactions"]),
            )
            n += 1
        conn.execute(
            "UPDATE tickers SET last_ohlc_fetch = ? WHERE symbol = ?",
            (end, symbol),
        )
        conn.commit()
    finally:
        conn.close()
    return n


# ─── bulk fetch routines ──────────────────────────────────────────────────────

def fetch_all_a_shares(start: str, end: str, resume: bool) -> dict:
    today = date.today().isoformat()
    symbols = _get_a_share_symbols()
    total = len(symbols)
    done = skipped = errors = rows_total = 0

    log.info("Starting A-share bulk fetch: %d symbols, %s → %s", total, start, end)
    bs.login()
    try:
        for i, (symbol, name) in enumerate(symbols, 1):
            _upsert_ticker(symbol, name)

            if resume and _already_fetched_today(symbol, today):
                skipped += 1
                if skipped % 100 == 0:
                    log.info("  [%d/%d] skipped %d already-fetched", i, total, skipped)
                continue

            bs_code = f"sh.{symbol[2:]}" if symbol.startswith("SH") else f"sz.{symbol[2:]}"
            try:
                rows = _fetch_a_ohlc(bs_code, start, end)
                n = _store_ohlc(symbol, rows, end)
                rows_total += n
                done += 1
                if done % 50 == 0:
                    log.info(
                        "  [%d/%d] done=%d skipped=%d errors=%d rows=%d",
                        i, total, done, skipped, errors, rows_total,
                    )
            except Exception as e:
                log.warning("  %s failed: %s", symbol, e)
                errors += 1

            time.sleep(_DELAY)
    finally:
        bs.logout()

    log.info(
        "A-share fetch complete: done=%d skipped=%d errors=%d rows=%d",
        done, skipped, errors, rows_total,
    )
    return {"done": done, "skipped": skipped, "errors": errors, "rows": rows_total}


def fetch_all_hk_stocks(start: str, end: str, resume: bool) -> dict:
    today = date.today().isoformat()
    symbols = _get_hk_symbols()
    total = len(symbols)
    done = skipped = errors = rows_total = 0

    log.info("Starting HK bulk fetch: %d symbols, %s → %s", total, start, end)

    for i, (symbol, name) in enumerate(symbols, 1):
        _upsert_ticker(symbol, name)

        if resume and _already_fetched_today(symbol, today):
            skipped += 1
            continue

        # HK code for AkShare: strip 'HK' prefix, zero-pad to 5 digits
        hk_code = symbol[2:].zfill(5)
        try:
            rows = _fetch_hk_ohlc(hk_code, start, end)
            n = _store_ohlc(symbol, rows, end)
            rows_total += n
            done += 1
            if done % 50 == 0:
                log.info(
                    "  [%d/%d] done=%d skipped=%d errors=%d rows=%d",
                    i, total, done, skipped, errors, rows_total,
                )
        except Exception as e:
            log.warning("  %s failed: %s", symbol, e)
            errors += 1

        time.sleep(_DELAY)

    log.info(
        "HK fetch complete: done=%d skipped=%d errors=%d rows=%d",
        done, skipped, errors, rows_total,
    )
    return {"done": done, "skipped": skipped, "errors": errors, "rows": rows_total}


# ─── CLI entry point ──────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Bulk-fetch CN/HK OHLC data")
    parser.add_argument(
        "--market", choices=["a", "hk", "all"], default="all",
        help="Which market to fetch (default: all)",
    )
    parser.add_argument(
        "--days", type=int, default=730,
        help="Number of history days to fetch (default: 730)",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="Skip symbols already fetched today",
    )
    args = parser.parse_args()

    init_db()

    today = date.today()
    end   = today.isoformat()
    start = (today - timedelta(days=args.days)).isoformat()

    results: dict[str, dict] = {}

    if args.market in ("a", "all"):
        results["a_shares"] = fetch_all_a_shares(start, end, args.resume)

    if args.market in ("hk", "all"):
        results["hk_stocks"] = fetch_all_hk_stocks(start, end, args.resume)

    print("\n=== Summary ===")
    for market, stats in results.items():
        print(
            f"  {market}: done={stats['done']} skipped={stats['skipped']} "
            f"errors={stats['errors']} rows={stats['rows']}"
        )


if __name__ == "__main__":
    main()
