"""
core/backup_importer.py – Import and extraction of data from mobile backups.

Supported formats:
  • Samsung Smart Switch (PC/Mac and mobile-app SD/USB backups; folder / .zip) –
    decrypted (core/smartswitch.py): contacts,
    call log, Google Messages SMS/MMS/RCS, Wi-Fi, apps, Samsung Internet, media
  • Huawei HiSuite / Phone Clone (.hbk = ZIP / folder)
  • MIUI / Xiaomi Backup (.bak proprietary wrapper, AllBackup folder, ZIP)
  • Google Takeout (.zip / folder)
  • Sony Xperia Backup (.bk = ZIP)
  • OnePlus / OxygenOS (.tar.gz / folder)
  • ADB backup (.ab – zlib-deflated tar)

Modules: contacts, SMS/MMS, calls, media, Wi-Fi, calendar, browser history,
notes, installed apps.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import tarfile
import threading
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional
from core.i18n import t


# ── Formats and modules ───────────────────────────────────────────────────────

BACKUP_FORMATS: dict[str, str] = {
    "auto":    "bkp.fmt_auto",
    "samsung": "bkp.fmt_samsung",
    "huawei":  "bkp.fmt_huawei",
    "miui":    "bkp.fmt_miui",
    "takeout": "bkp.fmt_takeout",
    "sony":    "bkp.fmt_sony",
    "oneplus": "bkp.fmt_oneplus",
    "oppo":    "bkp.fmt_oppo",
    "vivo":    "bkp.fmt_vivo",
    "motorola": "bkp.fmt_motorola",
    "lg":      "bkp.fmt_lg",
    "adb":     "bkp.fmt_adb",
}

# Formats that can be imported now. The parsers of the others stay in the code but are
# switched off until they are verified on real backups (shown as "not available yet").
AVAILABLE_FORMATS: frozenset = frozenset({"auto", "samsung"})


def format_available(fmt_key: str) -> bool:
    return fmt_key in AVAILABLE_FORMATS


# OEM detection markers: substrings (lowercase) in archive/file names → format key.
# Checked before the generic Samsung fallback; order within is specific→generic.
_OEM_MARKERS: list[tuple[str, tuple[str, ...]]] = [
    ("oppo",     ("coloros", "heytap", "com.coloros", "com.oppo",
                  "com.heytap", "realme", ".nbr")),
    ("vivo",     ("bbkcloud", "easyshare", ".vivobackup", "com.vivo", "com.bbk")),
    ("motorola", ("motorola", "motomigrate", "com.motorola")),
    ("lg",       ("lgbackup", ".lbf", "com.lge")),
]


def _classify_oem(names) -> str | None:
    """Return an OEM format key if any name matches its markers, else None."""
    lowered = [str(n).lower() for n in names]
    for fmt_key, markers in _OEM_MARKERS:
        if any(m in n for n in lowered for m in markers):
            return fmt_key
    return None

IMPORT_MODULES: dict[str, str] = {
    "bkp_contacts": "bkp.mod_contacts",
    "bkp_sms":      "bkp.mod_sms",
    "bkp_calls":    "bkp.mod_calls",
    "bkp_media":    "bkp.mod_media",
    "bkp_wifi":     "bkp.mod_wifi",
    "bkp_calendar": "bkp.mod_calendar",
    "bkp_browser":  "bkp.mod_browser",
    "bkp_notes":    "bkp.mod_notes",
    "bkp_apps":     "bkp.mod_apps",
    "bkp_activity": "bkp.mod_activity",
}


def _fmt_label(fmt_key: str) -> str:
    """Return the translated format name."""
    i18n_key = BACKUP_FORMATS.get(fmt_key, fmt_key)
    return t(i18n_key) if i18n_key.startswith("bkp.") else i18n_key


def _mod_label(mod_key: str) -> str:
    """Return the translated module name."""
    i18n_key = IMPORT_MODULES.get(mod_key, mod_key)
    return t(i18n_key) if i18n_key.startswith("bkp.") else i18n_key


# ── Result dataclass ──────────────────────────────────────────────────────────

@dataclass
class ImportResult:
    key: str
    ok: bool
    records: int = 0
    error: str = ""
    elapsed: float = 0.0


# ── Helper functions ──────────────────────────────────────────────────────────

def _ts_to_str(ts) -> str:
    """Convert a Unix timestamp (ms or s) to a human-readable string."""
    if not ts:
        return ""
    try:
        v = int(ts)
        if v > 1_000_000_000_000:
            v //= 1000
        return datetime.fromtimestamp(v).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def _chrome_ts(ts) -> str:
    """Convert a WebKit/Chrome timestamp (microseconds since 1601-01-01) to a string."""
    if not ts:
        return ""
    try:
        v = int(ts)
        # WebKit epoch starts 1601-01-01; 11644473600 s between then and Unix epoch
        unix = v / 1_000_000 - 11644473600
        if unix <= 0:
            return ""
        return datetime.fromtimestamp(unix).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def _vcf_lines(text: str) -> list[str]:
    """Unfold vCard lines: RFC folding (leading space) and quoted-printable soft breaks."""
    out: list[str] = []
    for raw in text.splitlines():
        if out and raw[:1] in (" ", "\t") and not raw.strip().upper().startswith(("BEGIN:", "END:")):
            out[-1] += raw[1:]
        elif out and out[-1].endswith("=") and "QUOTED-PRINTABLE" in out[-1].upper():
            out[-1] = out[-1][:-1] + raw.strip()
        else:
            out.append(raw)
    return out


def _vcf_value(key_part: str, val: str) -> str:
    """Decode a vCard value (ENCODING=QUOTED-PRINTABLE / B, CHARSET=…)."""
    params = key_part.upper()
    charset = "utf-8"
    m = re.search(r"CHARSET=([\w-]+)", params)
    if m:
        charset = m.group(1).lower()
    try:
        if "QUOTED-PRINTABLE" in params:
            import quopri
            return quopri.decodestring(val.encode("ascii", "replace")).decode(charset, "replace")
        if "ENCODING=B" in params or "ENCODING=BASE64" in params:
            import base64
            return base64.b64decode(val).decode(charset, "replace")
    except (LookupError, ValueError):
        pass
    return val


def _parse_vcf(text: str) -> list[dict]:
    """Minimal vCard 2.1 / 3.0 file parser."""
    contacts: list[dict] = []
    cur: dict | None = None

    for raw_line in _vcf_lines(text):
        line = raw_line.strip()

        if line.upper() == "BEGIN:VCARD":
            cur = {"name": "", "phone": [], "email": []}
        elif line.upper() == "END:VCARD":
            if cur and (cur["name"] or cur["phone"]):
                contacts.append(cur)
            cur = None
        elif cur is None:
            continue
        elif ":" not in line:
            continue
        else:
            key_part, _, val = line.partition(":")
            val = _vcf_value(key_part, val)
            key_upper = key_part.upper().split(";")[0].split(".")[-1]
            if key_upper == "FN":
                cur["name"] = val.strip()
            elif key_upper == "N" and not cur["name"]:
                parts = val.split(";")
                cur["name"] = " ".join(p.strip() for p in parts[:2] if p.strip())
            elif key_upper == "TEL":
                cur["phone"].append(val.strip())
            elif key_upper == "EMAIL":
                cur["email"].append(val.strip())

    return contacts


# ── Android backup (.ab) – also embedded in MIUI .bak files ───────────────────

AB_MAGIC = b"ANDROID BACKUP\n"
_AB_CHUNK = 1 << 20


class AbPasswordRequired(Exception):
    """The Android backup is encrypted and no password was given."""


class AbWrongPassword(Exception):
    """The Android backup password is wrong."""


def find_ab_offset(path: Path, limit: int = 65536) -> int:
    """Offset of the 'ANDROID BACKUP' header within the first bytes of a file, or -1.

    A plain .ab starts with it (offset 0); a MIUI .bak has its own short text
    header first, followed by a regular Android backup stream.
    """
    try:
        with open(path, "rb") as f:
            head = f.read(limit)
    except OSError:
        return -1
    return head.find(AB_MAGIC)


def ab_is_encrypted(path: Path) -> bool:
    """True if the file contains an Android backup stream encrypted with a password."""
    off = find_ab_offset(path)
    if off < 0:
        return False
    try:
        with open(path, "rb") as f:
            f.seek(off)
            lines = [f.readline() for _ in range(4)]
        return lines[3].strip() not in (b"none", b"")
    except OSError:
        return False


def _aes_cbc_decrypt_unpad(key: bytes, iv: bytes, data: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    raw = dec.update(data) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return unpadder.update(raw) + unpadder.finalize()


def extract_android_backup(src: Path, offset: int, tar_out: Path,
                           password: str = "",
                           stopped: Optional[Callable[[], bool]] = None) -> dict:
    """Convert an Android backup stream (at `offset` in `src`) into a plain tar file.

    Format (Android BackupManagerService):
        ANDROID BACKUP\\n <version>\\n <compressed 0|1>\\n <encryption none|AES-256>\\n
        [AES-256 only: user salt hex, checksum salt hex, PBKDF2 rounds,
                       user key IV hex, encrypted master key blob hex – one per line]
        body = [AES-256-CBC(master key)] ( [zlib deflate] ( tar ) )

    The password key is PBKDF2-HMAC-SHA1(password, user salt, rounds, 32 bytes)
    (UTF-8 password bytes for format version ≥ 2, low 8 bits per char for v1);
    it decrypts the blob [len][master IV][len][master key][len][checksum].
    The body is processed in chunks, so multi-GB backups do not need much memory.
    Raises AbPasswordRequired / AbWrongPassword / ValueError.
    """
    import hashlib
    with open(src, "rb") as f:
        f.seek(offset)
        if f.readline() != AB_MAGIC:
            raise ValueError("not an Android backup stream")
        try:
            version = int(f.readline().strip() or b"0")
        except ValueError:
            version = 0
        compressed = f.readline().strip() == b"1"
        encryption = f.readline().strip().decode("ascii", "replace")

        decryptor = unpadder = None
        if encryption == "AES-256":
            try:
                user_salt = bytes.fromhex(f.readline().strip().decode())
                f.readline()                                   # checksum salt (not needed)
                rounds = int(f.readline().strip())
                user_iv = bytes.fromhex(f.readline().strip().decode())
                mk_blob = bytes.fromhex(f.readline().strip().decode())
            except ValueError as e:
                raise ValueError(f"damaged encryption header: {e}")
            if not password:
                raise AbPasswordRequired()
            if version >= 2:
                pw = password.encode("utf-8")
            else:
                pw = bytes(ord(c) & 0xFF for c in password)
            user_key = hashlib.pbkdf2_hmac("sha1", pw, user_salt, rounds, 32)
            try:
                blob = _aes_cbc_decrypt_unpad(user_key, user_iv, mk_blob)
                iv_len = blob[0]
                mk_iv = blob[1:1 + iv_len]
                mk_len = blob[1 + iv_len]
                mk = blob[2 + iv_len:2 + iv_len + mk_len]
            except (ValueError, IndexError):
                raise AbWrongPassword()
            if iv_len != 16 or mk_len != 32 or len(mk) != 32:
                raise AbWrongPassword()
            from cryptography.hazmat.primitives import padding
            from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
            decryptor = Cipher(algorithms.AES(mk), modes.CBC(mk_iv)).decryptor()
            unpadder = padding.PKCS7(128).unpadder()
        elif encryption not in ("none", ""):
            raise ValueError(f"unsupported encryption: {encryption}")

        inflater = None
        first = True
        with open(tar_out, "wb") as out:
            while True:
                if stopped and stopped():
                    raise ValueError("stopped")
                chunk = f.read(_AB_CHUNK)
                if not chunk:
                    break
                if decryptor:
                    chunk = unpadder.update(decryptor.update(chunk))
                if compressed and chunk:
                    if first:
                        # Android writes a zlib stream (header 0x78); accept raw deflate too
                        inflater = zlib.decompressobj() if chunk[0] == 0x78 else zlib.decompressobj(-15)
                        first = False
                    chunk = inflater.decompress(chunk)
                out.write(chunk)
            tail = b""
            if decryptor:
                try:
                    tail = unpadder.update(decryptor.finalize()) + unpadder.finalize()
                except ValueError:
                    raise ValueError("damaged backup (decryption padding)")
            if compressed:
                if inflater is None:
                    inflater = zlib.decompressobj() if tail[:1] == b"\x78" else zlib.decompressobj(-15)
                tail = inflater.decompress(tail) + inflater.flush()
            out.write(tail)
    return {"version": version, "compressed": compressed, "encryption": encryption or "none"}


def safe_extract_tar(tar: tarfile.TarFile, dest: str) -> int:
    """Extract a tar from an untrusted backup without path traversal or links
    pointing outside `dest` (tarfile 'data' filter). Members that cannot be
    extracted safely are skipped. Returns the number of extracted members."""
    n = 0
    use_filter = hasattr(tarfile, "data_filter")
    for member in tar:
        try:
            if use_filter:
                tar.extract(member, dest, filter="data")
            else:
                name = member.name.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/") or member.issym() or member.islnk():
                    continue
                tar.extract(member, dest)
            n += 1
        except Exception:
            continue
    return n


def _open_db(path: Path) -> Optional[sqlite3.Connection]:
    try:
        conn = sqlite3.connect(str(path))
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def _safe_query(conn: sqlite3.Connection, sql: str, params=()) -> list:
    try:
        return conn.execute(sql, params).fetchall()
    except Exception:
        return []


# Files of a Smart Switch backup folder that a user may pick instead of the folder:
# the info files of the phone app (SD card / USB) and of Smart Switch PC / Mac
_SS_ENTRY_FILES = ("smartswitchbackup.bk", "smartswitchbackup.enc", "smartswitchbackupinf.bk",
                   "smartswitchbackupinfo.bk", "smartswitchbackup.json", "backuphistoryinfo.xml")


def smartswitch_folder(path) -> Path:
    """The backup folder when *path* is the info file of a Smart Switch backup (the data
    are in the category folders next to it, the .bk file alone holds only the device
    and category details); otherwise *path* unchanged."""
    p = Path(path)
    if str(path) and p.name.lower() in _SS_ENTRY_FILES and p.is_file():
        return p.parent
    return p


def _human_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} TB"


# ── Main class ────────────────────────────────────────────────────────────────

class BackupImporter:
    def __init__(self, backup_path: str, output_dir: str, fmt: str = "auto",
                 password: str = "", export_formats=(), android_structure: bool = False,
                 allow_no_password: bool = False, hash_source: bool = True):
        self.backup_path = smartswitch_folder(backup_path)
        # SHA-256 of every source file before anything is read (source_manifest.json)
        self.hash_source = bool(hash_source)
        # SHA-256 of source files already read whole by a module (media copy):
        # normcase path → (size, sha256); the source manifest does not read them again
        self._src_hashes: dict[str, tuple[int, str]] = {}
        self.output_dir = Path(output_dir)
        # extra copies of the JSON tables (csv / xlsx / html), see core.export_formats
        self.export_formats = tuple(export_formats or ())
        # also lay the files out like on the phone (output/android_fs/...)
        self.android_structure = bool(android_structure)
        self.fmt = fmt
        self.password = password          # for encrypted Android / MIUI / Smart Switch backups
        # Smart Switch backup with a password but none given: read only its plain parts
        # (otherwise the import stops and asks for the password)
        self.allow_no_password = allow_no_password
        self._tmp: str | None = None
        self._extracted_root: Path | None = None
        self._extra_roots: list[Path] = []   # e.g. unwrapped MIUI .bak contents
        self._media_roots: list[Path] = []   # original Smart Switch roots (plain media)
        self.smartswitch_info: dict = {}
        self._ss_category_stats: dict = {}     # backup root → per-category counters
        self.detected_format: str = ""
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def _stopped(self) -> bool:
        return self._stop_event.is_set()

    def _ss_password_roots(self) -> list:
        """Smart Switch backup roots in the chosen folder that need a backup password."""
        from core import smartswitch as ss
        p = self.backup_path
        if not p.is_dir():
            return []
        return [r for r in ss.find_roots(p) if ss.mobile_needs_password(r)]

    def needs_password(self) -> bool:
        """True if the backup is encrypted with a password: Android/MIUI backup or a
        Smart Switch backup made with a backup password."""
        p = self.backup_path
        try:
            if p.is_file():
                return ab_is_encrypted(p)
            if self._ss_password_roots():
                return True
            if p.is_dir():
                # MIUI AllBackup folder: all per-app .bak files share the password
                for bak in p.rglob("*.bak"):
                    return ab_is_encrypted(bak)
        except OSError:
            pass
        return False

    def check_password(self, password: str) -> Optional[bool]:
        """Whether *password* opens the Smart Switch backup(s) of the chosen folder;
        None when it cannot be checked before the import (other formats, archives)."""
        from core import smartswitch as ss
        try:
            roots = self._ss_password_roots()
        except OSError:
            return None
        if not roots:
            return None
        return all(ss.mobile_key(r, password) is not None for r in roots)

    # ── Format detection ──────────────────────────────────────────────────────

    def detect_format(self) -> str:
        p = self.backup_path
        suffix = p.suffix.lower()

        if suffix == ".ab":
            return "adb"
        if suffix == ".hbk":
            return "huawei"
        if suffix == ".bk":
            return "sony"
        if suffix == ".bak":
            return "miui"
        if suffix == ".lbf":
            return "lg"
        if suffix == ".nbr":
            return "oppo"

        if suffix == ".zip" or (p.is_file() and zipfile.is_zipfile(str(p))):
            return self._detect_zip(p)

        if suffix in (".gz", ".tar", ".tgz") or (p.is_file() and tarfile.is_tarfile(str(p))):
            return self._detect_tar(p)

        if p.is_dir():
            return self._detect_folder(p)

        return "unknown"

    def _detect_zip(self, path: Path) -> str:
        try:
            with zipfile.ZipFile(str(path)) as z:
                names = [n.lower() for n in z.namelist()]
        except Exception:
            return "samsung"

        if any(n.endswith("backuphistoryinfo.xml") for n in names):
            return "samsung"
        from core import smartswitch as ss
        if any(n.rsplit("/", 1)[-1] in ss.MOBILE_MARKERS for n in names):
            return "samsung"
        if any("takeout/" in n for n in names):
            return "takeout"
        if any("miui/apps" in n or "descript.xml" in n for n in names):
            return "miui"
        oem = _classify_oem(names)
        if oem:
            return oem
        if any("calllogs.xml" in n or "sms.xml" in n for n in names):
            return "huawei"
        if any(n.endswith(".vcf") and ("contact" in n) for n in names):
            return "huawei"
        # Samsung SmartSwitch markers
        if any(self._is_samsung_name(n) for n in names):
            return "samsung"
        if any("contacts2.db" in n or "mmssms.db" in n for n in names):
            return "samsung"
        if any("sony" in n or "xperia" in n for n in names):
            return "sony"
        return "samsung"

    @staticmethod
    def _is_samsung_name(n: str) -> bool:
        """Heuristic match for Samsung SmartSwitch file/folder names."""
        n = n.lower()
        return (
            n.endswith(".spb") or n.endswith(".sdoc") or n.endswith(".sdocx")
            or "smartswitch" in n or "sec.android" in n or "sbrowser" in n
            or any(f"/{cat}/" in f"/{n}/" for cat in (
                "contact", "calllog", "message", "memo", "snote"))
        )

    def _detect_tar(self, path: Path) -> str:
        try:
            with tarfile.open(str(path)) as t:
                names = [m.name.lower() for m in t.getmembers()[:50]]
        except Exception:
            return "oneplus"

        if any("miui" in n for n in names):
            return "miui"
        oem = _classify_oem(names)
        if oem:
            return oem
        if any("oneplus" in n or "oxygen" in n for n in names):
            return "oneplus"
        return "oneplus"

    def _detect_folder(self, path: Path) -> str:
        try:
            children = {c.name.lower() for c in path.iterdir()}
        except Exception:
            return "unknown"

        if "takeout" in children:
            return "takeout"
        from core import smartswitch as ss
        if ss.find_roots(path, max_depth=3):
            return "samsung"
        if any(n.endswith(".hbk") for n in children):
            return "huawei"
        # MIUI local backup: AllBackup folder has descript.xml + per-app .bak files
        if "miui" in children or "descript.xml" in children:
            return "miui"
        if any(n.endswith(".bak") for n in children) and not any(
                n.endswith(".vcf") for n in children):
            return "miui"
        oem = _classify_oem(children)
        if oem:
            return oem
        if any(n in children for n in ("calllogs.xml", "sms.xml", "contacts.vcf")):
            return "huawei"
        # Samsung SmartSwitch category folders / markers
        samsung_cats = {"contact", "calllog", "message", "memo", "snote",
                        "calendar", "apkfile"}
        if children & samsung_cats or "info.xml" in children:
            return "samsung"
        if any("contacts2.db" in n or "mmssms.db" in n for n in children):
            return "samsung"
        if any(n.endswith((".vcf", ".spb", ".sdoc", ".sdocx")) for n in children):
            return "samsung"
        return "unknown"

    # ── Backup extraction ─────────────────────────────────────────────────────

    def _ensure_extracted(self, log: Callable) -> bool:
        ok = self._ensure_extracted_raw(log)
        if ok and self.detected_format == "samsung":
            self._decrypt_smartswitch(log)
        return ok

    def _decrypt_smartswitch(self, log: Callable) -> None:
        """Decrypt every Smart Switch backup root into <output>/smartswitch_decrypted/ and
        search that readable mirror instead of the encrypted original."""
        from core import smartswitch as ss
        roots = ss.find_roots(self._extracted_root) if self._extracted_root else []
        if not roots:
            return
        # a backup made with a password: never mirror it half-decrypted without asking
        for root in roots:
            if ss.mobile_needs_password(root):
                if not self.password:
                    if self.allow_no_password:
                        continue
                    raise AbPasswordRequired()
                if ss.mobile_key(root, self.password) is None:
                    raise AbWrongPassword()
        base = self.output_dir / "smartswitch_decrypted"
        decrypted: list[Path] = []
        for i, root in enumerate(roots):
            dest = base / (root.name if len(roots) == 1 else f"{i + 1}_{root.name}")
            log(t("bkp.log_ss_decrypt").format(p=root))
            try:
                st = ss.decrypt_backup(root, dest, log, stopped=self._stopped,
                                       password=self.password)
            except ss.SmartSwitchError as e:
                log("  ✗ " + t("bkp.log_ss_unsupported").format(e=e))
                continue
            except Exception as e:
                log(f"  ✗ {e}")
                continue
            info = ss.backup_info(root, self.password)
            info["decrypted_to"] = str(dest)
            if self.password and ss.is_mobile_root(root) and ss.mobile_needs_password(root):
                info["password_protected"] = True
                log("  🔑 " + t("bkp.log_ss_password"))
            info["stats"] = {k: v for k, v in st.items() if not isinstance(v, (list, dict))}
            self._ss_category_stats[str(root)] = st.get("per_category", {})
            info["undecoded_files"] = st.get("undecoded_files", [])[:200]
            if st.get("error_files"):
                info["error_files"] = st["error_files"][:200]
                log("  ⚠ " + t("bkp.log_ss_errors").format(n=st.get("errors", 0)))
            self.smartswitch_info[str(root)] = info
            if st.get("no_key"):
                cats = st.get("encrypted_categories", [])
                info["encrypted_categories"] = cats
                log("  ⚠ " + t("bkp.log_ss_mobile_nokey").format(
                    cats=", ".join(cats) or "–"))
            elif st.get("undecoded") and not st.get("decrypted"):
                log("  ⚠ " + t("bkp.log_ss_nothing"))
            decrypted.append(dest)
            self._media_roots.append(root)
        if decrypted:
            if len(decrypted) == 1:
                self._extracted_root = decrypted[0]
            else:
                self._extracted_root = base
            # the original (encrypted) tree is no longer searched – only its plain media

    def _ensure_extracted_raw(self, log: Callable) -> bool:
        if self._extracted_root:
            return True

        p = self.backup_path
        suffix = p.suffix.lower()

        if p.is_dir():
            self._extracted_root = p
            log(t("bkp.log_source_dir").format(p=p))
            if self.detected_format == "miui":
                self._unwrap_miui_baks(log)
            return True

        # intermediate files stay inside the user-chosen output folder (never system temp)
        self._tmp = str(self._work_dir("extract"))

        try:
            if suffix == ".ab":
                log(t("bkp.log_extract_ab"))
                return self._extract_ab(p, self._tmp, log)

            if zipfile.is_zipfile(str(p)):
                log(t("bkp.log_extract_zip"))
                with zipfile.ZipFile(str(p)) as z:
                    z.extractall(self._tmp)
                self._extracted_root = Path(self._tmp)
                if self.detected_format == "miui":
                    self._unwrap_miui_baks(log)
                return True

            if suffix in (".gz", ".tar", ".tgz") or tarfile.is_tarfile(str(p)):
                log(t("bkp.log_extract_tar"))
                with tarfile.open(str(p)) as tar:
                    safe_extract_tar(tar, self._tmp)
                self._extracted_root = Path(self._tmp)
                return True

            # Proprietary single-file wrappers (MIUI .bak, OPPO .nbr, LG .lbf):
            # custom header + an embedded gzip/tar/zip stream we scan for.
            if suffix in (".bak", ".nbr", ".lbf"):
                log(t("bkp.log_extract_miui"))
                dest = Path(self._tmp)
                if self._unwrap_one_bak(p, dest, log):
                    self._extracted_root = dest
                    return True
                log(t("bkp.log_miui_fail"))
                return False

            log(t("bkp.log_unsupported_fmt").format(suffix=suffix))
            return False

        except (AbPasswordRequired, AbWrongPassword):
            raise
        except Exception as e:
            log(t("bkp.log_extract_err").format(e=e))
            return False

    # ── MIUI / Xiaomi .bak unwrapping ──────────────────────────────────────────

    def _unwrap_miui_baks(self, log: Callable) -> None:
        """Unwrap every MIUI per-app .bak under the extracted roots into a temp dir."""
        baks = self._find_files("*.bak")
        if not baks:
            return
        unwrap_root = self._work_dir("miui")
        self._extra_roots.append(unwrap_root)
        done = 0
        for bak in baks:
            if self._stopped():
                break
            dest = unwrap_root / bak.stem
            dest.mkdir(parents=True, exist_ok=True)
            if self._unwrap_one_bak(bak, dest, log):
                done += 1
        if done:
            log(t("bkp.log_miui_unwrapped").format(n=done))

    def _unwrap_one_bak(self, bak_path: Path, dest: Path, log: Callable) -> bool:
        """
        Extract a MIUI .bak (also tried for OPPO .nbr / LG .lbf).
        MIUI .bak = short MIUI text header followed by a regular Android backup
        stream ("ANDROID BACKUP", zlib-compressed tar, optionally AES-256
        encrypted). Other wrappers are tried by scanning for gzip / zip / tar.
        """
        import io
        import gzip
        off = find_ab_offset(bak_path)
        if off >= 0:
            tar_path = dest / "_backup.tar"
            extract_android_backup(bak_path, off, tar_path, self.password, self._stopped)
            with tarfile.open(str(tar_path)) as tar:
                safe_extract_tar(tar, str(dest))
            tar_path.unlink(missing_ok=True)
            return True

        try:
            raw = bak_path.read_bytes()
        except OSError:
            return False

        # 1) gzip member (tar.gz) – most common for MIUI app backups
        gz = raw.find(b"\x1f\x8b\x08")
        if gz >= 0:
            try:
                data = gzip.GzipFile(fileobj=io.BytesIO(raw[gz:])).read()
                with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                    safe_extract_tar(tar, str(dest))
                return True
            except Exception:
                pass

        # 2) embedded ZIP
        pk = raw.find(b"PK\x03\x04")
        if pk >= 0:
            try:
                with zipfile.ZipFile(io.BytesIO(raw[pk:])) as z:
                    z.extractall(str(dest))
                return True
            except Exception:
                pass

        # 3) plain tar (ustar magic lives at offset 257 within a 512-byte block)
        ustar = raw.find(b"ustar")
        if ustar >= 0:
            start = max(0, ustar - 257)
            try:
                with tarfile.open(fileobj=io.BytesIO(raw[start:])) as tar:
                    safe_extract_tar(tar, str(dest))
                return True
            except Exception:
                pass

        return False

    def _extract_ab(self, ab_path: Path, out_dir: str, log: Callable) -> bool:
        """Extract an ADB backup (.ab) – header + (encrypted) zlib-compressed tar."""
        tar_path = os.path.join(out_dir, "_backup.tar")
        try:
            if ab_is_encrypted(ab_path):
                log(t("bkp.log_ab_encrypted"))
            log(t("bkp.log_decompress"))
            extract_android_backup(ab_path, 0, Path(tar_path), self.password, self._stopped)

            log(t("bkp.log_extract_tar2"))
            with tarfile.open(tar_path) as tar:
                safe_extract_tar(tar, out_dir)
            os.remove(tar_path)

            self._extracted_root = Path(out_dir)
            return True
        except (AbPasswordRequired, AbWrongPassword):
            raise
        except Exception as e:
            log(t("bkp.log_ab_err").format(e=e))
            return False

    def _hash_source(self, log: Callable) -> Optional[dict]:
        """SHA-256 of every file of the source backup, written to source_manifest.json
        (the backup can later be shown to be the one that was imported). The output
        folder and TEMP work folders inside the source are left out. Files a module has
        already read whole (the media copy) keep the SHA-256 computed then, so a large
        backup is not read twice. None if stopped."""
        import hashlib
        src = self.backup_path
        out_dir = os.path.normcase(os.path.abspath(self.output_dir))
        files: list[tuple[str, Path]] = []
        if src.is_file():
            files.append((src.name, src))
        else:
            for dirpath, dirs, names in os.walk(src):
                dirs[:] = sorted(d for d in dirs
                                 if d != "TEMP" and os.path.normcase(os.path.abspath(
                                     os.path.join(dirpath, d))) != out_dir)
                for n in names:
                    full = Path(dirpath) / n
                    files.append((full.relative_to(src).as_posix(), full))
        files.sort(key=lambda x: x[0])
        sizes = {}
        for rel, full in files:
            try:
                sizes[rel] = full.stat().st_size
            except OSError:
                sizes[rel] = 0
        known = {rel: self._src_hashes[k] for rel, full in files
                 if (k := os.path.normcase(os.path.abspath(full))) in self._src_hashes
                 and self._src_hashes[k][0] == sizes[rel]}
        total = sum(v for rel, v in sizes.items() if rel not in known)
        log(t("bkp.log_hash_start").format(n=len(files) - len(known), size=_human_bytes(total)))
        if known:
            log(t("bkp.log_hash_reused").format(
                n=len(known), size=_human_bytes(sum(sizes[r] for r in known))))
        entries, combined, done_b, next_pct = [], hashlib.sha256(), 0, 10
        for rel, full in files:
            if rel in known:
                sha = known[rel][1]
                entries.append({"path": rel, "size": sizes[rel], "sha256": sha})
                combined.update(sha.encode("ascii"))
                continue
            h = hashlib.sha256()
            try:
                with open(full, "rb") as f:
                    while True:
                        if self._stopped():
                            return None
                        block = f.read(1 << 22)
                        if not block:
                            break
                        h.update(block)
                        done_b += len(block)
                        while total and next_pct <= 90 and done_b * 100 // total >= next_pct:
                            log(t("bkp.log_hash_progress").format(pct=next_pct))
                            next_pct += 10
            except OSError as e:
                log(f"  ✗ {rel}: {e}")
                entries.append({"path": rel, "size": sizes[rel], "sha256": "", "error": str(e)})
                continue
            entries.append({"path": rel, "size": sizes[rel], "sha256": h.hexdigest()})
            combined.update(h.hexdigest().encode("ascii"))
        manifest = {
            "source": str(src),
            "generated": datetime.now().isoformat(timespec="seconds"),
            "algorithm": "SHA-256",
            "file_count": len(entries),
            "total_bytes": sum(sizes.values()),
            "unreadable": sum(1 for e in entries if e.get("error")),
            # SHA-256 over the per-file SHA-256 values in path order (the same scheme
            # as evidence_manifest.json)
            "aggregate_sha256": combined.hexdigest(),
            "files": entries,
        }
        (self.output_dir / "source_manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        log(t("bkp.log_hash_done").format(sha=manifest["aggregate_sha256"]))
        return {k: manifest[k] for k in ("algorithm", "file_count", "total_bytes",
                                         "unreadable", "aggregate_sha256", "generated")}

    def _work_dir(self, name: str) -> Path:
        """Empty working folder <output>/TEMP/<name> for intermediate files (removed by
        cleanup); system temp folders are never used for case data."""
        d = self.output_dir / "TEMP" / name
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        return d

    def cleanup(self):
        if self._tmp and os.path.isdir(self._tmp):
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
        for root in self._extra_roots:
            shutil.rmtree(str(root), ignore_errors=True)
        self._extra_roots = []
        self._extracted_root = None
        # the TEMP work folder holds only intermediate copies (archives, databases)
        if str(self.output_dir) not in ("", "."):
            shutil.rmtree(self.output_dir / "TEMP", ignore_errors=True)

    # ── File search ───────────────────────────────────────────────────────────

    def _find_files(self, *patterns: str) -> list[Path]:
        roots = [r for r in ([self._extracted_root] + self._extra_roots) if r]
        if not roots:
            return []
        result: list[Path] = []
        seen: set = set()
        for root in roots:
            for pattern in patterns:
                for p in root.rglob(pattern):
                    # patterns differing only in case match the same file on Windows
                    k = os.path.normcase(str(p))
                    if k not in seen and p.is_file():
                        seen.add(k)
                        result.append(p)
        return result

    def _find_db(self, *names: str) -> Path | None:
        for name in names:
            for f in self._find_files(name):
                if f.stat().st_size > 100:
                    return f
        return None

    # ── Parsers: Contacts ─────────────────────────────────────────────────────

    def _contacts_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        contacts: list[dict] = []
        try:
            # Standard Android contacts2.db
            rows = _safe_query(conn, """
                SELECT r.display_name, d.data1, d.mimetype_id
                FROM raw_contacts r
                JOIN data d ON d.raw_contact_id = r._id
                WHERE d.data1 IS NOT NULL
            """)
            grouped: dict[str, dict] = {}
            for row in rows:
                name = (row["display_name"] or "").strip()
                val = (row["data1"] or "").strip()
                mime = row["mimetype_id"]
                if name not in grouped:
                    grouped[name] = {"name": name, "phone": [], "email": []}
                if mime in (5, 7):    # vnd.android.cursor.item/phone_v2
                    grouped[name]["phone"].append(val)
                elif mime in (1,):    # vnd.android.cursor.item/email_v2
                    grouped[name]["email"].append(val)
            contacts = list(grouped.values())

            if not contacts:
                # Simplified schema (some backup formats)
                rows2 = _safe_query(conn, """
                    SELECT display_name, data1
                    FROM view_data
                    WHERE data1 IS NOT NULL
                    LIMIT 5000
                """)
                for row in rows2:
                    contacts.append({
                        "name": (row[0] or "").strip(),
                        "phone": [(row[1] or "").strip()],
                        "email": [],
                    })
        finally:
            conn.close()
        return contacts

    def _contacts_from_vcf(self, vcf: Path) -> list[dict]:
        try:
            return _parse_vcf(vcf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return []

    def _contacts_from_huawei_xml(self, xml: Path) -> list[dict]:
        contacts: list[dict] = []
        try:
            root = ET.parse(str(xml)).getroot()
            for contact in root.iter("contact"):
                name = (contact.findtext("name") or contact.get("name", "")).strip()
                phones = [
                    (p.text or p.get("value", "")).strip()
                    for p in contact.findall(".//phone")
                ]
                emails = [
                    (e.text or e.get("value", "")).strip()
                    for e in contact.findall(".//email")
                ]
                if name or phones:
                    contacts.append({"name": name, "phone": phones, "email": emails})
        except Exception:
            pass
        return contacts

    # ── Parsers: SMS ──────────────────────────────────────────────────────────

    def _sms_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        sms: list[dict] = []
        try:
            rows = _safe_query(conn, """
                SELECT address, date, type, body, read
                FROM sms
                ORDER BY date DESC
                LIMIT 10000
            """)
            for row in rows:
                sms.append({
                    "address": (row["address"] or "").strip(),
                    "date":    _ts_to_str(row["date"]),
                    "type":    "outgoing" if row["type"] == 2 else "incoming",
                    "body":    (row["body"] or "").strip(),
                    "read":    bool(row["read"]),
                })
        finally:
            conn.close()
        return sms

    def _sms_from_xml(self, xml: Path) -> list[dict]:
        """Huawei / standard XML SMS format."""
        sms: list[dict] = []
        try:
            root = ET.parse(str(xml)).getroot()
            for item in root.iter("sms"):
                sms.append({
                    "address": item.get("address", ""),
                    "date":    _ts_to_str(item.get("date", "")),
                    "type":    "outgoing" if item.get("type") == "2" else "incoming",
                    "body":    item.get("body", ""),
                    "read":    item.get("read", "1") == "1",
                })
        except Exception:
            pass
        return sms

    def _sms_from_json(self, json_path: Path) -> list[dict]:
        """Google Takeout / JSON SMS format."""
        sms: list[dict] = []
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            items = data if isinstance(data, list) else data.get("messages", data.get("sms", []))
            for item in items:
                # Only SMS-like items – skip e.g. Google Chat / Hangouts messages
                if not isinstance(item, dict) or not (
                        item.get("address") or item.get("sender_name") or item.get("phoneNumber")):
                    continue
                sms.append({
                    "address": item.get("sender_name") or item.get("address", ""),
                    "date":    item.get("date", "") or _ts_to_str(item.get("timestamp", "")),
                    "type":    item.get("type", ""),
                    "body":    item.get("text") or item.get("body", ""),
                    "read":    True,
                })
        except Exception:
            pass
        return sms

    # ── Parsers: Calls ────────────────────────────────────────────────────────

    _CALL_TYPE_MAP = {1: "incoming", 2: "outgoing", 3: "missed",
                      4: "missed", 5: "rejected"}

    def _calls_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        calls: list[dict] = []
        try:
            rows = _safe_query(conn, """
                SELECT number, date, duration, type, name
                FROM calls
                ORDER BY date DESC
                LIMIT 5000
            """)
            for row in rows:
                calls.append({
                    "number":   (row["number"] or "").strip(),
                    "name":     (row["name"] or "").strip(),
                    "date":     _ts_to_str(row["date"]),
                    "duration": str(row["duration"] or 0) + " s",
                    "type":     self._CALL_TYPE_MAP.get(row["type"], str(row["type"])),
                })
        finally:
            conn.close()
        return calls

    def _calls_from_xml(self, xml: Path) -> list[dict]:
        calls: list[dict] = []
        try:
            root = ET.parse(str(xml)).getroot()
            for call in root.iter("call"):
                t_raw = call.get("type", "")
                calls.append({
                    "number":   call.get("number", ""),
                    "name":     call.get("name", ""),
                    "date":     _ts_to_str(call.get("date", "")),
                    "duration": call.get("duration", "0") + " s",
                    "type":     self._CALL_TYPE_MAP.get(int(t_raw) if t_raw.isdigit() else 0, t_raw),
                })
        except Exception:
            pass
        return calls

    def _calls_from_json(self, json_path: Path) -> list[dict]:
        calls: list[dict] = []
        try:
            data = json.loads(json_path.read_text(encoding="utf-8"))
            items = data if isinstance(data, list) else data.get("calls", [])
            type_map = {
                "INCOMING_TYPE": "incoming",
                "OUTGOING_TYPE": "outgoing",
                "MISSED_TYPE":   "missed",
            }
            for item in items:
                calls.append({
                    "number":   item.get("phoneNumber") or item.get("number", ""),
                    "name":     item.get("formattedNumber") or item.get("name", ""),
                    "date":     item.get("startTime") or _ts_to_str(item.get("date", "")),
                    "duration": str(item.get("duration", "0")) + " s",
                    "type":     type_map.get(item.get("type", ""), item.get("type", "")),
                })
        except Exception:
            pass
        return calls

    # ── Parsers: Wi-Fi ────────────────────────────────────────────────────────

    def _wifi_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        nets: list[dict] = []
        for table in ("wifi_settings", "network_list", "configured_networks"):
            rows = _safe_query(conn, f"SELECT * FROM {table} LIMIT 500")
            if rows:
                for row in rows:
                    d = dict(row)
                    nets.append({
                        "ssid":    d.get("ssid", d.get("SSID", "")),
                        "bssid":   d.get("bssid", d.get("BSSID", "")),
                        "type":    d.get("key_mgmt", d.get("keymgmt", "")),
                        "status":  "saved",
                    })
                break
        conn.close()
        return nets

    def _wifi_from_xml(self, xml: Path) -> list[dict]:
        """WifiConfigStore.xml (Android 10+)."""
        nets: list[dict] = []
        try:
            root = ET.parse(str(xml)).getroot()
            for net in root.iter("Network"):
                ssid = ""
                key_mgmt = ""
                for elem in net.iter("string"):
                    if elem.get("name") == "SSID":
                        ssid = (elem.text or "").strip('"')
                    elif elem.get("name") == "KeyMgmt":
                        key_mgmt = elem.text or ""
                if ssid:
                    nets.append({"ssid": ssid, "bssid": "", "type": key_mgmt, "status": "saved"})
        except Exception:
            pass
        return nets

    # ── Parsers: Calendar ─────────────────────────────────────────────────────

    def _calendar_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        events: list[dict] = []
        try:
            rows = _safe_query(conn, """
                SELECT title, description, dtstart, dtend, eventLocation
                FROM Events
                ORDER BY dtstart DESC
                LIMIT 3000
            """)
            for row in rows:
                events.append({
                    "title":       (row["title"] or "").strip(),
                    "description": (row["description"] or "").strip(),
                    "start":       _ts_to_str(row["dtstart"]),
                    "end":         _ts_to_str(row["dtend"]),
                    "location":    (row["eventLocation"] or "").strip(),
                })
        finally:
            conn.close()
        return events

    def _calendar_from_ics(self, ics: Path) -> list[dict]:
        """Minimal ICS parser."""
        events: list[dict] = []
        cur: dict | None = None
        try:
            for line in ics.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line == "BEGIN:VEVENT":
                    cur = {"title": "", "description": "", "start": "", "end": "", "location": ""}
                elif line == "END:VEVENT" and cur:
                    events.append(cur)
                    cur = None
                elif cur:
                    if line.startswith("SUMMARY:"):
                        cur["title"] = line[8:]
                    elif line.startswith("DESCRIPTION:"):
                        cur["description"] = line[12:]
                    elif line.startswith("DTSTART"):
                        cur["start"] = line.partition(":")[2]
                    elif line.startswith("DTEND"):
                        cur["end"] = line.partition(":")[2]
                    elif line.startswith("LOCATION:"):
                        cur["location"] = line[9:]
        except Exception:
            pass
        return events

    # ── Parsers: Browser (history + bookmarks) ────────────────────────────────

    def _browser_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        rows_out: list[dict] = []
        try:
            # Chrome / modern WebView: urls table (WebKit timestamps)
            rows = _safe_query(conn, """
                SELECT url, title, visit_count, last_visit_time
                FROM urls
                ORDER BY last_visit_time DESC
                LIMIT 5000
            """)
            for row in rows:
                rows_out.append({
                    "type":       "history",
                    "url":        (row["url"] or "").strip(),
                    "title":      (row["title"] or "").strip(),
                    "visits":     row["visit_count"] or 0,
                    "last_visit": _chrome_ts(row["last_visit_time"]),
                })

            # AOSP stock browser: history table (Unix ms timestamps)
            if not rows_out:
                rows = _safe_query(conn, """
                    SELECT url, title, visits, date
                    FROM history
                    ORDER BY date DESC
                    LIMIT 5000
                """)
                for row in rows:
                    rows_out.append({
                        "type":       "history",
                        "url":        (row["url"] or "").strip(),
                        "title":      (row["title"] or "").strip(),
                        "visits":     row["visits"] or 0,
                        "last_visit": _ts_to_str(row["date"]),
                    })

            # AOSP bookmarks table (bookmark=1)
            for row in _safe_query(conn, """
                SELECT url, title FROM bookmarks WHERE bookmark=1 LIMIT 2000
            """):
                rows_out.append({
                    "type":  "bookmark",
                    "url":   (row["url"] or "").strip(),
                    "title": (row["title"] or "").strip(),
                    "visits": "", "last_visit": "",
                })
        finally:
            conn.close()
        return rows_out

    def _bookmarks_from_chrome_json(self, path: Path) -> list[dict]:
        """Parse a Chrome 'Bookmarks' JSON file (recursively)."""
        out: list[dict] = []
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return out

        def _walk(node):
            if not isinstance(node, dict):
                return
            if node.get("type") == "url":
                out.append({
                    "type":  "bookmark",
                    "url":   node.get("url", ""),
                    "title": node.get("name", ""),
                    "visits": "",
                    "last_visit": _chrome_ts(node.get("date_added")),
                })
            for child in node.get("children", []) or []:
                _walk(child)

        for root in (data.get("roots") or {}).values():
            _walk(root)
        return out

    def _browser_from_takeout_json(self, path: Path) -> list[dict]:
        """Google Takeout Chrome history: {"Browser History": [{title, url, time_usec}]}."""
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return []
        items = data.get("Browser History") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        out = []
        for it in items:
            if not isinstance(it, dict) or not it.get("url"):
                continue
            usec = it.get("time_usec")
            try:
                when = datetime.fromtimestamp(int(usec) / 1_000_000).strftime(
                    "%Y-%m-%d %H:%M:%S") if usec else ""
            except (ValueError, OverflowError, OSError):
                when = ""
            out.append({"type": "history", "url": it.get("url", ""),
                        "title": it.get("title", ""), "visits": "",
                        "last_visit": when})
        return out

    def _bookmarks_from_html(self, path: Path) -> list[dict]:
        """Netscape bookmark file (Takeout Chrome 'Bookmarks.html', browser exports)."""
        import html as _html
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except Exception:
            return []
        if "<A " not in text.upper():
            return []
        out = []
        for m in re.finditer(r'<A\s+([^>]*?)>(.*?)</A>', text, re.I | re.S):
            attrs, title = m.group(1), m.group(2)
            href = re.search(r'HREF="([^"]*)"', attrs, re.I)
            if not href:
                continue
            added = re.search(r'ADD_DATE="(\d+)"', attrs, re.I)
            out.append({"type": "bookmark", "url": _html.unescape(href.group(1)),
                        "title": _html.unescape(re.sub(r"<[^>]+>", "", title)).strip(),
                        "visits": "",
                        "last_visit": _ts_to_str(added.group(1)) if added else ""})
        return out

    # ── Parsers: Notes ─────────────────────────────────────────────────────────

    def _notes_from_keep_json(self, path: Path) -> list[dict]:
        """Parse a Google Keep note exported by Takeout (one JSON per note)."""
        try:
            d = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return []
        if not isinstance(d, dict) or "textContent" not in d and "title" not in d:
            return []
        usec = d.get("userEditedTimestampUsec") or d.get("createdTimestampUsec")
        return [{
            "title":    d.get("title", ""),
            "content":  (d.get("textContent") or "").strip(),
            "created":  _chrome_ts(usec) if usec else "",
            "trashed":  bool(d.get("isTrashed")),
        }]

    def _notes_from_db(self, db: Path) -> list[dict]:
        conn = _open_db(db)
        if not conn:
            return []
        notes: list[dict] = []
        try:
            # Try a range of schemas used by stock/Samsung/MIUI note apps
            for sql in (
                "SELECT title, content, created FROM notes LIMIT 5000",
                "SELECT title, content, createTime AS created FROM notes LIMIT 5000",
                "SELECT title, content, date AS created FROM note LIMIT 5000",
                "SELECT title AS title, content AS content, created FROM memo LIMIT 5000",
                "SELECT '' AS title, content, created FROM memo LIMIT 5000",
            ):
                rows = _safe_query(conn, sql)
                if rows:
                    for row in rows:
                        notes.append({
                            "title":   (row["title"] or "").strip() if "title" in row.keys() else "",
                            "content": (row["content"] or "").strip(),
                            "created": _ts_to_str(row["created"]),
                            "trashed": False,
                        })
                    break
        finally:
            conn.close()
        return notes

    # ── Parsers: Installed apps ────────────────────────────────────────────────

    def _apps_from_packages_xml(self, xml: Path) -> list[dict]:
        """Parse Android /data/system/packages.xml (<package name=... >)."""
        apps: list[dict] = []
        try:
            tree = ET.parse(xml)
        except Exception:
            return apps
        for pkg in tree.getroot().iter("package"):
            name = pkg.get("name")
            if not name:
                continue
            apps.append({
                "package":   name,
                "code_path": pkg.get("codePath", ""),
                "installed": _ts_to_str(pkg.get("ft") and int(pkg.get("ft"), 16)
                                        if pkg.get("ft") else pkg.get("it")),
                "version":   pkg.get("version", ""),
            })
        return apps

    def _apps_from_apk_names(self) -> list[dict]:
        """Fallback: list distinct .apk filenames present in the backup."""
        seen: set = set()
        apps: list[dict] = []
        for f in self._find_files("*.apk"):
            stem = f.stem
            if stem in seen:
                continue
            seen.add(stem)
            apps.append({"package": stem, "code_path": f.name,
                         "installed": "", "version": ""})
        return apps

    # ── Media ─────────────────────────────────────────────────────────────────

    def _copy_media(self, log: Callable) -> int:
        media_dir = self.output_dir / "media_backup"
        exts = {".jpg", ".jpeg", ".png", ".mp4", ".3gp", ".mov",
                ".heic", ".gif", ".webp", ".bmp", ".avi", ".mkv"}
        count = 0
        if not self._extracted_root:
            return 0
        from core import smartswitch as ss
        mobile = [r for r in self._media_roots if ss.is_mobile_root(r)]
        if mobile:
            return self._copy_mobile_media(mobile, media_dir, log)
        media_dir.mkdir(exist_ok=True)
        roots = [self._extracted_root] + self._media_roots
        for f in (x for r in roots for x in r.rglob("*")):
            if f.suffix.lower() in exts and f.is_file():
                try:
                    dest = media_dir / f.name
                    if dest.exists():
                        dest = media_dir / f"{f.stem}_{count}{f.suffix}"
                    shutil.copy2(str(f), str(dest))
                    count += 1
                    if count % 50 == 0:
                        log(t("bkp.log_media_count").format(count=count))
                except Exception:
                    pass
        return count

    def _analyse_media(self, log: Callable) -> None:
        """EXIF / GPS analysis of the copied photos (same as the live extraction) into
        file_analysis.json – the Timeline, the Map and the report gallery read it. For a
        mobile backup the times of the copies are replaced by those of the phone
        (media_index.json) and each image gets its path on the phone; only images are
        kept (all other files are listed in media_index.json)."""
        from core.extractor import Extractor, ExtractionResult
        base = self.output_dir / ("android_fs" if self.android_structure else "media_backup")
        if not base.is_dir():
            return
        ex = Extractor(adb=None, output_dir=str(self.output_dir))
        ex._stop_event = self._stop_event
        r = ExtractionResult("file_analysis")
        try:
            ex._extract_file_analysis(r, [str(base)])
        except Exception as e:                       # analysis is an extra – never fatal
            log(f"  ✗ file_analysis: {e}")
            return
        fa_path = self.output_dir / "file_analysis.json"
        idx_path = self.output_dir / "media_index.json"
        if not fa_path.is_file() or not idx_path.is_file():
            return
        try:
            fa = json.loads(fa_path.read_text(encoding="utf-8"))
            index = json.loads(idx_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        by_local = {os.path.normcase(str(self.output_dir / rec["exported_as"])): rec
                    for rec in index if isinstance(rec, dict) and rec.get("exported_as")}
        files = []
        for e in fa.get("files") or []:
            if e.get("type") != "image":
                continue
            rec = by_local.get(os.path.normcase(os.path.abspath(e.get("path", ""))))
            if rec:
                # the copy's own times are not evidence – the phone's are
                e["modified"] = rec.get("modified", "")
                e["created"] = rec.get("taken", "")
                e["device_path"] = rec.get("android_path", "")
                e["sha256"] = rec.get("sha256", "")
            files.append(e)
        fa["files"] = files
        s = fa.get("summary") or {}
        s.update(total_files=len(files), other_files=0)
        fa["summary"] = s
        fa_path.write_text(json.dumps(fa, ensure_ascii=False, indent=2), encoding="utf-8")
        log(t("bkp.log_exif").format(n=len(files), gps=s.get("with_gps", 0)))

    def _copy_mobile_media(self, roots: list[Path], media_dir: Path, log: Callable) -> int:
        """Smart Switch mobile-app backup: copy photos / videos into media_backup/ (shown
        as a gallery), audio into media_backup/audio/, documents and other user files into
        media_backup/files/. Names lose the trailing '_' of the backup, the modification
        time is restored from the manifest, every file gets a SHA-256. The list with the
        original paths and times is written to media_index.json."""
        import hashlib
        from core import smartswitch as ss
        sub = {"audio": "audio", "document": "files", "file": "files"}
        used: set = set()
        index: list[dict] = []
        all_items = [(root, ss.mobile_media(root)) for root in roots]
        need = 0
        for _root, items in all_items:
            for it in items:
                try:
                    need += it["file"].stat().st_size
                except OSError:
                    pass
        free = shutil.disk_usage(self.output_dir).free
        reserve = 1 << 30                 # room for the other outputs and reports
        if need + reserve > free:
            # never fill the disk: the other modules and the reports still need room
            raise OSError(t("bkp.err_no_space").format(
                need=f"{(need + reserve) / 2**30:.1f}", free=f"{free / 2**30:.1f}"))
        for root, items in all_items:
            log(t("bkp.log_ss_media").format(n=len(items)))
            for it in items:
                if self._stopped():
                    break
                apath = ss.android_path(it)
                if self.android_structure:
                    # like on the phone: android_fs/storage/emulated/0/DCIM/Camera/...
                    parts = ss.local_parts(apath)
                    folder = self.output_dir.joinpath("android_fs", *parts[:-1])
                    name = parts[-1] if parts else it["name"]
                else:
                    folder = media_dir / sub[it["kind"]] if it["kind"] in sub else media_dir
                    name = it["name"]
                folder.mkdir(parents=True, exist_ok=True)
                stem, ext = os.path.splitext(name)
                dest, n = folder / name, 1
                while os.path.normcase(str(dest)) in used or dest.exists():
                    dest, n = folder / f"{stem}_{n}{ext}", n + 1
                used.add(os.path.normcase(str(dest)))
                h = hashlib.sha256()
                try:
                    with open(it["file"], "rb") as fi, open(dest, "wb") as fo:
                        for chunk in iter(lambda: fi.read(1 << 20), b""):
                            h.update(chunk)
                            fo.write(chunk)
                    ms = it.get("modified_ms")
                    st = it["file"].stat()
                    mtime = int(ms) / 1000 if isinstance(ms, (int, float)) and ms > 0 else st.st_mtime
                    os.utime(dest, (mtime, mtime))
                except (OSError, ValueError):
                    continue
                self._src_hashes[os.path.normcase(os.path.abspath(it["file"]))] =                     (st.st_size, h.hexdigest())
                rec = {k: v for k, v in it.items() if k not in ("file", "modified_ms")}
                rec["android_path"] = apath
                rec["exported_as"] = dest.relative_to(self.output_dir).as_posix()
                rec["sha256"] = h.hexdigest()
                rec.setdefault("size", st.st_size)
                index.append(rec)
                if len(index) % 200 == 0:
                    log(t("bkp.log_media_count").format(count=len(index)))
        if index:
            self._write_json("media_index.json", index)
        return len(index)

    # ── Output writing ────────────────────────────────────────────────────────

    def _write_json(self, filename: str, data: list):
        path = self.output_dir / filename
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ── Extraction modules ────────────────────────────────────────────────────

    def _run_contacts(self, fmt: str, log: Callable) -> ImportResult:
        contacts: list[dict] = []

        # 1) vCard files (highest priority – standard format)
        for vcf in self._find_files("*.vcf"):
            log(f"  📄 {vcf.name}")
            contacts.extend(self._contacts_from_vcf(vcf))

        # 2) Huawei XML
        if fmt == "huawei" and not contacts:
            for f in self._find_files("Contacts.xml", "contacts.xml", "backup.xml"):
                log(f"  📄 {f.name}")
                contacts.extend(self._contacts_from_huawei_xml(f))

        # 3) SQLite database
        if not contacts:
            db = self._find_db("contacts2.db", "contacts.db")
            if db:
                log(f"  🗄 {db.name}")
                contacts.extend(self._contacts_from_db(db))

        if not contacts:
            return ImportResult("bkp_contacts", False, error=t("bkp.err_no_contacts"))

        # Deduplication
        seen: set = set()
        dedup: list[dict] = []
        for c in contacts:
            key = (c.get("name", ""), tuple(sorted(c.get("phone", []))))
            if key not in seen:
                seen.add(key)
                dedup.append(c)

        self._write_json("contacts.json", dedup)
        return ImportResult("bkp_contacts", True, len(dedup))

    def _sqlite_files(self) -> list[Path]:
        """All SQLite databases in the searched roots (by file header)."""
        out = []
        for f in self._find_files("*"):
            try:
                if f.stat().st_size >= 512:
                    with open(f, "rb") as fh:
                        if fh.read(16) == b"SQLite format 3\x00":
                            out.append(f)
            except OSError:
                pass
        return out

    def _run_sms(self, fmt: str, log: Callable) -> ImportResult:
        sms: list[dict] = []

        if fmt == "samsung":
            from core import smartswitch as ss
            for db in self._sqlite_files():
                if ss.is_bugle_backup(db):
                    log(f"  🗄 {db.name} (Google Messages)")
                    sms.extend(ss.sms_from_bugle(db))

        if fmt == "huawei":
            for f in self._find_files("sms.xml", "SMS.xml", "All_SMS.xml"):
                log(f"  📄 {f.name}")
                sms.extend(self._sms_from_xml(f))

        if fmt == "takeout" or not sms:
            for f in self._find_files("*.json"):
                name = f.name.lower()
                if any(k in name for k in ("sms", "message", "mms")):
                    log(f"  📄 {f.name}")
                    sms.extend(self._sms_from_json(f))

        if not sms:
            db = self._find_db("mmssms.db", "sms.db", "telephony.db")
            if db:
                log(f"  🗄 {db.name}")
                sms.extend(self._sms_from_db(db))

        if not sms:
            return ImportResult("bkp_sms", False, error=t("bkp.err_no_sms"))

        self._write_json("sms.json", sms)
        return ImportResult("bkp_sms", True, len(sms))

    def _run_calls(self, fmt: str, log: Callable) -> ImportResult:
        calls: list[dict] = []

        if fmt == "samsung":
            from core import smartswitch as ss
            for f in self._find_files("*.exml"):
                got = ss.calls_from_exml(f)
                if got:
                    log(f"  📄 {f.name}")
                    calls.extend(got)

        if fmt == "huawei":
            for f in self._find_files("calllogs.xml", "CallLogs.xml", "call_log.xml"):
                log(f"  📄 {f.name}")
                calls.extend(self._calls_from_xml(f))

        if fmt == "takeout" or not calls:
            for f in self._find_files("*.json"):
                if "call" in f.name.lower():
                    log(f"  📄 {f.name}")
                    calls.extend(self._calls_from_json(f))

        if not calls:
            db = self._find_db("calllog.db", "call_log.db", "calls.db",
                                "telephony.db", "contacts2.db")
            if db:
                log(f"  🗄 {db.name}")
                calls.extend(self._calls_from_db(db))

        if not calls:
            return ImportResult("bkp_calls", False, error=t("bkp.err_no_calls"))

        self._write_json("call_logs.json", calls)
        return ImportResult("bkp_calls", True, len(calls))

    def _run_wifi(self, fmt: str, log: Callable) -> ImportResult:
        nets: list[dict] = []

        if fmt == "samsung":
            from core import smartswitch as ss
            for f in self._find_files("*"):
                if "wificonfig" not in str(f).lower() or f.stat().st_size > (8 << 20):
                    continue
                got = ss.wifi_from_text(f)
                if got:
                    log(f"  📄 {f.name}")
                    nets.extend(n for n in got if n not in nets)

        for f in self._find_files("WifiConfigStore.xml", "wifi_config.xml",
                                   "network_history.txt"):
            log(f"  📄 {f.name}")
            if f.suffix == ".xml":
                nets.extend(self._wifi_from_xml(f))

        if not nets:
            db = self._find_db("wifi.db", "wifi_settings.db", "wpa_supplicant.db")
            if db:
                log(f"  🗄 {db.name}")
                nets.extend(self._wifi_from_db(db))

        if not nets:
            return ImportResult("bkp_wifi", False, error=t("bkp.err_no_wifi"))

        self._write_json("wifi.json", nets)
        return ImportResult("bkp_wifi", True, len(nets))

    def _run_calendar(self, fmt: str, log: Callable) -> ImportResult:
        events: list[dict] = []

        for f in self._find_files("*.ics", "*.ical"):
            log(f"  📄 {f.name}")
            events.extend(self._calendar_from_ics(f))

        if not events:
            db = self._find_db("calendar.db", "cal.db")
            if db:
                log(f"  🗄 {db.name}")
                events.extend(self._calendar_from_db(db))

        if not events:
            return ImportResult("bkp_calendar", False, error=t("bkp.err_no_calendar"))

        self._write_json("calendar.json", events)
        return ImportResult("bkp_calendar", True, len(events))

    def _run_browser(self, fmt: str, log: Callable) -> ImportResult:
        entries: list[dict] = []

        # History / bookmarks from SQLite (Chrome 'History', WebView, AOSP browser)
        for db in self._find_files("History", "browser2.db", "browser.db",
                                   "webview.db", "sbrowser.db", "SBrowser.db",
                                   "Browser.db"):
            if db.stat().st_size < 100:
                continue
            log(f"  🗄 {db.name}")
            entries.extend(self._browser_from_db(db))

        # Samsung Internet bookmarks (SBrowser.db, upper-case BOOKMARKS table) and pages
        # from the Samsung device logs (Runestone web_log / web_info)
        if fmt == "samsung":
            from core import smartswitch as ss
            rs = [f for f in self._find_files("*") if ss.is_runestone_file(f)]
            got = ss.runestone_web_history(ss.runestone_tables(rs)) if rs else []
            if got:
                log("  📄 Runestone web_log")
                entries.extend(got)
            for db in self._find_files("SBrowser.db", "sbrowser.db"):
                got = ss.sbrowser_bookmarks(db)
                if got:
                    log(f"  🗄 {db.name} (bookmarks)")
                    entries.extend(got)

        # Chrome bookmarks JSON
        for f in self._find_files("Bookmarks"):
            log(f"  📄 {f.name}")
            entries.extend(self._bookmarks_from_chrome_json(f))

        # Google Takeout: Chrome history JSON + bookmarks HTML (Netscape format)
        for f in self._find_files("*.json"):
            if "history" in f.name.lower():
                got = self._browser_from_takeout_json(f)
                if got:
                    log(f"  📄 {f.name}")
                    entries.extend(got)
        for f in self._find_files("*.html", "*.htm"):
            if "bookmark" in f.name.lower():
                got = self._bookmarks_from_html(f)
                if got:
                    log(f"  📄 {f.name}")
                    entries.extend(got)

        if not entries:
            return ImportResult("bkp_browser", False, error=t("bkp.err_no_browser"))

        # Deduplicate on (type, url)
        seen: set = set()
        dedup: list[dict] = []
        for e in entries:
            key = (e.get("type"), e.get("url"))
            if key not in seen:
                seen.add(key)
                dedup.append(e)

        self._write_json("browser_history.json", dedup)
        return ImportResult("bkp_browser", True, len(dedup))

    def _run_notes(self, fmt: str, log: Callable) -> ImportResult:
        notes: list[dict] = []

        # Samsung Notes database (Smart Switch SAMSUNGNOTE → SmartSwitchRestoreDB/sdoc.db)
        if fmt == "samsung":
            from core import smartswitch as ss
            for db in self._find_files("sdoc.db"):
                conn = self._sqlite_copy(db)
                if conn is None:
                    continue
                if ss.is_samsung_notes_db(conn):
                    got = ss.samsung_notes(conn)
                    if got:
                        log(f"  🗄 {db.name} (Samsung Notes)")
                        notes.extend(got)
                conn.close()

        # Google Keep (Takeout) – one JSON per note, usually under a Keep/ folder
        for f in self._find_files("*.json"):
            parent = f.parent.name.lower()
            if "keep" in parent or "keep" in f.name.lower():
                got = self._notes_from_keep_json(f)
                if got:
                    log(f"  📄 {f.name}")
                    notes.extend(got)

        # Note databases (stock / Samsung / MIUI)
        if not notes:
            for db in self._find_files("notes.db", "note.db", "memo.db",
                                       "memos.db", "SmemoBackup.db"):
                if db.stat().st_size < 100:
                    continue
                log(f"  🗄 {db.name}")
                notes.extend(self._notes_from_db(db))

        if not notes:
            return ImportResult("bkp_notes", False, error=t("bkp.err_no_notes"))

        self._write_json("notes.json", notes)
        return ImportResult("bkp_notes", True, len(notes))

    def _run_apps(self, fmt: str, log: Callable) -> ImportResult:
        apps: list[dict] = []

        if fmt == "samsung":
            from core import smartswitch as ss
            for f in self._find_files("AppList.json"):
                got = ss.apps_from_applist(f)
                if got:
                    log(f"  📄 {f.name}")
                    apps.extend(got)
            if not apps:
                # mobile-app backup: AppList.bk is encrypted – use the package file names
                for root in self._media_roots:
                    got = ss.apps_from_apkfile_dir(root)
                    if got:
                        log(t("bkp.log_ss_apk_names").format(n=len(got)))
                        apps.extend(got)

        for xml in self._find_files("packages.xml"):
            log(f"  📄 {xml.name}")
            apps.extend(self._apps_from_packages_xml(xml))

        if not apps:
            apk_apps = self._apps_from_apk_names()
            if apk_apps:
                log(t("bkp.log_apk_scan").format(n=len(apk_apps)))
                apps.extend(apk_apps)

        if not apps:
            return ImportResult("bkp_apps", False, error=t("bkp.err_no_apps"))

        # Deduplicate on package name
        seen: set = set()
        dedup = [a for a in apps if not (a["package"] in seen or seen.add(a["package"]))]

        self._write_json("apps_installed.json", dedup)
        return ImportResult("bkp_apps", True, len(dedup))

    def _android_app_data(self, log: Callable) -> None:
        """android_fs/data/data/<package>/smartswitch/<CATEGORY>/: the decrypted app data
        of each category under the package it belongs to (package from the category icon
        or a known table). Smart Switch stores app data in its own backup form, so the
        exact location inside the app folder is not known - hence the 'smartswitch'
        level. Media and app packages are left out (media: see bkp_media)."""
        from core import smartswitch as ss
        from core.smartswitch_inventory import build_inventory
        base = self.output_dir / "android_fs"
        n = 0
        for root, info in self.smartswitch_info.items():
            mirror = Path(info.get("decrypted_to", ""))
            if not mirror.is_dir():
                continue
            inv = build_inventory(Path(root), {}, None)
            for c in inv["categories"]:
                cat = c["category"]
                if cat.upper() in ss.MEDIA_CATEGORIES or cat.upper() in ss._APK_CATEGORIES:
                    continue
                src = mirror / cat
                if not src.is_dir():
                    continue
                dest = (base / "data" / "data" / c["package"] / "smartswitch" / cat if c["package"]
                        else base / "data" / "smartswitch" / cat)
                shutil.copytree(src, dest, dirs_exist_ok=True)
                n += 1
        if n:
            (base / "README.txt").write_text(t("bkp.android_readme"), encoding="utf-8")
            log(t("bkp.log_android").format(n=n, p=base))

    def _write_inventory(self, log: Callable) -> None:
        """backup_inventory.json: every category of the Smart Switch backup – what it is,
        how it is stored, what was decrypted and which outputs were made from it."""
        from core.smartswitch_inventory import build_inventory
        inv = [build_inventory(Path(root), self._ss_category_stats.get(root, {}), self.output_dir)
               for root in self.smartswitch_info]
        if inv:
            self._write_json("backup_inventory.json", inv if len(inv) > 1 else inv[0])
            log(t("bkp.log_inventory").format(n=sum(len(i["categories"]) for i in inv)))

    def _sqlite_copy(self, db: Path) -> Optional[sqlite3.Connection]:
        """Open a copy of *db* together with its -wal (latest changes) in
        <output>/TEMP/db/ – the mirror stays untouched; removed by cleanup."""
        base = self.output_dir / "TEMP" / "db"
        base.mkdir(parents=True, exist_ok=True)
        d = base / str(len(list(base.iterdir())))
        d.mkdir()
        try:
            shutil.copy2(db, d / db.name)
            wal = db.with_name(db.name + "-wal")
            if wal.is_file():
                with open(wal, "rb") as f:
                    if f.read(4) in (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"):
                        shutil.copy2(wal, d / wal.name)
            return sqlite3.connect(str(d / db.name))
        except (OSError, sqlite3.Error):
            return None

    def _run_activity(self, fmt: str, log: Callable) -> ImportResult:
        """Samsung device activity: Runestone usage logs, paired Bluetooth devices,
        alarms, clipboard history, Samsung Pass sign-ins, My Files recent files and
        Smart Suggestions app actions. One JSON per source."""
        if fmt != "samsung":
            return ImportResult("bkp_activity", False, error=t("bkp.err_no_activity"))
        from core import smartswitch as ss
        total = 0

        def write(name: str, rows: list, label: str):
            nonlocal total
            if rows:
                self._write_json(name, rows)
                total += len(rows)
                log(f"  📄 {label}: {len(rows)}  →  {name}")

        files = self._find_files("*")
        tables = ss.runestone_tables([f for f in files if ss.is_runestone_file(f)])
        for table, rows in sorted(tables.items()):
            write(f"samsung_{table}.json", rows, f"Runestone {table}")

        bt = [f for f in files if f.name.lower().startswith("bt_config_backup") and f.suffix == ".xml"]
        bt.sort(key=lambda f: ("ver_" not in f.name, f.name))      # newest format first
        if bt:
            write("bluetooth_devices.json", ss.bluetooth_bonded(bt[0]), t("bkp.act_bluetooth"))

        alarms = []
        for f in files:
            if f.name.lower() == "alarm.exml":
                alarms.extend(ss.alarms_from_exml(f))
        write("alarms.json", alarms, t("bkp.act_alarms"))

        for db in (f for f in files if f.name == "BackupClipItem.db"):
            conn = self._sqlite_copy(db)
            if not conn:
                continue
            clip_root = db.parent / "clipboard"
            items = ss.clipboard_items(conn, clip_root if clip_root.is_dir() else None)
            conn.close()
            out_dir = self.output_dir / "clipboard"
            for it in items:
                f = it.pop("file", None)
                if f is None:
                    continue
                head = f.read_bytes()[:16]
                ext = (".jpg" if head[:3] == b"\xff\xd8\xff" else ".png" if head[:4] == b"\x89PNG"
                       else ".gif" if head[:4] == b"GIF8" else ".webp" if head[8:12] == b"WEBP" else ".bin")
                out_dir.mkdir(exist_ok=True)
                dest = out_dir / f"{f.parent.name}{ext}"
                shutil.copy2(f, dest)
                it["exported_as"] = dest.relative_to(self.output_dir).as_posix()
            write("clipboard.json", items, t("bkp.act_clipboard"))

        for db in (f for f in files if f.name == "samsungpass.db"):
            conn = self._sqlite_copy(db)
            if conn:
                write("samsung_pass_logins.json", ss.samsung_pass_logins(conn), "Samsung Pass")
                conn.close()

        for db in (f for f in files if f.name == "BACKUP_FileInfo.db"):
            conn = self._sqlite_copy(db)
            if conn:
                mf = ss.myfiles_tables(conn)
                conn.close()
                write("myfiles_recent.json", mf["recent"], t("bkp.act_recent_files"))
                write("myfiles_files.json", mf["files"], t("bkp.act_file_index"))

        actions = []
        for f in files:
            if f.name == "AppActionUsage.csv":
                actions.extend(ss.app_actions(f))
        write("samsung_app_actions.json", actions, t("bkp.act_app_actions"))

        if not total:
            return ImportResult("bkp_activity", False, error=t("bkp.err_no_activity"))
        return ImportResult("bkp_activity", True, total)

    # ── Main runner ───────────────────────────────────────────────────────────

    def run(
        self,
        modules: list[str],
        log: Callable[[str], None],
        done: Callable[[bool, str], None],
        fmt: str = "",
    ):
        """Run the import in a thread. Calls done(ok, msg) when finished."""
        self._stop_event.clear()
        if fmt:
            self.fmt = fmt
        started = datetime.now()
        lines: list[str] = []
        user_log = log

        def log(msg: str):          # also kept for the import protocol (import_log.txt)
            lines.append(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}")
            user_log(msg)

        def _write_log():
            try:
                if self.output_dir.is_dir():
                    (self.output_dir / "import_log.txt").write_text(
                        "\n".join(lines) + "\n", encoding="utf-8")
            except OSError:
                pass

        def _worker():
            # done() must always be called, or the GUI would wait for ever
            try:
                _work()
            except Exception as e:                    # e.g. the output disk is full
                log(f"✗ {type(e).__name__}: {e}")
                self.cleanup()
                done(False, str(e))
            finally:
                _write_log()

        def _work():
            import time
            t0 = time.time()

            self.output_dir.mkdir(parents=True, exist_ok=True)

            # Format detection
            if self.fmt == "auto":
                self.detected_format = self.detect_format()
            else:
                self.detected_format = self.fmt

            fmt_label = _fmt_label(self.detected_format)
            log(t("bkp.log_format").format(fmt=fmt_label))
            if not format_available(self.detected_format) or self.detected_format == "auto":
                msg = t("bkp.err_fmt_unavailable").format(fmt=fmt_label)
                log("✗ " + msg)
                done(False, msg)
                return
            log(f"📂 Source         : {self.backup_path}")
            log(t("bkp.log_output").format(dir=self.output_dir))
            log("─" * 52)


            # Extraction
            try:
                extracted = self._ensure_extracted(log)
            except AbPasswordRequired:
                log("✗ " + t("bkp.err_need_password"))
                self.cleanup()
                done(False, t("bkp.err_need_password"))
                return
            except AbWrongPassword:
                log("✗ " + t("bkp.err_wrong_password"))
                self.cleanup()
                done(False, t("bkp.err_wrong_password"))
                return
            if not extracted:
                self.cleanup()
                done(False, t("bkp.err_extract_fail"))
                return

            log("")
            results: list[ImportResult] = []
            _dispatch = {
                "bkp_contacts": self._run_contacts,
                "bkp_sms":      self._run_sms,
                "bkp_calls":    self._run_calls,
                "bkp_wifi":     self._run_wifi,
                "bkp_calendar": self._run_calendar,
                "bkp_browser":  self._run_browser,
                "bkp_notes":    self._run_notes,
                "bkp_apps":     self._run_apps,
                "bkp_activity": self._run_activity,
            }

            for module in modules:
                if self._stopped():
                    log("")
                    log("■ " + t("bkp.log_stopped"))
                    done(False, t("bkp.stopped_msg"))
                    return

                t_start = time.time()
                label = _mod_label(module)
                log(f"▶ {label}…")

                if module == "bkp_media":
                    try:
                        count = self._copy_media(log)
                        if count and not self._stopped():
                            self._analyse_media(log)
                        res = ImportResult("bkp_media", True, count)
                    except Exception as e:
                        res = ImportResult("bkp_media", False, error=str(e))
                elif module in _dispatch:
                    try:
                        res = _dispatch[module](self.detected_format, log)
                    except Exception as e:
                        res = ImportResult(module, False, error=str(e))
                else:
                    res = ImportResult(module, False, error=t("bkp.log_unknown_module"))

                res.elapsed = time.time() - t_start
                results.append(res)

                if res.ok:
                    log(t("bkp.log_records").format(n=res.records, t=res.elapsed))
                else:
                    log(f"  ✗ {res.error}  ({res.elapsed:.1f} s)")

            # Source checksums last: the media copy has hashed its files already
            source_hash = None
            if self.hash_source:
                log("")
                source_hash = self._hash_source(log)
                if source_hash is None:
                    log("■ " + t("bkp.log_stopped"))
                    self.cleanup()
                    done(False, t("bkp.stopped_msg"))
                    return

            # Write summary (also the import protocol shown in the reports)
            import platform
            from core.version import full_version
            summary = {
                "source":      str(self.backup_path),
                "format":      self.detected_format,
                "format_name": fmt_label,
                "imported_at": datetime.now().isoformat(),
                "tool":        {"name": "ForenziQ", "version": full_version()},
                "system":      platform.platform(),
                "started":     started.isoformat(timespec="seconds"),
                "finished":    datetime.now().isoformat(timespec="seconds"),
                "duration_s":  round(time.time() - t0, 1),
                "output_dir":  str(self.output_dir),
                "options": {
                    "modules": list(modules),
                    "export_formats": list(self.export_formats),
                    "android_structure": self.android_structure,
                    "password_given": bool(self.password),
                    "hash_source": self.hash_source,
                },
                "modules": {
                    r.key: {"ok": r.ok, "records": r.records, "error": r.error,
                            "elapsed_s": round(r.elapsed, 1)}
                    for r in results
                },
            }
            if source_hash:
                summary["source_hash"] = source_hash
            if self.smartswitch_info:
                summary["smartswitch"] = self.smartswitch_info
                try:
                    self._write_inventory(log)
                except OSError as e:
                    log(f"  ✗ backup_inventory.json: {e}")
            (self.output_dir / "import_summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if self.android_structure and self.smartswitch_info and not self._stopped():
                try:
                    self._android_app_data(log)
                except OSError as e:
                    log(f"  ✗ android_fs: {e}")
            if self.export_formats and not self._stopped():
                from core.export_formats import export_tables
                log(t("bkp.log_export").format(fmts=", ".join(self.export_formats).upper()))
                try:
                    export_tables(self.output_dir, self.export_formats, log, self._stopped)
                except Exception as e:
                    log(f"  ✗ export: {e}")

            ok_count = sum(1 for r in results if r.ok)
            total = time.time() - t0
            log("")
            log("─" * 52)
            log(t("bkp.log_done").format(ok=ok_count, total=len(results), t=total))

            self.cleanup()
            done(True, t("bkp.done_msg").format(ok=ok_count, total=len(results)))

        threading.Thread(target=_worker, daemon=True).start()


# ── Results of a finished import (Results panel, reports) ─────────────────────

# output file → (module key used for the icon, label i18n key); in display order
_RESULT_FILES = (
    ("contacts.json",            "contacts",      "mod.contacts"),
    ("sms.json",                 "sms",           "mod.sms"),
    ("call_logs.json",           "call_logs",     "mod.call_logs"),
    ("media_index.json",         "media",         "mod.media"),
    ("file_analysis.json",       "file_analysis", "mod.file_analysis"),
    ("wifi.json",                "wifi",          "mod.wifi"),
    ("calendar.json",            "calendar",      "bkp.mod_calendar"),
    ("browser_history.json",     "browser",       "mod.browser"),
    ("notes.json",               "notes",         "bkp.mod_notes"),
    ("apps_installed.json",      "apps",          "mod.apps"),
    ("clipboard.json",           "clipboard",     "bkp.act_clipboard"),
    ("bluetooth_devices.json",   "bluetooth",     "bkp.act_bluetooth"),
    ("alarms.json",              "alarms",        "bkp.act_alarms"),
    ("samsung_pass_logins.json", "accounts",      "bkp.act_pass"),
    ("myfiles_recent.json",      "documents",     "bkp.act_recent_files"),
    ("myfiles_files.json",       "documents",     "bkp.act_file_index"),
    ("samsung_app_actions.json", "app_usage",     "bkp.act_app_actions"),
)


class BackupResult:
    """One output table of an import, shaped like ExtractionResult (module, label,
    success, data, error, file_path, count) for the Results panel and the reports."""

    def __init__(self, module: str, label: str, data, file_path: str, count: int | None = None):
        self.module = module
        self.label = label
        self.success = True
        self.data = data
        self.error = ""
        self.file_path = file_path
        self.count = len(data) if count is None and isinstance(data, (list, dict)) else (count or 0)


def _rs_label(table: str) -> str:
    key = f"bkp.rs_{table}"
    from core.i18n import has
    return t(key) if has(key) else f"Samsung – {table}"


_ANDROID_API = {21: "5.0", 22: "5.1", 23: "6", 24: "7.0", 25: "7.1", 26: "8.0", 27: "8.1",
                28: "9", 29: "10", 30: "11", 31: "12", 32: "12L", 33: "13", 34: "14",
                35: "15", 36: "16", 37: "17"}


def device_info_from_summary(summary: dict) -> dict:
    """Device details for the reports from import_summary.json (Smart Switch backup
    information: model, IMEI, Android / One UI version…)."""
    ss: dict = {}
    for v in (summary.get("smartswitch") or {}).values():     # backup root → its details
        if isinstance(v, dict):
            ss = v
            break
    info: dict = {}

    def put(key, *names):
        for n in names:
            v = ss.get(n)
            if v not in (None, ""):
                info[key] = str(v)
                return

    # BrandName of Smart Switch is the marketing name ("Galaxy A53 5G"), not the maker
    put("manufacturer", "Manufacturer", "Vendor")
    if ss and info.get("manufacturer", "").lower() in ("", "samsung"):
        info["manufacturer"] = "Samsung"
    put("model", "ModelName", "Model", "device_name")
    put("device_name", "BrandName", "display_name", "DisplayName", "DeviceName")
    put("android", "OsVer", "OSVersion", "AndroidVersion")
    put("one_ui", "OneUiVer")
    put("imei", "IMEI", "Imei")
    put("serial", "SerialNumber", "Serial")
    put("product_code", "ProductCode")
    put("sales_code", "SalesCode")
    put("backup_date", "date", "BackupDate")
    # Smart Switch stores the API level (34) and One UI as 60100 – shown as people know them
    api = info.get("android", "")
    if api.isdigit() and int(api) in _ANDROID_API:
        info["android"] = f"{_ANDROID_API[int(api)]} (API {api})"
    ui = info.get("one_ui", "")
    if ui.isdigit() and len(ui) == 5:
        info["one_ui"] = f'{int(ui) // 10000}.{int(ui) // 100 % 100}'
    if summary.get("format_name"):
        info["backup_format"] = summary["format_name"]
    if summary.get("source"):
        info["backup_source"] = summary["source"]
    return info


def results_from_output(output_dir: str | Path) -> tuple[list, dict]:
    """(results, device_info) of a finished import, read back from its output folder –
    one result per output table, for the Results panel and the HTML / PDF reports."""
    out = Path(output_dir)

    def load(name):
        try:
            return json.loads((out / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    results: list = []
    for name, module, label_key in _RESULT_FILES:
        data = load(name)
        if isinstance(data, dict) and isinstance(data.get("files"), list):
            data = data["files"]                       # file_analysis.json
        if not isinstance(data, list) or not data:
            continue
        fp = str(out / name)
        if module == "media" and (out / "media_backup").is_dir():
            fp = str(out / "media_backup")             # Results panel shows the gallery
        results.append(BackupResult(module, t(label_key), data, fp))
    for p in sorted(out.glob("samsung_*.json")):
        if p.name in ("samsung_pass_logins.json", "samsung_app_actions.json"):
            continue
        data = load(p.name)
        if isinstance(data, list) and data:
            results.append(BackupResult("app_usage", _rs_label(p.stem[len("samsung_"):]),
                                        data, str(p)))
    inv = load("backup_inventory.json")
    if isinstance(inv, dict) and inv.get("categories"):
        rows = [{k: (", ".join(map(str, v)) if isinstance(v, list) else v)
                 for k, v in c.items()} for c in inv["categories"]]
        results.append(BackupResult("inventory", t("bkp.res_inventory"), rows,
                                    str(out / "backup_inventory.json")))
    summary = load("import_summary.json")
    return results, device_info_from_summary(summary if isinstance(summary, dict) else {})
