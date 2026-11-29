"""
core/smartswitch.py — Samsung Smart Switch (PC / external storage) backups.

Own implementation from the publicly documented format (no third-party code):

  * backupHistoryInfo.xml in the backup root holds a <Dummy> element: hex of an
    AES-128-ECB ciphertext under a key built into Smart Switch. Decrypted (trailing NULs
    removed) it is a hex string; the file key is SHA-256(that string as UTF-8)[:16].
  * Data files are AES-128-CBC: the first 16 bytes are the IV, the rest the ciphertext,
    PKCS#7 padding (not always present). Files that already are ZIP / SQLite / media /
    text are stored unencrypted.
  * Categories are folders (CONTACT, CALLLOG, GMMESSAGE, WIFICONFIG, SBROWSER, APKFILE,
    SAMSUNGNOTE, Photo, Video, …). Many hold an encrypted ZIP wrapper (CALLLOG.zip,
    Contact.spbm, SBROWSER.zip, …) whose members may be encrypted again.

decrypt_backup() writes a readable mirror of the backup (decrypted files, unpacked
wrappers) into a folder; the parsers below read call logs (.exml), Google Messages
(bugle) backup databases, Wi-Fi configuration, the app list and Samsung Internet data.

Backups protected with a user password / PIN use a different (password-based) scheme
and are not supported – they are reported as such.

Backups made by the Smart Switch MOBILE app to an SD card / USB storage have no
backupHistoryInfo.xml. Their root holds SmartSwitchBackupInf.bk (plain JSON with the
device name and date), SmartSwitchBackup.bk (encrypted device / account / category
info) and PathMap.json. The category ZIPs themselves are plain, their members (and
the .bk files) use the same AES-128-CBC layout as above. Without a backup password the
app uses the fixed dummy string "SmartSwitchMobile" (key = SHA-256 of it, first 16
bytes); the key is verified on SmartSwitchBackup.bk before use. With a backup password
the info file is SmartSwitchBackup.enc and the dummy is derived from the password:
dummy = HEX(PBKDF2-HMAC-SHA1(password, "SmartSwitchMobile", 1000 rounds, 32 bytes)) in
upper case, file key = SHA-256(dummy)[:16] – same file layout. The password is verified
on SmartSwitchBackup.enc. Without the right password such a backup is mirrored without
decryption (plain parts only) and the encrypted categories are reported.

Times are converted to local time strings like the rest of the backup importer.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from .pathsafe import safe_relpath, sqlite_readonly_uri

MARKER = "backupHistoryInfo.xml"
# Root markers of backups made by the mobile app (SD card / USB storage)
MOBILE_MARKERS = ("smartswitchbackupinf.bk", "smartswitchbackupinfo.bk", "smartswitchbackup.bk",
                  "smartswitchbackup.enc")
# Encrypted device / category info: .bk without a backup password, .enc with one
_MOBILE_INFO_FILES = ("smartswitchbackup.bk", "smartswitchbackup.enc")
# Dummy the mobile app uses for storage (SD / USB) backups made without a password
_MOBILE_DUMMY = "SmartSwitchMobile"
# App packages of a mobile backup (huge, not needed for the analysis) – only listed
_APK_CATEGORIES = ("APKFILE", "PREINSTALLAPKFILE")
# Key Smart Switch uses for the <Dummy> value (an interoperability constant of the format).
_DUMMY_KEY = b"0b1e96db05d64ea4"

_MAX_DECRYPT = 512 << 20          # larger unknown files are copied as they are
_ZIP_DEPTH = 4
# ZIP-based formats that are documents/apps, not Smart Switch wrappers – kept as files
_NO_UNZIP = {".apk", ".jar", ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub",
             ".xps", ".kmz", ".aar"}


class SmartSwitchError(Exception):
    pass


# ── Crypto ───────────────────────────────────────────────────────────────────

def _aes(key: bytes, mode, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms
    dec = Cipher(algorithms.AES(key), mode).decryptor()
    return dec.update(data) + dec.finalize()


def session_key_from_dummy(dummy_hex: str) -> bytes:
    """16-byte file key from the <Dummy> value of backupHistoryInfo.xml."""
    from cryptography.hazmat.primitives.ciphers import modes
    s = re.sub(r"\s+", "", dummy_hex or "")
    try:
        ct = bytes.fromhex(s)
    except ValueError:
        raise SmartSwitchError("Dummy is not hex")
    if not ct or len(ct) % 16:
        raise SmartSwitchError("Dummy has a wrong length")
    plain = _aes(_DUMMY_KEY, modes.ECB(), ct).rstrip(b"\0")
    try:
        text = plain.decode("ascii")
    except UnicodeDecodeError:
        raise SmartSwitchError("Dummy does not decrypt to text")
    if not re.fullmatch(r"[0-9a-fA-F]{32,128}", text) or len(text) % 2:
        raise SmartSwitchError("Dummy does not decrypt to a session value")
    return hashlib.sha256(text.encode("utf-8")).digest()[:16]


def decrypt_blob_checked(key: bytes, data: bytes) -> tuple[Optional[bytes], bool]:
    """AES-128-CBC with the IV in front -> (plaintext, padding_ok). PKCS#7 padding is
    removed when valid; padding_ok tells whether it was. (None, False) if too short."""
    from cryptography.hazmat.primitives.ciphers import modes
    if len(data) < 32:
        return None, False
    iv, body = data[:16], data[16:]
    body = body[:len(body) // 16 * 16]
    out = _aes(key, modes.CBC(iv), body)
    n = out[-1] if out else 0
    if 1 <= n <= 16 and out[-n:] == bytes([n]) * n:
        return out[:-n], True
    return out, False


def decrypt_blob(key: bytes, data: bytes) -> Optional[bytes]:
    """AES-128-CBC with the IV in front; PKCS#7 removed when valid. None if too short."""
    return decrypt_blob_checked(key, data)[0]


# ── Content sniffing ─────────────────────────────────────────────────────────

