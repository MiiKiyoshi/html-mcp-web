import hashlib
import io
import json
import re
import shutil
import warnings
import zipfile
from pathlib import Path

import pytest
import yaml

hwpx = pytest.importorskip("hwpx")

from PIL import Image  # noqa: E402

from html_mcp_web.native.revisions import Revisions  # noqa: E402
from html_mcp_web.received import importer  # noqa: E402
from html_mcp_web.received.diff import compare  # noqa: E402
from html_mcp_web.received.importer import NeedsConfirmation, import_file  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.export import export_received  # noqa: E402
from html_mcp_web.received.record import RECORD, check_received, read_record  # noqa: E402
from tests.received import word_docx  # noqa: E402

IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
PIC = 'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
OWNER_CONFIG = (
    "# the owner's notes\n"
    "artifacts:\n"
    "  talk:  # the talk\n"
    "    layout: slides\n"
    "    main: talk/slides.html\n"
    "port: 9100\n")


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), (200, 30, 30)).save(buffer, "PNG")
    return buffer.getvalue()


def letter(text: str = "Hello there") -> bytes:
    """A Word letter with a paragraph of *text* and a picture."""
    picture = (
        '<w:r><w:drawing><wp:inline distT="0" distB="0" distL="0" distR="0">'
        '<wp:extent cx="914400" cy="457200"/><wp:docPr id="1" name="Picture 1"/>'
        f'<a:graphic {A}><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic {PIC}><pic:nvPicPr><pic:cNvPr id="1" name="a.png"/><pic:cNvPicPr/></pic:nvPicPr>'
        '<pic:blipFill><a:blip r:embed="rId10"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill>'
        '<pic:spPr/></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r>')
    return word_docx(f"<w:p><w:r><w:t>{text}</w:t></w:r>{picture}</w:p><w:p><w:r><w:t>Two</w:t></w:r></w:p>",
                     media={"image1.png": png()},
                     rels=f'<Relationship Id="rId10" Type="{IMAGE}" Target="media/image1.png"/>')


def snapshot(project: Path) -> dict[str, bytes | None]:
    """Every file and folder under the project, a file with its bytes."""
    return {path.relative_to(project).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(project.rglob("*"))}


def test_an_import_writes_the_artifact_and_its_record(tmp_path: Path) -> None:
    data = letter()
    config = tmp_path / ".html-mcp-web.yaml"
    result = import_file(tmp_path, config, data, "Letter.docx")
    assert result["alias"] == "Letter" and result["folder"] == "artifacts/Letter"
    assert result["config"] == config
    folder = tmp_path / "artifacts/Letter"
    picture = f"{hashlib.sha256(png()).hexdigest()[:16]}.png"
    assert sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()) == [
        "content.html", "document.docx", f"media/{picture}", "received.docx", "received.json"]
    assert (folder / "received.docx").read_bytes() == data
    record = read_record(folder)
    assert record.sha256 == hashlib.sha256(data).hexdigest() and check_received(folder, record) == data
    assert record.format == "docx" and record.source_name == "Letter.docx" and not record.converted_from_hwp
    content = (folder / "content.html").read_text(encoding="utf-8")
    assert content == record.content
    assert content.startswith("<!doctype html>") and '<meta charset="utf-8">' in content
    assert "<title>Letter</title>" in content and '<body data-lang="en" data-page="' in content
    diff = compare(content, record.content)
    assert (diff.changes, diff.locked_edited, diff.errors, diff.locked_errors) == ([], set(), [], [])
    # Each picture's src names a file under the project, where the page reads it from.
    sources = re.findall(r'<img[^>]* src="([^"]+)"', content)
    assert sources == [f"artifacts/Letter/media/{picture}"]
    assert all((tmp_path / src).is_file() for src in sources)
    import yaml
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["artifacts"]["Letter"] == {
        "layout": "document", "main": "artifacts/Letter/document.html", "template": "neutral-document",
        "content": "artifacts/Letter/content.html", "received": "artifacts/Letter/received.docx"}
    assert isinstance(result["report"], list)


