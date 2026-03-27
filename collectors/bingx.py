import logging
from datetime import datetime, timezone
from typing import List, Optional

from collectors.base import BaseCollector
from models import FundingRate

logger = logging.getLogger(__name__)

# Docs: https://bingx-api.github.io/docs/#/en-us/swapV2/market-api.html
PREMIUM_INDEX_URL = "https://open-api.bingx.com/openApi/swap/v2/quote/premiumIndex"


class BingXCollector(BaseCollector):
    exchange = "bingx"

    def symbol_to_raw(self, symbol: str) -> str:
        return f"{symbol}-USDT"

    def raw_to_symbol(self, raw: str) -> Optional[str]:
        # BingX формат: BTC-USDT
        if raw.endswith("-USDT"):
            candidate = raw.replace("-USDT", "")
            if candidate in self.symbols:
                return candidate
        return None

    async def fetch_rates(self) -> List[FundingRate]:
        """
        BingX: запрашиваем без символа — получаем все пары,
        потом фильтруем по watchlist.
        """
        data = await self.safe_get(PREMIUM_INDEX_URL)
        if not data or data.get("code") != 0:
            logger.warning(f"[bingx] Bad response: {data}")
            return []

        results: List[FundingRate] = []
        for item in (data.get("data") or []):
            raw = item.get("symbol", "")
            symbol = self.raw_to_symbol(raw)
            if not symbol:
                continue

            try:
                rate = float(item["lastFundingRate"]) * 100
                next_ts_ms = int(item.get("nextFundingTime", 0))
                next_dt = (
                    datetime.fromtimestamp(next_ts_ms / 1000, tz=timezone.utc)
                    if next_ts_ms else None
                )
                results.append(FundingRate(
                    exchange=self.exchange,
                    symbol=symbol,
                    raw_symbol=raw,
                    rate=rate,
                    next_funding_ts=next_dt,
                    interval_hours=8,
                ))
            except (KeyError, ValueError, TypeError) as e:
                logger.debug(f"[bingx] Parse error for {raw}: {e}")

        logger.info(f"[bingx] Fetched {len(results)} rates")
        return results
