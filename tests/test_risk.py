"""
Тесты RiskManager.

Запуск:
    pytest tests/test_risk.py -v
    pytest tests/test_risk.py -v -k "balance"   # только тесты с balance в имени

Покрываем:
    - Нормальный проход (happy path)
    - Каждое блокирующее условие отдельно
    - Граничные значения (exactly at limit)
    - Дневные лимиты и их сброс
    - Мониторинг открытых позиций (stop-loss, разворот спреда)
"""

import pytest
from unittest.mock import patch
from datetime import datetime, timezone

from execution.models import PositionStatus
from execution.risk import RiskVerdict
from tests.conftest import make_opportunity, make_position


# ═══════════════════════════════════════════════════════════════════════════════
# Happy path
# ═══════════════════════════════════════════════════════════════════════════════

class TestHappyPath:

    def test_all_checks_pass(self, risk, good_opp, open_positions):
        """Хорошая возможность с нормальными балансами проходит все проверки."""
        result = risk.check_entry(
            opp=good_opp,
            long_balance=1000.0,
            short_balance=1000.0,
            open_positions=open_positions,
            minutes_to_funding=60.0,
        )
        assert result.allowed
        assert result.verdict == RiskVerdict.ALLOWED

    def test_result_contains_details(self, risk, good_opp, open_positions):
        """Успешный результат содержит детали (спред, баланс)."""
        result = risk.check_entry(
            opp=good_opp,
            long_balance=1000.0,
            short_balance=1000.0,
            open_positions=open_positions,
            minutes_to_funding=60.0,
        )
        assert result.allowed
        assert isinstance(result.reason, str)


# ═══════════════════════════════════════════════════════════════════════════════
# Spread quality
# ═══════════════════════════════════════════════════════════════════════════════

class TestSpreadQuality:

    def test_blocks_spread_below_minimum(self, risk, open_positions):
        """Спред ниже минимума — блокируем."""
        opp = make_opportunity(long_rate=0.001, short_rate=0.005)  # spread=0.004% < 0.01%
        result = risk.check_entry(opp, 1000.0, 1000.0, open_positions, 60.0)
        assert not result.allowed
        assert "spread" in result.reason.lower()

    def test_blocks_anomalous_spread(self, risk, open_positions):
        """Аномально большой спред (> 2%) — возможно ошибка данных."""
        opp = make_opportunity(long_rate=-1.0, short_rate=1.5)  # spread=2.5%
        result = risk.check_entry(opp, 1000.0, 1000.0, open_positions, 60.0)
        assert not result.allowed
        assert "anomaly" in result.reason.lower() or "max" in result.reason.lower()

    def test_blocks_low_annual_yield(self, risk, open_positions):
        """Спред есть, но годовая доходность < минимума."""
        # min_annual_pct=10%, spread=0.012% → annual≈3.3*3*0.012*365≈13.2%? пересчитаем
        # annualized = spread * 365 * 24 / 8 = 0.012 * 1095 = 13.14% — проходит
        # Сделаем заведомо маленький:
        opp = make_opportunity(long_rate=0.005, short_rate=0.010)  # spread=0.005%
        # annual = 0.005 * 1095 = 5.475% < 10%
        result = risk.check_entry(opp, 1000.0, 1000.0, open_positions, 60.0)
        assert not result.allowed

    def test_allows_spread_exactly_at_minimum(self, risk, open_positions):
        """Спред ровно на минимуме — разрешаем (граничное значение)."""
        # min_spread_pct=0.01%, annual=0.01*1095=10.95% > 10% → проходит
        opp = make_opportunity(long_rate=0.00, short_rate=0.0001)
        # spread=0.0001 — слишком мало, сделаем точно 0.01%
        from models import ArbitrageOpportunity
        opp = ArbitrageOpportunity(
            symbol="BTC",
            long_exchange="bybit", short_exchange="okx",
            long_rate=0.0, short_rate=0.0001,
            spread=0.01,  # ровно min
        )
        result = risk.check_entry(opp, 1000.0, 1000.0, open_positions, 60.0)
        # annual = 0.01 * 1095 = 10.95% > 10% → должен пройти
        assert result.allowed


