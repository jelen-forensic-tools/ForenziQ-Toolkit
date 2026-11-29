"""Helpers for turning names taken from evidence into safe local paths.

Everything a phone or a backup supplies (file names, archive member names, SFTP
listings) is untrusted: it may contain characters Windows cannot store, reserved
device names, or ``..`` components that would escape the output folder.
"""
from __future__ import annotations

import os
import tarfile
from typing import Callable, Optional

_RESERVED = {"CON", "PRN", "AUX", "NUL",
             *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_component(name: str) -> str:
    """Make one path component safe to create on Windows/Linux.

    Replaces characters invalid on Windows and control characters, strips
    trailing dots/spaces, blocks ``.``/``..`` traversal and prefixes reserved
    device names (CON, NUL, COM1...).
    """
    s = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in name).rstrip(" .")
    if not s or set(s) <= {"."}:
        s = "_"
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s


def safe_relpath(path: str, backslash_is_separator: bool = True) -> str:
    """Relative path (``/``-separated) with every component made safe; empty, ``.``
    and ``..`` components are dropped, so the result never leaves its base folder.

    On Android a backslash is an ordinary file-name character: pass
    ``backslash_is_separator=False`` for device paths so it is replaced instead.
    """
    if backslash_is_separator:
        path = path.replace("\\", "/")
    parts = [p for p in path.split("/") if p not in ("", ".", "..")]
    return "/".join(safe_component(p) for p in parts)


def safe_join(base: str, *untrusted: str) -> str:
    """Join untrusted pieces of a *device* path below `base`; the result always stays
    inside it. A backslash is a file-name character on phones, so it is replaced,
    never treated as a folder separator."""
    rel = safe_relpath("/".join(untrusted), backslash_is_separator=False)
    return os.path.join(base, *rel.split("/")) if rel else base


def _numbered(path: str, n: int) -> str:
    stem, ext = os.path.splitext(path)
    return f"{stem}_{n}{ext}"


def unique_path(path: str) -> str:
    """`path`, or `name_1.ext`, `name_2.ext`, ... if it already exists (never overwrite).

    Do not use it for files that belong together (a SQLite database and its -wal /
    -shm files would get different numbers): keep such files in their own folder.
    """
    if not os.path.exists(path):
        return path
    n = 1
    while os.path.exists(_numbered(path, n)):
        n += 1
    return _numbered(path, n)


def safe_extract_tar(tar: tarfile.TarFile, dest: str,
                     stopped: Optional[Callable[[], bool]] = None) -> list[str]:
    """Extract a tar from an untrusted backup.

    Member names are made safe component by component (Windows-invalid characters,
    reserved names, no traversal) and tarfile's 'data' filter rejects links and
    special files pointing outside `dest`. Names that become equal on a
    case-insensitive file system after sanitizing get a number instead of
    overwriting each other. Members that cannot be extracted are skipped.
    Returns the local relative paths (``/``-separated) of the files written.
    """
    done: list[str] = []
    used: dict[str, str] = {}             # member name in the archive -> local name
    taken: set[str] = set()               # normcase(local name)
    use_filter = hasattr(tarfile, "data_filter")
    for member in tar:
        if stopped and stopped():
            break
        rel = safe_relpath(member.name)
        if not rel:
            continue
        if not use_filter and (member.issym() or member.islnk()):
            continue
        if not member.isdir():
            key = os.path.normcase(rel)
            if key in taken:
                n = 1
                while os.path.normcase(_numbered(rel, n)) in taken:
                    n += 1
                rel = _numbered(rel, n)
            taken.add(os.path.normcase(rel))
            used[member.name] = rel
        if member.islnk():                 # hard link: point at the renamed target
            member.linkname = used.get(member.linkname, safe_relpath(member.linkname))
        member.name = rel
        try:
            if use_filter:
                tar.extract(member, dest, filter="data")
            else:
                tar.extract(member, dest, set_attrs=False)
            if member.isfile() or member.islnk():
                done.append(rel)
        except Exception:
            continue
    return done


def sqlite_readonly_uri(path) -> str:
    """URI that opens a SQLite file read-only. The path is percent-encoded, so folder
    names with '#', '?' or '%' (e.g. "Case #12") are not cut off as URI parts."""
    from pathlib import Path
    return Path(path).resolve().as_uri() + "?mode=ro"


def safe_extract_zip(z, dest: str) -> list[str]:
    """Extract a zipfile.ZipFile from an untrusted backup like safe_extract_tar: names
    made safe and valid on Windows, no traversal, equal names numbered instead of
    overwritten. Returns the local relative paths written."""
    done: list[str] = []
    taken: set = set()
    for info in z.infolist():
        if info.is_dir():
            continue
        rel = safe_relpath(info.filename)
        if not rel:
            continue
        if os.path.normcase(rel) in taken:
            n = 1
            while os.path.normcase(_numbered(rel, n)) in taken:
                n += 1
            rel = _numbered(rel, n)
        taken.add(os.path.normcase(rel))
        target = os.path.join(dest, *rel.split("/"))
        try:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                while True:
                    block = src.read(1 << 20)
                    if not block:
                        break
                    out.write(block)
            done.append(rel)
        except Exception:
            continue
    return done
