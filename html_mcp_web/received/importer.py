"""Import a received .docx, .hwpx, .pptx or .hwp into the project as a document artifact.

The artifact's folder holds the received file (an .hwp's as the .hwpx it is converted to), its
pictures under media/, the content file the import writes and the record of the import. A native
import (the default) also writes the working file, document.<ext>, a copy of the received file
that the editors and the agent edit, and its revision 1 under .html-mcp-web/revisions/ (revisions.alias_folder);
its content file is then the projection of the working file (html_mcp_web/native/projection.py).
The import reads the whole file before it writes anything, and a failure at any later step takes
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

from ..config import (
    DEFAULT_PORT,
    DuplicateNameError,
    add_artifact,
    alias_file_name,
    cannot_name_an_artifact,
    nfc,
    remove_artifact,
    resolve_on_disk,
)
from ..template_content import read_look, read_page
from .docx_import import import_docx
from .hwpx_import import import_hwpx
from .importing import Imported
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
    whatever the case of the names; an artifact whose files sit in the project folder or in
    artifacts/ itself holds none, as every import's folder lies in one of them."""
    mine = nfc(str(target)).casefold()
    containers = {project, project / "artifacts"}
    for other, entry in artifacts.items():
        if not isinstance(entry, dict):
            continue
        for name in (entry.get(key) for key in ("main", "content", "received")):
            if not isinstance(name, str):
                continue
            folder = resolve_on_disk(project, name).resolve().parent
            theirs = nfc(str(folder)).casefold()
            if folder not in containers and (mine == theirs or mine.startswith(theirs + os.sep)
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


def _content(title: str, imported: Imported, lang: str | None = None) -> str:
    lang = lang or ("ko" if _HANGUL.search(_TAG.sub("", imported.html)) else "en")
    style = f"<style>\n{imported.style}\n</style>\n" if imported.style else ""
    return (f'<!doctype html>\n<html>\n<head>\n<meta charset="utf-8">\n<title>{html.escape(title)}</title>\n'
            f'{style}</head>\n<body data-lang="{lang}" data-page="{html.escape(imported.page)}" '
            f'data-look="{html.escape(imported.look)}">\n{imported.html}\n</body>\n</html>\n')


def media_dir_for(folder: str) -> str:
    """The URL of the media/ folder of the artifact folder *folder* (relative to the project), as
    a picture's src names it: the page reads it under /project/, so a # or % in the folder's name
    is escaped."""
    return folder.replace("%", "%25").replace("#", "%23") + "/media"


def import_file(project_dir: Path, config_path: Path, data: bytes, file_name: str, alias: str | None = None,
                folder: str | None = None, accept_loss: bool = False, port: int = DEFAULT_PORT,
                then: Callable[[dict[str, Any]], None] | None = None, native: bool = True) -> dict[str, Any]:
    """Import *data*, received as *file_name*, as the document artifact *alias* (the file's stem
    by default) in *folder* (artifacts/<alias> by default), adding it to the config at
    *config_path*, which is created when there is none, with *port*. *native* makes it a native
    artifact, edited in its working file; otherwise it is edited as HTML, as PR 3 imported.

    An .hwp raises NeedsConfirmation unless *accept_loss*. *then*, given the result, runs once
    the artifact's files are written and before its config entry is, so a review server
    running on the project sees the artifact only once *then* (the command line's build) has
    made its main file; a failure there takes the import back like any other.
    Returns the alias, the folder relative to the project, the config path, the config entry
    and the report's lines.
    """
    kind = sniff(data)
    if kind == "pptx" and not native:
        raise ReceivedFileError("a .pptx is edited in place only")
    stem = file_stem(file_name)
    alias = stem if alias is None else alias
    if cannot_name_an_artifact(alias):
        raise ReceivedFileError(f"{alias!r} cannot name an artifact; give --name")
    config_path = Path(config_path)
    artifacts = _artifacts(config_path)
    if any(nfc(str(existing)) == nfc(alias) for existing in artifacts):
        raise ReceivedFileError(f"artifact {alias!r} already exists; give another --name")
    project = Path(project_dir).resolve()
    given = f"artifacts/{alias_file_name(alias)}" if folder is None else folder
    try:
        target = resolve_on_disk(project, given).resolve()
        if project not in target.parents or nfc(str(target)).casefold() == nfc(str(project / "artifacts")).casefold():
            raise ReceivedFileError(
                f"{given!r} is not a folder of its own inside the project; give another --folder")
        folder = target.relative_to(project).as_posix()
    except DuplicateNameError as error:
        raise ReceivedFileError(str(error)) from None
    except OSError as error:
        raise ReceivedFileError(f"{given!r} cannot be a folder here ({error.strerror}); give another --folder") \
            from None
    try:
        clash = _folder_clash(project, target, artifacts)
    except DuplicateNameError as error:
        raise ReceivedFileError(str(error)) from None
    except OSError as error:
        raise ReceivedFileError(f"the folders of the artifacts in {config_path} cannot be read ({error.strerror})") \
            from None
    if clash is not None:
        raise ReceivedFileError(f"{folder} is, or lies inside or around, artifact {clash[0]!r}'s folder "
                                f"{clash[1]}; give another --name or --folder")
    try:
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
    media_dir = media_dir_for(folder)
    from html_mcp_web.native.projection import HANGUL_LOOKS, marker, read_deck

    drawn_by = None
    if kind == "pptx":
        imported, drawn_by = read_deck(package, stem, media_dir, config_path)
    elif kind == "hwpx":
        imported = import_hwpx(package, stem, media_dir=media_dir, looks=native)
        drawn_by = HANGUL_LOOKS
    else:
        imported = import_docx(package, stem, media_dir=media_dir)
    try:
        read_page(imported.page)
        read_look(imported.look)
    except ValueError as error:
        raise ReceivedFileError(f"{file_name}: {error}") from None
    content = _content(stem, imported)
    received = f"received.{kind}"
    record = ImportRecord(
        format=kind, received=received, source_name=file_name, sha256=hashlib.sha256(data).hexdigest(),
        converted_from_hwp=conversion is not None, conversion_report=conversion,
        imported_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        # A deck's pages are never edited, so nothing is compared with what the import wrote.
        content="" if kind == "pptx" else content,
        headings=imported.headings, mode="native" if native else "html")
    entry = {"layout": "document", "main": f"{folder}/document.html", "template": "neutral-document",
             "content": f"{folder}/content.html", "received": f"{folder}/{received}"}
    result = {"alias": alias, "folder": folder, "config": config_path, "entry": entry,
              "report": lines + imported.report}

    # The first folder this import makes, which the undo removes whole; None when the folder
    # was there, empty, and the undo empties it again.
    made = _first_made(target)
    revisions = None
    if native:
        from html_mcp_web.native.revisions import Revisions

        revisions = Revisions(project, alias, kind)
    # Likewise for the revisions' folder. Revisions left by an artifact of this alias that is gone
    # are not this file's history: they are removed before revision 1 is written.
    revisions_made = _first_made(revisions.folder) if revisions is not None else None
    config_before = config_path.read_bytes() if config_path.exists() else None
    cleared = False
    try:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            # Windows takes a name it cannot hold (one past 255 characters) for missing, so it
            # is refused here rather than by the checks above.
            raise ReceivedFileError(f"{given!r} cannot be a folder here ({error.strerror}); give another --folder") \
                from None
        (target / received).write_bytes(data)
        if revisions is not None:
            (target / f"document.{kind}").write_bytes(data)
            revisions.clear()
            cleared = True
            revisions.append(data, "import", None, [])
            # The content file written below is the projection of revision 1 (native/session.py).
            (revisions.folder / "projected").write_text(marker(record.sha256, drawn_by), "utf-8")
            # And document.<ext> holds what was last written to it (native/session.py).
            (revisions.folder / "written").write_text(record.sha256, "utf-8")
        if imported.media:
            (target / "media").mkdir()
            for name, payload in imported.media.items():
                (target / "media" / name).write_bytes(payload)
        (target / "content.html").write_bytes(content.encode("utf-8"))
        write_record(target, record)
        if then is not None:
            then(result)
        try:
            add_artifact(config_path, alias, entry, port=port)
        except ValueError as error:
            raise ReceivedFileError(str(error)) from error
    except BaseException:
        if cleared:
            _undo_revisions(revisions.folder, revisions_made)
        _undo(target, made, config_path, config_before, alias)
        raise
    return result


def _undo_revisions(folder: Path, made: Path | None) -> None:
    """Take back an import's revisions *folder*, then the folders it made for it (from *made*
    down) that are left empty: a running server writes beside them in .html-mcp-web/."""
    shutil.rmtree(folder, ignore_errors=True)
    if made is not None:
        for parent in folder.parents:
            try:
                parent.rmdir()
            except OSError:
                break
            if parent == made:
                break


def _first_made(target: Path) -> Path | None:
    """The first folder that making *target* makes, which an undo removes whole; None when
    *target* is there."""
    made = None
    missing = target
    while not missing.exists():
        made, missing = missing, missing.parent
    return made


def _undo(target: Path, made: Path | None, config_path: Path, config_before: bytes | None, alias: str) -> None:
    """Take back what an import wrote: the folders it made, or what it put in the empty folder
    that was there, and its own config entry, or the config it created; what others wrote in
    the config meanwhile stays."""
    if made is not None:
        shutil.rmtree(made, ignore_errors=True)
    elif target.is_dir():
        for child in target.iterdir():
            with contextlib.suppress(OSError):
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
    with contextlib.suppress(OSError, ValueError, yaml.YAMLError):
        if config_before is None:
            config_path.unlink(missing_ok=True)
        elif config_path.read_bytes() != config_before:
            remove_artifact(config_path, alias, target)
