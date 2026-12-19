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


def test_every_field_of_a_record_is_checked_against_hostile_values(tmp_path: Path) -> None:
    record = make(tmp_path)
    write_record(tmp_path, record)
    good = json.loads((tmp_path / RECORD).read_text(encoding="utf-8"))
    for key, value in [("sha256", "ab12"), ("sha256", good["sha256"].upper()), ("sha256", good["sha256"] + "0"),
                       ("received", "a\\b.docx"), ("received", "a\x01b.docx"), ("received", "a\x7fb.docx"),
                       ("received", ".docx/"), ("received", "x.hwpx")]:
        (tmp_path / RECORD).write_text(json.dumps({**good, key: value}), encoding="utf-8")
        with pytest.raises(ReceivedFileError, match="missing or damaged; import the file again"):
            read_record(tmp_path)


def test_a_record_larger_than_the_received_file_allows_is_refused_unread(tmp_path: Path, monkeypatch) -> None:
    from html_mcp_web.received import record as record_module

    record = make(tmp_path)
    write_record(tmp_path, record)
    monkeypatch.setattr(record_module, "RECORD_ALLOWANCE", 10)
    size = len(b"PK received bytes")
    (tmp_path / RECORD).write_bytes(b" " * (size + 11))
    with pytest.raises(ReceivedFileError, match="too large; import the file again"):
        read_record(tmp_path)
    write_record(tmp_path, record)
    monkeypatch.setattr(record_module, "RECORD_ALLOWANCE", 64 * 1024 * 1024)
    assert read_record(tmp_path) == record


def test_write_record_leaves_no_temporary_file_when_it_fails(tmp_path: Path, monkeypatch) -> None:
    import os

    record = make(tmp_path)
    write_record(tmp_path, record)
    before = (tmp_path / RECORD).read_bytes()

    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_record(tmp_path, ImportRecord(**{**record.__dict__, "content": "<p>new</p>"}))
    assert sorted(p.name for p in tmp_path.iterdir()) == ["received.docx", RECORD]
    assert (tmp_path / RECORD).read_bytes() == before


def test_a_record_holds_its_headings_and_one_written_before_them_reads_none(tmp_path: Path) -> None:
    """Catches: a record from before headings were kept refused as damaged, or one whose headings
    are not a list of addresses taken."""
    record = make(tmp_path)
    record.headings = ["/0/0"]
    write_record(tmp_path, record)
    assert read_record(tmp_path).headings == ["/0/0"]
    data = json.loads((tmp_path / RECORD).read_text("utf-8"))
    del data["headings"]
    (tmp_path / RECORD).write_text(json.dumps(data), "utf-8")
    assert read_record(tmp_path).headings == []
    for bad in ("/0/0", [0], None):
        (tmp_path / RECORD).write_text(json.dumps({**data, "headings": bad}), "utf-8")
        with pytest.raises(ReceivedFileError, match="missing or damaged"):
            read_record(tmp_path)
