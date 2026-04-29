"""运行事件模型与发布器。"""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Event:
    """批处理系统内部流转的标准事件对象。"""

    type: str
    payload: dict
    ts: float = field(default_factory=time.time)


class InMemoryEventPublisher:
    """内存事件发布器（线程安全）。"""

    def __init__(self) -> None:
        """初始化线程安全的事件缓冲与订阅表。"""

        self._lock = threading.Lock()
        self._events: list[Event] = []
        self._subscribers: dict[str, list[Callable[[Event], None]]] = {}

    def publish(self, event: Event) -> None:
        """发布事件并同步通知对应类型的订阅者。"""

        with self._lock:
            self._events.append(event)
            callbacks = list(self._subscribers.get(event.type, []))
        for cb in callbacks:
            try:
                cb(event)
            except Exception:
                continue

    def subscribe(self, event_type: str, callback: Callable[[Event], None]) -> None:
        """订阅指定事件类型。"""

        with self._lock:
            self._subscribers.setdefault(event_type, []).append(callback)

    def snapshot(self) -> list[Event]:
        """返回当前已记录事件的快照副本。"""

        with self._lock:
            return list(self._events)


class QueueEventPublisher:
    """队列事件发布器（用于 GUI 线程间通信）。"""

    def __init__(self, target_queue: queue.Queue[Event]):
        """绑定目标队列，供后台线程投递事件。"""

        self._queue = target_queue

    def publish(self, event: Event) -> None:
        """将事件无阻塞写入目标队列。"""

        self._queue.put_nowait(event)
