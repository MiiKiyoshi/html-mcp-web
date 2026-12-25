"""The record, the log, the versions and the folder of a file made from an artifact's page, each lost or
damaged: whatever is left of what a person edited is on disk after every step that follows."""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.server import ArtifactRuntime, HtmlReviewServer  # noqa: E402
from tests import test_native_made as made  # noqa: E402
from tests.test_native_made import CONFIG, PAGE, Project, lay_out  # noqa: E402

FORMATS = {"pptx": "Talk", "docx": "Memo", "hwpx": "Memo"}


def file(words: str) -> bytes:
    """A stand-in for a file of any format: the worker's answers are stood in for too."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("words", words)
    return out.getvalue()


EXPORT, SECOND, THIRD = file("the export"), file("the owner's second"), file("the owner's third")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def on_disk(root: Path) -> set[str]:
    return {sha(path.read_bytes()) for path in root.rglob("*") if path.is_file()}


class Files:
    def __init__(self, root: Path, fmt: str):
        self.alias, self.fmt = FORMATS[fmt], fmt
        self.folder = root / "artifacts" / self.alias / f"file-{fmt}"
        self.revisions = Revisions(root, self.alias, fmt, made=True)
        self.log = self.revisions.folder / "log.jsonl"
        self.record = self.folder / "received.json"
        self.received = self.folder / f"received.{fmt}"
        self.document = self.folder / f"document.{fmt}"

    def lines(self, change) -> None:
        self.log.write_bytes(b"".join(change(self.log.read_bytes().splitlines(keepends=True))))

    def versions(self) -> None:
        for path in self.revisions.folder.glob(f"*.{self.fmt}"):
            path.unlink()


def cut(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:40])


#: What is done to the files of an owner who made versions 2 and 3, and the version a file still followed
#: shows then: "third" when all is mended, "taken" when the working file is one more version, "export" when
#: nothing newer is left, "older" when the newest is gone, None when nothing certain can be made of it.
DAMAGES = {
    "record missing": (lambda f: f.record.unlink(), "third"),
    "record empty": (lambda f: f.record.write_bytes(b""), "third"),
    "record truncated": (lambda f: cut(f.record), "third"),
    "record unreadable": (lambda f: f.record.chmod(0), "third"),
    "record of another mode": (
        lambda f: f.record.write_text(f.record.read_text("utf-8").replace('"native"', '"html"'), "utf-8"), "third"),
    "log missing": (lambda f: f.log.unlink(), "third"),
    "log empty": (lambda f: f.log.write_bytes(b""), "third"),
    "log truncated": (lambda f: f.lines(lambda lines: [*lines[:2], lines[2][:30]]), "third"),
    "log one line left": (lambda f: f.lines(lambda lines: lines[:1]), "third"),
    "log damaged inside": (lambda f: f.lines(lambda lines: [lines[0], b"\x00\x00\n", lines[2]]), "third"),
    "log unreadable": (lambda f: f.log.chmod(0), None),
    "record and log missing": (lambda f: (f.record.unlink(), f.log.unlink()), "third"),
    "record missing and log truncated": (lambda f: (f.record.unlink(), f.lines(lambda lines: lines[:1])), "third"),
    "versions missing": (lambda f: f.versions(), "third"),
    "versions and record missing": (lambda f: (f.versions(), f.record.unlink()), "third"),
    "versions and working file missing": (lambda f: (f.versions(), f.document.unlink()), "export"),
    "log and versions missing": (lambda f: (f.versions(), f.log.unlink()), "taken"),
    "log and versions and record missing": (lambda f: (f.versions(), f.log.unlink(), f.record.unlink()), "taken"),
    "revisions missing": (lambda f: shutil.rmtree(f.revisions.folder), "taken"),
    "revisions and record missing": (lambda f: (shutil.rmtree(f.revisions.folder), f.record.unlink()), "taken"),
    "revisions and received missing": (lambda f: (shutil.rmtree(f.revisions.folder), f.received.unlink()), None),
    "only the working file left": (
        lambda f: (shutil.rmtree(f.revisions.folder), f.received.unlink(), f.record.unlink()), None),
    "newest version missing": (lambda f: f.revisions.path(3).unlink(), "third"),
    "newest version truncated": (lambda f: cut(f.revisions.path(3)), "third"),
    "newest version and working file missing": (lambda f: (f.revisions.path(3).unlink(), f.document.unlink()), None),
    "working file missing": (lambda f: f.document.unlink(), "third"),
    "working file empty": (lambda f: f.document.write_bytes(b""), "third"),
    "working file truncated": (lambda f: cut(f.document), "third"),
    "received missing": (lambda f: f.received.unlink(), "third"),
    "received truncated": (lambda f: cut(f.received), "third"),
    "received and record missing": (lambda f: (f.received.unlink(), f.record.unlink()), "third"),
    "folder missing": (lambda f: shutil.rmtree(f.folder), "third"),
    "folder empty": (lambda f: (shutil.rmtree(f.folder), f.folder.mkdir()), "third"),
    "folder unreadable": (lambda f: f.folder.chmod(0), None),
    "revisions unreadable": (lambda f: f.revisions.folder.chmod(0), None),
    "all missing": (lambda f: (shutil.rmtree(f.folder), shutil.rmtree(f.revisions.folder)), None),
}
#: Root reads everything, and Windows has no such modes.
CLOSES = os.name != "nt" and os.geteuid() != 0
#: A working file that is no file is told on the page, the newest version still served, and written over next.
REFUSED = ("working file empty", "working file truncated")


@pytest.fixture
def stood_in(monkeypatch):
    async def child(job: dict) -> dict:
        if job["do"] == "check" and not zipfile.is_zipfile(job["file"]):
            return {"refused": "it is no file of its kind"}
        if job["do"] == "project":
            (Path(job["folder"]) / "content.html").write_text(PAGE, "utf-8")
        return {"result": {}}

    def build(self) -> None:
        self.build_error = None
        self.main_file.write_text(PAGE, "utf-8")
    monkeypatch.setattr(HtmlReviewServer, "native_child", staticmethod(child))
    monkeypatch.setattr(ArtifactRuntime, "build", build)
    monkeypatch.setattr(made, "FILES", dict.fromkeys(FORMATS, lambda: EXPORT))


async def edited(root: Path, fmt: str, back: bool) -> tuple[Project, Files]:
    """A stopped project whose owner made versions 2 and 3 of the file, and went back to the page or not."""
    lay_out(root)
    project, files = Project(root), Files(root, fmt)
    await project.start()
    assert (await project.edit(files.alias, format=fmt))[0] == 200
    if back:
        await project.back(files.alias)
    await project.stop()
    for data in (SECOND, THIRD):
        files.revisions.append(data, "owner", None, [])
        files.document.write_bytes(data)
        (files.revisions.folder / "written").write_text(sha(data), "utf-8")
    return project, files


def readable(root: Path) -> None:
    for path in [root, *root.rglob("*")]:
        os.chmod(path, 0o755 if path.is_dir() else 0o644)


def left_by(damage: str, files: Files, root: Path) -> set[str]:
    """The person's versions the damage left on disk."""
    DAMAGES[damage][0](files)
    if "unreadable" in damage:
        return {sha(SECOND), sha(THIRD)}
    return on_disk(root) & {sha(SECOND), sha(THIRD)}


