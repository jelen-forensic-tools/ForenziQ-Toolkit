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
    """Join untrusted path pieces below `base`; the result always stays inside it."""
    rel = safe_relpath("/".join(untrusted))
    return os.path.join(base, *rel.split("/")) if rel else base


def unique_path(path: str) -> str:
    """`path`, or `name_1.ext`, `name_2.ext`, ... if it already exists (never overwrite)."""
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(f"{stem}_{n}{ext}"):
        n += 1
    return f"{stem}_{n}{ext}"


def safe_extract_tar(tar: tarfile.TarFile, dest: str,
                     stopped: Optional[Callable[[], bool]] = None) -> list[str]:
    """Extract a tar from an untrusted backup.

    Member names are made safe component by component (Windows-invalid characters,
    reserved names, no traversal) and tarfile's 'data' filter rejects links and
    special files pointing outside `dest`. Members that cannot be extracted are
    skipped. Returns the local relative paths (``/``-separated) that were written.
    """
    done: list[str] = []
    use_filter = hasattr(tarfile, "data_filter")
    for member in tar:
        if stopped and stopped():
            break
        rel = safe_relpath(member.name)
        if not rel:
            continue
        if not use_filter and (member.issym() or member.islnk()):
            continue
        member.name = rel
        try:
            if use_filter:
                tar.extract(member, dest, filter="data")
            else:
                tar.extract(member, dest, set_attrs=False)
            if member.isfile():
                done.append(rel)
        except Exception:
            continue
    return done
