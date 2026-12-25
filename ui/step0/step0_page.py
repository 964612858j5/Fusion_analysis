"""
block01/ui/step0/step0_page.py — Step0Page (main Step 0 QWidget).
"""

import os
import copy
import gc
import math
import json
import time
import traceback
import weakref
from datetime import datetime
import multiprocessing as mp
from collections import OrderedDict
from functools import partial
from queue import Empty

import numpy as np
import zarr

from ...qt import QtWidgets, QtCore, QtGui, thread_finished, is_checked
from ...qt.QtCore import Qt, QTimer, QThread, Signal
from ...qt.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QGroupBox, QSlider,
    QInputDialog, QMessageBox, QFileDialog,
    QComboBox, QFrame, QProgressBar, QSizePolicy,
    QRadioButton, QButtonGroup, QSplitter, QStackedWidget,
)
import pyqtgraph as pg

from ...config import (
    OME_TIFF_FILE, OUTPUT_DIR, CHANNEL_NAME_MAP,
    INITIAL_GROUPS, NUCLEUS_CONFIG, PHASE1_DIAMETERS,
    DEFAULT_MODEL,
    PREVIEW_DOWNSAMPLE, OVERVIEW_DOWNSAMPLE,
    TOPHAT_RADIUS_DEFAULT, TOPHAT_RADIUS_RANGE,
    CUCIM_SIGMA_DEFAULT, CUCIM_SIGMA_RANGE,
    BG_CORR_MAX_TILE, PATCH_COLORS,
)
from ...core.bg_correction import (
    CUCIM_AVAILABLE, CUCIM_IMPORT_ERROR,
    _compute_bg_metrics,
    _load_correction_config,
    stamp_corrected_zarr_provenance,
    corrected_zarr_report,
    resolve_effective_correction_params,
    CHANNEL_PARAM_OVERRIDES_SCHEMA,
    CORRECTED_ZARR_OUTPUT_KIND,
    CREATED_FROM_STEP0_BACKGROUND_CORRECTION,
)
from ...core import product_swap, step0_handoff
from ...core.regions.geometry import roi_group_overlaps
from .. import theme
from ..theme import widgets as theme_widgets
from ...core.io_loader import OMETIFFLoader
from ...core.provenance import write_json_atomic
from ...core.fusion_engine import FusionEngine
from ...workers.geometry_persist_worker import GeometryPersistWorker
from ...workers import preload_scheduler
from ...workers.preload_scheduler import PreloadScheduler
from ...workers.cellpose_worker import PreviewLoaderThread
from .overview_panel import OverviewPanel, TileSelectDialog, FullFusionWorker
from .step0_explore_tab import Step0ExploreTab
from .compare_strip import COMPARE_SOURCES, CompareStrip
from ...core.display_mapping import build_display_lut, seed_display_range
from ...core import display_identity, tissue_compose
from ...core.display_identity import SHARED_TABLE, STEP0_TABLE
from .config_panel import ConfigPanel
from .result_grid import ResultGridPanel
from . import window_tables


def _unquoted_path(text):
    """A pasted path without its surrounding quotes: Windows' "Copy as path"
    (and a shell copy of a path with spaces) wraps it in "..." or '...',
    which no file is named. Only ONE matching pair around the whole text is
    removed; quotes inside a path are kept."""
    t = (text or "").strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        t = t[1:-1]
    return t


def _unquote_field(edit):
    """Write the unquoted path back into the field, so every reader of the
    field (Load, Browse, the Output dir users elsewhere) sees the same path."""
    t = _unquoted_path(edit.text())
    if t != edit.text():
        edit.setText(t)
    return t
from .search_ctrl import (
    SearchCtrlPanel, BatchProcessWorker,
    WsiCorrectionWorker, BackgroundPreviewWorker,
    _WsiCorrectionProgressDialog,
    read_corrected_zarr_state,
)
from ...utils.roi_project import (
    create_roi_context,
    create_full_wsi_context,
    mark_roi_step,
    roi_shape_from_bbox,
)
from ...utils import error_hook, workspace_session
from ...utils import run_store
# Step0 keeps the shared ChannelWorkbench as an internal lifecycle/config owner.
# Its Intensity inspector is exposed from Background Correction; the former
# user-facing Channel Remap tab is gone. GUI-only -- these are the same UI-local
# schema/widget modules Step1.5 and Step3 use; no promotion / resolver /
# Step2-runtime import is introduced here.
from ...utils import dataset_trace
from ...utils import perf_trace
from ...utils import tissue_log
from ..step_frame import FRAME_TAB_QSS, StepFrame, StepFrameMetrics, free_tab_bar
from ..widgets.channel_workbench import (
    ChannelWorkbench,
    _PALETTE as CHANNEL_PALETTE,
    _hex_to_rgb01 as _channel_hex_to_rgb01,
)
from ..widgets.tissue_navigator_popup import TissueNavigatorPopup
from ..widgets.channel_dock import template as channel_template
from ..block01_display import (
    Block01DisplayServices, STEP0 as _CTX_STEP0, _to_hex as _color_hex,
)
from .roi_context_model import RoiContextModel, patch_color, patch_name


def _write_bytes_atomic(path, data):
    """`data` to `path` through a temporary file, fsync and one rename (the
    kept correction settings put back exactly as they were)."""
    folder = os.path.dirname(os.path.abspath(path)) or "."
    tmp = os.path.join(folder, f".{os.path.basename(path)}.restore.tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def patch_button_qss(color):
    """The patch selector button's look, in the patch's own colour.

    ONE definition for Step0's and Step1's patch buttons (user ruling,
    2026-09-24: Step1's buttons were grey until a patch had been preloaded,
    which the whole-slide viewer never does). Load state is the label's
    glyph, not the colour.
    """
    # the patch's colour is data and stays; hover follows the active theme.
    from ..theme import widgets as _tw
    hover = _tw.t()["hover"]
    return (f"QPushButton{{color:{color};border:1px solid {color};"
            f"border-radius:3px;font-size:10px;font-weight:bold;background:transparent;}}"
            f"QPushButton:hover{{background:{hover};}}"
            f"QPushButton:checked{{background:{color};color:#111;}}"
            f"QPushButton:checked:hover{{background:{color};}}")
from ...utils.channel_remap_config import (
    save_channel_remap_config,
    load_channel_remap_config,
    normalize_channel_remap_params,
    default_channel_remap_params,
    channel_remap_config_hash,
    CREATED_FROM_STEP0_CONDITIONING,
)
from ...core.channel_remap import compute_qupath_auto_minmax
# v14.5b: source-aware preview-config primitives (schema + preview-time identity
# reader). Pure/Qt-free; NOT the Step2 resolver or promotion.
from ...utils.source_identity import (
    REQUESTED_SOURCE_RAW_OME,
    REQUESTED_SOURCE_CORRECTED_ZARR,
    DEFAULT_CAMP_SOURCE_POLICY,
    validate_calibration_source_identity,
)
from ...utils.calibration_source import (
    resolve_channel_calibration,
    source_mixture_mode_from_identities,
    open_corrected_channel_array,
    SourceAwareIdentityError,
)

# (#6) Channel Conditioning keeps marker channels + DAPI only. Mask / fusion
# product channels are non-conditioning and excluded structurally — by known
# non-marker keyword in the channel name, NOT by a hardcoded marker whitelist —
# so any present/future product layer is dropped while every real marker stays.
_NON_MARKER_CHANNEL_KEYWORDS = ("mask", "fusion")

# (v15) The DAPI/nucleus overlay is the page's REFERENCE layer: a marker on
# its own is a field of dots with nothing to place them against, so every
# newly loaded dataset comes up with DAPI on, in both views, and it stays on
# while the user moves from marker to marker. Turning it OFF is a decision
# the user makes, and it then persists for that dataset -- until another
# dataset is loaded, which starts again from this default.
#
# One constant so the row checkbox that OWNS this state, its two mirrors and
# the dataset reload can never disagree about where it starts.
DAPI_LAYER_DEFAULT_ON = True


def _array_fingerprint(arr):
    """Shape/dtype plus a few samples -- for the identity log only."""
    return dataset_trace.fingerprint(arr)


def _is_non_marker_channel(name):
    """True if a channel name denotes a non-conditioning product (mask/fusion)."""
    low = str(name).lower()
    return any(kw in low for kw in _NON_MARKER_CHANNEL_KEYWORDS)


# `COMPARE_SOURCES` is imported from `compare_strip`, which is where the
# three panels are built: one tuple, so "the middle panel" and "the TopHat
# button" cannot come to mean different things.
# Which of the three compare results the full image shows. Ordered to match
# the compare panels left to right.
FULL_IMAGE_SOURCES = ("original", "tophat", "cucim")
# Viewport size, in level-0 pixels, for a Tissue Preview jump made before the
# full image has reported a viewport of its own.
FULL_IMAGE_JUMP_DEFAULT_SIZE = 2048
# A viewport at least this fraction of the slide in either dimension counts as
# "the whole slide": a jump from it zooms in to the default size instead of
# keeping a size that would make the jump invisible.
FULL_IMAGE_JUMP_WHOLE_SLIDE_FRACTION = 0.9
FULL_IMAGE_METHOD = {"original": None, "tophat": "tophat", "cucim": "cucim"}
# Labels for the full image's own method switch. Separate from
# `compare_strip.COMPARE_TITLES`: those name three PANELS, these name
# three previews.
FULL_IMAGE_SOURCE_LABELS = {"original": "Original", "tophat": "TopHat",
                            "cucim": "cuCIM"}
FULL_IMAGE_SOURCE_TIPS = {
    "original": "Show the raw channel.",
    "tophat": "Preview a top-hat correction of the current viewport with "
              "this channel's radius. Nothing is written and nothing is "
              "marked computed.",
    "cucim": "Preview a cuCIM correction of the current viewport with this "
             "channel's sigma. Nothing is written and nothing is marked "
             "computed.",
}
# From this pyramid level up, the on-the-fly correction is computed on
# box-downsampled pixels with a level-scaled radius/sigma, which is NOT the
# level-0 correction Save writes. The user is told so rather than left to
# infer it from a preview that looks subtly different after a zoom.
FULL_IMAGE_COARSE_LEVEL = 2
# THE PATCH SELECTOR IS STEP1'S (user ruling, 2026-09-23): a `Patch ▾` menu
# that lists every patch, and at most seven inline buttons beside it. The
# numbers are Step1's (`main_window.STEP1_*`, which this module cannot
# import); a test holds the two to the same values.
PATCH_INLINE_BUTTONS = 7
PATCH_BTN_W = 42
PATCH_BTN_H = 22
PATCH_BTN_SPACING = 4


def patch_menu_width():
    """As wide as a full inline strip: seven buttons and their gaps."""
    n = PATCH_INLINE_BUTTONS
    return n * PATCH_BTN_W + (n - 1) * PATCH_BTN_SPACING


# The space between the Per-Channel Decision row's groups -- parameters,
# method, Apply, status -- so the compact row still reads as four things.
DECISION_GROUP_GAP = 18


class _FixedWidthStatusLabel(QLabel):
    """A one-line status that keeps ONE width, whatever it says.

    The Per-Channel Decision frame ends right after this line (user ruling,
    2026-09-23), and the line's length changes with the channel's name. So
    its width is fixed to the longest `Saved: …` line the slide can produce
    (`Step0Page._fit_decision_status_width`); anything longer is elided, and
    the whole message stays in the tooltip.
    """

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setText(text)

    def setText(self, text):
        self._full_text = str(text or "")
        self.setToolTip(self._full_text)
        self._show_elided()

    def full_text(self):
        return self._full_text

    def text(self):
        # The message, not the elided rendering of it: readers ask what the
        # line SAYS.
        return self._full_text

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._show_elided()

    def _show_elided(self):
        width = self.width() if self.testAttribute(Qt.WA_Resized) else self.minimumWidth()
        shown = self.fontMetrics().elidedText(
            self._full_text, Qt.ElideRight, max(1, width)) if width > 0 else self._full_text
        super().setText(shown)



def _nucleus_channel_of(names):
    """The slide's nucleus channel by its name, or None: DAPI exactly first,
    then a name that starts with DAPI or Hoechst (DAPI_1, DAPI-01, Hoechst
    33342), case aside. What the panel file used to settle for slides whose
    nucleus is not named plainly "DAPI" (codex review 2026-11-03)."""
    names = list(names or ())
    for want in ("dapi",):
        for name in names:
            if str(name).strip().lower() == want:
                return name
    for name in names:
        low = str(name).strip().lower()
        if low.startswith("dapi") or low.startswith("hoechst"):
            return name
    return None

class Step0Page(QWidget):
    step0_complete = Signal(dict)
    # A dataset switch that has been COMMITTED (not a load attempt, not a path
    # edit, not a failed rollback).  Emitted once per committed generation from
    # the tail of `_reload_from_paths`'s commit block, carrying the generation
    # and the normalized identity of the dataset that is now current.  This is
    # deliberately NOT `step0_complete`: "the dataset changed" and "Step0 Save
    # published a handoff" are different events with different consumers.
    dataset_committed = Signal(dict)
    #: Block DV-D: the current data version was deleted and no other was
    #: loaded -- the window goes back to its initial, empty state.
    # A geometry-only update of the ALREADY published handoff: ROI/patch edits
    # made anywhere (this page, the navigator popup, Step1) have been written
    # through the one Step0 writer and a new manifest has been published.
    geometry_committed = Signal(dict)
    # One channel's display mapping (Min/Max/Gamma) changed.  Narrow on
    # purpose: it names the channel and nothing else, so another step can drop
    # exactly that channel's derived pixels instead of everything it holds.
    display_mapping_changed = Signal(str)
    # The published handoff no longer matches the geometry in memory and a
    # matching new manifest could NOT be published.  Separate from
    # `geometry_committed` (which means the opposite) and from
    # `dataset_committed` (a different slide entirely).
    handoff_invalidated = Signal(dict)
    # A channel's colour changed HERE — the swatch, the Intensity window, the
    # dock. Step1 draws the same channels and holds the same colours, so it
    # follows this rather than keeping a second palette that drifts.
    channel_color_changed = Signal(str, str)

    #: Where each PREVIEW method sits in the Method combos -- the row's and
    #: the bulk box's. FOUR entries, because a preview may prepare both
    #: candidates; the order is `PREVIEW_METHODS`.
    #:
    #: The FINAL decision is a different question with three answers and its
    #: own control (the Per-Channel Decision radios); it is never drawn here.
    _PREVIEW_IDX = {"both": 0, "original": 1, "tophat": 2, "cucim": 3}

    def __init__(self, parent=None, display_services=None):
        super().__init__(parent)
        # The Mac's GPU for background correction: its one-time check (torch
        # import, device start-up) runs on a background thread now, so the
        # first Enter on a parameter does not pay it; until it passes, the
        # CPU answers (docs/v17_step0_mac_gpu_correction_plan.md §3.3).
        from ...core import mps_kernels
        mps_kernels.start_warmup()
        # Block01's shared display layer. Given by the window that owns the
        # process when there is one, and built here only for a page that is
        # standing on its own (the page-level tests, a tool script) -- which
        # is exactly the fallback that keeps "there is one Intensity window
        # and one Tissue Preview per Block01" true rather than aspirational:
        # a page never gets a SECOND one when a host already made it.
        self.display = (display_services if display_services is not None
                        else Block01DisplayServices(self))
        self._owns_display_services = (display_services is None)
        self.loader = None
        self.output_dir = OUTPUT_DIR
        self.ome_path = OME_TIFF_FILE
        self.panel_csv_path = ""
        self.panel_groups = {}
        self.nucleus_channel = NUCLEUS_CONFIG["channel"]
        self.patches = []
        self.rois = []
        self.current_patch_idx = 0
        self.current_channel = None
        # Which compare result the full image shows. The user's choice
        # survives a move to the nucleus channel (shown as Original) and is
        # restored on the way back.
        self._full_image_source = "original"
        # Conditioning preload: bounded, on-demand patch reads, cached by
        # BBOX (see `PreloadScheduler`). Not a per-index cache and not a
        # restart-everything worker -- an added patch must not invalidate the
        # arrays already read for the others.
        self._preload = None
        # v14.2b: single authoritative ROI/context model. Both the Step0 overview
        # and the TissueNavigatorPopup overview are views/editors over this one
        # model; panel _rois/_patches are render caches derived from it.
        self._roi_model = RoiContextModel()
        self._roi_sync_guard = False  # re-entrancy guard for cross-panel render
        # v14.5b: per-channel SourceRequest for Channel Conditioning. Default all
        # channels to raw OME; corrected is opt-in per channel. Visible per-channel
        # selector UI is deferred — this map is the internal/test-hook entry point
        # (see set_channel_source_request). CalibrationSourceIdentity is never read
        # from this map; it is derived from the actual opened pixel source at save.
        self._channel_source_requests = {}
        # Automatic display windows, one per channel, computed from the slide
        # and kept: a redraw must not re-read the overview, and the answer must
        # not change between one redraw and the next.
        self._auto_window_cache = {}
        # Which ROI edits the shared navigator accepts.  "full" is Step0's own
        # policy; Step1 sees the same window under "delete_only".  Held by
        # Block01 (never per-popup) so it survives the popup being created,
        # hidden or reopened, and so a step change updates an already-open one.
        # These two fields are this page's LAST APPLIED copy, for the widgets
        # that enforce it; the policy itself lives in the display services.
        self._navigator_roi_policy = "full"
        self._navigator_patch_editable = True
        # Monotonic token for "which geometry are we talking about".  Bumped
        # once per finished edit that actually differs from what is published,
        # and carried by both geometry signals so a receiver can tell a stale
        # notification from a current one.
        self._geometry_revision = 0
        # Geometry persistence: a finished patch edit is written by a worker,
        # so the page has to be able to say whether what is on disk is the
        # geometry on screen. "saving" is a state a consumer may not read
        # through -- see `geometry_persist_state`.
        self._geometry_persist_worker = None
        self._geometry_persist_state = "idle"
        # The floating Intensity window and the widget it hosts are NOT
        # fields here: both belong to Block01's display services, and this
        # page reads them through the properties below. A page that could
        # assign them could also replace the one window every step shares.
        self._shared_pending = None
        self._remerge_draft_on_accept = None
        self._windows_workspace = None
        # ONE whole-slide low-resolution array per channel, shared by the
        # display seed and the Intensity histogram (`_slide_lowres_array`).
        self._slide_lowres = {}
        # Per-load guard for auto-opening the Tissue Navigator on data load:
        # re-armed at the start of each load, fired once at load-completion.
        self._navigator_auto_opened = False
        self._preview_worker = None
        self._preview_req_id = 0
        self._preview_debounce = QTimer(self)
        self._preview_debounce.setSingleShot(True)
        self._preview_debounce.timeout.connect(self._start_preview_compute)
        self._wsi_worker = None
        self._wsi_dialog = None
        self._channel_rows = {}
        self._channel_order = []
        self._channel_decisions = {}
        self._loaded_config = None
        self._roi_selected_idx = -1
        self._roi_context = None
        self._roi_context_sig = None     # (#1) analysis-region identity for reuse
        # Block A6 W1-W3: Save as in progress; the corrected channels the open
        # workspace already holds {channel: signature} (counted as computed).
        self._save_as_requested = False
        self._workspace_saved_sigs = {}
        self._workspace_handoff_pending = None   # opened workspace's handoff, to announce
        self._project_output_dir = OUTPUT_DIR
        self._analysis_region_mode = "roi"
        self._patch_selected_idx = -1
        self._roi_selected_indices = []
        # Re-entrancy guard for the patch-list <-> thumbnail selection mirror.
        self._patch_sel_guard = False
        self._patch_selected_indices = []
        self._bg_queue = []
        self._bg_queue_idx = 0
        self._bg_n_tophat = 0
        self._bg_n_cucim = 0
        self._bg_n_orig = 0
        self._bg_n_total = 0
        # Dataset generation ("epoch"). Bumped once per COMMITTED dataset switch.
        # Every worker callback is bound to the generation that was current when
        # the worker was created (see _gen_slot), so a worker started for the
        # previous dataset can never write this page's state after the switch.
        self._dataset_gen = 0
        # 预览结果缓存（供toggle复用）和zoom联动防循环flag
        self._last_payload = None
        self._owed_own_redraws = set()     # A9-O1: replayed when Step0 is back
        # ── entering and leaving compare mode ────────────────────────
        #
        # The two modes hand a camera to each other and the trip has to be
        # EXACTLY reversible, because the gesture that makes it is a
        # right-click with the mouse held still: press, look, press again,
        # and the slide must not have moved a pixel -- not "to within a
        # rounding error", not a pixel, which the tests assert by comparing
        # two `grab()`s of the viewer byte for byte.
        #
        # Both panels and image are cameras on the SAME slide now, so the
        # trip is a centre and a scale rather than a rectangle: they are
        # aspect-locked boxes of different shapes, and a rectangle handed
        # between them would be reshaped by one of the two locks and walk
        # the view away a little on every cycle.
        #
        # The full image's camera at the moment compare mode opened, kept
        # as the FALLBACK for a way out that has no panels' camera to adopt
        # (a build that failed, a flip on a page that has never compared).
        # The normal way out takes the panels' camera directly -- see
        # `_exit_compare_mode`.
        self._compare_entry_full_camera = None
        # ...and what the PANELS actually read back once they had really
        # landed on the clicked point. It is the baseline for one question
        # and nothing else: did the user move the camera while comparing?
        #
        # It is not a second camera. It drives no ViewBox, is never applied
        # to anything, and is read in exactly one place
        # (`_returning_full_camera`). It has to be the panels' OWN read-back
        # rather than the `(px, py, scale)` that was asked for, because the
        # three panels solve their own rectangles and `viewPixelSize`
        # answers with whatever device transform the graphics view carries:
        # comparing a requested value with a read-back one would call every
        # entry a movement.
        self._compare_entry_panel_camera = None
        # True while the full image is behind the channel the page is on,
        # because compare mode was up when the row changed. See
        # `_sync_full_image_to_channel`.
        self._full_image_channel_stale = False
        # True once the panels have been opened at least once on this
        # dataset: what the Tissue Preview rectangle needs before it can
        # speak for the panels.
        self._compare_opened = False
        # NO TIMER HERE any more. The Tissue Preview's clock is Block01's
        # (`TissuePreviewCoordinator`), because the picture is not this page's
        # to schedule: Step1 draws its own overlay in the same window. What
        # used to be here was a SINGLE-SHOT 100 ms debounce restarted by every
        # Min/Max/Gamma event, which is why a continuous drag never reached
        # the thumbnail until the hand stopped -- the timer was pushed back
        # before it could fire. See `_queue_tissue_preview`.
        # The compare metrics are COALESCED behind a quiet period: measured
        # on the real slide with the tiles already resident, one
        # `_update_compare_metrics` costs ~110-290 ms, and it used to run
        # inside every row click. Ten quick clicks therefore spent ~1.4 s
        # with the event loop never entered -- the image had switched but
        # the window was frozen. The timer is a child of the page (so Qt,
        # not the garbage collector, owns it) and is restarted by every
        # channel or parameter change; only the last one is measured. See
        # `_schedule_compare_metrics`.
        self._compare_metrics_timer = QTimer(self)
        self._compare_metrics_timer.setSingleShot(True)
        self._compare_metrics_timer.timeout.connect(
            self._on_compare_metrics_quiet)
        # The identity the pending measurement is FOR, or None when nothing
        # is pending. Re-derived and compared at fire time -- see
        # `_compare_metrics_plan_now`.
        self._compare_metrics_plan = None
        # 预览结果缓存：key=(channel, patch_idx) → payload dict
        self._preview_cache: dict = {}
        # 通道颜色：key=channel_name → (R,G,B) float 0-1
        self._channel_colors: dict = {}
        # The channel the floating Intensity window EDITS, when that is not the
        # channel the page displays. Only ever the nucleus/DAPI channel: its row
        # is a REFERENCE selection ("now edit DAPI's mapping"), not a display
        # switch, so `current_channel` -- what the compare panels, the full
        # image and the method combo follow -- stays on the last marker.
        # None = the inspector follows `current_channel` like every other row.
        self._inspector_channel = None
        # THE PREVIEW-METHOD STORE, and nothing else:
        #   key=channel_name -> "both"|"original"|"tophat"|"cucim"
        # It answers "what does this channel PREVIEW / compute with?" and is
        # written by the row's Method combo and the bulk Method box. It is
        # NOT a projection of `_channel_decisions` and nothing derives one
        # from the other: preview=Both with final=Original is a normal state
        # (compare two candidates, publish the raw channel).
        self._channel_methods: dict = {}
        # Channels a frame wants whose read the in-flight cap held back --
        # IN THE ORDER THEY WERE ASKED FOR, and stamped with the dataset they
        # belong to. A bare set was both unordered (so a ten-channel frame
        # started its reads in whatever order the set iterated, not the
        # caller's) and slide-blind (so channels queued for A could be
        # started by an arrival belonging to B).
        self._lowres_queue = []
        self._lowres_queue_token = None
        # What a channel with no preview method of its own previews with --
        # the bulk Method box's current value. `both` at startup.
        self._preview_method_default = "both"
        # Per-channel param overrides: {ch: {"tophat_radius": int, "cucim_sigma": int}}.
        # Absent -> the channel uses the global Method Parameters values. Lets each
        # channel be re-tuned independently (Per-Channel Decision box).
        self._channel_params: dict = {}
        # Guard: True while _update_decision_ui programmatically loads the Decision
        # widgets (so their signals don't fire preview/dirty during a load).
        self._loading_decision: bool = False
        # 批量处理worker
        self._batch_worker: BatchProcessWorker = None
        # 计算完成的通道集合
        self._computed_channels: set = set()
        # What PRODUCED the cached result of a channel: {ch: signature}, with
        # signature = (method, tophat_radius, cucim_sigma, sorted patch bboxes).
        # Process compares the would-be signature against this and skips the
        # channels whose evidence says they are already up to date.
        self._computed_signatures: dict = {}
        # Signature of the run currently in flight per channel; promoted into
        # _computed_signatures as that channel's results land.
        self._pending_signatures: dict = {}
        # 参数是否被修改（提示需要重新Process）
        self._params_dirty: bool = False
        # True once a Process run has completed. Purely informational now
        # (it used to unlock on-demand computing, which no longer exists).
        self._process_completed: bool = False
        # Kept empty: on-demand computing is gone (see the removal note near
        # the batch handlers), but `production_correction_busy` and teardown
        # still read this list unconditionally.
        self._ondemand_worker = None
        self._ondemand_workers: list = []
        self._build_ui()
        self._register_block01_display()

    def _build_ui(self):
        # ── 顶层：垂直布局，不用 ScrollArea，充满窗口 ──────────────────
        # The page is ONE `StepFrame` (block A1b S2), assembled at the end of
        # this method once the load bar and the Per-Channel Decision frame --
        # the two widgets its fixed rows are measured from -- exist.
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ══ Section A — 单行横排 file_bar ══════════════════════════════
        file_bar = QWidget()
        file_bar.setAttribute(Qt.WA_StyledBackground, True)
        theme.role(file_bar, "bar")
        # (the geometry of each control stays its own, inline -- plan §8;
        # the theme gives colours, radii and the hover / pressed feel)
        _field_geometry = ("QLineEdit{font-size:11px;padding:2px 4px;"
                           "border-width:1px;border-style:solid;}")
        _browse_geometry = ("QPushButton{font-size:10px;padding:2px 6px;"
                            "border-width:1px;border-style:solid;}")
        file_bar.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        fb = QHBoxLayout(file_bar)
        fb.setContentsMargins(8, 4, 8, 4)
        fb.setSpacing(6)


        # OME-TIFF
        fb.addWidget(QLabel("OME-TIFF:"))
        self._ome_path_edit = QtWidgets.QLineEdit(OME_TIFF_FILE)
        theme.role(self._ome_path_edit, "field")
        self._ome_path_edit.setStyleSheet(_field_geometry)
        self._ome_path_edit.setMinimumWidth(260)
        fb.addWidget(self._ome_path_edit, stretch=3)
        self._ome_path_edit.editingFinished.connect(lambda: _unquote_field(self._ome_path_edit))
        _btn_ome = QPushButton("Browse")
        _btn_ome.setFixedWidth(58)
        theme.role(_btn_ome, "outline")
        _btn_ome.setStyleSheet(_browse_geometry)
        _btn_ome.clicked.connect(self._browse_ome)
        fb.addWidget(_btn_ome)

        # Output dir
        fb.addWidget(QLabel("Output dir:"))
        self._out_path_edit = QtWidgets.QLineEdit(OUTPUT_DIR)
        theme.role(self._out_path_edit, "field")
        self._out_path_edit.setStyleSheet(_field_geometry)
        self._out_path_edit.setMinimumWidth(180)
        fb.addWidget(self._out_path_edit, stretch=2)
        self._out_path_edit.editingFinished.connect(lambda: _unquote_field(self._out_path_edit))
        _btn_out = QPushButton("Browse")
        _btn_out.setFixedWidth(58)
        theme.role(_btn_out, "outline")
        _btn_out.setStyleSheet(_browse_geometry)
        _btn_out.clicked.connect(self._browse_out_dir)
        fb.addWidget(_btn_out)

        # (No Panel CSV box: removed, user ruling 2026-11-03 -- the panel file
        # was no longer used. The nucleus channel is found from the slide's
        # names and Step1 starts with one "markers" group, as with no file.)

        # Load button + status
        self._btn_load = QPushButton("▶  Load")
        self._btn_load.setFixedWidth(72)
        theme.role(self._btn_load, "primary")
        self._btn_load.setStyleSheet(
            "QPushButton{font-size:11px;font-weight:bold;padding:3px 8px;border:none;}")
        self._btn_load.clicked.connect(self._reload_from_paths)
        fb.addWidget(self._btn_load)
        # Settings reuse (v17L): the window owns what the button does and
        # whether a job is running; Step0 only shows it.
        self._btn_apply_settings = QPushButton("Apply settings…")
        theme.role(self._btn_apply_settings, "outline")
        self._btn_apply_settings.setStyleSheet(
            "QPushButton{font-size:10px;padding:2px 8px;border-width:1px;border-style:solid;}")
        self._btn_apply_settings.setEnabled(False)
        fb.addWidget(self._btn_apply_settings)

        self._load_status = QLabel("No project loaded.")
        theme.role(self._load_status, "caption")
        self._load_status.setStyleSheet("font-size:11px;")
        # NOT SHOWN (user ruling 2026-11-03): the "Loaded: … px | … channels
        # | Workspace: …" line said nothing the user needs and, appearing after
        # Load, squeezed the Output dir box. Kept, hidden, as the text the
        # page still writes.
        self._load_status.setVisible(False)
        fb.addWidget(self._load_status)

        fb.addStretch()
        # v14.2a: toggle the floating Tissue Preview / ROI Navigator popup.
        # ONE name and ONE look in Step0 and Step1 (user ruling,
        # 2026-09-23): `Tissue Navigator`, no icon; Step1 copies this style.
        self._btn_tissue_nav = QPushButton("Tissue Navigator")
        self._btn_tissue_nav.setToolTip(
            "Show/hide the floating Tissue Navigator popup.")
        theme.role(self._btn_tissue_nav, "outline")
        self._btn_tissue_nav.setStyleSheet(
            "QPushButton{font-size:10px;padding:2px 8px;border-width:1px;border-style:solid;}")
        self._btn_tissue_nav.clicked.connect(self.toggle_tissue_navigator)
        fb.addWidget(self._btn_tissue_nav)

        # The frame's title slot (block A1b S2). Step1's and Step3's title
        # bars take this bar's height, so every page's tabs start on the same
        # line (user ruling, 2026-09-23).
        self._file_bar = file_bar

        # ══ Section B + C — the frame's two columns ══════════════════════
        # Step0 has one user-facing work area. Channel remapping is edited by
        # the floating Intensity inspector inside Background Correction, so a
        # second top-level Remap tab would expose two competing homes for the
        # same parameters. The work area's two halves are the frame's two
        # tabs -- `Background Correction` left, `Viewer` right (S0 ruling 3).
        # Keep exactly one ChannelWorkbench alive as the Intensity inspector's
        # owner and the remap config serializer. It is deliberately not added
        # to `_step0_tabs`; its old multichannel canvas is no longer a Step0 UI.
        self._conditioning_host = self._build_step0_conditioning_host()
        self._conditioning_host.setParent(self)
        self._conditioning_host.hide()
        # The full-image viewer is NOT a top-level tab. It lives inside
        # Background Correction, as the second page of the Patch Preview
        # area, and is built there (Section C) -- one instance, owned by
        # that stack. The trial third tab it replaced is gone.
        # The frame's splitter is `_bg_c_split`. Keep the established initial
        # channel-column width while the hidden workbench still owns the
        # Intensity panel.
        QtCore.QTimer.singleShot(0, self._wire_left_column_sync)

        # ── Section B（左 25%）— ROI & Patch Definition ───────────────
        sec_b = QWidget()
        sec_b.setAutoFillBackground(True)
        bl = QVBoxLayout(sec_b)
        bl.setContentsMargins(4, 4, 4, 4)
        bl.setSpacing(4)

        b_title = QLabel("B — ROI & Patch")
        b_title.setAlignment(Qt.AlignCenter)
        b_title.setStyleSheet(
            "font-size:11px;font-weight:bold;color:#98c379;"
            "border:1px solid #98c379;border-radius:3px;padding:2px;"
        )
        bl.addWidget(b_title)

        # There is NO analysis-region selector any more (user request: it
        # duplicated the ROI button). The rule is the drawing itself: no ROI
        # drawn -> the whole slide is the analysis region; an ROI drawn ->
        # ROI mode. See `_is_full_wsi_mode`.

        # ROI/Patch drawing toolbar + ROI/Patch lists. Like the region selector,
        # these are built here but NOT added to the hidden sec_b: they belong with
        # the ROI drawing surface, which now lives in the Tissue Navigator popup.
        # Wrapped in a container handed to the popup via set_roi_toolbar. Handlers
        # stay on self.overview; the v14.2b bridge mirrors edits to the popup
        # overview. _set_draw_mode is routed to the visible (popup) overview.
        self._roi_patch_toolbar = QWidget()
        tb_lay = QVBoxLayout(self._roi_patch_toolbar)
        tb_lay.setContentsMargins(0, 0, 0, 0)
        tb_lay.setSpacing(4)

        # ROI/Patch 统一工具栏：模式切换 + 一键删除 + 重命名
        # (button restyle plan §2: the ROI / Patch colours are data and stay;
        # hover is the theme's; Rename is a neutral in-panel button)
        _ts = (
            "QPushButton{{color:{c};border:1px solid {c};border-radius:3px;"
            "padding:3px 7px;font-size:10px;background:transparent;}}"
            "QPushButton:hover{{background:{hover};}}"
            "QPushButton:checked{{background:{c};color:#111;font-weight:bold;}}"
            "QPushButton:checked:hover{{background:{c};}}"
        )
        tool_row = QHBoxLayout()
        tool_row.setSpacing(3)

        self._btn_mode_roi = QPushButton("🔲 ROI")
        self._btn_mode_roi.setProperty("ds", "patch_color")
        self._btn_mode_roi.setCheckable(True)
        self._btn_mode_roi.setToolTip(
            "Switch to ROI mode — click vertices on overview, Enter/right-click to close")
        self._btn_mode_roi.setStyleSheet(_ts.format(c="#6bcb77", hover=theme_widgets.t()["hover"]))

        self._btn_mode_patch = QPushButton("📍 Patch")
        self._btn_mode_patch.setProperty("ds", "patch_color")
        self._btn_mode_patch.setCheckable(True)
        self._btn_mode_patch.setChecked(True)
        self._btn_mode_patch.setToolTip(
            "Switch to Patch mode — drag rectangle inside a ROI")
        self._btn_mode_patch.setStyleSheet(_ts.format(c="#4d96ff", hover=theme_widgets.t()["hover"]))

        self._btn_delete_sel = QPushButton("✕ Del")
        self._btn_delete_sel.setToolTip(
            "Delete selected item:\n"
            "  • Patch selected → delete that patch\n"
            "  • ROI selected   → delete ROI + all its patches")
        # never added to the row (button restyle plan §2: out of scope), so
        # it keeps the sheet it had
        self._btn_delete_sel.setStyleSheet(
            "QPushButton{color:#e06c75;border:1px solid #e06c75;border-radius:3px;"
            "padding:3px 7px;font-size:10px;background:#161616;}"
            "QPushButton:hover{background:#222;}"
            "QPushButton:checked{background:#e06c75;color:#111;font-weight:bold;}")

        tool_row.addWidget(self._btn_mode_roi)
        tool_row.addWidget(self._btn_mode_patch)
        tool_row.addSpacing(6)
        tool_row.addStretch()

        # Each button toggles its own mode; clicking the active one turns
        # drawing OFF altogether (neither checked), which is the navigate/pan
        # mode of the overview. Never both on.
        self._btn_mode_roi.clicked.connect(lambda: self._on_mode_button("roi"))
        self._btn_mode_patch.clicked.connect(lambda: self._on_mode_button("patch"))
        self._btn_delete_sel.clicked.connect(self._delete_selected_item)
        tb_lay.addLayout(tool_row)

        # Overview（DAPI thumbnail + patch 绘制）
        _dummy_loader = type("_DummyLoader", (), {
            "shape": (0, 0), "ch_map": {}, "channel_names": lambda s: []
        })()
        self.overview = OverviewPanel(_dummy_loader, self.nucleus_channel, lazy=True)
        self.overview.full_wsi_mode = False
        # Every panel over the one model takes its new patch ids from it.
        self.overview.patch_id_allocator = self._roi_model.allocate_patch_id
        self.overview.patches_changed.connect(self._on_patches_changed)
        self.overview.rois_changed.connect(self._on_rois_changed)
        # v14.2b: also adopt Step0-overview edits into the single ROI model and
        # mirror them to the popup overview (kept as a separate slot so existing
        # Step0-local UI handlers above stay unchanged).
        self.overview.patches_changed.connect(
            lambda *_: self._reconcile_roi_edit(self.overview))
        self.overview.rois_changed.connect(
            lambda *_: self._reconcile_roi_edit(self.overview))
        # The thumbnail can select a patch itself now (click it); keep the
        # patch LIST showing whatever the thumbnail highlights.
        self.overview.patch_selection_changed.connect(
            self._on_overview_patch_selected)
        bl.addWidget(self.overview, stretch=3)   # overview 占大部分高度

        # (navigator-layout) ROI/Patch LISTS live in their own container, hosted
        # BELOW the overview in the popup (overview 3/5, ROI list 1/5, Patch list
        # 1/5). The mode-switch toolbar (_roi_patch_toolbar) stays above the
        # overview. Both are handed to the popup; sec_b stays hidden.
        self._roi_patch_lists = QWidget()
        ll_lay = QVBoxLayout(self._roi_patch_lists)
        ll_lay.setContentsMargins(0, 0, 0, 0)
        ll_lay.setSpacing(4)

        # ROI 列表区（标题行 + Del按钮 + 列表）
        roi_hdr = QHBoxLayout()
        roi_hdr.setSpacing(4)
        roi_lbl = QLabel("ROIs")
        theme.role(roi_lbl, "status_success")
        roi_lbl.setStyleSheet("font-size:10px;font-weight:bold;")
        roi_hdr.addWidget(roi_lbl)
        roi_hdr.addStretch()
        self._btn_del_roi = QPushButton("✕ Del")
        self._btn_del_roi.setToolTip(
            "Delete selected ROI(s) and all their patches\n"
            "(Ctrl/Shift+click to multi-select)")
        theme_widgets.button(self._btn_del_roi, "danger",
                             "padding:1px 6px;font-size:10px;")
        self._btn_del_roi.clicked.connect(self._delete_selected_rois)
        roi_hdr.addWidget(self._btn_del_roi)
        ll_lay.addLayout(roi_hdr)

        self._roi_list = QtWidgets.QListWidget()
        self._roi_list.setSelectionMode(
            QtWidgets.QAbstractItemView.ExtendedSelection)
        theme.role(self._roi_list, "navigator_list")
        self._roi_list.setStyleSheet("QListWidget{border-radius:3px;font-size:10px;}")
        self._roi_list.itemSelectionChanged.connect(self._on_roi_selection_changed)
        self._roi_list.itemDoubleClicked.connect(
            lambda item: self._rename_roi_item(item))
        self._roi_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self._roi_list.customContextMenuRequested.connect(
            lambda pos: self._rename_list_menu(self._roi_list, pos, self._rename_roi_item))
        ll_lay.addWidget(self._roi_list, stretch=1)   # ROI list ~1/5 of popup

        # Patch 列表区（标题行 + Del按钮 + 列表）
        patch_hdr = QHBoxLayout()
        patch_hdr.setSpacing(4)
        patch_lbl = QLabel("Patches")
        theme.role(patch_lbl, "status_success")
        patch_lbl.setStyleSheet("font-size:10px;font-weight:bold;")
        patch_hdr.addWidget(patch_lbl)
        patch_hdr.addStretch()
        self._btn_del_patch = QPushButton("✕ Del")
        self._btn_del_patch.setToolTip(
            "Delete selected patch(es)\n"
            "(Ctrl/Shift+click to multi-select)")
        theme_widgets.button(self._btn_del_patch, "danger",
                             "padding:1px 6px;font-size:10px;")
        self._btn_del_patch.clicked.connect(self._delete_selected_patches)
        patch_hdr.addWidget(self._btn_del_patch)
        ll_lay.addLayout(patch_hdr)

        self._patch_list = QtWidgets.QListWidget()
        self._patch_list.setSelectionMode(
            QtWidgets.QAbstractItemView.ExtendedSelection)
        theme.role(self._patch_list, "navigator_list")
        self._patch_list.setStyleSheet("QListWidget{border-radius:3px;font-size:10px;}")
        self._patch_list.itemSelectionChanged.connect(self._on_patch_selection_changed)
        # A click on a NAME is a decision, even when that row is already the
        # current one: a rebuilt list always has a current row, and Qt emits
        # no selection change for re-picking it, so the thumbnail would never
        # hear about the click that was meant to put the patch under
        # adjustment. itemClicked hears every one of them.
        self._patch_list.itemClicked.connect(self._on_patch_item_clicked)
        # Double-clicking a patch renames it, as ROIs are renamed (user
        # ruling, 2026-09-24).
        self._patch_list.itemDoubleClicked.connect(
            lambda item: self._rename_patch_at(self._patch_list.row(item)))
        self._patch_list.setContextMenuPolicy(Qt.CustomContextMenu)
        self._patch_list.customContextMenuRequested.connect(
            lambda pos: self._rename_list_menu(
                self._patch_list, pos,
                lambda item: self._rename_patch_at(self._patch_list.row(item))))
        ll_lay.addWidget(self._patch_list, stretch=1)   # Patch list ~1/5 of popup

        self._patch_warning = QLabel("")
        theme.role(self._patch_warning, "status_warning")
        self._patch_warning.setStyleSheet("font-size:10px;font-weight:bold;")
        self._patch_warning.setVisible(False)
        ll_lay.addWidget(self._patch_warning)

        # (#10) Section B "ROI & Patch" — the tissue preview + ROI/patch drawing
        # (self.overview) — is the SAME component the Tissue Navigator was derived
        # from. It is NO LONGER rendered inside the Background Correction tab; it
        # lives in the Tissue Navigator popup, whose OverviewPanel is a view over
        # the SAME RoiContextModel (v14.2b). sec_b's widgets (self.overview,
        # _roi_list, _patch_list, region combo) are KEPT as the Step0-side model
        # views the v14.2b bridge reconciles — just not shown in the BG layout.
        # main_split therefore holds only Section C (correction + Preview Patch).
        self._roi_patch_section = sec_b   # keep a ref so the orphan isn't GC'd
        sec_b.setVisible(False)

        # ── Section C — Background Correction: the frame's two columns ─
        # Channels on the left, the viewing area on the right; the splitter
        # between them is the frame's (`_bg_c_split`, set at assembly).

        # C-左：通道列表 + 参数滑块 + patch 选择. Capped narrow so the Channels
        # list keeps the established compact left-column width; the freed width
        # goes to the triple Patch Preview on the right.
        c_left = QWidget()
        # The framed pages' channel column, to the pixel (block A1b S2): the
        # panel's own dark ground (it also draws the list's scroll bar) and
        # 3 px above the Channels frame, as Step1's and Step3's columns have.
        c_left.setAutoFillBackground(True)
        cll = QVBoxLayout(c_left)
        cll.setContentsMargins(0, 3, 0, 0)
        cll.setSpacing(4)

        # ── 通道列表（勾选 + 方法下拉 + 状态图标）─────────────────────
        ch_box = QGroupBox("Channels")
        channel_template.apply_frame_style(ch_box)
        chl = QVBoxLayout(ch_box)
        # Step1's and Step3's Channels frame margins (block A1b S2, ruling
        # 4): the one dock sits at the same x and width in every step.
        chl.setContentsMargins(4, 4, 4, 4)
        chl.setSpacing(4)

        # All选项行
        all_row = QHBoxLayout()
        self._cb_all = QtWidgets.QCheckBox("Show all")
        self._cb_all.setStyleSheet("font-size:11px;")
        self._cb_all.setToolTip(
            "Show or hide every marker channel. Display only: it does not "
            "choose, change or discard a background-correction method.")
        self._cb_all.stateChanged.connect(self._on_select_all_changed)
        # NOT ON SCREEN (user ruling, 2026-09-23): Step0 draws one marker at a
        # time, so a sweep that shows every channel has no place in its
        # panel. The control and its handler are kept -- only its display is
        # withdrawn. Step1 carries the same control, in the same place.
        #
        # It KEEPS ITS ROOM: the channel column opens at 4/3 of its minimum
        # width, and this row is part of that minimum -- a hidden tick that
        # gave its width back made the column 99px narrower at 1500px. The
        # space it holds is the empty left end of the row.
        policy = self._cb_all.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self._cb_all.setSizePolicy(policy)
        self._cb_all.setVisible(False)
        # THE BULK PREVIEW METHOD, and the parameters it runs with, in ONE
        # control (user ruling, 2026-09-15).
        #
        # A four-item combo said `Both / Original / TopHat / cucim` while the
        # numbers those methods need sat in a separate `Method Parameters`
        # box further down the column. They are one decision -- "compute
        # these candidates, with these numbers" -- so they are one button
        # now: `Method ▾` opens a small panel with TopHat and cuCIM as
        # LIT-OR-NOT toggles, each with its own parameter beside it, and a
        # Save that applies the pair.
        #
        #   both lit      -> both        (prepare the two candidates)
        #   one lit       -> that method
        #   neither lit   -> original    (show the raw channel, run nothing)
        #
        # It is still NOT a bulk final decision: what Save PUBLISHES is
        # decided one channel at a time in Per-Channel Decision, whose own
        # radius/sigma are a per-channel override of the numbers set here.
        # And it still starts no run of its own.
        self._method_all = self._build_method_menu_button()
        # One compact button opens the floating "Intensity" window -- the
        # internal remap workbench's inspector (histogram, Min/Max, Gamma,
        # Auto, Reset), re-parented. It belongs next to the channel list,
        # not in the Patch Preview header: it edits the SELECTED CHANNEL.
        self._btn_intensity_window = QPushButton("Intensity…")
        self._btn_intensity_window.setToolTip(
            "Open the floating Intensity window: histogram, Min/Max, "
            "Gamma, Auto and Reset for the selected "
            "channel. Display only — it never changes the h5ad.")
        theme_widgets.button(self._btn_intensity_window, "panel",
                             "padding:1px 6px;font-size:10px;")
        self._btn_intensity_window.clicked.connect(self.show_intensity_window)

        # `Method ▾` LEADS THE ROW (user ruling, 2026-09-23), in the place the
        # withdrawn `Show all` left -- which is where Step1's `Show all`
        # sits -- and `Intensity…` follows it. The hidden tick stays in the
        # row only to keep its room (see above), in the empty stretch where
        # nothing is drawn.
        all_row.addWidget(self._method_all)   # "Method:" label dropped (combo is clear)
        # COMPACT (user ruling, 2026-09-23): `Intensity…` right beside the
        # Method button, not at the far edge.
        all_row.addWidget(self._btn_intensity_window)
        all_row.addWidget(self._cb_all)
        all_row.addStretch()
        chl.addLayout(all_row)

        # 分隔线
        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        sep.setStyleSheet("color:#333;")
        chl.addWidget(sep)

        # v15/B4-B: the ONE public channel dock, owned by
        # `Block01DisplayServices` and mounted by the main window OUTSIDE the
        # stacked pages. This page BINDS to it through the adapter and builds
        # no list of its own -- Step0's own dock is what made a second public
        # editor of the same channels. The dock's inner QListWidget is still
        # exposed as self._channel_list so this page's remaining code paths
        # (setCurrentItem / item registry) are unchanged.
        from .step0_dock_adapter import Step0ChannelDockAdapter
        self._dock_adapter = Step0ChannelDockAdapter(self)
        self._channel_list = self._dock_adapter.dock.list_widget
        # THE SHARED STATE'S selection, not the list's `currentRowChanged`.
        # A click on a row goes `GlobalChannelRow.mousePressEvent` -> the
        # dock's row-click rule -> `ChannelDisplayState.set_selected_channel`,
        # and the dock moves the list's current item from there with its
        # signals BLOCKED -- so `currentRowChanged` never fires for a mouse
        # click. A programmatic `setCurrentRow` reaches the state too (the
        # dock's `_on_current_item`), so this one connection covers both
        # paths, and the state's own de-duplication means the handler runs
        # once per actual change.
        self.display.state.selection_changed.connect(
            self._on_channel_selected_by_id)
        # The model is the third writer of a channel's colour (after this page
        # and the internal remap colour store). Listening here makes the
        # Intensity window's histogram follow a swatch change live, whichever
        # of the three did the writing.
        self.display.state.color_changed.connect(
            self._on_model_color_changed)
        # One display mapping per channel (core/display_mapping.py). Its
        # SOURCE is the internal remap workbench's params (see
        # `_display_mapping_for`); `wb.params_changed` is what tells the
        # compare panels, the full image and its DAPI overlay to follow. The
        # model's display fields are only a mirror, so nothing is connected
        # to `display_changed` -- one source, one signal.
        # THE PUBLIC DOCK MOUNTS HERE, in Step0's own `Channels` box, under
        # the All row and the separator -- where this page's channel list has
        # always been. The host owns the frame, the title and the geometry;
        # the dock is the list inside it. It is the SAME widget in every
        # step: the window moves it into each step's host (see
        # `MainWindow._mount_channels_dock`), which is what keeps one panel,
        # one set of rows and one place to look.
        self._channels_box = ch_box
        self._channels_host = chl
        cll.addWidget(ch_box, stretch=2)

        # ── what the removed `Method Parameters` box also held ────────
        #
        # The two parameters moved into the Method popup, beside the methods
        # they configure. These are the rest of that box: the cuCIM warning
        # (a machine without cuCIM says so), the run status line, and two
        # objects the run path writes to but that are no longer on screen.
        self._cucim_warn = QLabel(
            "cucim not available — CPU fallback."
            + (f" ({CUCIM_IMPORT_ERROR})" if CUCIM_IMPORT_ERROR else "")
        )
        self._cucim_warn.setVisible(not CUCIM_AVAILABLE)
        self._cucim_warn.setWordWrap(True)
        self._cucim_warn.setProperty("ds", "warning_notice")
        self._cucim_warn.setStyleSheet("font-size:10px;border-radius:3px;padding:4px;")

        # NO PROGRESS BAR (user ruling): the status line below says what is
        # happening in words. `_proc_pbar` is kept as a headless object so
        # the run callbacks that report percentages need no guard of their
        # own; it is never added to a layout and never shown.
        self._proc_pbar = QProgressBar()
        self._proc_pbar.setRange(0, 100)
        self._proc_pbar.setValue(0)
        self._proc_pbar.setVisible(False)

        # STOP STAYS, THE BUTTON DOES NOT (user ruling): the object and its
        # handler are intact so a stop can be issued programmatically and the
        # run path's enable/disable calls keep working, but it is not put on
        # screen.
        self._btn_stop_process = QPushButton("⏹ Stop")
        self._btn_stop_process.setEnabled(False)
        self._btn_stop_process.setVisible(False)
        self._btn_stop_process.clicked.connect(self._on_stop_process)

        # NO STATUS LINE ON SCREEN (user ruling, 2026-09-23): an idle
        # `Ready.` under the list said nothing, and the run's words go with
        # it. The label stays a headless object, like `_proc_pbar`, so the
        # run callbacks that write to it need no guard; it is never laid out,
        # and the list moves up into the line it used to take.
        # Parented to the page, so it can never come up as a window of its own.
        self._proc_status = QLabel("Ready.", self)
        self._proc_status.setWordWrap(True)
        self._proc_status.setStyleSheet("font-size:10px;")
        self._proc_status.setVisible(False)
        # The cuCIM warning stays under the channel list: it only appears on
        # a machine without cuCIM.
        chl.addWidget(self._cucim_warn)

        # ── Preview Patch 选择 ────────────────────────────────────────
        # NOT ON SCREEN (user ruling, 2026-09-23): the patch selector moved to
        # the left end of the viewer's toolbar (`_build_view_toolbar`), in
        # Step1's format. The box is kept, parented and hidden, as the home of
        # `_patch_info`, which the page still writes.
        patch_box = QGroupBox("Preview Patch", self)
        channel_template.apply_frame_style(patch_box, "step0_patch_frame")
        patch_box.setVisible(False)
        self._patch_box = patch_box
        pl2 = QVBoxLayout(patch_box)
        self._patch_info = QLabel("Draw a patch in Section B first.")
        self._patch_info.setWordWrap(True)
        self._patch_info.setStyleSheet("color:#888;font-size:10px;")
        pl2.addWidget(self._patch_info)
        # (#4) patch_box (Preview Patch) is NOT added to c_left — it moves to
        # c_right's bottom_row (next to the shrunk Quantitative Metrics). c_left's
        # Channels panel (stretch=2) absorbs the freed vertical space.

        self._left_column = c_left

        # C-右：the viewing area (the frame's right tab)

        # Compare mode is the three panels and nothing else: no title, no
        # header row, no status line. Every pixel of the area is viewer (the
        # panels carry their own Original / TopHat / cuCIM titles).
        prev_box = QWidget()
        pvl = QVBoxLayout(prev_box)
        pvl.setContentsMargins(0, 0, 0, 0)
        pvl.setSpacing(0)

        # Nucleus / Marker display colours. The COLOUR PICKERS are no longer
        # here: every channel (the nucleus included) carries its own swatch in
        # the Channels list, which is where the user picks a colour now.
        self._nuc_color = (0.0, 0.5, 1.0)      # 默认蓝色
        self._marker_color = (0.0, 1.0, 0.3)   # 默认绿色

        # The two layer switches are not IN the header either: they are
        # hidden, out-of-layout state holders whose checked state the
        # compare strip and the full image both read. The nucleus one is
        # flipped by the DAPI row's checkbox in the Channels list; the
        # marker one is driven by code (and by tests). Keeping them as
        # QPushButtons (rather than plain booleans) keeps every existing
        # `toggled` connection intact.
        self._btn_show_nucleus = QPushButton("Nucleus", self)
        self._btn_show_nucleus.setCheckable(True)
        # (v15) A MIRROR of the nucleus row's checkbox, which is the one
        # place this state lives. It exists so the readers that predate the
        # Channels list keep working and so the value is still readable
        # before the list has been built; it is never the answer when the
        # row is there. See `_nucleus_layer_visible`.
        self._btn_show_nucleus.setChecked(DAPI_LAYER_DEFAULT_ON)
        self._btn_show_nucleus.setVisible(False)

        self._btn_show_marker = QPushButton("Marker", self)
        self._btn_show_marker.setCheckable(True)
        self._btn_show_marker.setChecked(True)
        self._btn_show_marker.setVisible(False)


        self._btn_show_nucleus.toggled.connect(
            lambda _: self._on_compare_nucleus_toggled())
        # A VIEW of the selected channel's display answer, like
        # `_btn_show_nucleus` is for DAPI -- and, like it, a switch a user
        # (or a test) can throw: doing so writes the answer, and the panels,
        # the full image and the row all follow from there.
        # `_sync_marker_layer_views` moves it with its signal blocked, so a
        # write coming back the other way stops here.
        self._btn_show_marker.toggled.connect(
            self._on_marker_visibility_toggled)

        # ── 三联图（同一GraphicsLayoutWidget，保证同步repaint）────────
        #
        # Three panels, ONE image each, held in memory and placed at the
        # origin in panel-local pixel coordinates. There is no tile engine
        # here and there is deliberately none: a zoom or a pan is a camera
        # operation over pixels that are already resident, so it costs a
        # repaint and cannot lag, cannot arrive a frame late in one panel and
        # not another, and can never show a coarse frame that later "pops".
        # Zoom out and the image SHRINKS inside the panel with background
        # around it -- the region is what was asked for and nothing beyond it
        # is ever fetched.
        #
        # ONE GraphicsLayoutWidget holding ONLY the three ViewBoxes. Its grid
        # is a QGraphicsGridLayout, which lays out in floating point, so
        # three columns of nothing but equal ViewBoxes get EXACTLY equal
        # widths -- measured, 482.666666 each of 1448. That is what lets the
        # three aspect-locked boxes accept one rectangle and end up with
        # IDENTICAL ranges rather than three fits of it.
        # ── 三联图 ────────────────────────────────────────────────────
        #
        # Three tile viewers now, not three ImageItems holding a crop. The
        # same engine as the full image -- pyramid levels, tile pools, the
        # raw level+1 underlay, the corrected floor, occlusion culling -- so
        # the panels pan and zoom over the WHOLE slide and refine tile by
        # tile, instead of showing one pre-cut region that could not be
        # navigated out of.
        #
        # The strip is built LAZILY, on the first entry into compare mode
        # with a dataset loaded (`CompareStrip.ensure_built`): three
        # controllers, twelve worker threads and an open TIFF handle are not
        # something to construct for a page nobody has compared on yet.
        #
        # The column titles live inside the strip, as QLabels ABOVE each
        # view rather than `addLabel` items in row 0 of one grid. A label in
        # the grid raises its column's minimum width to the width of its
        # text, and "Original", "TopHat" and "cucim" are three different
        # widths: measured, the same three columns then came out 459.9 /
        # 417.3 / 570.7, and each aspect lock reshaped the shared rectangle
        # differently. The panels drifted apart because of the words written
        # over them.
        self._compare_strip_widget = CompareStrip(page=self)
        # The panels' camera drives the Tissue Preview's dashed rectangle.
        # A value-capturing weak closure rather than a bound method: a bound
        # method of this page on a signal owned by a widget this page owns
        # closes a reference cycle through sip, which is the exact shape of
        # the offscreen collector crashes this codebase has measured twice.
        _page_ref = weakref.ref(self)

        def _on_compare_camera(_ref=_page_ref):
            page = _ref()
            if page is not None:
                page._on_compare_camera_changed()

        self._compare_strip_widget.camera_changed.connect(_on_compare_camera)

        # The panels were measured when the row was clicked, which is right
        # only while a click and a publication are the same event. They are
        # not any more: a switch to a channel that is not fully prepared
        # keeps the PREVIOUS channel on screen until all three panels can
        # change together, so a measurement taken at click time would be
        # the previous channel's numbers under the new channel's labels.
        # The strip says when the three pictures have actually committed,
        # and that -- not the click -- is what plans a measurement.
        def _on_compare_published(_ref=_page_ref):
            page = _ref()
            if page is not None:
                page._schedule_compare_metrics()

        self._compare_strip_widget.publication_changed.connect(
            _on_compare_published)
        # S0-C (plan §16.14 1): a parameter edit published by the engine
        # moves no channel, so it has no `publication_changed` -- the same
        # measurement is planned on it
        self._compare_strip_widget.params_published.connect(
            _on_compare_published)

        # S0-C (§16.6): the compare panels are drawn by the engine on the full
        # image's GL host, when the full image has one
        def _engine_host(_ref=_page_ref):
            page = _ref()
            tab = getattr(page, "_explore_tab", None) if page is not None else None
            engine = getattr(tab, "engine", None) if tab is not None else None
            if engine is None or engine.refused:
                return None
            return engine.host

        self._compare_strip_widget.set_engine_host_provider(_engine_host)
        pvl.addWidget(self._compare_strip_widget, stretch=1)

        # Kept as the page's status text (written in many places, read by
        # tests), but never shown: it is not in the compare area any more.
        self._preview_status = QLabel(
            "Right-click anywhere on the full image to compare that spot.",
            self)
        self._preview_status.setVisible(False)

        # -- ONE viewing area, two exclusive modes ------------------------
        #
        # The full image and the compare panels are not shown together. The
        # splitter that put a strip under the image split the scarcest thing
        # on this page -- the area you look at pixels in -- and made both
        # halves too small to judge a background in. So the area is a stack:
        # right-clicking the image REPLACES it with the three panels, cut
        # for their now much larger size, and a right-click (or Esc) in the
        # panels puts the image back at the camera it had.
        self._compare_strip = prev_box
        self._view_area = QStackedWidget()
        self._view_area.addWidget(self._build_full_image_page())   # FULL
        self._view_area.addWidget(prev_box)                        # COMPARE
        self._view_area.setCurrentIndex(self._VIEW_FULL)
        # The toolbar is PINNED above the area, in every state. It used to
        # live inside the full-image page, whose layout held nothing else
        # until the viewer widget was created on first use -- so with no
        # dataset loaded Qt centred it vertically and the bar sat in the
        # middle of the workspace, then jumped to the top the moment a slide
        # arrived. Built once, outside the stack, it cannot move: no
        # dataset, full image and compare mode all put it in the same place.
        view_box = QWidget()
        view_lay = QVBoxLayout(view_box)
        view_lay.setContentsMargins(0, 0, 0, 0)
        view_lay.setSpacing(4)
        # The toolbar goes into the frame's tool row at assembly.
        self._view_toolbar = self._build_view_toolbar()
        view_lay.addWidget(self._view_area, stretch=1)
        self._view_box = view_box

        # A right-click anywhere in the compare area goes back to the image.
        # An event filter rather than a handler on the panels: the gesture
        # has to work on the whole area -- header, status line and the gaps
        # between panels included -- not only where a panel happens to be.
        #
        # The panels' own ViewBoxes are the one place a filter on the box
        # would NOT reach: a QGraphicsView dispatches the press into its
        # scene, and a pyqtgraph ViewBox accepts it, so it never walks up.
        # The graphics view's VIEWPORT sees it first, before any of that --
        # which is a plain event filter and needs no connection to a scene
        # signal. (`sigMouseClicked` would work and is not used: a slot on a
        # signal owned by a pyqtgraph scene closes a reference cycle through
        # sip that the between-test `gc.collect()` walks into, measured here
        # as a deterministic offscreen segfault.)
        # The strip's own three views take the right-click themselves --
        # they are real viewers with a `sigRightClicked`, connected in
        # `_connect_compare_right_click`, and a pyqtgraph ViewBox ACCEPTS
        # the press so it never reaches a filter. The filter is for the
        # chrome around them: the header, the status line and the box
        # itself, where a right-click must mean the same thing.
        for widget in (prev_box, self._compare_strip_widget):
            if widget is not None:
                widget.installEventFilter(self)
        # Esc is the same way out, for a hand already on the keyboard --
        # handled in `keyPressEvent` / `eventFilter` rather than by a
        # QShortcut. A shortcut has to be connected to something, and a
        # bound method of this page closes a Python reference cycle through
        # sip that the between-test `gc.collect()` then walks into: measured
        # here as a deterministic segfault of test_step0_dataset_switch.py,
        # the same failure fd205f2 hit connecting to a pyqtgraph scene
        # signal. The event handlers need no connection at all.


        metrics_box = QGroupBox("Quantitative Metrics")
        channel_template.apply_frame_style(metrics_box, "step0_metrics_frame")
        metl = QVBoxLayout(metrics_box)
        self._metrics_original = QLabel("Original  → SNR: —  BG-CV: —")
        self._metrics_tophat   = QLabel("TopHat    → SNR: —  BG-CV: —")
        self._metrics_cucim    = QLabel("cucim     → SNR: —  BG-CV: —")
        for lbl in (self._metrics_original, self._metrics_tophat, self._metrics_cucim):
            lbl.setStyleSheet(
                "color:#ddd;font-size:11px;background:#111;padding:3px;border-radius:3px;"
            )
            metl.addWidget(lbl)
        # NOT ON SCREEN (user ruling, 2026-09-23): the panel was of little
        # use. The box and its three labels are kept as headless objects so
        # the code that writes the numbers needs no guard; it is never laid
        # out, and Preview Patch and Per-Channel Decision share the row.
        metrics_box.setParent(self)     # never a window of its own
        metrics_box.setVisible(False)
        self._metrics_box = metrics_box

        # AT THE BOTTOM, LEFT OF SAVE, AND LAID OUT ACROSS (user ruling,
        # 2026-09-23): the same controls in one row -- parameters, method,
        # Apply, then the two status lines -- so the picture gets the height
        # the stacked panel took. Added to the Save row below.
        decision_box = QGroupBox("Per-Channel Decision")
        channel_template.apply_frame_style(decision_box, "step0_decision_frame")
        decision_box.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        dl = QHBoxLayout(decision_box)
        dl.setContentsMargins(6, 2, 6, 2)
        dl.setSpacing(6)

        # Per-channel params inherit the global Method Parameters independently;
        # editing one field overrides only that field for THIS channel.
        param_row = QHBoxLayout()
        param_row.setContentsMargins(0, 0, 0, 0)
        self._dec_radius = QtWidgets.QSpinBox()
        self._dec_radius.setRange(int(TOPHAT_RADIUS_RANGE[0]), int(TOPHAT_RADIUS_RANGE[1]))
        self._dec_radius.setValue(TOPHAT_RADIUS_DEFAULT)
        self._dec_sigma = QtWidgets.QSpinBox()
        self._dec_sigma.setRange(int(CUCIM_SIGMA_RANGE[0]), int(CUCIM_SIGMA_RANGE[1]))
        self._dec_sigma.setValue(CUCIM_SIGMA_DEFAULT)
        for sb, method, tip in (
                (self._dec_radius, "tophat",
                 "TopHat disk radius (px) for this channel"),
                (self._dec_sigma, "cucim",
                 "cucim Gaussian sigma (px) for this channel")):
            # NOT `NoButtons`: with a stylesheet that draws a frame, Qt 6
            # then gives the internal line edit a width of ONE pixel (probed:
            # PyQt5 gave 46 px for the same widget), and the number is drawn
            # outside the box. Hiding the buttons in the stylesheet keeps the
            # look and leaves the field the full width.
            sb.setAlignment(Qt.AlignRight)
            sb.setFixedWidth(56)
            sb.setToolTip(tip)
            sb.setStyleSheet(
                "QSpinBox{border-radius:3px;padding:1px 4px;font-size:11px;}"
                # Readable while disabled: the nucleus channel has no
                # correction, so its radius/sigma are not editable -- but
                # #555 on #1a1a1a made the numbers look EMPTY, and the
                # Per-Channel Decision row then reads as if it had lost the
                # defaults. Greyed, not blank.
                "QSpinBox::up-button,QSpinBox::down-button{width:0;height:0;"
                "border:none;}"
            )
            sb.setKeyboardTracking(False)   # valueChanged once per committed edit
            sb.valueChanged.connect(
                partial(self._on_dec_param_changed, method))  # persist only
            sb.lineEdit().returnPressed.connect(
                partial(self._on_dec_param_entered, method))  # Enter -> that method
        _rl = QLabel("radius:"); _rl.setStyleSheet("font-size:11px;")
        _sl = QLabel("sigma:");  _sl.setStyleSheet("font-size:11px;")
        param_row.addWidget(_rl); param_row.addWidget(self._dec_radius)
        param_row.addSpacing(8)
        param_row.addWidget(_sl); param_row.addWidget(self._dec_sigma)
        dl.addLayout(param_row)
        dl.addSpacing(DECISION_GROUP_GAP)

        self._decision_group = QButtonGroup(self)
        self._dec_top  = QRadioButton("TopHat")
        self._dec_cu   = QRadioButton("cucim")
        self._dec_orig = QRadioButton("Original")
        self._dec_orig.setChecked(True)
        rb_row = QHBoxLayout()
        for rb in (self._dec_top, self._dec_cu, self._dec_orig):
            self._decision_group.addButton(rb)
            rb.setStyleSheet("font-size:11px;")
            rb.toggled.connect(self._on_dec_method_toggled)
            rb_row.addWidget(rb)
        dl.addLayout(rb_row)
        dl.addSpacing(DECISION_GROUP_GAP)

        btn_row = QHBoxLayout()
        # There is no Run button in this panel. A correction run starts by
        # pressing Enter in a parameter box, which recomputes the channel
        # those numbers belong to; a second button that ran ONE channel meant
        # two answers to "what did this page compute" sitting side by side.
        # Apply is what this panel does: it saves the channel's method and
        # parameters without running anything.

        self._apply_btn = QPushButton("Apply")
        self._apply_btn.setToolTip("Save this channel's method + params (no run).")
        # (padding one less than before: the role's 1 px border keeps the height)
        theme_widgets.button(self._apply_btn, "panel", "padding:4px 12px;font-weight:bold;")
        self._apply_btn.clicked.connect(self._apply_current_channel_decision)
        btn_row.addWidget(self._apply_btn)
        dl.addLayout(btn_row)
        dl.addSpacing(DECISION_GROUP_GAP)

        self._decision_status = _FixedWidthStatusLabel("No decision saved yet.")
        self._decision_status.setStyleSheet("font-size:10px;")
        dl.addWidget(self._decision_status)

        # v15 mutual visibility: the current channel's LIVE remap state
        # (from the Intensity inspector) shown on the correction side.
        # NOT ON SCREEN (user ruling, 2026-09-23): `Remap: …, not tuned yet`.
        # Kept, parented and hidden, for the code that still writes it.
        self._remap_state_lbl = QLabel("Remap: —", self)
        self._remap_state_lbl.setWordWrap(False)
        self._remap_state_lbl.setStyleSheet("color:#879bb1;font-size:10px;")
        self._remap_state_lbl.setVisible(False)
        # The frame ends at the status line: it hugs its contents, and the
        # Save row's stretch takes the rest.
        decision_box.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Maximum)
        self._decision_box = decision_box
        self._fit_decision_status_width()

        # Nothing is left under the picture: Preview Patch went to the
        # viewer's toolbar and Per-Channel Decision to the Save row, so the
        # viewing area takes the whole column (user ruling, 2026-09-23).

        # (#5) ONE BG-tab Save button — replaces BOTH the old "Run BG correction"
        # preview-batch button AND the page-level "Save Step0" footer. The handler
        # _save_and_continue already does the FULL pipeline: run WsiCorrectionWorker
        # on assigned channels -> write corrected_channels.zarr -> write
        # correction/roi/patch configs + step0_roi_result.json -> emit
        # step0_complete (Step0->Step1 handoff). The per-patch preview-batch button
        # was dropped (its preview duty is not part of the save pipeline).
        self._btn_continue = QPushButton("Save")
        self._btn_continue.setToolTip(
            "Validate and save the current Intensity remap, run background "
            "correction on assigned channels, write corrected_channels.zarr "
            "+ the Step0->Step1 handoff, and mark Step0 complete.")
        theme.role(self._btn_continue, "primary", corner="left")
        self._btn_continue.setStyleSheet(
            "QPushButton{padding:8px 22px;font-size:13px;font-weight:bold;}")
        self._btn_continue.setFixedHeight(38)
        self._btn_continue.clicked.connect(self._save_and_continue)
        # Block A6 W3: Save writes the CURRENT workspace; the triangle beside
        # it holds the one way to start another.
        self._btn_save_menu = QtWidgets.QToolButton()
        self._btn_save_menu.setText("▾")
        self._btn_save_menu.setToolTip("More ways to save")
        self._btn_save_menu.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self._btn_save_menu.setFixedHeight(38)
        theme.role(self._btn_save_menu, "split")
        self._btn_save_menu.setStyleSheet(
            "QToolButton{padding:0px 8px;font-size:13px;font-weight:bold;}")
        self._save_menu = QtWidgets.QMenu(self._btn_save_menu)
        self._save_as_action = self._save_menu.addAction(
            "Save as new workspace")
        self._save_as_action.setToolTip(
            "Save into a NEW workspace; the current one is left as it is and "
            "the following steps use the new one.")
        self._save_as_action.triggered.connect(self._save_as_new_workspace)
        self._btn_save_menu.setMenu(self._save_menu)

        # v14.4: explicit corrected-output status — honest about whether the last
        # Save wrote a VALID non-empty corrected_channels.zarr.
        # NOT ON SCREEN (user ruling, 2026-09-23): the line under Save --
        # "No background correction applied (no channels assigned)…" and the
        # rest of its answers -- is gone. Kept as a hidden, parented object so
        # the Save path that reports into it needs no guard.
        self._bg_corrected_status = QLabel(
            "corrected_channels.zarr: not written yet.", self)
        self._bg_corrected_status.setStyleSheet("color:#888;font-size:11px;")
        self._bg_corrected_status.setVisible(False)

        # No page-level Save footer anymore (#5): Save is the frame's bottom row.
        self._assemble_frame(outer)
        self._refresh_slider_labels()

    def _assemble_frame(self, outer):
        """Put the page into its `StepFrame` (block A1b S2).

            title slot   the load bar
            left tab     `Background Correction`: the Channels column
            right tab    `Viewer`: tool row = the view toolbar; the view area
            bottom slot  Per-Channel Decision | stretch | Save

        The frame's fixed rows are measured here, ONCE, from the load bar and
        the Decision frame, and every other page reads them from
        `frame_metrics`. Nothing is built or rebuilt here: every widget is
        the one built above, moved into its slot.
        """
        for widget in (self._file_bar, self._decision_box):
            widget.setParent(self)          # this page's style, then measure
            widget.ensurePolished()
        self.frame_metrics = StepFrameMetrics(
            title_height=self._file_bar.sizeHint().height(),
            bottom_height=self._decision_box.sizeHint().height(),
            tab_qss=FRAME_TAB_QSS)
        frame = StepFrame(self.frame_metrics, free_tab_bar)
        self._frame = frame
        frame.set_title(self._file_bar)
        frame.left_tabs.addTab(self._left_column, "Background Correction")
        frame.right_tabs.addTab(self._view_box, "Viewer")
        row = QHBoxLayout()
        row.addWidget(self._view_toolbar)
        self._outside_roi = QtWidgets.QToolButton(self)
        self._outside_roi.setText("Outside ROI")
        self._outside_roi.setCheckable(True)
        self._outside_roi.setChecked(True)
        self._outside_roi.setEnabled(False)
        theme_widgets.button(self._outside_roi, "ghost", "padding:2px 8px;font-size:10px;")
        self._outside_roi.toggled.connect(self._on_outside_roi_toggled)
        row.addWidget(self._outside_roi)
        from ..roi_strip import RoiStrip
        self._roi_strip = RoiStrip(self, choose_current=True)
        row.addWidget(self._roi_strip, 1)
        frame.tool_row(self._view_box.layout(), row).installEventFilter(self)
        frame.bottom_layout.addWidget(self._decision_box)
        frame.bottom_layout.addStretch(1)
        save_pair = QHBoxLayout()
        save_pair.setSpacing(0)
        save_pair.addWidget(self._btn_continue)
        save_pair.addWidget(self._btn_save_menu)
        frame.bottom_layout.addLayout(save_pair)
        self._step0_tabs = frame.left_tabs
        self._bg_c_split = frame.splitter    # user-facing channel/content splitter
        outer.addWidget(frame)
        # The status line's room includes one Background Correction tab,
        # which exists only now.
        self._fit_decision_status_width()

    def left_panel(self):
        """The Channels column -- where the shared column floor is read."""
        return self._left_column

    def _align_bottom_row(self):
        """Per-Channel Decision starts under the Channels frame's left edge,
        as Step1's `Save Fusion Settings` does (block A1b S2, ruling 3)."""
        frame = getattr(self, "_frame", None)
        box = getattr(self, "_channels_box", None)
        if frame is None or box is None:
            return
        inset = max(0, box.mapTo(frame, QtCore.QPoint(0, 0)).x()
                    - frame.root_layout.contentsMargins().left())
        margins = frame.bottom_layout.contentsMargins()
        if margins.left() != inset:
            frame.bottom_layout.setContentsMargins(
                inset, margins.top(), margins.right(), margins.bottom())

    # ── Internal channel-remap host (migrated from Step1.5) ───────────────────
    # Step0 reuses ChannelWorkbench's model, Intensity inspector and config
    # serializer with Step0's own context. The composite widget stays hidden;
    # only its inspector is re-parented into the Background Correction window.
    # Configs stay preview_only (step2_ready=false).

    def _build_step0_conditioning_host(self):
        """Build the one hidden workbench that owns Intensity/remap state.

        Its former patch selector, preview canvas actions, Validate button and
        separate Save button were user-facing Tab controls. They are intentionally
        not recreated: validation and persistence now belong to Background
        Correction's single Save transaction.
        """
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)

        # Preserve the established workbench behaviour underneath the Intensity
        # inspector. The composite canvas remains hidden and is no longer a Step0
        # feature, but the shared class continues to own params, colours and config.
        self._cond_workbench = ChannelWorkbench(
            show_reference_bar=False, show_enabled_checkbox=False,
            multichannel_overlay=True, show_banner=False,
            step0_intensity_panel=True)
        self._cond_workbench.configure_host_actions(
            show_internal_save=False, show_load_buttons=False,
            show_fit_button=False, show_bottom_bar=False)
        self._cond_workbench.refresh_requested.connect(
            self._sync_step0_to_workbench)
        self._cond_workbench.channel_color_changed.connect(
            self._on_workbench_color_changed)

        from .preview_source_provider import Step0PreviewSourceProvider
        self._preview_provider = Step0PreviewSourceProvider(self)
        self._cond_workbench.set_pixel_provider(
            self._workbench_pixels_async)
        self._cond_workbench.set_display_seed_provider(
            lambda name, _arr: self._seed_display_mapping(name))
        self._cond_workbench._btn_reset.clicked.disconnect(self._cond_workbench._on_reset)
        self._cond_workbench._btn_reset.clicked.connect(self._reset_intensity_window)
        self._preview_provider.stage_invalidated.connect(
            self._on_stage_invalidated)
        self._cond_workbench.params_changed.connect(
            self._on_remap_params_changed)
        # The inspector's own sliders wrote the workbench params directly, so
        # the shared state has to be told what they now say. Adopting rather
        # than announcing: the state decides whether anything moved, and its
        # signal is the one fan-out.
        self._cond_workbench.params_changed.connect(
            self._adopt_workbench_window)
        # A lazy load seeds only the editor's copy; the tables follow here.
        self._cond_workbench.pixels_installed.connect(self._on_editor_pixels)
        layout.addWidget(self._cond_workbench)
        return host

    # ── production correction vs the Explore stack ──────────────────────
    #
    # Both run background correction on the GPU, and cupy is not safe to
    # drive from two places at once (see BatchProcessWorker's own note).
    # So the two are kept apart by a gate in both directions: a production
    # run releases Explore before it starts, and Explore refuses to build
    # while a production run is going.
    #
    # Only the paths that actually reach a GPU worker today are listed.
    # The preload SCHEDULER is excluded on purpose -- it is a plain reader,
    # no correction. `BackgroundPreviewWorker`
    # is excluded because it is currently UNREACHABLE: its only trigger,
    # `_queue_preview`, has no caller anywhere in the repo. Whoever
    # reconnects it must add it here in the same change.

    # ── the viewing area: pinned toolbar + full-image page ──────────────

    def _build_full_image_page(self):
        """The full-image page of the viewing area: the ONE Explore tab.

        This is the LANDING view of the Background Correction workspace: a
        loaded dataset opens here, on the whole slide, with no patch and no
        Process. The compare panels are the other page of the same stack,
        and a right-click swaps them.

        The Explore tab is created here and nowhere else -- this page owns
        it. The toolbar is NOT in it: it is pinned above the whole area
        (`_build_view_toolbar`), so it keeps one place in every state.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        # The viewer widget itself is created on FIRST USE, not here.
        # Constructing this page is on the critical path of building
        # Step0 -- every construction of the page would otherwise also
        # construct the viewer widget, for a user who may never open the
        # full image. (It also measurably worsened an existing
        # pyqtgraph/offscreen crash in the Step0 test suite, which builds
        # 32 pages in one process.) No new state is needed to defer it:
        # the dataset path it needs already lives in `self.ome_path`.
        self._explore_tab = None
        self._full_image_host = layout
        return page

    def _build_view_toolbar(self):
        """The one bar above the viewing area, in every state.

        Built once and never re-parented, so its geometry is the same with
        no dataset, on the full image and in compare mode. What it can DO
        changes with the mode -- the method switch drives the full image, so
        it is disabled while the panels are up -- but where it is does not:
        a control that moves when the view changes is a control the eye has
        to find again every time.
        """
        bar_widget = QWidget()
        bar = QHBoxLayout(bar_widget)
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        # ── the patch selector, Step1's, at the bar's left end ───────────
        #
        # Moved here from the `Preview Patch` box (user ruling, 2026-09-23):
        # a `Patch ▾` menu listing every patch, then at most
        # `PATCH_INLINE_BUTTONS` inline buttons -- the same control Step1
        # has over its picture. `_rebuild_patch_buttons` fills both.
        self._patch_menu_btn = QtWidgets.QToolButton()
        self._patch_menu_btn.setText("Patch")
        self._patch_menu_btn.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        self._patch_menu_btn.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self._patch_menu_btn.setFixedHeight(PATCH_BTN_H)
        from ..patch_strip import MENU_BUTTON_QSS
        self._patch_menu_btn.setProperty("ds", "ghost")
        self._patch_menu_btn.setStyleSheet(MENU_BUTTON_QSS)     # Step1's, the one definition
        self._patch_menu = QtWidgets.QMenu(self._patch_menu_btn)
        self._patch_menu.setMinimumWidth(patch_menu_width())
        self._patch_menu_btn.setMenu(self._patch_menu)
        self._patch_menu_btn.setEnabled(False)
        self._patch_menu_btn.setToolTip("No patches yet")
        self._patch_menu_actions = []
        bar.addWidget(self._patch_menu_btn)
        self._patch_buttons_row = QHBoxLayout()
        self._patch_buttons_row.setSpacing(PATCH_BTN_SPACING)
        bar.addLayout(self._patch_buttons_row)
        bar.addSpacing(8)

        # ── the method switch, on top of the image it changes ───────────
        #
        # A PREVIEW, and nothing else: Original serves raw pixels, TopHat and
        # cuCIM are computed on the fly for the viewport with the channel's
        # current parameters. Nothing is written, no channel becomes
        # "computed", and no checkbox or Method combo is consulted -- every
        # marker channel can be looked at corrected before deciding whether
        # to correct it, which is the whole point of a full-image-first page.
        # one-of-N in the theme's "seg" (ruling 4: checked = active grey)
        self._full_method_group = QButtonGroup(self)
        self._full_method_group.setExclusive(True)
        self._full_method_buttons = {}
        for source in FULL_IMAGE_SOURCES:
            label = FULL_IMAGE_SOURCE_LABELS[source]
            btn_m = QPushButton(label)
            btn_m.setCheckable(True)
            theme_widgets.button(btn_m, "seg", "padding:2px 10px;padding-left:9px;font-size:10px;border-radius:0px;")
            btn_m.setStyleSheet(btn_m.styleSheet() + "QPushButton:checked{font-weight:bold;}")
            btn_m.setToolTip(FULL_IMAGE_SOURCE_TIPS[source])
            btn_m.clicked.connect(
                lambda _checked, src=source: self._on_full_method_clicked(src))
            self._full_method_group.addButton(btn_m)
            self._full_method_buttons[source] = btn_m
            bar.addWidget(btn_m)
        self._full_method_buttons["original"].setChecked(True)

        # The correction of a COARSE pyramid level is not the correction of
        # level 0 -- the structuring element / sigma is scaled with the
        # level, so the background it removes is a different background. The
        # preview is still worth looking at; it just must not be mistaken
        # for the result Save would write.

        # ── the DRIFT-FREE mode switch ──────────────────────────────────
        #
        # A right-click means "compare HERE": the point under the cursor
        # becomes the panels' centre, so the view moves -- by design, and
        # by exactly the offset between the cursor and the centre. Leaving
        # adopts the panels' current camera, so it moves back by whatever
        # the panels were moved by. Both are right, and together they mean
        # that holding the mouse still off-centre and right-clicking over
        # and over WALKS the view: each entry re-centres on a point that
        # the previous entry moved under the cursor. That is not a bug to
        # be compensated away -- it is what "compare here" says.
        #
        # So this button is the other gesture, the one that has no "here"
        # in it: compare the CENTRE, come back to the CENTRE. It never
        # reads the mouse. It is not a second camera state machine either
        # -- it calls the same `_enter_compare_mode` / `_exit_compare_mode`
        # the right-click and Esc call, with no point, and entering with no
        # point already means "the middle of the view".
        self._btn_full_fit = QPushButton("⤢ Fit whole slide")
        self._btn_full_fit.setToolTip(
            "Reset THIS view to the whole slide. Separate from going back "
            "to the comparison.")
        theme_widgets.button(self._btn_full_fit, "ghost", "padding:2px 8px;font-size:10px;")
        self._btn_full_fit.clicked.connect(self._fit_full_image)
        bar.addWidget(self._btn_full_fit)

        # The two LAYER toggles share one style with an explicit :checked
        # rule. `btn_style` has none, and under it a checked and an
        # unchecked button were pixel-identical -- measured on a live
        # session where both layers had been switched off and the viewer
        # was a black canvas with two buttons that looked switched on. The
        # glyph changes too (● on / ○ off, see `_set_layer_toggle_text`),
        # so the state is readable without relying on colour alone.
        # on / off in the theme's "toggle" (ruling 4: checked = active grey,
        # not green; the glyph ● / ○ still says the state without colour)
        # Marker on/off. A checkable button rather than a menu entry: it is
        # a two-state thing the user flips while looking at the image.
        self._btn_full_marker = QPushButton("● Marker")
        self._btn_full_marker.setCheckable(True)
        self._btn_full_marker.setChecked(True)
        self._btn_full_marker.setToolTip(
            "Show or hide the marker channel in the full image. Hiding is "
            "display-only: the tiles stay loaded, so turning it back on is "
            "instant and reads nothing.")
        theme_widgets.button(self._btn_full_marker, "toggle", "padding:2px 8px;font-size:10px;")
        self._btn_full_marker.setStyleSheet(self._btn_full_marker.styleSheet() + "QPushButton:checked{font-weight:bold;}")
        self._btn_full_marker.toggled.connect(self._on_full_marker_toggled)
        bar.addWidget(self._btn_full_marker)

        # Nucleus overlay on/off. Separate from the marker switch on
        # purpose: the two layers are added together, so either can be
        # looked at alone.
        self._btn_full_nucleus = QPushButton(
            ("● " if DAPI_LAYER_DEFAULT_ON else "○ ") + "DAPI")
        self._btn_full_nucleus.setCheckable(True)
        # Same default as the compare panels' holder: one state, both views.
        self._btn_full_nucleus.setChecked(DAPI_LAYER_DEFAULT_ON)
        theme_widgets.button(self._btn_full_nucleus, "toggle", "padding:2px 8px;font-size:10px;")
        self._btn_full_nucleus.setStyleSheet(self._btn_full_nucleus.styleSheet() + "QPushButton:checked{font-weight:bold;}")
        self._btn_full_nucleus.toggled.connect(self._on_full_nucleus_toggled)
        # Enabled state and tooltip from the one place that decides them.
        self._update_full_nucleus_button()
        bar.addWidget(self._btn_full_nucleus)

        self._full_source_lbl = QLabel("—")
        self._full_source_lbl.setProperty("ds", "accent_caption")
        self._full_source_lbl.setStyleSheet("font-size:10px;")
        # What the label says about the SOURCE, kept apart from the hidden-
        # layer hint that `_update_full_source_label` may append to it.
        self._full_source_base_text = "—"
        # The caption gives way first when the row is short (it is cut, not
        # the patch blocks pushed into each other); the full text is its tooltip.
        self._full_source_lbl.setMinimumWidth(1)
        bar.addWidget(self._full_source_lbl)
        bar.addStretch(1)
        self._view_toolbar = bar_widget
        return bar_widget

    def _ensure_explore_tab(self):
        """Create the ONE Explore tab, on first use."""
        if self._explore_tab is not None:
            return self._explore_tab
        self._explore_tab = Step0ExploreTab(
            self, busy_probe=self.production_correction_busy)
        # The SAME answer the compare strip prepares from: one spec per
        # switchable channel, in the order the user sees them, with each
        # channel's live effective parameters. Both modes prepare the same
        # neighbourhood of the same slide, so a second provider would only
        # be a second way for the two to disagree.
        self._explore_tab.set_hot_specs_provider(self._compare_hot_specs)
        # S0-C: the compare strip is prepared once the full image is up and
        # still (a weak closure: see `_on_compare_camera`)
        def _prepare_ahead(_ref=weakref.ref(self)):
            page = _ref()
            if page is not None:
                page._watch_full_image_input()
                page._schedule_compare_ahead()
                callback = getattr(page, "roi_blocks_changed", None)
                if callable(callback):
                    callback()

        self._explore_tab.engine_first_picture.connect(_prepare_ahead)
        self._full_image_host.addWidget(self._explore_tab, stretch=1)
        # Catch up on the dataset: `set_dataset` may have run before this
        # existed. `ome_path` is None until a slide is loaded, which is
        # exactly the placeholder state the tab starts in anyway.
        if getattr(self, "ome_path", None):
            self._explore_tab.set_dataset(self.ome_path)
        return self._explore_tab

    def _full_image_selection(self, channel=None):
        """`(source, method, params)` for the full image right now.

        The parameters come from the provider's `effective_*` fields -- what
        a preview of that channel would actually use -- never from
        `_channel_params` or a default constant, so there is one answer to
        "what radius is this".

        The nucleus channel is excluded from correction, so it is SHOWN as
        Original whatever the chosen source is; `_full_image_source` keeps
        the user's choice, and moving to an ordinary channel goes back to
        it.
        """
        channel = channel or self.current_channel
        source = self._full_image_source
        if channel and channel == self.nucleus_channel:
            source = "original"
        method = FULL_IMAGE_METHOD[source]
        if method is None:
            return source, None, ()

        provider = self.preview_source_provider
        correction = provider.describe(channel)["correction"] if provider else {}
        key = ("effective_tophat_radius" if method == "tophat"
               else "effective_cucim_sigma")
        value = correction.get(key)
        if value is None:
            # No provider (a half-built page) -- show Original rather than
            # inventing a radius.
            return "original", None, ()
        return source, method, (int(value),)

    def _describe_full_source(self, source, method, params):
        if method is None:
            label = "Original"
        elif method == "tophat":
            label = f"Top-hat radius {params[0]}"
        else:
            label = f"cuCIM sigma {params[0]}"
        if (self.current_channel
                and self.current_channel == self.nucleus_channel
                and self._full_image_source != "original"):
            label += "  (nucleus is excluded from correction)"
        return f"{self.current_channel or '—'} · {label}"

    def _full_image_tint(self, channel=None):
        """The colour the full image should draw `channel` in.

        THE SAME source the compare panels use -- `_channel_colors`, with
        `_marker_color` as the fallback -- so a channel looks the same in
        both places and there is one answer to "what colour is this
        channel". Returns None when there is no channel to colour.
        """
        channel = channel or self.current_channel
        if not channel:
            return None
        return self._channel_color(channel)

    def _on_full_marker_toggled(self, checked):
        """Marker layer on/off, applied to the live stack only.

        Nothing is rebuilt and nothing is requested: the controller fades
        its layers, the tiles stay pooled and cached. If no stack exists
        the button state is simply remembered for the next build.
        """
        self._set_layer_toggle_text(self._btn_full_marker, "Marker", checked)
        # ...and the ANSWER, for every other view of it. A click here is the
        # selected channel's display visibility, the same fact the row's
        # checkbox carries -- and the live stack is told by
        # `_sync_marker_layer_views`, once, from that answer. Telling it here
        # as well drew the same switch twice for one click.
        self._on_marker_visibility_toggled(checked)
        self._update_full_source_label()

    def _apply_full_image_display(self, stack):
        """Give a stack the current channel's and the nucleus channel's
        display mapping -- the same numbers the compare panels use. A
        freshly built stack otherwise shows its own percentile seed."""
        if stack is None:
            return
        ch = self.current_channel
        set_marker = getattr(getattr(stack, "controller", None), "set_display_mapping", None)
        if ch and set_marker is not None:
            lo, hi, gamma = self.display_window(ch)
            set_marker(lo, hi, gamma, channel=ch)
        overlay = getattr(stack, "overlay", None)
        set_nuc = getattr(overlay, "set_display_mapping", None)
        # A hidden overlay gets no mapping: asking for one seeds the nucleus
        # channel's window from the WHOLE SLIDE (a ~165 ms pyramid read) on
        # the GUI thread, for a layer that is drawing nothing. Turning the
        # layer back on applies it then -- see `_on_full_nucleus_toggled`.
        if (set_nuc is not None and self.nucleus_channel
                and self._nucleus_layer_visible()):
            lo, hi, gamma = self.display_window(self.nucleus_channel)
            set_nuc(lo, hi, gamma)

    @staticmethod
    def _set_layer_toggle_text(button, name, checked):
        """● when the layer is on, ○ when it is off. The stylesheet's
        :checked rule carries the same information in colour; the glyph
        makes it legible without it."""
        button.setText(("● " if checked else "○ ") + name)

    def _hidden_full_layers(self):
        """Names of the full-image layers whose toggle is OFF."""
        hidden = []
        marker = getattr(self, "_btn_full_marker", None)
        if marker is not None and not marker.isChecked():
            hidden.append("Marker")
        nucleus = getattr(self, "_btn_full_nucleus", None)
        if (nucleus is not None and not nucleus.isChecked()
                and not self._showing_nucleus()):
            # While DAPI IS the picture the layer is not hidden -- it is the
            # only thing on screen -- so saying "(DAPI hidden)" over it would
            # be describing the overlay while the user looks at the channel.
            hidden.append("DAPI")
        return hidden

    def _update_full_source_label(self, source=None, method=None, params=()):
        """The toolbar label: what is shown, and -- when a layer toggle is
        off -- which layers are hidden.

        The second part exists because of what a viewer with both layers
        off looks like: a black canvas. Without a word about it that reads
        as "nothing loaded", and the user reaches for Reopen, which
        rebuilds the stack and shows the same black canvas again.
        """
        lbl = getattr(self, "_full_source_lbl", None)
        if lbl is None:
            return
        if method is None and params == () and source is None:
            base = self._full_source_base_text
        else:
            base = self._describe_full_source(source, method, params)
            self._full_source_base_text = base
        hidden = self._hidden_full_layers()
        if len(hidden) == 2:
            base += "   ⚠ both layers hidden -- switch Marker or DAPI on"
        elif hidden:
            base += f"   ({hidden[0]} hidden)"
        lbl.setText(base)
        lbl.setToolTip(base)

    def _full_image_nucleus_args(self):
        """The nucleus overlay's construction arguments, or `{}` when this
        dataset has no nucleus channel to overlay.

        The colour is `_nuc_color` -- the same one the compare panels
        composite the nucleus with, so the two views agree.
        """
        nucleus = self.nucleus_channel
        if not nucleus:
            return {}
        return {
            "nucleus_channel": nucleus,
            "nucleus_tint": getattr(self, "_nuc_color", (0.0, 0.5, 1.0)),
            # The switch, for the same reason as `_show_full_image`: the
            # stack builder sets suppression itself, from the channel.
            "nucleus_enabled": self._nucleus_layer_visible(),
        }

    def _full_image_overlay(self):
        """The live nucleus overlay, or None when no stack holds one."""
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        return getattr(stack, "overlay", None) if stack is not None else None

    def _on_full_nucleus_toggled(self, checked):
        """Nucleus layer on/off on the live stack.

        Turning it OFF also stops its requests -- an overlay nobody is
        looking at must not keep the IO workers busy -- and turning it back
        ON resumes from the viewer's CURRENT viewport, so no pan is needed
        to get pixels back.
        """
        self._set_layer_toggle_text(self._btn_full_nucleus, "DAPI", checked)
        self._update_full_source_label()
        # THE ANSWER, not the widgets: the row's checkbox and the compare
        # panels' holder are moved by `_on_shared_visibility_changed`, from
        # the one place the answer lives.
        self._on_nucleus_visibility_toggled(checked)
        overlay = self._full_image_overlay()
        if overlay is None:
            return
        explore_tab = self._explore_tab
        overlay.set_enabled(bool(checked),
                            host=explore_tab.stack.controller)
        if checked:
            # The mapping was skipped while the layer was hidden; give it now,
            # before the first tile of it is painted.
            self._apply_full_image_display(explore_tab.stack)

    # -- the compare mode -------------------------------------------------
    #
    # ONE viewing area, two exclusive modes. A right-click on the full image
    # replaces it with THREE tile viewers of the same slide -- Original,
    # TopHat and cuCIM of the current channel -- centred on the point that
    # was clicked and at the full image's own magnification. A right-click
    # or Esc in the panels puts the image back.
    #
    # The panels are the full image's own engine, three times: the same
    # `ExploreView` + `ExploreController`, the same pyramid levels, tile
    # pools, raw level+1 underlay, corrected floor, occlusion culling and
    # smooth transform. So they pan and zoom over the WHOLE slide, they can
    # be jumped anywhere on it from the Tissue Navigator, and they refine
    # tile by tile -- there is never a moment where the whole frame is wrong
    # and never a moment where the whole frame changes at once.
    #
    # That is the property being bought, and it is why this is not a crop.
    # A crop is one array of one region at one pyramid level: it cannot be
    # panned out of, a zoom has to re-cut it, and the re-cut can only be
    # swapped in as a whole frame -- which is the blur-then-POP, the black
    # frames and the tearing between panels that two previous designs were
    # rejected for.
    #
    # `CompareStrip` (ui/step0/compare_strip.py) owns the three stacks over
    # ONE backend -- one provider, one raw cache, one corrected cache, one
    # `CorrectionCompute`, one `TileScheduler` and one `SharedOverviewStore`
    # -- and links the three cameras as a centre and a scale. This page owns
    # when it is built, where it opens, what it is showing and who has the
    # GPU.
    def _compare_mode(self):
        """True when the compare panels ARE the viewing area right now.

        Exclusive with the full image by construction: they are the two
        pages of one stack, so this is also "the full image is not on
        screen".
        """
        area = getattr(self, "_view_area", None)
        return area is not None and area.currentIndex() == self._VIEW_COMPARE

    def _set_compare_mode(self, on):
        """Switch the viewing area between the full image and the panels.

        Cheap in both directions and it rebuilds nothing. Neither side is
        torn down: they are two pages of one stack, so the full image keeps
        its tile pools and its camera and the panels keep theirs.

        This only moves the page. Nothing here decides what is on screen:
        `_enter_compare_mode` builds the strip BEFORE calling this, so the
        panels are never shown empty, and the camera is applied after, from
        each panel's own real width.
        """
        area = getattr(self, "_view_area", None)
        if area is None:
            return
        on = bool(on)
        if area.currentIndex() == (self._VIEW_COMPARE if on
                                   else self._VIEW_FULL):
            return
        area.setCurrentIndex(self._VIEW_COMPARE if on else self._VIEW_FULL)
        # The method switch drives the full image; greyed while the panels
        # are up, live again on the way back.
        self._update_full_method_buttons()
        # ...and the one mode button is named after where it goes, so it
        # is renamed by the page change itself -- here, the ONE place the
        # page changes -- rather than by each of the callers that cause it.
        # And the thumbnail's viewport rectangle changes subject with the
        # mode, in both directions.
        self._update_full_image_view_rect()

    def _exit_compare_mode(self):
        """Back to the full image, AT THE PANELS' CAMERA.

        The product rule, in the user's words: right-clicking at P opens
        the panels centred on P, so leaving without moving puts the full
        image back centred on P; move the panels to Q and leaving puts it
        on Q; and the magnification you were comparing at is the
        magnification you come back to. The full image is three times as
        wide as one panel, so at that same magnification it simply shows
        more of the surroundings -- which is exactly what "go back and look
        around" should do.

        This used to be a DELTA: save the full image's camera on the way
        in, and on the way out add `(compare_now - P)` to its centre and
        `(compare_scale_now / entry_scale)` to its scale. The two agree
        while nothing moves and disagree the moment anything does, and the
        disagreement is the wrong way round -- pan the panels to Q and the
        delta version comes back centred on `old_centre + (Q - P)`, which
        is the point the user was looking at only if they had never
        right-clicked away from the centre in the first place.

        The entry camera survives as a FALLBACK and nothing more: a page
        whose panels never got a camera (a build that failed, a flip on a
        page that has never compared) must still come back to something,
        and coming back to where it was is the only defensible answer.
        """
        if not self._compare_mode():
            return False
        camera = self._returning_full_camera()
        # The entry reading belongs to ONE compare session. Cleared here, so
        # a later session that never records one (a build that failed) can
        # never be judged "unmoved" against the previous session's panels.
        self._compare_entry_panel_camera = None
        self._hand_gpu_to_full_image()
        self._set_compare_mode(False)
        # The channel the user settled on while comparing, applied ONCE and
        # BEFORE the camera. `_show_full_image` leaves the camera where it
        # is, so doing it first means the one repaint this handler produces
        # already has both the right channel and the right place -- there
        # is no frame showing the new channel at the old position.
        self._sync_deferred_full_image_channel()
        if camera is not None:
            self._apply_full_image_camera(*camera)
        # The full image is the view again, so the thumbnail's rectangle is
        # its viewport again -- and it is the one the camera has just been
        # moved to, not the one it had before.
        self._update_full_image_view_rect()
        return True

    def _returning_full_camera(self):
        """The camera the full image takes on the way out of compare mode,
        as `(cx, cy, scale)`, or None when there is nothing to restore.

        The panels' own camera, directly -- see `_exit_compare_mode`. A
        centre and a scale and not a rectangle, because the full image is
        three times as wide as one panel and a rectangle handed between the
        two would be reshaped by one of the aspect locks.

        ...UNLESS the user never moved them (user ruling, 2026-09-21).
        "Compare here" puts the panels on the point under the cursor, so a
        right-click at a fixed screen pixel names a DIFFERENT world point
        every round -- and carrying that point back to the full image made
        repeated round trips walk the view across the slide. Measured on the
        real widget stack, ten rounds at one fixed pixel
        (`2026-09-21_g3_2b_4b12_3b_camera.json`): a constant
        `(-334, -115)` screen pixels per round, which is exactly the
        pointer's offset from the centre of the viewport, while every other
        seam -- entry landing on the click point, the panels between entry
        and exit, the exit's application, the layout settle -- measured
        **0.000000** screen pixels.

        So the question is only whether the panels moved:

        * they did not -- the user just looked at this spot and came back,
          so the full image goes back to where it was;
        * they did -- a pan, a zoom, a Patch or a Tissue landing -- so the
          full image adopts the panels, exactly as before.

        "Did they move" is asked in SCREEN space, against the panels' own
        read-back at entry, with a one-screen-pixel budget for integer
        pixel and floating point quantisation. Not a level-0 tolerance: the
        same level-0 distance is a different gesture at different
        magnifications.
        """
        now = self._compare_camera()
        if now is not None:
            cx, cy, scale = (float(v) for v in now)
            if scale > 0 and math.isfinite(scale):
                if self._compare_camera_unmoved_since_entry((cx, cy, scale)):
                    saved = getattr(self, "_compare_entry_full_camera", None)
                    if saved is not None:
                        return tuple(float(v) for v in saved)
                return (cx, cy, scale)
        saved = getattr(self, "_compare_entry_full_camera", None)
        if saved is None:
            return None
        return tuple(float(v) for v in saved)

    #: A centre this far from the entry centre, ON SCREEN, is quantisation
    #: rather than a gesture: a pointer names an integer pixel and the
    #: mapping resolves that pixel's corner.
    _COMPARE_UNMOVED_SCREEN_PX = 1.0
    #: ...and a magnification this close is the same magnification. A real
    #: wheel step is orders of magnitude bigger than this.
    _COMPARE_UNMOVED_SCALE_REL = 1e-6

    def _compare_camera_unmoved_since_entry(self, now):
        """Is `now` the camera the panels were given when compare opened?

        False whenever there is nothing to compare against, so a page with
        no entry reading behaves exactly as it did before this existed.
        """
        entry = getattr(self, "_compare_entry_panel_camera", None)
        if entry is None or now is None:
            return False
        try:
            ex, ey, escale = (float(v) for v in entry)
            cx, cy, scale = (float(v) for v in now)
        except (TypeError, ValueError):
            return False
        if not (escale > 0 and scale > 0
                and math.isfinite(escale) and math.isfinite(scale)):
            return False
        # SCALE FIRST: a zoom about an unchanged centre moves no centre at
        # all, and calling that "unmoved" would throw the user's zoom away.
        if abs(scale - escale) > self._COMPARE_UNMOVED_SCALE_REL * escale:
            return False
        # The centre difference as the user would see it, in screen pixels.
        budget = self._COMPARE_UNMOVED_SCREEN_PX
        return (abs(cx - ex) * scale <= budget
                and abs(cy - ey) * scale <= budget)

    def _apply_full_image_view_rect(self, rect):
        """Put level-0 `(x, y, w, h)` on the full image's camera.

        Through the controller's `set_view_rect_l0`, which sets both axes
        independently (nothing is re-fitted) AND does everything a camera
        move owes the tile engine: the range-changed path runs, so the tiles
        for where it has landed are asked for in the same turn.
        """
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None) if explore_tab else None
        setter = getattr(getattr(stack, "controller", None),
                         "set_view_rect_l0", None)
        if not callable(setter):
            return False
        try:
            setter(*(float(v) for v in rect))
        except Exception:                                   # noqa: BLE001
            return False
        return True

    def _on_compare_escape(self):
        self._exit_compare_mode()

    @staticmethod
    def _is_compare_exit_event(event):
        """True for the two gestures that leave compare mode: a right-click
        and Esc."""
        kind = event.type()
        if kind == QtCore.QEvent.MouseButtonPress:
            return event.button() == Qt.RightButton
        if kind == QtCore.QEvent.KeyPress:
            return event.key() == Qt.Key_Escape
        return False

    def eventFilter(self, obj, event):
        """A right-click (or Esc) in the compare area returns to the image.

        The same gesture in both directions -- right-click the image to
        compare this spot, right-click the comparison to go back -- so the
        way out is where the hand already is. Consumed here so nothing
        underneath sees a stray press: on the graphics view's viewport this
        is also what stops the press reaching a pyqtgraph ViewBox, which
        would accept it and swallow the gesture.
        """
        if obj is self._view_toolbar.parentWidget():
            if event.type() == QtCore.QEvent.Resize:
                QTimer.singleShot(0, self._fit_patch_buttons)
            return super().eventFilter(obj, event)
        if self._compare_mode() and self._is_compare_exit_event(event):
            self._exit_compare_mode()
            return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event):
        """Esc leaves compare mode, wherever the focus happens to be.

        Handled here rather than by a QShortcut: a shortcut has to be
        connected to something, and a bound method of this page closes a
        Python reference cycle through sip that the between-test
        `gc.collect()` then walks into.
        """
        if self._compare_mode() and event.key() == Qt.Key_Escape:
            self._exit_compare_mode()
            event.accept()
            return
        super().keyPressEvent(event)

    def _on_compare_nucleus_toggled(self):
        """The DAPI checkbox drives the panels as it drives the full image.

        One switch, one picture, in both modes and in all three panels. Each
        panel has its own `RawOverlayLayer`, so this is the same
        enable/suppress pair the full image uses -- the switch is the user's
        and suppression is "the marker IS this channel".
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None and strip.built:
            strip.set_nucleus_enabled(self._nucleus_layer_visible())
            strip.set_nucleus_suppressed(
                bool(self.nucleus_channel)
                and self.nucleus_channel == self.current_channel)
        self._refresh_preview_display(keep_zoom=True)

    # -- entering and leaving ---------------------------------------------
    #
    # A right-click on the full image at slide point P puts three tile
    # viewers up, centred on P at the full image's own magnification. They
    # are cameras on the WHOLE slide: there is no region, nothing is cut,
    # and a pan or a zoom anywhere is served the way the full image serves
    # one -- tile by tile, over the coarser layers, with no frame that is
    # replaced as a whole.

    # The two pages of the ONE viewing area (`_view_area`), in the order
    # they are added.
    _VIEW_FULL = 0
    _VIEW_COMPARE = 1

    # What one compare panel is ASSUMED to measure before Qt has laid the
    # strip out -- a page that has never been shown, and the tests that
    # drive one. Only ever used to size the viewport the strip is first
    # built on; the moment there is real geometry, `panel_px` answers.
    _COMPARE_PANEL_FALLBACK_PX = 480.0

    def _full_image_view_box(self):
        """The full image's live pyqtgraph ViewBox, or None."""
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None) if explore_tab else None
        view = getattr(stack, "view", None)
        return getattr(view, "view_box", None)

    def _full_image_view_rect_l0(self):
        """The full image's visible rectangle as level-0 `(x, y, w, h)`, or
        None.

        Read straight off the ViewBox rather than from the controller's
        `_current_bbox`: this is the rectangle that has to come BACK
        untouched, so it is the one that gets saved.
        """
        vb = self._full_image_view_box()
        if vb is None:
            return None
        try:
            (vx0, vx1), (vy0, vy1) = vb.viewRange()
        except Exception:                                   # noqa: BLE001
            return None
        x0, x1, y0, y1 = (float(vx0), float(vx1), float(vy0), float(vy1))
        w, h = x1 - x0, y1 - y0
        if not (w > 0 and h > 0 and math.isfinite(w) and math.isfinite(h)):
            return None
        return (x0, y0, w, h)

    def _full_image_scale(self):
        """The full image's magnification: SCREEN PIXELS PER LEVEL-0 PIXEL.

        Asked of the ViewBox rather than computed from a widget size and a
        range, because `viewPixelSize` is the number pyqtgraph itself uses
        and it carries whatever device transform the graphics view has --
        which is what makes "the same scale" mean the same thing in two
        different widgets. `CompareStrip.camera` measures the panels the
        same way, so the two numbers this page compares are the same
        measurement and not two conventions that agree by luck.
        """
        vb = self._full_image_view_box()
        if vb is None:
            return None
        try:
            per_pixel = float(vb.viewPixelSize()[0])
        except Exception:                                   # noqa: BLE001
            return None
        if not (per_pixel > 0 and math.isfinite(per_pixel)):
            return None
        return 1.0 / per_pixel

    def _full_image_camera(self):
        """The full image's camera as `(cx, cy, scale)`, or None.

        `(cx, cy)` is the centre of what is on screen, in level-0 slide
        coordinates, and `scale` is screen pixels per level-0 pixel -- the
        two numbers a view IS, independent of the shape of the widget
        showing it. That independence is the whole point: the compare panels
        are a third the width of the full image, so a RECTANGLE cannot be
        handed between them without one of the two aspect locks reshaping it
        and, cycle after cycle, walking the view away from where it started.
        A centre and a scale survive the trip unchanged.
        """
        rect = self._full_image_view_rect_l0()
        scale = self._full_image_scale()
        if rect is None or scale is None:
            return None
        x, y, w, h = rect
        return (x + w / 2.0, y + h / 2.0, scale)

    def _apply_full_image_camera(self, cx, cy, scale):
        """Put centre `(cx, cy)` at `scale` on the full image.

        The rectangle is solved for the full image's OWN widget aspect --
        width_px/scale by height_px/scale -- so the aspect-locked ViewBox
        has nothing left to fix and honours it exactly. Handing it the
        panels' rectangle instead would make it fit that rectangle, which is
        a different scale and, after the widening, a different centre.
        """
        vb = self._full_image_view_box()
        if vb is None or not (scale > 0 and math.isfinite(scale)):
            return False
        try:
            w_px, h_px = float(vb.width()), float(vb.height())
        except Exception:                                   # noqa: BLE001
            return False
        if not (w_px > 0 and h_px > 0):
            return False
        w, h = w_px / float(scale), h_px / float(scale)
        return self._apply_full_image_view_rect(
            (cx - w / 2.0, cy - h / 2.0, w, h))

    # ── the shared camera port (C4.5a) ────────────────────────────────
    #
    # Step0 and Step1 are two pictures of one slide, and the user's place on
    # it is shared. These are THIN wrappers over the camera this page already
    # computes: no second coordinate algorithm, no second camera state, and
    # whichever of the two Step0 views is on screen is the one they read and
    # write.
    def current_camera_snapshot(self):
        """`(cx, cy, scale)` of the view that is ON SCREEN, or None.

        The compare panels while they are up -- they are the view then, and
        the full image behind them is a picture of where the user WAS.
        """
        if self._compare_mode() and getattr(self, "_compare_opened", False):
            return self._compare_camera()
        return self._full_image_camera()

    def apply_camera_snapshot(self, cx, cy, scale):
        """Put the shared centre and scale on whichever view is on screen.

        Through the same entries the page's own gestures use, so the tiles
        for where it is going are asked for in the same turn -- no bare
        `setRange` behind the controller's back.
        """
        if self._compare_mode() and getattr(self, "_compare_opened", False):
            return bool(self._apply_compare_camera(cx, cy, scale))
        return bool(self._apply_full_image_camera(cx, cy, scale))

    def publish_camera(self, reason="", jump=False):
        """Tell the window where this page is looking, if anyone is listening.

        A plain callable set by the owner (`camera_sink`), not a signal and
        not a bus: one writer, one reader, and nothing to unsubscribe from
        when the page dies. Block A7: called only for a USER navigation
        (drag / wheel) or, with `jump=True`, an explicit command (Navigator,
        patch, Fit, compare entry, the first fit after a Load) -- which go
        to `camera_jump_sink` when the window wires one.
        """
        jump_sink = getattr(self, "camera_jump_sink", None)
        sink = jump_sink if jump and jump_sink is not None else getattr(self, "camera_sink", None)
        if sink is None:
            return False
        camera = self.current_camera_snapshot()
        if camera is None:
            return False
        # (False only when the window refused it -- e.g. Step0 not on screen)
        return sink(camera, reason) is not False

    RELAYOUT_REASON = "step0-load-relayout"

    def _republish_load_seed(self):
        """W2g (user report 2026-11-15): the first fit after a Load is
        published while the window is still being laid out (0.231 screen
        px per pixel on the laptop), and the ViewBox's resize then re-fits
        the slide to the final size (0.256) -- which nobody wrote. Entering
        Step 0.5 put the user at the stale 0.231 and Step0 followed: a
        zoom-out on the first visit of a window only. A resize offers the
        fit on screen; the window takes it only while the load's fit is
        still the last thing ANY step wrote (`MainWindow._camera_write`)."""
        self.publish_camera(self.RELAYOUT_REASON, jump=True)

    def _compare_camera(self):
        """The three panels' shared camera as `(cx, cy, scale)`, or None.

        Read off the FIRST panel -- they are one camera, so any of them
        would do, and this is the one every "where are the panels looking"
        question on this page is answered from.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        return strip.camera(0) if strip is not None else None

    def _apply_compare_camera(self, cx, cy, scale):
        """Put centre `(cx, cy)` at `scale` on all three panels.

        Delegated to the strip, which solves the rectangle PER PANEL -- they
        are aspect-locked columns of one layout whose widths differ by a
        pixel or two, so one rectangle would be reshaped differently in each
        of them -- and moves each controller through `set_view_rect_l0`, so
        the tiles for where they are going are asked for in the same turn.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None:
            return False
        # The dashed rectangle follows through `camera_changed`, which
        # `set_camera` emits. Redrawing it here as well would be the same
        # rectangle computed twice for one move.
        return strip.set_camera(cx, cy, scale)

    def _compare_panel_px(self):
        """One compare panel's size in screen pixels, as `(w, h)`."""
        strip = getattr(self, "_compare_strip_widget", None)
        size = strip.panel_px(0) if strip is not None else None
        if size is not None:
            return size
        return (self._COMPARE_PANEL_FALLBACK_PX,
                self._COMPARE_PANEL_FALLBACK_PX)

    def _slide_shape_l0(self):
        """The slide's level-0 `(height, width)`, or None."""
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None) if explore_tab else None
        provider = getattr(stack, "provider", None)
        if provider is None:
            return None
        try:
            h0, w0 = provider.level_shape(0)
        except Exception:                                   # noqa: BLE001
            return None
        return (int(h0), int(w0))

    def _effective_correction_params(self, channel):
        """`(tophat_radius, cucim_sigma)` for `channel` -- the numbers a
        preview of it would use, from the provider's `effective_*` fields,
        with the global sliders as the fallback for a half-built page."""
        provider = getattr(self, "preview_source_provider", None)
        radius, sigma = None, None
        if provider is not None:
            try:
                correction = provider.describe(channel)["correction"]
                radius = correction.get("effective_tophat_radius")
                sigma = correction.get("effective_cucim_sigma")
            except Exception:                               # noqa: BLE001
                radius = sigma = None
        if radius is None:
            radius = self._tophat_slider.value()
        if sigma is None:
            sigma = self._cucim_slider.value()
        return int(radius), int(sigma)

    def _connect_full_image_right_click(self, stack):
        """Once per stack: a right-click on the image opens the panels."""
        if stack is None or getattr(stack, "_compare_entry_connected", False):
            return
        try:
            stack.view.sigRightClicked.connect(self._on_full_image_right_click)
        except (AttributeError, RuntimeError, TypeError):
            return
        stack._compare_entry_connected = True

    def _on_full_image_right_click(self, x_l0=None, y_l0=None):
        """A right-click on the full image at slide point P opens the panels
        on the region around P.

        P is the point under the cursor, in level-0 slide coordinates, which
        is what `ExploreView.sigRightClicked` carries. It is BOTH the
        trigger and the centre -- "compare THIS spot" is what the gesture
        means.

        Doc-only note on what happens to the camera, because this docstring
        used to describe a design that is gone: it claimed the panels were
        "a picture of a region" and that the way out "restores the saved
        rectangle". Neither is true. The panels are a camera on the same
        slide the full image is a camera on, and the round trip is a centre
        and a scale:

        * right-click at P: the panels open centred on P, at the full
          image's magnification at that moment;
        * move the panels to Q and leave: the full image comes back centred
          on Q, taking the panels' CURRENT camera;
        * `_compare_entry_full_camera`, saved on the way in, is only the
          fallback for a way out that has no panels' camera to read.

        So P does move something that comes back -- deliberately. Nothing
        here is a camera change; see `_enter_compare_mode` and
        `_exit_compare_mode` for the code that makes it.
        """
        self._enter_compare_mode(x_l0, y_l0)

    def _enter_compare_mode(self, x_l0=None, y_l0=None, _laid_out=None):
        """Put the three tile viewers up, centred on `(x_l0, y_l0)`.

        BUILT FIRST, SWITCHED AFTER: the compare page has nothing on it
        until the three stacks exist, so switching to it first is a blank
        page for as long as the build takes. `_laid_out` is the one yielded
        turn that gets the "Preparing Compare…" badge painted over the full
        image before the build begins; it carries the camera measured
        BEFORE the yield, and every later call, already in compare mode,
        runs straight through. There is no timer in the common path and
        this one is a single `singleShot(0)`.

        The UI and the camera are finished here. Nothing waits for pixels:
        the controllers issue their first requests from `jump_to` and the
        picture fills in tile by tile, overview first, exactly as the full
        image's does.

        A pass that cannot open the strip puts the full image back rather
        than leaving the user in an empty comparison.
        """
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None) if explore_tab else None
        channel = self.current_channel
        if stack is None or not channel:
            return None
        busy = self.production_correction_busy()
        if busy:
            self._preview_status.setText(
                f"A {busy} run is using the GPU \u2014 compare not opened.")
            return None
        if not self._compare_mode() and _laid_out is None:
            camera = self._full_image_camera()
            if camera is None:
                return None
            # The FULL IMAGE STAYS ON SCREEN, with a badge over it, and the
            # turn is yielded so that badge is actually painted before the
            # strip is built. Switching first is what made a cold entry a
            # blank text page for two seconds: the compare page has nothing
            # on it until the three stacks exist, and building them takes
            # long enough to see.
            self._show_preparing_compare()
            QTimer.singleShot(0, lambda: self._enter_compare_mode(
                x_l0, y_l0, _laid_out=camera))
            return None
        # The camera measured BEFORE the switch, when there was one. A
        # hidden stack page keeps its geometry, so reading it afterwards
        # gives the same numbers -- but only the pre-switch read is
        # guaranteed to, and this is the one place the two modes hand a view
        # to each other.
        camera = (_laid_out if isinstance(_laid_out, tuple)
                  else self._full_image_camera())
        if camera is None:
            self._abort_compare_entry()
            return None
        cx, cy, scale = (float(v) for v in camera)
        # A right-click that carried no point -- a test, or a caller that
        # does not know where it was -- compares the middle of the view,
        # which is the only defensible answer.
        px = float(x_l0) if x_l0 is not None else cx
        py = float(y_l0) if y_l0 is not None else cy

        # BUILT FIRST, SWITCHED AFTER. The panels are only put up once
        # there is something on them; until then the user keeps looking at
        # the full image. On the cold path the strip has never been laid
        # out, so `_compare_panel_px` answers with its fallback and the
        # opening viewport is approximate -- which costs a handful of tile
        # requests and nothing else, because `_apply_compare_camera` below
        # re-solves each panel's rectangle from its REAL width the moment
        # the panels are on screen.
        strip = self._ensure_compare_strip(channel, (px, py), scale)
        if strip is None:
            self._abort_compare_entry()
            return None
        self._set_compare_mode(True)
        self._clear_preparing_compare()
        # Saved once the strip is up and BEFORE the panels are moved: the
        # fallback for a way out with no panels' camera to adopt.
        self._compare_entry_full_camera = (cx, cy, scale)
        self._hand_gpu_to_compare()
        # Neighbour preparation starts once compare HAS the GPU and never
        # before: the channel the user is looking at is what the panels owe
        # them, and a background channel must never be computed ahead of it.
        # `_hand_gpu_to_compare` is also what clears the suspended flag the
        # strip refuses to mount HOT under.
        strip.set_hot_specs_provider(self._compare_hot_specs)
        strip.start_hot()
        # The SAME scale, not a rectangle. The panels are a third as wide,
        # so at the full image's magnification each shows a third of the
        # geography -- which is the point of comparing, and the opposite of
        # shrinking the content threefold to fit the same ground in.
        self._compare_opened = True
        # PLACE, THEN RECORD: on a cold entry the panels are not laid out on
        # this turn (`QWidget.width()` is 0 until the page has been through
        # a layout), and `CompareStrip.set_camera` skips every panel it
        # cannot solve a rectangle for -- the entry camera was silently
        # dropped and the panels stayed at their fit (the thumbnail-sized
        # picture the user saw). The placement is retried on the next turns
        # until a panel has a size; the read-back and the publish happen
        # where it actually landed.
        self._place_compare_entry(px, py, scale, 0)
        # Block A7 (ruling 17): the right-click into compare is the user's
        # command -- one jump; leaving and the mirrored panels write nothing.
        self._connect_compare_user_ranges(strip)
        self._preview_status.setText(
            "Original | TopHat | cucim, one camera. Wheel to zoom, drag to "
            "pan; right-click, Esc or \u201cBack to full image\u201d returns "
            "to the full image.")
        self._refresh_preview_display(keep_zoom=True)
        self._update_compare_view_rect()
        return strip

    def _place_compare_entry(self, px, py, scale, attempt):
        """Put the entry camera on the panels, once they can hold it.

        The strip solves each panel's rectangle from that panel's own widget
        size, and a page that has only just been switched to has none yet.
        Retrying on the next event-loop turns (bounded) is what keeps a cold
        entry at the user's camera instead of the panels' fit; the read-back
        and the one camera publication belong to the turn it lands."""
        if not self._compare_mode():
            return
        strip = self._compare_strip_widget
        boxes = strip.view_boxes if strip is not None else []
        width = 0.0
        if boxes:
            try:
                width = float(boxes[0].width()) if boxes[0] is not None else 0.0
            except RuntimeError:                            # the C++ side is gone
                width = 0.0
        # ONLY A PANEL THAT CANNOT HOLD A CAMERA IS RETRIED. A panel with a
        # size takes the entry camera once -- retrying after that would fight
        # a gesture the user made in the meantime.
        if width > 0 and self._apply_compare_camera(px, py, scale):
            self._compare_entry_panel_camera = self._compare_camera()
            self.publish_camera("step0-compare-enter", jump=True)
            return
        if attempt < self._COMPARE_ENTRY_ATTEMPTS:
            QTimer.singleShot(0, lambda: self._place_compare_entry(px, py, scale, attempt + 1))

    #: Cold-entry placement turns: the page switch, the layout and the
    #: panels' first size all happen inside these.
    _COMPARE_ENTRY_ATTEMPTS = 8

    # -- "Preparing Compare..." -------------------------------------------
    #
    # A cold entry has to build three tile stacks, and building QWidgets
    # cannot leave the GUI thread. What CAN be arranged is what the user is
    # looking at while it happens, and the answer is not a blank page: it
    # is the picture that was already there, with a badge saying what is
    # going on. Measured on the real 59040x35520 slide the wait is 686 ms
    # cold (of which 426 ms is the build itself) and 174 ms warm; it was
    # 2050 ms of blank text page before the full image's overview store was
    # lent to the strip.

    _PREPARING_COMPARE_BADGE = "Preparing Compare…"

    def _full_image_view(self):
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None) if explore_tab else None
        return getattr(stack, "view", None)

    def _show_preparing_compare(self):
        """Say what is about to happen, over the image that is still up."""
        view = self._full_image_view()
        setter = getattr(view, "set_status_text", None)
        if callable(setter):
            setter(self._PREPARING_COMPARE_BADGE)
        self._preview_status.setText(
            "Preparing Compare… the full image stays up until the "
            "three panels have something on them.")

    def _clear_preparing_compare(self):
        """Take the badge down. Only ours: a badge somebody else put up --
        a production run's, or the compare-mode pause the hand-off is about
        to set -- must not be cleared by this."""
        view = self._full_image_view()
        label = getattr(view, "status_label", None)
        setter = getattr(view, "set_status_text", None)
        if not callable(setter):
            return
        try:
            mine = (label is not None and label.isVisible()
                    and label.text() == self._PREPARING_COMPARE_BADGE)
        except RuntimeError:
            return
        if mine:
            setter(None)

    def _abort_compare_entry(self):
        """A cold entry that could not be finished. The full image is still
        the view -- nothing was switched -- so this only has to take the
        badge down and say why."""
        self._clear_preparing_compare()
        self._exit_compare_mode()

    def _on_outside_roi_toggled(self, _checked):
        self._update_hidden_roi_masks()

    def _update_hidden_roi_masks(self, rois=None, hidden=None):
        if rois is not None:
            self._mask_rois = list(rois)
            self._mask_hidden = list(hidden or [])
        rois = getattr(self, "_mask_rois", [])
        hidden = getattr(self, "_mask_hidden", [])
        button = getattr(self, "_outside_roi", None)
        if button is None:
            return
        if not rois and not button.isChecked():
            button.blockSignals(True)
            button.setChecked(True)
            button.blockSignals(False)
        button.setEnabled(bool(rois))
        from ...qt import is_deleted
        overlays = [overlay for overlay in getattr(self, "_roi_mask_overlays", [])
                    if not is_deleted(overlay) and overlay._active]
        if not rois:
            for overlay in overlays:
                overlay.dispose()
            self._roi_mask_overlays = []
            return
        from .roi_mask_overlay import RoiMaskOverlay
        stack = getattr(getattr(self, "_explore_tab", None), "stack", None)
        full = getattr(stack, "view", None)
        if full is None:
            # Workspace visibility can be restored just before landing builds
            # the CPU view, which has no first-picture callback.
            def update_after_landing():
                stack = getattr(getattr(self, "_explore_tab", None), "stack", None)
                if getattr(stack, "view", None) is not None:
                    self._update_hidden_roi_masks()
            QTimer.singleShot(0, update_after_landing)
        strip = getattr(self, "_compare_strip_widget", None)
        views = [(full, full.graphics.viewport())] if full is not None else []
        if strip is not None:
            views.extend((view, strip.panes_widget) for view in strip.views)
        for overlay in overlays[:]:
            try:
                if not any(overlay._view is view for view, _parent in views):
                    overlay.dispose()
                    overlays.remove(overlay)
            except RuntimeError:
                overlays.remove(overlay)
        for view, parent in views:
            overlay = next((o for o in overlays if o._view is view), None)
            if overlay is None:
                overlay = RoiMaskOverlay(view, parent)
                overlays.append(overlay)
            overlay.set_masks(rois, hidden, button.isChecked())
        self._roi_mask_overlays = overlays

    def _ensure_compare_strip(self, channel, centre_l0, scale):
        """Build the three tile stacks on first use, then keep them.

        Opened on the region the click asked for rather than on the whole
        slide and jumped afterwards: `build_compare_stacks` applies the
        viewport once the overviews are installed, so the very first request
        batch is already for the pixels the user is waiting on.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None:
            return None
        explore_tab = getattr(self, "_explore_tab", None)
        stack_for_store = (getattr(explore_tab, "stack", None)
                           if explore_tab is not None else None)
        strip.set_dataset(self.ome_path)
        if strip.built:
            controllers = strip.controllers
            if controllers and controllers[0].channel != channel:
                strip.set_channel(channel,
                                  params_for=self._compare_params_for,
                                  tint=self._full_image_tint())
            self._update_hidden_roi_masks()
            return strip
        pw, ph = self._compare_panel_px()
        w = max(1, int(round(pw / scale))) if scale > 0 else 1024
        h = max(1, int(round(ph / scale))) if scale > 0 else 1024
        viewport = (int(round(centre_l0[1] - h / 2.0)),
                    int(round(centre_l0[0] - w / 2.0)), w, h)
        # The full image's overview store, LENT. See
        # `build_compare_stacks`: without it the first `load_overview` of
        # the strip re-read a whole pyramid level the full image was
        # already holding, synchronously, on the GUI thread -- 1110 ms of
        # the 1622 ms a cold entry cost, and the whole of the blank page
        # the user was looking at. The full image remains the owner; the
        # strip is torn down before it.
        built = strip.ensure_built(
            channel, params_for=self._compare_params_for,
            tint=self._full_image_tint(),
            nucleus=self._full_image_nucleus_args(),
            viewport_l0=viewport,
            overview_store=getattr(stack_for_store, "overview_store", None),
            # ...and its two tile LRUs, lent the same way (user ruling,
            # 2026-09-21). A `CorrectionKey` carries the source identity,
            # the channel, the method and the effective parameter, so a
            # corrected tile the full image already computed for this
            # viewport IS the answer the strip needs -- and the other way
            # round on the way back. The full image stays the owner; the
            # strip is torn down before it and never empties them.
            caches=getattr(stack_for_store, "caches", None),
            # ...and the corrected-floor cache, for the same reason: the
            # floor for this channel, method and parameters is already
            # computed, and recomputing it is what made entering compare
            # redraw a floor that was on screen a moment earlier.
            floor_cache=getattr(stack_for_store, "floor_cache", None))
        if built is None:
            self._preview_status.setText(
                "Compare could not be opened \u2014 the full image is "
                "unaffected.")
            return None
        self._update_hidden_roi_masks()
        self._connect_compare_right_click(strip)
        # ONE of the three. They share a store, so they are all woken by
        # the same read and all three would report the same record --
        # three connections would mean three page-level re-seeds for one
        # arrival.
        controllers = strip.controllers
        if controllers:
            self._connect_overview_seed(controllers[0], owner=strip)
        return strip

    #: S0-C: the compare strip is prepared ahead once the full image has
    #: been still this long -- after loading, a channel or a parameter
    #: change (Fable review 2026-10-30: never while the picture is moved)
    _COMPARE_AHEAD_QUIET_MS = 600
    #: ...and its steps (open, build, engine) this far apart
    _COMPARE_AHEAD_STEP_MS = 50

    def _schedule_compare_ahead(self):
        """(Re)start the wait before `_prepare_compare_ahead`."""
        if self._compare_mode():
            return
        timer = getattr(self, "_compare_ahead_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)

            def _fire(_ref=weakref.ref(self)):
                page = _ref()
                if page is not None:
                    page._prepare_compare_ahead()

            timer.timeout.connect(_fire)
            self._compare_ahead_timer = timer
        timer.start(self._COMPARE_AHEAD_QUIET_MS)

    def _watch_full_image_input(self):
        """The full image's camera moves postpone the preparation ahead and
        stop its paints (each is tens of ms on the GUI thread)."""
        explore_tab = getattr(self, "_explore_tab", None)
        controller = getattr(getattr(explore_tab, "stack", None), "controller", None)
        watched = getattr(self, "_ahead_watched", None)
        if controller is None or (watched is not None and watched() is controller):
            return

        def _moved(_kind=None, _snapshot=None, _ref=weakref.ref(self)):
            page = _ref()
            if page is not None:
                page._on_full_image_moved()

        controller.interaction_event.connect(_moved)
        self._ahead_watched = weakref.ref(controller)

    def _on_full_image_moved(self):
        if self._compare_mode():
            return
        strip = getattr(self, "_compare_strip_widget", None)
        timer = getattr(self, "_compare_ahead_timer", None)
        stopped = strip is not None and strip.stop_engine_ahead()
        opening = strip is not None and strip.opening_source
        between = getattr(self, "_compare_ahead_between", False)
        if stopped or opening or between or (timer is not None and timer.isActive()):
            self._schedule_compare_ahead()

    def _watch_compare_source(self, strip):
        """The slide opened ahead continues the preparation -- unless the
        full image moved meanwhile: the quiet wait then runs again."""
        if getattr(self, "_source_watched", None) is not None and self._source_watched() is strip:
            return

        def _ready(_ref=weakref.ref(self)):
            page = _ref()
            if page is None:
                return
            timer = getattr(page, "_compare_ahead_timer", None)
            if timer is None or not timer.isActive():
                page._prepare_compare_ahead()

        strip.source_ready.connect(_ready)
        self._source_watched = weakref.ref(strip)

    def _compare_ahead_size(self):
        """One compare panel's device size: the panels' own once they have
        been on screen, else a third of the full image's host."""
        strip = getattr(self, "_compare_strip_widget", None)
        size = (strip.panel_px(0) if strip is not None
                and getattr(self, "_compare_opened", False) else None)
        host = getattr(getattr(self._explore_tab, "engine", None), "host", None)
        if host is None:
            return None
        ratio = float(host.devicePixelRatioF()) or 1.0
        if size is not None:
            return (max(1, int(round(size[0] * ratio))), max(1, int(round(size[1] * ratio))))
        return (max(1, int(round(host.width() * ratio / 3.0))),
                max(1, int(round(host.height() * ratio))))

    def _prepare_compare_ahead(self):
        """S0-C (codex review 2026-10-30, a trial the user approved): once
        the full image is up and still (`_schedule_compare_ahead`), the
        compare strip is built, put away as on leaving compare, and its
        engine's three cores are made and painted off screen, so the first
        right-click is an entry like every later one (measured: 1.4 s the
        first time, 65 ms after). Again after a channel or a parameter
        chosen on the full image: the prepared cores switch to it.

        Built on the full image's view as it is now; the entry moves the
        panels to the right-click."""
        if self._compare_mode() or self.production_correction_busy():
            return
        strip = getattr(self, "_compare_strip_widget", None)
        channel = self.current_channel
        camera = self._full_image_camera()
        if strip is None or not channel or camera is None:
            return
        t0 = time.monotonic()
        cx, cy, scale = (float(v) for v in camera)
        built = strip.built
        if not built:
            # Fable 5b: one step per turn of the event loop, never the
            # whole ~1 s at once -- the slide is opened on a worker thread
            # first (`source_ready` comes back here), then the panels are
            # built, then (next turn) the engine is prepared
            strip.set_dataset(self.ome_path)
            self._watch_compare_source(strip)
            if strip.open_source_ahead():
                return
        if self._ensure_compare_strip(channel, (cx, cy), scale) is None:
            return
        if not built:
            strip.suspend("full image",
                          badge="Paused \u2014 the full image is on screen.",
                          wait=False)

            def _next(_ref=weakref.ref(self)):
                from ...qt import is_deleted
                page = _ref()
                if (page is None or is_deleted(page)
                        or not page._compare_ahead_between):
                    return
                page._compare_ahead_between = False
                # moved or chosen anew in between: the quiet wait decides
                # (codex r4 P2)
                timer = getattr(page, "_compare_ahead_timer", None)
                if timer is None or not timer.isActive():
                    page._prepare_compare_ahead()

            self._compare_ahead_between = True
            # not 0: a zero timer runs before the input and the paints
            # waiting, and the two steps measured as one block again
            QTimer.singleShot(self._COMPARE_AHEAD_STEP_MS, _next)
            perf_trace.mark("step0.compare_ahead_built",
                            ms=round((time.monotonic() - t0) * 1000.0))
            return
        size = self._compare_ahead_size()
        if size is None:
            return
        width, height = size
        # a preparation still running is for the selection before this one
        # (a parameter edit stops nothing else): started again, for this one
        strip.stop_engine_ahead()
        started = strip.prepare_engine_ahead(width, height)
        perf_trace.mark("step0.compare_ahead_start", built=not built, started=started,
                        ms=round((time.monotonic() - t0) * 1000.0), w=width, h=height)

    def _compare_params_for(self, source):
        """The parameter tuple panel `source` should show: the CURRENT
        channel row's numbers, the same ones the full image's own method
        buttons pass to `show_source`."""
        radius, sigma = self._effective_correction_params(self.current_channel)
        if source == "tophat":
            return (int(radius),)
        if source == "cucim":
            return (int(sigma),)
        return ()

    def _compare_hot_specs(self):
        """What the compare strip's neighbour preparation should prepare.

        One `ChannelCorrectionSpec` per SWITCHABLE channel, in the order of
        the channel list -- which is the order that makes "the channel above
        this one" mean anything. The nucleus row is dropped: it is a
        reference channel, selecting it never moves the panels (see
        `_on_channel_row_changed`), and a slot spent preparing it is a slot
        not spent on a channel the user can actually reach.

        The numbers come from `_effective_correction_params`, i.e. from the
        preview source provider's `effective_tophat_radius` /
        `effective_cucim_sigma`, which is the same single answer the panels
        themselves are rendered with (`_compare_params_for`). Reading the
        page's own last-known fields instead would let the two drift, and a
        prefetch that prepares parameters nothing will ask for is worse than
        no prefetch at all: it costs the GPU and delivers nothing.
        """
        from ...viewer.prefetch_policy import ChannelCorrectionSpec

        nucleus = self.nucleus_channel
        specs = []
        for channel in (getattr(self, "_channel_order", None) or ()):
            if not channel or channel == nucleus:
                continue
            radius, sigma = self._effective_correction_params(channel)
            specs.append(ChannelCorrectionSpec(channel=channel,
                                               tophat_radius=int(radius),
                                               cucim_sigma=int(sigma)))
        return specs

    def _connect_compare_right_click(self, strip):
        """Once per strip: a right-click in any of the three views goes back
        to the full image.

        The views take the press themselves -- `RightClickViewBox` accepts
        it -- so it never reaches the page's event filter, and each has to
        be connected. The slot ignores the coordinates: unlike the way in,
        the way out has no point to it.
        """
        if strip is None or getattr(strip, "_exit_connected", False):
            return
        for view in strip.views:
            try:
                view.sigRightClicked.connect(self._on_compare_right_click)
            except (AttributeError, RuntimeError, TypeError):
                return
        strip._exit_connected = True

    # -- who has the GPU --------------------------------------------------
    #
    # The two modes are never on screen together, and neither should be
    # computing tiles while the other is. Both directions are a SUSPEND, not
    # a teardown: `suspend_for_production` stops the timers, cancels the
    # generations, joins the floor threads and waits the scheduler idle,
    # while KEEPING the tile pools with their pixels, both caches, the
    # provider and the camera. So coming back is a re-issue for whatever is
    # missing from the current viewport rather than a rebuild -- re-entering
    # compare mode near where it was left is fast, and so is the full image
    # on the way out.

    def _hand_gpu_to_compare(self):
        """Compare mode is coming up: pause the full image, resume the
        strip."""
        explore_tab = getattr(self, "_explore_tab", None)
        controller = getattr(getattr(explore_tab, "stack", None),
                             "controller", None)
        if controller is not None and not controller.suspended:
            try:
                controller.suspend_for_production(
                    "compare mode",
                    badge="Paused \u2014 comparing. Right-click or Esc to "
                          "come back to the full image.")
            except Exception:                               # noqa: BLE001
                pass
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None:
            strip.resume()

    def _hand_gpu_to_full_image(self):
        """The full image is coming back: pause the strip, resume the
        image."""
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None:
            strip.suspend(
                "full image",
                badge="Paused \u2014 the full image is on screen.")
        explore_tab = getattr(self, "_explore_tab", None)
        controller = getattr(getattr(explore_tab, "stack", None),
                             "controller", None)
        if controller is not None and controller.suspended:
            try:
                controller.resume_from_production()
            except Exception:                               # noqa: BLE001
                pass

    def _sync_compare_params(self, method=None):
        """Re-select only the Compare method whose parameter was edited.

        Only once the strip has been built, and it does NOT touch the
        camera: a `set_selection` re-issues the visible tiles under the new
        parameter and the panels stay where they are. A page that has never
        been in compare mode has nothing to re-select, and building three
        tile stacks because somebody dragged a radius slider would be a
        strange thing for a slider to do.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None or not strip.built:
            return
        strip.set_params(self._compare_params_for, method=method)
        self._schedule_compare_ahead()          # S0-C: hidden, prepared again
        # Through the SAME coalescing entry as a channel change: dragging a
        # radius spinner is a stream of parameter edits exactly as clicking
        # down a marker list is a stream of channel changes, and a second
        # pending state for it would be a second thing that could be holding
        # the wrong answer.
        self._schedule_compare_metrics()

    def _sync_full_image_param(self, method=None):
        """Refresh an edited method only when it is the visible full-image layer.

        A parameter edit must not switch the user from TopHat to cuCIM (or
        vice versa). When the edited method is already on screen,
        ``show_source`` re-selects it on the existing camera and the ordinary
        tile scheduler recomputes that viewport. No patch is involved.
        """
        if self._compare_mode() or not self._full_image_visible():
            return False
        _source, visible_method, _params = self._full_image_selection()
        if method is not None and visible_method != method:
            return False
        self._show_full_image()
        return True

    def _sync_compare_to_channel(self):
        """A row click: all three panels move to the new channel together,
        each keeping its own method and taking that method's current
        parameter, and the colour and mapping follow.

        Together, in one turn, is the point. They share an overview store,
        so the first of the three reads the new channel's overview record
        and the other two install the same one -- one read for the switch,
        not three. The camera is untouched.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None or not strip.built:
            return
        channel = self.current_channel
        if not channel:
            return
        # The new channel's window and colour go in BEFORE its pixels. Both
        # are tagged with the channel, so nothing on screen changes here;
        # what it buys is that the panels already hold this channel's mapping
        # when `set_channel` installs its overview and swaps in its tiles.
        # Pushing them afterwards meant one publication where the pixels were
        # the new channel's and the window was still the previous channel's.
        self._preseed_compare_display(channel)
        strip.set_channel(channel, params_for=self._compare_params_for,
                          tint=self._full_image_tint())
        self._refresh_preview_display(keep_zoom=True)
        self._schedule_compare_ahead()          # S0-C: hidden, prepared again
        # The IMAGE switch above is the whole of what a row click owes the
        # user, and it is finished before this returns. The measurement is
        # not: it is planned here and runs once the clicking stops.
        self._schedule_compare_metrics()

    def _on_compare_right_click(self, _x_l0=None, _y_l0=None):
        self._exit_compare_mode()

    def _on_compare_camera_changed(self):
        """The panels' camera settled somewhere new.

        ONE notification for the whole change, from `CompareStrip`'s
        `camera_changed`, which the strip emits after it has mirrored the
        moved panel onto the other two. The mirroring itself is the strip's
        -- one camera across three views, guarded against re-entrancy where
        the signal is -- so what is left for the page is the one thing
        outside the strip that follows the panels: the viewport rectangle
        drawn on the Tissue Preview.

        Nothing was connected to this before, which is why the dashed
        rectangle was drawn once on entry and then never moved and never
        changed size: it was a picture of where the panels had STARTED.

        There is no settle and no refill any more. A range change on a tile
        viewer already issues its own requests, at its own level, and the
        coarser layers underneath stay up while the finer ones arrive -- the
        debounce existed to keep a whole-frame re-cut from firing once per
        mouse move, and there is no whole-frame re-cut left to fire.
        """
        if not self._compare_mode():
            return
        self._update_compare_view_rect()
        # (block A7: the camera owner hears the user through
        # `_on_compare_user_range`, not every settled change)

    def _connect_compare_user_ranges(self, strip):
        """Block A7 (ruling 15): a drag / wheel on ANY compare panel is the
        user moving; the two panels the strip mirrors it onto are not."""
        for view_box in (strip.view_boxes if strip is not None else ()):
            if view_box is None or getattr(view_box, "_a7_user_connected", False):
                continue
            try:
                view_box.sigRangeChangedManually.connect(
                    lambda *_: self._on_compare_user_range())
                view_box._a7_user_connected = True
            except (AttributeError, RuntimeError, TypeError):
                continue

    def _on_compare_user_range(self):
        if self._compare_mode() and getattr(self, "_compare_opened", False):
            self.publish_camera("step0-compare")

    def _compare_view_rect_l0(self):
        """The panels' shared camera as a level-0 `(x, y, w, h)`, or None.

        Level-0 because that is the coordinate system the tile viewers work
        in, which is what lets this rectangle be handed straight to the full
        image.
        There is no region to map through and nothing to clip to any more:
        the panels ARE the slide.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        rect = strip.view_rect_l0(0) if strip is not None else None
        if rect is None:
            return None
        _x, _y, w, h = rect
        if not (w > 0 and h > 0 and math.isfinite(w) and math.isfinite(h)):
            return None
        return rect

    def _enter_full_image_landing(self):
        """Open the full image as the LANDING view of a freshly loaded slide.

        Raw pixels, the first marker channel, the whole slide -- and no patch
        and no Process anywhere in the path. This is the one entry that does
        not come from a user gesture, so it is also the one that must not
        assume anything is already set up: `_rebuild_channel_list` has just
        chosen `current_channel`, and everything else (decision panel, ⤢
        buttons, method switch) is brought into line here rather than being
        left to whichever handler happens to run next.

        Silent when there is nothing to show (no loader, no channel, a
        correction run holding the GPU): `_show_full_image` refuses on its
        own terms and the placeholder keeps saying why.
        """
        if getattr(self, "_view_area", None) is None:
            return
        self._full_image_source = "original"
        # A slide that comes BACK (switched away and back in this session)
        # remembers which marker was ticked, and a ticked Step0 marker is the
        # selected one (user ruling 2026-10-27). Landing on DAPI then showed
        # a ticked row nothing drew, until it was ticked again (acceptance
        # 2026-11-02): select it through the one selection path instead.
        ticked = self._remembered_ticked_marker()
        if ticked and ticked != self.current_channel:
            self._on_channel_selected_by_id(ticked)

        self._update_decision_ui()
        self._update_full_method_buttons()
        self._show_full_image()

    def _reopen_full_image(self):
        """Rebuild the full image for the current channel and parameters.

        Needed only when there is no stack to show (a failed build, or a
        view that was never opened from a compare panel); a production run
        no longer takes the stack away, it suspends and resumes it in
        place, so after a run this is a no-op re-sync. The camera is left
        where it is.
        """
        self._show_full_image()

    def _watch_production_worker(self, worker):
        """Bring the full image back when `worker` -- a production run that
        released it -- has finished, whichever way it finished.

        The PHYSICAL end of the thread, not the worker's own
        all_done/canceled/error trio: those are emitted from INSIDE `run()`,
        while `isRunning()` is still true, so a rebuild started from them
        would be refused by the busy gate. `QThread.finished` is emitted as
        the thread winds down, after `isRunning()` has gone false, and it
        fires exactly once whether the run completed, was stopped or failed.

        Bound off `QtCore.QThread` EXPLICITLY rather than as
        `worker.finished`. `WsiCorrectionWorker` declares a business signal
        of its own called `finished(str, dict)`, which shadows the base
        class's: `worker.finished` on that worker is the business signal,
        emitted from inside `run()` with `isRunning()` still true, so
        connecting to it would rebuild into the busy gate's refusal and
        never get another chance. Reaching past the subclass attribute is
        the whole point of this helper, and it costs the other workers
        nothing -- they do not shadow it, and the bound base signal is the
        same object they would have given anyway.
        """
        physical_finished = thread_finished(worker)
        physical_finished.connect(
            self._gen_slot(self._on_production_worker_finished))

    def _on_production_worker_finished(self):
        """A production run that suspended the viewer is over: resume it.

        The stack was never torn down, so resuming is cheap wherever the
        view is -- it unlocks the camera and re-issues only the tiles the
        current viewport is missing, which after an unchanged viewport is
        none. Nothing is rebuilt and nothing flashes. Then, if the
        full-image page is on screen, the current selection is re-applied
        through `_show_full_image`: an Apply changes the parameters, and a
        parameter change is a `set_selection` on the live stack, not a new
        stack.

        Nothing happens while ANOTHER production run is still going -- the
        gate that suspended the viewer still holds -- or when the viewer was
        not suspended in the first place (never opened, or torn down for a
        dataset switch).
        """
        if self.production_correction_busy():
            return
        # The strip's neighbour preparation was stopped for the run (see
        # `_release_explore_for_production`). It comes back only when
        # compare is the view, and it re-plans from the parameters as they
        # are NOW -- an Apply during the run may have changed them.
        # Deliberately outside the `released` gate below: HOT is stopped for
        # a production run whether or not the full image had a stack to
        # release.
        if self._compare_mode():
            strip = getattr(self, "_compare_strip_widget", None)
            if strip is not None and strip.built:
                strip.set_hot_specs_provider(self._compare_hot_specs)
                strip.start_hot()
        else:
            self._schedule_compare_ahead()      # S0-C: its panels were given back
        explore_tab = getattr(self, "_explore_tab", None)
        if explore_tab is None or not getattr(explore_tab, "released", False):
            return
        explore_tab.resume_from_production()
        if self._full_image_visible():
            self._show_full_image()

    def _fit_full_image(self):
        """Reset the full-image view to the whole slide.

        Only this view, and only when there is one -- it is not "back to
        compare" under another name.
        """
        explore_tab = self._explore_tab
        stack = explore_tab.stack if explore_tab is not None else None
        if stack is None:
            return
        h0, w0 = stack.provider.level_shape(0)
        stack.view.view_box.setRange(xRange=(0, w0), yRange=(0, h0),
                                     padding=0)
        self.publish_camera("step0-fit", jump=True)                       # A7 U7

    def _full_image_visible(self):
        """True when the full image is a live thing on screen.

        It no longer means "the stack is on page 1": the full image is not a
        page any more, it is the permanent top pane of the Background
        Correction workspace, so the only thing that can make it absent is
        having no viewer stack -- never opened, torn down for a dataset
        switch, or a build that was refused. Every caller wants exactly
        that: do not sync a channel into, publish a viewport rectangle from,
        or navigate, a viewer that does not exist.
        """
        explore_tab = getattr(self, "_explore_tab", None)
        return (explore_tab is not None
                and getattr(explore_tab, "stack", None) is not None)


    def _show_full_image(self, viewport_l0=None):
        """Ask the viewer for the current selection, if it may be asked.

        `viewport_l0` is passed ONLY by the ⤢ button (see
        `_enter_full_image`). The channel-sync and reopen callers leave it
        None on purpose: the user may have panned somewhere inside the full
        image, and a channel change or a post-run rebuild must not yank
        them back to the compare patch.

        While a production correction is running the viewer has been
        released and must not be rebuilt; its placeholder already says so,
        and `busy_probe` would refuse anyway. Returning early keeps that
        message rather than replacing it with a second refusal.
        """
        if not self.current_channel:
            self._update_full_method_buttons()
            return False
        source, method, params = self._full_image_selection()
        self._update_full_source_label(source, method, params)
        self._update_full_method_buttons()
        if self.production_correction_busy():
            return False
        explore_tab = self._ensure_explore_tab()
        accepted = explore_tab.show_source(self.current_channel, method,
                                           params,
                                           viewport_l0=viewport_l0,
                                           tint=self._full_image_tint(),
                                           nucleus=self._full_image_nucleus_args())
        # The marker toggle is page state, so a freshly built stack has to
        # be told about it -- a build always comes up visible.
        stack = explore_tab.stack if accepted else None
        if accepted:
            # The full image now holds the page's selection: nothing owed.
            self._full_image_channel_stale = False
        channel = self.current_channel
        if stack is not None and hasattr(self, "_btn_full_marker"):
            primary = self._marker_layer_visible()
            tissue_log.note("main.primary_visibility", channel=channel,
                            visible=primary,
                            is_nucleus=(channel == self.nucleus_channel))
            stack.controller.set_marker_visible(primary)
        overlay = getattr(stack, "overlay", None) if stack is not None else None
        if overlay is not None:
            # The user's SWITCH, not the effective visibility. "DAPI is
            # itself the picture" is suppression, and suppression belongs to
            # `set_suppressed` (which `show_source` re-evaluates on every
            # channel change). Folding it in here wrote the current channel
            # into the layer's `_enabled`, which is the user's state -- so
            # landing on DAPI silently turned the switch off and choosing a
            # marker did not bring it back.
            tissue_log.note("main.overlay_suppressed",
                            suppressed=(channel == self.nucleus_channel),
                            enabled=self._nucleus_layer_visible())
            overlay.set_enabled(self._nucleus_layer_visible(),
                                host=stack.controller)
        self._apply_full_image_display(stack)
        # The Tissue Preview follows the full image's camera while it is up.
        self._connect_full_image_right_click(stack)
        self._connect_full_image_view_rect(stack)
        if stack is not None and self.__dict__.get("_camera_seed_pending"):
            # (consumed only once it has really been recorded -- codex A7)
            if self.publish_camera("step0-load", jump=True):              # A7 U9
                self._camera_seed_pending = False
        self._connect_overview_seed(
            getattr(stack, "controller", None), owner=stack)
        self._update_full_image_view_rect()
        # The pyramid level the new selection lands on decides whether the
        # coarse-preview hint applies.
        self._update_full_level_hint()
        # A dataset load lands here too, which is where the thumbnail first
        # gets a channel to draw.
        self._queue_tissue_preview(kind="view")
        return bool(accepted)

    def _sync_full_image_to_channel(self):
        """Called at the END of a channel change.

        DEFERRED while the compare panels are the view. The full image is
        then off screen AND suspended, and syncing it costs a whole
        selection change -- pools cleared, generations cancelled, an
        overview read started, a corrected floor re-requested -- for a
        picture nobody can see. Compare mode is where a user tries markers
        one after another, so that cost was being paid once per click:
        measured on the real 29-channel slide it was 178-239 ms of the
        200-270 ms each switch took, i.e. the great majority of a stall
        that reads, after half a dozen clicks, as the application having
        frozen.

        Nothing is lost by deferring. `current_channel` is the page's, it
        has already been set, and it is the FINAL one that matters:
        `_exit_compare_mode` syncs the full image once, to wherever the
        user ended up, so eighteen intermediate channels cost nothing at
        all instead of eighteen selection changes.

        With the full image on screen the sync is immediate, as it always
        was. `_show_full_image` refuses on its own while a production run
        holds the GPU, so a rebuild can never undo the release that run was
        given.
        """
        if not self._full_image_visible():
            return
        if self._compare_mode():
            self._full_image_channel_stale = True
            # The toolbar label stays on screen while comparing: name the new
            # channel now (text only; the viewer itself still waits).
            self._update_full_source_label(*self._full_image_selection())
            return
        # The flag is cleared by `_show_full_image` once the selection is
        # really accepted, not before the attempt.
        self._show_full_image()

    def _sync_deferred_full_image_channel(self):
        """Apply the channel the user settled on while comparing -- once.

        Called on the way out of compare mode, and only when something was
        actually deferred: flipping back with no channel change must not
        re-enter `_show_full_image` and re-issue a selection the controller
        already holds.
        """
        # OWED when the flag says so OR when the full image's controller does
        # not hold what the page selects. The flag alone was not enough: it
        # was cleared BEFORE the attempt, so a sync that died half way (a
        # print into a closed desktop pipe raised BrokenPipeError ahead of
        # `set_selection`, 2026-12-16) left CK19 on screen under a PDL1 page
        # for good; and a parameter edited while comparing never set it.
        owed = (getattr(self, "_full_image_channel_stale", False)
                or self._full_image_behind_page())
        if not owed:
            return False
        # Still owed until `_show_full_image` reports the selection accepted
        # (it clears the flag then); refused -- no stack, a production run --
        # it stays owed for the next exit or the run's end.
        self._full_image_channel_stale = True
        if not self._full_image_visible():
            return False
        return bool(self._show_full_image())

    def _full_image_behind_page(self):
        """True when the full image's controller holds another (channel,
        method, params) than the page selects now. False when it cannot
        tell (no stack, or a controller without those fields)."""
        explore_tab = getattr(self, "_explore_tab", None)
        controller = getattr(getattr(explore_tab, "stack", None),
                             "controller", None)
        if controller is None or not self.current_channel:
            return False
        missing = object()
        held = tuple(getattr(controller, k, missing)
                     for k in ("channel", "method", "params"))
        if any(v is missing for v in held):
            return False
        _source, method, params = self._full_image_selection()
        params = () if method is None else tuple(params)
        try:
            held = (held[0], held[1], tuple(held[2] or ()))
        except TypeError:
            return False
        return held != (self.current_channel, method, params)

    # ── the full image's own method switch ──────────────────────────────

    def _on_full_method_clicked(self, source):
        """Original / TopHat / cuCIM on top of the full image.

        The camera is deliberately NOT touched: `_show_full_image` is called
        without a viewport, so the controller keeps the view where it is and
        only swaps the selection. Where that method's corrected tiles or its
        corrected floor are still in the stack's caches (they are keyed by
        method + parameter, not merely by channel), the swap reuses them and
        nothing is recomputed.
        """
        if source not in FULL_IMAGE_METHOD:
            return
        if source != "original" and self._full_image_preview_blocked():
            # Nothing to preview a correction OF. Put the switch back where
            # it was rather than leaving it claiming a state that is not on
            # screen.
            self._update_full_method_buttons()
            return
        self._full_image_source = source
        self._update_full_method_buttons()
        self._show_full_image()

    def _full_image_preview_blocked(self):
        """True when a corrected preview cannot be shown for the current
        channel: no channel at all, or the nucleus reference channel, which
        is never background-corrected."""
        ch = self.current_channel
        return (not ch) or ch == self.nucleus_channel

    def _showing_nucleus(self):
        """True while DAPI itself is the picture -- the landing state, and
        nothing else.

        DAPI is a REFERENCE channel: everywhere else on this page it is the
        thing drawn ON TOP of a marker, and clicking its row only re-points
        the Intensity window. The one exception is the moment a slide is
        loaded and no marker has been chosen yet: then there is no marker to
        be a reference FOR, and DAPI is what the user is looking at.
        """
        nucleus = self.nucleus_channel
        return bool(nucleus) and self.current_channel == nucleus

    def reads_busy(self):
        """Is Step0 reading pixels right now -- the full image or the compare
        panels, their Python schedulers or their native cores? Step1's
        preparation ahead gives way while it is (docs/v17_save_inplace_
        step1_ahead_plan.md §9). True when it cannot tell."""
        try:
            schedulers, panels = [], []
            explore = getattr(self, "_explore_tab", None)
            stack = getattr(explore, "stack", None)
            schedulers.append(getattr(stack, "scheduler", None))
            engine = getattr(explore, "engine", None)
            panels.append(getattr(engine, "panel", None))
            strip = getattr(self, "_compare_strip_widget", None)
            schedulers.append(getattr(getattr(strip, "_stacks", None), "scheduler", None))
            compare = getattr(strip, "engine", None)
            panels.extend(getattr(compare, "panels", None) or ())
            for scheduler in schedulers:
                if scheduler is not None and hasattr(scheduler, "idle") and not scheduler.idle():
                    return True
            for panel in panels:
                for slot in (panel.cores() if panel is not None else ()):
                    if not slot.core.idle():
                        return True
        except Exception:                                   # noqa: BLE001
            return True
        return False

    def _remembered_ticked_marker(self):
        """The first marker this slide's Step0 display answers have ticked,
        or None (a fresh slide: none)."""
        state = getattr(getattr(self, "display", None), "state", None)
        if state is None or not self._display_scope_is_mine():
            return None
        try:
            shown = state.display_visibility()
        except Exception:                                   # noqa: BLE001
            return None
        return next((ch for ch in self._channel_order
                     if ch != self.nucleus_channel and shown.get(ch)), None)

    def _landing_channel(self):
        """The channel a slide is shown in before any marker is chosen.

        DAPI. It is the channel every slide has, the one that shows where
        the tissue IS, and the one a pathologist orients on -- so it is what
        a freshly loaded slide opens on, and choosing a marker row is the
        gesture that leaves it. It used to be the first marker in the panel,
        which is an arbitrary channel the user never asked for and which,
        being a marker, came up with the correction switch live.

        Falls back to the first marker when the dataset names no nucleus
        channel at all, so a slide without DAPI still lands on something.
        """
        nucleus = self.nucleus_channel
        if nucleus and nucleus in self._channel_order:
            return nucleus
        return next((ch for ch in self._channel_order
                     if ch != self.nucleus_channel), None)

    def _full_image_nucleus_enabled(self):
        """Whether the DAPI overlay is actually DRAWN over the full image.

        Derived, and for describing the view -- the "(DAPI hidden)" hint and
        the source label. It is the switch AND not suppressed: the switch
        means "add DAPI on top of the MARKER", and while DAPI is itself the
        picture there is no marker under it, so the overlay would draw the
        same channel a second time, in the same colour, added to itself.

        This value must never be handed to `overlay.set_enabled`. That
        setter holds what the USER asked for, and `RawOverlayLayer` keeps
        the switch and the suppression apart precisely so the effective
        state can be recomputed without the switch being lost. Writing this
        into it collapses the two and loses the user's answer.
        """
        if self._showing_nucleus():
            return False
        return self._nucleus_layer_visible()

    def _update_full_method_buttons(self):
        """Reflect `_full_image_source` and what the current channel allows.

        Checked state is driven from the page's state, never left to the
        click: `_show_full_image` can refuse (a busy GPU, no channel), and a
        button that stayed pressed would be claiming something false.

        In compare mode the switch is DISABLED rather than hidden. It
        changes what the full image serves, and the full image is not on
        screen -- but the bar keeps its geometry in every state, so the
        buttons keep their place and say, greyed, that they are about the
        other view. They still show which source the image is on.
        """
        buttons = getattr(self, "_full_method_buttons", None)
        if not buttons:
            return
        blocked = self._full_image_preview_blocked()
        comparing = self._compare_mode()
        ch = self.current_channel
        shown = "original" if blocked else self._full_image_source
        group = getattr(self, "_full_method_group", None)
        if group is not None:
            group.setExclusive(False)
        for source, button in buttons.items():
            enabled = (bool(ch) and not comparing
                       and (source == "original" or not blocked))
            button.setEnabled(enabled)
            button.setChecked(source == shown)
            if source != "original" and blocked and ch:
                button.setToolTip(
                    "The nucleus channel is the reference overlay and is "
                    "never background-corrected.")
            else:
                button.setToolTip(FULL_IMAGE_SOURCE_TIPS[source])
        if group is not None:
            group.setExclusive(True)
        self._update_full_nucleus_button()
        self._update_full_level_hint()

    def _update_full_nucleus_button(self):
        """The DAPI toggle says what it can do in the current state.

        It rides with the method switch because the toolbar has ONE answer
        to give -- what this view is showing and what may be done to it --
        and every caller that re-states the switch is a caller that has just
        changed that answer.

        The toggle adds DAPI on top of a MARKER. While DAPI is the picture
        there is no marker to add it to, so it is disabled and says so; its
        CHECKED state is left exactly as the user left it, and comes back
        whole with the next marker.
        """
        button = getattr(self, "_btn_full_nucleus", None)
        if button is None:
            return
        showing = self._showing_nucleus()
        button.setEnabled(not showing)
        if showing:
            button.setToolTip(
                "DAPI is the channel on screen -- there is no marker to "
                "overlay it on. Choose a marker row to get the overlay "
                "back.")
        else:
            button.setToolTip(
                "Show or hide the nucleus channel in the full image. It is "
                "drawn ON TOP of the marker and ADDED to it, the same way "
                "the compare panels combine the two. Hiding it also stops "
                "requesting its tiles; showing it again resumes from the "
                "current view.")

    def _full_image_level(self):
        """The pyramid level the full image is currently displaying, or
        None when there is no live stack to ask."""
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        controller = getattr(stack, "controller", None)
        level = getattr(controller, "level", None)
        return None if level is None else int(level)

    def _full_image_level_downsample(self, level):
        """How many level-0 pixels one pixel of `level` covers, as an int.

        Measured from the provider's own level shapes rather than assumed to
        be 2**level: a pyramid may be built with any factor, and the number
        in the hint has to be the one the user is actually looking through.
        """
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        provider = getattr(stack, "provider", None)
        shape = getattr(provider, "level_shape", None)
        if shape is None:
            return 2 ** int(level)
        try:
            h0 = float(shape(0)[0])
            hl = float(shape(int(level))[0])
            if hl > 0:
                return max(1, int(round(h0 / hl)))
        except Exception:                               # noqa: BLE001
            pass
        return 2 ** int(level)

    def _update_full_level_hint(self):
        """The coarse-level banner is GONE (user ruling, 2026-09-15).

        It said `downsampled xN preview - zoom in for full-resolution
        correction` over the full image. Kept as a no-op because the callers
        are the view's own refresh points and there is nothing for them to
        report any more.
        """
        return

    def production_correction_busy(self):
        """Name of the production correction task now running, else None.

        Read-only; starts nothing and cancels nothing. Checked per worker
        with `isRunning()` rather than by the presence of a handle:
        `_ondemand_workers` only ever grew (nothing removed finished
        entries), so its length said nothing about whether work is live.
        It is empty for good now -- on-demand computing is gone -- but the
        loop stays: proving no handle can ever land there is a stronger
        claim than checking.
        """
        if self.__dict__.get("_save_prep") is not None:      # block CS P2
            return "whole-slide correction (Save)"
        worker = getattr(self, "_batch_worker", None)
        if worker is not None and worker.isRunning():
            return "patch background correction"
        for worker in getattr(self, "_ondemand_workers", ()) or ():
            if worker.isRunning():
                return "on-demand background correction"
        worker = getattr(self, "_wsi_worker", None)
        if worker is not None and worker.isRunning():
            return "whole-slide correction (Save)"
        return None

    def _release_explore_for_production(self, reason, keep_picture=False):
        """Suspend the Explore stack and WAIT for it, before a GPU run.

        `ExploreController.suspend_for_production` must not return while a
        corrected-floor computation is still on the GPU, which is the whole
        point of the hand-off. It therefore blocks the GUI thread -- a
        floor job takes 0.4-1.1s, so a hand-off landing early in one blocks
        for most of it. No progress UI is attempted: repainting during a
        synchronous block would need event re-entry, and re-entering the
        event loop here is how a hand-off turns into a second GPU user.

        Idempotent, and a no-op when no stack exists. The stack is resumed
        in place by `_on_production_worker_finished` when the run ends.
        """
        # The compare strip's neighbour preparation goes too, whether or not
        # the full image has a stack: it is background work on the same GPU,
        # for a mode the production run does not even need on screen, and a
        # run that starts while compare is up would otherwise share the
        # device with it. Only HOT -- the strip itself is not suspended
        # here, because a production run does not take the panels away.
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None:
            strip.stop_hot()
            # S0-C: nor, off screen, its prepared-ahead panels and their work
            # (codex review 2026-10-30, P2-1) -- waited out, as the Save path
            # does: a preview computation still running is never a reason to
            # start (only the stacks going away ends the wait)
            hidden, gone = strip.release_hidden_for_production(reason), strip.stacks_gone()
            while not hidden.wait(0.05):
                if gone():
                    break
            # S0-C (§16.7, 16.13 2): an Enter while comparing -- the edited
            # panel's new picture is prepared and on screen before the run's
            # thread starts (the panels keep running through the run)
            engine = getattr(strip, "engine", None)
            if keep_picture and engine is not None and self._compare_mode():
                engine.prepare_now()
        explore_tab = getattr(self, "_explore_tab", None)
        if explore_tab is None or explore_tab.stack is None:
            return
        t0 = time.perf_counter()
        explore_tab.release_for_production(reason, keep_picture=keep_picture)
        print(f"[step0] suspended Explore for {reason} in "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)

    def _begin_release_explore_for_production(self, reason, cancelled=None):
        """`_release_explore_for_production` without blocking (block CS P2,
        Step0 Save only): stops the strip's neighbour preparation and the
        full image's producers now and returns `(event, timings)` -- the
        event is set once the floor computation has ended and the scheduler
        reached idle (already set when there is no stack). The full image's
        picture stays on screen through the run: Save does not reload what
        is shown (the user's item 2, 2026-11-12)."""
        import threading
        strip = getattr(self, "_compare_strip_widget", None)
        hidden = None
        if strip is not None:
            strip.stop_hot()
            # S0-C: nor, off screen, its prepared-ahead panels and their work
            hidden = strip.release_hidden_for_production(reason, cancelled=cancelled)
        explore_tab = getattr(self, "_explore_tab", None)
        if explore_tab is None or explore_tab.stack is None:
            done, timings = threading.Event(), {}
            done.set()
        else:
            done, timings = explore_tab.begin_release_for_production(reason, cancelled=cancelled,
                                                                     keep_picture=True)
        if hidden is None or hidden.is_set():
            return done, timings
        both = threading.Event()
        stop = cancelled or (lambda: False)

        def wait():
            for event in (hidden, done):
                while not event.wait(0.05):
                    if stop():
                        return
            both.set()

        threading.Thread(target=wait, daemon=True, name="step0-production-handoff").start()
        return both, timings

    @property
    def preview_source_provider(self):
        """The page's ONE `Step0PreviewSourceProvider`, read-only.

        The single data-access seam between this page and anything that
        wants to know what correction thinks about a channel (see that
        module's docstring). Exposed so a consumer does not have to reach
        for `_preview_provider`, and as a property with no setter so it
        cannot be swapped for a second instance -- there is exactly one, and
        the remap workbench's pixel source is bound to it.

        Returns None before the internal conditioning host has been built
        (the provider is created there, partway through `__init__`), which is the
        same guard the page's own `_refresh_remap_state_label` uses.
        """
        return getattr(self, "_preview_provider", None)

    def _wire_left_column_sync(self):
        """Preserve the established Background Correction channel-column width.

        The hidden workbench still owns the floating Intensity inspector, so its
        minimum width remains a useful sizing reference. It is not a user-facing
        second tab and dragging Background Correction is the only visible input.
        """
        a = getattr(self, "_bg_c_split", None)
        b = getattr(getattr(self, "_cond_workbench", None), "_h_split", None)
        if a is None or b is None:
            return
        self._left_split_a = a
        self._left_split_b = b
        self._syncing_left_cols = False
        # Start both at the LARGER of the two left-pane minimums (+ a little), so the
        # right borders line up and neither is clamped below its own minimum.
        # v15 user feedback: the BG Channels column starts at 4/3 of the old
        # default. It remains draggable; the hidden peer is only kept in sync
        # because it owns the detached Intensity inspector's original layout.
        # A width the window already gave this column (its one fixed opening
        # share, user ruling 2026-10-08, block A9-W1) is kept; Step0's own
        # opening rule only stands in when nothing set one yet.
        self._left_col_width = (getattr(self, "_left_col_width", None)
                                or self.opening_channel_column_width())
        a.splitterMoved.connect(lambda _p, _i: self._on_left_split_dragged(a))
        b.splitterMoved.connect(lambda _p, _i: self._on_left_split_dragged(b))
        self._apply_left_col_width(a)
        self._apply_left_col_width(b)

    def opening_column_minimum(self):
        """The Channels column's own minimum: what its content (the header
        row -- `Method ▾`, `Intensity…` and the room the hidden `Show all`
        keeps) needs. The list's rows are not part of it."""
        column = getattr(self, "_left_column", None)
        if column is None:
            return 0
        column.ensurePolished()
        return column.minimumSizeHint().width()

    def opening_channel_column_width(self):
        """The width the channel column opens at, in every framed step
        (block A1b S2, ruling 1): 4/3 of the column's minimum (v15 user
        feedback), and never under the hidden peer's."""
        b = getattr(getattr(self, "_cond_workbench", None), "_h_split", None)
        wb = b.widget(0).minimumSizeHint().width() if b is not None and b.widget(0) else 0
        return (4 * (max(self.opening_column_minimum(), wb, 120) + 4)) // 3

    def apply_channel_column_width(self, width):
        """Set the channel column to `width` px, keeping the hidden peer.

        The one entry a caller outside this page may use. It writes through
        `_apply_left_col_width`, so `_bg_c_split` and the conditioning
        workbench's splitter stay at the same width -- setting sizes on one of
        them directly is what leaves them disagreeing.
        """
        width = int(width)
        if width <= 0:
            return
        a = getattr(self, "_left_split_a", None)
        b = getattr(self, "_left_split_b", None)
        self._left_col_width = width
        for split in (a, b):
            if split is not None:
                self._apply_left_col_width(split)
        # The hidden peer follows and may clamp at its own minimum; that no
        # longer widens the visible column (user ruling 2026-10-08, A9-W1).

    def _on_left_split_dragged(self, src):
        if getattr(self, "_syncing_left_cols", False):
            return
        s = src.sizes()
        if len(s) < 2 or s[0] <= 0:
            return
        a = getattr(self, "_left_split_a", None)
        b = getattr(self, "_left_split_b", None)
        self._left_col_width = s[0]
        self._apply_left_col_width(a)
        self._apply_left_col_width(b)
        # No reconcile to the wider of the two (user ruling 2026-10-08, block
        # A9-W1): the hidden peer may clamp at its own minimum, and that no
        # longer widens the visible column -- its content is covered instead.

    def _apply_left_col_width(self, split):
        w = getattr(self, "_left_col_width", None)
        if not w or split is None:
            return
        d = split.sizes()
        if len(d) < 2:
            return
        total = sum(d)
        if total <= 0:
            return
        self._syncing_left_cols = True
        try:
            split.setSizes([int(w), max(1, total - int(w))])
        finally:
            self._syncing_left_cols = False

    # ── v15 live correction<->remap interaction ────────────────────────────
    def _on_stage_invalidated(self, channel, _stage):
        """A live corrected preview landed or a method changed: the remap view
        must re-pull that channel from the provider (no Save involved)."""
        self._slide_lowres.pop(channel, None)
        wb = getattr(self, "_cond_workbench", None)
        if wb is not None and wb.has_channel_data():
            wb.invalidate_channel_pixels(channel)

    def _on_remap_params_changed(self, channel):
        """Remap edits are visible live on the correction side."""
        self._refresh_remap_state_label(channel)

    def _refresh_remap_state_label(self, channel=None):
        lbl = getattr(self, "_remap_state_lbl", None)
        provider = getattr(self, "_preview_provider", None)
        if lbl is None or provider is None:
            return
        ch = self.current_channel
        if not ch or (channel is not None and channel != ch):
            return
        info = provider.describe(ch)
        r = info["remap"]
        if r["min"] is None and r["max"] is None:
            lbl.setText("Remap: not tuned yet")
            return
        fmt = lambda v: "—" if v is None else f"{v:.4g}"
        adj = " (user-adjusted)" if r["user_adjusted"] else ""
        lbl.setText(
            f"Remap: min {fmt(r['min'])} · max {fmt(r['max'])} · "
            f"γ {fmt(r['gamma'])}{adj} — on "
            f"{info['served_corrected_stage']}")

    def _maybe_refresh_conditioning(self):
        """Re-feed the workbench from the whole slide, once conditioning is in
        use. Uses a sticky _conditioning_in_use flag rather than
        has_channel_data so that a cleared workbench is still re-populated.

        NOT a patch hook any more: the workbench's pixels are the whole slide
        (f34b497), so patches drawn, deleted or selected leave it unchanged.
        The remaining caller is a corrected-store swap, where the pixels
        really did change. The re-feed preserves every seeded channel's
        params, which are this page's display mapping.
        """
        wb = getattr(self, "_cond_workbench", None)
        if wb is None:
            return
        if getattr(self, "_conditioning_in_use", False) or wb.has_channel_data():
            self._sync_step0_to_workbench()

    def _read_cond_patch_channel(self, ch, normalize=False):
        """Read one channel's current-patch array via Step0's own loader."""
        if not self.loader or not self.patches:
            return None
        y0, y1, x0, x1 = self.patches[self.current_patch_idx]
        arr = self.loader.read_region(ch, y0, y1, x0, x1, normalize=normalize)
        arr = np.asarray(arr, dtype=np.float32)
        if arr.ndim == 3 and arr.shape[2] == 1:
            arr = arr[:, :, 0]
        return arr

    # ── conditioning preload cache ───────────────────────────────────────────
    def _conditioning_channels(self):
        """Marker channels + DAPI (the set the conditioning workbench shows)."""
        return [ch for ch in self._channel_order if not _is_non_marker_channel(ch)]

    def _overview_hosts(self):
        """The controllers whose shared overview store this page may read.

        The full image's, then the compare panels'. They are reading the
        SAME slide at the same pyramid level, so any of their records
        answers "the whole slide at the overview level" for any channel.
        """
        hosts = []
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None) if explore_tab else None
        controller = getattr(stack, "controller", None)
        if controller is not None:
            hosts.append(controller)
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None and getattr(strip, "built", False):
            hosts.extend(c for c in strip.controllers if c is not None)
        return hosts

    def _resident_overview_record(self, ch):
        """`ch`'s whole-slide overview record if a viewer already holds it
        FOR THIS DATASET, else None. Never reads.

        The record's own `source` is checked against the slide this page is
        showing. A controller that "looks like B's" is not evidence that the
        array it hands back is B's: the shared store is keyed by source and
        outlives individual stacks, and a record produced for the previous
        slide would otherwise be adopted, cached under a channel name, and
        drawn on the new slide's rectangle -- the previous slide's tissue,
        squashed to the new slide's shape, which is exactly what the real
        machine showed.
        """
        if not ch:
            return None
        wanted = os.path.abspath(self.ome_path) if self.ome_path else ""
        for controller in self._overview_hosts():
            try:
                rec = controller.overview_record(ch)
            except Exception:                               # noqa: BLE001
                continue
            if rec is None:
                continue
            path = getattr(getattr(rec, "source", None), "dataset_path", None)
            if wanted and path and os.path.abspath(path) != wanted:
                dataset_trace.note("record.rejected", why="source",
                                   channel=ch, record_source=path,
                                   dataset=wanted)
                continue
            return rec
        return None

    def _overview_read_pending(self, ch):
        """True when a viewer is already reading `ch`'s overview level."""
        if not ch:
            return False
        for controller in self._overview_hosts():
            try:
                if controller.overview_read_pending(ch):
                    return True
            except Exception:                               # noqa: BLE001
                continue
        return False

    def _slide_lowres_array(self, ch, *, blocking=True, resident_only=False):
        """The WHOLE-SLIDE low-resolution read of `ch`, cached, or None.

        `blocking=False` means "do not start a read of your own if a viewer
        is already doing it". The display seed passes it: a channel switch
        has just told three tile controllers to fetch this very level, and
        a second synchronous read of it on the GUI thread was the dominant
        cost of every switch. The seed then stays PROVISIONAL until
        `_on_channel_overview_ready` runs, which is honest -- the window is
        not known yet -- and the viewers draw nothing in the meantime
        because they are blocked on the same record.

        One array per channel per dataset, and the only place this page
        reads a whole channel. Two consumers share it, which is the point:
        the display seed (`_seed_display_mapping`, tissue percentiles over
        it) and the Channel Remap workbench's pixels -- the histogram, the
        slider range and the inspector's Auto. A second read for the
        histogram would be the same pixels decoded twice, and a different
        array would be a second answer to "what is this channel's range".

        The whole slide rather than the current patch, deliberately: this
        page lands on the full image with no patch drawn at all, and a
        window derived from a 2000-px square would move every time the user
        panned. Returns None when the loader cannot serve a pyramid read;
        the caller falls back to whatever it used before.
        """
        if not ch:
            return None
        cache = getattr(self, "_slide_lowres", None)
        if cache is None:
            cache = self._slide_lowres = {}
        token = self._dataset_token()
        hit = cache.get(ch)
        if hit is not None:
            # Entries carry the dataset they were produced for. Keyed by
            # channel name alone, this cache cannot tell two slides apart --
            # both have a CD3 -- and clearing it at the switch is not enough
            # either, because a producer that finishes afterwards refills it.
            if hit[0] == token:
                return hit[1]
            dataset_trace.note("lowres.rejected", why="token", channel=ch,
                               token=token, cached=hit[0])
            cache.pop(ch, None)
        # The viewers read exactly this array -- the whole slide at
        # `overview_downsample()`, which is `_pick_overview_level` -- and
        # they cache it in a shared store. Adopting theirs is not an
        # optimisation of a read, it is the removal of a duplicate one.
        rec = self._resident_overview_record(ch)
        if rec is not None:
            cache[ch] = (token, rec.arr)
            dataset_trace.note("lowres.adopted", channel=ch, token=token,
                               source=getattr(rec, "source", None),
                               shape=getattr(rec.arr, "shape", None),
                               fingerprint=_array_fingerprint(rec.arr))
            return rec.arr
        if resident_only:
            # Nothing in the cache and nothing resident, so the answer is
            # "not yet". A separate word from `blocking` on purpose: that one
            # means "do not duplicate a read another worker is already
            # doing", and its callers -- the display seed, the compare
            # panels -- DO expect a read when nobody else is reading. This
            # one means "never read at all", which is what a GUI render
            # callback needs: falling through to `read_region_lowres` below
            # costs 170-230 ms of the GUI thread per channel, measured.
            return None
        if not blocking:
            # `blocking=False` means "do not read on THIS thread" -- full
            # stop. It used to mean only "do not duplicate a read somebody
            # else is already doing", so a channel nobody happened to be
            # reading fell through to the decode below, on the GUI thread,
            # 170-230 ms per channel: the display seed and the synchronous
            # snapshot both reached it during a load.
            #
            # The read is asked for instead, through the same ownership
            # protocol every other caller uses -- a viewer takes it, or
            # Block01's own reader does -- and its arrival wakes this page
            # like any other input.
            display = getattr(self, "display", None)
            if display is not None:
                try:
                    display.ensure_lowres([ch])
                except Exception as exc:                    # noqa: BLE001
                    print(f"[step0] could not request {ch}'s overview: {exc}")
            return None
        arr = None
        loader = getattr(self, "loader", None)
        read = getattr(loader, "read_region_lowres", None)
        shape = getattr(loader, "shape", None)
        if read is not None and shape and len(shape) >= 2 and int(shape[0]) > 0:
            try:
                ds = (loader.overview_downsample()
                      if hasattr(loader, "overview_downsample") else 32)
                a = np.asarray(read(ch, 0, int(shape[0]), 0, int(shape[1]),
                                    ds, normalize=False), dtype=np.float32)
                if a.ndim == 3 and a.shape[2] == 1:
                    a = a[:, :, 0]
                if a.ndim == 2 and a.size:
                    arr = a
            except Exception as exc:                # noqa: BLE001
                print(f"[step0] slide low-res read failed for {ch!r}: {exc}",
                      flush=True)
        cache[ch] = (token, arr)
        if arr is not None:
            dataset_trace.note("lowres.read", channel=ch, token=token,
                               shape=getattr(arr, "shape", None),
                               fingerprint=_array_fingerprint(arr))
        return arr

    def intensity_roi_key(self):
        return getattr(self, "_intensity_roi_id", "full_wsi")

    def _roi_intensity_samples(self, arr, roi_override=...):
        if arr is None:
            return None
        key = self.intensity_roi_key() if roi_override is ... else ("full_wsi" if roi_override is None else "roi")
        if key == "full_wsi":
            return arr
        rois = getattr(self, "_intensity_roi", None) if roi_override is ... else roi_override
        if rois is None:
            return None
        if isinstance(rois, dict):
            rois = [rois]
        a = np.asarray(arr)
        if a.ndim != 2 or not a.size:
            return None
        shape = getattr(self.loader, "shape", None)
        if not shape or len(shape) < 2:
            return None
        h, w = shape[-2:]
        mask = np.zeros(a.shape, dtype=bool)
        for roi in rois:
            poly = roi.get("polygon_fullres") or []
            if not poly:
                box = roi.get("bbox_fullres") or []
                if len(box) != 4:
                    continue
                y0, y1, x0, x1 = box
                poly = [[x0,y0],[x1,y0],[x1,y1],[x0,y1]]
            scaled = [[x * a.shape[1] / w, y * a.shape[0] / h] for x, y in poly]
            # Test every sample centre in the scaled bounding rectangle. Rasterizing
            # truncated polygon vertices first can omit centres near diagonal edges.
            xlo = max(0, int(np.floor(min(x for x, _ in scaled))))
            xhi = min(a.shape[1], int(np.ceil(max(x for x, _ in scaled))))
            ylo = max(0, int(np.floor(min(y for _, y in scaled))))
            yhi = min(a.shape[0], int(np.ceil(max(y for _, y in scaled))))
            yy, xx = np.mgrid[ylo:yhi, xlo:xhi].reshape(2, -1)
            px, py = xx + 0.5, yy + 0.5
            inside = np.zeros(len(xx), dtype=bool)
            boundary = np.zeros(len(xx), dtype=bool)
            for (x0, y0), (x1, y1) in zip(scaled, scaled[1:] + scaled[:1]):
                cross = (px - x0) * (y1 - y0) - (py - y0) * (x1 - x0)
                boundary |= (np.isclose(cross, 0, atol=1e-10) &
                             (px >= min(x0, x1)) & (px <= max(x0, x1)) &
                             (py >= min(y0, y1)) & (py <= max(y0, y1)))
                if y0 != y1:
                    inside ^= ((y0 > py) != (y1 > py)) & (px < (x1 - x0) * (py - y0) / (y1 - y0) + x0)
            mask[yy[inside & ~boundary], xx[inside & ~boundary]] = True
        samples = a[mask]
        return samples.reshape(1, -1) if samples.size else None

    def set_intensity_roi(self, key, roi=None, index=None, rois=None):
        import copy
        source = rois if rois is not None else ([roi] if roi is not None else [])
        regions = copy.deepcopy([{k: r[k] for k in ("polygon_fullres", "bbox_fullres") if k in r}
                                 for r in source])
        changed = getattr(self, "_intensity_roi", None) != regions
        old = getattr(self, "_intensity_roi_id", "full_wsi")
        self._intensity_roi_id, self._intensity_roi = key, regions
        wb = getattr(self, "_cond_workbench", None)
        if (changed or (key is None and old is not None)) and wb is not None:
            for name in list(wb._raw):
                wb._raw[name] = None
            wb._raw_range.clear()
        title = "Intensity" if key == "full_wsi" else "Intensity — Shared"
        wb = getattr(self, "_cond_workbench", None)
        panel = getattr(wb, "_inspector", None)
        if panel is not None:
            panel.setTitle(title)
            panel.setEnabled(key is not None and self.display.intensity_policy()["editable"])
            panel.setToolTip("Open an ROI first." if key is None else "")
        win = self.display.intensity_window()
        if win is not None:
            win.setWindowTitle(title)
        self._intensity_title = title
        if changed or (old is None) != (key is None):
            if key == "full_wsi" and wb is not None and not wb._inspector_offscreen() and wb.active_channel() in wb._params:
                wb._ensure_loaded(wb.active_channel())
                wb._load_params_into_controls(wb.active_channel())
                self._update_roi_sample_hint()
            else:
                self._refresh_inspected_pixels()
        if key is not None:
            self._refresh_all_channel_states()

    def _reset_intensity_window(self):
        wb = self._cond_workbench
        ch = wb.active_channel()
        if not ch or self.intensity_roi_key() is None:
            return
        lo, hi, real = self._seed_display_mapping(ch, strict=True)
        if not real:
            return
        records = self._records(SHARED_TABLE)
        window_tables.put(records, ch, window_tables.window_params(lo, hi, 1.0, auto=True), user=False)
        records["user_adjusted"].discard(ch)
        state = self.display.state
        state.set_mapping(ch, lo, hi, 1.0, origin="reset", persist=False)
        if ch == self.nucleus_channel:
            state.set_mapping(ch, lo, hi, 1.0, nucleus=True, origin="reset", persist=False)
        self._sync_editor(SHARED_TABLE, ch)
        self.rm_save_shared_windows()
        self._refresh_channel_state(ch)

    def _update_roi_sample_hint(self):
        wb = getattr(self, "_cond_workbench", None)
        if wb is None:
            return
        if self.intensity_roi_key() is None:
            wb._roi_samples_hint.setText("Show an ROI first.")
            wb._roi_samples_hint.show()
            wb._btn_auto.setEnabled(False)
            wb._btn_reset.setEnabled(False)
            return
        if self.intensity_roi_key() == "full_wsi":
            wb._roi_samples_hint.hide()
            available = wb._raw.get(wb.active_channel()) is not None
            wb._btn_auto.setEnabled(available)
            wb._btn_reset.setEnabled(available)
            wb._btn_auto.setToolTip("")
            wb._btn_reset.setToolTip("")
            wb._active_lbl.setToolTip("")
            return
        wb._roi_samples_hint.setText("No overview pixels inside the ROIs yet.")
        arr = wb._raw.get(wb.active_channel())
        available = arr is not None and np.asarray(arr).size > 0
        hint = "" if available else "No overview pixels inside the ROIs yet."
        wb._btn_auto.setEnabled(bool(available))
        wb._btn_reset.setEnabled(self._slide_lowres_array(wb.active_channel(), blocking=False, resident_only=True) is not None)
        wb._btn_auto.setToolTip(hint)
        wb._btn_reset.setToolTip("")
        wb._active_lbl.setToolTip(hint)
        wb._roi_samples_hint.setVisible(not available)

    def _refresh_inspected_pixels(self):
        wb = getattr(self, "_cond_workbench", None)
        if wb is None:
            return
        if self.intensity_roi_key() == "full_wsi":
            name = wb.active_channel()
            if name in wb._params and not wb._inspector_offscreen() and wb._raw.get(name) is None:
                self.wake_intensity_pixels(name)
            self._update_roi_sample_hint()
            return
        name = wb.active_channel()
        if name in wb._params and not wb._inspector_offscreen():
            wb._raw[name] = None
            wb._raw_range.pop(name, None)
            if self.intensity_roi_key() is not None:
                has_record = window_tables.get(self._records(SHARED_TABLE), name) is not None
                wb._ensure_loaded(name)
                # Installing warm pixels synchronizes an existing shared record
                # through pixels_installed, including the histogram.
                if wb._raw.get(name) is None or not has_record:
                    wb._load_params_into_controls(name)
            else:
                wb._load_params_into_controls(name)
        self._update_roi_sample_hint()

    def _workbench_pixels(self, name, blocking=True, resident_only=False):
        """The pixels the Channel Remap workbench works on for `name`.

        The whole slide at the overview level, not the current patch. The
        Intensity window IS that workbench's inspector, and this page opens
        with no patch drawn, so a patch-fed workbench had no channel data at
        all on the landing view: no histogram, disabled sliders, and a
        display mapping that fell back to the page-level copy -- the single
        source of truth silently not in effect.

        One rule whether or not a patch exists. A patch-based window would
        be a different window for the same channel depending on where the
        user happened to draw, and it would not match the seed the full
        image is already drawn with.

        Falls back to the Save-boundary patch source when the loader has no
        pyramid read (fake loaders, a TIFF without levels), which is the
        behaviour every caller had before.
        """
        arr = self._slide_lowres_array(name, blocking=blocking,
                                       resident_only=resident_only)
        if arr is not None:
            return self._roi_intensity_samples(arr)
        if self.intensity_roi_key() != "full_wsi":
            return None
        if resident_only:
            # The fallback below is a live read; a caller that said "answer
            # from what is resident" gets nothing rather than a synchronous
            # decode.
            return None
        provider = getattr(self, "_preview_provider", None)
        if provider is None:
            return None
        from .preview_source_provider import STAGE_CORRECTED
        return provider.get_pixels(name, STAGE_CORRECTED)

    def _workbench_pixels_async(self, name):
        """The Intensity workbench's pixel provider: RESIDENT ONLY.

        The inspector is Block01's, and a user in any step may select any
        channel -- including one this page has never drawn. Reading that
        channel's whole slide here, on the GUI thread, is what the provider
        used to do: 170-230 ms of frozen interface per channel on a small
        slide, seconds on a real one, and on a slide whose read is slow or
        fails the histogram simply never appeared, which is the "most
        channels have no signal in Step1" report.

        So: answer with what is already there, and otherwise ask Block01's
        low-res service for a BACKGROUND read (single-flight per channel,
        capped, checked against the dataset on arrival). The arrival comes
        back through `wake_intensity_pixels`, which installs it into the
        workbench and refills the histogram using the current ROI.
        """
        wb = getattr(self, "_cond_workbench", None)
        key = self.intensity_roi_key()
        if (wb is None or key is None or
                (key != "full_wsi" and
                 (wb._inspector_offscreen() or name != wb.active_channel()))):
            return None
        arr = self._slide_lowres_array(name, blocking=False,
                                       resident_only=True)
        if arr is not None:
            return self._roi_intensity_samples(arr)
        display = getattr(self, "display", None)
        if display is not None and name:
            try:
                display.ensure_lowres([name])
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step0] could not request {name}'s overview: {exc}")
        return None

    def adopt_tissue_lowres(self, channel):
        """An array for `channel` exists somewhere: take it and wake its
        readers. GUI thread only.

        The single arrival entry. Both producers end here -- a viewer's
        overview worker (`_on_channel_overview_ready`) and Block01's own
        low-res reader (`_on_lowres_read` -> `install_tissue_lowres`) -- so
        an array cannot reach one consumer and miss another depending on who
        read it.
        """
        if not channel:
            return False
        # Adopting a viewer's record files it in this page's store under the
        # CURRENT dataset; a record of another slide is refused there.
        if self._slide_lowres_array(channel, blocking=False,
                                    resident_only=True) is None:
            return False
        # THROUGH BLOCK01'S ONE ARRIVAL ENTRY, not a fan-out of this page's
        # own. This used to wake the Intensity inspector here and leave the
        # frame to the caller, which asked for one only when the channel was
        # the one Step0 was showing -- so a channel another step was drawing
        # (a Step1 overlay, a fusion participant) arrived and never appeared.
        # A slot came free: start what the cap held back.
        self._drain_lowres_queue()
        display = getattr(self, "display", None)
        notify = getattr(display, "notify_lowres_arrived", None)
        if notify is not None:
            return bool(notify(channel, owner="view",
                               token=self._dataset_token()))
        self.wake_intensity_pixels(channel)
        return True

    def wake_intensity_pixels(self, channel):
        """A whole-slide array landed: give it to the Intensity workbench.

        Installing it in the shared low-res store is only half of an
        arrival. The workbench holds its own copy of the pixels it draws the
        histogram from, and nothing used to tell it that the array it asked
        for had come back -- so a channel selected in Step1 stayed blank
        until something else happened to activate it again.

        Late arrivals are sampled only for the visible inspector's active
        channel, using the ROI set at the time of arrival.
        """
        wb = getattr(self, "_cond_workbench", None)
        key = self.intensity_roi_key()
        if (wb is None or not channel or key is None or
                (key != "full_wsi" and
                 (wb._inspector_offscreen() or channel != wb.active_channel()))):
            return False
        arr = self._slide_lowres_array(channel, blocking=False,
                                       resident_only=True)
        if arr is None:
            return False
        arr = self._roi_intensity_samples(arr)
        if arr is None:
            self._update_roi_sample_hint()
            return False
        try:
            delivered = bool(wb.deliver_pixels(channel, arr))
            self._update_roi_sample_hint()
            return delivered
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step0] could not hand {channel}'s pixels to Intensity: "
                  f"{exc}")
            return False

    def _provide_channel_pixels(self, name):
        """Pixel provider for the workbench: serve from the preload cache (zero
        IO) when warm, else fall back to a single live read for the current
        patch (lazy-load). Always reads the CURRENT patch."""
        bbox = self._patch_bbox(self.current_patch_idx)
        scheduler = getattr(self, "_preload", None)
        if bbox is not None and scheduler is not None:
            cached = scheduler.resident(bbox, name)
            if cached is not None:
                return cached
        return self._read_cond_patch_channel(name, normalize=False)

    def _cancel_preload(self):
        """Stop speculative reading, without waiting for a reader.

        A read already inside the loader cannot be interrupted; the GUI thread
        joining it is the freeze. So this drops the queue and lets the one in
        flight land -- its result is keyed by bbox and dataset, so it is
        either still useful or ignored.
        """
        scheduler = getattr(self, "_preload", None)
        if scheduler is not None:
            scheduler.stop()

    def _preload_scheduler(self):
        """The one scheduler for this page's patch reads."""
        scheduler = getattr(self, "_preload", None)
        if scheduler is None:
            scheduler = PreloadScheduler(parent=None)
            scheduler.loaded.connect(self._on_preload_loaded)
            self._preload = scheduler
        scheduler.resume()
        scheduler.set_source(self.loader, int(self._dataset_gen))
        return scheduler

    def _patch_bbox(self, patch_idx):
        try:
            bbox = self.patches[patch_idx]
        except (IndexError, TypeError):
            return None
        try:
            y0, y1, x0, x1 = [int(v) for v in bbox]
        except Exception:                                   # noqa: BLE001
            return None
        return (y0, y1, x0, x1)

    def _start_preload(self):
        """Ask for what is on screen, and only then for what might be.

        NOT a restart, and NOT a cache clear -- both were what made a second
        patch expensive. An added patch does not change any other patch's
        bbox, and the cache is keyed by bbox, so every array already read
        stays valid and is reused. What this does is:

        * the CURRENT patch's current channel (and the nucleus reference,
          which is drawn with it) as foreground work;
        * everything else as background work that a reader only picks up when
          no foreground request is waiting.
        """
        if not self.loader or not self.patches:
            return
        channels = self._conditioning_channels()
        if not channels:
            return
        scheduler = self._preload_scheduler()
        current = self._patch_bbox(self.current_patch_idx)
        wanted = [ch for ch in (self.current_channel, self.nucleus_channel)
                  if ch and ch in channels]
        fg = {}
        if current is not None and wanted:
            fg = scheduler.request_many([current], wanted,
                                        priority=preload_scheduler.FOREGROUND)
        rest_bboxes = [bbox for bbox in
                       (self._patch_bbox(i) for i in range(len(self.patches)))
                       if bbox is not None]
        bg = scheduler.request_many(rest_bboxes, channels,
                                    priority=preload_scheduler.BACKGROUND)
        stats = scheduler.stats()
        # Everything an offline reader needs to answer "how many reads were
        # actually made, and how many were the current patch's": counts, not
        # a "started" line.
        perf_trace.mark("step0.preload_request", patches=len(self.patches),
                        channels=len(channels),
                        foreground=int(sum(fg.values())),
                        background_queued=int(bg.get("queued", 0)),
                        background_hit=int(bg.get("hit", 0)),
                        background_dropped=int(bg.get("dropped", 0)),
                        fg_pending=int(stats["foreground_pending"]),
                        bg_pending=int(stats["background_pending"]),
                        in_flight=int(stats["in_flight"]),
                        cache_hits=int(stats["hits"]),
                        cache_misses=int(stats["misses"]),
                        reads=int(stats["reads"]),
                        resident=int(stats["resident"]),
                        max_readers=int(stats["max_readers"]),
                        gen=int(self._dataset_gen))

    def _on_preload_loaded(self, payload):
        """One patch channel arrived.

        Nothing is repainted from here, deliberately. The conditioning
        workbench is fed from the WHOLE SLIDE (f34b497), not from a patch, and
        the compare panels are driven by their own results -- so what a
        finished read changes is only that the NEXT ask for these pixels is
        answered from memory instead of the disk. Repainting here would be a
        redraw nobody asked for, on every one of N x M background reads.
        """
        if int(payload.get("dataset_gen", -1)) != int(self._dataset_gen):
            return          # the slide moved while this read was in flight
        perf_trace.mark("step0.preload_loaded", channel=payload.get("channel"),
                        gen=int(payload.get("dataset_gen", -1)))

    def _sync_step0_to_workbench(self):
        """Feed the workbench from Step0's loader + the whole slide + channel order.

        Marker channels mirror self._channel_order (minus the nucleus/DAPI
        channel). DAPI is supplied as a reference layer only — never a marker.
        Mirrors the old Step1.5 _sync_step15_to_workbench exactly; only the host
        (Step0) and provenance labels differ.

        The PIXELS are the whole slide's overview read (`_workbench_pixels`),
        not the current patch: this page lands on the full image with no
        patch drawn at all, and a workbench fed from a patch had nothing to
        show there.
        """
        if not hasattr(self, "_cond_workbench"):
            return
        # Conditioning is engaged: keep refreshing it on patch changes even after
        # a clear (delete-all). Sticky flag read by _maybe_refresh_conditioning.
        self._conditioning_in_use = True
        # NO patch requirement. The pixels are the whole slide's overview
        # read (`_workbench_pixels`), so the workbench is feedable the
        # moment a dataset is loaded -- which is the state this page lands
        # in, and the state the Intensity window used to open empty in.
        if not self.loader:
            self._cond_workbench.clear_channel_images()
            return

        # Lazy-load (#2 perf): read ONLY the active marker channel here (one
        # read_region) instead of looping over all ~27. The other channels are
        # passed as None placeholders and fetched on-demand by the workbench's
        # pixel provider the first time the user selects them. Per-patch this
        # rebuild resets _raw, so a stale channel is re-read against the new
        # patch the next time it is activated.
        # (#6) Conditioning list = marker channels + DAPI ONLY. DAPI (the nucleus
        # channel) is now a NORMAL conditionable channel — kept in the list, gets
        # Min/Max/Gamma + a default blue swatch, and enters build_config like any
        # marker. Mask / fusion product channels are non-conditioning and are
        # filtered out structurally (by known non-marker keyword, not a marker
        # whitelist) so they never leak into the list.
        channels = [ch for ch in self._channel_order if not _is_non_marker_channel(ch)]
        if not channels:
            self._cond_workbench.clear_channel_images()
            return
        # Preserve the workbench's current selection (active + which channels are
        # checked/visible) across patch switches. On the FIRST load the overlay
        # opens with ONLY DAPI checked + active (QuPath default state).
        if self._cond_workbench.has_channel_data():
            visible = [c for c in self._cond_workbench.visible_channels()
                       if c in channels] or [self.nucleus_channel]
            active = self._cond_workbench.active_channel()
            if active not in channels:
                active = visible[0]
        else:
            visible = [self.nucleus_channel]
            active = self.nucleus_channel
        # The eager (pre-loaded) channel is the active one; other visible channels
        # are lazy-loaded by the overlay recomposite. Make sure `active` is one we
        # actually read eagerly below.
        if active not in channels:
            active = channels[0]
        # ONE colour store: the page answers for every channel (a user pick if
        # there is one, else the same palette-by-index default the workbench
        # would have chosen, DAPI's own blue for the nucleus). Passing the whole
        # map means the two lists cannot drift apart on the first load either.
        colors = {ch: self._channel_color_hex(ch) for ch in channels}
        # Preload integration: serve every channel from the warm cache (zero IO →
        # All-toggle / patch-switch instant). Cold channels stay None (lazy); only
        # the active one is read eagerly so first paint is never blank.
        images, meta = {}, {}
        for ch in channels:
            arr = None
            if ch == active and (self.intensity_roi_key() == "full_wsi" or
                                 not self._cond_workbench._inspector_offscreen()):
                # The ACTIVE channel is served from what is RESIDENT, and
                # asked for in the background when it is not. Reading it here
                # was the last whole-slide decode left on the GUI thread:
                # engaging the workbench is part of opening the Intensity
                # window, so every first open paid for a decode -- and on a
                # slide whose read is slow the window came up frozen rather
                # than empty-then-filled. The arrival fills it
                # (`wake_intensity_pixels`), like every other channel.
                try:
                    a = self._workbench_pixels_async(ch)
                    a = np.asarray(a, np.float32) if a is not None else None
                    if a is not None and a.ndim == 2 and a.size:
                        arr = a
                except Exception as exc:
                    print(f"[Step0] conditioning: skip channel {ch}: {exc}")
            images[ch] = arr            # None => lazy (read on demand)
            # Honest per-channel provenance, independent of pixel data: calibrated
            # from the Step0 patch, NOT proven to match the source Step2 will read.
            meta[ch] = {
                "source": "step0_loader",
                # Honest per-channel note shown in the workbench: saved
                # corrected vs raw-unsaved (the Save boundary, v15 contract).
                "source_note": (self._preview_provider.source_note(ch)
                                if getattr(self, "_preview_provider", None)
                                else ""),
                "intensity_space": "raw_ome_native_float",
                "normalization": "none",
                "step2_compatible": False,
                "step2_pre_remap_source": "unknown",
                "calibration_source_matches_step2": False,
                "fallback_reason": "step0_preview_source_unverified",
            }

        # Honest top-level alignment policy: preview_only + step2_ready=false plus
        # calibration_source_matches_step2=false and source_alignment_mode=
        # partial_or_preview_fallback all force Step2 validation to reject this
        # config even with allow_preview_remap=True. Promotion to Step2-ready is a
        # later v14.5 phase (real source path / shape / intensity-space check).
        source_policy = {
            "source": "step0_loader",
            "intensity_space": "raw_ome_native_float",
            "normalization": "none",
            "scope": "step0_pre_segmentation",
            "preview_only": True,
            "step2_ready": False,
            "step2_pre_remap_source": "unknown",
            "calibration_source_matches_step2": False,
            "source_alignment_mode": "partial_or_preview_fallback",
            "alignment_note": (
                "Step0 preview config calibrated from the current patch via "
                "OMETIFFLoader. Source alignment with Step2 has not yet been "
                "verified. This config must not be promoted to Step2-ready until "
                "v14.5 source path, shape, and intensity-space validation succeeds."),
        }
        source_policy.update(self._calibration_source_identity())
        self._cond_workbench.set_channel_images(
            images,
            context={"region": "whole_slide_overview", "step": "step0"},
            source="manual", source_policy=source_policy, channel_metadata=meta,
            colors=colors, active=active, visible=visible,
            # The pixels are the whole slide's overview read, which does not
            # change while the dataset does not, so a re-sync must NOT move
            # any window it already handed out: these params ARE this page's
            # display mapping (`_display_mapping_for`). Only channels that
            # are missing or still provisional get seeded here. A dataset
            # switch is a different channel set (or a clear), which reseeds.
            preserve_params=True)
        replaced = self._apply_workspace_intensity()
        # A replacement already restored the editor during installation.
        if not replaced:
            self._restore_editor_windows()
        # No separate DAPI reference read: DAPI is a normal channel in `images`
        # above and is lazy-loaded on demand like any other (#2-new).
        print(f"[Step0] conditioning workbench synced: {len(images)} channels "
              f"(markers + DAPI) from the whole slide's overview level")

    def _calibration_source_identity(self):
        """Identity of the source the Step0 workbench actually calibrated on.

        Record-only. The full source geometry is the loader's whole-image shape
        (the image the patch was cropped from), NOT the patch shape. If the loader
        cannot provide path/shape, the value is null and the config simply cannot
        be promoted later — never guessed from ROI defaults.
        """
        path = getattr(self.loader, "filepath", None)
        path = os.path.abspath(path) if path else None
        shp = getattr(self.loader, "shape", None)
        source_shape = None
        if shp and len(tuple(shp)) >= 2 and int(shp[0]) > 0 and int(shp[1]) > 0:
            source_shape = [int(shp[0]), int(shp[1])]  # [H, W]
        bbox = None
        if self.patches and 0 <= self.current_patch_idx < len(self.patches):
            y0, y1, x0, x1 = self.patches[self.current_patch_idx]
            bbox = [int(y0), int(y1), int(x0), int(x1)]
        return {
            "calibration_source_path": path,
            "calibration_source_kind": "raw_ome",
            "calibration_source_shape": source_shape,
            "calibration_intensity_space": "raw_ome_native_float",
            "calibration_patch_bbox": bbox,
            "calibration_patch_index": int(self.current_patch_idx),
        }

    def _step0_conditioning_out_dir(self):
        """Physical storage dir for the Step0 preview remap config.

        Unified with the ROI's Step0 outputs: when a Step0 ROI context exists,
        write the remap config next to corrected_channels.zarr at
        <roi_dir>/step0/ (self._roi_context["step_dirs"]["step0"]). Only when no
        ROI context has been created yet (a bare preview before any Step0
        Save-and-continue) does it fall back to the legacy
        <output_dir>/step1_5/channel_remap_configs/ location.
        """
        ctx = getattr(self, "_roi_context", None)
        if ctx:
            step0_dir = (ctx.get("step_dirs") or {}).get("step0")
            if step0_dir:
                return step0_dir
        base = self.output_dir or OUTPUT_DIR
        return os.path.join(base, "step1_5", "channel_remap_configs")

    def set_channel_source_request(self, channel_name, requested_source):
        """Set a channel's SourceRequest (raw_ome | corrected_zarr). Default raw.

        Internal/test-hook entry point — the visible per-channel selector UI is
        deferred. Records intent only; the actual source identity is derived from
        pixels at save time."""
        self._channel_source_requests[str(channel_name)] = str(requested_source)

    def _corrected_zarr_path(self):
        """Corrected zarr path the loader currently knows about, or None."""
        return getattr(self.loader, "_corrected_zarr_path", None)

    def _corrected_available_channels(self, channel_names, roi_name=None):
        """Channels that have REAL corrected pixel arrays in corrected_channels.zarr.

        Grounded in actual array availability, not a stale UI decision: a channel
        counts only if the resolver's own opener can open its corrected array
        (roi_name=None -> scans every ROI group). Uses open_corrected_channel_array
        so availability == resolvability (a channel that would fall back to raw at
        resolve time is NOT reported available -> never defaults to fake corrected).
        """
        corrected_zarr = self._corrected_zarr_path()
        if not corrected_zarr:
            return set()
        avail = set()
        for ch in channel_names:
            if open_corrected_channel_array(corrected_zarr, ch, roi_name) is not None:
                avail.add(ch)
        return avail

    def _apply_source_aware_identity(self, cfg, roi=None):
        """v14.5b: stamp per-channel SourceRequest + CalibrationSourceIdentity and
        a top-level source_mixture_mode + camp_source_policy into a PREVIEW config.

        SourceRequest = what was asked for (per-channel map, default raw_ome).
        CalibrationSourceIdentity = derived from the ACTUAL opened pixel source
        (Strategy B fallback recorded honestly). source_mixture_mode is derived
        from the actual identities, never from the requests. Never sets step2_ready.

        v14.5b.1 Strategy A — NO partial source-aware config: if ANY conditioned
        channel fails identity resolution (e.g. neither corrected nor raw can be
        read, or the resolved identity is invalid), raise SourceAwareIdentityError
        and stamp NOTHING. source_mixture_mode is computed only after every channel
        resolved successfully — never from a partial subset.
        """
        channels = cfg.get("channels") or {}
        if not channels:
            return cfg
        patch_bbox = None
        if roi is not None:
            bbox = roi.get("bbox_fullres")
            if bbox and len(bbox) == 4:
                patch_bbox = [int(v) for v in bbox]
        elif self.patches and 0 <= self.current_patch_idx < len(self.patches):
            y0, y1, x0, x1 = self.patches[self.current_patch_idx]
            patch_bbox = [int(y0), int(y1), int(x0), int(x1)]
        raw_path = getattr(self.loader, "filepath", None)
        ch_map = getattr(self.loader, "ch_map", {}) or {}
        corrected_zarr = self._corrected_zarr_path()

        def _read_raw(ch):
            # Source identity must describe the pixels Intensity was actually
            # calibrated on.  That workspace is whole-slide/overview based and
            # remains valid when no preview patch exists; the old patch reader
            # returned None in that normal state and leaked an ``arr.shape[1]``
            # IndexError from the schema helper during Save.
            wb = getattr(self, "_cond_workbench", None)
            raw = (getattr(wb, "_raw", {}) or {}).get(ch) if wb and roi is None else None
            if raw is None:
                raw = self._slide_lowres_array(ch) if roi is not None else self._workbench_pixels(ch)
            if raw is None:
                raise RuntimeError(
                    f"no Intensity calibration pixels are available for {ch!r}")
            return raw

        # Auto-source default: a channel with REAL corrected data defaults to
        # corrected_zarr; one without stays raw_ome. Availability is grounded in
        # the actual corrected arrays on disk (not a stale UI decision), so a
        # channel is never defaulted to a corrected source that does not exist.
        roi_name = roi.get("name") if roi else None
        corrected_available = self._corrected_available_channels(list(channels.keys()), roi_name)

        # Resolve ALL channels first; only commit to cfg if every one succeeds.
        resolved = []
        for ch in channels:
            # Precedence: an EXPLICIT user source choice always wins (manual raw
            # override of a corrected channel survives every later save/sync).
            # Only when the user has NOT chosen does auto-detection pick the
            # default: corrected_zarr iff real corrected data exists, else raw_ome.
            if ch in self._channel_source_requests:
                requested = self._channel_source_requests[ch]
                user_selected = True
            elif ch in corrected_available:
                requested = REQUESTED_SOURCE_CORRECTED_ZARR
                user_selected = False
            else:
                requested = REQUESTED_SOURCE_RAW_OME
                user_selected = False
            try:
                req, csi = resolve_channel_calibration(
                    ch, requested,
                    read_raw=_read_raw, raw_path=raw_path,
                    channel_index=ch_map.get(ch), patch_bbox=patch_bbox,
                    corrected_zarr_path=corrected_zarr, roi_name=roi_name,
                    user_selected=user_selected)
            except SourceAwareIdentityError:
                raise
            except Exception as exc:
                # Whole-save failure: do not silently skip the channel.
                raise SourceAwareIdentityError(
                    channel=ch, requested_source=requested, cause=exc)
            errs = validate_calibration_source_identity(csi)
            if errs:
                raise SourceAwareIdentityError(
                    channel=ch, requested_source=requested,
                    message="invalid calibration_source_identity: " + "; ".join(errs))
            resolved.append((ch, req, csi))

        # All channels succeeded — commit identities and derive mixture mode.
        identities = []
        for ch, req, csi in resolved:
            channels[ch]["source_request"] = req
            channels[ch]["calibration_source_identity"] = csi
            identities.append(csi)
        mode = source_mixture_mode_from_identities(identities)
        if mode is not None:
            cfg["source_mixture_mode"] = mode
        # Default safe camp policy (corrected nonlinear -> never silently in camp/Gi).
        cfg.setdefault("camp_source_policy", DEFAULT_CAMP_SOURCE_POLICY)
        return cfg

    def _persist_step0_remap_config(self, *, notify=False):
        """Validate and persist the active Intensity remap before Step0 handoff.

        The former Remap tab had a separate Save button. Background Correction's
        Save is now the single transaction boundary, so this helper is silent on
        success unless invoked by the legacy/private convenience wrapper below.
        No workbench data means the user never opened or edited Intensity and is
        a valid no-remap state. Any real validation or provenance failure blocks
        the downstream handoff instead of silently dropping the user's mapping.
        """
        wb = getattr(self, "_cond_workbench", None)
        cfg = self._step0_roi_save_config(wb, blocking=True)
        # Stamp source-aware identity only after the corrected store has been
        # reconciled. This makes the saved provenance describe the pixels Step1
        # will actually receive, not the pre-Save raw preview.
        try:
            for rid, roi in self._intensity_save_rois():
                child = dict(cfg, channels=cfg["rois"][rid]["channels"])
                self._apply_source_aware_identity(child, roi)
                for field in ("source_mixture_mode", "camp_source_policy"):
                    if field in child:
                        cfg["rois"][rid][field] = child[field]
        except SourceAwareIdentityError as exc:
            QMessageBox.warning(
                self, "Source identity failed",
                f"Cannot save source-aware preview config: channel "
                f"'{exc.channel}' source identity could not be resolved "
                f"(requested {exc.requested_source}).\n{exc.message}")
            return False
        out_dir = self._step0_conditioning_out_dir()
        cfg["created_from_step"] = CREATED_FROM_STEP0_CONDITIONING
        cfg["ui_context"] = "Step0: Background Correction / Intensity"
        cfg["storage_dir"] = out_dir
        cfg["legacy_storage_path"] = out_dir
        os.makedirs(out_dir, exist_ok=True)
        path = self._step0_conditioning_config_path()
        try:
            # save_channel_remap_config validates before writing.
            save_channel_remap_config(cfg, path)
        except ValueError as exc:
            QMessageBox.warning(self, "Save failed", str(exc))
            return False
        self._last_saved_remap_path = path
        print(f"[Step0] saved channel remap config -> {path}")
        left = list(self.__dict__.get("_save_unwindowed") or ())
        if left:
            # docs/v17_step0_placeholder_windows_plan.md §2.2: never a 0..1
            # placeholder; these are still being read in the background
            print(f"[Step0] {len(left)} channel(s) saved without a window (still being read): {left[:8]}")
            self._warn_load_row(
                f"{len(left)} channel(s) had no display window yet (their overview is still being read) "
                "and were saved without one. They are shown with an automatic window; Save again "
                "in a moment to store it.")
        if notify:
            QMessageBox.information(
                self, "Saved", f"Saved channel remap:\n{path}")
        return True

    @staticmethod
    def _intensity_state_from_config(cfg):
        """Return only user-controlled Intensity values from a remap config.

        Source identities and observed pixel ranges are derived metadata.  They
        must not turn an otherwise unchanged Save into a write.  Conversely,
        every persisted display control participates in this comparison.
        """
        cfg = cfg or {}
        if "rois" in cfg:
            return {"rois": {rid: {"name": entry.get("name", ""),
                                    "channels": Step0Page._intensity_state_from_config({"channels": entry.get("channels", {})})["channels"]}
                             for rid, entry in sorted(cfg["rois"].items())}}
        keys = ("enabled", "min", "max", "brightness", "contrast", "gamma",
                "opacity", "weight", "auto")
        channels = {}
        for name, params in sorted((cfg.get("channels") or {}).items()):
            normalized = normalize_channel_remap_params(params)
            channels[str(name)] = {key: normalized[key] for key in keys}
        return {
            "auto_saturation": float(cfg.get("auto_saturation", 0.1)),
            "channels": channels,
        }

    def _intensity_settings_changed(self):
        """Whether the visible Intensity controls differ from the saved file."""
        wb = getattr(self, "_cond_workbench", None)
        cfg = self._step0_roi_save_config(wb)
        current = self._intensity_state_from_config(cfg)
        path = self._step0_conditioning_config_path()
        try:
            with open(path, "r", encoding="utf-8") as f:
                saved = self._intensity_state_from_config(json.load(f))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return True
        return current != saved

    def _step0_save_params(self):
        """What Step0's Save writes per channel: STEP0's records, whatever the
        Intensity window is showing. A channel with no real window gets one
        now from its overview when that is in memory (the on-screen seed's
        rule, filed through the seed path); otherwise it is LEFT OUT -- never
        the 0..1 placeholder, which saturates 8/16-bit pixels
        (docs/v17_step0_placeholder_windows_plan.md §2.2). The left-out
        channels are in `_save_unwindowed`."""
        wb = getattr(self, "_cond_workbench", None)
        names = list(getattr(wb, "_names", ()) or self._conditioning_channels())
        records = self._records(STEP0_TABLE)
        out, missing = {}, []
        for n in names:
            p = window_tables.get(records, n)
            if p is not None and (window_tables.is_user(records, n) or not self._is_stored_placeholder(p)):
                out[n] = dict(p)                      # a typed window is never a placeholder
                continue
            seeded = self._seed_for_save(n, records)
            if seeded is None:
                missing.append(n)
            else:
                out[n] = seeded
        self._save_unwindowed = missing
        return out

    def _seed_for_save(self, ch, records):
        """`ch`'s automatic window from its overview IN MEMORY, filed like an
        on-screen seed (`fill_seed`; its persistence files Step0's record and
        syncs the editor), or None when the overview is not here yet (its read
        is asked for, in the background)."""
        arr = self._slide_lowres_array(ch, blocking=False)
        if arr is None:
            return None
        lo, hi = seed_display_range(arr)
        stale = self._is_stored_placeholder(window_tables.get(records, ch))
        if stale:
            records["params"].pop(ch, None)            # a placeholder is not a window
        state = getattr(getattr(self, "display", None), "state", None)
        if state is not None:
            try:
                if stale and state.mapping(ch, table=STEP0_TABLE) == (0.0, 1.0, 1.0):
                    # the same placeholder in the state: replaced there too, as a
                    # seed (its persistence files the record and syncs the editor)
                    state.set_mapping(ch, lo, hi, 1.0, origin="seed", table=STEP0_TABLE)
                self._file_seed(ch, lo, hi)
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step0] could not file {ch}'s window: {exc}")
        p = window_tables.get(records, ch)
        if p is not None and not self._is_stored_placeholder(p):
            return dict(p)
        return window_tables.window_params(lo, hi, 1.0, auto=True)

    def _intensity_save_rois(self):
        host = self._main_window_holding_this_page()
        rois = list(self._roi_model.rois)
        if not rois or self._is_full_wsi_mode():
            return [("full_wsi", None)]
        if host is not None:
            return [(host._roi_id(roi), roi) for roi in rois]
        from ...core.project_identity import region_id_of_roi
        slide = (workspace_session.slide_id_of(getattr(self, "ome_path", ""))
                 or str(getattr(self, "ome_path", "") or self._dataset_token()))
        return [(region_id_of_roi(slide, roi), roi) for roi in rois]

    def _snapshot_roi_windows(self):
        key = self.intensity_roi_key()
        if not hasattr(self, "_roi_window_records"):
            self._roi_window_records = {}
        if key is not None:
            current = self._records(SHARED_TABLE)
            self._roi_window_records[key] = {"params": window_tables.export(current),
                                             "user_adjusted": set(current["user_adjusted"])}

    def _apply_windows_to_rois(self, targets):
        self._snapshot_roi_windows()
        source = self._roi_window_records.get(self.intensity_roi_key(), {})
        for rid in targets:
            if rid == self.intensity_roi_key():
                continue
            target = self._roi_window_records.setdefault(rid, {"params": {}, "user_adjusted": set()})
            for channel, params in source.get("params", {}).items():
                if channel not in source.get("user_adjusted", ()) and self._is_stored_placeholder(params):
                    continue
                base = dict(target["params"].get(channel) or default_channel_remap_params())
                lo, hi, gamma = window_tables.window_of(params)
                base.update(min=lo, max=hi, gamma=gamma, auto=False)
                window_tables.put(target, channel, base, user=True)
        self.rm_save_shared_windows()

    def _apply_windows_all_rois(self):
        self._apply_windows_to_rois([rid for rid, roi in self._intensity_save_rois() if roi is not None])

    def _choose_apply_windows_rois(self):
        rois = self._intensity_save_rois()
        current = self.intensity_roi_key()
        source = next(((i, roi) for i, (rid, roi) in enumerate(rois) if rid == current), None)
        if source is None or source[1] is None:
            return
        index, roi = source
        name = roi.get("name") or f"ROI {index + 1}"
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(f"Apply {name} settings to…")
        layout = QtWidgets.QVBoxLayout(dlg)
        layout.addWidget(QtWidgets.QLabel(f"Copy Min/Max/Gamma of all channels from R{index + 1} {name} to:"))
        choices = []
        for i, (rid, target) in enumerate(rois):
            if rid == current or target is None:
                continue
            box = QtWidgets.QCheckBox(f"R{i + 1}  {target.get('name') or f'ROI {i + 1}'}")
            layout.addWidget(box)
            choices.append((rid, box))
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        if dlg.exec() == QtWidgets.QDialog.Accepted:
            self._apply_windows_to_rois([rid for rid, box in choices if box.isChecked()])

    def _step0_roi_save_config(self, wb, blocking=False):
        cfg = self._step0_save_config(wb)
        cfg.pop("channels", None)
        cfg["rois"] = {}
        missing = []
        record = self._records(SHARED_TABLE)
        for rid, roi in self._intensity_save_rois():
            channels = {ch: dict(p) for ch, p in record.get("params", {}).items()
                        if ch in record.get("user_adjusted", ()) or not self._is_stored_placeholder(p)}
            for ch in self._conditioning_channels():
                if ch in channels:
                    continue
                arr = self._slide_lowres_array(ch, blocking=blocking)
                if arr is None or not np.asarray(arr).size:
                    missing.append(f"{rid}:{ch}")
                    continue
                lo, hi = seed_display_range(arr)
                channels[ch] = window_tables.window_params(lo, hi, auto=True)
            cfg["rois"][rid] = {"name": roi.get("name", "") if roi else "Full slide", "channels": channels}
        self._save_unwindowed = missing
        return cfg

    def _step0_save_config(self, wb):
        """The remap config the Save writes and the change check compares:
        `build_config` would fill a channel `_step0_save_params` left out
        with the editor's own (0..1) params, so the built channels are
        limited to the exported ones."""
        params = self._step0_save_params()
        if wb is not None and wb.has_channel_data():
            cfg = wb.build_config(params=params)
        else:
            try:
                cfg = load_channel_remap_config(self._step0_conditioning_config_path())
            except (OSError, ValueError):
                from ...utils.channel_remap_config import default_channel_remap_config
                cfg = default_channel_remap_config()
            cfg["channels"] = {n: dict((cfg.get("channels") or {}).get(n) or {}, **p)
                               for n, p in params.items()}
        cfg["channels"] = {n: e for n, e in (cfg.get("channels") or {}).items() if n in params}
        return cfg

    def _slide_is_integer(self):
        """Whether the slide FILE's pixels are integers (uint8 / uint16),
        from its first page, once per dataset. The overview and editor
        arrays are float32 and cannot say. False when unknown."""
        token = self._dataset_token()
        hit = self.__dict__.get("_slide_int")
        if hit is not None and hit[0] == token:
            return hit[1]
        answer = False
        path = (getattr(getattr(self, "loader", None), "filepath", None)
                or getattr(self, "ome_path", None))
        if path and os.path.isfile(str(path)):
            try:
                import tifffile
                with tifffile.TiffFile(str(path)) as tf:
                    answer = np.dtype(tf.pages[0].dtype).kind in "ui"
            except Exception:                               # noqa: BLE001
                answer = False
        self._slide_int = (token, answer)
        return answer

    def _is_stored_placeholder(self, params):
        """A stored 0..1 placeholder on an integer slide (plan §2.3)."""
        return params is not None and window_tables.is_placeholder(params) and self._slide_is_integer()

    def _request_all_overviews(self):
        """Ask the shared low-res store for every channel's overview, in the
        background, so a Save finds them in memory (plan §2.1). The store's
        own owner rule decides who reads; nothing is read here."""
        display = getattr(self, "display", None)
        names = list(getattr(self, "_channel_order", ()) or ())
        if display is None or not names:
            return
        try:
            display.ensure_lowres(names)
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step0] could not request the channels' overviews: {exc}")

    def _correction_settings_changed(self, config, config_path):
        """Whether the current correction controls differ from the saved file."""
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return True
        return self._clean_correction_config(config) != self._clean_correction_config(saved)

    def _show_save_no_changes(self):
        host = self._main_window_holding_this_page()
        if host is not None and not getattr(host, "step0_done", False):
            published = self._published_handoff()
            if published:
                step0_dir, manifest_path, zarr_path, config, manifest = published
                roi_path, patch_path = step0_handoff.manifest_geometry_paths(manifest, step0_dir)
                saved_rois = workspace_session._load(roi_path) or []
                saved_patches = workspace_session._load(patch_path) or []
                current_rois = self._standard_rois()
                current_patches = self._standard_patches(current_rois)
                if (os.path.exists(zarr_path)
                        and step0_handoff.roi_records_match(current_rois, saved_rois)
                        and step0_handoff.geometry_bboxes(current_patches) == step0_handoff.geometry_bboxes(saved_patches)
                        and step0_handoff.patch_identities(current_patches) == step0_handoff.patch_identities(saved_patches)):
                    manifest = dict(manifest, step0_roi_result_path=manifest_path)
                    self._geometry_persist_state = "staged"
                    self.step0_complete.emit(self._handoff_payload(
                        config, saved_rois, manifest.get("corrected_decisions") or {}, manifest, zarr_path))
        QMessageBox.information(
            self, "No changes",
            "No changes. Nothing saved.")

    def _save_step0_remap_config(self):
        """Private compatibility entry; the visible Save uses `_emit_complete`."""
        return self._persist_step0_remap_config(notify=True)

    def _step0_conditioning_config_path(self):
        """Canonical Step0 remap-config file for the current run/ROI. Stable name
        so the normal Save overwrites it on every save (no per-save timestamped
        files, no user-chosen location)."""
        return os.path.join(self._step0_conditioning_out_dir(),
                            "step0_channel_remap.json")

    # ── v14.2a Tissue Preview / ROI Navigator popup ──────────────────────────
    #  Block01 owns the one floating TissueNavigatorPopup; this page supplies
    #  its ROI/patch contents. Creation/show/hide is side-effect free (no
    #  files/configs/outputs). Without loaded data the popup shows a
    #  missing-context hint instead of crashing.
    def _ensure_tissue_navigator(self):
        """The ONE Tissue Preview popup. Block01's, asked for, not made here.

        This page used to construct, hold and tear the popup down, which made
        every other step's access to a global window a call into a Step0
        object that has to be alive and current. It now provides the popup's
        CONTENT -- the ROI/patch toolbar, the lists, the wiring over the one
        ROI model -- through `furnish_navigator`, and nothing else.
        """
        return self.display.ensure_navigator()

    # ── the navigator content port ────────────────────────────────────────
    def navigator_loader(self):
        return self.loader

    def navigator_nucleus_channel(self):
        return self.nucleus_channel

    def furnish_navigator(self, popup):
        """Put this page's ROI/patch editor into the shared popup.

        Called ONCE, by the services layer, straight after it constructs the
        window. Everything here is about the single ROI model: the popup's
        overview is a view/editor over it and never an independent store.
        """
        # restore-region-selector: host the analysis-region selector (ROI vs
        # Full WSI) in the popup, alongside the ROI drawing it controls. The
        # widget + handler come from this page; reparenting preserves signals.
        # restore-roi-patch-toolbar: host the ROI/patch drawing toolbar (mode
        # switches + ROI/patch lists) in the popup, with the overview it draws
        # on. _set_draw_mode targets the popup overview via _drawing_overview.
        popup.set_roi_toolbar(self._roi_patch_toolbar)
        # (navigator-layout) ROI/Patch lists below the overview (3/5 overview,
        # 1/5 each list). Mode buttons stay above via set_roi_toolbar.
        popup.set_roi_lists(self._roi_patch_lists)
        popup.overview.patch_id_allocator = self._roi_model.allocate_patch_id
        # Feed the popup overview from the SINGLE model (no file IO).
        self._feed_popup_from_model()
        callback = getattr(self, "roi_blocks_changed", None)
        if callable(callback):
            callback()
        # Adopt popup-overview edits into the same model and mirror them back
        # to the Step0 overview.
        popup.overview.patches_changed.connect(
            lambda *_: self._reconcile_roi_edit(popup.overview))
        popup.overview.rois_changed.connect(
            lambda *_: self._reconcile_roi_edit(popup.overview))
        # A click on the tissue -> the full image jumps there.
        popup.overview.navigate_requested.connect(self._on_tissue_navigate)
        # Clicking a patch in the navigator highlights it in the patch list
        # (the navigator's overview is the one the user actually draws on).
        popup.overview.patch_selection_changed.connect(
            self._on_overview_patch_selected)
        popup.bind_dataset(self._dataset_token(), loader=self.loader,
                           nuc_ch=self.nucleus_channel)

    # The two shared windows, read through Block01. Properties rather than
    # fields because they are not this page's to hold: the services layer
    # constructs them, keeps them across every step and closes them once.
    # Every existing reader -- this page, its tests -- keeps working, and
    # none of them can make, replace or destroy a window by writing here.
    @property
    def _tissue_navigator_popup(self):
        return self.display.navigator()

    @property
    def _intensity_window(self):
        return self.display.intensity_window()

    @property
    def _intensity_panel(self):
        return self.display.intensity_panel()

    # ── v14.2b single-model ROI bridge ───────────────────────────────────────
    def _registered_roi_overviews(self):
        """Every OverviewPanel that is a view/editor over the single ROI model."""
        panels = [self.overview]
        if self._tissue_navigator_popup is not None:
            panels.append(self._tissue_navigator_popup.overview)
        return panels

    def _dataset_token(self):
        """This page's identity for the slide it is showing.

        The generation AND the path: the generation alone repeats across
        pages/sessions, and the path alone does not change when the same file
        is reloaded. Panels, host-pushed pictures and overview reads are all
        checked against this, because none of them can be identified by the
        loader object, the channel names or the image shape -- two slides of
        one panel have the same channels and can have the same shape.
        """
        return (int(getattr(self, "_dataset_gen", 0)),
                os.path.abspath(self.ome_path) if self.ome_path else "")

    def _bind_panels_to_dataset(self):
        """Put every Tissue Preview on the CURRENT dataset, now.

        Called at the commit point, before the rest of the reload -- the
        rebuilds, the ROI reset, the popup feed. That ordering is the
        contract: the previous slide leaves the screen because the switch was
        committed, not because a later step happened to run. Each panel drops
        its pixels, invalidates the read it has in flight and records the new
        dataset, so a late result or a host push from the previous slide is
        refused by identity rather than by luck.

        And it is CHECKED. `bind_dataset` cannot raise, but it can fail (a
        widget that refuses to clear), and a panel that failed is a panel that
        may still be showing slide A while this page says it is showing B.
        The failures are collected and returned; the caller reports them
        instead of announcing a clean load.
        """
        token = self._dataset_token()
        # Block01's display layer takes the same token at the same moment:
        # a Tissue Preview frame in flight, a pending frame revision and any
        # worker result for the previous slide become structurally stale
        # here, refused on arrival rather than cancelled in some particular
        # order. Done through the coordinator, not per panel, because the
        # frame that would overwrite them has not been composed yet.
        self.display.coordinator.bind_dataset(token)
        failed = []
        popup = self._tissue_navigator_popup
        for panel in self._registered_roi_overviews():
            owner = (popup if (popup is not None
                               and panel is popup.overview) else panel)
            # Through the popup where there is one: it owns the marker that
            # says which dataset its thumbnail was loaded for, and a host
            # setting that field itself is a second, partial transition.
            try:
                ok = owner.bind_dataset(token, loader=self.loader,
                                        nuc_ch=self.nucleus_channel)
            except Exception as exc:                        # noqa: BLE001
                ok = False
                print(f"[Step0] a tissue panel could not be rebound: {exc}")
            if not ok or not panel.is_empty():
                failed.append(panel)
        dataset_trace.note("page.bind", token=token,
                           panels=len(self._registered_roi_overviews()),
                           failed=len(failed),
                           loader=dataset_trace.ident(self.loader))
        return failed

    def _feed_popup_from_model(self):
        """Render the popup overview from the single model (loader/nuc/rois/patches)."""
        popup = self._tissue_navigator_popup
        if popup is None:
            return
        m = self._roi_model
        popup.set_overview_context(
            loader=m.loader, nuc_ch=m.nucleus_channel,
            rois=list(m.rois), patches=list(m.patches),
            full_wsi_mode=m.full_wsi_mode,
            dataset_token=self._dataset_token())

    def _reconcile_roi_edit(self, source_panel):
        """Single-model write-back: adopt the edited panel's authoritative state
        into the ONE model, then re-render every OTHER overview from the model.

        Correctness comes from one source of truth + re-render after every edit,
        not from pushing state between two panel stores."""
        if self._roi_sync_guard:
            return
        self._roi_sync_guard = True
        try:
            perf_trace.mark("patch.reconcile_in",
                            patches=len(source_panel._patch_coords() or []))
            self._roi_model.adopt(
                rois=source_panel.get_rois(),
                patches=source_panel._patch_coords(),
                full_wsi_mode=getattr(source_panel, "full_wsi_mode", False),
            )
            for panel in self._registered_roi_overviews():
                if panel is source_panel:
                    continue
                panel.set_rois_and_patches(
                    list(self._roi_model.rois), list(self._roi_model.patches),
                    self._roi_model.full_wsi_mode)
            if self._tissue_navigator_popup is not None:
                self._tissue_navigator_popup._refresh_bar_text()
            # Refresh Step0's own ROI widgets when the edit came from elsewhere
            # (the Step0 overview's own signal already refreshed them).
            if source_panel is not self.overview:
                self._on_patches_changed(list(self._roi_model.patches))
            # A completed edit is a commit: `patches_changed` fires once per
            # finished gesture (drags preview through `_preview_patch_geometry`
            # and stay silent), so this is edit-end persistence, not per-move.
            with perf_trace.span("patch.persist"):
                self._persist_geometry_edit()
            callback = getattr(self, "roi_blocks_changed", None)
            if callable(callback):
                callback()
        finally:
            self._roi_sync_guard = False

    # ── geometry-only handoff commit ─────────────────────────────────────────
    def _published_handoff(self):
        """The handoff Step0 has already published, or None.

        Returns (step0_dir, manifest_path, corrected_zarr_path, correction
        config, manifest), every path absolute (`step0_handoff` resolves the
        project-relative records). Before the first Save there is nothing to
        update and edits stay staged for that Save, exactly as they always have.
        """
        ctx = getattr(self, "_roi_context", None)
        if not ctx:
            return None
        step0_dir = (ctx.get("step_dirs") or {}).get("step0") or ""
        return step0_handoff.published_handoff(step0_dir) if step0_dir else None

    @staticmethod
    def _geometry_bboxes(items):
        out = []
        for item in items or []:
            bbox = item.get("bbox_fullres") if isinstance(item, dict) else item
            if bbox and len(bbox) == 4:
                out.append([int(v) for v in bbox])
        return out

    def _published_geometry(self, step0_dir):
        """(roi bboxes, patch bboxes) as the published MANIFEST describes them.

        One implementation, in `step0_handoff`: patch geometry is published
        under a revision-named file now, and reading `patch_config.json` by
        name would answer with the compatibility copy instead of with what the
        current manifest points at.
        """
        return step0_handoff.published_geometry(step0_dir)

    # ── display mapping: draft in memory, committed on Save ──────────────────
    def set_intensity_editing_enabled(self, enabled):
        """Freeze or release the Intensity controls, from this page's button.

        A LOCK, held by Block01, for a job that is running with a frozen copy
        of the mapping -- an edit landing mid-run would leave the screen and
        the file it is writing out of step for the length of the run. Never a
        step policy: Min/Max/Gamma are editable in Step0, Step1, Step2 and
        Step3 alike.
        """
        if enabled:
            self.display.unlock_intensity()
        else:
            self.display.lock_intensity("a job is using a frozen copy of the "
                                        "display mapping")
        return True

    def apply_intensity_policy(self, editable):
        """The Intensity content port's half: this page's own entry follows."""
        btn = getattr(self, "_btn_intensity_window", None)
        if btn is not None:
            btn.setEnabled(bool(editable))
        panel = getattr(getattr(self, "_cond_workbench", None), "_inspector", None)
        if panel is not None and self.intensity_roi_key() is None:
            panel.setEnabled(False)
            panel.setToolTip("Open an ROI first.")

    def display_mapping_draft(self):
        """The Min/Max/Gamma the user is looking at RIGHT NOW.

        The Intensity window edits the workbench's params in memory; nothing is
        written until a Save commits them. Another step that wants to show what
        the user is adjusting reads this, and only this.  Channels whose params
        are still the provisional placeholder are left out: reading that back as
        a display window saturates the whole image.
        """
        # STEP1'S table (user ruling 2026-10-27): the shared records, real
        # windows only -- never Step0's own, whatever the window is showing.
        return window_tables.export(self._records(SHARED_TABLE))

    def display_mapping_for_preview(self, channels=None, blocking=True,
                                    resident_only=False,
                                    computed_only=False):
        """The draft, completed with the same automatic windows a Save freezes.

        A project whose Intensity window has never been opened still has to draw
        something, and it must be the same something the Save will write — not a
        percentile of whichever patch is on screen. The automatic windows are
        memoised per channel so a redraw does not re-read the slide.

        `channels=None` means every channel the loader has, which is what a
        Save wants: it is about to fuse all of them and each one needs an
        explicit window. A LIST means exactly those, and an empty list means
        none -- the distinction matters because a render callback asks for the
        channels it is drawing, and treating an empty list as "all" is how the
        first frame after a patch was drawn spent 7.47 seconds seeding windows
        for 28 channels it did not show.

        `resident_only=True` is the weaker of the two refusals: do not READ,
        but if the pixels happen to be resident, compute the window from
        them. That still means a percentile pass over a whole-slide array,
        which is most of the ~267 ms measured per channel, so it is not
        enough for a caller on the GUI thread.

        `computed_only=True` is that caller's answer: the draft plus the
        automatic windows ALREADY computed, and nothing else -- no pixel
        access of any kind, no percentile, no memoisation. A channel whose
        window has not been worked out yet is simply absent, and the frame
        worker draws it from the patch it is holding until the real window
        exists.
        """
        draft = self.display_mapping_draft()
        if channels is None:
            names = []
            if self.loader is not None:
                try:
                    names = list(self.loader.channel_names())
                except Exception:
                    names = []
        else:
            names = [str(ch) for ch in channels]
        for ch in names:
            if ch in draft:
                continue
            if computed_only:
                auto = self._auto_window_cache.get(ch)
                if auto is not None:
                    draft[ch] = dict(auto)
                continue
            if ch not in self._auto_window_cache:
                auto = self._auto_display_window(
                    ch, blocking=blocking, resident_only=resident_only)
                if auto is None and resident_only:
                    # Not "this channel has no window", but "not yet": leave
                    # the cache empty so the next attempt, once the pixels are
                    # in, computes it.
                    continue
                self._auto_window_cache[ch] = auto
            auto = self._auto_window_cache[ch]
            if auto is not None:
                draft[ch] = dict(auto)
        return draft

    def _auto_display_window(self, channel, blocking=True,
                             resident_only=False):
        """A stable automatic window for a channel nobody tuned.

        Computed ONCE, from the whole-slide overview — the same pixels for
        every patch, region and tile — so that the mapping cannot depend on
        which crop happened to be on screen or how the Save dialog split the
        image into tiles. Returns None when the pixels are not available.

        `resident_only=True` refuses to fetch them: this runs on the GUI
        thread from render callbacks, and a whole-slide read plus a
        percentile pass there is a frozen window. `blocking=False` is the
        weaker, older request -- do not duplicate a read already in flight.
        """
        try:
            arr = self._slide_lowres_array(channel, blocking=blocking,
                                           resident_only=resident_only)
        except Exception as exc:
            print(f"[Step0] no pixels to seed a display window for {channel}: {exc}")
            return None
        if arr is None:
            return None
        arr = np.asarray(arr)
        if not arr.size:
            return None
        try:
            lo, hi = compute_qupath_auto_minmax(arr, exclude_zero=True)
        except Exception as exc:
            print(f"[Step0] auto display window failed for {channel}: {exc}")
            return None
        if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
            return None
        params = default_channel_remap_params()
        params.update({"min": float(lo), "max": float(hi), "auto": True})
        return params

    def frozen_display_mapping(self, channels=None):
        """The draft, completed with a stable automatic window per channel.

        Every channel that will take part in a fusion gets an explicit
        Min/Max/Gamma here, so no path downstream has to invent one from
        whatever pixels it happens to hold.
        """
        draft = self.display_mapping_draft()
        names = list(channels or [])
        if not names and self.loader is not None:
            try:
                names = list(self.loader.channel_names())
            except Exception:
                names = []
        for ch in names:
            if ch in draft:
                continue
            if ch not in self._auto_window_cache:
                self._auto_window_cache[ch] = self._auto_display_window(ch)
            auto = self._auto_window_cache[ch]
            if auto is not None:
                draft[ch] = dict(auto)
        return draft

    # Block A6 follow-up (user ruling 2026-10-02): `commit_display_mapping`
    # is gone. Step1's Generate no longer writes its windows into Step0's
    # Intensity file or republishes Step0's handoff; Step0's file is written
    # by Step0's own Save only, and Step1 fuses with its committed settings.

    def _geometry_persist(self):
        """The one persistence worker, started on first use."""
        worker = getattr(self, "_geometry_persist_worker", None)
        if worker is None:
            worker = GeometryPersistWorker(parent=None)
            worker.published.connect(self._on_geometry_persist_published)
            worker.skipped.connect(self._on_geometry_persist_skipped)
            worker.failed.connect(self._on_geometry_persist_failed)
            self._geometry_persist_worker = worker
        if not worker.isRunning():
            worker.start()
        return worker

    def _geometry_persist_task(self):
        """A snapshot of the edit, built on the GUI thread, with NO file IO.

        Everything expensive the old inline commit did -- reading the
        published manifest, comparing against the geometry on disk, writing
        the artifacts, the fsync -- is now the worker's, so what happens in
        the callback that ends the gesture is this: read the page's own
        geometry, stamp it with a dataset generation and a revision, hand it
        over.
        """
        rois = self._standard_rois()
        patches = self._standard_patches(rois)
        step0_dir = ((self._roi_context or {}).get("step_dirs")
                     or {}).get("step0") or ""
        self._geometry_revision += 1
        return {
            "revision": int(self._geometry_revision),
            "dataset_gen": int(self._dataset_gen),
            "step0_dir": step0_dir,
            # Carried so an outcome that never got as far as READING the
            # manifest -- a write that raised -- can still be announced
            # against the handoff it was for; a consumer binds by this path
            # and ignores an invalidation it cannot match.
            "step0_manifest_path": (os.path.abspath(
                os.path.join(step0_dir, "step0_roi_result.json"))
                if step0_dir else ""),
            "rois": rois,
            "patches": patches,
            "next_patch_id": int(self._roi_model.next_patch_id),
            # In MEMORY, so the callback answers it without a file: a new
            # analysis region is refused rather than published.
            "roi_context_changed": (
                self._roi_context_signature(rois) != self._roi_context_sig),
            "spec": self._handoff_spec({}, ""),
        }

    def adopt_published_geometry_revision(self, manifest):
        """Take the geometry baseline from a manifest that was just read.

        The counter is per PAGE and starts at zero; the revisions on disk are
        per DIRECTORY and survive the application. A page that has just been
        pointed at a published handoff -- a Save it wrote, a project it
        loaded -- must not start numbering at 1 again, because the file of
        that name is the one the published manifest is pointing at.
        """
        # The patch-id baseline travels with it, for the same reason: ids are
        # never reused (user ruling, 2026-09-24), and a page that starts
        # numbering at 1 on a project whose patches are P1..P5 would hand the
        # next patch an id already on disk. A manifest from before stable
        # ids numbered its patches 1..n by position.
        manifest = manifest or {}
        try:
            baseline = int(manifest.get("next_patch_id")
                           or int(manifest.get("n_patches") or 0) + 1)
        except (TypeError, ValueError):
            baseline = 1
        self._roi_model.raise_next_patch_id(baseline)
        try:
            revision = int(manifest.get("geometry_revision") or 0)
        except (TypeError, ValueError):
            return self._geometry_revision
        self._geometry_revision = max(int(self._geometry_revision), revision)
        return self._geometry_revision

    def stop_background_jobs(self):
        """Ask the page's background workers to finish, WITHOUT joining them.

        Called when the window closes. Both workers are request-only by
        design: they emit nothing once asked to stop, and a reader inside the
        loader or a task inside `os.replace` finishes on its own thread
        rather than being waited for on this one.
        """
        worker = getattr(self, "_geometry_persist_worker", None)
        if worker is not None:
            worker.stop(timeout_ms=0)
        scheduler = getattr(self, "_preload", None)
        if scheduler is not None:
            scheduler.stop()
        prep = self.__dict__.get("_save_prep")           # block CS P2
        if prep is not None:
            prep["cancel"] = True

    def geometry_ready_for_consumers(self):
        """May a step downstream read the published handoff right now?

        True only when the file on disk describes the geometry THIS page is
        showing: the current dataset generation, and a revision at least as
        new as the last edit submitted. Answered from the worker's own state
        rather than from this page's, because the page learns the outcome
        through a QUEUED signal -- and between the worker finishing and that
        signal being delivered there is a window in which "not busy" is true
        and the handoff is still the previous geometry, or was never written
        at all.

        A failed write, a refused ROI change and "no handoff published yet"
        are all refusals: the answer is not "wait", it is "this file is not
        the geometry you are looking at".
        """
        worker = getattr(self, "_geometry_persist_worker", None)
        if worker is None:
            return True                 # nothing was ever edited here
        return bool(worker.consumable(int(self._dataset_gen),
                                      int(self._geometry_revision)))

    def geometry_blocked_reason(self):
        """Why the handoff cannot be consumed, or None."""
        worker = getattr(self, "_geometry_persist_worker", None)
        blocked = worker.blocked() if worker is not None else None
        return blocked[1] if blocked else None

    def geometry_persist_state(self):
        """"idle", "saving", "published", "failed" or "staged".

        A consumer of the handoff needs to know that the file on disk is one
        revision behind what is on screen; "saving" is the answer it must not
        read through.
        """
        return getattr(self, "_geometry_persist_state", "idle")

    def geometry_persist_busy(self):
        worker = getattr(self, "_geometry_persist_worker", None)
        return bool(worker is not None and worker.is_busy())

    def persisted_geometry_revision(self):
        """The newest geometry revision that is actually ON DISK."""
        worker = getattr(self, "_geometry_persist_worker", None)
        if worker is None:
            return 0
        return worker.published_revision()

    def geometry_persist_stats(self):
        worker = getattr(self, "_geometry_persist_worker", None)
        return dict(worker.stats()) if worker is not None else {}

    def _project_status_text(self):
        """What the Load row says when nothing else is happening.

        The row belongs to the PROJECT: which slide is open, how big, how
        many channels. A transient line borrowed it for the length of a
        patch save, so it has to be given back afterwards.
        """
        loader = getattr(self, "loader", None)
        shape = getattr(loader, "shape", None)
        ch_map = getattr(loader, "ch_map", None)
        if loader is None or not shape or len(shape) < 2:
            return "No project loaded."
        text = (f"Loaded: {int(shape[0]):,}x{int(shape[1]):,} px  |  "
                f"{len(ch_map or {})} channels")
        # Block A6 W1: which workspace Save writes.
        ctx = getattr(self, "_roi_context", None)
        if ctx:
            text += f"  |  Workspace: {ctx.get('roi_id')}"
        return text

    def _clear_geometry_status(self):
        """Give the Load row back to the project.

        A save writes `Saving patch geometry…` there while it runs. Deleting
        the success line without this left that sentence on screen for ever
        -- the work had finished and the window still said it was saving.
        """
        self._set_geometry_status(self._project_status_text())

    def _set_geometry_status(self, text):
        if hasattr(self, "_load_status"):
            self._load_status.setText(text)
        if str(text).startswith("\u26a0"):
            # the Load row's line is not shown (user ruling 2026-11-03): a
            # problem is said in a box instead
            self._warn_load_row(str(text)[1:].strip())
        popup = getattr(self, "_tissue_navigator_popup", None)
        if popup is not None and hasattr(popup, "_bar_label"):
            popup._bar_label.setText(text)

    def _persist_geometry_edit(self):
        """Hand a finished ROI/patch edit to the persistence worker, and RETURN.

        What this used to do inline is what made letting go of a patch freeze
        the window: two file reads to find the published handoff, two more to
        compare the geometry, three JSON writes, the corrected zarr's
        attributes, a validating scan of it, an fsync and an atomic replace.
        None of that belongs in the callback that ends a gesture.

        So the outcome is no longer this function's answer -- it is announced
        later, by one of the three handlers below, and there are still only
        the same outcomes: published, nothing to do, or the published handoff
        is now stale (which is announced, because the user's edit stays as
        Step0's staged geometry while every Step1 result derived from the OLD
        geometry has stopped being true).

        Returns whether a task was SUBMITTED, which is all that can be known
        here.
        """
        with perf_trace.span("patch.persist_submit") as _sp:
            try:
                task = self._geometry_persist_task()
            except Exception as exc:                    # noqa: BLE001
                # Nothing to persist against (no dataset path yet, say). The
                # edit stays staged for Save -- and, crucially, the gesture
                # still ends: an exception out of the release callback would
                # leave the navigator's edit state half applied.
                _sp.add(submitted=0, error=str(exc))
                self._geometry_persist_state = "staged"
                return False
            worker = self._geometry_persist()
            submitted = worker.submit(task)
            stats = worker.stats()
            # The span's own duration is what the gesture pays. The counters
            # say what the worker did with the previous ones.
            _sp.add(revision=task["revision"], submitted=int(bool(submitted)),
                    geometry_rev=task["revision"],
                    dataset_gen=task["dataset_gen"],
                    replaced=int(stats["replaced"]),
                    published=int(stats["published"]),
                    skipped=int(stats["skipped"]),
                    failed=int(stats["failed"]),
                    published_rev=int(stats["published_revision"]))
        if submitted:
            self._geometry_persist_state = "saving"
            self._set_geometry_status("Saving patch geometry…")
        return bool(submitted)

    def _on_geometry_persist_published(self, outcome):
        """The worker put a new manifest on disk. Announce THAT, and only it."""
        if (outcome.get("task") or {}).get("dataset_gen") != self._dataset_gen:
            return
        self._geometry_persist_state = "published"
        # Nothing of the corrected output changed -- a patch edit does not
        # touch it and no longer rescans it -- so there is no report to apply
        # here, only the status and the announcement.
        # The worker may have numbered this ABOVE what was asked for, when
        # the revision on disk was ahead of this page's counter (a restart).
        self._geometry_revision = max(int(self._geometry_revision),
                                      int(outcome.get("revision") or 0))
        # NO ANNOUNCEMENT for a successful save (user ruling, 2026-09-15) --
        # and the row goes back to the project it belongs to, rather than
        # keeping the `Saving patch geometry…` line the start of this save
        # put there.
        self._clear_geometry_status()
        self.geometry_committed.emit({
            "step0_manifest_path": outcome.get("step0_manifest_path", ""),
            "geometry_revision": outcome.get("revision", 0),
            "rois": outcome.get("rois") or [],
            "patches": outcome.get("patches") or [],
        })
        print("[Step0] geometry-only commit published: "
              f"patches={len(outcome.get('patches') or [])} "
              f"revision={outcome.get('revision', 0)}")

    def _on_geometry_persist_skipped(self, outcome):
        """Nothing was published, and there are two different reasons for that.

        Nothing to do (no handoff yet, unchanged geometry, or a newer revision
        took this one's place) is not an invalidation: edits stay staged for
        Save, which is what they have always done. A precondition that failed
        IS one.
        """
        reason = str(outcome.get("outcome") or outcome.get("reason") or "")
        manifest_path = str(outcome.get("step0_manifest_path")
                            or (outcome.get("task") or {}).get(
                                "step0_manifest_path") or "")
        if reason in ("no_published_handoff", "unchanged", "superseded",
                      "stale_dataset", "stale_revision_confirmed"):
            self._geometry_persist_state = "staged"
            if reason == "unchanged":
                self._set_geometry_status("Patch geometry unchanged.")
            elif reason in ("superseded", "stale_revision_confirmed"):
                pass          # a newer revision is already being written
            else:
                self._clear_geometry_status()
            return
        self._geometry_persist_state = "failed"
        if reason == "roi_changed":
            message = ("ROI changed. Previous Step1 results are no longer valid; "
                       "run Step0 Save for the new ROI.")
        elif reason == "corrected_zarr_missing":
            message = ("The published corrected output is missing; the patch edit "
                       "is staged but was not published. Step1 is locked until "
                       "Step0 Save succeeds.")
        else:
            message = ("Patch edit is staged but was not published; Step1 is "
                       "locked until Step0 Save succeeds.")
        if reason == "roi_changed":
            self._clear_geometry_status()
        else:
            self._set_geometry_status(f"⚠ {message}")
        task = dict(outcome.get("task") or {})
        self.handoff_invalidated.emit({
            "step0_manifest_path": manifest_path,
            "geometry_revision": outcome.get("revision", 0),
            "dataset_gen": task.get("dataset_gen"),
            "roi_id": task.get("spec", {}).get("roi_id") or "",
            "roi_dir": task.get("spec", {}).get("roi_dir") or "",
            "reason": reason,
            "message": message,
        })
        print(f"[Step0] published handoff invalidated: {reason}")

    def _on_geometry_persist_failed(self, outcome):
        """The write itself raised. Same announcement as a failed precondition:
        the edit is staged, the handoff is stale, and Step1 is locked."""
        self._on_geometry_persist_skipped(
            dict(outcome, outcome="write_failed"))

    def set_navigator_edit_policy(self, *, roi_policy=None, patch_editable=None):
        """Set which ROI/patch edits the shared navigator accepts.

        `roi_policy` is "full" (Step0: create and delete), "delete_only"
        (Step1: an ROI may be dropped, never drawn or reshaped) or "read_only"
        (every step downstream of Step1: the navigator is a map, not an
        editor). The policy is HELD by Block01 -- it outlives this page and
        the popup being opened or closed -- and applied here, to the widgets
        that enforce it.
        """
        self.display.set_navigator_policy(roi_policy=roi_policy,
                                          patch_editable=patch_editable)

    def navigator_edit_policy(self):
        return self.display.navigator_policy()

    def apply_navigator_policy(self, *, roi_policy="full",
                               patch_editable=True):
        """The navigator content port's half: put the policy on the widgets."""
        self._navigator_roi_policy = roi_policy
        self._navigator_patch_editable = bool(patch_editable)
        self._apply_navigator_edit_policy()

    def _apply_navigator_edit_policy(self):
        saving = not self._btn_continue.isEnabled()
        roi_create = not saving and (self._navigator_roi_policy == "full")
        roi_delete = not saving and (self._navigator_roi_policy in ("full", "delete_only"))
        for panel in self._registered_roi_overviews():
            panel.set_edit_policy(
                roi_create=roi_create,
                roi_delete=roi_delete,
                patch_edit=self._navigator_patch_editable)
        del_btn = getattr(self, "_btn_delete_sel", None)
        if del_btn is not None:
            del_btn.setEnabled(roi_delete or self._navigator_patch_editable)
        patch_btn = getattr(self, "_btn_mode_patch", None)
        if patch_btn is not None:
            patch_btn.setEnabled(self._navigator_patch_editable)
            if not self._navigator_patch_editable and patch_btn.isChecked():
                self._set_draw_mode(None)
        btn = getattr(self, "_btn_mode_roi", None)
        if btn is not None:
            btn.setEnabled(roi_create)
            btn.setToolTip(
                "Switch to ROI mode — click vertices on overview, "
                "Enter/right-click to close"
                if roi_create else
                "Drawing or reshaping an ROI is only available in Step 0.")
            if not roi_create and btn.isChecked():
                # The tool cannot stay armed under a policy that forbids it.
                self._set_draw_mode("patch" if self._navigator_patch_editable
                                    else None)

    def show_tissue_navigator(self, *, roi_policy=None, patch_editable=None):
        """This page's own button. Through Block01, like every other step's.

        Kept as a method because the Step0 toolbar button and the page's own
        auto-open call it; it decides nothing that another step could not also
        ask for.
        """
        policy = {}
        if roi_policy is not None:
            policy["roi_policy"] = roi_policy
        if patch_editable is not None:
            policy["patch_editable"] = patch_editable
        popup = self.display.show_navigator(**policy)
        if popup is not None:
            self._update_tissue_view_rect()
        return popup

    def _bring_navigator_to_front(self, popup):
        """Put the ONE navigator in front, whichever way it was put away.

        It can be out of sight in two different ways, and `show()` answers
        neither. Collapsed to its header bar it is still a shown window, so
        `show()` is a no-op and the body stays hidden. Minimised by the window
        manager it is still `isVisible()` — Qt counts an icon as shown — so
        `show()` does nothing and `raise_()` raises something nobody can see.
        Which is what the button did: minimise, press it, nothing happens.

        Same object either way: the popup keeps its overview, camera, ROIs and
        patches, because none of this creates or replaces a widget.
        """
        if popup.is_minimized():
            popup.restore_from_bar()
        self._bring_to_front(popup)

    def _auto_open_tissue_navigator(self):
        """Auto-open the Tissue Navigator ONCE after a successful Step0 data load.

        ROI/patch drawing now lives in the navigator (#10), so opening it on load
        lets the user start drawing immediately. Reuses the existing open path
        (show_tissue_navigator); fires once per load via _navigator_auto_opened
        (re-armed at the start of each load). No-op without a usable loader — so a
        failed/empty load never pops an empty navigator, and a mere ROI/overview
        refresh (which does not re-arm) never re-pops it."""
        if self.loader is None or self._navigator_auto_opened:
            return
        self._navigator_auto_opened = True
        self.show_tissue_navigator()

    # ── the floating "Intensity" window ─────────────────────────────────────
    #  A SECOND, separate floating window (never inside the Tissue Navigator,
    #  which must stay navigation-only). What it hosts is NOT a re-implementation
    #  of the internal remap workbench -- it IS that inspector: the workbench
    #  hands its "Intensity" panel over (`detach_inspector`) and keeps driving
    #  it, so histogram, Min/Max/Gamma, Auto and Reset behave here exactly as
    #  they do in Background Correction, on the same params.
    def _ensure_intensity_window(self):
        """The ONE Intensity window. Block01's, asked for, not made here."""
        return self.display.ensure_intensity()

    # ── the Intensity content port ────────────────────────────────────────
    def channels_host(self):
        """Where the ONE public channel panel goes in this page.

        The layout of Step0's `Channels` group box, under the All row and the
        separator. Step0's panel is the visual master: the border, the title,
        the width and the controls above the list are this page's, and every
        other step reuses the same component inside its own host.
        """
        return getattr(self, "_channels_host", None)

    def intensity_panel_widget(self):
        """The Channel Remap inspector, detached, for the shared window.

        The WINDOW is Block01's; this panel is the workbench's own inspector
        and the workbench keeps driving it, so histogram, Min/Max/Gamma, Auto
        and Reset behave there exactly as they do in Background Correction, on
        the same params.
        """
        wb = getattr(self, "_cond_workbench", None)
        if wb is None:
            return None
        if not wb.inspector_is_detached():
            wb.inspector_shown.connect(self._refresh_inspected_pixels)
        # Feed the workbench the current dataset/patch first: opening the
        # window engages the internal remap machinery directly; there is no
        # separate tab (see `_engage_conditioning_workbench`).
        self._engage_conditioning_workbench()
        panel = wb.detach_inspector()
        if panel is not None:
            panel.setTitle(getattr(self, "_intensity_title", "Intensity"))
            self._sync_intensity_to_channel()
        return panel

    def focus_intensity_channel(self, channel, color=None):
        """The content port's half of "point Intensity at this channel"."""
        return self.focus_intensity_on(channel, color=color)

    def intensity_panel(self):
        """The workbench inspector widget hosted by the floating window, or
        None while the window has never been opened."""
        return self.display.intensity_panel()

    @staticmethod
    def _bring_to_front(win):
        """Put `win` in front of the user, whatever state it was left in.

        MINIMISED is the state that needed saying out loud. A minimised
        window is still `isVisible()` -- Qt counts it as shown, just shown
        as an icon -- so `show()` on it is a no-op and `raise_()` raises
        something nobody can see. Which is exactly what the Intensity button
        did: minimise the window, press the button, and nothing happened,
        with no way back to it except the task bar.

        So the minimised BIT is cleared first, and the active one set in the
        same call -- `setWindowState` replaces the whole state word, so it
        has to be built from the current one rather than assigned. Then
        show / raise / activate, which are what a window that was hidden,
        or behind something, or never opened, needs. Nothing here touches
        the detach state: the window still hosts the workbench's inspector
        and still does after being restored.
        """
        win.setWindowState(
            (win.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        win.show()
        win.raise_()
        win.activateWindow()

    def show_intensity_window(self):
        """This page's own button. Through Block01, like every other step's."""
        return self.display.show_intensity(self.current_channel or "")

    def adopt_channel_color(self, channel, color):
        """Take another step's word for a channel's colour.

        Step1's channel panel owns the overlay colours; this page draws the
        same channels and must not hold a second answer. Accepts "#rrggbb" or
        an (r, g, b) triple in 0..1.
        """
        if not channel or color is None:
            return
        if isinstance(color, str):
            qc = QtGui.QColor(color)
            if not qc.isValid():
                return
            rgb = (qc.red() / 255.0, qc.green() / 255.0, qc.blue() / 255.0)
        else:
            rgb = tuple(float(v) for v in color)
        if self._channel_color(channel) == rgb:
            return
        if channel == self.nucleus_channel:
            self._apply_nucleus_color(rgb)
        else:
            self._apply_channel_color(channel, rgb)

    def focus_intensity_on(self, channel, color=None):
        """Point the shared Intensity window at `channel` for another step.

        Step1 has its own channel list but must not grow its own Min/Max/Gamma
        controls: those numbers belong to this page's remap config, which the
        handoff hashes.  This is the same narrow borrowing the Tissue Preview
        uses — the window, the workbench and the params stay Step0's.

        `color` is the caller's answer to "what colour is this channel", and it
        wins: Step1 owns the overlay colours, and an Intensity histogram drawn
        in this page's palette while the overlay uses another is two answers to
        one question.
        """
        if not channel:
            return False
        wb = getattr(self, "_cond_workbench", None)
        if wb is None:
            return False
        if getattr(self, "_intensity_window", None) is not None:
            self._engage_conditioning_workbench()
        try:
            if color is not None:
                self.adopt_channel_color(channel, color)
            self._push_color_to_workbench(channel, self._channel_color(channel))
            wb.set_active_channel(channel)
            self._update_roi_sample_hint()
        except Exception as exc:
            print(f"[Step0] could not focus Intensity on {channel}: {exc}")
            return False
        return True

    def toggle_intensity_window(self):
        """The button's other gesture: hide a window that is up, bring back
        one that is not.

        MINIMISED counts as "not up" here, whatever `isVisible()` says about
        it. Toggling a minimised window into hidden would take the only
        thing the user can click on away from them.
        """
        win = self._ensure_intensity_window()
        if win is None:
            return None
        if win.isVisible() and not win.isMinimized():
            win.hide()
        else:
            self._sync_intensity_to_channel()
            self._bring_to_front(win)
        return win

    def _engage_conditioning_workbench(self):
        """Populate the internal remap workbench for the current dataset.

        The workbench used to be fed only when its former tab was entered, so
        on a real slide the floating Intensity
        window opened empty: no channel set, no params, no histogram pixels,
        and `_display_mapping_for` silently fell back to the page-level
        entry -- i.e. the single source of truth was not in effect.

        This is the hidden owner's engagement path, not a duplicate:
        guard (`has_channel_data`) and the same loader
        (`_sync_step0_to_workbench`, which sets `_conditioning_in_use` so
        later patch switches keep it fresh). It reads pixels only -- eagerly
        for the active channel, lazily for the rest through the workbench's
        pixel provider -- and starts no background correction.
        """
        wb = getattr(self, "_cond_workbench", None)
        if wb is None or not self.loader:
            return False
        if not wb.has_channel_data():
            self._sync_step0_to_workbench()
        return wb.has_channel_data()

    def _sync_intensity_to_channel(self):
        """Point the inspector at the channel the user is editing: the channel
        the Background Correction tab is SHOWING, or DAPI while its reference
        row is selected (`_inspector_channel`).

        The histogram it draws is the WORKBENCH's own pixels for that channel:
        the whole slide's overview read (`_workbench_pixels`) -- not the
        compare panels' payload and not the current patch.
        Activating the channel is what pulls those pixels in (the workbench's
        `_ensure_loaded` calls the provider), so the histogram fills itself.
        """
        wb = getattr(self, "_cond_workbench", None)
        ch = self._inspector_channel or self.current_channel
        if wb is None or not ch:
            return
        # Engage the workbench when the Intensity window is up (its contents
        # must follow the selection) or when it is already carrying data.
        if getattr(self, "_intensity_window", None) is not None:
            self._engage_conditioning_workbench()
        # The histogram is filled with the channel's colour by the activation
        # itself, so the store's answer has to be in the workbench BEFORE it
        # activates -- otherwise the curve would come up in whatever colour the
        # workbench happened to hold.
        self._push_color_to_workbench(ch, self._channel_color(ch))
        wb.set_active_channel(ch)
        self._update_roi_sample_hint()

    def toggle_tissue_navigator(self):
        """The button hides the navigator only when it is actually in view.

        Collapsed to its bar or minimised by the window manager both count as
        "not up": `isVisible()` is True in both cases, so the button used to
        hide an already-invisible window and the user was left pressing it with
        nothing to show for it.
        """
        popup = self._ensure_tissue_navigator()
        if popup.isVisible() and not popup.is_minimized() and not popup.isMinimized():
            popup.hide()
        else:
            self._bring_navigator_to_front(popup)
            self._update_tissue_view_rect()

    # ── v14.2c viewer → Tissue Navigator current-view rectangle sync ──────────
    def _map_viewport_to_full(self, vp):
        """Map a viewer image-local viewport rect to FULL-IMAGE pixels.

        AUDITED mapping (Case A): the viewer displays the raw current-patch crop
        with geometry preserved (intensity-only display pipeline), so the viewer's
        image-local pixels are PATCH-LOCAL. Add the current patch origin to get
        full-image pixels. Patch convention is (y0, y1, x0, x1).

        Case B, since the workbench eats the WHOLE SLIDE: when the pixels it
        is showing ARE this page's slide overview array, the viewer's
        image-local pixels are slide pixels DOWNSAMPLED by the ratio between
        the loader's shape and that array's -- so the rect is scaled, not
        offset, and there is no patch involved. Measured from the arrays
        themselves rather than from `overview_downsample()`, which is only
        the requested factor.

        Returns (y0, y1, x0, x1) full-image px, or None when no mapping is valid
        (no viewport, wrong coordinate_space, or no current patch — full-WSI mode
        has no patch crop to anchor the rect, so it returns None).
        """
        if not vp:
            return None
        if vp.get("coordinate_space") != "image_local_pixels":
            return None
        scale = self._workbench_slide_scale()
        if scale is not None:
            sy, sx = scale
            return (float(vp["y0"]) * sy, float(vp["y1"]) * sy,
                    float(vp["x0"]) * sx, float(vp["x1"]) * sx)
        if not self.patches or not (0 <= self.current_patch_idx < len(self.patches)):
            return None
        y0p, y1p, x0p, x1p = (int(v) for v in self.patches[self.current_patch_idx])
        fx0 = x0p + float(vp["x0"]); fx1 = x0p + float(vp["x1"])
        fy0 = y0p + float(vp["y0"]); fy1 = y0p + float(vp["y1"])
        return (fy0, fy1, fx0, fx1)

    def _workbench_slide_scale(self):
        """`(rows, cols)` full-image pixels per workbench pixel, or None.

        None means the workbench is not showing this page's whole-slide
        overview array for its active channel -- the fallback loaders that
        cannot serve `read_region_lowres` still hand it patch pixels, and
        those are mapped by the patch origin instead.
        """
        wb = getattr(self, "_cond_workbench", None)
        active = wb.active_channel() if wb is not None else None
        if not active:
            return None
        arr = wb._raw.get(active)
        if arr is None or arr is not self._slide_lowres_array(active):
            return None
        shape = getattr(getattr(self, "loader", None), "shape", None)
        if not shape or len(shape) < 2:
            return None
        h, w = (int(v) for v in arr.shape[:2])
        if h <= 0 or w <= 0:
            return None
        return (float(shape[0]) / h, float(shape[1]) / w)

    def _navigate_compare_to(self, y, x):
        """RECENTRE the panels on slide point `(y, x)`, at the
        magnification they are already at.

        A jump is a move, not a re-entry. The panels are three cameras on
        the whole slide, so there is nothing to re-cut and nowhere they
        cannot go: `set_camera` moves all three to the new centre and the
        tiles for it are asked for in the same turn.

        The magnification is the USER'S. This used to go back through
        `_enter_compare_mode`, which reads the camera off the full image --
        hidden, and still at whatever scale it had when compare mode
        opened -- so a click on the thumbnail silently threw away a zoom the
        user had made in compare mode and put the panels back at the entry
        magnification. Only the centre changes here.

        Falls back to opening compare mode when there is no camera to keep,
        which is the case a click can reach before the strip has ever been
        built.
        """
        camera = self._compare_camera()
        if camera is None:
            return self._enter_compare_mode(float(x), float(y)) is not None
        _cx, _cy, scale = camera
        moved = bool(self._apply_compare_camera(float(x), float(y), scale))
        if moved:
            self.publish_camera("step0-compare-navigate", jump=True)     # A7 U4
        return moved

    def _on_tissue_navigate(self, y, x):
        """A click on the Tissue Preview at full-image `(y, x)`.

        With the full image on screen: move its camera so the clicked spot is
        centred, keeping the current viewport SIZE (the user's zoom), clamped
        to the slide. Nothing else changes -- selection, layers, parameters.
        Ignored while a production run holds the camera (`suspended`).

        In COMPARE mode the panels are the view, and they have a camera of
        their own; `_navigate_compare_to` moves that one instead.

        ONLY WHILE STEP0 IS THE STEP ON SCREEN. The Tissue Preview is ONE
        popup for the whole process and every step listens to the same
        `navigate_requested`; a click made while the user is standing in
        Step1 is meant for Step1's camera, and moving this page's as well
        would leave the user's place in Step0 somewhere they never chose.
        """
        if not self._display_scope_is_mine():
            return
        if self._compare_mode():
            return self._navigate_compare_to(y, x)
        if not self._full_image_visible():
            return
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        if stack is None:
            return
        controller = stack.controller
        if getattr(controller, "suspended", False):
            return
        h0, w0 = (int(v) for v in stack.provider.level_shape(0))
        bbox = getattr(controller, "_current_bbox", None)
        if bbox is not None:
            by0, bx0, by1, bx1 = (int(v) for v in bbox)
            h, w = max(1, by1 - by0), max(1, bx1 - bx0)
        else:
            h, w = FULL_IMAGE_JUMP_DEFAULT_SIZE, FULL_IMAGE_JUMP_DEFAULT_SIZE
        if h >= FULL_IMAGE_JUMP_WHOLE_SLIDE_FRACTION * h0 \
                or w >= FULL_IMAGE_JUMP_WHOLE_SLIDE_FRACTION * w0:
            # The view is (nearly) the whole slide: keeping that size would
            # make the jump invisible. A click on the whole slide means
            # "zoom in there".
            h, w = FULL_IMAGE_JUMP_DEFAULT_SIZE, FULL_IMAGE_JUMP_DEFAULT_SIZE
        h, w = min(h, h0), min(w, w0)
        y0 = min(max(0, int(y) - h // 2), max(0, h0 - h))
        x0 = min(max(0, int(x) - w // 2), max(0, w0 - w))
        controller.jump_to(y0, x0, w, h)
        self._update_full_image_view_rect()
        self.publish_camera("step0-navigate", jump=True)                  # A7 U4

    def _connect_full_image_view_rect(self, stack):
        """Once per stack: every camera move of the full image redraws its
        viewport on the Tissue Preview -- and re-asks whether the pyramid
        level it settled on still deserves the coarse-preview hint, since a
        zoom is precisely what changes that. The connection dies with the
        view."""
        if stack is None or getattr(stack, "_nav_rect_connected", False):
            return
        try:
            stack.view.view_box.sigRangeChanged.connect(
                lambda *_: self._on_full_image_camera_moved())
            # Block A7 (C3): only a drag / wheel / right-drag zoom -- the
            # user -- reaches the camera owner.
            stack.view.view_box.sigRangeChangedManually.connect(
                lambda *_: self.publish_camera("step0-full"))
            stack.view.view_box.sigResized.connect(
                lambda *_: self._republish_load_seed())
        except (AttributeError, RuntimeError, TypeError):
            return
        stack._nav_rect_connected = True

    def _on_full_image_camera_moved(self):
        self._update_full_image_view_rect()
        self._update_full_level_hint()

    def _connect_overview_seed(self, controller, owner=None):
        """Once per controller: tell the page when a channel's whole-slide
        overview record has been read.

        That record is this page's display seed -- same level, same
        `seed_display_range` -- so this is the signal that turns the
        provisional window a cold channel switch leaves behind into the
        real one, WITHOUT the page reading the slide a second time on the
        GUI thread.
        """
        owner = controller if owner is None else owner
        if controller is None or getattr(owner, "_seed_connected", False):
            return
        try:
            controller.overview_prepared.connect(
                self._on_channel_overview_ready)
        except (AttributeError, RuntimeError, TypeError):
            return
        try:
            owner._seed_connected = True
        except (AttributeError, RuntimeError):
            pass

    def _on_channel_overview_ready(self, _source, channel, _level, ok):
        """A viewer finished reading `channel`'s whole-slide overview.

        Only the two channels the page is DRAWING matter -- the current one
        and the nucleus reference -- and only to re-derive the display
        window that could not be derived when the switch happened. A
        prefetch warming a neighbour lands here too and is ignored: nothing
        on screen is showing it.

        Idempotent and cheap: `_display_mapping_for` finds the record
        resident this time (`_slide_lowres_array` adopts it), so this is a
        percentile over an array that is already in memory, not a read.
        """
        if not ok or not channel:
            return
        # THE SAME ARRIVAL ENTRY as Block01's own reader uses. A viewer's
        # array used to reach the display seed and the frame but never the
        # Intensity inspector, so which of the two readers happened to serve
        # a channel decided whether its histogram filled.
        self.adopt_tissue_lowres(channel)
        if channel not in (self.current_channel, self.nucleus_channel):
            return
        if self._compare_mode():
            self._refresh_preview_display(keep_zoom=True)
        else:
            explore_tab = getattr(self, "_explore_tab", None)
            self._apply_full_image_display(
                getattr(explore_tab, "stack", None) if explore_tab else None)
        self._queue_tissue_preview(kind="overview_ready", channel=channel)

    def _update_compare_view_rect(self):
        """Draw the PANELS' viewport on the Tissue Preview.

        The rectangle has to describe what is on screen, and in compare mode
        what is on screen is the panels. Leaving the full image's last
        viewport up there would be a picture of a view nobody is looking at
        -- and, now that the thumbnail navigates the panels too, a picture
        that does not move when the click moves them.
        """
        popup = getattr(self, "_tissue_navigator_popup", None)
        if popup is None or not self._compare_mode():
            return
        if not self._display_scope_is_mine():
            # ANOTHER STEP IS ON SCREEN. The rectangle says where the user is
            # looking NOW; a hidden page's late range signal overwriting it
            # would draw Step0's camera on top of Step1's picture.
            return
        # Only once the panels have actually been opened. A compare page
        # that has never been entered has a ViewBox range but not a VIEW,
        # and drawing that on the thumbnail would replace a true rectangle
        # -- the full image's, which is where the user is about to come
        # back to -- with a meaningless one.
        rect = (self._compare_view_rect_l0()
                if getattr(self, "_compare_opened", False) else None)
        if rect is None:
            popup.overview.clear_current_view_rect()
            return
        x0, y0, w, h = (float(v) for v in rect)
        popup.overview.set_current_view_rect((y0, y0 + h, x0, x0 + w))

    def _update_full_image_view_rect(self):
        """Draw the current viewport on the Tissue Preview -- the full
        image's while it is the view, the panels' while they are.

        ONLY WHILE STEP0 IS THE STEP ON SCREEN: the popup is one window for
        the whole process, and the rectangle on it belongs to whoever the
        user is actually looking at.
        """
        popup = getattr(self, "_tissue_navigator_popup", None)
        if popup is None:
            return
        if not self._display_scope_is_mine():
            return
        if self._compare_mode() and getattr(self, "_compare_opened", False):
            self._update_compare_view_rect()
            return
        if not self._full_image_visible():
            return
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        bbox = getattr(getattr(stack, "controller", None), "_current_bbox", None)
        if bbox is None:
            popup.overview.clear_current_view_rect()
            return
        y0, x0, y1, x1 = (float(v) for v in bbox)
        popup.overview.set_current_view_rect((y0, y1, x0, x1))

    def _update_tissue_view_rect(self):
        """Refresh the popup's current-view rectangle from the active viewer.

        Clears the rectangle when: no popup, split view (mixed geometry), no
        viewer image yet, or no current patch. Never creates ROIs/files.
        While the FULL IMAGE is on screen the rectangle is its viewport
        instead (`_update_full_image_view_rect`)."""
        popup = self._tissue_navigator_popup
        if popup is None:
            return
        if self._full_image_visible():
            self._update_full_image_view_rect()
            return
        wb = getattr(self, "_cond_workbench", None)
        # Split view mixes raw|remapped per column → mapping ambiguous → clear.
        if wb is None or wb.is_split_view():
            popup.clear_viewport_rect()
            popup.overview.clear_current_view_rect()
            return
        vp = wb.viewer_viewport_rect()
        full = self._map_viewport_to_full(vp)
        if full is None:
            popup.clear_viewport_rect()
            popup.overview.clear_current_view_rect()
            return
        popup.set_viewport_rect(vp)                    # store image-local (validated)
        popup.overview.set_current_view_rect(full)     # draw in overview coords

    def showEvent(self, event):
        super().showEvent(event)
        self._align_bottom_row()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._align_bottom_row()
        QTimer.singleShot(0, self._fit_patch_buttons)

    @staticmethod
    def _box_style(color):
        """This page's group-box look. ONE definition, in the channel
        template, so the Channels frame is the same object in every step."""
        return channel_template.frame_qss(color)

    @staticmethod
    def _hint_label(text):
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color:#888;font-size:10px;")
        return lbl

    def _file_row(self, label, edit, slot, is_dir=False):
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        row.addWidget(edit, stretch=1)
        btn = QPushButton("Browse")
        btn.setFixedWidth(70)
        btn.setStyleSheet(
            "QPushButton{font-size:10px;color:#8cf;border:1px solid #8cf;border-radius:3px;padding:2px 6px;}"
            "QPushButton:hover{background:#1a2a4a;}"
        )
        if is_dir:
            btn.clicked.connect(lambda: slot())
        else:
            btn.clicked.connect(slot)
        row.addWidget(btn)
        return row

    def _browse_ome(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Select OME-TIFF",
            os.path.dirname(self._ome_path_edit.text()) or os.getcwd(),
            "OME-TIFF / QPTIFF (*.tif *.tiff *.qptiff)",
        )
        if path:
            self._ome_path_edit.setText(path)

    def _browse_out_dir(self):
        path = QFileDialog.getExistingDirectory(self, "Select Output Directory", self._out_path_edit.text() or os.getcwd())
        if path:
            self._out_path_edit.setText(path)

    def _reload_from_paths(self):
        """Load a dataset, transactionally.

        Nothing that belongs to the CURRENT dataset is touched until (a) the
        new loader has been built successfully and (b) the current dataset's
        background workers are confirmed finished. The switch is committed in
        one block after both checks, and only then does the dataset
        generation move.

        What a pre-commit failure guarantees, precisely: the current
        dataset's IDENTITY (loader, ome_path, output dir), its on-screen
        PIXELS and metrics, and the dataset GENERATION are unchanged. It is
        not a full rollback -- reaching check (b) already asked the running
        background workers to stop, and a stop cannot be un-asked, so an
        in-flight batch / on-demand / preload run may have to be restarted
        by the user.
        """
        global OME_TIFF_FILE, OUTPUT_DIR

        ome = _unquote_field(self._ome_path_edit)
        outd = _unquote_field(self._out_path_edit)

        if not ome or not os.path.exists(ome):
            QMessageBox.warning(self, "File not found", f"OME-TIFF not found:\n{ome}")
            return

        # The whole-slide correction worker is the one worker we cannot stop
        # here: its only save-consistent stop (stop_after_current_channel) can
        # take a full channel of a whole slide to be observed, and forcing it
        # would leave a half-written corrected zarr. Refuse the switch instead
        # of racing it. (Unreachable from the UI -- Save disables the Load
        # button and runs a modal dialog -- but the invariant is stated here
        # rather than inferred from the dialog's modality.)
        wsi = getattr(self, "_wsi_worker", None)
        if wsi is not None and wsi.isRunning():
            QMessageBox.warning(
                self, "Correction in progress",
                "A whole-slide background correction is still running.\n"
                "Wait for it to finish, or cancel it, before loading another "
                "dataset.")
            return

        new_output_dir = outd if outd else os.path.dirname(ome)
        try:
            os.makedirs(new_output_dir, exist_ok=True)
            new_loader = OMETIFFLoader(ome, CHANNEL_NAME_MAP)
        except Exception as e:
            # Nothing has been mutated yet: the current dataset is untouched.
            QMessageBox.critical(self, "Load error", str(e))
            return

        # The old dataset's workers hold its loader, the GPU and open reads.
        # Stop AND wait: a stop that has not been observed yet is not a
        # finished thread. If a thread refuses to finish we keep its handle
        # and abort the switch rather than destroy a running QThread.
        stuck = self._stop_bg_workers()
        if stuck:
            QMessageBox.critical(
                self, "Load error",
                "Background workers did not stop (%s).\n"
                "The current dataset is still loaded and displayed; the "
                "background computation was asked to stop, so it may need to "
                "be restarted. Try loading again."
                % ", ".join(sorted(set(stuck))))
            return

        # ── commit ───────────────────────────────────────────────────────
        # From here on the switch cannot fail back to the old dataset.
        # The generation moves FIRST: every callback still bound to the old
        # generation (including signals Qt has already queued) is dropped
        # from this line on.
        self._dataset_gen += 1
        self._geometry_revision = 0
        # Block A7 (U9): the first full image of this slide is a jump.
        self._camera_seed_pending = True
        # Anything queued for persistence describes the PREVIOUS slide's
        # geometry and would publish it into this slide's directory.
        worker = getattr(self, "_geometry_persist_worker", None)
        if worker is not None:
            worker.invalidate(int(self._dataset_gen))
        self._geometry_persist_state = "idle"
        # Explore: tear the PREVIOUS dataset's stack down BEFORE self.ome_path
        # moves, so neither its pixels nor its source identity can survive --
        # and so a Full Image that is open right now is unbound before
        # anything of the new dataset exists.
        self._unbind_viewers_for_dataset_switch()
        # Drop the old dataset's on-screen pixels, metrics and caches.
        self._reset_dataset_view_state()
        old_loader = getattr(self, "loader", None)
        if old_loader is not None and old_loader is not new_loader:
            try:
                # The only handle the loader caches is the corrected zarr store
                # (the OME-TIFF itself is reopened per read); release it.
                old_loader.set_corrected_zarr_store(None, {})
            except Exception:
                pass
        self.loader = new_loader
        # Re-arm the per-load auto-open guard: each genuine load may open the
        # navigator once; ROI/overview refreshes (other code paths) do not re-arm.
        self._navigator_auto_opened = False
        self._auto_window_cache = {}

        OME_TIFF_FILE = ome
        OUTPUT_DIR = new_output_dir
        self._out_path_edit.setText(OUTPUT_DIR)

        self.ome_path = OME_TIFF_FILE
        self.output_dir = OUTPUT_DIR
        # The identity transition, here: as soon as the page IS the new
        # dataset and before any of the rebuilding below. Both Tissue Preview
        # panels drop the previous slide's pixels, their in-flight reads stop
        # being able to land, and anything rendered for the previous slide is
        # refused from this line on. Doing it further down -- inside the
        # overview rebuild, or in the popup feed -- made the previous slide's
        # departure depend on every step in between running.
        unbound = self._bind_panels_to_dataset()
        # No panel file any more (user ruling 2026-11-03): no groups from
        # one, and no template panel.csv written into the output folder.
        self.panel_csv_path = ""
        self.panel_groups = {}
        self.nucleus_channel = NUCLEUS_CONFIG["channel"]

        if self.nucleus_channel not in self.loader.ch_map:
            self.nucleus_channel = _nucleus_channel_of(self.loader.ch_map) \
                or next(iter(self.loader.ch_map.keys()), NUCLEUS_CONFIG["channel"])

        self.loader.set_correction_config(
            _load_correction_config(os.path.join(OUTPUT_DIR, "correction_config.json"))
        )
        self.loader.set_corrected_zarr_store(None, {})

        # Bind Explore to the NEW dataset (the stack itself is built lazily,
        # on the next activation of the Explore view).
        explore_tab = getattr(self, "_explore_tab", None)
        if explore_tab is not None:
            explore_tab.set_dataset(self.ome_path)
        self.current_patch_idx = 0
        self.current_channel = None
        self._channel_decisions.clear()
        # New image/ROI loaded: nothing has been computed for it yet.
        # (The stale-result clearing itself lives in _reset_dataset_view_state,
        # which ran above, before the new loader was bound.)
        self._params_dirty = False
        # (#5) the BG run-progress widgets (_bg_pbar/_bg_start_status) were removed
        # with the standalone "Run BG correction" button; Save uses its own
        # progress dialog.
        self._patch_warning.setVisible(False)

        self.overview.loader = self.loader
        self.overview.nuc_ch = self.nucleus_channel
        self.overview.full_wsi_mode = self._is_full_wsi_mode()
        self.overview.full_h = self.loader.shape[0]
        self.overview.full_w = self.loader.shape[1]
        for arts in self.overview._roi_artists:
            for item in arts:
                self.overview.vb.removeItem(item)
        for rect, lbl in self.overview._patch_artists:
            self.overview.vb.removeItem(rect)
            self.overview.vb.removeItem(lbl)
        self.overview._rois.clear()
        self.overview._patches.clear()
        self.overview._roi_artists.clear()
        self.overview._patch_artists.clear()
        # Not just the item: the panel holds the pushed channel image and its
        # own overview array, and either one would be drawn again by the next
        # `_apply_thumbnail` — the previous slide's tissue under this slide's
        # name.
        self.overview.forget_pixels()
        self.overview._update_info()
        self.overview._load_overview()
        self._on_rois_changed([])
        self._on_patches_changed([])

        # v14.2b: keep the single ROI model in lockstep with this reset and the
        # newly-loaded loader/nucleus; re-feed the popup overview if it exists.
        self._roi_model.reset_patch_ids()
        self._roi_model.adopt(
            rois=[], patches=[], full_wsi_mode=False,
            loader=self.loader, nucleus_channel=self.nucleus_channel)
        self._feed_popup_from_model()
        callback = getattr(self, "roi_blocks_changed", None)
        if callable(callback):
            callback()

        self._load_existing_config()
        self._rebuild_channel_list()
        self._rebuild_patch_buttons()
        # Block A6 W1: a project that already has this slide's workspaces
        # opens one, so Save writes back into it.
        self._open_existing_workspace()
        if unbound:
            # A panel that could neither be cleared NOR taken off the screen.
            # The switch cannot be rolled back, so this says what is wrong --
            # but it is not the reported bug: a panel that merely refused to
            # clear has had its image item hidden, so the previous slide is
            # not on screen either way.
            self._load_status.setText(
                f"⚠ Loaded: {self.loader.shape[0]:,}x{self.loader.shape[1]:,} px"
                f"  |  {len(self.loader.ch_map)} channels — "
                f"{len(unbound)} tissue preview(s) could not be emptied.")
            self._warn_load_row(f"{len(unbound)} tissue preview(s) could not be emptied; "
                                "the previous slide may still be shown there.")
            print("[Step0] WARNING: a tissue preview could not be emptied")
        else:
            self._load_status.setText(self._project_status_text())

        workspace_handoff = self._workspace_handoff_pending is not None
        # The workspace is full-image-first: a loaded slide LANDS on the whole
        # slide, not on three empty compare panels.
        if not workspace_handoff:
            self._enter_full_image_landing()

        # Auto-open the Tissue Navigator once on a successful load (ROI/patch
        # drawing lives there since #10). Reuses the existing open path; guarded
        # to fire once per load.
        if not workspace_handoff:
            self._auto_open_tissue_navigator()

        # The switch is committed: announce it exactly once, from the end of the
        # commit block.  Every pre-commit failure above returned before the
        # generation moved, so a listener that acts on this signal can never be
        # told about a dataset that is not the current one.
        tissue_log.note("dataset.bind", token=str(self._dataset_token()),
                        generation=int(self._dataset_gen),
                        current_channel=self.current_channel,
                        channels=len(self._channel_order),
                        patches=len(self.patches or []))
        self.dataset_committed.emit({
            "gen": int(self._dataset_gen),
            "ome_path": os.path.abspath(self.ome_path) if self.ome_path else "",
            "output_dir": os.path.abspath(self.output_dir) if self.output_dir else "",
        })
        # Block A6 W1: an opened workspace's committed handoff, after the
        # switch has been announced.
        self._announce_opened_workspace()
        if workspace_handoff:
            self._enter_full_image_landing()
            self._auto_open_tissue_navigator()
        # every channel's overview, in the background, for the Save's windows
        # (docs/v17_step0_placeholder_windows_plan.md §2.1)
        self._request_all_overviews()

    def _roi_count(self):
        """ROIs drawn on the overview the user draws on (the navigator's when
        it exists, else the page's), falling back to `self.rois`."""
        try:
            ov = self._drawing_overview()
            if ov is not None:
                return len(ov.get_rois())
        except Exception:
            pass
        return len(getattr(self, "rois", None) or [])

    def _is_full_wsi_mode(self):
        """The analysis region is the whole slide exactly when no ROI has
        been drawn. Derived, never chosen: the former ROI-vs-Full-WSI
        selector duplicated the ROI button and is gone."""
        return self._roi_count() == 0

    def _on_analysis_region_changed(self, idx):
        """Kept for callers of the old selector; the region is derived now
        (`_is_full_wsi_mode`), so there is nothing to set."""
        return None

    def _full_wsi_roi(self):
        h, w = (self.loader.shape if self.loader is not None else (0, 0))
        return {
            "name": "Full WSI",
            "display_name": "Full WSI",
            "type": "full_wsi",
            "analysis_region_type": "full_wsi",
            "bbox_fullres": [0, int(h), 0, int(w)],
            "polygon_fullres": None,
            "shape": [int(h), int(w)],
            "patch_indices": list(range(len(self.overview._patches if self.overview else []))),
        }

    def _roi_context_signature(self, rois):
        """Geometry used to decide whether an existing workspace can be reused.

        Full-WSI is keyed by image shape; ROI mode compares all regions without
        depending on their order or names.
        """
        if self._is_full_wsi_mode():
            shp = tuple(int(v) for v in (self.loader.shape if self.loader else (0, 0)))
            return ("full_wsi", shp)
        return ("roi", step0_handoff.roi_geometries(rois))

    def _reindex_roi_patch_links(self):
        for roi in self.overview._rois:
            roi["patch_indices"] = []
        for idx, patch in enumerate(self.overview._patches):
            roi_idx = patch.get("roi_idx")
            if roi_idx is not None and 0 <= roi_idx < len(self.overview._rois):
                self.overview._rois[roi_idx]["patch_indices"].append(idx)

    def _on_rois_changed(self, rois):
        self.rois = list(rois or [])
        sel = self._roi_selected_idx
        self._roi_list.clear()
        for idx, roi in enumerate(self.rois):
            n_p = len(roi.get("patch_indices", []))
            self._roi_list.addItem(f'{roi["name"]} [{n_p}]')
        if self.rois:
            self._roi_selected_idx = min(max(sel, 0), len(self.rois) - 1)
            self._roi_list.setCurrentRow(self._roi_selected_idx)
        else:
            self._roi_selected_idx = -1
        self._rebuild_patch_list()

    def _on_patches_changed(self, patches):
        with perf_trace.span("patch.on_patches_changed",
                             patches=len(patches or [])):
            self._on_patches_changed_inner(patches)

    def _on_patches_changed_inner(self, patches):
        self.patches = list(patches or [])
        self._reindex_roi_patch_links()
        self.rois = list(self.overview.get_rois())
        self._on_rois_changed(self.rois)
        self._rebuild_patch_buttons()
        if self.patches:
            self.current_patch_idx = min(self.current_patch_idx, len(self.patches) - 1)
            self._update_patch_info()
            # 新架构：patches变化时只更新UI，不自动触发计算
            # 如果有缓存结果且有选中通道，刷新显示
            if self._display_scope_is_mine() and self.current_channel and self._has_any_cache(self.current_channel):
                self._show_channel_from_cache(self.current_channel)
        else:
            self.current_patch_idx = 0
            self._patch_info.setText("No patch ROI available yet. Draw a patch in Section B first.")
            self._preview_status.setText("Select a channel and patch ROI to preview background correction.")
        # Patches changed (drawn/deleted in the navigator) -> ASK for what is
        # needed. Not a restart and not a cache clear: the arrays are keyed by
        # bbox, so an added patch invalidates nothing already read, and the
        # current patch's channel is asked for ahead of the speculative work.
        # NO conditioning re-sync: since f34b497 the workbench's pixels are the
        # WHOLE SLIDE, not the current patch, so drawing or deleting a patch
        # changes nothing it shows -- while the rebuild it used to trigger
        # reset every channel's params, which ARE this page's display mapping
        # (`_display_mapping_for`). That is how six drawn patches turned the
        # compare panels and the Tissue Preview solid.
        if self._display_scope_is_mine():
            self._start_preload()
        else:
            perf_trace.mark("step0.patch_display_skipped", scope="step1")

    def _rebuild_patch_list(self):
        # Rebuilding the list is bookkeeping, not a choice the user made: the
        # clear() and the setCurrentRow() that puts a row back must not be
        # mirrored onto the thumbnail, or every committed edit would re-arm
        # the adjust state (and a delete would re-arm it on a neighbour).
        sel = self._patch_selected_idx
        was_guarded = self._patch_sel_guard
        self._patch_sel_guard = True
        try:
            self._patch_list.clear()
            for idx in range(len(self.overview._patches)):
                # The patch's name and nothing else (user ruling, 2026-09-24).
                self._patch_list.addItem(self.overview.patch_name(idx))
            if self.overview._patches:
                self._patch_selected_idx = min(max(sel, 0), len(self.overview._patches) - 1)
                self._patch_list.setCurrentRow(self._patch_selected_idx)
            else:
                self._patch_selected_idx = -1
        finally:
            self._patch_sel_guard = was_guarded

    def _on_roi_selection_changed(self):
        """ROI列表选择变化——记录所有选中行的索引"""
        rows = [self._roi_list.row(i)
                for i in self._roi_list.selectedItems()]
        self._roi_selected_idx = rows[-1] if rows else -1
        self._roi_selected_indices = rows

    def _on_overview_patch_selected(self, idx):
        """The tissue thumbnail highlights a different patch (-1 = none).

        The list follows the thumbnail, and `_on_patch_selection_changed`
        below makes the thumbnail follow the list — one guard keeps the two
        from bouncing the selection back at each other.
        """
        if self._patch_sel_guard:
            return
        self._patch_sel_guard = True
        try:
            if idx is None or idx < 0:
                self._patch_list.clearSelection()
            elif idx < self._patch_list.count():
                self._patch_list.setCurrentRow(idx)
        finally:
            self._patch_sel_guard = False

    def _on_patch_item_clicked(self, item):
        """The user clicked a patch's name: put that patch under adjustment
        on the tissue thumbnail (the same state a click on its border there
        enters)."""
        if self._patch_sel_guard or item is None:
            return
        row = self._patch_list.row(item)
        if row < 0:
            return
        self._patch_sel_guard = True
        try:
            for panel in self._registered_roi_overviews():
                panel.select_patch(row)
        finally:
            self._patch_sel_guard = False

    def _on_patch_selection_changed(self):
        """Patch列表选择变化——记录所有选中行，跳转预览到最后一个"""
        rows = [self._patch_list.row(i)
                for i in self._patch_list.selectedItems()]
        self._patch_selected_idx = rows[-1] if rows else -1
        self._patch_selected_indices = rows
        if not self._patch_sel_guard:
            # Mirror the list's selection onto the thumbnail: picking a name
            # here puts that patch under adjustment there, and clearing the
            # selection ends the adjustment. An empty list is not a choice --
            # it is a list being rebuilt -- so that case says nothing.
            self._patch_sel_guard = True
            try:
                if rows or self._patch_list.count():
                    for panel in self._registered_roi_overviews():
                        panel.select_patch(rows[-1] if rows else -1)
            finally:
                self._patch_sel_guard = False
        if rows and rows[-1] < len(self.patches):
            # THE SAME ENTRY the Pn buttons use. This used to be its own
            # copy of "index, buttons, info line, cached preview", which is
            # how clicking a name in the list and clicking its button came
            # to do two different things -- the list did not move the
            # compare panels because this branch knew nothing about them.
            #
            # `navigate` is off while `_patch_sel_guard` is held, because
            # the one caller that holds it here is `_rebuild_patch_list`
            # putting a row back after a clear(): bookkeeping, not a choice.
            self._select_patch(rows[-1], navigate=not self._patch_sel_guard)

    def _on_roi_selected(self, row):
        """兼容旧代码的单选回调"""
        self._roi_selected_idx = row
        self._roi_selected_indices = [row] if row >= 0 else []

    def _on_patch_selected(self, row):
        """兼容旧代码的单选回调"""
        self._patch_selected_idx = row
        self._patch_selected_indices = [row] if row >= 0 else []
        if 0 <= row < len(self.patches):
            self.current_patch_idx = row
            self._sync_patch_buttons()
            self._update_patch_info()
            if self.current_channel and self.current_channel != self.nucleus_channel:
                if self._has_any_cache(self.current_channel):
                    self._show_channel_from_cache(self.current_channel)

    def _drawing_overview(self):
        """The overview the toolbar should drive: the Tissue Navigator popup's
        (the one the user actually sees/draws on) when it exists, else the Step0
        model-view overview. Edits mirror across both via the v14.2b bridge."""
        pop = getattr(self, "_tissue_navigator_popup", None)
        return pop.overview if pop is not None else self.overview

    def _on_mode_button(self, mode):
        """A mode button was clicked. QPushButton has already flipped its
        checked state: on -> that mode; off -> no drawing mode at all."""
        btn = self._btn_mode_roi if mode == "roi" else self._btn_mode_patch
        self._set_draw_mode(mode if btn.isChecked() else None)

    def _set_draw_mode(self, mode):
        """切换绘制模式，同步按钮状态。

        `mode` is "roi", "patch" or None. None is the navigate/pan mode: no
        drawing tool active, a click on the tissue jumps the full image
        there and a left-drag pans the overview. The two modes are never on
        together; both off is allowed (user request).
        """
        self._btn_mode_roi.setChecked(mode == "roi")
        self._btn_mode_patch.setChecked(mode == "patch")
        ov = self._drawing_overview()
        if mode is None:
            ov._set_mode(None)
            return
        if mode == "roi":
            ov._set_mode("roi")
        else:
            ov._set_mode("patch")
        # No mode sentence in the overview's status line: it took a row
        # under the tissue that a click meant for the tissue landed on
        # (user report). The mode's hint line already says what the mouse
        # does.

    def _delete_selected_item(self):
        """优先删除选中patch，其次删除选中ROI（兼容旧工具栏调用）"""
        p_idxs = getattr(self, '_patch_selected_indices', [])
        r_idxs = getattr(self, '_roi_selected_indices', [])
        if p_idxs:
            self._delete_selected_patches()
        elif r_idxs:
            self._delete_selected_rois()
        else:
            QMessageBox.information(
                self, "Nothing selected",
                "Select a ROI or Patch in the lists first.")

    def _delete_selected_rois(self):
        """批量删除所有选中的ROI（及其patch），从大到小索引顺序删除避免偏移

        This list-driven path writes the overview's model directly, so it needs
        the same gate the canvas actions have — otherwise a step that may not
        delete an ROI could still do it from the list.
        """
        if not self.overview._roi_delete_allowed:
            self._drawing_overview()._show_notice(
                "Deleting an ROI is not available in this step.")
            return
        idxs = sorted(getattr(self, '_roi_selected_indices', []), reverse=True)
        self._delete_rois_by_index(idxs)

    def _delete_rois_by_index(self, idxs):
        callback = getattr(self, "roi_blocks_deleting", None)
        if callable(callback):
            callback(idxs, list(self.overview._rois))
        for idx in idxs:
            if idx < 0 or idx >= len(self.overview._rois):
                continue
            # 移除canvas上的ROI图形
            for a in self.overview._roi_artists[idx]:
                self.overview.vb.removeItem(a)
            del self.overview._roi_artists[idx]
            del self.overview._rois[idx]
            # 删除属于该ROI的patch，重映射其余patch的roi_idx
            new_patches = []
            for p in self.overview._patches:
                ri = p.get("roi_idx")
                if ri == idx:
                    continue
                if ri is not None and ri > idx:
                    p = dict(p)
                    p["roi_idx"] = ri - 1
                new_patches.append(p)
            self.overview._patches = new_patches
            # 后续循环里idx已减小，不需要额外偏移，因为我们从大到小删
        self.overview._rebuild_patch_artists()
        self._reindex_roi_patch_links()
        self.overview._update_info()
        self.overview.rois_changed.emit(list(self.overview._rois))
        self.overview.patches_changed.emit(self.overview._patch_coords())
        # The deleted geometry may be drawn again with the same region ID.
        # Persist the remaining records now so its old draft cannot return.
        self.rm_save_shared_windows()
        self._drawing_overview()._refresh_hint()
        self._patch_warning.setVisible(False)

    def _delete_selected_patches(self):
        """批量删除所有选中的patch，从大到小索引顺序删除避免偏移"""
        if not self.overview._patch_edit_allowed:
            self._drawing_overview()._show_notice(
                "Patch editing is not available in this step.")
            return
        idxs = sorted(
            getattr(self, '_patch_selected_indices', []),
            reverse=True)
        if not idxs:
            return
        for idx in idxs:
            if 0 <= idx < len(self.overview._patches):
                del self.overview._patches[idx]
        self.overview._rebuild_patch_artists()
        self._reindex_roi_patch_links()
        self.overview._update_info()
        self.overview.patches_changed.emit(self.overview._patch_coords())
        self.overview.rois_changed.emit(list(self.overview._rois))
        self._drawing_overview()._refresh_hint()

    def _begin_add_roi(self):
        self.overview._set_mode("roi")

    def _delete_selected_roi(self):
        idx = self._roi_selected_idx
        if idx < 0 or idx >= len(self.overview._rois):
            return
        dead_patch_indices = set(self.overview._rois[idx].get("patch_indices", []))
        for arts in self.overview._roi_artists[idx:idx+1]:
            for a in arts:
                self.overview.vb.removeItem(a)
        del self.overview._roi_artists[idx]
        del self.overview._rois[idx]

        new_patches = []
        for p in self.overview._patches:
            ri = p.get("roi_idx")
            if ri == idx:
                continue
            if ri is not None and ri > idx:
                p = dict(p)
                p["roi_idx"] = ri - 1
            new_patches.append(p)
        self.overview._patches = new_patches
        self.overview._rebuild_patch_artists()
        self._reindex_roi_patch_links()
        self.overview._update_info()
        self.overview.rois_changed.emit(list(self.overview._rois))
        self.overview.patches_changed.emit(self.overview._patch_coords())
        self._drawing_overview()._refresh_hint()
        if dead_patch_indices:
            self._patch_warning.setVisible(False)

    def _rename_list_menu(self, widget, pos, rename):
        item = widget.itemAt(pos)
        if item is None:
            return
        menu = QtWidgets.QMenu(widget)
        action = menu.addAction("Rename")
        if widget is self._roi_list:
            action.setEnabled(self._btn_continue.isEnabled())
        chosen = menu.exec_(widget.viewport().mapToGlobal(pos))
        menu.deleteLater()
        if action.isEnabled() and chosen == action:
            rename(item)

    def _rename_roi_item(self, item):
        self._roi_list.setCurrentItem(item)
        self._rename_selected_roi()

    def _rename_selected_roi(self):
        if not self._btn_continue.isEnabled():
            self._drawing_overview()._show_notice("ROI rename is unavailable while Save is running.")
            return
        idx = self._roi_selected_idx
        if idx < 0 or idx >= len(self.overview._rois):
            QMessageBox.information(self, "No ROI selected",
                                    "Select a ROI in the list first.")
            return
        roi = self.overview._rois[idx]
        name, ok = QInputDialog.getText(self, "Rename ROI", "ROI name:", text=roi["name"])
        if not ok or not name.strip():
            return
        new_name = name.strip()
        # 重名检测（排除自身）
        existing = {r["name"] for i, r in enumerate(self.overview._rois) if i != idx}
        if new_name in existing:
            QMessageBox.warning(self, "Duplicate name",
                                f'ROI name "{new_name}" already exists.\nPlease choose a different name.')
            return
        roi["name"] = new_name
        label_item = self.overview._roi_artists[idx][1]
        try:
            label_item.setText(new_name)
        except Exception:
            pass
        self.overview._update_info()
        self.overview.rois_changed.emit(list(self.overview._rois))
        self._drawing_overview()._refresh_hint()

    def _current_patch_label(self):
        idx = self.current_patch_idx
        if 0 <= idx < len(self.patches):
            return patch_name(self.patches[idx], idx)
        return f"P{idx+1}"

    def _patch_index_of(self, pid):
        for i, pd in enumerate(self.overview._patches if self.overview else []):
            if pd.get("id") == pid:
                return i
        return -1

    def delete_patch(self, pid):
        """Delete the patch with id `pid`, as a navigator Delete would.

        Public for other steps' patch lists (Step1's Patches strip): the edit
        goes out through the panel's `patches_changed` like every other, so
        the model, the navigator, Step1 and the published geometry follow.
        """
        idx = self._patch_index_of(pid)
        if idx < 0 or not getattr(self.overview, "_patch_edit_allowed", True):
            return False
        self.overview._remove_patch(idx)
        return True

    def add_patches(self, rects):
        """Add generated patches (level-0 rectangles) as one edit.

        Same path as a drawn patch: new ids from the one model, one
        `patches_changed`, so the navigator, Step1 and the published geometry
        follow. Refused where patch editing is not allowed.
        """
        if self.overview is None or not getattr(self.overview, "_patch_edit_allowed", True):
            return []
        return self.overview.add_patch_rects(rects)

    def delete_patches(self, pids):
        """Delete the patches with these ids as one edit (one publication)."""
        if self.overview is None or not getattr(self.overview, "_patch_edit_allowed", True):
            return 0
        idx = [self._patch_index_of(pid) for pid in pids]
        return self.overview.remove_patches([i for i in idx if i >= 0])

    def restore_patches(self, records, replace=False):
        """Saved patches back with their ids and names, as one edit (a loaded
        plan). See `OverviewPanel.restore_patch_records`."""
        if self.overview is None or not getattr(self.overview, "_patch_edit_allowed", True):
            return [], {}
        if not self._is_full_wsi_mode():
            rois = self._standard_rois()
            existing = self.overview._patches
            coords = [p.get("coords") for p in existing]
            coords += [r.get("bbox") or r.get("bbox_fullres") for r in records or []]
            owners = [self._patch_roi_index(c, rois) if c and len(c) == 4 else None
                      for c in coords]
            if any(owner is None for owner in owners):
                QMessageBox.warning(self, "Load plan",
                                    "Each patch centre must be inside exactly one ROI; no patches were changed.")
                return [], {}
            if len(rois) > 1 and any(owner != 0 for owner in owners[len(existing):]):
                QMessageBox.warning(self, "Load plan",
                                    "Every plan patch must belong to the current ROI; no patches were changed.")
                return [], {}
            for patch, owner in zip(existing, owners):
                patch["roi_idx"] = owner
        return self.overview.restore_patch_records(records, replace=replace)

    def rename_patch(self, pid, name):
        """Rename the patch with id `pid`; refused for an empty or taken name."""
        idx = self._patch_index_of(pid)
        if idx < 0:
            return False
        return self.overview.rename_patch(idx, name)

    def _rename_patch_at(self, idx):
        """Ask for a new name for the patch in list row `idx`.

        The id stays; only what every view shows changes. The edit goes out
        through the panel's `patches_changed`, the same path as any other
        patch edit, so the navigator, the lists, Step1 and the published
        geometry all follow it.
        """
        panel = self.overview
        if panel is None or not 0 <= idx < len(panel._patches):
            return False
        if not getattr(panel, "_patch_edit_allowed", True):
            return False
        current = panel.patch_name(idx)
        name, ok = QInputDialog.getText(self, "Rename patch", "Patch name:", text=current)
        if not ok:
            return False
        new = str(name).strip()
        if not new or new == current:
            return False
        if any(panel.patch_name(i) == new for i in range(len(panel._patches)) if i != idx):
            QMessageBox.warning(self, "Duplicate name",
                                f'Patch name "{new}" already exists.\nPlease choose a different name.')
            return False
        renamed = panel.rename_patch(idx, new)
        if renamed:
            self._drawing_overview()._refresh_hint()
        return renamed

    def _delete_selected_patch(self):
        idx = self._patch_selected_idx
        if idx < 0 or idx >= len(self.overview._patches):
            return
        del self.overview._patches[idx]
        self.overview._rebuild_patch_artists()
        self._reindex_roi_patch_links()
        self.overview._update_info()
        self.overview.patches_changed.emit(self.overview._patch_coords())
        self.overview.rois_changed.emit(list(self.overview._rois))

    def _load_existing_config(self):
        path = os.path.join(self.output_dir, "correction_config.json")
        self._loaded_config = _load_correction_config(path)
        raw_decisions = dict((self._loaded_config or {}).get("channel_decisions") or {})
        # v15: a previous run's final methods are kept only as reference — they
        # no longer pre-seed this session's assignments. Until the user assigns
        # a method (checkbox / combo / decision panel), rows display the global
        # Method box value (default Both) via _refresh_channel_row.
        # THE READ BOUNDARY for old projects: `both` (and anything else
        # unreadable) becomes `original`, because that is what those Saves
        # actually published.
        self._prior_channel_decisions = {
            k: step0_handoff.migrate_correction_decision(v)
            for k, v in raw_decisions.items()}
        self._channel_decisions = {}
        params = (self._loaded_config or {}).get("method_params") or {}
        self._tophat_slider.blockSignals(True)
        self._tophat_slider.setValue(int(params.get("tophat_radius", TOPHAT_RADIUS_DEFAULT)))
        self._tophat_slider.blockSignals(False)
        self._cucim_slider.blockSignals(True)
        self._cucim_slider.setValue(int(params.get("cucim_sigma", CUCIM_SIGMA_DEFAULT)))
        self._cucim_slider.blockSignals(False)
        # Restore independent per-channel overrides only after the global
        # defaults are known. Older configs wrote both keys even when one was
        # merely a copy of the global value; an equal key can safely return to
        # inheritance without changing today's effective result.
        global_params = {
            "tophat_radius": int(self._tophat_slider.value()),
            "cucim_sigma": int(self._cucim_slider.value()),
        }
        explicit_per_key = (
            (self._loaded_config or {}).get("channel_param_overrides_schema")
            == CHANNEL_PARAM_OVERRIDES_SCHEMA)
        legacy_defaults = {
            "tophat_radius": int(TOPHAT_RADIUS_DEFAULT),
            "cucim_sigma": int(CUCIM_SIGMA_DEFAULT),
        }
        self._channel_params = {}
        for ch, raw in ((self._loaded_config or {}).get("channel_params") or {}).items():
            clean = {}
            for name in ("tophat_radius", "cucim_sigma"):
                try:
                    value = int((raw or {})[name])
                except (KeyError, TypeError, ValueError):
                    continue
                # Before explicit-per-key provenance existed, Apply/Process
                # wrote BOTH visible boxes. A module-default 15/50 can thus be
                # an automatic residue rather than a user override (the real
                # 35-vs-15 bug). Migrate that residue to inheritance. New files
                # carry the schema marker, so an intentionally entered 15/50
                # remains an exact local override forever.
                if not explicit_per_key and value == legacy_defaults[name]:
                    continue
                if value != global_params[name]:
                    clean[name] = value
            if clean:
                self._channel_params[str(ch)] = clean
        self._refresh_slider_labels()

    def _rebuild_channel_list(self):
        """Rebuild the public rows for this slide, through the dock adapter.

        The hand-built list that used to stand here was the pre-adapter
        fallback; there is one public list in the process now and it is the
        dock's, so a second construction path is a second list waiting to be
        reached.
        """
        self._dock_adapter.rebuild()
        self._fit_decision_status_width()

    def _background_correction_tab_width(self):
        """The drawn width of the `Background Correction` tab, or its hint
        before the bar has been laid out."""
        tabs = getattr(self, "_step0_tabs", None)
        if tabs is None or tabs.count() == 0:
            return 0
        bar = tabs.tabBar()
        width = bar.tabRect(0).width()
        return width if width > 0 else bar.tabSizeHint(0).width()

    def _fit_decision_status_width(self):
        """Fix the decision status line to the longest `Saved: …` line this
        slide can produce: every correctable channel, either method, and the
        widest radius and sigma the boxes accept."""
        label = getattr(self, "_decision_status", None)
        if label is None:
            return
        label.ensurePolished()
        metrics = label.fontMetrics()
        radius = int(TOPHAT_RADIUS_RANGE[1])
        sigma = int(CUCIM_SIGMA_RANGE[1])
        names = [ch for ch in (getattr(self, "_channel_order", None) or ())
                 if ch and ch != getattr(self, "nucleus_channel", None)]
        names = names or ["CHANNEL"]
        width = max(metrics.horizontalAdvance(
            f"Unsaved: {ch} {method}  (r={radius}, σ={sigma})")
            for ch in names for method in ("tophat", "cucim"))
        # PLUS ONE `Background Correction` TAB (user ruling, 2026-09-23): the
        # `Saved: …` line alone left the line's other messages -- "<channel>:
        # set radius/sigma, pick a method, press Enter." -- cut off. The
        # user's measure for the extra room is the width of this page's tab.
        width += self._background_correction_tab_width()
        label.setFixedWidth(width + 4)
        label.setText(label.full_text())

    # NOTE: `_refresh_channel_row` used to be defined TWICE in this class.
    # Python keeps the LAST definition, so the one that stood here -- the one
    # that locked a computed channel's checkbox and read `_channel_methods`
    # for its checked state -- could never run. It is gone rather than
    # merged: its two behaviours (lock on computed, checked == has a
    # correction method) are both things B4-A takes OUT of the checkbox,
    # which is now display visibility and nothing else. The live definition
    # is beside `_on_channel_visibility_toggled`.

    def _set_channel_computing(self, ch):
        """将通道状态设为计算中。"""
        row = self._channel_rows.get(ch)
        if not row:
            return
        from .. import theme
        theme.set_flag(row["row_widget"], "correction", "computing")
        self._refresh_channel_state(ch)

    def _set_channel_done(self, ch):
        """A channel's correction result landed: a STATUS, and only that.

        It used to tick the row's checkbox and paint the indicator green,
        because the checkbox meant "this channel is corrected". The checkbox
        is display visibility now, so a finished correction must not show a
        channel the user hid -- and "computed" is said where the other
        compute states are said: the row's state glyph (`_refresh_channel_state`
        derives `computed`/`stale`/`computing` from the signature bookkeeping).
        """
        self._computed_channels.add(ch)
        row = self._channel_rows.get(ch)
        if not row:
            return
        from .. import theme
        theme.set_flag(row["row_widget"], "correction", "done")
        self._refresh_channel_state(ch)
        self._refresh_channel_state(ch)

    # ── per-channel display colour: ONE store, shared with Channel Remap ──
    #  `_channel_colors` holds the USER's choices; anything not in it answers
    #  from the Channel Remap palette by channel index, which is exactly the
    #  rule `ChannelWorkbench.set_channel_images` uses. So a channel wears the
    #  same colour in the Background Correction list, the Channel Remap layer
    #  list, the compare panels and the full image -- before anyone picks a
    #  colour at all -- and a pick on either side moves both.
    def _palette_channel_order(self):
        """The channel order the palette is dealt over: exactly the list
        `_sync_step0_to_workbench` hands the workbench, so index i here is
        index i there. `_channel_order` is empty mid-rebuild, hence the
        loader fallback."""
        names = list(getattr(self, "_channel_order", ()) or ())
        if not names and getattr(self, "loader", None) is not None:
            try:
                names = list(self.loader.channel_names())
            except Exception:                       # noqa: BLE001
                names = []
        return [ch for ch in names if not _is_non_marker_channel(ch)]

    def _default_channel_color(self, ch):
        """The palette default for `ch` as (r, g, b) floats 0-1."""
        order = self._palette_channel_order()
        try:
            i = order.index(ch)
        except ValueError:
            return getattr(self, "_marker_color", (0.0, 1.0, 0.3))
        return _channel_hex_to_rgb01(CHANNEL_PALETTE[i % len(CHANNEL_PALETTE)])

    def _default_channel_color_hex(self, ch):
        """The palette default for `ch` as "#rrggbb".

        Registered with the Block01 display state as its default source, so
        the colour a user sees before picking anything is dealt ONCE and every
        step reads that same deal. Step1 used to deal its own from its own
        palette, which is how one channel came up in two colours.
        """
        if ch and ch == self.nucleus_channel:
            rgb = getattr(self, "_nuc_color", (0.0, 0.5, 1.0))
        else:
            rgb = self._default_channel_color(ch)
        return QtGui.QColor(int(rgb[0] * 255), int(rgb[1] * 255),
                            int(rgb[2] * 255)).name()

    def _channel_color(self, ch):
        """THE colour of `ch` as (r, g, b) floats 0-1 -- the one answer every
        view asks for.

        Block01's shared display state decides it: Step0, Step1's channel
        rows, the Intensity histogram, the compare panels, the full image and
        the Tissue Preview all ask the same object, so "the same channel is
        two colours in two steps" is not a state this program can reach.

        The shared answer is "#rrggbb", because that is what a swatch, a
        QColor and a saved session all are. This page's floats are kept and
        returned WHEN THEY AGREE with it -- an 8-bit round trip turns the
        (0.0, 1.0, 0.3) a caller chose into (0.0, 1.0, 0.302), and a tint
        handed to the full image should be the number that was chosen, not a
        re-derivation of it. Agreement is the condition, so this can return a
        more precise value but never a different colour: the moment another
        step picks something else, the hex wins and the stale float is
        ignored.
        """
        if not ch:
            return getattr(self, "_marker_color", (0.0, 1.0, 0.3))
        hexc = self.display.state.color(ch)
        candidates = [self._channel_colors.get(ch)]
        if ch == self.nucleus_channel:
            candidates.append(getattr(self, "_nuc_color", None))
        candidates.append(self._default_channel_color(ch))
        for rgb in candidates:
            if rgb is not None and _color_hex(rgb) == hexc:
                return tuple(float(v) for v in rgb)
        return _channel_hex_to_rgb01(hexc)

    def _channel_color_hex(self, ch):
        if not ch:
            rgb = getattr(self, "_marker_color", (0.0, 1.0, 0.3))
            return QtGui.QColor(int(rgb[0] * 255), int(rgb[1] * 255),
                                int(rgb[2] * 255)).name()
        return self.display.state.color(ch)

    def _channel_swatch_hex(self, ch):
        """`#rrggbb` for a channel's swatch (the dock adapter asks this)."""
        return self._channel_color_hex(ch)

    def _push_color_to_workbench(self, ch, rgb):
        """Mirror a colour into the Channel Remap layer list. Silent: the
        workbench's own setter does not re-emit, so this cannot loop."""
        wb = getattr(self, "_cond_workbench", None)
        setter = getattr(wb, "set_channel_color", None)
        if setter is None:
            return
        setter(ch, QtGui.QColor(int(rgb[0] * 255), int(rgb[1] * 255),
                                int(rgb[2] * 255)).name())

    def _on_model_color_changed(self, ch, hexc):
        """The channel model's colour changed: the one store follows, and with
        it the compare panels, the full image and the Intensity window's
        histogram. Our own writes echo back through here; comparing against the
        store's current answer swallows the echo instead of looping."""
        if not ch or QtGui.QColor(hexc).name() == self._channel_color_hex(ch):
            return
        c = QtGui.QColor(hexc)
        rgb = (c.red() / 255.0, c.green() / 255.0, c.blue() / 255.0)
        if ch == self.nucleus_channel:
            self._apply_nucleus_color(rgb)
        else:
            self._apply_channel_color(ch, rgb)

    def _on_workbench_color_changed(self, ch, hexc):
        """A swatch was picked in the Channel Remap layer list: the same
        colour is now this page's colour for that channel."""
        c = QtGui.QColor(hexc)
        rgb = (c.red() / 255.0, c.green() / 255.0, c.blue() / 255.0)
        if ch and ch == self.nucleus_channel:
            self._apply_nucleus_color(rgb, push_workbench=False)
        else:
            self._apply_channel_color(ch, rgb, push_workbench=False)

    def _on_channel_swatch_clicked(self, ch):
        """A swatch in the Channels list was clicked: pick that channel's
        display colour. The nucleus channel drives `_nuc_color` and the DAPI
        overlay; every other channel drives `_channel_colors` (the compare
        panels) and the full image's tint."""
        if ch and ch == self.nucleus_channel:
            self._pick_nucleus_color()
        else:
            self._pick_channel_color(ch)

    def _apply_channel_color(self, ch, rgb, push_workbench=True):
        """`ch` is this colour now. One write, ONE fan-out.

        The write is Block01's shared state -- which is what makes Step1's
        row, the Intensity histogram and the Tissue Preview follow a Step0
        pick without this page knowing they exist. The fan-out over this
        page's own widgets is `_fanout_channel_color`, and it runs exactly
        once: the shared state calls it back when the colour CHANGED, and
        this method calls it directly when it did not (a re-pick of the same
        colour still has to reach a view that was rebuilt since).

        It used to run unconditionally and again through the subscription,
        so the compare panels were re-tinted twice per pick -- one lookup-table
        swap too many, and, more to the point, a second answer arriving after
        the first.
        """
        self._channel_colors[ch] = rgb
        if not self.display.state.set_color(ch, rgb, origin="step0"):
            self._fanout_channel_color(ch, push_workbench=push_workbench)

    def _fanout_channel_color(self, ch, push_workbench=True):
        """Give `ch`'s settled colour to every view this page owns.

        The swatch (via the channel model), the Channel Remap layer list, the
        compare panels and the full image's tint. Reads the colour rather
        than taking it as an argument, so a fan-out cannot paint something
        the shared state did not agree to.
        """
        rgb = self._channel_color(ch)
        if push_workbench:
            self._push_color_to_workbench(ch, rgb)
        # Invalidate this channel's cached composites, then redraw.
        for k in [k for k in self._preview_cache if k[0] == ch]:
            del self._preview_cache[k]
        if self._owe_own_redraw(ch):
            self.channel_color_changed.emit(ch, self._channel_color_hex(ch))
            return
        if ch == self.current_channel and self._last_payload is not None:
            self._rebuild_payload_rgb(ch)
            self._refresh_preview_display(keep_zoom=True)
        # The compare panels draw the same channel in the same colour, and
        # they draw it NOW. They used to be reached only through
        # `_refresh_preview_display`, from inside a branch that ran only when
        # a legacy payload existed — and in compare mode there is none, so
        # recolouring the channel on screen changed nothing until the user
        # switched away and back. This is a lookup-table swap on tiles that
        # are already pooled: no read, no correction, no camera.
        self._push_channel_tint_to_compare(ch)
        self.channel_color_changed.emit(ch, self._channel_color_hex(ch))
        # The full image draws the SAME channel in the SAME colour: a lookup
        # table swap, no re-read and no request.
        if ch == self.current_channel:
            explore_tab = getattr(self, "_explore_tab", None)
            stack = explore_tab.stack if explore_tab is not None else None
            set_tint = getattr(getattr(stack, "controller", None), "set_tint", None)
            if set_tint is not None:
                set_tint(self._full_image_tint(ch))
        # The Tissue Preview follows the colour too, and it is not asked
        # here: the shared state's own write is the request.

    def _push_channel_tint_to_compare(self, ch):
        """Give the panels `ch`'s colour, tagged with the channel it is for.

        Tagged, so recolouring a channel that is NOT on screen changes
        nothing now and is used the moment that channel is shown — rather
        than repainting the current channel's pixels in another channel's
        colour.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None or not getattr(strip, "built", False) or not ch:
            return
        if ch == self.nucleus_channel and ch != self.current_channel:
            strip.set_nucleus_tint(self._channel_color(ch))
            return
        strip.set_tint(self._channel_color(ch), channel=ch)

    def _pick_channel_color(self, ch, btn=None):
        """弹颜色对话框，让用户选择通道显示颜色。"""
        from ...qt.QtWidgets import QColorDialog
        if not ch:
            return
        rgb = self._channel_color(ch)
        init_color = QtGui.QColor(int(rgb[0]*255), int(rgb[1]*255), int(rgb[2]*255))
        color = QColorDialog.getColor(init_color, self, f"Color for {ch}")
        if not color.isValid():
            return
        new_rgb = (color.red()/255.0, color.green()/255.0, color.blue()/255.0)
        if btn is not None:                     # legacy callers with their own swatch
            btn.setStyleSheet(
                f"QPushButton{{background:{color.name()};border:1px solid #555;"
                f"border-radius:2px;}}"
                f"QPushButton:hover{{border:1px solid #aaa;}}")
        if ch == self.current_channel:
            self._marker_color = new_rgb
        self._apply_channel_color(ch, new_rgb)

    def _pick_nucleus_color(self):
        """弹颜色对话框，让用户选择 nucleus 叠加显示颜色。"""
        from ...qt.QtWidgets import QColorDialog
        rgb = self._channel_color(self.nucleus_channel)
        init_color = QtGui.QColor(int(rgb[0] * 255), int(rgb[1] * 255), int(rgb[2] * 255))
        color = QColorDialog.getColor(init_color, self, "Color for nucleus")
        if not color.isValid():
            return
        self._apply_nucleus_color((color.red() / 255.0, color.green() / 255.0,
                                   color.blue() / 255.0))

    def _apply_nucleus_color(self, rgb, push_workbench=True):
        """Record the DAPI overlay colour and push it to every view."""
        self._nuc_color = rgb
        nuc = self.nucleus_channel
        if nuc:
            self.display.state.set_color(nuc, rgb, origin="step0-nucleus")
            self._channel_colors[nuc] = self._nuc_color
            if push_workbench:
                self._push_color_to_workbench(nuc, self._nuc_color)
        if self._last_payload is not None and self.current_channel:
            self._rebuild_payload_rgb(self.current_channel)
            self._refresh_preview_display(keep_zoom=True)
        # The panels' nucleus overlay takes the colour now, not at the next
        # channel switch: same reason as the marker colour, and the same
        # lookup-table swap.
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None and getattr(strip, "built", False):
            if nuc and nuc == self.current_channel:
                strip.set_tint(self._nuc_color, channel=nuc)
            strip.set_nucleus_tint(self._nuc_color)
        if nuc:
            self.channel_color_changed.emit(nuc, self._channel_color_hex(nuc))
        # The full image draws the nucleus in this same colour; swapping the
        # lookup table is all it takes -- no re-read, no re-quantisation and
        # no request. With no stack up, the new colour is simply what the
        # next build starts from.
        overlay = self._full_image_overlay()
        if overlay is not None:
            overlay.set_tint(self._nuc_color)
        # The thumbnail's DAPI composite is in this colour too, when the
        # layer is on -- through the shared state's own request.

    # ── the DAPI layer switch (the nucleus row's checkbox) ───────────────
    def _sync_nucleus_row_checkbox(self, on):
        """Reflect the DAPI layer state in the nucleus row's checkbox, and in
        the compare panels' hidden holder, without re-entering."""
        if getattr(self, "_nucleus_vis_syncing", False):
            return
        self._nucleus_vis_syncing = True
        try:
            on = bool(on)
            holder = getattr(self, "_btn_show_nucleus", None)
            if holder is not None and holder.isChecked() != on:
                holder.setChecked(on)
            row = (self._channel_rows or {}).get(self.nucleus_channel)
            cb = row.get("checkbox") if row else None
            if cb is not None and cb.isChecked() != on:
                cb.blockSignals(True)
                cb.setChecked(on)
                cb.blockSignals(False)
        finally:
            self._nucleus_vis_syncing = False

    def _nucleus_layer_visible(self):
        """Whether the user wants the DAPI layer -- the ONE answer.

        The nucleus row's checkbox in the Channels list is the state; the
        hidden holder and the full-image toolbar button are mirrors of it,
        kept by `_sync_nucleus_row_checkbox`. Reading the row rather than a
        mirror is what makes it the source of truth instead of merely the
        thing that is usually right: a mirror that fell out of step is then
        a display bug and not a behaviour change.

        The holder answers only before the Channels list exists -- a
        half-built page, and the tests that drive one -- and the constant
        answers before even that.
        """
        return self._channel_display_visible(
            getattr(self, "nucleus_channel", None))

    def _reset_nucleus_layer_default(self):
        """Put the DAPI layer back to its default (on) in BOTH views.

        A new dataset forgets that the user turned DAPI off on the previous
        one: the decision was about those pixels, and carrying it across
        would leave a fresh slide missing its reference layer for no reason
        the user could see.

        Called on a dataset (re)load. It goes through the same toggle that
        the checkbox uses, so the compare panels, the full-image toolbar
        button and the nucleus row's checkbox all follow -- there is no
        second path that could leave one of them out of step.
        """
        holder = getattr(self, "_btn_show_nucleus", None)
        if holder is None:
            return
        if holder.isChecked() != DAPI_LAYER_DEFAULT_ON:
            holder.setChecked(DAPI_LAYER_DEFAULT_ON)
        self._on_nucleus_visibility_toggled(DAPI_LAYER_DEFAULT_ON)
        self._sync_nucleus_row_checkbox(DAPI_LAYER_DEFAULT_ON)

    def _on_nucleus_visibility_toggled(self, on):
        """Put the DAPI layer's switch at `on`, everywhere.

        The nucleus row's checkbox in the Channels list IS this state; the
        hidden `_btn_show_nucleus` holder and the full-image toolbar's
        `_btn_full_nucleus` are mirrors of it, and both views read the state
        through `_nucleus_layer_visible`.

        The checkbox is written here rather than only mirrored FROM here,
        because this is the entry point in both directions: the checkbox's
        own signal arrives here, where writing it back is a no-op, and so
        does every programmatic set -- the dataset reset, and the tests. If
        this only moved the mirrors, setting the state in code would leave
        the source of truth saying the opposite, which is exactly the split
        this method exists to prevent.

        It is purely a display switch: DAPI never enters Process/Apply/
        on-demand/Save, and no method is recorded for it.
        """
        if getattr(self, "_nucleus_vis_syncing", False):
            return
        on = bool(on)
        nucleus = getattr(self, "nucleus_channel", None)
        if not nucleus:
            return
        self._nucleus_vis_syncing = True
        try:
            print(f"[step0] DAPI layer {'shown' if on else 'hidden'}",
                  flush=True)
            # THE ANSWER GOES TO ITS OWNER, and the mirrors follow from
            # there: `_on_shared_visibility_changed` moves the row, the two
            # buttons and the picture. Writing the widgets here as well made
            # this method the second place the answer lived, and a write
            # that changes nothing would still have redrawn.
            self.display.state.set_display_visible(nucleus, on,
                                                   origin="step0-dapi")
        finally:
            self._nucleus_vis_syncing = False

    def _rebuild_payload_rgb_from(self, payload, ch, nucleus_rgb, marker_rgb):
        """Record `marker_rgb` as the channel's colour.

        This used to composite three float32 RGB previews into the payload
        (~215 ms for a 2720x2336 patch, and it ran twice per channel switch).
        Nothing read them: the panels are coloured by a lookup table at paint
        time now (`_refresh_preview_display`), so the only thing left to do
        is remember the colour. Kept as the one place every caller already
        goes through; any stale composites are dropped.
        """
        if payload is None:
            return
        self._channel_colors[ch] = marker_rgb
        for rgb_key in ("original_rgb", "tophat_rgb", "cucim_rgb"):
            payload.pop(rgb_key, None)

    def _rebuild_payload_rgb(self, ch):
        """用当前通道颜色重新合成_last_payload中的RGB图。"""
        payload = self._last_payload
        if payload is None:
            return
        self._rebuild_payload_rgb_from(
            payload,
            ch,
            self._channel_color(self.nucleus_channel),
            self._channel_color(ch),
        )

    def _preseed_compare_display(self, channel):
        """Tell the panels what `channel` looks like before they show it."""
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None or not getattr(strip, "built", False) or not channel:
            return
        # Only numbers that are ALREADY known. Asking for a window this page
        # does not have would read the slide on the GUI thread, and the three
        # controllers are about to read that very level on workers; the seed
        # arrives through `_on_channel_overview_ready` instead.
        if self._display_mapping_is_real(channel):
            lo, hi, gamma = self.display_window(channel)
            strip.set_display_mapping(lo, hi, gamma, channel=channel)
        strip.set_tint(self._channel_color(channel), channel=channel)

    def _display_mapping_is_real(self, ch, nucleus=False):
        """Is this channel's display window derived from ITS OWN pixels yet?

        Per ROLE: the nucleus overlay has its own window and its own
        provisional state, and a marker-role answer says nothing about it.

        A channel whose slide overview has not been read has no window, and
        the placeholder that stands in for one is 0..1 — which, published as
        a display window over 8/16-bit data, saturates every pixel. That is
        the over-exposed compare panel: not a wrong channel, a window that
        belongs to no channel at all. So the placeholder is never published;
        the panels keep the range each derives from its own overview record
        until `_on_channel_overview_ready` brings the real numbers.
        """
        # Block01's shared state first: a window worked out on the seed
        # thread lands THERE, and neither the workbench nor this page's
        # fallback hears about it. Asking only those two made a real window
        # look provisional for as long as it was only in the shared store --
        # and a provisional window is not published, so the panels kept the
        # range they had.
        state = getattr(getattr(self, "display", None), "state", None)
        if state is not None and state.mapping(
                ch, nucleus=nucleus, table=STEP0_TABLE) is not None:
            return True
        if nucleus:
            # Publishing the 0..1 placeholder as a NUCLEUS window is exactly
            # the over-exposed overlay this gate exists to prevent, and the
            # records below know only the marker role.
            return False
        # STEP0's records hold only real windows -- seeded from pixels or
        # typed -- never the placeholder.
        return window_tables.get(self._records(STEP0_TABLE), ch) is not None

    def _refresh_preview_display(self, keep_zoom=False):
        """Push the page's display state onto the three compare viewers.

        The panels no longer HOLD a picture that has to be re-composited:
        they are three tile viewers, and colour, display mapping and the two
        layer switches are things their controllers apply at paint time to
        whatever tiles are already in their pools. So this is a handful of
        setter calls rather than a render -- which is why every caller can
        afford to be as blunt as it is (a colour swap, a Min/Max drag, a
        switch), and why the ~215 ms recomposite this used to cost is gone.

        The MAPPING is `_display_mapping_for`, the same numbers the full
        image is given, so a channel looks the same in both modes; and all
        three panels share it, so a corrected result that is darker IS
        darker rather than being renormalised into looking the same.

        `keep_zoom` is accepted and ignored. Nothing here moves a camera --
        it could not, the three cameras are the user's -- and the argument
        is kept so the call sites, which have passed it for as long as the
        panels have existed, need not all change to say nothing.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None or not strip.built:
            return
        channel = self.current_channel
        if not channel:
            return
        strip.set_tint(self._channel_color(channel), channel=channel)
        # `display_window` answers None while the channel is still
        # provisional -- its pixels have not arrived, so there is no window
        # to publish and the 0..1 placeholder must never be published as one.
        window = self.display_window(channel)
        if window is not None and self._display_mapping_is_real(channel):
            strip.set_display_mapping(*window, channel=channel)
        else:
            print(f"[Step0] {channel} has no display window yet; "
                  "the panels keep their own range until it is read")
        # The marker switch is an opacity gate on every layer the controller
        # owns, not a lookup table of zeros: black pixels would still
        # occlude the nucleus added on top of them.
        # THE CHANNEL'S display answer, not a button's: the switch is a view
        # of it, and a page that read the button drew a channel Step1 had
        # hidden (and hid one it had shown).
        strip.set_marker_visible(self._marker_layer_visible())
        nucleus = self.nucleus_channel
        if nucleus:
            # Asked for first, so a channel whose pixels have arrived is
            # seeded rather than left provisional for another round.
            nuc_window = self.display_window(nucleus, nucleus=True)
            if nuc_window is not None and self._display_mapping_is_real(
                    nucleus, nucleus=True):
                strip.set_nucleus_display_mapping(*nuc_window)
            strip.set_nucleus_tint(self._channel_color(nucleus))
            # Never added to itself: the marker layer IS the nucleus channel
            # when the user has selected that row. Suppression only -- the
            # switch below stays the user's.
            strip.set_nucleus_suppressed(nucleus == channel)
            strip.set_nucleus_enabled(self._nucleus_layer_visible())

    # ── the metrics, and when they are allowed to run ────────────────────
    #
    # `_update_compare_metrics` is not cheap: it assembles each panel's whole
    # visible region out of tiles and computes two statistics over it. On the
    # real slide, with every tile already resident, ten consecutive marker
    # clicks measured 108-290 ms EACH inside the click handler -- 1.4 s in
    # which the row click had already moved the three panels but the event
    # loop was never entered, which is the "the image switched and then the
    # window froze" the user reported.
    #
    # Nine of those ten measurements were never read by anybody: they were
    # painted and replaced before the next click returned. So the click no
    # longer measures. It marks the labels pending and (re)starts ONE
    # page-level single-shot timer; a stream of clicks keeps pushing the
    # deadline out and only the channel the user stopped on is measured.
    #
    # The timer coalesces INPUT and nothing else. It does not make the
    # measurement asynchronous -- it still runs on the GUI thread, reading
    # the controllers and their caches on the thread that owns them -- and
    # there is no `processEvents`, no sleep and no polling anywhere in it.
    # What it buys is that the ten clicks cost ten image switches plus ONE
    # measurement instead of ten.
    #
    # Because time passes between planning and measuring, the plan carries
    # WHAT IT IS FOR and the fire re-derives the same thing from live state.
    # Anything that has moved in between -- the dataset, the mode, the
    # channel, a panel's method or parameter -- and the measurement is
    # dropped rather than written under a label that now names something
    # else. See `_compare_metrics_plan_now`.

    # How long the click stream is allowed to settle before the panels are
    # measured. Long enough to swallow a run of clicks, short enough that a
    # single click feels like it answered immediately.
    _COMPARE_METRICS_QUIET_MS = 150

    def _compare_metric_labels(self):
        """`(label, source, display name)` for the three metric lines."""
        return ((self._metrics_original, "original", "Original"),
                (self._metrics_tophat, "tophat", "TopHat"),
                (self._metrics_cucim, "cucim", "cucim"))

    def _compare_metrics_plan_now(self):
        """What a measurement started RIGHT NOW would be a measurement of,
        or None when there is nothing measurable.

        Everything in here is a reason an old result would be WRONG under
        the current labels rather than merely stale: the dataset generation,
        that the panels are the view at all, the channel the page is on, and
        each panel's own channel, method and parameter. Two plans that
        compare equal describe the same three pictures.

        The panels' RECTANGLE is deliberately not in it. A pan during the
        quiet period does not invalidate anything -- the metric is "what the
        three panels are showing", so it is measured over wherever they are
        when it runs. What IS required is that each panel has a viewport at
        all: a controller that has not been given one yet has no pixels on
        screen to measure and no plan can name it.
        """
        if not self._compare_mode():
            return None
        channel = self.current_channel
        strip = getattr(self, "_compare_strip_widget", None)
        if not channel or strip is None or not strip.built:
            return None
        if getattr(strip, "pending", False):
            # A switch is prepared but not published: the three panels are
            # still on the PREVIOUS channel, and this page's labels already
            # name the new one. There is nothing here that can honestly be
            # measured, so the labels stay at a dash and the strip's
            # `publication_changed` plans the one measurement that counts.
            return None
        panels = []
        for controller in strip.controllers:
            if controller is None:
                return None
            if getattr(controller, "_current_bbox", None) is None:
                return None
            panels.append((getattr(controller, "channel", None),
                           getattr(controller, "method", None),
                           tuple(getattr(controller, "params", ()) or ())))
        if len(panels) != len(COMPARE_SOURCES):
            return None
        if any(panel[0] != channel for panel in panels):
            # The panels are not showing the channel these labels name.
            # The tuple would still be self-consistent -- it carries both
            # facts -- so it would compare equal to itself at fire time and
            # write one channel's numbers under another's heading. Whatever
            # moved the panels out from under the page, there is nothing
            # here that can honestly be measured.
            return None
        return (int(self._dataset_gen), channel, tuple(panels))

    def _schedule_compare_metrics(self):
        """The ONE way the metrics are asked for.

        Both things that change what is being measured -- a row click and a
        parameter edit -- come through here, so there is a single pending
        state and a single timer rather than two that could each be holding
        a different answer.

        Restarting is the point: `QTimer.start` on a running single-shot
        timer moves the deadline, so a run of clicks leaves exactly one
        measurement, of the last one.
        """
        timer = getattr(self, "_compare_metrics_timer", None)
        plan = self._compare_metrics_plan_now()
        self._compare_metrics_plan = plan
        if plan is None:
            # Nothing to measure (no panels, not in compare mode, no
            # viewport yet). Anything already pending is abandoned rather
            # than left to fire into a page that has moved on.
            if timer is not None:
                timer.stop()
            strip = getattr(self, "_compare_strip_widget", None)
            if strip is not None and getattr(strip, "pending", False):
                # Except for the one case where there IS something on
                # screen and it is not what the labels name: a pending
                # channel switch. The numbers must come down, or they sit
                # there describing the previous channel under the new
                # channel's heading.
                for label, _source, name in self._compare_metric_labels():
                    label.setText(f"{name} → —")
            return
        # The numbers on screen belong to the PREVIOUS channel from the
        # instant the panels move off it, so they come down now. A dash is
        # what a panel with no number to show has always said.
        for label, _source, name in self._compare_metric_labels():
            label.setText(f"{name} \u2192 \u2014")
        if timer is not None:
            timer.start(self._COMPARE_METRICS_QUIET_MS)

    def _compare_metrics_pending(self):
        """True while a measurement is planned and has not run yet."""
        return self._compare_metrics_plan is not None

    def _on_compare_metrics_quiet(self):
        """The click stream stopped. Measure -- if the plan still holds.

        The plan is consumed either way: a fire that finds the world has
        moved drops it, and the next real change will make a new one. What
        must never happen is the previous channel's numbers appearing under
        the current channel's labels, and that is exactly what the equality
        below rules out.
        """
        plan = self._compare_metrics_plan
        self._compare_metrics_plan = None
        if plan is None or plan != self._compare_metrics_plan_now():
            return
        self._update_compare_metrics()

    def _update_compare_metrics(self):
        """SNR / BG-CV for what the three panels are showing.

        Read out of the controllers' OWN tile caches, over the region and at
        the level each of them is currently on, by `_snapshot_from_caches`
        -- a key-checked assembly. A number can therefore only ever come
        from tiles belonging to that panel's exact selection, and a panel
        whose viewport is not wholly cached yet shows a dash rather than a
        number computed from a hole.

        No read and no kernel: it measures exactly the pixels on screen --
        and it is not cheap for that reason. It is reached only from
        `_on_compare_metrics_quiet`, once the stream of changes to what is
        being measured has stopped, and deliberately NOT per range event: a
        drag would otherwise recompute two whole-viewport statistics per
        mouse move.
        """
        labels = self._compare_metric_labels()
        strip = getattr(self, "_compare_strip_widget", None)
        stacks = getattr(strip, "stacks", None) if strip is not None else None
        for label, source, name in labels:
            metrics = None
            if stacks is not None:
                arrays = self._compare_region_arrays(stacks, source)
                arr = arrays.get("original_raw" if source == "original"
                                 else f"{source}_raw")
                if arr is not None:
                    try:
                        metrics = _compute_bg_metrics(arr)
                    except Exception:                       # noqa: BLE001
                        metrics = None
                elif stacks is not None and self._compare_engine_level(source) is not None:
                    # §16.8: the engine draws, the Python panels read nothing
                    # themselves -- the tiles are asked for, cache-only, and
                    # the measurement planned again once they are in
                    self._fill_compare_metric_tiles(stacks, source)
            if metrics:
                label.setText(self._metric_text(name, metrics)
                              + "   (preview)")
            else:
                label.setText(f"{name} \u2192 \u2014")

    def _compare_engine_level(self, source):
        """§16.8: the level the engine's published picture of panel `source`
        was admitted at, when the engine draws the strip; else None."""
        strip = getattr(self, "_compare_strip_widget", None)
        engine = getattr(strip, "engine", None) if strip is not None else None
        if engine is None or engine.picture != "engine":
            return None
        try:
            idx = COMPARE_SOURCES.index(source)
            return engine.panels[idx].published_level
        except (ValueError, IndexError):
            return None

    def _compare_metric_region(self, stacks, source):
        """`(controller, level, y0, x0, h, w)` of panel `source`, or None."""
        try:
            idx = COMPARE_SOURCES.index(source)
        except ValueError:
            return None
        controllers = list(getattr(stacks, "controllers", ()) or ())
        if idx >= len(controllers):
            return None
        controller = controllers[idx]
        bbox = getattr(controller, "_current_bbox", None)
        if bbox is None:
            return None
        level = self._compare_engine_level(source)
        if level is None:
            level = int(getattr(controller, "level", 0) or 0)
        try:
            ds = float(stacks.provider.level_downsample(level))
            y0_l0, x0_l0, y1_l0, x1_l0 = (float(v) for v in bbox)
        except Exception:                                   # noqa: BLE001
            return None
        if not ds > 0:
            return None
        y0, x0 = max(0, int(y0_l0 / ds)), max(0, int(x0_l0 / ds))
        h = max(1, int((y1_l0 - y0_l0) / ds))
        w = max(1, int((x1_l0 - x0_l0) / ds))
        return controller, int(level), y0, x0, h, w

    def _fill_compare_metric_tiles(self, stacks, source):
        """The tiles panel `source`'s measurement lacks, asked for on the
        strip's scheduler (cache-only, behind the visible work); one new
        measurement plan once the last of them is in."""
        region = self._compare_metric_region(stacks, source)
        scheduler = getattr(stacks, "scheduler", None)
        if region is None or scheduler is None:
            return
        controller, level, y0, x0, h, w = region
        tile_size = int(getattr(getattr(controller, "grid", None), "tile_size", 0) or 0)
        if tile_size <= 0:
            return
        corrected = getattr(controller, "method", None) in ("tophat", "cucim")
        cache = getattr(scheduler, "corrected_cache" if corrected else "raw_cache", None)
        if cache is None:
            return
        keys = []
        for ty in range(y0 // tile_size, (y0 + h - 1) // tile_size + 1):
            for tx in range(x0 // tile_size, (x0 + w - 1) // tile_size + 1):
                key = (controller._make_correction_key(tx, ty, level) if corrected
                       else controller._make_raw_key(tx, ty, level))
                if cache.get(key) is None:
                    keys.append(key)
        if keys:
            _CompareMetricFill.ask(self, scheduler, source, keys)

    def _compare_region_arrays(self, stacks, source):
        """`_snapshot_from_caches` over panel `source`'s current viewport.

        The region is the controller's own `_current_bbox` -- what IT
        decided is visible, in level-0 coordinates -- converted to the level
        it is drawing at, so the arrays are the pixels on screen and nothing
        beyond them. When the engine draws the strip, the level is the one
        its published picture was admitted at (§16.8).
        """
        region = self._compare_metric_region(stacks, source)
        if region is None:
            return {}
        controller, level, y0, x0, h, w = region
        return self._snapshot_from_caches(
            controller, getattr(stacks, "scheduler", None),
            controller.channel, level, y0, x0, h, w)

    def _snapshot_from_caches(self, controller, scheduler, channel,
                              level, y0, x0, h, w):
        """Whatever a viewer already holds for this exact region.

        The fast path: the tiles under the click were, for the most part,
        read or computed to put them on screen in the first place. A key is
        only trusted when it is the controller's OWN key for that tile --
        same source identity, channel, method, level-scaled parameter and
        quality -- so nothing from another selection can be pasted in, and
        a single missing tile abandons that array rather than leaving a
        hole. Returns `{}` when nothing whole could be assembled.
        """
        out = {}
        if controller is None or scheduler is None:
            return out
        grid = getattr(controller, "grid", None)
        tile_size = int(getattr(grid, "tile_size", 0) or 0)
        if tile_size <= 0:
            return out
        if getattr(controller, "channel", None) != channel:
            return out

        def assemble(cache, key_for):
            if cache is None:
                return None
            canvas = None
            for ty in range(y0 // tile_size, (y0 + h - 1) // tile_size + 1):
                for tx in range(x0 // tile_size, (x0 + w - 1) // tile_size + 1):
                    try:
                        arr = cache.get(key_for(tx, ty))
                    except Exception:                       # noqa: BLE001
                        return None
                    if arr is None:
                        return None
                    arr = np.asarray(arr)
                    if canvas is None:
                        canvas = np.zeros((h, w), np.float32)
                    ty0, tx0 = ty * tile_size, tx * tile_size
                    sy0, sx0 = max(0, y0 - ty0), max(0, x0 - tx0)
                    dy0, dx0 = max(0, ty0 - y0), max(0, tx0 - x0)
                    ph = min(arr.shape[0] - sy0, h - dy0)
                    pw = min(arr.shape[1] - sx0, w - dx0)
                    if ph <= 0 or pw <= 0:
                        return None
                    canvas[dy0:dy0 + ph, dx0:dx0 + pw] = (
                        arr[sy0:sy0 + ph, sx0:sx0 + pw])
            return canvas

        raw = assemble(getattr(scheduler, "raw_cache", None),
                       lambda tx, ty: controller._make_raw_key(tx, ty, level))
        if raw is not None:
            out["original_raw"] = raw.astype(np.float32, copy=False)
        method = getattr(controller, "method", None)
        if method in ("tophat", "cucim"):
            radius, sigma = self._effective_correction_params(channel)
            base = radius if method == "tophat" else sigma
            if tuple(int(v) for v in getattr(controller, "params", ())) == (base,):
                arr = assemble(
                    getattr(scheduler, "corrected_cache", None),
                    lambda tx, ty: controller._make_correction_key(
                        tx, ty, level))
                if arr is not None:
                    out[f"{method}_raw"] = arr
        return out


    # ── the Tissue Preview's pixels ──────────────────────────────────────
    #
    # The thumbnail used to be DAPI, always, whatever the page was working
    # on -- a picture of where the tissue is, in a workspace whose whole
    # question is what ONE channel looks like. It now shows that channel,
    # through the same display mapping and the same colour the full image
    # and the compare panels draw it with, so the three views of a channel
    # cannot disagree about its brightness or its colour.
    #
    # The pixels are the whole-slide low-resolution array the page already
    # holds (`_slide_lowres_array`, ~923x555 on the real slide, one read per
    # channel per dataset, shared with the display seed and the Intensity
    # histogram). No new read, ever.

    def _lowres_tinted(self, arr, ch, nucleus=False):
        """`arr` through `ch`'s display mapping and colour, as uint8 RGB.

        A thin delegate now: the arithmetic is `core.tissue_compose`, so the
        Block01 compose thread runs the same table this page would have, and
        a reader comparing the thumbnail against the full image has one
        formula to check rather than two. Kept as a method because it is the
        page's own answer to "what does this channel look like", which the
        compare and full-image paths still ask for directly.
        """
        return tissue_compose.lowres_tinted(
            arr, self.display_window(ch, nucleus=nucleus),
            self._channel_color(ch))

    def _tissue_preview_rgb(self):
        """The Step0 thumbnail image AND the dataset its pixels came from.

        `(rgb, token)`, together, because a bare array cannot say which slide
        it is of -- and signing one with whatever the page happens to be
        showing at install time is how the previous slide's tissue ended up
        drawn on the new slide's rectangle. The token returned here is the
        one the PIXELS were fetched under; if the page has moved on by the
        time they are installed, the panel refuses them.

        Fails closed when the two halves disagree: the marker and the nucleus
        are composited into one picture, so one of them belonging to another
        slide makes the whole picture unusable.

        This is Step0's own picture, composed HERE, synchronously. The
        published frames do not come through it -- they are composed on the
        Block01 worker from `tissue_render_snapshot`, which is the same
        values through the same `core.tissue_compose` function. It stays as
        the direct answer to "what would Step0 draw right now".
        """
        token = self._dataset_token()
        # Not the frame path: the caller wants the picture before this
        # returns, so a window that has not been worked out yet is worked out
        # here rather than deferred to the seed thread.
        snapshot = self.tissue_render_snapshot(computed_only=False)
        if snapshot is None:
            return None, None
        if self._dataset_token() != token or snapshot.get("token") != token:
            # The dataset moved while the pixels were being gathered.
            dataset_trace.note("render.rejected", why="token_moved",
                               channel=self.current_channel, token=token)
            return None, None
        rgb = tissue_compose.compose(snapshot, None)
        if rgb is None:
            return None, None
        dataset_trace.note("render.produced", channel=snapshot.get("channel"),
                           token=token, shape=getattr(rgb, "shape", None),
                           fingerprint=_array_fingerprint(rgb))
        return rgb, token

    def _queue_tissue_preview(self, kind="mapping", channel=""):
        """Say that the picture is out of date. NOT "draw it after 100 ms".

        The old body was `timer.start(100)` on a single-shot timer, restarted
        by every Min/Max/Gamma event -- so a continuous drag pushed the
        deadline forward faster than it could arrive and the thumbnail did
        not move until the hand stopped. That is the behaviour the user
        reported, and it is gone: this submits an INPUT to Block01's frame
        clock, which publishes on a leading edge and then on a fixed ~30 FPS
        slot, latest-only, with the arrays composed on a worker.

        It also no longer assumes the picture is Step0's. The coordinator
        asks whichever step is ACTIVE for the frame, which is why the same
        call is right whether the user is looking at Step0's single channel
        or Step1's overlay.
        """
        return self.display.coordinator.request_frame(
            kind=kind, channel=channel or (self.current_channel or ""))

    def _update_tissue_preview(self):
        """Draw the Tissue Preview NOW, and return the pixels installed.

        The synchronous entry, for the callers that need the picture on the
        panel before they return: a navigator popup built after the page
        already has a channel, and the tests that assert what is on screen.
        Everything that is merely a STATE CHANGE goes through
        `_queue_tissue_preview` instead.

        Still routed through the coordinator, and that is the point: it draws
        the ACTIVE context. A queued Step0 call that arrives after the user
        has reached Step1 renders Step1's overlay or nothing at all -- it can
        no longer put a Step0 single-channel picture on Step1's screen.
        """
        with perf_trace.span("step0.tissue_preview_render") as _sp:
            rgb = self.display.coordinator.render_now()
            _sp.add(drawn=0 if rgb is None else 1,
                    shape="x".join(str(v) for v in getattr(rgb, "shape", ())))
            return rgb

    # ── Step0's render context (what the coordinator asks this page) ───

    def tissue_render_mode(self):
        return tissue_compose.MODE_STEP0

    def tissue_lowres_array(self, channel):
        """`channel`'s whole-slide array if it is RESIDENT. Never reads.

        The Block01 data port. `resident_only` rather than `blocking=False`
        because this is reached from a render callback and from the compose
        snapshot: falling through to `read_region_lowres` there costs
        170-230 ms of the GUI thread per channel, measured.
        """
        return self._slide_lowres_array(channel, blocking=False,
                                        resident_only=True)

    #: What this page can say about one channel's whole-slide array.
    LOWRES_RESIDENT = "resident"        # it is here; use it
    LOWRES_REQUESTED = "requested"      # a viewer owns the read; wait
    LOWRES_UNAVAILABLE = "unavailable"  # nobody here will read it

    def tissue_lowres_status(self, channels):
        """Per channel: `resident`, `requested`, or `unavailable`.

        THE OWNERSHIP ANSWER, and the reason it exists: "the array is still
        missing when I return" is not the same statement as "nobody is
        reading it". Reported as one, Block01 started its own fallback read
        of a channel a viewer had just taken, so the same (dataset, channel)
        was decoded twice -- two threads, two arrays, two arrivals.

        `requested` means a viewer's overview worker owns this read now: it
        is single-flight per (source, channel, level) across every
        controller, and its completion reaches the same arrival entry as
        Block01's own reader. `unavailable` means no viewer took it, and
        only then may another reader start.

        Bounded, in the caller's order: a frame's own channels before
        anything speculative, so a 29- or 57-channel panel never becomes 57
        reads because one weight moved.

        A channel past the cap is `requested` only because it is really
        QUEUED here (`_lowres_queue`) and the queue is drained by every
        arrival. Reporting a capped channel as owned without a queue behind
        it would be the same lie the old "still missing" answer told, from
        the other side: nobody would read it and nobody would say so.
        """
        status = {}
        token = self._dataset_token()
        self._retire_lowres_queue(token)
        queue = self._lowres_queue
        for ch in (channels or []):
            if not ch:
                continue
            if self.tissue_lowres_array(ch) is not None:
                status[ch] = self.LOWRES_RESIDENT
                self._unqueue_lowres(ch)
                continue
            if self._overview_read_pending(ch):
                status[ch] = self.LOWRES_REQUESTED
                continue
            if self._in_flight_lowres_reads() >= \
                    self._TISSUE_LOWRES_MAX_IN_FLIGHT:
                if ch not in queue:
                    queue.append(ch)        # IN ORDER, behind what is running
                status[ch] = self.LOWRES_REQUESTED
                tissue_log.note("lowres.request", channel=ch, owner="view",
                                queued=True, position=queue.index(ch),
                                pending=self._in_flight_lowres_reads())
                continue
            if self._request_overview_async(ch):
                self._unqueue_lowres(ch)
                status[ch] = self.LOWRES_REQUESTED
                tissue_log.note("lowres.request", channel=ch, owner="view",
                                pending=self._in_flight_lowres_reads())
                continue
            # No viewer is open on this slide, so the shared overview store
            # has no reason to read it. It is NOT read here: this is the GUI
            # thread and the read is 170-230 ms, measured. Block01's own read
            # thread owns it from here.
            self._unqueue_lowres(ch)
            status[ch] = self.LOWRES_UNAVAILABLE
            tissue_log.note("lowres.request", channel=ch, owner="fallback")
        return status

    def _unqueue_lowres(self, ch):
        if ch in self._lowres_queue:
            self._lowres_queue.remove(ch)

    def _retire_lowres_queue(self, token=None):
        """Drop everything queued for a slide that is no longer this one.

        A queue entry is a promise that THIS page will read that channel. The
        promise belongs to the slide it was made for: after a switch, A's
        queued channels must not be started -- by B's arrivals or by anything
        else -- and must not be reported as owned.
        """
        token = self._dataset_token() if token is None else token
        if self._lowres_queue_token == token:
            return False
        if self._lowres_queue:
            tissue_log.note("lowres.queue_retired",
                            channels=",".join(self._lowres_queue),
                            was=str(self._lowres_queue_token),
                            now=str(token))
        self._lowres_queue = []
        self._lowres_queue_token = token
        return True

    def _in_flight_lowres_reads(self):
        """How many whole-slide reads the viewers are running right now."""
        count = 0
        for ch in list(self._channel_order):
            if self._overview_read_pending(ch):
                count += 1
        return count

    def _drain_lowres_queue(self):
        """Start what the cap held back. Called by every arrival.

        The queue is what makes `requested` true for a capped channel: an
        arrival frees a slot, and the next channels go in. Without it a
        ten-channel frame would wait for a selection, a weight edit or a step
        change to ask again -- inputs the user has no reason to produce.
        """
        # A DRAIN IS ABOUT THIS SLIDE. An arrival belonging to the slide the
        # user has left must not start anything: the queue is retired first,
        # so A's late completion finds nothing of A's to advance and cannot
        # reach into B's.
        self._retire_lowres_queue()
        queue = self._lowres_queue
        if not queue:
            return 0
        started = 0
        for ch in list(queue):             # in the order they were asked for
            if self.tissue_lowres_array(ch) is not None:
                self._unqueue_lowres(ch)
                continue
            if self._overview_read_pending(ch):
                continue
            if self._in_flight_lowres_reads() >= \
                    self._TISSUE_LOWRES_MAX_IN_FLIGHT:
                break
            self._unqueue_lowres(ch)
            if self._request_overview_async(ch):
                started += 1
                tissue_log.note("lowres.request", channel=ch, owner="view",
                                drained=True)
            else:
                display = getattr(self, "display", None)
                if display is not None:
                    display.ensure_lowres([ch])
        return started

    def ensure_tissue_lowres(self, channels):
        """The channels NOBODY here will read -- and only those.

        What the caller does with the answer is start a reader, so anything
        a viewer has taken must not appear in it.
        """
        status = self.tissue_lowres_status(channels)
        return [ch for ch, value in status.items()
                if value == self.LOWRES_UNAVAILABLE]

    def read_tissue_lowres_blocking(self, channel):
        """Read `channel`'s whole-slide array. CALLED ON A WORKER THREAD.

        Touches nothing of this page's: the loader's own pyramid read and
        numpy, and the array is handed back for the GUI thread to install.
        A method that mutated page state from here would be the bug this
        whole separation exists to avoid.
        """
        loader = getattr(self, "loader", None)
        read = getattr(loader, "read_region_lowres", None)
        shape = getattr(loader, "shape", None)
        if not shape or len(shape) < 2 or int(shape[0]) <= 0:
            return None
        plain = None
        if read is None:
            # A SOURCE WITH NO PYRAMID LEVEL. The whole slide is read at the
            # overview stride through the ordinary read instead -- STILL ON
            # THIS WORKER THREAD. The alternative that used to stand here was
            # a patch read on the GUI thread, which is the freeze this
            # separation exists to remove; a source that can serve neither
            # simply reports nothing and the inspector says so.
            plain = getattr(loader, "read_region", None)
            if plain is None:
                return None
        try:
            ds = (loader.overview_downsample()
                  if hasattr(loader, "overview_downsample") else 32)
            if read is not None:
                out = read(channel, 0, int(shape[0]), 0, int(shape[1]),
                           ds, normalize=False)
            else:
                out = plain(channel, 0, int(shape[0]), 0, int(shape[1]),
                            downsample=ds, normalize=False)
            arr = np.asarray(out, dtype=np.float32)
        except Exception as exc:                            # noqa: BLE001
            print(f"[step0] slide low-res read failed for {channel!r}: {exc}",
                  flush=True)
            return None
        if arr.ndim == 3 and arr.shape[2] == 1:
            arr = arr[:, :, 0]
        return arr if arr.ndim == 2 and arr.size else None

    def tissue_dataset_identity(self):
        """Block01's STABLE identity for the slide this page is showing.

        Resolved from the path, so it is the same value the second time a
        slide is opened -- which is what the display namespaces are keyed by.

        A path whose version cannot be read has no restorable identity (see
        `core.display_identity.resolve_identity`), and this answers with a
        one-bind EPHEMERAL one instead: a source that is not on disk -- a
        synthetic loader, a project being assembled -- still gets display
        state for as long as it is bound, and promises nothing across binds.
        """
        return (display_identity.resolve_identity(self.ome_path)
                or display_identity.ephemeral_identity(self.ome_path))

    def tissue_dataset_token(self):
        """WHICH SLIDE this data service is serving.

        The page's own identity, which is also what its array cache is keyed
        by. A background read is submitted under this and checked against it
        on the way back, so an array read for the previous slide is refused
        rather than filed as this one's -- and so the two do not disagree
        about what "this dataset" is while the shared state is still adopting
        one.
        """
        return self._dataset_token()

    def install_tissue_lowres(self, channel, token, array):  # noqa: D401
        """Adopt an array read on a worker thread. GUI thread only.

        Filed under the dataset it was read for, so the ordinary token check
        in `_slide_lowres_array` still refuses it if the page has moved on.
        """
        if not channel or array is None:
            return False
        cache = getattr(self, "_slide_lowres", None)
        if cache is None:
            cache = self._slide_lowres = {}
        cache[channel] = (token, array)
        dataset_trace.note("lowres.read", channel=channel, token=token,
                           shape=getattr(array, "shape", None),
                           fingerprint=_array_fingerprint(array))
        # A slot came free here too: this is the fallback reader's arrival.
        self._drain_lowres_queue()
        return True

    def _request_overview_async(self, ch):
        """Ask a viewer to read `ch`'s whole-slide overview in the background.

        True only when somebody REALLY took it. `prepare_overview_async`
        returns quietly when the controller cannot serve the request -- a
        torn-down view, no source bound, a level it does not have -- so
        "the call did not raise" was never the same statement as "a read is
        running", and `requested` was being reported for channels nobody was
        reading. Every controller is tried, and each answer is verified
        against the store's own pending flag; a request nobody accepted is
        reported as such so the fallback reader takes it.

        Single-flight per (source, channel, level) across every controller
        sharing the store, so a channel three views want is read once and
        all of them are woken by `_on_channel_overview_ready`.
        """
        for controller in self._overview_hosts():
            request = getattr(controller, "prepare_overview_async", None)
            if request is None:
                continue
            try:
                answer = request(ch)
            except Exception as exc:                        # noqa: BLE001
                print(f"[step0] tissue low-res request failed for "
                      f"{ch!r}: {exc}", flush=True)
                continue
            if answer is False:
                tissue_log.note("lowres.rejected", channel=ch, owner="view",
                                reason="declined")
                continue
            # VERIFIED, not assumed: either this controller now reports the
            # read as pending, or the array is already there. Anything else
            # is a request nobody took.
            taken = False
            try:
                taken = bool(controller.overview_read_pending(ch))
            except Exception:                               # noqa: BLE001
                taken = False
            if not taken and answer is True:
                taken = True                # an explicit yes is an answer
            if not taken and self._resident_overview_record(ch) is not None:
                taken = True
            if taken:
                return True
            tissue_log.note("lowres.rejected", channel=ch, owner="view",
                            reason="not_pending")
        return False

    # At most this many whole-slide reads asked for at once. The arrays are
    # ~2 MB each at the overview level and the reads are the viewers', so the
    # cap is about not queueing a whole panel behind one weight change rather
    # than about memory: the frame draws what has arrived and the rest lands
    # as it comes.
    _TISSUE_LOWRES_MAX_IN_FLIGHT = 4

    def tissue_render_snapshot(self, computed_only=True):
        """Everything Step0's frame needs, as values a worker may hold.

        `computed_only=True` is the FRAME path: a channel whose display
        window has not been worked out yet is named as loading and its seed
        goes to the seed thread, because this callback may not do pixel work.
        `False` is the synchronous "what would this page draw right now"
        answer -- `_tissue_preview_rgb` and the tests that ask it -- where
        the numbers are wanted before the call returns.

        The single channel the page is showing, plus DAPI when its layer is
        on -- the same two the old GUI-thread renderer composited, under the
        same mapping and the same colour, now read from Block01's shared
        state rather than from this page's private dictionaries.

        Returns None when there is nothing drawable yet: no channel, or its
        array not resident. The missing arrays are requested in the
        background; their arrival is an input like any other.
        """
        ch = self.current_channel
        if not ch:
            tissue_log.note("snapshot.none", reason="no_current_channel")
            return None
        # The token travels WITH THE PIXELS to the overview panels, which the
        # page bound under this same key. Block01's `DatasetIdentity` is a
        # different question -- which namespace the display answers live in --
        # and is not what a frame is stamped with.
        token = self._dataset_token()
        nuc = self.nucleus_channel
        # THE DISPLAY ANSWER ONLY -- the row's checkbox. Step1's fusion
        # weight is NOT applied here (user ruling, 2026-10-27): Step0 is
        # where each channel's correction is judged, so its Tissue Preview
        # shows the selected marker as it is, like the full image and the
        # compare panels. A weight answers a Step1 question; drawing it here
        # made every marker of a project whose weights were placeholder
        # zeros invisible until Step1 had been opened.
        marker_visible = self._channel_display_visible(ch)
        wanted = [ch]
        if nuc and nuc != ch and self._nucleus_layer_visible():
            wanted.append(nuc)
        arrays, loading = {}, []
        for name in wanted:
            arr = self.tissue_lowres_array(name)
            if arr is None and not computed_only:
                # THE EXPLICIT SYNCHRONOUS ANSWER, and the only place a read
                # may still happen on the calling thread: the caller has said
                # it wants the picture before this returns
                # (`_tissue_preview_rgb`, and the tests that ask what the page
                # would draw). The FRAME path never reaches this -- it is
                # `computed_only=True`, resident-only, and a missing array
                # goes to the read thread.
                arr = self._slide_lowres_array(name, blocking=True)
            if arr is None:
                loading.append(name)
            else:
                arrays[name] = arr
        if loading:
            # Through Block01's data service, not this page's own method:
            # the service asks the viewers first and falls back to its OWN
            # read thread when no viewer is open on this slide. Calling the
            # page method directly skipped that fallback, so a page with no
            # viewer waited for a read nobody would ever start.
            loading = list(self.display.ensure_lowres(loading))
            for name in wanted:
                if name not in arrays:
                    arr = self.tissue_lowres_array(name)
                    if arr is not None:
                        arrays[name] = arr
        # COMPUTED WINDOWS ONLY on this path: a channel without one is named
        # as loading and its seed is worked out on the seed thread. Doing it
        # here would put a whole-slide percentile inside the callback whose
        # whole job is to hand values over and return.
        mappings = {}
        for name in list(arrays):
            window = self.display_window(name, nucleus=(name == nuc),
                                         computed_only=computed_only)
            if window is None:
                self.display.request_mapping_seed(name,
                                                  nucleus=(name == nuc))
                loading.append(name)
                arrays.pop(name, None)
            else:
                mappings[name] = window
        if ch not in arrays:
            # The marker itself is the picture; DAPI alone is not a frame.
            tissue_log.note(
                "snapshot.none",
                reason=("mapping_missing" if self.tissue_lowres_array(ch)
                        is not None else "pixels_missing"),
                channel=ch, visible=marker_visible,
                loading=",".join(sorted(set(loading))) or None)
            return None
        if not marker_visible:
            tissue_log.note("snapshot.ready", channel=ch, marker_visible=False)
        # The two arrays may come off different pyramid levels (a reader
        # that answered before the viewer existed reads a coarser one); the
        # compose fits DAPI to the marker's grid rather than dropping it.
        nucleus_layer = nuc if (nuc in arrays and nuc != ch) else ""
        return {
            "mode": tissue_compose.MODE_STEP0,
            "token": token,
            "channel": ch,
            "marker_visible": marker_visible,
            "nucleus_layer": nucleus_layer,
            "arrays": arrays,
            "mappings": mappings,
            "colors": {name: self._channel_color(name) for name in arrays},
            "loading": tuple(sorted(set(loading))),
        }

    def _register_block01_display(self):
        """Hand Block01's display layer the four things this page provides.

        A page PROVIDES: the palette default, the display window, the whole-
        slide arrays and the two shared windows. It DECIDES nothing about
        what the Tissue Preview shows -- that is the coordinator's, from
        whichever context is active. Registration is idempotent and does not
        activate: a page that is built but never navigated to draws nothing.
        """
        display = self.display
        display.state.set_default_source(self._default_channel_color_hex)
        # The display WINDOWS live in the shared state; this page supplies the
        # two things a store cannot: a first window computed from pixels, and
        # durability into the remap params the handoff hashes. It is not asked
        # what the current answer IS -- that used to be a lambda closed over
        # `_display_mapping_for`, which made every step's Min/Max/Gamma a call
        # into a live, current Step0 page.
        display.state.set_window_ports(seed=self, persist=self)
        display.set_navigator_content(self)
        display.set_intensity_content(self)
        display.set_lowres_source(self)
        display.coordinator.register_context(_CTX_STEP0, self)
        display.coordinator.attach_navigator(self._registered_roi_overviews)

        # A colour settled anywhere -- Step1's row, a restored session, this
        # page's own swatch -- is this page's colour too. Mirrored silently:
        # the shared state has already decided, so re-emitting from here
        # would be a second opinion, not a confirmation.
        # ONE ANSWER, EVERY VIEW: a channel shown or hidden anywhere -- this
        # page's row, the layer switches, Step1's panel, a restored session --
        # moves the rows, the switches, the panels and the thumbnail here.
        display.state.visibility_changed.connect(
            self._on_shared_visibility_changed)
        display.state.color_changed.connect(self._on_shared_color_changed)
        # ...and the same for the display windows: a Min/Max/Gamma settled
        # anywhere -- this page, the Intensity window, a step downstream --
        # redraws this page's compare panels and full image once.
        display.state.mapping_changed.connect(
            self._on_display_mapping_changed)
        if self._owns_display_services:
            # A page standing on its own IS its Block01: nothing else will
            # make it the active context, and a Tissue Preview that renders
            # nothing would make every page-level test a test of silence.
            display.coordinator.set_active_context(_CTX_STEP0, request=False)

    def release_block01_display(self):
        """Hand Block01 back every port this page registered.

        Called when the page is being torn down. The two shared windows and
        the shared state are NOT this page's and are untouched; what goes is
        the page's role as a supplier of content and pixels, so nothing calls
        into it after it is gone. Anything that needed it then fails closed --
        a frame with no arrays is a Loading frame.
        """
        display = getattr(self, "display", None)
        if display is None:
            return
        try:
            display.state.color_changed.disconnect(self._on_shared_color_changed)
            display.state.mapping_changed.disconnect(
                self._on_display_mapping_changed)
        except (TypeError, RuntimeError):
            pass
        display.coordinator.unregister_context(_CTX_STEP0)
        # THE PUBLIC DOCK IS NOT THIS PAGE'S, but its Step0 accessory was:
        # the correction providers and the correction signal go back now, so
        # nothing asks a page that is going away what a channel's correction
        # answer is, and nothing keeps it alive to be asked.
        adapter = getattr(self, "_dock_adapter", None)
        if adapter is not None:
            adapter.detach()
        # The one public dock is mounted INSIDE this page's Channels box, so
        # it has to leave before the page does or Qt would delete the shared
        # panel along with its host.
        dock = getattr(display, "channel_dock", lambda: None)()
        if dock is not None and self.isAncestorOf(dock):
            dock.unmount()
        try:
            display.state.selection_changed.disconnect(
                self._on_channel_selected_by_id)
            display.state.color_changed.disconnect(self._on_model_color_changed)
        except (TypeError, RuntimeError):
            pass
        display.release_ports(self)

    def _on_shared_color_changed(self, channel, hexc):
        """Block01 settled a colour: this page's views take it.

        Mirror-only. The store is already the answer -- `_channel_color`
        reads it -- so nothing here may write back; what this does is repaint
        the widgets that hold a copy of the colour, which is the SAME fan-out
        a pick made on this page performs. One path, wherever the pick was
        made, so Step0 cannot end up with a different number of refreshes
        than Step1 for the same act.
        """
        if not channel:
            return
        if _color_hex(self._channel_colors.get(channel)) != hexc:
            # Only when the precise float this page holds is a DIFFERENT
            # colour: a pick made here has already recorded the exact value
            # the user chose, and overwriting it with the 8-bit round trip
            # would lose it for no reason.
            self._channel_colors[channel] = _channel_hex_to_rgb01(hexc)
        if channel == self.nucleus_channel:
            self._nuc_color = self._channel_color(channel)
        self._fanout_channel_color(channel)

    # ── display mapping: one per channel, shared by every view ─────────

    # The unified display windows and their full per-channel records.

    def _records(self, table=STEP0_TABLE):
        """The current slide's full remap records of `table` (live)."""
        state = getattr(getattr(self, "display", None), "state", None)
        records = None if state is None else state.window_records(table)
        return (records if records is not None
                else display_identity.empty_window_record())

    def _file_seed(self, ch, lo, hi):
        """File an automatic window in every table's records that has none.

        Silent, like the workbench write it replaces. A table whose state
        already holds a window for the channel records THAT number, so the
        two halves of a table cannot disagree.
        """
        state = getattr(getattr(self, "display", None), "state", None)
        if state is None:
            return
        held = state.mapping(ch)
        if held is not None:
            if window_tables.put_seed(self._records(), ch, *held):
                self._sync_editor(SHARED_TABLE, ch)
        else:
            state.fill_seed(ch, lo, hi, 1.0)

    def _sync_editor(self, table, channel):
        """Show `table`'s record of `channel` in the Intensity window, when
        that is the table it edits. Silent: loading the controls emits no
        `params_changed`."""
        wb = getattr(self, "_cond_workbench", None)
        params = getattr(wb, "_params", None) if wb is not None else None
        if params is None or channel not in params:
            return
        records = self._records(table)
        p = window_tables.get(records, channel)
        if p is None:
            return
        params[channel] = dict(p)
        wb.note_params_seeded(channel)
        wb._user_adjusted[channel] = window_tables.is_user(records, channel)
        if wb.active_channel() == channel:
            wb._load_params_into_controls(channel)
            wb._refresh_preview()

    def _restore_editor_windows(self, seed_missing=True):
        """Make the Intensity window edit `table`.

        Every channel the editor holds is loaded from the table's records. A
        channel the table has no real window for gets the canonical seed when
        the editor already holds its pixels -- a lazy load would not come
        again for it -- else the provisional placeholder, which is never
        written into a record; its first load seeds it (`_on_editor_pixels`).
        Nothing is read here: a step switch must not start whole-slide reads
        for every channel of the panel.
        """
        table = SHARED_TABLE
        wb = getattr(self, "_cond_workbench", None)
        if wb is None or not wb.has_channel_data():
            return
        records = self._records(table)
        windows = {}
        for ch in list(wb._params):
            p = window_tables.get(records, ch)
            if (seed_missing and p is None and
                    (wb._raw.get(ch) is not None or
                     (self.intensity_roi_key() != "full_wsi" and
                      self._slide_lowres_array(ch, blocking=False, resident_only=True) is not None))):
                held = self.display.state.mapping(ch)
                if held is not None:
                    window_tables.put_seed(records, ch, *held)
                    p = window_tables.get(records, ch)
                else:
                    lo, hi, real = self._seed_display_mapping(ch, strict=True,
                                                              fetch=False)
                    if real:
                        window_tables.put_seed(records, ch, lo, hi, 1.0)
                        p = window_tables.get(records, ch)
            if p is None:
                if wb.channel_params_seeded(ch) or wb._user_adjusted.get(ch):
                    # An unrecorded workbench value is only provisional.
                    wb._params[ch] = window_tables.window_params(0.0, 1.0)
                    wb._seeded.discard(ch)
                    wb._user_adjusted[ch] = False
                continue
            wb._params[ch] = dict(p)
            window = window_tables.window_of(p)
            if self.display.state.mapping(ch) is None:
                windows[(ch, False)] = window
            if ch == self.nucleus_channel and self.display.state.mapping(ch, nucleus=True) is None:
                windows[(ch, True)] = window
            wb.note_params_seeded(ch)
            wb._user_adjusted[ch] = window_tables.is_user(records, ch)
        if windows:
            self.display.state.adopt_mappings(windows, origin="seed", persist=False)
        active = wb.active_channel()
        if active in wb._params:
            wb._load_params_into_controls(active)
            wb._refresh_preview()

    def _on_editor_pixels(self, name):
        """A channel's pixels reached the Intensity window.

        The editor may have seeded its own copy (its `_seed_range` widens a
        window to at least 1.0); the CANONICAL seed is this page's, so it is
        filed in every table that has none and the editor is put back on its
        table's record.
        """
        if not name:
            return
        if window_tables.get(self._records(SHARED_TABLE), name) is None:
            held = self.display.state.mapping(name)
            if held is not None:
                self._file_seed(name, *held[:2])
                return
            lo, hi, real = self._seed_display_mapping(name, strict=True)
            if not real:
                return
            self._file_seed(name, lo, hi)
            return
        self._sync_editor(SHARED_TABLE, name)

    def _install_windows(self, table, params_by_channel, user, replace=False):
        """Put a set of saved remap dicts into `table`: its records (`user`
        is a bool or the set of typed channels) and its windows, as one
        transaction. DAPI's record is its nucleus window too.

        `replace=True` makes the table hold exactly these: a workspace is a
        boundary, and another workspace's windows and typed flags on the
        same slide must not survive into this one."""
        state = getattr(getattr(self, "display", None), "state", None)
        records = self._records(table)
        if replace:
            records["params"].clear()
            records["user_adjusted"].clear()
        windows = {}
        for ch, entry in (params_by_channel or {}).items():
            if not ch or not isinstance(entry, dict):
                continue
            typed_here = (str(ch) in user) if isinstance(user, (set, frozenset, list, tuple)) else bool(user)
            if not typed_here and self._is_stored_placeholder(entry):
                continue                      # a 0..1 placeholder is not a window: left to the seed
            ch = str(ch)
            base = window_tables.get(records, ch)
            merged = dict(base) if base else default_channel_remap_params()
            merged.update({k: entry[k] for k in self._INTENSITY_KEYS if k in entry})
            typed = (ch in user) if isinstance(user, (set, frozenset, list, tuple)) \
                else bool(user)
            try:
                merged = normalize_channel_remap_params(merged)
                window = window_tables.window_of(merged)
                if not all(math.isfinite(x) for x in window) or window[1] <= window[0] or window[2] <= 0:
                    continue
            except (TypeError, ValueError, KeyError):
                continue
            window_tables.put(records, ch, merged, user=typed)
            windows[(ch, False)] = window
            if ch == self.nucleus_channel:
                windows[(ch, True)] = window
            if not replace:
                self._sync_editor(table, ch)
        if state is not None and replace:
            state.replace_mappings(windows, origin="restore", table=table)
            self._restore_editor_windows(seed_missing=False)
        elif windows and state is not None:
            state.adopt_mappings(windows, origin="restore", persist=False,
                                 table=table)
        return windows

    def _workbench_params(self, ch):
        """The Channel Remap workbench's params dict for `ch`, or None when
        the workbench does not (yet) know that channel."""
        wb = getattr(self, "_cond_workbench", None)
        params = getattr(wb, "_params", None) if wb is not None else None
        if params is None or ch not in params:
            return None
        return params[ch]

    def seed_display_window(self, channel, nucleus=False):
        """The display-window SEED port: a first window, from pixels.

        Block01's shared state owns the answer; this is only consulted when a
        table has none for a channel, and the state then files the result in
        EVERY table that has none (never over an answer). The computation is
        a QuPath-style percentile over the whole slide's tissue at the
        overview level, and it belongs here because the pixels do.

        PURE: pixels only, never a number somebody typed into either table --
        what a table already holds is the state's to keep. RETURNS NONE WHEN
        THERE IS NO REAL ANSWER: the 0..1 placeholder a channel carries
        before its pixels arrive is not a window, and published over
        8/16-bit data it saturates every pixel.
        """
        if not channel:
            return None
        lo, hi, real = self._seed_display_mapping(channel, nucleus=nucleus,
                                                  strict=True)
        return (float(lo), float(hi), 1.0) if real else None

    def write_display_window(self, channel, lo, hi, gamma, nucleus=False,
                             table=SHARED_TABLE, origin=""):
        """The display-window PERSISTENCE port: a table's window moved.

        The records ARE what a Save writes and Step1 fuses with, so they
        follow the state rather than competing with it. Silent: the fan-out
        belongs to the state's own signal. A role window (DAPI as the nucleus
        overlay) is the state's alone -- the records are per channel, and a
        role seed must not replace the channel's record. An automatic seed
        fills only a record that does not exist and never marks it typed.
        """
        if not channel or nucleus:
            return
        records = self._records(table)
        if origin == "seed":
            if window_tables.put_seed(records, channel, lo, hi, gamma):
                self._sync_editor(table, channel)
            return
        window_tables.put(records, channel, window_tables.window_params(
            lo, hi, gamma, base=window_tables.get(records, channel)),
            user=True)
        self._sync_editor(table, channel)

    def display_window(self, ch, nucleus=False, computed_only=False):
        """`(min, max, gamma)` for `ch` -- STEP0's answer.

        THE read, for this page and for everything it hands numbers to: the
        full image, the compare panels, the Tissue Preview's Step0 frame and
        the Intensity window while Step0 is shown all read Step0's own table
        (user ruling 2026-10-27), so they cannot disagree with each other and
        nothing Step1 does moves them.

        `computed_only=True` is for the FRAME path, and the distinction is
        the whole of P1-3: working out a first window is a percentile over a
        whole-slide array, and a snapshot callback may not do pixel work.
        There it returns None and the caller names the channel as loading and
        asks for the seed in the background. Everywhere else -- a compare
        panel that is about to draw, the full image, the Intensity window
        opening on a channel -- the numbers are wanted NOW and the seed is
        taken here.
        """
        state = self.display.state
        if computed_only:
            return state.mapping(ch, nucleus=nucleus, table=STEP0_TABLE)
        window = state.mapping_or_seed(ch, nucleus=nucleus, table=STEP0_TABLE)
        if window is not None:
            return window
        # PROVISIONAL, and only here. The shared state refused to store this
        # because the channel's pixels have not arrived and 0..1 is not a
        # window; the readers that draw right now still need three numbers,
        # and `_display_mapping_is_real` is what tells them not to PUBLISH
        # these. The read thread's array turns them into a real window.
        return self._display_mapping_for(ch, nucleus=nucleus)

    def _display_mapping_for(self, ch, payload=None, nucleus=False,
                             table=STEP0_TABLE):
        """`(min, max, gamma)` for `ch` from `table`'s RECORDS.

        A channel the table holds a real window for answers that. One it
        does not is seeded HERE from the whole slide's tissue
        (`_seed_display_mapping`) and the seed is filed in every table that
        has none -- silently, as the workbench params used to be -- so the
        sliders and every view open on the same numbers. Without pixels the
        answer is the provisional 0..1, which is never stored: it saturates
        an 8/16-bit channel, and `_display_mapping_is_real` keeps it from
        being published.
        """
        if not ch:
            return (0.0, 1.0, 1.0)
        p = window_tables.get(self._records(table), ch)
        if p is not None:
            return window_tables.window_of(p)
        lo, hi, real = self._seed_display_mapping(
            ch, payload=payload, nucleus=nucleus, strict=True)
        if real and not nucleus:
            self._file_seed(ch, lo, hi)
            p = window_tables.get(self._records(table), ch)
            if p is not None:
                return window_tables.window_of(p)
        return (float(lo), float(hi), 1.0)

    def _seed_display_mapping(self, ch, payload=None, nucleus=False,
                              strict=False, fetch=True):
        """QuPath-style automatic window over the whole slide's tissue
        pixels (the viewer's overview level, zeros excluded) -- the same
        rule and level the full image seeds with. Falls back to the
        payload's raw pixels when the loader cannot read a pyramid.

        `strict=True` returns `(lo, hi, real)`, where `real` is False when
        there were no pixels anywhere and `(0.0, 1.0)` is a placeholder
        rather than a window. Callers that write the result into the single
        source of truth MUST use it: 0..1 saturates an 8/16-bit channel.

        `fetch=False` does not even ASK for the slide's array when it is not
        resident -- for a caller that walks every channel at once.
        """
        # RESIDENT ONLY. This runs on the GUI thread, and a whole-slide read
        # here costs 170-230 ms, measured -- which is what made a run of
        # channel switches feel like a freeze. It used to read when nobody
        # else was; it no longer does. A channel whose array has not arrived
        # yields the provisional answer below (which is deliberately NOT
        # cached), Block01's read thread fetches it, and its own seed thread
        # works the window out and writes it to the shared state.
        arr = self._slide_lowres_array(ch, blocking=False, resident_only=True)
        if arr is None:
            if fetch:
                self.display.ensure_lowres([ch])
            payload = payload if payload is not None else self._last_payload
            if payload is not None and self.intensity_roi_key() == "full_wsi":
                arr = self._payload_array(
                    payload, "nucleus" if nucleus else "original")
        if arr is None and self.intensity_roi_key() == "full_wsi":
            # The Intensity window's own pixels -- the whole slide's overview
            # read, already in memory. Same rule over the same picture, so a
            # channel the window has loaded is never left provisional.
            wb = getattr(self, "_cond_workbench", None)
            arr = (getattr(wb, "_raw", None) or {}).get(ch) if wb is not None else None
        if arr is not None and np.asarray(arr).size:
            lo, hi = seed_display_range(arr)
            return (lo, hi, True) if strict else (lo, hi)
        return (0.0, 1.0, False) if strict else (0.0, 1.0)

    @staticmethod
    def _payload_array(payload, key):
        """The RAW array for `key` ("original" / "tophat" / "cucim" /
        "nucleus"): `<key>_raw` from a Process/Apply result, else the legacy
        normalised `<key>_disp` (older payloads and test fixtures), else
        None.

        Nothing draws from a payload any more -- the compare panels are tile
        viewers and the full image always was. What still reads one is the
        DISPLAY SEED: `_last_payload` is set by the Process, cache and
        preview callbacks, and `_display_mapping_for` falls back to it when
        the slide's low-resolution array cannot be read.
        """
        arr = payload.get(f"{key}_raw")
        if arr is None:
            arr = payload.get(f"{key}_disp")
        return None if arr is None else np.asarray(arr)

    def set_display_mapping(self, ch, lo, hi, gamma=None):
        """Public: set a channel's display mapping. Every view follows.

        The WRITE goes to Block01's shared display state, which is what every
        step reads; the state then tells the persistence port below, so the
        remap params the handoff hashes follow. Which means a Min/Max moved
        here and a Min/Max moved from Step2 are the same act and reach the
        same places -- rather than one of them writing a store the other does
        not read.
        """
        if not ch:
            return
        cur = self.display_window(ch)
        gamma = cur[2] if gamma is None else gamma
        old = window_tables.get(self._records(SHARED_TABLE), ch)
        self.write_display_window(ch, lo, hi, gamma, origin="step0")
        windows = {(ch, False): (lo, hi, gamma)}
        if ch == self.nucleus_channel:
            windows[(ch, True)] = (lo, hi, gamma)
        if not self.display.state.adopt_mappings(windows, origin="step0", persist=False):
            # The numbers did not move. A view rebuilt since the last write
            # still needs them, so the fan-out runs; the state stays quiet.
            if old != window_tables.get(self._records(SHARED_TABLE), ch):
                self.display.state.note_mapping_changed(ch, table=SHARED_TABLE)
            else:
                self._on_display_mapping_changed(ch)

    def _adopt_workbench_window(self, cid):
        """The Intensity window's controls moved: the table it is editing
        takes them -- its records (the full remap dict, now typed) and its
        windows in the shared state.

        `persist=False` because the shared records already hold these numbers.
        """
        if not cid:
            return
        params = self._workbench_params(cid)
        if params is None:
            self._on_display_mapping_changed(cid)
            return
        table = SHARED_TABLE
        old = window_tables.get(self._records(table), cid)
        window_tables.put(self._records(table), cid, params, user=True)
        lo, hi, gamma = window_tables.window_of(params)
        state = self.display.state
        windows = {(cid, False): (lo, hi, gamma)}
        if cid == self.nucleus_channel:
            # The params are per channel, not per role: a number typed for
            # DAPI is DAPI's window as the nucleus overlay too, and leaving
            # the nucleus role on its older automatic seed is how the
            # Intensity window and the overlay came to disagree.
            windows[(cid, True)] = (lo, hi, gamma)
        changed = state.adopt_mappings(windows, origin="workbench", persist=False)
        if not changed and old != window_tables.get(self._records(table), cid):
            state.note_mapping_changed(cid, table=table)
        elif not changed:
            self._refresh_channel_state(cid)

    def _on_display_mapping_changed(self, cid):
        """A channel's mapping changed: the compare panels redraw (a levels
        and table swap), the full image and its overlay get the numbers.

        This page's fan-out over its OWN views. Reached from the shared
        state's `mapping_changed`, so a window moved from any step redraws
        Step0's compare panels and full image exactly once.
        """
        _sp = perf_trace.span("step0.mapping_fanout", channel=cid)
        with _sp:
            # Announced first, so a listener that caches remapped pixels drops
            # the stale ones before anything else redraws from them.
            with perf_trace.span("step0.mapping_emit", channel=cid):
                self.display_mapping_changed.emit(cid)
            self._refresh_channel_state(cid)
            if self._owe_own_redraw(cid):
                return
            if cid in (self.current_channel, self.nucleus_channel):
                with perf_trace.span("step0.compare_setters", channel=cid):
                    self._refresh_preview_display(keep_zoom=True)
                # The Tissue Preview follows these numbers too, and it is
                # NOT asked here: `note_mapping_changed` above told the shared
                # display state, and a change to that state IS a frame request
                # on Block01's clock. Which is what makes the guarantee global
                # -- every step's Min/Max/Gamma arrives the same way, and no
                # step can be the one that forgot to ask.
            explore_tab = getattr(self, "_explore_tab", None)
            stack = explore_tab.stack if explore_tab is not None else None
            if stack is None:
                return
            with perf_trace.span("step0.full_image_setters", channel=cid):
                if cid == self.current_channel:
                    set_marker = getattr(stack.controller,
                                         "set_display_mapping", None)
                    if set_marker is not None:
                        lo, hi, gamma = self.display_window(cid)
                        set_marker(lo, hi, gamma, channel=cid)
                if cid == self.nucleus_channel:
                    set_nuc = getattr(getattr(stack, "overlay", None),
                                      "set_display_mapping", None)
                    if set_nuc is not None:
                        lo, hi, gamma = self.display_window(
                            cid, nucleus=True)
                        set_nuc(lo, hi, gamma)

    def _on_display_auto(self, prefix):
        """Re-seed a role's mapping from the SLIDE (not the patch). `prefix`
        is "marker" / "nucleus" (the legacy "nuc" spelling still works). The
        inspector's own Auto button is the patch-based one."""
        nuc = prefix in ("nuc", "nucleus")
        ch = self.nucleus_channel if nuc else self.current_channel
        if not ch:
            return
        lo, hi = self._seed_display_mapping(ch, nucleus=nuc)
        self.set_display_mapping(ch, lo, hi, 1.0)

    @staticmethod
    def _payload_shape(payload):
        """(h, w) of the pixels a preview payload would put on screen, from
        whichever result it carries, or None for an empty payload."""
        for key in ("original_disp", "tophat_disp", "cucim_disp"):
            arr = (payload or {}).get(key)
            if arr is not None:
                return tuple(int(v) for v in arr.shape[:2])
        return None

    def _recompute_keeps_zoom(self, shown, incoming):
        """Whether a freshly computed payload should keep the panels' zoom.

        A result that REPLACES what is on screen -- the same patch, so the
        same pixel grid, computed again with a changed parameter -- must not
        move the camera: the user zoomed in to judge exactly that spot, and
        pressing Enter on a radius used to throw the zoom away and show the
        whole patch again. A result for a different-sized patch, or the
        first result when nothing is shown, gets the auto-range as before,
        because the previous view rectangle means nothing on a new grid.
        """
        shown_shape = self._payload_shape(shown)
        return (shown_shape is not None
                and shown_shape == self._payload_shape(incoming))

    def _resolve_channel_params(self, ch):
        """Return this channel's effective parameters.

        Each missing per-channel key inherits the live Method Parameters value.
        Radius and sigma are independent: tuning one locally does not freeze the
        other, and a local override never writes back into the global controls.
        """
        return resolve_effective_correction_params(
            {
                "tophat_radius": self._tophat_slider.value(),
                "cucim_sigma": self._cucim_slider.value(),
            },
            self._channel_params,
            ch,
        )

    def _patch_signature(self):
        """The patch list as a hashable, order-independent key."""
        return tuple(sorted(tuple(int(v) for v in p) for p in self.patches))

    def _channel_signature(self, ch, method, params=None):
        """The parameters the requested method actually depends on.

        The tuple shape stays ``(method, radius, sigma, patches)``, but an
        irrelevant parameter is ``None``.  A sigma edit therefore cannot make
        a valid TopHat result stale, and a radius edit cannot invalidate cuCIM.
        Dataset-bound inputs are still covered by the wholesale reset.
        """
        tr, cs = params if params is not None else self._resolve_channel_params(ch)
        method = str(method)
        return (
            method,
            int(tr) if method in ("tophat", "both") else None,
            int(cs) if method in ("cucim", "both") else None,
            self._patch_signature(),
        )

    @staticmethod
    def _merge_channel_signatures(have, incoming):
        """Combine independently completed TopHat/cuCIM evidence."""
        if have is None or have[3] != incoming[3]:
            return incoming
        tr = incoming[1] if incoming[1] is not None else have[1]
        cs = incoming[2] if incoming[2] is not None else have[2]
        if tr is not None and cs is not None:
            method = "both"
        elif tr is not None:
            method = "tophat"
        elif cs is not None:
            method = "cucim"
        else:
            method = incoming[0]
        return (method, tr, cs, incoming[3])

    def _channel_is_up_to_date(self, ch, sig):
        """True when the cache really holds THIS channel's result for THIS sig.

        Evidence, not a flag: the recorded signature must match, the channel
        must be marked done, and every current patch must have a payload."""
        have = self._computed_signatures.get(ch)
        if have is None:
            return False
        if have[3] != sig[3]:
            return False
        # Every non-None field in the request must be present with that value.
        # Extra evidence in `have` (for the other method) is harmless.
        if sig[1] is not None and have[1] != sig[1]:
            return False
        if sig[2] is not None and have[2] != sig[2]:
            return False
        if ch not in self._computed_channels:
            return False
        return all((ch, p_idx) in self._preview_cache
                   for p_idx in range(len(self.patches)))

    def _record_channel_signature(self, ch):
        """Merge a fully completed method into the channel's evidence."""
        sig = self._pending_signatures.get(ch)
        if sig is not None:
            self._computed_signatures[ch] = self._merge_channel_signatures(
                self._computed_signatures.get(ch), sig)

    def _invalidate_channel_signature(self, ch):
        self._computed_signatures.pop(ch, None)
        self._pending_signatures.pop(ch, None)

    # ── per-row compute state (the glyph beside each checkbox) ──────────
    #
    # DERIVED, never stored: the answer comes from the same evidence the
    # incremental Process consults (`_computed_signatures` +
    # `_computed_channels` + `_preview_cache`), so the glyph and the run
    # cannot disagree about which channels are up to date. A second flag
    # would be a second answer, and it is exactly the kind of flag that
    # drifts -- the reason `_channel_is_up_to_date` takes evidence rather
    # than `_params_dirty` in the first place.

    # ── the TWO questions, asked separately ─────────────────────────────
    #
    # `_channel_row_method` used to answer both at once, and that is the bug
    # this replaces: one function cannot say what a channel is PREVIEWED with
    # and what Save PUBLISHES for it, because those are different answers --
    # a user comparing TopHat against cuCIM has not decided anything yet, and
    # a user who decided TopHat may still want to look at the raw channel.
    #
    # `_channel_methods` and `_channel_decisions` are independent stores: no
    # sync, no derivation, no fallback from one to the other.

    def _channel_preview_method(self, ch):
        """What `ch` is PREVIEWED / computed with right now.

        One of `both` / `original` / `tophat` / `cucim`. A channel the user
        has not set individually previews with the bulk Method box's current
        value, which starts at `both`.

        Written by: the row's Method combo, the bulk Method box. Read by: the
        compute entries, the preview source provider, the compute-state
        glyph. NEVER read by Save, by `_build_config` or by the handoff.
        """
        m = self._channel_methods.get(ch)
        if m is None:
            m = self._preview_method_default
        return str(m or "both").strip().lower()

    def _channel_final_decision(self, ch):
        """What Save PUBLISHES for `ch`.

        One of `original` / `tophat` / `cucim` -- never `both`, which names a
        computation rather than an answer. A channel nobody has decided on is
        `original`: the raw pixels, which is what Save writes for it.

        Written by: the Per-Channel Decision panel's Apply, and nothing else.
        Read by: `_build_config`, the raw-save list, the correction config
        writer, the handoff. NEVER moved by a preview method.
        """
        return str(self._channel_decisions.get(ch) or "original")

    def _channel_compute_state(self, ch):
        """`nucleus` / `computing` / `not-computed` / `computed` / `stale`.

        `stale` is deliberately distinct from `not-computed`: a channel
        whose parameters moved after a run still HAS a result on screen,
        and the user needs to know the pixels they are looking at were made
        with the old numbers -- which "not computed" would not say.
        """
        if ch == self.nucleus_channel:
            return "nucleus"
        if ch in self._pending_signatures:
            return "computing"
        if ch not in self._computed_signatures or ch not in self._computed_channels:
            return "not-computed"
        # THE PREVIEW METHOD, deliberately. This glyph says whether the
        # CANDIDATES this channel is being previewed with are ready -- not
        # whether its final decision could be published. A channel decided
        # `tophat` but previewed `original` has nothing being computed, and
        # claiming "computed" for it would be a claim about a run nobody
        # asked for.
        method = self._channel_preview_method(ch)
        if method == "original":
            # Nothing is being computed for this channel, so there is nothing
            # for the cached result to be current WITH; report what exists.
            sig = self._computed_signatures[ch]
        else:
            sig = self._channel_signature(ch, method)
        return "computed" if self._channel_is_up_to_date(ch, sig) else "stale"

    @staticmethod
    def _saved_window_snapshot(rois, records=None):
        result = {}
        for rid, entry in (rois or {}).items():
            adjusted = (records or {}).get(rid, {}).get("user_adjusted", ())
            result[rid] = {ch: (window_tables.window_of(params),
                                ch in adjusted or not params.get("auto", False)
                                or float(params.get("gamma", 1.0)) != 1.0)
                           for ch, params in (entry.get("channels") or {}).items()}
        return result

    def _channel_save_state(self, ch):
        if ch == self.nucleus_channel:
            return "nucleus"
        key = self.intensity_roi_key()
        if key is None:
            row = self._channel_rows.get(ch, {}).get("row_widget")
            return (row.state_slot.property("state") if row else None) or "unchanged"
        records = self._records(SHARED_TABLE)
        params = window_tables.get(records, ch)
        saved = next(iter(getattr(self, "_saved_roi_windows", {}).values()), {}).get(ch)
        current_changed = ch in records["user_adjusted"]
        # Loading existing windows does not populate user_adjusted. The auto
        # flag and non-default gamma identify restored manual windows without
        # changing load behavior. Auto itself retains auto=True in saved data.
        if not current_changed and saved and saved[1] and params:
            current_changed = (not params.get("auto", False)
                               or float(params.get("gamma", 1.0)) != 1.0)
        saved_changed = bool(saved and saved[1])
        if saved:
            windows_equal = bool(params) and all(
                math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-5)
                for a, b in zip(window_tables.window_of(params), saved[0]))
            window_state = ("saved" if current_changed or saved_changed else "unchanged") if windows_equal else "unsaved"
        else:
            window_state = "unsaved" if current_changed else "unchanged"
        try:
            current_effect = self._channel_effect(self._build_config(), ch)
        except ValueError:
            return "unsaved"
        saved_effect = self._channel_effect(self._saved_correction_config(), ch) or ("original",)
        original = ("original",)
        if window_state == "unchanged" and current_effect == saved_effect == original:
            return "unchanged"
        if window_state != "unsaved" and current_effect == saved_effect:
            return "saved"
        return "unsaved"

    def _refresh_channel_state(self, ch):
        """Push the derived save state to the Step0 row."""
        state = self._channel_save_state(ch)
        row = self._channel_rows.get(ch)
        if row and getattr(row.get("row_widget"), "_step", 0) != 0:
            return
        setter = getattr((row or {}).get("row_widget"), "set_state", None)
        if setter is not None:
            setter(state)

    def _refresh_all_channel_states(self):
        for ch in list(self._channel_order):
            self._refresh_channel_state(ch)

    @staticmethod
    def _save_signature(config, ch, method):
        """What the corrected zarr records for a channel saved with `config`:
        (method, param, algorithm version) -- a channel saved by an older
        numeric version never matches, so incremental save reprocesses it --
        + (backend, tophat footprint) of this machine (block S0P)
        + the implementation (block CG)."""
        from ...core.bg_correction import (
            BG_CORRECTION_ALGO_VERSION, current_compute_signature)
        radius, sigma = resolve_effective_correction_params(
            config.get("method_params") or {}, config.get("channel_params") or {}, ch)
        param = radius if method == "tophat" else sigma
        return (method, param, BG_CORRECTION_ALGO_VERSION) + current_compute_signature(method)

    def _saved_in_workspace(self, ch):
        """Block A6 W1 (user ruling 2026-10-02): the open workspace already
        holds `ch` corrected exactly as it is decided now -- it counts as
        computed, and Save leaves it alone."""
        saved = (self._workspace_saved_sigs or {}).get(ch)
        method = self._channel_final_decision(ch)
        if saved is None or method not in ("tophat", "cucim"):
            return False
        try:
            return saved == self._save_signature(self._build_config(), ch, method)
        except ValueError:
            return False

    def _raw_save_channels(self):
        """Marker channels Save would write as RAW: assigned Original, or
        with no current computed result for the method they are assigned.

        Order follows the channel list, so the confirmation reads in the
        same order as the rows the user just looked at.
        """
        raw = []
        for ch in self._channel_order:
            if ch == self.nucleus_channel:
                continue
            # THE CORRECTION DECISION, never the checkbox. Reading the row's
            # tick made "what Save writes" depend on what the user could see:
            # hiding a channel put it in this list, and showing one took it
            # out, neither of which is a correction decision.
            if self._channel_final_decision(ch) == "original":
                raw.append(ch)
            elif (self._channel_compute_state(ch) != "computed"
                    and not self._saved_in_workspace(ch)):
                raw.append(ch)
        return raw

    def _current_dec_method(self):
        if self._dec_top.isChecked():
            return "tophat"
        if self._dec_cu.isChecked():
            return "cucim"
        return "original"

    def _sync_dec_param_enabled(self):
        # Both inputs editable whenever a real channel is selected — the user sets
        # params freely; the method radio only picks WHICH one is used at Process.
        ch = self.current_channel
        ok = bool(ch and ch != self.nucleus_channel and ch in self._channel_rows)
        self._dec_radius.setEnabled(ok)
        self._dec_sigma.setEnabled(ok)

    def _on_dec_method_toggled(self, checked):
        # QRadioButton.toggled fires for both the off and on button; act on 'on'.
        # No compute here — the preview already renders TopHat & cucim; the radio
        # only records which one is this channel's decision (committed on Apply/
        # Process). NEVER auto-recompute.
        if not checked or getattr(self, "_loading_decision", False):
            return
        self._sync_dec_param_enabled()

    def _on_dec_param_changed(self, method=None, _val=None):
        # Persist only the parameter the user changed. The other key stays
        # absent and therefore continues to inherit its live global default.
        # Do NOT start a legacy patch run here; Enter owns that action.
        if getattr(self, "_loading_decision", False):
            return
        ch = self.current_channel
        if not ch or ch == self.nucleus_channel:
            return
        selected = ((method,) if method in {"tophat", "cucim"}
                    else ("tophat", "cucim"))
        overrides = dict(self._channel_params.get(ch) or {})
        for name in selected:
            if name == "tophat":
                key = "tophat_radius"
                value = int(self._dec_radius.value())
                default = int(self._tophat_slider.value())
            else:
                key = "cucim_sigma"
                value = int(self._dec_sigma.value())
                default = int(self._cucim_slider.value())
            if value == default:
                overrides.pop(key, None)
            else:
                overrides[key] = value
        if overrides:
            self._channel_params[ch] = overrides
        else:
            self._channel_params.pop(ch, None)
        # The recorded signature no longer matches these numbers, so the
        # row's glyph turns `stale`. Nothing is recomputed and nothing is
        # thrown away: the old result stays visible until a Process replaces
        # it, and the glyph is what says it was made with other parameters.
        # ALWAYS, even for the duplicate commit below: this is bookkeeping,
        # not a refresh, and a row whose state changed for another reason
        # (a new dataset's same-named channel, a Save landing) must not be
        # left showing a stale glyph because the numbers happened to match.
        self._refresh_channel_state(ch)
        self._show_decision_status(ch)          # now Unsaved (or Saved again)
        # ONE STATE, ONE VIEW REFRESH (block RT). Enter reaches this handler
        # twice: the spin box commits its typed text on Return (valueChanged
        # fires before `_on_dec_param_entered` runs) and the handler then
        # commits again. Both calls carry the SAME numbers, so the second one
        # has nothing to re-issue -- and doing it anyway was a whole second
        # viewport request plus a second tissue-preview dispatch, measured on
        # the real page (docs/v17_step0_runtime_kernels.md §5). The signature
        # is the DATASET plus the channel's *effective* pair, so
        #   * a global Method Parameters change (effective value moves without
        #     touching this channel's overrides), and
        #   * the same channel name and numbers in another dataset
        # are both new states and still refresh.
        radius, sigma = self._resolve_channel_params(ch)
        applied = (str(getattr(self, "ome_path", "") or ""), ch,
                   int(radius), int(sigma))
        if applied == getattr(self, "_dec_param_applied", None):
            return
        self._dec_param_applied = applied
        # Recompute only the tiled view the user can currently see. Compare
        # owns three visible method controllers; Full Image owns the one
        # source chosen in its toolbar. Patches are navigation bookmarks, not
        # an input requirement for either viewport scheduler.
        if self._compare_mode():
            self._sync_compare_params(method=method)
        else:
            self._sync_full_image_param(method=method)

    def _on_dec_param_entered(self, method="both"):
        """Enter in one parameter box recomputes only its correction method.

        Enter is the deliberate act. Typing into the box on its own still
        computes nothing -- `_on_dec_param_changed` only records the value
        and marks the row stale -- so a half-typed number, or a number
        being tuned by eye against the compare panels, never puts the GPU
        to work behind the user's back. Pressing Enter says the tuning is
        finished, and it is the only keystroke that says it.

        The signal connection names its box, so radius means TopHat and
        sigma means cuCIM. `interpretText()` is applied only to that box;
        the other method's parameter and cached result remain untouched.

        Then the ONE authoritative path, `_process_current_channel`: the
        production busy guard, the Explore/Compare release, the
        release -> watch -> start ordering, the dataset generation and the
        channel-cache update are all its, and there is no second copy of
        them here to drift out of step. With no patch bookmarks, the tiled
        view above is the whole request and that path returns before creating
        a worker -- viewport preview must not require a navigation bookmark.
        """
        if getattr(self, "_loading_decision", False):
            return
        perf_trace.mark("step0.param_commit", method=method)   # §15.5 5: the timing starts here
        boxes = {"tophat": self._dec_radius, "cucim": self._dec_sigma}
        if method not in boxes:
            # Backward-compatible programmatic call: commit both and run both.
            changed = False
            for sb in boxes.values():
                changed = self._commit_spin(sb) or changed
            method = "both"
        else:
            changed = self._commit_spin(boxes[method])
        # ONE COMMIT, ONE REFRESH (block RT). `interpretText()` emits
        # `valueChanged` synchronously when the typed text differs from the
        # committed value, and that signal is already connected to
        # `_on_dec_param_changed` -- so the value is persisted and the visible
        # view refreshed exactly once. Calling `_on_dec_param_changed` again
        # here ran the whole refresh a second time: measured, one Enter
        # produced two tissue-preview dispatches and two compose passes
        # (docs/v17_step0_runtime_kernels.md §5). The explicit call is kept
        # for the other case -- Enter with an UNCHANGED value -- because that
        # is the one where no `valueChanged` fires and the old behaviour
        # (re-apply the value, then the channel's compute path) still stands.
        if not changed:
            self._on_dec_param_changed(method)
        self._process_current_channel(method)

    @staticmethod
    def _commit_spin(box):
        """Commit a spin box's typed text; True when the value actually moved.

        `QAbstractSpinBox.interpretText()` writes the text into the value,
        which emits `valueChanged` for every connected slot. The before/after
        comparison is what tells the caller whether that already happened, so
        the refresh is neither duplicated nor silently skipped.
        """
        before = box.value()
        box.interpretText()
        return box.value() != before

    # ── saved or not (user ruling 2026-10-31) ──────────────────────────────
    # "Saved:" says the channel's setting IS the workspace's saved one; an
    # edit that was not saved (a draft, a cancelled Save) says "Unsaved:".

    @staticmethod
    def _channel_effect(config, ch):
        """What `config` does to `ch`: ("original",), or (method, its
        effective parameter)."""
        if not isinstance(config, dict):
            return None
        decision = step0_handoff.migrate_correction_decision(
            (config.get("channel_decisions") or {}).get(ch, "original"))
        if decision not in ("tophat", "cucim"):
            return ("original",)
        radius, sigma = resolve_effective_correction_params(
            config.get("method_params") or {}, config.get("channel_params") or {}, ch)
        return (decision, int(radius) if decision == "tophat" else int(sigma))

    def _saved_correction_config(self):
        """The workspace's saved correction settings, or None (none saved).
        While a Save runs, the file already holds its new settings: until it
        completes, the saved ones are those it kept (`_rm_keep_settings`)."""
        kept = self.__dict__.get("_rm_kept_settings")
        if kept:
            try:
                return json.loads(kept["bytes"]) if kept["bytes"] is not None else None
            except ValueError:
                return None
        step0_dir = ((self._roi_context or {}).get("step_dirs") or {}).get("step0")
        path = os.path.join(step0_dir, "correction_config.json") if step0_dir else ""
        if not path or not os.path.isfile(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def _channel_is_saved(self, ch):
        try:
            current = self._build_config()
        except ValueError:
            return False
        return self._channel_effect(current, ch) == self._channel_effect(
            self._saved_correction_config(), ch)

    def _show_decision_status(self, ch):
        """The decision line of `ch`: Saved / Unsaved with its setting."""
        if not ch or ch == self.nucleus_channel or ch not in self._channel_rows:
            return
        decision = self._channel_final_decision(ch)
        saved = self._channel_is_saved(ch)
        if decision != "original":
            tr, cs = self._resolve_channel_params(ch)
            prefix = "Saved" if saved else "Unsaved"
            self._decision_status.setText(f"{prefix}: {ch} {decision}  (r={tr}, σ={cs})")
        elif saved:
            self._decision_status.setText(
                f"{ch}: set radius/sigma, pick a method, press Enter.")
        else:
            self._decision_status.setText(f"Unsaved: {ch} original")

    def _unsaved_channels(self, shown, saved):
        """[(channel, shown effect, saved effect)] where `shown` differs."""
        out = []
        for ch in self._channel_order:
            if not ch or ch == self.nucleus_channel:
                continue
            a, b = self._channel_effect(shown, ch), self._channel_effect(saved, ch)
            if a != b:
                out.append((ch, a, b))
        return out

    @staticmethod
    def _effect_text(effect):
        if not effect or effect[0] == "original":
            return "Original"
        name, value = effect
        return f"TopHat r={value}" if name == "tophat" else f"cuCIM σ={value}"

    def _warn_unsaved_draft(self, rows):
        """One notice on opening a workspace whose draft was never saved."""
        lines = "\n".join(f"  {ch}: {self._effect_text(a)}  (saved: {self._effect_text(b)})"
                          for ch, a, b in rows)
        QMessageBox.information(
            self, "Unsaved Step0 changes",
            "These channels' background-correction changes were not saved "
            f"successfully:\n\n{lines}\n\nThey are shown as unsaved; press Save to keep "
            "them.")

    def _update_decision_ui(self):
        ch = self.current_channel
        enabled = bool(ch and ch != self.nucleus_channel and ch in self._channel_rows)
        self._loading_decision = True
        try:
            self._apply_btn.setEnabled(enabled)
            self._dec_radius.setEnabled(enabled)
            self._dec_sigma.setEnabled(enabled)
            if not enabled:
                self._decision_status.setText("The locked nucleus channel is always excluded from correction.")
                self._dec_orig.setChecked(True)
                return
            decision = self._channel_final_decision(ch)
            if decision == "tophat":
                self._dec_top.setChecked(True)
            elif decision == "cucim":
                self._dec_cu.setChecked(True)
            else:
                self._dec_orig.setChecked(True)
            # Load THIS channel's own params into the inputs (isolated: override
            # if set, else module default — never the global box's values).
            tr, cs = self._resolve_channel_params(ch)
            self._dec_radius.setValue(tr)
            self._dec_sigma.setValue(cs)
            self._sync_dec_param_enabled()
            self._show_decision_status(ch)
        finally:
            self._loading_decision = False
        self._refresh_remap_state_label()

    def _refresh_channel_row(self, ch):
        row = self._channel_rows.get(ch)
        if not row:
            return
        cb = row["checkbox"]
        method_cb = row.get("method_cb")
        cb.blockSignals(True)
        # THE CHECKBOX IS A PROJECTION OF THE SHARED DISPLAY STATE, for every
        # channel. It used to show a correction decision for markers and the
        # DAPI layer's switch for the nucleus -- two different answers in one
        # column, which is why ticking a channel to look at it assigned it a
        # background-correction method.
        cb.setChecked(self._channel_display_visible(ch))
        if ch == self.nucleus_channel:
            # The nucleus marker is in the row's NAME (`★`), drawn by the
            # dock; the right-edge badge it used to be painted into was
            # hidden and is gone.
            pass
        else:
            # THE COMBO IS THE PREVIEW METHOD, DRAWN -- what this channel is
            # computed and looked at with. It is not the final decision and
            # must not show one: a row briefly showed `Original` for a
            # channel the user was previewing as `Both`, which is how the
            # two questions got welded together in the first place.
            preview = self._channel_preview_method(ch)
            if method_cb is not None:
                method_cb.blockSignals(True)
                method_cb.setCurrentIndex(self._PREVIEW_IDX.get(preview, 0))
                method_cb.blockSignals(False)
        cb.blockSignals(False)
        self._refresh_channel_state(ch)

    # NOTE: `_on_channel_checkbox_toggled` was also defined twice. The one
    # that stood here picked tophat/cucim from the global decision radio and
    # wrote only `_channel_decisions`; it was shadowed by the definition
    # further down and never ran. Both are gone in B4-A: the checkbox is a
    # display switch now, and a correction decision is made in the row's
    # method combo or the selected-channel inspector.

    def _all_patch_rows(self):
        """The Background Correction Preview Patch row."""
        rows = []
        for attr in ("_patch_buttons_row",):
            row = getattr(self, attr, None)
            if row is not None:
                rows.append(row)
        return rows

    def _rebuild_patch_buttons(self):
        for row in self._all_patch_rows():
            while row.count():
                item = row.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
        self._rebuild_patch_menu(len(self.patches))
        if not self.patches:
            self.current_patch_idx = 0
            self._patch_info.setText("No patch ROI available yet. Draw a patch in Section B first.")
            return
        self.current_patch_idx = min(self.current_patch_idx, len(self.patches) - 1)
        # At most PATCH_INLINE_BUTTONS inline, as in Step1; the menu has all.
        inline = min(len(self.patches), PATCH_INLINE_BUTTONS)
        for row in self._all_patch_rows():
            for i in range(inline):
                btn = QPushButton(patch_name(self.patches[i], i))
                btn.setProperty("patch_index", i)
                btn.setCheckable(True)
                btn.setFixedSize(PATCH_BTN_W, PATCH_BTN_H)
                btn.setProperty("ds", "patch_color")
                btn.setStyleSheet(patch_button_qss(patch_color(self.patches[i], i)))
                btn.clicked.connect(lambda _checked, idx=i: self._select_patch(idx))
                btn.setChecked(i == self.current_patch_idx)
                row.addWidget(btn)
        self._sync_patch_buttons()
        self._update_patch_info()
        QTimer.singleShot(0, self._fit_patch_buttons)

    def _fit_patch_buttons(self):
        row = getattr(self, '_patch_buttons_row', None)
        toolbar = getattr(self, '_view_toolbar', None)
        if row is None or toolbar is None or toolbar.parentWidget() is None:
            return
        buttons = [row.itemAt(i).widget() for i in range(row.count())]
        buttons = [button for button in buttons if button is not None]
        for button in buttons:
            button.hide()
        toolbar.layout().invalidate()
        outer = toolbar.parentWidget()
        layout = outer.layout()
        available = (outer.width() - self._outside_roi.sizeHint().width()
                     - self._roi_strip.sizeHint().width() - 2 * layout.spacing()
                     - toolbar.layout().minimumSize().width() - toolbar.layout().spacing())
        count = min(len(buttons), max(0, (available + PATCH_BTN_SPACING)
                                      // (PATCH_BTN_W + PATCH_BTN_SPACING)))
        for i, button in enumerate(buttons):
            button.setVisible(i < count)
            if i >= count:
                button.move(0, 0)

    def _rebuild_patch_menu(self, count):
        """One checkable action per patch, in patch order -- Step1's menu."""
        menu = getattr(self, "_patch_menu", None)
        if menu is None:
            return
        menu.clear()
        menu.setMinimumWidth(patch_menu_width())
        self._patch_menu_actions = []
        btn = self._patch_menu_btn
        if count <= 0:
            btn.setEnabled(False)
            btn.setToolTip("No patches yet")
            return
        btn.setEnabled(True)
        btn.setToolTip(f"{count} patch{'es' if count != 1 else ''} — "
                       "click to choose")
        for i in range(count):
            label = patch_name(self.patches[i], i) if i < len(self.patches) else f"P{i+1}"
            act = menu.addAction(label)
            act.setCheckable(True)
            # The same entry point the inline buttons use.
            act.triggered.connect(lambda _=False, idx=i: self._select_patch(idx))
            self._patch_menu_actions.append(act)

    def _sync_patch_buttons(self):
        for row in self._all_patch_rows():
            for i in range(row.count()):
                widget = row.itemAt(i).widget()
                if isinstance(widget, QPushButton) and widget.property("patch_index") is not None:
                    # By index, not by label: labels are names now, and a
                    # renamed patch no longer reads "P<index+1>".
                    widget.setChecked(int(widget.property("patch_index")) == self.current_patch_idx)
        for i, act in enumerate(getattr(self, "_patch_menu_actions", [])):
            act.setChecked(i == self.current_patch_idx)

    def _repaint_patch_buttons(self):
        """Force an immediate synchronous repaint of the patch buttons so the
        check-state change is visible before any blocking IO runs."""
        for row in self._all_patch_rows():
            for i in range(row.count()):
                widget = row.itemAt(i).widget()
                if isinstance(widget, QPushButton):
                    widget.repaint()

    # NOTE: `_select_patch` used to be defined TWICE in this class -- once
    # here and once beside the conditioning-viewport helpers. Python keeps
    # the last definition, so this one was dead code that nothing could
    # ever call, and reading it gave a false account of what selecting a
    # patch does. The two are now ONE authoritative implementation, kept
    # with the viewport helpers it uses; everything this copy did (index,
    # list row, button sync, info line) survives there.

    def _update_patch_info(self):
        if not self.patches:
            return
        y0, y1, x0, x1 = self.patches[self.current_patch_idx]
        self._patch_info.setText(
            f"Current patch: {self._current_patch_label()}  [{y0}:{y1}, {x0}:{x1}]  {(y1-y0):,}x{(x1-x0):,} px"
        )

    # ══ 通道/方法 选择事件 ═══════════════════════════════════════════

    def _on_select_all_changed(self, state):
        """Show all / Hide all. DISPLAY ONLY.

        It used to be Select all: it ticked every row and, through the
        checkbox's old second meaning, assigned every channel a correction
        method (or wrote `original` over every decision the user had made).
        It now moves one field -- display visibility -- and only for the
        channels whose capabilities allow a sweep, which is why the nucleus
        is not in it: the DAPI layer is shown and hidden deliberately.
        """
        visible = is_checked(state)
        state_owner = self.display.state
        for ch in self._channel_order:
            if not state_owner.capabilities(ch).bulk_toggleable:
                continue
            state_owner.set_display_visible(ch, visible, origin="step0-bulk")

    #: How the two toggles read as a preview method.
    _METHOD_TOGGLES = {(True, True): "both", (True, False): "tophat",
                       (False, True): "cucim", (False, False): "original"}

    def _build_method_menu_button(self):
        """The Channels panel's `Method` button and the panel behind it.

        The panel is a menu, so it closes the way every menu does -- Save,
        Esc, or a click outside -- and it needs no window of its own.

        Nothing in it commands anything while it is open: the toggles and
        the two spin boxes are a DRAFT of one decision, and `Save` is what
        applies it. That is why the parameter boxes here are the page's real
        `_tophat_slider` / `_cucim_slider` objects: their value IS the global
        parameter every consumer reads, so Save has nothing to copy.
        """
        button = QtWidgets.QToolButton()
        button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        theme_widgets.button(button, "panel", "padding:1px 6px;font-size:10px;")
        button.setStyleSheet(button.styleSheet() + "QToolButton::menu-indicator{image:none;}")
        button.setToolTip(
            "What every correction-eligible channel is PREVIEWED and "
            "computed with, and the numbers it uses. Light up TopHat, cuCIM, "
            "both or neither, set the parameters beside them, and press "
            "Save. It decides nothing about what Save publishes — that is "
            "Per-Channel Decision — and starts no run.")

        # TWO SETS OF BOXES, on purpose.
        #
        # `_tophat_slider` / `_cucim_slider` are the GLOBAL parameters -- what
        # the signature, the per-channel inheritance, `_build_config` and the
        # workers read. They are not shown any more; they hold the answer
        # that is in force.
        #
        # The boxes IN THE POPUP are a DRAFT. Typing in them used to be the
        # same act as changing the global parameter, because they were the
        # same object: the compare panels and the full image recomputed while
        # the user was still deciding, without Save being pressed at all.
        # Save is what copies a draft into force.
        def _param_input(rng, default, tip):
            sb = QtWidgets.QSpinBox()
            sb.setRange(int(rng[0]), int(rng[1]))
            sb.setValue(int(default))
            # see the decision row: `NoButtons` + a stylesheet gives Qt 6 a
            # one-pixel line edit, so the buttons are hidden in the style
            sb.setAlignment(Qt.AlignRight)
            sb.setFixedWidth(64)
            sb.setToolTip(tip)
            sb.setStyleSheet(
                "QSpinBox{border-radius:3px;padding:1px 5px;font-size:11px;}"
                "QSpinBox::up-button,QSpinBox::down-button{width:0;height:0;"
                "border:none;}")
            return sb

        self._tophat_slider = _param_input(
            TOPHAT_RADIUS_RANGE, TOPHAT_RADIUS_DEFAULT,
            "TopHat disk radius (px) — roughly 0.5–1.5× cell diameter")
        self._tophat_slider.setVisible(False)
        self._tophat_slider.valueChanged.connect(self._on_slider_changed)
        self._cucim_slider = _param_input(
            CUCIM_SIGMA_RANGE, CUCIM_SIGMA_DEFAULT,
            "cucim Gaussian sigma (px) — larger sigma estimates broader background")
        self._cucim_slider.setVisible(False)
        self._cucim_slider.valueChanged.connect(self._on_slider_changed)

        # the draft pair, which is what the popup shows
        self._method_tophat_param = _param_input(
            TOPHAT_RADIUS_RANGE, self._tophat_slider.value(),
            "TopHat disk radius (px) — applied when you press Save")
        self._method_cucim_param = _param_input(
            CUCIM_SIGMA_RANGE, self._cucim_slider.value(),
            "cucim Gaussian sigma (px) — applied when you press Save")

        menu = QtWidgets.QMenu(button)
        menu.setStyleSheet("QMenu{padding:6px;}")
        panel = QtWidgets.QWidget()
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(4)

        def _toggle(text, tip):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setToolTip(tip)
            btn.setFixedWidth(72)
            # on/off, each on its own: checked = the neutral active grey
            # (ruling 4), no longer yellow
            theme_widgets.button(btn, "toggle", "padding:2px 6px;font-size:11px;")
            return btn

        self._method_tophat_btn = _toggle(
            "TopHat", "Prepare the TopHat candidate. Lit means it is "
                      "computed; its disk radius is the box beside it.")
        self._method_cucim_btn = _toggle(
            "cuCIM", "Prepare the cuCIM candidate. Lit means it is "
                     "computed; its sigma is the box beside it.")
        for btn, param in ((self._method_tophat_btn,
                            self._method_tophat_param),
                           (self._method_cucim_btn,
                            self._method_cucim_param)):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            row.addWidget(btn)
            row.addWidget(param)
            lay.addLayout(row)

        hint = QLabel("Both lit = both · neither = original")
        hint.setStyleSheet("color:#777;font-size:9px;")
        lay.addWidget(hint)

        save = QPushButton("Save")
        save.setToolTip(
            "Apply this method and these parameters to every "
            "correction-eligible channel. Nothing is written to disk and no "
            "run is started.")
        theme_widgets.button(save, "panel", "padding:2px 10px;font-size:11px;")
        save.clicked.connect(self._on_method_menu_saved)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch()
        row.addWidget(save)
        lay.addLayout(row)

        action = QtWidgets.QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        button.setMenu(menu)
        self._method_menu = menu
        # Opening it shows what is in force, so a menu that is closed without
        # Save leaves no trace of having been opened.
        menu.aboutToShow.connect(self._load_method_menu_from_state)
        button.setText("Method: Both ▾")    # the default this page opens on
        return button

    def _load_method_menu_from_state(self):
        """Draw the menu from the answer that is in force. Silent."""
        method = str(getattr(self, "_preview_method_default", "both") or "both")
        self._method_tophat_btn.setChecked(method in ("both", "tophat"))
        self._method_cucim_btn.setChecked(method in ("both", "cucim"))
        # ...and the numbers, so an abandoned draft leaves nothing behind
        self._method_tophat_param.setValue(int(self._tophat_slider.value()))
        self._method_cucim_param.setValue(int(self._cucim_slider.value()))

    def _method_menu_selection(self):
        """What the two toggles currently say."""
        return self._METHOD_TOGGLES[(self._method_tophat_btn.isChecked(),
                                     self._method_cucim_btn.isChecked())]

    def _sync_method_button_text(self, method):
        label = {"both": "Both", "tophat": "TopHat", "cucim": "cuCIM",
                 "original": "Original"}.get(method, "Both")
        self._method_all.setText(f"Method: {label} ▾")

    def _on_method_menu_saved(self):
        """The menu's Save: apply the method AND the parameters, once.

        The parameters are already where every consumer reads them -- the
        boxes in this menu ARE the page's global ones -- so what is left is
        the method, and telling the button what it now says.
        """
        method = self._method_menu_selection()
        menu = getattr(self, "_method_menu", None)
        if menu is not None:
            menu.close()
        # THE METHOD FIRST. A parameter reaches the views only for the
        # methods in use, so applying the numbers before the method judged
        # them against the OLD one: choosing cuCIM and typing a sigma in the
        # same visit changed nothing until the next Save, which is what the
        # user saw.
        self._on_method_all_changed(method)
        # BOTH NUMBERS ARE SAVED, lit or not. A parameter is a setting, not a
        # command: a sigma typed beside a dark cuCIM button is remembered for
        # the moment it is lit. What an unlit method does NOT get is a
        # computation -- `_push_params_to_views` is what decides that.
        # Written SILENTLY, then announced once: letting each box emit would
        # push the same change twice -- once from its own signal and once
        # from the explicit call below -- and a view redrawn twice for one
        # Save is the "it took two Saves" bug's own shape, from the other end.
        for box, draft in ((self._tophat_slider, self._method_tophat_param),
                           (self._cucim_slider, self._method_cucim_param)):
            box.blockSignals(True)
            try:
                box.setValue(int(draft.value()))
            finally:
                box.blockSignals(False)
        self._refresh_slider_labels()
        # ...and the views are told explicitly, because a number that did not
        # change emits nothing while the method that uses it just did.
        self._push_params_to_views(("tophat", "cucim"))
        self._refresh_all_channel_states()

    def _on_method_all_changed(self, txt):
        """Set the PREVIEW method of every correction-eligible channel.

        THE BULK PREVIEW CONTROL. It answers "what are these channels looked
        at and computed with?" -- `Both` prepares the two candidates for
        comparison, `Original` shows the raw channel -- and it answers
        nothing else. In particular it does NOT touch `_channel_decisions`:
        what Save publishes is decided per channel in the Per-Channel
        Decision panel and committed with Apply, and a bulk box that moved
        that answer would publish decisions the user never made.

        It is also not Show all / Hide all: display visibility is the
        checkbox's, in the shared display state.
        """
        method = str(txt or "").strip().lower()
        if not step0_handoff.is_preview_method(method):
            raise ValueError(
                f"{method!r} is not a preview method; expected one of "
                f"{step0_handoff.PREVIEW_METHODS}.")
        # The default for channels nobody has set individually follows the
        # box, so a fresh row shows what the box says -- which is what the
        # box means.
        self._preview_method_default = method
        self._sync_method_button_text(method)
        caps = self.display.state.capabilities
        for ch in self._channel_order:
            if not caps(ch).correction_eligible:
                continue
            self._set_channel_preview_method(ch, method)
            row = self._channel_rows.get(ch)
            if row and row.get("method_cb") is not None:
                combo = row["method_cb"]
                combo.blockSignals(True)
                combo.setCurrentIndex(self._PREVIEW_IDX.get(method, 0))
                combo.blockSignals(False)
        # The glyph follows the preview method (it is a claim about
        # candidates), so it is re-derived; no decision moved and no run
        # started.
        self._refresh_all_channel_states()

    def _set_channel_preview_method(self, ch, method):
        """THE one writer of a channel's PREVIEW method.

        Writes `_channel_methods` and nothing else -- no decision, no
        visibility, no participation, no weight, and it starts no run.
        """
        method = str(method or "both").strip().lower()
        if not step0_handoff.is_preview_method(method):
            raise ValueError(
                f"{method!r} is not a preview method for {ch!r}; expected "
                f"one of {step0_handoff.PREVIEW_METHODS}.")
        self._channel_methods[ch] = method
        return method

    def _set_channel_decision(self, ch, method):
        """THE one writer of a channel's FINAL correction decision.

        `_channel_decisions` is what Save publishes and what the handoff
        carries. It is NOT connected to `_channel_methods`: this used to
        write the preview store too, "keeping them in step", which is what
        made choosing a preview change what Save wrote and deciding a
        channel change what was on screen. A user may compare both
        candidates and still publish the raw channel; that state has to be
        expressible.

        Display visibility is not touched here, in either direction: a
        channel decided Original stays on screen, and hiding a channel does
        not throw its decision away.
        """
        method = str(method or "original").strip().lower()
        if not step0_handoff.is_final_correction_decision(method):
            # FAIL CLOSED, LOUDLY. Quietly turning an illegal value into one
            # of the three would make this function the place a decision the
            # user never made comes from -- which is exactly what the silent
            # `both -> original` in Save used to do. Old DATA is migrated at
            # the read boundary (`migrate_correction_decision`); a COMMAND
            # carrying an illegal value is a bug and says so.
            raise ValueError(
                f"{method!r} is not a final correction decision for {ch!r}; "
                f"expected one of {step0_handoff.FINAL_CORRECTION_DECISIONS}. "
                "`both` computes two candidates; it is not a choice.")
        self._channel_decisions[ch] = method
        return method

    def _on_channel_method_changed(self, ch, txt):
        """One row's Method combo moved: this channel's PREVIEW method.

        It records what the channel is looked at and computed with, and
        starts NOTHING. It does not touch the channel's final decision --
        Save still publishes whatever the Per-Channel Decision panel last
        applied -- and it does not touch any other channel.

        A channel already computed for another method simply becomes
        `stale`: the glyph is a claim about the candidates being previewed.
        """
        m = self._set_channel_preview_method(ch, txt)
        # THE CHECKBOX IS NOT TOUCHED. It used to be driven from here --
        # "Original" unticked the row, a method ticked it -- which is the
        # same conflation from the other side: choosing how to correct a
        # channel hid it or showed it.
        self._refresh_channel_state(ch)
        # A method change moves which of the three panels the row is arguing
        # for, and it moves what the caches can be reused from; while the
        # panels are the view, recut them rather than leave the previous
        # answer standing.
        if ch == self.current_channel:
            self._sync_compare_params()

    def _on_channel_visibility_toggled(self, ch, visible):
        """A channel row's checkbox moved: SHOW or HIDE, and nothing else.

        This used to be `_on_channel_checkbox_toggled`, and it wrote a
        background-correction decision: ticking a channel assigned it the
        row's method, unticking it wrote `original`. So a user who ticked a
        channel to look at it changed what Save would write, and a user who
        hid one threw a correction decision away. The decision is the method
        combo's and the selected-channel inspector's now; this box is the
        display answer, recorded where every step reads it.
        """
        if not ch:
            return
        self.display.state.set_display_visible(ch, bool(visible),
                                               origin="step0-row")

    def _on_channel_row_clicked(self, ch):
        """A REAL click on a row: select it, and show it if it was hidden.

        Only a click. A programmatic selection -- a session restore, a
        dataset switch, the landing rule -- selects without showing, because
        a channel the user deliberately hid must not come back because
        something moved the cursor onto it.
        """
        if not ch or ch not in self._channel_rows:
            return
        if not self._channel_display_visible(ch):
            self.display.state.set_display_visible(ch, True,
                                                   origin="step0-row-click")

    def _channel_display_visible(self, ch):
        """Is `ch` shown -- the SHARED answer, not a widget's.

        Falls back to the page's own defaults only while there is no display
        binding to hold an answer: a half-built page, and the tests that
        drive one.
        """
        if not ch:
            return False
        state = getattr(getattr(self, "display", None), "state", None)
        if state is not None:
            answers = state.display_visibility()
            if ch in answers:
                return bool(answers[ch])
        if ch == getattr(self, "nucleus_channel", None):
            btn = getattr(self, "_btn_show_nucleus", None)
            return DAPI_LAYER_DEFAULT_ON if btn is None else bool(
                btn.isChecked())
        return ch == getattr(self, "current_channel", None)

    def _on_marker_visibility_toggled(self, on):
        """A marker layer switch moved: it is the SELECTED channel's answer.

        The two buttons (the hidden holder and the full image's toolbar) are
        views of one per-channel fact, exactly as the DAPI pair is. Writing
        the answer here is what makes the row's checkbox, the compare panels,
        the full image and the Tissue Preview agree without any of them
        holding a second copy.
        """
        # THE CHANNEL BEING SHOWN, whichever it is. Refusing to write while
        # that channel was the nucleus made the switch dead exactly where it
        # is the only layer on screen -- the landing view of every freshly
        # loaded slide.
        ch = getattr(self, "current_channel", None)
        if not ch:
            return
        self.display.state.set_display_visible(ch, bool(on),
                                               origin="step0-marker-switch")

    def _marker_layer_visible(self):
        """Whether the full image's PRIMARY layer is shown.

        The primary layer carries WHATEVER CHANNEL THE PAGE IS SHOWING, and
        that includes the nucleus: a freshly loaded slide lands on DAPI, and
        DAPI is then the picture rather than an overlay on one.

        This used to answer False whenever the current channel was the
        nucleus, on the reading that "the marker layer" could not be DAPI.
        The nucleus OVERLAY is suppressed at the same moment, for the good
        reason that a channel must not be composited on top of itself -- so
        both layers were off and the main view came up black on every load,
        while the Intensity window went on editing a mapping nobody could
        see. The suppression stays; what goes is hiding the layer that IS
        the picture.

        One rule, one owner: the visibility of the channel being shown, from
        `ChannelDisplayState`. A user who hides that channel still gets an
        empty view -- deliberately -- and showing it again brings the same
        pixels straight back.
        """
        ch = getattr(self, "current_channel", None)
        if not ch:
            return False
        return self._channel_display_visible(ch)

    def _on_shared_visibility_changed(self, ch, visible):
        """A display answer moved, wherever it was made: follow it.

        The rows, the two layer buttons, the compare panels, the full image
        and the Tissue Preview are all VIEWS of this one answer, so one
        handler moves all of them -- and a write that changed nothing never
        reaches here, because the state swallows it.
        """
        if getattr(self, "_closing", False):
            return
        # STEP0'S OWN ANSWER ONLY. Since the 2026-09-16 ruling the tick is per
        # step: a Step1 tick announces itself here too, and acting on it would
        # move Step0's rows, layer switches and picture to a decision made in
        # another step. `resync_display_from_state` replays this page's own
        # answers when Step0 comes back on screen.
        if not self._display_scope_is_mine():
            return
        row = (getattr(self, "_channel_rows", None) or {}).get(ch)
        cb = row.get("checkbox") if row else None
        if cb is not None:
            try:
                if cb.isChecked() != bool(visible):
                    cb.blockSignals(True)
                    cb.setChecked(bool(visible))
                    cb.blockSignals(False)
            except RuntimeError:
                pass
        # BOTH ANSWERS, not one or the other. While the page is SHOWING the
        # nucleus, that one channel is two things at once: the DAPI layer
        # switch AND the primary layer that carries the picture. An `elif`
        # here meant a DAPI visibility change never reached the primary
        # layer, so hiding and showing DAPI while it was the current channel
        # moved a switch and nothing else.
        is_nucleus = ch == getattr(self, "nucleus_channel", None)
        is_current = ch == getattr(self, "current_channel", None)
        if is_nucleus:
            self._sync_nucleus_layer_views(bool(visible))
        if is_current:
            self._sync_marker_layer_views(bool(visible))
        if not (is_nucleus or is_current):
            # Another marker: nothing on screen draws it today, so there is
            # no picture to redraw. The answer is recorded for Step1 and for
            # the next time this channel is the selected one.
            return
        self._queue_tissue_preview(kind="visibility")

    def _sync_marker_layer_views(self, visible):
        """Put the PRIMARY layer switch at `visible` in every view.

        The layer that carries the channel being shown -- the nucleus
        included, when the page is showing it.

        The two buttons are MIRRORS of the channel's display answer, like
        `_btn_show_nucleus` is for DAPI. Their own `toggled` handlers do the
        view work (the compare strip's opacity gate, the full image's
        controller), so they are set WITHOUT blocking -- and the panels are
        told directly as well, for the case where the buttons were already
        where they needed to be.
        """
        visible = bool(visible)
        for btn in (getattr(self, "_btn_show_marker", None),
                    getattr(self, "_btn_full_marker", None)):
            if btn is not None and btn.isChecked() != visible:
                btn.blockSignals(True)
                btn.setChecked(visible)
                btn.blockSignals(False)
                self._set_layer_toggle_text(btn, "Marker", visible)
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None and getattr(strip, "built", False):
            strip.set_marker_visible(visible)
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        if stack is not None:
            stack.controller.set_marker_visible(visible)

    def _sync_nucleus_layer_views(self, visible):
        """Put the DAPI layer switch at `visible` in every view.

        Same rule as the marker's: the hidden holder and the full image's
        toolbar button are mirrors, and each has its own view handler.
        """
        visible = bool(visible)
        for btn in (getattr(self, "_btn_show_nucleus", None),
                    getattr(self, "_btn_full_nucleus", None)):
            if btn is not None and btn.isChecked() != visible:
                btn.setChecked(visible)

    #: The display scope whose answers this page draws. "" means the shared
    #: pair, which is what a build without per-step scopes has.
    DISPLAY_SCOPE = "step0"

    def _display_scope_is_mine(self):
        """This page's answers, or the SHARED pair.

        "" is what a state nobody has scoped answers with -- this page driven
        on its own, and every suite that builds it that way. Acting on the
        shared pair keeps those working; once a window sets the scopes, ""
        never comes round again.
        """
        state = getattr(getattr(self, "display", None), "state", None)
        scope = getattr(state, "scope", None)
        if scope is None:
            return True
        return scope() in ("", self.DISPLAY_SCOPE)

    def _owe_own_redraw(self, ch):
        """Block A9-O1 (user ruling 2026-10-07: nothing hidden keeps
        working): while another step is up, this page's own views -- compare
        panels, full image, its tint -- are off screen, so a mapping or a
        colour moved there is remembered instead of redrawn, and replayed
        once when Step0 comes back (`resync_display_from_state`). What other
        steps listen to (the signals, the workbench) is never held back."""
        if self._display_scope_is_mine():
            return False
        self._owed_own_redraws.add(ch)
        return True

    def _replay_owed_redraws(self):
        owed, self._owed_own_redraws = self._owed_own_redraws, set()
        explore_tab = getattr(self, "_explore_tab", None)
        stack = explore_tab.stack if explore_tab is not None else None
        for ch in owed:
            if ch == self.current_channel and self._last_payload is not None:
                self._rebuild_payload_rgb(ch)
            self._push_channel_tint_to_compare(ch)
            if stack is None or ch not in (self.current_channel,
                                           self.nucleus_channel):
                continue
            if ch == self.current_channel:
                controller = getattr(stack, "controller", None)
                set_tint = getattr(controller, "set_tint", None)
                if set_tint is not None:
                    set_tint(self._full_image_tint(ch))
                set_marker = getattr(controller, "set_display_mapping", None)
                if set_marker is not None:
                    lo, hi, gamma = self.display_window(ch)
                    set_marker(lo, hi, gamma, channel=ch)
            if ch == self.nucleus_channel:
                set_nuc = getattr(getattr(stack, "overlay", None),
                                  "set_display_mapping", None)
                if set_nuc is not None:
                    lo, hi, gamma = self.display_window(ch, nucleus=True)
                    set_nuc(lo, hi, gamma)
        if owed & {self.current_channel, self.nucleus_channel}:
            self._refresh_preview_display(keep_zoom=True)

    def resync_display_from_state(self):
        """Redraw this page from ITS OWN display answers, once.

        Called when Step0 comes back on screen: while another step was up its
        ticks and its current channel were being written elsewhere, and this
        page ignored every one of those notices on purpose. This is how it
        catches up -- reads only, no owner write and no user command.
        """
        if getattr(self, "_closing", False):
            return
        state = getattr(getattr(self, "display", None), "state", None)
        if state is None:
            return
        for ch in list((getattr(self, "_channel_rows", None) or {})):
            self._on_shared_visibility_changed(ch, state.display_visible(ch))
        selected = state.selected_channel()
        if selected:
            self._on_channel_selected_by_id(selected)
        if self._display_scope_is_mine():
            self._replay_owed_redraws()
            self._start_preload()

    def _on_channel_selected_by_id(self, cid):
        """The shared dock's selection, as a channel id, routed to the
        legacy row handler. `""` is the model's "nothing selected".

        Also recorded in Block01's shared display state, which is the ONE
        answer to "which channel is being edited" for every step. A plain
        write: it shows nothing and enables nothing, because auto-show on
        selection is this page's rule about a user click, not a property of
        the selection.
        """
        # A SELECTION MADE IN ANOTHER STEP IS NOT THIS PAGE'S. Writing it
        # back would make Step1's current channel Step0's, and re-selecting
        # here would then carry it on to the viewer and the Intensity window.
        if not self._display_scope_is_mine():
            return
        self.display.state.set_selected_channel(cid, origin="step0")
        if not cid:
            self._on_channel_row_changed(-1)
            return
        try:
            row = self._channel_order.index(cid)
        except ValueError:
            return
        self._on_channel_row_changed(row)

    def _on_channel_row_changed(self, row):
        if row < 0 or row >= len(self._channel_order):
            self.current_channel = None
            self._inspector_channel = None
            self._apply_btn.setEnabled(False)
            return
        ch = self._channel_order[row]
        if ch and ch == self.nucleus_channel:
            # DAPI is a REFERENCE channel, never a displayed one. Selecting its
            # row means one thing only: the Intensity window now edits DAPI's
            # min/max/gamma -- the mapping of the additive overlay the compare
            # panels and the full image draw when its checkbox is on. The
            # displayed channel, the method combo and the sigma controls stay
            # on the marker the user was working on, so nothing is dropped and
            # no correction is started. Selecting a marker row afterwards hands
            # the inspector back to that marker.
            self._inspector_channel = ch
            self._sync_intensity_to_channel()
            return
        self._inspector_channel = None
        self.current_channel = ch
        tissue_log.note("main.selection", channel=ch,
                        is_nucleus=(ch == getattr(self, "nucleus_channel",
                                                  None)),
                        visible=self._channel_display_visible(ch))
        # THE LAYER SWITCHES FOLLOW THE CHANNEL. They are mirrors of ONE
        # channel's display answer, so moving to another channel re-points
        # them; left alone they would go on arguing for the channel that was
        # just left, and a view that read them would draw the wrong answer.
        self._sync_marker_layer_views(self._channel_display_visible(ch))
        self._update_decision_ui()
        # The floating Intensity window edits the channel the user is looking
        # at: point the workbench's inspector at it (the nucleus included).
        self._sync_intensity_to_channel()
        # The full image follows the channel -- and it is the landing view,
        # so this is the main thing a row click does.
        self._sync_full_image_to_channel()
        # ...and so do the compare panels, when THEY are the view. A row
        # click used to move the Intensity window and the hidden full image
        # while the three panels kept the previous channel's pixels: the
        # header said one channel, the images showed another. Same region,
        # same place, new subject. The DAPI row never reaches here -- it
        # returns above, because it is a reference channel and selecting it
        # only re-points the inspector.
        self._sync_compare_to_channel()
        # The Tissue Preview draws the channel the page is on, so it follows
        # the row too -- in whichever mode the viewing area happens to be.
        self._queue_tissue_preview(kind="channel")

        if not self.patches:
            self._preview_status.setText(
                "Full image only — draw a patch in the Tissue Navigator to "
                "use the compare panels.")
            theme.role(self._preview_status, "caption")
            self._preview_status.setStyleSheet("font-size:10px;")
            return

        ch = self.current_channel
        if ch == self.nucleus_channel:
            self._preview_status.setText("Nucleus channel is excluded from correction.")
            return

        # Selecting a row DISPLAYS; it never computes. The on-demand run that
        # used to start here (a `BatchProcessWorker` for any unticked channel
        # clicked after the first Process) is gone: it put the GPU to work on
        # a channel the user had not selected for processing, took the full
        # image away while it ran, and made "which channels did I compute?"
        # depend on the order rows happened to be clicked in. The row's own
        # state glyph says whether a result exists.
        if self._has_any_cache(ch):
            self._show_channel_from_cache(ch)
        elif ch in self._computed_channels:
            self._preview_status.setText(
                f"No result for {ch}. Press Enter in a parameter box to "
                f"compute it again.")
        else:
            self._preview_status.setText(
                f"{ch}: not computed yet. The compare panels compute what they "
                f"need; the full image previews it either way.")
            theme.role(self._preview_status, "caption")
            self._preview_status.setStyleSheet("font-size:10px;")

    # ══ correction runs ═══════════════════════════════════════════════

    def _on_stop_process(self):
        if self._batch_worker and self._batch_worker.isRunning():
            self._batch_worker.stop()

    def _on_batch_progress(self, done, total, msg):
        pct = int(done / total * 100) if total > 0 else 0
        self._proc_pbar.setValue(pct)
        self._proc_status.setText(msg)

    @staticmethod
    def _merge_method_payload(existing, incoming):
        """Replace one correction result without erasing the other one."""
        method = incoming.get("method") if isinstance(incoming, dict) else None
        if method not in ("tophat", "cucim") or not isinstance(existing, dict):
            return incoming
        other = "cucim" if method == "tophat" else "tophat"
        merged = dict(existing)
        for key, value in incoming.items():
            # A single-method worker emits None/default placeholders for the
            # method it did not run. Those placeholders must not erase the
            # already displayed and cached result.
            if not key.startswith(other + "_"):
                merged[key] = value
        has_tophat = merged.get("tophat_disp") is not None
        has_cucim = merged.get("cucim_disp") is not None
        merged["method"] = ("both" if has_tophat and has_cucim
                            else "tophat" if has_tophat else "cucim")
        return merged

    def _on_batch_patch_done(self, ch, p_idx, payload):
        """一个patch计算完成，合并进缓存。"""
        key = (ch, p_idx)
        payload = self._merge_method_payload(self._preview_cache.get(key), payload)
        self._preview_cache[key] = payload
        # 如果当前正在查看这个通道的这个patch，立刻刷新
        if ch == self.current_channel and p_idx == self.current_patch_idx:
            keep_zoom = self._recompute_keeps_zoom(self._last_payload, payload)
            self._last_payload = payload
            self._rebuild_payload_rgb_from(
                payload, ch,
                self._channel_color(self.nucleus_channel),
                self._channel_color(ch))
            self._refresh_preview_display(keep_zoom=keep_zoom)
            self._metrics_original.setText(self._metric_text("Original", payload["original_metrics"]))
            if payload.get("tophat_disp") is not None:
                self._metrics_tophat.setText(self._metric_text("TopHat", payload["tophat_metrics"]))
            else:
                self._metrics_tophat.setText("TopHat    → Not computed")
            if payload.get("cucim_disp") is not None:
                self._metrics_cucim.setText(self._metric_text("cucim", payload["cucim_metrics"]))
            else:
                self._metrics_cucim.setText("cucim     → Not computed")
            self._preview_status.setText(
                f"Preview ready: {ch}  P{p_idx+1}")
            theme.role(self._preview_status, "caption")
            self._preview_status.setStyleSheet("font-size:10px;")

    def _on_batch_channel_done(self, ch):
        """一个通道的所有patches全部计算完成。"""
        # Promote only here, after every patch completed. A canceled partial
        # run may update pixels it actually produced, but must not claim that
        # all current patches are valid for the new parameter.
        self._record_channel_signature(ch)
        self._pending_signatures.pop(ch, None)
        self._set_channel_done(ch)

    def _on_batch_all_done(self):
        self._proc_pbar.setValue(100)
        self._proc_status.setText("✓ All done. Click a channel to view results.")
        theme.role(self._proc_status, "status_success")
        self._proc_status.setStyleSheet("font-size:10px;font-weight:bold;")
        self._btn_stop_process.setEnabled(False)
        self._process_completed = True
        self._params_dirty = False
        # Every row is re-asked, not just the ones that ran: a skipped
        # up-to-date channel and a channel whose run was stopped both have
        # something to say now.
        self._clear_pending_signatures()
        self._refresh_all_channel_states()

    def _on_batch_canceled(self):
        self._proc_status.setText("Stopped.")
        theme.role(self._proc_status, "status_warning")
        self._proc_status.setStyleSheet("font-size:10px;")
        self._btn_stop_process.setEnabled(False)
        self._clear_pending_signatures()

    def _on_batch_error(self, ch, p_idx, msg):
        print(f"[Batch Error] ch={ch} p_idx={p_idx}\n{msg}")
        if ch == "__global__":
            self._proc_status.setText(f"Error (see terminal): {msg[:60]}")
            theme.role(self._proc_status, "status_error")
            self._proc_status.setStyleSheet("font-size:10px;")
            self._btn_stop_process.setEnabled(False)
            self._clear_pending_signatures()

    def _clear_pending_signatures(self):
        """A run ended without delivering: drop what it PROMISED to produce.

        `_pending_signatures` is what makes a row read `computing`; a stop or
        a global failure leaves entries behind that no result will ever
        promote, and the row would spin for the rest of the session. The
        channels that DID finish are unaffected -- `_on_batch_channel_done`
        has already moved theirs into `_computed_signatures`.
        """
        if not self._pending_signatures:
            return
        stalled = list(self._pending_signatures)
        self._pending_signatures.clear()
        for ch in stalled:
            # The row's glyph is DERIVED from this bookkeeping (see
            # `_channel_compute_state`), so clearing the pending entry is
            # what stops the spinner; there is no second place to wipe.
            self._refresh_channel_state(ch)

    # ══ on-demand computing: REMOVED ═════════════════════════════════
    #
    # `_start_ondemand` used to launch a `BatchProcessWorker` whenever an
    # uncomputed channel's row was clicked. It is gone, not merely unwired:
    # a helper whose only job is to start a production run behind the user's
    # back is the exact thing the "a run is something you asked for" rule
    # forbids, and leaving it in the class is an invitation to call it
    # again.
    #
    # `_ondemand_workers` survives as an empty list. It is read by
    # `production_correction_busy` and by teardown, and keeping the reads
    # unconditional is cheaper than proving no worker can ever land there.

    # ══ 从缓存显示结果 ════════════════════════════════════════════════

    def _has_any_cache(self, ch):
        return any(k[0] == ch for k in self._preview_cache)

    def _show_channel_from_cache(self, ch):
        """从缓存里取当前patch的结果并显示。"""
        p_idx = self.current_patch_idx
        payload = self._preview_cache.get((ch, p_idx))
        if payload is None:
            # 找该通道任意一个patch的结果
            for pi in range(len(self.patches)):
                payload = self._preview_cache.get((ch, pi))
                if payload is not None:
                    self.current_patch_idx = pi
                    self._sync_patch_buttons()
                    break
        if payload is None:
            self._preview_status.setText(f"No cached result for {ch}.")
            return
        nc = self._channel_color(self.nucleus_channel)
        mc = self._channel_color(ch)
        self._rebuild_payload_rgb_from(payload, ch, nc, mc)
        self._last_payload = payload
        self._refresh_preview_display(keep_zoom=True)
        self._metrics_original.setText(self._metric_text("Original", payload["original_metrics"]))
        # 直接检查_disp是否None，不依赖method字段
        if payload.get("tophat_disp") is not None:
            self._metrics_tophat.setText(self._metric_text("TopHat", payload["tophat_metrics"]))
        else:
            self._metrics_tophat.setText("TopHat    → Not computed")
        if payload.get("cucim_disp") is not None:
            self._metrics_cucim.setText(self._metric_text("cucim", payload["cucim_metrics"]))
        else:
            self._metrics_cucim.setText("cucim     → Not computed")
        not_computed = []
        if payload.get("tophat_disp") is None: not_computed.append("TopHat")
        if payload.get("cucim_disp")  is None: not_computed.append("cucim")
        status = f"[cache] {ch}  {self._current_patch_label()}"
        if not_computed:
            status += f"  ({', '.join(not_computed)} not computed)"
        self._preview_status.setText(status)
        theme.role(self._preview_status, "status_success")
        self._preview_status.setStyleSheet("font-size:10px;")
        self._update_decision_ui()

    # ══ 切换patch时直接从缓存取 ═══════════════════════════════════════

    def _select_patch(self, idx, *, navigate=True):
        """THE one entry for "the user picked patch `idx`".

        Both ways in reach it: the Pn buttons (`_rebuild_patch_buttons`)
        and the patch list (`_on_patch_selection_changed`). There is no
        second definition of this method any more -- there used to be, up
        beside `_repaint_patch_buttons`, and Python kept only the later
        one, so half of what the class appeared to do on a patch click was
        unreachable.

        A Preview Patch is a NAVIGATION SHORTCUT. Picking one updates the
        selection state -- index, list row, buttons, cached preview, the
        navigator's view rectangle -- and takes THE VIEW THAT IS ON SCREEN to that patch, whichever it
        is (`_navigate_active_view_to_patch`): the three compare panels
        together, or the full image on its own. P1/P2/P3 are the way to a
        place on the slide, and which viewer happens to be showing it is
        not something the user should have to think about.

        `navigate` is False for the one caller that is not a user choice:
        `_rebuild_patch_list` puts a row back after a clear(), which
        arrives here through the same selection signal, and bookkeeping
        must not fly the camera anywhere.
        """
        # Re-entrancy: `setCurrentRow` below re-emits the list's selection
        # signal, which comes straight back here. One pass per choice.
        if getattr(self, "_patch_entry_guard", False):
            return
        self._patch_entry_guard = True
        try:
            self._select_patch_locked(idx, navigate=navigate)
        finally:
            self._patch_entry_guard = False

    def _select_patch_locked(self, idx, *, navigate=True):
        if navigate:
            callback = getattr(self, "roi_for_patch_chosen", None)
            if callback is not None:
                if callback(idx) is False:
                    self._sync_patch_buttons()
                    return
        self.current_patch_idx = idx
        self._patch_selected_idx = idx
        if self._patch_list.count() > idx:
            self._patch_list.setCurrentRow(idx)
        self._sync_patch_buttons()
        # Highlight fix: paint the un-highlight of the old button + highlight of
        # the new one NOW, before any IO below. Otherwise the queued repaint is
        # starved by the synchronous work and both buttons look highlighted.
        self._repaint_patch_buttons()
        self._update_patch_info()
        if self.current_channel and self._has_any_cache(self.current_channel):
            self._show_channel_from_cache(self.current_channel)
        # NO conditioning re-sync on a patch switch either: the workbench reads
        # the whole slide, which the selected patch does not change, and Step0
        # never shows its canvas, so there is no per-patch view to keep.
        # v14.2c: current patch changed → remap the Tissue Navigator view rect.
        self._update_tissue_view_rect()
        # ...and the view that is on screen goes to the patch. Last,
        # because the camera move emits `camera_changed`, which redraws the
        # navigator's rectangle over whatever `_update_tissue_view_rect`
        # just put there -- and the moved viewer's viewport IS the
        # rectangle that rectangle is supposed to be.
        if navigate:
            self._navigate_active_view_to_patch(idx)

    # ── Preview Patch → whichever camera is on screen ────────────────────

    def _navigate_active_view_to_patch(self, idx):
        """Take the view the user is LOOKING AT to patch `idx`. True if it
        moved.

        The one place the choice is made. There are two viewers on this
        page and they are exclusive -- the compare panels and the full
        image are two pages of one stack -- so "go to P2" has exactly one
        meaning at any moment, and it is decided here rather than in each
        of the three UI callbacks that can ask for it (the Pn buttons, the
        patch list, and the Tissue Preview's own selection sync). Those
        three all arrive through the single `_select_patch`, which calls
        this; a fourth entry added later gets the same answer for free.

        Neither branch is anything but a camera move: no channel change, no
        method change, no parameter change, no stack rebuild, no Process,
        no preview worker. Each viewer asks for the tiles of where it lands
        the moment it lands, exactly as a pan or a wheel-zoom does, and the
        picture sharpens block by block.

        With neither viewer on screen this does nothing at all, and says so.
        """
        if self._compare_mode():
            return self._navigate_compare_to_patch(idx)
        return self._navigate_full_image_to_patch(idx)

    def _navigate_full_image_to_patch(self, idx):
        """Fit the full image to patch `idx`. True if the camera moved.

        The full image used to keep its camera when a patch was picked, on
        the reasoning that the whole slide is the landing view and picking
        a patch is not a request to leave it. That is wrong about what the
        Pn buttons ARE: they are the shortcut to a place on the slide, and
        a shortcut that works in one of the two viewers and silently does
        nothing in the other is a button whose meaning depends on a mode
        the user is not looking at.

        `controller.jump_to` is the existing public camera entry -- the one
        a Tissue Preview click already uses -- and it hands the ViewBox a
        level-0 rect, which an aspect-locked box FITS. That is exactly what
        is wanted here: the patch is shown WHOLE, at the full image's own
        aspect ratio, and nothing else about the viewer changes.

        A no-op, moving nothing, whenever the request cannot be honoured:
        no viewer stack (never opened, torn down for a dataset switch, or a
        build that was refused), a camera a production run is holding
        (`suspended`), an index that is not a patch, or a patch that is
        degenerate or off the slide. One early return each, no half-moves.
        """
        if not self._full_image_visible():
            return False
        explore_tab = getattr(self, "_explore_tab", None)
        stack = getattr(explore_tab, "stack", None)
        controller = getattr(stack, "controller", None)
        if controller is None:
            return False
        # A production run owns the camera while it holds it. Moving the
        # viewer under it would fight the run for tiles and leave the badge
        # describing a place the user is no longer at.
        if getattr(controller, "suspended", False):
            return False
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return False
        if not (0 <= idx < len(self.patches)):
            return False
        try:
            y0, y1, x0, x1 = (int(v) for v in self.patches[idx])
        except (TypeError, ValueError):
            return False
        h, w = y1 - y0, x1 - x0
        if h <= 0 or w <= 0:
            return False
        shape = self._slide_shape_l0()
        if shape is not None:
            h0, w0 = shape
            if x0 < 0 or y0 < 0 or x1 > w0 or y1 > h0:
                return False
        controller.jump_to(y0, x0, w, h)
        # The dashed rectangle on the Tissue Preview is the full image's
        # viewport, so it follows it here as it does after any other jump.
        self._update_full_image_view_rect()
        self.publish_camera("step0-patch", jump=True)                     # A7 U5
        return True

    # ── Preview Patch → the compare camera ───────────────────────────────
    #
    # The patch is a place on the slide, and the compare panels are three
    # cameras on that same slide, so "go to P2" is a camera move and
    # nothing else: no Process, no preview worker, no backend rebuild, no
    # cropped array. The panels ask for the tiles of where they land the
    # moment they land, exactly as a pan or a wheel-zoom does, and the
    # picture sharpens block by block.

    # A patch fitted EXACTLY to a panel touches all four edges, and the
    # aspect lock plus a pixel of rounding then puts a sliver of it off the
    # end. The margin is what makes "the patch is entirely visible" true
    # rather than nearly true; it is not a compensation constant -- it is
    # the border the fit is solved with.
    _PATCH_FIT_MARGIN = 0.94

    def _compare_panel_sizes(self):
        """Every compare panel's `(w_px, h_px)` in SCREEN pixels.

        All three, not just the first: they are aspect-locked columns of
        one layout whose widths differ by a pixel or two, and the whole
        point of the fit below is that the patch is inside the SMALLEST of
        them as well as the largest.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        sizes = []
        if strip is not None:
            for i in range(len(getattr(strip, "view_boxes", ()) or ())):
                size = strip.panel_px(i)
                if size is not None:
                    sizes.append(size)
        return sizes or [self._compare_panel_px()]

    def _patch_fit_camera(self, patch):
        """The `(cx, cy, scale)` that shows `patch` WHOLE in every panel.

        `patch` is level-0 `(y0, y1, x0, x1)`, half-open, as `self.patches`
        stores it.

        The centre is the patch's centre. The scale is ONE number for all
        three panels -- screen pixels per level-0 pixel, the same
        measurement `CompareStrip.camera` and `_full_image_scale` make --
        and it is the smallest of each panel's own fit:

            scale = MARGIN * min over panels of min(w_px / pw, h_px / ph)

        Fitting each panel separately would give three different
        magnifications, which is the one thing three compare panels must
        never have: a structure that looks bigger in the TopHat column
        than in the Original column is a correction artefact that isn't
        there. Taking the minimum makes the tightest panel the one that
        decides, so the patch is inside all three.
        """
        try:
            y0, y1, x0, x1 = (float(v) for v in patch)
        except (TypeError, ValueError):
            return None
        pw, ph = x1 - x0, y1 - y0
        if not (pw > 0 and ph > 0 and math.isfinite(pw) and math.isfinite(ph)):
            return None
        shape = self._slide_shape_l0()
        if shape is not None:
            h0, w0 = shape
            if x0 < 0 or y0 < 0 or x1 > w0 or y1 > h0:
                return None
        scale = None
        for w_px, h_px in self._compare_panel_sizes():
            w_px, h_px = float(w_px), float(h_px)
            if not (w_px > 0 and h_px > 0):
                continue
            fit = min(w_px / pw, h_px / ph) * self._PATCH_FIT_MARGIN
            scale = fit if scale is None else min(scale, fit)
        if scale is None or not (scale > 0 and math.isfinite(scale)):
            return None
        return ((x0 + x1) / 2.0, (y0 + y1) / 2.0, scale)

    def _navigate_compare_to_patch(self, idx):
        """Fly the three compare panels to patch `idx`. True if they moved.

        A no-op, moving NOTHING, whenever the request cannot be honoured:
        the full image is the view (the full image keeps its camera --
        selecting a patch is not a request to leave the whole slide), the
        strip was never built, the index is not a patch, or the patch is
        degenerate or off the slide. Every one of those used to be a
        silent half-move; here they are one early return each.
        """
        if not self._compare_mode():
            return False
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is None or not getattr(strip, "built", False):
            return False
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return False
        if not (0 <= idx < len(self.patches)):
            return False
        camera = self._patch_fit_camera(self.patches[idx])
        if camera is None:
            return False
        # Through the strip's own `set_camera` -- the one camera seam --
        # and not the three ViewBoxes directly: it solves each panel's
        # rectangle from that panel's real width and moves each controller
        # through `set_view_rect_l0`, which is what issues the tile
        # requests for where they are going.
        if not self._apply_compare_camera(*camera):
            return False
        self.publish_camera("step0-compare-patch", jump=True)            # A7 U5
        return True

    # ══ Params dirty tracking ════════════════════════════════════════

    def _on_slider_changed(self):
        self._refresh_slider_labels()
        sender = self.sender()
        if sender is self._tophat_slider:
            changed = ("tophat",)
        elif sender is self._cucim_slider:
            changed = ("cucim",)
        else:
            # Stable programmatic entry used by older callers/tests.
            changed = ("tophat", "cucim")

        self._push_params_to_views(changed)
        self._refresh_all_channel_states()
        # A parameter change after a completed run means the stored result for
        # this channel is stale. The row glyph says so; there is no button to
        # relabel, and pressing Enter recomputes it.
        if not (self._process_completed and self.loader and self.patches):
            return
        self._params_dirty = True
        self._refresh_all_channel_states()

    def _push_params_to_views(self, changed):
        """Give the views the global parameters for `changed`, if they use them.

        ONLY THE METHODS THIS CHANNEL IS PREVIEWED WITH. A parameter is a
        number for a method, and a method nobody lit is a method nobody asked
        to see: pushing its number into the views computed a TopHat candidate
        for a channel previewed `cucim` (and the other way round), which is
        work the user did not ask for and a picture they did not choose.

        Called by the spin boxes' own signal AND by the Method popup's Save,
        which needs it explicitly: Save applies the METHOD first, so a number
        that did not change still has to reach the views the new method
        brought into use. Without that, choosing cuCIM and typing a sigma in
        the same visit did nothing until the next Save.
        """
        ch = self.current_channel
        previewed = self._channel_preview_method(ch) if ch else "original"
        allowed = {"both": ("tophat", "cucim"), "tophat": ("tophat",),
                   "cucim": ("cucim",)}.get(previewed, ())
        changed = tuple(m for m in changed if m in allowed)
        if ch and ch != self.nucleus_channel:
            # TWO DIFFERENT QUESTIONS, and they were one.
            #
            # INHERITING the global number into the Per-Channel Decision
            # boxes is for channels that have no override of their own: a
            # local radius is the user's and is never overwritten.
            #
            # REDRAWING is not about inheritance at all. A channel with an
            # override still has to be redrawn when the method it is
            # previewed with changes -- with its own effective parameter,
            # which the views read for themselves. Folding the redraw into
            # the inheritance branch meant a channel with a local radius was
            # never redrawn: the method moved and the panels kept the old
            # picture.
            overrides = self._channel_params.get(ch) or {}
            previous_loading = getattr(self, "_loading_decision", False)
            self._loading_decision = True
            try:
                if "tophat" in changed and "tophat_radius" not in overrides:
                    self._dec_radius.setValue(self._tophat_slider.value())
                if "cucim" in changed and "cucim_sigma" not in overrides:
                    self._dec_sigma.setValue(self._cucim_slider.value())
            finally:
                self._loading_decision = previous_loading

            for method in changed:
                if self._compare_mode():
                    self._sync_compare_params(method=method)
                else:
                    self._sync_full_image_param(method=method)

    def _refresh_slider_labels(self):
        # No-op: the QSpinBox input boxes display their own value now (the old
        # separate value labels were removed when sliders became input boxes).
        # Kept as a stable hook for its existing callers.
        pass

    def _queue_preview(self):
        self._preview_debounce.start(150)

    def _start_preview_compute(self):
        if not self.loader or not self.patches or not self.current_channel:
            return
        if self.current_channel == self.nucleus_channel:
            self._preview_status.setText("The nucleus/DAPI channel is excluded from background correction preview.")
            return
        roi = self.patches[self.current_patch_idx]
        if self._preview_worker is not None and self._preview_worker.isRunning():
            self._preview_worker.stop()
        self._preview_req_id += 1
        req_id = self._preview_req_id
        self._preview_status.setText(
            f"Computing preview for {self.current_channel} on {self._current_patch_label()}…"
        )
        # Preview uses the Per-Channel Decision box's LIVE values (the current
        # channel's tuning), falling back to the global defaults it was seeded with.
        _pv_r = self._dec_radius.value() if hasattr(self, "_dec_radius") else self._tophat_slider.value()
        _pv_s = self._dec_sigma.value() if hasattr(self, "_dec_sigma") else self._cucim_slider.value()
        self._preview_worker = BackgroundPreviewWorker(
            req_id,
            self.loader,
            self.current_channel,
            roi,
            _pv_r,
            _pv_s,
            nucleus_channel=self.nucleus_channel,
        )
        self._preview_worker.job_finished.connect(self._gen_slot(self._on_preview_ready))
        self._preview_worker.error.connect(self._gen_slot(self._on_preview_error))
        self._preview_worker.start()

    def _on_preview_ready(self, req_id, payload):
        if req_id != self._preview_req_id:
            return
        self._preview_cache[(self.current_channel, self.current_patch_idx)] = payload
        keep_zoom = self._recompute_keeps_zoom(self._last_payload, payload)
        self._last_payload = payload
        self._rebuild_payload_rgb_from(
            payload,
            self.current_channel,
            self._channel_color(self.nucleus_channel),
            self._channel_color(self.current_channel),
        )
        self._refresh_preview_display(keep_zoom=keep_zoom)
        self._metrics_original.setText(self._metric_text("Original", payload["original_metrics"]))
        self._metrics_tophat.setText(self._metric_text("TopHat", payload["tophat_metrics"]))
        self._metrics_cucim.setText(self._metric_text("cucim", payload["cucim_metrics"]))
        self._preview_status.setText(
            f"Preview ready for {self.current_channel} on {self._current_patch_label()}."
        )
        theme.role(self._preview_status, "caption")
        self._preview_status.setStyleSheet("font-size:10px;")

    # ══ Patch变化时重新触发（如果通道已有结果）═══════════════════════

    def _on_preview_error(self, req_id, msg):
        if req_id != self._preview_req_id:
            return
        self._preview_status.setText("Preview failed. See terminal for details.")
        print(f"[Step0 Preview Error]\n{msg}")

    @staticmethod
    def _metric_text(name, metrics):
        return f'{name:<10} → SNR: {metrics["snr"]:.2f}  BG-CV: {metrics["bg_cv"]:.2f}'

    def _apply_current_channel_decision(self):
        ch = self.current_channel
        if not ch or ch == self.nucleus_channel:
            return
        decision = self._set_channel_decision(ch, self._current_dec_method())
        # Parameter edits are already recorded per key by
        # `_on_dec_param_changed`. Applying a METHOD must not freeze the other,
        # inherited parameter as a local override.
        self._refresh_channel_row(ch)      # re-derives the row's state too
        self._show_decision_status(ch)

    def _process_current_channel(self, method=None):
        """Recompute one method for one channel across all patches.

        The single entry point for "this one channel, again, with the
        numbers that are in the Per-Channel Decision boxes now", and since
        the Process button went, the only manual one on the page. Enter in a
        parameter box is what reaches it: an explicit request about one
        channel, not a batch.

        Everything a run has to respect lives here and only here: the
        production busy guard, the patch precondition, updating this
        channel's preview cache and signature, registering the pending
        signature, and the release -> watch -> start ordering that hands
        the GPU over from Explore/Compare. Callers do not reimplement any
        of it; they call this.

        Enter passes ``tophat`` for radius or ``cucim`` for sigma. ``both``
        stays accepted for the legacy programmatic Apply path. A single-method
        run preserves the other method's cached pixels and completion evidence.

        WITH NO METHOD NAMED, the channel's PREVIEW method decides -- `both`
        asks for two candidates, `tophat`/`cucim` for one, and `original`
        starts no correction worker at all, because previewing the raw
        channel is not a computation. The FINAL decision is never consulted
        here: what Save publishes does not change what is computed to look
        at, and no run ever writes a decision back.
        """
        ch = self.current_channel
        if not ch or ch == self.nucleus_channel:
            return
        if method is None:
            method = self._channel_preview_method(ch)
        if method == "original":
            # Nothing to compute: the raw channel is what is being previewed.
            # A worker here would be a run the user did not ask for, and its
            # result would claim completion evidence for a method nobody
            # selected.
            return
        if method not in {"tophat", "cucim", "both"}:
            raise ValueError(f"unsupported correction method: {method!r}")
        if not self.patches:
            # The visible tiled viewer was already re-selected by
            # `_on_dec_param_changed`; it computes its current viewport and
            # surrounding tiles without a patch. Do not fall through into the
            # legacy patch-batch worker, and do not claim completion evidence
            # that Save/Process could mistake for an all-patch result.
            label = {"tophat": "TopHat", "cucim": "cuCIM"}.get(
                method, "Correction")
            state = ("saved" if self._channel_is_saved(self.current_channel)
                     else "unsaved until Save")
            self._decision_status.setText(
                f"{label} parameter set ({state}). Current-viewport preview "
                "does not require a patch; patches are optional navigation bookmarks.")
            return
        busy = self.production_correction_busy()
        if busy:
            QMessageBox.information(
                self, "Busy", f"A {busy} run is already in progress.")
            return
        # The triggering edit was persisted by `_on_dec_param_changed`.
        # Dispatch a complete EFFECTIVE pair without materialising inherited
        # globals as per-channel overrides.
        if method == "both":
            self._preview_cache = {
                k: v for k, v in self._preview_cache.items() if k[0] != ch}
            self._computed_channels.discard(ch)
            self._invalidate_channel_signature(ch)
        else:
            # Do not throw away the other method while this one is in flight.
            # Replace any stale pending request, but keep completed evidence;
            # `_record_channel_signature` merges the new half on channel_done.
            self._pending_signatures.pop(ch, None)
        self._pending_signatures[ch] = self._channel_signature(ch, method)
        radius, sigma = self._resolve_channel_params(ch)
        params = {ch: {
            "tophat_radius": radius,
            "cucim_sigma": sigma,
        }}
        self._set_channel_computing(ch)
        # headless (see where it is made): showing it would open it as a
        # window of its own, and nothing ever hides it again
        self._proc_pbar.setValue(0)
        self._btn_stop_process.setEnabled(True)
        self._process_completed = False
        self._batch_worker = BatchProcessWorker(
            self.loader, self.patches, {ch: method}, self.nucleus_channel,
            self._tophat_slider.value(), self._cucim_slider.value(),
            channel_params=params, max_gpu_workers=4,
        )
        self._batch_worker.channel_patch_done.connect(self._gen_slot(self._on_batch_patch_done))
        self._batch_worker.channel_done.connect(self._gen_slot(self._on_batch_channel_done))
        self._batch_worker.all_done.connect(self._gen_slot(self._on_batch_all_done))
        self._batch_worker.progress.connect(self._gen_slot(self._on_batch_progress))
        self._batch_worker.error_signal.connect(self._gen_slot(self._on_batch_error))
        self._batch_worker.canceled.connect(self._gen_slot(self._on_batch_canceled))
        # the engine may keep its picture through this short run (plan §13)
        self._release_explore_for_production("patch background correction", keep_picture=True)
        self._watch_production_worker(self._batch_worker)
        self._batch_worker.start()

    def _build_config(self):
        decisions = {}
        for ch in self._channel_order:
            if ch == self.nucleus_channel:
                continue
            # ALREADY LEGAL BY CONSTRUCTION: `_set_channel_decision` is the
            # only writer and it refuses anything else, so Save no longer
            # turns `both` into `original` behind the user's back -- a
            # correction that made the file disagree with the row. Legacy
            # data is migrated where it is READ.
            d = self._channel_final_decision(ch)
            if not step0_handoff.is_final_correction_decision(d):
                raise ValueError(
                    f"{ch!r} holds {d!r}, which is not a final correction "
                    "decision; refusing to write a config that means "
                    "something else than the page shows.")
            decisions[ch] = d
        # Per-parameter overrides only. Missing keys inherit method_params now
        # and after reload; an equal value is not serialized as a fake override.
        channel_params = {}
        for ch in decisions:
            cp = self._channel_params.get(ch)
            if cp:
                clean = {}
                for name, default in (
                        ("tophat_radius", self._tophat_slider.value()),
                        ("cucim_sigma", self._cucim_slider.value())):
                    if name in cp and int(cp[name]) != int(default):
                        clean[name] = int(cp[name])
                if clean:
                    channel_params[ch] = clean
        return {
            "method_params": {
                "tophat_radius": int(self._tophat_slider.value()),
                "cucim_sigma": int(self._cucim_slider.value()),
            },
            "channel_decisions": decisions,
            "channel_params": channel_params,
            "channel_param_overrides_schema": CHANNEL_PARAM_OVERRIDES_SCHEMA,
        }

    def teardown(self):
        """Explicit cleanup entry point for the page.

        The Explore stack owns worker threads and open file handles; a host
        that closes or replaces this page must be able to release them
        deterministically rather than waiting for Python GC. Idempotent.
        (The tab also tears itself down on the page's `destroyed` signal and
        on `aboutToQuit`, so a host that forgets this call still does not
        leak -- this is the deterministic path, not the only one.)
        """
        self._stop_bg_workers()
        # The compare strip owns a SECOND backend -- its own provider,
        # scheduler, compute and two caches, plus three controllers and
        # twelve worker threads. It is torn down here, on the deterministic
        # path, and not left to the garbage collector: an open TIFF handle
        # and a dozen live threads are not something to hand to a finaliser.
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None:
            strip.teardown()
        explore_tab = getattr(self, "_explore_tab", None)
        if explore_tab is not None:
            explore_tab.teardown()

    # ══ Dataset generation + worker lifetime ══════════════════════════
    #
    # Two independent mechanisms, neither a substitute for the other:
    #
    #   _gen_slot        rejects LATE SIGNALS from a previous dataset's
    #                    workers, so they cannot mutate this page's state.
    #   _stop_bg_workers releases the REAL RESOURCES (threads, GPU, IO) those
    #                    workers still hold.
    #
    # Generation alone would leave threads running against a stale loader;
    # stopping alone would still let already-queued signals land after the
    # switch, because `stop()` is only a flag checked between work units.

    def _gen_slot(self, slot):
        """Bind `slot` to the dataset generation current AT CONNECTION TIME.

        The captured generation lives in the closure -- it is never re-read
        from page state when the signal arrives. That is the whole point: a
        worker created for dataset A carries A's generation for its entire
        life, so once the page commits a switch to B every one of that
        worker's done/error/cancel/progress signals is dropped, including the
        ones Qt had already queued at switch time.

        The worker's own signal protocol is untouched; this is a page-side
        forwarding slot.
        """
        gen = self._dataset_gen

        def forward(*args):
            if gen != self._dataset_gen:
                return
            return slot(*args)

        return forward

    def _live_bg_workers(self):
        """(label, worker, stop_callable) for every worker handle that is a
        real, still-running thread. Finished on-demand workers are pruned
        here -- the list used to only ever grow."""
        live = []
        # The preload SCHEDULER is deliberately absent from this list: it is
        # cancelled by identity (`invalidate`), its results are discarded by
        # generation, and it must never be joined from the GUI thread -- a
        # reader inside the loader cannot be interrupted, so the join is the
        # freeze. `stop()` is requested in `_cancel_preload`.
        batch = getattr(self, "_batch_worker", None)
        if batch is not None and batch.isRunning():
            live.append(("batch", batch, batch.stop))
        kept = []
        for worker in list(getattr(self, "_ondemand_workers", ()) or ()):
            if worker.isRunning():
                kept.append(worker)
                live.append(("ondemand", worker, worker.stop))
        self._ondemand_workers = kept
        preview = getattr(self, "_preview_worker", None)
        if preview is not None and preview.isRunning():
            live.append(("preview", preview, preview.stop))
        return live

    def _stop_bg_workers(self, *, wait_ms=5000):
        """Request a stop on every live worker, then WAIT for the threads.

        "Stop requested" and "thread finished" are different states: every
        worker's stop is a flag checked between work units, so the thread is
        still running (and still touching the loader / the GPU) when stop()
        returns. This method does both halves and reports what did not
        finish, so a caller can refuse to proceed rather than leave a QThread
        destroyed while running.

        The whole-slide correction worker is deliberately NOT stopped here:
        its only save-consistent stop is `stop_after_current_channel`, which
        can take a full channel of a whole slide to observe. Callers that
        must not race it check `production_correction_busy()` first.

        Returns the list of labels still running after the wait (empty ==
        everything released).
        """
        live = self._live_bg_workers()
        for _label, _worker, stop in live:
            try:
                stop()
            except Exception:
                pass
        stuck = []
        for label, worker, _stop in live:
            if not worker.wait(int(wait_ms)):
                stuck.append(label)
                print(f"[step0] worker '{label}' did not finish within "
                      f"{int(wait_ms)} ms after stop")
        # Drop the handles we have released; a stuck thread keeps its handle so
        # nothing destroys a running QThread.
        if getattr(self, "_batch_worker", None) is not None and "batch" not in stuck:
            self._batch_worker = None
        if getattr(self, "_preview_worker", None) is not None and "preview" not in stuck:
            self._preview_worker = None
        if "ondemand" not in stuck:
            self._ondemand_workers = []
        return stuck

    def _unbind_viewers_for_dataset_switch(self):
        """Unbind both viewers from the outgoing dataset, STRIP FIRST.

        The order is a requirement, not a preference. The strip borrows the
        full image stack's overview store, and `ExploreController.teardown`
        shuts that store's reader pool down; unbinding the full image first
        would leave the strip holding a dead pool for as long as it took to
        reach its own teardown.

        Both calls are idempotent, so the one `_reset_dataset_view_state`
        makes afterwards is a no-op.
        """
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None:
            strip.set_dataset(None)
        explore_tab = getattr(self, "_explore_tab", None)
        if explore_tab is not None:
            explore_tab.set_dataset(None)

    def _reset_dataset_view_state(self):
        """Drop every pixel, metric and cache that belongs to the OLD dataset.

        Called on a committed dataset switch, BEFORE anything of the new
        dataset is bound, so nothing of the previous dataset can survive on
        screen -- not even until the first new result arrives.
        """
        self._outside_roi.setChecked(True)
        self._update_hidden_roi_masks([], [])
        self._roi_window_records = {}
        self._saved_roi_windows = {}
        for ch, row in getattr(self, "_channel_rows", {}).items():
            widget = row.get("row_widget")
            if widget is not None:
                widget.set_state("nucleus" if ch == self.nucleus_channel else "unchanged")
        self._intensity_roi_id = None
        self._intensity_roi = None
        self._auto_window_cache.clear()
        wb = getattr(self, "_cond_workbench", None)
        if wb is not None:
            wb._raw.clear()
            wb._raw_range.clear()
        self._install_windows(SHARED_TABLE, {}, user=set(), replace=True)
        self._last_payload = None
        for img in (getattr(self, "_orig_img", None),
                    getattr(self, "_top_img", None),
                    getattr(self, "_cu_img", None)):
            if img is not None:
                img.clear()
        if hasattr(self, "_metrics_original"):
            self._metrics_original.setText("Original  → SNR: —  BG-CV: —")
            self._metrics_tophat.setText("TopHat    → SNR: —  BG-CV: —")
            self._metrics_cucim.setText("cucim     → SNR: —  BG-CV: —")
        if hasattr(self, "_preview_status"):
            self._preview_status.setText(
                "Select a channel and patch ROI to preview background correction."
            )
            theme.role(self._preview_status, "caption")
            self._preview_status.setStyleSheet("font-size:10px;")
        self._preview_cache = {}
        scheduler = getattr(self, "_preload", None)
        if scheduler is not None:
            # Identity, not a join: the reader in the loader right now
            # finishes and its array is discarded by generation.
            scheduler.invalidate(int(self._dataset_gen))
        self._computed_channels = set()
        # The per-channel "what produced this" evidence belongs to the OLD
        # dataset's pixels; channel names repeat across datasets, so keeping it
        # would let Process skip a channel of B that was only ever computed for A.
        self._computed_signatures = {}
        self._pending_signatures = {}
        # This session's batch selection: which channels are ticked and with
        # which method. Channel NAMES repeat across datasets (both slides have
        # a CD3), so keeping this would silently carry A's ticks and methods
        # into B. `_channel_decisions` / `_channel_params` are re-seeded later
        # in the load by _load_existing_config; this one had no owner.
        self._channel_methods = {}
        # Explicit per-channel raw_ome / corrected_zarr override. Keyed by
        # channel name, so B's CD3 would inherit A's forced source and skip
        # auto-detection (_resolve... consults this BEFORE availability on
        # disk). Cleared so B starts from auto-detection again.
        self._channel_source_requests = {}
        # Analysis-region identity + the minted roi_context it belongs to.
        # The signature is (mode, shape) or (mode, first ROI bbox) -- neither
        # mentions the dataset, so B drawing an ROI at A's bbox would REUSE
        # A's roi_context and write B's outputs into A's roi_dir.
        self._roi_context = None
        self._roi_context_sig = None
        self._workspace_saved_sigs = {}
        # The exact remap config path Step0 last wrote; MainWindow hands it to
        # Step1 in preference to re-resolving. It points inside A's output
        # tree, so it must not survive into B.
        self._last_saved_remap_path = ""
        # NOT cleared here: `_channel_colors` is a per-channel-name display
        # preference -- not pixels, not source identity, not an output path.
        # The slide-wide display seed IS per-dataset: a new slide must re-seed
        # -- which it does, its windows and records being its own namespace's.
        self._slide_lowres = {}
        self._shared_pending = None
        self._remerge_draft_on_accept = None
        self._windows_workspace = None
        # The workbench's per-channel params ARE the display mapping and its
        # pixels are the OLD slide's. Two slides of the same panel share every
        # channel NAME, so the workbench cannot tell them apart on its own
        # (its "new dataset" test is name-based, and Step0 now asks it to
        # preserve params across a re-sync). Clear it here, on the one event
        # that really is a new dataset; the load re-syncs it.
        wb = getattr(self, "_cond_workbench", None)
        if wb is not None:
            wb.clear_channel_images()
        # The DAPI layer is per-dataset display state: a new slide starts from
        # the default (off) rather than inheriting the previous slide's switch.
        self._reset_nucleus_layer_default()
        self._process_completed = False
        self._params_dirty = False
        self._preview_req_id = 0
        self._applied_corrected_decisions = {}
        self._incremental_processed = None
        # Both viewers are showing the OLD dataset. They are unbound
        # BEFORE the new loader is bound (`_unbind_viewers_for_dataset_
        # switch`, which the commit path calls first): the previous slide's
        # pixels left on screen under the new slide's name is the worst
        # kind of wrong picture.
        # `_enter_full_image_landing`, at the end of the load, opens the new
        # slide's full image -- the landing state.
        self._full_image_source = "original"
        # The strip holds the PREVIOUS slide's backend: its own provider on
        # that file, three controllers, their tile pools full of that
        # slide's pixels, and two caches keyed by tuples that carry a
        # channel and a method but say nothing about which SLIDE they came
        # from -- keys the new dataset can collide with. `set_dataset` tears
        # the whole thing down when the path changes, before anything is
        # bound to the new one: the old slide's pixels under the new slide's
        # name is the worst kind of wrong picture.
        strip = getattr(self, "_compare_strip_widget", None)
        if strip is not None:
            strip.set_dataset(None)
        self._compare_opened = False
        self._compare_entry_full_camera = None
        # ...and the panels' entry reading with it: a new slide's panels
        # must never be judged "unmoved" against the old slide's.
        self._compare_entry_panel_camera = None
        # True while the full image is behind the channel the page is on,
        # because compare mode was up when the row changed. See
        # `_sync_full_image_to_channel`.
        self._full_image_channel_stale = False
        if getattr(self, "_view_area", None) is not None:
            self._set_compare_mode(False)

        self._refresh_all_channel_states()

    # (#5) The standalone "Run BG correction" preview-batch handlers
    # (_on_start_bg_correction / _bg_run_next / _finish_bg_start) were removed
    # with that button; the BG-tab Save (_save_and_continue) is the single
    # entry that runs correction + writes outputs + the handoff.

    # ── workspaces: open an existing one (block A6 W1) ────────────────

    def _workspace_rows(self, found):
        """Block RM (§5, §9): one row per workspace (ROI), newest first, each
        followed by a row per Step0 result (correct run) of it, newest first,
        that can be deleted with its ×. Rows: (workspace, None, tag) and
        (workspace, None, tag, correct run folder)."""
        rows = []
        for ws in found:
            editing = ""
            published = step0_handoff.published_handoff(ws.step0_dir)
            if published is not None and published[2]:
                editing = os.path.dirname(published[2])
            tag = run_store.display_name(editing) if run_store.is_done(editing) else ""
            rows.append((ws, None, tag))
            for run in reversed(run_store.list_runs(ws.workspace_dir, "correct")):
                same = os.path.abspath(run) == os.path.abspath(editing or ".")
                rows.append((ws, None, "editing" if same else "", run))
        return rows

    @staticmethod
    def _row_text(row):
        if len(row) > 3 and row[3]:
            return f"      Step0 result  {run_store.display_name(row[3])}"
        return row[0].label()

    def _rm_rows_again(self):
        try:
            _sid, found = workspace_session.find_workspaces(self.output_dir, self.ome_path)
        except Exception:                             # noqa: BLE001
            return []
        return self._workspace_rows(found)

    def _choose_workspace(self, rows):
        """Several rows (user rulings 2b, DV §3.6, DV-D): the user picks one,
        or starts a new workspace. Each row is a workspace + data version +
        segmentation run, the version right-aligned at its end in the style
        of Step3's run list, a × at its start that deletes it (DV-D). A seam:
        tests answer directly. Returns a row or None."""
        from ..step3_mask_bar import TAG_ROLE, CLOSE_ROLE, TaggedItemDelegate
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Open a workspace")
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel(
            "This project already has workspaces of this slide.\n"
            "Save writes into the one you open; Save \u25be \u203a Save as new "
            "workspace makes another. Each workspace (region) opens as it was "
            "last left; below it, its Step0 results -- \u00d7 deletes one and "
            "every result made from it (into the project's trash for 30 days)."))
        lst = QtWidgets.QListWidget()
        delegate = TaggedItemDelegate(lst)
        lst.setItemDelegate(delegate)
        lay.addWidget(lst)
        state = {"rows": list(rows)}

        def _fill():
            lst.clear()
            for row in state["rows"]:
                item = QtWidgets.QListWidgetItem(self._row_text(row))
                item.setData(TAG_ROLE, row[2])
                # Block RM (§9, user ruling 2026-10-03): a Step0 result's row
                # has the DV × -- it and everything made from it go.
                item.setData(CLOSE_ROLE, len(row) > 3 and bool(row[3]))
                item.setToolTip(f"{self._row_text(row)}  \u2014  {row[2]}")
                lst.addItem(item)
            lst.addItem("Start a new workspace (open none)")
            lst.setCurrentRow(self._default_row_index(state["rows"]))

        box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        def _closed(index):
            if not 0 <= index < len(state["rows"]) or len(state["rows"][index]) < 4:
                return
            delete = getattr(self, "delete_run", None)
            if callable(delete) and delete(state["rows"][index][3], dlg):
                state["rows"] = self._rm_rows_again()
                _fill()
        delegate.close_clicked.connect(_closed)
        lst.itemDoubleClicked.connect(lambda _i: dlg.accept())
        lay.addWidget(box)
        _fill()
        dlg.resize(760, 380)
        accepted = dlg.exec() == QtWidgets.QDialog.Accepted
        if "chosen" in state:
            return state["chosen"]
        if not accepted:
            return None
        row = lst.currentRow()
        return state["rows"][row] if 0 <= row < len(state["rows"]) else None

    @staticmethod
    def _default_row_index(rows):
        """The row the chooser preselects (Enter opens it): the newest
        workspace (block RM)."""
        return 0

    def _rm_old_project_refused(self, parent=None):
        """Block RM (§11): a project written before block RM is not opened
        and not written; the user is asked to choose another output folder.
        Its files are left as they are."""
        old = workspace_session.old_layout_workspaces(self.output_dir) \
            if self.output_dir else []
        if not old:
            return False
        print(f"[Workspace] {self.output_dir} was written by an earlier version "
              f"({len(old)} workspace(s)); not opened, not written")
        QMessageBox.warning(
            parent or self, "Not a project of this version",
            "The output folder holds a project written by an earlier version "
            "of this program, which this version does not open.\n\n"
            f"{self.output_dir}\n\n"
            "Choose another output folder. Nothing in this one was changed.")
        return True

    def _rm_purge_trash(self):
        """Trash entries deleted more than 30 days ago are removed in the
        background (block DV-D §6, kept)."""
        from ...utils import trash
        project = self.output_dir
        if not project or not os.path.isdir(os.path.join(project, trash.TRASH_DIR)):
            return

        def _purge():
            try:
                removed = trash.purge(project)
                if removed:
                    print(f"[Trash] removed after 30 days: {removed}")
            except Exception as exc:                  # noqa: BLE001
                print(f"[Trash] purge failed: {exc}")
        import threading
        threading.Thread(target=_purge, name="trash-purge", daemon=True).start()

    def _open_existing_workspace(self):
        """Find this slide's workspaces in the output directory's project
        and open one: its region, patches, channel decisions, parameters and
        Intensity come back, so an unchanged Save says "No changes"."""
        self._workspace_handoff_pending = None
        if self._rm_old_project_refused():
            return None
        self._rm_purge_trash()
        try:
            _sid, found = workspace_session.find_workspaces(self.output_dir, self.ome_path)
        except Exception as exc:                      # noqa: BLE001 -- never blocks a Load
            print(f"[Workspace] project not read ({type(exc).__name__}: {exc})")
            return None
        if not found:
            return None
        rows = self._workspace_rows(found)
        # User ruling 2026-10-03 (option a): the chooser is shown even for one
        # row; the row is preselected -- Enter opens it.
        chosen = self._choose_workspace(rows)
        if chosen is None:
            print("[Workspace] no workspace opened; the first Save makes a new one")
            return None
        # (a test may answer with the workspace alone)
        ws = chosen[0] if isinstance(chosen, tuple) else chosen
        try:
            self._restore_workspace(ws)
        except Exception as exc:                      # noqa: BLE001
            # A workspace that cannot be read back is not half-opened.
            if str(exc) == "ROIs cannot overlap. This workspace was not opened.":
                QMessageBox.warning(self, "Workspace", str(exc))
            print(f"[Workspace] {ws.workspace_id} could not be opened "
                  f"({type(exc).__name__}: {exc}); the first Save makes a new one")
            self._roi_context = None
            self._roi_context_sig = None
            self._workspace_saved_sigs = {}
            self._workspace_handoff_pending = None
            return None
        print(f"[Workspace] opened {ws.workspace_id} ({ws.display_name}); "
              f"Save writes into it")
        return ws

    def _announce_opened_workspace(self):
        """Hand the opened workspace's committed handoff to the window --
        the same signal a Save sends, with nothing rewritten."""
        pending, self._workspace_handoff_pending = (
            getattr(self, "_workspace_handoff_pending", None), None)
        if pending is None:
            return False
        config, rois, decisions, manifest, zarr_path, loaded = pending
        payload = self._handoff_payload(config, rois, decisions, manifest, zarr_path)
        # The window restores Step1 automatically from the workspace's
        # session.json (block RM §6).
        payload["opened_workspace"] = True
        self.step0_complete.emit(payload)
        print(f"[Workspace] announced the committed handoff of "
              f"{manifest.get('roi_id', '')} (nothing rewritten)")
        return True

    def _restore_workspace(self, ws):
        published = step0_handoff.published_handoff(ws.step0_dir)
        if published is None:
            raise ValueError("no committed Step0 result")
        _dir, _manifest_path, zarr_path, config, manifest = published
        try:
            manifest_revision = int(manifest.get("geometry_revision") or 0)
        except (TypeError, ValueError):
            raise ValueError("invalid geometry revision") from None
        if manifest_revision < 0:
            raise ValueError("invalid geometry revision")
        roi_path, patch_path = step0_handoff.manifest_geometry_paths(manifest, ws.step0_dir)
        saved_rois = workspace_session._load(roi_path)
        saved_patches = workspace_session._load(patch_path)
        geometry_loaded = isinstance(saved_rois, list) and isinstance(saved_patches, list)
        saved_rois = saved_rois or []
        saved_patches = saved_patches or []
        full = (manifest.get("analysis_region_type") == "full_wsi"
                or ws.region_type == "full_wsi")
        if not full and roi_group_overlaps(saved_rois):
            raise ValueError("ROIs cannot overlap. This workspace was not opened.")
        # Block RM (§4): a run folder without .done never finished (a Save or
        # Generate that was cancelled, failed or killed): it goes now -- but
        # not while a job of this program may be writing one.
        blocker = getattr(self, "deletion_blocker", None)
        busy = blocker() if callable(blocker) else None
        if busy:
            print(f"[Workspace] unfinished run folders are left for now ({busy})")
        else:
            removed = run_store.cleanup_incomplete(ws.workspace_dir)
            if removed:
                print(f"[Workspace] removed unfinished run folders: {removed}")
            # a Save in place that a crash interrupted: finished or undone
            for run_dir in run_store.list_runs(ws.workspace_dir, "correct"):
                if product_swap.recover(run_dir):
                    print(f"[Workspace] interrupted Save repaired: {run_dir}")
        # §9: viewing / editing pointers to runs that are gone go back to nothing.
        reset = run_store.validate_session(ws.workspace_dir)
        if reset:
            print(f"[Workspace] session pointers reset (their runs are gone): {reset}")
        # The region and the patches, on every overview and in the model --
        # never through the edit path, which would write them back.
        rois = [] if full else [{k: v for k, v in r.items() if k != "polygon_display"}
                                for r in saved_rois if isinstance(r, dict)]
        from .roi_context_model import patch_from_record
        patches = [patch_from_record(p) for p in saved_patches if isinstance(p, dict)]
        self._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        for panel in self._registered_roi_overviews():
            panel.set_rois_and_patches(list(self._roi_model.rois),
                                       list(self._roi_model.patches), False)
        self._feed_popup_from_model()
        self._on_patches_changed(list(self._roi_model.patches))
        restored_gen = int(self._dataset_gen)
        restored_revision = self.adopt_published_geometry_revision(manifest)

        # The workspace Save writes, and the region it was saved with.
        self._roi_context = workspace_session.open_context(ws)
        cur = [self._full_wsi_roi()] if self._is_full_wsi_mode() else list(
            self.overview.get_rois() if self.overview else self.rois)
        self._roi_context_sig = self._roi_context_signature(cur)

        # Decisions and parameters (user ruling 2026-10-02); block RM §6: the
        # workspace's Step0 draft, when it was edited against this correct
        # run, is shown instead of the saved configuration (which stays what
        # the handoff and Save compare against).
        # The nucleus channel an Apply settings gave this workspace (v17L)
        # comes first: the decisions below leave the nucleus out.
        applied = run_store.load_session(ws.workspace_dir).get("applied_settings") or {}
        if applied.get("nucleus") in self._channel_order:
            self._set_nucleus_channel(applied["nucleus"])
        draft = self._rm_step0_draft(ws)
        shown = (draft or {}).get("correction_config") or config
        self._apply_correction_config_to_ui(shown)
        unsaved = self._unsaved_channels(shown, config) if draft else []
        if unsaved:
            # after the open has finished drawing (user ruling 2026-10-31)
            QTimer.singleShot(0, lambda rows=unsaved: self._warn_unsaved_draft(rows))

        # What the workspace already holds corrected counts as computed.
        sigs, _bboxes = read_corrected_zarr_state(zarr_path)
        self._workspace_saved_sigs = dict(sigs)
        # The SAVED decisions say which channels the run holds corrected (a
        # restored draft may say otherwise until it is saved).
        corrected = {ch: step0_handoff.migrate_correction_decision(m)
                     for ch, m in ((config or {}).get("channel_decisions") or {}).items()
                     if step0_handoff.migrate_correction_decision(m) in ("tophat", "cucim")
                     and ch in self._channel_order and ch != self.nucleus_channel}
        if corrected and os.path.isdir(zarr_path):
            self._apply_corrected_store(zarr_path, corrected)

        self._restore_workspace_windows(ws, draft)
        self._remerge_draft_on_accept = draft if draft is not None else {}
        self._rm_after_restore(ws, config, manifest, saved_rois, _manifest_path,
                               zarr_path, corrected)
        # Only a completed restore of the still-current, unedited published
        # geometry can confirm the existing worker's baseline.
        worker = getattr(self, "_geometry_persist_worker", None)
        if (worker is not None and geometry_loaded
                and self._dataset_gen == restored_gen
                and self._geometry_revision == restored_revision == manifest_revision):
            # The same file comparison the worker uses: the geometry on screen
            # must be exactly the published one (a restore can differ from it).
            try:
                rois = self._standard_rois()
                same = step0_handoff.geometry_matches(
                    ws.step0_dir, rois, self._standard_patches(rois))
            except Exception:                               # noqa: BLE001
                same = False
            if same:
                worker.adopt_authoritative_publish(restored_gen, manifest_revision)

    def _apply_correction_config_to_ui(self, config):
        """Sliders, per-channel parameters and decisions from `config`."""
        mp = (config or {}).get("method_params") or {}
        for slider, key, default in ((self._tophat_slider, "tophat_radius",
                                      TOPHAT_RADIUS_DEFAULT),
                                     (self._cucim_slider, "cucim_sigma",
                                      CUCIM_SIGMA_DEFAULT)):
            slider.blockSignals(True)
            slider.setValue(int(mp.get(key, default)))
            slider.blockSignals(False)
        self._channel_params = {}
        for ch, raw in ((config or {}).get("channel_params") or {}).items():
            clean = {name: int(raw[name]) for name in ("tophat_radius", "cucim_sigma")
                     if name in (raw or {})}
            if clean:
                self._channel_params[ch] = clean
        self._channel_decisions.clear()
        for ch, method in ((config or {}).get("channel_decisions") or {}).items():
            if ch in self._channel_order and ch != self.nucleus_channel:
                self._set_channel_decision(
                    ch, step0_handoff.migrate_correction_decision(method))
        self._refresh_slider_labels()
        self._update_decision_ui()
        self._refresh_all_channel_states()

    # ── settings reuse (v17L) ─────────────────────────────────────────

    def export_settings(self):
        """Step0's parts of a settings file as they are on screen now, unsaved
        edits included; a part nobody set is left out."""
        config = self._build_config()
        saved = self._saved_correction_config() is not None
        out = {}
        if (saved or config["channel_params"]
                or any(d != "original" for d in config["channel_decisions"].values())
                or config["method_params"] != {"tophat_radius": TOPHAT_RADIUS_DEFAULT,
                                               "cucim_sigma": CUCIM_SIGMA_DEFAULT}):
            out["correction"] = {k: config[k] for k in
                                 ("method_params", "channel_decisions", "channel_params")}
        records = self._records(SHARED_TABLE)
        windows = {ch: {"min": p["min"], "max": p["max"], "gamma": p["gamma"]}
                   for ch, p in window_tables.export(records).items()
                   if ch in self._channel_order
                   and (window_tables.is_user(records, ch) or not window_tables.is_placeholder(p))}
        if windows and (saved or records["user_adjusted"]):
            out["intensity"] = windows
        return out

    def apply_settings(self, parts, nucleus="", colors=None):
        """Fill Step0 from settings already checked and mapped to this slide.
        Nothing is computed: the correction still waits for Save."""
        if nucleus:
            self._set_nucleus_channel(nucleus)
        if colors:
            self.display.state.adopt_colors(colors, origin="settings")
        if "correction" in parts:
            self._apply_correction_config_to_ui(parts["correction"])
            self._dec_param_applied = None
            if self._compare_mode():
                self._sync_compare_params()
            else:
                self._sync_full_image_param()
        if "intensity" in parts:
            self._install_windows(SHARED_TABLE, parts["intensity"], user=True)
            self._refresh_all_channel_states()

    def _set_nucleus_channel(self, channel):
        """Make `channel` this slide's nucleus; the views built around the
        previous one are built again where they were."""
        old = self.nucleus_channel
        if channel == old:
            return
        if self._compare_mode():
            self._exit_compare_mode()
        state = self.display.state
        shown = self._nucleus_layer_visible()
        self.nucleus_channel = channel
        self._nuc_color = self._channel_color(channel)
        self._channel_decisions.pop(channel, None)
        self._channel_params.pop(channel, None)
        self._roi_model.adopt(nucleus_channel=channel)
        for panel in self._registered_roi_overviews():
            panel.nuc_ch = channel
        window = state.mapping(channel)
        if window is not None:
            state.adopt_mappings({(channel, True): window}, origin="settings")
        state.set_display_visible(channel, shown, origin="settings")
        state.set_display_visible(old, False, origin="settings")
        self._rebuild_channel_list()
        self._update_decision_ui()
        tab = getattr(self, "_explore_tab", None)
        if tab is not None and tab.stack is not None:
            rect = self._full_image_view_rect_l0()
            self._unbind_viewers_for_dataset_switch()
            tab.set_dataset(self.ome_path)
            self._show_full_image()
            if rect is not None:
                self._apply_full_image_view_rect(rect)

    def _rm_after_restore(self, ws, config, manifest, saved_rois, _manifest_path,
                          zarr_path, corrected):
        workspace_session.mark_active(ws)
        self._load_status.setText(self._project_status_text())
        # Announced at the END of the load, after `dataset_committed` (whose
        # handler discards the window's Step1 state): the workspace's own
        # committed handoff, unchanged, so Step1 can be entered without a
        # Save that would change nothing.
        decisions = dict(manifest.get("corrected_decisions") or corrected)
        loaded = ""
        self._workspace_handoff_pending = (config, list(saved_rois), decisions,
                                           dict(manifest, step0_roi_result_path=_manifest_path),
                                           zarr_path, loaded)

    @staticmethod
    def _step0_conditioning_config_path_for(ws):
        return os.path.join(ws.step0_dir, "step0_channel_remap.json")

    _INTENSITY_KEYS = ("enabled", "min", "max", "brightness", "contrast",
                       "gamma", "opacity", "weight", "auto")

    def adopt_intensity(self, params_by_channel, origin="", candidates_only=False):
        """Fill missing windows from validated committed settings."""
        self._apply_workspace_intensity()
        state = self.display.state
        records = self._records(SHARED_TABLE)
        names = set(self._conditioning_channels())
        fill = {str(ch): p for ch, p in (params_by_channel or {}).items()
                if ch in names and isinstance(p, dict)
                and window_tables.get(records, ch) is None
                and state.mapping(ch) is None
                and (ch != self.nucleus_channel or state.mapping(ch, nucleus=True) is None)
                and not self._is_stored_placeholder(p)}
        if candidates_only:
            return fill
        if not fill:
            return False
        installed = self._install_windows(SHARED_TABLE, fill, user=False)
        return bool(installed)

    def _apply_workspace_intensity(self):
        """Install a pending complete workspace replacement once bound."""
        pending = self._shared_pending
        if pending is None:
            return False
        state = getattr(getattr(self, "display", None), "state", None)
        if state is None:
            return False
        if state.binding() is None:
            ensure = getattr(self.display, "_ensure_binding", None)
            if callable(ensure):
                ensure()
            if state.binding() is None:
                return False
        params, typed = pending
        self._install_windows(SHARED_TABLE, params, user=typed, replace=True)
        self._shared_pending = None
        return True

    def _restore_workspace_windows(self, ws, draft=None):
        """Replace the workspace's ROI records with its saved and draft windows."""
        self._windows_workspace = None
        try:
            path = (self._step0_conditioning_config_path_for(ws) if hasattr(ws, "step0_dir")
                    else self._step0_conditioning_config_path())
            saved = load_channel_remap_config(path).get("rois") or {}
        except (ValueError, OSError):
            saved = {}
        self._saved_roi_windows = self._saved_window_snapshot(saved)
        path = getattr(ws, "workspace_dir", ws)
        try:
            sess = run_store.load_session(path)
        except (OSError, ValueError):
            sess = {}
        raw = (sess.get("drafts") or {}).get("shared_windows") or {}
        run = (sess.get("editing") or {}).get("correct_run")
        drafts = raw.get("rois", {}) if (raw.get("edited_against") or {}).get("correct_run") == run else {}
        records = {rid: {"params": dict(entry.get("channels") or {}), "user_adjusted": set()}
                   for rid, entry in saved.items()}
        for rid, entry in drafts.items():
            record = records.setdefault(rid, {"params": {}, "user_adjusted": set()})
            record["params"].update(entry.get("params") or {})
            record["user_adjusted"].update(entry.get("user_adjusted") or ())
        self._roi_window_records = records
        active = next((records[rid] for rid in drafts if rid in records),
                      next(iter(records.values()), {}))
        self._remerge_draft_on_accept = None
        self._shared_pending = (active.get("params", {}), active.get("user_adjusted", set()))
        self._apply_workspace_intensity()
        self._restore_editor_windows(seed_missing=self.intensity_roi_key() is not None)
        self._refresh_all_channel_states()

    def _put_shared_windows_draft(self, sess, records, run):
        return run_store.put_draft(sess, "shared_windows", {
            "edited_against": {"correct_run": run}, "unified": True,
            "rois": {rid: {"params": window_tables.export(records, keys=self._INTENSITY_KEYS),
                           "user_adjusted": sorted(records["user_adjusted"])}
                     for rid, _ in self._intensity_save_rois()}})

    def rm_save_shared_windows(self, failures=None, migration_only=False):
        """Persist the unified draft and remove the old active field atomically."""
        ws = (self._roi_context or {}).get("roi_dir")
        if not ws or not os.path.isfile(os.path.join(ws, "roi_manifest.json")):
            return False
        if not self._windows_workspace or os.path.abspath(ws) != os.path.abspath(self._windows_workspace[0]):
            return False
        state = getattr(getattr(self, "display", None), "state", None)
        if (self._shared_pending is not None or self._remerge_draft_on_accept is not None
                or state is None or state.binding() is None):
            return False
        try:
            records = self._records(SHARED_TABLE)
            sess = run_store.load_session(ws)
            run = (sess.get("editing") or {}).get("correct_run")
            if not run or run != self._windows_workspace[1]:
                return False
            previous = (sess.get("drafts") or {}).get("shared_windows") or {}
            if migration_only and previous.get("unified") is not True:
                names = set(self._conditioning_channels())
                valid = len(names.intersection(records["params"]))
                print(f"[Intensity] channels={len(names)} valid={valid} missing={len(names)-valid}")
            if (migration_only and previous.get("unified") is True
                    and (previous.get("edited_against") or {}).get("correct_run") == run):
                return True
            sess = self._put_shared_windows_draft(sess, records, run)
            step0 = (sess.get("drafts") or {}).get("step0")
            if isinstance(step0, dict) and step0.get("edited_against") == sess.get("editing"):
                step0.pop("intensity", None)
            run_store.save_session(ws, sess)
            if not previous.get("unified"):
                print("[Intensity] unified draft saved")
        except Exception as exc:
            error_hook.report(exc, "shared Intensity not saved")
            if failures is not None:
                failures.append("the shared Intensity windows")
            return False
        return True

    # ── workspaces: Save / Save as (block A6 W2, W3) ──────────────────

    def _set_save_enabled(self, on):
        self._btn_continue.setEnabled(bool(on))
        menu = self.__dict__.get("_btn_save_menu")
        if menu is not None:
            menu.setEnabled(bool(on))
        if "_roi_list" in self.__dict__:
            self._apply_navigator_edit_policy()
            if on:
                panel = self._drawing_overview()
                if panel.hint.text() == "ROI rename is unavailable while Save is running.":
                    panel._refresh_hint()

    def _save_as_new_workspace(self):
        """Save into a new workspace whatever the current one is."""
        self._save_as_requested = True
        try:
            self._save_and_continue()
        finally:
            self._save_as_requested = False

    def _main_window_holding_this_page(self):
        """The QMainWindow whose content holds this page, or None."""
        host = self.window()
        if not isinstance(host, QtWidgets.QMainWindow):
            return None
        central = host.centralWidget()
        return host if central is not None and central.isAncestorOf(self) else None

    def _ask_holding_the_main_window(self, box):
        """Ask a Save question and wait for the answer; the button clicked,
        or None (closed unanswered).

        User ruling 2026-11-15 (Windows acceptance, choice B): the question
        holds the main window but NOT the floating Tissue Navigator, which
        stays movable, minimizable and closable. A modal box cannot do that:
        the navigator is a child window of the main window, so any modality
        that holds the main window holds it too. So the box is not modal;
        the main window's content is disabled and its close refused until
        the answer. The navigator's ROI and patch edits are switched off
        meanwhile: Save writes the geometry on screen when it publishes, so
        the region asked about must be the region saved. A page outside a
        main window asks modally, as before."""
        from ...qt import is_deleted
        host = self._main_window_holding_this_page()
        if host is None:
            box.exec()
            return box.clickedButton()
        central = host.centralWidget()
        held = [w for w in (central, host.menuBar()) if w is not None]
        was = [w.isEnabled() for w in held]

        class _RefuseClose(QtCore.QObject):
            def eventFilter(self, obj, event):
                if event.type() == QtCore.QEvent.Close:
                    event.ignore()
                    return True
                return False

        guard = _RefuseClose(host)
        host.installEventFilter(guard)
        policy = self.navigator_edit_policy()
        self.set_navigator_edit_policy(roi_policy="read_only", patch_editable=False)
        box.setParent(host, box.windowFlags())
        box.setWindowModality(Qt.NonModal)
        loop = QtCore.QEventLoop()
        box.finished.connect(loop.quit)
        box.destroyed.connect(loop.quit)
        for w in held:
            w.setEnabled(False)
        try:
            box.show()
            box.raise_()
            box.activateWindow()
            loop.exec()
        finally:
            if not is_deleted(host):
                host.removeEventFilter(guard)
                guard.deleteLater()
            for w, on in zip(held, was):
                if not is_deleted(w):
                    w.setEnabled(on)
            if not is_deleted(self):
                self.set_navigator_edit_policy(
                    roi_policy=policy.get("roi_policy", "full"),
                    patch_editable=policy.get("patch_editable", True))
        if is_deleted(box):
            return None
        clicked = box.clickedButton()
        box.deleteLater()
        return clicked

    def _ask_region_changed(self):
        """The analysis region differs from the current workspace's (user
        ruling 3a): suggest Save as, let the user overwrite.
        `save_as` / `overwrite` / `cancel`."""
        ctx = self._roi_context or {}
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Analysis region changed")
        box.setText(
            f"The analysis region is not the one workspace "
            f"{ctx.get('roi_id', '')} was saved with.\n\n"
            "Saving it as a NEW workspace is recommended: the current one and "
            "every later step made from it stay as they are.\n\n"
            "Overwriting rewrites this workspace's Step0 results for the new "
            "region; its later steps were made for the old one.")
        save_as = box.addButton("Save as new workspace", QMessageBox.AcceptRole)
        overwrite = box.addButton("Overwrite this workspace", QMessageBox.DestructiveRole)
        box.addButton(QMessageBox.Cancel)
        box.setDefaultButton(save_as)
        clicked = self._ask_holding_the_main_window(box)
        if clicked is save_as:
            return "save_as"
        if clicked is overwrite:
            return "overwrite"
        return "cancel"

    # ── runs: the correct run a Save writes (block RM §5) ───────────────

    def _rm_base_corrected_path(self):
        """The corrected zarr of the workspace's correct run -- the one the
        published handoff names, else the newest finished one -- or "" when
        this workspace has none yet."""
        published = self._published_handoff()
        ws = (self._roi_context or {}).get("roi_dir")
        if not ws:
            # Outside a workspace (no runs/): the step0 folder's product, in
            # place, as before data versions.
            step0_dir = ((self._roi_context or {}).get("step_dirs") or {}).get("step0") \
                or self.output_dir
            return os.path.join(step0_dir, "corrected_channels.zarr")
        run_dir = os.path.dirname(published[2]) if published is not None and published[2] else ""
        if (not run_dir or run_store.kind_of(run_dir) != "correct"
                or not run_store.is_done(run_dir)
                or os.path.abspath(run_store.roi_dir_of(run_dir)) != os.path.abspath(ws)):
            # The handoff names none (or one that is gone): the newest
            # finished correct run of the workspace is its product.
            run_dir = run_store.latest_run(ws, "correct")
            if not run_dir:
                return ""
        return os.path.join(run_dir, "corrected_channels.zarr")

    @staticmethod
    def _rm_sigs(sigs):
        """Per-channel save signatures as JSON keeps them (tuples -> lists)."""
        return json.loads(json.dumps(dict(sigs or {}), default=str))

    def _rm_base_sigs(self, base_path):
        """What the base correct run froze: {channel: signature}."""
        if not base_path:
            return {}
        # (block CG: a run frozen before the implementation field existed is
        # read in today's 6-field form)
        from ...core.bg_correction import normalize_save_signature
        saved = run_store.read_params(os.path.dirname(base_path)).get("corrected") or {}
        return self._rm_sigs({ch: normalize_save_signature(sig)
                              for ch, sig in saved.items()})

    def _rm_new_correct_run(self):
        """A new, unpublished correct run; returns the corrected zarr path in
        it. Only for a workspace that has no product yet: a Save rewrites
        the one it has (docs/v17_save_inplace_step1_ahead_plan.md)."""
        ws = (self._roi_context or {}).get("roi_dir")
        if not ws:
            return self._rm_base_corrected_path()      # in place, no runs
        # not an end of THIS Save: its kept settings stay kept (plan §3.5)
        self._rm_discard_pending("superseded by a new Save", settings=False)
        run_dir = run_store.new_run(ws, "correct")
        self._rm_pending_run = run_dir
        print(f"[Step0] new correct run {os.path.basename(run_dir)}")
        return os.path.join(run_dir, "corrected_channels.zarr")

    def _rm_prepare_save(self, base_path, release, then):
        """Block CS P2: what a Save must finish BEFORE it starts -- the
        viewer's hand-off (`release` = its reason) -- happens off the GUI
        thread. The window stays responsive, the progress dialog says what
        is being waited for, and `then(zarr_path)` runs on the GUI thread
        once it is done. Cancel (or an error, or a dataset switch) discards
        a new unpublished run and gives the viewer back. A hand-off still in
        progress is never a reason to start. `base_path` is the product
        rewritten in place; "" makes a new correct run."""
        try:
            zarr_path = base_path or self._rm_new_correct_run()
        except Exception:
            self._rm_discard_pending("the correct run could not be created")
            raise
        if not release:
            # Nothing slow to wait for: done here, as before.
            then(zarr_path)
            return
        prep = {"cancel": False}
        self._save_prep = prep
        self._set_save_enabled(False)
        self._btn_load.setEnabled(False)
        # The viewer is asked to stop FIRST (it returns at once; the waiting
        # is done off this thread), so nothing new starts on it meanwhile.
        try:
            ready, timings = self._begin_release_explore_for_production(
                release, cancelled=lambda: prep["cancel"])
        except Exception:
            # No hand-off, no run: nothing of this Save stays behind.
            self._save_prep = None
            self._rm_discard_pending("the viewer could not be handed off")
            self._set_save_enabled(True)
            self._btn_load.setEnabled(True)
            raise
        dialog = _WsiCorrectionProgressDialog(self)
        self._wsi_dialog = dialog
        dialog.cancel_requested.connect(lambda: prep.__setitem__("cancel", True))
        dialog.set_progress(0, "Preparing: waiting for the preview to stop\u2026", None)
        dialog.show()
        gen = self._dataset_gen
        t0 = time.perf_counter()
        timer = QTimer(self)
        timer.setInterval(50)

        def poll():
            if gen != self._dataset_gen:
                # Another dataset: this Save is over (its viewer is gone with
                # the old dataset, so nothing is resumed).
                prep["cancel"] = True
                timer.stop()
                self._save_prep = None
                self._rm_discard_pending("another dataset was loaded")
                dialog.allow_close()
                dialog.reject()
                return
            if not prep["cancel"] and not ready.is_set():
                return
            timer.stop()
            self._save_prep = None
            if prep["cancel"]:
                self._rm_discard_pending("Save canceled while preparing")
                dialog.allow_close()
                dialog.reject()
                self._set_save_enabled(True)
                self._btn_load.setEnabled(True)
                self._on_production_worker_finished()
                return
            print(f"[step0] Save prepared in {(time.perf_counter() - t0) * 1000:.0f} ms"
                  f" (floor join {timings.get('floor_join_ms', 0):.0f} ms, scheduler "
                  f"drain {timings.get('scheduler_drain_ms', 0):.0f} ms)", flush=True)
            then(zarr_path)

        timer.timeout.connect(poll)
        timer.start()

    def _rm_discard_pending(self, reason, settings=True):
        """Remove the correct run this Save started and did not publish, and
        -- `settings`, every end of an unfinished Save -- put back the
        settings it replaced (docs/v17_review_fixes_plan.md §3)."""
        run_dir = self.__dict__.get("_rm_pending_run")
        self._rm_pending_run = None
        if run_dir and not run_store.is_done(run_dir):
            run_store.discard(run_dir)
            print(f"[Step0] correct run {os.path.basename(run_dir)} discarded ({reason})")
        if settings:
            self._rm_restore_settings(reason)

    def _rm_keep_settings(self, config_path):
        """What a Save is about to replace: the correction settings file (its
        bytes, or that there was none), the loader's settings and the
        corrected store it reads. Independent of any pending run."""
        path = os.path.abspath(config_path)
        try:
            with open(path, "rb") as f:
                previous = f.read()
        except FileNotFoundError:
            previous = None
        loader = self.loader
        binding = getattr(loader, "corrected_store_binding", None)
        self._rm_kept_settings = {
            "path": path,
            "bytes": previous,
            "loader": loader,
            "config": copy.deepcopy(getattr(loader, "correction_config", None)),
            "store": binding() if binding is not None else None,
        }

    def _rm_forget_settings(self):
        self._rm_kept_settings = None

    def _rm_restore_settings(self, reason):
        """Put back what `_rm_keep_settings` kept, then forget it. The file
        always; the loader only if it is still the same one (another dataset
        took its place otherwise), its corrected store through
        `_apply_corrected_store` so the preview cache follows."""
        kept = self.__dict__.get("_rm_kept_settings")
        self._rm_kept_settings = None
        if not kept:
            return
        path = kept["path"]
        try:
            if kept["bytes"] is None:
                if os.path.exists(path):
                    os.remove(path)
            else:
                _write_bytes_atomic(path, kept["bytes"])
        except OSError as exc:
            print(f"[Step0] the previous correction settings could not be put back "
                  f"({reason}): {exc}")
        self._show_decision_status(self.current_channel)    # now "Unsaved"
        loader = kept["loader"]
        if loader is None or loader is not self.loader:
            print(f"[Step0] previous correction settings file restored ({reason})")
            return
        loader.set_correction_config(kept["config"])
        store = kept["store"]
        binding = getattr(loader, "corrected_store_binding", None)
        if store is not None and binding is not None and binding() != store:
            self._apply_corrected_store(store[0], store[1])
        print(f"[Step0] previous correction settings restored ({reason})")

    def _rm_publish_correct_run(self, run_dir, spec):
        """params.json, inputs.json, then .done (application §4): the run's
        correction parameters, per-channel decisions and frozen geometry."""
        from ...core.bg_correction import BG_CORRECTION_ALGO_VERSION
        sigs = self._rm_sigs(self.__dict__.get("_rm_save_sigs", {}) or {})
        # Block CG (codex): what the product ACTUALLY holds -- a channel that
        # had to be recomputed with scipy says so in its zarr, and the run
        # must not record the implementation that was only predicted.
        actual, _bboxes = read_corrected_zarr_state(
            os.path.join(run_dir, "corrected_channels.zarr"))
        if actual:
            sigs = {ch: (self._rm_sigs({ch: actual[ch]})[ch] if ch in actual else sig)
                    for ch, sig in sigs.items()}
        config = spec["config"]
        decisions = {str(ch): str(m).strip().lower()
                     for ch, m in (config.get("channel_decisions") or {}).items()}
        summary = ", ".join(f"{ch} {sig[0]} {sig[1]}" for ch, sig in sorted(sigs.items())) \
            or "no correction"
        now = datetime.now().isoformat(timespec="seconds")
        params = {
            "kind": "correct",
            # rewritten in place by later Saves: made once, updated each time
            "created_at": run_store.read_params(run_dir).get("created_at") or now,
            "updated_at": now,
            "summary": summary,
            "correction_config": config,
            "channel_decisions": decisions,
            "corrected": sigs,
            "geometry": {
                "analysis_region_type": spec["analysis_region_type"],
                "rois": spec["rois"],
                "patches": spec["patches"],
                "geometry_revision": int(spec.get("geometry_revision") or 0),
            },
            "algorithm": {"bg_correction_algo_version": BG_CORRECTION_ALGO_VERSION},
        }
        # The slide id (docs/v17_small_review_items_plan.md §4.3). An
        # unreadable manifest only loses its cache -- the id is still computed
        # from the slide -- and is reported; the id is UNAVAILABLE only when
        # the slide itself cannot be identified. Either way the run is
        # published (user 2026-11-02: report, do not refuse).
        slide_id, unavailable = "", ""
        project = (self._roi_context or {}).get("project_dir") or ""
        manifest_path = os.path.join(project, "project_manifest.json")
        manifest = workspace_session._load(manifest_path)
        if not isinstance(manifest, dict):
            if os.path.isfile(manifest_path):
                error_hook.report(ValueError(f"{manifest_path} could not be read"),
                                  "Step0 Save: project manifest")
            manifest = {}
        try:
            slide_id = workspace_session.slide_id_of(spec["raw_path"],
                                                     manifest.get("sources")) or ""
            if not slide_id:
                unavailable = (f"the slide {spec['raw_path']} could not be identified "
                               f"(missing or unreadable)")
        except Exception as exc:                            # noqa: BLE001
            unavailable = f"{type(exc).__name__}: {exc}"
            error_hook.report(exc, "Step0 Save: slide identity")
        # (acceptance 2026-10-04: the frozen geometry names its ROI folders
        # project-relative, like every other record)
        params["geometry"] = run_store.to_records(params["geometry"],
                                                  run_store.project_dir_of(run_dir))
        # what this Save replaces, for `_settle_product` if it does not complete
        self._rm_replaced_params = (run_dir, run_store.read_params(run_dir)
                                    if run_store.is_done(run_dir) else None)
        run_store.write_params(run_dir, params)
        run_store.write_inputs(run_dir, None, slide_id=slide_id,
                               slide_id_unavailable=unavailable)
        run_store.publish(run_dir)
        self._rm_pending_run = None
        print(f"[Step0] correct run published: {os.path.basename(run_dir)} ({summary})")
        if unavailable:
            print(f"[Step0] slide id not recorded: {unavailable}")
            # after the Save has finished, not inside it
            QtCore.QTimer.singleShot(0, lambda why=unavailable, run=os.path.basename(run_dir):
                                     self._warn_slide_id_unavailable(run, why))

    def _warn_load_row(self, text):
        """A problem the hidden Load-row line used to carry (user ruling
        2026-11-03: the line is not shown, a problem is said in a box).
        Non-modal, one at a time -- a newer problem replaces the text."""
        from ...qt import is_deleted
        if is_deleted(self):
            return
        box = self.__dict__.get("_load_row_box")
        if box is not None and not is_deleted(box) and box.isVisible():
            box.setText(text)
            return
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "Step0", text,
                                    QtWidgets.QMessageBox.Ok, self)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.setWindowModality(Qt.NonModal)
        self._load_row_box = box
        box.show()

    def _warn_slide_id_unavailable(self, run, why):
        """Non-modal (a modal box here would hold a nested event loop inside
        whatever runs next), and not for a page already gone."""
        from ...qt import is_deleted
        if is_deleted(self):
            return
        box = QtWidgets.QMessageBox(
            QtWidgets.QMessageBox.Warning, "Step0 — slide not identified",
            f"The correction was saved ({run}), but the slide it belongs to "
            f"could not be identified:\n\n{why}\n\n"
            "Opening this project later may not find the right slide. To repair: "
            "make the slide file (and the project's project_manifest.json) "
            "available at their original place again, then Save Step0 once more.",
            QtWidgets.QMessageBox.Ok, self)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.setWindowModality(Qt.NonModal)
        box.show()

    def _rm_step0_draft(self, ws):
        """The workspace's Step0 draft (session.json drafts.step0) when it was
        edited against the correct run being edited, else None -- another
        one is kept, not restored, and said in the terminal (§6)."""
        sess = run_store.load_session(ws.workspace_dir)
        draft = (sess.get("drafts") or {}).get("step0")
        if not isinstance(draft, dict):
            return None
        if draft.get("edited_against") != sess.get("editing"):
            print(f"[Workspace] the Step0 draft was edited against "
                  f"{draft.get('edited_against')}, not {sess.get('editing')}: kept, "
                  f"not restored")
            return None
        print("[Workspace] the unsaved Step0 draft is restored")
        return draft

    def rm_save_draft(self, failures=None):
        """Write what Step0 shows -- decisions, parameters, Intensity -- as
        the workspace's Step0 draft (block RM §6). Called when the window
        changes step or closes; a Save clears it. Never raises: a failure is
        reported and named in `failures` (a list, when given)."""
        ws = (self._roi_context or {}).get("roi_dir")
        if not ws or not os.path.isfile(os.path.join(ws, "roi_manifest.json")):
            return False
        try:
            config = self._clean_correction_config(self._build_config())
            sess = run_store.load_session(ws)
            draft = {"correction_config": config,
                     "edited_against": sess.get("editing")}
            sess = run_store.put_draft(sess, "step0", draft)
            run_store.save_session(ws, sess)
        except Exception as exc:                            # noqa: BLE001 -- never raises
            error_hook.report(exc, "Step0 draft not saved")
            if failures is not None:
                failures.append("the Step0 draft")
            return False
        return True

    def _rm_note_editing(self, manifest):
        """session.json `editing` (application §6): the correct run the
        handoff now names and its geometry revision."""
        ws = (self._roi_context or {}).get("roi_dir")
        corrected = (manifest or {}).get("corrected_zarr_path") or ""
        run_dir = os.path.dirname(corrected) if corrected else ""
        project = run_store.project_dir_of(ws) if ws else None
        if (not project or run_store.kind_of(run_dir) != "correct"
                or not run_store.is_done(run_dir)):
            return None
        changed = False          # a session we cannot read names no new run
        try:
            sess = run_store.load_session(ws)
            drafts = dict(sess.get("drafts") or {})
            old_step0 = drafts.get("step0")
            records = self._records(SHARED_TABLE)
            current_step0 = isinstance(old_step0, dict) and old_step0.get("edited_against") == sess.get("editing")
            if current_step0:
                drafts.pop("step0", None)
            sess["drafts"] = drafts
            new_run = run_store.rel(project, os.path.dirname(corrected))
            # Compared BEFORE the binding is replaced: a new correct run is
            # the handoff that starts Step1 from Step0's windows.
            changed = (sess.get("editing") or {}).get("correct_run") != new_run
            if changed:
                sess["viewing"] = new_run       # §3: a new Step0 result is a new chain
            sess["editing"] = {
                "correct_run": new_run,
                "geometry_revision": int((manifest or {}).get("geometry_revision") or 0)}
            if records["params"] or getattr(self, "_roi_window_records", {}):
                sess = self._put_shared_windows_draft(sess, records, new_run)
            run_store.save_session(ws, sess)
            self._remerge_draft_on_accept = None
        except (OSError, ValueError) as exc:
            print(f"[Step0] session.json not updated ({exc})")
            QtWidgets.QMessageBox.warning(
                self, "Step0 — session not updated",
                f"The correction was saved, but the workspace's session.json "
                f"could not be updated:\n\n{exc}\n\nThe next start may not "
                "open this correction as the one being edited.")
        return changed

    def _show_step0_saved(self, decisions):
        adjusted = sorted(self._records(SHARED_TABLE)["user_adjusted"])
        region = "Full slide" if self._is_full_wsi_mode() else f"ROIs: {len(self.rois)}"
        lines = ["Saved!", region]
        if adjusted:
            lines.append("remap: " + ", ".join(adjusted))
        for label, channels in (
                                ("tophat", sorted(ch for ch, method in (decisions or {}).items() if method == "tophat")),
                                ("cucim", sorted(ch for ch, method in (decisions or {}).items() if method == "cucim"))):
            if channels:
                lines.append(f"{label}: {', '.join(channels)}")
        QMessageBox.information(self, "Step0", "\n".join(lines))

    def _save_and_continue(self):
        if self.loader is None:
            QMessageBox.warning(self, "Validation", "Please load an OME-TIFF first.")
            return
        if self._rm_old_project_refused():
            return
        # Save writes the corrected product IN PLACE (docs/v17_save_inplace_
        # step1_ahead_plan.md §A3): not while a job may be reading it.
        blocker = getattr(self, "deletion_blocker", None)
        busy = blocker() if callable(blocker) else None
        if busy:
            QMessageBox.information(
                self, "Save",
                f"Save has to wait: {busy}, and it may be reading the corrected "
                "channels this Save would rewrite.\n\nSave again when it has finished.")
            return

        # Preview patches are navigation/preview bookmarks, not the analysis
        # region.  With no bookmark, the existing ROI-or-full-WSI decision
        # below still supplies a valid region for Save.
        if self._is_full_wsi_mode():
            rois = [self._full_wsi_roi()]
            self.rois = rois
            print("[Step0] analysis_region_type=full_wsi")
        else:
            rois = list(self.overview.get_rois() if self.overview else self.rois)
            if not rois:
                QMessageBox.warning(self, "Validation", "No ROI found. Draw ROI first, or choose Full WSI mode.")
                return
            self.rois = rois
            print("[Step0] analysis_region_type=roi")
        if not rois:
            QMessageBox.warning(self, "Validation", "No ROI found. Draw ROI first.")
            return

        geometries = step0_handoff.roi_geometries(rois)
        if len(set(geometries)) != len(geometries):
            QMessageBox.warning(self, "Validation",
                                "Two ROIs have identical geometry. Remove or change one before saving.")
            return
        from ...core.quant_sources import region_folder
        from .search_ctrl import WsiCorrectionWorker
        names = [str(r.get("name") or f"ROI_{i}") for i, r in enumerate(rois, 1)]
        groups = [WsiCorrectionWorker._safe_group_name(name, i) for i, name in enumerate(names, 1)]
        folders = [region_folder(name) for name in names]
        if (len(set(groups)) != len(groups) or len(set(folders)) != len(folders)
                or any(folders[i] == groups[j] for i in range(len(rois))
                       for j in range(len(rois)) if i != j)):
            QMessageBox.warning(self, "Validation",
                                "ROI name conflict: choose names with distinct region folders before saving.")
            return
        if any(not p.get("roi_name") for p in self._standard_patches(rois)):
            QMessageBox.warning(self, "Validation",
                                "Each patch centre must be inside exactly one ROI before saving.")
            return

        # (#1) REUSE the existing roi_context (-> same step0_dir / zarr_path)
        # when the analysis region is unchanged since the last Save. Otherwise
        # create_full_wsi_context / create_roi_context mint a fresh timestamped
        # roi_id every Save -> a new empty dir -> read_corrected_zarr_state never
        # finds the prior zarr -> incremental save can never fire. Create a fresh
        # context only on the first Save or when the mode / ROI bbox changes.
        self._project_output_dir = self.output_dir
        sig = self._roi_context_signature(rois)
        # Block A6 W2 / W3: Save writes the current workspace (opened from the
        # project, or made by an earlier Save); Save as always makes another.
        # A changed region is no longer a silent new workspace: the user is
        # told and chooses.
        has_context = getattr(self, "_roi_context", None) is not None
        context_reused = (
            has_context and not self._save_as_requested
            and getattr(self, "_roi_context_sig", None) == sig)
        region_rewritten = False     # an overwrite with a new region is a change
        if (has_context and not self._save_as_requested
                and getattr(self, "_roi_context_sig", None) != sig):
            choice = self._ask_region_changed()
            if choice == "cancel":
                return
            if choice == "overwrite":
                workspace_session.rewrite_geometry(
                    self._roi_context, rois[0], full_wsi=self._is_full_wsi_mode())
                self._roi_context_sig = sig
                context_reused = True
                region_rewritten = True
                print(f"[Step0] overwriting workspace {self._roi_context['roi_id']} "
                      f"with a changed analysis region (the user chose to)")
        if context_reused:
            print(f"[Step0] reusing roi_context roi_id={self._roi_context['roi_id']} "
                  f"(analysis region unchanged)")
        else:
            if self._is_full_wsi_mode():
                self._roi_context = create_full_wsi_context(
                    self._project_output_dir, self.loader.shape, self.ome_path)
            else:
                self._roi_context = create_roi_context(
                    self._project_output_dir, rois[0], self.ome_path)
            self._roi_context_sig = sig
            self._workspace_saved_sigs = {}     # a new workspace has nothing saved
            self._saved_roi_windows = {}
            self._load_status.setText(self._project_status_text())
        step0_dir = self._roi_context["step_dirs"]["step0"]
        os.makedirs(step0_dir, exist_ok=True)
        print("[Step0] writing ROI-specific outputs")
        print(f"[Step0] roi_id={self._roi_context['roi_id']}")
        print(f"[Step0] step0_dir={step0_dir}")

        config = self._build_config()
        config_path = os.path.join(step0_dir, "correction_config.json")
        correction_changed = self._correction_settings_changed(
            config, config_path)
        intensity_changed = self._intensity_settings_changed()

        def _write_current_correction_config():
            # The previous settings are kept until this Save completes or
            # ends unfinished (docs/v17_review_fixes_plan.md §3).
            self._rm_keep_settings(config_path)
            write_json_atomic(config_path, config)
            self.loader.set_correction_config(config)

        corrected = {
            ch: method
            for ch, method in (config.get("channel_decisions") or {}).items()
            if method in {"tophat", "cucim"}
        }
        # The workspace's ONE corrected product (user ruling 2026-11-02,
        # docs/v17_save_inplace_step1_ahead_plan.md): a Save rewrites the
        # channels it changes in place; only "Save as new workspace" -- or a
        # workspace that has none yet -- starts another correct run.
        base_path = self._rm_base_corrected_path()
        if base_path:
            product_swap.recover(os.path.dirname(base_path))
        base_sigs = self._rm_base_sigs(base_path)
        zarr_path = base_path
        self._rm_save_sigs = {}
        existing_sigs, existing_bboxes = read_corrected_zarr_state(zarr_path, include_polygons=True)
        from ...core.project_identity import normalize_polygon
        current_bboxes = sorted(
            (str(r.get("name") or ""), tuple(int(v) for v in (r.get("bbox_fullres") or [])),
             tuple(tuple(p) for p in (normalize_polygon(r.get("polygon_fullres")) or [])))
            for r in rois if len(r.get("bbox_fullres") or []) == 4)
        product_geometry_changed = bool(existing_bboxes) and sorted(existing_bboxes) != current_bboxes

        if not corrected:
            # No channel assigned TopHat/cuCIM -> nothing to background-correct.
            # This is a VALID choice (not an error): record the "no correction"
            # decision + handoff so downstream still works, and tell the user
            # plainly there is nothing to save + where to go next.
            if (not correction_changed and not intensity_changed
                    and not region_rewritten and not product_geometry_changed
                    and os.path.exists(zarr_path)):
                self._show_save_no_changes()
                return
            _write_current_correction_config()
            # Block RM (§16.3-3): the first Save makes a correct run even
            # without corrected channels; later the same one is rewritten:
            # the channels no longer corrected leave it.
            emptied = ""
            try:
                if not base_path:
                    zarr_path = self._rm_new_correct_run()
                elif base_sigs or region_rewritten or product_geometry_changed:
                    # an empty product, staged, replaces the one there --
                    # kept only if the Save completes
                    emptied = os.path.dirname(zarr_path)
                    staged = product_swap.new_staging(emptied)
                    try:
                        self._ensure_empty_corrected_zarr(
                            os.path.join(staged, "corrected_channels.zarr"), rois)
                    except Exception:
                        product_swap.discard_staging(emptied)
                        raise
                    self._move_into_product(emptied, ("whole",))
                if not os.path.exists(zarr_path):
                    self._ensure_empty_corrected_zarr(zarr_path, rois)
            except Exception:
                # an unfinished Save: its run goes, the previous settings come back
                if emptied:
                    product_swap.recover(emptied)
                self._rm_discard_pending("the correct run could not be created")
                raise
            # Reconciles the cache: previously corrected channels revert to raw.
            self._apply_corrected_store(None, {})
            completed = self._emit_complete(config, zarr_path, {})
            if emptied:
                self._settle_product(emptied, completed)
            if not completed:
                return
            self._show_step0_saved({})
            return

        # Incremental save: skip channels already in the corrected zarr with the
        # same (method, method-specific parameter), when the ROI set is unchanged.
        # Process only new/changed channels; merge into (not overwrite) the zarr.
        current_sigs = {ch: self._save_signature(config, ch, m)
                        for ch, m in corrected.items()}

        # A rename needs a newly published product: strict readers check both
        # group and array ownership metadata. Order alone does not matter.
        rois_match = bool(existing_sigs) and sorted(existing_bboxes) == current_bboxes
        if not rois_match:
            existing_sigs = {}           # no zarr / ROI set changed -> reprocess all
        to_process = {ch: m for ch, m in corrected.items()
                      if existing_sigs.get(ch) != current_sigs[ch]}
        for ch, m in corrected.items():
            if ch not in to_process:
                print(f"[Step0] incremental save: skipping channel={ch} "
                      f"(already corrected with {current_sigs[ch]})")

        if not to_process:
            # Everything already saved with the same method -> no reprocessing.
            # The zarr already holds every channel; (re)wire the handoff and
            # reconcile the cache (corrected re-read; withdrawn revert to raw).
            if not correction_changed and not intensity_changed and not region_rewritten:
                self._show_save_no_changes()
                return
            _write_current_correction_config()
            self._rm_save_sigs = current_sigs
            # The same correct run, whatever changed: a withdrawn channel
            # leaves it in place -- once the Save has completed (until then
            # the settings it replaces may still come back).
            withdrawn = sorted(set(base_sigs) - set(current_sigs)) if base_path else []

            def _finish(zarr_path):
                self._apply_corrected_store(zarr_path, corrected)
                completed = self._emit_complete(config, zarr_path, corrected)
                if completed and withdrawn:
                    # (published already: the channels are no longer read as
                    # corrected; one that cannot be removed now stays, unused)
                    run_dir = os.path.dirname(base_path)
                    try:
                        self._move_into_product(
                            run_dir, ("in", [], [(g, ch) for g in product_swap.groups(base_path)
                                                 for ch in withdrawn]))
                        product_swap.commit(run_dir)
                    except Exception as exc:                # noqa: BLE001
                        product_swap.recover(run_dir)
                        error_hook.report(exc, "Step0 Save: removing withdrawn channels")
                if completed:
                    self._show_step0_saved(corrected)
            if not base_path:
                zarr_path = self._rm_new_correct_run()    # a workspace's first run
            _finish(zarr_path)
            return

        # Hot-swap after the worker should touch ONLY the channels we reprocess.
        _write_current_correction_config()
        self._rm_save_sigs = current_sigs
        # In place: same ROI and source -> only the changed channels are
        # computed and replace theirs; another ROI -> every channel, and the
        # product is replaced as a whole (`WsiCorrectionWorker`, staged).
        if not rois_match:
            to_process = dict(corrected)
        # Block CS P2: the viewer's hand-off is done off the GUI thread; the
        # run starts when it has finished.
        self._rm_prepare_save(base_path, "whole-slide correction (Save)",
                              lambda zarr_path: self._start_wsi_correction(
                                  config, rois, zarr_path, to_process, rois_match))

    def _start_wsi_correction(self, config, rois, zarr_path, to_process, rois_match):
        """The whole-slide correction run, once `_rm_prepare_save` is done
        (the progress dialog is already up and the viewer handed off)."""
        self._incremental_processed = set(to_process)
        self._wsi_worker = WsiCorrectionWorker(
            self.loader, os.path.dirname(zarr_path), config, rois=rois, parent=self,
            process_channels=set(to_process), incremental=rois_match,
        )
        self._wsi_worker.progress.connect(self._gen_slot(self._on_wsi_progress))
        self._wsi_worker.job_finished.connect(self._gen_slot(
            lambda path, decisions: self._on_wsi_finished(config, path, decisions)))
        self._wsi_worker.canceled.connect(self._gen_slot(self._on_wsi_canceled))
        self._wsi_worker.error.connect(self._gen_slot(self._on_wsi_error))
        self._wsi_dialog.cancel_requested.connect(self._wsi_worker.stop_after_current_channel)
        # Before start(), like the other three production paths: a worker
        # that finished before the connection was made would never announce
        # it, and the full image would stay released for good.
        self._watch_production_worker(self._wsi_worker)
        self._wsi_worker.start()
        # (the dialog is already up: `_rm_prepare_save` showed it -- `show()`,
        # not `exec()`, so no other window is frozen for the whole run)

    def _on_wsi_progress(self, channel_idx, channel_total, tile_idx, tile_total, ch_name, method, eta_s):
        pct = int(((channel_idx - 1) + tile_idx / max(1, tile_total)) / max(1, channel_total) * 100)
        self._wsi_dialog.set_progress(
            pct,
            f"Processing channel {channel_idx}/{channel_total}: {ch_name}  [{method}]",
            eta_s,
        )

    def _on_wsi_finished(self, config, zarr_path, decisions):
        if self._wsi_dialog is not None:
            self._wsi_dialog.allow_close()
            self._wsi_dialog.accept()
        # The worker computed into a staging product: its channels move into
        # the live one here, on this thread, with every reader let go first;
        # the move is kept only if the Save then completes (§8 of
        # docs/v17_save_inplace_step1_ahead_plan.md).
        worker = self.__dict__.get("_wsi_worker")
        plan = getattr(worker, "swap_plan", None)
        run_dir = os.path.dirname(os.path.abspath(zarr_path)) if zarr_path else ""
        if plan and run_dir:
            try:
                self._move_into_product(run_dir, plan)
            except Exception as exc:                        # noqa: BLE001
                product_swap.recover(run_dir)
                self._rm_discard_pending("the corrected channels could not be moved in")
                self._set_save_enabled(True)
                self._btn_load.setEnabled(True)
                error_hook.report(exc, "Step0 Save: moving the corrected channels in")
                QMessageBox.critical(
                    self, "Step0 Save failed",
                    "The corrected channels could not be put in place, so nothing was "
                    f"changed.\n\nDetails: {exc}")
                return
        # Store swap + cache reconcile in one place: corrected channels re-read
        # corrected pixels; channels whose correction was withdrawn re-read raw.
        # On an incremental save only channels REprocessed this run re-read as
        # corrected — skipped channels were already corrected in the cache.
        only = getattr(self, "_incremental_processed", None)
        self._incremental_processed = None
        self._apply_corrected_store(zarr_path, decisions, only=only)
        completed = self._emit_complete(config, zarr_path, decisions)
        if plan and run_dir:
            moved = {ch for _g, ch in plan[1]} if plan[0] == "in" else set(decisions or {})
            self._settle_product(run_dir, completed, moved)
        if completed:
            self._show_step0_saved(decisions)

    def _move_into_product(self, run_dir, plan):
        """`core.product_swap.apply_plan`, after the window has let every
        reader of the product go (`before_product_swap`)."""
        hook = getattr(self, "before_product_swap", None)
        if callable(hook):
            hook()
        return product_swap.apply_plan(run_dir, plan)

    def _settle_product(self, run_dir, completed, channels=()):
        """A move is kept when its Save completed and undone when not (the
        settings it replaced came back with `_rm_discard_pending`); undone,
        the run's record is put back too and `channels` -- the ones that were
        moved in -- are read again from what is there now."""
        replaced = self.__dict__.pop("_rm_replaced_params", None)
        if not os.path.isdir(run_dir):
            return                          # a new run this Save made went with it
        if completed:
            product_swap.commit(run_dir)
            return
        if not product_swap.rollback(run_dir):
            return
        if replaced and replaced[0] == run_dir and replaced[1]:
            run_store.write_params(run_dir, replaced[1])
        print(f"[Step0] the Save did not complete: {os.path.basename(run_dir)} "
              f"is as it was before it")
        binding = getattr(self.loader, "corrected_store_binding", None)
        if channels and binding is not None:
            path, decisions = binding()
            self._apply_corrected_store(path, decisions, only=set(channels))

    def _apply_corrected_store(self, zarr_path, decisions, only=None):
        """Single entry point for swapping the corrected store.

        Snapshots the OLD decisions, applies the new store, then reconciles
        the preload cache with the decision DIFF: added/changed channels are
        re-read as corrected, and channels REMOVED from the corrected set
        (switched to Original, or the store cleared) are re-read as raw — so
        the cache can never keep serving stale corrected pixels for a channel
        whose correction was withdrawn. Both sets are invalidated."""
        old = dict(getattr(self, "_applied_corrected_decisions", {}) or {})
        self.loader.set_corrected_zarr_store(zarr_path, decisions)
        new = ({ch: m for ch, m in (decisions or {}).items()
                if str(m).strip().lower() in {"tophat", "cucim"}}
               if zarr_path else {})
        self._applied_corrected_decisions = new
        removed = set(old) - set(new)
        self._hotswap_corrected(new, only=only, removed=removed)

    def _hotswap_corrected(self, decisions, only=None, removed=None):
        """Re-read changed channels (per patch) into the preload cache.

        After set_corrected_zarr_store, loader.read_region returns CORRECTED
        pixels for channels in the store's decisions and RAW pixels for
        everything else. `only` (a set) restricts the corrected re-read to the
        channels reprocessed this run (incremental save); None re-reads all
        corrected channels. `removed` channels lost their corrected status and
        are re-read (now raw). Synchronous (few channels × few patches)."""
        if not self.loader or not self.patches:
            return
        decisions = decisions or {}
        corrected = [ch for ch, m in decisions.items()
                     if str(m).lower() not in ("", "original", "none")
                     and (only is None or ch in only)]
        stale = list(dict.fromkeys(corrected + sorted(removed or ())))
        if not stale:
            return
        scheduler = self._preload_scheduler()
        for ch in stale:
            # What the channel MEANS changed, so every patch's copy of it is
            # wrong -- one channel's entries, not the whole store.
            scheduler.drop_channel(ch)
        for pidx in range(len(self.patches)):
            bbox = self._patch_bbox(pidx)
            if bbox is None:
                continue
            y0, y1, x0, x1 = bbox
            for ch in stale:
                try:
                    arr = self.loader.read_region(ch, y0, y1, x0, x1,
                                                  normalize=False)
                    arr = np.asarray(arr, dtype=np.float32)
                    if arr.ndim == 3 and arr.shape[2] == 1:
                        arr = arr[:, :, 0]
                    scheduler.put(bbox, ch, arr)
                except Exception:
                    continue
        # Announce the store change (the ONLY corrected-stage invalidation
        # trigger) for BOTH gained and lost channels, then drop the
        # workbench's stale pixels + repaint.
        if getattr(self, "_preview_provider", None) is not None:
            for ch in stale:
                self._preview_provider.invalidate(ch)
        self._maybe_refresh_conditioning()

    def _on_wsi_canceled(self, _zarr_path):
        # The worker computed into a staging product and has deleted it; the
        # live product was never touched (docs/v17_save_inplace_step1_ahead_
        # plan.md §A3b). A new run this Save made goes with it.
        self._rm_discard_pending("background correction canceled")
        if self._wsi_dialog is not None:
            self._wsi_dialog.allow_close()
            self._wsi_dialog.reject()
        self._set_save_enabled(True)
        self._btn_load.setEnabled(True)
        QMessageBox.information(
            self, "Canceled",
            "Background correction was canceled. Nothing was changed: the "
            "corrected channels are as they were before this Save.")

    def _on_wsi_error(self, msg):
        self._rm_discard_pending("background correction failed")
        if self._wsi_dialog is not None:
            self._wsi_dialog.allow_close()
            self._wsi_dialog.reject()
        self._set_save_enabled(True)
        self._btn_load.setEnabled(True)
        QMessageBox.critical(self, "Background Correction Error", msg)
        print(f"[Step0 WSI Error]\n{msg}")

    @staticmethod
    def _clean_correction_config(config):
        """One implementation, in `step0_handoff`: the Save writer and the
        background geometry commit must normalise this identically."""
        return step0_handoff.clean_correction_config(config)

    @staticmethod
    def _roi_shape_from_bbox(bbox):
        if not bbox or len(bbox) != 4:
            return [0, 0]
        y0, y1, x0, x1 = [int(v) for v in bbox]
        return [max(0, y1 - y0), max(0, x1 - x0)]

    def _standard_rois(self):
        src = [self._full_wsi_roi()] if self._is_full_wsi_mode() else list(self.overview._rois if self.overview else self.rois)
        rois = []
        for idx, roi in enumerate(src, start=1):
            bbox = list(roi.get("bbox_fullres") or [])
            item = {
                "name": str(roi.get("name") or f"ROI_{idx}"),
                "display_name": str(roi.get("name") or f"ROI_{idx}"),
                "bbox_fullres": [int(v) for v in bbox] if len(bbox) == 4 else [],
                "polygon_fullres": None if roi.get("type") == "full_wsi" else (roi.get("polygon_fullres") or []),
                "shape": self._roi_shape_from_bbox(bbox),
            }
            if roi.get("type"):
                item["type"] = roi.get("type")
            if roi.get("analysis_region_type"):
                item["analysis_region_type"] = roi.get("analysis_region_type")
            if idx == 1 and self._roi_context:
                item["roi_id"] = self._roi_context.get("roi_id", "")
                item["roi_dir"] = self._roi_context.get("roi_dir", "")
            if "color" in roi:
                item["color"] = roi.get("color")
            if "polygon_display" in roi:
                item["polygon_display"] = roi.get("polygon_display")
            rois.append(item)
        return rois

    @staticmethod
    def _patch_roi_index(patch, rois):
        y0, y1, x0, x1 = [int(v) for v in patch]
        cy = (y0 + y1) / 2.0
        cx = (x0 + x1) / 2.0
        hits = []
        for index, roi in enumerate(rois):
            bbox = roi.get("bbox_fullres") or []
            if len(bbox) != 4:
                continue
            ry0, ry1, rx0, rx1 = [int(v) for v in bbox]
            polygon = roi.get("polygon_fullres") or []
            if (ry0 <= cy <= ry1 and rx0 <= cx <= rx1
                    and (not polygon or OverviewPanel._point_in_polygon(cx, cy, polygon))):
                hits.append(index)
        return hits[0] if len(hits) == 1 else None

    @staticmethod
    def _patch_roi_name(patch, rois):
        index = Step0Page._patch_roi_index(patch, rois)
        if index is not None:
            roi = rois[index]
            return roi.get("name", "ROI_1"), [int(v) for v in roi["bbox_fullres"]]
        return "", [0, 0, 0, 0]

    def _standard_patches(self, rois):
        patches = []
        raw_patches = list(self.overview._patches if self.overview else [])
        if not raw_patches:
            raw_patches = [{"coords": p, "id": getattr(p, "id", None),
                            "name": getattr(p, "name", "")} for p in self.patches]
        for idx, patch_obj in enumerate(raw_patches, start=1):
            coords = patch_obj.get("coords") if isinstance(patch_obj, dict) else patch_obj
            if not coords or len(coords) != 4:
                continue
            y0, y1, x0, x1 = [int(v) for v in coords]
            roi_name, roi_bbox = self._patch_roi_name((y0, y1, x0, x1), rois)
            ry0, _, rx0, _ = roi_bbox
            # The patch's own id and name (stable, user ruling 2026-09-24),
            # not its position: a record written after a delete must say P3
            # for the patch the user has been calling P3.
            pid = patch_obj.get("id") if isinstance(patch_obj, dict) else None
            pid = int(pid) if pid is not None else idx
            name = (patch_obj.get("name") if isinstance(patch_obj, dict) else "") or f"P{pid}"
            patches.append({
                "id": pid,
                "name": name,
                "roi_name": roi_name,
                "bbox_fullres": [y0, y1, x0, x1],
                "bbox_local": [y0 - ry0, y1 - ry0, x0 - rx0, x1 - rx0],
                "coords": [y0, y1, x0, x1],
            })
        return patches

    def _ensure_empty_corrected_zarr(self, zarr_path, rois):
        """Create the corrected zarr's skeleton. One implementation, in
        `step0_handoff`, because the handoff writer creates the same skeleton
        when none exists and two copies of it would drift."""
        ctx = self._roi_context or {}
        step0_handoff.ensure_empty_corrected_zarr(
            zarr_path, rois, source_ome=self.ome_path,
            analysis_region_type=("full_wsi" if self._is_full_wsi_mode()
                                  else "roi"),
            roi_id=ctx.get("roi_id", ""), roi_dir=ctx.get("roi_dir", ""),
            out_dir=os.path.dirname(zarr_path) or self.output_dir)

    def _refresh_bg_corrected_status(self, report):
        """Update the corrected-output status label from a corrected_zarr_report.

        Empty/invalid output is flagged as NOT a valid corrected output — a
        directory existing is never reported as success."""
        if not hasattr(self, "_bg_corrected_status"):
            return
        if not report or not report.get("exists"):
            self._bg_corrected_status.setText(
                "corrected_channels.zarr: not written.")
            theme.role(self._bg_corrected_status, "caption")
            self._bg_corrected_status.setStyleSheet("font-size:11px;")
        elif report.get("non_empty"):
            n = report["n_channel_arrays"]
            self._bg_corrected_status.setText(
                f"✓ corrected_channels.zarr written — {n} channel "
                f"array{'s' if n != 1 else ''}.")
            theme.role(self._bg_corrected_status, "status_success")
            self._bg_corrected_status.setStyleSheet("font-size:11px;font-weight:bold;")
        else:
            # No channels assigned -> a valid "no correction" choice, not an error.
            self._bg_corrected_status.setText(
                "No background correction applied (no channels assigned). "
                "Use Intensity for display mapping, or continue to Step1.")
            theme.role(self._bg_corrected_status, "caption")
            self._bg_corrected_status.setStyleSheet("font-size:11px;")

    def _handoff_spec(self, config, zarr_path, remap_config_path=None):
        """Everything the writer needs, gathered on the GUI thread, as data.

        Cheap on purpose: reads this page's geometry and paths and touches no
        file, so it can be taken inside a patch-release callback and handed to
        a worker. `step0_handoff.write_handoff` does the IO.
        """
        raw_path = os.path.abspath(self.ome_path) if self.ome_path else ""
        if not raw_path:
            raise RuntimeError("raw OME-TIFF path is empty")
        # Block DV: the step0 folder is the WORKSPACE's, not the corrected
        # product's -- the product may live in a version folder or the draft,
        # and the handoff and parameter files must not follow it there.
        if self._roi_context:
            step0_dir = self._roi_context["step_dirs"]["step0"]
        else:
            step0_dir = os.path.dirname(zarr_path) if zarr_path else self.output_dir
        rois = self._standard_rois()
        patches = self._standard_patches(rois)
        ctx = self._roi_context or {}
        step_dirs = ctx.get("step_dirs") or {}
        return {
            "raw_path": raw_path,
            "step0_dir": step0_dir,
            "config": self._clean_correction_config(config),
            "rois": rois,
            "patches": patches,
            "corrected_path": zarr_path or os.path.join(
                step0_dir, "corrected_channels.zarr"),
            "manifest_path": os.path.join(step0_dir, "step0_roi_result.json"),
            "analysis_region_type": ("full_wsi" if self._is_full_wsi_mode()
                                     else "roi"),
            "roi_id": ctx.get("roi_id", ""),
            "roi_dir": ctx.get("roi_dir", ""),
            "project_dir": ctx.get("project_dir", self.output_dir),
            "step1_dir": (os.path.abspath(step_dirs["step1"])
                          if step_dirs.get("step1") else ""),
            "step2_dir": (os.path.abspath(step_dirs["step2"])
                          if step_dirs.get("step2") else ""),
            "panel_csv_path": (os.path.abspath(self.panel_csv_path)
                               if self.panel_csv_path else ""),
            "panel_groups": dict(getattr(self, "panel_groups", {}) or {}),
            "nucleus_channel": self.nucleus_channel,
            "remap_path": os.path.abspath(
                remap_config_path or os.path.join(
                    step0_dir, "step0_channel_remap.json")),
            # A Save republishes the whole manifest; without this it would
            # drop the geometry baseline and the next patch edit would be
            # numbered over a file the manifest still names.
            "geometry_revision": int(self._geometry_revision),
            "next_patch_id": int(self._roi_model.next_patch_id),
            # Block RM (§10): corrected provenance is registered when a
            # correct run is published (`_write_step0_handoff` sets this).
            "register_corrected": False,
            # Block RM (§2): a published run's attributes are never rewritten.
            "corrected_read_only": bool(
                zarr_path and run_store.is_done(os.path.dirname(zarr_path))),
            "publish_run": None,
        }

    def _apply_handoff_result(self, result):
        """The GUI-visible half of a handoff write, on the GUI thread.

        Separate because the writer may have run on a worker: a label set
        from a background thread is a crash waiting for a repaint.
        """
        self.adopt_published_geometry_revision(result.get("manifest"))
        self._refresh_bg_corrected_status(result.get("corrected_report"))
        return (result["config"], result["rois"], result["patches"],
                result["manifest"])

    def _write_step0_handoff(self, config, zarr_path, remap_config_path=None):
        """Save's synchronous handoff write: spec, write, apply.

        The same three steps the background persist worker takes, in one call,
        because a Save is a button the user pressed and waited for. The WRITE
        is `step0_handoff.write_handoff` in both cases -- one implementation,
        so the file a Save publishes and the file a patch edit publishes
        cannot describe the handoff differently.
        """
        spec = self._handoff_spec(config, zarr_path, remap_config_path)
        # Block RM (§5): the correct run this Save wrote is published inside
        # the handoff write -- pixels and attributes final, before the
        # manifest that names it -- and its channels are registered (A3).
        # Its own run (a new one, or the one rewritten in place) every Save.
        run_dir = os.path.dirname(os.path.abspath(zarr_path)) if zarr_path else ""
        ws = (self._roi_context or {}).get("roi_dir")
        if (run_dir and ws and run_store.kind_of(run_dir) == "correct"
                and os.path.abspath(run_store.roi_dir_of(run_dir)) == os.path.abspath(ws)):
            spec["publish_run"] = lambda: self._rm_publish_correct_run(run_dir, spec)
            spec["register_corrected"] = True
        print("[Step0] writing ROI-specific outputs")
        print(f"[Step0] roi_id={spec['roi_id']}")
        print(f"[Step0] step0_dir={spec['step0_dir']}")
        # A full Save is geometry authority only after canonical manifest
        # publication succeeded and this page adopted that real manifest. When
        # geometry-only persistence exists, hold its publication barrier across
        # all three operations: no old task can pass a final check then replace
        # this manifest before its authority floor is recorded. Do not create a
        # worker here -- projects with no geometry edit retain their old path.
        worker = getattr(self, "_geometry_persist_worker", None)
        if worker is None:
            result = step0_handoff.write_handoff(
                spec, tag=f"save.{os.getpid()}")
            return self._apply_handoff_result(result)
        with worker.authoritative_publish_barrier():
            result = step0_handoff.write_handoff(
                spec, tag=f"save.{os.getpid()}",
                publication_lock=worker.publication_lock())
            applied = self._apply_handoff_result(result)
            manifest = applied[3]
            try:
                revision = int(manifest.get("geometry_revision") or 0)
                dataset_gen = int(self._dataset_gen)
            except (TypeError, ValueError) as exc:
                raise RuntimeError(
                    "published Step0 handoff has no usable geometry authority") from exc
            if not worker.adopt_authoritative_publish(dataset_gen, revision):
                # Dataset switched while Save was in progress. Manifest remains
                # durable, but downstream entry must fail closed rather than
                # borrowing authority from a different slide.
                raise RuntimeError(
                    "geometry worker rejected published handoff authority")
            return applied

    def _emit_complete(self, config, zarr_path, decisions):
        # Background Correction Save is the sole Step0 save boundary. Persist
        # and validate the remap before writing/emitting the downstream handoff.
        try:
            remap_accepted = self._persist_step0_remap_config()
        except Exception as e:
            self._set_save_enabled(True)
            self._btn_load.setEnabled(True)
            self._rm_discard_pending("the channel remap failed")
            print(f"[Step0] remap handoff failed; step0_complete not emitted: {e}")
            traceback.print_exc()
            QMessageBox.warning(
                self, "Step0 Save failed",
                "Step0 Intensity outputs could not be committed, so Step1 was not notified.\n\n"
                f"Details: {e}")
            return False
        if remap_accepted is not True:
            self._set_save_enabled(True)
            self._btn_load.setEnabled(True)
            print("[Step0] handoff stopped: channel remap was not saved")
            self._rm_discard_pending("the channel remap was not saved")
            return False
        try:
            config, rois, patches, manifest = self._write_step0_handoff(config, zarr_path)
        except Exception as e:
            self._set_save_enabled(True)
            self._btn_load.setEnabled(True)
            self._rm_discard_pending("the handoff was not written")
            print(f"[Step0] handoff failed; step0_complete not emitted: {e}")
            traceback.print_exc()
            QMessageBox.warning(
                self, "Step0 Save failed",
                "Step0 outputs could not be committed, so Step1 was not notified.\n\n"
                f"Details: {e}")
            return False
        self._rm_note_editing(manifest)
        self._rm_forget_settings()                 # this Save completed (plan §3.6)
        try:
            saved_rois = load_channel_remap_config(self._step0_conditioning_config_path()).get("rois") or {}
        except (OSError, ValueError):
            saved_rois = {}
        self._saved_roi_windows = self._saved_window_snapshot(saved_rois, {rid: self._records(SHARED_TABLE) for rid in saved_rois})
        self._refresh_all_channel_states()
        self._show_decision_status(self.current_channel)
        self.step0_complete.emit(
            self._handoff_payload(config, rois, decisions, manifest, zarr_path))
        self._set_save_enabled(True)
        self._btn_load.setEnabled(True)
        return True

    def _handoff_payload(self, config, rois, decisions, manifest, zarr_path):
        """What `step0_complete` carries for a committed handoff: a loader
        hint and where the committed manifest is (the window's authoritative
        reader validates the rest)."""
        return {
            "loader": self.loader,
            "patches": list(self.patches),
            "rois": list(rois),
            "correction_config": config,
            "corrected_zarr_path": manifest.get("corrected_zarr_path", zarr_path),
            "output_dir": manifest.get("step0_dir", self.output_dir),
            "project_output_dir": manifest.get("project_output_dir", self.output_dir),
            "roi_id": manifest.get("roi_id", ""),
            "roi_dir": manifest.get("roi_dir", ""),
            "analysis_region_type": manifest.get("analysis_region_type", "roi"),
            "step0_dir": manifest.get("step0_dir", ""),
            "step1_dir": manifest.get("step1_dir", (
                self._roi_context["step_dirs"]["step1"]
                if self._roi_context else ""
            )),
            "ome_tiff_path": self.ome_path,
            "panel_csv_path": (os.path.abspath(self.panel_csv_path) if self.panel_csv_path else ""),
            "panel_groups": dict(self.panel_groups),
            "panel_nucleus": self.nucleus_channel,
            "corrected_decisions": dict(decisions),
            "step0_manifest_path": manifest.get("step0_roi_result_path", os.path.join(self.output_dir, "step0_roi_result.json")),
            "channel_remap_config_path": manifest.get("channel_remap_config_path", ""),
            "channel_remap_config_hash": manifest.get("channel_remap_config_hash", ""),
            "source_identity": manifest.get("source_identity"),
            "handoff_schema_version": manifest.get("handoff_schema_version", 1),
            "geometry_revision": int(manifest.get("geometry_revision") or 0),
        }


class _CompareMetricFill(QtCore.QObject):
    """S0-C (§16.8): one panel's missing measurement tiles, asked for on the
    compare strip's scheduler -- into its caches only, never a picture --
    and, when the last one has come back, one new measurement plan on the
    page. A newer ask for the same panel cancels the older one."""

    _landed = Signal()
    _live = {}
    _serial = 0
    #: behind the visible work and HOT (`HOT_PRIORITY_BASE` 5000)
    PRIORITY = 9000

    @classmethod
    def ask(cls, page, scheduler, source, keys):
        old = cls._live.pop(source, None)
        if old is not None:
            old.cancel()
        fill = cls(page, scheduler, keys)
        cls._live[source] = fill
        fill.start()

    def __init__(self, page, scheduler, keys):
        super().__init__(page)
        _CompareMetricFill._serial += 1
        self._page = weakref.ref(page)
        self._scheduler = scheduler
        self._keys = list(keys)
        self._left = len(self._keys)
        import threading
        self._lock = threading.Lock()
        self._generation = ("compare_metrics", _CompareMetricFill._serial)
        self._landed.connect(self._done, QtCore.Qt.QueuedConnection)

    def start(self):
        from ...viewer.tile_types import TileRequest
        for k, key in enumerate(self._keys):
            try:
                self._scheduler.request(
                    TileRequest(key=key, generation=self._generation, priority=self.PRIORITY + k),
                    self._one)
            except Exception:                               # noqa: BLE001 -- a dash stays
                self._one(None)

    def _one(self, _result):
        # a worker thread: count, and hand the last one to the GUI thread
        with self._lock:
            self._left -= 1
            last = self._left == 0
        if last:
            self._landed.emit()

    def cancel(self):
        try:
            self._scheduler.cancel_generation(self._generation)
        except Exception:                                   # noqa: BLE001
            pass
        self._left = -1

    def _done(self):
        if self._left < 0:
            return
        page = self._page()
        for source, fill in list(_CompareMetricFill._live.items()):
            if fill is self:
                del _CompareMetricFill._live[source]
        if page is not None:
            page._schedule_compare_metrics()
        self.deleteLater()

