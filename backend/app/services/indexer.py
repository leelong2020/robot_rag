"""后台索引重建任务。"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def progress_message(progress: Mapping[str, Any]) -> str:
    stage = progress.get("stage")
    if stage == "scan":
        return (
            f"已扫描 {progress.get('files', 0)} 个文件，"
            f"共 {progress.get('chunks', 0)} 个片段"
        )
    if stage == "embed":
        return (
            f"正在向量化 {progress.get('done', 0)}/"
            f"{progress.get('total', 0)} 个片段"
        )
    if stage == "done":
        return (
            f"索引已更新：{progress.get('files', 0)} 个文件，"
            f"{progress.get('chunks', 0)} 个片段"
        )
    return "正在准备重建索引…"


class IndexTask:
    """单个服务实例内的后台索引重建任务。

    ``build_index`` 是阻塞调用，放在守护线程中执行；HTTP 请求只读取
    ``snapshot()``，不会阻塞问答。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._queued = False
        self.state = "idle"
        self.progress: Dict[str, Any] = {}
        self.message = ""
        self.error = ""
        self.started_at: Optional[str] = None
        self.finished_at: Optional[str] = None

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "state": self.state,
                "progress": dict(self.progress),
                "message": self.message,
                "error": self.error,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "queued": self._queued,
            }

    def start(
        self,
        rag_module: Any,
        *,
        queue_if_running: bool = False,
        full: bool = False,
    ) -> bool:
        with self._lock:
            if self.state == "running":
                if queue_if_running:
                    self._queued = True
                return False
            self.state = "running"
            self._queued = False
            self.progress = {"stage": "queued", "full": bool(full)}
            self.message = progress_message(self.progress)
            self.error = ""
            self.started_at = iso_now()
            self.finished_at = None
            thread = threading.Thread(
                target=self._run,
                args=(rag_module, bool(full)),
                name="rag-index-rebuild",
                daemon=True,
            )
            self._thread = thread

        thread.start()
        return True

    def request(self, rag_module: Any, *, full: bool = False) -> Dict[str, Any]:
        """内容变更后请求重建；已有任务时排队，避免修改漏建索引。"""
        started = self.start(
            rag_module, queue_if_running=True, full=full
        )
        payload = self.snapshot()
        if not started and payload["state"] == "running":
            payload["message"] = "修改已保存，将在当前重建完成后自动再次重建"
        return payload

    def _run(self, rag_module: Any, full: bool = False) -> None:
        def report(payload: Mapping[str, Any]) -> None:
            with self._lock:
                self.progress = dict(payload)
                self.message = progress_message(payload)

        error = ""
        try:
            if full:
                rag_module.build_index(progress=report, full=True)
            else:
                rag_module.build_index(progress=report)
        except SystemExit as exc:
            error = str(exc) or "重建索引失败。"
        except Exception as exc:  # 后台线程不能把异常抛给 HTTP 客户端
            error = f"重建索引失败：{exc}"

        rerun = False
        with self._lock:
            self.finished_at = iso_now()
            if error:
                self.state = "error"
                self.error = error
                self.message = "重建索引失败"
                self._queued = False
            elif self._queued:
                # 修改发生在本次扫描期间：保持 running，立刻再构建一次。
                self._queued = False
                self.progress = {"stage": "queued"}
                self.message = "修改已保存，正在重新扫描知识库…"
                self.started_at = iso_now()
                self.finished_at = None
                rerun = True
            else:
                self.state = "done"
                self.error = ""

        if rerun:
            thread = threading.Thread(
                target=self._run,
                args=(rag_module,),
                name="rag-index-rebuild",
                daemon=True,
            )
            with self._lock:
                self._thread = thread
            thread.start()
