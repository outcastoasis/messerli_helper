"""Termine eines Tages aus dem klassischen Outlook lesen und als Blöcke vorschlagen.

Gelesen werden nur Betreff, Zeiten und Status (keine Texte, Teilnehmer oder
Anhänge). Das neue Outlook bietet keine lokale Schnittstelle; dafür wird das
klassische Outlook benötigt.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from app.constants import BLOCK_TYPE_WORK, SLOT_MINUTES
from app.models.time_block import TimeBlock
from app.utils.powershell import PowerShellError, run_powershell

logger = logging.getLogger(__name__)

# Outlook-Konstanten
BUSY_FREE = 0
BUSY_TENTATIVE = 1
RESPONSE_DECLINED = 4
MEETING_CANCELED = {5, 7}
SENSITIVITY_PRIVATE = 2
LONG_APPOINTMENT_MINUTES = 4 * 60


class CalendarError(RuntimeError):
    """Verständliche Meldung, warum der Kalender nicht gelesen werden konnte."""


@dataclass(frozen=True, slots=True)
class CalendarAppointment:
    entry_id: str
    subject: str
    start: datetime
    end: datetime
    all_day: bool = False
    busy_status: int = 2
    meeting_status: int = 0
    response_status: int = 0
    sensitivity: int = 0


@dataclass(frozen=True, slots=True)
class CalendarDay:
    day: str
    mailbox: str
    appointments: tuple[CalendarAppointment, ...] = ()
    mailboxes: tuple[str, ...] = ()


@dataclass(slots=True)
class CalendarCandidate:
    appointment: CalendarAppointment
    start_time: str
    end_time: str
    title: str
    selectable: bool = True
    selected: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def note_text(self) -> str:
        return " · ".join(self.notes)


_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
function Out($obj) { ConvertTo-Json -InputObject $obj -Depth 5 -Compress; exit 0 }
try { $outlook = New-Object -ComObject Outlook.Application }
catch { Out @{ ok = $false; error = 'no_outlook'; detail = $_.Exception.Message } }
try {
    $ns = $outlook.GetNamespace('MAPI')
    $stores = @($ns.Stores | ForEach-Object { [string]$_.DisplayName })
} catch { Out @{ ok = $false; error = 'no_profile'; detail = $_.Exception.Message } }
$mailbox = '__MAILBOX__'
try {
    if ($mailbox) {
        $store = $ns.Stores | Where-Object { $_.DisplayName -eq $mailbox } | Select-Object -First 1
        if (-not $store) { Out @{ ok = $false; error = 'mailbox_not_found'; stores = $stores } }
        $calendar = $store.GetDefaultFolder(9)
    } else {
        $calendar = $ns.GetDefaultFolder(9)
        try { $mailbox = [string]$calendar.Store.DisplayName } catch { $mailbox = '' }
    }
    $day = [datetime]::ParseExact('__DAY__', 'yyyy-MM-dd', $null)
    $next = $day.AddDays(1)
    $items = $calendar.Items
    $items.Sort('[Start]')
    $items.IncludeRecurrences = $true
    $filter = "[Start] < '" + $next.ToString('g') + "' AND [End] > '" + $day.ToString('g') + "'"
    $found = $items.Restrict($filter)
    $result = @()
    $item = $found.GetFirst()
    $guard = 0
    while ($null -ne $item -and $guard -lt 300) {
        if ($item.Start -lt $next -and $item.End -gt $day) {
            $id = ''
            try { $id = [string]$item.GlobalAppointmentID } catch {}
            if (-not $id) { $id = [string]$item.EntryID }
            $response = 0
            try { $response = [int]$item.ResponseStatus } catch {}
            $result += [pscustomobject]@{
                id = $id + '|' + $item.Start.ToString('yyyy-MM-ddTHH:mm')
                subject = [string]$item.Subject
                start = $item.Start.ToString('yyyy-MM-ddTHH:mm')
                end = $item.End.ToString('yyyy-MM-ddTHH:mm')
                all_day = [bool]$item.AllDayEvent
                busy = [int]$item.BusyStatus
                meeting = [int]$item.MeetingStatus
                response = $response
                sensitivity = [int]$item.Sensitivity
            }
        }
        $guard++
        $item = $found.GetNext()
    }
    Out @{ ok = $true; mailbox = $mailbox; stores = $stores; items = @($result) }
} catch { Out @{ ok = $false; error = 'read_failed'; detail = $_.Exception.Message; stores = $stores } }
"""

