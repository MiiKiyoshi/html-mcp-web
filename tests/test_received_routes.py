"""An imported document on the review page and over HTTP: it exports only to its received
format, and a received file is imported from the page. Each export and import runs in a child
process of its own, one at a time, so the memory it takes goes back when it ends."""
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path

import pytest
import yaml

hwpx = pytest.importorskip("hwpx")

from html_mcp_web.received.importer import import_file  # noqa: E402
from tests.documents import call, post_bytes, serve_project  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.received import SECT_PR, hangul_hwpx, word_docx  # noqa: E402
from tests.test_hwpx_import import COLPR, p, r, t  # noqa: E402
from tests.test_browser import available_port, get_json, slides_html, wait_until  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
LETTER = word_docx('<w:p><w:r><w:t>One</w:t></w:r></w:p><w:p><w:r><w:t>Two</w:t></w:r></w:p>')


def snapshot(project: Path) -> dict[str, bytes | None]:
    """Every file and folder under the project but the server's own, a file with its bytes."""
    return {path.relative_to(project).as_posix(): path.read_bytes() if path.is_file() else None
            for path in sorted(project.rglob("*")) if ".html-mcp-web" not in path.relative_to(project).parts[:1]}


def refused(do, *args, **kwargs) -> tuple[int, str]:
    with pytest.raises(urllib.error.HTTPError) as error:
        do(*args, **kwargs)
    return error.value.code, error.value.read().decode("utf-8")


def imported_project(tmp_path: Path, data: bytes = LETTER, name: str = "letter.docx", built: bool = True):
    """A project holding *data* imported as *name*, served. Returns the server, its port and the
    artifact's folder. Unless *built*, the main file is a stand-in newer than the content, so
    the server builds nothing."""
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    result = import_file(tmp_path, config_path, data, name, port=port, native=False)
    if not built:
        (tmp_path / result["folder"] / "document.html").write_text("<!doctype html><body></body>", "utf-8")
    from html_mcp_web.config import load_config
    from html_mcp_web.project_server import SharedProjectServer

    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    return shared, port, tmp_path / result["folder"]


def edit(folder: Path, old: str, new: str) -> None:
    content = folder / "content.html"
    text = content.read_text("utf-8")
    assert text.count(old) == 1, old
    content.write_text(text.replace(old, new), "utf-8")


@needs_browser
def test_an_imported_document_exports_only_its_format(tmp_path: Path) -> None:
    """Catches: Export HWPX offered for a Word file; an out that overwrites the received file or
    its record; a refusal (a moved paragraph) answered as a 503 that hides the block's address;
    a download of an unedited import that is not the received bytes."""
    shared, port, folder = imported_project(tmp_path)
    base = f"http://127.0.0.1:{port}/artifacts/letter"
    try:
        # The server answers once its first build of the document has run, a process of its own
        # that a loaded Windows runner took more than get_json's 3 s to finish.
        state = wait_until(lambda: get_json(f"http://127.0.0.1:{port}/state"), timeout=60)
        assert state["artifacts"]["letter"]["received"] == "docx"
        with call(f"{base}/download/docx") as response:
            assert response.read() == LETTER
            notes = json.loads(urllib.parse.unquote(response.headers["X-Export-Notes"]))
        assert notes == ["nothing changed: the received file is written as it was received"]
        before = snapshot(tmp_path)
        for do, args in ((call, (f"{base}/export/hwpx", {})), (call, (f"{base}/download/hwpx",))):
            assert refused(do, *args) == (400, "an imported document exports only to its received format, docx")
        for out in ("artifacts/letter/received.docx", "artifacts/letter/received.json",
                    "artifacts/../artifacts/letter/received.docx", "Artifacts/Letter/Received.DOCX"):
            assert refused(call, f"{base}/export/docx", {"out": out}) == (400, "out must not overwrite the received file")
        # Nor the artifact's own content or main file, which held the agent's edits.
        for out in ("artifacts/letter/content.html", "Artifacts/Letter/Document.HTML"):
            assert refused(call, f"{base}/export/docx", {"out": out}) == (
                400, "out must not overwrite the artifact's own content or main file")
        assert snapshot(tmp_path) == before

        edit(folder, ">Two<", ">Three<")
        with call(f"{base}/export/docx", {"out": "export/letter.docx"}) as response:
            result = json.loads(response.read())
        assert result["path"] == str(tmp_path / "export" / "letter.docx")
        assert result["notes"] == ["1 paragraph changed; word/document.xml rewritten, every other part kept as received"]
        with zipfile.ZipFile(tmp_path / "export" / "letter.docx") as package:
            assert b">Three</w:t>" in package.read("word/document.xml")

        # Moved paragraphs: the refusal names the block, and nothing is written.
        text = (folder / "content.html").read_text("utf-8")
        one = '<p data-src="/0/0"><span data-run="/0/0/0">One</span></p>'
        three = '<p data-src="/0/1"><span data-run="/0/1/0">Three</span></p>'
        (folder / "content.html").write_text(text.replace(f"{one}\n{three}", f"{three}\n{one}"), "utf-8")
        before = snapshot(tmp_path)
        status, message = refused(call, f"{base}/export/docx", {"out": "export/moved.docx"})
        assert status == 400 and "paragraph /0/" in message and "moved" in message, message
        status, message = refused(call, f"{base}/download/docx")
        assert status == 400 and "moved" in message, message
        assert snapshot(tmp_path) == before
    finally:
        shared.stop()


