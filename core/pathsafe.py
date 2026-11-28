"""Helpers for turning names taken from evidence into safe local paths."""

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
