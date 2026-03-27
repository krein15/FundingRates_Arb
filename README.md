# FundArb — Funding Rate Arbitrage Bot

Дельта-нейтральный арбитражный бот на funding rate для **Bybit · OKX · Gate.io · BingX · Bitget**.

Мониторит ставки финансирования по 18 символам, обнаруживает расхождения между биржами,
уведомляет в Telegram и исполняет хедж-пары ордеров с контролем рисков.

---

## Структура проекта

```
funding_bot/
│
├── monitor.py              # точка входа — оркестратор poll-цикла
├── detector.py             # поиск арбитражных возможностей
├── storage.py              # SQLite история ставок
├── notifier.py             # Telegram-алерты (edge detection)
├── models.py               # FundingRate, ArbitrageOpportunity
├── config.py               # все настройки в одном месте
├── watchlist.json          # список символов: tier1 / tier2 / custom
│
├── collectors/             # по одному классу на биржу
│   ├── base.py             # BaseCollector — абстракция
│   ├── bybit.py
│   ├── okx.py
│   ├── gate.py
│   ├── bingx.py
│   ├── bitget.py
│   └── __init__.py         # REGISTRY = {"bybit": BybitCollector, ...}
│
├── execution/              # слой исполнения сделок
│   ├── models.py           # Order, Position, LegResult
│   ├── predictor.py        # OrderTypePredictor + RuleBasedPredictor (ML-hook)
│   ├── gateway.py          # HTTP-шлюзы к биржам (stub → real)
│   ├── executor.py         # Executor — открытие/закрытие позиций
│   ├── risk.py             # RiskManager — проверки перед входом
│   ├── pnl.py              # PnLTracker — учёт P&L и funding payments
│   └── __init__.py
│
├── dashboard/
│   ├── app.py              # FastAPI + WebSocket бэкенд
│   └── index.html          # терминальный UI — таблица ставок + арбитраж
│
├── tests/
│   ├── conftest.py         # фикстуры и фабрики
│   ├── test_risk.py        # 35 тестов RiskManager
│   └── test_detector.py    # 23 теста ArbitrageDetector
│
├── conftest.py             # sys.path для pytest
├── pytest.ini
├── requirements.txt
├── .env.example
├── .gitignore
├── update.bat              # git add → commit → push одной командой
└── data/                   # создаётся автоматически, в .gitignore
    ├── funding_rates.db
    └── monitor.log
```

---

## Быстрый старт

```bash
# 1. Зависимости
pip install aiohttp pytest

# 2. Конфигурация
cp .env.example .env
# заполни TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID

# 3. Запуск монитора
python monitor.py              # бесконечный цикл, обновление каждые 60 сек
python monitor.py --once       # один снапшот и выход
python monitor.py --once --top 5
python monitor.py --no-notify  # без Telegram

# 4. Дашборд
pip install fastapi uvicorn
uvicorn dashboard.app:app --host 0.0.0.0 --port 8000
# открыть http://localhost:8000
```

---

## Конфигурация

Все параметры в `config.py`:

| Параметр | По умолчанию | Описание |
|---|---|---|
| `min_spread_pct` | `0.01` | Минимальный спред для сигнала (%) |
| `poll_interval_sec` | `60` | Интервал обновления ставок |
| `enabled_exchanges` | все 5 | Список активных бирж |
| `enabled_tiers` | tier1+tier2 | Тиры из watchlist.json |
| `history_days` | `7` | Хранение истории в SQLite |

Риск-параметры в `execution/risk.py` → `RiskConfig`:

| Параметр | По умолчанию | Описание |
|---|---|---|
| `position_pct` | `0.05` | Размер позиции (5% от баланса) |
| `max_open_positions` | `5` | Максимум одновременных позиций |
| `max_loss_pct` | `0.5` | Stop-loss (% от notional) |
| `max_daily_loss_usdt` | `100` | Стоп-день |
| `min_minutes_to_funding` | `5` | Не входить ближе N мин до funding |

---

## Watchlist

Символы разбиты по тирам в `watchlist.json`:

```json
{
  "tier1": ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "ADA", "AVAX", "LTC", "LINK"],
  "tier2": ["OP", "ARB", "SUI", "TON", "NEAR", "WIF", "PEPE", "TRX"],
  "custom": []
}
```

Добавить монету — одна строка в `"custom"`, перезапуск не нужен.

---

## Telegram-алерты

Бот шлёт два типа сообщений:

**Открытие возможности:**
```
🟢 Арбитраж открылся

Пара: #SOL
Спред: +0.0312%  (34.2% годовых)

📗 LONG на BYBIT  →  ставка -0.0050%
📕 SHORT на OKX   →  ставка +0.0262%

⏱ Следующий funding: ~47 мин (в 08:00 UTC)
```

**Закрытие возможности:**
```
🔴 Арбитраж закрылся

Пара: #SOL  (BYBIT / OKX)
Открыта была: 94 мин
Причина: спред упал ниже порога
```

Повторные алерты по той же паре не отправляются — только при смене статуса.

---

## Тесты

```bash
pytest               # все 58 тестов
pytest tests/test_risk.py -v
pytest tests/test_detector.py -v
pytest -k "balance"  # фильтр по имени
```

Покрыты:
- `RiskManager` — 35 тестов: все блокирующие условия, граничные значения, дневные лимиты, мониторинг позиций
- `ArbitrageDetector` — 23 теста: расчёт спреда, направление long/short, фильтрация, сортировка

---

## Переход на реальную торговлю

Сейчас `Executor` работает в `dry_run=True` — логирует но не торгует.

Чеклист перед боевым запуском:

- [ ] Заполнить API-ключи в `.env` (шаблон в `.env.example`)
- [ ] Раскомментировать `place_order()` в `execution/gateway.py`
- [ ] Протестировать на testnet (поменять `BASE` url в gateway)
- [ ] Установить `Executor(dry_run=False)` в `monitor.py`
- [ ] Проверить `RiskConfig` под свой капитал
- [ ] Убедиться что Telegram-бот получает уведомления

---

## Добавление новой биржи

1. Создать `collectors/newexchange.py`, наследоваться от `BaseCollector`
2. Реализовать `fetch_rates()`
3. Добавить в `collectors/__init__.py` в `REGISTRY`
4. Добавить в `execution/gateway.py` класс-наследник `ExchangeGateway`
5. Добавить в `GATEWAY_REGISTRY`
6. Прописать в `config.py` → `enabled_exchanges`

---

## ML-интеграция

`execution/predictor.py` содержит `OrderTypePredictor` Protocol.
Сейчас используется `RuleBasedPredictor` (детерминированные правила).

Подключить ML-модель — реализовать протокол и передать в `Executor`:

```python
class XGBPredictor:
    def predict(self, ctx: PredictionContext) -> Prediction:
        features = ctx.to_feature_vector()
        prob = self.model.predict_proba([features])[0][1]
        return Prediction(
            long_type  = OrderType.MARKET if prob > 0.65 else OrderType.LIMIT,
            short_type = OrderType.LIMIT  if prob > 0.65 else OrderType.MARKET,
            confidence = prob,
        )

executor = Executor(predictor=XGBPredictor())
```

`PredictionContext.to_feature_vector()` уже сериализует контекст в числовой вектор.

---

## Зависимости

```
aiohttp>=3.9.0   # коллекторы и gateway
fastapi          # дашборд
uvicorn          # ASGI сервер
pytest           # тесты
python-dotenv    # .env файл
```
