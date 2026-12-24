"""A whole editor save spliced into the received package: each part kept, grafted, merged into
the file's tables or appended; the agent's rewrites; the checks a written file passes; and the
worker job that runs it in a process of its own.

The editor's outputs are built here as the probes saw rhwp and eigenpal write a file back: every
XML part re-serialised (double quotes, its own declaration), the paragraph ids renumbered,
Hangul's line caches dropped and its character shapes' shadeColor written "#FFFFFFFF", and for
Hangul rhwp's two parts of its own added and the entries in another order. The real editors'
round trips are Task 6's (they need the hosts)."""
import io
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.docx_import import W, W14  # noqa: E402
from html_mcp_web.received.graft import SpliceConflict  # noqa: E402
from html_mcp_web.received.hwpx_import import HP  # noqa: E402
from html_mcp_web.received.package import ReceivedFileError  # noqa: E402
from html_mcp_web.received.save import Rewrite, check_written, splice_package  # noqa: E402
from tests.received import (  # noqa: E402
    RELATIONSHIPS, WORD_DECLARATION, WORD_NAMESPACES, _sample_p, _sample_run, assert_peak_under, changed_blocks,
    entries, hangul_hwpx, hangul_sample, hard_docx, hard_hwpx, sample_png, tracked_hwpx, word_docx, word_sample,
    zip_report)

REPO = Path(__file__).resolve().parent.parent
DOCUMENT, SECTION, HEADER = "word/document.xml", "Contents/section0.xml", "Contents/header.xml"
RELS, STYLES = "word/_rels/document.xml.rels", "word/styles.xml"
MANIFEST = "Contents/content.hpf"


def parts_of(data: bytes) -> dict[str, bytes]:
    return {name: payload for name, (_, payload) in entries(data).items()}


def zipped(parts: dict[str, bytes]) -> bytes:
    """The parts as an editor zips them: in the dict's order, dated now, all deflated but mimetype."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, payload in parts.items():
            info = zipfile.ZipInfo(name, (2026, 12, 20, 12, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if name == "mimetype" else zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
    return buffer.getvalue()


def as_editor_writes(o: bytes) -> dict[str, bytes]:
    """The received file as an editor writes it back right after loading it (see the module)."""
    parts = parts_of(o)
    out = {}
    for name, data in parts.items():
        if name.endswith((".xml", ".rels", ".hpf", ".rdf")):
            root = etree.fromstring(data)
            for number, p in enumerate(root.iter(f"{{{HP}}}p", f"{{{W}}}p")):
                if p.tag == f"{{{HP}}}p":
                    p.set("id", str(number))
                else:
                    p.set(f"{{{W14}}}paraId", f"{number + 0x100:08X}")
            for cache in list(root.iter(f"{{{HP}}}linesegarray")):
                cache.getparent().remove(cache)
            data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            if name == HEADER:
                data = data.replace(b'shadeColor="none"', b'shadeColor="#FFFFFFFF"')
        out[name] = data
    if "mimetype" in parts:
        out["Preview/PrvImage.png"] = sample_png()
        out["META-INF/rhwp-byte-alpha"] = b"rhwp"
        out = {"mimetype": out.pop("mimetype"), **dict(reversed(list(out.items())))}
    return out


def edited(parts: dict[str, bytes], part: str, old: str, new: str) -> dict[str, bytes]:
    assert old.encode() in parts[part], old
    return {**parts, part: parts[part].replace(old.encode(), new.encode(), 1)}


def saved(o: bytes, n0: dict[str, bytes], n1: dict[str, bytes], **options):
    return splice_package(o, zipped(n0), zipped(n1), mode="editor", **options)


def test_no_change_returns_the_file():
    for o in (word_sample(), hangul_sample()):
        n = zipped(as_editor_writes(o))
        assert splice_package(o, n, n, mode="editor").data is o
        assert splice_package(o, o, o, mode="file").data is o
        spliced = splice_package(o, n, n, mode="editor")
        assert (spliced.parts, spliced.added, spliced.placed) == ([], [], {})


@pytest.mark.parametrize("build, part, fmt, old, new, block", [
    (hangul_sample, SECTION, "hwpx", "예산 검토", "예산 재검토", 2),
    (word_sample, DOCUMENT, "docx", "plain ending", "changed ending", 1),
    (hard_hwpx, SECTION, "hwpx", "연구사업 추진", "연구사업 진행", 0),
    (hard_docx, DOCUMENT, "docx", "연구사업 추진", "연구사업 진행", 0),
], ids=["hangul", "word", "hard_hwpx", "hard_docx"])
def test_one_word_changes_one_part_and_one_block(build, part, fmt, old, new, block):
    o = build()
    n0 = as_editor_writes(o)
    out = saved(o, n0, edited(n0, part, old, new))
    report = zip_report(o, out.data)
    assert report["changed"] == [part] and report["added"] == [] and report["removed"] == []
    assert report["order_kept"] and report["lines"][part] <= 8
    assert changed_blocks(o, out.data, part, fmt) == [block]
    assert new.encode() in entries(out.data)[part][1]
    assert out.parts == [part] and out.added == [] and list(out.placed) == [part]


def test_a_refused_part_writes_nothing(tmp_path):
    o = word_sample()
    n0 = as_editor_writes(o)
    n1 = edited(n0, DOCUMENT, 'w:w="11906"', 'w:w="12240"')
    with pytest.raises(ReceivedFileError, match="the editor changed the section settings"):
        saved(o, n0, n1)
    answer, out = run_worker(tmp_path, o, zipped(n0), zipped(n1))
    assert set(answer) == {"refused"} and "the section settings" in answer["refused"]
    assert not out.exists()


def run_worker(tmp_path: Path, o: bytes, n0: bytes, n1: bytes, *, mode: str = "editor",
               pristine: bytes | None = None, rewrites: list[dict] | None = None, known: dict | None = None):
    paths = {}
    for name, data in (("o", o), ("n0", n0), ("n1", n1), ("pristine", pristine)):
        if data is not None:
            paths[name] = tmp_path / f"{name}.bin"
            paths[name].write_bytes(data)
    inline = {}
    for name, value in (("rewrites", rewrites), ("known", known)):
        if value is not None and len(json.dumps(value)) > 1000:
            paths[name] = tmp_path / f"{name}.json"
            paths[name].write_text(json.dumps(value, ensure_ascii=False), "utf-8")
        else:
            inline[name] = value  # a short value goes in the job as it is
    out = tmp_path / "out.bin"
    job = {"do": "splice", "mode": mode, "out": str(out),
           **{name: str(paths[name]) if name in paths else None for name in ("o", "n0", "n1", "pristine")},
           **{name: str(paths[name]) if name in paths else inline.get(name) for name in ("rewrites", "known")}}
    finished = subprocess.run([sys.executable, "-X", "utf8", "-m", "html_mcp_web.received.worker", json.dumps(job)],
                              cwd=REPO, stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
    assert finished.returncode == 0, finished.stderr.decode(errors="replace")[-2000:]
    return json.loads(finished.stdout), out


def test_the_worker_splices_in_its_own_process(tmp_path):
    o = hangul_sample()
    n0 = as_editor_writes(o)
    n1 = edited(n0, SECTION, "예산 검토", "예산 재검토")
    # The rewrites travel in a file the job names, so a long batch is not held to a command line's length.
    rewrites = [{"kind": "checkbox", "name": "동의", "checked": index % 2 == 1} for index in range(200)]
    answer, out = run_worker(tmp_path, o, zipped(n0), zipped(n1), rewrites=rewrites)
    expected = splice_package(o, zipped(n0), zipped(n1), mode="editor",
                              rewrites=[Rewrite(**rewrite) for rewrite in rewrites])
    assert out.read_bytes() == expected.data
    result = answer["result"]
    assert result["parts"] == [SECTION] and result["added"] == [] and result["maps"] == {}
    assert b'value="CHECKED"' in entries(out.read_bytes())[SECTION][1]
    assert {"part": SECTION, "kind": "changed", "tag": f"{{{HP}}}t", "text": "둘째 문단: 예산 재검토"} in [
        {key: placed[key] for key in ("part", "kind", "tag", "text")} for placed in result["placed"]]
    assert result["notes"] == expected.notes

    # A place the file changed at since: the conflict is told apart from a refusal, with its block.
    owner = splice_package(expected.data, zipped(n1), zipped(edited(n1, SECTION, "재검토", "확정")),
                           mode="editor").data
    with pytest.raises(SpliceConflict):
        splice_package(owner, expected.data, o, mode="file", pristine=o)
    # The editor's ids from an earlier save, and an undo with the pristine file, given in the job.
    (tmp_path / "known").mkdir()
    first = saved(o, n0, bold_last_word(n0, "7"))
    n2 = edited(bold_last_word(n0, "7"), SECTION, "<hp:t> 문단입니다.</hp:t>", "<hp:t> 문단이에요.</hp:t>")
    answer, out = run_worker(tmp_path / "known", first.data, zipped(bold_last_word(n0, "7")), zipped(n2),
                             known=first.maps)
    assert answer["result"]["maps"] == {"charPr": {"7": "3"}}
    assert '<hp:run charPrIDRef="3"><hp:t>마지막</hp:t></hp:run>'.encode() in entries(out.read_bytes())[SECTION][1]
    (tmp_path / "undo").mkdir()
    answer, out = run_worker(tmp_path / "undo", expected.data, expected.data, o, mode="file", pristine=o)
    assert answer["result"]["parts"] == [SECTION] and out.read_bytes() == o

    (tmp_path / "conflict").mkdir()
    answer, out = run_worker(tmp_path / "conflict", owner, expected.data, o, mode="file", pristine=o)
    assert answer["ref"] == "b2" and answer["text"] == "둘째 문단: 예산 확정"
    assert "changed since" in answer["conflict"] and not out.exists()


def numbering_added(n0: dict[str, bytes]) -> dict[str, bytes]:
    """The editor's output after the owner's first list item in a file without numbering: a new
    part, its relationship and content type, and the paragraph's numPr."""
    n1 = dict(n0)
    n1["word/numbering.xml"] = (
        f'{WORD_DECLARATION}<w:numbering {WORD_NAMESPACES}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0">'
        '<w:numFmt w:val="decimal"/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
        "</w:numbering>").encode()
    n1[RELS] = n0[RELS].replace(b"</Relationships>", f'<Relationship Id="rId9" Type="{RELATIONSHIPS}/numbering" '
                                                      'Target="numbering.xml"/></Relationships>'.encode())
    n1["[Content_Types].xml"] = n0["[Content_Types].xml"].replace(
        b"</Types>", b'<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-'
                     b'officedocument.wordprocessingml.numbering+xml"/></Types>')
    return edited(n1, DOCUMENT, "<w:r><w:t>Dear reader", '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/>'
                                                         "</w:numPr></w:pPr><w:r><w:t>Dear reader")