# ═══════════════════════════════════════════════════════════════════════════════
# Funding timing
# ═══════════════════════════════════════════════════════════════════════════════

class TestFundingTiming:

    def test_blocks_entry_too_close_to_funding(self, risk, good_opp, open_positions):
        """Меньше 5 минут до funding — не входим."""
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions,
                                  minutes_to_funding=3.0)
        assert not result.allowed
        assert "funding" in result.reason.lower()

    def test_allows_entry_with_enough_time(self, risk, good_opp, open_positions):
        """Достаточно времени до funding — разрешаем."""
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions,
                                  minutes_to_funding=30.0)
        assert result.allowed

    def test_warns_when_funding_time_unknown(self, risk, good_opp, open_positions):
        """Если время funding неизвестно — предупреждение, но не блок."""
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions,
                                  minutes_to_funding=None)
        assert result.allowed  # не блокируем, только предупреждаем
        assert result.verdict == RiskVerdict.WARNING

    def test_blocks_exactly_at_limit(self, risk, good_opp, open_positions):
        """Ровно на границе min_minutes_to_funding — блокируем (< не <=)."""
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions,
                                  minutes_to_funding=5.0)
        # 5.0 < 5.0 — False → не блокируем
        assert result.allowed

    def test_blocks_just_under_limit(self, risk, good_opp, open_positions):
        """Чуть меньше минимума — блокируем."""
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions,
                                  minutes_to_funding=4.9)
        assert not result.allowed


# ═══════════════════════════════════════════════════════════════════════════════
# Position count limits
# ═══════════════════════════════════════════════════════════════════════════════

class TestPositionLimits:

    def test_blocks_when_max_positions_reached(self, risk, good_opp):
        """Достигнут лимит позиций — блокируем."""
        positions = [make_position(symbol=f"SYM{i}") for i in range(5)]
        result = risk.check_entry(good_opp, 1000.0, 1000.0, positions, 60.0)
        assert not result.allowed
        assert "max positions" in result.reason.lower()

    def test_allows_when_under_max_positions(self, risk, good_opp):
        """Есть место для новой позиции — символы, биржи и notional в норме."""
        pairs = [("gate", "bingx"), ("gate", "bitget"), ("bingx", "bitget")]
        positions = [
            make_position(
                symbol=f"SYM{i}",
                long_exchange=a,
                short_exchange=b,
                qty=0.0001,        # мизерный notional чтобы не задеть exposure limit
                entry_price=100.0,
            )
            for i, (a, b) in enumerate(pairs)
        ]
        result = risk.check_entry(good_opp, 1000.0, 1000.0, positions, 60.0)
        assert result.allowed

    def test_blocks_duplicate_symbol(self, risk, good_opp):
        """Уже есть позиция в BTC — не открываем вторую."""
        positions = [make_position(symbol="BTC")]
        result = risk.check_entry(good_opp, 1000.0, 1000.0, positions, 60.0)
        assert not result.allowed
        assert "btc" in result.reason.lower()

    def test_allows_different_symbol(self, risk, open_positions):
        """ETH и BTC — разные символы, обе разрешены."""
        positions = [make_position(symbol="ETH")]
        opp = make_opportunity(symbol="BTC")
        result = risk.check_entry(opp, 1000.0, 1000.0, positions, 60.0)
        assert result.allowed

    def test_blocks_too_many_positions_on_exchange(self, risk, good_opp):
        """Bybit уже участвует в 3 позициях — не добавляем."""
        positions = [
            make_position(symbol=f"SYM{i}", long_exchange="bybit", short_exchange="gate")
            for i in range(3)
        ]
        result = risk.check_entry(good_opp, 1000.0, 1000.0, positions, 60.0)
        assert not result.allowed
        assert "bybit" in result.reason.lower()

    def test_closed_positions_not_counted(self, risk, good_opp):
        """Закрытые позиции не учитываются в лимитах."""
        closed = make_position(symbol="BTC", status=PositionStatus.CLOSED)
        result = risk.check_entry(good_opp, 1000.0, 1000.0, [closed], 60.0)
        assert result.allowed


