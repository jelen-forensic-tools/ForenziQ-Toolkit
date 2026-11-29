"""Samsung Smart Switch decryption and import (synthetic backups, see ss_builder.py)."""
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import threading

import pytest

import ss_builder
from core import smartswitch as ss
from core.backup_importer import IMPORT_MODULES, BackupImporter
from core.backup_parsers import _parse_vcf


def _import(src, out, modules=None):
    imp = BackupImporter(str(src), str(out))
    logs, res, ev = [], {}, threading.Event()
    imp.run(modules or list(IMPORT_MODULES), logs.append,
            lambda ok, msg: (res.update(ok=ok, msg=msg), ev.set()))
    assert ev.wait(120)
    return imp, logs, res


def _load(out, name):
    p = os.path.join(out, name)
    return json.load(open(p, encoding="utf-8")) if os.path.isfile(p) else None


def test_session_key():
    assert ss.session_key_from_dummy(ss_builder.dummy_hex()) == ss_builder.KEY
    with pytest.raises(ss.SmartSwitchError):
        ss.session_key_from_dummy("AB" * 32)


def test_decrypt_blob_paddings():
    for pad in ("pkcs7", "zero"):
        dec = ss.decrypt_blob(ss_builder.KEY, ss_builder.enc(b"<a>hello</a>", pad=pad))
        assert dec.rstrip(b"\0") == b"<a>hello</a>"


def test_full_import(tmp_path):
    src = ss_builder.build(str(tmp_path))
    out = tmp_path / "out"
    imp, logs, res = _import(src, out)
    assert imp.detect_format() == "samsung"
    assert res["ok"], logs

    con = _load(out, "contacts.json")
    assert {"name": "Jan Černý", "phone": ["+420777111222"], "email": []} in con

    calls = _load(out, "call_logs.json")
    assert [(c["number"], c["type"], c["duration"]) for c in calls] == [
        ("+420777111222", "outgoing", "65 s"), ("+420602000000", "missed", "0 s")]

    sms = _load(out, "sms.json")
    assert [m["type"] for m in sms] == ["incoming", "outgoing", "incoming"]   # system row skipped
    assert sms[0]["address"] == "+420777111222" and sms[0]["body"] == "Ahoj, sraz v 5?"
    assert sms[2]["group"] and sms[2]["protocol"] == "RCS" and sms[2]["attachments"] == "image/jpeg"
    assert sms[2]["address"] == "+420777111222, +420602000000"

    wifi = {w["ssid"]: w for w in _load(out, "wifi.json")}
    assert set(wifi) == {"DomaWiFi", "Café", "Prace"}
    assert wifi["DomaWiFi"]["password"] == "tajneheslo" and wifi["Café"]["hidden"]

    assert _load(out, "apps_installed.json")[0]["package"] == "org.telegram.messenger"
    assert {b["url"] for b in _load(out, "browser_history.json")} == {"https://seznam.cz",
                                                                      "https://mapy.cz"}
    assert (out / "media_backup" / "20261101_101010.jpg").is_file()

    info = next(iter(_load(out, "import_summary.json")["smartswitch"].values()))
    assert info["ModelName"] == "SM-A137F"
    # the Samsung Notes blob is encrypted with the backup key but in an unknown format:
    # kept decrypted (valid padding), with the original next to it
    assert info["stats"].get("undecoded", 0) == 0
    notes = list(Path(out).rglob("sdoc.snmm"))
    assert notes and notes[0].with_name("sdoc.snmm.encrypted").is_file()
    assert os.path.isdir(info["decrypted_to"])


def test_zipped_backup(tmp_path):
    src = ss_builder.build(str(tmp_path))
    zp = shutil.make_archive(str(tmp_path / "ssbackup"), "zip", src)
    out = tmp_path / "out"
    imp, logs, _res = _import(zp, out, ["bkp_calls", "bkp_sms"])
    assert imp.detect_format() == "samsung"
    assert len(_load(out, "call_logs.json")) == 2, logs
    assert not (out / "TEMP").exists()      # intermediate files removed, kept in the output folder