def dated(data: bytes) -> bytes:
    """*data* with every entry dated 2025-03-04 and given Unix file attributes, as written on Windows."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as archive:
        for info in source.infolist():
            again = zipfile.ZipInfo(info.filename, (2025, 3, 4, 5, 6, 8))
            again.compress_type, again.external_attr, again.create_system = info.compress_type, 0o100644 << 16, 0
            archive.writestr(again, source.read(info))
    return buffer.getvalue()


def test_a_new_part_goes_after_the_received_entries():
    o = dated(word_docx("<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p><w:p><w:r><w:t>Second</w:t></w:r></w:p>"))
    n0 = as_editor_writes(o)
    out = saved(o, n0, numbering_added(n0))
    assert out.added == ["word/numbering.xml"]
    assert out.parts == sorted(["[Content_Types].xml", DOCUMENT, RELS])
    received, written = entries(o), entries(out.data)
    assert list(written) == [*received, "word/numbering.xml"]
    for name, (info, payload) in received.items():
        kept = written[name][0]
        assert (kept.external_attr, kept.flag_bits, kept.date_time, kept.compress_type) == (
            info.external_attr, info.flag_bits, info.date_time, info.compress_type), name
        # The local header's flags too.
        assert out.data[kept.header_offset + 6:kept.header_offset + 8] == o[info.header_offset + 6:
                                                                            info.header_offset + 8], name
        if name not in out.parts:
            assert written[name][1] == payload, name
    new, first = written["word/numbering.xml"][0], next(iter(received.values()))[0]
    assert new.compress_type == zipfile.ZIP_DEFLATED
    # Dated and marked as the received entries are, so the same save gives the same bytes anywhere.
    assert (new.date_time, new.external_attr, new.create_system) == (
        first.date_time, first.external_attr, first.create_system) == ((2025, 3, 4, 5, 6, 8), 0o100644 << 16, 0)
    assert b'<w:numId w:val="1"/>' in written[DOCUMENT][1]
    # Undone, the document is the received one again; the part and its relationship stay, unused.
    undone = splice_package(out.data, out.data, o, mode="file", pristine=o)
    assert entries(undone.data)[DOCUMENT][1] == received[DOCUMENT][1]
    assert "word/numbering.xml" in entries(undone.data)


def bold_last_word(n0: dict[str, bytes], char: str) -> dict[str, bytes]:
    """rhwp's output after the owner made 마지막 bold: a new character shape under rhwp's own id."""
    header = n0[HEADER].decode()
    first = header[header.index('<hh:charPr id="0"'):header.index("</hh:charPr>") + len("</hh:charPr>")]
    count = header.count("<hh:charPr ")
    header = (header.replace(f'<hh:charProperties itemCnt="{count}">', f'<hh:charProperties itemCnt="{count + 1}">')
              .replace("</hh:charProperties>", first.replace('id="0"', f'id="{char}"').replace(
                  "<hh:underline", "<hh:bold/><hh:underline", 1) + "</hh:charProperties>"))
    n1 = {**n0, HEADER: header.encode()}
    return edited(n1, SECTION, '<hp:run charPrIDRef="0"><hp:t>마지막 문단입니다.</hp:t></hp:run>',
                  f'<hp:run charPrIDRef="{char}"><hp:t>마지막</hp:t></hp:run>'
                  '<hp:run charPrIDRef="0"><hp:t> 문단입니다.</hp:t></hp:run>')


def test_ids_an_earlier_save_made_are_kept_by_the_next():
    o = hangul_sample()
    n0 = as_editor_writes(o)
    n1 = bold_last_word(n0, "7")  # rhwp numbers the new look 7; the file's next is 3
    first = saved(o, n0, n1)
    assert first.maps == {"charPr": {"7": "3"}}
    assert first.parts == [HEADER, SECTION]
    section = entries(first.data)[SECTION][1]
    assert '<hp:run charPrIDRef="3"><hp:t>마지막</hp:t></hp:run>'.encode() in section and b'charPrIDRef="7"' not in section

    # The next save of the same editor session types into that paragraph; the editor still says 7.
    n2 = edited(n1, SECTION, "<hp:t> 문단입니다.</hp:t>", "<hp:t> 문단이에요.</hp:t>")
    second = saved(first.data, n1, n2, known=first.maps)
    assert second.maps == first.maps and second.parts == [SECTION]
    assert entries(second.data)[HEADER][1] == entries(first.data)[HEADER][1]
    section = entries(second.data)[SECTION][1]
    assert '<hp:run charPrIDRef="3"><hp:t>마지막</hp:t></hp:run>'.encode() in section and "문단이에요".encode() in section
    # Without the map the editor's 7 names nothing in the file: refused, not written.
    with pytest.raises(ReceivedFileError, match="Contents/section0.xml charPrIDRef=7"):
        saved(first.data, n1, n2)
    # Undone, the section is the received one again; the look appended stays in the header, unused.
    undone = splice_package(first.data, first.data, o, mode="file", pristine=o)
    assert entries(undone.data)[SECTION][1] == entries(o)[SECTION][1]
    assert b'<hh:charPr id="3"' in entries(undone.data)[HEADER][1]


def test_a_style_id_an_earlier_save_moved_is_kept_by_the_next():
    styles = ('<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
              '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>')
    o = word_docx("<w:p><w:r><w:t>Dear reader</w:t></w:r></w:p>", styles=styles)
    n0 = as_editor_writes(o)
    n0[STYLES] = n0[STYLES].replace(b'<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/>'
                                    b"</w:style>", b"")  # the editor keeps no style nothing uses
    n1 = edited(n0, STYLES, "</w:styles>", '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="Mine"/>'
                                           "<w:rPr><w:b/></w:rPr></w:style></w:styles>")
    n1 = edited(n1, DOCUMENT, "<w:r><w:t>Dear", '<w:pPr><w:pStyle w:val="Heading2"/></w:pPr><w:r><w:t>Dear')
    first = saved(o, n0, n1)
    assert first.maps == {"styleId": {"Heading2": "Heading2-2"}}
    assert b'<w:pStyle w:val="Heading2-2"/>' in entries(first.data)[DOCUMENT][1]
    second = saved(first.data, n1, edited(n1, DOCUMENT, "Dear reader", "Dear readers"), known=first.maps)
    document = entries(second.data)[DOCUMENT][1]
    assert b'<w:pStyle w:val="Heading2-2"/>' in document and b"Dear readers" in document
    assert second.parts == [DOCUMENT]


def test_only_references_the_file_did_not_already_leave_dangling_refuse():
    # PR 3's Word sample names a PlaceholderText style it does not define; a save is not refused for it.
    o = word_sample()
    n0 = as_editor_writes(o)
    assert saved(o, n0, edited(n0, DOCUMENT, "Closing paragraph", "Last paragraph")).parts == [DOCUMENT]
    n1 = edited(n0, DOCUMENT, "<w:r><w:t>Closing", '<w:pPr><w:pStyle w:val="Missing"/></w:pPr><w:r><w:t>Closing')
    with pytest.raises(ReceivedFileError, match="word/document.xml w:pStyle=Missing"):
        saved(o, n0, n1)


def test_a_relationship_the_editor_numbered_otherwise_is_not_written():
    """The file has a second picture relationship, rId11. The editor calls the picture rId11 and
    the other rId10, in both of its outputs, so its relationships part does not change between
    them. It also drops the spelling mark in the picture's paragraph, so typing there writes the
    paragraph whole from its output, whose rId11 is the file's other picture. A picture named by
    the header's relationship is refused as naming nothing of its kind."""
    parts = parts_of(word_sample())
    picture = b'<w:r><w:t xml:space="preserve">A picture: '
    parts[DOCUMENT] = parts[DOCUMENT].replace(picture, b'<w:proofErr w:type="spellStart"/>' + picture)
    parts[RELS] = parts[RELS].replace(b"</Relationships>", f'<Relationship Id="rId11" Type="{RELATIONSHIPS}/image" '
                                      'Target="media/b.png"/></Relationships>'.encode())
    parts["word/media/b.png"] = sample_png()
    o = zipped(parts)
    plain = as_editor_writes(o)
    plain[DOCUMENT] = plain[DOCUMENT].replace(b'<w:proofErr w:type="spellStart"/>', b"")
    n0 = dict(plain)
    n0[RELS] = n0[RELS].replace(b'Id="rId11"', b'Id="swap"').replace(b'Id="rId10"', b'Id="rId11"').replace(
        b'Id="swap"', b'Id="rId10"')
    n0 = edited(n0, DOCUMENT, 'r:embed="rId10"', 'r:embed="rId11"')
    n1 = edited(n0, DOCUMENT, "A picture: ", "A small picture: ")
    with pytest.raises(ReceivedFileError, match="relationship rId11, which the editor numbers as the file does not"):
        saved(o, n0, n1)
    header = edited(plain, DOCUMENT, 'r:embed="rId10"', 'r:embed="rId3"')
    with pytest.raises(ReceivedFileError, match=r"^the save would leave word/document.xml r:embed=rId3 naming "
                                                r"nothing "):
        saved(o, header, edited(header, DOCUMENT, "A picture: ", "A small picture: "))
    # Numbered as the file numbers them, the same edit is written, the picture still the file's.
    out = saved(o, plain, edited(plain, DOCUMENT, "A picture: ", "A small picture: "))
    document = entries(out.data)[DOCUMENT][1]
    assert b"A small picture: " in document and b'r:embed="rId10"' in document and b"proofErr" not in document


def test_rewrites_write_check_boxes_and_delete_rows_in_the_files_own_form():
    o = word_sample()
    n = zipped(as_editor_writes(o))
    out = splice_package(o, n, n, mode="editor", rewrites=[Rewrite("checkbox", name="동의", checked=True),
                                                           Rewrite("checkbox", name="Check", checked=True)])
    document = entries(out.data)[DOCUMENT][1].decode()
    assert '<w14:checked w14:val="1"/>' in document and "<w:t>☒</w:t>" in document
    assert '<w:checkBox><w:sizeAuto/><w:default w:val="0"/><w:checked w:val="1"/></w:checkBox>' in document
    assert zip_report(o, out.data)["changed"] == [DOCUMENT] and out.parts == [DOCUMENT]
    # A box already in the state asked for writes nothing (a legacy box unticked by its default too).
    for name in ("동의", "Check"):
        unticked = Rewrite("checkbox", name=name, checked=False)
        assert splice_package(o, n, n, mode="editor", rewrites=[unticked]).data is o
    with pytest.raises(ReceivedFileError, match="no check box named '없음'"):
        splice_package(o, n, n, mode="editor", rewrites=[Rewrite("checkbox", name="없음", checked=True)])

    # The last row (a merged cell's continuation and F) goes; the row that starts the merge does not.
    out = splice_package(o, n, n, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=2, text="F")])
    document = entries(out.data)[DOCUMENT][1].decode()
    assert document.count("<w:tr ") == 2 and ">F<" not in document and ">D<" in document
    # Found in the main document wherever the package lists it.
    parts = parts_of(o)
    first = zipped({"word/header1.xml": parts.pop("word/header1.xml"), **parts})
    out = splice_package(first, n, n, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=2, text="F")])
    assert entries(out.data)[DOCUMENT][1].decode().count("<w:tr ") == 2
    with pytest.raises(ReceivedFileError, match="row 1 of table 0 .* starts a merged cell"):
        splice_package(o, n, n, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=1, text="CD")])
    pictured = word_docx('<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc><w:p><w:r>'
                         '<w:drawing><wp:inline><wp:extent cx="1" cy="1"/></wp:inline></w:drawing></w:r></w:p></w:tc>'
                         '</w:tr></w:tbl><w:p/>')
    p = zipped(as_editor_writes(pictured))
    with pytest.raises(ReceivedFileError, match="row 1 of table 0 .* a drawing"):
        splice_package(pictured, p, p, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=1, text="")])
    alone = word_docx('<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A</w:t></w:r></w:p></w:tc></w:tr></w:tbl><w:p/>')
    a = zipped(as_editor_writes(alone))
    with pytest.raises(ReceivedFileError, match="row 0 of table 0 \\('A'\\) is the table's only row"):
        splice_package(alone, a, a, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=0, text="A")])
    # The row's text says which row the agent meant: a row text that disagrees refuses.
    with pytest.raises(ReceivedFileError, match="row 2 of table 0 reads 'F', not 'CD'"):
        splice_package(o, n, n, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=2, text="CD")])
    with pytest.raises(ReceivedFileError, match="a row deletion needs the row's text"):
        splice_package(o, n, n, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=2)])
    for bad in (Rewrite("checkbox", name="동의", checked="false"), Rewrite("delete_row", table=True, row=0, text="")):
        with pytest.raises(ReceivedFileError, match="rewrite"):
            splice_package(o, n, n, mode="editor", rewrites=[bad])
    twice = parts_of(o)
    agree = '<w:sdt><w:sdtPr><w:alias w:val="동의"/>'.encode()
    box = re.search(re.escape(agree) + rb".*?</w:sdt>", twice[DOCUMENT]).group(0)
    twice[DOCUMENT] = twice[DOCUMENT].replace(box, box + box)
    t = zipped(twice)
    with pytest.raises(ReceivedFileError, match="the file has 2 check boxes named '동의'"):
        splice_package(t, t, t, mode="editor", rewrites=[Rewrite("checkbox", name="동의", checked=True)])

    hangul = hangul_sample()
    h = zipped(as_editor_writes(hangul))
    for name in ("동의", "agree"):
        out = splice_package(hangul, h, h, mode="editor", rewrites=[Rewrite("checkbox", name=name, checked=True)])
        section = entries(out.data)[SECTION][1]
        assert '<hp:checkBtn caption="동의" value="CHECKED" name="agree"'.encode() in section
        assert zip_report(hangul, out.data)["changed"] == [SECTION]
    with pytest.raises(ReceivedFileError, match="a Hangul table row"):
        splice_package(hangul, h, h, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=1, text="41")])


