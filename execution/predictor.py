"""
Интерфейс предиктора типа ордера (market vs limit).

Executor принимает любой объект, реализующий Protocol OrderTypePredictor.
Сейчас используется RuleBasedPredictor (детерминированные правила).
Когда ML-модель будет готова — подключается сюда без изменения executor.

Контракт:
    predict(ctx) -> Prediction
    ctx содержит всё что может понадобиться модели:
        спред, время до funding, стакан (если доступен), час дня,
        историческую волатильность и т.д.

ML-модель в будущем:
    class XGBPredictor:
        def predict(self, ctx: PredictionContext) -> Prediction:
            features = ctx.to_feature_vector()
            prob = self.model.predict_proba([features])[0][1]
            return Prediction(
                long_type  = MARKET if prob > 0.65 else LIMIT,
                short_type = LIMIT  if prob > 0.65 else MARKET,
                confidence = prob,
            )
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional, Protocol, runtime_checkable
import math

from execution.models import OrderType


@dataclass
class PredictionContext:
    """
    Входной вектор для предиктора.
    Все поля опциональны — предиктор деградирует gracefully при отсутствии данных.
    """
    symbol:          str
    long_exchange:   str
    short_exchange:  str
    spread_pct:      float             # текущий спред в %

    # Рыночный контекст
    long_bid:        Optional[float] = None   # лучший bid на long-бирже
    long_ask:        Optional[float] = None
    short_bid:       Optional[float] = None
    short_ask:       Optional[float] = None
    long_depth_usdt: Optional[float] = None   # глубина стакана ±0.1%
    short_depth_usdt:Optional[float] = None

    # Временной контекст
    minutes_to_funding: Optional[float] = None
    hour_utc:        int = field(default_factory=lambda: datetime.now(timezone.utc).hour)

    # Исторический контекст (заполняется из storage)
    spread_volatility_24h: Optional[float] = None  # std спреда за 24h
    spread_trend:          Optional[float] = None  # slope последних N точек

    def to_feature_vector(self) -> list[float]:
        """Сериализация в вектор для sklearn/xgboost."""
        def safe(v, default=0.0): return v if v is not None else default
        return [
            self.spread_pct,
            safe(self.long_depth_usdt),
            safe(self.short_depth_usdt),
            safe(self.minutes_to_funding, 240),
            math.sin(2 * math.pi * self.hour_utc / 24),  # цикличность времени
            math.cos(2 * math.pi * self.hour_utc / 24),
            safe(self.spread_volatility_24h),
            safe(self.spread_trend),
        ]


@dataclass
class Prediction:
    long_type:  OrderType   # тип ордера для длинной ноги
    short_type: OrderType   # тип ордера для короткой ноги
    confidence: float = 1.0 # уверенность [0..1], для логирования
    reason:     str   = ""  # human-readable объяснение


@runtime_checkable
class OrderTypePredictor(Protocol):
    """Protocol — любой предиктор должен реализовать этот метод."""
    def predict(self, ctx: PredictionContext) -> Prediction: ...


# ── Реализации ────────────────────────────────────────────────────────────────

class MarketBothPredictor:
    """Всегда market на обе ноги. Максимальная скорость, максимальное проскальзывание."""
    def predict(self, ctx: PredictionContext) -> Prediction:
        return Prediction(
            long_type=OrderType.MARKET,
            short_type=OrderType.MARKET,
            confidence=1.0,
            reason="always-market",
        )


class RuleBasedPredictor:
    """
    Детерминированные правила — заглушка до ML.

    Логика:
    - Если до funding < 10 мин → обе market (срочность важнее цены)
    - Если спред > 0.05% → market на менее ликвидной (short), limit на более (long)
    - Если стаканы доступны → market туда где глубже, limit туда где мельче
    - По умолчанию → market long, limit short
    """

    def __init__(self, urgency_minutes: float = 10.0, hot_spread: float = 0.05):
        self.urgency_minutes = urgency_minutes
        self.hot_spread = hot_spread

    def predict(self, ctx: PredictionContext) -> Prediction:
        # 1. Срочность — оба market
        if ctx.minutes_to_funding is not None and ctx.minutes_to_funding < self.urgency_minutes:
            return Prediction(
                long_type=OrderType.MARKET, short_type=OrderType.MARKET,
                confidence=0.95, reason=f"urgent: {ctx.minutes_to_funding:.0f}m to funding",
            )

        # 2. Стаканы доступны — market туда где глубже
        if ctx.long_depth_usdt and ctx.short_depth_usdt:
            if ctx.long_depth_usdt >= ctx.short_depth_usdt:
                return Prediction(
                    long_type=OrderType.MARKET, short_type=OrderType.LIMIT,
                    confidence=0.80,
                    reason=f"depth: long={ctx.long_depth_usdt:.0f} > short={ctx.short_depth_usdt:.0f}",
                )
            else:
                return Prediction(
                    long_type=OrderType.LIMIT, short_type=OrderType.MARKET,
                    confidence=0.80,
                    reason=f"depth: short={ctx.short_depth_usdt:.0f} > long={ctx.long_depth_usdt:.0f}",
                )

        # 3. Горячий спред — быстрее зайти
        if ctx.spread_pct >= self.hot_spread:
            return Prediction(
                long_type=OrderType.MARKET, short_type=OrderType.MARKET,
                confidence=0.75, reason=f"hot spread: {ctx.spread_pct:.4f}%",
            )

        # 4. Default — market long (легче исполнить покупку), limit short
        return Prediction(
            long_type=OrderType.MARKET, short_type=OrderType.LIMIT,
            confidence=0.60, reason="default rule",
        )
