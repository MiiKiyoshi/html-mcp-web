"""The record of an import, kept beside the received file as received.json.

The record is read back from disk, so it is outside bytes like the received file itself: a
damaged or edited one fails with a ReceivedFileError, never a traceback. This module imports
no lxml, so a base install can read a record.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .package import ReceivedFileError

RECORD = "received.json"
_FORMATS = ("docx", "hwpx", "pptx")
#: How the artifact is edited: "html", its content file (PR 3's import, and a record written before
#: there was a mode); "native", its working file document.<ext> in the editors.
MODES = ("html", "native")
#: How many bytes beyond the received file's size a record may hold: its content file is the
#: import's own HTML, a few times the received text, never a multiple of the whole file.
RECORD_ALLOWANCE = 64 * 1024 * 1024


@dataclass
class ImportRecord:
    format: str
    received: str
    source_name: str
    sha256: str
    converted_from_hwp: bool
    conversion_report: dict | None
    imported_at: str
    # The content file exactly as the import wrote it.
    content: str
    # The addresses of its paragraphs that are headings; a record written before had none.
    headings: list[str] = field(default_factory=list)
    mode: str = "html"


def write_record(folder: Path, record: ImportRecord, write=None) -> None:
    """Write the record atomically: a temporary file in the folder, synced, then renamed; by
    *write(path, bytes)* when given (the native writer, whose steps the crash tests stop at)."""
    from ..config import write_bytes_atomically

    text = json.dumps(asdict(record), ensure_ascii=False, indent=1).encode("utf-8")
    if write is not None:
        write(folder / RECORD, text)
    else:
        write_bytes_atomically(folder / RECORD, text, mode_from=folder / record.received)


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def read_record(folder: Path) -> ImportRecord:
    damaged = ReceivedFileError(f"{folder / RECORD} is missing or damaged; import the file again")
    limit = RECORD_ALLOWANCE + max(
        (size for name in (f"received.{kind}" for kind in _FORMATS) if (size := _size(folder / name)) is not None),
        default=0)
    try:
        with open(folder / RECORD, "rb") as stream:
            raw = stream.read(limit + 1)
    except OSError:
        raise damaged from None
    if len(raw) > limit:
        raise ReceivedFileError(f"{folder / RECORD} is too large; import the file again")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise damaged from None
    if not isinstance(data, dict) or set(data) | {"headings", "mode"} != set(ImportRecord.__dataclass_fields__):
        raise damaged
    if data.get("mode", "html") not in MODES:
        raise damaged
    if not isinstance(data.get("headings", []), list) or any(not isinstance(src, str) for src in data.get("headings", [])):
        raise damaged
    strings = ("format", "received", "source_name", "sha256", "imported_at", "content")
    if (any(not isinstance(data[key], str) for key in strings)
            or not isinstance(data["converted_from_hwp"], bool)
            or not (data["conversion_report"] is None or isinstance(data["conversion_report"], dict))):
        raise damaged
    name = data["received"]
    if (data["format"] not in _FORMATS or not name.endswith("." + data["format"])
            or any(c in name for c in "/\\") or any(ord(c) < 32 or ord(c) == 127 for c in name)
            or not re.fullmatch(r"[0-9a-f]{64}", data["sha256"])):
        raise damaged
    return ImportRecord(**data)


def check_received(folder: Path, record: ImportRecord) -> bytes:
    """The received file's bytes, once their sha256 is the one the record holds."""
    changed = ReceivedFileError(f"{record.received} changed since it was imported; import it again")
    try:
        data = (folder / record.received).read_bytes()
    except OSError:
        raise changed from None
    if hashlib.sha256(data).hexdigest() != record.sha256:
        raise changed
    return data
