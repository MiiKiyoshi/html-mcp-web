import os
import subprocess
import sys
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
BUILDER = REPO / "templates" / "neutral-document" / "build.py"


def build_document(tmp_path: Path, html: str) -> Path:
    """Build html with the neutral document template's own builder, in the run's own
    environment, in which the build finds the Chrome the tests use to set the pages, with
    the engine imported from this checkout. Returns the built document."""
    content = tmp_path / "content.html"
    content.write_text(html, encoding="utf-8")
    document = tmp_path / "document.html"
    subprocess.run([sys.executable, str(BUILDER), str(content), str(document)], check=True, capture_output=True,
                   env={**os.environ, "PYTHONPATH": str(REPO)})
    return document
