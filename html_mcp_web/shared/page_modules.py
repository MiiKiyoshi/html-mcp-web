"""Every module a page loads, named in the page's head.

A module names the ones it imports, so a browser learns of those only once it has the module, and
a page whose imports are four deep waits for four round trips, one after another. Named in the
head, they are all asked for at once. The names are read from the modules themselves.

Shared by the review tools. It is written in tex-mcp-web, and scripts/share_page.py copies it to
the others. A copy is never edited by hand.
"""

from __future__ import annotations

import functools
import posixpath
import re
from pathlib import Path

# A module named by a path from the one that imports it, which also may stand after another
# statement, as in a bundle. One that is loaded only when it is needed, by import(), is not.
IMPORTED = re.compile(r"""(?:^|;)\s*(?:import|export)\b(?:[^;"'()]*\bfrom)?\s*["'](\.\.?/[^"']+)["']""", re.MULTILINE)


@functools.lru_cache(maxsize=4)
def module_links(static: Path, tag: str, *first: str) -> str:
    """The lines for the head of a page that runs the modules *first* of the folder *static*, one
    for each module they load. The page has its files under *tag*, which names their state, so the
    modules are read again only when one has changed."""
    names = list(first)
    for name in names:
        imported = IMPORTED.findall((static / name).read_text(encoding="utf-8"))
        paths = (posixpath.normpath(posixpath.join(posixpath.dirname(name), path)) for path in imported)
        names += [path for path in dict.fromkeys(paths) if path not in names]
    return "".join(f'<link rel="modulepreload" href="static/{tag}/{name}">\n' for name in names)
