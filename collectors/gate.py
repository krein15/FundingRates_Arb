import logging
from datetime import datetime, timezone
from typing import List, Optional

from collectors.base import BaseCollector
from models import FundingRate

logger = logging.getLogger(__name__)

# Docs: https://www.gate.io/docs/developers/apiv4/en/#list-all-futures-contracts
CONTRACTS_URL = "https://api.gateio.ws/api/v4/futures/usdt/contracts"


class GateCollector(BaseCollector):
    exchange = "gate"

    def symbol_to_raw(self, symbol: str) -> str:
        return f"{symbol}_USDT"

    def raw_to_symbol(self, raw: str) -> Optional[str]:
        # Gate формат: BTC_USDT
        if raw.endswith("_USDT"):
            candidate = raw.replace("_USDT", "")
            if candidate in self.symbols:
                return candidate
        return None

    async def fetch_rates(self) -> List[FundingRate]:
        """
        Gate отдаёт все контракты одним запросом — очень удобно.
        funding_rate_indicative — текущая прогнозная ставка.
        """
        data = await self.safe_get(CONTRACTS_URL)
        if not data or not isinstance(data, list):
            logger.warning("[gate] Bad response or empty list")
            return []

        results: List[FundingRate] = []
        for item in data:
            raw = item.get("name", "")
            symbol = self.raw_to_symbol(raw)
            if not symbol:
                continue

            try:
                # Gate предоставляет indicative (прогноз) и last (фактическая)
                rate_str = item.get("funding_rate_indicative") or item.get("funding_rate", "0")
                rate = float(rate_str) * 100

                next_ts = int(item.get("funding_next_apply", 0))
                next_dt = (
                    datetime.fromtimestamp(next_ts, tz=timezone.utc)
                    if next_ts else None
                )
                # Gate платит каждые 8 часов
                results.append(FundingRate(
                    exchange=self.exchange,
                    symbol=symbol,
                    raw_symbol=raw,
                    rate=rate,
                    next_funding_ts=next_dt,
                    interval_hours=8,
                ))
            except (KeyError, ValueError, TypeError) as e:
                logger.debug(f"[gate] Parse error for {raw}: {e}")

        logger.info(f"[gate] Fetched {len(results)} rates")
        return results
