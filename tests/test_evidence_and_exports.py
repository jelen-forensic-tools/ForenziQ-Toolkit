"""Evidence manifest (chain of custody) and CSV/XLSX/HTML table exports."""
import csv
import hashlib
import json
import os

import pytest

from core.evidence import MANIFEST_NAME, MANIFEST_TXT, generate_manifest, verify_manifest
from core.export_formats import export_tables


# ── evidence manifest ────────────────────────────────────────────────────────

@pytest.fixture
def case_dir(tmp_path):
    files = {
        "sms.json": b'[{"body": "hi"}]',
        "media/DCIM/IMG_0001.jpg": os.urandom(3 << 20),          # > one 1 MiB hash chunk
        "media/empty.bin": b"",
        "žluťoučký/kůň.txt": "příliš".encode(),
    }
    for rel, data in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    # analyst work product and reports are never part of the evidence
    (tmp_path / "_case").mkdir()
    (tmp_path / "_case" / "tags.json").write_text("{}")
    (tmp_path / "report.pdf").write_bytes(b"%PDF")
    return tmp_path, files


def test_manifest_records_exact_hashes(case_dir):
    root, files = case_dir
    path, m = generate_manifest(str(root), {"case_number": "2026/123", "examiner": ""},
                                {"model": "Pixel 8", "serial": "ABC", "battery": "80"})
    assert os.path.basename(path) == MANIFEST_NAME and (root / MANIFEST_TXT).is_file()
    by = {e["path"]: e for e in m["files"]}
    assert set(by) == set(files)
    for rel, data in files.items():
        assert by[rel]["size"] == len(data)
        assert by[rel]["sha256"] == hashlib.sha256(data).hexdigest()
        assert by[rel]["md5"] == hashlib.md5(data).hexdigest()
    assert m["case"] == {"case_number": "2026/123"}             # empty values dropped
    assert m["device"] == {"model": "Pixel 8", "serial": "ABC"}  # only identifying fields
    assert m["total_bytes"] == sum(map(len, files.values()))
    agg = hashlib.sha256("".join(by[k]["sha256"] for k in sorted(by)).encode()).hexdigest()
    assert m["aggregate_sha256"] == agg
    with open(path, encoding="utf-8") as f:
        assert json.load(f) == m


def test_verify_intact(case_dir):
    root, _ = case_dir
    generate_manifest(str(root))
    (root / "report.pdf").write_bytes(b"%PDF regenerated")       # reports may change
    (root / "_case" / "tags.json").write_text('{"x": 1}')         # analysis may change
    r = verify_manifest(str(root))
    assert r["intact"] and r["aggregate_match"]
    assert not (r["modified"] or r["missing"] or r["added"])


def test_verify_detects_tampering(case_dir):
    root, _ = case_dir
    generate_manifest(str(root))
    (root / "sms.json").write_bytes(b'[{"body": "HI"}]')
    (root / "media" / "empty.bin").unlink()
    (root / "planted.txt").write_text("x")
    r = verify_manifest(str(root))
    assert r["modified"] == ["sms.json"]
    assert r["missing"] == ["media/empty.bin"]
    assert r["added"] == ["planted.txt"]
    assert not r["aggregate_match"] and not r["intact"]


def test_verify_without_or_with_broken_manifest(tmp_path):
    assert verify_manifest(str(tmp_path))["error"] == "no_manifest"
    (tmp_path / MANIFEST_NAME).write_text("{not json")
    assert verify_manifest(str(tmp_path))["error"] == "bad_manifest"


# ── table exports ────────────────────────────────────────────────────────────

ROWS = [
    {"date": "2026-01-01 10:00:00", "address": "+420 777 123 456", "body": "Ahoj 😀 – žluťoučký",
     "count": 3, "read": True, "meta": {"a": [1, 2]}},
    {"date": "2026-01-02 11:00:00", "address": "-5", "body": '=HYPERLINK("http://x","click")',
     "extra": "only here"},
    {"date": "2026-01-03 12:00:00", "address": "@SUM(A1)", "body": "+cmd|' /C calc'!A0",
     "ctrl": "bad\x01char"},
    {"date": "2026-01-04 13:00:00", "address": "+1 (555) 010-0000", "body": "-2+3+cmd|' /C calc'!A0",
     '=HYPERLINK("http://h")': "column name from the device"},
]


