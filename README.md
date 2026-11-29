# Messerli Helper

Messerli Helper ist eine lokale Windows-Desktop-App für die Tagesplanung und die sichere Synchronisation mit der Messerli-Zeiterfassung. Die direkte ZERF-Webübertragung liest den vorhandenen Tag, zeigt einen Abgleich und schreibt nur ausdrücklich bestätigte Änderungen. Die bewährte Tastatur-Automation bleibt als Fallback erhalten.

## Funktionsumfang

- Tagesplanung im 15-Minuten-Raster von 06:00 bis 18:00
- Zeitblöcke per Drag anlegen, verschieben, vergrössern, verkleinern, teilen und löschen
- Blocktypen für Arbeit, Pause und Kompensation
- Projektvorlagen mit lokaler Speicherung, Standardbemerkungen und Favoriten
- Validierung gegen Überlappungen, ungültige Zeiträume und fehlende Pflichtfelder
- Produktivzeit-Anzeige mit Soll/Ist-Differenz pro Wochentag
- Automation mit Countdown und sofortigem Abbruch über `ESC`
- direkte HTTPS-Verbindung zur Messerli-Webanwendung mit strikter oder exakt gepinnter Zertifikatsprüfung
- Anmeldung ohne Klartextpasswort in Dateien; optionale Ablage im Windows Credential Manager
- Synchronisationsvorschau für vorhandene, neue, kollidierende und geschützte ZERF-Einträge
- selektive ZERF-Löschung mit Einzelauswahl, erneuter Vorprüfung und Nachprüfung
- idempotente, nach jedem Schreiben erneut gelesene und verifizierte Übertragung
- kontrollierter Hintergrundbetrieb nur für ausdrücklich freigegebene Tage
- persistenter, geheimnisfreier Laufstatus mit sicherer Wiederaufnahme nach Fehlern
- Lokales Logging unter `%LOCALAPPDATA%\MesserliHelper\logs`

## Voraussetzungen

- Windows 10 oder neuer
- Python 3.12 oder neuer
- geöffnete Messerli-Zeiterfassung für die eigentliche Automation
- optional: Inno Setup 6 (`ISCC.exe`) für den Installer-Build

## Installation und Start

Für den lokalen Start reichen die Runtime-Abhängigkeiten:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m app.main
```

Für Tests, PyInstaller und Packaging:

```powershell
python -m pip install -r requirements-dev.txt
```

Die App speichert ihre Daten standardmässig unter `%LOCALAPPDATA%\MesserliHelper`. Beim ersten Start werden die Beispielvorlagen aus [examples/project_templates.json](examples/project_templates.json) automatisch in den lokalen Datenspeicher übernommen.

## Bedienung

1. Datum wählen oder bei Bedarf den Vortag kopieren.
2. In der Tagesansicht einen Zeitblock per Drag aufziehen.
3. Blocktyp, Zeitraum, Projektnummer, Kostenart und Bemerkung festlegen. Zusätzlich verfügbare Server-Kostenarten stehen standardmässig eingeklappt unter `Weitere ZERF-Kostenarten`.
4. Weitere Blöcke erstellen oder bestehende Einträge per Doppelklick bearbeiten.
5. Rechts die Validierung und die Produktivzeit prüfen.
6. Entweder `Übertragungsvorschau` für die Webübertragung oder `Ausfüllen in Messerli` für den Tastatur-Fallback wählen.
7. Das erste leere Auftragsfeld in Messerli anklicken und den Countdown bestätigen.
8. Die Automation bei Bedarf jederzeit mit `ESC` abbrechen.

## Messerli-Webverbindung

Unter **Messerli Web → Verbindung konfigurieren** werden Webadresse, Benutzername, Übertragungsart und Zertifikatsmodus festgelegt. Das Passwort wird nie in `preferences.json` gespeichert. Mit **Passwort sicher speichern/ändern** landet es im Windows Credential Manager.

Zertifikatsmodi:

- **Automatisch**: zuerst normale Zertifikats- und Hostnamenprüfung; nur bei einem Zertifikatsfehler wird für `https://webapp.rebsamen.net:443` der konfigurierte SHA-256-Fingerabdruck auf derselben TLS-Verbindung geprüft.
- **Strikt**: normale CA-, Laufzeit- und Hostnamenprüfung.
- **Gepinntes Zertifikat**: nur die exakt konfigurierte Origin und der exakt konfigurierte SHA-256-Fingerabdruck werden akzeptiert.

