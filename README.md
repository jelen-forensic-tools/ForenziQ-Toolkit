# ForenziQ Toolkit &nbsp; <a href="https://buymeacoffee.com/jelenl"><img src="docs/buy-me-a-beer.svg" alt="Buy me a beer, I don't drink coffee" height="36"></a>

**A desktop toolkit for forensic acquisition and analysis of mobile devices – Android, iOS and Nokia S30+.**

🇨🇿 [Česká verze](README.cs.md) · 📖 [User Guide (EN)](MANUAL_EN.md) · 📖 [Uživatelská příručka (CS)](MANUAL_CS.md)

![Search across data](docs/screenshots/04_search.png)

> Screenshots show a **fictitious demo case** – no real data.

---

## Features

**Acquisition**
- **Android over ADB** (USB or Wi-Fi) – contacts, SMS/MMS, calls, apps, photos & videos, documents,
  Wi-Fi networks, accounts, browser history, the full `/sdcard` tree, EXIF/GPS, file hashes; root modules
  for deleted data, WhatsApp and Viber
- **Android physical dumps** – raw / GPT / sparse images, read-only ext4 and F2FS parsers (no mounting)
- **Samsung Smart Switch backups** (PC / Mac and the phone app's SD card / USB backups) – decrypted:
  contacts, calls, messages, Wi-Fi, apps, Samsung Notes, photos / videos / files with original paths,
  device activity logs (app usage, Bluetooth, places, visited pages, clipboard…), a full inventory of
  the backup; shown in Results, the Timeline, the Map, Search and the HTML / PDF report; export
  also to CSV / Excel / HTML and optionally in the Android folder structure
  ([format notes](docs/smartswitch-mobile-format.md)). Other backup formats: not available yet
  (see [limitations](#status-and-limitations))
- **iOS** – live extraction (pymobiledevice3), iTunes/Finder backups **including encrypted backups**
  (WhatsApp, iMessage, …), SSH-ramdisk acquisition (checkm8)
- **Nokia S30+** feature phones – Spreadtrum SC6531E flash dumps (contacts, SMS, calls, FAT12 files)

**Analysis**
- **Search across all sources** – accent- and language-independent full-text search (incl. Chinese,
  Japanese, Korean, Thai), phone numbers matched in any national/international format, automatic
  detection of e-mails, URLs, IBANs, crypto addresses, IMEIs, payment cards and IP addresses
- **Tags and keyword lists** – tag records (Evidence / Suspicious / own tags, notes), run reusable
  keyword lists, **report of tagged items only** (PDF + HTML), audit trail of every tagging action
- **ALEAPP / iLEAPP integration** – run the external parsers (not bundled) on an extraction and
  import their artifacts into the case for search, tagging and reports
- **Timeline** of messages, calls, browser history and photos
- **GPS map** of photo locations
- **Backup comparison** – new / removed / changed records between two extractions

**Reporting & integrity**
- HTML, **PDF** (cover page with case details and logos, clickable table of contents, bookmarks) and
  **Excel** (one filterable sheet per table, real dates, all fields) – all with the same readable columns
- **Integrity and acquisition log** in every report: import protocol, SHA-256 of the source backup
  (computed before the import) and of every data file
- **Evidence manifest** (MD5 + SHA-256 of every file) and integrity verification
- User interface in **English** and **Czech**

| | |
|---|---|
| ![Device overview](docs/screenshots/01_dashboard.png) | ![Extraction results](docs/screenshots/03_results.png) |
| ![Timeline](docs/screenshots/06_timeline.png) | ![Backup comparison](docs/screenshots/07_comparison.png) |
| ![iOS backup](docs/screenshots/10_ios_backup.png) | ![Android dump analyzer](docs/screenshots/12_android_dump.png) |

---

## Quick start

**Download** – a ready-to-run `ForenziQ.exe` (no Python needed) is on the
[Releases](https://github.com/jelen-forensic-tools/ForenziQ-Toolkit/releases/latest) page.
The newest development build of `main` (rebuilt automatically after every change, not tested like a
stable release) is the [Nightly build](https://github.com/jelen-forensic-tools/ForenziQ-Toolkit/releases/tag/nightly)
pre-release; it shows its version with the commit, e.g. *v1.1.0+6fce99e*.

> **Windows warning:** the `.exe` is not code-signed yet. Windows SmartScreen may show
> *"Windows protected your PC"* – click **More info → Run anyway**. If **Smart App Control** is enabled,
> Windows may block the file entirely; in that case run ForenziQ from source (below).
> You can verify the download against the SHA-256 hash published with each release:
> `Get-FileHash .\ForenziQ.exe -Algorithm SHA256` (PowerShell).

**Requirements:** Windows 10/11 (64-bit), Python 3.11+ (when running from source).

```bash
pip install -r requirements.txt
python main.py
```

or run `run.bat`. For Android, download [SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) and extract them into an
`adb/` folder in the project (or add them to `PATH`) – ADB is not part of this repository.

**Standalone executable** – build a single-file `ForenziQ.exe` (no Python needed on the target PC):

```bash
pip install pyinstaller
python -m PyInstaller ForenziQ.spec --noconfirm --clean
```

See the [User Guide](MANUAL_EN.md) for step-by-step instructions for every module.

---

## Built with

| Component | Purpose |
|---|---|
| Python 3.11+ | Application |
| CustomTkinter | User interface (dark theme) |
| Pillow | Images, EXIF metadata |
| ReportLab | PDF reports |
| openpyxl | Excel export |
| deepdiff | Backup comparison |
| tkintermapview | Interactive map (OpenStreetMap) |
| cryptography | Decrypting encrypted iOS backups |
| SQLite FTS5 (built-in) | Search index |
| pymobiledevice3 *(optional)* | Live iOS extraction |
| paramiko *(optional)* | iOS SSH ramdisk |
| ADB | Android device communication |

---

## Privacy

All acquisition and analysis runs **locally** – no telemetry, no update checks, no cloud. The only
network access is the **Map**, which downloads OpenStreetMap tiles. Output, reports and the search
index are written only to the output folder you choose.

---

## Status and limitations

- The Android dump parser, encrypted iOS backup decryption and the iOS ramdisk module were tested with
  synthetic data – validate them against known reference data before relying on them in a case.
- Android dumps: ext4 and F2FS (FBE/FDE-encrypted user data is reported as unsupported; F2FS-compressed
  files are skipped). The F2FS reader was tested on synthetic images only.
- Nokia S30+: Spreadtrum SC6531E (MOCOR) only.
- Backup import: only Samsung Smart Switch backups for now; the other formats (ADB, MIUI, Takeout,
  Huawei, OPPO, …) are shown as "not available yet". Smart Switch backups protected with a
  password made by the phone app are decrypted with the password; PC / Mac backups with a
  password/PIN: only their unencrypted parts are read. Samsung Health data are encrypted with a key
  kept on the phone and cannot be read; handwriting in Samsung Notes is not converted to text.

---

## Legal notice and disclaimer

> **IMPORTANT – READ BEFORE USE**

This software is intended **exclusively for lawful forensic analysis** of devices for which you have
explicit authorisation – for example your own device, analysis with the owner's consent or on the basis
of a court order, authorised security testing, or education and research in a controlled environment.

**Using this software without such authorisation is illegal** and may violate the criminal law of your
jurisdiction. The author **accepts no responsibility or liability** for any direct, indirect, incidental
or consequential damage arising from the use of this tool, or for any unlawful action of the user.
All responsibility for the manner of use lies solely with the user.

By downloading, installing or running this software you confirm that you have read this notice and agree
to these terms.

---

## License

ForenziQ is licensed under the **[PolyForm Noncommercial License 1.0.0](LICENSE)**.

- ✅ Free to use, study, modify and share for **noncommercial** purposes – personal use, research,
  education, and use by government institutions, public safety organisations (e.g. police),
  charities and educational or public research institutions.
- ❌ **Commercial use is not permitted** – including selling the software, modified versions or
  derived works, bundling it into a paid product or service, or using it for paid commercial work.
- 💼 For commercial use, please contact the author via GitHub for a separate commercial license.

The software is provided "as is", without any warranty (see [LICENSE](LICENSE)).

**Third-party components:** Android SDK Platform-Tools (ADB) by Google are not part of this repository;
when bundled into `ForenziQ.exe` they remain under Google's own terms and are not covered by the license
above.
