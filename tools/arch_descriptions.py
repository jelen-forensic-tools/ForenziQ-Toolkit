"""Plain-language descriptions for the architecture map (tools/arch_graph.py).

Written for readers who do not program: what each part of ForenziQ does for the
examiner, grouped into functional areas. Czech and English.

When a module is added, give it an entry in MODULES; the generator lists the
modules that have none.
"""

# Functional areas, in display order: key -> (colour, (cs name, cs text), (en name, en text))
AREAS = {
    "shell": ("#ffd166",
              ("Ovládání aplikace",
               "Hlavní okno, nabídka vlevo a přehled připojeného zařízení. Odsud uživatel spouští "
               "všechny ostatní části."),
              ("Application",
               "Main window, the menu on the left and the overview of the connected device. "
               "Everything else is started from here.")),
    "android": ("#3ecf8e",
                ("Android přes kabel",
                 "Získávání dat z připojeného telefonu s Androidem přes USB nebo Wi-Fi (ADB): "
                 "kontakty, zprávy, hovory, fotky, aplikace a další."),
                ("Android over cable",
                 "Acquiring data from a connected Android phone over USB or Wi-Fi (ADB): contacts, "
                 "messages, calls, photos, apps and more.")),
    "ios": ("#5b8def",
            ("iPhone",
             "Data z iPhonu třemi cestami: přímo z připojeného telefonu, ze zálohy z iTunes/Finderu "
             "(i šifrované) nebo speciálním postupem přes ramdisk."),
            ("iPhone",
             "iPhone data three ways: from the connected phone, from an iTunes/Finder backup (also "
             "encrypted) or by a special ramdisk acquisition.")),
    "backups": ("#b07cff",
                ("Zálohy telefonů",
                 "Načtení záloh, které vytvořil telefon nebo program výrobce (Samsung Smart Switch, "
                 "Xiaomi, Google Takeout, ADB záloha), bez připojeného telefonu."),
                ("Phone backups",
                 "Reading backups made by the phone or the maker's software (Samsung Smart Switch, "
                 "Xiaomi, Google Takeout, ADB backup) without the phone itself.")),
    "dumps": ("#ef6f8f",
              ("Výpisy paměti",
               "Rozbor kompletní kopie paměti telefonu (fyzický dump) - u Androidu i u tlačítkových "
               "telefonů Nokia S30+. Čte souborové systémy přímo z obrazu."),
              ("Memory dumps",
               "Analysis of a full copy of the phone's memory (physical dump) - Android and Nokia "
               "S30+ feature phones. Reads the file systems straight from the image.")),
    "analysis": ("#4dd0e1",
                 ("Prohlížení a analýza",
                  "Práce se získanými daty: tabulky výsledků, hledání napříč vším, časová osa, mapa "
                  "míst z fotek, porovnání dvou záloh, štítky a poznámky vyšetřovatele."),
                 ("Review and analysis",
                  "Working with the acquired data: result tables, search across everything, "
                  "timeline, map of photo locations, comparing two backups, examiner's tags.")),
    "reports": ("#ff9f43",
                ("Reporty a důkazy",
                 "Výstupy pro spis: PDF, HTML a Excel reporty, exporty tabulek a kontrolní součty, "
                 "které prokazují, že data nikdo nezměnil."),
                ("Reports and evidence",
                 "Output for the case file: PDF, HTML and Excel reports, table exports and "
                 "checksums proving the data has not been altered.")),
    "common": ("#9aa3b5",
               ("Společné pomůcky",
                "Drobné služby, které používají všechny ostatní části: překlady, nastavení, vzhled, "
                "bezpečné názvy souborů."),
               ("Shared helpers",
                "Small services used by all the other parts: translations, settings, look and "
                "feel, safe file names.")),
    "dev": ("#6b7280",
            ("Testy a vývoj",
             "Automatické testy a nástroje pro vývojáře. Uživatel je nevidí; hlídají, že program "
             "funguje správně."),
            ("Tests and development",
             "Automated tests and developer tools. Users never see them; they check that the "
             "program works correctly.")),
}