def test_an_imported_hangul_file_exports_only_to_hwpx(tmp_path: Path) -> None:
    """The Hangul export, the costliest, through its child: its open check prints nothing into
    the answer. Catches: Export DOCX of a Hangul file; an answer the server cannot read."""
    data = hangul_hwpx(p(r(SECT_PR + COLPR + t("첫 문단"))) + p(r(t("둘째 문단"))))
    shared, port, folder = imported_project(tmp_path, data, "양식.hwpx", built=False)
    base = f"http://127.0.0.1:{port}/artifacts/{urllib.parse.quote('양식')}"
    try:
        assert refused(call, f"{base}/export/docx", {}) == (
            400, "an imported document exports only to its received format, hwpx")
        edit(folder, ">둘째 문단<", ">셋째 문단<")
        with call(f"{base}/export/hwpx", {"out": "export/양식.hwpx"}) as response:
            result = json.loads(response.read())
        assert result["notes"] == ["1 paragraph changed; Contents/section0.xml rewritten, every other part kept as received"]
        with zipfile.ZipFile(tmp_path / "export" / "양식.hwpx") as package:
            assert "셋째 문단" in package.read("Contents/section0.xml").decode("utf-8")
    finally:
        shared.stop()


def import_url(port: int, name: str = "", accept_loss: bool = False) -> str:
    query = urllib.parse.urlencode({**({"name": name} if name else {}), "accept_loss": int(accept_loss)})
    return f"http://127.0.0.1:{port}/import?{query}"


def upload(port: int, data: bytes, file_name: str, **query):
    return post_bytes(import_url(port, **query), data, {"X-File-Name": urllib.parse.quote(file_name, safe="")})


def seeded(tmp_path: Path):
    """A served project with a slides artifact and nothing imported yet."""
    (tmp_path / "talk").mkdir()
    (tmp_path / "talk" / "talk.html").write_text(slides_html(), encoding="utf-8")
    return serve_project(tmp_path, {"talk": {"layout": "slides", "main": "talk/talk.html"}})


