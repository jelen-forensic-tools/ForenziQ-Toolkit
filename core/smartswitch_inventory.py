"""
core/smartswitch_inventory.py — what a Samsung Smart Switch backup contains.

build_inventory() lists every category folder of a backup with a description, the
Android package it belongs to, how its files are stored (plain files, plain ZIP with
encrypted members, encrypted file…), the result of the decryption (per-category counters
of core.smartswitch.decrypt_backup) and which ForenziQ output files were made from it.

Descriptions are based on the analysis of real Smart Switch mobile-app backups
(Smart Switch 3.7.x, One UI 6) – see docs/smartswitch-mobile-format.md.
"""
from __future__ import annotations

import os
from pathlib import Path

# category → (description, Android package or "", ForenziQ outputs made from it)
CATEGORY_INFO: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "CONTACT": ("Contacts: Contact.bk (encrypted ZIP: one vCard file per account + profile.vcf, "
                "speed dials, groups) and CONTACT_JSON.zip (raw contacts as JSON per account, "
                "contact photos)", "com.samsung.android.app.contacts", ("contacts.json",)),
    "CALLLOG": ("Call log: CALLLOG.zip → call_log.exml (XML <CallLogs><CallLog>)",
                "com.samsung.android.dialer", ("call_logs.json",)),
    "GMMESSAGE": ("Google Messages: SMS / MMS / RCS backup database (SQLite without extension, "
                  "*_backup tables), message attachments media_*.jpg, d2d_item_info.json",
                  "com.google.android.apps.messaging", ("sms.json", "media_index.json")),
    "MESSAGE": ("Samsung Messages backup", "com.samsung.android.messaging", ("sms.json",)),
    "WIFICONFIG": ("Saved Wi-Fi networks incl. passwords: backup.conf / wpa_supplicant.conf "
                   "(network={} blocks), WifiConfigStore.xml", "com.android.wifi", ("wifi.json",)),
    "HOTSPOTSETTING": ("Mobile hotspot configuration (SSID, password)", "com.android.settings", ()),
    "BLUETOOTH": ("Paired (bonded) Bluetooth devices: bt_config_backup*.xml", "com.android.bluetooth",
                  ("bluetooth_devices.json",)),
    "APKFILE": ("Installed apps: AppList.bk (encrypted ZIP: AppList.json + icons) and per app the "
                "APK (<pkg>.enc = encrypted base APK, <pkg>_split_*.apk = plain splits) and app "
                "data (<pkg>.fuedata = Android backup)", "", ("apps_installed.json",)),
    "PREINSTALLAPKFILE": ("Updated pre-installed apps (same layout as APKFILE)", "",
                          ("apps_installed.json",)),
    "APKDENYLIST": ("Apps excluded from the transfer", "", ()),
    "DISABLEDAPPS": ("Disabled system apps (plain JSON)", "", ()),
    "RUNTIMEPERMISION": ("Runtime permissions / notification status per app (encrypted JSON)", "", ()),
    "PHOTO": ("Photos: storage layout below the folder, '_' appended to the extension, "
              "PHOTO_INFO.json_ manifest (original path, taken / modified, owner app)", "",
              ("media_index.json",)),
    "PHOTO_ORIGIN": ("Originals of edited photos (photo editor revert data)", "", ("media_index.json",)),
    "VIDEO": ("Videos (same layout as PHOTO, VIDEO_INFO.json_)", "", ("media_index.json",)),
    "VIDEO_ORIGIN": ("Originals of edited videos", "", ("media_index.json",)),
    "MUSIC": ("Audio files and voice recordings (MUSIC_INFO.json_: FileName = track title)", "",
              ("media_index.json",)),
    "DOCUMENT": ("Documents (PDF, Office…) from the storage", "", ("media_index.json",)),
    "ETCFILE": ("Other files (archives, APKs in Download)", "", ("media_index.json",)),
    "ETCFOLDER": ("Contents of the Download folder", "", ("media_index.json",)),
    "SAMSUNGNOTE": ("Samsung Notes: sdoc.bk (encrypted ZIP) with the notes database sdoc.db "
                    "(+WAL) in SmartSwitchRestoreDB/, the notes as .sdocx and *.list settings",
                    "com.samsung.android.app.notes", ("notes.json",)),
    "CALENDER": ("Calendar: list of calendars (calendars.json) and day stickers; events of "
                 "synchronised (Google) calendars are not part of the backup",
                 "com.samsung.android.calendar", ("calendar.json",)),
    "SCHEDULESETTING": ("Calendar app preferences", "com.samsung.android.calendar", ()),
    "ALARM": ("Alarms, bedtime alarm, alarm widget (alarm.exml…)", "com.sec.android.app.clockpackage",
              ("alarms.json",)),
    "WORLDCLOCK": ("World clock cities", "com.sec.android.app.clockpackage", ()),
    "DUALCLOCKWIDGET": ("Dual clock widget", "com.sec.android.app.clockpackage", ()),
    "CLIPBOARD": ("Clipboard history: BackupClipItem.db (text items) and image clips "
                  "clipboard/<time ms>/clip", "com.samsung.android.honeyboard", ("clipboard.json",)),
    "LANGUAGES": ("Keyboard: learned words, language models, typing statistics (SwiftKey engine)",
                  "com.samsung.android.honeyboard", ()),
    "RUNESTONE": ("Samsung device-intelligence logs (Customization Service): app usage, Bluetooth, "
                  "charging, headset, music, visited web pages, search keywords, places, settings "
                  "changes, phone use while moving, context events – JSON per table",
                  "com.samsung.android.rubin.app",
                  ("samsung_app_usage.json", "samsung_setting_change.json", "browser_history.json")),
    "SMART_SUGGESTIONS": ("Smart Suggestions: app action usage (shortcuts with time and app)",
                          "com.samsung.android.smartsuggestions", ("samsung_app_actions.json",)),
    "MYFILES": ("My Files app: index of local files, recently used files, accounts (SQLite + WAL)",
                "com.sec.android.app.myfiles", ("myfiles_recent.json", "myfiles_files.json")),
    "SAMSUNGPASS": ("Samsung Pass: saved sign-ins (TrustZone-protected passwords), event log, "
                    "app links", "com.samsung.android.samsungpass", ("samsung_pass_logins.json",)),
    "SHEALTH2": ("Samsung Health: SecureHealthData.db encrypted with a key from the device "
                 "keystore (not in the backup) – not readable", "com.sec.android.app.shealth", ()),
    "GALLERYEVENT": ("Gallery stories (titles, time ranges, files)", "com.sec.android.gallery3d", ()),
    "GALLERYSETTING": ("Gallery settings and album list", "com.sec.android.gallery3d", ()),
    "GALLERYWIDGET": ("Gallery widget", "com.samsung.android.widget.pictureframe", ()),
    "CAMERA": ("Camera settings and custom filters", "com.sec.android.app.camera", ()),
    "HOMESCREEN": ("Home screen layout (apps, folders, widgets)", "com.sec.android.app.launcher", ()),
    "LOCKSCREEN": ("Lock screen wallpaper / settings", "com.android.systemui", ()),
    "WALLPAPER": ("Home screen wallpaper", "com.android.systemui", ()),
    "WALLPAPER_SETTING": ("Wallpaper and colour palette settings", "com.samsung.android.app.dressroom", ()),
    "COLORTHEME": ("Colour theme", "com.samsung.android.themecenter", ()),
    "GLOBALSETTINGS": ("System settings (sound, display, accessibility…)", "com.android.settings", ()),
    "NOTIFICATION": ("Notification channels and settings per app", "com.android.systemui", ()),
    "QUICKPANEL": ("Quick panel tiles", "com.android.systemui", ()),
    "DISPLAYMANAGER": ("Display brightness settings", "", ()),
    "RINGTONE": ("Ringtone / notification sound selection", "", ()),
    "CALLOGSETTING": ("Call settings: blocked numbers, reject messages, call background…",
                      "com.samsung.android.app.telephonyui", ()),
    "CALLUI_SETTING": ("Call screen settings", "com.samsung.android.incallui", ()),
    "CALLUI_SETTING2": ("Call screen settings", "com.samsung.android.incallui", ()),
    "DIALERSETTING": ("Phone app settings", "com.samsung.android.dialer", ()),
    "CONTACTSETTING": ("Contacts app settings", "com.samsung.android.app.contacts", ()),
    "DIRECTDIALWIDGET": ("Direct dial widget", "com.samsung.android.app.contacts", ()),
    "PEOPLESTRIPE": ("People edge panel", "", ()),
    "APPSEDGEPANEL": ("Apps edge panel", "", ()),
    "TASKEDGEPANEL": ("Tasks edge panel", "", ()),
    "TOOLSEDGEPANEL": ("Tools edge panel", "", ()),
    "COCKTAILBARSERVICE": ("Edge panel settings", "", ()),
    "EDGELIGHTING": ("Edge lighting", "", ()),
    "EMERGENCYSOS": ("Emergency SOS settings and app list", "", ()),
    "SAFETYSETTING": ("Safety / send help message settings", "", ()),
    "FMM": ("Find My Mobile options", "com.samsung.android.fmm", ()),
    "GALAXYSTORE": ("Galaxy Store account and preferences", "com.sec.android.app.samsungapps", ()),
    "GAMELAUNCHER": ("Game Launcher settings", "com.samsung.android.game.gamehome", ()),
    "BIXBYVISION": ("Bixby Vision settings", "com.samsung.android.visionintelligence", ()),
    "AREMOJI_SETTINGS": ("AR Emoji camera settings", "com.samsung.android.aremoji", ()),
    "AREMOJI_STICKER": ("AR Emoji stickers", "com.sec.android.mimage.avatarstickers", ()),
    "CUSTOM_STICKERS": ("Custom stickers", "com.samsung.android.stickercenter", ()),
    "CALCULATOR": ("Calculator history / settings (binary)", "com.sec.android.app.popupcalculator", ()),
    "DEVICECONTROLS": ("Device controls", "", ()),
    "PARENTAL_CONTROLS": ("Parental controls settings", "", ()),
    "PHOTO_EDITOR_SETTING": ("Photo editor settings", "com.sec.android.mimage.photoretouching", ()),
    "PHOTO_SCREEN_SAVER": ("Photo screen saver", "", ()),
    "VIDEO_PLAYER_SETTING": ("Video player settings", "com.samsung.android.video", ()),
    "VIDEO_CALL_EFFECTS": ("Video call effects", "", ()),
    "VOLUME_MONITOR": ("Volume monitor data", "", ()),
    "EDITINGASSETS": ("Video editor background music", "com.sec.android.app.ve.vebgm", ()),
    "STUDIO": ("Video editor (Studio) projects and settings", "com.sec.android.app.vepreload", ()),
    "SHORTCUT": ("App shortcuts", "com.samsung.android.shortcutbackupservice", ()),
    "SMARTMANAGER": ("Device care: battery / app power settings", "com.samsung.android.lool", ()),
    "SMARTTHINGS": ("SmartThings: places, rooms, devices (binary)", "com.samsung.android.oneconnect", ()),
    "SAMSUNG_MEMBERS": ("Samsung Members settings", "com.samsung.android.voc", ()),
    "HOTKEY": ("Hot keys (failed category)", "", ()),
    "STORY_SERVICE": ("Story service", "", ()),
    "WEATHERSERVICE": ("Weather widget locations", "com.sec.android.daemonapp", ()),
    "SMARTSWITCH": ("Smart Switch preferences (external memory encryption mode)",
                    "com.sec.android.easyMover", ()),
    "SMARTSWITCH_LOG": ("Smart Switch log of the backup run (gzip text)", "com.sec.android.easyMover", ()),
}

