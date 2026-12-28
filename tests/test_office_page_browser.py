"""A received Word or PowerPoint file open in ONLYOFFICE on the review page, in a browser. What the page
does with an editor is told by the tests of the present ones (test_native_browser.py), which run here for a
Word file as they are; then what is ONLYOFFICE's alone: a deck, and the files it is not for."""
from __future__ import annotations

import asyncio
import json
import re
import shutil
import time
from pathlib import Path

import pytest

pytest.importorskip("hwpx")

import tests.test_native_browser as present  # noqa: E402
from html_mcp_web import page_token  # noqa: E402
from html_mcp_web.native import office  # noqa: E402
from html_mcp_web.shared import accounts  # noqa: E402
from tests.furnished import furnished_docx, furnished_pptx  # noqa: E402
from tests.html_chrome import needs_browser  # noqa: E402
from tests.native import needs_office  # noqa: E402
from tests.received import RELATIONSHIPS, entries, word_docx, word_sample  # noqa: E402
from tests.received_pptx import korean_pptx, parts_of, zipped  # noqa: E402
from tests.test_comment_panel_browser import wait_until  # noqa: E402
from tests.test_native_review_browser import with_settings  # noqa: E402
from tests.test_native_browser import (  # noqa: E402,F401
    BAND, HELD, STATUS, agent, batch, received,
    test_a_page_put_out_of_sight_saves, test_a_refused_save_outlives_its_page, test_a_refused_save_says_why_and_keeps_the_file,
    test_a_save_without_an_answer_is_not_called_saved, test_a_server_that_forgot_the_editor_is_told_what_it_showed,
    test_a_syllable_being_composed_is_not_cut_by_the_save, test_another_artifact_is_shown_once_the_typing_is_saved,
    test_a_rebased_save_sent_again_writes_its_paragraph_once, test_ctrl_s_and_leaving_the_frame_save_at_once,
    test_keys_meant_for_the_editor_never_work_the_comments, test_the_agents_edit_leaves_the_focus_where_it_is,
    test_the_editors_own_open_and_new_keys_do_nothing,
    test_the_first_opening_leaves_the_focus_where_it_is, test_the_frame_loaded_again_gets_the_file,
    test_the_keys_rest_while_the_agent_edits, test_the_view_switch_and_export, test_typing_after_a_lost_cache_writes_a_rebased_paragraph_once,
    test_typing_during_a_save_goes_into_the_next, test_typing_during_a_save_that_met_the_agents_edit,
    test_typing_goes_on_after_the_agents_edit, test_typing_without_a_pause_is_saved_meanwhile, test_versions_restore_an_old_revision)

pytestmark = [needs_browser, needs_office]
INNER = """
  const inner = (() => { const seek = (win) => win.document.getElementById('editor_sdk') ? win
      : Array.from({length: win.frames.length}, (_, at) => seek(win.frames[at])).find(Boolean);
    return seek(document.querySelector('#native-frame').contentWindow); })();
  const api = inner && (inner.editor || inner.Asc.editor), logic = api?.WordControl.m_oLogicDocument;"""
PLACE = INNER + """
  const [words] = arguments;
  const own = logic.Slides ? logic.Slides.flatMap((slide) => slide.cSld.spTree).flatMap((shape) => shape.getDocContent?.()?.Content ?? [])
    .find((one) => one.GetText({}).includes(words)) : logic.GetAllParagraphs({All: true}).find((one) => one.GetText({}).includes(words));
  if (!own?.Lines?.length) return null;
  const spot = own.Get_XYByContentPos(own.Get_StartPos());
  const shape = own.Parent.Parent?.parent ?? null;
  const [x, y] = logic.Slides ? [shape.transformText.TransformPointX(spot.X, spot.Y), shape.transformText.TransformPointY(spot.X, spot.Y)] : [spot.X, spot.Y];
  const at = logic.DrawingDocument.ConvertCoordsToCursorWR(x, y + spot.Height / 2, logic.Slides ? logic.CurPage : spot.PageNum);
  const box = inner.document.getElementById('editor_sdk').getBoundingClientRect();
  const place = {x: box.left + at.X + 60, y: box.top + at.Y};
  for (let win = inner; win !== window; win = win.parent) {
    const frame = win.frameElement.getBoundingClientRect();
    place.x += frame.left; place.y += frame.top;
  }
  return place;"""
