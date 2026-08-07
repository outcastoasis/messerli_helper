from PySide6.QtCore import QDate, QPoint, Qt
from PySide6.QtWidgets import QApplication

from app.constants import (
    BLOCK_TYPE_BREAK,
    BLOCK_TYPE_COMPENSATION,
    BLOCK_TYPE_WORK,
    GENERAL_WORK_REMARK,
)
from app.models.preferences import AppPreferences
from app.models.project_template import ProjectTemplate
from app.models.time_block import TimeBlock
from app.services.day_service import DayService
from app.storage.json_store import JsonStorage
from app.ui.block_editor import BlockEditorDialog
from app.ui.main_window import MainWindow
from app.ui.responsive import target_window_height
from app.ui.timeline_widget import DayTimelineWidget


def test_block_editor_height_adapts_to_available_display() -> None:
    assert target_window_height(740, 360, 1080) == 740
    assert target_window_height(740, 360, 720) == 684
    assert target_window_height(500, 360, 720) == 500
    assert target_window_height(740, 360, 480) == 448


def test_fill_target_instructions_describe_automatic_and_manual_start() -> None:
    instructions = MainWindow._fill_target_instructions()

    assert "startet das Ausfüllen automatisch" in instructions
    assert "Countdown" in instructions
    assert "Manuell starten" in instructions
    assert "ESC bricht den Vorgang ab" in instructions
    assert len(instructions) < 250


def test_today_button_is_disabled_only_for_current_date(tmp_path) -> None:
    QApplication.instance() or QApplication([])
    window = MainWindow(DayService(JsonStorage(tmp_path)))

    assert not window.today_button.isEnabled()

    window.date_edit.setDate(QDate.currentDate().addDays(-1))
    assert window.today_button.isEnabled()

    window.date_edit.setDate(QDate.currentDate())
    assert not window.today_button.isEnabled()
    window.close()


def test_main_window_switches_splitter_orientation_for_narrow_windows(tmp_path) -> None:
    app = QApplication.instance() or QApplication([])
    window = MainWindow(DayService(JsonStorage(tmp_path)))

    screen = window.screen() or QApplication.primaryScreen()
    available = screen.availableGeometry() if screen is not None else None
    if available is not None:
        assert window.height() == target_window_height(
            920, window.minimumHeight(), available.height()
        )
        assert window.width() <= available.width() - 48

    window.resize(700, 650)
    window.show()
    app.processEvents()
    window._update_responsive_layout()
    assert window.main_splitter.orientation() == Qt.Vertical
    assert window._toolbar_layout_mode == "medium"
    assert window.timeline_scroll.verticalScrollBar().maximum() > 0
    assert window.sidebar_scroll.verticalScrollBar().maximum() > 0

    window.resize(500, 650)
    window._update_responsive_layout()
    assert window._toolbar_layout_mode == "narrow"

    window.resize(800, 800)
    window._update_responsive_layout()
    assert window.main_splitter.orientation() == Qt.Horizontal
    assert window.main_splitter.sizes()[0] < window.main_splitter.sizes()[1]

    window.resize(722, 800)
    app.processEvents()
    assert window.main_splitter.orientation() == Qt.Horizontal
    assert window.timeline_scroll.horizontalScrollBar().maximum() == 0

    window.resize(920, 800)
    window._update_responsive_layout()
    assert window._toolbar_layout_mode == "wide"
    assert window.main_splitter.sizes()[1] <= window.SIDEBAR_PREFERRED_WIDTH
    assert window.validation_summary_label.isVisible()
    assert not window.validation_list.isVisible()
    assert window.timeline_title.text() == "Tagesplanung"
    assert window.productive_time_label.geometry().top() == (
        window.productive_target_label.geometry().top()
    )

    window.blocks = [
        TimeBlock(
            date=window.current_date,
            start_time="08:00",
            end_time="09:00",
            project_number="25344",
            remark="Admin",
        ),
        TimeBlock(
            date=window.current_date,
            start_time="08:30",
            end_time="09:30",
            project_number="27050",
            remark="Admin",
        ),
    ]
    window._refresh_lists()
    assert window.validation_list.isVisible()
    assert not window.validation_summary_label.isVisible()
    assert window.validation_list.height() <= 106
    assert app is not None
    window.close()


