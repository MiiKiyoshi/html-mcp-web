"""Import a received .docx, .hwpx or .hwp into the project as a document artifact.

The artifact's folder holds the received file (an .hwp's as the .hwpx it is converted to), its
pictures under media/, the content file the import writes and the record of the import. The
import reads the whole file before it writes anything, and a failure at any later step takes
back every file and folder it wrote and the config entry, so the project is as it was.
"""
from __future__ import annotations

import contextlib
import hashlib
import html
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

from ..config import DEFAULT_PORT, _cannot_name_an_artifact, add_artifact, alias_file_name, write_bytes_atomically
from .docx_import import import_docx
from .hwpx_import import import_hwpx
from .package import Package, ReceivedFileError, convert_hwp, sniff
from .record import ImportRecord, write_record

#: Hangul jamo, compatibility jamo and syllables.
_HANGUL = re.compile("[ᄀ-ᇿ㄰-㆏ꥠ-꥿가-힣ힰ-퟿]")
_TAG = re.compile(r"<[^>]*>")
_LOSS_KINDS = (("unconverted", "not converted"), ("dropped", "dropped"), ("damaged", "damaged"))


class NeedsConfirmation(ReceivedFileError):
    """An .hwp is imported only once the owner accepts what its conversion loses: *lines* say what."""

    def __init__(self, lines: list[str]):
        super().__init__("\n".join(lines))
        self.lines = lines


def _stem(file_name: str) -> str:
    """The file name without its last extension; a folder in the name stays, so it is refused."""
    stem, dot, _ = file_name.rpartition(".")
    return stem if dot else file_name


def _taken(config_path: Path, alias: str) -> bool:
    """Whether the config already names an artifact *alias*; add_artifact judges a config it cannot read."""
    try:
        data = yaml.safe_load(config_path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return False
    return isinstance(data, dict) and isinstance(data.get("artifacts"), dict) and alias in data["artifacts"]


def _loss_lines(conversion: dict[str, dict[str, int]]) -> list[str]:
    lines = ["The .hwp file is converted to .hwpx and comes back as .hwpx."]
    for key, label in _LOSS_KINDS:
        lines += [f"{label}: {kind} × {count}" for kind, count in conversion[key].items()]
    if len(lines) == 1:
        lines.append("The converter reports nothing else lost.")
    return lines


def _content(title: str, imported_html: str, page: str) -> str:
    lang = "ko" if _HANGUL.search(_TAG.sub("", imported_html)) else "en"
    return (f'<!doctype html>\n<html>\n<head>\n<meta charset="utf-8">\n<title>{html.escape(title)}</title>\n'
            f'</head>\n<body data-lang="{lang}" data-page="{html.escape(page)}">\n{imported_html}\n</body>\n</html>\n')


def import_file(project_dir: Path, config_path: Path, data: bytes, file_name: str, alias: str | None = None,
                folder: str | None = None, accept_loss: bool = False, port: int = DEFAULT_PORT,
                then: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Import *data*, received as *file_name*, as the document artifact *alias* (the file's stem
    by default) in *folder* (artifacts/<alias> by default), adding it to the config at
    *config_path*, which is created when there is none, with *port*.

    An .hwp raises NeedsConfirmation unless *accept_loss*. *then*, given the result, runs after
    the config entry is written; a failure there takes the import back like any other.
    Returns the alias, the folder relative to the project, the config path and the report's lines.
    """
    kind = sniff(data)
    stem = _stem(file_name)
    alias = stem if alias is None else alias
    if _cannot_name_an_artifact(alias):
        raise ReceivedFileError(f"{alias!r} cannot name an artifact; give --name")
    config_path = Path(config_path)
    if config_path.exists() and _taken(config_path, alias):
        raise ReceivedFileError(f"artifact {alias!r} already exists; give another --name")
    project = Path(project_dir).resolve()
    given = f"artifacts/{alias_file_name(alias)}" if folder is None else folder
    target = (project / given).resolve()
    if project not in target.parents or str(target).casefold() == str(project / "artifacts").casefold():
        raise ReceivedFileError(f"{given!r} is not a folder of its own inside the project; give another --folder")
    folder = target.relative_to(project).as_posix()
    if target.exists() and (not target.is_dir() or any(target.iterdir())):
        raise ReceivedFileError(f"{folder} already holds files; give another --folder")

    lines: list[str] = []
    conversion = None
    if kind == "hwp":
        data, conversion = convert_hwp(data)
        lines = _loss_lines(conversion)
        if not accept_loss:
            raise NeedsConfirmation(lines)
        kind = "hwpx"
    package = Package.open(data)
    imported = (import_docx if kind == "docx" else import_hwpx)(package, stem, media_dir=f"{folder}/media")
    content = _content(stem, imported.html, imported.page)
    received = f"received.{kind}"
    record = ImportRecord(
        format=kind, received=received, source_name=file_name, sha256=hashlib.sha256(data).hexdigest(),
        converted_from_hwp=conversion is not None, conversion_report=conversion,
        imported_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), content=content)
    result = {"alias": alias, "folder": folder, "config": config_path, "report": lines + imported.report}

    # The first folder this import makes, which the undo removes whole; None when the folder
    # was there, empty, and the undo empties it again.
    made = None
    missing = target
    while not missing.exists():
        made, missing = missing, missing.parent
    config_before = config_path.read_bytes() if config_path.exists() else None
    try:
        target.mkdir(parents=True, exist_ok=True)
        (target / received).write_bytes(data)
        if imported.media:
            (target / "media").mkdir()
            for name, payload in imported.media.items():
                (target / "media" / name).write_bytes(payload)
        (target / "content.html").write_bytes(content.encode("utf-8"))
        write_record(target, record)
        try:
            add_artifact(config_path, alias, {
                "layout": "document", "main": f"{folder}/document.html", "template": "neutral-document",
                "content": f"{folder}/content.html", "received": f"{folder}/{received}"}, port=port)
        except ValueError as error:
            raise ReceivedFileError(str(error)) from error
        if then is not None:
            then(result)
    except BaseException:
        _undo(target, made, config_path, config_before)
        raise
    return result


def _undo(target: Path, made: Path | None, config_path: Path, config_before: bytes | None) -> None:
    """Take back what an import wrote: the folders it made, or what it put in the empty folder
    that was there, and the config as it was."""
    if made is not None:
        shutil.rmtree(made, ignore_errors=True)
    elif target.is_dir():
        for child in target.iterdir():
            with contextlib.suppress(OSError):
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
    with contextlib.suppress(OSError):
        if config_before is None:
            config_path.unlink(missing_ok=True)
        elif config_path.read_bytes() != config_before:
            write_bytes_atomically(config_path, config_before)
