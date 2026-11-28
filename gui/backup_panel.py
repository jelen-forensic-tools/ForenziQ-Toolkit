"""
gui/backup_panel.py – Panel for importing and extracting data from mobile backups.
"""
from __future__ import annotations

import os
import sys
import datetime
from pathlib import Path
from typing import Callable, Optional
from tkinter import filedialog
import customtkinter as ctk
from PIL import Image
from core.i18n import t
from .iconset import module_icon
from . import theme as th
from core.backup_importer import (BackupImporter, smartswitch_folder, BACKUP_FORMATS, IMPORT_MODULES, _fmt_label,
                                  _mod_label, format_available)
from core.export_formats import EXPORT_FORMATS

ACCENT      = "#00d4ff"
BG_CARD     = "#16213e"
BG_PANEL    = "#1a1a2e"
BG_LEFT     = "#0f1a30"
BG_DARK     = "#0a0f1e"
TEXT_MUTED  = "#888888"
TEXT_DIM    = "#555555"
GREEN       = "#00c853"
GREEN_DIM   = "#1a3d28"
RED         = "#ff5252"
ORANGE      = "#ff9800"
ORANGE_DIM  = "#3d2800"
WHITE       = "#ffffff"

# Format metadata for UI: key → (icon, i18n_sub_key, icon_color)
SEL_BG = "#1e2a4a"
# icons of the import modules (assets/icons/<key>.png)
MOD_ICON_KEYS = {
    "bkp_contacts": "contacts", "bkp_sms": "sms", "bkp_calls": "call_logs",
    "bkp_media": "media", "bkp_wifi": "wifi", "bkp_calendar": "calendar",
    "bkp_browser": "browser", "bkp_notes": "notes", "bkp_apps": "apps",
    "bkp_activity": "app_usage",
}

FORMAT_META: dict[str, tuple[str, str, str]] = {
    "auto":    ("🔍", "bkp.auto_sub",    ACCENT),
    "samsung": ("🔷", "bkp.samsung_sub", "#1e90ff"),
    "huawei":  ("🔶", "bkp.huawei_sub",  ORANGE),
    "miui":    ("🟠", "bkp.miui_sub",    ORANGE),
    "takeout": ("🟢", "bkp.takeout_sub", GREEN),
    "sony":    ("🟣", "bkp.sony_sub",    "#9c27b0"),
    "oneplus": ("🔴", "bkp.oneplus_sub", RED),
    "oppo":    ("🟩", "bkp.oppo_sub",    "#2e7d32"),
    "vivo":    ("🔵", "bkp.vivo_sub",    "#1565c0"),
    "motorola": ("🟦", "bkp.motorola_sub", "#0d47a1"),
    "lg":      ("🩷", "bkp.lg_sub",      "#d81b60"),
    "adb":     ("⚫", "bkp.adb_sub",     TEXT_MUTED),
}