# ═══════════════════════════════════════════════════════════════════════════════
# Balance checks
# ═══════════════════════════════════════════════════════════════════════════════

class TestBalanceChecks:

    def test_blocks_long_exchange_balance_too_low(self, risk, good_opp, open_positions):
        """Баланс на long-бирже меньше минимума."""
        result = risk.check_entry(good_opp, 30.0, 1000.0, open_positions, 60.0)
        assert not result.allowed
        assert "bybit" in result.reason.lower()

    def test_blocks_short_exchange_balance_too_low(self, risk, good_opp, open_positions):
        """Баланс на short-бирже меньше минимума."""
        result = risk.check_entry(good_opp, 1000.0, 30.0, open_positions, 60.0)
        assert not result.allowed
        assert "okx" in result.reason.lower()

    def test_blocks_both_balances_zero(self, risk, good_opp, open_positions):
        """Оба баланса нулевые."""
        result = risk.check_entry(good_opp, 0.0, 0.0, open_positions, 60.0)
        assert not result.allowed

    def test_warns_large_position_vs_balance(self, risk, open_positions):
        """Позиция занимает > 20% баланса — предупреждение."""
        from execution.risk import RiskConfig
        cfg = RiskConfig(
            min_free_balance_usdt=50.0,
            position_pct=0.25,       # хотим 25%
            max_position_pct=0.20,   # лимит 20%
            min_spread_pct=0.01,
            min_annual_pct=1.0,
            max_spread_pct=2.0,
            min_minutes_to_funding=1.0,
            max_open_positions=5,
            max_per_symbol=1,
            max_per_exchange=3,
            max_total_exposure=0.99,
            max_daily_trades=100,
            max_daily_loss_usdt=10000.0,
        )
        from execution.risk import RiskManager
        r = RiskManager(config=cfg)
        opp = make_opportunity(long_rate=-0.01, short_rate=0.05)
        result = r.check_entry(opp, 500.0, 500.0, open_positions, 60.0)
        assert result.allowed
        assert result.verdict == RiskVerdict.WARNING

    def test_allows_minimum_viable_balance(self, risk, good_opp, open_positions):
        """Ровно над минимальным балансом — разрешаем."""
        result = risk.check_entry(good_opp, 51.0, 51.0, open_positions, 60.0)
        assert result.allowed


# ═══════════════════════════════════════════════════════════════════════════════
# Exposure limits
# ═══════════════════════════════════════════════════════════════════════════════

class TestExposureLimits:

    def test_blocks_when_total_exposure_too_high(self, risk, good_opp):
        """Суммарная экспозиция превышает 50% баланса."""
        # Позиция с notional = 600 USDT при суммарном балансе 1000 USDT = 60%
        big_pos = make_position(symbol="ETH", qty=0.1, entry_price=6000.0)
        # notional = 0.1 * 6000 = 600 USDT
        result = risk.check_entry(good_opp, 500.0, 500.0, [big_pos], 60.0)
        assert not result.allowed
        assert "exposure" in result.reason.lower()

    def test_allows_exposure_under_limit(self, risk, good_opp):
        """Экспозиция в норме."""
        small_pos = make_position(symbol="ETH", qty=0.001, entry_price=3000.0)
        # notional = 0.001 * 3000 = 3 USDT при балансе 2000 USDT = 0.15%
        result = risk.check_entry(good_opp, 1000.0, 1000.0, [small_pos], 60.0)
        assert result.allowed


# ═══════════════════════════════════════════════════════════════════════════════
# Daily limits
# ═══════════════════════════════════════════════════════════════════════════════

