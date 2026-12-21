"""
block01/ui/widgets/channel_workbench.py — v13.1 channel-first workbench.

Composes the channel-first viewer (see
docs/v13_1_channel_conditioning/04_UI_REDESIGN_SPEC.md):

    Left   : ChannelLayerList            (vertical, no horizontal scroll)
    Center : ChannelViewerCanvas         (large viewer, raw-vs-remapped split)
    Right  : active-channel inspector     (histogram + Min/Max/Brightness/
             Contrast/Gamma + Auto/Reset/Save)
    Bottom : preview load / save config

Step0's Channel Remap workbench (`Step0Page` builds it; its inspector is the
panel inside the shared Intensity window, `intensity_panel_widget`); the
legacy Step1.5 page also builds one. It is self-contained and host-agnostic: feed it channel arrays via set_channel_images(); it produces and
saves a segmentation_preprocess_config via utils.channel_remap_config. It does
NOT run segmentation, touch Step2, or write h5ad.
"""

from __future__ import annotations

import os

import numpy as np
from ...qt import QtWidgets
from ...qt.QtCore import QEvent, Qt, QTimer, Signal
from ...qt.QtGui import QColor

from ...core.channel_remap import (
    apply_channel_remap,
    compose_multichannel_overlay,
    compute_qupath_auto_minmax,
)
from ...utils import perf_trace
from ...utils.channel_remap_config import (
    DEFAULT_AUTO_SATURATION,
    default_channel_remap_config,
    default_channel_remap_params,
    default_source_policy,
    normalize_channel_remap_params,
    normalize_source_policy,
    save_channel_remap_config,
    validate_channel_remap_config,
)
from .channel_histogram_panel import (ChannelHistogramPanel, data_range,
                                      window_bounds)
from .channel_layer_list import ChannelLayerList
from .channel_viewer_canvas import ChannelViewerCanvas

# Standard fluorescence pseudocolors cycled across channels (display only).
# DAPI is forced to blue by the host (Step0) via the colors argument.
_PALETTE = [
    "#00ff00", "#ff0000", "#00ffff", "#ff00ff", "#ffff00",
    "#ffffff", "#ff8800", "#88ff00", "#0088ff", "#ff0088",
]


def _hex_to_rgb01(color):
    """Hex / #rrggbb string -> (r, g, b) floats in [0, 1]. Robust to bad input."""
    c = QColor(color)
    if not c.isValid():
        return (1.0, 1.0, 1.0)
    return (c.redF(), c.greenF(), c.blueF())


