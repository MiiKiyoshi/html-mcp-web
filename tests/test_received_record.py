import json
from pathlib import Path

import pytest

from html_mcp_web.received.package import ReceivedFileError
from html_mcp_web.received.record import RECORD, ImportRecord, check_received, read_record, write_record


def make(folder: Path, data: bytes = b"PK received bytes") -> ImportRecord:
    import hashlib

    (folder / "received.docx").write_bytes(data)
    return ImportRecord(format="docx", received="received.docx", source_name="Letter \uc548\ub155.docx",
                        sha256=hashlib.sha256(data).hexdigest(), converted_from_hwp=False,
                        conversion_report=None, imported_at="2026-12-19T10:00:00Z", content="<p>\uc548\ub155</p>\n")


def test_the_record_round_trips_and_guards_the_received_file(tmp_path: Path) -> None:
    with pytest.raises(ReceivedFileError, match="import the file again"):
        read_record(tmp_path)
    record = make(tmp_path)
    write_record(tmp_path, record)
    assert read_record(tmp_path) == record
    assert "\uc548\ub155" in (tmp_path / RECORD).read_text(encoding="utf-8")
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("received.json")] == [RECORD]
    assert check_received(tmp_path, record) == b"PK received bytes"

    (tmp_path / "received.docx").write_bytes(b"PK received bytez")
    with pytest.raises(ReceivedFileError, match="changed since it was imported"):
        check_received(tmp_path, record)
    (tmp_path / "received.docx").unlink()
    with pytest.raises(ReceivedFileError, match="changed since it was imported"):
        check_received(tmp_path, record)


def test_a_damaged_or_edited_record_is_refused_with_a_message(tmp_path: Path) -> None:
    record = make(tmp_path)
    write_record(tmp_path, record)
    good = json.loads((tmp_path / RECORD).read_text(encoding="utf-8"))
    bad_texts = [b"\xff\xfe", b"{not json", b"[]", b"null", json.dumps({**good, "sha256": 5}).encode(),
                 json.dumps({k: v for k, v in good.items() if k != "content"}).encode(),
                 json.dumps({**good, "received": "../x.docx"}).encode(),
                 json.dumps({**good, "received": "sub/x.docx"}).encode(),
                 json.dumps({**good, "converted_from_hwp": "no"}).encode(),
                 json.dumps({**good, "conversion_report": [1]}).encode(),
                 json.dumps({**good, "format": "pdf"}).encode()]
    for text in bad_texts:
        (tmp_path / RECORD).write_bytes(text)
        with pytest.raises(ReceivedFileError, match="missing or damaged; import the file again"):
            read_record(tmp_path)
    (tmp_path / RECORD).write_text(json.dumps(good), encoding="utf-8")
    assert read_record(tmp_path) == record