def table(*rows: str) -> str:
    return ('<w:tbl><w:tblPr><w:tblW w:w="0" w:type="auto"/></w:tblPr><w:tblGrid><w:gridCol w:w="4000"/></w:tblGrid>'
            + "".join(rows) + "</w:tbl>")


def row(text: str) -> str:
    return f"<w:tr><w:tc><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:tc></w:tr>"


def control(inner: str) -> str:
    return f'<w:sdt><w:sdtPr><w:alias w:val="s"/></w:sdtPr><w:sdtContent>{inner}</w:sdtContent></w:sdt>'


def test_tables_and_rows_are_counted_as_the_editor_counts_them():
    """As eigenpal 2.46.0 counts them (measured): the body's tables in order, a table inside a
    content control included and a table nested in a cell not; a table's rows, a row inside a
    content control not (getTableRows lists r0, r2, and deleteRows at 1 deletes r2)."""
    rows = word_docx(table(row("r0"), control(row("r1")), row("r2")) + "<w:p/>")
    r = zipped(as_editor_writes(rows))
    out = splice_package(rows, r, r, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=1, text="r2")])
    assert re.findall(rb"<w:t>(r\d)</w:t>", entries(out.data)[DOCUMENT][1]) == [b"r0", b"r1"]
    with pytest.raises(ReceivedFileError, match="row 1 of table 0 reads 'r2', not 'r1'"):
        splice_package(rows, r, r, mode="editor", rewrites=[Rewrite("delete_row", table=0, row=1, text="r1")])

    tables = word_docx(table(row("A0"), row("A1")) + "<w:p/>" + control(table(row("B0"), row("B1"))) + "<w:p/>"
                       + table(row("C0"), row("C1"), "<w:tr><w:tc>" + table(row("N0")) + "<w:p/></w:tc></w:tr>")
                       + "<w:p/>")
    t = zipped(as_editor_writes(tables))
    out = splice_package(tables, t, t, mode="editor", rewrites=[Rewrite("delete_row", table=1, row=0, text="B0")])
    assert b"B0" not in entries(out.data)[DOCUMENT][1] and b"C0" in entries(out.data)[DOCUMENT][1]
    with pytest.raises(ReceivedFileError, match="row 0 of table 1 reads 'B0', not 'C0'"):
        splice_package(tables, t, t, mode="editor", rewrites=[Rewrite("delete_row", table=1, row=0, text="C0")])
    with pytest.raises(ReceivedFileError, match="the file has no row 0 in table 3"):
        splice_package(tables, t, t, mode="editor", rewrites=[Rewrite("delete_row", table=3, row=0, text="N0")])


def test_the_editors_output_must_be_a_file_of_the_same_format():
    word, hangul = word_sample(), hangul_sample()
    with pytest.raises(ReceivedFileError, match="the editor's output after the edit is not a .docx file"):
        splice_package(word, word, hangul, mode="editor")
    with pytest.raises(ReceivedFileError, match="the editor's output before the edit cannot be read: not a .docx"):
        splice_package(word, b"not a zip", word, mode="editor")


