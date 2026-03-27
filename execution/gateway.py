"""
Шлюзы к биржам для торговых операций.

Каждая биржа реализует ExchangeGateway:
    - get_balance()        → баланс USDT
    - get_price()          → текущая mark price
    - place_order()        → выставить ордер
    - cancel_order()       → отменить ордер
    - get_order_status()   → текущий статус ордера

API-ключи берутся из переменных окружения:
    BYBIT_API_KEY / BYBIT_API_SECRET
    OKX_API_KEY / OKX_API_SECRET / OKX_PASSPHRASE
    GATE_API_KEY / GATE_API_SECRET
    BINGX_API_KEY / BINGX_API_SECRET
    BITGET_API_KEY / BITGET_API_SECRET

ВАЖНО: Этот файл содержит заглушки place_order/cancel_order
для безопасной разработки. Реальные HTTP-вызовы раскомментируются
после тестирования на testnet.
"""

import asyncio
import hashlib
import hmac
import logging
import os
import time
from abc import ABC, abstractmethod
from typing import Optional
from urllib.parse import urlencode

import aiohttp

from execution.models import Order, OrderSide, OrderStatus, OrderType

logger = logging.getLogger(__name__)


class ExchangeGateway(ABC):
    """Базовый шлюз. Все методы асинхронные."""

    exchange: str = ""

    def __init__(self):
        self.api_key    = os.environ.get(f"{self.exchange.upper()}_API_KEY", "")
        self.api_secret = os.environ.get(f"{self.exchange.upper()}_API_SECRET", "")
        self._session: Optional[aiohttp.ClientSession] = None

    async def __aenter__(self):
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=10)
        )
        return self

    async def __aexit__(self, *args):
        if self._session:
            await self._session.close()

    @property
    def session(self) -> aiohttp.ClientSession:
        if not self._session:
            raise RuntimeError("Use gateway inside 'async with' context")
        return self._session

    @abstractmethod
    async def get_balance(self) -> float:
        """Свободный баланс USDT."""
        ...

    @abstractmethod
    async def get_price(self, symbol: str) -> float:
        """Текущая mark/last price."""
        ...

    @abstractmethod
    async def place_order(self, order: Order) -> Order:
        """Выставить ордер. Возвращает order с заполненным order_id."""
        ...

    @abstractmethod
    async def cancel_order(self, order: Order) -> bool:
        """Отменить ордер. True если успешно."""
        ...

    @abstractmethod
    async def get_order_status(self, order: Order) -> Order:
        """Обновить статус ордера (filled_qty, avg_price, status)."""
        ...

    def _symbol(self, sym: str) -> str:
        """Нормализованный символ → формат биржи. Переопределяется."""
        return f"{sym}USDT"

    async def _safe_get(self, url: str, params: dict = None, headers: dict = None) -> Optional[dict]:
        try:
            async with self.session.get(url, params=params, headers=headers) as r:
                return await r.json()
        except Exception as e:
            logger.error(f"[{self.exchange}] GET {url}: {e}")
            return None

    async def _safe_post(self, url: str, data: dict = None, headers: dict = None) -> Optional[dict]:
        try:
            async with self.session.post(url, json=data, headers=headers) as r:
                return await r.json()
        except Exception as e:
            logger.error(f"[{self.exchange}] POST {url}: {e}")
            return None


# ── Bybit ────────────────────────────────────────────────────────────────────

