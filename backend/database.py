import threading

import duckdb

from backend.config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS tickers (
    symbol        VARCHAR PRIMARY KEY,
    name          VARCHAR,
    sector        VARCHAR,
    last_ohlc_fetch   VARCHAR,
    last_news_fetch   VARCHAR
);

CREATE TABLE IF NOT EXISTS ohlc (
    symbol        VARCHAR NOT NULL,
    date          VARCHAR NOT NULL,
    open          DOUBLE,
    high          DOUBLE,
    low           DOUBLE,
    close         DOUBLE,
    volume        DOUBLE,
    vwap          DOUBLE,
    transactions  INTEGER,
    PRIMARY KEY (symbol, date)
);

CREATE TABLE IF NOT EXISTS news_raw (
    id            VARCHAR PRIMARY KEY,
    title         VARCHAR,
    description   VARCHAR,
    publisher     VARCHAR,
    author        VARCHAR,
    published_utc VARCHAR,
    article_url   VARCHAR,
    image_url     VARCHAR,
    amp_url       VARCHAR,
    tickers_json  VARCHAR,
    insights_json VARCHAR
);

CREATE TABLE IF NOT EXISTS news_ticker (
    news_id       VARCHAR NOT NULL,
    symbol        VARCHAR NOT NULL,
    PRIMARY KEY (news_id, symbol)
);

CREATE TABLE IF NOT EXISTS layer0_results (
    news_id       VARCHAR NOT NULL,
    symbol        VARCHAR NOT NULL,
    passed        INTEGER NOT NULL,
    reason        VARCHAR,
    PRIMARY KEY (news_id, symbol)
);

CREATE TABLE IF NOT EXISTS layer1_results (
    news_id             VARCHAR NOT NULL,
    symbol              VARCHAR NOT NULL,
    relevance           VARCHAR,
    key_discussion      VARCHAR,
    chinese_summary     VARCHAR,
    sentiment           VARCHAR,
    discussion          VARCHAR,
    reason_growth       VARCHAR,
    reason_decrease     VARCHAR,
    PRIMARY KEY (news_id, symbol)
);

CREATE TABLE IF NOT EXISTS layer2_results (
    news_id          VARCHAR NOT NULL,
    symbol           VARCHAR NOT NULL,
    discussion       VARCHAR,
    growth_reasons   VARCHAR,
    decrease_reasons VARCHAR,
    created_at       VARCHAR,
    PRIMARY KEY (news_id, symbol)
);

CREATE TABLE IF NOT EXISTS news_aligned (
    news_id       VARCHAR NOT NULL,
    symbol        VARCHAR NOT NULL,
    trade_date    VARCHAR NOT NULL,
    published_utc VARCHAR,
    ret_t0        DOUBLE,
    ret_t1        DOUBLE,
    ret_t3        DOUBLE,
    ret_t5        DOUBLE,
    ret_t10       DOUBLE,
    PRIMARY KEY (news_id, symbol)
);
CREATE INDEX IF NOT EXISTS idx_news_aligned_symbol_date ON news_aligned(symbol, trade_date);

CREATE TABLE IF NOT EXISTS batch_jobs (
    batch_id      VARCHAR PRIMARY KEY,
    symbol        VARCHAR,
    status        VARCHAR,
    total         INTEGER,
    completed     INTEGER DEFAULT 0,
    created_at    VARCHAR,
    finished_at   VARCHAR
);

CREATE TABLE IF NOT EXISTS batch_request_map (
    batch_id      VARCHAR NOT NULL,
    custom_id     VARCHAR NOT NULL,
    symbol        VARCHAR NOT NULL,
    article_ids   VARCHAR NOT NULL,
    PRIMARY KEY (batch_id, custom_id)
);
"""

_lock = threading.Lock()
_conn: duckdb.DuckDBPyConnection | None = None


def _get_raw_conn() -> duckdb.DuckDBPyConnection:
    global _conn
    if _conn is None:
        _conn = duckdb.connect(settings.database_path)
    return _conn


def get_conn() -> "_Conn":
    """Acquire the shared DuckDB connection. Call .close() when done."""
    _lock.acquire()
    return _Conn(_get_raw_conn())


class _Conn:
    """Thread-safe wrapper around a shared DuckDB connection.

    Mimics the sqlite3 dict-row API used throughout the codebase.
    The global lock is held from get_conn() until close().
    """

    def __init__(self, conn: duckdb.DuckDBPyConnection) -> None:
        self._conn = conn

    def execute(self, sql: str, params=None) -> "_Conn":
        if params is not None:
            self._conn.execute(sql, list(params))
        else:
            self._conn.execute(sql)
        return self

    def executescript(self, script: str) -> None:
        for stmt in script.split(";"):
            s = stmt.strip()
            if s:
                self._conn.execute(s)

    def fetchall(self) -> list[dict]:
        if not self._conn.description:
            return []
        cols = [d[0] for d in self._conn.description]
        return [dict(zip(cols, row)) for row in self._conn.fetchall()]

    def fetchone(self) -> dict | None:
        if not self._conn.description:
            return None
        cols = [d[0] for d in self._conn.description]
        row = self._conn.fetchone()
        return dict(zip(cols, row)) if row else None

    def commit(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        _lock.release()


def init_db() -> None:
    conn = get_conn()
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()
    print(f"Database initialized at {settings.database_path}")


if __name__ == "__main__":
    init_db()