def sniff(head: bytes) -> str:
    """zip / sqlite / db-aux (WAL, SHM) / media / text / '' (unknown – maybe encrypted)."""
    if head[:4] == b"PK\x03\x04" or head[:4] == b"PK\x05\x06":
        return "zip"
    if head[:16] == b"SQLite format 3\x00":
        return "sqlite"
    # SQLite write-ahead log / its index: needed next to the database (latest changes)
    if head[:4] in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83") or head[:4] == b"\x18\xe2\x2d\x00":
        return "db-aux"
    if (head[:3] == b"\xff\xd8\xff" or head[:8] == b"\x89PNG\r\n\x1a\n" or head[:4] == b"GIF8"
            or head[:4] == b"%PDF" or head[4:8] == b"ftyp" or head[:3] == b"ID3"
            or (head[:4] == b"RIFF" and head[8:12] in (b"WEBP", b"WAVE", b"AVI "))
            or head[:4] == b"OggS" or head[:5] == b"#!AMR" or head[:4] == b"fLaC"
            or head[:2] == b"BM" and len(head) > 26 and head[6:10] == b"\0\0\0\0"):
        return "media"
    if head and _is_text(head):
        return "text"
    return ""


def _is_text(head: bytes) -> bool:
    sample = head[:4096]
    if sample.startswith(b"\xef\xbb\xbf"):
        sample = sample[3:]
    if b"\0" in sample:
        return False
    try:
        s = sample.decode("utf-8")
    except UnicodeDecodeError as e:
        if e.start < len(sample) - 4:     # a cut multi-byte char at the end is fine
            return False
        s = sample[:e.start].decode("utf-8", errors="ignore")
    if not s:
        return False
    bad = sum(1 for c in s if ord(c) < 32 and c not in "\r\n\t\f")
    return bad <= len(s) * 0.01


# ── Backup structure ─────────────────────────────────────────────────────────

def _is_root_listing(files) -> bool:
    names = {f.lower() for f in files}
    return MARKER.lower() in names or any(m in names for m in MOBILE_MARKERS)


def find_roots(path: str | Path, max_depth: int = 4) -> list[Path]:
    """Backup roots (folders with backupHistoryInfo.xml or the mobile-app markers) at or
    below *path*."""
    p = Path(path)
    if not p.is_dir():
        return []
    out = []
    base_depth = len(p.parts)
    for dirpath, dirs, files in os.walk(p):
        if len(Path(dirpath).parts) - base_depth > max_depth:
            dirs[:] = []
            continue
        if _is_root_listing(files):
            out.append(Path(dirpath))
            dirs[:] = []
    return out


def is_mobile_root(root: Path) -> bool:
    """True for a backup made by the mobile app (no backupHistoryInfo.xml)."""
    try:
        names = {f.lower() for f in os.listdir(root)}
    except OSError:
        return False
    return MARKER.lower() not in names and any(m in names for m in MOBILE_MARKERS)


def _mobile_file(root: Path, lower_name: str) -> Optional[Path]:
    try:
        return next((root / f for f in os.listdir(root) if f.lower() == lower_name), None)
    except OSError:
        return None


def _decrypt_json(key: bytes, data: bytes):
    """Parsed JSON of an encrypted blob, or None."""
    dec = decrypt_blob(key, data) if not sniff(data[:4096]) else data
    if not dec:
        return None
    try:
        return json.loads(dec.rstrip(b"\0").decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError):
        return None


def mobile_password_dummy(password: str) -> str:
    """Dummy of a mobile-app backup protected with a password: the app's
    PEncryptionManager.getEncryptedKey(password, "SmartSwitchMobile") – PBKDF2-HMAC-SHA1,
    1000 rounds, 256 bits, as upper-case hex."""
    raw = hashlib.pbkdf2_hmac("sha1", password.encode("utf-8"), _MOBILE_DUMMY.encode("utf-8"),
                              1000, 32)
    return raw.hex().upper()


def _mobile_info_file(root: Path) -> Optional[Path]:
    for name in _MOBILE_INFO_FILES:
        p = _mobile_file(root, name)
        if p is not None:
            return p
    return None


def mobile_key(root: Path, password: str = "") -> Optional[bytes]:
    """File key of a mobile-app backup, verified on SmartSwitchBackup.bk / .enc (must
    decrypt to JSON): the fixed key of backups without a password, else the key derived
    from *password*. None if neither fits (password missing or wrong)."""
    info = _mobile_info_file(root)
    if info is None:
        return None
    try:
        with open(info, "rb") as f:
            data = f.read(_MAX_DECRYPT)
    except OSError:
        return None
    dummies = [_MOBILE_DUMMY]
    if password:
        dummies.insert(0, mobile_password_dummy(password))
    for dummy in dummies:
        key = hashlib.sha256(dummy.encode("utf-8")).digest()[:16]
        if isinstance(_decrypt_json(key, data), dict):
            return key
    return None


def mobile_needs_password(root: Path) -> bool:
    """True for a mobile-app backup whose files the fixed key does not open
    (made with a backup password)."""
    return is_mobile_root(root) and _mobile_info_file(root) is not None and \
        mobile_key(root) is None


def mobile_backup_info(root: Path, key: Optional[bytes] = None) -> dict:
    """Device details of a mobile-app backup: SmartSwitchBackupInf(o).bk (plain JSON) and,
    with the key, the encrypted SmartSwitchBackup.bk (IMEI, model, OS, accounts…)."""
    info: dict = {}
    for lname in MOBILE_MARKERS[:2]:
        p = _mobile_file(root, lname)
        if p is None:
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            info.update({k: str(v) for k, v in data.items()
                         if isinstance(v, (str, int, float)) and k.lower() != "dummy"})
            if "date" in info:
                info["date"] = _ts(info["date"]) or info["date"]
            break
    bk = _mobile_info_file(root)
    if key is not None and bk is not None:
        try:
            data = _decrypt_json(key, bk.read_bytes())
        except OSError:
            data = None
        if isinstance(data, dict):
            for k, v in data.items():
                if (isinstance(v, (str, int, float, bool)) and k.lower() != "dummy"
                        and len(str(v)) < 200 and k not in info):
                    info[k] = str(v)
            accounts = (data.get("AccountInfos") or {}).get("Accounts")
            if isinstance(accounts, list):
                info["accounts"] = [
                    {k: v for k, v in a.items() if isinstance(v, (str, int, bool))}
                    for a in accounts if isinstance(a, dict)]
    info["backup_type"] = "mobile"
    return info