Vor jeder Übertragung liest der Helper den kompletten ZERF-Tag. Die Vorschau kennzeichnet „bereits vorhanden“, „wird angelegt“, „wird aktualisiert“, „Konflikt“, „gesperrt“ und „Fehler“. Der bestehende Mittagblock wird anhand der Pause-Kostenart und 12:00–13:00 erkannt, nicht anhand des Bemerkungstexts. Fremde oder geschützte Einträge werden nicht verändert.

Über **Ausgewählte ZERF-Einträge löschen** öffnet sich der selektive Löschablauf ohne Vorauswahl. Im sichtbaren Dialog kann **Alle löschbaren auswählen** ausdrücklich betätigt werden. Gesperrte, schreibgeschützte oder nicht vollständig prüfbare Einträge bleiben ausgeschlossen. Eine eigenständige Tageslöschung gibt es nicht. Vor der endgültigen Bestätigung werden Datum, Zeit, Auftrag, Kostenart, Bemerkung und Recid vollständig angezeigt. Der Helper liest jeden ausgewählten Eintrag direkt vor dem Löschen nochmals und bricht bei fehlenden Schutzfeldern, einer geänderten Revision, einem anderen Datum oder Schutzstatus ab. Doppelte Recids in der Vorschau verhindern den Löschlauf. Nach jedem Versuch wird der Tagesbestand verglichen; bei zusätzlichen Änderungen oder einer unklaren Nachprüfung werden weitere Löschungen gestoppt. Nach Abschluss wird der Tag erneut gelesen. Ohne die zweite Bestätigung wird nichts gelöscht.

Nach jedem bestätigten `SetZeit` liest der Helper den einzelnen Eintrag und den ganzen Tag erneut. Erst nach fachlich erfolgreicher Prüfung wird die lokale Zuordnung gespeichert. Bleibt eine Serverantwort unklar, wird vor einem weiteren Versuch gelesen und ein bereits angelegter exakter Eintrag übernommen, damit kein Duplikat entsteht.

### Kontrollierter Hintergrundbetrieb

Der Hintergrundbetrieb arbeitet nur, solange Messerli Helper läuft. Er ist nach Installation deaktiviert und benötigt zwei unabhängige Freigaben:

1. `Kontrollierten Hintergrundbetrieb aktivieren`
2. pro gewünschtem Datum `Diesen Tag für Hintergrundübertragung freigeben`

Ohne beide Freigaben erfolgen keine automatischen Schreibzugriffe. Ein freigegebener Tag wird ungefähr alle fünf Minuten abgeglichen; mit `Freigegebene Tage jetzt sicher abgleichen` kann derselbe Lauf sofort gestartet werden. Das Passwort bleibt dabei im Windows Credential Manager und wird weder in den Status noch ins Protokoll geschrieben.

Vor jedem Lauf wird der aktuelle ZERF-Tag gelesen und über denselben Gateway- und Synchronisationsservice wie bei der manuellen Übertragung geplant. Sobald ein freigegebener lokaler Block einen Konflikt, eine Überschneidung, eine Sperre oder einen Auflösungsfehler hat, wird für den ganzen betroffenen Tag nichts geschrieben. Nur `create`- und `update`-Aktionen der ausdrücklich freigegebenen Tage sind zulässig; der Hintergrunddienst führt niemals `DeleteZeit` aus.

