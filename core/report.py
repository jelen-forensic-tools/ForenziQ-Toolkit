import os
import re
import json
import datetime
from typing import TYPE_CHECKING
from .i18n import t, has, field_label, get_lang


def _dev_label(key: str) -> str:
    """Label for a device_info key (dashboard f.* keys first, then kl.*)."""
    if key == "battery":
        return t("rpt.f_battery")
    if has(f"f.{key}"):
        return t(f"f.{key}")
    return field_label(key)

if TYPE_CHECKING:
    from .extractor import ExtractionResult


def _report_asset(*parts) -> str:
    """Absolute path to a file in assets/ (works from source and from the .exe)."""
    import sys
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.dirname(os.path.dirname(__file__))
    return os.path.join(base, "assets", *parts)


# ── Shared by the PDF and HTML report ─────────────────────────────────────────

MAX_THUMBS = 400          # photo previews per module (keeps report size reasonable)
_PHOTO_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff"}
try:                      # HEIC/HEIF (iPhone photos) only if pillow-heif is installed
    import pillow_heif
    pillow_heif.register_heif_opener()
    _PHOTO_EXT |= {".heic", ".heif"}
except Exception:
    pass


def _collect_photos(r, shown: set) -> list:
    """Local image files of a result as (path, display name): the folder the module
    copied media into, or local paths stored in its records. Paths already in
    `shown` are skipped (and new ones added), so each photo is listed only once."""
    found = []
    fp = getattr(r, "file_path", "") or ""
    if fp and os.path.isdir(fp):
        for root, _dirs, names in os.walk(fp):
            for name in sorted(names):
                if os.path.splitext(name)[1].lower() in _PHOTO_EXT:
                    found.append((os.path.join(root, name), name))
    elif isinstance(r.data, list):
        for rec in r.data:
            if not isinstance(rec, dict):
                continue
            for k in ("local_path", "path", "_local"):
                p = rec.get(k)
                if (isinstance(p, str) and os.path.splitext(p)[1].lower() in _PHOTO_EXT
                        and os.path.isfile(p)):
                    found.append((p, rec.get("filename") or os.path.basename(p)))
                    break
    out = []
    for p, name in found:
        key = os.path.normcase(os.path.abspath(p))
        if key not in shown:
            shown.add(key)
            out.append((p, name))
    return out


def _thumb_image(path: str, px: int = 480):
    """Downscaled, orientation-corrected RGB copy of an image; None if undecodable."""
    try:
        from PIL import Image as PILImage, ImageOps
        with PILImage.open(path) as im:
            im.draft("RGB", (px, px))
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((px, px))
            return im
    except Exception:
        return None


def _short_name(name: str, limit: int = 30) -> str:
    """Middle ellipsis that keeps the extension (fits one caption line)."""
    return name if len(name) <= limit else name[:limit - 11] + "…" + name[-10:]


def _case_info(case_meta: dict | None) -> dict:
    """Case details + report branding settings (examiner/organisation fall back to Settings)."""
    from . import settings as _settings
    cfg = _settings.load()
    cm = case_meta or {}
    return {
        "cfg":      cfg,
        "case_no":  cm.get("case_number") or "",
        "evidence": cm.get("evidence_id") or "",
        "examiner": cm.get("examiner") or cfg.get("report_examiner", ""),
        "org":      cm.get("organization") or cfg.get("report_organization", ""),
        "note":     cm.get("note") or "",
    }