ROOT_FILES = {
    "smartswitchbackupinf.bk": "Backup info: device name, display name, date, size (plain JSON)",
    "smartswitchbackupinfo.bk": "Backup info (plain JSON)",
    "smartswitchbackupinf.bk_backup": "Copy of the backup info",
    "smartswitchbackup.bk": "Device / account / category info of the backup (encrypted JSON: IMEI, "
                            "model, OS, accounts, per-category sizes and results)",
    "pathmap.json": "Map of short path keys (sNNN) to the original folders on the phone",
    ".nomedia": "Marker that hides the backup from the gallery",
}


def _package_from_icon(folder: Path) -> str:
    """Category folders carry the app icon '<package>.png_'."""
    try:
        for n in os.listdir(folder):
            if n.endswith(".png_"):
                return n[:-5]
    except OSError:
        pass
    return ""


def _storage(folder: Path) -> str:
    """How the category is stored, judged from its top-level files."""
    kinds = set()
    try:
        names = [n for n in os.listdir(folder) if not n.endswith(".png_")]
    except OSError:
        return ""
    for n in names:
        p = folder / n
        if p.is_dir():
            kinds.add("folder tree")
        elif n.lower() == "fail.bk":
            kinds.add("failed (fail.bk)")
        elif n.lower().endswith(".zip"):
            kinds.add("ZIP")
        elif n.lower().endswith((".bk", ".enc")):
            kinds.add("encrypted file")
        else:
            kinds.add("file")
    return ", ".join(sorted(kinds))


