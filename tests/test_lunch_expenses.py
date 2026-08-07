from PySide6.QtWidgets import QApplication

from app.constants import BLOCK_TYPE_BREAK, BLOCK_TYPE_WORK
from app.models.time_block import TimeBlock
from app.services.day_service import DayService
from app.storage.json_store import JsonStorage
from app.ui.main_window import MainWindow


def make_window_with_drive_and_lunch(tmp_path, drive_minutes: int) -> MainWindow:
    QApplication.instance() or QApplication([])
    window = MainWindow(DayService(JsonStorage(tmp_path)))
    drive_hour, drive_minute = divmod(8 * 60 + drive_minutes, 60)
    window.blocks = [
        TimeBlock(
            date=window.current_date,
            start_time="08:00",
            end_time=f"{drive_hour:02d}:{drive_minute:02d}",
            block_type=BLOCK_TYPE_WORK,
            project_number="25344",
            remark="Fahrt",
        ),
        TimeBlock(
            date=window.current_date,
            start_time="12:00",
            end_time="13:00",
            block_type=BLOCK_TYPE_BREAK,
            remark="Mittag",
        ),
    ]
    return window


def test_15_minute_drive_does_not_enable_lunch_expenses(tmp_path) -> None:
    window = make_window_with_drive_and_lunch(tmp_path, 15)

    window._refresh_lists()

    assert not window.lunch_expenses_checkbox.isChecked()
    window.close()


def test_30_minute_drive_shows_prominent_notice_without_automatic_activation(
    tmp_path,
) -> None:
    window = make_window_with_drive_and_lunch(tmp_path, 30)

    window._refresh_lists()

    assert not window.lunch_expenses_checkbox.isChecked()
    assert "Distanz" in window.lunch_expenses_notice_label.text()
    assert window.lunch_expenses_notice_label.property("prominent") is True
    assert window.lunch_expenses_notice_timer.interval() == 8000
    window.close()


def test_44_minute_drive_does_not_enable_lunch_expenses_automatically(tmp_path) -> None:
    window = make_window_with_drive_and_lunch(tmp_path, 44)

    window._refresh_lists()

    assert not window.lunch_expenses_checkbox.isChecked()
    assert "manuell" in window.lunch_expenses_notice_label.text()
    window.close()


def test_45_minute_drive_and_lunch_enable_lunch_expenses_automatically(
    tmp_path,
) -> None:
    window = make_window_with_drive_and_lunch(tmp_path, 45)

    window._refresh_lists()

    assert window.lunch_expenses_checkbox.isChecked()
    assert not window._lunch_expenses_manual_override
    assert not window._lunch_expenses_distance_notice_shown
    window.close()
