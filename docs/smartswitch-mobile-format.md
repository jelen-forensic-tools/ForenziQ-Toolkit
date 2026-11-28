# Samsung Smart Switch – backups made by the phone app (SD card / USB)

Findings from the analysis of real backups made by the Smart Switch **mobile app**
(Smart Switch 3.7.73, Galaxy A53, One UI 6) and from the Smart Switch app itself
(version 9.5.03, used only to read how the key is derived). This describes the format;
it contains no data from any backup. ForenziQ implements it in `core/smartswitch.py`,
`core/smartswitch_inventory.py` and `core/backup_importer.py`.

Backups made by Smart Switch for **PC / Mac** (with `backupHistoryInfo.xml`) use another
key source and are described in the module docstring of `core/smartswitch.py`.

## Layout

```
SmartSwitchBackup/
└── <backup id = creation time in ms on the phone clock>/
    ├── SmartSwitchBackupInf.bk        plain JSON: device_name, display_name, date, size
    ├── SmartSwitchBackupInf.bk_backup copy of the above
    ├── SmartSwitchBackup.bk           encrypted JSON: IMEI, model, OS / One UI version,
    │                                  accounts, per-category sizes, results, app list…
    │                                  (named SmartSwitchBackup.enc when the backup has a password)
    ├── PathMap.json                   "sNNN" → folder on the phone (used by the manifests)
    ├── .nomedia
    └── <CATEGORY>/                    one folder per category (CONTACT, CALLLOG, PHOTO…)
        ├── <package>.png_             icon of the app the category belongs to
        ├── <CATEGORY>.zip | *.bk | *.enc | <files>
        └── fail.bk                    plain JSON when the category failed on the phone
```

The `date` in `SmartSwitchBackupInf.bk` and the folder name come from the **phone clock**
at backup time. In one analysed backup the clock was ~2 years behind the newest records –
do not treat it as the true acquisition time.

## Encryption

* Cipher: **AES-128-CBC**, the first 16 bytes of a file are the IV, PKCS#7 padding
  (an encrypted file is plain size rounded up to 16 + 16 bytes).
* Key without a backup password: the app uses the fixed dummy string
  **`SmartSwitchMobile`**; key = **SHA-256("SmartSwitchMobile")[:16]**
  (`MainDataModel.getDummy()` for storage service types, no "zip code" set).
* With a backup password the info file is `SmartSwitchBackup.enc` instead of
  `SmartSwitchBackup.bk` and the dummy is derived from the password
  (`PEncryptionManager.getEncryptedKey(password, "SmartSwitchMobile")`):
  **dummy = HEX(PBKDF2-HMAC-SHA1(password, "SmartSwitchMobile", 1000 rounds, 32 bytes))**
  in upper case; key = SHA-256(dummy)[:16]; the file layout is the same.
  (`Encrypt.decryptStream`: security levels 1 and 2 use this SHA-256 key; level 3 – not
  seen in storage backups – puts a 16-byte salt after the IV and uses
  PBKDF2-HMAC-SHA1(dummy, salt, 1000, 256 bits).)
* ForenziQ verifies the key on `SmartSwitchBackup.bk` / `.enc` (must decrypt to JSON); a
  password-protected backup asks for the password. Without it, only the plain parts are
  read (on request).
* What is encrypted: `SmartSwitchBackup.bk`, `*.bk` / `*.enc` files and most **members**
  of the category ZIPs. The category ZIPs themselves are plain. Nesting is common
  (encrypted ZIP inside a plain ZIP, encrypted members inside it).
* SQLite databases come with their `-wal` / `-shm` files (also encrypted); the WAL holds
  the latest changes and must be applied when the database is opened.
* Not encrypted: photos, videos, audio, documents (see Media), the Google Messages
  database, `SmartSwitchBackupInf.bk`, `PathMap.json`, `DISABLEDAPPS.json`, `fail.bk`.
* ZIP member names often start with `/` – they must be treated as relative.

## Media and user files

Categories `PHOTO`, `VIDEO`, `MUSIC`, `DOCUMENT`, `ETCFILE`, `ETCFOLDER`, `PHOTO_ORIGIN`,
`VIDEO_ORIGIN` (and `*_SD` for the SD card):

* files keep the layout of the phone storage below the category folder
  (`PHOTO/DCIM/Camera/20230311_214948.jpg_`), an **underscore is appended to the
  extension**;
* the manifest `<CAT>/data/user/0/com.sec.android.easyMover/files/SmartSwitch/tmp/<CAT>/<CAT>_INFO.json_`
  lists every file: `FilePath` = `"sNNN/<file name>"` (folder via `PathMap.json`),
  `FileName` (for audio: the track title), `Length`, `Taken`, `DateModified`,
  `ownerPackageName2` (app that created it), `is_favorite`, `OriginHash`…;
* `*_ORIGIN` hold the originals of edited photos / videos (`data/sec/photoeditor/…`);
* Windows drops trailing dots of folder names (`DCIM/Album.` on the phone becomes
  `DCIM/Album` after copying the backup) – compare paths without them.

## Categories