class BybitGateway(ExchangeGateway):
    exchange = "bybit"
    BASE = "https://api.bybit.com"

    def _sign(self, params: str) -> dict:
        ts = str(int(time.time() * 1000))
        recv = "5000"
        payload = ts + self.api_key + recv + params
        sig = hmac.new(self.api_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
        return {
            "X-BAPI-API-KEY":       self.api_key,
            "X-BAPI-TIMESTAMP":     ts,
            "X-BAPI-RECV-WINDOW":   recv,
            "X-BAPI-SIGN":          sig,
            "Content-Type":         "application/json",
        }

    async def get_balance(self) -> float:
        params = "accountType=UNIFIED"
        headers = self._sign(params)
        data = await self._safe_get(f"{self.BASE}/v5/account/wallet-balance",
                                    params={"accountType": "UNIFIED"}, headers=headers)
        try:
            coins = data["result"]["list"][0]["coin"]
            usdt = next(c for c in coins if c["coin"] == "USDT")
            return float(usdt["availableToWithdraw"])
        except Exception:
            logger.error(f"[bybit] get_balance parse error: {data}")
            return 0.0

    async def get_price(self, symbol: str) -> float:
        data = await self._safe_get(f"{self.BASE}/v5/market/tickers",
                                    params={"category": "linear", "symbol": self._symbol(symbol)})
        try:
            return float(data["result"]["list"][0]["lastPrice"])
        except Exception:
            return 0.0

    async def place_order(self, order: Order) -> Order:
        # ── TESTNET / REAL: раскомментировать после проверки ──
        # body = {
        #     "category": "linear",
        #     "symbol":   self._symbol(order.symbol),
        #     "side":     "Buy" if order.side == OrderSide.LONG else "Sell",
        #     "orderType": "Market" if order.order_type == OrderType.MARKET else "Limit",
        #     "qty":      str(order.qty),
        #     **({"price": str(order.price)} if order.price else {}),
        #     "timeInForce": "IOC" if order.order_type == OrderType.MARKET else "GTC",
        # }
        # headers = self._sign_body(body)
        # data = await self._safe_post(f"{self.BASE}/v5/order/create", body, headers)
        # order.order_id = data["result"]["orderId"]
        # ─────────────────────────────────────────────────────
        logger.info(f"[bybit] STUB place_order {order.side.value} {order.qty} {order.symbol} @ {order.order_type.value}")
        order.order_id = f"stub-bybit-{int(time.time()*1000)}"
        order.status   = OrderStatus.FILLED
        order.filled_qty = order.qty
        order.avg_price  = order.price or await self.get_price(order.symbol)
        return order

    async def cancel_order(self, order: Order) -> bool:
        logger.info(f"[bybit] STUB cancel_order {order.order_id}")
        order.status = OrderStatus.CANCELLED
        return True

    async def get_order_status(self, order: Order) -> Order:
        logger.info(f"[bybit] STUB get_order_status {order.order_id}")
        return order


# ── OKX ─────────────────────────────────────────────────────────────────────

class OKXGateway(ExchangeGateway):
    exchange = "okx"
    BASE = "https://www.okx.com"

    def _symbol(self, sym: str) -> str:
        return f"{sym}-USDT-SWAP"

    async def get_balance(self) -> float:
        # TODO: реальный запрос с HMAC подписью
        logger.info("[okx] STUB get_balance → 0.0")
        return 0.0

    async def get_price(self, symbol: str) -> float:
        data = await self._safe_get(f"{self.BASE}/api/v5/public/mark-price",
                                    params={"instId": self._symbol(symbol), "instType": "SWAP"})
        try:
            return float(data["data"][0]["markPx"])
        except Exception:
            return 0.0

    async def place_order(self, order: Order) -> Order:
        logger.info(f"[okx] STUB place_order {order.side.value} {order.qty} {order.symbol}")
        order.order_id   = f"stub-okx-{int(time.time()*1000)}"
        order.status     = OrderStatus.FILLED
        order.filled_qty = order.qty
        order.avg_price  = order.price or await self.get_price(order.symbol)
        return order

    async def cancel_order(self, order: Order) -> bool:
        order.status = OrderStatus.CANCELLED
        return True

    async def get_order_status(self, order: Order) -> Order:
        return order


# ── Gate.io ──────────────────────────────────────────────────────────────────

class GateGateway(ExchangeGateway):
    exchange = "gate"
    BASE = "https://api.gateio.ws/api/v4"

    def _symbol(self, sym: str) -> str:
        return f"{sym}_USDT"

    async def get_balance(self) -> float:
        logger.info("[gate] STUB get_balance → 0.0")
        return 0.0

    async def get_price(self, symbol: str) -> float:
        data = await self._safe_get(f"{self.BASE}/futures/usdt/contracts/{self._symbol(symbol)}")
        try:
            return float(data["mark_price"])
        except Exception:
            return 0.0

    async def place_order(self, order: Order) -> Order:
        logger.info(f"[gate] STUB place_order {order.side.value} {order.qty} {order.symbol}")
        order.order_id   = f"stub-gate-{int(time.time()*1000)}"
        order.status     = OrderStatus.FILLED
        order.filled_qty = order.qty
        order.avg_price  = order.price or await self.get_price(order.symbol)
        return order

    async def cancel_order(self, order: Order) -> bool:
        order.status = OrderStatus.CANCELLED
        return True

    async def get_order_status(self, order: Order) -> Order:
        return order


# ── BingX ─────────────────────────────────────────────────────────────────────

class BingXGateway(ExchangeGateway):
    exchange = "bingx"
    BASE = "https://open-api.bingx.com"

    def _symbol(self, sym: str) -> str:
        return f"{sym}-USDT"

    async def get_balance(self) -> float:
        logger.info("[bingx] STUB get_balance → 0.0")
        return 0.0

    async def get_price(self, symbol: str) -> float:
        data = await self._safe_get(f"{self.BASE}/openApi/swap/v2/quote/price",
                                    params={"symbol": self._symbol(symbol)})
        try:
            return float(data["data"]["price"])
        except Exception:
            return 0.0

    async def place_order(self, order: Order) -> Order:
        logger.info(f"[bingx] STUB place_order {order.side.value} {order.qty} {order.symbol}")
        order.order_id   = f"stub-bingx-{int(time.time()*1000)}"
        order.status     = OrderStatus.FILLED
        order.filled_qty = order.qty
        order.avg_price  = order.price or await self.get_price(order.symbol)
        return order

    async def cancel_order(self, order: Order) -> bool:
        order.status = OrderStatus.CANCELLED
        return True

    async def get_order_status(self, order: Order) -> Order:
        return order


# ── Bitget ───────────────────────────────────────────────────────────────────

class BitgetGateway(ExchangeGateway):
    exchange = "bitget"
    BASE = "https://api.bitget.com"

    async def get_balance(self) -> float:
        logger.info("[bitget] STUB get_balance → 0.0")
        return 0.0

    async def get_price(self, symbol: str) -> float:
        data = await self._safe_get(f"{self.BASE}/api/v2/mix/market/ticker",
                                    params={"symbol": f"{symbol}USDT", "productType": "USDT-FUTURES"})
        try:
            return float(data["data"][0]["lastPr"])
        except Exception:
            return 0.0

    async def place_order(self, order: Order) -> Order:
        logger.info(f"[bitget] STUB place_order {order.side.value} {order.qty} {order.symbol}")
        order.order_id   = f"stub-bitget-{int(time.time()*1000)}"
        order.status     = OrderStatus.FILLED
        order.filled_qty = order.qty
        order.avg_price  = order.price or await self.get_price(order.symbol)
        return order

    async def cancel_order(self, order: Order) -> bool:
        order.status = OrderStatus.CANCELLED
        return True

    async def get_order_status(self, order: Order) -> Order:
        return order


# ── Registry ──────────────────────────────────────────────────────────────────

GATEWAY_REGISTRY: dict[str, type[ExchangeGateway]] = {
    "bybit":  BybitGateway,
    "okx":    OKXGateway,
    "gate":   GateGateway,
    "bingx":  BingXGateway,
    "bitget": BitgetGateway,
}


def get_gateway(exchange: str) -> ExchangeGateway:
    cls = GATEWAY_REGISTRY.get(exchange.lower())
    if not cls:
        raise ValueError(f"Unknown exchange: {exchange}")
    return cls()
