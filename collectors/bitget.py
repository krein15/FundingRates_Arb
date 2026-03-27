import logging
from datetime import datetime, timezone
from typing import List, Optional

from collectors.base import BaseCollector
from models import FundingRate

logger = logging.getLogger(__name__)

# Docs: https://www.bitget.com/api-doc/contract/market/Get-All-Symbol-Mark-Price
TICKERS_URL = "https://api.bitget.com/api/v2/mix/market/tickers"


class BitgetCollector(BaseCollector):
    exchange = "bitget"

    def symbol_to_raw(self, symbol: str) -> str:
        return f"{symbol}USDT"

    def raw_to_symbol(self, raw: str) -> Optional[str]:
        # Bitget формат: BTCUSDT
        if raw.endswith("USDT"):
            candidate = raw[:-4]
            if candidate in self.symbols:
                return candidate
        return None

    async def fetch_rates(self) -> List[FundingRate]:
        data = await self.safe_get(
            TICKERS_URL, params={"productType": "USDT-FUTURES"}
        )
        if not data or data.get("code") != "00000":
            logger.warning(f"[bitget] Bad response: {data}")
            return []

        results: List[FundingRate] = []
        for item in (data.get("data") or []):
            raw = item.get("symbol", "")
            symbol = self.raw_to_symbol(raw)
            if not symbol:
                continue

            try:
                rate_str = item.get("fundingRate", "0")
                rate = float(rate_str) * 100

                next_ts_ms = int(item.get("nextSettleTime", 0))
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
                logger.debug(f"[bitget] Parse error for {raw}: {e}")

        logger.info(f"[bitget] Fetched {len(results)} rates")
        return results
