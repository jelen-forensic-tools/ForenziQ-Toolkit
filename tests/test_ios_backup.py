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
