from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agent_runtime.cli.commands import trace
from agent_runtime.core.bus.commands import SessionResumeResult
from agent_runtime.core.config import RuntimeConfig
from agent_runtime.core.trace.record import TraceRecord


def test_trace_continues_after_resume_without_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "trace.jsonl"
    config = RuntimeConfig()
    config.trace.file = str(path)
    resumed = SessionResumeResult(
        session_id="idle", status="waiting_for_input", event_seq=0, next_resume_token="[REDACTED]"
    )
    record = TraceRecord(
        ts="2026-12-31T00:00:00Z",
        direction="CORE→CLIENT",
        layer="ipc",
        kind="response",
        data={"result": resumed.model_dump()},
    )
    following = record.model_copy(update={"data": {"result": {"run_id": "1234567890"}}})
    path.write_text(
        record.model_dump_json() + "\n" + following.model_dump_json() + "\n", encoding="utf-8"
    )

    trace.cmd_trace(None, config)

    first, second = capsys.readouterr().out.splitlines()
    assert first.endswith("run_id=null")
    assert second.endswith("run_id=12345678")


@pytest.mark.parametrize(
    ("kind", "data", "expected"),
    [
        ("response", {"result": {"run_id": ["invalid"]}}, "run_id=?"),
        ("response", {"result": {"status": "ok"}}, "{'status': 'ok'}"),
        ("command", {"method": "core.ping", "params": None}, "method=core.ping"),
        ("error", {"error": "invalid"}, "code=None"),
        ("api_response", {"usage": []}, "out_tokens=?"),
    ],
)
def test_trace_summary_handles_unexpected_payloads(
    kind: str, data: dict[str, object], expected: str
) -> None:
    record = TraceRecord(
        ts="2026-12-31T00:00:00Z", direction="CORE→CLIENT", layer="ipc", kind=kind, data=data
    )
    assert expected in trace._summarize(record)


def test_trace_follow_keeps_records_appended_after_backlog(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "trace.jsonl"
    config = RuntimeConfig()
    config.trace.file = str(path)
    record = TraceRecord(
        ts="2026-11-12T00:00:00Z", direction="CORE", layer="event", kind="event", data={}
    )
    backlog = record.model_copy(update={"run_id": "backlog"}).model_dump_json()
    appended = record.model_copy(update={"run_id": "appended"}).model_dump_json()
    path.write_text(backlog + "\n", encoding="utf-8")

    with path.open("rb") as original, path.open("rb") as reopened:

        def read_backlog() -> Iterator[bytes]:
            yield from original
            with path.open("a", encoding="utf-8") as writer:
                writer.write(appended + "\n")

        stream = MagicMock(wraps=original)
        stream.__enter__.return_value = stream
        stream.__iter__.side_effect = read_backlog
        with (
            patch.object(trace, "open", side_effect=[stream, reopened], create=True),
            patch.object(trace.time, "sleep", side_effect=KeyboardInterrupt),
            pytest.raises(KeyboardInterrupt),
        ):
            trace.cmd_trace(None, config, raw=True, follow=True)

    assert capsys.readouterr().out.splitlines() == [backlog, appended]


@pytest.mark.parametrize("offset", [0, 1], ids=["between-characters", "inside-utf8"])
def test_trace_follow_joins_partial_record_across_polls(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], offset: int
) -> None:
    path = tmp_path / "trace.jsonl"
    config = RuntimeConfig()
    config.trace.file = str(path)
    record = TraceRecord(
        ts="2026-11-12T00:00:00Z",
        direction="CORE",
        layer="event",
        kind="event",
        data={"type": "完成"},
    )
    first = record.model_dump_json()
    second = record.model_copy(update={"step": 2}).model_dump_json()
    encoded = first.encode()
    cut = encoded.index("完".encode()) + offset
    path.write_bytes(encoded[:cut])
    chunks = iter([encoded[cut:-1], encoded[-1:] + b"\r\n" + second.encode() + b"\n"])

    def append_chunk(_delay: float) -> None:
        chunk = next(chunks, None)
        if chunk is None:
            raise KeyboardInterrupt
        with path.open("ab") as writer:
            writer.write(chunk)

    with patch.object(trace.time, "sleep", append_chunk), pytest.raises(KeyboardInterrupt):
        trace.cmd_trace(None, config, raw=True, follow=True)

    assert capsys.readouterr().out.splitlines() == [first, second]


@pytest.mark.parametrize("prefix", [b"", b"\xff\n"], ids=["single", "after-invalid-utf8"])
def test_trace_reads_final_record_without_newline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], prefix: bytes
) -> None:
    path = tmp_path / "trace.jsonl"
    config = RuntimeConfig()
    config.trace.file = str(path)
    line = TraceRecord(
        ts="2026-11-12T00:00:00Z", direction="CORE", layer="event", kind="event", data={}
    ).model_dump_json()
    path.write_bytes(prefix + line.encode())

    trace.cmd_trace(None, config, raw=True)

    assert capsys.readouterr().out.splitlines() == [line]
