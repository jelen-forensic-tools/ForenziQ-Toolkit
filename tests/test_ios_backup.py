"""iOS backup parsing and decryption on synthetic backups (tests/ios_builder.py)."""
import json
import os
import threading

import pytest

pytest.importorskip("cryptography")

from core.ios_backup_crypto import EncryptedBackup, Keybag            # noqa: E402
from core.ios_backup_parser import iOSBackupParser                    # noqa: E402
from ios_builder import (BackupBuilder, CALLS_SCHEMA, CONTACTS_SCHEMA,  # noqa: E402
                               SMS_SCHEMA, aes_cbc_encrypt)

PASSWORD = "heslo123"
N_MESSAGES = 6000            # above the old 5000-row cap


def _populate(b: BackupBuilder):
    # iOS 11+ stores message dates in nanoseconds since 2001-01-01
    msgs = [(i, (700_000_000 + i) * 1_000_000_000, f"message {i}", i % 2, "SMS", 1 + i % 2)
            for i in range(1, N_MESSAGES + 1)]
    b.add_sqlite("HomeDomain", "Library/SMS/sms.db", SMS_SCHEMA,
                 {"handle": [(1, "+420111222333"), (2, "alice@example.com")],
                  "message": msgs})
    b.add_sqlite("HomeDomain", "Library/CallHistoryDB/CallHistory.storedata", CALLS_SCHEMA,
                 {"ZCALLRECORD": [(1, 700_000_000.0, 125.0, "+420111222333", 1, 0, "com.apple.Telephony"),
                                  (2, 700_000_100.0, 0.0, "+420999888777", 0, 0, "com.apple.Telephony"),
                                  (3, 700_000_200.0, 61.0, "+420555666777", 0, 1, "com.apple.FaceTime")]})
    b.add_sqlite("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb", CONTACTS_SCHEMA,
                 {"ABPerson": [(1, "Jan", "Novák", "ACME", ""), (2, "Alice", "Smith", "", "note")],
                  "ABMultiValue": [(1, 1, 3, "+420111222333"), (2, 1, 4, "jan@example.com"),
                                   (3, 2, 3, "+44 20 7946 0000")]})


def _run(backup, out, password="", modules=("messages", "call_logs", "contacts")):
    done = threading.Event()
    box = {}

    def on_done(results, err):
        box["results"], box["err"] = results, err
        done.set()

    iOSBackupParser(backup, out, password).run(list(modules), lambda *a: None, on_done)
    assert done.wait(60), "parser did not finish"
    return box["results"], box["err"]


@pytest.fixture(scope="module")
def encrypted_backup(tmp_path_factory):
    root = tmp_path_factory.mktemp("enc") / "backup"
    b = BackupBuilder(str(root), PASSWORD)
    _populate(b)
    return b.build()


@pytest.fixture(scope="module")
def plain_backup(tmp_path_factory):
    root = tmp_path_factory.mktemp("plain") / "backup"
    b = BackupBuilder(str(root))
    _populate(b)
    return b.build()


def _check_results(results, out):
    by = {r.module: r for r in results}
    assert all(r.success for r in results), {r.module: r.error for r in results}

    msgs = by["messages"]
    assert msgs.count == N_MESSAGES                    # nothing truncated
    newest = msgs.data[0]
    assert newest["body"] == f"message {N_MESSAGES}"
    assert newest["date"] == "2023-03-08 22:06:40"     # 2001-01-01 + 700 006 000 s
    assert {m["address"] for m in msgs.data} == {"+420111222333", "alice@example.com"}
    with open(msgs.file_path, encoding="utf-8") as f:
        assert len(json.load(f)) == N_MESSAGES

    calls = by["call_logs"].data
    assert [c["number"] for c in calls] == ["+420555666777", "+420999888777", "+420111222333"]
    assert calls[2]["duration"] == "2:05"
    assert calls[0]["direction"] != calls[1]["direction"] != calls[2]["direction"]

    contacts = {c["last_name"]: c for c in by["contacts"].data}
    assert contacts["Novák"]["phone"] == "+420111222333"
    assert contacts["Novák"]["email"] == "jan@example.com"
    assert contacts["Smith"]["phone"] == "+44 20 7946 0000"


def test_plain_backup(plain_backup, tmp_path):
    results, err = _run(plain_backup, str(tmp_path))
    assert err == ""
    _check_results(results, tmp_path)


def test_encrypted_backup_with_password(encrypted_backup, tmp_path):
    results, err = _run(encrypted_backup, str(tmp_path), PASSWORD)
    assert err == ""
    _check_results(results, tmp_path)
    # decrypted working copies are removed from the output folder
    assert not os.path.exists(tmp_path / "TEMP")


def test_encrypted_backup_wrong_password(encrypted_backup, tmp_path):
    results, err = _run(encrypted_backup, str(tmp_path), "wrong")
    assert results == [] and err == "Wrong backup password."


def test_encrypted_backup_without_password(encrypted_backup, tmp_path):
    results, err = _run(encrypted_backup, str(tmp_path))
    assert results == [] and "password" in err.lower()


def test_device_info(encrypted_backup, tmp_path):
    info = iOSBackupParser(encrypted_backup, str(tmp_path)).get_device_info()
    assert info["model"] == "iPhone14,2" and info["encrypted"] is True


def test_keybag_rejects_wrong_password(encrypted_backup):
    import plistlib
    with open(os.path.join(encrypted_backup, "Manifest.plist"), "rb") as f:
        bag = plistlib.load(f)["BackupKeyBag"]
    assert Keybag(bag).unlock(b"wrong") is False
    assert Keybag(bag).unlock(PASSWORD.encode()) is True


