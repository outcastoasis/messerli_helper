from __future__ import annotations

import re
from datetime import date, datetime
from typing import Callable

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.constants import MAX_FAVORITE_PROJECTS, WORK_REMARKS
from app.integrations.messerli_web.mapper import normalize_project_number
from app.integrations.messerli_web.models import RemoteProject
from app.models.project_template import ProjectTemplate
from app.services.project_catalog_service import ProjectCatalog, ProjectCatalogStore
from app.ui.template_panel import asset_icon, create_busy_bar, sort_templates
from app.utils.paths import get_bundle_dir
from app.validation.validators import has_duplicate_project_number

HIDDEN_TEXT_COLOR = "#94A3B8"


def _favorite_checkbox_style() -> str:
    checked_icon = (
        get_bundle_dir() / "app" / "ui" / "assets" / "checkbox_checked.svg"
    ).as_posix()
    return (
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


def project_display_name(project: RemoteProject) -> str:
    """Bezeichnung ohne vorangestellte Auftragsnummer, z.B. "25344: Bau" -> "Bau"."""
    name = project.name.strip()
    number = project.number.strip()
    if number and name.casefold().startswith(number.casefold()):
        name = name[len(number):]
    return re.sub(r"^[\s:\-–—]+", "", name).strip()


class TemplateManagerDialog(QDialog):
    """Fenster «Projektvorlagen verwalten».

    Oben: alle erfassten Vorlagen mit Auge (anzeigen/ausblenden) und Formular.
    Unten: Projekte aus der ZERF-Webapp laden und als Vorlage übernehmen.
    Jede Änderung wird sofort über ``templates_changed`` gespeichert.
    """

    templates_changed = Signal(list)
    MAX_FAVORITES = MAX_FAVORITE_PROJECTS
    VISIBLE_COLUMN = 0
    COLUMNS = ["", "Projektnummer", "Bezeichnung", "Standardbemerkung", "Favorit"]

    def __init__(
        self,
        templates: list[ProjectTemplate],
        *,
        web_configured: bool,
        project_worker_factory: Callable[[QWidget], QThread | None] | None,
        projects_day: str,
        parent: QWidget | None = None,
        selected_template_id: str = "",
        catalog_store: ProjectCatalogStore | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("TemplateManagerDialog")
        self.setWindowTitle("Projektvorlagen verwalten")
        self.resize(880, 860)
        self._templates = sort_templates(
            [ProjectTemplate.from_dict(item.to_dict()) for item in templates]
        )
        self._selected_id: str | None = None
        self._web_configured = web_configured
        self._project_worker_factory = project_worker_factory
        self._projects_day = projects_day
        self._project_worker: QThread | None = None
        self._remote_projects: list[RemoteProject] = []
        self._catalog_store = catalog_store
        self._catalog: ProjectCatalog | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(10)

        self.splitter = QSplitter(Qt.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(self._build_templates_section())
        self.splitter.addWidget(self._build_zerf_section())
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([470, 330])
        layout.addWidget(self.splitter, stretch=1)

        self.close_buttons = QDialogButtonBox(QDialogButtonBox.Close)
        self.close_buttons.button(QDialogButtonBox.Close).setText("Schliessen")
        self.close_buttons.rejected.connect(self.reject)
        layout.addWidget(self.close_buttons)

        self._rebuild_table()
        if selected_template_id:
            self._select_template(selected_template_id)
        else:
            self._clear_form()

    # ------------------------------------------------------------------ Aufbau
    @staticmethod
    def _section_title(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("font-weight: 700; font-size: 15px;")
        return label

    @staticmethod
    def _caption(text: str) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet("color: #475569;")
        return label

    def _build_templates_section(self) -> QWidget:
        section = QWidget()
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 0, 0, 6)
        layout.setSpacing(8)
        layout.addWidget(self._section_title("Erfasste Projektvorlagen"))
        layout.addWidget(
            self._caption(
                "Mit dem Auge legst du fest, ob eine Vorlage beim Erfassen eines "
                "Zeitblocks angeboten wird. Ausgeblendete Vorlagen bleiben gespeichert."
            )
        )

        self.templates_table = QTableWidget(0, len(self.COLUMNS))
        self.templates_table.setObjectName("TemplatesTable")
        self.templates_table.setHorizontalHeaderLabels(self.COLUMNS)
        self.templates_table.horizontalHeaderItem(self.VISIBLE_COLUMN).setToolTip(
            "Anzeigen"
        )
        self.templates_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.templates_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.templates_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.templates_table.verticalHeader().setVisible(False)
        self.templates_table.verticalHeader().setDefaultSectionSize(34)
        header = self.templates_table.horizontalHeader()
        header.setSectionResizeMode(self.VISIBLE_COLUMN, QHeaderView.Fixed)
        self.templates_table.setColumnWidth(self.VISIBLE_COLUMN, 44)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.templates_table.itemSelectionChanged.connect(self._on_table_selection)
        layout.addWidget(self.templates_table, stretch=1)

        self.form_group = QGroupBox("Vorlage bearbeiten")
        form_layout = QFormLayout(self.form_group)
        self.project_number_edit = QLineEdit()
        self.project_number_edit.setPlaceholderText("z.B. 25344")
        self.display_name_edit = QLineEdit()
        self.display_name_edit.setPlaceholderText("Optionale Bezeichnung")
        self.default_remark_combo = QComboBox()
        self.default_remark_combo.addItem("")
        self.default_remark_combo.addItems(WORK_REMARKS)
        self.favorite_checkbox = QCheckBox("Im Zeitblock-Dialog als Favorit anzeigen")
        self.favorite_checkbox.setToolTip(
            "Favoriten erscheinen im Dialog als Schnellwahl-Buttons."
        )
        self.favorite_checkbox.setStyleSheet(_favorite_checkbox_style())
        form_layout.addRow("Projektnummer", self.project_number_edit)
        form_layout.addRow("Bezeichnung", self.display_name_edit)
        form_layout.addRow("Standardbemerkung", self.default_remark_combo)
        form_layout.addRow("Favorit", self.favorite_checkbox)
        layout.addWidget(self.form_group)

        button_row = QHBoxLayout()
        self.new_button = QPushButton("Neu")
        self.save_button = QPushButton("Speichern")
        self.delete_button = QPushButton("Löschen")
        button_row.addWidget(self.new_button)
        button_row.addWidget(self.save_button)
        button_row.addWidget(self.delete_button)
        layout.addLayout(button_row)
        self.new_button.clicked.connect(self._clear_form)
        self.save_button.clicked.connect(self._save_template)
        self.delete_button.clicked.connect(self._delete_template)
        return section

    def _build_zerf_section(self) -> QWidget:
        section = QWidget()
        layout = QVBoxLayout(section)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self._section_title("Projekte aus der ZERF-Webapp"))
        layout.addWidget(
            self._caption(
                "Die Projektliste wird einmal aus ZERF geladen und lokal gespeichert. "
                "Gefiltert wird sofort. Erst mit „Als Projektvorlage hinzufügen“ werden "
                "die ausgewählten Projekte übernommen."
            )
        )

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.load_projects_button = QPushButton("Projektliste aktualisieren")
        self.load_projects_button.setObjectName("LoadZerfProjectsButton")
        self.load_projects_button.setIcon(asset_icon("refresh-cw.svg"))
        self.load_projects_button.setIconSize(QSize(16, 16))
        self.load_projects_button.setToolTip(
            "Lädt alle in ZERF buchbaren Aufträge neu (kann je nach Anzahl einige Minuten dauern)."
        )
        self.load_projects_button.clicked.connect(self._load_or_cancel_projects)
        self.project_filter_edit = QLineEdit()
        self.project_filter_edit.setObjectName("ZerfProjectFilter")
        self.project_filter_edit.setPlaceholderText(
            "Filtern nach Nummer, Bezeichnung oder Kunde"
        )
        self.project_filter_edit.setClearButtonEnabled(True)
        self.project_filter_edit.textChanged.connect(self._apply_project_filter)
        self.only_new_checkbox = QCheckBox("Nur Projekte ohne Vorlage")
        self.only_new_checkbox.setObjectName("OnlyNewProjectsCheckbox")
        self.only_new_checkbox.setStyleSheet(_favorite_checkbox_style())
        self.only_new_checkbox.toggled.connect(
            lambda _checked: self._apply_project_filter(self.project_filter_edit.text())
        )
        controls.addWidget(self.load_projects_button)
        controls.addWidget(self.project_filter_edit, stretch=1)
        controls.addWidget(self.only_new_checkbox)
        layout.addLayout(controls)
        self.projects_progress_bar = create_busy_bar("ProjectsProgressBar")
        layout.addWidget(self.projects_progress_bar)

        self.zerf_table = QTableWidget(0, 4)
        self.zerf_table.setObjectName("ZerfProjectsTable")
        self.zerf_table.setHorizontalHeaderLabels(
            ["Projektnummer", "Bezeichnung", "Kunde", "Status"]
        )
        self.zerf_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.zerf_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.zerf_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.zerf_table.verticalHeader().setVisible(False)
        self.zerf_table.verticalHeader().setDefaultSectionSize(30)
        zerf_header = self.zerf_table.horizontalHeader()
        zerf_header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        zerf_header.setSectionResizeMode(1, QHeaderView.Stretch)
        zerf_header.setSectionResizeMode(2, QHeaderView.Interactive)
        zerf_header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.zerf_table.setColumnWidth(2, 180)
        self.zerf_table.itemSelectionChanged.connect(self._update_add_button)
        self.zerf_table.itemDoubleClicked.connect(lambda _item: self._add_selected_projects())
        self.zerf_table.setMinimumHeight(150)
        layout.addWidget(self.zerf_table, stretch=1)

        footer = QHBoxLayout()
        self.zerf_status_label = QLabel()
        self.zerf_status_label.setObjectName("ZerfProjectsStatus")
        self.zerf_status_label.setWordWrap(True)
        self.add_projects_button = QPushButton("Als Projektvorlage hinzufügen")
        self.add_projects_button.setObjectName("AddZerfProjectsButton")
        self.add_projects_button.clicked.connect(self._add_selected_projects)
        footer.addWidget(self.zerf_status_label, stretch=1)
        footer.addWidget(self.add_projects_button)
        layout.addLayout(footer)

        web_ready = self._web_configured and self._project_worker_factory is not None
        self.load_projects_button.setEnabled(web_ready)
        cached = self._catalog_store.load() if self._catalog_store is not None else None
        if cached is not None and cached.projects:
            self._show_catalog(cached)
        elif web_ready:
            self._set_zerf_status(
                "Noch keine Projektliste gespeichert. «Projektliste aktualisieren» lädt "
                "alle buchbaren Aufträge aus ZERF."
            )
        if not web_ready and cached is None:
            self.project_filter_edit.setEnabled(False)
            self._set_zerf_status(
                "Nur mit konfigurierter Webapp-Verbindung verfügbar "
                "(Messerli Web → Verbindung konfigurieren)."
            )
        self._update_add_button()
        return section

    # -------------------------------------------------------- Vorlagenliste
    def templates(self) -> list[ProjectTemplate]:
        return [ProjectTemplate.from_dict(item.to_dict()) for item in self._templates]

    def _emit_changed(self) -> None:
        self.templates_changed.emit(self.templates())

    def _rebuild_table(self) -> None:
        self._templates = sort_templates(self._templates)
        table = self.templates_table
        table.blockSignals(True)
        table.clearSelection()
        table.setRowCount(len(self._templates))
        for row, template in enumerate(self._templates):
            table.setCellWidget(row, self.VISIBLE_COLUMN, self._visibility_button(template))
            values = [
                template.project_number,
                template.display_name or "—",
                template.default_remark or "—",
                "Favorit" if template.is_favorite else "",
            ]
            for offset, value in enumerate(values, start=1):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, template.id)
                if not template.is_visible:
                    item.setForeground(QColor(HIDDEN_TEXT_COLOR))
                elif offset == 4 and template.is_favorite:
                    item.setForeground(QColor("#1D4ED8"))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                table.setItem(row, offset, item)
            spacer = QTableWidgetItem()
            spacer.setData(Qt.UserRole, template.id)
            table.setItem(row, self.VISIBLE_COLUMN, spacer)
        table.blockSignals(False)
        if self._selected_id:
            self._select_row_for(self._selected_id)
        self._refresh_zerf_status_column()

    def _visibility_button(self, template: ProjectTemplate) -> QWidget:
        container = QWidget()
        container_layout = QHBoxLayout(container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setAlignment(Qt.AlignCenter)
        button = QToolButton()
        button.setObjectName("TemplateVisibilityButton")
        button.setCheckable(True)
        button.setChecked(template.is_visible)
        button.setCursor(Qt.PointingHandCursor)
        button.setIconSize(QSize(18, 18))
        button.setFixedSize(30, 26)
        button.setAutoRaise(True)
        button.setStyleSheet(
            "QToolButton { border: none; background: transparent; border-radius: 6px; }"
            "QToolButton:hover { background: #E2E8F0; }"
        )
        self._style_visibility_button(button, template.is_visible)
        button.toggled.connect(
            lambda checked, template_id=template.id, source=button: self._set_visibility(
                template_id, checked, source
            )
        )
        container_layout.addWidget(button)
        return container

    @staticmethod
    def _style_visibility_button(button: QToolButton, visible: bool) -> None:
        button.setIcon(asset_icon("eye.svg" if visible else "eye-off.svg"))
        text = (
            "Wird beim Erfassen angezeigt – klicken zum Ausblenden"
            if visible
            else "Ausgeblendet – klicken zum Anzeigen"
        )
        button.setToolTip(text)
        button.setAccessibleName(text)

    def _set_visibility(self, template_id: str, visible: bool, button: QToolButton) -> None:
        template = self._find_template(template_id)
        if template is None:
            return
        template.is_visible = visible
        self._style_visibility_button(button, visible)
        row = self._row_for(template_id)
        if row is not None:
            for column in range(1, self.templates_table.columnCount()):
                item = self.templates_table.item(row, column)
                if item is None:
                    continue
                if not visible:
                    item.setForeground(QColor(HIDDEN_TEXT_COLOR))
                elif column == 4 and template.is_favorite:
                    item.setForeground(QColor("#1D4ED8"))
                else:
                    item.setForeground(QColor("#0F172A"))
        self._emit_changed()

    def _row_for(self, template_id: str) -> int | None:
        for row in range(self.templates_table.rowCount()):
            item = self.templates_table.item(row, 1)
            if item is not None and item.data(Qt.UserRole) == template_id:
                return row
        return None

    def _select_row_for(self, template_id: str) -> None:
        row = self._row_for(template_id)
        if row is not None:
            self.templates_table.selectRow(row)

    def _select_template(self, template_id: str) -> None:
        self._selected_id = template_id
        self._select_row_for(template_id)
        self._fill_form(self._find_template(template_id))

    def _on_table_selection(self) -> None:
        rows = self.templates_table.selectionModel().selectedRows()
        if not rows:
            return
        item = self.templates_table.item(rows[0].row(), 1)
        template_id = item.data(Qt.UserRole) if item is not None else None
        template = self._find_template(template_id)
        self._selected_id = template.id if template else None
        self._fill_form(template)

    def _fill_form(self, template: ProjectTemplate | None) -> None:
        if template is None:
            self._clear_form()
            return
        self.project_number_edit.setText(template.project_number)
        self.display_name_edit.setText(template.display_name)
        index = self.default_remark_combo.findText(template.default_remark)
        self.default_remark_combo.setCurrentIndex(max(index, 0))
        self.favorite_checkbox.setChecked(template.is_favorite)
        self.delete_button.setEnabled(True)

    def _clear_form(self) -> None:
        self._selected_id = None
        self.templates_table.clearSelection()
        self.project_number_edit.clear()
        self.display_name_edit.clear()
        self.default_remark_combo.setCurrentIndex(0)
        self.favorite_checkbox.setChecked(False)
        self.delete_button.setEnabled(False)
        self.project_number_edit.setFocus()

    def _find_template(self, template_id: str | None) -> ProjectTemplate | None:
        if not template_id:
            return None
        return next((item for item in self._templates if item.id == template_id), None)

    def _favorite_count_excluding_selected(self) -> int:
        return sum(
            1
            for item in self._templates
            if item.is_favorite and item.id != self._selected_id
        )

    def _save_template(self) -> None:
        project_number = self.project_number_edit.text().strip()
        if not project_number:
            QMessageBox.warning(self, "Vorlage", "Bitte eine Projektnummer angeben.")
            return
        if has_duplicate_project_number(
            self._templates, project_number, exclude_id=self._selected_id
        ):
            QMessageBox.warning(
                self,
                "Vorlage",
                "Diese Projektnummer existiert bereits und kann nicht doppelt gespeichert werden.",
            )
            return
        is_favorite = self.favorite_checkbox.isChecked()
        if is_favorite and self._favorite_count_excluding_selected() >= self.MAX_FAVORITES:
            QMessageBox.warning(
                self,
                "Vorlage",
                f"Es können maximal {self.MAX_FAVORITES} Favoriten gespeichert werden.",
            )
            return

        existing = self._find_template(self._selected_id)
        if existing is None:
            template = ProjectTemplate(
                project_number=project_number,
                display_name=self.display_name_edit.text().strip(),
                default_remark=self.default_remark_combo.currentText().strip(),
                is_favorite=is_favorite,
            )
            self._templates.append(template)
        else:
            template = existing
            template.project_number = project_number
            template.display_name = self.display_name_edit.text().strip()
            template.default_remark = self.default_remark_combo.currentText().strip()
            template.is_favorite = is_favorite
        self._selected_id = template.id
        self._rebuild_table()
        self._emit_changed()
        self._select_template(template.id)

    def _delete_template(self) -> None:
        template = self._find_template(self._selected_id)
        if template is None:
            return
        answer = QMessageBox.question(
            self,
            "Vorlage löschen",
            f"Vorlage „{template.display_label()}“ löschen?\n\n"
            "Bereits erfasste Zeitblöcke bleiben unverändert.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self._templates = [item for item in self._templates if item.id != template.id]
        self._selected_id = None
        self._rebuild_table()
        self._emit_changed()
        self._clear_form()

    # ----------------------------------------------------------- ZERF-Projekte
    def _set_zerf_status(self, text: str, *, error: bool = False) -> None:
        self.zerf_status_label.setText(text)
        self.zerf_status_label.setStyleSheet(
            "color: #B91C1C;" if error else "color: #475569;"
        )

    def _template_numbers(self) -> dict[str, ProjectTemplate]:
        return {
            normalize_project_number(item.project_number).casefold(): item
            for item in self._templates
        }

    def _load_or_cancel_projects(self) -> None:
        if self._project_worker is not None:
            self._project_worker.requestInterruption()
            self.load_projects_button.setEnabled(False)
            self._set_zerf_status("Wird abgebrochen …")
            return
        self._load_projects()

    def _load_projects(self) -> None:
        if self._project_worker is not None or self._project_worker_factory is None:
            return
        worker = self._project_worker_factory(self)
        if worker is None:
            return
        self._project_worker = worker
        self.load_projects_button.setText("Abbrechen")
        self.projects_progress_bar.setVisible(True)
        self._set_zerf_status("Projektliste wird aus ZERF geladen …")
        if hasattr(worker, "progress"):
            worker.progress.connect(self._set_zerf_status)
        worker.completed.connect(self._projects_loaded)
        worker.failed.connect(self._projects_failed)
        worker.finished.connect(self._project_worker_finished)
        worker.start()

    def _projects_loaded(self, result: object) -> None:
        if isinstance(result, ProjectCatalog):
            catalog = result
        else:  # Liste von Projekten (z.B. aus Tests)
            catalog = ProjectCatalog(
                loaded_at=datetime.now().isoformat(timespec="seconds"),
                day=self._projects_day,
                projects=tuple(item for item in (result or []) if isinstance(item, RemoteProject)),
            )
        if not catalog.complete:
            self._set_zerf_status(
                f"Abgebrochen – {len(catalog.projects)} Projekte gefunden, Liste nicht "
                "gespeichert. Die bisherige Liste bleibt.",
            )
            if self._catalog is None:
                self._show_catalog(catalog, update_status=False)
            return
        self._show_catalog(catalog)

    def _show_catalog(self, catalog: ProjectCatalog, *, update_status: bool = True) -> None:
        self._catalog = catalog
        self._remote_projects = list(catalog.projects)
        self.project_filter_edit.setEnabled(True)
        self._populate_zerf_table()
        if update_status:
            self._set_zerf_status(self._catalog_status_text())

    def _catalog_status_text(self) -> str:
        if self._catalog is None:
            return ""
        visible = sum(
            not self.zerf_table.isRowHidden(row) for row in range(self.zerf_table.rowCount())
        )
        total = len(self._remote_projects)
        shown = f"{visible} von {total}" if visible != total else f"{total}"
        return (
            f"{shown} Projekte · Stand {self._catalog.loaded_at_text()}. "
            "Mehrfachauswahl mit Ctrl/Shift."
        )

    def _projects_failed(self, message: str) -> None:
        self._set_zerf_status(f"Laden fehlgeschlagen: {message}", error=True)

    def _project_worker_finished(self) -> None:
        worker = self._project_worker
        self._project_worker = None
        if worker is not None:
            worker.deleteLater()
        self.load_projects_button.setText("Projektliste aktualisieren")
        self.load_projects_button.setEnabled(True)
        self.projects_progress_bar.setVisible(False)

    def _populate_zerf_table(self) -> None:
        table = self.zerf_table
        table.setUpdatesEnabled(False)
        table.setRowCount(len(self._remote_projects))
        for row, project in enumerate(self._remote_projects):
            for column, value in enumerate(
                [project.number, project_display_name(project) or "—", project.customer, ""]
            ):
                item = QTableWidgetItem(value)
                item.setData(Qt.UserRole, row)
                table.setItem(row, column, item)
        table.setUpdatesEnabled(True)
        self._refresh_zerf_status_column()
        self._apply_project_filter(self.project_filter_edit.text())

    def _refresh_zerf_status_column(self) -> None:
        if not hasattr(self, "zerf_table"):
            return
        existing = self._template_numbers()
        for row, project in enumerate(self._remote_projects):
            item = self.zerf_table.item(row, 3)
            if item is None:
                continue
            known = normalize_project_number(project.number).casefold() in existing
            item.setText("bereits Vorlage" if known else "")
            item.setForeground(QColor("#64748B"))

    def _apply_project_filter(self, text: str) -> None:
        if not hasattr(self, "zerf_table"):
            return
        needles = text.strip().casefold().split()
        only_new = self.only_new_checkbox.isChecked()
        existing = self._template_numbers() if only_new else {}
        self.zerf_table.setUpdatesEnabled(False)
        for row, project in enumerate(self._remote_projects):
            haystack = f"{project.number} {project.name} {project.customer}".casefold()
            hidden = any(needle not in haystack for needle in needles)
            if only_new and normalize_project_number(project.number).casefold() in existing:
                hidden = True
            self.zerf_table.setRowHidden(row, hidden)
        self.zerf_table.setUpdatesEnabled(True)
        if self._catalog is not None and self._project_worker is None:
            self._set_zerf_status(self._catalog_status_text())
        self._update_add_button()

    def _selected_projects(self) -> list[RemoteProject]:
        rows = sorted(
            {
                index.row()
                for index in self.zerf_table.selectionModel().selectedRows()
                if not self.zerf_table.isRowHidden(index.row())
            }
        )
        return [self._remote_projects[row] for row in rows if row < len(self._remote_projects)]

    def _update_add_button(self) -> None:
        if not hasattr(self, "add_projects_button"):
            return
        count = len(self._selected_projects()) if self._remote_projects else 0
        self.add_projects_button.setEnabled(count > 0)
        self.add_projects_button.setText(
            "Als Projektvorlage hinzufügen"
            if count <= 1
            else f"{count} als Projektvorlagen hinzufügen"
        )

    def _add_selected_projects(self) -> None:
        selected = self._selected_projects()
        if not selected:
            return
        existing = self._template_numbers()
        added = 0
        updated = 0
        last_id = ""
        for project in selected:
            number = project.number.strip()
            if not number:
                continue
            name = project_display_name(project)
            template = existing.get(normalize_project_number(number).casefold())
            if template is None:
                template = ProjectTemplate(project_number=number, display_name=name)
                self._templates.append(template)
                existing[normalize_project_number(number).casefold()] = template
                added += 1
            elif name and template.display_name != name:
                template.display_name = name
                updated += 1
            last_id = template.id
        if not added and not updated:
            self._set_zerf_status("Die ausgewählten Projekte sind bereits als Vorlage vorhanden.")
            return
        self._rebuild_table()
        self._emit_changed()
        if last_id:
            self._select_template(last_id)
        parts = []
        if added:
            parts.append(f"{added} hinzugefügt")
        if updated:
            parts.append(f"{updated} Bezeichnung(en) aktualisiert")
        self._set_zerf_status("Projektvorlagen: " + ", ".join(parts) + ".")

    def done(self, result: int) -> None:
        if self._project_worker is not None and self._project_worker.isRunning():
            self._project_worker.requestInterruption()
            self._project_worker.wait(15000)
        super().done(result)