def test_timeline_grid_uses_available_width() -> None:
    app = QApplication.instance() or QApplication([])
    timeline = DayTimelineWidget()

    timeline.resize(640, timeline.height())

    assert timeline._grid_width() == 640 - timeline.left_gutter - timeline.right_padding
    assert timeline.minimumSizeHint().width() <= 300
    assert app is not None


def test_block_editor_can_shrink_and_scroll_on_small_displays() -> None:
    app = QApplication.instance() or QApplication([])
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="08:00",
            end_time="09:00",
            project_number="25344",
            remark="Admin",
        ),
        [],
        AppPreferences(),
        is_new=True,
    )

    dialog.resize(392, 500)
    dialog.show()
    app.processEvents()

    assert dialog.height() == 500
    assert dialog.content_scroll.widgetResizable()
    assert dialog.content_widget.minimumSizeHint().height() > dialog.height()
    assert dialog.content_scroll.verticalScrollBar().maximum() > 0
    assert not dialog.content_scroll.isAncestorOf(dialog.footer_widget)
    assert dialog.footer_widget.geometry().bottom() <= dialog.rect().bottom()
    assert dialog.cancel_button.isVisible()
    assert dialog.save_button.isVisible()
    assert app is not None
    dialog.close()


def test_block_editor_caps_long_project_controls() -> None:
    app = QApplication.instance() or QApplication([])
    long_project_number = "351315135121321531351315135121321531"
    template = ProjectTemplate(
        project_number=long_project_number,
        display_name="Sehr lange Projektbezeichnung mit zusätzlicher Überlänge",
        default_remark="Admin",
        is_favorite=True,
    )
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="17:00",
            end_time="17:30",
            project_number=long_project_number,
            remark="Admin",
        ),
        [template],
        AppPreferences(),
        is_new=True,
    )
    dialog.show()
    app.processEvents()

    favorite_button = next(iter(dialog._favorite_project_buttons.values()))
    assert dialog.width() <= 720
    assert dialog._details_layout_mode == "horizontal"
    assert favorite_button.width() <= 140
    assert favorite_button.isChecked()
    assert favorite_button.width() >= (
        favorite_button.fontMetrics().horizontalAdvance(favorite_button.text()) + 30
    )
    assert (
        favorite_button.geometry().right()
        <= dialog.favorite_projects_widget.rect().right()
    )
    assert dialog.save_button.isVisible()
    assert app is not None
    dialog.close()


def test_block_type_changes_preserve_horizontal_dialog_layout() -> None:
    app = QApplication.instance() or QApplication([])
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="08:00",
            end_time="09:00",
            project_number="25344",
            remark="Admin",
        ),
        [],
        AppPreferences(),
        is_new=True,
    )
    dialog.show()
    app.processEvents()
    initial_size = dialog.size()
    type_top = dialog.type_selector_widget.mapTo(dialog, QPoint()).y()
    initial_project_text = dialog.project_combo.currentText()

    compact_heights: list[int] = []
    for block_type in (BLOCK_TYPE_BREAK, BLOCK_TYPE_COMPENSATION):
        dialog._set_block_type(block_type)
        app.processEvents()
        assert dialog.width() == initial_size.width()
        assert dialog.height() < initial_size.height()
        assert dialog._details_layout_mode == "horizontal"
        assert dialog.type_selector_widget.mapTo(dialog, QPoint()).y() == type_top
        assert dialog.time_section_widget.isVisible()
        compact_heights.append(dialog.height())

    dialog._set_block_type(BLOCK_TYPE_WORK)
    app.processEvents()

    assert dialog.width() == initial_size.width()
    assert abs(dialog.height() - initial_size.height()) <= 8
    assert dialog.content_scroll.verticalScrollBar().maximum() == 0
    assert dialog.project_section_widget.isVisible()
    assert dialog.project_combo.currentText() == initial_project_text
    assert dialog._remark_buttons["Admin"].isChecked()
    assert dialog.save_button.isVisible()
    assert all(height < initial_size.height() for height in compact_heights)
    assert app is not None
    dialog.close()