@needs_browser
def test_the_page_imports_a_file(tmp_path: Path) -> None:
    """Catches: an import that leaves no config entry or an unbuilt artifact; an .hwp taken
    without the owner's word; a damaged file or a hostile name that writes anything."""
    shared, port = seeded(tmp_path)
    config_path = tmp_path / ".html-mcp-web.yaml"
    try:
        with upload(port, LETTER, "편지.docx", name="letter") as response:
            answer = json.loads(response.read())
        assert answer == {"alias": "letter", "report": ["2 paragraphs"], "build_error": None}
        entry = yaml.safe_load(config_path.read_text("utf-8"))["artifacts"]["letter"]
        assert entry["received"] == "artifacts/letter/received.docx"
        artifact = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["letter"]
        assert artifact["received"] == "docx" and artifact.get("error") is None, artifact
        assert (tmp_path / "artifacts" / "letter" / "document.html").is_file()

        plain = hwpx.HwpxDocument.new().to_bytes(format="hwp")
        status, body = refused(upload, port, plain, "양식.hwp")
        assert status == 409
        asked = json.loads(body)
        assert asked["needs_confirmation"] is True
        assert asked["lines"][0] == "The .hwp file is converted to .hwpx and comes back as .hwpx."
        assert "양식" not in yaml.safe_load(config_path.read_text("utf-8"))["artifacts"]
        with upload(port, plain, "양식.hwp", accept_loss=True) as response:
            assert json.loads(response.read())["alias"] == "양식"
        assert wait_until(lambda: get_json(f"http://127.0.0.1:{port}/state")["artifacts"].get("양식"))["received"] == "hwpx"

        before = snapshot(tmp_path)
        assert refused(upload, port, b"PK\x03\x04 not a zip", "bad.docx") == (400, "not a .docx, .hwpx, .pptx or .hwp file")
        # The name as sent, percent-encoded: "...docx", whose stem is "..".
        status, message = refused(post_bytes, import_url(port), LETTER, {"X-File-Name": "..%2E.docx"})
        assert status == 400 and "cannot name an artifact" in message, message
        # The page has no --name: its refusals ask for another file name.
        status, message = refused(upload, port, LETTER, "편지.docx", name="letter")
        assert (status, message) == (400, "artifact 'letter' already exists; rename the file")
        status, message = refused(upload, port, LETTER, "letter.docx")
        assert (status, message) == (400, "artifact 'letter' already exists; rename the file")
        assert refused(post_bytes, import_url(port), LETTER, {"X-File-Name": "%E0%A4.docx"}) == (
            400, "X-File-Name must name the received file, percent-encoded as UTF-8")
        # Past the watcher's debounce, still nothing written and nothing served.
        time.sleep(1.5)
        assert snapshot(tmp_path) == before
        assert set(get_json(f"http://127.0.0.1:{port}/state")["artifacts"]) == {"talk", "letter", "양식"}
    finally:
        shared.stop()


# A stand-in for the child: records when it ran, and does what the test asks.
FAKE_WORKER = r"""
import json, os, sys, time
from pathlib import Path
job = json.loads(sys.argv[-1])
log = Path(sys.argv[1])
started = time.monotonic()
how = sys.argv[2]
if how == "sleep":
    time.sleep(float(sys.argv[3]))
    with log.open("a") as stream:
        stream.write(json.dumps([started, time.monotonic()]) + "\n")
    print(json.dumps({"refused": "stand-in"}))
elif how == "dies-after-config":
    # An import that wrote everything, its config entry last, and was killed before it answered.
    sys.path.insert(0, sys.argv[3])
    import urllib.request
    from html_mcp_web.received.importer import import_file
    project = Path(job["project"])
    import_file(project, Path(job["config"]), Path(job["data"]).read_bytes(), job["file_name"], port=job["port"])
    # Past the watcher's debounce; a SIGTERM before the end kills it outright, as it takes no interrupt.
    time.sleep(float(sys.argv[4]))
    with urllib.request.urlopen(f"http://127.0.0.1:{job['port']}/state", timeout=60) as response:
        listed = "dying" in json.loads(response.read())["artifacts"]
    log.write_text(json.dumps({"built": (project / "artifacts" / "dying" / "document.html").exists(),
                               "listed": listed}))
    os._exit(9)
"""


def fake_worker(tmp_path: Path, how: str, *args: str) -> tuple[list[str], Path]:
    script = tmp_path.parent / f"{tmp_path.name}-worker.py"
    script.write_text(FAKE_WORKER, "utf-8")
    log = tmp_path.parent / f"{tmp_path.name}-worker.log"
    return [sys.executable, str(script), str(log), how, *args], log


@needs_browser
@pytest.mark.parametrize("stopped", [False, True])
def test_an_import_that_dies_leaves_no_artifact_behind(tmp_path: Path, stopped: bool) -> None:
    """Catches: the server building (or serving) an artifact from a config entry an import
    wrote and could not take back; the entry and the folder left after the child died, or
    after it ran too long and was stopped."""
    shared, port = seeded(tmp_path)
    try:
        before = snapshot(tmp_path)
        shared.review.received_worker, log = fake_worker(tmp_path, "dies-after-config", str(REPO),
                                                         "60" if stopped else "2")
        if stopped:
            shared.review.received_seconds = 3.0
        status, message = refused(upload, port, LETTER, "dying.docx")
        if stopped:
            assert (status, message) == (503, "import failed: it took longer than 3 s and was stopped")
            assert not log.exists()
        else:
            # The exit code, not the child's traceback.
            assert (status, message) == (503, "import failed: its process ended with 9")
            assert json.loads(log.read_text()) == {"built": False, "listed": False}
        time.sleep(1.5)
        assert snapshot(tmp_path) == before
        assert set(get_json(f"http://127.0.0.1:{port}/state")["artifacts"]) == {"talk"}
    finally:
        shared.stop()