Jeder einzelne Schreibzugriff wird anschliessend erneut aus ZERF gelesen und fachlich bestätigt. Nach Verbindungsfehlern oder einem unklaren Ausgang bleibt der Tag vorgemerkt. Der nächste Lauf beginnt wieder mit einem vollständigen Lesevorgang, erkennt bereits vorhandene Einträge und verhindert dadurch Duplikate. Die Freigabe kann jederzeit über die globale Checkbox deaktiviert oder pro Tag entfernt werden. Ein bereits laufender POST wird aus Sicherheitsgründen noch nachgeprüft und nicht abgebrochen.

## Tests

```powershell
python -m pytest tests
```

Die Tests decken aktuell unter anderem Zeitkonvertierung, Validierung, Sortierung, JSON-Serialisierung und die Generierung der Automationsschritte ab.

## Build und Packaging

### EXE bauen

```powershell
.\build_exe.ps1
```

Der Standard-Build erzeugt eine gebündelte Anwendung unter `dist\MesserliHelper\MesserliHelper.exe`.

Für eine einzelne EXE-Datei:

```powershell
.\build_exe.ps1 -OneFile
```

Dann liegt das Ergebnis unter `dist\MesserliHelper.exe`.

Der Build läuft über [MesserliHelper.spec](MesserliHelper.spec). Vor dem Packaging werden die Dateien `packaging/windows/version_info.txt` und `packaging/windows/installer_metadata.iss` automatisch aus den Metadaten in `app/metadata.py` erzeugt.

### Installer bauen

```powershell
.\build_installer.ps1
```

Optional kann der EXE-Build übersprungen werden:

```powershell
.\build_installer.ps1 -SkipExeBuild
```

Der Installer wird als Per-User-Setup gebaut und installiert standardmässig nach `%LOCALAPPDATA%\Programs\Messerli Helper`. Die erzeugten Installer-Dateien landen unter `dist\installer\`.

### Lokaler Aktualisierungsweg

Diese Sonderversion prüft nicht bei GitHub nach Updates und lädt keine GitHub-Release-Artefakte. Der Toolbar-Button `Nach Updates suchen` ist deshalb deaktiviert; sein Tooltip verweist auf den lokalen Installer.

Aktualisierungen werden ausschliesslich lokal gebaut und mit dem erzeugten Per-User-Installer installiert:

1. Version zentral in `app/metadata.py` anpassen.
2. Tests und Smoke-Test ausführen.
3. `.\build_installer.ps1` ausführen.
4. Den erzeugten Installer aus `dist\installer\MesserliHelper-Setup-X.Y.Z.exe` intern und kontrolliert bereitstellen.

Der Installer aktualisiert die vorhandene Installation anhand derselben App-ID. Es gibt in dieser Variante keinen öffentlichen oder automatischen Updatekanal.

## Projektstruktur

```text
app/                  Anwendungscode für UI, Modelle, Services und Automation
tests/                Pytest-Testfälle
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
- `preferences.json` für lokale Einstellungen
- `sync\links.json` für atomar gespeicherte Zuordnungen zwischen lokalen Blöcken und verifizierten ZERF-Einträgen
- `sync\background_status.json` für Status und Wiederaufnahme freigegebener Hintergrundtage (ohne Zugangsdaten)
- `logs\messerli-helper.log` für Laufzeitprotokolle

## Grenzen und Hinweise

- Für die Webübertragung müssen die internen ZERF-Routen und der `SetZeit`-Vertrag der eingesetzten ZERF-Version entsprechen. Vertragsänderungen werden als Fehler angezeigt und nicht stillschweigend akzeptiert.
- Die Tastatur-Automation setzt weiterhin den manuellen Fokus auf das erste leere Messerli-Feld voraus.
- Der Hintergrundabgleich läuft nur bei gestarteter App. Ein Windows-Aufgabenplaner-Task oder ein Systemdienst wird nicht installiert.
- Der globale `ESC`-Abbruch verwendet `keyboard`; je nach Windows-Rechtekontext kann eine erhöhte Berechtigung hilfreich sein.
- Die Zeitleiste ist bewusst auf den Bereich 06:00 bis 18:00 ausgelegt.
- Build-Artefakte und lokale Cache-Dateien gehören nicht ins Repository und werden über die `.gitignore` ausgeschlossen.
