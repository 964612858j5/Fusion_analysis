"""
block01/ui/batch_step4_dialog.py — Batch Step 4 (Cell Feature Extraction).

Auto-scan a root directory for finished samples, present them in an editable
table (path cells get a "..." browse button), import/export the plan as CSV,
then run FeatureExtractWorker sequentially over the checked rows. A failing
sample is recorded and the batch continues with the next one.

The discovery helpers (discover_samples / _find_ome_tiff / _find_mask) are
plain os/glob functions with no Qt dependency so they can be unit-tested
headlessly.
"""

import csv
import glob
import os

from ..qt.QtCore import Qt
from ..qt.QtGui import QColor, QBrush
from ..qt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QTableWidget, QTableWidgetItem, QCheckBox, QWidget, QFileDialog,
    QMessageBox, QStyledItemDelegate, QHeaderView, QGroupBox, QProgressBar,
)

from ..config import OUTPUT_DIR
from ..workers.feature_extract_worker import FeatureExtractWorker
from .theme import widgets as theme_widgets

# ── column layout ──────────────────────────────────────────────────────
COL_CHECK      = 0
COL_SAMPLE     = 1
COL_OME_TIFF   = 2
COL_MASK       = 3
COL_OUTPUT_DIR = 4
COL_PREFIX     = 5
COL_STATUS     = 6

_COLUMNS = [
    ("☑",            30),
    ("Sample Name",  200),
    ("OME-TIFF",     300),
    ("Mask",         300),
    ("Output Dir",   300),
    ("File Prefix",  150),
    ("Status",        90),
]

_PATH_COLS = (COL_OME_TIFF, COL_MASK, COL_OUTPUT_DIR)

_BG_BAD     = QColor(80, 20, 20)
_BG_CLEAR   = QColor(0, 0, 0, 0)
_BG_DONE    = QColor(20, 60, 20)
_BG_RUNNING = QColor(60, 60, 20)
_BG_SKIP    = QColor(60, 60, 60)

_NOT_FOUND = "(not found)"


# ══════════════════════════════════════════════════════════════════════
#  Discovery (pure — no Qt)
# ══════════════════════════════════════════════════════════════════════

def _find_ome_tiff(sample_dir):
    """Find the original image under sample_dir/Scan*/ (.ome.tiff/.qptiff)."""
    for scan in sorted(glob.glob(os.path.join(sample_dir, "Scan*"))):
        if not os.path.isdir(scan):
            continue
        for f in sorted(os.listdir(scan)):
            if f.endswith(('.ome.tiff', '.ome.tif', '.qptiff')):
                return os.path.join(scan, f)
    return None


def _find_mask(seg_run_dir):
    """Find a segmentation mask file inside a seg_run directory."""
    for candidate in ("global_mask.ome.tiff", "global_mask_ROI_1.ome.tiff",
                      "global_mask.dat"):
        p = os.path.join(seg_run_dir, candidate)
        if os.path.exists(p):
            return p
    return None


def discover_samples(root_dir):
    """Scan ``root_dir`` for finished samples ready for feature extraction.

    Returns a list of dicts, one per sample directory that has at least one
    segmentation run. Missing inputs are reported as ``"(not found)"`` and the
    row is left unchecked; already-extracted samples are flagged ``done ✓`` and
    also unchecked (re-running is an explicit user choice).
    """
    results = []
    if not root_dir or not os.path.isdir(root_dir):
        return results

    for sample_dir in sorted(os.listdir(root_dir)):
        full = os.path.join(root_dir, sample_dir)
        if not os.path.isdir(full):
            continue

        ome_tiff = _find_ome_tiff(full)

        seg_runs = sorted(glob.glob(os.path.join(
            full, "**", "segmentation_runs", "seg_*"), recursive=True))
        if not seg_runs:
            continue
        latest_seg = seg_runs[-1]

        mask = _find_mask(latest_seg)
        existing = glob.glob(os.path.join(latest_seg, "*_cell_features.h5ad"))

        results.append({
            "checked": mask is not None and ome_tiff is not None and not existing,
            "sample_name": sample_dir,
            "ome_tiff": ome_tiff or _NOT_FOUND,
            "mask": mask or _NOT_FOUND,
            "output_dir": latest_seg,
            "file_prefix": f"{sample_dir}_v10",
            "status": "done ✓" if existing else "pending",
            "ome_tiff_ok": ome_tiff is not None,
            "mask_ok": mask is not None,
        })
    return results