EDITOR = "return document.querySelector('#native-frame').contentWindow.location.pathname.split('/')[2]"


@pytest.fixture
def fmt() -> str:
    return "docx"


@pytest.fixture(autouse=True)
def in_onlyoffice(monkeypatch) -> None:
    monkeypatch.setattr(present, "INNER", INNER)
    monkeypatch.setattr(present, "PLACE", PLACE)


def test_a_file_opens_and_is_typed_in(tmp_path: Path) -> None:
    with received(tmp_path, ("Letter.docx", word_sample())) as page:
        assert page.run(EDITOR) == office.installed() and page.run(BAND) == ""
        page.click("docx")
        page.type("햔글")
        page.saved("햔글")
        assert present.changed_blocks(word_sample(), page.file(), "word/document.xml", "docx") == [1]
        revision = page.revision()
        time.sleep(3)
        assert page.revision() == revision
        page.browser.assert_quiet_console()


def test_a_deck_is_edited_by_both(tmp_path: Path) -> None:
    """Catches: a slide the owner did not touch written anew; the agent's edit between two saves not shown,
    or the reader left at another slide."""
    data = korean_pptx()
    with received(tmp_path, ("Letter.pptx", data)) as page:
        assert page.run(EDITOR) == office.installed() and page.run(BAND) == ""
        written = lambda: {name for name, (_, part) in entries(page.file()).items() if part != entries(data)[name][1]}  # noqa: E731
        slide = lambda number: entries(page.file())[f"ppt/slides/slide{number}.xml"][1].decode()  # noqa: E731
        page.run(INNER + "api.WordControl.GoToPage(1)")
        page.click("pptx", "예산 검토")
        page.type("햔")
        wait_until(lambda: "햔" in slide(2) and page.status() == "Saved", 30)
        assert written() == {"ppt/slides/slide2.xml"}
        with page.reloading():
            batch(page, [{"op": "replace_text", "block": "s4.sh0.p0", "find": "예산", "with": "새낱말"}])
        assert page.run(INNER + "return logic.CurPage") == 1 and "햔" in slide(2)
        page.type("귤")
        wait_until(lambda: "귤" in slide(2) and page.status() == "Saved", 30)
        assert written() == {"ppt/slides/slide2.xml", "ppt/slides/slide4.xml"} and "새낱말" in slide(4)
        page.browser.assert_quiet_console()


def test_an_equation_box_is_typed_in_and_moved(tmp_path: Path) -> None:
    """Catches: the save of a change to one refused, and with it every later save of the file."""
    from tests.test_pptx_equation_boxes import boxes, deck, place, words

    with received(tmp_path, ("Letter.pptx", deck())) as page:
        page.run(INNER + "api.WordControl.GoToPage(11)")
        page.click("pptx", "두께")
        page.type("햔")
        wait_until(lambda: [words(box) for box in boxes(page.file())] == ["두께는 햔5 μm 이하"] * 2 and page.status() == "Saved", 30)
        page.run(INNER + """const box = logic.Slides[11].cSld.spTree.find((one) => one.getObjectName() === '수식 상자');
          logic.StartAction(1); box.spPr.xfrm.setOffX(20); box.recalculate(); logic.Recalculate(); logic.FinalizeAction();""")
        page.type("귤")
        wait_until(lambda: [(words(box), place(box)[0]) for box in boxes(page.file())] == [("두께는 햔귤5 μm 이하", "720000")] * 2
                   and page.status() == "Saved", 30)
        page.browser.assert_quiet_console()


SIMPLER = "This file opens in the simpler editor: "


def simpler(page, why: str) -> None:
    """The file is open in the editors bundle's own editor, the band saying *why*, and is saved from it."""
    wait_until(lambda: page.run(BAND) == SIMPLER + why, 60)
    wait_until(lambda: page.run(EDITOR) != office.installed() and (page.status(), page.run(HELD)) == ("Saved", ""), 60)
    page.browser.find_element("css selector", "#native-band button").click()


def test_a_file_onlyoffice_takes_apart_opens_in_the_simpler_editor(tmp_path: Path) -> None:
    ruby = word_docx("<w:p><w:r><w:t>Before </w:t></w:r><w:r><w:ruby><w:rt><w:r><w:t>r</w:t></w:r></w:rt>"
                     "<w:rubyBase><w:r><w:t>base</w:t></w:r></w:rubyBase></w:ruby></w:r></w:p>")
    with received(tmp_path, ("Letter.docx", ruby)) as page:
        simpler(page, "it holds ruby text, which ONLYOFFICE takes apart")
        assert page.file() == ruby and page.revision() == 1


