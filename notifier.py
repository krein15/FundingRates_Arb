"""
Telegram-нотификатор для funding rate арбитража.

Логика алертов:
  • ОТКРЫТИЕ  — спред впервые превысил порог (новая возможность)
  • ЗАКРЫТИЕ  — спред упал ниже порога (возможность исчезла)
  • Повторные алерты по той же паре НЕ отправляются пока статус не изменился

Переменные окружения (или передать в конструктор):
  TELEGRAM_BOT_TOKEN   — токен бота от @BotFather
  TELEGRAM_CHAT_ID     — chat_id куда слать (личка, группа, канал)

Пример интеграции в monitor.py:
    from notifier import TelegramNotifier
    notifier = TelegramNotifier()
    await notifier.process(opportunities)   # вызывать после каждого poll-цикла
"""

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Optional

import aiohttp

from models import ArbitrageOpportunity

logger = logging.getLogger(__name__)

# ─── Ссылки на фьючерсные страницы бирж ────────────────────────────────────

EXCHANGE_URLS: Dict[str, str] = {
    "bybit":  "https://www.bybit.com/trade/usdt/{symbol}",
    "okx":    "https://www.okx.com/trade-swap/{symbol_lower}-usdt-swap",
    "gate":   "https://www.gate.io/futures/USDT/{symbol}_USDT",
    "bingx":  "https://bingx.com/en/perpetual/{symbol}-USDT/",
    "bitget": "https://www.bitget.com/futures/usdt/{symbol}USDT",
}


def exchange_url(exchange: str, symbol: str) -> str:
    template = EXCHANGE_URLS.get(exchange.lower())
    if not template:
        return f"https://{exchange}.com"
    return template.format(
        symbol=symbol,
        symbol_lower=symbol.lower(),
    )


# ─── Состояние одной активной возможности ───────────────────────────────────

@dataclass
class OpportunityState:
    opportunity: ArbitrageOpportunity
    opened_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    alert_message_id: Optional[int] = None   # id tg-сообщения об открытии


# ─── Форматирование сообщений ────────────────────────────────────────────────

def _fmt_rate(rate: float) -> str:
    sign = "+" if rate >= 0 else ""
    return f"{sign}{rate:.4f}%"


def _fmt_next_funding(opp: ArbitrageOpportunity) -> str:
    """
    Показываем ближайшее время funding из двух бирж.
    next_funding_ts хранится в ArbitrageOpportunity через исходные FundingRate —
    здесь используем приближение: берём время из opportunity.detected_at + 8h.
    Если захочешь точное время — передавай его явно через FundingRate.
    """
    # В текущей модели next_funding_ts не пробрасывается в ArbitrageOpportunity.
    # Показываем расчётное: ближайшая 00:00 / 08:00 / 16:00 UTC
    now = datetime.now(timezone.utc)
    hour = now.hour
    next_hour = next(h for h in (0, 8, 16, 24) if h > hour)
    if next_hour == 24:
        next_hour = 0
        delta_hours = 24 - hour
    else:
        delta_hours = next_hour - hour
    minutes_left = delta_hours * 60 - now.minute
    return f"~{minutes_left} мин (в {next_hour:02d}:00 UTC)"


def format_open_alert(opp: ArbitrageOpportunity) -> str:
    long_url  = exchange_url(opp.long_exchange,  opp.symbol)
    short_url = exchange_url(opp.short_exchange, opp.symbol)

    lines = [
        f"🟢 <b>Арбитраж открылся</b>",
        f"",
        f"<b>Пара:</b> #{opp.symbol}",
        f"<b>Спред:</b> {_fmt_rate(opp.spread)}  "
        f"({opp.annualized_spread:.1f}% годовых)",
        f"",
        f"📗 <b>LONG</b> на <a href=\"{long_url}\">{opp.long_exchange.upper()}</a>"
        f"  →  ставка {_fmt_rate(opp.long_rate)}",
        f"📕 <b>SHORT</b> на <a href=\"{short_url}\">{opp.short_exchange.upper()}</a>"
        f"  →  ставка {_fmt_rate(opp.short_rate)}",
        f"",
        f"⏱ Следующий funding: {_fmt_next_funding(opp)}",
    ]
    return "\n".join(lines)


def format_close_alert(
    state: OpportunityState,
    current_spread: Optional[float] = None,
) -> str:
    opp = state.opportunity
    duration_min = int(
        (datetime.now(timezone.utc) - state.opened_at).total_seconds() / 60
    )
    spread_note = (
        f"текущий спред {_fmt_rate(current_spread)}"
        if current_spread is not None
        else "спред упал ниже порога"
    )
    lines = [
        f"🔴 <b>Арбитраж закрылся</b>",
        f"",
        f"<b>Пара:</b> #{opp.symbol}  "
        f"({opp.long_exchange.upper()} / {opp.short_exchange.upper()})",
        f"<b>Открыта была:</b> {duration_min} мин",
        f"<b>Причина:</b> {spread_note}",
    ]
    return "\n".join(lines)