def read_dummy(root: Path) -> str:
    """Text of the single <Dummy> element of backupHistoryInfo.xml ('' if missing)."""
    xml = next((root / f for f in os.listdir(root) if f.lower() == MARKER.lower()), None)
    if xml is None:
        return ""
    try:
        tree = ET.parse(str(xml))
    except ET.ParseError:
        data = xml.read_bytes()
        m = re.search(rb"<(?:\w+:)?Dummy[^>]*>\s*([0-9A-Fa-f\s]+?)\s*</", data)
        return m.group(1).decode() if m else ""
    vals = [(e.text or "").strip() for e in tree.iter()
            if e.tag.rsplit("}", 1)[-1] == "Dummy" and (e.text or "").strip()]
    return vals[0] if len(vals) == 1 else ""


def backup_info(root: Path, password: str = "") -> dict:
    """Device / backup details from backupHistoryInfo.xml (best effort, flat text elements)
    or, for mobile-app backups, from SmartSwitchBackupInf.bk (+ the encrypted info file
    when the key – with *password* if the backup has one – fits)."""
    if is_mobile_root(root):
        return mobile_backup_info(root, mobile_key(root, password))
    info: dict = {}
    xml = next((root / f for f in os.listdir(root) if f.lower() == MARKER.lower()), None)
    if xml is None:
        return info
    try:
        for e in ET.parse(str(xml)).iter():
            tag = e.tag.rsplit("}", 1)[-1]
            txt = (e.text or "").strip()
            if txt and not len(e) and tag != "Dummy" and tag not in info and len(txt) < 200:
                info[tag] = txt
    except ET.ParseError:
        pass
    return info


# ── Decryption of the whole backup ───────────────────────────────────────────

class _Stats(dict):
    """Counters of the whole backup plus, per top-level category folder, in
    self.per_cat (category of the file being processed: self.cat)."""
    cat = ""

    def add(self, k, n=1):
        self[k] = self.get(k, 0) + n
        if self.cat:
            c = self.setdefault("per_category", {}).setdefault(self.cat, {})
            c[k] = c.get(k, 0) + n


