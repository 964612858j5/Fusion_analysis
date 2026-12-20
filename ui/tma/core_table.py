"""The TMA page's core table (F3, docs/tma_f3_page_application.md §2.1):
one row per map position, then the cores without a number and the
unassigned pieces. Columns: Run (tick, F4's choice), Position, Donor,
Sample, Status (derived from the four separate marks), Pieces, Tissue.

A click on a row is reported (`row_clicked(kind, ident, ctrl)`) -- the page
centres the map on it, or, in the custom-target mode, appends the record;
the Run tick is reported as `run_toggled(position_key, bool)`.
"""

from __future__ import annotations

from typing import Dict, List

from ...qt import is_checked
from ...qt.QtCore import Qt, Signal, QModelIndex
from ...qt.QtGui import QColor
from ...qt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel,
                             QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
                             QWidget)

COLUMNS = ("Run", "Position", "Donor", "Sample", "Status", "Pieces", "Tissue")
FILTERS = ("All", "Open items", "Numbered", "Not numbered", "Missing", "Excluded", "Empty")
STATUS_COLOR = {"已对应": "#2e7d32", "待复核": "#b26a00", "未对应": "#c62828", "缺失": "#6a1b9a",
                "空位": "#757575"}
STATUS_EN = {"已对应": "Numbered", "待复核": "To confirm", "未对应": "Not numbered", "缺失": "Missing",
             "空位": "Empty", "排除": "Excluded"}


def status_en(text: str) -> str:
    return " · ".join(STATUS_EN.get(p, p) for p in text.split("·"))


class _SelectAll(QCheckBox):
    def nextCheckState(self):
        self.setCheckState(Qt.Unchecked if is_checked(self.checkState()) else Qt.Checked)


class _CoreGrid(QTableWidget):
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_F2, Qt.Key_Return, Qt.Key_Enter):
            index = self.currentIndex()
            if index.isValid() and not self.isRowHidden(index.row()) and index.flags() & Qt.ItemIsEditable:
                self.edit(index)
                return
        super().keyPressEvent(event)


