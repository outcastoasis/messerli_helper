# Messerli Helper

Messerli Helper ist eine lokale Windows-Desktop-App für die Tagesplanung und die Übertragung in die Messerli-Zeiterfassung (ZERF). Ein Tag wird im Helper geplant und anschliessend entweder direkt über die ZERF-Webapp übertragen oder per Tastatur-Automation in Messerli eingetragen.

## Funktionsumfang

- Tagesplanung im 15-Minuten-Raster (Hauptbereich 06:00 bis 18:00, ganzer Tag erreichbar)
- Zeitblöcke per Drag anlegen, verschieben, vergrössern, verkleinern, teilen und löschen
- Blocktypen für Arbeit, Pause und Kompensation; überlappende Einträge werden nebeneinander dargestellt
- Projektvorlagen mit lokaler Speicherung, Standardbemerkungen, Favoriten und Ein-/Ausblenden
- Vorlagenverwaltung mit vollständiger, lokal gespeicherter ZERF-Projektliste
- Validierung gegen Überlappungen, ungültige Zeiträume und fehlende Pflichtfelder
- Produktivzeit-Anzeige mit Soll/Ist-Differenz pro Wochentag
- Mittagsspesen, wahlweise über die Webapp oder die Tastatur-Automation
- **In Webapp überschreiben**: gleicht ZERF für den angezeigten Tag genau an den Helper an
- Outlook-Termine des Tages als Einträge übernehmen
- Marker «PC an / PC aus» aus dem Windows-Ereignisprotokoll
- Einstellungen (Zahnrad) mit About inkl. Änderungsverlauf, Webapp-ZERF, Ansicht und Kalender
- Tastatur-Automation mit Countdown und sofortigem Abbruch über `ESC`
- Anmeldung ohne Klartextpasswort in Dateien; Ablage im Windows Credential Manager
- Lokales Logging unter `%LOCALAPPDATA%\MesserliHelper\logs`

## Voraussetzungen

- Windows 10 oder neuer
- Python 3.12 oder neuer (für Builds: Python 3.13 von python.org, siehe unten)
- geöffnete Messerli-Zeiterfassung für die Tastatur-Automation
- Outlook (klassisch) für die Übernahme von Kalendereinträgen
- optional: Inno Setup 6 (`ISCC.exe`) für den Installer-Build