# ══════════════════════════════════════════════════════════════════════
#  Path cell delegate (text + "..." browse button)
# ══════════════════════════════════════════════════════════════════════

class PathDelegate(QStyledItemDelegate):
    """Editor for a path column: a QLineEdit plus a "..." browse button."""

    def __init__(self, mode="file", parent=None):
        super().__init__(parent)
        self.mode = mode  # "file" or "dir"

    def createEditor(self, parent, option, index):
        editor = QWidget(parent)
        layout = QHBoxLayout(editor)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        line_edit = QLineEdit(editor)
        browse_btn = QPushButton("...", editor)
        browse_btn.setFixedWidth(30)
        layout.addWidget(line_edit)
        layout.addWidget(browse_btn)
        browse_btn.clicked.connect(lambda: self._browse(line_edit))
        editor.line_edit = line_edit
        editor.setFocusProxy(line_edit)
        return editor

    def _browse(self, line_edit):
        start = line_edit.text()
        if start == _NOT_FOUND:
            start = ""
        if self.mode == "file":
            path, _ = QFileDialog.getOpenFileName(
                None, "Select file", start,
                "Images (*.ome.tiff *.ome.tif *.qptiff *.dat *.tiff *.tif)")
        else:
            path = QFileDialog.getExistingDirectory(None, "Select directory", start)
        if path:
            line_edit.setText(path)

    def setEditorData(self, editor, index):
        editor.line_edit.setText(index.data() or "")

    def setModelData(self, editor, model, index):
        model.setData(index, editor.line_edit.text())


# ══════════════════════════════════════════════════════════════════════
#  Batch dialog
# ══════════════════════════════════════════════════════════════════════

