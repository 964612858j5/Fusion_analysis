"""
block01/ui/main_window.py — MainWindow.
"""

import dataclasses
import os
import hashlib
import re
import json
import math
import collections
import contextlib
import copy
import time
import weakref
import shutil
import traceback
import threading
from pathlib import Path

import numpy as np
import pyqtgraph as pg
import zarr

from ..qt import QtWidgets, QtCore, QtGui, thread_finished
from ..qt.QtCore import Qt, QTimer, Signal
from ..qt.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QStackedWidget, QMessageBox, QProgressBar,
    QApplication, QSplitter, QCheckBox, QDialog, QSizePolicy,
    QProgressDialog, QToolButton, QMenu,
)

from ..config import (
    OME_TIFF_FILE, OUTPUT_DIR,
    NORM_LOW, NORM_HIGH, PATCH_COLORS,
)
from ..core.fusion_engine import (
    FusionEngine, FUSION_FORMULA_VERSION, fuse_channels,
)
from ..core import (
    display_identity, fusion_domain, preview_compose, tissue_compose,
)
from ..core.channel_remap import (
    apply_channel_remap, tint_and_sum_grays,
    compute_qupath_auto_minmax,
)
from ..core.io_loader import OMETIFFLoader
from ..core.provenance import write_json_atomic
from ..core import config_hash as _config_hash
from ..utils import error_hook, perf_trace
from ..utils.segmentation_config import (
    CELLPOSE_NUCLEI_DAPI,
    CELLPOSE_NUCLEI_EXPANSION,
    CELLPOSE_WHOLECELL_FUSION,
    STARDIST_NUCLEI_DAPI,
    STARDIST_NUCLEI_EXPANSION,
    normalize_segmentation_config,
)
from ..utils.segmentation_params import (
    load_active_segmentation_params,
    save_segmentation_params,
)
from ..utils.roi_project import (
    resolve_roi_context,
    mark_roi_step,
)
from ..utils import roi_project, run_store
from ..core import settings_file, step0_handoff
from ..workers.cellpose_worker import PreviewLoaderThread
from ..workers.preview_compose_worker import PreviewComposeWorker
from .step0.step0_page import Step0Page, patch_button_qss
from .step0.roi_context_model import (
    Patch, patch_color as _patch_color_of, patch_from_record, patch_id as _patch_id_of,
    patch_name as _patch_name_of,
    same_patches, with_patch_ids)
from .block01_display import (
    Block01DisplayServices, STEP0 as _CTX_STEP0, STEP1 as _CTX_STEP1,
    STEP2 as _CTX_STEP2, STEP3 as _CTX_STEP3, REGIONS as _CTX_REGIONS,
    _bring_to_front,
)
from .step0.config_panel import ConfigPanel
from .widgets.away_hider import floating_on_top_hint, hide_when_away
from .step_frame import FRAME_TAB_QSS, StepFrame, StepFrameMetrics, free_tab_bar
from . import step_frame, theme
from .theme import widgets as theme_widgets
from .widgets.channel_dock import template as channel_template
from .step0.search_ctrl import SearchCtrlPanel
from .step0.result_grid import ResultGridPanel
from .step1_presegmentation.patches_panel import PatchesPanel
from .step1_presegmentation.random_job import RandomPatchJob
from .step1_presegmentation.method_blocks import MethodsPanel
from .step1_presegmentation import plan_store
from .step1_presegmentation.results_panel import ResultsPanel
from .step1_presegmentation.montage_view import MontageView
from .step1_presegmentation.montage_supply import MontageSupply, spec_channels as _montage_spec_channels
from .step1_presegmentation import montage_gpu
from . import step1_draft_spec
from .step1_button_styles import MODE_BUTTON_QSS, SECTION_BOX_QSS
from .step1_presegmentation.run_job import PresegRunJob, open_loader, summary_line
from ..core import preseg_contract, preseg_input, preseg_run, random_patches
from ..seg_runner.engines import METHOD_OUTPUTS
from ..utils.calibration_source import open_corrected_channel_array
from .step0 import overview_panel
from .step0.overview_panel import TileSelectDialog, FullFusionWorker
from .step1_5_bg_page import Step15BackgroundCorrectionPage
from .camera_owner import CameraOwner
from ..core.project_state import ProjectState
from .shared_camera import snapshot_from
from .step1_viewer_mount import Step1WholeSlideMount
from .step2_page import Step2Page
from .step3_page import Step3Page
from .step3_label_binding import CELL, KINDS, NUCLEUS
from .step3_results_window import RowInfo, Step3ResultsWindow
from ..core import step3_masks
from .step4_page import Step4Page
from .settings_dialogs import ApplySettingsDialog, ExportSettingsDialog
from .regions.core_outlines import CoreOutlines
from .step2_viewer import Step2DapiViewer
from .regions.mount import RegionsViewerHost
from .regions.page import RegionsPage

STEP1_PATCH_PREVIEW_MAX_PX = 1024


# The patch strip's sizes and its menu width rule live with the strip
# (`ui/patch_strip.py`, plan step 3); the names stay importable from here.
from .roi_strip import RoiStrip
from .patch_strip import (  # noqa: E402
    STEP1_INLINE_PATCH_BUTTONS, STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_SPACING,
    STEP1_PATCH_BTN_W, PatchStrip, step1_patch_menu_width,
)

# The overlay's channels are remapped BEFORE they are composited (so the
# expensive part can be cached), and the compositor it hands them to is
# `tint_and_sum_grays`, which cannot remap them again by construction. An
# identity WINDOW used to say the same thing to the general compositor, and
# saying it that way still cost a full remap pass per channel per frame --
# 49.96 ms at the median, measured. A parameter that means "do not do the
# expensive thing" is worse than an entry point that cannot.

# The fusion preview's per-channel signal cache, bounded twice.
#
# What it is FOR is one frame's working set: the channels the current patch
# fuses, each mapped through its current window. A 1024x1024 float32 signal
# is 4 MiB, so a 30-channel panel's working set is about 120 MiB -- and that
# is the most this may ever hold, because a window the user has dragged past
# has no reader. Keeping a version per slider step would have been 96 entries
# = ~384 MiB of history on a large slide, which is trading the stutter for
# memory pressure in a task that exists to fix behaviour on large slides.
#
# So: ONE version per (patch, channel), replaced when its window changes, and
# a byte ceiling as well as a count -- because 96 small entries and 96 large
# ones are not the same cache.
_SIGNAL_CACHE_MAX = preview_compose.DEFAULT_MAX_ENTRIES
_SIGNAL_CACHE_BYTES = preview_compose.DEFAULT_MAX_BYTES

# The preview's frame clock.
#
# MEASURED before this: every parameter event restarted a 60 ms single-shot
# timer, which is a TRAILING debounce -- while the hand keeps moving the
# publish keeps being pushed back, so a 2-3 second drag published 25 frames
# in 11.4 s (2.2 FPS) in overlay and 28 in 9.7 s (2.9 FPS) in fusion, each
# one only because an input gap happened to exceed 60 ms. The picture did
# not lag the mouse; it waited for the mouse to stop.
#
# A clock instead: the first input in an idle period draws at once (leading
# edge), and while input continues frames go out on fixed slots. 33 ms is
# ~30 FPS, chosen against the measured cost of a frame rather than an
# aspiration -- the dedup slice took the overlay's composite from ~50 ms to
# the one changed channel's ~8 ms, so a 33 ms slot is affordable and leaves
# room for the whole frame inside it. The frame is still ON the GUI thread,
# which is the next slice; this one only stops the scheduler from hiding it.
PREVIEW_FRAME_MS = 33

# Kept as the name for "one coalesced redraw", used where a delay is passed
# explicitly (a dataset switch, a session restore) rather than by the clock.
PREVIEW_COALESCE_MS = 60

# What a `step1_fusion_settings.json` has to say it is. A file of another
# version describes a contract this code does not implement, so it is refused
# rather than half-read.
FUSION_SETTINGS_VERSION = 2

STEP1_PREVIEW_OVERLAY = "overlay"
STEP1_PREVIEW_FUSION = "fusion"

# The frame's tab look and tab-bar freeing live in `ui/step_frame.py` since
# A1b S2; the old names stay for this module's callers.
_STEP1_TAB_QSS = FRAME_TAB_QSS
_free_the_tab_bar = free_tab_bar



def _perf(event):
    """Block PA-5a: time a step-switch stage as `event` (perf_trace; off
    unless BLOCK01_PERF=1 -- then a span, otherwise a plain call)."""
    import functools

    def deco(fn):
        @functools.wraps(fn)
        def timed(*args, **kwargs):
            if not perf_trace.enabled():
                return fn(*args, **kwargs)
            with perf_trace.span(event):
                return fn(*args, **kwargs)
        return timed
    return deco

class _HeightTwinBar(QtWidgets.QWidget):
    """A bar exactly as tall as another widget is drawn.

    Step1's title bar holds one line of text and a button, Step0's bar holds
    the project's paths and Load. For both steps' tabs to start on the same
    line (user ruling, 2026-09-23) the title bar takes Step0's bar's height --
    the height Step0 actually draws it at once it has been laid out, and its
    hint before that.
    """

    def __init__(self, target, parent=None):
        super().__init__(parent)
        self._target = target
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def _height(self):
        if self._target.testAttribute(Qt.WA_Resized):
            return self._target.height()
        return self._target.sizeHint().height()

    def sizeHint(self):
        return QtCore.QSize(super().sizeHint().width(), self._height())

    def minimumSizeHint(self):
        return QtCore.QSize(super().minimumSizeHint().width(), self._height())

    def showEvent(self, event):
        self.updateGeometry()
        super().showEvent(event)


class _WidthMatchedCheckBox(QtWidgets.QCheckBox):
    """A tick box at least as wide as another widget is drawn.

    Step1's `Show all` stands where Step0's `Method ▾` does, and
    `Intensity…` follows each of them (user ruling, 2026-09-23). For the two
    Intensity buttons to line up, `Show all` takes the width Step0 draws its
    Method button at -- which follows the method's text -- and its hint
    before Step0 has been laid out.
    """

    def __init__(self, text, target, parent=None):
        super().__init__(text, parent)
        self._target = target

    def _target_width(self):
        if self._target.testAttribute(Qt.WA_Resized):
            return self._target.width()
        return self._target.sizeHint().width()

    def sizeHint(self):
        hint = super().sizeHint()
        return QtCore.QSize(max(hint.width(), self._target_width()), hint.height())

    def minimumSizeHint(self):
        return self.sizeHint()

    def showEvent(self, event):
        self.updateGeometry()
        super().showEvent(event)


def groupbox_frame_rect(box):
    """The rectangle a QGroupBox draws its BORDER in -- below the title's
    margin, not the whole widget -- as the box's style computes it."""
    opt = QtWidgets.QStyleOptionGroupBox()
    opt.initFrom(box)
    opt.text = box.title()
    opt.subControls = (QtWidgets.QStyle.SC_GroupBoxFrame
                       | QtWidgets.QStyle.SC_GroupBoxLabel)
    return box.style().subControlRect(
        QtWidgets.QStyle.CC_GroupBox, opt,
        QtWidgets.QStyle.SC_GroupBoxFrame, box)


class _GeometryWatcher(QtCore.QObject):
    """Calls `callback` whenever the watched widget moves, resizes or shows."""

    _EVENTS = (QtCore.QEvent.Resize, QtCore.QEvent.Move, QtCore.QEvent.Show)

    def __init__(self, widget, callback):
        super().__init__(widget)
        self._callback = callback
        widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() in self._EVENTS:
            self._callback()
        return False


class _TerminalStatus(QtWidgets.QLabel):
    """A status line whose words go to the terminal, not to the screen.

    Step1's two status rows under the Patch selector are not laid out any
    more (user ruling, 2026-09-23): their height belongs to the viewer. The
    label keeps every message as its text, so whoever reads it back is
    unchanged, and prints each new non-blank one once.
    """

    def __init__(self, text="", tag="step1", parent=None):
        super().__init__(text, parent)
        self._tag = tag
        self._last_printed = None

    def setText(self, text):
        super().setText(text)
        message = str(text or "").strip()
        if message and message != self._last_printed:
            self._last_printed = message
            print(f"[{self._tag}] {message}", flush=True)


def _round_display_value(value):
    """One display-parameter value, rounded so float noise cannot miss a cache
    hit while a real edit still misses it."""
    if value is None:
        return None
    try:
        return round(float(value), 6)
    except (TypeError, ValueError):
        return None


def _hex_to_rgb01(value):
    """"#rrggbb" -> (r, g, b) floats in [0, 1]; white for anything unreadable."""
    text = str(value or "").lstrip("#")
    if len(text) != 6:
        return (1.0, 1.0, 1.0)
    try:
        return tuple(int(text[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return (1.0, 1.0, 1.0)

class _ArtifactKindMismatch(Exception):
    """The zarr on disk was written for the other Step1 output kind."""


class _ScopedTissueContext:
    """A step that draws the window's own frame for ITS OWN ticks (Regions,
    docs/f5_tma_display_plan.md §13.7): Overlay of its ticked channels at
    full strength, or Step1's fusion with its ticks choosing what shows. It
    publishes nothing -- the shared spec stays Step1's."""

    def __init__(self, window, scope, display_only=True):
        self._window, self._scope, self._display_only = window, scope, bool(display_only)

    def tissue_render_mode(self):
        return self._window.tissue_render_mode()

    def tissue_render_snapshot(self, computed_only=True):
        return self._window._tissue_snapshot(self._scope, display_only=self._display_only,
                                             publish=False, computed_only=computed_only)


class _SharedSpecTissueContext:
    """Step2's and Step3's render context: the ONE shared spec, read live.

    TWO THINGS WENT WRONG BEFORE, and this class is what each fix looks like.

    It first kept the composed `rgb` and re-published it -- a screenshot, so
    nothing the user changed afterwards could alter it. It then kept its own
    writable copy of the render spec, which diverged the other way: a weight
    moved in Step2 was overwritten by Step1's older spec the moment the user
    reached Step3, and was gone again on the way back to Step1.

    So it keeps NOTHING. Everything it draws is read at snapshot time:

      * the spec -- mode, channels, weights, fusion configuration -- from
        `Block01DisplayServices.render_spec()`, which Step1 publishes and
        which the one weight owner writes;
      * the colours and display windows from the canonical display state;
      * the arrays from the shared whole-slide service, by name.

    What it DOES have is an identity: it is registered under its own step id,
    so a frame composed for the step the user has just left fails the
    coordinator's owner and generation checks instead of landing.
    """

    def __init__(self, services, step_id):
        self._services = services
        self._step_id = step_id

    def spec(self):
        return self._services.render_spec()

    def has_spec(self):
        return self._services.render_spec() is not None

    # ── the render context ────────────────────────────────────────────
    def tissue_render_mode(self):
        spec = self.spec()
        return None if spec is None else spec.get("mode")

    def tissue_render_snapshot(self, computed_only=True):
        spec = self.spec()
        if not spec:
            return None
        if spec.get("token") != self._services.coordinator._panel_token():
            # The slide moved under it. A spec describing another dataset is
            # exactly the failure `b1aaac6` closed; it is dropped, not drawn.
            return None
        state = self._services.state
        # The SEMANTIC channel set, not whatever happened to be resident when
        # Step1 last composed. A channel still loading when the user walked
        # downstream used to fall out of the spec permanently: never asked
        # for again, never in the final picture.
        wanted = tuple(spec.get("channels") or ())
        arrays, loading = {}, []
        for ch in wanted:
            # THE SAVED STAGE: a corrected channel's saved product, never
            # Step0's raw slide, all on one grid (`viewer/tissue_grid.py`)
            arr = self._services.tissue_array(ch)
            if arr is None:
                loading.append(ch)
            else:
                arrays[ch] = arr
        if loading:
            loading = list(self._services.ensure_tissue_arrays(loading))
            for ch in wanted:
                if ch not in arrays:
                    arr = self._services.tissue_array(ch)
                    if arr is not None:
                        arrays[ch] = arr
        if not arrays:
            return None
        shape = next(iter(arrays.values())).shape[:2]
        for ch in [c for c, a in arrays.items() if a.shape[:2] != shape]:
            arrays.pop(ch, None)
            loading.append(ch)
        if not arrays:
            return None
        # COMPUTED WINDOWS ONLY, and the seed goes to the seed thread.
        mappings = {}
        for ch in list(arrays):
            window = (state.mapping(ch) if computed_only
                      else state.mapping_or_seed(ch))
            if window is None:
                self._services.request_mapping_seed(ch)
                loading.append(ch)
                arrays.pop(ch, None)
            else:
                mappings[ch] = window
        if not arrays:
            return None
        mode = spec.get("mode")
        snapshot = {
            "mode": mode,
            "token": spec.get("token"),
            "arrays": arrays,
            # READ LIVE, every frame: this is what makes a colour or a
            # Min/Max/Gamma change downstream a different picture.
            "mappings": mappings,
            "colors": {ch: state.color_rgb01(ch) for ch in arrays},
            # Named, so a partial picture is visibly partial and the missing
            # channels are still owed a final frame.
            "loading": tuple(sorted(set(loading))),
        }
        if mode == tissue_compose.MODE_OVERLAY:
            weights = spec.get("weights") or {}
            snapshot["weights"] = {ch: float(weights.get(ch, 0.0))
                                   for ch in arrays}
            if not any(w > 0 for w in snapshot["weights"].values()):
                return None
        else:
            snapshot.update({
                "groups": {name: dict(chs) for name, chs
                           in (spec.get("groups") or {}).items()},
                "group_weights": dict(spec.get("group_weights") or {}),
                "nucleus": tuple(spec.get("nucleus") or ("", 0.0)),
                "fallback_norm": spec.get("fallback_norm"),
                "to_rgb": spec.get("to_rgb"),
            })
        return snapshot


#: What a session restore put back: the display visibility the session
#: implies, and WHETHER either owner actually moved. The second half is what
#: tells "restore this session" from "this session is already loaded" for
#: everything that follows the transaction.
Step1Restore = collections.namedtuple(
    "Step1Restore", "visibility changed mode_moved")


#: Where params chosen from a pre-segmentation result are marked as coming from.
PRESEG_SOURCE = "preseg_selected"


def preseg_chosen_params(run, combo_id):
    """The parameters a chosen pre-segmentation result stands for, always
    made from the run itself (never from widgets or a saved draft)."""
    combo = next(c for c in run["combos"] if c["combo_id"] == combo_id)
    # Mesmer: DeepCell's own preprocessing only, and the output its
    # thresholds act on -- one definition with the contract Save writes.
    params = dict(combo["params"], **preseg_contract.fixed_rules(combo["method"]))
    chosen = {"method": combo["method"], "params": params,
              "fusion_settings_hash": run["fusion"]["hash"],
              "pixel_key": run["source"]["pixel_key"],
              "preseg_run_id": run["run_id"], "combo_id": combo_id,
              "halo_px": run.get("halo_px")}
    for k in ("diameter", "flow_threshold", "cellprob_threshold"):
        if k in params:
            chosen[k] = params[k]
    return chosen


#: What Step1's and Step3's "Exclusions" switches show (backlog 21).
EXCLUSIONS_TIPS = {
    "step1": "Show the exclusions (blur, fold, ...) of the last Regions Save, hatched.",
    "step3": "Show the Regions exclusions (blur, fold, ...) as they were when this run was started, hatched.",
}

#: What each step's "TMA cores" switch shows (docs/f5_tma_display_plan.md 2.4).
TMA_CORES_TIPS = {
    "step1": ("Show the TMA cores of the last Regions Save: green = would be analysed in this "
              "workspace, yellow = would not.\nNames appear when zoomed in."),
    "step2": ("Show the TMA cores this run follows: green = analysed, yellow = not; during a run "
              "amber = being segmented, filled green = done, red = failed.\n"
              "Before a run: the last Regions Save (a run freezes it when it starts, whatever "
              "the parameters' source). Names appear when zoomed in."),
    "step3": ("Show the TMA cores as they were when this run was started: green = analysed, "
              "yellow = not.\nA run made before this was recorded shows only its analysed (green) "
              "cores. Names appear when zoomed in."),
}


#: A run with more tasks than this asks first (R4).
PRESEG_CONFIRM_TASKS = 10
#: The HALO read around each patch: Step2's default Tile Grid overlap
#: (`SegmentMergeWorker(overlap_px=200)`, the Step2 spin box's default).
#: Frozen into every run; tying it to the Step2 setting itself is block E.
PRESEG_HALO_PX = 200
#: How long the montage's settings must be still before it is drawn again in
#: full resolution (while they move it is drawn at half, frame after frame).
MONTAGE_SETTLE_MS = 150
#: While the montage's camera moves, its fine planes are re-planned at most
#: this often; the picture itself follows every move from the GPU layer.
MONTAGE_CAMERA_PLAN_MS = 60


def ps_display_name(method):
    from ..utils.segmentation_param_schema import display_name
    return display_name(method)


class _PresegSignals(QtCore.QObject):
    """The run's thread reports through these, so the page updates on its own
    thread (queued across threads by Qt)."""
    record = QtCore.Signal(object)
    finished = QtCore.Signal(object)    # (run_id, records)



def _preseg_parts(current):
    """`_preseg_current()` as (pixel_key, fusion hash, identity, components);
    a shorter answer (test doubles) lacks the last ones."""
    current = tuple(current or ())
    return (current + (None, None, None, None))[:4]

class _UpdateSignals(QtCore.QObject):
    result = Signal(object, str)


class MainWindow(QMainWindow):
    #: docs/f5_tma_display_plan.md §10: (seq, key, items, error) of a Step1
    #: core-outline computation done off the GUI thread after a Regions Save.
    _step1_cores_ready = Signal(object)

    #: The one public channel panel takes its width from the STEP's own
    #: Channels panel -- Step0's is the master -- so the window fixes no
    #: width of its own for it any more. It used to pin one, because the
    #: dock sat in a splitter beside the stacked pages and squeezed the
    #: central viewer.

    def __init__(self):
        super().__init__()
        self.setWindowTitle("FusionFlux")
        self.resize(1400, 900)
        self.setMinimumSize(900, 650)

        # Block01's shared display layer, built BEFORE any step page exists
        # and shut down after all of them. The Intensity window and the Tissue
        # Preview are this process's, not Step0's: Step1 draws its own overlay
        # in the same popup, and Step2/Step3 navigate in it. Every step is
        # handed this object and asks it -- no step reaches into another.
        self._display = Block01DisplayServices(self)
        # Step1-3's Tissue Preview draws a corrected channel from its SAVED
        # product (CD45RO, 2026-10-11: it drew the raw slide)
        self._saved_stage_memo = (None, None)
        self._saved_stamp_memo = (None, 0.0, None)
        self._display.set_saved_stage_port(self._saved_stage_port)
        # A9-O1: no Tissue Preview compose for panels nobody can see
        self._display.coordinator.hold_hidden_frames = True
        self.loader = None   # loaded on demand when user clicks "Load"
        self.fusion = FusionEngine()
        self.worker = None

        self._p1_diam            = None
        self._p2_params          = None
        self._seg_preview_history = {}
        self._active_segmentation_method = ""
        self._active_preview_patch = ""
        self._preview_patch_idx  = -1
        self._all_patches        = []
        self._patch_channel_cache: dict = {}
        self._patch_loaders: dict = {}
        # Stopped patch loaders still finishing their current read: never
        # waited for, released on `finished` (docs/v17_patch_reader_versions_plan.md §1.2)
        self._retired_loaders: set = set()
        self._patch_load_ready: set = set()
        self._patch_seg_results: dict = {}
        self._preserve_view_after_patch_load: dict = {}
        # Which preview the middle column shows.  Overlay is the landing view:
        # a fresh dataset shows DAPI and nothing else, and ticking a channel
        # changes the picture at once.
        self._step1_preview_mode = STEP1_PREVIEW_OVERLAY
        # WHERE THE USER IS LOOKING (block A7, E4): the ONE owner, holding the
        # user's intent. Written only by the step on screen, and only by a
        # user navigation or an explicit jump; applied to the step being
        # entered and never read back from a viewer.
        self._camera_owner = CameraOwner()
        # THE CURRENT SEGMENTATION RUN (block A8): the one Step3 shows and
        # Step4 quantifies, written only through its named writers.
        self._project_state = ProjectState()
        # Remapped [0,1] channel images for the overlay, keyed by
        # (patch index, channel, display window).  This is what stops a tick
        # from re-running a percentile over every channel: the blend itself is
        # sub-millisecond, the mapping is not.  Cleared wherever the raw patch
        # cache is cleared.
        # The window's OWN intermediate arrays, for the frames it still
        # draws immediately (a patch switch, a mode switch, a restore). The
        # frame clock's publishes are computed by `_compose_worker`, which
        # owns a cache of its own -- one dict mutated from two threads is a
        # different bug every time.
        self._overlay_display_cache = preview_compose.PreviewCache()
        self._signal_cache = preview_compose.PreviewCache()
        # What each patch still wants that its RUNNING loader is not fetching.
        # Per channel, not a flag: a read that fails must not take a tick made
        # while it ran down with it.
        self._pending_channel_demand: dict = {}   # patch -> {channel, ...}
        # What each running loader was asked for, so a failure can be blamed on
        # the right channels and nothing else.
        self._loader_channels: dict = {}          # patch -> {channel, ...}
        # Channels whose read failed for this patch.  Not retried on their own;
        # a user ticking the channel again clears the mark.
        self._failed_channels: dict = {}          # patch -> {channel, ...}
        # True while a saved display state is being put back, so the per-change
        # handlers stay quiet and the reconcile at the end is the only one.
        self._restoring_display_state = False
        self._preview_update_pending = False
        # The frame clock's whole state: the newest input revision not yet
        # drawn (None = nothing pending), how many inputs have been merged
        # into it, whether a frame is being drawn right now, when the last
        # one went out, and when the newest input arrived. See
        # `_schedule_preview_update`.
        self._frame_input_rev = 0
        self._frame_pending_rev = None
        self._frame_drawing_rev = None
        # The thread that turns a snapshot into pixels, created on first use.
        # `_dataset_gen` is the structural identity a result is checked
        # against: it moves whenever the pixels this window is about to draw
        # stop being the ones a pending frame was computed from.
        self._compose_worker = None
        self._retired_compose_workers = []
        self._dataset_gen = 0
        self._frame_request_id = 0
        self._frame_inflight_request = None
        self._frame_coalesced = 0
        self._frame_in_flight = False
        self._frame_last_publish = 0.0
        self._frame_input_at = 0.0
        # The settings a segmentation search or a fused.zarr run will use, as
        # opposed to the ones on screen, are held by the FUSION MODEL. This
        # window no longer keeps a second copy: it writes the file, and hands
        # the model what it wrote.
        self._fused_zarr_path    = None
        self._rois               = []
        self._active_roi         = None
        self._disabled_region_ids = set()
        self._roi_slide_id = ""
        self._selected_step1_patch_idx = -1
        self._corrected_zarr_path = ""
        self._corrected_zarr_mode = ""
        self._corrected_decisions = {}
        self._params_source      = None  # 'phase2'|'loaded'|'manual' — tracks how params were set
        self.is_sequential_flow  = False
        self.step0_output        = {}
        self.step1_output        = None
        self.step2_output        = None
        self.step3_output        = None
        self.step0_done          = False
        self._step1_context_ready = False
        self.step1_done          = False
        self.step2_done          = False
        self.step3_done          = False
        self.step4_done          = False
        self._current_step       = 0
        self._gui_work_dir       = ""
        # Highest Step0 dataset generation this window has already invalidated
        # for.  A repeated notification for the same committed generation is a
        # no-op (the signal is idempotent by generation, not by identity).
        self._dataset_gen_seen    = 0
        # Full-fusion job state, declared here rather than appearing when
        # `_save()` first runs, so every teardown path can reason about it.
        self._fusion_worker       = None
        self._fusion_dialog       = None
        self._fusion_token        = None   # identity of the job that may write
        self._fusion_run_id       = 0
        # Threads that were asked to stop but had not finished yet.  A strong
        # reference is kept until the thread physically ends, so the C++ object
        # is never destroyed while it is still running.
        self._retired_fusion_workers = []
        # Block A6 G1: what waits for the current job's thread to PHYSICALLY
        # end (closing the dialog, unlocking, the result box), and whether the
        # user has pressed Cancel on it.
        self._fusion_exit_actions = []
        self._fusion_stopping     = False
        # Block RM (§5): the fuse run a running Generate will publish
        # {"run", "upstream", "worker", "params"}; None otherwise.
        self._rm_pending_fuse = None
        self._rm_fuse_mode = False

        self._preload_debounce = QTimer()
        self._preload_debounce.setSingleShot(True)
        self._preload_debounce.timeout.connect(self._preload_all_patches)

        self._prev_timer = QTimer()
        self._prev_timer.setSingleShot(True)
        # PreciseTimer, because this is a frame clock: Qt's default coarse
        # timer may fire up to 5% early or late, and a slot that fires early
        # publishes a frame the budget had not paid for yet.
        self._prev_timer.setTimerType(Qt.PreciseTimer)
        # The frame clock's slot. While a control is being dragged the timer
        # is armed once and left alone, so frames go out every
        # PREVIEW_FRAME_MS and the newest state is the one drawn; it is NOT
        # restarted per event, which is what made a drag publish only after
        # the hand stopped. See `_schedule_preview_update`.
        self._prev_timer.timeout.connect(self._apply_pending_preview_update)

        self._step1_restore_active = False
        # The GUI thread's own heartbeat, with the switch off it is None and
        # no timer exists. It is what turns "the window froze" into a number
        # with a callback beside it.
        self._perf_heartbeat = perf_trace.start_heartbeat(
            self, label="main", gap_ms=os.environ.get("BLOCK01_PERF_GAP_MS") or None)
        # A name for this run, so lines appended to a log that already holds
        # an older run can be told apart without anyone deleting evidence.
        perf_trace.announce_run(step="startup")
        # Block A9-M: the scripted baseline run (tracing on and a scenario set)
        self._a9_driver = None
        if os.environ.get("BLOCK01_A9_SCRIPT") and perf_trace.enabled():
            from ..scripts import a9_drive
            self._a9_driver = a9_drive.attach(self)
        self._step1_session_timer = QTimer()
        self._step1_session_timer.setSingleShot(True)
        self._step1_session_timer.timeout.connect(self._save_step1_session)

        self._build_ui()

    def _set_gui_work_dir(self, path):
        """Keep GUI file dialogs aligned with the active ROI/step directory."""
        if not path:
            return
        path = os.path.abspath(path)
        self._gui_work_dir = path
        if hasattr(self, "_out_path_edit"):
            self._out_path_edit.setText(path)

    def current_gui_work_dir(self):
        return self._gui_work_dir or (
            self._out_path_edit.text().strip()
            if hasattr(self, "_out_path_edit") else ""
        )

    # ── UI ──────────────────────────────────────────────────────────

    def _build_ui(self):
        outer_w = QWidget()
        self.setCentralWidget(outer_w)
        outer_lay = QVBoxLayout(outer_w)
        outer_lay.setContentsMargins(0, 0, 0, 0)
        outer_lay.setSpacing(0)

        step_bar = QHBoxLayout()
        step_bar.setObjectName("block01_step_bar")
        step_bar.setContentsMargins(8, 4, 8, 4)
        # The step bar (docs/v17_desktop_ui_plan.md phase 1): each step is a
        # themed label, the current one flagged `on` (`_set_step_active`).
        self._step0_lbl = QLabel("● Step 0: Setup & Preprocessing")
        self._step1_lbl = QLabel("○ Step 1: Fusion")
        self._step2_lbl = QLabel("○ Step 2: Segmentation & Merge")
        self._step3_lbl = QLabel("○ Step 3: QC Viewer")
        self._step4_lbl = QLabel("○ Step 4: Feature Extraction")
        # Regions (docs/region_qc_module_plan.md, user ruling 2026-10-18):
        # "Step 0.5" between Step0 and Step1 -- TMA cores and blur / fold
        # exclusion annotation; a label like the steps'.
        self._regions_lbl = QLabel("○ Step 0.5: Regions")
        for lbl in (self._step0_lbl, self._step1_lbl, self._step2_lbl, self._step3_lbl,
                    self._step4_lbl, self._regions_lbl):
            theme.role(lbl, "step", on="1" if lbl is self._step0_lbl else "0")
            lbl.setStyleSheet("font-size:12px;padding:4px 12px;")   # geometry: its own
        for lbl, handler in (
            (self._step0_lbl, self._go_to_step0),
            (self._step1_lbl, self._go_to_step1),
            (self._step2_lbl, self._go_to_step2),
            (self._step3_lbl, self._go_to_step3),
            (self._step4_lbl, self._go_to_step4),
            (self._regions_lbl, self._go_to_regions),
        ):
            lbl.setCursor(Qt.PointingHandCursor)
            lbl.mousePressEvent = lambda _ev, fn=handler: fn()
        def _arrow():
            return theme.role(QLabel("  →  "), "stepsep")
        step_bar.addWidget(self._step0_lbl)
        step_bar.addWidget(_arrow())
        step_bar.addWidget(self._regions_lbl)
        step_bar.addWidget(_arrow())
        step_bar.addWidget(self._step1_lbl)
        step_bar.addWidget(_arrow())
        step_bar.addWidget(self._step2_lbl)
        step_bar.addWidget(_arrow())
        step_bar.addWidget(self._step3_lbl)
        step_bar.addWidget(_arrow())
        step_bar.addWidget(self._step4_lbl)
        step_bar.addStretch()
        self._settings_button = QToolButton()
        self._settings_button.setText("⚙")
        self._settings_button.setToolTip("Settings")
        theme.role(self._settings_button, "ghost")
        self._settings_button.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self._settings_button)
        self._update_action = menu.addAction("Update")
        self._update_action.triggered.connect(self._start_update_check)
        menu.addAction("Light/Dark").triggered.connect(self._toggle_theme)
        self._export_action = menu.addAction("Export settings…")
        self._export_action.triggered.connect(self._export_settings)
        menu.aboutToShow.connect(lambda: self._export_action.setEnabled(self._step0.loader is not None))
        self._settings_button.setMenu(menu)
        self._settings_button.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0px; }")
        step_bar.addWidget(self._settings_button)
        self._update_signals = _UpdateSignals(self)
        self._update_signals.result.connect(self._update_checked)
        self._update_pending = None
        self._update_close_accepted = False
        self._update_closing = False

        # ── Block01 chrome: the global windows, reachable from EVERY step ──
        #
        # Outside the stacked widget on purpose. The per-step buttons on the
        # Step0 and Step1 pages disappear with their page, so in Step2 and
        # Step3 the only way back to a closed Intensity window or Tissue
        # Preview was to walk back to Step1 -- which is not "a global window
        # for the whole session", it is a Step1 window that happens to stay
        # open. These three are always there and resolve to the same
        # instances the page buttons do.
        # NO BUTTONS IN THE STEP BAR (user ruling, 2026-09-15). Three stood
        # here and none was asked for: `Intensity…`, `Weights…` -- which
        # opened a whole window duplicating Step1's own row editors -- and a
        # second `🗺 Tissue Preview` beside the one Step0 already has next to
        # Load. Two buttons for one window is one too many; the entries that
        # were always there are the pages' own.
        # v14.1: top-nav Skip → Step2/3/4 buttons and the Step 1.5 workflow entry
        # were removed. Direct navigation is still available via the step labels
        # above. The Step15BackgroundCorrectionPage widget and its set_context
        # injection path are still built at startup (stack index 5), but no UI
        # entry reaches the page (`_go_to_step1_5` is called only by tests):
        # background correction and Channel Remap moved into Step0, and
        # step1_5/ configs are read only as a legacy fallback.

        # (#11) The redundant "Next" button was removed — navigation is entirely
        # via clicking the step names in the top nav. The button object is kept
        # (NOT added to the bar, NOT connected) only so the shared
        # _update_next_button() state-updater and its many call sites stay
        # working unchanged; it is never shown or clickable.
        self._btn_next = QPushButton("Next")
        self._btn_next.setEnabled(False)
        self._btn_next.setVisible(False)
        self._update_next_button()
        outer_lay.addLayout(step_bar)

        self._stack = QtWidgets.QStackedWidget()

        # ── THE one public channel panel ──────────────────────────────────
        #
        # Step0, Step1, Step2 and Step3 edit channels in ONE component, and
        # that component is mounted in each step's own `Channels` panel --
        # Step0's is the visual master and the others reuse it. It used to
        # be parked in a splitter beside the stacked pages, which left Step0
        # with two panels (its own frame, emptied, and the dock's) and took a
        # column of the window away from the viewer. The dock is built here
        # because Block01 owns its lifetime; where it is SHOWN follows the
        # step (`_mount_channels_dock`).
        self._channel_dock = self._display.ensure_channel_dock()
        outer_lay.addWidget(self._stack, stretch=1)

        self._step0 = Step0Page(display_services=self._display)
        # WHERE STEP0 IS LOOKING, into the one shared camera (C4.5a). A
        # plain callable rather than a signal: one writer, one reader, and
        # the window refuses it while another step is on screen.
        self._step0.camera_sink = self._on_step0_camera
        self._step0.camera_jump_sink = self._on_step0_jump
        self._step0.step0_complete.connect(self._on_step0_complete)
        self._step0.before_product_swap = self._before_product_swap
        # A committed dataset switch invalidates every Step1 fact that was
        # derived from the previous dataset.  This is a different event from
        # step0_complete (Save/handoff) and must not be folded into it.
        self._step0.dataset_committed.connect(self._on_step0_dataset_committed)
        # Block RM (§9): Step0's chooser deletes through the window, which
        # knows whether anything is running and what it holds open.
        self._step0.deletion_blocker = self._busy_reason
        self._step0.roi_for_patch_chosen = self._step0_patch_choose_roi
        self._step0.roi_blocks_changed = self._sync_step0_roi_blocks
        self._step0.roi_blocks_deleting = self._step0_rois_deleting
        self._step0._roi_strip.chosen.connect(self._choose_step0_roi)
        self._step0._roi_strip.visibility_changed.connect(lambda i, shown: self._toggle_roi(i, shown, step0=True))
        self._step0.delete_run = self._rm_delete_run
        self._step0._btn_apply_settings.clicked.connect(self._choose_settings_file)
        # ROI/patch edits made anywhere are published by Step0's writer; Step1
        # re-reads them from that commit instead of keeping its own copy.
        self._step0.geometry_committed.connect(self._on_step0_geometry_committed)
        # The published handoff stopped matching the geometry in memory and no
        # replacement could be published: fail closed rather than let Step1 keep
        # using results computed for geometry that is gone.
        self._step0.handoff_invalidated.connect(self._on_step0_handoff_invalidated)
        # All steps share the window; invalidate the affected overlay pixels.
        self._display.state.mapping_changed.connect(
            self._on_display_mapping_changed)
        self._stack.addWidget(self._step0)

        self._ome_path_edit = self._step0._ome_path_edit
        self._out_path_edit = self._step0._out_path_edit

        # THE PAGE FRAME (block A1b): one geometry for every step page --
        # margins, title slot, tab row, columns, tool row, bottom slot. Step0
        # measures the numbers once when it assembles its own frame (S2) and
        # every other page reads the same object.
        self._frame_metrics = self._step0.frame_metrics
        page1_w = StepFrame(self._frame_metrics, _free_the_tab_bar)
        self._step1_frame = page1_w
        root = page1_w.root_layout

        # The title line IS the step's bar: the name on the left, the entry to
        # the one shared Tissue Preview on its right. The button is the same
        # object it has always been -- only where it sits changed.
        title_bar = self._themed_title_bar()
        self._step1_title_bar = title_bar
        title_row = QHBoxLayout(title_bar)
        title_row.setContentsMargins(8, 4, 8, 4)     # Step0's bar's insets
        title = self._step_title_label(
            "Step 1 — Channel Fusion + Preliminary Segmentation")
        title_row.addWidget(title)
        title_row.addStretch()
        # The ONE Tissue Preview / ROI Navigator belongs to Block01: the
        # display services construct, hold and close it, and every step's
        # button -- this one included -- resolves to that one instance. No
        # step builds a popup, an OverviewPanel over it, or a second ROI/patch
        # model.
        # Step0's name and Step0's look (user ruling, 2026-09-23).
        self._btn_step1_tissue_nav = QPushButton("Tissue Navigator")
        self._btn_step1_tissue_nav.setToolTip(
            "Open the shared Tissue Navigator. One window for the whole "
            "session: the same ROI and patches, and the picture follows "
            "whichever step you are in.")
        theme.adopt(self._btn_step1_tissue_nav, self._step0._btn_tissue_nav)
        self._btn_step1_tissue_nav.clicked.connect(self._show_tissue_navigator)
        title_row.addWidget(self._btn_step1_tissue_nav)
        page1_w.set_title(title_bar)

        main_split = page1_w.splitter
        self._step1_main_split = main_split

        # Left: the channel panel, plus the entry to the shared Tissue Preview.
        # ROI and patch geometry are Step0's to publish, but Step1 does edit
        # patches and may delete an ROI — both go through Step0's one model and
        # its writer, never through a Step1 copy.
        left = QWidget()
        # NO FIXED FLOOR (user ruling, 2026-09-23). A hard 300 px here sat in
        # a tab widget the splitter could squeeze to 1 px, so dragging the
        # handle left pushed the panel's right edge, its scroll bar and Save
        # Fusion Settings under the viewer. The floor is the content's own
        # minimum now, and the tab widget below holds to it -- as Step0's
        # column does.
        left.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        # Step0's column paints its channel panel under `background:#1c1c1c`
        # (its Section C), which is also what draws the list's scroll bar.
        # The same rule here makes the two panels the same to the pixel.
        left.setAutoFillBackground(True)
        self._step1_left_panel = left
        ll = QVBoxLayout(left)
        # 3 px on top: Step0's Channels frame sits that much lower in its tab
        # page (Section C's margin), and the two frames start on one line.
        ll.setContentsMargins(0, 3, 0, 0)
        ll.setSpacing(4)
        # No "① ROI / Patch Overview" heading: this column is the `Channels`
        # tab now, and the tab already names it.
        self._btn_step1_intensity = QPushButton("Intensity…")
        self._btn_step1_intensity.setToolTip(
            "Open the shared Intensity window on the current channel. "
            "One window for the whole session, with one set of "
            "Min/Max/Gamma — editable here and in every other step.")
        # STEP0'S BUTTON, EXACTLY (user ruling, 2026-09-23): the same look,
        # and -- below -- the same place in the same header row.
        theme.adopt(self._btn_step1_intensity, self._step0._btn_intensity_window)
        self._btn_step1_intensity.clicked.connect(self._show_intensity_window)
        # It is laid out INSIDE the `Channels` frame below, where Step0 keeps
        # it (`Step0Page._build_ui`'s All row): it edits the selected channel,
        # so it belongs with the channel list in both steps.

        # The one channel panel lives here, in the column the removed tissue
        # thumbnail left empty.  It is constructed in its final home rather than
        # built elsewhere and reparented, so there is never a moment with two
        # parents or two instances.
        # The SAME outer Channels frame Step0 draws: one border, one title
        # rule, one set of colours, from `channel_dock.template`. Step1 used
        # to carry a plain bold label instead, so the two steps framed the
        # same list differently.
        # `Channels`, as in Step0 (user ruling, 2026-09-23).
        channels_box = QtWidgets.QGroupBox("Channels")
        channel_template.apply_frame_style(channels_box)
        channels_box_lay = QVBoxLayout(channels_box)
        channels_box_lay.setContentsMargins(4, 4, 4, 4)
        channels_box_lay.setSpacing(4)
        # STEP0'S HEADER ROW, rebuilt here (user ruling, 2026-09-23):
        # `Show all` on the left, where Step0 has `Method ▾` and as wide as
        # Step0 draws it, `Intensity…` right after it, as in Step0, and the
        # same rule under the row.
        #
        # `Show all` here IS the Step1 tick, swept: the dock's own
        # `set_all_visible`, which puts each channel through the same
        # `use_channel` command a row's tick does. Channels that are not
        # bulk-toggleable (the nucleus) are left alone, as in Step0.
        self._step1_cb_all = _WidthMatchedCheckBox(
            "Show all", self._step0._method_all)
        self._step1_cb_all.setStyleSheet(self._step0._cb_all.styleSheet())
        self._step1_cb_all.setToolTip(
            "Tick or untick every marker channel -- the same command as "
            "ticking each row.")
        self._step1_cb_all.toggled.connect(
            lambda on: self._channel_dock.set_all_visible(bool(on)))
        header_row = QHBoxLayout()
        # Step0's own insets inside the same frame: its Channels layout keeps
        # the style's margins and spacing, this frame's layout uses 4px, so
        # the row makes up the difference itself and the list below keeps
        # the width it has.
        s0_host = self._step0._channels_host
        s0_margins = s0_host.getContentsMargins()
        box_margins = channels_box_lay.getContentsMargins()
        header_row.setContentsMargins(
            s0_margins[0] - box_margins[0], s0_margins[1] - box_margins[1],
            s0_margins[2] - box_margins[2], 0)
        header_row.setSpacing(s0_host.itemAt(0).layout().spacing())
        header_row.addWidget(self._step1_cb_all)
        header_row.addWidget(self._btn_step1_intensity)
        header_row.addStretch()
        channels_box_lay.addLayout(header_row)
        header_rule = QtWidgets.QFrame()
        header_rule.setFrameShape(QtWidgets.QFrame.HLine)
        header_rule.setStyleSheet("color:#333;")
        channels_box_lay.addWidget(header_rule)
        self._step1_header_row = header_row
        # The panel EDITS Block01's fusion model; it does not own it. Handed
        # in at construction, so there is never a moment when a second model
        # exists to be written to.
        # THE PUBLIC DOCK IS HANDED IN AT CONSTRUCTION, so this panel never
        # builds a private channel list at all -- not even one to hide. What
        # is left of it is Step1's own strip: the read-only nucleus line,
        # Reset weights and Load weights.
        # STEP1'S HOST for the one public panel: the same `Channels` frame,
        # with the dock's list above Step1's own tools (the read-only nucleus
        # line, Reset weights, Load weights).
        self._step1_channels_host = channels_box_lay
        self.config = ConfigPanel([], fusion=self._display.fusion,
                                  channel_dock=self._channel_dock)
        # Block A1b S1: no inset of its own inside the Channels frame, so its
        # Reset / Load row stands where Step3's does. Set on THIS instance
        # (the only one); the ConfigPanel class keeps its default.
        self.config.layout().setContentsMargins(0, 0, 0, 0)
        # This panel speaks for STEP1, so its restores write Step1's display
        # answers wherever the user is standing.
        self.config.display_scope = self._DISPLAY_SCOPES.get(1, "")
        # A TOOL STRIP, NOT A LIST. While this panel still built the private
        # channel rows it had to be tall and to expand; since the rows moved
        # to the one public dock it has two lines in it, and an Expanding
        # policy with a 220px floor simply stretched those two lines apart --
        # the empty band between `Nucleus:` and Reset/Load weights. It hugs
        # its content now and the expanding space in the `Channels` frame
        # goes to the dock's list, which is what grows.
        self.config.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)
        self.config.config_changed.connect(self._on_cfg_changed)
        # THE DISPLAY TICK, from its one owner. It used to come from the
        # Step1 panel's signal, which is a widget saying what a widget did:
        # a tick in Step0's list, in Step3's overlay or in the public dock
        # while another step was on screen never reached this window. The
        # shared state announces every one of them, once, whoever ticked.
        self._display.state.visibility_changed.connect(
            self._on_channel_visibility_changed)
        # ONE refresh owner for the science, wherever the command came from:
        # a row here, Step3's rows, a restore. The
        # per-field signals are for the ROWS to follow; this window follows
        # the draft itself, so one logical command leaves one repaint, one
        # frame request, one dirty recompute and one session save -- even
        # when that command moved two fields (a first enable answers the
        # weight as well as the participation).
        self._display.fusion.draft_changed.connect(self._on_fusion_draft_changed)
        # The montage follows the same owners as the viewer: a tick, a colour,
        # a window or the draft re-composes it from its channel cache.
        for _sig in (self._display.state.visibility_changed, self._display.state.color_changed,
                     self._display.state.mapping_changed, self._display.fusion.draft_changed):
            _sig.connect(lambda *_a: self._schedule_montage())
        # ...and ONE notice for a session restore, which may move the display
        # half alone (same slide, same draft, other ticks or colours). The
        # draft signal cannot speak for that case, and following the display
        # field signals would refresh once per field.
        self._display.session_restored.connect(self._on_session_restored)
        self.config.current_channel_changed.connect(self._on_current_channel_changed)
        self.config.color_changed.connect(self._on_channel_color_changed)
        # ...and the other direction: a colour picked in the Intensity window
        # or in Step0 is the same channel's colour.
        self._step0.channel_color_changed.connect(
            self._on_step0_channel_color_changed)
        channels_box_lay.addWidget(self.config, stretch=1)
        ll.addWidget(channels_box, stretch=1)
        self._step1_channels_box = channels_box
        # `Save Fusion Settings` follows this frame's width and left edge.
        self._step1_channels_watcher = _GeometryWatcher(
            channels_box, lambda: self._follow_step1_channels_box())

        # The commit point for everything above it. The preview follows the
        # panel live; a segmentation search and the final fused.zarr run on
        # what this button froze, so the two can be told apart.
        self._btn_save_fusion_settings = QPushButton("Save Fusion Settings")
        self._btn_save_fusion_settings.setToolTip(
            "Freeze the ticked channels, their weights and their Min/Max/Gamma "
            "as the settings segmentation and fused.zarr will run on. The "
            "preview keeps following what you change afterwards.")
        theme_widgets.button(self._btn_save_fusion_settings, "panel",
                             "font-size:11px;padding:3px 8px;")
        self._btn_save_fusion_settings.clicked.connect(self._on_save_fusion_settings_clicked)
        # Laid out in the page's bottom bar, where `← Back to Step 0` was
        # (user ruling, 2026-09-23); the Channels frame takes this column's
        # full height.
        # NEITHER LINE UNDER THE BUTTON IS ON SCREEN (user ruling,
        # 2026-09-23): `Unsaved fusion changes` / `Fusion settings saved` and
        # the ROI/patch summary. Both are kept, parented and hidden, so the
        # code that writes them needs no guard; the height goes to the
        # Channels frame above.
        self._fusion_settings_label = QLabel("Unsaved fusion changes", left)
        self._fusion_settings_label.setProperty("ds", "g2_fusion_unsaved")
        self._fusion_settings_label.setStyleSheet("font-size:10px;")
        self._fusion_settings_label.setVisible(False)

        self.roi_status = QLabel("No ROI loaded", left)
        self.roi_status.setAlignment(Qt.AlignCenter)
        self.roi_status.setWordWrap(True)
        self.roi_status.setProperty("ds", "g2_888")
        self.roi_status.setStyleSheet("font-size:10px;")
        self.roi_status.setVisible(False)

        # LEFT COLUMN = two tabs. `Channels` is the column above; `Method &
        # Parameters` is the segmentation settings panel, which used to own a
        # third column of its own. One column, switched, so the picture on the
        # right gets the width the third column was taking.
        # The frame's left tabs (block A1b S1). THE TAB BAR MAY NOT SET THE
        # COLUMN'S FLOOR -- two full labels measure ~300px -- so the labels
        # elide and the bar scrolls (`_free_the_tab_bar`, applied by the
        # frame); the floor is the channel rows' own (`_hold_step1_channel_floor`).
        left_tabs = page1_w.left_tabs
        self._step1_left_tabs = left_tabs
        # "Fusion" (user ruling, 2026-09-24): the frame inside is titled
        # `Channels` as in Step0, and the tab had the same word over it. What
        # the tab defines is the fusion -- ticks, weights, Save Fusion
        # Settings -- and with `Pre-segmentation` beside it the two tabs are
        # the two halves of the step's title.
        left_tabs.addTab(left, "Fusion")

        pw = QWidget()
        pw.setMinimumSize(300, 300)
        pw.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        pl = QVBoxLayout(pw)
        pl.setContentsMargins(0, 0, 0, 0)
        # No "③ Preview" heading and no Fusion colour legend: the tab names
        # the picture and the two mode buttons say which one is up.
        self._btn_mode_overlay = QPushButton("Overlay")
        self._btn_mode_fusion = QPushButton("Fusion")
        for btn, mode in ((self._btn_mode_overlay, STEP1_PREVIEW_OVERLAY),
                          (self._btn_mode_fusion, STEP1_PREVIEW_FUSION)):
            btn.setCheckable(True)
            # one definition, shared with the Pre-seg Results montage's pair
            theme_widgets.button(btn, "toggle", "padding:2px 10px;font-size:10px;")
            btn.setStyleSheet(btn.styleSheet() + "QPushButton:checked{font-weight:bold;}")
            btn.clicked.connect(lambda _c, m=mode: self.set_preview_mode(m))
        self._btn_mode_overlay.setToolTip(
            "Show the ticked channels in their own colours, using the Intensity "
            "window's Min/Max/Gamma. Fusion weights are not used here.")
        self._btn_mode_fusion.setToolTip(
            "Show the Step1 fusion: nucleus, group and channel weights, "
            "cyto in red and nucleus in blue.")
        # The two mode buttons are laid out ON THE PATCH ROW below (user
        # ruling, 2026-09-23), not on a row of their own.

        # PATCH SELECTOR. The inline strip is capped at
        # `STEP1_INLINE_PATCH_BUTTONS`, so the row's width no longer grows
        # with the patch count: measured before this cap, twenty patches made
        # the strip 916 px wide and put the last button's right edge at 1309 px
        # in a 1400 px window. Everything -- including whatever the strip
        # cannot show -- is reachable from the "Patch" menu, which is the
        # row's title and its dropdown at the same time.
        sel_row = QHBoxLayout()
        # THE SHARED STRIP (plan step 3): the same component Step3 shows. The
        # old names stay, as aliases of its widgets and of its lists (which
        # are refilled, never replaced), so nothing that reads them moves.
        self._patch_strip = PatchStrip(self)
        # looked up at click time, as the old per-button lambdas did
        self._patch_strip.chosen.connect(self._select_step1_patch_choice)
        self._patch_menu_btn = self._patch_strip.menu_button
        self._patch_menu = self._patch_strip.menu
        #: One action per patch, in patch order. Derived from
        #: `_all_patches` on every rebuild -- never a second patch model.
        self._patch_menu_actions = self._patch_strip.menu_actions
        self._roi_strip = RoiStrip(self, choose_current=True)
        self._roi_strip.chosen.connect(self._choose_roi)
        self._roi_strip.visibility_changed.connect(self._toggle_roi)
        self._roi_lock_timer = QTimer(self)
        self._roi_lock_timer.timeout.connect(self._refresh_roi_lock)
        self._roi_lock_timer.start(150)
        sel_row.addWidget(self._patch_strip.holder())
        self._patch_sel_btns = self._patch_strip.buttons
        self._patch_sel_container = self._patch_strip.container
        sel_row.addStretch()
        sel_row.addWidget(self._btn_mode_overlay)
        sel_row.addWidget(self._btn_mode_fusion)
        # No "Smooth" button any more (backlog 21): smooth is what
        # `gpu_memory` starts with (on, unless BLOCK01_SMOOTH=0).
        self._btn_tma_cores_step1 = self._tma_cores_button("step1")
        sel_row.addWidget(self._btn_tma_cores_step1)
        sel_row.addWidget(self._exclusions_button("step1"))
        sel_row.addSpacing(8)
        # The frame's tool row (block A1b S1): a fixed height, the same in
        # every step, so the viewer under it starts on the same line.
        self._step1_tool_row = page1_w.tool_row(pl, sel_row)
        self._step1_patch_row = sel_row

        # NEITHER STATUS ROW IS LAID OUT (user ruling, 2026-09-23). Their
        # messages go to the terminal (`_TerminalStatus`) and the two rows'
        # height goes to the viewer. Parented to the page and hidden, so
        # neither can come up as a window of its own.
        self.patch_cache_status = _TerminalStatus(" ", parent=pw)
        self.patch_cache_status.setAlignment(Qt.AlignCenter)
        self.patch_cache_status.setWordWrap(False)
        self.patch_cache_status.setFixedHeight(18)
        self.patch_cache_status.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.patch_cache_status.setProperty("ds", "g2_777")
        self.patch_cache_status.setStyleSheet("font-size:10px;padding:0px;")
        self.patch_cache_status.setVisible(False)

        self.prev_status = _TerminalStatus(
            "Please define a patch in Step 0 first", parent=pw)
        self.prev_status.setAlignment(Qt.AlignCenter)
        self.prev_status.setProperty("ds", "g2_777")
        self.prev_status.setStyleSheet("font-size:10px;")
        self.prev_status.setWordWrap(False)
        self.prev_status.setFixedHeight(22)
        self.prev_status.setVisible(False)

        sel_row.addWidget(self._roi_strip)                 # last, at the right end
        self.prev_gv = pg.GraphicsLayoutWidget()
        self.prev_gv.setBackground("#111")
        self.prev_gv.setMinimumSize(300, 280)
        self.prev_gv.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.prev_vb = self.prev_gv.addViewBox()
        self.prev_vb.setAspectLocked(True)
        self.prev_vb.invertY(True)
        self.prev_img = pg.ImageItem()
        self.prev_vb.addItem(self.prev_img)
        pl.addWidget(self.prev_gv, stretch=1)
        self.viewer_tab = pw

        right_tabs = page1_w.right_tabs
        self.right_tabs = right_tabs
        self._step1_right_tabs = right_tabs
        self._step1_right_split = None

        method_params_tab = QWidget()
        method_params_tab.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        method_params_lay = QVBoxLayout(method_params_tab)
        method_params_lay.setContentsMargins(0, 0, 0, 0)
        method_params_lay.setSpacing(0)
        self.method_params_tab = method_params_tab

        method_params_scroll = QtWidgets.QScrollArea()
        method_params_scroll.setWidgetResizable(True)
        method_params_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        method_params_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        method_params_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        method_params_scroll.viewport().setAutoFillBackground(False)
        method_params_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._step1_method_params_scroll = method_params_scroll

        self.search = SearchCtrlPanel()
        self.search._method_params_scroll = method_params_scroll
        self.search.setMinimumHeight(390)
        self.search.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.search.params_ready.connect(self._on_params_ready)
        self.search.method_changed.connect(self._on_step1_segmentation_mode_changed)
        method_params_scroll.setWidget(self.search)
        # The Patches strip heads the tab (plan block A1): which patches a
        # pre-segmentation run takes. Its delete and rename go to Step0, the
        # patches' one owner, through the same path a navigator edit takes.
        self._preseg_patches = PatchesPanel()
        self._preseg_patches.delete_requested.connect(self._on_preseg_patch_delete)
        self._preseg_patches.rename_requested.connect(self._on_preseg_patch_rename)
        self._preseg_patches.random_requested.connect(self._on_random_patches_requested)
        self._preseg_patches.delete_selected_requested.connect(self._on_preseg_patches_delete)
        self._random_patch_job = RandomPatchJob(self)
        self._random_patch_job.finished.connect(self._on_random_patches_done)
        method_params_lay.addWidget(self._section_box("Patches", self._preseg_patches))
        # The Methods part under it (plan block B): methods and their
        # parameter lists, the task total, plans saved and loaded. It runs
        # nothing -- that is block C.
        self._preseg_methods = MethodsPanel()
        self._preseg_patches.selection_changed.connect(
            lambda ids: self._preseg_methods.set_patch_count(len(ids)))
        self._preseg_patches.selection_changed.connect(
            lambda _ids: self._show_montage_patches())
        self._preseg_methods.save_plan_requested.connect(self._on_save_preseg_plan_clicked)
        self._preseg_methods.load_plan_requested.connect(self._on_load_preseg_plan)
        method_params_lay.addWidget(self._section_box("Methods", self._preseg_methods))
        # Run / Stop and the Results list (plan block C, step 4): a list, no
        # images -- the outlines come with block D. Nothing is chosen until
        # the user presses Use.
        self._preseg_job = None
        self._preseg_run = None
        self._preseg_records = {}
        self._preseg_selected = None          # {"run": run, "combo_id": id}
        self._preseg_sig = _PresegSignals(self)
        self._preseg_sig.record.connect(self._on_preseg_record)
        self._preseg_sig.finished.connect(self._on_preseg_finished)
        self._preseg_methods.run_requested.connect(self._on_preseg_run)
        self._preseg_methods.stop_requested.connect(self._on_preseg_stop)
        self._preseg_results = ResultsPanel()
        self._preseg_results.use_requested.connect(self._on_preseg_use)
        # how each combination draws on the montage lives in its own box
        self._preseg_results.style_changed.connect(
            lambda cid, style: self._preseg_montage.set_style(cid, style))
        self._montage_outlined = {}             # (run_id, task_id) -> {kind: outlines}
        method_params_lay.addWidget(self._section_box("Results", self._preseg_results), 1)
        method_params_lay.addWidget(method_params_scroll)
        # Block E (plan 5; user ruling 2026-09-25): the old Phase1 / Phase2
        # panel is kept, off the screen.
        method_params_scroll.setVisible(False)

        patch_results_tab = QWidget()
        patch_results_tab.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        patch_results_lay = QVBoxLayout(patch_results_tab)
        patch_results_lay.setContentsMargins(0, 0, 0, 0)
        patch_results_lay.setSpacing(0)
        self.patch_results_tab = patch_results_tab
        self.result_grid = ResultGridPanel()
        self.result_grid.setMinimumHeight(120)
        self.result_grid.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.result_grid.param_selected.connect(self._on_param_sel)
        patch_results_lay.addWidget(self.result_grid)

        # The segmentation settings live in the LEFT column now; the right
        # column is the picture and the results of running on it.
        # "Pre-segmentation" (user ruling, 2026-09-24): patches, methods and
        # a trial run before the full segmentation. Was "Method & Parameters".
        left_tabs.addTab(method_params_tab, "Pre-segmentation")
        # `Save Fusion Settings` belongs to the Fusion tab (block B3, user
        # ruling 2026-09-27): hidden while Pre-segmentation is up, its place
        # KEPT so nothing below it moves.
        keep = self._btn_save_fusion_settings.sizePolicy()
        keep.setRetainSizeWhenHidden(True)
        self._btn_save_fusion_settings.setSizePolicy(keep)
        left_tabs.currentChanged.connect(self._follow_step1_left_tab)
        right_tabs.addTab(pw, "Viewer")
        right_tabs.addTab(patch_results_tab, "Patch Results")
        # Block E: the old Patch Results tab is kept, not shown (Pre-seg
        # Results replaces it).
        right_tabs.setTabVisible(right_tabs.indexOf(patch_results_tab), False)
        # The montage of a pre-segmentation run (plan block D, user ruling
        # 2026-09-24): a tab of its own; the old Patch Results stays as it is
        # until block E retires it.
        self._preseg_montage = MontageView()
        self._preseg_montage_supply = None
        self._montage_tab_index = right_tabs.addTab(self._preseg_montage, "Pre-seg Results")
        self._preseg_montage.level_wanted.connect(
            lambda _lvl, _stride: self._request_montage_images())
        self._preseg_montage.mode_requested.connect(self.set_preview_mode)
        self._preseg_montage.layers_changed.connect(lambda: self._schedule_montage())
        self._preseg_montage.paths_wanted.connect(self._on_montage_paths_wanted)
        right_tabs.currentChanged.connect(lambda _i: self._request_montage_images())
        # NOT A DEBOUNCE (user report 2026-09-25: Intensity drew only when the
        # drag paused -- a restarted timer never fires while the slider moves).
        # One frame at a time: a change is drawn at once if nothing is being
        # drawn, else as soon as the frame in flight is on screen, always with
        # the newest settings; while things move it is drawn at half the
        # resolution, and once they have been still for SETTLE ms, in full.
        self._montage_inflight = None          # generation being drawn
        self._montage_dirty = False
        self._montage_backend = None           # "gpu" | "cpu" once a supply exists
        self._montage_gpu_layer = None
        self._montage_gpu_factory = None       # a test's stand-in layer
        self._montage_plan = ([], [])
        self._montage_submit_pending = False
        self._montage_camera_timer = QTimer(self)
        self._montage_camera_timer.setSingleShot(True)
        self._montage_camera_timer.setInterval(MONTAGE_CAMERA_PLAN_MS)
        self._montage_camera_timer.timeout.connect(self._request_montage_images)
        self._montage_timer = QTimer(self)     # the settle: full resolution
        self._montage_timer.setSingleShot(True)
        self._montage_timer.setInterval(MONTAGE_SETTLE_MS)
        self._montage_timer.timeout.connect(self._request_montage_images)
        # There is no second channel view here any more.  The mirrored
        # "Channels" tab could not show the nucleus weight or any group weight,
        # so its "1.00" was never the effective weight, and its checkbox and
        # colour swatch wrote state nothing in Step1 read.  ConfigPanel is the
        # one channel state owner.
        left_tabs.setCurrentWidget(left)
        right_tabs.setCurrentWidget(pw)
        print("[Step1-Tabs] left tabs created")
        print("[Step1-Tabs] right tabs created")
        print("[Step1-Tabs] default tabs=Fusion | Viewer")

        # STEP0'S PROPORTION, taken from Step0 itself at runtime rather than
        # copied as a number -- see `_step0_left_fraction`. The stretch
        # factors are the fallback distribution for the moments before the
        # first measurement; no `setSizes` triple is set here, because an
        # absolute one fought them and pinned the picture to leftovers.
        main_split.setStretchFactor(0, 1)
        main_split.setStretchFactor(1, 2)
        # ...and HELD there. A QSplitter hands out its first widths by size
        # hint and only then honours the stretch factors, so the column that
        # asks for more keeps it until something drags the handle. Step0 pins
        # its own ratio the same way (`Step0Page._fix_split_ratio`).
        self._fix_step1_split_ratio()

        bot = page1_w.bottom_layout
        self._step1_bottom_bar = bot
        # NO `← Back to Step 0` ON SCREEN (user ruling, 2026-09-23): the step
        # bar already goes back. The button is kept, parented and hidden, for
        # the code that enables and disables it. `Save Fusion Settings` takes
        # its place (`_match_step1_bottom_bar`, `_follow_step1_channels_box`):
        #   * as WIDE as the Channels frame, and as far left, following it
        #     when the column is dragged;
        #   * as TALL as the BORDER of Step0's Per-Channel Decision frame --
        #     the border, not the title above it -- and level with it: its
        #     slot is as tall as that whole frame and the button sits at the
        #     slot's foot, which also keeps both Channels frames ending on
        #     the same line.
        self._btn_back_to_step0 = QPushButton("← Back to Step 0", page1_w)
        self._btn_back_to_step0.setStyleSheet(
            "QPushButton{color:#fa8;border:1px solid #fa8;border-radius:4px;padding:6px 16px;}"
            "QPushButton:hover{background:#321;}"
        )
        self._btn_back_to_step0.clicked.connect(self._go_to_step0)
        self._btn_back_to_step0.setVisible(False)
        save_slot = QWidget()
        save_slot_lay = QVBoxLayout(save_slot)
        save_slot_lay.setContentsMargins(0, 0, 0, 0)
        save_slot_lay.setSpacing(0)
        save_slot_lay.addStretch(1)
        save_slot_lay.addWidget(self._btn_save_fusion_settings)
        self._step1_save_slot = save_slot
        bot.addWidget(save_slot)
        bot.addStretch()
        # One button for every method (user ruling 2026-11-10, docs/
        # v17_step1_generate_decouple_plan.md): no pre-segmentation needed.
        self.btn_save = QPushButton("Generate DAPI input zarr")
        self.btn_save.setEnabled(False)
        # Step2's Run colours (user ruling 2026-11-03), no floppy-disk glyph
        theme_widgets.button(self.btn_save, "run",
                             "padding:8px 20px;font-size:13px;font-weight:bold;")
        self.btn_save.clicked.connect(self._save)
        self._force_dapi_zarr = QCheckBox("force_overwrite_zarr")
        self._force_dapi_zarr.setChecked(False)
        self._force_dapi_zarr.setProperty("ds", "g2_aaa")
        self._force_dapi_zarr.setStyleSheet("font-size:10px;")
        self._force_dapi_zarr.setToolTip("Regenerate Step1 fused/DAPI input zarr even when existing metadata matches.")
        bot.addWidget(self.btn_save)
        bot.addWidget(self._force_dapi_zarr)

        self._fusion_bar_widget = QWidget()
        fbl = QVBoxLayout(self._fusion_bar_widget)
        fbl.setContentsMargins(0, 2, 0, 2)
        fbl.setSpacing(2)

        self._fusion_pbar = QProgressBar()
        self._fusion_pbar.setRange(0, 100)
        self._fusion_pbar.setValue(0)
        self._fusion_pbar.setProperty("ds", "g2_progress_bar")
        self._fusion_pbar.setStyleSheet("QProgressBar{border-width:1px;border-style:solid;border-radius:3px;text-align:center;height:18px;}QProgressBar::chunk{border-radius:3px;}")
        fbl.addWidget(self._fusion_pbar)

        # Its words go to the terminal (block L1, user ruling 2026-09-25):
        # the Save progress is the modal dialog alone, so this bar is kept,
        # hidden, and never shown.
        self._fusion_lbl = _TerminalStatus("", tag="Step1-Fusion")
        self._fusion_lbl.setAlignment(Qt.AlignCenter)
        self._fusion_lbl.setProperty("ds", "g2_aaa")
        self._fusion_lbl.setStyleSheet("font-size:10px;")
        self._fusion_lbl.setWordWrap(True)
        fbl.addWidget(self._fusion_lbl)

        self._fusion_bar_widget.setVisible(False)
        root.addWidget(self._fusion_bar_widget)
        # NO outer QScrollArea. It sized the page by its content's size hint,
        # so the two columns were laid out for the hint and the picture never
        # got the width the window actually had. The page fills the stack
        # directly; the panels that need to scroll (Pre-segmentation) carry
        # their own scroll area.
        self._step1_page_widget = page1_w
        self._step1_scroll = None
        self._stack.addWidget(page1_w)
        # ...and the ratio is fixed when this page BECOMES VISIBLE, not only
        # when the window is resized. The app opens on Step0 and walks to
        # Step1 later: with no resize in between, `resizeEvent` never fires
        # and the columns keep the widths Qt handed out by size hint -- which
        # is what a real session saw as a 1:1 split.
        self._stack.currentChanged.connect(
            lambda _i: self._fix_step1_split_ratio())
        self._step2 = Step2Page(metrics=self._frame_metrics,
                                title_bar=self._frame_title_bar("Step 2 — Segmentation & Merge"))
        self._step2.go_back.connect(self._go_to_step1)
        self._step2.saved_core_items = self._step2_saved_core_items   # the TMA cores, as Step1's
        self._step2.saved_exclusion_items = self._saved_exclusion_items   # backlog 21
        self._step2.enabled_rois = self._enabled_step2_rois
        self._step2.manual_regions = self._step2_manual_regions    # 9.2: every Step2 run follows them
        # docs/f5_tma_display_plan.md part 3: Step2's zoomable DAPI picture
        self._step2_viewer = Step2DapiViewer(self, self._step2)
        self._step2.dapi_viewer = self._step2_viewer
        self._step2.input_shown = lambda: QTimer.singleShot(
            0, lambda: self._step2_viewer.follow(self.__dict__.get("_current_step") == 2))
        self._btn_tma_cores_step2 = self._step2.btn_tma_cores
        self._btn_tma_cores_step2.setToolTip(TMA_CORES_TIPS["step2"])
        self._btn_tma_cores_step2.toggled.connect(lambda _on: self._on_tma_cores_toggled("step2"))
        self._step2_roi_strip = RoiStrip(self, choose_current=True)
        self._step2_roi_strip.chosen.connect(self._choose_roi)
        self._step2_roi_strip.visibility_changed.connect(self._toggle_roi)
        self._step2.tools_row.addWidget(self._step2_roi_strip)
        self._btn_exclusions_step2 = self._step2.btn_exclusions
        self._btn_exclusions_step2.toggled.connect(lambda _on: self._on_exclusions_toggled("step2"))
        self._step2.segmentation_done.connect(self._on_step2_complete)
        # Block RM (§5, §9): the Input drop-down
        self._step2.fuse_chosen.connect(self._rm_note_viewing)
        self._step2.fuse_delete_requested.connect(lambda run: self._rm_delete_run(run))
        self._step2.segmentation_done.connect(self._step3_on_segmentation_done)
        self._step2.open_qc_requested.connect(self._go_to_step3)
        self._stack.addWidget(self._step2)

        # Step3 (block 2c-1, user ruling 2026-09-26): a simplified Step1 --
        # the Channels frame and the viewer slot -- built from Step1's own
        # controls and style sources. It shares Step1's ticks, weights, draft
        # and mode (block 2b), so every control here is a Step1 action.
        self._step3 = Step3Page()
        self._build_step3_page(self._step3)
        self._step3.go_back.connect(self._go_to_step2)
        self._stack.addWidget(self._step3)
        # The results window belongs to Step3: hidden when another step is
        # shown, back when Step3 is (only if it was open when left).
        self._stack.currentChanged.connect(lambda _i: self._step3_follow_page())
        # ONE share, four places to grab it (Step0, Step1, Step2's controls
        # column, block L2, and Step3's column, block 2c-1): a drag on any
        # page writes the shared share and the others follow. Wired ONCE,
        # after the last of them exists.
        self._wire_channel_column_sync()

        self._step4 = Step4Page(metrics=self._frame_metrics,
                                title_bar=self._frame_title_bar("Step 4 — Cell Feature Extraction"))
        self._step4.go_back.connect(self._go_to_step3)
        self._step4._marker_list.model().modelAboutToBeReset.connect(
            lambda: self._applied_keep_markers(relisted=True))
        # (once the page has finished with the new result)
        self._step4._marker_list.model().rowsInserted.connect(
            self._on_step4_markers_listed, QtCore.Qt.QueuedConnection)
        self._stack.addWidget(self._step4)

        # Step 1.5 — Background Correction + Channel Conditioning / Remap.
        # Appended LAST so the existing index-based navigation (0..4) is unchanged;
        # reached by widget (setCurrentWidget), not a hardcoded index.
        self._step1_5 = Step15BackgroundCorrectionPage()
        self._stack.addWidget(self._step1_5)

        # Regions (docs/region_qc_module_plan.md): appended after Step1.5
        # (stack index 6), internal step id REGIONS_STEP; its left column
        # shares the channel column's width; its viewer is a third resident
        # Step1 mount, built on first entry like Step3's.
        regions_bar = self._frame_title_bar("Step 0.5 — Regions")
        self._regions = RegionsPage(metrics=self._frame_metrics, title_bar=regions_bar)
        self._style_regions_channels_header()
        # Step1's / Step3's patch strip, first in the viewer's tool row (§13.10)
        strip = PatchStrip(self)
        strip.chosen.connect(lambda idx: self._select_regions_patch(idx))
        self._regions.tools_row.insertWidget(0, strip.holder())
        self._regions.tools_row.insertSpacing(1, 6)
        self._regions_patch_strip = strip
        self._regions_roi_strip = RoiStrip(self, choose_current=True)
        self._regions_roi_strip.chosen.connect(self._choose_roi)
        self._regions_roi_strip.visibility_changed.connect(self._toggle_roi)
        self._regions.tools_row.addWidget(self._regions_roi_strip)
        # Where a row is short of room the patch blocks go first (a stretched
        # item may be cut to its minimum), the ROI blocks last.
        for strip in (self._patch_strip, self._step3_patch_strip, self._regions_patch_strip):
            strip.holder().setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
            strip.holder().parentWidget().layout().setStretchFactor(strip.holder(), 1)
        row = self._step0._roi_strip.parentWidget().layout()
        row.setStretchFactor(self._step0._view_toolbar, 1)
        row.setStretchFactor(self._step0._roi_strip, 0)
        self._refresh_roi_strip()
        self._rebuild_step3_patch_strip()
        # the Tissue Navigator entry, as Step1's / Step3's (user 2026-10-18):
        # a click jumps the Regions viewer whatever tool is in use
        nav = QPushButton("Tissue Navigator")
        nav.setToolTip(self._btn_step1_tissue_nav.toolTip())
        theme.adopt(nav, self._step0._btn_tissue_nav)
        nav.clicked.connect(self._show_regions_tissue_navigator)
        regions_bar.layout().addWidget(nav)
        self._btn_regions_tissue_nav = nav
        self._regions.intensity_requested.connect(self._show_intensity_window)
        self._regions.saved.connect(self._on_regions_saved)   # §10: computed off the GUI thread, then drawn
        self._step1_cores_ready.connect(self._on_step1_cores_ready)
        # §13: in Regions, Intensity follows Regions' own current channel
        try:
            self._display.state.selection_changed.connect(self._on_regions_selection)
        except AttributeError:
            pass
        self._regions.jump_box = self._regions_jump_box
        self._regions_view = RegionsViewerHost(self, self._regions)
        self._stack.addWidget(self._regions)
        split = self._regions.channel_column_splitter()
        split.splitterMoved.connect(lambda _pos, _i, s=split: self._on_channel_column_dragged(s))

        # Every step is a render context for the ONE Tissue Preview, and they
        # are all registered before any of them is made active -- so a step
        # transition never has to create one, and a step with no context
        # cannot silently leave the previous step's picture live.
        self._register_block01_contexts()

        # Land on the overlay: a fresh dataset shows DAPI and nothing else, so
        # the first tick changes the picture rather than nothing.
        self.set_preview_mode(STEP1_PREVIEW_OVERLAY, force=True)
        self._stack_policies = {}             # page -> its own size policy
        self._stack.currentChanged.connect(self._stack_fits_current_page)
        self._stack.setCurrentIndex(0)
        self._stack_fits_current_page()
        self._set_step_active(0)

    def _stack_fits_current_page(self, *_):
        """The window's minimum size is the page on screen's, not the tallest
        page's (W2b): a stacked widget asks every page, so one tall page
        pushed every step's bottom row (Run / Stop / Save) off a 1080p
        screen at 150% (1280 x 720 logical). A page not shown ignores its
        size hint; the one shown keeps its own policy."""
        policies = self._stack_policies
        cur = self._stack.currentWidget()
        for i in range(self._stack.count()):
            page = self._stack.widget(i)
            if page not in policies:
                policies[page] = page.sizePolicy()
            page.setSizePolicy(policies[page] if page is cur else QtWidgets.QSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Ignored))
        self._stack.updateGeometry()

    @_perf("switch.go_step0")
    def _go_to_step0(self):
        if self._current_step == 1:
            self._stop_all_loaders()
        self._stack.setCurrentIndex(0)
        self._set_step_active(0)

    def _layout_desc(self, widget):
        if widget is None:
            return "none"
        sh = widget.sizeHint()
        mn = widget.minimumSize()
        mx = widget.maximumSize()
        sz = widget.size()
        return (
            f"size={sz.width()}x{sz.height()} "
            f"sizeHint={sh.width()}x{sh.height()} "
            f"min={mn.width()}x{mn.height()} "
            f"max={mx.width()}x{mx.height()}"
        )

    def _layout_height_desc(self, widget):
        if widget is None:
            return "none"
        return (
            f"height={widget.height()} "
            f"min={widget.minimumHeight()} "
            f"sizeHint={widget.sizeHint().height()}"
        )

    def _step1_right_child_names(self):
        tabs = getattr(self, "right_tabs", None)
        if tabs is None:
            return "none"
        return [tabs.tabText(i) for i in range(tabs.count())]

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fix_step1_split_ratio()

    def showEvent(self, event):
        super().showEvent(event)
        self._fix_step1_split_ratio()

    #: Where the channel column starts on every framed page until the user
    #: drags it (user ruling 2026-10-08, block A9-W1: one fixed share, the
    #: value Step0's old opening rule measured at 1280/1600/1920/2560).
    _CHANNEL_COLUMN_FRACTION_FALLBACK = step_frame.CHANNEL_COLUMN_OPENING_FRACTION

    # ── Step3 (block 2c-1) ────────────────────────────────────────────
    def _frame_title_bar(self, text):
        """A framed page's title bar, as Step3's (block A1b S3 / S4, ruling
        1): Step0's load bar's height, the step's name on the left."""
        title_bar = self._themed_title_bar()
        title_row = QHBoxLayout(title_bar)
        title_row.setContentsMargins(8, 4, 8, 4)
        title_row.addWidget(self._step_title_label(text))
        title_row.addStretch()
        return title_bar

    def _themed_title_bar(self):
        """A step's title band: Step0's load bar's height and its band colour
        (docs/v17_desktop_ui_plan.md §10, ruling 6)."""
        title_bar = _HeightTwinBar(self._step0._file_bar)
        title_bar.setAttribute(Qt.WA_StyledBackground, True)
        theme.role(title_bar, "bar")
        return title_bar

    @staticmethod
    def _step_title_label(text):
        """"Step 2 — Segmentation & Merge": the number grey, the name bright."""
        from .theme import widgets as theme_widgets
        step, _sep, name = str(text).partition(" — ")
        lbl = QLabel(theme_widgets.step_title_html(step, name) if name else text)
        lbl.setTextFormat(Qt.RichText)
        lbl.setAlignment(Qt.AlignCenter)
        lbl.setStyleSheet("font-size:12px;padding:4px;background:transparent;")
        lbl.setAccessibleName(str(text))
        lbl.setProperty("block01_step_title", str(text))
        return lbl

    def _build_step3_page(self, page):
        """Step1's controls, built from Step1's style sources, handed to the
        Step3 page to lay out. Each one is the Step1 action: Step3 shares
        Step1's scope, draft and mode (block 2b)."""
        title_bar = self._themed_title_bar()
        title_row = QHBoxLayout(title_bar)
        title_row.setContentsMargins(8, 4, 8, 4)
        title_row.addWidget(self._step_title_label("Step 3 — QC Viewer"))
        title_row.addStretch()
        nav = QPushButton("Tissue Navigator")
        nav.setToolTip(self._btn_step1_tissue_nav.toolTip())
        theme.adopt(nav, self._step0._btn_tissue_nav)
        nav.clicked.connect(self._show_step3_tissue_navigator)
        title_row.addWidget(nav)
        self._btn_step3_tissue_nav = nav

        # The header row: Step1's `Show all` (the dock's own sweep, which
        # puts each bulk-toggleable marker through the tick command and
        # leaves the nucleus alone) and Step1's `Intensity…`.
        show_all = _WidthMatchedCheckBox("Show all", self._step0._method_all)
        show_all.setStyleSheet(self._step0._cb_all.styleSheet())
        show_all.setToolTip(self._step1_cb_all.toolTip())
        show_all.toggled.connect(
            lambda on: self._channel_dock.set_all_visible(bool(on)))
        intensity = QPushButton("Intensity…")
        intensity.setToolTip(self._btn_step1_intensity.toolTip())
        theme.adopt(intensity, self._step0._btn_intensity_window)
        intensity.clicked.connect(self._show_intensity_window)
        s0_host = self._step0._channels_host
        s0 = s0_host.getContentsMargins()
        header_margins = (s0[0] - 4, s0[1] - 4, s0[2] - 4, 0)
        header_spacing = s0_host.itemAt(0).layout().spacing()

        # Step1's weight tools, calling Step1's panel (never a second panel:
        # a ConfigPanel rebuilds the shared dock when it is constructed).
        reset = QPushButton("Reset weights")
        theme_widgets.button(reset, "panel", "padding:2px 8px;font-size:10px;")
        reset.clicked.connect(lambda _c=False: self.config.zero_marker_weights())
        load = QPushButton("Load weights")
        theme_widgets.button(load, "panel", "padding:2px 8px;font-size:10px;")
        load.clicked.connect(lambda _c=False: self._load_weights_dialog(page))

        # The Overlay / Fusion pair: the SAME mode as Step1's pair.
        self._btn_step3_mode_overlay = QPushButton("Overlay")
        self._btn_step3_mode_fusion = QPushButton("Fusion")
        for btn, mode in ((self._btn_step3_mode_overlay, STEP1_PREVIEW_OVERLAY),
                          (self._btn_step3_mode_fusion, STEP1_PREVIEW_FUSION)):
            btn.setCheckable(True)
            theme_widgets.button(btn, "toggle", "padding:2px 10px;font-size:10px;")
            btn.setStyleSheet(btn.styleSheet() + "QPushButton:checked{font-weight:bold;}")
            btn.clicked.connect(lambda _c, m=mode: self.set_preview_mode(m))
        self._btn_step3_mode_overlay.setToolTip(self._btn_mode_overlay.toolTip())
        self._btn_step3_mode_fusion.setToolTip(self._btn_mode_fusion.toolTip())
        mode = getattr(self, "_step1_preview_mode", STEP1_PREVIEW_OVERLAY)
        self._btn_step3_mode_overlay.setChecked(mode == STEP1_PREVIEW_OVERLAY)
        self._btn_step3_mode_fusion.setChecked(mode == STEP1_PREVIEW_FUSION)
        self._step3_cb_all = show_all

        # ONE ROW (plan step 3, user ruling): the shared patch strip, then
        # the pair. `Results…` (multi-result plan §3.1) sits at the right of
        # the tab bar's row -- beside the `Viewer` tab, not inside it -- and
        # opens the floating results window: the records, their ticks and
        # styles, `Use`, `Load…` and the hint.
        self._step3_results_window()
        results = QPushButton("Results…")
        theme_widgets.button(results, "toggle", "padding:2px 10px;font-size:10px;")
        results.setStyleSheet(results.styleSheet() + "QPushButton:checked{font-weight:bold;}")
        results.setToolTip("The segmentation results: tick the cell and nucleus masks to "
                           "draw, choose the one Step4 uses")
        results.clicked.connect(lambda _c=False: self._step3_show_results())
        corner = QtWidgets.QWidget()
        corner_lay = QHBoxLayout(corner)
        corner_lay.setContentsMargins(0, 0, 4, 0)
        corner_lay.addWidget(results)
        self._btn_step3_results = results
        strip = PatchStrip(self)
        strip.chosen.connect(lambda idx: self._select_step3_patch(idx))
        self._step3_patch_strip = strip
        self._step3_roi_strip = RoiStrip(self, choose_current=True)
        self._step3_roi_strip.chosen.connect(self._choose_roi)
        self._step3_roi_strip.visibility_changed.connect(self._toggle_roi)

        page.assemble(
            title_bar=title_bar, metrics=self._frame_metrics, free_tab_bar=_free_the_tab_bar,
            header_widgets=(show_all, intensity), header_margins=header_margins,
            header_spacing=header_spacing, weight_widgets=(reset, load),
            mode_widgets=(self._tma_cores_button("step3"), self._exclusions_button("step3"),
                          self._btn_step3_mode_overlay,
                          self._btn_step3_mode_fusion),
            end_widget=self._step3_roi_strip,
            mask_widgets=(strip.holder(),), mask_hint=None, corner_widget=corner)
        self._refresh_roi_strip()
        self._rebuild_step3_patch_strip()

    def _load_weights_dialog(self, parent):
        """Load weights from a Step1 session, asked from `parent` (block F's
        flow, `ConfigPanel._load_weights_from_file`). The chosen file is only
        read; the loaded weights change the shared draft, which the current
        session then saves as any edit is saved."""
        out_dir = self.current_gui_work_dir() if hasattr(self, "current_gui_work_dir") else ""
        if not out_dir:
            out_dir = self._out_path_edit.text().strip()
        start_dir = out_dir if out_dir and os.path.exists(out_dir) else os.getcwd()
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            parent, "Load Weights from a Step1 Session", start_dir,
            "Step1 Session (session.json step1_session.json);;JSON (*.json)")
        if not path:
            return False
        ok, message = self.load_weights_from_step1_session(path)
        if not ok:
            QMessageBox.warning(parent, "Load Weights", message)
        else:
            print(f"[Step3] {message}")
        return bool(ok)

    def _channel_column_splitters(self):
        """The handles that mean the same thing, Step0's first; Step2's
        controls column is the third (block L2, user ruling 2026-09-25)."""
        step2 = getattr(self, "_step2", None)
        step3 = getattr(self, "_step3", None)
        return [getattr(getattr(self, "_step0", None), "_bg_c_split", None),
                getattr(self, "_step1_main_split", None),
                getattr(step2, "channel_column_splitter", lambda: None)(),
                getattr(step3, "channel_column_splitter", lambda: None)(),
                getattr(self.__dict__.get("_regions"), "channel_column_splitter", lambda: None)()]

    @staticmethod
    def _fraction_of(split):
        """A splitter's left share, or None when it has not been laid out."""
        if split is None or split.count() != 2:
            return None
        sizes = split.sizes()
        total = sum(sizes)
        if total <= 0 or sizes[0] <= 0 or sizes[1] <= 0:
            return None
        return sizes[0] / float(total)

    def channel_column_fraction(self):
        """ONE share of the width for the channel column, in every framed step.

        Step0 and Step1 show the same picture side by side, so the handle is
        one product control with several places to grab it: dragging any
        page's moves all. The number lives here, normalised, so a window
        resize cannot make the pages drift apart -- pixels would.

        Until the user drags, it is ONE FIXED SHARE (user ruling 2026-10-08,
        block A9-W1). It used to be measured from Step0's opening width when
        the window first showed -- before a slide was loaded, so the column
        content grew afterwards and widened the column once, on the first
        return to Step0, after Step1 had already been laid out narrower.
        """
        remembered = getattr(self, "_channel_column_fraction", None)
        if remembered is not None:
            return remembered
        return self._CHANNEL_COLUMN_FRACTION_FALLBACK

    def _wire_channel_column_sync(self):
        """A drag on either page's handle writes the shared share.

        Connected once, at build time. `_syncing_channel_column` guards the
        write path: Qt's own `setSizes` emits no `splitterMoved`, so this is
        defensive rather than load-bearing (measured -- removing it breaks no
        test), and it is what would keep a restore, a style or a future caller
        that does emit from starting a conversation between the two pages.
        """
        self._channel_column_fraction = None
        self._syncing_channel_column = False
        for split in self._channel_column_splitters():
            if split is not None:
                split.splitterMoved.connect(
                    lambda _pos, _i, s=split: self._on_channel_column_dragged(s))

    def _on_channel_column_dragged(self, split):
        if getattr(self, "_syncing_channel_column", False):
            return
        measured = self._fraction_of(split)
        if measured is None:
            return
        self._channel_column_fraction = measured
        self._apply_channel_column_fraction()

    def _apply_channel_column_fraction(self):
        """Put the shared width on every page: all four column pages are
        framed (block A1b S3) and show one pixel width."""
        if getattr(self, "_syncing_channel_column", False):
            return
        fraction = self.channel_column_fraction()
        self._syncing_channel_column = True
        try:
            # THE PAGE FRAMES (block A1b: Step0, Step1, Step2, Step3) get ONE PIXEL
            # WIDTH. Every column narrows to the same hard floor and no
            # content widens it (user ruling 2026-10-08, block A9-W1), so
            # every frame shows the share the user dragged.
            #
            # STEP0 IS WRITTEN THROUGH ITS OWN MECHANISM. Its splitter has a
            # hidden peer -- the conditioning workbench's -- that
            # `Step0Page.apply_channel_column_width` keeps in step; setting
            # sizes on it directly would leave the two disagreeing.
            step0 = getattr(self, "_step0", None)
            step0_split = getattr(step0, "_bg_c_split", None)
            self._hold_step1_channel_floor()
            frames = self._channel_column_frame_splitters()
            framed = [s for s in frames
                      if s is not None and s.count() == 2 and s.width() > 10]
            # Only a frame ON SCREEN has been laid out: a hidden page's
            # splitter still has Qt's default size, and a clamp measured there
            # is not the column's. It gets the same width and is measured for
            # real when it is shown (every page change re-applies this).
            shown = [s for s in framed if s.isVisible()]
            for split in shown + [s for s in framed if s not in shown]:
                usable = max(1, split.width() - split.handleWidth())
                wanted = max(1, int(round(usable * fraction)))
                apply_width = getattr(step0, "apply_channel_column_width", None)
                if split is step0_split and apply_width is not None:
                    apply_width(wanted)
                    if getattr(step0, "_left_split_a", None) is None:
                        # Before Step0 has wired its peer (a zero-delay
                        # timer), its mechanism has nothing to write to.
                        split.setSizes([wanted, max(1, usable - wanted)])
                else:
                    split.setSizes([wanted, max(1, usable - wanted)])
                # No write-back (user ruling 2026-10-08, block A9-W1): a
                # page whose content is wider than the column is covered
                # from the column's right edge; it never widens the share.
        finally:
            self._syncing_channel_column = False

    def _channel_column_frame_splitters(self):
        """The splitters of the pages built on `StepFrame` (block A1b)."""
        step2 = getattr(self, "_step2", None)
        step3 = getattr(self, "_step3", None)
        return [getattr(getattr(self, "_step0", None), "_bg_c_split", None),
                getattr(self, "_step1_main_split", None),
                getattr(step2, "channel_column_splitter", lambda: None)(),
                getattr(step3, "channel_column_splitter", lambda: None)(),
                getattr(self.__dict__.get("_regions"), "channel_column_splitter", lambda: None)()]

    def _fix_step1_split_ratio(self):
        """Both pages show the one channel-column share.

        The user's ruling, and the reason Step1's third column went: the
        picture is what the width is for. Called on resize, on show AND on
        every stack page change -- entering a page is not a resize, and
        without this the columns keep whatever widths the size hints gave
        them.
        """
        self._apply_channel_column_fraction()

    def _show_step1_viewer_tab(self, reason):
        tabs = getattr(self, "right_tabs", None)
        tab = getattr(self, "viewer_tab", None)
        if tabs is not None and tab is not None:
            tabs.setCurrentWidget(tab)
            print(f"[Step1-Tabs] switched to Viewer due to {reason}")

    def _show_step1_method_params_tab(self, reason):
        # It lives in the LEFT column now. Asked for by the tab that owns it,
        # not by a hard-coded column, so a later move needs no caller change.
        tab = getattr(self, "method_params_tab", None)
        tabs = getattr(self, "_step1_left_tabs", None)
        if tabs is not None and tab is not None and tabs.indexOf(tab) >= 0:
            tabs.setCurrentWidget(tab)
            print(f"[Step1-Tabs] switched to Pre-segmentation due to {reason}")

    @_perf("restore.log_step1_layout")
    def _log_step1_layout(self, where):
        # A developer's layout probe: ~20 lines each time Step1 is laid out,
        # the same lines over and over. Silent unless BLOCK01_LAYOUT_LOG=1.
        if os.environ.get("BLOCK01_LAYOUT_LOG", "").strip() != "1":
            return
        try:
            print(f"[Layout] {where} main window size={self.size().width()}x{self.size().height()}")
            print(f"[Layout] {where} main window minimumSize={self.minimumSize().width()}x{self.minimumSize().height()}")
            print(f"[Layout] {where} Step1 sizeHint={self._layout_desc(getattr(self, '_step1_page_widget', None))}")
            print(f"[Layout] {where} left panel sizeHint/min/max={self._layout_desc(getattr(self, '_step1_left_panel', None))}")
            print(f"[Layout] {where} Fusion Preview sizeHint/min/max={self._layout_desc(getattr(self, 'prev_gv', None))}")
            print(f"[Layout] {where} Phase1 panel sizeHint/min/max={self._layout_desc(getattr(self, 'search', None))}")
            print(f"[Layout] {where} Phase2 panel sizeHint/min/max={self._layout_desc(getattr(self, 'result_grid', None))}")
            print("[Layout] called adjustSize/resize/fixedSize?=no Step1 runtime layout code")
            search = getattr(self, "search", None)
            print(f"[Layout-Step1] {where} right panel size={self._layout_desc(getattr(self, 'right_tabs', None))}")
            print(f"[Layout-Step1] {where} method group height/min/sizeHint={self._layout_height_desc(getattr(search, '_method_box', None))}")
            print(f"[Layout-Step1] {where} params scroll height/min/sizeHint={self._layout_height_desc(getattr(search, '_manual_params_scroll', None))}")
            print(f"[Layout-Step1] {where} patch results height/min/sizeHint={self._layout_height_desc(getattr(self, 'result_grid', None))}")
            tabs = getattr(self, "right_tabs", None)
            current_tab = tabs.tabText(tabs.currentIndex()) if tabs is not None and tabs.count() else "none"
            print(f"[Step1-Layout] {where} right main children={self._step1_right_child_names()}")
            print(f"[Step1-Layout] {where} method tab size={self._layout_desc(getattr(self, 'method_params_tab', None))}")
            print(f"[Step1-Layout] {where} patch results tab size={self._layout_desc(getattr(self, 'patch_results_tab', None))}")
            print(f"[Layout-Step1] {where} splitter sizes=not-used tab={current_tab}")
        except Exception as e:
            print(f"[Layout] log failed: {e}")

    # ── Step1's whole-slide viewer (block C4) ─────────────────────────
    #
    # The Viewer tab shows the whole slide, composed from the draft, on the
    # same host B built and the same camera Step0 hands over. The old patch
    # renderer stays in the tab, hidden, as the rollback path until D.
    def _step1_whole_slide(self):
        """THE mount for Step1's Viewer tab, built the first time it is
        entered with a slide loaded."""
        mount = getattr(self, "_step1_mount", None)
        if mount is None:
            mount = Step1WholeSlideMount(self, parent=self)
            mount.camera_sink = self._on_step1_camera
            mount.camera_jump_sink = self._on_step1_jump
            self._step1_mount = mount
            def fallback_changed():
                stack = mount.host.stack
                if stack is None or getattr(stack.provider, "_roi_sources", None):
                    return
                table = getattr(stack.provider, "source_table", None)
                current = self._active_roi or {}
                if table is not None and current and (table._roi_name, tuple(table._roi_bbox or ())) != (
                        current.get("name") or "", tuple(current.get("bbox_fullres") or ())):
                    mount.sync_source("fallback")
                self._refresh_core_outlines("step1")
            mount.mask_status_changed.connect(fallback_changed)
            mount.viewer.roi_sources = lambda: MainWindow._viewer_roi_sources(self)
            # The shared popup may not exist yet; this is the notice that it
            # does. Connected once, with the mount, so the routing survives
            # a popup created long after Step1 first drew anything.
            try:
                self._display.navigator_created.connect(
                    self._wire_step1_tissue_navigation, Qt.UniqueConnection)
            except TypeError:
                pass
            layout = self.viewer_tab.layout()
            if layout is not None:
                mount.install(layout, self.prev_gv)
        return mount

    # ── the TMA cores over Step1 / Step2 / Step3 (docs/f5_tma_display_plan.md part 2) ──
    def _tma_cores_button(self, which):
        """The "TMA cores" switch of one step: on by default, kept in the
        session, hidden while there is no core to draw."""
        name = f"_btn_tma_cores_{which}"
        btn = self.__dict__.get(name)
        if btn is None:
            btn = QPushButton("TMA cores")
            btn.setCheckable(True)
            btn.setChecked(True)
            if which in ("step1", "step3"):
                theme_widgets.button(btn, "toggle", "padding:2px 10px;font-size:10px;")
                btn.setStyleSheet(btn.styleSheet() + "QPushButton:checked{font-weight:bold;}")
            else:
                btn.setStyleSheet(MODE_BUTTON_QSS)
            btn.setToolTip(TMA_CORES_TIPS[which])
            btn.setVisible(False)
            btn.toggled.connect(lambda _on, w=which: self._on_tma_cores_toggled(w))
            setattr(self, name, btn)
        return btn

    def _tma_cores_shown(self, which):
        btn = self.__dict__.get(f"_btn_tma_cores_{which}")
        return True if btn is None else bool(btn.isChecked())

    def _set_tma_cores_shown(self, which, on):
        btn = self.__dict__.get(f"_btn_tma_cores_{which}")
        if btn is not None and btn.isChecked() != bool(on):
            btn.setChecked(bool(on))

    def _on_tma_cores_toggled(self, which):
        if which != "step2":                     # Step2's page redraws its own
            self._refresh_core_outlines(which)
        save = getattr(self, "_schedule_step1_session_save", None)
        if callable(save):
            save()

    def _core_outlines(self, which):
        co = self.__dict__.get(f"_core_outlines_{which}")
        if co is None:
            attr = {"step1": "_step1_mount", "step3": "_step3_mount"}[which]

            def view(attr=attr):
                m = self.__dict__.get(attr)
                stack = getattr(getattr(m, "host", None), "stack", None) if m is not None else None
                return getattr(stack, "view", None) if stack is not None else None
            items = self._step1_display_core_items if which == "step1" else self._step3_core_items
            co = CoreOutlines(view, items, lambda w=which: self._tma_cores_shown(w))
            setattr(self, f"_core_outlines_{which}", co)
        return co

    def _refresh_core_outlines(self, which):
        """Draw the TMA cores over that step's viewer now; the switch shows
        only while there is something to draw. Its exclusions first,
        under the cores (backlog 21)."""
        if which in ("step1", "step3"):
            self._refresh_exclusion_outlines(which)
        if which == "step1":
            self._refresh_roi_outlines()
        try:
            n = self._core_outlines(which).refresh()
        except Exception as exc:                            # noqa: BLE001
            print(f"[TMA cores] {which}: not drawn ({type(exc).__name__}: {exc})")
            self._core_outlines(which).clear()
            n = 0
        btn = self.__dict__.get(f"_btn_tma_cores_{which}")
        if btn is not None:
            btn.setVisible(n > 0)
        return n

    # ── the exclusions over Step2 / Step3 (backlog 21) ──
    def _exclusions_button(self, which):
        """Step1's or Step3's "Exclusions" switch (Step2's is its page's):
        on by default, kept in the session, hidden while there is none to
        draw."""
        name = f"_btn_exclusions_{which}"
        btn = self.__dict__.get(name)
        if btn is None:
            btn = QPushButton("Exclusions")
            btn.setCheckable(True)
            btn.setChecked(True)
            if which in ("step1", "step3"):
                theme_widgets.button(btn, "toggle", "padding:2px 10px;font-size:10px;")
                btn.setStyleSheet(btn.styleSheet() + "QPushButton:checked{font-weight:bold;}")
            else:
                btn.setStyleSheet(MODE_BUTTON_QSS)
            btn.setToolTip(EXCLUSIONS_TIPS[which])
            btn.setVisible(False)
            btn.toggled.connect(lambda _on, w=which: self._on_exclusions_toggled(w))
            setattr(self, name, btn)
        return btn

    def _exclusions_shown(self, which):
        btn = self.__dict__.get(f"_btn_exclusions_{which}")
        return True if btn is None else bool(btn.isChecked())

    def _set_exclusions_shown(self, which, on):
        btn = self.__dict__.get(f"_btn_exclusions_{which}")
        if btn is not None and btn.isChecked() != bool(on):
            btn.setChecked(bool(on))

    def _on_exclusions_toggled(self, which):
        if which != "step2":                     # Step2's page redraws its own
            self._refresh_core_outlines(which)
        save = getattr(self, "_schedule_step1_session_save", None)
        if callable(save):
            save()

    def _refresh_exclusion_outlines(self, which):
        """Step1's or Step3's exclusions over its viewer now; the number
        found. Step1: the last Regions Save's; Step3: the run's frozen ones."""
        co = self.__dict__.get(f"_exclusion_outlines_{which}")
        if co is None:
            view = self._core_outlines(which)._view          # the same view as the cores'
            items = self._step1_exclusion_items if which == "step1" else self._step3_exclusion_items
            co = CoreOutlines(view, items, lambda w=which: self._exclusions_shown(w))
            setattr(self, f"_exclusion_outlines_{which}", co)
        try:
            n = co.refresh()
        except Exception as exc:                            # noqa: BLE001
            print(f"[Exclusions] {which}: not drawn ({type(exc).__name__}: {exc})")
            co.clear()
            n = 0
        btn = self.__dict__.get(f"_btn_exclusions_{which}")
        if btn is not None:
            btn.setVisible(n > 0)
        return n

    def _step3_exclusion_items(self):
        """Step3: the chosen run's frozen exclusions."""
        from ..core.regions import analysis as RA
        from ..core.regions import display as RD
        self._step3_exclusion_snapshot_failures = set()
        run_dir = self.__dict__.get("_step3_core_run_dir")
        entry = next((e for e in (self.__dict__.get("_step3_entries") or {}).values()
                      if e.run.run_dir == self.__dict__.get("_step3_core_run_dir")), None)
        records = entry.run.meta.get("rois", []) if entry else []
        if len([r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]) >= 2 and any(isinstance(r, dict) and "regions_snapshot" in r for r in records):
            items = []
            shown = [r for r in self._rois if self._roi_id(r) not in self._disabled_region_ids]
            home = self.__dict__.get("_step3_mask_roi_dir")
            own = bool(home and entry.run.workspace and
                       os.path.realpath(entry.run.workspace) == os.path.realpath(home))
            for record in records:
                if not isinstance(record, dict) or not record.get("regions_snapshot"):
                    continue
                # another workspace's run follows the current ROI, as its masks do
                roi = (step3_masks.match_live_roi(record, shown, self._roi_id) if own
                       else next((r for r in shown if r is self._active_roi), None))
                if roi is None:
                    continue
                mount = self.__dict__.get("_step3_mount")
                stack = getattr(getattr(mount, "host", None), "stack", None)
                if stack is not None and not getattr(stack.provider, "_roi_sources", None) and roi is not self._active_roi:
                    continue
                try:
                    found = RD.exclusion_items(RA.load_snapshot(os.path.join(run_dir, record["regions_snapshot"])))
                    for item in found:
                        y0, y1, x0, x1 = roi["bbox_fullres"]
                        item["clip"] = roi.get("polygon_fullres") or [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
                    items.extend(found)
                except Exception as exc:
                    self._step3_exclusion_snapshot_failures.add((run_dir, record.get("roi_name")))
                    print(f"[Exclusions] step3: snapshot cannot be read ({exc})")
            return items
        path = os.path.join(run_dir, "regions_snapshot.json") if run_dir else ""
        if not path or not os.path.isfile(path):
            return []
        try:
            return RD.exclusion_items(RA.load_snapshot(path))
        except Exception as exc:                            # noqa: BLE001
            print(f"[Exclusions] step3: the run's Regions snapshot cannot be read ({exc})")
            return []

    def _saved_exclusion_items(self):
        """Step1, and Step2 before a run: the last Regions Save's exclusions."""
        from ..core.regions import display as RD
        from ..core.regions import lock as RK
        if not self._regions_files_present():
            return []
        pd, _slide, sid = self._regions_ids()
        if not pd or not sid:
            return []
        rec = RK.load_saved(pd, sid)
        return RD.saved_exclusion_items(rec["document"]) if rec is not None else []

    def _step1_exclusion_items(self, which="step1"):
        items = self._saved_exclusion_items()
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        if len(rois) < 2:
            return items
        result = []
        for roi in rois:
            if self._roi_id(roi) in self._disabled_region_ids:
                continue
            mount = self.__dict__.get("_step1_mount") if which == "step1" else self._step2_viewer.mount
            stack = getattr(getattr(mount, "host", None), "stack", None)
            if stack is not None and not getattr(stack.provider, "_roi_sources", None) and roi is not self._active_roi:
                continue
            found = items
            if which == "step2":
                snap = self._step2.run_snapshot_of(roi)
                if snap is not None:                        # as the run on screen froze them
                    from ..core.regions import display as RD
                    found = RD.exclusion_items(snap)
            y0, y1, x0, x1 = roi["bbox_fullres"]
            clip = roi.get("polygon_fullres") or [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            result.extend(dict(item, clip=clip) for item in found)
        return result

    def _step2_shown_exclusion_items(self):
        """Step2's picture with several ROIs: the exclusions of every Shown
        one; None with one ROI (the page's own)."""
        if not isinstance(MainWindow._step1_core_parents(self), list):
            return None
        return self._step1_exclusion_items("step2")

    def _regions_ids(self):
        """(project dir, slide path, slide id) of this workspace -- what
        `_regions_context` gives for them, without opening the slide.
        GUI thread only: `ensure_raw_slide` may register the slide."""
        ctx = getattr(self, "step0_output", None) or {}
        from ..core import provenance as prov
        roi = str(ctx.get("roi_dir") or "")
        pd, ws = prov.find_workspace(roi) if roi else (None, None)
        if ws and os.path.realpath(ws) != os.path.realpath(roi):
            pd, ws = None, None
        slide = str(getattr(getattr(self, "loader", None), "filepath", "") or "")
        if not pd or not slide:
            return ws, slide, None
        try:
            return ws, slide, prov.ensure_raw_slide(pd, slide)
        except Exception as exc:                            # noqa: BLE001
            print(f"[TMA cores] the slide cannot be identified ({exc})")
            return ws, slide, None

    def _step1_core_parent(self, roi=None):
        roi = roi or self.__dict__.get("_active_roi") or None
        if not roi or not roi.get("bbox_fullres"):
            return None
        return {"region_id": None, "bbox_fullres": [int(v) for v in roi["bbox_fullres"]],
                "polygon_fullres": [list(map(int, q)) for q in roi.get("polygon_fullres") or []] or None}

    def _step1_core_parents(self):
        rois = [r for r in getattr(self, "_rois", ()) if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        if len(rois) < 2:
            return self._step1_core_parent()
        return [{"region_id": None, "bbox_fullres": [int(v) for v in r["bbox_fullres"]],
                 "polygon_fullres": [list(map(int, q)) for q in r.get("polygon_fullres") or []] or None}
                for r in rois]

    @staticmethod
    def _step1_core_key(pd, slide, sid, parent):
        """What Step1's core colours and names depend on (§10): the Save,
        its table and the TMA study as files (present, mtime, size), the
        slide and the workspace region. Stat calls only."""
        from ..core.regions import lock as RK
        from ..core.tma.study import study_path

        def stat(path):
            try:
                st = os.stat(path)
                return (True, st.st_mtime_ns, st.st_size)
            except OSError:
                return (False, 0, 0)
        return (os.path.realpath(pd), stat(RK.saved_path(pd)), stat(RK.table_path(pd)), stat(study_path(pd)),
                os.path.realpath(slide), sid, json.dumps(parent, sort_keys=True))

    @staticmethod
    def _compute_step1_core_items(pd, sid, parent):
        """Step1's core items from the files (pure: no Qt, nothing written;
        safe off the GUI thread): green where this workspace's analysis would
        run the core, else yellow; all yellow when nothing can run."""
        if isinstance(parent, list):
            return [MainWindow._compute_step1_core_items(pd, sid, p) for p in parent]
        from ..core.regions import analysis as RA
        from ..core.regions import display as RD
        from ..core.regions import lock as RK
        from ..core.regions.document import RegionsError
        from ..core.tma.study import StudyError, load_study
        try:
            return RD.snapshot_items(RA.build_snapshot(pd, sid, [], parent=parent))
        except RegionsError:                       # nothing can run: every saved core is yellow
            try:
                rec = RK.load_saved(pd, sid)
                study = load_study(pd)
            except (RegionsError, StudyError, ValueError, OSError):
                return []
            if rec is None:
                return []
            if study is not None and study.get("slide_id") != sid:
                study = None
            return RD.saved_items(rec["document"], study, ())

    def _step1_all_core_items(self):
        """Step1: the last Regions Save's cores, green where the analysis of
        this workspace would run them, else yellow. One result per key (§10):
        every caller on one step entry shares it, and a Save's
        background computation fills it in advance."""
        parent = MainWindow._step1_core_parents(self)
        if not self._regions_files_present():
            return parent, []
        pd, slide, sid = self._regions_ids()
        if not pd or not sid:
            return parent, []
        key = self._step1_core_key(pd, slide, sid, parent)
        held = self.__dict__.get("_step1_cores_held")
        if held is not None and held[0] == key:
            return parent, held[1]
        t0 = time.perf_counter()
        items = self._compute_step1_core_items(pd, sid, parent)
        self._step1_cores_held = (key, items)
        print(f"[TMA cores] step1: {(sum(map(len, items)) if isinstance(parent, list) else len(items))} outlines from the last Save "
              f"({(time.perf_counter() - t0) * 1000:.0f} ms, on screen)")
        return parent, items

    def _step2_saved_core_items(self):
        """The cores of the ROI Step2's input is of, whichever is current."""
        several = isinstance(MainWindow._step1_core_parents(self), list)
        return self._saved_core_items(self._step2_viewer.input_roi() if several else None)

    def _step2_shown_core_items(self):
        """Step2's picture with several ROIs: the cores of every Shown one,
        while a run is on as it froze them, each with its own ROI's progress;
        None with one ROI (the page's own)."""
        if not isinstance(MainWindow._step1_core_parents(self), list):
            return None
        from ..core.regions import display as RD
        parents, groups = MainWindow._step1_all_core_items(self)
        groups = list(groups) or [[] for _ in parents]
        page, own = self._step2, self._step2_viewer.input_roi()
        own = self._step1_core_parent(own) if own else None
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        for i, (roi, parent) in enumerate(zip(rois, parents)):
            if parent == own:
                groups[i] = page._core_items()              # the input's own
                continue
            snap = page.run_snapshot_of(roi)
            groups[i] = page._core_items(groups[i] if snap is None else RD.snapshot_items(snap), roi)
        return self._step1_visible_core_items(groups, parents, "step2")

    def _saved_core_items(self, roi=None):
        parent, items = MainWindow._step1_all_core_items(self)
        if not isinstance(parent, list):
            return items
        current = self._step1_core_parent(roi)
        for p, group in zip(parent, items):
            if p == current:
                return group
        if not self._regions_files_present():
            return []
        pd, _slide, sid = self._regions_ids()
        return self._compute_step1_core_items(pd, sid, current) if pd and sid else []

    def _step1_display_core_items(self):
        parent = MainWindow._step1_core_parents(self)
        if not isinstance(parent, list):
            return self._saved_core_items()
        parent, items = MainWindow._step1_all_core_items(self)
        return self._step1_visible_core_items(items, parent)

    def _step1_visible_core_items(self, items, parents, which="step1"):
        if not isinstance(parents, list):
            return items
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        result, labelled = [], {}
        for roi, parent, group in zip(rois, parents, items):
            if self._roi_id(roi) in self._disabled_region_ids:
                continue
            mount = self.__dict__.get("_step1_mount") if which == "step1" else self._step2_viewer.mount
            stack = getattr(getattr(mount, "host", None), "stack", None)
            if stack is not None and not getattr(stack.provider, "_roi_sources", None) and roi is not self._active_roi:
                continue
            y0, y1, x0, x1 = parent["bbox_fullres"]
            clip = parent["polygon_fullres"] or [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            path = QtGui.QPainterPath()
            path.addPolygon(QtGui.QPolygonF([QtCore.QPointF(float(x), float(y)) for x, y in clip]))
            path.closeSubpath()
            for original in group:
                item = dict(original, clip=clip)
                poly = item.get("polygon") or []
                if item.get("label") and poly:
                    core = QtGui.QPainterPath()
                    core.addPolygon(QtGui.QPolygonF([QtCore.QPointF(float(x), float(y)) for x, y in poly]))
                    core.closeSubpath()
                    score = 2 if path.contains(core.boundingRect().center()) else int(path.intersects(core))
                    previous = labelled.get(item["id"])
                    if not score or (previous and previous[0] >= score):
                        item.pop("label", None)
                    else:
                        if previous:
                            previous[1].pop("label", None)
                        labelled[item["id"]] = (score, item)
                result.append(item)
        return result

    def _on_regions_saved(self):
        """A Regions Save: Step1's core items are computed off the GUI thread
        (§10); the ids and the region are taken here, first."""
        import copy
        import threading
        self._step1_cores_seq = seq = int(self.__dict__.get("_step1_cores_seq", 0)) + 1
        if not self._regions_files_present():
            return False
        pd, slide, sid = self._regions_ids()
        if not pd or not sid:
            return False
        parent = MainWindow._step1_core_parents(self)
        key = self._step1_core_key(pd, slide, sid, parent)
        frozen = copy.deepcopy(parent)
        ready = self._step1_cores_ready

        def work():
            t0 = time.perf_counter()
            try:
                items, err = self._compute_step1_core_items(pd, sid, frozen), None
            except Exception as exc:                        # noqa: BLE001
                items, err = None, exc
            ready.emit((seq, key, items, err, time.perf_counter() - t0))
        threading.Thread(target=work, name="step1-core-outlines", daemon=True).start()
        return True

    def _on_step1_cores_ready(self, result):
        """Back on the GUI thread: kept only if it is the latest Save's and
        the key still holds; then the outlines on screen are redrawn."""
        seq, key, items, err, secs = result
        if seq != self.__dict__.get("_step1_cores_seq"):
            return False                           # a later Save (or a new dataset) came since
        if err is not None:
            print(f"[TMA cores] step1 outlines not computed in advance ({err}); computed on entry")
            return False
        pd, slide, sid = self._regions_ids()
        if not pd or not sid or self._step1_core_key(pd, slide, sid, MainWindow._step1_core_parents(self)) != key:
            return False                           # the region or the files moved meanwhile
        self._step1_cores_held = (key, items)
        print(f"[TMA cores] step1: {(sum(map(len, items)) if items and isinstance(items[0], list) else len(items))} outlines ready in advance ({secs * 1000:.0f} ms, background)")
        if self.__dict__.get("_current_step") == 1:
            self._refresh_core_outlines("step1")
        return True

    def _step2_manual_regions(self, method, fused_path, rois, ask):
        """docs/f5_tma_display_plan.md 9.2: the Regions snapshot a Step2 run
        with manual parameters follows, frozen now from the last Save, on the
        chosen fused input's own region and fusion settings.

        Returns ``(request, refusal)``: ``(None, "")`` for a project without
        a TMA study whose Save holds no exclusion (the old run, unchanged);
        such a project with exclusions gets an ``"roi"`` snapshot of them
        (docs/v17_step2_exclusions_plan.md); ``(None, text)`` refused;
        ``(None, None)`` the user said No; else the request for the worker.
        With no Run tick at all, `ask(text)` decides whether every eligible
        core runs (the same Save, read once). Several ROIs: one joint
        request with an entry per ROI, all frozen from the same Save."""
        joint = len(rois or []) > 1
        from ..core import preseg_input
        from ..core.regions import analysis as RA
        from ..core.regions import lock as RK
        from ..core.regions.document import RegionsError
        from ..core.tile_tissue import TissueUnavailable, fused_region
        from ..core.tma.study import StudyError, load_study
        if not self._regions_files_present():
            return None, ""
        t0 = time.perf_counter()
        ctx = self._regions_context()
        pd, sid = ctx.get("workspace_dir"), ctx.get("slide_id")
        try:
            study = load_study(pd) if pd else None
        except StudyError as exc:
            return None, f"the TMA study cannot be read ({exc})"
        if study is not None and not sid:        # a TMA project whose slide cannot be told
            return None, "the slide cannot be identified, so its TMA cores cannot be applied"
        tma = study is not None and study.get("slide_id") in (None, sid)
        if not tma and not sid:
            return None, ""                      # not a TMA project, slide unknown: the old run
        try:
            saved = RK.load_saved(pd, sid)
        except (RegionsError, ValueError, OSError) as exc:
            return None, f"the Regions result cannot be read ({exc}): Save again in Regions"
        if saved is None:
            if tma:
                return None, "this TMA project has no saved Regions result: Save in Regions first"
            return None, ""
        doc = saved["document"]
        from ..core.regions.document import classified_exclusions
        def freeze(parent, study_used, select=RA.SELECT_TICKED):
            frozen_study = study_used if study_used is not None or not joint else {"slide_id": ""}
            return RA.build_snapshot(pd, sid, seg, study=frozen_study, parent=parent,
                                     saved=saved, select=select)
        if joint:
            from ..core.project_identity import region_id_of_roi
            parents = [{"region_id": None, "bbox_fullres": [int(v) for v in roi["bbox_fullres"]],
                        "polygon_fullres": roi.get("polygon_fullres") or None} for roi in rois]
            modes = [RA.analysis_mode(doc, study, parent) for parent in parents]
            has_exclusions = any(classified_exclusions(doc))
            if not RK.table_matches(pd, saved):
                return None, f"ROI “{rois[0].get('name')}” cannot run. the last Regions Save was interrupted: Save again in Regions. No ROI was started."
            if all(mode == "roi" for mode in modes) and not has_exclusions:
                return None, ""
            kind = preseg_input.INPUT_KIND.get(method)
            if kind is None:
                mode = next((m for m in modes if m != "roi"), "roi")
                what = "the TMA cores" if mode == "tma" else ("the Regions cores" if mode == "cores" else "the Regions exclusions")
                return None, f"{method} cannot follow {what} (it has no per-cell rules): choose another method"
            try:
                with open(os.path.join(os.path.dirname(os.path.abspath(fused_path)), "params.json"), encoding="utf-8") as f:
                    fusion = (json.load(f) or {}).get("fusion_settings") or {}
            except (OSError, ValueError) as exc:
                return None, f"the fused input cannot say where it lies or how it was made ({exc})"
            fcfg = fusion.get("fusion_config")
            if not fcfg:
                return None, "the fused input records no fusion settings: generate fused.zarr again in Step1"
            seg = preseg_input.seg_channels(method, fcfg)
            entries, states = [], []
            def request(snap):
                return {"snapshot": snap, "identity": snap["identity"], "input_kind": kind,
                        "selection_mode": snap["selection_mode"], "fusion_settings_hash": fusion.get("hash")}
            for roi, parent, mode in zip(rois, parents, modes):
                entry = {"roi_name": roi.get("name"), "roi_id": ctx.get("workspace_id"),
                         "region_id": region_id_of_roi(sid, roi), "bbox_fullres": roi.get("bbox_fullres"),
                         "polygon_fullres": roi.get("polygon_fullres"), "request": None, "skip": ""}
                entries.append(entry)
                if mode == "roi" and not has_exclusions:
                    states.append("grid")
                    continue
                try:
                    snap = freeze(parent, study if mode == "tma" else None)
                    entry["request"] = request(snap)
                    states.append("grid" if mode == "roi" else "run")
                except RA.NothingTicked:
                    states.append("not ticked")
                except RA.AnalysisError as exc:
                    if exc.omitted:
                        keys = {o.get("position_key") for o in exc.omitted if o.get("position_key") is not None}
                        uids = {o.get("uid") for o in exc.omitted if o.get("uid") is not None}
                        subset = dict(doc, cores={uid: core for uid, core in doc.get("cores", {}).items()
                                                  if (core.get("position_key") in keys if doc.get("map_sha256") else uid in uids)})
                        states.append("not eligible" if RA.analysis_mode(subset, study, parent) != "roi" else "not ticked")
                    else:
                        return None, f"ROI “{entry['roi_name']}” cannot run. {str(exc).rstrip('.')}. No ROI was started."
                except RegionsError as exc:
                    return None, f"ROI “{entry['roi_name']}” cannot run. {str(exc).rstrip('.')}. No ROI was started."
            cored = [i for i, mode in enumerate(modes) if mode != "roi"]
            if cored and all(states[i] == "not ticked" for i in cored):
                for i in cored:
                    try:
                        entries[i]["request"] = request(freeze(parents[i], study if modes[i] == "tma" else None, RA.SELECT_ALL_ELIGIBLE))
                        states[i] = "run"
                    except RA.AnalysisError as exc:
                        if exc.omitted or str(exc).startswith("no core can run"):
                            states[i] = "not eligible"
                        else:
                            return None, f"ROI “{entries[i]['roi_name']}” cannot run. {str(exc).rstrip('.')}. No ROI was started."
                    except RegionsError as exc:
                        return None, f"ROI “{entries[i]['roi_name']}” cannot run. {str(exc).rstrip('.')}. No ROI was started."
                lines = [f"{e['roi_name']} — " + (f"{len(e['request']['snapshot']['cores'])} cores" if state == "run" else "grid" if state == "grid" else "no core is eligible (check numbering and QC in Regions)") for e, state in zip(entries, states)]
                if any(state in ("run", "grid") for state in states):
                    if not ask("No core is selected in Regions. Run all eligible cores for this run only?\n" + "\n".join(lines)):
                        return None, None
                else:
                    return None, "These ROIs cannot run:\n" + "\n".join(lines)
            else:
                lines = [f"{e['roi_name']} — " + ("no core is eligible (check numbering and QC in Regions)" if state == "not eligible" else "no core is ticked to run") for e, state in zip(entries, states) if state in ("not eligible", "not ticked")]
                if lines:
                    listing = "These ROIs cannot run:\n" + "\n".join(lines)
                    if not any(state in ("run", "grid") for state in states):
                        return None, listing
                    if not ask(listing + "\nContinue with the other ROIs?"):
                        return None, None
            for entry, state in zip(entries, states):
                if state in ("not eligible", "not ticked"):
                    entry["skip"] = "no core is eligible (check numbering and QC in Regions)" if state == "not eligible" else "no core is ticked to run"
            return {"joint": True, "entries": entries, "content_sha256": saved["content_sha256"]}, ""
        if not tma and doc.get("map_sha256"):
            return None, ""                       # existing missing-study compatibility
        try:
            bbox = fused_region(fused_path)[0]
        except (TissueUnavailable, OSError, ValueError) as exc:
            return None, f"the fused input cannot say where it lies or how it was made ({exc})"
        poly = (rois[0].get("polygon_fullres") if rois else None) or None
        parent = {"region_id": None, "bbox_fullres": [int(v) for v in bbox], "polygon_fullres": poly}
        mode = RA.analysis_mode(doc, study, parent)
        tma, cored = mode == "tma", mode == "cores"
        if mode == "roi" and not any(classified_exclusions(doc)):
            return None, ""
        kind = preseg_input.INPUT_KIND.get(method)
        if kind is None:
            what = "the TMA cores" if tma else ("the Regions cores" if cored else "the Regions exclusions")
            return None, (f"{method} cannot follow {what} (it has no per-cell rules): "
                          "choose another method")
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(fused_path)), "params.json"),
                      encoding="utf-8") as f:
                fusion = (json.load(f) or {}).get("fusion_settings") or {}
        except (OSError, ValueError) as exc:
            return None, f"the fused input cannot say where it lies or how it was made ({exc})"
        fcfg = fusion.get("fusion_config")
        if not fcfg:
            return None, "the fused input records no fusion settings: generate fused.zarr again in Step1"
        seg = preseg_input.seg_channels(method, fcfg)

        if not tma and not cored:
            try:
                snap = freeze(parent, None)
            except RegionsError as exc:
                return None, str(exc)
            stop = sum(1 for e in snap["exclusions"] if e["seg_invalid"])
            print(f"[Step2] Regions exclusions frozen for this run: {len(snap['exclusions'])} "
                  f"exclusions ({stop} stop segmentation), {(time.perf_counter() - t0) * 1000:.0f} ms")
            return {"snapshot": snap, "identity": snap["identity"], "input_kind": kind,
                    "selection_mode": snap["selection_mode"],
                    "fusion_settings_hash": fusion.get("hash")}, ""
        study_used = study if tma else None
        try:
            try:
                snap = freeze(parent, study_used)
            except RA.NothingTicked:
                # the candidate is built BEFORE the question, and that one is what runs
                snap = freeze(parent, study_used, RA.SELECT_ALL_ELIGIBLE)
                left_out = ("Cores whose numbering awaits review, QC-excluded cores and cores outside this "
                            "region are still left out." if tma else
                            "Cores without an outline and cores outside this region are still left out.")
                if not ask(f"No {'TMA ' if tma else ''}core is selected (no Run tick in Regions).\n\n"
                           f"All {len(snap['cores'])} eligible cores will be run by default. "
                           f"{left_out}\n\nContinue?"):
                    return None, None
        except RegionsError as exc:
            return None, str(exc)
        print(f"[Step2] {'TMA ' if tma else ''}cores frozen for this run: {len(snap['cores'])} cores "
              f"({snap['selection_mode']}), {(time.perf_counter() - t0) * 1000:.0f} ms")
        return {"snapshot": snap, "identity": snap["identity"], "input_kind": kind,
                "selection_mode": snap["selection_mode"],
                "fusion_settings_hash": fusion.get("hash")}, ""

    def _step3_core_items(self):
        """Step3: the chosen run's frozen cores, as at its freeze."""
        from ..core.regions import analysis as RA
        from ..core.regions import display as RD
        self._step3_core_snapshot_failures = set()
        run_dir = self.__dict__.get("_step3_core_run_dir")
        entry = next((e for e in (self.__dict__.get("_step3_entries") or {}).values()
                      if e.run.run_dir == self.__dict__.get("_step3_core_run_dir")), None)
        records = entry.run.meta.get("rois", []) if entry else []
        if len([r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]) >= 2 and any(isinstance(r, dict) and "regions_snapshot" in r for r in records):
            items = []
            shown = [r for r in self._rois if self._roi_id(r) not in self._disabled_region_ids]
            home = self.__dict__.get("_step3_mask_roi_dir")
            own = bool(home and entry.run.workspace and
                       os.path.realpath(entry.run.workspace) == os.path.realpath(home))
            for record in records:
                if not isinstance(record, dict) or not record.get("regions_snapshot"):
                    continue
                # another workspace's run follows the current ROI, as its masks do
                roi = (step3_masks.match_live_roi(record, shown, self._roi_id) if own
                       else next((r for r in shown if r is self._active_roi), None))
                if roi is None:
                    continue
                mount = self.__dict__.get("_step3_mount")
                stack = getattr(getattr(mount, "host", None), "stack", None)
                if stack is not None and not getattr(stack.provider, "_roi_sources", None) and roi is not self._active_roi:
                    continue
                try:
                    found = RD.snapshot_items(RA.load_snapshot(os.path.join(run_dir, record["regions_snapshot"])))
                    for item in found:
                        y0, y1, x0, x1 = roi["bbox_fullres"]
                        item["clip"] = roi.get("polygon_fullres") or [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
                    items.extend(found)
                except Exception as exc:
                    self._step3_core_snapshot_failures.add((run_dir, record.get("roi_name")))
                    print(f"[TMA cores] step3: snapshot cannot be read ({exc})")
            labelled = {}
            for item in items:
                if not item.get("label"):
                    continue
                poly = item.get("polygon") or []
                clip = item.get("clip") or []
                if not poly or not clip:
                    continue
                core_path = QtGui.QPainterPath()
                core_path.addPolygon(QtGui.QPolygonF([QtCore.QPointF(float(x), float(y)) for x, y in poly]))
                core_path.closeSubpath()
                roi_path = QtGui.QPainterPath()
                roi_path.addPolygon(QtGui.QPolygonF([QtCore.QPointF(float(x), float(y)) for x, y in clip]))
                roi_path.closeSubpath()
                score = 2 if roi_path.contains(core_path.boundingRect().center()) else int(roi_path.intersects(core_path))
                if not score:                       # not in a Shown ROI
                    item.pop("label", None)
                    continue
                previous = labelled.get(item["id"])
                if previous is None or score > previous[0]:
                    if previous is not None:
                        previous[1].pop("label", None)
                    labelled[item["id"]] = (score, item)
                else:
                    item.pop("label", None)
            return items
        path = os.path.join(run_dir, "regions_snapshot.json") if run_dir else ""
        if not path or not os.path.isfile(path):
            return []
        try:
            return RD.snapshot_items(RA.load_snapshot(path))
        except Exception as exc:                            # noqa: BLE001
            print(f"[TMA cores] step3: the run's Regions snapshot cannot be read ({exc})")
            return []

    def _viewer_roi_sources(self):
        from .step1_display_types import sanitize_roi_polygon
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        result = [{"name": r.get("name") or "", "bbox": r.get("bbox_fullres"),
                   "polygon": r.get("polygon_fullres"),
                   "visible": self._roi_id(r) not in self._disabled_region_ids} for r in rois]
        # Rectangular fallbacks draw first so valid polygons retain their pixels.
        def refused(r):
            y0, y1, x0, x1 = r["bbox"]
            return bool(sanitize_roi_polygon(r["polygon"], (x0, x1, y0, y1))[1])
        result.sort(key=lambda r: not refused(r))
        return result if len(result) >= 2 else None

    def _step3_whole_slide(self):
        """Step3's whole-slide viewer (block 2c-2): a second instance of
        Step1's mount, resident, in Step3's viewer slot. Its fallback widget
        is the slot's notice."""
        mount = self.__dict__.get("_step3_mount")
        if mount is None:
            mount = Step1WholeSlideMount(self, parent=self, camera_reason="step3",
                                         labels=True)
            mount.camera_sink = self._on_step3_camera
            mount.camera_jump_sink = self._on_step3_jump
            self._step3_mount = mount
            def mask_status_changed():
                binding = mount.label_binding
                stack = getattr(mount.host, "stack", None)
                if binding is not None and not hasattr(binding, "slot_groups") and stack is not None:
                    self._step3_apply_masks()
                    live = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi" and self._roi_id(r) not in self._disabled_region_ids]
                    if live and not getattr(stack.provider, "_roi_sources", None):
                        self._refresh_core_outlines("step3")
                        table = getattr(stack.provider, "source_table", None)
                        current = self._active_roi or {}
                        if table is not None and current and (table._roi_name, tuple(table._roi_bbox or ())) != (
                                current.get("name") or "", tuple(current.get("bbox_fullres") or ())):
                            QTimer.singleShot(0, lambda: self._step3_sync_whole_slide_source("fallback"))
                self._step3_update_mask_hint()
            mount.mask_status_changed.connect(mask_status_changed)
            mount.viewer.roi_sources = lambda: MainWindow._viewer_roi_sources(self)
            for strip in (self._roi_strip, self._step0._roi_strip, self.__dict__.get("_step3_roi_strip")):
                if strip is None:
                    continue
                def refresh_visibility(*_):
                    def refresh():
                        if self.__dict__.get("_current_step") == 3:
                            notice = self._step3.viewer_notice()
                            black = hasattr(notice, "_step3_original_style")
                            rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
                            all_hidden = bool(rois) and all(self._roi_id(r) in self._disabled_region_ids for r in rois)
                            self._step3_sync_whole_slide_source("visibility")
                            if not (black or all_hidden):
                                self._step3_apply_masks()
                            # after the outlines the sync has queued
                            QTimer.singleShot(0, self._step3_update_mask_hint)
                    if self.__dict__.get("_current_step") == 3:
                        QTimer.singleShot(0, refresh)
                strip.visibility_changed.connect(refresh_visibility)
            # THE NAVIGATOR CLICK must not depend on Step1's viewer having
            # been built: a restart that goes straight to Step3 never builds
            # it. One connection (UniqueConnection), wired here as well.
            try:
                self._display.navigator_created.connect(
                    self._wire_step1_tissue_navigation, Qt.UniqueConnection)
            except TypeError:
                pass
            layout = self._step3.viewer_layout()
            if layout is not None:
                mount.install(layout, self._step3.viewer_notice())
        return mount

    def _step3_viewer_shown(self, mount):
        """The viewer draws: it is on screen and the notice is not."""
        mount.host.setVisible(True)
        notice = self._step3.viewer_notice()
        if notice is not None:
            notice.setVisible(False)
        self._step3.set_viewer_notice(None)

    def _step3_viewer_failed(self, mount, path, reason):
        """Fail closed: nothing of the old source stays on screen or reads."""
        print(f"[Step3-Viewer] whole-slide viewer unavailable: {reason}")
        self._step3_mount_refused_for = path
        try:
            mount.pause_requests()
        except Exception:                                   # noqa: BLE001
            pass
        mount.restore_legacy()
        self._step3.set_viewer_notice(
            f"The whole-slide view could not open: {reason}")
        self._step3_refresh_masks()
        return False

    @staticmethod
    def _viewer_black_state(mount, notice, hidden):
        """Every ROI Hidden: the viewer reads nothing and is covered in black,
        its wheel and drag still move the camera; a viewer with no slide open
        yet has the notice, black, in its place. The cover goes when the
        viewer resumes."""
        if hidden:
            if not hasattr(notice, "_step3_original_style"):
                notice._step3_original_style = notice.styleSheet()
                notice._step3_paused_by_black = not mount.paused
            mount.pause_requests()
            opened = mount.host.stack is not None and not mount.ahead_stack_open
            notice.setText("")
            notice.setStyleSheet("background: black;")
            if opened:
                notice.hide()
                mount.host.show()
                mount.set_black(True)
            else:
                mount.host.hide()
                notice.show()
            return True
        if hasattr(notice, "_step3_original_style"):
            notice.setStyleSheet(notice._step3_original_style)
            del notice._step3_original_style
            if getattr(notice, "_step3_paused_by_black", False):
                mount.resume_requests()
            del notice._step3_paused_by_black
            if hasattr(notice, "hide"):
                notice.hide()
        return False

    @_perf("switch.step3_follow")
    def _step3_follow_step(self, active):
        """Step3's viewer follows the step: paused unless Step3 is on screen."""
        mount = self.__dict__.get("_step3_mount")
        if active != 3:
            if mount is not None:
                mount.pause_requests()
            return False
        if not getattr(self, "loader", None):
            return False
        path = str(getattr(self.loader, "filepath", "") or "")
        if self.__dict__.get("_step3_mount_refused_for") == path:
            return False
        mount = self._step3_whole_slide()
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        notice = self._step3.viewer_notice()
        hidden = bool(rois) and all(self._roi_id(r) in self._disabled_region_ids for r in rois)
        leaving_black = hasattr(notice, "_step3_original_style")
        if MainWindow._viewer_black_state(mount, notice, hidden):
            self._step3_refresh_masks()
            return True
        if mount.host.stack is not None:
            try:
                mount.sync_source("handoff")
                mount.set_mode(self._step1_preview_mode)   # as Step1's entry
                if mount.paused:
                    mount.resume_requests()
                else:
                    mount.activate()
                getattr(mount, "set_group_visibility", lambda: False)()
            except Exception as exc:                        # noqa: BLE001
                return self._step3_viewer_failed(mount, path, exc)
            if mount.host.stack is None:
                return self._step3_viewer_failed(mount, path, "the source could not be reopened")
            self._step3_viewer_shown(mount)
            self._step3_refresh_masks()
            return True
        reason = "the slide could not be opened"
        try:
            opened = mount.open()
        except Exception as exc:                            # noqa: BLE001
            opened, reason = None, exc
        if opened is None:
            return self._step3_viewer_failed(mount, path, reason)
        self._step3_mount_refused_for = None
        mount.set_mode(self._step1_preview_mode)
        if mount.paused:
            mount.resume_requests()
        self._step3_viewer_shown(mount)
        self._wire_step1_tissue_navigation()
        if leaving_black:
            self._apply_owner_camera_to(3)               # opened by a Show: where the user was
        self._step3_refresh_masks()
        return True

    # ── Step3's masks (block 4c) ──────────────────────────────────────
    def _step3_mask_context(self):
        """(roi_dir, roi_name, roi_bbox) of the current ROI workspace."""
        roi_dir = str((self.step0_output or {}).get("roi_dir") or "")
        roi = self.__dict__.get("_active_roi") or {}
        return roi_dir, roi.get("name") or "", roi.get("bbox_fullres")

    @staticmethod
    def _step3_run_label(entry, current_ws=None, several=False):
        """`method · run time`, `(active)` for the current workspace's active
        run, the region for a run of several, the workspace for another one."""
        run = entry.run
        created = str(run.created_at or "")[:16].replace("T", " ")
        label = run.display or (f"{run.method} · {created}" if created else run.method)
        if several:
            label += f" · {entry.roi_name}"
        if run.active and run.workspace == current_ws:
            label += "  (active)"
        if run.workspace != current_ws:
            label += f"  [{run.workspace_label or 'loaded'}]"
        return label

    @staticmethod
    def _step3_run_tag(run):
        """Block RM (§5): the fuse run this run was made from, by its display
        name, right-aligned at its row's end (none for a loaded run outside
        a workspace's runs/)."""
        return str(getattr(run, "upstream_display", "") or "")

    @staticmethod
    def _step3_runs_with_provenance(runs):
        """Block A6 W4 (user ruling 2026-10-02): the run folders that have a
        `segmentation_run` provenance entry (A3). A run without one is shown
        as `unknown`; nothing is compared, no hash is made."""
        from ..core import provenance as prov
        known, entries_of = set(), {}
        for run in runs:
            project_dir, _ws = prov.find_workspace(run.run_dir)
            if project_dir is None:
                continue
            if project_dir not in entries_of:
                try:
                    entries_of[project_dir] = [
                        e.get("location") or {} for e in prov.load_entries(project_dir)
                        if e.get("kind") == "segmentation_run"]
                except (OSError, ValueError):
                    entries_of[project_dir] = []
            loc = prov.location(project_dir, run.run_dir)
            if any(prov._same_location(loc, other) for other in entries_of[project_dir]):
                known.add(run.run_dir)
        return known

    def _step3_slide_path(self):
        return str(getattr(getattr(self, "loader", None), "filepath", "") or "")

    # ── Step3's results window (multi-result plan §3.1) ───────────────
    def _step3_results_window(self):
        """THE floating results window, made once; hidden until asked for."""
        win = self.__dict__.get("_step3_results")
        if win is None:
            win = Step3ResultsWindow(self)
            # on top: steps aside for other programs, back only on Step3
            hide_when_away(win, allowed=lambda: self._stack.currentWidget() is self._step3)
            win.ticks_changed.connect(self._step3_apply_masks)
            win.style_changed.connect(self._step3_on_mask_style)
            win.use_requested.connect(self._step3_on_run_chosen)
            win.delete_requested.connect(lambda run_dir: self._rm_delete_run(run_dir, parent=win))
            win.load_requested.connect(lambda: self._step3_load_run())
            self._step3_results = win
        return win

    def _step3_show_results(self):
        win = self._step3_results_window()
        _bring_to_front(win)                       # also out of the minimized state
        return win

    def _step3_follow_page(self):
        win = self.__dict__.get("_step3_results")
        if win is None:
            return
        on_step3 = self._stack.currentWidget() is self._step3
        if not on_step3 and win.isVisible():
            self._step3_results_away = True
            win.hide()
        elif on_step3 and self.__dict__.pop("_step3_results_away", False):
            win.show()

    @staticmethod
    def _step3_slot_key(key, kind):
        return f"{key}\x1e{kind}"

    def _step3_resolved(self, entry, shapes):
        """`resolve_masks` of one entry, once per entry and viewer levels."""
        cache = self.__dict__.setdefault("_step3_resolve_cache", {})
        token = (entry.key, tuple(tuple(s) for s in shapes))
        found, stamp = cache.get(token, (None, None))

        def pyramids_now(resolved):
            # the pyramid places of masks resolved without one, as they are on
            # disk now: one built since (by a binding gone with a rebuilt
            # viewer) is resolved again (codex review 2)
            out = []
            for src in (resolved.get(CELL), resolved.get(NUCLEUS)):
                if src is not None and src.pyramid is None:
                    try:
                        out.append(os.stat(src.pyramid_path).st_mtime_ns)
                    except OSError:
                        out.append(None)
            return tuple(out)
        if found is not None and pyramids_now(found) != stamp:
            found = None
        if found is None:
            try:
                found = step3_masks.resolve_masks(entry.run, entry.roi_name, entry.bbox, shapes)
            except Exception as exc:                        # noqa: BLE001
                found = {"cell": None, "nucleus": None,
                         "reasons": {"cell": str(exc), "nucleus": str(exc)}}
            cache[token] = (found, pyramids_now(found))
        return found

    @_perf("switch.step3_refresh_masks")
    def _step3_refresh_masks(self, requested_dir=None):
        """Step3 as a general result viewer (block B3): the runs of EVERY ROI
        workspace of the project made on the open slide, plus the ones loaded
        with `Load…`, each shown on its own region, as rows of the results
        window. One of them is the active record (`Use`; Step4 quantifies
        it); every ticked mask of every row is drawn (plan §3)."""
        win = self.__dict__.get("_step3_results")
        if win is None:
            return None
        roi_dir, roi_name, roi_bbox = self._step3_mask_context()
        current_ws = os.path.realpath(roi_dir) if roi_dir else ""
        if self.__dict__.get("_step3_mask_roi_dir") != roi_dir:
            self._step3_mask_key = None             # another workspace: no current choice
            current = self._project_state.active_segmentation_run
            if current is not None and not self._run_in_current_workspace(current.run_dir):
                self._project_state.clear_segmentation_run()
        self._step3_mask_roi_dir = roi_dir
        self._step3_mask_refusal = None             # a new look at the list
        slide = self._step3_slide_path()
        try:
            runs = (step3_masks.list_project_runs(roi_dir, slide)
                    if roi_dir and os.path.isdir(roi_dir) else [])
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step3] segmentation runs could not be listed: {exc}")
            runs = []
        listed = {r.run_dir for r in runs}
        runs += [r for r in self.__dict__.get("_step3_loaded_runs") or []
                 if r.run_dir not in listed]
        items = step3_masks.entries(runs)
        # Block A8 (C-a): what is current comes from the project state; the
        # mask key below is only Step3's display cache of it.
        current_key = None
        current = self._project_state.active_segmentation_run
        if requested_dir is None and current is not None:
            if current.region:
                current_key = f"{current.run_dir}\x1f{current.region}"
            else:
                requested_dir = current.run_dir
        # a run only LOADED becomes the active record by `Use` alone (plan
        # §3.1; codex review 2): without a current choice it is not a candidate
        loaded_dirs = {r.run_dir for r in self.__dict__.get("_step3_loaded_runs") or []} - listed
        pool = (items if requested_dir is not None or current_key is not None
                else [e for e in items if e.run.run_dir not in loaded_dirs])
        entry = step3_masks.choose_entry(pool, requested_dir=requested_dir,
                                         current_key=current_key,
                                         workspace=current_ws, roi_name=roi_name)
        self._step3_mask_runs = runs
        self._step3_entries = {e.key: e for e in items}
        if entry is not None:
            now = self._project_state.active_segmentation_run
            if now is None or now.origin != "step3" or (now.run_dir, now.region) != (
                    os.path.realpath(entry.run.run_dir), entry.roi_name):
                self._project_state.choose_segmentation_run(
                    entry.run.run_dir, entry.roi_name, origin="step3")
        elif current is not None:
            self._project_state.clear_segmentation_run()     # nothing of it is listed
        self._step3_mask_key = entry.key if entry is not None else None
        self._step3_core_run_dir = entry.run.run_dir if entry is not None else None
        self._refresh_core_outlines("step3")
        several = {r.run_dir: len(step3_masks.run_regions(r)) > 1 for r in runs}
        project = run_store.project_dir_of(roi_dir) if roi_dir else None
        if entry is not None and run_store.kind_of(entry.run.run_dir) == "segment":
            self._rm_note_viewing(entry.run.run_dir)        # §6: what is viewed
        mount = self.__dict__.get("_step3_mount")
        stack = getattr(getattr(mount, "host", None), "stack", None) if mount else None
        self._step3_mask_problem = None
        if items and stack is None:
            self._step3_mask_problem = "Masks need the whole-slide viewer"
        shapes = None
        if stack is not None:
            provider = stack.provider
            shapes = [provider.level_shape(level) for level in range(provider.num_levels)]
        rows = []
        for e in items:
            resolved = self._step3_resolved(e, shapes) if shapes is not None else None
            has = (tuple(k for k in KINDS if resolved.get(k) is not None) if resolved is not None
                   else KINDS)
            # `(active)` is the chosen run now, not the one viewed before
            active = entry is not None and e.run.run_dir == entry.run.run_dir
            rows.append(RowInfo(
                key=e.key, run_dir=e.run.run_dir,
                title=self._step3_run_label(dataclasses.replace(e, run=dataclasses.replace(
                    e.run, active=active)), current_ws, several[e.run.run_dir]),
                tag=self._step3_run_tag(e.run),
                deletable=(bool(project) and run_store.kind_of(e.run.run_dir) == "segment"
                           and run_store.project_dir_of(e.run.run_dir) == project),
                has=has, reasons=tuple(sorted(((resolved or {}).get("reasons") or {}).items()))))
        win.set_rows(rows, entry.key if entry is not None else None)
        # the default (plan §3.1, ruling 8): once, at scene start -- the
        # active record's cells, or its nuclei when it has no cell mask
        # (`Use` ends the wait for it first: it never ticks, codex review 3)
        if entry is not None and shapes is not None and not self.__dict__.get("_step3_ticks_started"):
            self._step3_ticks_started = True
            rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
            for item in (e for e in items if e.run.run_dir == entry.run.run_dir) if len(rois) >= 2 else (entry,):
                win.tick_default(item.key)
        self._step3_roi_bbox = roi_bbox
        self._step3_apply_masks()
        return entry

    def _step3_apply_masks(self):
        """Every ticked mask of every row to the viewer, in drawing order
        (plan §3.2): rows from the bottom of the list up -- the top row lies
        on top -- and within a row cells, then nuclei. Set only when the
        slots differ from the ones drawn, so a refresh clears nothing."""
        win = self.__dict__.get("_step3_results")
        mount = self.__dict__.get("_step3_mount")
        stack = getattr(getattr(mount, "host", None), "stack", None) if mount else None
        slots = []
        groups = {}
        if win is not None and stack is not None:
            provider = stack.provider
            shapes = [provider.level_shape(level) for level in range(provider.num_levels)]
            ticked = set(win.ticked())
            entries = self.__dict__.get("_step3_entries") or {}
            live = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
            sources = getattr(provider, "_roi_sources", None) or []
            paths = {e.run.workspace for e in entries.values() if e.run.workspace}
            paths.add(self.__dict__.get("_step3_mask_roi_dir"))
            paths = {p: os.path.realpath(p) for p in paths if p}
            for key in reversed(win.keys()):
                entry = entries.get(key)
                if entry is None:
                    continue
                group = None
                if len(live) >= 2:
                    record = next((r for r in entry.run.meta.get("rois", [])
                                   if isinstance(r, dict) and r.get("roi_name") == entry.roi_name), {})
                    same_workspace = bool(entry.run.workspace and self.__dict__.get("_step3_mask_roi_dir") and
                                          paths.get(entry.run.workspace) == paths.get(self._step3_mask_roi_dir))
                    own = step3_masks.match_live_roi(record, live, self._roi_id, entry.bbox) if same_workspace else None
                    if own is None and same_workspace:
                        continue
                    target = own if own is not None else self._active_roi
                    if target is None or self._roi_id(target) in self._disabled_region_ids:
                        continue
                    if sources:
                        group = next((i for i, source in enumerate(sources)
                                      if source.get("name") == target.get("name") and
                                      tuple(source.get("bbox") or ()) == tuple(target.get("bbox_fullres") or ())), None)
                        if group is None:
                            continue
                    elif target is not self._active_roi:
                        continue
                resolved = self._step3_resolved(entry, shapes)
                for kind in KINDS:
                    if (key, kind) in ticked and resolved.get(kind) is not None:
                        slot_key = self._step3_slot_key(key, kind)
                        if group is not None:
                            groups[slot_key] = group
                        slots.append((slot_key, resolved[kind],
                                      win.style(key, kind)))
        if mount is not None:
            def ident(items):
                return [(k, src.mask_path, tuple(src.bbox), src.pyramid_path) for k, src, _st in items or []]
            binding = getattr(mount, "label_binding", None)
            old_groups = getattr(binding, "slot_groups", {}) if binding is not None else {}
            changed_groups = binding is not None and groups != old_groups
            if binding is not None:
                binding.slot_groups = groups
            if ident(slots) != ident(mount.mask_slots()) or changed_groups:
                mount.set_mask_slots(slots or None)
        self._step3_update_mask_hint()

    def _step3_on_run_chosen(self, key):
        """`Use`: the record Step4 quantifies (one at a time); the ticks are
        not touched (a plain run folder is taken too)."""
        run_dir, _sep, roi = str(key).partition("\x1f")
        self._step3_ticks_started = True        # the scene default is not `Use`'s to give
        if roi:
            self._project_state.choose_segmentation_run(run_dir, roi, origin="step3")
            self._step3_refresh_masks()
        else:
            self._step3_refresh_masks(requested_dir=run_dir)

    def _step3_pick_run_folder(self):
        """Where `Load…` asks for a folder: the system dialog. A seam -- a
        test answers directly instead of opening a modal box."""
        start = os.path.dirname(os.path.dirname(self.__dict__.get("_step3_mask_roi_dir") or "")) \
            or os.getcwd()
        return QtWidgets.QFileDialog.getExistingDirectory(
            self, "Load a Step2 result (its run folder)", start)

    def _step3_load_run(self):
        """`Load…`: any Step2 run folder -- another workspace, another
        project -- as long as it was made on the open slide. It joins the
        list with its cells ticked (its nuclei when it has no cell mask);
        it does not become the active record (that is `Use`)."""
        path = self._step3_pick_run_folder()
        if not path:
            return False
        run = step3_masks.load_run(path)
        if isinstance(run, str):
            self._step3_mask_refusal = f"Not loaded: {run}"
        elif not step3_masks.same_slide(step3_masks.run_slide(run), self._step3_slide_path()):
            made_on = step3_masks.run_slide(run) or "an unrecorded slide"
            self._step3_mask_refusal = (f"Not loaded: this result was made on another slide "
                                        f"({os.path.basename(made_on)})")
        else:
            loaded = [r for r in self.__dict__.get("_step3_loaded_runs") or []
                      if r.run_dir != run.run_dir]
            self._step3_loaded_runs = loaded + [run]
            self._step3_refresh_masks()
            self._step3_mask_refusal = None
            mine = [e for e in (self.__dict__.get("_step3_entries") or {}).values()
                    if os.path.realpath(e.run.run_dir) == os.path.realpath(run.run_dir)]
            win = self.__dict__.get("_step3_results")
            if win is not None:
                for entry in mine:
                    win.tick_default(entry.key)
            self._step3_update_mask_hint()
            return True
        print(f"[Step3] {self._step3_mask_refusal}")
        self._step3_update_mask_hint()
        return False

    def _step3_on_segmentation_done(self, _output_dir):
        """Step2 finished in the background: a new run for the list, the
        current choice kept -- only while Step3 is on screen."""
        if self.__dict__.get("_current_step") == 3:
            self._step3_refresh_masks()

    def _step3_on_mask_style(self, key, kind, change):
        mount = self.__dict__.get("_step3_mount")
        if mount is not None:
            mount.set_slot_style(self._step3_slot_key(key, kind), **change)

    def _step3_release_runs(self, inside):
        """Block RM §9, several results (plan §3.1): the runs `inside` the
        paths about to be deleted leave the list and the picture at once;
        the other records, loaded runs and ticks stay; the active record is
        cleared only when it is one of them."""
        win = self.__dict__.get("_step3_results")
        entries = self.__dict__.get("_step3_entries") or {}
        gone = [k for k, e in entries.items() if inside(e.run.run_dir)]
        self._step3_loaded_runs = [r for r in self.__dict__.get("_step3_loaded_runs") or []
                                   if not inside(r.run_dir)]
        self._step3_mask_runs = [r for r in self.__dict__.get("_step3_mask_runs") or []
                                 if not inside(r.run_dir)]
        self._step3_entries = {k: e for k, e in entries.items() if k not in gone}
        current = self._project_state.active_segmentation_run
        if current is not None and inside(current.run_dir):
            self._project_state.clear_segmentation_run()
            self._step3_mask_key = None
        if win is not None:
            win.forget(gone)
        self._step3_apply_masks()        # their reads and builds are told to stop before the move

    def _step3_clear_masks(self):
        """The dataset moved: no list, no choice, no ticks, no hint."""
        self._step3_mask_runs = []
        self._step3_entries = {}
        self._step3_mask_key = None
        self._step3_core_snapshot_failures = set()
        self._step3_exclusion_snapshot_failures = set()
        self._project_state.clear_segmentation_run()      # block A8
        self._step3_loaded_runs = []            # loaded for the old dataset's slide
        self._step3_mask_roi_dir = None
        self._step3_mask_problem = None
        self._step3_mask_refusal = None
        self._step3_resolve_cache = {}
        self._step3_ticks_started = False       # the next scene starts with the default again
        mount = self.__dict__.get("_step3_mount")
        if mount is not None:
            # the mount keeps its masks across a close; these are the old
            # dataset's and must not come back when it reopens
            mount.set_mask_slots(None)
        win = self.__dict__.get("_step3_results")
        if win is not None:
            win.forget(win.keys())
            win.set_rows([])
            self._step3_update_mask_hint()

    def _step3_mask_hint_text(self):
        """The window's one viewer-wide line, most important first; what is
        one record's goes on its own row (`_step3_row_statuses`)."""
        refusal = self.__dict__.get("_step3_mask_refusal")
        if refusal:
            return refusal
        if not self.__dict__.get("_step3_mask_runs"):
            rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
            return ("No segmentation results for these ROIs — run Step2" if len(rois) >= 2
                    else "No segmentation results for this ROI — run Step2")
        problem = self.__dict__.get("_step3_mask_problem")
        if problem:
            return problem
        mount = self.__dict__.get("_step3_mount")
        if mount is None:
            return ""
        status = mount.mask_status()
        if not status.get("available"):
            return status.get("reason") or ""
        if status.get("error"):
            return f"Masks: {status['error']}"
        if status.get("budget"):
            return "Mask memory is full: part of the view has no mask"
        entry = next((e for e in (self.__dict__.get("_step3_entries") or {}).values()
                      if e.run.run_dir == self.__dict__.get("_step3_core_run_dir")), None)
        if entry is not None and len([r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]) >= 2:
            skipped = entry.run.meta.get("skipped_rois") or []
            messages = [f"{r.get('roi_name')} was skipped in this run: {r.get('reason')}"
                        for r in skipped if isinstance(r, dict)]
            if messages:
                return "; ".join(messages)
        return ""

    def _step3_row_statuses(self):
        """Each record's own line (plan §3.1): why its masks cannot be shown,
        that its zoomed-out masks are being prepared, a read error, or that
        part of it lies outside the current ROI."""
        win = self.__dict__.get("_step3_results")
        if win is None:
            return {}
        mount = self.__dict__.get("_step3_mount")
        stack = getattr(getattr(mount, "host", None), "stack", None) if mount else None
        status = mount.mask_status() if mount is not None else {}
        entries = self.__dict__.get("_step3_entries") or {}
        roi_bbox = step3_masks._bbox(self.__dict__.get("_step3_roi_bbox"))
        shapes = None
        if stack is not None:
            provider = stack.provider
            shapes = [provider.level_shape(level) for level in range(provider.num_levels)]
        out = {}
        live = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        paths = {e.run.workspace for e in entries.values() if e.run.workspace}
        paths.add(self.__dict__.get("_step3_mask_roi_dir"))
        paths = {p: os.path.realpath(p) for p in paths if p}
        for key in win.keys():
            entry = entries.get(key)
            text, warn = "", False
            own = None
            if entry is not None and len(live) >= 2:
                record = next((r for r in entry.run.meta.get("rois", [])
                               if isinstance(r, dict) and r.get("roi_name") == entry.roi_name), {})
                same_workspace = bool(entry.run.workspace and self.__dict__.get("_step3_mask_roi_dir") and
                                      paths.get(entry.run.workspace) == paths.get(self._step3_mask_roi_dir))
                own = step3_masks.match_live_roi(record, live, self._roi_id, entry.bbox) if same_workspace else None
                if own is None and same_workspace:
                    text, warn = f"{entry.roi_name} — its outline has changed since this run.", True
                failed = (self.__dict__.get("_step3_core_snapshot_failures", set()) |
                          self.__dict__.get("_step3_exclusion_snapshot_failures", set()))
                if not text and (entry.run.run_dir, entry.roi_name) in failed:
                    text, warn = f"{entry.roi_name} — the run's Regions snapshot cannot be read. Re-run Step2.", True
            if entry is not None and shapes is not None:
                resolved = self._step3_resolved(entry, shapes)
                if not text and resolved["cell"] is None and resolved["nucleus"] is None:
                    why = resolved["reasons"].get("cell") or resolved["reasons"].get("nucleus") or ""
                    text, warn = f"Mask not shown: {why} — re-run Step2", True
            slots = [status.get(self._step3_slot_key(key, kind)) or {} for kind in KINDS]
            if not text:
                errors = [s.get("error") for s in slots if s.get("error")]
                if errors:
                    text, warn = f"Masks: {errors[0]}", True
                elif any(s.get("building") for s in slots):
                    text = "Preparing zoomed-out masks…"
                else:
                    here = [s.get("coarse_unavailable") for s in slots if s.get("unavailable_here")]
                    if here:
                        text, warn = f"Zoomed out, masks cannot be shown: {here[0]}", True
            if not text and entry is not None and own is None and not step3_masks.inside(entry.bbox, roi_bbox):
                text = "Part of this result lies outside the current ROI; it is not shown there"
            if not text and own is not None and self._roi_id(own) in self._disabled_region_ids:
                text = "Hidden — still included in Step4"
            out[key] = (text, warn)
            win.set_row_status(key, text, warn)
        return out

    def _step3_update_mask_hint(self):
        win = self.__dict__.get("_step3_results")
        if win is None:
            return ""
        text = self._step3_mask_hint_text()
        if text != win.hint.full_text():
            win.set_hint(text)
            if text:
                print(f"[Step3] mask: {text}")            # once per change, not per frame
        self._step3_row_statuses()
        return text

    def _close_step3_viewer(self):
        """The dataset moved: Step3's viewer closes; the next entry reopens."""
        mount = self.__dict__.get("_step3_mount")
        self._step3_mount_refused_for = None
        self._step3_clear_masks()
        if mount is None:
            return False
        try:
            mount.close()
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step3-Viewer] close failed: {exc}")
        self._step3.set_viewer_notice(None)
        return True

    def _step1_whole_slide_step_changed(self, active):
        viewer2 = self.__dict__.get("_step2_viewer")
        if viewer2 is not None and active != 2:
            viewer2.follow(False)                  # paused: it reads nothing elsewhere
        if active != 1:
            # Leaving Step1 empties the montage's caches and ends its thread.
            self._close_montage_supply()
        result = self._step1_whole_slide_step_changed_inner(active)
        if viewer2 is not None and active == 2:
            if viewer2.mount is not None and viewer2.mount.host.stack is not None:
                viewer2.follow(True)               # now: a repaint before a timer would draw nothing
            else:
                QTimer.singleShot(0, lambda: viewer2.follow(self.__dict__.get("_current_step") == 2))
        if active in (1, 3):
            # after the viewer on screen has (re)opened: the TMA cores over it
            QTimer.singleShot(0, lambda w="step1" if active == 1 else "step3":
                              self._refresh_core_outlines(w))
        elif active == 2 and self.__dict__.get("_step2") is not None:
            QTimer.singleShot(0, self._step2.refresh_core_outlines)   # a Save may have changed them
        if active == 1:
            # ...and COMING BACK draws it again (block B3): nothing else asks
            # for the montage's pictures on a step change, so only its
            # outlines -- a layer of their own -- were left. Once the page is
            # on screen (the request refuses a hidden montage).
            QTimer.singleShot(0, self._request_montage_images)
        return result

    def _follow_step1_left_tab(self, index):
        """`Save Fusion Settings` only under the Fusion tab (block B3)."""
        tabs = self.__dict__.get("_step1_left_tabs")
        btn = self.__dict__.get("_btn_save_fusion_settings")
        if tabs is None or btn is None:
            return
        btn.setVisible(tabs.tabText(index) == "Fusion")

    def _step1_whole_slide_step_changed_inner(self, active):
        """Follow the step: Step1 composes only while it is on screen.

        Colours, Intensity and the fusion draft are shared, so a tick made
        in Step0 would otherwise drive a recomposition of a picture nobody
        is looking at. Coming back composes ONCE, which is what picks up
        everything that moved while Step1 was away.
        """
        host = self.__dict__.get("_regions_view")
        if active == 1:
            self._step3_follow_step(active)        # pause Step3's first
            if host is not None:
                host.follow(active, self.REGIONS_STEP)
            return self._step1_follow_step(active)
        result = self._step1_follow_step(active)   # pause Step1's first
        if active == self.REGIONS_STEP:
            self._step3_follow_step(active)
            if host is not None:
                host.follow(active, self.REGIONS_STEP)
            return result
        if host is not None:
            host.follow(active, self.REGIONS_STEP)
        self._step3_follow_step(active)
        return result

    @_perf("switch.step1_follow")
    def _step1_follow_step(self, active):
        self._stop_step1_ahead()                     # the entry takes over
        mount = getattr(self, "_step1_mount", None)
        if active != 1:
            if mount is not None:
                # RESIDENT, NOT READING (block 2c-2): paused, it issues no
                # new read while another step is on screen (block 2a).
                mount.pause_requests()
            return False
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        hidden = bool(rois) and all(self._roi_id(r) in self._disabled_region_ids for r in rois)
        notice = self.__dict__.get("_step1_black_notice")
        if hidden:
            mount = self._step1_whole_slide()
            if notice is None:
                notice = QLabel("")
                layout = self.viewer_tab.layout()
                layout.insertWidget(layout.indexOf(mount.host), notice, 1)
                self._step1_black_notice = notice
            self.prev_gv.hide()
            MainWindow._viewer_black_state(mount, notice, True)
            return True
        leaving_black = notice is not None and hasattr(notice, "_step3_original_style")
        if notice is not None:
            MainWindow._viewer_black_state(mount, notice, False)
        if mount is not None and mount.ahead_stack_open:
            if mount.open_ahead_backend():
                mount.set_mode(self._step1_preview_mode)
                self._wire_step1_tissue_navigation()
        if not getattr(self, "loader", None):
            return False
        path = str(getattr(self.loader, "filepath", "") or "")
        if getattr(self, "_step1_mount_refused_for", None) == path:
            # ALREADY TRIED AND FAILED for this slide. Retrying on every step
            # change would repeat the same failure, and the same cost, each
            # time the user walks back into Step1.
            return False
        mount = self._step1_whole_slide()
        if hasattr(mount.host, "show"):
            mount.host.show()
        if mount.host.stack is not None:
            # A HANDOFF MAY HAVE LANDED while Step1 was away -- another ROI,
            # a regenerated corrected product, a republished manifest. The
            # identity says so; the viewer rebinds and keeps the viewport.
            with perf_trace.span("step1.entry.sync_source"):
                mount.sync_source("handoff")
            # THE MODE IT IS SHOWN IN. A viewer built ahead (or kept from
            # before) may predate the session's mode: a restore sets the mode
            # with no reconcile, which tells no viewer. Paused, this only
            # records it; the resume composes it. Same mode: nothing happens.
            mount.set_mode(self._step1_preview_mode)
            with perf_trace.span("step1.entry.activate"):
                if mount.paused:
                    mount.resume_requests()
                else:
                    mount.activate()
                getattr(mount, "set_group_visibility", lambda: False)()
            if leaving_black:
                self._refresh_core_outlines("step1")
            return True
        try:
            with perf_trace.span("step1.entry.mount_open"):
                opened = mount.open()
        except Exception as exc:                            # noqa: BLE001
            # FAIL CLOSED, and visibly in the log: a slide this viewer cannot
            # open leaves the OLD patch view on screen rather than an empty
            # tab. The rollback path is why it is still there.
            print(f"[Step1-Viewer] whole-slide viewer unavailable: {exc}")
            opened = None
        if opened is None:
            self._step1_mount_refused_for = path
            mount.restore_legacy()
            self._repay_legacy_preview()
            return False
        self._step1_mount_refused_for = None
        mount.set_mode(self._step1_preview_mode)
        self._wire_step1_tissue_navigation()
        if leaving_black:
            self._apply_owner_camera_to(1)               # opened by a Show: where the user was
            self._refresh_core_outlines("step1")
        return True

    # ── Step1 prepared ahead (docs/v17_save_inplace_step1_ahead_plan.md §9) ──
    #
    # While Step0 is on screen and still, Step1's viewer is built (once) and
    # its view -- the camera Step1 will adopt on entry -- read, so entering
    # Step1 shows a sharp picture at once (user ruling 2026-11-02/03). One
    # piece per turn of the event loop; it gives way to Step0's own reads,
    # to production runs and to any Step0 camera move.
    STEP1_AHEAD_QUIET_MS = 700        # Step0 still this long: start
    STEP1_AHEAD_BUILD_QUIET_S = 2.0   # ...and this long for a build piece
                                      # (~1 s each on a cold HDD, once per slide)
    STEP1_AHEAD_STEP_MS = 60          # between two pieces of the build
    STEP1_AHEAD_PAINT_MS = 100        # between two off-screen paints
    STEP1_AHEAD_ROUND_S = 10.0        # one round's deadline

    def _arm_step1_ahead(self, why=""):
        """(Re)start the quiet wait; a round under way stops (Step0 moved,
        a handoff landed, ...)."""
        if self.__dict__.get("_closing") or self.__dict__.get("_step1_ahead_off"):
            return
        try:
            self._stop_step1_ahead()
            self._step1_ahead_armed_at = time.monotonic()
            self._step1_ahead_next(self.STEP1_AHEAD_QUIET_MS)
        except RuntimeError:
            # A WINDOW THAT WAS NEVER BUILT (the handoff reader is driven
            # against half-constructed windows): nothing to prepare.
            return

    def _stop_step1_ahead(self):
        """No more pieces; a preparation running in the core is paused."""
        timer = self.__dict__.get("_step1_ahead_timer")
        if timer is not None:
            timer.stop()
        self._step1_ahead_round = None
        mount = self.__dict__.get("_step1_mount")
        binding = getattr(mount, "gpu_binding", None)
        end = getattr(binding, "end_ahead", None)
        if end is not None:
            try:
                end()
            except Exception as exc:                        # noqa: BLE001
                error_hook.report(exc, "Step1 prepared ahead: stop")

    def _step1_ahead_next(self, ms):
        timer = self.__dict__.get("_step1_ahead_timer")
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._step1_ahead_step)
            self._step1_ahead_timer = timer
        timer.start(int(ms))

    def _step1_ahead_gate(self):
        """(why no piece may run now, or ""; whether that is worth waiting
        out -- a busy Step0, a job -- rather than giving up until re-armed)."""
        if self.__dict__.get("_closing"):
            return "closing", False
        if self._current_step != 0:
            return "Step0 is not on screen", False
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        if rois and all(self._roi_id(r) in self._disabled_region_ids for r in rois):
            return "all ROIs hidden", False
        step0 = self.__dict__.get("_step0")
        if not getattr(self, "loader", None) or not (self.step0_output or {}).get(
                "step0_manifest_path"):
            return "no Step0 result for Step1 yet", False
        if self._camera_dataset(0) != self._camera_dataset(1):
            return "Step0 shows another slide than Step1", False
        path = str(getattr(self.loader, "filepath", "") or "")
        if self.__dict__.get("_step1_mount_refused_for") == path:
            return "the Step1 viewer cannot open this slide", False
        busy = self._busy_reason()
        production = getattr(step0, "production_correction_busy", None)
        busy = busy or (production() if callable(production) else None)
        if busy:
            return str(busy), True
        reads = getattr(step0, "reads_busy", None)
        if callable(reads) and reads():
            return "Step0 is reading", True
        return "", False

    def _step1_ahead_step(self):
        """ONE piece -- build the stack, build the backend, rebuild a source
        that moved, or prepare / paint the view -- then the next turn."""
        why, wait = self._step1_ahead_gate()
        if why:
            if self.__dict__.get("_step1_ahead_round") is not None:
                self._stop_step1_ahead()
            if wait:
                self._step1_ahead_next(self.STEP1_AHEAD_QUIET_MS)
            return
        try:
            self._step1_ahead_piece()
        except Exception as exc:                            # noqa: BLE001
            # never a reason for Step0 to fail: the entry does it the usual way
            self._stop_step1_ahead()
            self._step1_ahead_off = True
            error_hook.report(exc, "Step1 prepared ahead")

    def _step1_ahead_build_wait(self):
        """Seconds still to wait before a BUILD piece may run (0: now)."""
        quiet = time.monotonic() - float(self.__dict__.get("_step1_ahead_armed_at") or 0.0)
        return max(0.0, self.STEP1_AHEAD_BUILD_QUIET_S - quiet)

    def _step1_ahead_piece(self):
        mount = self.__dict__.get("_step1_mount")
        building = (mount is None or mount.host.stack is None or mount.ahead_stack_open
                    or mount.source_pending_while_paused)
        wait = self._step1_ahead_build_wait() if building else 0.0
        if wait > 0.0:
            self._step1_ahead_next(wait * 1000.0 + 1)
            return
        if mount is None or (mount.host.stack is None and not mount.ahead_stack_open):
            mount = self._step1_whole_slide()
            with perf_trace.span("step1.ahead.stack"):
                opened = mount.open_ahead_stack()
            if opened:
                self._step1_ahead_next(self.STEP1_AHEAD_STEP_MS)
            return                                  # (not opened: the entry tries, and says why)
        if mount.ahead_stack_open:
            with perf_trace.span("step1.ahead.backend"):
                built = mount.open_ahead_backend()
            if built:
                mount.set_mode(self._step1_preview_mode)
                self._wire_step1_tissue_navigation()
                self._step1_ahead_next(self.STEP1_AHEAD_STEP_MS)
            return
        if not mount.paused:
            return                                  # it is on screen: not ours
        if mount.source_pending_while_paused:
            with perf_trace.span("step1.ahead.rebuild"):
                mount.rebuild_paused()
            self._step1_ahead_next(self.STEP1_AHEAD_STEP_MS)
            return
        # W2g (user ruling 2026-11-15): Regions' viewer too. A Step0 Save that
        # moved the region left it paused on the old source; rebuilt on entry,
        # the old picture was torn down on screen -- a visible flash. Rebuilt
        # here, while Step0 is on screen, the entry finds the new source.
        regions = getattr(self.__dict__.get("_regions_view"), "mount", None)
        if (regions is not None and regions.host.stack is not None
                and regions.source_pending_while_paused):
            with perf_trace.span("regions.ahead.rebuild"):
                rebuilt = regions.rebuild_paused()
            if rebuilt:
                self._step1_ahead_next(self.STEP1_AHEAD_STEP_MS)
                return
        binding, layer = mount.gpu_binding, mount.gpu_layer
        if binding is None or not hasattr(binding, "prepare_ahead") \
                or not hasattr(layer, "paint_ahead"):
            return                                  # the Python paths: nothing ahead
        round_ = self.__dict__.get("_step1_ahead_round")
        if round_ is None:
            # the camera Step1 adopts on entry, then the core reads it
            self._apply_owner_camera_to(1)
            getattr(mount, "set_group_visibility", lambda: False)()
            if not binding.prepare_ahead():
                return
            round_ = self._step1_ahead_round = {"t0": time.monotonic(), "paints": 0}
        report = layer.paint_ahead() or {}
        round_["paints"] += 1
        from .core_gl_session import CoreGlSession
        done = (not report.get("failed") and binding.idle()
                and CoreGlSession.again_ms(report) is None)
        over = time.monotonic() - round_["t0"] > self.STEP1_AHEAD_ROUND_S
        if report.get("capacity_exceeded"):
            layer.release_to_coarse()               # gives the blocks back
        if done or over or report.get("failed") or report.get("capacity_exceeded"):
            perf_trace.mark("step1.ahead.round", paints=round_["paints"],
                            ms=round((time.monotonic() - round_["t0"]) * 1000.0),
                            why="done" if done else "deadline" if over else "stopped")
            self._stop_step1_ahead()
            return
        self._step1_ahead_next(self.STEP1_AHEAD_PAINT_MS)

    # ── the shared camera (C4.5a) ─────────────────────────────────────
    def _camera_dataset(self, step=None):
        """WHICH SLIDE a camera is a position on: the one `step` shows.

        Block A7 (codex): Step0 shows ITS OWN loaded slide, which the window
        only learns at the first Save -- so Step0's writes and entries are
        labelled with Step0's slide, Step1 / Step3's with the window's."""
        if step == 0:
            page = self.__dict__.get("_step0")
            path = getattr(getattr(page, "loader", None), "filepath", "") or ""
        else:
            path = getattr(getattr(self, "loader", None), "filepath", "") or ""
        return os.path.realpath(str(path)) if path else ""

    # Block A7: a step's USER navigation (drag / wheel / right-drag zoom) and
    # its explicit JUMPS (Navigator, patch, preview, Fit, compare entry, the
    # first fit after a Load) reach the owner; nothing else does. Only the
    # step on screen writes -- a hidden viewer's late notice is not a place
    # the user chose to be.
    def _on_step0_camera(self, camera, reason=""):
        return self._camera_write(0, camera, reason, jump=False)

    def _on_step1_camera(self, camera, reason=""):
        return self._camera_write(1, camera, reason, jump=False)

    def _on_step2_camera(self, camera, reason=""):
        return self._camera_write(2, camera, reason, jump=False)

    def _on_step3_camera(self, camera, reason=""):
        return self._camera_write(3, camera, reason, jump=False)

    def _on_step0_jump(self, camera, reason=""):
        return self._camera_write(0, camera, reason, jump=True)

    def _on_step1_jump(self, camera, reason=""):
        return self._camera_write(1, camera, reason, jump=True)

    def _on_step2_jump(self, camera, reason=""):
        return self._camera_write(2, camera, reason, jump=True)

    def _on_step3_jump(self, camera, reason=""):
        return self._camera_write(3, camera, reason, jump=True)

    def _camera_write(self, step, camera, reason, jump):
        if self._current_step != step:
            return False
        dataset = self._camera_dataset(step)
        if not dataset:
            return False
        shot = snapshot_from(dataset, camera, f"step{step}:{reason}")
        if shot is None:
            return False
        # W2g: Step0's load fit, offered again after the layout settled, is
        # taken only while that fit is still the last thing any step wrote
        # -- after any user move a resize writes nothing (A7).
        relayout = step == 0 and reason == "step0-load-relayout"
        if relayout and not self.__dict__.get("_camera_load_fit_live"):
            return False
        if step == 0:
            self._arm_step1_ahead("step0-camera")     # Step1 follows, once it rests
        owner = self._camera_owner
        written = owner.jump(step, shot) if jump else owner.user_navigated(step, shot)
        if written:
            self._camera_load_fit_live = step == 0 and reason in ("step0-load", "step0-load-relayout")
        return written

    def _apply_owner_camera_to(self, step):
        """Put the user's camera on the step being ENTERED. Not read back:
        the viewer renders it with its own clamp, and that clamp is the
        viewer's, not the user's (E4)."""
        dataset = self._camera_dataset(step)
        owner = self._camera_owner
        if dataset and owner.dataset and owner.dataset != dataset:
            # ANOTHER SLIDE: the old coordinates are no place on it (U10).
            owner.reset_for_dataset(dataset)
            self._camera_load_fit_live = False
        shot = owner.current(dataset)
        if shot is None:
            return False
        cx, cy, scale = shot.camera
        if step == 0:
            page = self.__dict__.get("_step0")
            apply = getattr(page, "apply_camera_snapshot", None)
            return bool(apply is not None and apply(cx, cy, scale))
        if step in (1, 2, 3):
            mount = (getattr(self, "_step1_mount", None) if step == 1
                     else getattr(self.__dict__.get("_step2_viewer"), "mount", None) if step == 2
                     else self.__dict__.get("_step3_mount"))
            return bool(mount is not None and mount.host.stack is not None
                        and mount.apply_camera(cx, cy, scale))
        if step == self.REGIONS_STEP:
            host = self.__dict__.get("_regions_view")
            return bool(host is not None and host.apply_camera(cx, cy, scale))
        return False

    def _step1_sync_whole_slide_source(self, reason="handoff"):
        """Rebind Step1's whole-slide viewer if its source moved."""
        try:
            mount = getattr(self, "_step1_mount", None)
            # A slide that failed to open before deserves another try once
            # the handoff has moved: what failed may be exactly what moved.
            if getattr(self, "_step1_mount_refused_for", None) is not None:
                self._step1_mount_refused_for = None
        except RuntimeError:
            # A WINDOW THAT WAS NEVER BUILT. The handoff reader is a public
            # entry and is exercised against half-constructed windows, whose
            # C++ side refuses every attribute; a viewer that does not exist
            # has no source to rebind.
            return False
        self._step3_sync_whole_slide_source(reason)
        if self.__dict__.get("_regions_view") is not None:
            self._regions_view.sync(reason)
        if mount is None or mount.host.stack is None:
            return False
        try:
            moved = bool(mount.sync_source(reason))
            QTimer.singleShot(0, lambda: self._refresh_core_outlines("step1"))   # its view may be new
            return moved
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1-Viewer] rebind failed: {exc}")
            mount.restore_legacy()
            self._repay_legacy_preview()
            return False

    def _step3_sync_whole_slide_source(self, reason="handoff"):
        """The handoff moved: Step3's viewer rebinds too (block 2c-2); a
        failure falls back like a failed open, and a slide refused before
        gets another try."""
        if self.__dict__.get("_current_step") == 3:
            rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
            if (rois and all(self._roi_id(r) in self._disabled_region_ids for r in rois)) \
                    or hasattr(self._step3.viewer_notice(), "_step3_original_style"):
                return self._step3_follow_step(3)
        try:
            self._step3_mount_refused_for = None
            mount = self.__dict__.get("_step3_mount")
        except RuntimeError:
            return False
        if mount is None or mount.host.stack is None:
            return False
        try:
            if reason == "visibility":
                if mount.set_group_visibility():
                    QTimer.singleShot(0, lambda: self._refresh_core_outlines("step3"))
                    return False
            moved = bool(mount.sync_source(reason))
            if moved or reason != "visibility" or len(self._rois) >= 2:
                QTimer.singleShot(0, lambda: self._refresh_core_outlines("step3"))
            return moved
        except Exception as exc:                            # noqa: BLE001
            path = str(getattr(getattr(self, "loader", None), "filepath", "") or "")
            return self._step3_viewer_failed(mount, path, exc)

    def _queue_fusion_settings_state(self):
        """`_update_fusion_settings_state`, once, right after this turn."""
        if self.__dict__.get("_fusion_state_queued"):
            return
        self._fusion_state_queued = True

        def run():
            self._fusion_state_queued = False
            if self._current_step != 1:
                self._fusion_state_owed = True
                return
            self._fusion_state_owed = False
            self._update_fusion_settings_state()
        QTimer.singleShot(0, run)

    def _repay_legacy_preview(self):
        """The old patch view is back on screen: draw the frame it was owed
        while the whole-slide viewer covered it (block A9-O1)."""
        if self.__dict__.pop("_legacy_preview_owed", False):
            self._schedule_preview_update()

    def _step1_whole_slide_active(self):
        """Is the whole-slide viewer the picture Step1 is showing?

        FALSE FOR ANYTHING THAT IS NOT A BUILT WINDOW. This gates the old
        patch path, which is also driven against half-constructed windows
        whose C++ side refuses every attribute; the honest answer there is
        that no whole-slide viewer is showing, so the old path runs as it
        always did.
        """
        try:
            mount = getattr(self, "_step1_mount", None)
            return bool(mount is not None and mount.host.stack is not None
                        and mount.host.isVisibleTo(self.viewer_tab))
        except RuntimeError:
            return False

    def _wire_step1_tissue_navigation(self, popup=None):
        """A click on the shared Tissue Preview, into the ONE controller.

        The popup, its overview and its `navigate_requested` are the ones
        that already exist; this adds no window and no control, only a
        second listener that answers while STEP1 is the step on screen.

        THE POPUP IS LAZY. It is built the first time someone opens the
        Tissue Preview, which is usually AFTER Step1 first opens its viewer,
        so this is called from two places: here, in case it already exists,
        and from `navigator_created`, which is the only moment it is
        guaranteed to.
        """
        popup = popup if popup is not None else self._display.navigator()
        overview = getattr(popup, "overview", None)
        signal = getattr(overview, "navigate_requested", None)
        if signal is None:
            return False
        try:
            signal.connect(self._on_step1_tissue_navigate,
                           Qt.UniqueConnection)
        except TypeError:                       # already connected
            return False
        return True

    def _on_step1_tissue_navigate(self, y, x):
        """Teleport the camera of the step on screen -- Step1's viewer or
        Step3's (block 2c-2) -- keeping the viewport size."""
        if self._current_step == 1:
            mount = getattr(self, "_step1_mount", None)
        elif self._current_step == 3:
            mount = self.__dict__.get("_step3_mount")
        elif self._current_step == self.REGIONS_STEP:
            mount = getattr(self.__dict__.get("_regions_view"), "mount", None)
        elif self._current_step == 2 and self.__dict__.get("_step2_viewer") is not None \
                and self._step2_viewer.shown():
            mount = self._step2_viewer.mount       # user ruling 2026-10-19: Step2's picture follows too
        else:
            return False
        if mount is None or mount.host.stack is None:
            return False
        rect = mount.host.stack.view.view_box.viewRect()
        size = max(1, int(min(rect.width(), rect.height())))
        return mount.jump_to_point(int(y), int(x), size)

    def _show_step3_tissue_navigator(self):
        """Open the shared Tissue Preview from Step3 with Step3's rights.

        Block S5 (user ruling 2026-09-26): the ROIs are Step0/Step1's and
        frozen here; the patches are edited here and synced everywhere, like
        Step1's. `show_navigator` sets the policy it is given, so this entry
        must give Step3's, never Step1's (which may delete an ROI)."""
        self._display.show_navigator(_CTX_STEP3, roi_policy="read_only",
                                     patch_editable=True)

    def _show_regions_tissue_navigator(self):
        """Open the shared Tissue Preview from Regions: Regions' own picture
        (its display-only ticks, §13.7), the ROIs and patches read-only."""
        self._display.show_navigator(_CTX_REGIONS, roi_policy="read_only", patch_editable=False)

    def _show_tissue_navigator(self):
        """Open the shared Tissue Preview from Step1.

        Through Block01's display layer, not through Step0. The popup is one
        window for the whole process and the layer is what resolves every
        step's button to it; a `self._step0.<...>` here would make Step0 a
        service locator for a window Step1, Step2 and Step3 use as much.
        """
        self._display.show_navigator(_CTX_STEP1, roi_policy="delete_only",
                                     patch_editable=True)

    # ── Step1's render context (what the coordinator asks this window) ──

    def tissue_render_mode(self):
        return (tissue_compose.MODE_FUSION
                if self._step1_preview_mode == STEP1_PREVIEW_FUSION
                else tissue_compose.MODE_OVERLAY)

    def _saved_product_stamp(self, path):
        """When the saved product last changed (the run's own markers).

        Asked at most every half second: it is read per frame."""
        now = time.monotonic()
        memo_path, at, stamp = self._saved_stamp_memo
        if memo_path == path and now - at < 0.5:
            return stamp
        stamp = []
        for name in (path, os.path.join(os.path.dirname(path), ".done"),
                     os.path.join(os.path.dirname(path), "params.json")):
            try:
                stamp.append(os.stat(name).st_mtime_ns)
            except OSError:
                stamp.append(0)
        stamp = tuple(stamp)
        self._saved_stamp_memo = (path, now, stamp)
        return stamp

    def _saved_stage_port(self):
        """What the downstream Tissue Preview draws: the saved stage.

        The same table Step1's viewer is given (`Step1ViewerBinding`): the
        decisions, the corrected product, the ROI and the handoff revision.
        Its key moves whenever any of them -- or the product on disk -- does.
        """
        loader = self.loader
        shape = getattr(loader, "shape", None) if loader is not None else None
        if not shape or len(shape) < 2 or int(shape[0]) <= 0:
            return None
        try:
            stride = int(loader.overview_downsample())
        except Exception:                                   # noqa: BLE001
            stride = 32
        path = str(self._corrected_zarr_path or "")
        decisions = {str(k): str(v) for k, v in
                     dict(self._corrected_decisions or {}).items()}
        roi = self._active_roi or {}
        bbox = roi.get("bbox_fullres")
        bbox = (tuple(int(v) for v in bbox)
                if bbox and len(bbox) == 4 else None)
        name = str(roi.get("name") or "")
        rois = [r for r in getattr(self, "_rois", ()) if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        regions = tuple((str(r.get("name") or ""), tuple(r.get("bbox_fullres") or ()),
                         tuple(tuple(p) for p in (r.get("polygon_fullres") or ()))) for r in rois)
        if len(regions) >= 2:
            name, bbox = regions[0][0], regions[0][1]
        output = self.step0_output or {}
        revision = ""
        for field in ("channel_remap_config_hash", "handoff_hash",
                      "step0_manifest_path"):
            if output.get(field):
                revision = str(output.get(field))
                break
        level0 = (int(shape[0]), int(shape[1]))
        key = (os.path.abspath(str(getattr(loader, "filepath", "") or "")),
               level0, stride, path, tuple(sorted(decisions.items())), bbox,
               name, revision, regions if len(regions) >= 2 else (),
               self._saved_product_stamp(path) if path else ())
        memo_key, table = self._saved_stage_memo
        if memo_key != key:
            from ..viewer.step1_source import Step1SourceTable
            table = Step1SourceTable(decisions=decisions,
                                     corrected_zarr_path=path, roi_name=name,
                                     roi_bbox=bbox, handoff_revision=revision)
            roi_tables = [(Step1SourceTable(decisions=decisions, corrected_zarr_path=path,
                           roi_name=n, roi_bbox=b, handoff_revision=revision), b, poly)
                          for n, b, poly in regions] if len(regions) >= 2 else None
            self._saved_stage_memo = (key, (table, roi_tables))
        else:
            table, roi_tables = table
        result = {"key": key, "table": table, "level0_shape": level0, "stride": stride}
        if roi_tables is not None:
            result["roi_tables"] = roi_tables
        return result

    def tissue_render_snapshot(self, computed_only=True):
        """Step1's frame: Step1's ticks, the science's weights, the spec
        published for the downstream steps. See `_tissue_snapshot`."""
        return self._tissue_snapshot(self._DISPLAY_SCOPES.get(1, ""), display_only=False,
                                     publish=True, computed_only=computed_only)

    def _tissue_snapshot(self, scope, display_only=False, publish=True, computed_only=True):
        """Everything a whole-slide frame needs, as plain values -- for
        `scope`'s ticks (Step1's, or Regions' display-only ones, §13.7).
        `display_only`: Overlay shows every ticked channel at 1.0;
        `publish`: the frame's spec becomes the one downstream steps draw
        (Step1 only).

        THE WHOLE SLIDE, not the current patch: this is a navigation
        thumbnail, and stretching a patch across it would be a picture of
        somewhere else. The arrays come from Block01's low-resolution service
        -- the same ones Step0's thumbnail and the display seed use -- so a
        weight change re-tints resident pixels and reads nothing.

        ONLY THE CHANNELS THIS FRAME NEEDS. Overlay asks for what is ticked;
        fusion asks for the effective config's contributors plus the nucleus.
        A 29- or 57-channel panel must not become 29 or 57 reads because one
        weight moved.

        Returns None when nothing is drawable yet. Channels that have not
        arrived are named in `loading` and requested in the background; the
        frame draws what IS there rather than holding the popup empty or
        leaving the previous step's picture up.
        """
        mode = self.tissue_render_mode()
        state = self._display.state
        # the ticks of THIS context's scope, whatever step is on screen (§13)
        with (state.using_scope(scope)
              if scope and hasattr(state, "using_scope") else contextlib.nullcontext()):
            step1_visible = list(self.config.visible_channels())
        if mode == tissue_compose.MODE_OVERLAY:
            wanted = list(step1_visible)
            weights = {ch: (1.0 if display_only else self._overlay_weight(ch)) for ch in wanted}
        else:
            # THE TICK DECIDES WHAT THIS FRAME SHOWS, in Fusion as in
            # Overlay (user ruling, 2026-09-23). The effective config is
            # still the model's whole answer -- weights, groups and the
            # nucleus are read from it and never written by this -- and the
            # ticks decide which of them this thumbnail and the published
            # spec are made of. An unticked nucleus leaves as `("", 0.0)`,
            # the shape the composer already reads as "no nucleus".
            effective = self._effective_fusion_config()
            shown = set(step1_visible)
            groups = {name: {ch: weight
                             for ch, weight in (data.get("channels") or {}).items()
                             if ch in shown}
                      for name, data in (effective.get("groups") or {}).items()}
            group_weights = {
                name: float(data.get("group_weight", 1.0) or 0.0)
                for name, data in (effective.get("groups") or {}).items()}
            nuc = effective.get("nucleus") or {}
            nuc_ch = str(nuc.get("channel", "") or "")
            if nuc_ch and nuc_ch not in shown:
                nuc_ch = ""
                nuc = {"channel": "", "weight": 0.0}
            wanted = list({nuc_ch} if nuc_ch else set())
            for ch_weights in groups.values():
                wanted.extend(ch_weights.keys())
            wanted = sorted(set(ch for ch in wanted if ch))
        if not wanted:
            if display_only:
                # §13.7: nothing ticked in a display-only page is an EMPTY
                # picture, said as one -- not "nothing yet" (which keeps the
                # previous frame up)
                return {"blank": True, "token": self._step0.tissue_dataset_token()}
            return None
        arrays, loading = {}, []
        for ch in wanted:
            # THE SAVED STAGE: a corrected channel's saved product, never
            # Step0's raw slide, all on one grid (`viewer/tissue_grid.py`)
            arr = self._display.tissue_array(ch)
            if arr is None:
                loading.append(ch)
            else:
                arrays[ch] = arr
        if loading:
            loading = list(self._display.ensure_tissue_arrays(loading))
            for ch in wanted:
                if ch not in arrays:
                    arr = self._display.tissue_array(ch)
                    if arr is not None:
                        arrays[ch] = arr
        if not arrays:
            return None
        # Every array in one frame has to be the same picture of the same
        # slide; a channel off another pyramid level would be composited at
        # the wrong scale.
        shape = next(iter(arrays.values())).shape[:2]
        mismatched = [ch for ch, arr in arrays.items()
                      if arr.shape[:2] != shape]
        for ch in mismatched:
            arrays.pop(ch, None)
            loading.append(ch)
        if not arrays:
            return None
        # COMPUTED WINDOWS ONLY: a channel without one is named as loading
        # and its seed goes to the seed thread. A percentile here would be a
        # whole-slide pass inside a snapshot callback.
        mappings = {}
        for ch in list(arrays):
            window = (state.mapping(ch) if computed_only
                      else state.mapping_or_seed(ch))
            if window is None:
                self._display.request_mapping_seed(ch)
                loading.append(ch)
                arrays.pop(ch, None)
            else:
                mappings[ch] = window
        if not arrays:
            return None
        # The page's dataset key: the token travels with the pixels to the
        # overview panels. See `Step0Page.tissue_render_snapshot`.
        token = self._step0.tissue_dataset_token()
        snapshot = {
            "mode": mode,
            "token": token,
            "arrays": arrays,
            "mappings": mappings,
            "colors": {ch: state.color_rgb01(ch) for ch in arrays},
            "loading": tuple(sorted(set(loading))),
        }
        # The SPEC: the semantic description of this picture, published so
        # every step draws the same one and can COMPOSE IT AGAIN when a
        # colour, a display window or a weight moves. Not the pixels -- pixels
        # cannot answer a later change, which is what made Step2/Step3 go
        # dead.
        #
        # `wanted`, not `arrays`: the channels this picture is OF, whether or
        # not they have arrived. Writing the resident set here meant a channel
        # still loading when the user walked downstream dropped out of the
        # configuration for good -- never requested again, never in the final
        # frame.
        spec = {"mode": mode, "token": token,
                "channels": tuple(sorted(wanted)),
                "weights": {}, "groups": {}, "group_weights": {},
                "nucleus": ("", 0.0),
                "fallback_norm": None, "to_rgb": None}
        if mode == tissue_compose.MODE_OVERLAY:
            snapshot["weights"] = {ch: weights.get(ch, 0.0) for ch in arrays}
            spec["weights"] = {ch: float(weights.get(ch, 0.0))
                               for ch in wanted}
            if not any(w > 0 for w in snapshot["weights"].values()):
                # Everything ticked is at zero: an empty picture is a real
                # answer here, and the composer returns None for it. Said as
                # "nothing to draw" rather than as a frame of black.
                return None
        else:
            fusion_bits = {
                "groups": groups,
                "group_weights": group_weights,
                "nucleus": (nuc_ch, float(nuc.get("weight", 0.0) or 0.0)),
                # The loader's own normalisation and the engine's own
                # cyto/nucleus-to-RGB step, passed in rather than
                # reimplemented: the thumbnail and the patch preview are the
                # same fusion or they are two answers.
                "fallback_norm": (self.loader._norm if self.loader is not None
                                  else (lambda a: a)),
                "to_rgb": self.fusion.to_rgb,
            }
            snapshot.update(fusion_bits)
            spec.update(fusion_bits)
        # Published, not kept: there is ONE spec for the process and the
        # downstream contexts read it rather than copying it. Step1's alone:
        # Regions' picture is its own and never reaches Step2/Step3 (§13.7).
        if publish:
            self._display.publish_render_spec(spec)
        return snapshot

    def tissue_render_spec(self):
        """The spec every step draws. None until Step1 has composed once."""
        return self._display.render_spec()

    def set_render_weight(self, channel, weight):
        """A weight write from this window. A FACADE over the model.

        It used to be the owner's entry: the services held this object as the
        "weight owner" and moved a Step1 row. The model owns the number now,
        and everything that has to happen when it moves happens in
        `_on_fusion_draft_changed`, wherever the edit came from.
        """
        return self._display.set_render_weight(channel, weight)

    def render_weight(self, channel):
        return self._display.render_weight(channel)

    def _refresh_published_render_spec(self):
        """Re-publish the spec from the CURRENT model state.

        Used when the weights move while a downstream step is drawing: Step1
        is not composing, so nothing else would rebuild the spec, and the
        shared one would keep the weights the user has just changed away
        from.
        """
        spec = self._display.render_spec()
        if not spec:
            return
        spec = dict(spec)
        if spec.get("mode") == tissue_compose.MODE_OVERLAY:
            spec["weights"] = {ch: self._overlay_weight(ch)
                               for ch in spec.get("channels") or ()}
        else:
            effective = self._effective_fusion_config()
            spec["groups"] = {
                name: dict(data.get("channels") or {})
                for name, data in (effective.get("groups") or {}).items()}
            spec["group_weights"] = {
                name: float(data.get("group_weight", 1.0) or 0.0)
                for name, data in (effective.get("groups") or {}).items()}
            nuc = effective.get("nucleus") or {}
            spec["nucleus"] = (str(nuc.get("channel", "") or ""),
                               float(nuc.get("weight", 0.0) or 0.0))
        self._display.publish_render_spec(spec)

    # ── the global entries, from the Block01 chrome ───────────────────
    def _register_block01_contexts(self):
        """Register every step as a render context for the one Tissue Preview.

        Step1 draws its overlay or its fusion. Step2 and Step3 consume
        geometry they did not produce and navigate in a picture they do not
        choose, so their context PINS the last frame Step1 published: an
        explicit choice, recorded here and tested, rather than "whatever
        Step0's fields happen to say", which is what reading them would be.
        """
        coordinator = self._display.coordinator
        coordinator.register_context(_CTX_STEP1, self)
        # The model derives `Unsaved` through THIS window's hash algorithm --
        # the fusion config plus the display mapping, canonicalised and
        # digested exactly as old projects are named. It is not a second one.
        self._display.fusion.set_hash_provider(self._fusion_settings_hash)
        self._downstream_contexts = {
            _CTX_STEP2: _SharedSpecTissueContext(self._display, _CTX_STEP2),
            _CTX_STEP3: _SharedSpecTissueContext(self._display, _CTX_STEP3),
        }
        for step_id, context in self._downstream_contexts.items():
            coordinator.register_context(step_id, context)
        # Regions (§13.7): Regions' own ticks, display only, publishing nothing
        coordinator.register_context(
            _CTX_REGIONS, _ScopedTissueContext(self, self._DISPLAY_SCOPES.get(self.REGIONS_STEP, ""),
                                               display_only=True))
        # The canonical colour settled: Step1's rows and its viewer follow it
        # like every other view, without Step0 and Step1 pushing at each other.
        self._display.state.color_changed.connect(
            self._on_shared_channel_color_changed)
        self.config.set_display_state(self._display.state)
        # The dock was handed in at construction (`_build_ui`), so there is
        # nothing to attach here: Step1 has been editing the same rows
        # Step0, Step2 and Step3 do since the panel existed.


    def _on_shared_channel_color_changed(self, channel, _hexc):
        """Block01 settled a colour: Step1's pictures take it.

        One refresh, not two. The panel row and Step0's widgets are mirrors
        updated by their own subscriptions, and the Tissue Preview is asked
        by the shared state itself; what is left for this window is the patch
        viewer.
        """
        if self._restoring_display_state:
            return
        if self._current_step == 1:
            self._schedule_preview_update()

    def _on_step0_geometry_committed(self, payload):
        """Adopt a geometry-only commit published by Step0.

        The payload is what Step0's writer just put on disk, so Step1 follows
        the new authority rather than keeping a second copy of the geometry.
        Bound by manifest path: a commit for a handoff this window is not bound
        to is ignored rather than half-applied.
        """
        payload = dict(payload or {})
        bound = str((self.step0_output or {}).get("step0_manifest_path") or "")
        incoming = str(payload.get("step0_manifest_path") or "")
        if not bound or not incoming:
            return
        if os.path.abspath(bound) != os.path.abspath(incoming):
            return

        rois = [dict(r) for r in (payload.get("rois") or [])]
        # With their ids and names (stable, user ruling 2026-09-24): a bare
        # bbox list would make Step1 number them by position again.
        patches = self._patches_from_records(payload.get("patches") or [])

        self._rois = rois
        old_active = getattr(self, "_active_roi", None)
        enabled = getattr(self, "_enabled_rois", None)
        if enabled is None:
            self._active_roi = rois[0] if rois else None
        else:
            available = enabled()
            self._active_roi = next((r for r in available if old_active and
                                     self._roi_id(r) == self._roi_id(old_active)),
                                    next(iter(available), None))
        self.step0_output["patches"] = list(patches)
        patches = self._workspace_patches(patches)
        self.step0_output["rois"] = list(self._rois)
        self._on_rois_changed(self._rois)
        # `_on_patches` is the single sink: it drops every cache, result and
        # history that belonged to a patch whose identity or bbox moved.
        self._on_patches(patches)
        print(f"[Step1] adopted Step0 geometry commit: patches={len(patches)}")

    def _on_step0_dataset_committed(self, info):
        """A different dataset is now Step0's committed dataset.

        Everything Step1 holds was derived from the PREVIOUS dataset, so it is
        dropped here rather than at the next Save.  Fail-closed: both readiness
        flags go false, so `_go_to_step1` refuses entry until the authoritative
        reader has accepted the new dataset's handoff.

        Idempotent by generation: Step0 only emits this from the tail of its
        commit block, and a repeat for a generation already invalidated here is
        a no-op.  A FAILED load returns before that commit block, so this never
        runs for a switch that did not happen and the previous dataset stays
        current with its readiness untouched.
        """
        info = dict(info or {})
        gen = int(info.get("gen") or 0)
        # Block A7 (U10): another slide -- the old position is no place on it
        # (unless the new slide's first fit has already been recorded).
        new_slide = os.path.realpath(info["ome_path"]) if info.get("ome_path") else ""
        owner = self.__dict__.get("_camera_owner")
        if owner is not None and new_slide and owner.dataset != new_slide:
            owner.reset_for_dataset(new_slide)
            self._camera_load_fit_live = False
        if gen and gen <= self._dataset_gen_seen:
            return
        self._dataset_gen_seen = max(gen, self._dataset_gen_seen)
        # Block A6 G4: a DIFFERENT dataset only (not a same-dataset handoff
        # invalidation, which also discards Step1's state): Step4's
        # extraction is about the old slide -- asked to stop, never waited
        # for; its late answer is dropped by its token.
        step4 = self.__dict__.get("_step4")
        if step4 is not None:
            step4.stop_background_jobs()

        # The snapshot described the previous slide's channels -- and so did
        # the draft, its groups, its provenance and any weight named before
        # Step1 built a group to hold it.
        #
        # BOUND, not discarded. Step0 binds the new slide's display identity
        # in the middle of its reload and announces the commit at the end, so
        # a blanket discard here undid the binding that had just been made and
        # left the model describing no dataset at all. Binding to the slide
        # this signal names is the same protection -- a DIFFERENT slide takes
        # the old project with it -- and it is idempotent for the one that is
        # already bound, so a real switch is one migration rather than two.
        self._applied_settings = None         # settings reuse: they were the previous slide's
        self._steps_entered = set()           # ... and so is what its pages still show
        self._forget_fusion_settings("another dataset was committed")
        self._bind_fusion_dataset(str(info.get("ome_path") or ""),
                                  reason=f"dataset switch committed (gen={gen})")
        self.step0_done = False
        self._step1_context_ready = False
        self.step1_done = False
        self._discard_step1_dataset_state()
        patches_panel = self.__dict__.get("_preseg_patches")
        if patches_panel is not None:
            patches_panel.set_patches([])   # another slide's P1 is another patch: its tick goes too
        self._step0_active_roi_id = None
        self._sync_step0_roi_blocks()
        # Standing on a downstream page whose every field was just cleared is
        # not a locked page, it is an empty one.  Send the user back to the step
        # that owns the new dataset.
        self._return_to_step0(f"dataset switch committed (gen={gen})")
        self._update_next_button()
        print(f"[Step1] dataset switch committed (gen={gen}); Step1 context invalidated")

    def _on_step0_handoff_invalidated(self, payload):
        """The published handoff no longer describes the geometry in memory.

        The user's new ROI/patch stays exactly where they put it — it is
        Step0's staged geometry now — but every Step1 fact derived from the
        OLD geometry (results, caches, the corrected zarr binding, readiness)
        has stopped being true, so it goes.  Bound by manifest path: an
        invalidation for a handoff this window is not bound to is ignored.
        """
        payload = dict(payload or {})
        bound = str((self.step0_output or {}).get("step0_manifest_path") or "")
        incoming = str(payload.get("step0_manifest_path") or "")
        if not bound or not incoming:
            return
        if os.path.abspath(bound) != os.path.abspath(incoming):
            return

        reason = str(payload.get("reason") or "")
        message = str(payload.get("message") or
                      "The Step0 handoff is no longer valid; run Step0 Save.")
        page = self.__dict__.get("_step0")
        incoming_gen = payload.get("dataset_gen")
        current_gen = getattr(page, "_dataset_gen", None)
        if (incoming_gen is not None and current_gen is not None
                and int(incoming_gen) != int(current_gen)):
            return
        incoming_roi_id = str(payload.get("roi_id") or "")
        current_roi_id = str((self.step0_output or {}).get("roi_id") or "")
        if incoming_roi_id and current_roi_id and incoming_roi_id != current_roi_id:
            return
        incoming_roi_dir = str(payload.get("roi_dir") or "")
        current_roi_dir = str((self.step0_output or {}).get("roi_dir") or "")
        if (incoming_roi_dir and current_roi_dir
                and os.path.abspath(incoming_roi_dir)
                != os.path.abspath(current_roi_dir)):
            return
        try:
            incoming_revision = int(payload.get("geometry_revision") or 0)
            current_revision = int(
                (self.step0_output or {}).get("geometry_revision") or 0)
        except (TypeError, ValueError):
            return
        if current_revision and incoming_revision < current_revision:
            return
        # configuration nothing can reproduce.
        self._forget_fusion_settings("the handoff no longer holds")
        self.step0_done = False
        self._step1_context_ready = False
        self.step1_done = False
        # W2g (user report 2026-11-15): the SAME slide -- Regions' viewer
        # stays (paused); the Save's handoff read rebuilds its source. Closed
        # here, every later entry built it anew on screen: the flash.
        disabled, slide = set(self._disabled_region_ids), self._roi_slide_id
        active = getattr(self, "_step0_active_roi_id", None)
        self._discard_step1_dataset_state(status_text=message, close_regions_viewer=False)
        self._disabled_region_ids, self._roi_slide_id = disabled, slide
        self._step0_active_roi_id = active
        # Step2, Step3, Step4 and Step1.5 all consume this handoff too, so an
        # invalidation returns to Step0 from any of them, not only from Step1.
        self._return_to_step0(f"handoff invalidated ({reason})")
        self._update_next_button()
        print(f"[Step1] handoff invalidated ({reason}); Step1 locked")

    def _discard_step1_dataset_state(
            self,
            status_text="Dataset changed — Step1 is locked until the new Step0 "
                        "handoff is loaded.",
            close_regions_viewer=True):
        """Drop every Step1 fact that belonged to the previous dataset.

        Deliberately field-by-field rather than a blanket reset: the listed
        fields are exactly those keyed by the old dataset's identity, geometry
        or patch indices.  Step-navigation state, layout and Step0's own state
        are not ours to clear.
        """
        regions_page = self.__dict__.get("_regions")
        if regions_page is not None:
            regions_page.set_context({})
        # a patch chosen in Regions for the OLD workspace's first Step1 entry
        # (§13.10) is that workspace's, not the next one's
        self.__dict__.pop("_rm_patch_after_restore", None)
        # 1. Silence anything that could still write Step1 state.  Stopping the
        #    loaders also DISCONNECTS them, so a thread that refuses to finish
        #    can no longer deliver the old dataset's pixels into the new one.
        self._stop_all_loaders()
        self._preload_debounce.stop()
        # A new dataset's pixels are not the old one's: bump the generation
        # BEFORE anything else, so a frame already being composed can no
        # longer be published however late it arrives.
        self._dataset_gen += 1
        self._reset_frame_clock()
        self._stop_compose_worker("the Step1 context was discarded")
        self._step1_session_timer.stop()
        self._retire_fusion_worker("the Step1 context was discarded")
        self._close_preseg_job()
        self._close_montage_supply()
        self._preseg_run = None
        self._preseg_records = {}
        self._preseg_selected = None
        self._last_save = None             # block U1: it was this slide's Save
        results = self.__dict__.get("_preseg_results")
        if results is not None:
            results.clear()
        self._montage_outlined = {}
        montage = self.__dict__.get("_preseg_montage")
        if montage is not None:
            montage.clear_outlines()
            montage.set_patches([])

        # 2. Data-source bindings.
        self.loader = None
        self.step0_output = {}
        self.step1_output = None
        self._corrected_zarr_path = ""
        self._corrected_zarr_mode = ""
        self._corrected_decisions = {}
        self._fused_zarr_path = None

        # 3. Geometry (authoritative copy lives in the new dataset's manifest).
        self._rois = []
        self._active_roi = None
        self._disabled_region_ids = set()
        self._roi_slide_id = ""
        self._refresh_roi_strip()
        self._all_patches = []
        self._pending_plan_ticks = None

        # 4. Everything keyed by a patch index.
        self._patch_channel_cache.clear()
        self._overlay_display_cache.clear()
        self._signal_cache.clear()
        self._patch_load_ready.clear()
        self._patch_seg_results.clear()
        self._preserve_view_after_patch_load.clear()
        self._pending_channel_demand.clear()
        self._loader_channels.clear()
        self._failed_channels.clear()
        self._preview_patch_idx = -1
        self._selected_step1_patch_idx = -1
        self._step1_preview_mode = STEP1_PREVIEW_OVERLAY

        # 5. Everything keyed by a patch name / by the old dataset's results.
        self._seg_preview_history = {}
        self._active_preview_patch = ""
        self._active_segmentation_method = ""
        self._p2_params = None
        self._p1_diam = None
        self._params_source = None

        # 6. On-screen remains of the old dataset.
        self._rebuild_patch_buttons([])
        self.prev_img.clear()
        self.result_grid.setup_grid(0, [], "")
        self._check_save_unlock()
        self._fusion_bar_widget.setVisible(False)
        self.patch_cache_status.setText(" ")
        self.roi_status.setText("No ROI loaded")
        self.prev_status.setText(status_text)

        # 7. Downstream pages, through their public entry points only.
        # Step3's viewer draws the old dataset: closed, reopened on entry;
        # so does Regions' (its document is the old slide's too).
        self._close_step3_viewer()
        if close_regions_viewer and self.__dict__.get("_regions_view") is not None:
            self._regions_view.close()
        if self.__dict__.get("_step2_viewer") is not None:
            self._step2_viewer.reset()             # the old dataset's picture goes; reopened on entry
        # §10: the held Step1 core items and any computation under way are the old dataset's
        self._step1_cores_held = None
        self._step1_cores_seq = int(self.__dict__.get("_step1_cores_seq", 0)) + 1
        if hasattr(self, "_step2"):
            self._step2.set_rois([])
            if hasattr(self._step2, "set_roi_context"):
                self._step2.set_roi_context(roi_id="", roi_dir="", step2_dir="")

    def _on_step0_complete(self, payload):
        global OME_TIFF_FILE, OUTPUT_DIR
        # The payload carries only a loader hint and the path to the committed
        # manifest.  _load_step0_roi_result is the single authoritative reader.
        incoming = dict(payload or {})
        previous_roi = str((self.step0_output or {}).get("roi_dir") or "")
        incoming_roi = str(incoming.get("roi_dir") or "")
        if previous_roi and incoming_roi and os.path.realpath(previous_roi) != os.path.realpath(incoming_roi):
            if self.__dict__.get("_regions") is not None:
                self._regions.set_context({})
            self._step1_cores_held = None
            self._step1_cores_seq = int(self.__dict__.get("_step1_cores_seq", 0)) + 1
        if incoming.get("opened_workspace"):
            self._step0._outside_roi.setChecked(True)
            self._active_roi = None
            self._step0_active_roi_id = None
        self.step0_output = incoming
        self.loader = self.step0_output.get("loader")
        OME_TIFF_FILE = self.step0_output.get("ome_tiff_path", OME_TIFF_FILE)
        OUTPUT_DIR = self.step0_output.get("step1_dir") or self.step0_output.get("output_dir", OUTPUT_DIR)
        self.step0_done = False
        self._step1_context_ready = False

        staged = None if incoming.get("opened_workspace") else (
            self._roi_slide_id, set(self._disabled_region_ids),
            getattr(self, "_step0_active_roi_id", None))
        with perf_trace.span("step1.handoff.accept_after_save"):
            accepted = (self._load_step0_roi_result(auto=True, roi_view_override=staged)
                        if staged and staged[0] else self._load_step0_roi_result(auto=True))
        if (accepted is True and staged and staged[0] == self._roi_slide_id and incoming_roi
                and (not previous_roi or os.path.realpath(previous_roi) != os.path.realpath(incoming_roi))):
            self._save_roi_visibility(incoming_roi)
        if accepted is True:
            # Step0 is considered complete only after a valid handoff was
            # accepted. Step1 readiness is tracked separately below.
            self.step0_done = True
            self._step1_context_ready = True
        else:
            self.step0_done = False
            self._step1_context_ready = False
            if accepted is not None:
                self.prev_status.setText("Step0 saved, but its handoff could not be loaded. Step1 is not ready.")

        self.step1_done = False
        self._step2._out_edit.setText(self.step0_output.get("step2_dir") or OUTPUT_DIR)
        # An opened workspace restores Step1 on entry, once, from its
        # session.json (block RM §6; the DV version entry points are off,
        # §16.4).
        # (still pending after a later Step0 Save: the draft is restored, or
        # kept, only when Step1 is entered -- codex RM-1 review 2)
        self._rm_auto_step1 = bool(accepted in (True, None) and (
            self.step0_output.get("opened_workspace")
            or self.__dict__.get("_rm_auto_step1")))
        if accepted is not True and self.step0_output.get("opened_workspace"):
            self._step0._windows_workspace = None
        if accepted in (True, None) and self.step0_output.get("opened_workspace"):
            self._rm_step2_draft_pending = True
            self._rm_step4_draft_pending = True
        self._applied_follow_workspace(bool(incoming.get("opened_workspace")))
        if accepted is True:
            self._a8_follow_workspace(bool(self.step0_output.get("opened_workspace")))
        # SAVE-ONLY: stay in Step0; the user enters Step1 explicitly.
        self._update_next_button()
        self._log_step1_layout("Step0 complete (save-only, no auto-jump)")

    def _check_correction_results(self, manifest=None):
        from .step0.search_ctrl import correction_product_problem

        if manifest is None:
            manifest = step0_handoff.read_manifest(
                (self.step0_output or {}).get("step0_manifest_path") or "")
        if not manifest:
            return False
        try:
            with open(manifest.get("correction_config_path"), encoding="utf-8") as f:
                config = json.load(f)
            with open(manifest.get("roi_config_path"), encoding="utf-8") as f:
                rois = json.load(f)
            decisions = {str(ch): str(method).strip().lower()
                         for ch, method in (config.get("channel_decisions") or {}).items()
                         if str(method).strip().lower() in {"tophat", "cucim"}}
            decisions.update(manifest.get("corrected_decisions") or {})
        except (OSError, TypeError, ValueError, AttributeError):
            return False
        try:
            root = zarr.open(manifest.get("corrected_zarr_path"), mode="r")
            dict(root.attrs)
        except Exception:
            root = None
        problem = correction_product_problem(root, rois, decisions)
        if problem:
            print(f"[Step0] Correction results incomplete: {problem}")
            self.step0_done = False
            self._step1_context_ready = False
            self._go_to_step0()
            QMessageBox.warning(self, "Correction results",
                                "Correction results are incomplete. Save again in Step0.")
            return None
        return True

    @_perf("restore.load_step0_handoff")
    def _load_step0_roi_result(self, _checked=False, auto=False, roi_view_override=None):
        global OME_TIFF_FILE, OUTPUT_DIR
        print("[Step1] loading Step0 ROI result")

        def _schema(value, default=1):
            try:
                return int(value if value is not None else default)
            except (TypeError, ValueError):
                return None

        def _path(value, base=None):
            """Resolve a declared path without turning an empty value into cwd."""
            if value is None:
                return ""
            try:
                value = os.fspath(value).strip()
            except (TypeError, ValueError):
                return ""
            if not value:
                return ""
            if base and not os.path.isabs(value):
                value = os.path.join(base, value)
            return os.path.abspath(value)

        # A restart/manual v2 restore may provide only the exact manifest
        # path.  Let this authoritative reader create the loader from that
        # manifest; broad directory bootstrap is only a legacy fallback.
        has_explicit_manifest = bool(self.step0_output.get("step0_manifest_path"))
        if self.loader is None and not has_explicit_manifest:
            if not self._bootstrap_step1_context_from_disk(auto=auto):
                if not auto:
                    QMessageBox.warning(
                        self,
                        "Step1",
                        "Load Step0 first, or select a Step0 output directory "
                        "that contains correction_config.json / roi_config.json / corrected_channels.zarr.",
                    )
                return False

        out_dir = self.step0_output.get("step0_dir") or self.step0_output.get("output_dir") or OUTPUT_DIR
        # The payload is only a hint. Once the manifest is read, its schema
        # controls all path and artifact decisions, including restart/manual
        # loads where the payload was reconstructed from disk.
        declared_manifest = self.step0_output.get("step0_manifest_path")
        ctx = resolve_roi_context(out_dir, OUTPUT_DIR)
        step0_dir = (ctx or {}).get("step_dirs", {}).get("step0", out_dir)
        step1_dir = (ctx or {}).get("step_dirs", {}).get("step1", out_dir)
        step2_dir = (ctx or {}).get("step_dirs", {}).get("step2", out_dir)
        # New handoffs name the exact manifest. Never re-resolve through the
        # active-ROI index, which could point at a sibling ROI.
        manifest_path = _path(declared_manifest) or _path(
            (ctx or {}).get("step0_manifest_path")) or _path(
                os.path.join(step0_dir, "step0_roi_result.json"))
        manifest = {}
        manifest_exists = os.path.isfile(manifest_path)
        if not manifest_exists:
            print(f"[Step1] authoritative handoff manifest missing: {manifest_path}")
            return False
        if manifest_exists:
            try:
                with open(manifest_path, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
                if not isinstance(manifest, dict):
                    raise ValueError("manifest root must be an object")
                # Schema-v2 manifest paths are authoritative; do not let an
                # active-ROI resolver redirect this load to a sibling session.
                # Block RM (§2.5): the records are project-relative.
                manifest = step0_handoff.resolve_manifest(manifest, manifest_path)
                manifest_base = os.path.dirname(manifest_path)
                step0_dir = _path(manifest.get("step0_dir") or manifest.get("output_dir"), manifest_base) or step0_dir
                ws_dirs = (roi_project.step_dirs(_path(manifest["roi_dir"], manifest_base))
                           if manifest.get("roi_dir") else {})
                step1_dir = _path(manifest.get("step1_dir"), manifest_base) or (
                    ws_dirs.get("step1") or step1_dir)
                step2_dir = _path(manifest.get("step2_dir"), manifest_base) or (
                    ws_dirs.get("step2") or step2_dir)
                out_dir = step0_dir
            except Exception as e:
                print(f"[Step1] failed to load step0_roi_result.json: {e}")
                return False
        # Block RM-3 (§11): only a schema-2 handoff is read.
        handoff_schema = _schema(manifest.get("handoff_schema_version", 1))
        if handoff_schema is None or handoff_schema < 2:
            print("[Step1] the Step0 handoff is not schema 2 (an earlier version's)")
            return False
        print(f"[Step1] manifest found={bool(manifest)}")
        identity = manifest.get("source_identity")
        if not isinstance(identity, dict):
            print("[Step1] authoritative handoff has no source identity")
            return False
        manifest_base = os.path.dirname(manifest_path)
        raw_identity_path = _path(identity.get("dataset_path"), manifest_base)
        raw_manifest_path = _path(manifest.get("raw_ome_path"), manifest_base)
        if not raw_identity_path or not raw_manifest_path or raw_identity_path != raw_manifest_path:
            print("[Step1] authoritative handoff source paths disagree")
            return False
        if not identity.get("dataset_fingerprint") or not os.path.exists(raw_identity_path):
            print("[Step1] authoritative handoff source is missing")
            return False
        try:
            st = os.stat(raw_identity_path)
            actual_fp = f"{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            return False
        if actual_fp != str(identity.get("dataset_fingerprint", "")):
            print("[Step1] authoritative handoff source identity mismatch")
            return False
        print("[Step1] loading ROI context")
        print(f"[Step1] roi_id={manifest.get('roi_id') or (ctx or {}).get('roi_id', '')}")
        print(f"[Step1] step0_result={manifest_path}")

        manifest_base = os.path.dirname(manifest_path)
        raw_ome = _path(manifest.get("raw_ome_path"), manifest_base)
        # A v2 handoff cannot silently reuse a loader from another dataset.
        if not raw_ome:
            print("[Step1] authoritative handoff has no raw OME path")
            return False
        raw_ome = os.path.abspath(raw_ome)
        if not os.path.exists(raw_ome):
            print(f"[Step1] authoritative raw OME is missing: {raw_ome}")
            return False
        if raw_ome and os.path.exists(raw_ome) and (
            self.loader is None or _path(getattr(self.loader, "filepath", "")) != raw_ome
        ):
            try:
                OME_TIFF_FILE = raw_ome
                OUTPUT_DIR = step1_dir or out_dir
                self.loader = OMETIFFLoader(raw_ome)
                self.step0_output["loader"] = self.loader
                self.step0_output["ome_tiff_path"] = raw_ome
            except Exception:
                print(f"[Step1] failed to load raw OME from manifest:\n{traceback.format_exc()}")
                return False
        if self.loader is None:
            print("[Step1] authoritative handoff has no usable loader")
            return False
        print(f"[Step1] loader initialized={self.loader is not None}")
        if self.loader is not None:
            try:
                print(f"[Step1] loader channels count={len(self.loader.channel_names())}")
            except Exception as e:
                print(f"[Step1] loader channel parse failed: {e}")
                return False

        corr_path = _path(manifest.get("corrected_zarr_path"), manifest_base)
        cfg_path = _path(manifest.get("correction_config_path"), manifest_base)
        roi_path = _path(manifest.get("roi_config_path"), manifest_base)
        patch_path = _path(manifest.get("patch_config_path"), manifest_base)
        required_paths = (cfg_path, roi_path, patch_path)
        if any(not path or not os.path.exists(path) for path in required_paths):
            print("[Step1] authoritative handoff artifact is missing")
            return False
        correction_check = self._check_correction_results(manifest)
        if correction_check is not True:
            return correction_check
        # Remap is optional, but when the manifest declares one both its
        # path and semantic hash are authoritative.  Never substitute a
        # Step0 widget/legacy Step1.5 path when this check fails.
        remap_path = _path(manifest.get("channel_remap_config_path"), manifest_base)
        remap_hash = str(manifest.get("channel_remap_config_hash") or "")
        if not remap_path and not remap_hash:
            print("[Step1] authoritative remap declaration is incomplete")
            return False
        if remap_path:
            if not os.path.isfile(remap_path):
                if remap_hash:
                    print("[Step1] authoritative remap config is missing")
                    return False
            else:
                try:
                    from ..utils.channel_remap_config import (
                        load_channel_remap_config, channel_remap_config_hash,
                    )
                    remap_cfg = load_channel_remap_config(remap_path)
                    if not remap_hash or channel_remap_config_hash(remap_cfg) != remap_hash:
                        print("[Step1] authoritative remap config hash mismatch")
                        return False
                except Exception as e:
                    print(f"[Step1] authoritative remap config failed: {e}")
                    return False
        elif remap_hash:
            print("[Step1] authoritative remap hash has no path")
            return False
        print(f"[Step1] raw_ome={getattr(self.loader, 'filepath', raw_ome or '')}")
        print(f"[Step1] corrected_zarr={corr_path}")

        correction_config = None
        if os.path.exists(cfg_path):
            try:
                with open(cfg_path, "r", encoding="utf-8") as f:
                    correction_config = json.load(f)
                if not isinstance(correction_config, dict):
                    raise ValueError("correction config root must be an object")
            except Exception as e:
                print(f"[Step1] failed to load correction_config.json: {e}")
                return False

        rois = []
        if os.path.exists(roi_path):
            try:
                with open(roi_path, "r", encoding="utf-8") as f:
                    rois = json.load(f)
                if not isinstance(rois, list):
                    raise ValueError("ROI config root must be an array")
            except Exception as e:
                print(f"[Step1] failed to load roi_config.json: {e}")
                return False

        corrected_mode = ""
        if corr_path and os.path.exists(corr_path):
            try:
                root = zarr.open(corr_path, mode="r")
                corrected_mode = str(root.attrs.get("mode", "")).strip().lower()
                if corrected_mode == "roi_only" and not rois:
                    rois = []
                    for group_name in root.group_keys():
                        group = root[group_name]
                        rois.append({
                            "name": group.attrs.get("roi_name", group_name),
                            "bbox_fullres": list(group.attrs.get("bbox_fullres", [])),
                            "polygon_fullres": group.attrs.get("polygon_fullres"),
                            "patch_indices": [],
                        })
            except Exception as e:
                print(f"[Step1] failed to inspect corrected zarr: {e}")
                if corrected_mode == "roi_only":
                    rois = []
                corr_path, corrected_mode = "", ""
        self._corrected_zarr_path = corr_path if corr_path and os.path.exists(corr_path) else ""
        self._corrected_zarr_mode = corrected_mode
        print(f"[Step1] corrected_zarr_mode={corrected_mode or 'none'}")

        decisions = {}
        if correction_config:
            decisions = {
                str(ch): str(method).strip().lower()
                for ch, method in (correction_config.get("channel_decisions") or {}).items()
                if str(method).strip().lower() in {"tophat", "cucim"}
            }
        decisions.update(manifest.get("corrected_decisions") or {})
        self._corrected_decisions = decisions
        try:
            self.loader.set_correction_config(correction_config)
            self.loader.set_corrected_zarr_store(self._corrected_zarr_path, decisions)
        except Exception as e:
            print(f"[Step1] loader correction handoff failed: {e}")
            return False

        previous_active = self._active_roi
        previous_slide_id = getattr(self, "_roi_slide_id", "")   # first load: none yet
        previous_workspace = (self.step0_output or {}).get("roi_dir") or ""
        self._rois = list(rois or [])
        self._active_roi = self._rois[0] if self._rois else None
        if corrected_mode == "roi_only" and not self._active_roi:
            msg = "No ROI found for ROI-only corrected zarr."
            print(f"[Step1] {msg}")
            if not auto:
                QMessageBox.warning(self, "Step1", msg)
            return False

        patches = []
        if os.path.exists(patch_path):
            try:
                with open(patch_path, "r", encoding="utf-8") as f:
                    patch_cfg = json.load(f)
                if not isinstance(patch_cfg, list):
                    raise ValueError("patch config root must be an array")
                patches = self._patches_from_records(patch_cfg)
            except Exception as e:
                print(f"[Step1] failed to load patch_config.json: {e}")
                return False
        print(f"[Step1] rois={len(rois or [])}")
        print(f"[Step1] patches={len(patches or [])}")
        workspace_patches = list(patches)
        if self._active_roi:
            patches = self._workspace_patches(patches)
            print(f"[Step1] active_roi={self._active_roi.get('name', 'ROI_1')}")
            print(f"[Step1] roi_bbox={self._active_roi.get('bbox_fullres')}")
            print(f"[Step1] n_patches={len(patches)}")
            if self._corrected_zarr_path:
                print(
                    "[Step1] loading channels from "
                    f"corrected_channels.zarr/{self._active_roi.get('name', 'ROI_1')}"
                )
        elif not auto:
            print("[Step1] No ROI found. Load full WSI mode.")

        if self.loader is not None:
            try:
                channels = self.loader.channel_names()
            except Exception as e:
                print(f"[Step1] loader channel list failed: {e}")
                return False
                channels = []
            nucleus_channel = self._choose_step1_nucleus_channel(
                channels,
                manifest=manifest,
                correction_config=correction_config,
            )
            panel_groups = manifest.get("panel_groups") or {}
            source = "step0_panel"
            if not panel_groups:
                panel_groups = {
                    "markers": {
                        ch: 0.0
                        for ch in channels
                        if ch != nucleus_channel
                    }
                }
                source = "default_all_channels"
            # WHICH SLIDE THIS HANDOFF IS FOR, before anything is written.
            # A republished handoff for the SAME slide -- the user went back
            # to Step0, moved an ROI and saved -- is not a new project: its
            # groups, its per-group weights, its provenance and which
            # channels take part are still true, and `load_panel` below
            # initialises all of them to a fresh dataset's defaults.
            #
            # `bind_dataset` switches the identity; it does NOT answer this
            # question. Step0 binds the display in the middle of its load and
            # the science follows that bind, so by the time this reader runs
            # the identity has usually stopped moving -- and the slide has
            # still never had a handoff. The LIFECYCLE answers it: a draft
            # that is bound but not yet initialised needs this slide's groups
            # built, whatever the bind returned.
            fusion = self._display.fusion
            fusion.bind_dataset(
                self._source_identity(
                    getattr(self.loader, "filepath", "")
                    or self.step0_output.get("ome_tiff_path", "")),
                reason="Step0 handoff loaded")
            nucleus_before = fusion.nucleus()
            if not fusion.is_initialized():
                # FIRST handoff for this slide: build its groups, its nucleus
                # and its participation defaults. Any weight already named
                # for THIS slide -- in Step0, before Step1 existed -- is
                # adopted by the groups being built, `0.0` included.
                self.config.set_channels(channels)
                self.config.load_panel(panel_groups, nucleus_channel)
                self.config.set_nucleus(nucleus_channel, 1.0)
            else:
                # Same slide, read again: the channel universe is re-read (a
                # channel that is gone takes its answers with it, announced
                # like any other scientific change) and the project stands.
                self.config.set_channels(channels)
                if nucleus_before[0] != nucleus_channel:
                    # The handoff names ANOTHER nucleus: a real scientific
                    # change, and the new one starts at the same default a
                    # first initialisation gives it.
                    self.config.set_nucleus(nucleus_channel, 1.0)
                    print(f"[Step1] handoff changed the nucleus channel to "
                          f"{nucleus_channel}")
                else:
                    # ...and its WEIGHT is the project's, not this reader's:
                    # writing 1.0 back on every republish overwrote a 0.6 a
                    # session or an API had set.
                    print("[Step1] handoff republished for the same dataset; "
                          "the fusion draft was kept")
            # `zero_marker_weights()` is NOT called here any more, and that
            # is the whole of this fix. It is the Reset weights BUTTON --
            # a user saying "zero" -- and since the weights each marker has
            # been given are now remembered apart from the numbers, saying it
            # on every load marked every marker as already answered, so the
            # first tick of each kept 0 and the channel stayed invisible.
            # It was also redundant: `load_panel` above builds the new
            # dataset's markers at 0 in the rows AND in the groups (it enters
            # each channel at 0.0 whatever the handoff's panel_groups say),
            # unticked, and with no weight history. There is nothing left for
            # a reset to do except claim the zeros belong to somebody.
            print(f"[Step1] nucleus_channel={nucleus_channel}")
            print(f"[Step1] panel_groups source={source}")
            print(f"[Step1] config panel initialized={bool(self.config.get_groups())}")
        self._rm_check_settings_binding()

        self._stop_all_loaders()
        self._patch_channel_cache.clear()
        self._overlay_display_cache.clear()
        self._signal_cache.clear()
        self._patch_load_ready.clear()
        self._preview_patch_idx = -1
        roi_id = manifest.get("roi_id") or (ctx or {}).get("roi_id", "")
        # A v2 manifest's step directories are authoritative even when an
        # older writer omitted roi_dir.  The resolver may synthesize a
        # project/ROI location in that case, which must not redirect the
        # handoff away from the manifest's own step0 directory.
        roi_dir = manifest.get("roi_dir") or ""
        if not roi_dir:
            settings_dir = os.path.dirname(os.path.abspath(step0_dir))
            if (os.path.basename(os.path.abspath(step0_dir)) == "step0"
                    and os.path.basename(settings_dir) == run_store.SETTINGS_DIR):
                roi_dir = os.path.dirname(settings_dir)
        if not roi_dir:
            roi_dir = (ctx or {}).get("roi_dir", "")
        project_dir = manifest.get("project_output_dir") or (ctx or {}).get("project_dir", "")
        from ..utils import workspace_session
        self._roi_slide_id = ((ctx or {}).get("slide_id") or
                              workspace_session.slide_id_of(raw_ome) or "")
        self._disabled_region_ids = set()
        if self._roi_slide_id and roi_dir:
            saved = run_store.load_session(roi_dir).get("roi_view") or {}
            if isinstance(saved, dict):
                self._disabled_region_ids = set(saved.get("hidden_region_ids", saved.get("disabled_region_ids")) or [])
        if roi_view_override and roi_view_override[0] == self._roi_slide_id:
            self._disabled_region_ids = set(roi_view_override[1])
        self._disabled_region_ids.intersection_update(self._roi_id(r) for r in self._rois)
        available = self._enabled_rois()
        self._active_roi = next(iter(available), None)
        if (roi_view_override and roi_view_override[0] == self._roi_slide_id
                and not any((r.get("type") or r.get("analysis_region_type")) == "full_wsi" for r in available)):
            active_id = roi_view_override[2]
            self._active_roi = next((r for r in available if self._roi_id(r) == active_id), None)
            if active_id is not None and self._active_roi is None:
                self._active_roi = next(iter(available), None)
        elif (previous_active and previous_slide_id == self._roi_slide_id
                and previous_workspace and os.path.abspath(previous_workspace) == os.path.abspath(roi_dir)):
            previous_id = self._roi_id(previous_active)
            self._active_roi = next((r for r in available if self._roi_id(r) == previous_id), self._active_roi)
        patches = self._workspace_patches(workspace_patches)
        self._on_rois_changed(self._rois)
        self._on_patches(patches)
        self._all_patches = list(patches or [])
        self._show_active_roi_preview()
        # Block RM (§2.5): the manifest's records are project-relative and
        # were resolved against the project the manifest file lives in, so
        # every folder below is this workspace's own.
        if step1_dir:
            os.makedirs(step1_dir, exist_ok=True)
            OUTPUT_DIR = step1_dir
        gui_work_dir = step1_dir or out_dir
        self._set_gui_work_dir(gui_work_dir)
        if hasattr(self._step2, "set_roi_context"):
            self._step2.set_roi_context(roi_id=roi_id, roi_dir=roi_dir, step2_dir=step2_dir)
        # The geometry baseline this manifest publishes. Step0's counter is
        # per PAGE and starts at zero, so a page that comes up on an existing
        # project would otherwise number its first patch edit over a file this
        # manifest is pointing at. (The writer takes the baseline from disk
        # too; this keeps the page's own number honest from the moment it is
        # bound to a handoff.)
        adopt = getattr(self.__dict__.get("_step0"),
                        "adopt_published_geometry_revision", None)
        if adopt is not None:
            adopt(manifest)
        self.step0_output.update({
            "output_dir": gui_work_dir,
            "project_output_dir": project_dir,
            "roi_id": roi_id,
            "roi_dir": roi_dir,
            "step0_dir": step0_dir,
            "step1_dir": step1_dir,
            "step2_dir": step2_dir,
            "step0_manifest_path": manifest_path,
            "correction_config_path": cfg_path,
            "roi_config_path": roi_path,
            "patch_config_path": patch_path,
            "corrected_zarr_path": corr_path,
            "channel_remap_config_path": _path(
                manifest.get("channel_remap_config_path", self.step0_output.get("channel_remap_config_path", "")),
                manifest_base),
            "channel_remap_config_hash": manifest.get("channel_remap_config_hash", self.step0_output.get("channel_remap_config_hash", "")),
            "source_identity": manifest.get("source_identity", self.step0_output.get("source_identity")),
            "handoff_schema_version": manifest.get("handoff_schema_version", handoff_schema),
            "geometry_revision": int(manifest.get("geometry_revision") or 0),
            "panel_groups": manifest.get("panel_groups") or {},
            "panel_nucleus": manifest.get("panel_nucleus", self.step0_output.get("panel_nucleus")),
            "rois": self._rois,
            "patches": workspace_patches,
        })
        if self.__dict__.get("_patch_strip") is not None:
            self._rebuild_patch_buttons(self._all_patches)
        print("[Step1] preloading patches...")
        if not auto:
            self.prev_status.setText("Step0 ROI result loaded.")
        self._log_step1_layout("after loading ROI sizes")
        self._schedule_step1_session_save()
        # Manual Load Step0 uses this same reader as the signal path.  Only a
        # complete successful read establishes Step0/Step1 readiness.
        self.step0_done = True
        self._step1_context_ready = True
        # THE WHOLE-SLIDE VIEWER follows the handoff it draws from: another
        # ROI, a regenerated corrected product or a republished manifest is
        # another source identity, and frames composed from the old one are a
        # picture of something else.
        whole_slide_before = self._step1_whole_slide_active()
        with perf_trace.span("step1.handoff.sync_viewer"):
            if self._rois and self._active_roi is None:
                mount = self.__dict__.get("_step1_mount")
                if mount is not None:
                    mount.pause_requests()
                    mount.host.hide()
                    if mount.host.stack is not None:
                        mount.sync_source("handoff")     # paused: rebuilt once an ROI is shown
            else:
                self._step1_sync_whole_slide_source("handoff")
        # A FAILED rebind put the patch view back after `_on_patches` skipped
        # its preload (the whole-slide viewer was showing then): the selected
        # patch is asked at once, or the view stays empty until a click. In
        # every other case the existing paths already ask.
        if whole_slide_before and not self._step1_whole_slide_active():
            self._ensure_channels_cached(self._preview_patch_idx)
        self._arm_step1_ahead("handoff")
        self._bind_accepted_windows_workspace()
        self._step0_active_roi_id = self._roi_id(self._active_roi) if self._active_roi else None
        self._sync_step0_roi_blocks()
        return True

    def _bind_accepted_windows_workspace(self):
        page = self.__dict__.get("_step0")
        if page is None:
            return
        ws = self.step0_output.get("roi_dir")
        corrected = self.step0_output.get("corrected_zarr_path")
        project = run_store.project_dir_of(ws) if ws else None
        run = run_store.rel(project, os.path.dirname(corrected)) if project and corrected else None
        remerge_draft = page._remerge_draft_on_accept
        if self.step0_output.get("opened_workspace") and remerge_draft is not None:
            current = page._records(display_identity.SHARED_TABLE)
            edits = {ch: dict(params) for ch, params in current["params"].items()}
            adjusted = set(current["user_adjusted"])
            page._restore_workspace_windows(ws, remerge_draft)
            page._records(display_identity.SHARED_TABLE)["user_adjusted"].difference_update(edits)
            page._install_windows(display_identity.SHARED_TABLE, edits,
                                  user=adjusted, replace=False)
            page._restore_editor_windows(seed_missing=page.intensity_roi_key() is not None)
        page._remerge_draft_on_accept = None
        page._windows_workspace = (ws, run) if ws and run else None
        if self.step0_output.get("opened_workspace"):
            page._apply_workspace_intensity()
            self._adopt_committed_windows_at_reopen()
            page.rm_save_shared_windows(migration_only=remerge_draft is None)
        page._refresh_all_channel_states()

    @staticmethod
    def _choose_step1_nucleus_channel(channels, manifest=None, correction_config=None):
        channels = list(channels or [])
        manifest = manifest or {}
        correction_config = correction_config or {}
        for candidate in (
            manifest.get("nucleus_channel"),
            correction_config.get("nucleus_channel"),
        ):
            if candidate and candidate in channels:
                return candidate
        for candidate in channels:
            if candidate == "DAPI":
                return candidate
        for candidate in channels:
            if "dapi" in candidate.lower():
                return candidate
        for candidate in channels:
            if "nuc" in candidate.lower():
                return candidate
        return channels[0] if channels else ""

    def _bootstrap_step1_context_from_disk(self, auto=False):
        """Create the minimum Step1 context from Step0 files on disk.

        This supports GUI restart → Step1 → Load Step0 ROI Result without an
        in-memory Step0 payload.  It does not invent patches; patch_config.json
        must exist if the user wants previous patches restored.
        """
        global OME_TIFF_FILE, OUTPUT_DIR

        out_candidates = []
        for p in (
            self._out_path_edit.text().strip() if hasattr(self, "_out_path_edit") else "",
            OUTPUT_DIR,
            os.path.join(os.getcwd(), "outcome"),
            "/sda1/Fusion/analysis_pipline/outcome",
        ):
            if p and p not in out_candidates:
                out_candidates.append(p)

        out_dir = ""
        if auto:
            for p in out_candidates:
                ctx = resolve_roi_context(p, p)
                step0_dir = (ctx or {}).get("step_dirs", {}).get("step0", p)
                if (
                    os.path.exists(os.path.join(step0_dir, "step0_roi_result.json"))
                    or os.path.exists(os.path.join(step0_dir, "corrected_channels.zarr"))
                    or os.path.exists(os.path.join(step0_dir, "roi_config.json"))
                ):
                    out_dir = step0_dir
                    break
                if os.path.exists(os.path.join(p, "corrected_channels.zarr")) or os.path.exists(os.path.join(p, "roi_config.json")):
                    out_dir = p
                    break
        else:
            out_dir = QtWidgets.QFileDialog.getExistingDirectory(
                self,
                "Select Step0 output directory",
                OUTPUT_DIR if os.path.isdir(OUTPUT_DIR) else os.getcwd(),
            )
        if not out_dir:
            return False

        ctx = resolve_roi_context(out_dir, OUTPUT_DIR)
        step0_dir = (ctx or {}).get("step_dirs", {}).get("step0", out_dir)
        step1_dir = (ctx or {}).get("step_dirs", {}).get("step1", out_dir)
        step2_dir = (ctx or {}).get("step_dirs", {}).get("step2", out_dir)
        manifest = {}
        manifest_path = (ctx or {}).get("step0_manifest_path") or os.path.join(step0_dir, "step0_roi_result.json")
        manifest_exists = os.path.exists(manifest_path)
        if manifest_exists:
            try:
                manifest = step0_handoff.read_manifest(manifest_path) or {}
                ws_dirs = (roi_project.step_dirs(manifest["roi_dir"])
                           if manifest.get("roi_dir") else {})
                step0_dir = manifest.get("step0_dir") or manifest.get("output_dir") or step0_dir
                step1_dir = manifest.get("step1_dir") or ws_dirs.get("step1") or step1_dir
                step2_dir = manifest.get("step2_dir") or ws_dirs.get("step2") or step2_dir
                # The selected/context-resolved file is the manifest being
                # read.  A self-reported path is metadata, never a redirect
                # into another ROI/session.
                manifest_path = os.path.abspath(manifest_path)
                out_dir = step0_dir
            except Exception as e:
                print(f"[Step1] failed to load step0_roi_result.json during bootstrap: {e}")
                return False

        try:
            manifest_schema = int(manifest.get("handoff_schema_version", 1) or 1)
        except (TypeError, ValueError):
            manifest_schema = 0
        if manifest_schema < 2:
            # Block RM-3 (§11): an earlier version's Step0 output is not read.
            print("[Step1] no schema-2 Step0 handoff to bootstrap from")
            return False
        ome_path = manifest.get("raw_ome_path") or ""
        if not ome_path or not os.path.exists(ome_path):
            print("[Step1] authoritative manifest has no usable raw OME path")
            if not auto:
                QMessageBox.warning(self, "Step1", "Raw OME-TIFF path missing.")
            return False

        try:
            self.loader = OMETIFFLoader(ome_path)
        except Exception:
            print(f"[Step1] failed to create OME loader:\n{traceback.format_exc()}")
            if not auto:
                QMessageBox.warning(self, "Step1", "Failed to load raw OME-TIFF. See terminal.")
            return False

        OUTPUT_DIR = step1_dir or out_dir
        OME_TIFF_FILE = ome_path
        gui_work_dir = step1_dir or out_dir
        self._set_gui_work_dir(gui_work_dir)
        self.step0_output = {
            "output_dir": gui_work_dir,
            "project_output_dir": manifest.get("project_output_dir") or (ctx or {}).get("project_dir", ""),
            "roi_id": manifest.get("roi_id") or (ctx or {}).get("roi_id", ""),
            "roi_dir": manifest.get("roi_dir") or (ctx or {}).get("roi_dir", ""),
            "step0_dir": step0_dir,
            "step1_dir": step1_dir,
            "step2_dir": step2_dir,
            "step0_manifest_path": manifest_path if manifest_exists else "",
            "ome_tiff_path": os.path.abspath(ome_path) if ome_path else "",
            "loader": self.loader,
            "corrected_zarr_path": manifest.get("corrected_zarr_path") or os.path.join(step0_dir, "corrected_channels.zarr"),
            "handoff_schema_version": manifest_schema,
            "source_identity": manifest.get("source_identity"),
            "channel_remap_config_path": manifest.get("channel_remap_config_path", ""),
            "channel_remap_config_hash": manifest.get("channel_remap_config_hash", ""),
            "panel_csv_path": manifest.get("panel_csv_path", ""),
            "panel_groups": manifest.get("panel_groups") or {},
            "panel_nucleus": manifest.get("panel_nucleus"),
        }
        # Bootstrap only supplies loader/manifest hints.  Step0 is not done
        # until the authoritative reader accepts every required artifact.
        self.step0_done = False
        self._step1_context_ready = False
        self._step2._out_edit.setText(step2_dir or out_dir)
        print(f"[Step1] bootstrapped from disk output_dir={step0_dir}")
        print(f"[Step1] raw_ome={ome_path}")
        if not os.path.exists(os.path.join(step0_dir, "patch_config.json")):
            print("[Step1] patch_config.json not found; previous patches cannot be restored from Step0 output.")
        return True

    def _step1_session_path(self, output_dir=None):
        # Block RM (§6): a workspace keeps its Step1 draft in its own
        # session.json (drafts.step1).
        roi = self._rm_roi_dir()
        if roi:
            return run_store.session_path(roi)
        base = output_dir or (self.step0_output or {}).get("output_dir") or OUTPUT_DIR
        return os.path.join(base, "step1_session.json")

    def _rm_roi_dir(self):
        """The open workspace folder (holding roi_manifest.json), or ""."""
        roi = (self.step0_output or {}).get("roi_dir") or ""
        return roi if roi and os.path.isfile(os.path.join(roi, "roi_manifest.json")) else ""

    @staticmethod
    def _rm_read_step1_draft(path):
        """(Step1 session dict or None, why not) from `path`.

        A workspace ``session.json`` (block RM §6) gives its ``drafts.step1``
        with the project-relative paths resolved -- only when the draft was
        edited against the correct run being edited now; another draft is
        neither restored nor removed. A ``step1_session.json`` file is
        returned as it is."""
        with open(path, "r", encoding="utf-8") as f:
            sess = json.load(f)
        if not isinstance(sess, dict) or os.path.basename(path) != run_store.SESSION:
            return sess, ""
        step1 = (sess.get("drafts") or {}).get("step1")
        if not isinstance(step1, dict):
            return None, "the workspace has no Step1 draft"
        if step1.get("edited_against") != sess.get("editing"):
            return None, ("its Step1 draft was edited against another Step0 result "
                          f"({step1.get('edited_against')}); it is kept, not restored")
        return run_store.from_records(step1, run_store.project_dir_of(path)), ""

    def _find_step1_session(self):
        """Find only the session belonging to the current Step0 handoff.

        Automatic restore must never choose a sibling ROI merely because its
        session is newer.  Explicit ``path=`` loads remain the user's manual
        Browse escape hatch.
        """
        handoff = self.step0_output or {}
        step1_dir = handoff.get("step1_dir")
        if not step1_dir:
            return ""
        candidate = self._step1_session_path(step1_dir)
        if not os.path.exists(candidate):
            return ""
        try:
            sess, why = self._rm_read_step1_draft(candidate)
        except (OSError, ValueError, TypeError):
            return ""
        if why:
            print(f"[Step1] session not restored: {why}")
        if not isinstance(sess, dict):
            return ""
        expected_manifest_raw = handoff.get("step0_manifest_path") or ""
        expected_manifest = os.path.abspath(expected_manifest_raw) if expected_manifest_raw else ""
        # A session is restorable only when the current handoff itself
        # is fully bound.  Never treat an absent manifest/identity as a
        # wildcard that can match a sibling session.
        if not expected_manifest or not isinstance(
                handoff.get("source_identity"), dict) or not handoff.get("source_identity"):
            return ""
        actual_manifest_raw = sess.get("step0_manifest_path") or ""
        actual_manifest = os.path.abspath(actual_manifest_raw) if actual_manifest_raw else ""
        if not actual_manifest or actual_manifest != expected_manifest:
            return ""
        expected_identity = handoff.get("source_identity") or {}
        actual_identity = sess.get("source_identity") or {}
        if not isinstance(actual_identity, dict) or not actual_identity:
            return ""
        if actual_identity != expected_identity:
            return ""
        return candidate

    def _step1_session_payload(self):
        if self.loader is None:
            return None
        out_dir = (self.step0_output or {}).get("output_dir") or OUTPUT_DIR
        active_roi = self._active_roi or (self._rois[0] if self._rois else None)
        roi_bbox = active_roi.get("bbox_fullres") if active_roi else None
        patches = []
        for i, patch in enumerate(self._all_patches):
            owner = self._patch_owner(patch)
            patch_roi_bbox = owner.get("bbox_fullres") if owner else (roi_bbox if len(self._rois) == 1 else None)
            ry0, _, rx0, _ = [int(v) for v in patch_roi_bbox] if patch_roi_bbox and len(patch_roi_bbox) == 4 else [0, 0, 0, 0]
            y0, y1, x0, x1 = [int(v) for v in patch]
            item = {
                "id": _patch_id_of(patch),
                "name": self._patch_label(i),
                "bbox_fullres": [y0, y1, x0, x1],
            }
            if patch_roi_bbox and len(patch_roi_bbox) == 4:
                item["bbox_local"] = [y0 - ry0, y1 - ry0, x0 - rx0, x1 - rx0]
            patches.append(item)

        fusion_cfg = self._display.fusion.full_config()
        channel_weights = {}
        for gdata in fusion_cfg.get("groups", {}).values():
            for ch, weight in (gdata.get("channels") or {}).items():
                channel_weights[ch] = float(weight)
        nuc = fusion_cfg.get("nucleus") or {}
        if nuc.get("channel"):
            channel_weights[nuc["channel"]] = float(nuc.get("weight", 0.0))
        # DISPLAY visibility -- what is drawn. Written under both names: the
        # new one says what it is, the old one keeps working for a reader
        # that predates the split. It is no longer the same fact as taking
        # part in the fusion, which is written separately below.
        state = getattr(self._display, "state", None)
        with (state.using_scope(self._DISPLAY_SCOPES.get(1, ""))       # §13: Step1's own ticks,
              if state is not None and hasattr(state, "using_scope")     # even while Regions is up
              else contextlib.nullcontext()):
            visible = set(self.config.visible_channels())
        channel_visibility = {ch: (ch in visible)
                              for ch in (self.config.all_channels or [])}
        fusion_draft = self._display.fusion.draft_snapshot()

        return {
            "version": fusion_domain.SESSION_SCHEMA_VERSION,
            "mode": "roi" if active_roi else "full_wsi",
            "roi_id": (self.step0_output or {}).get("roi_id", ""),
            "roi_dir": (self.step0_output or {}).get("roi_dir", ""),
            "step0_dir": (self.step0_output or {}).get("step0_dir", ""),
            "step1_dir": (self.step0_output or {}).get("step1_dir", out_dir),
            "step2_dir": (self.step0_output or {}).get("step2_dir", ""),
            "active_roi": active_roi.get("name", "ROI_1") if active_roi else "",
            "roi_bbox": roi_bbox,
            "rois": self._rois,
            "patches": patches,
            "selected_patch": self._patch_key(self._preview_patch_idx) if 0 <= self._preview_patch_idx < len(self._all_patches) else "",
            "corrected_zarr_path": self._corrected_zarr_path or os.path.join(out_dir, "corrected_channels.zarr"),
            "corrected_zarr_mode": self._corrected_zarr_mode,
            "fusion_zarr_path": self._fused_zarr_path or (self.step1_output or {}).get("zarr_path", ""),
            "raw_ome_path": getattr(self.loader, "filepath", OME_TIFF_FILE),
            "source_identity": (self.step0_output or {}).get("source_identity"),
            "step0_manifest_path": (self.step0_output or {}).get("step0_manifest_path", ""),
            "handoff_schema_version": (self.step0_output or {}).get("handoff_schema_version", 1),
            "output_dir": out_dir,
            "fusion_config": fusion_cfg,
            "channel_weights": channel_weights,
            "channel_visibility": channel_visibility,
            "display_visibility": channel_visibility,
            # THE SCIENCE, said separately from the screen. The draft carries
            # participation, complete per-group weights, group membership, the
            # nucleus and each weight's provenance -- so a restored project
            # can be visible but not fused, or fused but not visible, and an
            # explicit 0.00 can still be told from a weight nobody ever gave.
            "fusion_draft": fusion_draft,
            # What the last Save fused with (block U1): this used to be
            # fusion_config.json, a separate file nobody read back.
            "last_save": copy.deepcopy(getattr(self, "_last_save", None)),
            "fusion_enabled": sorted(fusion_draft.get("enabled") or []),
            "channel_weight_provenance": dict(fusion_draft.get("provenance")
                                              or {}),
            # The old marker, still written for a reader that predates the
            # provenance field: which weights are answers rather than
            # absences.
            "channel_weight_initialized":
                self.config.weight_initialized_channels(),
            "channel_colors": self.config.channel_colors(),
            "current_channel": self.config.current_channel(),
            "preview_mode": self._step1_preview_mode,
            "tma_cores_step1": self._tma_cores_shown("step1"),
            "tma_cores_step2": self._tma_cores_shown("step2"),
            "tma_cores_step3": self._tma_cores_shown("step3"),
            "exclusions_step1": self._exclusions_shown("step1"),
            "exclusions_step2": self._exclusions_shown("step2"),
            "exclusions_step3": self._exclusions_shown("step3"),
            "p2_params": self._p2_params,
            "segmentation_preview_history": self._seg_preview_history,
            "active_segmentation_method": self._active_segmentation_method,
            "active_preview_patch": self._active_preview_patch,
            "p1_diam": self._p1_diam,
            "params_source": self._params_source,
            # block RM (§6; acceptance 2026-10-03 #6): the pre-segmentation
            # tab -- its methods, ticked patches, the run on screen and the
            # result in use
            "preseg": self._rm_preseg_state(),
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    @staticmethod
    def _json_safe_step1_value(value):
        try:
            return json.loads(json.dumps(value, ensure_ascii=False))
        except Exception:
            if isinstance(value, dict):
                return {str(k): MainWindow._json_safe_step1_value(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [MainWindow._json_safe_step1_value(v) for v in value]
            try:
                return value.item()
            except Exception:
                return str(value)

    def _schedule_step1_session_save(self):
        if self._step1_restore_active:
            return
        if self.loader is None:
            return
        self._step1_session_timer.start(500)

    def _say_step1_autosaved(self, where):
        """Said once per place: Step1 autosaves on every change, and a dozen
        identical "session autosaved" lines in a row told nobody anything."""
        said = self.__dict__.setdefault("_step1_autosave_said", set())
        if where in said:
            return
        said.add(where)
        print("[Step1] session autosaved (later autosaves here are silent)")

    def _save_step1_session(self, failures=None):
        """Never raises (`_on_fusion_done` relies on it): a failure is
        reported and named in `failures` (a list, when given)."""
        if self._step1_restore_active:
            return
        if self.__dict__.get("_rm_auto_step1"):
            # Block RM (§6): an opened workspace's Step1 draft is restored on
            # entering Step1; until then nothing may overwrite it.
            return
        try:
            payload = self._step1_session_payload()
            roi = self._rm_roi_dir()
        except Exception as exc:                            # noqa: BLE001 -- never raises
            error_hook.report(exc, "Step1 session not saved")
            if failures is not None:
                failures.append("the Step1 draft")
            return
        if not payload:
            return
        if roi:
            try:
                sess = run_store.load_session(roi)
                draft = dict(run_store.to_records(payload, run_store.project_dir_of(roi)),
                             edited_against=sess.get("editing"))
                draft.pop("active_roi", None)
                draft.pop("roi_bbox", None)
                old = (sess.get("drafts") or {}).get("step1")
                if isinstance(old, dict) and "saved_at" in old and \
                        {k: v for k, v in old.items() if k != "saved_at"} == \
                        {k: v for k, v in json.loads(json.dumps(draft, default=str)).items() if k != "saved_at"}:
                    draft["saved_at"] = old["saved_at"]      # nothing changed: the file stays as it is
                sess = run_store.put_draft(sess, "step1", draft)
                if run_store.save_session(roi, sess):
                    self._say_step1_autosaved(roi)
            except Exception as exc:                        # noqa: BLE001 -- never raises
                error_hook.report(exc, "Step1 session not saved")
                if failures is not None:
                    failures.append("the Step1 draft")
            return
        try:
            out_dir = payload.get("output_dir") or OUTPUT_DIR
            os.makedirs(out_dir, exist_ok=True)
            path = self._step1_session_path(out_dir)
            # atomic (review fixes §4): an autosave never truncates the session
            write_json_atomic(path, payload)
            self._say_step1_autosaved(path)
        except Exception as exc:                            # noqa: BLE001 -- never raises
            error_hook.report(exc, "Step1 session not saved")
            if failures is not None:
                failures.append("the Step1 draft")

    @_perf("restore.scientific_state")
    def _restore_step1_scientific_state(self, sess, source_path=""):
        """Put back the scientific state of ANY session shape, in one go.

        The four shapes -- legacy flat weights, grouped-without-visibility,
        the current format with one `channel_visibility` tick, and the new
        split schema -- are told apart ONCE, by
        `fusion_domain.classify_session`, and turned into one install spec.
        Nothing here sniffs a field a second time, and nothing observes half
        a restored project: the model installs the whole draft and announces
        it once.

        `source_path` is the AUTHORITY's slide -- the loader the manifest
        reader accepted -- and it is what the restored project is bound to.
        The session's own `raw_ome_path` is not trusted for this: a session
        may not redirect a v2 handoff, and taking the identity from it would
        have left the display bound to the manifest's slide while the science
        claimed another one.

        Returns the display visibility the session implies, for the display
        restore that follows.
        """
        sess = dict(sess or {})
        names = self.loader.channel_names() if self.loader else []
        # The dataset this session was written against. The draft is bound to
        # it in the SAME transaction as the install below, so the restored
        # project belongs to a slide rather than to nothing -- and the formal
        # bind that follows a handoff load finds the same identity and leaves
        # the restored answers alone. The AUTHORITY's path, never the
        # session's own claim about it.
        identity = self._source_identity(
            str(source_path or "")
            or str(getattr(self.loader, "filepath", "") or ""))
        # WHICH PICTURE, before anything asks for one. The preview mode is a
        # display answer this session carries, and every frame requested by
        # the transaction below is composed from the mode that is current
        # when it is composed -- so setting the mode afterwards would put the
        # PREVIOUS mode's picture on the shared Tissue Preview and need a
        # second frame to correct it. Set silently (`reconcile=False`): the
        # one reconcile this restore gets happens when everything is final.
        # An old session's "smooth_pixels" is ignored (backlog 21: no Smooth
        # button; smooth stays as `gpu_memory` started).
        for which in ("step1", "step2", "step3"):    # the TMA core switches; on when absent
            self._set_tma_cores_shown(which, sess.get(f"tma_cores_{which}", True) is not False)
        for which in ("step1", "step2", "step3"):    # the exclusion switches; on when absent
            self._set_exclusions_shown(which, sess.get(f"exclusions_{which}", True) is not False)
        mode = str(sess.get("preview_mode") or "")
        mode_moved = (mode in (STEP1_PREVIEW_OVERLAY, STEP1_PREVIEW_FUSION)
                      and mode != self._step1_preview_mode)
        previous_mode = self._step1_preview_mode
        if mode_moved:
            with perf_trace.span("restore.scientific_state.mode"):
                self.set_preview_mode(mode, force=True, reconcile=False)
        # ...AND IT ROLLS BACK WITH THE REST. The mode is written before the
        # work that can fail -- the channel universe, the migration, the two
        # owners -- and it is not part of either owner's snapshot, so a
        # restore that raised used to leave the window in the failed
        # session's mode while both owners went back. That is the same
        # half-state one layer up. `reconcile=False` on the way back too: a
        # rollback asks for no frame, no redraw and no save, and announces
        # nothing.
        try:
            with perf_trace.span("restore.scientific_state.owners"):
                return self._restore_step1_session_owners(
                    sess, names, identity, mode_moved)
        except Exception:
            if mode_moved:
                self.set_preview_mode(previous_mode, force=True,
                                      reconcile=False)
            raise

    def _restore_step1_session_owners(self, sess, names, identity,
                                      mode_moved):
        """The rest of the restore: the channel universe, the migration and
        the two-owner transaction. Split out so the mode written before it
        has one place to be taken back from."""
        # No pruning: the install below replaces the whole draft, and pruning
        # first would announce an intermediate nobody meant.
        self.config.set_channels(names, prune=False)
        fusion_cfg = (sess.get("fusion_config")
                      or self._fusion_config_from_flat_weights(sess))
        spec, visibility = fusion_domain.migrate_session(
            sess, fusion_config=fusion_cfg, channels=names)
        print(f"[Step1] session shape={fusion_domain.classify_session(sess)} "
              f"enabled={len(spec.get('enabled') or [])} "
              f"visible={sum(1 for v in visibility.values() if v)}")
        # ONE FACT, TWO OWNERS, ONE NOTICE -- and the display fields are
        # part of the fact, not a second step after it. Colours, ticks and
        # the current channel go into the SAME transaction as the science, so
        # no handler woken by the restore can read the restored project
        # against the previous session's visibility or selection.
        #
        # The transaction itself belongs to `Block01DisplayServices`: this
        # window says what the session means, it puts both owners there and
        # announces once. A restore that changes neither owner returns False
        # having announced nothing and burned no binding generation.
        colors = sess.get("channel_colors")
        display_payload = self.config.display_restore_payload(
            colors=colors if isinstance(colors, dict) else None,
            visibility=visibility,
            current_channel=str(sess.get("current_channel") or ""))
        # The panel is a VIEW during a restore: the models are told once,
        # this window refreshes once from the completion notice, and the
        # rows are re-read afterwards. The flag keeps the per-field handlers
        # from treating the restore as a run of user actions.
        self._restoring_display_state = True
        try:
            changed = self._display.restore_session_state(
                identity, spec, display_payload, reason="session restore",
                # A STEP1 SESSION, wherever the user is standing. Restoring
                # it from Step0 must put Step1's ticks and current channel
                # back without touching Step0's.
                scope=self._DISPLAY_SCOPES.get(1, ""))
        finally:
            self._restoring_display_state = False
        if changed:
            self.config.sync_after_restore()
        else:
            print("[Step1] session restore changed nothing; nothing announced")
        # WHETHER ANYTHING MOVED travels with the visibility, because what
        # follows this -- the mode, the Fusion Settings reload, the channel
        # cache and the patch preview -- is part of the same restore and must
        # not run for a session that put nothing back.
        return Step1Restore(visibility=visibility, changed=bool(changed),
                            mode_moved=bool(mode_moved))

    def _apply_step1_fusion_config(self, cfg):
        """Restore the fusion config into the one channel panel.

        Group membership and group weights are restored as they were saved:
        the panel no longer SHOWS groups, but it still carries them, because a
        folded weight would change old projects and everything downstream.
        """
        cfg = dict(cfg or {})
        names = self.loader.channel_names() if self.loader else []
        self.config.set_channels(names)
        self.config.apply_full_config(cfg)

    def _restore_step1_weight_history(self, sess):
        """Put back which weights are answers rather than absences.

        THE COMPATIBILITY PATH, and the only caller left is a display-state
        restore handed a session on its own -- `_restore_step1_scientific_state`
        migrates the provenance with the rest of the draft, and says which
        KIND of answer each weight is rather than only that it is one.

        Presence of the KEY is the test, not its truth: an empty list is a
        session in which nobody had weighted anything yet, and reading that as
        "absent" would let the next first enable overwrite a stored weight.
        """
        sess = dict(sess or {})
        if "channel_weight_initialized" not in sess:
            return
        recorded = sess.get("channel_weight_initialized")
        if isinstance(recorded, (list, tuple, dict)):
            self.config.restore_weight_initialization(recorded)

    #: Keys only a Step1 session carries (block F): `step1_fusion_settings.json`
    #: and `fusion_config.json` have none of them.
    _STEP1_SESSION_KEYS = ("fusion_draft", "channel_visibility", "channel_weights",
                           "patches", "preview_mode", "p2_params")

    def load_weights_from_step1_session(self, path):
        """`Load weights` (block F, user ruling 2026-09-25): a Step1 session
        file only. Its channel part -- weights, participation, ticks, colours,
        the current channel and the mode -- is put back exactly as `Load
        Previous Step1 Session` puts it back, through the same two calls;
        patches, paths and segmentation fields are left alone. Anything else
        is refused and nothing changes. Returns (ok, message)."""
        try:
            sess, why = self._rm_read_step1_draft(path)
        except Exception as exc:  # noqa: BLE001 -- told to the user
            return False, f"Not a readable JSON file:\n{exc}"
        if why:
            return False, f"Not loaded: {why}."
        if not isinstance(sess, dict) or not any(k in sess for k in self._STEP1_SESSION_KEYS):
            return False, ("This is not a Step1 session. Load weights reads "
                           "step1_session.json only.")
        if self.loader is None:
            return False, "Load a slide first."
        names = list(self.loader.channel_names() or [])
        # Checked before anything is installed: a session that brings no
        # marker of this slide would leave a fusion of the nucleus alone.
        fusion_cfg = (sess.get("fusion_config")
                      or self._fusion_config_from_flat_weights(sess))
        spec, _ = fusion_domain.migrate_session(sess, fusion_config=fusion_cfg, channels=names)
        # Both install shapes: {group: {members: [...]}} (the current
        # schema) and {group: {channels: {ch: w}}} (the older ones).
        markers = {str(ch) for g in (spec.get("groups") or {}).values()
                   for ch in list((g or {}).get("members") or []) + list((g or {}).get("channels") or {})
                   if str(ch) in names}
        if not markers:
            return False, ("This session has no marker channel of the current slide; "
                           "nothing was changed.")
        restored = self._restore_step1_scientific_state(
            sess, source_path=getattr(self.loader, "filepath", ""))
        self._apply_step1_display_state(sess, restored.visibility,
                                        display_installed=True,
                                        restore_changed=restored.changed,
                                        mode_moved=restored.mode_moved)
        return True, f"Loaded weights for {len(markers)} channel(s) from {os.path.basename(path)}."

    @_perf("restore.display_state")
    def _apply_step1_display_state(self, sess, visibility=None,
                                   display_installed=False,
                                   restore_changed=True, mode_moved=None):
        """Restore Step1's own display state: ticks, colours, current channel,
        preview mode.

        Restoring is not clicking.  It goes through the panel's batch entry so
        a channel the user deliberately left hidden comes back hidden even when
        it is the current one, and so the preview is drawn once at the end
        rather than once per channel.

        None of this belongs to the Step0 handoff — it never touches the remap
        config the manifest hashes — so it is restored here, after the
        authoritative reader has settled geometry and data sources.  A dataset
        with no session simply keeps the defaults.
        """
        sess = dict(sess or {})
        # Everything is put back silently first — the mode included, because
        # which channels the restored ticks require depends on it — and then
        # reconciled once, so a restore is one load and one redraw rather than
        # a chain of them.
        #
        # SETTING THE MODE IT IS ALREADY IN IS NOT A RESTORE. It used to be
        # written unconditionally, which made every reload of an unchanged
        # session look like a change to everything downstream of it.
        if mode_moved is None:
            # The COMPATIBILITY path (a caller handing this method a session
            # on its own) still owns the mode; the session transaction has
            # already set it, before anything could ask for a frame.
            mode = str(sess.get("preview_mode") or "")
            mode_moved = (mode in (STEP1_PREVIEW_OVERLAY, STEP1_PREVIEW_FUSION)
                          and mode != self._step1_preview_mode)
            if mode_moved:
                self.set_preview_mode(mode, force=True, reconcile=False)

        # The weight history is the MODEL's now, restored with the rest of
        # the scientific state; this path only carries it for sessions
        # restored without one (a caller that hands this method a session on
        # its own, as the old display-only entry did).
        if visibility is None:
            self._restore_step1_weight_history(sess)

        if display_installed:
            # The display fields came back inside the session transaction --
            # identity, colours, visibility and selection at once -- so there
            # is nothing to install here and nothing to announce a second
            # time. The transaction's completion notice already asked this
            # window for its one refresh and its one save.
            if not (restore_changed or mode_moved):
                # NOTHING MOVED, in either owner or in the mode. Then this is
                # not a restore at all: reloading the same session must not
                # reload the Fusion Settings, re-check the channel cache or
                # redraw the patch preview, which is what made an identical
                # session still cost work.
                print("[Step1] session already loaded; nothing to restore")
                return
            # THE MODE IS A GLOBAL FACT. Step1's viewer is not the only
            # picture of this slide: the shared Tissue Preview draws the same
            # mode, and a restore that switched to Fusion while the popup
            # went on showing the Overlay is the disagreement `kind="mode"`
            # removes. One request, and only when the transaction did not
            # already ask for one -- both of them compose the mode that is
            # current now, which is the restored one.
            self._on_display_state_restored(
                schedule_save=False,
                request_frame=bool(mode_moved) and not restore_changed)
            return
        colors = sess.get("channel_colors")
        if visibility is None:
            visibility = (sess.get("display_visibility")
                          or sess.get("channel_visibility"))
        current = str(sess.get("current_channel") or "")
        if colors or visibility or current:
            self._restoring_display_state = True
            try:
                self.config.restore_display_state(
                    colors=colors if isinstance(colors, dict) else None,
                    visibility=visibility if isinstance(visibility, dict) else None,
                    current_channel=current)
            finally:
                self._restoring_display_state = False
            self._on_display_state_restored()
        else:
            self._on_display_state_restored()

    def _tell_viewers_mode(self):
        """Every resident whole-slide viewer takes the window's mode."""
        mode = self._step1_preview_mode
        for name in ("_step1_mount", "_step3_mount", "_regions_view"):
            viewer = self.__dict__.get(name)
            if viewer is not None:
                viewer.set_mode(mode)

    @_perf("restore.on_display_restored")
    def _on_display_state_restored(self, schedule_save=True,
                                   request_frame=False):
        """One load and one redraw after a bulk restore.

        `schedule_save=False` is for the session transaction, whose single
        completion notice has already asked for the one save this restore
        gets; asking again here made one restore two.
        """
        self._restore_fusion_settings()
        self._ensure_channels_cached(self._preview_patch_idx)
        self._refresh_patch_preview(reset_view=False)
        # A restore sets the mode with no reconcile (one redraw, at the end:
        # here), so the viewers already built are told now. Same mode: no-op;
        # a paused one records it for its resume.
        self._tell_viewers_mode()
        if request_frame:
            self._display.coordinator.request_frame(kind="mode")
        if schedule_save:
            self._schedule_step1_session_save()

    @_perf("restore.session_fields")
    def _apply_step1_session_fields(self, sess, out_dir, raw_ome, roi_dir,
                                    step2_dir, roi_id=""):
        """Apply fields owned by Step1 after the Step0 handoff is loaded.

        Geometry and data sources have already been populated by
        :meth:`_load_step0_roi_result`.  This helper never reads session ROI,
        patch, raw, corrected, or workspace path fields.
        """
        # v2 geometry/data is authoritative in the manifest reader.  Do not
        # call _on_patches with session data or reconstruct an ROI.
        patches = list(self._all_patches or [])

        restored = self._restore_step1_scientific_state(
            sess, source_path=raw_ome)
        self._apply_step1_display_state(sess, restored.visibility,
                                        display_installed=True,
                                        restore_changed=restored.changed,
                                        mode_moved=restored.mode_moved)

        self._p2_params = sess.get("p2_params")
        if self._p2_params and hasattr(getattr(self, "search", None), "apply_seg_config_to_ui"):
            self.search.apply_seg_config_to_ui(self._p2_params)
        self._seg_preview_history = dict(sess.get("segmentation_preview_history") or {})
        self._active_segmentation_method = str(
            sess.get("active_segmentation_method")
            or (self._p2_params or {}).get("method")
            or ""
        )
        self._active_preview_patch = str(sess.get("active_preview_patch") or "")
        self._p1_diam = sess.get("p1_diam")
        self._last_save = sess.get("last_save")
        self._params_source = sess.get("params_source")
        self._fused_zarr_path = self._restorable_fused_zarr(
            sess.get("fusion_zarr_path")) or None

        self.step1_output = {
            "correction_config_path": self.step0_output.get("correction_config_path") or
                                      os.path.join(out_dir, "correction_config.json"),
            "zarr_path": self._fused_zarr_path,
            "roi_info": self._rois,
            "output_dir": out_dir,
            "step2_dir": step2_dir,
            "roi_id": roi_id,
            "roi_dir": roi_dir,
            "ome_tiff_path": raw_ome,
        }

        selected_name = sess.get("selected_patch")
        if selected_name:
            sel_idx = self._patch_index_for_key(selected_name)
            owner = self._patch_owner(self._all_patches[sel_idx]) if sel_idx >= 0 else None
            if sel_idx >= 0 and (owner is None or self._roi_id(owner) not in self._disabled_region_ids):
                self._select_preview_patch(sel_idx)      # a hidden ROI's patch moves nothing
        self.step1_done = bool(self._fused_zarr_path)
        if hasattr(self._step2, "set_roi_context"):
            self._step2.set_roi_context(
                roi_id=roi_id,
                roi_dir=roi_dir,
                step2_dir=step2_dir,
            )
        else:
            self._step2._out_edit.setText(step2_dir or out_dir)
        self._update_next_button()
        self.prev_status.setText("Loaded previous Step1 session.")
        print(f"[Step1] restored patches={len(patches)}")
        print(f"[Step1] restored channel weights count={len(sess.get('channel_weights') or {})}")
        # Publish readiness only after the complete Step1 overlay has been
        # applied.  Any exception above therefore remains fail-closed.
        self.step0_done = True
        self._step1_context_ready = True
        return True

    @_perf("restore.session_v2")
    def _restore_step1_session_v2(self, sess, manifest_path):
        """Restore Step1 state on top of the single authoritative v2 reader."""
        # A failed restore must never leave a previously accepted Step0/Step1
        # context usable.  The reader sets these flags only after its complete
        # handoff succeeds; keep them false while the session overlay is being
        # validated and applied.
        self.step0_done = False
        self._step1_context_ready = False
        if not manifest_path:
            self._refuse_session("This session names no Step0 manifest.")
            return False
        # Checked BEFORE anything is restored (docs/v17_review_fixes_plan.md
        # §1): segmentation parameters naming a method the panel does not
        # offer are dropped -- the rest of the session is still valid and restores.
        sess, dropped = self._step1_session_without_unoffered_method(sess)

        # Preserve and validate an already-bound handoff before replacing the
        # small payload used to invoke the authoritative reader.
        current_handoff = self.step0_output or {}
        expected_manifest = current_handoff.get("step0_manifest_path") or ""
        if expected_manifest and os.path.abspath(expected_manifest) != os.path.abspath(manifest_path):
            self._refuse_session('This session belongs to another ROI or project. Opening another project is not supported yet; this session was not loaded.')
            return False
        expected_identity = current_handoff.get("source_identity") or {}
        if expected_identity and sess.get("source_identity") != expected_identity:
            self._refuse_session('This session belongs to another ROI or project. Opening another project is not supported yet; this session was not loaded.')
            return False

        # The existing loader is only a hint.  The authoritative reader below
        # compares it with the manifest raw path and replaces it if needed.
        self.step0_output = {
            "step0_dir": os.path.dirname(manifest_path),
            "output_dir": os.path.dirname(manifest_path),
            "step0_manifest_path": manifest_path,
            "handoff_schema_version": 2,
        }
        accepted = self._load_step0_roi_result(auto=True)
        if accepted is not True:
            if accepted is None and current_handoff:
                self.step0_output = current_handoff
            if accepted is not None:
                self._refuse_session("The Step0 result this session names could not be read "
                                     "(see the terminal).")
            return False

        # The authoritative reader marks the handoff ready on success.  The
        # session overlay is not complete yet, so clear the ready state again
        # until all Step1-owned fields have been restored successfully.
        self.step0_done = False
        self._step1_context_ready = False
        authority = self.step0_output
        if sess.get("source_identity") != authority.get("source_identity"):
            self._refuse_session("The session and its Step0 result describe different slides.")
            return False
        out_dir = authority.get("output_dir") or OUTPUT_DIR
        raw_ome = getattr(self.loader, "filepath", "") or authority.get("ome_tiff_path", "")
        roi_dir = authority.get("roi_dir", "")
        step2_dir = authority.get("step2_dir", "")
        roi_id = authority.get("roi_id", "")
        ok = self._apply_step1_session_fields(
            sess, out_dir, raw_ome, roi_dir, step2_dir, roi_id=roi_id,
        )
        if ok:
            self._rm_restore_preseg(sess.get("preseg"))
            if dropped:
                QMessageBox.information(
                    self, "Step1 session",
                    f"The session was restored without its segmentation parameters:\n\n{dropped}")
        return ok

    def _step1_session_without_unoffered_method(self, sess):
        """(session, reason): `p2_params` -- and an active method naming the
        same -- removed when the parameter panel does not offer its method."""
        sess = dict(sess or {})
        params = sess.get("p2_params")
        method = (params or {}).get("method") if isinstance(params, dict) else None
        check = getattr(self.__dict__.get("search"), "check_method_offered", None)
        if not method or check is None:
            return sess, ""
        try:
            check(method)
        except ValueError as exc:
            sess.pop("p2_params", None)
            if sess.get("active_segmentation_method") == method:
                sess.pop("active_segmentation_method", None)
            print(f"[Step1] session segmentation parameters dropped: {exc}")
            return sess, str(exc)
        return sess, ""


    def _rm_preseg_state(self):
        """What the pre-segmentation tab holds, for the Step1 draft."""
        methods = self.__dict__.get("_preseg_methods")
        patches = self.__dict__.get("_preseg_patches")
        run = self.__dict__.get("_preseg_run")
        sel = self.__dict__.get("_preseg_selected")
        run_dir = ""
        if run is not None:
            path = preseg_run.run_dir(self._preseg_runs_root(), run["run_id"])
            run_dir = path if run_store.is_done(path) else ""
        used_dir = ""
        if sel:                                # it may be an earlier run than the one shown
            path = preseg_run.run_dir(self._preseg_runs_root(), sel["run"]["run_id"])
            used_dir = path if run_store.is_done(path) else ""
        return {"methods": methods.methods() if methods is not None else [],
                "selected_ids": list(patches.selected_ids()) if patches is not None else [],
                "run_dir": run_dir,
                "used_combo": sel["combo_id"] if used_dir else "",
                "used_run_dir": used_dir}

    @_perf("restore.preseg")
    def _rm_restore_preseg(self, state):
        """Put the pre-segmentation tab back: methods, ticks, the finished
        run's results from disk, and the result in use when it still can be
        (nothing is computed; nothing is asked)."""
        state = state or {}
        held = self.__dict__.get("_preseg_selected")
        self._preseg_selected = None
        try:
            if held is not None and self.__dict__.get("_preseg_run") is not None:
                self._refresh_preseg_results()     # loaded over a live session: no longer "In use"
            if state.get("methods"):
                self._preseg_methods.set_methods(state["methods"])
            if "selected_ids" in state:
                self._preseg_patches.set_selected_ids(state["selected_ids"])
            rdir = str(state.get("run_dir") or "")
            if not run_store.is_done(rdir):
                rdir = ""
            used = str(state.get("used_combo") or "")
            # a session from before `used_run_dir` names only the shown run's
            used_dir = str(state.get("used_run_dir") or state.get("run_dir") or "")
            if (not used or self._params_source != PRESEG_SOURCE
                    or not run_store.is_done(used_dir)):
                used_dir = ""
            rdir = rdir or used_dir            # the shown run is gone or never finished
            if not rdir:
                return False
            run = preseg_run.read_run(rdir)
            self._preseg_run = run
            self._preseg_records = dict(preseg_run.load_records(rdir))
            self._start_results_for_run(run["combos"])
            self._preseg_methods.set_progress(
                "Restored: " + summary_line(self._preseg_records, len(run.get("tasks") or [])))
            # Block A9-O3-6 (P3'): the pixel identity is worked out ONCE for
            # this restore -- it opens the corrected arrays on disk, and the
            # restore asked for it twice (~65 ms each on the A5 slide).
            current = self._preseg_current_for_run(run)
            if used_dir:
                used_run, records, used_current = run, self._preseg_records, current
                if used_dir != rdir:
                    try:
                        used_run = preseg_run.read_run(used_dir)
                        records = preseg_run.load_records(used_dir)
                        used_current = self._preseg_current_for_run(used_run)
                    except Exception as exc:                # noqa: BLE001 -- the shown run still comes back
                        print(f"[Step1] the result in use was not restored ({type(exc).__name__}: {exc})")
                        used_run = None
                if used_run is not None and preseg_run.selectable(
                        used_run, records, used, *_preseg_parts(used_current))[0]:
                    self._preseg_selected = {"run": used_run, "combo_id": used}
                    # Made again from the run: the saved draft's copy may
                    # have been overwritten by the method widgets.
                    self._p2_params = preseg_chosen_params(used_run, used)
            self._refresh_preseg_results(current=current)
            self._check_save_unlock()
            # every patch's result on the montage, as after a run
            self._show_montage_patches()
            QTimer.singleShot(0, self._montage_sync_outlines)
            print(f"[Step1] pre-segmentation restored: {os.path.basename(rdir)}"
                  + (f", in use: {used}" if self.__dict__.get("_preseg_selected") else ""))
            return True
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1] pre-segmentation not restored ({type(exc).__name__}: {exc})")
            return False
        finally:
            if self._params_source == PRESEG_SOURCE and self._preseg_selected is None:
                self._drop_preseg_selection()             # parameters of no result: Generate would refuse

    def _fusion_config_from_flat_weights(self, sess):
        weights = dict(sess.get("channel_weights") or {})
        if not weights:
            return {}
        channels = self.loader.channel_names() if self.loader else []
        nuc_ch = "DAPI" if "DAPI" in weights else (channels[0] if channels else "")
        nuc_weight = float(weights.get(nuc_ch, 0.0)) if nuc_ch else 0.0
        marker_weights = {
            ch: float(w)
            for ch, w in weights.items()
            if ch != nuc_ch and (not channels or ch in channels)
        }
        return {
            "nucleus": {"channel": nuc_ch, "weight": nuc_weight},
            "groups": {
                "restored": {
                    "group_weight": 1.0,
                    "channels": marker_weights,
                }
            },
        }

    def _refuse_session(self, reason):
        """Why a session was not loaded: printed, and kept for the button to
        say (block S). The automatic restore only prints, as before."""
        print(f"[Step1] session not loaded: {reason}")
        self._session_refusal = reason

    @_perf("restore.total")
    def _load_previous_step1_session(self, _checked=False, auto=False, path=None):
        global OME_TIFF_FILE, OUTPUT_DIR
        print("[Step1] searching previous session")
        session_path = path or self._find_step1_session()
        if not session_path and not auto:
            session_path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                "Load Previous Step1 Session",
                OUTPUT_DIR,
                "Step1 Session (session.json step1_session.json);;JSON (*.json)",
            )
        print(f"[Step1] session found={bool(session_path and os.path.exists(session_path))}")
        if not session_path or not os.path.exists(session_path):
            if not auto:
                QMessageBox.information(self, "Step1", "No previous Step1 session found.")
            return False

        self._step1_restore_active = True
        try:
            print(f"[Step1] loading session={session_path}")
            sess, why = self._rm_read_step1_draft(session_path)
            if why:
                self._refuse_session(f"The workspace's Step1 draft was not loaded: {why}.")
                return False
            if not isinstance(sess, dict):
                raise ValueError("session root must be an object")

            session_manifest_raw = sess.get("step0_manifest_path") or ""
            # Block RM-3 (§11): only a schema-2 session on a schema-2 handoff;
            # what Step0 holds is invalid until the authority reader accepts it.
            self.step0_done = False
            self._step1_context_ready = False
            session_manifest_path = os.path.abspath(session_manifest_raw) if session_manifest_raw else ""
            # The manifest's schema decides, never the session's own hint.
            manifest_header = (step0_handoff.read_manifest(session_manifest_path)
                               if session_manifest_path else None)
            if isinstance(manifest_header, dict) and \
                    sess.get("source_identity") != manifest_header.get("source_identity"):
                # a binding check only; all other validation is the reader's
                self._refuse_session("The session and its Step0 manifest describe different slides.")
                return False
            # A manually browsed session is still not allowed to replace the
            # active Step0 handoff with a sibling ROI.  When a handoff is
            # already loaded, bind the session to its exact Step1 directory,
            # manifest, and source identity.
            current_handoff = self.step0_output or {}
            expected_step1_dir = current_handoff.get("step1_dir") or ""
            if expected_step1_dir:
                expected_session_dir = os.path.abspath(expected_step1_dir)
                if os.path.basename(session_path) == run_store.SESSION:
                    # block RM §6: session.json sits in the workspace folder
                    expected_session_dir = os.path.abspath(
                        current_handoff.get("roi_dir") or expected_session_dir)
                if os.path.dirname(os.path.abspath(session_path)) != expected_session_dir:
                    self._refuse_session('This session belongs to another ROI or project. Opening another project is not supported yet; this session was not loaded.')
                    return False
            expected_manifest = current_handoff.get("step0_manifest_path") or ""
            actual_manifest = sess.get("step0_manifest_path") or ""
            if expected_manifest and (not actual_manifest or
                                      os.path.abspath(actual_manifest) != os.path.abspath(expected_manifest)):
                self._refuse_session('This session belongs to another ROI or project. Opening another project is not supported yet; this session was not loaded.')
                return False
            expected_identity = current_handoff.get("source_identity") or {}
            if expected_identity and sess.get("source_identity") != expected_identity:
                self._refuse_session('This session belongs to another ROI or project. Opening another project is not supported yet; this session was not loaded.')
                return False

            # Schema-v2 sessions are state overlays on the committed Step0
            # handoff.  The manifest reader owns raw/corrected/ROI/Patch,
            # remap, and all workspace directories; the session contributes
            # only Step1 UI/history state after that read succeeds.
            if not isinstance(manifest_header, dict) or int(
                    manifest_header.get("handoff_schema_version", 1) or 1) < 2:
                self._refuse_session("The Step0 result this session names was made by an "
                                     "earlier version.")
                return False
            return self._restore_step1_session_v2(sess, session_manifest_path)
        except Exception:
            tb = traceback.format_exc()
            print(f"[Step1] failed to load session:\n{tb}")
            if not auto:
                QMessageBox.warning(self, "Step1", f"Failed to load Step1 session:\n{tb}")
            return False
        finally:
            self._step1_restore_active = False

    def _step2_workspace_params(self, s0, s1):
        """Step2's saved-parameter index follows the OPEN workspace (user
        2026-10-25): entered after a restart before Step1 was restored, or
        after a Step0 "Save as" (when `step1_output` still describes the
        previous workspace), the page gets this workspace's index -- or none,
        when this workspace saved no parameters. An index already on the page
        is kept only when it is this workspace's. While a segmentation runs
        the page stays on the run's workspace, so this waits until the page
        switches (A6 §12.12)."""
        if getattr(self._step2, "_run_active", False):
            if getattr(self._step2, "_pending_context", None) is not None:
                self._step2._after_pending_context = lambda: self._step2_workspace_params(
                    self.step0_output or {}, self.step1_output or {})
            return False
        roi = self._rm_roi_dir()
        s1_elsewhere = bool(s1 and s0.get("roi_id") and s1.get("roi_id")
                            and s1.get("roi_id") != s0.get("roi_id"))
        if not ((not s1 or s1_elsewhere) and roi and hasattr(self._step2, "load_step1_active_params")):
            return False
        try:
            settings = run_store.settings_dir(roi)
            held = self._step2._seg_params_edit.text().strip()
            mine = bool(held) and os.path.realpath(held).startswith(os.path.realpath(roi) + os.sep)
            if mine:
                return False
            if self._step2._resolve_seg_params_index_path(settings):
                return bool(self._step2.load_step1_active_params(settings))
            if held:
                self._step2.clear_params_index()
        except Exception:
            print(f"[Step2] failed to load the workspace's segmentation params:\n{traceback.format_exc()}")
        return False

    def _apply_step2_handover(self):
        """Step2 takes what the last Generate chose (docs/
        v17_step1_generate_decouple_plan.md §2, user rulings §5): the
        parameters it saved -- also over a Step2 draft edited by hand -- or,
        when no result was chosen, its manual default (an older parameter
        file stays on disk and can be chosen on purpose). Waits while a
        Step2 run is going; True when applied."""
        handover = self.__dict__.get("_step2_handover")
        step2 = self.__dict__.get("_step2")
        if handover is None or step2 is None or getattr(step2, "_run_active", False):
            return False
        self._step2_handover = None
        kind, out_dir = handover
        try:
            if kind == "params" and hasattr(step2, "load_step1_active_params"):
                if not step2.load_step1_active_params(out_dir):
                    print("[Step2] the new Step1 parameters could not be loaded")
                    return False
            elif kind == "manual" and hasattr(step2, "use_manual_default"):
                # the index is loaded (not applied), so entering Step2 does
                # not auto-load the older parameters over this choice
                step2.use_manual_default(out_dir)
                # ... or what Apply settings gave this workspace (v17L B1)
                applied = (self.__dict__.get("_applied_settings") or {}).get("segmentation")
                if applied:
                    self._applied_fill_step2(applied)
        except Exception:                                   # noqa: BLE001
            print(f"[Step2] the Generate's hand-over failed:\n{traceback.format_exc()}")
            return False
        print(f"[Step2] took the last Generate's choice: {kind}")
        self.__dict__.setdefault("_steps_entered", set()).add(2)      # the page is this slide's now
        self._applied_mark("segmentation")      # this choice is the newer one
        return True

    @_perf("switch.go_step2")
    def _go_to_step2(self):
        if self.__dict__.get("_current_step") == self.REGIONS_STEP and not self._regions.prepare_for_next_step():
            return
        if self._current_step == 1:
            self._stop_all_loaders()
        # Auto-sync Step2 Input Data from the finished Step1 whenever a Step1
        # result exists. NOT gated on is_sequential_flow: that flag is never set
        # True (the sequential "Next" button was removed), so gating here left the
        # handoff permanently dead — fused.zarr AND Segmentation Index never
        # populated for ANY segmentation method. Fill the two Input Data fields
        # only when still empty so a manual override / re-entry is never clobbered.
        # User ruling 2026-10-03: Step2 follows the NEWEST workspace. After a
        # Step0 Save as, `step1_output` still describes the previous
        # workspace (the new one has no Step1 result yet); it must not pull
        # Step2 back there.
        s0, s1 = self.step0_output or {}, self.step1_output or {}
        if (s1 and s0.get("roi_id") and s1.get("roi_id")
                and s1.get("roi_id") != s0.get("roi_id")):
            if hasattr(self._step2, "set_roi_context"):
                self._step2.set_roi_context(roi_id=s0.get("roi_id", ""),
                                            roi_dir=s0.get("roi_dir", ""),
                                            step2_dir=s0.get("step2_dir", ""))
        elif self.step1_output:
            step2_dir = self.step1_output.get("step2_dir") or (self.step0_output or {}).get("step2_dir")
            if step2_dir:
                os.makedirs(step2_dir, exist_ok=True)
            # Block RM (§16.3-8): Step2's output folder is never the
            # settings folder Step1's OUTPUT_DIR names.
            roi = self._rm_roi_dir()
            self._step2._out_edit.setText(
                step2_dir or (roi_project.step_dirs(roi)["step2"] if roi
                              else self.step1_output.get("output_dir", OUTPUT_DIR))
            )
            zarr_path = self.step1_output.get("zarr_path")
            # (block PA-5b fix 2b) in a workspace `_rm_bind_step2` below
            # chooses the store from the run list; setting Step1's first only
            # loaded a store that was then replaced
            if (zarr_path and not self._step2._zarr_edit.text().strip()
                    and not self._rm_roi_dir()):
                self._step2.set_zarr_path(zarr_path)
            out_dir = self.step1_output.get("output_dir", OUTPUT_DIR)
            try:
                if hasattr(self._step2, "load_step1_active_params") \
                        and not self._step2._seg_params_edit.text().strip():
                    self._step2.load_step1_active_params(out_dir)
            except Exception:
                print(f"[Step2] failed to load active segmentation params:\n{traceback.format_exc()}")
            rois = (self.step0_output or {}).get("rois") or self.step1_output.get("roi_info")
            if rois:
                self._step2.set_rois(rois)
            if hasattr(self._step2, "set_roi_context"):
                self._step2.set_roi_context(
                    roi_id=self.step1_output.get("roi_id") or (self.step0_output or {}).get("roi_id", ""),
                    roi_dir=self.step1_output.get("roi_dir") or (self.step0_output or {}).get("roi_dir", ""),
                    step2_dir=step2_dir or "",
                )
        self._step2_workspace_params(s0, s1)
        self._rm_bind_step2()
        self._apply_step2_handover()        # a Generate's choice, if still waiting
        self._rm_restore_page_draft("step2", self.__dict__.get("_step2"))
        self._applied_to_step2()
        self._stack.setCurrentIndex(2)
        self._set_step_active(2)

    @_perf("switch.rm_bind_step2")
    def _rm_bind_step2(self):
        """Entering Step2 (block RM §3, §5): its Input lists the fuse runs on
        the correct run of the chain being viewed (`session.viewing`; the one
        being edited when nothing is viewed), newest first; the viewed chain's
        fuse run is chosen, else the newest. No dirty-draft gate: an edit that
        was not Generated does not stop a run on an existing fuse run."""
        step2 = self.__dict__.get("_step2")
        roi = self._rm_roi_dir()
        if step2 is None or not roi or step2._run_active:
            return
        viewing = run_store.session_pointers(roi).get("viewing") or ""
        chain = run_store.chain(viewing) if viewing and run_store.is_done(viewing) else []
        upstream = next((r for r in chain if run_store.kind_of(r) == "correct"), "") \
            or self._rm_current_correct_run()
        runs = list(reversed(run_store.list_runs(roi, "fuse", upstream))) if upstream else []
        # User ruling 2026-11-15: a fuse run made for another region than the
        # one Step0 now has (an Overwrite Save that moved or removed the ROI
        # rewrites the correct run in place) is not an input any more.
        current = self._rm_region_key(
            (run_store.read_params(upstream).get("geometry") or {}).get("rois")) if upstream else None
        if len(self._rois) > 1:
            expected = sorted(self._roi_id(r) for r in self._rois)
            def matches(run):
                if not self._roi_slide_id:
                    return False
                regions = (run_store.read_params(run).get("geometry") or {}).get("regions")
                if not isinstance(regions, list) or not regions or not expected:
                    return False
                try:
                    return sorted(self._roi_id(r) for r in regions) == expected
                except (TypeError, ValueError, AttributeError, IndexError):
                    return False
            stale = [r for r in runs if not matches(r)]
        else:
            stale = [r for r in runs if current is not None and self._rm_region_key(
                (run_store.read_params(r).get("geometry") or {}).get("regions")) not in (None, current)]
        runs = [r for r in runs if r not in stale]
        if stale:
            print(f"[Step2] {len(stale)} Step1 result(s) left out: made for another region "
                  f"than Step0's current one")
        items = [self._rm_fuse_item(r) for r in runs]
        items = [i for i in items if i is not None]
        if stale and self._rois and not items:
            QMessageBox.information(self, "Step2 input", "Some Generate results do not match the current ROI geometry. Generate again to use the current ROIs.")
        chosen = next((r for r in chain if run_store.kind_of(r) == "fuse"), "")
        if hasattr(step2, "set_fuse_runs"):
            step2.set_fuse_runs(items, chosen if chosen in runs else (runs[0] if runs else ""))
        else:                                          # (a stub page in tests)
            self._rm_fill_step2_input(step2, items[0] if items else None)
        print(f"[Step2] input: {len(items)} Step1 result(s) on "
              f"{os.path.basename(upstream) or 'no Step0 result'}")
        self._rm_step2_from_viewed(viewing, step2)

    def _rm_step2_from_viewed(self, viewing, step2):
        """User ruling 2026-10-03 (acceptance #8, option B): a segmentation
        result chosen in Step3 brings its own method and parameters into
        Step2 (its params.json) -- once per choice, so later edits stay. What
        Step2 held is kept as its draft first. On first entry into an opened
        workspace the result Step3 is using wins over the saved Step2 draft,
        which is then replaced (user ruling 2026-10-04)."""
        if run_store.kind_of(viewing) != "segment" or not run_store.is_done(viewing):
            return False
        if os.path.abspath(viewing) == os.path.abspath(
                self.__dict__.get("_rm_step2_applied_from") or "."):
            return False
        if not hasattr(step2, "apply_draft"):
            return False
        cfg = run_store.read_params(viewing).get("segmentation_config")
        if not isinstance(cfg, dict) or not cfg:
            return False
        self._rm_save_page_drafts()
        roi = self._rm_roi_dir()
        cfg = run_store.from_records(cfg, run_store.project_dir_of(roi)) if roi else cfg
        ok = step2.apply_draft({"segmentation_config": cfg})
        if not ok:
            return False
        self._rm_step2_applied_from = viewing
        # (the saved Step2 draft is not restored over it)
        self._rm_step2_draft_pending = False
        print(f"[Step2] the settings of {os.path.basename(viewing)} were loaded "
              f"(chosen in Step3)")
        return ok

    @staticmethod
    def _rm_fill_step2_input(step2, item):
        if item is None:
            step2._zarr_edit.setText("")
            step2._zarr_path = None
            step2.set_region_inputs({})
            return
        if os.path.abspath(step2._zarr_edit.text().strip() or ".") != item["zarr"]:
            step2._zarr_edit.setText(item["zarr"])
            step2._load_zarr_info()
        step2.set_region_inputs(item["regions"])

    @staticmethod
    def _rm_region_key(regions):
        """The analysis region a run records, comparable across run kinds:
        each region's level-0 bbox and polygon (rounded to 0.1 px), names
        left out (a rename moves no pixel). None when nothing is recorded --
        a run older than the record, which is then not judged."""
        if not isinstance(regions, list) or not regions:
            return None
        key = []
        try:
            for r in regions:
                bbox = tuple(int(v) for v in (r.get("bbox_fullres") or []))
                poly = r.get("polygon_fullres")
                poly = tuple((round(float(x), 1), round(float(y), 1)) for x, y in poly) if poly else None
                key.append((bbox, poly))
        except (AttributeError, TypeError, ValueError):
            return None                          # an unreadable record is not judged
        return tuple(sorted(key, key=repr))

    @staticmethod
    def _rm_fuse_item(run_dir):
        """One Input row: the run's name, its pre-segmentation source as the
        tag ("deleted" when that run is gone, §9), its products."""
        params = run_store.read_params(run_dir)
        regions = {r["roi_name"]: os.path.join(run_dir, r["zarr_name"])
                   for r in params.get("regions") or [] if r.get("zarr_name")}
        first = next((p for p in regions.values() if os.path.isdir(p)), "")
        if len((params.get("geometry") or {}).get("regions") or []) > 1:
            first = ""
            for path in regions.values():
                try:
                    zarr.open(path, mode="r").shape
                    first = path
                    break
                except Exception:
                    continue
        if not first and len((params.get("geometry") or {}).get("regions") or []) <= 1:
            return None
        tag, source = "", ""
        preseg = str(params.get("preseg_run") or "")
        if preseg:
            project = run_store.project_dir_of(run_dir)
            path = run_store.resolve(project, preseg) if project else ""
            if path and run_store.is_done(path):
                source = f"parameters from pre-segmentation {run_store.display_name(path)}"
                tag = "pre-seg"
            else:
                source = "parameters from a pre-segmentation run that was deleted"
                tag = "pre-seg deleted"
        label = run_store.display_name(run_dir)
        geometry_rois = (params.get("geometry") or {}).get("regions") or []
        rois = [{"name": r.get("roi_name"), "bbox_fullres": r.get("bbox_fullres"),
                 "polygon_fullres": r.get("polygon_fullres"),
                 **({"type": r["type"]} if "type" in r else {})}
                for r in geometry_rois
                if r.get("roi_name") and not (len(geometry_rois) == 1 and r.get("roi_name") == "full"
                                              and not r.get("polygon_fullres"))]
        return {"run": run_dir, "label": label, "tag": tag, "zarr": first, "regions": regions,
                "rois": rois, "tooltip": label + (f"\n{source}" if source else "")}

    def _handoff_ready(self, retry, say):
        """Is Step0's handoff on disk and loaded? "ready" (it is, loading it
        when needed), "waiting" (a patch write is in flight: `retry` is called
        again in 150 ms, at most 40 times) or "refused" (`say` tells why).
        Step1 and Regions enter through it (Regions R2: extracted from
        `_go_to_step1`, its behaviour unchanged)."""
        page = self.__dict__.get("_step0")
        ready = getattr(page, "geometry_ready_for_consumers", None)
        # NOT "is the worker busy": the page is told the outcome through a
        # queued signal, so there is a window in which the worker has finished
        # and nothing has been announced yet. The question is whether the file
        # on disk describes the geometry on screen -- which is false while a
        # write is in flight AND after one that failed.
        waiting = bool(ready is not None and not ready())
        blocked = getattr(page, "geometry_blocked_reason", None)
        blocked = blocked() if blocked is not None else None
        waits = int(self.__dict__.get("_step1_entry_waits") or 0)
        if waiting and blocked is None and waits < 40:
            # Bounded: 40 x 150 ms. A write that takes longer than six
            # seconds is reported, not waited on forever -- and it is still
            # refused, because the file Step1 would read is the old one.
            self._step1_entry_waits = waits + 1
            self.prev_status.setText(
                "Saving the patch geometry… Step1 opens once the new Step0 "
                "handoff is on disk.")
            QtCore.QTimer.singleShot(150, retry)
            return "waiting"
        self._step1_entry_waits = 0
        if waiting:
            say("Step1 is not ready: the patch geometry on disk is not the "
                "geometry on screen"
                + (f" ({blocked})." if blocked else
                   " — the write is still running."))
            return "refused"
        if not getattr(self, "_step1_context_ready", False):
            accepted = False
            handoff = self.step0_output or {}
            # A loader can survive a cancelled/partial load and must not make
            # Step1 guess which ROI/session it belongs to.  Only an explicitly
            # bound handoff (canonical manifest + step directories) may invoke
            # the authoritative Step0 reader here.  Do not auto-restore a
            # sibling/latest session from navigation.
            has_bound_handoff = bool(
                str(handoff.get("step0_manifest_path") or "").strip()
                and str(handoff.get("step0_dir") or "").strip()
                and str(handoff.get("step1_dir") or "").strip()
            )
            if has_bound_handoff:
                with perf_trace.span("step1.entry.load_handoff"):
                    accepted = self._load_step0_roi_result(auto=True)
            if accepted is not True:
                if accepted is None:
                    return "refused"
                say("Step1 is not ready: save Step0 first.")
                return "refused"
            self._step1_context_ready = True
        else:
            accepted = self._check_correction_results()
            if accepted is not True:
                if accepted is False:
                    say("Step1 is not ready: save Step0 first.")
                return "refused"
        return "ready"

    @_perf("switch.go_step1")
    def _go_to_step1(self):
        # Step1 reads the handoff from DISK. While a patch edit is still being
        # written, the newest geometry is in Step0's memory and one revision
        # ahead of the file, so entering now would run Step1 on the previous
        # geometry without saying so.
        # `self.__dict__`, not getattr: a QWidget whose __init__ never ran
        # raises on a missing attribute rather than returning the default,
        # and this method is driven that way by the handoff-contract tests.
        if self._handoff_ready(self._go_to_step1, self.prev_status.setText) != "ready":
            return
        if self.__dict__.get("_current_step") == self.REGIONS_STEP and not self._regions.prepare_for_next_step():
            return
        with perf_trace.span("step1.entry.total"):
            with perf_trace.span("step1.entry.show_page"):
                self._stack.setCurrentIndex(1)
            self._set_step_active(1)
        self._log_step1_layout("enter Step1")
        # Block DV Q8 (§3.9): an opened workspace's Step1 comes back by
        # itself, once -- no "Load Previous Step1 Session" click.
        applied = self.__dict__.get("_applied_settings")
        if applied:
            self._applied_keep_colors()    # before the restore puts the draft's back
        if self.__dict__.get("_rm_auto_step1"):
            self._rm_auto_step1 = False
            self._load_previous_step1_session(auto=True)
            # §13.10: a patch chosen in Regions before this first Step1
            # entry wins over the restored draft's, and is saved now
            idx = self.__dict__.pop("_rm_patch_after_restore", None)
            if idx is not None and 0 <= idx < len(self._all_patches):
                # Step1's own patch selection: marks, indices AND the camera
                # (the restore just landed on the draft's patch)
                self._select_preview_patch(idx)
                self._schedule_step1_session_save()
        if applied:
            self._applied_to_step1()

    # ── Regions (docs/region_qc_module_plan.md §2) ───────────────────────
    REGIONS_STEP = 5           # internal step id (the stack index is 6)

    def _go_to_regions(self):
        """Enter "Step 0.5: Regions" after Step0's Save: the same handoff
        readiness as Step1 (the handoff is loaded here when it is not yet),
        without entering Step1; a refusal is said on the page the user is on."""
        if self._current_step == self.REGIONS_STEP:
            return
        state = self._handoff_ready(self._go_to_regions, self._regions_refused)
        if state != "ready":
            return
        # The handoff is checked BEFORE the page changes: Regions records
        # every edit against its hash, and an empty one would register an
        # input nobody can verify (docs/v17_small_review_items_plan.md §4.1).
        context = self._regions_context()
        if not context.get("workspace_dir"):
            self._regions_refused("Save Step0 or open a workspace before opening Regions.")
            return
        if not context.get("handoff_path") or not context.get("handoff_sha256"):
            self._regions_refused(
                "Step0's handoff file could not be read"
                + (f" ({context['handoff_path']})" if context.get("handoff_path") else "")
                + ". Save Step0 again, then open Regions.")
            return
        try:
            self._regions.set_context(context)
        except OSError as exc:
            self._regions_refused(f"The Regions draft has not been written ({exc}). Check the disk and try again.")
            return
        if self._current_step == 1:
            self._stop_all_loaders()
        self._stack.setCurrentWidget(self._regions)
        self._set_step_active(self.REGIONS_STEP)

    def _regions_refused(self, text):
        QMessageBox.information(self, "Step 0.5: Regions", text.replace("Step1", "Regions"))

    def _regions_context(self):
        """The workspace the page edits in: project, slide, its id and size,
        the Step0 handoff, whole slide or ROI, the channels."""
        import hashlib
        ctx = self.step0_output or {}
        slide = str(getattr(self.loader, "filepath", "") or "")
        roi_dir = str(ctx.get("roi_dir") or "")
        from ..core import provenance as prov
        project, workspace = prov.find_workspace(roi_dir) if roi_dir else (None, None)
        if workspace and os.path.realpath(workspace) != os.path.realpath(roi_dir):
            project, workspace = None, None
        out = {"project_dir": project, "workspace_dir": workspace, "slide_path": slide, "workspace_id": os.path.basename(roi_dir.rstrip("/")),
               "handoff_path": str(ctx.get("step0_manifest_path") or ""), "handoff_sha256": "",
               "channel_names": list(getattr(self.loader, "ch_map", {}) or {})}
        try:
            with open(out["handoff_path"], "rb") as f:
                out["handoff_sha256"] = hashlib.sha256(f.read()).hexdigest()
        except OSError:
            pass
        rois = self.__dict__.get("_rois", []) or []
        # no current ROI while every one is Hidden: still an ROI project
        roi = self.__dict__.get("_active_roi") or next(
            (r for r in rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"), {})
        out["full_wsi"] = not roi or str(roi.get("analysis_region_type") or roi.get("type") or "") == "full_wsi"
        out["parent"] = self._step1_core_parent()
        out["parents"] = MainWindow._regions_parents(self)
        out["shown"] = MainWindow._regions_parents(self, shown=True)
        if project and slide:
            from ..core import provenance as prov
            from ..core.project_identity import describe_slide
            try:
                out["slide_id"] = prov.ensure_raw_slide(project, slide)
                # the size and the pixel size from the project's recorded
                # description of this slide (§12.2: opening the slide here
                # cost 0.34 s on every Regions entry); `describe_slide` opens
                # it only when the record is missing or the file changed
                manifest = run_store._load(os.path.join(project, "project_manifest.json")) or {}
                _sid, desc = describe_slide(slide, manifest.get("sources"))
                out["shape"] = tuple(int(v) for v in desc["level_shapes_yx"][0])
                phys = desc.get("physical_size_yx_um")
                out["pixel_um"] = (float(phys[0]), float(phys[1])) if phys else None
            except Exception as exc:                        # noqa: BLE001
                print(f"[Regions] the slide could not be identified: {exc}")
                out["slide_id"] = None
        return out

    def _regions_parents(self, shown=False):
        """The ROIs as Regions takes them: all, or those its viewer shows (one
        at a time when it has fallen back)."""
        rois = [r for r in self.__dict__.get("_rois", []) or []
                if r.get("bbox_fullres") and r.get("type") != "full_wsi"
                and r.get("analysis_region_type") != "full_wsi"]
        if shown:
            hidden = self.__dict__.get("_disabled_region_ids") or ()
            mount = getattr(self.__dict__.get("_regions_view"), "mount", None)
            stack = getattr(getattr(mount, "host", None), "stack", None)
            single = len(rois) >= 2 and stack is not None and not getattr(stack.provider, "_roi_sources", None)
            rois = [r for r in rois if not (hidden and self._roi_id(r) in hidden)
                    and (not single or r is self._active_roi)]
        return [{"region_id": None, "bbox_fullres": [int(v) for v in r["bbox_fullres"]],
                 "polygon_fullres": [list(map(int, q)) for q in r.get("polygon_fullres") or []] or None}
                for r in rois]

    def _tell_regions_rois(self):
        self._regions.set_shown_rois(self._step1_core_parent(), self._regions_parents(shown=True))

    def _regions_rois_changed(self):
        """A ROI block was clicked, hidden or shown while Regions is on screen."""
        if self.__dict__.get("_current_step") == self.REGIONS_STEP:
            self._regions_view.rois_changed(self.REGIONS_STEP)
            self._tell_regions_rois()

    def _regions_jump_box(self, bbox):
        return self._regions_view.show_box(bbox)

    def _on_regions_camera(self, camera, reason=""):
        return self._camera_write(self.REGIONS_STEP, camera, reason, jump=False)

    def _on_regions_jump(self, camera, reason=""):
        return self._camera_write(self.REGIONS_STEP, camera, reason, jump=True)

    def _go_to_step1_5(self):
        """Open Step 1.5 (Background Correction + Channel Conditioning / Remap).

        Feeds the page from the current ROI/patch context (loader, step1_5 dir,
        patches, nucleus channel). Saves remap configs under
        <ROI>/step1_5/channel_remap_configs/. Does NOT auto-create any config.
        """
        if self.loader is None:
            QMessageBox.information(
                self, "Step 1.5",
                "Load a Step0/Step1 ROI first — the image loader is not initialized yet.")
            return
        ctx = self.step0_output or {}
        roi_dir = ctx.get("roi_dir", "")
        step1_5_dir = (os.path.join(roi_dir, "step1_5") if roi_dir
                       else (ctx.get("output_dir") or OUTPUT_DIR))
        patches = list(ctx.get("patches") or self._all_patches or [])
        nucleus_channel = ""
        if hasattr(self, "config"):
            nucleus_channel = self.config.nucleus_channel() or ""
        self._step1_5.set_context(self.loader, step1_5_dir, patches, nucleus_channel)
        self._stack.setCurrentWidget(self._step1_5)
        # Step1.5 is reached by widget and never updates `_current_step`, so the
        # navigator policy is set explicitly here: downstream of Step1, the
        # shared navigator is read-only.
        self._apply_navigator_policy_for_step(2)

    @_perf("switch.go_step3")
    def _go_to_step3(self, output_dir=None):
        """Enter Step3 -- Step1's picture with Step1's channel panel (block
        2c-1). Step3 draws what Step1 draws, so it needs what Step1 needs:
        the same two entry checks as `_go_to_step1`, and a refusal said in a
        dialog on the page the user is looking at (Step1's status line is on
        a hidden page)."""
        if not self._step3_entry_ready(output_dir):
            return
        # Block 4c: a run named by the caller (Step2's finished dialog) is
        # the one Step3 shows; the breadcrumb names none. Block A8: naming it
        # makes it the current segmentation run.
        if output_dir:
            self._project_state.choose_segmentation_run(output_dir, origin="step3")
        if self._current_step == 1:
            self._stop_all_loaders()
        # Breadcrumb navigation passes no output_dir; fall back to the completed
        # Step2 result. The run is kept for the mask (plan step 4); the page
        # itself reads no file.
        if not output_dir:
            output_dir = (self.step2_output or {}).get("output_dir")
        if output_dir:
            self._on_step2_complete(output_dir)
            self.step3_output = dict(self.step2_output)
        self._step3_run_dir = output_dir or ""
        self._stack.setCurrentIndex(3)
        self._set_step_active(3)

    def _step3_entry_ready(self, output_dir=None):
        """`_go_to_step1`'s checks, for Step3: wait while the geometry is
        still being written; read a bound handoff that was not read yet
        (that reader schedules its session save, as it does for Step1);
        otherwise refuse, in a dialog. True when Step3 may open now."""
        page = self.__dict__.get("_step0")
        ready = getattr(page, "geometry_ready_for_consumers", None)
        waiting = bool(ready is not None and not ready())
        blocked = getattr(page, "geometry_blocked_reason", None)
        blocked = blocked() if blocked is not None else None
        waits = int(self.__dict__.get("_step3_entry_waits") or 0)
        if waiting and blocked is None and waits < 40:
            self._step3_entry_waits = waits + 1
            QtCore.QTimer.singleShot(150, lambda: self._go_to_step3(output_dir))
            return False
        self._step3_entry_waits = 0
        if waiting:
            self._say_step3_refusal(
                "Step3 is not ready: the patch geometry on disk is not the "
                "geometry on screen"
                + (f" ({blocked})." if blocked else " — the write is still running."))
            return False
        if not getattr(self, "_step1_context_ready", False):
            handoff = self.step0_output or {}
            has_bound_handoff = bool(
                str(handoff.get("step0_manifest_path") or "").strip()
                and str(handoff.get("step0_dir") or "").strip()
                and str(handoff.get("step1_dir") or "").strip())
            accepted = (self._load_step0_roi_result(auto=True)
                        if has_bound_handoff else False)
            if accepted is not True:
                if accepted is None:
                    return False
                self._say_step3_refusal(
                    "Step3 is not ready: save Step0 first.")
                return False
            self._step1_context_ready = True
        else:
            accepted = self._check_correction_results()
            if accepted is not True:
                if accepted is False:
                    self._say_step3_refusal(
                        "Step3 is not ready: save Step0 first.")
                return False
        return True

    def _say_step3_refusal(self, text):
        """Show why Step3 did not open, over the page the user is on. Not
        modal: a refusal must not hold the event loop, and a second refusal
        rewrites the same box instead of stacking another one."""
        print(f"[Step3] {text}")
        box = self.__dict__.get("_step3_refusal_box")
        if box is None:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Information)
            box.setWindowTitle("Step 3")
            box.setStandardButtons(QMessageBox.Ok)
            box.setModal(False)
            self._step3_refusal_box = box
        box.setText(text)
        box.show()
        box.raise_()
        return box

    def _on_step2_complete(self, output_dir):
        self.step2_done = True
        self.step2_output = {
            "output_dir": output_dir,
        }
        # Block A8: a finished run becomes current unless Step3 already holds a
        # choice (C9 / C10) -- and only if it belongs to the workspace on
        # screen: a run that finished after the user moved on is not (A6).
        if self._run_in_current_workspace(output_dir):
            self._project_state.choose_segmentation_run(output_dir, origin="step2")
        self._update_next_button()
        print(f"[MainWindow] Step2 complete output_dir={output_dir}")
        print(f"[MainWindow] step2_done={self.step2_done}")
        print(f"[MainWindow] next_enabled={self._btn_next.isEnabled()}")

    @_perf("switch.go_step4")
    def _go_to_step4(self, output_dir=None):
        if self._current_step == 1:
            self._stop_all_loaders()
        if self._current_step == 3:
            self.step3_done = True
        run_dir, roi_name = self._step4_choice(output_dir)
        if run_dir:
            self._step4.set_run(run_dir, roi_name, open_slide=self._step3_slide_path())
        self._rm_restore_page_draft("step4", self.__dict__.get("_step4"))
        self._applied_to_step4()
        self._stack.setCurrentIndex(4)
        self._set_step_active(4)

    def _step4_choice(self, output_dir=None):
        """Block S4-1: what Step4 quantifies -- a run folder named by the
        caller, else Step3's chosen (run, region), else the latest Step2
        result; ("", None) keeps the page's own choice."""
        if output_dir:
            return output_dir, None
        # Block A8: the ONE current segmentation run -- no fallback chain.
        current = self._project_state.active_segmentation_run
        if current is None:
            return "", None
        from ..core import quant_sources as qs
        try:
            run = qs.open_run(current.run_dir)
            records = run.meta.get("rois")
            count = len(records) if isinstance(records, list) else len(qs.run_regions(run))
            if count > 1:
                return current.run_dir, None
        except qs.QuantSourceError:
            pass
        return current.run_dir, (current.region or None)

    # (#11) _go_next_step removed — the "Next" button it served is gone; step
    # navigation is via the top-nav step names (_go_to_stepN).

    def _skip_to_step2(self):
        self.is_sequential_flow = False
        self._go_to_step2()

    def _skip_to_step4(self):
        self.is_sequential_flow = False
        self._go_to_step4()

    def _update_next_button(self):
        done_map = {
            0: self.step0_done,
            1: self.step1_done,
            2: self.step2_done,
            3: self.step3_done,
            4: self.step4_done,
        }
        enabled = (self._current_step != 4) and bool(done_map.get(self._current_step, False))
        self._btn_next.setEnabled(enabled)
        if enabled:
            self._btn_next.setStyleSheet(
                'QPushButton{background:#2a5;color:white;font-size:12px;'
                'font-weight:bold;border-radius:4px;padding:4px 14px;}'
                'QPushButton:hover{background:#3b6;}'
            )
        else:
            self._btn_next.setStyleSheet(
                'QPushButton{background:#333;color:#555;font-size:12px;'
                'font-weight:bold;border-radius:4px;padding:4px 14px;'
                'border:1px solid #3f3f3f;}'
            )

    def _apply_navigator_policy_for_step(self, step):
        """Give the shared navigator the rights the CURRENT step has.

        Step0 defines the analysis region and edits it freely.  Step1 may drop an
        ROI (which invalidates the handoff, deliberately) and may edit patches.
        Every step downstream of Step1 consumes geometry it did not produce, so
        the navigator there is a map: no ROI edit, no patch edit.
        """
        if step == 0:
            roi_policy, patch_editable = "full", True
        elif step == 1:
            roi_policy, patch_editable = "delete_only", True
        elif step == 3:
            # Block S5 (user ruling 2026-09-26): Step3 inherits Step0/Step1's
            # ROIs, frozen; its patches are edited and synced like Step1's.
            roi_policy, patch_editable = "read_only", True
        else:
            roi_policy, patch_editable = "read_only", False
        # Through Block01's display layer, which HOLDS the policy: it outlives
        # the popup being opened or closed, and it is applied to the widgets
        # by whichever page furnished them.
        self._display.set_navigator_policy(roi_policy=roi_policy,
                                           patch_editable=patch_editable)

    def _return_to_step0(self, reason):
        """Send the user back to Step0 from wherever they are.

        Used when the handoff every downstream step depends on has stopped
        being valid.  Checked by widget, not by `_current_step`, because Step1.5
        is reached with `setCurrentWidget` and never updates that counter.
        """
        if self._stack.currentWidget() is self._step0:
            self._apply_navigator_policy_for_step(0)
            return False
        print(f"[Step1] returning to Step0: {reason}")
        self._go_to_step0()
        return True

    #: Step3 draws Step1's live context (block 2b, user ruling 2026-09-26):
    #: its ticks, weights and mode are Step1's, so the Tissue Preview there
    #: composes exactly what Step1 would -- and follows a tick or a weight
    #: moved in Step3 at once. Step2 keeps the shared published spec.
    _STEP_CONTEXTS = {0: _CTX_STEP0, 1: _CTX_STEP1, 2: _CTX_STEP2,
                      3: _CTX_STEP1, 5: _CTX_REGIONS}     # 5: Regions draws its own (§13.7)

    def _channels_host_for(self, step):
        """The layout of the step's own `Channels` panel, or None."""
        # A page that has been released or is not built yet is not a host:
        # the dock then simply hides, and is never re-parented into a widget
        # that is on its way out.
        if step == 0:
            return getattr(self._step0, "channels_host", lambda: None)()
        if step == 1:
            return getattr(self, "_step1_channels_host", None)
        if step == 2:
            page = self._step2
        elif step == 3:
            page = self._step3
        elif step == self.REGIONS_STEP:
            page = self.__dict__.get("_regions")
        else:
            return None
        return getattr(page, "channels_host", lambda: None)()

    def _mount_channels_dock(self, step):
        """Show the ONE public channel panel in the step being entered.

        The same widget is moved, never rebuilt: the dock, its list, its
        search box and every row keep their identity across the whole
        Step0 -> Step1 -> Step2 -> Step3 -> Step0 walk, and so do the search
        text, the scroll position and the selection. A step with no host
        (Step1.5, Step4) simply does not show it; nothing is destroyed.
        """
        dock = getattr(self, "_channel_dock", None)
        if dock is None:
            return
        host = self._channels_host_for(step)
        if host is None:
            dock.setVisible(False)
            return
        dock.mount_into(host)
        dock.setVisible(True)

    #: Which steps keep their own ticks and current channel. Step0 and Step2
    #: keep their own (user ruling, 2026-09-16); Step3 is Step1's scope (block
    #: 2b, user ruling 2026-09-26): Step1 and Step3 share their ticks, current
    #: channel, weights and fusion draft. Step2 does not start empty, though
    #: -- see `_seed_downstream_scope`.
    _DISPLAY_SCOPES = {0: "step0", 1: "step1", 2: "step2", 3: "step1",
                       5: "regions"}   # Regions: its own display-only ticks (user ruling 2026-10-20, §13)

    #: The steps seeded from Step1's COMMITTED snapshot the first time they
    #: are opened, and again after Step1 commits something else.
    _DOWNSTREAM_STEPS = (2,)

    def _committed_enabled_channels(self):
        """The channels Step1 FROZE, from the committed snapshot alone.

        Not the draft: what a downstream step shows must be what a job would
        run on, and an unsaved edit is not that yet. A channel enabled at an
        explicit `0.0` is in this set -- the zero is a weight, not a
        withdrawal -- and one disabled with a weight still in its history is
        not.
        """
        fusion = getattr(self._display, "fusion", None)
        snapshot = fusion.committed_snapshot() if fusion is not None else None
        if not snapshot:
            return None
        config = snapshot.get("fusion_config") or {}
        enabled = set()
        for data in (config.get("groups") or {}).values():
            enabled.update(str(ch) for ch in (data.get("channels") or {}))
        nucleus = config.get("nucleus") or {}
        if nucleus.get("channel") and float(nucleus.get("weight") or 0.0) > 0:
            enabled.add(str(nucleus["channel"]))
        return enabled

    def _seed_downstream_scope(self, step):
        """Open Step2 or Step3 on what Step1 committed, once per commit.

        The user's ruling of 2026-09-16: the four steps keep their own ticks,
        and the two downstream ones must not make the user tick everything
        again. They are SEEDED from the committed snapshot -- never from
        Step0, never from an uncommitted draft -- the first time they are
        opened, and again the first time they are opened after Step1 commits
        something else. Their own ticks afterwards are their own: nothing
        here writes back to Step1 or to the other downstream step.
        """
        scope = self._DISPLAY_SCOPES.get(step, "")
        if step not in self._DOWNSTREAM_STEPS or not scope:
            return False
        state = getattr(self._display, "state", None)
        fusion = getattr(self._display, "fusion", None)
        if state is None or fusion is None or not hasattr(state, "using_scope"):
            return False
        enabled = self._committed_enabled_channels()
        if enabled is None:
            # Nothing committed yet: there is no answer to seed FROM, and
            # inventing one from the draft or from Step0 is what this rule
            # exists to prevent.
            return False
        stamp = fusion.committed_hash()
        seeded = getattr(self, "_downstream_seed_stamp", None)
        if seeded is None:
            seeded = self._downstream_seed_stamp = {}
        if seeded.get(scope) == stamp:
            return False
        channels = list(state.channel_order())
        if not channels:
            # A window whose channel universe never reached the shared state
            # (a page driven on its own): seed what is known instead of
            # nothing.
            channels = sorted(set(state.display_visibility()) | set(enabled))
        with state.using_scope(scope):
            for channel in channels:
                state.set_display_visible(channel, channel in enabled,
                                          origin=f"seed-{scope}")
        seeded[scope] = stamp
        print(f"[Step{step}] display seeded from committed {stamp[:12]}")
        return True

    def _on_regions_selection(self, channel):
        if self.__dict__.get("_current_step") == self.REGIONS_STEP and channel:
            self._display.focus_intensity(channel)

    def _style_regions_channels_header(self):
        """Regions' header row exactly as Step1's / Step3's (§13.7, §13.9):
        `Show all` as wide as Step0's `Method ▾`, then `Intensity…` in
        Step0's own stylesheet, with Step0's row insets and spacing and
        Step1's rule under the row."""
        page = self._regions
        head = getattr(page, "channels_head", None)
        box = getattr(page, "channels_box_layout", None)
        if head is None or box is None:
            return False
        theme.adopt(page.btn_intensity, self._step0._btn_intensity_window)
        page.btn_intensity.setToolTip(self._btn_step1_intensity.toolTip())
        # `Show all` (§13.9): the dock's own sweep -- in Regions the dock is in
        # its display-only step, so it ticks Regions' own scope and nothing
        # of Step1's; a plain toggle, as Step1's / Step3's are
        show_all = _WidthMatchedCheckBox("Show all", self._step0._method_all)
        show_all.setStyleSheet(self._step0._cb_all.styleSheet())
        show_all.setToolTip("Tick or untick every marker channel here -- display only: "
                            "Step1's ticks and fusion are not touched.")
        show_all.toggled.connect(lambda on: self._channel_dock.set_all_visible(bool(on)))
        head.insertWidget(0, show_all)
        s0_host = self._step0._channels_host
        s0 = s0_host.getContentsMargins()
        bm = box.getContentsMargins()
        head.setContentsMargins(s0[0] - bm[0], s0[1] - bm[1], s0[2] - bm[2], 0)
        head.setSpacing(s0_host.itemAt(0).layout().spacing())
        rule = QtWidgets.QFrame()
        rule.setFrameShape(QtWidgets.QFrame.HLine)
        rule.setStyleSheet("color:#333;")
        box.insertWidget(box.indexOf(head) + 1 if box.indexOf(head) >= 0 else 1, rule)
        self._regions_cb_all = show_all
        return True

    def _seed_regions_scope(self):
        """Regions' own ticks start as Step1's CURRENT ones -- once per
        dataset (§13): copied explicitly from Step1's scope over whatever
        `set_scope` materialised; afterwards they are Regions' own and never
        written back."""
        state = getattr(self._display, "state", None)
        if state is None or not hasattr(state, "using_scope"):
            return False
        ident = state.identity() if hasattr(state, "identity") else None
        if self.__dict__.get("_regions_seeded_for", object()) == ident:
            return False
        step1 = self._DISPLAY_SCOPES.get(1, "")
        with state.using_scope(step1):
            visibility = dict(state.display_visibility())
            selection = state.selected_channel()
        regions = self._DISPLAY_SCOPES.get(self.REGIONS_STEP, "")
        with state.using_scope(regions):
            for channel in list(state.channel_order() or visibility):
                state.set_display_visible(channel, bool(visibility.get(channel)), origin="seed-regions")
            if selection:
                state.set_selected_channel(selection, origin="seed-regions")
        self._regions_seeded_for = ident
        print("[Regions] channel ticks seeded from Step1's (display only from here on)")
        return True

    def _display_scope_is_step1(self):
        """Step1's answers, or the SHARED pair -- see
        `Step0Page._display_scope_is_mine` for why "" counts."""
        state = getattr(self._display, "state", None)
        scope = getattr(state, "scope", None)
        if scope is None:
            return True
        return scope() in ("", self._DISPLAY_SCOPES.get(1, ""))

    @_perf("switch.resync_step1_display")
    def _resync_step1_display_from_state(self, pixels=True):
        """Redraw Step1 from ITS OWN display answers, once.

        The mirror image of `Step0Page.resync_display_from_state`: while
        another step was up, Step1 ignored every tick and selection notice on
        purpose, so entering it replays its own -- the panel's rows, the
        channels the picture needs, and one redraw. Reads only.

        `pixels=False` (block A9-O3-6, P2'): the panel's rows only; the step
        change replays the pixel half (`_resync_step1_pixels`) AFTER the
        whole-slide viewer has followed the step, so a viewer that opens
        covers the old patch picture before it is composed for nobody.
        """
        state = getattr(self._display, "state", None)
        if state is None or self.loader is None:
            return
        panel = getattr(self, "config", None)
        if panel is not None:
            adopt = getattr(panel, "_adopt_shared_selection", None)
            if adopt is not None:
                adopt(state.selected_channel(), force=True)
        if pixels:
            self._resync_step1_pixels()

    def _resync_step1_pixels(self):
        """The pixel half of the Step1 catch-up: the channels the old patch
        picture needs, and its one redraw. Both refuse on their own while
        the whole-slide viewer is the picture."""
        if getattr(self._display, "state", None) is None or self.loader is None:
            return
        self._ensure_channels_cached(self._preview_patch_idx)
        self._refresh_patch_preview(reset_view=False)

    def _trace_step1_entry_picture(self):
        if not perf_trace.enabled() or self._current_step != 1:
            return
        mount = getattr(self, "_step1_mount", None)
        if mount is None:
            perf_trace.mark("step1.entry.picture", backend="no-mount")
            return
        binding = mount.gpu_binding
        layer = mount.gpu_layer
        if binding is None:
            perf_trace.mark("step1.entry.picture", backend=mount.backend,
                            reason=mount.gpu_status().get("reason", ""))
            return
        stats = binding.stats()
        history = binding.descriptor_history
        descriptor = history[-1][0] if history else None
        display = history[-1][1] if history else None
        perf_trace.mark(
            "step1.entry.picture", backend=mount.backend,
            layer_visible=bool(layer and layer.isVisible()),
            layer_size=f"{layer.width()}x{layer.height()}" if layer else "",
            drawn=",".join(source.channel for source in descriptor.channels)
                  if descriptor else "",
            requested=stats["requests"], accepted=stats["accepted_results"],
            coarse=",".join(stats["coarse_channels"]),
            fine=",".join(stats["fine_channels"]),
            pending=",".join(stats["coarse_pending"]),
            weights=str(display.weights) if display else "",
            mappings=",".join(display.mappings) if display else "",
            error=stats["last_error"] or "")

    def _hold_step1_channel_floor(self):
        """ONE floor for every framed page's channel column (block A1b S2).

        The hard floor (`step_frame.CHANNEL_COLUMN_HARD_FLOOR`), the same on
        every page and nothing else (user ruling 2026-10-08, block A9-W1):
        a column narrower than its content keeps its content's layout and is
        cut at its right edge -- header row, rows, scroll bar and bottom
        button alike -- and widening the column shows it again. The floor
        used to be the widest page's content minimum, so a page could not be
        dragged narrower than another page's content.
        """
        for split in self._channel_column_frame_splitters():
            step_frame.release_column_floor(split)
        # ...and the content keeps its layout: every page's panel holds ONE
        # content width (the widest of their own minimums), so a column
        # narrower than it covers it from the right edge instead of
        # squeezing it, and the covered layout is the same on every page.
        step0 = getattr(self, "_step0", None)
        step2 = getattr(self, "_step2", None)
        step3 = getattr(self, "_step3", None)
        regions = self.__dict__.get("_regions")
        step_frame.hold_content_width(
            (getattr(step0, "left_panel", lambda: None)(),
             getattr(self, "_step1_left_panel", None),
             getattr(step2, "left_panel", lambda: None)(),
             getattr(step3, "left_panel", lambda: None)(),
             getattr(regions, "left_panel", lambda: None)()))     # §13.10: as Step1's

    def _match_step1_bottom_bar(self):
        """The save slot as tall as Step0's Per-Channel Decision frame, and
        `Save Fusion Settings` as tall as that frame's BORDER."""
        box = getattr(self._step0, "_decision_box", None)
        button = getattr(self, "_btn_save_fusion_settings", None)
        slot = getattr(self, "_step1_save_slot", None)
        if box is None or button is None or slot is None:
            return
        if not box.testAttribute(Qt.WA_Resized):
            box.resize(box.sizeHint())
        frame = groupbox_frame_rect(box)
        # The border's bottom edge is the frame's last row: the slot keeps
        # whatever the frame leaves under it, so the button lands on it.
        under = box.height() - (frame.y() + frame.height())
        if slot.height() != box.height() or slot.minimumHeight() != box.height():
            slot.setFixedHeight(box.height())
        # No +1 any more (block A1b S2): Step0's row is in its frame's bottom
        # slot too, not inside a tab pane, so the two rows share one line.
        slot.layout().setContentsMargins(0, 0, 0, max(0, under))
        if button.height() != frame.height() or button.minimumHeight() != frame.height():
            button.setFixedHeight(frame.height())
        self._follow_step1_channels_box()

    def _follow_step1_channels_box(self):
        """`Save Fusion Settings` exactly under the Channels frame: its left
        edge and its width, whatever the column's handle does."""
        box = getattr(self, "_step1_channels_box", None)
        button = getattr(self, "_btn_save_fusion_settings", None)
        bar = getattr(self, "_step1_bottom_bar", None)
        page = getattr(self, "_step1_page_widget", None)
        if box is None or button is None or bar is None or page is None:
            return
        if button.width() != box.width() or button.minimumWidth() != box.width():
            button.setFixedWidth(box.width())
        inset = box.mapTo(page, QtCore.QPoint(0, 0)).x() - page.layout().contentsMargins().left()
        margins = bar.contentsMargins()
        if margins.left() != max(0, inset):
            bar.setContentsMargins(max(0, inset), margins.top(), margins.right(),
                                   margins.bottom())

    @_perf("switch.set_step_active")
    def _set_step_active(self, active):
        # After `_current_step` moves below, the sinks refuse the left
        # step's notices: a hidden viewer cannot write the camera owner.
        previous = getattr(self, "_current_step", None)
        if previous is not None and previous != active:
            # (block A7: the step being left is NOT read -- the owner already
            # holds where the user is)
            # AFTER the switch (user ruling 2026-11-03): the drafts are
            # written once the new step is on screen, not while the user
            # waits for it -- several session writes, each flushed to disk,
            # took 0.3-1 s on an HDD.
            self._queue_rm_save_view(active)
        self._current_step = active
        self.__dict__.setdefault("_steps_entered", set()).add(active)
        if active == 1 and self.__dict__.get("_fusion_state_owed"):
            self._queue_fusion_settings_state()
        if active == 1 and previous != 1 and self.__dict__.get("_preseg_run") is not None:
            # F4-2: back in Step1 (perhaps after a Regions Save): the
            # results summary says so
            QTimer.singleShot(0, self._refresh_preseg_results)
        # FIRST, so everything below reads this step's own answers. Silent:
        # it writes no owner field and starts no save -- see
        # `ChannelDisplayState.set_scope`.
        state = getattr(self._display, "state", None)
        scope_moved = False
        resync_step1_pixels = False
        if state is not None and hasattr(state, "set_scope"):
            scope_moved = state.set_scope(self._DISPLAY_SCOPES.get(active, ""),
                                          origin=f"step{active}")
        if scope_moved:
            # BEFORE the page catches up: a downstream step opening for the
            # first time after a commit takes its ticks from that commit.
            self._seed_downstream_scope(active)
            if active == self.REGIONS_STEP:
                self._seed_regions_scope()
            if self.REGIONS_STEP in (active, previous):
                # §13.6: set_scope announces no selection change, so an open
                # Intensity window is pointed at THIS step's current channel
                # (no selection written, no save scheduled)
                self._display.focus_intensity(state.selected_channel())
            # THE PAGE CATCHES UP ONCE. Its consumers ignored every notice
            # made while another step was on screen, so entering it replays
            # its own answers -- rows, layer switches, current channel and the
            # channels the picture needs. Reads only: no tick, no weight, no
            # save comes out of a step change.
            if active == 0:
                resync = getattr(self._step0, "resync_display_from_state", None)
                if resync is not None:
                    resync()
            elif self._DISPLAY_SCOPES.get(active) == self._DISPLAY_SCOPES.get(1):
                # Step1 OR Step3 (block 2b): whichever of them brings Step1's
                # scope back, Step1's consumers catch up with what moved
                # while another scope was on screen.
                self._resync_step1_display_from_state(pixels=False)
                resync_step1_pixels = True
        # THE WHOLE-SLIDE VIEWER follows the step whether or not the scope
        # moved: a return to Step1 with the same scope still has to compose
        # what changed while it was away.
        with perf_trace.span("step1.entry.viewer", step=active):
            self._step1_whole_slide_step_changed(active)
        if resync_step1_pixels:
            # Block A9-O3-6 (P2'): after the viewer followed the step. Open,
            # it is the picture and this composes nothing; refused, the old
            # patch view is back and is drawn exactly as before.
            if active == 1 and not self._step1_whole_slide_active():
                self._legacy_preview_owed = False
            self._resync_step1_pixels()
        elif active == 1 and not self._step1_whole_slide_active():
            self._repay_legacy_preview()
        if active == 1 and perf_trace.enabled():
            # A successful mount is not proof that a visible channel reached
            # the GPU. Sample after the event loop has had time to deliver
            # tile results; this is diagnostic only and is off by default.
            QTimer.singleShot(1500, self._trace_step1_entry_picture)
        # ...and the step being entered goes to where the user was, on the
        # viewer that is now on screen. Only this one: the other viewer is
        # hidden, and nothing here touches it.
        if active in (0, 1, 2, 3, self.REGIONS_STEP):
            with perf_trace.span("step1.entry.camera", step=active):
                self._apply_owner_camera_to(active)
        # THE ONE public channel dock follows the step by switching its
        # ACCESSORY -- Step0's correction combo, Step1's participation box --
        # and by nothing else. No rebuild, no reparent, no row factory swap:
        # the dock and every row are the same objects in every step.
        dock = getattr(self, "_channel_dock", None)
        if dock is not None:
            with perf_trace.span("step1.entry.dock_set_step", step=active):
                # Step3's rows are Step1's rows (block 2b): the tick is the
                # fusion command and the weight is editable there too.
                # Regions' rows are display-only, like Step2's (§13).
                dock.set_step(1 if active == 3 else 2 if active == self.REGIONS_STEP else active)
            with perf_trace.span("step1.entry.dock_mount", step=active):
                self._mount_channels_dock(active)
        # The ONE place the shared navigator's edit policy is decided.  Every
        # navigation path goes through here, so an already-open popup follows
        # the step immediately: no reopen, no extra click.
        self._apply_navigator_policy_for_step(active)
        # ...and the ONE place the Tissue Preview's render context changes.
        # An atomic transition: it bumps Block01's generation, so every queued
        # timer, pending revision and worker result belonging to the step
        # being left is structurally stale from this line on -- and then asks
        # the step being entered for its first frame, so the popup shows the
        # new step rather than the old one's last picture.
        # A step downstream of Step1 draws the ONE published spec -- so it
        # can be composed again when a colour, a display window or a weight
        # moves, and so a weight moved there is still that weight in Step3
        # and back in Step1. Nothing is copied at the transition; copying is
        # what made a downstream edit disappear on the next step change.
        with perf_trace.span("step1.entry.tissue_context", step=active):
            self._display.coordinator.set_active_context(
                self._STEP_CONTEXTS.get(active))
        # ...and the Intensity window's rights, from the same transition and
        # by the same rule: one window, one set of numbers, and what changes
        # with the step is only what may be edited.
        self._display.apply_intensity_policy()
        for lbl, step in ((self._step0_lbl, 0), (self._step1_lbl, 1), (self._step2_lbl, 2),
                          (self._step3_lbl, 3), (self._step4_lbl, 4),
                          (self.__dict__.get("_regions_lbl"), self.REGIONS_STEP)):
            if lbl is not None:
                theme.set_flag(lbl, "on", "1" if active == step else "0")
        self._update_next_button()
        if active == 1:
            self._match_step1_bottom_bar()
            # Once the page is laid out, so the chrome it measures is real.
            QTimer.singleShot(0, self._hold_step1_channel_floor)

    @staticmethod
    def _make_label(text, bold=False):
        lbl = QLabel(text)
        lbl.setAlignment(Qt.AlignCenter)
        style = "font-size:12px;color:#ddd;background:#1a1a1a;padding:4px;"
        if bold:
            style += "font-weight:bold;"
        lbl.setStyleSheet(style)
        return lbl

    @staticmethod
    def _patch_inside_roi_bbox(patch, roi):
        bbox = roi.get("bbox_fullres") if roi else None
        if not bbox or len(bbox) != 4:
            return True
        y0, y1, x0, x1 = [int(v) for v in patch]
        ry0, ry1, rx0, rx1 = [int(v) for v in bbox]
        return ry0 <= y0 and y1 <= ry1 and rx0 <= x0 and x1 <= rx1

    @staticmethod
    def _patches_from_records(items):
        """`Patch` objects, with ids, from persisted records or bare bboxes.

        A list from before stable ids gets P1..Pn by position -- the numbers
        it was shown with (plan block P)."""
        patches = [p for p in (patch_from_record(i) for i in items or []) if p is not None]
        return with_patch_ids(patches)[0]

    def _on_preseg_patch_delete(self, pid):
        """A tile's `×`: Step0 deletes, publishes, and Step1 follows."""
        page = self.__dict__.get("_step0")
        if page is not None and hasattr(page, "delete_patch"):
            page.delete_patch(int(pid))

    def _on_preseg_patches_delete(self, pids):
        """`Delete`: every ticked patch, through Step0, as one edit."""
        page = self.__dict__.get("_step0")
        if page is not None and hasattr(page, "delete_patches"):
            page.delete_patches([int(p) for p in pids])

    def _section_box(self, title, panel):
        """A titled frame round one part of the Pre-segmentation tab (user
        ruling 2026-09-25, design A): the look of the controls' own boxes,
        margins kept small so the column is no wider."""
        box = QtWidgets.QGroupBox(title)
        theme.role(box, "neutral_box")
        box.setStyleSheet(SECTION_BOX_QSS)
        box.setSizePolicy(QSizePolicy.Preferred, panel.sizePolicy().verticalPolicy())
        lay = QVBoxLayout(box)
        lay.setContentsMargins(3, 4, 3, 3)
        lay.setSpacing(0)
        lay.addWidget(panel)
        panel.section_box = box
        return box

    def _preseg_step1_dir(self):
        return (self.step0_output or {}).get("step1_dir") or OUTPUT_DIR

    def _preseg_runs_root(self):
        """Where pre-segmentation runs go: the workspace's runs/ (block RM
        §4), or the Step1 folder's presegmentation_runs/ without one."""
        roi = self._rm_roi_dir()
        if roi:
            return run_store.runs_dir(roi)
        return preseg_run.runs_dir(self._preseg_step1_dir())

    def _rm_current_correct_run(self):
        """The published correct run Step1 reads (the handoff's corrected
        product), or ""."""
        run_dir = os.path.dirname(self._corrected_zarr_path or "")
        if run_dir and run_store.kind_of(run_dir) == "correct" and run_store.is_done(run_dir):
            return run_dir
        return ""

    # ── the pre-segmentation run (plan block C, step 4) ─────────────────
    def _preseg_region(self, manifest, roi=None):
        """(roi record or None, bounds): the analysis ROI and the region a
        read window is cut to -- the ROI's bbox, or the whole slide."""
        roi = self._active_roi if roi is None else roi
        whole = (manifest or {}).get("analysis_region_type") == "full_wsi" or not roi
        if whole:
            h, w = getattr(self.loader, "shape", (0, 0))
            return None, [0, int(h), 0, int(w)]
        bbox = [int(v) for v in roi.get("bbox_fullres") or []]
        return ({"bbox_fullres": bbox, "polygon_fullres": roi.get("polygon_fullres")}, bbox)

    def _preseg_source(self, roi=None, *, manifest=None, binding=None):
        """(pixel_key, source dict, manifest) for what Step1 holds now, or
        (None, None, None) when there is no handoff to be bound to."""
        if self._rois and roi is None and self._active_roi is None:
            return None, None, None
        ident = binding or self._settings_binding()
        if not ident:
            return None, None, None
        if manifest is None:
            try:
                with open(ident["manifest_path"], encoding="utf-8") as f:
                    manifest = json.load(f) or {}
            except (OSError, ValueError):
                return None, None, None
        target = roi if roi is not None else self._active_roi
        roi, _ = self._preseg_region(manifest, target)
        zpath = self._corrected_zarr_path or manifest.get("corrected_zarr_path") or ""
        target = ({} if manifest.get("analysis_region_type") == "full_wsi" else
                  target or {})
        roi_name = target.get("name") or manifest.get("active_roi") or None
        products = {ch: preseg_run.product_meta(open_corrected_channel_array(zpath, ch, roi_name))
                    for ch in (manifest.get("corrected_decisions") or {})}
        channels = self.loader.channel_names() if self.loader is not None else []
        identity = preseg_run.pixel_identity(manifest, roi, channels, products)
        key = preseg_run.pixel_key(identity)
        source = {"pixel_key": key, "pixel_identity": identity,
                  "correct_run": ident.get("correct_run"),
                  "manifest_path": ident.get("manifest_path"),
                  "raw_ome_path": ident.get("raw_ome_path"),
                  "workspace_dir": self._rm_roi_dir()}
        return key, source, manifest

    def _patches_are_saved(self, title, action):
        """May `action` (`Run`, `Save plan`) read the patches now? True once
        Step0's edits are on disk and in this window's list. Otherwise False:
        `action` is called when they are (150 ms, at most 40 times, as
        `_handoff_ready`), or a message says that nothing was started.
        Leaving the page it was clicked on cancels it."""
        page = self.__dict__.get("_step0")
        ready = getattr(page, "geometry_ready_for_consumers", None)
        if ready is None:
            return True

        def dataset():
            return self._dataset_gen_seen, getattr(page, "_dataset_gen", None)

        def state():
            blocked = page.geometry_blocked_reason()
            if blocked == "no_published_handoff":
                return "saved"                 # nothing to write to before Step0's Save, nothing to wait for
            if blocked:
                return "failed"
            if not ready():
                return "waiting"
            if page.geometry_persist_state() == "idle":
                return "saved"                 # nothing was edited
            # The writer may be done before its queued signal has brought the
            # patches here.
            there = self._patches_from_records(page._standard_patches(page._standard_rois()))
            return "saved" if same_patches(self._workspace_patches(there), self._all_patches) else "waiting"

        waits, asked = self.__dict__.setdefault("_patch_save_waits", {}), dataset()
        step = self._current_step
        if waits.get(title) == asked:
            return False                       # clicked again while waiting

        def check(tries):
            if tries and (waits.get(title) != asked or dataset() != asked or self._update_closing):
                if waits.get(title) == asked:
                    del waits[title]
                return False
            now = state()
            if now != "failed" and self._current_step != step:     # a failed save itself goes back to Step0
                del waits[title]
                return False
            if now == "waiting" and tries < 40:
                waits[title] = asked
                QTimer.singleShot(150, lambda: check(tries + 1))
                return False
            waits.pop(title, None)
            if now != "saved":
                QMessageBox.warning(self, title, "The new patch positions could not be saved; "
                                                 "nothing was started.")
                return False
            if tries:
                action()
            return True
        return check(0)

    def _on_preseg_run(self):
        job = self._preseg_job
        if job is not None and job.is_running():
            return
        if not self._patches_are_saved("Run", self._on_preseg_run):
            return False
        methods = self._preseg_methods.methods()
        ticked = set(self._preseg_patches.selected_ids())
        patches = [{"id": _patch_id_of(p), "name": self._patch_label(i),
                    "bbox": [int(v) for v in p]}
                   for i, p in enumerate(self._all_patches) if _patch_id_of(p) in ticked]
        multi = len(self._rois) > 1
        if multi:
            for patch in patches:
                index = Step0Page._patch_roi_index(patch["bbox"], self._rois)
                if index is None or not self._patch_inside_roi_bbox(patch["bbox"], self._rois[index]):
                    return False
                patch["region_id"] = self._roi_id(self._rois[index])
        if not methods or not patches:
            QMessageBox.information(self, "Run", "Tick at least one patch and add a method first.")
            return False
        snapshot = self._committed_fusion_settings()
        if not snapshot:
            QMessageBox.warning(self, "Run", "Save the Fusion settings first: a run uses the "
                                "saved settings, not the ones being edited.")
            return False
        try:
            preseg_input.check_fusion(snapshot)
        except preseg_input.InputRefused as exc:
            QMessageBox.warning(self, "Run", f"Cannot run: {exc}.")
            return False
        used = {p.get("region_id") for p in patches}
        first_roi = (next(r for r in self._rois if self._roi_id(r) in used) if multi else
                     self._active_roi or (self._rois[0] if self._rois else None))
        key, source, manifest = self._preseg_source(first_roi)
        if key is None or self.loader is None:
            QMessageBox.warning(self, "Run", "There is no Step0 result to run on.")
            return False
        # F4-2: the Regions result frozen now, one snapshot per input kind
        # (the exclusions that stop segmentation depend on the channels read).
        roi0, _ = self._preseg_region(manifest, first_roi)
        regions, why = (None, "") if multi else self._preseg_regions(methods, snapshot, roi0)
        if why:
            QMessageBox.warning(self, "Run", f"Cannot run: {why}.")
            return False
        rois = {}
        if multi:
            regions_input = {}
            for target_roi in self._rois:
                rid = self._roi_id(target_roi)
                if rid not in used:
                    continue
                if target_roi is first_roi:
                    rkey, rsource = key, source
                else:
                    rkey, rsource, _ = self._preseg_source(target_roi, manifest=manifest, binding=source)
                roi, bounds = self._preseg_region(manifest, target_roi)
                rregions, why = self._preseg_regions(methods, snapshot, roi, shared=regions_input)
                if why:
                    QMessageBox.warning(self, "Run", f"Cannot run on ROI “{target_roi.get('name', '')}”: {why}.")
                    return False
                if rkey is None:
                    return False
                rois[rid] = {"name": target_roi.get("name"), "roi": roi, "bounds": bounds,
                             "source": rsource, "regions": rregions or {}}
        # Block PA-2: a finished result of the run on screen that nothing
        # has changed is kept (copied into the new run), not computed again.
        _, tasks = preseg_run.build_tasks("", methods, patches)
        reused = self._preseg_reusable(tasks, source, snapshot) if not multi else {}
        if multi and self._preseg_run:
            previous = self._preseg_run
            old_tasks = {t["task_id"]: t for t in previous.get("tasks") or []}
            current_run = {"rois": rois}
            for task in tasks:
                old = old_tasks.get(task["task_id"])
                rec = (self._preseg_records or {}).get(task["task_id"])
                identity = rois[task["region_id"]]["source"]["pixel_identity"]
                if (old and preseg_run.reusable(rec, task, identity, snapshot.get("hash"), PRESEG_HALO_PX)
                        and preseg_run.regions_identity(previous, old) == preseg_run.regions_identity(current_run, task)):
                    reused[task["task_id"]] = rec
        if not multi:
            prev_regions = {k: v["identity"] for k, v in ((self._preseg_run or {}).get("regions") or {}).items()}
            if prev_regions != {k: v["identity"] for k, v in (regions or {}).items()}:
                reused = {}                       # other Regions rules: the kept cells would differ
        prev = self._preseg_run
        if (prev is not None and len(reused) == len(tasks)
                and {t["task_id"] for t in tasks}
                == {t["task_id"] for t in prev.get("tasks") or []}):
            QMessageBox.information(self, "Run", "Every result is already up to date: "
                                    "nothing to run.")
            return False
        to_run = len(tasks) - len(reused)
        # Block RM (§3, §5): a preseg run in the workspace's runs/, its pixel
        # upstream the correct run Step1 reads.
        roi_dir = self._rm_roi_dir()
        new_dir = run_store.new_run(roi_dir, "preseg") if roi_dir else ""
        run_id = os.path.basename(new_dir) if new_dir else preseg_run.new_run_id()
        combos, tasks = preseg_run.build_tasks(run_id, methods, patches)
        if to_run > PRESEG_CONFIRM_TASKS:
            plan = f"{len(patches)} patches × {len(combos)} combinations"
            what = (f"{to_run} tasks to compute ({len(reused)} unchanged results are kept; "
                    f"the plan is {plan})" if reused else f"{to_run} tasks ({plan})")
            answer = QMessageBox.question(
                self, "Run", f"This run has {what} and may take a while. Run it?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                if new_dir:
                    run_store.discard(new_dir)
                return False
        roi, bounds = self._preseg_region(manifest, first_roi)
        if regions:
            from ..core.regions import analysis as RA
            rdir = new_dir or preseg_run.run_dir(self._preseg_runs_root(), run_id)
            for kind, snap in regions.items():
                pd_ = snap.pop("_workspace_dir", "")
                path = RA.save_snapshot(os.path.join(rdir, f"regions_{kind}.json"), snap)
                regions[kind] = {"identity": snap["identity"], "path": path, "cores": len(snap["cores"]),
                                 "workspace_dir": pd_,
                                 "omitted": len([o for o in snap["omitted"] if o["reason"] != "not_ticked"])}
            outside = self._patches_outside_regions(patches, path)
            if outside:
                print(f"[Step1] patches outside the selected cores (they will show no cells): {outside}")
        if multi:
            from ..core.regions import analysis as RA
            rdir = new_dir or preseg_run.run_dir(self._preseg_runs_root(), run_id)
            for rid, entry in rois.items():
                for kind, snap in list(entry["regions"].items()):
                    pd_ = snap.pop("_workspace_dir", "")
                    path = RA.save_snapshot(os.path.join(rdir, f"regions_{rid}_{kind}.json"), snap)
                    entry["regions"][kind] = {"identity": snap["identity"], "path": path,
                        "cores": len(snap["cores"]), "workspace_dir": pd_,
                        "omitted": len([o for o in snap["omitted"] if o["reason"] not in ("not_ticked", "outside_region")])}
                if entry["regions"]:
                    outside = self._patches_outside_regions([p for p in patches if p["region_id"] == rid], path)
                    if outside:
                        print(f"[Step1] patches outside the selected cores (they will show no cells): {outside}")
        run = {
            "run_id": run_id,
            "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "patches": patches, "combos": combos, "tasks": tasks,
            "fusion": copy.deepcopy(dict(
                {k: snapshot.get(k) for k in ("hash", "fusion_config", "display_mapping")},
                components=(snapshot.get("bound_to") or {}).get("components"))),
            "source": source, "halo_px": PRESEG_HALO_PX, "bounds": bounds, "roi": roi or {},
        }
        if regions:
            run["regions"] = regions
        if multi:
            run["rois"] = rois
            run.pop("roi", None)
            run.pop("bounds", None)
            run["source"] = {k: v for k, v in source.items() if k != "pixel_identity"}
            run["source"]["pixel_key"] = preseg_run.combined_pixel_key(
                {rid: entry["source"]["pixel_key"] for rid, entry in rois.items()})
        target = ({} if manifest.get("analysis_region_type") == "full_wsi" else
                  self._active_roi or (self._rois[0] if self._rois else {}))
        spec = {"ome_path": self.loader.filepath, "name_map": self.loader.name_map,
                "correction_config": self.loader.correction_config,
                "corrected_zarr_path": self._corrected_zarr_path,
                "corrected_decisions": dict(self._corrected_decisions or {}),
                "roi_name": target.get("name") or manifest.get("active_roi") or None,
                "roi_bbox": ((target.get("bbox_fullres") if target.get("name") else None)
                             or manifest.get("bbox_fullres") or bounds)}
        if new_dir:
            upstream = self._rm_current_correct_run()
            if upstream:
                run_store.write_inputs(new_dir, upstream)
            else:
                print("[Step1] pre-segmentation: the Step0 result is not a published "
                      "correct run; inputs.json not written")
        sig = self._preseg_sig
        job = PresegRunJob(self._preseg_runs_root(), run, lambda: open_loader(spec),
                           on_record=sig.record.emit,
                           # Block A6 G5: the answer names its run.
                           on_finished=lambda recs, rid=run_id: sig.finished.emit((rid, recs)),
                           **({"reused": reused} if reused else {}))
        self._preseg_job, self._preseg_run, self._preseg_records = job, run, {}
        self._start_results_for_run(combos)
        self._preseg_methods.set_running(True)
        self._preseg_methods.set_progress(f"Running: 0/{len(tasks)} tasks")
        current = None
        if multi:
            current = (run["source"]["pixel_key"], snapshot.get("hash"),
                       {rid: entry["source"]["pixel_identity"] for rid, entry in rois.items()},
                       (snapshot.get("bound_to") or {}).get("components"))
        self._refresh_preseg_results(current=current)
        print(f"[Step1] pre-segmentation run {run_id}: {len(tasks)} tasks"
              + (f", {len(reused)} kept from {prev['run_id']}" if reused else ""))
        job.start()
        return True

    def _preseg_regions(self, methods, fusion, roi, *, shared=None):
        """F4-2: ({input kind: frozen snapshot} or None, refusal). None and no
        refusal for a project without Regions (the old flow, unchanged); a
        TMA project must have saved Regions."""
        from ..core.regions import analysis as RA
        from ..core.regions import lock as RK
        from ..core.regions.document import RegionsError
        from ..core.tma.study import StudyError, load_study
        if not self._regions_files_present():
            return None, ""                       # no Regions here: the old flow, nothing read or written
        ctx = self._regions_context()
        pd, sid = ctx.get("workspace_dir"), ctx.get("slide_id")
        if not pd or not sid:
            return None, ""
        if shared is not None and "saved" in shared:
            study, saved = shared["study"], shared["saved"]
        else:
            try:
                study = load_study(pd)
            except StudyError:
                study = None
            if study is not None and study.get("slide_id") != sid:
                study = None
            try:
                saved = RK.load_saved(pd, sid)
            except (RegionsError, ValueError, OSError) as exc:
                return None, f"the Regions result cannot be read ({exc})"
            if shared is not None:
                shared.update(study=study, saved=saved)
        if saved is None:
            return (None, "this TMA project has no saved Regions result: Save in Regions first"
                    if study is not None else "")
        parent = ({"region_id": None, "bbox_fullres": roi["bbox_fullres"],
                   "polygon_fullres": roi.get("polygon_fullres")} if roi else None)
        fcfg = (fusion or {}).get("fusion_config") or {}
        out = {}
        for entry in methods:
            kind = preseg_input.INPUT_KIND[entry["method"]]
            if kind in out:
                continue
            try:
                out[kind] = RA.build_snapshot(pd, sid, preseg_input.seg_channels(entry["method"], fcfg),
                                              study=study, parent=parent, saved=saved)
                out[kind]["_workspace_dir"] = pd        # where it came from (not part of its identity)
            except RegionsError as exc:
                omitted = getattr(exc, "omitted", None)
                if omitted:
                    print("[Step1] ticked cores that cannot run: "
                          + "; ".join(f"{o['label']}: {RA.REASONS[o['reason']]}" for o in omitted))
                return None, str(exc)
        for snap in out.values():
            omitted = [o for o in snap["omitted"] if o["reason"] != "not_ticked"]
            if omitted:
                print("[Step1] ticked cores not run: "
                      + "; ".join(f"{o['label']}: {RA.REASONS[o['reason']]}" for o in omitted))
            break
        return out, ""

    def _regions_files_present(self):
        """Whether this project has a TMA study or a Regions Save at all
        (cheap: no slide is opened, nothing is registered)."""
        from ..core.regions import lock as RK
        from ..core.tma.study import study_path
        ctx = getattr(self, "step0_output", None) or {}
        from ..core import provenance as prov
        roi = str(ctx.get("roi_dir") or "")
        _project, ws = prov.find_workspace(roi) if roi else (None, None)
        if ws and os.path.realpath(ws) != os.path.realpath(roi):
            ws = None
        return bool(ws) and (os.path.isfile(RK.saved_path(ws)) or os.path.isfile(study_path(ws)))

    def _patches_outside_regions(self, patches, snapshot_path):
        """Names of the patches holding no selected-core pixel (reported,
        never removed or unticked)."""
        from ..core.regions import analysis as RA
        from ..core.regions.raster import AnalysisRaster
        r = AnalysisRaster(RA.load_snapshot(snapshot_path))
        return [p["name"] for p in patches if not r.has_core(tuple(int(v) for v in p["bbox"]))]

    def _preseg_regions_line(self, run):
        """The Regions part of the results summary (F4-2): what the run
        froze, and whether Regions was saved again since (the Save's content
        checksum against the one frozen -- an information line only)."""
        reg, frozen = (run or {}).get("regions"), None
        if run and "rois" in run:
            entries = [e for roi in run["rois"].values()
                       for e in (roi.get("regions") or {}).values()]
            if not entries:
                return ""
            selected, omitted = set(), set()
            try:
                for entry in entries:
                    # one read per file: `_json_field_by_stat` holds one value
                    cores, missing, frozen = MainWindow._json_field_by_stat(
                        self, entry["path"], lambda d: (
                            [(c.get("position_key") or c.get("uid")) for c in d.get("cores", [])],
                            [(c.get("position_key") or c.get("uid")) for c in d.get("omitted", [])
                             if c.get("reason") not in ("not_ticked", "outside_region")],
                            (d.get("regions") or {}).get("content_sha256")))
                    selected.update(k for k in cores if k is not None)
                    omitted.update(k for k in missing if k is not None)
                e = dict(entries[0], cores=len(selected), omitted=len(omitted - selected))
                reg = {"all": e}
            except (OSError, ValueError, KeyError, TypeError):
                return ""
        if not reg:
            return ""
        e = next(iter(reg.values()))
        text = f"Regions: {e['cores']} cores"
        if e["omitted"]:
            text += f", {e['omitted']} ticked not run (see the terminal)"
        try:
            from ..core.regions import lock as RK
            if frozen is None:
                frozen = MainWindow._json_field_by_stat(self, e["path"], lambda d: d["regions"]["content_sha256"])
            now = MainWindow._json_field_by_stat(self, RK.saved_path(e["workspace_dir"]),
                                                 lambda d: d.get("content_sha256"))
            if now != frozen:
                text += " · a newer Regions Save exists"
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return text

    def _json_field_by_stat(self, path, field):
        """`field(json of path)`, read again only when the file changed
        (path, size, mtime_ns) -- §12.2: the 1.8 MB regions.json was read on
        every Step1 entry for one checksum. For this information line only."""
        path = os.path.realpath(path)
        st = os.stat(path)
        key = (st.st_size, st.st_mtime_ns)
        held = self.__dict__.setdefault("_json_fields_by_stat", {})
        hit = held.get(path)
        if hit is not None and hit[0] == key:
            return hit[1]
        with open(path, encoding="utf-8") as f:
            value = field(json.load(f))
        held[path] = (key, value)
        return value

    def _random_patch_cores(self, roi=None):
        """F4-2: (selected-core polygons, exclusion polygons, refusal). A TMA
        project draws only inside its selected cores (within the active
        ROI); one whose Regions cannot give any is refused, never sent back
        to the whole tissue. (None, None, "") without Regions or for an ROI
        project -- the old rule."""
        from ..core.regions import analysis as RA
        from ..core.regions.document import RegionsError
        if not self._regions_files_present():
            return None, None, ""
        ctx = self._regions_context()
        pd, sid = ctx.get("workspace_dir"), ctx.get("slide_id")
        if not pd or not sid:
            return None, None, ""
        parent = ({"region_id": None, "bbox_fullres": roi["bbox_fullres"],
                   "polygon_fullres": roi.get("polygon_fullres")} if roi and roi.get("bbox_fullres") else None)
        try:
            snap = RA.build_snapshot(pd, sid, [], parent=parent)
        except RegionsError as exc:
            from ..core.regions import lock as RK
            from ..core.tma.study import StudyError, load_study
            try:
                study = load_study(pd)
                saved = RK.load_saved(pd, sid)
                tma = (RA.analysis_mode(saved["document"], study, parent) != "roi" if saved else
                       study is not None and study.get("slide_id") in (None, sid))
            except (StudyError, RegionsError, ValueError, OSError):
                tma = True
            return (None, None, f"Random patches go inside the selected cores, but {exc}." if tma else "")
        if not RA.has_cores(snap):
            return None, None, ""
        return ([[(float(x), float(y)) for x, y in c["polygon"]] for c in snap["cores"]],
                [[(float(x), float(y)) for x, y in e["polygon"]] for e in snap["exclusions"]], "")

    def _preseg_reusable(self, tasks, source, snapshot):
        """{task_id: record} of the run on screen that `tasks` may keep
        (block PA-2; only the current run is looked at -- ruling 2026-10-05)."""
        prev, records = self._preseg_run, self._preseg_records or {}
        if prev is None:
            return {}
        old_ws = (prev.get("source") or {}).get("workspace_dir")
        new_ws = (source or {}).get("workspace_dir")
        if not old_ws or not new_ws or os.path.realpath(old_ws) != os.path.realpath(new_ws):
            return {}
        identity = (source or {}).get("pixel_identity")
        fhash = (snapshot or {}).get("hash")
        return {t["task_id"]: records[t["task_id"]] for t in tasks
                if preseg_run.reusable(records.get(t["task_id"]), t, identity, fhash,
                                       PRESEG_HALO_PX)}

    def _on_preseg_stop(self):
        job = self._preseg_job
        if job is not None and job.is_running():
            job.stop()
            self._preseg_methods.set_progress("Stopping…")

    def _close_preseg_job(self):
        job = self.__dict__.get("_preseg_job")
        if job is not None:
            job.close()
        self._preseg_job = None
        methods = self.__dict__.get("_preseg_methods")
        if methods is not None:
            methods.set_running(False)

    def _on_preseg_record(self, rec):
        run = self._preseg_run
        if run is None or rec.get("run_id") != run.get("run_id"):
            return                               # a run that is no longer shown
        self._preseg_records[rec["task_id"]] = rec
        self._montage_sync_outlines()
        if self._preseg_job is not None and self._preseg_job.is_running():
            self._preseg_methods.set_progress(
                "Running: " + summary_line(self._preseg_records, len(run["tasks"])))
        # A result changes no source: over several ROIs their products are not
        # opened again for each one (a Save or a handoff refreshes by itself).
        self._refresh_preseg_results(current=self.__dict__.get("_preseg_shown_current") if "rois" in run else None)

    def _on_preseg_finished(self, answer):
        run_id, records = answer
        run = self._preseg_run
        if run is None or run.get("run_id") != run_id:
            # Block A6 G5: a late answer from a run that is no longer shown
            # must not clear the state of the one that is.
            print(f"[Step1] dropped the late end of pre-segmentation run {run_id}")
            return
        for tid, rec in (records or {}).items():
            if rec.get("run_id") == run.get("run_id"):
                self._preseg_records[tid] = rec
        self._preseg_job = None
        self._preseg_methods.set_running(False)
        self._preseg_methods.set_progress(
            "Finished: " + summary_line(self._preseg_records, len(run["tasks"])))
        self._refresh_preseg_results()
        self._schedule_step1_session_save()     # block RM §6: the finished run

    # ── the montage (plan block D) ───────────────────────────────────
    def _live_roi(self, geometry, rid=None):
        """The ROI that still has a frozen run's geometry (and id), or None."""
        def shape(roi):
            return ([int(v) for v in roi.get("bbox_fullres") or []],
                    [[float(v) for v in p] for p in roi.get("polygon_fullres") or []])
        want = shape(geometry or {})
        return next((r for r in self._rois if want[0] and shape(r) == want
                     and (rid is None or self._roi_id(r) == rid)), None)

    def _montage_patches(self):
        """A run's frozen patches; before any run, the ticked ones."""
        run = self._preseg_run
        if run is not None:
            patches = list(run.get("patches") or [])
            if "rois" in run:
                shown = {rid for rid, entry in run["rois"].items() if rid not in self._disabled_region_ids
                         and self._live_roi(entry.get("roi"), rid) is not None}
                return [p for p in patches if p.get("region_id") in shown]
            roi = self._live_roi(run.get("roi"))
            return [] if roi is not None and self._roi_id(roi) in self._disabled_region_ids else patches
        ticked = set(self._preseg_patches.selected_ids())
        patches = [{"id": _patch_id_of(p), "name": self._patch_label(i), "bbox": [int(v) for v in p]}
                   for i, p in enumerate(self._all_patches) if _patch_id_of(p) in ticked]
        if self._rois:
            patches = [p for p in patches if (idx := Step0Page._patch_roi_index(p["bbox"], self._rois)) is not None
                       and self._roi_id(self._rois[idx]) not in self._disabled_region_ids]
        return patches

    def _show_montage_patches(self):
        view = self.__dict__.get("_preseg_montage")
        if view is None:
            return False
        patches = self._montage_patches()
        if [tuple(p["bbox"]) for p in patches] == view.bboxes() and \
                [p.get("name") for p in patches] == [p.get("name") for p in view.layout_table.patches]:
            return False
        view.set_patches(patches)
        supply = self.__dict__.get("_preseg_montage_supply")
        if supply is not None:
            ticked = set(self._preseg_patches.selected_ids())
            keep = [p["bbox"] for p in self._preseg_run["patches"]] if self._preseg_run else \
                [p for p in self._all_patches if _patch_id_of(p) in ticked]      # a hidden ROI's too
            supply.forget_patches(keep)
        self._request_montage_images()
        return True

    def _montage_provider(self):
        mount = self.__dict__.get("_step1_mount")
        stack = getattr(getattr(mount, "host", None), "stack", None)
        return getattr(stack, "provider", None)

    def _montage_providers(self, raw, run):
        """{patch bbox: the provider of its own ROI's pixels}, hidden ROIs'
        too; an ROI whose source has not changed keeps its provider."""
        from .step1_viewer_host import Step1TileProvider
        from ..viewer.step1_source import Step1SourceTable
        if run is not None:
            pairs = [(p["bbox"], self._live_roi(run["rois"][p["region_id"]].get("roi"), p["region_id"]))
                     for p in run.get("patches") or []]
        else:
            ticked = set(self._preseg_patches.selected_ids())
            pairs = [(p, self._patch_owner(p)) for p in self._all_patches if _patch_id_of(p) in ticked]
        path = str(self._corrected_zarr_path or "")
        decisions = {str(k): str(v or "").strip().lower() for k, v in (self._corrected_decisions or {}).items()}
        held = {}
        for old in getattr(self._preseg_montage_supply, "providers", {}).values():
            table = old.source_table
            if old._raw is raw and table._path == path and table._decisions == decisions:
                held[table._roi_name, table._roi_bbox] = old
        out = {}
        for patch, roi in pairs:
            if roi is None:
                continue
            key = (roi.get("name") or "", tuple(int(v) for v in roi["bbox_fullres"]))
            if key not in held:
                held[key] = Step1TileProvider(raw, Step1SourceTable(
                    decisions=self._corrected_decisions, corrected_zarr_path=self._corrected_zarr_path,
                    roi_name=key[0], roi_bbox=key[1]))
            out[tuple(int(v) for v in patch)] = held[key]
        return out

    def _montage_supply(self):
        """The montage's supply, made when there is a provider to read from."""
        provider = self._montage_provider()
        run = self._preseg_run
        providers = None
        if provider is not None and ("rois" in run if run is not None else len(self._rois) > 1):
            raw, supply = getattr(provider, "_raw", provider), self._preseg_montage_supply
            providers = self._montage_providers(raw, run)
            if supply is not None and (getattr(supply.provider, "_raw", supply.provider) is not raw
                                       or any(supply.providers.get(k, v) is not v for k, v in providers.items())):
                self._close_montage_supply()
                supply = None
            provider = supply.provider if supply is not None else next(iter(providers.values()), provider)
        elif provider is not None and run is not None:
            from .step1_viewer_host import Step1TileProvider
            from ..viewer.step1_source import Step1SourceTable
            geometry = ((run.get("source") or {}).get("pixel_identity") or {}).get("roi") or run.get("roi") or {}
            bbox = geometry.get("bbox_fullres") or None
            roi = next((r for r in self._rois if list(r.get("bbox_fullres") or []) == list(bbox or [])
                          and [[float(v) for v in p] for p in (r.get("polygon_fullres") or [])]
                          == [[float(v) for v in p] for p in (geometry.get("polygon_fullres") or [])]), None)
            if bbox and roi is None:
                self._close_montage_supply()
                return None
            raw = getattr(provider, "_raw", provider)
            supply = self._preseg_montage_supply
            old = getattr(supply, "provider", None)
            table = getattr(old, "source_table", None)
            name = (roi or {}).get("name") or ""
            if (getattr(old, "_raw", None) is raw and table is not None
                    and table._roi_name == name and table._roi_bbox == (tuple(bbox) if bbox else None)
                    and table._path == str(self._corrected_zarr_path or "")
                    and table._decisions == {str(k): str(v or "").strip().lower() for k, v in (self._corrected_decisions or {}).items()}):
                provider = old
            else:
                table = Step1SourceTable(decisions=self._corrected_decisions,
                                         corrected_zarr_path=self._corrected_zarr_path,
                                         roi_name=name, roi_bbox=bbox)
                provider = Step1TileProvider(raw, table)
        supply = self._preseg_montage_supply
        if supply is not None and supply.provider is not provider:
            self._close_montage_supply()
            supply = None
        if supply is None and provider is not None:
            key = (self._preseg_current_for_run(run) if run is not None else self._preseg_current())[0]
            supply = MontageSupply(provider, key or "", parent=self, providers=providers)
            supply.composed.connect(self._on_montage_composed)
            supply.missing.connect(self._on_montage_missing)
            supply.finished.connect(self._on_montage_finished)
            supply.plane_ready.connect(self._on_montage_plane_ready)
            supply.outlines_ready.connect(self._on_montage_outlines)
            supply.path_ready.connect(self._on_montage_path)
            self._preseg_montage_supply = supply
            self._preseg_montage.set_downsamples(
                [provider.level_downsample(level) for level in range(provider.num_levels)])
            self._start_montage_gpu()
            QTimer.singleShot(0, self._montage_sync_outlines)
        if supply is not None and providers is not None:
            supply.set_providers(providers)
        return supply

    # ── outlines (block D step 2) ─────────────────────────────────────
    def _start_results_for_run(self, combos):
        """A new run: its boxes, and on the montage only its outlines -- the
        base images stay, the pixels have not changed."""
        self._preseg_results.set_combos(combos, outputs_of=lambda m: METHOD_OUTPUTS.get(m, ()))
        self._montage_outlined = {}
        supply = self.__dict__.get("_preseg_montage_supply")
        if supply is not None:
            supply.forget_outlines()
        self._preseg_montage.clear_outlines([c["combo_id"] for c in combos],
                                            self._preseg_results.styles())
        self._show_montage_patches()

    def _montage_sync_outlines(self):
        """Every result of the run on the montage: a failure or a finished
        record at once, a mask's outlines once they are extracted (in the
        supply's workers). Records that came while the montage had no supply
        are caught up here."""
        run, view = self._preseg_run, self.__dict__.get("_preseg_montage")
        supply = self.__dict__.get("_preseg_montage_supply")
        if run is None or view is None:
            return
        for tid, rec in list(self._preseg_records.items()):
            key = (run["run_id"], tid)
            if key in self._montage_outlined:
                continue
            if rec.get("status") != "ok":
                self._montage_outlined[key] = {}
                view.set_result(rec["combo_id"], rec["patch_bbox"], rec.get("status"), 0)
                continue
            if supply is None:
                continue                          # when the montage is shown
            self._montage_outlined[key] = {}
            for kind in ("cell", "nucleus"):
                out = rec.get(kind) or {}
                if out.get("status") == "ok" and out.get("path"):
                    supply.request_outlines(key + (kind,), out["path"])
            self._montage_show_record(key)

    def _on_montage_outlines(self, key):
        supply = self._preseg_montage_supply
        run = self._preseg_run
        if supply is None or run is None or key[0] != run["run_id"]:
            return                                # another run's
        _polys, _count, median_d = supply.outlines.get(key, ([], 0, 0.0))
        # the view holds the key and the size; its paths are built in the
        # supply at the detail the zoom needs, as the view asks for them
        self._montage_outlined.setdefault(key[:2], {})[key[2]] = {"key": key,
                                                                  "median_d": median_d}
        self._montage_show_record(key[:2])

    def _on_montage_paths_wanted(self, wanted):
        supply = self.__dict__.get("_preseg_montage_supply")
        if supply is None:
            return
        for key, bucket in wanted:
            supply.request_path(key, bucket)

    def _on_montage_path(self, key, bucket):
        supply = self._preseg_montage_supply
        run = self._preseg_run
        if supply is None or run is None or key[0] != run["run_id"]:
            return
        rec = self._preseg_records.get(key[1])
        path = supply.paths.get((key, bucket))
        if rec is not None and path is not None:
            self._preseg_montage.set_path(rec["combo_id"], rec["patch_bbox"], key[2], bucket, path)

    def _montage_show_record(self, key):
        rec = self._preseg_records.get(key[1])
        if rec is None:
            return
        got = self._montage_outlined.get(key, {})
        main = rec.get("cell") if (rec.get("cell") or {}).get("status") == "ok" else rec.get("nucleus")
        self._preseg_montage.set_result(rec["combo_id"], rec["patch_bbox"], "ok",
                                        int((main or {}).get("count") or 0),
                                        cell=got.get("cell"), nucleus=got.get("nucleus"))

    # ── the GPU picture: Step1's own layer (user ruling, 2026-09-25) ───────
    def _start_montage_gpu(self):
        """Put Step1's GPU layer over the montage's canvas, or say why not and
        keep the CPU picture -- the viewer's mount does the same."""
        view = self._preseg_montage
        layer, reason = montage_gpu.build_layer(view, self.__dict__.get("_montage_gpu_factory"))
        if layer is None:
            self._montage_gpu_layer = None
            self._montage_backend = "cpu"
            print(f"[Montage] GPU layer unavailable, using the CPU picture instead: {reason}")
            view.show_images(True)
            return False
        self._montage_gpu_layer = layer
        self._montage_backend = "gpu"
        view.show_images(False)
        view.keep_overlay_on_top()
        view.vb.sigRangeChanged.connect(self._on_montage_camera)
        self._montage_camera_connected = view
        return True

    def _stop_montage_gpu(self):
        layer = self.__dict__.get("_montage_gpu_layer")
        self._montage_gpu_layer = None
        self._montage_backend = None
        self._montage_plan = ([], [])
        view = self.__dict__.get("_preseg_montage")
        # only a connection that was made (backlog 23: a montage that never
        # had the GPU layer printed PySide6's "Failed to disconnect" warning)
        connected, self._montage_camera_connected = self.__dict__.get("_montage_camera_connected"), None
        if connected is not None:
            try:
                connected.vb.sigRangeChanged.disconnect(self._on_montage_camera)
            except (TypeError, RuntimeError):
                pass
        if view is not None:
            view.show_images(True)
        if layer is not None:
            try:
                layer.dispose()                       # its GL names and textures
            except Exception as exc:  # noqa: BLE001 -- closing anyway
                print(f"[Montage] GPU layer dispose: {exc}")
            layer.hide()
            layer.setParent(None)
            layer.deleteLater()

    def _on_montage_camera(self, *_a):
        """A pan or a zoom: the picture follows at once from what is on the
        card; the fine planes follow at most every CAMERA_PLAN_MS."""
        if self._montage_backend != "gpu":
            return
        self._submit_montage_gpu()
        timer = self._montage_camera_timer
        if not timer.isActive():
            timer.start()

    def _plan_montage_gpu(self):
        view, supply = self._preseg_montage, self._preseg_montage_supply
        provider = supply.provider
        level, _stride = view.wanted()
        (x0, x1), (y0, y1) = view.vb.viewRange()
        coarse, fine = montage_gpu.plan_planes(
            view.layout_table.patches, view.layout_table.rects, (x0, x1, y0, y1), level,
            _montage_spec_channels(self._montage_spec()), supply.pixel_key,
            view._downsamples, provider.level_downsample_yx)
        self._montage_plan = (coarse, fine)
        supply.request_planes(coarse + fine)
        return coarse, fine

    def _on_montage_plane_ready(self, generation):
        """A plane arrived: draw it -- coalesced, one submission per event
        loop turn however many arrive together."""
        if not self._montage_submit_pending:
            self._montage_submit_pending = True
            QTimer.singleShot(0, self._submit_montage_gpu)

    def _submit_montage_gpu(self):
        self._montage_submit_pending = False
        layer, view = self.__dict__.get("_montage_gpu_layer"), self._preseg_montage
        supply = self.__dict__.get("_preseg_montage_supply")
        if layer is None or supply is None or not view.isVisible():
            return False
        coarse, fine = self._montage_plan
        arrived = {}
        for spec in coarse + fine:
            values = supply.plane(spec)
            if values is not None:
                arrived[spec.identity] = values
        try:
            result = layer.submit(montage_gpu.source_descriptor(coarse, fine, arrived),
                                  montage_gpu.display_snapshot(self._montage_spec()),
                                  montage_gpu.viewport_snapshot(view, layer))
        except Exception as exc:  # noqa: BLE001 -- said; the CPU picture takes over
            print(f"[Montage] GPU submission failed, using the CPU picture instead: {exc}")
            self._stop_montage_gpu()
            self._request_montage_images()
            return False
        view.keep_overlay_on_top()
        missing = list(result.get("missing_windows") or ())
        if missing:
            self._on_montage_missing(missing)
        return True

    @_perf("switch.close_montage_supply")
    def _close_montage_supply(self):
        supply = self.__dict__.get("_preseg_montage_supply")
        if supply is not None:
            # A hidden ROI's outlines were never drawn and go with the supply:
            # they are extracted again with the next one.
            laid_out = set(self._preseg_montage.bboxes())
            for key in list(self._montage_outlined):
                rec = self._preseg_records.get(key[1])
                if rec is not None and tuple(int(v) for v in rec["patch_bbox"]) not in laid_out:
                    del self._montage_outlined[key]
            for img in self._preseg_montage._images:
                img.clear()                       # nor may its old pictures show again
            try:
                supply.composed.disconnect(self._on_montage_composed)
                supply.missing.disconnect(self._on_montage_missing)
                supply.finished.disconnect(self._on_montage_finished)
            except (TypeError, RuntimeError):
                pass
            supply.close()
        self._stop_montage_gpu()
        self._preseg_montage_supply = None
        self._montage_inflight = None
        self._montage_dirty = False

    def _montage_spec(self):
        """The viewer's spec (`build_spec`), with the montage's own Fusion-mode
        choices applied to a COPY: the fusion signal and / or the nucleus left
        out of this picture. Nothing is written back to the model."""
        mode = step1_draft_spec.MODE_FUSION if self._step1_preview_mode == STEP1_PREVIEW_FUSION \
            else step1_draft_spec.MODE_OVERLAY
        spec = step1_draft_spec.build_spec(self._display.fusion, self._display.state, mode,
                                           scope=step1_draft_spec.STEP1_SCOPE)
        run = self.__dict__.get("_preseg_run")
        if run is not None:
            frozen = (run.get("fusion") or {}).get("display_mapping") or {}
            if frozen:
                spec["mappings"] = {ch: (float(p["min"]), float(p["max"]), float(p.get("gamma", 1.0)))
                                    for ch, p in frozen.items()
                                    if isinstance(p, dict) and "min" in p and "max" in p}
        return self._montage_layers(spec)

    def _montage_layers(self, spec):
        view = self.__dict__.get("_preseg_montage")
        if view is None or spec.get("mode") != step1_draft_spec.MODE_FUSION:
            return spec
        nucleus = spec.get("nucleus") or ("", 0.0)
        view.set_nucleus_name(nucleus[0] or "Nucleus")
        show_fusion, show_nucleus = view.shown_layers()
        spec = dict(spec)
        if not show_fusion:
            spec["groups"] = {}
        if not show_nucleus:
            spec["nucleus"] = ("", 0.0)
        return spec

    def _request_montage_images(self, interactive=False):
        """Draw what the montage shows -- only while it is on screen.

        GPU: plan the planes, ask for the missing ones, and submit now with
        what is on the card. CPU (no GPU layer): compose at full resolution,
        one frame at a time -- no half-resolution step, which shimmered."""
        view = self.__dict__.get("_preseg_montage")
        if view is None or self._current_step != 1 or not view.isVisible() or not view.bboxes():
            return False
        supply = self._montage_supply()
        if supply is None:
            return False
        if self._montage_backend == "gpu":
            self._plan_montage_gpu()
            return self._submit_montage_gpu()
        need = view.bboxes_by_need()
        if not need:
            return False
        level, stride = view.wanted()
        self._montage_dirty = False
        self._montage_inflight = supply.request(need, level, self._montage_spec(), stride=stride,
                                                log=not interactive)
        return True

    def _schedule_montage(self):
        """A tick, a colour, a window, the draft or the mode moved."""
        view = self.__dict__.get("_preseg_montage")
        if view is None or self._current_step != 1 or not view.isVisible():
            return
        timer = self.__dict__.get("_montage_timer")
        if timer is None:
            return
        supply = self.__dict__.get("_preseg_montage_supply")
        if self._montage_backend == "gpu":
            # A new uniform, not a new image: the layer redraws from the planes
            # on the card at once (a new channel's planes are asked for).
            self._request_montage_images()
            return
        if supply is not None:
            supply.forget_composites()            # the channel blocks still hold
        timer.start()                             # the CPU picture once still
        if self._montage_inflight is not None:
            self._montage_dirty = True            # drawn when this frame is up
        else:
            self._request_montage_images(interactive=True)

    def _on_montage_finished(self, generation):
        supply = self._preseg_montage_supply
        if supply is None or generation != supply.generation:
            return
        self._montage_inflight = None
        if self._montage_dirty:
            self._request_montage_images(interactive=True)

    def _on_montage_composed(self, bbox, level, rgba, generation):
        supply = self._preseg_montage_supply
        if supply is None or generation != supply.generation:
            return                                 # late: a newer request stands
        self._preseg_montage.set_image(bbox, rgba)

    def _on_montage_missing(self, channels):
        for ch in channels or []:
            try:
                self._display.request_mapping_seed(ch)
            except Exception as exc:  # noqa: BLE001 -- the next mapping_changed redraws
                print(f"[Montage] no display window for {ch} yet: {exc}")

    def _preseg_current(self):
        """(pixel_key, committed fusion hash, structured pixel identity, the
        committed settings' component identities)."""
        snapshot = self._committed_fusion_settings() or {}
        if len(self._rois) > 1:                  # all ROIs are the image, whichever is current
            found = {self._roi_id(r): self._preseg_source(r)[1] for r in self._rois}
            found = {rid: source for rid, source in found.items() if source}
            return (preseg_run.combined_pixel_key({rid: s["pixel_key"] for rid, s in found.items()})
                    if found else None, snapshot.get("hash"),
                    {rid: s["pixel_identity"] for rid, s in found.items()} or None,
                    (snapshot.get("bound_to") or {}).get("components"))
        key, source, _ = self._preseg_source()
        return (key, snapshot.get("hash"), (source or {}).get("pixel_identity"),
                (snapshot.get("bound_to") or {}).get("components"))

    def _preseg_current_for_run(self, run):
        if "rois" in run:
            identities, keys = {}, {}
            for rid, frozen_roi in run["rois"].items():
                live = self._live_roi(frozen_roi.get("roi"), rid)
                if live is None:
                    continue
                key, source, _ = self._preseg_source(live)
                identity = (source or {}).get("pixel_identity")
                frozen = (frozen_roi.get("source") or {}).get("pixel_identity") or {}
                if identity and not any(
                        entry.get("product") != (identity.get("channels", {}).get(ch) or {}).get("product")
                        for ch, entry in (frozen.get("channels") or {}).items()):
                    identities[rid], keys[rid] = identity, key
            snapshot = self._committed_fusion_settings() or {}
            return (preseg_run.combined_pixel_key(keys), snapshot.get("hash"), identities,
                    (snapshot.get("bound_to") or {}).get("components"))
        frozen = (run.get("source") or {}).get("pixel_identity") or {}
        geometry = frozen.get("roi") or run.get("roi") or {}
        bbox = geometry.get("bbox_fullres") or None
        polygon = [[float(v) for v in p] for p in (geometry.get("polygon_fullres") or [])]
        if bbox:
            roi = next((r for r in self._rois
                        if list(r.get("bbox_fullres") or []) == list(bbox)
                        and [[float(v) for v in p] for p in (r.get("polygon_fullres") or [])] == polygon), None)
            if roi is None:
                snapshot = self._committed_fusion_settings() or {}
                return (None, snapshot.get("hash"), None,
                        (snapshot.get("bound_to") or {}).get("components"))
            key, source, _ = self._preseg_source(roi)
        else:
            return self._preseg_current()
        snapshot = self._committed_fusion_settings() or {}
        identity = (source or {}).get("pixel_identity")
        if identity and frozen and any(
                entry.get("product") != (identity.get("channels", {}).get(ch) or {}).get("product")
                for ch, entry in (frozen.get("channels") or {}).items()):
            return (None, snapshot.get("hash"), None,
                    (snapshot.get("bound_to") or {}).get("components"))
        return (key, snapshot.get("hash"), identity,
                (snapshot.get("bound_to") or {}).get("components"))

    def _refresh_preseg_results(self, current=None):
        """Each row's state, and whether the chosen result is still valid.
        `current`: `_preseg_current()` already worked out by the caller in
        the same handler (A9-O3-6, P3')."""
        run = self._preseg_run
        key, fhash, ident, comps = _preseg_parts(
            current if current is not None else
            self._preseg_current_for_run(run) if run is not None and
            ("rois" in run or ((run.get("source") or {}).get("pixel_identity") or {}).get("roi") or run.get("roi")) else
            self._preseg_current())
        self._preseg_shown_current = (key, fhash, ident, comps)
        supply = self.__dict__.get("_preseg_montage_supply")
        if supply is not None and key is not None and key != supply.pixel_key:
            supply.set_pixel_key(key)             # other pixels: its caches go
            if len(self._rois) > 1:               # the first Run over some of the ROIs: same pictures
                self._request_montage_images()
        sel = self._preseg_selected
        selected_current = (self._preseg_current_for_run(sel["run"])
                            if sel is not None and sel["run"] is not run
                            else (key, fhash, ident, comps))
        if sel is not None and preseg_run.is_stale(sel["run"], *_preseg_parts(selected_current)):
            self._drop_preseg_selection()
            sel = None
        panel = self._preseg_results
        if run is None:
            return
        stale = preseg_run.is_stale(run, key, fhash, ident, comps)
        for combo in run["combos"]:
            cid = combo["combo_id"]
            st = preseg_run.combo_status(run, self._preseg_records, cid)
            can, why = preseg_run.selectable(run, self._preseg_records, cid, key, fhash,
                                             ident, comps)
            bits = []
            if st[preseg_run.OK]:
                bits.append(f"{st['cells']} cells")
                # Cellpose whole-cell + nuclei: what the pairing left out
                # (docs/v17_cellpose_cell_nucleus_plan.md §2), from the records
                drops = [r.get("drops") for r in self._preseg_records.values()
                         if r.get("combo_id") == cid and r.get("drops")]
                if drops:
                    def total(key):
                        return sum(int(d.get(key, 0)) for d in drops)
                    bits.append(f"{total('cells_from_nucleus')} cells from a nucleus · "
                                f"{total('nuclei_shared')} nuclei shared")
            if st[preseg_run.FAILED]:
                bits.append(f"{st[preseg_run.FAILED]} failed")
            if st[preseg_run.CANCELLED]:
                bits.append(f"{st[preseg_run.CANCELLED]} cancelled")
            if stale:
                bits.append("out of date")
            elif (not can and st["complete"] and
                  why != f"{st[preseg_run.CANCELLED]} of {st['total']} patches were cancelled" and
                  why != "no patch succeeded"):
                bits.append(why)
            level = "bad" if (not can and st["complete"]) or stale else \
                ("warn" if st[preseg_run.FAILED] else "")
            in_use = sel is not None and sel["run"] is run and sel["combo_id"] == cid
            panel.show_state(cid, " · ".join(bits), level, can, in_use)
        panel._fit_scroll()
        chosen = ""
        if sel is not None:
            combo = next(c for c in sel["run"]["combos"] if c["combo_id"] == sel["combo_id"])
            chosen = f"In use: {ps_display_name(combo['method'])}" + \
                ("" if sel["run"] is run else " (from an earlier run)")
        line = self._preseg_regions_line(run)
        panel.set_summary((chosen or "Nothing chosen yet — press Use on a finished row.")
                          + (f"\n{line}" if line else ""))

    def _preseg_selection_valid(self):
        sel = self._preseg_selected
        if sel is None:
            return False, "nothing is chosen"
        run = sel["run"]
        records = preseg_run.load_records(preseg_run.run_dir(self._preseg_runs_root(),
                                                            run["run_id"]))
        key, fhash, ident, comps = _preseg_parts(self._preseg_current_for_run(run))
        ok, why = preseg_run.selectable(run, records, sel["combo_id"], key, fhash, ident,
                                        comps)
        return ok, why

    def _preseg_segmentation_config(self):
        """The params file for the chosen result: ONLY the combination's own
        parameters (no Cellpose defaults, no fixed min size) plus the contract
        block Step2 checks (Step2 hook-up, step 2). Raises ContractError."""
        sel = self._preseg_selected
        rdir = preseg_run.run_dir(self._preseg_runs_root(), sel["run"]["run_id"])
        # params.json on disk: the frozen snapshot plus the engines it started.
        run = preseg_run.read_run(rdir)
        block = preseg_contract.build(run, sel["combo_id"], preseg_run.load_records(rdir))
        chosen = self._p2_params or {}
        if chosen.get("method") != block["method"]:
            raise preseg_contract.ContractError("the chosen method is not the run's")
        if dict(chosen.get("params") or {}) != block["params"]:
            raise preseg_contract.ContractError("the chosen parameters are not the run's")
        # `chosen["params"]` = the combination's plus the method's fixed
        # rules (set at Use), the same as the contract's.
        return normalize_segmentation_config({
            "method":        block["method"],
            "params":        dict(chosen.get("params") or {}),
            "params_source": PRESEG_SOURCE,
            "saved_at":      time.strftime("%Y-%m-%d %H:%M:%S"),
            preseg_contract.CONTRACT_KEY: block,
        })

    def _drop_preseg_selection(self):
        self._preseg_selected = None
        if self._params_source == PRESEG_SOURCE:
            self._p2_params = None
            self._params_source = None
            self._check_save_unlock()
            self._fusion_bar_widget.setVisible(False)

    def _on_preseg_use(self, combo_id):
        run = self._preseg_run
        if run is None:
            return False
        key, fhash, ident, comps = _preseg_parts(self._preseg_current_for_run(run))
        ok, why = preseg_run.selectable(run, self._preseg_records, combo_id, key, fhash,
                                        ident, comps)
        if not ok:
            QMessageBox.information(self, "Use", f"This result cannot be used: {why}.")
            return False
        if why:                                   # some patches failed: ask
            answer = QMessageBox.question(self, "Use", f"{why}. Use this result anyway?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if answer != QMessageBox.Yes:
                return False
        combo = next(c for c in run["combos"] if c["combo_id"] == combo_id)
        self._p2_params = preseg_chosen_params(run, combo_id)
        self._params_source = PRESEG_SOURCE
        self._preseg_selected = {"run": run, "combo_id": combo_id}
        self._check_save_unlock()
        self._refresh_preseg_results()
        save = getattr(self, "_schedule_step1_session_save", None)
        if callable(save):
            save()                              # block RM §6: the result in use
        print(f"[Step1] pre-segmentation result chosen: {combo['method']} {combo_id}")
        return True

    def _on_save_preseg_plan(self):
        """`Save plan`: the methods, EVERY patch with its position and size,
        and which are ticked (user ruling, 2026-09-24). No computation."""
        patches = [{"id": _patch_id_of(p), "name": self._patch_label(i), "bbox": list(p)}
                   for i, p in enumerate(self._all_patches)]
        ident = self._settings_binding() or {}
        source = {k: ident.get(k) for k in ("manifest_path", "raw_ome_path") if ident.get(k)}
        path = plan_store.save_plan(self._preseg_step1_dir(), self._preseg_methods.methods(),
                                    patches, self._preseg_patches.selected_ids(), source)
        print(f"[Step1] pre-segmentation plan saved: {path}")
        return path

    def _on_save_preseg_plan_clicked(self):
        """The button: save, and say it worked or why not (user ruling,
        2026-09-24)."""
        if not self._patches_are_saved("Save plan", self._on_save_preseg_plan_clicked):
            return None
        try:
            path = self._on_save_preseg_plan()
        except OSError as exc:
            QMessageBox.warning(self, "Save plan", f"The plan could not be saved.\n\nReason: {exc}")
            return None
        n_m, n_p = len(self._preseg_methods.methods()), len(self._all_patches)
        QMessageBox.information(
            self, "Save plan",
            f"Plan saved: {n_m} method{'s' if n_m != 1 else ''}, "
            f"{n_p} patch{'es' if n_p != 1 else ''}.\n\nFile: {os.path.basename(path)}")
        return path

    def _choose_patch_restore_mode(self, n_plan):
        """Current patches exist: replace them, keep both, or restore none."""
        box = QMessageBox(self)
        box.setWindowTitle("Load plan")
        box.setText(f"There are patches already. Replace them with the plan's "
                    f"{n_plan} patches, or keep both?")
        replace = box.addButton("Replace current patches", QMessageBox.AcceptRole)
        both = box.addButton("Keep both", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        clicked = box.clickedButton()
        return "replace" if clicked is replace else "both" if clicked is both else None

    def _choose_preseg_plan(self, entries, runs):
        """`Load plan…`'s list (user ruling 2026-10-03): the saved plans, then
        this workspace's pre-segmentation runs, each with the DV × that
        deletes it (block RM §9). Returns the chosen plan entry or None. A
        seam: tests answer directly."""
        from .step3_mask_bar import TAG_ROLE, CLOSE_ROLE, TaggedItemDelegate
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Load plan")
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.addWidget(QtWidgets.QLabel(
            "Choose a saved plan to load. Below them, this workspace's "
            "pre-segmentation runs: \u00d7 deletes one (into the project's trash "
            "for 30 days)."))
        lst = QtWidgets.QListWidget()
        delegate = TaggedItemDelegate(lst)
        lst.setItemDelegate(delegate)
        lay.addWidget(lst)
        state = {"runs": list(runs)}

        def _fill():
            lst.clear()
            for e in entries:
                lst.addItem(f"{e.get('created_at', '')}  \u2014  {e.get('n_methods', 0)} "
                            f"method(s), {e.get('n_patches', 0)} patch(es)")
            for run in state["runs"]:
                item = QtWidgets.QListWidgetItem(
                    f"      pre-segmentation run  {run_store.display_name(run)}")
                item.setData(TAG_ROLE, "run")
                item.setData(CLOSE_ROLE, True)
                item.setFlags(item.flags() & ~Qt.ItemIsSelectable)
                lst.addItem(item)
            if entries:
                lst.setCurrentRow(0)

        def _closed(index):
            k = index - len(entries)
            if 0 <= k < len(state["runs"]) and self._rm_delete_run(state["runs"][k], dlg):
                roi = self._rm_roi_dir()
                state["runs"] = list(reversed(run_store.list_runs(roi, "preseg"))) if roi else []
                _fill()
        delegate.close_clicked.connect(_closed)
        box = QtWidgets.QDialogButtonBox(
            QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        box.accepted.connect(dlg.accept)
        box.rejected.connect(dlg.reject)
        box.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(bool(entries))
        lst.itemDoubleClicked.connect(lambda _i: dlg.accept())
        lay.addWidget(box)
        _fill()
        dlg.resize(620, 340)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return None
        row = lst.currentRow()
        return entries[row] if 0 <= row < len(entries) else None

    def _on_load_preseg_plan(self):
        """`Load plan…`: pick a saved plan; its methods replace the current
        ones; its patches come back if the user wants them (replacing the
        current ones or beside them); its ticks are applied. No computation."""
        step1_dir = self._preseg_step1_dir()
        entries = plan_store.list_plans(step1_dir)
        roi = self._rm_roi_dir()
        runs = list(reversed(run_store.list_runs(roi, "preseg"))) if roi else []
        if not entries and not runs:
            QMessageBox.information(self, "Load plan", "No plan has been saved for this project yet.")
            return False
        entry = self._choose_preseg_plan(entries, runs)
        if entry is None:
            return False
        if self._preseg_methods.blocks():
            # replaces what is there: the red choice, never the default
            # (button restyle plan §3); the words stay Yes / No
            from .theme import dialogs as theme_dialogs
            if not theme_dialogs.confirm_danger(
                    self, "Load plan", "Replace the methods in the plan now?",
                    action="Yes", cancel="No"):
                return False
        try:
            plan = plan_store.load_plan(step1_dir, entry["file"])
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Load plan", f"The plan could not be read:\n{exc}")
            return False
        records = list(plan.get("patches") or [])
        page = self.__dict__.get("_step0")
        overview = getattr(page, "overview", None)
        multi = len(self._rois) > 1
        mode = None
        if records:
            answer = QMessageBox.question(
                self, "Load plan", f"Restore the plan's {len(records)} patch(es)?",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes)
            if answer == QMessageBox.Yes:
                # Step0's own list: a patch that is not used here (outside its
                # ROI's box) would be replaced as well.
                held = getattr(overview, "_patches", None)
                mode = "replace" if not self._all_patches and not held else \
                    self._choose_patch_restore_mode(len(records))
        # Everything is asked and checked before anything changes.
        if mode and page is not None:
            why = ""
            boxes = [r.get("bbox") or r.get("bbox_fullres") for r in records]
            try:
                if multi:
                    if not all(self._patch_owner(b) is not None for b in boxes):
                        why = "Every plan patch must belong to one ROI; no patches were changed."
                elif getattr(overview, "_patch_edit_allowed", False) and not page._is_full_wsi_mode():
                    # what Step0's `restore_patches` accepts
                    rois = page._standard_rois()
                    boxes = [p.get("coords") for p in overview._patches] + boxes
                    if any(not b or len(b) != 4 or page._patch_roi_index(b, rois) is None for b in boxes):
                        why = "Each patch centre must be inside exactly one ROI; no patches were changed."
            except (TypeError, ValueError):
                why = "Every plan patch must belong to one ROI; no patches were changed."
            if why:
                QMessageBox.warning(self, "Load plan", why)
                return False
        skipped = self._preseg_methods.set_methods(plan.get("methods"))
        notes = []

        restored, renamed = [], {}
        instead = {}                 # a plan patch not added -> the patch already in its place
        if mode and page is not None:
            if multi:
                if overview is not None and getattr(overview, "_patch_edit_allowed", True):
                    if mode == "replace":       # every ROI's patches, as ONE publication
                        blocked = overview.blockSignals(True)
                        try:
                            overview.clear_patches()
                        finally:
                            overview.blockSignals(blocked)
                    restored, renamed = overview.restore_patch_records(records)
            else:
                restored, renamed = page.restore_patches(records, replace=(mode == "replace"))
            if not restored and mode == "both":
                notes.append("Every patch of the plan is already here.")
            here = {p.get("id"): tuple(p["coords"]) for p in getattr(overview, "_patches", None) or []}
            by_box = {box: pid for pid, box in reversed(here.items())}
            instead = {r.get("id"): by_box[box] for r in records
                       if r.get("id") not in restored
                       and (box := tuple(int(v) for v in r.get("bbox") or r.get("bbox_fullres") or ())) in by_box
                       and here.get(r.get("id")) != box}
        ticks = list(dict.fromkeys(instead.get(i, i) for i in plan.get("selected_ids") or []))
        # The patches reach Step1 when Step0 has published them (new ones come
        # in ticked, all in one publication); the ticks are put on then
        # (`_on_patches`). Nothing waits when every one is here already.
        arriving = list(restored) + list(instead.values())
        coming = set(arriving) - {_patch_id_of(p) for p in self._all_patches}
        self._pending_plan_ticks = (coming, ticks, set(restored)) if coming else None
        current = [_patch_id_of(p) for p in self._all_patches]
        kept, gone = plan_store.resolve_patches({"selected_ids": ticks}, current + arriving)
        self._preseg_patches.set_selected_ids(kept)
        if gone:
            notes.append(f"{gone} of the plan's ticked patches do not exist and were ignored.")
        if renamed:
            saved = {int(r["id"]): r.get("name") for r in records if r.get("id") is not None}
            notes.append("Renamed to stay unique: " + ", ".join(
                f"{saved.get(pid) or f'P{pid}'} → {name}" for pid, name in sorted(renamed.items())) + ".")
        if skipped:
            notes.append(f"{skipped} method(s) the Pre-segmentation tab does not offer were skipped.")
        if notes:
            QMessageBox.information(self, "Load plan", " ".join(notes))
        print(f"[Step1] pre-segmentation plan loaded: {entry['file']} "
              f"(patches restored: {len(restored)})")
        return True

    def _on_preseg_patch_rename(self, pid, name):
        page = self.__dict__.get("_step0")
        if page is not None and hasattr(page, "rename_patch"):
            page.rename_patch(int(pid), name)

    def _random_patches_request(self, count, height, width):
        """What a `Random…` run needs, gathered on the GUI thread."""
        loader = getattr(self, "loader", None)
        if loader is None or not hasattr(loader, "read_region_lowres"):
            return None, "No slide is loaded."
        channel = ""
        if hasattr(self, "config"):
            try:
                channel = self.config.nucleus_channel() or ""
            except Exception:  # noqa: BLE001
                channel = ""
        names = list(getattr(loader, "ch_map", {}) or {})
        if channel not in names:
            channel = next((n for n in names if "dapi" in n.lower()), names[0] if names else "")
        if not channel:
            return None, "The slide has no channel to find tissue in."
        roi = self._active_roi or (self._rois[0] if self._rois else None)
        def domain(roi):
            bbox = roi.get("bbox_fullres") if roi else None
            region = tuple(int(v) for v in bbox) if bbox and len(bbox) == 4 else None
            poly = roi.get("polygon_fullres") if roi else None
            polygon = [(float(x), float(y)) for x, y in poly] if poly and len(poly) >= 3 else None
            cores, avoid, why = self._random_patch_cores(roi)
            return {"name": roi.get("name", "") if roi else "", "region": region,
                    "polygon": polygon, "cores": cores, "avoid": avoid}, why

        selected = self._rois if len(self._rois) > 1 else [roi]
        domains = []
        for item in selected:
            entry, why = domain(item)
            if why:
                if len(self._rois) > 1:
                    why = f"Cannot run on ROI “{entry['name']}”: {why}"
                return None, why
            domains.append(entry)
        first = domains[0]
        request = {"loader": loader, "channel": channel, "count": int(count),
                   "height": int(height), "width": int(width),
                   "region": first["region"], "polygon": first["polygon"],
                   "cores": first["cores"], "avoid": first["avoid"],
                   "dataset_gen": int(self._dataset_gen_seen),
                   "existing": [tuple(int(v) for v in p) for p in self._all_patches]}
        if len(self._rois) > 1:
            request["domains"] = domains
        return request, ""

    def _random_patch_geometry(self):
        return json.dumps([(self._roi_id(r), r.get("bbox_fullres"), r.get("polygon_fullres"))
                           for r in self._rois], sort_keys=True)

    def _on_random_patches_requested(self, count, height, width):
        request, why = self._random_patches_request(count, height, width)
        if request is None:
            self._random_patches_notice(why)
            return
        if self._random_patch_job.start(request):
            self._random_patch_geometry_at_start = self._random_patch_geometry()
            self._random_patch_multiple = "domains" in request
            self._random_patch_in_roi = bool(request["region"])
            self._random_patch_in_cores = (all(d["cores"] is not None for d in request["domains"])
                                           if "domains" in request else request.get("cores") is not None)
            self._preseg_patches.set_random_busy(True)
            self._refresh_roi_lock()
            print(f"[Step1] random patches: {count} x {height}x{width}px requested "
                  f"({'selected TMA cores' if request.get('cores') is not None else 'ROI polygon' if request['polygon'] else 'ROI bbox' if request['region'] else 'whole slide'})")

    def _random_patches_notice(self, text, warning=False):
        """A Random patches message that neither hides behind nor locks the
        Tissue Navigator / Intensity windows (both stay on top)."""
        box = QMessageBox(QMessageBox.Warning if warning else QMessageBox.Information,
                          "Random patches", text, QMessageBox.Ok, self)
        box.setWindowModality(Qt.NonModal)
        if floating_on_top_hint():
            box.setWindowFlags(box.windowFlags() | floating_on_top_hint())
            hide_when_away(box)                  # on top: steps aside for other programs
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.show()
        box.raise_()
        return box

    def _on_random_patches_done(self, answer):
        self._preseg_patches.set_random_busy(False)
        self._refresh_roi_lock()
        # Block A6 G3: patches drawn on another slide's tissue never reach
        # this one's Step0 page.
        if (answer.get("dataset_gen") != int(self._dataset_gen_seen)
                or answer.get("loader") is not getattr(self, "loader", None)):
            print("[Step1] dropped late random patches: they were drawn for "
                  "a dataset that is no longer loaded")
            return
        if answer.get("error"):
            print(f"[Step1] random patches failed:\n{answer['error']}")
            self._random_patches_notice("Random patches could not be generated; see the terminal.",
                                        warning=True)
            return
        gen = answer["generation"]
        if (getattr(self, "_random_patch_geometry_at_start", None) != self._random_patch_geometry()
                or (self._rois and any(Step0Page._patch_roi_index(p, self._rois) is None
                                       for p in gen.patches))):
            print("[Step1] dropped late random patches: ROI geometry or patch ownership changed")
            return
        # The generation record goes to the terminal (user ruling, 2026-09-24).
        print(f"[Step1] random patches record: {json.dumps(gen.record())}")
        page = self.__dict__.get("_step0")
        # A patch may have been added while these were drawn.
        held = [p["coords"] for p in getattr(getattr(page, "overview", None), "_patches", None) or []]
        free = [p for p in gen.patches if not any(random_patches._overlap(p, h) for h in held)]
        added = page.add_patches(free) if (page is not None and free) else []
        short = len(added) < gen.requested
        if short or gen.empty:
            where = ("inside the selected cores" if getattr(self, "_random_patch_in_cores", False) else
                     ("inside the ROIs" if getattr(self, "_random_patch_multiple", False) else "inside the ROI") if getattr(self, "_random_patch_in_roi", False)
                     else "in the tissue")
            notes = [f"Only {len(added)} of {gen.requested} patches could be placed {where} "
                     "with at most 40% blank and no overlap. The rules were not loosened."] if short else []
            self._random_patches_notice(" ".join(
                notes + [f"No patch could be placed in ROI “{name}”." for name in gen.empty]))

    def _patch_label(self, idx):
        """The one name every Step1 view shows for patch `idx`."""
        if 0 <= idx < len(self._all_patches):
            return _patch_name_of(self._all_patches[idx], idx)
        return f"P{idx + 1}"

    def _patch_key(self, idx):
        """What Step1's histories and the session remember a patch by: its
        permanent id, written `P<id>` -- the very string sessions written
        before stable ids used, since those ids are the old positions."""
        if 0 <= idx < len(self._all_patches):
            pid = _patch_id_of(self._all_patches[idx])
            if pid is not None:
                return f"P{pid}"
        return f"P{idx + 1}"

    def _patch_index_for_key(self, key):
        """The current index of the patch a history/session key names, or -1."""
        for i in range(len(self._all_patches)):
            if self._patch_key(i) == key:
                return i
        return -1

    def _patch_owner(self, patch):
        rois = self._rois or []
        if not rois or any((r.get("type") or r.get("analysis_region_type")) == "full_wsi" for r in rois):
            return None
        index = Step0Page._patch_roi_index(patch, rois)
        return rois[index] if index is not None and self._patch_inside_roi_bbox(patch, rois[index]) else None

    def _workspace_patches(self, patches):
        rois = self._rois or []
        if not rois or any((r.get("type") or r.get("analysis_region_type")) == "full_wsi" for r in rois):
            return list(patches)
        return [p for p in patches if self._patch_owner(p) is not None]

    def _show_active_roi_preview(self):
        """Report the ROI/patch context Step1 is bound to.

        Step1 no longer draws its own tissue thumbnail: ROI and patches are
        viewed and edited in the one shared Tissue Preview, which Block01
        owns and every step shares.
        This is a status line over the authoritative geometry, nothing else.
        """
        roi = self._active_roi
        if self.loader is None:
            self.roi_status.setText("No ROI loaded")
            return
        if not roi:
            self.roi_status.setText(
                f"Full WSI  patches={len(self._all_patches)}  "
                "— open the Tissue Preview to view or edit them")
            return
        bbox = roi.get("bbox_fullres")
        if not bbox or len(bbox) != 4:
            self.roi_status.setText("No ROI bbox")
            return
        ry0, ry1, rx0, rx1 = [int(v) for v in bbox]
        self.roi_status.setText(
            f"{roi.get('name', 'ROI_1')}  {ry1 - ry0}×{rx1 - rx0}px  "
            f"patches={len(self._all_patches)}  "
            "— open the Tissue Preview to view or edit them")

    # ── Patch selector button management ────────────────────────────

    def _patch_btn_state(self, idx):
        """The load state of patch `idx` -- read from the existing sets."""
        if idx in self._patch_load_ready:
            return 'ready'
        if idx in self._patch_loaders:
            return 'loading'
        return 'idle'

    def _patch_btn_label(self, idx, state):
        name = self._patch_label(idx)
        return {'idle': name, 'loading': f'{name} ⟳',
                'ready': f'{name} ✓',
                'error': f'{name} ✗'}.get(state, name)

    def _step1_patch_choices(self):
        return list(self._all_patches)

    def _select_step1_patch_choice(self, index):
        choices = self._step1_patch_choices()
        if not 0 <= index < len(choices):
            return
        patch = choices[index]
        owner = Step0Page._patch_roi_index(patch, self._rois) if self._rois else None
        if owner is not None and self._roi_id(self._rois[owner]) in self._disabled_region_ids:
            self._sync_patch_selection_marks(self._preview_patch_idx)
            return
        if owner is not None and self._rois[owner] is not self._active_roi:
            self._choose_roi(owner)
        key = _patch_id_of(patch)
        index = next((i for i, p in enumerate(self._all_patches)
                      if (_patch_id_of(p) == key if key is not None else tuple(p) == tuple(patch))), -1)
        if index >= 0:
            self._select_preview_patch(index)

    def _rebuild_patch_buttons(self, patches):
        """Rebuild the P1/P2/… selectors -- Step1's and Step3's, the one
        shared strip component twice -- and keep the load-state styling.

        The inline strips show at most `STEP1_INLINE_PATCH_BUTTONS`; the
        menu lists every patch. All strips show the one workspace list.
        """
        choices = self._step1_patch_choices()
        self._patch_strip.rebuild(len(choices), lambda i: _patch_name_of(choices[i], i))
        for i, patch in enumerate(choices):
            self._patch_strip.set_entry(i, _patch_name_of(patch, i),
                                        patch_button_qss(_patch_color_of(patch, i)))
        for i in range(len(patches)):
            self._set_patch_btn_state(i, self._patch_btn_state(i))
        self._rebuild_step3_patch_strip()
        self._sync_patch_selection_marks(self._preview_patch_idx)

    def _rebuild_patch_menu(self, count):
        """One checkable menu action per patch, in patch order."""
        if getattr(self, "_patch_strip", None) is not None:
            self._patch_strip.rebuild_menu(count, self._patch_label)

    def _sync_patch_selection_marks(self, idx):
        """Show `idx` as the selection in every strip and menu: the patch
        selection is global (plan step 3, user ruling)."""
        step1 = self.__dict__.get("_patch_strip")
        if step1 is not None:
            patch = self._all_patches[idx] if 0 <= idx < len(self._all_patches) else None
            choices = self._step1_patch_choices()
            chosen = next((i for i, p in enumerate(choices) if patch is not None and
                           (_patch_id_of(p) == _patch_id_of(patch) if _patch_id_of(patch) is not None else tuple(p) == tuple(patch))), -1)
            step1.set_selected(chosen)
        for strip in (self.__dict__.get("_step3_patch_strip"),
                      self.__dict__.get("_regions_patch_strip")):
            if strip is not None:
                strip.set_selected(idx)

    def _set_patch_btn_state(self, idx, state: str):
        """Update button label+style for states: idle / loading / ready / error."""
        label = self._patch_btn_label(idx, state)
        # Always the patch's own colour, exactly Step0's button (user ruling,
        # 2026-09-24): the grey "not preloaded" look left every button grey
        # under the whole-slide viewer, which preloads nothing. The state is
        # the glyph in the label (⟳ ✓ ✗); the menu carries the SAME label.
        patch = self._all_patches[idx] if idx < len(self._all_patches) else None
        choices = self._step1_patch_choices()
        target = next((i for i, p in enumerate(choices) if patch is not None and
                       (_patch_id_of(p) == _patch_id_of(patch) if _patch_id_of(patch) is not None else tuple(p) == tuple(patch))), -1)
        if target >= 0:
            self._patch_strip.set_entry(target, label, patch_button_qss(_patch_color_of(patch, idx)))

    # ── Step3's strip: the same component, the same patches ───────────
    def _rebuild_step3_patch_strip(self):
        """Step3's and Regions' copies of the strip (§13.10): the same names
        and colours, no load glyphs (neither has a patch renderer to load)."""
        patches = self._all_patches
        for strip in (self.__dict__.get("_step3_patch_strip"),
                      self.__dict__.get("_regions_patch_strip")):
            if strip is None:
                continue
            strip.rebuild(len(patches), self._patch_label)
            for i, patch in enumerate(patches):
                strip.set_entry(i, self._patch_label(i), patch_button_qss(_patch_color_of(patch, i)))
            strip.set_selected(self._preview_patch_idx)

    def _select_regions_patch(self, idx):
        """A patch chosen in Regions: Regions' viewer lands on it (a jump to
        the shared camera), and it is THE selection, as in Step3."""
        if idx < 0 or idx >= len(self._all_patches):
            return
        owner = self._patch_owner(self._all_patches[idx])
        if owner is not None and self._roi_id(owner) in self._disabled_region_ids:
            self._sync_patch_selection_marks(self._preview_patch_idx)     # hidden: nothing moves
            return
        self._sync_patch_selection_marks(idx)
        self._preview_patch_idx = idx
        self._selected_step1_patch_idx = idx
        mount = getattr(self.__dict__.get("_regions_view"), "mount", None)
        if mount is not None and mount.host.stack is not None:
            try:
                mount.show_patch(self._all_patches[idx])
            except (IndexError, TypeError):
                pass
        if self.__dict__.get("_rm_auto_step1"):
            # the opened workspace's Step1 draft is not restored yet and must
            # not be overwritten: the choice is kept and applied after it
            self._rm_patch_after_restore = idx
        self._schedule_step1_session_save()

    def _select_step3_patch(self, idx):
        """A patch chosen in Step3: Step3's viewer lands on it, and it is THE
        selection -- the same one Step1 shows and its session keeps."""
        if idx < 0 or idx >= len(self._all_patches):
            return
        owner = self._patch_owner(self._all_patches[idx])
        if owner is not None and self._roi_id(owner) in self._disabled_region_ids:
            self._sync_patch_selection_marks(self._preview_patch_idx)     # hidden: nothing moves
            return
        if owner is not None and owner is not self._active_roi:
            self._choose_roi(self._rois.index(owner))
        self._sync_patch_selection_marks(idx)
        self._preview_patch_idx = idx
        self._selected_step1_patch_idx = idx
        mount = self.__dict__.get("_step3_mount")
        if mount is not None and mount.host.stack is not None:
            try:
                mount.show_patch(self._all_patches[idx])
            except (IndexError, TypeError):
                pass
        self._schedule_step1_session_save()

    def _roi_id(self, roi):
        from ..core.project_identity import region_id_of_roi
        return region_id_of_roi(self._roi_slide_id, roi) if self._roi_slide_id else ""

    def _enabled_rois(self):
        """Display selection and restoration only; analysis uses all ROIs."""
        return [r for r in self._rois if self._roi_id(r) not in self._disabled_region_ids]

    def _enabled_step2_rois(self, rois):
        return list(rois)

    def _draw_roi_outline(self, owner, graphics, vb, roi, scale=1.0):
        from .regions.overlay import RegionsOverlay
        overlay = getattr(owner, "_v2_roi_outline", None)
        if graphics is None or vb is None:
            if overlay is not None:
                overlay.detach()
                owner._v2_roi_outline = None
            return
        if overlay is None or overlay.graphics is not graphics or overlay.vb is not vb:
            if overlay is not None:
                overlay.detach()
            overlay = owner._v2_roi_outline = RegionsOverlay(graphics, vb, None)
        polygon = (roi or {}).get("polygon_fullres") or []
        items = [{"id": "current_roi", "color": (roi or {}).get("color", "#61afef"),
                  "polygon": [[x / scale, y / scale] for x, y in polygon]}] if polygon else []
        overlay.set_items(items, selected=["current_roi"] if items else [])
        overlay.raise_()

    def _refresh_roi_outlines(self):
        page = self.__dict__.get("_step0")
        if page is None:
            return
        rid = getattr(self, "_step0_active_roi_id", None)
        roi = next ( (r for r in page._roi_model.rois if self._roi_id(r) == rid), None)
        # User ruling 2026-12-18: the current ROI is highlighted in the
        # Tissue Navigator only; the viewers draw no ROI outline.
        for panel in page._registered_roi_overviews():
            panel.set_roi_visibility([self._roi_id(r) not in self._disabled_region_ids
                                      for r in page._roi_model.rois])
            self._draw_roi_outline(panel, panel.gview, panel.vb, roi, float(panel.ds or 1))

    def _sync_step0_roi_blocks(self):
        from ..utils import workspace_session
        page = self._step0
        slide = self._roi_slide_id or (workspace_session.slide_id_of(getattr(page, "ome_path", "")) if getattr(page, "ome_path", "") else "")
        if slide != self._roi_slide_id:
            self._roi_slide_id = slide
            self._disabled_region_ids = set()
            self._step0_active_roi_id = None
        rois = [] if not slide or page._roi_model.full_wsi_mode else list(page._roi_model.rois)
        ids = [self._roi_id(r) for r in rois]
        self._disabled_region_ids.intersection_update(ids)
        current = getattr(self, "_step0_active_roi_id", None)
        if current not in ids or current in self._disabled_region_ids:
            current = next((rid for rid in ids if rid not in self._disabled_region_ids), None)
        self._step0_active_roi_id = current
        roi = rois[ids.index(current)] if current in ids else None
        key = current if rois else "full_wsi"
        page.set_intensity_roi(key, roi, ids.index(current) if roi is not None else None, rois=rois)
        page._roi_strip.rebuild(rois, [rid not in self._disabled_region_ids for rid in ids],
                                ids.index(current) if current in ids else -1)
        QTimer.singleShot(0, page._fit_patch_buttons)
        self._refresh_roi_lock()
        self._refresh_roi_outlines()
        page._update_hidden_roi_masks(rois, [rid in self._disabled_region_ids for rid in ids])

    def _step0_rois_deleting(self, indexes, rois):
        ids = [self._roi_id(r) for r in rois]
        current = getattr(self, "_step0_active_roi_id", None)
        removed = set(indexes)
        records = getattr(self._step0, "_roi_window_records", {})
        for i in removed:
            if 0 <= i < len(ids):
                records.pop(ids[i], None)
        self._disabled_region_ids.difference_update(ids[i] for i in removed if 0 <= i < len(ids))
        if current in ids and ids.index(current) in removed:
            index = ids.index(current)
            self._step0_active_roi_id = next(
                (ids[(index + n) % len(ids)] for n in range(1, len(ids) + 1)
                 if (index + n) % len(ids) not in removed
                 and ids[(index + n) % len(ids)] not in self._disabled_region_ids), None)

    def _step0_patch_choose_roi(self, index):
        page = self._step0
        bbox = page._patch_bbox(index)
        rois = list(page._roi_model.rois)
        owner = page._patch_roi_index(bbox, rois) if bbox is not None else None
        if owner is None:
            return
        rid = self._roi_id(rois[owner])
        if rid in self._disabled_region_ids:
            return False
        if rid != getattr(self, "_step0_active_roi_id", None):
            self._choose_step0_roi(owner, move=False)     # the patch moves the picture itself
        return True

    def _choose_step0_roi(self, index, move=True):
        """A click on a Step0 ROI block: this Shown ROI is the current one and
        the picture goes to it; `move=False` (a patch): it stays."""
        if MainWindow._roi_blocks_locked(self):
            return
        rois = list(self._step0._roi_model.rois)
        if not 0 <= index < len(rois):
            return
        ids = [self._roi_id(r) for r in rois]
        rid = ids[index]
        current = getattr(self, "_step0_active_roi_id", None)
        if rid in self._disabled_region_ids:
            return
        if rid != current:
            self._step0_active_roi_id = rid
            match = next((r for r in self._rois if self._roi_id(r) == rid), None)
            if match is not None:
                self._set_edit_roi(match)
            else:
                self._sync_step0_roi_blocks()
        bbox = rois[index].get("bbox_fullres")
        if move and bbox and len(bbox) == 4:
            # as the other steps' `jump_to_point`: the ROI's longer side fits
            page, view = self._step0, self._step0._full_image_view_box()
            y0, y1, x0, x1 = bbox
            sizes = (page._compare_panel_sizes() if page._compare_mode()
                     else [(view.width(), view.height())] if view is not None else [])
            if sizes and page.apply_camera_snapshot((x0 + x1) / 2, (y0 + y1) / 2,
                                                    min(map(min, sizes)) / max(1, y1 - y0, x1 - x0)):
                page._update_full_image_view_rect()
                page.publish_camera("step0-roi", jump=True)

    def _refresh_roi_strip(self):
        strip = self.__dict__.get("_roi_strip")
        if strip is None:
            return
        rois = [r for r in self._rois if (r.get("type") or r.get("analysis_region_type")) != "full_wsi"]
        enabled = [self._roi_id(r) not in self._disabled_region_ids for r in rois]
        active = next((i for i, r in enumerate(rois) if r is self._active_roi), -1)
        strip.rebuild(rois, enabled, active)
        step3_strip = self.__dict__.get("_step3_roi_strip")
        if step3_strip is not None:
            step3_strip.rebuild(rois, enabled, active)
            step3_strip.setVisible(bool(rois))
        step2_strip = self.__dict__.get("_step2_roi_strip")
        if step2_strip is not None:
            step2_strip.rebuild(rois, enabled, active)
            step2_strip.setVisible(bool(rois))
        regions_strip = self.__dict__.get("_regions_roi_strip")
        if regions_strip is not None:
            regions_strip.rebuild(rois, enabled, active)
            regions_strip.setVisible(bool(rois))
        self._refresh_roi_lock()

    def _roi_blocks_locked(self):
        """The ROI blocks wait for every job but a Step2 segmentation: they
        change the picture only, and its inputs are frozen."""
        return (self._busy_reason() or MainWindow.STEP2_RUNNING) != MainWindow.STEP2_RUNNING

    def _refresh_roi_lock(self):
        strip = self.__dict__.get("_roi_strip")
        enabled = not MainWindow._roi_blocks_locked(self)
        if strip is not None:
            strip.setEnabled(enabled)
        step3_strip = self.__dict__.get("_step3_roi_strip")
        if step3_strip is not None:
            step3_strip.setEnabled(enabled)
        step2_strip = self.__dict__.get("_step2_roi_strip")
        if step2_strip is not None:
            step2_strip.setEnabled(enabled)
        regions_strip = self.__dict__.get("_regions_roi_strip")
        if regions_strip is not None:
            regions_strip.setEnabled(enabled)
        page = self.__dict__.get("_step0")
        if page is not None:
            page._roi_strip.setEnabled(enabled)
            page._btn_apply_settings.setEnabled(
                page.loader is not None and self._update_busy_reason() is None)

    def _choose_roi(self, index, move=True):
        """Make this Shown ROI the current one and move the picture to it;
        `move=False` (a Hide or Show): the picture stays where it is."""
        if MainWindow._roi_blocks_locked(self) or not 0 <= index < len(self._rois):
            return
        roi = self._rois[index]
        if self._roi_id(roi) in self._disabled_region_ids:
            return
        if roi is not self._active_roi:
            self._set_edit_roi(roi)
        if self.__dict__.get("_current_step") == 1:
            mount = self.__dict__.get("_step1_mount")
            bbox = roi.get("bbox_fullres")
            if move and mount is not None and mount.host.stack is not None and bbox and len(bbox) == 4:
                y0, y1, x0, x1 = bbox
                mount.jump_to_point((y0 + y1) / 2, (x0 + x1) / 2,
                                    max(y1 - y0, x1 - x0))
        if move and self.__dict__.get("_current_step") == 2:
            self._step2_viewer.roi_chosen(roi)
        if move and self.__dict__.get("_current_step") == MainWindow.REGIONS_STEP:
            bbox = roi.get("bbox_fullres")
            if bbox and len(bbox) == 4:
                y0, y1, x0, x1 = bbox
                self._regions_view.jump_to_point((y0 + y1) / 2, (x0 + x1) / 2, max(y1 - y0, x1 - x0))
        if self.__dict__.get("_current_step") == 3:
            mount = self.__dict__.get("_step3_mount")
            stack = getattr(getattr(mount, "host", None), "stack", None) if mount else None
            self._step3_roi_bbox = roi.get("bbox_fullres")
            if stack is not None and not getattr(stack.provider, "_roi_sources", None):
                self._step3_sync_whole_slide_source("editing ROI")
            elif stack is not None:
                run = next((e.run for e in (self.__dict__.get("_step3_entries") or {}).values()
                            if e.run.run_dir == self.__dict__.get("_step3_core_run_dir")), None)
                if run is not None and os.path.realpath(run.workspace or "") != os.path.realpath(
                        self.__dict__.get("_step3_mask_roi_dir") or ""):
                    self._refresh_core_outlines("step3")     # its artwork follows the current ROI
            self._step3_apply_masks()
            if move and stack is not None:
                bbox = roi.get("bbox_fullres")
                if bbox and len(bbox) == 4:
                    y0, y1, x0, x1 = bbox
                    mount.jump_to_point((y0 + y1) / 2, (x0 + x1) / 2,
                                        max(y1 - y0, x1 - x0))

    def _set_edit_roi(self, roi):
        self._active_roi = roi
        self._step0_active_roi_id = self._roi_id(roi) if roi else None
        self._refresh_roi_strip()
        self._sync_step0_roi_blocks()
        if self._current_step == MainWindow.REGIONS_STEP:
            self._regions_rois_changed()
        mount = self.__dict__.get("_step1_mount")
        if roi is not None and self._current_step == 1 and (mount is None or mount.host.stack is None):
            if self._step1_follow_step(1):
                self._refresh_roi_outlines()
            return
        if mount is not None and self._current_step == 1:
            if roi is None:
                mount.pause_requests()
                mount.host.hide()
            else:
                mount.host.show()
                if not getattr(mount.host.stack.provider, "_roi_sources", None):
                    mount.sync_source("editing ROI")
                    mount.resume_requests()
                    QTimer.singleShot(0, lambda: self._refresh_core_outlines("step1"))

    def _save_roi_visibility(self, workspace):
        try:
            view = dict(run_store.load_session(workspace).get("roi_view") or {})
            view.pop("disabled_region_ids", None)
            view["hidden_region_ids"] = sorted(self._disabled_region_ids)
            run_store.update_session(workspace, roi_view=view)
        except Exception as exc:
            error_hook.report(exc, "ROI visibility not saved")
            QMessageBox.warning(self, "ROI", "Could not save ROI visibility to the workspace session.")

    def _toggle_roi(self, index, enabled, step0=False):
        page = self._step0
        rois = list(page._roi_model.rois) if step0 else self._rois
        if MainWindow._roi_blocks_locked(self) or not 0 <= index < len(rois):
            return
        ids = [self._roi_id(r) for r in rois]
        rid = ids[index]
        if enabled == (rid not in self._disabled_region_ids):
            return
        if enabled:
            self._disabled_region_ids.discard(rid)
        else:
            self._disabled_region_ids.add(rid)
        workspace = self._rm_roi_dir()
        page_workspace = (getattr(page, "_roi_context", None) or {}).get("roi_dir") or ""
        if workspace and page_workspace and os.path.realpath(workspace) == os.path.realpath(page_workspace):
            self._save_roi_visibility(workspace)
        current = getattr(self, "_step0_active_roi_id", None) if step0 else (self._roi_id(self._active_roi) if self._active_roi else None)
        if not enabled and current == rid:
            current = next((ids[(index + n) % len(ids)] for n in range(1, len(ids) + 1)
                            if ids[(index + n) % len(ids)] not in self._disabled_region_ids), None)
        elif enabled and current is None:
            current = rid
        self._step0_active_roi_id = current
        match = next((r for r in self._rois if self._roi_id(r) == current), None)
        if self._rois and (match is not None or current is None):
            if match is not self._active_roi:
                if match is not None and self.__dict__.get("_current_step") in (1, 3, MainWindow.REGIONS_STEP):
                    self._choose_roi(self._rois.index(match), move=False)
                else:
                    self._set_edit_roi(match)
            else:
                self._refresh_roi_strip()
                self._sync_step0_roi_blocks()
                if self.__dict__.get("_current_step") == MainWindow.REGIONS_STEP:
                    self._regions_rois_changed()
        else:
            self._sync_step0_roi_blocks()
        if self.__dict__.get("_preseg_montage") is not None:
            self._show_montage_patches()
        mount = self.__dict__.get("_step1_mount")
        if self.__dict__.get("_current_step") == 1:
            notice = self.__dict__.get("_step1_black_notice")
            if current is None or (notice is not None and hasattr(notice, "_step3_original_style")):
                self._step1_follow_step(1)
            elif mount is not None and mount.host.stack is not None:
                mount.set_group_visibility()
                self._refresh_core_outlines("step1")
        elif self.__dict__.get("_current_step") == 2:
            self._step2_viewer.follow(True)
            self._step2.refresh_core_outlines()

    # ── ROI changes ─────────────────────────────────────────────────

    def _on_rois_changed(self, rois):
        self._rois = rois
        self._refresh_roi_strip()
        # Pass ROIs to Step 2 if already there
        if hasattr(self, '_step2'):
            self._step2.set_rois(rois)

    # ── Patch list changes ───────────────────────────────────────────

    def _on_patches(self, patches):
        old_rois = [p for p in self._all_patches]
        selected_id = (_patch_id_of(old_rois[self._preview_patch_idx])
                       if 0 <= self._preview_patch_idx < len(old_rois) else None)
        # Every patch carries its permanent id from here on; a caller that
        # still passes bare bboxes gets P1..Pn by position.
        patches, _ = with_patch_ids(patches)
        self._all_patches = list(patches)
        panel = getattr(self, "_preseg_patches", None)
        plan_arrives = False
        if panel is not None:
            panel.set_patches(self._all_patches)
            pending = getattr(self, "_pending_plan_ticks", None)
            live = {_patch_id_of(p) for p in self._all_patches}
            if pending is not None and pending[0] & live:
                # A loaded plan's ticks, once its restored patches are here.
                panel.set_selected_ids([i for i in pending[1] if i in live])
                self._pending_plan_ticks = None
                # nothing drawn meanwhile came with it
                plan_arrives = live - {_patch_id_of(p) for p in old_rois} <= pending[2]
        if self.__dict__.get("_preseg_results") is not None:
            # A Step0 publish may have changed the pixels (not only patches).
            self._refresh_preseg_results()
            self._show_montage_patches()          # before a run: the ticked patches
        self._rebuild_patch_buttons(patches)
        self._show_active_roi_preview()

        if not patches:
            self._stop_all_loaders()
            self._patch_channel_cache.clear()
            self._overlay_display_cache.clear()
            self._signal_cache.clear()
            self._patch_load_ready.clear()
            self._preview_patch_idx = -1
            self._selected_step1_patch_idx = -1
            self.prev_img.clear()
            self.prev_status.setText("No patch selected")
            self.patch_cache_status.setText(" ")
            self._schedule_step1_session_save()
            return

        # Drop cache for patches whose ROI coordinates changed
        if len(patches) < len(old_rois):
            self._patch_channel_cache.clear()
            self._overlay_display_cache.clear()
            self._signal_cache.clear()
            self._patch_load_ready.clear()
            self._patch_seg_results = {
                i: self._patch_seg_results.get(i, {})
                for i in range(len(patches))
            }
        if len(patches) != len(old_rois):
            # Index-keyed view state follows positions, which an add or a
            # delete shifts.
            self._preserve_view_after_patch_load.clear()
        # Histories are keyed by the patch's PERMANENT id (plan block P): a
        # delete no longer renumbers anyone, so only the history of a patch
        # that is gone, or whose rectangle moved, stops describing it.
        new_by_key = {self._patch_key(i): tuple(p) for i, p in enumerate(patches)}
        for i, old in enumerate(old_rois):
            key = (f"P{_patch_id_of(old)}" if _patch_id_of(old) is not None
                   else f"P{i+1}")
            if new_by_key.get(key) != tuple(old):
                self._seg_preview_history.pop(key, None)
                if self._active_preview_patch == key:
                    self._active_preview_patch = ""
        for idx, roi in enumerate(patches):
            if idx < len(old_rois) and roi != old_rois[idx]:
                self._patch_channel_cache.pop(idx, None)
                self._drop_overlay_cache_for(idx)
                self._patch_load_ready.discard(idx)
                self._stop_loader_for(idx)
                self._patch_seg_results.pop(idx, None)
                self._preserve_view_after_patch_load.pop(idx, None)
                # (Name-keyed history was settled above, by id.)

        # Auto-select only newly added patches (not a loaded plan's); the
        # selection is otherwise followed by its permanent id, never by its
        # position.
        new_idx = next((i for i, p in enumerate(patches)
                        if selected_id is not None and _patch_id_of(p) == selected_id), -1)
        if new_idx < 0 or (len(patches) > len(old_rois) and not plan_arrives):
            new_idx = len(patches) - 1
        if new_idx != self._preview_patch_idx:
            self._preview_patch_idx = new_idx
            self._selected_step1_patch_idx = new_idx
            self._sync_patch_selection_marks(new_idx)

        # Show cached render instantly if available; otherwise wait for preload
        if self._preview_patch_idx in self._patch_load_ready:
            self._refresh_patch_preview(reset_view=True)
            self.patch_cache_status.setText(
                f"{self._patch_label(self._preview_patch_idx)} (cached) — "
                f"preloading remaining patches in background…"
            )
        else:
            self.prev_img.clear()
            self.patch_cache_status.setText("Loading patch...")

        # Debounce: start background preload 400 ms after last patch change
        # -- unless the whole-slide viewer is the picture, in which case
        # there is nothing behind it to preload for.
        if not self._step1_whole_slide_active():
            self._preload_debounce.start(400)
        self._schedule_step1_session_save()

    @_perf("restore.select_preview_patch")
    def _select_preview_patch(self, idx):
        """User clicked a patch button — render from cache if ready, else show status."""
        if idx < 0 or idx >= len(self._all_patches):
            return
        self._sync_patch_selection_marks(idx)
        self._preview_patch_idx = idx
        self._selected_step1_patch_idx = idx
        # THE WHOLE-SLIDE VIEWER treats a patch as an ANCHOR: the same
        # `jump_to` the Tissue Preview uses, on the same camera. It is not a
        # different picture, so nothing here reloads one.
        mount = getattr(self, "_step1_mount", None)
        if mount is not None and mount.host.stack is not None:
            try:
                mount.show_patch(self._all_patches[idx])
            except (IndexError, TypeError):
                pass
        # Selecting a patch switches the preview only.  Geometry belongs to the
        # shared navigator and to Step0's published handoff.
        self._schedule_step1_session_save()

        if idx in self._patch_load_ready:
            # Only the channels this patch does not have yet are read, and the
            # ones it does have stay: a missing channel is not a reason to drop
            # everything already in memory.
            self._ensure_channels_cached(idx)
            self._refresh_patch_preview(reset_view=True)
        elif idx in self._patch_loaders:
            self.prev_img.clear()
            self.patch_cache_status.setText("Loading patch...")
        elif not self._step1_whole_slide_active():
            # Not yet started — kick off a single loader for this patch
            # immediately. NOT WHILE THE WHOLE-SLIDE VIEWER IS THE PICTURE:
            # the old renderer is hidden behind it, so reading this patch's
            # channels at full resolution is work with no reader -- and it
            # competes with the viewer for the very same reads, which is why
            # a first patch felt slower than a Tissue Preview landing to the
            # same place. `_ensure_channels_cached`, `_refresh_patch_preview`
            # and the debounced preload above already refuse for this reason;
            # this was the one branch that did not. The path itself stays: it
            # is the rollback, and it loads again the moment it is back on
            # top.
            self.prev_img.clear()
            self.patch_cache_status.setText("Loading patch...")
            self._start_loader_for(idx)

    # ── Background preloading ────────────────────────────────────────

    def _fusion_weighted_channels(self):
        """Channels the FUSION preview would actually use: the nucleus, and
        every grouped channel whose effective weight is above zero."""
        if self.loader is None:
            return []
        try:
            available = set(self.loader.channel_names())
        except Exception:
            return []
        wanted = []
        effective = self._effective_fusion_config()
        groups = {name: dict(data.get("channels") or {})
                  for name, data in (effective.get("groups") or {}).items()}
        group_weights = {name: float(data.get("group_weight", 1.0) or 0.0)
                         for name, data in (effective.get("groups") or {}).items()}
        for gname, ch_weights in groups.items():
            if float(group_weights.get(gname, 1.0) or 0.0) <= 0:
                continue
            for ch, weight in ch_weights.items():
                if ch in available and float(weight or 0) > 0 and ch not in wanted:
                    wanted.append(ch)
        nuc = effective.get("nucleus") or {}
        nuc_ch = nuc.get("channel", "")
        if (nuc_ch in available and float(nuc.get("weight", 0.0) or 0.0) > 0
                and nuc_ch not in wanted):
            wanted.append(nuc_ch)
        return wanted

    def _fusion_display_contributors(self):
        """The fusion contributors THIS FRAME shows (user ruling, 2026-09-23).

        `_fusion_weighted_channels()` stays what it was: what the MODEL
        requires, which is what a Save commits. This is the display view of
        the same list -- the tick decides what is on screen in Fusion just
        as it does in Overlay -- and it keeps no state of its own: it reads
        the model's list and the display's ticks, both of which already
        exist.
        """
        shown = set(self.config.visible_channels())
        return [ch for ch in self._fusion_weighted_channels() if ch in shown]

    def _needed_channels(self):
        """The channels Step1 must hold pixels for, for the preview it is
        showing.

        Overlay draws what is ticked, so that is its set.  Fusion draws what it
        weighs, so its set is the nucleus plus every channel with a live
        weight.  The channel being edited is in both, because Intensity has to
        have something to work on.  What is never in either is "everything":
        a weight edit may pull in one channel that has just become necessary,
        and must never re-read the ones already in hand.
        """
        if self.loader is None:
            return []
        try:
            available = set(self.loader.channel_names())
        except Exception:
            return []
        if self._step1_preview_mode == STEP1_PREVIEW_FUSION:
            # WHAT IS SHOWN, not what the model requires: an unticked
            # contributor -- the nucleus included -- is not part of this
            # picture. The Save path below still asks
            # `_fusion_weighted_channels()` for the model's own list.
            needed = [ch for ch in self._fusion_display_contributors()]
        else:
            needed = [ch for ch in self.config.visible_channels()
                      if ch in available]
        current = self.config.current_channel()
        if current and current in available and current not in needed:
            needed.append(current)
        return needed

    @staticmethod
    def _limited_patch_bbox(roi, max_px=STEP1_PATCH_PREVIEW_MAX_PX):
        y0, y1, x0, x1 = [int(v) for v in roi]
        h = max(1, y1 - y0)
        w = max(1, x1 - x0)
        if h <= max_px and w <= max_px:
            return y0, y1, x0, x1
        cy = (y0 + y1) // 2
        cx = (x0 + x1) // 2
        hh = min(h, max_px) // 2
        ww = min(w, max_px) // 2
        return cy - hh, cy - hh + min(h, max_px), cx - ww, cx - ww + min(w, max_px)

    def _preload_all_patches(self):
        """Launch a background loader for every patch not yet in cache.
        Multiple threads run concurrently — each opens its own TiffFile handle
        and reads a different tile region, so they do not interfere.
        """
        needed = self._needed_channels()
        if not needed:
            self.prev_status.setText(
                "No visible channels — tick a channel to show it.")
            return

        for idx, roi in enumerate(self._all_patches):
            cache = self._patch_channel_cache.get(idx) or {}
            if idx in self._patch_load_ready and all(ch in cache for ch in needed):
                continue   # already cached
            if idx in self._patch_loaders and self._patch_loaders[idx].isRunning():
                continue   # already loading
            perf_trace.mark("loader.start", who="_preload_all_patches",
                            patch=idx, channels=len(needed),
                            running=sum(1 for t in self._patch_loaders.values()
                                        if t.isRunning()))
            self._start_loader_for(idx, needed=needed)

    def _connect_patch_loader(self, thread, idx):
        """Wire one loader's signals so each answer carries its own identity.

        Every callback is bound to the thread that will emit it.  Disconnecting
        is not enough on its own: a queued signal already sitting in the event
        loop is delivered whatever happens to the connection afterwards, so an
        old worker's late `done` could write the previous dataset's pixels into
        a patch that was cleared, and its late `error` could blame the channels
        the CURRENT worker is reading.  `sender()` is not used for this; the
        identity is captured here, where it is known.
        """
        thread.done.connect(
            lambda patch_idx, cache, t=thread:
                self._on_patch_loaded_from(t, patch_idx, cache))
        thread.progress.connect(
            lambda patch_idx, done, total, ch, t=thread:
                self._on_patch_progress_from(t, patch_idx, done, total, ch))
        thread.error.connect(
            lambda patch_idx, msg, t=thread:
                self._on_patch_error_from(t, patch_idx, msg))
        thread.finished.connect(
            lambda i=idx, t=thread: self._on_patch_loader_finished(i, t))

    def _is_current_patch_loader(self, thread, patch_idx):
        return self._patch_loaders.get(patch_idx) is thread

    def _on_patch_loaded_from(self, thread, patch_idx, cache):
        if not self._is_current_patch_loader(thread, patch_idx):
            print(f"[Step1] dropped a late patch result for {self._patch_label(patch_idx)}: "
                  "it came from a loader that is no longer current")
            return
        self._on_patch_loaded(patch_idx, cache)

    def _on_patch_progress_from(self, thread, patch_idx, done, total, ch):
        if not self._is_current_patch_loader(thread, patch_idx):
            return
        self._on_patch_progress(patch_idx, done, total, ch)

    def _on_patch_error_from(self, thread, patch_idx, msg):
        if not self._is_current_patch_loader(thread, patch_idx):
            print(f"[Step1] dropped a late patch error for {self._patch_label(patch_idx)}: "
                  "it came from a loader that is no longer current")
            return
        self._on_patch_error(patch_idx, msg)

    def _start_loader_for(self, idx, needed=None):
        """Start (or restart) the loader thread for patch `idx`."""
        if idx >= len(self._all_patches):
            return
        if needed is None:
            needed = self._needed_channels()
        if not needed:
            return

        # An INCREMENTAL read — this patch is already on screen and is only
        # missing a channel the user has just asked for — must not move the
        # camera. The state is captured HERE, on the GUI thread, against the
        # loader that is about to run, and only that loader may spend it: a
        # late or replaced one would otherwise restore a view the user has
        # since moved. A patch with nothing cached is a FIRST load and still
        # fits, which is what makes P1 -> P2 frame the new rectangle.
        incremental = (idx == self._preview_patch_idx
                       and bool(self._patch_channel_cache.get(idx))
                       and self.prev_img.image is not None)
        pending_view = self._save_patch_preview_view_state() if incremental else None

        # Retire any existing loader for this patch: it is not waited for,
        # and its late answers are refused by thread identity.
        self._stop_loader_for(idx)

        patch_bbox = self._all_patches[idx]
        y0, y1, x0, x1 = self._limited_patch_bbox(patch_bbox)
        owner = self._patch_owner(patch_bbox)
        if owner and not self._patch_inside_roi_bbox((y0, y1, x0, x1), owner):
            self.prev_status.setText(f"⚠ {self._patch_label(idx)} is outside active ROI")
            return
        print(f"[Step1-preview] roi_bbox={(owner or {}).get('bbox_fullres')}")
        print(f"[Step1-preview] patch_bbox={list(map(int, patch_bbox))}")
        print(f"[Step1-preview] read_region y0,y1,x0,x1={[int(y0), int(y1), int(x0), int(x1)]}")
        print("[Step1] patch preview source: fullres")
        print(f"[Step1] patch bbox: original={list(map(int, patch_bbox))} loaded={[y0, y1, x0, x1]}")
        print(f"[Step1] channels loaded for patch: {needed}")
        # Recorded HERE, not by the caller: `_stop_loader_for` above clears the
        # previous thread's record, so anything written before it would be
        # wiped, leaving a failure with no idea which channels it was reading.
        try:
            loader = self.loader
            if (owner is not None and len(self._rois) > 1 and self._corrected_zarr_path
                    and hasattr(loader, "set_corrected_roi")):
                loader = copy.copy(loader)       # same slide, this patch's own ROI's product
                loader.set_corrected_roi(owner.get("name"), owner.get("bbox_fullres"))
            t = PreviewLoaderThread(idx, loader, needed,
                                    y0, y1, x0, x1,
                                    downsample=1, normalize=False)
            self._connect_patch_loader(t, idx)
            self._patch_loaders[idx] = t
            self._loader_channels[idx] = set(needed)
            if pending_view is not None:
                # Bound to THIS loader: only its own result may spend it.
                self._preserve_view_after_patch_load[idx] = (t, pending_view)
            else:
                self._preserve_view_after_patch_load.pop(idx, None)
            self._set_patch_btn_state(idx, 'loading')
            t.start()
        except Exception:
            # Nothing is in flight, so nothing may claim to be.
            self._patch_loaders.pop(idx, None)
            self._loader_channels.pop(idx, None)
            print(f"[Step1] failed to start the loader for {self._patch_label(idx)}:\n"
                  f"{traceback.format_exc()}")
            raise
        print("[Step1-preview] full_image_load=False")

    def _on_patch_progress(self, patch_idx, done, total, ch):
        if patch_idx == self._preview_patch_idx:
            self.patch_cache_status.setText(
                f"{self._patch_label(patch_idx)} loading ({done+1}/{total}): {ch}"
            )

    def _on_patch_loaded(self, patch_idx, cache):
        # Merge, do not replace: a loader may have been sent for one newly
        # ticked channel, and the channels already in hand must survive it.
        held = self._patch_channel_cache.setdefault(patch_idx, {})
        held.update(cache)
        needed = self._needed_channels()
        if all(ch in held for ch in needed):
            self._patch_load_ready.add(patch_idx)
        self._set_patch_btn_state(patch_idx, 'ready')

        nuc_ch, _ = self._display.fusion.nucleus()
        y0, y1, x0, x1 = self._all_patches[patch_idx]
        h = next(iter(cache.values())).shape[0] if cache else 0
        w = next(iter(cache.values())).shape[1] if cache else 0
        local_txt = ""
        owner = self._patch_owner(self._all_patches[patch_idx])
        if owner and owner.get("bbox_fullres"):
            ry0, _, rx0, _ = [int(v) for v in owner["bbox_fullres"]]
            local_txt = (
                f" local=[{y0-ry0},{y1-ry0},{x0-rx0},{x1-rx0}]"
            )
        print(f"[Preview] {self._patch_label(patch_idx)} ready — {len(cache)} ch, {h}×{w} px{local_txt}")
        print(f"[Step1-preview] loaded_shape={(h, w)}")

        # If this is the currently viewed patch, render it immediately
        if patch_idx == self._preview_patch_idx:
            nuc_ok = "✓" if nuc_ch in cache else "✗(not found!)"
            cyto_n = len([c for c in cache if c != nuc_ch])
            self.patch_cache_status.setText(
                f"{self._patch_label(patch_idx)} ready  nucleus({nuc_ch}){nuc_ok}  "
                f"cyto: {cyto_n} ch  {h}×{w} px (full-res crop)"
            )
            saved = self._preserve_view_after_patch_load.pop(patch_idx, None)
            owner, state = saved if saved else (None, None)
            if state is not None and owner is self._patch_loaders.get(patch_idx):
                # The load this camera was captured for: new pixels, same view.
                self._refresh_patch_preview(reset_view=False)
                self._restore_patch_preview_view_state(state)
            else:
                self._refresh_patch_preview(reset_view=True)

        # Update global status once all patches are loaded
        n_ready = len(self._patch_load_ready)
        n_total = len(self._all_patches)
        if n_ready == n_total:
            self.patch_cache_status.setText(f"All {n_total} patches cached. Click P1-P{n_total} to switch instantly.")

    def _on_patch_error(self, patch_idx, msg):
        # Blame the channels this loader was actually reading, and only those.
        # A tick made while it ran asked for something else and is still owed.
        failed = self._loader_channels.get(patch_idx, set())
        if failed:
            self._failed_channels.setdefault(patch_idx, set()).update(failed)
        self._set_patch_btn_state(patch_idx, 'error')
        if patch_idx == self._preview_patch_idx:
            self.patch_cache_status.setText(f"{self._patch_label(patch_idx)} load error: {msg}")
        print(f"[Preview] {self._patch_label(patch_idx)} error: {msg}")

    def _on_patch_loader_finished(self, patch_idx, thread):
        """One loader ended.  Serve a demand that arrived while it ran — once.

        Three things are deliberately NOT retried here: a thread that is no
        longer the one in the slot (it was replaced or stopped, and its late
        exit says nothing about what is wanted now), a patch nobody asked more
        of, and a read that failed.  Any of those looping back into a new load
        is how a failing channel becomes an endless restart, or an old
        dataset's thread starts reading for the new one.
        """
        # a retired one is released first, and touches nothing else: the
        # demand, channels and failures belong to its replacement
        self._retired_loaders.discard(thread)
        if self._patch_loaders.get(patch_idx) is not thread:
            return
        self._patch_loaders.pop(patch_idx, None)
        self._loader_channels.pop(patch_idx, None)
        pending = self._pending_channel_demand.pop(patch_idx, set())
        if not pending:
            return
        if self.loader is None or patch_idx != self._preview_patch_idx:
            return
        # Whatever was asked for while this loader ran is still wanted, whether
        # the load succeeded or failed; `_ensure_channels_cached` drops the
        # channels that are now cached or have failed on their own.
        self._ensure_channels_cached(patch_idx)

    def _retire_patch_loader(self, idx, thread):
        """Stop one patch loader WITHOUT waiting (plan §1.2). A thread inside
        a blocking read cannot be interrupted; it finishes that read against
        the reader version it started with (`io_loader._Binding`), its
        `done` / `progress` / `error` are disconnected (and refused by thread
        identity anyway), and it stays referenced until its `finished`. One
        that has already finished is simply dropped."""
        if self._patch_loaders.get(idx) is thread:
            self._patch_loaders.pop(idx, None)
        if not thread.isRunning():
            return
        thread.stop()
        for signal in (thread.done, thread.progress, thread.error):
            try:
                signal.disconnect()
            except Exception:                               # noqa: BLE001
                pass
        # `finished` stays connected: `_on_patch_loader_finished` releases it
        self._retired_loaders.add(thread)

    def _stop_loader_for(self, idx, timeout_ms=0):
        """Retire this patch's loader; never waits, never refuses. (The
        old 3 s wait protected only the shared reader, now immutable per
        version; `timeout_ms` is kept for callers and ignored.)"""
        self._pending_channel_demand.pop(idx, None)
        self._loader_channels.pop(idx, None)
        thread = self._patch_loaders.get(idx)
        if thread is not None:
            self._retire_patch_loader(idx, thread)
        return True

    @_perf("switch.stop_all_loaders")
    def _stop_all_loaders(self):
        self._preload_debounce.stop()
        self._pending_channel_demand.clear()
        self._loader_channels.clear()
        self._failed_channels.clear()
        for idx, t in list(self._patch_loaders.items()):
            self._retire_patch_loader(idx, t)
        self._patch_loaders = {}

    #: after a switch: long enough for the new step to be drawn first
    RM_SAVE_VIEW_AFTER_MS = 50

    def _queue_rm_save_view(self, step):
        """`_rm_save_view(step)` once the switch is on screen. Several switches
        before it runs write once, with the step shown last; a close writes
        at once itself (`closeEvent`) and drops the pending one."""
        first = self.__dict__.get("_rm_save_view_pending") is None
        self._rm_save_view_pending = step
        if not first:
            return
        def run(_ref=weakref.ref(self)):
            from ..qt import is_deleted
            w = _ref()
            if w is None or is_deleted(w):
                return
            pending = w.__dict__.pop("_rm_save_view_pending", None)
            if pending is not None:
                w._rm_save_view(pending)
        QTimer.singleShot(self.RM_SAVE_VIEW_AFTER_MS, run)

    @_perf("switch.rm_save_view")
    def _rm_save_view(self, step):
        """Block RM (§6): on a step change and on close, the Step0, Step2 and
        Step4 drafts and the step being shown go into the workspace's
        session.json. Each write on its own, so one failure does not skip the
        rest; returns what could not be written (a caught failure -- "nothing
        to write" is not one)."""
        page = self.__dict__.get("_step0")
        failures = []

        def write(what, fn):
            try:
                fn()
            except Exception as exc:                        # noqa: BLE001
                error_hook.report(exc, f"session: {what} not saved")
                failures.append(what)

        if page is not None and hasattr(page, "rm_save_draft"):
            write("the Step0 draft", lambda: page.rm_save_draft(failures))
        # The SHARED window table, whatever Step1's own draft is doing
        # (its restore may still be pending): windows set in Regions or
        # Step1 and never committed survive a restart (ruling 2026-10-27).
        if page is not None and hasattr(page, "rm_save_shared_windows"):
            write("the shared Intensity windows",
                  lambda: page.rm_save_shared_windows(failures))
        # Step1's draft too, at once: its autosave timer does not outlive
        # a close (acceptance 2026-10-03 #6)
        write("the Step1 draft", lambda: (self._save_step1_session(failures)
                                          if self.loader is not None and self._rm_roi_dir()
                                          else None))
        write("the Step2 / Step4 drafts", self._rm_save_page_drafts)
        write("the applied colours", self._applied_keep_colors)
        write("the applied markers", self._applied_keep_markers)

        def current_step():
            roi = self._rm_roi_dir() or ((getattr(page, "_roi_context", None) or {})
                                         .get("roi_dir") or "")
            if roi and os.path.isfile(os.path.join(roi, "roi_manifest.json")):
                sess = run_store.load_session(roi)
                view = dict(sess.get("view") or {})
                view["current_step"] = step
                run_store.update_session(roi, view=view)
        write("the current step", current_step)
        return failures

    def _rm_save_page_drafts(self):
        """drafts.step2 / drafts.step4 -- not while an opened workspace's
        saved ones wait to be restored (they would be overwritten)."""
        roi = self._rm_roi_dir()
        if not roi or not run_store.project_dir_of(roi):
            return
        sess = run_store.load_session(roi)
        project = run_store.project_dir_of(roi)
        changed = False
        for step, attr, pending in (("step2", "_step2", "_rm_step2_draft_pending"),
                                    ("step4", "_step4", "_rm_step4_draft_pending")):
            if self.__dict__.get(pending):
                continue
            page = self.__dict__.get(attr)
            draft = page.draft() if page is not None and hasattr(page, "draft") else None
            if draft is None:
                continue
            sess = run_store.put_draft(sess, step, dict(
                run_store.to_records(draft, project), edited_against=sess.get("editing")))
            changed = True
        if changed:
            run_store.save_session(roi, sess)

    def _rm_restore_page_draft(self, step, page):
        """Once, on first entering Step2 / Step4 of an opened workspace: its
        saved draft, when edited against the correct run being edited (§6)."""
        pending = f"_rm_{step}_draft_pending"
        if not self.__dict__.get(pending):
            return False
        setattr(self, pending, False)
        roi = self._rm_roi_dir()
        if not roi or page is None or not hasattr(page, "apply_draft"):
            return False
        sess = run_store.load_session(roi)
        draft = (sess.get("drafts") or {}).get(step)
        if not isinstance(draft, dict):
            return False
        if draft.get("edited_against") != sess.get("editing"):
            print(f"[Session] the {step} draft was edited against another Step0 result: "
                  f"kept, not restored")
            return False
        return page.apply_draft(run_store.from_records(draft, run_store.project_dir_of(roi)))

    # ── settings reuse (v17L): Export settings / Apply settings ──────────
    #
    # What Apply settings gave this slide, already in its channel names, is
    # `_applied_settings`, kept in session.json as `applied_settings` (absent
    # when nothing was applied; in memory until a new slide's first Save).
    # Step0's parts are on its page at once. The others wait there until their
    # step is entered; `delivered` names those already put on their page,
    # which from then on are ordinary edits of the user's.

    def _applied_waiting(self, part):
        """The part `part` still to be put on its page, or None."""
        entry = self.__dict__.get("_applied_settings") or {}
        return None if part in (entry.get("delivered") or []) else entry.get(part)

    def _applied_mark(self, *parts):
        """These parts are on their page now."""
        entry = self.__dict__.get("_applied_settings")
        new = [p for p in parts if entry and p not in entry["delivered"]
               and p.partition("_")[0] in entry]
        if new:
            entry["delivered"] += new
            if "segmentation" in new and self.__dict__.get("_rm_step2_applied_from"):
                # the Step3 result Step2 had already taken: after a restart it
                # must not come back over what the user has now
                entry["step2_taken_run"] = run_store.rel(
                    run_store.project_dir_of(self._rm_roi_dir()), self._rm_step2_applied_from)
            self._applied_save()

    def _applied_save(self):
        entry, roi = self.__dict__.get("_applied_settings"), self._rm_roi_dir()
        if entry and roi:
            try:
                run_store.update_session(roi, applied_settings=entry)
            except (OSError, ValueError) as exc:
                error_hook.report(exc, "applied settings not saved")

    def _applied_follow_workspace(self, opened):
        """A workspace was opened: its own applied settings. Step0 was saved
        (or saved as a new workspace): this slide's are written into it."""
        roi = self._rm_roi_dir()
        sess = run_store.load_session(roi) if roi else {}
        if opened:
            entry = self._applied_settings = sess.get("applied_settings")
            if entry:
                if self._applied_waiting("fusion"):
                    self._display.state.adopt_colors(entry["fusion"]["colors"], origin="settings")
                if entry.get("step2_taken_run"):
                    self._rm_step2_applied_from = run_store.resolve(
                        run_store.project_dir_of(roi), entry["step2_taken_run"])
        elif self.__dict__.get("_applied_settings") and roi:
            if self.__dict__.get("_applied_bound") not in (None, (roi, sess.get("editing"))):
                self._applied_take_drafts(*self._applied_bound)
            self._applied_save()
        self._applied_bound = (roi, sess.get("editing"))

    def _applied_take_drafts(self, roi, editing):
        """Step0 was saved to a new result or workspace while saved drafts
        still wait for their step: those are not restored any more. For the
        parts that had been put on their page, what the drafts (of workspace
        `roi`, edited against `editing`) hold of them, the user's later edits
        included, becomes the applied settings and waits for the step again."""
        entry, sess = self._applied_settings, run_store.load_session(roi)
        delivered = set(entry["delivered"])
        if self.__dict__.get("_rm_auto_step1"):
            step1 = self._valid_draft(roi, sess, "step1", editing)
            if "fusion" in delivered and step1.get("fusion_draft"):
                entry["fusion"] = self._fusion_of(step1)
                self._display.state.adopt_colors(entry["fusion"]["colors"], origin="settings")
            if "preseg" in delivered and "preseg" in step1:
                entry["preseg"] = step1["preseg"].get("methods") or []
            delivered -= {"fusion", "preseg"}
        if self.__dict__.get("_rm_step2_draft_pending") and "segmentation" in delivered:
            cfg = self._step2_on_entry(roi, sess, editing)[0]
            if cfg:
                entry["segmentation"] = settings_file.segmentation_of(cfg)
            delivered.discard("segmentation")
        if self.__dict__.get("_rm_step4_draft_pending") and "step4_page" in delivered:
            draft = self._valid_draft(roi, sess, "step4", editing)
            if draft:
                entry["step4"] = self._step4_part(
                    draft if "step4" in delivered else self._step4_with_waiting(draft, entry["step4"]))
            delivered -= {"step4", "step4_page", "step4_markers"}
        entry["delivered"] = [p for p in entry["delivered"] if p in delivered]

    def _applied_keep_colors(self):
        """Colours are on screen from Apply on: until the fusion is on Step1's
        page, one picked since then is the one to keep."""
        fusion = self._applied_waiting("fusion")
        if fusion:
            now = self._display.state.colors(fusion["colors"])
            if now != fusion["colors"]:
                fusion["colors"] = now
                self._applied_save()

    def _applied_to_step1(self):
        fusion, methods = self._applied_waiting("fusion"), self._applied_waiting("preseg")
        if self.loader is None or (fusion is None and methods is None):
            return
        if fusion:
            sess = {"version": fusion_domain.SESSION_SCHEMA_VERSION, "fusion_draft": fusion["draft"],
                    "display_visibility": fusion["visibility"], "channel_colors": fusion["colors"]}
            for which in ("step1", "step2", "step3"):       # as they are: not part of the settings
                sess[f"tma_cores_{which}"] = self._tma_cores_shown(which)
                sess[f"exclusions_{which}"] = self._exclusions_shown(which)
            restored = self._restore_step1_scientific_state(
                sess, source_path=getattr(self.loader, "filepath", ""))
            self._apply_step1_display_state(
                sess, restored.visibility, display_installed=True,
                restore_changed=restored.changed, mode_moved=restored.mode_moved)
        if methods is not None:
            self._preseg_methods.set_methods(methods)
        self._save_step1_session()
        self._applied_mark("fusion", "preseg")

    def _applied_to_step2(self):
        cfg = self._applied_waiting("segmentation")
        if cfg and not self._step2._run_active and self._applied_fill_step2(cfg):
            self._rm_save_page_drafts()
            self._applied_mark("segmentation")

    def _applied_fill_step2(self, cfg):
        return self._step2.apply_draft({"segmentation_config": cfg})

    def _applied_to_step4(self):
        """Filled in stages, each once: the page on the first entry, the
        markers with the first result, the nuclear choices with the first
        result that offers them. What is filled is the user's from then on."""
        part, page = self._applied_waiting("step4"), self._step4
        if not part:
            return
        now, done = page.draft(), self._applied_settings["delivered"]
        # (a result still on the page from another slide is none of this one's)
        ready = page._job is not None and (
            os.path.realpath(page._job.slide) == os.path.realpath(self._step3_slide_path()))
        if not ready and "step4_markers" in done:       # reopened without a result: no list
            done.remove("step4_markers")
        first, markers = "step4_page" not in done, ready and "step4_markers" not in done
        # (without `regions` the old slide could not say: this result's stay)
        nuclear = ready and ("regions" not in part or page._region_checks["nucleus"].isEnabled())
        if not (first or markers or nuclear):
            return
        base, own = part if first else now, part if "regions" in part else now
        page.apply_draft(dict(
            base, prefix=now["prefix"], regions=own["regions"],
            markers=part["markers"] if markers else now["markers"],
            features=[f for f in base["features"] if f != "nuclear_summary"]
            + [f for f in own["features"] if f == "nuclear_summary"]))
        self._rm_save_page_drafts()
        self._applied_mark("step4_page", *(["step4_markers"] if ready else []),
                           *(["step4"] if nuclear else []))

    def _applied_keep_markers(self, relisted=False):
        """While the nuclear choices still wait, the markers as the user has
        them now; `relisted`: the page empties its list for another result,
        so they are filled into the new one."""
        part, page = self._applied_waiting("step4"), self._step4
        if (not part or "step4_markers" not in self._applied_settings["delivered"]
                or self.__dict__.get("_rm_step4_draft_pending") or not page._marker_list.count()):
            return
        part["markers"] = page.draft()["markers"]
        if relisted:
            self._applied_settings["delivered"].remove("step4_markers")
        self._applied_save()

    def _on_step4_markers_listed(self, *_args):
        """A result was opened on the Step4 page itself."""
        if self._current_step == 4 and not self.__dict__.get("_rm_step4_draft_pending"):
            self._applied_to_step4()

    # -- collecting what is on screen ---------------------------------------

    @staticmethod
    def _valid_draft(roi, sess, step, editing):
        d = (sess.get("drafts") or {}).get(step)
        return (run_store.from_records(d, run_store.project_dir_of(roi))
                if isinstance(d, dict) and d.get("edited_against") == editing else {})

    def _fusion_of(self, step1):
        """The Fusion part of a Step1 session."""
        names = self._step0.loader.channel_names()
        draft, visibility = fusion_domain.migrate_session(step1, channels=names)
        colors = step1.get("channel_colors") or {}
        return {"draft": draft, "visibility": {ch: on for ch, on in visibility.items() if ch in names},
                "colors": {ch: c for ch, c in colors.items() if ch in names}}

    def _step2_on_entry(self, roi, sess, editing):
        """(configuration, chosen by the user) entering Step2 would show while
        its draft waits: the result Step3 is using, then the draft, then the
        parameters of the last Generate."""
        viewing = run_store.session_pointers(roi).get("viewing")
        if (viewing and run_store.kind_of(viewing) == "segment" and run_store.is_done(viewing)
                and os.path.abspath(viewing) != os.path.abspath(
                    self.__dict__.get("_rm_step2_applied_from") or ".")):
            cfg = run_store.read_params(viewing).get("segmentation_config")
            if cfg:
                return cfg, True
        draft = self._valid_draft(roi, sess, "step2", editing)
        if draft.get("segmentation_config"):
            return draft["segmentation_config"], draft.get("parameter_source") == "index"
        return load_active_segmentation_params(run_store.settings_dir(roi))[0], True

    @staticmethod
    def _step4_with_waiting(draft, waiting):
        """Step4's `draft`, with what only a result lets the page offer."""
        out = dict(draft, markers=waiting["markers"], features=[
            f for f in draft["features"] if f != "nuclear_summary"] + [
            f for f in waiting["features"] if f == "nuclear_summary"])
        out.pop("regions", None)
        return dict(out, regions=waiting["regions"]) if "regions" in waiting else out

    @staticmethod
    def _step4_part(draft):
        return {k: draft[k] for k in ("statistics", "regions", "features", "csv", "spatialdata",
                                      "distribution", "markers") if k in draft}

    def _settings_parts(self):
        """{part: settings} of what every step holds now, unsaved edits
        included; a part nobody ever set is left out. A step whose saved
        draft, or applied settings, still wait for its page to be entered is
        read from those, never from the page's defaults."""
        parts = self._step0.export_settings()
        roi = self._rm_roi_dir()
        sess = run_store.load_session(roi) if roi else {}
        entered = self.__dict__.get("_steps_entered") or ()     # for this slide

        def made(kind):
            return bool(roi and run_store.list_runs(roi, kind))

        # Step1: the fusion and the pre-segmentation methods
        step1 = {}
        if self.__dict__.get("_rm_auto_step1"):
            path = self._find_step1_session()
            step1 = (self._rm_read_step1_draft(path)[0] if path else None) or {}
        elif self.loader is not None:
            step1 = json.loads(json.dumps(self._step1_session_payload(), default=str))
        fusion = self._applied_waiting("fusion")
        state = self._display.state
        if fusion:
            fusion = dict(fusion, colors=state.colors(fusion["colors"]))
        elif step1.get("fusion_draft"):
            fusion = self._fusion_of(step1)
        if fusion and (fusion["draft"].get("nucleus") or {}).get("channel") \
                and settings_file.fusion_is_set(fusion):
            parts["fusion"] = fusion
        methods = self._applied_waiting("preseg")
        if methods is None and (1 in entered or self.__dict__.get("_rm_auto_step1")):
            methods = (step1.get("preseg") or {}).get("methods")

        # Step2
        cfg, chosen = self._applied_waiting("segmentation"), True
        if not cfg and self.__dict__.get("_rm_step2_draft_pending"):
            if roi:
                cfg, chosen = self._step2_on_entry(roi, sess, sess.get("editing"))
        elif not cfg and 2 in entered:
            draft = self._step2.draft() or {}
            cfg, chosen = draft.get("segmentation_config"), draft.get("parameter_source") == "index"
        segmentation = {}
        if cfg and cfg.get("method"):
            step2 = settings_file.segmentation_of(cfg)
            if chosen or made("segment") or not settings_file.is_default_segmentation(step2):
                segmentation["step2"] = step2
        if methods:
            segmentation["preseg_methods"] = methods
        if segmentation:
            parts["segmentation"] = segmentation

        # Step4
        page, waiting = self._step4, self._applied_waiting("step4")
        # (an extraction locks every control: what each was before counts)
        locked = dict(page._frozen_states or ())

        def on_page(boxes, keys):
            return [k for k in keys if locked.get(boxes[k], boxes[k].isEnabled()) and boxes[k].isChecked()]
        nucleus = page._region_checks["nucleus"]
        offered = 4 in entered and locked.get(nucleus, nucleus.isEnabled())
        step4 = None
        if self.__dict__.get("_rm_step4_draft_pending"):
            step4 = self._valid_draft(roi, sess, "step4", sess.get("editing")) if roi else None
        elif 4 in entered:
            step4 = dict(page.draft(), regions=on_page(page._region_checks, ("nucleus", "cytoplasm")),
                         features=on_page(page._feature_checks, ("morphology", "nuclear_summary")))
        if waiting:
            done = self._applied_settings["delivered"]
            if step4 and "step4_markers" in done and not self.__dict__.get("_rm_step4_draft_pending"):
                waiting = dict(waiting, markers=step4["markers"])
            step4 = self._step4_with_waiting(step4, waiting) if step4 and "step4_page" in done else waiting
        if not step4:
            return parts
        step4 = self._step4_part(step4)
        if not step4["distribution"]:
            step4["markers"] = []           # the list is hidden and used for nothing
        nuclear = [*(step4.get("regions") or []),
                   *(f for f in step4["features"] if f == "nuclear_summary")]
        if (waiting or made("quant") or step4["statistics"] != ["mean", "sum", "std", "min", "max"]
                or "morphology" not in step4["features"]
                or step4["distribution"] or step4["csv"] or step4["spatialdata"]
                # a result with nuclei ticks all three by itself
                or (nuclear != ["nucleus", "cytoplasm", "nuclear_summary"] and (nuclear or offered))):
            # No region ticked is a choice only where they were offered: the
            # page offers them now, or the summary offered with them is ticked,
            # or the applied settings say so.
            if not (step4.get("regions") or offered or "nuclear_summary" in step4["features"]
                    or "regions" in (waiting or {})):
                step4.pop("regions", None)
            parts["step4"] = step4
        return parts

    def _export_settings(self):
        page = self._step0
        if page.loader is None:
            return
        parts = self._settings_parts()
        source = settings_file.slide_info(page.ome_path, page.loader.channel_names(),
                                          page.nucleus_channel)
        dialog = ExportSettingsDialog(self, source["slide"], parts)
        if dialog.exec() != QtWidgets.QDialog.Accepted:
            return
        stem = re.sub(r"(\.ome)?\.[^.]+$", "", source["slide"], flags=re.IGNORECASE)
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Export settings", os.path.join(page.output_dir or "", f"settings_{stem}.json"),
            "Settings (*.json)")
        if not path:
            return
        if not path.lower().endswith(".json"):
            path += ".json"
        try:
            settings_file.write(path, settings_file.build(
                source, {k: parts[k] for k in dialog.parts()}))
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Export settings", f"The settings were not exported.\n\n{exc}")
            return
        print(f"[Settings] exported {dialog.parts()} to {path}")

    def _choose_settings_file(self):
        page = self._step0
        if page.loader is None or self._update_busy_reason():
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Apply settings", page.output_dir or "", "Settings (*.json)")
        if not path:
            return
        try:
            data = settings_file.read(path)
        except ValueError as exc:
            QMessageBox.warning(self, "Apply settings", f"{exc}\n\nNothing was changed.")
            return
        target = settings_file.slide_info(page.ome_path, page.loader.channel_names(),
                                          page.nucleus_channel)
        dialog = ApplySettingsDialog(self, os.path.basename(path), data, target)
        if dialog.exec() != QtWidgets.QDialog.Accepted:
            return
        reason = self._update_busy_reason()
        if reason:                                      # something started while it was open
            QMessageBox.information(self, "Apply settings", f"{reason}. Nothing was changed.")
            return
        self._apply_settings(data, dialog.parts(), dialog.answers(), os.path.basename(path))

    def _apply_settings(self, data, parts, answers, name=""):
        """Put the ticked parts of a checked settings file on this slide."""
        page = self._step0
        try:
            mapped = settings_file.map_to_slide(data, parts, answers, page.loader.channel_names(),
                                                page.nucleus_channel)
        except ValueError as exc:
            QMessageBox.warning(self, "Apply settings", f"{exc}\n\nNothing was changed.")
            return False
        entry = dict(self.__dict__.get("_applied_settings") or {}, file=name,
                     applied_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        new = {}
        if "fusion" in mapped:
            new["fusion"] = mapped["fusion"]
            entry["nucleus"] = mapped["fusion"]["draft"]["nucleus"]["channel"]
        if "segmentation" in mapped:
            new.update({k: mapped["segmentation"][old] for k, old in
                        (("segmentation", "step2"), ("preseg", "preseg_methods"))
                        if old in mapped["segmentation"]})
        if "step4" in mapped:
            new["step4"] = mapped["step4"]
        entry.update(new)
        entry["delivered"] = [p for p in entry.get("delivered") or [] if p.partition("_")[0] not in new]
        # Written first: when that fails, nothing on screen has changed yet.
        # (A slide not saved yet has no workspace: its first Save writes it.)
        roi = (page._roi_context or {}).get("roi_dir") or ""
        if roi and os.path.isfile(os.path.join(roi, "roi_manifest.json")):
            try:
                run_store.update_session(roi, applied_settings=entry)
            except (OSError, ValueError) as exc:
                QMessageBox.warning(self, "Apply settings",
                                    f"The settings were not applied; nothing was changed.\n\n{exc}")
                return False
        self._applied_settings = entry
        fusion = mapped.get("fusion")
        page.apply_settings(mapped, entry["nucleus"] if fusion else "", (fusion or {}).get("colors"))
        print(f"[Settings] applied {sorted(mapped)} from {name}")
        return True

    def _toggle_theme(self):
        app = QApplication.instance()
        old_name = theme.current_name()
        name = "light" if old_name == "dark" else "dark"
        theme.apply(app, name)
        old_hover = theme.tokens.THEMES[old_name]["hover"]
        new_hover = theme.tokens.THEMES[name]["hover"]
        for button in self.findChildren(QPushButton):
            if button.property("ds") == "patch_color":
                button.setStyleSheet(button.styleSheet().replace(
                    f"QPushButton:hover{{background:{old_hover};}}",
                    f"QPushButton:hover{{background:{new_hover};}}"))
        from .step1_presegmentation.patches_panel import PatchTile
        for tile in self.findChildren(PatchTile):
            tile._restyle()
        for label in self.findChildren(QLabel):
            title = label.property("block01_step_title")
            if title:
                step, _, caption = str(title).partition(" — ")
                label.setText(theme_widgets.step_title_html(step, caption) if caption else str(title))
        from .batch_step4_dialog import BatchStep4Dialog
        for dialog in self.findChildren(BatchStep4Dialog):
            dialog.refresh_theme()
        QtCore.QSettings("Block01", "Block01").setValue(theme.SETTINGS_KEY, name)

    def _update_busy_reason(self):
        reason = self._busy_reason()
        if reason:
            return reason
        page = self.__dict__.get("_step0")
        if page is not None:
            if page.production_correction_busy():
                return "Step0 correction is running"
            if page.geometry_persist_busy():
                return "Step0 geometry is being saved"
        from .tma import workers
        if any(worker.isRunning() for worker in list(workers.LIVE)):
            return "Regions Find cores is running"
        return None

    def _start_update_check(self):
        reason = self._update_busy_reason()
        if reason:
            QMessageBox.information(self, "Update", f"{reason}. Please wait for the task to finish before updating.")
            return
        self._update_action.setEnabled(False)
        signals = self._update_signals
        repo = Path(__file__).resolve().parents[1]
        def check():
            from ..scripts import block01_update
            try:
                decision, error = block01_update.check(repo), ""
            except Exception as exc:
                decision, error = None, str(exc)
            try:
                signals.result.emit(decision, error)
            except RuntimeError:
                pass
        threading.Thread(target=check, daemon=True).start()

    def _update_checked(self, decision, error):
        self._update_action.setEnabled(True)
        if self._update_closing:
            return
        if error:
            QMessageBox.warning(self, "Update", error)
            return
        if decision["head"] == decision["target"]:
            QMessageBox.information(self, "Update", "Already up to date.")
            return
        reason = self._update_busy_reason()
        if reason:
            QMessageBox.information(self, "Update", f"{reason}. Please wait for the task to finish before updating.")
            return
        log = Path(__file__).resolve().parents[1] / ".block01" / "update.log"
        answer = QMessageBox.question(self, "Update", f"FusionFlux will close, update and restart. Unsaved drafts are saved according to the usual closing rules.\n\nLog: {log}\n\nContinue?", QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer == QMessageBox.Yes:
            self._update_pending = decision
            self.close()

    def closeEvent(self, event):
        self._update_closing = True
        # Regions, FIRST (before anything is stopped): the page's draft is
        # written and its job (finding cores) asked to stop, not waited for;
        # one still running refuses this close with nothing stopped yet, and
        # the window tries again by itself until it has ended.
        regions = self.__dict__.get("_regions")
        if regions is not None and not regions.shutdown(timeout_ms=0):
            event.ignore()
            self.prev_status.setText("Waiting for Regions to finish its job…")
            print("[Regions] a Regions job is still running; closing when it ends")
            QtCore.QTimer.singleShot(500, self.close)
            return
        # Saved on every attempt (a retry writes the newest state); a
        # failure is asked about only once the close is otherwise certain.
        self.__dict__.pop("_rm_save_view_pending", None)     # written here, now
        save_failures = self._rm_save_view(self.__dict__.get("_current_step"))
        if self._perf_heartbeat is not None:
            self._perf_heartbeat.stop()
            self._perf_heartbeat = None
        # Before the loaders, because it is the cheapest thing here to stop
        # and it holds the dataset's arrays.
        self._stop_compose_worker("the main window is closing")
        # Block01's own, PHASE ONE ONLY: new frame requests are refused so
        # nothing re-arms behind the stop, and nothing is destroyed yet. This
        # close can still be refused a few lines down -- a live overview read
        # cannot be interrupted -- and a window that goes on living must go
        # on having its two shared windows and a coordinator that can draw.
        # The irreversible half is `finalize_close`, at the accept.
        self._display.begin_close("the main window is closing")
        # Step0's own background workers: the geometry writer and the patch
        # readers. Both are request-only, so this neither joins a thread nor
        # can be refused; what it buys is that neither emits into a window
        # that is going away.
        page = self.__dict__.get("_step0")
        stop = getattr(page, "stop_background_jobs", None)
        if stop is not None:
            stop()
        # The sink is NOT shut down here. It closes once, at the end of this
        # method, after every managed loader has physically finished and its
        # own `job.end` is queued -- a shutdown before that is followed by
        # loader lines that start a second writer on a file the first one
        # closed, and a close attempt that ends in `event.ignore()` would
        # stop and restart the writer on every retry.
        self._stop_all_loaders()
        # The pre-segmentation run: Stop, and no engine process left behind;
        # the montage: its thread ends and its caches are emptied.
        self._close_preseg_job()
        self._close_montage_supply()
        # A fusion job outlives the window unless it is asked to stop and then
        # held: destroying a running QThread is what produces
        # "QThread: Destroyed while thread is still running".
        self._retire_fusion_worker("the main window is closing")
        for worker in list(self._retired_fusion_workers):
            self._drop_retired_fusion_worker(worker)
        if any(w.isRunning() for w in self._retired_fusion_workers):
            # Closing now would destroy a QThread that is still running. Hold
            # the window open and try again; the job was already asked to stop.
            event.ignore()
            # The window goes on living, so its shared windows go on working.
            self._display.resume()
            self._fusion_lbl.setText("Waiting for the fusion job to stop…")
            QtCore.QTimer.singleShot(500, self.close)
            return
        # retired patch loaders too: each ends its current read on its own
        # (and its perf-trace `job.end` must precede the sink's shutdown)
        self._retired_loaders = {t for t in self._retired_loaders if t.isRunning()}
        if self._patch_loaders or self._retired_loaders:
            event.ignore()
            self._display.resume()
            self.prev_status.setText("Waiting for preview loaders to stop…")
            QtCore.QTimer.singleShot(500, self.close)
            return
        # An overview read cannot be interrupted -- it is one blocking call
        # inside the loader -- so the panels keep their workers alive until
        # those physically finish (see `overview_panel`). That keep-alive only
        # moves the problem to interpreter teardown unless the APPLICATION
        # waits for them too: at exit, module teardown releases a running
        # QThread and the process aborts. Same treatment as the fusion job and
        # the patch loaders: hold the window open and try again, rather than
        # block the GUI for seconds. Nothing here waits on a Load, a hidden
        # popup or a gesture -- only on closing the application.
        live_reads = [w for w in overview_panel.live_overview_workers()
                      if w.isRunning()]
        if live_reads:
            event.ignore()
            self._display.resume()
            self.prev_status.setText(
                f"Waiting for {len(live_reads)} tissue overview read(s) to "
                f"finish…")
            QtCore.QTimer.singleShot(500, self.close)
            return
        # Step2's segmentation: the same treatment -- asked to stop, never
        # waited for on the GUI thread; the window retries until it has ended
        # (and with it any engine process it started).
        step2 = self.__dict__.get("_step2")
        if step2 is not None and step2.stop_background_jobs():
            event.ignore()
            self._display.resume()
            self.prev_status.setText("Waiting for Step2 segmentation to stop…")
            QtCore.QTimer.singleShot(500, self.close)
            return
        # Block A6 G4: Step4's extraction, the same treatment.
        step4 = self.__dict__.get("_step4")
        if step4 is not None and step4.stop_background_jobs():
            event.ignore()
            self._display.resume()
            self.prev_status.setText("Waiting for Step4 feature extraction to stop…")
            QtCore.QTimer.singleShot(500, self.close)
            return
        # Every gate that retries has passed: the one question about a
        # session that could not be fully saved comes here, at most once per
        # close the user started (docs/v17_small_review_items_plan.md §4.2).
        if save_failures:
            what = ", ".join(dict.fromkeys(save_failures))
            answer = QtWidgets.QMessageBox.question(
                self, "Close Block01",
                f"The session could not be fully saved ({what}).\n\n"
                "Close anyway? What could not be saved will be lost.",
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                self._update_pending = None
                self._update_closing = False
                event.ignore()
                self._display.resume()
                # This close retired a running fusion job (it has ended by
                # now: the gate above waited for it); its own completion can
                # no longer unlock Step1, so the window that stays does.
                # Only `_lock_ui` disables `config`.
                if self.__dict__.get("_fusion_worker") is None and not self.config.isEnabled():
                    self._unlock_ui()
                    self._fusion_lbl.setText("Fusion was stopped when the window was closing")
                return
        # Accepted: no error notice may pop up behind the closing window,
        # and one already open goes with it.
        self._update_close_accepted = True
        error_hook.set_closing(True)
        self._step1_ahead_off = True         # nothing more is prepared ahead
        self._stop_step1_ahead()
        # The close is CERTAIN from here: nothing above can refuse it any
        # more. Now the irreversible half -- the compose thread is retired and
        # the two shared windows are closed, once.
        self._display.finalize_close("the main window is closing")
        # STEP1'S WHOLE-SLIDE VIEWER, in the same irreversible half and for
        # the same reason: it owns a compose executor, a scheduler and a raw
        # handle that nothing else here stops -- and a window whose close is
        # REFUSED above (a running fusion job, a live overview read) must go
        # on drawing, which a torn-down viewer cannot do.
        mount = getattr(self, "_step1_mount", None)
        if mount is not None:
            try:
                mount.close()
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step1-Viewer] close failed: {exc}")
            self._step1_mount = None
        # ...and Step3's (block 2c-2), for the same reasons.
        mount3 = self.__dict__.get("_step3_mount")
        if mount3 is not None:
            try:
                mount3.close()
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step3-Viewer] close failed: {exc}")
            self._step3_mount = None
        # ...and Regions' (docs/region_qc_module_plan.md §2).
        host = self.__dict__.get("_regions_view")
        if host is not None:
            host.forget()
        # ...and Step2's DAPI picture (docs/f5_tma_display_plan.md part 3).
        if self.__dict__.get("_step2_viewer") is not None:
            self._step2_viewer.close()
        # The sink closes LAST, and finally: every loader has reported its own
        # `job.end` by now, so nothing is left to write and nothing can start
        # a second writer on a file the first one closed. Bounded, because a
        # window must not stay open on a disk.
        perf_trace.shutdown(final=True)
        super().closeEvent(event)

    # ── Rendering (pure numpy, no disk IO) ──────────────────────────

    def _save_patch_preview_view_state(self):
        try:
            vr = self.prev_vb.viewRange()
            return {
                "view_range": [[float(vr[0][0]), float(vr[0][1])], [float(vr[1][0]), float(vr[1][1])]],
                "transform": QtGui.QTransform(self.prev_vb.transform()),
            }
        except Exception:
            return None

    def _restore_patch_preview_view_state(self, state):
        if not state:
            return
        try:
            vr = state.get("view_range")
            if vr and len(vr) == 2:
                self.prev_vb.disableAutoRange()
                self.prev_vb.setRange(xRange=vr[0], yRange=vr[1], padding=0)
                print(f"[Step1-preview] restored_view_range={self.prev_vb.viewRange()}")
        except Exception:
            pass

    def save_patch_view_state(self):
        return self._save_patch_preview_view_state()

    def restore_patch_view_state(self, state):
        self._restore_patch_preview_view_state(state)

    # ── preview mode, overlay rendering ────────────────────────────────
    def set_preview_mode(self, mode, force=False, reconcile=True):
        """Switch between the multi-channel overlay and the fusion preview.

        Ticks, weights, colours, the current channel and the camera are left
        alone; no fusion worker is started. The two modes do not need the same
        channels, though, so entering one reads the ones it is missing —
        unless `reconcile=False`, which is for a caller that is about to
        restore more state and wants a single load and a single redraw at the
        end of it.
        """
        mode = STEP1_PREVIEW_FUSION if mode == STEP1_PREVIEW_FUSION else STEP1_PREVIEW_OVERLAY
        changed = (mode != self._step1_preview_mode)
        self._step1_preview_mode = mode
        self._btn_mode_overlay.setChecked(mode == STEP1_PREVIEW_OVERLAY)
        self._btn_mode_fusion.setChecked(mode == STEP1_PREVIEW_FUSION)
        # Step3's pair is the same pair (block 2c-1): checked here every time,
        # because clicking a checked checkable button unchecks it.
        for name, want in (("_btn_step3_mode_overlay", STEP1_PREVIEW_OVERLAY),
                           ("_btn_step3_mode_fusion", STEP1_PREVIEW_FUSION)):
            btn = self.__dict__.get(name)
            if btn is not None:
                btn.setChecked(mode == want)
        montage = self.__dict__.get("_preseg_montage")
        if montage is not None:
            montage.set_mode(mode)                # its two buttons are these two
        if changed:
            self._schedule_montage()              # the montage follows the mode
        if (changed or force) and reconcile:
            # The two modes need different channels.  Arriving in fusion with
            # only the overlay's channels in hand would sit on "Preparing"
            # forever unless the missing ones are asked for here.
            self._ensure_channels_cached(self._preview_patch_idx)
            self._refresh_patch_preview(reset_view=False)
            # The popup follows the mode: Overlay and Fusion are two pictures
            # of the same slide, and the navigator showing the other one is
            # the disagreement this request removes. Nothing is rebuilt --
            # same popup, same camera, same ROI and patch artists.
            self._display.coordinator.request_frame(kind="mode")
            # ...and the whole-slide viewer, through the ONE binding: the
            # two buttons are the same two buttons, and Overlay and Fusion
            # are one `set_mode` away from each other.
            mount = getattr(self, "_step1_mount", None)
            if mount is not None:
                mount.set_mode(mode)
            # Step3's viewer takes the same mode (block 2c-2); a paused one
            # records it and composes it when it is looked at again.
            mount3 = self.__dict__.get("_step3_mount")
            if mount3 is not None:
                mount3.set_mode(mode)
            if self.__dict__.get("_regions_view") is not None:
                self._regions_view.set_mode(mode)
            self._schedule_step1_session_save()

    def _drop_overlay_cache_for(self, patch_idx):
        """Forget one patch's remapped images; its raw pixels went too.

        The fusion signals for that patch go with them: they are keyed by
        (patch, channel) so this evicts exactly that patch, and their weak
        references would not keep the dropped arrays alive in any case.
        """
        self._overlay_display_cache.drop_patch(patch_idx)
        self._signal_cache.drop_patch(patch_idx)

    @_perf("restore.refresh_patch_preview")
    def _refresh_patch_preview(self, reset_view=False):
        """Draw whichever preview the current mode asks for.

        Nothing at all while the whole-slide viewer is the picture: the old
        renderer is hidden behind it, and composing a frame for a hidden
        widget is work with no reader.
        """
        if self._step1_whole_slide_active():
            return
        with perf_trace.span("step1.frame", mode=self._step1_preview_mode,
                             patch=self._preview_patch_idx,
                             reset_view=bool(reset_view)):
            if self._step1_preview_mode == STEP1_PREVIEW_OVERLAY:
                self._render_overlay_patch(reset_view=reset_view)
            else:
                self._render_current_patch(reset_view=reset_view)

    _DISPLAY_KEYS = ("min", "max", "brightness", "contrast", "gamma")

    def _display_window_for(self, channel, remap):
        """The Min/Max/Gamma this channel is shown with, and a key for it.

        The Step0 Intensity window owns these numbers when it has them.  A
        channel it never touched gets a percentile window instead of the raw
        full range, which would otherwise wash the overlay out.

        The key carries the VALUES, not their provenance: a slider moved in the
        Intensity window changes the numbers while the source stays "step0", so
        a key made of labels would keep handing back yesterday's pixels.
        """
        params = (remap or {}).get(channel)
        if params:
            key = tuple((name, _round_display_value(params.get(name)))
                        for name in self._DISPLAY_KEYS)
            return dict(params), key
        return None, ("auto",)

    def _overlay_gray(self, patch_idx, channel, arr, remap):
        """This channel as a [0,1] image, remapped once and kept.

        A thin delegate: the arithmetic and the caching rules live in
        `core.preview_compose`, so the background frame worker runs the same
        code with its own cache instead of a copy of this one.
        """
        return preview_compose.channel_gray(
            patch_idx, channel, arr, remap, self._overlay_display_cache,
            span=perf_trace.span)

    def _effective_fusion_config(self):
        """The one configuration both previews and every Save consume.

        Straight from the MODEL: the enabled subset, with the disabled
        channels' groups and weights still held so enabling one brings its own
        numbers back. Display visibility has no vote in it -- that was the
        coupling B3 removed.
        """
        return self._display.fusion.effective_config()

    def _overlay_weight(self, channel):
        """How strongly a ticked channel shows: the same 0..1 the fusion uses.

        The nucleus carries its own weight rather than a group's, and a channel
        in several groups shows at the strongest of them, which is what the
        fusion's max-over-groups does with it too.
        """
        nuc_ch, nuc_w = self._display.fusion.nucleus()
        if channel == nuc_ch:
            return float(nuc_w or 0.0)
        groups = self._display.fusion.groups()
        group_weights = self.config.get_group_weights()
        best = 0.0
        for gname, ch_weights in groups.items():
            if channel not in ch_weights:
                continue
            gw = float(group_weights.get(gname, 1.0) or 0.0)
            best = max(best, gw * float(ch_weights[channel] or 0.0))
        return min(max(best, 0.0), 1.0)

    def _render_overlay_patch(self, reset_view=False):
        """Additively blend the ticked channels in their own colours, each at
        its own weight.

        One set of numbers for both previews. The overlay used to ignore the
        weight while the fusion ignored the tick, so the same panel described
        two different pictures and neither matched what a Save would write.
        Weight is strength here and contribution there; the channels are the
        ticked ones in both.
        """
        idx = self._preview_patch_idx
        cache = self._patch_channel_cache.get(idx) or {}
        ticked = self.config.visible_channels()
        if not ticked:
            self.prev_img.clear()
            self.prev_status.setText(
                "No visible channels — tick a channel to show it.")
            return
        ready = [ch for ch in ticked if ch in cache]
        if not ready:
            self.prev_img.clear()
            self.prev_status.setText("Loading channels…")
            return

        # Only what this frame draws: `ready` is ticked AND in cache.
        remap = self._display_mapping(channels=ready)
        arrays = {ch: cache[ch] for ch in ready}
        weights = {ch: self._overlay_weight(ch) for ch in ready}
        colors = {ch: _hex_to_rgb01(self.config.channel_color(ch))
                  for ch in ready}
        # The arithmetic lives in `core.preview_compose`, so the background
        # frame worker runs the SAME code rather than a copy of it -- a second
        # copy is how the screen and the saved file drifted apart once
        # already.
        with perf_trace.span("step1.compose", channels=len(arrays)):
            rgb = preview_compose.overlay_rgb_u8(
                idx, arrays, remap, colors, weights,
                self._overlay_display_cache, span=perf_trace.span)
        if rgb is None:
            self.prev_img.clear()
            self.prev_status.setText(
                "No visible channels — tick a channel to show it.")
            return

        first_load = (self.prev_img.image is None)
        preserve = not (first_load or reset_view)
        state = self._save_patch_preview_view_state() if preserve else None
        with perf_trace.span("step1.setImage", kind="overlay"):
            self.prev_img.setImage(rgb, autoLevels=False)
        if first_load or reset_view:
            self.prev_vb.autoRange()
        else:
            self._restore_patch_preview_view_state(state)
        missing = [ch for ch in ticked if ch not in cache]
        self.prev_status.setText(
            f"Overlay: {len(ready)} channel(s)"
            + (f"  ({len(missing)} still loading)" if missing else ""))

    def _on_channel_visibility_changed(self, channel, visible):
        """A DISPLAY tick changed what is drawn.

        The picture, and nothing else. This handler used to end by
        recomputing the settings state, because the same tick also decided
        the effective configuration -- so looking at one channel instead of
        another could make a saved project say `Unsaved` and get a search
        refused. Since B3 the configuration does not contain the answer to
        this question, so there is nothing here to make stale.
        """
        if self._restoring_display_state:
            return
        # STEP1'S OWN TICK ONLY. The tick is per step since the 2026-09-16
        # ruling, and a Step0 tick announced here would load channels for and
        # redraw Step1's picture from a decision made in another step.
        # `_resync_step1_display_from_state` replays Step1's own answers when
        # it comes back on screen.
        if not self._display_scope_is_step1():
            if self.__dict__.get("_current_step") == self.REGIONS_STEP:
                # §13.7: Regions' own tick redraws Regions' Tissue preview
                self._display.coordinator.request_frame(kind="visibility", channel=channel)
            return
        if visible:
            # Showing a channel again is the user asking for it, so a previous
            # failure stops standing in the way.
            for failed in self._failed_channels.values():
                failed.discard(channel)
            self._ensure_channels_cached(self._preview_patch_idx)
        self._refresh_patch_preview(reset_view=False)
        # A tick changes which channels the whole-slide thumbnail composites,
        # and the ones it has never held are asked for in the background by
        # the snapshot rather than read here.
        self._display.coordinator.request_frame(kind="visibility",
                                                channel=channel)
        self._schedule_step1_session_save()

    @staticmethod
    def _source_identity(path):
        """The stable identity of the slide at `path`, or None.

        The same one the display state uses -- canonical path plus source
        fingerprint -- so the two halves of Block01 agree about which dataset
        is current. An unresolvable path gets an ephemeral identity, which is
        new every time: an unprovable source never inherits another slide's
        project.
        """
        path = str(path or "")
        if not path:
            return None
        return (display_identity.resolve_identity(path)
                or display_identity.ephemeral_identity(path))

    def _bind_fusion_dataset(self, path, reason=""):
        """Bind the fusion draft to the slide at `path`. Fail closed: with no
        path at all there is no dataset, so the project is discarded."""
        identity = self._source_identity(path)
        if identity is None:
            return self._display.fusion.discard_dataset_state(
                reason or "no source path")
        return self._display.fusion.bind_dataset(identity, reason=reason)

    def _on_fusion_draft_changed(self):
        """The scientific draft moved. ONE refresh, once per command.

        Keyed by the model's draft revision: a command that also reaches this
        window through the panel's own `config_changed` is refreshed for the
        revision it produced, not once per signal. A restore that installs a
        whole project is one revision too.
        """
        if self._restoring_display_state:
            return
        rev = self._display.fusion.draft_revision()
        if rev == getattr(self, "_fusion_refresh_rev", None):
            return
        self._fusion_refresh_rev = rev
        self._refresh_for_draft()

    def _on_session_restored(self, result):
        """A session restore finished, both owners final: refresh ONCE.

        The transaction's own completion notice, and the only thing this
        window follows for a restore. The per-owner signals are suppressed
        for it -- the draft one by `_restoring_display_state`, the display
        fields by not being a user action -- so this is the single refresh,
        the single frame request and the single session save a restore gets,
        whether the science moved, the display moved, or both.
        """
        self._fusion_refresh_rev = self._display.fusion.draft_revision()
        # The frame clock follows the display state itself: a restore that
        # installed one answered it with ONE frame already, and asking again
        # here is the second request a restore must not make.
        self._refresh_for_draft(
            request_frame=not getattr(result, "display_announced", False))

    def _refresh_for_draft(self, request_frame=True):
        """The refresh one scientific command gets. Called once per command."""
        self._ensure_channels_cached(self._preview_patch_idx)
        # COALESCED, never composed here: ten slider steps leave one frame,
        # and none of them on the GUI thread.
        self._schedule_preview_update()
        if request_frame:
            self._display.coordinator.request_frame(kind="weight")
        if self._display.coordinator.active_context_id() != _CTX_STEP1:
            # Step1 is not composing, so nothing else would rebuild the spec
            # and the shared picture would keep the value the user has just
            # changed away from.
            self._refresh_published_render_spec()
        self._update_fusion_settings_state()
        self._schedule_step1_session_save()

    def _on_current_channel_changed(self, channel):
        """The channel being edited changed: point Intensity at it."""
        if self._restoring_display_state:
            return
        self._ensure_channels_cached(self._preview_patch_idx)
        # Through Block01's display layer. This used to be
        # `self._step0.focus_intensity_on(...)` -- one step reaching into
        # another for a window neither of them owns.
        self._display.focus_intensity(channel)
        self._schedule_step1_session_save()

    def _on_display_mapping_changed(self, channel):
        """One channel's Min/Max/Gamma moved: drop only that channel's pixels.

        Both previews map through these numbers, so both follow them. Only the
        overlay used to redraw, which left the fusion preview showing the
        window the user had just moved away from until something else forced a
        redraw. Coalesced like every other state change: a slider drag leaves
        one composite of where the user stopped.
        """
        if not channel:
            return
        rev = perf_trace.REVISIONS.bump("display_mapping")
        perf_trace.mark("step1.mapping_in", channel=channel, rev=rev)
        # Only this channel's arrays: every other channel is the same pixels
        # through the same numbers.
        self._overlay_display_cache.drop_channel(channel)
        self._signal_cache.drop_channel(channel)
        if self._display.fusion.committed_hash():
            if self._current_step == 1:
                self._queue_fusion_settings_state()
            else:
                self._fusion_state_owed = True
        if self._current_step != 1:
            self._legacy_preview_owed = True
            return
        if channel in self.config.visible_channels():
            self._schedule_preview_update()
        # The thumbnail maps through the same numbers and follows them
        # through the shared state, which requests its frame -- so this
        # window does not have to remember to. The compose worker keys its
        # cache by the window's VALUES, so a moved window misses for this
        # channel and every other channel hits; the raw whole-slide arrays
        # are not re-read.

    def _on_channel_color_changed(self, channel, color):
        """One colour, wherever it is changed.

        The Intensity window draws its histogram in the channel's colour and
        used to take Step0's palette while the overlay used this panel's, so
        the same channel came up in two colours. Step1 owns the overlay colour,
        so it is pushed; and a colour changed in the Intensity window comes
        back the same way.
        """
        if self._restoring_display_state:
            return
        # The panel has already written Block01's shared state, which is what
        # every view reads; `_on_shared_channel_color_changed` is where the
        # pictures follow. Nothing is pushed at Step0 from here -- two steps
        # emitting at each other is how one channel came to have two colours.
        self._display.state.set_color(channel, color, origin="step1")
        self._schedule_step1_session_save()

    def _on_step0_channel_color_changed(self, channel, color):
        """A colour picked in the Intensity window (or Step0) comes back.

        Kept as the adapter for Step0's own signal, and it does one thing:
        settle the value in the shared state. Whether that CHANGES anything
        is the state's decision, so an echo of a colour Step1 just chose ends
        here instead of starting a second lap.
        """
        if self._restoring_display_state or not channel:
            return
        self._display.state.set_color(channel, color, origin="step0")

    @_perf("restore.ensure_channels_cached")
    def _ensure_channels_cached(self, idx):
        """Read what this patch is missing — only that, and only once.

        NOT WHILE THE WHOLE-SLIDE VIEWER IS THE PICTURE. The patch cache
        feeds the old renderer, which is hidden behind it; reading a panel's
        worth of patch channels for a picture nobody can see is exactly the
        cost C4 removes. The path itself stays -- it is the rollback -- and
        it reads again the moment it is back on screen.

        A channel whose read already failed for this patch is left alone: the
        retry would fail the same way.  A channel wanted while another load is
        in flight is remembered BY NAME, so the outcome of that load, good or
        bad, cannot take the new request with it.
        """
        if self.loader is None or idx < 0 or idx >= len(self._all_patches):
            return
        if self._step1_whole_slide_active():
            return
        needed = self._needed_channels()
        if not needed:
            return
        cache = self._patch_channel_cache.get(idx) or {}
        failed = self._failed_channels.get(idx, set())
        missing = [ch for ch in needed if ch not in cache and ch not in failed]
        if not missing:
            if all(ch in cache for ch in needed):
                self._patch_load_ready.add(idx)
            return
        loader = self._patch_loaders.get(idx)
        if loader is not None and loader.isRunning():
            # One loader per patch.  Whatever this one is not fetching is
            # remembered until it leaves the slot.
            inflight = self._loader_channels.get(idx, set())
            wanted = {ch for ch in missing if ch not in inflight}
            if wanted:
                self._pending_channel_demand.setdefault(idx, set()).update(wanted)
            return
        self._pending_channel_demand.pop(idx, None)
        perf_trace.mark("loader.start", who="_ensure_channels_cached",
                        patch=idx, channels=len(missing),
                        running=sum(1 for t in self._patch_loaders.values()
                                    if t.isRunning()))
        self._start_loader_for(idx, needed=missing)

    def _show_intensity_window(self):
        """Open the shared Intensity window on the current channel.

        Through Block01's display layer, and only through it. There is one
        Intensity window for the process and one set of Min/Max/Gamma behind
        it, editable from every step; `show_intensity` points it at the
        channel, so nothing here reaches into Step0 to do it a second time.
        """
        if self.__dict__.get("_current_step") == self.REGIONS_STEP:
            # §13: Regions' own current channel (the Step1 panel ignores it)
            return self._display.show_intensity(self._display.state.selected_channel())
        return self._display.show_intensity(self.config.current_channel())

    def _render_current_patch(self, reset_view=False):
        """Compute and display fusion for the currently selected patch from cache.

        reset_view=True  → call autoRange() (used when switching to a new patch).
        reset_view=False → keep the current zoom/pan (used on weight changes).
        """
        idx = self._preview_patch_idx
        if idx not in self._patch_load_ready:
            if idx < 0 or idx >= len(self._all_patches):
                self.prev_img.clear()
                self.prev_status.setText("No patch selected")
            else:
                self.prev_status.setText("Loading patch...")
            return
        cache = self._patch_channel_cache.get(idx)
        if not cache:
            self.prev_status.setText("Loading patch...")
            return
        missing = [ch for ch in self._needed_channels() if ch not in cache]
        if missing:
            # Drawing now would publish a nucleus-only picture that looks like
            # the finished fusion.  Keep whatever is on screen and say so.
            self.prev_status.setText(
                f"Preparing fusion — {len(missing)} channel(s) still loading…")
            return
        # The EFFECTIVE configuration: an unticked channel is out of the
        # picture, so it is out of the fusion too. The preview used to read
        # weights alone, so a channel the user had hidden still went into the
        # fused result and into fused.zarr.
        effective = self._effective_fusion_config()
        groups = {name: dict(data.get("channels") or {})
                  for name, data in (effective.get("groups") or {}).items()}
        group_weights = {name: float(data.get("group_weight", 1.0) or 0.0)
                         for name, data in (effective.get("groups") or {}).items()}
        nuc = effective.get("nucleus") or {}
        nuc_ch, nuc_w = nuc.get("channel", ""), float(nuc.get("weight", 0.0) or 0.0)
        shape = next(iter(cache.values())).shape

        # Reflect the manual Channel Remap (Step0) in the on-screen preview too,
        # mirroring the disk FullFusionWorker: conditioned channels use
        # apply_channel_remap (Min/Max/Gamma); others use the percentile norm.
        # Map each channel once, then hand the signals to THE fusion core.  The
        # arithmetic below used to be written out here as well; a second copy of
        # it is how the screen and the saved file drifted apart.
        wanted = {nuc_ch} if nuc_ch else set()
        for ch_weights in groups.values():
            wanted.update(ch_weights.keys())
        # Only the channels this frame fuses, and only those already in cache:
        # asking for the rest makes the render callback seed an automatic
        # window per channel from whole-slide pixels (7.47 s of one measured
        # frame).
        remap = self._display_mapping(
            channels=[ch for ch in wanted if ch in cache])
        with perf_trace.span("step1.signals", channels=len(wanted)):
            signals = {ch: self._preview_channel_signal(ch, cache[ch], remap)
                       for ch in wanted if ch in cache}
        with perf_trace.span("step1.fuse", channels=len(signals)):
            cyto, nuc = fuse_channels(signals, groups, group_weights,
                                      nuc_ch, nuc_w)
        if cyto is None:
            cyto = np.zeros(shape, dtype=np.float32)
            nuc = np.zeros(shape, dtype=np.float32)

        if float(cyto.max()) <= 0.0 and float(nuc.max()) <= 0.0:
            # Say so; do not draw something else. Substituting the raw nucleus
            # here was a second set of fusion semantics that the disk worker
            # does not have, so an all-zero configuration looked different on
            # screen from the file it would save.
            self.prev_status.setText(
                "This configuration fuses to nothing: every weight is 0.")

        if cyto is None and nuc is None:
            return
        rgb = self.fusion.to_rgb(cyto, nuc)
        rgb_u8 = (np.clip(rgb, 0, 1) * 255).astype(np.uint8) if rgb.dtype.kind == "f" else np.asarray(rgb, dtype=np.uint8)
        print("[Step1-FusionPreview] update image only, masks ignored")
        print("[Step1-FusionPreview] no mask overlay rendered")

        # Only reset view on first load or explicit patch switch;
        # weight/group changes preserve the current zoom & pan.
        first_load = (self.prev_img.image is None)
        preserve_view = not (first_load or reset_view)
        state = None if not preserve_view else self._save_patch_preview_view_state()
        print(f"[Step1-preview] preserve_view={preserve_view}")
        print(f"[Step1-preview] old_view_range={(state or {}).get('view_range')}")
        print(f"[Step1-preview] reset_view={bool(first_load or reset_view)}")
        with perf_trace.span("step1.setImage", kind="fusion"):
            self.prev_img.setImage(rgb_u8, autoLevels=False)
        if first_load or reset_view:
            self.prev_vb.autoRange()
        else:
            self._restore_patch_preview_view_state(state)

    def _on_cfg_changed(self):
        """The channel panel says its configuration moved.

        THE SAME refresh as any other scientific command, through the same
        owner: the panel and the model both announce a row edit, and doing
        the work twice queued two frames for one drag step. Whichever notice
        arrives first does it for that draft revision; the second finds the
        revision already refreshed and returns.
        """
        self._on_fusion_draft_changed()

    def _reset_frame_clock(self):
        """Forget everything the frame clock was doing.

        Stopping the timer is not enough: a pending revision, a merge count
        or an `in_flight` left standing from the old dataset would make the
        new one's first input believe a frame is already due (or already
        running, which silently drops it). The time base goes too, so the
        first input after a dataset switch is a leading edge rather than a
        slot measured from the previous slide's last frame.
        """
        try:
            self._prev_timer.stop()
        except RuntimeError:
            pass
        self._preview_update_pending = False
        self._frame_pending_rev = None
        self._frame_drawing_rev = None
        self._frame_coalesced = 0
        self._frame_in_flight = False
        self._frame_inflight_request = None
        self._frame_last_publish = 0.0
        self._frame_input_at = 0.0

    def _frame_now(self):
        """The clock the frame scheduler runs on. A seam, so a test can drive
        two seconds of input without waiting two seconds."""
        return time.monotonic()

    def _arm_frame_timer(self, wait_ms):
        """Ask for the next frame slot. A seam, for the same reason.

        Rounded UP: `int()` on a 32.7 ms wait asks for 32 and the slot fires
        before the budget has elapsed, which over a long drag drifts the
        clock faster than the frame cost it was chosen against.
        """
        self._prev_timer.start(int(math.ceil(max(0.0, float(wait_ms)))))

    def _schedule_preview_update(self, delay_ms=None):
        """Record that the picture is out of date, and publish on the clock.

        Three rules, and the measured failure each one answers:

        * LEADING EDGE. The first input after an idle period draws
          immediately. The old code always waited 60 ms, so a single slider
          step -- or the first step of a drag -- showed nothing for 60 ms.
        * A FIXED SLOT, NOT A RESTARTED WAIT. While input keeps coming the
          armed timer is left alone. It used to be restarted by every event,
          which is why a continuous drag published only when the hand paused
          (2.2 FPS in overlay, 2.9 in fusion, measured over 653 inputs).
        * LATEST ONLY, DEPTH ONE. What is pending is a revision number, not
          a queue: those 653 inputs would otherwise be 653 frames of history
          nobody will see. How many were merged into the next frame is
          recorded, so "how many were skipped" is a number.

        `delay_ms` is for callers that mean a specific wait -- a dataset
        switch, a session restore -- and it is a FLOOR, never a reset: a
        caller asking for 60 ms cannot push back a slot already due.
        """
        self._preview_update_pending = True
        self._frame_input_rev += 1
        if self._frame_pending_rev is not None:
            self._frame_coalesced += 1
        self._frame_pending_rev = self._frame_input_rev
        self._frame_input_at = self._frame_now()

        since = (self._frame_input_at - self._frame_last_publish) * 1000.0
        wait = max(max(0.0, PREVIEW_FRAME_MS - since), float(delay_ms or 0.0))
        try:
            armed = bool(self._prev_timer.isActive())
        except RuntimeError:
            armed = False
        perf_trace.mark("step1.schedule", rev=self._frame_pending_rev,
                        wait_ms=wait, armed=armed,
                        in_flight=self._frame_in_flight,
                        coalesced=self._frame_coalesced)
        # Said before the redraw: the moment the settings differ from the
        # snapshot, a search must not look startable. Once per event-loop
        # turn (A9-O3): a click to start one can only come in a later turn,
        # `_require_committed_fusion_settings` checks again anyway, and a
        # restore moving ~30 windows in one handler paid a settings hash
        # (~11 ms) for each.
        self._queue_fusion_settings_state()
        if self._frame_in_flight or armed:
            return          # a frame is already due; this input rides it
        if wait <= 0.0:
            self._apply_pending_preview_update()
            return
        self._arm_frame_timer(wait)

    def _stop_compose_worker(self, reason=""):
        """Retire the frame thread, without reaching into it.

        Necessary because its cache holds references to the dataset's raw
        arrays, so a dataset switch has to let go of them -- but the CLEARING
        is the worker's own job, on its own thread, as it exits. Doing it from
        here would be the GUI thread emptying a cache a frame may be reading,
        which is the very thing keeping the cache private was for.

        A worker that does not stop in time is kept referenced rather than
        forced: it is a daemon thread finishing one array, it emits nothing
        once asked to stop, and dropping the last reference to its QObject
        while the thread runs is how a live thread loses the object its
        signals belong to.
        """
        worker, self._compose_worker = self._compose_worker, None
        self._frame_inflight_request = None
        self._frame_in_flight = False
        if worker is None:
            return
        if reason:
            print(f"[Step1] frame worker retired: {reason}")
        try:
            worker.done.disconnect()
            worker.failed.disconnect()
        except Exception:                                   # noqa: BLE001
            pass
        stopped = False
        try:
            stopped = bool(worker.stop())
        except Exception:                                   # noqa: BLE001
            pass
        if not stopped:
            # Still composing. Hold it so its QObject outlives its thread,
            # and drop it the next time we look.
            self._retired_compose_workers = [
                held for held in getattr(self, "_retired_compose_workers", [])
                if held.isRunning()]
            self._retired_compose_workers.append(worker)
            print("[Step1] frame worker still composing; holding a reference "
                  "until it finishes")

    def _compose_worker_ready(self):
        """The frame thread, started on first use, or None if it cannot run.

        Lazy because a window that never shows a preview should not carry a
        thread, and because a test driving the synchronous path must not have
        one appear behind it.
        """
        worker = self._compose_worker
        if worker is not None:
            return worker
        try:
            # No parent: a QObject destroyed with the window while its
            # thread is still composing would leave that thread emitting
            # through a deleted C++ object.
            worker = PreviewComposeWorker()
            worker.done.connect(self._on_preview_frame)
            worker.failed.connect(self._on_preview_frame_failed)
            worker.start()
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1] frame worker unavailable ({exc}); "
                  "frames will be composed on the GUI thread")
            return None
        self._compose_worker = worker
        return worker

    def _frame_snapshot(self, rev):
        """Everything one frame needs, as values the GUI thread is done with.

        Returns None when the frame is not a matter of arithmetic -- nothing
        ticked, nothing cached, a patch still loading -- because those cases
        are about what the STATUS BAR should say, and that belongs with the
        rest of the widget work.

        The arrays go in by reference and are never written to: a new read
        replaces the array object in `_patch_channel_cache` rather than
        filling the old one, which is what makes handing them to a thread
        safe and what `array_ids` lets the result be checked against.
        """
        idx = self._preview_patch_idx
        cache = self._patch_channel_cache.get(idx) or {}
        if not cache:
            return None
        mode = self._step1_preview_mode
        if mode == STEP1_PREVIEW_OVERLAY:
            ticked = self.config.visible_channels()
            ready = [ch for ch in ticked if ch in cache]
            if not ready or len(ready) != len(ticked):
                return None          # a status line, not a frame
            weights = {ch: self._overlay_weight(ch) for ch in ready}
            if not any(w > 0 for w in weights.values()):
                return None
            arrays = {ch: cache[ch] for ch in ready}
            payload = {
                "colors": {ch: _hex_to_rgb01(self.config.channel_color(ch))
                           for ch in ready},
                "weights": weights,
                "groups": {}, "group_weights": {},
                "nucleus": ("", 0.0),
            }
        else:
            if idx not in self._patch_load_ready:
                return None
            if [ch for ch in self._needed_channels() if ch not in cache]:
                return None
            effective = self._effective_fusion_config()
            groups = {name: dict(data.get("channels") or {})
                      for name, data in (effective.get("groups") or {}).items()}
            group_weights = {
                name: float(data.get("group_weight", 1.0) or 0.0)
                for name, data in (effective.get("groups") or {}).items()}
            nuc = effective.get("nucleus") or {}
            nuc_ch = nuc.get("channel", "")
            wanted = {nuc_ch} if nuc_ch else set()
            for ch_weights in groups.values():
                wanted.update(ch_weights.keys())
            arrays = {ch: cache[ch] for ch in wanted if ch in cache}
            if not arrays:
                return None
            payload = {
                "colors": {}, "weights": {},
                "groups": groups, "group_weights": group_weights,
                "nucleus": (nuc_ch, float(nuc.get("weight", 0.0) or 0.0)),
            }
        # ALREADY-COMPUTED WINDOWS ONLY, and nothing else this thread could
        # be made to do. `_display_mapping` with its default completes the
        # draft by working out an automatic window for any channel it has not
        # seen -- a whole-slide read AND a percentile pass, measured at
        # ~267 ms per channel, inside the callback whose whole job is to hand
        # a snapshot over and return. `resident_only` only stops the READ; if
        # the array happens to be resident the percentile still runs here,
        # which is most of that cost. So: the draft, plus the windows already
        # memoised, and a channel without one is named `provisional` and
        # drawn by the worker from the patch it is holding. When the real
        # window is computed, the mapping change schedules a new frame.
        remap = self._display_mapping(channels=list(arrays),
                                      computed_only=True) or {}
        self._frame_request_id += 1
        snapshot = {
            "request_id": self._frame_request_id,
            "rev": rev,
            "mode": mode,
            "patch": idx,
            "dataset_gen": self._dataset_gen,
            "arrays": arrays,
            "array_ids": tuple(sorted((ch, id(arr))
                                      for ch, arr in arrays.items())),
            "channels": tuple(sorted(arrays)),
            "remap": copy.deepcopy(remap),
            # Channels drawn from the patch because their whole-slide window
            # is not ready: named, so a reader of the timeline can tell a
            # provisional frame from a final one.
            "provisional": tuple(sorted(ch for ch in arrays
                                        if ch not in remap)),
            "fallback_norm": (self.loader._norm if self.loader is not None
                              else (lambda a: a)),
            "to_rgb": self.fusion.to_rgb,
        }
        snapshot.update(payload)
        return snapshot

    def _dispatch_frame(self, snapshot):
        """Hand a snapshot to the frame thread. A seam, so a test can deliver
        results under its own control."""
        worker = self._compose_worker_ready()
        if worker is None:
            return False
        return bool(worker.submit(snapshot))

    def _apply_pending_preview_update(self):
        """Publish the newest state, once, and leave the next slot to the
        next input.

        The frame itself is composed on `PreviewComposeWorker`: this builds a
        snapshot, hands it over and returns, so a 42-85 ms frame -- measured
        -- is no longer 42-85 ms of GUI thread. `_frame_in_flight` stays true
        until the result arrives, which is what keeps it single-flight; input
        that arrives meanwhile replaces the pending revision and rides the
        slot after the result.

        Frames the worker cannot answer -- nothing ticked, a patch still
        loading, no worker at all -- are drawn here, synchronously, because
        what those cases need is the status bar rather than pixels.

        Re-entrancy is the thing to get right: drawing runs Qt code, Qt can
        deliver a queued timeout inside it, and that event must NOT start a
        second frame.
        """
        if self._frame_in_flight:
            return
        rev = self._frame_pending_rev
        if rev is None:
            self._preview_update_pending = False
            return
        if self._current_step != 1 or self._step1_whole_slide_active():
            # Block A9-O1 (user ruling 2026-10-07: nothing hidden keeps
            # working): the old patch picture is behind the whole-slide
            # viewer, so no snapshot and no worker compose for it. The
            # frame is owed and drawn if the old view ever comes back
            # (`_repay_legacy_preview`); the Save button still follows.
            self._frame_pending_rev = None
            self._frame_coalesced = 0
            self._preview_update_pending = False
            self._legacy_preview_owed = True
            perf_trace.mark("step1.defer", why="whole_slide", rev=rev)
            # Once per event-loop turn (A9-O3): a restore moves ~30 channel
            # windows in one handler, and each answer costs a settings hash.
            self._queue_fusion_settings_state()
            return
        coalesced, self._frame_coalesced = self._frame_coalesced, 0
        self._frame_pending_rev = None
        self._frame_drawing_rev = rev
        self._preview_update_pending = False
        self._frame_in_flight = True

        snapshot = None
        try:
            snapshot = self._frame_snapshot(rev)
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1] could not snapshot the frame: {exc}")
        if snapshot is not None:
            snapshot["coalesced"] = coalesced
            snapshot["input_rev"] = self._frame_input_rev
            snapshot["input_at"] = self._frame_input_at
            snapshot["dispatched_at"] = self._frame_now()
            self._frame_inflight_request = snapshot["request_id"]
            perf_trace.mark("step1.dispatch", rev=rev,
                            request=snapshot["request_id"],
                            mode=snapshot["mode"], patch=snapshot["patch"],
                            channels=len(snapshot["arrays"]),
                            provisional=len(snapshot["provisional"]),
                            coalesced=coalesced)
            if self._dispatch_frame(snapshot):
                return          # published when the pixels come back
            self._frame_inflight_request = None

        # Degraded, and deliberately: on this path the status text is the
        # answer, so the GUI thread draws it.
        try:
            with perf_trace.span("step1.publish", rev=rev,
                                 mode=self._step1_preview_mode,
                                 coalesced=coalesced, where="gui",
                                 input_rev=self._frame_input_rev,
                                 latency_ms=(self._frame_now()
                                             - self._frame_input_at) * 1000.0):
                self._refresh_patch_preview(reset_view=False)
        finally:
            self._frame_in_flight = False
            self._frame_last_publish = self._frame_now()
        self._update_fusion_settings_state()
        if self._frame_pending_rev is not None:
            self._arm_frame_timer(PREVIEW_FRAME_MS)

    def _frame_result_is_current(self, result):
        """Is this result about the pixels the window would draw NOW?

        STRUCTURAL identity only, and that distinction is the whole design:

        * dataset generation, patch, mode, the channel set and the identity of
          every source array -- if any of these moved, the result describes
          something that is no longer on screen and must be dropped.
        * the Intensity revision is NOT part of it. During a drag a newer
          input has almost always arrived by the time a frame finishes, so
          dropping results for being a revision behind would starve the screen
          exactly while the hand is moving -- the complaint this work exists
          to fix. A frame one revision old is a good intermediate frame; the
          newest revision is already pending and gets the next slot.
        """
        if result.get("dataset_gen") != self._dataset_gen:
            return False
        if result.get("mode") != self._step1_preview_mode:
            return False
        if result.get("patch") != self._preview_patch_idx:
            return False
        cache = self._patch_channel_cache.get(self._preview_patch_idx) or {}
        if result.get("mode") == STEP1_PREVIEW_OVERLAY:
            if tuple(sorted(self.config.visible_channels())) != tuple(
                    result.get("channels") or ()):
                return False
        for channel, ident in result.get("array_ids") or ():
            arr = cache.get(channel)
            if arr is None or id(arr) != ident:
                return False
        return True

    def _on_preview_frame(self, result):
        """Pixels from the frame thread: check, publish, and space the next.

        The camera is read and written HERE and nowhere else. A view range
        belongs to the widget, and asking a worker for one would be asking
        another thread what the user is looking at.
        """
        result = dict(result or {})
        if result.get("request_id") == self._frame_inflight_request:
            self._frame_in_flight = False
            self._frame_inflight_request = None
        rgb = result.get("rgb")
        current = self._frame_result_is_current(result)
        perf_trace.mark("step1.frame_in", rev=result.get("rev"),
                        request=result.get("request_id"),
                        current=current, drawn=rgb is not None,
                        pending=self._frame_pending_rev)
        if not current:
            # Structurally stale: the dataset, patch, mode, channel set or the
            # source arrays have moved on.
            self._maybe_arm_next_frame()
            return
        if rgb is None:
            self._refresh_patch_preview(reset_view=False)
            self._frame_last_publish = self._frame_now()
            self._maybe_arm_next_frame()
            return
        with perf_trace.span(
                "step1.publish", rev=result.get("rev"),
                mode=result.get("mode"), where="worker",
                coalesced=result.get("coalesced"),
                input_rev=result.get("input_rev"),
                latency_ms=(self._frame_now()
                            - float(result.get("input_at")
                                    or self._frame_input_at)) * 1000.0):
            first_load = (self.prev_img.image is None)
            state = (None if first_load
                     else self._save_patch_preview_view_state())
            with perf_trace.span("step1.setImage", kind=result.get("mode")):
                self.prev_img.setImage(rgb, autoLevels=False)
            if first_load:
                self.prev_vb.autoRange()
            else:
                self._restore_patch_preview_view_state(state)
            self._frame_status(result)
        self._frame_last_publish = self._frame_now()
        self._update_fusion_settings_state()
        self._maybe_arm_next_frame()

    def _frame_status(self, result):
        """What the status bar says about a published frame."""
        if result.get("mode") == STEP1_PREVIEW_OVERLAY:
            cache = self._patch_channel_cache.get(
                self._preview_patch_idx) or {}
            ticked = self.config.visible_channels()
            missing = [ch for ch in ticked if ch not in cache]
            self.prev_status.setText(
                f"Overlay: {len(result.get('channels') or ())} channel(s)"
                + (f"  ({len(missing)} still loading)" if missing else ""))
        elif result.get("fused_to_nothing"):
            self.prev_status.setText(
                "This configuration fuses to nothing: every weight is 0.")

    def _on_preview_frame_failed(self, payload):
        payload = dict(payload or {})
        request = dict(payload.get("request") or {})
        if request.get("request_id") == self._frame_inflight_request:
            self._frame_in_flight = False
            self._frame_inflight_request = None
        print(f"[Step1] frame compose failed: {payload.get('error')}")
        perf_trace.mark("step1.frame_failed", rev=request.get("rev"),
                        request=request.get("request_id"))
        self._maybe_arm_next_frame()

    def _maybe_arm_next_frame(self):
        """A revision waiting for a slot gets one, spaced by the clock."""
        if self._frame_pending_rev is None:
            return
        since = (self._frame_now() - self._frame_last_publish) * 1000.0
        self._arm_frame_timer(max(0.0, PREVIEW_FRAME_MS - since))

    def _on_params_ready(self, params):
        """Called when user loads a JSON file or clicks 'Use These Params'."""
        self._p2_params    = params
        self._params_source = params.get("_source", "manual")
        self._check_save_unlock()
        self._schedule_step1_session_save()

    def _on_step1_segmentation_mode_changed(self, method):
        method = method or CELLPOSE_WHOLECELL_FUSION
        phase_required = method in (CELLPOSE_WHOLECELL_FUSION, CELLPOSE_NUCLEI_DAPI, CELLPOSE_NUCLEI_EXPANSION)
        is_stardist = method in (STARDIST_NUCLEI_DAPI, STARDIST_NUCLEI_EXPANSION)
        workflow = {
            CELLPOSE_WHOLECELL_FUSION: "wholecell_phase1_phase2",
            CELLPOSE_NUCLEI_DAPI: "nuclei_cellpose",
            CELLPOSE_NUCLEI_EXPANSION: "nuclei_cellpose_expansion",
            STARDIST_NUCLEI_DAPI: "stardist",
            STARDIST_NUCLEI_EXPANSION: "stardist_expansion",
        }.get(method, "unknown")
        print(f"[Step1] segmentation mode selected={method}")
        print(f"[Step1] segmentation mode={method}")
        print(f"[Step1] workflow={workflow}")
        print(f"[Step1] phase1_required={phase_required}")
        print("[Step1] channel_weight_panel_visible=True")
        print("[Step1] fusion_preview_enabled=True")
        print("[Step1] layout resize avoided=True")
        print("[Step1] channel_panel_visible=True")

        self.config.setVisible(True)
        self.config.setEnabled(True)
        self.result_grid.setVisible(True)
        if phase_required:
            if self._p2_params is not None and self._p2_params.get("method") != method:
                self._p2_params = None
                self._params_source = None
                self._check_save_unlock()
                self._fusion_bar_widget.setVisible(False)
        elif is_stardist and not (self._params_source == PRESEG_SOURCE
                                  and (self._p2_params or {}).get("method") == method):
            # A chosen pre-segmentation result of this method keeps its own
            # parameters; the widgets' values are not the run's.
            self._p2_params = self.search.get_current_params()
            self._params_source = "direct_method"
            self._check_save_unlock()
        self._schedule_step1_session_save()
        QTimer.singleShot(0, lambda: self._log_step1_layout("after method change sizes"))

    def _on_param_sel(self, params):
        # The old result grid (off the screen; nothing fills it since the
        # in-process Phase 1 / Phase 2 were removed, Windows plan W2).
        # Whatever the result carries, unchanged.
        self._p2_params    = params
        self._params_source = "phase2"
        self._check_save_unlock()
        self._schedule_step1_session_save()

    def _stamp_with_fusion_settings(self, params):
        """Record WHICH fusion settings produced these segmentation params.

        A search runs on the settings that were committed when it started. If
        the user then changes and re-saves them, those params describe a
        picture that no longer exists, and pairing them with the new fusion is
        exactly the mix-up the commit point was added to prevent.
        """
        params = dict(params or {})
        if params.get("fusion_settings_hash"):
            return params              # it already knows; never overwrite
        snapshot = self._committed_fusion_settings() or {}
        stamp = snapshot.get("hash")
        if stamp:
            params["fusion_settings_hash"] = stamp
        return params

    #: Where segmentation params can come from without having been searched.
    HANDWRITTEN_PARAM_SOURCES = ("manual", "loaded", "direct_method")

    def _params_match_committed_settings(self):
        """Were the chosen segmentation params produced on these settings?

        Params typed in or loaded from a file were not produced by a search and
        make no claim about any fusion. Params from a search must carry the
        hash of the settings it ran on: no hash means the record is from before
        this was stamped, or from a path that lost it, and neither can be shown
        to match.
        """
        params = self._p2_params or {}
        stamp = str(params.get("fusion_settings_hash") or "")
        source = str(self._params_source or "")
        if not stamp:
            return source in self.HANDWRITTEN_PARAM_SOURCES
        snapshot = self._committed_fusion_settings() or {}
        return stamp == snapshot.get("hash")

    # ── the fusion settings: a draft on screen, a snapshot for the workers ──

    def _settings_binding(self):
        """What saved fusion settings are bound to (user ruling 2026-10-03,
        block RM-4 option C): the workspace's handoff file, the slide, and
        the correct run being edited -- so only new pixels (a new Step0
        result) make them stale; an Intensity-only Save does not. Compared
        field by field, no digest. None without a published handoff."""
        s0 = self.step0_output or {}
        path = str(s0.get("step0_manifest_path") or "")
        if not path or not os.path.exists(path):
            return None
        manifest = step0_handoff.read_manifest(path) or {}
        correct = self._rm_current_correct_run()
        if correct:
            project = run_store.project_dir_of(correct)
            pixels = run_store.rel(project, correct) if project else os.path.abspath(correct)
        else:                       # outside a workspace: the corrected product
            pixels = os.path.abspath(self._corrected_zarr_path) if self._corrected_zarr_path else ""
        return {
            "manifest_path": os.path.abspath(path),
            "correct_run": pixels,
            "source_identity": manifest.get("source_identity") or s0.get("source_identity"),
            "raw_ome_path": os.path.abspath(str(getattr(self.loader, "filepath", "") or "")),
        }

    def _fusion_settings_draft(self, computed_only=False, committed=None):
        """What the panel and the Intensity window say RIGHT NOW.

        `computed_only` (block PA-5b) is the "is anything unsaved?" question:
        parameters only, no pixels. A channel nobody tuned has no number of
        its own until its automatic window is worked out, and working it out
        here read whole-slide pixels on the GUI thread -- 34.7 s at the first
        Step1 entry on the A5 synthetic slide. Instead such a channel takes
        the window the committed snapshot froze for it, when that snapshot
        is bound to these same pixels (`_with_committed_auto_windows`).

        This is what the previews draw. It is not what a segmentation search
        runs on: a search that re-read the live panel would change subject
        half-way through, and the user would have no way to tell which settings
        produced which result.
        """
        # Deep-copied, because the mapping this returns is the workbench's own
        # live dictionary: a snapshot holding a reference to it would keep
        # changing under the job that was given it, which is the whole thing a
        # snapshot exists to prevent.
        mapping = (self._with_committed_auto_windows(
                       self._display_mapping(computed_only=True) or {}, committed)
                   if computed_only else self._display_mapping())
        return {
            "fusion_config": copy.deepcopy(self._effective_fusion_config()),
            "display_mapping": copy.deepcopy(mapping or {}),
        }

    def _with_committed_auto_windows(self, mapping, committed=None):
        """`mapping` plus, for each channel it lacks, the AUTOMATIC window the
        committed snapshot froze -- only while the snapshot is bound to the
        pixels on screen (same correct run, source and slide): an automatic
        window is a function of those pixels, so it is the same number. A
        tuned window is never filled in: it is in the draft or it differs."""
        snap = committed if committed is not None else (self._committed_fusion_settings() or {})
        saved = snap.get("display_mapping") or {}
        missing = [ch for ch, p in saved.items()
                   if ch not in mapping and isinstance(p, dict) and p.get("auto")]
        if not missing:
            return mapping
        bound, current = snap.get("bound_to"), self._settings_binding()
        if (not isinstance(bound, dict) or current is None
                or any(bound.get(k) != current.get(k)
                       for k in ("correct_run", "source_identity", "raw_ome_path"))):
            return mapping
        out = dict(mapping)
        for ch in missing:
            out[ch] = copy.deepcopy(saved[ch])
        return out

    def _fusion_settings_hash(self, draft=None):
        # No draft: the model asking "is it dirty?" (its only such call) --
        # parameters only, never a pixel read (block PA-5b).
        if draft is None:
            saved = self._committed_fusion_settings() or {}
            draft = self._fusion_settings_draft(computed_only=True, committed=saved)
            if saved:
                components = self._fusion_components(draft["fusion_config"])
                mapping = {ch: p for ch, p in (saved.get("display_mapping") or {}).items()
                           if ch not in components}
                mapping.update({ch: p for ch, p in draft["display_mapping"].items()
                                if ch in components})
                draft["display_mapping"] = mapping
        return self._step1_config_hash(draft)

    def _committed_fusion_settings(self):
        """The snapshot the workers use, or None when nothing is committed."""
        return self._display.fusion.committed_snapshot()

    def _fusion_settings_dirty(self):
        """Does the DRAFT say something the committed snapshot does not?

        Derived by the model from the two hashes, through this window's own
        hash algorithm. Display visibility is not in the draft, so hiding a
        channel cannot make a saved project look unsaved.
        """
        return (self._display.fusion.is_dirty()
                or bool(self.__dict__.get("_fusion_unsaved_why")))

    def _fusion_settings_path(self, output_dir=None):
        out = output_dir or (self.step0_output or {}).get("step1_dir") \
            or (self.step0_output or {}).get("output_dir") or OUTPUT_DIR
        return os.path.join(out, "step1_fusion_settings.json")

    @staticmethod
    def _fusion_components(fusion_config):
        """The channels a fusion is made of: the nucleus and every group
        channel with a weight above 0 in a group weighted above 0."""
        cfg = fusion_config or {}
        out = set()
        nuc = cfg.get("nucleus") or {}
        if nuc.get("channel") and float(nuc.get("weight", 1.0) or 0.0) > 0:
            out.add(str(nuc["channel"]))
        for data in (cfg.get("groups") or {}).values():
            if float((data or {}).get("group_weight", 1.0) or 0.0) <= 0:
                continue
            for ch, weight in ((data or {}).get("channels") or {}).items():
                if float(weight or 0.0) > 0:
                    out.add(str(ch))
        return out

    def _fusion_component_identity(self, fusion_config):
        """Correction decisions and saved product identities in ROI order."""
        if not self._rois:
            _key, source, _manifest = self._preseg_source()
            chans = ((source or {}).get("pixel_identity") or {}).get("channels") or {}
            return {ch: [str((chans.get(ch) or {}).get("decision") or "original"),
                         str(((chans.get(ch) or {}).get("product") or {}).get("source_identity") or "")]
                    for ch in sorted(self._fusion_components(fusion_config))}
        ident = self._settings_binding()
        try:
            with open(ident["manifest_path"], encoding="utf-8") as f:
                manifest = json.load(f) or {}
        except (TypeError, KeyError, OSError, ValueError):
            manifest = {}
        decisions = manifest.get("corrected_decisions") or {}
        zpath = self._corrected_zarr_path or manifest.get("corrected_zarr_path") or ""
        targets = self._rois if self._rois and manifest.get("analysis_region_type") != "full_wsi" else [None]
        out = {}
        for ch in sorted(self._fusion_components(fusion_config)):
            decision = str(decisions.get(ch) or "original").strip().lower()
            tokens = [str((preseg_run.product_meta(open_corrected_channel_array(
                zpath, ch, (roi or {}).get("name") or manifest.get("active_roi") or None))
                or {}).get("source_identity") or "") if ch in decisions else ""
                for roi in targets]
            out[ch] = [decision, tokens[0] if len(tokens) == 1 else tokens]
        return out

    def _changed_fusion_components(self, snapshot):
        saved = ((snapshot or {}).get("bound_to") or {}).get("components")
        if not isinstance(saved, dict):
            return []
        now = self._fusion_component_identity(snapshot.get("fusion_config"))
        changed = []
        for ch in set(saved) | set(now):
            previous, current = saved.get(ch), now.get(ch)
            if previous == current:
                continue
            if (isinstance(previous, list) and len(previous) == 2
                    and isinstance(current, list) and len(current) == 2
                    and previous[0] == current[0] and isinstance(previous[1], str)
                    and isinstance(current[1], list)
                    and ((previous[1] and previous[1] in current[1])
                         or (not previous[1] and not any(current[1])))):
                continue
            changed.append(ch)
        return sorted(changed)

    def _rm_check_settings_binding(self):
        """Block RM option C, inside a session (acceptance 2026-10-04): a
        republished handoff on another correct run -- or, since Save writes
        in place, a changed correction of one of the fusion's component
        channels (user ruling 2026-11-02) -- makes the committed fusion
        settings unsaved, the same path as a changed weight. Only the
        snapshot is dropped -- the draft, and the Intensity Step0 just
        saved, stay as they are."""
        snapshot = self._committed_fusion_settings()
        saved = (snapshot or {}).get("bound_to")
        current = self._settings_binding()
        if not isinstance(saved, dict) or current is None:
            return False
        if current.get("correct_run") != saved.get("correct_run"):
            why = "the Step0 result changed since it was saved (new pixels)"
            self._display.fusion.install_committed_snapshot(None)
            print(f"[Step1] saved fusion settings not adopted: {why}")
        else:
            changed = self._changed_fusion_components(snapshot)
            if not changed:
                return False
            # KEPT, but unsaved until saved again (user ruling 2026-11-02):
            # results made with them stay valid until then.
            why = ("the correction of " + ", ".join(changed)
                   + " changed since they were saved")
            print(f"[Step1] saved fusion settings must be saved again: {why}")
        self._fusion_unsaved_why = why
        self._update_fusion_settings_state()
        return True

    @_perf("restore.fusion_settings")
    def _valid_committed_fusion_settings(self):
        """`(snapshot, "")` when the saved fusion settings are THIS handoff's,
        else `(None, why)` -- `why` is "" when there is no file. No side
        effects: the restore installs, a reopen only reads the windows."""
        path = self._fusion_settings_path()
        if not os.path.exists(path):
            return None, ""
        try:
            with open(path, "r", encoding="utf-8") as f:
                snapshot = run_store.from_records(json.load(f) or {},
                                                  run_store.project_dir_of(path))
        except Exception as exc:                            # noqa: BLE001
            return None, f"unreadable: {exc}"
        # Fail closed. A missing field is not a wildcard: a snapshot that does
        # not say which handoff, which slide and which source it was frozen
        # against cannot be shown to be this session's, and adopting it would
        # let a search run on settings nobody can trace.
        def _refuse(why):
            return None, why

        if snapshot.get("version") != FUSION_SETTINGS_VERSION:
            return _refuse(f"version {snapshot.get('version')!r}, not "
                           f"{FUSION_SETTINGS_VERSION}")
        current = self._settings_binding()
        saved = snapshot.get("bound_to")
        if current is None:
            return _refuse("no published handoff to compare against")
        if not isinstance(saved, dict) or not saved:
            return _refuse("it records what it was saved for in an earlier form")
        if not saved.get("source_identity") or not current.get("source_identity"):
            return _refuse("the source identity is missing on one side")
        for field in ("manifest_path", "raw_ome_path"):
            if not current.get(field) or not saved.get(field):
                return _refuse(f"{field} is missing on one side")
            if current[field] != saved[field]:
                return _refuse(f"{field} changed since it was saved")
        # (empty on both sides: no corrected pixels at all, outside a workspace)
        if "correct_run" not in saved or current.get("correct_run") != saved.get("correct_run"):
            return _refuse("the Step0 result changed since it was saved (new pixels)")
        if current.get("source_identity") != saved.get("source_identity"):
            return _refuse("another source identity")
        # The stored hash is the file's own claim about itself; a file that was
        # edited would keep the old one. Recompute it from the content.
        stored = str(snapshot.get("hash") or "")
        with perf_trace.span("restore.fusion_settings.hash"):
            actual = self._fusion_settings_hash({
                "fusion_config": snapshot.get("fusion_config"),
                "display_mapping": snapshot.get("display_mapping"),
            })
        if not stored or stored != actual:
            return _refuse("its contents do not match its hash")
        return snapshot, ""

    def _adopt_committed_windows_at_reopen(self):
        """An opened workspace takes Step1's committed windows NOW, into the
        shared table, rather than on entering Step1.

        The shared table is written to the session on every step change and
        close; were the committed windows only adopted on Step1 entry, a
        workspace closed before that (or left from Regions) would save the
        handoff's windows as its record, and the record would then keep the
        committed ones out for good. Same validation as the restore; the
        fusion half of the snapshot is still installed on Step1 entry.
        """
        if self._rois:
            return False
        step0 = self.__dict__.get("_step0")
        adopt = getattr(step0, "adopt_intensity", None)
        if adopt is None:
            return False
        try:
            snapshot, _why = self._valid_committed_fusion_settings()
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1] saved windows not read on reopen: {exc}")
            return False
        if not snapshot or not snapshot.get("display_mapping"):
            return False
        try:
            candidates = adopt(snapshot["display_mapping"], candidates_only=True)
            if not candidates:
                return False
            changed = set(self._changed_fusion_components(snapshot))
            return bool(adopt({ch: p for ch, p in candidates.items()
                               if ch not in changed},
                              origin="Step1's saved fusion settings"))
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1] saved windows not adopted: {exc}")
            return False

    def _restore_fusion_settings(self):
        """Adopt the saved snapshot, but only if it is THIS handoff's.

        A snapshot names the manifest and the raw file it was frozen against.
        One from another dataset, or from a handoff that has since been
        republished, describes settings this session cannot reproduce, so it is
        left on disk and the draft simply counts as unsaved.
        """
        self._display.fusion.install_committed_snapshot(None)
        self._fusion_unsaved_why = None
        snapshot, why = self._valid_committed_fusion_settings()
        if snapshot is None:
            if why:
                print(f"[Step1] saved fusion settings not adopted: {why}")
            self._update_fusion_settings_state()
            return None
        self._display.fusion.install_committed_snapshot(snapshot)
        print(f"[Step1] fusion settings restored: {snapshot['hash'][:12]}")
        # Q2a (user ruling 2026-10-02, narrowed 2026-10-27): Step1 comes back
        # with the windows it was saved with -- in the SHARED table only, and
        # fill-only (an opened workspace has already adopted them on reopen,
        # see `_adopt_committed_windows_at_reopen`). Step0's own windows and
        # file are not touched.
        step0 = self.__dict__.get("_step0")
        adopt = getattr(step0, "adopt_intensity", None)
        if adopt is not None and snapshot.get("display_mapping") and not self._rois:
            try:
                with perf_trace.span("restore.fusion_settings.adopt_intensity"):
                    candidates = adopt(snapshot["display_mapping"], candidates_only=True)
                    if candidates:
                        changed = set(self._changed_fusion_components(snapshot))
                        adopt({ch: p for ch, p in candidates.items()
                               if ch not in changed},
                              origin="Step1's saved fusion settings")
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step1] saved windows not adopted: {exc}")
        # a component channel whose correction changed since: kept, unsaved
        self._rm_check_settings_binding()
        with perf_trace.span("restore.fusion_settings.update_state"):
            self._update_fusion_settings_state()
        return snapshot

    def _on_save_fusion_settings_clicked(self, _checked=False):
        """The button: commit, and SAY it worked (user ruling, 2026-09-24) --
        a failure already says so. Callers that commit on their own way (Save,
        tests) get no popup.

        The commit takes a second or two on this thread (the draft, the
        component channels' identities, the file), and a button that answers
        nothing for that long looks frozen (acceptance 2026-11-02). So ONE
        box is shown at once saying it is saving, and the commit starts only
        after the box has really been drawn -- a box shown and then blocked
        before its first paint came up as an empty frame (acceptance
        2026-11-03). The same box then says it is saved. Returns False when a
        save is already under way."""
        if self.__dict__.get("_fusion_saving_box") is not None:
            return False
        # the same lines as the answer, so the box keeps its size and only
        # its first line changes
        path = self._fusion_settings_path()
        box = QMessageBox(QMessageBox.Information, "Fusion settings",
                          "Saving fusion settings\u2026\n\nRuns and Save will use them "
                          f"once they are saved.\n\nFile: {path}",
                          QMessageBox.NoButton, self)
        box.setWindowModality(Qt.NonModal)
        box.setStandardButtons(QMessageBox.NoButton)
        box.setAttribute(Qt.WA_DeleteOnClose)
        self._fusion_saving_box = box
        button = getattr(self, "_btn_save_fusion_settings", None)
        if button is not None:
            button.setEnabled(False)
        painted = {"n": 0}

        class _Painted(QtCore.QObject):
            def eventFilter(self, _obj, event):             # noqa: N802
                if event.type() == QtCore.QEvent.Paint:
                    painted["n"] += 1
                return False
        watcher = _Painted(box)
        box.installEventFilter(watcher)
        box.show()
        started = time.monotonic()
        poll = QTimer(box)
        poll.setInterval(15)

        def commit():
            try:
                ok = self._commit_fusion_settings()
            finally:
                self._fusion_saving_box = None
                if button is not None:
                    self._update_fusion_settings_state()   # enabled again while dirty
            if not ok:
                # the commit said why itself. (hide, not close: a message box
                # without a button refuses to be closed)
                box.hide()
                box.deleteLater()
                return
            box.setText("Fusion settings saved.\n\nRuns and Save now use them.\n\n"
                        f"File: {path}")
            box.setStandardButtons(QMessageBox.Ok)

        def wait_for_paint():
            handle = box.windowHandle()
            drawn = painted["n"] > 0 and handle is not None and handle.isExposed()
            if drawn or time.monotonic() - started > 1.0:
                poll.stop()
                # one more frame for the picture to reach the screen
                QTimer.singleShot(40, commit)
        poll.timeout.connect(wait_for_paint)
        poll.start()
        return True

    def _commit_fusion_settings(self, _checked=False):
        """Freeze the draft as the settings every job will run on.

        Fail-closed: if the file cannot be written the previous snapshot stands
        and the draft is still unsaved, because a search told it was saved and
        then run on something else is the confusion this exists to remove.
        """
        if self.loader is None:
            QMessageBox.warning(self, "Fusion settings",
                                "Load a dataset before saving fusion settings.")
            return False
        identity = self._settings_binding()
        if identity is None:
            QMessageBox.warning(
                self, "Fusion settings",
                "There is no published Step0 handoff to save these settings "
                "against, so nothing was committed.")
            print("[Step1] fusion settings NOT saved: no handoff to bind to")
            self._update_fusion_settings_state()
            return False
        draft = self._fusion_settings_draft()
        identity = dict(identity)
        identity["components"] = self._fusion_component_identity(draft["fusion_config"])
        snapshot = {
            "version": FUSION_SETTINGS_VERSION,
            "hash": self._fusion_settings_hash(draft),
            "fusion_config": draft["fusion_config"],
            "display_mapping": draft["display_mapping"],
            # what these settings were saved for: this workspace, this slide,
            # the correct run being edited (user ruling, RM-4 option C)
            "bound_to": identity,
            "source_identity": identity.get("source_identity"),
            "step0_manifest_path": identity.get("manifest_path", ""),
            "raw_ome_path": identity.get("raw_ome_path", ""),
            "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        written, exc = self._write_fusion_settings(snapshot)
        if not written:
            QMessageBox.warning(
                self, "Fusion settings",
                f"The fusion settings could not be saved, so nothing was "
                f"committed.\n\nReason: {exc}")
            self._update_fusion_settings_state()
            return False
        self._fusion_unsaved_why = None
        self._display.fusion.install_committed_snapshot(snapshot)
        print(f"[Step1] fusion settings committed: {snapshot['hash'][:12]}")
        # Results of other settings are now out of date, and so is a choice.
        if self.__dict__.get("_preseg_results") is not None:
            self._refresh_preseg_results()
        self._update_fusion_settings_state()
        self._schedule_step1_session_save()
        return True

    def _write_fusion_settings(self, snapshot):
        """Put a snapshot on disk whole or not at all. Returns (ok, error)."""
        path = self._fusion_settings_path()
        tmp = path + ".tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                # Block RM (§2.5): project-relative paths on disk.
                json.dump(run_store.to_records(snapshot, run_store.project_dir_of(path)),
                          f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as exc:                            # noqa: BLE001
            print(f"[Step1] fusion settings NOT written: {exc}")
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            return False, exc
        return True, None

    def _forget_fusion_settings(self, reason=""):
        """Another dataset, or a handoff that no longer holds: the snapshot
        described settings for a slide that is no longer on screen."""
        if self._committed_fusion_settings() is not None:
            print(f"[Step1] fusion settings dropped{': ' + reason if reason else ''}")
        self._display.fusion.install_committed_snapshot(None)
        self._update_fusion_settings_state()

    def _update_fusion_settings_state(self):
        """Say, on screen, whether what is drawn is what a search would run."""
        dirty = self._fusion_settings_dirty()
        label = getattr(self, "_fusion_settings_label", None)
        if label is not None:
            if dirty:
                why = self.__dict__.get("_fusion_unsaved_why")
                label.setText("Unsaved fusion changes" + (f" \u2014 {why}" if why else ""))
                theme.role(label, "g2_fusion_unsaved")
                label.setStyleSheet("font-size:10px;")
            else:
                snapshot = self._committed_fusion_settings() or {}
                label.setText(f"Fusion settings saved · {snapshot.get('hash', '')[:8]}")
                theme.role(label, "g2_fusion_saved")
                label.setStyleSheet("font-size:10px;")
        button = getattr(self, "_btn_save_fusion_settings", None)
        if button is not None:
            button.setEnabled(dirty)
        self._check_save_unlock()          # Generate needs saved settings
        return dirty

    def _require_committed_fusion_settings(self, what):
        """Refuse to start `what` while the screen and the snapshot disagree."""
        if not self._fusion_settings_dirty():
            return True
        why = self.__dict__.get("_fusion_unsaved_why")
        QMessageBox.warning(
            self, "Unsaved fusion changes",
            (f"Something the fusion is made of has changed: {why}.\n\n" if why else "")
            + f"{what} runs on the saved fusion settings, and the channel "
            "settings on screen have not been saved.\n\nClick "
            "\"Save Fusion Settings\" first — the preview keeps following "
            "what you change, and a running job keeps the settings it started "
            "with.")
        print(f"[Step1] {what} refused: fusion settings are unsaved")
        return False

    def _save_allowed(self):
        """Generate needs saved fusion settings, nothing else: no
        pre-segmentation result (user ruling 2026-11-10, docs/
        v17_step1_generate_decouple_plan.md §2). The other checks (an ROI for
        ROI-only output, a window for every weighted channel, a saved Step0
        result) are made, with their reasons, when it is clicked."""
        if self.__dict__.get("loader") is None:
            return False
        worker = self.__dict__.get("_fusion_worker")
        if worker is not None and worker.isRunning():
            return False
        if self.__dict__.get("_display") is None or self._committed_fusion_settings() is None:
            return False
        return not self._fusion_settings_dirty()

    def _generate_params_selection(self):
        """The pre-segmentation result whose parameters a Generate saves:
        one chosen with Use, else None (Step2 then starts from its manual
        default)."""
        if (self.__dict__.get("_p2_params") is not None
                and self.__dict__.get("_params_source") == PRESEG_SOURCE
                and self.__dict__.get("_preseg_selected") is not None):
            return self._preseg_selected
        return None

    def _check_save_unlock(self):
        """Generate's button follows `_save_allowed`; the bar says whether a
        chosen result's parameters go with it."""
        button = self.__dict__.get("btn_save")
        if button is None:
            return
        allowed = self._save_allowed()
        button.setEnabled(allowed)
        label = self.__dict__.get("_fusion_lbl")
        if not allowed or label is None:
            return
        if self._generate_params_selection() is not None:
            method = (self._p2_params or {}).get("method", "")
            label.setText(f"Result chosen ({method}): Generate also saves its "
                          f"parameters for Step2")
        else:
            label.setText("No pre-segmentation result chosen: Generate writes the "
                          "image only; set the parameters in Step2")

    # ── Lock / unlock UI during fusion ──────────────────────────────

    def _set_intensity_editing_enabled(self, enabled):
        """Lock or release the ONE Intensity window for a running job.

        A LOCK, not a step policy: what may not happen during a fusion run is
        an edit landing while the worker writes from a frozen copy of the
        configuration. Which step the user is looking at has nothing to do
        with it -- Min/Max/Gamma are editable in Step0, Step1, Step2 and
        Step3 alike.
        """
        if enabled:
            self._display.unlock_intensity()
        else:
            self._display.lock_intensity("a fusion run is using a frozen "
                                         "copy of the configuration")

    def _lock_ui(self):
        """Disable all interactive elements during fusion."""
        # The mapping was frozen a moment ago; letting it be edited while the
        # worker fuses with the frozen copy would put the screen and the file
        # back out of step for the length of the run.
        self._set_intensity_editing_enabled(False)
        self.btn_save.setEnabled(False)
        self.config.setEnabled(False)
        self.search.setEnabled(False)
        self._btn_back_to_step0.setEnabled(False)

    def _unlock_ui(self):
        """Re-enable UI after fusion completes or errors."""
        self._set_intensity_editing_enabled(True)
        self.config.setEnabled(True)
        self.search.setEnabled(True)
        self._btn_back_to_step0.setEnabled(True)
        # Only re-enable save if a chosen result is still there to save
        if self._save_allowed():
            self.btn_save.setEnabled(True)

    # ── Fusion worker callbacks ───────────────────────────────────────

    def _on_fusion_progress(self, done, total, msg):
        pct = int(done / total * 100) if total > 0 else 0
        self._fusion_pbar.setValue(pct)
        self._fusion_lbl.setText(msg)
        d = getattr(self, "_fusion_dialog", None)
        if d is not None and not self._fusion_stopping:
            d.setValue(pct)
            d.setLabelText(msg)

    def _on_fusion_done(self, zarr_path):
        pending = self.__dict__.get("_rm_pending_fuse")
        if pending is not None and self._fusion_stopping:
            # Block RM (§5): Cancel was pressed; the job finished anyway.
            # Cancelled means no new fuse run: the existing ones are unchanged.
            print("[Step1] fusion finished after Cancel: no fuse run published")
            self._fusion_lbl.setText("Fusion cancelled — no new result was made")

            def _release():
                self._rm_discard_fuse("cancelled")
                self._close_fusion_dialog()
                self._unlock_ui()
            self._after_fusion_thread_exit(_release)
            return
        if pending is not None:
            try:
                zarr_path = self._rm_commit_fuse() or zarr_path
            except Exception as exc:                        # noqa: BLE001
                print(f"[Step1] fuse run not published: {exc}\n{traceback.format_exc()}")
                self._rm_discard_fuse(f"publishing failed: {exc}")
                self._on_fusion_error(f"The fused products were written but the run "
                                      f"could not be published: {exc}")
                return
        self._fusion_pbar.setValue(100)
        result_name = "DAPI input zarr"
        self._fusion_lbl.setText(f"✓  {result_name} complete → {zarr_path}")
        self._fused_zarr_path = zarr_path
        self.step1_output = {
            "correction_config_path": os.path.join(OUTPUT_DIR, "correction_config.json"),
            "zarr_path": zarr_path,
            "segmentation_param_path": getattr(self, "_pending_segmentation_param_path", ""),
            "roi_info": self._rois if self._rois else [],
            "output_dir": OUTPUT_DIR,
            "step2_dir": (self.step0_output or {}).get("step2_dir", ""),
            "roi_id": (self.step0_output or {}).get("roi_id", ""),
            "roi_dir": (self.step0_output or {}).get("roi_dir", ""),
            "ome_tiff_path": OME_TIFF_FILE,
        }
        if self.step1_output.get("roi_id") and self.step0_output.get("project_output_dir"):
            try:
                mark_roi_step(self.step0_output["project_output_dir"], self.step1_output["roi_id"], "step1", "done")
            except Exception as exc:                        # noqa: BLE001
                error_hook.report(exc, "Step1: the ROI's step status not updated")
        self.step1_done = True
        self._update_next_button()
        # §2: this Generate is the newest choice of Step2's parameters.
        handover = self.__dict__.pop("_pending_step2_handover", None)
        if handover is not None:
            self._step2_handover = handover
            self._rm_step2_draft_pending = False    # an older draft does not come back
            self._apply_step2_handover()
        # Block RM: a fuse run carries its identity in its own params.json.
        if self.__dict__.get("_rm_fuse_mode"):
            self._rm_note_viewing(os.path.dirname(os.path.abspath(zarr_path)))
        self._save_step1_session()
        # Count per-ROI zarrs from meta (a data version keeps its own, beside
        # its fused products -- block DV)
        meta_path = os.path.join(os.path.dirname(os.path.abspath(zarr_path)), "fusion_meta.json")
        if not os.path.isfile(meta_path):
            meta_path = os.path.join(OUTPUT_DIR, "fusion_meta.json")
        n_zarrs = 1
        try:
            with open(meta_path) as f:
                meta = json.load(f)
            n_zarrs = len(meta.get("regions", [1]))
        except Exception:
            pass

        def _release():
            self._close_fusion_dialog()
            self._unlock_ui()
            QMessageBox.information(
                self, f"{result_name} complete",
                f"{'ROI' if self._rois else 'Full WSI'} {result_name.lower()} done  "
                f"({n_zarrs} zarr(s))\n\n"
                f"First zarr → {zarr_path}\n\n"
                f"Click  [Next → Step 2]  to proceed to segmentation."
            )
        self._after_fusion_thread_exit(_release)

    def _on_fusion_error(self, msg):
        self._fusion_lbl.setText(f"✗  Fusion error — see terminal for details")
        print(f"[Fusion Error]\n{msg}")

        def _release():
            # Block RM: the thread has ended -- its unpublished run goes.
            self._rm_discard_fuse("the Generate did not complete")
            self._close_fusion_dialog()
            self._unlock_ui()
            QMessageBox.critical(self, "Fusion Error", msg)
        self._after_fusion_thread_exit(_release)

    def _after_fusion_thread_exit(self, action):
        """Block A6 G1: run `action` once the current job's thread has ended.

        The worker emits `finished`/`error` from INSIDE `run()`, before its
        `finally` has cleared its half-built stores; unlocking there let a new
        Save start while the old thread was still deleting files. The reuse
        paths call `_on_fusion_done` with no thread running: they run now.
        """
        worker = self._fusion_worker
        if worker is not None and worker.isRunning():
            self._fusion_exit_actions.append(action)
        else:
            action()

    def _on_fusion_thread_exited(self, worker):
        """`QThread.finished()` of a fusion job: run what waited for it."""
        if worker is not self._fusion_worker:
            return      # retired: its waiting actions were dropped with it
        actions, self._fusion_exit_actions = self._fusion_exit_actions, []
        for action in actions:
            action()

    def _on_fusion_cancel_requested(self):
        """Cancel asks the job to stop; the dialog stays until it has."""
        if getattr(self, "_fusion_dialog", None) is None:
            return              # the dialog is being taken down: not a Cancel
        self._fusion_stopping = True
        worker = self._fusion_worker
        if worker is not None:
            worker.stop()
        d = getattr(self, "_fusion_dialog", None)
        if d is not None:
            # QProgressDialog.cancel() hides the dialog; it is shown again,
            # with its button disabled (not deleted: we are inside its click).
            d.setLabelText("Stopping…  (waiting for the current tile to finish)")
            for button in d.findChildren(QtWidgets.QPushButton):
                button.setEnabled(False)
            d.show()

    def _expected_dapi_input_meta(self, worker_fcfg, _method=None):
        # `_method` is ignored: one image for every method (user ruling
        # 2026-11-10); kept so older callers still work.
        active_roi = self._rois[0] if self._rois else None
        regions = []
        if self._rois:
            for roi in self._rois:
                bbox = [int(v) for v in roi.get("bbox_fullres", [])]
                if len(bbox) == 4:
                    regions.append({
                        "roi_name": roi.get("name") or roi.get("display_name") or "",
                        "roi_id": (self.step0_output or {}).get("roi_id", ""),
                        "roi_bbox": bbox,
                        "shape": [bbox[1] - bbox[0], bbox[3] - bbox[2], 2],
                    })
        else:
            h, w = self.loader.shape
            regions.append({
                "roi_name": "full",
                "roi_id": "",
                "roi_bbox": [0, h, 0, w],
                "shape": [h, w, 2],
            })
        source_path = (
            self._corrected_zarr_path
            or (self.step0_output or {}).get("corrected_zarr_path")
            or getattr(self.loader, "filepath", "")
        )
        meta = {
            "version": 1,
            "purpose": "step1_dapi_input_zarr",
            # no `method`: one image for every method (user ruling 2026-11-10)
            "source_path": os.path.abspath(source_path) if source_path else "",
            "raw_ome_path": os.path.abspath(getattr(self.loader, "filepath", OME_TIFF_FILE)),
            "roi_id": (self.step0_output or {}).get("roi_id", ""),
            "roi_bbox": active_roi.get("bbox_fullres") if active_roi else None,
            "regions": regions,
            "dapi_channel": worker_fcfg.get("nucleus", {}).get("channel"),
            "shape": regions[0]["shape"] if len(regions) == 1 else [r["shape"] for r in regions],
            "dtype": "uint16",
            "resolution": worker_fcfg.get("resolution") or None,
            "normalization_source": "corrected" if self._corrected_zarr_path else "raw",
            "background_correction_source": os.path.abspath(self._corrected_zarr_path) if self._corrected_zarr_path else "",
            "pixel_size": (self.step0_output or {}).get("pixel_size"),
            "artifact_kind": "step1_dapi_input_zarr",
            "fusion_formula_version": FUSION_FORMULA_VERSION,
            # Channel 0 of this file is a full marker fusion — Mesmer's fused
            # mode reads it as the membrane channel — so the weights that made
            # it belong in this identity too. They were absent, which is why a
            # weight change did not invalidate a DAPI-input zarr.
            "fusion_config": worker_fcfg,
            "display_mapping": self._display_mapping_identity(worker_fcfg),
            "code_version": "block01_step1_v9_dapi_meta",
        }
        # Fingerprint the DAPI channel's Step0 manual remap so that changing (or
        # clearing) the remap invalidates the reused DAPI input zarr — otherwise a
        # stale, un-remapped DAPI input is served. Key is added ONLY when the DAPI
        # channel actually carries a remap, so legacy metas (and no-remap runs,
        # which never had the key) still compare equal and are not needlessly
        # regenerated.
        dapi_ch = meta.get("dapi_channel")
        # The windows this run fuses with: Step1's own committed settings
        # (block A6 follow-up, user ruling 2026-10-02 -- no longer Step0's file).
        dapi_remap = (self._fusion_display_mapping(worker_fcfg) or {}).get(dapi_ch) \
            if dapi_ch else None
        if dapi_remap:
            meta["channel_remap_hash"] = self._remap_params_hash({dapi_ch: dapi_remap})
        # The store stamps this into itself, so a finished DAPI-input zarr can
        # be told apart from a truncated one at the same path.
        meta["config_hash"] = self._step1_config_hash(meta)
        return meta

    def _display_mapping_identity(self, worker_fcfg):
        """What every pixel of this artifact was mapped through.

        The fusion weights say how channels are combined; this says what each
        channel's [0,1] signal MEANT before they were combined. A run whose
        Min/Max/Gamma changed is a different result even at identical weights,
        so it belongs in the identity rather than outside it.
        """
        # The numbers only: where they are kept is not part of what the
        # pixels are (block A6 follow-up -- the path of Step0's file was).
        return {"hash": self._remap_params_hash(self._fusion_display_mapping(worker_fcfg))}

    def _fusion_display_mapping(self, worker_fcfg=None):
        """The windows a fusion uses: the run's own config, else Step1's
        committed settings, else the live draft."""
        params = dict((worker_fcfg or {}).get("channel_remap_params") or {})
        if not params:
            params = dict((self._committed_fusion_settings() or {}).get("display_mapping") or {})
        if not params:
            params = dict(self._display_mapping() or {})
        return params

    @staticmethod
    def _remap_params_hash(params):
        payload = json.dumps(params, sort_keys=True, default=str)
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _dapi_meta_compare_view(meta):
        keys = (
            "source_path", "raw_ome_path", "roi_id", "roi_bbox", "regions",
            "dapi_channel", "shape", "dtype", "resolution",
            "normalization_source", "background_correction_source", "pixel_size",
            "code_version", "channel_remap_hash",
            "artifact_kind", "fusion_formula_version", "fusion_config",
            "display_mapping",
        )
        return {k: meta.get(k) for k in keys}

    def _existing_dapi_zarr_path(self):
        meta_path = os.path.join(OUTPUT_DIR, "fusion_meta.json")
        if os.path.exists(meta_path):
            try:
                with open(meta_path, "r", encoding="utf-8") as f:
                    meta = json.load(f)
                regions = meta.get("regions") or []
                if regions:
                    path = regions[0].get("zarr_path")
                    if path and os.path.exists(path):
                        return path
            except Exception:
                pass
        if self._rois:
            name = self._rois[0].get("name", "ROI_1")
            path = os.path.join(OUTPUT_DIR, f"fused_{name}.zarr")
        else:
            path = os.path.join(OUTPUT_DIR, "fused.zarr")
        return path if os.path.exists(path) else ""

    @staticmethod
    def _canonical_step1_config_value(value):
        return _config_hash.canonical_value(value)

    @classmethod
    def _step1_config_hash(cls, value):
        # One implementation, shared with the pre-segmentation run records.
        return _config_hash.config_hash(value)

    def _expected_fused_zarr_meta(self, worker_fcfg, selected_method):
        active_roi = self._active_roi or (self._rois[0] if self._rois else None)
        regions = []
        if self._rois:
            for roi in self._rois:
                bbox = [int(v) for v in roi.get("bbox_fullres", [])]
                if len(bbox) == 4:
                    regions.append({
                        "roi_name": roi.get("name") or roi.get("display_name") or "",
                        "roi_id": (self.step0_output or {}).get("roi_id", ""),
                        "roi_bbox": bbox,
                        "shape": [bbox[1] - bbox[0], bbox[3] - bbox[2], 2],
                    })
        else:
            h, w = self.loader.shape
            regions.append({
                "roi_name": "full",
                "roi_id": "",
                "roi_bbox": [0, h, 0, w],
                "shape": [h, w, 2],
            })
        source_path = (
            self._corrected_zarr_path
            or (self.step0_output or {}).get("corrected_zarr_path")
            or getattr(self.loader, "filepath", "")
        )
        meta = {
            "version": 1,
            "purpose": "step1_fused_zarr",
            "method": selected_method,
            "source_path": os.path.abspath(source_path) if source_path else "",
            "raw_ome_path": os.path.abspath(getattr(self.loader, "filepath", OME_TIFF_FILE)),
            "roi_id": (self.step0_output or {}).get("roi_id", ""),
            "roi_bbox": active_roi.get("bbox_fullres") if active_roi else None,
            "regions": regions,
            "shape": regions[0]["shape"] if len(regions) == 1 else [r["shape"] for r in regions],
            "dtype": "uint16",
            "resolution": worker_fcfg.get("resolution") or None,
            "normalization_source": "corrected" if self._corrected_zarr_path else "raw",
            "background_correction_source": os.path.abspath(self._corrected_zarr_path) if self._corrected_zarr_path else "",
            "pixel_size": (self.step0_output or {}).get("pixel_size"),
            "fusion_config": worker_fcfg,
            # What this file IS. The whole-cell and the DAPI-input runs write the
            # same `fused_<roi>.zarr` filename, so without this a run of one kind
            # could be picked up as the other.
            "artifact_kind": "step1_fused_zarr",
            # Which arithmetic made these pixels.
            "fusion_formula_version": FUSION_FORMULA_VERSION,
            "display_mapping": self._display_mapping_identity(worker_fcfg),
            "code_version": "block01_step1_v12_fused_reuse",
        }
        meta["config_hash"] = self._step1_config_hash(meta)
        return meta

    @staticmethod
    def _is_valid_existing_fused_zarr(path):
        if not path or not os.path.isdir(path):
            return False
        try:
            z = zarr.open(path, mode="r")
            shape = getattr(z, "shape", None)
            if shape is not None and len(shape) >= 3 and int(shape[-1]) == 2:
                return True
            attrs = dict(getattr(z, "attrs", {}) or {})
            if attrs.get("cellpose_channels") == [1, 2] or attrs.get("channel_1") == "nucleus":
                return True
            for key in ("fused", "data", "0"):
                if key in z:
                    arr = z[key]
                    arr_shape = getattr(arr, "shape", None)
                    if arr_shape is not None and len(arr_shape) >= 3 and int(arr_shape[-1]) == 2:
                        return True
        except Exception:
            return False
        return False

    def _body_is_region(self, path, want, label):
        """Does the store itself say it covers the region we expect?

        A store made by the current formula records which ROI it holds and the
        area it covers, so for those fields "not stated" is a mismatch, not a
        pass: every ROI of one run shares a config hash, and the extent of the
        pixels is the only thing that tells them apart.
        """
        try:
            z = zarr.open(path, mode="r")
            attrs = dict(getattr(z, "attrs", {}) or {})
            real_shape = [int(v) for v in (getattr(z, "shape", None) or [])]
        except Exception as exc:
            print(f"[Step1] {label} could not be read: {exc}; regenerating")
            return False
        want_shape = [int(v) for v in (want.get("shape") or [])]
        if want_shape and real_shape and real_shape != want_shape:
            print(f"[Step1] {label} is {real_shape} on disk, not {want_shape}; "
                  "regenerating")
            return False
        current = attrs.get("fusion_formula_version") == FUSION_FORMULA_VERSION
        want_name = str(want.get("roi_name") or "")
        body_name = str(attrs.get("roi_name") or "")
        if want_name and not body_name and current:
            print(f"[Step1] {label} does not say which ROI it holds; regenerating")
            return False
        if want_name and body_name and body_name != want_name:
            print(f"[Step1] {label} holds {body_name}, not {want_name}; "
                  "regenerating")
            return False
        want_bbox = [int(v) for v in (want.get("roi_bbox") or [])]
        body_bbox = [int(v) for v in (attrs.get("bbox_fullres") or [])]
        if want_bbox and not body_bbox and current:
            print(f"[Step1] {label} does not say which area it covers; regenerating")
            return False
        if want_bbox and body_bbox and body_bbox != want_bbox:
            print(f"[Step1] {label} covers {body_bbox}, not {want_bbox}; "
                  "regenerating")
            return False
        return True

    def _expected_region_for_active_roi(self, expected_meta):
        """The one region a single stored path is supposed to hold."""
        regions = list(expected_meta.get("regions") or [])
        if not regions:
            return None
        active = self._active_roi or (self._rois[0] if self._rois else None)
        name = str((active or {}).get("name")
                   or (active or {}).get("display_name") or "")
        if name:
            for region in regions:
                if str(region.get("roi_name") or "") == name:
                    return region
            return None
        return regions[0]

    def _expected_meta_for_current_config(self):
        """The identity a fusion of what is loaded right now would have.

        Built the way `_save` builds it, so a stored result can be compared
        against the configuration in front of the user rather than merely
        against "some Step1 output of the current formula version".
        Returns None when there is not enough loaded to say.
        """
        if self.loader is None:
            return None
        try:
            fcfg = self._effective_fusion_config()
            fcfg.update({
                "ome_tiff": OME_TIFF_FILE,
                "output_dir": OUTPUT_DIR,
                "norm_low": NORM_LOW,
                "norm_high": NORM_HIGH,
                "channel_remap_params": self._fusion_display_mapping(),
            })
            # one image for every method (user ruling 2026-11-10)
            nuc_ch = (fcfg.get("nucleus") or {}).get("channel") \
                or self.config.nucleus_channel()
            fcfg["nucleus"] = {"channel": nuc_ch, "weight": 1.0}
            return self._expected_dapi_input_meta(fcfg)
        except Exception as exc:
            print(f"[Step1] could not describe the current fusion identity: {exc}")
            return None

    def _restorable_fused_zarr(self, path):
        """The session's fused zarr, only if it is still usable as one.

        A session file records a path, and Step2 is handed that path as a
        finished result. Restoring it unchecked was a way around every gate the
        Save path applies: a store made by the old formula, a DAPI-input store
        at the whole-cell name, a run that was cancelled half-way, or a path
        that no longer exists at all could all come back as "Step1 done".
        """
        path = str(path or "")
        if not path:
            return ""
        # A run killed between moving the old store aside and moving the new one
        # in leaves the previous result under `.previous`. Recovering it only at
        # the start of the next fusion would mean the user opens the project and
        # is told Step1 is not done, with the result sitting right there.
        try:
            FullFusionWorker._recover_interrupted_publish(path)
        except Exception as exc:                            # noqa: BLE001
            error_hook.report(exc, "Step1: an interrupted publish could not be recovered")
        if not os.path.isdir(path) or not self._is_valid_existing_fused_zarr(path):
            print(f"[Step1] session fused zarr missing or unreadable: {path}")
            return ""
        attrs = self._fused_zarr_body_identity(path)
        if attrs is None:
            print(f"[Step1] session fused zarr is not marked complete: {path}")
            return ""
        # Block RM (§2, §6): a published fuse run on the correct run being
        # edited is a finished product of its own parameters -- restored
        # whatever the fusion settings say now, if it holds this ROI's region.
        run_dir = os.path.dirname(os.path.abspath(path))
        if run_store.kind_of(run_dir) == "fuse":
            upstream = self._rm_current_correct_run()
            names = {r.get("roi_name"): r.get("zarr_name")
                     for r in run_store.read_params(run_dir).get("regions") or []}
            if (run_store.is_done(run_dir) and upstream
                    and run_store.upstream_of(run_dir) == upstream
                    and any(names.get(n) == os.path.basename(os.path.normpath(path))
                            for n in [str(r.get("name") or "full") for r in self._rois] or ["full"])):
                return path
            print(f"[Step1] {os.path.basename(run_dir)} is not a published result of "
                  f"this Step0 result and region; not restoring {path}")
            return ""
        # And it has to be THIS configuration's result, not merely a result of
        # the current formula: the weights, the display mapping, the ROI and the
        # method all decide what those pixels are. A store of the other kind
        # fails here too, because the expected kind follows from the method.
        expected = self._expected_meta_for_current_config()
        if expected is None:
            print("[Step1] cannot describe the current fusion; not restoring "
                  f"{path}")
            return ""
        if not self._body_matches_expected(path, expected, "the session fused zarr"):
            return ""
        # Which ROI those pixels are. One run writes every ROI with the same
        # config hash, so without this a session could hand Step2 the fusion of
        # a neighbouring region and nothing would notice.
        want = self._expected_region_for_active_roi(expected)
        if want is None:
            print("[Step1] the session result names no region of this ROI; "
                  f"not restoring {path}")
            return ""
        if not self._body_is_region(path, want, "the session fused zarr"):
            return ""
        return path

    @staticmethod
    def _fused_zarr_body_identity(path):
        """What the store itself says it is, or None if it will not say.

        The sidecar describes a path, not a file: a run that was cancelled or
        crashed part-way left a store of the right shape at that path with the
        previous run's meta still beside it. Only the store's own attrs,
        written last, can tell a finished result from a truncated one.
        """
        try:
            attrs = dict(getattr(zarr.open(path, mode="r"), "attrs", {}) or {})
        except Exception as exc:
            print(f"[Step1] could not read the fused zarr attrs: {exc}")
            return None
        if attrs.get("complete") is not True:
            return None
        return attrs

    def _body_matches_expected(self, path, expected_meta, label):
        """Fail closed unless the store itself matches the identity we want."""
        attrs = self._fused_zarr_body_identity(path)
        if attrs is None:
            print(f"[Step1] {label} at {path} is not marked complete; regenerating")
            return False
        kind = str(attrs.get("artifact_kind") or "")
        want_kind = str(expected_meta.get("artifact_kind") or "")
        if kind != want_kind:
            print(f"[Step1] {label} says it is {kind or 'an unknown kind'}, "
                  f"not {want_kind}; regenerating")
            return False
        if attrs.get("fusion_formula_version") != expected_meta.get(
                "fusion_formula_version"):
            print(f"[Step1] {label} was made by formula "
                  f"{attrs.get('fusion_formula_version')!r}, not "
                  f"{expected_meta.get('fusion_formula_version')!r}; regenerating")
            return False
        body_hash = str(attrs.get("config_hash") or "")
        want_hash = str(expected_meta.get("config_hash") or "")
        if not body_hash or body_hash != want_hash:
            print(f"[Step1] {label} carries config hash {body_hash or 'none'}, "
                  f"not {want_hash or 'none'}; regenerating")
            return False
        return True

    def _preview_channel_signal(self, ch, arr, remap):
        """One channel's [0,1] signal for the Step1 fusion PREVIEW, cached.

        A thin delegate, for the same reason as `_overlay_gray`: one
        implementation in `core.preview_compose`, two callers -- this window's
        immediate redraws and the background frame worker.
        """
        return preview_compose.channel_signal(
            self._preview_patch_idx, ch, arr, remap, self._signal_cache,
            self.loader._norm, span=perf_trace.span)

    # ── Save ────────────────────────────────────────────────────────

    def _display_mapping(self, channels=None, blocking=True,
                         resident_only=False, computed_only=False):
        """The Min/Max/Gamma Step1 should DRAW with, for the channels asked for.

        The draft: what the Intensity window is showing the user right now.
        Nothing is written until a Save commits it, so a slider that has moved
        is visible here immediately and on disk not at all — which is exactly
        why a Save commits the draft before it fuses anything, and why an
        uncommitted draft makes an existing result unreusable.

        Falls back to the committed file when there is no draft (no workbench
        engaged yet), so a freshly opened project still draws with the mapping
        its handoff carries.

        `resident_only=True` exists for callers that must not wait on pixels,
        and the render paths deliberately do NOT use it yet: a frame that skips a
        channel's window draws that channel with a provisional percentile
        instead, and the screen would stop matching what a Save writes --
        the one equality this preview exists to keep. Scoping WHICH channels
        are asked for is what makes the wait affordable: one channel's window
        is computed once and cached, where 29 were computed per first frame.

        `channels` is NOT optional in the render paths, and this is why:
        called with nothing, `display_mapping_for_preview()` completes the
        draft for every channel the loader has, computing an automatic window
        for each one it has never seen -- from whole-slide pixels, on the GUI
        thread. MEASURED on the real desk: the first frame after a patch was
        drawn showed DAPI alone and took 7493.66 ms, of which the remap it
        actually drew was 3.98 ms and the composite 19.65 ms; the other 7.47
        seconds were spent seeding windows for the 28 channels that frame did
        not contain, while the window answered nothing and the second patch
        the user had already drawn sat in the event queue. A frame asks for
        the channels it draws.
        """
        step0 = getattr(self, "_step0", None)
        draft = {}
        if step0 is not None and hasattr(step0, "display_mapping_for_preview"):
            try:
                draft = step0.display_mapping_for_preview(
                    channels=channels, blocking=blocking,
                    resident_only=resident_only,
                    computed_only=computed_only) or {}
            except Exception as exc:
                print(f"[Step1] could not read the display mapping: {exc}")
                draft = {}
        if draft:
            return draft
        return self._load_step0_remap_params()[0]

    def _without_remap_placeholders(self, params):
        """`params` without the 0..1 placeholders an older Step0 Save wrote
        for channels it had no window for, on an integer slide
        (docs/v17_step0_placeholder_windows_plan.md §2.3). After the file's
        hash was checked; the file itself is not touched."""
        st0 = self.__dict__.get("_step0")
        is_int = getattr(st0, "_slide_is_integer", None)
        try:
            integer = bool(is_int()) if is_int is not None else False
        except Exception:                                   # noqa: BLE001
            integer = False
        if not integer:
            return params
        from .step0 import window_tables
        return {n: pr for n, pr in params.items() if not window_tables.is_placeholder(pr)}

    def _load_step0_remap_params(self):
        """Load the Step0 Channel Remap config (if any) as {channel: params}.

        Looks in the ROI step0 dir first (canonical <roi>/step0/
        step0_channel_remap.json), then the legacy step1_5/channel_remap_configs
        location. Returns ({}, "") when none is found."""
        try:
            from ..utils.channel_remap_config import load_channel_remap_config
        except Exception:
            return {}, ""
        cands = []
        s0 = self.step0_output or {}
        # Schema-v2 handoffs carry the canonical path and semantic hash.  This
        # is the normal path: do not consult the Step0 widget or legacy folders,
        # even when the declared file is absent.  A missing file means this
        # handoff has no remap config, not that another ROI's config is suitable.
        if int(s0.get("handoff_schema_version", 1) or 1) >= 2:
            declared_raw = s0.get("channel_remap_config_path") or ""
            if not declared_raw:
                return {}, ""
            declared = os.path.abspath(declared_raw)
            if not os.path.exists(declared):
                return {}, ""
            expected_hash = str(s0.get("channel_remap_config_hash") or "")
            try:
                from ..utils.channel_remap_config import channel_remap_config_hash
                cfg = load_channel_remap_config(declared)
                actual_hash = channel_remap_config_hash(cfg)
                if expected_hash and actual_hash != expected_hash:
                    print(f"[Step1] remap hash mismatch for handoff: expected={expected_hash} actual={actual_hash}")
                    return {}, ""
                first = next(iter((cfg.get("rois") or {}).values()), {})
                chans = first.get("channels") or {}
                params = {str(n): dict(pr) for n, pr in chans.items()}
                return self._without_remap_placeholders(params), declared
            except Exception as exc:
                print(f"[Step1] remap config load failed {declared}: {exc}")
                return {}, ""

        # Explicit legacy compatibility only.  Older manifests did not declare
        # a canonical remap path; their fallback is intentionally isolated.
        st0 = getattr(self, "_step0", None)
        last = getattr(st0, "_last_saved_remap_path", "") if st0 is not None else ""
        if last:
            cands.append(last)
        if st0 is not None and hasattr(st0, "_step0_conditioning_config_path"):
            try:
                cands.append(st0._step0_conditioning_config_path())
            except Exception:
                pass
        if s0.get("step0_dir"):
            cands.append(os.path.join(s0["step0_dir"], "step0_channel_remap.json"))
        out = s0.get("output_dir") or s0.get("project_output_dir") or OUTPUT_DIR
        cands.append(os.path.join(out, "step1_5", "channel_remap_configs",
                                  "step0_channel_remap.json"))
        seen = set()
        for p in cands:
            if not p or p in seen:
                continue
            seen.add(p)
            if os.path.exists(p):
                # mtime cache: the preview calls this on every redraw; avoid
                # re-reading the JSON unless the file changed.
                try:
                    mt = os.path.getmtime(p)
                except OSError:
                    mt = None
                cached = getattr(self, "_remap_cache", None)
                if cached and cached[0] == p and cached[1] == mt:
                    return self._without_remap_placeholders(cached[2]), p
                try:
                    cfg = load_channel_remap_config(p)
                    chans = cfg.get("channels") or {}
                    if chans:
                        params = {str(n): dict(pr) for n, pr in chans.items()}
                        self._remap_cache = (p, mt, params)
                        return self._without_remap_placeholders(params), p
                except Exception as exc:
                    print(f"[Step1] remap config load failed {p}: {exc}")
        return {}, ""

    def _save(self):
        """Generate DAPI input zarr (user ruling 2026-11-10, docs/
        v17_step1_generate_decouple_plan.md): one image for every method, no
        pre-segmentation needed. With a result chosen (Use) its parameters
        are saved too, as Step2's; without one only the image is written and
        Step2 starts from its manual default."""
        enabled_rois = list(self._rois)
        preseg_cfg = None
        if self._params_source == PRESEG_SOURCE:     # a result chosen with Use
            ok, why = self._preseg_selection_valid()
            if not ok:
                self._drop_preseg_selection()
                QMessageBox.warning(self, "Pre-segmentation result",
                                    f"The chosen result can no longer be used: {why}.")
                return
            # Built before anything is written, so a result that cannot hand
            # over its contract leaves no half-saved state behind.
            try:
                preseg_cfg = self._preseg_segmentation_config()
            except preseg_contract.ContractError as exc:
                QMessageBox.warning(self, "Pre-segmentation result",
                                    f"The chosen result cannot be saved for Step2: {exc}.")
                return
        if OUTPUT_DIR:
            os.makedirs(OUTPUT_DIR, exist_ok=True)
        if self._corrected_zarr_mode == "roi_only" and not self._rois:
            QMessageBox.warning(
                self, "ROI required",
                "Step0 corrected output is ROI-only, but no ROI is loaded."
            )
            return

        if not self._require_committed_fusion_settings(
                "Generating the DAPI input zarr"):
            return
        if self._committed_fusion_settings() is None:
            QMessageBox.warning(self, "Generate",
                                "Save the fusion settings first (Save Fusion Settings).")
            return

        # ── Every weighted channel has a window ──────────────────────
        # (Block A6 follow-up, user ruling 2026-10-02: Generate no longer
        # writes Step1's windows back into Step0's Intensity file -- it fuses
        # with Step1's own committed settings and touches nothing of Step0.)
        # A channel that carries weight but has no window would be drawn on
        # screen and left out of the fusion, so it is refused by name.
        snapshot_windows = (self._committed_fusion_settings() or {}).get("display_mapping") or {}
        missing = sorted(str(c) for c in self._fusion_weighted_channels()
                         if str(c) not in snapshot_windows)
        if missing:
            QMessageBox.warning(
                self, "Save",
                "These weighted channels have no display window in the saved "
                "fusion settings, so nothing was fused:\n\n  " + ", ".join(missing)
                + "\n\nSave the fusion settings again.")
            print(f"[Step1] save aborted: no display window for {missing}")
            return

        # ── What this Save fuses with ─────────────────────────────────
        # (Block U1, user ruling 2026-09-26: kept in step1_session.json as
        # `last_save`; Step1 writes no fusion_config.json any more.)
        # The COMMITTED settings, the same ones every search ran on, so the
        # file and the results that led to it describe one configuration. An
        # unticked channel is not in them, whatever weight it still holds.
        snapshot = self._committed_fusion_settings() or {}
        fcfg = copy.deepcopy(snapshot.get("fusion_config")
                             or self._effective_fusion_config())
        # The mapping comes from the SAME snapshot, not from a file read back
        # through the handoff. Reading it back meant the manifest path this
        # window still held could name the mapping from before the commit that
        # had just happened: the searches would have run on the new numbers and
        # the fused.zarr been written with the old ones.
        remap_params = copy.deepcopy(snapshot.get("display_mapping") or {})
        remap_src = "the committed fusion settings"
        if not remap_params:
            remap_params, remap_src = self._load_step0_remap_params()
        if remap_params:
            print(f"[Step1] fusion applies manual remap from {remap_src} "
                  f"({len(remap_params)} channels)")
        fcfg.update({
            "ome_tiff":   OME_TIFF_FILE,
            "output_dir": OUTPUT_DIR,
            "norm_low":   NORM_LOW,
            "norm_high":  NORM_HIGH,
            "channel_remap_params": remap_params,
            "saved_at":   time.strftime("%Y-%m-%d %H:%M:%S"),
        })
        self._last_save = json.loads(json.dumps(fcfg, default=str))
        self._schedule_step1_session_save()

        # ── The chosen result's parameters (only with a Use) ──────────
        # Parameters set by hand are Step2's (its manual source): Step1 saves
        # only a chosen pre-segmentation result's.
        cpcfg = preseg_cfg
        selected_method = (cpcfg or {}).get("method") or ""
        fp_method = ""
        if cpcfg is not None:
            # Block RM (§16.3-6): the file names the corrected product by a
            # project-relative path (Step2 resolves it when it loads the file).
            fp_method, _ = save_segmentation_params(
                OUTPUT_DIR, run_store.to_records(cpcfg, run_store.project_dir_of(OUTPUT_DIR)))
            print(f"[Save] {fp_method}")
            print(f"[Step1] saved active segmentation params={fp_method}")
        else:
            print("[Step1] no pre-segmentation result chosen: no segmentation params saved")
        print(f"[Save] fusion settings of this Save -> {self._step1_session_path(OUTPUT_DIR)} (last_save)")
        self._pending_segmentation_param_path = fp_method
        # What Step2 takes once this Generate has finished (§2): the params
        # just saved, else its manual default.
        self._pending_step2_handover = ("params" if cpcfg is not None else "manual",
                                        OUTPUT_DIR)

        # ── One image for every method (user ruling 2026-11-10) ───────
        # ch0 the marker fusion of the committed settings, ch1 the nucleus at
        # weight 1 (full DAPI brightness).
        is_wholecell = False
        self._pending_fused_zarr_meta = None
        nuc_ch = fcfg.get("nucleus", {}).get("channel") or self.config.nucleus_channel()
        worker_fcfg = dict(fcfg)
        worker_fcfg["nucleus"] = {"channel": nuc_ch, "weight": 1.0}
        self._pending_dapi_input_meta = self._expected_dapi_input_meta(worker_fcfg)
        # Block DV (§3.3, §3.12): inside a workspace, a Generate either
        # returns to an existing version with the same content (its fused
        # products are reused) or makes a new one in its own folder.
        # Block RM (§5, §8): inside a workspace the product is a fuse run on
        # the correct run Step1 reads; the same upstream with the same
        # reuse_key is reused, compared field by field.
        rm_roi = self._rm_roi_dir()
        rm_upstream = self._rm_current_correct_run() if rm_roi else ""
        self._rm_fuse_mode = bool(rm_roi)
        rm_key = None
        if rm_roi and not rm_upstream:
            QMessageBox.warning(
                self, "Generate",
                "Step0's result is not a saved correct run of this workspace. "
                "Save in Step0 first.")
            return
        if rm_roi:
            rm_key = self._rm_fuse_reuse_key(self._pending_dapi_input_meta)
            same = run_store.find_same(rm_roi, "fuse", rm_upstream, rm_key)
            if same and self._rm_reuse_fuse_run(same):
                return
        # (outside a workspace a Generate always computes: block RM-4 keeps
        # only §8's reuse)
        # The worker stamps these into the zarr itself, so a finished store can
        # say what it is without a sidecar vouching for it.
        identity = (self._pending_fused_zarr_meta
                    or self._pending_dapi_input_meta or {})
        worker_fcfg["artifact_kind"] = identity.get("artifact_kind") or ""
        worker_fcfg["config_hash"] = identity.get("config_hash") or ""

        # Block PA-3: no grid to choose any more -- the worker cuts the work
        # into chunk-aligned units of its own, so a grid changed neither the
        # memory nor the pixels; asking for one was a control that did
        # nothing.
        n_rows, n_cols = 1, 1

        # ── Start FullFusionWorker ────────────────────────────────────
        rm_run = ""
        if rm_roi:
            rm_run = run_store.new_run(rm_roi, "fuse")
            worker_fcfg["output_dir"] = rm_run
            print(f"[Step1] Generate into {os.path.basename(rm_run)} "
                  f"(published only when every region succeeds)")
        worker = FullFusionWorker(
            loader     = self.loader,
            fusion_cfg = worker_fcfg,
            n_rows     = n_rows,
            n_cols     = n_cols,
            rois       = enabled_rois if self._rois else None,
            # Block A2c 3/3: the pixels through PixelSource, from sources the
            # worker builds itself (raw slide + Step0's saved correction).
            corrected_zarr_path = self._corrected_zarr_path,
            corrected_decisions = dict(self._corrected_decisions),
            use_pixel_sources   = True,
        )
        if rm_run:
            # registered when the run is published (§10), not per region
            worker.register_provenance = False
            self._rm_pending_fuse = {
                "run": rm_run, "upstream": rm_upstream, "worker": worker,
                "params": self._rm_fuse_params(
                    rm_key, selected_method, is_wholecell, snapshot, remap_params,
                    cpcfg, fp_method)}
        started = self._start_fusion_worker(
            worker,
            job_name="DAPI input zarr",
            n_rows=n_rows, n_cols=n_cols)
        if started is None and rm_run:
            self._rm_discard_fuse("the fusion job was not started")

    # ── data versions (block DV) ──────────────────────────────────────

    # ── block RM: fuse runs (docs/v16_run_model_application.md §5, §8) ──

    _RM_KEY_DROP = ("config_hash", "source_path", "raw_ome_path",
                    "background_correction_source", "created_at",
                    "last_used")
    _RM_FCFG_DROP = ("saved_at", "output_dir", "ome_tiff", "config_hash", "artifact_kind")

    def _rm_fuse_reuse_key(self, expected_meta):
        """The fields that change a Generate's pixels (§8, §16.3-5): the
        product kind and the input transforms it applies -- fusion config,
        Intensity mapping, formula version, regions. Paths and times are
        left out (the upstream run is compared separately). No hash."""
        meta = json.loads(json.dumps(expected_meta or {}, default=str))
        key = {k: v for k, v in meta.items() if k not in self._RM_KEY_DROP}
        fcfg = dict(key.get("fusion_config") or {})
        for k in self._RM_FCFG_DROP:
            fcfg.pop(k, None)
        key["fusion_config"] = fcfg
        # Save rewrites the correct run in place, so the upstream path no
        # longer says which pixels a fused product was made of: the
        # component channels' correction identities (as the committed
        # settings recorded them) do. Absent in settings saved before.
        components = self._fusion_component_identity(
            (self._committed_fusion_settings() or {}).get("fusion_config"))
        if components:
            key["components"] = components
        from ..core.project_identity import region_id_of_roi
        key["region_geometry"] = sorted(region_id_of_roi("geometry", r) for r in self._rois)
        return key

    def _rm_regions(self):
        """The analysis regions this Generate fuses, frozen (§7)."""
        if self._rois:
            return [{"roi_name": str(r.get("name") or ""),
                     "type": r.get("type") or r.get("analysis_region_type") or "roi",
                     "bbox_fullres": [int(v) for v in r.get("bbox_fullres") or []],
                     "polygon_fullres": r.get("polygon_fullres") or None}
                    for r in self._rois]
        h, w = (int(v) for v in self.loader.shape[:2])
        return [{"roi_name": "full", "bbox_fullres": [0, h, 0, w], "polygon_fullres": None}]

    def _rm_fuse_params(self, key, method, is_wholecell, snapshot, remap_params, cpcfg,
                        seg_param_path):
        """params.json of the fuse run this Generate makes (§4, §5)."""
        sel = self.__dict__.get("_preseg_selected")
        preseg = ""
        if sel is not None and self._params_source == PRESEG_SOURCE:
            path = preseg_run.run_dir(self._preseg_runs_root(), sel["run"]["run_id"])
            project = run_store.project_dir_of(path)
            try:
                preseg = run_store.rel(project, path) if project else ""
            except ValueError:
                preseg = ""
        weights = {}
        for g in ((snapshot or {}).get("fusion_config") or {}).get("groups", {}).values():
            weights.update({str(c): w for c, w in (g.get("channels") or {}).items()})
        shown = ", ".join(f"{c} {w:g}" for c, w in sorted(weights.items())
                          if isinstance(w, (int, float)) and w)
        kind = "fused" if is_wholecell else "DAPI input"
        return json.loads(json.dumps({
            "kind": "fuse",
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            # no segmentation method: the pixels do not depend on it
            "summary": kind + (f" · {shown}" if shown else ""),
            "artifact_kind": key.get("artifact_kind"),
            "method": method,
            "reuse_key": key,
            "fusion_settings": snapshot,
            "intensity": remap_params,
            "geometry": {"regions": self._rm_regions()},
            "preseg_run": preseg,
            "segmentation_params": {"file": os.path.basename(seg_param_path or ""),
                                    "content": cpcfg},
        }, default=str))

    def _rm_reuse_fuse_run(self, run_dir):
        """Generate with nothing changed: that fuse run is used (§8)."""
        params = run_store.read_params(run_dir)
        fused = [os.path.join(run_dir, r["zarr_name"]) for r in params.get("regions") or []
                 if r.get("zarr_name")]
        expected = self._rm_regions()
        products = params.get("regions") or []
        if ((self._rois and [r.get("roi_name") for r in products] != [r.get("roi_name") for r in expected])
                or len(fused) != len(expected) or not all(os.path.isdir(p) for p in fused)):
            return False
        print(f"[Step1] nothing changed since {os.path.basename(run_dir)}: its products "
              f"are reused")
        self._on_fusion_done(fused[0])
        return True

    def _rm_commit_fuse(self):
        """Every region succeeded: params.json (with the regions' products),
        inputs.json, then .done; then A3 provenance (§10). Returns the first
        region's product."""
        pending = self._rm_pending_fuse
        run_dir, worker = pending["run"], pending["worker"]
        try:
            with open(os.path.join(run_dir, "fusion_meta.json"), encoding="utf-8") as f:
                meta_regions = (json.load(f) or {}).get("regions") or []
        except (OSError, ValueError):
            meta_regions = []
        by_name = {str(r.get("roi_name")): r.get("zarr_path") for r in meta_regions}
        regions = []
        for reg in pending["params"]["geometry"]["regions"]:
            name = os.path.basename(os.path.normpath(by_name.get(reg["roi_name"]) or ""))
            if not name or not os.path.isdir(os.path.join(run_dir, name)):
                raise RuntimeError(f"region {reg['roi_name']!r} has no fused product")
            regions.append({"roi_name": reg["roi_name"], "zarr_name": name})
        project = run_store.project_dir_of(run_dir)
        for meta_name in ("fusion_meta.json",):          # the worker's record: relative
            mpath = os.path.join(run_dir, meta_name)
            if os.path.isfile(mpath):
                with open(mpath, encoding="utf-8") as f:
                    meta = json.load(f)
                # closed before the replace: Windows refuses to replace an open file
                run_store.write_json_atomic(mpath, run_store.to_records(meta, project))
        params = dict(pending["params"], regions=regions)
        identity = (self._pending_fused_zarr_meta or self._pending_dapi_input_meta or {})
        params["identity"] = json.loads(json.dumps(identity, default=str))
        key = params.pop("reuse_key")
        params = run_store.to_records(params, project)       # §2.5
        params["reuse_key"] = key                            # compared as computed
        run_store.write_params(run_dir, params)
        run_store.write_inputs(run_dir, pending["upstream"])
        run_store.publish(run_dir)
        self._rm_pending_fuse = None        # published: nothing left to discard
        for job in getattr(worker, "provenance_jobs", []) or []:
            worker._register_fused(*job)
        print(f"[Step1] fuse run published: {os.path.basename(run_dir)} "
              f"({len(regions)} region(s))")
        return os.path.join(run_dir, regions[0]["zarr_name"])

    def _rm_discard_fuse(self, reason):
        """Cancel / error / not started: no fuse run; its folder goes."""
        pending, self._rm_pending_fuse = self.__dict__.get("_rm_pending_fuse"), None
        if pending is None:
            return
        run_store.discard(pending["run"])
        print(f"[Step1] no fuse run: {reason}; {os.path.basename(pending['run'])} removed")

    def _a8_follow_workspace(self, opened):
        """Block A8: the handoff names the workspace on screen. A current run
        of another workspace is dropped; an OPENED workspace brings back the
        segmentation run it was last looking at (`viewing`) as current at
        once (§3.2 -- before A8 Step4 learnt it only once Step3 was shown)."""
        state = self._project_state
        roi = self._rm_roi_dir()
        here = os.path.realpath(roi) if roi else ""
        previous = self.__dict__.get("_a8_workspace")
        self._a8_workspace = here
        current = state.active_segmentation_run
        # Only a REAL change of workspace drops it (codex A8): a Save in the
        # same workspace keeps a run chosen from another one, or loaded.
        moved = previous is not None and previous != here
        if moved and current is not None and not self._run_in_current_workspace(current.run_dir):
            state.clear_segmentation_run()
        if not opened or state.active_segmentation_run is not None:
            return
        viewing = run_store.session_pointers(roi).get("viewing") if roi else ""
        if viewing and run_store.kind_of(viewing) == "segment" and run_store.is_done(viewing):
            state.choose_segmentation_run(viewing, origin="restore")

    def _run_in_current_workspace(self, run_dir):
        """Is `run_dir` a run of the workspace on screen? True outside any
        workspace (nothing to compare)."""
        roi = self._rm_roi_dir()
        if not roi or not run_dir:
            return bool(run_dir)
        owner = run_store.roi_dir_of(run_dir)
        return bool(owner) and os.path.realpath(owner) == os.path.realpath(roi)

    def _rm_note_viewing(self, run_dir):
        """session.json `viewing` (§6): the most downstream run being viewed."""
        roi = self._rm_roi_dir()
        if (not roi or not run_store.is_done(run_dir) or not run_store.project_dir_of(roi)
                or os.path.realpath(run_store.roi_dir_of(run_dir)) != os.path.realpath(roi)):
            return
        try:
            run_store.update_session(
                roi, viewing=run_store.rel(run_store.project_dir_of(roi), run_dir))
        except (OSError, ValueError) as exc:
            error_hook.report(exc, "Step1: session.json not updated")

    # ── block RM §9: deleting a run and everything made from it ─────────

    def _rm_release_paths(self, paths):
        """Before `paths` move to the trash: Step1, Step2, Step3 and Step4
        let go of a result inside them."""
        roots = [os.path.realpath(p) for p in paths]

        def _inside(path):
            if not path:
                return False
            real = os.path.realpath(path)
            return any(real == r or real.startswith(r + os.sep) for r in roots)
        runs = {r.run_dir for r in self.__dict__.get("_step3_mask_runs") or []}
        current = self._project_state.active_segmentation_run      # block A8 (C-a)
        if (current is not None and _inside(current.run_dir)) or any(_inside(r) for r in runs):
            # multi-result plan §3.1: only those runs leave Step3
            self._step3_release_runs(_inside)
        step4 = self.__dict__.get("_step4")
        if step4 is not None and _inside(getattr(getattr(step4, "_job", None), "run_dir", "")):
            step4.set_run("")
        step2 = self.__dict__.get("_step2")
        if step2 is not None and _inside(step2._zarr_edit.text().strip()):
            step2._zarr_edit.setText("")
            step2._zarr_path = None
            if hasattr(step2, "set_region_inputs"):
                step2.set_region_inputs({})
        if _inside(self.__dict__.get("_fused_zarr_path") or ""):
            self._fused_zarr_path = ""
            self.step1_output = {}
            self.step1_done = False
            self._update_next_button()

    def _rm_delete_run(self, run_dir, parent=None):
        """The × of a run: it and every run made from it go into the
        project's trash, downstream first, after one confirmation listing all
        of them; refused while anything runs. A move that fails stops the
        deletion there: what moved is said, what stays is whole (§9)."""
        from ..utils import trash
        run_dir = os.path.abspath(run_dir)
        if not run_store.is_done(run_dir):
            return False
        why = self._busy_reason()
        if why:
            QMessageBox.information(parent or self, "Delete",
                                    f"Nothing can be deleted while {why}.")
            return False
        victims = run_store.downstream_of(run_dir) + [run_dir]
        listed = "\n".join(f"  {run_store.kind_of(r):8s} {run_store.display_name(r)}"
                           for r in victims)
        more = ("\n\nEach result below the first was made from it, so they go "
                "together." if len(victims) > 1 else "")
        if run_store.kind_of(run_dir) == "correct" and os.path.abspath(run_dir) == \
                os.path.abspath(run_store.session_pointers(
                    run_store.roi_dir_of(run_dir)).get("editing") or "."):
            more += ("\n\nThis is the Step0 result being edited: Step1 and Step2 cannot "
                     "be used until Step0 is saved again.")
        from .theme import dialogs as theme_dialogs
        if not theme_dialogs.confirm_danger(
                parent or self, "Delete",
                f"Move into the project's trash (kept 30 days):\n\n{listed}{more}"):
            return False
        roi = run_store.roi_dir_of(run_dir)
        project = run_store.project_dir_of(roi)
        ptr = run_store.session_pointers(roi)
        chains = {p: run_store.chain(p) for p in ptr.values() if p}
        self._rm_release_paths(victims)
        entry = trash.move(project, os.path.basename(roi), "runs", victims,
                           details={"run": run_store.rel(project, run_dir)})
        moved = [os.path.join(project, *i["from"].split("/")) for i in entry["items"]]
        replacements = {p: run_store.nearest_survivor(c, moved)
                        for p, c in chains.items() if os.path.abspath(p) in
                        {os.path.abspath(m) for m in moved}}
        if replacements:
            run_store.repoint_session(roi, replacements)
        self._rm_register_deletion(project, entry)
        print(f"[Delete] moved to the trash: {[i['from'] for i in entry['items']]}")
        if entry["error"]:
            print(f"[Delete] STOPPED: {entry['error']}; still in place: {entry['not_moved']}")
            QMessageBox.warning(
                parent or self, "Delete stopped",
                f"The deletion stopped: {entry['error']}\n\n"
                f"Moved to the trash: {len(entry['items'])}\n"
                f"Still in place: {', '.join(entry['not_moved'])}")
        self._step3_refresh_masks()
        self._rm_bind_step2()
        return True

    @staticmethod
    def _rm_register_deletion(project, entry):
        """The A3 `deletion` entry of a trash entry (auxiliary: logged)."""
        from ..core import provenance as prov
        try:
            prov.register(project, "deletion", prov.location(project, entry["folder"]),
                          os.path.basename(entry["folder"]),
                          workspace_id=str(entry.get("workspace") or ""),
                          parameters={"what": entry.get("what"),
                                      "run": (entry.get("details") or {}).get("run", ""),
                                      "status": entry.get("status"),
                                      "moved": [{"from": i["from"], "to": i["to"]}
                                                for i in entry["items"]],
                                      "not_moved": list(entry.get("not_moved") or [])})
        except Exception as exc:               # noqa: BLE001 -- auxiliary record
            print(f"[Provenance] deletion not recorded ({type(exc).__name__}: {exc})")

    def _before_product_swap(self):
        """Step0 is about to move a Save's channels into the corrected
        product (`core.product_swap`, on this thread): no reader may be part
        way through it. The tissue preview's saved-stage reader and the patch
        loaders are let go -- their late results are refused -- and none can
        start until the move has returned."""
        self._display._stop_saved_worker()
        self._stop_all_loaders()

    STEP2_RUNNING = "a Step2 segmentation is running"

    def _busy_reason(self):
        """Why nothing may be deleted now ('' / None when it may): a Step0
        Save, a Generate, a Step2 run or a Step4 extraction is running
        (§4: deleting waits until it has finished)."""
        def _running(worker):
            return worker is not None and hasattr(worker, "isRunning") and worker.isRunning()
        if _running(self.__dict__.get("_fusion_worker")) or any(
                _running(w) for w in self.__dict__.get("_retired_fusion_workers") or []):
            return "a Generate (fusion) is running"
        step0 = self.__dict__.get("_step0")
        if _running(getattr(step0, "_wsi_worker", None)):
            return "a Step0 Save is running"
        if _running(getattr(self.__dict__.get("_step4"), "_worker", None)):
            return "a Step4 extraction is running"
        job = self.__dict__.get("_preseg_job")
        if job is not None and job.is_running():
            return "a pre-segmentation run is running"
        job = self.__dict__.get("_random_patch_job")
        if job is not None and job.is_running():
            return "random patches are being generated"
        # last: it alone leaves the ROI blocks usable (`_roi_blocks_locked`)
        if _running(getattr(self.__dict__.get("_step2"), "_worker", None)):
            return MainWindow.STEP2_RUNNING
        return None


    def _start_fusion_worker(self, worker, job_name, n_rows, n_cols):
        """Bind a fusion job to the dataset and handoff it was started for.

        The token, not the handler, is what makes a callback legitimate: the
        business callbacks are wrapped here, because `_on_fusion_done` is also
        called synchronously by the reuse paths, where there is no worker and
        nothing to invalidate.
        """
        old = self._fusion_worker
        if old is not None and old is not worker and old.isRunning():
            # Block A6 G1: the UI is locked until a job's thread has ended, so
            # this is not reachable from the screen; refuse rather than run two.
            print("[Step1] fusion not started: the previous job's thread "
                  "has not ended yet")
            return None
        self._fusion_worker = worker
        self._fusion_exit_actions = []
        self._fusion_stopping = False
        # No other fusion thread of this window is alive (a retired one may
        # still be writing): only then are `.inprogress.*` dirs leftovers.
        if hasattr(worker, "sweep_leftovers"):
            worker.sweep_leftovers = not any(
                w.isRunning() for w in self._retired_fusion_workers)
        self._fusion_run_id += 1
        token = {
            "run": self._fusion_run_id,
            "dataset_gen": int(self._dataset_gen_seen),
            "manifest": str((self.step0_output or {}).get("step0_manifest_path") or ""),
            "source_identity": (self.step0_output or {}).get("source_identity"),
        }
        self._fusion_token = token
        worker.progress.connect(
            self._guarded_fusion_callback(token, self._on_fusion_progress, "progress"))
        worker.job_finished.connect(
            self._guarded_fusion_callback(token, self._on_fusion_done, "finished"))
        worker.error.connect(
            self._guarded_fusion_callback(token, self._on_fusion_error, "error"))
        # Physical exit: the base `QThread.finished()`, which the worker's own
        # `finished(str)` shadows.
        thread_finished(worker).connect(
            lambda w=worker: self._on_fusion_thread_exited(w))

        self._lock_ui()
        self._fusion_pbar.setValue(0)
        self._fusion_lbl.setText(
            f"Starting {job_name}  {n_rows}×{n_cols} = {n_rows*n_cols} tiles…"
        )
        # Modal progress popup so the user never mistakes a long fusion for a
        # freeze. Cancel maps to the worker's cooperative stop.
        self._fusion_dialog = QProgressDialog(
            f"Generating {job_name}…\nThis can take a while for large images.",
            "Cancel", 0, 100, self)
        self._fusion_dialog.setWindowTitle("Step1 — Fusion")
        self._fusion_dialog.setWindowModality(Qt.WindowModal)
        self._fusion_dialog.setMinimumDuration(0)
        self._fusion_dialog.setAutoClose(False)
        self._fusion_dialog.setAutoReset(False)
        self._fusion_dialog.canceled.connect(self._on_fusion_cancel_requested)
        self._fusion_dialog.setValue(0)
        self._fusion_dialog.show()
        worker.start()
        return token

    def _fusion_callback_allowed(self, token):
        """Is this fusion job still the one allowed to write Step1 state?

        A job is allowed only while it is THE current job, started for the
        dataset generation that is still current and for the handoff Step1 is
        still bound to.  Anything else is a late answer about a slide the user
        has left.
        """
        current = self._fusion_token
        if current is None or token is not current:
            return False
        if int(token.get("dataset_gen", 0)) != int(self._dataset_gen_seen):
            return False
        expected = str(token.get("manifest") or "")
        bound = str((self.step0_output or {}).get("step0_manifest_path") or "")
        if expected:
            if not bound or os.path.abspath(expected) != os.path.abspath(bound):
                return False
        # The manifest path can be reused by a different slide written into the
        # same directory, so the raw identity is compared as well: it is what
        # the authoritative reader itself validates.
        if token.get("source_identity") != (self.step0_output or {}).get("source_identity"):
            return False
        return True

    def _guarded_fusion_callback(self, token, handler, label):
        """Wrap a fusion callback so a retired job's answer is dropped."""
        def _dispatch(*args):
            if not self._fusion_callback_allowed(token):
                print(f"[Step1] dropped late fusion {label} from run "
                      f"{token.get('run')}: it is not the current job")
                return
            handler(*args)
        return _dispatch

    def _retire_fusion_worker(self, reason):
        """Stop the running fusion job and make sure it can never write again.

        `stop()` is cooperative, so returning from here does not mean the
        thread has ended.  Two separate things happen: the token is dropped, so
        every business callback is refused from this line on, and the QThread is
        kept alive by a strong reference until it PHYSICALLY finishes.  Physical
        exit is `QThread.finished()`, which the worker's own `finished(str)`
        shadows — the base signal is fetched explicitly rather than mistaking
        the business one for thread termination.
        """
        self._fusion_token = None
        worker = self._fusion_worker
        self._fusion_worker = None
        # Block RM: likewise its unpublished fuse run (cleanup_incomplete).
        self._rm_pending_fuse = None
        self._fusion_exit_actions = []
        self._fusion_stopping = False
        self._close_fusion_dialog()
        if hasattr(self, "_fusion_bar_widget"):
            self._fusion_bar_widget.setVisible(False)
        if worker is None:
            return False
        print(f"[Step1] retiring fusion job: {reason}")
        try:
            worker.stop()
        except Exception as exc:
            print(f"[Step1] fusion stop() failed: {exc}")
        # Not waited for on the GUI thread: the token is gone, so nothing it
        # sends is used; the reference is kept until it physically ends.
        if worker.isRunning():
            self._retired_fusion_workers.append(worker)
            try:
                physically_finished = thread_finished(worker)
                physically_finished.connect(
                    lambda w=worker: self._drop_retired_fusion_worker(w))
            except Exception as exc:
                print(f"[Step1] could not watch fusion thread exit: {exc}")
            # it may have ended between the check and the connect
            self._drop_retired_fusion_worker(worker)
        return True

    def _drop_retired_fusion_worker(self, worker):
        """Release a retired thread once it has physically ended."""
        if worker.isRunning():
            return
        self._retired_fusion_workers = [
            w for w in self._retired_fusion_workers if w is not worker]

    def _close_fusion_dialog(self):
        """Take the progress dialog down for good.

        `QProgressDialog.close()` emits `canceled`, which would run the Cancel
        handler again (and re-show the dialog) on every normal end; and a
        closed dialog keeps its native window, which under WSLg can stay on
        screen as an empty black window. So: no signals, hide, close, destroy
        (real-machine finding 2026-10-02)."""
        d = getattr(self, "_fusion_dialog", None)
        self._fusion_dialog = None
        if d is not None:
            d.blockSignals(True)
            d.hide()
            d.close()
            d.deleteLater()



# ══════════════════════════════════════════════════════════════════════
#  Segment + Merge Worker  (block03 + block04 combined)
# ══════════════════════════════════════════════════════════════════════