class BackupImportPanel(ctk.CTkFrame):
    def __init__(self, master, accent: str = ACCENT,
                 on_finished: Optional[Callable] = None, **kwargs):
        super().__init__(master, fg_color="transparent", **kwargs)
        self.accent = accent
        # called with the output folder after a successful import (Results, Timeline…)
        self._on_finished = on_finished
        self._selected_fmt = ctk.StringVar(value="auto")
        self._fmt_btns: dict[str, ctk.CTkFrame] = {}
        self._backup_path: str = ""
        self._output_dir: str = ""
        self._last_output_base: str = ""
        # extra export formats (JSON is always written) and the Android layout option
        self._export_vars: dict[str, ctk.BooleanVar] = {
            k: ctk.BooleanVar(value=False) for k in EXPORT_FORMATS}
        self._android_var = ctk.BooleanVar(value=False)
        # SHA-256 of the source backup before the import (on by default: evidence)
        self._hash_var = ctk.BooleanVar(value=True)
        # encrypted backup: password asked for / user chose to read only the plain parts
        self._needs_password = False
        self._skip_password = False
        self._running = False
        self._importer: BackupImporter | None = None
        self._module_vars: dict[str, ctk.BooleanVar] = {
            k: ctk.BooleanVar(value=True) for k in IMPORT_MODULES
        }
        self._fmt_icons = self._load_fmt_icons()
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        self._build()

    def _load_fmt_icons(self) -> dict:
        """Load the brand icons of backup formats (works from source and from the .exe bundle)."""
        if getattr(sys, "frozen", False):
            base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
        else:
            base = os.path.dirname(os.path.dirname(__file__))
        folder = os.path.join(base, "assets", "formats")
        icons: dict = {}
        for key in BACKUP_FORMATS:
            p = os.path.join(folder, f"{key}.png")
            if os.path.isfile(p):
                try:
                    im = Image.open(p)
                    icons[key] = ctk.CTkImage(light_image=im, dark_image=im, size=(34, 34))
                except Exception:
                    pass
        return icons

    # ── UI construction ───────────────────────────────────────────────────────

    def _build(self):
        self.grid_rowconfigure(1, weight=1)

        self._build_topbar(self)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew")
        body.grid_columnconfigure(0, weight=3, minsize=380)
        body.grid_columnconfigure(1, weight=2, minsize=340)
        body.grid_rowconfigure(0, weight=1)

        self._build_log(body)
        self._build_config(body)

    def _build_topbar(self, parent):
        """Top bar – source selection + actions (the output folder is chosen automatically)."""
        tb = th.Toolbar(parent)
        tb.grid(row=0, column=0, sticky="ew", pady=(0, th.GAP))

        th.pack_row(
            th.secondary_button(tb.source, t("bkp.pick_file"), self._pick_file),
            th.secondary_button(tb.source, t("bkp.pick_folder"), self._pick_folder),
        )
        self._detected_badge = ctk.CTkLabel(tb.source, text="", font=th.f_small(),
                                            text_color=ACCENT, anchor="w")
        self._detected_badge.pack(side="left", padx=(16, 0))
        # Password of an encrypted Android / MIUI backup (shown only when needed)
        self._password_entry = ctk.CTkEntry(
            tb.source, width=180, height=th.BTN_H, show="•",
            placeholder_text=t("bkp.password"), fg_color=th.BG_INPUT,
            border_color=th.BORDER, font=th.f_body())

        self._status_bar = ctk.CTkLabel(tb.info, text="", font=th.f_body(),
                                        text_color=TEXT_MUTED, anchor="w")
        self._status_bar.pack(side="left")

        self._btn_run = th.primary_button(tb.actions, t("bkp.run"), self._run_import)
        self._btn_stop = th.danger_button(tb.actions, t("ext.stop"), self._stop_import,
                                          state="disabled")
        th.pack_row(self._btn_run, self._btn_stop)

    def _build_log(self, parent):
        """Left panel – import log."""
        self._log_card = th.LogCard(parent, t("ui.log"))
        self._log_card.grid(row=0, column=0, sticky="nsew", padx=(0, th.GAP))
        self._log_box = self._log_card.box

    def _build_config(self, parent):
        """Right panel – format and module selection."""
        self._modules = th.ModuleList(parent)
        self._modules.grid(row=0, column=1, sticky="nsew")
        right = self._modules.scroll

        self._modules.add_section(t("bkp.format_title"))
        for fmt_key in BACKUP_FORMATS:
            icon, sub_key, _ = FORMAT_META.get(fmt_key, ("📦", "", ACCENT))
            avail = format_available(fmt_key)
            frame = self._format_btn(right, row=self._modules.next_row(), icon=icon,
                                     title=_fmt_label(fmt_key),
                                     sub=t(sub_key) if avail else t("bkp.fmt_unavailable"),
                                     value=fmt_key, enabled=avail)
            self._fmt_btns[fmt_key] = frame

        self._modules.add_section(t("ui.modules"), all_text=t("ui.all"),
                                  none_text=t("ui.none"))
        for key in IMPORT_MODULES:
            self._modules.add(key, _mod_label(key), self._module_vars[key],
                              image=module_icon(MOD_ICON_KEYS.get(key, key), size=30),
                              emoji="📁")

        self._modules.add_section(t("bkp.export_title"), desc=t("bkp.export_desc"))
        for key, emoji in (("csv", "📄"), ("xlsx", "📊"), ("html", "🌐")):
            self._modules.add(f"exp_{key}", t(f"bkp.export_{key}"), self._export_vars[key],
                              emoji=emoji, in_all=False)
        self._modules.add("android_fs", t("bkp.android_opt"), self._android_var,
                          desc=t("bkp.android_desc"), emoji="📱", in_all=False)
        self._modules.add("hash_source", t("bkp.hash_opt"), self._hash_var,
                          desc=t("bkp.hash_desc"), emoji="🔐", in_all=False)

    def _format_btn(self, parent, row, icon, title, sub, value, enabled=True) -> ctk.CTkFrame:
        is_sel = self._selected_fmt.get() == value
        frame = ctk.CTkFrame(
            parent, fg_color=SEL_BG if is_sel else BG_CARD,
            border_width=1, border_color=ACCENT if is_sel else BG_CARD,
            corner_radius=th.RADIUS_ITEM, cursor="hand2" if enabled else "arrow",
        )
        frame.grid(row=row, column=0, padx=4, pady=3, sticky="ew")
        frame.grid_columnconfigure(1, weight=1)

        img = self._fmt_icons.get(value)
        if img is not None:
            ctk.CTkLabel(frame, text="", image=img, width=36).grid(
                row=0, column=0, rowspan=2, padx=(12, 8), pady=10)
        else:
            ctk.CTkLabel(frame, text=icon, font=ctk.CTkFont(size=20), width=36).grid(
                row=0, column=0, rowspan=2, padx=(12, 8), pady=10)
        ctk.CTkLabel(frame, text=title, font=th.f_bold(),
                     text_color=WHITE if enabled else TEXT_MUTED,
                     anchor="w").grid(row=0, column=1, sticky="w", pady=(10, 0), padx=(0, 8))
        ctk.CTkLabel(frame, text=sub, font=th.f_small(),
                     text_color=TEXT_MUTED if enabled else ORANGE,
                     anchor="w").grid(row=1, column=1, sticky="w", pady=(0, 10), padx=(0, 8))

        if not enabled:                      # "not available yet" – cannot be selected
            return frame
        for w in frame.winfo_children():
            w.bind("<Button-1>", lambda e, v=value: self._select_format(v))
        frame.bind("<Button-1>", lambda e, v=value: self._select_format(v))
        return frame

    # ── Interactions ──────────────────────────────────────────────────────────

    def _select_format(self, value: str):
        self._selected_fmt.set(value)
        for fmt_key, frame in self._fmt_btns.items():
            sel = fmt_key == value
            frame.configure(fg_color=SEL_BG if sel else BG_CARD,
                            border_color=ACCENT if sel else BG_CARD)

    def _pick_file(self):
        path = filedialog.askopenfilename(
            title=t("bkp.pick_file_title"),
            filetypes=[
                (t("bkp.all_backups"), "*.zip *.hbk *.bak *.bk *.enc *.ab *.gz *.tar *.tgz "
                                       "*.nbr *.lbf backupHistoryInfo.xml"),
                ("Samsung Smart Switch", "SmartSwitchBackup.bk SmartSwitchBackup.enc "
                                         "backupHistoryInfo.xml *.zip"),
                ("Huawei HiSuite",      "*.hbk"),
                ("MIUI Backup",         "*.bak"),
                ("Sony Xperia",         "*.bk"),
                ("ADB Backup",          "*.ab"),
                ("TAR/GZ",              "*.gz *.tar *.tgz"),
                (t("bkp.all_files"),    "*.*"),
            ],
        )
        if path:
            self._set_backup_path(path)

    def _pick_folder(self):
        path = filedialog.askdirectory(title=t("bkp.pick_folder_title"))
        if path:
            self._set_backup_path(path)

    def _set_backup_path(self, path: str):
        # the info file of a Smart Switch backup stands for its whole folder
        path = str(smartswitch_folder(path))
        self._backup_path = path
        p = Path(path)
        name = p.name if p.is_file() else p.name or str(p)

        # Auto-detect backup format – shown as the only on-screen feedback
        tmp = BackupImporter(path, "", "auto")
        detected = tmp.detect_format()
        self._detected_fmt = detected
        # Encrypted backup (Smart Switch with a password, Android / MIUI) → ask for the
        # backup password right away; the field stays visible to correct it later
        self._password_entry.delete(0, "end")
        self._skip_password = False
        self._needs_password = tmp.needs_password()
        if self._needs_password:
            self._password_entry.pack(side="left", padx=(12, 0))
            self.after(150, self._prompt_password)
        else:
            self._password_entry.pack_forget()
        if detected and detected != "unknown" and not format_available(detected):
            self._detected_badge.configure(
                text=f"{name}  →  {_fmt_label(detected)}  ({t('bkp.fmt_unavailable')})",
                text_color=ORANGE,
            )
        elif detected and detected != "unknown":
            self._detected_badge.configure(
                text=f"{name}  →  {_fmt_label(detected)}",
                text_color=ACCENT,
            )
        else:
            self._detected_badge.configure(text=name, text_color=TEXT_MUTED)

        # the output folder is chosen by the user when the import starts
        self._output_dir = ""

    def _run_import(self):
        if not self._backup_path:
            self._status_bar.configure(
                text=t("bkp.err_no_source"), text_color=RED
            )
            return

        detected = getattr(self, "_detected_fmt", "") or ""
        if self._selected_fmt.get() == "auto" and not format_available(detected):
            self._status_bar.configure(
                text=t("bkp.err_fmt_unavailable").format(
                    fmt=_fmt_label(detected) if detected and detected != "unknown"
                    else t("bkp.fmt_unknown")),
                text_color=RED)
            return

        # an encrypted backup needs its password before anything is written
        if getattr(self, "_needs_password", False):
            ok = BackupImporter(self._backup_path, "", "auto").check_password(
                self._password_entry.get())
            if (not self._password_entry.get() and not self._skip_password) or ok is False:
                if not self._prompt_password(wrong=bool(self._password_entry.get())):
                    self._status_bar.configure(text=t("bkp.err_need_password"), text_color=RED)
                    return

        selected = [k for k, v in self._module_vars.items() if v.get()]
        if not selected:
            self._status_bar.configure(
                text=t("bkp.err_no_modules"), text_color=RED
            )
            return

        # The user always chooses where the data go (never Documents / temp by default);
        # every import gets its own sub-folder there.
        base = filedialog.askdirectory(title=t("bkp.pick_output_title"),
                                       initialdir=self._last_output_base or None,
                                       mustexist=True)
        if not base:
            self._status_bar.configure(
                text=t("bkp.err_no_output"), text_color=RED
            )
            return
        self._last_output_base = base
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        stem = Path(self._backup_path).stem or "backup"
        self._output_dir = os.path.join(base, f"ForenziQ_Import_{stem}_{ts}")

        self._running = True
        self._btn_run.configure(state="disabled", text=t("bkp.running"))
        self._btn_stop.configure(state="normal")
        self._status_bar.configure(text=t("bkp.running"), text_color=ACCENT)
        self._log_clear()

        fmt = self._selected_fmt.get()
        self._importer = BackupImporter(
            self._backup_path, self._output_dir, fmt, password=self._password_entry.get(),
            export_formats=[k for k, v in self._export_vars.items() if v.get()],
            android_structure=self._android_var.get(),
            allow_no_password=self._skip_password, hash_source=self._hash_var.get())
        self._importer.run(
            modules=selected,
            log=self._log_append_ts,
            done=self._on_done,
            fmt=fmt,
        )

    def _stop_import(self):
        if self._importer:
            self._importer.stop()
        self._btn_stop.configure(state="disabled")
        self._status_bar.configure(text=t("bkp.stopped_msg") + "…", text_color=ORANGE)

    def _on_done(self, success: bool, msg: str):
        def _update():
            self._running = False
            self._btn_run.configure(state="normal", text=t("bkp.run"))
            self._btn_stop.configure(state="disabled")
            color = GREEN if success else ORANGE if "zastaven" in msg.lower() or "stopped" in msg.lower() else RED
            self._status_bar.configure(
                text=("✔ " if success else "■ " if "zastaven" in msg.lower() or "stopped" in msg.lower() else "✗ ") + msg,
                text_color=color,
            )
            if success and self._on_finished and self._output_dir:
                self._on_finished(self._output_dir)
            # the password could only be checked during the import (e.g. a ZIP archive)
            if not success and msg in (t("bkp.err_need_password"), t("bkp.err_wrong_password")):
                self._needs_password = True
                self._password_entry.pack(side="left", padx=(12, 0))
                if self._prompt_password(wrong=msg == t("bkp.err_wrong_password")):
                    self._run_import()
        self.after(0, _update)

    def _prompt_password(self, wrong: bool = False) -> bool:
        """Modal dialog asking for the backup password. The password is checked against
        the backup when that is possible before the import; a wrong one is asked again.
        True when a password was entered (and fits) or the user chose to go on without it
        (only the unencrypted parts are read), False when cancelled."""
        checker = BackupImporter(self._backup_path, "", "auto")
        dlg = ctk.CTkToplevel(self)
        dlg.title(t("bkp.pw_title"))
        dlg.geometry("520x240")
        dlg.resizable(False, False)
        dlg.transient(self.winfo_toplevel())
        dlg.grab_set()
        ctk.CTkLabel(dlg, text="🔒  " + t("bkp.pw_title"), font=th.f_title(),
                     anchor="w").pack(fill="x", padx=20, pady=(18, 4))
        ctk.CTkLabel(dlg, text=t("bkp.pw_prompt"), font=th.f_body(), wraplength=420,
                     justify="left", anchor="w").pack(fill="x", padx=20)
        entry = ctk.CTkEntry(dlg, show="•", height=th.BTN_H, fg_color=th.BG_INPUT,
                             border_color=th.BORDER, font=th.f_body(),
                             placeholder_text=t("bkp.password"))
        entry.pack(fill="x", padx=20, pady=(12, 2))
        msg = ctk.CTkLabel(dlg, text=t("bkp.pw_wrong") if wrong else "", font=th.f_small(),
                           text_color=RED, anchor="w")
        msg.pack(fill="x", padx=20)
        result = {"ok": False}

        def _ok(_e=None):
            pw = entry.get()
            if not pw:
                return
            if checker.check_password(pw) is False:
                msg.configure(text=t("bkp.pw_wrong"))
                entry.select_range(0, "end")
                return
            self._password_entry.delete(0, "end")
            self._password_entry.insert(0, pw)
            self._status_bar.configure(text="🔑 " + t("bkp.pw_ok_status"), text_color=GREEN)
            self._skip_password = False
            result["ok"] = True
            dlg.destroy()

        def _skip():
            self._password_entry.delete(0, "end")
            self._skip_password = True
            self._status_bar.configure(text="⚠ " + t("bkp.pw_skip_status"), text_color=ORANGE)
            result["ok"] = True
            dlg.destroy()

        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=20, pady=(10, 16))
        th.pack_row(th.primary_button(row, t("bkp.pw_ok"), _ok, width=110),
                    th.secondary_button(row, t("bkp.pw_skip"), _skip, width=190),
                    th.secondary_button(row, t("bkp.pw_cancel"), dlg.destroy, width=90))
        entry.bind("<Return>", _ok)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.after(50, entry.focus_set)
        self.wait_window(dlg)
        return result["ok"]

    # ── Log helpers ──────────────────────────────────────────────────────────

    def _log_clear(self):
        self._log_box.configure(state="normal")
        self._log_box.delete("1.0", "end")
        self._log_box.configure(state="disabled")

    def _log_append(self, text: str):
        self._log_box.configure(state="normal")
        self._log_box.insert("end", text + "\n")
        self._log_box.see("end")
        self._log_box.configure(state="disabled")

    def _log_append_ts(self, text: str):
        """Thread-safe log append with timestamp prefix."""
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        self.after(0, lambda t=text, s=ts: self._log_append(f"[{s}] {t}"))

    def refresh_lang(self):
        """Retranslate in place – static labels (formats, modules, headings) are handled
        by the global retranslate walk; here we only re-render the dynamic detection
        badge, without a new detection and without resetting the output folder."""
        if self._backup_path:
            name = Path(self._backup_path).name or self._backup_path
            detected = getattr(self, "_detected_fmt", None)
            if detected and detected != "unknown":
                self._detected_badge.configure(
                    text=f"{name}  →  {_fmt_label(detected)}", text_color=ACCENT)
            else:
                self._detected_badge.configure(text=name, text_color=TEXT_MUTED)