class BatchStep4Dialog(QDialog):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Batch — Cell Feature Extraction")
        self.setModal(True)
        self.resize(1280, 640)

        self._loading = False          # suppress validation while populating
        self._current_worker = None
        self._batch_tasks = []
        self._batch_stats = []
        self._batch_idx = 0
        # Block A6 G4: Close was pressed during a run; the dialog closes once
        # the current worker's thread has ended.
        self._closing = False

        self._build_ui()

    # ── UI ──────────────────────────────────────────────────────────────

    def _build_ui(self):
        root = QVBoxLayout(self)

        # Top: root directory + scan
        top = QHBoxLayout()
        top.addWidget(QLabel("Root dir:"))
        self._root_edit = QLineEdit()
        self._root_edit.setPlaceholderText("Directory containing one folder per sample")
        top.addWidget(self._root_edit, stretch=1)
        btn_browse = QPushButton("Browse...")
        btn_browse.clicked.connect(self._browse_root)
        top.addWidget(btn_browse)
        btn_scan = QPushButton("Scan")
        btn_scan.clicked.connect(self._scan)
        top.addWidget(btn_scan)
        root.addLayout(top)

        # Middle: editable table
        self.table = QTableWidget(0, len(_COLUMNS))
        self.table.setHorizontalHeaderLabels([c[0] for c in _COLUMNS])
        for col, (_label, width) in enumerate(_COLUMNS):
            self.table.setColumnWidth(col, width)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        for col in _PATH_COLS:
            mode = "dir" if col == COL_OUTPUT_DIR else "file"
            self.table.setItemDelegateForColumn(col, PathDelegate(mode, self))
        self.table.cellChanged.connect(self._on_cell_changed)
        root.addWidget(self.table, stretch=1)

        # Row operations
        ops = QHBoxLayout()
        btn_add = QPushButton("Add Row")
        btn_add.clicked.connect(self._add_empty_row)
        ops.addWidget(btn_add)
        btn_rm = QPushButton("Remove Selected")
        btn_rm.clicked.connect(self._remove_selected)
        ops.addWidget(btn_rm)
        ops.addSpacing(20)
        btn_imp = QPushButton("Import CSV")
        btn_imp.clicked.connect(self._import_csv_dialog)
        ops.addWidget(btn_imp)
        btn_exp = QPushButton("Export CSV")
        btn_exp.clicked.connect(self._export_csv_dialog)
        ops.addWidget(btn_exp)
        ops.addStretch()
        root.addLayout(ops)

        # Statistics
        stat_box = QGroupBox("Statistics (multi-select, at least one)")
        sl = QHBoxLayout(stat_box)
        self._stat_checkboxes = {}
        for key, label, default in (
            ("mean", "mean", True), ("sum", "sum", False),
            ("median", "median", False), ("std", "std", False),
        ):
            cb = QCheckBox(label)
            cb.setChecked(default)
            sl.addWidget(cb)
            self._stat_checkboxes[key] = cb
        # Block S4-2: the h5ad is always written; a CSV only when asked
        self._csv_cb = QCheckBox("Also write CSV")
        self._csv_cb.setChecked(False)
        sl.addWidget(self._csv_cb)
        sl.addStretch()
        self._force_cb = QCheckBox("Overwrite existing results")
        self._force_cb.setChecked(False)
        sl.addWidget(self._force_cb)
        root.addWidget(stat_box)

        # Progress bar (hidden until a batch runs)
        self._progress_bar = QProgressBar()
        self._progress_bar.setVisible(False)
        self._progress_bar.setTextVisible(True)
        root.addWidget(self._progress_bar)

        # Bottom: run / close
        bottom = QHBoxLayout()
        self._run_btn = QPushButton("Run Batch")
        theme_widgets.button(self._run_btn, "run", "padding:7px 22px;font-weight:bold;")
        self._run_btn.clicked.connect(self._run_batch)
        bottom.addWidget(self._run_btn)
        bottom.addStretch()
        self._close_btn = QPushButton("Close")
        self._close_btn.clicked.connect(self.reject)
        bottom.addWidget(self._close_btn)
        root.addLayout(bottom)

    # ── scanning ──────────────────────────────────────────────────────

    def _browse_root(self):
        d = QFileDialog.getExistingDirectory(
            self, "Select root directory", self._root_edit.text() or OUTPUT_DIR)
        if d:
            self._root_edit.setText(d)

    def _scan(self):
        root_dir = self._root_edit.text().strip()
        if not root_dir or not os.path.isdir(root_dir):
            QMessageBox.warning(self, "Invalid directory",
                                "Please choose an existing root directory.")
            return
        samples = discover_samples(root_dir)
        self.table.setRowCount(0)
        for s in samples:
            self._add_row(
                checked=s["checked"], sample_name=s["sample_name"],
                ome_tiff=s["ome_tiff"], mask=s["mask"],
                output_dir=s["output_dir"], file_prefix=s["file_prefix"],
                status=s["status"],
            )
        self._validate_all()
        if not samples:
            QMessageBox.information(self, "Scan complete",
                                    "No samples with a segmentation run were found.")

    # ── table row management ──────────────────────────────────────────

    def _add_row(self, checked=True, sample_name="", ome_tiff="", mask="",
                 output_dir="", file_prefix="", status="pending"):
        self._loading = True
        try:
            row = self.table.rowCount()
            self.table.insertRow(row)

            cb = QCheckBox()
            cb.setChecked(bool(checked))
            self.table.setCellWidget(row, COL_CHECK, cb)

            for col, value in (
                (COL_SAMPLE, sample_name), (COL_OME_TIFF, ome_tiff),
                (COL_MASK, mask), (COL_OUTPUT_DIR, output_dir),
                (COL_PREFIX, file_prefix),
            ):
                self.table.setItem(row, col, QTableWidgetItem(str(value)))

            status_item = QTableWidgetItem(str(status))
            status_item.setFlags(status_item.flags() & ~Qt.ItemIsEditable)
            if "done" in status:
                self._colour_cell(status_item, _BG_DONE, status=True)
            self.table.setItem(row, COL_STATUS, status_item)
        finally:
            self._loading = False
        self._validate_row(row)
        return row

    def _add_empty_row(self):
        self._add_row(checked=False)

    def _remove_selected(self):
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()},
                      reverse=True)
        for row in rows:
            self.table.removeRow(row)

    # ── validation ────────────────────────────────────────────────────

    def _on_cell_changed(self, row, col):
        if self._loading:
            return
        if col in _PATH_COLS:
            self._validate_row(row)

    def _validate_row(self, row):
        for col in _PATH_COLS:
            item = self.table.item(row, col)
            if item is None:
                continue
            path = item.text()
            ok = bool(path) and path != _NOT_FOUND and os.path.exists(path)
            self._colour_cell(item, _BG_CLEAR if ok else _BG_BAD)

    def _validate_all(self):
        for row in range(self.table.rowCount()):
            self._validate_row(row)

    # ── CSV ───────────────────────────────────────────────────────────

    def _export_csv_dialog(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Export batch CSV", "batch_step4.csv", "CSV (*.csv)")
        if path:
            self.export_csv(path)

    def _import_csv_dialog(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Import batch CSV", "", "CSV (*.csv)")
        if path:
            self.import_csv(path)

    def export_csv(self, path):
        with open(path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["checked", "sample_name", "ome_tiff", "mask",
                             "output_dir", "file_prefix"])
            for row in range(self.table.rowCount()):
                cb = self.table.cellWidget(row, COL_CHECK)
                writer.writerow([
                    "1" if (cb and cb.isChecked()) else "0",
                    self._cell_text(row, COL_SAMPLE),
                    self._cell_text(row, COL_OME_TIFF),
                    self._cell_text(row, COL_MASK),
                    self._cell_text(row, COL_OUTPUT_DIR),
                    self._cell_text(row, COL_PREFIX),
                ])

    def import_csv(self, path):
        self.table.setRowCount(0)
        with open(path, newline="") as f:
            reader = csv.DictReader(f)
            for row_data in reader:
                self._add_row(
                    checked=row_data.get("checked", "1") == "1",
                    sample_name=row_data.get("sample_name", ""),
                    ome_tiff=row_data.get("ome_tiff", ""),
                    mask=row_data.get("mask", ""),
                    output_dir=row_data.get("output_dir", ""),
                    file_prefix=row_data.get("file_prefix", ""),
                )
        self._validate_all()

    def _cell_text(self, row, col):
        item = self.table.item(row, col)
        return item.text() if item else ""

    # ── batch execution ───────────────────────────────────────────────

    def _run_batch(self):
        tasks = []
        for row in range(self.table.rowCount()):
            cb = self.table.cellWidget(row, COL_CHECK)
            if not cb or not cb.isChecked():
                continue
            ome_tiff = self._cell_text(row, COL_OME_TIFF)
            mask = self._cell_text(row, COL_MASK)
            output_dir = self._cell_text(row, COL_OUTPUT_DIR)
            prefix = self._cell_text(row, COL_PREFIX)
            if not os.path.exists(ome_tiff) or not os.path.exists(mask):
                self._set_status(row, "error ✖ (path missing)")
                continue
            existing_h5ad = glob.glob(os.path.join(output_dir, "*_cell_features.h5ad"))
            if existing_h5ad and not self._force_cb.isChecked():
                self._set_status(row, "skipped (exists)")
                print(f"[BATCH]   ⏭ skipped: h5ad already exists ({prefix})", flush=True)
                continue
            tasks.append({"row": row, "ome_tiff": ome_tiff, "mask": mask,
                          "output_dir": output_dir, "prefix": prefix})

        if not tasks:
            QMessageBox.warning(self, "No tasks", "No valid samples selected.")
            return

        stats = [s for s, cb in self._stat_checkboxes.items() if cb.isChecked()]
        if not stats:
            QMessageBox.warning(self, "No statistics",
                                "Select at least one statistic.")
            return

        self._run_btn.setEnabled(False)
        self._batch_tasks = tasks
        self._batch_stats = stats
        self._batch_idx = 0
        self._progress_bar.setVisible(True)
        self._progress_bar.setMaximum(len(tasks))
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("Processing %v / %m")
        self._run_next()

    def _run_next(self):
        if self._closing:
            return                      # closing: no next sample, no "Done" box
        if self._batch_idx >= len(self._batch_tasks):
            self._run_btn.setEnabled(True)
            self._current_worker = None
            self._progress_bar.setFormat("Done: %v / %m")
            QMessageBox.information(
                self, "Done",
                f"Batch complete: {len(self._batch_tasks)} samples processed.")
            return

        task = self._batch_tasks[self._batch_idx]
        row = task["row"]
        self._set_status(row, "running...")
        self.table.selectRow(row)  # highlight the sample being processed

        print(f"[BATCH] [{self._batch_idx + 1}/{len(self._batch_tasks)}] {task['prefix']}", flush=True)
        print(f"[BATCH]   OME-TIFF:   {task['ome_tiff']}", flush=True)
        print(f"[BATCH]   Mask:       {task['mask']}", flush=True)
        print(f"[BATCH]   Output dir: {task['output_dir']}", flush=True)

        # Block S4-1: the worker quantifies the mask's run (its LabelStore,
        # its slide, Step0's channel sources) -- it decides where every
        # channel is read from; no correction config is looked up here.
        worker = FeatureExtractWorker(
            run_path=os.path.dirname(task["mask"]),
            output_dir=task["output_dir"],
            statistics=self._batch_stats,
            file_prefix=task["prefix"],
            write_csv=self._csv_cb.isChecked(),
        )
        worker.progress.connect(
            lambda cur, tot, msg, r=row: self._set_status(r, f"running... {msg}"))
        # FeatureExtractWorker emits extraction_done(output_dir, base_name) on
        # success — a custom signal that does not shadow QThread.finished.
        worker.extraction_done.connect(lambda *_a, r=row: self._on_worker_done(r))
        worker.error.connect(lambda e, r=row: self._on_worker_error(r, e))

        self._current_worker = worker
        worker.start()

    def _advance(self):
        self._batch_idx += 1
        self._progress_bar.setValue(self._batch_idx)
        self._run_next()

    def _on_worker_done(self, row):
        print(f"[BATCH]   ✓ done → {self._cell_text(row, COL_OUTPUT_DIR)}", flush=True)
        self._set_status(row, "done ✓")
        self._advance()

    def _on_worker_error(self, row, err):
        print(f"[BATCH]   ✖ error: {err}", flush=True)
        self._set_status(row, "error ✖")
        # A failed sample never aborts the batch — move to the next one.
        self._advance()

    # ── closing during a run (block A6 G4) ────────────────────────────

    def reject(self):
        if self._stop_then_close():
            return
        super().reject()

    def closeEvent(self, event):
        if self._stop_then_close():
            event.ignore()
            return
        super().closeEvent(event)

    def _stop_then_close(self):
        """Stop the running sample and close when its thread has ended
        (user ruling): its callbacks never reach a dialog that is gone.
        True when the close is deferred."""
        worker = self._current_worker
        if worker is None or not worker.isRunning():
            return False
        if not self._closing:
            self._closing = True
            # Listen BEFORE asking: a thread that ends between the two would
            # otherwise end unheard and leave the dialog on "Stopping…".
            worker.finished.connect(self._close_after_stop)   # QThread.finished
            worker.stop()
            self._run_btn.setEnabled(False)
            self._close_btn.setEnabled(False)
            self._progress_bar.setFormat("Stopping…")
            print("[BATCH]   stopping the current sample before closing", flush=True)
            if not worker.isRunning():
                self._close_after_stop()
        return True

    def _close_after_stop(self):
        if self._current_worker is None:
            return                      # already closed (once only)
        self._current_worker = None
        super().reject()

    def _colour_cell(self, item, background, *, status=False):
        blocked = self.table.blockSignals(True)
        try:
            light = theme_widgets.t()["name"] == "light"
            if light and status and background.alpha():
                colors = {
                    _BG_DONE.name(): ("#d9efdf", "#18552e"),
                    _BG_RUNNING.name(): ("#fff0c2", "#654900"),
                    _BG_BAD.name(): ("#f9dada", "#812626"),
                    _BG_SKIP.name(): ("#e8eaed", "#42464a"),
                }
                bg, fg = colors[background.name()]
                item.setBackground(QColor(bg))
                item.setForeground(QBrush(QColor(fg)))
            else:
                item.setBackground(background)
                item.setForeground(QBrush(QColor("#ffffff")) if light and background.alpha() else QBrush())
        finally:
            self.table.blockSignals(blocked)

    def refresh_theme(self):
        # Reapply only table presentation; keep the user's rows and values.
        blocked = self.table.blockSignals(True)
        try:
            self._validate_all()
            for row in range(self.table.rowCount()):
                item = self.table.item(row, COL_STATUS)
                if item is not None:
                    self._set_status(row, item.text())
        finally:
            self.table.blockSignals(blocked)

    def _set_status(self, row, text):
        item = self.table.item(row, COL_STATUS)
        if item is None:
            item = QTableWidgetItem()
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)
            self.table.setItem(row, COL_STATUS, item)
        item.setText(text)
        if "error" in text:
            self._colour_cell(item, _BG_BAD, status=True)
        elif "skipped" in text:
            self._colour_cell(item, _BG_SKIP, status=True)
        elif "done" in text:
            self._colour_cell(item, _BG_DONE, status=True)
        elif "running" in text:
            self._colour_cell(item, _BG_RUNNING, status=True)
        else:
            self._colour_cell(item, _BG_CLEAR, status=True)
