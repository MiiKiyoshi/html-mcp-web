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
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import yaml

from ..config import DEFAULT_PORT, add_artifact, cannot_name_an_artifact, alias_file_name, write_bytes_atomically
from ..template_content import read_look, read_page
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


def file_stem(file_name: str) -> str:
    """The file name without its last extension; a folder in the name stays, so it is refused."""
    stem, dot, _ = file_name.rpartition(".")
    return stem if dot else file_name


def _artifacts(config_path: Path) -> dict:
    """The config's artifacts as written; empty when there is no config or it cannot be read,
    which add_artifact then judges."""
    try:
        data = yaml.safe_load(config_path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    artifacts = data.get("artifacts") if isinstance(data, dict) else None
    return artifacts if isinstance(artifacts, dict) else {}


def _folder_clash(project: Path, target: Path, artifacts: dict) -> tuple[str, str] | None:
    """The alias and folder of an artifact whose folder is *target*, or holds it or lies in it,
    whatever the case of the names; an artifact whose files sit in the project folder itself
    holds none."""
    mine = str(target).casefold()
    for other, entry in artifacts.items():
        if not isinstance(entry, dict):
            continue
        for name in (entry.get(key) for key in ("main", "content", "received")):
            if not isinstance(name, str):
                continue
            folder = (project / name).resolve().parent
            theirs = str(folder).casefold()
            if folder != project and (mine == theirs or mine.startswith(theirs + os.sep)
                                      or theirs.startswith(mine + os.sep)):
                shown = folder.relative_to(project).as_posix() if project in folder.parents else str(folder)
                return str(other), shown
    return None


def _loss_lines(conversion: dict[str, dict[str, int]]) -> list[str]:
    lines = ["The .hwp file is converted to .hwpx and comes back as .hwpx."]
    for key, label in _LOSS_KINDS:
        lines += [f"{label}: {kind} × {count}" for kind, count in conversion[key].items()]
    if len(lines) == 1:
        lines.append("The converter reports nothing else lost.")
    return lines


def _content(title: str, imported_html: str, page: str, look: str) -> str:
    lang = "ko" if _HANGUL.search(_TAG.sub("", imported_html)) else "en"
    return (f'<!doctype html>\n<html>\n<head>\n<meta charset="utf-8">\n<title>{html.escape(title)}</title>\n'
            f'</head>\n<body data-lang="{lang}" data-page="{html.escape(page)}" data-look="{html.escape(look)}">\n'
            f'{imported_html}\n</body>\n</html>\n')


def import_file(project_dir: Path, config_path: Path, data: bytes, file_name: str, alias: str | None = None,
                folder: str | None = None, accept_loss: bool = False, port: int = DEFAULT_PORT,
                then: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    """Import *data*, received as *file_name*, as the document artifact *alias* (the file's stem
    by default) in *folder* (artifacts/<alias> by default), adding it to the config at
    *config_path*, which is created when there is none, with *port*.

    An .hwp raises NeedsConfirmation unless *accept_loss*. *then*, given the result, runs after
    the config entry is written; a failure there takes the import back like any other.
    Returns the alias, the folder relative to the project, the config path and the report's lines.

    A review server running on the project sees the config entry as soon as it is written and
    may build the new artifact itself while *then* runs; a caller that builds in *then* must
    expect that build, and one that serves the project (the review page's import) builds
    after import_file returns instead of passing *then*.
    """
    kind = sniff(data)
    stem = file_stem(file_name)
    alias = stem if alias is None else alias
    if cannot_name_an_artifact(alias):
        raise ReceivedFileError(f"{alias!r} cannot name an artifact; give --name")
    config_path = Path(config_path)
    artifacts = _artifacts(config_path)
    if alias in artifacts:
        raise ReceivedFileError(f"artifact {alias!r} already exists; give another --name")
    project = Path(project_dir).resolve()
    given = f"artifacts/{alias_file_name(alias)}" if folder is None else folder
    try:
        target = (project / given).resolve()
        if project not in target.parents or str(target).casefold() == str(project / "artifacts").casefold():
            raise ReceivedFileError(
                f"{given!r} is not a folder of its own inside the project; give another --folder")
        folder = target.relative_to(project).as_posix()
        clash = _folder_clash(project, target, artifacts)
        if clash is not None:
            raise ReceivedFileError(f"{folder} is, or lies inside or around, artifact {clash[0]!r}'s folder "
                                    f"{clash[1]}; give another --name or --folder")
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise ReceivedFileError(f"{folder} already holds files; give another --folder")
    except OSError as error:
        raise ReceivedFileError(f"{given!r} cannot be a folder here ({error.strerror}); give another --folder") \
            from None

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
    try:
        read_page(imported.page)
        read_look(imported.look)
    except ValueError as error:
        raise ReceivedFileError(f"{file_name}: {error}") from None
    content = _content(stem, imported.html, imported.page, imported.look)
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
