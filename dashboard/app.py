"""
dashboard/app.py — FastAPI бэкенд дашборда.

Запуск:
    pip install fastapi uvicorn python-dotenv
    uvicorn dashboard.app:app --host 0.0.0.0 --port 8000 --reload

Эндпоинты:
    GET  /              → index.html
    GET  /api/snapshot  → текущие ставки + возможности (JSON)
    GET  /api/positions → открытые позиции + P&L
    GET  /api/pnl/daily → дневной отчёт
    GET  /api/pnl/session → отчёт сессии
    GET  /api/risk      → дневная сводка риск-менеджера
    WS   /ws            → WebSocket стрим (push каждые poll_interval секунд)

Архитектура:
    app.py не импортирует executor напрямую — получает данные
    через shared state который обновляет monitor.py.
    Это позволяет запускать дашборд отдельно от торгового бота.
"""

import asyncio
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# Добавляем корень проекта в sys.path чтобы импортировать модули бота
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from config import CONFIG
from detector import ArbitrageDetector
from execution.pnl import PnLTracker
from execution.risk import RiskManager
from monitor import fetch_all, load_symbols

logger = logging.getLogger(__name__)

app = FastAPI(title="FundArb Dashboard", docs_url=None, redoc_url=None)

# ── Shared state (обновляется фоновой задачей) ────────────────────────────────

class AppState:
    def __init__(self):
        self.by_symbol:    dict = {}
        self.opportunities: list = []
        self.positions:    list = []
        self.last_updated: Optional[datetime] = None
        self.symbols:      list = []
        self._lock = asyncio.Lock()

    async def refresh(self):
        async with self._lock:
            self.by_symbol = await fetch_all(self.symbols)
            detector = ArbitrageDetector(min_spread_pct=CONFIG.min_spread_pct)
            self.opportunities = detector.find_opportunities(self.by_symbol)
            self.last_updated = datetime.now(timezone.utc)

    def snapshot_json(self) -> dict:
        """Сериализация в формат понятный index.html."""
        rates = {}
        for sym, ex_map in self.by_symbol.items():
            rates[sym] = {
                ex: fr.rate
                for ex, fr in ex_map.items()
            }

        opps = []
        for opp in self.opportunities:
            # Время до следующего funding
            now = datetime.now(timezone.utc)
            h = now.hour
            next_h = next(x for x in (0, 8, 16, 24) if x > h) % 24
            mins = (next_h - h) * 60 - now.minute
            next_funding = f"{mins}m" if mins < 60 else f"{mins//60}h {mins%60}m"

            opps.append({
                "sym":       opp.symbol,
                "longEx":    opp.long_exchange,
                "shortEx":   opp.short_exchange,
                "longRate":  opp.long_rate,
                "shortRate": opp.short_rate,
                "spread":    opp.spread,
                "nextFunding": next_funding,
            })

        return {
            "rates":         rates,
            "opportunities": opps,
            "last_updated":  self.last_updated.isoformat() if self.last_updated else None,
            "symbols_count": len(self.by_symbol),
            "opps_count":    len(self.opportunities),
            "best_spread":   opps[0]["spread"] if opps else 0,
        }


state = AppState()
risk  = RiskManager()
pnl   = PnLTracker()

# Реестр подключённых WebSocket клиентов
_ws_clients: set[WebSocket] = set()


# ── Фоновая задача обновления ─────────────────────────────────────────────────

async def background_refresh():
    """Обновляет ставки каждые poll_interval_sec и пушит в WebSocket."""
    state.symbols = load_symbols()
    logger.info(f"[app] Background refresh started. Symbols: {len(state.symbols)}")

    while True:
        try:
            await state.refresh()
            logger.info(
                f"[app] Refreshed: {len(state.by_symbol)} symbols, "
                f"{len(state.opportunities)} opportunities"
            )

            # Push всем подключённым клиентам
            if _ws_clients:
                payload = json.dumps({
                    "type": "snapshot",
                    "data": state.snapshot_json(),
                })
                dead = set()
                for ws in _ws_clients:
                    try:
                        await ws.send_text(payload)
                    except Exception:
                        dead.add(ws)
                _ws_clients -= dead

        except Exception as e:
            logger.error(f"[app] Refresh error: {e}")

        await asyncio.sleep(CONFIG.poll_interval_sec)