ERROR_MESSAGES = {
    "no_outlook": (
        "Outlook (klassisch) ist nicht installiert oder lässt sich nicht starten. "
        "Das neue Outlook bietet keine Schnittstelle zum Auslesen des Kalenders – "
        "bitte das klassische Outlook installieren bzw. einmal starten und einrichten."
    ),
    "no_profile": (
        "In Outlook ist kein Profil bzw. Postfach eingerichtet. Bitte Outlook einmal "
        "starten und das Konto einrichten."
    ),
    "timeout": (
        "Outlook antwortet nicht. Möglicherweise ist in Outlook ein Fenster offen "
        "(z.B. Anmeldung, Kennwortabfrage oder Sicherheitshinweis). Outlook öffnen, "
        "prüfen und erneut versuchen."
    ),
}


def _parse(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%dT%H:%M")


def parse_calendar_payload(day: str, raw: str, mailbox: str = "") -> CalendarDay:
    try:
        payload = json.loads(raw) if raw else None
    except ValueError as exc:
        raise CalendarError(
            "Outlook lieferte eine unerwartete Antwort. Bitte erneut versuchen."
        ) from exc
    if not isinstance(payload, dict):
        raise CalendarError("Outlook lieferte keine Antwort. Bitte erneut versuchen.")
    stores = tuple(str(item) for item in (payload.get("stores") or []) if item)
    if not payload.get("ok"):
        code = str(payload.get("error") or "")
        if code == "mailbox_not_found":
            available = ", ".join(stores) or "keine"
            raise CalendarError(
                f"Das Postfach „{mailbox}“ wurde in Outlook nicht gefunden. Verfügbar: "
                f"{available}. Unter Einstellungen → Kalender anpassen."
            )
        message = ERROR_MESSAGES.get(code)
        if message is None:
            detail = str(payload.get("detail") or "").strip()
            message = "Der Outlook-Kalender konnte nicht gelesen werden" + (
                f": {detail}" if detail else "."
            )
        raise CalendarError(message)
    items = payload.get("items") or []
    if isinstance(items, dict):
        items = [items]
    appointments = []
    for item in items:
        try:
            appointments.append(
                CalendarAppointment(
                    entry_id=str(item.get("id") or ""),
                    subject=str(item.get("subject") or "").strip(),
                    start=_parse(str(item["start"])),
                    end=_parse(str(item["end"])),
                    all_day=bool(item.get("all_day")),
                    busy_status=int(item.get("busy", 2) or 0),
                    meeting_status=int(item.get("meeting", 0) or 0),
                    response_status=int(item.get("response", 0) or 0),
                    sensitivity=int(item.get("sensitivity", 0) or 0),
                )
            )
        except (KeyError, TypeError, ValueError):
            logger.warning("Skipped unreadable calendar item")
    appointments.sort(key=lambda item: (item.start, item.end, item.subject))
    return CalendarDay(day, str(payload.get("mailbox") or mailbox), tuple(appointments), stores)


class CalendarService:
    def __init__(self, runner: Callable[[str, float], str] = run_powershell) -> None:
        self.runner = runner

    def load_day(self, day: str, mailbox: str = "") -> CalendarDay:
        date.fromisoformat(day)
        script = _SCRIPT.replace("__DAY__", day).replace(
            "__MAILBOX__", mailbox.replace("'", "''")
        )
        try:
            raw = self.runner(script, 60.0)
        except PowerShellError as exc:
            if str(exc) == "timeout":
                raise CalendarError(ERROR_MESSAGES["timeout"]) from exc
            raise CalendarError(f"Outlook konnte nicht abgefragt werden: {exc}") from exc
        return parse_calendar_payload(day, raw, mailbox)


def _floor_slot(minutes: int) -> int:
    return minutes - minutes % SLOT_MINUTES


def _ceil_slot(minutes: int) -> int:
    return minutes if minutes % SLOT_MINUTES == 0 else minutes + SLOT_MINUTES - minutes % SLOT_MINUTES


def _time_text(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def build_candidates(
    day: str,
    appointments: tuple[CalendarAppointment, ...] | list[CalendarAppointment],
    existing_blocks: list[TimeBlock],
    *,
    include_all_day: bool = False,
    include_free: bool = False,
    hide_private_titles: bool = True,
) -> list[CalendarCandidate]:
    """Termine auf das Viertelstundenraster bringen und vorauswählen.

    Beginn wird abgerundet, Ende aufgerundet. Überschneidungen mit bestehenden
    Blöcken werden angezeigt, aber nicht verhindert.
    """
    day_start = datetime.fromisoformat(day)
    day_end = day_start + timedelta(days=1)
    imported = {block.calendar_id for block in existing_blocks if block.calendar_id}
    candidates: list[CalendarCandidate] = []
    for item in appointments:
        if item.all_day and not include_all_day:
            continue
        start = max(item.start, day_start)
        end = min(item.end, day_end)
        start_minutes = _floor_slot(int((start - day_start).total_seconds() // 60))
        end_minutes = _ceil_slot(int((end - day_start).total_seconds() // 60))
        end_minutes = min(max(end_minutes, start_minutes + SLOT_MINUTES), 24 * 60)
        start_minutes = min(start_minutes, end_minutes - SLOT_MINUTES)
        title = item.subject or "(ohne Titel)"
        if item.sensitivity == SENSITIVITY_PRIVATE and hide_private_titles:
            title = "Privat"
        candidate = CalendarCandidate(
            item, _time_text(start_minutes), _time_text(end_minutes), title
        )
        if item.start.strftime("%H:%M") != candidate.start_time or (
            item.end < day_end and item.end.strftime("%H:%M") != candidate.end_time
        ):
            candidate.notes.append(
                f"gerundet (Original {item.start:%H:%M}–{item.end:%H:%M})"
            )
        if item.all_day:
            candidate.selected = False
            candidate.notes.append("ganztägig")
        if item.entry_id and item.entry_id in imported:
            candidate.selectable = False
            candidate.selected = False
            candidate.notes.insert(0, "bereits übernommen")
        if item.meeting_status in MEETING_CANCELED:
            candidate.selected = False
            candidate.notes.append("abgesagt")
        if item.response_status == RESPONSE_DECLINED:
            candidate.selected = False
            candidate.notes.append("abgelehnt")
        if item.busy_status == BUSY_FREE:
            candidate.selected = candidate.selected and include_free
            candidate.notes.append("als frei markiert")
        elif item.busy_status == BUSY_TENTATIVE:
            candidate.notes.append("mit Vorbehalt")
        if item.sensitivity == SENSITIVITY_PRIVATE:
            candidate.notes.append("privat")
        if not item.all_day and end_minutes - start_minutes > LONG_APPOINTMENT_MINUTES:
            # Lange Blocker (z.B. "Büro", "Homeoffice") nicht vorauswählen.
            candidate.selected = False
            candidate.notes.append("länger als 4 Std.")
        if any(
            block.start_minutes < end_minutes and start_minutes < block.end_minutes
            for block in existing_blocks
        ):
            candidate.notes.append("überschneidet bestehenden Eintrag")
        candidates.append(candidate)
    return candidates


def block_from_candidate(day: str, candidate: CalendarCandidate) -> TimeBlock:
    """Arbeitsblock ohne Projekt und Kostenart; der Termintitel ist die Bemerkung."""
    return TimeBlock(
        date=day,
        start_time=candidate.start_time,
        end_time=candidate.end_time,
        block_type=BLOCK_TYPE_WORK,
        project_number="",
        cost_type_code="",
        comment=candidate.title,
        calendar_id=candidate.appointment.entry_id,
    )
