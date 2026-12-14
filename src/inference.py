"""本地单进程推理闸门。

低算力机器上，Embedding、对话、OCR 和分类模型不应同时常驻、同时推理。
所有 Ollama 调用都经过这里，默认最多允许 1 个推理任务并发。

优先级：
  - 问答生成使用 high_priority，并在等待期间阻止新的导入/OCR 任务进入；
  - OCR、分类和向量化使用普通优先级。
  - pause_ingestion 为 true 时，只要问答正在运行或正在等待，新的普通任务
    会先等待，避免 OCR 批次把对话请求长期挤在后面。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator


class InferenceGate:
    """可配置并发度和问答优先级的推理信号量。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._condition = threading.Condition(self._lock)
        self._semaphore = threading.BoundedSemaphore(1)
        self._max_active = 1
        self._pause_ingestion = True
        self._chat_active = 0
        self._chat_pending = 0

    @property
    def max_active(self) -> int:
        with self._lock:
            return self._max_active

    def configure(
        self, max_active: int = 1, *, pause_ingestion: bool = True
    ) -> None:
        if max_active < 1:
            raise ValueError("max_active 必须大于 0。")
        with self._condition:
            self._max_active = max_active
            self._pause_ingestion = bool(pause_ingestion)
            self._semaphore = threading.BoundedSemaphore(max_active)
            self._condition.notify_all()

    @contextmanager
    def slot(self, *, high_priority: bool = False) -> Iterator[None]:
        """占用一个推理名额；等待期间不阻塞其他线程调度。"""
        if high_priority:
            with self._condition:
                self._chat_pending += 1
            self._semaphore.acquire()
            with self._condition:
                self._chat_pending -= 1
                self._chat_active += 1
        else:
            with self._condition:
                while self._pause_ingestion and (
                    self._chat_active > 0 or self._chat_pending > 0
                ):
                    self._condition.wait()
            self._semaphore.acquire()

        try:
            yield
        finally:
            self._semaphore.release()
            if high_priority:
                with self._condition:
                    self._chat_active = max(0, self._chat_active - 1)
                    self._condition.notify_all()


GATE = InferenceGate()


def configure(max_active: int = 1, *, pause_ingestion: bool = True) -> None:
    GATE.configure(max_active, pause_ingestion=pause_ingestion)


@contextmanager
def inference_slot(*, high_priority: bool = False) -> Iterator[None]:
    with GATE.slot(high_priority=high_priority):
        yield
