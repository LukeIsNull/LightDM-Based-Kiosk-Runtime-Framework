"""SSE 连接管理。

每个 Client 一条长连接，broker 只做"事件 → 订阅者队列"的扇出，
不参与业务逻辑。队列满时丢弃最旧事件，避免慢客户端拖垮 Server。
"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Dict, List, Optional

from ..shared.protocol import sse_frame

LOG = logging.getLogger("kiosk.server.sse")


class Subscriber:
    def __init__(self, client_id: str, maxsize: int = 200) -> None:
        self.client_id = client_id
        self.queue: "queue.Queue[bytes]" = queue.Queue(maxsize=maxsize)
        self.created = 0

    def push(self, frame: bytes) -> None:
        try:
            self.queue.put_nowait(frame)
        except queue.Full:
            try:
                self.queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.queue.put_nowait(frame)
            except queue.Full:
                pass


class SSEBroker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: Dict[str, List[Subscriber]] = {}

    def subscribe(self, client_id: str) -> Subscriber:
        subscriber = Subscriber(client_id)
        with self._lock:
            self._subs.setdefault(client_id, []).append(subscriber)
        LOG.info("SSE 订阅: %s（当前 %d 个连接）", client_id, self.count())
        return subscriber

    def unsubscribe(self, subscriber: Subscriber) -> None:
        with self._lock:
            items = self._subs.get(subscriber.client_id, [])
            if subscriber in items:
                items.remove(subscriber)
            if not items:
                self._subs.pop(subscriber.client_id, None)
        LOG.info("SSE 退订: %s（当前 %d 个连接）", subscriber.client_id, self.count())

    def publish(self, event: str, data, client_id: Optional[str] = None) -> int:
        frame = sse_frame(event, data)
        with self._lock:
            if client_id is not None:
                targets = list(self._subs.get(client_id, []))
            else:
                targets = [sub for items in self._subs.values() for sub in items]
        for subscriber in targets:
            subscriber.push(frame)
        return len(targets)

    def online_clients(self) -> List[str]:
        with self._lock:
            return sorted(self._subs.keys())

    def count(self) -> int:
        with self._lock:
            return sum(len(items) for items in self._subs.values())