class CoreTable(QWidget):
    row_clicked = Signal(str, str, bool)      # kind ("position" / "core" / "piece"), id, ctrl held
    current_row_changed = Signal(str, str)
    run_toggled = Signal(str, bool)
    runs_set = Signal(list, bool)                 # Run all / Run none on the rows shown
    context_requested = Signal(str, str, object)   # kind, id, global position
    search_requested = Signal(str, bool)           # text, explicit Enter
    hidden_selection = Signal()
    cell_edited = Signal(str, str, int, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("Show:"))
        self.filter = QComboBox()
        self.filter.addItems(FILTERS)
        row.addWidget(self.filter)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Search by number, donor or sample")
        row.addWidget(self.find, 1)
        lay.addLayout(row)
        self.table = _CoreGrid(0, len(COLUMNS))
        self.table.setObjectName("tma_core_table")
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        self.select_all = _SelectAll("Select all")
        self.select_all.setTristate(True)
        self.select_all.setToolTip("Include all visible rows in the run. Hidden rows are unchanged.")
        self.select_all.clicked.connect(lambda _checked: self._set_shown_runs(is_checked(self.select_all.checkState())))
        lay.addWidget(self.select_all)
        self.counts = QLabel("")
        self.counts.setWordWrap(True)
        lay.addWidget(self.counts)
        self._rows: List[Dict] = []
        self._filling = False
        self.filter.currentIndexChanged.connect(self._apply_filter)
        self.find.textChanged.connect(self._apply_filter)
        self.find.textEdited.connect(self._search_edited)
        self.find.returnPressed.connect(lambda: self.search_requested.emit(self.find.text(), True))
        self.table.cellClicked.connect(self._clicked)
        self.table.currentCellChanged.connect(self._current_cell_changed)
        self.table.itemChanged.connect(self._item_changed)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context)

    def set_rows(self, rows: List[Dict], counts_text: str, read_only: bool):
        """`rows`: kind, id, run (None = no tick), position, donor, sample,
        status (Chinese key from `layout.status_text` or an English text),
        pieces, tissue."""
        self._filling = True
        self._rows = list(rows)
        # one layout pass for the whole fill: with ResizeToContents every
        # setItem re-measured the columns over all rows (17 s for 300 rows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        self.table.setUpdatesEnabled(False)
        self.table.blockSignals(True)
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            run = QTableWidgetItem("")
            if r["run"] is not None:
                flags = Qt.ItemIsUserCheckable | Qt.ItemIsSelectable
                if not read_only and r.get("scope_editable", True):
                    flags |= Qt.ItemIsEnabled
                run.setFlags(flags)
                run.setCheckState(Qt.Checked if r["run"] else Qt.Unchecked)
            else:
                run.setFlags(Qt.ItemIsSelectable | Qt.ItemIsEnabled)
            self.table.setItem(i, 0, run)
            status = r["status"]
            cells = (r["position"], r["donor"], r["sample"], status_en(status), r["pieces"], r["tissue"])
            for j, v in enumerate(cells, start=1):
                it = QTableWidgetItem("" if v is None else str(v))
                if read_only or not r.get("scope_editable", True) or j not in r.get("editable", ()):
                    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
                if j == 4:
                    key = status.split("·")[0]
                    if key in STATUS_COLOR:
                        it.setForeground(QColor(STATUS_COLOR[key]))
                self.table.setItem(i, j, it)
        self.table.blockSignals(False)
        self.table.resizeColumnsToContents()
        self.table.setUpdatesEnabled(True)
        self.counts.setText(counts_text)
        self._read_only = bool(read_only)
        self._filling = False
        self._apply_filter()
        self.set_row_permissions()

    def set_row_permissions(self):
        """Apply current row permissions without refilling the table."""
        self.table.blockSignals(True)
        for i, row in enumerate(self._rows):
            editable = row.get("scope_editable", True) and not self._read_only
            selectable = row.get("scope_visible", True)
            for col in range(len(COLUMNS)):
                item = self.table.item(i, col)
                flags = item.flags()
                flags = (flags | Qt.ItemIsSelectable) if selectable else (flags & ~Qt.ItemIsSelectable)
                if col == 0 and row["run"] is not None:
                    flags = (flags | Qt.ItemIsEnabled) if editable else (flags & ~Qt.ItemIsEnabled)
                if col > 0:
                    flags = (flags | Qt.ItemIsEditable) if editable and col in row.get("editable", ()) else (flags & ~Qt.ItemIsEditable)
                item.setFlags(flags)
        self.table.blockSignals(False)
        self._sync_select_all()

    def select_ident(self, ident: str):
        for i, r in enumerate(self._rows):
            if r["id"] == ident:
                if self.table.isRowHidden(i):
                    self.table.clearSelection()
                    self.table.setCurrentIndex(QModelIndex())
                    self.hidden_selection.emit()
                    return
                self.table.blockSignals(True)
                col = self.table.currentColumn() if self.table.currentRow() == i else 0
                self.table.selectRow(i)
                self.table.setCurrentCell(i, max(0, col))
                self.table.blockSignals(False)
                self.table.scrollToItem(self.table.item(i, 1))
                return
        self.table.clearSelection()
        self.table.setCurrentIndex(QModelIndex())

    def _apply_filter(self):
        self.table.blockSignals(True)
        f = self.filter.currentText()
        q = self.find.text().strip().lower()
        for i, r in enumerate(self._rows):
            st = r["status"]
            show = {"All": True,
                    "Open items": r["kind"] != "position" or st.split("·")[0] in ("未对应", "待复核"),
                    "Numbered": st.startswith("已对应") or st.startswith("待复核"),
                    "Not numbered": st.startswith("未对应") or r["kind"] != "position",
                    "Missing": st.startswith("缺失"),
                    "Excluded": "排除" in st,
                    "Empty": st == "空位"}[f]
            if q and not any(q in str(r.get(k) or "").lower() for k in ("position", "donor", "sample")):
                show = False
            self.table.setRowHidden(i, not show)
        current = self.table.currentRow()
        if current >= 0 and self.table.isRowHidden(current):
            self.table.clearSelection()
            self.table.setCurrentIndex(QModelIndex())
        self.table.blockSignals(False)
        self._sync_select_all()

    def _search_edited(self, text):
        self._apply_filter()
        self.search_requested.emit(text, False)

    def _sync_select_all(self):
        values = [bool(r["run"]) for i, r in enumerate(self._rows)
                  if r["run"] is not None and r.get("scope_editable", True) and not self.table.isRowHidden(i)]
        self.select_all.blockSignals(True)
        self.select_all.setEnabled(bool(values) and not getattr(self, "_read_only", True))
        self.select_all.setCheckState(Qt.Checked if values and all(values) else
                                      Qt.PartiallyChecked if any(values) else Qt.Unchecked)
        self.select_all.blockSignals(False)

    def _clicked(self, row, col):
        if col == 0 or not (0 <= row < len(self._rows)):
            return
        from ...qt.QtWidgets import QApplication
        ctrl = bool(QApplication.keyboardModifiers() & Qt.ControlModifier)
        r = self._rows[row]
        self.row_clicked.emit(r["kind"], r["id"], ctrl)

    def _current_cell_changed(self, row, col, previous_row, previous_col):
        if row != previous_row and 0 <= row < len(self._rows) and not self._filling:
            r = self._rows[row]
            self.current_row_changed.emit(r["kind"], r["id"])

    def _context(self, pos):
        row = self.table.rowAt(pos.y())
        if 0 <= row < len(self._rows):
            r = self._rows[row]
            self.context_requested.emit(r["kind"], r["id"], self.table.viewport().mapToGlobal(pos))

    def _set_shown_runs(self, on):
        """Run on / off for every tickable position row the filter shows."""
        if getattr(self, "_read_only", False):
            return
        keys = [r["id"] for i, r in enumerate(self._rows)
                if r["run"] is not None and r.get("scope_editable", True) and not self.table.isRowHidden(i) and bool(r["run"]) != on]
        if keys:
            self.runs_set.emit(keys, bool(on))

    def _item_changed(self, item):
        if self._filling:
            return
        if self.table.isRowHidden(item.row()):
            self.table.blockSignals(True)
            r = self._rows[item.row()]
            if item.column() == 0 and r['run'] is not None:
                item.setCheckState(Qt.Checked if r['run'] else Qt.Unchecked)
            elif item.column() > 0:
                item.setText(str(r.get(COLUMNS[item.column()].lower()) or ''))
            self.table.blockSignals(False)
            return
        r = self._rows[item.row()]
        if item.column() != 0:
            if item.column() in r.get("editable", ()):
                self.cell_edited.emit(r["kind"], r["id"], item.column(), item.text())
            return
        if r["run"] is None:
            return
        self.run_toggled.emit(r["id"], is_checked(item.checkState()))
