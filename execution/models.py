"""
Модели слоя исполнения.
Отдельно от корневых models.py — не смешиваем мониторинг с торговлей.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class OrderSide(str, Enum):
    LONG  = "long"
    SHORT = "short"


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT  = "limit"


class OrderStatus(str, Enum):
    PENDING   = "pending"
    FILLED    = "filled"
    CANCELLED = "cancelled"
    FAILED    = "failed"


class PositionStatus(str, Enum):
    OPENING  = "opening"   # обе ноги ещё не исполнены
    OPEN     = "open"      # обе ноги исполнены, держим
    CLOSING  = "closing"   # начали закрывать
    CLOSED   = "closed"    # закрыто
    FAILED   = "failed"    # одна нога зависла, аварийно закрыто


@dataclass
class Order:
    exchange:   str
    symbol:     str
    side:       OrderSide
    order_type: OrderType
    qty:        float               # в базовом активе (BTC, ETH...)
    price:      Optional[float]     # None для market
    order_id:   Optional[str] = None
    status:     OrderStatus   = OrderStatus.PENDING
    filled_qty: float         = 0.0
    avg_price:  Optional[float] = None
    fee:        float         = 0.0
    created_at: datetime      = field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime      = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def is_done(self) -> bool:
        return self.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.FAILED)

    @property
    def notional(self) -> float:
        price = self.avg_price or self.price or 0.0
        return self.filled_qty * price


@dataclass
class LegResult:
    """Результат исполнения одной ноги хеджа."""
    order:   Order
    success: bool
    error:   Optional[str] = None


@dataclass
class Position:
    """Открытая арбитражная позиция (пара ног)."""
    symbol:       str
    long_exchange:  str
    short_exchange: str

    long_order:   Order
    short_order:  Order

    qty:          float          # размер в базовом активе
    entry_spread: float          # спред на момент входа (%)
    status:       PositionStatus = PositionStatus.OPENING

    opened_at:    datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    closed_at:    Optional[datetime] = None

    # заполняется при закрытии
    exit_spread:  Optional[float]    = None
    realized_pnl: Optional[float]    = None   # USDT, без учёта funding
    funding_pnl:  Optional[float]    = None   # накопленный funding

    @property
    def key(self) -> str:
        return f"{self.symbol}|{self.long_exchange}|{self.short_exchange}"

    @property
    def is_open(self) -> bool:
        return self.status == PositionStatus.OPEN

    @property
    def notional_usdt(self) -> float:
        """Примерный размер позиции в USDT."""
        price = self.long_order.avg_price or 0.0
        return self.qty * price

    @property
    def duration_minutes(self) -> float:
        end = self.closed_at or datetime.now(timezone.utc)
        return (end - self.opened_at).total_seconds() / 60
