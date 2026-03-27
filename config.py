from dataclasses import dataclass, field
from typing import List


@dataclass
class Config:
    # Arbitrage detection
    min_spread_pct: float = 0.01        # минимальный спред для сигнала (0.01 = 0.01%)
    top_opportunities: int = 10         # сколько топ-возможностей показывать

    # Polling
    poll_interval_sec: int = 60         # как часто обновлять ставки
    request_timeout_sec: int = 10       # таймаут HTTP-запросов
    max_concurrent_requests: int = 10   # параллельные запросы

    # Exchanges to use (можно отключить любую)
    enabled_exchanges: List[str] = field(default_factory=lambda: [
        "bybit", "okx", "gate", "bingx", "bitget"
    ])

    # Watchlist tiers to include
    enabled_tiers: List[str] = field(default_factory=lambda: [
        "tier1", "tier2", "custom"
    ])

    # Logging
    log_level: str = "INFO"
    log_to_file: bool = True
    log_file: str = "data/monitor.log"

    # Storage
    db_file: str = "data/funding_rates.db"
    history_days: int = 7               # сколько дней хранить историю


CONFIG = Config()