def recompressed(data: bytes, level: int) -> bytes:
    """*data* with every deflated entry compressed at *level*, its ZipInfo otherwise as it was."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as source, zipfile.ZipFile(buffer, "w") as archive:
        for info in source.infolist():
            archive.writestr(info, source.read(info), compresslevel=level)
    return buffer.getvalue()


@pytest.mark.parametrize("build, part, old, new", [
    (hangul_sample, SECTION, "예산 검토", "예산 재검토"),
    (word_sample, DOCUMENT, "plain ending", "changed ending"),
], ids=["hangul", "word"])
def test_undo_in_file_mode_gives_the_received_file_back(build, part, old, new):
    # Compressed otherwise than zipfile compresses a part it writes, as Word and Hangul compress.
    received = recompressed(build(), 1)
    n0 = as_editor_writes(received)
    after = saved(received, n0, edited(n0, part, old, new)).data
    assert splice_package(after, after, received, mode="file", pristine=received).data == received


def test_undo_puts_back_a_deleted_paragraph_holding_a_field():
    """An agent batch deleted the paragraph holding the 누름틀 성명 (a deleted paragraph may take
    its field with it). Undo writes it back from html-mcp's own file, which the editor-mode rules,
    refusing a new paragraph holding a field, would not allow."""
    received = hangul_sample()
    n0 = as_editor_writes(received)
    section = n0[SECTION].decode()
    start = section.rindex("<hp:p ", 0, section.index('name="성명"'))
    n1 = {**n0, SECTION: (section[:start] + section[section.index("</hp:p>", start) + len("</hp:p>"):]).encode()}
    after = saved(received, n0, n1).data
    assert "성명".encode() not in entries(after)[SECTION][1]
    assert splice_package(after, after, received, mode="file", pristine=received).data == received


SETTINGS = "word/settings.xml"


def with_settings(o: bytes) -> bytes:
    """*o* with a word/settings.xml, as Word writes one."""
    parts = parts_of(o)
    parts[SETTINGS] = f'{WORD_DECLARATION}<w:settings {WORD_NAMESPACES}><w:zoom w:percent="100"/></w:settings>'.encode()
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
        b"</Types>", b'<Override PartName="/word/settings.xml" ContentType="application/vnd.openxmlformats-'
                     b'officedocument.wordprocessingml.settings+xml"/></Types>')
    return zipped(parts)


def test_a_change_to_a_part_html_mcp_does_not_write_is_refused_by_name():
    """The owner's track changes, protection or document title land in parts the splice neither
    grafts nor merges: the save is refused naming the part, never answered "nothing changed".
    No real editor export changed such a part on its own (the editors' habits list is empty)."""
    word = with_settings(word_sample())
    n0 = as_editor_writes(word)
    tracked = edited(n0, SETTINGS, "</w:settings>", '<w:trackRevisions/><w:documentProtection w:edit="readOnly" '
                                                   'w:enforcement="1"/></w:settings>')
    for n1 in (tracked, edited(tracked, DOCUMENT, "plain ending", "changed ending")):
        with pytest.raises(ReceivedFileError, match="the editor changed word/settings.xml"):
            saved(word, n0, n1)
    # The editor dropping the part is a change too.
    with pytest.raises(ReceivedFileError, match="the editor took word/settings.xml out"):
        saved(word, n0, {name: data for name, data in edited(n0, DOCUMENT, "plain ending", "changed ending").items()
                         if name != SETTINGS})
    with pytest.raises(ReceivedFileError, match="the editor changed docProps/core.xml"):
        saved(word, n0, edited(n0, "docProps/core.xml", "<dc:title/>", "<dc:title>New title</dc:title>"))
    # Written otherwise but the same to a reader: kept as received, the edit beside it written.
    requoted = edited(n0, SETTINGS, 'w:percent="100"', "w:percent='100'")
    out = saved(word, n0, edited(requoted, DOCUMENT, "plain ending", "changed ending"))
    assert out.parts == [DOCUMENT] and entries(out.data)[SETTINGS][1] == entries(word)[SETTINGS][1]

    hangul = hangul_sample()
    n0 = as_editor_writes(hangul)
    for name, old, new in (("Preview/PrvText.txt", "", "공문 제목"), ("Contents/content.hpf", "tester", "rhwp"),
                           ("settings.xml", 'pos="0"', 'pos="4"')):
        n1 = {**n0, name: n0[name] + new.encode()} if not old else edited(n0, name, old, new)
        refused = ("^Contents/content.hpf: the editor changed the file's details or its list of parts, " if
                   name == "Contents/content.hpf" else f"^the editor changed {re.escape(name)}, ")
        with pytest.raises(ReceivedFileError, match=refused):
            saved(hangul, n0, n1)

    # A part html-mcp knows nothing of, changed or taken away by the editor, is refused by name;
    # so is a part the editor has and the file has not, changed between its outputs.
    other = zipped({**parts_of(word), "word/people.xml": f"{WORD_DECLARATION}<w15:people {WORD_NAMESPACES}/>".encode()})
    n0 = as_editor_writes(other)
    with pytest.raises(ReceivedFileError, match="word/people.xml"):
        saved(other, n0, edited(n0, "word/people.xml", "/>", "><w15:person/></w15:people>"))
    with pytest.raises(ReceivedFileError, match="word/people.xml"):
        saved(other, n0, {name: data for name, data in n0.items() if name != "word/people.xml"})
    n0 = {**as_editor_writes(word), "word/extra.xml": f"{WORD_DECLARATION}<w:x {WORD_NAMESPACES}/>".encode()}
    with pytest.raises(ReceivedFileError, match="the editor changed word/extra.xml, a part the file does not have"):
        saved(word, n0, edited(n0, "word/extra.xml", "/>", "><w:y/></w:x>"))


def test_an_outsize_part_is_refused_before_it_is_parsed(tmp_path):
    """A 57 MiB part that zips to tens of KiB (package.py's XML budgets) is refused at once, in a
    process of its own, without the gigabytes parsing it would take. "At once" is measured against
    the same splice without that part, run just before on the same machine: a loaded runner slows
    both."""
    word = word_sample()
    n0 = as_editor_writes(word)
    n1 = edited(n0, DOCUMENT, "plain ending", "changed ending")
    (tmp_path / "plain").write_bytes(zipped(n1))
    n1["docProps/app.xml"] = b"<Properties>" + b"<a/>" * (57 * 1024 * 1024 // 4) + b"</Properties>"
    data = zipped(n1)
    assert len(data) < 200 * 1024
    for name, payload in (("o", word), ("n0", zipped(n0)), ("n1", data)):
        (tmp_path / name).write_bytes(payload)
    job = {"do": "splice", "mode": "editor", "o": str(tmp_path / "o"), "n0": str(tmp_path / "n0"),
           "n1": str(tmp_path / "n1"), "out": str(tmp_path / "out")}
    plain = {**job, "n1": str(tmp_path / "plain"), "out": str(tmp_path / "plain-out")}
    # Each in a process of its own, so the refusal's peak is its own.
    script = ("import json, sys, time\n"
              "from html_mcp_web.received import worker\n"
              "from tests.received import peak_mib\n"
              "start = time.perf_counter()\n"
              "answer = worker.run(json.loads(sys.argv[1]))\n"
              "print(json.dumps({'answer': answer, 'seconds': time.perf_counter() - start, 'peak': peak_mib()}))\n")

    def timed(spliced: dict) -> dict:
        finished = subprocess.run([sys.executable, "-X", "utf8", "-c", script, json.dumps(spliced)], cwd=REPO,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        return json.loads(finished.stdout)

    baseline = timed(plain)
    assert "result" in baseline["answer"], baseline
    report = {**timed(job), "baseline": baseline["seconds"]}
    assert "refused" in report["answer"] and "docProps/app.xml" in report["answer"]["refused"], report
    assert not (tmp_path / "out").exists()
    # About 0.3 s here, the plain splice about as long; parsing the part first takes many times that.
    assert report["seconds"] < max(2.0, 3 * report["baseline"]), report
    assert_peak_under(str(report["peak"]), 400, f"the refusal took {report['peak']} MiB")


def failing_open_check(monkeypatch, o: bytes) -> None:
    import types

    import hwpx

    monkeypatch.setattr(hwpx, "validate_editor_open_safety", lambda data: types.SimpleNamespace(
        blocking_package_errors=() if data is o else ("a new error",), reopen_ok=True, reopen_error=None))


def test_a_file_the_checks_refuse_is_not_written(monkeypatch, tmp_path):
    from html_mcp_web.received import export, worker

    hangul = hangul_sample()
    n0 = as_editor_writes(hangul)
    n1 = edited(n0, SECTION, "예산 검토", "예산 재검토")
    with monkeypatch.context() as patch:
        failing_open_check(patch, hangul)
        with pytest.raises(ReceivedFileError, match="the hwpx failed Hangul's open check: \\('a new error',\\)"):
            saved(hangul, n0, n1)
    word = word_sample()
    m0 = as_editor_writes(word)
    m1 = edited(m0, DOCUMENT, "plain ending", "changed ending")
    import docx

    def unreadable(stream):
        raise ValueError("no main part")

    with monkeypatch.context() as patch:
        patch.setattr(docx, "Document", unreadable)
        with pytest.raises(ReceivedFileError, match="does not reopen in python-docx \\(no main part\\)"):
            saved(word, m0, m1)
        # The worker, run here so the stand-in holds, answers the refusal and writes nothing.
        for name, payload in (("o", word), ("n0", zipped(m0)), ("n1", zipped(m1))):
            (tmp_path / name).write_bytes(payload)
        answer = worker.run({"do": "splice", "mode": "editor", "o": str(tmp_path / "o"), "n0": str(tmp_path / "n0"),
                             "n1": str(tmp_path / "n1"), "out": str(tmp_path / "out")})
        assert "python-docx" in answer["refused"] and not (tmp_path / "out").exists()

    # A writer that changed a part the save does not reach is caught by the mutation report.
    kept = export.keep_zip_info

    def changing(received: bytes, data: bytes) -> bytes:
        from hwpx.patch import rewrite_package_parts

        written = kept(received, data)
        return rewrite_package_parts(written, {"docProps/app.xml": entries(written)["docProps/app.xml"][1] + b" "})

    monkeypatch.setattr(export, "keep_zip_info", changing)
    with pytest.raises(ReceivedFileError, match="would change parts the save does not reach"):
        saved(word, m0, m1)


def test_a_hangul_save_adds_only_a_picture_its_list_of_parts_names():
    hangul = hangul_sample()
    n0 = as_editor_writes(hangul)
    with pytest.raises(ReceivedFileError, match=r"^the editor added BinData/image2.png, which the package's list of "
                                                r"parts does not name; nothing was saved$"):
        saved(hangul, n0, {**n0, "BinData/image2.png": sample_png()})
    with pytest.raises(ReceivedFileError, match=r"^the editor added Contents/extra.xml, a part a save cannot add to a "
                                                r"Hangul file; nothing was saved$"):
        saved(hangul, n0, {**n0, "Contents/extra.xml": b"<a/>"})


def with_a_picture(n0: dict[str, bytes], name: str, media_type: str, data: bytes) -> dict[str, bytes]:
    """The Hangul editor's output with a second picture, image2, before the sample's own."""
    first = re.search(rb"<hp:pic .*?</hp:pic>", n0[SECTION], re.DOTALL)[0]
    item = f'<opf:item id="image2" href="{name}" media-type="{media_type}" isEmbeded="1"/></opf:manifest>'.encode()
    return {**n0, name: data, MANIFEST: n0[MANIFEST].replace(b"</opf:manifest>", item),
            SECTION: n0[SECTION].replace(first, first.replace(b'"image1"', b'"image2"') + first)}


@pytest.mark.parametrize("ending, media_type, data, named, kind", [
    ("jpg", "image/jpeg", sample_png(), "png", "image/png"),
    ("PNG", "image/png", sample_png(), "PNG", "image/png"),
    ("png", "image/png", b"\xff\xd8\xff\xe0 a photo", "jpg", "image/jpeg"),
    ("octet-stream", "application/octet-stream", b"GIF89a drawing", "gif", "image/gif")])
def test_a_hangul_picture_is_named_by_its_bytes(ending, media_type, data, named, kind):
    """Catches: a PNG whose file was called a JPEG refused, with every save after it; an item that names
    another part or kind than the file has; the save after it told of a part the file lacks."""
    hangul = hangul_sample()
    n0 = as_editor_writes(hangul)
    n1 = with_a_picture(n0, f"BinData/image2.{ending}", media_type, data)
    done = saved(hangul, n0, n1).data
    parts = parts_of(done)
    assert set(parts) - set(parts_of(hangul)) == {f"BinData/image2.{named}"}
    assert parts[f"BinData/image2.{named}"] == data
    item, = [one for one in etree.fromstring(parts[MANIFEST]).iter("{*}item") if one.get("id") == "image2"]
    assert (item.get("href"), item.get("media-type")) == (f"BinData/image2.{named}", kind)
    assert parts[SECTION].count(b'binaryItemIDRef="image2"') == 1

    # The editor keeps its own name: typing, then taking the picture out and back in, is saved as before.
    typed = edited(n1, SECTION, "예산 검토", "예산 재검토")
    after = saved(done, n1, typed).data
    assert "예산 재검토".encode() in parts_of(after)[SECTION] and set(parts_of(after)) == set(parts)
    without = edited(n0, SECTION, "예산 검토", "예산 재검토")
    gone = saved(after, typed, without).data
    assert parts_of(gone)[SECTION].count(b"<hp:pic ") == 1
    back = saved(gone, without, typed).data
    assert parts_of(back)[SECTION] == parts_of(after)[SECTION] and set(parts_of(back)) == set(parts)


RED, BLUE, GREEN = (sample_png() + colour for colour in (b"red", b"blue", b"green"))


def pictured(pictures: list[tuple[str, bytes]]) -> dict[str, bytes]:
    """The parts of a Hangul file with these pictures (each one's item and bytes), listed and shown in order."""
    parts = parts_of(hangul_sample())
    first = re.search(rb"<hp:pic .*?</hp:pic>", parts[SECTION], re.DOTALL)[0]
    item = re.search(rb'<opf:item id="image1"[^>]*/>', parts[MANIFEST])[0]
    del parts["BinData/image1.png"]
    parts[SECTION] = parts[SECTION].replace(first, b"".join(
        first.replace(b'"image1"', f'"{name}"'.encode()) for name, _ in pictures))
    parts[MANIFEST] = parts[MANIFEST].replace(item, b"".join(
        item.replace(b"image1", name.encode()) for name in dict(pictures)))
    return {**parts, **{f"BinData/{name}.png": data for name, data in pictures}}


def showing(parts: dict[str, bytes]) -> list[bytes]:
    """The bytes of each picture the section shows."""
    items = {item.get("id"): item.get("href") for item in etree.fromstring(parts[MANIFEST]).iter("{*}item")}
    return [parts[items[image.get("binaryItemIDRef")]] for image in etree.fromstring(parts[SECTION]).iter("{*}img")]


@pytest.mark.parametrize("names", [("image1", "image3"), ("image2", "image1"), ("photo", "BIN0001")])
def test_a_hangul_file_that_numbers_its_pictures_its_own_way_takes_others(names):
    """rhwp writes the pictures it opened as image1, image2, ... in the order of their list. Catches: a new
    picture refused, with every save after it, where the file has one of its number; a copy of a picture that
    shows another one in the file."""
    file = zipped(pictured([(names[0], RED), (names[1], BLUE)]))
    shown = [("image1", RED), ("image2", BLUE)]
    n0, n1, n2, n3 = (as_editor_writes(zipped(pictured(pictures))) for pictures in (
        shown, [("image3", GREEN), *shown], [("image3", GREEN), *shown, shown[0]], [("image3", GREEN), shown[1]]))
    for before, after in ((n0, n1), (n1, n2), (n2, n3), (n3, n1)):
        file = saved(file, before, after).data
        assert showing(parts_of(file)) == showing(after)
    assert len([name for name in parts_of(file) if name.startswith("BinData/")]) == 3


def test_an_object_the_editor_writes_in_other_bytes_is_known_by_its_item():
    file = zipped(pictured([("image1", RED), ("ole2", b"an OLE object")]))
    n0, n1 = (as_editor_writes(zipped(pictured(pictures))) for pictures in (
        [("image1", RED), ("ole2", b"the same object")],
        [("image2", GREEN), ("image1", RED), ("ole2", b"the same object")]))
    done = parts_of(saved(file, n0, n1).data)
    assert showing(done) == [GREEN, RED, b"an OLE object"] and set(done) - set(parts_of(file)) == {"BinData/image2.png"}


def test_a_hangul_picture_put_in_after_another_was_taken_back_is_saved():
    """rhwp gives the number of a picture undone to the next. Catches: the save, and every one after it, refused."""
    file = zipped(pictured([("image1", RED)]))
    n0, n1, n2 = (as_editor_writes(zipped(pictured(pictures))) for pictures in (
        [("image1", RED)], [("image1", RED), ("image2", BLUE)], [("image1", RED), ("image2", GREEN)]))
    for before, after in ((n0, n1), (n1, n2), (n2, n1)):
        file = saved(file, before, after).data
        assert showing(parts_of(file)) == showing(after)


def test_a_hangul_picture_put_in_the_place_of_another_is_saved():
    """One deleted and the next put in between two saves, and one put into an empty frame. Catches: a change
    to a picture, which a save refuses, and every save after it."""
    file = zipped(pictured([("image1", RED), ("", GREEN)]))
    empty = parts_of(file)
    del empty["BinData/.png"]
    empty[MANIFEST] = re.sub(rb'<opf:item id=""[^>]*/>', b"", empty[MANIFEST])
    n0 = as_editor_writes(zipped(empty))
    n1 = as_editor_writes(zipped(pictured([("image2", BLUE), ("image3", GREEN)])))
    done = parts_of(saved(zipped(empty), n0, n1).data)
    assert showing(done) == [BLUE, GREEN] and "BinData/image1.png" in done
    # A picture made larger is still a change that is not written.
    larger = {**n0, SECTION: n0[SECTION].replace(b'<hp:sz width="7200"', b'<hp:sz width="9000"', 1)}
    with pytest.raises(ReceivedFileError, match="the editor changed a picture"):
        saved(zipped(empty), n0, larger)


def test_a_hangul_picture_that_is_none_is_refused_whatever_its_name():
    hangul = hangul_sample()
    n0 = as_editor_writes(hangul)
    svg = b"<svg xmlns='http://www.w3.org/2000/svg'/>"
    for name, data in (("image2.jpg", b"RIFF    WEBPVP8 "), ("image2.png", svg), ("image2.svg", svg),
                       ("image2.bmp", b"BM      ")):
        with pytest.raises(ReceivedFileError, match="^the editor added BinData/image2"):
            saved(hangul, n0, with_a_picture(n0, f"BinData/{name}", "image/png", data))


def test_check_written_reopens_word_files():
    o = word_sample()
    broken = parts_of(o)
    broken["_rels/.rels"] = broken["_rels/.rels"].replace(b'Target="word/document.xml"', b'Target="word/missing.xml"')
    with pytest.raises(ReceivedFileError, match="Word"):
        check_written(zipped(broken), o, "docx")
    check_written(o, o, "docx")
    check_written(hangul_sample(), hangul_sample(), "hwpx")


# Task 3b: the everyday edits, whole packages as eigenpal 2.46.0 and rhwp 0.9.2 wrote them in real
# headless saves of the samples (the parts n1 changes, with the XML each wrote).

PNG_DEFAULT = 'ContentType="image/png"'


def imported(data: bytes):
    from html_mcp_web.received.docx_import import import_docx
    from html_mcp_web.received.hwpx_import import import_hwpx
    from html_mcp_web.received.package import Package

    package = Package.open(data)
    return (import_hwpx if package.format == "hwpx" else import_docx)(package, "t")


def test_a_hyperlink_a_new_table_and_a_new_picture_are_written_into_a_word_file():
    from tests.test_received_rules import NEW_PICTURE, NEW_TABLE

    o = word_sample()
    n0 = as_editor_writes(o)
    # setHyperlink: a relationship, the Hyperlink style eigenpal adds, the run split.
    link = edited(n0, DOCUMENT, "<w:t>A centred paragraph about the budget.</w:t></w:r>",
                  '<w:t xml:space="preserve">A centred paragraph about the </w:t></w:r><w:hyperlink '
                  f'xmlns:r="{R_NS}" r:id="rId11" w:history="1"><w:r><w:rPr><w:rStyle w:val="Hyperlink"/></w:rPr>'
                  "<w:t>budget</w:t></w:r></w:hyperlink><w:r><w:t>.</w:t></w:r>")
    link = edited(link, RELS, "</Relationships>", f'<Relationship Id="rId11" Target="https://example.com/a" '
                  f'TargetMode="External" Type="{RELATIONSHIPS}/hyperlink"/></Relationships>')
    link = edited(link, STYLES, "</w:styles>", '<w:style w:styleId="Hyperlink" w:type="character"><w:name '
                  'w:val="Hyperlink"/><w:rPr><w:color w:val="0563C1"/><w:u w:val="single"/></w:rPr></w:style>'
                  "</w:styles>")
    out = saved(o, n0, link)
    assert out.parts == [STYLES, RELS, DOCUMENT] or sorted(out.parts) == sorted([STYLES, RELS, DOCUMENT])
    assert b'r:id="rId11"' in entries(out.data)[DOCUMENT][1]
    shown = imported(out.data)
    assert "budget" in shown.html and any("1 link" in line for line in shown.report)
    # A bookmark's link, and one to a bookmark the file does not have.
    anchored = edited(n0, DOCUMENT, "<w:t>Closing paragraph of the letter.</w:t></w:r>",
                      '<w:t xml:space="preserve">Closing paragraph of the </w:t></w:r><w:hyperlink w:anchor="mark">'
                      "<w:r><w:t>letter.</w:t></w:r></w:hyperlink>")
    assert b'w:anchor="mark"' in entries(saved(o, n0, anchored).data)[DOCUMENT][1]
    with pytest.raises(ReceivedFileError, match="^the save would leave word/document.xml w:anchor=nowhere naming "):
        saved(o, n0, edited(anchored, DOCUMENT, 'w:anchor="mark"', 'w:anchor="nowhere"'))
    # The bookmarked paragraph deleted while the file's own link names it: the link is left as Word
    # leaves it, since the save did not write it.
    linked = parts_of(saved(o, n0, anchored).data)
    later = as_editor_writes(zipped(linked))
    root = etree.fromstring(later[DOCUMENT])
    marked = next(root.iter(f"{{{W}}}bookmarkStart")).getparent()
    marked.getparent().remove(marked)
    unmarked = {**later, DOCUMENT: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)}
    assert b"bookmarked text" not in entries(saved(zipped(linked), later, unmarked).data)[DOCUMENT][1]
    # A link in the header to the document's bookmark, the document itself unchanged.
    headed = edited(n0, "word/header1.xml", "<w:t>Letterhead text</w:t></w:r>",
                    '<w:t>Letterhead </w:t></w:r><w:hyperlink w:anchor="mark"><w:r><w:t>text</w:t></w:r></w:hyperlink>')
    assert saved(o, n0, headed).parts == ["word/header1.xml"]

    # insertTable after "Closing paragraph": the paragraph split around the table.
    table = edited(n0, DOCUMENT, "<w:t>Closing paragraph of the letter.</w:t></w:r></w:p>",
                   "<w:t>Closing paragraph</w:t></w:r></w:p>"
                   + NEW_TABLE.replace(f" xmlns:w='{W}' xmlns:w14='{W14}'", "")
                   + '<w:p><w:r><w:t xml:space="preserve"> of the letter.</w:t></w:r></w:p>')
    out = saved(o, n0, table)
    assert out.parts == [DOCUMENT] and changed_blocks(o, out.data, DOCUMENT, "docx") == [13, 14, 15]
    assert "<table" in imported(out.data).html.split("Closing paragraph", 1)[1]

    # insertInlinePicture after "Closing": its part, relationship, Override and the drawing.
    picture = edited(n0, DOCUMENT, "<w:t>Closing paragraph of the letter.</w:t>",
                     "<w:t>Closing</w:t>" + NEW_PICTURE.replace("{id}", "2").replace("'", '"')
                     + '<w:t xml:space="preserve"> paragraph of the letter.</w:t>')
    picture = edited(picture, RELS, "</Relationships>", f'<Relationship Id="rId11" Target="media/image1.png" '
                     f'Type="{RELATIONSHIPS}/image"/></Relationships>')
    picture = edited(picture, "[Content_Types].xml", "</Types>",
                     '<Override ContentType="image/png" PartName="/word/media/image1.png"/></Types>')
    picture["word/media/image1.png"] = sample_png()
    out = saved(o, n0, picture)
    assert out.added == ["word/media/image1.png"] and list(entries(out.data))[-1] == "word/media/image1.png"
    import docx
    assert len(docx.Document(io.BytesIO(out.data)).inline_shapes) == 2
    assert [found.get("id") for found in etree.fromstring(entries(out.data)[DOCUMENT][1]).iter(
        "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr")] == ["1", "2"]
    # Undone by html-mcp (file mode), the document comes back as received; the part stays, unused.
    undone = splice_package(out.data, out.data, o, mode="file", pristine=o)
    assert entries(undone.data)[DOCUMENT][1] == entries(o)[DOCUMENT][1]
    assert "word/media/image1.png" in entries(undone.data)
    # The header's first picture: a relationships part the editor adds whole, its relationships
    # checked as any other (an image linked from outside is refused).
    headed = edited(n0, "word/header1.xml", "<w:t>Letterhead text</w:t>",
                    "<w:t>Letterhead text</w:t>" + NEW_PICTURE.replace("{id}", "5").replace("'", '"'))
    headed = edited(headed, "[Content_Types].xml", "</Types>",
                    '<Override ContentType="image/png" PartName="/word/media/image1.png"/></Types>')
    headed["word/media/image1.png"] = sample_png()
    rels = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/'
            f'2006/relationships"><Relationship Id="rId11" Type="{RELATIONSHIPS}/image" Target="{{}}"/>'
            "</Relationships>")
    headed["word/_rels/header1.xml.rels"] = rels.format("media/image1.png").encode()
    assert saved(o, n0, headed).added == ["word/media/image1.png", "word/_rels/header1.xml.rels"]
    outside = {**headed, "word/_rels/header1.xml.rels": rels.format("http://example.com/a.png").replace(
        "/>", ' TargetMode="External"/>', 1).encode()}
    with pytest.raises(ReceivedFileError, match=r"^word/_rels/header1.xml.rels: the editor added a link rId11 to "
                                                r"http://example.com/a.png, an outside address a save cannot add; "):
        saved(o, n0, outside)
    template = {**n0, "word/_rels/settings.xml.rels": rels.format("file:///x.dotm").replace(
        "/image", "/attachedTemplate").encode()}
    with pytest.raises(ReceivedFileError, match=r"a link of a kind a save cannot add \(attachedTemplate\)"):
        saved(o, n0, edited(template, DOCUMENT, "plain ending", "changed ending"))
    # A picture that is not one is refused before anything is written.
    with pytest.raises(ReceivedFileError, match=r"^the editor added word/media/image1.png, which is not the picture "):
        saved(o, n0, {**picture, "word/media/image1.png": b"<script/>"})


R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def test_a_new_picture_and_a_new_font_are_written_into_a_hangul_file():
    from tests.test_received_rules import RHWP_PICTURE

    o = hangul_sample()
    n0 = as_editor_writes(o)
    # insertPicture in 마지막 문단입니다.: BinData/image2.png, its item in content.hpf, the hp:pic.
    picture = edited(n0, SECTION, "<hp:t>마지막 문단입니다.</hp:t>",
                     "<hp:t>마지막</hp:t>" + RHWP_PICTURE.replace(f" xmlns:hp='{HP}'", "").replace(
                         " xmlns:hc='http://www.hancom.co.kr/hwpml/2011/core'", "") + "<hp:t> 문단입니다.</hp:t>")
    picture = edited(picture, "Contents/content.hpf", "</opf:manifest>",
                     '<opf:item id="image2" href="BinData/image2.png" media-type="image/png" isEmbeded="1"/>'
                     "</opf:manifest>")
    picture["BinData/image2.png"] = sample_png()
    out = saved(o, n0, picture)
    assert sorted(out.parts) == ["Contents/content.hpf", SECTION] and out.added == ["BinData/image2.png"]
    import hwpx
    check = hwpx.validate_editor_open_safety(out.data)
    assert check.reopen_ok and not check.blocking_package_errors
    assert any("2 pictures" in line for line in imported(out.data).report)  # the file's and the new one
    with pytest.raises(ReceivedFileError, match=r"^the editor added BinData/image2.png, which the package's list of "):
        saved(o, n0, {**picture, "Contents/content.hpf": n0["Contents/content.hpf"]})
    with pytest.raises(ReceivedFileError, match=r"^the save would leave Contents/section0.xml binaryItemIDRef=image3 "):
        saved(o, n0, edited(picture, SECTION, "binaryItemIDRef='image2'", "binaryItemIDRef='image3'"))

    # applyCharFormat fontName 나눔명조 on 마지막: a font in each language and a charPr naming it.
    font = n0[HEADER].decode()
    for language in ("HANGUL", "LATIN", "HANJA", "JAPANESE", "OTHER", "SYMBOL", "USER"):
        font = re.sub(rf'(<hh:fontface lang="{language}" fontCnt=")1(">.*?)</hh:fontface>',
                      r'\g<1>2\g<2><hh:font id="1" face="나눔명조" type="TTF" isEmbedded="0"/></hh:fontface>', font)
    entry = re.search(r'<hh:charPr id="0".*?</hh:charPr>', font).group(0).replace('id="0"', 'id="3"')
    entry = re.sub(r"<hh:fontRef [^>]*/>", '<hh:fontRef hangul="1" latin="1" hanja="1" japanese="1" other="1" '
                   'symbol="1" user="1"/>', entry)
    font = font.replace('<hh:charProperties itemCnt="3">', '<hh:charProperties itemCnt="4">').replace(
        "</hh:charProperties>", entry + "</hh:charProperties>")
    named = edited({**n0, HEADER: font.encode()}, SECTION, '<hp:run charPrIDRef="0"><hp:t>마지막 문단입니다.</hp:t>',
                   '<hp:run charPrIDRef="3"><hp:t>마지막</hp:t></hp:run><hp:run charPrIDRef="0"><hp:t> 문단입니다.</hp:t>')
    out = saved(o, n0, named)
    header = entries(out.data)[HEADER][1].decode()
    assert header.count('face="나눔명조"') == 7 and 'fontCnt="2"' in header
    assert re.search(r'<hh:charPr id="3"[^>]*shadeColor="none"', header)  # the file's form, not rhwp's


def test_a_change_to_a_table_the_file_refers_into_names_the_block():
    o = hangul_sample()
    n0 = as_editor_writes(o)
    restyled = edited(edited(n0, HEADER, 'name="바탕글"', 'name="본문"'), SECTION, "예산 검토", "예산 재검토")
    with pytest.raises(ReceivedFileError, match=r"^b2 \('둘째 문단: 예산 검토'\): the editor changed the styles in "
                                                r"Contents/header.xml, which html-mcp cannot write into the file yet; "
                                                r"nothing was saved$"):
        saved(o, n0, restyled)
    with pytest.raises(ReceivedFileError, match=r"^Contents/header.xml: the editor changed the styles, "):
        saved(o, n0, edited(n0, HEADER, 'name="바탕글"', 'name="본문"'))
    word = word_sample()
    n0 = as_editor_writes(word)
    with pytest.raises(ReceivedFileError, match=r"^b1 \('Dear reader, this paragraph has a bold w'\): the editor "
                                                r"changed style Normal, which the file already has in "
                                                r"word/styles.xml, "):
        saved(word, n0, edited(edited(n0, STYLES, '<w:name w:val="Normal"/>', '<w:name w:val="Body"/>'),
                               DOCUMENT, "plain ending", "changed ending"))


def test_a_content_part_of_any_name_is_counted_before_it_is_parsed(monkeypatch):
    """A received Word file may name its header word/header1.bin (its content type says what it
    is), which the package's XML budget does not read as XML: its tags are counted before the
    known ids are applied to it, which parses it."""
    parts = parts_of(word_sample())
    parts["word/header1.bin"] = parts.pop("word/header1.xml")
    parts[RELS] = parts[RELS].replace(b'Target="header1.xml"', b'Target="header1.bin"')
    parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(b"/word/header1.xml", b"/word/header1.bin")
    o = zipped(parts)
    n0 = as_editor_writes(o)
    n1 = {**n0, "word/header1.bin": n0["word/header1.bin"].replace(b"</w:hdr>", b"<w:p/>" * 250_001 + b"</w:hdr>")}
    from html_mcp_web.received import registry

    def parsed(*args):
        raise AssertionError("parsed before its tags were counted")

    monkeypatch.setattr(registry, "remap", parsed)
    with pytest.raises(ReceivedFileError, match=r"^word/header1.bin is too large to save from the editor"):
        saved(o, n0, n1, known={"styleId": {"A": "B"}})


def test_the_xml_parts_of_a_version_are_read_under_one_budget_of_bytes(monkeypatch):
    """The bytes every XML part of one version holds are summed: the part that would pass the
    budget is read no further than it allows, and once the budget is spent the next part is
    refused before it is read."""
    from html_mcp_web.received import package as limits

    o = word_sample()
    n = zipped(as_editor_writes(o))
    sizes = [(name, len(payload)) for name, (_, payload) in entries(o).items() if name.endswith((".xml", ".rels"))]
    spent = sum(size for _, size in sizes[:2])
    monkeypatch.setattr(limits, "MAX_PACKAGE_XML_BYTES", spent + sizes[2][1] // 2)
    with pytest.raises(ReceivedFileError, match=rf"^{re.escape(sizes[2][0])}: ZIP member exceeds uncompressed size"):
        splice_package(o, n, n, mode="editor", rewrites=[Rewrite("checkbox", name="동의", checked=True)])
    monkeypatch.setattr(limits, "MAX_PACKAGE_XML_BYTES", spent + sizes[2][1])
    with pytest.raises(ReceivedFileError, match=rf"^{re.escape(sizes[3][0])}: the XML parts of the file pass "
                                                rf"{spent + sizes[2][1]} bytes together, "):
        splice_package(o, n, n, mode="editor", rewrites=[Rewrite("checkbox", name="동의", checked=True)])


# Task 3b fix round: a deleted picture is written when it shows what the file's does.

def without_picture(parts: dict[str, bytes]) -> dict[str, bytes]:
    root = etree.fromstring(parts[DOCUMENT])
    drawing = next(root.iter(f"{{{W}}}drawing"))
    drawing.getparent().getparent().remove(drawing.getparent())
    return {**parts, DOCUMENT: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)}


def test_a_picture_is_deleted_when_the_editor_showed_the_files():
    o = word_sample()
    n0 = as_editor_writes(o)
    # The file's own picture, deleted by the owner.
    out = saved(o, n0, without_picture(n0))
    assert out.parts == [DOCUMENT] and b"<w:drawing" not in entries(out.data)[DOCUMENT][1]
    # The paragraph holding it deleted.
    root = etree.fromstring(n0[DOCUMENT])
    holder = next(root.iter(f"{{{W}}}drawing")).getparent().getparent()
    holder.getparent().remove(holder)
    gone = saved(o, n0, {**n0, DOCUMENT: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)})
    assert b"A picture: " not in entries(gone.data)[DOCUMENT][1]
    # The editor's picture there shows other bytes than the file's: not the same picture.
    other = {**n0, "word/media/a.png": sample_png().replace(b"IEND", b"IENE")}
    with pytest.raises(ReceivedFileError, match=r"^b12 \('A picture: '\): the editor changed a drawing, "):
        saved(o, other, without_picture(other))
    # A picture linked from outside the file is not deleted on the editor's word.
    linked = parts_of(o)
    linked[RELS] = linked[RELS].replace(b'Target="media/a.png"/>', b'Target="http://example.com/a.png" '
                                                                   b'TargetMode="External"/>')
    linked_o = zipped(linked)
    n0 = as_editor_writes(linked_o)
    with pytest.raises(ReceivedFileError, match="the editor changed a drawing, "):
        saved(linked_o, n0, without_picture(n0))


