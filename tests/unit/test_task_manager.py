from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_runtime.core.task.manager import TaskManager
from agent_runtime.core.task.model import TaskStatus
from agent_runtime.core.tools.builtin.task_update import TaskUpdateTool


# 功能：验证 create 写入 JSON 文件并返回正确的 Task 对象
# 设计：用 tmp_path 隔离文件系统，断言文件存在且字段值正确
def test_create_writes_file(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    task = mgr.create("do something")
    assert task.id == 1
    assert task.subject == "do something"
    assert task.status == "pending"
    assert (tmp_path / "task_1.json").exists()


# 功能：验证多次 create 的 ID 递增
# 设计：连续创建两个任务，断言 ID 分别为 1 和 2
def test_create_increments_id(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    t1 = mgr.create("first")
    t2 = mgr.create("second")
    assert t1.id == 1
    assert t2.id == 2


# 功能：验证 create 传入不存在的 blocked_by 抛出 ValueError
# 设计：blocked_by=[99] 引用不存在的任务，预期 ValueError
def test_create_invalid_blocked_by_raises(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    with pytest.raises(ValueError, match="not found"):
        mgr.create("dependent", blocked_by=[99])


# 功能：验证 get 返回正确的 Task
# 设计：create 后立即 get，断言 subject 一致
def test_get_returns_task(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("hello")
    task = mgr.get(1)
    assert task.subject == "hello"


# 功能：验证 get 不存在的 ID 抛出 ValueError
# 设计：不创建任何任务，直接 get(999)，预期 ValueError
def test_get_nonexistent_raises(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    with pytest.raises(ValueError):
        mgr.get(999)


# 功能：验证 update 修改 status 并写回文件
# 设计：create 后 update status="in_progress"，重新 get 断言状态已变更
def test_update_status(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("work")
    mgr.update(1, status="in_progress")
    assert mgr.get(1).status == "in_progress"


# 功能：验证 update status="completed" 会从其他任务的 blocked_by 中清除该 ID
# 设计：创建任务 1，再创建被 1 阻塞的任务 2，完成任务 1 后断言任务 2 的 blocked_by 为空
def test_update_completed_clears_dependency(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("step 1")
    mgr.create("step 2", blocked_by=[1])
    mgr.update(1, status="completed")
    assert mgr.get(2).blocked_by == []


# 功能：验证 update add_blocked_by 正确追加依赖
# 设计：先创建两个任务，再为任务 2 追加对任务 1 的依赖
def test_update_add_blocked_by(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("a")
    mgr.create("b")
    mgr.update(2, add_blocked_by=[1])
    assert 1 in mgr.get(2).blocked_by


@pytest.mark.parametrize("status", [None, "in_progress", "completed"])
@pytest.mark.parametrize("dependencies", [[99], [3, 99]])
def test_update_rejects_missing_dependencies_before_changing_any_task(
    tmp_path: Path, status: TaskStatus | None, dependencies: list[int]
) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("prerequisite")
    mgr.create("dependent", blocked_by=[1])
    mgr.create("other prerequisite")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    with pytest.raises(ValueError, match="blocked_by task 99 not found"):
        mgr.update(1, status=status, add_blocked_by=dependencies)

    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


async def test_task_update_tool_returns_error_for_missing_dependency(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("work")
    tool = TaskUpdateTool(mgr)

    result = await tool.invoke({"task_id": 1, "add_blocked_by": [99]})

    assert result.is_error
    assert result.error_type == "runtime_error"
    assert result.content == "blocked_by task 99 not found"
    assert mgr.get(1).blocked_by == []


# 功能：验证 update remove_blocked_by 正确移除依赖
# 设计：创建带依赖的任务，再移除依赖，断言 blocked_by 为空
def test_update_remove_blocked_by(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("a")
    mgr.create("b", blocked_by=[1])
    mgr.update(2, remove_blocked_by=[1])
    assert mgr.get(2).blocked_by == []


# 功能：验证 list_all 返回所有任务，按 ID 升序排列
# 设计：创建三个任务后 list_all，断言数量为 3 且 ID 顺序正确
def test_list_all_ordered(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("x")
    mgr.create("y")
    mgr.create("z")
    tasks = mgr.list_all()
    assert len(tasks) == 3
    assert [t.id for t in tasks] == [1, 2, 3]


# 功能：验证 format_list 输出包含状态标记和任务名
# 设计：创建两个任务并更新其中一个，检查 format_list 字符串内容
def test_format_list_content(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("alpha")
    mgr.create("beta")
    mgr.update(1, status="completed")
    result = mgr.format_list()
    assert "[x]" in result
    assert "alpha" in result
    assert "beta" in result


# 功能：验证 TaskManager 重新实例化时能从现有文件恢复 next_id
# 设计：第一个 mgr 创建 2 个任务，第二个 mgr 读取同目录，新任务 ID 应为 3
def test_manager_resumes_id_from_existing_files(tmp_path: Path) -> None:
    mgr1 = TaskManager(tmp_path)
    mgr1.create("first")
    mgr1.create("second")

    mgr2 = TaskManager(tmp_path)
    task = mgr2.create("third")
    assert task.id == 3


@pytest.mark.parametrize(
    "filename", ["task_notes.json", "task_99_backup.json", "task_².json", "task_.json"]
)
@pytest.mark.parametrize("operation", ["resume", "list", "complete"])
def test_task_scans_ignore_non_task_filenames(
    tmp_path: Path, filename: str, operation: str
) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("prerequisite")
    dependent = mgr.create("dependent", blocked_by=[1])
    backup = dependent.to_dict()
    backup["id"] = 99
    extra = tmp_path / filename
    original = json.dumps(backup).encode("utf-8")
    extra.write_bytes(original)

    if operation == "resume":
        resumed = TaskManager(tmp_path)
        assert resumed.create("next task").id == 3
    elif operation == "list":
        assert [task.id for task in mgr.list_all()] == [1, 2]
        assert "#99:" not in mgr.format_list()
    else:
        mgr.update(1, status="completed")
        assert mgr.get(2).blocked_by == []

    assert extra.read_bytes() == original


def test_task_scans_keep_numeric_order_and_reserve_corrupt_task_ids(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    for index in range(12):
        mgr.create(f"task {index + 1}")
    (tmp_path / "task_20.json").write_text("{broken", encoding="utf-8")

    resumed = TaskManager(tmp_path)

    assert [task.id for task in resumed.list_all()] == list(range(1, 13))
    assert resumed.create("next task").id == 21


@pytest.mark.parametrize(
    "invalid_record",
    [
        b"null",
        b"[]",
        b'{"id":4,"subject":"invalid","blocked_by":null}',
        b'{"id":4,"subject":"invalid","blocked_by":[1,null]}',
        b'{"id":2,"subject":"misfiled","blocked_by":[1]}',
        b'{"blocked_by":[1]}',
    ],
)
def test_completion_skips_invalid_task_records(tmp_path: Path, invalid_record: bytes) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("prerequisite")
    mgr.create("other prerequisite")
    legacy = tmp_path / "task_3.json"
    legacy.write_text(
        '{"id":3,"subject":"legacy","blocked_by":["1","2"],"metadata":{"source":"import"}}',
        encoding="utf-8",
    )
    invalid = tmp_path / "task_4.json"
    invalid.write_bytes(invalid_record)

    mgr.update(1, status="completed")

    assert mgr.get(1).status == "completed"
    assert mgr.get(3).blocked_by == [2]
    assert mgr.get(3).status == "pending"
    assert json.loads(legacy.read_text(encoding="utf-8"))["metadata"] == {"source": "import"}
    assert invalid.read_bytes() == invalid_record


def test_task_listing_skips_invalid_records_and_reserves_ids(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("first")
    (tmp_path / "task_2.json").write_text("null", encoding="utf-8")
    (tmp_path / "task_4.json").write_text(
        '{"id":4,"subject":"invalid","status":[]}', encoding="utf-8"
    )
    (tmp_path / "task_3.json").write_text('{"id":3,"subject":"legacy"}', encoding="utf-8")

    resumed = TaskManager(tmp_path)

    assert [task.id for task in resumed.list_all()] == [1, 3]
    assert resumed.format_list() == "[ ] #1: first\n[ ] #3: legacy"
    assert resumed.create("next task").id == 5


def test_task_lookup_and_listing_check_numeric_ids_against_filenames(tmp_path: Path) -> None:
    (tmp_path / "task_1.json").write_text('{"id":"1","subject":"legacy"}', encoding="utf-8")
    (tmp_path / "task_2.json").write_text('{"id":"99","subject":"misfiled"}', encoding="utf-8")
    mgr = TaskManager(tmp_path)

    assert mgr.get(1).id == 1
    assert mgr.format_list() == "[ ] #1: legacy"
    with pytest.raises(ValueError, match="invalid task record task_2.json"):
        mgr.get(2)
    assert mgr.create("next task").id == 3


async def test_completion_rejects_mismatched_task_id_before_any_writes(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    mgr.create("prerequisite")
    mgr.create("unrelated")
    mgr.create("dependent", blocked_by=[1])
    (tmp_path / "task_1.json").write_text('{"id":2,"subject":"misfiled"}', encoding="utf-8")
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}

    result = await TaskUpdateTool(mgr).invoke({"task_id": 1, "status": "completed"})

    assert result.is_error
    assert result.error_type == "runtime_error"
    assert "invalid task record task_1.json" in result.content
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


async def test_task_update_tool_returns_error_for_invalid_record(tmp_path: Path) -> None:
    mgr = TaskManager(tmp_path)
    path = tmp_path / "task_1.json"
    path.write_bytes(b"null")

    result = await TaskUpdateTool(mgr).invoke({"task_id": 1, "status": "completed"})

    assert result.is_error
    assert result.error_type == "runtime_error"
    assert "invalid task record task_1.json" in result.content
    assert path.read_bytes() == b"null"