def test_work_form_places_project_and_time_above_grouped_remarks() -> None:
    app = QApplication.instance() or QApplication([])
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="08:00",
            end_time="09:00",
            project_number="25344",
            remark="Admin",
        ),
        [],
        AppPreferences(),
        is_new=True,
    )
    dialog.show()
    app.processEvents()

    project_top = dialog.project_area.mapTo(dialog, QPoint()).y()
    time_top = dialog.time_area.mapTo(dialog, QPoint()).y()
    project_left = dialog.project_area.mapTo(dialog, QPoint()).x()
    time_left = dialog.time_area.mapTo(dialog, QPoint()).x()
    remark_top = dialog.remark_area.mapTo(dialog, QPoint()).y()
    project_time_bottom = (
        dialog.project_time_widget.mapTo(dialog, QPoint()).y()
        + dialog.project_time_widget.height()
    )

    assert project_top == time_top
    assert project_left < time_left
    assert remark_top > project_time_bottom
    assert (
        dialog.project_section_label.mapTo(dialog, QPoint()).y()
        == dialog.time_section_label.mapTo(dialog, QPoint()).y()
    )
    time_midpoint = (
        dialog.start_edit.mapTo(dialog, QPoint()).x()
        + dialog.start_edit.width()
        + dialog.end_edit.mapTo(dialog, QPoint()).x()
    ) // 2
    duration_midpoint = (
        dialog.duration_badge.mapTo(dialog, QPoint()).x()
        + dialog.duration_badge.width() // 2
    )
    assert abs(duration_midpoint - time_midpoint) <= 1
    assert (
        dialog.duration_badge.mapTo(dialog, QPoint()).y()
        > dialog.start_edit.mapTo(dialog, QPoint()).y()
    )

    group_positions = [
        dialog._remark_group_widgets[name].mapTo(dialog, QPoint())
        for name in ("Projektleiter", "Sys", "Event")
    ]
    assert group_positions[0].x() < group_positions[1].x() < group_positions[2].x()
    assert len({position.y() for position in group_positions}) == 1

    groups_bottom = max(
        position.y() + dialog._remark_group_widgets[name].height()
        for name, position in zip(
            ("Projektleiter", "Sys", "Event"), group_positions, strict=True
        )
    )
    general_top = dialog.general_remark_button.mapTo(dialog, QPoint()).y()
    assert general_top > groups_bottom
    assert not dialog.custom_remark_edit.isVisible()
    assert dialog.general_remark_button.width() > dialog._remark_buttons["Admin"].width()

    dialog._select_remark(GENERAL_WORK_REMARK)
    app.processEvents()

    assert dialog.custom_remark_edit.isVisible()
    general_position = dialog.general_remark_button.mapTo(dialog, QPoint())
    custom_position = dialog.custom_remark_edit.mapTo(dialog, QPoint())
    project_button = dialog._remark_buttons["Admin"]
    sys_button = dialog._remark_buttons["Sys. AVOR"]
    event_button = dialog._remark_buttons["Event Aufbau"]
    assert general_position.x() == project_button.mapTo(dialog, QPoint()).x()
    assert dialog.general_remark_button.width() == project_button.width()
    assert custom_position.y() == general_position.y()
    assert custom_position.x() == sys_button.mapTo(dialog, QPoint()).x()
    assert (
        custom_position.x() + dialog.custom_remark_edit.width()
        == event_button.mapTo(dialog, QPoint()).x() + event_button.width()
    )
    assert dialog.content_scroll.verticalScrollBar().maximum() == 0
    assert dialog.save_button.isVisible()
    assert app is not None
    dialog.close()


