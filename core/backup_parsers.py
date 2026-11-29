"""
core/backup_parsers.py — parsers for the data found inside phone backups.

Each function takes one source file (SQLite database, XML, JSON, VCF, ICS, HTML)
and returns a list of records with the same field names as the ADB extraction,
so the rest of ForenziQ can show and report them uniformly. Used by
core/backup_importer.py; no state, nothing is written.
"""
from __future__ import annotations

import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Optional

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
            if cur and (cur["name"] or cur["phone"] or cur["email"]):   # e-mail-only cards too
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


# ── Parsers: Contacts ─────────────────────────────────────────────────────

def contacts_from_db(db: Path) -> list[dict]:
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

def contacts_from_vcf(vcf: Path) -> list[dict]:
    try:
        return _parse_vcf(vcf.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []

def contacts_from_huawei_xml(xml: Path) -> list[dict]:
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

def sms_from_db(db: Path) -> list[dict]:
    conn = _open_db(db)
    if not conn:
        return []
    sms: list[dict] = []
    try:
        rows = _safe_query(conn, """
            SELECT address, date, type, body, read
            FROM sms
            ORDER BY date DESC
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

def sms_from_xml(xml: Path) -> list[dict]:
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

def sms_from_json(json_path: Path) -> list[dict]:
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

def calls_from_db(db: Path) -> list[dict]:
    conn = _open_db(db)
    if not conn:
        return []
    calls: list[dict] = []
    try:
        rows = _safe_query(conn, """
            SELECT number, date, duration, type, name
            FROM calls
            ORDER BY date DESC
        """)
        for row in rows:
            calls.append({
                "number":   (row["number"] or "").strip(),
                "name":     (row["name"] or "").strip(),
                "date":     _ts_to_str(row["date"]),
                "duration": str(row["duration"] or 0) + " s",
                "type":     _CALL_TYPE_MAP.get(row["type"], str(row["type"])),
            })
    finally:
        conn.close()
    return calls

def calls_from_xml(xml: Path) -> list[dict]:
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
                "type":     _CALL_TYPE_MAP.get(int(t_raw) if t_raw.isdigit() else 0, t_raw),
            })
    except Exception:
        pass
    return calls

def calls_from_json(json_path: Path) -> list[dict]:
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

def wifi_from_db(db: Path) -> list[dict]:
    conn = _open_db(db)
    if not conn:
        return []
    nets: list[dict] = []
    for table in ("wifi_settings", "network_list", "configured_networks"):
        rows = _safe_query(conn, f"SELECT * FROM {table}")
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

def wifi_from_xml(xml: Path) -> list[dict]:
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

def calendar_from_db(db: Path) -> list[dict]:
    conn = _open_db(db)
    if not conn:
        return []
    events: list[dict] = []
    try:
        rows = _safe_query(conn, """
            SELECT title, description, dtstart, dtend, eventLocation
            FROM Events
            ORDER BY dtstart DESC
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

def calendar_from_ics(ics: Path) -> list[dict]:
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

def browser_from_db(db: Path) -> list[dict]:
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
            SELECT url, title FROM bookmarks WHERE bookmark=1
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

def bookmarks_from_chrome_json(path: Path) -> list[dict]:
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

def browser_from_takeout_json(path: Path) -> list[dict]:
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

def bookmarks_from_html(path: Path) -> list[dict]:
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

def notes_from_keep_json(path: Path) -> list[dict]:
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

def notes_from_db(db: Path) -> list[dict]:
    conn = _open_db(db)
    if not conn:
        return []
    notes: list[dict] = []
    try:
        # Try a range of schemas used by stock/Samsung/MIUI note apps
        for sql in (
            "SELECT title, content, created FROM notes",
            "SELECT title, content, createTime AS created FROM notes",
            "SELECT title, content, date AS created FROM note",
            "SELECT title AS title, content AS content, created FROM memo",
            "SELECT '' AS title, content, created FROM memo",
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

def apps_from_packages_xml(xml: Path) -> list[dict]:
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
