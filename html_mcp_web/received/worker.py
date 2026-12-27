"""One export of an imported document, one import of a received file, one splice of an editor's
save into a received file, or one projection of a working file, in a process of its own.

The review server runs each in a child it starts for the one job: an export at the size a received
file may reach takes gigabytes (about 1.7 GiB for Word, 3.5 GiB for Hangul), and Python keeps what
it freed for itself, so in the long-lived server that memory stayed taken after the export.

The job is the one argument, as JSON; files travel by the paths it names, never on the command
line: an import's received file is read from "data" (made native unless "native" is false); a
projection reads the working file from "file" and writes the content file of "folder", titled
"title", its pictures named under "media_dir" (html_mcp_web/native/projection.py); a check reads
"file", of "format", and "received" (check below); and a splice reads "o", "n0", "n1" and
"pristine" (or null), takes its rewrites and the editor's known ids as "rewrites" and "known", and
for a PowerPoint file the paths of the revisions before o, newest first, as "earlier" (any mode but
file), or who made each revision after n0 and its path, o the last, as "since" (file mode); each is
given as is, or as the path of a JSON file holding it, so a long one need not be on the command
line; or null. When n0 and n1 are ONLYOFFICE's (office.py), "office" is what it opened first and its output
of that, or an empty list; "missing" lists what "o" shows and its output "n0" does not. It writes the file to "out". Four more read the working file "file" for its review
(html_mcp_web/native/review.py): "tracking" lists its tracked changes, "display" writes a Hangul file
as its editor is given it to "out", and "decide" and "propose" write to "out" the Hangul file with the
changes of "ids" decided, or with "edits" as tracked changes by "author" (both JSON files). "clean"
writes to "out" the file "file" as a copy for sending holds it (sending.py). "compose" writes to "out"
the file "file" with the "plan" of native/own.py done (pptx_compose.py, insert.py). The process is given no input, as every process the
package starts. The answer is one JSON object on stdout: {"result": ...}, {"needs_confirmation":
true, "lines": [...]}, {"conflict": message, "ref": ..., "text": ...} for a splice that meets a
place changed since, {"refused": message} for a ReceivedFileError, or {"failed": message} for any
other error. A splice that does not succeed writes nothing. A SIGTERM is taken as an interrupt, so
an import being stopped takes itself back.
"""
from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from typing import Any


