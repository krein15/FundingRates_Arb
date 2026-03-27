"""
Executor — слой исполнения арбитражных сделок.

Схема работы:
  1. Получает ArbitrageOpportunity от detector
  2. Спрашивает predictor: market или limit на каждую ногу
  3. Рассчитывает размер: % от среднего баланса двух бирж / price
  4. Параллельно выставляет обе ноги (asyncio.gather)
  5. Если limit-нога зависла → wait → cancel → market-close исполненной

Все торговые методы сейчас работают через STUB-gateway.
Для перехода на реальную торговлю:
  1. Задать API-ключи в .env
  2. Раскомментировать HTTP-вызовы в каждом Gateway.place_order()
  3. Протестировать на testnet (достаточно изменить BASE url в gateway.py)
"""

import asyncio
import logging
from datetime import datetime, timezone
from typing import Optional

from execution.gateway import ExchangeGateway, get_gateway
from execution.models import (
    LegResult, Order, OrderSide, OrderStatus, OrderType,
    Position, PositionStatus,
)
from execution.predictor import (
    OrderTypePredictor, PredictionContext, RuleBasedPredictor,
)
from models import ArbitrageOpportunity

logger = logging.getLogger(__name__)


class Executor:
    """
    Исполняет арбитражные сделки.

    Параметры:
        position_pct      — размер позиции как доля баланса (0.1 = 10%)
        limit_wait_sec    — сколько ждать исполнения limit-ноги
        max_open_positions— максимум одновременных позиций
        predictor         — любой объект с методом predict(ctx) → Prediction
                            по умолчанию RuleBasedPredictor, позже заменяется ML
        dry_run           — если True, логирует но не торгует (для тестов)
    """

    def __init__(
        self,
        position_pct:       float = 0.05,
        limit_wait_sec:     int   = 30,
        max_open_positions: int   = 5,
        predictor:          Optional[OrderTypePredictor] = None,
        dry_run:            bool  = True,     # БЕЗОПАСНЫЙ дефолт
    ):
        self.position_pct       = position_pct
        self.limit_wait_sec     = limit_wait_sec
        self.max_open_positions = max_open_positions
        self.predictor          = predictor or RuleBasedPredictor()
        self.dry_run            = dry_run

        self._positions: dict[str, Position] = {}  # key → Position

        if dry_run:
            logger.warning("[executor] DRY RUN mode — no real orders will be placed")

    # ── Публичный API ─────────────────────────────────────────────────────────

    async def open_position(self, opp: ArbitrageOpportunity) -> Optional[Position]:
        """
        Открыть дельта-нейтральную позицию по возможности.
        Возвращает Position или None если не удалось.
        """
        key = f"{opp.symbol}|{opp.long_exchange}|{opp.short_exchange}"

        if key in self._positions:
            logger.debug(f"[executor] Already open: {key}")
            return None

        if len(self._positions) >= self.max_open_positions:
            logger.warning(f"[executor] Max positions reached ({self.max_open_positions})")
            return None

        async with get_gateway(opp.long_exchange) as long_gw, \
                   get_gateway(opp.short_exchange) as short_gw:

            # 1. Балансы и цена
            long_bal, short_bal, price = await asyncio.gather(
                long_gw.get_balance(),
                short_gw.get_balance(),
                long_gw.get_price(opp.symbol),
            )

            if price <= 0:
                logger.error(f"[executor] Zero price for {opp.symbol}")
                return None

            avg_bal = (long_bal + short_bal) / 2
            notional = avg_bal * self.position_pct
            qty = self._round_qty(notional / price, opp.symbol)

            if qty <= 0:
                logger.warning(f"[executor] Calculated qty=0 for {opp.symbol} (balance too low?)")
                return None

            logger.info(
                f"[executor] Opening {opp.symbol} "
                f"qty={qty} price≈{price:.2f} notional≈{notional:.1f}USDT "
                f"long={opp.long_exchange} short={opp.short_exchange} "
                f"spread={opp.spread:+.4f}%"
            )

            # 2. Predictor → типы ордеров
            ctx = PredictionContext(
                symbol=opp.symbol,
                long_exchange=opp.long_exchange,
                short_exchange=opp.short_exchange,
                spread_pct=opp.spread,
            )
            pred = self.predictor.predict(ctx)
            logger.info(
                f"[executor] Predictor: long={pred.long_type.value} "
                f"short={pred.short_type.value} "
                f"reason='{pred.reason}' conf={pred.confidence:.2f}"
            )

            # 3. Строим ордера
            long_order = Order(
                exchange=opp.long_exchange, symbol=opp.symbol,
                side=OrderSide.LONG, order_type=pred.long_type,
                qty=qty, price=price if pred.long_type == OrderType.LIMIT else None,
            )
            short_order = Order(
                exchange=opp.short_exchange, symbol=opp.symbol,
                side=OrderSide.SHORT, order_type=pred.short_type,
                qty=qty, price=price if pred.short_type == OrderType.LIMIT else None,
            )

            if self.dry_run:
                logger.info(f"[executor] DRY RUN — would place: {long_order} / {short_order}")
                long_order.status  = OrderStatus.FILLED
                short_order.status = OrderStatus.FILLED
                long_order.filled_qty  = short_order.filled_qty  = qty
                long_order.avg_price   = short_order.avg_price   = price
            else:
                # 4. Параллельное выставление обеих ног
                long_result, short_result = await asyncio.gather(
                    self._place_leg(long_gw,  long_order),
                    self._place_leg(short_gw, short_order),
                )

                # 5. Обработка зависшей ноги
                if not long_result.success or not short_result.success:
                    await self._handle_partial_fill(
                        long_gw, short_gw, long_result, short_result
                    )
                    return None

            position = Position(
                symbol=opp.symbol,
                long_exchange=opp.long_exchange,
                short_exchange=opp.short_exchange,
                long_order=long_order,
                short_order=short_order,
                qty=qty,
                entry_spread=opp.spread,
                status=PositionStatus.OPEN,
            )
            self._positions[key] = position
            logger.info(f"[executor] Position opened: {key} notional≈{position.notional_usdt:.1f}USDT")
            return position

    async def close_position(self, position: Position, reason: str = "manual") -> bool:
        """
        Закрыть позицию — выставить обратные market-ордера на обе ноги.
        """
        if not position.is_open:
            logger.warning(f"[executor] Cannot close — status={position.status}")
            return False

        position.status = PositionStatus.CLOSING
        logger.info(f"[executor] Closing {position.key} reason='{reason}'")

        async with get_gateway(position.long_exchange) as long_gw, \
                   get_gateway(position.short_exchange) as short_gw:

            close_long = Order(
                exchange=position.long_exchange, symbol=position.symbol,
                side=OrderSide.SHORT,   # закрываем long → sell/short
                order_type=OrderType.MARKET, qty=position.qty, price=None,
            )
            close_short = Order(
                exchange=position.short_exchange, symbol=position.symbol,
                side=OrderSide.LONG,    # закрываем short → buy/long
                order_type=OrderType.MARKET, qty=position.qty, price=None,
            )

            if self.dry_run:
                logger.info(f"[executor] DRY RUN — would close {position.key}")
                ok = True
            else:
                results = await asyncio.gather(
                    self._place_leg(long_gw,  close_long),
                    self._place_leg(short_gw, close_short),
                    return_exceptions=True,
                )
                ok = all(isinstance(r, LegResult) and r.success for r in results)

        if ok:
            position.status    = PositionStatus.CLOSED
            position.closed_at = datetime.now(timezone.utc)
            self._positions.pop(position.key, None)
            logger.info(f"[executor] Closed {position.key} after {position.duration_minutes:.1f}min")

        return ok

    # ── Приватные методы ──────────────────────────────────────────────────────

    async def _place_leg(self, gw: ExchangeGateway, order: Order) -> LegResult:
        """Выставить одну ногу. Для limit — ждать limit_wait_sec, потом fallback."""
        try:
            order = await gw.place_order(order)

            if order.order_type == OrderType.MARKET:
                # Market должен исполниться сразу
                if order.status != OrderStatus.FILLED:
                    return LegResult(order=order, success=False, error="market not filled")
                return LegResult(order=order, success=True)

            # Limit — ждём исполнения
            deadline = asyncio.get_event_loop().time() + self.limit_wait_sec
            while asyncio.get_event_loop().time() < deadline:
                await asyncio.sleep(2)
                order = await gw.get_order_status(order)
                if order.status == OrderStatus.FILLED:
                    return LegResult(order=order, success=True)
                if order.status in (OrderStatus.CANCELLED, OrderStatus.FAILED):
                    return LegResult(order=order, success=False, error=f"order {order.status.value}")

            # Таймаут — возвращаем как незаполненный
            logger.warning(
                f"[executor] Limit timeout after {self.limit_wait_sec}s "
                f"{order.exchange} {order.symbol} {order.side.value}"
            )
            return LegResult(order=order, success=False, error="limit_timeout")

        except Exception as e:
            logger.error(f"[executor] _place_leg error: {e}")
            return LegResult(order=order, success=False, error=str(e))

    async def _handle_partial_fill(
        self,
        long_gw:      ExchangeGateway,
        short_gw:     ExchangeGateway,
        long_result:  LegResult,
        short_result: LegResult,
    ) -> None:
        """
        Одна нога исполнилась, другая нет.
        Алгоритм:
          1. Отменить незаполненную ногу
          2. Market-close исполненную ногу
          3. Залогировать инцидент + алерт
        """
        long_filled  = long_result.order.status  == OrderStatus.FILLED
        short_filled = short_result.order.status == OrderStatus.FILLED

        logger.error(
            f"[executor] PARTIAL FILL! "
            f"long_filled={long_filled} short_filled={short_filled}"
        )

        tasks = []

        # Отменить незаполненные
        if not long_filled and long_result.order.order_id:
            tasks.append(long_gw.cancel_order(long_result.order))
        if not short_filled and short_result.order.order_id:
            tasks.append(short_gw.cancel_order(short_result.order))

        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        # Market-close исполненные
        close_tasks = []
        if long_filled:
            close_order = Order(
                exchange=long_result.order.exchange,
                symbol=long_result.order.symbol,
                side=OrderSide.SHORT,
                order_type=OrderType.MARKET,
                qty=long_result.order.filled_qty,
                price=None,
            )
            close_tasks.append(long_gw.place_order(close_order))
        if short_filled:
            close_order = Order(
                exchange=short_result.order.exchange,
                symbol=short_result.order.symbol,
                side=OrderSide.LONG,
                order_type=OrderType.MARKET,
                qty=short_result.order.filled_qty,
                price=None,
            )
            close_tasks.append(short_gw.place_order(close_order))

        if close_tasks:
            results = await asyncio.gather(*close_tasks, return_exceptions=True)
            for r in results:
                if isinstance(r, Exception):
                    logger.critical(f"[executor] FAILED TO EMERGENCY CLOSE: {r}")
                else:
                    logger.info(f"[executor] Emergency close OK: {r.order_id}")

    @staticmethod
    def _round_qty(qty: float, symbol: str) -> float:
        """
        Округление размера до минимального шага биржи.
        В production берётся из API (lot size filter).
        Пока используем разумные приближения.
        """
        steps = {
            "BTC": 0.001, "ETH": 0.01, "SOL": 0.1,
            "BNB": 0.01,  "XRP": 1.0,  "DOGE": 10.0,
            "ADA": 10.0,  "AVAX": 0.1, "LTC": 0.01,
            "LINK": 0.1,  "OP": 1.0,   "ARB": 1.0,
            "SUI": 1.0,   "TON": 1.0,  "NEAR": 1.0,
            "WIF": 1.0,   "PEPE": 1000.0, "TRX": 10.0,
        }
        step = steps.get(symbol, 0.01)
        return round(qty // step * step, 10)

    # ── Состояние ─────────────────────────────────────────────────────────────

    def open_positions(self) -> list[Position]:
        return list(self._positions.values())

    def get_position(self, key: str) -> Optional[Position]:
        return self._positions.get(key)

    def position_count(self) -> int:
        return len(self._positions)
