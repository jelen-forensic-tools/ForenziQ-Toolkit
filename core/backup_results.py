"""
core/backup_results.py — load the results of a finished import (the JSON tables in
the output folder) for the Results panel and the reports.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.i18n import t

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