def test_a_picture_inserted_and_deleted_again_is_written():
    """The file already uses rId11 (a link), so the editor's rId11 for the new picture is the
    file's rId12: the next save, deleting it, reads the editor's picture through the editor's id."""
    from tests.test_received_rules import NEW_PICTURE

    parts = parts_of(word_sample())
    parts[RELS] = parts[RELS].replace(b"</Relationships>", f'<Relationship Id="rId11" Type="{RELATIONSHIPS}/'
                                      'hyperlink" Target="https://example.com" TargetMode="External"/>'
                                      "</Relationships>".encode())
    o = zipped(parts)
    n0 = as_editor_writes(o)
    n0[RELS] = n0[RELS].replace(b'Id="rId11"', b'Id="rId99"')  # the editor numbers the link otherwise
    picture = edited(n0, DOCUMENT, "<w:t>Closing paragraph of the letter.</w:t>",
                     "<w:t>Closing</w:t>" + NEW_PICTURE.replace("{id}", "2").replace("'", '"')
                     + '<w:t xml:space="preserve"> paragraph of the letter.</w:t>')
    picture = edited(picture, RELS, "</Relationships>", f'<Relationship Id="rId11" Target="media/image1.png" '
                     f'Type="{RELATIONSHIPS}/image"/></Relationships>')
    picture = edited(picture, "[Content_Types].xml", "</Types>",
                     '<Override ContentType="image/png" PartName="/word/media/image1.png"/></Types>')
    picture["word/media/image1.png"] = sample_png().replace(b"IEND", b"IENF")
    first = saved(o, n0, picture)
    assert first.maps == {"rId:word/document.xml": {"rId11": "rId12"}}
    gone = {**picture, DOCUMENT: n0[DOCUMENT]}
    later = splice_package(first.data, zipped(picture), zipped(gone), mode="editor", known=first.maps)
    assert entries(later.data)[DOCUMENT][1].count(b"<w:drawing") == 1


