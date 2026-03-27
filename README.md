# Funding Rate Monitor

Асинхронный модуль мониторинга funding rate для **Bybit, OKX, BingX, Bitget**.
Первый компонент арбитражного бота.

## Установка

```bash
pip install -r requirements.txt
```

## Запуск

```bash
# Однократный снимок
python funding_monitor.py

# Показать матрицу ставок по биржам
python funding_monitor.py --table

# Непрерывный мониторинг (обновление каждые 60 сек)
python funding_monitor.py --watch

# Настроить порог спреда (0.05% = 0.0005)
python funding_monitor.py --threshold 0.0005

# Сохранить в JSON
python funding_monitor.py --export

# Все флаги
python funding_monitor.py --watch --threshold 0.0002 --top 20 --interval 30 --export
```

## Архитектура

```
funding_monitor.py
│
├── FundingRate          # dataclass: нормализованная запись
├── ArbitrageOpportunity # dataclass: спред между двумя биржами
│
├── collect_bybit()      # GET /v5/market/tickers (все linear)
├── collect_okx()        # GET /public/instruments + /public/funding-rate
├── collect_bingx()      # GET /openApi/swap/v2/quote/premiumIndex
├── collect_bitget()     # GET /api/v2/mix/market/tickers (USDT + USDC)
│
├── collect_all()        # параллельный запуск всех коллекторов
├── detect_arbitrage()   # поиск спредов > threshold
├── build_rate_matrix()  # symbol → {exchange → rate}
│
└── export_json()        # сохранение снимка
```

## Формат FundingRate

| Поле | Тип | Описание |
|------|-----|---------|
| `exchange` | str | "Bybit" / "OKX" / "BingX" / "Bitget" |
| `symbol` | str | нормализованный тикер "BTC/USDT" |
| `rate` | float | десятичная ставка (0.0001 = 0.01%) |
| `next_funding_ts` | int | unix ms до следующей выплаты |
| `interval_hours` | int | период выплаты (обычно 8h) |
| `mark_price` | float | марк-цена на момент снимка |
| `rate_pct` | str | строка "0.0100%" |
| `annualized_pct` | float | годовая ставка |

## Следующие модули

- **`position_manager.py`** — открытие/закрытие хеджированных позиций (long + short)
- **`risk_manager.py`** — контроль капитала, стоп-лосс по спреду
- **`notifier.py`** — алерты в Telegram при появлении новых возможностей
- **`storage.py`** — SQLite история ставок для анализа

## API эндпоинты (без ключей)

| Биржа | Эндпоинт | Лимит |
|-------|---------|-------|
| Bybit | `api.bybit.com/v5/market/tickers` | 120 req/min |
| OKX | `okx.com/api/v5/public/funding-rate` | 20 req/2s per symbol |
| BingX | `open-api.bingx.com/openApi/swap/v2/quote/premiumIndex` | публичный |
| Bitget | `api.bitget.com/api/v2/mix/market/tickers` | 20 req/s |
