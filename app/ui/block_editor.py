from __future__ import annotations

from datetime import date
from PySide6.QtCore import QPoint, QRect, QSize, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QFontMetrics, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.constants import (
    BLOCK_TYPE_BREAK,
    BLOCK_TYPE_COMPENSATION,
    BLOCK_TYPE_WORK,
    BREAK_COST_TYPE_CODE,
    BREAK_REMARKS,
    COMPENSATION_REMARK,
    COMPENSATION_REMARKS,
    COMPENSATION_COST_TYPE_CODE,
    GENERAL_WORK_REMARK,
    MAX_FAVORITE_PROJECTS,
    SLOT_MINUTES,
    WORK_REMARKS,
    WORK_COST_TYPES,
    WORK_COST_TYPE_LABELS,
)
from app.integrations.messerli_web.models import RemoteCostType
from app.models.preferences import AppPreferences
from app.models.project_template import ProjectTemplate
from app.models.time_block import TimeBlock
from app.ui.responsive import target_window_height
from app.utils.time_utils import minutes_to_time_text, parse_time_text
from app.utils.paths import get_bundle_dir


class QuarterHourTimeComboBox(QComboBox):
    """Quarter-hour selector with optional 24:00 end-of-day entry."""

    def __init__(
        self, include_day_end: bool = False, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setEditable(False)
        for total_minutes in range(0, 24 * 60, SLOT_MINUTES):
            self.addItem(minutes_to_time_text(total_minutes))
        if include_day_end:
            self.addItem("24:00")

    def time_text(self) -> str:
        return self.currentText()

    def set_time_text(self, value: str) -> None:
        index = self.findText(value)
        if index < 0:
            raise ValueError(f"Ungültige Zeit für Auswahl: {value}")
        self.setCurrentIndex(index)


class FlowLayout(QLayout):
    """A simple left-to-right wrapping layout for variable-width controls."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(8)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective_rect = rect.adjusted(
            margins.left(),
            margins.top(),
            -margins.right(),
            -margins.bottom(),
        )
        x = effective_rect.x()
        y = effective_rect.y()
        line_height = 0
        max_x = effective_rect.right()

        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width()
            if line_height > 0 and next_x > max_x + 1:
                x = effective_rect.x()
                y += line_height + self.spacing()
                next_x = x + hint.width()
                line_height = 0

            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))

            x = next_x + self.spacing()
            line_height = max(line_height, hint.height())

        if not self._items:
            return margins.top() + margins.bottom()
        return y + line_height - rect.y() + margins.bottom()


class BlockEditorDialog(QDialog):
    CONTENT_HEIGHT_BUFFER = 16

    def __init__(
        self,
        block: TimeBlock,
        templates: list[ProjectTemplate],
        preferences: AppPreferences,
        is_new: bool,
        parent=None,
        remote_cost_types: list[RemoteCostType] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(
            "Zeitblock bearbeiten" if not is_new else "Zeitblock anlegen"
        )
        self.block = TimeBlock.from_dict(block.to_dict())
        self.templates = templates
        self.preferences = preferences
        self.is_new = is_new
        self.remote_cost_types = list(remote_cost_types or [])
        self._dynamic_cost_types_by_label: dict[str, str] = {}
        self.result_action = "save"
        self.result_block: TimeBlock | None = None
        self._remark_buttons: dict[str, QPushButton] = {}
        self._block_type_buttons: dict[str, QPushButton] = {}
        self._favorite_project_buttons: dict[str, QPushButton] = {}
        self._remark_sections: dict[str, list[QWidget]] = {
            BLOCK_TYPE_WORK: [],
            BLOCK_TYPE_BREAK: [],
            BLOCK_TYPE_COMPENSATION: [],
        }
        self._selected_remark = self.block.remark
        self._selected_remark_by_type: dict[str, str] = {}
        self._active_block_type: str | None = None
        self._remark_group_widgets: dict[str, QWidget] = {}
        self.dynamic_cost_types_toggle: QToolButton | None = None
        self.dynamic_cost_types_widget: QWidget | None = None
        self.custom_remark_edit: QLineEdit | None = None
        self.comment_edit: QLineEdit | None = None
        self.comment_row: QWidget | None = None
        self.custom_remark_row: QWidget | None = None
        self.remark_section_widget: QWidget | None = None

        self._build_ui()
        self._load_initial_state()

    def _build_ui(self) -> None:
        self.setObjectName("BlockEditorDialog")
        self.setMinimumSize(360, 360)
        self.setMaximumWidth(740)
        self.setStyleSheet(self._dialog_stylesheet())

        dialog_layout = QVBoxLayout(self)
        dialog_layout.setContentsMargins(0, 0, 0, 0)
        dialog_layout.setSpacing(0)

        self.content_scroll = QScrollArea()
        self.content_scroll.setObjectName("DialogScroll")
        self.content_scroll.setWidgetResizable(True)
        self.content_scroll.setFrameShape(QFrame.NoFrame)
        self.content_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        dialog_layout.addWidget(self.content_scroll, stretch=1)

        self.content_widget = QWidget()
        self.content_widget.setObjectName("PanelSurface")
        self.content_scroll.setWidget(self.content_widget)

        main_layout = QVBoxLayout(self.content_widget)
        main_layout.setSizeConstraint(QLayout.SetDefaultConstraint)
        main_layout.setContentsMargins(18, 14, 18, 12)
        main_layout.setSpacing(12)

        main_layout.addWidget(self._build_header())
        main_layout.addWidget(self._create_divider())

        self.block_type_combo = QComboBox()
        self.block_type_combo.hide()
        self.block_type_combo.addItem("Normal", BLOCK_TYPE_WORK)
        self.block_type_combo.addItem("Pause", BLOCK_TYPE_BREAK)
        self.block_type_combo.addItem("Kompensation", BLOCK_TYPE_COMPENSATION)
        main_layout.addWidget(self.block_type_combo)

        type_area = QWidget()
        type_area.setObjectName("PanelSurface")
        type_area_layout = QVBoxLayout(type_area)
        type_area_layout.setContentsMargins(0, 0, 0, 0)
        type_area_layout.setSpacing(10)
        type_area_layout.addWidget(self._create_section_label("Typ"))
        self.type_selector_widget = self._build_type_selector()
        type_area_layout.addWidget(self.type_selector_widget)
        main_layout.addWidget(type_area)

        self.project_time_widget = QWidget()
        self.project_time_widget.setObjectName("PanelSurface")
        self.project_time_layout = QBoxLayout(
            QBoxLayout.LeftToRight,
            self.project_time_widget,
        )
        self.project_time_layout.setContentsMargins(0, 0, 0, 0)
        self.project_time_layout.setSpacing(18)

        self.project_area = QWidget()
        self.project_area.setObjectName("PanelSurface")
        project_area_layout = QVBoxLayout(self.project_area)
        project_area_layout.setContentsMargins(0, 0, 0, 0)
        project_area_layout.setSpacing(10)
        self.project_section_label = self._create_section_label("Projekt")
        self.project_section_widget = self._build_project_section()
        self.no_project_field = QLineEdit("Kein Projekt erforderlich")
        self.no_project_field.setObjectName("UnavailableProjectField")
        self.no_project_field.setReadOnly(True)
        self.no_project_field.setEnabled(False)
        self.no_project_field.setFocusPolicy(Qt.NoFocus)
        project_area_layout.addWidget(self.project_section_label)
        project_area_layout.addWidget(self.project_section_widget)
        project_area_layout.addWidget(self.no_project_field)
        project_area_layout.addStretch()

        self.time_area = QWidget()
        self.time_area.setObjectName("PanelSurface")
        time_area_layout = QVBoxLayout(self.time_area)
        time_area_layout.setContentsMargins(0, 0, 0, 0)
        time_area_layout.setSpacing(10)
        self.time_section_label = self._create_section_label("Zeit")
        time_area_layout.addWidget(self.time_section_label)
        self.time_section_widget = self._build_time_section()
        time_area_layout.addWidget(self.time_section_widget)
        time_area_layout.addStretch()

        self.project_time_layout.addWidget(self.project_area, stretch=1)
        self.project_time_layout.addWidget(self.time_area, stretch=1)
        main_layout.addWidget(self.project_time_widget)
        main_layout.addWidget(self._create_divider())

        self._details_layout_mode = ""

        self.remark_area = QWidget()
        self.remark_area.setObjectName("PanelSurface")
        remark_area_layout = QVBoxLayout(self.remark_area)
        remark_area_layout.setContentsMargins(0, 0, 0, 0)
        remark_area_layout.setSpacing(10)
        self.remark_section_label = self._create_section_label("Bemerkungen")
        self.remark_section_widget = self._build_remark_section()
        remark_area_layout.addWidget(self.remark_section_label)
        remark_area_layout.addWidget(self.remark_section_widget)
        remark_area_layout.addStretch()

        main_layout.addWidget(self.remark_area)

        main_layout.addStretch()

        self.footer_widget = QWidget()
        self.footer_widget.setObjectName("DialogFooter")
        footer_layout = QVBoxLayout(self.footer_widget)
        footer_layout.setContentsMargins(18, 8, 18, 12)
        footer_layout.setSpacing(8)
        footer_layout.addWidget(self._create_divider())
        footer_layout.addLayout(self._build_footer())
        dialog_layout.addWidget(self.footer_widget)

        self.project_combo.activated.connect(self._apply_template_selection)
        self.project_combo.editTextChanged.connect(self._update_project_button_state)
        self.block_type_combo.currentIndexChanged.connect(self._update_ui_for_type)
        self.start_edit.currentTextChanged.connect(self._update_duration_badge)
        self.end_edit.currentTextChanged.connect(self._update_duration_badge)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_form_layout()

    def _update_form_layout(self) -> None:
        if not hasattr(self, "project_time_layout") or not hasattr(
            self, "work_remark_groups_layout"
        ):
            return
        mode = "horizontal" if self.width() >= 650 else "vertical"
        if mode == self._details_layout_mode:
            return
        direction = (
            QBoxLayout.LeftToRight
            if mode == "horizontal"
            else QBoxLayout.TopToBottom
        )
        self.project_time_layout.setDirection(direction)
        self.work_remark_groups_layout.setDirection(direction)
        self._details_layout_mode = mode

    def _load_initial_state(self) -> None:
        if self.block.project_number:
            self._set_project_combo_text(self.block.project_number)
        elif self.preferences.last_project_number:
            self._set_project_combo_text(self.preferences.last_project_number)

        initial_type = (
            self.block.block_type
            if self.block.block_type
            in {BLOCK_TYPE_WORK, BLOCK_TYPE_BREAK, BLOCK_TYPE_COMPENSATION}
            else BLOCK_TYPE_WORK
        )
        self.block_type_combo.setCurrentIndex(
            self.block_type_combo.findData(initial_type)
        )
        if (
            not self._selected_remark
            and self.preferences.last_work_remark
            and initial_type == BLOCK_TYPE_WORK
        ):
            self._selected_remark = self.preferences.last_work_remark

        self._update_ui_for_type()
        self._update_duration_badge()
        if self._selected_remark:
            self._select_remark(self._selected_remark)
        self._fit_to_available_screen()

    def _fit_to_available_screen(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        available = (
            screen.availableGeometry()
            if screen is not None
            else QRect(0, 0, 800, 800)
        )
        target_width = min(720, max(360, available.width() - 48))
        self.resize(target_width, 560)
        self._update_form_layout()
        self._resize_to_content_height()

    def _resize_to_content_height(self) -> None:
        if not hasattr(self, "content_widget") or not hasattr(self, "footer_widget"):
            return
        screen = self.screen() or QApplication.primaryScreen()
        available_height = (
            screen.availableGeometry().height() if screen is not None else 800
        )
        content_layout = self.content_widget.layout()
        content_layout.invalidate()
        content_layout.activate()
        desired_height = (
            content_layout.sizeHint().height()
            + self.footer_widget.sizeHint().height()
            + self.CONTENT_HEIGHT_BUFFER
        )
        if (
            hasattr(self, "block_type_combo")
            and self.block_type_combo.currentData()
            in {BLOCK_TYPE_BREAK, BLOCK_TYPE_COMPENSATION}
        ):
            desired_height += 24
        target_height = target_window_height(
            desired_height,
            self.minimumHeight(),
            available_height,
        )
        self.resize(self.width(), target_height)

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("PanelSurface")
        layout = QVBoxLayout(header)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        title = QLabel("Zeitblock erfassen" if self.is_new else "Zeitblock bearbeiten")
        title.setObjectName("DialogTitle")
        subtitle = QLabel(self._format_date_label(self.block.date))
        subtitle.setObjectName("DialogSubtitle")

        layout.addWidget(title)
        layout.addWidget(subtitle)
        return header

    def _build_type_selector(self) -> QWidget:
        container = QWidget()
        container.setObjectName("SegmentedContainer")
        layout = QHBoxLayout(container)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)

        for label, value in (
            ("Normal", BLOCK_TYPE_WORK),
            ("Pause", BLOCK_TYPE_BREAK),
            ("Kompensation", BLOCK_TYPE_COMPENSATION),
        ):
            button = QPushButton(label)
            button.setObjectName("SegmentButton")
            button.setCheckable(True)
            button.setAutoExclusive(True)
            button.clicked.connect(
                lambda checked=False, block_type=value: self._set_block_type(block_type)
            )
            self._block_type_buttons[value] = button
            layout.addWidget(button)
        return container

    def _build_project_section(self) -> QWidget:
        container = QWidget()
        container.setObjectName("PanelSurface")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.project_combo = QComboBox()
        self.project_combo.setObjectName("ProjectCombo")
        self.project_combo.setEditable(True)
        self.project_combo.setInsertPolicy(QComboBox.NoInsert)
        self.project_combo.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        self.project_combo.setMinimumContentsLength(16)
        self.project_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.project_combo.addItem("")
        for template in self._selectable_templates():
            self.project_combo.addItem(template.display_label(), template.id)
        layout.addWidget(self.project_combo)

        self.favorite_caption_label = QLabel("Schnellauswahl (Favoriten)")
        self.favorite_caption_label.setObjectName("CaptionLabel")
        layout.addWidget(self.favorite_caption_label)

        self.favorite_projects_widget = QWidget()
        self.favorite_projects_widget.setObjectName("PanelSurface")
        favorite_layout = FlowLayout(self.favorite_projects_widget)
        favorite_layout.setContentsMargins(0, 0, 0, 0)
        favorite_layout.setSpacing(8)
        for template in self._favorite_templates():
            button = QPushButton()
            button.setObjectName("ChipButton")
            button.setCheckable(True)
            button.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
            selected_font = button.font()
            selected_font.setBold(True)
            selected_metrics = QFontMetrics(selected_font)
            button_text = selected_metrics.elidedText(
                template.project_number,
                Qt.ElideMiddle,
                104,
            )
            button.setText(button_text)
            reserved_width = selected_metrics.horizontalAdvance(button_text) + 30
            button.setFixedWidth(min(140, max(64, reserved_width)))
            button.setToolTip(template.display_label())
            button.clicked.connect(
                lambda checked=False, template_id=template.id: self._apply_template_by_id(
                    template_id
                )
            )
            self._favorite_project_buttons[template.id] = button
            favorite_layout.addWidget(button)
        layout.addWidget(self.favorite_projects_widget)
        return container

    def _build_time_section(self) -> QWidget:
        container = QWidget()
        container.setObjectName("PanelSurface")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        labels_row = QHBoxLayout()
        labels_row.setContentsMargins(0, 0, 0, 0)
        labels_row.setSpacing(8)
        labels_row.addWidget(self._create_field_caption("Von"), 1)
        spacer = QLabel("")
        spacer.setFixedWidth(20)
        labels_row.addWidget(spacer)
        labels_row.addWidget(self._create_field_caption("Bis"), 1)
        layout.addLayout(labels_row)

        self.start_edit = QuarterHourTimeComboBox()
        self.end_edit = QuarterHourTimeComboBox(include_day_end=True)
        for edit, value in (
            (self.start_edit, self.block.start_time),
            (self.end_edit, self.block.end_time),
        ):
            edit.setObjectName("TimeEdit")
            edit.setFixedSize(124, 34)
            edit.set_time_text(value)

        time_row = QHBoxLayout()
        time_row.setContentsMargins(0, 0, 0, 0)
        time_row.setSpacing(10)
        time_row.addWidget(self.start_edit, 1)

        arrow = QLabel("→")
        arrow.setObjectName("ArrowLabel")
        arrow.setAlignment(Qt.AlignCenter)
        time_row.addWidget(arrow)

        time_row.addWidget(self.end_edit, 1)
        layout.addLayout(time_row)

        self.duration_badge = QLabel("")
        self.duration_badge.setObjectName("DurationBadge")
        self.duration_badge.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        layout.addWidget(self.duration_badge, alignment=Qt.AlignHCenter)

        return container

    def _build_remark_section(self) -> QWidget:
        container = QWidget()
        container.setObjectName("PanelSurface")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        self.work_remark_groups_widget = QWidget()
        self.work_remark_groups_widget.setObjectName("PanelSurface")
        self.work_remark_groups_layout = QBoxLayout(
            QBoxLayout.LeftToRight,
            self.work_remark_groups_widget,
        )
        self.work_remark_groups_layout.setContentsMargins(0, 0, 0, 0)
        self.work_remark_groups_layout.setSpacing(12)
        for title, remarks in (
            ("Projektleiter", WORK_REMARKS[:3]),
            ("Sys", WORK_REMARKS[3:10]),
            ("Event", WORK_REMARKS[10:13]),
        ):
            section = self._create_remark_group(
                title,
                remarks,
                vertical_buttons=True,
            )
            self._remark_group_widgets[title] = section
            self.work_remark_groups_layout.addWidget(section, stretch=1)
        layout.addWidget(self.work_remark_groups_widget)
        self._remark_sections[BLOCK_TYPE_WORK].append(
            self.work_remark_groups_widget
        )

        self._add_general_remark_row(layout)
        dynamic_cost_types = [
            item
            for item in self.remote_cost_types
            if item.is_available and item.code not in WORK_COST_TYPE_LABELS
        ]
        if dynamic_cost_types:
            dynamic_labels = []
            for item in dynamic_cost_types:
                label = item.name or item.code
                dynamic_labels.append(label)
                self._dynamic_cost_types_by_label[label] = item.code
            dynamic_section = QWidget()
            dynamic_section.setObjectName("PanelSurface")
            dynamic_layout = QVBoxLayout(dynamic_section)
            dynamic_layout.setContentsMargins(0, 0, 0, 0)
            dynamic_layout.setSpacing(6)
            self.dynamic_cost_types_toggle = QToolButton()
            self.dynamic_cost_types_toggle.setObjectName("GroupToggle")
            self.dynamic_cost_types_toggle.setText("WEITERE ZERF-KOSTENARTEN")
            self.dynamic_cost_types_toggle.setCheckable(True)
            self.dynamic_cost_types_toggle.setChecked(False)
            self.dynamic_cost_types_toggle.setArrowType(Qt.RightArrow)
            self.dynamic_cost_types_toggle.setToolButtonStyle(
                Qt.ToolButtonTextBesideIcon
            )
            self.dynamic_cost_types_toggle.toggled.connect(
                self._set_dynamic_cost_types_expanded
            )
            dynamic_layout.addWidget(self.dynamic_cost_types_toggle)
            self.dynamic_cost_types_widget = self._create_remark_group(
                "Weitere ZERF-Kostenarten", dynamic_labels, show_label=False
            )
            self.dynamic_cost_types_widget.hide()
            dynamic_layout.addWidget(self.dynamic_cost_types_widget)
            layout.addWidget(dynamic_section)
            self._remark_sections[BLOCK_TYPE_WORK].append(dynamic_section)
        self.comment_row = QWidget()
        comment_layout = QVBoxLayout(self.comment_row)
        comment_layout.setContentsMargins(0, 0, 0, 0)
        comment_layout.setSpacing(6)
        comment_layout.addWidget(self._create_field_caption("Bemerkung (Freitext)"))
        self.comment_edit = QLineEdit(self.block.comment)
        self.comment_edit.setObjectName("CommentEdit")
        self.comment_edit.setPlaceholderText("Bemerkung für ZERF")
        comment_layout.addWidget(self.comment_edit)
        layout.addWidget(self.comment_row)
        pause_section = self._create_remark_group(
            "Pause",
            BREAK_REMARKS,
            large_buttons=True,
            show_label=False,
        )
        layout.addWidget(pause_section)
        self._remark_sections[BLOCK_TYPE_BREAK].append(pause_section)
        compensation_section = self._create_remark_group(
            "Kompensation",
            COMPENSATION_REMARKS,
            large_buttons=True,
            show_label=False,
        )
        layout.addWidget(compensation_section)
        self._remark_sections[BLOCK_TYPE_COMPENSATION].append(
            compensation_section
        )

        return container

    def _set_dynamic_cost_types_expanded(self, expanded: bool) -> None:
        if self.dynamic_cost_types_widget is None:
            return
        self.dynamic_cost_types_widget.setVisible(expanded)
        if self.dynamic_cost_types_toggle is not None:
            self.dynamic_cost_types_toggle.setArrowType(
                Qt.DownArrow if expanded else Qt.RightArrow
            )
        QTimer.singleShot(0, self._resize_to_content_height)

    def _create_remark_group(
        self,
        title: str,
        remarks: list[str],
        *,
        vertical_buttons: bool = False,
        large_buttons: bool = False,
        show_label: bool = True,
    ) -> QWidget:
        section = QWidget()
        section.setObjectName("PanelSurface")
        section_layout = QVBoxLayout(section)
        section_layout.setContentsMargins(0, 0, 0, 0)
        section_layout.setSpacing(6)

        if show_label:
            label = QLabel(title.upper())
            label.setObjectName("GroupLabel")
            section_layout.addWidget(label)

        if vertical_buttons:
            button_layout: QLayout = QVBoxLayout()
            button_layout.setContentsMargins(0, 0, 0, 0)
            button_layout.setSpacing(6)
        elif large_buttons:
            button_layout = QHBoxLayout()
            button_layout.setContentsMargins(0, 0, 0, 0)
            button_layout.setSpacing(18)
        else:
            button_layout = FlowLayout()
            button_layout.setContentsMargins(0, 0, 0, 0)
            button_layout.setSpacing(8)

        assets_dir = get_bundle_dir() / "app" / "ui" / "assets"
        large_button_icons = {
            "Mittag": assets_dir / "utensils.svg",
            "Pause": assets_dir / "coffee.svg",
            COMPENSATION_REMARK: assets_dir / "refresh-cw.svg",
        }
        for remark in remarks:
            button_text = self._remark_button_text(remark)
            button = QPushButton(button_text)
            button.setObjectName(
                "LargeRemarkButton" if large_buttons else "RemarkButton"
            )
            if large_buttons and remark in large_button_icons:
                button.setIcon(QIcon(str(large_button_icons[remark])))
                button.setIconSize(QSize(20, 20))
            button.setCheckable(True)
            button.setSizePolicy(
                QSizePolicy.Expanding
                if vertical_buttons or large_buttons
                else QSizePolicy.Preferred,
                QSizePolicy.Fixed,
            )
            button.clicked.connect(
                lambda checked=False, value=remark: self._select_remark(
                    value, prefill_comment=True
                )
            )
            self._remark_buttons[remark] = button
            if large_buttons:
                button_layout.addWidget(button, 1)
            else:
                button_layout.addWidget(button)

        section_layout.addLayout(button_layout)
        if vertical_buttons:
            section_layout.addStretch(1)
        return section

    def _add_general_remark_row(self, parent_layout: QVBoxLayout) -> None:
        section = QWidget()
        section.setObjectName("PanelSurface")
        section_layout = QGridLayout(section)
        section_layout.setContentsMargins(0, 0, 0, 0)
        section_layout.setHorizontalSpacing(12)
        section_layout.setVerticalSpacing(6)
        for column in range(3):
            section_layout.setColumnStretch(column, 1)
        self.general_remark_layout = section_layout

        button = QPushButton(self._remark_button_text(GENERAL_WORK_REMARK))
        button.setObjectName("RemarkButton")
        button.setCheckable(True)
        button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        button.clicked.connect(
            lambda checked=False: self._select_remark(GENERAL_WORK_REMARK)
        )
        self._remark_buttons[GENERAL_WORK_REMARK] = button
        self.general_remark_button = button
        section_layout.addWidget(button, 0, 0, 1, 3)

        self.custom_remark_edit = QLineEdit()
        self.custom_remark_edit.setObjectName("CustomRemarkEdit")
        self.custom_remark_edit.setPlaceholderText("Bemerkung")
        self.custom_remark_edit.setText(self.block.custom_remark)
        section_layout.addWidget(self.custom_remark_edit, 1, 0, 1, 3)
        parent_layout.addWidget(section)
        self.custom_remark_row = section
        self._remark_sections[BLOCK_TYPE_WORK].append(section)

    def _build_footer(self) -> QHBoxLayout:
        layout = QHBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        if not self.is_new:
            self.split_button = QPushButton("Block teilen")
            self.split_button.setObjectName("SecondaryActionButton")
            self.split_button.clicked.connect(self._split)
            self.split_button.setFixedWidth(84)
            layout.addWidget(self.split_button)

            self.delete_button = QPushButton("Löschen")
            self.delete_button.setObjectName("DangerActionButton")
            self.delete_button.clicked.connect(self._delete)
            self.delete_button.setFixedWidth(74)
            layout.addWidget(self.delete_button)

        self.cancel_button = QPushButton("Abbrechen")
        self.cancel_button.setObjectName("FooterGhostButton")
        self.cancel_button.clicked.connect(self.reject)
        self.cancel_button.setFixedWidth(82)

        self.save_button = QPushButton("Speichern")
        self.save_button.setObjectName("FooterPrimaryButton")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)
        self.save_button.setFixedWidth(122)

        if self.is_new:
            layout.addWidget(self.cancel_button)
            layout.addStretch()
        else:
            layout.addStretch()
            layout.addWidget(self.cancel_button)
        layout.addWidget(self.save_button)
        return layout

    def _apply_template_selection(self, index: int) -> None:
        template_id = self.project_combo.itemData(index)
        self._apply_template_by_id(template_id)

    def _apply_template_by_id(self, template_id: str | None) -> None:
        template = self._find_template_by_id(template_id)
        if template is None:
            return
        self._set_project_combo_text(template.display_label())
        self._update_project_button_state(template.project_number)
        if (
            self.block_type_combo.currentData() == BLOCK_TYPE_WORK
            and template.default_remark
        ):
            self._select_remark(template.default_remark)

    def _update_ui_for_type(self) -> None:
        block_type = self.block_type_combo.currentData()
        type_changed = (
            self._active_block_type is not None
            and self._active_block_type != block_type
        )
        if self._active_block_type and self._selected_remark:
            self._selected_remark_by_type[self._active_block_type] = (
                self._selected_remark
            )
        self._update_block_type_button_state()

        is_work_type = block_type == BLOCK_TYPE_WORK
        is_break_type = block_type == BLOCK_TYPE_BREAK
        is_compensation_type = block_type == BLOCK_TYPE_COMPENSATION
        show_project_area = is_work_type or is_break_type or is_compensation_type
        self.project_area.setVisible(show_project_area)
        self.project_section_label.setVisible(show_project_area)
        self.project_section_widget.setVisible(is_work_type)
        self.no_project_field.setVisible(is_break_type or is_compensation_type)
        self.project_combo.setEnabled(is_work_type)
        self.favorite_caption_label.setVisible(
            is_work_type and bool(self._favorite_project_buttons)
        )
        self.favorite_projects_widget.setVisible(
            is_work_type and bool(self._favorite_project_buttons)
        )
        for button in self._favorite_project_buttons.values():
            button.setEnabled(is_work_type)

        if is_break_type:
            remark_section_title = "Pausengrund"
        elif is_compensation_type:
            remark_section_title = "Kompensation"
        else:
            remark_section_title = "Bemerkungen"
        self.remark_section_label.setText(remark_section_title)

        for item_type, sections in self._remark_sections.items():
            for section in sections:
                section.setVisible(item_type == block_type)

        allowed_remarks = self._allowed_remarks_for_type(block_type)
        for remark, button in self._remark_buttons.items():
            if remark not in allowed_remarks:
                button.setChecked(False)

        remembered_remark = self._selected_remark_by_type.get(block_type, "")
        if remembered_remark in allowed_remarks:
            self._selected_remark = remembered_remark
        elif self._selected_remark not in allowed_remarks:
            self._selected_remark = self._default_remark_for_type(block_type)
        if self._selected_remark:
            self._select_remark(
                self._selected_remark,
                prefill_comment=type_changed
                and block_type in {BLOCK_TYPE_BREAK, BLOCK_TYPE_COMPENSATION},
            )
            self._selected_remark_by_type[block_type] = self._selected_remark
        self._active_block_type = block_type

        self._update_custom_remark_visibility()
        self._update_project_button_state(self.project_combo.currentText())
        self.content_widget.updateGeometry()
        self.content_scroll.widget().updateGeometry()
        self._resize_to_content_height()
        if self.isVisible():
            QTimer.singleShot(0, self._resize_to_content_height)

    def _select_remark(self, remark: str, *, prefill_comment: bool = False) -> None:
        if remark not in self._remark_buttons:
            return
        previous_remark = self._selected_remark
        self._selected_remark = remark
        for candidate, button in self._remark_buttons.items():
            button.setChecked(candidate == remark)
        self._update_custom_remark_visibility()
        if self.comment_edit is not None:
            current_comment = self.comment_edit.text().strip()
            prefill_for_special_type = (
                prefill_comment
                and self.block_type_combo.currentData()
                in {BLOCK_TYPE_BREAK, BLOCK_TYPE_COMPENSATION}
            )
            if (
                prefill_for_special_type
                or not current_comment
                or current_comment == previous_remark
            ):
                self.comment_edit.setText(remark)
        self.content_widget.updateGeometry()
        if self.isVisible():
            QTimer.singleShot(0, self._resize_to_content_height)
        if remark == GENERAL_WORK_REMARK and self.custom_remark_edit is not None:
            self.custom_remark_edit.setFocus(Qt.OtherFocusReason)

    def _set_block_type(self, block_type: str) -> None:
        index = self.block_type_combo.findData(block_type)
        if index >= 0:
            self.block_type_combo.setCurrentIndex(index)

    def _update_block_type_button_state(self) -> None:
        current_type = self.block_type_combo.currentData()
        for block_type, button in self._block_type_buttons.items():
            button.setChecked(block_type == current_type)

    def _update_project_button_state(self, project_number: str) -> None:
        is_work_type = self.block_type_combo.currentData() == BLOCK_TYPE_WORK
        normalized = self._project_number_from_text(project_number)
        for template in self._favorite_templates():
            button = self._favorite_project_buttons.get(template.id)
            if button is None:
                continue
            button.setChecked(is_work_type and template.project_number == normalized)

    def _update_duration_badge(self) -> None:
        start_minutes = parse_time_text(self.start_edit.time_text())
        end_minutes = parse_time_text(self.end_edit.time_text())
        difference = end_minutes - start_minutes

        if difference <= 0:
            self.duration_badge.setObjectName("DurationBadgeInvalid")
            self.duration_badge.setText("Ungültiger Zeitraum")
        else:
            self.duration_badge.setObjectName("DurationBadge")
            self.duration_badge.setText(self._format_duration_text(difference))
        self.duration_badge.style().unpolish(self.duration_badge)
        self.duration_badge.style().polish(self.duration_badge)

    def _save(self) -> None:
        try:
            block = self._build_block()
        except ValueError as exc:
            QMessageBox.warning(self, "Zeitblock", str(exc))
            return
        self.result_action = "save"
        self.result_block = block
        self.accept()

    def _split(self) -> None:
        try:
            block = self._build_block()
        except ValueError as exc:
            QMessageBox.warning(self, "Zeitblock", str(exc))
            return
        if parse_time_text(block.end_time) - parse_time_text(block.start_time) < 30:
            QMessageBox.warning(
                self, "Zeitblock", "Der Block muss mindestens 30 Minuten lang sein."
            )
            return
        self.result_action = "split"
        self.result_block = block
        self.accept()

    def _delete(self) -> None:
        self.result_action = "delete"
        self.result_block = self.block
        self.accept()

    def _build_block(self) -> TimeBlock:
        block_type = self.block_type_combo.currentData()
        start_time = self.start_edit.time_text()
        end_time = self.end_edit.time_text()
        project_number = (
            self._project_number_from_text(self.project_combo.currentText())
            if block_type == BLOCK_TYPE_WORK
            else ""
        )

        if not self._selected_remark:
            raise ValueError("Bitte eine Bemerkung wählen.")
        if block_type == BLOCK_TYPE_WORK and not project_number:
            raise ValueError("Bitte eine Projektnummer angeben.")
        custom_remark = (
            self.custom_remark_edit.text().strip()
            if self.custom_remark_edit is not None
            else ""
        )
        if block_type == BLOCK_TYPE_WORK and self._selected_remark == GENERAL_WORK_REMARK:
            if not custom_remark:
                raise ValueError("Bitte eine allgemeine Bemerkung erfassen.")
        else:
            custom_remark = ""
        comment = (
            custom_remark
            if block_type == BLOCK_TYPE_WORK
            and self._selected_remark == GENERAL_WORK_REMARK
            else (self.comment_edit.text().strip() if self.comment_edit is not None else "")
        )
        cost_type_code = (
            BREAK_COST_TYPE_CODE
            if block_type == BLOCK_TYPE_BREAK
            else COMPENSATION_COST_TYPE_CODE
            if block_type == BLOCK_TYPE_COMPENSATION
            else WORK_COST_TYPES.get(self._selected_remark, "")
            or self._dynamic_cost_types_by_label.get(self._selected_remark, "")
        )

        block = TimeBlock(
            id=self.block.id,
            date=self.block.date,
            start_time=start_time,
            end_time=end_time,
            block_type=block_type,
            project_number=project_number,
            cost_type_code=cost_type_code,
            comment=comment,
            legacy_remark=self._selected_remark,
            remark=self._selected_remark,
            custom_remark=custom_remark,
        )

        if parse_time_text(block.start_time) >= parse_time_text(block.end_time):
            raise ValueError("Startzeit muss vor Endzeit liegen.")

        return block

    def _update_custom_remark_visibility(self) -> None:
        if self.custom_remark_edit is None or self.custom_remark_row is None:
            return
        is_work_type = self.block_type_combo.currentData() == BLOCK_TYPE_WORK
        is_general = is_work_type and self._selected_remark == GENERAL_WORK_REMARK
        if self.comment_row is not None:
            self.comment_row.setVisible(not is_general)
        self.custom_remark_row.setVisible(is_work_type)
        self.general_remark_layout.removeWidget(self.general_remark_button)
        self.general_remark_layout.removeWidget(self.custom_remark_edit)
        if is_general:
            self.general_remark_layout.addWidget(
                self.general_remark_button, 0, 0
            )
            self.general_remark_layout.addWidget(
                self.custom_remark_edit, 0, 1, 1, 2
            )
        else:
            self.general_remark_layout.addWidget(
                self.general_remark_button, 0, 0, 1, 3
            )
            self.general_remark_layout.addWidget(
                self.custom_remark_edit, 1, 0, 1, 3
            )
        self.custom_remark_edit.setVisible(is_general)
        self.custom_remark_edit.setEnabled(is_general)

    def _allowed_remarks_for_type(self, block_type: str) -> list[str]:
        if block_type == BLOCK_TYPE_WORK:
            return [*WORK_REMARKS, *self._dynamic_cost_types_by_label]
        if block_type == BLOCK_TYPE_BREAK:
            return BREAK_REMARKS
        if block_type == BLOCK_TYPE_COMPENSATION:
            return COMPENSATION_REMARKS
        return []

    @staticmethod
    def _default_remark_for_type(block_type: str) -> str:
        if block_type == BLOCK_TYPE_BREAK:
            return "Mittag"
        if block_type == BLOCK_TYPE_COMPENSATION:
            return COMPENSATION_REMARK
        return ""

    def _selectable_templates(self) -> list[ProjectTemplate]:
        """Nur sichtbare Vorlagen werden zur Auswahl angeboten."""
        return [template for template in self.templates if template.is_visible]

    def _favorite_templates(self) -> list[ProjectTemplate]:
        return sorted(
            (
                template
                for template in self._selectable_templates()
                if template.is_favorite
            ),
            key=lambda item: (item.project_number, item.display_name, item.id),
        )[:MAX_FAVORITE_PROJECTS]

    def _find_template_by_id(self, template_id: str | None) -> ProjectTemplate | None:
        if not template_id:
            return None
        return next((item for item in self.templates if item.id == template_id), None)

    def _find_template_by_text(self, text: str) -> ProjectTemplate | None:
        normalized = text.strip()
        if not normalized:
            return None
        return next(
            (
                item
                for item in self.templates
                if normalized in {item.project_number, item.display_label()}
            ),
            None,
        )

    def _project_number_from_text(self, text: str) -> str:
        template = self._find_template_by_text(text)
        return template.project_number if template else text.strip()

    def _set_project_combo_text(self, text: str) -> None:
        normalized = text.strip()
        template = self._find_template_by_text(normalized)
        display_text = template.display_label() if template else normalized
        blocker = QSignalBlocker(self.project_combo)
        if template is None:
            self.project_combo.setCurrentIndex(0)
        else:
            index = self.project_combo.findData(template.id)
            if index >= 0:
                self.project_combo.setCurrentIndex(index)
        self.project_combo.setEditText(display_text)
        self.project_combo.setToolTip(display_text)
        line_edit = self.project_combo.lineEdit()
        if line_edit is not None:
            line_edit.setCursorPosition(0)
        del blocker

    @staticmethod
    def _create_section_label(text: str) -> QLabel:
        label = QLabel(text.upper())
        label.setObjectName("SectionLabel")
        return label

    @staticmethod
    def _create_field_caption(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("FieldCaption")
        return label

    @staticmethod
    def _create_divider() -> QFrame:
        divider = QFrame()
        divider.setFrameShape(QFrame.HLine)
        divider.setObjectName("SectionDivider")
        return divider

    @staticmethod
    def _remark_button_text(remark: str) -> str:
        if remark.startswith("Sys. "):
            return remark.replace("Sys. ", "", 1)
        if remark.startswith("Event "):
            return remark.replace("Event ", "", 1)
        return remark

    @staticmethod
    def _format_duration_text(total_minutes: int) -> str:
        hours, minutes = divmod(total_minutes, 60)
        return f"{hours} Std. {minutes:02d} Min."

    @staticmethod
    def _format_date_label(value: str) -> str:
        weekdays = [
            "Montag",
            "Dienstag",
            "Mittwoch",
            "Donnerstag",
            "Freitag",
            "Samstag",
            "Sonntag",
        ]
        months = [
            "Januar",
            "Februar",
            "März",
            "April",
            "Mai",
            "Juni",
            "Juli",
            "August",
            "September",
            "Oktober",
            "November",
            "Dezember",
        ]
        try:
            parsed = date.fromisoformat(value)
        except ValueError:
            return value
        return (
            f"{weekdays[parsed.weekday()]}, "
            f"{parsed.day}. {months[parsed.month - 1]} {parsed.year}"
        )

    @staticmethod
    def _dialog_stylesheet() -> str:
        assets_dir = get_bundle_dir() / "app" / "ui" / "assets"
        combo_arrow_icon = (assets_dir / "dropdown_chevron.svg").as_posix()
        return """
        QDialog#BlockEditorDialog {
            background: #F4F6FB;
            color: #1E293B;
            border-radius: 22px;
        }
        QWidget#PanelSurface {
            background: #F4F6FB;
        }
        QWidget#DialogFooter {
            background: #F4F6FB;
        }
        QScrollArea#DialogScroll {
            border: none;
            background: #F4F6FB;
        }
        QLabel#DialogTitle {
            font-size: 20px;
            font-weight: 700;
            color: #0F172A;
        }
        QLabel#DialogSubtitle {
            font-size: 12px;
            color: #475569;
        }
        QLabel#SectionLabel {
            font-size: 11px;
            font-weight: 700;
            letter-spacing: 1px;
            color: #64748B;
            text-transform: uppercase;
        }
        QLabel#CaptionLabel,
        QLabel#FieldCaption,
        QLabel#GroupLabel {
            font-size: 11px;
            font-weight: 600;
            color: #475569;
        }
        QToolButton#GroupToggle {
            border: none;
            background: transparent;
            color: #475569;
            font-size: 11px;
            font-weight: 700;
            padding: 3px 0px;
        }
        QToolButton#GroupToggle:hover {
            color: #1D4ED8;
        }
        QLabel#ArrowLabel {
            font-size: 16px;
            color: #64748B;
            min-width: 18px;
        }
        QFrame#SectionDivider {
            color: #D7DFEC;
            background: #D7DFEC;
            max-height: 1px;
            border: none;
        }
        QWidget#SegmentedContainer {
            background: #E2E8F0;
            border-radius: 12px;
        }
        QPushButton#SegmentButton {
            border: 1px solid transparent;
            border-radius: 10px;
            min-height: 32px;
            max-height: 32px;
            padding: 0px 10px;
            background: transparent;
            color: #475569;
            font-weight: 600;
        }
        QPushButton#SegmentButton:hover {
            background: #F8FAFC;
            border-color: #94A3B8;
            color: #0F172A;
        }
        QPushButton#SegmentButton:checked {
            background: #DBEAFE;
            color: #1D4ED8;
            border: 1px solid #60A5FA;
            font-weight: 700;
        }
        QComboBox#ProjectCombo {
            min-height: 32px;
            max-height: 32px;
            border: 1px solid #C9D4E5;
            border-radius: 10px;
            padding: 0px 12px;
            background: #FFFFFF;
            color: #1E293B;
            selection-background-color: #DBEAFE;
            selection-color: #0F172A;
        }
        QComboBox#ProjectCombo::drop-down {
            subcontrol-origin: padding;
            subcontrol-position: top right;
            width: 34px;
            border: none;
            background: transparent;
        }
        QComboBox#ProjectCombo::down-arrow {
            image: url("%s");
            width: 12px;
            height: 8px;
        }
        QComboBox#ProjectCombo QAbstractItemView {
            border: 1px solid #C9D4E5;
            background: #FFFFFF;
            selection-background-color: #DBEAFE;
            selection-color: #0F172A;
        }
        QLineEdit#CustomRemarkEdit {
            min-height: 32px;
            max-height: 32px;
            border: 1px solid #C9D4E5;
            border-radius: 10px;
            padding: 0px 12px;
            background: #FFFFFF;
            color: #1E293B;
            selection-background-color: #DBEAFE;
            selection-color: #0F172A;
        }
        QLineEdit#UnavailableProjectField {
            min-height: 32px;
            max-height: 32px;
            border: 1px solid #E2E8F0;
            border-radius: 10px;
            padding: 0px 12px;
            background: #F1F5F9;
            color: #94A3B8;
            font-weight: 500;
        }
        QComboBox#TimeEdit {
            border: 1px solid #C9D4E5;
            border-radius: 10px;
            padding: 0px 12px;
            background: #FFFFFF;
            color: #1E293B;
            selection-background-color: #DBEAFE;
            selection-color: #0F172A;
        }
        QComboBox#TimeEdit::drop-down {
            subcontrol-origin: border;
            subcontrol-position: top right;
            width: 34px;
            border: none;
            background: transparent;
        }
        QComboBox#TimeEdit::down-arrow {
            image: url("%s");
            width: 12px;
            height: 8px;
        }
        QComboBox#TimeEdit QAbstractItemView {
            border: 1px solid #C9D4E5;
            background: #FFFFFF;
            selection-background-color: #DBEAFE;
            selection-color: #0F172A;
        }
        QPushButton#ChipButton {
            border: 1px solid #CBD5E1;
            border-radius: 16px;
            min-height: 32px;
            max-height: 32px;
            padding: 0px 14px;
            background: #FFFFFF;
            color: #0F172A;
            font-weight: 500;
        }
        QPushButton#RemarkButton {
            border: 1px solid #CBD5E1;
            border-radius: 8px;
            min-height: 32px;
            max-height: 32px;
            padding: 0px 10px;
            background: #FFFFFF;
            color: #0F172A;
            font-weight: 500;
            text-align: left;
        }
        QPushButton#ChipButton:hover,
        QPushButton#RemarkButton:hover {
            border-color: #94A3B8;
            background: #F8FAFC;
        }
        QPushButton#ChipButton:checked,
        QPushButton#RemarkButton:checked {
            background: #DBEAFE;
            border-color: #60A5FA;
            color: #1D4ED8;
            font-weight: 700;
        }
        QPushButton#LargeRemarkButton {
            min-height: 68px;
            max-height: 68px;
            border: 1px solid #CBD5E1;
            border-radius: 12px;
            padding: 0px 18px;
            background: #FFFFFF;
            color: #334155;
            font-size: 14px;
            font-weight: 600;
        }
        QPushButton#LargeRemarkButton:hover {
            border-color: #94A3B8;
            background: #F8FAFC;
            color: #0F172A;
        }
        QPushButton#LargeRemarkButton:checked {
            background: #EEF2FF;
            border-color: #93C5FD;
            color: #1D4ED8;
            font-weight: 700;
        }
        QLabel#DurationBadge,
        QLabel#DurationBadgeInvalid {
            padding: 5px 10px;
            border-radius: 14px;
            font-size: 11px;
            font-weight: 600;
        }
        QLabel#DurationBadge {
            color: #2E7D4F;
            background: #EDF9EF;
            border: 1px solid #C9E9CF;
        }
        QLabel#DurationBadgeInvalid {
            color: #B45309;
            background: #FFF4E5;
            border: 1px solid #F3D1A7;
        }
        QPushButton#SecondaryActionButton,
        QPushButton#DangerActionButton,
        QPushButton#FooterGhostButton,
        QPushButton#FooterPrimaryButton {
            min-height: 32px;
            max-height: 32px;
            border-radius: 10px;
            font-weight: 600;
            padding: 0px 10px;
        }
        QPushButton#SecondaryActionButton,
        QPushButton#FooterGhostButton {
            background: #FFFFFF;
            color: #0F172A;
            border: 1px solid #CBD5E1;
        }
        QPushButton#DangerActionButton {
            background: #FEF2F2;
            color: #B91C1C;
            border: 1px solid #FECACA;
        }
        QPushButton#FooterPrimaryButton {
            background: #2563EB;
            color: #FFFFFF;
            border: 1px solid #2563EB;
        }
        QPushButton#FooterPrimaryButton:hover {
            background: #1D4ED8;
            border-color: #1D4ED8;
        }
        QPushButton#FooterPrimaryButton:pressed {
            background: #1E40AF;
            border-color: #1E40AF;
        }
        """ % (
            combo_arrow_icon,
            combo_arrow_icon,
        )
