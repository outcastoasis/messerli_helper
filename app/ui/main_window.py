from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, QTimer, Qt
from PySide6.QtGui import QAction, QColor, QTextCharFormat
from PySide6.QtWidgets import (
    QApplication,
    QCalendarWidget,
    QCheckBox,
    QDateEdit,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSplitter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app import __version__
from app.automation.runner import AutomationWorker
from app.automation.sequence import build_steps_for_blocks
from app.constants import (
    APP_ALWAYS_SHOW_TUTORIAL_ON_START,
    APP_NAME,
    APP_UPDATE_CHANNEL_LABEL,
    BACKGROUND_SYNC_INTERVAL_SECONDS,
    BACKGROUND_SYNC_START_DELAY_SECONDS,
    BLOCK_TYPE_BREAK,
    BLOCK_TYPE_COMPENSATION,
    BLOCK_TYPE_WORK,
    COMPENSATION_REMARK,
    TIMELINE_DEFAULT_VISIBLE_HOUR,
)
from app.models.background_sync import BackgroundRunResult
from app.models.preferences import AppPreferences
from app.models.project_template import ProjectTemplate
from app.models.sync import DeleteExecutionResult, DayInspectionResult, SyncPlan
from app.models.time_block import TimeBlock
from app.integrations.messerli_web.client import MesserliWebConfig
from app.integrations.messerli_web.models import RemoteTimeEntry
from app.services.credential_service import CredentialService
from app.services.background_sync_service import BackgroundSyncStateService
from app.services.day_service import DayService
from app.services.update_service import (
    AppUpdate,
    GitHubReleaseUpdater,
    UpdateCheckResult,
    UpdateError,
)
from app.ui.block_editor import BlockEditorDialog
from app.ui.connection_dialog import ConnectionDialog
from app.ui.responsive import target_window_height
from app.ui.template_panel import ProjectTemplatesWidget
from app.ui.timeline_widget import DayTimelineWidget
from app.ui.sync_preview_dialog import DeleteConfirmationDialog, SyncPreviewDialog
from app.ui.sync_workers import (
    BackgroundSyncWorker,
    SyncDeleteWorker,
    SyncExecuteWorker,
    SyncPlanWorker,
)
from app.ui.tutorial import TutorialController
from app.ui.update_workers import UpdateCheckWorker, UpdateDownloadWorker
from app.utils.paths import get_bundle_dir
from app.utils.time_utils import format_duration_minutes, minutes_to_time_text
from app.utils.windows import (
    activate_window,
    get_foreground_window_handle,
    is_current_process_window,
)

logger = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    COMPACT_LAYOUT_BREAKPOINT = 720
    SIDEBAR_MINIMUM_WIDTH = 350
    SIDEBAR_PREFERRED_WIDTH = 400
    LUNCH_EXPENSE_PROMPT_MIN_DRIVE_MINUTES = 30
    LUNCH_EXPENSE_AUTO_MIN_DRIVE_MINUTES = 45

    def __init__(
        self,
        service: DayService,
        updater: GitHubReleaseUpdater | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.updater = updater
        self.blocks: list[TimeBlock] = []
        self.remote_cost_types = []
        self._had_existing_user_data = self.service.has_existing_user_data()
        self.templates: list[ProjectTemplate] = self.service.load_templates()
        self.preferences: AppPreferences = self.service.load_preferences()
        self.service.sync_project_badge_assignments(self.templates, self.preferences)
        self.current_date = date.today().isoformat()
        self.countdown_remaining = 0
        self.countdown_timer = QTimer(self)
        self.countdown_timer.timeout.connect(self._countdown_tick)
        self.day_action_status_timer = QTimer(self)
        self.day_action_status_timer.setSingleShot(True)
        self.day_action_status_timer.timeout.connect(
            lambda: self._set_day_action_status("")
        )
        self.lunch_expenses_notice_timer = QTimer(self)
        self.lunch_expenses_notice_timer.setSingleShot(True)
        self.lunch_expenses_notice_timer.timeout.connect(
            lambda: self._set_lunch_expenses_notice("")
        )
        self.worker: AutomationWorker | None = None
        self.sync_worker: SyncPlanWorker | SyncExecuteWorker | SyncDeleteWorker | None = None
        self.background_sync_worker: BackgroundSyncWorker | None = None
        self.credential_service = CredentialService()
        self.background_sync_state_service = BackgroundSyncStateService(
            self.service.storage.root_dir
        )
        self.background_sync_timer = QTimer(self)
        self.background_sync_timer.setInterval(BACKGROUND_SYNC_INTERVAL_SECONDS * 1000)
        self.background_sync_timer.timeout.connect(self._start_background_sync)
        self._updating_background_controls = False
        self.update_check_worker: UpdateCheckWorker | None = None
        self.update_download_worker: UpdateDownloadWorker | None = None
        self.update_progress_dialog: QProgressDialog | None = None
        self.pending_update: AppUpdate | None = None
        self.pending_steps = []
        self._lunch_expenses_manual_override = False
        self._updating_lunch_expenses_checkbox = False
        self._lunch_expenses_distance_notice_shown = False
        self.tutorial_controller: TutorialController | None = None
        self._tutorial_start_scheduled = False
        self._copied_day_blocks: list[TimeBlock] = []
        self._copied_day_source_date: str | None = None
        self._calendar_selected_date = QDate.currentDate()

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(500, 560)
        self._fit_initial_size_to_display()
        self._build_ui()
        self._load_day(self.current_date)
        self._configure_background_timer()
        if self.updater is not None:
            QTimer.singleShot(1500, self._check_for_updates_in_background)

    def _fit_initial_size_to_display(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        available_width = (
            screen.availableGeometry().width() if screen is not None else 1280
        )
        available_height = (
            screen.availableGeometry().height() if screen is not None else 800
        )
        target_width = min(920, max(self.minimumWidth(), available_width - 48))
        target_height = target_window_height(
            920,
            self.minimumHeight(),
            available_height,
        )
        self.resize(target_width, target_height)

    def closeEvent(self, event) -> None:
        if (
            self.update_download_worker is not None
            and self.update_download_worker.isRunning()
        ):
            QMessageBox.information(
                self,
                "Update",
                "Der Update-Download läuft noch. Bitte warte einen Moment.",
            )
            event.ignore()
            return
        if (
            self.sync_worker is not None
            and self.sync_worker.isRunning()
            and getattr(self.sync_worker, "is_write_operation", False)
        ):
            QMessageBox.information(
                self,
                "Messerli Web",
                "Eine bestätigte ZERF-Schreiboperation läuft noch. Das Fenster "
                "kann erst nach ihrer sicheren Nachprüfung geschlossen werden.",
            )
            event.ignore()
            return
        if (
            self.background_sync_worker is not None
            and self.background_sync_worker.isRunning()
        ):
            QMessageBox.information(
                self,
                "Messerli Web",
                "Der kontrollierte Hintergrundabgleich läuft noch. Das Fenster "
                "kann erst nach der sicheren Nachprüfung geschlossen werden.",
            )
            event.ignore()
            return
        self._persist_current_day()
        if self.worker is not None and self.worker.isRunning():
            self.worker.request_abort()
            self.worker.wait(2000)
        if (
            self.update_check_worker is not None
            and self.update_check_worker.isRunning()
        ):
            self.update_check_worker.wait(2000)
        if self.sync_worker is not None and self.sync_worker.isRunning():
            self.sync_worker.wait(2000)
        super().closeEvent(event)

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        activate_window(int(self.winId()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._update_today_button_state(self.date_edit.date())
        self._position_day_action_status()
        self._position_lunch_expenses_notice()
        should_show_full_tutorial = (
            APP_ALWAYS_SHOW_TUTORIAL_ON_START or not self.preferences.tutorial_completed
        )
        should_show_new_features = (
            self._had_existing_user_data
            and not self.preferences.feature_tutorial_seen_version
        )
        if self._tutorial_start_scheduled or not (
            should_show_full_tutorial or should_show_new_features
        ):
            return
        self._tutorial_start_scheduled = True
        QTimer.singleShot(600, self._auto_start_tutorial)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_responsive_layout()
        self._position_day_action_status()
        self._position_lunch_expenses_notice()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(16, 16, 16, 16)
        main_layout.setSpacing(14)

        self.toolbar_layout = QGridLayout()
        self.toolbar_layout.setHorizontalSpacing(10)
        self.toolbar_layout.setVerticalSpacing(8)
        self._toolbar_layout_mode = ""

        self.brand_widget = QWidget()
        brand_layout = QHBoxLayout(self.brand_widget)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(10)
        title = QLabel(APP_NAME)
        title.setObjectName("WindowTitle")
        brand_layout.addWidget(title)
        version_label = QLabel(f"v{__version__}")
        version_label.setObjectName("VersionBadge")
        brand_layout.addWidget(version_label)

        self.app_actions_widget = QWidget()
        app_actions_layout = QHBoxLayout(self.app_actions_widget)
        app_actions_layout.setContentsMargins(0, 0, 0, 0)
        app_actions_layout.setSpacing(10)
        self.update_button = QPushButton("Nach Updates suchen")
        self.update_button.setObjectName("UpdateButton")
        self.update_button.setCursor(Qt.PointingHandCursor)
        self.update_button.clicked.connect(self._check_for_updates_manually)
        self.update_button.setEnabled(self.updater is not None)
        if self.updater is None:
            self.update_button.setText(APP_UPDATE_CHANNEL_LABEL)
            self.update_button.setToolTip(
                "Updates erfolgen nur per lokalem Installer; diese Sonderversion "
                "kontaktiert GitHub Releases nicht."
            )
        app_actions_layout.addWidget(self.update_button)
        self.tutorial_button = QPushButton("Einführung")
        self.tutorial_button.setCursor(Qt.PointingHandCursor)
        self.tutorial_button.clicked.connect(self.start_tutorial)
        app_actions_layout.addWidget(self.tutorial_button)

        self.date_edit = QDateEdit()
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_edit.setDate(QDate.currentDate())
        self.date_edit.dateChanged.connect(self._on_date_changed)
        self.calendar_widget = self._build_calendar_widget()
        self.date_edit.setCalendarWidget(self.calendar_widget)

        previous_day_button = QToolButton()
        previous_day_button.setObjectName("DayNavButton")
        previous_day_button.setArrowType(Qt.LeftArrow)
        previous_day_button.setAutoRaise(True)
        previous_day_button.setCursor(Qt.PointingHandCursor)
        previous_day_button.clicked.connect(lambda: self._shift_current_day(-1))

        next_day_button = QToolButton()
        next_day_button.setObjectName("DayNavButton")
        next_day_button.setArrowType(Qt.RightArrow)
        next_day_button.setAutoRaise(True)
        next_day_button.setCursor(Qt.PointingHandCursor)
        next_day_button.clicked.connect(lambda: self._shift_current_day(1))

        self.today_button = QPushButton("Heute")
        self.today_button.setCursor(Qt.PointingHandCursor)
        self.today_button.clicked.connect(
            lambda: self.date_edit.setDate(QDate.currentDate())
        )
        self.copy_day_action = QAction("Diesen Tag kopieren", self)
        self.copy_day_action.triggered.connect(self._copy_current_day)
        self.paste_day_action = QAction("Einfügen", self)
        self.paste_day_action.triggered.connect(self._paste_copied_day)
        self.paste_previous_day_action = QAction("Vortag einfügen", self)
        self.paste_previous_day_action.triggered.connect(self._paste_previous_day)

        copy_paste_menu = QMenu(self)
        copy_paste_menu.addAction(self.copy_day_action)
        copy_paste_menu.addAction(self.paste_day_action)
        copy_paste_menu.addAction(self.paste_previous_day_action)

        self.copy_paste_button = QToolButton()
        self.copy_paste_button.setObjectName("ToolbarMenuButton")
        self.copy_paste_button.setText("Copy/Paste")
        self.copy_paste_button.setPopupMode(QToolButton.InstantPopup)
        self.copy_paste_button.setMenu(copy_paste_menu)
        self.copy_paste_button.setCursor(Qt.PointingHandCursor)
        self._update_copy_paste_actions()

        date_nav_widget = QWidget()
        date_nav_layout = QHBoxLayout(date_nav_widget)
        date_nav_layout.setContentsMargins(0, 0, 0, 0)
        date_nav_layout.setSpacing(2)
        date_nav_layout.addWidget(previous_day_button)
        date_nav_layout.addWidget(self.date_edit)
        date_nav_layout.addWidget(next_day_button)

        self.date_actions_widget = QWidget()
        date_actions_layout = QHBoxLayout(self.date_actions_widget)
        date_actions_layout.setContentsMargins(0, 0, 0, 0)
        date_actions_layout.setSpacing(8)
        date_actions_layout.addWidget(QLabel("Datum"))
        date_actions_layout.addWidget(date_nav_widget)
        date_actions_layout.addWidget(self.today_button)
        date_actions_layout.addWidget(self.copy_paste_button)

        main_layout.addLayout(self.toolbar_layout)
        self._update_toolbar_layout(force=True)

        self.day_action_status_label = QLabel("", self)
        self.day_action_status_label.setObjectName("ToolbarStatusLabel")
        self.day_action_status_label.setWordWrap(False)
        self.day_action_status_label.setAutoFillBackground(False)
        self.day_action_status_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.day_action_status_label.setAttribute(Qt.WA_TranslucentBackground, True)
        self.day_action_status_label.setAttribute(Qt.WA_NoSystemBackground, True)
        self.day_action_status_label.setVisible(False)

        self.lunch_expenses_notice_label = QLabel("", self)
        self.lunch_expenses_notice_label.setObjectName("LunchExpensesNotice")
        self.lunch_expenses_notice_label.setWordWrap(True)
        self.lunch_expenses_notice_label.setMaximumWidth(320)
        self.lunch_expenses_notice_label.setAttribute(
            Qt.WA_TransparentForMouseEvents, True
        )
        self.lunch_expenses_notice_label.setVisible(False)

        self.main_splitter = QSplitter(Qt.Horizontal)
        self.main_splitter.setChildrenCollapsible(False)
        main_layout.addWidget(self.main_splitter, stretch=1)

        self.timeline = DayTimelineWidget()
        self.timeline.set_templates(self.templates)
        self.timeline.set_project_badge_assignments(
            self.preferences.project_badge_assignments
        )
        self.timeline.create_requested.connect(self._create_block_from_drag)
        self.timeline.edit_requested.connect(self._edit_block)
        self.timeline.move_or_resize_requested.connect(self._move_or_resize_block)
        self.timeline.action_requested.connect(self._handle_timeline_action)

        timeline_container = QWidget()
        timeline_layout = QVBoxLayout(timeline_container)
        timeline_layout.setContentsMargins(0, 0, 0, 0)
        timeline_layout.setSpacing(8)
        self.timeline_title = QLabel("Tagesplanung")
        self.timeline_title.setObjectName("PanelTitle")
        self.timeline_title.setToolTip(
            "Ziehen: neuer Block · Doppelklick: bearbeiten · Rechtsklick: Aktionen"
        )
        timeline_layout.addWidget(self.timeline_title)

        self.timeline_scroll = QScrollArea()
        self.timeline_scroll.setWidgetResizable(True)
        self.timeline_scroll.setAlignment(Qt.AlignTop)
        self.timeline_scroll.setWidget(self.timeline)
        timeline_layout.addWidget(self.timeline_scroll, stretch=1)
        self.main_splitter.addWidget(timeline_container)
        self.timeline_container = timeline_container
        QTimer.singleShot(0, self._scroll_timeline_to_default_hour)

        sidebar = QWidget()
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(0, 0, 6, 0)
        sidebar_layout.setSpacing(12)

        self.templates_widget = ProjectTemplatesWidget()
        self.templates_widget.setObjectName("TemplatesPanel")
        self.templates_widget.set_templates(self.templates)
        self.templates_widget.templates_changed.connect(self._templates_updated)
        sidebar_layout.addWidget(self.templates_widget)

        validation_group = QGroupBox("Validierung")
        self.validation_group = validation_group
        self.validation_group.setObjectName("ValidationGroup")
        validation_layout = QVBoxLayout(validation_group)
        validation_layout.setContentsMargins(10, 14, 10, 10)
        self.validation_summary_label = QLabel("Keine Fehler")
        self.validation_summary_label.setObjectName("ValidationSummary")
        validation_layout.addWidget(self.validation_summary_label)
        self.validation_list = QListWidget()
        self.validation_list.setObjectName("ValidationList")
        self.validation_list.setFocusPolicy(Qt.NoFocus)
        self.validation_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.validation_list.setMinimumHeight(36)
        self.validation_list.setMaximumHeight(106)
        self.validation_list.setVisible(False)
        validation_layout.addWidget(self.validation_list)
        sidebar_layout.addWidget(validation_group)

        productivity_group = QGroupBox("Zeitbilanz")
        self.productivity_group = productivity_group
        productivity_layout = QGridLayout(productivity_group)
        productivity_layout.setContentsMargins(10, 14, 10, 10)
        productivity_layout.setHorizontalSpacing(10)
        productivity_layout.setVerticalSpacing(6)
        self.productive_time_label = QLabel("Ist: 0:00")
        self.productive_target_label = QLabel("Soll: 0:00")
        self.productive_difference_label = QLabel("Differenz: 0:00")
        self.productive_difference_label.setObjectName("DifferenceLabel")
        self.fill_difference_button = QPushButton("Auffüllen")
        self.fill_difference_button.setObjectName("FillDifferenceButton")
        self.fill_difference_button.setCursor(Qt.PointingHandCursor)
        self.fill_difference_button.clicked.connect(
            self._fill_productive_difference_now
        )
        productivity_layout.addWidget(self.productive_time_label, 0, 0)
        productivity_layout.addWidget(
            self.productive_target_label,
            0,
            1,
            alignment=Qt.AlignRight,
        )
        productivity_layout.addWidget(self.productive_difference_label, 1, 0)
        productivity_layout.addWidget(
            self.fill_difference_button,
            1,
            1,
            alignment=Qt.AlignRight,
        )
        sidebar_layout.addWidget(productivity_group)

        web_group = QGroupBox("Messerli Web")
        web_layout = QVBoxLayout(web_group)
        web_layout.setContentsMargins(10, 14, 10, 10)
        self.web_connection_label = QLabel("Nicht verbunden")
        self.web_connection_label.setWordWrap(True)
        self.web_settings_button = QPushButton("Verbindung konfigurieren")
        self.web_settings_button.clicked.connect(self._open_web_settings)
        web_actions = QVBoxLayout()
        self.load_zerf_button = QPushButton("ZERF-Tag prüfen")
        self.load_zerf_button.clicked.connect(
            lambda: self._start_sync_preview(execute_after=False, delete_after=False)
        )
        self.delete_zerf_button = QPushButton(
            "Ausgewählte ZERF-Einträge löschen"
        )
        self.delete_zerf_button.clicked.connect(
            lambda: self._start_sync_preview(
                execute_after=False,
                delete_after=True,
            )
        )
        self.sync_preview_button = QPushButton("Lokale Einträge übertragen")
        self.sync_preview_button.clicked.connect(
            lambda: self._start_sync_preview(execute_after=True, delete_after=False)
        )
        web_actions.addWidget(self.load_zerf_button)
        web_actions.addWidget(self.delete_zerf_button)
        web_actions.addWidget(self.sync_preview_button)
        self.background_sync_enabled_checkbox = QCheckBox(
            "Kontrollierten Hintergrundbetrieb aktivieren"
        )
        self.background_sync_enabled_checkbox.setChecked(
            self.preferences.background_sync_enabled
        )
        self.background_sync_enabled_checkbox.stateChanged.connect(
            self._background_sync_enabled_changed
        )
        self.background_day_checkbox = QCheckBox(
            "Diesen Tag für Hintergrundübertragung freigeben"
        )
        self.background_day_checkbox.stateChanged.connect(
            self._background_day_enabled_changed
        )
        self.background_sync_now_button = QPushButton(
            "Freigegebene Tage jetzt sicher abgleichen"
        )
        self.background_sync_now_button.clicked.connect(
            lambda: self._start_background_sync(manual=True)
        )
        self.background_sync_status_label = QLabel(
            "Hintergrundbetrieb ist deaktiviert."
        )
        self.background_sync_status_label.setWordWrap(True)
        web_layout.addWidget(self.web_connection_label)
        web_layout.addWidget(self.web_settings_button)
        web_layout.addLayout(web_actions)
        web_layout.addWidget(self.background_sync_enabled_checkbox)
        web_layout.addWidget(self.background_day_checkbox)
        web_layout.addWidget(self.background_sync_now_button)
        web_layout.addWidget(self.background_sync_status_label)
        sidebar_layout.addWidget(web_group)

        controls_group = QGroupBox("Automation")
        controls_layout = QVBoxLayout(controls_group)
        controls_layout.setContentsMargins(10, 14, 10, 10)
        self.status_label = QLabel("bereit")
        self.status_label.setObjectName("StatusLabel")
        self.lunch_expenses_checkbox = QCheckBox("Inkl. Mittagspesen")
        checked_icon = (
            get_bundle_dir() / "app" / "ui" / "assets" / "checkbox_checked.svg"
        ).as_posix()
        self.lunch_expenses_checkbox.setStyleSheet(
            """
            QCheckBox {
                spacing: 10px;
                padding: 2px 0;
                background: transparent;
                color: #0F172A;
                font-weight: 500;
            }
            QCheckBox::indicator {
                width: 20px;
                height: 20px;
                border: 1px solid #94A3B8;
                border-radius: 5px;
                background: #FFFFFF;
            }
            QCheckBox::indicator:checked {
                image: url("%s");
                background: transparent;
                border: none;
            }
            QCheckBox::indicator:unchecked:hover,
            QCheckBox::indicator:checked:hover {
                border: 1px solid #60A5FA;
            }
            """
            % checked_icon
        )
        self.lunch_expenses_checkbox.stateChanged.connect(
            self._lunch_expenses_checkbox_changed
        )
        self.fill_button = QPushButton("Ausfüllen in Messerli")
        self.fill_button.setObjectName("PrimaryButton")
        self.fill_button.setCursor(Qt.PointingHandCursor)
        self.fill_button.clicked.connect(self._prepare_fill)
        fill_options_layout = QHBoxLayout()
        fill_options_layout.setContentsMargins(0, 0, 0, 0)
        fill_options_layout.setSpacing(10)
        fill_options_layout.addWidget(self.lunch_expenses_checkbox)
        fill_options_layout.addWidget(self.fill_button, stretch=1)
        controls_layout.addWidget(self.status_label)
        controls_layout.addLayout(fill_options_layout)
        sidebar_layout.addWidget(controls_group)
        sidebar_layout.addStretch()

        self.sidebar_scroll = QScrollArea()
        self.sidebar_scroll.setObjectName("SidebarScroll")
        self.sidebar_scroll.setWidgetResizable(True)
        self.sidebar_scroll.setFrameShape(QFrame.NoFrame)
        self.sidebar_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sidebar_scroll.setMinimumWidth(self.SIDEBAR_MINIMUM_WIDTH)
        self.sidebar_scroll.setWidget(sidebar)
        self.main_splitter.addWidget(self.sidebar_scroll)
        self.main_splitter.setStretchFactor(0, 1)
        self.main_splitter.setStretchFactor(1, 0)
        self.main_splitter.setSizes([400, self.SIDEBAR_PREFERRED_WIDTH])

        self.setStyleSheet(
            """
            QMainWindow, QWidget {
                background: #F4F6FB;
                color: #1E293B;
            }
            QLabel {
                color: #1E293B;
                background: transparent;
            }
            QLabel#WindowTitle {
                font-size: 24px;
                font-weight: 700;
            }
            QLabel#VersionBadge {
                color: #475569;
                background: #E2E8F0;
                border: 1px solid #CBD5E1;
                border-radius: 10px;
                padding: 4px 8px;
                font-size: 11px;
                font-weight: 600;
            }
            QLabel#PanelTitle {
                color: #0F172A;
                font-size: 15px;
                font-weight: 700;
                padding: 0 2px;
            }
            QLabel#ToolbarStatusLabel {
                color: #475569;
                background: transparent;
                background-color: rgba(0, 0, 0, 0);
                border: none;
                padding: 0;
                font-size: 11px;
            }
            QLabel#LunchExpensesNotice {
                color: #0F172A;
                background: #FFFFFF;
                border: 1px solid #F59E0B;
                border-radius: 8px;
                padding: 8px 10px;
                font-size: 12px;
                font-weight: 600;
            }
            QLabel#LunchExpensesNotice[prominent="true"] {
                color: #78350F;
                background: #FEF3C7;
                border: 2px solid #D97706;
                border-radius: 10px;
                padding: 11px 13px;
                font-size: 13px;
                font-weight: 700;
            }
            QLabel#StatusLabel {
                color: #334155;
                font-weight: 600;
            }
            QLabel#DifferenceLabel {
                font-weight: 700;
            }
            QLabel#ValidationSummary {
                color: #166534;
                background: #F0FDF4;
                border: 1px solid #BBF7D0;
                border-radius: 8px;
                padding: 7px 10px;
                font-weight: 600;
            }
            QGroupBox {
                border: 1px solid #D7DFEC;
                border-radius: 14px;
                margin-top: 12px;
                font-weight: 600;
                color: #1E293B;
                background: #FCFDFE;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 14px;
                padding: 0 6px;
                color: #0F172A;
                background: #F4F6FB;
            }
            QListWidget, QLineEdit, QComboBox, QDateEdit, QTimeEdit, QScrollArea {
                border: 1px solid #C9D4E5;
                border-radius: 10px;
                padding: 6px;
                background: #FFFFFF;
                color: #1E293B;
                selection-background-color: #DBEAFE;
                selection-color: #0F172A;
            }
            QListWidget#ValidationList[hasIssues="true"] {
                border-color: #FCA5A5;
                background: #FEF2F2;
                color: #7F1D1D;
            }
            QListWidget#ValidationList[hasIssues="warning"] {
                border-color: #FCD34D;
                background: #FFFBEB;
                color: #78350F;
            }
            QListWidget::item {
                padding: 6px 4px;
                border-radius: 8px;
            }
            QListWidget::item:selected {
                background: #DBEAFE;
                color: #0F172A;
            }
            QPushButton {
                border: 1px solid #CBD5E1;
                border-radius: 10px;
                padding: 8px 12px;
                background: #FFFFFF;
                color: #0F172A;
                font-weight: 500;
            }
            QPushButton:hover { background: #F1F5F9; border-color: #64748B; }
            QPushButton:pressed { background: #EEF2FF; }
            QPushButton:checked {
                background: #DBEAFE;
                border-color: #60A5FA;
                color: #1D4ED8;
                font-weight: 600;
            }
            QToolButton#ToolbarMenuButton {
                border: 1px solid #CBD5E1;
                border-radius: 10px;
                padding: 8px 28px 8px 12px;
                background: #FFFFFF;
                color: #0F172A;
                font-weight: 500;
            }
            QToolButton#ToolbarMenuButton:hover {
                background: #F1F5F9;
                border-color: #64748B;
            }
            QToolButton#ToolbarMenuButton:pressed {
                background: #EEF2FF;
            }
            QToolButton#ToolbarMenuButton:disabled {
                background: #E2E8F0;
                color: #94A3B8;
                border-color: #CBD5E1;
            }
            QToolButton#ToolbarMenuButton::menu-indicator {
                subcontrol-origin: padding;
                subcontrol-position: center right;
                left: -8px;
            }
            QToolButton#DayNavButton {
                border: none;
                border-radius: 8px;
                padding: 6px;
                min-width: 14px;
                min-height: 14px;
                background: transparent;
                color: #475569;
            }
            QToolButton#DayNavButton:hover {
                background: #CBD5E1;
                color: #0F172A;
            }
            QToolButton#DayNavButton:pressed {
                background: #CBD5E1;
            }
            QPushButton#PrimaryButton {
                background: #E0F2FE;
                border-color: #38BDF8;
                color: #0F172A;
                font-weight: 600;
            }
            QPushButton#FillDifferenceButton {
                min-height: 26px;
                padding: 4px 10px;
            }
            QPushButton#PrimaryButton:hover {
                background: #BAE6FD;
                border-color: #0284C7;
            }
            QPushButton:disabled {
                background: #E2E8F0;
                color: #94A3B8;
                border-color: #CBD5E1;
            }
            QComboBox QAbstractItemView {
                background: #FFFFFF;
                color: #1E293B;
                selection-background-color: #DBEAFE;
                selection-color: #0F172A;
            }
            QCalendarWidget QWidget {
                alternate-background-color: #EFF6FF;
            }
            QCalendarWidget QAbstractItemView:enabled {
                color: #1E293B;
                background-color: #FFFFFF;
                selection-background-color: #2563EB;
                selection-color: #FFFFFF;
                outline: 0;
            }
            QCalendarWidget QToolButton {
                color: #0F172A;
                background: transparent;
                border: none;
                margin: 4px;
                padding: 6px 8px;
                border-radius: 8px;
            }
            QCalendarWidget QToolButton:hover {
                background: #E2E8F0;
            }
            QCalendarWidget QMenu {
                background: #FFFFFF;
                color: #1E293B;
            }
            QCalendarWidget QSpinBox {
                background: #FFFFFF;
                color: #1E293B;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
            }
            QSplitter::handle {
                background: #D7DFEC;
                width: 6px;
                margin: 8px 0;
                border-radius: 3px;
            }
            QScrollArea#SidebarScroll {
                border: none;
                border-radius: 0;
                padding: 0;
                background: transparent;
            }
            """
        )
        self._update_responsive_layout(force=True)
        QTimer.singleShot(0, lambda: self._update_responsive_layout(force=True))
        self._create_tutorial_controller()

    def _update_responsive_layout(self, *, force: bool = False) -> None:
        self._update_toolbar_layout(force=force)
        if not hasattr(self, "main_splitter"):
            return

        compact = self.width() < self.COMPACT_LAYOUT_BREAKPOINT
        orientation = Qt.Vertical if compact else Qt.Horizontal
        if not force and self.main_splitter.orientation() == orientation:
            return

        self.main_splitter.setOrientation(orientation)
        available = (
            self.main_splitter.height()
            if compact
            else self.main_splitter.width()
        )
        if available <= 0:
            return
        if compact:
            first_size = round(available * 0.55)
            sizes = [first_size, max(1, available - first_size)]
        else:
            minimum_timeline_width = self.timeline.minimumSizeHint().width()
            sidebar_size = min(
                self.SIDEBAR_PREFERRED_WIDTH,
                max(
                    self.SIDEBAR_MINIMUM_WIDTH,
                    available - minimum_timeline_width,
                ),
            )
            sizes = [max(1, available - sidebar_size), sidebar_size]
        self.main_splitter.setSizes(sizes)

    def _update_toolbar_layout(self, *, force: bool = False) -> None:
        if not hasattr(self, "toolbar_layout"):
            return

        available_width = max(0, self.centralWidget().width() - 32)
        spacing = self.toolbar_layout.horizontalSpacing()
        brand_width = self.brand_widget.sizeHint().width()
        app_actions_width = self.app_actions_widget.sizeHint().width()
        date_actions_width = self.date_actions_widget.sizeHint().width()
        wide_required_width = (
            brand_width + app_actions_width + date_actions_width + (spacing * 2)
        )
        medium_required_width = brand_width + app_actions_width + spacing

        if available_width >= wide_required_width:
            mode = "wide"
        elif available_width >= medium_required_width:
            mode = "medium"
        else:
            mode = "narrow"
        if not force and mode == self._toolbar_layout_mode:
            return

        for widget in (
            self.brand_widget,
            self.app_actions_widget,
            self.date_actions_widget,
        ):
            self.toolbar_layout.removeWidget(widget)

        self.toolbar_layout.addWidget(self.brand_widget, 0, 0, Qt.AlignLeft)
        if mode == "wide":
            self.toolbar_layout.addWidget(
                self.app_actions_widget, 0, 1, Qt.AlignRight
            )
            self.toolbar_layout.addWidget(
                self.date_actions_widget, 0, 2, Qt.AlignRight
            )
        elif mode == "medium":
            self.toolbar_layout.addWidget(
                self.app_actions_widget, 0, 1, Qt.AlignRight
            )
            self.toolbar_layout.addWidget(
                self.date_actions_widget, 1, 0, 1, 2, Qt.AlignRight
            )
        else:
            self.toolbar_layout.addWidget(
                self.app_actions_widget, 1, 0, Qt.AlignLeft
            )
            self.toolbar_layout.addWidget(
                self.date_actions_widget, 2, 0, Qt.AlignLeft
            )
        self.toolbar_layout.setColumnStretch(1, 0)
        self.toolbar_layout.setColumnStretch(2, 0)
        self.toolbar_layout.setColumnStretch(0, 1)
        self._toolbar_layout_mode = mode

    def _sidebar_tutorial_target(self, widget: QWidget | None) -> QWidget | None:
        if widget is not None and hasattr(self, "sidebar_scroll"):
            self.sidebar_scroll.ensureWidgetVisible(widget, 0, 24)
        return widget

    def _build_calendar_widget(self) -> QCalendarWidget:
        calendar = QCalendarWidget(self)
        calendar.setGridVisible(False)
        calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self._update_calendar_formats(calendar, self.date_edit.date())
        return calendar

    def _update_calendar_formats(
        self, calendar: QCalendarWidget, selected_date: QDate
    ) -> None:
        default_format = QTextCharFormat()
        today = QDate.currentDate()
        if selected_date.isValid():
            calendar.setSelectedDate(selected_date)

        if self._calendar_selected_date.isValid():
            calendar.setDateTextFormat(self._calendar_selected_date, default_format)
        calendar.setDateTextFormat(today, default_format)

        today_format = QTextCharFormat()
        today_format.setBackground(QColor("#DCFCE7"))
        today_format.setForeground(QColor("#166534"))
        today_format.setFontWeight(600)

        selected_format = QTextCharFormat()
        selected_format.setBackground(QColor("#DBEAFE"))
        selected_format.setForeground(QColor("#1D4ED8"))
        selected_format.setFontWeight(600)

        selected_today_format = QTextCharFormat()
        selected_today_format.setBackground(QColor("#BBF7D0"))
        selected_today_format.setForeground(QColor("#166534"))
        selected_today_format.setFontWeight(700)

        if selected_date == today:
            calendar.setDateTextFormat(today, selected_today_format)
        else:
            calendar.setDateTextFormat(today, today_format)
            if selected_date.isValid():
                calendar.setDateTextFormat(selected_date, selected_format)

        self._calendar_selected_date = selected_date

    def _create_tutorial_controller(self) -> None:
        self.tutorial_controller = TutorialController(
            window=self,
            preferences=self.preferences,
            templates=lambda: self.templates,
            save_preferences=self._save_preferences_only,
            project_list_target=lambda: self._sidebar_tutorial_target(
                self.templates_widget.list_widget
            ),
            product_target=lambda: self._sidebar_tutorial_target(
                self.productivity_group
            ),
            template_target=lambda: self._sidebar_tutorial_target(
                getattr(self.templates_widget, "form_group", None)
            ),
            timeline_target=lambda: self.timeline_scroll,
            validation_target=lambda: self._sidebar_tutorial_target(
                self.validation_group
            ),
            fill_target=lambda: self._sidebar_tutorial_target(self.fill_button),
            lunch_expenses_target=lambda: self._sidebar_tutorial_target(
                self.lunch_expenses_checkbox
            ),
        )

    def _save_preferences_only(self) -> None:
        self.service.save_preferences(self.preferences)

    def _shift_current_day(self, offset_days: int) -> None:
        self.date_edit.setDate(self.date_edit.date().addDays(offset_days))

    def _auto_start_tutorial(self) -> None:
        if not self.isVisible():
            return
        if (
            self._had_existing_user_data
            and not self.preferences.feature_tutorial_seen_version
        ):
            self.start_new_features_tutorial()
            return
        if APP_ALWAYS_SHOW_TUTORIAL_ON_START or not self.preferences.tutorial_completed:
            self.start_tutorial()

    def start_tutorial(self) -> None:
        if self.tutorial_controller is None or self.tutorial_controller.is_running():
            return
        self.bring_to_front()
        self.tutorial_controller.start()

    def start_new_features_tutorial(self) -> None:
        if self.tutorial_controller is None or self.tutorial_controller.is_running():
            return
        self.bring_to_front()
        self.tutorial_controller.start(mode="new_features")

    def _on_date_changed(self, qdate: QDate) -> None:
        self._update_today_button_state(qdate)
        self._update_calendar_formats(self.calendar_widget, qdate)
        new_date = qdate.toPython().isoformat()
        if new_date == self.current_date:
            return
        self._persist_current_day()
        self._load_day(new_date)

    def _load_day(self, day: str) -> None:
        self.current_date = day
        self._lunch_expenses_manual_override = False
        self._lunch_expenses_distance_notice_shown = False
        self.blocks = self.service.load_day(day)
        self.timeline.set_blocks(self.blocks)
        self._refresh_lists()
        qdate = QDate.fromString(day, "yyyy-MM-dd")
        if qdate.isValid() and self.date_edit.date() != qdate:
            self.date_edit.blockSignals(True)
            self.date_edit.setDate(qdate)
            self.date_edit.blockSignals(False)
        self._update_calendar_formats(self.calendar_widget, qdate)
        self._update_today_button_state(qdate)
        self._set_status("bereit")
        self._refresh_background_controls()
        logger.info("Loaded day %s with %s blocks", day, len(self.blocks))

    def _update_today_button_state(self, selected_date: QDate) -> None:
        self.today_button.setEnabled(selected_date != QDate.currentDate())

    def _persist_current_day(self) -> None:
        self.service.save_day(self.current_date, self.blocks)
        self.service.save_preferences(self.preferences)
        if self.current_date in self.preferences.background_sync_days:
            self.background_sync_state_service.mark_pending(
                self.current_date, {block.id for block in self.blocks}
            )
            self._refresh_background_controls()
        logger.info("Saved day %s", self.current_date)

    def _refresh_lists(self) -> None:
        self.timeline.set_blocks(self.blocks)
        issues = self.service.validate_day(self.blocks)
        blocking_issues = self._blocking_validation_issues(issues)
        validation_state = (
            "true" if blocking_issues else "warning" if issues else "false"
        )
        self.validation_list.clear()
        if issues:
            self.validation_summary_label.setVisible(False)
            self.validation_list.setVisible(True)
            for issue in issues:
                self.validation_list.addItem(issue.message)
            visible_validation_rows = min(max(self.validation_list.count(), 1), 3)
            self.validation_list.setFixedHeight(
                46 + ((visible_validation_rows - 1) * 30)
            )
        else:
            self.validation_list.setVisible(False)
            self.validation_summary_label.setVisible(True)
        self.validation_list.setProperty("hasIssues", validation_state)
        self.validation_list.style().unpolish(self.validation_list)
        self.validation_list.style().polish(self.validation_list)
        self.validation_list.update()

        summary = self.service.productive_time_summary(self.current_date, self.blocks)
        self.productive_time_label.setText(
            f"Ist: {format_duration_minutes(summary.productive_minutes)}"
        )
        self.productive_target_label.setText(
            f"Soll: {format_duration_minutes(summary.target_minutes)}"
        )
        self.productive_difference_label.setText(
            f"Differenz: {format_duration_minutes(summary.difference_minutes, include_sign=True)}"
        )
        if summary.difference_minutes < 0:
            self.productive_difference_label.setStyleSheet("color: #B91C1C;")
        elif summary.difference_minutes > 0:
            self.productive_difference_label.setStyleSheet("color: #166534;")
        else:
            self.productive_difference_label.setStyleSheet("color: #334155;")

        self.fill_button.setEnabled(
            bool(self.blocks) and not blocking_issues and self.worker is None
        )
        self.fill_difference_button.setEnabled(
            bool(self.blocks)
            and not blocking_issues
            and summary.difference_minutes < 0
            and self.worker is None
        )
        self.lunch_expenses_checkbox.setEnabled(self.worker is None)
        no_web_worker = (
            self.sync_worker is None and self.background_sync_worker is None
        )
        web_ready = bool(self.blocks) and not blocking_issues and no_web_worker
        self.load_zerf_button.setEnabled(no_web_worker)
        self.delete_zerf_button.setEnabled(no_web_worker)
        self.sync_preview_button.setEnabled(web_ready)
        self.web_settings_button.setEnabled(no_web_worker)
        self._refresh_background_controls()
        self._update_lunch_expenses_checkbox()

    def _open_web_settings(self) -> None:
        dialog = ConnectionDialog(self.preferences, self.credential_service, self)
        if not dialog.exec():
            return
        self.service.save_preferences(self.preferences)
        if dialog.last_status is not None:
            self.web_connection_label.setText(
                f"Verbunden als {dialog.last_status.username} · Zertifikat: "
                f"{dialog.last_status.certificate_mode}"
            )
        else:
            self.web_connection_label.setText("Konfiguration gespeichert; noch nicht getestet")
        self._refresh_background_controls()

    def _web_config(self) -> MesserliWebConfig:
        return MesserliWebConfig(
            self.preferences.web_base_url,
            self.preferences.certificate_mode,
            self.preferences.certificate_fingerprint,
        )

    def _web_credentials(self) -> tuple[str, str] | None:
        username = self.preferences.web_username.strip()
        try:
            password = self.credential_service.get_password(username) or ""
        except RuntimeError as exc:
            QMessageBox.warning(self, "Messerli Web", str(exc))
            return None
        if not username or not password:
            QMessageBox.information(
                self,
                "Messerli Web",
                "Bitte zuerst Benutzername und Passwort unter „Verbindung konfigurieren“ hinterlegen.",
            )
            return None
        return username, password

    def _background_credentials(self) -> tuple[str, str] | None:
        """Read credentials without opening dialogs from a timer callback."""
        username = self.preferences.web_username.strip()
        if not username:
            return None
        try:
            password = self.credential_service.get_password(username) or ""
        except RuntimeError:
            return None
        if not password:
            return None
        return username, password

    def _configure_background_timer(self) -> None:
        if self.preferences.background_sync_enabled:
            self.background_sync_timer.start()
            QTimer.singleShot(
                BACKGROUND_SYNC_START_DELAY_SECONDS * 1000,
                self._start_background_sync,
            )
        else:
            self.background_sync_timer.stop()
        self._refresh_background_controls()

    def _background_sync_enabled_changed(self, state: int) -> None:
        if self._updating_background_controls:
            return
        self.preferences.background_sync_enabled = state == Qt.Checked.value
        self.service.save_preferences(self.preferences)
        self._configure_background_timer()

    def _background_day_enabled_changed(self, state: int) -> None:
        if self._updating_background_controls:
            return
        enabled_days = set(self.preferences.background_sync_days)
        if state == Qt.Checked.value:
            enabled_days.add(self.current_date)
            self.background_sync_state_service.mark_pending(
                self.current_date, {block.id for block in self.blocks}
            )
        else:
            enabled_days.discard(self.current_date)
        self.preferences.background_sync_days = sorted(enabled_days)
        self.service.save_preferences(self.preferences)
        self._refresh_background_controls()

    def _refresh_background_controls(self) -> None:
        if not hasattr(self, "background_day_checkbox"):
            return
        self._updating_background_controls = True
        try:
            enabled = self.preferences.background_sync_enabled
            day_enabled = self.current_date in self.preferences.background_sync_days
            self.background_sync_enabled_checkbox.setChecked(enabled)
            self.background_day_checkbox.setChecked(day_enabled)
            busy = self.background_sync_worker is not None or self.sync_worker is not None
            self.background_sync_enabled_checkbox.setEnabled(
                self.background_sync_worker is None
            )
            self.background_day_checkbox.setEnabled(
                self.background_sync_worker is None
            )
            self.background_sync_now_button.setEnabled(
                enabled and bool(self.preferences.background_sync_days) and not busy
            )
            state = self.background_sync_state_service.get(self.current_date)
            if not enabled:
                text = "Hintergrundbetrieb ist deaktiviert. Freigegebene Tage bleiben gespeichert."
            elif not day_enabled:
                text = "Dieser Tag ist nicht für Hintergrundübertragung freigegeben."
            elif state is None:
                text = "Dieser Tag wartet auf den nächsten sicheren Abgleich."
            else:
                text = state.message
            self.background_sync_status_label.setText(text)
        finally:
            self._updating_background_controls = False

    def _start_background_sync(self, manual: bool = False) -> None:
        if not self.preferences.background_sync_enabled:
            return
        if QApplication.activeModalWidget() is not None:
            self.background_sync_status_label.setText(
                "Hintergrundabgleich wartet, bis der geöffnete Dialog geschlossen ist."
            )
            return
        if self.background_sync_worker is not None or self.sync_worker is not None:
            return
        enabled_days = sorted(set(self.preferences.background_sync_days))
        if not enabled_days:
            self.background_sync_status_label.setText(
                "Kein Tag ist für Hintergrundübertragung freigegeben."
            )
            return
        credentials = self._background_credentials()
        if credentials is None:
            self.background_sync_status_label.setText(
                "Hintergrundbetrieb wartet auf ein sicher gespeichertes ZERF-Passwort."
            )
            return
        try:
            config = self._web_config()
        except (RuntimeError, ValueError):
            self.background_sync_status_label.setText(
                "Hintergrundbetrieb wartet auf eine gültige ZERF-Verbindungskonfiguration."
            )
            return

        username, password = credentials
        day_snapshots = [
            (day, self.service.load_day(day))
            for day in enabled_days
        ]
        self.background_sync_status_label.setText(
            "Freigegebene Tage werden gelesen und sicher abgeglichen …"
        )
        worker = BackgroundSyncWorker(
            config,
            username,
            password,
            day_snapshots,
            self.service.storage.root_dir,
            self,
        )
        self.background_sync_worker = worker
        worker.completed.connect(
            lambda result: self._background_sync_completed(result, manual)
        )
        worker.failed.connect(
            lambda message: self._background_sync_failed(message, manual)
        )
        worker.finished.connect(self._background_sync_worker_finished)
        self._set_background_busy(True)
        worker.start()

    def _background_sync_completed(self, result_obj: object, manual: bool) -> None:
        if not isinstance(result_obj, BackgroundRunResult):
            self._background_sync_failed(
                "Der Hintergrundlauf lieferte kein gültiges Ergebnis.", manual
            )
            return
        conflicts = sum(item.status == "conflict" for item in result_obj.days)
        retries = sum(item.status == "retry" for item in result_obj.days)
        self.web_connection_label.setText(
            f"Hintergrundabgleich: {result_obj.successful_days} aktuell, "
            f"{conflicts} Konflikt(e), {retries} vorgemerkt"
        )
        self._refresh_background_controls()
        if manual and (conflicts or retries):
            details = "\n".join(
                f"• {item.day}: {item.message}" for item in result_obj.days
            )
            QMessageBox.warning(self, "Hintergrundabgleich", details)

    def _background_sync_failed(self, message: str, manual: bool) -> None:
        self.background_sync_status_label.setText(message)
        self.web_connection_label.setText("Hintergrundabgleich wird später fortgesetzt")
        if manual:
            QMessageBox.warning(self, "Hintergrundabgleich", message)

    def _background_sync_worker_finished(self) -> None:
        worker = self.background_sync_worker
        self.background_sync_worker = None
        if worker is not None:
            worker.deleteLater()
        self._set_background_busy(False)
        self._refresh_background_controls()

    def _set_background_busy(self, busy: bool) -> None:
        self.timeline.setEnabled(not busy)
        self.date_edit.setEnabled(not busy)
        self.copy_paste_button.setEnabled(not busy)
        self.load_zerf_button.setEnabled(not busy and self.sync_worker is None)
        self.delete_zerf_button.setEnabled(not busy and self.sync_worker is None)
        self.sync_preview_button.setEnabled(
            not busy and self.sync_worker is None and bool(self.blocks)
        )
        self.web_settings_button.setEnabled(not busy and self.sync_worker is None)

    def _start_sync_preview(
        self,
        *,
        execute_after: bool,
        delete_after: bool = False,
    ) -> None:
        if self.sync_worker is not None or self.background_sync_worker is not None:
            return
        issues = self._blocking_validation_issues(self.service.validate_day(self.blocks))
        if execute_after and issues:
            QMessageBox.warning(
                self, "ZERF-Vorschau", "\n".join(issue.message for issue in issues)
            )
            return
        credentials = self._web_credentials()
        if credentials is None:
            return
        try:
            config = self._web_config()
        except (RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Messerli Web", str(exc))
            return
        username, password = credentials
        self._set_sync_busy(True, "ZERF-Tag wird gelesen und abgeglichen …")
        worker = SyncPlanWorker(
            config,
            username,
            password,
            self.current_date,
            self.blocks,
            self.service.storage.root_dir,
            self,
            prepare_delete=delete_after,
        )
        self.sync_worker = worker
        worker.completed.connect(
            lambda inspection: self._sync_plan_completed(
                inspection, execute_after, delete_after
            )
        )
        worker.failed.connect(self._sync_failed)
        worker.start()

    def _sync_plan_completed(
        self,
        inspection_obj: object,
        execute_after: bool,
        delete_after: bool = False,
    ) -> None:
        self._finish_sync_worker()
        if not isinstance(inspection_obj, DayInspectionResult):
            self._sync_failed("Ungültiges ZERF-Prüfergebnis.")
            return
        self.web_connection_label.setText(
            f"Tagesabruf erfolgreich · {inspection_obj.date} · "
            f"{len(inspection_obj.remote_entries)} ZERF-Einträge"
        )
        plan = inspection_obj.sync_plan
        self.remote_cost_types = list(plan.available_cost_types)
        dialog = SyncPreviewDialog(
            inspection_obj,
            execute_after,
            self,
            allow_delete=delete_after,
        )
        if not dialog.exec():
            return
        if dialog.result_action == "execute" and execute_after and plan.writable_actions:
            self._start_sync_execution(plan)
        elif dialog.result_action == "delete" and delete_after:
            self._start_delete_execution(
                inspection_obj,
                dialog.selected_remote_entries(),
            )

    def _start_delete_execution(
        self,
        inspection: DayInspectionResult,
        selected_entries: tuple[RemoteTimeEntry, ...],
    ) -> None:
        if not selected_entries:
            return
        confirmation = DeleteConfirmationDialog(
            inspection.date, selected_entries, self
        )
        if not confirmation.exec():
            return
        credentials = self._web_credentials()
        if credentials is None:
            return
        username, password = credentials
        self._set_sync_busy(
            True, "Ausgewählte ZERF-Einträge werden seriell gelöscht …"
        )
        worker = SyncDeleteWorker(
            self._web_config(),
            username,
            password,
            inspection,
            {entry.remote_id for entry in selected_entries},
            self.blocks,
            self.service.storage.root_dir,
            self,
        )
        self.sync_worker = worker
        worker.completed.connect(self._delete_execution_completed)
        worker.failed.connect(self._sync_failed)
        worker.start()

    def _delete_execution_completed(self, result_obj: object) -> None:
        self._finish_sync_worker()
        if not isinstance(result_obj, DeleteExecutionResult):
            self._sync_failed("Ungültiges ZERF-Löschergebnis.")
            return
        items = result_obj.deletion.items
        successes = sum(item.success for item in items)
        failures = len(items) - successes
        details = "\n".join(
            f"• Recid {item.remote_id}: {item.message}" for item in items
        ) or "Keine Löschaktion wurde ausgeführt."
        if result_obj.inspection is not None:
            refreshed = result_obj.inspection
            self.remote_cost_types = list(
                refreshed.sync_plan.available_cost_types
            )
            self.web_connection_label.setText(
                f"Löschung geprüft · {successes} gelöscht · "
                f"{len(refreshed.remote_entries)} ZERF-Einträge verbleiben"
            )
        else:
            self.web_connection_label.setText(
                f"Löschung: {successes} bestätigt, Tagesabruf fehlgeschlagen"
            )
            details += (
                "\n\nDer vollständige Tagesstand konnte nicht neu geladen werden: "
                + result_obj.refresh_error
            )
            failures += 1
        if failures:
            QMessageBox.warning(
                self,
                "ZERF-Löschung",
                f"{successes} erfolgreich, {failures} fehlgeschlagen.\n\n{details}",
            )
        else:
            QMessageBox.information(
                self,
                "ZERF-Löschung",
                f"{successes} Einträge gelöscht und nachgeprüft.\n\n{details}",
            )

    def _start_sync_execution(self, plan: SyncPlan) -> None:
        credentials = self._web_credentials()
        if credentials is None:
            return
        username, password = credentials
        self._set_sync_busy(True, "Bestätigte ZERF-Aktionen werden seriell übertragen …")
        worker = SyncExecuteWorker(
            self._web_config(),
            username,
            password,
            plan,
            self.blocks,
            self.service.storage.root_dir,
            self,
        )
        self.sync_worker = worker
        worker.completed.connect(self._sync_execution_completed)
        worker.failed.connect(self._sync_failed)
        worker.start()

    def _sync_execution_completed(self, result_obj: object) -> None:
        self._finish_sync_worker()
        items = getattr(result_obj, "items", ())
        successes = sum(bool(item.success) for item in items)
        failures = len(items) - successes
        details = "\n".join(
            f"• {item.local_block_id}: {item.message}" for item in items
        ) or "Keine Schreibaktion war erforderlich."
        if failures:
            QMessageBox.warning(
                self,
                "ZERF-Synchronisation",
                f"{successes} erfolgreich, {failures} fehlgeschlagen.\n\n{details}",
            )
        else:
            QMessageBox.information(
                self,
                "ZERF-Synchronisation",
                f"{successes} Einträge erfolgreich verifiziert.\n\n{details}",
            )
        self.web_connection_label.setText(
            f"Letzte Synchronisation: {successes} bestätigt, {failures} Fehler"
        )

    def _sync_failed(self, message: str) -> None:
        self._finish_sync_worker()
        self.web_connection_label.setText(f"Fehler: {message}")
        QMessageBox.warning(self, "Messerli Web", message)

    def _finish_sync_worker(self) -> None:
        worker = self.sync_worker
        self.sync_worker = None
        if worker is not None:
            worker.wait(1000)
            worker.deleteLater()
        self._set_sync_busy(False, "bereit")

    def _set_sync_busy(self, busy: bool, status: str) -> None:
        self._set_status(status)
        if hasattr(self, "load_zerf_button"):
            no_background_worker = self.background_sync_worker is None
            self.load_zerf_button.setEnabled(not busy and no_background_worker)
            self.delete_zerf_button.setEnabled(not busy and no_background_worker)
            self.sync_preview_button.setEnabled(
                not busy and no_background_worker and bool(self.blocks)
            )
            self.web_settings_button.setEnabled(not busy and no_background_worker)
            self._refresh_background_controls()

    def _lunch_expenses_checkbox_changed(self, _state: int) -> None:
        if self._updating_lunch_expenses_checkbox:
            return
        self._lunch_expenses_manual_override = True
        self._show_lunch_expenses_warning()

    def _update_lunch_expenses_checkbox(self) -> None:
        if self._lunch_expenses_manual_override:
            return
        self._updating_lunch_expenses_checkbox = True
        try:
            self.lunch_expenses_checkbox.setChecked(
                self._should_include_lunch_expenses()
            )
        finally:
            self._updating_lunch_expenses_checkbox = False
        self._maybe_show_lunch_expenses_distance_notice()

    def _should_include_lunch_expenses(self) -> bool:
        return (
            self._longest_drive_duration_minutes()
            >= self.LUNCH_EXPENSE_AUTO_MIN_DRIVE_MINUTES
            and self._has_lunch_break()
        )

    def _longest_drive_duration_minutes(self) -> int:
        longest_duration = 0
        for block in self.blocks:
            if block.block_type != BLOCK_TYPE_WORK or block.remark != "Fahrt":
                continue
            try:
                longest_duration = max(longest_duration, block.duration_minutes)
            except ValueError:
                continue
        return longest_duration

    def _has_lunch_break(self) -> bool:
        return any(
            block.block_type == BLOCK_TYPE_BREAK and block.remark == "Mittag"
            for block in self.blocks
        )

    def _maybe_show_lunch_expenses_distance_notice(self) -> None:
        if self._lunch_expenses_distance_notice_shown or not self._has_lunch_break():
            return
        longest_drive = self._longest_drive_duration_minutes()
        if not (
            self.LUNCH_EXPENSE_PROMPT_MIN_DRIVE_MINUTES
            <= longest_drive
            < self.LUNCH_EXPENSE_AUTO_MIN_DRIVE_MINUTES
        ):
            return

        self._lunch_expenses_distance_notice_shown = True
        self._set_lunch_expenses_notice(
            (
                f"⚠ Eine einzelne Fahrt dauert {longest_drive} Minuten. Bitte prüfe, "
                "ob die zurückgelegte Distanz für Mittagsspesen ausreicht, und aktiviere "
                "den Haken gegebenenfalls manuell."
            ),
            prominent=True,
            duration_ms=8000,
        )

    def _show_lunch_expenses_warning(self) -> None:
        message = ""
        if self.lunch_expenses_checkbox.isChecked():
            if not self._has_lunch_break():
                message = (
                    "Mittagspesen ist aktiviert, aber es wurde kein Mittag-Block "
                    "gefunden."
                )
            elif (
                self._longest_drive_duration_minutes()
                < self.LUNCH_EXPENSE_PROMPT_MIN_DRIVE_MINUTES
            ):
                message = (
                    "Mittagspesen ist aktiviert, aber keine einzelne Fahrt dauert "
                    "mindestens 30 Minuten!"
                )
        if message:
            self._set_lunch_expenses_notice(message)

    def _fill_productive_difference_now(self) -> None:
        if self._append_productive_difference_compensation_block():
            self._set_status("Kompensation ergänzt")

    def _create_block_from_drag(self, start_time: str, end_time: str) -> None:
        block = TimeBlock(
            date=self.current_date,
            start_time=start_time,
            end_time=end_time,
            block_type="work",
            project_number=self.preferences.last_project_number,
            remark=self.preferences.last_work_remark,
        )
        dialog = BlockEditorDialog(
            block,
            self.templates,
            self.preferences,
            is_new=True,
            parent=self,
            remote_cost_types=self.remote_cost_types,
        )
        if dialog.exec() and dialog.result_block:
            self.blocks.append(dialog.result_block)
            self._remember_preferences(dialog.result_block)
            self._persist_current_day()
            self._refresh_lists()

    def _edit_block(self, block_id: str) -> None:
        block = self._find_block(block_id)
        if block is None:
            return
        dialog = BlockEditorDialog(
            block,
            self.templates,
            self.preferences,
            is_new=False,
            parent=self,
            remote_cost_types=self.remote_cost_types,
        )
        if not dialog.exec():
            return

        if dialog.result_action == "delete":
            self.blocks = [item for item in self.blocks if item.id != block_id]
        elif dialog.result_action == "split" and dialog.result_block:
            self._split_block(dialog.result_block)
        elif dialog.result_action == "save" and dialog.result_block:
            self.blocks = [
                dialog.result_block if item.id == block_id else item
                for item in self.blocks
            ]
            self._remember_preferences(dialog.result_block)

        self._persist_current_day()
        self._refresh_lists()

    def _move_or_resize_block(
        self, block_id: str, start_time: str, end_time: str
    ) -> None:
        block = self._find_block(block_id)
        if block is None:
            return
        updated = replace(block, start_time=start_time, end_time=end_time)
        self.blocks = [updated if item.id == block_id else item for item in self.blocks]
        self._persist_current_day()
        self._refresh_lists()

    def _handle_timeline_action(self, action: str, block_id: str) -> None:
        block = self._find_block(block_id)
        if block is None:
            return
        if action == "delete":
            self.blocks = [item for item in self.blocks if item.id != block_id]
        elif action == "split":
            self._split_block(block)
        self._persist_current_day()
        self._refresh_lists()

    def _split_block(self, block: TimeBlock) -> None:
        try:
            first, second = self.service.split_block(block)
        except ValueError as exc:
            QMessageBox.warning(self, "Block teilen", str(exc))
            return
        self.blocks = [item for item in self.blocks if item.id != block.id]
        self.blocks.extend([first, second])

    def _templates_updated(self, templates: list[ProjectTemplate]) -> None:
        self.templates = templates
        self.service.save_templates(templates)
        self.service.sync_project_badge_assignments(self.templates, self.preferences)
        self.service.save_preferences(self.preferences)
        self.timeline.set_templates(templates)
        self.timeline.set_project_badge_assignments(
            self.preferences.project_badge_assignments
        )
        self._refresh_lists()
        logger.info("Updated %s templates", len(templates))

    def _check_for_updates_in_background(self) -> None:
        self._start_update_check(manual=False)

    def _check_for_updates_manually(self) -> None:
        self._start_update_check(manual=True)

    def _start_update_check(self, manual: bool) -> None:
        if self.updater is None:
            if manual:
                QMessageBox.information(
                    self,
                    "Updates",
                    "Für diese App ist noch kein Update-Service konfiguriert.",
                )
            return
        if (
            self.update_check_worker is not None
            and self.update_check_worker.isRunning()
        ):
            if manual:
                QMessageBox.information(
                    self,
                    "Updates",
                    "Die Update-Prüfung läuft bereits.",
                )
            return

        if manual:
            self._set_status("Prüfe auf Updates ...")
        self.update_button.setEnabled(False)
        self.update_check_worker = UpdateCheckWorker(self.updater, manual, self)
        self.update_check_worker.completed.connect(self._handle_update_check_result)
        self.update_check_worker.finished.connect(self._cleanup_update_check_worker)
        self.update_check_worker.start()

    def _handle_update_check_result(self, result_obj: object, manual: bool) -> None:
        if not isinstance(result_obj, UpdateCheckResult):
            return
        result = result_obj

        if result.error:
            if manual:
                self._set_status("Update-Prüfung fehlgeschlagen")
                QMessageBox.warning(self, "Updates", result.error)
            else:
                logger.warning("Background update check failed: %s", result.error)
            return

        if not result.update_available or result.update is None:
            if manual:
                self._set_status("App ist aktuell")
                QMessageBox.information(
                    self,
                    "Updates",
                    f"Es ist keine neuere Version als v{__version__} verfügbar.",
                )
            else:
                logger.info("No newer version available")
            return

        update = result.update
        if not manual and self.preferences.skipped_update_version == update.version:
            logger.info(
                "Skipped update %s because user ignored it earlier", update.version
            )
            return

        self.pending_update = update
        self._show_update_prompt(update, manual)

    def _cleanup_update_check_worker(self) -> None:
        self.update_check_worker = None
        if self.update_download_worker is None:
            self.update_button.setEnabled(self.updater is not None)

    def _show_update_prompt(self, update: AppUpdate, manual: bool) -> None:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Update verfügbar")
        dialog.setIcon(QMessageBox.Information)
        dialog.setText(
            f"Version {update.version} ist verfügbar.\n\n"
            "Der Installer wird direkt aus GitHub Releases heruntergeladen."
        )
        dialog.setInformativeText(
            "Nach dem Download startet das Setup und die App wird beendet."
        )
        if update.notes:
            dialog.setDetailedText(update.notes)

        install_button = dialog.addButton("Jetzt aktualisieren", QMessageBox.AcceptRole)
        later_button = dialog.addButton("Später", QMessageBox.RejectRole)
        skip_button = None
        if not manual:
            skip_button = dialog.addButton(
                "Diese Version überspringen",
                QMessageBox.DestructiveRole,
            )
        dialog.setDefaultButton(install_button)
        dialog.exec()

        clicked = dialog.clickedButton()
        if clicked == install_button:
            self.preferences.skipped_update_version = ""
            self.service.save_preferences(self.preferences)
            self._download_update(update)
            return
        if skip_button is not None and clicked == skip_button:
            self.preferences.skipped_update_version = update.version
            self.service.save_preferences(self.preferences)
            self._set_status(f"Update {update.version} übersprungen")
            return
        if clicked == later_button and manual:
            self._set_status("Update später")

    def _download_update(self, update: AppUpdate) -> None:
        if self.updater is None:
            return
        if (
            self.update_download_worker is not None
            and self.update_download_worker.isRunning()
        ):
            QMessageBox.information(
                self,
                "Update",
                "Ein Update wird bereits heruntergeladen.",
            )
            return

        self.pending_update = update
        self.update_button.setEnabled(False)
        self.update_progress_dialog = QProgressDialog(
            "Installer wird von GitHub Releases heruntergeladen ...",
            "",
            0,
            0,
            self,
        )
        self.update_progress_dialog.setWindowTitle("Update herunterladen")
        self.update_progress_dialog.setAutoClose(False)
        self.update_progress_dialog.setAutoReset(False)
        self.update_progress_dialog.setCancelButton(None)
        self.update_progress_dialog.setMinimumDuration(0)
        self.update_progress_dialog.setWindowModality(Qt.WindowModal)
        self.update_progress_dialog.show()

        self.update_download_worker = UpdateDownloadWorker(self.updater, update, self)
        self.update_download_worker.progress_changed.connect(
            self._update_download_progress
        )
        self.update_download_worker.completed.connect(self._update_download_completed)
        self.update_download_worker.failed.connect(self._update_download_failed)
        self.update_download_worker.finished.connect(
            self._cleanup_update_download_worker
        )
        self.update_download_worker.start()

    def _update_download_progress(self, downloaded: int, total: int) -> None:
        if self.update_progress_dialog is None:
            return
        if total > 0:
            self.update_progress_dialog.setRange(0, total)
            self.update_progress_dialog.setValue(downloaded)
            self.update_progress_dialog.setLabelText(
                "Installer wird von GitHub Releases heruntergeladen ...\n"
                f"{self._format_megabytes(downloaded)} / {self._format_megabytes(total)}"
            )
            return
        self.update_progress_dialog.setRange(0, 0)

    def _update_download_completed(self, installer_path: str) -> None:
        if self.update_progress_dialog is not None:
            self.update_progress_dialog.close()
            self.update_progress_dialog = None
        if self.updater is None:
            return

        QMessageBox.information(
            self,
            "Update bereit",
            "Der Installer wurde heruntergeladen. Nach dem Schliessen dieses Dialogs "
            "startet das Setup und die App beendet sich.",
        )

        try:
            self.updater.launch_installer(Path(installer_path))
        except UpdateError as exc:
            QMessageBox.critical(self, "Update", str(exc))
            self._set_status("Installer konnte nicht gestartet werden")
            return

        self._set_status("Update wird installiert")
        QTimer.singleShot(0, QApplication.instance().quit)

    def _update_download_failed(self, message: str) -> None:
        if self.update_progress_dialog is not None:
            self.update_progress_dialog.close()
            self.update_progress_dialog = None
        self._set_status("Update-Download fehlgeschlagen")
        QMessageBox.critical(self, "Update", message)

    def _cleanup_update_download_worker(self) -> None:
        self.update_download_worker = None
        if self.update_progress_dialog is not None:
            self.update_progress_dialog.close()
            self.update_progress_dialog = None
        self.update_button.setEnabled(
            self.updater is not None and self.update_check_worker is None
        )

    @staticmethod
    def _format_megabytes(size_in_bytes: int) -> str:
        return f"{size_in_bytes / (1024 * 1024):.1f} MB"

    def _prepare_fill(self) -> None:
        issues = self.service.validate_day(self.blocks)
        blocking_issues = self._blocking_validation_issues(issues)
        if blocking_issues:
            QMessageBox.warning(
                self,
                "Validierung",
                "\n".join(issue.message for issue in blocking_issues),
            )
            return
        gap_warnings = self._gap_validation_issues(issues)
        if gap_warnings:
            QMessageBox.warning(
                self,
                "Validierung",
                "\n".join(issue.message for issue in gap_warnings),
            )

        fill_decision = self._confirm_negative_productive_difference()
        if fill_decision == "cancel":
            return
        if fill_decision == "add_compensation" and not (
            self._append_productive_difference_compensation_block()
        ):
            return

        self.pending_steps = build_steps_for_blocks(
            self.blocks,
            include_lunch_expenses=self.lunch_expenses_checkbox.isChecked(),
        )
        message = self._fill_target_instructions()
        confirmed, target_window = self._confirm_fill_target(message)
        if not confirmed:
            return

        self.countdown_remaining = max(1, self.preferences.countdown_seconds)
        self.fill_button.setEnabled(False)
        self.lunch_expenses_checkbox.setEnabled(False)
        self._set_status(f"Countdown läuft: {self.countdown_remaining}")
        self.countdown_timer.start(1000)
        if target_window is not None:
            QTimer.singleShot(50, lambda: self._restore_external_window(target_window))

    @staticmethod
    def _blocking_validation_issues(issues):
        return [issue for issue in issues if issue.code != "gap"]

    @staticmethod
    def _gap_validation_issues(issues):
        return [issue for issue in issues if issue.code == "gap"]

    def _confirm_negative_productive_difference(self) -> str:
        summary = self.service.productive_time_summary(self.current_date, self.blocks)
        if summary.difference_minutes >= 0:
            return "fill"

        difference = format_duration_minutes(
            abs(summary.difference_minutes), include_sign=False
        )
        message_box = QMessageBox(self)
        message_box.setWindowTitle("Produktivzeit nicht erreicht")
        message_box.setIcon(QMessageBox.Warning)
        message_box.setText(
            f"Es fehlen noch {difference} Produktivzeit.\n\n"
            "Soll die fehlende Zeit nach dem letzten Eintrag als "
            "Überzeit-Kompensation aufgefüllt werden?\n\n"
            "Danach wird die Eingabe in Messerli gestartet. Bei Abbrechen wird "
            "nichts ausgefüllt."
        )
        yes_button = message_box.addButton("Auffüllen", QMessageBox.AcceptRole)
        no_button = message_box.addButton("Ohne Auffüllen", QMessageBox.AcceptRole)
        cancel_button = message_box.addButton("Abbrechen", QMessageBox.RejectRole)
        message_box.setDefaultButton(cancel_button)
        message_box.setEscapeButton(cancel_button)
        message_box.exec()

        clicked_button = message_box.clickedButton()
        if clicked_button == yes_button:
            return "add_compensation"
        if clicked_button == no_button:
            return "fill"
        return "cancel"

    def _append_productive_difference_compensation_block(self) -> bool:
        summary = self.service.productive_time_summary(self.current_date, self.blocks)
        missing_minutes = abs(summary.difference_minutes)
        if missing_minutes <= 0:
            return True

        try:
            start_minutes = max(block.end_minutes for block in self.blocks)
        except ValueError:
            return True

        end_minutes = start_minutes + missing_minutes
        if end_minutes > 24 * 60:
            QMessageBox.critical(
                self,
                "Kompensation nicht möglich",
                "Der automatische Kompensationsblock würde über 24:00 hinausgehen.\n\n"
                "Bitte die Zeiten manuell prüfen.",
            )
            return False

        compensation_block = TimeBlock(
            date=self.current_date,
            start_time=minutes_to_time_text(start_minutes),
            end_time=minutes_to_time_text(end_minutes),
            block_type=BLOCK_TYPE_COMPENSATION,
            remark=COMPENSATION_REMARK,
        )
        self.blocks.append(compensation_block)
        self._persist_current_day()
        self._refresh_lists()
        return True

    def _countdown_tick(self) -> None:
        self.countdown_remaining -= 1
        if self.countdown_remaining > 0:
            self._set_status(f"Countdown läuft: {self.countdown_remaining}")
            return
        self.countdown_timer.stop()
        self._start_automation()

    def _start_automation(self) -> None:
        self.worker = AutomationWorker(
            self.pending_steps, typing_interval=self.preferences.typing_interval
        )
        self.worker.status_changed.connect(self._set_status)
        self.worker.completed.connect(self._automation_completed)
        self.worker.finished.connect(self._cleanup_worker)
        self.worker.start()

    def _automation_completed(self, success: bool, message: str) -> None:
        self._set_status(message)
        if success:
            QMessageBox.information(
                self, "Automation", "Die Einträge wurden abgeschlossen."
            )
        elif message == "abgebrochen":
            QMessageBox.warning(self, "Automation", "Die Eingabe wurde abgebrochen.")
        else:
            QMessageBox.critical(self, "Automation", message)

    def _cleanup_worker(self) -> None:
        self.worker = None
        self._refresh_lists()

    def _scroll_timeline_to_default_hour(self) -> None:
        target_minutes = TIMELINE_DEFAULT_VISIBLE_HOUR * 60
        target_y = self.timeline.y_position_for_minutes(target_minutes)
        self.timeline_scroll.verticalScrollBar().setValue(
            max(0, target_y - self.timeline.top_padding)
        )

    def _confirm_fill_target(self, message: str) -> tuple[bool, int | None]:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Ausfüllen vorbereiten")
        dialog.setIcon(QMessageBox.Question)
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.Ok | QMessageBox.Cancel)
        dialog.setDefaultButton(QMessageBox.Ok)
        dialog.button(QMessageBox.Ok).setText("Manuell starten")
        dialog.button(QMessageBox.Cancel).setText("Abbrechen")

        tracked_window: dict[str, int | None] = {"handle": None}
        auto_confirmed = {"value": False}
        tracker = QTimer(dialog)
        tracker.setInterval(150)

        def capture_external_window() -> None:
            if auto_confirmed["value"]:
                return
            window_handle = get_foreground_window_handle()
            if window_handle is None or is_current_process_window(window_handle):
                return
            tracked_window["handle"] = window_handle
            auto_confirmed["value"] = True
            dialog.done(QMessageBox.Ok)

        tracker.timeout.connect(capture_external_window)
        dialog.finished.connect(tracker.stop)
        tracker.start()

        confirmed = dialog.exec() == QMessageBox.Ok
        return confirmed, tracked_window["handle"]

    @staticmethod
    def _fill_target_instructions() -> str:
        return (
            "Bitte das erste leere Auftragsfeld in Messerli anklicken.\n\n"
            "Danach startet das Ausfüllen automatisch.\n\n"
            "Falls nichts passiert: „Manuell starten“ wählen und das Feld "
            "während des Countdowns anklicken.\n\n"
            "ESC bricht den Vorgang ab."
        )

    def _restore_external_window(self, window_handle: int) -> None:
        if activate_window(window_handle):
            logger.info("Restored focus to external window %s", window_handle)
            return
        logger.info("Could not restore focus to external window %s", window_handle)

    def _remember_preferences(self, block: TimeBlock) -> None:
        if block.block_type == "work":
            self.preferences.last_project_number = block.project_number
            self.preferences.last_work_remark = block.remark

    def _copy_current_day(self) -> None:
        if not self.blocks:
            QMessageBox.information(
                self,
                "Diesen Tag kopieren",
                "Für diesen Tag wurden keine Einträge gefunden.",
            )
            return
        self._copied_day_blocks = self._clone_blocks_for_date(
            self.blocks,
            self.current_date,
        )
        self._copied_day_source_date = self.current_date
        self._update_copy_paste_actions()
        self._set_day_action_status(
            f"{len(self._copied_day_blocks)} Einträge von "
            f"{self._format_day_label(self.current_date)} kopiert"
        )

    def _paste_copied_day(self) -> None:
        if not self._copied_day_blocks:
            return
        if not self._confirm_day_overwrite("Einfügen"):
            return
        self._replace_current_day_blocks(self._copied_day_blocks)
        source_label = (
            self._format_day_label(self._copied_day_source_date)
            if self._copied_day_source_date
            else "Zwischenablage"
        )
        self._set_day_action_status(f"Einträge von {source_label} eingefügt")

    def _paste_previous_day(self) -> None:
        current = date.fromisoformat(self.current_date)
        previous = (current - timedelta(days=1)).isoformat()
        previous_blocks = self.service.load_day(previous)
        if not previous_blocks:
            QMessageBox.information(
                self,
                "Vortag einfügen",
                "Für den Vortag wurden keine Einträge gefunden.",
            )
            return
        if not self._confirm_day_overwrite("Vortag einfügen"):
            return
        self._replace_current_day_blocks(previous_blocks)
        self._set_day_action_status("Vortag eingefügt")

    def _update_copy_paste_actions(self) -> None:
        self.paste_day_action.setEnabled(bool(self._copied_day_blocks))

    def _confirm_day_overwrite(self, title: str) -> bool:
        if not self.blocks:
            return True
        return (
            QMessageBox.question(
                self,
                title,
                "Dieser Tag enthält bereits Einträge und wird überschrieben.",
                QMessageBox.Ok | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            == QMessageBox.Ok
        )

    def _replace_current_day_blocks(self, source_blocks: list[TimeBlock]) -> None:
        self.blocks = self._clone_blocks_for_date(source_blocks, self.current_date)
        self._persist_current_day()
        self._refresh_lists()

    def _clone_blocks_for_date(
        self, source_blocks: list[TimeBlock], target_date: str
    ) -> list[TimeBlock]:
        return [
            TimeBlock(
                date=target_date,
                start_time=block.start_time,
                end_time=block.end_time,
                block_type=block.block_type,
                project_number=block.project_number,
                remark=block.remark,
                custom_remark=block.custom_remark,
            )
            for block in source_blocks
        ]

    def _format_day_label(self, day: str) -> str:
        qdate = QDate.fromString(day, "yyyy-MM-dd")
        if qdate.isValid():
            return qdate.toString("dd.MM.yyyy")
        return day

    def _copy_previous_day(self) -> None:
        current = date.fromisoformat(self.current_date)
        previous = (current - timedelta(days=1)).isoformat()
        previous_blocks = self.service.load_day(previous)
        if not previous_blocks:
            QMessageBox.information(
                self,
                "Vortag kopieren",
                "Für den Vortag wurden keine Einträge gefunden.",
            )
            return
        self.blocks = [
            TimeBlock(
                date=self.current_date,
                start_time=block.start_time,
                end_time=block.end_time,
                block_type=block.block_type,
                project_number=block.project_number,
                remark=block.remark,
                custom_remark=block.custom_remark,
            )
            for block in previous_blocks
        ]
        self._persist_current_day()
        self._refresh_lists()
        self._set_status("bereit")

    def _find_block(self, block_id: str) -> TimeBlock | None:
        return next((item for item in self.blocks if item.id == block_id), None)

    def _position_day_action_status(self) -> None:
        if not self.day_action_status_label.isVisible():
            return
        button_bottom_right = self.copy_paste_button.mapTo(
            self,
            self.copy_paste_button.rect().bottomRight(),
        )
        x = button_bottom_right.x() - self.day_action_status_label.width()
        x = max(
            12,
            min(
                x,
                self.width() - self.day_action_status_label.width() - 12,
            ),
        )
        y = button_bottom_right.y() + 6
        self.day_action_status_label.move(x, y)

    def _position_lunch_expenses_notice(self) -> None:
        if not self.lunch_expenses_notice_label.isVisible():
            return
        checkbox_bottom_left = self.lunch_expenses_checkbox.mapTo(
            self,
            self.lunch_expenses_checkbox.rect().bottomLeft(),
        )
        checkbox_top_left = self.lunch_expenses_checkbox.mapTo(
            self,
            self.lunch_expenses_checkbox.rect().topLeft(),
        )
        x = max(
            12,
            min(
                checkbox_bottom_left.x(),
                self.width() - self.lunch_expenses_notice_label.width() - 12,
            ),
        )
        y = checkbox_bottom_left.y() + 8
        if y + self.lunch_expenses_notice_label.height() > self.height() - 12:
            y = checkbox_top_left.y() - self.lunch_expenses_notice_label.height() - 8
        y = max(12, y)
        self.lunch_expenses_notice_label.move(x, y)

    def _set_day_action_status(self, message: str) -> None:
        self.day_action_status_label.setText(message)
        self.day_action_status_label.adjustSize()
        self.day_action_status_label.setVisible(bool(message))
        if message:
            self._position_day_action_status()
            self.day_action_status_label.raise_()
            self.day_action_status_timer.start(3500)
        else:
            self.day_action_status_timer.stop()

    def _set_lunch_expenses_notice(
        self, message: str, *, prominent: bool = False, duration_ms: int = 3500
    ) -> None:
        self.lunch_expenses_notice_label.setProperty("prominent", prominent)
        self.lunch_expenses_notice_label.style().unpolish(
            self.lunch_expenses_notice_label
        )
        self.lunch_expenses_notice_label.style().polish(
            self.lunch_expenses_notice_label
        )
        self.lunch_expenses_notice_label.setText(message)
        self.lunch_expenses_notice_label.adjustSize()
        self.lunch_expenses_notice_label.setVisible(bool(message))
        if message:
            self._position_lunch_expenses_notice()
            self.lunch_expenses_notice_label.raise_()
            self.lunch_expenses_notice_timer.start(duration_ms)
        else:
            self.lunch_expenses_notice_timer.stop()

    def _set_status(self, message: str) -> None:
        self.status_label.setText(message)