def test_a_hangul_picture_is_deleted_when_the_editor_showed_the_files():
    o = hangul_sample()
    n0 = as_editor_writes(o)
    root = etree.fromstring(n0[SECTION])
    pic = next(root.iter(f"{{{HP}}}pic"))
    pic.getparent().remove(pic)
    n1 = {**n0, SECTION: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)}
    out = saved(o, n0, n1)
    assert b"<hp:pic" not in entries(out.data)[SECTION][1]
    # As rhwp deletes one: the part and its item dropped too. The file keeps both, unused.
    dropped = {name: data for name, data in n1.items() if name != "BinData/image1.png"}
    dropped = edited(dropped, "Contents/content.hpf", '<opf:item id="image1" href="BinData/image1.png" '
                     'media-type="image/png" isEmbeded="1"/>', "")
    out = saved(o, n0, dropped)
    assert out.parts == [SECTION] and entries(out.data)["BinData/image1.png"][1] == entries(o)["BinData/image1.png"][1]
    other = {**n0, "BinData/image1.png": sample_png().replace(b"IEND", b"IENE")}
    with pytest.raises(ReceivedFileError, match="the editor changed a picture, "):
        saved(o, other, {**n1, "BinData/image1.png": other["BinData/image1.png"]})


def test_a_table_refusal_counts_tags_before_naming_the_block():
    o = hangul_sample()
    n0 = as_editor_writes(o)
    big = edited(edited(n0, HEADER, 'name="바탕글"', 'name="본문"'), SECTION, "</hs:sec>",
                 '<hp:p id="99" paraPrIDRef="0"/>' * 250_001 + "</hs:sec>")
    with pytest.raises(ReceivedFileError, match=r"^Contents/section0.xml is too large to save from the editor"):
        saved(o, n0, big)


# Tracked changes of a Hangul file, whose marks rhwp drops when it opens the file: it shows the
# words put in and the words struck out alike, as ordinary text.

MARKS = tuple(f"{{{HP}}}{name}" for name in ("insertBegin", "insertEnd", "deleteBegin", "deleteEnd"))


def as_rhwp_shows(o: bytes) -> dict[str, bytes]:
    """The received file as rhwp writes it back: no marks, and not the words struck out and hidden."""
    n0 = as_editor_writes(o)
    root = etree.fromstring(n0[SECTION])
    if b'type="Delete" date="2026-12-20T09:01:00Z" authorID="1" hide="1"' in n0[HEADER]:
        next(root.iter(MARKS[2])).tail = None
    etree.strip_tags(root, *MARKS, f"{{{HP}}}hyphen")
    return {**n0, SECTION: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)}


def changed(parts: dict[str, bytes], change) -> dict[str, bytes]:
    """*parts* with *change* made to the section's paragraphs, a list of the hs:sec's children."""
    root = etree.fromstring(parts[SECTION])
    change(root)
    return {**parts, SECTION: etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)}


def marks_of(data: bytes) -> list[bytes]:
    return re.findall(rb'<hp:(?:insert|delete)(?:Begin|End)[^>]*>', entries(data)[SECTION][1])


def join_to_previous(sec):
    sec[0].extend(list(sec[1]))
    sec.remove(sec[1])


