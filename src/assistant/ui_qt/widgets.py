"""Small widget helpers shared by the pages."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Iterable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QLabel,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from assistant.i18n import tr
from assistant.ui_qt.style import STATUS_COLORS


def title(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("PageTitle")
    return label


def muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("Muted")
    label.setWordWrap(True)
    return label


def make_table(headers: Sequence[str], stretch: int = -1) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(list(headers))
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setStretchLastSection(stretch < 0)
    if stretch >= 0:
        header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    return table


def fill_table(table: QTableWidget, rows: Iterable[Sequence[Any]], *, status_col: int = -1,
               keys: Sequence[Any] | None = None) -> None:
    """Replace the rows. ``keys[i]`` is stored as UserRole on column 0."""
    rows = list(rows)
    selected = current_key(table)
    table.setUpdatesEnabled(False)
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            item = QTableWidgetItem("" if value is None else str(value))
            if c == status_col:
                color = STATUS_COLORS.get(str(value).lower())
                if color:
                    item.setForeground(QColor(color))
            if c == 0 and keys is not None:
                item.setData(Qt.ItemDataRole.UserRole, keys[r])
            table.setItem(r, c, item)
    table.setUpdatesEnabled(True)
    if selected is not None and keys is not None:
        for r, key in enumerate(keys):
            if key == selected:
                table.selectRow(r)
                break


def current_key(table: QTableWidget) -> Any:
    row = table.currentRow()
    if row < 0:
        return None
    item = table.item(row, 0)
    return item.data(Qt.ItemDataRole.UserRole) if item is not None else None


def ask(parent: QWidget, text: str, title_text: str = "Подтверждение") -> bool:
    return QMessageBox.question(parent, title_text, text) == QMessageBox.StandardButton.Yes


def short_time(iso: str) -> str:
    """ISO timestamp (UTC) -> local 'dd.mm HH:MM:SS'."""
    if not iso:
        return ""
    try:
        return datetime.fromisoformat(iso).astimezone().strftime("%d.%m %H:%M:%S")
    except ValueError:
        return iso[:19]


class ModelSelector(QComboBox):
    """«Модель: авто / groq:… / nvidia:…» — one per page, all kept in step through UiState."""

    AUTO = "Авто (по цепочке, с резервом)"

    def __init__(self, ui_state: Any) -> None:
        super().__init__()
        self.ui = ui_state
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(22)
        self.setToolTip(tr("Основная модель. Если она недоступна или упёрлась в лимит, Jarvis сам переключится на "
                           "следующую из цепочки."))
        self.reload()
        self.currentIndexChanged.connect(self._picked)
        ui_state.model_changed.connect(self._follow)

    def reload(self) -> None:
        self.blockSignals(True)
        self.clear()
        self.addItem(self.AUTO, "")
        for ref in self.ui.app.model_options():
            self.addItem(ref, ref)
        self.setCurrentIndex(max(0, self.findData(self.ui.model)))
        self.blockSignals(False)

    def _picked(self, _index: int) -> None:
        self.ui.set_model(str(self.currentData() or ""))

    def _follow(self, ref: str) -> None:
        index = self.findData(ref)
        if index >= 0 and index != self.currentIndex():
            self.blockSignals(True)
            self.setCurrentIndex(index)
            self.blockSignals(False)