class ChannelWorkbench(QtWidgets.QWidget):
    """Channel-first conditioning workbench (v13.1 prototype).

    Signals
    -------
    refresh_requested() : the user asked to (re)load the host's current data
        (e.g. Step3's current ROI). The host connects this to its adapter and
        calls set_channel_images(). The workbench stays ignorant of Step3.
    """

    refresh_requested = Signal()
    # A channel's display colour was changed HERE (the layer list's swatch).
    # Hosts that keep their own channel list (Step0's Background Correction
    # rows) listen so both lists show one colour per channel.
    channel_color_changed = Signal(str, str)   # channel name, "#rrggbb"
    # v15: a channel's remap params changed via the controls (live mutual
    # visibility with the background-correction side).
    params_changed = Signal(str)
    # A channel's pixels were filed (`_install_loaded`), whether or not that
    # seeded its params -- `params_changed` is the USER's signal and a lazy
    # load emits none. A host that keeps the params elsewhere listens here.
    pixels_installed = Signal(str)
    inspector_shown = Signal()

    def __init__(self, parent=None, *, show_reference_bar=True,
                 show_enabled_checkbox=True, multichannel_overlay=False,
                 show_banner=True, step0_intensity_panel=False):
        super().__init__(parent)
        # The "v13.1 prototype" banner is host-optional: Step0 hides it (the tab
        # is self-explanatory); Step1.5 / Step3 keep it.
        self._show_banner = bool(show_banner)
        # Step0 QuPath-style intensity panel: title "Intensity" (purple accent),
        # no Brightness/Contrast, Min/Max as draggable sliders synced with the
        # histogram, wider Channels / narrower inspector, bordered Channels panel.
        # Off elsewhere (Step1.5/Step3 keep the classic "Active Channel" panel).
        self._step0_intensity_panel = bool(step0_intensity_panel)
        # Host-optional surfaces. Step0 conditioning (#6/#8) turns BOTH off: DAPI
        # is a normal conditionable channel there (no reference overlay) and
        # fusion participation is decided by Step1, not a per-channel checkbox.
        # Step1.5 / Step3 keep them on (reference layers + fusion-enable).
        self._show_reference_bar = bool(show_reference_bar)
        self._show_enabled_checkbox = bool(show_enabled_checkbox)
        # QuPath-style multi-channel overlay (Step0): checkbox = display, additive
        # pseudocolor blend of all visible channels. Off (single-channel display)
        # for Step1.5 / Step3, which keep the click-to-show one-channel viewer.
        self._multichannel_overlay = bool(multichannel_overlay)
        # ── model ─────────────────────────────────────────────────────
        self._names = []                 # list[str], display order
        self._raw = {}                   # name -> np.ndarray (preview patch)
        # name -> the channel patch's finite maximum. Only the Min/Max
        # SLIDER RANGE needs it, but computing it means an isfinite mask
        # over the whole patch (6.4 M float32 on a real slide); the value
        # cannot change while the pixels do not, so it is cached and
        # dropped wherever `_raw[name]` is written.
        self._raw_range = {}
        self._params = {}                # name -> normalized params dict
        # (#2) Min/Max/Gamma are GLOBAL per channel (QuPath-style): once the user
        # adjusts a channel, its params stick across patch switches instead of
        # being re-seeded from each new patch's pixels. Only channels never
        # adjusted get auto-seeded. Cleared on a new dataset (different names).
        self._user_adjusted = {}         # name -> bool (user changed its params)
        # Channels whose params were seeded from REAL pixels (or from a host's
        # own seed). A lazy channel that has never been loaded carries the
        # provisional 0..1 placeholder instead, which is NOT a display window:
        # hosts that read these params as their display mapping must ask
        # `channel_params_seeded()` before trusting them.
        self._seeded = set()             # name -> params come from real data
        self._colors = {}                # name -> hex
        self._visible = {}               # name -> bool
        self._active = None              # active channel name
        self._auto_saturation = DEFAULT_AUTO_SATURATION
        self._loading = False            # guard against signal recursion
        self._source = "none"            # "none" | "step3" | "demo" | "file"
        self._context = {}               # provenance/context from the host
        self._source_policy = default_source_policy()  # intensity provenance
        self._channel_meta = {}          # name -> per-channel source metadata
        self._ref_available = {"dapi": False, "mask": False, "fusion": False}
        # Lazy-load: the host may register a provider so channels whose pixels
        # were not pre-loaded (passed as None to set_channel_images) are read
        # on-demand the first time they become active. fn(name) -> 2D array|None.
        self._pixel_provider = None
        # Optional host rule for a channel's initial Min/Max (see
        # `set_display_seed_provider`). None = the plain data min/max.
        self._seed_provider = None
        # Progressive overlay loading: when many channels become visible at once
        # (e.g. the All toggle), the composite shows already-loaded channels
        # immediately and this timer reads the rest one-per-tick so the UI never
        # blocks on ~28 synchronous reads.
        self._progressive_timer = None
        # Set by detach_inspector(): the inspector panel now lives in a host
        # window (Step0's floating "Intensity"), not inside this widget.
        self._inspector_detached = False
        self._inspector = None
        self._inspector_owner = None
        # Set when a preview refresh was SKIPPED because this widget is not on
        # screen while its inspector drives another host (Step0's floating
        # "Intensity" window). The composite is replayed once, on the next
        # showEvent / reattach -- see `_refresh_preview`.
        self._preview_dirty = False
        # Block A9-O3-6 (P1'): Step0's panel host never shows this widget,
        # only the detached inspector. Its 29-row channel list is built when
        # the widget is first on screen, and the inspector's histogram when
        # the inspector is (`_pay_owed_layer_list`, `eventFilter`); the
        # params behind both are installed immediately as before.
        self._layer_list_owed = False
        self._histogram_owed = False

        self._build_ui()
        self._set_controls_enabled(False)
        self._update_status()

    # ── UI construction ───────────────────────────────────────────────
    def _build_ui(self):
        root = QtWidgets.QVBoxLayout(self)
        # Step0 tightens the outer margin to 0 so the Channels border aligns with the
        # BG tab's Channels border (top + left/right); other hosts keep the padding.
        _rm = 0 if self._step0_intensity_panel else 6
        root.setContentsMargins(_rm, _rm, _rm, _rm)
        root.setSpacing(6)

        if self._show_banner:
            banner = QtWidgets.QLabel(
                "Channel Conditioning (v13.1 prototype) — manual remap is for "
                "segmentation only; h5ad expression stays raw/bio-corrected."
            )
            banner.setWordWrap(True)
            banner.setStyleSheet(
                "color:#cdd;background:#202830;border:1px solid #2c3e50;"
                "border-radius:4px;padding:4px;font-size:10px;"
            )
            root.addWidget(banner)

        self._status_lbl = QtWidgets.QLabel()
        self._status_lbl.setWordWrap(True)
        self._status_lbl.setStyleSheet("color:#9fd; font-size:10px; padding:1px 2px;")
        # Step0's Channel Remap hides this provenance line ("Source: manual …")
        # as clutter; the label object stays (text still set) so other code is safe.
        self._status_lbl.setVisible(not self._step0_intensity_panel)
        root.addWidget(self._status_lbl)

        split = QtWidgets.QSplitter(Qt.Horizontal)
        self._h_split = split   # exposed so a host can align its own left column

        # Left — channel layer list + marker bulk controls. Step0 wraps it in a
        # titled "Channels" group box (blue #61afef border + title, drawn in the
        # border gap so it is never covered); the list's own header is hidden.
        if self._step0_intensity_panel:
            left = QtWidgets.QGroupBox("Channels")
            left.setProperty("ds", "channel_frame")
            left.setStyleSheet(
                "QGroupBox{border-width:1px;border-style:solid;border-radius:5px;"
                "margin-top:16px;font-weight:bold;font-size:11px;}"
                "QGroupBox::title{subcontrol-origin:margin;subcontrol-position:"
                "top left;left:8px;padding:0 4px;}")
        else:
            left = QtWidgets.QWidget()
        left_l = QtWidgets.QVBoxLayout(left)
        _m = 6 if self._step0_intensity_panel else 0
        left_l.setContentsMargins(_m, _m, _m, _m)
        left_l.setSpacing(4)
        # (#3 all-toggle + channel-search) Above the list, multichannel overlay
        # only (Step0): an "All" tristate checkbox (check/uncheck every channel)
        # and a QuPath-style search box that filters which channel ROWS are shown
        # (display-only — never touches the model or the overlay). Single-channel
        # hosts don't need either.
        if self._multichannel_overlay:
            all_row = QtWidgets.QHBoxLayout()
            all_row.setSpacing(6)
            self._chk_all = QtWidgets.QCheckBox("All")
            self._chk_all.setTristate(True)
            self._chk_all.setToolTip(
                "Show all channels / hide all channels in the overlay.")
            self._chk_all.clicked.connect(self._on_all_toggled)
            all_row.addWidget(self._chk_all)
            self._search = QtWidgets.QLineEdit()
            self._search.setPlaceholderText("Search channels…")
            self._search.setClearButtonEnabled(True)
            self._search.setToolTip(
                "Filter the channel list by name (case-insensitive). Does not "
                "change which channels are shown in the overlay.")
            self._search.textChanged.connect(self._on_channel_filter)
            all_row.addWidget(self._search, stretch=1)
            left_l.addLayout(all_row)

        self._layer_list = ChannelLayerList(
            show_header=not self._step0_intensity_panel)
        self._layer_list.active_changed.connect(self._on_active_changed)
        self._layer_list.visibility_changed.connect(self._on_visibility_changed)
        self._layer_list.color_clicked.connect(self._on_color_clicked)
        left_l.addWidget(self._layer_list, stretch=1)

        # (#2 declutter) "Select all markers" / "Clear all markers" buttons
        # were removed; the single "All" checkbox above replaces them.

        # Center — viewer
        center = QtWidgets.QWidget()
        cl = QtWidgets.QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        self._center_layout = cl   # host can insert a top bar above the image
        self._canvas = ChannelViewerCanvas()
        cl.addWidget(self._canvas, stretch=1)
        view_bar = QtWidgets.QHBoxLayout()
        # (#5 declutter) "Show remapped" + "Split raw|remapped" toggles removed —
        # the viewer always shows the conditioned (remapped) channel, which is the
        # whole point of this tab. is_split_view() is kept for the v14.2c viewport
        # sync; no UI path enters split now, so it always reports False.
        btn_fit = QtWidgets.QPushButton("Fit view")
        btn_fit.setToolTip("Reset zoom/pan to fit the whole patch.")
        btn_fit.clicked.connect(self._on_fit_view)
        self._btn_fit = btn_fit
        self._view_bar = view_bar
        view_bar.addWidget(btn_fit)
        view_bar.addStretch()
        cl.addLayout(view_bar)
        if self._show_reference_bar:
            cl.addLayout(self._build_reference_bar())
        else:
            # No reference overlay surface (Step0): keep the attrs so callers and
            # status code can probe them without AttributeError.
            self._ref_chk = {}
            self._ref_op = {}

        # Inspector — "Intensity" (Step0) / "Active Channel"
        inspector = self._build_inspector()
        # Kept as an attribute so a host can take the whole panel out of this
        # widget and re-parent it (Step0's floating "Intensity" window).
        self._inspector = inspector
        if self._step0_intensity_panel:
            inspector.installEventFilter(self)      # its Show pays the histogram

        if self._step0_intensity_panel:
            # (#1) Stack Intensity BELOW Channels in a left column (vertical
            # splitter), so the whole left pane is narrow and the image takes the
            # freed horizontal width — more patches fit side by side. The user can
            # drag the Channels|Intensity divider.
            self._histogram.setMinimumWidth(0)
            self._histogram._plot.setMinimumWidth(0)
            left_col = QtWidgets.QSplitter(Qt.Vertical)
            left_col.addWidget(left)          # Channels (top)  — 4/7
            left_col.addWidget(inspector)     # Intensity (bottom) — 3/7
            left_col.setStretchFactor(0, 4)
            left_col.setStretchFactor(1, 3)
            left_col.setSizes([400, 300])
            left_col.setChildrenCollapsible(False)
            self._left_col = left_col
            self._inspector_owner = left_col
            split.addWidget(left_col)
            split.addWidget(center)
            # Left column default width = 3/5 of the previous 240 (~144); the image
            # takes the rest. Still user-draggable.
            split.setStretchFactor(0, 12)
            split.setStretchFactor(1, 88)
            split.setSizes([144, 856])
        else:
            split.addWidget(left)
            split.addWidget(center)
            split.addWidget(inspector)
            self._inspector_owner = split
            split.setStretchFactor(0, 2)
            split.setStretchFactor(1, 5)
            split.setStretchFactor(2, 3)
        root.addWidget(split, stretch=1)

        # Bottom — preview load / save config
        bottom = QtWidgets.QWidget()
        bottom.setLayout(self._build_bottom_bar())
        self._bottom_bar = bottom
        root.addWidget(bottom)

    def _build_inspector(self):
        step0 = self._step0_intensity_panel
        title = "Intensity" if step0 else "Active Channel"
        accent = "#c678dd" if step0 else "#61afef"   # step0: BG Patch-Preview purple
        box = QtWidgets.QGroupBox(title)
        if step0:
            box.setProperty("ds", "intensity_frame")
            box.setStyleSheet(
                "QGroupBox{border-width:1px;border-style:solid;border-radius:5px;"
                "margin-top:16px;font-weight:bold;font-size:11px;}"
                "QGroupBox::title{subcontrol-origin:margin;subcontrol-position:"
                "top left;left:8px;padding:0 4px;}")
        else:
            box.setStyleSheet(
                f"QGroupBox{{border:1px solid {accent};border-radius:5px;"
                f"margin-top:16px;font-weight:bold;color:{accent};font-size:11px;}}"
                f"QGroupBox::title{{subcontrol-origin:margin;subcontrol-position:"
                f"top left;left:8px;padding:0 4px;}}")
        lay = QtWidgets.QVBoxLayout(box)
        lay.setSpacing(6)

        self._active_lbl = QtWidgets.QLabel("(no channel)")
        self._active_lbl.setStyleSheet("font-size:13px;font-weight:bold;")
        lay.addWidget(self._active_lbl)
        self._roi_samples_hint = QtWidgets.QLabel("No overview pixels inside this ROI yet.")
        self._roi_samples_hint.setWordWrap(True)
        self._roi_samples_hint.setStyleSheet("font-size:11px;font-weight:normal;")
        self._roi_samples_hint.hide()
        lay.addWidget(self._roi_samples_hint)

        self._histogram = ChannelHistogramPanel()
        self._histogram.window_changed.connect(self._on_histogram_window)
        lay.addWidget(self._histogram)

        form = QtWidgets.QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        if step0:
            # Compact INLINE rows: label | slider + spin all on ONE row.
            form.setHorizontalSpacing(4)
            form.setVerticalSpacing(3)
            form.setContentsMargins(0, 0, 0, 0)

        # Min/Max spinboxes are the authoritative value holders (params + tests).
        # Min is never negative (bounded at 0 so every setValue path is clamped).
        self._sp_min = QtWidgets.QDoubleSpinBox()
        self._sp_min.setRange(0.0, 1e9)
        self._sp_min.setDecimals(1)
        self._sp_min.valueChanged.connect(self._on_minmax_changed)
        self._sp_max = QtWidgets.QDoubleSpinBox()
        self._sp_max.setRange(-1e9, 1e9)
        self._sp_max.setDecimals(1)
        self._sp_max.valueChanged.connect(self._on_minmax_changed)

        if step0:
            # QuPath layout: Min/Max as draggable sliders + editable spinboxes,
            # two-way synced with the histogram window.
            self._sp_min.setFixedWidth(42)
            self._sp_max.setFixedWidth(42)
            self._sl_min, self._lbl_min = self._minmax_slider_row(
                form, "Min", self._on_min_slider, spin=self._sp_min)
            self._sl_max, self._lbl_max = self._minmax_slider_row(
                form, "Max", self._on_max_slider, spin=self._sp_max)
        else:
            form.addRow("Min", self._sp_min)
            form.addRow("Max", self._sp_max)

        if step0:
            # No Brightness/Contrast controls in the QuPath intensity panel; keep
            # hidden default holders so params/build_config stay unchanged.
            self._sl_bright = QtWidgets.QSlider(Qt.Horizontal)
            self._sl_bright.setRange(-100, 100)
            self._sl_bright.setValue(0)
            self._lbl_bright = QtWidgets.QLabel("0.00")
            self._sl_contrast = QtWidgets.QSlider(Qt.Horizontal)
            self._sl_contrast.setRange(0, 300)
            self._sl_contrast.setValue(100)
            self._lbl_contrast = QtWidgets.QLabel("1.00")
        else:
            self._sl_bright, self._lbl_bright = self._slider_row(
                -100, 100, 0, form, "Brightness")
            self._sl_contrast, self._lbl_contrast = self._slider_row(
                0, 300, 100, form, "Contrast")
        if step0:
            # Gamma: slider + editable spinbox (0.10–3.00), two-way synced.
            grow = QtWidgets.QHBoxLayout()
            grow.setContentsMargins(0, 0, 0, 0)
            self._sl_gamma = QtWidgets.QSlider(Qt.Horizontal)
            self._sl_gamma.setRange(10, 300)
            self._sl_gamma.setValue(100)
            self._sl_gamma.valueChanged.connect(self._on_slider_changed)
            self._lbl_gamma = QtWidgets.QLabel("1.00")   # hidden handler target
            self._lbl_gamma.setVisible(False)
            self._sp_gamma = QtWidgets.QDoubleSpinBox()
            self._sp_gamma.setRange(0.10, 3.00)
            self._sp_gamma.setDecimals(2)
            self._sp_gamma.setSingleStep(0.05)
            self._sp_gamma.setValue(1.0)
            self._sp_gamma.setFixedWidth(42)
            self._sp_gamma.valueChanged.connect(self._on_gamma_spin)
            grow.addWidget(self._sl_gamma, stretch=1)
            grow.addWidget(self._sp_gamma)
            gc = QtWidgets.QWidget()
            gc.setLayout(grow)
            form.addRow("Gamma", gc)
        else:
            self._sl_gamma, self._lbl_gamma = self._slider_row(
                10, 300, 100, form, "Gamma")
        lay.addLayout(form)

        btn_row = QtWidgets.QHBoxLayout()
        self._btn_auto = QtWidgets.QPushButton("Auto")
        self._btn_auto.setToolTip(
            "QuPath-style percentile auto contrast on the current preview patch."
        )
        self._btn_auto.clicked.connect(self._on_auto)
        self._btn_reset = QtWidgets.QPushButton("Reset")
        self._btn_reset.clicked.connect(self._on_reset)
        if step0:
            # Don't let the two buttons set the narrow left-column floor; let them
            # shrink with the column.
            for _b in (self._btn_auto, self._btn_reset):
                _b.setSizePolicy(QtWidgets.QSizePolicy.Ignored,
                                 QtWidgets.QSizePolicy.Fixed)
                _b.setMinimumWidth(0)
        btn_row.addWidget(self._btn_auto)
        btn_row.addWidget(self._btn_reset)
        lay.addLayout(btn_row)

        if self._show_enabled_checkbox:
            self._chk_enabled = QtWidgets.QCheckBox("Enabled (used for fusion)")
            self._chk_enabled.setChecked(True)
            self._chk_enabled.toggled.connect(self._on_enabled_changed)
            if step0:
                # Long label must not force the narrow left column wide; let it clip
                # when the column is dragged narrow (text still readable at default).
                self._chk_enabled.setSizePolicy(
                    QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
            lay.addWidget(self._chk_enabled)

        lay.addStretch()
        return box

    def _slider_row(self, lo, hi, init, form, label):
        row = QtWidgets.QHBoxLayout()
        sl = QtWidgets.QSlider(Qt.Horizontal)
        sl.setRange(lo, hi)
        sl.setValue(init)
        val_lbl = QtWidgets.QLabel(f"{init / 100.0:.2f}")
        val_lbl.setFixedWidth(40)
        val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        sl.valueChanged.connect(self._on_slider_changed)
        row.addWidget(sl, stretch=1)
        row.addWidget(val_lbl)
        container = QtWidgets.QWidget()
        container.setLayout(row)
        form.addRow(label, container)
        return sl, val_lbl

    def _minmax_slider_row(self, form, label, handler, spin=None):
        """A Min/Max row (QuPath step0 panel): draggable slider + an editable
        numeric spinbox (when `spin` is given), both two-way synced with the
        histogram window. Slider range is set per-channel in
        _load_params_into_controls. Returns (slider, value_label); when a spinbox
        is used the label is kept (hidden) only for handler compatibility."""
        row = QtWidgets.QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        sl = QtWidgets.QSlider(Qt.Horizontal)
        # A POSITION along the histogram's x extent, not an intensity: 0 is
        # its left end and _MINMAX_STEPS its right end (`_minmax_span`).
        sl.setRange(0, self._MINMAX_STEPS)
        sl.setValue(0)
        sl.valueChanged.connect(handler)
        row.addWidget(sl, stretch=1)
        val_lbl = QtWidgets.QLabel("0")
        val_lbl.setFixedWidth(48)
        val_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        if spin is not None:
            spin.setVisible(True)           # editable numeric input
            row.addWidget(spin)
            val_lbl.setVisible(False)       # kept as a handler target, not shown
        else:
            row.addWidget(val_lbl)
        container = QtWidgets.QWidget()
        container.setLayout(row)
        form.addRow(label, container)
        return sl, val_lbl

    #: Positions along the Min/Max sliders. Fine enough that one step is
    #: well under the curve's own bin (256 bins over the same extent).
    _MINMAX_STEPS = 1000

    def _minmax_span(self):
        """The intensity extent the Min/Max sliders run over: EXACTLY the
        histogram's x extent (`channel_histogram_panel.window_bounds` of the
        same samples and the same window), so a slider position and the
        line on the curve name the same intensity. It used to be
        0..max+1 in whole numbers while the curve ran data-min..data-max,
        and the two disagreed everywhere but at one point."""
        name = self._active
        arr = self._raw.get(name) if name is not None else None
        if arr is None:
            arr = np.zeros((1, 1), np.float32)
        lo, hi = window_bounds(self._channel_data_range(name, arr),
                               self._sp_min.value(), self._sp_max.value())
        return lo, (hi if hi > lo else lo + 1.0)

    def _slider_value(self, position):
        lo, hi = self._minmax_span()
        return lo + (hi - lo) * float(position) / self._MINMAX_STEPS

    def _slider_position(self, value):
        lo, hi = self._minmax_span()
        pos = int(round((float(value) - lo) / (hi - lo) * self._MINMAX_STEPS))
        return max(0, min(self._MINMAX_STEPS, pos))

    def _on_min_slider(self, v):
        if self._loading or self._active is None:
            return
        value = self._slider_value(v)
        self._lbl_min.setText(f"{value:g}")
        # Drive the authoritative spinbox -> _on_minmax_changed updates the
        # histogram window, preview, params, and re-syncs the sliders.
        self._sp_min.setValue(value)

    def _on_max_slider(self, v):
        if self._loading or self._active is None:
            return
        value = self._slider_value(v)
        self._lbl_max.setText(f"{value:g}")
        self._sp_max.setValue(value)

    def _sync_minmax_sliders(self):
        """Push the current Min/Max spinbox values onto the sliders + labels
        (step0 panel only). Guarded so it never re-triggers the slider handlers;
        preserves the caller's _loading state."""
        if not hasattr(self, "_sl_min"):
            return
        prev = self._loading
        self._loading = True
        try:
            lo = float(self._sp_min.value())
            hi = float(self._sp_max.value())
            self._sl_min.setValue(self._slider_position(lo))
            self._sl_max.setValue(self._slider_position(hi))
            self._lbl_min.setText(f"{lo:g}")
            self._lbl_max.setText(f"{hi:g}")
        finally:
            self._loading = prev

    def _build_reference_bar(self):
        """Reference-layer controls (visualization only): show toggles + opacity.

        Reference layers (DAPI / mask / fusion) are NOT marker remap channels;
        they never enter channel_remap_config["channels"]. Controls are disabled
        until the host supplies the corresponding layer.
        """
        bar = QtWidgets.QHBoxLayout()
        bar.addWidget(QtWidgets.QLabel("Reference:"))
        self._ref_chk = {}
        self._ref_op = {}
        for key, label in (("dapi", "DAPI"), ("mask", "Mask"), ("fusion", "Fusion")):
            chk = QtWidgets.QCheckBox(label)
            chk.setEnabled(False)
            chk.toggled.connect(
                lambda v, k=key: self._canvas.set_layer_visibility(**{k: v}))
            bar.addWidget(chk)
            self._ref_chk[key] = chk

            op = QtWidgets.QSlider(Qt.Horizontal)
            op.setRange(0, 100)
            op.setValue(int(self._canvas._opacity[key] * 100))
            op.setFixedWidth(60)
            op.setEnabled(False)
            op.valueChanged.connect(
                lambda v, k=key: self._canvas.set_layer_opacity(**{k: v / 100.0}))
            bar.addWidget(op)
            self._ref_op[key] = op
        bar.addStretch()
        return bar

    def _build_bottom_bar(self):
        bar = QtWidgets.QHBoxLayout()
        # Host-refresh button. Default label/tooltip name Step3; a non-Step3 host
        # (e.g. Step1.5) overrides them via configure_host_actions so the widget
        # text never lies about where its data comes from.
        btn_step3 = QtWidgets.QPushButton("Load current Step3 ROI")
        btn_step3.setToolTip(
            "Pull the channels currently loaded in Step3's QC viewer "
            "(current ROI/patch) into this workbench.")
        btn_step3.setStyleSheet(
            "QPushButton{background:#2c3e50;color:#cde;border-radius:3px;padding:4px;}"
            "QPushButton:hover{background:#34495e;}")
        btn_step3.clicked.connect(self.refresh_requested.emit)
        self._btn_host_refresh = btn_step3
        bar.addWidget(btn_step3)

        btn_demo = QtWidgets.QPushButton("Load demo patch")
        btn_demo.clicked.connect(self._load_demo)
        self._btn_demo = btn_demo
        bar.addWidget(btn_demo)

        btn_file = QtWidgets.QPushButton("Load preview image…")
        btn_file.clicked.connect(self._load_from_file)
        self._btn_file = btn_file
        bar.addWidget(btn_file)

        self._info_lbl = QtWidgets.QLabel("No preview loaded")
        self._info_lbl.setStyleSheet("font-size:10px;")
        bar.addWidget(self._info_lbl, stretch=1)

        btn_validate = QtWidgets.QPushButton("Validate config")
        btn_validate.clicked.connect(self._on_validate)
        self._btn_validate = btn_validate
        bar.addWidget(btn_validate)

        btn_save = QtWidgets.QPushButton("Save remap config…")
        btn_save.setStyleSheet(
            "QPushButton{background:#255;color:white;border-radius:3px;padding:4px;}"
            "QPushButton:hover{background:#377;}"
        )
        btn_save.clicked.connect(self._on_save_config)
        self._btn_save_internal = btn_save
        bar.addWidget(btn_save)
        return bar

    def set_center_top_bar(self, widget):
        """Insert a host widget at the TOP of the center (image) column, above the
        viewer. Lets Step0 put its 'Preview Patch: …' row over the image instead of
        above the whole workbench, so the left Channels column rises to the top."""
        lay = getattr(self, "_center_layout", None)
        if lay is not None and widget is not None:
            lay.insertWidget(0, widget)

    def fit_view(self):
        """Public: reset zoom/pan to fit the patch (host can drive it from its own
        toolbar when the internal Fit-view button is hidden)."""
        self._on_fit_view()

    def validate_config(self):
        """Public: validate the current remap config (host-driven Validate button)."""
        self._on_validate()

    def configure_host_actions(self, refresh_label=None, refresh_tooltip=None,
                               show_internal_save=None, show_load_buttons=None,
                               show_fit_button=None, show_bottom_bar=None):
        """Adapt the generic bottom-bar actions to the hosting page.

        The workbench is shared between Step3 (review/QC) and Step1.5
        (pre-segmentation conditioning). The default button text names Step3;
        a different host calls this so no label references the wrong stage and
        so a host with its own save path can hide the generic internal save.

        Parameters
        ----------
        refresh_label, refresh_tooltip : str, optional
            Override the host-refresh button text / tooltip.
        show_internal_save : bool, optional
            When False, hide the generic "Save remap config…" button (the host
            provides its own official save path).
        show_load_buttons : bool, optional
            When False, hide the manual data-load buttons (host-refresh, demo,
            file). Step0 auto-syncs its current patch (+ lazy-load) so these are
            redundant there; Step3 / Step1.5 keep them.
        """
        if refresh_label is not None and hasattr(self, "_btn_host_refresh"):
            self._btn_host_refresh.setText(str(refresh_label))
        if refresh_tooltip is not None and hasattr(self, "_btn_host_refresh"):
            self._btn_host_refresh.setToolTip(str(refresh_tooltip))
        if show_internal_save is not None and hasattr(self, "_btn_save_internal"):
            self._btn_save_internal.setVisible(bool(show_internal_save))
        if show_load_buttons is not None:
            for attr in ("_btn_host_refresh", "_btn_demo", "_btn_file"):
                btn = getattr(self, attr, None)
                if btn is not None:
                    btn.setVisible(bool(show_load_buttons))
        if show_fit_button is not None and hasattr(self, "_btn_fit"):
            # Host moved Fit-view to its own toolbar -> hide the in-canvas button.
            self._btn_fit.setVisible(bool(show_fit_button))
        if show_bottom_bar is not None and hasattr(self, "_bottom_bar"):
            # Host relocated Validate + provides its own Save -> drop the whole
            # bottom bar so the Channels/Intensity/preview panes expand downward.
            self._bottom_bar.setVisible(bool(show_bottom_bar))

    # ── public API (host feeds data here) ─────────────────────────────
    def set_pixel_provider(self, fn):
        """Register a lazy pixel provider. fn(name) -> 2D array (or None).

        Used by hosts that pre-load only the active channel on patch switch and
        rely on the workbench to fetch the rest on-demand when the user selects
        them. The provider must read the host's CURRENT patch/ROI.
        """
        self._pixel_provider = fn

    def set_display_seed_provider(self, fn):
        """Register the host's rule for a channel's INITIAL Min/Max.

        ``fn(name, array) -> (lo, hi) or None``. Without it a channel's
        window opens at the plain min/max of whatever pixels arrived, which
        is the right answer only when those pixels are the whole picture.
        Step0 serves the workbench a whole-slide low-resolution read and
        seeds from its tissue percentiles, and the page keeps the same
        numbers as its own display mapping -- so the two would disagree on
        every first open unless the workbench asks the host here.

        Never consulted for a channel the user has adjusted; a provider
        that returns None falls back to the data min/max.
        """
        self._seed_provider = fn

    def _seed_range(self, name, arr):
        """`(min, max)` a freshly loaded channel's window opens at."""
        if self._seed_provider is not None and arr is not None:
            try:
                seed = self._seed_provider(name, arr)
            except Exception as exc:                # noqa: BLE001
                print(f"[ChannelWorkbench] seed provider failed for "
                      f"{name}: {exc}")
                seed = None
            if seed is not None:
                lo, hi = (float(v) for v in seed)
                return lo, max(hi, lo + 1.0)
        finite = arr[np.isfinite(arr)] if (arr is not None and arr.size) else None
        if finite is not None and finite.size:
            lo = float(finite.min())
            return lo, float(max(finite.max(), lo + 1.0))
        return None

    def channel_params_seeded(self, name):
        """True when `name`'s params describe REAL data.

        A lazy channel that has never been loaded holds the provisional
        0..1 placeholder `set_channel_images` wrote for it; reading that
        back as a display window saturates every pixel of an 8/16-bit
        channel. Hosts that treat these params as their single display
        mapping must gate on this.
        """
        return name in self._seeded

    def note_params_seeded(self, name):
        """Record that `name`'s params were seeded by the HOST (e.g. Step0's
        whole-slide display seed written straight into `_params`), so this
        widget neither re-seeds over them nor reports them as provisional."""
        if name in self._params:
            self._seeded.add(name)

    def active_channel(self):
        """The currently active channel name, or None."""
        return self._active

    def set_active_channel(self, name):
        """Public: make `name` the inspected channel.

        For hosts that own a second channel list (Step0's Background
        Correction tab) and want this workbench's inspector to follow their
        selection. Returns True when the active channel actually moved.
        """
        if not name or name not in self._params or name == self._active:
            return False
        # `set_active` moves the list's current item, which EMITS
        # active_changed -> _on_active_changed. Calling it again here ran the
        # whole activation twice per switch (two composites, two histogram
        # rebuilds, two _load_params_into_controls -- 943 ms of the 1.48 s a
        # channel switch cost on a real slide). Only drive it by hand when
        # the list did not (a name it does not carry, signals blocked).
        self._layer_list.set_active(name)      # keeps the row highlight in sync
        if self._active != name:
            self._on_active_changed(name)
        return True

    def detach_inspector(self):
        """Hand the inspector ("Intensity" / "Active Channel") panel to the
        caller, which becomes responsible for parenting it.

        The workbench keeps DRIVING the panel exactly as before -- the same
        widget objects, the same signal connections -- it just no longer
        shows it, and its own layout closes over the gap (the splitter is
        left with one child, which then fills the space). Idempotent; other
        hosts that never call this are unaffected.
        """
        box = getattr(self, "_inspector", None)
        if box is None or self._inspector_detached:
            return box
        self._inspector_detached = True
        box.setParent(None)
        return box

    def reattach_inspector(self):
        """Undo `detach_inspector`: put the panel back where it was built and
        pay back any preview deferred while it was away. Idempotent."""
        box = getattr(self, "_inspector", None)
        owner = getattr(self, "_inspector_owner", None)
        if box is None or owner is None or not self._inspector_detached:
            return box
        self._inspector_detached = False
        owner.addWidget(box)
        box.show()
        self.flush_pending_preview()
        return box

    def inspector_is_detached(self):
        """True once `detach_inspector` handed the panel to a host."""
        return bool(self._inspector_detached)

    def visible_channels(self):
        """List of channel names currently checked/visible (list order)."""
        return [n for n in self._names if self._visible.get(n)]

    def set_channel_images(self, channel_images, colors=None, context=None,
                           source="manual", source_policy=None,
                           channel_metadata=None, active=None, visible=None,
                           preserve_params=False):
        """Load a set of named channel preview patches.

        Parameters
        ----------
        channel_images : dict[str, np.ndarray]
            channel name -> 2D preview patch (raw or display intensities). The
            host (e.g. Step3) owns ROI/patch loading; this widget only
            visualizes and edits remap parameters. Pass only the current
            ROI/patch arrays — never a full WSI.
        colors : dict[str, str], optional
            channel name -> hex swatch color.
        context : dict, optional
            free-form provenance (e.g. roi name, patch shape, source paths);
            surfaced in the status label.
        source : str
            "step3" | "demo" | "file" | "manual" — drives the status label.
        source_policy : dict, optional
            Intensity-space provenance recorded into saved configs
            (source / intensity_space / normalization / scope / preview_only).
            The arrays passed here ARE the intensity space the saved Min/Max
            live in — do not pre-normalize them differently from what this
            policy declares.
        channel_metadata : dict[str, dict], optional
            per-channel source metadata (e.g. source, intensity_space,
            normalization) merged into the saved per-channel params.
        preserve_params : bool
            The reload serves the SAME pixels as the previous call (Step0
            re-feeds the workbench from the whole slide, which does not
            change while the dataset does not). Every already-seeded
            channel then keeps its Min/Max/Gamma/auto verbatim instead of
            being re-seeded; only missing or never-seeded channels are
            seeded here. Hosts whose reload really is new pixels (a patch
            switch in Step1.5 / Step3) leave this False and keep the
            re-seed. A new dataset (different channel set) always reseeds.

        Empty / all-invalid input is handled gracefully (no crash): the
        workbench clears and shows a friendly "no data" message.
        """
        self._source = source
        self._context = dict(context or {})
        self._source_policy = normalize_source_policy(source_policy)
        self._channel_meta = dict(channel_metadata or {})

        # Normalize + validate. A value of None marks a LAZY channel: its name
        # is kept (so the layer list + build_config still cover it) but its
        # pixels are fetched on-demand via the pixel provider when first active.
        clean = {}
        skipped = []
        for name, img in (channel_images or {}).items():
            if img is None:
                clean[str(name)] = None      # lazy placeholder
                continue
            arr = self._coerce_2d(img)
            if arr is None:
                skipped.append(str(name))
                continue
            clean[str(name)] = arr

        if not clean:
            # No channels at all: nothing to show.
            self.clear_channel_images()
            if skipped:
                self._status_lbl.setText(
                    "No usable 2D channel images "
                    f"(skipped: {', '.join(skipped)}).")
            return
        if not any(v is not None for v in clean.values()):
            # EVERY CHANNEL LAZY. That is the ordinary state of a freshly
            # loaded slide now: the pixels are read on a worker and delivered
            # later, so refusing to build the list here left the inspector
            # with no channel, no params and no way to be filled when the
            # arrays arrived. The list is built from the names, each channel
            # a placeholder with a provisional window, and `deliver_pixels`
            # fills them.
            self._status_lbl.setText("Loading channel pixels…")

        new_names = list(clean.keys())
        # (#4) First load when there was no image before. Same-name reloads are
        # patch switches: do NOT refit (preserve zoom/pan). A genuine shape change
        # is still refitted by the viewer's _maybe_fit (shape != prev_shape).
        prior_empty = not self._names
        # (#2) A different channel set = a new dataset -> drop the sticky
        # user-adjusted flags. The SAME names (a patch switch) keep them so the
        # user's Min/Max/Gamma persist; only their per-channel params are reused.
        is_new_dataset = set(new_names) != set(self._names)
        old_params = self._params
        # (scroll/colors) A patch switch keeps the SAME channel set. Preserve the
        # user's swatch colors (like _user_adjusted keeps params) and the list
        # scroll offset; a new dataset resets both.
        old_colors = self._colors
        old_seeded = self._seeded
        if is_new_dataset:
            self._user_adjusted = {}

        self._names = new_names
        self._raw = clean
        self._raw_range = {}
        self._params = {}
        self._seeded = set()
        self._colors = {}
        self._visible = {}
        for i, n in enumerate(self._names):
            keep = (not is_new_dataset) and n in old_params and (
                self._user_adjusted.get(n)
                or (preserve_params and n in old_seeded))
            if keep:
                # Either the user adjusted this channel (params are global and
                # survive a patch switch) or the reload serves the same pixels
                # and the channel is already seeded -- re-seeding it would
                # silently move a window the host is using as its display
                # mapping. Keep the numbers verbatim.
                params = dict(old_params[n])
                self._seeded.add(n)
            else:
                params = default_channel_remap_params()
                seed = self._seed_range(n, self._raw[n])
                if seed is not None:
                    params["min"], params["max"] = seed
                    self._seeded.add(n)
                else:
                    # Lazy / empty channel: provisional range, re-seeded from real
                    # pixels by _ensure_loaded when the channel is first activated.
                    # NOT a display window -- `channel_params_seeded` says so.
                    params["min"], params["max"] = 0.0, 1.0
            self._params[n] = normalize_channel_remap_params(params)
            if (not is_new_dataset) and n in old_colors:
                # (colors) Patch switch: keep the user's swatch color (host DAPI
                # blue or a color-picker override), not the palette default.
                self._colors[n] = old_colors[n]
            else:
                self._colors[n] = (colors or {}).get(n, _PALETTE[i % len(_PALETTE)])
            # Default visibility: if the host gave an explicit `visible` set, only
            # those are shown (Step0 overlay loads with just DAPI checked);
            # otherwise every channel is visible (single-channel hosts).
            self._visible[n] = (n in set(visible)) if visible is not None else True

        # (scroll) On a patch switch the channel set is unchanged; preserve the
        # list scroll offset across the rebuild (set_channels clears + resets to
        # row 0). A new dataset starts at the top.
        scroll_pos = self._layer_list.scroll_value() if not is_new_dataset else 0
        # Build the list with signals blocked: set_channels auto-selects row 0,
        # which would otherwise fire active_changed for the WRONG channel and (in
        # multichannel mode) auto-check it. We pick the real active explicitly.
        self._layer_list.blockSignals(True)
        self._refresh_layer_list()
        self._set_controls_enabled(True)
        self._active = None
        # (#4) Fit-to-view only on the FIRST load. Patch switches keep the user's
        # zoom/pan; a different patch SHAPE is still refitted by the viewer's
        # _maybe_fit (shape != prev_shape), so we needn't request it here.
        if prior_empty:
            self._canvas.request_fit()
        # Activate the requested channel (the one whose pixels were pre-loaded);
        # fall back to a channel that actually has pixels, else the first name.
        if active not in self._names:
            active = next((n for n in self._names if self._raw[n] is not None),
                          self._names[0])
        self._layer_list.set_active(active)
        # (scroll) Restore AFTER set_active (setCurrentItem auto-scrolls the
        # active row into view, which would otherwise clobber the saved offset).
        if not is_new_dataset:
            self._layer_list.set_scroll_value(scroll_pos)
        self._layer_list.blockSignals(False)
        self._on_active_changed(active)
        self._sync_all_checkbox()
        self._update_status(skipped=skipped)

    def clear_channel_images(self):
        """Drop all channel data and show the friendly empty state."""
        self._stop_progressive_load()           # no stale loads for dropped names
        self._names = []
        self._raw = {}
        self._raw_range = {}
        self._params = {}
        self._user_adjusted = {}
        self._seeded = set()
        self._colors = {}
        self._visible = {}
        self._active = None
        self._channel_meta = {}
        self._source_policy = default_source_policy()
        self._layer_list_owed = False
        self._histogram_owed = False
        self._layer_list.set_channels([])
        self._canvas.clear()
        self._histogram.set_data(np.zeros((1, 1), np.float32))
        self._active_lbl.setText("(no channel)")
        self._set_controls_enabled(False)
        self._update_status()

    def has_channel_data(self):
        """True if real channel data is currently loaded."""
        return bool(self._names)

    # ── v14.2c viewport-sync accessors (public viewer API only) ──────────────
    @property
    def viewer(self):
        """The hosted HighQualityImageViewer (for viewport_changed / public API)."""
        return self._canvas

    def viewer_viewport_rect(self):
        """Current image-local viewport rect from the viewer, or None."""
        return self._canvas.get_viewport_rect()

    def is_split_view(self):
        """True when the viewer is in raw|remapped split mode (geometry mixed)."""
        return self._canvas.is_split_view()

    def set_reference_layers(self, dapi=None, mask=None, fusion=None,
                             context=None):
        """Set optional viewer reference layers (visualization only).

        Parameters
        ----------
        dapi   : 2D nuclei intensity array, or None.
        mask   : 2D label array (0=bg), or None — rendered as outline overlay.
        fusion : RGB or 2D structural map, or None.
        context : dict, optional — merged into provenance context.

        These are NOT marker remap channels: they are never written to
        channel_remap_config["channels"]. Any missing layer is fine (no crash).
        Each control is enabled only when its layer is present and is left OFF
        by default so the active marker stays primary.
        """
        if not self._show_reference_bar:
            return                      # host opted out (Step0): no reference UI
        if context:
            self._context.update(context)
        self._canvas.set_reference_layers(dapi=dapi, mask=mask, fusion=fusion)
        self._ref_available = self._canvas.available_reference_layers()
        for key, present in self._ref_available.items():
            chk = self._ref_chk[key]
            op = self._ref_op[key]
            chk.setEnabled(present)
            op.setEnabled(present)
            if not present:
                chk.blockSignals(True)
                chk.setChecked(False)
                chk.blockSignals(False)
        # B1 (Phase 5c.1): DAPI is the primary anatomical reference — show it by
        # default when available so the conditioning viewer has nuclei context.
        # Mask/Fusion stay OFF by default so the active marker stays primary.
        # DAPI remains a reference layer only: it never enters
        # channel_remap_config["channels"] and is not a marker remap channel.
        if self._ref_available.get("dapi"):
            chk = self._ref_chk["dapi"]
            chk.blockSignals(True)
            chk.setChecked(True)
            chk.blockSignals(False)
            self._canvas.set_layer_visibility(dapi=True)
        self._update_status()

    def clear_reference_layers(self):
        """Drop all reference layers and disable their controls."""
        if not self._show_reference_bar:
            return
        self._canvas.clear_reference_layers()
        self._ref_available = {"dapi": False, "mask": False, "fusion": False}
        for key in self._ref_chk:
            self._ref_chk[key].blockSignals(True)
            self._ref_chk[key].setChecked(False)
            self._ref_chk[key].blockSignals(False)
            self._ref_chk[key].setEnabled(False)
            self._ref_op[key].setEnabled(False)
        self._update_status()

    def reference_layer_availability(self):
        """Return {name: bool} of which reference layers are present."""
        return dict(self._ref_available)

    def set_context(self, context):
        """Update provenance/context without changing channel data."""
        self._context = dict(context or {})
        self._update_status()

    @staticmethod
    def _coerce_2d(img):
        """Return a 2D float32 array, or None if the input is not a 2D image."""
        if img is None:
            return None
        arr = np.asarray(img)
        if arr.ndim == 3 and arr.shape[2] == 1:
            arr = arr[:, :, 0]
        if arr.ndim != 2 or arr.size == 0:
            return None
        return arr.astype(np.float32, copy=False)

    def _update_status(self, skipped=None):
        if not self._names:
            self._status_lbl.setText(
                "No Step3 channel data available yet. Load/select an ROI in "
                "Step3 first (or use 'Load demo patch').")
            self._info_lbl.setText("No preview loaded")
            return
        _shape_src = next((self._raw[n] for n in self._names
                           if self._raw.get(n) is not None), None)
        shape = _shape_src.shape if _shape_src is not None else (0, 0)
        labels = {
            "step3": "Step3 current ROI",
            "demo": "demo data",
            "file": "manually loaded image",
            "manual": "manual",
        }
        src = labels.get(self._source, self._source)
        ctx = ""
        roi = self._context.get("roi")
        if roi:
            ctx = f"  ROI: {roi}"
        extra = f"  (skipped {len(skipped)})" if skipped else ""

        policy = self._source_policy or {}
        ispace = policy.get("intensity_space", "unknown")
        scope = policy.get("scope", "unknown")
        preview = bool(policy.get("preview_only", True))
        matches = bool(policy.get("calibration_source_matches_step2", False))
        mode = policy.get("source_alignment_mode", "unknown")
        if mode == "per_channel_native":
            intensity_note = "Markers: per-channel native mix"
        elif mode == "partial_or_preview_fallback":
            intensity_note = "Markers: preview fallback present"
        elif ispace == "unknown":
            intensity_note = "Markers: scale unknown"
        else:
            intensity_note = f"Markers: {ispace}"
        match_note = f"Step2 match: {'yes' if matches else 'no'}"
        warn = ("  ⚠ PREVIEW-ONLY (not Step2-ready)" if preview else "")
        if not matches:
            warn += " fallback"

        def _tick(name):
            return "✓" if self._ref_available.get(name) else "—"
        ref_note = ""
        if self._show_reference_bar:
            ref_note = (f"   Reference layers: DAPI {_tick('dapi')} · "
                        f"Mask {_tick('mask')} · Fusion {_tick('fusion')}")

        self._status_lbl.setText(
            f"Source: {src}{ctx}   Scope: {scope}   {intensity_note}   "
            f"{match_note}   Channels: {len(self._names)}   "
            f"Patch shape: {shape[0]} × {shape[1]}{ref_note}{extra}{warn}")
        self._status_lbl.setStyleSheet(
            "color:%s; font-size:10px; padding:1px 2px;"
            % ("#f0b020" if (preview or not matches or ispace == "unknown")
               else "#9fd"))
        self._info_lbl.setText(
            f"{len(self._names)} channels — {shape[0]}×{shape[1]}")

    def build_config(self, params=None):
        """Build (and normalize) the current segmentation_preprocess_config.

        Records intensity-space provenance (source_policy) and, per channel,
        the source metadata and the observed value range so saved Min/Max are
        never ambiguous about their intensity space.

        `params` ({channel: remap dict}) replaces the editor's own params for
        the channels it names: a host that keeps its params elsewhere exports
        THOSE, whatever the editor happens to be showing.
        """
        cfg = default_channel_remap_config()
        cfg["auto_saturation"] = self._auto_saturation
        cfg["source_policy"] = normalize_source_policy(self._source_policy)
        override = params or {}
        for n in self._names:
            entry = dict(override[n] if n in override else self._params[n])
            meta = dict(self._channel_meta.get(n, {}))
            arr = self._raw.get(n)
            if arr is not None and arr.size:
                finite = arr[np.isfinite(arr)]
                if finite.size:
                    meta.setdefault("value_min_observed", float(finite.min()))
                    meta.setdefault("value_max_observed", float(finite.max()))
            # Fall back to the top-level policy's intensity space if the host
            # gave no per-channel detail, so each channel is self-describing.
            meta.setdefault("intensity_space", self._source_policy.get(
                "intensity_space", "unknown"))
            meta.setdefault("source", self._source_policy.get("source", "unknown"))
            entry.update(meta)
            cfg["channels"][n] = entry
        return cfg

    # ── layer list / active channel ───────────────────────────────────
    def _refresh_layer_list(self):
        if self._step0_intensity_panel and not self.isVisible():
            self._layer_list_owed = True        # built on the next showEvent
            return
        self._layer_list_owed = False
        rows = []
        for n in self._names:
            rows.append({
                "name": n,
                "color": self._colors[n],
                "visible": self._visible[n],
                "mini_value": float(self._params[n].get("weight", 1.0)),
                "mini_label": "w",
            })
        self._layer_list.set_channels(rows)
        self._apply_channel_filter()        # keep the search filter across rebuilds

    def invalidate_channel_pixels(self, name):
        """v15: a pipeline stage upstream of this view changed (e.g. a live
        background-correction preview landed) — drop this channel's cached
        pixels and, if it is on screen, re-pull from the provider now."""
        if name not in self._names:
            return
        self._raw[name] = None
        self._raw_range.pop(name, None)
        # The pixels themselves changed (a correction landed), so the window
        # seeded from the old ones is stale: allow one re-seed from the new
        # pixels. (A user-adjusted channel still keeps its numbers.)
        self._seeded.discard(name)
        if name == self._active or self._visible.get(name):
            self._ensure_loaded(name)
            if name == self._active:
                self._load_params_into_controls(name)
            self._refresh_preview()

    def deliver_pixels(self, name, array):
        """A channel's pixels arrived from the host, off the GUI thread.

        The other half of an asynchronous provider: `_ensure_loaded` asks and
        may get nothing back, because a whole-slide read of a channel nobody
        has looked at yet belongs on a worker -- reading it here froze the
        GUI for as long as the decode took, and a read that was slow or
        failed left the inspector on the previous channel's histogram with no
        way forward.

        Installs the array, seeds this channel's window if it has none, and
        -- only when it is the channel on screen -- refills the controls and
        the histogram. Late pixels for a channel the user has moved off are
        filed and drawn nowhere.
        """
        if not name or name not in self._params or array is None:
            return False
        arr = self._coerce_2d(array)
        if arr is None:
            return False
        if self._raw.get(name) is not None:
            return False
        self._install_loaded(name, arr)
        if name == self._active:
            self._load_params_into_controls(name)
            self._refresh_preview()
        return True

    def _ensure_loaded(self, name):
        """Ask the provider for a channel's pixels, if they are not loaded.

        The provider may answer NOTHING and start a background read instead;
        the pixels then arrive through `deliver_pixels`. Until they do, this
        channel simply has no array -- the histogram is empty and the
        inspector says so -- which is the honest state and not the previous
        channel's picture.
        """
        if self._raw.get(name) is not None:
            return                              # cache hit for this patch
        if self._pixel_provider is None:
            return
        try:
            arr = self._coerce_2d(self._pixel_provider(name))
        except Exception as exc:                # provider failure is non-fatal
            print(f"[ChannelWorkbench] lazy load failed for {name}: {exc}")
            arr = None
        if arr is None:
            return
        self._install_loaded(name, arr)

    def _install_loaded(self, name, arr):
        """File `arr` as `name`'s pixels and seed its window if it has none.

        The one place a lazily fetched array lands, whether it came back from
        the provider immediately or from the host later.
        """
        self._raw[name] = arr
        self._raw_range.pop(name, None)
        try:
            self._seed_installed(name, arr)
        finally:
            self.pixels_installed.emit(name)

    def _seed_installed(self, name, arr):
        if self._user_adjusted.get(name):
            self._seeded.add(name)
            return                              # (#2) keep user params; no re-seed
        if name in self._seeded:
            return          # already a real window (host seed / earlier load)
        params = dict(self._params.get(name, default_channel_remap_params()))
        seed = self._seed_range(name, arr)
        if seed is not None:
            params["min"], params["max"] = seed
            self._seeded.add(name)
        self._params[name] = normalize_channel_remap_params(params)

    def _on_active_changed(self, name):
        if name not in self._params:
            return
        if self._step0_intensity_panel:
            self._active = name
        self._ensure_loaded(name)               # lazy fetch if stale/None
        self._active = name
        # QuPath interaction: selecting a row also makes it visible (checked).
        if self._multichannel_overlay and not self._visible.get(name, False):
            self._visible[name] = True
            self._layer_list.set_row_checked(name, True)
            self._sync_all_checkbox()
        self._load_params_into_controls(name)
        self._refresh_preview()

    def _on_visibility_changed(self, name, visible):
        self._visible[name] = bool(visible)
        if not self._multichannel_overlay:
            return                              # single-channel hosts: display-only
        if visible:
            # Checking a channel makes it the active (inspected) channel.
            self._ensure_loaded(name)
            self._active = name
            self._layer_list.set_active(name)
            self._load_params_into_controls(name)
        elif self._active == name:
            # Unchecking the active channel: hand active to the next still-visible
            # channel in list order, or None if nothing remains checked.
            nxt = next((n for n in self._names if self._visible.get(n)), None)
            self._active = nxt
            if nxt is not None:
                self._layer_list.set_active(nxt)
                self._load_params_into_controls(nxt)
        self._sync_all_checkbox()
        self._refresh_preview()

    def _on_all_toggled(self, checked):
        """All checkbox clicked: show or hide every channel at once, recomposite
        once. From a partial state a click checks all (Qt tristate behavior)."""
        vis = bool(checked)
        for n in self._names:
            self._visible[n] = vis
        self._layer_list.set_all_visible(vis)   # batch, no per-row signals
        if vis:
            # keep the current inspector target; pick one if there was none
            if self._active is None and self._names:
                self._active = self._names[0]
                self._ensure_loaded(self._active)
                self._load_params_into_controls(self._active)
        else:
            self._active = None                 # unchecking All clears the overlay
        self._sync_all_checkbox()
        self._refresh_preview()

    def _sync_all_checkbox(self):
        """Reflect the per-row visibility in the All checkbox: all -> Checked,
        none -> Unchecked, mixed -> PartiallyChecked. Programmatic only."""
        if not getattr(self, "_chk_all", None):
            return
        states = [bool(self._visible.get(n)) for n in self._names]
        if states and all(states):
            state = Qt.Checked
        elif any(states):
            state = Qt.PartiallyChecked
        else:
            state = Qt.Unchecked
        self._chk_all.blockSignals(True)
        self._chk_all.setCheckState(state)
        self._chk_all.blockSignals(False)

    # ── channel search filter (display-only) ──────────────────────────
    def _on_channel_filter(self, text):
        """Filter which channel ROWS are shown by name substring. Display-only:
        the model + the overlay (visible channels) are untouched."""
        self._layer_list.filter_rows(text)

    def _apply_channel_filter(self):
        """Re-apply the active search filter (e.g. after the list is rebuilt on a
        patch switch) so the filter persists across patch switches."""
        search = getattr(self, "_search", None)
        if search is not None:
            self._layer_list.filter_rows(search.text())

    def set_channel_color(self, name, color):
        """Set a channel's display colour from OUTSIDE (the host's own list).

        Silent by design: it does not re-emit `channel_color_changed`, so a
        host mirroring the colour back cannot start a ping-pong.
        """
        if name not in self._colors:
            return
        hexc = QColor(color).name()
        if self._colors[name] == hexc:
            return
        self._colors[name] = hexc
        self._layer_list.set_channel_color(name, hexc)
        if name == self._active:
            self._histogram.set_color(hexc)
        self._refresh_preview()

    def _on_color_clicked(self, name):
        if name not in self._colors:
            return
        chosen = QtWidgets.QColorDialog.getColor(
            QColor(self._colors[name]), self, f"Color for {name}")
        if not chosen.isValid():
            return                              # user cancelled
        hexc = chosen.name()
        self.set_channel_color(name, hexc)
        self.channel_color_changed.emit(name, hexc)

    def _channel_data_range(self, name, arr):
        """(lo, hi) of the samples the histogram is drawn from, computed once
        per load (`channel_histogram_panel.data_range`)."""
        cached = self._raw_range.get(name)
        if cached is not None:
            return cached
        rng = data_range(arr, ChannelHistogramPanel._MAX_HISTOGRAM_SAMPLES)
        if name is not None:
            self._raw_range[name] = rng
        return rng

    def _load_params_into_controls(self, name, rebuild_histogram=True):
        """Push `name`'s params into the inspector widgets.

        `rebuild_histogram=False` is for a caller that changed the NUMBERS
        but not the pixels (Step0 writing its slide-wide seed on top of the
        patch seed): the density curve is already the right one, so only the
        window lines move and the whole-patch rescan is skipped.
        """
        self._loading = True
        try:
            p = self._params[name]
            note = (self._channel_meta.get(name) or {}).get("source_note")
            self._active_lbl.setText(f"{name}  ·  {note}" if note else name)
            self._sp_min.setValue(float(p["min"]))
            self._sp_max.setValue(float(p["max"]))
            self._sl_bright.setValue(int(round(p["brightness"] * 100)))
            self._sl_contrast.setValue(int(round(p["contrast"] * 100)))
            self._sl_gamma.setValue(int(round(p["gamma"] * 100)))
            if hasattr(self, "_sp_gamma"):
                self._sp_gamma.setValue(float(p["gamma"]))
            if hasattr(self, "_chk_enabled"):
                self._chk_enabled.setChecked(bool(p["enabled"]))
            self._lbl_bright.setText(f"{p['brightness']:.2f}")
            self._lbl_contrast.setText(f"{p['contrast']:.2f}")
            self._lbl_gamma.setText(f"{p['gamma']:.2f}")
            hist_src = self._raw.get(name)
            if hist_src is None:
                hist_src = np.zeros((1, 1), np.float32)
            if rebuild_histogram and self._inspector_offscreen():
                self._histogram_owed = True     # drawn when the inspector shows
            elif rebuild_histogram:
                self._histogram_owed = False
                self._histogram.set_data(hist_src, p["min"], p["max"],
                                         color=self._colors.get(name))
            else:
                self._histogram.set_window(p["min"], p["max"])
            # step0 Min/Max sliders: positions on the histogram's extent.
            if hasattr(self, "_sl_min"):
                self._sync_minmax_sliders()
        finally:
            self._loading = False

    # ── parameter editing ─────────────────────────────────────────────
    def _collect_params_from_controls(self):
        if self._active is None:
            return
        p = self._params[self._active]
        p["min"] = float(self._sp_min.value())
        p["max"] = float(self._sp_max.value())
        p["brightness"] = self._sl_bright.value() / 100.0
        p["contrast"] = self._sl_contrast.value() / 100.0
        p["gamma"] = self._sl_gamma.value() / 100.0
        # (#2) Any control edit marks this channel user-adjusted -> its params
        # now stick across patch switches (also covers Auto, which calls here).
        self._user_adjusted[self._active] = True
        self._seeded.add(self._active)
        if hasattr(self, "_chk_enabled"):
            p["enabled"] = self._chk_enabled.isChecked()
        # else: no fusion-enable surface (Step0) -> keep params' default
        # enabled=True; Step1 decides fusion participation downstream.
        rev = perf_trace.REVISIONS.bump("workbench_params")
        perf_trace.mark("intensity.in", channel=self._active, rev=rev)
        with perf_trace.span("intensity.fanout", channel=self._active, rev=rev):
            self.params_changed.emit(self._active)

    def _on_minmax_changed(self, _v=None):
        if self._loading or self._active is None:
            return
        # The WHOLE handler, entry to return: this is what one slider step
        # costs the GUI thread, and the parts inside it (`intensity.fanout`,
        # the histogram, this widget's own remap) are the breakdown.
        with perf_trace.span("intensity.handler", control="minmax",
                             channel=self._active):
            self._params[self._active]["auto"] = False  # manual override
            self._collect_params_from_controls()
            with perf_trace.span("intensity.histogram", channel=self._active):
                self._histogram.set_window(self._sp_min.value(),
                                           self._sp_max.value())
                self._sync_minmax_sliders()
            self._refresh_preview()

    def _on_slider_changed(self, _v=None):
        if self._loading or self._active is None:
            return
        with perf_trace.span("intensity.handler", control="slider",
                             channel=self._active):
            self._on_slider_changed_inner()

    def _on_slider_changed_inner(self):
        self._lbl_bright.setText(f"{self._sl_bright.value() / 100.0:.2f}")
        self._lbl_contrast.setText(f"{self._sl_contrast.value() / 100.0:.2f}")
        self._lbl_gamma.setText(f"{self._sl_gamma.value() / 100.0:.2f}")
        if hasattr(self, "_sp_gamma"):          # mirror gamma slider -> spinbox
            prev = self._loading
            self._loading = True
            try:
                self._sp_gamma.setValue(self._sl_gamma.value() / 100.0)
            finally:
                self._loading = prev
        self._collect_params_from_controls()
        self._refresh_preview()

    def _on_gamma_spin(self, v):
        """Editable Gamma spinbox -> slider (which drives collect + preview)."""
        if self._loading or self._active is None:
            return
        with perf_trace.span("intensity.handler", control="gamma_spin",
                             channel=self._active):
            self._on_gamma_spin_inner(v)

    def _on_gamma_spin_inner(self, v):
        self._loading = True
        try:
            self._sl_gamma.setValue(int(round(float(v) * 100)))
            self._lbl_gamma.setText(f"{float(v):.2f}")
        finally:
            self._loading = False
        self._collect_params_from_controls()
        self._refresh_preview()

    def _on_enabled_changed(self, _v=None):
        if self._loading or self._active is None:
            return
        self._collect_params_from_controls()

    def _on_histogram_window(self, lo, hi):
        if self._loading or self._active is None:
            return
        self._loading = True
        try:
            self._sp_min.setValue(lo)
            self._sp_max.setValue(hi)
        finally:
            self._loading = False
        self._params[self._active]["auto"] = False
        self._collect_params_from_controls()
        self._sync_minmax_sliders()
        self._refresh_preview()

    def _on_auto(self):
        if self._active is None:
            return
        lo, hi = compute_qupath_auto_minmax(
            self._raw[self._active], saturation=self._auto_saturation,
            exclude_zero=False)
        lo = max(0.0, float(lo))   # Min is never negative (matches the widget bound)
        if hi <= lo:
            hi = lo + 1.0
        self._loading = True
        try:
            self._sp_min.setValue(lo)
            self._sp_max.setValue(hi)
            self._histogram.set_window(lo, hi)
        finally:
            self._loading = False
        self._params[self._active]["auto"] = True
        self._collect_params_from_controls()
        self._sync_minmax_sliders()
        self._refresh_preview()

    def _on_reset(self):
        if self._active is None:
            return
        arr = self._raw[self._active]
        finite = arr[np.isfinite(arr)] if arr.size else arr
        p = default_channel_remap_params()
        if finite.size:
            p["min"] = float(finite.min())
            p["max"] = float(max(finite.max(), finite.min() + 1.0))
        else:
            p["min"], p["max"] = 0.0, 1.0
        self._params[self._active] = normalize_channel_remap_params(p)
        self._user_adjusted[self._active] = True   # (#2) reset is a deliberate edit
        self._seeded.add(self._active)
        self._load_params_into_controls(self._active)
        self._layer_list.update_mini(self._active, p["weight"], "w")
        # RESET IS AN EDIT, and an edit is PUBLISHED. This used to stop at
        # `_refresh_preview()`, which redraws this widget and nothing else:
        # the new window never reached `ChannelDisplayState`, so the main
        # viewer and the Tissue Preview went on drawing the old one and the
        # button looked dead. Auto worked precisely because it ends here.
        #
        # The SAME exit as Auto and as a slider drag -- one publishing path,
        # so a Reset cannot fan out differently from any other edit. The
        # controls were just loaded with the reset values, so what is
        # collected and emitted IS the reset window.
        self._collect_params_from_controls()
        self._sync_minmax_sliders()
        self._refresh_preview()

    def fit_view(self):
        """Public: fit the viewer to the current image (request a fit + repaint).
        Used by the explicit Fit button and by hosts that manage per-patch
        viewport state (Step0)."""
        self._canvas.request_fit()
        self._refresh_preview()

    def _on_fit_view(self):
        """Explicit user-triggered fit-to-view."""
        self.fit_view()

    # ── preview ───────────────────────────────────────────────────────
    def _composite_loaded_now(self):
        """Blend the VISIBLE channels that are ALREADY loaded and show them.

        Does NO IO: channels whose pixels are not yet loaded (_raw[n] is None)
        are skipped here and filled in progressively by _on_progressive_tick.
        """
        channels, colors = {}, {}
        for n in self._names:
            if not self._visible.get(n):
                continue
            arr = self._raw.get(n)
            if arr is None:
                continue                        # unloaded -> progressive timer
            channels[n] = arr
            colors[n] = _hex_to_rgb01(self._colors.get(n, "#ffffff"))
        rgb = compose_multichannel_overlay(channels, colors, self._params)
        self._canvas.set_composite(rgb)         # None -> viewer clears (black)

    def _pending_progressive_channels(self):
        """Visible channels still needing a lazy read (only if a provider exists)."""
        if self._pixel_provider is None:
            return []
        return [n for n in self._names
                if self._visible.get(n) and self._raw.get(n) is None]

    def _stop_progressive_load(self):
        if self._progressive_timer is not None:
            self._progressive_timer.stop()
            self._progressive_timer = None

    def _schedule_progressive_load(self):
        """(Re)start the one-channel-per-tick loader if visible channels remain
        unloaded. Stops any stale timer first (guards concurrent recomposites)."""
        self._stop_progressive_load()
        if not self._pending_progressive_channels():
            return
        timer = QTimer(self)
        timer.setInterval(40)                   # ~one read_region per tick
        timer.timeout.connect(self._on_progressive_tick)
        self._progressive_timer = timer
        timer.start()

    def _on_progressive_tick(self):
        # Block A9-O1: a canvas that went off screen stops loading for it
        if self._preview_is_offscreen():
            self._stop_progressive_load()
            self._preview_dirty = True
            return
        # Recheck visibility every tick: a channel unchecked since scheduling is
        # skipped (stale-load guard).
        pending = self._pending_progressive_channels()
        if not pending:
            self._stop_progressive_load()
            return
        self._ensure_loaded(pending[0])         # exactly one read this tick
        self._composite_loaded_now()            # show with the newly loaded one
        if not self._pending_progressive_channels():
            self._stop_progressive_load()

    def _recomposite_overlay(self):
        """QuPath-style display: additively blend all VISIBLE channels.

        Shows already-loaded channels immediately (no blocking IO) and, if any
        visible channels are still unloaded, loads them progressively via a
        QTimer (one read per tick) so the overlay builds up without freezing.
        """
        self._composite_loaded_now()
        self._schedule_progressive_load()

    def _preview_is_offscreen(self):
        """True when refreshing the preview would paint nothing anyone sees.

        Only ever true once the inspector has been DETACHED: the controls
        then live in another window (Step0's floating "Intensity") and drive
        that host's own views, while this widget -- canvas included -- sits
        on a tab nobody is looking at. Every parameter edit and every active
        channel change still ran `compose_multichannel_overlay` over the
        whole preview patch for that hidden canvas: 360 ms per slider step
        and 943 ms per channel switch on a real slide, for zero pixels on
        screen. Hosts that never detach are unaffected.

        Block A9-O1 (user ruling 2026-10-07: remove the old multichannel
        preview canvas): Step0's Intensity panel host NEVER shows its canvas
        -- the page keeps it hidden -- so it is off screen whenever it is not
        visible, detached inspector or not. Before the Intensity window was
        first opened the old rule still composed it on every Step1 tick and
        Intensity change (215-314 ms on the GUI thread, A9 baseline).
        """
        if self._step0_intensity_panel and not self.isVisible():
            return True
        return self._inspector_detached and not self.isVisible()

    def showEvent(self, event):
        """Pay back a preview deferred while this widget was off screen, so
        returning to the Channel Remap tab shows the CURRENT parameters."""
        super().showEvent(event)
        self._pay_owed_layer_list()
        self.flush_pending_preview()

    def _inspector_offscreen(self):
        """Block A9-O3-6 (P1'): Step0's inspector is not on screen -- not yet
        detached into the Intensity window, or that window is closed."""
        box = self._inspector
        return bool(self._step0_intensity_panel and box is not None
                    and not box.isVisible())

    def _pay_owed_layer_list(self):
        """Build the channel list skipped while off screen, on the current
        model: rows, active row and the All checkbox."""
        if not self._layer_list_owed or not self._names:
            return
        self._layer_list.blockSignals(True)
        try:
            self._refresh_layer_list()
            if self._active in self._params:
                self._layer_list.set_active(self._active)
        finally:
            self._layer_list.blockSignals(False)
        self._sync_all_checkbox()

    def eventFilter(self, watched, event):  # noqa: N802
        if watched is self._inspector and event.type() == QEvent.Show:
            if self._step0_intensity_panel:
                self.inspector_shown.emit()
            if self._histogram_owed and self._active in self._params:
                self._load_params_into_controls(self._active)
        return super().eventFilter(watched, event)

    def flush_pending_preview(self):
        """Recomposite once if refreshes were skipped while off screen."""
        if not self._preview_dirty:
            return
        self._preview_dirty = False
        self._refresh_preview()

    def _refresh_preview(self):
        if self._preview_is_offscreen():
            self._preview_dirty = True          # replayed by showEvent
            return
        if self._multichannel_overlay:
            with perf_trace.span("intensity.overlay_recomposite"):
                self._recomposite_overlay()
            return
        if self._active is None or self._raw.get(self._active) is None:
            self._canvas.clear()
            return
        raw = self._raw[self._active]
        with perf_trace.span("intensity.remap", channel=self._active,
                             shape="x".join(str(v) for v in
                                            getattr(raw, "shape", ()))):
            remapped = apply_channel_remap(raw, self._params[self._active])
        # Fixed default (#5): always show the conditioned (remapped) channel — the
        # tab's purpose. raw is still supplied as the fallback the canvas shows when
        # no remap is active, so the viewer is never blank.
        self._canvas.set_images(
            raw=self._normalize_raw(raw),
            remapped=remapped,
        )

    @staticmethod
    def _normalize_raw(raw):
        """Min-max normalize raw for display only (not a remap)."""
        arr = np.asarray(raw).astype(np.float32)
        finite = arr[np.isfinite(arr)]
        if finite.size == 0:
            return np.zeros_like(arr)
        lo, hi = float(finite.min()), float(finite.max())
        if hi <= lo:
            return np.zeros_like(arr)
        return np.clip((arr - lo) / (hi - lo), 0.0, 1.0)

    # ── bottom bar actions ────────────────────────────────────────────
    def _load_demo(self):
        """Synthetic multi-channel patch so the prototype runs standalone."""
        rng = np.random.default_rng(0)
        h, w = 256, 256
        yy, xx = np.mgrid[0:h, 0:w]
        images = {}
        # DAPI: blobs; CD45: speckle; PanCK: gradient + background
        dapi = np.zeros((h, w), np.float32)
        for cy, cx in rng.integers(20, 236, size=(40, 2)):
            dapi += 6000 * np.exp(-(((yy - cy) ** 2 + (xx - cx) ** 2) / 60.0))
        images["DAPI"] = (dapi + rng.normal(200, 50, (h, w))).astype(np.float32)
        images["CD45"] = (rng.gamma(2.0, 400.0, (h, w))
                          + 300 * (xx > 180)).astype(np.float32)
        images["PanCK"] = (2000 * (xx / w) + rng.normal(500, 120, (h, w))
                           ).astype(np.float32)
        self.set_channel_images(images, source="demo")

    def _load_from_file(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Load preview image",
            "", "Images (*.tif *.tiff *.ome.tif *.ome.tiff *.npy)")
        if not path:
            return
        try:
            images = self._read_image_channels(path)
        except Exception as exc:  # surface, do not crash the page
            QtWidgets.QMessageBox.warning(
                self, "Load failed", f"Could not load preview:\n{exc}")
            return
        if not images:
            QtWidgets.QMessageBox.information(
                self, "No channels", "No channels found in the image.")
            return
        self.set_channel_images(images, context={"path": path}, source="file")

    @staticmethod
    def _read_image_channels(path):
        """Load channels from a TIFF/NPY into a name->2D-array dict (I/O lives
        in the UI layer, never in core/channel_remap.py)."""
        if path.lower().endswith(".npy"):
            arr = np.load(path)
        else:
            import tifffile
            arr = tifffile.imread(path)
        arr = np.asarray(arr)
        if arr.ndim == 2:
            return {"ch0": arr}
        if arr.ndim == 3:
            # assume (C, H, W); pick the smallest axis as channels if ambiguous
            c_axis = int(np.argmin(arr.shape))
            arr = np.moveaxis(arr, c_axis, 0)
            return {f"ch{i}": arr[i] for i in range(arr.shape[0])}
        raise ValueError(f"unsupported image ndim={arr.ndim}")

    def _on_validate(self):
        errors = validate_channel_remap_config(self.build_config())
        if errors:
            QtWidgets.QMessageBox.warning(
                self, "Config invalid", "\n".join(errors))
        else:
            QtWidgets.QMessageBox.information(
                self, "Config valid",
                "Channel remap config is valid (used_for=segmentation_only).")

    def _on_save_config(self):
        if not self._names:
            QtWidgets.QMessageBox.information(
                self, "Nothing to save", "Load a preview and condition channels first.")
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save channel remap config",
            os.path.join(os.getcwd(), "channel_remap_config.json"),
            "JSON (*.json)")
        if not path:
            return
        try:
            save_channel_remap_config(self.build_config(), path)
        except ValueError as exc:
            QtWidgets.QMessageBox.warning(self, "Save failed", str(exc))
            return
        QtWidgets.QMessageBox.information(
            self, "Saved", f"Saved channel remap config:\n{path}")

    # ── helpers ───────────────────────────────────────────────────────
    def _set_controls_enabled(self, enabled):
        widgets = [self._sp_min, self._sp_max, self._sl_bright, self._sl_contrast,
                   self._sl_gamma, self._btn_auto, self._btn_reset]
        if hasattr(self, "_chk_enabled"):
            widgets.append(self._chk_enabled)
        for w in widgets:
            w.setEnabled(enabled)