def test_a_hangul_text_is_marked_korean_and_the_owners_config_keeps_its_lines(tmp_path: Path) -> None:
    config = tmp_path / ".html-mcp-web.yaml"
    config.write_text(OWNER_CONFIG, encoding="utf-8")
    result = import_file(tmp_path, config, letter("안녕하세요"), "편지.docx", port=9999)
    assert result["alias"] == "편지"
    content = (tmp_path / "artifacts/편지/content.html").read_text(encoding="utf-8")
    assert '<body data-lang="ko"' in content and "<title>편지</title>" in content
    text = config.read_text(encoding="utf-8")
    assert text == OWNER_CONFIG.replace("port: 9100\n", (
        "  편지:\n"
        "    layout: document\n"
        "    main: artifacts/편지/document.html\n"
        "    template: neutral-document\n"
        "    content: artifacts/편지/content.html\n"
        "    received: artifacts/편지/received.docx\n"
        "port: 9100\n"))


def lossy_hwp() -> bytes:
    from hwpx.hwp5.cfb import CompoundFile, build_compound_file, read_all_streams

    new = hwpx.HwpxDocument.new().to_bytes(format="hwp")
    return build_compound_file([(name, b"\x01\x02\x03" if name == "Scripts/DefaultJScript" else payload)
                                for name, payload in read_all_streams(CompoundFile(new))])


def test_a_hwp_import_needs_the_owners_word(tmp_path: Path) -> None:
    config = tmp_path / ".html-mcp-web.yaml"
    plain = hwpx.HwpxDocument.new().to_bytes(format="hwp")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(NeedsConfirmation) as asked:
            import_file(tmp_path, config, plain, "공문.hwp")
        assert asked.value.lines == ["The .hwp file is converted to .hwpx and comes back as .hwpx.",
                                     "The converter reports nothing else lost."]
        assert isinstance(asked.value, ReceivedFileError)
        with pytest.raises(NeedsConfirmation) as lossy:
            import_file(tmp_path, config, lossy_hwp(), "공문.hwp")
        assert lossy.value.lines == ["The .hwp file is converted to .hwpx and comes back as .hwpx.",
                                     "dropped: scripts × 1"]
        assert snapshot(tmp_path) == {}
        result = import_file(tmp_path, config, lossy_hwp(), "공문.hwp", accept_loss=True)
    folder = tmp_path / "artifacts/공문"
    assert (folder / "received.hwpx").is_file() and not (folder / "received.hwp").exists()
    record = read_record(folder)
    assert record.format == "hwpx" and record.converted_from_hwp and record.source_name == "공문.hwp"
    assert record.conversion_report == {"unconverted": {}, "dropped": {"scripts": 1}, "damaged": {}}
    assert check_received(folder, record) == (folder / "received.hwpx").read_bytes()
    assert "dropped: scripts × 1" in result["report"]
    import yaml
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["artifacts"]["공문"]["received"] == \
        "artifacts/공문/received.hwpx"


