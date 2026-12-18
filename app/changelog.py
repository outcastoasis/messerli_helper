"""Änderungsverlauf, angezeigt unter Einstellungen → About.

Neue Einträge oben anfügen. Die oberste Version muss der App-Version in
app/metadata.py entsprechen (wird von einem Test geprüft).
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ChangelogEntry:
    version: str
    date: str
    changes: tuple[str, ...]


CHANGELOG: tuple[ChangelogEntry, ...] = (
    ChangelogEntry(
        "1.3.1",
        "18.12.2026",
        (
            "Automatische GitHub-Updates für öffentliche Releases aktiviert.",
        ),
    ),
    ChangelogEntry(
        "1.3.0",
        "13.11.2026",
        (
            "«In Webapp überschreiben»: gleicht ZERF für den angezeigten Tag genau an "
            "den Helper an (anlegen, überschreiben, löschen; gesperrte Einträge bleiben), "
            "mit Vorschau, Sicherung und Nachprüfung.",
            "Mittagsspesen auch über die Webapp: «Inkl. Mittagspesen» legt die Spese "
            "(52 Mittagessen, Ansatz aus ZERF) auf dem Projekt der längsten Fahrt an.",
            "ZERF-Projektliste: alle buchbaren Aufträge werden geladen, lokal gespeichert "
            "und sofort nach Nummer, Bezeichnung oder Kunde gefiltert.",
            "Projektvorlagen verwalten (Stift-Symbol): Vorlagen ein-/ausblenden (Auge), "
            "bearbeiten und Projekte aus der ZERF-Webapp suchen und übernehmen.",
            "Kalendereinträge anlegen: Outlook-Termine des Tages als Einträge ohne "
            "Projekt übernehmen (Titel = Bemerkung).",
            "Marker «PC an / PC aus» in der Tagesplanung und in der Zeitbilanz.",
            "Überlappende Einträge werden nebeneinander dargestellt.",
            "Einstellungen (Zahnrad) mit About, Webapp-ZERF, Ansicht und Kalender.",
            "Webadresse der ZERF-Webapp und Zertifikats-Fingerabdruck konfigurierbar.",
            "Verständliche Fehlermeldungen der Webapp mit möglicher Ursache "
            "(z.B. alle Lizenzen besetzt, nicht erreichbar).",
            "Neue Kachelaufteilung: Mittagsspesen, Messerli Web, Windows Eingabe; "
            "Ladebalken bei Webapp-Vorgängen.",
            "Entfernt: ZERF-Tag prüfen, einzelne ZERF-Einträge löschen und der "
            "Hintergrundbetrieb.",
        ),
    ),
    ChangelogEntry(
        "1.2.0",
        "09.09.2026",
        (
            "Anbindung an die ZERF-Webapp: Verbindung konfigurieren, Passwort im "
            "Windows Credential Manager, Vorschau und Übertragung lokaler Einträge.",
            "Kostenart und Bemerkung werden getrennt gespeichert (ältere Daten bleiben lesbar).",
        ),
    ),
    ChangelogEntry(
        "1.0.6",
        "07.08.2026",
        (
            "Mittagsspesen: ab 30 Min. Fahrt ein Hinweis, ab 45 Min. automatisch angehakt.",
            "Button «Heute» ist ausgegraut, wenn der heutige Tag angezeigt wird.",
        ),
    ),
    ChangelogEntry(
        "1.0.5",
        "06.08.2026",
        (
            "Oberfläche überarbeitet: mehr horizontal als vertikal, bessere Darstellung "
            "auf kleinen Bildschirmen.",
        ),
    ),
    ChangelogEntry(
        "1.0.4",
        "11.05.2026",
        (
            "Automatisches Auffüllen bei negativer Arbeitszeit-Differenz.",
            "Meldung, wenn die Stunden nicht dem Soll entsprechen.",
            "Bei Fensterwechsel startet die Eingabe automatisch.",
            "Umlaute in «10 Allgemein» korrigiert; Anleitung inkl. Validierung, "
            "Lücken werden beachtet.",
        ),
    ),
    ChangelogEntry(
        "1.0.3",
        "27.04.2026",
        (
            "Neuer Button für «10 Allgemein» mit individueller Bemerkung.",
            "Mittagsspesen können eingetragen werden.",
        ),
    ),
    ChangelogEntry(
        "1.0.1",
        "24.04.2026",
        (
            "Tageseinträge kopieren und einfügen.",
            "Kalenderansicht angepasst, Pfeile für den Datumswechsel.",
        ),
    ),
    ChangelogEntry(
        "1.0.0",
        "22.04.2026",
        (
            "Einträge mit der Entf-Taste löschen.",
            "Kleinere Darstellungsverbesserungen beim Bearbeiten und bei kurzen Einträgen.",
        ),
    ),
    ChangelogEntry(
        "0.2.x",
        "22.04.2026",
        (
            "Ladebildschirm und Einführung beim ersten Start.",
            "Zeitleiste über den ganzen Tag, Farbzuordnung für Projekte, doppelte "
            "Projektnummern werden abgelehnt.",
        ),
    ),
)


def changelog_html() -> str:
    parts = []
    for entry in CHANGELOG:
        items = "".join(f"<li>{change}</li>" for change in entry.changes)
        parts.append(
            f"<p style='margin:10px 0 2px 0'><b>Version {entry.version}</b>"
            f" <span style='color:#64748B'>· {entry.date}</span></p>"
            f"<ul style='margin-top:0'>{items}</ul>"
        )
    return "".join(parts)
