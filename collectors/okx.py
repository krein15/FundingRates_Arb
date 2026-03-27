import logging
from datetime import datetime, timezone
from typing import List, Optional

from collectors.base import BaseCollector
from models import FundingRate

logger = logging.getLogger(__name__)

# Docs: https://www.okx.com/docs-v5/en/#public-data-rest-api-get-funding-rate
FUNDING_URL = "https://www.okx.com/api/v5/public/funding-rate"
INSTRUMENTS_URL = "https://www.okx.com/api/v5/public/instruments"


class OKXCollector(BaseCollector):
    exchange = "okx"

    def symbol_to_raw(self, symbol: str) -> str:
        return f"{symbol}-USDT-SWAP"

    def raw_to_symbol(self, raw: str) -> Optional[str]:
        # OKX формат: BTC-USDT-SWAP
        if raw.endswith("-USDT-SWAP"):
            candidate = raw.replace("-USDT-SWAP", "")
            if candidate in self.symbols:
                return candidate
        return None

    async def fetch_rates(self) -> List[FundingRate]:
        """
        OKX не отдаёт все ставки одним запросом —
        запрашиваем каждый символ отдельно, асинхронно.
        """
        import asyncio

        async def fetch_one(symbol: str) -> Optional[FundingRate]:
            raw = self.symbol_to_raw(symbol)
            data = await self.safe_get(FUNDING_URL, params={"instId": raw})
            if not data or data.get("code") != "0":
                return None
            items = data.get("data", [])
            if not items:
                return None
            item = items[0]
            try:
                rate = float(item["fundingRate"]) * 100
                next_ts_ms = int(item.get("nextFundingTime", 0))
                next_dt = (
                    datetime.fromtimestamp(next_ts_ms / 1000, tz=timezone.utc)
                    if next_ts_ms else None
                )
                # OKX может иметь 4-часовой интервал для некоторых пар
                interval = int(item.get("fundingInterval", 28800)) // 3600
                return FundingRate(
                    exchange=self.exchange,
                    symbol=symbol,
                    raw_symbol=raw,
                    rate=rate,
                    next_funding_ts=next_dt,
                    interval_hours=interval,
                )
            except (KeyError, ValueError, TypeError) as e:
                logger.debug(f"[okx] Parse error for {symbol}: {e}")
                return None

        tasks = [fetch_one(s) for s in self.symbols]
        results_raw = await asyncio.gather(*tasks)
        results = [r for r in results_raw if r is not None]
        logger.info(f"[okx] Fetched {len(results)} rates")
        return results
