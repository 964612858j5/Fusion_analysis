"""
block01/ui/step0/overview_panel.py — TileSelectDialog, FullFusionWorker, OverviewPanel.
"""

import os
import sys
import gc
import json
import time
import traceback
import shutil
import uuid
import weakref
import contextlib
import collections
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import numpy as np
import tifffile
import zarr

from ...qt import QtWidgets, QtCore, QtGui
from ...qt import flag_value
from ...qt.QtCore import Qt, QRectF, QThread, Signal
from ...qt.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QGroupBox, QSizePolicy,
    QDialog, QTableWidget, QTableWidgetItem, QHeaderView,
    QMessageBox, QFileDialog,
)
import pyqtgraph as pg

from ...config import (
    OUTPUT_DIR, ROI_COLORS, PATCH_COLORS, OVERVIEW_DOWNSAMPLE,
)
from ...workers.cellpose_worker import OverviewLoaderThread
from ...core.fusion_engine import (
    FusionEngine, FUSION_FORMULA_VERSION, fuse_channels,
)
from ...core.channel_remap import apply_channel_remap
from ...core.provenance import write_json_atomic
from ...core import bg_parallel
from ...core import nucleus_overview
from ...core.regions.geometry import roi_group_overlaps
from ...utils import dataset_trace
from ...utils import tissue_log
from ...utils import perf_trace
from .roi_context_model import Patch, default_patch_name, patch_color_for_id, patch_id
from ..theme import widgets as theme_widgets

