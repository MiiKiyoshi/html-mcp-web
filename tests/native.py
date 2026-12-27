"""What the tests of received files edited in place need beyond Python: the editors bundle that
`html-mcp-web editors fetch` installs (html_mcp_web/native/editors.json names it), and Node 20.16
or later.

A test that needs them is marked `needs_editors`, as a browser test is marked `needs_browser`
(tests/html_chrome.py). Here it is skipped when either is missing. In CI, where the workflow
installs both, a missing one stops the tests at once instead of skipping them all."""

from __future__ import annotations

import os

import pytest

from html_mcp_web.native import editors, office

BUNDLE = editors.installed()
NODE = editors.node()
MISSING = [what for what, found in (("the editors bundle (html-mcp-web editors fetch)", BUNDLE),
                                    ("Node 20.16 or later", NODE)) if found is None]
if MISSING and os.environ.get("CI"):
    raise RuntimeError(f"CI runs the tests with the editors, but {' and '.join(MISSING)} cannot be found")
needs_editors = pytest.mark.skipif(bool(MISSING), reason=f"{' and '.join(MISSING)} required")
# ONLYOFFICE's editors are put in by hand (native/office.py), and no test may count on them, in CI neither.
OFFICE = office.installed() if not MISSING else None
needs_office = pytest.mark.skipif(OFFICE is None, reason="ONLYOFFICE's editors (html-mcp-web editors office) required")
