"""A file sent between the page and the server as what the other side lacks of it (native/thin.py):
the editor's output against the file or the output before it, and the file by its parts, the large ones of which the browser keeps."""
from __future__ import annotations

import hashlib
import io
import json
import os
import uuid
import zipfile
import zlib
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

pytest.importorskip("hwpx")

from html_mcp_web.config import load_config  # noqa: E402
from html_mcp_web.native import thin  # noqa: E402
from html_mcp_web.received.importer import import_file  # noqa: E402
from html_mcp_web.server import HtmlReviewServer  # noqa: E402
from tests.test_native_session import LETTER, edit, main_part  # noqa: E402

BASE = "/artifacts/Letter/native"
PICTURE = "word/media/image9.png"
NOISE = os.urandom(200_000)


def contents(data: bytes) -> list[tuple[str, bytes]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return [(name, archive.read(name)) for name in archive.namelist()]


def packed(parts: list[tuple[str, bytes]], level: int = 6) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=level) as archive:
        for name, data in parts:
            archive.writestr(name, data)
    return out.getvalue()


PICTURED = packed([*contents(LETTER), (PICTURE, NOISE)], 9)


def body(parts: list[tuple[str, bytes]], held: tuple[str, ...] = (PICTURE,)) -> bytes:
    """What the page sends of a file of *parts* when the server holds those named *held*."""
    listed, sent = [], []
    for name, data in parts:
        small = zlib.compress(data)[2:-4]
        there = name in held
        listed.append([name, 8, len(data), zlib.crc32(data), None if there else len(small)])
        sent.append(b"" if there else small)
    return json.dumps(listed).encode() + b"\n" + b"".join(sent)


def test_a_file_is_made_again_from_what_was_sent_and_what_is_held() -> None:
    parts = [("[Content_Types].xml", b"<Types/>"), ("그림/a.xml", b"<a/>" * 9), (PICTURE, NOISE), ("empty", b"")]
    made = thin.whole(body(parts), PICTURED)
    assert contents(made) == parts
    # The same parts give the same bytes, whatever they were taken from.
    assert made == thin.whole(body(parts, ()), LETTER)


def test_what_is_not_the_held_file_or_not_whole_is_refused() -> None:
    """Catches: another picture of the name put in the file; a body cut short, too long or of
    another shape taken for a file; a part that inflates without end."""
    parts = [("a.xml", b"<a/>" * 9), (PICTURE, NOISE)]
    good = body(parts)
    assert contents(thin.whole(body(parts, ()), b"no zip")) == parts  # nothing is left out
    other = packed([(PICTURE, NOISE[:-1] + bytes([NOISE[-1] ^ 1]))])
    for sent, held in ((good, other), (good, LETTER), (good, b"no zip"), (good[:-1], PICTURED), (good + b"x", PICTURED),
                       (body([*parts, parts[0]]), PICTURED), (b"", PICTURED), (b"{}\n", PICTURED), (b"[1]\n", PICTURED),
                       (good.replace(b", 8,", b", 9,"), PICTURED), (good.replace(b"a.xml", b"b.xml") + b"\n", PICTURED)):
        with pytest.raises(thin.Unlike):
            thin.whole(sent, held)
    bomb = [["a", 8, 10, zlib.crc32(b"0" * 10), len(squeezed := zlib.compress(b"0" * 10_000_000)[2:-4])]]
    with pytest.raises(thin.Unlike):
        thin.whole(json.dumps(bomb).encode() + b"\n" + squeezed, PICTURED)


def unlisted(listing: bytes, part) -> list[tuple[str, bytes]]:
    """The parts of a listed file, part(sha256) giving the packed bytes of a large one."""
    line, _, sent = listing.partition(b"\n")
    out = []
    for name, method, size, crc, there in json.loads(line):
        packed_bytes = part(there) if isinstance(there, str) else sent[:there]
        sent = sent if isinstance(there, str) else sent[there:]
        data = zlib.decompress(packed_bytes, -15) if method == 8 else packed_bytes
        assert (len(data), zlib.crc32(data)) == (size, crc)
        out.append((name, data))
    assert sent == b""
    return out


def test_a_listed_file_holds_the_same_parts() -> None:
    """Catches: a part named that is not to be had; a file read in more than one way taken apart."""
    listing, parts = thin.listing(PICTURED, PICTURED)
    assert unlisted(listing, lambda sha: PICTURED[slice(*parts[sha])]) == contents(PICTURED)
    assert len(parts) == 1 and len(listing) < len(PICTURED) - 190_000
    assert all(hashlib.sha256(PICTURED[slice(*span)]).hexdigest() == sha for sha, span in parts.items())
    # What the held file lacks is in the listing itself.
    listing, parts = thin.listing(PICTURED, LETTER)
    assert parts == {} and unlisted(listing, None) == contents(PICTURED)
    with pytest.warns(UserWarning, match="Duplicate"):
        twice = packed([("a.xml", b"1"), ("a.xml", b"2")])
    for odd in (b"no zip", twice):
        assert thin.listing(odd, odd) == (b"null\n" + odd, {})