def decrypt_backup(root: Path, out_dir: Path, log: Callable[[str], None] = lambda m: None,
                   stopped: Callable[[], bool] = lambda: False,
                   copy_media: bool = False, password: str = "") -> dict:
    """Write a readable mirror of the backup *root* into *out_dir*.

    Encrypted files are decrypted, ZIP wrappers unpacked into '<name>.unzipped/'.
    Plain media files are only listed (not copied) unless copy_media is set – they stay
    readable in the original backup. Returns statistics incl. the list of undecoded files.

    Mobile-app backups use the fixed mobile key; app packages (APKFILE…) are only
    counted, AppList.bk is kept. When that key does not fit (password-protected backup)
    the backup is mirrored without decryption: plain files are written, encrypted ones
    only counted, and the statistics carry 'no_key': True and 'encrypted_categories'
    (top-level folders with encrypted content).
    """
    mobile = is_mobile_root(root)
    key: Optional[bytes] = None
    dummy = read_dummy(root)
    if dummy:
        key = session_key_from_dummy(dummy)
    elif mobile:
        key = mobile_key(root, password)
    else:
        raise SmartSwitchError("no Dummy in backupHistoryInfo.xml")
    out_dir.mkdir(parents=True, exist_ok=True)
    st = _Stats(undecoded_files=[], media_files=[])
    if key is None:
        st["no_key"] = True
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if stopped():
                return st
            src = Path(dirpath) / name
            rel = src.relative_to(root)
            st.cat = rel.parts[0] if len(rel.parts) > 1 else "(root)"
            try:
                size = src.stat().st_size
                with open(src, "rb") as f:
                    head = f.read(4096)
            except OSError:
                st.add("errors")
                continue
            kind = sniff(head)
            st.add("files")
            st.add("bytes", size)
            if kind == "media" and not copy_media:
                st["media_files"].append(str(src))
                st.add("media")
                continue
            if (mobile and len(rel.parts) > 1 and rel.parts[0].upper() in _APK_CATEGORIES
                    and name.lower() != "applist.bk"):
                # app packages / app data: GBs of APKs, the app list comes from AppList.bk
                st.add("apk")
                continue
            if key is None and not kind:
                # encrypted without a key: nothing readable to mirror (the original
                # backup stays the evidence; the file is listed as undecoded)
                st.add("undecoded")
                st["undecoded_files"].append(str(rel))
                continue
            # one unreadable / unwritable file must not stop the whole backup
            try:
                if kind or size > _MAX_DECRYPT:
                    if kind == "zip" and size <= _MAX_DECRYPT:
                        _emit(src.read_bytes(), out_dir / rel, key, st, 0)
                    else:
                        (out_dir / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(src, out_dir / rel)
                        st.add("plain" if kind else "undecoded")
                        if not kind:
                            st["undecoded_files"].append(str(rel))
                    continue
                _emit(src.read_bytes(), out_dir / rel, key, st, 0)
            except (OSError, ValueError, zipfile.BadZipFile) as e:
                st.add("errors")
                st.setdefault("error_files", []).append(f"{rel}: {e}")
    log(f"  Smart Switch: {st.get('decrypted', 0)} decrypted, {st.get('plain', 0)} plain, "
        f"{st.get('unzipped', 0)} archives unpacked, {st.get('undecoded', 0)} undecoded"
        + (f", {st['errors']} errors" if st.get("errors") else ""))
    if key is None:
        st["encrypted_categories"] = _categories(st["undecoded_files"], out_dir)
    return st


def _categories(paths: list, out_dir: Path) -> list[str]:
    """Top-level backup folders of the given (backup-relative or mirror) paths."""
    cats: set = set()
    for p in paths:
        q = Path(p)
        try:
            q = q.relative_to(out_dir)
        except ValueError:
            pass
        if len(q.parts) > 1:
            cats.add(q.parts[0])
    return sorted(cats)


def _emit(data: bytes, dest: Path, key: Optional[bytes], st: _Stats, depth: int) -> None:
    kind = sniff(data[:4096])
    if kind:
        st.add("plain")
    elif key is None:
        # mobile backup, key unknown: count it, do not write unreadable bytes (the
        # mirror holds readable data only; the original backup stays the evidence)
        st.add("undecoded")
        st["undecoded_files"].append(str(dest))
        return
    else:
        dec, pad_ok = decrypt_blob_checked(key, data)
        dkind = sniff(dec[:4096]) if dec else ""
        if not dkind and dec and dec.endswith(b"\0"):
            # zero-padded instead of PKCS#7: trailing NULs are padding only for text payloads
            # (binary formats such as SQLite are block-aligned and keep their zeros)
            stripped = dec.rstrip(b"\0")
            if sniff(stripped[:4096]) == "text":
                dec, dkind = stripped, "text"
        if dkind:
            st.add("decrypted")
            data, kind = dec, dkind
        elif dec and pad_ok and len(data) >= 48:
            # decrypted with valid padding but in a format we do not recognise (gzip,
            # protobuf, ...): keep the plaintext, and the original next to it in case
            # the padding matched by chance
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(dec)
            dest.with_name(dest.name + ".encrypted").write_bytes(data)
            st.add("decrypted")
            return
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            st.add("undecoded")
            st["undecoded_files"].append(str(dest))
            return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    if kind == "zip" and depth < _ZIP_DEPTH and dest.suffix.lower() not in _NO_UNZIP:
        _unzip(data, dest.with_name(dest.name + ".unzipped"), key, st, depth + 1)


def _unzip(data: bytes, folder: Path, key: Optional[bytes], st: _Stats, depth: int) -> None:
    import io
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return
    st.add("unzipped")
    taken: set = set()
    with z:
        for info in z.infolist():
            if info.is_dir() or info.file_size > _MAX_DECRYPT:
                continue
            # members are often stored with a leading '/' – safe_relpath keeps the name
            # inside *folder* (no root, drive letters or '..') and valid on Windows
            name = re.sub(r"^[A-Za-z]:[\\/]", "", info.filename)    # drop a drive letter
            rel = safe_relpath(name)
            if not rel:
                continue
            if os.path.normcase(rel) in taken:        # Contact.vcf and contact.vcf
                stem, ext = os.path.splitext(rel)
                n = 1
                while os.path.normcase(f"{stem}_{n}{ext}") in taken:
                    n += 1
                rel = f"{stem}_{n}{ext}"
            taken.add(os.path.normcase(rel))
            parts = rel.split("/")
            try:
                member = z.read(info)
            except Exception:
                st.add("errors")
                continue
            try:
                _emit(member, folder.joinpath(*parts), key, st, depth)
            except OSError as e:                      # e.g. a name the target disk refuses
                st.add("errors")
                st.setdefault("error_files", []).append(f"{folder.name}/{'/'.join(parts)}: {e}")


# ── Parsers ──────────────────────────────────────────────────────────────────

def _ts(ms) -> str:
    try:
        v = int(float(ms))
    except (TypeError, ValueError):
        return ""
    if v <= 0:
        return ""
    if v > 10 ** 12:
        v //= 1000
    try:
        return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return ""


CALL_TYPES = {1: "incoming", 2: "outgoing", 3: "missed", 4: "voicemail",
              5: "rejected", 6: "blocked", 7: "answered_externally"}


def calls_from_exml(path: Path) -> list[dict]:
    """<CallLogs><CallLog><number/><date/><duration/><type/><name/>… (values as child
    elements or attributes)."""
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return []
    out = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1].lower() != "calllog":
            continue
        f = {k.lower(): v for k, v in el.attrib.items()}
        for c in el:
            f[c.tag.rsplit("}", 1)[-1].lower()] = (c.text or "").strip()
        t = f.get("type", "")
        out.append({
            "number": f.get("number", ""),
            "name": f.get("name", ""),
            "date": _ts(f.get("date")),
            "duration": (f.get("duration") or "0") + " s",
            "type": CALL_TYPES.get(int(t), t) if t.lstrip("-").isdigit() else t,
        })
    return out


def is_bugle_backup(db: Path) -> bool:
    try:
        conn = sqlite3.connect(sqlite_readonly_uri(db), uri=True)
        try:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return {"messages_backup", "parts_backup", "participants_backup",
            "conversation_participants_backup"} <= names


def _cols(conn, table) -> set:
    return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}


