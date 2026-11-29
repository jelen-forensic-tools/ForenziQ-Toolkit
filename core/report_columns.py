"""
core/report_columns.py — what the reports show of each result table.

The JSON outputs keep every field; the PDF / HTML reports show a readable selection:
the columns worth reading (with relative widths), values formatted for people (lists,
times, sizes, yes / no) and the results grouped into report sections. Tables without
a specification get a generic choice: non-empty, non-technical fields, at most
MAX_COLS of them.
"""
from __future__ import annotations

import datetime
import os
import re

from .i18n import t, field_label

MAX_COLS = 6

# Report sections in their order: key → i18n label
GROUPS = (
    ("device", "rpt.grp_device"),
    ("comm", "rpt.grp_comm"),
    ("internet", "rpt.grp_internet"),
    ("apps", "rpt.grp_apps"),
    ("media", "rpt.grp_media"),
    ("activity", "rpt.grp_activity"),
    ("backup", "rpt.grp_backup"),
    ("other", "rpt.grp_other"),
)

# Rows per table in the PDF (the HTML report, Excel and JSON hold all rows)
PDF_ROWS = {"activity": 200}
PDF_ROWS_DEFAULT = 500

# Output file → (group, [(field, width weight), …]). The first non-empty field of a
# "a|b" pair is shown (e.g. date for extractions, last_visit for backups).
_SPECS: dict[str, tuple[str, list]] = {
    "contacts.json": ("comm", [("name|display_name", 4), ("phone|number", 4),
                               ("email", 4), ("organization", 3), ("account", 3)]),
    "sms.json": ("comm", [("date", 2.3), ("type|direction", 1.6), ("address", 2.6),
                          ("name", 2.6), ("body", 8)]),
    "call_logs.json": ("comm", [("date", 2.3), ("type", 1.8), ("number", 2.8),
                                ("name", 3.2), ("duration", 1.6)]),
    "browser_history.json": ("internet", [("date|last_visit", 2.3), ("title", 4.5),
                                          ("url", 7), ("visits", 1.2)]),
    "wifi.json": ("internet", [("ssid", 4), ("type|security", 2.2), ("password", 3.2),
                               ("hidden", 1.4), ("status", 1.8)]),
    "samsung_pass_logins.json": ("internet", [("url", 7), ("username", 3.5),
                                              ("password", 2.5)]),
    "bluetooth_devices.json": ("internet", [("name", 4.5), ("address", 3.2, "kl.mac"),
                                            ("paired", 2.4)]),
    "apps_installed.json": ("apps", [("name", 4), ("package", 5.5), ("version", 2.6),
                                     ("installer", 3.6)]),
    "notes.json": ("apps", [("modified", 2.3), ("title", 3.5), ("content", 8),
                            ("folder", 2.2)]),
    "clipboard.json": ("apps", [("time", 2.3), ("type", 1.3), ("text", 8),
                                ("exported_as", 3.4)]),
    "alarms.json": ("apps", [("alarmtime", 1.6), ("active", 1.4), ("repeattype", 1.8),
                             ("createtime", 2.4)]),
    "samsung_app_actions.json": ("activity", [("time", 2.3), ("app", 4.5), ("action", 5),
                                          ("url", 4)]),
    "media_index.json": ("media", [("taken|modified", 2.3), ("name", 4), ("kind", 1.8),
                                   ("android_path", 7), ("size", 1.6)]),
    "file_analysis.json": ("media", [("date_taken|modified", 2.3), ("filename", 4),
                                     ("camera_model", 2.8), ("gps_latitude", 1.9),
                                     ("gps_longitude", 1.9), ("device_path|path", 5)]),
    "myfiles_recent.json": ("media", [("used", 2.3), ("name", 4), ("path", 7),
                                      ("app", 3.4)]),
    "myfiles_files.json": ("media", [("modified", 2.3), ("name", 4), ("path", 7.5),
                                     ("size", 1.6)]),
    # Samsung device logs (Runestone): the device's own local-time strings
    "samsung_app_usage.json": ("activity", [("start_time_string", 2.4),
                                            ("end_time_string", 2.4),
                                            ("package_name", 5), ("class_name", 6)]),
    "samsung_setting_change.json": ("activity", [("event_time_string", 2.4),
                                                 ("setting_id", 7), ("value", 1.6)]),
    "samsung_bluetooth_log.json": ("activity", [("time_string", 2.4), ("device_name", 4),
                                ("address", 3.2, "kl.mac"), ("connection_type", 3)]),
    "samsung_all_bluetooth_log.json": ("activity", [("time_string", 2.4), ("device_name", 4),
                                ("address", 3.2, "kl.mac"), ("connection_type", 3)]),
    "samsung_bluetooth_device_dictionary.json": ("activity", [
        ("name", 4), ("alias", 4), ("address", 3.2, "kl.mac"), ("last_seen_time_string", 2.4)]),
    "samsung_all_bluetooth_dictionary.json": ("activity", [
        ("name", 4), ("alias", 4), ("address", 3.2, "kl.mac"), ("last_seen_time_string", 2.4)]),
    "samsung_charging_log.json": ("activity", [("time_string", 2.4), ("connected", 2.4),
                                               ("plugged", 1.6), ("level", 1.6)]),
    "samsung_headset_log.json": ("activity", [("time_string", 2.4),
                                              ("connection_type", 3), ("port_name", 3),
                                              ("has_mic", 1.6)]),
    "samsung_current_place_log.json": ("activity", [("time_string", 2.4),
                                                    ("place_category", 3.4),
                                                    ("registered_type", 3),
                                                    ("confidence", 1.8)]),
    "samsung_music_playback_log.json": ("activity", [("time_string", 2.4), ("artist", 3.5),
                                                     ("track", 4), ("album", 3.5),
                                                     ("session_name", 3)]),
    "samsung_search_keyword_log.json": ("activity", [("time_string", 2.4),
                                                     ("keyword", 5), ("source", 3),
                                                     ("category", 2.5)]),
    "samsung_smombie_event_monitor.json": ("activity", [("timestamp_text", 2.4),
                                                        ("activity_type", 2.8),
                                                        ("foreground_package", 5.5),
                                                        ("activity_duration", 2)]),
    "samsung_tpo_context_event.json": ("activity", [("time_text", 2.4), ("category", 2.8),
                                                    ("subcategory", 3),
                                                    ("tpo_context", 4),
                                                    ("confidence", 1.8)]),
    "samsung_country_info.json": ("activity", [("time_string", 2.4),
                                               ("current_country", 2.4),
                                               ("home_country", 2.4),
                                               ("country_type", 2.4)]),
    "samsung_country_app_count.json": ("activity", [("country_code", 2), ("package_name", 6),
                                                    ("count", 1.6)]),
    "samsung_web_info.json": ("activity", [("title", 5), ("url", 8)]),
    "samsung_web_log.json": ("activity", [("time_string", 2.4), ("web_info_id", 2)]),
    "backup_inventory.json": ("backup", [("category", 3.6), ("description", 6.5),
                                         ("storage", 2.2), ("files", 1.3), ("bytes", 1.7),
                                         ("decrypted", 1.5), ("forenziq_outputs", 3.4)]),
}

