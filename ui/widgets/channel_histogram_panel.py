"""
block01/ui/widgets/channel_histogram_panel.py — v13.1 active-channel histogram.

Top of the right-hand active-channel inspector (see
docs/v13_1_channel_conditioning/04_UI_REDESIGN_SPEC.md).

Shows the intensity histogram of the active channel with draggable min/max
window lines. Dragging a line emits window_changed(min, max) so the inspector
spin-boxes and the live preview stay in sync.

Built on PyQtGraph (no napari). Host-agnostic.
"""

from __future__ import annotations

import numpy as np
import pyqtgraph as pg
from ...qt import QtWidgets
from ...qt.QtCore import Signal


def histogram_samples(image, cap):
    """The finite pixels the density curve is drawn from: the whole image,
    or an even stride of it above `cap` samples."""
    arr = np.asarray(image).reshape(-1)
    if arr.size > cap:
        # Stride, don't slice: a contiguous head would be the top of
        # the patch, not the patch.
        arr = arr[::int(np.ceil(arr.size / cap))]
    return arr[np.isfinite(arr)]


def data_range(image, cap):
    """(lo, hi) of the histogram's samples; hi > lo; (0, 1) when empty.
    The ONE answer the curve and the Min/Max sliders are drawn against."""
    arr = histogram_samples(image, cap)
    if arr.size == 0:
        return 0.0, 1.0
    lo, hi = float(arr.min()), float(arr.max())
    if hi <= lo:
        hi = lo + 1.0
    return lo, hi


def window_bounds(lo_hi, min_value=None, max_value=None):
    """The x extent shown: the data range, widened to keep the window lines
    on it. The Min/Max sliders span exactly this, so a slider position and
    the line on the curve always name the same intensity."""
    lo, hi = lo_hi
    xmin = min(lo, float(min_value)) if min_value is not None else lo
    xmax = max(hi, float(max_value)) if max_value is not None else hi
    return xmin, xmax


