"""What the document writers share: the text checks, the body's base run, and how list items
group into numbering definitions, so each writer numbers a list the same way."""
import re
from dataclasses import dataclass

from .model import ListItem, Paragraph, Run

# A bullet's marker by CSS list-style-type; a quoted string type is its trimmed text.
BULLETS = {"disc": "•", "circle": "◦", "square": "▪"}

# What XML 1.0 forbids, and a carriage return: lxml refuses the first, and a run's line
# breaks come as "\n" alone.
FORBIDDEN = re.compile("[\x00-\x08\x0b-\x1f\ud800-\udfff\ufffe\uffff]")
HEX = re.compile("[0-9A-Fa-f]{6}")
# The circled digits 1 to 20, which the page reader writes for a callout.
CIRCLED = re.compile("[①-⑳]")


def clean(text: str) -> str:
    return FORBIDDEN.sub("", text)


def check_hex(color: str, what: str) -> str:
    if not HEX.fullmatch(color):
        raise ValueError(f'{what} colour "{color}" is not six hex digits')
    return color.upper()


def text_run(runs: list[Run], base: Run) -> Run:
    """The run whose marks a paragraph mark or a list label takes: the first, past a callout
    opening the paragraph, which is in its ring's colour; ``base`` when there is none."""
    return next((run for run in runs if not CIRCLED.fullmatch(run.text)), runs[0] if runs else base)


def base_run(blocks: list) -> Run:
    """The body's face, size and colour, from the first run of the first paragraph that is
    neither a heading nor a caption; ``Run()`` when there is none."""
    first = next((text_run(block.runs, Run()) for block in blocks if isinstance(block, Paragraph)
                  and block.runs and not block.heading and not block.caption), Run())
    return Run(face=first.face, size=first.size, color=first.color)


def bullet_label(format: str) -> str:
    kind = format.strip()
    if len(kind) >= 2 and kind[0] == kind[-1] and kind[0] in "\"'":
        return clean(kind[1:-1].strip())
    return BULLETS.get(kind, "•")


@dataclass
class ListDefinition:
    """One numbering definition: the item each level takes its format from, and the number
    each level starts at."""

    levels: dict[int, ListItem]
    starts: dict[int, int]


def list_definitions(blocks: list) -> tuple[list[ListDefinition], dict[int, int], int]:
    """A definition for each list_id, which its top items share, and one for each list nested
    in it: a sub-list takes its own format and starts at its own first number, and the top
    list's count goes on through it. A sub-list opens where an item steps down from a
    shallower one, where an item's kind differs from the sub-list's, or where its list
    element (``instance``) is another than the open sub-list's.
    Returns the definitions in order, the index of each ListItem's definition by its index
    in blocks, and the number of list_ids."""
    items: dict[int, list[tuple[int, ListItem]]] = {}
    for index, block in enumerate(blocks):
        if isinstance(block, ListItem):
            items.setdefault(block.list_id, []).append((index, block))
    definitions: list[ListDefinition] = []
    assigned: dict[int, int] = {}
    for listed in items.values():
        seen: dict[int, ListItem] = {}
        for _, item in listed:
            seen.setdefault(item.level, item)
        definitions.append(ListDefinition(seen, {level: item.start for level, item in seen.items()}))
        top = len(definitions) - 1
        # The sub-list open at each level, by its definition and first item. Another list element
        # at the level, such as a second sub-list in the same item, is a list of its own.
        open_lists: dict[int, tuple[int, ListItem]] = {}
        for index, item in listed:
            for level in [k for k in open_lists if k > item.level]:
                del open_lists[level]
            # A top item of another kind than the list's first, such as one numbered by a
            # callout in a list of dots, takes a definition of its own, and the items after it
            # count on in the list's.
            first = seen[min(seen)]
            if item.level == min(seen) and (item.ordered, item.format) == (first.ordered, first.format):
                assigned[index] = top
                continue
            current = open_lists.get(item.level)
            if (current is None or (current[1].ordered, current[1].format) != (item.ordered, item.format)
                    or current[1].instance != item.instance):
                definitions.append(ListDefinition({**seen, item.level: item}, {item.level: item.start}))
                current = (len(definitions) - 1, item)
                open_lists[item.level] = current
            assigned[index] = current[0]
    return definitions, assigned, len(items)


def level_source(definition: ListDefinition, level: int) -> ListItem:
    """The item of the nearest level at or above ``level`` the definition holds, else of its
    shallowest level."""
    shallower = [k for k in definition.levels if k <= level]
    return definition.levels[max(shallower)] if shallower else definition.levels[min(definition.levels)]