# Results of extractions / other sources without an output file spec: module → group
_MODULE_GROUPS = {
    "device_info": "device", "contacts": "comm", "sms": "comm", "call_logs": "comm",
    "whatsapp": "comm", "viber": "comm", "browser": "internet", "wifi": "internet",
    "accounts": "internet", "apps": "apps", "app_providers": "apps", "usage_stats": "activity",
    "media": "media", "documents": "media", "file_analysis": "media", "file_hashes": "media",
    "user_data_tree": "media", "deleted_data": "other",
}

# Fields that never help a reader (row ids, record bookkeeping, raw duplicates)
_TECH = re.compile(r"^(_id|id|created_at|timezone_id|.*_raw|is_enough_sampling|"
                   r"is_trigger_context|expired_time.*|base_time.*|reference_uri|"
                   r"extra_information|caller_app_uid|uuids|cod|major_cod)$")
_TIME_KEY = re.compile(r"(time|date|taken|modified|created|used|visit|seen)", re.I)
_SIZE_KEY = re.compile(r"^(bytes|size|size_bytes|length)$", re.I)
_YMD_SLASH = re.compile(r"^(\d{4})/(\d{2})/(\d{2})")


def spec_of(result) -> tuple[str, list | None]:
    """(group, column spec or None) of a result, by its output file or module."""
    name = os.path.basename(getattr(result, "file_path", "") or "").lower()
    if name in _SPECS:
        return _SPECS[name]
    if name.startswith("samsung_"):
        return "activity", None
    module = getattr(result, "module", "")
    if module == "media" and os.path.isdir(getattr(result, "file_path", "") or ""):
        return _SPECS["media_index.json"]
    if module == "inventory":
        return _SPECS["backup_inventory.json"]
    return _MODULE_GROUPS.get(module, "other"), None


def _pick(rec: dict, field: str):
    for f in field.split("|"):
        v = rec.get(f)
        if v not in (None, "", [], {}):
            return v
    return ""


def columns(result, rows: list) -> list[tuple[str, str, float]]:
    """[(field, label, width weight)] to show for *result* (fields empty in all sampled
    rows are left out)."""
    explicit = getattr(result, "columns", None)
    if explicit:
        return list(explicit)
    _group, spec = spec_of(result)
    sample = [r for r in rows[:300] if isinstance(r, dict)]
    if spec:
        out = []
        for field, w, *label in spec:
            if any(_pick(r, field) not in ("", None) for r in sample):
                used = next((f for f in field.split("|")
                             if any(r.get(f) not in (None, "", [], {}) for r in sample)),
                            field.split("|")[0])
                out.append((field, t(label[0]) if label else field_label(used), w))
        if out:
            return out
    # generic: keys in first-seen order, non-empty, non-technical, no raw duplicate of a
    # *_string / *_text field, at most MAX_COLS
    keys: list[str] = []
    for r in sample:
        for k in r:
            if k not in keys:
                keys.append(k)
    keys = [k for k in keys
            if not _TECH.match(k) and "raw" not in k.lower() and "blob" not in k.lower()
            and f"{k}_string" not in keys and f"{k}_text" not in keys
            and any(r.get(k) not in (None, "", [], {}) for r in sample)]
    out = []
    for k in keys[:MAX_COLS]:
        lens = [len(fmt(k, r.get(k))) for r in sample[:100]]
        avg = sum(lens) / len(lens) if lens else 4
        out.append((k, field_label(k), max(1.4, min(8.0, avg / 6 + 1))))
    return out