def test_a_failed_import_leaves_nothing(tmp_path: Path, monkeypatch) -> None:
    config = tmp_path / ".html-mcp-web.yaml"
    damaged = letter()[:-40]
    with pytest.raises(ReceivedFileError):
        import_file(tmp_path, config, damaged, "Letter.docx")
    assert snapshot(tmp_path) == {}

    # A failure after the received file, the media, the content and the record are written
    # takes them all away, and the folders this import made; the config is as it was.
    def refused(config_path, alias, artifact, port):
        folder = (tmp_path / artifact["content"]).parent
        assert (folder / "received.json").is_file() and (folder / "received.docx").is_file()
        assert any((folder / "media").iterdir())
        raise OSError("disk full")

    for before in (None, OWNER_CONFIG):
        if before is not None:
            config.write_text(before, encoding="utf-8")
        expected = snapshot(tmp_path)
        monkeypatch.setattr(importer, "add_artifact", refused)
        with pytest.raises(OSError, match="disk full"):
            import_file(tmp_path, config, letter(), "Letter.docx")
        assert snapshot(tmp_path) == expected
        monkeypatch.undo()

    # A folder that was there empty stays, empty.
    (tmp_path / "artifacts/Kept").mkdir(parents=True)
    expected = snapshot(tmp_path)
    monkeypatch.setattr(importer, "add_artifact", refused)
    with pytest.raises(OSError):
        import_file(tmp_path, config, letter(), "Letter.docx", folder="artifacts/Kept")
    assert snapshot(tmp_path) == expected
    monkeypatch.undo()

    # A failed step between the files and the config entry (the command line's build) takes the files back.
    def broken(result):
        assert (tmp_path / result["folder"] / "content.html").is_file()
        (tmp_path / result["folder"] / "document.html").write_text("half")
        raise ValueError("template build failed: no")

    with pytest.raises(ValueError, match="template build failed"):
        import_file(tmp_path, config, letter(), "Letter.docx", then=broken)
    assert snapshot(tmp_path) == expected


def test_the_build_step_runs_before_the_config_names_the_artifact(tmp_path: Path) -> None:
    """Catches: the config entry written before the command line's build, so a review server
    watching the project built the artifact at the same time; a failure in that step, Ctrl-C
    included, leaving a config behind in a project that had none."""
    config = tmp_path / ".html-mcp-web.yaml"

    def broken(result):
        assert not config.exists() and result["entry"]["content"] == f"{result['folder']}/content.html"
        raise ValueError("template build failed: no")

    def interrupted(result):
        assert not config.exists()
        raise KeyboardInterrupt

    with pytest.raises(ValueError, match="template build failed"):
        import_file(tmp_path, config, letter(), "Letter.docx", then=broken)
    assert snapshot(tmp_path) == {}
    with pytest.raises(KeyboardInterrupt):
        import_file(tmp_path, config, letter(), "Letter.docx", then=interrupted)
    assert snapshot(tmp_path) == {}


def test_a_failed_import_keeps_what_others_wrote_in_the_config_meanwhile(tmp_path: Path, monkeypatch) -> None:
    """Catches: the command line's take-back writing the whole config as it was before the
    import, so an entry a review server added during the build was lost."""
    from html_mcp_web import config as config_module

    config = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config, letter(), "Letter.docx")

    def others_write(result):
        config_module.add_artifact(config, "Other", {"layout": "document", "main": "other/document.html",
                                                      "template": "neutral-document", "content": "other/content.html"})

    def refused(*args, **kwargs):
        raise ValueError("refused")

    monkeypatch.setattr(importer, "add_artifact", refused)
    with pytest.raises(ReceivedFileError, match="refused"):
        import_file(tmp_path, config, letter(), "Second.docx", then=others_write)
    assert set(yaml.safe_load(config.read_text("utf-8"))["artifacts"]) == {"Letter", "Other"}
    assert not (tmp_path / "artifacts/Second").exists()


def test_an_artifact_in_artifacts_itself_blocks_no_import_and_one_around_a_folder_does(tmp_path: Path,
                                                                                       monkeypatch) -> None:
    """Catches: a flat project whose artifact's file sits in artifacts/ itself refusing every
    default import (artifacts/<name> lies inside its folder); the "around" clash unchecked (an
    import into docs/ around an artifact in docs/a/); an error resolving the owner's entries
    blamed on the --folder given."""
    config = tmp_path / ".html-mcp-web.yaml"
    config.write_text(yaml.safe_dump({"artifacts": {
        "talk": {"layout": "slides", "main": "artifacts/talk.html"},
        "x": {"layout": "slides", "main": "docs/a/x.html"}}}), encoding="utf-8")
    assert import_file(tmp_path, config, letter(), "New.docx")["folder"] == "artifacts/New"
    with pytest.raises(ReceivedFileError, match="docs is, or lies inside or around, artifact 'x''s folder docs/a; "
                                                "give another --name or --folder"):
        import_file(tmp_path, config, letter(), "Around.docx", folder="docs")

    def unreadable(*args):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(importer, "_folder_clash", unreadable)
    with pytest.raises(ReceivedFileError) as error:
        import_file(tmp_path, config, letter(), "Third.docx")
    assert "--folder" not in str(error.value) and "Permission denied" in str(error.value), str(error.value)


