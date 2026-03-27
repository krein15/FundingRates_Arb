"""
Общие фикстуры для тестов.
Импортируются в test_risk.py и test_detector.py через conftest.
"""

import pytest
from datetime import datetime, timezone

from models import ArbitrageOpportunity, FundingRate
from execution.models import (
    Order, OrderSide, OrderStatus, OrderType,
    Position, PositionStatus,
)
from execution.risk import RiskConfig, RiskManager


# ── Фабрики ───────────────────────────────────────────────────────────────────

def make_opportunity(
    symbol:         str   = "BTC",
    long_exchange:  str   = "bybit",
    short_exchange: str   = "okx",
    long_rate:      float = -0.01,   # отрицательная → нам платят
    short_rate:     float = 0.04,    # положительная → нам платят
) -> ArbitrageOpportunity:
    spread = abs(long_rate - short_rate)
    return ArbitrageOpportunity(
        symbol=symbol,
        long_exchange=long_exchange,
        short_exchange=short_exchange,
        long_rate=long_rate,
        short_rate=short_rate,
        spread=spread,
    )


def make_position(
    symbol:         str   = "BTC",
    long_exchange:  str   = "bybit",
    short_exchange: str   = "okx",
    qty:            float = 0.01,
    entry_price:    float = 50000.0,
    entry_spread:   float = 0.05,
    status:         PositionStatus = PositionStatus.OPEN,
) -> Position:
    long_order = Order(
        exchange=long_exchange, symbol=symbol,
        side=OrderSide.LONG, order_type=OrderType.MARKET,
        qty=qty, price=entry_price,
        status=OrderStatus.FILLED,
        filled_qty=qty, avg_price=entry_price,
    )
    short_order = Order(
        exchange=short_exchange, symbol=symbol,
        side=OrderSide.SHORT, order_type=OrderType.MARKET,
        qty=qty, price=entry_price,
        status=OrderStatus.FILLED,
        filled_qty=qty, avg_price=entry_price,
    )
    return Position(
        symbol=symbol,
        long_exchange=long_exchange,
        short_exchange=short_exchange,
        long_order=long_order,
        short_order=short_order,
        qty=qty,
        entry_spread=entry_spread,
        status=status,
    )


def make_funding_rate(
    exchange: str   = "bybit",
    symbol:   str   = "BTC",
    rate:     float = 0.01,
) -> FundingRate:
    return FundingRate(
        exchange=exchange,
        symbol=symbol,
        raw_symbol=f"{symbol}USDT",
        rate=rate,
    )


@pytest.fixture
def default_config() -> RiskConfig:
    return RiskConfig(
        position_pct=0.05,
        max_position_pct=0.20,
        max_total_exposure=0.50,
        max_open_positions=5,
        max_per_symbol=1,
        max_per_exchange=3,
        min_spread_pct=0.01,
        min_annual_pct=10.0,
        max_spread_pct=2.0,
        min_minutes_to_funding=5.0,
        max_loss_pct=0.5,
        spread_reversal_threshold=0.005,
        min_free_balance_usdt=50.0,
        max_daily_trades=20,
        max_daily_loss_usdt=100.0,
    )


@pytest.fixture
def risk(default_config) -> RiskManager:
    return RiskManager(config=default_config)


@pytest.fixture
def good_opp() -> ArbitrageOpportunity:
    """Хорошая возможность — все параметры в норме."""
    return make_opportunity(
        symbol="BTC",
        long_rate=-0.01,
        short_rate=0.05,   # spread = 0.06%
    )


@pytest.fixture
def open_positions() -> list:
    return []
