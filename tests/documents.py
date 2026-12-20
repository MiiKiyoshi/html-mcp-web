import io
import os
import subprocess
import sys
from pathlib import Path

from html_mcp_web.document.model import read_document
from html_mcp_web.project_server import SharedProjectServer


REPO = Path(__file__).resolve().parents[1]
BUILDER = REPO / "templates" / "neutral-document" / "build.py"
DOCUMENT_BODY = "<h1>Memo</h1>\n<p>One paragraph of the memo.</p>\n"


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


def read_built(tmp_path: Path, body: str, lang: str = "en"):
    document = build_document(tmp_path, f"<!doctype html>\n<meta charset=\"utf-8\">\n<title>Memo</title>\n"
                                        f"<body data-lang=\"{lang}\">\n{body}\n</body>\n")
    return document, read_document(document.as_uri(), tmp_path)


def png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (30, 15), (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def save_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes())
    return path


def serve_project(tmp_path: Path, artifacts: dict) -> tuple[SharedProjectServer, int]:
    import yaml

    from html_mcp_web.config import load_config
    from tests.test_browser import available_port

    port = available_port()
    config_path = tmp_path / ".html-mcp-web.yaml"
    config_path.write_text(yaml.safe_dump({"artifacts": artifacts, "watch": ["**/*.html"], "port": port},
                                          sort_keys=False), encoding="utf-8")
    shared = SharedProjectServer(load_config(config_path))
    shared.ensure()
    return shared, port


def call(url: str, payload: dict | None = None):
    import json
    import urllib.request

    request = urllib.request.Request(url, method="GET" if payload is None else "POST",
                                     data=None if payload is None else json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    return urllib.request.urlopen(request, timeout=120)


def post_bytes(url: str, data: bytes, headers: dict[str, str]):
    """POST *data* as they are to *url* with *headers*; an answer of 400 or above raises
    urllib.error.HTTPError, whose read() is the body."""
    import urllib.request

    request = urllib.request.Request(url, method="POST", data=data, headers=headers)
    return urllib.request.urlopen(request, timeout=600)
