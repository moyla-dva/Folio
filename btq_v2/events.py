from __future__ import annotations

import asyncio
import json
import time
from typing import Any


class EventBus:
    """Async pub/sub event bus for SSE real-time updates."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._version = 0

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    def publish(self, event_type: str, payload: dict[str, Any] | None = None) -> None:
        self._version += 1
        event = {
            "type": event_type,
            "version": self._version,
            "timestamp": round(time.time(), 3),
            "payload": payload or {},
        }
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                try:
                    queue.get_nowait()
                    queue.put_nowait(event)
                except asyncio.QueueEmpty:
                    pass

    @staticmethod
    def format_sse(event: dict[str, Any]) -> str:
        event_type = str(event.get("type") or "message")
        event_id = str(event.get("version") or "")
        data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
        return f"id: {event_id}\nevent: {event_type}\ndata: {data}\n\n"
