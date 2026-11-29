# Implementierungsbericht ZERF-WebAPI

Stand: 8. September 2026

## Ergebnis

Die lokale Implementierung des Umsetzungskonzepts wurde im Branch
`feature/zerf-webapi-sync` vorgenommen. Alle Änderungen liegen uncommittet im
Arbeitsverzeichnis. Es wurden weder Commits noch Pushes oder Pull Requests
erstellt. Die produktive ZERF-Installation wurde nicht verändert.

Der produktive Abnahmeschritt wurde an der vorgeschriebenen Sicherheitsgrenze
abgebrochen: Es gab keine produktive Anmeldung und keinen echten `SetZeit`-
Aufruf. Vor einem solchen Aufruf sind eine authentifizierte Lesevorschau, ein
vollständig bestimmter Testeintrag und die ausdrückliche Freigabe des Benutzers
erforderlich.

## Umgesetzte Architektur

- WebAPI-Transport, Ursprungsschutz, Zertifikatsprüfung, Anmeldung und
  Datenabbildung liegen getrennt unter `app/integrations/messerli_web`.
- Synchronisationsplanung und -ausführung liegen in
  `app/services/sync_service.py`.
- Die dauerhafte Zuordnung lokaler Blöcke zu ZERF-Einträgen liegt in
  `app/services/sync_state_service.py` und wird atomar unter dem lokalen
  Anwendungsdatenordner gespeichert.
- Kennwörter werden ausschließlich über den Windows Credential Manager
  verarbeitet. Einstellungen und Protokolle enthalten keine Kennwörter,
  Cookies oder Anti-Forgery-Tokens.
- Der bestehende Tastaturweg bleibt unverändert als auswählbarer Fallback
  erhalten.
- Kostenart und Bemerkung sind getrennte Felder. Alte JSON-Daten werden beim
  Laden rückwärtskompatibel interpretiert.

## Sicherheits- und Synchronisationsregeln

- Strikte TLS-Prüfung ist der Standard.
- Der Fingerabdruckmodus prüft exakt SHA-256 und ist auf den konfigurierten,
  freigegebenen HTTPS-Ursprung beschränkt. Es wird kein ungebundenes
  `verify=False` verwendet.
- Hostübergreifende Weiterleitungen werden abgelehnt.
- Interne Kostenartschlüssel werden anhand des sichtbaren, vom Server
  gelieferten Codes aufgelöst und nicht fest programmiert.
- Planung erkennt exakte Treffer, Mittagspausen, Überlappungen, Sperren und
  Revisionen. Unklare Fälle werden als Konflikt angezeigt.
- Schreibvorgänge setzen eine unveränderte Vorschau voraus. Nach jedem Schreiben
  wird der Tag erneut gelesen und verifiziert.
- Bei unklarer Serverantwort wird vor einem erneuten Schreibversuch gelesen, um
  Duplikate zu verhindern.
- Die selektive Löschung erfordert eine standardmässig leere Einzelauswahl und
  eine zweite, vollständige Bestätigung. Die eigenständige Tageslösch-Aktion
  wurde nach dem Sicherheitsreview entfernt. Die Auswahlhilfe im sichtbaren
  Dialog bleibt erhalten. Gesperrte, schreibgeschützte oder wegen fehlender
  Schutzfelder nicht prüfbare Einträge sind nie auswählbar.
- Vor jedem `DeleteZeit` wird `GetZeit/{recid}` erneut gelesen und Recid,
  Revision, Datum, Status, Sperre und `ReadOnlyMessage` werden mit der Vorschau
  verglichen. Nach jedem Versuch wird der Tag erneut gelesen; unklare Antworten
  werden niemals blind wiederholt.
- Nach einem Löschlauf wird der vollständige Tag nochmals geladen und der
  Synchronisationsplan neu aufgebaut. Während des POST- und Prüfablaufs kann
  die Anwendung nicht geschlossen werden.

## Lokale Prüfung

- Ausgangszustand: 66 vorhandene Tests bestanden.
- Historischer Stand vor dem Sicherheitsreview: 138 Tests bestanden.
- Abhängigkeiten: keine defekten oder unaufgelösten Abhängigkeiten.
- Diff-Prüfung: keine Leerraum- oder Patchfehler; lediglich normale Hinweise zu
  LF/CRLF unter Windows.
- Paketierung: PyInstaller-Build erfolgreich.
- Paket-Smoke-Test: Prozessende mit Exitcode 0.
- Installer: nicht erzeugt, weil Inno Setup (`ISCC.exe`) in der lokalen
  Entwicklungsumgebung nicht vorhanden ist.

## Verbleibende Grenzen

Nachbesserung des Sicherheitsreviews vom 9. September 2026:

- Alle sieben Review-Befunde wurden gezielt behoben: vollständige Löschschutzfelder,
  erneute Überschneidungsprüfung vor SetZeit, Nachlesen unklarer Schreibantworten,
  kein allgemeiner Kostenarten-Fallback für Aufträge, Vergleich des gesamten
  Tagesbestands nach DeleteZeit, Ablehnung doppelter Vorschau-Recids und Entfernung
  der eigenständigen Tageslöschung. Unbestätigte Schreibausgänge stoppen Folgeschritte.
- Die vollständige Testsuite besteht mit **185 Tests**. Alle sieben lokalen
  Review-Simulationen bestehen mit ausdrücklich blockiertem Netzwerkzugriff.
- Abhängigkeitsprüfung und Diff-Prüfung sind erfolgreich. Die bestehenden
  EXE-Pakete wurden bei dieser Nachbesserung nicht neu gebaut.
- Keine produktiven ZERF-Aufrufe, keine Änderungen an Messerli-Programmdateien
  und keine Commits oder GitHub-Änderungen wurden ausgeführt.

- Die konkrete produktive Antwortstruktur und das endgültige `SetZeit`-Payload
  können erst durch den freigegebenen Einzeltest gegen ZERF abschließend
  bestätigt werden.
- Der Hintergrundbetrieb wurde bewusst nicht aktiviert. Laut Konzept darf er
  erst nach zuverlässiger manueller Vorschau und manueller Übertragung folgen.
- Ein produktiver Test darf nur nach erfolgreicher Lesevorschau und expliziter
  Freigabe genau des angezeigten Eintrags stattfinden.
- Der `DeleteZeit`-Vertrag wurde aus dem produktiv ausgelieferten JavaScript
  ausschliesslich lesend als `POST /Zeit/DeleteZeit/{recid}` mit dem Feld
  `Datum` bestätigt. Ein echter produktiver Löschaufruf wurde in Phase C
  ausdrücklich nicht ausgeführt.
