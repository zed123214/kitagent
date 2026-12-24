from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runtime.core.task.model import Task, TaskStatus


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _read_record(path: Path, expected_id: int) -> tuple[dict[str, Any], Task]:
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        if not isinstance(data.get("status", "pending"), str):
            raise ValueError("expected a string status")
        task = Task.from_dict(data)
        if task.id != expected_id:
            raise ValueError(f"expected task ID {expected_id}, got {task.id}")
        return data, task
    except (ValueError, TypeError, KeyError, OverflowError) as exc:
        raise ValueError(f"invalid task record {path.name}: {exc}") from exc


class TaskManager:
    # 初始化：确保目录存在，扫描现有文件确定下一个 ID
    def __init__(self, tasks_dir: Path) -> None:
        self._dir = tasks_dir
        self._dir.mkdir(parents=True, exist_ok=True)
        self._next_id = self._max_id() + 1

    def _task_paths(self) -> Iterator[tuple[int, Path]]:
        """Recognize the full task filename before interpreting its numeric ID."""
        for path in self._dir.glob("task_*.json"):
            match = re.fullmatch(r"task_([0-9]+)\.json", path.name)
            if match is not None:
                yield int(match.group(1)), path

    # 扫描 task_<数字 ID>.json，返回最大 ID（无文件则返回 0）
    def _max_id(self) -> int:
        return max((task_id for task_id, _ in self._task_paths()), default=0)

    # 读取指定 ID 的任务文件
    def _load(self, task_id: int) -> Task:
        path = self._dir / f"task_{task_id}.json"
        if not path.exists():
            raise ValueError(f"task {task_id} not found")
        _, task = _read_record(path, task_id)
        return task

    # 将任务写入对应 JSON 文件
    def _save(self, task: Task) -> None:
        path = self._dir / f"task_{task.id}.json"
        path.write_text(json.dumps(task.to_dict(), indent=2, ensure_ascii=False))

    # 创建新任务，写入 JSON 文件，返回 Task
    def create(
        self,
        subject: str,
        description: str = "",
        blocked_by: list[int] | None = None,
    ) -> Task:
        for dep_id in blocked_by or []:
            if not (self._dir / f"task_{dep_id}.json").exists():
                raise ValueError(f"blocked_by task {dep_id} not found")
        now = _now()
        task = Task(
            id=self._next_id,
            subject=subject,
            description=description,
            status="pending",
            blocked_by=list(blocked_by or []),
            created_at=now,
            updated_at=now,
        )
        self._save(task)
        self._next_id += 1
        return task

    # 读取指定 ID 的任务
    def get(self, task_id: int) -> Task:
        return self._load(task_id)

    # 更新任务状态或依赖列表；status="completed" 时自动清理其他任务的 blocked_by
    def update(
        self,
        task_id: int,
        *,
        status: TaskStatus | None = None,
        add_blocked_by: list[int] | None = None,
        remove_blocked_by: list[int] | None = None,
    ) -> Task:
        task = self._load(task_id)
        for dep_id in add_blocked_by or []:
            if not (self._dir / f"task_{dep_id}.json").exists():
                raise ValueError(f"blocked_by task {dep_id} not found")
        if status is not None:
            if status not in ("pending", "in_progress", "completed"):
                raise ValueError(f"invalid status: {status!r}")
            task.status = status
            if status == "completed":
                self._clear_dependency(task_id)
        if add_blocked_by:
            task.blocked_by = list(set(task.blocked_by + add_blocked_by))
        if remove_blocked_by:
            task.blocked_by = [x for x in task.blocked_by if x not in remove_blocked_by]
        task.updated_at = _now()
        self._save(task)
        return task

    # 返回所有任务，按 ID 升序排列
    def list_all(self) -> list[Task]:
        tasks = []
        for task_id, path in sorted(self._task_paths()):
            try:
                _, task = _read_record(path, task_id)
            except ValueError:
                continue
            tasks.append(task)
        return tasks

    # 将 completed_id 从所有其他任务的 blocked_by 列表中移除
    def _clear_dependency(self, completed_id: int) -> None:
        for task_id, path in self._task_paths():
            try:
                data, task = _read_record(path, task_id)
            except ValueError:
                continue
            if completed_id in task.blocked_by:
                data["blocked_by"] = [x for x in task.blocked_by if x != completed_id]
                data["updated_at"] = _now()
                path.write_text(json.dumps(data, indent=2, ensure_ascii=False))

    # 格式化任务列表摘要，供 task_list 工具返回给 Agent
    def format_list(self) -> str:
        tasks = self.list_all()
        if not tasks:
            return "No tasks."
        marker = {"pending": "[ ]", "in_progress": "[>]", "completed": "[x]"}
        lines = []
        for t in tasks:
            blocked = f" (blocked by: {t.blocked_by})" if t.blocked_by else ""
            lines.append(f"{marker.get(t.status, '[?]')} #{t.id}: {t.subject}{blocked}")
        return "\n".join(lines)
