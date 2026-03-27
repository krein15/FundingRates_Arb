import logging
from datetime import datetime, timezone
from typing import List

from collectors.base import BaseCollector
from models import FundingRate

logger = logging.getLogger(__name__)

# Docs: https://bybit-exchange.github.io/docs/v5/market/tickers
TICKERS_URL = "https://api.bybit.com/v5/market/tickers"


class BybitCollector(BaseCollector):
    exchange = "bybit"

    async def fetch_rates(self) -> List[FundingRate]:
        data = await self.safe_get(TICKERS_URL, params={"category": "linear"})
        if not data or data.get("retCode") != 0:
            logger.warning(f"[bybit] Bad response: {data}")
            return []

        results: List[FundingRate] = []
        for item in data.get("result", {}).get("list", []):
            symbol_raw = item.get("symbol", "")
            # Только USDT perpetual
            if not symbol_raw.endswith("USDT"):
                continue

            symbol = self.raw_to_symbol(symbol_raw)
            if not symbol:
                continue

            try:
                rate = float(item["fundingRate"]) * 100  # в процентах
                next_ts_ms = int(item.get("nextFundingTime", 0))
                next_dt = (
                    datetime.fromtimestamp(next_ts_ms / 1000, tz=timezone.utc)
                    if next_ts_ms else None
                )
                results.append(FundingRate(
                    exchange=self.exchange,
                    symbol=symbol,
                    raw_symbol=symbol_raw,
                    rate=rate,
                    next_funding_ts=next_dt,
                    interval_hours=8,
                ))
            except (KeyError, ValueError, TypeError) as e:
                logger.debug(f"[bybit] Parse error for {symbol_raw}: {e}")

        logger.info(f"[bybit] Fetched {len(results)} rates")
        return results