def test_an_existing_folder_or_alias_is_refused(tmp_path: Path) -> None:
    config = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config, letter(), "Letter.docx")
    before = snapshot(tmp_path)
    with pytest.raises(ReceivedFileError, match="artifact 'Letter' already exists; give another --name"):
        import_file(tmp_path, config, letter("Again"), "Letter.docx")
    (tmp_path / "artifacts/Busy").mkdir()
    (tmp_path / "artifacts/Busy/note.txt").write_text("mine")
    before = snapshot(tmp_path)
    with pytest.raises(ReceivedFileError, match="artifacts/Busy already holds files; give another --folder"):
        import_file(tmp_path, config, letter(), "Letter.docx", alias="Other", folder="artifacts/Busy")
    # The default folder of a new alias that holds files is refused the same way.
    (tmp_path / "artifacts/New").mkdir()
    (tmp_path / "artifacts/New/x").write_text("x")
    with pytest.raises(ReceivedFileError, match="artifacts/New already holds files; give another --folder"):
        import_file(tmp_path, config, letter(), "New.docx")
    before = snapshot(tmp_path)
    # A file name that cannot name an artifact, and a folder outside the project, its root or
    # artifacts/ itself.
    # A name Windows cannot hold, and one past the 255 bytes a file name may have.
    for name in ("...docx", "..docx", ".docx", "a/b.docx", "a\\b.docx", "tab\tname.docx",
                 *(f"a{char}b.docx" for char in ':*?"<>|'), "x" * 256 + ".docx", "가" * 86 + ".docx"):
        with pytest.raises(ReceivedFileError, match="cannot name an artifact; give --name"):
            import_file(tmp_path, config, letter(), name)
    for folder in ("..", ".", "", "artifacts", "artifacts/..", "../elsewhere", str(tmp_path.parent / "out")):
        with pytest.raises(ReceivedFileError, match="folder of its own inside the project"):
            import_file(tmp_path, config, letter(), "Letter.docx", alias="Fresh", folder=folder)
    with pytest.raises(ReceivedFileError, match="give another --folder"):
        import_file(tmp_path, config, letter(), "Letter.docx", alias="Long", folder="artifacts/" + "x" * 300)
    # A folder inside another artifact's folder, or around it, and a name that differs from
    # another artifact's only in case.
    for alias, folder in (("Inner", "artifacts/Letter/media/sub"), ("Outer", "artifacts"),
                          ("Around", "."), ("letter", None), ("Upper", "ARTIFACTS/LETTER/x")):
        with pytest.raises(ReceivedFileError) as refused:
            import_file(tmp_path, config, letter(), "Letter.docx", alias=alias, folder=folder)
        assert "--folder" in str(refused.value)
    for alias, folder in (("Inner", "artifacts/Letter/media/sub"), ("letter", None)):
        with pytest.raises(ReceivedFileError, match="'Letter'.*give another --name or --folder"):
            import_file(tmp_path, config, letter(), "Letter.docx", alias=alias, folder=folder)
    assert snapshot(tmp_path) == before
    assert not (tmp_path.parent / "elsewhere").exists() and not (tmp_path.parent / "out").exists()
    # A folder given with a trailing slash or as an absolute path inside the project is named
    # relative to it everywhere.
    result = import_file(tmp_path, config, letter(), "Letter.docx", alias="Fresh",
                         folder=str(tmp_path / "artifacts/fresh") + "/")
    assert result["folder"] == "artifacts/fresh"
    assert 'src="artifacts/fresh/media/' in (tmp_path / "artifacts/fresh/content.html").read_text(encoding="utf-8")


