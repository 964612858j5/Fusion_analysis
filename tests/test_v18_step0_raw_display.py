"""S0-1: Step0 controls and raw display inputs on a synthetic slide."""
import numpy as np
import pytest
import tifffile

from block01.qt import QtTest, QtWidgets
from block01.qt.QtCore import Qt
from block01.ui.patch_strip import MENU_BUTTON_QSS
from test_multiroi_roi_ui import _rois
from test_step1_preseg_run_ui import _window


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_outside_control_and_raw_windows(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.tile(np.arange(1, 101, dtype=np.float32), (128, 2))[:, :128]
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        button = page._btn_step0_outside_roi
        row = page._roi_strip.parentWidget().layout()
        assert row.itemAt(row.indexOf(page._roi_strip) - 1).widget() is button
        assert isinstance(button, QtWidgets.QToolButton)
        assert button.text() == "Outside ROI" and button.isCheckable()
        assert button.property("ds") == "ghost" and button.styleSheet() == MENU_BUTTON_QSS
        assert button.height() == 22 and button.isChecked() and not button.isEnabled()
        assert page._raw_display_spec()[0] is None
        rois = _rois() + [dict(_rois()[0], name="D", bbox_fullres=[20, 30, 60, 70], polygon_fullres=[[60,20],[70,20],[70,30],[60,30]])]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert button.isEnabled()
        button.click()
        assert not button.isChecked() and not w._outside_roi
        page._roi_strip.buttons[0].click()
        page.current_channel = "CD3"
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        wb._sp_min.setValue(1)
        wb._sp_max.setValue(45)
        assert dict(page._raw_display_spec()[0][0][4])["CD3"] == pytest.approx((1, 45, 1))
        wb._sp_min.setValue(4)
        wb._sp_max.setValue(62)
        first = page._raw_display_spec()
        ids = [w._roi_id(r) for r in rois]
        assert dict(first[0][0][4])["CD3"] == pytest.approx((4, 62, 1))
        assert first[0][0][:4] == (ids[0], tuple(map(tuple, rois[0]["polygon_fullres"])), tuple(rois[0]["bbox_fullres"]), True)
        page._roi_strip.buttons[1].click()
        assert not button.isChecked()
        wb._sp_min.setValue(1)
        wb._sp_max.setValue(22)
        spec = page._raw_display_spec()
        assert dict(spec[0][0][4])["CD3"] == pytest.approx((4, 62, 1))
        assert dict(spec[0][1][4])["CD3"] == pytest.approx((1, 22, 1))
        assert spec[2]["CD3"] == dict(spec[0][2][4])["CD3"]
        from types import MethodType
        from block01.viewer.explore_view import ExploreController
        from test_step0_compare_tiles import _page
        viewer_page = _page(app)
        old_tab = page._explore_tab
        try:
            page._explore_tab = viewer_page._explore_tab
            controller = page._explore_tab.stack.controller
            controller.set_display_regions = MethodType(ExploreController.set_display_regions, controller)
            page._refresh_raw_display()
            installed = controller._display_regions
            spec = page._raw_display_spec()
            page._roi_strip.buttons[0].click()
            assert page._raw_display_spec() == spec
            assert controller._display_regions is installed
            page._roi_strip.buttons[1].click()
            assert page._raw_display_spec() == spec
            assert controller._display_regions is installed
        finally:
            page._explore_tab = old_tab
            viewer_page.close()
        QtTest.QTest.mouseClick(page._roi_strip.buttons[3], Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        assert not page._raw_display_spec()[0][3][3]
        assert not button.isChecked()
        page._set_compare_mode(True)
        assert not button.isEnabled() and not button.isChecked()
        page._set_compare_mode(False)
        assert button.isEnabled() and not button.isChecked()
        for source in ("tophat", "cucim"):
            page._full_method_buttons[source].click()
            assert not button.isEnabled() and not button.isChecked()
            page._full_method_buttons["original"].click()
            assert button.isEnabled() and not button.isChecked()
        wb._sp_gamma.setValue(1.5)
        assert dict(page._raw_display_spec()[0][1][4])["CD3"][2] == pytest.approx(1.5)
        page._roi_strip.apply_button.menu().actions()[0].trigger()
        assert dict(page._raw_display_spec()[0][0][4])["CD3"] == pytest.approx((1, 22, 1.5))
        wb._btn_auto.click()
        assert dict(page._raw_display_spec()[0][1][4])["CD3"][:2] == pytest.approx((wb._sp_min.value(), wb._sp_max.value()), abs=.05)
        wb._btn_reset.click()
        assert dict(page._raw_display_spec()[0][1][4])["CD3"] == pytest.approx(page._raw_display_spec()[2]["CD3"], abs=.05)
        page._roi_model.adopt(rois=[], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert button.isChecked() and not button.isEnabled()
    finally:
        w.close()


def test_setter_skips_equal_inputs():
    from types import SimpleNamespace
    from block01.viewer.explore_view import ExploreController
    controller = SimpleNamespace()
    regions = (("r1", None, (0, 10, 0, 10), True, (("CD3", (1, 100, 1)),)),)
    assert ExploreController.set_display_regions(controller, regions, True, {"CD3": (1, 100, 1)})
    assert not ExploreController.set_display_regions(controller, regions, True, {"CD3": (1, 100, 1)})
    assert ExploreController.set_display_regions(controller, regions, False, {"CD3": (1, 100, 1)})


def test_last_roi_delete_action_restores_full_slide(app, tmp_path, monkeypatch):
    from test_step0_roi_no_overlap import draw, box
    from block01.qt import QtCore
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        popup = page._ensure_tissue_navigator()
        popup.resize(700, 600)
        popup.show()
        QtTest.QTest.qWaitForWindowExposed(popup)
        panel = popup.overview
        panel.ds = 1
        panel.full_h = panel.full_w = panel.ov_h = panel.ov_w = 128
        panel.vb.setRange(QtCore.QRectF(0, 0, 128, 128), padding=0)
        panel.set_rois_and_patches([], [], full_wsi_mode=False)
        page._roi_model.adopt(rois=[], patches=[], full_wsi_mode=False)
        page._analysis_region_mode = "roi"
        page._btn_mode_roi.click()
        draw(panel, box(20, 20, 80, 80))
        assert len(page._roi_model.rois) == 1
        button = page._btn_step0_outside_roi
        button.click()
        assert not button.isChecked()
        page._roi_list.setCurrentRow(0)
        page._btn_del_roi.click()
        assert not page._roi_model.rois
        assert button.isChecked() and not button.isEnabled()
        assert page._raw_display_spec()[0] is None
    finally:
        w.close()


def test_outside_off_survives_switches_and_save_then_reopen_defaults_on(app, tmp_path, monkeypatch):
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L
    from test_step1_preseg_run_ui import _quiet
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    try:
        page = w._step0
        slide = _write_slide(tmp_path / 'real.ome.tif', shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path = slide
        page.output_dir = str(tmp_path / 'project')
        page.nucleus_channel = 'DAPI'
        page._channel_order = ['DAPI', 'CD3', 'CD8']
        page._analysis_region_mode = 'roi'
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        rois = _rois()
        page.overview.set_rois_and_patches(rois, [], False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._roi_slide_id = ''
        w._sync_step0_roi_blocks()
        button = page._btn_step0_outside_roi
        button.click()
        page._roi_strip.buttons[1].click()
        assert not button.isChecked()
        monkeypatch.setattr(page, '_persist_step0_remap_config', lambda: True)
        handoffs = []
        page.step0_complete.connect(handoffs.append)
        page._save_and_continue()
        assert handoffs and not button.isChecked()
        w._stack.setCurrentIndex(1)
        app.processEvents()
        w._stack.setCurrentIndex(0)
        app.processEvents()
        assert not button.isChecked()
        reopened = _window(app, tmp_path, monkeypatch, n_patches=0)
        try:
            from test_v16_a6_workspace import _project, _save_committed_roi_windows
            reopen_dir = tmp_path / "reopen"
            reopen_dir.mkdir()
            project, made = _project(reopen_dir, slide)
            _save_committed_roi_windows(made[0])
            restored_page = reopened._step0
            restored_page.loader = _L(slide)
            restored_page.ome_path = slide
            restored_page.output_dir = project
            restored_page.nucleus_channel = "DAPI"
            restored_page._channel_order = ["DAPI", "CD3", "CD8"]
            monkeypatch.setattr(restored_page, "_choose_workspace", lambda rows: rows[0])
            button = restored_page._btn_step0_outside_roi
            button.setChecked(False)
            assert not button.isChecked()
            assert restored_page._open_existing_workspace() is not None
            assert restored_page._announce_opened_workspace()
            assert button.isChecked()
        finally:
            reopened.close()
    finally:
        w.close()


def test_cpu_view_regional_pixels_and_layers(app):
    from block01.qt import QtCore
    from block01.viewer.explore_view import RawOverlayLayer
    from test_explore_controller import make_controller
    ctrl, provider, scheduler, view = make_controller(app, channel="CD15")
    try:
        view.graphics.setRenderHint(__import__('block01.qt', fromlist=['QtGui']).QtGui.QPainter.SmoothPixmapTransform, False)
        view.view_box.setRange(QtCore.QRectF(0, 0, 100, 50), padding=0)
        ctrl.set_tint((1., 0., 0.))
        ctrl.set_display_mapping(1, 100, 1)
        arr = np.full((40, 80), 12, np.uint16)
        view.overview_item.setImage(arr, autoLevels=False, levels=(1, 100))
        view.overview_item.setRect(QtCore.QRectF(0, 0, 100, 50))
        view.overview_item.setVisible(True)
        windows = [(1, 45, 1), (1, 22, 1), (1, 100, 1), (1, 100, 1)]
        def regions(hidden=False):
            return tuple((str(i), ((i*20, 0), ((i+1)*20, 0), ((i+1)*20, 50), (i*20, 50)),
                          (0, 50, i*20, (i+1)*20), not (hidden and i == 3),
                          (("CD15", windows[i]), ("DAPI", (1, 100, 1)))) for i in range(4))
        def pixels(points=None):
            app.processEvents()
            image = view.graphics.grab().toImage()
            result = []
            for x, y in (points or [(x, 25) for x in (10, 30, 50, 70, 90)]):
                scene = view.view_box.mapViewToScene(QtCore.QPointF(x, y))
                point = view.graphics.mapFromScene(scene)
                result.append(image.pixelColor(point))
            return result
        def red():
            return [p.red() for p in pixels()]
        ctrl.set_display_regions(regions(), True, {"CD15": (1, 100, 1), "DAPI": (1, 100, 1)})
        assert red() == [63, 133, 28, 28, 28]
        assert [p.red() for p in pixels([(19.4, 25), (20.6, 25)])] == [63, 133]
        concave = (("L", ((0, 0), (40, 0), (40, 20), (20, 20), (20, 50), (0, 50)),
                    (0, 50, 0, 40), True, (("CD15", (1, 45, 1)),)),)
        ctrl.set_display_regions(concave, False, {})
        assert [p.red() for p in pixels([(10, 30), (30, 10), (30, 30)])] == [63, 63, 0]
        windows[0] = (4, 62, 1)
        ctrl.set_display_regions(regions(True), True, {"CD15": (1, 100, 1), "DAPI": (1, 100, 1)})
        assert red() == [35, 133, 28, 0, 28]
        windows[0] = (4, 62, 2)
        ctrl.set_display_regions(regions(True), True, {"CD15": (1, 100, 1), "DAPI": (1, 100, 1)})
        assert red() == [4, 133, 28, 0, 28]
        windows[0] = windows[1]  # the result of Apply to
        ctrl.set_display_regions(regions(True), True, {"CD15": (1, 100, 1), "DAPI": (1, 100, 1)})
        assert red() == [133, 133, 28, 0, 28]
        windows[0] = (1, 100, 1)  # reset to the whole-slide window
        ctrl.set_display_regions(regions(True), True, {"CD15": (1, 100, 1), "DAPI": (1, 100, 1)})
        assert red() == [28, 133, 28, 0, 28]
        windows[0] = (4, 62, 1)
        ctrl.set_display_regions(regions(True), False, {})
        assert red() == [35, 133, 28, 0, 0]
        # A late fine tile and a coarse underlay both cover the overview.
        ctrl._raw_pool.put(1, 0, 0, QtCore.QRectF(0, 0, 100, 50), arr, None)
        ctrl._raw_pool.put(0, 0, 0, QtCore.QRectF(0, 0, 100, 50), arr, None)
        assert red() == [35, 133, 28, 0, 0]
        overlay = RawOverlayLayer(provider, scheduler, ctrl.grid, view, "DAPI")
        ctrl.attach_overlay(overlay)
        overlay.set_tint((0., 0., 1.))
        overlay.set_display_mapping(1, 100, 1)
        overlay.pool.put(0, 0, 0, QtCore.QRectF(0, 0, 100, 50), arr, None)
        colors = pixels()
        assert [p.blue() for p in colors] == [28, 28, 28, 0, 0]
        assert [p.red() for p in colors] == [35, 133, 28, 0, 0]
        ctrl.set_marker_visible(False)
        colors = pixels()
        assert [p.red() for p in colors] == [0, 0, 0, 0, 0]
        assert [p.blue() for p in colors] == [28, 28, 28, 0, 0]
        ctrl.set_marker_visible(True)
        # A correction preview can leave the pool at the ROI's old gamma;
        # returning to Original and deleting the last ROI must restore it.
        overlay.set_display_mapping(2, 80, 2)
        ctrl.set_display_regions(None, True, {})
        ctrl.set_display_regions(regions(True), False, {})
        overlay.set_display_mapping(1, 100, 1)
        ctrl.set_display_regions(None, True, {})
        assert red() == [28, 28, 28, 28, 28]
        from block01.viewer.explore_view import build_display_lut
        for entry in overlay.pool.entries.values():
            assert tuple(entry.item.levels) == (1, 100)
            assert np.array_equal(entry.item.lut, build_display_lut(overlay._tint, 1))
    finally:
        ctrl.teardown()
        view.close()


def test_mounted_cpu_roi_click_latency(app, tmp_path, monkeypatch):
    import time
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        data = np.full((2, 128, 128), 12, np.uint16)
        tifffile.imwrite(page.ome_path, data, ome=True,
                         metadata={"axes": "CYX", "Channel": {"Name": ["DAPI", "CD3"]}})
        image = np.tile(np.arange(1, 101, dtype=np.float32), (128, 2))[:, :128]
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page.install_tissue_lowres("DAPI", page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = []
        for y in (0, 64):
            for x in (0, 64):
                rois.append({"name": str(len(rois)), "bbox_fullres": [y, y+60, x, x+60],
                             "polygon_fullres": [[x,y], [x+60,y], [x+60,y+60], [x,y+60]]})
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w.show()
        w._current_step = 0
        w._stack.setCurrentWidget(page)
        page.current_channel = "CD3"
        page._btn_full_marker.setChecked(True)
        assert page._show_full_image()
        stack = page._explore_tab.stack
        for _ in range(100):
            if stack.view.isVisible():
                break
            QtTest.QTest.qWait(20)
        assert stack is not None and stack.view.isVisible()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        for i in range(4):
            page._roi_strip.buttons[i].click()
            wb._sp_min.setValue(i + 1)
            wb._sp_max.setValue(45 + i * 10)
        w._display.intensity_window().hide()
        QtTest.QTest.qWait(200)
        assert stack.controller._overview_arr is not None
        spec = stack.controller._display_regions
        assert len({dict(region[4])["CD3"] for region in spec[0]}) == 4
        # A toolbar hide followed by the same Channels tick restores the input.
        page._btn_full_marker.click()
        assert "CD3" not in dict(stack.controller._display_regions[0][0][4])
        w._channel_dock._rows["CD3"].checkbox.click()
        assert page._btn_full_marker.isChecked()
        assert "CD3" in dict(stack.controller._display_regions[0][0][4])
        QtTest.QTest.qWait(100)
        import block01.viewer.step1_compose as composer
        original_compose = composer.compose
        calls = []
        def count_compose(*args, **kwargs):
            calls.append(1)
            return original_compose(*args, **kwargs)
        monkeypatch.setattr(composer, "compose", count_compose)
        for outside in (True, False):
            page._btn_step0_outside_roi.setChecked(outside)
            QtTest.QTest.qWait(100)
            calls.clear()
            clicks, displayed = [], []
            for i in range(36):
                start = time.perf_counter()
                QtTest.QTest.mouseClick(page._roi_strip.buttons[(i + 1) % 4], Qt.LeftButton)
                clicked = time.perf_counter()
                app.processEvents()
                end = time.perf_counter()
                if i >= 4:
                    clicks.append((clicked-start)*1000)
                    displayed.append((end-start)*1000)
            print(f"mounted CPU Outside={outside}: click p95={np.percentile(clicks,95):.2f} ms; event processing p95={np.percentile(displayed,95):.2f} ms")
            assert np.percentile(clicks, 95) < 20
            assert not calls, f"focus clicks recomposed {len(calls)} regional tiles"
    finally:
        if page._explore_tab.stack is not None:
            page._explore_tab.teardown()
        w.close()


def test_engine_regional_submission_and_trial_restore():
    from types import SimpleNamespace
    from block01.ui.step0.engine_mount import Step0EngineMount, RAW_CORE

    class Core:
        def __init__(self):
            self.calls = []
        def set_display(self, *args, **kwargs):
            self.calls.append((args, kwargs))

    mount = Step0EngineMount.__new__(Step0EngineMount)
    mount._index = {"A": 0, "B": 1, "DAPI": 2}
    mount._rows_sent = {}
    mount.host = SimpleNamespace(smooth=False)
    mount.stack = SimpleNamespace(overlay=None)
    mount.controller = SimpleNamespace(channel="A", method=None, display_mapping=(1, 100, 1),
                                       _marker_visible=True, _tint=(1, 0, 0))
    mount._gains_for = lambda slot: {}
    def spec():
        return (("r", ((0, 0), (10, 0), (10, 10), (0, 10)), (0, 10, 0, 10), True,
                 (("A", (1, 45, 1)), ("B", (1, 22, 1)))),), True, {"A": (1, 100, 1), "B": (1, 100, 1)}
    mount.controller._display_regions = spec()
    slot = SimpleNamespace(core=Core(), identity=RAW_CORE, picture=0, pending=None, switch=None)
    mount._push_display(slot)
    old = slot.core.calls[-1][1]
    assert old["regions"][0][4][0][:4] == (0, 1., 45., 1.)
    assert old["outside_rows"][0][:4] == (0, 1., 100., 1.)
    mount.controller.channel = "B"
    slot.pending = 1
    promote, yielded = mount._push_display(slot)
    slot.switch = (tuple(promote), tuple(yielded), 1)
    assert (promote, yielded) == ([1], [0])
    mount._push_display_for_paint(slot, True)
    args, target = slot.core.calls[-1]
    assert args[3] == []
    assert [r[0] for r in args[0]] == [0, 1]
    assert target["regions"][0][4][0][:4] == (1, 1., 22., 1.)
    mount._push_display_for_paint(slot, False)
    assert slot.core.calls[-1][1] == old
    assert slot.core.calls[-1][0][3] == [1]
    # The pending B must not be painted using the later C input.
    mount._index["C"] = 3
    mount.controller.channel = "C"
    mount.controller._display_regions = (spec()[0], True, {"C": (1, 100, 1)})
    assert mount._push_display_for_paint(slot, True) is False
    mount.controller.channel = "B"
    mount.controller.method = "tophat"
    assert mount._push_display_for_paint(slot, True) is False  # B is still pending
    slot.pending = 0x8001  # the live TopHat target is now pending
    assert mount._push_display_for_paint(slot, True) is True
    assert slot.core.calls[-1][1] == {}  # non-regional trial
    mount.controller.channel = "C"
    mount.controller.method = None
    calls = len(slot.core.calls)
    assert mount._push_display_for_paint(slot, True) is False
    assert len(slot.core.calls) == calls
    slot.picture, slot.pending, slot.switch = 1, None, None
    mount.controller.method = "tophat"
    mount._push_display(slot)
    assert slot.core.calls[-1][1] == {}


# ── mounted, real display ───────────────────────────────────────────
SH, SW = 1600, 2400                       # the synthetic slide (level 0)
STRIPS = [(i * 500 + 50, i * 500 + 450) for i in range(4)]   # R1..R4, x ranges
ROI_Y = (100, 1000)                      # every strip's y range
PROBE_Y = 800                            # the row every sample is taken on
PROBES = [(x0 + x1) // 2 for x0, x1 in STRIPS] + [2200]      # R1 R2 R3 R4 outside
DOT = (2200, 400)                        # a 30-px CD8 blob outside every ROI; TopHat keeps it
DOT_IN = (250, 400)                      # the same blob inside R1


def _ramp(lo, hi, power=1):
    """A vertical ramp: one value per row, so every probe on PROBE_Y sees the
    same raw value and only its region's window tells them apart."""
    col = (lo + (hi - lo) * (np.arange(SH, dtype=np.float64) / SH) ** power).astype(np.uint16)
    return np.repeat(col[:, None], SW, axis=1)


def _pyramid(path):
    # CD3: 2000 on PROBE_Y, the middle of its slide window; CD8: 2500, a
    # quarter of its slide window -- so the two channels never look alike.
    data = np.stack([np.full((SH, SW), 1500, np.uint16), _ramp(500, 3500), _ramp(1000, 7000, 2), _ramp(800, 5000)])
    for x, y in (DOT, DOT_IN):
        data[2, y - 15:y + 15, x - 15:x + 15] = 30000
    with tifffile.TiffWriter(str(path), ome=True) as tw:
        tw.write(data, subifds=2, tile=(512, 512), compression="zlib",
                 metadata={"axes": "CYX", "Channel": {"Name": ["DAPI", "CD3", "CD8", "CD20"]}})
        cur = data
        for _ in range(2):
            cur = np.ascontiguousarray(cur[:, ::2, ::2])
            tw.write(cur, subfiletype=1, tile=(512, 512), compression="zlib")
    return data


class _SlideLoader:
    """The page's loader for the synthetic pyramid: shape, names, reads."""
    shape = (SH, SW)
    ch_map = {"DAPI": 0, "CD3": 1, "CD8": 2, "CD20": 3}
    name_map = {}
    correction_config = None

    def __init__(self, path, data):
        self.filepath, self._data = str(path), data

    def channel_names(self):
        return list(self.ch_map)

    def read_region(self, channel, y0, y1, x0, x1, downsample=1, **kw):
        ds = max(1, int(downsample))
        return self._data[self.ch_map[channel], y0:y1:ds, x0:x1:ds].astype(np.float32)

    def set_correction_config(self, c):
        pass

    def set_corrected_zarr_store(self, p, d):
        pass


def _close(a, b, tol=3):
    return len(a) == len(b) and all(abs(int(x) - int(y)) <= tol for x, y in zip(a, b))


@pytest.mark.parametrize("backend", ["python", "rust"])
def test_mounted_cocoa_original_pixels(app, tmp_path, monkeypatch, backend):
    """The mounted Step0 full image on a real display: what is PRESENTED per
    ROI while the real Intensity, Outside ROI, Apply to and Hide controls are
    used. Probes: R1, R2, R3 (never adjusted), R4 (Hidden later), outside."""
    import os
    import time
    if os.environ.get("QT_QPA_PLATFORM", "").lower() != "cocoa":
        pytest.skip("requires a real Cocoa display")
    from block01.ui.step0 import engine_mount as em
    if backend == "rust":
        core = pytest.importorskip("fusion_viewer_core")
        if getattr(core, "CORE_API", None) != 2:
            pytest.skip("requires fusion_viewer_core API 2")
        monkeypatch.delenv("BLOCK01_STEP1_DISPLAY_OMETIFF", raising=False)
        monkeypatch.delenv("BLOCK01_RUST_TEST_FAULT", raising=False)
        monkeypatch.setattr(em, "TEST_CONFIG", {})
    monkeypatch.setenv("BLOCK01_STEP1_BACKEND", backend)
    from block01.qt import QtCore, QtGui

    def wait(cond, timeout=30.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            if cond():
                return True
            time.sleep(0.005)
        return cond()

    def click_row(ch):
        """A real mouse click on the channel row's name, as a user does."""
        row = page._channel_rows[ch]["row_widget"]
        target = next((c for c in row.findChildren(QtWidgets.QLabel) if c.text().startswith(ch)), row)
        QtTest.QTest.mouseClick(target, Qt.LeftButton, pos=target.rect().center())
        QtTest.QTest.qWait(30)

    slide = tmp_path / "s0raw.ome.tif"
    data = _pyramid(slide)
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    page = w._step0
    try:
        page.loader = w.loader = _SlideLoader(slide, data)
        page.ome_path = str(slide)
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = SH, SW
        page.nucleus_channel = "DAPI"
        page._rebuild_channel_list()
        rois = [{"name": f"S{i + 1}", "bbox_fullres": [ROI_Y[0], ROI_Y[1], x0, x1],
                 "polygon_fullres": [[x0, ROI_Y[0]], [x1, ROI_Y[0]], [x1, ROI_Y[1]], [x0, ROI_Y[1]]]}
                for i, (x0, x1) in enumerate(STRIPS)]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._roi_slide_id = ""
        w._sync_step0_roi_blocks()
        w.resize(1500, 950)
        w.show()
        QtTest.QTest.qWaitForWindowExposed(w)
        w._current_step = 0
        w._stack.setCurrentWidget(page)
        click_row("CD3")
        assert page.current_channel == "CD3"
        page._btn_full_marker.setChecked(True)
        page._btn_full_nucleus.setChecked(False)
        assert page._show_full_image()
        tab = page._explore_tab
        stack = tab.stack
        assert tab.backend == backend

        def engine_ready():
            e = tab.engine
            return e is not None and (e.refused or (e.picture == em.ENGINE and e.shows_wanted()))
        assert wait(lambda: stack.controller._overview_arr is not None, 60)
        if backend == "rust":
            assert wait(engine_ready, 60)
            if tab.engine.refused:
                pytest.skip("real OpenGL engine is unavailable")
        stack.view.view_box.setRange(xRange=(0, SW), yRange=(0, SH), padding=0)
        app.processEvents()

        def frame():
            """The presented picture, as an RGBA array."""
            if backend == "rust":
                return tab.engine.host.presented_rgba_for_test()
            graphics = stack.view.graphics
            image = QtGui.QImage(graphics.viewport().size(), QtGui.QImage.Format_RGBA8888)
            image.fill(0)
            painter = QtGui.QPainter(image)
            graphics.render(painter, QtCore.QRectF(image.rect()), graphics.viewport().rect())
            painter.end()
            from block01.qt import image_bytes
            arr = np.frombuffer(image_bytes(image), np.uint8)
            return arr.reshape(image.height(), image.bytesPerLine() // 4, 4)[:, :image.width()].copy()

        def probe(picture, points=None):
            out = []
            for x, y in points or [(x, PROBE_Y) for x in PROBES]:
                scene = stack.view.view_box.mapViewToScene(QtCore.QPointF(x, y))
                pt = stack.view.graphics.mapFromScene(scene)
                ratio = 1.0
                if backend == "rust":
                    host = tab.engine.host
                    pt = pt - host.pos()
                    ratio = float(host.devicePixelRatioF()) or 1.0
                px, py = int(pt.x() * ratio), int(pt.y() * ratio)
                patch = picture[max(0, py - 2):py + 2, max(0, px - 2):px + 2, :3].astype(int)
                out.append(int(np.median(patch.max(axis=2))))
            return out

        def samples():
            """The presented probes once two reads 150 ms apart agree."""
            last = None
            end = time.monotonic() + 30
            while time.monotonic() < end:
                QtTest.QTest.qWait(150)
                if backend == "rust":
                    wait(lambda: tab.engine.shows_wanted(), 10)
                cur = probe(frame())
                if last is not None and cur == last:
                    return cur
                last = cur
            return last

        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")

        ids = [w._roi_id(r) for r in rois]

        def activate(index):
            """Make R<index+1> the one Active ROI with a plain click (a click
            on the sole Active ROI would deactivate it)."""
            if w._active_region_ids != [ids[index]]:
                page._roi_strip.buttons[index].click()
            assert w._active_region_ids == [ids[index]] and page.intensity_roi_key() == ids[index]
            assert wb._inspector.isEnabled()

        def edit(index, lo, hi):
            activate(index)
            wb._sp_min.setValue(lo)
            wb._sp_max.setValue(hi)

        initial = samples()
        page._btn_full_marker.click()
        assert max(samples()) == 0
        w._channel_dock._rows["CD3"].checkbox.click()
        restored = samples()
        assert _close(restored, initial), (initial, restored)
        print(f"[{backend}] initial (no edits) {initial}")
        assert initial[0] > 20, f"the slide is not shown: {initial}"
        assert _close(initial, [initial[4]] * 5), f"every region starts on the slide window: {initial}"
        edit(0, 1, 2500)
        edit(1, 1, 6000)
        before = samples()
        print(f"[{backend}] R1=1..2500, R2=1..6000 {before}")
        # 2000/2500 vs 2000/6000 vs the slide's own window
        assert before[0] > before[4] > before[1] > 0, before
        assert _close(before[2:], [initial[4]] * 3), f"R3/R4/outside keep the slide window: {before} vs {initial}"
        edit(0, 1500, 2200)
        after = samples()
        print(f"[{backend}] R1 edited to 1500..2200 {after}")
        assert after[0] != before[0] and _close(after[1:], before[1:]), f"only R1 changes: {before} -> {after}"
        QtTest.QTest.mouseClick(page._roi_strip.buttons[3], Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        hidden_on = samples()
        print(f"[{backend}] R4 Hidden, Outside ON {hidden_on}")
        assert hidden_on[3] == 0 and _close(hidden_on[:3] + hidden_on[4:], after[:3] + after[4:]), hidden_on
        page._btn_step0_outside_roi.click()
        assert not page._btn_step0_outside_roi.isChecked()
        off = samples()
        print(f"[{backend}] Outside OFF {off}")
        assert off[3] == 0 and off[4] == 0 and _close(off[:3], after[:3]), off
        activate(0)
        wb._sp_gamma.setValue(2)
        gamma = samples()
        print(f"[{backend}] R1 gamma 2 {gamma}")
        assert gamma[0] != off[0] and _close(gamma[1:], off[1:]), (off, gamma)
        wb._btn_reset.click()
        reset = samples()
        print(f"[{backend}] R1 Reset {reset}")
        assert _close([reset[0]], [initial[4]]) and _close(reset[1:], off[1:]), (initial, reset)
        wb._btn_auto.click()
        auto = samples()
        print(f"[{backend}] R1 Auto {auto} (window {wb._sp_min.value()}..{wb._sp_max.value()})")
        assert auto[0] != reset[0] and _close(auto[1:], reset[1:]), (reset, auto)
        page._roi_strip.apply_button.menu().actions()[0].trigger()
        applied = samples()
        print(f"[{backend}] Apply to (all) {applied}")
        assert _close(applied[:3], [auto[0]] * 3) and applied[3] == 0 and applied[4] == 0, (auto, applied)
        page._btn_step0_outside_roi.click()
        on = samples()
        print(f"[{backend}] Outside ON {on}")
        assert _close(on[:3], applied[:3]) and on[3] == 0 and _close([on[4]], [initial[4]]), on
        if backend != "rust":
            return
        from test_step0_engine_live import _capture
        host = tab.engine.host
        # A distinct CD8 picture: R2 edited on CD8, the rest on CD8's slide window.
        click_row("CD8")
        assert wait(lambda: page.current_channel == "CD8")
        wb.set_active_channel("CD8")
        cd8_initial = samples()
        print(f"[{backend}] CD8, never adjusted {cd8_initial}")
        assert _close(cd8_initial[:3], [cd8_initial[4]] * 3) and cd8_initial[3] == 0, cd8_initial
        assert abs(cd8_initial[4] - on[4]) > 20, (cd8_initial, on)
        edit(1, 1, 3000)
        cd8 = samples()
        print(f"[{backend}] CD8, R2=1..3000 {cd8}")
        assert cd8[3] == 0 and cd8[1] > cd8[4] + 40 and _close(cd8[:1] + cd8[2:3] + cd8[4:], [cd8_initial[4]] * 3), cd8
        # Hold B's trial, select C while its overview is delayed, then let
        # paints proceed. Every frame must retain A while C is unavailable.
        from dataclasses import replace
        controller = stack.controller
        real_snapshot, real_paint = controller.snapshot, host._paint_slot
        hold_b = [True]
        def delayed_snapshot():
            snapshot = real_snapshot()
            return replace(snapshot, overview_ready=False) if controller.channel == "CD20" else snapshot
        def delayed_paint(panel, slot, width, height, view, trial=None, pump=True):
            if hold_b[0] and trial is not None:
                return {"trial_exact": False, "trial_admitted": False, "level": -1}
            return real_paint(panel, slot, width, height, view, trial, pump)
        monkeypatch.setattr(controller, "snapshot", delayed_snapshot)
        monkeypatch.setattr(host, "_paint_slot", delayed_paint)
        rapid_frames = _capture(host)
        click_row("CD3")
        assert wait(lambda: host.current is not None and host.current.switch is not None)
        click_row("CD20")
        assert controller.channel == "CD20" and not controller.snapshot().overview_ready
        hold_b[0] = False
        host.request_frame()
        QtTest.QTest.qWait(400)
        seen = [probe(f) for f in rapid_frames]
        assert seen and all(_close(frame, cd8, 4) for frame in seen), (cd8, seen)
        monkeypatch.setattr(controller, "snapshot", real_snapshot)
        monkeypatch.setattr(host, "_paint_slot", real_paint)
        click_row("CD8")
        assert _close(samples(), cd8, 4)
        # Hold a TopHat trial while a cold channel is selected and Original
        # is restored. No pending correction may publish against CD20's ROI.
        hold_b[0] = True
        monkeypatch.setattr(controller, "snapshot", delayed_snapshot)
        monkeypatch.setattr(host, "_paint_slot", delayed_paint)
        mixed_frames = _capture(host)
        page._full_method_buttons["tophat"].click()
        assert wait(lambda: host.current is not None and host.current.switch is not None
                    and host.current.pending is not None and host.current.pending >= 0x8000, 60)
        click_row("CD20")
        assert controller.channel == "CD20" and not controller.snapshot().overview_ready
        page._full_method_buttons["original"].click()
        hold_b[0] = False
        host.request_frame()
        QtTest.QTest.qWait(400)
        seen = [probe(f) for f in mixed_frames]
        assert seen and all(_close(f, cd8, 4) for f in seen), (cd8, seen)
        monkeypatch.setattr(controller, "snapshot", real_snapshot)
        monkeypatch.setattr(host, "_paint_slot", real_paint)
        click_row("CD8")
        assert _close(samples(), cd8, 4)
        for target, final in (("CD3", on), ("CD8", cd8)):
            other = cd8 if target == "CD3" else on
            frames = _capture(host)
            click_row(target)
            assert wait(lambda: page.current_channel == target)
            got = samples()
            assert _close(got, final), (target, got, final)
            QtTest.QTest.qWait(300)
            app.processEvents()
            seen = [probe(f) for f in frames]
            print(f"[{backend}] switch to {target}: {len(seen)} frames {sorted(set(map(tuple, seen)))}")
            bad = [s for s in seen if not (_close(s, final, 4) or _close(s, other, 4))]
            assert seen and not bad, f"switch to {target}: frames neither old nor new: {bad[:5]}"
        # Original -> TopHat -> Original with Outside OFF, every published
        # frame: either the regional Original (outside and R4 blank, the dot
        # outside blank too) or the whole-view TopHat preview (background
        # removed, the dot kept). A blank frame, a global-window frame or an
        # Original frame with the outside showing is neither.
        page._btn_step0_outside_roi.click()
        assert not page._btn_step0_outside_roi.isChecked()
        cd8_off = samples()
        dots = probe(frame(), [DOT_IN, DOT])
        print(f"[{backend}] CD8, Outside OFF {cd8_off}, dots in R1/outside {dots}")
        assert _close(cd8_off[:4], cd8[:4]) and cd8_off[4] == 0 and dots[0] > 100 and dots[1] == 0, (cd8_off, dots)
        frames = _capture(host)
        page._full_method_buttons["tophat"].click()
        assert wait(lambda: tab.engine.host.current is not None and tab.engine.host.current.picture is not None
                    and tab.engine.host.current.picture >= 0x8000 and tab.engine.host.current.switch is None, 60)
        tophat = samples()
        dots = probe(frame(), [DOT_IN, DOT])
        print(f"[{backend}] TopHat {tophat}, dots in R1/outside {dots}")
        assert min(dots) > 100 and max(tophat) <= 6, (tophat, dots)
        page._full_method_buttons["original"].click()
        back = samples()
        QtTest.QTest.qWait(300)
        app.processEvents()
        seen = [probe(f) + probe(f, [DOT_IN, DOT]) for f in frames]
        print(f"[{backend}] Original->TopHat->Original: {len(seen)} frames {sorted(set(map(tuple, seen)))}")
        print(f"[{backend}] back to Original {back}")
        assert _close(back, cd8_off), (back, cd8_off)
        original = cd8_off + [dots[0], 0]
        bad = [s for s in seen if not (_close(s[:6], original[:6], 4) and s[6] == 0
                                       or max(s[:5]) <= 6 and min(s[5:]) > 100)]
        assert seen and not bad, (
            "Original->TopHat->Original: published frames that are neither the regional "
            f"Original {original} nor the whole-view TopHat [~0 x5, dots >100]: {bad[:5]} "
            "(R1 R2 R3 R4 outside, dot in R1, dot outside)")
        assert _close(seen[-1], original, 4), seen[-1]

        # Compare with Hidden and Outside OFF, switch its marker, then check
        # every full-image publication on return for leaked outside pixels.
        page._enter_compare_mode()
        assert wait(page._compare_mode, 60)
        click_row("CD3")
        assert wait(lambda: page.current_channel == "CD3")
        prior_present = host._present
        returned_frames = _capture(host)
        capture_present = host._present
        def full_only(width, height):
            if host.mode == "full":
                capture_present(width, height)
            else:
                prior_present(width, height)
        host._present = full_only
        page._exit_compare_mode()
        assert wait(lambda: not page._compare_mode(), 60)
        returned = samples()
        QtTest.QTest.qWait(300)
        checked = [probe(f) for f in returned_frames]
        assert returned[3] == returned[4] == 0, returned
        assert checked and all(frame[3] <= 4 and frame[4] <= 4 for frame in checked), checked

        # cuCIM is optional on the machine running this Cocoa test.
        import importlib.util
        if importlib.util.find_spec("cupy") and importlib.util.find_spec("cucim"):
            before_cucim = samples()
            cucim_frames = _capture(host)
            page._full_method_buttons["cucim"].click()
            assert wait(lambda: host.current is not None and host.current.picture is not None
                        and host.current.picture >= 0x8000 and host.current.switch is None, 60)
            corrected = samples()
            page._full_method_buttons["original"].click()
            after_cucim = samples()
            QtTest.QTest.qWait(300)
            checked = [probe(f) for f in cucim_frames]
            assert _close(after_cucim, before_cucim, 4), (before_cucim, after_cucim)
            assert checked and all(_close(f, before_cucim, 4) or _close(f, corrected, 4)
                                   for f in checked), (before_cucim, corrected, checked)
        else:
            print("cuCIM round trip unavailable: cupy or cucim not installed")
    finally:
        if page._explore_tab is not None and page._explore_tab.stack is not None:
            page._explore_tab.teardown()
        w.close()


def test_paint_hook_leaves_compare_and_no_roi_on_old_path():
    from types import SimpleNamespace
    from block01.ui.step0.engine_mount import RAW_CORE, Step0EngineMount
    from block01.ui.step0.gl_host import Step0GlHost

    calls = []
    class Session:
        def paint(self, *args):
            calls.append("paint")
            return {"level": 0}
        def failure_of(self, report):
            return None
        def again_ms(self, report):
            return None
        def note_reads(self):
            pass
    class Mount:
        def __init__(self):
            self.controller = SimpleNamespace(_display_regions=None)
        def switched(self):
            pass
        def _push_display_for_paint(self, slot, trial):
            calls.append("push")
            return True
    class Core:
        def coarsest_level(self):
            return 0
    mount = Mount()
    full = SimpleNamespace(on_switched=mount.switched, cannot_draw=lambda core: None)
    compare = SimpleNamespace(on_switched=mount.switched, cannot_draw=lambda core: None)
    host = SimpleNamespace(full=full, _framebuffer=lambda *args: SimpleNamespace(handle=lambda: 1),
                           _collect=None, _again=SimpleNamespace(isActive=lambda: False))
    slot = SimpleNamespace(fbo=None, adapter=None, switch=((), (), 1), identity=RAW_CORE,
                           session=Session(), core=Core(), shown_regions=None)
    Step0GlHost._paint_slot(host, full, slot, 10, 10, None, trial=((), (), 0))
    assert calls == ["paint"]
    calls.clear()
    mount.controller._display_regions = ((('r', None, (0, 1, 0, 1), True, ()),), True, {})
    Step0GlHost._paint_slot(host, compare, slot, 10, 10, None, trial=((), (), 0))
    assert calls == ["paint"]
    calls.clear()
    Step0GlHost._paint_slot(host, full, slot, 10, 10, None, trial=((), (), 0))
    assert calls == ["push", "paint"]
    compare_mount = SimpleNamespace(group=object(), controller=mount.controller)
    assert Step0EngineMount._regional_rows(compare_mount, []) is None