# How a case flows through the program: (areas involved, (cs title, cs text), (en title, en text))
FLOW = [
    (["android", "ios", "backups", "dumps"],
     ("1. Zdroj dat", "Telefon na kabelu, záloha nebo výpis paměti."),
     ("1. Data source", "Phone on a cable, a backup or a memory dump.")),
    (["android", "ios", "backups", "dumps"],
     ("2. Získání a dekódování", "Program data zkopíruje a převede do jednotných tabulek."),
     ("2. Acquire and decode", "The data is copied and turned into uniform tables.")),
    (["analysis"],
     ("3. Prohlížení a hledání", "Tabulky, hledání, časová osa, mapa, štítky."),
     ("3. Review and search", "Tables, search, timeline, map, tags.")),
    (["reports"],
     ("4. Report a důkazy", "PDF/HTML/Excel report a kontrolní součty pro spis."),
     ("4. Report and evidence", "PDF/HTML/Excel report and checksums for the case file.")),
]

# module -> (area, (cs title, cs description), (en title, en description))
MODULES = {
    # ── application ──
    "main": ("shell", ("Spuštění programu", "Vstupní bod: nastaví prostředí a otevře hlavní okno."),
             ("Program start", "Entry point: prepares the environment and opens the main window.")),
    "gui.app": ("shell", ("Hlavní okno", "Srdce aplikace: nabídka vlevo, horní lišta s tlačítky reportů a přepínání mezi panely. Propojuje všechny ostatní části."),
                ("Main window", "Heart of the application: left menu, top bar with report buttons and switching between panels. Connects all the other parts.")),
    "gui.dashboard": ("shell", ("Přehled zařízení", "Karty s údaji o připojeném telefonu: model, verze Androidu, stav baterie."),
                      ("Device overview", "Cards with details of the connected phone: model, Android version, battery level.")),
    "gui.settings_panel": ("shell", ("Nastavení", "Údaje vyšetřovatele a loga, která se tisknou na titulní stranu reportu."),
                           ("Settings", "Examiner details and logos printed on the report's title page.")),
    "gui.wifi_dialog": ("shell", ("Připojení přes Wi-Fi", "Průvodce bezdrátovým připojením telefonu s Androidem (ADB přes Wi-Fi)."),
                        ("Wi-Fi connection", "Wizard for connecting an Android phone wirelessly (ADB over Wi-Fi).")),

    # ── Android ──
    "core.adb_manager": ("android", ("Spojení s Androidem", "Komunikace s telefonem přes ADB (Android Debug Bridge): najde telefon, posílá příkazy, stahuje soubory."),
                         ("Android connection", "Talks to the phone over ADB (Android Debug Bridge): finds the phone, sends commands, downloads files.")),
    "core.extractor": ("android", ("Extrakce z Androidu", "Vlastní získávání dat z telefonu: kontakty, SMS, hovory, aplikace, fotky, dokumenty, Wi-Fi, účty, prohlížeč, kontrolní součty souborů a smazaná data (s rootem)."),
                       ("Android extraction", "The actual acquisition from the phone: contacts, SMS, calls, apps, photos, documents, Wi-Fi, accounts, browser, file hashes and deleted data (with root).")),
    "gui.extraction": ("android", ("Panel extrakce", "Obrazovka, kde uživatel vybere, co se má z telefonu stáhnout, a sleduje průběh."),
                       ("Extraction panel", "Screen where the user picks what to download from the phone and follows the progress.")),
    "core.bypass": ("android", ("Přístup k zamčenému telefonu", "Postupy pro oprávněný přístup k zamčenému Androidu: zadání známého kódu, odstranění zámku přes root/TWRP, ochrana FRP."),
                    ("Locked phone access", "Procedures for authorised access to a locked Android: entering a known code, removing the lock via root/TWRP, FRP protection.")),
    "gui.bypass_panel": ("android", ("Panel odemčení", "Obrazovka pro postupy odemčení s upozorněními a stavem zařízení."),
                         ("Unlock panel", "Screen for the unlock procedures, with warnings and the device state.")),

    # ── iPhone ──
    "core.ios_manager": ("ios", ("Spojení s iPhonem", "Komunikace s připojeným iPhonem (knihovna pymobiledevice3): informace o zařízení a přístup ke službám."),
                         ("iPhone connection", "Talks to the connected iPhone (pymobiledevice3 library): device information and access to its services.")),
    "core.ios_extractor": ("ios", ("Extrakce z iPhonu", "Získání dat přímo z připojeného iPhonu: informace o zařízení, nainstalované aplikace a fotky."),
                           ("iPhone extraction", "Acquires data straight from the connected iPhone: device information, installed apps and photos.")),
    "gui.ios_panel": ("ios", ("Panel iPhonu", "Obrazovka pro extrakci z připojeného iPhonu."),
                      ("iPhone panel", "Screen for extraction from the connected iPhone.")),
    "core.ios_backup_parser": ("ios", ("Čtení zálohy iPhonu", "Z iTunes/Finder zálohy vytáhne zprávy, hovory, kontakty, poznámky, kalendář, Safari, fotky, WhatsApp, Viber a další."),
                               ("iPhone backup reader", "Pulls messages, calls, contacts, notes, calendar, Safari, photos, WhatsApp, Viber and more out of an iTunes/Finder backup.")),
    "core.ios_backup_crypto": ("ios", ("Dešifrování zálohy iPhonu", "S heslem zálohy odemkne šifrovanou zálohu - díky tomu jsou k dispozici i data jako WhatsApp bez jailbreaku."),
                               ("iPhone backup decryption", "Unlocks an encrypted backup with its password - this makes data such as WhatsApp available without a jailbreak.")),
    "gui.ios_backup_panel": ("ios", ("Panel záloh iPhonu", "Výběr zálohy iPhonu, zadání hesla a volba, co se má načíst."),
                             ("iPhone backup panel", "Choosing an iPhone backup, entering its password and what to load.")),
    "core.ios_ramdisk": ("ios", ("Akvizice přes ramdisk", "Kopírování dat z iPhonu spuštěného do speciálního ramdisku (checkm8) přes SSH - pro starší modely."),
                         ("Ramdisk acquisition", "Copies data from an iPhone booted into a special ramdisk (checkm8) over SSH - for older models.")),
    "gui.ios_ramdisk_panel": ("ios", ("Panel ramdisku", "Obrazovka pro připojení k ramdisku a výběr dat."),
                              ("Ramdisk panel", "Screen for connecting to the ramdisk and choosing the data.")),

    # ── backups ──
    "core.backup_importer": ("backups", ("Import záloh", "Pozná typ zálohy, rozbalí ji (i zašifrovanou) a spustí čtení jednotlivých druhů dat. Výsledek uloží do stejných tabulek jako extrakce z telefonu."),
                             ("Backup import", "Recognises the backup type, unpacks it (also encrypted ones) and runs the readers for each kind of data. Saves the result in the same tables as a phone extraction.")),
    "core.backup_parsers": ("backups", ("Čtečky dat ze záloh", "Převádí databáze a soubory ze zálohy (kontakty, SMS, hovory, Wi-Fi, kalendář, prohlížeč, poznámky, aplikace) do jednotných tabulek."),
                            ("Backup data readers", "Turns databases and files from a backup (contacts, SMS, calls, Wi-Fi, calendar, browser, notes, apps) into uniform tables.")),
    "core.android_ab": ("backups", ("ADB záloha (.ab)", "Rozbalí zálohu Androidu ve formátu .ab (i se heslem); stejný formát je ukrytý i v zálohách Xiaomi."),
                        ("ADB backup (.ab)", "Unpacks an Android .ab backup (also password-protected); the same format hides inside Xiaomi backups.")),
    "core.smartswitch": ("backups", ("Samsung Smart Switch", "Dešifruje a čte zálohy Samsung Smart Switch z počítače i z karty/USB disku."),
                         ("Samsung Smart Switch", "Decrypts and reads Samsung Smart Switch backups made on a PC or on a card/USB drive.")),
    "core.smartswitch_inventory": ("backups", ("Obsah zálohy Samsung", "Soupis, co záloha Samsung obsahuje a co se z ní podařilo načíst."),
                                   ("Samsung backup contents", "Inventory of what a Samsung backup contains and what could be read from it.")),
    "core.backup_results": ("backups", ("Výsledky importu", "Načte hotový import zpět, aby se dal zobrazit v tabulkách a reportech."),
                            ("Import results", "Loads a finished import back so it can be shown in tables and reports.")),
    "gui.backup_panel": ("backups", ("Panel záloh", "Obrazovka pro výběr zálohy, formátu, hesla a dat k načtení."),
                         ("Backup panel", "Screen for choosing a backup, its format, password and the data to load.")),

    # ── memory dumps ──
    "core.android_dump": ("dumps", ("Rozbor dumpu Androidu", "Z kopie paměti Androidu najde datový oddíl a vytáhne z něj kontakty, SMS, hovory, WhatsApp, prohlížeč, Wi-Fi, Bluetooth, účty, aplikace a fotky."),
                          ("Android dump analysis", "Finds the data partition in an Android memory copy and extracts contacts, SMS, calls, WhatsApp, browser, Wi-Fi, Bluetooth, accounts, apps and photos.")),
    "gui.android_dump_panel": ("dumps", ("Panel dumpu Androidu", "Výběr obrazu paměti, oddílu a dat k rozboru."),
                               ("Android dump panel", "Choosing the memory image, the partition and the data to analyse.")),
    "core.adump": ("dumps", ("Čtečky obrazů Androidu", "Balíček čteček pro obrazy paměti Androidu."),
                   ("Android image readers", "Package of readers for Android memory images.")),
    "core.adump.image": ("dumps", ("Obraz paměti a oddíly", "Otevře obraz (i komprimovaný 'sparse'), najde v něm oddíly a pozná, jaký souborový systém obsahují."),
                         ("Image and partitions", "Opens the image (also compressed 'sparse' ones), finds its partitions and tells which file system they hold.")),
    "core.adump.ext4": ("dumps", ("Souborový systém ext4", "Čte soubory a složky ze systému ext4, který používá většina Androidů."),
                        ("ext4 file system", "Reads files and folders from ext4, the file system most Android phones use.")),
    "core.adump.f2fs": ("dumps", ("Souborový systém F2FS", "Čte soubory a složky ze systému F2FS (Samsung, Motorola a další)."),
                        ("F2FS file system", "Reads files and folders from F2FS (Samsung, Motorola and others).")),
    "core.adump.abx": ("dumps", ("Binární XML Androidu", "Převede systémové soubory Androidu 12+ uložené v binárním XML do čitelné podoby."),
                       ("Android binary XML", "Turns Android 12+ system files stored as binary XML into readable form.")),
    "core.s30_dump": ("dumps", ("Rozbor Nokia S30+", "Spustí rozbor výpisu paměti tlačítkové Nokie a výsledky převede do formátu ForenziQ."),
                      ("Nokia S30+ analysis", "Runs the analysis of a Nokia feature-phone memory dump and converts the results to the ForenziQ format.")),
    "gui.s30_panel": ("dumps", ("Panel Nokia S30+", "Obrazovka pro výběr výpisu paměti Nokie a spuštění rozboru."),
                      ("Nokia S30+ panel", "Screen for choosing the Nokia memory dump and starting the analysis.")),
    "core.s30": ("dumps", ("Analyzátor Nokia S30+", "Samostatný analyzátor výpisů paměti telefonů se Spreadtrum SC6531E (sdílený i jako samostatný program)."),
                 ("Nokia S30+ analyser", "Stand-alone analyser for memory dumps of Spreadtrum SC6531E phones (also shipped as a separate program).")),
    "core.s30.analyzer": ("dumps", ("Dekodér paměti Nokia", "Najde v paměti kontakty, SMS, hovory a soubory a dekóduje je."),
                          ("Nokia memory decoder", "Finds contacts, SMS, calls and files in the memory and decodes them.")),
    "core.s30.pipeline": ("dumps", ("Průběh rozboru Nokia", "Celý rozbor krok za krokem: načtení, dekódování, export, report."),
                          ("Nokia analysis run", "The whole analysis step by step: load, decode, export, report.")),
    "core.s30.export": ("dumps", ("Export Nokia", "Uloží výsledky do CSV, vizitek (vCard) a vytažených souborů."),
                        ("Nokia export", "Saves the results as CSV, contact cards (vCard) and extracted files.")),
    "core.s30.report": ("dumps", ("Report Nokia", "PDF report z rozboru tlačítkové Nokie."),
                        ("Nokia report", "PDF report of the Nokia feature-phone analysis.")),
    "core.s30.i18n": ("dumps", ("Překlady analyzátoru Nokia", "České a anglické texty samostatného analyzátoru."),
                      ("Nokia analyser texts", "Czech and English texts of the stand-alone analyser.")),
    "core.s30.demo": ("dumps", ("Ukázkový výpis Nokia", "Vyrobí umělý výpis paměti pro předvedení a testy."),
                      ("Nokia demo dump", "Creates an artificial memory dump for demonstrations and tests.")),

    # ── review and analysis ──
    "gui.results_panel": ("analysis", ("Výsledky", "Tabulky se všemi získanými daty; vlevo seznam kategorií, vpravo záznamy s detailem."),
                          ("Results", "Tables with all acquired data; categories on the left, records with details on the right.")),
    "gui.search_panel": ("analysis", ("Hledání", "Hledá slovo, číslo nebo jméno napříč všemi daty najednou, i podle seznamů klíčových slov."),
                         ("Search", "Finds a word, number or name across all the data at once, also by keyword lists.")),
    "core.search_index": ("analysis", ("Vyhledávací rejstřík", "Rejstřík všech záznamů, díky kterému je hledání rychlé, ignoruje diakritiku a zvládá i čínštinu či arabštinu."),
                          ("Search index", "Index of all records that makes search fast, ignores accents and handles e.g. Chinese or Arabic.")),
    "gui.timeline": ("analysis", ("Časová osa", "Všechny události (zprávy, hovory, fotky, návštěvy webů...) seřazené podle času."),
                     ("Timeline", "All events (messages, calls, photos, web visits...) in time order.")),
    "gui.map_panel": ("analysis", ("Mapa", "Zobrazí na mapě místa, kde byly pořízeny fotografie (podle GPS v EXIF)."),
                      ("Map", "Shows on a map where photos were taken (from GPS in EXIF).")),
    "gui.comparison": ("analysis", ("Porovnání záloh", "Porovná dvě extrakce a ukáže, co přibylo, co zmizelo a co se změnilo."),
                       ("Backup comparison", "Compares two extractions and shows what was added, removed or changed.")),
    "core.case_tags": ("analysis", ("Štítky a záznam činnosti", "Štítky vyšetřovatele u záznamů (např. 'důležité'), seznamy klíčových slov a záznam, kdo co kdy označil."),
                       ("Tags and audit trail", "Examiner's tags on records (e.g. 'important'), keyword lists and a log of who tagged what and when.")),
    "gui.tagging": ("analysis", ("Okna pro štítky", "Dialogy pro přidání štítků a správu seznamů klíčových slov."),
                    ("Tagging dialogs", "Dialogs for adding tags and managing keyword lists.")),
    "core.leapp": ("analysis", ("ALEAPP / iLEAPP", "Spustí známé open-source nástroje ALEAPP/iLEAPP nad daty případu a jejich výsledky přidá do případu."),
                   ("ALEAPP / iLEAPP", "Runs the well-known open-source tools ALEAPP/iLEAPP on the case data and adds their results to the case.")),
    "gui.leapp_panel": ("analysis", ("Panel ALEAPP / iLEAPP", "Obrazovka pro nastavení a spuštění ALEAPP/iLEAPP."),
                        ("ALEAPP / iLEAPP panel", "Screen for setting up and running ALEAPP/iLEAPP.")),

    # ── reports and evidence ──
    "core.report": ("reports", ("Reporty", "Vytvoří PDF, HTML a Excel report případu: titulní strana, obsah, údaje o zařízení a tabulky dat."),
                    ("Reports", "Builds the PDF, HTML and Excel report of the case: title page, contents, device details and data tables.")),
    "core.report_columns": ("reports", ("Sloupce reportu", "Určuje, které údaje a v jakém pořadí se v reportu u každé tabulky ukážou."),
                            ("Report columns", "Decides which details, and in which order, each report table shows.")),
    "core.report_integrity": ("reports", ("Integrita v reportu", "Kapitola reportu s kontrolními součty a záznamem o průběhu akvizice."),
                              ("Integrity in the report", "Report chapter with checksums and the acquisition log.")),
    "core.evidence": ("reports", ("Důkazní manifest", "Ke každému souboru spočítá otisk (MD5, SHA-256) a později ověří, že nic nebylo změněno, smazáno ani přidáno."),
                      ("Evidence manifest", "Computes a fingerprint (MD5, SHA-256) of every file and later verifies nothing was changed, deleted or added.")),
    "core.export_formats": ("reports", ("Export tabulek", "Uloží tabulky dat také jako CSV, Excel a HTML pro další zpracování."),
                            ("Table export", "Also saves the data tables as CSV, Excel and HTML for further work.")),
    "core.contacts_xlsx": ("reports", ("Kontakty do Excelu", "Jednoduchý Excel se jmény a telefonními čísly."),
                           ("Contacts to Excel", "Simple Excel sheet with names and phone numbers.")),

    # ── shared helpers ──
    "core.i18n": ("common", ("Překlady", "Všechny texty programu v češtině a angličtině; přepínání jazyka."),
                  ("Translations", "All program texts in Czech and English; language switching.")),
    "core.settings": ("common", ("Uložená nastavení", "Ukládá a načítá nastavení uživatele."),
                      ("Stored settings", "Saves and loads the user's settings.")),
    "core.version": ("common", ("Verze programu", "Jediné místo, kde je uvedené číslo verze."),
                     ("Program version", "The single place holding the version number.")),
    "core.pathsafe": ("common", ("Bezpečné názvy souborů", "Upraví názvy souborů z telefonu tak, aby šly uložit ve Windows a nemohly zapisovat mimo složku případu."),
                      ("Safe file names", "Adjusts file names from the phone so Windows can store them and they cannot write outside the case folder.")),
    "gui.theme": ("common", ("Vzhled", "Jednotné barvy, písma a ovládací prvky všech obrazovek."),
                  ("Look and feel", "Shared colours, fonts and controls of all screens.")),
    "gui.iconset": ("common", ("Ikony", "Načítání ikon jednotlivých modulů."),
                    ("Icons", "Loads the module icons.")),
    "gui.logo": ("common", ("Logo", "Kreslí logo ForenziQ v levém panelu."),
                 ("Logo", "Draws the ForenziQ logo in the side bar.")),
    "gui.scroll_dropdown": ("common", ("Rozbalovací seznam", "Rozbalovací výběr s posuvníkem pro dlouhé seznamy."),
                            ("Dropdown list", "Drop-down selector with a scroll bar for long lists.")),
    "gui.window_start": ("common", ("Otevření okna", "Zajistí, že se okno otevře maximalizované na správném monitoru."),
                         ("Window start", "Makes the window open maximised on the right monitor.")),
    "core": ("common", ("Balíček core", "Logika programu (bez obrazovek)."), ("core package", "Program logic (no screens).")),
    "gui": ("common", ("Balíček gui", "Obrazovky programu."), ("gui package", "Program screens.")),
}


def describe(module: str, group: str):
    """(area, cs (title, text), en (title, text)) for a module; tests/tools get a generic text."""
    if module in MODULES:
        return MODULES[module]
    if group in ("tests", "tools"):
        name = module.split(".")[-1]
        return ("dev", (name, "Automatický test nebo vývojářský nástroj."),
                (name, "Automated test or developer tool."))
    return None
