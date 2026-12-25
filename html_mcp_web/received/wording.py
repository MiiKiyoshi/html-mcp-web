"""What a refused save says to the owner, in one table so that a page can translate it.

A refusal names the place (a block by its ref and the first words of its own text, or a part)
and the thing the editor changed there in plain words: "a hyperlink", not "w:hyperlink". The
splice modules build every message the owner sees from PHRASES through say(), and name an
element through thing(); the English here is the only copy of the words.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lxml import etree

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"

PHRASES: dict[str, str] = {
    # Where a refused change is: a block, and a block a new one was put beside.
    "block": "{ref} ('{text}')",
    "changed": "{where}: the editor changed {what}, which html-mcp cannot write into the file yet; nothing was saved",
    "added after": "{where}: the editor put {what} after it, which html-mcp cannot write into the file yet; "
                   "nothing was saved",
    "added before": "{where}: the editor put {what} before it, which html-mcp cannot write into the file yet; "
                    "nothing was saved",
    "added to part": "{where}: the editor put {what} into an empty part, which html-mcp cannot write into the file "
                     "yet; nothing was saved",
    "tracked change lost": "{where}: the save would lose or change a tracked change there, which the editor does not "
                           "show; accept or reject it in the page's Changes panel first; nothing was saved",
    "fields lost": "{part}: the save would lose a field, memo, note, bookmark or picture the editor does not show; "
                   "nothing was saved",
    "fields broken": "{part}: the save would leave a field or memo without its end, or two under one number; nothing "
                     "was saved",
    # A Hangul file's own tracked changes.
    "no change": "the file has no tracked change {id}; nothing was saved",
    "change undecidable": "change {id} ('{text}') cannot be accepted or rejected here, only in Hangul; nothing was saved",
    "change inside": "another tracked change stands in the words that would go; decide it first; nothing was saved",
    "tracking refused": "the tracked change could not be written ({why}); nothing was saved",
    "tracking differs": "the tracked change would be written as something else than was asked for; nothing was saved",
    "proposal": "paragraph {paragraph} of {part}",
    "proposal nowhere": "{where}: the file has no paragraph there; nothing was saved",
    "proposal empty": "{where}: the proposal changes nothing; nothing was saved",
    "proposal lines": "{where}: a proposal stays in one line; nothing was saved",
    "proposal table": "{where} is a table, which has no one end to add words at; nothing was saved",
    "proposal not once": "{where}: '{old}' is not there once ({count} times); nothing was saved",
    "proposal in change": "{where}: '{old}' stands in a tracked change; decide it first; nothing was saved",
    "text lost": "{where}: the save would lose {what}, which the editor does not show; nothing was saved",
    "picture replaced": "the old picture stays inside the file",
    "picture differs": "a picture of {part} would show another image than the editor's; nothing was saved",
    "review differs": "{part}: the save would write other words, tracked changes or comments than the editor shows; "
                      "nothing was saved",
    "review lost": "{part}: the save would lose a tracked change, comment, bookmark, field or picture the editor does "
                   "not show; nothing was saved",
    "review decided": "{part}: the edit would decide or change a tracked change, {what}, which only the owner decides; propose "
                      "the change, or wait until the owner has decided; nothing was saved",
    "went along": "went with the deleted words: {things}",
    "gone: ins": "the insertion '{text}' by {author}",
    "gone: del": "the deletion '{text}' by {author}",
    "gone: moveFrom": "the moved words '{text}' by {author}",
    "gone: moveTo": "the moved words '{text}' by {author}",
    "gone: rPrChange": "the format change of '{text}' by {author}",
    "gone: pPrChange": "the format change of '{text}' by {author}",
    "mark: end": "the one of a paragraph's end or a table's row by {author}",
    "gone: comment": "the comment '{text}' by {author}",
    "gone: memo": "the memo '{text}' by {author}",
    "gone: bookmark": "the bookmark '{name}'",
    "gone: more": "and {count} more",
    "comment": "comment {id}",
    "comment holds": "comment {id}: the editor put {what} into it, which html-mcp cannot write into the file yet; "
                     "nothing was saved",
    "comment number": "the editor added comment {id}, a number another comment of the file has since; nothing was "
                      "saved",
    "comment not in file": "the editor changed comment {id}, which the file does not have; nothing was saved",
    # The package.
    "part changed": "the editor changed {part}, which html-mcp cannot write into the file yet; nothing was saved",
    "part taken": "the editor took {part} out of the file, which html-mcp cannot write yet; nothing was saved",
    "part not in file": "the editor changed {part}, a part the file does not have; nothing was saved",
    "part added": "the editor added {part}, {why}; nothing was saved",
    "table changed": "{where}: the editor changed {what} in {part}, which html-mcp cannot write into the file yet; "
                     "nothing was saved",
    "link refused": "{part}: the editor added {link}, {why}; nothing was saved",
    "dangling": "the save would leave {references} naming nothing in the file; nothing was saved",
    "too large": "{part} is too large to save from the editor: it holds more than {tags} tags; nothing was saved",
    "changed since": "{where}: changed since, so it was not written",
    "other root": "the editor wrote {part} with another root element; nothing was saved",
    "no paragraph id": "{part} has no paragraph id left for a new paragraph",
    "budget": "{part}: the XML parts of {version} pass {what} together, more than is read from one file; nothing was "
              "saved",
    "unreadable": "the editor's output {which} the edit cannot be read: {why}; nothing was saved",
    "other format": "{version} is not a .{fmt} file; nothing was saved",
    "hangul open check": "the hwpx failed Hangul's open check: {errors}; nothing was saved",
    "word reopen": "the written Word file does not reopen in python-docx ({why}); nothing was saved",
    "untouched changed": "the written file would change parts the save does not reach; nothing was saved",
    "renumbered": "{part}: relationship {id}, which the editor numbers as the file does not (the file's names "
                  "{mine}, the editor's {theirs}); nothing was saved",
    # Why a part or a link is refused.
    "why: has part": "a part the file already has",
    "why: bad name": "a part name that is not a plain path inside the package",
    "why: content types": "the package's content types",
    "why: program": "a macro or program",
    "why: no type": "with no content type, which a package needs",
    "why: picture kind": "a picture of a kind a save does not add ({kind})",
    "why: picture size": "a picture larger than a save adds ({size} MiB at most)",
    "why: not a picture": "which is not the picture its name says",
    "why: unlisted": "which the package's list of parts does not name",
    "why: hangul part": "a part a save cannot add to a Hangul file",
    "why: link kind": "a link of a kind a save cannot add ({kind})",
    "why: outside": "an outside address a save cannot add",
    "why: inside hyperlink": "a hyperlink to a part of the package, which a save does not add",
    "why: no target": "which names no part of the package",
    "why: wrong target": "which is not {kind}",
    "why: second": "a second link of a kind a part has once ({kind})",
    "link": "a link {id} to {target}",
    "target: header": "a header part",
    "target: footer": "a footer part",
    "target: numbering": "a numbering part",
    "target: styles": "a styles part",
    "target: image": "a picture",
    # Things the editor changed.
    "the section settings": "the section settings",
    "the page setup": "the page setup",
    "the columns": "the columns",
    "a drawing": "a drawing",
    "a picture": "a picture",
    "a new picture": "a new picture",
    "an embedded object": "an embedded object",
    "an OLE object": "an OLE object",
    "an equation": "an equation",
    "a chart": "a chart",
    "a note reference": "a note reference",
    "a comment": "a comment",
    "a tracked change": "a tracked change",
    "a field": "a field",
    "a field's settings": "a field's settings",
    "a content control's data binding": "a content control's data binding",
    "a subdocument": "a subdocument",
    "imported content": "imported content",
    "a footnote": "a footnote",
    "an endnote": "an endnote",
    "a memo": "a memo",
    "a check box": "a check box",
    "the table's layout": "the table's layout",
    "a hyperlink": "a hyperlink",
    "a hyperlink's settings": "a hyperlink's settings",
    "a symbol": "a symbol",
    "a hyphen Hangul placed": "a hyphen Hangul placed",
    "a non-breaking hyphen": "a non-breaking hyphen",
    "an optional hyphen": "an optional hyphen",
    "a table": "a table",
    "a new table": "a new table",
    "a tab": "a tab",
    "a bookmark": "a bookmark",
    "a content control": "a content control",
    "a drop-down list's choices": "a drop-down list's choices",
    "a control": "a control",
    "a header or footer": "a header or footer",
    "a page number": "a page number",
    "a font": "a font",
    "an embedded font": "an embedded font",
    "the styles": "the styles",
    "the tab settings": "the tab settings",
    "the document's settings": "the document's settings",
    "a look the file already has": "{kind} {id}, a look the file already has",
    "a font the file has": "font {id}, a font the file already has",
    "a look with nothing to copy": "{kind}, a look the file has none of to start from",
    "the numbering's settings": "the numbering's settings",
    "the default formatting": "the document's default formatting",
    "a style or numbering the file has": "{kind} {id}, which the file already has",
    "a relationship's settings": "a relationship's settings",
    "a renumbered relationship": "relationship {id}, which the editor numbered as the file does not",
    "a content type": "the content type of {part}",
    "the picture list": "the file's details or its list of parts",
    "unknown": "something a save does not know ({tag})",
    # PowerPoint: where a change is, and what it is.
    "slide": "slide {number}",
    "notes of": "the notes of slide {number}",
    "would lose": "{where}: the file holds {tag} there, which the editor does not keep, so this edit would lose it; "
                  "nothing was saved",
    "would differ": "{where}: the written file would not hold the edit as the editor made it; nothing was saved",
    "shape id taken": "{where}: the editor gave a shape the number {id}, which another shape of the file has; "
                      "nothing was saved",
    "powerpoint reopen": "the written PowerPoint file does not reopen in python-pptx ({why}); nothing was saved",
    "slide count": "the written PowerPoint file has {found} slides, not {expected}; nothing was saved",
    "drawing pasted": "the editor holds {what} pasted into the deck, which a save cannot write into the file yet. Undo "
                      "the paste, and the cut if there was one: until then nothing else is saved either",
    "why: powerpoint part": "a part a save cannot add to a PowerPoint file yet",
    "the slide's settings": "the slide's settings",
    "the slide's background": "the slide's background",
    "the slide's transition": "the slide's transition",
    "the slide's colours": "the slide's colours",
    "an animation": "an animation",
    "a shape's settings": "a shape's settings",
    "an equation box": "an equation box",
    "a SmartArt drawing": "a SmartArt drawing",
    "an ink drawing": "an ink drawing",
    "a two-version drawing": "a drawing PowerPoint keeps in two versions",
    "why: no copy": "which is no copy of a file the deck holds",
    "why: new kind": "a part of a kind the deck does not have, which a new slide cannot bring yet",
    "the deck": "the order, the sections or the custom shows of the slides",
    "the copy of": "the copy of slide {number}",
    # PowerPoint: what a save did besides the edit, or left out.
    "kept height": "{where}: its height stays as the file has it, because PowerPoint fits the height of this box to "
                   "its text",
    "kept table height": "{where}: its height stays as the file has it, because PowerPoint takes it from the rows",
    "kept text size": "{where}: the text size worked out to fit the box stays as the file has it, because its text "
                      "did not change",
    "deleted with": "{where}: deleted, and with it {what}",
    "stays inside": "{where}: {what} deleted there can no longer be seen, but its data stays inside the file",
    "came back without": "{where}: came back without {what}, which the file held there before",
    "its animation": "its animation",
    "animations": "its animations",
    "its notes": "its notes",
    "its comments": "its comments",
    "a video or sound": "a video or sound",
    "a shape": "the shape '{text}', which the editor does not show",
    "not shown": "something the editor does not show ({tag})",
}


class Said(str):
    """A phrase say() built, which goes into another as it is."""


#: The most characters of a value from the file a message shows.
SHOWN = 80


def say(key: str, **values: str) -> Said:
    """The phrase *key* with *values* put in. A value that is not itself a phrase came from the
    file or the editor (a name, an id, a target): it is shown with its control characters
    escaped and cut to SHOWN characters, however it was passed."""
    from html_mcp_web.received.package import shown

    return Said(PHRASES[key].format(**{name: value if isinstance(value, Said) else shown(str(value), SHOWN)
                                       for name, value in values.items()}))


#: Elements named by what they are, where the rules have no class of their own for them.
_THINGS = {
    **{f"{{{_W}}}{name}": thing for name, thing in (
        ("hyperlink", "a hyperlink"), ("sym", "a symbol"), ("noBreakHyphen", "a non-breaking hyphen"),
        ("softHyphen", "an optional hyphen"), ("tbl", "a table"), ("tblPr", "the table's layout"),
        ("tblGrid", "the table's layout"), ("tblPrEx", "the table's layout"), ("trPr", "the table's layout"),
        ("tcPr", "the table's layout"), ("bookmarkStart", "a bookmark"), ("bookmarkEnd", "a bookmark"),
        ("sdt", "a content control"), ("sdtPr", "a content control"), ("listItem", "a drop-down list's choices"),
        ("listEntry", "a drop-down list's choices"), ("ddList", "a drop-down list's choices"),
        ("ffData", "a field's settings"))},
    **{f"{{{_HP}}}{name}": thing for name, thing in (
        ("tab", "a tab"), ("hyphen", "a hyphen Hangul placed"), ("ctrl", "a control"), ("cellSpan", "the table's layout"),
        ("cellAddr", "the table's layout"), ("cellSz", "the table's layout"), ("cellMargin", "the table's layout"),
        ("cellzoneList", "the table's layout"), ("header", "a header or footer"), ("footer", "a header or footer"),
        ("parameters", "a field's settings"), ("stringParam", "a field's settings"),
        ("integerParam", "a field's settings"),
        ("autoNum", "a page number"), ("pageNum", "a page number"), ("bookmark", "a bookmark"),
        ("tbl", "a table"))},
}


def thing(element: etree._Element) -> str:
    """What the owner calls *element*: a hyperlink, a symbol, a table; a control by what it
    holds; else its tag, said to be unknown."""
    if element.tag == f"{{{_HP}}}ctrl":
        held = next((kid for kid in element if isinstance(kid.tag, str)), None)
        if held is not None and held.tag in _THINGS:
            return say(_THINGS[held.tag])
    if element.tag in _THINGS:
        return say(_THINGS[element.tag])
    local = element.tag.rpartition("}")[2]
    return say("unknown", tag=f"{element.prefix}:{local}" if element.prefix else local)