def sms_from_bugle(db: Path) -> list[dict]:
    """Messages from a Google Messages backup database (Smart Switch category GMMESSAGE).

    Direction from message_status (1–99 outgoing, 100–199 incoming, ≥200 system → skipped);
    the other party = participants of the conversation that are not 'self'; group
    conversations list all other parties. Text = text parts joined; other parts are
    listed as attachments (content type)."""
    try:
        conn = sqlite3.connect(sqlite_readonly_uri(db), uri=True)
    except sqlite3.Error:
        return []
    conn.row_factory = sqlite3.Row
    out = []
    try:
        pcols = _cols(conn, "participants_backup")
        mcols = _cols(conn, "messages_backup")
        partcols = _cols(conn, "parts_backup")
        self_expr = "is_self" if "is_self" in pcols else ("(sub_id != -2)" if "sub_id" in pcols else "0")
        people = {}
        for r in conn.execute(f"SELECT * , {self_expr} AS _self FROM participants_backup"):
            d = dict(r)
            num = next((d.get(k) for k in ("send_destination", "normalized_destination",
                                            "display_destination") if d.get(k)), "")
            people[d["_id"]] = {"self": bool(d.get("_self")), "number": str(num or ""),
                                "name": d.get("full_name") or ""}
        conv: dict = {}
        for r in conn.execute("SELECT conversation_id, participant_id FROM conversation_participants_backup"):
            conv.setdefault(r[0], []).append(r[1])
        texts: dict = {}
        atts: dict = {}
        ctype = "content_type" if "content_type" in partcols else "NULL"
        for r in conn.execute(f"SELECT message_id, text, {ctype} AS ct FROM parts_backup ORDER BY _id"):
            if r["text"]:
                texts.setdefault(r["message_id"], []).append(str(r["text"]))
            elif r["ct"] and not str(r["ct"]).startswith("text/"):
                atts.setdefault(r["message_id"], []).append(str(r["ct"]))
        sel = ["_id", "conversation_id", "message_status"]
        sel += [c for c in ("received_timestamp", "sent_timestamp", "read", "protocol")
                if c in mcols]
        for r in conn.execute(f"SELECT {', '.join(sel)} FROM messages_backup ORDER BY _id"):
            d = dict(r)
            status = d.get("message_status")
            try:
                status = int(status)
            except (TypeError, ValueError):
                continue
            if status <= 0 or status >= 200:
                continue
            others = [people[p] for p in conv.get(d["conversation_id"], [])
                      if p in people and not people[p]["self"]]
            if status == 3:
                kind = "draft"
            elif status in (8, 9):
                kind = "failed"
            elif status < 100:
                kind = "outgoing"
            else:
                kind = "incoming"
            rec = {
                "address": ", ".join(o["number"] for o in others if o["number"]),
                "name": ", ".join(o["name"] for o in others if o["name"]),
                "date": _ts(d.get("received_timestamp") or d.get("sent_timestamp")),
                "type": kind,
                "body": "\n".join(texts.get(d["_id"], [])),
                "read": bool(d.get("read")),
            }
            if d.get("sent_timestamp") and kind != "incoming":
                rec["date_sent"] = _ts(d["sent_timestamp"])
            if len(others) > 1:
                rec["group"] = True
            if d.get("protocol"):
                rec["protocol"] = {0: "SMS", 1: "MMS", 2: "RCS"}.get(d["protocol"], str(d["protocol"]))
            if atts.get(d["_id"]):
                rec["attachments"] = ", ".join(atts[d["_id"]])
            out.append(rec)
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return out


def wifi_from_text(path: Path) -> list[dict]:
    """WIFICONFIG payload: wpa_supplicant-style 'network={…}' blocks, optionally followed
    by Android WifiConfigStore XML. Passwords are included (psk / wep_key)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    nets = []
    for block in re.findall(r"network\s*=\s*\{(.*?)\n\s*\}", text, re.S):
        f = dict(re.findall(r"^\s*(\w+)\s*=\s*(.*?)\s*$", block, re.M))
        ssid = _wpa_value(f.get("ssid", ""))
        if not ssid:
            continue
        nets.append({"ssid": ssid, "bssid": "", "type": f.get("key_mgmt", ""),
                     "password": _wpa_value(f.get("psk", "") or f.get("wep_key0", "")),
                     "hidden": f.get("scan_ssid") == "1", "status": "saved"})
    i = text.find("<")
    xml_part = text[i:] if i >= 0 and "<Network" in text[i:] else ""
    if xml_part:
        try:
            root = ET.fromstring(xml_part[: xml_part.rfind(">") + 1])
            for net in root.iter("Network"):
                vals = {e.get("name"): (e.text or "") for e in net.iter("string")}
                ssid = vals.get("SSID", "").strip('"')
                if ssid and not any(n["ssid"] == ssid for n in nets):
                    nets.append({"ssid": ssid, "bssid": "", "type": vals.get("KeyMgmt", ""),
                                 "password": vals.get("PreSharedKey", "").strip('"'),
                                 "status": "saved"})
        except ET.ParseError:
            pass
    return nets


def _wpa_value(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1]
    if re.fullmatch(r"(?:[0-9a-fA-F]{2})+", v) and len(v) != 64:   # hex SSID, not a raw PSK
        try:
            return bytes.fromhex(v).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return v
    return v


def apps_from_applist(path: Path) -> list[dict]:
    """APKFILE/AppList.json: {"Apks": [{ApkPkgName, ApkName, VersionName, InstPkgName,
    LastTimeUsed}]}."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
    except (OSError, ValueError):
        return []
    items = data.get("Apks") if isinstance(data, dict) else data
    out = []
    for a in items or []:
        if not isinstance(a, dict) or not a.get("ApkPkgName"):
            continue
        out.append({"package": a["ApkPkgName"], "name": a.get("ApkName", ""),
                    "version": a.get("VersionName", ""), "installer": a.get("InstPkgName", ""),
                    "last_used": _ts(a.get("LastTimeUsed")), "code_path": "", "installed": ""})
    return out


# Media categories of a mobile-app backup → kind. Files keep the folder layout of the
# phone's storage below the category folder, with '_' appended to the extension
# (20230311_214948.jpg_); *_INFO.json_ manifests hold the metadata.
MEDIA_CATEGORIES = {
    "PHOTO": "photo", "PHOTO_SD": "photo", "PHOTO_ORIGIN": "photo_original",
    "VIDEO": "video", "VIDEO_SD": "video", "VIDEO_ORIGIN": "video_original",
    "MUSIC": "audio", "MUSIC_SD": "audio", "VOICERECORD": "audio",
    "DOCUMENT": "document", "DOCUMENT_SD": "document",
    "ETCFILE": "file", "ETCFOLDER": "file",
}
_STORAGE_PREFIXES = ("/mnt/sdcard/", "/storage/emulated/0/", "/sdcard/")


def _strip_storage(path: str) -> str:
    for pre in _STORAGE_PREFIXES:
        if path.startswith(pre):
            return path[len(pre):]
    return path.lstrip("/")


def _path_key(rel: str) -> str:
    """Comparison key of a relative path: case-insensitive, and without trailing dots /
    spaces of the components (Windows drops them when the backup is copied to a PC)."""
    return "/".join(p.rstrip(". ") for p in rel.split("/")).lower()


