import sqlite3
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

from models import FundingRate

logger = logging.getLogger(__name__)


class Storage:
    """
    Лёгкое SQLite-хранилище для истории ставок.
    Используется для анализа трендов и отладки.
    """

    def __init__(self, db_path: str = "data/funding_rates.db"):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, check_same_thread=False)
        self._init_schema()

    def _init_schema(self):
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS funding_rates (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                exchange    TEXT    NOT NULL,
                symbol      TEXT    NOT NULL,
                rate        REAL    NOT NULL,
                interval_h  INTEGER NOT NULL DEFAULT 8,
                next_funding TEXT,
                fetched_at  TEXT    NOT NULL
            )
        """)
        self.conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_sym_ex
            ON funding_rates (symbol, exchange, fetched_at)
        """)
        self.conn.commit()

    def save_rates(self, rates: List[FundingRate]):
        rows = [
            (
                r.exchange,
                r.symbol,
                r.rate,
                r.interval_hours,
                r.next_funding_ts.isoformat() if r.next_funding_ts else None,
                r.fetched_at.isoformat(),
            )
            for r in rates
        ]
        self.conn.executemany(
            "INSERT INTO funding_rates "
            "(exchange, symbol, rate, interval_h, next_funding, fetched_at) "
            "VALUES (?,?,?,?,?,?)",
            rows,
        )
        self.conn.commit()

    def get_latest(self) -> Dict[str, Dict[str, FundingRate]]:
        """
        Возвращает последние ставки в виде {symbol: {exchange: FundingRate}}.
        """
        cur = self.conn.execute("""
            SELECT exchange, symbol, rate, interval_h, next_funding, fetched_at
            FROM funding_rates
            WHERE fetched_at = (
                SELECT MAX(fetched_at) FROM funding_rates r2
                WHERE r2.exchange = funding_rates.exchange
                  AND r2.symbol   = funding_rates.symbol
            )
        """)
        result: Dict[str, Dict[str, FundingRate]] = {}
        for row in cur.fetchall():
            exchange, symbol, rate, interval_h, next_f, fetched = row
            fr = FundingRate(
                exchange=exchange,
                symbol=symbol,
                raw_symbol="",
                rate=rate,
                interval_hours=interval_h,
                next_funding_ts=datetime.fromisoformat(next_f) if next_f else None,
                fetched_at=datetime.fromisoformat(fetched),
            )
            result.setdefault(symbol, {})[exchange] = fr
        return result

    def cleanup_old(self, keep_days: int = 7):
        cutoff = (datetime.utcnow() - timedelta(days=keep_days)).isoformat()
        self.conn.execute(
            "DELETE FROM funding_rates WHERE fetched_at < ?", (cutoff,)
        )
        self.conn.commit()
        logger.debug(f"[storage] Cleaned up records older than {keep_days} days")

    def close(self):
        self.conn.close()
