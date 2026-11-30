"""مدير مآخذ الغرف.

القاموس في الذاكرة يكفي لعملية Uvicorn واحدة. عند تشغيل أكثر من عامل
لن تصل الرسالة إلى مشترك على عامل آخر؛ ذلك قرار مؤجل إلى وسيط مشترك
وليس سلوكاً صامتاً ندّعي أنه موزّع.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict

from fastapi import WebSocket


class ChatConnectionManager:
    def __init__(self) -> None:
        self._rooms: dict[str, set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def connect(self, room_id: str, websocket: WebSocket) -> None:
        await websocket.accept()
        async with self._lock:
            self._rooms[room_id].add(websocket)

    async def disconnect(self, room_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            peers = self._rooms.get(room_id)
            if not peers:
                return
            peers.discard(websocket)
            if not peers:
                self._rooms.pop(room_id, None)

    async def broadcast(self, room_id: str, payload: dict) -> None:
        async with self._lock:
            peers = list(self._rooms.get(room_id, ()))
        stale: list[WebSocket] = []
        for websocket in peers:
            try:
                await websocket.send_json(payload)
            except Exception:
                stale.append(websocket)
        for websocket in stale:
            await self.disconnect(room_id, websocket)


manager = ChatConnectionManager()
