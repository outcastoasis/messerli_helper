from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.models.project_template import ProjectTemplate
from app.utils.paths import get_bundle_dir


def asset_icon(name: str) -> QIcon:
    return QIcon((get_bundle_dir() / "app" / "ui" / "assets" / name).as_posix())


def sort_templates(templates: list[ProjectTemplate]) -> list[ProjectTemplate]:
    return sorted(
        templates,
        key=lambda item: (
            not item.is_favorite,
            item.project_number,
            item.display_name,
            item.id,
        ),
    )


def create_busy_bar(object_name: str) -> QProgressBar:
    """Schmaler, unbestimmter Ladebalken für laufende Webapp-Vorgänge."""
    bar = QProgressBar()
    bar.setObjectName(object_name)
    bar.setRange(0, 0)
    bar.setTextVisible(False)
    bar.setFixedHeight(5)
    bar.setStyleSheet(
        f"""
        QProgressBar#{object_name} {{
            background: #E2E8F0;
            border: none;
            border-radius: 2px;
        }}
        QProgressBar#{object_name}::chunk {{
            background: #38BDF8;
            border-radius: 2px;
        }}
        """
    )
    bar.setVisible(False)
    return bar


def create_info_tag(text: str, accent: bool = False) -> QLabel:
    tag = QLabel(text)
    if accent:
        tag.setStyleSheet(
            "background: #DBEAFE; color: #1D4ED8; border: 1px solid #93C5FD; "
            "border-radius: 999px; padding: 2px 8px; font-size: 11px; font-weight: 700;"
        )
    else:
        tag.setStyleSheet(
            "background: #E2E8F0; color: #334155; border: 1px solid #CBD5E1; "
            "border-radius: 999px; padding: 2px 8px; font-size: 11px; font-weight: 600;"
        )
    return tag


class ProjectTemplatesWidget(QWidget):
    """Übersicht der sichtbaren Projektvorlagen in der Seitenleiste.

    Bearbeitet werden die Vorlagen im Fenster «Projektvorlagen verwalten», das
    über das Stift-Symbol oder einen Doppelklick auf eine Vorlage geöffnet wird.
    """

    manage_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._templates: list[ProjectTemplate] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)
        header = QLabel("Projektvorlagen")
        header.setStyleSheet("font-weight: 700; font-size: 15px;")
        header_row.addWidget(header)
        header_row.addStretch()
        self.manage_button = QToolButton()
        self.manage_button.setObjectName("TemplateManagerButton")
        self.manage_button.setIcon(asset_icon("pencil.svg"))
        self.manage_button.setIconSize(QSize(16, 16))
        self.manage_button.setFixedSize(30, 30)
        self.manage_button.setCursor(Qt.PointingHandCursor)
        self.manage_button.setToolTip("Projektvorlagen verwalten")
        self.manage_button.setAccessibleName("Projektvorlagen verwalten")
        self.manage_button.setStyleSheet(
            """
            QToolButton#TemplateManagerButton {
                background: #FFFFFF;
                border: 1px solid #CBD5E1;
                border-radius: 8px;
            }
            QToolButton#TemplateManagerButton:hover {
                background: #F1F5F9;
                border-color: #64748B;
            }
            QToolButton#TemplateManagerButton:pressed { background: #EEF2FF; }
            """
        )
        self.manage_button.clicked.connect(lambda: self.manage_requested.emit(""))
        header_row.addWidget(self.manage_button)
        layout.addLayout(header_row)

        self.list_widget = QListWidget()
        self.list_widget.setMinimumHeight(120)
        self.list_widget.setMaximumHeight(180)
        self.list_widget.setSpacing(4)
        self.list_widget.setToolTip("Doppelklick: Vorlage bearbeiten")
        self.list_widget.currentItemChanged.connect(
            lambda *_: self._update_list_item_styles()
        )
        self.list_widget.itemDoubleClicked.connect(
            lambda item: self.manage_requested.emit(str(item.data(256) or ""))
        )
        layout.addWidget(self.list_widget, stretch=1)

    def set_templates(self, templates: list[ProjectTemplate]) -> None:
        self._templates = sort_templates(
            [ProjectTemplate.from_dict(item.to_dict()) for item in templates]
        )
        self._rebuild_list()

    def templates(self) -> list[ProjectTemplate]:
        return [ProjectTemplate.from_dict(item.to_dict()) for item in self._templates]

    def visible_templates(self) -> list[ProjectTemplate]:
        return [item for item in self._templates if item.is_visible]

    def _rebuild_list(self) -> None:
        self.list_widget.clear()
        for template in self.visible_templates():
            item = QListWidgetItem()
            item.setData(256, template.id)
            self.list_widget.addItem(item)
            widget = self._build_template_item_widget(template)
            item.setSizeHint(QSize(0, max(widget.sizeHint().height(), 30)))
            self.list_widget.setItemWidget(item, widget)
        self._update_list_item_styles()

    def _build_template_item_widget(self, template: ProjectTemplate) -> QWidget:
        widget = QWidget()
        widget.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        widget.setMinimumHeight(30)
        widget.setObjectName("TemplateListItem")
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(8)

        title_label = QLabel(template.display_label())
        title_label.setObjectName("TemplateListTitle")
        title_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        title_label.setWordWrap(False)
        title_label.setStyleSheet("font-weight: 500; color: #0F172A;")
        layout.addWidget(title_label, stretch=1)

        if template.is_favorite:
            layout.addWidget(create_info_tag("Favorit", accent=True))

        layout.addStretch()
        return widget

    def _update_list_item_styles(self) -> None:
        current_item = self.list_widget.currentItem()
        for index in range(self.list_widget.count()):
            item = self.list_widget.item(index)
            widget = self.list_widget.itemWidget(item)
            if widget is None:
                continue
            self._set_template_item_selected(widget, item == current_item)

    @staticmethod
    def _set_template_item_selected(widget: QWidget, selected: bool) -> None:
        if selected:
            widget.setStyleSheet(
                """
                QWidget#TemplateListItem {
                    background: #DBEAFE;
                    border: 1px solid #93C5FD;
                    border-radius: 8px;
                }
                QLabel#TemplateListTitle {
                    color: #0F172A;
                    font-weight: 600;
                    background: transparent;
                    border: none;
                }
                """
            )
            return
        widget.setStyleSheet(
            """
            QWidget#TemplateListItem {
                background: transparent;
                border: 1px solid transparent;
                border-radius: 8px;
            }
            QLabel#TemplateListTitle {
                color: #0F172A;
                font-weight: 500;
                background: transparent;
                border: none;
            }
            """
        )
