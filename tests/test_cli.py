import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from html_mcp_web import config as config_module
from html_mcp_web.cli import main
from tests.html_chrome import CHROME

REPO = Path(__file__).resolve().parents[1]
# The template shims import the engine from this checkout, whichever package is installed.
BUILD_ENV = {**os.environ, "PYTHONPATH": str(REPO)}



def test_init_creates_documented_config(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", "slides", "--main", "brief.html", "--port", "9010"]) == 0
    text = (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")
    assert "artifacts:" in text
    assert "  talk:" in text
    assert "    layout: slides" in text
    assert "    main: brief.html" in text
    assert "port: 9010" in text


def test_init_declares_template_pair(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", "slides", "--main", "slides.html", "--template", "neutral-slides"]) == 1
    assert "together" in capsys.readouterr().err
    assert not (tmp_path / ".html-mcp-web.yaml").exists()
    assert main(["init", "--name", "talk", "--layout", "slides", "--main", "slides.html",
                 "--template", "neutral-slides", "--content", "content.html"]) == 0
    text = (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")
    assert "    template: neutral-slides" in text
    assert "    content: content.html" in text


def test_init_and_config_accept_a_named_guideline(tmp_path: Path, monkeypatch) -> None:
    user_config = tmp_path / "user-config"
    for name in ("first", "second"):
        path = user_config / "guidelines" / name / "GUIDELINE.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"# {name}\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user_config)
    monkeypatch.chdir(tmp_path)

    assert main(["init", "--name", "talk", "--layout", "slides", "--guideline", "first"]) == 0
    assert "guideline: first" in (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")
    assert main(["config", "guideline", "second"]) == 0
    assert "guideline: second" in (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")


def test_config_changes_port(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", "report"]) == 0
    assert main(["config", "port", "9020"]) == 0
    assert "port: 9020" in (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")


def test_init_requires_layout(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        main(["init"])


def test_init_requires_a_name(tmp_path: Path, monkeypatch) -> None:
    # The artifact goes by the name the user chose: the review page's tab shows it.
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        main(["init", "--layout", "slides"])
    assert list(tmp_path.iterdir()) == []


def test_config_turns_the_banned_words_off_and_on(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", "report"]) == 0
    for value in ("false", "true"):
        assert main(["config", "banned_words", value]) == 0
        capsys.readouterr()
        assert main(["config", "banned_words"]) == 0
        assert capsys.readouterr().out.strip().lower() == value
    assert main(["config", "banned_words", "off"]) == 1


def test_mcp_command_starts_without_project_config(tmp_path: Path, monkeypatch) -> None:
    """The relay's child starts the MCP server and knows a relay runs it. The flag is this
    test's own, so the tests after it see a server no relay runs."""
    from html_mcp_web import mcp_server
    from html_mcp_web.shared import relay

    starts = []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mcp_server, "main", lambda start_dir: starts.append(start_dir))
    monkeypatch.setattr(relay, "relayed", False)

    assert main(["mcp", "--child"]) == 0
    assert starts == [tmp_path] and relay.relayed


def test_neutral_slides_build_guarded_pages_and_speaker_scripts(tmp_path: Path) -> None:
    content = tmp_path / "content.html"
    slides = tmp_path / "slides.html"
    content.write_text(
        """<!doctype html>
<meta charset="utf-8">
<title>Review</title>
<body data-author="Researcher" data-meta="Laboratory|University">
<aside class="script"><p>Cover greeting.</p></aside>
<section data-title="Results">
  <p class="lead">Measured result.</p>
  <aside class="script"><p>Result explanation.</p></aside>
</section>
</body>
""",
        encoding="utf-8",
    )
    builder = Path(__file__).parents[1] / "templates" / "neutral-slides" / "build.py"

    result = subprocess.run(
        [sys.executable, str(builder), str(content), str(slides)],
        capture_output=True,
        text=True,
        check=True,
        env=BUILD_ENV,
    )

    output = slides.read_text(encoding="utf-8")
    assert "cover + 1 slides, 2 scripts" in result.stdout
    assert output.count('data-layout-guard') == 1
    assert output.count('class="script-block"') == 2
    assert '<section class="page cover">' in output
    # Each script rides in the flow right after the page it belongs to, inside main.pages,
    # so nothing has to compute where it goes.
    assert output.index('class="script-block"') < output.index("</main>")
    before_each_script = output.split('<div class="script-block">')[:-1]
    assert all(chunk.rstrip().endswith("</section>") for chunk in before_each_script)


def test_neutral_report_builds_a_numbered_flow_for_the_columns(tmp_path: Path, monkeypatch, capsys) -> None:
    """The flow the pour sets into pages: numbered heads, captions, citations and the
    references. It is read before Chrome sets the pages, which the next test covers."""
    import importlib

    engine = importlib.import_module("html_mcp_web.report.build")
    monkeypatch.setattr(engine, "set_pages", lambda document: document.read_text(encoding="utf-8"))
    content = tmp_path / "content.html"
    report = tmp_path / "report.html"
    content.write_text(
        """<!doctype html>
<meta charset="utf-8">
<title>Experiment Report</title>
<body data-author="Research Team" data-meta="Evaluation|13 August 2026" data-lang="ko">
<section data-title="Abstract" data-abstract><p>Summary.</p></section>
<section data-title="Results">
  <p>As measured <cite>a</cite>.</p>
  <h3>Accuracy</h3>
  <figure><table><tbody><tr><td>Alpha</td><td>18.4%</td></tr></tbody></table><figcaption>Accuracy.</figcaption></figure>
  <figure><img src="x.png" alt=""><figcaption>A drawing.</figcaption></figure>
</section>
<ol class="references"><li id="a">A. Author. 2026. A Paper.</li></ol>
</body>
""",
        encoding="utf-8",
    )
    engine.build(content, report, Path(__file__).parents[1] / "templates" / "neutral-report")

    output = report.read_text(encoding="utf-8")
    assert "2 sections, 1 figures, 1 tables" in capsys.readouterr().out
    assert '<main class="pages"></main>' in output
    assert '<html lang="ko">' in output
    assert '<h2 class="abstract">Abstract</h2>' in output
    assert '<h2><span class="secno">1</span>Results</h2>' in output
    assert '<span class="secno">1.1</span><span lang="en">Accuracy</span>' in output
    # A table's caption stands above it and a figure's below, each numbered in its kind.
    assert '<figure class="table"><figcaption><span class="caption-label">Table 1: </span>' in output
    assert '<span class="caption-label">Figure 1: </span><span lang="en">A</span> <span lang="en">drawing.</span></figcaption></figure>' in output
    assert '<span class="cite"><span lang="en">[1]</span></span>' in output
    assert '<li id="a"><span class="bib-no">[1]</span>A. Author. 2026. A Paper.</li>' in output
    assert "TECHNICAL REPORT" not in output
    # A hundredth of a pixel between the letters, as the slide engine carries: it keeps
    # Safari off the measuring path that opens a gap before an inline box of another size.
    assert "letter-spacing: 0.01px;" in output


def test_mcp_check_names_the_tools_without_serving(tmp_path: Path, monkeypatch, capsys) -> None:
    """A registration is only ever judged by whether a client connects, so a server that
    dies at import is found out after it is registered. --check builds the same server
    the same way and names its tools, from a directory with no project in it."""
    from html_mcp_web.cli import main

    monkeypatch.chdir(tmp_path)
    assert main(["mcp", "--check"]) == 0
    said = capsys.readouterr().out
    assert said.startswith("html-mcp: 10 tools ("), said
    for tool in ("guide", "read_comments", "write_comments", "image", "figure", "layout", "read_document",
                 "edit_document", "listen", "setup_info"):
        assert tool in said


def test_a_missing_mcp_import_is_reported_as_it_failed(monkeypatch, capsys) -> None:
    """An install that had mcp 2.x failed the import with a message naming the rename and
    the pin that fixes it, and the line printed in its place said the package was not
    installed. The error is reported as it failed, so that message reaches the reader."""
    from html_mcp_web import mcp_server

    monkeypatch.setattr(mcp_server, "MISSING_MCP", ImportError(
        "No module named 'mcp.server.fastmcp'. This is mcp 2.x, where FastMCP was renamed"))
    with pytest.raises(SystemExit) as stopped:
        mcp_server._check_dependencies()
    assert stopped.value.code == 1
    said = capsys.readouterr().err
    assert "This is mcp 2.x, where FastMCP was renamed" in said, said
    assert "html-mcp-web[mcp]" in said


@pytest.mark.parametrize("layout, width, height", [("slides", "1280px", "720px"), ("report", "210mm", "297mm"), ("document", "210mm", "297mm")])
def test_init_creates_a_viewable_plain_document(tmp_path, monkeypatch, layout, width, height):
    from html_mcp_web.template_content import ContentParser, Element
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", layout, "--main", "html/brief.html"]) == 0
    text = (tmp_path / "html/brief.html").read_text(encoding="utf-8")
    parser = ContentParser()
    parser.feed(text)
    parser.close()
    html = next(x for x in parser.root.children if isinstance(x, Element) and x.tag == "html")
    body = next(x for x in html.children if isinstance(x, Element) and x.tag == "body")
    children = [x for x in body.children if isinstance(x, Element)]
    assert len(children) == 1 and children[0].tag == "main" and children[0].attributes["class"] == "pages"
    pages = [x for x in children[0].children if isinstance(x, Element)]
    assert len(pages) == 1 and pages[0].tag == "section" and pages[0].attributes["class"] == "page"
    assert width in text and height in text


@pytest.mark.parametrize("layout", ["slides", pytest.param("report", marks=pytest.mark.skipif(
    CHROME is None, reason="a report is set in Chrome")), pytest.param("document", marks=pytest.mark.skipif(
    CHROME is None, reason="a document is set in Chrome"))])
def test_init_builds_missing_template_output(tmp_path, monkeypatch, layout):
    from html_mcp_web.template_content import parse_document_content, parse_template_content
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", layout, "--main", "output/main.html",
                 "--template", f"neutral-{layout}", "--content", "source/content.html"]) == 0
    output = (tmp_path / "output/main.html").read_text(encoding="utf-8")
    assert '<main class="pages">' in output
    if layout == "document":
        # A new document starts on the starter page, which names the kind and its exports.
        blocks = parse_document_content(tmp_path / "source/content.html").blocks
        assert [block.tag for block in blocks].count("h1") == 1 and "h2" in [block.tag for block in blocks]
        assert "exports it to Word (DOCX), Hangul (HWPX) and PDF" in output
        assert "data-frozen" in output and output.count('class="column"') == output.count('<section class="page"')
        return
    parsed = parse_template_content(tmp_path / "source/content.html")
    if layout == "report":
        # A new paper starts on the starter page: an abstract that says what a paper is, and
        # sections with a table.
        assert [section.title for section in parsed.sections][:2] == ["Abstract", "Introduction"]
        assert "two columns" in output and "<table" in output
    else:
        assert len(parsed.sections) == 1
    if layout == "slides":
        assert output.count('<section class="page') == 2
    else:
        # A report's pages are set when it is built, every line in its place.
        assert "data-frozen" in output and '<section class="page"' in output and 'class="ln' in output


@pytest.mark.parametrize("named, written", [("paper", "report"), ("report", "report"), ("document", "document"),
                                            ("slides", "slides")])
def test_init_takes_a_kind_by_what_a_person_calls_it(tmp_path, monkeypatch, named, written):
    """A paper is named paper on the command line and written report in the config, which
    existing projects keep."""
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", named, "--main", "a/main.html"]) == 0
    assert f"    layout: {written}" in (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")


def test_init_help_names_each_kind_by_what_it_exports(capsys):
    with pytest.raises(SystemExit):
        main(["init", "--help"])
    said = " ".join(capsys.readouterr().out.split())
    document, slides, paper = (said.index(word) for word in ("document (A4", "slides (16:9", "paper (A4"))
    assert document < slides < paper
    assert "exports Word, Hangul and PDF" in said and "exports PowerPoint" in said and "two columns like a journal" in said


def test_init_refuses_a_template_of_another_kind(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "memo", "--layout", "document", "--main", "memo/document.html",
                 "--template", "neutral-report", "--content", "memo/content.html"]) == 1
    said = capsys.readouterr().err
    assert "makes a paper" in said and "--template neutral-document" in said and "--layout paper" in said
    assert list(tmp_path.iterdir()) == []


def test_config_refuses_a_layout_its_template_does_not_build_and_sets_the_pair_together(tmp_path, monkeypatch, capsys):
    """A paper switched to a document by its layout alone failed at the next save while the
    page went on showing the old build: config refuses the layout or the template alone, names
    the command that sets both, and sets both in one command."""
    import yaml

    monkeypatch.chdir(tmp_path)
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "content.html").write_text("<!doctype html><title>x</title><body></body>", encoding="utf-8")
    (tmp_path / ".html-mcp-web.yaml").write_text(yaml.safe_dump({"artifacts": {"sample": {
        "layout": "report", "main": "paper/report.html", "template": "neutral-report",
        "content": "paper/content.html"}}}), encoding="utf-8")
    before = (tmp_path / ".html-mcp-web.yaml").read_bytes()
    assert main(["config", "artifacts.sample.layout", "document"]) == 1
    said = " ".join(capsys.readouterr().err.split())
    assert "would be a document (layout document) built by the template 'neutral-report', which makes a paper" in said
    assert ("html-mcp-web config artifacts.sample.layout document artifacts.sample.template neutral-document"
            in said), said
    assert "Change an artifact's kind" in said
    assert main(["config", "artifacts.sample.template", "neutral-document"]) == 1
    said = " ".join(capsys.readouterr().err.split())
    assert "artifacts.sample.layout document artifacts.sample.template neutral-document" in said
    assert (tmp_path / ".html-mcp-web.yaml").read_bytes() == before
    # The pair is set together, and "paper" names the two-column layout.
    assert main(["config", "artifacts.sample.layout", "document", "artifacts.sample.template", "neutral-document"]) == 0
    assert yaml.safe_load((tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8"))["artifacts"]["sample"] == {
        "layout": "document", "main": "paper/report.html", "template": "neutral-document", "content": "paper/content.html"}
    assert main(["config", "artifacts.sample.template", "neutral-report", "artifacts.sample.layout", "paper"]) == 0
    assert yaml.safe_load((tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8"))["artifacts"]["sample"][
        "layout"] == "report"
    # A key without its value is refused, and a template whose kind cannot be told is let through.
    assert main(["config", "artifacts.sample.layout", "document", "artifacts.sample.template"]) == 1
    user = tmp_path / "user-config"
    (user / "templates" / "odd").mkdir(parents=True)
    (user / "templates" / "odd" / "build.py").write_text("import sys\n", encoding="utf-8")
    monkeypatch.setattr(config_module, "USER_CONFIG_DIR", user)
    assert main(["config", "artifacts.sample.template", "odd"]) == 0


def test_init_preserves_existing_sources_and_outputs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    main_file = tmp_path / "main.html"
    main_file.write_bytes(b"existing main")
    assert main(["init", "--name", "talk", "--layout", "slides", "--main", "main.html"]) == 0
    assert main_file.read_bytes() == b"existing main"
    (tmp_path / ".html-mcp-web.yaml").unlink()
    (tmp_path / "content.html").write_bytes(b"existing content")
    assert main(["init", "--name", "talk", "--layout", "slides", "--main", "main.html",
                 "--template", "neutral-slides", "--content", "content.html"]) == 0
    assert main_file.read_bytes() == b"existing main"
    assert (tmp_path / "content.html").read_bytes() == b"existing content"


def test_init_refuses_to_pair_new_content_with_existing_output(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "main.html").write_text("existing main", encoding="utf-8")
    assert main(["init", "--name", "talk", "--layout", "slides", "--main", "main.html",
                 "--template", "neutral-slides", "--content", "content.html"]) == 1
    assert not (tmp_path / ".html-mcp-web.yaml").exists()
    assert not (tmp_path / "content.html").exists()
    assert (tmp_path / "main.html").read_text(encoding="utf-8") == "existing main"


def test_init_rejects_missing_template_before_creating_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["init", "--name", "talk", "--layout", "slides", "--template", "missing-template",
                 "--content", "content.html"]) == 1
    assert list(tmp_path.iterdir()) == []


PROJECT = """# The bakery's pages.
artifacts:
  talk:
    layout: slides   # shown on Friday
    main: artifacts/talk/slides.html
guideline: neutral-slides
port: 9010
"""


@pytest.mark.parametrize("layout, main_name", [("slides", "slides.html"), pytest.param(
    "document", "document.html", marks=pytest.mark.skipif(CHROME is None, reason="a document is set in Chrome")),
    pytest.param("paper", "report.html", marks=pytest.mark.skipif(CHROME is None, reason="a paper is set in Chrome"))])
def test_add_gives_a_project_another_artifact_with_a_starter(tmp_path, monkeypatch, layout, main_name):
    """A second artifact had to be written into the config by hand: init refuses a folder that has a
    config, and config sets only the keys that are there. add makes the starter and the page built
    from it in the artifact's own folder, from a folder below the config too, and keeps every other
    line of the config."""
    import yaml

    (tmp_path / ".html-mcp-web.yaml").write_text(PROJECT, encoding="utf-8")
    (tmp_path / "artifacts/talk").mkdir(parents=True)
    monkeypatch.chdir(tmp_path / "artifacts/talk")
    template = {"slides": "neutral-slides", "document": "neutral-document", "paper": "neutral-report"}[layout]
    assert main(["add", "--name", "rye", "--layout", layout, "--template", template]) == 0
    text = (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8")
    entry = {"layout": "report" if layout == "paper" else layout, "main": f"artifacts/rye/{main_name}",
             "template": template, "content": "artifacts/rye/content.html"}
    assert yaml.safe_load(text)["artifacts"]["rye"] == entry
    assert [line for line in text.splitlines() if line in PROJECT.splitlines()] == PROJECT.splitlines()
    assert sorted(path.name for path in (tmp_path / "artifacts/rye").iterdir()) == sorted(["content.html", main_name])


def test_add_keeps_the_files_that_are_there_and_takes_paths(tmp_path, monkeypatch):
    import yaml

    (tmp_path / ".html-mcp-web.yaml").write_text(PROJECT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "bread").mkdir()
    written = '<!doctype html><title>Rye</title><body data-author="" data-meta=""><section data-title="Rye"><p>Rest it.</p></section></body>'
    (tmp_path / "bread/rye.html").write_text(written, encoding="utf-8")
    assert main(["add", "--name", "rye", "--layout", "slides", "--template", "neutral-slides",
                 "--content", "bread/rye.html", "--main", "bread/built.html"]) == 0
    assert (tmp_path / "bread/rye.html").read_text(encoding="utf-8") == written
    assert "Rest it." in (tmp_path / "bread/built.html").read_text(encoding="utf-8")
    # Without a template the page itself is the source, as init makes it.
    assert main(["add", "--name", "plain", "--layout", "slides"]) == 0
    artifacts = yaml.safe_load((tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8"))["artifacts"]
    assert list(artifacts) == ["talk", "rye", "plain"]
    assert artifacts["plain"] == {"layout": "slides", "main": "artifacts/plain/slides.html"}
    assert "1280px" in (tmp_path / "artifacts/plain/slides.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("options, said", [
    (["--name", "talk", "--layout", "slides", "--template", "neutral-slides"], "artifact 'talk' already exists"),
    (["--name", "rye", "--layout", "document", "--template", "neutral-slides"], "makes a slides"),
    (["--name", "rye", "--layout", "slides", "--template", "no-such-template"], "template builder not found"),
    (["--name", "rye", "--layout", "slides", "--content", "rye/content.html"], "template and content must be set together"),
    (["--name", "rye", "--layout", "slides", "--main", "artifacts/talk/rye.html"], "keep their files in one folder"),
    (["--name", "a/b", "--layout", "slides"], "cannot name an artifact"),
])
def test_add_refuses_before_it_writes_anything(tmp_path, monkeypatch, capsys, options, said):
    (tmp_path / ".html-mcp-web.yaml").write_text(PROJECT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["add", *options]) == 1
    assert said in capsys.readouterr().err
    assert [path.name for path in tmp_path.iterdir()] == [".html-mcp-web.yaml"]
    assert (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8") == PROJECT


def test_add_needs_a_project(tmp_path, monkeypatch, capsys):
    from html_mcp_web import cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "find_config", lambda start: None)
    assert main(["add", "--name", "rye", "--layout", "slides"]) == 1
    assert "html-mcp-web init" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_add_names_the_artifact_in_the_config_only_once_it_is_built(tmp_path, monkeypatch):
    """A review server watching the project builds what the config names, so an entry written first
    had two builds write one file."""
    from html_mcp_web import cli

    (tmp_path / ".html-mcp-web.yaml").write_text(PROJECT, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    seen = []
    monkeypatch.setattr(cli, "_build_main", lambda builder, content, main_file: seen.append(
        (content.is_file(), (tmp_path / ".html-mcp-web.yaml").read_text(encoding="utf-8") == PROJECT)))
    assert main(["add", "--name", "rye", "--layout", "slides", "--template", "neutral-slides"]) == 0
    assert seen == [(True, True)]


def _own_calls():
    """Each call in the package's own modules, with the file it is in. The modules shared with
    the other review tools are checked where they are written."""
    import ast

    package = REPO / "html_mcp_web"
    for path in sorted(package.rglob("*.py")):
        if "shared" in path.relative_to(package).parts:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                yield path.relative_to(package).as_posix(), node


def test_no_process_the_package_starts_is_given_the_servers_own_input() -> None:
    """Under an agent the server's input is the pipe the agent talks to it through. A child
    that inherits it holds it, and on Windows a child then may never start: every process the
    package starts is given stdin=DEVNULL, or a pipe of its own (PIPE, or run's input=) that it
    is sent its job through, as the editors' host is."""
    import ast

    missing = []
    for name, node in _own_calls():
        if not isinstance(node.func, ast.Attribute):
            continue
        if node.func.attr in ("create_subprocess_exec", "Popen") or (
                node.func.attr == "run" and getattr(node.func.value, "id", "") == "subprocess"):
            given = {keyword.arg: keyword.value for keyword in node.keywords}
            stdin = given.get("stdin")
            if not ("input" in given or isinstance(stdin, ast.Attribute) and stdin.attr in ("DEVNULL", "PIPE")):
                missing.append(f"{name}:{node.lineno}")
    assert missing == []


def test_what_a_child_process_prints_is_never_read_in_the_systems_code_page() -> None:
    """Windows reads a child's output in its code page unless told otherwise, which has no
    letter of a Korean folder's name on most systems: no call asks for text without naming
    the encoding."""
    import ast

    unnamed = []
    for name, node in _own_calls():
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        as_text = any(isinstance(keywords.get(word), ast.Constant) and keywords[word].value is True
                      for word in ("text", "universal_newlines"))
        if as_text and "encoding" not in keywords:
            unnamed.append(f"{name}:{node.lineno}")
    assert unnamed == []


# A two-page deck whose first page has a figure: its labels sit on a layer drawn in the
# figure's own units and scaled down to the figure, as a template's lifted figure HTML does,
# one of them past the page's right edge before the scale.
LABELLED_DECK = """<!doctype html>
<html><head><meta charset="utf-8"><style>
body { margin: 0; }
section.page { position: relative; width: 1280px; height: 720px; overflow: hidden; }
.ground { position: absolute; inset: 0; background: rgb(30, 90, 200); }
.figure { position: relative; width: 600px; height: 300px; }
.labels { position: absolute; left: 0; top: 0; width: 1600px; height: 800px; transform-origin: 0 0; transform: scale(0.375); }
.label { position: absolute; left: 1500px; top: 700px; width: 90px; height: 40px; }
</style></head><body><main class="pages">
<section class="page"><div class="ground"></div><div class="figure"><div class="labels"><div class="label">far</div></div></div></section>
<section class="page"><div class="ground"></div></section>
</main></body></html>
"""


def blue(pixel: tuple[int, int, int]) -> bool:
    """The ground's colour, within the step the PDF's colour conversion moves it."""
    return max(abs(value - wanted) for value, wanted in zip(pixel, (30, 90, 200))) <= 3


def project_with(folder: Path, artifacts: dict[str, str]) -> Path:
    """A slides project with these artifacts, each alias's main file holding its HTML."""
    import yaml

    folder.mkdir()
    entries = {}
    for number, (alias, page) in enumerate(artifacts.items()):
        main = folder / f"a{number}" / "slides.html"
        main.parent.mkdir()
        main.write_text(page, encoding="utf-8")
        entries[alias] = {"layout": "slides", "main": main.relative_to(folder).as_posix()}
    (folder / ".html-mcp-web.yaml").write_text(yaml.safe_dump({"artifacts": entries, "port": 8799}),
                                              encoding="utf-8")
    return folder


def files_in(folder: Path) -> dict[str, tuple[int, int] | None]:
    return {path.relative_to(folder).as_posix(): (path.stat().st_mtime_ns, path.stat().st_size)
            if path.is_file() else None for path in folder.rglob("*")}


@pytest.mark.skipif(CHROME is None, reason="pages are printed in Chrome")
def test_render_prints_each_artifact_into_its_folder_and_leaves_the_project_as_it_was(
        tmp_path: Path, monkeypatch, capsys) -> None:
    """Another session's project is printed from a shell with nothing of the command left in
    it: no lock, no comment store, no rebuilt main file, and its own server's port unused. A
    templated artifact whose content is newer than its main file is printed as last built,
    and the command says so."""
    import yaml
    from PIL import Image

    project = project_with(tmp_path / "project", {"talk/one": LABELLED_DECK, "notes": LABELLED_DECK})
    data = yaml.safe_load((project / ".html-mcp-web.yaml").read_text(encoding="utf-8"))
    data["artifacts"]["notes"].update(template="neutral-slides", content="a1/content.html")
    (project / ".html-mcp-web.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    (project / "a1" / "content.html").write_text("<section data-title='Notes'><p>new</p></section>", encoding="utf-8")
    later = (project / "a1" / "slides.html").stat().st_mtime + 60
    os.utime(project / "a1" / "content.html", (later, later))
    (project / ".html-mcp-web" / "comments").mkdir(parents=True)
    (project / ".html-mcp-web" / "comments" / "notes.json").write_text('{"version": 2, "comments": []}', encoding="utf-8")
    before = files_in(project)
    shell = tmp_path / "shell"
    shell.mkdir()
    monkeypatch.chdir(shell)

    assert main(["render", str(project), "--out", "pages"]) == 0

    printed = capsys.readouterr()
    assert f"talk/one: 2 pages in {shell / 'pages' / 'talk%2Fone'}" in printed.out
    assert f"notes: 2 pages in {shell / 'pages' / 'notes'}" in printed.out
    assert "notes: its content changed after slides.html was built" in printed.err
    assert files_in(project) == before
    page = Image.open(shell / "pages" / "talk%2Fone" / "p1.png")
    assert page.size == (1280, 720)
    assert blue(page.convert("RGB").getpixel((640, 360)))


@pytest.mark.skipif(CHROME is None, reason="pages are printed in Chrome")
def test_a_page_prints_on_its_whole_sheet_whatever_its_figure_labels_measure(tmp_path: Path, capsys) -> None:
    """A label past a page's right edge in its figure's units, before the figure's scale,
    once widened the printed document, and every sheet came out shrunk to about 80% with a
    white band right and below. The page reaches the sheet's corner."""
    from PIL import Image

    project = project_with(tmp_path / "project", {"talk": LABELLED_DECK})

    assert main(["render", str(project), "--artifact", "talk", "--out", str(tmp_path / "pages")]) == 0

    for number in (1, 2):
        page = Image.open(tmp_path / "pages" / f"p{number}.png").convert("RGB")
        assert blue(page.getpixel((1277, 717))), f"page {number}"


def test_render_names_what_it_cannot_print(tmp_path: Path, capsys) -> None:
    project = project_with(tmp_path / "project", {"talk": LABELLED_DECK})

    assert main(["render", str(project), "--artifact", "keynote", "--out", str(tmp_path / "pages")]) == 1
    assert "keynote" in capsys.readouterr().err
    (project / "a0" / "slides.html").unlink()
    assert main(["render", str(project), "--out", str(tmp_path / "pages")]) == 1
    assert f"talk: {project / 'a0' / 'slides.html'} does not exist" in capsys.readouterr().err
    assert main(["render", str(tmp_path / "nowhere"), "--out", str(tmp_path / "pages")]) == 1
    assert not (tmp_path / "pages").exists()


@pytest.mark.skipif(CHROME is None, reason="a document is set in Chrome")
def test_import_command(tmp_path: Path, monkeypatch, capsys) -> None:
    hwpx = pytest.importorskip("hwpx")
    import yaml

    from tests.received import word_docx

    received = tmp_path / "in" / "Letter.docx"
    received.parent.mkdir()
    received.write_bytes(word_docx("<w:p><w:r><w:t>Hello</w:t></w:r></w:p>"))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    assert main(["import", str(received), "--port", "9011"]) == 0
    out = capsys.readouterr().out
    config = project / ".html-mcp-web.yaml"
    assert out.rstrip().endswith(str(config))
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["port"] == 9011
    built = (project / "artifacts/Letter/document.html").read_text(encoding="utf-8")
    assert '<main class="pages">' in built and "Hello" in built

    # From a folder under the project, the config found from there names the new artifact.
    (project / "notes").mkdir()
    monkeypatch.chdir(project / "notes")
    assert main(["import", str(received), "--name", "Copy"]) == 0
    assert (project / "artifacts/Copy/document.html").is_file()
    assert set(yaml.safe_load(config.read_text(encoding="utf-8"))["artifacts"]) == {"Letter", "Copy"}
    capsys.readouterr()

    # The same name again is refused and the project is left as it was.
    before = sorted(project.rglob("*"))
    assert main(["import", str(received)]) == 1
    assert "give another --name" in capsys.readouterr().err
    assert sorted(project.rglob("*")) == before

    # An .hwp waits for the owner's word, then comes in as .hwpx.
    hwp = tmp_path / "in" / "공문.hwp"
    hwp.write_bytes(hwpx.HwpxDocument.new().to_bytes(format="hwp"))
    assert main(["import", str(hwp)]) == 2
    printed = capsys.readouterr()
    assert "The .hwp file is converted to .hwpx" in printed.out + printed.err
    assert "Run again with --accept-loss to import it." in printed.out + printed.err
    assert not (project / "artifacts/공문").exists()
    assert main(["import", str(hwp), "--accept-loss"]) == 0
    assert (project / "artifacts/공문/received.hwpx").is_file()
    assert (project / "artifacts/공문/document.html").is_file()

    # A build that fails takes the import back.
    from html_mcp_web import cli

    before = sorted(project.rglob("*")), config.read_bytes()

    def failing(builder, content, main_file, project=None):
        raise ValueError("template build failed: no")

    monkeypatch.setattr(cli, "_build_main", failing)
    assert main(["import", str(received), "--name", "Third"]) == 1
    assert "template build failed" in capsys.readouterr().err
    assert (sorted(project.rglob("*")), config.read_bytes()) == before


def test_an_interrupted_import_prints_one_line(tmp_path: Path, monkeypatch, capsys) -> None:
    """Ctrl-C during the build takes the import back and says so in one line, no traceback."""
    pytest.importorskip("hwpx")
    from html_mcp_web import cli
    from tests.received import word_docx

    received = tmp_path / "Letter.docx"
    received.write_bytes(word_docx("<w:p><w:r><w:t>Hello</w:t></w:r></w:p>"))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)

    def interrupted(builder, content, main_file, project=None):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_build_main", interrupted)
    assert main(["import", str(received)]) == 130
    printed = capsys.readouterr()
    assert printed.out == "" and printed.err == "Interrupted; the import was undone and the project is as it was.\n"
    assert list(project.iterdir()) == []


def test_an_import_builds_before_the_config_names_it_and_from_its_project(tmp_path: Path, monkeypatch) -> None:
    """The command line builds the new document before its config entry is written, so a review
    server watching the project does not build it at the same time, and reads its pictures from
    the project folder, which a project the command creates cannot be found by yet. Mutations
    caught: the entry written first; the build left to find its project from a config that is
    not there."""
    pytest.importorskip("hwpx")
    from html_mcp_web import cli
    from tests.received import word_docx

    received = tmp_path / "Letter.docx"
    received.write_bytes(word_docx("<w:p><w:r><w:t>Hello</w:t></w:r></w:p>"))
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    seen = []

    def built(builder, content, main_file, project=None):
        seen.append((project, (Path.cwd() / ".html-mcp-web.yaml").exists(), content))
        Path(main_file).write_text("<!doctype html>", encoding="utf-8")

    monkeypatch.setattr(cli, "_build_main", built)
    assert main(["import", str(received)]) == 0
    assert seen == [(project.resolve(), False, project.resolve() / "artifacts/Letter/content.html")]
    assert (project / ".html-mcp-web.yaml").is_file()


def test_init_guide_asks_one_question_and_maps_a_report_to_a_document():
    """A newcomer who asked for a report (보고서) got a two-column paper: the guide asked seven
    questions and offered "report (A4, two columns)". It asks for the kind alone, Document
    first, each named by what it exports, maps a report, a proposal and a memo to a document,
    and keeps the paper for a paper."""
    guide = (REPO / "html_mcp_web" / "agent" / "init.md").read_text(encoding="utf-8")
    flat = " ".join(guide.split())
    assert "Ask the user one question: what they are making." in flat
    rows = [line for line in guide.splitlines() if line.startswith("| ") and "exports" in line]
    assert [row.split("|")[1].strip() for row in rows] == ["Document", "Slides", "Paper"]
    assert "A4, one column, exports Word, Hangul and PDF" in rows[0] and "exports PowerPoint" in rows[1]
    assert "A4, two columns like a journal, exports PDF" in rows[2]
    mapping = flat[flat.index("Recommend the kind the request implies."):]
    to_document = mapping[:mapping.index("mean a document")]
    for word in ('"report"', '"보고서"', '"proposal"', '"memo"'):
        assert word in to_document, word
    to_paper = mapping[mapping.index("mean a document"):mapping.index("mean a paper")]
    assert re.findall(r'"([^"]+)"', to_paper) == ["paper", "논문", "two columns"] and "Only" in to_paper
    assert "## 6. Change an artifact's kind" in guide
    assert "Seven choices" not in guide and "report (A4, two columns)" not in guide


def test_cli_handles_korean_nfd_and_nfc_names(tmp_path: Path, monkeypatch, capsys) -> None:
    """CLI commands (init, config, import, render/print_app) match Korean names in NFC while
    opening existing NFD files on disk without renaming them, and refuse normalisation duplicates."""
    import unicodedata
    import yaml

    from html_mcp_web import cli as cli_module
    from html_mcp_web.config import load_config
    from html_mcp_web.png_export import export as export_pngs

    nfc_alias = unicodedata.normalize("NFC", "발표")
    nfd_alias = unicodedata.normalize("NFD", "발표")
    nfc_page = unicodedata.normalize("NFC", "슬라이드.html")
    nfd_page = unicodedata.normalize("NFD", "슬라이드.html")

    # 1. init preserves an existing NFD file when --main is given in NFC, without renaming or duplicating.
    proj_init = tmp_path / "init-proj"
    nfd_dir = proj_init / "artifacts" / nfd_alias
    nfd_dir.mkdir(parents=True)
    nfd_file = nfd_dir / nfd_page
    nfd_file.write_text("<!doctype html><html><body><p>existing NFD</p></body></html>", encoding="utf-8")
    monkeypatch.chdir(proj_init)
    assert main(["init", "--name", nfc_alias, "--layout", "slides",
                 "--main", f"artifacts/{nfc_alias}/{nfc_page}"]) == 0
    assert nfd_file.read_text(encoding="utf-8") == "<!doctype html><html><body><p>existing NFD</p></body></html>"
    assert os.listdir(proj_init / "artifacts") == [nfd_alias]
    assert os.listdir(nfd_dir) == [nfd_page]

    # 2. config looks up and updates an artifact alias across NFD/NFC without adding a duplicate key.
    capsys.readouterr()
    assert main(["config", f"artifacts.{nfd_alias}.layout"]) == 0
    assert capsys.readouterr().out.strip() == "slides"
    assert main(["config", f"artifacts.{nfd_alias}.layout", "paper"]) == 0
    data = yaml.safe_load((proj_init / ".html-mcp-web.yaml").read_text(encoding="utf-8"))
    assert list(data["artifacts"]) == [nfc_alias]
    assert data["artifacts"][nfc_alias]["layout"] == "report"

    # 3. render resolves NFD alias against NFC config and checks the real NFD file on disk.
    from html_mcp_web import png_export

    seen_folders = {}

    async def fake_print(config, folders, dpi, gray):
        seen_folders.update(folders)
        return {alias: [1] for alias in folders}

    monkeypatch.setattr(png_export, "print_pages", fake_print)
    assert export_pngs(load_config(proj_init / ".html-mcp-web.yaml"), [nfd_alias], tmp_path / "out", 96, False) == 0
    assert list(seen_folders) == [nfc_alias]

    # 4. import opens an NFD .docx when asked by NFC name, and refuses a duplicate alias in NFD.
    pytest.importorskip("hwpx")
    from tests.received import word_docx

    incoming = tmp_path / "in"
    incoming.mkdir()
    nfc_doc = unicodedata.normalize("NFC", "공문.docx")
    nfd_doc = unicodedata.normalize("NFD", "공문.docx")
    (incoming / nfd_doc).write_bytes(word_docx("<w:p><w:r><w:t>Hi</w:t></w:r></w:p>"))

    proj_imp = tmp_path / "imp-proj"
    proj_imp.mkdir()
    monkeypatch.chdir(proj_imp)
    monkeypatch.setattr(cli_module, "_build_main",
                        lambda builder, content, main_file, project=None: Path(main_file).write_text("<p>ok</p>", "utf-8"))
    assert main(["import", str(incoming / nfc_doc), "--name", unicodedata.normalize("NFC", "공문")]) == 0
    assert os.listdir(incoming) == [nfd_doc]
    capsys.readouterr()
    assert main(["import", str(incoming / nfc_doc), "--name", unicodedata.normalize("NFD", "공문")]) == 1
    assert "already exists" in capsys.readouterr().err