@app.on_event("startup")
async def startup():
    asyncio.create_task(background_refresh())


# ── HTTP endpoints ─────────────────────────────────────────────────────────────

@app.get("/")
async def index():
    html_path = Path(__file__).parent / "index.html"
    return FileResponse(html_path)


@app.get("/api/snapshot")
async def api_snapshot():
    """Текущие ставки и арбитражные возможности."""
    if not state.last_updated:
        return JSONResponse({"error": "not ready yet"}, status_code=503)
    return JSONResponse(state.snapshot_json())


@app.get("/api/positions")
async def api_positions():
    """Открытые позиции с unrealized P&L."""
    positions_data = []
    for pos in state.positions:
        unrealized = pnl.unrealized_pnl(pos, current_price=0)  # цена из state
        positions_data.append({
            "key":            pos.key,
            "symbol":         pos.symbol,
            "long_exchange":  pos.long_exchange,
            "short_exchange": pos.short_exchange,
            "qty":            pos.qty,
            "notional_usdt":  pos.notional_usdt,
            "entry_spread":   pos.entry_spread,
            "status":         pos.status.value,
            "opened_at":      pos.opened_at.isoformat(),
            "duration_min":   round(pos.duration_minutes, 1),
            "unrealized":     unrealized,
        })
    return JSONResponse({"positions": positions_data, "count": len(positions_data)})


@app.get("/api/pnl/daily")
async def api_pnl_daily():
    """Дневной P&L отчёт."""
    stats = pnl.daily_report()
    return JSONResponse({
        "date":             stats.date,
        "closed_positions": stats.closed_positions,
        "total_pnl":        stats.total_pnl,
        "trading_pnl":      stats.trading_pnl,
        "funding_pnl":      stats.funding_pnl,
        "fee_pnl":          stats.fee_pnl,
        "win_rate":         stats.win_rate,
        "avg_pnl":          stats.avg_pnl,
        "winning_trades":   stats.winning_trades,
        "losing_trades":    stats.losing_trades,
        "total_notional":   stats.total_notional,
    })


@app.get("/api/pnl/session")
async def api_pnl_session():
    """Сводка всей сессии."""
    return JSONResponse(pnl.session_report())


@app.get("/api/risk")
async def api_risk():
    """Статус риск-менеджера."""
    return JSONResponse(risk.daily_summary())


@app.get("/api/health")
async def api_health():
    return JSONResponse({
        "status":       "ok",
        "last_updated": state.last_updated.isoformat() if state.last_updated else None,
        "ws_clients":   len(_ws_clients),
        "symbols":      len(state.symbols),
    })


# ── WebSocket ──────────────────────────────────────────────────────────────────

@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    """
    WebSocket соединение для real-time обновлений.

    Клиент подключается → получает текущий снапшот сразу →
    затем получает обновления каждые poll_interval_sec автоматически.

    Формат сообщений:
        { "type": "snapshot", "data": { rates, opportunities, ... } }
        { "type": "pong" }  ← ответ на ping
    """
    await websocket.accept()
    _ws_clients.add(websocket)
    client = websocket.client
    logger.info(f"[ws] Client connected: {client}")

    try:
        # Отправляем текущий снапшот сразу при подключении
        if state.last_updated:
            await websocket.send_text(json.dumps({
                "type": "snapshot",
                "data": state.snapshot_json(),
            }))
        else:
            await websocket.send_text(json.dumps({
                "type": "loading",
                "message": "Fetching initial data...",
            }))

        # Держим соединение, отвечаем на ping
        while True:
            try:
                msg = await asyncio.wait_for(websocket.receive_text(), timeout=30)
                if msg == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
            except asyncio.TimeoutError:
                # Keepalive — шлём пустой pong чтобы не закрылось
                await websocket.send_text(json.dumps({"type": "pong"}))

    except WebSocketDisconnect:
        logger.info(f"[ws] Client disconnected: {client}")
    except Exception as e:
        logger.error(f"[ws] Error for {client}: {e}")
    finally:
        _ws_clients.discard(websocket)
