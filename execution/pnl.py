"""
PnLTracker — учёт прибыли и убытков арбитражного бота.

Три источника P&L в funding rate арбитраже:
  1. Trading PnL   — разница цен входа/выхода (должна быть ≈0 при дельта-нейтральности)
  2. Funding PnL   — накопленные выплаты funding (основной заработок)
  3. Fee PnL       — комиссии биржи (всегда отрицательный, уменьшает прибыль)

Итого:
  total_pnl = trading_pnl + funding_pnl - fees

Использование:
    tracker = PnLTracker()

    # При открытии позиции
    tracker.on_open(position)

    # Каждые 8 часов (после каждого funding)
    tracker.record_funding(position, long_payment, short_payment)

    # При закрытии
    snapshot = tracker.on_close(position, close_long_order, close_short_order)

    # Отчёт
    print(tracker.daily_report())
    print(tracker.session_report())
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from execution.models import Order, OrderSide, Position

logger = logging.getLogger(__name__)


# ── Модели ────────────────────────────────────────────────────────────────────

@dataclass
class FundingPayment:
    """Одна выплата funding по позиции."""
    position_key:  str
    symbol:        str
    long_exchange: str
    short_exchange: str
    long_payment:  float   # USDT, положительный = получили, отрицательный = заплатили
    short_payment: float
    recorded_at:   datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def net(self) -> float:
        return self.long_payment + self.short_payment


@dataclass
class PnLSnapshot:
    """Полный P&L по одной позиции на момент закрытия."""
    position_key:   str
    symbol:         str
    long_exchange:  str
    short_exchange: str

    # Размер
    qty:            float
    entry_price:    float
    exit_price:     float
    notional_usdt:  float

    # Компоненты P&L
    trading_pnl:    float   # цена выхода vs входа (должна быть ≈0)
    funding_pnl:    float   # сумма всех funding payments
    fee_pnl:        float   # суммарные комиссии (отрицательное число)

    # Мета
    entry_spread:   float
    exit_spread:    Optional[float]
    duration_hours: float
    funding_periods: int    # сколько раз получили/заплатили funding

    opened_at:      datetime
    closed_at:      datetime

    @property
    def total_pnl(self) -> float:
        return self.trading_pnl + self.funding_pnl + self.fee_pnl

    @property
    def roi_pct(self) -> float:
        """ROI от notional."""
        if self.notional_usdt <= 0:
            return 0.0
        return self.total_pnl / self.notional_usdt * 100

    @property
    def annual_roi_pct(self) -> float:
        """Годовой ROI (простая экстраполяция)."""
        if self.duration_hours <= 0:
            return 0.0
        return self.roi_pct * (365 * 24 / self.duration_hours)

    def __repr__(self) -> str:
        sign = "+" if self.total_pnl >= 0 else ""
        return (
            f"[PnL] {self.symbol} {self.long_exchange}/{self.short_exchange} "
            f"total={sign}{self.total_pnl:.4f} USDT "
            f"(trade={self.trading_pnl:+.4f} "
            f"fund={self.funding_pnl:+.4f} "
            f"fee={self.fee_pnl:+.4f}) "
            f"ROI={self.roi_pct:+.3f}% "
            f"dur={self.duration_hours:.1f}h"
        )


@dataclass
class DailyStats:
    date:              str     # "2024-01-15"
    closed_positions:  int = 0
    total_pnl:         float = 0.0
    trading_pnl:       float = 0.0
    funding_pnl:       float = 0.0
    fee_pnl:           float = 0.0
    winning_trades:    int = 0
    losing_trades:     int = 0
    total_notional:    float = 0.0
    total_fees:        float = 0.0

    @property
    def win_rate(self) -> float:
        total = self.winning_trades + self.losing_trades
        return self.winning_trades / total * 100 if total else 0.0

    @property
    def avg_pnl(self) -> float:
        total = self.winning_trades + self.losing_trades
        return self.total_pnl / total if total else 0.0


# ── Трекер ────────────────────────────────────────────────────────────────────

class PnLTracker:
    """
    Отслеживает P&L всех позиций сессии.
    Хранит историю в памяти; для персистентности — передавать в Storage.
    """

    def __init__(self):
        # Активные позиции: key → список funding payments
        self._funding_payments: dict[str, list[FundingPayment]] = {}

        # Закрытые позиции
        self._snapshots: list[PnLSnapshot] = []

        # Сессионная статистика
        self._session_start = datetime.now(timezone.utc)

    # ── Жизненный цикл позиции ────────────────────────────────────────────────

    def on_open(self, position: Position) -> None:
        """Регистрирует открытие позиции."""
        self._funding_payments[position.key] = []
        logger.info(
            f"[pnl] Tracking opened: {position.key} "
            f"qty={position.qty} "
            f"entry_price≈{position.long_order.avg_price:.2f} "
            f"notional≈{position.notional_usdt:.1f} USDT"
        )

    def record_funding(
        self,
        position:      Position,
        long_payment:  float,   # + получили, - заплатили (USDT)
        short_payment: float,
    ) -> FundingPayment:
        """
        Записывает одну выплату funding (вызывается каждые 8 часов).

        Логика знаков в funding rate арбитраже:
          - long_payment > 0  → нам платят (ставка была отрицательная на long-бирже)
          - short_payment > 0 → нам платят (ставка была положительная на short-бирже)
          - Идеально: оба положительные = двойной заработок
          - Нормально: один положительный, один отрицательный = один платит другому
        """
        payment = FundingPayment(
            position_key=position.key,
            symbol=position.symbol,
            long_exchange=position.long_exchange,
            short_exchange=position.short_exchange,
            long_payment=long_payment,
            short_payment=short_payment,
        )
        self._funding_payments.setdefault(position.key, []).append(payment)

        net = payment.net
        sign = "+" if net >= 0 else ""
        logger.info(
            f"[pnl] Funding recorded: {position.symbol} "
            f"long={long_payment:+.4f} short={short_payment:+.4f} "
            f"net={sign}{net:.4f} USDT"
        )
        return payment

    def on_close(
        self,
        position:         Position,
        close_long_order: Order,    # ордер закрытия длинной ноги
        close_short_order: Order,   # ордер закрытия короткой ноги
    ) -> PnLSnapshot:
        """
        Фиксирует P&L при закрытии позиции.
        Возвращает полный PnLSnapshot.
        """
        now = datetime.now(timezone.utc)

        entry_price = position.long_order.avg_price or 0.0
        exit_price  = close_long_order.avg_price or entry_price

        notional = position.qty * entry_price
        duration_hours = position.duration_minutes / 60

        # 1. Trading PnL = (exit - entry) × qty для long + обратное для short
        #    При идеальном хедже ≈ 0, но проскальзывание и spread дают отклонение
        long_entry  = position.long_order.avg_price  or 0.0
        short_entry = position.short_order.avg_price or 0.0
        long_exit   = close_long_order.avg_price     or long_entry
        short_exit  = close_short_order.avg_price    or short_entry

        trading_pnl = (
            (long_exit  - long_entry)  * position.qty    # long leg
            + (short_entry - short_exit) * position.qty  # short leg (инвертировано)
        )

        # 2. Funding PnL — сумма всех payments
        payments = self._funding_payments.get(position.key, [])
        funding_pnl = sum(p.net for p in payments)
        funding_periods = len(payments)

        # 3. Fee PnL — суммарные комиссии (отрицательное)
        fee_pnl = -(
            position.long_order.fee
            + position.short_order.fee
            + close_long_order.fee
            + close_short_order.fee
        )

        # Exit spread — текущий спред на момент закрытия
        exit_spread = None
        if long_exit and short_exit:
            # Приближение: разница цен как прокси спреда
            exit_spread = abs(long_exit - short_exit) / ((long_exit + short_exit) / 2) * 100

        snapshot = PnLSnapshot(
            position_key=position.key,
            symbol=position.symbol,
            long_exchange=position.long_exchange,
            short_exchange=position.short_exchange,
            qty=position.qty,
            entry_price=entry_price,
            exit_price=exit_price,
            notional_usdt=notional,
            trading_pnl=round(trading_pnl, 6),
            funding_pnl=round(funding_pnl, 6),
            fee_pnl=round(fee_pnl, 6),
            entry_spread=position.entry_spread,
            exit_spread=exit_spread,
            duration_hours=round(duration_hours, 2),
            funding_periods=funding_periods,
            opened_at=position.opened_at,
            closed_at=now,
        )

        self._snapshots.append(snapshot)
        self._funding_payments.pop(position.key, None)

        logger.info(repr(snapshot))
        return snapshot

    # ── Unrealized P&L ────────────────────────────────────────────────────────

    def unrealized_pnl(
        self,
        position:      Position,
        current_price: float,
    ) -> dict:
        """
        Текущий нереализованный P&L по открытой позиции.
        Вызывается в poll-цикле для мониторинга.
        """
        entry = position.long_order.avg_price or current_price
        trading = (current_price - entry) * position.qty  # упрощённо
        funding = sum(
            p.net for p in self._funding_payments.get(position.key, [])
        )
        total = trading + funding
        notional = position.qty * entry

        return {
            "trading_pnl":  round(trading, 4),
            "funding_pnl":  round(funding, 4),
            "total_pnl":    round(total, 4),
            "roi_pct":      round(total / notional * 100, 4) if notional else 0.0,
            "funding_count": len(self._funding_payments.get(position.key, [])),
            "duration_hours": round(position.duration_minutes / 60, 2),
        }

    # ── Отчёты ────────────────────────────────────────────────────────────────

    def daily_report(self, date: Optional[datetime] = None) -> DailyStats:
        """Статистика за конкретный день (по умолчанию — сегодня UTC)."""
        target = (date or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
        stats = DailyStats(date=target)

        for s in self._snapshots:
            if s.closed_at.strftime("%Y-%m-%d") != target:
                continue
            stats.closed_positions += 1
            stats.total_pnl        += s.total_pnl
            stats.trading_pnl      += s.trading_pnl
            stats.funding_pnl      += s.funding_pnl
            stats.fee_pnl          += s.fee_pnl
            stats.total_notional   += s.notional_usdt
            stats.total_fees       += abs(s.fee_pnl)
            if s.total_pnl >= 0:
                stats.winning_trades += 1
            else:
                stats.losing_trades += 1

        return stats

    def session_report(self) -> dict:
        """Сводка всей текущей сессии."""
        if not self._snapshots:
            return {"message": "No closed positions yet"}

        total_pnl     = sum(s.total_pnl     for s in self._snapshots)
        funding_pnl   = sum(s.funding_pnl   for s in self._snapshots)
        trading_pnl   = sum(s.trading_pnl   for s in self._snapshots)
        fee_pnl       = sum(s.fee_pnl       for s in self._snapshots)
        total_notional = sum(s.notional_usdt for s in self._snapshots)
        winners = [s for s in self._snapshots if s.total_pnl >= 0]
        losers  = [s for s in self._snapshots if s.total_pnl < 0]

        duration = (datetime.now(timezone.utc) - self._session_start).total_seconds() / 3600

        return {
            "session_hours":     round(duration, 1),
            "closed_positions":  len(self._snapshots),
            "total_pnl_usdt":    round(total_pnl, 4),
            "trading_pnl_usdt":  round(trading_pnl, 4),
            "funding_pnl_usdt":  round(funding_pnl, 4),
            "fee_pnl_usdt":      round(fee_pnl, 4),
            "total_notional":    round(total_notional, 2),
            "win_rate_pct":      round(len(winners) / len(self._snapshots) * 100, 1),
            "avg_pnl_usdt":      round(total_pnl / len(self._snapshots), 4),
            "best_trade_usdt":   round(max(s.total_pnl for s in self._snapshots), 4),
            "worst_trade_usdt":  round(min(s.total_pnl for s in self._snapshots), 4),
            "avg_duration_hours": round(
                sum(s.duration_hours for s in self._snapshots) / len(self._snapshots), 2
            ),
            "total_funding_periods": sum(s.funding_periods for s in self._snapshots),
        }

    def format_daily_report(self, stats: DailyStats) -> str:
        """Форматирует дневной отчёт для Telegram."""
        sign = "+" if stats.total_pnl >= 0 else ""
        emoji = "🟢" if stats.total_pnl >= 0 else "🔴"
        lines = [
            f"{emoji} <b>Дневной отчёт {stats.date}</b>",
            f"",
            f"<b>Сделок:</b> {stats.closed_positions} "
            f"(✅ {stats.winning_trades} / ❌ {stats.losing_trades})",
            f"<b>Win rate:</b> {stats.win_rate:.1f}%",
            f"",
            f"<b>Total P&amp;L:</b> {sign}{stats.total_pnl:.4f} USDT",
            f"  Funding:  {stats.funding_pnl:+.4f} USDT",
            f"  Trading:  {stats.trading_pnl:+.4f} USDT",
            f"  Fees:     {stats.fee_pnl:+.4f} USDT",
            f"",
            f"<b>Оборот:</b> {stats.total_notional:.1f} USDT",
            f"<b>Комиссии:</b> {stats.total_fees:.4f} USDT",
        ]
        return "\n".join(lines)

    def snapshots(self) -> list[PnLSnapshot]:
        """Все закрытые позиции сессии."""
        return list(self._snapshots)

    def active_funding_summary(self) -> dict[str, float]:
        """Накопленный funding по каждой открытой позиции."""
        return {
            key: sum(p.net for p in payments)
            for key, payments in self._funding_payments.items()
        }
