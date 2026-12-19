"""Exporting an imported document: the received file with the agent's edits written back.

The content is compared with the HTML the import wrote; any error refuses the export whole.
With no change the received bytes are written as they are. Otherwise the format's patcher
returns the parts the edits reach, the package is written again with every other entry's
bytes and ZipInfo kept, read back, and checked by python-hwpx's mutation report to have kept
every untouched part's payload; a Hangul file must also pass python-hwpx's open check, as Export
HWPX's must. Only then is the file written, atomically.
"""
from __future__ import annotations

import io
import zipfile
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

from html_mcp_web.received.diff import Change, Compare
from html_mcp_web.received.markup import read_content
from html_mcp_web.received.package import Package, ReceivedFileError
from html_mcp_web.received.record import check_received, read_record


def _plural(count: int, word: str) -> str:
    plural = word[:-1] + "ies" if word.endswith("y") else word + ("es" if word.endswith("x") else "s")
    return f"{count} {word if count == 1 else plural}"


def notes(changes: list[Change], parts: list[str]) -> list[str]:
    """One line naming what changed and which parts were rewritten, as
    "2 paragraphs changed, 1 added, 1 deleted; 3 fields filled; word/document.xml rewritten,
    every other part kept as received"."""
    groups = []
    for what, verbs in (("paragraph", ("changed", "added", "deleted")), ("row", ("added", "deleted")),
                        ("table", ("deleted",))):
        counts = [(verb, sum(1 for c in changes if c.what == what and c.kind == verb)) for verb in verbs]
        counts = [(verb, count) for verb, count in counts if count]
        if counts:
            first, rest = counts[0], counts[1:]
            groups.append(", ".join([f"{_plural(first[1], what)} {first[0]}"] + [f"{count} {verb}" for verb, count in rest]))
    fields = [part for part in (
        f"{_plural(sum(1 for c in changes if c.what == 'field'), 'field')} filled",
        f"{_plural(sum(1 for c in changes if c.what == 'checkbox'), 'checkbox')} set") if not part.startswith("0 ")]
    if fields:
        groups.append(", ".join(fields))
    if parts:
        groups.append(f"{' and '.join(parts)} rewritten, every other part kept as received")
    else:
        groups.append("nothing changed: the received file is written as it was received")
    return ["; ".join(groups)]


def keep_zip_info(received: bytes, data: bytes) -> bytes:
    """*data*, the received package written again by zipfile, with each entry's file attributes
    (external_attr) and, for a name in ASCII, UTF-8 name flag (0x800) as received: zipfile
    writes 0o600 for no attributes and sets the flag only for a name past ASCII, which it
    writes in UTF-8. The entries are the received ones, by name; both headers of each entry
    are set, in place."""
    out = bytearray(data)
    with zipfile.ZipFile(io.BytesIO(received)) as source, zipfile.ZipFile(io.BytesIO(data)) as written:
        was = {info.filename: info for info in source.infolist()}
        at = written.start_dir
        for info in written.infolist():
            if out[at:at + 4] != b"PK\x01\x02" or out[info.header_offset:info.header_offset + 4] != b"PK\x03\x04":
                raise ReceivedFileError("the written file's zip records could not be read back; nothing was written")
            # A name past ASCII is written in UTF-8, so it keeps the flag zipfile set.
            utf8 = 0x800 if not info.filename.isascii() else was[info.filename].flag_bits & 0x800
            for flags in (at + 8, info.header_offset + 6):
                value = int.from_bytes(out[flags:flags + 2], "little") & ~0x800 | utf8
                out[flags:flags + 2] = value.to_bytes(2, "little")
            out[at + 38:at + 42] = was[info.filename].external_attr.to_bytes(4, "little")
            at += 46 + sum(int.from_bytes(out[at + k:at + k + 2], "little") for k in (28, 30, 32))
    return bytes(out)


def export_received(folder: Path, content_path: Path, out_path: Path) -> dict[str, Any]:
    """Write the imported document in *folder*, as *content_path* now holds it, to *out_path*
    in its received format. A ReceivedFileError names each block that cannot be written back,
    and then nothing is written."""
    from hwpx.mutation_report import project_byte_splice
    from hwpx.patch import rewrite_package_parts

    from html_mcp_web.config import write_bytes_atomically

    folder, out_path = Path(folder), Path(out_path)
    record = read_record(folder)
    received = check_received(folder, record)
    try:
        content = Path(content_path).read_text("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise ReceivedFileError(f"{content_path} cannot be read: {error}") from None
    # compare() as it is, each HTML read once: the patcher reads the same models.
    imported = read_content(record.content)
    edited = read_content(content)
    del content
    diff = Compare(imported, record.headings).run(edited)
    errors = diff.errors + diff.locked_errors
    if errors:
        raise ReceivedFileError("\n".join(errors))
    replacements: dict[str, bytes] = {}
    if diff.changes:
        if record.format == "docx":
            from html_mcp_web.received.docx_patch import Patch
        else:
            from html_mcp_web.received.hwpx_patch import Patch

        # patch_docx or patch_hwpx in two steps, so the content models go before the parts are written.
        patch = Patch(Package.open(received)).plan(edited, imported, diff)
        del edited, imported
        record.content = ""
        replacements = patch.write()
        del patch
    data = keep_zip_info(received, rewrite_package_parts(received, replacements)) if replacements else received
    if replacements:
        written = Package.open(data)
        for name in sorted(replacements):
            written.xml(name)
        del written
        if record.format == "hwpx":
            # As Export HWPX checks the file it writes; looked up at call time, so a test can stand in for it.
            import hwpx

            check = hwpx.validate_editor_open_safety(data)
            if check.blocking_package_errors or not check.reopen_ok:
                # Only what the export added is refused: the received file is checked as well, and
                # an error it already had (Hangul opened it) is no reason to refuse its edit. Errors
                # are counted, since many messages name no place: one more of a kind the file has
                # is refused. Limit: an edit that removes one such error and adds another of the same
                # message is not seen, since nothing tells the two apart.
                had = hwpx.validate_editor_open_safety(received)
                added = Counter(check.blocking_package_errors) - Counter(had.blocking_package_errors)
                reopen = not check.reopen_ok and (had.reopen_ok or check.reopen_error != had.reopen_error)
                if added or reopen:
                    raise ReceivedFileError(f"the hwpx failed Hangul's open check: "
                                            f"{tuple(added.elements()) or check.reopen_error}")
    report = project_byte_splice(data=data, changed_part_names=sorted(replacements), byte_identical=not replacements,
                                 open_safety=None, source=received)
    if report.preservation.untouched_part_payloads.changed != 0:
        raise ReceivedFileError("the written file would change parts the edits do not reach; nothing was written")
    write_bytes_atomically(out_path, data)
    return {"path": str(out_path), "format": record.format, "changes": [asdict(change) for change in diff.changes],
            "parts": sorted(replacements), "mutation_report": report.to_dict(),
            "notes": notes(diff.changes, sorted(replacements))}