@pytest.fixture
def page_js(tmp_path: Path, monkeypatch):
    """Put *new* in the place of *old* in the page around ONLYOFFICE."""
    def changed(old: str, new: str) -> None:
        pages = tmp_path / "pages"
        shutil.copytree(office.PAGES, pages)
        real = (pages / "page.js").read_text("utf-8")
        assert real.count(old) == 1
        (pages / "page.js").write_text(real.replace(old, new), "utf-8")
        monkeypatch.setattr(office, "PAGES", pages)
        (tmp_path / "project").mkdir()
    return changed


@pytest.mark.parametrize("old, new, why", [
    ("ask('document:open-buffer', { buffer,", "ask('document:open-buffer', { buffer: new ArrayBuffer(9),", "ONLYOFFICE could not open the file"),
    ("from.host.ask('document:save')", "Promise.reject(new Error('no file came of it'))", "no file came of it")],
    ids=["opening", "first output"])
def test_a_file_onlyoffice_cannot_open_opens_in_the_simpler_editor(tmp_path: Path, page_js, old: str, new: str, why: str) -> None:
    page_js(old, new)
    with received(tmp_path / "project", ("Letter.docx", word_sample()), opened=False) as page:
        wait_until(lambda: page.run(BAND).startswith(SIMPLER + why), 60)
        page.opened()
        page.run(present.WRAP)
        assert page.run(EDITOR) != office.installed()


def test_the_file_opens_before_its_first_output_is_made_and_what_is_typed_meanwhile_is_saved(tmp_path: Path, page_js) -> None:
    """A large deck's takes seconds. Catches: words typed meanwhile taken for the file's own, and never written."""
    page_js("    return convertFromBin.apply(x2t, given);",
            "    return convertFromBin.apply(x2t, given).then((made) => new Promise((go) => setTimeout(go, 6000, made)));")
    with received(tmp_path / "project", ("Letter.docx", word_sample())) as page:
        page.click("docx")
        page.type("햔글")
        assert page.revision() == 1 and page.status() != "Not saved"
        wait_until(lambda: page.revision() == 2 and page.status() == "Saved", 40)
        assert "햔글" in page.text()


def test_a_file_shown_with_something_missing_goes_to_the_simpler_editor_with_what_was_typed(tmp_path: Path, monkeypatch) -> None:
    from html_mcp_web.native.session import Coordinator

    real = Coordinator.office_baseline

    async def poorer(self, n0: bytes, revision: int):
        sha, _ = await real(self, n0, revision)
        while not getattr(self, "go", False):
            await asyncio.sleep(0.05)
        return sha, ["a stamp"]

    monkeypatch.setattr(Coordinator, "office_baseline", poorer)
    with received(tmp_path, ("Letter.docx", word_sample())) as page:
        page.click("docx")
        page.type("햔")
        page.coordinator().go = True
        simpler(page, "ONLYOFFICE does not show a stamp")
        assert "햔" in page.text()


@pytest.mark.parametrize("furnish, words, part", [(furnished_docx, "Alpha words", "word/document.xml"),
                                                  (furnished_pptx, "예산 검토", "ppt/slides/slide2.xml")], ids=["docx", "pptx"])
def test_what_onlyoffice_leaves_out_stays_in_the_file(tmp_path: Path, furnish, words: str, part: str) -> None:
    """Embedded fonts, printer settings, the thumbnail, comments of the present kind, page numbers and the
    names of the slides, none of which its own save keeps (furnished.py)."""
    data = furnish()
    kind = part.split("/")[0].replace("word", "docx").replace("ppt", "pptx")
    with received(tmp_path, (f"Letter.{kind}", data)) as page:
        assert page.run(BAND) == ""
        if kind == "pptx":
            page.run(INNER + "api.WordControl.GoToPage(4)")
        page.click(kind, words)
        page.type("Q")
        wait_until(lambda: page.revision() == 2 and page.status() == "Saved", 30)
        before, after = ({name: part for name, (_, part) in entries(one).items()} for one in (data, page.file()))
        assert list(after) == list(before) and [name for name in before if after[name] != before[name]] == [part]
        said = lambda xml: re.sub(r"<[^>]+>", "", xml.decode("utf-8"))  # noqa: E731
        assert said(after[part]).replace("Q", "") == said(before[part])
        # And the element typed in alone is another.
        assert len(re.findall(r"(?<=<[aw]:t>)[^<]*Q|Q(?=[^<]*</[aw]:t>)", after[part].decode("utf-8"))) == 1