def test_an_import_is_native_by_default(tmp_path: Path) -> None:
    """Catches: an import that edits the received file itself, a working file that is not the
    received bytes, a record that does not say native, no revision 1."""
    data = word_docx("<w:p><w:r><w:t>Hello</w:t></w:r></w:p>")
    result = import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Letter.docx")
    folder = tmp_path / result["folder"]
    assert (folder / "received.docx").read_bytes() == data and (folder / "document.docx").read_bytes() == data
    assert "Hello" in (folder / "content.html").read_text("utf-8")
    record = read_record(folder)
    assert record.mode == "native" and record.received == "received.docx"
    revisions = Revisions(tmp_path, "Letter", "docx")
    first = revisions.current()
    assert (first.number, first.by, first.batch, first.blocks) == (1, "import", None, [])
    assert first.sha256 == record.sha256 and revisions.bytes(1) == data
    # The content file is the projection of revision 1, which is not made again.
    assert (revisions.folder / "projected").read_text("utf-8") == record.sha256

    html = import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Plain.docx", native=False)
    plain = tmp_path / html["folder"]
    assert read_record(plain).mode == "html" and not (plain / "document.docx").exists()
    assert not Revisions(tmp_path, "Plain", "docx").folder.exists()


def test_an_old_record_reads_as_html(tmp_path: Path) -> None:
    """Catches: a record PR 3 wrote (no mode) refused as damaged, or read as native; a mode that is
    neither; PR 3's export changed for it."""
    data = word_docx("<w:p><w:r><w:t>One</w:t></w:r></w:p><w:p><w:r><w:t>Two</w:t></w:r></w:p>")
    result = import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Letter.docx", native=False)
    folder = tmp_path / result["folder"]
    written = json.loads((folder / RECORD).read_text("utf-8"))
    del written["mode"]
    (folder / RECORD).write_text(json.dumps(written), "utf-8")
    assert read_record(folder).mode == "html"
    content = folder / "content.html"
    content.write_text(content.read_text("utf-8").replace(">Two<", ">Three<"), "utf-8")
    out = export_received(folder, content, tmp_path / "out.docx")
    assert out["notes"] == ["1 paragraph changed; word/document.xml rewritten, every other part kept as received"]
    for mode in ("", "other", None, 1):
        (folder / RECORD).write_text(json.dumps({**written, "mode": mode}), "utf-8")
        with pytest.raises(ReceivedFileError, match="missing or damaged"):
            read_record(folder)


def test_revisions_left_by_a_gone_artifact_or_a_failed_import_are_not_the_new_files(tmp_path: Path,
                                                                                     monkeypatch) -> None:
    """Catches (F19): revisions that outlive a failed import or a removed artifact, read by the
    next import under the same alias as its own history; or those of somebody's edits removed."""
    config = tmp_path / ".html-mcp-web.yaml"
    stale = Revisions(tmp_path, "Letter", "docx")
    for text in ("old one", "old two"):
        stale.append(text.encode(), "owner", None, [])

    def refused(config_path, alias, artifact, port):
        assert Revisions(tmp_path, "Letter", "docx").current().by == "import"
        raise OSError("disk full")

    monkeypatch.setattr(importer, "add_artifact", refused)
    with pytest.raises(OSError, match="disk full"):
        import_file(tmp_path, config, letter(), "Letter.docx")
    monkeypatch.undo()
    assert not stale.folder.exists()

    # A failed import that made .html-mcp-web/ takes it back whole.
    aside, = (tmp_path / ".html-mcp-web/revisions").iterdir()
    assert aside.name == f"{stale.folder.name}-kept-1" and (aside / "2.docx").read_bytes() == b"old two"
    shutil.rmtree(tmp_path / ".html-mcp-web")
    expected = snapshot(tmp_path)
    monkeypatch.setattr(importer, "add_artifact", refused)
    with pytest.raises(OSError):
        import_file(tmp_path, config, letter(), "Letter.docx")
    monkeypatch.undo()
    assert snapshot(tmp_path) == expected

    data = letter("Again")
    import_file(tmp_path, config, data, "Letter.docx")
    revisions = Revisions(tmp_path, "Letter", "docx")
    assert [(revision.number, revision.by) for revision in revisions.list()] == [(1, "import")]
    assert revisions.bytes(1) == data