def _interrupted(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


def splice(job: dict[str, Any]) -> dict[str, Any]:
    """Splice the job's editor outputs into its file and write the result to "out"."""
    from dataclasses import asdict

    from html_mcp_web.config import write_bytes_atomically
    from html_mcp_web.received.page_total import as_the_file, numbered, recounted, same_totals
    from html_mcp_web.received.save import Rewrite, splice_package

    def read(name: str) -> bytes | None:
        return Path(job[name]).read_bytes() if job.get(name) else None

    def loaded(name: str) -> Any:
        """The job's value *name*, or the JSON in the file a string names."""
        value = job.get(name)
        return json.loads(Path(value).read_text("utf-8")) if isinstance(value, str) else value

    out = Path(job["out"])
    o, n0, n1 = read("o"), read("n0"), read("n1")
    if job.get("office") is not None:
        from html_mcp_web.received import office

        # The file itself stands for the editor's output before the edit.
        n0, n1 = o, office.as_the_file(o, n0, n1, tuple(Path(name).read_bytes() for name in job["office"]) or None)
    # A deck's page total is kept here (page_total.py), so it tells no two versions apart.
    kept = out.suffix == ".pptx" and not (job["mode"] == "file" and o == n0)
    if kept and job["mode"] == "file":
        from html_mcp_web.received.pptx_compose import same_masters

        o, n0, n1 = same_masters(o, n0, n1)
        n0, n1 = same_totals(o, n0, n1)
    elif kept:
        n0, n1 = as_the_file(o, n0, n1)
    spliced = splice_package(o, n0, n1, mode=job["mode"], pristine=read("pristine"),
                             rewrites=[Rewrite(**rewrite) for rewrite in loaded("rewrites") or []],
                             known=loaded("known"), since=loaded("since"),
                             earlier=loaded("earlier"))
    data, notes = spliced.data, spliced.notes
    if kept:
        data, count = recounted(o, data if job["mode"] == "file" else numbered(o, data))
        notes = notes if count is None else [*notes, f"the page numbers say {count} pages now"]
    write_bytes_atomically(out, data)
    if out.suffix == ".hwpx" and job["mode"] != "file":
        from html_mcp_web.received.review import memos_gone

        # The save is good and written: a memo that cannot be read costs its note, not the save.
        try:
            notes = [*notes, *memos_gone(read("o"), spliced.data)]
        except Exception as error:  # noqa: BLE001
            print(f"the memos that went could not be named: {error}", file=sys.stderr)
    return {"parts": spliced.parts, "added": spliced.added, "notes": notes, "maps": spliced.maps,
            "placed": [{"part": part, **asdict(placed)} for part, placed_list in spliced.placed.items()
                       for placed in placed_list]}


def compose(job: dict[str, Any]) -> dict[str, Any]:
    """Do the "plan" of native/slides.py or native/blocks.py (a JSON file) on the file "file", what the kit's
    exporter wrote for it in "made"."""
    from html_mcp_web.config import write_bytes_atomically

    plan, out = json.loads(Path(job["plan"]).read_text("utf-8")), Path(job["out"])
    data, made = Path(job["file"]).read_bytes(), Path(job["made"]).read_bytes() if job["made"] else None
    if out.suffix == ".pptx":
        from html_mcp_web.received.pptx_compose import compose as composed

        for step in plan["shapes"]:
            step |= {name: Path(step[name]).read_bytes() for name in ("data", "svg") if name in step}
        data, refs, notes = composed(data, plan, made)
    else:
        from html_mcp_web.received.insert import insert, named

        data, put = insert(data, made, plan["ops"], plan["held"], plan["places"], plan["made"])
        refs, notes = named(plan["blocks"], put), []
    write_bytes_atomically(out, data)
    return {"refs": refs, "notes": notes}


def tracking(job: dict[str, Any]) -> dict[str, Any]:
    """The tracked changes of a Hangul file, each with the host's ref of its block; or of a Word file
    those its editor does not name ("every" one when it names none)."""
    from dataclasses import asdict

    from html_mcp_web.received.hwpx_import import HP

    data = Path(job["file"]).read_bytes()
    if job["format"] == "docx":
        from html_mcp_web.received.review import unnamed

        return {"unnamed": unnamed(data, job["every"])}
    from html_mcp_web.received.hwpx_tracking import changes

    refs = {(part, index): f"{'t' if block.find(f'{{{HP}}}run/{{{HP}}}tbl') is not None else 'b'}{number}"
            for number, (part, index, block) in enumerate(_blocks(data))}
    return {"changes": [{**asdict(change), "block": refs[change.part, change.paragraph]} for change in changes(data)]}


def _blocks(data: bytes) -> list[tuple[str, int, Any]]:
    """The top-level blocks of a Hangul file as the host numbers them: (part, place in it, element)."""
    from html_mcp_web.received.package import Package

    file = Package.open(data)
    return [(part, index, block) for part in file.sections for index, block in enumerate(file.xml(part).iterchildren("{*}*"))]


def rewrite(job: dict[str, Any]) -> dict[str, Any]:
    """The file "file" as the job "clean", or for a Hangul file "display", "decide" or "propose", leaves it,
    written to "out"."""
    from html_mcp_web.config import write_bytes_atomically
    from html_mcp_web.received import hwpx_tracking
    from html_mcp_web.received.review import memos_gone

    data, notes = Path(job["file"]).read_bytes(), []
    if job["do"] == "clean":
        from html_mcp_web.received.sending import cleaned

        out, notes = cleaned(data)
    elif job["do"] == "display":
        out = hwpx_tracking.display(data)
    elif job["do"] == "decide":
        out = hwpx_tracking.decide(data, json.loads(Path(job["ids"]).read_text("utf-8")), job["accept"])
        notes = memos_gone(data, out)
    else:
        # Each names its block by the host's number.
        edits, blocks = json.loads(Path(job["edits"]).read_text("utf-8")), _blocks(data)
        out = hwpx_tracking.propose(data, [{"part": blocks[edit["block"]][0], "paragraph": blocks[edit["block"]][1],
                                            "old": edit["old"], "new": edit["new"]} for edit in edits], job["author"])
    write_bytes_atomically(Path(job["out"]), out)
    return {"notes": notes}


def check(job: dict[str, Any]) -> dict[str, Any]:
    """Check the file "file" of format "format" as the received file "received" was checked: its
    archive and XML parts under the received file's budgets, then the open check a written file
    passes (save.check_written)."""
    from html_mcp_web.received.package import Package
    from html_mcp_web.received.save import _parts, check_written

    data = Path(job["file"]).read_bytes()
    _parts(Package.open(data), "the file", job["format"])
    check_written(data, Path(job["received"]).read_bytes(), job["format"])
    return {}


def run(job: dict[str, Any]) -> dict[str, Any]:
    from html_mcp_web.received.package import ReceivedFileError

    try:
        if job["do"] == "export":
            from html_mcp_web.received.export import export_received

            return {"result": export_received(Path(job["folder"]), Path(job["content"]), Path(job["out"]))}
        if job["do"] == "splice":
            from html_mcp_web.received.graft import SpliceConflict

            try:
                return {"result": splice(job)}
            except SpliceConflict as conflict:
                return {"conflict": str(conflict), "ref": conflict.ref, "text": conflict.text}
        if job["do"] == "missing":
            from html_mcp_web.received.office import missing

            return {"result": missing(Path(job["o"]).read_bytes(), Path(job["n0"]).read_bytes())}
        if job["do"] == "compose":
            return {"result": compose(job)}
        if job["do"] == "tracking":
            return {"result": tracking(job)}
        if job["do"] in ("clean", "display", "decide", "propose"):
            return {"result": rewrite(job)}
        if job["do"] == "check":
            return {"result": check(job)}
        if job["do"] == "project":
            from html_mcp_web.native.projection import write_projection

            drawn_by = write_projection(Path(job["folder"]), Path(job["file"]).read_bytes(), job["title"],
                                        media_dir=job.get("media_dir") or "media", made=job.get("made", False),
                                        lang=job.get("lang"))
            return {"result": {"drawn_by": drawn_by} if drawn_by else {}}
        if job["do"] != "import":
            return {"failed": f"no job {job['do']!r}"}
        from html_mcp_web.received.importer import NeedsConfirmation, import_file

        try:
            result = import_file(Path(job["project"]), Path(job["config"]), Path(job["data"]).read_bytes(),
                                 job["file_name"], alias=job["alias"], accept_loss=job["accept_loss"],
                                 port=job["port"], native=job.get("native", True))
        except NeedsConfirmation as asked:
            return {"needs_confirmation": True, "lines": asked.lines}
        return {"result": {**result, "config": str(result["config"])}}
    except ReceivedFileError as error:
        return {"refused": str(error)}
    except Exception as error:  # noqa: BLE001 - every other failure is reported, not raised
        return {"failed": str(error) or type(error).__name__}


def main() -> int:
    signal.signal(signal.SIGTERM, _interrupted)
    # What the libraries print goes to stderr, whether from Python, a C extension or a process
    # they start; stdout carries the answer alone.
    answer_to = os.dup(1)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    answer = run(json.loads(sys.argv[1]))
    with os.fdopen(answer_to, "wb") as stream:
        stream.write(json.dumps(answer, ensure_ascii=False).encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
