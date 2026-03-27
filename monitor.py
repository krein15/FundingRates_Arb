"""
Funding Rate Monitor — главный оркестратор.

Запуск:
    python monitor.py              # бесконечный цикл
    python monitor.py --once       # один снапшот и выход
    python monitor.py --once --top 5
    python monitor.py --no-notify  # без Telegram
"""

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict, List

from collectors import REGISTRY
from config import CONFIG
from detector import ArbitrageDetector
from models import FundingRate
from notifier import TelegramNotifier
from storage import Storage

# ─── Logging ────────────────────────────────────────────────────────────────

def setup_logging():
    handlers = [logging.StreamHandler(sys.stdout)]
    if CONFIG.log_to_file:
        Path(CONFIG.log_file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(CONFIG.log_file, encoding="utf-8"))
    logging.basicConfig(
        level=getattr(logging, CONFIG.log_level),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )

logger = logging.getLogger("monitor")


# ─── Watchlist ───────────────────────────────────────────────────────────────

def load_symbols() -> List[str]:
    path = Path(__file__).parent / "watchlist.json"
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    symbols = []
    for tier in CONFIG.enabled_tiers:
        symbols.extend(data.get(tier, []))
    seen = set()
    result = []
    for s in symbols:
        if s not in seen:
            seen.add(s)
            result.append(s)
    logger.info(f"Watchlist loaded: {len(result)} symbols")
    return result


# ─── Core snapshot ──────────────────────────────────────────────────────────

async def fetch_all(symbols: List[str]) -> Dict[str, Dict[str, FundingRate]]:
    sem = asyncio.Semaphore(CONFIG.max_concurrent_requests)

    async def run_collector(name: str) -> List[FundingRate]:
        cls = REGISTRY[name]
        async with sem:
            async with cls(symbols, timeout=CONFIG.request_timeout_sec) as col:
                return await col.fetch_rates()

    tasks = {
        name: asyncio.create_task(run_collector(name))
        for name in CONFIG.enabled_exchanges
        if name in REGISTRY
    }

    by_symbol: Dict[str, Dict[str, FundingRate]] = {}
    for name, task in tasks.items():
        try:
            rates = await task
            for r in rates:
                by_symbol.setdefault(r.symbol, {})[r.exchange] = r
        except Exception as e:
            logger.error(f"Collector '{name}' failed: {e}")

    return by_symbol


def print_snapshot(by_symbol, opportunities, top_n: int):
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC")
    exchanges = CONFIG.enabled_exchanges

    print(f"\n{'═'*70}")
    print(f"  FUNDING RATE SNAPSHOT  {ts}")
    print(f"{'═'*70}")

    header = f"  {'SYMBOL':<8}" + "".join(f"  {ex.upper():>8}" for ex in exchanges)
    print(header)
    print("  " + "─" * (len(header) - 2))

    for symbol in sorted(by_symbol.keys()):
        row = f"  {symbol:<8}"
        ex_map = by_symbol[symbol]
        for ex in exchanges:
            fr = ex_map.get(ex)
            if fr:
                sign = "+" if fr.rate >= 0 else ""
                row += f"  {sign}{fr.rate:>7.4f}%"
            else:
                row += f"  {'—':>8}"
        print(row)

    print(f"\n  TOP ARBITRAGE OPPORTUNITIES (min spread: {CONFIG.min_spread_pct}%)")
    print("  " + "─" * 60)
    detector = ArbitrageDetector(min_spread_pct=CONFIG.min_spread_pct)
    print(detector.format_report(opportunities, top_n=top_n))
    print()


# ─── Entry points ────────────────────────────────────────────────────────────

async def run_once(top_n: int = 10):
    symbols = load_symbols()
    storage = Storage(CONFIG.db_file)
    detector = ArbitrageDetector(min_spread_pct=CONFIG.min_spread_pct)

    by_symbol = await fetch_all(symbols)

    all_rates = [r for ex_map in by_symbol.values() for r in ex_map.values()]
    storage.save_rates(all_rates)

    opportunities = detector.find_opportunities(by_symbol)
    print_snapshot(by_symbol, opportunities, top_n)

    storage.close()
    return by_symbol, opportunities


async def run_loop(top_n: int = 10, notify: bool = True):
    symbols = load_symbols()
    storage = Storage(CONFIG.db_file)
    detector = ArbitrageDetector(min_spread_pct=CONFIG.min_spread_pct)
    notifier = TelegramNotifier() if notify else None
    iteration = 0

    logger.info(
        f"Starting monitor loop. Interval: {CONFIG.poll_interval_sec}s | "
        f"Telegram: {'on' if notifier else 'off'}"
    )

    try:
        while True:
            iteration += 1
            logger.info(f"Iteration #{iteration}")

            by_symbol = await fetch_all(symbols)
            all_rates = [r for ex_map in by_symbol.values() for r in ex_map.values()]
            storage.save_rates(all_rates)

            opportunities = detector.find_opportunities(by_symbol)
            print_snapshot(by_symbol, opportunities, top_n)

            # Алерты: только при смене статуса (появление / исчезновение)
            if notifier:
                await notifier.process(opportunities)
                if notifier.active_count():
                    logger.info(
                        f"Active opportunities: {notifier.active_count()} — "
                        + ", ".join(notifier.active_summary())
                    )

            if iteration % 24 == 0:
                storage.cleanup_old(keep_days=CONFIG.history_days)

            await asyncio.sleep(CONFIG.poll_interval_sec)

    except KeyboardInterrupt:
        logger.info("Stopped by user.")
    finally:
        storage.close()


if __name__ == "__main__":
    setup_logging()

    parser = argparse.ArgumentParser(description="Funding Rate Monitor")
    parser.add_argument("--once",      action="store_true", help="Single snapshot and exit")
    parser.add_argument("--no-notify", action="store_true", help="Disable Telegram alerts")
    parser.add_argument("--top", type=int, default=CONFIG.top_opportunities)
    args = parser.parse_args()

    if args.once:
        asyncio.run(run_once(top_n=args.top))
    else:
        asyncio.run(run_loop(top_n=args.top, notify=not args.no_notify))
