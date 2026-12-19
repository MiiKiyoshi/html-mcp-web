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
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from .package import ReceivedFileError

RECORD = "received.json"
_FORMATS = ("docx", "hwpx")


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


def write_record(folder: Path, record: ImportRecord) -> None:
    """Write the record atomically: a temporary file in the folder, then a rename."""
    text = json.dumps(asdict(record), ensure_ascii=False, indent=1)
    handle, temp = tempfile.mkstemp(prefix=f"{RECORD}.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        os.replace(temp, folder / RECORD)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def read_record(folder: Path) -> ImportRecord:
    damaged = ReceivedFileError(f"{folder / RECORD} is missing or damaged; import the file again")
    try:
        data = json.loads((folder / RECORD).read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise damaged from None
    if not isinstance(data, dict) or set(data) != set(ImportRecord.__dataclass_fields__):
        raise damaged
    strings = ("format", "received", "source_name", "sha256", "imported_at", "content")
    if (any(not isinstance(data[key], str) for key in strings)
            or not isinstance(data["converted_from_hwp"], bool)
            or not (data["conversion_report"] is None or isinstance(data["conversion_report"], dict))):
        raise damaged
    name = data["received"]
    if (data["format"] not in _FORMATS or not name.endswith("." + data["format"])
            or name in (".", "..") or any(c in name for c in "/\\") or any(ord(c) < 32 for c in name)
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