class TileSelectDialog(QDialog):
    """
    Shows a table of preset tile grid options with RAM estimates.
    User selects a row and confirms to get (n_rows, n_cols).
    """

    # Preset grid options: (n_rows, n_cols)
    PRESETS = [
        (1, 1),
        (2, 2),
        (2, 3),
        (3, 3),
        (3, 4),
        (4, 4),
        (4, 6),
        (6, 6),
    ]

    def __init__(self, full_h, full_w, n_channels, sys_ram_gb=128, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Select Tile Grid")
        self.setModal(True)
        self.setMinimumWidth(620)
        self.full_h     = full_h
        self.full_w     = full_w
        self.n_channels = n_channels
        self.sys_ram_gb = sys_ram_gb
        self._selected  = None   # (n_rows, n_cols)
        self._build_ui()

    def _ram_gb(self, n_rows, n_cols):
        """
        Peak RAM estimate per tile.
        Each channel is read as uint16 then converted to float32 for fusion.
        Peak = tile area × n_channels × (2B uint16 + 4B float32) + 2×float32 accum arrays
             ≈ tile_h × tile_w × n_channels × 6  (conservative)
        Plus output uint16 (H×W×2×2B) = tile_h × tile_w × 4
        """
        th = -(-self.full_h // n_rows)   # ceil div
        tw = -(-self.full_w // n_cols)
        return (th * tw * self.n_channels * 6 + th * tw * 4) / 1e9

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setSpacing(8)

        # Header info
        info = QLabel(
            f"<b>Image:</b> {self.full_h:,} × {self.full_w:,} px  &nbsp;|&nbsp; "
            f"<b>Active channels:</b> {self.n_channels}  &nbsp;|&nbsp; "
            f"<b>System RAM:</b> {self.sys_ram_gb} GB"
        )
        info.setStyleSheet("font-size:12px;color:#ddd;padding:4px;")
        lay.addWidget(info)

        # Table
        cols = ["Grid", "Tiles", "Tile size (px)", "Peak RAM / tile", "Status"]
        self.table = QTableWidget(len(self.PRESETS), len(cols))
        self.table.setHorizontalHeaderLabels(cols)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setStyleSheet(
            "QTableWidget{background:#1a1a1a;color:#ddd;gridline-color:#333;"
            "font-size:12px;border:1px solid #444;}"
            "QTableWidget::item:selected{background:#246;}"
            "QHeaderView::section{background:#2a2a2a;color:#aaa;"
            "padding:4px;border:none;font-size:11px;}"
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)

        safe_limit = self.sys_ram_gb * 0.6   # use 60% RAM as safe threshold

        default_row = 0
        for row, (nr, nc) in enumerate(self.PRESETS):
            th = -(-self.full_h // nr)
            tw = -(-self.full_w // nc)
            n_tiles = nr * nc
            ram     = self._ram_gb(nr, nc)

            if ram <= safe_limit * 0.5:
                status, color = "✓  Safe", "#4c4"
            elif ram <= safe_limit:
                status, color = "△  OK", "#fc4"
            elif ram <= self.sys_ram_gb * 0.9:
                status, color = "⚠  Caution", "#f84"
            else:
                status, color = "✗  Risky", "#f44"

            data = [
                f"{nr} × {nc}",
                str(n_tiles),
                f"{th:,} × {tw:,}",
                f"{ram:.1f} GB",
                status,
            ]
            for col, txt in enumerate(data):
                item = QTableWidgetItem(txt)
                item.setTextAlignment(Qt.AlignCenter)
                if col == 4:
                    item.setForeground(QtGui.QColor(color))
                self.table.setItem(row, col, item)

            # Default selection: first row where RAM ≤ safe_limit
            if ram <= safe_limit and default_row == 0 and row > 0:
                default_row = row

        self.table.selectRow(default_row)
        self.table.doubleClicked.connect(self._accept)
        lay.addWidget(self.table)

        # Custom input row
        custom_box = QGroupBox("Custom grid")
        custom_box.setStyleSheet(
            "QGroupBox{border:1px solid #555;border-radius:4px;"
            "color:#aaa;font-size:11px;margin-top:4px;}"
        )
        cl = QHBoxLayout(custom_box)
        cl.addWidget(QLabel("Rows:"))
        self._custom_rows = QtWidgets.QSpinBox()
        self._custom_rows.setRange(1, 20)
        self._custom_rows.setValue(3)
        cl.addWidget(self._custom_rows)
        cl.addWidget(QLabel("Cols:"))
        self._custom_cols = QtWidgets.QSpinBox()
        self._custom_cols.setRange(1, 20)
        self._custom_cols.setValue(4)
        cl.addWidget(self._custom_cols)
        self._custom_ram = QLabel("")
        self._custom_ram.setStyleSheet("color:#aaa;font-size:11px;")
        cl.addWidget(self._custom_ram)
        cl.addStretch()
        btn_use = QPushButton("Use Custom")
        btn_use.setStyleSheet(
            "QPushButton{background:#255;color:white;border-radius:3px;"
            "padding:3px 10px;font-size:11px;}"
        )
        btn_use.clicked.connect(self._use_custom)
        cl.addWidget(btn_use)
        self._custom_rows.valueChanged.connect(self._update_custom_ram)
        self._custom_cols.valueChanged.connect(self._update_custom_ram)
        self._update_custom_ram()
        lay.addWidget(custom_box)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setStyleSheet(
            "QPushButton{color:#c44;border:1px solid #c44;"
            "border-radius:4px;padding:5px 16px;}"
        )
        btn_cancel.clicked.connect(self.reject)
        btn_row.addWidget(btn_cancel)

        self.btn_ok = QPushButton("▶  Start Fusion")
        self.btn_ok.setStyleSheet(
            "QPushButton{background:#2a5;color:white;border-radius:4px;"
            "padding:6px 20px;font-weight:bold;font-size:12px;}"
            "QPushButton:hover{background:#3b6;}"
        )
        self.btn_ok.clicked.connect(self._accept)
        btn_row.addWidget(self.btn_ok)
        lay.addLayout(btn_row)

    def _update_custom_ram(self):
        nr = self._custom_rows.value()
        nc = self._custom_cols.value()
        ram = self._ram_gb(nr, nc)
        safe = self.sys_ram_gb * 0.6
        color = "#4c4" if ram <= safe * 0.5 else "#fc4" if ram <= safe else "#f44"
        th = -(-self.full_h // nr)
        tw = -(-self.full_w // nc)
        self._custom_ram.setText(
            f"→ {nr*nc} tiles, {th:,}×{tw:,} px, "
            f"<span style='color:{color}'>{ram:.1f} GB / tile</span>"
        )
        self._custom_ram.setTextFormat(Qt.RichText)

    def _use_custom(self):
        self._selected = (self._custom_rows.value(), self._custom_cols.value())
        self.accept()

    def _accept(self):
        rows_sel = self.table.currentRow()
        if rows_sel >= 0:
            self._selected = self.PRESETS[rows_sel]
        self.accept()

    def get_selection(self):
        """Returns (n_rows, n_cols) or None if cancelled."""
        return self._selected


# ══════════════════════════════════════════════════════════════════════
#  Full Fusion Worker  (block02 logic, inlined)
# ══════════════════════════════════════════════════════════════════════

class FullFusionWorker(QThread):
    """
    Runs the full-image channel fusion in a background thread.

    Fusion logic (mirrors FusionEngine.compute exactly):
      group signal = weighted sum of channels → normalise → × group_weight
      cyto = per-pixel max across groups → normalise
      nucleus = nucleus_channel × weight → normalise

    Work (block PA-3): the region is cut into chunk-aligned units, which
    run on one bounded pool and are written in order by this thread alone.
    A pool thread keeps its own TiffFile handle for the whole region (a
    fresh pool per tile used to open, and keep, a new handle per thread).

    Output: (H, W, 2) uint16 zarr written chunk-by-chunk. The full
    fused image never lives in RAM simultaneously.
    """

    progress   = Signal(int, int, str)   # done, total, msg
    job_finished = Signal(str)           # zarr_path on success
    error      = Signal(str)             # traceback string

    # Block PA-3 (G1): the work is cut into UNITS on the output store's own
    # chunk grid -- one chunk high, this many chunks wide, from the region's
    # origin -- whatever grid was asked for. A unit is a few MP, so a 1-Gpx
    # slide no longer holds a 167-MP tile's channels and temporaries at once
    # (A5: 9.9 GB). The windows are frozen at Save, so the cut changes no
    # pixel (`test_the_tile_grid_does_not_change_the_result`).
    # Measured on the A5 synthetic slide (1 Gpx, 4 channels, 8 units at
    # once): 8 chunks wide 29 s / 3.0 GB, 4 -> 20 s / 1.7 GB, 2 -> 19 s /
    # 1.05 GB (the old 2 x 3 grid: 154 s / 8.5 GB).
    UNIT_CHUNKS_WIDE = 2
    # Host bytes a unit holds per pixel besides 8 per channel (G2's sizing):
    # the fusion's float32 planes, the remap's temporaries, the uint16 out.
    UNIT_BYTES_PER_PX = 40

    def __init__(self, loader, fusion_cfg, n_rows, n_cols,
                 zarr_chunk=1024, preview_ds=16, rois=None,
                 corrected_zarr_path="", corrected_decisions=None,
                 use_pixel_sources=False):
        super().__init__()
        self.loader      = loader
        # Block A2c 3/3: with `use_pixel_sources` the pixels come through the
        # PixelSource contract, from sources this worker builds for itself at
        # the start of the run -- the raw slide (`OmeTiffSource`) and Step0's
        # saved correction (`CorrectedZarrSource`, the region's own group,
        # fail-closed). The page loader is then only asked for its channel
        # index and shape, never for pixels, so a GUI-thread change to its
        # corrected store during the run cannot reach this fusion.
        self._use_sources = bool(use_pixel_sources)
        self._corrected_path = corrected_zarr_path or ""
        self._corrected_decisions = dict(corrected_decisions or {})
        self.fusion_cfg  = fusion_cfg
        self.n_rows      = n_rows
        self.n_cols      = n_cols
        self.zarr_chunk  = zarr_chunk
        self.preview_ds  = preview_ds
        self.rois        = rois   # list of ROI dicts, or None (full WSI)
        self._stop       = False
        # Per-channel manual remap params from Step0 Channel Remap ({ch: {min,
        # max,gamma,...}}). When present for a channel, its intensities are
        # conditioned with apply_channel_remap instead of the plain percentile
        # window — so the fused output reflects the user's manual adjustments.
        self._remap_params = dict(fusion_cfg.get("channel_remap_params") or {})
        self._unmapped_reported = set()
        # What this run claims to be producing. Written into the zarr itself so
        # a reader never has to trust a sidecar that may describe an older file
        # at the same path.
        self._artifact_kind = str(fusion_cfg.get("artifact_kind") or "")
        self._config_hash = str(fusion_cfg.get("config_hash") or "")
        # Half-built stores still on disk, so a stop or a crash does not leave
        # them behind for the next run to trip over.
        self._tmp_stores = []
        # Block A6 G1: this run's own name for its half-built stores. With one
        # fixed `.inprogress` name a stopped run's `finally` could delete the
        # store the next run was writing, and the next run's start could delete
        # the one the stopped run was still writing. A uuid, not a hash.
        self._run_tag = uuid.uuid4().hex
        # Set by the window when no other fusion thread of this process is
        # alive: then every `.inprogress.*` beside the target is a leftover of
        # a killed run, and is removed (user ruling 2026-10-02).
        self.sweep_leftovers = False
        # Block DV (§3.12): when False, the A3 `fused` entries are not
        # registered as each region is published; they are kept here and
        # registered by the window once the data version is committed.
        self.register_provenance = True
        self.provenance_jobs = []
        # Block F5: which engine fused each region ("rust" / "python"), and
        # the Rust job of the region in hand (so Stop can cancel its reads).
        self.engine_by_region = {}
        self._fuse_job = None

    def stop(self):
        self._stop = True
        job = self._fuse_job
        if job is not None:
            job.cancel()

    # ── helpers ───────────────────────────────────────────────────────

    @staticmethod
    def _read_one_channel(loader, ch_name, y0, y1, x0, x1):
        """Read one channel tile through the loader so corrected ROI zarr is honored."""
        region = loader.read_region(
            ch_name, y0, y1, x0, x1,
            downsample=1,
            normalize=False,
        )
        return ch_name, region.copy()

    @staticmethod
    def _read_one_source(source, key, ch_name, y0, y1, x0, x1):
        """One channel tile through its PixelSource, as float32 (what the
        loader's normalize=False read returns). A source that does not own
        the whole tile refuses it -- never partly filled from elsewhere."""
        arr, _ = source.read_region(key, 0, y0, y1, x0, x1)
        if arr.shape != (y1 - y0, x1 - x0):
            raise ValueError(f"{ch_name}: the source covers {arr.shape} of the tile "
                             f"{[y0, y1, x0, x1]} -- no fallback to other pixels")
        return ch_name, np.asarray(arr, dtype=np.float32)

    def _region_sources(self, raw, region_name, channels):
        """{channel: (source, key)} for one region."""
        decided = [ch for ch in channels if ch in self._corrected_decisions]
        corrected = None
        if decided:
            if not self._corrected_path:
                raise ValueError(f"channels {decided} are corrected in Step0 but no corrected "
                                 f"product was handed over -- no fallback to raw pixels")
            from ...sources import CorrectedZarrSource
            corrected = CorrectedZarrSource(self._corrected_path, region_name,
                                            slide_shape=self.loader.shape)
            self._open_sources.append(corrected)
            missing = [ch for ch in decided if ch not in corrected.channel_names()]
            if missing:
                raise ValueError(f"the corrected product has no {missing} for region "
                                 f"'{region_name}' -- no fallback to raw pixels")
        return {ch: ((corrected, ch) if ch in decided else (raw, int(self.loader.ch_map[ch])))
                for ch in channels}

    def _register_fused(self, zarr_path, ome_path, rname, bbox, channels):
        """Block A3: this region's `fused` provenance entry, after it is
        published. Auxiliary: logged on failure, never raised. The corrected
        channels it depends on are the decided ones with a committed window
        (the others were read but take no part, `_channel_norm`)."""
        from ...core.provenance import register_fused
        decided = sorted(ch for ch in channels if ch in self._corrected_decisions)
        used = [ch for ch in decided if self._remap_params.get(ch)]
        register_fused(zarr_path, ome_path, {"name": rname, "bbox_fullres": list(bbox)},
                       corrected_path=self._corrected_path, corrected_used=used,
                       corrected_unused=[ch for ch in decided if ch not in used],
                       via_loader=not self._use_sources)

    def _channel_norm(self, ch, arr):
        """One channel as a [0,1] signal, through its COMMITTED window.

        The window is the one frozen at Save — a user's Min/Max/Gamma, or the
        automatic one computed from the whole slide. It is never derived from
        the tile in hand: a percentile taken per tile gave every tile its own
        scale, so the same data saved with a different tile grid came out
        different. A channel with no committed window returns None and takes no
        part, rather than being given a scale of its own.
        """
        params = self._remap_params.get(ch)
        if not params:
            if ch not in self._unmapped_reported:
                self._unmapped_reported.add(ch)
                print(f"[Fusion] {ch} has no committed display window; "
                      "it takes no part in this fusion")
            return None
        return apply_channel_remap(arr, params).astype(np.float32)

    @staticmethod
    def _recover_interrupted_publish(zarr_path):
        """Put back a result left aside by a run that died mid-publish.

        Between renaming the old store aside and moving the new one in there is
        an instant where the real path holds nothing. A process killed exactly
        there leaves the previous result under `.previous`; this returns it
        rather than letting the next run see no previous result at all.
        """
        backup = zarr_path + ".previous"
        if os.path.isdir(backup) and not os.path.isdir(zarr_path):
            os.rename(backup, zarr_path)
            print(f"[Fusion] recovered the previous result at {zarr_path}")

    def _publish_store(self, tmp_path, zarr_path):
        """Move the finished store into place recoverably.

        Deleting the old store and then renaming the new one leaves a window in
        which a failed rename, a full disk or a killed process destroys the
        previous result and puts nothing in its place. So the old store is
        renamed aside first and only dropped once the new one is in position;
        if the rename fails, the old one goes back and the error is raised.

        This is recoverable, not strictly atomic: between the two renames the
        real path briefly holds nothing, and a process killed exactly there
        leaves the previous result under `.previous`. Both the next run and the
        session restore path call `_recover_interrupted_publish` to bring it
        back, so the gap is survivable rather than invisible.
        """
        backup = zarr_path + ".previous"
        if os.path.isdir(backup):
            shutil.rmtree(backup, ignore_errors=True)
        had_previous = os.path.isdir(zarr_path)
        if had_previous:
            os.rename(zarr_path, backup)
        try:
            os.replace(tmp_path, zarr_path)
        except Exception:
            if had_previous and not os.path.isdir(zarr_path):
                os.rename(backup, zarr_path)
                print(f"[Fusion] publish failed; the previous result at "
                      f"{zarr_path} was put back")
            raise
        if had_previous:
            shutil.rmtree(backup, ignore_errors=True)

    def _fuse_tile(self, raw_cache, groups, group_weights,
                   nucleus_ch, nucleus_w):
        """Fuse a pre-loaded channel cache into (H,W,2) uint16.

        The arithmetic is `fuse_channels`, the same call the screen makes. This
        method owns the mapping and the quantisation around it and nothing
        else: no per-group, per-tile or global renormalisation, which is what
        used to cancel the group and nucleus weights on their way to disk.
        """
        wanted = {nucleus_ch} if nucleus_ch else set()
        for ch_weights in (groups or {}).values():
            wanted.update(ch_weights.keys())
        signals = {}
        for ch in wanted:
            arr = raw_cache.get(ch)
            if arr is None:
                continue
            mapped = self._channel_norm(ch, arr)
            if mapped is not None:
                signals[ch] = mapped

        cyto, nucleus = fuse_channels(signals, groups, group_weights,
                                      nucleus_ch, nucleus_w)
        if cyto is None:
            shape = next(iter(raw_cache.values())).shape
            cyto = np.zeros(shape, dtype=np.float32)
            nucleus = np.zeros(shape, dtype=np.float32)

        result = np.stack([
            (cyto    * 65535).astype(np.uint16),
            (nucleus * 65535).astype(np.uint16),
        ], axis=-1)
        del cyto, nucleus, signals
        return result

    @staticmethod
    def _poly_mask_packed(polygon_fullres, ry0, rx0, h, w):
        """`_poly_mask` of the whole region, packed to one BIT per pixel
        (block PA-3). Drawn once on the region's own canvas, exactly as
        before: OpenCV clips the polygon's outline to the canvas, so drawing
        it per unit moved boundary pixels (measured) -- the raster is the
        region's, only its storage is 1/16 of the old uint8 + bool pair."""
        import cv2 as _cv2
        mask = np.zeros((h, w), dtype=np.uint8)
        pts = np.array(
            [[int(x - rx0), int(y - ry0)] for x, y in polygon_fullres],
            dtype=np.int32,
        )
        _cv2.fillPoly(mask, [pts], color=1)
        return np.packbits(mask, axis=1)

    @staticmethod
    def _unpack_part(packed, oy, ox, h, w):
        """The (h, w) window at region offset (oy, ox) of a packed mask."""
        b0, b1 = ox // 8, -(-(ox + w) // 8)      # only this window's bytes (codex)
        rows = np.unpackbits(packed[oy:oy + h, b0:b1], axis=1)
        return rows[:, ox - 8 * b0:ox - 8 * b0 + w].astype(bool)

    #: Block F5-4 (plan §5.3, §8): writer threads of a region's store, at
    #: most this many (and never more than the computing pool), and the
    #: bytes one write holds -- the unit handed over, zarr's contiguous
    #: chunk copies and their compressed frames, about three units' output.
    MAX_WRITERS = 8
    WRITE_COPIES = 3

    def _writer_count(self):
        return max(1, min(self.MAX_WRITERS, (os.cpu_count() or 2) // 2))

    def _writer_bytes(self, n_writers):
        """Memory the writer holds: every write in progress (`WRITE_COPIES`
        units of output each) plus as many units queued for it."""
        out = int(self.zarr_chunk) ** 2 * int(self.UNIT_CHUNKS_WIDE) * 4   # (h, w, 2) uint16
        return int(n_writers) * out * (self.WRITE_COPIES + 1)

    def _unit_workers(self, n_units, n_channels, rust_unit_bytes=None, reserve_bytes=0):
        """How many units at once: the Step0 Save rule (block CS P3) with a
        unit's own footprint -- each channel's float32 read and mapped
        signal, plus the fusion's and the remap's temporaries. With a Rust
        job (block F5), its own peak per unit (`_rust_unit_bytes`)."""
        from ...core import bg_parallel
        px = int(self.zarr_chunk) ** 2 * int(self.UNIT_CHUNKS_WIDE)
        per_unit = (int(rust_unit_bytes) if rust_unit_bytes is not None else
                    px * (self.UNIT_BYTES_PER_PX + 8 * max(1, int(n_channels))))
        avail = bg_parallel.mem_available_bytes()
        if avail is not None:
            avail = max(0, avail - int(reserve_bytes))
        return bg_parallel.choose_workers(os.cpu_count(), n_units, avail,
                                          per_tile_bytes=per_unit)

    #: Rust unit, bytes per pixel besides the channels' own samples (plan
    #: §8): the u16 output and its Python copy (8) plus the polygon mask
    #: and its unpacking (3).
    RUST_BYTES_PER_PX = 11

    def _rust_unit_bytes(self, sample_bytes, block_bytes):
        """Peak bytes of one Rust unit (plan §8): every channel read held at
        once (`sample_bytes`, per pixel, summed over the channels read),
        the output and mask, and one source block in flight (compressed and
        decoded, `block_bytes` each)."""
        px = int(self.zarr_chunk) ** 2 * int(self.UNIT_CHUNKS_WIDE)
        return px * (int(sample_bytes) + self.RUST_BYTES_PER_PX) + 2 * int(block_bytes)

    #: Test hook only (plan §6): "python" makes every region use the Python
    #: computation. Never set by the application.
    ENGINE_ENV = "BLOCK01_FUSION_ENGINE"

    def _build_fuse_job(self, raw_source, region_sources, channels, groups, group_weights,
                        nucleus_ch, nucleus_w, rname):
        """Block F5 (plan §5.2, §6): the region's Rust `FuseJob` and its
        peak bytes per unit, or (None, None) -- then the region is computed
        in Python, with the reason printed. Decided once, at the region's
        start; a failure later in the run fails the run (ruling 4).

        Only the channels with a committed window are given to Rust
        (ruling 7): the others take no part, so they are not read."""
        def python(reason):
            print(f"[Fusion] region '{rname}': Python fusion ({reason})")
            self.engine_by_region[rname] = "python"
            return None, None

        if os.environ.get(self.ENGINE_ENV, "").strip().lower() == "python":
            return python(f"{self.ENGINE_ENV}=python")
        if region_sources is None:
            return python("the loader path")
        try:
            import fusion_viewer_core as _core
        except Exception as exc:                       # noqa: BLE001 -- any import failure
            return python(f"fusion_viewer_core not importable: {exc}")
        from ..step1_core_adapter import core_unavailable_reason
        why = core_unavailable_reason()
        if why:
            return python(why)
        if not hasattr(_core, "FuseJob"):
            return python("this fusion_viewer_core has no FuseJob")
        used = {nucleus_ch} | {ch for cw in (groups or {}).values() for ch in cw}
        for ch in channels:
            if ch in used and not self._remap_params.get(ch) and ch not in self._unmapped_reported:
                self._unmapped_reported.add(ch)
                print(f"[Fusion] {ch} has no committed display window; "
                      "it takes no part in this fusion")
        slots = [ch for ch in channels if self._remap_params.get(ch)]
        slot = {ch: i for i, ch in enumerate(slots)}
        try:
            from ..step1_core_adapter import _array_spec, build_raw_manifest
            specs, sample_bytes, block_bytes, raw_dtype = [], 0, 0, None
            for ch in slots:
                src, key = region_sources[ch]
                if src is raw_source:
                    if raw_dtype is None:
                        raw_dtype = np.dtype(src.dtype(key))
                    specs.append({"raw": int(key)})
                    item = raw_dtype.itemsize
                    sample_bytes += item if raw_dtype in (np.uint8, np.uint16) else item + 4
                    th, tw = src.native_tile_shape(0)
                    block_bytes = max(block_bytes, th * tw * item)
                else:
                    spec = _array_spec(src._array(ch))
                    with open(os.path.join(spec["dir"], ".zarray")) as fh:
                        shuffle = (json.load(fh).get("compressor") or {}).get("shuffle")
                    if shuffle not in (0, 1):
                        return python(f"{ch}: corrected Blosc shuffle {shuffle!r} is not decoded in Rust")
                    by0, by1, bx0, bx1 = src.valid_bounds(0)
                    specs.append({"corrected": spec, "bbox": [int(by0), int(by1), int(bx0), int(bx1)]})
                    sample_bytes += 4
                    block_bytes = max(block_bytes, spec["chunks"][0] * spec["chunks"][1] * 4)
            plan = {
                "channels": [{"name": ch, "source": sp, "window": self._remap_params[ch]}
                             for ch, sp in zip(slots, specs)],
                "groups": [(group_weights.get(g, 1.0), [(slot[ch], w) for ch, w in cw.items() if ch in slot])
                           for g, cw in (groups or {}).items()],
                "nucleus": (slot[nucleus_ch], nucleus_w) if nucleus_ch in slot else None,
            }
            manifest = (build_raw_manifest(raw_source._provider)
                        if any("raw" in sp for sp in specs) else None)
            job = _core.FuseJob(manifest, plan)
        except Exception as exc:                       # noqa: BLE001 -- ruling 4: start-up only
            return python(f"no Rust job: {type(exc).__name__}: {exc}")
        print(f"[Fusion] region '{rname}': Rust fusion ({len(slots)} channels)")
        self.engine_by_region[rname] = "rust"
        return job, self._rust_unit_bytes(sample_bytes, block_bytes)

    def _compute_unit(self, tile, channels, region_sources, packed, ry0, rx0,
                      groups, group_weights, nucleus_ch, nucleus_w, job=None):
        """One unit, fused and polygon-cut: (h, w, 2) uint16, or None once
        the run is stopped. Its channels are read here, one after another.
        With a Rust `job` (block F5) the whole unit is computed there: the
        same pixels, bit for bit (docs/f5_rust_fusion_plan.md §3)."""
        ty0, ty1, tx0, tx1 = tile
        if job is not None:
            if self._stop:
                return None
            mask = None
            if packed is not None:
                mask = self._unpack_part(packed, ty0 - ry0, tx0 - rx0,
                                         ty1 - ty0, tx1 - tx0).view(np.uint8).tobytes()
            out = job.fuse_unit(ty0, ty1, tx0, tx1, mask)
            if out is None:
                return None
            return np.frombuffer(out, dtype="<u2").reshape(ty1 - ty0, tx1 - tx0, 2)
        raw_cache = {}
        for ch in channels:
            if self._stop:
                return None
            if region_sources is not None:
                _, arr = self._read_one_source(*region_sources[ch], ch, ty0, ty1, tx0, tx1)
            else:
                _, arr = self._read_one_channel(self.loader, ch, ty0, ty1, tx0, tx1)
            raw_cache[ch] = arr
        fused = self._fuse_tile(raw_cache, groups, group_weights, nucleus_ch, nucleus_w)
        del raw_cache
        if packed is not None:
            # zero outside the polygon here, one unit at a time (it was a
            # second pass over the finished store)
            fused[~self._unpack_part(packed, ty0 - ry0, tx0 - rx0,
                                     ty1 - ty0, tx1 - tx0)] = 0
        return fused

    def _units(self, ry0, ry1, rx0, rx1):
        """The region's computation units, row-major, in full-res coords."""
        uh = int(self.zarr_chunk)
        uw = uh * int(self.UNIT_CHUNKS_WIDE)
        return [(ry0 + y, min(ry0 + y + uh, ry1), rx0 + x, min(rx0 + x + uw, rx1))
                for y in range(0, ry1 - ry0, uh)
                for x in range(0, rx1 - rx0, uw)]

    # ── main run ──────────────────────────────────────────────────────

    @staticmethod
    def _poly_mask(polygon_fullres, bbox_y0, bbox_x0, h, w):
        """
        Create a boolean mask (h, w) = True inside the polygon.
        polygon_fullres: [(x, y), ...] in full-res coords.
        bbox_y0, bbox_x0: top-left corner of the bounding box region.
        Uses cv2.fillPoly for efficiency.
        """
        import cv2 as _cv2
        mask = np.zeros((h, w), dtype=np.uint8)
        pts  = np.array(
            [[int(x - bbox_x0), int(y - bbox_y0)]
             for x, y in polygon_fullres],
            dtype=np.int32,
        )
        _cv2.fillPoly(mask, [pts], color=1)
        return mask.astype(bool)

    def run(self):
        try:
            cfg        = self.fusion_cfg
            ome_path   = cfg["ome_tiff"]
            output_dir = cfg["output_dir"]
            nucleus_ch = cfg["nucleus"]["channel"]
            nucleus_w  = cfg["nucleus"]["weight"]
            groups     = {
                gname: gdata["channels"]
                for gname, gdata in cfg["groups"].items()
            }
            group_weights = {
                gname: gdata["group_weight"]
                for gname, gdata in cfg["groups"].items()
            }

            ch_map = self.loader.ch_map
            full_h, full_w = self.loader.shape

            all_channels = set([nucleus_ch])
            for cw in groups.values():
                all_channels.update(cw.keys())
            all_channels = [ch for ch in all_channels if ch in ch_map]

            os.makedirs(output_dir, exist_ok=True)
            self._open_sources = []
            raw_source = None
            if self._use_sources:
                from ...sources import OmeTiffSource
                raw_source = OmeTiffSource(ome_path)
                self._open_sources.append(raw_source)

            # ── Determine regions to fuse ─────────────────────────────
            # If ROIs defined: generate one zarr per ROI (bounding box)
            # If no ROIs:      generate one full-WSI zarr (original behaviour)
            if self.rois:
                regions = []
                for roi in self.rois:
                    bb = roi["bbox_fullres"]   # [y0, y1, x0, x1]
                    regions.append({
                        "name":    roi["name"],
                        "y0": bb[0], "y1": bb[1],
                        "x0": bb[2], "x1": bb[3],
                        "polygon_fullres": roi["polygon_fullres"],
                        "zarr_name": f"fused_{roi['name']}.zarr",
                    })
                mode_desc = f"{len(regions)} ROI(s)"
            else:
                regions = [{
                    "name": "full",
                    "y0": 0, "y1": full_h,
                    "x0": 0, "x1": full_w,
                    "polygon_fullres": None,
                    "zarr_name": "fused.zarr",
                }]
                mode_desc = "full WSI"

            # PROGRESS IN TILES (block B3): each region is 1000 units, split
            # evenly over its tiles. Counting regions only left a one-ROI
            # `2 x 2` run at 0 / 1 until its last tile was written.
            units = 1000
            total_units = max(1, len(regions)) * units
            self.progress.emit(0, total_units,
                               f"Starting fusion — {mode_desc}")

            zarr_paths = {}   # {name: zarr_path}
            all_meta   = []

            for reg_i, region in enumerate(regions):
                if self._stop:
                    self.error.emit("Fusion stopped by user.")
                    return

                rname  = region["name"]
                ry0, ry1 = region["y0"], region["y1"]
                rx0, rx1 = region["x0"], region["x1"]
                region_sources = (self._region_sources(raw_source, rname, all_channels)
                                  if raw_source is not None else None)
                rh     = ry1 - ry0
                rw     = rx1 - rx0
                zarr_path = os.path.join(output_dir, region["zarr_name"])

                self.progress.emit(
                    reg_i * units, total_units,
                    f"[{rname}]  bbox y=[{ry0},{ry1}) x=[{rx0},{rx1})  "
                    f"({rh}×{rw} px)  creating zarr…"
                )

                # Build in a temporary store and publish it by rename. Writing
                # the real store in place meant a cancelled or crashed run left
                # a half-written zarr of the correct shape beside a meta file
                # describing the previous, complete one — which the reuse check
                # would then accept.
                self._recover_interrupted_publish(zarr_path)
                # The fixed pre-A6 name is no run's any more: a leftover of an
                # older build, safe to clear. Other runs' tagged stores are not.
                legacy_tmp = zarr_path + ".inprogress"
                if os.path.isdir(legacy_tmp):
                    shutil.rmtree(legacy_tmp, ignore_errors=True)
                if self.sweep_leftovers:
                    import glob as _glob
                    for left in _glob.glob(_glob.escape(zarr_path) + ".inprogress.*"):
                        if os.path.isdir(left):
                            print(f"[Fusion] removing a killed run's leftover {left}")
                            shutil.rmtree(left, ignore_errors=True)
                tmp_path = f"{zarr_path}.inprogress.{self._run_tag}"
                self._tmp_stores.append(tmp_path)

                out_zarr = zarr.open(
                    tmp_path, mode="w",
                    shape=(rh, rw, 2),
                    dtype="uint16",
                    chunks=(self.zarr_chunk, self.zarr_chunk, 2),
                )
                out_zarr.attrs["channel_0"]         = "cyto_weighted_max_projection"
                out_zarr.attrs["channel_1"]         = "nucleus"
                out_zarr.attrs["cellpose_channels"] = [1, 2]
                out_zarr.attrs["roi_name"]          = rname
                out_zarr.attrs["bbox_fullres"]      = [ry0, ry1, rx0, rx1]
                out_zarr.attrs["created_at"]        = datetime.now().isoformat()
                # Self-describing: a consumer can tell which arithmetic made
                # these pixels without consulting a sidecar file.
                out_zarr.attrs["fusion_formula_version"] = FUSION_FORMULA_VERSION
                out_zarr.attrs["artifact_kind"] = self._artifact_kind
                out_zarr.attrs["config_hash"] = self._config_hash
                # Flipped only after every tile and the polygon mask are in.
                out_zarr.attrs["complete"] = False

                # Block PA-3: chunk-aligned units, not the asked-for grid
                tiles  = self._units(ry0, ry1, rx0, rx1)
                n_tiles    = len(tiles)
                region_t0  = time.time()
                polygon    = region["polygon_fullres"]
                packed     = (self._poly_mask_packed(polygon, ry0, rx0, rh, rw)
                              if polygon is not None else None)

                # Block PA-3 (G2): the units run on ONE pool -- the only
                # concurrency there is; a unit reads its channels itself, one
                # after the other -- and come back IN ORDER to this thread,
                # the one writer of the store. At most `n` units are held.
                # Block F5: the region's Rust job, decided here once
                job, rust_bytes = self._build_fuse_job(raw_source, region_sources, all_channels, groups,
                                                       group_weights, nucleus_ch, nucleus_w, rname)
                self._fuse_job = job
                if self._stop and job is not None:
                    job.cancel()                 # a Stop pressed while it was built
                # Block F5-4: the store is written by a small pool of its own
                # (distinct chunks per unit), whose memory is set aside before
                # the computing pool is sized (plan §8)
                n_writers = self._writer_count()
                n_workers = self._unit_workers(n_tiles, len(all_channels), rust_bytes,
                                               reserve_bytes=self._writer_bytes(n_writers))
                n_writers = max(1, min(n_writers, n_workers))

                def _unit(tile, read_done):
                    read_done()                  # reads of units may overlap
                    return tile, self._compute_unit(
                        tile, all_channels, region_sources, packed, ry0, rx0,
                        groups, group_weights, nucleus_ch, nucleus_w, job=job)

                # Block PA-5b fix 2b: Step2's nucleus overview, sampled from
                # the very pixels written here (no re-read of the store)
                overview = nucleus_overview.Sampler((rh, rw))
                t0 = time.time()

                def _write(ty0, ty1, tx0, tx1, fused):
                    # Write to zarr (relative coords within this region). A
                    # unit owns its chunks (`_units` is on the store's own
                    # grid), so writers never touch the same chunk.
                    out_zarr[ty0 - ry0:ty1 - ry0, tx0 - rx0:tx1 - rx0, :] = fused

                def _written(i, future):
                    # The head of the queue is written: its exception (if any)
                    # fails the run; progress is reported in unit order.
                    nonlocal t0
                    future.result()
                    done_s = time.time() - region_t0
                    eta = done_s / (i + 1) * (n_tiles - i - 1)
                    self.progress.emit(
                        reg_i * units + ((i + 1) * units) // max(1, n_tiles), total_units,
                        f"[{rname}] ✓ Part [{i+1}/{n_tiles}]  "
                        f"{time.time() - t0:.1f}s  ETA {eta/60:.1f} min"
                    )
                    t0 = time.time()

                writes = collections.deque()          # (unit index, future), in unit order
                writer = ThreadPoolExecutor(max_workers=n_writers, thread_name_prefix="fused-write")
                try:
                    with contextlib.closing(bg_parallel.ordered_results(
                            _unit, tiles, n_workers,
                            should_stop=lambda: self._stop)) as results:
                        for i, ((ty0, ty1, tx0, tx1), fused) in enumerate(results):
                            if self._stop or fused is None:
                                self.error.emit("Fusion stopped by user.")
                                return
                            # the overview stays in unit order, from the very
                            # pixels handed to the writer
                            overview.add(fused, ty0 - ry0, tx0 - rx0)
                            writes.append((i, writer.submit(_write, ty0, ty1, tx0, tx1, fused)))
                            del fused
                            while len(writes) >= n_writers or (writes and writes[0][1].done()):
                                _written(*writes.popleft())
                        while writes:
                            if self._stop:
                                self.error.emit("Fusion stopped by user.")
                                return
                            _written(*writes.popleft())
                finally:
                    # Stop, an error or the end: no write starts any more and
                    # the running ones finish before this region's temporary
                    # store can be removed (the computing pool has already
                    # been joined by `ordered_results` above).
                    writer.shutdown(wait=True, cancel_futures=True)
                    writes.clear()

                self._fuse_job = None            # the region's units are all done

                # No preview PNG (user ruling 2026-10-02): nothing read it --
                # Step2 draws its overview from the fused zarr itself -- and a
                # late Cancel could leave a new picture beside an unpublished
                # result.

                # Block A6 G1: a stop pressed after the last tile must still
                # keep this result off the real path.
                if self._stop:
                    self.error.emit("Fusion stopped by user.")
                    return

                # Publish: mark complete, close the handle, then swap the
                # finished store into place.
                out_zarr.attrs["complete"] = True
                del out_zarr
                gc.collect()
                nucleus_overview.forget(zarr_path)   # the old store's, if replaced
                self._publish_store(tmp_path, zarr_path)
                self._tmp_stores.remove(tmp_path)
                try:
                    nucleus_overview.save(zarr_path, overview.array)
                except OSError as exc:          # auxiliary: Step2 reads the store instead
                    print(f"[Fusion] nucleus overview not saved ({exc})")
                del overview
                if self.register_provenance:
                    self._register_fused(zarr_path, ome_path, rname, (ry0, ry1, rx0, rx1),
                                         all_channels)
                else:
                    self.provenance_jobs.append(
                        (zarr_path, ome_path, rname, (ry0, ry1, rx0, rx1), list(all_channels)))

                zarr_paths[rname] = zarr_path
                all_meta.append({
                    "roi_name":   rname,
                    "zarr_path":  zarr_path,
                    "zarr_shape": [rh, rw, 2],
                    "bbox":       [ry0, ry1, rx0, rx1],
                    # block PA-3: how it was really computed (the grid
                    # once asked for no longer is)
                    "compute_unit": [int(self.zarr_chunk),
                                     int(self.zarr_chunk) * int(self.UNIT_CHUNKS_WIDE)],
                    "n_units":    n_tiles,
                    "elapsed_s":  round(time.time() - region_t0, 1),
                })

                self.progress.emit(
                    (reg_i + 1) * units, total_units,
                    f"✓ [{rname}] fusion complete → {zarr_path}"
                )

            # Meta JSON
            meta = {
                "mode":       "roi" if self.rois else "full_wsi",
                "regions":    all_meta,
                "created_at": datetime.now().isoformat(),
            }
            # Block A6 G1: both written aside and swapped in.
            meta_path = os.path.join(output_dir, "fusion_meta.json")
            write_json_atomic(meta_path, meta)

            # Save ROI config alongside meta
            if self.rois:
                roi_cfg_path = os.path.join(output_dir, "roi_config.json")
                write_json_atomic(roi_cfg_path, self.rois)

            # Return first zarr path for "Next" button
            first_zarr = list(zarr_paths.values())[0] if zarr_paths else ""
            self.job_finished.emit(first_zarr)

        except Exception:
            self.error.emit(traceback.format_exc())
        finally:
            for leftover in list(self._tmp_stores):
                shutil.rmtree(leftover, ignore_errors=True)
            self._tmp_stores = []
            self._fuse_job = None
            for source in getattr(self, "_open_sources", []):
                source.close()
            self._open_sources = []


# ── Direct patch editing on the tissue thumbnail ──────────────────────
# The eight resize grips of the selected patch, as (dy, dx) directions:
# four corners and four edge midpoints. dy/dx of -1 moves the low edge,
# +1 the high edge, 0 leaves that axis alone.
PATCH_HANDLE_DIRS = (
    (-1, -1), (-1, 0), (-1, 1),
    (0, -1),           (0, 1),
    (1, -1),  (1, 0),  (1, 1),
)
PATCH_HANDLE_MIN_OV = 2.0    # grip half-width, overview px: still grabbable
PATCH_HANDLE_MAX_OV = 5.0    #                              never enormous
PATCH_MIN_FULL_PX   = 32     # a patch smaller than this is not a patch
PATCH_DRAG_SLOP_PX  = 3      # widget px before a press counts as a drag
# How near a patch's outline a click still counts as "on the border": the
# band that ENTERS the adjust state. Measured in screen pixels (it is a
# fingertip tolerance, not a distance on the slide) and converted to overview
# pixels at the current zoom, with a floor so it survives being zoomed out.
PATCH_BORDER_TOL_PX = 4.0
PATCH_BORDER_TOL_OV = 1.5


# ── the middle-drag pan's diagnostics and its one tolerance ──────────
#
# MID_PAN_BLANK_MOVE_TOLERANCE is NOT a delay and NOT a distance
# threshold: it does not decide WHEN a drag may start (a drag starts at
# its press and pans on its first move, always). It decides only how much
# missing evidence is allowed to accumulate before an open gesture is
# presumed abandoned -- how many consecutive moves that carry NO button
# information at all may pass, AFTER the platform has once reported the
# middle button down in this same gesture, before we conclude the release
# was never delivered. One such move is an anomaly; a run of them with a
# platform that has proven it can report the button is a lost release.
MID_PAN_BLANK_MOVE_TOLERANCE = 2

# The one diagnostic switch, default off. Set BLOCK01_MIDPAN_DEBUG=1 in the
# environment of a REAL desktop run to get one line per middle-button event
# on stderr; see `_mid_pan_log`. It is read per event rather than captured
# at import so it can be turned on for a single run without a code change,
# and so the tests can drive it.
MID_PAN_DEBUG_ENV = "BLOCK01_MIDPAN_DEBUG"

# Where the readout goes. stderr is where it has always gone, and on a real
# desktop run that is the terminal that launched the application -- which
# nobody is watching while both hands are on the mouse reproducing the
# gesture. BLOCK01_MIDPAN_LOG=<path> appends the same lines to a file as
# well, so the run can be driven by one person and read by another (or by a
# tail) without the two having to share a terminal. Unset: stderr only,
# exactly as before.
MID_PAN_LOG_ENV = "BLOCK01_MIDPAN_LOG"

# With a file named, stderr is off by default: a mouse move is a
# high-frequency event and a terminal is not free. Explicit opt-in, for
# watching a run live.
MID_PAN_STDERR_ENV = "BLOCK01_MIDPAN_STDERR"


def _truthy(name):
    return os.environ.get(name, "") not in ("", "0", "false", "no")


# A drag that never reaches the screen and a drag that never reaches the
# code look identical to the hand holding the mouse. These two bound the
# extra measurements that tell them apart, and both are inert unless the
# switch above is on:
#
#   * MID_PAN_LOOP_GAP_MS -- the GUI thread is asked every 5 ms whether it
#     is still there. A silence longer than this is the event loop being
#     unavailable, which means the NEXT mouse event was late before it was
#     ever handled: the pointer's own timeline, not the pan's.
#   * MID_PAN_PAINT_WINDOW_MS -- viewport repaints are logged only while a
#     gesture is open and for this long after it closes. A camera that
#     moved on every move while the picture arrived hundreds of ms later is
#     a drawing problem; the same lines during idle browsing would be noise
#     and permanent overhead.
MID_PAN_LOOP_GAP_MS = 25.0
MID_PAN_PAINT_WINDOW_MS = 500.0

_MID_PAN_LOG_FILE = None            # (path, handle) for the current run


def _mid_pan_debug_enabled():
    return os.environ.get(MID_PAN_DEBUG_ENV, "") not in ("", "0", "false", "no")


def _mid_pan_log_sink(line):
    """Get one diagnostic line out of the gesture as cheaply as possible.

    When the middle-drag log and the performance timeline name the SAME file,
    the line goes to `perf_trace`'s single background writer: a bounded,
    lock-guarded append on this thread, formatted and written elsewhere. It
    used to `print(..., flush=True)` AND write the file with a flush, on the
    thread handling the mouse -- and a mouse move is a high-frequency event,
    so that put terminal rendering and file I/O inside the gesture it was
    measuring. The line keeps the `time.monotonic()` stamp it was built with,
    so the timeline still says when the event happened rather than when it
    reached the disk.

    With its own file it writes that file directly, and stderr is then OFF
    unless BLOCK01_MIDPAN_STDERR asks for it. With no file at all, stderr is
    the only readout there is and the line goes straight there -- the
    interactive case, where somebody is watching. A file that cannot be
    written costs the gesture nothing: the failure is reported once, in place
    of the file, rather than raised into the drag.
    """
    global _MID_PAN_LOG_FILE
    path = os.environ.get(MID_PAN_LOG_ENV, "") or None
    if path is None:
        try:
            print(line, file=sys.stderr, flush=True)
        except Exception:                                   # noqa: BLE001
            pass
        return
    if (path == (os.environ.get(perf_trace.PERF_LOG_ENV, "") or None)
            and perf_trace.emit_raw(line)):
        return
    if _truthy(MID_PAN_STDERR_ENV):
        try:
            print(line, file=sys.stderr, flush=True)
        except Exception:                                   # noqa: BLE001
            pass
    try:
        if _MID_PAN_LOG_FILE is None or _MID_PAN_LOG_FILE[0] != path:
            if _MID_PAN_LOG_FILE is not None:
                try:
                    _MID_PAN_LOG_FILE[1].close()
                except Exception:                           # noqa: BLE001
                    pass
            _MID_PAN_LOG_FILE = (
                path, open(path, "a", encoding="utf-8", buffering=1))
        _MID_PAN_LOG_FILE[1].write(line + "\n")
        _MID_PAN_LOG_FILE[1].flush()
    except Exception as exc:                                # noqa: BLE001
        _MID_PAN_LOG_FILE = None
        try:
            print(f"MIDPAN log-file-failed path={path!r} err={exc!r}",
                  file=sys.stderr, flush=True)
        except Exception:                                   # noqa: BLE001
            pass


def _mid_pan_button_name(buttons):
    try:
        buttons = flag_value(buttons)
    except (TypeError, ValueError):
        return repr(buttons)
    if not buttons:
        return "NoButton"
    names = []
    for bit, name in ((flag_value(Qt.LeftButton), "Left"),
                      (flag_value(Qt.RightButton), "Right"),
                      (flag_value(Qt.MiddleButton), "Middle")):
        if buttons & bit:
            names.append(name)
            buttons &= ~bit
    if buttons:
        names.append(hex(buttons))
    return "|".join(names)


def _mid_pan_widget_name(w):
    if w is None:
        return "None"
    try:
        return f"{type(w).__name__}@{hex(id(w))}"
    except Exception:                                       # noqa: BLE001
        return "<unreadable>"


def _view_range_moved(before, after, rel=1e-9):
    """Did the camera actually go somewhere between these two view ranges?

    Not `!=`. Re-setting an aspect-locked ViewBox to the range it is
    already in comes back differing in the last bit or two of a double
    (measured: 5.7e-14 view units on a 982-unit span, one part in 1e16),
    so an exact comparison calls a zero-delta wheel a zoom. The bound is
    relative to the span and enormously smaller than anything an eye or a
    tile request could tell apart: on a thousand-pixel view it is a
    millionth of a pixel.
    """
    for (b0, b1), (a0, a1) in zip(before, after):
        tol = abs(b1 - b0) * rel
        if abs(a0 - b0) > tol or abs(a1 - b1) > tol:
            return True
    return False


# ══════════════════════════════════════════════════════════════════════
#  Overview Panel  (ROI polygon + Patch rectangle dual-mode)
# ══════════════════════════════════════════════════════════════════════

class _MidPanReleaseWatch(QtCore.QObject):
    """The application-wide half of the middle-drag pan, alive only while a
    drag is.

    One job: see the RELEASE, wherever it is delivered. The viewport's own
    filter sees it whenever Qt's implicit grab holds, and that is the normal
    case -- but a grab that was refused, transferred, or broken by a popup
    sends the release to whatever is under the cursor instead, and a gesture
    that ends only on a release it never receives is a gesture that sticks.
    Because the drag no longer ends itself on the first move that fails to
    carry the button, this is what guarantees it ends at all.

    Installed on the application at the press and removed at the cancel, so
    it filters nothing at all when no middle button is down. Parented to the
    panel, so a panel that is torn down takes it with it and Qt removes a
    destroyed filter itself: there is no path on which it outlives the
    thing it speaks for.
    """

    def __init__(self, panel):
        super().__init__(panel)
        self._panel = panel

    def eventFilter(self, obj, event):
        panel = self._panel
        try:
            t = event.type()
        except RuntimeError:                                # noqa: BLE001
            return False
        try:
            if t == QtCore.QEvent.MouseButtonRelease:
                if event.button() == Qt.MiddleButton:
                    panel._mid_pan_log("app-release", event, obj=obj)
                    panel._middle_pan_cancel(
                        "the release, caught by the application filter")
            elif t in (QtCore.QEvent.MouseMove,
                       QtCore.QEvent.MouseButtonPress):
                panel._mid_pan_check_viewport()
        except RuntimeError:                                # noqa: BLE001
            pass
        # Never consumed: this filter watches, it does not answer.
        return False


class _PanViewBox(pg.ViewBox):
    """The Tissue Preview's ViewBox.

    It owns the camera and nothing else. The thumbnail's LEFT button is
    spoken for in every mode -- it draws rectangles, adds polygon vertices,
    navigates, and edits the selected rectangle -- so this box keeps
    `setMouseEnabled(False, False)`: pyqtgraph must not pan or zoom it
    behind the panel's back.

    The middle-button pan is NOT here, and the reason is measured. A drag
    only reaches `ViewBox.mouseDragEvent` if pyqtgraph's `GraphicsScene`
    decides to build a `MouseDragEvent` for it, which depends on which item
    accepted the press and on click/drag bookkeeping that is written around
    the left button. Logging the real hierarchy -- the assembled page's own
    thumbnail and the Tissue Navigator popup's -- with a four-move middle
    drag delivered to the WINDOW showed:

        gview.viewport()   press=1  move=4  release=1
        window / gview     press=1  move=0  release=0
        scene              press=0  move=0  release=0
        ViewBox.mouseDragEvent(middle) reached: 2 times

    Two things follow. The viewport is the ONLY object that sees the whole
    gesture -- once the press lands, Qt's implicit grab sends every move and
    the release straight to it, so a release outside the widget cannot be
    lost. And the scene's drag dispatch DROPPED half the moves: four moves
    produced two translations, which is the stutter, and on the user's
    machine it produced none at all for the popup. So the gesture is owned
    at the viewport, in `OverviewPanel.eventFilter`, where the events
    provably are; see `_middle_pan_*` there.
    """


# Overview reads that have not physically finished, kept alive at MODULE
# level rather than on the panel.
#
# A `QThread` whose last Python reference is dropped while it is still
# running takes the process with it -- "QThread: Destroyed while thread is
# still running" -- and the panel that started the read is exactly the object
# most likely to die first: a dataset switch replaces what it holds, a popup
# is closed, a page is torn down. Refusing the RESULT by identity (which the
# panel does) says nothing about the object's lifetime; these are two
# different problems and this is the second one.
#
# A worker leaves this set when Qt says it has finished, and is deleted then.
# Nothing here waits: the GUI thread must never block on a read it cannot
# cancel.
_LIVE_OVERVIEW_WORKERS = set()


def live_overview_workers():
    """The overview reads that have not physically finished. For tests and
    for teardown reporting; never a thing to wait on in a callback."""
    return set(_LIVE_OVERVIEW_WORKERS)


def _retire_overview_worker(worker):
    _LIVE_OVERVIEW_WORKERS.discard(worker)
    try:
        worker.deleteLater()
    except Exception:                                       # noqa: BLE001
        pass


class _OverviewResultRelay(QtCore.QObject):
    """Carries one overview read's result back to the panel that asked for it.

    WHY NOT A LAMBDA ON THE PANEL. The worker is kept alive until it
    physically finishes (it must be -- a running QThread whose last reference
    goes takes the process with it), and a lambda that closes over `self`
    would keep the PANEL alive for just as long, which is the opposite of
    what a closed window should do. This holds a WEAK reference: a panel that
    has been destroyed is simply not there any more, and the result is
    dropped instead of delivered into a deleted C++ object.

    Parented to the worker, so it dies with it.
    """

    def __init__(self, panel, gen, loader, token, parent=None):
        super().__init__(parent)
        self._panel = weakref.ref(panel)
        self._gen = gen
        self._loader = loader
        self._token = token

    def _target(self):
        panel = self._panel()
        if panel is None:
            return None
        if getattr(panel, "_disposed", False):
            return None
        try:
            panel.objectName()          # touches the C++ object
        except RuntimeError:
            return None                 # wrapped C/C++ object was deleted
        return panel

    def on_done(self, arr):
        panel = self._target()
        if panel is None:
            dataset_trace.note("read.rejected", why="panel_gone",
                               token=self._token)
            return
        panel._on_overview_loaded(arr, self._gen, self._loader, self._token)

    def on_error(self, message):
        panel = self._target()
        if panel is None:
            dataset_trace.note("read.error.rejected", why="panel_gone",
                               token=self._token)
            return
        panel._on_overview_failed(message, self._gen, self._loader,
                                  self._token)


class _Unset:
    """"No token given" is not "the token is None": a panel that is bound to
    no dataset has the token None, and a caller that simply does not know the
    dataset must not be told its picture is for the wrong one."""

    __slots__ = ()

    def __repr__(self):
        return "<unset>"


_UNSET = _Unset()


class OverviewPanel(QWidget):
    """
    Left panel showing the DAPI overview.

    Two independent drawing tools, switched via toolbar buttons:
      🔲 ROI   — click vertices to draw a polygon ROI; Enter/right-click closes it
      📍 Patch — drag a rectangle; if ROIs exist the patch centre must be inside one

    Data model
    ──────────
    _rois    : [{"name", "color", "polygon_display", "polygon_fullres",
                 "downsample", "bbox_fullres", "patch_indices": [int,…]}, …]
    _patches : [{"roi_idx": int|None, "coords": (y0,y1,x0,x1),
                 "id": int, "name": str}, …]

    Patch identity is STABLE (user ruling, 2026-09-24): a patch keeps its id
    for life, deleting one does not renumber the others, and an id is never
    reused. New ids come from `patch_id_allocator` -- the host's single model
    -- or, for a panel nobody registered, from this panel's own high-water
    mark. Every view shows the patch's `name`, `P{id}` until it is renamed.

    Signals
    ───────
    patches_changed(list)  — list of (y0,y1,x0,x1) tuples, one per patch
    rois_changed(list)     — list of roi dicts
    patch_selection_changed(int) — which patch is highlighted (-1 = none)

    There is no limit on how many patches an ROI may hold, and a patch is
    editable where it is drawn. Clicking its BORDER or its LABEL (in any
    mode) puts it under adjustment: dragging its body moves it, dragging a
    grip resizes it, Delete removes it, and a click anywhere else ends the
    adjustment and does nothing else -- see `_patch_edge_hit_test`,
    `_selected_patch_hit_test` and `_commit_patch_geometry`.
    """

    patches_changed = Signal(list)   # [(y0,y1,x0,x1), ...]
    rois_changed    = Signal(list)   # [roi_dict, ...]
    # A plain click (press + release without a drag) in patch mode, or a
    # Ctrl+click in ROI mode: "take me there". (y, x) in FULL-IMAGE pixels.
    # Emitted only; what "there" means is the host's business (Step 0 jumps
    # the full image to it). Neither gesture had a meaning before: a
    # drag shorter than 3 overview pixels was discarded as too small for a
    # patch, and Ctrl+click added no vertex.
    navigate_requested = Signal(int, int)
    # The patch the thumbnail highlights changed (index, or -1 for none).
    # Selection is a VIEW state, not part of the patch model, so it travels
    # on its own signal and never disturbs `patches_changed`.
    patch_selection_changed = Signal(int)

    def __init__(self, loader, nuc_ch: str, lazy: bool = False):
        super().__init__()
        self.setMinimumSize(260, 300)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.loader  = loader
        self.nuc_ch  = nuc_ch
        self.ds      = OVERVIEW_DOWNSAMPLE
        self.full_h  = loader.shape[0] if loader else 0
        self.full_w  = loader.shape[1] if loader else 0

        # ── Data model ────────────────────────────────────────────────
        self._rois    = []
        self._patches = []
        self._selected_patch_idx = -1
        #: Where new patch ids come from. The host (Step0Page) points every
        #: panel over its model at the model's allocator, so two panels can
        #: never hand out the same id; None falls back to `_patch_id_high`.
        self.patch_id_allocator = None
        self._patch_id_high = 0

        # ── Edit policy ───────────────────────────────────────────────
        # Which edits this panel accepts AT ALL.  The gate sits on the actions
        # themselves, not on button styling, so a blocked edit never reaches
        # the model and never has to be undone afterwards.
        self._roi_create_allowed = True
        self._roi_delete_allowed = True
        self._patch_edit_allowed = True

        # ── Drawing state ─────────────────────────────────────────────
        self._mode            = 'patch'
        self._drag_start      = None
        self._nav_press       = None   # navigate/pan mode: (pos, r, c) of the press
        self._nav_moved       = False
        # An in-flight move/resize of the selected patch (mode None only):
        # {"idx", "handle", "start" (row,col in overview px), "press" (widget
        #  pos), "coords" (the patch rect the gesture started from), "moved"}.
        self._patch_drag      = None
        # Set when a press LEFT the adjust state: that whole gesture is
        # swallowed, so letting go does not also navigate or draw.
        self._adjust_swallow  = False
        self._right_press_pos = None

        # ROI in-progress drawing
        self._cur_pts     = []
        self._cur_line    = None
        self._cur_preview = None

        # pyqtgraph items parallel to _rois / _patches
        self._roi_artists   = []
        self._patch_artists = []

        # v14.2c current-view rectangle overlay (NOT an ROI; never stored in
        # _rois). A single non-interactive outline showing the main viewer's
        # current viewport, in full-image pixels.
        self._current_view_item = None
        self._current_view_full = None   # (y0, y1, x0, x1) full-image px, or None

        # The thumbnail's pixels. `_overview_arr` is the DAPI overview this
        # panel loads for itself; `_channel_rgb` is an RGB image a HOST has
        # pushed in (Step0 pushes the channel the user is working on, in its
        # own colour). The host's image WINS whenever there is one, and both
        # are kept, so an overview landing after a push does not silently
        # replace the picture the page put there -- the two arrive in either
        # order and the load is asynchronous.
        self._overview_arr = None
        self._channel_rgb = None
        # Which DATASET these pixels belong to. Not the loader object and not
        # the channel name: a panel can be rebound, a loader can be replaced
        # by one that reads the same channel names at the same shape, and
        # every store here has to be able to say which slide it is holding.
        self._dataset_token = None
        # WHICH DATASET EACH STORE'S PIXELS CAME FROM. An entry guard that
        # only checks the caller's claim is not enough: the caller can be
        # handed an array of another slide and sign it with this page's
        # current identity, which is how the previous slide's tissue came to
        # be drawn -- squashed -- onto the new slide's rectangle. The paint
        # re-checks these against the panel's own token.
        self._channel_rgb_token = None
        self._overview_arr_token = None
        # Set when the image item had to be hidden or removed because it
        # refused to clear; `_apply_thumbnail` puts a usable one back.
        self._img_hidden_for_safety = False
        # Set when neither clearing NOR hiding the item worked: the panel
        # cannot be made to stop showing what it is showing.
        self._img_unusable = False
        # A panel that has been CLOSED/destroyed is not a panel that is
        # merely hidden: a hidden popup still shows the current dataset and
        # may accept its results, a disposed one may accept nothing.
        self._disposed = False
        self._thumb_fitted = None    # the (w, h) the view was last fitted to
        # Whether the USER has moved this panel's camera on the CURRENT
        # dataset. One bit, per panel -- the page's thumbnail and the
        # Tissue Navigator popup's are two instances of this class and each
        # answers for its own camera.
        #
        # It is the answer to "whose camera is this", and everything that
        # arrives after the first picture reads it: the real overview
        # landing, a channel picture pushed in, a patch drawn or moved or
        # deleted, the page/popup model sync. None of those is a request to
        # go anywhere, so none of them may re-fit a view the user placed by
        # hand. See `_apply_thumbnail`.
        #
        # Set ONLY where the camera measurably CHANGED -- a wheel zoom that
        # altered the range, a middle-drag step that translated by a
        # non-zero amount -- and never merely because a button went down: a
        # stray click on a half-loaded thumbnail must not cancel that
        # slide's one automatic fit. Cleared in `_load_overview` (a new
        # dataset is the panel's camera again) and by the double-click
        # reset (the user handing it back).
        self._thumbnail_camera_touched = False
        self._mode_hint = (
            "Left-drag = Draw ROI/Patch  |  Scroll-wheel/Middle-drag = Pan  "
            "|  Scroll = Zoom  |  Double-click = Reset",
            "color:#777;font-size:10px;")

        self._setup_ui()
        if not lazy:
            self._load_overview()

    def sizeHint(self):
        return QtCore.QSize(360, 380)

    def minimumSizeHint(self):
        return QtCore.QSize(260, 300)

    def showEvent(self, event):
        super().showEvent(event)
        # The navigator lists already show this summary; release its row.
        if getattr(self.window(), "_roi_lists", None) is not None:
            self._info_lbl.hide()

    # ── UI construction ───────────────────────────────────────────────

    def _setup_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(3)

        # ── Hint label ────────────────────────────────────────────────
        self.hint = QLabel(
            "Left-drag = Draw ROI/Patch  |  Scroll-wheel/Middle-drag = Pan  "
            "|  Scroll = Zoom  |  Double-click = Reset"
        )
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setStyleSheet("color:#777;font-size:10px;")
        lay.addWidget(self.hint)

        # ── pyqtgraph canvas ──────────────────────────────────────────
        self.gview = pg.GraphicsLayoutWidget()
        self.gview.setBackground("#111")
        self.gview.setMinimumSize(240, 260)
        self.gview.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.vb = _PanViewBox()
        self.gview.addItem(self.vb, row=0, col=0)
        self.vb.setAspectLocked(True)
        self.vb.invertY(True)
        self.vb.setMouseEnabled(x=False, y=False)
        self.vb.setMenuEnabled(False)
        self.img_item = pg.ImageItem()
        self.vb.addItem(self.img_item)

        # The middle-drag pan's whole state.
        #
        # `_mid_pan_last` is the last point the gesture was seen at, in
        # SCENE coordinates, or None when no middle press is being held.
        # Scene and not view coordinates -- see `_middle_pan_move`, which
        # is where that distinction is the whole correctness of the
        # gesture.
        #
        # `_mid_pan_grab` is the widget this panel called `grabMouse()` on,
        # or None. The two are set and cleared together, and the grab is
        # what makes the gesture reliable: see `_middle_pan_press`.
        #
        # `_mid_pan_confirmed` remembers that the platform has, at least
        # once during THIS gesture, reported the middle button down in a
        # move. Until it has, a move carrying no buttons at all says
        # nothing -- see `_middle_pan_move`.
        #
        # `_mid_pan_blank` counts consecutive such uninformative moves.
        #
        # `_mid_pan_watch` is the application-wide filter that catches the
        # release wherever it lands; installed for the gesture's lifetime
        # only.
        self._mid_pan_last = None
        self._mid_pan_grab = None
        self._mid_pan_confirmed = False
        self._mid_pan_blank = 0
        self._mid_pan_watch = None
        self._mid_pan_seq = 0
        self._mid_pan_t0 = None
        # Diagnostic-only bookkeeping. All of it stays None/False unless
        # BLOCK01_MIDPAN_DEBUG is on: `_mid_pan_step_t` is when the camera
        # last moved (so the next repaint can be dated from it),
        # `_mid_pan_step_painted` whether that step has reached the screen,
        # `_mid_pan_closed_t` when the last gesture ended (the paint window
        # outlives it deliberately -- a picture that arrives after the
        # release is exactly the symptom), and `_mid_pan_gap_*` the GUI
        # thread's own heartbeat.
        self._mid_pan_step_t = None
        self._mid_pan_step_painted = False
        self._mid_pan_closed_t = None
        self._mid_pan_gap_timer = None
        self._mid_pan_gap_last = None
        # `_mid_pan_prev_arr` / `_mid_pan_prev_ts` are the previous middle
        # move's arrival time here and the platform's own timestamp ON that
        # event. The pair is the only thing that separates a hand that
        # paused from an event that was late: a pause moves both by the
        # same amount, a delivery stall moves only the arrival.
        self._mid_pan_prev_arr = None
        self._mid_pan_prev_ts = None
        # The scene position this gesture's press was taken at, kept for
        # the whole gesture: it is the coordinate the platform replays
        # when the pointer grab is established, and the only position a
        # move that reports no buttons is refused for.
        #
        # `_mid_pan_steps` counts the camera steps this gesture has made.
        # The replay was measured undoing the FIRST step and never a
        # later one, so the count -- not a time window -- is what bounds
        # the refusal to the grab-establishment phase it was seen in.
        self._mid_pan_press_scene = None
        self._mid_pan_steps = 0

        self.gview.viewport().installEventFilter(self)
        self.gview.scene().sigMouseClicked.connect(self._on_overview_click)

        # Temp rect for patch drag
        self._temp = pg.RectROI(
            [0, 0], [1, 1],
            pen=pg.mkPen("#fff", width=1, style=Qt.DashLine),
            movable=False, resizable=False,
        )
        self._temp.setVisible(False)
        self.vb.addItem(self._temp)
        lay.addWidget(self.gview)

        # ── Status + info ─────────────────────────────────────────────

        self._info_lbl = QLabel("")
        self._info_lbl.setStyleSheet("color:#bbb;font-size:10px;padding:2px;")
        self._info_lbl.setWordWrap(True)
        lay.addWidget(self._info_lbl)

        # ── ROI controls (shown in ROI mode) ─────────────────────────
        self._roi_ctrl = QWidget()
        rc = QVBoxLayout(self._roi_ctrl)
        rc.setContentsMargins(0, 0, 0, 0)
        rc.setSpacing(2)

        roi_row = QHBoxLayout()
        roi_row.addWidget(QLabel("ROI name:"))
        self._roi_name_edit = QtWidgets.QLineEdit("ROI_1")
        self._roi_name_edit.setFixedWidth(72)
        self._roi_name_edit.setStyleSheet("font-size:11px;")
        roi_row.addWidget(self._roi_name_edit)

        btn_close = QPushButton("✓ Close (Enter)")
        theme_widgets.button(btn_close, "panel", "font-size:10px;padding:2px 5px;")
        btn_close.clicked.connect(self._finish_roi)
        roi_row.addWidget(btn_close)

        btn_undo = QPushButton("Z Undo")
        theme_widgets.button(btn_undo, "panel", "font-size:10px;padding:2px 5px;")
        btn_undo.clicked.connect(self._undo_vertex)
        roi_row.addWidget(btn_undo)

        btn_del_roi = QPushButton("D Del ROI")
        theme_widgets.button(btn_del_roi, "danger", "font-size:10px;padding:2px 5px;")
        btn_del_roi.clicked.connect(self._delete_last_roi)
        roi_row.addWidget(btn_del_roi)
        roi_row.addStretch()
        rc.addLayout(roi_row)

        sl_row = QHBoxLayout()
        for label, slot, role in [
            ("📂 Load ROIs",  self.load_rois,  "panel"),
            ("✕ Clear ROIs", self.clear_rois, "danger"),
        ]:
            btn = QPushButton(label)
            theme_widgets.button(btn, role, "font-size:10px;padding:2px 5px;")
            btn.clicked.connect(slot)
            sl_row.addWidget(btn)
        sl_row.addStretch()
        rc.addLayout(sl_row)
        self._roi_ctrl.setVisible(False)
        lay.addWidget(self._roi_ctrl)

        # ── Patch controls (shown in Patch mode) ─────────────────────
        self._patch_ctrl = QWidget()
        pc = QHBoxLayout(self._patch_ctrl)
        pc.setContentsMargins(0, 0, 0, 0)
        btn_clr_p = QPushButton("✕ Clear Patches")
        theme_widgets.button(btn_clr_p, "danger", "font-size:11px;padding:2px;")
        btn_clr_p.clicked.connect(self.clear_patches)
        pc.addWidget(btn_clr_p)
        pc.addStretch()
        lay.addWidget(self._patch_ctrl)

    # ── Overview loading ──────────────────────────────────────────────

    def bind_dataset(self, token, *, loader=None, nuc_ch=None,
                     full_shape=None):
        """Bind this panel to a dataset, and take the previous one off it.

        ONE call, because the three things a switch has to do are not
        independent: the pixels go, every read that is still in flight for the
        previous slide is invalidated (the generation moves HERE, not at the
        next `_load_overview`, so a late result cannot land in the window
        between the two), and the panel records which dataset it is now
        showing so a host push or a read result can be checked against it.

        NEVER RAISES, and the order is the fail-safe: the generation moves and
        the pixel stores are emptied before anything that can fail is touched.
        A caller on the far side of a dataset commit cannot roll back, so this
        may not leave the panel half-transitioned -- token already the new
        slide's while the pixels are still the old one's, which would let the
        previous slide's picture wear the new slide's identity.

        RETURNS SAFETY, NOT CHANGE. True means "no pixels of another slide
        are stored or visible here"; it does not mean anything was cleared.
        For the SAME token nothing is cleared -- rebinding a panel to the
        slide it is already showing must not throw away that slide's picture
        -- and the answer is still about safety: True unless this panel has
        an image item it can neither clear nor hide, which is the one state
        in which it may be showing something nobody can take off it. A caller
        that wants to know whether the dataset CHANGED compares
        `dataset_token()` before the call, which is what the popup does.
        """
        if token is not None and token == self._dataset_token:
            if loader is not None:
                self.loader = loader
            return not self._img_unusable
        previous = self._dataset_token
        # Identity first: from this line no result of the previous slide can
        # be accepted, whatever happens below.
        self._ov_gen = getattr(self, "_ov_gen", 0) + 1
        self._dataset_token = token
        if loader is not None:
            self.loader = loader
        if nuc_ch:
            self.nuc_ch = nuc_ch
        if full_shape:
            try:
                self.full_h = int(full_shape[0])
                self.full_w = int(full_shape[1])
            except Exception:                               # noqa: BLE001
                pass
        try:
            dataset_trace.note("panel.bind", panel=dataset_trace.ident(self),
                               token=token, was=previous,
                               loader=dataset_trace.ident(self.loader),
                               ov_gen=self._ov_gen)
        except Exception:                                   # noqa: BLE001
            pass
        try:
            cleared = self.forget_pixels()
        except Exception as exc:                            # noqa: BLE001
            # `forget_pixels` guards itself; this is the last line of defence
            # and it still has to leave the stores empty.
            self._channel_rgb = None
            self._overview_arr = None
            print(f"[Overview] forget_pixels failed: {exc}")
            cleared = False
        return bool(cleared and self.is_empty())

    def dataset_token(self):
        return self._dataset_token

    def adopt_dataset(self, token):
        """Record the dataset of a panel that has never been bound to one.

        Not a transition: no pixels are dropped and no read is invalidated.
        It is how a panel that was set up directly -- a host that assigned its
        loader rather than switching datasets -- gets an identity, so that
        every LATER push and read result can be checked against it. A panel
        that already knows its dataset is left alone; changing that is
        `bind_dataset`, which clears.
        """
        if self._dataset_token is not None or token is None:
            return False
        self._dataset_token = token
        dataset_trace.note("panel.adopt", panel=dataset_trace.ident(self),
                           token=token)
        return True

    def forget_pixels(self):
        """Drop every pixel this panel is holding, and never raise doing it.

        A new slide is a new subject: the previous one's thumbnail must leave
        the screen when the switch is committed, not when the replacement
        happens to arrive. Both stores go — the host-pushed channel image and
        the panel's own DAPI overview — because whichever survived would be
        drawn again by the next `_apply_thumbnail`. The overview's geometry
        goes with them, so the new slide is never stretched onto the old
        slide's rectangle.

        ORDER MATTERS, and so does the fail-safe. The two arrays are dropped
        FIRST, before any widget is touched, and every UI step after them is
        individually guarded: an exception from `img_item.clear()` or from the
        status label must not be able to leave this panel holding the previous
        slide's pixels under the new slide's identity. Returns True when the
        panel is provably empty.
        """
        self._channel_rgb = None
        self._overview_arr = None
        self._channel_rgb_token = None
        self._overview_arr_token = None
        self._thumb_fitted = None
        self._thumbnail_camera_touched = False
        for attr in ("ov_h", "ov_w"):
            try:
                if hasattr(self, attr):
                    delattr(self, attr)
            except Exception:                               # noqa: BLE001
                pass
        try:
            self.img_item.clear()
            self._img_hidden_for_safety = False
            self._img_unusable = False
        except Exception as exc:                            # noqa: BLE001
            # The item refused to clear. The stores are already empty, so
            # nothing can redraw the previous slide -- but what the item is
            # SHOWING is still its pixels, and "the Tissue Preview still shows
            # the old slide" is the entire complaint. So it is taken off the
            # screen instead: hidden, and if even that fails, removed from the
            # view. `_apply_thumbnail` puts a working item back when the new
            # slide's picture arrives.
            dataset_trace.note("panel.clear_failed",
                               panel=dataset_trace.ident(self), error=exc)
            print(f"[Overview] image item could not be cleared: {exc}")
            self._img_hidden_for_safety = True
            hidden = False
            try:
                self.img_item.setVisible(False)
                hidden = not self.img_item.isVisible()
            except Exception:                               # noqa: BLE001
                hidden = False
            if not hidden:
                try:
                    self.vb.removeItem(self.img_item)
                    hidden = True
                except Exception:                           # noqa: BLE001
                    hidden = False
            if not hidden:
                self._img_unusable = True
                dataset_trace.note("panel.hide_failed",
                                   panel=dataset_trace.ident(self))
                return False
        finally:
            try:
                dataset_trace.note("panel.forget",
                                   panel=dataset_trace.ident(self),
                                   token=self._dataset_token,
                                   loader=dataset_trace.ident(self.loader))
            except Exception:                               # noqa: BLE001
                pass
        return True

    def _restore_image_item(self):
        """Put a usable, visible image item back after a failed clear.

        The safety path above hides or removes the item rather than leave the
        previous slide on the screen; the new slide's picture has to have
        somewhere to go. A replacement is built when the old item cannot be
        made usable again.
        """
        if not getattr(self, "_img_hidden_for_safety", False):
            return
        try:
            self.img_item.clear()
            self.img_item.setVisible(True)
            if self.img_item.scene() is None:
                self.vb.addItem(self.img_item)
            self._img_hidden_for_safety = False
            self._img_unusable = False
            return
        except Exception:                                   # noqa: BLE001
            pass
        try:
            self.img_item = pg.ImageItem()
            self.vb.addItem(self.img_item)
            self._img_hidden_for_safety = False
            self._img_unusable = False
            dataset_trace.note("panel.item_replaced",
                               panel=dataset_trace.ident(self))
        except Exception as exc:                            # noqa: BLE001
            dataset_trace.note("panel.item_replace_failed",
                               panel=dataset_trace.ident(self), error=exc)

    def is_empty(self):
        """True when no pixels of any slide are held OR VISIBLE here.

        The second half is the point: a store that has been emptied while the
        image item still draws the previous slide is not an empty panel, it
        is the reported bug. An item that is hidden or out of the scene shows
        nothing, so it counts as empty whatever it still holds.
        """
        if self._channel_rgb is not None or self._overview_arr is not None:
            return False
        try:
            image = self.img_item.image
        except Exception:                                   # noqa: BLE001
            return True                    # unusable item: nothing is drawn
        if image is None:
            return True
        try:
            visible = bool(self.img_item.isVisible()
                           and self.img_item.scene() is not None)
        except Exception:                                   # noqa: BLE001
            visible = False
        return not visible

    def _load_overview(self):
        if self.loader is None or self.full_h == 0:
            return
        # A load is a new slide: whatever is on screen is about to be
        # replaced, and the view is re-fitted to what arrives. The camera
        # goes back to the panel with it -- a zoom the user made into the
        # PREVIOUS slide is not a place on this one, and inheriting the
        # ownership would leave the new slide's first picture unfitted.
        self._thumb_fitted = None
        self._thumbnail_camera_touched = False
        self._t0 = time.time()
        # Which read this is. A slide that is switched while its overview is
        # being read leaves that read running; without a token its pixels land
        # in the panel that now shows another slide.
        self._ov_gen = getattr(self, "_ov_gen", 0) + 1
        gen, loader = self._ov_gen, self.loader
        token = self._dataset_token
        dataset_trace.note("read.begin", panel=dataset_trace.ident(self),
                           token=token, loader=dataset_trace.ident(loader),
                           ov_gen=gen, channel=self.nuc_ch)
        worker = OverviewLoaderThread(self.loader, self.nuc_ch, self.ds)
        # Kept alive until Qt says it has FINISHED, not until the next read
        # replaces it. `self._ov_thread` used to be the only reference, so
        # starting the next slide's read while this one was still inside
        # `read_region` dropped a running QThread.
        _LIVE_OVERVIEW_WORKERS.add(worker)
        worker.finished.connect(lambda _w=worker: _retire_overview_worker(_w))
        self._ov_thread = worker
        # Through a relay that holds a WEAK reference to this panel: the
        # worker outlives a closed window on purpose, and the panel must not
        # be kept alive by it -- nor reached once it is gone. The failure
        # carries the same identity as the success, so a read of the previous
        # slide that fails after the switch cannot turn the new slide's
        # "Loading…" into "Overview load failed".
        relay = _OverviewResultRelay(self, gen, loader, token, parent=worker)
        worker.done.connect(relay.on_done)
        worker.error.connect(relay.on_error)
        worker.start()

    def set_channel_image(self, rgb, token=_UNSET):
        """Show `rgb` -- an (H, W, 3) uint8 image of the WHOLE slide -- as the
        thumbnail, in place of the DAPI overview.

        The host renders it (Step0: the current channel through its display
        mapping and colour, with DAPI composited additively when its layer is
        on), because the host is the only thing that knows what "the current
        channel" and "its colour" mean. This panel only has to draw it.

        `rgb` need not have the overview's own shape -- Step0's whole-slide
        arrays come off a different pyramid level -- so it is stretched onto
        the overview's rectangle rather than replacing it. Everything else
        here (ROIs, patches, the viewport rectangle, click-to-navigate)
        works in overview pixels, and none of it moves.

        `None` gives the DAPI overview back.

        `token` is the DATASET the picture was rendered from. A host renders
        this asynchronously -- a debounce timer, a finished overview read --
        so a picture of the previous slide can arrive after the switch, and a
        picture has no way of saying which slide it is of. A push whose token
        is not this panel's is dropped; omitting the token (the tests, and
        hosts that have no dataset of their own) skips the check.
        """
        if token is _UNSET:
            if self._dataset_token is not None:
                # Fail CLOSED: a panel that knows its dataset does not take a
                # picture that cannot say which slide it is of. Only a
                # STANDALONE panel -- one no host has bound -- accepts an
                # unidentified picture, which is what the camera and drawing
                # tests drive.
                dataset_trace.note("push.rejected", why="no_token",
                                   panel=dataset_trace.ident(self),
                                   token=self._dataset_token)
                tissue_log.image_note("panel.rejected", rgb, reason="no_token",
                                      token=self._dataset_token)
                return False
        elif token != self._dataset_token:
            dataset_trace.note("push.rejected", why="token",
                               panel=dataset_trace.ident(self),
                               token=self._dataset_token, pushed=token)
            tissue_log.image_note("panel.rejected", rgb, reason="token",
                                  token=self._dataset_token, pushed=token)
            return False
        self._channel_rgb = None if rgb is None else np.asarray(rgb)
        self._channel_rgb_token = (None if rgb is None else
                                   (self._dataset_token if token is _UNSET
                                    else token))
        dataset_trace.note("push.accepted", panel=dataset_trace.ident(self),
                           token=self._dataset_token,
                           source_token=self._channel_rgb_token,
                           shape=getattr(self._channel_rgb, "shape", None),
                           fingerprint=dataset_trace.fingerprint(
                               self._channel_rgb))
        tissue_log.image_note("panel.accepted", self._channel_rgb,
                              token=self._dataset_token)
        self._apply_thumbnail()
        return True

    def _thumb_rect(self):
        """The overview's own rectangle, in overview pixels.

        Derived from the slide and the downsample when no overview has
        landed yet: the load is asynchronous and a host may push a channel
        image first, and every coordinate on this panel is already defined
        by `ds` rather than by the array that happens to be on screen.
        """
        if not hasattr(self, "ov_h"):
            if not (self.full_h and self.full_w and self.ds):
                return None
            self.ov_h = max(1, int(round(self.full_h / float(self.ds))))
            self.ov_w = max(1, int(round(self.full_w / float(self.ds))))
        return QRectF(0, 0, self.ov_w, self.ov_h)

    def _apply_thumbnail(self):
        """Draw whichever thumbnail is current, and fit the view once."""
        rect = self._thumb_rect()
        if rect is None:
            return
        # A panel whose item was hidden or removed to get the previous slide
        # off the screen gets a working one back here -- the new slide's
        # picture is exactly what it was waiting for.
        self._restore_image_item()
        # EVERY PAINT re-checks the stores against this panel's dataset.
        # The rectangle is this panel's, so a store that belongs to another
        # slide would be STRETCHED onto it -- the reported failure was
        # exactly that: the previous slide's picture, squashed to the new
        # slide's proportions. A store that does not match is dropped here
        # rather than drawn, so the panel falls through to the other one (or
        # to nothing) instead of showing the wrong slide.
        rgb = self._channel_rgb
        if rgb is not None and self._channel_rgb_token != self._dataset_token:
            dataset_trace.note("paint.dropped", which="channel_rgb",
                               panel=dataset_trace.ident(self),
                               token=self._dataset_token,
                               store_token=self._channel_rgb_token,
                               fingerprint=dataset_trace.fingerprint(rgb))
            self._channel_rgb = rgb = None
            self._channel_rgb_token = None
        overview = self._overview_arr
        if (overview is not None
                and self._overview_arr_token != self._dataset_token):
            dataset_trace.note("paint.dropped", which="overview_arr",
                               panel=dataset_trace.ident(self),
                               token=self._dataset_token,
                               store_token=self._overview_arr_token,
                               fingerprint=dataset_trace.fingerprint(overview))
            self._overview_arr = overview = None
            self._overview_arr_token = None
        if rgb is not None:
            self.img_item.setImage(rgb, autoLevels=False)
            self.img_item.setRect(rect)
            tissue_log.image_note("panel.paint", rgb, store="channel_rgb",
                                  rect=f"{self.ov_w}x{self.ov_h}")
            dataset_trace.note("paint.drawn", which="channel_rgb",
                               panel=dataset_trace.ident(self),
                               token=self._dataset_token,
                               rect=f"{self.ov_w}x{self.ov_h}",
                               fingerprint=dataset_trace.fingerprint(rgb))
        elif overview is not None:
            self.img_item.setImage(overview, autoLevels=True)
            self.img_item.setRect(rect)
            # THE PLAIN 2-D OVERVIEW, not the composed frame. A user cannot
            # tell the two apart by looking, and a composed frame that is
            # later replaced by this looks exactly like a frame that never
            # arrived -- so the log says which store was painted, every time.
            tissue_log.image_note("panel.paint", overview,
                                  store="overview_arr",
                                  had_channel_rgb=(self._channel_rgb
                                                   is not None),
                                  rect=f"{self.ov_w}x{self.ov_h}")
            dataset_trace.note("paint.drawn", which="overview_arr",
                               panel=dataset_trace.ident(self),
                               token=self._dataset_token,
                               rect=f"{self.ov_w}x{self.ov_h}",
                               fingerprint=dataset_trace.fingerprint(overview))
        else:
            try:
                self.img_item.clear()
            except Exception:                               # noqa: BLE001
                pass
            return
        # Fit ONCE per overview geometry, and only while the camera is
        # still the PANEL's.
        #
        # "Once per geometry" alone was not enough, and the gap is one
        # pixel of arithmetic. Before an overview lands, `_thumb_rect`
        # ESTIMATES the geometry as `round(full / ds)` so that a
        # host-pushed channel picture has a rectangle to be stretched onto;
        # the real overview is `read_region(..., ds)`, i.e. `arr[::ds,
        # ::ds]`, whose shape is `ceil(full / ds)`. On a slide whose height
        # or width is not an exact multiple of the downsample those differ,
        # so `_thumb_fitted` "changed" and the late overview re-fitted the
        # whole slide -- over the zoom or pan the user had made in the
        # meantime, while the status line still said "Loading". That is the
        # reported "the thumbnail is there but the wheel does nothing": the
        # wheel did work, and was undone a moment later.
        #
        # The geometry is recorded either way, so the two pieces of state
        # never contradict each other: after this call `_thumb_fitted`
        # means "the panel has seen this geometry", and
        # `_thumbnail_camera_touched` alone decides whose the camera is. A
        # double-click reset clears the bit, which is what earns a later
        # shape correction its one exact fit.
        if self._thumb_fitted != (self.ov_w, self.ov_h):
            self._thumb_fitted = (self.ov_w, self.ov_h)
            if not self._thumbnail_camera_touched:
                self.vb.setRange(rect, padding=0.01)

    def _result_is_mine(self, kind, gen=None, loader=None, token=_UNSET):
        """Is a finished read still this panel's, and this DATASET's?

        One judgement for both outcomes. A read of the previous slide that
        FAILS must not be able to change this panel either: turning the new
        slide's "Loading…" into "Overview load failed" is the previous slide
        writing over the current one's state, which is the same defect as
        installing its pixels.

        Three independent ways a result can be foreign, because no one of
        them catches every case: the panel started another read (generation),
        the panel was rebound to another loader (loader), or the panel is on
        another dataset entirely -- which the first two can miss, since a
        generation is per panel and a loader object can be reused.
        """
        if getattr(self, "_disposed", False):
            dataset_trace.note(f"{kind}.rejected", why="disposed",
                               panel=dataset_trace.ident(self))
            return False
        if gen is not None and gen != getattr(self, "_ov_gen", gen):
            dataset_trace.note(f"{kind}.rejected", why="generation",
                               panel=dataset_trace.ident(self), read_gen=gen,
                               ov_gen=getattr(self, "_ov_gen", None))
            print("[Overview] dropped a late overview read from a previous load")
            return False
        if loader is not None and loader is not self.loader:
            dataset_trace.note(f"{kind}.rejected", why="loader",
                               panel=dataset_trace.ident(self),
                               read_loader=dataset_trace.ident(loader),
                               loader=dataset_trace.ident(self.loader))
            print("[Overview] dropped an overview read for another dataset")
            return False
        if token is _UNSET:
            # Fail CLOSED once this panel knows which dataset it is on: an
            # install path that cannot name the dataset is a path that cannot
            # be checked, and those are what put the previous slide back.
            if self._dataset_token is not None:
                dataset_trace.note(f"{kind}.rejected", why="no_token",
                                   panel=dataset_trace.ident(self),
                                   token=self._dataset_token)
                return False
            return True
        if token != self._dataset_token:
            dataset_trace.note(f"{kind}.rejected", why="token",
                               panel=dataset_trace.ident(self),
                               read_token=token, token=self._dataset_token)
            print("[Overview] dropped an overview read for another dataset")
            return False
        return True

    def _on_overview_failed(self, message, gen=None, loader=None,
                            token=_UNSET):
        """A read failed. Only the CURRENT dataset's failure is reported."""
        if not self._result_is_mine("read.error", gen, loader, token):
            return
        dataset_trace.note("read.error.accepted",
                           panel=dataset_trace.ident(self),
                           token=self._dataset_token, ov_gen=gen)
        self._show_notice(f"Overview load failed: {message}")

    def _on_overview_loaded(self, arr, gen=None, loader=None, token=_UNSET):
        """Install a finished overview read — if it is still this panel's.

        A read started for the previous slide finishes after the switch; its
        pixels are that slide's and must be dropped rather than drawn under the
        new slide's name.
        """
        if not self._result_is_mine("read", gen, loader, token):
            return
        dataset_trace.note("read.accepted", panel=dataset_trace.ident(self),
                           token=self._dataset_token, ov_gen=gen,
                           shape=getattr(arr, "shape", None))
        self.ov_h, self.ov_w = arr.shape
        self._overview_arr = arr
        self._overview_arr_token = (self._dataset_token if token is _UNSET
                                    else token)
        self._apply_thumbnail()
        self._refresh_hint()

    # ── Coordinate helpers ────────────────────────────────────────────

    def _ov_pos(self, scene_pos):
        if not hasattr(self, 'ov_h'):
            return 0, 0
        # Through the VIEW, not through the image item: the item now
        # carries a rect (a host-pushed channel image is a different shape
        # from the overview and is stretched onto the overview's rectangle),
        # so its local coordinates are its own pixels rather than overview
        # ones. The view's coordinates ARE overview pixels, always -- which
        # is what every other coordinate here is in.
        p = self.vb.mapSceneToView(scene_pos)
        r = int(np.clip(p.y(), 0, self.ov_h - 1))
        c = int(np.clip(p.x(), 0, self.ov_w - 1))
        return r, c   # (row, col)

    def _ov_pos_f(self, scene_pos):
        """Like `_ov_pos`, but WITHOUT rounding to whole overview pixels.

        A drag has to be measured at better than one overview pixel (one
        overview pixel is `self.ds` = 32 full-image pixels), so the patch
        editing maths works in these floats and rounds only once, at the
        end, when it writes level-0 integers back into the model.
        """
        if not hasattr(self, 'ov_h'):
            return 0.0, 0.0
        p = self.vb.mapSceneToView(scene_pos)
        return float(p.y()), float(p.x())

    def _to_fullres(self, r, c):
        """Overview (row,col) → full-res (y, x)."""
        return int(r * self.ds), int(c * self.ds)

    # ── Mode switching ────────────────────────────────────────────────

    def set_edit_policy(self, *, roi_create=None, roi_delete=None,
                        patch_edit=None):
        """Narrow the edits this panel accepts.  Only the given flags change.

        The panel is shared between steps, so the policy is a property of the
        step that is showing it, not of the panel.  Nothing here duplicates an
        editing implementation: the existing actions simply refuse.
        """
        if roi_create is not None:
            self._roi_create_allowed = bool(roi_create)
        if roi_delete is not None:
            self._roi_delete_allowed = bool(roi_delete)
        if patch_edit is not None:
            self._patch_edit_allowed = bool(patch_edit)
        # A tool that is no longer allowed cannot stay armed: an ROI polygon
        # half drawn under the old policy is dropped rather than left to be
        # closed by a keystroke.
        if not self._roi_create_allowed and self._mode == 'roi':
            self._cur_pts.clear()
            self._redraw_cur_polygon()
            self._set_mode('patch' if self._patch_edit_allowed else None)

    def edit_policy(self):
        return {"roi_create": self._roi_create_allowed,
                "roi_delete": self._roi_delete_allowed,
                "patch_edit": self._patch_edit_allowed}

    def _set_mode(self, mode):
        """'roi', 'patch', or None -- None is navigate/pan: no drawing tool,
        a click emits `navigate_requested`, a left-drag pans."""
        if mode == 'roi' and not self._roi_create_allowed:
            self._show_notice("Drawing a new ROI is not available in this step.")
            return
        if mode == 'patch' and not self._patch_edit_allowed:
            self._show_notice("Patch editing is not available in this step.")
            return
        self._mode = mode
        # _btn_roi / _btn_patch 已从 OverviewPanel 移除，
        # 模式切换状态由 Step0Page 工具栏按钮负责，这里只更新内部状态和UI
        self._roi_ctrl.setVisible(mode == 'roi')
        self._patch_ctrl.setVisible(mode == 'patch')
        if mode == 'roi':
            self._mode_hint = (
                "Left-click = Add vertex (inside an existing ROI: jump there)  |  "
                "Enter/Right-click = Close ROI  |  Z = Undo  |  D = Delete  "
                "|  Scroll = Zoom  |  Middle-drag = Pan  |  Double-click = Reset",
                "color:#6bcb77;font-size:10px;")
        elif mode is None:
            self._mode_hint = ("", "")
        else:
            self._mode_hint = (
                "Left-drag = Add Patch  |  Right-click = Delete last  |  Click a "
                "patch's edge or label = Adjust it  "
                "|  Scroll = Zoom  |  Right-drag = Pan  |  Double-click = Reset",
                "color:#777;font-size:10px;")
        self._refresh_hint()
        # Abort any in-progress polygon when switching away
        if mode != 'roi' and self._cur_pts:
            self._cur_pts.clear()
            self._redraw_cur_polygon()

    def _on_overview_click(self, event):
        """Reset view to full image on double-click.

        This is the user handing the camera BACK: the whole thumbnail is
        fitted now, and the panel owns it again, so the state left behind
        is exactly the state a slide that had never been touched would be
        in -- fitted to the geometry that is on screen, not touched. A
        later shape correction (the real overview landing after an
        estimate) therefore still gets its one exact fit, and nothing else
        moves the view until the user does.
        """
        if event.double():
            if hasattr(self, 'ov_h') and hasattr(self, 'ov_w'):
                self.vb.setRange(
                    QRectF(0, 0, self.ov_w, self.ov_h), padding=0.01
                )
                self._thumbnail_camera_touched = False
                self._thumb_fitted = (self.ov_w, self.ov_h)

    # ── ROI polygon helpers ───────────────────────────────────────────

    @staticmethod
    def _point_in_polygon(px, py, poly_ov):
        """
        Ray-casting point-in-polygon test.
        poly_ov: [(col, row), …] in overview pixel coords.
        px, py: (col, row) to test.
        """
        n      = len(poly_ov)
        inside = False
        xp, yp = px, py
        j      = n - 1
        for i in range(n):
            xi, yi = poly_ov[i]
            xj, yj = poly_ov[j]
            if ((yi > yp) != (yj > yp)) and \
               (xp < (xj - xi) * (yp - yi) / (yj - yi + 1e-12) + xi):
                inside = not inside
            j = i
        return inside

    def _find_roi_for_patch(self, r, c):
        """Return the unique ROI containing the centre, if there is one."""
        hits = []
        for i, roi in enumerate(self._rois):
            poly = roi.get("polygon_display", [])
            if poly and self._point_in_polygon(c, r, poly):
                hits.append(i)
            elif not poly:
                bbox = roi.get("bbox_fullres") or []
                if len(bbox) == 4:
                    y0, y1, x0, x1 = bbox
                    if y0 <= r * self.ds <= y1 and x0 <= c * self.ds <= x1:
                        hits.append(i)
        return hits[0] if len(hits) == 1 else None

    def _redraw_cur_polygon(self):
        if self._cur_line is not None:
            self.vb.removeItem(self._cur_line)
            self._cur_line = None
        if self._cur_preview is not None:
            self.vb.removeItem(self._cur_preview)
            self._cur_preview = None
        if len(self._cur_pts) >= 1:
            xs = [p[0] for p in self._cur_pts]
            ys = [p[1] for p in self._cur_pts]
            self._cur_line = pg.PlotDataItem(
                xs, ys,
                pen=pg.mkPen('#ffff00', width=1.5, style=Qt.DashLine),
                symbol='o', symbolSize=5,
                symbolPen=pg.mkPen('#ffff00'),
                symbolBrush=pg.mkBrush('#ffff00'),
            )
            self.vb.addItem(self._cur_line)

    def _update_preview_line(self, r, c):
        if not self._cur_pts:
            return
        lc, lr = self._cur_pts[-1]
        if self._cur_preview is not None:
            self.vb.removeItem(self._cur_preview)
        self._cur_preview = pg.PlotDataItem(
            [lc, c], [lr, r],
            pen=pg.mkPen('#ffff0077', width=1, style=Qt.DotLine),
        )
        self.vb.addItem(self._cur_preview)

    def _finish_roi(self):
        if not self._roi_create_allowed:
            self._show_notice("Drawing a new ROI is not available in this step.")
            return
        if len(self._cur_pts) < 3:
            self._show_notice("⚠ ROI needs at least 3 vertices")
            return
        poly_fullres = [(int(c * self.ds), int(r * self.ds))
                        for c, r in self._cur_pts]
        xs_fr = [p[0] for p in poly_fullres]
        ys_fr = [p[1] for p in poly_fullres]
        if (max(0, min(xs_fr)) >= min(self.full_w, max(xs_fr)) or
                max(0, min(ys_fr)) >= min(self.full_h, max(ys_fr))):
            self._show_notice("⚠ ROI needs a non-empty bounding box")
            return
        if roi_group_overlaps([*self._rois, {"polygon_fullres": poly_fullres}]):
            self._show_notice("ROIs cannot overlap. Draw it beside the other ROI.")
            return
        # 自动生成默认名，保证不重名
        base = self._roi_name_edit.text().strip() or f"ROI_{len(self._rois)+1}"
        existing = {r["name"] for r in self._rois}
        name = base
        suffix = 2
        while name in existing:
            name = f"{base}_{suffix}"
            suffix += 1
        idx   = len(self._rois)
        color = ROI_COLORS[idx % len(ROI_COLORS)]

        pts_closed = self._cur_pts + [self._cur_pts[0]]
        xs = [p[0] for p in pts_closed]
        ys = [p[1] for p in pts_closed]
        poly_item = pg.PlotDataItem(
            xs, ys,
            pen=pg.mkPen(color, width=2),
            fillLevel=0,
            brush=pg.mkBrush(color + '33'),
        )
        cx = np.mean([p[0] for p in self._cur_pts])
        cy = np.mean([p[1] for p in self._cur_pts])
        lbl_item = pg.TextItem(name, color=color, anchor=(0.5, 0.5))
        lbl_item.setPos(cx, cy)
        self.vb.addItem(poly_item)
        self.vb.addItem(lbl_item)
        self._roi_artists.append([poly_item, lbl_item])

        xs_fr = [p[0] for p in poly_fullres]
        ys_fr = [p[1] for p in poly_fullres]
        bbox  = [
            max(0, min(ys_fr)),
            min(self.full_h, max(ys_fr)),
            max(0, min(xs_fr)),
            min(self.full_w, max(xs_fr)),
        ]
        self._rois.append({
            "name":            name,
            "color":           color,
            "polygon_display": list(self._cur_pts),
            "polygon_fullres": poly_fullres,
            "downsample":      self.ds,
            "bbox_fullres":    bbox,
            "patch_indices":   [],
        })

        self._cur_pts.clear()
        self._redraw_cur_polygon()

        # Advance default name
        next_n = len(self._rois) + 1
        self._roi_name_edit.setText(f"ROI_{next_n}")

        self._update_info()
        self._refresh_hint()
        self.rois_changed.emit(list(self._rois))

    def _undo_vertex(self):
        if self._cur_pts:
            self._cur_pts.pop()
            self._redraw_cur_polygon()

    def _delete_last_roi(self):
        if not self._roi_delete_allowed:
            self._show_notice("Deleting an ROI is not available in this step.")
            return
        if not self._rois:
            return
        roi = self._rois.pop()
        for a in self._roi_artists.pop():
            self.vb.removeItem(a)
        # Cascade: remove all patches belonging to this ROI
        dead_indices = set(roi.get("patch_indices", []))
        self._patches = [
            p for i, p in enumerate(self._patches)
            if i not in dead_indices
        ]
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        self.rois_changed.emit(list(self._rois))
        self.patches_changed.emit(self._patch_coords())

    def clear_rois(self):
        if not self._roi_delete_allowed:
            self._show_notice("Deleting an ROI is not available in this step.")
            return
        for arts in self._roi_artists:
            for a in arts:
                self.vb.removeItem(a)
        self._rois.clear()
        self._roi_artists.clear()
        self._cur_pts.clear()
        self._redraw_cur_polygon()
        # Remove all ROI-bound patches
        self._patches = [p for p in self._patches if p["roi_idx"] is None]
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        self.rois_changed.emit([])
        self.patches_changed.emit(self._patch_coords())

    def save_rois(self):
        if not self._rois:
            QMessageBox.information(self, "No ROIs", "No ROIs to save.")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Save ROI Config",
            os.path.join(OUTPUT_DIR, "roi_config.json"),
            "JSON (*.json)"
        )
        if not path:
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = [{k: v for k, v in r.items() if k != "patch_indices"}
                for r in self._rois]
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        QMessageBox.information(
            self, "Saved",
            f"{len(self._rois)} ROIs saved to:\n{path}"
        )

    def load_rois(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Load ROI Config",
            os.path.join(OUTPUT_DIR, "roi_config.json"),
            "JSON (*.json)"
        )
        if not path or not os.path.exists(path):
            return
        try:
            with open(path, encoding='utf-8') as f:
                rois = json.load(f)
            if roi_group_overlaps(rois):
                raise ValueError("ROIs cannot overlap. No ROIs were loaded.")
            self.clear_rois()
            for roi in rois:
                roi["patch_indices"] = []
                self._rois.append(roi)
                color = roi.get('color', ROI_COLORS[0])
                pts   = roi.get('polygon_display', [])
                if not pts:
                    continue
                pts_c = pts + [pts[0]]
                poly_item = pg.PlotDataItem(
                    [p[0] for p in pts_c], [p[1] for p in pts_c],
                    pen=pg.mkPen(color, width=2),
                    fillLevel=0, brush=pg.mkBrush(color + '33'),
                )
                cx = np.mean([p[0] for p in pts])
                cy = np.mean([p[1] for p in pts])
                lbl_item = pg.TextItem(
                    roi['name'], color=color, anchor=(0.5, 0.5)
                )
                lbl_item.setPos(cx, cy)
                self.vb.addItem(poly_item)
                self.vb.addItem(lbl_item)
                self._roi_artists.append([poly_item, lbl_item])
            self._update_info()
            self.rois_changed.emit(list(self._rois))
            self._set_mode('roi')
            QMessageBox.information(
                self, "Loaded",
                f"{len(rois)} ROIs loaded from:\n{path}"
            )
        except Exception as e:
            QMessageBox.warning(self, "Error", f"Failed to load ROIs:\n{e}")

    # ── Patch helpers ─────────────────────────────────────────────────

    def _allocate_patch_id(self):
        if self.patch_id_allocator is not None:
            pid = int(self.patch_id_allocator())
        else:
            pid = self._patch_id_high + 1
        self._patch_id_high = max(self._patch_id_high, pid)
        return pid

    def _new_patch_entry(self, coords, roi_idx):
        pid = self._allocate_patch_id()
        return {"roi_idx": roi_idx, "coords": tuple(int(v) for v in coords),
                "id": pid, "name": default_patch_name(pid)}

    def patch_name(self, patch_idx):
        """What every view shows for the patch at `patch_idx`."""
        if 0 <= patch_idx < len(self._patches):
            pd = self._patches[patch_idx]
            return pd.get("name") or default_patch_name(pd.get("id") or patch_idx + 1)
        return ""

    def rename_patch(self, patch_idx, name):
        """Give the patch at `patch_idx` a new name; its id does not change.

        Refused (returns False) for an empty name or one another patch
        already has -- two patches answering to one name is exactly the
        confusion stable names are for. A rename is a finished edit, so it
        goes out through `patches_changed` like every other.
        """
        if not self._patch_edit_allowed:
            return False
        if not 0 <= patch_idx < len(self._patches):
            return False
        new = str(name or "").strip()
        if not new:
            return False
        if any(self.patch_name(i) == new for i in range(len(self._patches)) if i != patch_idx):
            return False
        if self.patch_name(patch_idx) == new:
            return True
        self._patches[patch_idx]["name"] = new
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        self.patches_changed.emit(self._patch_coords())
        return True

    def _patches_in_roi(self, roi_idx):
        return sum(1 for p in self._patches if p["roi_idx"] == roi_idx)

    def _add_patch(self, fy0, fy1, fx0, fx1, rmin, rmax, cmin, cmax, roi_idx):
        """Add a new patch, draw its visual, update info.

        There is no cap on how many patches an ROI (or the bare canvas) may
        hold: how many places on the slide are worth measuring is the user's
        judgement, not this panel's.
        """
        if not self._patch_edit_allowed:
            return
        if self._rois and not self.full_wsi_mode:
            roi_idx = self._find_roi_for_patch(
                (fy0 + fy1) / (2.0 * self.ds), (fx0 + fx1) / (2.0 * self.ds))
            if roi_idx is None:
                self._show_notice("⚠ Patch centre must be inside exactly one ROI")
                return
        self._patches.append(self._new_patch_entry((fy0, fy1, fx0, fx1), roi_idx))
        if roi_idx is not None:
            self._rois[roi_idx]["patch_indices"].append(
                len(self._patches) - 1
            )

        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        # The gesture ends here and everything the host does about it happens
        # inside this emit, on this thread. That is the span the "drawing a
        # second patch freezes the window" complaint has to be measured
        # against.
        perf_trace.mark("patch.added", patches=len(self._patches))
        with perf_trace.span("patch.emit_patches_changed",
                             patches=len(self._patches)):
            self.patches_changed.emit(self._patch_coords())

    def add_patch_rect(self, fy0, fy1, fx0, fx1, roi_idx=None):
        """Add a patch from a FULL-RESOLUTION rectangle, with no drawing.

        The public form of `_add_patch` for callers that already know the
        level-0 rectangle they want, rather than a drag on this canvas. It goes through the
        same list, the same artists and the same `patches_changed` signal,
        so a patch made this way is indistinguishable from a drawn one
        everywhere downstream.

        """
        coords = (int(fy0), int(fy1), int(fx0), int(fx1))
        if self._rois and not self.full_wsi_mode:
            roi_idx = self._find_roi_for_patch(
                (coords[0] + coords[1]) / (2.0 * self.ds),
                (coords[2] + coords[3]) / (2.0 * self.ds))
            if roi_idx is None:
                self._show_notice("⚠ Patch centre must be inside exactly one ROI")
                return None
        self._patches.append(self._new_patch_entry(coords, roi_idx))
        if roi_idx is not None and 0 <= roi_idx < len(self._rois):
            self._rois[roi_idx]["patch_indices"].append(len(self._patches) - 1)
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        self.patches_changed.emit(self._patch_coords())
        return coords

    def add_patch_rects(self, rects):
        """Add several FULL-RESOLUTION rectangles as ONE edit.

        For generated patches (Step1's `Random…`): each gets the next id and
        its ROI by centre, as a drawn patch would, and `patches_changed`
        fires once -- one publication for the batch, not one per patch.
        Returns the rectangles added.
        """
        added = []
        for fy0, fy1, fx0, fx1 in rects or []:
            coords = (int(fy0), int(fy1), int(fx0), int(fx1))
            roi_idx = None
            if self._rois and not self.full_wsi_mode:
                cy = ((coords[0] + coords[1]) / 2.0) / float(self.ds)
                cx = ((coords[2] + coords[3]) / 2.0) / float(self.ds)
                roi_idx = self._find_roi_for_patch(cy, cx)
                if roi_idx is None:
                    self._show_notice("⚠ Patch centre must be inside exactly one ROI")
                    continue
            self._patches.append(self._new_patch_entry(coords, roi_idx))
            if roi_idx is not None and 0 <= roi_idx < len(self._rois):
                self._rois[roi_idx].setdefault("patch_indices", []).append(len(self._patches) - 1)
            added.append(coords)
        if added:
            self._rebuild_patch_artists()
            self._update_info()
            self.patches_changed.emit(self._patch_coords())
        return added

    def restore_patch_records(self, records, replace=False, active_roi_idx=0):
        """Bring saved patches back, WITH their ids and names, as ONE edit.

        For a loaded pre-segmentation plan (user ruling, 2026-09-24): a saved
        patch coming back is the same patch, so it keeps its id -- which is
        not a new patch taking an old number. `replace` drops current patches
        in the active ROI; otherwise a record whose id is already here is skipped
        (never duplicated) and a name another patch holds is changed to stay
        unique. Returns (added_ids, renamed: {id: new_name}).
        """
        if not self._patch_edit_allowed:
            return [], {}
        if replace:
            self._patches = [p for p in self._patches
                             if len(self._rois) > 1 and not self.full_wsi_mode
                             and p.get("roi_idx") != active_roi_idx]
            for roi in self._rois:
                roi["patch_indices"] = []
            for index, patch in enumerate(self._patches):
                ri = patch.get("roi_idx")
                if ri is not None and 0 <= ri < len(self._rois):
                    self._rois[ri]["patch_indices"].append(index)
        present = {p.get("id") for p in self._patches}
        taken = {self.patch_name(i) for i in range(len(self._patches))}
        added, renamed = [], {}
        for rec in records or []:
            pid = rec.get("id")
            bbox = rec.get("bbox") or rec.get("bbox_fullres")
            if pid is None or not bbox or len(bbox) != 4 or pid in present:
                continue
            coords = tuple(int(v) for v in bbox)
            name = str(rec.get("name") or default_patch_name(pid))
            if name in taken:
                alt = default_patch_name(pid)
                name = alt if alt not in taken else f"{name} ({pid})"
                renamed[int(pid)] = name
            roi_idx = None
            if self._rois and not self.full_wsi_mode:
                cy = ((coords[0] + coords[1]) / 2.0) / float(self.ds)
                cx = ((coords[2] + coords[3]) / 2.0) / float(self.ds)
                roi_idx = self._find_roi_for_patch(cy, cx)
            self._patches.append({"roi_idx": roi_idx, "coords": coords,
                                  "id": int(pid), "name": name})
            if roi_idx is not None and 0 <= roi_idx < len(self._rois):
                self._rois[roi_idx].setdefault("patch_indices", []).append(len(self._patches) - 1)
            self._patch_id_high = max(self._patch_id_high, int(pid))
            present.add(pid)
            taken.add(name)
            added.append(int(pid))
        if added or replace:
            self._selected_patch_idx = -1
            self._rebuild_patch_artists()
            self._update_info()
            self._refresh_hint()
            self.patches_changed.emit(self._patch_coords())
        return added, renamed

    def remove_patches(self, indices):
        """Remove several patches as ONE edit -- one `patches_changed`, one
        publication (Step1's `Delete` on the ticked patches). Ids of the
        others do not change. Returns how many were removed."""
        if not self._patch_edit_allowed:
            return 0
        dead = {int(i) for i in indices if 0 <= int(i) < len(self._patches)}
        if not dead:
            return 0
        self._patches = [p for i, p in enumerate(self._patches) if i not in dead]
        for roi in self._rois:
            roi["patch_indices"] = []
        for i, patch in enumerate(self._patches):
            ri = patch.get("roi_idx")
            if ri is not None and 0 <= ri < len(self._rois):
                self._rois[ri].setdefault("patch_indices", []).append(i)
        was_adjusting = self._selected_patch_idx >= 0
        self._selected_patch_idx = -1
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        if was_adjusting:
            self.patch_selection_changed.emit(-1)
        self.patches_changed.emit(self._patch_coords())
        return len(dead)

    def _remove_last_patch(self):
        if not self._patch_edit_allowed:
            return
        if not self._patches:
            return
        removed_idx = len(self._patches) - 1
        removed = self._patches.pop()
        # Remove from ROI's patch_indices
        if removed["roi_idx"] is not None:
            ri = removed["roi_idx"]
            if 0 <= ri < len(self._rois):
                self._rois[ri]["patch_indices"] = [
                    i for i in self._rois[ri]["patch_indices"]
                    if i != removed_idx
                ]
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        self.patches_changed.emit(self._patch_coords())

    def _remove_patch(self, patch_idx):
        if not self._patch_edit_allowed:
            return
        if patch_idx < 0 or patch_idx >= len(self._patches):
            return
        removed = self._patches.pop(patch_idx)
        if removed["roi_idx"] is not None:
            ri = removed["roi_idx"]
            if 0 <= ri < len(self._rois):
                self._rois[ri]["patch_indices"] = [
                    i for i in self._rois[ri].get("patch_indices", [])
                    if i != patch_idx
                ]
        for roi in self._rois:
            roi["patch_indices"] = [
                (i - 1 if i > patch_idx else i)
                for i in roi.get("patch_indices", [])
                if i != patch_idx
            ]
        # Deleting the patch under adjustment ENDS the adjustment: there is
        # nothing left to drag, and silently promoting a neighbour into the
        # role would hand the next click to a rectangle nobody picked.
        was_adjusting = self._selected_patch_idx >= 0
        self._selected_patch_idx = -1
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        if was_adjusting:
            self.patch_selection_changed.emit(-1)
        self.patches_changed.emit(self._patch_coords())

    def _select_patch_artist(self, patch_idx):
        """Highlight one patch (-1 = none) and tell the host about it."""
        if patch_idx < -1 or patch_idx >= len(self._patches):
            patch_idx = -1
        if patch_idx == self._selected_patch_idx:
            return
        self._selected_patch_idx = patch_idx
        self._rebuild_patch_artists()
        self._refresh_hint()
        self.patch_selection_changed.emit(patch_idx)

    # ── Direct patch editing on the thumbnail ─────────────────
    #
    # A patch is a rectangle on the tissue, so the honest way to move or
    # resize one is to drag it where it is drawn. The panel does its own
    # hit-testing rather than leaning on interactive pyqtgraph items: the
    # viewport event filter below swallows the mouse before the scene ever
    # sees it (it has to — it owns drawing, panning and navigation), so an
    # item that "handles clicks itself" would simply never be told.
    #
    # Selecting a patch is an explicit STATE, not a side effect of a click
    # that happened to land on tissue. A patch is picked up by clicking its
    # BORDER or its LABEL -- in any mode, because the drawing-mode buttons
    # stay pressed all day and the user should not have to disarm one to nudge
    # a rectangle. While that state is on, the thumbnail is an editor and
    # nothing else: drawing and navigation are suspended, whatever the mode
    # buttons say, until a click somewhere else ends it.

    def _patch_display_rect(self, patch_idx):
        """The patch's rectangle in overview (display) coordinates, as
        (left, top, width, height) floats."""
        fy0, fy1, fx0, fx1 = self._patches[patch_idx]["coords"]
        ds = float(self.ds or 1)
        return (fx0 / ds, fy0 / ds, (fx1 - fx0) / ds, (fy1 - fy0) / ds)

    def _patch_handle_size(self, w, h):
        """Half-width of a resize handle, in overview pixels: big enough to
        grab on a small patch, never big enough to swallow the patch."""
        return float(min(PATCH_HANDLE_MAX_OV,
                         max(PATCH_HANDLE_MIN_OV, min(w, h) * 0.18)))

    @staticmethod
    def _patch_handle_center(x, y, w, h, dy, dx):
        return (x + (dx + 1) * 0.5 * w, y + (dy + 1) * 0.5 * h)

    def _ov_per_screen_px(self):
        """Overview pixels per screen pixel at the current zoom."""
        try:
            vr = self.vb.viewRange()
            vpw = max(1, self.gview.viewport().width())
            return max(1e-6, abs(vr[0][1] - vr[0][0]) / float(vpw))
        except Exception:
            return 1.0

    def _patch_border_tol(self):
        """How far off a patch's outline a click still counts as ON it."""
        return max(PATCH_BORDER_TOL_OV,
                   PATCH_BORDER_TOL_PX * self._ov_per_screen_px())

    def _patch_label_rect(self, patch_idx):
        """The "P3" tag's box in overview coords, (x0, y0, x1, y1).

        The label is drawn with anchor (0, 1) at the patch's top-left corner,
        so it hangs ABOVE the rectangle; it ignores the view transform, hence
        the screen-to-overview conversion of its own bounding box.
        """
        x, y, w, h = self._patch_display_rect(patch_idx)
        s = self._ov_per_screen_px()
        lw, lh = 20.0 * s, 16.0 * s
        if 0 <= patch_idx < len(self._patch_artists):
            try:
                br = self._patch_artists[patch_idx][1].boundingRect()
                if br.width() > 0 and br.height() > 0:
                    lw, lh = br.width() * s, br.height() * s
            except Exception:
                pass
        return (x, y - lh, x + lw, y)

    def _patch_edge_hit_test(self, r, c):
        """Which patch's BORDER or LABEL is under (row, col)? -- or None.

        This is the gesture that ENTERS the adjust state, and it deliberately
        ignores the interior: the middle of a patch is still tissue, so a
        click there still draws or still navigates, exactly as the mode says.
        Only the outline and the tag are the patch's own furniture. Patches
        are tested from the top of the stack down.
        """
        tol = self._patch_border_tol()
        for i in range(len(self._patches) - 1, -1, -1):
            lx0, ly0, lx1, ly1 = self._patch_label_rect(i)
            if lx0 - tol <= c <= lx1 + tol and ly0 - tol <= r <= ly1 + tol:
                return i
            x, y, w, h = self._patch_display_rect(i)
            if not (x - tol <= c <= x + w + tol and y - tol <= r <= y + h + tol):
                continue
            if (abs(c - x) <= tol or abs(c - (x + w)) <= tol
                    or abs(r - y) <= tol or abs(r - (y + h)) <= tol):
                return i
        return None

    def _selected_patch_hit_test(self, r, c):
        """What of the patch under adjustment is at (row, col)?

        Returns (patch_idx, handle) -- handle is a (dy, dx) direction pair for
        a resize grip, None for the body -- or None for anywhere else, which
        is the click that ends the adjustment. The grips win over the body:
        they stick out past the outline.
        """
        sel = self._selected_patch_idx
        if not (0 <= sel < len(self._patches)):
            return None
        x, y, w, h = self._patch_display_rect(sel)
        hs = self._patch_handle_size(w, h)
        for dy, dx in PATCH_HANDLE_DIRS:
            hx, hy = self._patch_handle_center(x, y, w, h, dy, dx)
            if abs(c - hx) <= hs and abs(r - hy) <= hs:
                return sel, (dy, dx)
        if x <= c <= x + w and y <= r <= y + h:
            return sel, None
        lx0, ly0, lx1, ly1 = self._patch_label_rect(sel)
        if lx0 <= c <= lx1 and ly0 <= r <= ly1:
            return sel, None
        return None

    def _begin_patch_drag(self, idx, handle, r, c, press_pos):
        """Take hold of a patch: the press that starts a move or a resize."""
        if not self._patch_edit_allowed:
            return
        self._patch_drag = {
            "idx":    idx,
            "handle": handle,
            "start":  (r, c),
            "press":  press_pos,
            "coords": tuple(self._patches[idx]["coords"]),
            "moved":  False,
        }
        self._nav_press = None
        self._nav_moved = False
        self._drag_start = None

    def _patch_geometry_for_drag(self, drag, r, c):
        """The level-0 rect a move/resize gesture has reached, clamped to the
        slide and to a minimum size, rounded to whole level-0 pixels."""
        y0, y1, x0, x1 = drag["coords"]
        ds = float(self.ds or 1)
        dy = (r - drag["start"][0]) * ds
        dx = (c - drag["start"][1]) * ds
        m = PATCH_MIN_FULL_PX
        H, W = int(self.full_h), int(self.full_w)

        if drag["handle"] is None:            # move the whole rectangle
            dy = int(round(dy))
            dx = int(round(dx))
            dy = max(-y0, min(H - y1, dy))
            dx = max(-x0, min(W - x1, dx))
            return (y0 + dy, y1 + dy, x0 + dx, x1 + dx)

        hy, hx = drag["handle"]
        ny0, ny1, nx0, nx1 = y0, y1, x0, x1
        if hy < 0:
            ny0 = min(max(0, int(round(y0 + dy))), ny1 - m)
        elif hy > 0:
            ny1 = max(min(H, int(round(y1 + dy))), ny0 + m)
        if hx < 0:
            nx0 = min(max(0, int(round(x0 + dx))), nx1 - m)
        elif hx > 0:
            nx1 = max(min(W, int(round(x1 + dx))), nx0 + m)
        # A minimum size that would push an edge off the slide pulls the
        # OTHER edge in instead, so the rect never leaves the picture.
        if ny1 > H:
            ny1, ny0 = H, min(ny0, H - m)
        if nx1 > W:
            nx1, nx0 = W, min(nx0, W - m)
        return (max(0, ny0), ny1, max(0, nx0), nx1)

    def _commit_patch_geometry(self, patch_idx, coords, revert_to=None):
        """Write an edited rectangle back into the patch model.

        The single write-back path for every geometry edit (drag, resize and
        the pyqtgraph-ROI callback): it clamps, re-homes the patch in whatever
        ROI now contains its centre, relinks `patch_indices`, redraws and emits
        `patches_changed` exactly ONCE — the same signal a drawn patch emits,
        so the patch list, Step 1 and every other listener see no difference.
        Returns True when the edit was accepted.
        """
        if not self._patch_edit_allowed:
            return False
        if patch_idx < 0 or patch_idx >= len(self._patches):
            return False
        fy0, fy1, fx0, fx1 = [int(round(v)) for v in coords]
        fy0 = max(0, min(int(self.full_h), fy0))
        fy1 = max(0, min(int(self.full_h), fy1))
        fx0 = max(0, min(int(self.full_w), fx0))
        fx1 = max(0, min(int(self.full_w), fx1))
        if fy1 <= fy0 or fx1 <= fx0:
            if revert_to is not None:
                self._patches[patch_idx]["coords"] = tuple(revert_to)
                self._rebuild_patch_artists()
            return False
        ds = float(self.ds or 1)
        roi_idx = self._patches[patch_idx].get("roi_idx")
        if self._rois and not getattr(self, "full_wsi_mode", False):
            roi_idx = self._find_roi_for_patch(
                ((fy0 + fy1) / 2.0) / ds, ((fx0 + fx1) / 2.0) / ds)
            if roi_idx is None:
                self._show_notice("⚠ Patch centre must be inside exactly one ROI")
                if revert_to is not None:
                    self._patches[patch_idx]["coords"] = tuple(revert_to)
                self._rebuild_patch_artists()
                return False
        self._patches[patch_idx] = dict(
            self._patches[patch_idx], roi_idx=roi_idx, coords=(fy0, fy1, fx0, fx1))
        for roi in self._rois:
            roi["patch_indices"] = []
        for i, patch in enumerate(self._patches):
            ri = patch.get("roi_idx")
            if ri is not None and 0 <= ri < len(self._rois):
                self._rois[ri].setdefault("patch_indices", []).append(i)
        self._rebuild_patch_artists()
        self._update_info()
        self._refresh_hint()
        self.patches_changed.emit(self._patch_coords())
        return True

    def _preview_patch_geometry(self, patch_idx, coords):
        """Show where a gesture currently is, without telling anybody.

        Mid-drag the model carries the provisional rectangle so the redraw
        stays trivial; nothing is emitted until the button comes up.
        """
        if 0 <= patch_idx < len(self._patches):
            self._patches[patch_idx]["coords"] = tuple(int(v) for v in coords)
            self._rebuild_patch_artists()

    def _on_patch_roi_changed(self, patch_idx, rect):
        """A pyqtgraph RectROI reported new geometry (kept for hosts that put
        their own interactive items over this panel)."""
        if patch_idx < 0 or patch_idx >= len(self._patches):
            return
        pos = rect.pos()
        size = rect.size()
        c0 = max(0.0, float(pos.x()))
        r0 = max(0.0, float(pos.y()))
        c1 = min(float(getattr(self, "ov_w", 1)), c0 + max(1.0, float(size.x())))
        r1 = min(float(getattr(self, "ov_h", 1)), r0 + max(1.0, float(size.y())))
        self._commit_patch_geometry(
            patch_idx,
            (round(r0 * self.ds), round(r1 * self.ds),
             round(c0 * self.ds), round(c1 * self.ds)),
        )

    def _rebuild_patch_artists(self):
        """Remove all patch visuals and redraw from scratch (after any delete/renumber)."""
        for rect, lbl in self._patch_artists:
            self.vb.removeItem(rect)
            self.vb.removeItem(lbl)
        self._patch_artists.clear()

        for i, pd in enumerate(self._patches):
            x, y, w, h = self._patch_display_rect(i)
            color = patch_color_for_id(pd.get("id"), i)
            selected = (i == self._selected_patch_idx)
            # A plain rect item, not an interactive pyqtgraph ROI: every patch
            # but the selected one is pure decoration, and the selected one is
            # driven by this panel's own event filter (_selected_patch_hit_test).
            rect = QtWidgets.QGraphicsRectItem(QRectF(x, y, w, h))
            rect.setPen(pg.mkPen(color, width=3 if selected else 2))
            rect.setBrush(pg.mkBrush(color + ("33" if selected else "00")))
            rect.setZValue(20)
            rect.setAcceptedMouseButtons(Qt.NoButton)
            if selected:
                # The grips are CHILDREN of the outline, so they follow it and
                # are torn down with it — no second bookkeeping list to leak.
                hs = self._patch_handle_size(w, h)
                for dy, dx in PATCH_HANDLE_DIRS:
                    hx, hy = self._patch_handle_center(x, y, w, h, dy, dx)
                    grip = QtWidgets.QGraphicsRectItem(
                        QRectF(hx - hs, hy - hs, hs * 2, hs * 2), rect)
                    grip.setPen(pg.mkPen(color, width=1))
                    grip.setBrush(pg.mkBrush(color))
                    grip.setZValue(22)
                    grip.setAcceptedMouseButtons(Qt.NoButton)
            lbl = pg.TextItem(self.patch_name(i), color=color, anchor=(0, 1))
            lbl.setPos(x, y)
            lbl.setZValue(21)
            self.vb.addItem(rect)
            self.vb.addItem(lbl)
            self._patch_artists.append((rect, lbl))

    def clear_patches(self):
        for rect, lbl in self._patch_artists:
            self.vb.removeItem(rect)
            self.vb.removeItem(lbl)
        self._patch_artists.clear()
        self._patches.clear()
        self._selected_patch_idx = -1
        for roi in self._rois:
            roi["patch_indices"] = []
        self._update_info()
        self._refresh_hint()
        self.patches_changed.emit([])

    def _patch_coords(self):
        """The patches as `Patch` objects: the (y0,y1,x0,x1) tuple every
        existing consumer reads, carrying its id and name along."""
        return [Patch(p["coords"], p.get("id"), p.get("name")) for p in self._patches]

    # ── Info label ────────────────────────────────────────────────────

    def _show_notice(self, message):
        self.hint.setText(message)
        self.hint.setStyleSheet("color:#ffb86c;font-size:10px;")
        self.hint.show()

    def _refresh_hint(self):
        """The hint says what the NEXT click will do -- so while a patch is
        under adjustment it says that, and not what the mode button says."""
        if not hasattr(self, "hint"):
            return
        idx = self._selected_patch_idx
        if 0 <= idx < len(self._patches):
            self.hint.setText(
                f"Adjusting {self.patch_name(idx)} — drag = Move  |  handles = Resize  |  "
                f"Del = Remove  |  click elsewhere to finish"
            )
            self.hint.setStyleSheet("color:#ffd166;font-size:10px;")
            self.hint.show()
            return
        text, style = getattr(self, "_mode_hint", ("", ""))
        self.hint.setText(text)
        self.hint.setStyleSheet(style)
        self.hint.setVisible(bool(text))

    def _update_info(self):
        lines = []
        if self._rois:
            for roi in self._rois:
                c     = roi.get('color', '#aaa')
                n_p   = len(roi.get('patch_indices', []))
                bb    = roi.get('bbox_fullres', [0,0,0,0])
                lines.append(
                    f"<span style='color:{c}'>"
                    f"▶ {roi['name']}  "
                    f"{len(roi['polygon_display'])} pts  "
                    f"{bb[1]-bb[0]}×{bb[3]-bb[2]}px  "
                    f"patches:{n_p}"
                    f"</span>"
                )
        if self._patches:
            lines.append("<span style='color:#bbb'>Patches: "
                         + "  ".join(
                             f"<span style='color:{patch_color_for_id(self._patches[i].get('id'), i)}'>"
                             f"{self.patch_name(i)}</span>"
                             for i in range(len(self._patches))
                         ) + "</span>")
        if not lines:
            self._info_lbl.setText("")
        else:
            self._info_lbl.setText("<br>".join(lines))

    # ── Public API ────────────────────────────────────────────────────

    def get_patches(self):
        """Return list of (y0,y1,x0,x1) coords — backward compatible."""
        return self._patch_coords()

    def get_rois(self):
        return list(self._rois)

    def _emit_navigate(self, r, c):
        """Overview (row, col) -> full-image (y, x), clamped to the slide,
        then `navigate_requested`."""
        ds = float(self.ds or 1)
        y = int(min(max(0, self.full_h - 1), max(0, r * ds)))
        x = int(min(max(0, self.full_w - 1), max(0, c * ds)))
        self.navigate_requested.emit(y, x)

    # ── v14.2c current-view rectangle overlay (not an ROI) ───────────────────
    def set_current_view_rect(self, full_rect):
        """Draw the main viewer's current viewport as a non-interactive outline.

        full_rect : (y0, y1, x0, x1) in FULL-IMAGE pixels (same convention as
        patch coords), or None to clear. Converted to overview display coords by
        dividing by self.ds — the same full-image->overview transform the patch/
        ROI artists use (cx = x/ds, cy = y/ds). This overlay is purely visual:
        it is never added to self._rois and does not interfere with ROI editing.
        """
        if full_rect is None:
            self.clear_current_view_rect()
            return
        y0, y1, x0, x1 = (float(v) for v in full_rect)
        ds = float(self.ds or 1)
        xs = [x0 / ds, x1 / ds, x1 / ds, x0 / ds, x0 / ds]
        ys = [y0 / ds, y0 / ds, y1 / ds, y1 / ds, y0 / ds]
        item = self._current_view_item
        if item is not None and item.getViewBox() is self.vb:
            # Block A9 §32: the outline already drawn is MOVED, not removed
            # and rebuilt (that cost ~3 ms on every wheel notch in Step1)
            item.setData(xs, ys)
            self._current_view_full = (y0, y1, x0, x1)
            return
        self.clear_current_view_rect()
        item = pg.PlotDataItem(
            xs, ys, pen=pg.mkPen("#19e0e0", width=2, style=Qt.DashLine))
        item.setZValue(50)            # above ROI/patch artists
        item.setAcceptedMouseButtons(Qt.NoButton)   # never grabs ROI-edit clicks
        self.vb.addItem(item)
        self._current_view_item = item
        self._current_view_full = (y0, y1, x0, x1)

    def clear_current_view_rect(self):
        if self._current_view_item is not None:
            try:
                self.vb.removeItem(self._current_view_item)
            except Exception:
                pass
            self._current_view_item = None
        self._current_view_full = None

    def current_view_rect(self):
        """Return the stored current-view rect (y0,y1,x0,x1) full-image px, or None."""
        return self._current_view_full

    def set_rois_and_patches(self, rois, patches, full_wsi_mode=False):
        """Replace ROI/patch model and redraw using the Step0 patch machinery."""
        self.full_wsi_mode = bool(full_wsi_mode)
        for arts in self._roi_artists:
            for a in arts:
                self.vb.removeItem(a)
        self._roi_artists.clear()

        self._rois = []
        for idx, src in enumerate(rois or []):
            roi = dict(src or {})
            roi["patch_indices"] = []
            roi.setdefault("color", ROI_COLORS[idx % len(ROI_COLORS)])
            self._rois.append(roi)

            pts = roi.get("polygon_display") or []
            if not pts and roi.get("polygon_fullres"):
                pts = [
                    (int(x) / float(self.ds), int(y) / float(self.ds))
                    for x, y in roi.get("polygon_fullres") or []
                ]
                roi["polygon_display"] = pts
            if pts:
                pts_c = list(pts) + [pts[0]]
                color = roi.get("color", ROI_COLORS[idx % len(ROI_COLORS)])
                poly_item = pg.PlotDataItem(
                    [p[0] for p in pts_c], [p[1] for p in pts_c],
                    pen=pg.mkPen(color, width=2),
                    fillLevel=0,
                    brush=pg.mkBrush(color + "33"),
                )
                cx = np.mean([p[0] for p in pts])
                cy = np.mean([p[1] for p in pts])
                lbl_item = pg.TextItem(
                    roi.get("name", f"ROI_{idx + 1}"),
                    color=color,
                    anchor=(0.5, 0.5),
                )
                lbl_item.setPos(cx, cy)
                self.vb.addItem(poly_item)
                self.vb.addItem(lbl_item)
                self._roi_artists.append([poly_item, lbl_item])

        self._patches = []
        for patch in patches or []:
            y0, y1, x0, x1 = [int(v) for v in patch]
            cy = ((y0 + y1) / 2.0) / float(self.ds)
            cx = ((x0 + x1) / 2.0) / float(self.ds)
            roi_idx = None
            if self._rois and not self.full_wsi_mode:
                roi_idx = self._find_roi_for_patch(cy, cx)
            # A patch from the model keeps its identity; a bare rectangle
            # (a caller that predates stable ids) gets one here.
            pid = patch_id(patch)
            if pid is None:
                entry = self._new_patch_entry((y0, y1, x0, x1), roi_idx)
            else:
                self._patch_id_high = max(self._patch_id_high, int(pid))
                entry = {"roi_idx": roi_idx, "coords": (y0, y1, x0, x1), "id": int(pid),
                         "name": getattr(patch, "name", "") or default_patch_name(pid)}
            self._patches.append(entry)
        for i, patch in enumerate(self._patches):
            ri = patch.get("roi_idx")
            if ri is not None and 0 <= ri < len(self._rois):
                self._rois[ri].setdefault("patch_indices", []).append(i)

        if self._selected_patch_idx >= len(self._patches):
            self._selected_patch_idx = len(self._patches) - 1
        self._rebuild_patch_artists()
        self._update_info()

    def select_patch(self, patch_idx):
        """Enter the adjust state on `patch_idx` -- or leave it, with -1."""
        if -1 <= patch_idx < len(self._patches):
            self._select_patch_artist(patch_idx)

    def is_adjusting_patch(self):
        """True while a patch is selected, i.e. while the thumbnail is an
        editor for that rectangle and neither a drawing surface nor a map."""
        return self._selected_patch_idx >= 0

    # ── Event filter ─────────────────────────────────────────────────

    # ── the middle-drag pan ───────────────────────────────────────────
    #
    # Three short handlers rather than one, so that "a press starts it, each
    # move pans once, the release ends it" is a property of the code and not
    # of a state machine that has to be read to be believed.

    #: A press this soon after the open gesture's own, at (almost) the same
    #: place, is its replay, not a new gesture.
    MID_PAN_REPLAY_S = 0.05
    MID_PAN_REPLAY_PX = 3.0

    def _mid_pan_is_replay(self, event):
        t0 = getattr(self, "_mid_pan_t0", None)
        start = getattr(self, "_mid_pan_press_scene", None)
        if t0 is None or start is None or time.monotonic() - t0 > self.MID_PAN_REPLAY_S:
            return False
        pos = self._mid_pan_scene_pos(event)
        try:
            return abs(pos.x() - start.x()) <= self.MID_PAN_REPLAY_PX \
                and abs(pos.y() - start.y()) <= self.MID_PAN_REPLAY_PX
        except AttributeError:
            return False

    def _middle_pan_press(self, event):
        """Open the gesture. From here until the release this viewport owns
        the pointer, and no other branch of the filter runs for it.

        The gesture is OPEN from the moment this anchor is recorded, and
        from nothing else. `_mid_pan_last` is set BEFORE the grab is
        attempted and is not conditional on it, so a press whose grab is
        refused -- the offscreen platform says so out loud, and a
        real X server can refuse or transfer one at any moment -- still
        starts a drag that the moves and the release complete. That
        ordering is the whole fix for "the middle button only pans after I
        left-click first": the gesture now depends on this viewport's own
        press, not on a process-wide singleton some popup owns.

        `grabMouse()` is then an ENHANCEMENT, taken best-effort: it routes
        moves and the release here even after the cursor has left the
        window, which is what a drag that runs off the edge of a small
        thumbnail needs. Failure to take it costs that and nothing else.

        The grabbed widget is REMEMBERED rather than re-derived at release
        time: `gview.viewport()` can be replaced under us (Qt does it when
        a viewport is swapped), and releasing a different widget than the
        one that was grabbed would leave the grab standing forever, which
        is a frozen application. Anything that ends the gesture goes
        through `_middle_pan_cancel`, which releases exactly what it took.
        """
        # A REPLAYED press of the gesture already open (the button is still
        # down; the real X logs show one ~6-8 ms after about a fifth of the
        # presses): kept as it is -- restarting would move the anchor and
        # re-take the grab, and the first step would be applied twice.
        if self._mid_pan_last is not None and self._mid_pan_is_replay(event):
            self._mid_pan_log("dup-press", event)
            try:
                event.accept()
            except (AttributeError, RuntimeError):
                pass
            return True
        # Defensive: a press arriving while a previous gesture is somehow
        # still held must not leak that grab.
        self._middle_pan_cancel("a new press arrived on an open gesture")
        viewport = self._mid_pan_viewport()
        self._mid_pan_last = self._mid_pan_scene_pos(event)
        self._mid_pan_press_scene = self._mid_pan_last
        self._mid_pan_confirmed = False
        self._mid_pan_blank = 0
        self._mid_pan_seq += 1
        self._mid_pan_t0 = time.monotonic()
        if viewport is not None:
            try:
                viewport.grabMouse()
            except RuntimeError:
                viewport = None
            else:
                self._mid_pan_grab = viewport
        self._mid_pan_watch_start()
        self._mid_pan_step_t = None
        self._mid_pan_step_painted = False
        # A new gesture measures its own arrival gaps: carrying the last
        # one's would report the time between two drags as a stall.
        self._mid_pan_prev_arr = None
        self._mid_pan_prev_ts = None
        self._mid_pan_gap_start()
        self._mid_pan_log("press", event, extra=self._mid_pan_arrival(event))
        try:
            event.accept()
        except (AttributeError, RuntimeError):
            pass
        return True

    # ── the diagnostic switch ────────────────────────────────────────
    #
    # Default off, one env var, one line per event, monotonic timestamps.
    # It exists because the failure it is aimed at cannot be reproduced
    # offscreen: the tests below can CONSTRUCT the sequence the desk
    # reported, but only a real X server can say which of the possible
    # causes actually produces it. So the machine that has the bug is the
    # instrument, and this is its readout.

    def _mid_pan_log(self, what, event=None, obj=None, reason=None,
                     extra=None):
        if not _mid_pan_debug_enabled():
            return
        try:
            self._mid_pan_log_line(what, event, obj, reason, extra)
        except Exception as exc:                            # noqa: BLE001
            # A diagnostic that can break the gesture it is diagnosing is
            # worse than no diagnostic.
            try:
                print(f"MIDPAN log-failed what={what} err={exc!r}",
                      file=sys.stderr, flush=True)
            except Exception:                               # noqa: BLE001
                pass

    def _mid_pan_log_line(self, what, event, obj, reason, extra=None):
        now = time.monotonic()
        t0 = self._mid_pan_t0
        since = "n/a" if t0 is None else f"{(now - t0) * 1000.0:.1f}ms"
        app = QtWidgets.QApplication.instance()
        ev_type = ev_btn = ev_buttons = "n/a"
        if event is not None:
            try:
                ev_type = flag_value(event.type())
            except (AttributeError, RuntimeError):
                pass
            try:
                ev_btn = _mid_pan_button_name(event.button())
            except (AttributeError, RuntimeError):
                pass
            try:
                ev_buttons = _mid_pan_button_name(event.buttons())
            except (AttributeError, RuntimeError):
                pass
        try:
            app_buttons = _mid_pan_button_name(
                QtWidgets.QApplication.mouseButtons())
        except Exception:                                   # noqa: BLE001
            app_buttons = "n/a"
        try:
            scene_grab = _mid_pan_widget_name(
                self.gview.scene().mouseGrabberItem())
        except Exception:                                   # noqa: BLE001
            scene_grab = "n/a"
        try:
            focus = _mid_pan_widget_name(app.focusWidget() if app else None)
        except Exception:                                   # noqa: BLE001
            focus = "n/a"
        try:
            active = self.window().isActiveWindow()
        except Exception:                                   # noqa: BLE001
            active = "n/a"
        fields = [
            f"MIDPAN t={now:.6f}",
            f"gid={self._mid_pan_seq}",
            f"panel={_mid_pan_widget_name(self)}",
            f"what={what}",
            f"obj={_mid_pan_widget_name(obj) if obj is not None else 'viewport'}",
            f"type={ev_type}",
            f"button={ev_btn}",
            f"buttons={ev_buttons}",
            f"app_buttons={app_buttons}",
            f"grabber={_mid_pan_widget_name(QtWidgets.QWidget.mouseGrabber())}",
            f"scene_grab={scene_grab}",
            f"focus={focus}",
            f"active={active}",
            f"last={'set' if self._mid_pan_last is not None else 'None'}",
            f"grab={_mid_pan_widget_name(self._mid_pan_grab)}",
            f"confirmed={self._mid_pan_confirmed}",
            f"blank={self._mid_pan_blank}",
            f"watch={self._mid_pan_watch is not None}",
            f"sel_patch={getattr(self, '_selected_patch_idx', 'n/a')}",
            f"patch_drag={getattr(self, '_patch_drag', None) is not None}",
            f"drag_start={getattr(self, '_drag_start', None)!r}",
            f"swallow={getattr(self, '_adjust_swallow', 'n/a')}",
            f"since_press={since}",
        ]
        # The measured fields come last and only when the call site measured
        # something, so the field set of an ordinary event line is the one
        # the previous runs produced and a reader (or a test) can still
        # index it by name.
        for key, value in (extra or {}).items():
            fields.append(f"{key}={value}")
        if reason is not None:
            fields.append(f"closed_by={reason}")
        _mid_pan_log_sink(" ".join(str(f) for f in fields))

    def _mid_pan_viewport(self):
        """The viewport widget the gesture is owned at, or None once the
        graphics view has been destroyed."""
        gview = getattr(self, "gview", None)
        if gview is None:
            return None
        try:
            return gview.viewport()
        except RuntimeError:
            return None

    def _middle_pan_holding(self):
        """True while a middle press taken at THIS viewport is still open.

        One fact, and it is this panel's own: a press was seen here and
        neither a release nor a cancellation has closed it. What may then
        end it is weighed in `_middle_pan_move` -- a release, a positively
        contradicting button state, or a sustained absence of one -- and
        never a single missing flag on a single move.

        `QWidget.mouseGrabber()` is deliberately NOT consulted. It used to
        be the second half of this test, and it is the wrong kind of fact
        to hang a gesture on: a process-wide singleton, describing the
        application rather than the event in hand, that this panel neither
        owns nor can keep. Any other widget calling `grabMouse()` replaces
        it -- Qt releases the previous grabber first -- and a platform grab
        can be refused or transferred, which the offscreen plugin says out
        loud every time it records one it could not take. In each of those
        cases the middle moves still ARRIVE here, with the middle button
        still down, and the gate threw them away from the very first one,
        so the drag did nothing at all. Discarding an event this widget
        legitimately received, because of a global that says nothing about
        that event, is never right; a move that is not ours does not reach
        us in the first place.

        (Qt's own popups are NOT among the thieves, measured rather than
        assumed: a menu or a combo box opened over a standing grab takes
        it and gives it back to the same widget on the way out. What is
        left is enough -- the gate is unsound whether or not any one
        caller trips it.)

        The grab is still TAKEN at the press -- see `_middle_pan_press` --
        because it is what keeps the drag alive once the cursor leaves the
        window. It is an enhancement, and enhancements are not
        preconditions.
        """
        return self._mid_pan_last is not None

    def _mid_pan_watch_start(self):
        """Watch the whole application for this gesture's release.

        Installed at the press and removed at the cancel, so outside a
        drag there is no application-wide filter at all. The watcher object
        itself is created once and parented to this panel, which is what
        makes "removed on destroy" true without a single line of teardown:
        Qt drops a destroyed filter by itself.
        """
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        if self._mid_pan_watch is not None:
            return
        watch = getattr(self, "_mid_pan_watch_obj", None)
        if watch is None:
            watch = _MidPanReleaseWatch(self)
            self._mid_pan_watch_obj = watch
        try:
            app.installEventFilter(watch)
        except RuntimeError:                                # noqa: BLE001
            return
        self._mid_pan_watch = watch

    def _mid_pan_watch_stop(self):
        watch, self._mid_pan_watch = self._mid_pan_watch, None
        if watch is None:
            return
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        try:
            app.removeEventFilter(watch)
        except RuntimeError:                                # noqa: BLE001
            pass

    def _mid_pan_gap_start(self):
        """Ask the GUI thread every 5 ms whether it is still there.

        A drag can feel dead or heavy for a reason that has nothing to do
        with the mouse: if the event loop is busy for 200 ms, the pointer's
        events wait 200 ms before any of this code sees them, and every
        timestamp downstream is already late. Nothing in the log so far can
        tell that apart from an event that was never delivered, because
        both look like a missing line.

        A timer is the only instrument that can: it should tick 200 times a
        second, so a silence IS the thread being unavailable, measured from
        the inside. It exists only while a gesture is open and only while
        the switch is on -- a permanent 5 ms timer in a viewer that reads
        slides would be exactly the kind of overhead this diagnostic must
        not leave behind.
        """
        if not _mid_pan_debug_enabled():
            return
        if self._mid_pan_gap_timer is not None:
            return
        try:
            timer = QtCore.QTimer(self)
            timer.setInterval(5)
            timer.timeout.connect(self._mid_pan_gap_tick)
            self._mid_pan_gap_last = time.monotonic()
            timer.start()
        except Exception:                                   # noqa: BLE001
            return
        self._mid_pan_gap_timer = timer

    def _mid_pan_gap_tick(self):
        now = time.monotonic()
        last, self._mid_pan_gap_last = self._mid_pan_gap_last, now
        if last is None:
            return
        gap = (now - last) * 1000.0
        if gap > MID_PAN_LOOP_GAP_MS:
            self._mid_pan_log("loop-gap", extra={
                "gap_ms": f"{gap:.1f}",
                "expected_ms": "5",
            })

    def _mid_pan_gap_stop(self):
        timer, self._mid_pan_gap_timer = self._mid_pan_gap_timer, None
        self._mid_pan_gap_last = None
        if timer is None:
            return
        try:
            timer.stop()
            timer.deleteLater()
        except Exception:                                   # noqa: BLE001
            pass

    def _mid_pan_arrival(self, event):
        """How late this move was, if it was late at all.

        A drag that stutters looks the same in the log whether no input
        was produced or the event took 300 ms to arrive: both are a hole
        in the timeline. The platform stamps every mouse event with the
        time the input reached it, so the two are separable --

          arr_gap   ms since the previous middle move reached this handler
          ts_gap    ms between the platform's stamps on those two events
          late_ms   arr_gap - ts_gap: how much of the hole was delivery

        A large `late_ms` says the event waited AFTER it was stamped --
        behind a busy GUI thread, behind this application's own queue --
        and the heartbeat then says whether this thread was what held it.
        A `late_ms` near zero says only that the hole was NOT there: it
        opened before the event was stamped, or no event was produced at
        all. Which of those it was -- a hand that stopped, a device or
        driver that reported nothing, coalescing upstream of the stamp --
        this cannot distinguish, and the log must not be read as if it
        could. Empty with the switch off, and then costs one environment
        read per event.
        """
        if not _mid_pan_debug_enabled():
            return None
        now = time.monotonic()
        ts = None
        try:
            ts = int(event.timestamp())
        except (AttributeError, RuntimeError, TypeError, ValueError):
            ts = None
        out = {"qt_ts": "n/a" if ts is None else ts}
        prev_arr, prev_ts = self._mid_pan_prev_arr, self._mid_pan_prev_ts
        if prev_arr is not None:
            arr_gap = (now - prev_arr) * 1000.0
            out["arr_gap"] = f"{arr_gap:.1f}"
            if ts is not None and prev_ts is not None:
                ts_gap = float(ts - prev_ts)
                out["ts_gap"] = f"{ts_gap:.1f}"
                out["late_ms"] = f"{arr_gap - ts_gap:.1f}"
        self._mid_pan_prev_arr = now
        self._mid_pan_prev_ts = ts
        return out

    def _mid_pan_log_paint(self):
        """Date the viewport's repaint from the camera step that asked for it.

        Only the FIRST repaint after a step is logged, because that is the
        one the eye is waiting for; the rest of a scene's repaints say
        nothing about whether the picture followed the hand. Bounded to an
        open gesture plus MID_PAN_PAINT_WINDOW_MS after it closes, so
        ordinary browsing costs no more than the environment read that
        every event already pays, even with the switch on.
        """
        if not _mid_pan_debug_enabled():
            return
        open_now = self._mid_pan_last is not None
        closed = self._mid_pan_closed_t
        recent = (closed is not None
                  and (time.monotonic() - closed) * 1000.0
                  <= MID_PAN_PAINT_WINDOW_MS)
        if not (open_now or recent):
            return
        step_t = self._mid_pan_step_t
        if step_t is None or self._mid_pan_step_painted:
            return
        self._mid_pan_step_painted = True
        self._mid_pan_log("paint", extra={
            "after_step_ms": f"{(time.monotonic() - step_t) * 1000.0:.2f}",
            "gesture_open": open_now,
        })

    def _mid_pan_check_viewport(self):
        """End an open gesture whose viewport has been swapped underneath.

        A graphics view can replace its viewport at any time, and a gesture
        anchored to a widget that is no longer the panel's own can never be
        completed by anything the panel will see again. Checked from the
        application watcher rather than on a timer, so it costs nothing
        except while a drag is open.
        """
        if self._mid_pan_last is None:
            return
        held = self._mid_pan_grab
        if held is None:
            return
        current = self._mid_pan_viewport()
        if current is not None and held is not current:
            self._middle_pan_cancel("the viewport was replaced under the drag")

    def _middle_pan_cancel(self, reason=None):
        """End the gesture and give the pointer back, from wherever.

        The one place the grab is released, so there is exactly one answer
        to "who releases it" -- the release event, a lost button, a hidden
        or deactivated or closed window, a dataset reload that replaces the
        viewport, and teardown all come here. Safe to call unconditionally.

        The release is CONDITIONAL on still BEING the grabber, and that is
        measured rather than assumed: `QWidget.releaseMouse()` clears the
        application's one grabber even when called on a widget that is not
        holding it. An unconditional release here would therefore take the
        pointer away from whoever took it from us and leave that widget
        waiting for events it will never get. We give back exactly what we
        still hold, and nothing else.
        """
        was_open = self._mid_pan_last is not None or self._mid_pan_grab is not None
        if was_open and reason is not None:
            self._mid_pan_log("cancel", reason=reason)
        held, self._mid_pan_grab = self._mid_pan_grab, None
        self._mid_pan_last = None
        self._mid_pan_press_scene = None
        self._mid_pan_steps = 0
        self._mid_pan_confirmed = False
        self._mid_pan_blank = 0
        self._mid_pan_watch_stop()
        # The heartbeat goes with the gesture; the paint window outlives it
        # on purpose, so a repaint that lands after the release is still
        # dated from the step that asked for it.
        if was_open:
            self._mid_pan_closed_t = time.monotonic()
        self._mid_pan_gap_stop()
        if held is None:
            return
        try:
            if QtWidgets.QWidget.mouseGrabber() is held:
                held.releaseMouse()
        except RuntimeError:
            pass

    def _middle_pan_move(self, event):
        """Pan by exactly this move's displacement.

        The anchor is kept in SCENE coordinates and both ends of the step
        are mapped into view coordinates HERE, in the same frame, just
        before the translation. That ordering is the whole correctness of
        the gesture: view coordinates are defined by the camera, so an
        anchor stored as a view point silently means something different
        once the camera has moved, and the drag comes out longer than the
        cursor travelled. Measured, storing the view point overshot a 60 px
        drag by a quarter of itself.

        Panning the camera by the negative of the step is what makes the
        picture follow the cursor. The anchor then becomes this point, so
        the next move measures from here: each move translates once, and the
        steps telescope to exactly the whole drag.

        WHICH moves count is the whole of the "I have to hold the button
        for a second before it will drag" report, and the rule this used to
        apply was:

            if not (event.buttons() & Qt.MiddleButton): cancel()

        -- one move without the flag killed the gesture permanently. That
        is exactly one bit of evidence, taken as decisive, and the desk's
        symptom is what a missing bit looks like: press, move at once,
        nothing ever again; press, WAIT, move, and it works. Waiting does
        not enable anything in this code -- there is no timer here -- but
        it does give the platform time to settle the button state it
        reports on the first moves after a press. So the suspicion under
        test is that those first moves arrive with NoButton and the old
        line threw the whole drag away on the first of them.

        The rule now ranks the evidence instead of taking the first bit
        that comes:

          * `buttons()` (or the application's own view of the buttons)
            carries the middle button -> the drag is confirmed and pans.
          * `buttons()` is non-empty but has no middle button -- some OTHER
            button is down and ours is not -- that is a POSITIVE
            contradiction, reported by a platform that is demonstrably
            telling us about buttons. The drag is over.
          * `buttons()` is empty: the platform is telling us nothing at
            all. A press we saw ourselves outranks an absence, so the move
            pans. Only a RUN of such moves, and only after the middle
            button has once been reported down in this same gesture, is
            read as a release we never received.

        A drag that is never confirmed therefore never ends on a move --
        it ends on its release, which `_MidPanReleaseWatch` catches even
        when it lands on another widget entirely. That is what makes it
        safe to stop trusting a single blank move.

        `QApplication.mouseButtons()` is consulted only as a SECOND way to
        confirm, never to contradict. Whether it is more reliable than
        `event.buttons()` on the affected machine is UNVERIFIED here: no
        offscreen test can produce the disagreement, and only the log from
        `BLOCK01_MIDPAN_DEBUG=1` on the real desk can say. Used this way
        it cannot make things worse if it is wrong in the same direction,
        because it can only ever add a reason to keep panning.
        """
        buttons = event.buttons()
        trusted = bool(buttons & Qt.MiddleButton)
        if trusted:
            self._mid_pan_confirmed = True
            self._mid_pan_blank = 0
        elif buttons:
            self._mid_pan_log("move-contradicted", event)
            self._middle_pan_cancel(
                "a move reported other buttons down and not the middle one")
            return True
        else:
            app_buttons = Qt.NoButton
            try:
                app_buttons = QtWidgets.QApplication.mouseButtons()
            except Exception:                               # noqa: BLE001
                pass
            if app_buttons & Qt.MiddleButton:
                self._mid_pan_confirmed = True
                self._mid_pan_blank = 0
            else:
                self._mid_pan_blank += 1
                self._mid_pan_log("move-blank", event)
                if (self._mid_pan_confirmed
                        and self._mid_pan_blank > MID_PAN_BLANK_MOVE_TOLERANCE):
                    self._middle_pan_cancel(
                        "a run of moves carried no buttons after the middle "
                        "button had been reported down")
                    return True
        self._mid_pan_log("move", event, extra=self._mid_pan_arrival(event))
        last_scene = self._mid_pan_last
        now_scene = self._mid_pan_scene_pos(event)
        if (not trusted
                and self._mid_pan_app_middle()
                and self._mid_pan_steps == 1
                and now_scene is not None
                and last_scene is not None
                and self._mid_pan_press_scene is not None
                and now_scene == self._mid_pan_press_scene
                and now_scene != last_scene):
            # The one signature the real desk produced, and nothing
            # wider. MEASURED over 125 gestures and 1313 moves
            # (docs/midpan_real_x_evidence/): 38 moves reported
            # buttons=NoButton, all 38 of them with
            # QApplication.mouseButtons() still reading Middle, and 31 of
            # them exactly undid a camera step -- dx and dy negated to
            # the last bit of a double. In 31 cases out of 31 the undone
            # step was the gesture's FIRST, never a later one. So the
            # position they carried was not merely stale, it was the
            # PRESS position, replayed when `grabMouse()` establishes the
            # pointer grab. This handler pans from absolute positions, so
            # it panned the picture out and straight back, and a quarter
            # of all drags lost their first fraction -- "the middle drag
            # does nothing at first".
            #
            # Every clause below is one of those observations, and there
            # is no clause that is not:
            #
            #   not trusted            the event reported no button
            #   _mid_pan_app_middle    the platform still says middle-down
            #   _mid_pan_steps == 1    it would undo the FIRST step, which
            #                          is where all 31 were seen -- the
            #                          grab-establishment phase, bounded
            #                          by a fact rather than by inventing
            #                          a 4-17 ms window
            #   position == press      the coordinate the grab replays
            #   position != anchor     we are not already sitting there,
            #                          where the move is a no-op anyway
            #
            # So a legitimate return to the press position -- a hand that
            # dragged out and came back, several steps in, on a move the
            # platform failed to label -- is NOT refused: by then this
            # gesture has made more than one step. Nor is a blank move at
            # a real new position, at any point. Refusing either would
            # rebuild the reported complaint from the other side.
            #
            # The button ranking above is untouched: this move has already
            # had its say about whether the drag is still live, including
            # ending it if a run of them says the release was lost.
            self._mid_pan_log("stale-grab-move", event)
            return True
        if last_scene is None or now_scene is None:
            self._mid_pan_last = now_scene
            return True
        try:
            last = self.vb.mapSceneToView(last_scene)
            now = self.vb.mapSceneToView(now_scene)
        except Exception:                                   # noqa: BLE001
            self._mid_pan_last = now_scene
            return True
        dx = now.x() - last.x()
        dy = now.y() - last.y()
        self._mid_pan_last = now_scene
        if dx or dy:
            # Measured only when the switch is on: the camera step's own
            # cost and whether the range it was asked to move actually
            # moved. Together with the paint line that follows it these
            # separate "the code never ran" from "the code ran and the
            # screen did not follow" -- the two the hand cannot tell apart.
            measuring = _mid_pan_debug_enabled()
            step_t0 = time.monotonic() if measuring else None
            before = self.vb.viewRange() if measuring else None
            self.vb._resetTarget()
            self.vb.translateBy(x=-dx, y=-dy)
            # `sigRangeChangedManually` is NOT emitted here. It was, once
            # per move, and nothing listens to it: nothing in this
            # application connects it, and in pyqtgraph only PlotItem
            # forwards it onward -- this panel's plot is a bare ViewBox in
            # a GraphicsLayoutWidget, not a PlotItem. The camera work is
            # `_resetTarget()` + `translateBy()`, which is what actually
            # moves the view and disables the auto-range that would fight
            # it; the signal was only ever an announcement, and it was
            # announced to no one, on the hottest path this panel has.
            if measuring:
                after = self.vb.viewRange()
                self._mid_pan_step_t = time.monotonic()
                self._mid_pan_step_painted = False
                self._mid_pan_log("move-applied", event, extra={
                    "took_ms": f"{(self._mid_pan_step_t - step_t0) * 1000.0:.2f}",
                    "moved": _view_range_moved(before, after),
                    "dx_view": f"{dx:.4f}",
                    "dy_view": f"{dy:.4f}",
                    "range_x": f"({after[0][0]:.2f},{after[0][1]:.2f})",
                    "range_y": f"({after[1][0]:.2f},{after[1][1]:.2f})",
                })
            # A step that translated is a camera the user has moved. The
            # PRESS is not: a middle click that never moved anywhere leaves
            # the panel owning the camera, so a stray click on a
            # half-loaded thumbnail does not cost that slide its one
            # automatic fit.
            self._thumbnail_camera_touched = True
            self._mid_pan_steps += 1
        return True

    def _mid_pan_app_middle(self):
        """Does the application-wide button state still say middle-down?

        Part of the replay's measured signature: all 38 of the run's moves
        that reported no buttons had `QApplication.mouseButtons()` reading
        Middle, the 31 that undid a step among them. Read here only to
        REFUSE a position, never to keep a gesture alive on its own --
        that direction stays where it was, in the ranking above.
        """
        try:
            return bool(QtWidgets.QApplication.mouseButtons() & Qt.MiddleButton)
        except Exception:                                   # noqa: BLE001
            return False

    def _middle_pan_release(self, event):
        """Give the pointer back and forget the anchor.

        The anchor is cleared as well as the grab, so the NEXT gesture
        measures from its own press: an inherited anchor would make the
        first move of the second drag jump by the distance between the two
        drags.
        """
        self._mid_pan_log("release", event)
        self._middle_pan_cancel("the middle button's release at the viewport")
        try:
            event.accept()
        except (AttributeError, RuntimeError):
            pass
        return True

    def hideEvent(self, event):
        """A hidden panel is not holding anything.

        The panel, not only its viewport: the Tissue Navigator popup is
        hidden as a WINDOW, and a window hidden with a grab still standing
        takes the pointer away from the whole application.
        """
        self._middle_pan_cancel("the panel was hidden")
        super().hideEvent(event)

    def closeEvent(self, event):
        self._middle_pan_cancel("the panel was closed")
        self.dispose()
        super().closeEvent(event)

    def dispose(self):
        """This panel is going away: accept nothing more.

        NOT the same as being hidden. A popup that is collapsed to its bar or
        minimised is still showing the current dataset and must take its
        results; a panel that has been closed must take none, and the read it
        started must still be allowed to finish on its own thread.
        """
        if self._disposed:
            return
        self._disposed = True
        self._ov_gen = getattr(self, "_ov_gen", 0) + 1
        dataset_trace.note("panel.disposed", panel=dataset_trace.ident(self),
                           token=self._dataset_token)

    def _mid_pan_scene_pos(self, event):
        """`event`'s position in SCENE coordinates.

        The scene is the frame the gesture is anchored in because it does
        not move when the camera does -- which is exactly what a pan makes
        happen between one move and the next.
        """
        try:
            return self.gview.mapToScene(event.pos())
        except Exception:                                   # noqa: BLE001
            return None

    def eventFilter(self, obj, event):
        if obj is not self._mid_pan_viewport():
            return super().eventFilter(obj, event)

        t = event.type()

        # A held middle drag must not survive the viewport going away from
        # under it: an application that keeps a mouse grab on a hidden or
        # closed widget answers no further input at all. Checked before
        # every other branch, and NOT consumed -- these are the viewport's
        # own events and it still has to process them.
        #
        # `FocusOut` is deliberately NOT one of them. Which widget holds the
        # keyboard is not a fact about the pointer, and cancelling a live
        # middle drag on a focus change is the same mistake the grabber gate
        # was: it ends a gesture the user is still making, for a reason that
        # has nothing to do with the gesture. A window going away or going
        # inactive is different -- there the pointer really is gone.
        if t in (QtCore.QEvent.Hide, QtCore.QEvent.Close,
                 QtCore.QEvent.WindowDeactivate):
            self._middle_pan_cancel(
                "the viewport was hidden, closed or deactivated")

        # ── Key press (ROI mode) ──────────────────────────────────────
        if t == QtCore.QEvent.KeyPress and self._mode == 'roi':
            key = event.key()
            if key == Qt.Key_Z:
                self._undo_vertex(); return True
            elif key == Qt.Key_D:
                self._delete_last_roi(); return True
            elif key in (Qt.Key_Return, Qt.Key_Enter):
                self._finish_roi(); return True

        # A patch under adjustment is deleted by Delete, in EVERY mode, and
        # through the very same removal path the toolbar's Del button uses.
        if t == QtCore.QEvent.KeyPress and self._selected_patch_idx >= 0:
            if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                self._remove_patch(self._selected_patch_idx)
                return True

        if t == QtCore.QEvent.KeyPress and self._mode == 'patch':
            key = event.key()
            if key in (Qt.Key_Delete, Qt.Key_Backspace, Qt.Key_D):
                idx = self._selected_patch_idx
                if idx < 0:
                    idx = len(self._patches) - 1
                self._remove_patch(idx)
                return True

        # ── Scroll zoom ───────────────────────────────────────────────
        if t == QtCore.QEvent.Wheel:
            delta  = event.angleDelta().y()
            factor = 1.15 ** (delta / 120.0)
            sp = self.gview.mapToScene(event.position().toPoint())
            ip = self.vb.mapSceneToView(sp)     # overview pixels (see _ov_pos)
            cx, cy = ip.x(), ip.y()
            vr = self.vb.viewRange()
            self.vb.disableAutoRange()
            self.vb.setRange(
                xRange=[cx + (vr[0][0]-cx)/factor, cx + (vr[0][1]-cx)/factor],
                yRange=[cy + (vr[1][0]-cy)/factor, cy + (vr[1][1]-cy)/factor],
                padding=0,
            )
            # The camera is the user's from the first turn of the wheel that
            # actually MOVED it. Compared against the range this branch
            # started from, not assumed from the event: a wheel with no
            # delta, or one an aspect-locked box clamps to where it already
            # was, changed nothing and is not a claim on the camera.
            if _view_range_moved(vr, self.vb.viewRange()):
                self._thumbnail_camera_touched = True
            return True

        # ── The middle button pans, in every mode ─────────────────────
        #
        # ONE handler, above every mode branch and above the adjust state,
        # in the ONE class both thumbnails are instances of -- the page's
        # own and the Tissue Navigator popup's. The thumbnail is a map you
        # have to be able to move under a zoom, and the left button is
        # spoken for everywhere: it draws rectangles in patch mode, adds
        # vertices in ROI mode, navigates with no tool out, and edits the
        # selected rectangle in the adjust state. The middle button is the
        # one gesture that means the same thing in all four, so it is the
        # one that pans.
        #
        # It is owned HERE, at the viewport, and not one layer down in
        # `ViewBox.mouseDragEvent`, because this is where the events
        # measurably are. A four-move middle drag delivered to the window in
        # the real hierarchy reaches this viewport as press=1 move=4
        # release=1, while pyqtgraph's scene built a drag event for only two
        # of those four moves -- and on the user's machine, for the popup,
        # none. The press opening the gesture is what makes this reliable:
        # the moves and the release that arrive HERE are the gesture, and no
        # global state gets a vote on whether they count. A grab is taken as
        # well, so that a drag which runs off the edge of the thumbnail keeps
        # coming here -- but it is an enhancement, not a precondition.
        #
        # Consumed rather than passed on: every branch below is then reached
        # only with the middle button up, so none of them has to know this
        # gesture exists, and `_adjust_swallow` is left alone -- it belongs
        # to the press that ENDS an adjustment, and no middle press is that.
        # A middle DOUBLE-CLICK is a press too (measured on the real X server,
        # docs/midpan_real_x_evidence/2026-10-20): a press within Qt's
        # double-click interval of the last one is delivered ONLY as
        # MouseButtonDblClick -- the Press itself is swallowed -- so a quick
        # retry after a drag that felt dead never opened its gesture.
        if t in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonDblClick) \
                and event.button() == Qt.MiddleButton:
            if t == QtCore.QEvent.MouseButtonDblClick:
                self._mid_pan_log("dblclick", event)
            return self._middle_pan_press(event)
        if t == QtCore.QEvent.MouseMove and self._middle_pan_holding():
            # A move that reached this viewport with our own press still
            # open IS this gesture's move. `_middle_pan_move` decides on the
            # one thing that can still contradict that -- the middle button
            # no longer being down -- and on nothing else.
            return self._middle_pan_move(event)
        if t == QtCore.QEvent.MouseButtonRelease \
                and event.button() == Qt.MiddleButton:
            return self._middle_pan_release(event)

        # ── diagnostics, below the gesture and above everything else ──
        #
        # Neither branch changes what the viewport does with the event;
        # both are silent unless BLOCK01_MIDPAN_DEBUG is on.
        #
        # `stray-move` is the ONE signature the log could not previously
        # produce: a move arriving with the middle button down while no
        # gesture is open means the PRESS never got here -- taken by a
        # window manager's click-to-focus grab, delivered to another
        # window, or swallowed on the way. Without this line that case is
        # indistinguishable from the user not having pressed anything.
        if (t == QtCore.QEvent.MouseMove
                and not self._middle_pan_holding()
                and _mid_pan_debug_enabled()):
            try:
                stray = bool(event.buttons() & Qt.MiddleButton)
            except (AttributeError, RuntimeError):
                stray = False
            if stray:
                self._mid_pan_log("stray-move", event)
        if t == QtCore.QEvent.Paint:
            self._mid_pan_log_paint()

        # ── Mouse press ───────────────────────────────────────────────
        # `if`, not `elif`: the wheel branch above returns unconditionally,
        # and the middle-button handler sits between the two.
        if t == QtCore.QEvent.MouseButtonPress:
            sp = self.gview.mapToScene(event.pos())
            r, c = self._ov_pos(sp)
            fr, fc = self._ov_pos_f(sp)

            # ── The adjust state owns the mouse ───────────────────────
            # While a patch is selected the thumbnail is that patch's editor.
            # A press on it (or on a grip) edits it; a press anywhere else
            # ends the adjustment and does nothing whatsoever -- it does not
            # also navigate, and it does not also start a rectangle. The mode
            # buttons get their say back on the NEXT click.
            if self._selected_patch_idx >= 0:
                hit = self._selected_patch_hit_test(fr, fc)
                if hit is not None:
                    self._begin_patch_drag(hit[0], hit[1], fr, fc, event.pos())
                    return True
                self._select_patch_artist(-1)
                self._adjust_swallow = True
                self._nav_press = None
                self._drag_start = None
                return True

            # ── Entering the adjust state ─────────────────────────────
            # The border and the label are the patch's own furniture, so a
            # click there is about the patch whatever tool is out. Its
            # INTERIOR is still tissue: a click there draws or navigates.
            if event.button() == Qt.LeftButton:
                idx = self._patch_edge_hit_test(fr, fc)
                if idx is not None:
                    self._select_patch_artist(idx)
                    self._begin_patch_drag(idx, None, fr, fc, event.pos())
                    return True

            if self._mode is None:
                # Navigate: a left press that is released where it began
                # (< 3 px) is a click, and the release navigates. A left
                # drag does nothing (no left-drag pan, by request); the
                # middle button pans as in the other modes.
                if event.button() == Qt.LeftButton:
                    self._nav_press = (event.pos(), r, c)
                    self._nav_moved = False
                return True

            if self._mode == 'roi':
                if event.button() == Qt.LeftButton and (
                        event.modifiers() & Qt.ControlModifier
                        or (not self._cur_pts
                            and self._find_roi_for_patch(r, c) is not None)):
                    # Inside an ROI that already exists there is nothing to
                    # draw, so a click there is "take me there" (also always
                    # with Ctrl). While a polygon is being drawn, clicks add
                    # vertices wherever they land.
                    self._emit_navigate(r, c)
                    return True
                if not self._roi_create_allowed:
                    return True
                if event.button() == Qt.LeftButton:
                    self._cur_pts.append((c, r))
                    self._redraw_cur_polygon()
                    return True
                elif event.button() == Qt.RightButton:
                    if len(self._cur_pts) >= 3:
                        self._finish_roi()
                    return True

            else:  # patch mode
                if event.button() == Qt.LeftButton:
                    self._drag_start = (r, c)
                    return True
                elif event.button() == Qt.RightButton:
                    self._right_press_pos = event.pos()
                    return True

        # ── Mouse move ────────────────────────────────────────────────
        elif t == QtCore.QEvent.MouseMove:
            if self._adjust_swallow:
                return True
            sp = self.gview.mapToScene(event.pos())
            r, c = self._ov_pos(sp)

            drag = self._patch_drag
            if drag is not None and (event.buttons() & Qt.LeftButton):
                if (event.pos() - drag["press"]).manhattanLength() \
                        >= PATCH_DRAG_SLOP_PX:
                    drag["moved"] = True
                if drag["moved"]:
                    fr, fc = self._ov_pos_f(sp)
                    self._preview_patch_geometry(
                        drag["idx"],
                        self._patch_geometry_for_drag(drag, fr, fc))
                return True

            if self._mode is None:
                press = getattr(self, "_nav_press", None)
                if press is not None and (event.pos() - press[0]).manhattanLength() >= 3:
                    self._nav_moved = True
                return True

            if self._mode == 'roi':
                if self._cur_pts:
                    self._update_preview_line(r, c)
                return True

            else:  # patch mode
                if (event.buttons() & Qt.LeftButton) and self._drag_start:
                    r0, c0 = self._drag_start
                    rmin, rmax = min(r0,r), max(r0,r)
                    cmin, cmax = min(c0,c), max(c0,c)
                    self._temp.setPos([cmin, rmin])
                    self._temp.setSize([max(1,cmax-cmin), max(1,rmax-rmin)])
                    self._temp.setVisible(True)
                    return True

        # ── Mouse release ─────────────────────────────────────────────
        elif t == QtCore.QEvent.MouseButtonRelease:
            if self._adjust_swallow:
                # The press that ended the adjustment ate the whole gesture.
                self._adjust_swallow = False
                return True
            if event.button() == Qt.LeftButton and self._patch_drag is not None:
                drag = self._patch_drag
                self._patch_drag = None
                # The gesture commits on release, once: a patch that is
                # dragged through ten mouse-moves is still one edit.
                if drag["moved"]:
                    sp = self.gview.mapToScene(event.pos())
                    fr, fc = self._ov_pos_f(sp)
                    self._commit_patch_geometry(
                        drag["idx"],
                        self._patch_geometry_for_drag(drag, fr, fc),
                        revert_to=drag["coords"])
                return True

            if self._mode is None:
                if event.button() == Qt.LeftButton:
                    press = getattr(self, "_nav_press", None)
                    self._nav_press = None
                    if press is not None and not getattr(self, "_nav_moved", False):
                        # A click on bare tissue means "take me there".
                        self._emit_navigate(press[1], press[2])
                return True

            if self._mode == 'roi':
                return True

            else:  # patch mode
                if event.button() == Qt.LeftButton:
                    self._temp.setVisible(False)
                    if self._drag_start is None:
                        return True
                    sp = self.gview.mapToScene(event.pos())
                    r, c = self._ov_pos(sp)
                    r0, c0 = self._drag_start
                    self._drag_start = None

                    rmin = max(0, min(r0, r))
                    rmax = min(getattr(self,'ov_h',1), max(r0, r))
                    cmin = max(0, min(c0, c))
                    cmax = min(getattr(self,'ov_w',1), max(c0, c))
                    if abs(r - r0) < 3 and abs(c - c0) < 3:
                        # A click, not a drag: navigate to the clicked spot.
                        self._emit_navigate(r, c)
                        return True
                    if (rmax-rmin) < 3 or (cmax-cmin) < 3:
                        return True

                    # Centre of the patch in overview coords
                    cr = (rmin + rmax) // 2
                    cc = (cmin + cmax) // 2

                    # ROI constraint check
                    if self._rois and not getattr(self, "full_wsi_mode", False):
                        roi_idx = self._find_roi_for_patch(cr, cc)
                        if roi_idx is None:
                            self._show_notice("⚠ Patch centre must be inside exactly one ROI")
                            return True
                    else:
                        roi_idx = None

                    fy0 = int(rmin * self.ds)
                    fy1 = int(min(self.full_h, rmax * self.ds))
                    fx0 = int(cmin * self.ds)
                    fx1 = int(min(self.full_w, cmax * self.ds))
                    self._add_patch(
                        fy0, fy1, fx0, fx1,
                        rmin, rmax, cmin, cmax,
                        roi_idx,
                    )
                    return True

                elif event.button() == Qt.RightButton:
                    if self._right_press_pos is not None:
                        dp = event.pos() - self._right_press_pos
                        if abs(dp.x()) < 6 and abs(dp.y()) < 6:
                            self._remove_last_patch()
                    self._right_press_pos = None
                    return True

        return False


# ══════════════════════════════════════════════════════════════════════
#  Result Grid Panel
# ══════════════════════════════════════════════════════════════════════