async def settled(project: Project, alias: str) -> None:
    if (coordinator := project.server.natives.get(alias)) is not None:
        await coordinator.start()
        async with coordinator.lock:
            pass


@pytest.mark.parametrize("fmt", FORMATS)
# A server does not start with an artifact whose page it may not read.
@pytest.mark.parametrize("damage", [damage for damage in DAMAGES if damage != "folder unreadable"])
async def test_a_damaged_file_still_followed_loses_nothing(tmp_path: Path, stood_in, fmt: str, damage: str) -> None:
    if "unreadable" in damage and not CLOSES:
        pytest.skip("a file cannot be closed to this user")
    project, files = await edited(tmp_path, fmt, back=False)
    theirs = left_by(damage, files, tmp_path)
    await project.start()
    await settled(project, files.alias)
    state, shows = project.state(files.alias), DAMAGES[damage][1]
    try:
        if shows is None:
            # Said, and nothing is offered as the file or as its source.
            assert "native" not in state and f"file-{fmt}/document.{fmt}" in state["unreadable"], state
            assert "Nothing of it is removed" in state["unreadable"] and "out of" not in state["unreadable"]
            status, why = await project.edit(files.alias, format=fmt)
            assert status == 400 and state["unreadable"] in why
            source = await project.client.put(f"/artifacts/{files.alias}/source", json={"text": "x", "revision": 1})
            assert source.status == 400
        else:
            assert "unreadable" not in state, state["unreadable"]
            coordinator = project.server.natives[files.alias]
            current = coordinator.revisions.current()
            assert coordinator.revisions.bytes(current.number) == (EXPORT if shows == "export" else THIRD)
            if damage not in REFUSED:
                assert files.document.read_bytes() == (EXPORT if shows == "export" else THIRD)
            assert files.received.read_bytes() == EXPORT
            # Every version of theirs that is left is one Versions lists.
            if shows == "third":
                assert current.number == 3
                assert theirs <= {one.sha256 for one in coordinator.revisions.list()}
            await coordinator.restore(coordinator.revisions.list()[-1].number)
        readable(tmp_path)
        assert theirs <= on_disk(tmp_path)
        # The way the message names: back to the page, and Edit again.
        await project.back(files.alias)
        assert project.config == CONFIG and "unreadable" not in project.state(files.alias)
        assert (await project.edit(files.alias, format=fmt))[0] == 200
        assert theirs <= on_disk(tmp_path)
        assert files.document.read_bytes() == EXPORT
        await project.again()
        assert project.state(files.alias)["native"]["revision"] and theirs <= on_disk(tmp_path)
    finally:
        readable(tmp_path)
        await project.stop()


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("damage", DAMAGES)
async def test_the_next_edit_loses_nothing_of_a_damaged_kept_file(tmp_path: Path, stood_in, fmt: str, damage: str) -> None:
    if "unreadable" in damage and not CLOSES:
        pytest.skip("a file cannot be closed to this user")
    project, files = await edited(tmp_path, fmt, back=True)
    theirs = left_by(damage, files, tmp_path)
    await project.start()
    address = f"/artifacts/{files.alias}/native/made"
    told = await (await project.client.get(address)).json()
    try:
        if fmt in told["kept"]:
            assert fmt not in told["aside"]
            assert (await project.edit(files.alias, format=fmt, again=True))[0] == 200
            await settled(project, files.alias)
            if damage not in REFUSED:
                assert files.document.read_bytes() == (EXPORT if DAMAGES[damage][1] == "export" else THIRD)
            readable(tmp_path)
            assert theirs <= on_disk(tmp_path)
            await project.back(files.alias)
        else:
            # Asked for as it was left, it is not made anew instead.
            status, why = await project.edit(files.alias, format=fmt, again=True)
            assert status == 400 and "cannot be opened" in why and project.config == CONFIG
        status, answer = await project.edit(files.alias, format=fmt)
        assert status == 200, answer
        readable(tmp_path)
        assert theirs <= on_disk(tmp_path)
        if fmt in told["aside"]:
            names = told["aside"][fmt]
            assert names and all((tmp_path / name).is_dir() and name in " ".join(answer["notes"]) for name in names)
            assert len(names) == len(list(tmp_path.rglob("*-kept-1")))
            assert project.state(files.alias)["native"]["revision"] == 1
        else:
            assert fmt in told["kept"] or damage == "all missing"
        assert files.document.read_bytes() == EXPORT
        await project.again()
        assert project.state(files.alias)["native"]["revision"] and theirs <= on_disk(tmp_path)
    finally:
        readable(tmp_path)
        await project.stop()