def generate_pdf_report(results: list, device_info: dict, output_dir: str,
                        case_meta: dict | None = None, file_name: str = "report.pdf",
                        subtitle: str | None = None) -> str:
    """Professional forensic PDF report: cover page with logos and case details,
    clickable table of contents, PDF outline (bookmarks), header and footer on every page.
    The text is real → full-text search (Ctrl+F) works."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import cm, mm
    from reportlab.lib import colors
    from reportlab.platypus import (
        BaseDocTemplate, PageTemplate, Frame, Paragraph, Spacer, Table, TableStyle,
        Image, PageBreak, KeepTogether, FrameBreak, NextPageTemplate,
    )
    from reportlab.platypus.tableofcontents import TableOfContents
    from reportlab.lib.enums import TA_LEFT, TA_CENTER, TA_RIGHT
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen import canvas as _canvas

    case_meta = case_meta or {}

    # ── Fonty ─────────────────────────────────────────────────────────────────
    FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    _fonts = {"R": "arial.ttf", "B": "arialbd.ttf", "I": "ariali.ttf"}
    _reg = {}
    for alias, fname in _fonts.items():
        fpath = os.path.join(FONT_DIR, fname)
        fallback = "Helvetica-Bold" if alias == "B" else ("Helvetica-Oblique" if alias == "I" else "Helvetica")
        if os.path.exists(fpath):
            try:
                pdfmetrics.registerFont(TTFont(f"AR{alias}", fpath))
                _reg[alias] = f"AR{alias}"
            except Exception:
                _reg[alias] = fallback
        else:
            _reg[alias] = fallback
    F, FB, FI = _reg["R"], _reg["B"], _reg["I"]
    from . import report_columns as rc

    # Characters the body font has no glyph for (emoji, rare symbols) would print as
    # boxes – they are left out of the PDF (the HTML report and the data keep them).
    try:
        _glyphs = set(pdfmetrics.getFont(F).face.charToGlyph)
    except Exception:
        _glyphs = None

    def _clean(s) -> str:
        s = str(s)
        if _glyphs is not None:
            s = "".join(c for c in s if ord(c) in _glyphs or c in " \t")
        return _xml_escape(s)

    # ── Colour palette (professional, dark blue) ──────────────────────────────
    C_NAVY    = colors.HexColor("#0d2149")   # cover background, section headers
    C_BLUE    = colors.HexColor("#1f5fb0")   # akcent
    C_BLUE_L  = colors.HexColor("#2a6fc4")   # table headers
    C_ACCENT  = colors.HexColor("#00a3cc")   # cyan accent bar (as in the app)
    C_GREEN   = colors.HexColor("#1b7a3d")
    C_GREEN_L = colors.HexColor("#e6f4ea")
    C_RED     = colors.HexColor("#b3261e")
    C_RED_L   = colors.HexColor("#fdecea")
    C_MUTED   = colors.HexColor("#5a6b82")
    C_ROW_ALT = colors.HexColor("#eef3fb")
    C_ROW_W   = colors.white
    C_BORDER  = colors.HexColor("#cdd8ea")
    C_LABEL   = colors.HexColor("#e9eefa")
    C_TEXT    = colors.HexColor("#1a2233")
    C_WHITE   = colors.white

    MARGIN   = 1.8 * cm
    PAGE_W, PAGE_H = A4
    CONTENT_W = PAGE_W - 2 * MARGIN
    HEADER_H = 1.25 * cm    # band for the header on content pages
    FOOTER_H = 1.2 * cm
    MAX_ROWS_PDF = 500
    MAX_THUMBS_PDF = MAX_THUMBS
    from xml.sax.saxutils import escape as _xml_escape

    timestamp = datetime.datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    pdf_path  = os.path.join(output_dir, file_name)

    manufacturer = device_info.get("manufacturer", "N/A")
    model        = device_info.get("model", "N/A")
    android      = device_info.get("android", "N/A")
    serial       = device_info.get("serial", "N/A")
    imei         = device_info.get("imei", "N/A")
    device_label = f"{manufacturer} {model}".strip() or "N/A"

    # Settings (report branding) – examiner/organisation are taken from the settings
    # if missing in case_meta; the company logo and block switches come from Settings.
    _ci = _case_info(case_meta)
    _cfg = _ci["cfg"]
    case_no, evidence = _ci["case_no"], _ci["evidence"]
    examiner, org, case_note = _ci["examiner"], _ci["org"], _ci["note"]
    no_case   = t("rpt.no_case")

    ok_count   = sum(1 for r in results if r.success)
    fail_count = len(results) - ok_count
    total_rec  = sum(r.count for r in results if r.success)

    # ── Styly ─────────────────────────────────────────────────────────────────
    def _st(name, font=F, size=9, color=C_TEXT, align=TA_LEFT, before=0, after=4,
            leading=None):
        return ParagraphStyle(name, fontName=font, fontSize=size, textColor=color,
                              alignment=align, spaceBefore=before, spaceAfter=after,
                              leading=leading or size * 1.32)

    s_body   = _st("bd", size=8.5, color=C_MUTED, after=3)
    s_cell   = _st("cl", size=8, color=C_TEXT, after=0, leading=11)
    s_hdr    = _st("ch", font=FB, size=8, color=C_WHITE, after=0, leading=11)
    s_ok     = _st("co", font=FB, size=8, color=C_GREEN, after=0, leading=11)
    s_err    = _st("ce", font=FB, size=8, color=C_RED, after=0, leading=11)
    # Section headings – afterFlowable puts them into the TOC/outline by style name.
    # keepWithNext keeps a heading with the following table (no KeepTogether, which
    # breaks pagination and the TOC for large tables at a page boundary).
    s_sec0   = _st("SectionH0", font=FB, size=13, color=C_NAVY, before=2, after=8, leading=16)
    s_sec1   = _st("SectionH1", font=FB, size=11, color=C_BLUE, before=2, after=6, leading=14)
    s_sec0.keepWithNext = True
    s_sec1.keepWithNext = True

    # ── Document: page templates + TOC/outline ────────────────────────────────
    _bm = {"n": 0}

    _total = {"n": 0}

    class _ReportDoc(BaseDocTemplate):
        def beforeDocument(self):
            # Reset the counter at the start of every multiBuild pass → section
            # keys are stable and the table of contents (TOC) converges.
            _bm["n"] = 0

        def afterFlowable(self, flowable):
            if not isinstance(flowable, Paragraph):
                return
            sn = flowable.style.name
            if sn not in ("SectionH0", "SectionH1"):
                return
            level = 0 if sn == "SectionH0" else 1
            text = flowable.getPlainText()
            _bm["n"] += 1
            key = f"sec{_bm['n']}"
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(text, key, level=level, closed=(level == 0))
            self.notify("TOCEntry", (level, text, self.page, key))

    cover_frame = Frame(MARGIN, MARGIN, CONTENT_W, PAGE_H - 2 * MARGIN,
                        id="cover", leftPadding=0, rightPadding=0,
                        topPadding=0, bottomPadding=0)
    content_frame = Frame(MARGIN, MARGIN + FOOTER_H - 0.4 * cm, CONTENT_W,
                          PAGE_H - 2 * MARGIN - HEADER_H - FOOTER_H + 0.8 * cm,
                          id="content", leftPadding=0, rightPadding=0,
                          topPadding=0, bottomPadding=0)

    # ── Header + footer (inline via onPage → keeps bookmarks/links) ───────────
    header_line = []
    if case_no:
        header_line.append(f"{t('rpt.hdr_case')}: {case_no}")
    if evidence:
        header_line.append(f"{t('rpt.hdr_evidence')}: {evidence}")
    header_line.append(device_label)
    header_text = "    ·    ".join(header_line)
    from .version import full_version
    __version__ = full_version()
    footer_left = f"ForenziQ Toolkit v{__version__}  ·  {timestamp}"

    def _decorate(canvas, docu):
        page_num = canvas.getPageNumber()
        # Total page count = maximum across multiBuild passes. Once the TOC
        # converges the count is stable, so every page of the final pass gets
        # the correct "N" (filled in from the previous pass).
        _total["n"] = max(_total["n"], page_num)
        if page_num == 1:
            return   # cover page without header/footer
        canvas.saveState()
        canvas.setFont(F, 7.5)
        canvas.setFillColor(C_MUTED)
        canvas.drawString(MARGIN, PAGE_H - MARGIN + 0.25 * cm, header_text[:150])
        canvas.setStrokeColor(C_BORDER)
        canvas.setLineWidth(0.6)
        canvas.line(MARGIN, PAGE_H - MARGIN, PAGE_W - MARGIN, PAGE_H - MARGIN)
        yl = MARGIN - 0.1 * cm
        canvas.line(MARGIN, yl + 0.35 * cm, PAGE_W - MARGIN, yl + 0.35 * cm)
        canvas.setFont(F, 7.5)
        canvas.setFillColor(C_MUTED)
        canvas.drawString(MARGIN, yl, footer_left)
        total = _total["n"] or page_num
        canvas.drawRightString(PAGE_W - MARGIN, yl,
                               t("rpt.page_of").format(n=page_num - 1, total=total - 1))
        canvas.restoreState()

    doc = _ReportDoc(pdf_path, pagesize=A4,
                     leftMargin=MARGIN, rightMargin=MARGIN,
                     topMargin=MARGIN, bottomMargin=MARGIN,
                     title=t("rpt.doc_title"), author="ForenziQ Toolkit")
    doc.addPageTemplates([
        PageTemplate(id="cover", frames=[cover_frame]),
        PageTemplate(id="content", frames=[content_frame], onPage=_decorate),
    ])

    # ══════════════════════════════════════════════════════════════════════════
    # COVER PAGE
    # ══════════════════════════════════════════════════════════════════════════
    story = []

    def _logo(path, max_w, max_h):
        if not os.path.exists(path):
            return None
        try:
            img = Image(path)
            iw, ih = img.imageWidth, img.imageHeight
            sc = min(max_w / iw, max_h / ih)
            img.drawWidth, img.drawHeight = iw * sc, ih * sc
            return img
        except Exception:
            return None

    sw_logo = None
    if _cfg.get("report_show_tool_logo", True):
        sw_logo = _logo(_report_asset("forenziq_256.png"), 1.5 * cm, 1.5 * cm)

    company_logo = None
    if _cfg.get("report_show_company_logo", True):
        _cpath = _cfg.get("report_company_logo", "") or _report_asset("company_logo.png")
        company_logo = _logo(_cpath, 4.5 * cm, 1.6 * cm)

    s_brand = _st("brand", font=FB, size=15, color=C_NAVY, after=0, leading=17)
    s_brandsub = _st("brandsub", size=7.5, color=C_MUTED, after=0, leading=10)

    brand_cell = [[sw_logo or Paragraph("", s_body),
                   Paragraph("ForenziQ <font color='#00a3cc'>Toolkit</font><br/>"
                             "<font size=7 color='#5a6b82'>Android Forensic Suite</font>",
                             s_brand)]]
    brand_tbl = Table(brand_cell, colWidths=[1.7 * cm, 6 * cm])
    brand_tbl.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (0, 0), 6),
    ]))
    header_row = Table(
        [[brand_tbl, company_logo or Paragraph("", s_brandsub)]],
        colWidths=[CONTENT_W - 4.8 * cm, 4.8 * cm],
    )
    header_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("LINEBELOW", (0, 0), (-1, -1), 1, C_BORDER),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(header_row)
    story.append(Spacer(1, 3.2 * cm))

    # Large title
    story.append(Paragraph(t("rpt.title_upper"),
                           _st("ctitle", font=FB, size=30, color=C_NAVY, after=4, leading=34)))
    story.append(Paragraph(_xml_escape(subtitle or t("rpt.cover_subtitle")),
                           _st("csub", size=12.5, color=C_BLUE, after=0, leading=16)))
    # cyan separator
    sep = Table([[""]], colWidths=[4 * cm], rowHeights=[3])
    sep.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), C_ACCENT)]))
    story.append(Spacer(1, 10))
    story.append(sep)
    story.append(Spacer(1, 1.4 * cm))

    def _cover_block(title, rows):
        head = Paragraph(title, _st("cbh", font=FB, size=10, color=C_WHITE, after=0, leading=14))
        head_tbl = Table([[head]], colWidths=[CONTENT_W])
        head_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), C_NAVY),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        body_rows = []
        for lbl, val in rows:
            body_rows.append([
                Paragraph(lbl, _st("cbl", font=FB, size=8.5, color=C_NAVY, after=0, leading=12)),
                Paragraph(_clean(str(val)) if val not in ("", None) else no_case,
                          _st("cbv", size=8.5, color=C_TEXT, after=0, leading=12)),
            ])
        body_tbl = Table(body_rows, colWidths=[4.5 * cm, CONTENT_W - 4.5 * cm])
        body_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), C_LABEL),
            ("ROWBACKGROUNDS", (1, 0), (1, -1), [C_ROW_W, C_ROW_ALT]),
            ("GRID", (0, 0), (-1, -1), 0.4, C_BORDER),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ]))
        return KeepTogether([head_tbl, body_tbl, Spacer(1, 0.7 * cm)])

    if _cfg.get("report_show_case_details", True):
        story.append(_cover_block(t("rpt.case_details"), [
            (t("ev.f_case"), case_no),
            (t("ev.f_evidence_id"), evidence),
            (t("ev.f_examiner"), examiner),
            (t("ev.f_org"), org),
            (t("ev.f_note"), case_note),
        ]))
    story.append(_cover_block(t("rpt.device_summary"),
                              [(lbl, _clean(v)) for lbl, v in rc.device_rows(device_info, True)]
                              or [("Model", "N/A")]))
    story.append(Spacer(1, 0.4 * cm))
    story.append(Paragraph(t("rpt.generated").format(ts=timestamp),
                           _st("cgen", size=8, color=C_MUTED, after=0)))

    story.append(NextPageTemplate("content"))
    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════════
    # OBSAH
    # ══════════════════════════════════════════════════════════════════════════
    story.append(Paragraph(t("rpt.toc"),
                           _st("toch", font=FB, size=16, color=C_NAVY, after=12, leading=20)))
    toc = TableOfContents()
    toc.levelStyles = [
        ParagraphStyle("toc0", fontName=FB, fontSize=10, textColor=C_NAVY,
                       leading=18, leftIndent=4, firstLineIndent=0),
        ParagraphStyle("toc1", fontName=F, fontSize=9, textColor=C_TEXT,
                       leading=15, leftIndent=22, firstLineIndent=0),
    ]
    story.append(toc)
    story.append(PageBreak())

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION: Device information
    # ══════════════════════════════════════════════════════════════════════════
    story.append(Paragraph(t("rpt.device_info"), s_sec0))

    stat_w = CONTENT_W / 4

    def _stat(num, label, num_color):
        return Table([[Paragraph(str(num), _st("sn", font=FB, size=19, color=num_color,
                                                align=TA_CENTER, after=2, leading=24))],
                      [Paragraph(label, _st("sl", size=7.5, color=C_MUTED, align=TA_CENTER,
                                            after=0, leading=10))]],
                     colWidths=[stat_w])

    stats = Table([[_stat(len(results), t("rpt.modules_total"), C_BLUE),
                    _stat(ok_count, t("rpt.ok"), C_GREEN),
                    _stat(fail_count, t("rpt.failed"), C_RED),
                    _stat(f"{total_rec:,}", t("rpt.records_total"), C_BLUE)]],
                   colWidths=[stat_w] * 4)
    stats.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), C_LABEL),
        ("BACKGROUND", (1, 0), (1, 0), C_GREEN_L),
        ("BACKGROUND", (2, 0), (2, 0), C_RED_L),
        ("BACKGROUND", (3, 0), (3, 0), C_LABEL),
        ("GRID", (0, 0), (-1, -1), 0.5, C_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    story.append(stats)
    story.append(Spacer(1, 0.5 * cm))

    dev_fields = rc.device_rows(device_info) or [("Model", "N/A")]
    dev_rows = []
    for i in range(0, len(dev_fields), 2):
        l = dev_fields[i]
        r2 = dev_fields[i + 1] if i + 1 < len(dev_fields) else ("", "")
        dev_rows.append([Paragraph(_clean(l[0]), s_hdr), Paragraph(_clean(l[1]), s_cell),
                         Paragraph(_clean(r2[0]), s_hdr), Paragraph(_clean(r2[1]), s_cell)])
    dev_tbl = Table(dev_rows, colWidths=[3.6 * cm, CONTENT_W / 2 - 3.6 * cm,
                                         3.6 * cm, CONTENT_W / 2 - 3.6 * cm], hAlign="LEFT")
    dev_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), C_BLUE_L), ("BACKGROUND", (2, 0), (2, -1), C_BLUE_L),
        ("ROWBACKGROUNDS", (1, 0), (1, -1), [C_LABEL, C_ROW_W]),
        ("ROWBACKGROUNDS", (3, 0), (3, -1), [C_LABEL, C_ROW_W]),
        ("GRID", (0, 0), (-1, -1), 0.4, C_BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(dev_tbl)

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION: Extraction summary
    # ══════════════════════════════════════════════════════════════════════════
    story.append(Paragraph(t("rpt.summary"), s_sec0))
    sum_rows = [[Paragraph(t("rpt.col_module"), s_hdr), Paragraph(t("rpt.col_status"), s_hdr),
                 Paragraph(t("rpt.col_records"), s_hdr), Paragraph(t("rpt.col_note"), s_hdr)]]
    for r in [x for _g, rs in rc.grouped(results) for x in rs]:
        sum_rows.append([
            Paragraph(_clean(r.label), s_cell),
            Paragraph("OK" if r.success else t("rpt.status_err"), s_ok if r.success else s_err),
            Paragraph(f"{r.count:,}" if r.success else "", s_cell),
            Paragraph("" if r.success else _clean(r.error[:80]), s_cell),
        ])
    sum_tbl = Table(sum_rows, colWidths=[6.5 * cm, 2 * cm, 2.5 * cm, CONTENT_W - 11 * cm],
                    hAlign="LEFT", repeatRows=1)
    sum_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), C_BLUE_L),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [C_ROW_W, C_ROW_ALT]),
        ("GRID", (0, 0), (-1, -1), 0.4, C_BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(sum_tbl)

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION: Integrity and acquisition log
    # ══════════════════════════════════════════════════════════════════════════
    from .report_integrity import integrity as _integrity
    integ = _integrity(results, output_dir)
    s_hash = _st("hs", font="Courier", size=7, color=C_TEXT, after=0, leading=9)
    s_tcell = _st("tc", size=7.5, color=C_TEXT, after=0, leading=9.6)
    s_thdr = _st("th", font=FB, size=7.5, color=C_WHITE, after=0, leading=9.6)

    def _kv_table(rows, mono_last=False):
        body = []
        for lbl, val in rows:
            mono = mono_last and len(str(val)) == 64 and " " not in str(val)
            body.append([Paragraph(_clean(lbl), s_hdr),
                         Paragraph(_clean(val), s_hash if mono else s_cell)])
        tb = Table(body, colWidths=[5 * cm, CONTENT_W - 5 * cm], hAlign="LEFT")
        tb.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (0, -1), C_BLUE_L),
            ("ROWBACKGROUNDS", (1, 0), (1, -1), [C_ROW_W, C_ROW_ALT]),
            ("GRID", (0, 0), (-1, -1), 0.4, C_BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ]))
        return tb

    if any(integ.values()):
        story.append(PageBreak())
        story.append(Paragraph(t("rpt.sec_integrity"), s_sec0))
        if integ["acquisition"]:
            story.append(Paragraph(t("rpt.acq_title"), s_sec1))
            story.append(_kv_table(integ["acquisition"], True))
            story.append(Spacer(1, 10))
        if integ["evidence"]:
            story.append(Paragraph(t("rpt.ev_title"), s_sec1))
            story.append(_kv_table(integ["evidence"], True))
            story.append(Spacer(1, 10))
        if integ["files"]:
            story.append(Paragraph(t("rpt.files_title"), s_sec1))
            frows = [[Paragraph(_clean(t("rpt.col_data")), s_thdr),
                      Paragraph(_clean(t("rpt.col_file")), s_thdr),
                      Paragraph(_clean(t("rpt.col_size")), s_thdr),
                      Paragraph("SHA-256", s_thdr)]]
            for f in integ["files"]:
                frows.append([Paragraph(_clean(f["label"]), s_tcell),
                              Paragraph(_clean(f["file"]), s_tcell),
                              Paragraph(_clean(f["size"]), s_tcell),
                              Paragraph(f["sha256"], s_hash)])
            ftbl = Table(frows, colWidths=[3.6 * cm, 4.2 * cm, 1.8 * cm,
                                           CONTENT_W - 9.6 * cm],
                         repeatRows=1, hAlign="LEFT")
            ftbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), C_NAVY),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [C_ROW_W, C_ROW_ALT]),
                ("LINEBELOW", (0, 0), (-1, -1), 0.3, C_BORDER),
                ("BOX", (0, 0), (-1, -1), 0.4, C_BORDER), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ]))
            story.append(ftbl)
        story.append(Spacer(1, 6))
        story.append(Paragraph(_clean(t("rpt.integrity_note")), s_body))

    # ══════════════════════════════════════════════════════════════════════════
    # SECTION: Extracted data (parent) + individual modules (children)
    # ══════════════════════════════════════════════════════════════════════════
    def _data_table(r, data_list, max_rows):
        """Readable table: chosen columns, widths by content, always page-wide."""
        if not data_list:
            return None
        if not isinstance(data_list[0], dict):
            data_list = [{"value": v} for v in data_list]
        cols = rc.columns(r, data_list)
        if not cols:
            return None
        # date + time columns get a fixed width that fits "2026-01-31 23:59:59" on one
        # line; the others share the rest by their weights
        time_w = 3.05 * cm
        n_time = sum(1 for f, _l, _w in cols if rc.is_time(f))
        if n_time == len(cols) or n_time * time_w > CONTENT_W * 0.6:
            n_time = 0
        rest = CONTENT_W - n_time * time_w
        total_w = sum(w for f, _l, w in cols if not (n_time and rc.is_time(f))) or 1
        widths = [time_w if n_time and rc.is_time(f) else rest * w / total_w
                  for f, _l, w in cols]
        rows = [[Paragraph(_clean(lbl), s_thdr) for _f, lbl, _w in cols]]
        for rec in data_list[:max_rows]:
            rows.append([Paragraph(_clean(rc.cell(rec, f)), s_tcell) for f, _l, _w in cols])
        tbl = Table(rows, colWidths=widths, repeatRows=1, hAlign="LEFT")
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), C_NAVY),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [C_ROW_W, C_ROW_ALT]),
            ("LINEBELOW", (0, 0), (-1, -1), 0.3, C_BORDER),
            ("BOX", (0, 0), (-1, -1), 0.4, C_BORDER),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
        ]))
        return tbl

    # ── Photo previews (thumbnail grid) ───────────────────────────────────────
    # Thumbnails are downscaled JPEGs written to a work folder inside the output folder
    # (keeps the PDF small and lets multiBuild re-read them on every pass; system temp
    # is never used for case data); the folder is removed after the build. Each photo
    # is shown only once even if several modules list it.
    import shutil
    thumb_dir = os.path.join(output_dir, "TEMP", "thumbs")
    shutil.rmtree(thumb_dir, ignore_errors=True)
    os.makedirs(thumb_dir, exist_ok=True)
    shown_photos: set = set()
    THUMB_COLS = 4
    THUMB_W = CONTENT_W / THUMB_COLS
    THUMB_BOX_W, THUMB_BOX_H = THUMB_W - 0.4 * cm, 3.3 * cm
    s_thumb = _st("thc", size=6.5, color=C_MUTED, align=TA_CENTER, after=0, leading=8)
    s_gal = _st("gal", font=FB, size=9, color=C_NAVY, before=8, after=4, leading=12)
    s_gal.keepWithNext = True

    def _thumb(path):
        """Downscaled JPEG copy in the temp folder as a reportlab Image; None if undecodable."""
        im = _thumb_image(path, 480)
        if im is None:
            return None
        try:
            out = os.path.join(thumb_dir, f"t{len(os.listdir(thumb_dir))}.jpg")
            im.save(out, "JPEG", quality=72)
            w, h = im.size
            sc = min(THUMB_BOX_W / w, THUMB_BOX_H / h)
            return Image(out, width=w * sc, height=h * sc)
        except Exception:
            return None

    def _gallery(photos):
        total = len(photos)
        cells = []
        for p, name in photos[:MAX_THUMBS_PDF]:
            img = _thumb(p) or Paragraph(t("rpt.no_preview"), s_thumb)
            cap = _short_name(name)
            cells.append([img, Spacer(1, 2), Paragraph(_xml_escape(cap), s_thumb)])
        if not cells:
            return []
        while len(cells) % THUMB_COLS:
            cells.append("")
        rows = [cells[i:i + THUMB_COLS] for i in range(0, len(cells), THUMB_COLS)]
        tbl = Table(rows, colWidths=[THUMB_W] * THUMB_COLS, hAlign="LEFT")
        tbl.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "BOTTOM"),
            ("GRID", (0, 0), (-1, -1), 0.3, C_BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        out = [Paragraph(t("rpt.gallery").format(n=total), s_gal), tbl]
        if total > MAX_THUMBS_PDF:
            out.append(Paragraph(t("rpt.gallery_truncated").format(
                shown=MAX_THUMBS_PDF, total=total), s_body))
        return out

    data_results = [r for r in results if r.success and r.data]
    s_count = _st("cnt", size=8, color=C_MUTED, after=5, leading=10)

    def _result_block(r, max_rows):
        block = [Paragraph(_clean(r.label), s_sec1),
                 Paragraph(f"{r.count:,} {t('rpt.js_records')}", s_count)]
        if isinstance(r.data, list) and r.data:
            tbl = _data_table(r, r.data, max_rows)
            if tbl:
                block.append(tbl)
            if len(r.data) > max_rows:
                note = t("rpt.truncated").format(shown=max_rows, total=len(r.data))
                if getattr(r, "file_path", "") and os.path.isfile(r.file_path):
                    note += "  " + t("rpt.full_data").format(file=os.path.basename(r.file_path))
                block.append(Spacer(1, 3))
                block.append(Paragraph(_clean(note), s_body))
        elif isinstance(r.data, dict):
            kv = [[Paragraph(_clean(field_label(k)), s_hdr),
                   Paragraph(_clean(rc.fmt(k, v, 300)), s_cell)]
                  for k, v in r.data.items() if v not in (None, "", [], {})]
            if kv:
                kv_tbl = Table(kv, colWidths=[5 * cm, CONTENT_W - 5 * cm], hAlign="LEFT")
                kv_tbl.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (0, -1), C_BLUE_L),
                    ("ROWBACKGROUNDS", (1, 0), (1, -1), [C_ROW_W, C_ROW_ALT]),
                    ("GRID", (0, 0), (-1, -1), 0.4, C_BORDER), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                ]))
                block.append(kv_tbl)
        block.extend(_gallery(_collect_photos(r, shown_photos)))
        return block

    # One section per group (Communication, Media, Device activity…), each on a new
    # page; keepWithNext keeps a module heading with its table (no KeepTogether →
    # stable pagination and TOC).
    for group_key_label, members in rc.grouped(data_results):
        story.append(PageBreak())
        story.append(Paragraph(_clean(group_key_label), s_sec0))
        for r in members:
            group = rc.spec_of(r)[0]
            story.extend(_result_block(r, rc.PDF_ROWS.get(group, MAX_ROWS_PDF)))
            story.append(Spacer(1, 14))

    try:
        doc.multiBuild(story)
    finally:
        shutil.rmtree(thumb_dir, ignore_errors=True)
        try:
            os.rmdir(os.path.dirname(thumb_dir))      # TEMP, once empty
        except OSError:
            pass
    return pdf_path


def generate_excel_report(results: list, device_info: dict, output_dir: str,
                          case_meta: dict | None = None) -> str:
    """Excel workbook (.xlsx): device and case sheet, summary with links, integrity
    sheet (import protocol, checksums) and one sheet per data table in report order.
    Every data sheet starts with the readable columns of the PDF / HTML report and then
    keeps every other field, so nothing of the JSON output is lost; dates are real
    Excel dates and each sheet is an Excel table (filter, sort, banded rows)."""
    from openpyxl import Workbook
    from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table as XlTable, TableStyleInfo
    from . import report_columns as rc
    from .report_integrity import integrity as _integrity
    from .version import full_version

    NAVY, BLUE, LABEL, MUTED = "0D2149", "2A6FC4", "E9EEFA", "5A6B82"
    GROUP_TAB = {"device": "0D2149", "comm": "1F5FB0", "internet": "00A3CC",
                 "apps": "6A4FB3", "media": "1B7A3D", "activity": "C77700",
                 "backup": "5A6B82", "other": "8A94A6"}
    F_TITLE = Font(name="Calibri", size=16, bold=True, color=NAVY)
    F_SUB = Font(name="Calibri", size=10, color=MUTED)
    F_HEAD = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    F_LBL = Font(name="Calibri", size=10, bold=True, color=NAVY)
    F_LINK = Font(name="Calibri", size=10, color="1F5FB0", underline="single")
    F_OK = Font(name="Calibri", size=10, bold=True, color="1B7A3D")
    F_ERR = Font(name="Calibri", size=10, bold=True, color="B3261E")
    F_MONO = Font(name="Consolas", size=9)
    FILL_HEAD = PatternFill("solid", fgColor=NAVY)
    FILL_SEC = PatternFill("solid", fgColor=BLUE)
    FILL_LBL = PatternFill("solid", fgColor=LABEL)
    TOP = Alignment(vertical="top", wrap_text=True)
    thin = Side(border_style="thin", color="CDD8EA")
    BORDER = Border(left=thin, right=thin, top=thin, bottom=thin)
    DATE_FMT = "yyyy-mm-dd hh:mm:ss"
    _bad = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F￾￿]")
    _dt_re = re.compile(r"^\d{4}-\d{2}-\d{2}( \d{2}:\d{2}(:\d{2})?)?$")

    def clean(v):
        """Value safe for xlsx: no illegal XML characters, at most 32 767 characters."""
        if v is None or isinstance(v, (bool, int, float, datetime.datetime)):
            return v
        s = _bad.sub("", str(v))
        return s if len(s) <= 32000 else s[:31999] + "…"

    def put(ws, row, col, value, font=None, fill=None, align=None, border=None, fmt=None):
        c = ws.cell(row=row, column=col, value=clean(value))
        if isinstance(c.value, str) and c.value.startswith("="):
            c.data_type = "s"               # text from the phone, never a formula
        if font: c.font = font
        if fill: c.fill = fill
        if align: c.alignment = align
        if border: c.border = border
        if fmt: c.number_format = fmt
        return c

    def title(ws, text, sub=""):
        put(ws, 1, 1, text, F_TITLE)
        ws.row_dimensions[1].height = 24
        if sub:
            put(ws, 2, 1, sub, F_SUB)

    def section(ws, row, text, width):
        for col in range(1, width + 1):
            put(ws, row, col, text if col == 1 else None, F_HEAD, FILL_SEC)
        return row + 1

    def kv(ws, row, rows, mono=False):
        for lbl, val in rows:
            put(ws, row, 1, lbl, F_LBL, FILL_LBL, TOP, BORDER)
            is_hash = mono and isinstance(val, str) and len(val) == 64 and " " not in val
            put(ws, row, 2, val, F_MONO if is_hash else None, None, TOP, BORDER)
            row += 1
        return row + 1

    timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ci = _case_info(case_meta)
    wb = Workbook()
    used_names: set = set()

    def sheet_name(label: str) -> str:
        # Excel: at most 31 characters, none of []:*?/\ and unique (case-insensitive)
        base = re.sub(r"[\[\]:*?/\\]", "-", str(label)).strip("' ")[:31] or "Data"
        name, n = base, 2
        while name.lower() in used_names:
            suffix = f" ({n})"
            name = base[:31 - len(suffix)] + suffix
            n += 1
        used_names.add(name.lower())
        return name

    # ── Device and case ───────────────────────────────────────────────────────
    ws_dev = wb.active
    ws_dev.title = sheet_name(t("rpt.device_sheet"))
    ws_dev.sheet_properties.tabColor = NAVY
    title(ws_dev, t("rpt.title"), f"ForenziQ Toolkit v{full_version()}  ·  "
          + t("rpt.generated").format(ts=timestamp))
    row = 4
    case_rows = [(t("ev.f_case"), ci["case_no"]), (t("ev.f_evidence_id"), ci["evidence"]),
                 (t("ev.f_examiner"), ci["examiner"]), (t("ev.f_org"), ci["org"]),
                 (t("ev.f_note"), ci["note"])]
    case_rows = [(k, v) for k, v in case_rows if v]
    if case_rows:
        row = section(ws_dev, row, t("rpt.case_details"), 2)
        row = kv(ws_dev, row, case_rows)
    row = section(ws_dev, row, t("rpt.device_info"), 2)
    dev = rc.device_rows(device_info)
    known = {k for k, _ in rc.DEVICE_FIELDS}
    # the other details of the extraction too (the sheet keeps everything)
    dev += [(_dev_label(k), v) for k, v in (device_info or {}).items()
            if k not in known and v not in (None, "", "N/A", [], {})
            and not isinstance(v, (dict, list))]
    row = kv(ws_dev, row, dev or [("Model", "N/A")])
    ws_dev.column_dimensions["A"].width = 30
    ws_dev.column_dimensions["B"].width = 80

    # ── Summary (filled in after the data sheets get their names) ────────────
    ws_sum = wb.create_sheet(sheet_name(t("rpt.summary")))
    ws_sum.sheet_properties.tabColor = BLUE

    # ── Integrity and acquisition log ─────────────────────────────────────────
    integ = _integrity(results, output_dir)
    if any(integ.values()):
        ws_int = wb.create_sheet(sheet_name(t("rpt.integrity_sheet")))
        ws_int.sheet_properties.tabColor = "5A6B82"
        title(ws_int, t("rpt.sec_integrity"))
        row = 3
        if integ["acquisition"]:
            row = section(ws_int, row, t("rpt.acq_title"), 4)
            row = kv(ws_int, row, integ["acquisition"], mono=True)
        if integ["evidence"]:
            row = section(ws_int, row, t("rpt.ev_title"), 4)
            row = kv(ws_int, row, integ["evidence"], mono=True)
        if integ["files"]:
            row = section(ws_int, row, t("rpt.files_title"), 4)
            for col, h in enumerate((t("rpt.col_data"), t("rpt.col_file"),
                                     t("rpt.col_size"), "SHA-256"), 1):
                put(ws_int, row, col, h, F_LBL, FILL_LBL, None, BORDER)
            row += 1
            for f in integ["files"]:
                put(ws_int, row, 1, f["label"], None, None, TOP, BORDER)
                put(ws_int, row, 2, f["file"], None, None, TOP, BORDER)
                put(ws_int, row, 3, f["size"], None, None, TOP, BORDER)
                put(ws_int, row, 4, f["sha256"], F_MONO, None, TOP, BORDER)
                row += 1
            row += 1
        put(ws_int, row, 1, t("rpt.integrity_note"), F_SUB)
        for col, w in zip("ABCD", (30, 40, 12, 70)):
            ws_int.column_dimensions[col].width = w

    # ── One sheet per data table, in report order ─────────────────────────────
    def to_date(s):
        if isinstance(s, str) and _dt_re.match(s):
            for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    return datetime.datetime.strptime(s, f)
                except ValueError:
                    pass
        return None

    sheet_of: dict = {}
    n_table = 0
    for group_label, members in rc.grouped([r for r in results if r.success and r.data]):
        for r in members:
            group = rc.spec_of(r)[0]
            ws = wb.create_sheet(sheet_name(r.label))
            ws.sheet_properties.tabColor = GROUP_TAB.get(group, "8A94A6")
            sheet_of[id(r)] = ws.title
            data = r.data
            if isinstance(data, dict):
                put(ws, 1, 1, t("rpt.col_key"), F_HEAD, FILL_HEAD)
                put(ws, 1, 2, t("rpt.col_value"), F_HEAD, FILL_HEAD)
                for i, (k, v) in enumerate(data.items(), 2):
                    put(ws, i, 1, field_label(k), F_LBL, FILL_LBL, TOP)
                    put(ws, i, 2, rc.fmt(k, v, 32000), None, None, TOP)
                ws.column_dimensions["A"].width = 32
                ws.column_dimensions["B"].width = 90
                ws.freeze_panes = "A2"
                continue
            if not isinstance(data, list) or not data:
                continue
            if not isinstance(data[0], dict):
                data = [{"value": v} for v in data]
            # readable report columns first, then every other field
            main = [(f, lbl) for f, lbl, _w in rc.columns(r, data)]
            shown = {f.split("|")[0] for f, _l in main}     # alternates stay as extra columns
            keys: list[str] = []
            for rec in data[:2000]:
                if isinstance(rec, dict):
                    for k in rec:
                        if k not in keys:
                            keys.append(k)
            # (a raw time is left out when its readable *_string / *_text twin is there)
            extra = [(k, "ID" if k in ("_id", "id") else field_label(k)) for k in keys
                     if k not in shown and "blob" not in k.lower()
                     and f"{k}_string" not in keys and f"{k}_text" not in keys
                     and any(isinstance(rec, dict) and rec.get(k) not in (None, "", [], {})
                             for rec in data[:2000])]
            cols = main + extra
            if not cols:
                continue
            headers, seen_h = [], set()
            for _f, lbl in cols:                 # an Excel table needs unique headers
                h, n = str(lbl) or "-", 2
                while h.lower() in seen_h:
                    h, n = f"{lbl} ({n})", n + 1
                seen_h.add(h.lower())
                headers.append(clean(h))
            for col, h in enumerate(headers, 1):
                put(ws, 1, col, h, F_HEAD, FILL_HEAD if col <= len(main) else FILL_SEC)
            widths = [len(h) + 4 for h in headers]
            is_dt = [rc.is_time(f) for f, _l in cols]
            for ri, rec in enumerate(data, 2):
                if not isinstance(rec, dict):
                    continue
                for ci_, (f, _l) in enumerate(cols):
                    if ci_ < len(main):
                        v = rc.cell(rec, f, limit=32000, collapse=False)
                    else:
                        raw = rec.get(f)
                        v = raw if (isinstance(raw, (int, float)) and not isinstance(raw, bool)
                                    and not rc.is_time(f) and not re.search(
                                        r"(time|date|size|bytes)", f, re.I)) \
                            else rc.fmt(f, raw, 32000)
                    if v in ("", None):
                        continue
                    d = to_date(v) if is_dt[ci_] or (isinstance(v, str) and len(v) in (10, 16, 19)) else None
                    if d is not None:
                        put(ws, ri, ci_ + 1, d, fmt=DATE_FMT)
                        widths[ci_] = max(widths[ci_], 19)
                    else:
                        put(ws, ri, ci_ + 1, v)
                        if ri < 300:
                            widths[ci_] = max(widths[ci_], min(len(str(v)) + 2, 60))
            for ci_, w in enumerate(widths, 1):
                ws.column_dimensions[get_column_letter(ci_)].width = max(8, min(w, 60))
            last = len(data) + 1
            n_table += 1
            tab = XlTable(displayName=f"T{n_table}",
                          ref=f"A1:{get_column_letter(len(cols))}{max(last, 2)}")
            tab.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
            ws.add_table(tab)
            ws.freeze_panes = "B2" if len(cols) > 3 else "A2"
            ws.row_dimensions[1].height = 20

    # ── Summary content ───────────────────────────────────────────────────────
    title(ws_sum, t("rpt.summary"), timestamp)
    heads = (t("rpt.col_group"), t("rpt.col_module"), t("rpt.col_status"),
             t("rpt.col_records"), t("rpt.col_file"), t("rpt.col_note"))
    for col, h in enumerate(heads, 1):
        put(ws_sum, 4, col, h, F_HEAD, FILL_HEAD, None, BORDER)
    row = 5
    for group_label, members in rc.grouped(results):
        for r in members:
            put(ws_sum, row, 1, group_label, None, None, TOP, BORDER)
            c = put(ws_sum, row, 2, r.label, None, None, TOP, BORDER)
            if id(r) in sheet_of:
                c.hyperlink = f"#'{sheet_of[id(r)]}'!A1"
                c.font = F_LINK
            put(ws_sum, row, 3, "OK" if r.success else t("rpt.status_err"),
                F_OK if r.success else F_ERR, None, TOP, BORDER)
            put(ws_sum, row, 4, r.count if r.success else None, None, None, TOP, BORDER)
            put(ws_sum, row, 5, os.path.basename(r.file_path) if getattr(r, "file_path", "")
                else "", None, None, TOP, BORDER)
            put(ws_sum, row, 6, "" if r.success else r.error, None, None, TOP, BORDER)
            row += 1
    for col, w in zip("ABCDEF", (24, 38, 10, 12, 34, 50)):
        ws_sum.column_dimensions[col].width = w
    ws_sum.freeze_panes = "A5"
    ws_sum.auto_filter.ref = f"A4:F{max(row - 1, 5)}"

    xlsx_path = os.path.join(output_dir, "report.xlsx")
    wb.save(xlsx_path)
    return xlsx_path


def generate_report(results: list, device_info: dict, output_dir: str,
                    case_meta: dict | None = None, file_name: str = "report.html",
                    subtitle: str | None = None) -> str:
    """HTML report with the same structure and look as the PDF report: cover with logos
    and case details, table of contents, device information, extraction summary and
    extracted data with photo previews. Tables stay interactive (search, sort, paging);
    printing renders all rows. Self-contained single file (logos and thumbnails embedded)."""
    import base64
    import io
    import html as _html
    from .version import full_version
    __version__ = full_version()

    timestamp = datetime.datetime.now().strftime("%d.%m.%Y %H:%M:%S")
    report_path = os.path.join(output_dir, file_name)

    manufacturer = device_info.get("manufacturer", "N/A")
    model        = device_info.get("model", "N/A")
    android      = device_info.get("android", "N/A")
    serial       = device_info.get("serial", "N/A")
    imei         = device_info.get("imei", "N/A")
    device_label = f"{manufacturer} {model}".strip() or "N/A"

    ci = _case_info(case_meta)
    cfg = ci["cfg"]
    no_case = t("rpt.no_case")

    ok_count   = sum(1 for r in results if r.success)
    fail_count = len(results) - ok_count
    total_rec  = sum(r.count for r in results if r.success)

    def esc(v) -> str:
        s = str(v) if v is not None else ""
        s = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F]", "", s)
        return _html.escape(s)

    def data_uri(path: str, max_px: int) -> str:
        """Embed an image (logo) as a PNG data URI; '' if missing/undecodable."""
        if not path or not os.path.isfile(path):
            return ""
        try:
            from PIL import Image as PILImage
            with PILImage.open(path) as im:
                im = im.convert("RGBA")
                im.thumbnail((max_px, max_px))
                buf = io.BytesIO()
                im.save(buf, "PNG", optimize=True)
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()
        except Exception:
            return ""

    # ── Header line (same as the PDF page header) ─────────────────────────────
    header_line = []
    if ci["case_no"]:
        header_line.append(f"{t('rpt.hdr_case')}: {ci['case_no']}")
    if ci["evidence"]:
        header_line.append(f"{t('rpt.hdr_evidence')}: {ci['evidence']}")
    header_line.append(device_label)
    header_text = "  ·  ".join(header_line)

    # ── Cover ─────────────────────────────────────────────────────────────────
    tool_logo = data_uri(_report_asset("forenziq_256.png"), 128) \
        if cfg.get("report_show_tool_logo", True) else ""
    company_logo = ""
    if cfg.get("report_show_company_logo", True):
        company_logo = data_uri(cfg.get("report_company_logo", "")
                                or _report_asset("company_logo.png"), 360)

    def kv_block(title, rows):
        trs = "".join(
            f'<tr><th>{esc(lbl)}</th><td>{esc(val) if val not in ("", None) else esc(no_case)}</td></tr>'
            for lbl, val in rows)
        return (f'<div class="cblock"><div class="cblock-h">{esc(title)}</div>'
                f'<table class="kv">{trs}</table></div>')

    cover = ['<section class="cover">',
             '<div class="brand-row"><div class="brand">']
    if tool_logo:
        cover.append(f'<img class="tool-logo" src="{tool_logo}" alt="ForenziQ">')
    cover.append('<div><div class="brand-name">ForenziQ <span>Toolkit</span></div>'
                 f'<div class="brand-sub">v{esc(__version__)}</div></div></div>')
    if company_logo:
        cover.append(f'<img class="company-logo" src="{company_logo}" alt="">')
    cover.append('</div>')
    cover.append(f'<h1 class="ctitle">{esc(t("rpt.title_upper"))}</h1>'
                 f'<div class="csub">{esc(subtitle or t("rpt.cover_subtitle"))}</div>'
                 '<div class="accent-bar"></div>')
    if cfg.get("report_show_case_details", True):
        cover.append(kv_block(t("rpt.case_details"), [
            (t("ev.f_case"), ci["case_no"]), (t("ev.f_evidence_id"), ci["evidence"]),
            (t("ev.f_examiner"), ci["examiner"]), (t("ev.f_org"), ci["org"]),
            (t("ev.f_note"), ci["note"]),
        ]))
    from . import report_columns as rc
    cover.append(kv_block(t("rpt.device_summary"),
                          rc.device_rows(device_info, True) or [("Model", "N/A")]))
    cover.append(f'<div class="muted">{esc(t("rpt.generated").format(ts=timestamp))}</div>')
    cover.append('</section>')

    # ── Device information ────────────────────────────────────────────────────
    def stat(num, label, cls):
        return f'<div class="stat {cls}"><div class="sn">{esc(num)}</div><div class="sl">{esc(label)}</div></div>'

    dev_fields = rc.device_rows(device_info) or [("Model", "N/A")]
    dev_rows = ""
    for i in range(0, len(dev_fields), 2):
        l = dev_fields[i]
        r2 = dev_fields[i + 1] if i + 1 < len(dev_fields) else ("", "")
        dev_rows += (f"<tr><th>{esc(l[0])}</th><td>{esc(l[1])}</td>"
                     f"<th>{esc(r2[0])}</th><td>{esc(r2[1])}</td></tr>")

    device_sec = (
        f'<section id="sec-device"><h2>{esc(t("rpt.device_info"))}</h2>'
        '<div class="stats">'
        + stat(len(results), t("rpt.modules_total"), "blue")
        + stat(ok_count, t("rpt.ok"), "green")
        + stat(fail_count, t("rpt.failed"), "red")
        + stat(f"{total_rec:,}", t("rpt.records_total"), "blue")
        + f'</div><table class="dev">{dev_rows}</table></section>')

    # ── Extraction summary ────────────────────────────────────────────────────
    sum_rows = ""
    order = {id(r): i for i, r in enumerate(results)}
    for r in [x for _g, rs in rc.grouped(results) for x in rs]:
        i = order[id(r)]
        name = (f'<a href="#mod-{i}">{esc(r.label)}</a>' if r.success and r.data
                else esc(r.label))
        status = ('<span class="ok">OK</span>' if r.success
                  else f'<span class="err">{esc(t("rpt.status_err"))}</span>')
        sum_rows += (f"<tr><td>{name}</td><td>{status}</td>"
                     f"<td class='num'>{f'{r.count:,}' if r.success else ''}</td>"
                     f"<td>{'' if r.success else esc(r.error[:200])}</td></tr>")
    summary_sec = (
        f'<section id="sec-summary"><h2>{esc(t("rpt.summary"))}</h2>'
        '<table class="grid"><thead><tr>'
        f'<th>{esc(t("rpt.col_module"))}</th><th>{esc(t("rpt.col_status"))}</th>'
        f'<th>{esc(t("rpt.col_records"))}</th><th>{esc(t("rpt.col_note"))}</th>'
        f'</tr></thead><tbody>{sum_rows}</tbody></table></section>')

    # ── Integrity and acquisition log ─────────────────────────────────────────
    from .report_integrity import integrity as _integrity
    integ = _integrity(results, output_dir)

    def kv_rows(rows):
        out = ""
        for lbl, val in rows:
            mono = len(str(val)) == 64 and " " not in str(val)
            out += (f"<tr><th>{esc(lbl)}</th>"
                    f"<td{' class=mono' if mono else ''}>{esc(val)}</td></tr>")
        return f'<table class="kv">{out}</table>'

    integrity_sec = ""
    if any(integ.values()):
        parts = [f'<section id="sec-integrity" class="pb"><h2>{esc(t("rpt.sec_integrity"))}</h2>']
        if integ["acquisition"]:
            parts.append(f'<h3>{esc(t("rpt.acq_title"))}</h3>' + kv_rows(integ["acquisition"]))
        if integ["evidence"]:
            parts.append(f'<h3>{esc(t("rpt.ev_title"))}</h3>' + kv_rows(integ["evidence"]))
        if integ["files"]:
            trs = "".join(f'<tr><td>{esc(f["label"])}</td><td>{esc(f["file"])}</td>'
                          f'<td class="num">{esc(f["size"])}</td>'
                          f'<td class="mono">{esc(f["sha256"])}</td></tr>'
                          for f in integ["files"])
            parts.append(f'<h3>{esc(t("rpt.files_title"))}</h3><table class="grid"><thead><tr>'
                         f'<th>{esc(t("rpt.col_data"))}</th><th>{esc(t("rpt.col_file"))}</th>'
                         f'<th>{esc(t("rpt.col_size"))}</th><th>SHA-256</th></tr></thead>'
                         f'<tbody>{trs}</tbody></table>')
        parts.append(f'<p class="muted">{esc(t("rpt.integrity_note"))}</p></section>')
        integrity_sec = "".join(parts)

    # ── Extracted data (tables as JSON for the JS engine, KV and galleries as HTML) ──
    shown_photos: set = set()
    js_tables = {}
    mod_html = []
    toc_mods = []
    data_results = [(i, r) for i, r in enumerate(results) if r.success and r.data]

    def gallery(photos) -> str:
        total = len(photos)
        if not total:
            return ""
        figs = []
        for p, name in photos[:MAX_THUMBS]:
            im = _thumb_image(p, 360)
            rel = os.path.relpath(p, output_dir) if os.path.splitdrive(p)[0].lower() == \
                os.path.splitdrive(os.path.abspath(output_dir))[0].lower() else p
            href = esc(rel.replace(os.sep, "/"))
            if im is not None:
                buf = io.BytesIO()
                im.save(buf, "JPEG", quality=70)
                src = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
                pic = f'<img src="{src}" alt="{esc(name)}" loading="lazy">'
            else:
                pic = f'<div class="nopv">{esc(t("rpt.no_preview"))}</div>'
            figs.append(f'<figure><a href="{href}" target="_blank" title="{esc(name)}">{pic}</a>'
                        f'<figcaption>{esc(name)}</figcaption></figure>')
        out = (f'<h4>{esc(t("rpt.gallery").format(n=total))}</h4>'
               f'<div class="gallery">{"".join(figs)}</div>')
        if total > MAX_THUMBS:
            out += (f'<p class="muted">{esc(t("rpt.gallery_truncated").format(shown=MAX_THUMBS, total=total))}</p>')
        return out

    def module_html(i, r) -> str:
        body = ""
        if isinstance(r.data, list) and r.data and isinstance(r.data[0], dict):
            # the same readable columns and values as the PDF (all rows; the JSON,
            # Excel and CSV outputs keep every field)
            cols = rc.columns(r, r.data)
            js_tables[i] = {
                "columns": [lbl for _f, lbl, _w in cols],
                "rows": [[rc.cell(rec, f, limit=None) for f, _l, _w in cols] for rec in r.data],
            }
            body = f'<div class="dtable" data-mod="{i}"></div>'
        elif isinstance(r.data, list):
            js_tables[i] = {"columns": [t("res.value_col")],
                            "rows": [[str(v)] for v in r.data]}
            body = f'<div class="dtable" data-mod="{i}"></div>'
        elif isinstance(r.data, dict):
            trs = "".join(f"<tr><th>{esc(field_label(k))}</th><td>{esc(rc.fmt(k, v, 2000))}</td></tr>"
                          for k, v in r.data.items() if v not in (None, "", [], {}))
            body = f'<table class="kv">{trs}</table>'
        body += gallery(_collect_photos(r, shown_photos))
        return (f'<section class="module" id="mod-{i}"><h3>{esc(r.label)}'
                f'<span class="cnt">{r.count:,} {esc(t("rpt.js_records"))}</span></h3>'
                f'{body}</section>')

    # one section per group (Communication, Media, Device activity…)
    order = {id(r): i for i, r in data_results}
    group_secs = []
    for g, (group_label, members) in enumerate(rc.grouped([r for _i, r in data_results])):
        items = []
        for r in members:
            i = order[id(r)]
            mod_html.append(module_html(i, r))
            items.append(f'<li><a href="#mod-{i}">{esc(r.label)}</a></li>')
        toc_mods.append(f'<li><a href="#grp-{g}">{esc(group_label)}</a><ol>{"".join(items)}</ol></li>')
        group_secs.append(f'<section id="grp-{g}" class="pb"><h2>{esc(group_label)}</h2>'
                          + "".join(mod_html) + "</section>")
        mod_html.clear()
    data_sec = "".join(group_secs)

    # ── Table of contents ─────────────────────────────────────────────────────
    toc = (f'<nav class="toc pb"><h2>{esc(t("rpt.toc"))}</h2><ol>'
           f'<li><a href="#sec-device">{esc(t("rpt.device_info"))}</a></li>'
           f'<li><a href="#sec-summary">{esc(t("rpt.summary"))}</a></li>')
    if integrity_sec:
        toc += f'<li><a href="#sec-integrity">{esc(t("rpt.sec_integrity"))}</a></li>'
    toc += "".join(toc_mods)
    toc += "</ol></nav>"

    js_data = json.dumps(js_tables, ensure_ascii=False).replace("</", "<\\/")
    js_tr = json.dumps({
        "search": t("rpt.js_search"), "no_data": t("rpt.js_no_data"),
        "shown": t("rpt.js_shown"), "prev": t("rpt.js_prev"), "next": t("rpt.js_next"),
    }, ensure_ascii=False).replace("</", "<\\/")

    footer_left = f"ForenziQ Toolkit v{__version__}  ·  {timestamp}"

    css = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:Arial,'Segoe UI',sans-serif;background:#e9edf3;color:#1a2233;font-size:13px;line-height:1.45}
a{color:#1f5fb0;text-decoration:none}a:hover{text-decoration:underline}
.topbar{position:sticky;top:0;z-index:10;background:#0d2149;color:#cdd8ea;font-size:12px;
  display:flex;align-items:center;gap:16px;padding:8px 24px}
.topbar .hl{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.topbar button{background:#00a3cc;border:0;color:#fff;font-weight:700;border-radius:4px;padding:5px 12px;cursor:pointer}
.page{max-width:1120px;margin:24px auto;background:#fff;box-shadow:0 2px 14px rgba(13,33,73,.12);padding:44px 52px}
section,nav{margin-bottom:34px}
h2{font-size:19px;color:#0d2149;margin-bottom:12px}
h3{font-size:15px;color:#1f5fb0;margin:22px 0 8px;display:flex;align-items:baseline;gap:10px}
h3 .cnt{font-size:11px;color:#5a6b82;font-weight:400}
h4{font-size:12px;color:#0d2149;margin:14px 0 6px}
.muted{color:#5a6b82;font-size:11px;margin-top:6px}
/* cover */
.cover{min-height:900px}
.brand-row{display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid #cdd8ea;padding-bottom:12px}
.brand{display:flex;align-items:center;gap:10px}
.tool-logo{width:52px;height:52px}
.company-logo{max-width:200px;max-height:62px}
.brand-name{font-size:20px;font-weight:700;color:#0d2149}.brand-name span{color:#00a3cc}
.brand-sub{font-size:10px;color:#5a6b82}
.ctitle{font-size:40px;color:#0d2149;margin-top:120px;letter-spacing:.5px}
.csub{font-size:17px;color:#1f5fb0;margin-top:4px}
.accent-bar{width:150px;height:4px;background:#00a3cc;margin:14px 0 46px}
.cblock{margin-bottom:24px}
.cblock-h{background:#0d2149;color:#fff;font-weight:700;padding:6px 12px}
/* tables */
table{border-collapse:collapse;width:100%}
table.kv th,table.dev th{background:#e9eefa;color:#0d2149;text-align:left;width:220px;font-weight:700}
table.dev th{background:#2a6fc4;color:#fff;width:160px}
table.kv th,table.kv td,table.dev th,table.dev td,table.grid th,table.grid td{border:1px solid #cdd8ea;padding:6px 10px;vertical-align:top;overflow-wrap:anywhere}
table.kv tr:nth-child(even) td,table.dev tr:nth-child(odd) td{background:#eef3fb}
table.grid thead th{background:#2a6fc4;color:#fff;text-align:left;white-space:nowrap}
table.grid tbody tr:nth-child(even) td{background:#eef3fb}
table.grid td.num{text-align:right}
td.mono{font-family:Consolas,'Courier New',monospace;font-size:11px;word-break:break-all}
.ok{color:#1b7a3d;font-weight:700}.err{color:#b3261e;font-weight:700}
.stats{display:grid;grid-template-columns:repeat(4,1fr);margin-bottom:18px;border:1px solid #cdd8ea}
.stat{text-align:center;padding:14px 6px;border-right:1px solid #cdd8ea;background:#e9eefa}
.stat:last-child{border-right:0}.stat.green{background:#e6f4ea}.stat.red{background:#fdecea}
.stat .sn{font-size:26px;font-weight:700;color:#1f5fb0}.stat.green .sn{color:#1b7a3d}.stat.red .sn{color:#b3261e}
.stat .sl{font-size:11px;color:#5a6b82}
/* toc */
.toc ol{list-style:none;counter-reset:a}
.toc>ol>li{font-weight:700;padding:5px 0;border-bottom:1px dotted #cdd8ea}
.toc ol ol{font-weight:400;margin:4px 0 0 22px}
.toc ol ol li{padding:2px 0}
/* interactive tables */
.tbar{display:flex;align-items:center;gap:10px;margin:4px 0 6px;flex-wrap:wrap}
.tbar input{flex:0 1 300px;border:1px solid #cdd8ea;border-radius:4px;padding:5px 9px;font-size:12px}
.tbar input:focus{outline:2px solid #00a3cc;border-color:#00a3cc}
.tbar .pinfo{margin-left:auto;color:#5a6b82;font-size:11px}
.pager button{border:1px solid #cdd8ea;background:#fff;color:#1f5fb0;border-radius:4px;padding:3px 8px;margin-left:2px;cursor:pointer;font-size:11px}
.pager button.active{background:#1f5fb0;color:#fff;border-color:#1f5fb0}
.pager button:disabled{opacity:.4;cursor:default}
.twrap{overflow-x:auto}
table.grid th.sortable{cursor:pointer;user-select:none}
table.grid th.asc::after{content:' ▲'}table.grid th.desc::after{content:' ▼'}
mark{background:#fff1a8;padding:0 1px}
/* gallery */
.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
figure{border:1px solid #cdd8ea;padding:6px;text-align:center;display:flex;flex-direction:column;justify-content:flex-end}
figure img{max-width:100%;max-height:130px;object-fit:contain;display:block;margin:0 auto}
figcaption{font-size:10px;color:#5a6b82;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.nopv{font-size:10px;color:#5a6b82;padding:40px 0}
footer{display:flex;justify-content:space-between;color:#5a6b82;font-size:11px;border-top:1px solid #cdd8ea;padding-top:10px;margin-top:30px}
@media print{
  body{background:#fff}.topbar,.tbar{display:none}
  .page{box-shadow:none;margin:0;max-width:none;padding:0}
  .cover{min-height:0;page-break-after:always}.pb{page-break-before:always}
  h2,h3,h4{page-break-after:avoid}figure,tr{page-break-inside:avoid}
  thead{display:table-header-group}a{color:inherit}
}
"""

    js = """
const TABLES = %s, TR = %s, PAGE = 50;
const st = {};
function esc(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');}
function hl(s,q){if(!q)return esc(s);const re=new RegExp('('+q.replace(/[.*+?^${}()|[\\]\\\\]/g,'\\\\$&')+')','gi');return esc(s).replace(re,'<mark>$1</mark>');}
function init(el){
  const i=el.dataset.mod, m=TABLES[i]; st[i]={page:0,q:'',col:-1,dir:1,all:false};
  const th=m.columns.map((c,ci)=>`<th class="sortable" id="th-${i}-${ci}" onclick="sortT(${i},${ci})">${esc(c)}</th>`).join('');
  el.innerHTML=`<div class="tbar"><input placeholder="${esc(TR.search)}" oninput="filt(${i},this.value)">
    <span class="pinfo" id="pi-${i}"></span><span class="pager" id="pg-${i}"></span></div>
    <div class="twrap"><table class="grid"><thead><tr>${th}</tr></thead><tbody id="tb-${i}"></tbody></table></div>`;
  render(i);
}
function render(i){
  const m=TABLES[i], s=st[i]; let rows=m.rows;
  if(s.q){const q=s.q.toLowerCase(); rows=rows.filter(r=>r.some(c=>c.toLowerCase().includes(q)));}
  if(s.col>=0){rows=[...rows].sort((a,b)=>{const x=a[s.col],y=b[s.col];const nx=parseFloat(x),ny=parseFloat(y);
    if(!isNaN(nx)&&!isNaN(ny)&&String(nx)===x.trim()&&String(ny)===y.trim())return (nx-ny)*s.dir;
    return x.localeCompare(y)*s.dir;});}
  const total=rows.length, size=s.all?Math.max(total,1):PAGE, pages=Math.max(1,Math.ceil(total/size));
  s.page=Math.min(s.page,pages-1);
  const slice=rows.slice(s.page*size,(s.page+1)*size);
  m.columns.forEach((_,ci)=>{const h=document.getElementById(`th-${i}-${ci}`);h.classList.remove('asc','desc');if(s.col===ci)h.classList.add(s.dir===1?'asc':'desc');});
  document.getElementById('tb-'+i).innerHTML = slice.length
    ? slice.map(r=>'<tr>'+r.map(c=>`<td>${hl(c,s.q)}</td>`).join('')+'</tr>').join('')
    : `<tr><td colspan="${m.columns.length}">${esc(TR.no_data)}</td></tr>`;
  const from=total?s.page*size+1:0, to=Math.min((s.page+1)*size,total);
  document.getElementById('pi-'+i).textContent=TR.shown.replace('{from}',from).replace('{to}',to).replace('{total}',total);
  let p=`<button onclick="go(${i},${s.page-1})" ${s.page===0?'disabled':''}>${esc(TR.prev)}</button>`;
  const lo=Math.max(0,s.page-2), hi=Math.min(pages-1,s.page+2);
  if(lo>0)p+=`<button onclick="go(${i},0)">1</button>${lo>1?'…':''}`;
  for(let k=lo;k<=hi;k++)p+=`<button class="${k===s.page?'active':''}" onclick="go(${i},${k})">${k+1}</button>`;
  if(hi<pages-1)p+=`${hi<pages-2?'…':''}<button onclick="go(${i},${pages-1})">${pages}</button>`;
  p+=`<button onclick="go(${i},${s.page+1})" ${s.page>=pages-1?'disabled':''}>${esc(TR.next)}</button>`;
  document.getElementById('pg-'+i).innerHTML=p;
}
function go(i,p){st[i].page=p;render(i);}
function filt(i,v){st[i].q=v;st[i].page=0;render(i);}
function sortT(i,c){const s=st[i];if(s.col===c)s.dir*=-1;else{s.col=c;s.dir=1;}s.page=0;render(i);}
document.querySelectorAll('.dtable').forEach(init);
// Printing / "Save as PDF" from the browser → all rows, not just the current page
window.addEventListener('beforeprint',()=>{for(const i in st){st[i].all=true;st[i].page=0;render(i);}});
window.addEventListener('afterprint',()=>{for(const i in st){st[i].all=false;render(i);}});
""" % (js_data, js_tr)

    html = (
        f'<!DOCTYPE html>\n<html lang="{get_lang()}">\n<head>\n<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f'<meta name="generator" content="ForenziQ Toolkit v{esc(__version__)}">\n'
        f'<title>{esc(t("rpt.title"))} — {esc(device_label)}</title>\n'
        f'<style>{css}</style>\n</head>\n<body>\n'
        f'<div class="topbar"><span class="hl">{esc(header_text)}</span>'
        f'<span>ForenziQ Toolkit v{esc(__version__)}</span>'
        f'<button onclick="window.print()">🖨 {esc(t("rpt.print"))}</button></div>\n'
        '<div class="page">\n'
        + "".join(cover) + toc + device_sec + summary_sec + integrity_sec + data_sec
        + f'<footer><span>{esc(footer_left)}</span><span>{esc(header_text)}</span></footer>\n'
        f'</div>\n<script>{js}</script>\n</body>\n</html>\n'
    )

    with open(report_path, "w", encoding="utf-8") as f:
        f.write(html)
    return report_path


