"""Bounded UTF-8 file previews shared by Local and the sandbox worker."""

from __future__ import annotations

import codecs
from typing import BinaryIO

from agent_runtime.core.sandbox.models import FileResult

_MAX_READ_BYTES = 512 * 1024


def read_file_preview(stream: BinaryIO, *, marker: str) -> FileResult:
    raw = stream.read(_MAX_READ_BYTES + 1)
    truncated = len(raw) > _MAX_READ_BYTES
    # Only flush an incomplete UTF-8 sequence as a replacement character at real EOF.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    content = decoder.decode(raw[:_MAX_READ_BYTES], final=not truncated)
    if truncated:
        content += marker
    return FileResult(content=content, truncated=truncated)