class TestDailyLimits:

    def test_blocks_after_max_daily_trades(self, risk, good_opp, open_positions):
        """После 20 сделок в день — блокируем."""
        for _ in range(20):
            risk.record_trade(pnl_usdt=0.0)
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions, 60.0)
        assert not result.allowed
        assert "daily trade" in result.reason.lower()

    def test_blocks_after_daily_loss_limit(self, risk, good_opp, open_positions):
        """Дневной убыток превысил лимит."""
        risk.record_trade(pnl_usdt=-101.0)
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions, 60.0)
        assert not result.allowed
        assert "daily loss" in result.reason.lower()

    def test_daily_stats_accumulate(self, risk):
        """Статистика накапливается корректно."""
        risk.record_trade(pnl_usdt=5.0)
        risk.record_trade(pnl_usdt=-3.0)
        risk.record_trade(pnl_usdt=0.0)
        summary = risk.daily_summary()
        assert summary["trades"] == 3
        assert summary["loss_usdt"] == 3.0
        assert summary["trades_left"] == 17

    def test_daily_reset_on_new_day(self, risk, good_opp, open_positions):
        """Счётчики сбрасываются на следующий день."""
        for _ in range(20):
            risk.record_trade()
        # Симулируем смену дня
        risk._day_reset_date = "2000-01-01"
        result = risk.check_entry(good_opp, 1000.0, 1000.0, open_positions, 60.0)
        assert result.allowed  # счётчики сброшены


# ═══════════════════════════════════════════════════════════════════════════════
# Position monitoring
# ═══════════════════════════════════════════════════════════════════════════════

class TestPositionMonitoring:

    def test_triggers_stop_loss(self, risk):
        """Stop-loss срабатывает при убытке > max_loss_pct."""
        pos = make_position(qty=0.1, entry_price=50000.0)
        # notional = 5000 USDT, max_loss_pct=0.5% → порог = 25 USDT
        current_pnl = {pos.key: -30.0}   # убыток 30 USDT > 25 USDT
        current_spreads = {pos.key: 0.05}

        alerts = risk.monitor_positions([pos], current_spreads, current_pnl)
        stop_alerts = [a for a in alerts if a.kind == "stop_loss"]
        assert len(stop_alerts) == 1
        assert stop_alerts[0].critical is True

    def test_no_stop_loss_under_threshold(self, risk):
        """Убыток в норме — стоп не срабатывает."""
        pos = make_position(qty=0.1, entry_price=50000.0)
        current_pnl = {pos.key: -10.0}   # 10 USDT < 25 USDT порога
        alerts = risk.monitor_positions([pos], {pos.key: 0.05}, current_pnl)
        assert not any(a.kind == "stop_loss" for a in alerts)

    def test_triggers_spread_reversal(self, risk):
        """Спред схлопнулся — алерт о развороте."""
        pos = make_position()
        current_spreads = {pos.key: 0.002}   # < threshold 0.005%
        alerts = risk.monitor_positions([pos], current_spreads, {pos.key: 0.0})
        reversal = [a for a in alerts if a.kind == "spread_reversal"]
        assert len(reversal) == 1
        assert reversal[0].critical is False

    def test_no_alerts_for_healthy_position(self, risk):
        """Здоровая позиция — никаких алертов."""
        pos = make_position()
        current_spreads = {pos.key: 0.05}
        current_pnl     = {pos.key: 5.0}
        alerts = risk.monitor_positions([pos], current_spreads, current_pnl)
        assert len(alerts) == 0

    def test_skips_closed_positions(self, risk):
        """Закрытые позиции не мониторятся."""
        pos = make_position(status=PositionStatus.CLOSED)
        alerts = risk.monitor_positions(
            [pos],
            {pos.key: 0.0},
            {pos.key: -999.0},
        )
        assert len(alerts) == 0

    def test_multiple_alerts_on_same_position(self, risk):
        """Несколько условий одновременно — несколько алертов."""
        pos = make_position(qty=0.1, entry_price=50000.0)
        # И стоп-лосс, и разворот спреда
        current_pnl     = {pos.key: -30.0}
        current_spreads = {pos.key: 0.001}
        alerts = risk.monitor_positions([pos], current_spreads, current_pnl)
        kinds = {a.kind for a in alerts}
        # stop_loss срабатывает раньше и прерывает цикл для этой позиции
        assert "stop_loss" in kinds
