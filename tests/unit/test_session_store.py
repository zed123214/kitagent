from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from agent_runtime.core.session.model import Session
from agent_runtime.core.session.store import SessionStore


# 功能：验证 SessionStore 初始化时自动创建 sessions 根目录
# 设计：传入 tmp_path 下不存在的目录，断言目录被创建，覆盖首次启动 daemon 的冷路径
def test_store_creates_root(tmp_path: Path) -> None:
    root = tmp_path / "sessions"
    SessionStore(root)
    assert root.exists()


# 功能：验证 session meta 写入后能完整读回
# 设计：构造含 run_ids 的 Session，经过 JSON 文件往返后断言字段保持，覆盖 meta.json 的持久化契约
def test_meta_roundtrip(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    session = Session(
        id="sess-1",
        mode="chat",
        status="waiting_for_input",
        title="hello",
        created_at="t1",
        updated_at="t2",
        run_ids=["run-1"],
    )
    store.write_meta(session)
    loaded = store.read_meta("sess-1")
    assert loaded == session


# 功能：验证含 tool_use/tool_result block 的 thread 消息能按 Anthropic 格式读回
# 设计：追加 assistant tool_use 和 user tool_result，读取时应剥离 ts/run_id，只保留 API messages 所需字段
def test_thread_message_roundtrip_with_tool_blocks(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.append_message("sess-1", "user", "read file")
    store.append_message(
        "sess-1",
        "assistant",
        [{"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "x"}}],
        run_id="run-1",
    )
    store.append_message(
        "sess-1",
        "user",
        [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
        run_id="run-1",
    )

    messages = store.read_messages("sess-1")
    assert messages == [
        {"role": "user", "content": "read file"},
        {
            "role": "assistant",
            "content": [
                {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "x"}}
            ],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}],
        },
    ]


@pytest.mark.parametrize(
    "separator", ["\x85", "\u2028", "\u2029"], ids=["nel", "line", "paragraph"]
)
def test_read_messages_preserves_unicode_separators(tmp_path: Path, separator: str) -> None:
    store = SessionStore(tmp_path)
    content = f"第一行{separator}第二行"
    store.append_message("sess-1", "user", content)
    store.append_message("sess-1", "assistant", "收到")

    assert store.read_messages("sess-1") == [
        {"role": "user", "content": content},
        {"role": "assistant", "content": "收到"},
    ]


# 功能：验证 thread 尾部孤儿 tool_use 会被裁掉
# 设计：构造一条未配对 tool_result 的 assistant tool_use，读取时只返回最后一次配平之前的消息，避免 API 报 messages.invalid
def test_read_messages_trims_orphan_tool_use_tail(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.append_message("sess-1", "user", "hello")
    store.append_message(
        "sess-1",
        "assistant",
        [{"type": "tool_use", "id": "orphan", "name": "read_file", "input": {}}],
        run_id="run-1",
    )
    assert store.read_messages("sess-1") == [{"role": "user", "content": "hello"}]


def test_write_compacted_keeps_original_if_second_row_cannot_be_encoded(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.append_message("sess-1", "user", "原文", run_id="run-1")
    path = store.session_dir("sess-1") / "thread.jsonl"
    before = path.read_bytes()

    with pytest.raises(ValueError):
        store.write_compacted(
            "sess-1",
            [{"role": "user", "content": "摘要"}, {"role": "assistant", "content": "\ud800"}],
        )

    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize("failure", ["fsync", "replace"])
def test_write_compacted_preserves_original_on_io_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    store = SessionStore(tmp_path)
    store.append_message("sess-1", "user", "original")
    path = store.session_dir("sess-1") / "thread.jsonl"
    before = path.read_bytes()
    replace = os.replace

    def fail_fsync(fd: int) -> None:
        raise OSError("fsync failed")

    def fail_replace(source: Path, target: Path) -> None:
        if target == path:
            assert path.read_bytes() == before
            raise OSError("replace failed")
        replace(source, target)

    if failure == "fsync":
        monkeypatch.setattr(os, "fsync", fail_fsync)
    else:
        monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(OSError, match=f"{failure} failed"):
        store.write_compacted("sess-1", [{"role": "user", "content": "summary"}])

    assert path.read_bytes() == before
    assert list(path.parent.iterdir()) == [path]


def test_write_compacted_keeps_both_backups_in_same_second(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    store.append_message("sess-1", "user", "原文", run_id="run-1")
    path = store.session_dir("sess-1") / "thread.jsonl"
    before = path.read_bytes()
    latest = [{"role": "user", "content": "第二次摘要"}]
    with patch("agent_runtime.core.session.store.datetime") as clock:
        clock.now.return_value = datetime(2026, 1, 1, tzinfo=UTC)
        store.write_compacted("sess-1", [{"role": "user", "content": "第一次摘要"}])
        first = path.read_bytes()
        store.write_compacted("sess-1", latest)

    backups = list(path.parent.glob("thread_*.jsonl.bak"))
    assert len(backups) == 2
    assert {p.read_bytes() for p in backups} == {before, first}
    assert store.read_messages_strict("sess-1") == latest


def test_write_compacted_without_existing_thread_skips_backup(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    directory = store.session_dir("sess-1")
    directory.mkdir()
    messages = [{"role": "user", "content": "summary"}]
    store.write_compacted("sess-1", messages)

    assert store.read_messages_strict("sess-1") == messages
    assert list(directory.iterdir()) == [directory / "thread.jsonl"]


# 功能：验证 notes.md 不存在时读为空，追加笔记后能读到内容和 run_id
# 设计：先读空状态再追加，覆盖 chat 第一轮前和 note_save 调用后的两个关键状态
def test_notes_read_and_append(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    assert store.read_notes("sess-1") == ""
    store.append_note("sess-1", "Python 3.12", "run-1")
    notes = store.read_notes("sess-1")
    assert "Python 3.12" in notes
    assert "run-1" in notes
