import asyncio
import json
import logging
from typing import Any

from fastapi import WebSocket

logger = logging.getLogger(__name__)

SEND_TIMEOUT_SECONDS = 1.0


class RealtimeEventBus:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._connections.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.discard(websocket)

    async def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Разносит событие всем подписчикам параллельно и без ожидания зависших.

        publish стоит в рабочем цикле воркера: последовательный await по клиентам
        означал бы, что одна вкладка панели, переставшая читать, тормозит агента.
        """
        if not self._connections: return
        msg = json.dumps({"type": event_type, "data": payload}, ensure_ascii=False)
        targets = list(self._connections)
        results = await asyncio.gather(*(self._deliver(ws, msg) for ws in targets), return_exceptions=True)
        for ws, delivered in zip(targets, results):
            if delivered is not True:
                self._connections.discard(ws)

    @staticmethod
    async def _deliver(websocket: WebSocket, message: str) -> bool:
        try:
            await asyncio.wait_for(websocket.send_text(message), timeout=SEND_TIMEOUT_SECONDS)
        except Exception as exc:  # закрытый сокет и timeout здесь одинаково полезны: клиент ушёл
            logger.debug("[WS] подписчик убран из шины: %s", type(exc).__name__)
            return False
        return True


event_bus = RealtimeEventBus()