class ChannelHistogramPanel(QtWidgets.QWidget):
    """Histogram + draggable window lines for one channel.

    Signals
    -------
    window_changed(float, float) : emitted while the user drags a window line
    """

    window_changed = Signal(float, float)

    # A 256-bin density curve does not get more accurate past a few hundred
    # thousand samples, but `arr[np.isfinite(arr)]` over a whole preview patch
    # (2720x2336 float32) costs a 25 MB mask + copy -- measured 79 ms, on the
    # GUI thread, every channel switch. Above this many pixels the curve is
    # built from an evenly strided sample instead. Display only: nothing reads
    # these bins back, and the window lines carry the real min/max.
    _MAX_HISTOGRAM_SAMPLES = 500_000

    def __init__(self, parent=None):
        super().__init__(parent)
        self._updating = False

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)

        self._plot = pg.PlotWidget()
        self._plot.setBackground("#101010")
        self._plot.setMaximumHeight(160)
        self._plot.showGrid(x=False, y=False)
        self._plot.getPlotItem().setMouseEnabled(x=True, y=False)
        # No "intensity" x-axis label — the tick values already say what the axis is,
        # and dropping the label gives the freed height to the histogram curve.
        self._plot.getPlotItem().getAxis("bottom").showLabel(False)
        lay.addWidget(self._plot)

        # Smoothed density curve; the area under it is filled with the active
        # channel's color (set_color / set_data(color=...)).
        self._curve = pg.PlotCurveItem(
            fillLevel=0, brush=(80, 140, 200, 120),
            pen=pg.mkPen("#61afef", width=1.5),
        )
        self._plot.addItem(self._curve)

        self._min_line = pg.InfiniteLine(
            angle=90, movable=True, pen=pg.mkPen("#f0a030", width=2))
        # Intensity Min is never negative: bound the Min handle's lower drag limit
        # at x=0 (intensity-zero on this axis). pyqtgraph clamps BOTH the drag and
        # setValue() to this bound, so the handle physically stops at 0 — it cannot
        # slide into the negative region (the spinbox clamp from ca4e7d9 only fixed
        # the OTHER input path). Max is NOT lower-bounded.
        self._min_line.setBounds([0, None])
        self._max_line = pg.InfiniteLine(
            angle=90, movable=True, pen=pg.mkPen("#e06060", width=2))
        self._plot.addItem(self._min_line)
        self._plot.addItem(self._max_line)
        self._min_line.sigPositionChanged.connect(self._on_line_moved)
        self._max_line.sigPositionChanged.connect(self._on_line_moved)

        # Pan overshoot beyond the data bounds stays a small FIXED width on
        # screen at every zoom level: the allowed margin is a fraction of the
        # CURRENT view span, recomputed on every range change.
        self._data_bounds = None            # (lo, hi) incl. window lines
        self._data_range = None             # (lo, hi) of the samples alone
        self._margin_frac = 0.02
        self._plot.getPlotItem().getViewBox().sigXRangeChanged.connect(
            self._on_xrange_changed)

    def _on_xrange_changed(self, _vb, xrange):
        if self._data_bounds is None:
            return
        lo, hi = self._data_bounds
        pad = self._margin_frac * max(float(xrange[1]) - float(xrange[0]), 1e-12)
        vb = self._plot.getPlotItem().getViewBox()
        cur = vb.state["limits"]["xLimits"]
        new = [lo - pad, hi + pad]
        if cur != new:
            vb.setLimits(xMin=new[0], xMax=new[1])

    def set_color(self, color):
        """Curve/fill follow the channel's display color."""
        c = pg.mkColor(color)
        self._curve.setPen(pg.mkPen(c, width=1.5))
        fill = pg.mkColor(c)
        fill.setAlpha(110)
        self._curve.setBrush(fill)

    def set_data(self, image, min_value=None, max_value=None, bins=256,
                 color=None):
        """Set the histogram from a channel image and place the window lines.

        Draws a smoothed density curve (not raw bars) filled with the channel
        color, and bounds the view: zoom-out stops at the initial full range,
        zoom-in is capped, and panning cannot leave the data range.
        """
        self._updating = True
        try:
            if color is not None:
                self.set_color(color)
            arr = histogram_samples(image, self._MAX_HISTOGRAM_SAMPLES)
            vb = self._plot.getPlotItem().getViewBox()
            if arr.size == 0:
                self._curve.setData(np.array([0.0, 1.0]), np.array([0.0, 0.0]))
                self._data_range = (0.0, 1.0)
            else:
                lo = float(arr.min())
                hi = float(arr.max())
                if hi <= lo:
                    hi = lo + 1.0
                self._data_range = (lo, hi)
                counts, edges = np.histogram(arr, bins=bins, range=(lo, hi))
                centers = 0.5 * (edges[:-1] + edges[1:])
                # Gaussian smoothing (sigma ~2.5 bins) turns the bar staircase
                # into a curve without shifting the distribution.
                k = np.exp(-0.5 * (np.arange(-8, 9) / 2.5) ** 2)
                k /= k.sum()
                smooth = np.convolve(counts.astype(float), k, mode="same")
                self._curve.setData(centers, smooth)
                ymax = float(smooth.max())
                vb.setYRange(0.0, ymax * 1.05 if ymax > 0 else 1.0, padding=0)
            # View bounds: the data range, widened to include the window lines
            # if they sit outside it (`window_bounds`, which the Min/Max
            # sliders use too). The pan margin beyond the bounds is handled
            # dynamically (_on_xrange_changed) so it stays a fixed small
            # width on screen at every zoom level.
            self._apply_bounds(window_bounds(self._data_range,
                                             min_value, max_value))

            if min_value is not None:
                self._min_line.setValue(float(min_value))
            if max_value is not None:
                self._max_line.setValue(float(max_value))
        finally:
            self._updating = False

    def _apply_bounds(self, bounds):
        """Show exactly `bounds` (plus the small pan margin) and cap zoom-out
        there."""
        xmin, xmax = (float(bounds[0]), float(bounds[1]))
        if xmax <= xmin:
            xmax = xmin + 1.0
        self._data_bounds = (xmin, xmax)
        vb = self._plot.getPlotItem().getViewBox()
        pad = self._margin_frac * (xmax - xmin)
        span = (xmax - xmin) + 2 * pad
        vb.setLimits(xMin=xmin - pad, xMax=xmax + pad, yMin=0.0,
                     maxXRange=span,            # no zoom-out past initial
                     minXRange=max(span / 100.0, 1e-9))  # zoom-in cap
        vb.setXRange(xmin - pad, xmax + pad, padding=0)

    def data_bounds(self):
        """The x extent the curve is shown over (see `window_bounds`)."""
        return self._data_bounds

    def set_window(self, min_value, max_value):
        """Move the window lines without emitting (programmatic sync).

        A line moved outside the shown extent widens it -- and one moved back
        in narrows it again -- by the same rule the Min/Max sliders follow,
        so the line stays on the curve's axis and under its slider."""
        self._updating = True
        try:
            if self._data_range is not None:
                bounds = window_bounds(self._data_range, min_value, max_value)
                if bounds != self._data_bounds:
                    self._apply_bounds(bounds)
            self._min_line.setValue(float(min_value))
            self._max_line.setValue(float(max_value))
        finally:
            self._updating = False

    def window(self):
        return float(self._min_line.value()), float(self._max_line.value())

    def _on_line_moved(self):
        if self._updating:
            return
        lo = float(self._min_line.value())
        hi = float(self._max_line.value())
        self.window_changed.emit(lo, hi)