| Category | Content | Storage |
|---|---|---|
| `CONTACT` | vCard per account + profile (Contact.bk), raw contacts JSON per account + photos (CONTACT_JSON.zip) | encrypted ZIP / plain ZIP with encrypted members |
| `CALLLOG` | `call_log.exml` (`<CallLogs><CallLog>`) | plain ZIP, encrypted member |
| `GMMESSAGE` | Google Messages backup DB (`*_backup` tables), attachments `media_*.jpg` | plain SQLite without extension |
| `WIFICONFIG` | `backup.conf` / `wpa_supplicant.conf` (`network={}`), `WifiConfigStore.xml` – with passwords | plain ZIP, mixed |
| `HOTSPOTSETTING` | hotspot configuration | plain ZIP, mixed |
| `BLUETOOTH` | bonded devices `bt_config_backup*.xml` | plain ZIP, encrypted members |
| `APKFILE` | `AppList.bk` (encrypted ZIP: `AppList.json` + icons), `<pkg>.enc` (encrypted base APK), `<pkg>_split_*.apk` (plain), `<pkg>.fuedata` (app data, Android backup) | mixed |
| `SAMSUNGNOTE` | `sdoc.bk` = encrypted ZIP with `SmartSwitchRestoreDB/sdoc.db` (+WAL; tables `sdoc`, `category_tree`, `content`, `text_search`…), the notes as `.sdocx`, settings `*.list` | encrypted ZIP |
| `CALENDER` | list of calendars and day stickers; events of synced calendars are **not** included | plain ZIP, encrypted members |
| `ALARM` | `alarm.exml`, bedtime alarm, widget, settings | plain ZIP, encrypted members |
| `CLIPBOARD` | `BackupClipItem.db` (text items, `clip_table`) + image clips `clipboard/<time ms>/clip` (not rows of the DB) | plain ZIP → plain ZIP |
| `RUNESTONE` | Samsung device-intelligence logs: JSON per table `{table_name, records: ["<row JSON>"]}` – `app_usage`, `setting_change`, `smombie_event_monitor` (phone use while moving), `tpo_context_event`, `current_place_log`, `bluetooth_log`, `charging_log`, `headset_log`, `music_playback_log`, `web_info` + `web_log` (visited pages), `search_keyword_log`, `country_info`… | plain ZIP, encrypted members |
| `SMART_SUGGESTIONS` | `AppActionUsage.csv` (JSON per line: app actions with time) | plain ZIP, encrypted members |
| `MYFILES` | `BACKUP_FileInfo.db` (+WAL): `recent_files`, `local_files` | plain ZIP, encrypted members |
| `SAMSUNGPASS` | `samsungpass.db` (`easysignin`, `sclouddata` – passwords TrustZone-protected), `eventlog.db`, `PassServiceDataBase` | plain ZIP → encrypted ZIP |
| `SHEALTH2` | `SecureHealthData.db` encrypted with a key from the device keystore – **not readable** | plain ZIP |
| `LANGUAGES` | keyboard: learned words, language models | plain ZIP → encrypted ZIP |
| `GALLERYEVENT` | gallery stories DB | plain ZIP, encrypted member |
| `SMARTSWITCH_LOG` | log of the backup run (`.log.gz`) – useful for the phone clock and versions | plain ZIP |
| settings | `GLOBALSETTINGS`, `HOMESCREEN`, `LOCKSCREEN`, `NOTIFICATION`, `QUICKPANEL`, wallpapers, edge panels, camera, calculator… | plain ZIP, mostly encrypted XML / JSON |

The full list with descriptions is `CATEGORY_INFO` in `core/smartswitch_inventory.py`; every
import writes `backup_inventory.json` with the real counters of the backup.

## ForenziQ outputs

| Output | Source |
|---|---|
| `contacts.json`, `call_logs.json`, `sms.json`, `wifi.json`, `apps_installed.json` | CONTACT, CALLLOG, GMMESSAGE, WIFICONFIG, APKFILE |
| `notes.json` | SAMSUNGNOTE (sdoc.db) |
| `browser_history.json` | RUNESTONE web_log + web_info |
| `media_backup/`, `media_index.json` | media categories (SHA-256, original path, times) |
| `file_analysis.json` | EXIF / GPS of the copied photos, with the phone's times and paths (Timeline, Map) |
| `samsung_<table>.json` | RUNESTONE tables |
| `bluetooth_devices.json`, `alarms.json`, `clipboard.json` (+ `clipboard/`), `samsung_pass_logins.json`, `myfiles_recent.json`, `myfiles_files.json`, `samsung_app_actions.json` | device activity |
| `backup_inventory.json` | every category: content, storage, decryption counters, outputs |
| `smartswitch_decrypted/` | readable mirror of the backup |
| `csv/`, `ForenziQ_export.xlsx`, `html/` | optional copies of the tables |
| `android_fs/` | optional: files laid out like on the phone |
| `source_manifest.json` | SHA-256 of every source backup file, computed before the import (on by default) |
| `import_summary.json`, `import_log.txt` | import protocol: tool version, system, source, start / end, options, per-module results; the full log with times |

After the import the output opens like an extraction: Results (one table per output
file, including the inventory), the HTML report (PDF / Excel on request), the Timeline
(messages, calls, photos / videos, files, notes, clipboard, app usage, Bluetooth,
charging, headsets, places, setting changes, visited pages, searches), the Map (photo
GPS) and Search.

Every report (PDF, HTML, Excel) has an *Integrity and acquisition log* section: the import
protocol, the aggregate SHA-256 of the source (SHA-256 of the per-file SHA-256 values in
path order, as in `evidence_manifest.json`), the evidence manifest summary if one was
generated, and the SHA-256 of each data file the report was built from. The Excel report
starts every sheet with the report's readable columns and keeps all other fields after them.