@needs_browser
def test_a_dying_import_keeps_what_others_wrote_meanwhile(tmp_path: Path) -> None:
    """Catches: the take-back of a dead import removing artifacts/ whole when the import made
    it, or writing back the config as it was before the import, so a page and a config entry
    another hand added while the import ran are lost."""
    from html_mcp_web.config import add_artifact

    shared, port = seeded(tmp_path)
    config_path = tmp_path / ".html-mcp-web.yaml"
    try:
        shared.review.received_worker, _ = fake_worker(tmp_path, "dies-after-config", str(REPO), "60")
        shared.review.received_seconds = 4.0

        def meanwhile():
            time.sleep(1.5)
            (tmp_path / "artifacts" / "other").mkdir(parents=True, exist_ok=True)
            (tmp_path / "artifacts" / "other" / "page.html").write_text(slides_html(), "utf-8")
            add_artifact(config_path, "other", {"layout": "slides", "main": "artifacts/other/page.html"})

        hand = threading.Thread(target=meanwhile)
        hand.start()
        status, message = refused(upload, port, LETTER, "dying.docx")
        hand.join()
        assert (status, message) == (503, "import failed: it took longer than 4 s and was stopped")
        assert (tmp_path / "artifacts" / "other" / "page.html").is_file()
        assert not (tmp_path / "artifacts" / "dying").exists()
        artifacts = yaml.safe_load(config_path.read_text("utf-8"))["artifacts"]
        assert set(artifacts) == {"talk", "other"}
        # The entry added meanwhile was held, and is applied once the import ended.
        wait_until(lambda: set(get_json(f"http://127.0.0.1:{port}/state")["artifacts"]) == {"talk", "other"})
    finally:
        shared.stop()


def test_a_dead_import_named_like_an_existing_artifact_takes_nothing_back(tmp_path: Path) -> None:
    """Catches: the take-back of an import that died before it wrote anything unlinking the
    received file, record, content and build of the artifact already there under that name,
    and removing its config entry."""
    shared, port, _ = imported_project(tmp_path, built=False)
    try:
        before = snapshot(tmp_path)
        shared.review.received_worker, _ = fake_worker(tmp_path, "sleep", "60")
        shared.review.received_seconds = 2.0
        assert refused(upload, port, LETTER, "letter.docx") == (
            503, "import failed: it took longer than 2 s and was stopped")
        assert snapshot(tmp_path) == before
        assert "letter" in get_json(f"http://127.0.0.1:{port}/state")["artifacts"]
    finally:
        shared.stop()


def test_a_dead_import_aimed_at_a_folder_holding_files_takes_nothing_back(tmp_path: Path) -> None:
    """Catches: the take-back unlinking files of the names an import writes from a folder that
    held them before the import (an orphan left by hand or by an earlier import)."""
    shared, port = seeded(tmp_path)
    orphan = tmp_path / "artifacts" / "orphan"
    (orphan / "media").mkdir(parents=True)
    for name in ("content.html", "document.html", "received.json", "received.docx", "media/image1.png"):
        (orphan / name).write_text(name, "utf-8")
    try:
        before = snapshot(tmp_path)
        shared.review.received_worker, _ = fake_worker(tmp_path, "sleep", "60")
        shared.review.received_seconds = 2.0
        assert refused(upload, port, LETTER, "orphan.docx") == (
            503, "import failed: it took longer than 2 s and was stopped")
        assert snapshot(tmp_path) == before
    finally:
        shared.stop()


# The real worker, paused once the import has written its config entry, until it is stopped.
PAUSED_WORKER = r"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from html_mcp_web.received import importer, worker
log = Path(sys.argv[1])
job = json.loads(sys.argv[-1])
written = importer.add_artifact
def pausing(*args, **keywords):
    written(*args, **keywords)
    time.sleep(60)
importer.add_artifact = pausing
imported = importer.import_file
def import_file(*args, **keywords):
    try:
        return imported(*args, **keywords)
    except KeyboardInterrupt:
        config = Path(job["config"]).read_text("utf-8")
        log.write_text(json.dumps({"folder": (Path(job["project"]) / "artifacts" / "dying").exists(),
                                   "entry": "dying" in config}))
        raise
