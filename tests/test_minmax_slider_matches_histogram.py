"""The Step0 Intensity window's Min/Max sliders and the histogram's window
lines name the same intensity (2026-12-16, CD45RO on the real slide: the
max slider and the curve's line did not line up).

The sliders ran 0..max+1 in whole numbers while the curve ran from the
data's minimum to its maximum, so the two agreed at one point only."""

import numpy as np
import pytest

from block01.qt import QtWidgets


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _workbench(arr):
    from block01.ui.widgets.channel_workbench import ChannelWorkbench
    wb = ChannelWorkbench(show_reference_bar=False, show_enabled_checkbox=False,
                          multichannel_overlay=True, show_banner=False,
                          step0_intensity_panel=True)
    wb.set_channel_images({"CD45RO": arr}, active="CD45RO")
    wb._histogram.set_data(arr, wb._sp_min.value(), wb._sp_max.value())
    wb._sync_minmax_sliders()
    return wb


def _fraction_on_curve(wb, value):
    lo, hi = wb._histogram.data_bounds()
    return (value - lo) / (hi - lo)


def _fraction_on_slider(slider):
    return (slider.value() - slider.minimum()) / (slider.maximum() - slider.minimum())


def _data():
    # a channel whose intensities sit far from zero, like a raw marker
    rng = np.random.default_rng(3)
    return (400.0 + rng.gamma(2.0, 60.0, size=(64, 64))).astype(np.float32)


def test_a_typed_max_sits_at_the_same_place_on_slider_and_curve(app):
    wb = _workbench(_data())
    for value in (450.0, 600.0, 800.0):
        wb._sp_max.setValue(value)
        assert wb._histogram.window()[1] == pytest.approx(value)
        assert _fraction_on_slider(wb._sl_max) == pytest.approx(
            _fraction_on_curve(wb, value), abs=1.5 / wb._MINMAX_STEPS)


def test_dragging_the_max_slider_moves_the_line_to_the_matching_place(app):
    wb = _workbench(_data())
    wb._sl_max.setValue(int(0.75 * wb._MINMAX_STEPS))
    line = wb._histogram.window()[1]
    assert _fraction_on_curve(wb, line) == pytest.approx(0.75, abs=0.01)
    assert wb._sp_max.value() == pytest.approx(line, abs=0.051)   # 1 decimal


def test_a_max_beyond_the_data_widens_curve_and_slider_alike(app):
    arr = _data()
    wb = _workbench(arr)
    beyond = float(arr.max()) + 500.0
    wb._sp_max.setValue(beyond)
    lo, hi = wb._histogram.data_bounds()
    assert hi == pytest.approx(beyond, abs=0.051)
    assert wb._sl_max.value() == wb._MINMAX_STEPS                # right end
    # ...and back inside: both narrow again, still aligned
    wb._sp_max.setValue(600.0)
    assert wb._histogram.data_bounds()[1] == pytest.approx(float(arr.max()))
    assert _fraction_on_slider(wb._sl_max) == pytest.approx(
        _fraction_on_curve(wb, 600.0), abs=1.5 / wb._MINMAX_STEPS)