def build_inventory(root: Path, per_category: dict, output_dir: Path | None = None) -> dict:
    """Inventory of the backup *root*; *per_category* = stats['per_category'] of
    decrypt_backup; *output_dir* to report which outputs exist."""
    cats = []
    for name in sorted(os.listdir(root)):
        p = root / name
        if not p.is_dir():
            continue
        desc, pkg, outputs = CATEGORY_INFO.get(name.upper(), ("", "", ()))
        made = [o for o in outputs if output_dir is not None and (output_dir / o).exists()]
        c = per_category.get(name, {})
        icon_pkg = _package_from_icon(p)
        cats.append({
            "category": name,
            "description": desc or "(not described yet)",
            "package": icon_pkg or pkg,
            "package_source": "icon" if icon_pkg else ("known" if pkg else ""),
            "storage": _storage(p),
            "files": c.get("files", 0),
            "bytes": c.get("bytes", 0),
            "decrypted": c.get("decrypted", 0),
            "plain": c.get("plain", 0),
            "archives_unpacked": c.get("unzipped", 0),
            "media": c.get("media", 0),
            "app_packages": c.get("apk", 0),
            "not_decoded": c.get("undecoded", 0),
            "errors": c.get("errors", 0),
            "failed_in_backup": (p / "fail.bk").exists(),
            "forenziq_outputs": made,
        })
    root_files = [{"file": n, "description": ROOT_FILES.get(n.lower(), "")}
                  for n in sorted(os.listdir(root)) if (root / n).is_file()]
    return {"backup_root": str(root), "categories": cats, "root_files": root_files}
