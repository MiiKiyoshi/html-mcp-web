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
for a PowerPoint file the paths of the revisions before o, newest first, as "earlier" (editor
mode), or who made each revision after n0 and its path, o the last, as "since" (file mode); each is
given as is, or as the path of a JSON file holding it, so a long one need not be on the command
line; or null. It writes the file to "out". The process is given no input, as every process the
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
    from html_mcp_web.received.save import Rewrite, splice_package

    def read(name: str) -> bytes | None:
        return Path(job[name]).read_bytes() if job.get(name) else None

    def loaded(name: str) -> Any:
        """The job's value *name*, or the JSON in the file a string names."""
        value = job.get(name)
        return json.loads(Path(value).read_text("utf-8")) if isinstance(value, str) else value

    out = Path(job["out"])
    spliced = splice_package(read("o"), read("n0"), read("n1"), mode=job["mode"], pristine=read("pristine"),
                             rewrites=[Rewrite(**rewrite) for rewrite in loaded("rewrites") or []],
                             known=loaded("known"), since=loaded("since"),
                             earlier=loaded("earlier"))
    write_bytes_atomically(out, spliced.data)
    return {"parts": spliced.parts, "added": spliced.added, "notes": spliced.notes, "maps": spliced.maps,
            "placed": [{"part": part, **asdict(placed)} for part, placed_list in spliced.placed.items()
                       for placed in placed_list]}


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
        if job["do"] == "check":
            return {"result": check(job)}
        if job["do"] == "project":
            from html_mcp_web.native.projection import write_projection

            drawn_by = write_projection(Path(job["folder"]), Path(job["file"]).read_bytes(), job["title"],
                                        media_dir=job.get("media_dir") or "media")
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