_TIME_FIELDS = re.compile(r"^(date|time|taken|modified|created|used|last_visit|paired|"
                          r"createtime|date_taken|.*_time_string|.*_time_text|time_string|"
                          r"time_text|timestamp_text)$")


def is_time(field: str) -> bool:
    """Column holding a date + time (gets a fixed width that fits one line)."""
    return any(_TIME_FIELDS.match(f) for f in field.split("|"))


def cell(rec: dict, field: str, limit: int | None = 600, collapse: bool = True) -> str:
    """Readable value of *field* ("a|b" = first non-empty). PDF cells are shortened and
    kept on one line; Excel / HTML pass limit=None, collapse=False to keep everything."""
    if not isinstance(rec, dict):
        return ""
    return fmt(field.split("|")[0], _pick(rec, field), limit, collapse)


def _human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:,.0f} {unit}" if unit == "B" else f"{n:,.1f} {unit}"
        n /= 1024
    return str(n)


def fmt(key: str, v, limit: int | None = 600, collapse: bool = True) -> str:
    """Value for people: lists joined, yes / no, ms times as dates, sizes in KB / MB…"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return t("rpt.yes") if v else t("rpt.no")
    if isinstance(v, (list, tuple)):
        parts = []
        for x in v:
            if isinstance(x, dict):
                x = x.get("name") or x.get("number") or x.get("value") or \
                    ", ".join(f"{a}: {b}" for a, b in x.items() if b not in ("", None))
            parts.append(fmt(key, x, limit))
        s = ", ".join(p for p in parts if p)
    elif isinstance(v, dict):
        s = "; ".join(f"{field_label(a)}: {fmt(a, b)}" for a, b in v.items()
                      if b not in ("", None, [], {}))
    elif isinstance(v, (int, float)):
        if _SIZE_KEY.match(key or "") and v >= 0:
            s = _human_size(int(v))
        elif _TIME_KEY.search(key or "") and 10 ** 11 < v < 10 ** 14:
            try:
                s = datetime.datetime.fromtimestamp(v / 1000).strftime("%Y-%m-%d %H:%M:%S")
            except (OverflowError, OSError, ValueError):
                s = str(v)
        elif isinstance(v, float):
            s = repr(v)              # full precision: GPS 50.0875123 must not become 50.0875
        else:
            s = str(v)
    else:
        s = str(v).strip()
        if re.fullmatch(r"b'(\\x[0-9a-f]{2})*'", s):    # repr of binary data: nothing to read
            s = ""
        if s in ("True", "False"):
            s = t("rpt.yes") if s == "True" else t("rpt.no")
        elif _TIME_KEY.search(key or ""):
            s = _YMD_SLASH.sub(r"\1-\2-\3", s)
    if collapse:
        s = re.sub(r"\s+", " ", s)
    return s if limit is None or len(s) <= limit else s[:limit - 1] + "…"


def grouped(results: list) -> list[tuple[str, list]]:
    """[(group label, [results])] in report order; empty groups are left out."""
    by: dict[str, list] = {}
    for r in results:
        by.setdefault(spec_of(r)[0], []).append(r)
    return [(t(label), by[key]) for key, label in GROUPS if by.get(key)]


# Device details shown in the reports (only those with a value), in this order
DEVICE_FIELDS = (
    ("manufacturer", "rpt.f_manufacturer"), ("model", "rpt.f_model"),
    ("device_name", "rpt.f_device_name"), ("android", "rpt.f_android"),
    ("one_ui", "rpt.f_one_ui"), ("sdk", "rpt.f_sdk"), ("serial", "rpt.f_serial"),
    ("imei", "rpt.f_imei"), ("security_patch", "rpt.f_patch"), ("build", "rpt.f_build"),
    ("brand", "rpt.f_brand"), ("battery", "rpt.f_battery"),
    ("product_code", "rpt.f_product_code"), ("sales_code", "rpt.f_sales_code"),
    ("backup_format", "rpt.f_backup_format"), ("backup_date", "rpt.f_backup_date"),
    ("backup_source", "rpt.f_backup_source"),
)
_COVER_KEYS = ("manufacturer", "model", "device_name", "android", "serial", "imei",
               "backup_date")


def device_rows(info: dict, cover: bool = False) -> list[tuple[str, str]]:
    keys = _COVER_KEYS if cover else [k for k, _ in DEVICE_FIELDS]
    labels = dict(DEVICE_FIELDS)
    out = []
    for k in keys:
        v = (info or {}).get(k)
        if v not in (None, "", "N/A", "unknown"):
            out.append((t(labels[k]), str(v)))
    return out
