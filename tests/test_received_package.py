import builtins
import io
import random
import socket
import struct
import subprocess
import sys
import warnings
import zipfile

import pytest

hwpx = pytest.importorskip("hwpx")

from lxml import etree  # noqa: E402

from html_mcp_web.received.address import (  # noqa: E402
    Address, element_at, format_address, parse_address, path_of)
from html_mcp_web.received import package as received_package  # noqa: E402
from html_mcp_web.received.package import (  # noqa: E402
    CONTENT_TYPES, Package, ReceivedFileError, convert_hwp, sniff)
from tests.received import SECT_PR, entries, hangul_hwpx, word_docx  # noqa: E402

MAIN = "word/document.xml"
FIRST_PARAGRAPH = (
    '<hp:p id="0" paraPrIDRef="0" styleIDRef="0" pageBreak="0" columnBreak="0" merged="0">'
    f'<hp:run charPrIDRef="0">{SECT_PR}<hp:ctrl><hp:colPr id="" type="NEWSPAPER" layout="LEFT" colCount="1" '
    'sameSz="1" sameGap="0"/></hp:ctrl></hp:run><hp:run charPrIDRef="0"><hp:t>가나</hp:t></hp:run></hp:p>')


def rewritten(data: bytes, name: str, payload: bytes) -> bytes:
    """*data* with the entry *name* holding *payload* instead."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for info, old in entries(data).values():
            archive.writestr(info, payload if info.filename == name else old)
    return buffer.getvalue()


def added(data: bytes, name: str, payload: bytes, method: int = zipfile.ZIP_DEFLATED) -> bytes:
    """*data* with one more entry *name* at its end, even one of a name it holds already."""
    buffer = io.BytesIO(data)
    with zipfile.ZipFile(buffer, "a") as archive:
        info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
        info.compress_type = method
        if name in archive.NameToInfo:
            del archive.NameToInfo[name]  # so zipfile writes the repeat without its warning
        archive.writestr(info, payload)
    return buffer.getvalue()


def encrypted(data: bytes, name: str) -> bytes:
    """*data* with the encryption flag set on the entry *name*, in its local and central headers."""
    raw = bytearray(data)
    local = entries(data)[name][0].header_offset
    struct.pack_into("<H", raw, local + 6, struct.unpack_from("<H", raw, local + 6)[0] | 1)
    central = raw.find(b"PK\x01\x02")
    while raw[central + 46:central + 46 + struct.unpack_from("<H", raw, central + 28)[0]] != name.encode():
        central = raw.find(b"PK\x01\x02", central + 4)
    struct.pack_into("<H", raw, central + 8, struct.unpack_from("<H", raw, central + 8)[0] | 1)
    assert zipfile.ZipFile(io.BytesIO(bytes(raw))).getinfo(name).flag_bits & 1
    return bytes(raw)


def test_the_helpers_write_files_word_and_hwpx_read():
    assert sniff(word_docx("<w:p/>")) == "docx"
    received = hangul_hwpx(FIRST_PARAGRAPH)
    assert sniff(received) == "hwpx"
    report = hwpx.validate_editor_open_safety(received)
    assert report.blocking_package_errors == ()
    assert report.reopen_ok, report.reopen_error
    package = Package.open(received)
    assert (package.format, package.main, package.sections) == ("hwpx", "Contents/section0.xml", ["Contents/section0.xml"])
    assert package.manifest()["section0"] == "Contents/section0.xml"
    assert list(entries(received))[:4] == ["mimetype", "version.xml", "Contents/header.xml", "Contents/section0.xml"]
    two = Package.open(hangul_hwpx(FIRST_PARAGRAPH, sections=["<hp:p/>"]))
    assert two.sections == ["Contents/section0.xml", "Contents/section1.xml"]
    word = Package.open(word_docx("<w:p/>"))
    assert (word.format, word.main, word.sections) == ("docx", MAIN, [MAIN])
    assert word.xml(MAIN) is word.xml(MAIN)


def test_addresses_round_trip():
    assert parse_address("/1/0/37", MAIN) == Address(MAIN, (1, 0, 37))
    assert parse_address("word/header1.xml#/0/1", MAIN) == Address("word/header1.xml", (0, 1))
    assert parse_address("word/header1.xml#/", MAIN) == Address("word/header1.xml", ())
    group = parse_address("/0/2/3-5", MAIN)
    assert (group.path, group.last) == ((0, 2, 3), 5)
    for text in ("/1/0/37", "word/header1.xml#/0/1", "word/header1.xml#/", "/0/2/3-5"):
        assert format_address(parse_address(text, MAIN), MAIN) == text
    for text in ("x", "/a", "/3-1", "", "/1//2", "/01", "#/1", "/-1", "/" + "9" * 5000, "/1-" + "9" * 5000):
        with pytest.raises(ReceivedFileError, match="is not an address"):
            parse_address(text, MAIN)
    root = etree.fromstring("<a><!-- c --><?pi x?><b/><c><d/><e/></c></a>")
    assert path_of(element_at(root, (1, 0))) == (1, 0)
    assert element_at(root, (1, 1)).tag == "e"
    assert path_of(root) == ()
    with pytest.raises(ReceivedFileError, match='"/1/2" is not an address'):
        element_at(root, (1, 2))


BASE = word_docx("<w:p/>")


@pytest.mark.parametrize("hostile, match", [
    pytest.param(lambda: added(BASE, "../evil.xml", b"<x/>"), "unsafe ZIP member path", id="parent-name"),
    pytest.param(lambda: added(BASE, "C:/evil.xml", b"<x/>"), "unsafe ZIP member path", id="drive-name"),
    pytest.param(lambda: added(BASE, MAIN, b"<x/>"), "more than one entry", id="duplicate"),
    pytest.param(lambda: added(BASE, "word/media/zeros.bin", bytes(100_000)), "compression ratio", id="ratio"),
    pytest.param(lambda: BASE, "too many entries", id="entries"),
    pytest.param(lambda: encrypted(BASE, MAIN), "encrypted", id="encrypted"),
    pytest.param(lambda: b"PK\x03\x04broken", "not a .docx, .hwpx, .pptx or .hwp file", id="not-a-zip"),
    pytest.param(lambda: b"", "not a .docx, .hwpx, .pptx or .hwp file", id="empty"),
    pytest.param(lambda: rewritten(hangul_hwpx(FIRST_PARAGRAPH), "Contents/content.hpf",
                                   b'<opf:package xmlns:opf="http://www.idpf.org/2007/opf/"/>'),
                 "Contents/content.hpf names no section", id="no-spine"),
    # zipfile reads a backslash in a name as / on Windows, where that twin is one name twice.
    *(pytest.param(lambda twin=twin: added(BASE, twin, b"<x/>"),
                   "more than one entry under one name" if "\\" in twin and sys.platform == "win32"
                   else "name the same part", id=f"twin-{index}")
      for index, twin in enumerate(("Word/Document.xml", "word//document.xml", "word/./document.xml",
                                    "word\\document.xml", "./word/document.xml", "word/document.xml "))),
])
def test_hostile_archives_are_refused(hostile, match, request, monkeypatch):
    if request.node.callspec.id == "ratio":
        monkeypatch.setattr(hwpx.opc.security, "MAX_ZIP_COMPRESSION_RATIO", 10.0)
    if request.node.callspec.id == "entries":
        monkeypatch.setattr(hwpx.opc.security, "MAX_ZIP_ENTRIES", 5)
    with pytest.raises(ReceivedFileError, match=match):
        Package.open(hostile())


DOCUMENT = f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{{}}</w:body></w:document>'
LAUGHS = (
    '<?xml version="1.0"?><!DOCTYPE w:document [<!ENTITY a "lol">'
    + "".join(f'<!ENTITY {chr(98 + i)} "{("&" + chr(97 + i) + ";") * 10}">' for i in range(9))
    + "]>" + DOCUMENT.format("<w:p><w:r><w:t>&j;</w:t></w:r></w:p>"))


DOCTYPE_UTF16 = ('<!DOCTYPE w:document [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
                 + DOCUMENT.format("<w:p><w:r><w:t>&x;</w:t></w:r></w:p>")).encode("utf-16")


@pytest.mark.parametrize("payload, match", [
    pytest.param('<!DOCTYPE w:document [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
                 + DOCUMENT.format("<w:p><w:r><w:t>&x;</w:t></w:r></w:p>"), "DTD", id="external-entity"),
    pytest.param(LAUGHS, "DTD", id="billion-laughs"),
    pytest.param(DOCUMENT.format("<w:sdt>" * 300 + "</w:sdt>" * 300), "depth", id="depth"),
    pytest.param(DOCUMENT.format("<w:p/>" * 200), "size limit", id="size"),
    pytest.param(DOCUMENT.format("<w:p>"), "tag mismatch", id="malformed"),
    pytest.param('<?xml version="1.0" encoding="ISO-8859-1"?>' + DOCUMENT.format("<w:p/>"), "not UTF-8", id="latin-1"),
    pytest.param(DOCTYPE_UTF16, "not UTF-8", id="utf-16-with-dtd"),
])
def test_hostile_xml_is_refused(payload, match, request, monkeypatch):
    assert received_package.MAX_PART_BYTES == hwpx.opc.security.MAX_XML_BYTES
    if request.node.callspec.id == "size":
        monkeypatch.setattr("html_mcp_web.received.package.MAX_PART_BYTES", 1000)
    data = payload if isinstance(payload, bytes) else payload.encode()
    package = Package.open(rewritten(BASE, MAIN, data))
    with pytest.raises(ReceivedFileError, match=match) as raised:
        package.xml(MAIN)
    assert MAIN in str(raised.value)
    assert "root:" not in str(raised.value)


def test_relationships_name_external_targets_without_fetching_them(monkeypatch):
    def connect(*_):
        pytest.fail("a socket was opened")

    monkeypatch.setattr(socket.socket, "connect", connect)
    link = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
    image = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
    package = Package.open(word_docx(
        "<w:p/>", media={"image1.png": b"png"},
        rels=f'<Relationship Id="rId9" Type="{link}" Target="http://127.0.0.1:9/x" TargetMode="External"/>'
             f'<Relationship Id="rId10" Type="{image}" Target="media/image1.png"/>'
             f'<Relationship Id="rId11" Type="{image}" Target="../../../x.png"/>'
             f'<Relationship Id="rId12" Type="{image}" Target="/word/media/image1.png"/>'))
    relationships = package.relationships(MAIN)
    assert relationships["rId9"] == (link, "http://127.0.0.1:9/x", True)
    assert relationships["rId10"] == (image, "word/media/image1.png", False)
    assert relationships["rId11"] == (image, "x.png", False)
    assert relationships["rId12"] == (image, "word/media/image1.png", False)
    assert relationships["rId1"][1] == "word/styles.xml"
    assert package.relationships("word/styles.xml") == {}
    for name in package.names:
        if name.endswith((".xml", ".rels")):
            package.xml(name)
    untargeted = Package.open(word_docx("<w:p/>", rels=f'<Relationship Id="rId9" Type="{link}"/>'))
    with pytest.raises(ReceivedFileError, match="lacks its Id, Type or Target"):
        untargeted.relationships(MAIN)


def test_a_hwp_file_converts_and_reports():
    received = hwpx.HwpxDocument.new().to_bytes(format="hwp")
    assert sniff(received) == "hwp"
    converted, report = convert_hwp(received)
    assert sniff(converted) == "hwpx"
    assert set(report) == {"unconverted", "dropped", "damaged"}
    assert all(type(value) is dict for value in report.values())
    with pytest.raises(ReceivedFileError, match="password-protected Word or PowerPoint file"):
        convert_hwp(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600))
    with pytest.raises(ReceivedFileError, match="not a .docx, .hwpx, .pptx or .hwp file"):
        sniff(b"%PDF-1.7")


def mutations(data: bytes, rng: random.Random, count: int):
    for _ in range(count):
        if rng.random() < 0.25:
            yield data[:rng.randrange(len(data))]
            continue
        mutated = bytearray(data)
        for _ in range(rng.randint(1, 8)):
            mutated[rng.randrange(len(mutated))] ^= rng.randint(1, 255)
        yield bytes(mutated)


def test_mutated_files_fail_only_as_received_file_errors():
    rng = random.Random(7)
    opened = 0
    for original in (word_docx('<w:p><w:r><w:t>가나</w:t></w:r></w:p>', header="<w:p/>"), hangul_hwpx(FIRST_PARAGRAPH)):
        for data in mutations(original, rng, 300):
            try:
                package = Package.open(data)
                for name in package.names:
                    if name.endswith((".xml", ".rels", ".hpf", ".rdf")):
                        package.xml(name)
                package.relationships(package.main)
                package.manifest()
            except ReceivedFileError:
                continue
            opened += 1
    assert opened < 600


def test_the_received_modules_load_without_lxml():
    """A base install has no lxml: a module that needs only ReceivedFileError, and the address
    syntax, load without it."""
    code = ('import sys; sys.modules["lxml"] = None; sys.modules["hwpx"] = None; '
            'from html_mcp_web.received.package import ReceivedFileError; '
            'from html_mcp_web.received.address import parse_address; '
            'print(parse_address("/1-2", "m"))')
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "Address(part='m', path=(1,), last=2)"


def test_xml_parts_share_one_budget(monkeypatch):
    package = Package.open(word_docx("<w:p/>" * 100, styles="<w:style/>" * 100))
    size = len(package.read(MAIN)) + len(package.read("word/styles.xml"))
    monkeypatch.setattr(received_package, "MAX_PACKAGE_XML_BYTES", size + len(package.read(CONTENT_TYPES)) - 1)
    package = Package.open(word_docx("<w:p/>" * 100, styles="<w:style/>" * 100))
    package.xml(MAIN)
    with pytest.raises(ReceivedFileError, match="word/styles.xml: the XML parts of the received file pass"):
        package.xml("word/styles.xml")
    assert received_package.MAX_PACKAGE_XML_BYTES == size + len(package.read(CONTENT_TYPES)) - 1


def test_the_parser_reads_no_entity_even_past_the_byte_guard(tmp_path, monkeypatch):
    """With python-hwpx's DTD check out of the way, lxml's own settings still read no file and
    open no connection: an entity stays unexpanded or the part is refused, and an external DTD
    is not loaded. (This libxml2 has no HTTP client, so no_network has nothing to show here.)"""
    outside = tmp_path / "outside.dtd"
    outside.write_text('<!ENTITY leaked "root:LEAKED">')
    listener = socket.create_server(("127.0.0.1", 0))
    listener.setblocking(False)
    port = listener.getsockname()[1]
    monkeypatch.setattr(hwpx.opc.security, "guard_xml_bytes", lambda *_, **__: None)

    def refused(*_, **__):
        pytest.fail("the parser reached outside the part")

    # libxml2 opens files in C, so this patch does not reach it; the DTD and entity checks below do.
    monkeypatch.setattr(builtins, "open", refused)
    monkeypatch.setattr(socket.socket, "connect", refused)
    for declaration, reference in (
            ('<!ENTITY x SYSTEM "file:///etc/passwd">', "&x;"),
            (f'<!ENTITY x SYSTEM "http://127.0.0.1:{port}/x">', "&x;"),
            (f'<!ENTITY % p SYSTEM "http://127.0.0.1:{port}/p"> %p;', ""),
            (f'<!ENTITY x SYSTEM "http://127.0.0.1:9/x">', "&x;"),
            (f'<!ENTITY % d SYSTEM "{outside.as_uri()}"> %d;', "&leaked;")):
        payload = (f"<!DOCTYPE w:document [{declaration}]>"
                   + DOCUMENT.format(f"<w:p><w:r><w:t>{reference}</w:t></w:r></w:p>")).encode()
        try:
            root = received_package.parse_xml(payload, MAIN)
        except ReceivedFileError:
            continue
        written = etree.tostring(root)
        assert b"root:" not in written
        assert "leaked" not in [entity.name for entity in root.getroottree().docinfo.internalDTD.iterentities()]
        assert reference.encode() in written
    with pytest.raises(BlockingIOError):
        listener.accept()
    listener.close()


def test_a_lossy_hwp_reports_what_it_lost():
    from hwpx.hwp5.cfb import CompoundFile, build_compound_file, read_all_streams

    new = hwpx.HwpxDocument.new().to_bytes(format="hwp")
    streams = [(name, b"\x01\x02\x03" if name == "Scripts/DefaultJScript" else payload)
               for name, payload in read_all_streams(CompoundFile(new))]
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        _, report = convert_hwp(build_compound_file(streams))
    assert report["dropped"] == {"scripts": 1}
    assert caught == []


def test_hostile_names_are_shown_short_and_escaped():
    name = "../" + "A" * 60000 + "\n<b>"
    with pytest.raises(ReceivedFileError) as raised:
        Package.open(added(BASE, name, b"<x/>"))
    message = str(raised.value)
    assert len(message) < 400
    assert "\n" not in message
    assert received_package.shown("a\u202eb\u2028c\u2029d\u200be") == "a\\u202eb\\u2028c\\u2029d\\u200be"


def test_xml_parts_share_one_tag_budget(monkeypatch):
    package = Package.open(word_docx("<w:p/>" * 100, styles="<w:style/>" * 100))
    tags = package.read(MAIN).count(b"<") + package.read(CONTENT_TYPES).count(b"<")
    monkeypatch.setattr(received_package, "MAX_PACKAGE_XML_TAGS", tags + 50)
    package = Package.open(word_docx("<w:p/>" * 100, styles="<w:style/>" * 100))
    package.xml(MAIN)
    with pytest.raises(ReceivedFileError, match="word/styles.xml: the XML parts of the received file hold more than"):
        package.xml("word/styles.xml")


def test_a_part_of_millions_of_tags_is_refused_before_it_is_parsed():
    """32 MiB of empty paragraphs, a 50 KiB upload, would cost lxml about 1 GiB."""
    package = Package.open(word_docx("<w:p/>" * (32 * 1024 * 1024 // 6)))
    assert len(package.data) < 100_000
    with pytest.raises(ReceivedFileError, match="word/document.xml: .* more than 2500000 tags"):
        package.xml(MAIN)