def test_unsupported_dummy_is_reported(tmp_path):
    src = ss_builder.build(str(tmp_path))
    x = os.path.join(ss_builder.backup_root(src), "backupHistoryInfo.xml")
    text = open(x, encoding="utf-8").read()
    open(x, "w", encoding="utf-8").write(re.sub(r"<Dummy>.*?</Dummy>", "<Dummy>" + "AB" * 32 + "</Dummy>", text))
    _imp, logs, _res = _import(src, tmp_path / "out", ["bkp_calls"])
    assert any("password/PIN protected backups are not supported" in line for line in logs)


def test_vcard_quoted_printable_and_folding():
    text = ("BEGIN:VCARD\r\nVERSION:2.1\r\nFN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=C5=BDlu=C5=A5ou=\r\n"
            "=C4=8Dk=C3=BD k=C5=AF=C5=88\r\nTEL:123\r\nEND:VCARD\r\n"
            "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Long\r\n  Name\r\nitem1.TEL:456\r\nEND:VCARD\r\n")
    assert _parse_vcf(text) == [{"name": "Žluťoučký kůň", "phone": ["123"], "email": []},
                                {"name": "Long Name", "phone": ["456"], "email": []}]


def test_mobile_backup_decrypted(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    imp, logs, res = _import(src, out)
    assert imp.detect_format() == "samsung"
    assert res["ok"], logs

    assert {"name": "Jan Černý", "phone": ["+420777111222"], "email": []} in _load(out, "contacts.json")
    assert len(_load(out, "call_logs.json")) == 2
    assert [m["type"] for m in _load(out, "sms.json")] == ["incoming", "outgoing", "incoming"]
    assert {w["ssid"] for w in _load(out, "wifi.json")} == {"DomaWiFi", "Café", "Prace"}
    apps = _load(out, "apps_installed.json")
    assert [a["package"] for a in apps] == ["org.telegram.messenger"] and apps[0]["name"] == "Telegram"
    info = next(iter(_load(out, "import_summary.json")["smartswitch"].values()))
    assert info["backup_type"] == "mobile" and info["device_name"] == "SM-A536B"
    assert info["IMEI"] == "000000000000000" and "Dummy" not in info
    assert info["accounts"] == [{"Type": "com.google", "Name": "test@example.com"}]
    assert "encrypted_categories" not in info
    # app packages are not copied into the mirror
    names = {f for _d, _s, fs in os.walk(info["decrypted_to"]) for f in fs}
    assert not any(n.endswith((".apk", ".enc", ".fuedata")) for n in names)


def test_mobile_backup_with_password_plain_parts_only(tmp_path):
    """Password unknown and the user chose to go on without it: only plain parts."""
    src = ss_builder.build_mobile(str(tmp_path), password="tajne123")
    out = tmp_path / "out"
    _imp, logs, res = _import_opts(src, out, list(IMPORT_MODULES), allow_no_password=True)
    assert res["ok"], logs

    assert [m["type"] for m in _load(out, "sms.json")] == ["incoming", "outgoing", "incoming"]
    assert {w["ssid"] for w in _load(out, "wifi.json")} == {"DomaWiFi", "Café", "Prace"}
    apps = {a["package"]: a for a in _load(out, "apps_installed.json")}
    assert set(apps) == {"org.telegram.messenger", "com.example.app"}     # from file names
    assert apps["org.telegram.messenger"].get("has_app_data")
    assert _load(out, "call_logs.json") is None and _load(out, "contacts.json") is None
    assert (out / "media_backup" / "20261101_101010.jpg").is_file()   # media are not encrypted

    info = next(iter(_load(out, "import_summary.json")["smartswitch"].values()))
    assert info["device_name"] == "SM-A536B" and "IMEI" not in info
    assert {"CALLLOG", "CONTACT", "WIFICONFIG"} <= set(info["encrypted_categories"])
    assert any("mobile-app backup" in line for line in logs)
    names = {f for _d, _s, fs in os.walk(info["decrypted_to"]) for f in fs}
    assert "Contact.bk" not in names

def test_zip_member_with_absolute_name_stays_inside(tmp_path):
    out = tmp_path / "mirror"
    st = ss._Stats(undecoded_files=[], media_files=[])
    ss._unzip(ss_builder.zbytes({"/top.txt": b"hello", "../up.txt": b"x", "C:/d.txt": b"y"}),
              out, None, st, 1)
    written = sorted(str(p.relative_to(out)).replace("\\", "/") for p in out.rglob("*") if p.is_file())
    assert written == ["d.txt", "top.txt", "up.txt"]


def test_mobile_backup_media(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import(src, out, ["bkp_media"])
    assert res["ok"], logs
    media = out / "media_backup"
    gallery = sorted(p.name for p in media.iterdir() if p.is_file())
    assert gallery == ["20261101_101010.jpg", "20261101_101500.mp4", "IMG_1.jpg", "IMG_1_1.jpg",
                       "media_123.jpg"]                     # '_' removed, no app icons
    assert (media / "audio" / "track01.mp3").is_file() and (media / "files" / "report.pdf").is_file()

    idx = {r["backup_path"]: r for r in _load(out, "media_index.json")}
    cam = idx["PHOTO/DCIM/Camera/20261101_101010.jpg_"]
    assert cam["original_path"] == "/mnt/sdcard/DCIM/Camera/20261101_101010.jpg"
    assert cam["app"] == "com.sec.android.app.camera" and cam["favorite"] and cam["taken"]
    assert cam["sha256"] == hashlib.sha256((media / "20261101_101010.jpg").read_bytes()).hexdigest()
    assert int((media / "20261101_101010.jpg").stat().st_mtime) == 1761991811
    # folder 'Trip.' on the phone, 'Trip' after copying to Windows
    assert idx["PHOTO/DCIM/Trip/IMG_1.jpg_"]["original_path"] == "/storage/emulated/0/DCIM/Trip./IMG_1.jpg"
    assert "original_path" not in idx["PHOTO/DCIM/Trip2/IMG_1.jpg_"]
    song = idx["MUSIC/Music/track01.mp3_"]
    assert song["title"] == "Song title" and song["exported_as"] == "media_backup/audio/track01.mp3"
    assert idx["GMMESSAGE/media_123.jpg"]["kind"] == "message_attachment"


def test_mobile_backup_device_activity(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import(src, out, ["bkp_activity", "bkp_browser"])
    assert res["ok"], logs
    usage = _load(out, "samsung_app_usage.json")
    assert usage[0]["package_name"] == "org.telegram.messenger"
    assert _load(out, "samsung_location_log.json") is None            # empty table → no file
    assert _load(out, "samsung_bluetooth_log.json")[0]["device_name"] == "Car kit"
    assert {"url": "https://example.com/", "title": "Example"}.items() <= \
        _load(out, "browser_history.json")[0].items()

    bt = _load(out, "bluetooth_devices.json")
    assert bt[0]["address"] == "AA:BB:CC:DD:EE:FF" and bt[0]["name"] == "Car kit" and bt[0]["paired"]
    alarm = _load(out, "alarms.json")[0]
    assert alarm["alarmtime"] == "07:30" and alarm["createtime"]

    clips = _load(out, "clipboard.json")
    assert [c["type"] for c in clips] == [1, "image"] and clips[0]["text"] == "copied text"
    assert (out / clips[1]["exported_as"]).is_file() and clips[1]["exported_as"].endswith(".jpg")

    login = _load(out, "samsung_pass_logins.json")[0]
    assert login["url"] == "https://shop.example" and login["username"] == "jan"
    assert login["password"] == "(encrypted)"                         # TrustZone-protected
    # the row exists only in the -wal file: it must be applied
    assert _load(out, "myfiles_recent.json")[0]["name"] == "report.pdf"
    assert not (out / "TEMP").exists()


def test_mobile_backup_samsung_notes(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import(src, out, ["bkp_notes"])
    assert res["ok"], logs
    notes = {n["title"]: n for n in _load(out, "notes.json")}
    assert notes["Shopping"]["content"] == "milk, bread" and notes["Shopping"]["folder"] == "Work"
    assert notes["Shopping"]["favorite"] and not notes["Shopping"]["trashed"]
    assert notes["Shopping"]["attachments"] == [{"name": "photo.jpg", "mime_type": "image/jpeg",
                                                 "size": 2004, "deleted": False}]
    assert notes["Old"]["trashed"] and notes["Old"]["trashed_at"] and notes["Old"]["has_handwriting"]
    assert notes["Shopping"]["file"] == "b_1.sdocx"
    assert not (out / "TEMP").exists()


def test_other_formats_not_available_yet(tmp_path):
    src = tmp_path / "takeout" / "Takeout"
    src.mkdir(parents=True)
    (src / "x.json").write_text("{}", encoding="utf-8")
    imp, logs, res = _import(tmp_path / "takeout", tmp_path / "out")
    assert imp.detect_format() == "takeout"
    assert not res["ok"] and "not available yet" in res["msg"]


def _import_opts(src, out, modules, **opts):
    imp = BackupImporter(str(src), str(out), **opts)
    logs, res, ev = [], {}, threading.Event()
    imp.run(modules, logs.append, lambda ok, msg: (res.update(ok=ok, msg=msg), ev.set()))
    assert ev.wait(120)
    return imp, logs, res


def test_mobile_backup_inventory(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import_opts(src, out, ["bkp_calls", "bkp_sms"])
    assert res["ok"], logs
    inv = _load(out, "backup_inventory.json")
    cats = {c["category"]: c for c in inv["categories"]}
    assert cats["CALLLOG"]["storage"] == "ZIP" and cats["CALLLOG"]["decrypted"] >= 1
    assert cats["CALLLOG"]["forenziq_outputs"] == ["call_logs.json"]
    assert cats["GMMESSAGE"]["package"] == "com.google.android.apps.messaging"
    assert cats["GMMESSAGE"]["package_source"] == "known"
    assert cats["PHOTO"]["media"] >= 1 and cats["APKFILE"]["app_packages"] >= 1
    assert {f["file"] for f in inv["root_files"]} >= {"SmartSwitchBackup.bk", "PathMap.json"}


def test_export_formats(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import_opts(src, out, ["bkp_calls", "bkp_contacts"],
                                   export_formats=["csv", "xlsx", "html"])
    assert res["ok"], logs
    rows = (out / "csv" / "call_logs.csv").read_text(encoding="utf-8-sig").splitlines()
    assert rows[0].startswith("number,") and len(rows) == 3
    assert (out / "csv" / "backup_inventory.csv").is_file()
    from openpyxl import load_workbook
    wb = load_workbook(out / "ForenziQ_export.xlsx", read_only=True)
    assert {"call_logs", "contacts", "backup_inventory"} <= set(wb.sheetnames)
    assert "call_logs.html" in (out / "html" / "index.html").read_text(encoding="utf-8")


def test_android_structure(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import_opts(src, out, ["bkp_media", "bkp_calls"], android_structure=True)
    assert res["ok"], logs
    fs = out / "android_fs"
    assert (fs / "storage/emulated/0/DCIM/Camera/20261101_101010.jpg").is_file()
    assert (fs / "storage/emulated/0/DCIM/Trip/IMG_1.jpg").is_file()       # 'Trip.' on the phone
    assert (fs / "storage/emulated/0/Music/track01.mp3").is_file()
    assert not (out / "media_backup").exists()
    idx = {r["backup_path"]: r for r in _load(out, "media_index.json")}
    assert idx["PHOTO/DCIM/Camera/20261101_101010.jpg_"]["exported_as"] == \
        "android_fs/storage/emulated/0/DCIM/Camera/20261101_101010.jpg"
    calllog = fs / "data/data/com.samsung.android.dialer/smartswitch/CALLLOG"
    assert any(p.name == "call_log.exml" for p in calllog.rglob("*"))
    assert (fs / "README.txt").is_file()


def test_import_results_reports_and_timeline(tmp_path):
    """A finished import is read back for the Results panel / reports, photos get the
    EXIF analysis with the phone's times, and the Timeline shows the new sources."""
    from core.backup_results import results_from_output
    from gui.timeline import load_events
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    _imp, logs, res = _import(src, out)
    assert res["ok"], logs

    fa = _load(out, "file_analysis.json")["files"]
    cam = next(f for f in fa if f["filename"] == "20261101_101010.jpg")
    assert cam["type"] == "image" and cam["device_path"].endswith("/DCIM/Camera/20261101_101010.jpg")
    assert cam["sha256"] and cam["modified"]                 # phone time, not the copy's
    assert all(f["type"] == "image" for f in fa)

    results, info = results_from_output(out)
    mods = {r.module for r in results}
    assert {"contacts", "sms", "call_logs", "media", "notes", "clipboard",
            "inventory", "app_usage"} <= mods
    assert all(r.success and r.count == len(r.data) for r in results)
    assert info["model"] == "SM-A536B" and info["imei"] == "000000000000000"
    assert info["manufacturer"] == "Samsung" and info["android"] == "14 (API 34)"
    media = next(r for r in results if r.module == "media")
    assert os.path.isdir(media.file_path)                   # Results shows the gallery

    from core.report import generate_report
    html = generate_report(results, info, str(out))
    assert os.path.isfile(html)
    from core.report import generate_pdf_report
    assert os.path.getsize(generate_pdf_report(results, info, str(out))) > 10_000
    assert not (out / "TEMP").exists()                      # PDF thumbnails cleaned up

    srcs = {e["source"] for e in load_events(str(out))}
    assert {"sms", "call", "photo", "note", "clip", "app", "device", "browser"} <= srcs


def test_import_protocol_and_source_hashes(tmp_path):
    """The import hashes the untouched source, keeps a protocol, and all three reports
    show it (with the SHA-256 of the data files); Excel keeps every field."""
    from core.backup_results import results_from_output
    from pathlib import Path
    src = Path(ss_builder.build_mobile(str(tmp_path)))
    out = tmp_path / "out"
    _imp, logs, res = _import(src, out)
    assert res["ok"], logs

    man = _load(out, "source_manifest.json")
    on_disk = sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file())
    assert [f["path"] for f in man["files"]] == on_disk
    # every value is right, also those taken over from the media copy (read only once)
    for f in man["files"]:
        assert f["sha256"] == hashlib.sha256((src / f["path"]).read_bytes()).hexdigest(), f
    assert any("already hashed while copying" in m or "už spočteno" in m for m in logs)
    agg = hashlib.sha256("".join(f["sha256"] for f in man["files"]).encode()).hexdigest()
    assert man["aggregate_sha256"] == agg

    summary = _load(out, "import_summary.json")
    assert summary["source_hash"]["aggregate_sha256"] == agg
    assert summary["tool"]["version"] and summary["started"] and summary["finished"]
    assert "password" not in json.dumps(summary["options"]).replace("password_given", "")
    log_txt = (out / "import_log.txt").read_text(encoding="utf-8")
    assert agg in log_txt and log_txt.startswith("[")

    results, info = results_from_output(out)
    from core.report import generate_report, generate_pdf_report, generate_excel_report
    html = open(generate_report(results, info, str(out)), encoding="utf-8").read()
    assert 'id="sec-integrity"' in html and agg in html
    sms_sha = hashlib.sha256((out / "sms.json").read_bytes()).hexdigest()
    assert sms_sha in html
    generate_pdf_report(results, info, str(out))

    from openpyxl import load_workbook
    wb = load_workbook(generate_excel_report(results, info, str(out)))
    integ = next(ws for ws in wb.worksheets if agg in
                 [c.value for row in ws.iter_rows() for c in row])
    assert integ is not None
    sms = next(r for r in results if r.module == "sms")
    ws = next(w for w in wb.worksheets if w.title == sms.label.replace("/", "-"))
    head = [c.value for c in ws[1]]
    assert len(ws.tables) == 1 and ws.max_row == len(sms.data) + 1
    # the readable columns first, then every other non-empty field of the JSON
    keys = {k for rec in sms.data for k, v in rec.items() if v not in (None, "", [], {})}
    assert len(head) >= len(keys) - 1
    import datetime as _dt
    assert any(isinstance(c.value, _dt.datetime) for c in ws["A"][1:])


def test_source_hash_can_be_turned_off(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    imp = BackupImporter(str(src), str(out), hash_source=False)
    res, ev = {}, threading.Event()
    imp.run(["bkp_contacts"], lambda m: None,
            lambda ok, msg: (res.update(ok=ok), ev.set()))
    assert ev.wait(60) and res["ok"]
    assert not (out / "source_manifest.json").exists()
    assert "source_hash" not in _load(out, "import_summary.json")


def test_media_needs_free_space(tmp_path, monkeypatch):
    """Media are not copied when they would fill the output disk; the rest goes on."""
    import collections
    import core.backup_importer as bi
    src = ss_builder.build_mobile(str(tmp_path))
    out = tmp_path / "out"
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(bi.shutil, "disk_usage", lambda p: usage(10 ** 9, 10 ** 9, 10 ** 6))
    _imp, logs, res = _import(src, out, ["bkp_media", "bkp_calls"])
    assert res["ok"]
    summary = _load(out, "import_summary.json")["modules"]
    assert not summary["bkp_media"]["ok"] and "GB" in summary["bkp_media"]["error"]
    assert summary["bkp_calls"]["ok"]
    assert not (out / "media_backup").exists()


def test_import_always_reports_done(tmp_path, monkeypatch):
    """An unexpected error after the modules still ends the run (GUI must not hang)."""
    import core.backup_importer as bi
    src = ss_builder.build_mobile(str(tmp_path))

    def boom(self, log):
        raise RuntimeError("boom")
    monkeypatch.setattr(bi.BackupImporter, "_write_inventory", boom)
    _imp, logs, res = _import(src, tmp_path / "out", ["bkp_calls"])
    assert res == {"ok": False, "msg": "boom"}
    assert not (tmp_path / "out" / "TEMP").exists()


def test_mobile_backup_password_detected_and_checked(tmp_path):
    from core.i18n import t
    src = ss_builder.build_mobile(str(tmp_path), password="tajne123")
    imp = BackupImporter(str(src), "")
    assert imp.needs_password()
    assert imp.check_password("spatne") is False and imp.check_password("tajne123") is True
    assert not BackupImporter(ss_builder.build_mobile(str(tmp_path / "plain")), "").needs_password()

    _imp, logs, res = _import(src, tmp_path / "o1", ["bkp_calls"])           # no password
    assert res == {"ok": False, "msg": t("bkp.err_need_password")}
    _imp, logs, res = _import_opts(src, tmp_path / "o2", ["bkp_calls"], password="spatne")
    assert res == {"ok": False, "msg": t("bkp.err_wrong_password")}
    assert not (tmp_path / "o2" / "smartswitch_decrypted").exists()


def test_mobile_backup_with_password_decrypted(tmp_path):
    src = ss_builder.build_mobile(str(tmp_path), password="tajne123")
    out = tmp_path / "out"
    _imp, logs, res = _import_opts(src, out, list(IMPORT_MODULES), password="tajne123")
    assert res["ok"], logs
    assert _load(out, "call_logs.json") and _load(out, "contacts.json")
    assert _load(out, "notes.json")[0]["title"]
    assert _load(out, "samsung_app_usage.json")
    info = next(iter(_load(out, "import_summary.json")["smartswitch"].values()))
    assert info["password_protected"] and info["IMEI"] == "000000000000000"
    assert "encrypted_categories" not in info


def test_mobile_password_dummy_format():
    d = ss.mobile_password_dummy("tajne123")
    assert len(d) == 64 and d == d.upper() and int(d, 16) >= 0
    assert d != ss.mobile_password_dummy("tajne124")


def test_info_file_opens_the_whole_backup(tmp_path):
    """Picking SmartSwitchBackup.bk (or .enc / backupHistoryInfo.xml) imports the folder
    it is in – not a Sony .bk backup."""
    from pathlib import Path
    from core.backup_importer import smartswitch_folder
    src = Path(ss_builder.build_mobile(str(tmp_path))) / "1767348000000"
    info = src / "SmartSwitchBackup.bk"
    assert smartswitch_folder(info) == src
    assert smartswitch_folder(src) == src
    imp = BackupImporter(str(info), str(tmp_path / "out"))
    assert imp.backup_path == src and imp.detect_format() == "samsung"
    other = tmp_path / "phone.bk"
    other.write_bytes(b"x")
    assert BackupImporter(str(other), "").detect_format() == "sony"
