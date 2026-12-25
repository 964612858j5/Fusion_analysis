"""
block01/ui/step4_page.py — Step4Page (Cell Feature Extraction).
"""

import os

from ..qt import QtWidgets
from ..qt import is_deleted, is_checked
from ..qt.QtCore import QProcess, QTimer, Qt, Signal
from ..qt.QtWidgets import (
    QWidget, QScrollArea, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QGroupBox, QProgressBar, QMessageBox, QFileDialog, QComboBox,
)

from .theme import widgets as theme_widgets
from .step1_presegmentation.results_panel import _AllCheck
from ..config import OUTPUT_DIR
from .step_frame import FRAME_TAB_QSS, StepFrame, StepFrameMetrics, free_tab_bar
from ..core import quant_engine as qe
from ..core import quant_sources as qs
from ..workers.feature_extract_worker import (
    FeatureExtractWorker, default_output_dir, output_base,
)

# ══════════════════════════════════════════════════════════════════════
#  Step 4 Page  — Cell Feature Extraction
# ══════════════════════════════════════════════════════════════════════



class Step4Page(QWidget):

    go_back = Signal()

    def __init__(self, parent=None, metrics=None, title_bar=None):
        super().__init__(parent)
        # The page frame (block A1b S4): the window hands over the one
        # `StepFrameMetrics` and a title bar built like Step3's; a page
        # standing on its own (the page-level tests) measures its own.
        self._frame_metrics_in = metrics
        self._title_bar_in = title_bar
        self._worker = None
        self._running = False
        self._open_slide = ""
        self._job = None            # the resolved QuantJob, or None
        # SpatialData export: the checked Python, and the check under way
        self._sd_python = None
        self._sd_check = None
        # Block A6 G4: the controls' own enabled states, kept while the page
        # is frozen for a run and put back after it.
        self._frozen_states = None
        self._pending_run = None     # (run_dir, roi_name, open_slide) handed over mid-run
        self._build_ui()

    # ── public API ────────────────────────────────────────────────────

    def set_run(self, run_dir, roi_name=None, open_slide=None):
        """The (run, region) Step4 quantifies -- MainWindow hands over
        Step3's choice. The slide is the run's own; `open_slide` is the one
        open in the program (a run of another slide is refused)."""
        if self._running:
            # Block A6 G4: the page is frozen while it computes; the run it
            # is quantifying is not swapped underneath it. The hand-over is
            # kept and opened when the extraction ends.
            current = getattr(self._job, "run_dir", "") if self._job is not None else ""
            if run_dir and (os.path.abspath(run_dir) != os.path.abspath(current or "")
                            or roi_name not in (None, getattr(self._job, "roi_name", None))):
                self._pending_run = (run_dir, roi_name, open_slide)
                self._pending_lbl.setText(
                    f"Another run was chosen: {run_dir}"
                    + (f"  ({roi_name})" if roi_name else "")
                    + ". It is opened when this extraction ends.")
                self._pending_lbl.setVisible(True)
                print(f"[Step4] {run_dir!r} will be opened when the extraction ends")
            elif run_dir:                 # the run it is quantifying, chosen again
                self._pending_run = None
                self._pending_lbl.setVisible(False)
            return
        if open_slide is not None:
            self._open_slide = open_slide or ""
        self._run_edit.blockSignals(True)
        self._run_edit.setText(run_dir or "")
        self._run_edit.blockSignals(False)
        self._load_run(roi_name)

    def refusal(self):
        """Why `Extract Features` is unavailable ('' when it is available)."""
        return self._reason_lbl.text() if self._job is None else ""

    def _load_run(self, roi_name=None):
        """Fill the region list for the run in the field, then resolve."""
        path = self._run_edit.text().strip()
        loaded = os.path.abspath(path) if path else ""
        if roi_name is None and loaded and loaded == self.__dict__.get("_loaded_run"):
            roi_name = self._roi_combo.currentData()     # the same run again: keep the choice
        self._loaded_run = loaded
        self._roi_combo.blockSignals(True)
        self._roi_combo.clear()
        self._all_note.hide()
        self._skipped_lbl.hide()
        self._skipped_lbl.clear()
        regions = []
        skipped = []
        count = 0
        if path:
            try:
                run = qs.open_run(path)
                regions = qs.run_regions(run)
                skipped = run.meta.get("skipped_rois") or []
                records = run.meta.get("rois")
                count = len(records) if isinstance(records, list) else len(regions)
            except qs.QuantSourceError as exc:
                self._set_job(None, str(exc))
                self._roi_combo.blockSignals(False)
                return
        self._skipped_lbl.setText("\n".join(
            f"{r.get('roi_name', '')} was skipped in this run: {r.get('reason', '')}"
            for r in skipped))
        self._skipped_lbl.setVisible(bool(skipped))
        if count > 1:
            self._roi_combo.addItem(f"All ROIs ({count})", None)
        for name, _bbox in regions:
            self._roi_combo.addItem(name, name)
        if roi_name is not None and self._roi_combo.findData(roi_name) >= 0:
            self._roi_combo.setCurrentIndex(self._roi_combo.findData(roi_name))
        self._roi_combo.setEnabled(count > 1)
        self._roi_combo.blockSignals(False)
        self._resolve()

    def _resolve(self, set_output=True):
        path = self._run_edit.text().strip()
        if not path:
            self._set_job(None, "Choose a Step 2 result (its run folder).")
            return
        roi = self._roi_combo.currentData()
        all_rois = self._roi_combo.currentIndex() >= 0 and roi is None
        self._all_note.setVisible(all_rois)
        self._jobs = []
        try:
            if all_rois:
                jobs, _ = qs.resolve_run_jobs(path, self._open_slide or None)
                self._jobs = [job for _, job in jobs]
                job = self._jobs[0]
            else:
                job = qs.resolve_quant_job(path, roi, self._open_slide or None)
                self._jobs = [job]
        except qs.QuantSourceError as exc:
            self._set_job(None, str(exc))
            return
        self._set_job(job, "")
        # Block RM (§5): a result of a project is quantified into a new quant
        # run of its chain; the folder is not the user's to choose then.
        from ..utils import run_store
        # the same test run_extraction uses (codex: an unpublished segment_*
        # folder is not re-routed, so the placeholder must not be offered)
        in_chain = (run_store.kind_of(job.run_dir) == "segment"
                    and run_store.is_done(job.run_dir))
        self._out_edit.setReadOnly(in_chain)
        self._out_edit.setToolTip("A new quant run of this result's chain, named by "
                                  "the date and time Run is pressed; the real folder "
                                  "is shown here once it has been written"
                                  if in_chain else "")
        if set_output or in_chain:
            self._out_edit.setText(default_output_dir(job, all_rois=all_rois))

    def _set_job(self, job, reason):
        self._job = job
        if job is None:
            self._slide_lbl.setText("—")
            self._source_lbl.setText("")
            self._reason_lbl.setText(reason)
            self._reason_lbl.setVisible(bool(reason))
        else:
            n_corr = sum(1 for c in job.channels if c.kind == "corrected")
            self._slide_lbl.setText(job.slide)
            what = "nuclei (this result has no cell mask)" if job.compartment == qs.NUCLEUS \
                else "cells"
            self._source_lbl.setText(
                f"{sum(j.n_objects for j in self._jobs):,} labelled {what} · {len(job.channels)} channels: "
                f"{len(job.channels) - n_corr} raw, {n_corr} from Step 0's correction")
            self._reason_lbl.setText("")
            self._reason_lbl.setVisible(False)
        self._apply_job_to_scope(job)

    def _update_run_button(self):
        self._btn_run.setEnabled(self._job is not None and not self._running
                                 and not self.__dict__.get("_scope_blocked", False)
                                 and self.__dict__.get("_sd_check") is None)

    # ── output scope (block S4-2) ─────────────────────────────────────

    NO_NUCLEI = 'this result has no nuclei beside its cells'

    def _apply_job_to_scope(self, job):
        """What the chosen result can give: nucleus / cytoplasm and the
        nuclear summary need a cell run that kept its nuclei (checked by
        default then); a nuclei-only run's primary object is the nucleus."""
        jobs = self.__dict__.get("_jobs", []) if job is not None else []
        missing = next((j for j in jobs if not j.has_nuclei), None)
        has_nuc = bool(job is not None and jobs and missing is None)
        nuclei_only = bool(job is not None and job.compartment == qs.NUCLEUS)
        key = None if job is None else (job.run_dir, self._roi_combo.currentData(), has_nuc, job.compartment)
        if key is not None and key == self.__dict__.get("_scope_key"):
            self._update_scope()             # the same result again: keep the user's choice
            return
        self._scope_key = key
        self._marker_list.blockSignals(True)
        self._marker_list.clear()
        for c in (job.channels if job is not None else ()):
            item = QtWidgets.QListWidgetItem(c.name)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
            self._marker_list.addItem(item)
        self._marker_list.blockSignals(False)
        self._region_checks['cell'].setText('Nucleus' if nuclei_only else 'Whole cell')
        for cb in (self._region_checks['nucleus'], self._region_checks['cytoplasm'],
                   self._feature_checks['nuclear_summary']):
            cb.blockSignals(True)
            cb.setEnabled(has_nuc)
            cb.setChecked(has_nuc)
            cb.setToolTip('' if has_nuc else
                          ('the primary objects are already nuclei' if nuclei_only
                           else (f"{missing.roi_name} — this run has no nuclei beside its cells: nucleus / cytoplasm are not available"
                                 if len(jobs) > 1 and missing else self.NO_NUCLEI)))
            cb.blockSignals(False)
        self._update_scope()

    def scope(self):
        """(statistics, regions, features, write_csv) as checked."""
        stats = [k for k, cb in self._stat_checks.items() if cb.isChecked()]
        regions = [k for k in ('nucleus', 'cytoplasm')
                   if self._region_checks[k].isEnabled() and self._region_checks[k].isChecked()]
        features = [k for k in ('morphology', 'nuclear_summary')
                    if self._feature_checks[k].isEnabled() and self._feature_checks[k].isChecked()]
        return stats, regions, features, self._output_checks['csv'].isChecked()

    # ── block RM §6: Step4's draft (what to compute, how to write it) ──

    def draft(self):
        stats, regions, features, csv = self.scope()
        dist, markers = self.distribution_scope()
        return {"statistics": stats, "regions": regions, "features": features,
                "csv": bool(csv), "spatialdata": self._output_checks['spatialdata'].isChecked(),
                "distribution": dist, "markers": markers,
                "prefix": self._prefix_edit.text().strip()}

    def apply_draft(self, draft):
        """Put a saved Step4 draft back (checks that are not available for
        the chosen result stay as they are)."""
        d = dict(draft or {})
        for key, cb in self._stat_checks.items():
            cb.setChecked(key in (d.get("statistics") or []))
        for key in ("nucleus", "cytoplasm"):
            if self._region_checks[key].isEnabled():
                self._region_checks[key].setChecked(key in (d.get("regions") or []))
        for key in ("morphology", "nuclear_summary"):
            if self._feature_checks[key].isEnabled():
                self._feature_checks[key].setChecked(key in (d.get("features") or []))
        self._output_checks['csv'].setChecked(bool(d.get("csv")))
        sd = self._output_checks['spatialdata']
        sd.blockSignals(True)                  # a saved tick does not open the chooser here:
        sd.setChecked(bool(d.get("spatialdata")))   # the Python is looked up quietly
        sd.blockSignals(False)
        if sd.isChecked() and self._sd_python is None:
            self._start_sd_check(None)
        for key, cb in self._dist_checks.items():
            cb.setChecked(key in (d.get("distribution") or []))
        wanted = set(d.get("markers") or [])
        for i in range(self._marker_list.count()):
            item = self._marker_list.item(i)
            item.setCheckState(Qt.Checked if item.text() in wanted else Qt.Unchecked)
        self._prefix_edit.setText(str(d.get("prefix") or ""))
        self._update_scope()
        return True

    def distribution_scope(self):
        """(distribution statistics, markers in slide order) as checked."""
        dist = [k for k, cb in self._dist_checks.items() if cb.isChecked()]
        markers = [self._marker_list.item(i).text() for i in range(self._marker_list.count())
                   if is_checked(self._marker_list.item(i).checkState())]
        return dist, markers

    def _update_scope(self):
        stats, regions, features, csv = self.scope()
        dist, markers = self.distribution_scope()
        self._marker_list.setVisible(bool(dist))
        self._marker_all.setVisible(bool(dist))
        count = self._marker_list.count()
        checked = len(markers)
        self._marker_all.blockSignals(True)
        self._marker_all.setCheckState(Qt.Checked if count and checked == count else
                                       Qt.Unchecked if not checked else Qt.PartiallyChecked)
        self._marker_all.blockSignals(False)
        self._marker_all.setEnabled(bool(count))
        self._scope_blocked = bool(dist and not markers)
        base = output_base(self._prefix_edit.text().strip())
        sd_on = self._output_checks['spatialdata'].isChecked()
        files = ([f'{base}.h5ad', f'{base}_provenance.json'] + ([f'{base}.csv'] if csv else [])
                 + ([f'{base}.spatialdata.zarr'] if sd_on else []))
        job = self._job
        primary = 'nucleus' if (job is not None and job.compartment == qs.NUCLEUS) else 'cell'
        x = f'X = {primary} {stats[0]}' if stats else '⚠  choose at least one statistic'
        if dist and not markers:
            x += '     ·     ⚠  choose the markers for the distribution statistics'
        elif dist:
            x += f'     ·     distribution: {len(markers)} marker' + ('s' if len(markers) > 1 else '')
        if sd_on and self.__dict__.get("_sd_check") is not None:
            x += '     ·     checking the SpatialData Python…'
        self._prefix_info.setText('Outputs:  ' + '   '.join(files) + '     ·     ' + x)
        risky = bool((regions or 'nuclear_summary' in features) and any(
            j.has_nuclei and j.seam_merge is None for j in self.__dict__.get("_jobs", [])))
        self._risk_lbl.setText(
            'Risk: this result was made before Step 2\'s tile-seam fix — a few nuclei on tile '
            'seams may lie partly outside their cell, so the nucleus / cytoplasm values of '
            'those cells carry that error (the provenance file counts them). Re-run Step 2 '
            'to remove it.' if risky else '')
        self._risk_lbl.setVisible(risky)
        self._update_run_button()

    def _select_all_markers(self):
        state = Qt.Checked if is_checked(self._marker_all.checkState()) else Qt.Unchecked
        self._marker_list.blockSignals(True)
        for i in range(self._marker_list.count()):
            self._marker_list.item(i).setCheckState(state)
        self._marker_list.blockSignals(False)
        self._update_scope()

    # ── UI ────────────────────────────────────────────────────────────

    def _build_ui(self):
        # ONE `StepFrame` in its wide mode (block A1b S4, S0 ruling 4): the
        # page's single column is the frame's one merged slot. `root` is that
        # column's layout, put into the slot at assembly.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        root = QVBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        def _box(label, color):
            b = QGroupBox(label)
            b.setProperty("ds", "g2_panel_" + color.lstrip("#"))
            b.setStyleSheet('QGroupBox{border-width:1px;border-style:solid;border-radius:5px;margin-top:4px;font-weight:bold;font-size:11px;}')
            return b

        def _file_row(parent_lay, label, placeholder, btn_slot):
            r   = QHBoxLayout()
            r.addWidget(QLabel(label))
            ed  = QtWidgets.QLineEdit()
            ed.setPlaceholderText(placeholder)
            ed.setStyleSheet('font-size:11px;')
            r.addWidget(ed, stretch=1)
            btn = QPushButton('Browse')
            btn.setFixedWidth(64)
            btn.clicked.connect(btn_slot)
            r.addWidget(btn)
            parent_lay.addLayout(r)
            return ed

        # ── Input files ───────────────────────────────────────────────
        inp = _box('Input Files', '#61afef')
        il  = QVBoxLayout(inp)

        self._run_edit = _file_row(
            il, 'Run:',
            'a Step 2 result (its run folder)',
            self._browse_run,
        )
        self._run_edit.editingFinished.connect(lambda: self._load_run())
        roi_row = QHBoxLayout()
        roi_row.addWidget(QLabel('Region:'))
        self._roi_combo = QComboBox()
        self._roi_combo.setStyleSheet('font-size:11px;')
        self._roi_combo.currentIndexChanged.connect(lambda _i: self._resolve())
        roi_row.addWidget(self._roi_combo, stretch=1)
        il.addLayout(roi_row)
        self._all_note = QLabel("All ROIs are included, even when hidden in Step3.")
        self._all_note.setProperty("ds", "g3_text3")
        self._all_note.setStyleSheet("font-size:10px;")
        self._all_note.hide()
        il.addWidget(self._all_note)
        self._skipped_lbl = QLabel("")
        self._skipped_lbl.setProperty("ds", "g3_text3")
        self._skipped_lbl.setStyleSheet("font-size:10px;")
        self._skipped_lbl.setWordWrap(True)
        self._skipped_lbl.hide()
        il.addWidget(self._skipped_lbl)
        slide_row = QHBoxLayout()
        slide_row.addWidget(QLabel('Slide:'))
        self._slide_lbl = QLabel('—')
        self._slide_lbl.setProperty("ds", "g3_text2")
        self._slide_lbl.setStyleSheet('font-size:11px;')
        self._slide_lbl.setToolTip("The run's own slide: intensities are read from it, and "
                                   "from Step 0's saved correction for corrected channels")
        slide_row.addWidget(self._slide_lbl, stretch=1)
        il.addLayout(slide_row)
        self._source_lbl = QLabel('')
        self._source_lbl.setProperty("ds", "g3_text3")
        self._source_lbl.setStyleSheet('font-size:10px;')
        il.addWidget(self._source_lbl)
        self._reason_lbl = QLabel('Choose a Step 2 result (its run folder).')
        self._reason_lbl.setWordWrap(True)
        self._reason_lbl.setProperty("ds", "g3_danger")
        self._reason_lbl.setStyleSheet('font-size:11px;')
        il.addWidget(self._reason_lbl)
        root.addWidget(inp)

        # ── Output scope questionnaire (block S4-2) ─────────────────────
        # Groups open by default, each folded by the arrow on its title line.
        # Only the checked combinations are computed.
        scope = _box('What to quantify', '#e5c07b')
        sl = QVBoxLayout(scope)

        def _group(title):
            head = QHBoxLayout()
            arrow = QtWidgets.QToolButton()
            arrow.setArrowType(Qt.DownArrow)
            arrow.setAutoRaise(True)
            arrow.setCheckable(True)
            arrow.setChecked(True)
            name = QLabel(title)
            name.setProperty('ds', 'g3_group')
            name.setStyleSheet('font-size:11px;font-weight:bold;')
            head.addWidget(arrow)
            head.addWidget(name)
            head.addStretch()
            sl.addLayout(head)
            body = QWidget()
            row = QHBoxLayout(body)
            row.setContentsMargins(24, 0, 0, 4)
            sl.addWidget(body)

            def fold(opened, arrow=arrow, body=body):
                arrow.setArrowType(Qt.DownArrow if opened else Qt.RightArrow)
                body.setVisible(opened)
            arrow.toggled.connect(fold)
            return row, arrow, body

        def _checks(row, defs):
            out = {}
            for key, label, default in defs:
                cb = QtWidgets.QCheckBox(label)
                cb.setChecked(default)
                cb.setStyleSheet('font-size:11px;')
                cb.toggled.connect(lambda _on: self._update_scope())
                row.addWidget(cb)
                out[key] = cb
            row.addStretch()
            return out

        self._groups = {}
        row, arrow, body = _group('Statistics')
        self._groups['statistics'] = (arrow, body)
        self._stat_checks = _checks(row, [
            ('mean', 'Mean', True), ('sum', 'Sum (total int.)', True),
            ('std', 'Std dev', True), ('min', 'Min', True), ('max', 'Max', True)])
        # block S4-3: distribution statistics, slow, for the chosen markers
        dist_w = QWidget()
        dl = QVBoxLayout(dist_w)
        dl.setContentsMargins(24, 0, 0, 4)
        drow = QHBoxLayout()
        dlab = QLabel('Distribution (slow):')
        dlab.setProperty('ds', 'g3_dist')
        dlab.setStyleSheet('font-size:11px;')
        drow.addWidget(dlab)
        self._dist_checks = _checks(drow, [
            ('median', 'Median', False), ('p90', 'P90', False), ('p95', 'P95', False),
            ('gini', 'Gini', False)])
        dl.addLayout(drow)
        self._marker_all = _AllCheck("Select all")
        self._marker_all.clicked.connect(self._select_all_markers)
        self._marker_all.setVisible(False)
        dl.addWidget(self._marker_all)
        self._marker_list = QtWidgets.QListWidget()
        self._marker_list.setMaximumHeight(110)
        self._marker_list.setStyleSheet('font-size:11px;')
        self._marker_list.setToolTip('Markers for the distribution statistics')
        self._marker_list.itemChanged.connect(lambda _item: self._update_scope())
        self._marker_list.setVisible(False)
        dl.addWidget(self._marker_list)
        sl.addWidget(dist_w)
        arrow.toggled.connect(dist_w.setVisible)
        self._dist_widget = dist_w
        row, arrow, body = _group('Expression regions  (for the expression values only)')
        self._groups['regions'] = (arrow, body)
        self._region_checks = _checks(row, [
            ('cell', 'Whole cell', True), ('nucleus', 'Nucleus', False),
            ('cytoplasm', 'Cytoplasm', False)])
        row, arrow, body = _group('Features')
        self._groups['features'] = (arrow, body)
        self._feature_checks = _checks(row, [
            ('expression', 'Expression', True), ('morphology', 'Morphology', True),
            ('nuclear_summary', 'Nuclear summary', False)])
        row, arrow, body = _group('Outputs')
        self._groups['outputs'] = (arrow, body)
        self._output_checks = _checks(row, [('h5ad', 'h5ad', True), ('csv', 'CSV', False),
                                            ('spatialdata', 'SpatialData', False)])
        self._output_checks['spatialdata'].setToolTip(
            'Also a SpatialData zarr (labels, cell table, Regions outlines), written by a '
            'Python that has spatialdata (e.g. Step5\'s environment)')
        self._output_checks['spatialdata'].toggled.connect(self._spatialdata_toggled)
        for cb in (self._region_checks['cell'], self._feature_checks['expression'],
                   self._output_checks['h5ad']):
            cb.setEnabled(False)                     # always there
            cb.setToolTip('Always computed / written')
        self._risk_lbl = QLabel('')
        self._risk_lbl.setWordWrap(True)
        self._risk_lbl.setProperty("ds", "g3_warning")
        self._risk_lbl.setStyleSheet('font-size:11px;')
        self._risk_lbl.setVisible(False)
        sl.addWidget(self._risk_lbl)
        root.addWidget(scope)
        out = _box('Output', '#98c379')
        ol  = QVBoxLayout(out)
        self._out_edit = _file_row(
            ol, 'Output dir:',
            OUTPUT_DIR,
            lambda: self._out_edit.setText(
                QFileDialog.getExistingDirectory(self, 'Select output dir')
            )
        )

        # Filename prefix row
        prefix_row = QHBoxLayout()
        prefix_row.addWidget(QLabel('Filename prefix (optional):'))
        self._prefix_edit = QtWidgets.QLineEdit()
        self._prefix_edit.setPlaceholderText('Leave blank for the default: cell_features.h5ad')
        self._prefix_edit.setStyleSheet('font-size:11px;')
        prefix_row.addWidget(self._prefix_edit, stretch=1)
        ol.addLayout(prefix_row)

        self._prefix_info = QLabel('')
        self._prefix_info.setProperty("ds", "g3_text3")
        self._prefix_info.setStyleSheet('font-size:10px;')
        ol.addWidget(self._prefix_info)
        self._prefix_edit.textChanged.connect(lambda _t: self._update_scope())
        root.addWidget(out)

        # ── Progress ──────────────────────────────────────────────────
        self._prog_bar = QProgressBar()
        self._prog_bar.setRange(0, 100)
        self._prog_bar.setProperty('ds', 'g2_progress_bar')
        self._prog_bar.setStyleSheet('QProgressBar{border-width:1px;border-style:solid;border-radius:3px;text-align:center;height:18px;}QProgressBar::chunk{border-radius:3px;}')
        root.addWidget(self._prog_bar)

        self._prog_lbl = QLabel('—')
        self._prog_lbl.setProperty("ds", "g3_text2")
        self._prog_lbl.setStyleSheet('font-size:11px;padding:2px;')
        self._prog_lbl.setWordWrap(True)
        root.addWidget(self._prog_lbl)

        # Block A6 (user ruling 2026-10-02, option b): a run handed over
        # while this page computes is opened when the extraction ends.
        self._pending_lbl = QLabel('')
        self._pending_lbl.setProperty("ds", "g3_warning")
        self._pending_lbl.setStyleSheet('font-size:10px;padding:2px;')
        self._pending_lbl.setWordWrap(True)
        self._pending_lbl.setVisible(False)
        root.addWidget(self._pending_lbl)

        root.addStretch()

        # ── Navigation ────────────────────────────────────────────────
        nav = QHBoxLayout()

        # (no "Back to Step 3": the step bar is the way back -- user ruling
        # 2026-11-03)
        nav.addStretch()

        self._batch_btn = QPushButton('Batch...')
        theme_widgets.button(self._batch_btn, "panel", "padding:6px 16px;")
        self._batch_btn.clicked.connect(self._open_batch)
        nav.addWidget(self._batch_btn)
        # Hidden (user ruling 2026-10-31, docs/v17_review_fixes_plan.md §2):
        # the dialog globs the legacy `segmentation_runs/seg_*` layout,
        # quantifies only the first region and reports success when every
        # sample failed. Kept in code until it is rebuilt.
        self._batch_btn.setVisible(False)

        self._btn_run = QPushButton('▶  Extract Features')
        theme_widgets.button(self._btn_run, "run",
                             "padding:7px 22px;font-size:13px;font-weight:bold;")
        self._btn_run.clicked.connect(self._run)
        self._btn_run.setEnabled(False)
        nav.addWidget(self._btn_run)

        # Stop right of Extract, as on Step2; Run's size in the danger
        # colours (user ruling 2026-11-17)
        self._btn_stop = QPushButton('Stop')
        self._btn_stop.setEnabled(False)
        theme_widgets.button(self._btn_stop, "danger",
                             "padding:7px 14px;font-size:13px;font-weight:bold;")
        self._btn_stop.clicked.connect(self._stop)
        nav.addWidget(self._btn_stop)

        self._assemble_frame(outer, root, nav)
        self._apply_job_to_scope(None)

    def _assemble_frame(self, outer, column, nav):
        """Put the page into its wide `StepFrame` (block A1b S4).

            title slot   `Step 4 — Cell Feature Extraction`
            tab row      blank
            merged slot  the page's one column, as before
            bottom slot  stretch | Batch... | Extract | Stop
        """
        title_bar = self._title_bar_in
        if title_bar is None:
            title_bar = QLabel('Step 4 — Cell Feature Extraction')
            title_bar.setProperty('ds', 'g3_title')
            title_bar.setStyleSheet('font-size:12px;font-weight:bold;'
                                    'padding:4px 8px;')
        metrics = self._frame_metrics_in
        if metrics is None:
            title_bar.ensurePolished()
            metrics = StepFrameMetrics(
                title_height=title_bar.sizeHint().height(),
                bottom_height=max(nav.sizeHint().height(), 38),
                tab_qss=FRAME_TAB_QSS)
        frame = StepFrame(metrics, free_tab_bar, wide=True)
        self._frame = frame
        frame.set_title(title_bar)
        # The column scrolls when the window is short (W2b: 1080p at 150% is
        # 720 logical px); the bottom slot's Stop / Extract stay in view.
        holder = QWidget()
        holder.setLayout(column)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setStyleSheet('QScrollArea{border:none;background:transparent;}')
        scroll.setWidget(holder)
        self._column_scroll = scroll
        frame.wide_layout.addWidget(scroll)
        frame.bottom_layout.addLayout(nav)
        outer.addWidget(frame)

    # ── helpers ───────────────────────────────────────────────────────

    def _pick_run_folder(self):
        """The system dialog (a seam: a test answers directly)."""
        return QFileDialog.getExistingDirectory(
            self, 'A Step 2 result (its run folder)',
            self._run_edit.text().strip() or OUTPUT_DIR)

    def _browse_run(self):
        p = self._pick_run_folder()
        if p:
            self._run_edit.setText(p)
            self._load_run()

    def _open_batch(self):
        from .batch_step4_dialog import BatchStep4Dialog
        dlg = BatchStep4Dialog(parent=self)
        dlg.exec()

    # ── SpatialData export (docs/v17_spatialdata_export_plan.md §2) ──

    def _spatialdata_toggled(self, on):
        if on and self._sd_python is None:
            self._start_sd_check(None)
        self._update_scope()

    def _start_sd_check(self, path):
        """Check `path`, or the saved / configured candidates (None), each
        by a QProcess that imports spatialdata -- never blocking the window;
        the process belongs to the page and is killed with it. Run waits."""
        if self._sd_check is not None:
            return
        from ..utils import spatialdata_python as sdp
        queue = [path] if path else [python for _label, python in sdp.candidates()]
        self._sd_check = {"queue": queue, "chosen": bool(path), "why": [], "proc": None}
        self._update_scope()
        self._sd_next()

    def _sd_next(self):
        from ..utils import spatialdata_python as sdp
        state = self._sd_check
        while state["queue"]:
            python = state["queue"].pop(0)
            known = sdp.cached(python)
            if known is not None:
                if known[0]:
                    return self._sd_checked(python, known[1], state["chosen"])
                state["why"].append(known[1])
                continue
            proc = QProcess(self)
            state["proc"] = proc
            proc.finished.connect(lambda code, _status, p=proc, py=python: self._sd_proc_done(p, py, code))
            proc.errorOccurred.connect(lambda _err, p=proc, py=python: self._sd_proc_failed(p, py))
            limit = QTimer(proc)                   # goes with the process
            limit.setSingleShot(True)
            limit.timeout.connect(proc.kill)
            limit.start(int(sdp.CHECK_TIMEOUT_S * 1000))
            proc.start(python, sdp.CHECK_ARGS)
            return
        self._sd_checked("", "; ".join(state["why"]) or "no SpatialData Python chosen yet", state["chosen"])

    def _sd_proc_done(self, proc, python, code):
        from ..utils import spatialdata_python as sdp
        if is_deleted(self):
            return                                 # the page is being destroyed
        state = self._sd_check
        if state is None or state["proc"] is not proc:
            return                                 # stopped meanwhile
        out = bytes(proc.readAllStandardOutput()).decode(errors="replace")
        err = bytes(proc.readAllStandardError()).decode(errors="replace")
        state["proc"] = None
        proc.deleteLater()
        ok, info = sdp.remember(python, *sdp.answer(code, out, err))
        if ok:
            return self._sd_checked(python, info, state["chosen"])
        state["why"].append(info)
        self._sd_next()

    def _sd_proc_failed(self, proc, python):
        if is_deleted(self) or proc.error() != QProcess.FailedToStart:
            return                                 # finished() follows
        from ..utils import spatialdata_python as sdp
        state = self._sd_check
        if state is None or state["proc"] is not proc:
            return
        state["proc"] = None
        proc.deleteLater()
        state["why"].append(sdp.remember(python, False, f"{python} could not be run")[1])
        self._sd_next()

    def _stop_sd_check(self):
        """Window close / dataset switch: the lookup ends now."""
        state, self._sd_check = self._sd_check, None
        proc = state and state.get("proc")
        if proc is not None:
            proc.kill()
            proc.waitForFinished(2000)

    def _sd_checked(self, python, info, chosen):
        self._sd_check = None
        box = self._output_checks['spatialdata']
        if python:
            self._sd_python = python
            if chosen:
                from ..utils import spatialdata_python as sdp
                sdp.save(python)
        elif box.isChecked():
            if chosen:
                QMessageBox.warning(self, 'SpatialData export',
                                    f'This Python cannot write SpatialData:\n{info}')
                self._untick_spatialdata()
            else:
                path, _ = QFileDialog.getOpenFileName(
                    self, 'Python with spatialdata (e.g. Step5\'s environment: <env>/bin/python)', '')
                if path:
                    self._start_sd_check(path)
                else:
                    self._untick_spatialdata()
        self._update_scope()

    def _untick_spatialdata(self):
        box = self._output_checks['spatialdata']
        box.blockSignals(True)
        box.setChecked(False)
        box.blockSignals(False)

    def _run(self):
        self._resolve(set_output=False)     # the files may have changed since
        if self._job is None:
            return
        all_rois = self._roi_combo.currentIndex() >= 0 and self._roi_combo.currentData() is None
        out_dir = self._out_edit.text().strip() or default_output_dir(self._job, all_rois=all_rois)

        stats, regions, features, write_csv = self.scope()
        distribution, markers = self.distribution_scope()
        if not stats:
            QMessageBox.warning(self, 'No statistics selected',
                                'Please select at least one intensity statistic.')
            return

        sd_python = None
        if self._output_checks['spatialdata'].isChecked():
            sd_python = self._sd_python
            if sd_python is None:              # not found yet: look again, Run waits
                self._start_sd_check(None)
                return
        prefix = self._prefix_edit.text().strip()
        self._worker = FeatureExtractWorker(
            all_rois    = all_rois,
            run_path    = self._job.run_dir,
            roi_name    = self._job.roi_name,
            output_dir  = out_dir,
            statistics  = stats,
            file_prefix = prefix,
            open_slide  = self._open_slide or None,
            regions     = regions,
            features    = features,
            write_csv   = write_csv,
            distribution = distribution,
            markers     = markers,
            spatialdata = sd_python is not None,
            spatialdata_python = sd_python,
        )
        # Block A6 G4: the answer is checked against what it was started for.
        token = self._run_identity()
        self._worker.progress.connect(self._on_progress)
        self._worker.extraction_done.connect(
            lambda out, base, t=token: self._on_run_finished(t, out, base))
        self._worker.error.connect(lambda m, t=token: self._on_run_error(t, m))

        self._running = True
        self._freeze(True)
        self._update_run_button()
        self._btn_stop.setEnabled(True)
        self._prog_bar.setValue(0)
        self._worker.start()

    def _stop(self):
        if self._worker:
            self._worker.stop()

    def stop_background_jobs(self):
        """Block A6 G4 -- dataset switch or window close: ask the extraction
        to stop, never wait for it. True while it is still running. A
        SpatialData Python lookup is ended at once."""
        self._stop_sd_check()
        worker = self._worker
        if worker is None or not worker.isRunning():
            return False
        worker.stop()
        return worker.isRunning()

    def _run_identity(self):
        """The dataset generation (the window's display generation) and the
        job this page is quantifying."""
        win = self.window()
        job = self._job
        return {
            "dataset_gen": int(getattr(win, "_dataset_gen_seen", 0) or 0),
            "run_dir": getattr(job, "run_dir", "") if job is not None else "",
            "roi_name": self._roi_combo.currentData() if job is not None else "",
            "open_slide": self._open_slide or "",
        }

    def _on_run_finished(self, token, out_dir, base_name):
        if self._run_identity() == token:
            self._on_finished(out_dir, base_name)
        else:
            self._late_run_ended(token, f"finished → {out_dir}")

    def _on_run_error(self, token, msg):
        if self._run_identity() == token:
            self._on_error(msg)
        else:
            first = str(msg or "").strip().splitlines()[0] if msg else ""
            self._late_run_ended(token, f"failed: {first}")

    def _late_run_ended(self, token, what):
        """The extraction was for a dataset no longer loaded: log it, end
        the frozen state, show nothing of it."""
        print(f"[Step4] an extraction for {token.get('run_dir') or '(none)'} "
              f"(dataset generation {token.get('dataset_gen')}) {what}; "
              f"another dataset is loaded, so nothing is shown")
        self._running = False
        self._freeze(False)
        self._btn_stop.setEnabled(False)
        self._update_run_button()

    _FREEZE_TYPES = (QtWidgets.QAbstractButton, QtWidgets.QComboBox,
                     QtWidgets.QLineEdit, QtWidgets.QAbstractSpinBox,
                     QtWidgets.QGroupBox)     # scroll bars keep scrolling

    def _freeze(self, on):
        """Block A6 G4 (user ruling): while it computes, every control of
        the page is locked except Stop; afterwards each gets back the state it
        had."""
        if on:
            if self._frozen_states is not None:
                return
            # A widget's OWN state, not `isEnabled()` (which also reflects its
            # parents), all read before any is changed.
            states = [(w, not w.testAttribute(Qt.WA_ForceDisabled))
                      for w in self.findChildren(QtWidgets.QWidget)
                      if w is not self._btn_stop and isinstance(w, self._FREEZE_TYPES)]
            for w, _was in states:
                w.setEnabled(False)
            self._frozen_states = states
        else:
            states, self._frozen_states = self._frozen_states, None
            for w, was in states or ():
                w.setEnabled(was)
            self._open_pending_run()

    def _open_pending_run(self):
        """The run handed over during the extraction, now that it ended."""
        pending, self._pending_run = self._pending_run, None
        self._pending_lbl.setVisible(False)
        if pending is not None:
            run_dir, roi_name, open_slide = pending
            self.set_run(run_dir, roi_name, open_slide=open_slide)

    def _on_progress(self, done, total, msg):
        pct = int(done / total * 100) if total > 0 else 0
        self._prog_bar.setValue(pct)
        self._prog_lbl.setText(msg)

    def _on_finished(self, out_dir, base_name):
        count = len(self.__dict__.get("_jobs", [])) if self._roi_combo.currentData() is None else 0
        self._prog_bar.setValue(100)
        outs = (self._worker.outputs or {}) if self._worker is not None else {}
        files = [outs.get('h5ad') or os.path.join(out_dir, f'{base_name}.h5ad')]
        # (acceptance 2026-10-05) the folder that was really written, not the
        # "new quant run" placeholder; before `_freeze`, which may open the next run
        self._out_edit.setText(os.path.dirname(files[0]))
        self._running = False
        self._freeze(False)
        self._btn_stop.setEnabled(False)
        self._update_run_button()
        if outs.get('csv'):
            files.append(outs['csv'])
        if outs.get('spatialdata'):
            files.append(outs['spatialdata'])
        files.append(outs.get('provenance') or os.path.join(out_dir,
                                                            f'{base_name}_provenance.json'))
        note = ''
        outside = (outs.get('nucleus_outside') or {}).get('pixels', 0)
        if outside:
            note = (f'\n\nRisk: {outside:,} nucleus pixels lie outside their cell (a result '
                    f'made before Step 2\'s tile-seam fix); re-run Step 2 to remove them.')
        self._announce('Feature extraction complete' + (f' — {count} ROIs' if count > 1 else ''),
                       'Outputs:\n\n' + '\n'.join(f'  {f}' for f in files) +
                       '\n\nThe provenance file says which channels were read raw and which '
                       'from Step 0\'s correction.' + note)

    def _announce(self, title, text):
        """The finished box (a seam: offscreen tests do not open it)."""
        QMessageBox.information(self, title, text)

    def _on_error(self, msg):
        self._prog_bar.setValue(0)
        self._running = False
        self._freeze(False)
        self._btn_stop.setEnabled(False)
        self._update_run_button()
        self._prog_lbl.setText(f'✗ {msg.splitlines()[-1] if msg else "Error"}')
        print(f'[Step4 Error]\n{msg}')
        self._report_error(msg)

    def _report_error(self, msg):
        """The error box (a seam: offscreen tests do not open it)."""
        QMessageBox.critical(self, 'Step 4', msg)


# ══════════════════════════════════════════════════════════════════════
#  Entry Point
# ══════════════════════════════════════════════════════════════════════

