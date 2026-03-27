from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional


@dataclass
class FundingRate:
    """Нормализованная ставка финансирования с одной биржи."""
    exchange: str
    symbol: str
    raw_symbol: str
    rate: float
    next_funding_ts: Optional[datetime] = None
    interval_hours: int = 8
    fetched_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def annualized_rate(self) -> float:
        """Годовая ставка: (365 * 24 / interval) * rate."""
        return (365 * 24 / self.interval_hours) * self.rate

    def __repr__(self):
        sign = "+" if self.rate >= 0 else ""
        return f"[{self.exchange.upper():8}] {self.symbol:8} {sign}{self.rate:.4f}%"


@dataclass
class ArbitrageOpportunity:
    """Пара бирж с расхождением ставок по одному символу."""
    symbol: str
    long_exchange: str      # здесь платят тебе (отрицательная ставка)
    short_exchange: str     # здесь ты платишь меньше (ниже ставка)
    long_rate: float        # ставка на long-бирже
    short_rate: float       # ставка на short-бирже
    spread: float           # |long_rate - short_rate|
    detected_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def annualized_spread(self) -> float:
        """Спред в годовых (8-часовой интервал)."""
        return self.spread * (365 * 24 / 8)

    @property
    def direction(self) -> str:
        """Описание направления сделки."""
        return (
            f"LONG {self.symbol} on {self.long_exchange.upper()} "
            f"/ SHORT on {self.short_exchange.upper()}"
        )

    def __repr__(self):
        return (
            f"[ARB] {self.symbol:8} spread={self.spread:+.4f}% "
            f"({self.long_exchange} vs {self.short_exchange})"
        )
