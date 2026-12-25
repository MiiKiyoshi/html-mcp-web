"""What the html of a batch may hold. Whoever may edit the file sends it, and the server's own browser opens
it: so it runs nothing, and all it loads is a file of the project or written in it."""
from __future__ import annotations

import html
import re
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import unquote

from html_mcp_web.native.own import refused
from html_mcp_web.template_content import ContentParser, Element

_RUNS = {"script", "iframe", "frame", "frameset", "object", "embed", "applet", "link", "meta", "base",
         "set", "animate", "animatemotion", "animatetransform"}
#: What the slides' kit writes into the page as html (slides/build.py).
_WRITTEN = {"data-title", "data-no"}
_LOADS = {"src", "srcset", "poster", "background", "href", "xlink:href"}


class _Parser(ContentParser):
    """The html as a tree that is written again as the browser will read it: a comment ends elsewhere for a
    browser than here, and a "<" of the text may begin a tag beside what is left out."""

    def handle_comment(self, data: str) -> None:
        pass

    def handle_data(self, data: str) -> None:
        super().handle_data(data.replace("<", "&lt;"))


def still(markup: str, at: str, project_dir: Path) -> str:
    """The html *markup* of the operation *at*, without its comments; refused where it runs or loads something."""
    parser = _Parser()
    try:
        parser.feed(markup)
        parser.close()
    except ValueError as error:
        raise refused(f"{at}: {error}") from None
    for element in _all(parser.root):
        if element.tag in _RUNS:
            raise refused(f"{at}: the html holds <{element.tag}>, which new blocks and slides do not take")
        for name, value in element.attributes.items():
            if name in _WRITTEN and "<" in value:
                element.attributes[name] = still(value, at, project_dir)
            if name.startswith("on"):
                raise refused(f"{at}: the html holds {name} on <{element.tag}>; it runs no scripts")
            if name in ("title", "alt") or name.startswith(("aria-", "data-")):
                continue
            if name in _LOADS and element.tag != "a":
                _check(value, f"{at}: <{element.tag} {name}>", project_dir)
            else:
                _check_css(value, f"{at}: <{element.tag} {name}>", project_dir)
        if element.tag == "style":
            _check_css(element.text(), f"{at}: <style>", project_dir)
    return parser.root.inner_html()


def _all(root: Element) -> Iterator[Element]:
    for child in root.children:
        if isinstance(child, Element):
            yield child
            yield from _all(child)


def _check(address: str, where: str, project_dir: Path) -> None:
    """Refuse an address that is not a place in the page, data: or a file inside the project."""
    from html_mcp_web.config import DEFAULT_CONFIG_NAME, resolve_on_disk

    said = re.sub(r"[\t\r\n]", "", address).strip("".join(map(chr, range(33))))
    if not said or said.startswith("#") or said[:5].lower() == "data:":
        return
    path = unquote(re.split(r"[?#]", said)[0])
    try:
        project = project_dir.resolve()
        file = resolve_on_disk(project, path).resolve()
        if (not re.search(r"^/|[\\:]", path) and file.is_relative_to(project) and file.is_file()
                and file.relative_to(project).parts[0].casefold() not in (DEFAULT_CONFIG_NAME, ".html-mcp-web")):
            return
    except (OSError, ValueError):
        pass
    raise refused(f"{where} names {address[:200]!r}, which is not a file inside the project; it takes one, by its path "
                  "from the project folder, or a data: address")


def _check_css(text: str, where: str, project_dir: Path) -> None:
    """The same for what the style *text* loads, also where it writes a letter by its number."""
    # A <style> in an svg has its entities read, one outside has not.
    for said in {text, html.unescape(text)}:
        said = re.sub(r"\\(?:([0-9a-fA-F]{1,6})\s?|(.))", _letter, re.sub(r"\r\n?|\f", "\n", said))
        if found := re.search(r"@import\b|\bimage-set\(|(?<![\w-])src\(", said, re.I):
            raise refused(f"{where} holds {found[0]}, which new blocks and slides do not take")
        for found in re.finditer(r"\burl\(\s*(?:\"([^\"]*)|'([^']*)|([^)]*))", said, re.I):
            _check(next(address for address in found.groups() if address is not None), f"{where} url()", project_dir)


def _letter(escape: re.Match) -> str:
    """The letter a style's *escape* stands for; one that would end a string or an address stands for itself
    alone, and as no file's name has it here, the address is refused."""
    letter = chr(min(int(escape[1], 16), 0x10FFFF)) if escape[1] else escape[2]
    return "\0" if letter in "\"'()" else letter