def test_an_import_that_fails_leaves_the_versions_of_a_gone_artifact(tmp_path: Path, monkeypatch) -> None:
    """Catches: an import that failed before it wrote its own revision, or that was killed, taking away versions
    somebody made in an artifact of that name before."""
    from html_mcp_web.server import _taken_back

    versions = Revisions(tmp_path, "Letter", "docx")
    for text in ("old one", "old two"):
        versions.append(text.encode(), "owner", None, [])

    def full(path: Path, data: bytes) -> int:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as failing:
        failing.setattr(Path, "write_bytes", full)
        with pytest.raises(OSError, match="No space left"):
            import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", letter(), "Letter.docx")
    assert versions.bytes(2) == b"old two"
    target = tmp_path / "artifacts/Letter"
    _taken_back(tmp_path / ".html-mcp-web.yaml", "Letter", target, [target, target.parent], "docx")
    assert not versions.folder.exists()
    aside, = versions.folder.parent.iterdir()
    assert (aside / "2.docx").read_bytes() == b"old two"


@pytest.mark.parametrize("kind", ["docx", "hwpx"])
def test_an_svg_in_a_received_file_is_never_written_where_the_project_serves_it(tmp_path: Path, kind: str) -> None:
    """An SVG opened by its address runs as a page of the review server's own. One in the file, as
    itself or under a picture's name, stays inside the received file."""
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    for name in ("image1.svg", "image1.png"):
        project = tmp_path / name
        project.mkdir()
        if kind == "docx":
            data = letter()
        else:
            document = hwpx.HwpxDocument.new()
            document.add_picture(png(), "png", width=7200, height=7200)
            data = document.to_bytes()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            parts = {entry: archive.read(entry) for entry in archive.namelist()}
        old = next(entry for entry in parts if entry.endswith(".png") and "Preview" not in entry)
        new = old.replace(Path(old).name, name)
        del parts[old]
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            for entry, payload in {**parts, new: svg}.items():
                archive.writestr(entry, payload if entry == new else payload.replace(
                    Path(old).name.encode(), name.encode()))
        data = packed.getvalue()
        folder = project / import_file(project, project / ".html-mcp-web.yaml", data, f"a.{kind}")["folder"]
        assert not (folder / "media").exists()
        assert "<img" not in (folder / "content.html").read_text(encoding="utf-8")
        assert svg not in b"".join(path.read_bytes() for path in folder.rglob("*") if path.suffix in (".html", ".json", ".svg"))


def test_a_hangul_projection_is_made_again_when_it_is_drawn_another_way(tmp_path: Path) -> None:
    """Catches: Read views made before a version that draws them better kept until the next edit."""
    from html_mcp_web.native import projection
    from tests.received import hangul_hwpx
    from tests.test_hwpx_import import p, r, t

    data = hangul_hwpx(p(r(t("가"))))
    import_file(tmp_path, tmp_path / ".html-mcp-web.yaml", data, "Form.hwpx")
    revisions = Revisions(tmp_path, "Form", "hwpx")
    marked, sha = (revisions.folder / "projected").read_text("utf-8"), revisions.current().sha256
    assert projection.is_current(marked, sha, "hwpx") and not projection.is_current(sha, sha, "hwpx")
    assert not projection.is_current(marked, "0" * 64, "hwpx") and projection.is_current(sha, sha, "docx")