# ─── Нотификатор ─────────────────────────────────────────────────────────────

class TelegramNotifier:
    """
    Отслеживает появление и исчезновение арбитражных возможностей,
    отправляет алерты в Telegram только при смене статуса.

    Использование:
        notifier = TelegramNotifier(token="...", chat_id="...")
        # или через env TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID

        await notifier.process(opportunities)  # список от ArbitrageDetector
    """

    def __init__(
        self,
        token: Optional[str] = None,
        chat_id: Optional[str] = None,
        min_spread_pct: Optional[float] = None,
    ):
        self.token   = token   or os.environ.get("TELEGRAM_BOT_TOKEN", "")
        self.chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID", "")

        # Порог — если не задан явно, берётся из config
        if min_spread_pct is None:
            from config import CONFIG
            min_spread_pct = CONFIG.min_spread_pct
        self.min_spread = min_spread_pct

        # Ключ: (symbol, long_exchange, short_exchange)
        self._active: Dict[tuple, OpportunityState] = {}

        if not self.token:
            logger.warning("[notifier] TELEGRAM_BOT_TOKEN не задан — алерты отключены")
        if not self.chat_id:
            logger.warning("[notifier] TELEGRAM_CHAT_ID не задан — алерты отключены")

    # ── публичный метод ────────────────────────────────────────────────────

    async def process(self, opportunities: list[ArbitrageOpportunity]) -> None:
        """
        Вызывается после каждого poll-цикла.
        opportunities — отсортированный список от ArbitrageDetector.find_opportunities().
        """
        if not self._is_configured():
            return

        # Ключи текущих возможностей выше порога
        current_keys = {
            self._key(opp): opp
            for opp in opportunities
            if opp.spread >= self.min_spread
        }

        # Новые — которых не было в прошлом цикле
        for key, opp in current_keys.items():
            if key not in self._active:
                await self._send_open(opp)
                self._active[key] = OpportunityState(opportunity=opp)

        # Закрытые — которые были, но теперь исчезли или упали ниже порога
        closed_keys = set(self._active.keys()) - set(current_keys.keys())
        for key in closed_keys:
            state = self._active.pop(key)
            # Получаем текущий спред если пара ещё есть, просто ниже порога
            current_spread = next(
                (opp.spread for opp in opportunities
                 if self._key(opp) == key),
                None,
            )
            await self._send_close(state, current_spread)

    # ── приватные методы ───────────────────────────────────────────────────

    @staticmethod
    def _key(opp: ArbitrageOpportunity) -> tuple:
        return (opp.symbol, opp.long_exchange, opp.short_exchange)

    def _is_configured(self) -> bool:
        return bool(self.token and self.chat_id)

    async def _send(self, text: str) -> Optional[int]:
        """Отправляет сообщение, возвращает message_id или None при ошибке."""
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id":    self.chat_id,
            "text":       text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    data = await resp.json()
                    if data.get("ok"):
                        msg_id = data["result"]["message_id"]
                        logger.debug(f"[notifier] Sent message_id={msg_id}")
                        return msg_id
                    else:
                        logger.warning(f"[notifier] Telegram error: {data.get('description')}")
        except Exception as e:
            logger.error(f"[notifier] Send failed: {e}")
        return None

    async def _send_open(self, opp: ArbitrageOpportunity) -> None:
        text = format_open_alert(opp)
        logger.info(
            f"[notifier] OPEN  {opp.symbol} "
            f"{opp.long_exchange}/{opp.short_exchange} "
            f"spread={opp.spread:+.4f}%"
        )
        await self._send(text)

    async def _send_close(
        self,
        state: OpportunityState,
        current_spread: Optional[float],
    ) -> None:
        text = format_close_alert(state, current_spread)
        opp = state.opportunity
        logger.info(
            f"[notifier] CLOSE {opp.symbol} "
            f"{opp.long_exchange}/{opp.short_exchange} "
            f"was open {int((datetime.now(timezone.utc) - state.opened_at).total_seconds() / 60)} min"
        )
        await self._send(text)

    # ── диагностика ────────────────────────────────────────────────────────

    def active_count(self) -> int:
        return len(self._active)

    def active_summary(self) -> list[str]:
        return [
            f"{s.opportunity.symbol} "
            f"({s.opportunity.long_exchange}/{s.opportunity.short_exchange}) "
            f"спред={s.opportunity.spread:+.4f}% "
            f"открыт {int((datetime.now(timezone.utc) - s.opened_at).total_seconds() / 60)} мин"
            for s in self._active.values()
        ]