importer.import_file = import_file
sys.argv = [sys.argv[0], sys.argv[-1]]
sys.exit(worker.main())
"""


@needs_browser
def test_the_worker_takes_back_an_import_it_is_stopped_in(tmp_path: Path) -> None:
    """The real worker, stopped by the server's timeout after the import wrote its config entry,
    takes the import back itself before it ends. Catches: SIGTERM not taken as an interrupt
    (the undo never runs, and only the server's take-back is left)."""
    shared, port = seeded(tmp_path)
    try:
        before = snapshot(tmp_path)
        script = tmp_path.parent / f"{tmp_path.name}-paused.py"
        script.write_text(PAUSED_WORKER, "utf-8")
        log = tmp_path.parent / f"{tmp_path.name}-paused.log"
        shared.review.received_worker = [sys.executable, str(script), str(log), str(REPO)]
        shared.review.received_seconds = 4.0
        status, message = refused(upload, port, LETTER, "dying.docx")
        assert (status, message) == (503, "import failed: it took longer than 4 s and was stopped")
        # Windows stops a process outright (TerminateProcess), with no signal it could take as an
        # interrupt: there the server's take-back is all that undoes the import.
        if sys.platform != "win32":
            assert json.loads(log.read_text()) == {"folder": False, "entry": False}
        assert snapshot(tmp_path) == before
    finally:
        shared.stop()


def counted_builds(monkeypatch, pause: float = 0.0) -> list:
    """Every build an ArtifactRuntime runs, each *pause* seconds longer, as a list of aliases."""
    from html_mcp_web.server import ArtifactRuntime

    built = []
    build = ArtifactRuntime.build

    def counted(runtime):
        built.append(runtime.alias)
        time.sleep(pause)
        build(runtime)

    monkeypatch.setattr(ArtifactRuntime, "build", counted)
    return built


@needs_browser
def test_an_imports_build_leaves_the_server_answering(tmp_path: Path, monkeypatch) -> None:
    """Catches: the new artifact built on the server's loop, which froze every page for the
    build's seconds (18.7 s for 20,000 paragraphs)."""
    built = counted_builds(monkeypatch, pause=3.0)
    shared, port = seeded(tmp_path)
    try:
        answers = []
        importing = threading.Thread(target=lambda: answers.append(json.loads(upload(port, LETTER, "letter.docx").read())))
        importing.start()
        slowest = 0.0
        while importing.is_alive():
            started = time.monotonic()
            get_json(f"http://127.0.0.1:{port}/state")
            slowest = max(slowest, time.monotonic() - started)
            time.sleep(0.2)
        importing.join()
        assert answers == [{"alias": "letter", "report": ["2 paragraphs"], "build_error": None}]
        assert built.count("letter") == 1 and slowest < 1.0, (built, slowest)
        assert (tmp_path / "artifacts" / "letter" / "document.html").is_file()
    finally:
        shared.stop()


def test_an_imports_build_that_takes_too_long_is_reported_and_not_tried_again(tmp_path: Path, monkeypatch) -> None:
    """Catches: a build past its time answered as a 500 with the artifact unlisted, and the
    stale artifact built again (and stopped again) at every later change to the config."""
    from html_mcp_web.config import add_artifact
    from html_mcp_web.server import ArtifactRuntime

    monkeypatch.setattr(ArtifactRuntime, "BUILD_SECONDS", 0.01)
    built = counted_builds(monkeypatch)
    shared, port = seeded(tmp_path)
    try:
        with upload(port, LETTER, "letter.docx") as response:
            answer = json.loads(response.read())
        stopped = "the build took longer than 0.01 s and was stopped"
        assert answer == {"alias": "letter", "report": ["2 paragraphs"], "build_error": stopped}
        assert get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["letter"]["build_error"] == stopped
        (tmp_path / "more").mkdir()
        (tmp_path / "more" / "more.html").write_text(slides_html(), "utf-8")
        add_artifact(tmp_path / ".html-mcp-web.yaml", "more", {"layout": "slides", "main": "more/more.html"})
        wait_until(lambda: "more" in get_json(f"http://127.0.0.1:{port}/state")["artifacts"])
        time.sleep(1.0)
        assert built.count("letter") == 1, built
        assert get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["letter"]["build_error"] == stopped
    finally:
        shared.stop()


def test_an_imports_build_that_fails_any_way_is_reported_and_the_artifact_served(tmp_path: Path, monkeypatch) -> None:
    """Catches: an exception from the build other than its timeout answered as a 500, with the
    import done and its artifact never served."""
    from html_mcp_web.server import ArtifactRuntime

    def broken(runtime):
        raise RuntimeError("the builder broke")

    monkeypatch.setattr(ArtifactRuntime, "build", broken)
    shared, port = seeded(tmp_path)
    try:
        with upload(port, LETTER, "letter.docx") as response:
            assert json.loads(response.read()) == {"alias": "letter", "report": ["2 paragraphs"],
                                                   "build_error": "the builder broke"}
        assert "letter" in get_json(f"http://127.0.0.1:{port}/state")["artifacts"]
    finally:
        shared.stop()


def test_exports_run_one_at_a_time_and_a_slow_one_is_stopped(tmp_path: Path) -> None:
    """Catches: two exports run at once (each may take gigabytes); an export that never ends
    holding the server; a stopped export leaving a file at its out or beside it."""
    shared, port, folder = imported_project(tmp_path, built=False)
    url = f"http://127.0.0.1:{port}/artifacts/letter/export/docx"
    try:
        shared.review.received_worker, log = fake_worker(tmp_path, "sleep", "1")
        answers = []
        runs = [threading.Thread(target=lambda: answers.append(refused(call, url, {}))) for _ in range(2)]
        for run in runs:
            run.start()
        for run in runs:
            run.join()
        assert answers == [(400, "stand-in")] * 2
        (first, first_end), (second, _) = sorted(json.loads(line) for line in log.read_text().splitlines())
        assert second >= first_end, (first, first_end, second)

        before = snapshot(tmp_path)
        shared.review.received_worker, _ = fake_worker(tmp_path, "sleep", "60")
        shared.review.received_seconds = 1.0
        status, message = refused(call, url, {"out": "export/slow.docx"})
        assert (status, message) == (503, "docx export failed: it took longer than 1 s and was stopped")
        assert snapshot(tmp_path) == before
        shared.review.received_worker = shared.review.RECEIVED_WORKER
        shared.review.received_seconds = shared.review.RECEIVED_SECONDS
        with call(url, {"out": "export/after.docx"}) as response:
            assert json.loads(response.read())["path"] == str(tmp_path / "export" / "after.docx")
    finally:
        shared.stop()


SERVE = r"""
import sys
sys.path.insert(0, sys.argv[2])
from html_mcp_web.config import load_config
from html_mcp_web.project_server import SharedProjectServer
from pathlib import Path
shared = SharedProjectServer(load_config(Path(sys.argv[1])))
shared.ensure()
print("serving", flush=True)
sys.stdin.read()
shared.stop()
"""

PARAGRAPHS = 20_000


def memory(pid: int) -> dict[str, int]:
    """The process's resident and peak resident memory, in MiB."""
    fields = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
    return {name: int(fields[name].split()[0]) // 1024 for name in ("VmRSS", "VmHWM")}


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_an_exports_memory_does_not_stay_in_the_server(tmp_path: Path) -> None:
    """Catches: the export of an imported document run inside the server's own process, whose
    peak (here some 200 MiB for 20,000 paragraphs, 1.7 GiB at the budget) the server then keeps.
    The server runs in a process of its own, so its peak is its own."""
    config_path = tmp_path / ".html-mcp-web.yaml"
    # Paragraphs as test_docx_patch's cost test writes them: a bold run, then a plain one.
    body = "".join(f'<w:p><w:pPr><w:jc w:val="left"/></w:pPr><w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">'
                   f'Paragraph {n} has </w:t></w:r><w:r><w:t>some words</w:t></w:r></w:p>' for n in range(PARAGRAPHS))
    folder = tmp_path / import_file(tmp_path, config_path, word_docx(body), "big.docx", native=False)["folder"]
    del body
    target = f'<span data-run="/0/{PARAGRAPHS // 2}/2">some words</span>'
    edit(folder, target, target.replace("some", "other"))
    # A main file newer than the content, so the server builds nothing.
    (folder / "document.html").write_text("<!doctype html><body></body>", "utf-8")
    # The port taken last, so no other test's server takes it while the document is made.
    port = available_port()
    config = yaml.safe_load(config_path.read_text("utf-8"))
    config_path.write_text(yaml.safe_dump({**config, "port": port}, sort_keys=False, allow_unicode=True), "utf-8")
    server = subprocess.Popen([sys.executable, "-c", SERVE, str(config_path), str(REPO)], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, text=True)
    try:
        assert server.stdout.readline().strip() == "serving"
        before = memory(server.pid)
        with call(f"http://127.0.0.1:{port}/artifacts/big/export/docx", {}) as response:
            notes = json.loads(response.read())["notes"]
        after = memory(server.pid)
        assert notes == ["1 paragraph changed; word/document.xml rewritten, every other part kept as received"]
        assert after["VmHWM"] - before["VmHWM"] < 40, (before, after)
        assert after["VmRSS"] - before["VmRSS"] < 40, (before, after)
    finally:
        server.stdin.close()
        try:
            server.wait(timeout=30)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


@needs_browser
def test_a_shell_import_beside_a_running_server_builds_once_and_cleanly(tmp_path: Path, monkeypatch) -> None:
    """Catches: the CLI and a review server watching the project building one artifact at once
    and unlinking each other's pour file, so the import was taken back (exit 1) or the page
    showed a build error on a fresh import."""
    from html_mcp_web.cli import main

    shared, port, _ = imported_project(tmp_path)
    paragraphs = "".join(f"<w:p><w:r><w:t>Paragraph {n} of a long received file.</w:t></w:r></w:p>"
                         for n in range(3000))
    received = tmp_path.parent / f"{tmp_path.name}-in" / "long.docx"
    received.parent.mkdir()
    received.write_bytes(word_docx(paragraphs))
    monkeypatch.chdir(tmp_path)
    try:
        assert main(["import", str(received)]) == 0
        state = wait_until(lambda: get_json(f"http://127.0.0.1:{port}/state")["artifacts"].get("long"), timeout=60)
        # Whatever the server built meanwhile has ended, and no pour file of either is left.
        time.sleep(3)
        state = get_json(f"http://127.0.0.1:{port}/state")["artifacts"]["long"]
        assert state["build_error"] is None
        assert "Paragraph 2999" in (tmp_path / "artifacts/long/document.html").read_text("utf-8")
        assert not list((tmp_path / "artifacts/long").glob(".*pour*"))
    finally:
        shared.stop()


def test_a_file_past_the_pages_limit_is_refused_naming_the_limit_and_the_shell(tmp_path: Path) -> None:
    """Final review Minor 3. Catches: the page's import of a file over 64 MiB answered with
    aiohttp's own 413 ("Maximum request body size 67108864 exceeded."), which names neither the
    limit in a reader's terms nor the shell import that takes the file."""
    shared, port = seeded(tmp_path)
    try:
        status, message = refused(upload, port, b"\0" * (64 * 1024 * 1024 + 1), "big.docx")
        assert status == 413
        assert message == ("big.docx is larger than the 64 MiB the page takes; import it from a shell in the "
                           "project's folder: html-mcp-web import big.docx")
        assert not (tmp_path / "artifacts").exists()
    finally:
        shared.stop()


@needs_browser
def test_a_picture_shows_in_a_folder_named_with_a_hash_or_a_percent(tmp_path: Path) -> None:
    """Final review Minor 2. Catches: a picture's src written with its folder unescaped, so a
    received "#3 계약서.docx" or "50% 할인.docx" lost its pictures on the page (# began a
    fragment, %25 decoded to %) while content and record still agreed."""
    from tests.test_received_importer import letter

    data = letter()
    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    folders = [tmp_path / import_file(tmp_path, config_path, data, name, port=port)["folder"]
               for name in ("#3 계약서.docx", "50% 할인.docx")]
    from html_mcp_web.config import load_config
    from html_mcp_web.project_server import SharedProjectServer

    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    try:
        for folder in folders:
            src = re.search(r'<img [^>]*src="([^"]+)"', (folder / "content.html").read_text("utf-8")).group(1)
            # As a browser sends it: spaces and letters past ASCII percent-encoded, the escapes kept.
            url = urllib.parse.urljoin(f"http://127.0.0.1:{port}/project/", urllib.parse.quote(src, safe="/%"))
            with call(url) as response:
                assert response.read() == next((folder / "media").iterdir()).read_bytes()
            built = wait_until(lambda: (folder / "document.html").is_file() and (folder / "document.html").read_text(
                "utf-8"), timeout=60)
            assert f'src="{src}"' in built
    finally:
        shared.stop()
