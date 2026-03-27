"""
Тесты ArbitrageDetector.

Запуск:
    pytest tests/test_detector.py -v

Покрываем:
    - Корректность расчёта спреда
    - Правильность направления (long/short)
    - Фильтрацию по порогу
    - Сортировку по убыванию спреда
    - Граничные случаи: одна биржа, одинаковые ставки, пустой вход
    - Годовую ставку
"""

import pytest
from models import ArbitrageOpportunity, FundingRate
from detector import ArbitrageDetector
from tests.conftest import make_funding_rate


# ── Хелперы ───────────────────────────────────────────────────────────────────

def make_rates_map(*rates: FundingRate) -> dict:
    """Строит by_symbol dict из списка FundingRate."""
    result = {}
    for r in rates:
        result.setdefault(r.symbol, {})[r.exchange] = r
    return result


# ═══════════════════════════════════════════════════════════════════════════════
# Базовые случаи
# ═══════════════════════════════════════════════════════════════════════════════

class TestBasicDetection:

    def test_finds_obvious_opportunity(self):
        """Находит явную возможность между двумя биржами."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.05),
            make_funding_rate("okx",   "BTC", rate=-0.01),
        )
        detector = ArbitrageDetector(min_spread_pct=0.01)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 1
        assert opps[0].symbol == "BTC"

    def test_returns_empty_when_no_opportunities(self):
        """Нет возможностей — пустой список."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.01),
            make_funding_rate("okx",   "BTC", rate=0.01),
        )
        detector = ArbitrageDetector(min_spread_pct=0.01)
        opps = detector.find_opportunities(by_symbol)
        assert opps == []

    def test_returns_empty_for_empty_input(self):
        """Пустой вход — пустой выход."""
        detector = ArbitrageDetector(min_spread_pct=0.01)
        opps = detector.find_opportunities({})
        assert opps == []

    def test_ignores_symbol_with_single_exchange(self):
        """Только одна биржа по символу — арбитраж невозможен."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.10),
        )
        detector = ArbitrageDetector(min_spread_pct=0.01)
        opps = detector.find_opportunities(by_symbol)
        assert opps == []


# ═══════════════════════════════════════════════════════════════════════════════
# Расчёт спреда
# ═══════════════════════════════════════════════════════════════════════════════

class TestSpreadCalculation:

    def test_spread_is_absolute_difference(self):
        """Спред = |rate_A - rate_B|."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.05),
            make_funding_rate("okx",   "BTC", rate=-0.02),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 1
        assert abs(opps[0].spread - 0.07) < 1e-9

    def test_spread_when_both_positive(self):
        """Оба положительные — спред всё равно считается."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.08),
            make_funding_rate("okx",   "BTC", rate=0.02),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 1
        assert abs(opps[0].spread - 0.06) < 1e-9

    def test_spread_when_both_negative(self):
        """Оба отрицательные."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=-0.01),
            make_funding_rate("okx",   "BTC", rate=-0.05),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 1
        assert abs(opps[0].spread - 0.04) < 1e-9

    def test_zero_spread_filtered_with_threshold(self):
        """Одинаковые ставки — спред 0, ниже любого порога."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.01),
            make_funding_rate("okx",   "BTC", rate=0.01),
        )
        detector = ArbitrageDetector(min_spread_pct=0.001)
        opps = detector.find_opportunities(by_symbol)
        assert opps == []


# ═══════════════════════════════════════════════════════════════════════════════
# Направление (long/short)
# ═══════════════════════════════════════════════════════════════════════════════

class TestDirection:

    def test_long_on_lower_rate_exchange(self):
        """Long на бирже с меньшей ставкой (там платят меньше или нам платят)."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=-0.02),  # ниже
            make_funding_rate("okx",   "BTC", rate=0.05),   # выше
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert opps[0].long_exchange == "bybit"
        assert opps[0].short_exchange == "okx"

    def test_short_on_higher_rate_exchange(self):
        """Short на бирже с большей ставкой (там нам платят за short)."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.08),   # выше
            make_funding_rate("okx",   "BTC", rate=0.01),   # ниже
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert opps[0].long_exchange == "okx"
        assert opps[0].short_exchange == "bybit"

    def test_long_rate_always_lower_than_short_rate(self):
        """long_rate всегда ≤ short_rate."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.10),
            make_funding_rate("okx",   "BTC", rate=-0.03),
            make_funding_rate("gate",  "BTC", rate=0.05),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        for opp in opps:
            assert opp.long_rate <= opp.short_rate, (
                f"long_rate={opp.long_rate} > short_rate={opp.short_rate} "
                f"for {opp.long_exchange}/{opp.short_exchange}"
            )


# ═══════════════════════════════════════════════════════════════════════════════
# Фильтрация по порогу
# ═══════════════════════════════════════════════════════════════════════════════

