"""The numbered revisions of a received file edited in place, and the projection of its working file
that the Read view and the comments read."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.config import write_bytes_atomically  # noqa: E402
from html_mcp_web.native.revisions import KEEP, MAX_BYTES, Revisions, write_atomically  # noqa: E402
from html_mcp_web.received import worker  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.shared import shared_file  # noqa: E402
from tests.received import word_docx  # noqa: E402


def test_revisions_append_list_and_prune(tmp_path: Path) -> None:
    """Catches: revision 1 pruned; more than KEEP kept; a size limit that drops the newest or the
    first; a torn last line (a crash while it was written) that hides the revisions before it, or
    that the next line joins and is lost with."""
    revisions = Revisions(tmp_path, "a/b%c", "docx")
    assert revisions.folder.parent == tmp_path / ".html-mcp-web" / "revisions"
    assert revisions.folder.name.startswith("a%2Fb%25c-")
    with pytest.raises(ReceivedFileError):
        revisions.current()
    for number in range(1, 106):
        made = revisions.append(f"file {number}".encode(), "agent" if number % 2 else "owner",
                                f"batch {number}" if number % 2 else None, [f"b{number}"])
        assert made.number == number
    kept = sorted(int(path.stem) for path in revisions.folder.glob("*.docx"))
    assert kept == [1, *range(6, 106)] and KEEP == 100
    listed = revisions.list(limit=500)
    assert [revision.number for revision in listed] == [*range(105, 5, -1), 1]
    assert [revision.number for revision in revisions.list()] == list(range(105, 55, -1))
    assert listed[0].by == "agent" and listed[0].batch == "batch 105" and listed[0].blocks == ["b105"]
    assert revisions.current().number == 105 and revisions.bytes(105) == b"file 105"
    assert revisions.bytes(1) == b"file 1"
    with pytest.raises(ReceivedFileError, match="revision 3 is no longer kept"):
        revisions.bytes(3)

    # Twelve revisions of 50 MB each pass 500 MB: the oldest go first, revision 1 and the newest stay.
    sized = Revisions(tmp_path, "sized", "hwpx")
    for number in range(1, 13):
        sized.append(b"x", "owner", None, [])
    log = sized.folder / "log.jsonl"
    lines = [json.loads(line) for line in log.read_text("utf-8").splitlines()]
    log.write_text("".join(json.dumps({**line, "size": 50 * 2**20}) + "\n" for line in lines), "utf-8")
    sized.prune()
    assert sum(revision.size for revision in sized.list()) <= MAX_BYTES
    assert [revision.number for revision in sized.list()] == [12, 11, 10, 9, 8, 7, 6, 5, 4, 1]
    sized.prune(max_bytes=1)
    assert [revision.number for revision in sized.list()] == [12, 1]

    # A torn last line is passed over, and cut off before the next line is written.
    with open(log, "ab") as stream:
        stream.write(b'{"number": 13, "at": "2026')
    assert sized.current().number == 12
    assert sized.append(b"thirteen", "restore", None, []).number == 13
    assert sized.current().number == 13 and sized.bytes(13) == b"thirteen"
    assert log.read_bytes().endswith(b"\n") and all(json.loads(line) for line in log.read_text("utf-8").splitlines())

    # A revision's bytes changed on disk are refused, not served.
    sized.path(13).write_bytes(b"other")
    with pytest.raises(ReceivedFileError, match="changed on disk"):
        sized.bytes(13)


def test_aliases_a_file_system_takes_for_one_keep_their_own_revisions(tmp_path: Path) -> None:
    """Review I2. Catches: two aliases that differ in case, or in Unicode normal form, sharing one
    revisions folder on macOS or Windows, where an import's clear() wipes the other's history."""
    import unicodedata

    from html_mcp_web.native.revisions import alias_folder

    for one, other in (("Letter", "letter"), (unicodedata.normalize("NFC", "한글"), unicodedata.normalize("NFD", "한글"))):
        assert one != other
        folders = [unicodedata.normalize("NFC", alias_folder(alias)).casefold() for alias in (one, other)]
        assert folders[0] != folders[1]
        assert Revisions(tmp_path, one, "docx").folder.name == alias_folder(one)


def test_a_revision_file_left_without_its_line_makes_room(tmp_path: Path) -> None:
    """Catches: an append that takes a crash's leftover file of the next number for its own, or removes it: it
    may be a version whose line was lost."""
    revisions = Revisions(tmp_path, "a", "docx")
    revisions.append(b"one", "import", None, [])
    revisions.path(2).write_bytes(b"left by a crash")
    assert revisions.current().number == 1
    assert revisions.append(b"two", "owner", None, []).number == 2 and revisions.bytes(2) == b"two"
    assert (revisions.folder / "2-kept-1.docx").read_bytes() == b"left by a crash" and revisions.current().number == 2


@pytest.mark.parametrize("write", [write_atomically, write_bytes_atomically])
def test_a_file_a_scanner_holds_for_a_moment_is_still_written(tmp_path: Path, monkeypatch, write) -> None:
    """Windows refuses to move or remove a file another program has open, and a virus scanner opens
    each one just written. The move is tried again until it lets go; when it never does, the error
    is the move's own, not that of removing the temporary file after it."""
    held = [3]
    move, remove = os.replace, Path.unlink

    def refused(source, target):
        if held[0] > 0:
            held[0] -= 1
            raise PermissionError(13, "The process cannot access the file", str(source), None, str(target))
        move(source, target)

    def unlink(path, missing_ok=False):
        if held[0] > 0:
            raise PermissionError(13, "The process cannot access the file", str(path))
        remove(path, missing_ok=missing_ok)

    monkeypatch.setattr(shared_file, "WINDOWS", True)
    monkeypatch.setattr(shared_file, "PAUSE", 0)
    monkeypatch.setattr(os, "replace", refused)
    monkeypatch.setattr(Path, "unlink", unlink)
    picture = tmp_path / "loaf.jpg"
    write(picture, b"crust")
    assert picture.read_bytes() == b"crust"
    assert [path.name for path in tmp_path.iterdir()] == ["loaf.jpg"]

    held[0] = 10 ** 6
    with pytest.raises(PermissionError) as error:
        write(picture, b"crumb")
    assert error.value.filename2 == str(picture)
    assert picture.read_bytes() == b"crust"