@pytest.mark.parametrize("damage", ["log missing", "log one line left", "log truncated", "versions missing"])
async def test_a_log_damaged_while_the_server_runs_costs_no_version(tmp_path: Path, stood_in, damage: str) -> None:
    project, files = await edited(tmp_path, "docx", back=False)
    await project.start()
    coordinator = project.server.natives["Memo"]
    theirs = left_by(damage, files, tmp_path)
    for number in range(2):
        try:
            await coordinator.restore(1)
        except Exception:  # noqa: BLE001 - refused is as good
            pass
        assert theirs <= on_disk(tmp_path), number
    await project.again()
    await settled(project, "Memo")
    assert theirs <= on_disk(tmp_path)
    await project.stop()


def test_a_received_file_converted_sets_aside_what_is_there(tmp_path: Path) -> None:
    """Catches: the one-way step from an import's HTML to its file clearing the versions and the working file a
    damaged or restored project still holds."""
    from types import SimpleNamespace

    from html_mcp_web.native.session import convert

    folder, revisions = tmp_path / "Letter", Revisions(tmp_path, "Letter", "docx")
    folder.mkdir()
    for data in (EXPORT, SECOND, THIRD):
        revisions.append(data, "owner", None, [])
    (folder / "document.docx").write_bytes(edited := file("saved in Word since"))
    for _ in range(2):
        convert(tmp_path, "Letter", folder, SimpleNamespace(format="docx"), EXPORT)
        assert (folder / "document.docx").read_bytes() == EXPORT and revisions.current().number == 1
        assert {sha(SECOND), sha(THIRD), sha(edited)} <= on_disk(tmp_path)
    # The second found what the first alone had written, and left nothing aside.
    assert sorted(path.name for path in folder.iterdir()) == ["document-kept-1.docx", "document.docx"]
    assert len(list(revisions.folder.parent.iterdir())) == 2


