"""Builds a synthetic Samsung Smart Switch backup following the documented format
(encrypted <Dummy>, AES-128-CBC files with the IV in front, nested ZIP wrappers).

Used by test_smartswitch.py. Real backups have not been available for testing yet.
"""
import hashlib
import io
import json
import os
import sqlite3
import zipfile

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

SESSION = "9f3c2a71be04d58e6a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef"
KEY = hashlib.sha256(SESSION.encode()).digest()[:16]
DUMMY_KEY = b"0b1e96db05d64ea4"


def _ecb(data: bytes) -> bytes:
    e = Cipher(algorithms.AES(DUMMY_KEY), modes.ECB()).encryptor()
    return e.update(data) + e.finalize()


def enc(data: bytes, pad: str = "pkcs7") -> bytes:
    iv = os.urandom(16)
    if pad == "pkcs7":
        n = 16 - len(data) % 16
        data = data + bytes([n]) * n
    else:
        data = data + b"\0" * (-len(data) % 16)
    e = Cipher(algorithms.AES(KEY), modes.CBC(iv)).encryptor()
    return iv + e.update(data) + e.finalize()


def zbytes(files: dict) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return b.getvalue()


def dummy_hex() -> str:
    return _ecb(SESSION.encode() + b"\0" * (-len(SESSION) % 16)).hex().upper()


def _sqlite(path: str, script: str) -> bytes:
    c = sqlite3.connect(path)
    c.executescript(script)
    c.commit()
    c.close()
    data = open(path, "rb").read()
    os.remove(path)
    return data


VCF = ("BEGIN:VCARD\r\nVERSION:2.1\r\nN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:=C4=8Cern=C3=BD;Jan;;;\r\n"
       "FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Jan =C4=8Cern=C3=BD\r\nTEL;CELL:+420777111222\r\n"
       "END:VCARD\r\nBEGIN:VCARD\r\nVERSION:2.1\r\nFN:Alice\r\nTEL;HOME:+44 20 7946 0000\r\n"
       "EMAIL:a@example.com\r\nEND:VCARD\r\n").encode()

EXML = (b'<?xml version="1.0" encoding="UTF-8"?><CallLogs><CallLog><number>+420777111222</number>'
        b'<date>1767348000000</date><duration>65</duration><type>2</type><name>Jan</name></CallLog>'
        b'<CallLog><number>+420602000000</number><date>1767434400000</date><duration>0</duration>'
        b'<type>3</type></CallLog></CallLogs>')

BUGLE = """
CREATE TABLE messages_backup(_id INTEGER, conversation_id INTEGER, sender_participant_id INTEGER,
  message_status INTEGER, read INTEGER, received_timestamp INTEGER, sent_timestamp INTEGER, protocol INTEGER);
CREATE TABLE parts_backup(_id INTEGER, message_id INTEGER, text TEXT, content_type TEXT);
CREATE TABLE participants_backup(_id INTEGER, is_self INTEGER, send_destination TEXT,
  normalized_destination TEXT, display_destination TEXT, full_name TEXT);
CREATE TABLE conversation_participants_backup(conversation_id INTEGER, participant_id INTEGER);
INSERT INTO participants_backup VALUES(1,1,'','','',''),(2,0,'+420777111222','+420777111222','777 111 222','Jan Černý'),
  (3,0,'+420602000000','','','');
INSERT INTO conversation_participants_backup VALUES(10,1),(10,2),(20,1),(20,2),(20,3);
INSERT INTO messages_backup VALUES(100,10,2,100,1,1767348000000,1767347999000,0),
  (101,10,1,1,1,1767348060000,1767348060000,0),(102,20,3,100,0,1767348120000,0,2),
  (103,10,1,250,1,1767348180000,0,0);
INSERT INTO parts_backup VALUES(1,100,'Ahoj, sraz v 5?','text/plain'),(2,101,'Jo, platí','text/plain'),
  (3,102,'Skupina','text/plain'),(4,102,NULL,'image/jpeg'),(5,103,'system','text/plain');
"""