@pytest.fixture
async def served(tmp_path: Path):
    config_path = tmp_path / ".html-mcp-web.yaml"
    import_file(tmp_path, config_path, PICTURED, "Letter.docx", native=True)
    server = HtmlReviewServer(load_config(config_path))
    app = server.create_app()
    app.on_startup.clear()
    app.on_cleanup.clear()
    client = TestClient(TestServer(app))
    await client.start_server()
    yield client, server.natives["Letter"]
    for coordinator in server.natives.values():
        coordinator.close()
    await client.close()


async def test_a_save_that_sends_what_changed_is_written(served) -> None:
    client, coordinator = served
    stood = hashlib.sha256(PICTURED).hexdigest()
    n0 = contents(PICTURED)
    reply = await client.post(f"{BASE}/baseline?thin=1&revision=1&sha256={stood}", data=body(n0))
    baseline = (await reply.json())["baseline"]
    n1 = contents(edit(PICTURED, "Beta two", "Beta 2"))
    save = f"{BASE}/save?thin=1&base=1&sha256={stood}&baseline={baseline}&id={uuid.uuid4().hex}"
    answer = await (await client.post(save, data=body(n1))).json()
    assert answer["revision"] == 2 and answer["blocks"] == ["b1"], answer
    written = coordinator.document.read_bytes()
    assert "Beta 2" in main_part(written) and dict(contents(written))[PICTURE] == NOISE
    # The next one, on the output before it.
    n2 = contents(edit(packed(n1), "Beta 2", "Beta 3"))
    save = (f"{BASE}/save?thin=1&base=2&sha256={answer['sha256']}&baseline={answer['baseline']}&id={uuid.uuid4().hex}")
    answer = await (await client.post(save, data=body(n2))).json()
    assert answer["revision"] == 3 and "Beta 3" in main_part(coordinator.document.read_bytes()), answer


async def test_what_the_server_does_not_hold_is_asked_for_whole(served) -> None:
    """Catches: a save counted from a file or an output that is not the page's; a save sent whole
    not asked for its baseline."""
    client, coordinator = served
    stood = hashlib.sha256(PICTURED).hexdigest()
    parts = contents(PICTURED)
    wrong = [*parts[:-1], (PICTURE, b"other")]
    for path, sent in ((f"baseline?thin=1&revision=1&sha256={stood}", body(wrong)),
                       (f"baseline?thin=1&revision=1&sha256={'0' * 64}", body(parts)),
                       (f"baseline?thin=1&revision=7&sha256={stood}", body(parts))):
        reply = await client.post(f"{BASE}/{path}", data=sent)
        assert reply.status == 409 and (await reply.json())["need"] == "whole", path
    lost = f"save?thin=1&base=1&sha256={stood}&baseline={'0' * 64}&id={'a' * 32}"
    for sent in (body(parts), body(parts, ())):
        reply = await client.post(f"{BASE}/{lost}", data=sent)
        assert reply.status == 409 and (await reply.json())["need"] == "baseline"
    reply = await client.post(f"{BASE}/baseline?thin=1&revision=7&sha256={stood}", data=body(parts, ()))
    assert reply.status == 200
    assert coordinator.revisions.current().number == 1 and coordinator.kept() == []


async def test_an_output_of_more_than_an_import_takes_is_kept(served) -> None:
    """Catches: a file of 70 MB, imported by the command, edited until the server asks for its output
    again, and never saved from then on."""
    client, _ = served
    sent = body([*contents(PICTURED), ("word/media/film.bin", os.urandom(66 * 2**20))], ())
    reply = await client.post(f"{BASE}/baseline?thin=1&revision=1&sha256={hashlib.sha256(PICTURED).hexdigest()}", data=sent)
    assert reply.status == 200, await reply.text()


async def test_the_browser_keeps_the_large_parts_of_the_file(served) -> None:
    client, _ = served
    reply = await client.get(f"{BASE}/file?for=editor&parts=1")
    listing = await reply.read()
    assert reply.headers["X-Revision"] == "1" and reply.headers["Cache-Control"] == "no-store"
    (name, *_, sha), = [part for part in json.loads(listing.partition(b"\n")[0]) if isinstance(part[-1], str)]
    reply = await client.get(f"{BASE}/part/{sha}")
    data = await reply.read()
    assert name == PICTURE and hashlib.sha256(data).hexdigest() == sha
    assert "immutable" in reply.headers["Cache-Control"] and "private" in reply.headers["Cache-Control"]
    assert (await client.get(f"{BASE}/part/{'0' * 64}")).status == 404