def test_the_projection_follows_the_file(tmp_path: Path) -> None:
    """Catches: a projection that reads the received file, not the working file; one that writes
    content.html again when nothing changed (every write builds the page); one that differs from
    the import's content file for the same file."""
    data = word_docx("<w:p><w:r><w:t>First</w:t></w:r></w:p><w:p><w:r><w:t>Second</w:t></w:r></w:p>")
    result = import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Letter.docx")
    folder = tmp_path / result["folder"]
    content = folder / "content.html"
    imported = content.read_bytes()
    job = {"do": "project", "folder": str(folder), "file": str(folder / "document.docx"), "title": "Letter",
           "media_dir": "artifacts/Letter/media"}

    before = content.stat().st_mtime_ns
    assert worker.run(job) == {"result": {}}
    assert content.read_bytes() == imported and content.stat().st_mtime_ns == before

    (folder / "document.docx").write_bytes(
        word_docx("<w:p><w:r><w:t>First</w:t></w:r></w:p><w:p><w:r><w:t>Second, changed</w:t></w:r></w:p>"))
    assert worker.run(job) == {"result": {}}
    text = content.read_text("utf-8")
    assert "Second, changed" in text and "<title>Letter</title>" in text
    assert (folder / "received.docx").read_bytes() == data

    (folder / "document.docx").write_bytes(b"not a file")
    assert "refused" in worker.run(job)
    assert "Second, changed" in content.read_text("utf-8")