@pytest.fixture
def export_dir(tmp_path):
    (tmp_path / "sms.json").write_text(json.dumps(ROWS, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "backup_inventory.json").write_text(
        json.dumps({"categories": [{"name": "photos", "count": 2}]}), encoding="utf-8")
    (tmp_path / "import_summary.json").write_text("[{\"x\": 1}]")    # skipped
    (tmp_path / "device_info.json").write_text('{"model": "x"}')    # not a table
    return tmp_path


def test_csv_export(export_dir):
    out = export_tables(export_dir, ["csv"])
    d = export_dir / "csv"
    assert out == {"csv": str(d)}
    assert sorted(p.name for p in d.iterdir()) == ["backup_inventory.csv", "sms.csv"]
    with open(d / "sms.csv", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert list(rows[0])[:8] == ["date", "address", "body", "count", "read", "meta", "extra", "ctrl"]
    assert rows[0]["address"] == "+420 777 123 456"                 # phone numbers untouched
    assert rows[0]["body"] == "Ahoj 😀 – žluťoučký"
    assert rows[0]["read"] == "true" and json.loads(rows[0]["meta"]) == {"a": [1, 2]}
    assert rows[1]["address"] == "-5"
    # formula injection neutralised, original text kept after the apostrophe
    assert rows[1]["body"] == "'" + ROWS[1]["body"]
    assert rows[2]["address"] == "'@SUM(A1)"
    assert rows[2]["body"] == "'" + ROWS[2]["body"]
    assert rows[3]["address"] == "+1 (555) 010-0000"                # phone number untouched
    assert rows[3]["body"] == "'" + ROWS[3]["body"]                 # starts with a digit, still a formula
    with open(d / "sms.csv", encoding="utf-8-sig", newline="") as f:
        header = next(csv.reader(f))
    assert header[-1] == "'" + '=HYPERLINK("http://h")'              # header cells are guarded too


def test_xlsx_export_keeps_text_literal(export_dir):
    from openpyxl import load_workbook
    out = export_tables(export_dir, ["xlsx"])
    wb = load_workbook(out["xlsx"])
    assert wb.sheetnames == ["backup_inventory", "sms"]
    ws = wb["sms"]
    hdr = [c.value for c in ws[1]]
    assert all(c.data_type != "f" for c in ws[1])
    col = {name: i for i, name in enumerate(hdr)}
    rows = list(ws.iter_rows(min_row=2))
    assert len(rows) == len(ROWS)
    formula_cell = rows[1][col["body"]]
    assert formula_cell.value == ROWS[1]["body"] and formula_cell.data_type == "s"
    assert all(c.data_type != "f" for r in rows for c in r)
    assert rows[0][col["count"]].value == 3
    assert rows[2][col["ctrl"]].value == "badchar"                  # illegal XML char removed


def test_html_export_escapes(export_dir):
    out = export_tables(export_dir, ["html"])
    page = (export_dir / "html" / "sms.html").read_text(encoding="utf-8")
    assert "<h2>sms (4)</h2>" in page
    assert "&quot;http://x&quot;" in page and '"http://x"' not in page
    index = (export_dir / "html" / "index.html").read_text(encoding="utf-8")
    assert "sms.html" in index and "backup_inventory.html" in index
    assert out["html"].endswith("index.html")


def test_export_nothing_requested(export_dir):
    assert export_tables(export_dir, []) == {}
    assert not (export_dir / "csv").exists()


def test_contacts_xlsx_control_characters(tmp_path):
    from openpyxl import load_workbook
    from core.contacts_xlsx import write_name_numbers_xlsx
    p = write_name_numbers_xlsx([("Bell\x07 Jan", ["+420\x00111"])], str(tmp_path / "c.xlsx"))
    ws = load_workbook(p).active
    assert ws["A2"].value == "Bell Jan" and ws["B2"].value == "+420111"


def test_contacts_xlsx_literal(tmp_path):
    from openpyxl import load_workbook
    from core.contacts_xlsx import write_name_numbers_xlsx
    p = write_name_numbers_xlsx([("=1+1", ["+420111"]), ("Jan", ["+420222", "00420333"])],
                                str(tmp_path / "c.xlsx"))
    ws = load_workbook(p).active
    assert ws["A2"].value == "=1+1" and ws["A2"].data_type == "s"
    assert ws["B3"].value == "+420222" and ws["C3"].value == "00420333"
