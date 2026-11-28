"""
core/android_ab.py — Android backup container (.ab, "adb backup"), also embedded
in MIUI .bak files: header parsing, optional AES-256 decryption with the backup
password and zlib decompression into a plain tar.
"""
from __future__ import annotations

import zlib
from pathlib import Path
from typing import Callable, Optional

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
