import logging
from itertools import combinations
from typing import Dict, List

from models import ArbitrageOpportunity, FundingRate

logger = logging.getLogger(__name__)


class ArbitrageDetector:
    """
    Находит арбитражные возможности между биржами по одному символу.

    Логика:
    - Если на бирже A ставка +0.05% (лонги платят шортам),
      а на бирже B ставка -0.01% (шорты платят лонгам),
      то спред = 0.06% — можно лонговать на B и шортить на A.
    - spread = rate_A - rate_B (при условии rate_A > rate_B)
    """

    def __init__(self, min_spread_pct: float = 0.01):
        self.min_spread = min_spread_pct

    def find_opportunities(
        self,
        rates_by_symbol: Dict[str, Dict[str, FundingRate]],
    ) -> List[ArbitrageOpportunity]:
        """
        rates_by_symbol: {symbol: {exchange: FundingRate}}
        Возвращает список возможностей, отсортированный по спреду (убывание).
        """
        opportunities: List[ArbitrageOpportunity] = []

        for symbol, exchange_map in rates_by_symbol.items():
            exchanges = list(exchange_map.keys())
            if len(exchanges) < 2:
                continue  # нет смысла арбитражить с одной биржей

            for ex_a, ex_b in combinations(exchanges, 2):
                rate_a = exchange_map[ex_a].rate
                rate_b = exchange_map[ex_b].rate
                spread = abs(rate_a - rate_b)

                if spread < self.min_spread:
                    continue

                # Определяем направление: лонг там, где ставка ниже (или отриц.)
                if rate_a <= rate_b:
                    long_ex, short_ex = ex_a, ex_b
                    long_rate, short_rate = rate_a, rate_b
                else:
                    long_ex, short_ex = ex_b, ex_a
                    long_rate, short_rate = rate_b, rate_a

                opportunities.append(ArbitrageOpportunity(
                    symbol=symbol,
                    long_exchange=long_ex,
                    short_exchange=short_ex,
                    long_rate=long_rate,
                    short_rate=short_rate,
                    spread=spread,
                ))

        opportunities.sort(key=lambda x: x.spread, reverse=True)
        return opportunities

    def format_report(
        self,
        opportunities: List[ArbitrageOpportunity],
        top_n: int = 10,
    ) -> str:
        if not opportunities:
            return "  No opportunities above threshold."

        lines = [f"  {'SYMBOL':<8} {'SPREAD':>8}  {'ANNUAL':>8}  DIRECTION"]
        lines.append("  " + "-" * 60)
        for opp in opportunities[:top_n]:
            lines.append(
                f"  {opp.symbol:<8} {opp.spread:>+7.4f}%  "
                f"{opp.annualized_spread:>7.2f}%  "
                f"{opp.direction}"
            )
        return "\n".join(lines)