# ── Report of tagged items ────────────────────────────────────────────────────

class _TaggedGroup:
    """Result-like group of tagged records from one source (file + section)."""

    def __init__(self, module: str, label: str, data: list, columns: list | None = None):
        self.module = module
        self.label = label
        self.data = data
        self.columns = columns           # explicit report columns (see report_columns.columns)
        self.count = len(data)
        self.success = True
        self.error = ""
        self.file_path = ""


def generate_tagged_reports(output_dir: str, tag: str | None = None,
                            device_info: dict | None = None,
                            case_meta: dict | None = None) -> tuple[str, str, int]:
    """PDF + HTML report containing only tagged records (optionally one tag).

    Records are grouped by source; each row starts with its tags, notes, the examiner
    who tagged it and the SHA-256 of the source file at tagging time.
    Returns (pdf_path, html_path, item_count).
    """
    from .case_tags import CaseTags, audit, load_case_context
    ctx_dev, ctx_case = load_case_context(output_dir)
    device_info = device_info or ctx_dev
    case_meta = case_meta or ctx_case
    with CaseTags(output_dir) as ct:
        items = ct.tagged_items(tag)
    if not items:
        raise ValueError(t("tag.none_tagged"))

    def _label(fname: str, section: str) -> str:
        stem = os.path.splitext(fname)[0]
        key = {"browser_history": "mod.browser", "wifi_networks": "mod.wifi",
               "media_files": "mod.media", "apps_installed": "mod.apps"}.get(stem, f"mod.{stem}")
        base = t(key) if has(key) else stem.replace("_", " ").capitalize()
        return f"{base} – {section}" if section else base

    groups: dict[tuple, list] = {}
    for it in items:
        rec = it["record"] if isinstance(it["record"], dict) else {"value": it["record"]}
        row = {t("tag.col_tags"): ", ".join(it["tags"]),
               t("tag.col_note"): " | ".join(it["notes"])}
        for k, v in rec.items():
            row[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
        row[t("tag.col_examiner")] = f'{it["examiner"]} · {(it["tagged_at"] or "").replace("T", " ")}'
        row[t("tag.col_source")] = f'{it["file"]} · SHA-256 {(it["source_sha256"] or "-")[:16]}…'
        groups.setdefault((it["file"], it["section"]), []).append(row)

    from . import report_columns as rc
    results = []
    fixed_head = [(t("tag.col_tags"), 2.2), (t("tag.col_note"), 2.6)]
    fixed_tail = [(t("tag.col_examiner"), 2.6), (t("tag.col_source"), 3.2)]
    for (fname, section), rows in groups.items():
        # every row gets all columns of its group (records of one source can differ)
        cols = list(dict.fromkeys(k for r in rows for k in r))
        data = [{c: r.get(c, "") for c in cols} for r in rows]
        # the record's readable columns as in the normal report for this source file;
        # tags, note, examiner and source hash are always shown
        fixed = {k for k, _w in fixed_head + fixed_tail}
        src = _TaggedGroup(os.path.splitext(fname)[0], "", [{k: v for k, v in r.items() if k not in fixed}
                                                            for r in data])
        src.file_path = fname
        rec_cols = [c for c in rc.columns(src, src.data) if c[0] not in fixed]
        report_cols = ([(k, k, w) for k, w in fixed_head] + rec_cols
                       + [(k, k, w) for k, w in fixed_tail])
        results.append(_TaggedGroup(os.path.splitext(fname)[0], _label(fname, section), data,
                                    report_cols))

    subtitle = t("tag.report_subtitle") + (f" – {tag}" if tag else "")
    pdf = generate_pdf_report(results, device_info, output_dir, case_meta=case_meta,
                              file_name="report_tagged.pdf", subtitle=subtitle)
    html = generate_report(results, device_info, output_dir, case_meta=case_meta,
                           file_name="report_tagged.html", subtitle=subtitle)
    audit(output_dir, "tagged_report", tag=tag or "*", items=len(items),
          files=["report_tagged.pdf", "report_tagged.html"])
    return pdf, html, len(items)
