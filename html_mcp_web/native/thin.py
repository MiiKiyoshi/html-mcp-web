"""A file sent between the page and the server without what the other side holds of it already.

The editor's output differs from the file it opened, and from its output before, in a few small
parts, while the pictures of a deck are tens of MB that a home line takes half a minute to send.

Both ways it is a line of JSON, a list of [name, method, size, crc32, there] for each part of the zip, and
then the packed bytes of the parts whose *there* is a number, that many each, one after another
(static/page/thin.js reads and writes the same).

- From the page, a part whose *there* is null is not sent: it is the one of that name in the file both
  sides hold, which the page has compared byte for byte. The server makes a zip of the same parts; how
  they are packed is its own. What does not fit the held file, or itself, raises Unlike, and the page
  sends every part.
- To the page, a large part's *there* is the sha256 of its packed bytes, by which the page fetches it and
  the browser keeps it for good. A file whose parts cannot be listed follows a line of null, whole.
"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile
import zlib

#: The smallest compressed part the page fetches by itself: a request costs about as much.
LARGE = 32 * 1024
#: The most a body's own parts may inflate to: a whole file is read under python-hwpx's bounds.
MOST_BYTES = 256 * 1024 * 1024
#: The parts packed again in a file made here; pictures, fonts and films mostly are packed already.
WORDS = (".xml", ".rels", ".hpf", ".rdf", ".txt")


class Unlike(ValueError):
    """What was sent does not fit the file held here: the whole file is asked for."""


def whole(body: bytes, held: bytes) -> bytes:
    """The file the page sent as *body*, the parts it left out taken from *held*. The same parts give
    the same bytes, so that a save sent again is known."""
    out = io.BytesIO()
    try:
        line, _, sent = body.partition(b"\n")
        listed = json.loads(line)
        source = zipfile.ZipFile(io.BytesIO(held)) if any(there is None for *_, there in listed) else None
        with zipfile.ZipFile(out, "w") as archive:
            names, at, room = set(), 0, MOST_BYTES
            for name, method, size, crc, there in listed:
                if name in names:
                    raise Unlike(name)
                names.add(name)
                if there is None:
                    data = source.read(name)
                else:
                    data = _inflated(sent[at:at + there], method, min(size, room))
                    at, room = at + there, room - len(data)
                if (len(data), zlib.crc32(data)) != (size, crc):
                    raise Unlike(name)
                entry = zipfile.ZipInfo(name)
                if name.lower().endswith(WORDS):
                    entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, data, compresslevel=1)
            if at != len(sent) or not names:
                raise Unlike("the length")
    except (ValueError, TypeError, KeyError, NotImplementedError, OSError, EOFError, zipfile.BadZipFile, zlib.error) as error:
        raise Unlike(str(error)) from error
    return out.getvalue()


def _inflated(data: bytes, method: int, most: int) -> bytes:
    """*data* inflated, one byte more than *most* at the most."""
    if method == zipfile.ZIP_STORED:
        return data
    if method != zipfile.ZIP_DEFLATED:
        raise Unlike("the method")
    return zlib.decompressobj(-15).decompress(data, most + 1)


def _parts(data: bytes) -> list[tuple[list, int, int]]:
    """Each part of the zip *data* as it is listed, and where its packed bytes stand."""
    found, names = [], set()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for entry in archive.infolist():
            # A name in another encoding is read in as many ways as there are readers.
            if (entry.filename in names or entry.flag_bits & 1 or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or not (entry.flag_bits & 0x800 or entry.filename.isascii())):
                raise ValueError(entry.filename)
            names.add(entry.filename)
            head = entry.header_offset
            start = head + 30 + int.from_bytes(data[head + 26:head + 28], "little") + int.from_bytes(data[head + 28:head + 30], "little")
            found.append(([entry.filename, entry.compress_type, entry.file_size, entry.CRC], start, start + entry.compress_size))
    return found


def listing(data: bytes, held: bytes) -> tuple[bytes, dict[str, tuple[int, int]]]:
    """The file *data* as the page is sent it, and where in *held*, the revision it was made of,
    each part it names by a hash stands."""
    try:
        kept = {hashlib.sha256(held[start:end]).hexdigest(): (start, end)
                for _, start, end in _parts(held) if end - start >= LARGE}
        listed, sent, named = [], [], {}
        for part, start, end in _parts(data):
            packed = data[start:end]
            sha = hashlib.sha256(packed).hexdigest() if len(packed) >= LARGE else ""
            if sha in kept:
                named[sha] = kept[sha]
                listed.append([*part, sha])
            else:
                listed.append([*part, len(packed)])
                sent.append(packed)
    except (ValueError, NotImplementedError, OSError, EOFError, zipfile.BadZipFile):
        return b"null\n" + data, {}
    return json.dumps(listed).encode() + b"\n" + b"".join(sent), named