def test_onlyoffice_asks_no_other_server(tmp_path: Path, monkeypatch) -> None:
    present.test_the_editors_make_no_request_outside_the_server(tmp_path, monkeypatch, "Letter.docx")


def test_a_file_that_leads_to_another_host_opens_in_the_simpler_editor(tmp_path: Path) -> None:
    with received(tmp_path, ("Linked.docx", present.linked_picture()), opened=False) as page:
        wait_until(lambda: "it uses a file kept elsewhere (image)" in page.run(BAND), 60)
        page.opened()
        assert page.run(BAND).startswith(SIMPLER) and page.run(EDITOR) != office.installed()


@pytest.mark.parametrize("kind", ["docx", "pptx"])
def test_no_window_of_onlyoffice_is_told_the_page_token(tmp_path: Path, monkeypatch, kind: str) -> None:
    monkeypatch.setattr("html_mcp_web.config.USER_CONFIG_DIR", tmp_path / "config")
    token = page_token.ensure_token()
    (tmp_path / "project").mkdir()
    data = word_sample() if kind == "docx" else korean_pptx()
    with received(tmp_path / "project", (f"Letter.{kind}", data), address=f"/?token={token}", config="page_token: true\n") as page:
        seen = page.run("""const windows = (win) => [win, ...Array.from({length: win.frames.length}, (_, at) => windows(win.frames[at])).flat()];
          return windows(document.querySelector('#native-frame').contentWindow)
            .map((win) => [win.location.href, win.document.referrer, win.document.cookie, win.name]);""")
        assert len(seen) >= 3 and "/_editors/" in seen[0][0]
        assert token not in json.dumps(seen) and "?token" not in json.dumps(seen)


def test_a_file_with_a_template_is_edited_and_what_is_tracked_is_signed(tmp_path: Path) -> None:
    """Catches: the template kept elsewhere taken for a part of the file that cannot be shown, or lost by the
    save; a change signed by nobody known."""
    parts = parts_of(with_settings(word_docx("<w:p><w:r><w:t>Alpha words</w:t></w:r></w:p>"),
                                   '<w:attachedTemplate r:id="rId1"/><w:trackRevisions/>'))
    link = (f'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" '
            f'Type="{RELATIONSHIPS}/attachedTemplate" Target="file:///C:/none/a.dotm" TargetMode="External"/></Relationships>').encode()
    parts["word/_rels/settings.xml.rels"] = link
    settings = parts["word/settings.xml"]
    if b"xmlns:r=" not in settings:
        parts["word/settings.xml"] = settings.replace(b"<w:settings ", f'<w:settings xmlns:r="{RELATIONSHIPS}" '.encode(), 1)
    with received(tmp_path, ("Letter.docx", zipped(parts))) as page:
        assert page.run(EDITOR) == office.installed() and page.run(BAND) == ""
        page.click("docx", "Alpha words")
        page.type("Q")
        wait_until(lambda: page.revision() == 2 and page.status() == "Saved", 30)
        after = parts_of(page.file())
        assert after["word/_rels/settings.xml.rels"] == link and after["word/settings.xml"] == parts["word/settings.xml"]
        made = re.search(rb'<w:ins [^>]*w:author="([^"]*)"', after["word/document.xml"])
        assert made and made[1].decode() == accounts.name_of(accounts.owner())


def test_what_only_the_other_editor_does_not_show_is_not_said(tmp_path: Path, monkeypatch) -> None:
    """Catches: the words on struck-out text, which ONLYOFFICE shows, told until it is known which editor opens."""
    from html_mcp_web.native.routes import NativeRoutes

    real = NativeRoutes.state

    async def late(self, request):
        await asyncio.sleep(3)
        return await real(self, request)

    monkeypatch.setattr(NativeRoutes, "state", late)
    with received(tmp_path, ("Letter.docx", word_sample()), opened=False, told=False) as page:
        wait_until(lambda: page.run("return document.querySelector('#changes-tab-count').textContent") == "1", 20)
        assert page.run(BAND) == ""
        page.opened()
        assert page.run(EDITOR) == office.installed() and page.run(BAND) == ""