## Installation und Start

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m app.main
```

Die App speichert ihre Daten standardmässig unter `%LOCALAPPDATA%\MesserliHelper`. Beim ersten Start werden die Beispielvorlagen aus [examples/project_templates.json](examples/project_templates.json) automatisch in den lokalen Datenspeicher übernommen.

## Bedienung

1. Datum wählen oder bei Bedarf einen Tag kopieren und einfügen.
2. In der Tagesansicht einen Zeitblock per Drag aufziehen oder mit **Kalender** die Outlook-Termine des Tages übernehmen.
3. Blocktyp, Zeitraum, Projektnummer, Kostenart und Bemerkung festlegen. Eine bereits vorhandene Bemerkung wird beim Zuweisen eines Projekts nicht überschrieben.
4. Rechts die Validierung, die Zeitbilanz und bei Bedarf **Mittagsspesen** prüfen.
5. Übertragen:
   - **Messerli Web → In Webapp überschreiben** für die direkte Übertragung, oder
   - **Windows Eingabe → Ausfüllen in Messerli** für die Tastatur-Automation: das erste leere Auftragsfeld in Messerli anklicken und den Countdown abwarten. Abbruch jederzeit mit `ESC`.

## Projektvorlagen

Das Stift-Symbol bei «Projektvorlagen» öffnet die Vorlagenverwaltung:

- Liste aller Vorlagen; mit dem Auge wird eine Vorlage in der Seitenleiste ein- oder ausgeblendet.
- Formular zum Erfassen und Bearbeiten von Vorlagen.
- **Projekte aus der ZERF-Webapp**: «Projektliste aktualisieren» lädt alle buchbaren Aufträge aus ZERF und speichert sie lokal mit Datum. Gefiltert wird sofort und lokal nach Nummer, Bezeichnung oder Kunde (mehrere Wörter werden kombiniert). «Nur Projekte ohne Vorlage» blendet bereits übernommene Projekte aus. Projekte werden erst mit **Als Projektvorlage hinzufügen** übernommen.

ZERF bietet keine Abfrage «alle Aufträge», nur eine seitenweise Suche. Der Helper sucht deshalb nacheinander mit den Ziffern 0–9 (bei Bedarf zweistellig) und führt die Treffer ohne Doppelte zusammen. Ein abgebrochener Ladevorgang überschreibt die gespeicherte Liste nicht.

## Messerli-Webverbindung

Unter **Einstellungen → Webapp-ZERF** (oder **Messerli Web → Verbindung konfigurieren**) werden Webadresse, Benutzername, Übertragungsart, Zertifikatsmodus und Zertifikats-Fingerabdruck festgelegt. Eine Firmenadresse ist nicht fest eingebaut. Das Passwort wird nie in `preferences.json` gespeichert, sondern im Windows Credential Manager.

Zertifikatsmodi:

- **Automatisch**: zuerst normale Zertifikats- und Hostnamenprüfung; nur bei einem Zertifikatsfehler wird für die konfigurierte Webadresse der konfigurierte SHA-256-Fingerabdruck auf derselben TLS-Verbindung geprüft.
- **Strikt**: normale CA-, Laufzeit- und Hostnamenprüfung.
- **Gepinntes Zertifikat**: nur die exakt konfigurierte Origin und der exakt konfigurierte SHA-256-Fingerabdruck werden akzeptiert.

### In Webapp überschreiben

Gleicht ZERF für den angezeigten Tag genau an den Helper an. Es wird immer nur ein Tag übertragen.

1. Der Helper liest den kompletten ZERF-Tag inklusive Revision und Sperrstatus jedes Eintrags.
2. Eine Vorschau zeigt pro Eintrag: bleibt, wird angelegt, wird überschrieben, wird gelöscht, gesperrt oder Konflikt. Mit «Inkl. Mittagspesen» erscheint auch die Spese.
3. Erst nach Bestätigung wird geschrieben. Vorher wird der ZERF-Tag als Sicherung unter `zerf-sicherungen` im Datenordner abgelegt.
4. Gesperrte oder geschützte Einträge werden nie verändert. Vor jedem Löschen wird der Eintrag erneut gelesen; bei geänderter Revision wird abgebrochen.
5. Nach jedem Schreiben wird der Tag erneut gelesen und das Ergebnis geprüft.

**Lokale Einträge übertragen** ergänzt ZERF nur um fehlende Einträge; vorhandene ZERF-Einträge bleiben unverändert.

### Mittagsspesen über die Webapp

Ist «Inkl. Mittagspesen» angehakt, legt der Helper die Spese «52 Mittagessen» (Menge 1, Ansatz aus ZERF, Bemerkung «Mittag») auf dem Projekt der längsten Fahrt an, ohne Fahrt auf dem Projekt vor oder nach der Mittagspause. Ohne Haken bleiben vorhandene Spesen in ZERF unberührt.

### Fehlermeldungen

HTTP- und Verbindungsfehler werden mit möglicher Ursache angezeigt, z.B. «HTTP 500 – möglicherweise sind alle Lizenzen besetzt», «Webapp startet nicht (HTTP 500.30)» oder eine Blockierung durch die Firewall.

## Kalender und PC-Marker

- **Kalender** liest die Termine des angezeigten Tages aus Outlook (klassisch, über COM). Termine werden als Einträge ohne Projekt angelegt, der Titel wird zur Bemerkung. Start wird abgerundet, Ende aufgerundet. Abgesagte, abgelehnte, freie und sehr lange Termine sind nicht vorausgewählt; private Termine erscheinen als «Privat». Postfach und Regeln stehen unter **Einstellungen → Kalender**.
- **PC an / PC aus** zeigt die erste Anmeldung bzw. Entsperrung und das letzte Abmelden bzw. Sperren des Tages aus dem Windows-Ereignisprotokoll. Neustarts durch nächtliche Updates zählen nicht. Unter **Einstellungen → Ansicht** abschaltbar; dann wird das Ereignisprotokoll nicht gelesen.

## Tests

```powershell
.venv\Scripts\python.exe -m pytest tests
```

## Build und Packaging

Builds laufen immer mit der Python-Umgebung `.venv` im Repository (Python 3.13 von python.org). Andere Python-Installationen können in der gebauten EXE die SSL-Verbindung zur Webapp brechen. Einmalig einrichten:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

### EXE bauen

```powershell
.\build_exe.ps1
```

Der Standard-Build erzeugt eine gebündelte Anwendung unter `dist\MesserliHelper\MesserliHelper.exe`. Für eine einzelne EXE-Datei `.\build_exe.ps1 -OneFile`; das Ergebnis liegt dann unter `dist\MesserliHelper.exe`.

Der Build läuft über [MesserliHelper.spec](MesserliHelper.spec). Vor dem Packaging werden `packaging/windows/version_info.txt` und `packaging/windows/installer_metadata.iss` automatisch aus `app/metadata.py` erzeugt.

Selbsttest der gebauten EXE (Ladebildschirm, SSL, Erreichbarkeit der Webapp):

```powershell
$env:MESSERLI_HELPER_NET_CHECK = "$env:TEMP\net_check.json"
$env:MESSERLI_HELPER_NET_CHECK_URL = "https://<webadresse>"
.\dist\MesserliHelper\MesserliHelper.exe
Get-Content "$env:TEMP\net_check.json"
```

### Installer bauen

```powershell
.\build_installer.ps1
```

Optional ohne neuen EXE-Build: `.\build_installer.ps1 -SkipExeBuild`.

Der Installer wird als Per-User-Setup gebaut und installiert standardmässig nach `%LOCALAPPDATA%\Programs\Messerli Helper`. Die Installer-Dateien landen unter `dist\installer\`. Beim Deinstallieren fragt der Uninstaller, ob der Datenordner gelöscht werden soll; für ein Update mit «Nein» antworten.

### Auto-Updates über GitHub Releases

Die App prüft beim Start auf neue veröffentlichte Versionen über GitHub Releases.
Mit dem Toolbar-Button `Nach Updates suchen` kann die Prüfung manuell gestartet werden.

1. Version zentral in `app/metadata.py` anpassen und einen Eintrag oben in `app/changelog.py` ergänzen (ein Test prüft, dass beide übereinstimmen).
2. Tests ausführen.
3. `.\build_installer.ps1` ausführen.
4. Auf GitHub einen Release zum gebauten Commit mit dem Tag `vX.Y.Z` vorbereiten.
5. Den Installer `dist\installer\MesserliHelper-Setup-X.Y.Z.exe` als Release-Asset hochladen.
6. Den vollständig vorbereiteten Release veröffentlichen und als neueste Version markieren.

## Projektstruktur

```text
app/                  Anwendungscode für UI, Modelle, Services und Automation
app/integrations/     ZERF-WebAPI (Anmeldung, Client, Mapper, Fehlertexte)
tests/                Pytest-Testfälle
tools/                Nur lesende Diagnose-Skripte für die ZERF-WebAPI
examples/             Beispiel- und Seed-Daten
packaging/windows/    Icons, Inno-Setup-Skripte und Build-Metadaten
build_exe.ps1         PyInstaller-Build
build_installer.ps1   Inno-Setup-Build
MesserliHelper.spec   PyInstaller-Spezifikation
```

## Lokale Daten

Die Anwendung schreibt ihre Nutzdaten in `%LOCALAPPDATA%\MesserliHelper`:

- `days\YYYY-MM-DD.json` für gespeicherte Tagesblöcke
- `templates.json` für Projektvorlagen
- `preferences.json` für lokale Einstellungen (ohne Passwort)
- `zerf_projekte.json` für die zuletzt geladene ZERF-Projektliste
- `pc_activity.json` als Cache der PC-Marker vergangener Tage
- `sync\links.json` für Zuordnungen zwischen lokalen Blöcken und verifizierten ZERF-Einträgen
- `zerf-sicherungen\` für Sicherungen des ZERF-Tages vor dem Überschreiben
- `logs\messerli-helper.log` für Laufzeitprotokolle

## Grenzen und Hinweise

- Für die Webübertragung müssen die internen ZERF-Routen (Bereich `/Zeit/`) und die Verträge von `SetZeit` und `SetSpesen` der eingesetzten ZERF-Version entsprechen. Vertragsänderungen werden als Fehler angezeigt und nicht stillschweigend akzeptiert.
- Die Kalenderübernahme funktioniert nur mit dem klassischen Outlook, nicht mit dem neuen Outlook.
- Die Tastatur-Automation setzt weiterhin den manuellen Fokus auf das erste leere Messerli-Feld voraus.
- Der globale `ESC`-Abbruch verwendet `keyboard`; je nach Windows-Rechtekontext kann eine erhöhte Berechtigung hilfreich sein.
- Build-Artefakte und lokale Cache-Dateien gehören nicht ins Repository und werden über die `.gitignore` ausgeschlossen.