class TestThresholdFiltering:

    def test_filters_below_threshold(self):
        """Спред ниже порога — не включаем."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.010),
            make_funding_rate("okx",   "BTC", rate=0.015),  # spread=0.005
        )
        detector = ArbitrageDetector(min_spread_pct=0.01)
        opps = detector.find_opportunities(by_symbol)
        assert opps == []

    def test_includes_at_threshold(self):
        """Спред ровно на пороге — включаем (≥, не >)."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.00),
            make_funding_rate("okx",   "BTC", rate=0.01),   # spread=0.01 ровно
        )
        detector = ArbitrageDetector(min_spread_pct=0.01)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 1

    def test_zero_threshold_includes_everything(self):
        """Нулевой порог — включаем все пары у которых есть хоть какой спред."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.001),
            make_funding_rate("okx",   "BTC", rate=0.002),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 1


# ═══════════════════════════════════════════════════════════════════════════════
# Сортировка
# ═══════════════════════════════════════════════════════════════════════════════

class TestSorting:

    def test_sorted_by_spread_descending(self):
        """Результаты отсортированы по убыванию спреда."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC",  rate=0.05),
            make_funding_rate("okx",   "BTC",  rate=-0.02),  # spread=0.07
            make_funding_rate("bybit", "ETH",  rate=0.03),
            make_funding_rate("okx",   "ETH",  rate=0.01),   # spread=0.02
            make_funding_rate("bybit", "SOL",  rate=0.10),
            make_funding_rate("okx",   "SOL",  rate=-0.05),  # spread=0.15
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        spreads = [o.spread for o in opps]
        assert spreads == sorted(spreads, reverse=True)

    def test_best_opportunity_is_first(self):
        """Первый элемент — лучшая возможность."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.10),
            make_funding_rate("okx",   "BTC", rate=-0.05),   # spread=0.15 — лучший
            make_funding_rate("bybit", "ETH", rate=0.03),
            make_funding_rate("okx",   "ETH", rate=0.01),    # spread=0.02
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert opps[0].symbol == "BTC"
        assert abs(opps[0].spread - 0.15) < 1e-9


# ═══════════════════════════════════════════════════════════════════════════════
# Несколько бирж
# ═══════════════════════════════════════════════════════════════════════════════

class TestMultipleExchanges:

    def test_generates_all_pairs(self):
        """3 биржи по одному символу → C(3,2)=3 пары."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit",  "BTC", rate=0.01),
            make_funding_rate("okx",    "BTC", rate=0.05),
            make_funding_rate("gate",   "BTC", rate=-0.02),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 3

    def test_five_exchanges_ten_pairs(self):
        """5 бирж → C(5,2)=10 пар."""
        exchanges = ["bybit", "okx", "gate", "bingx", "bitget"]
        rates = [make_funding_rate(ex, "BTC", rate=i*0.01)
                 for i, ex in enumerate(exchanges)]
        by_symbol = make_rates_map(*rates)
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        assert len(opps) == 10

    def test_multiple_symbols_independent(self):
        """Разные символы обрабатываются независимо."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.05),
            make_funding_rate("okx",   "BTC", rate=0.01),
            make_funding_rate("bybit", "ETH", rate=0.08),
            make_funding_rate("okx",   "ETH", rate=0.02),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        symbols = {o.symbol for o in opps}
        assert "BTC" in symbols
        assert "ETH" in symbols
        assert len(opps) == 2


# ═══════════════════════════════════════════════════════════════════════════════
# Годовая ставка
# ═══════════════════════════════════════════════════════════════════════════════

class TestAnnualizedRate:

    def test_annualized_spread_formula(self):
        """annualized_spread = spread × 365 × 24 / 8."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.00),
            make_funding_rate("okx",   "BTC", rate=0.01),  # spread=0.01
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        expected_annual = 0.01 * 365 * 24 / 8
        assert abs(opps[0].annualized_spread - expected_annual) < 1e-9

    def test_direction_string_contains_exchanges(self):
        """direction содержит названия обеих бирж."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=-0.01),
            make_funding_rate("okx",   "BTC", rate=0.05),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        direction = opps[0].direction
        assert "BYBIT" in direction
        assert "OKX" in direction
        assert "BTC" in direction


# ═══════════════════════════════════════════════════════════════════════════════
# format_report
# ═══════════════════════════════════════════════════════════════════════════════

class TestFormatReport:

    def test_format_report_empty(self):
        """Нет возможностей — возвращает сообщение."""
        detector = ArbitrageDetector()
        report = detector.format_report([])
        assert "No opportunities" in report

    def test_format_report_contains_symbol(self):
        """Отчёт содержит символ и спред."""
        by_symbol = make_rates_map(
            make_funding_rate("bybit", "BTC", rate=0.05),
            make_funding_rate("okx",   "BTC", rate=-0.02),
        )
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        report = detector.format_report(opps, top_n=5)
        assert "BTC" in report
        assert "%" in report

    def test_format_report_respects_top_n(self):
        """top_n ограничивает количество строк."""
        exchanges = ["bybit", "okx", "gate", "bingx", "bitget"]
        symbols = ["BTC", "ETH", "SOL", "BNB", "XRP"]
        rates = []
        for sym in symbols:
            for i, ex in enumerate(exchanges):
                rates.append(make_funding_rate(ex, sym, rate=i * 0.02))
        by_symbol = make_rates_map(*rates)
        detector = ArbitrageDetector(min_spread_pct=0.0)
        opps = detector.find_opportunities(by_symbol)
        report = detector.format_report(opps, top_n=3)
        # В отчёте не более 3 строк с данными
        data_lines = [l for l in report.split("\n") if "%" in l]
        assert len(data_lines) <= 3
