"""
core/report_integrity.py – the "Integrity and acquisition log" section of the reports.

Collects, from an output folder, what a reader needs to check the report against the
evidence: the import protocol (tool version, source, times, options), the SHA-256 of
the source backup (source_manifest.json), the evidence manifest of the outputs (if one
was generated) and the SHA-256 of every data file the report was built from.
Shared by the PDF, HTML and Excel reports.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os

from .i18n import t


def _load(path: str):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _size(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} TB"


def _when(iso) -> str:
    try:
        return datetime.datetime.fromisoformat(str(iso)).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return str(iso or "")


def _duration(sec) -> str:
    try:
        sec = int(round(float(sec)))
    except (TypeError, ValueError):
        return ""
    h, rest = divmod(sec, 3600)
    m, s = divmod(rest, 60)
    return f"{h} h {m:02d} min {s:02d} s" if h else (f"{m} min {s:02d} s" if m else f"{s} s")


def acquisition_rows(output_dir: str) -> list[tuple[str, str]]:
    """Import protocol from import_summary.json (empty for other acquisitions)."""
    s = _load(os.path.join(output_dir, "import_summary.json"))
    if not isinstance(s, dict):
        return []
    rows: list[tuple[str, str]] = []

    def add(key, value):
        if value not in (None, "", [], {}):
            rows.append((t(key), str(value)))

    tool = s.get("tool") or {}
    add("rpt.i_tool", f'{tool.get("name", "ForenziQ")} {tool.get("version", "")}'.strip()
        if tool else "")
    add("rpt.i_system", s.get("system"))
    add("rpt.i_source", s.get("source"))
    add("rpt.i_format", s.get("format_name") or s.get("format"))
    add("rpt.i_started", _when(s.get("started") or s.get("imported_at")))
    add("rpt.i_finished", _when(s.get("finished")) if s.get("finished") else "")
    add("rpt.i_duration", _duration(s.get("duration_s")) if "duration_s" in s else "")
    protected = any(isinstance(v, dict) and v.get("password_protected")
                    for v in (s.get("smartswitch") or {}).values())
    opts = s.get("options") or {}
    if protected or opts.get("password_given"):
        add("rpt.i_password", t("rpt.i_password_yes") if opts.get("password_given")
            else t("rpt.i_password_skipped"))
    h = s.get("source_hash") or {}
    if h:
        add("rpt.i_src_files", f'{h.get("file_count", 0):,}')
        add("rpt.i_src_size", _size(h.get("total_bytes")))
        add("rpt.i_src_sha", h.get("aggregate_sha256"))
        if h.get("unreadable"):
            add("rpt.i_src_unreadable", f'{h["unreadable"]:,}')
    else:
        add("rpt.i_src_sha", t("rpt.i_not_hashed"))
    logs = [n for n in ("import_log.txt", "source_manifest.json", "import_summary.json")
            if os.path.isfile(os.path.join(output_dir, n))]
    add("rpt.i_logs", ", ".join(logs))
    return rows


def evidence_rows(output_dir: str) -> list[tuple[str, str]]:
    """Summary of evidence_manifest.json (hashes of all outputs), if one was generated."""
    m = _load(os.path.join(output_dir, "evidence_manifest.json"))
    if not isinstance(m, dict):
        return []
    return [(t("rpt.i_ev_generated"), _when(m.get("generated"))),
            (t("rpt.i_ev_files"), f'{m.get("file_count", 0):,}  ({_size(m.get("total_bytes"))})'),
            (t("rpt.i_ev_sha"), str(m.get("aggregate_sha256", "")))]


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def data_file_hashes(results: list, output_dir: str) -> list[dict]:
    """SHA-256 of the data files the report was built from, in report order
    (folders such as a media gallery are left out: they are in the manifests)."""
    out, seen = [], set()
    for r in results:
        p = getattr(r, "file_path", "") or ""
        if not (getattr(r, "success", False) and p and os.path.isfile(p)):
            continue
        key = os.path.normcase(os.path.abspath(p))
        if key in seen:
            continue
        seen.add(key)
        try:
            sha, size = _sha256(p), os.path.getsize(p)
        except OSError:
            continue
        try:
            name = os.path.relpath(p, output_dir).replace(os.sep, "/")
        except ValueError:                      # another drive
            name = p
        if name.startswith(".."):
            name = p
        out.append({"file": name, "label": getattr(r, "label", ""),
                    "size": _size(size), "sha256": sha})
    return out


def integrity(results: list, output_dir: str) -> dict:
    """Everything the integrity section shows; empty lists are left out by the reports."""
    return {"acquisition": acquisition_rows(output_dir),
            "evidence": evidence_rows(output_dir),
            "files": data_file_hashes(results, output_dir)}
