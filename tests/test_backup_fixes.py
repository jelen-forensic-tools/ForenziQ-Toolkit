"""Regression tests for backup import fixes (evidence untouched, names, contacts)."""
import hashlib
import io
import os
import sqlite3
import zipfile

from core.backup_parsers import _parse_vcf
from core.pathsafe import safe_extract_zip, sqlite_readonly_uri


def _sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def test_parsers_never_touch_the_evidence(tmp_path):
    """A database with a WAL in the source folder must stay byte-identical."""
    from core.backup_importer import BackupImporter
    src = tmp_path / "Case #12" / "backup"
    src.mkdir(parents=True)
    db = src / "mmssms.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE sms (address TEXT, body TEXT, date INTEGER, type INTEGER, read INTEGER)")
    conn.execute("INSERT INTO sms VALUES ('+420111', 'hello', 1700000000000, 1, 1)")
    conn.commit()
    # copy the files while the WAL still holds the row (like a phone backup)
    snap = tmp_path / "evidence"
    snap.mkdir()
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(str(db) + suffix):
            open(snap / ("mmssms.db" + suffix), "wb").write(open(str(db) + suffix, "rb").read())
    conn.close()
    before = {p.name: _sha(p) for p in snap.iterdir()}
    assert "mmssms.db-wal" in before

    out = tmp_path / "out"
    out.mkdir()
    imp = BackupImporter(str(snap), str(out))
    from core import backup_parsers as bp
    rows = bp.sms_from_db(imp._work_copy(snap / "mmssms.db"))
    assert rows and rows[0]["body"] == "hello"                 # newest data from the WAL
    assert {p.name: _sha(p) for p in snap.iterdir()} == before   # evidence unchanged


def test_readonly_uri_with_hash_in_path(tmp_path):
    d = tmp_path / "Case #12 %20"
    d.mkdir()
    p = d / "a.db"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE t (x)")
    c.commit()
    c.close()
    tables = sqlite3.connect(sqlite_readonly_uri(p), uri=True).execute(
        "SELECT name FROM sqlite_master").fetchall()
    assert tables == [("t",)]


def test_vcf_keeps_email_only_cards():
    cards = _parse_vcf("BEGIN:VCARD\nVERSION:3.0\nEMAIL:a@example.com\nEND:VCARD\n"
                       "BEGIN:VCARD\nVERSION:3.0\nFN:Support\nEMAIL:x@a.cz\nEND:VCARD\n"
                       "BEGIN:VCARD\nVERSION:3.0\nFN:Support\nEMAIL:y@b.cz\nEND:VCARD\n")
    assert [c["email"] for c in cards] == [["a@example.com"], ["x@a.cz"], ["y@b.cz"]]


def test_safe_extract_zip(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Contact.vcf", "A")
        z.writestr("contact.vcf", "B")
        z.writestr("aux.vcf", "C")
        z.writestr("../evil.txt", "D")
    buf.seek(0)
    done = safe_extract_zip(zipfile.ZipFile(buf), str(tmp_path / "out"))
    assert len(done) == 4
    assert sorted(open(tmp_path / "out" / n).read() for n in done) == ["A", "B", "C", "D"]
    assert not (tmp_path / "evil.txt").exists()
    assert "_aux.vcf" in done
