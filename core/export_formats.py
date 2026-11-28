"""
core/export_formats.py — export the JSON tables of an import into the formats the user
chose: CSV (one file per table), XLSX (one workbook, a sheet per table) and HTML (an
index page plus one page per table).

JSON stays the primary output (the rest of ForenziQ reads it); these are copies for the
examiner. A "table" is a top-level *.json file holding a list of objects; nested values
are written as JSON text. Text a spreadsheet would execute as a formula is stored as
literal text (XLSX: string cell type, CSV: leading apostrophe). backup_inventory.json is exported from its 'categories' list.
"""
from __future__ import annotations

import csv
import html
import json
import re
from pathlib import Path
from typing import Callable

EXPORT_FORMATS = ("csv", "xlsx", "html")
_SKIP = {"import_summary.json"}
_XLSX_CELL_MAX = 32767
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# Text a spreadsheet would run as a formula: anything starting with = @ TAB CR + -,
# except plain numbers and phone numbers ("+420 777 123 456", "-5", "+1 (555) 010-0000").
_CSV_FORMULA_START = ("=", "@", "\t", "\r", "+", "-")
_PLAIN_NUMBER = re.compile(r"[+-]?[\d\s().\-/]+")


def _csv_cell(v) -> str:
    """CSV value that opens as literal text in Excel/LibreOffice (no formula injection)."""
    s = _cell(v)
    if s.startswith(_CSV_FORMULA_START) and not _PLAIN_NUMBER.fullmatch(s):
        return "'" + s
    return s


def _tables(output_dir: Path) -> list[tuple[str, list[dict]]]:
    out = []
    for f in sorted(output_dir.glob("*.json")):
        if f.name in _SKIP:
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get("categories"), list):
            data = data["categories"]
        if isinstance(data, list) and data and all(isinstance(r, dict) for r in data):
            out.append((f.stem, data))
    return out


def _columns(rows: list[dict]) -> list[str]:
    cols: dict = {}
    for r in rows:
        for k in r:
            cols.setdefault(k, None)
    return list(cols)


def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def export_tables(output_dir: str | Path, formats, log: Callable[[str], None] = lambda m: None,
                  stopped: Callable[[], bool] = lambda: False) -> dict:
    """Write the chosen *formats* (subset of EXPORT_FORMATS); returns {format: path}."""
    output_dir = Path(output_dir)
    formats = [f for f in EXPORT_FORMATS if f in set(formats or ())]
    tables = _tables(output_dir)
    done: dict = {}
    if not formats or not tables:
        return done

    if "csv" in formats:
        d = output_dir / "csv"
        d.mkdir(exist_ok=True)
        for name, rows in tables:
            if stopped():
                return done
            cols = _columns(rows)
            with open(d / f"{name}.csv", "w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh)
                w.writerow([_csv_cell(c) for c in cols])
                for r in rows:
                    w.writerow([_csv_cell(r.get(c)) for c in cols])
        done["csv"] = str(d)
        log(f"  📄 CSV: {len(tables)} → {d}")

    if "xlsx" in formats:
        from openpyxl import Workbook
        from openpyxl.styles import Font
        from openpyxl.cell import WriteOnlyCell
        wb = Workbook(write_only=True)
        used: set = set()
        bold = Font(bold=True)
        for name, rows in tables:
            if stopped():
                return done
            title = name[:31]
            n = 1
            while title.lower() in used:
                n += 1
                title = f"{name[:28]}_{n}"
            used.add(title.lower())
            ws = wb.create_sheet(title)
            cols = _columns(rows)
            ws.freeze_panes = "A2"
            hdr = []
            for c in cols:
                cell = WriteOnlyCell(ws, value=_ILLEGAL_XML.sub("", str(c)))
                cell.font = bold
                if cell.value.startswith("="):
                    cell.data_type = "s"
                hdr.append(cell)
            ws.append(hdr)
            for r in rows:
                vals = []
                for c in cols:
                    v = r.get(c)
                    if not isinstance(v, (int, float)) or isinstance(v, bool):
                        v = _ILLEGAL_XML.sub("", _cell(v))[:_XLSX_CELL_MAX]
                        if v.startswith("="):          # text from the phone, never a formula
                            v = WriteOnlyCell(ws, value=v)
                            v.data_type = "s"
                    vals.append(v)
                ws.append(vals)
        path = output_dir / "ForenziQ_export.xlsx"
        wb.save(str(path))
        done["xlsx"] = str(path)
        log(f"  📄 XLSX: {len(tables)} → {path}")

    if "html" in formats:
        d = output_dir / "html"
        d.mkdir(exist_ok=True)
        style = ("<style>body{font-family:Segoe UI,Arial,sans-serif;margin:16px;font-size:13px}"
                 "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:3px 6px;"
                 "vertical-align:top;max-width:480px;overflow-wrap:anywhere}th{background:#eef;"
                 "position:sticky;top:0}</style>")
        links = []
        for name, rows in tables:
            if stopped():
                return done
            cols = _columns(rows)
            with open(d / f"{name}.html", "w", encoding="utf-8") as fh:
                fh.write(f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{html.escape(name)}"
                         f"</title>{style}</head><body><p><a href='index.html'>&larr;</a></p>"
                         f"<h2>{html.escape(name)} ({len(rows)})</h2><table><tr>")
                fh.write("".join(f"<th>{html.escape(c)}</th>" for c in cols) + "</tr>")
                for r in rows:
                    fh.write("<tr>" + "".join(f"<td>{html.escape(_cell(r.get(c)))}</td>"
                                              for c in cols) + "</tr>")
                fh.write("</table></body></html>")
            links.append(f"<li><a href='{html.escape(name)}.html'>{html.escape(name)}</a> "
                         f"({len(rows)})</li>")
        (d / "index.html").write_text(
            f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>ForenziQ export</title>{style}"
            f"</head><body><h2>ForenziQ export</h2><ul>{''.join(links)}</ul></body></html>",
            encoding="utf-8")
        done["html"] = str(d / "index.html")
        log(f"  📄 HTML: {len(tables)} → {d}")
    return done

