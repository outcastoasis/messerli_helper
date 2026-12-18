from __future__ import annotations

import json
from datetime import date, datetime

import pytest
from PySide6.QtWidgets import QApplication

from app.models.preferences import AppPreferences
from app.models.project_template import ProjectTemplate
from app.models.time_block import TimeBlock
from app.services.calendar_service import (
    CalendarAppointment,
    CalendarError,
    CalendarService,
    block_from_candidate,
    build_candidates,
    parse_calendar_payload,
)
from app.services.day_service import DayService
from app.services.pc_activity_service import PcActivityService, compute_pc_activity
from app.storage.json_store import JsonStorage
from app.ui.block_editor import BlockEditorDialog
from app.ui.main_window import MainWindow
from app.ui.settings_dialog import PAGE_VIEW, PAGES, SettingsDialog
from app.ui.timeline_widget import compute_overlap_columns
from app.utils.powershell import PowerShellError
from app.validation.validators import validate_blocks

DAY = "2026-11-12"


def appointment(start, end, subject="Termin", **kwargs) -> CalendarAppointment:
    return CalendarAppointment(
        entry_id=kwargs.pop("entry_id", f"id-{start}-{end}"),
        subject=subject,
        start=datetime.fromisoformat(f"{DAY}T{start}"),
        end=datetime.fromisoformat(f"{DAY}T{end}"),
        **kwargs,
    )


# ------------------------------------------------------------------- Kalender
def test_candidates_round_start_down_and_end_up() -> None:
    [candidate] = build_candidates(DAY, [appointment("08:10", "09:05")], [])
    assert (candidate.start_time, candidate.end_time) == ("08:00", "09:15")
    assert candidate.selected
    assert "gerundet" in candidate.note_text


def test_overlapping_appointments_are_all_kept_and_flagged() -> None:
    existing = [
        TimeBlock(date=DAY, start_time="08:00", end_time="09:00", project_number="1")
    ]
    candidates = build_candidates(
        DAY,
        [appointment("08:30", "09:30", "A"), appointment("08:45", "10:00", "B")],
        existing,
    )
    assert [c.title for c in candidates] == ["A", "B"]
    assert all(c.selected for c in candidates)
    assert "überschneidet bestehenden Eintrag" in candidates[0].note_text


def test_canceled_declined_free_long_and_private_rules() -> None:
    candidates = build_candidates(
        DAY,
        [
            appointment("07:30", "08:00", "Abgesagt", meeting_status=5),
            appointment("08:00", "09:00", "Abgelehnt", response_status=4),
            appointment("09:00", "10:00", "Frei", busy_status=0),
            appointment("08:00", "18:00", "Büro"),
            appointment("12:00", "13:00", "Arzt", sensitivity=2),
            appointment("00:00", "00:00", "Feiertag", all_day=True),
        ],
        [],
    )
    by_title = {c.title: c for c in candidates}
    assert not by_title["Abgesagt"].selected
    assert not by_title["Abgelehnt"].selected
    assert not by_title["Frei"].selected
    assert (
        not by_title["Büro"].selected
        and "länger als 4 Std." in by_title["Büro"].note_text
    )
    assert by_title["Privat"].selected
    assert "Feiertag" not in by_title  # ganztägig ausgeblendet (Standard)


def test_already_imported_appointment_is_not_selectable() -> None:
    item = appointment("10:00", "11:00", entry_id="abc|2026-11-12T10:00")
    existing = [
        TimeBlock(
            date=DAY, start_time="10:00", end_time="11:00", calendar_id=item.entry_id
        )
    ]
    [candidate] = build_candidates(DAY, [item], existing)
    assert not candidate.selectable and not candidate.selected


def test_block_from_candidate_has_title_as_comment_and_no_project() -> None:
    [candidate] = build_candidates(
        DAY, [appointment("10:00", "11:00", "Jourfix KKB")], []
    )
    block = block_from_candidate(DAY, candidate)
    assert block.comment == "Jourfix KKB"
    assert block.project_number == "" and block.cost_type_code == ""
    assert block.calendar_id
    issues = validate_blocks([block])
    assert [issue.code for issue in issues] == ["assignment_required"]
    assert (
        issues[0].message
        == "10:00–11:00 «Jourfix KKB»: Projekt und Kostenart zuweisen."
    )
    assert TimeBlock.from_dict(block.to_dict()).calendar_id == block.calendar_id


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"ok": False, "error": "no_outlook"}, "klassische Outlook"),
        ({"ok": False, "error": "no_profile"}, "kein Profil"),
        (
            {"ok": False, "error": "mailbox_not_found", "stores": ["a@b.ch"]},
            "Verfügbar: a@b.ch",
        ),
        ({"ok": False, "error": "read_failed", "detail": "Zugriff"}, "Zugriff"),
    ],
)
def test_calendar_errors_are_explained(payload, expected) -> None:
    with pytest.raises(CalendarError, match=expected):
        parse_calendar_payload(DAY, json.dumps(payload), "x@y.ch")


def test_calendar_timeout_names_open_outlook_dialog() -> None:
    def runner(script, timeout):
        raise PowerShellError("timeout")

    with pytest.raises(CalendarError, match="Outlook antwortet nicht"):
        CalendarService(runner).load_day(DAY)


