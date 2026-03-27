"""
RiskManager — контроль позиций и лимитов перед исполнением.

Вызывается executor'ом ДО выставления ордеров:
    verdict = risk.check(opp, balances, open_positions)
    if not verdict.allowed:
        logger.warning(verdict.reason)
        return None

Также вызывается в poll-цикле для мониторинга открытых позиций:
    alerts = risk.monitor_positions(open_positions, current_rates)
    for alert in alerts:
        await notifier.send(alert)

Все лимиты настраиваются через RiskConfig — без изменения кода.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from execution.models import Position, PositionStatus
from models import ArbitrageOpportunity

logger = logging.getLogger(__name__)


# ── Конфигурация ──────────────────────────────────────────────────────────────

@dataclass
class RiskConfig:
    # Размер позиции
    position_pct:        float = 0.05     # 5% от среднего баланса на сделку
    max_position_pct:    float = 0.20     # не более 20% баланса в одной позиции
    max_total_exposure:  float = 0.50     # суммарно не более 50% баланса во всех позициях

    # Количество позиций
    max_open_positions:  int   = 5        # максимум одновременных арб-пар
    max_per_symbol:      int   = 1        # не более 1 позиции на символ
    max_per_exchange:    int   = 3        # не более 3 позиций на одной бирже

    # Качество возможности
    min_spread_pct:      float = 0.01     # минимальный спред для входа (%)
    min_annual_pct:      float = 10.0     # минимум в годовых (%)
    max_spread_pct:      float = 2.0      # аномальный спред — не торгуем (%)
    min_minutes_to_funding: float = 5.0   # не входить если funding через < 5 мин

    # Стоп-лосс позиции
    max_loss_pct:        float = 0.5      # закрыть если убыток > 0.5% от notional
    spread_reversal_threshold: float = 0.005  # закрыть если спред схлопнулся (%)

    # Балансовые ограничения
    min_free_balance_usdt: float = 50.0   # оставлять минимум 50 USDT свободными
    min_balance_ratio:     float = 0.3    # баланс биржи не должен упасть ниже 30% начального

    # Проскальзывание
    max_slippage_pct:    float = 0.05     # максимально допустимое проскальзывание (%)

    # Дневные лимиты
    max_daily_trades:    int   = 20       # максимум сделок в сутки
    max_daily_loss_usdt: float = 100.0    # стоп-день при убытке > 100 USDT


RISK_CONFIG = RiskConfig()


# ── Вердикт проверки ──────────────────────────────────────────────────────────

class RiskVerdict(str, Enum):
    ALLOWED  = "allowed"
    BLOCKED  = "blocked"
    WARNING  = "warning"   # разрешено, но с предупреждением


@dataclass
class CheckResult:
    verdict: RiskVerdict
    reason:  str
    details: dict = field(default_factory=dict)

    @property
    def allowed(self) -> bool:
        return self.verdict != RiskVerdict.BLOCKED

    def __repr__(self):
        return f"[{self.verdict.value.upper()}] {self.reason}"


@dataclass
class PositionAlert:
    """Алерт по открытой позиции — для нотификатора."""
    position: Position
    kind:     str    # "stop_loss" | "spread_reversal" | "long_hold" | "imbalance"
    message:  str
    critical: bool = False


# ── Менеджер рисков ───────────────────────────────────────────────────────────

class RiskManager:
    """
    Все проверки без side-эффектов — только возвращает CheckResult/PositionAlert.
    Решение о действии принимает executor или monitor.
    """

    def __init__(self, config: RiskConfig = None):
        self.cfg = config or RISK_CONFIG
        self._daily_trades:    int   = 0
        self._daily_loss_usdt: float = 0.0
        self._day_reset_date:  Optional[str] = None  # "2024-01-15"

    # ── Главная проверка перед входом ─────────────────────────────────────────

    def check_entry(
        self,
        opp:             ArbitrageOpportunity,
        long_balance:    float,           # свободный USDT на long-бирже
        short_balance:   float,           # свободный USDT на short-бирже
        open_positions:  list[Position],
        minutes_to_funding: Optional[float] = None,
    ) -> CheckResult:
        """
        Полная проверка перед открытием позиции.
        Проверки выполняются от самых дешёвых к дорогим.
        При первом блокирующем условии — возврат немедленно.
        """
        self._maybe_reset_daily()

        checks = [
            self._check_daily_limits,
            self._check_spread_quality,
            self._check_funding_timing,
            self._check_position_count,
            self._check_symbol_limit,
            self._check_exchange_limit,
            self._check_balance_sufficiency,
            self._check_exposure,
        ]

        ctx = dict(
            opp=opp,
            long_balance=long_balance,
            short_balance=short_balance,
            open_positions=open_positions,
            minutes_to_funding=minutes_to_funding,
        )

        warnings = []
        for check_fn in checks:
            result = check_fn(**{k: v for k, v in ctx.items()
                                 if k in check_fn.__code__.co_varnames})
            if result.verdict == RiskVerdict.BLOCKED:
                logger.warning(f"[risk] BLOCKED {opp.symbol}: {result.reason}")
                return result
            if result.verdict == RiskVerdict.WARNING:
                warnings.append(result.reason)

        if warnings:
            return CheckResult(
                verdict=RiskVerdict.WARNING,
                reason=" | ".join(warnings),
                details={"warnings": warnings},
            )

        return CheckResult(verdict=RiskVerdict.ALLOWED, reason="all checks passed")

    # ── Мониторинг открытых позиций ───────────────────────────────────────────

    def monitor_positions(
        self,
        open_positions:  list[Position],
        current_spreads: dict[str, float],   # {key: current_spread_pct}
        current_pnl:     dict[str, float],   # {key: unrealized_pnl_usdt}
    ) -> list[PositionAlert]:
        """
        Проверяет открытые позиции на предмет stop-loss и разворота спреда.
        Вызывается каждый poll-цикл.
        Возвращает список алертов — executor решает что с ними делать.
        """
        alerts = []

        for pos in open_positions:
            if not pos.is_open:
                continue

            key = pos.key
            spread  = current_spreads.get(key)
            pnl     = current_pnl.get(key, 0.0)
            notional = pos.notional_usdt

            # Stop-loss
            if notional > 0 and pnl < 0:
                loss_pct = abs(pnl) / notional * 100
                if loss_pct >= self.cfg.max_loss_pct:
                    alerts.append(PositionAlert(
                        position=pos,
                        kind="stop_loss",
                        message=(
                            f"{pos.symbol}: loss {loss_pct:.3f}% ≥ "
                            f"limit {self.cfg.max_loss_pct}% "
                            f"(P&L={pnl:.2f} USDT)"
                        ),
                        critical=True,
                    ))
                    continue

            # Разворот спреда — возможность исчезла
            if spread is not None and spread < self.cfg.spread_reversal_threshold:
                alerts.append(PositionAlert(
                    position=pos,
                    kind="spread_reversal",
                    message=(
                        f"{pos.symbol}: spread collapsed to "
                        f"{spread:.4f}% < {self.cfg.spread_reversal_threshold}% "
                        f"(entry was {pos.entry_spread:.4f}%)"
                    ),
                    critical=False,
                ))

            # Долгая позиция — напоминание
            if pos.duration_minutes > 24 * 60:
                alerts.append(PositionAlert(
                    position=pos,
                    kind="long_hold",
                    message=(
                        f"{pos.symbol}: held {pos.duration_minutes/60:.1f}h — "
                        f"review manually"
                    ),
                    critical=False,
                ))

        return alerts

    # ── Трекинг дневных лимитов ───────────────────────────────────────────────

    def record_trade(self, pnl_usdt: float = 0.0):
        """Вызывается после каждого закрытия позиции."""
        self._maybe_reset_daily()
        self._daily_trades += 1
        if pnl_usdt < 0:
            self._daily_loss_usdt += abs(pnl_usdt)
        logger.debug(
            f"[risk] Daily: trades={self._daily_trades} "
            f"loss={self._daily_loss_usdt:.2f} USDT"
        )

    def daily_summary(self) -> dict:
        return {
            "trades":    self._daily_trades,
            "loss_usdt": self._daily_loss_usdt,
            "trades_left": max(0, self.cfg.max_daily_trades - self._daily_trades),
            "loss_budget": max(0.0, self.cfg.max_daily_loss_usdt - self._daily_loss_usdt),
        }

    # ── Частные проверки ──────────────────────────────────────────────────────

    def _check_daily_limits(self, **_) -> CheckResult:
        self._maybe_reset_daily()
        if self._daily_trades >= self.cfg.max_daily_trades:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"daily trade limit reached ({self._daily_trades}/{self.cfg.max_daily_trades})",
            )
        if self._daily_loss_usdt >= self.cfg.max_daily_loss_usdt:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"daily loss limit reached "
                f"({self._daily_loss_usdt:.2f}/{self.cfg.max_daily_loss_usdt} USDT)",
            )
        return CheckResult(RiskVerdict.ALLOWED, "daily limits ok")

    def _check_spread_quality(self, opp: ArbitrageOpportunity, **_) -> CheckResult:
        # Слишком маленький
        if opp.spread < self.cfg.min_spread_pct:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"spread {opp.spread:.4f}% < min {self.cfg.min_spread_pct}%",
            )
        # Аномально большой — возможно ошибка данных
        if opp.spread > self.cfg.max_spread_pct:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"spread {opp.spread:.4f}% > max {self.cfg.max_spread_pct}% (anomaly?)",
            )
        # Недостаточная годовая доходность
        annual = opp.annualized_spread
        if annual < self.cfg.min_annual_pct:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"annual {annual:.1f}% < min {self.cfg.min_annual_pct}%",
            )
        return CheckResult(RiskVerdict.ALLOWED, "spread ok",
                           details={"spread": opp.spread, "annual": annual})

    def _check_funding_timing(
        self, minutes_to_funding: Optional[float], **_
    ) -> CheckResult:
        if minutes_to_funding is None:
            return CheckResult(RiskVerdict.WARNING, "funding time unknown")
        if minutes_to_funding < self.cfg.min_minutes_to_funding:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"only {minutes_to_funding:.1f} min to funding "
                f"(min {self.cfg.min_minutes_to_funding})",
            )
        return CheckResult(RiskVerdict.ALLOWED, "timing ok")

    def _check_position_count(
        self, open_positions: list[Position], **_
    ) -> CheckResult:
        active = [p for p in open_positions if p.is_open]
        if len(active) >= self.cfg.max_open_positions:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"max positions reached ({len(active)}/{self.cfg.max_open_positions})",
            )
        return CheckResult(RiskVerdict.ALLOWED, "count ok")

    def _check_symbol_limit(
        self, opp: ArbitrageOpportunity, open_positions: list[Position], **_
    ) -> CheckResult:
        same_sym = [p for p in open_positions
                    if p.symbol == opp.symbol and p.is_open]
        if len(same_sym) >= self.cfg.max_per_symbol:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"already {len(same_sym)} position(s) in {opp.symbol}",
            )
        return CheckResult(RiskVerdict.ALLOWED, "symbol ok")

    def _check_exchange_limit(
        self, opp: ArbitrageOpportunity, open_positions: list[Position], **_
    ) -> CheckResult:
        for ex in (opp.long_exchange, opp.short_exchange):
            count = sum(
                1 for p in open_positions
                if p.is_open and ex in (p.long_exchange, p.short_exchange)
            )
            if count >= self.cfg.max_per_exchange:
                return CheckResult(
                    RiskVerdict.BLOCKED,
                    f"exchange {ex} already has {count}/{self.cfg.max_per_exchange} positions",
                )
        return CheckResult(RiskVerdict.ALLOWED, "exchange limits ok")

    def _check_balance_sufficiency(
        self,
        opp:           ArbitrageOpportunity,
        long_balance:  float,
        short_balance: float,
        **_,
    ) -> CheckResult:
        avg_bal  = (long_balance + short_balance) / 2
        required = avg_bal * self.cfg.position_pct

        if long_balance < self.cfg.min_free_balance_usdt:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"{opp.long_exchange} balance {long_balance:.1f} USDT "
                f"< min {self.cfg.min_free_balance_usdt} USDT",
            )
        if short_balance < self.cfg.min_free_balance_usdt:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"{opp.short_exchange} balance {short_balance:.1f} USDT "
                f"< min {self.cfg.min_free_balance_usdt} USDT",
            )

        # Предупреждение если позиция занимает > max_position_pct
        if required > avg_bal * self.cfg.max_position_pct:
            return CheckResult(
                RiskVerdict.WARNING,
                f"position {required:.1f} USDT > "
                f"{self.cfg.max_position_pct*100:.0f}% of avg balance",
                details={"required_usdt": required, "avg_balance": avg_bal},
            )
        return CheckResult(
            RiskVerdict.ALLOWED, "balance ok",
            details={"required_usdt": required, "avg_balance": avg_bal},
        )

    def _check_exposure(
        self,
        open_positions: list[Position],
        long_balance:   float,
        short_balance:  float,
        **_,
    ) -> CheckResult:
        total_notional = sum(
            p.notional_usdt for p in open_positions if p.is_open
        )
        total_balance = long_balance + short_balance
        if total_balance <= 0:
            return CheckResult(RiskVerdict.BLOCKED, "zero total balance")

        exposure = total_notional / total_balance
        if exposure >= self.cfg.max_total_exposure:
            return CheckResult(
                RiskVerdict.BLOCKED,
                f"total exposure {exposure*100:.1f}% ≥ "
                f"limit {self.cfg.max_total_exposure*100:.0f}%",
                details={"exposure_pct": exposure * 100, "notional": total_notional},
            )
        return CheckResult(
            RiskVerdict.ALLOWED, "exposure ok",
            details={"exposure_pct": exposure * 100},
        )

    def _maybe_reset_daily(self):
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self._day_reset_date != today:
            if self._day_reset_date is not None:
                logger.info(
                    f"[risk] Day reset. Yesterday: "
                    f"trades={self._daily_trades} "
                    f"loss={self._daily_loss_usdt:.2f} USDT"
                )
            self._daily_trades    = 0
            self._daily_loss_usdt = 0.0
            self._day_reset_date  = today