WIFI = (b'network={\n\tssid="DomaWiFi"\n\tpsk="tajneheslo"\n\tkey_mgmt=WPA-PSK\n}\n'
        b'network={\n\tssid=436166c3a9\n\tkey_mgmt=NONE\n\tscan_ssid=1\n}\n'
        b'New_Version_Style\n<WifiConfigStoreData><NetworkList><Network><WifiConfiguration>'
        b'<string name="SSID">&quot;Prace&quot;</string><string name="PreSharedKey">&quot;x1y2&quot;</string>'
        b'<string name="KeyMgmt">WPA_PSK</string></WifiConfiguration></Network></NetworkList>'
        b'</WifiConfigStoreData>')


def build(base: str) -> str:
    """Create <base>/SmartSwitch/backup/SM-A137F/SM-A137F_20261120; returns the SmartSwitch folder."""
    root = os.path.join(base, "SmartSwitch", "backup", "SM-A137F", "SM-A137F_20261120")
    os.makedirs(root)
    with open(os.path.join(root, "backupHistoryInfo.xml"), "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?><BackupHistoryInfo><ModelName>SM-A137F</ModelName>'
                f'<OsVersion>14</OsVersion><BackupDate>20261120</BackupDate><Dummy>{dummy_hex()}</Dummy>'
                '</BackupHistoryInfo>')

    def put(rel, data):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)

    tmp = os.path.join(base, "tmp.db")
    put("CONTACT/Contact.spbm", enc(zbytes({"Contact.bk": enc(zbytes({"profile.vcf": enc(VCF)}))})))
    put("CALLLOG/CALLLOG.zip", enc(zbytes({"call_log.exml": enc(EXML, pad="zero")})))
    put("GMMESSAGE/GMMESSAGE.bk", enc(_sqlite(tmp, BUGLE)))
    put("WIFICONFIG/WIFICONFIG.zip", zbytes({"wifiConfig.txt": enc(WIFI)}))
    put("APKFILE/AppList.json", enc(json.dumps({"Apks": [
        {"ApkPkgName": "org.telegram.messenger", "ApkName": "Telegram", "VersionName": "11.2",
         "InstPkgName": "com.android.vending", "LastTimeUsed": 1767348000000}]}).encode()))
    sbrowser = _sqlite(tmp, """CREATE TABLE BOOKMARKS(_ID INTEGER, URL TEXT, TITLE TEXT, FOLDER INTEGER,
        PARENT INTEGER, POSITION INTEGER, DELETED INTEGER);
        INSERT INTO BOOKMARKS VALUES(1,'https://seznam.cz','Seznam',0,0,0,0),(2,NULL,'Folder',1,0,1,0),
        (3,'https://old.example','Old',0,0,2,1);""")
    history = _sqlite(tmp, "CREATE TABLE urls(id INTEGER, url TEXT, title TEXT, visit_count INTEGER, "
                           "last_visit_time INTEGER); INSERT INTO urls VALUES(1,'https://mapy.cz','Mapy',3,"
                           "13409821600000000);")
    put("SBROWSER/SBROWSER.zip", enc(zbytes({"databases/SBrowser.db": enc(sbrowser),
                                             "app_sbrowser/Default/History": enc(history)})))
    put("Photo/DCIM/Camera/20261101_101010.jpg", b"\xff\xd8\xff\xe0" + os.urandom(2000))
    put("SAMSUNGNOTE/sdoc.snmm", enc(os.urandom(500)))      # not parsed → stays undecoded
    return os.path.join(base, "SmartSwitch")


def backup_root(smartswitch_dir: str) -> str:
    return os.path.join(smartswitch_dir, "backup", "SM-A137F", "SM-A137F_20261120")


MOBILE_KEY = hashlib.sha256(b"SmartSwitchMobile").digest()[:16]


def enc_with(key: bytes, data: bytes) -> bytes:
    iv = os.urandom(16)
    n = 16 - len(data) % 16
    e = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return iv + e.update(data + bytes([n]) * n) + e.finalize()