def test_calendar_payload_is_parsed() -> None:
    raw = json.dumps(
        {
            "ok": True,
            "mailbox": "max@firma.ch",
            "stores": ["max@firma.ch"],
            "items": {
                "id": "x|1",
                "subject": "Jourfix",
                "start": f"{DAY}T07:30",
                "end": f"{DAY}T08:00",
                "all_day": False,
                "busy": 2,
                "meeting": 1,
                "response": 1,
                "sensitivity": 0,
            },
        }
    )
    result = parse_calendar_payload(DAY, raw)
    assert result.mailbox == "max@firma.ch"
    assert [item.subject for item in result.appointments] == ["Jourfix"]


# ------------------------------------------------------------------ PC-Zeiten
def test_pc_activity_ignores_logoff_before_first_logon() -> None:
    activity = compute_pc_activity(
        DAY,
        [
            ("02:49", "off"),
            ("08:31", "on"),
            ("13:22", "off"),
            ("13:23", "on"),
            ("18:39", "off"),
        ],
        is_today=False,
    )
    assert (activity.first_on, activity.last_off) == ("08:31", "18:39")
    assert activity.summary() == "PC: 08:31 – 18:39"


def test_pc_activity_today_still_running() -> None:
    activity = compute_pc_activity(
        DAY, [("08:05", "on"), ("12:00", "off"), ("12:30", "on")], is_today=True
    )
    assert activity.last_off is None and activity.still_running
    assert activity.summary() == "PC: ab 08:05 (läuft)"


def test_pc_activity_service_caches_past_days(tmp_path) -> None:
    calls = []

    def runner(script, timeout):
        calls.append(script)
        return json.dumps(
            [
                {"t": "07:40", "p": "Microsoft-Windows-Winlogon", "i": 7001},
                {"t": "03:00", "p": "Microsoft-Windows-Kernel-General", "i": 13},
                {"t": "17:10", "p": "Microsoft-Windows-Kernel-Power", "i": 42},
                {"t": "08:00", "p": "googledrivefs", "i": 1},
            ]
        )

    service = PcActivityService(tmp_path, runner, today=lambda: date(2026, 11, 13))
    first = service.load(DAY)
    second = service.load(DAY)
    assert (first.first_on, first.last_off) == ("07:40", "17:10")
    assert second == first
    assert len(calls) == 1
    assert service.load("2026-12-01").has_data is False  # Zukunft wird nicht gelesen


# -------------------------------------------------------- Zeitleiste-Spalten
def test_overlapping_blocks_get_side_by_side_columns() -> None:
    blocks = [
        TimeBlock(id="a", date=DAY, start_time="08:00", end_time="10:00"),
        TimeBlock(id="b", date=DAY, start_time="09:00", end_time="11:00"),
        TimeBlock(id="c", date=DAY, start_time="10:00", end_time="12:00"),
        TimeBlock(id="d", date=DAY, start_time="13:00", end_time="14:00"),
    ]
    columns = compute_overlap_columns(blocks)
    assert columns["a"] == (0, 2)
    assert columns["b"] == (1, 2)
    assert columns["c"] == (0, 2)  # wiederverwendet Spalte von a
    assert columns["d"] == (0, 1)


# ------------------------------------------- Bemerkung bleibt beim Zuweisen
def test_assigning_project_keeps_existing_comment() -> None:
    QApplication.instance() or QApplication([])
    template = ProjectTemplate(
        id="t",
        project_number="26381.002",
        display_name="KKB",
        default_remark="Projektleitung",
    )
    block = TimeBlock(
        date=DAY, start_time="10:00", end_time="11:00", comment="Jourfix KKB"
    )
    dialog = BlockEditorDialog(block, [template], AppPreferences(), is_new=False)

    dialog._apply_template_by_id("t")
    result = dialog._build_block()

    assert result.project_number == "26381.002"
    assert result.cost_type_code == "30.02"
    assert result.comment == "Jourfix KKB"


# ------------------------------------------------------------ Einstellungen
def test_settings_pages_and_view_options_hide_tiles(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    storage = JsonStorage(tmp_path)
    window = MainWindow(DayService(storage))
    dialog = SettingsDialog(
        window.preferences,
        window.credential_service,
        tmp_path,
        window,
        start_page=PAGE_VIEW,
    )
    assert [
        dialog.navigation.item(i).text() for i in range(dialog.navigation.count())
    ] == list(PAGES)
    assert dialog.pages.currentIndex() == PAGES.index(PAGE_VIEW)

    dialog.show_web_tile_checkbox.setChecked(False)
    dialog.show_calendar_button_checkbox.setChecked(False)
    dialog.show_pc_markers_checkbox.setChecked(False)
    dialog.accept()
    window._apply_view_settings()

    assert window.web_group.isHidden()
    assert window.calendar_button.isHidden()
    assert window.pc_activity_label.isHidden()
    window.close()


# ------------------------------------------------------- Änderungsverlauf
def test_changelog_top_entry_matches_app_version() -> None:
    from app import __version__
    from app.changelog import CHANGELOG, changelog_html

    assert CHANGELOG[0].version == __version__
    assert f"Version {__version__}" in changelog_html()


def test_about_page_shows_changelog(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    dialog = SettingsDialog(AppPreferences(), None, tmp_path)
    assert "In Webapp überschreiben" in dialog.changelog_view.toPlainText()
    assert "Version 1.0.6" in dialog.changelog_view.toPlainText()