def split(sec):
    """Enter pressed after '본문 '."""
    new = etree.fromstring(etree.tostring(sec[1]))
    text = sec[1][0][0].text
    sec[1][0][0].text, new[0][0].text = text[:3], text[3:]
    for run in list(sec[1])[1:]:
        sec[1].remove(run)
    sec.insert(2, new)


def delete_across(sec):
    """From the title's last word to the middle of the word put in."""
    sec[0][-1][-1].text = "공문"
    sec[1][0][0].text = sec[1][0][0].text.partition("넣은")[2]
    join_to_previous(sec)


def cut_and_paste(sec):
    sec.insert(4, sec[1])


def make_bold(sec):
    for run in sec[1]:
        run.set("charPrIDRef", "1")


REFUSED_CHANGE = (r"^b1 \('본문 지운말넣은말첫째 문단입니다\. 굵은 글자가 섞여 있습니다\. 덧붙인 말'\): the save would lose or change a "
                  r"tracked change there, which the editor does not show; accept or reject it in the page's Changes panel "
                  r"first; nothing was saved$")


@pytest.mark.parametrize("hide", [0, 1])
def test_typing_beside_a_tracked_change_is_refused(hide):
    o = tracked_hwpx(hide)
    n0 = as_rhwp_shows(o)
    for old, new in (("첫째 문단", "첫 번째 문단"), ("본문 ", "이 본문 "), ("넣은말", "넣은 말"), ("덧붙인", "더한")):
        with pytest.raises(ReceivedFileError, match=REFUSED_CHANGE):
            saved(o, n0, edited(n0, SECTION, old, new))


@pytest.mark.parametrize("hide", [0, 1])
@pytest.mark.parametrize("change", [join_to_previous, split, lambda sec: sec.remove(sec[1]), delete_across,
                                    cut_and_paste, make_bold],
                         ids=["joined", "split", "deleted", "deleted_across", "cut_and_pasted", "made_bold"])
def test_no_edit_loses_a_tracked_change(change, hide):
    o = tracked_hwpx(hide)
    n0 = as_rhwp_shows(o)
    with pytest.raises(ReceivedFileError, match=REFUSED_CHANGE):
        saved(o, n0, changed(n0, change))


def join_the_next(sec):
    sec[1].extend(list(sec[2]))
    sec.remove(sec[2])


def break_the_page_before(sec):
    sec[1].set("pageBreak", "1")


@pytest.mark.parametrize("change", [
    lambda sec: setattr(sec[2][0][0], "text", "둘째 문단: 예산 재검토"),
    lambda sec: setattr(sec[1][1][0], "text", "두꺼운"),
    join_the_next, break_the_page_before, lambda sec: sec.remove(sec[2]), lambda sec: sec.remove(sec[5]),
], ids=["next_paragraph", "a_run_without_marks", "next_joined", "page_break", "next_deleted", "table_deleted"])
def test_an_edit_that_reaches_no_tracked_change_keeps_them(change):
    o = tracked_hwpx()
    n0 = as_rhwp_shows(o)
    assert "지운말넣은말".encode() in n0[SECTION]
    out = saved(o, n0, changed(n0, change)).data
    assert len(marks_of(o)) == 6 and marks_of(out) == marks_of(o)
    assert entries(out)[SECTION][1] != entries(o)[SECTION][1]
    assert entries(out)[HEADER][1] == entries(o)[HEADER][1]


def test_an_edit_away_from_a_hidden_deletion_keeps_it():
    o = tracked_hwpx(hide=1)
    n0 = as_rhwp_shows(o)
    assert "지운말".encode() not in n0[SECTION]
    out = saved(o, n0, edited(n0, SECTION, "예산 검토", "예산 재검토")).data
    assert marks_of(out) == marks_of(o) and "지운말".encode() in entries(out)[SECTION][1]


def tracked(text: str, id: int, kind: str = "delete") -> str:
    return f'<hp:{kind}Begin Id="{id}" TcId="{id}"/>{text}<hp:{kind}End Id="{id}" TcId="{id}"/>'


def with_change_at(place: str) -> bytes:
    """hangul_sample() with a struck-out word before the text *place*."""
    parts = parts_of(hangul_sample())
    return zipped(edited(parts, SECTION, f"<hp:t>{place}", f"<hp:t>{tracked('지운말', 1)}{place}"))


@pytest.mark.parametrize("place, block", [("서울", "t5"), ("머리말 글", "b0"), ("꼬리말 글", "b0"), ("각주 글", "b7")],
                         ids=["cell", "header", "footer", "footnote"])
def test_a_tracked_change_is_kept_wherever_it_stands(place, block):
    o = with_change_at(place)
    n0 = as_rhwp_shows(o)
    with pytest.raises(ReceivedFileError, match=rf"^{block} \(.*a tracked change there"):
        saved(o, n0, edited(n0, SECTION, place, place + " 더"))
    # Beside it, in the block that holds it: another cell, the title, the noted text.
    beside = {"t5": "주소", "b0": "공문 제목", "b7": "각주가 있는"}[block]
    out = saved(o, n0, edited(n0, SECTION, beside, beside + " 더")).data
    assert (beside + " 더").encode() in entries(out)[SECTION][1] and marks_of(out) == marks_of(o)


def test_a_row_holding_a_tracked_change_stays_and_another_goes():
    o = with_change_at("서울")
    n0 = as_rhwp_shows(o)

    def without_row(row: int):
        def change(sec):
            table = next(sec.iter(f"{{{HP}}}tbl"))
            rows = table.findall(f"{{{HP}}}tr")
            table.remove(rows[row])
            table.set("rowCnt", "2")
            for number, kept in enumerate(table.findall(f"{{{HP}}}tr")):
                for address in kept.iter(f"{{{HP}}}cellAddr"):
                    address.set("rowAddr", str(number))
        return changed(n0, change)

    with pytest.raises(ReceivedFileError, match=r"^t5 \(.*a tracked change there"):
        saved(o, n0, without_row(2))
    assert marks_of(saved(o, n0, without_row(0)).data) == marks_of(o)


def hangul_paragraphs(*paragraphs: str) -> bytes:
    """hangul_sample() with *paragraphs* (their runs) in place of its last one, from b8 on."""
    parts = parts_of(hangul_sample())
    section = parts[SECTION].decode()
    last = section.rindex("<hp:p ")
    body = "".join(_sample_p(30 + number, runs) for number, runs in enumerate(paragraphs))
    return zipped({**parts, SECTION: (section[:last] + body + "</hs:sec>").encode()})


def test_one_of_two_marks_of_a_change_is_not_lost():
    """Hangul writes a change that covers two paragraphs as two pairs of marks with one TcId."""
    o = hangul_paragraphs(*(_sample_run(f"<hp:t>{name} {tracked(name + ' 말', 4)} 뒤</hp:t>") for name in ("가", "나")))
    n0 = as_rhwp_shows(o)
    for name, block in (("가", "b8"), ("나", "b9")):
        with pytest.raises(ReceivedFileError, match=rf"^{block} \('{name} {name} 말 뒤'\): .*a tracked change there"):
            saved(o, n0, edited(n0, SECTION, f"{name} {name} 말", f"{name} {name} 새 말"))
    # The same words struck out twice under one TcId, one of them lost.
    o = hangul_paragraphs(*[_sample_run(f"<hp:t>{tracked('같은 말', 4)} 뒤</hp:t>")] * 2)
    n0 = as_rhwp_shows(o)
    for index in (8, 9):
        with pytest.raises(ReceivedFileError, match=rf"^b{index} \('같은 말 뒤'\): .*a tracked change there"):
            saved(o, n0, changed(n0, lambda sec: setattr(sec[index][0][0], "text", "같은 말 뒤에")))


def test_a_change_inside_another_is_kept_with_it():
    o = hangul_paragraphs(_sample_run(f"<hp:t>앞 {tracked('밖 ' + tracked('안', 5, 'insert') + ' 밖', 4)} 뒤</hp:t>"),
                          _sample_run("<hp:t>다음</hp:t>"))
    n0 = as_rhwp_shows(o)
    with pytest.raises(ReceivedFileError, match=r"^b8 \('앞 밖 안 밖 뒤'\): .*a tracked change there"):
        saved(o, n0, edited(n0, SECTION, "앞 밖", "앞에 밖"))
    assert marks_of(saved(o, n0, edited(n0, SECTION, "다음", "그다음")).data) == marks_of(o)


def test_words_typed_inside_a_change_that_spans_runs_or_paragraphs_are_refused():
    """A run or a paragraph between the two marks of a change shows no mark of its own: words typed
    there would be struck out, or taken for the other author's, though every mark is kept."""
    begin, end = '<hp:deleteBegin Id="4" TcId="4"/>', '<hp:deleteEnd Id="4" TcId="4"/>'
    runs = hangul_paragraphs(_sample_run(f"<hp:t>앞 {begin}지운 </hp:t>") + _sample_run("<hp:t>굵은</hp:t>", "1")
                             + _sample_run(f"<hp:t> 말{end} 뒤</hp:t>") + _sample_run("<hp:t> 바깥</hp:t>", "1"))
    n0 = as_rhwp_shows(runs)
    typed = edited(n0, SECTION, '<hp:run charPrIDRef="1"><hp:t>굵은</hp:t></hp:run><hp:run charPrIDRef="0"><hp:t> 말',
                   '<hp:run charPrIDRef="1"><hp:t>굵게 쓴</hp:t></hp:run><hp:run charPrIDRef="0"><hp:t> 말')
    with pytest.raises(ReceivedFileError, match=r"^b8 \('앞 지운 굵은 말 뒤 바깥'\): .*a tracked change there"):
        saved(runs, n0, typed)
    assert "바깥쪽".encode() in entries(saved(runs, n0, edited(n0, SECTION, " 바깥", " 바깥쪽")).data)[SECTION][1]
    plain = changed(n0, lambda sec: sec[8][1].set("charPrIDRef", "0"))  # a look between them loses nothing
    assert marks_of(saved(runs, n0, plain).data) == marks_of(runs)

    paragraphs = hangul_paragraphs(*(_sample_run(f"<hp:t>{text}</hp:t>") for text in (
        f"앞 {begin}지운", "가운데", f"말{end} 뒤", "다음")))
    n0 = as_rhwp_shows(paragraphs)

    def new_after(index: int):
        def change(sec):
            new = etree.fromstring(etree.tostring(sec[index]))
            new[0][0].text = "새 문단"
            sec.insert(index + 1, new)
        return changed(n0, change)

    for n1 in (edited(n0, SECTION, "가운데", "한가운데"), new_after(9), changed(n0, lambda sec: sec.remove(sec[9]))):
        with pytest.raises(ReceivedFileError, match=r"^b8 \('앞 지운'\): .*a tracked change there"):
            saved(paragraphs, n0, n1)
    for n1 in (edited(n0, SECTION, "다음", "그다음"), new_after(10)):
        assert marks_of(saved(paragraphs, n0, n1).data) == marks_of(paragraphs)


def test_a_mark_without_its_other_half_holds_only_itself():
    o = hangul_paragraphs(_sample_run('<hp:t>앞 <hp:insertBegin Id="4" TcId="4"/>말</hp:t>'),
                          _sample_run("<hp:t>다음</hp:t>"))
    n0 = as_rhwp_shows(o)
    assert marks_of(saved(o, n0, edited(n0, SECTION, "다음", "그다음")).data) == marks_of(o)
    with pytest.raises(ReceivedFileError, match=r"^b8 \('앞 말'\): .*a tracked change there"):
        saved(o, n0, edited(n0, SECTION, "앞 말", "앞 새 말"))


