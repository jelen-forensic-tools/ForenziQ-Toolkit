"""Build small synthetic iTunes/Finder iOS backups for tests.

Follows the real on-disk layout: Info.plist, Manifest.plist (with a TLV
BackupKeyBag and ManifestKey when encrypted), Manifest.db (Files table with
NSKeyedArchiver "file" blobs) and content files stored as <fid[:2]>/<fid>.
Encryption mirrors iOS 10.2+: PBKDF2-SHA256 -> PBKDF2-SHA1 -> RFC 3394 wrapped
class keys -> AES-256-CBC with a zero IV and PKCS#7 padding.
Iteration counts are tiny so the tests stay fast.
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import sqlite3
import struct

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.keywrap import aes_key_wrap

PROTECTION_CLASS = 3          # NSFileProtectionCompleteUntilFirstUserAuthentication
_ZERO_IV = b"\x00" * 16


def _tlv(tag: str, value) -> bytes:
    if isinstance(value, int):
        value = struct.pack(">I", value)
    return tag.encode("ascii") + struct.pack(">I", len(value)) + value


def aes_cbc_encrypt(key: bytes, data: bytes) -> bytes:
    padder = padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(_ZERO_IV)).encryptor()
    return enc.update(padded) + enc.finalize()


def file_id(domain: str, rel_path: str) -> str:
    return hashlib.sha1(f"{domain}-{rel_path}".encode()).hexdigest()


def _mbfile_blob(size: int, wrapped_key: bytes | None) -> bytes:
    """NSKeyedArchiver-encoded MBFile, as stored in Manifest.db Files.file."""
    root = {"Size": size, "$class": plistlib.UID(3)}
    objects = ["$null", root, None, {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]}]
    if wrapped_key is not None:
        root["ProtectionClass"] = PROTECTION_CLASS
        root["EncryptionKey"] = plistlib.UID(2)
        objects[2] = {"NS.data": struct.pack("<I", PROTECTION_CLASS) + wrapped_key}
    else:
        objects[2] = "unused"
    return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver",
                           "$top": {"root": plistlib.UID(1)}, "$objects": objects},
                          fmt=plistlib.FMT_BINARY)


class BackupBuilder:
    def __init__(self, root: str, password: str | None = None):
        self.root = root
        self.password = password
        self.files: list[tuple[str, str, bytes]] = []    # (domain, relativePath, content)
        if password is not None:
            self.class_key = os.urandom(32)
            self.salt, self.iter = os.urandom(20), 10
            self.dpsl, self.dpic = os.urandom(20), 10

    # -- content ---------------------------------------------------------------
    def add_file(self, domain: str, rel_path: str, content: bytes):
        self.files.append((domain, rel_path, content))

    def add_sqlite(self, domain: str, rel_path: str, script: str, rows: dict | None = None):
        """Create a SQLite DB from `script`, fill `rows` {table: [tuple, ...]} and add it."""
        tmp = os.path.join(self.root, "_build.sqlite")
        os.makedirs(self.root, exist_ok=True)
        if os.path.exists(tmp):
            os.remove(tmp)
        conn = sqlite3.connect(tmp)
        conn.executescript(script)
        for table, values in (rows or {}).items():
            if values:
                marks = ",".join("?" * len(values[0]))
                conn.executemany(f"INSERT INTO {table} VALUES ({marks})", values)
        conn.commit()
        conn.close()
        with open(tmp, "rb") as f:
            self.add_file(domain, rel_path, f.read())
        os.remove(tmp)

    # -- crypto ----------------------------------------------------------------
    def _passcode_key(self) -> bytes:
        k = hashlib.pbkdf2_hmac("sha256", self.password.encode(), self.dpsl, self.dpic, 32)
        return hashlib.pbkdf2_hmac("sha1", k, self.salt, self.iter, 32)

    def _keybag(self) -> bytes:
        wpky = aes_key_wrap(self._passcode_key(), self.class_key)
        return b"".join([
            _tlv("VERS", 4), _tlv("TYPE", 1), _tlv("UUID", os.urandom(16)),
            _tlv("HMCK", os.urandom(40)), _tlv("WRAP", 0),
            _tlv("SALT", self.salt), _tlv("ITER", self.iter),
            _tlv("DPWT", 1), _tlv("DPIC", self.dpic), _tlv("DPSL", self.dpsl),
            _tlv("UUID", os.urandom(16)), _tlv("CLAS", PROTECTION_CLASS),
            _tlv("WRAP", 2), _tlv("KTYP", 0), _tlv("WPKY", wpky),
        ])

    # -- output ----------------------------------------------------------------
    def build(self) -> str:
        os.makedirs(self.root, exist_ok=True)
        enc = self.password is not None
        with open(os.path.join(self.root, "Info.plist"), "wb") as f:
            plistlib.dump({"Device Name": "Test iPhone", "Product Type": "iPhone14,2",
                           "Product Version": "17.5", "Serial Number": "TESTSERIAL",
                           "IMEI": "350000000000000"}, f)

        db_path = os.path.join(self.root, "_manifest.sqlite")
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, "
                     "relativePath TEXT, flags INTEGER, file BLOB)")
        for domain, rel, content in self.files:
            fid = file_id(domain, rel)
            data, wrapped = content, None
            if enc:
                fkey = os.urandom(32)
                wrapped = aes_key_wrap(self.class_key, fkey)
                data = aes_cbc_encrypt(fkey, content)
            os.makedirs(os.path.join(self.root, fid[:2]), exist_ok=True)
            with open(os.path.join(self.root, fid[:2], fid), "wb") as f:
                f.write(data)
            conn.execute("INSERT INTO Files VALUES (?,?,?,1,?)",
                         (fid, domain, rel, _mbfile_blob(len(content), wrapped)))
        conn.commit()
        conn.close()
        with open(db_path, "rb") as f:
            manifest = f.read()
        os.remove(db_path)

        mplist = {"IsEncrypted": enc, "WasPasscodeSet": True, "Version": "10.0"}
        if enc:
            mkey = os.urandom(32)
            mplist["BackupKeyBag"] = self._keybag()
            mplist["ManifestKey"] = (struct.pack("<I", PROTECTION_CLASS)
                                     + aes_key_wrap(self.class_key, mkey))
            manifest = aes_cbc_encrypt(mkey, manifest)
        with open(os.path.join(self.root, "Manifest.db"), "wb") as f:
            f.write(manifest)
        with open(os.path.join(self.root, "Manifest.plist"), "wb") as f:
            plistlib.dump(mplist, f, fmt=plistlib.FMT_BINARY)
        return self.root


SMS_SCHEMA = """
CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);
CREATE TABLE message (ROWID INTEGER PRIMARY KEY, date INTEGER, text TEXT,
                      is_from_me INTEGER, service TEXT, handle_id INTEGER);
"""
CALLS_SCHEMA = """
CREATE TABLE ZCALLRECORD (Z_PK INTEGER PRIMARY KEY, ZDATE REAL, ZDURATION REAL,
    ZADDRESS TEXT, ZANSWERED INTEGER, ZORIGINATED INTEGER, ZSERVICE_PROVIDER TEXT);
"""
CONTACTS_SCHEMA = """
CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, Last TEXT,
                       Organization TEXT, Note TEXT);
CREATE TABLE ABMultiValue (UID INTEGER PRIMARY KEY, record_id INTEGER,
                           property INTEGER, value TEXT);
"""