def test_pause_form_keeps_project_time_grid_and_uses_large_reason_buttons() -> None:
    app = QApplication.instance() or QApplication([])
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="12:00",
            end_time="13:00",
            project_number="25344",
            remark="Mittag",
            block_type=BLOCK_TYPE_BREAK,
        ),
        [],
        AppPreferences(),
        is_new=True,
    )
    dialog.show()
    app.processEvents()

    assert dialog.project_area.isVisible()
    assert dialog.project_section_label.isVisible()
    assert not dialog.project_section_widget.isVisible()
    assert dialog.no_project_field.isVisible()
    assert not dialog.no_project_field.isEnabled()
    assert dialog.no_project_field.text() == "Kein Projekt erforderlich"
    assert (
        dialog.project_area.mapTo(dialog, QPoint()).x()
        < dialog.time_area.mapTo(dialog, QPoint()).x()
    )
    assert (
        dialog.project_area.mapTo(dialog, QPoint()).y()
        == dialog.time_area.mapTo(dialog, QPoint()).y()
    )
    assert dialog.remark_section_label.text() == "Pausengrund"

    lunch_button = dialog._remark_buttons["Mittag"]
    pause_button = dialog._remark_buttons["Pause"]
    assert lunch_button.isVisible()
    assert pause_button.isVisible()
    assert lunch_button.width() == pause_button.width()
    assert lunch_button.height() >= 68
    assert lunch_button.mapTo(dialog, QPoint()).x() < pause_button.mapTo(
        dialog, QPoint()
    ).x()
    assert lunch_button.text() == "Mittag"
    assert pause_button.text() == "Pause"
    assert not lunch_button.icon().isNull()
    assert not pause_button.icon().isNull()
    assert lunch_button.isChecked()

    result = dialog._build_block()
    assert result.project_number == ""
    assert result.remark == "Mittag"
    assert dialog.height() >= 500
    assert dialog.content_scroll.verticalScrollBar().maximum() == 0
    assert dialog.save_button.isVisible()
    assert app is not None
    dialog.close()


def test_compensation_form_matches_pause_layout_with_single_large_button() -> None:
    app = QApplication.instance() or QApplication([])
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="17:00",
            end_time="17:30",
            project_number="25344",
            remark="Kompensation",
            block_type=BLOCK_TYPE_COMPENSATION,
        ),
        [],
        AppPreferences(),
        is_new=True,
    )
    dialog.show()
    app.processEvents()

    assert dialog.project_area.isVisible()
    assert dialog.project_section_label.isVisible()
    assert not dialog.project_section_widget.isVisible()
    assert dialog.no_project_field.isVisible()
    assert not dialog.no_project_field.isEnabled()
    assert dialog.no_project_field.text() == "Kein Projekt erforderlich"
    assert (
        dialog.project_area.mapTo(dialog, QPoint()).x()
        < dialog.time_area.mapTo(dialog, QPoint()).x()
    )
    assert dialog.remark_section_label.text() == "Kompensation"

    compensation_button = dialog._remark_buttons["Kompensation"]
    section = dialog._remark_sections[BLOCK_TYPE_COMPENSATION][0]
    button_position = compensation_button.mapTo(dialog, QPoint())
    section_position = section.mapTo(dialog, QPoint())
    assert compensation_button.isVisible()
    assert compensation_button.height() >= 68
    assert button_position.x() == section_position.x()
    assert compensation_button.width() == section.width()
    assert compensation_button.text() == "Kompensation"
    assert not compensation_button.icon().isNull()
    assert compensation_button.isChecked()

    result = dialog._build_block()
    assert result.project_number == ""
    assert result.remark == "Kompensation"
    assert dialog.height() >= 500
    assert dialog.content_scroll.verticalScrollBar().maximum() == 0
    assert dialog.save_button.isVisible()
    assert app is not None
    dialog.close()


def test_edit_dialog_keeps_all_actions_in_fixed_footer() -> None:
    app = QApplication.instance() or QApplication([])
    dialog = BlockEditorDialog(
        TimeBlock(
            date="2026-08-05",
            start_time="08:00",
            end_time="09:00",
            project_number="25344",
            remark="Admin",
        ),
        [],
        AppPreferences(),
        is_new=False,
    )
    dialog.show()
    app.processEvents()

    assert dialog.content_scroll.verticalScrollBar().maximum() == 0
    assert not dialog.content_scroll.isAncestorOf(dialog.split_button)
    assert not dialog.content_scroll.isAncestorOf(dialog.delete_button)
    assert dialog.split_button.isVisible()
    assert dialog.delete_button.isVisible()
    assert dialog.cancel_button.isVisible()
    assert dialog.save_button.isVisible()
    assert app is not None
    dialog.close()