@pytest.mark.parametrize("size", [0, 1, 15, 16, 17, 4096])
def test_decrypt_file_strips_padding(encrypted_backup, size):
    """Decrypted content must be byte-exact, including empty and block-aligned files."""
    from cryptography.hazmat.primitives.keywrap import aes_key_wrap
    from ios_builder import _mbfile_blob
    eb = EncryptedBackup(encrypted_backup, PASSWORD)
    class_key = eb.keybag.class_keys[3]["KEY"]
    content = os.urandom(size)
    fkey = os.urandom(32)
    enc = aes_cbc_encrypt(fkey, content)
    assert eb.decrypt_file(_mbfile_blob(size, aes_key_wrap(class_key, fkey)), enc) == content


# ── more modules, in the real iOS layouts ───────────────────────────────────

def _wal_db(tmp, script, rows_main, rows_wal):
    """(db bytes, wal bytes): rows_main checkpointed, rows_wal only in the WAL file."""
    import sqlite3
    p = os.path.join(tmp, "w.db")
    c = sqlite3.connect(p)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(script)
    for sql in rows_main:
        c.execute(sql)
    c.commit()
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for sql in rows_wal:
        c.execute(sql)
    c.commit()
    db, wal = open(p, "rb").read(), open(p + "-wal", "rb").read()
    c.close()
    return db, wal


@pytest.fixture(scope="module")
def rich_backup(tmp_path_factory):
    import plistlib
    tmp = str(tmp_path_factory.mktemp("rich"))
    b = BackupBuilder(os.path.join(tmp, "backup"), PASSWORD)
    # Safari: the newest visit exists only in History.db-wal; the WAL is listed first
    db, wal = _wal_db(tmp, "CREATE TABLE history_items (ROWID INTEGER PRIMARY KEY, url TEXT, title TEXT);"
                           "CREATE TABLE history_visits (ROWID INTEGER PRIMARY KEY, history_item INTEGER,"
                           " visit_time REAL);",
                      ["INSERT INTO history_items VALUES (1, 'https://old.example', 'old')",
                       "INSERT INTO history_visits VALUES (1, 1, 700000000)"],
                      ["INSERT INTO history_items VALUES (2, 'https://new.example', 'new')",
                       "INSERT INTO history_visits VALUES (2, 2, 700000500)"])
    b.add_file("AppDomain-com.apple.mobilesafari", "Library/Safari/History.db-wal", wal)
    b.add_file("AppDomain-com.apple.mobilesafari", "Library/Safari/History.db", db)
    # Calendar.sqlitedb (not CoreData)
    b.add_sqlite("HomeDomain", "Library/Calendar/Calendar.sqlitedb",
                 "CREATE TABLE CalendarItem (ROWID INTEGER PRIMARY KEY, summary TEXT, description TEXT,"
                 " start_date REAL, end_date REAL, location_id INTEGER);"
                 "CREATE TABLE Location (ROWID INTEGER PRIMARY KEY, title TEXT);",
                 {"CalendarItem": [(1, "Schůzka", "agenda", 700000000.0, 700003600.0, 1)],
                  "Location": [(1, "Praha")]})
    # Notes, iOS 9+ app group, versioned column names
    b.add_sqlite("AppDomainGroup-group.com.apple.notes", "NoteStore.sqlite",
                 "CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY, ZTITLE1 TEXT,"
                 " ZTITLE2 TEXT, ZSNIPPET TEXT, ZCREATIONDATE3 REAL, ZMODIFICATIONDATE1 REAL);",
                 {"ZICCLOUDSYNCINGOBJECT": [(1, "Nákup", None, "mléko", 700000000.0, 700000100.0),
                                            (2, None, "Folder", None, None, None)]})
    # Wi-Fi, SystemPreferencesDomain
    b.add_file("SystemPreferencesDomain", "SystemConfiguration/com.apple.wifi.plist",
               plistlib.dumps({"List of known networks": [{"SSID_STR": "DomaWiFi", "SecurityType": "WPA2"}]}))
    # Viber
    b.add_sqlite("AppDomainGroup-group.viber.share.container", "com.viber/database/Contacts.data",
                 "CREATE TABLE ZVIBERMESSAGE (Z_PK INTEGER PRIMARY KEY, ZTEXT TEXT, ZDATE REAL, ZSTATE TEXT);",
                 {"ZVIBERMESSAGE": [(1, "ahoj", 700000000.0, "received"),
                                    (2, "čau", 700000100.0, "delivered")]})
    return b.build()


def test_more_ios_modules(rich_backup, tmp_path):
    results, err = _run(rich_backup, str(tmp_path), PASSWORD,
                        ("safari_history", "calendar", "notes", "wifi_networks", "viber"))
    assert err == ""
    by = {r.module: r for r in results}
    assert all(r.success for r in results), {r.module: r.error for r in results}
    assert [h["url"] for h in by["safari_history"].data] == ["https://new.example", "https://old.example"]
    ev = by["calendar"].data[0]
    assert ev["title"] == "Schůzka" and ev["location"] == "Praha" and ev["start"] == "2023-03-08 20:26:40"
    assert [n["title"] for n in by["notes"].data] == ["Nákup"]
    assert by["wifi_networks"].data[0]["ssid"] == "DomaWiFi"
    viber = {m["body"]: m["from_me"] for m in by["viber"].data}
    assert viber == {"ahoj": "No", "čau": "Yes"}
