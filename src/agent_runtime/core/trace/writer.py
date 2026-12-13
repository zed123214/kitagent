from __future__ import annotations

import asyncio
from pathlib import Path

from agent_runtime.core.trace.record import TraceRecord


class TraceWriter:
    # 初始化 TraceWriter；写入目标文件路径在 start() 前不会创建
    def __init__(self, path: Path) -> None:
        self._path = path
        self._queue: asyncio.Queue[TraceRecord] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

    # 创建目录、启动后台 drain task
    async def start(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._task = asyncio.create_task(self._drain())

    async def stop(self) -> None:
        drain_task = self._task
        if drain_task is None:
            return

        # 写入任务失败时，队列里可能还有无人消费的记录。
        queue_drained = asyncio.create_task(self._queue.join())
        try:
            await asyncio.wait((queue_drained, drain_task), return_when=asyncio.FIRST_COMPLETED)
            if not drain_task.done():
                drain_task.cancel()
                await asyncio.wait((drain_task,))
            if not drain_task.cancelled():
                drain_task.result()
        finally:
            queue_drained.cancel()
            await asyncio.gather(queue_drained, return_exceptions=True)

    # 非阻塞地将 record 放入写入队列
    def emit(self, record: TraceRecord) -> None:
        self._queue.put_nowait(record)

    # 持续从队列读取 record 并追加写入文件
    async def _drain(self) -> None:
        with open(self._path, "a") as f:
            while True:
                record = await self._queue.get()
                try:
                    f.write(record.model_dump_json() + "\n")
                    f.flush()
                finally:
                    self._queue.task_done()
