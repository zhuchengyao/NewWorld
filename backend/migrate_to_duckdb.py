"""One-time migration: copy all data from pokieticker.db (SQLite) → pokieticker.duckdb (DuckDB)."""

import sqlite3
import time
from pathlib import Path

import duckdb

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SQLITE_PATH = str(PROJECT_ROOT / "pokieticker.db")
DUCKDB_PATH = str(PROJECT_ROOT / "pokieticker.duckdb")

# Tables in dependency order (parents before children)
TABLES = [
    "tickers",
    "ohlc",
    "news_raw",
    "news_ticker",
    "layer0_results",
    "layer1_results",
    "layer2_results",
    "news_aligned",
    "batch_jobs",
    "batch_request_map",
]

CHUNK_SIZE = 10_000


def get_columns(sqlite_conn: sqlite3.Connection, table: str) -> list[str]:
    rows = sqlite_conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [row[1] for row in rows]


def migrate_table(
    sqlite_conn: sqlite3.Connection,
    duck_conn: duckdb.DuckDBPyConnection,
    table: str,
) -> int:
    cols = get_columns(sqlite_conn, table)
    col_list = ", ".join(cols)
    placeholders = ", ".join("?" * len(cols))

    total = sqlite_conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    if total == 0:
        print(f"  {table}: 0 rows, skip")
        return 0

    insert_sql = (
        f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "
        f"ON CONFLICT DO NOTHING"
    )

    inserted = 0
    cursor = sqlite_conn.execute(f"SELECT {col_list} FROM {table}")

    while True:
        chunk = cursor.fetchmany(CHUNK_SIZE)
        if not chunk:
            break
        duck_conn.executemany(insert_sql, chunk)
        inserted += len(chunk)
        print(f"  {table}: {inserted:,}/{total:,}", end="\r")

    duck_conn.commit()
    print(f"  {table}: {inserted:,} rows migrated")
    return inserted


def main() -> None:
    print(f"Source : {SQLITE_PATH}")
    print(f"Target : {DUCKDB_PATH}")
    print()

    sqlite_conn = sqlite3.connect(SQLITE_PATH)

    # Re-initialize schema in DuckDB (creates tables if not exist)
    from backend.database import init_db
    init_db()

    # Open DuckDB directly (bypass wrapper lock for bulk load)
    duck_conn = duckdb.connect(DUCKDB_PATH)

    t0 = time.time()
    total_rows = 0
    for table in TABLES:
        total_rows += migrate_table(sqlite_conn, duck_conn, table)

    duck_conn.close()
    sqlite_conn.close()

    elapsed = time.time() - t0
    print(f"\nDone: {total_rows:,} rows in {elapsed:.1f}s")


if __name__ == "__main__":
    main()