async def test_the_steps_of_the_review(tmp_path: Path, stood_in) -> None:
    """Catches: received.json removed, the next Edit clears every version and the working file."""
    project, files = await edited(tmp_path, "pptx", back=False)
    files.record.unlink()
    await project.start()
    assert project.state()["native"]["revision"] == 3
    await project.back()
    assert (await (await project.client.get("/artifacts/Talk/native/made")).json())["kept"] == ["pptx"]
    status, answer = await project.edit()
    assert (status, answer["revision"]) == (200, 4)
    assert [files.revisions.bytes(number) for number in (1, 2, 3, 4)] == [EXPORT, SECOND, THIRD, EXPORT]
    await project.stop()


@pytest.mark.parametrize("fmt", FORMATS)
async def test_a_save_over_the_received_file_is_kept(tmp_path: Path, stood_in, fmt: str) -> None:
    """Catches: the wrong one of the two files opened and saved in Word, and gone when the server starts."""
    project, files = await edited(tmp_path, fmt, back=False)
    files.received.write_bytes(wrong := file("saved over the received file"))
    await project.start()
    await settled(project, files.alias)
    assert files.received.read_bytes() == EXPORT and project.state(files.alias)["native"]["revision"] == 3
    assert (files.folder / f"received-kept-1.{fmt}").read_bytes() == wrong
    await project.stop()


def test_a_save_over_the_received_file_of_an_edit_cut_short_is_kept(tmp_path: Path) -> None:
    from html_mcp_web.native.session import make

    folder = tmp_path / "file-docx"
    make(tmp_path, "Memo", folder, "docx", EXPORT)
    (folder / "received.json").unlink()
    (folder / "received.docx").write_bytes(wrong := file("saved over the received file"))
    make(tmp_path, "Memo", folder, "docx", SECOND)
    assert (folder / "received.docx").read_bytes() == SECOND and sha(wrong) in on_disk(tmp_path)


async def test_a_config_that_cannot_be_written_leaves_the_kept_file_as_it_was(tmp_path: Path, stood_in, monkeypatch) -> None:
    """Catches: "from the page" refused at its last step, and the kept file opened with the page's export on top."""
    project, files = await edited(tmp_path, "pptx", back=True)
    await project.start()

    async def full(*others) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as failing:
        failing.setattr(project.server, "follow", full)
        assert (await project.edit(format="pptx"))[0] == 503
    assert files.document.read_bytes() == THIRD
    assert (await project.edit(format="pptx", again=True))[0] == 200
    assert files.document.read_bytes() == THIRD and files.revisions.bytes(files.revisions.last().number) == THIRD
    await project.stop()


async def test_a_file_put_back_is_opened_by_edit(tmp_path: Path, stood_in) -> None:
    project, files = await edited(tmp_path, "docx", back=False)
    away = tmp_path / "away"
    files.folder.rename(away)
    kept = files.revisions.folder.rename(tmp_path / "revisions")
    await project.start()
    assert "unreadable" in project.state("Memo")
    away.rename(files.folder)
    kept.rename(files.revisions.folder)
    status, answer = await project.edit("Memo", format="docx")
    assert (status, answer["revision"]) == (200, 3) and "unreadable" not in project.state("Memo")
    await project.stop()