def test_an_editor_that_keeps_the_marks_may_move_them_but_not_drop_them():
    o = tracked_hwpx()
    n0 = as_editor_writes(o)
    out = saved(o, n0, changed(n0, cut_and_paste)).data
    assert marks_of(out) == marks_of(o) and out != o
    for change in (lambda sec: sec.remove(sec[1]), lambda sec: etree.strip_tags(sec[1], *MARKS)):
        with pytest.raises(ReceivedFileError, match=REFUSED_CHANGE):
            saved(o, n0, changed(n0, change))


def test_undo_in_file_mode_takes_back_a_tracked_change_and_gives_a_lost_one_back():
    before = tracked_hwpx()
    proposed = zipped(edited(parts_of(before), SECTION, "예산 검토", f"{tracked('예산', 9)} 검토"))
    # A batch that put a tracked change in, undone: that one goes, the others stay.
    assert splice_package(proposed, proposed, before, mode="file", pristine=before).data == before
    later = zipped(edited(parts_of(proposed), SECTION, "마지막 문단", "맨 마지막 문단"))
    undone = splice_package(later, proposed, before, mode="file").data
    assert marks_of(undone) == marks_of(before) and "맨 마지막".encode() in entries(undone)[SECTION][1]
    # A batch an earlier version saved without the marks, undone: they come back.
    lost = zipped(changed(parts_of(before), lambda sec: etree.strip_tags(sec, *MARKS)))
    assert marks_of(splice_package(lost, lost, before, mode="file").data) == marks_of(before)


HYPHEN = "<hp:t>전자<hp:hyphen/>결재 문서</hp:t>"


@pytest.mark.parametrize("change", [
    lambda sec: setattr(sec[8][0][0], "text", "전자결재 새 문서"),
    lambda sec: (sec[7].append(sec[8][0]), sec.remove(sec[8])),
    lambda sec: sec.remove(sec[8]),
], ids=["typed_beside", "joined_to_the_paragraph_before", "deleted"])
def test_a_paragraph_with_a_dropped_hyphen_is_refused(change):
    """rhwp drops hp:hyphen, a hyphen the reader sees, when it opens the file."""
    o = hangul_paragraphs(_sample_run(HYPHEN), _sample_run("<hp:t>다음</hp:t>"))
    n0 = as_rhwp_shows(o)
    assert b"hyphen" not in n0[SECTION]
    with pytest.raises(ReceivedFileError, match=r"^b8 \('전자결재 문서'\): the save would lose a hyphen Hangul placed, "
                                                r"which the editor does not show; nothing was saved$"):
        saved(o, n0, changed(n0, change))
    out = entries(saved(o, n0, edited(n0, SECTION, "다음", "그다음")).data)[SECTION][1].decode()
    assert HYPHEN in out and "그다음" in out


KEPT = ('<hp:tab width="4000" leader="0" type="1"/>', "<hp:lineBreak/>", "<hp:nbSpace/>", "<hp:fwSpace/>",
        '<hp:markpenBegin color="#FFFF00"/>', "<hp:markpenEnd/>", '<hp:titleMark ignore="0"/>')


def test_what_rhwp_keeps_inside_a_text_is_still_written():
    o = hangul_paragraphs(_sample_run("<hp:t>앞" + "말".join(KEPT) + " 뒤</hp:t>"), _sample_run("<hp:t>다음</hp:t>"))
    n0 = as_rhwp_shows(o)
    out = entries(saved(o, n0, edited(n0, SECTION, " 뒤", " 바로 뒤")).data)[SECTION][1].decode()
    assert " 바로 뒤" in out and all(out.count(element) == 1 for element in KEPT)

    def without_tab(sec):  # one the editor shows is the owner's to delete
        tab = next(sec[8].iter(f"{{{HP}}}tab"))
        sec[8][0][0].text += tab.tail
        sec[8][0][0].remove(tab)
    out = entries(saved(o, n0, changed(n0, without_tab)).data)[SECTION][1].decode()
    assert "<hp:tab" not in out and all(element in out for element in KEPT[1:])
    assert "다음" not in entries(saved(o, n0, changed(n0, lambda sec: sec.remove(sec[9]))).data)[SECTION][1].decode()
    assert saved(o, n0, changed(n0, lambda sec: sec.remove(sec[8]))).parts == [SECTION]


def test_a_word_picture_deleted_with_its_only_image_is_written():
    """The page's Word editor drops a deleted picture's image and relationship when nothing else
    uses the image. The file keeps both, unused."""
    o = word_sample()
    n0 = as_editor_writes(o)
    n1 = {name: data for name, data in without_picture(n0).items() if name != "word/media/a.png"}
    n1 = edited(n1, RELS, re.search(r'<Relationship [^>]*media/a.png[^>]*/>', n1[RELS].decode()).group(), "")
    out = saved(o, n0, n1)
    after = entries(out.data)
    assert out.parts == [DOCUMENT] and b"<w:drawing" not in after[DOCUMENT][1]
    assert after["word/media/a.png"][1] == entries(o)["word/media/a.png"][1] and after[RELS][1] == entries(o)[RELS][1]
    # The image taken while the picture stays is no deletion the owner made: the picture keeps it.
    kept = saved(o, n0, edited({name: data for name, data in n0.items() if name != "word/media/a.png"}, DOCUMENT,
                               "plain ending", "changed ending"))
    assert b"<w:drawing" in entries(kept.data)[DOCUMENT][1] and "word/media/a.png" in entries(kept.data)


def test_another_part_the_editor_took_is_still_refused():
    o = zipped({**parts_of(word_sample()), "word/people.xml": f'<w:people xmlns:w="{W}"/>'.encode()})
    n0 = as_editor_writes(o)
    n1 = {name: data for name, data in edited(n0, DOCUMENT, "plain ending", "changed ending").items()
          if name != "word/people.xml"}
    with pytest.raises(ReceivedFileError, match="^the editor took word/people.xml out of the file, "):
        saved(o, n0, n1)


# A Hangul table's height, which the editor counts anew


def hangul_table(height: int, rows: tuple[int, ...] = (1000, 1000, 1000), added: int = 0, **words: str) -> bytes:
    """The Hangul sample with its table *height* high and its rows' cells as high as *rows*, *added* copies of
    the last row after it, and each of *words* (a cell's text) replaced, as rhwp writes them: typing raises
    hp:sz's height to what the text takes and leaves hp:cellSz; a dragged row changes hp:cellSz, and with it
    or with a new row the table's height is the sum of its rows."""
    data = hangul_sample()
    text = parts_of(data)[SECTION].decode("utf-8")
    start, end = text.index("<hp:tbl"), text.index("</hp:tbl>")
    head, *lines = text[start:end].replace('height="2000"', f'height="{height}"', 1).split("<hp:tr>")
    lines = [line.replace('<hp:cellSz width="1000" height="1000"/>', f'<hp:cellSz width="1000" height="{row}"/>')
             for line, row in zip(lines, rows, strict=True)]
    lines += [lines[-1].replace('rowAddr="2"', f'rowAddr="{3 + number}"') for number in range(added)]
    table = "<hp:tr>".join([head.replace('rowCnt="3"', f'rowCnt="{3 + added}"'), *lines])
    for old, new in words.items():
        table = table.replace(f">{old}<", f">{new}<", 1)
    return zipped({**parts_of(data), SECTION: (text[:start] + table + text[end:]).encode("utf-8")})


def table_height(data: bytes) -> str:
    return etree.fromstring(parts_of(data)[SECTION]).find(f".//{{{HP}}}tbl/{{{HP}}}sz").get("height")


@pytest.mark.parametrize("now, then, step, height", [
    # The reader typed, and the agent set a cell or added a row: each only counted.
    (hangul_table(3846, 이름="성함"), hangul_table(3000), hangul_table(4128, 서울="부산"), "3846"),
    (hangul_table(3846, 이름="성함"), hangul_table(3000), hangul_table(4000, added=1), "3846"),
    (hangul_table(3846, 이름="성함"), hangul_table(0), hangul_table(3846, 서울="부산"), "3846"),
    # The reader dragged a row, taller or lower, and the step only counted.
    (hangul_table(8000, (6000, 1000, 1000)), hangul_table(3000), hangul_table(3846, 서울="부산"), "8000"),
    (hangul_table(2000, (400, 1000, 600)), hangul_table(3000), hangul_table(3846, 서울="부산"), "2000"),
    # Its rows shared out anew, their sum as before.
    (hangul_table(3000, (400, 1000, 1600)), hangul_table(3000), hangul_table(3846, 서울="부산"), "3000"),
    # A height given to the table alone.
    (hangul_table(12000), hangul_table(3000), hangul_table(3846, 서울="부산"), "12000"),
    # A save that added a row and dragged one, on a file that only counted.
    (hangul_table(3846, 나이="연령"), hangul_table(3000), hangul_table(9000, (6000, 1000, 1000), added=1), "9000"),
    # The same, to a height another row has already.
    (hangul_table(5000, (1000, 2000, 1000), 나이="연령"), hangul_table(4000, (1000, 2000, 1000)),
     hangul_table(6000, (2000, 2000, 1000), added=1), "6000"),
    # A row added beside rows of unlike heights, none of them dragged.
    (hangul_table(5000, (1000, 2000, 1000), 나이="연령"), hangul_table(4000, (1000, 2000, 1000)),
     hangul_table(5500, (1000, 2000, 1000), added=1), "5000"),
])
def test_a_table_height_only_counted_gives_way_to_one_that_was_set(now, then, step, height):
    """Catches: a save or a batch refused for a height nobody set; one counted put over one set."""
    out = splice_package(now, then, step, mode="file").data
    assert table_height(out) == height
    texts = parts_of(out)[SECTION].decode("utf-8")
    for version in (now, step):
        given = parts_of(version)[SECTION].decode("utf-8")
        assert all(word in texts for word in ("성함", "부산", "연령") if word in given)


def test_two_heights_set_for_one_table_are_a_conflict():
    now, then = hangul_table(8000, (6000, 1000, 1000)), hangul_table(3000)
    with pytest.raises(SpliceConflict, match="changed since"):
        splice_package(now, then, hangul_table(7000, (1000, 1000, 4000), added=1), mode="file")
    now, then = hangul_table(5000, (1000, 2000, 2000)), hangul_table(4000, (1000, 2000, 1000))
    with pytest.raises(SpliceConflict, match="changed since"):
        splice_package(now, then, hangul_table(6000, (2000, 2000, 1000), added=1), mode="file")


def test_an_undo_gives_a_table_its_height_back():
    before, after = hangul_table(3000), hangul_table(4000, added=1)
    table = re.compile(rb"<hp:tbl.*</hp:tbl>", re.S)
    out = splice_package(after, after, before, mode="file").data
    assert table.search(parts_of(out)[SECTION])[0] == table.search(parts_of(before)[SECTION])[0]


def test_a_table_only_counted_since_is_no_change_of_the_owners():
    """rhwp keeps the height it counted when the words are taken back: nothing else tells the file from before."""
    now, then = hangul_table(3846), hangul_table(3000)
    section = parts_of(then)[SECTION].decode("utf-8")
    start = section.rindex("<hp:p ", 0, section.index("<hp:tbl"))
    end = section.index("</hp:p>", section.index("</hp:tbl>")) + len("</hp:p>")
    gone = zipped({**parts_of(then), SECTION: (section[:start] + section[end:]).encode("utf-8")})
    out = splice_package(now, then, gone, mode="file").data
    assert "<hp:tbl" not in parts_of(out)[SECTION].decode("utf-8")
    dragged = hangul_table(8000, (6000, 1000, 1000))
    with pytest.raises(SpliceConflict, match="changed since"):
        splice_package(dragged, then, gone, mode="file")
