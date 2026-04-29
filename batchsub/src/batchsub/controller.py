"""批处理运行控制器。"""

from __future__ import annotations

import threading
from typing import Callable


class BatchController:
    """批处理控制器。

    负责在多线程流水线中协调暂停、恢复和停止信号，并向外部
    观察者广播状态变化。
    """

    def __init__(self) -> None:
        """初始化控制器状态。"""

        self._lock = threading.Lock()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._stopped = False
        self._callbacks: list[Callable[[str], None]] = []

    def pause(self) -> None:
        """请求暂停后续调度与 worker 前进。"""

        with self._lock:
            if self._stopped:
                return
            self._pause_event.clear()
            self._notify_locked("paused")

    def resume(self) -> None:
        """恢复被暂停的调度与 worker。"""

        with self._lock:
            if self._stopped:
                return
            self._pause_event.set()
            self._notify_locked("running")

    def stop(self) -> None:
        """停止整个批处理，并唤醒所有等待中的线程。"""

        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            # 唤醒所有 wait_if_paused 阻塞线程
            self._pause_event.set()
            self._notify_locked("stopped")

    def can_dispatch(self) -> bool:
        """判断当前是否允许继续分发新任务。"""

        return self._pause_event.is_set() and not self._stopped

    def is_paused(self) -> bool:
        """判断当前是否处于暂停状态。"""

        return (not self._pause_event.is_set()) and (not self._stopped)

    def is_stopped(self) -> bool:
        """判断控制器是否已进入终止状态。"""

        return self._stopped

    def wait_if_paused(self, timeout: float = 0.2) -> None:
        """在暂停期间阻塞当前线程，直到恢复或超时。"""

        self._pause_event.wait(timeout=timeout)

    def on_state_change(self, callback: Callable[[str], None]) -> None:
        """注册状态变化回调。"""

        with self._lock:
            self._callbacks.append(callback)

    def _notify_locked(self, state: str) -> None:
        """在持锁状态下向所有回调广播状态变化。"""

        callbacks = list(self._callbacks)
        for cb in callbacks:
            try:
                cb(state)
            except Exception:
                continue
