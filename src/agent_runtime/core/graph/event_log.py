from __future__ import annotations

import io
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Amortize reads on mounted filesystems without buffering the entire history.
_MAX_READ_BUFFER = 512 * 1024


class EventLogError(RuntimeError):
    code = "event_log_error"


class EventLogCorruptionError(EventLogError):
    code = "event_log_corruption"


class EventSequenceError(EventLogCorruptionError):
    code = "event_sequence_error"


@dataclass(frozen=True, slots=True)
class EventLogSnapshot:
    events: tuple[dict[str, Any], ...]
    last_event_seq: int
    truncated_tail: bool


@dataclass(slots=True)
class RunEventSummary:
    last_event_seq: int = 0
    has_started: bool = False
    terminal_count: int = 0
    terminal_event: dict[str, Any] | None = None
    terminal_is_last: bool = False


def _truncate_tail(path: Path, size: int, snapshot_size: int) -> None:
    with path.open("r+b") as stream:
        if os.fstat(stream.fileno()).st_size != snapshot_size:
            raise EventLogError("Event log size changed before tail repair.")
        stream.truncate(size)
        stream.flush()
        os.fsync(stream.fileno())


def _parse_event(raw_line: bytes, line_no: int, last_event_seq: int) -> tuple[dict[str, Any], int]:
    if raw_line in (b"\n", b"\r\n"):
        raise EventLogCorruptionError(f"Empty event log row at line {line_no}.")
    try:
        row = json.loads(raw_line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise EventLogCorruptionError(f"Invalid event log row at line {line_no}.") from exc
    if not isinstance(row, dict):
        raise EventLogCorruptionError(f"Event log row at line {line_no} must be a JSON object.")

    raw_seq = row.get("event_seq")
    if raw_seq is None:
        if last_event_seq:
            raise EventSequenceError(f"Missing event_seq after sequenced rows at line {line_no}.")
        return row, 0
    if isinstance(raw_seq, bool) or not isinstance(raw_seq, int) or raw_seq <= 0:
        raise EventSequenceError(f"Invalid event_seq at line {line_no}.")
    expected = last_event_seq + 1
    if raw_seq != expected:
        raise EventSequenceError(f"Expected event_seq {expected} at line {line_no}, got {raw_seq}.")
    return row, raw_seq


def _scan_event_log(
    path: Path,
    *,
    repair_tail: bool,
    after_event_seq: int = 0,
    on_event: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[int, bool]:
    """Validate all committed rows and return the last sequence and incomplete-tail flag."""

    if after_event_seq < 0:
        raise ValueError("after_event_seq must not be negative")
    try:
        file_size = path.stat().st_size
    except (FileNotFoundError, NotADirectoryError):
        return 0, False

    last_event_seq = 0
    complete_size = 0
    line_no = 0
    buffer_size = max(io.DEFAULT_BUFFER_SIZE, min(file_size, _MAX_READ_BUFFER))
    with path.open("rb", buffering=buffer_size) as stream:
        # Bytes appended during replay belong to the next snapshot or live delivery.
        snapshot_size = os.fstat(stream.fileno()).st_size
        while complete_size < snapshot_size:
            raw_line = stream.readline(snapshot_size - complete_size)
            if not raw_line.endswith(b"\n"):
                if complete_size + len(raw_line) < snapshot_size:
                    raise EventLogError("Event log shrank during replay.")
                break
            complete_size += len(raw_line)
            line_no += 1
            row, last_event_seq = _parse_event(raw_line, line_no, last_event_seq)
            if on_event is not None and (after_event_seq == 0 or last_event_seq > after_event_seq):
                on_event(row)

    # Preserve the original bytes if a committed row fails validation.
    truncated_tail = complete_size < snapshot_size
    if truncated_tail and repair_tail:
        _truncate_tail(path, complete_size, snapshot_size)

    return last_event_seq, truncated_tail


def read_event_cursor(path: Path, *, repair_tail: bool = False) -> int:
    last_event_seq, _ = _scan_event_log(path, repair_tail=repair_tail)
    return last_event_seq


def read_run_event_summary(
    path: Path, run_id: str, *, repair_tail: bool = False
) -> RunEventSummary:
    """Track one run's lifecycle while advancing the cursor across the entire log."""
    summary = RunEventSummary()

    def observe(row: dict[str, Any]) -> None:
        # Even a legacy or foreign row after a terminal makes it non-final.
        summary.terminal_is_last = False
        if row.get("run_id") != run_id:
            return
        if row.get("type") == "run.started":
            summary.has_started = True
        elif row.get("type") == "run.finished":
            summary.terminal_count += 1
            summary.terminal_event = row
            summary.terminal_is_last = True

    summary.last_event_seq, _ = _scan_event_log(path, repair_tail=repair_tail, on_event=observe)
    return summary


def read_event_log(
    path: Path, *, repair_tail: bool = False, after_event_seq: int = 0
) -> EventLogSnapshot:
    """Validate the full log, retaining only events after the cursor (all for zero)."""
    events: list[dict[str, Any]] = []
    last_event_seq, truncated_tail = _scan_event_log(
        path, repair_tail=repair_tail, after_event_seq=after_event_seq, on_event=events.append
    )
    return EventLogSnapshot(
        events=tuple(events),
        last_event_seq=last_event_seq,
        truncated_tail=truncated_tail,
    )


def replay_events(
    path: Path,
    *,
    after_event_seq: int = 0,
    repair_tail: bool = False,
) -> list[dict[str, Any]]:
    """Return committed events strictly after the supplied durable cursor."""

    snapshot = read_event_log(path, after_event_seq=after_event_seq, repair_tail=repair_tail)
    return list(snapshot.events)