def mobile_media(root: Path) -> list[dict]:
    """Media and user files of a mobile-app backup (plain, not encrypted).

    Each item: file (Path in the backup), name (real file name), kind, backup_path
    (relative to the backup root) and – when the category manifest lists the file –
    original_path, taken, modified (local time), size, app (owner package), favorite."""
    try:
        pathmap = json.loads(_mobile_file(root, "pathmap.json").read_text(encoding="utf-8-sig"))
    except (AttributeError, OSError, ValueError):
        pathmap = {}
    if not isinstance(pathmap, dict):
        pathmap = {}
    out: list[dict] = []
    for cat in sorted(os.listdir(root)):
        kind = MEDIA_CATEGORIES.get(cat.upper())
        cdir = root / cat
        if not kind or not cdir.is_dir():
            continue
        files: list = []          # (comparison key of the path without the trailing '_', Path)
        manifests: list[Path] = []
        for dirpath, _dirs, names in os.walk(cdir):
            for n in names:
                p = Path(dirpath) / n
                if n.lower().endswith(("_info.json_", "_info.json")):
                    manifests.append(p)
                    continue
                real = n[:-1] if n.endswith("_") else n
                rel = p.relative_to(cdir).with_name(real).as_posix()
                files.append((_path_key(rel), p))       # keep every file, even equal keys
        meta: dict = {}
        for m in manifests:
            try:
                data = json.loads(m.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            for e in (data.get("files") if isinstance(data, dict) else None) or []:
                if not isinstance(e, dict) or not e.get("FilePath"):
                    continue
                # FilePath = "<PathMap key>/<file name>"; FileName is the file name for
                # photos / videos but the track title for audio
                head, _, tail = str(e["FilePath"]).partition("/")
                folder = pathmap.get(head)
                if not folder or not tail:
                    continue
                orig = folder.rstrip("/") + "/" + tail
                meta[_path_key(_strip_storage(orig))] = (orig, e)
        for rel_l, p in sorted(files, key=lambda kp: (kp[0], str(kp[1]))):
            rel = p.relative_to(cdir)
            name = p.name[:-1] if p.name.endswith("_") else p.name
            item = {"file": p, "name": name, "kind": kind,
                    "backup_path": (Path(cat) / rel).as_posix()}
            hit = meta.get(rel_l)
            if hit:
                orig, e = hit
                item.update({"original_path": orig, "taken": _ts(e.get("Taken")),
                             "modified": _ts(e.get("DateModified")),
                             "modified_ms": e.get("DateModified"),
                             "size": e.get("Length"), "app": e.get("ownerPackageName2", ""),
                             "favorite": bool(e.get("is_favorite"))})
                title = e.get("FileName")
                if title and title != orig.rsplit("/", 1)[-1]:
                    item["title"] = title
            out.append(item)
    # attachments of Google Messages stored next to the message database
    gm = next((root / d for d in os.listdir(root) if d.upper() == "GMMESSAGE"), None)
    if gm is not None and gm.is_dir():
        for n in sorted(os.listdir(gm)):
            p = gm / n
            if p.is_file() and n.lower().startswith("media_"):
                out.append({"file": p, "name": n, "kind": "message_attachment",
                            "backup_path": f"{gm.name}/{n}"})
    return out


def android_path(item: dict) -> str:
    """Original path on the phone of a mobile_media() item: from the manifest when known,
    else derived from the backup layout (storage below the category folder, data/... for
    the *_ORIGIN folders). /mnt/sdcard is written as /storage/emulated/0."""
    p = item.get("original_path") or ""
    if not p:
        rel = item["backup_path"].split("/", 1)[-1]
        if rel.endswith("_"):
            rel = rel[:-1]
        p = "/" + rel if rel.startswith("data/") else "/storage/emulated/0/" + rel
    for pre in ("/mnt/sdcard/", "/sdcard/"):
        if p.startswith(pre):
            p = "/storage/emulated/0/" + p[len(pre):]
    return p


def local_parts(android: str) -> list[str]:
    """Path parts of an Android path usable on Windows (reserved characters and device
    names replaced, trailing dots / spaces removed - Windows would drop them silently,
    no '..' traversal)."""
    rel = safe_relpath(android, backslash_is_separator=False)
    return rel.split("/") if rel else []


_APK_SUFFIXES = (".enc", ".penc", ".fuedata", ".data", ".apk")


def apps_from_apkfile_dir(root: Path) -> list[dict]:
    """Package names from the file names in APKFILE / PREINSTALLAPKFILE (used when the
    encrypted AppList.bk cannot be read): <pkg>.enc, <pkg>.fuedata, <pkg>_split_*.apk."""
    out: dict = {}
    for cat in ("APKFILE", "PREINSTALLAPKFILE"):
        folder = next((root / d for d in os.listdir(root) if d.upper() == cat
                       and (root / d).is_dir()), None)
        if folder is None:
            continue
        for name in os.listdir(folder):
            low = name.lower()
            if not low.endswith(_APK_SUFFIXES):
                continue
            pkg = name.rsplit(".", 1)[0]
            pkg = re.sub(r"_split_.*$", "", pkg)
            if not re.fullmatch(r"[A-Za-z][\w]*(\.[A-Za-z_][\w]*)+", pkg):
                continue
            rec = out.setdefault(pkg, {"package": pkg, "name": "", "version": "",
                                       "installer": "", "last_used": "", "code_path": "",
                                       "installed": "",
                                       "preinstalled": cat == "PREINSTALLAPKFILE"})
            if low.endswith(".fuedata") or low.endswith(".data"):
                rec["has_app_data"] = True
    return sorted(out.values(), key=lambda a: a["package"])


# ── Device activity (mobile-app backups) ─────────────────────────────────────

def is_runestone_file(path: Path) -> bool:
    """RUNESTONE/…/BnR/Database/<table>: Samsung device-intelligence logs (JSON)."""
    return path.parent.name == "Database" and path.parent.parent.name == "BnR"


def runestone_tables(files: list[Path]) -> dict[str, list[dict]]:
    """Rows of the Runestone (Samsung "inference engine") log tables, by table name:
    app_usage, bluetooth_log, charging_log, headset_log, music_playback_log,
    search_keyword_log, setting_change, web_info / web_log, current_place_log,
    smombie_event_monitor (screen use while moving), tpo_context_event, country_info…
    Each file is {"table_name": …, "records": ["<row JSON>", …]}. Times stay as stored
    (ms) next to the device's own local-time strings (*_string / *_text)."""
    out: dict = {}
    for f in files:
        try:
            j = json.loads(f.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(j, dict) or not j.get("table_name") or "records" not in j:
            continue
        rows = []
        for r in j.get("records") or []:
            if isinstance(r, str):
                try:
                    r = json.loads(r)
                except ValueError:
                    continue
            if isinstance(r, dict):
                rows.append(r)
        out.setdefault(str(j["table_name"]), []).extend(rows)
    # names of Bluetooth devices from the dictionaries
    names = {}
    for t in ("all_bluetooth_dictionary", "bluetooth_device_dictionary"):
        for r in out.get(t, []):
            n = r.get("alias") or r.get("name")
            if r.get("address") and n:
                names[r["address"]] = n
    for t in ("bluetooth_log", "all_bluetooth_log"):
        for r in out.get(t, []):
            if r.get("address") in names:
                r.setdefault("device_name", names[r["address"]])
    return out


def runestone_web_history(tables: dict) -> list[dict]:
    """Visited pages: web_log rows joined with web_info (URL, title)."""
    info = {r.get("_id"): r for r in tables.get("web_info", [])}
    out = []
    for r in tables.get("web_log", []):
        i = info.get(r.get("web_info_id"))
        if i and i.get("url"):
            out.append({"type": "history", "url": i["url"], "title": i.get("title", ""),
                        "visits": "", "last_visit": r.get("time_string") or _ts(r.get("time")),
                        "source": "Samsung device logs (Runestone)"})
    return out


def bluetooth_bonded(path: Path) -> list[dict]:
    """Paired Bluetooth devices from BLUETOOTH/bt_config_backup*.xml
    (<BondedDevice><string name="Address">…</string>…)."""
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return []
    out = []
    for dev in root.iter("BondedDevice"):
        f = {}
        for el in dev.iter():
            n = el.get("name")
            if n and el is not dev:
                f[n] = (el.text or "").strip()
        if not f.get("Address"):
            continue
        rec = {"address": f.get("Address", ""), "name": f.get("Name", ""),
               "class": f.get("Class", ""), "bond_state": f.get("BondState", ""),
               "link_type": f.get("LinkType", ""), "date": f.get("Date", ""),
               "paired": _ts(f.get("TimeStamp")) if f.get("TimeStamp", "").isdigit() else f.get("TimeStamp", ""),
               "uuids": f.get("Uuids", "")}
        if f.get("IsDelete") not in (None, "", "0", "false"):
            rec["deleted"] = True
        out.append(rec)
    return out


def alarms_from_exml(path: Path) -> list[dict]:
    """Clock alarms from ALARM/alarm.exml (<Alarms><alarm><alarmtime>730</alarmtime>…)."""
    try:
        root = ET.parse(str(path)).getroot()
    except (ET.ParseError, OSError):
        return []
    out = []
    for a in root.iter("alarm"):
        f = {c.tag: (c.text or "").strip() for c in a}
        t = f.get("alarmtime", "")
        if t.isdigit():                       # HHMM as a number (730 = 07:30)
            f["alarmtime_raw"] = t
            f["alarmtime"] = f"{int(t) // 100:02d}:{int(t) % 100:02d}"
        for k in ("createtime", "alerttime"):
            if f.get(k, "").isdigit():
                f[k] = _ts(f[k])
        out.append(f)
    return out


def clipboard_items(conn: sqlite3.Connection, clip_root: Optional[Path]) -> list[dict]:
    """Clipboard history: text items from BackupClipItem.db (clip_table) and image clips
    stored as clipboard/<time in ms>/clip next to the database – those are not rows of
    the database; each becomes an item with type 'image' and its path in 'file'."""
    out = []
    try:
        conn.row_factory = sqlite3.Row
        for r in conn.execute("SELECT * FROM clip_table ORDER BY time_stamp"):
            d = dict(r)
            out.append({"time": _ts(d.get("time_stamp")), "type": d.get("type"),
                        "text": d.get("text") or "", "uri": d.get("uri") or "",
                        "mime_type": d.get("mime_type") or "", "origin": d.get("origin") or "",
                        "caller_app_uid": d.get("caller_app_uid"), "locked": bool(d.get("locked")),
                        "source": "BackupClipItem.db"})
    except sqlite3.Error:
        pass
    if clip_root is not None:
        for name in sorted(os.listdir(clip_root)):
            f = clip_root / name / "clip"
            if name.isdigit() and f.is_file() and sniff(f.read_bytes()[:4096]) == "media":
                out.append({"time": _ts(name), "type": "image", "text": "", "uri": "",
                            "mime_type": "", "origin": "", "caller_app_uid": None,
                            "locked": False, "source": "clipboard folder", "file": f})
    return out


def samsung_pass_logins(conn: sqlite3.Connection) -> list[dict]:
    """Saved sign-ins of Samsung Pass (easysignin, sclouddata). Passwords protected by
    the TrustZone are not readable – reported as encrypted."""
    out = []
    conn.row_factory = sqlite3.Row
    for table in ("easysignin", "sclouddata"):
        try:
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
        except sqlite3.Error:
            continue
        for r in rows:
            d = dict(r)
            if d.get("deleted"):
                continue
            pw = d.get("password_value")
            readable = isinstance(pw, str) and pw and not d.get("pw_tz_enc") and pw.isprintable()
            out.append({"url": d.get("origin_url") or d.get("host_url") or "",
                        "action_url": d.get("action_url") or "",
                        "username": d.get("username_value") or "",
                        "password": pw if readable else ("(encrypted)" if pw else ""),
                        "source": f"Samsung Pass ({table})"})
    return out


def myfiles_tables(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    """My Files app: recently used files and its index of local files."""
    conn.row_factory = sqlite3.Row
    out = {"recent": [], "files": []}
    try:
        for r in conn.execute("SELECT * FROM recent_files ORDER BY recent_date DESC"):
            d = dict(r)
            out["recent"].append({"name": d.get("name") or "", "path": d.get("_data") or d.get("path") or "",
                                  "mime_type": d.get("mime_type") or "", "app": d.get("package_name") or "",
                                  "used": _ts(d.get("recent_date")), "size": d.get("size"),
                                  "download": bool(d.get("is_download"))})
    except sqlite3.Error:
        pass
    try:
        for r in conn.execute("SELECT * FROM local_files"):
            d = dict(r)
            out["files"].append({"name": d.get("name") or "", "path": d.get("_data") or d.get("path") or "",
                                 "mime_type": d.get("mime_type") or "", "size": d.get("size"),
                                 "modified": _ts(d.get("date_modified")), "hidden": bool(d.get("is_hidden"))})
    except sqlite3.Error:
        pass
    return out


def is_samsung_notes_db(conn: sqlite3.Connection) -> bool:
    try:
        return "strippedContent" in _cols(conn, "sdoc")
    except sqlite3.Error:
        return False


def _note_text(v) -> str:
    """Text of a Samsung Notes column; binary values only when they are readable text."""
    if isinstance(v, bytes):
        try:
            v = v.decode("utf-8")
        except UnicodeDecodeError:
            return ""
        if not v.strip() or not v.replace("\n", "").isprintable():
            return ""
    return str(v).strip() if v else ""


def samsung_notes(conn: sqlite3.Connection) -> list[dict]:
    """Samsung Notes from its database sdoc.db (SAMSUNGNOTE/sdoc.bk →
    SmartSwitchRestoreDB/): title, plain text (strippedContent; text_search as fallback),
    times, folder, flags and attachments (content table). Handwriting is not text –
    'has_handwriting' marks notes whose content is (partly) strokes."""
    conn.row_factory = sqlite3.Row
    out = []
    try:
        cols = _cols(conn, "sdoc")
        cats = {}
        try:
            cats = {r["UUID"]: r["displayName"] for r in conn.execute(
                "SELECT UUID, displayName FROM category_tree")}
        except sqlite3.Error:
            pass
        search = {}
        try:
            search = {r["sdocUUID"]: r["strippedContent"] for r in conn.execute(
                "SELECT sdocUUID, strippedContent FROM text_search")}
        except sqlite3.Error:
            pass
        atts: dict = {}
        try:
            for r in conn.execute("SELECT sdocUUID, mime_type, displayName, size, isDeleted FROM content"):
                atts.setdefault(r["sdocUUID"], []).append(
                    {"name": r["displayName"] or "", "mime_type": r["mime_type"] or "",
                     "size": r["size"], "deleted": bool(r["isDeleted"])})
        except sqlite3.Error:
            pass
        extra = {}
        try:
            extra = {r["UUID"]: dict(r) for r in conn.execute("SELECT * FROM document_extra")}
        except sqlite3.Error:
            pass
        for r in conn.execute("SELECT * FROM sdoc ORDER BY lastModifiedAt DESC"):
            d = dict(r)
            uuid = d.get("UUID")
            text = _note_text(d.get("strippedContent")) or _note_text(search.get(uuid))
            # displayTitle may be a binary structure (01 00 00 … for "no title"):
            # only readable text counts
            title = next((v for v in (_note_text(d.get(k)) for k in
                                      ("title", "displayTitle", "recommendedTitle") if k in cols)
                          if v), "")
            ex = extra.get(uuid, {})
            out.append({
                "title": str(title).strip(), "content": str(text).strip(),
                "created": _ts(d.get("createdAt")), "modified": _ts(d.get("lastModifiedAt")),
                "last_opened": _ts(d.get("lastOpenedAt")),
                "trashed": bool(d.get("isDeleted")) or bool(d.get("recycle_bin_time_moved")),
                "trashed_at": _ts(d.get("recycle_bin_time_moved")),
                "folder": cats.get(d.get("categoryUUID"), ""),
                "favorite": bool(d.get("isFavorite")), "locked": bool(d.get("isLock")),
                "has_handwriting": bool(ex.get("hasStroke")) or bool(d.get("strokeUUID")),
                "has_image": bool(ex.get("hasImage")),
                "file": str(d.get("filePath") or d.get("absolutePath") or "").rsplit("/", 1)[-1],
                "attachments": atts.get(uuid, []),
                "account": d.get("accountName") or "",
                "source": "Samsung Notes (sdoc.db)",
            })
    except sqlite3.Error:
        pass
    return out


def app_actions(path: Path) -> list[dict]:
    """SMART_SUGGESTIONS AppActionUsage.csv: one JSON object per line (app shortcuts /
    actions the phone suggested, with time and target app)."""
    out = []
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        out.append({"time": _ts(o.get("timestamp")),
                    "app": (o.get("softwareApplication") or {}).get("id", ""),
                    "action": (o.get("appAction") or {}).get("id", ""),
                    "url": o.get("url", "")})
    return out


def sbrowser_bookmarks(db: Path) -> list[dict]:
    """Samsung Internet SBrowser.db – BOOKMARKS (not deleted, not folders)."""
    try:
        conn = sqlite3.connect(sqlite_readonly_uri(db), uri=True)
    except sqlite3.Error:
        return []
    out = []
    try:
        cols = {c.upper() for c in _cols(conn, "BOOKMARKS")}
        if not {"URL", "TITLE"} <= cols:
            return []
        where = []
        if "DELETED" in cols:
            where.append("COALESCE(DELETED,0)=0")
        if "FOLDER" in cols:
            where.append("COALESCE(FOLDER,0)=0")
        sql = "SELECT URL, TITLE FROM BOOKMARKS" + (" WHERE " + " AND ".join(where) if where else "")
        for url, title in conn.execute(sql):
            if url:
                out.append({"type": "bookmark", "url": url, "title": title or "",
                            "visits": "", "last_visit": ""})
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return out