def build_mobile(base: str, password: str = "") -> str:
    """Create <base>/SmartSwitchBackup/1767348000000 laid out like a backup of the Smart
    Switch MOBILE app (SD card / USB): plain JSON info, encrypted SmartSwitchBackup.bk,
    plain category ZIPs with encrypted members (some stored with a leading '/'), Google
    Messages SQLite without an extension, Wi-Fi text config in plain form, app packages.
    Without *password* the files use the fixed mobile key; with one the key derived from
    it (like the app) and the info file is SmartSwitchBackup.enc. Returns the
    SmartSwitchBackup folder."""
    if password:
        from core.smartswitch import mobile_password_dummy
        key = hashlib.sha256(mobile_password_dummy(password).encode()).digest()[:16]
    else:
        key = MOBILE_KEY
    root = os.path.join(base, "SmartSwitchBackup", "1767348000000")
    os.makedirs(root)

    def put(rel, data):
        p = os.path.join(root, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)

    put("SmartSwitchBackupInf.bk", json.dumps({"device_name": "SM-A536B", "display_name": "Test A53",
                                               "date": "1767348000000", "size": 12345}).encode())
    put("SmartSwitchBackup.enc" if password else "SmartSwitchBackup.bk", enc_with(key, json.dumps({
        "IMEI": "000000000000000", "ModelName": "SM-A536B", "OsVer": "34", "OneUiVer": "60100", "Dummy": "x",
        "AccountInfos": {"Accounts": [{"Type": "com.google", "Name": "test@example.com"}]},
        "IsApp": [{"Name": "CONTACT"}]}).encode()))
    put("PathMap.json", b'{"s1":"/data/user/0/com.sec.android.easyMover/files/SmartSwitch/tmp/CALLLOG"}')
    put("CALLLOG/CALLLOG.zip", zbytes({"/call_log.exml": enc_with(key, EXML)}))
    put("CONTACT/Contact.bk", enc_with(key, zbytes({"/profile.vcf": enc_with(key, VCF)})))
    tmp = os.path.join(base, "tmp.db")
    put("GMMESSAGE/item_instant_1767348000000_size_8192_id_0", _sqlite(tmp, BUGLE))
    put("WIFICONFIG/WIFICONFIG.zip", zbytes({"/backup.conf": b"Old_Version_Style\n" + WIFI,
                                             "/wpa_supplicant.conf": enc_with(key, WIFI)}))
    put("APKFILE/AppList.bk", enc_with(key, zbytes({"/AppList.json": json.dumps({"Apks": [
        {"ApkPkgName": "org.telegram.messenger", "ApkName": "Telegram", "VersionName": "11.2",
         "InstPkgName": "com.android.vending", "LastTimeUsed": 1767348000000}]}).encode()})))
    put("APKFILE/org.telegram.messenger.enc", enc_with(key, zbytes({"AndroidManifest.xml": b"x"})))
    put("APKFILE/org.telegram.messenger.fuedata", os.urandom(128))
    put("APKFILE/org.telegram.messenger_split_config.arm64_v8a.apk", zbytes({"AndroidManifest.xml": b"x"}))
    put("APKFILE/com.example.app_split_config.xxhdpi.apk", zbytes({"AndroidManifest.xml": b"x"}))
    # media: storage layout below the category, '_' appended to the extension, manifests
    # with "<PathMap key>/<file name>"; a folder ending in '.' (Windows drops the dot)
    put("PathMap.json", json.dumps({
        "s1": "/data/user/0/com.sec.android.easyMover/files/SmartSwitch/tmp/CALLLOG",
        "s10": "/mnt/sdcard/DCIM/Camera", "s11": "/storage/emulated/0/DCIM/Trip.",
        "s12": "/mnt/sdcard/Music"}).encode())
    jpg = b"\xff\xd8\xff\xe0" + os.urandom(2000)
    put("PHOTO/DCIM/Camera/20261101_101010.jpg_", jpg)
    put("PHOTO/DCIM/Trip/IMG_1.jpg_", jpg)
    put("PHOTO/DCIM/Trip2/IMG_1.jpg_", jpg)                         # same name, not in manifest
    put("PHOTO/data/user/0/com.sec.android.easyMover/files/SmartSwitch/tmp/PHOTO/PHOTO_INFO.json_",
        json.dumps({"categoryType": "PHOTO", "count": 2, "files": [
            {"FilePath": "s10/20261101_101010.jpg", "FileName": "20261101_101010.jpg", "Length": 2004,
             "Taken": 1761991810000, "DateModified": 1761991811000,
             "ownerPackageName2": "com.sec.android.app.camera", "is_favorite": 1},
            {"FilePath": "s11/IMG_1.jpg", "FileName": "IMG_1.jpg", "Length": 2004,
             "DateModified": 1761991900000}]}).encode())
    put("VIDEO/DCIM/Camera/20261101_101500.mp4_", b"\0\0\0\x18ftypmp42" + os.urandom(500))
    put("MUSIC/Music/track01.mp3_", b"ID3" + os.urandom(300))
    put("MUSIC/data/user/0/com.sec.android.easyMover/files/SmartSwitch/tmp/MUSIC/MUSIC_INFO.json_",
        json.dumps({"categoryType": "MUSIC", "count": 1, "files": [
            {"FilePath": "s12/track01.mp3", "FileName": "Song title", "Length": 303,
             "DateModified": 1761991000000}]}).encode())
    put("DOCUMENT/Download/report.pdf_", b"%PDF-1.4" + os.urandom(100))
    put("GMMESSAGE/media_123.jpg", jpg)

    # device activity: Runestone logs, Bluetooth, alarm, clipboard, Samsung Pass, My Files
    def rs(table, rows):
        return json.dumps({"service_name": "x", "db_name": "inferenceengine_logging.db",
                           "table_name": table, "records": [json.dumps(r) for r in rows]}).encode()
    put("RUNESTONE/RUNESTONE.zip", zbytes({
        "/BnR/Database/logging_app_usage": enc_with(key, rs("app_usage", [
            {"_id": 1, "package_name": "org.telegram.messenger", "start_time": 1761991810000,
             "start_time_string": "2025-11-01 11:10:10", "end_time": 1761991870000}])),
        "/BnR/Database/logging_web_info": enc_with(key, rs("web_info", [
            {"_id": 7, "title": "Example", "url": "https://example.com/", "update_time": 1761991810000}])),
        "/BnR/Database/logging_web_log": enc_with(key, rs("web_log", [
            {"web_info_id": 7, "time": 1761991810000, "time_string": "2025-11-01 11:10:10"}])),
        "/BnR/Database/logging_bluetooth_device_dictionary": enc_with(key, rs(
            "bluetooth_device_dictionary", [{"_id": 1, "address": "AA:BB:CC:DD:EE:FF", "name": "Car kit"}])),
        "/BnR/Database/logging_bluetooth_log": enc_with(key, rs("bluetooth_log", [
            {"_id": 1, "address": "AA:BB:CC:DD:EE:FF", "connection_type": "CONNECTED",
             "time": 1761991810000}])),
        "/BnR/Database/logging_location_log": enc_with(key, rs("location_log", [])),
    }))
    put("BLUETOOTH/BLUETOOTH.zip", zbytes({"/bt_config_backup_ver_6.xml": enc_with(key, (
        '<BluetoothBackupData><BondedDeviceList><BondedDevice><string name="Address">AA:BB:CC:DD:EE:FF'
        '</string><string name="Name">Car kit</string><int name="BondState">12</int>'
        '<long name="TimeStamp">1761991810000</long></BondedDevice></BondedDeviceList>'
        '</BluetoothBackupData>').encode())}))
    put("ALARM/ALARM.zip", zbytes({"/alarm.exml": enc_with(key, (
        b"<Alarms><BackupVersion>1</BackupVersion><alarm><_id>1</_id><active>1</active>"
        b"<alarmtime>730</alarmtime><createtime>1761991810000</createtime></alarm></Alarms>"))}))
    clipdb = _sqlite(tmp, "CREATE TABLE clip_table(id INTEGER, time_stamp INTEGER, type INTEGER, "
                          "text TEXT, html TEXT, uri TEXT, mime_type TEXT, caller_app_uid INTEGER, "
                          "origin TEXT, locked INTEGER);"
                          "INSERT INTO clip_table VALUES(1,1761991810000,1,'copied text',NULL,NULL,"
                          "'text/plain',10123,'',0);")
    put("CLIPBOARD/CLIPBOARD.zip", zbytes({"/clipboard_backup_keyboard.zip": zbytes({
        "BackupClipItem.db": clipdb, "clipboard/1761991900000/clip": jpg})}))
    pass_db = _sqlite(tmp, "CREATE TABLE easysignin(_id INTEGER, origin_url TEXT, action_url TEXT, "
                           "username_value TEXT, password_value TEXT, pw_tz_enc INTEGER);"
                           "INSERT INTO easysignin VALUES(1,'https://shop.example','','jan','x9',1);")
    put("SAMSUNGPASS/SAMSUNGPASS.zip", zbytes({"/database.zip": enc_with(key, zbytes({
        "databases/samsungpass.db": pass_db}))}))
    db, wal = _sqlite_wal(tmp, "CREATE TABLE recent_files(_id INTEGER, name TEXT, _data TEXT, "
                               "mime_type TEXT, package_name TEXT, recent_date INTEGER, size INTEGER, "
                               "is_download INTEGER); CREATE TABLE local_files(_id INTEGER, name TEXT, "
                               "_data TEXT, mime_type TEXT, size INTEGER, date_modified INTEGER, "
                               "is_hidden INTEGER);",
                          "INSERT INTO recent_files VALUES(1,'report.pdf','/storage/emulated/0/Download/"
                          "report.pdf','application/pdf','com.whatsapp',1761991810000,103,1);")
    put("MYFILES/MYFILES.zip", zbytes({"/BACKUP_FileInfo.db": enc_with(key, db),
                                       "/BACKUP_FileInfo.db-wal": enc_with(key, wal)}))
    ndb, nwal = _sqlite_wal(tmp, "CREATE TABLE sdoc(_id INTEGER, UUID TEXT, title TEXT, strippedContent TEXT, "
                                 "createdAt INTEGER, lastModifiedAt INTEGER, isDeleted INTEGER, "
                                 "recycle_bin_time_moved INTEGER, categoryUUID TEXT, isFavorite INTEGER, "
                                 "isLock INTEGER, strokeUUID TEXT, filePath TEXT); "
                                 "CREATE TABLE category_tree(UUID TEXT, displayName TEXT); "
                                 "CREATE TABLE content(sdocUUID TEXT, mime_type TEXT, displayName TEXT, "
                                 "size INTEGER, isDeleted INTEGER);",
                            "INSERT INTO category_tree VALUES('c1','Work');"
                            "INSERT INTO sdoc VALUES(1,'n1','Shopping','milk, bread',1761991810000,"
                            "1761991900000,0,0,'c1',1,0,NULL,'/x/b_1.sdocx'),"
                            "(2,'n2','Old','gone',1761900000000,1761900000000,0,1761995000000,NULL,0,0,"
                            "'s1','/x/b_2.sdocx');"
                            "INSERT INTO content VALUES('n1','image/jpeg','photo.jpg',2004,0);")
    put("SAMSUNGNOTE/sdoc.bk", enc_with(key, zbytes({"sdoc.list": b'{"file_info":[]}',
                                                     "SmartSwitchRestoreDB/sdoc.db": ndb,
                                                     "SmartSwitchRestoreDB/sdoc.db-wal": nwal})))
    return os.path.join(base, "SmartSwitchBackup")


def _sqlite_wal(path: str, schema: str, wal_script: str) -> tuple:
    """(database, -wal) bytes of a WAL-mode database whose *wal_script* changes exist only
    in the write-ahead log (as in a backup of a running app)."""
    c = sqlite3.connect(path)
    c.execute("PRAGMA journal_mode=WAL")
    c.executescript(schema)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c.execute("PRAGMA wal_autocheckpoint=0")
    c.executescript(wal_script)
    c.commit()
    db, wal = open(path, "rb").read(), open(path + "-wal", "rb").read()
    c.close()
    for p in (path, path + "-wal", path + "-shm"):
        if os.path.exists(p):
            os.remove(p)
    return db, wal
