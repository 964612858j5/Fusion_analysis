"""R3a ROI display masks, exercised with actual rendered pixels."""
from types import SimpleNamespace

import pyqtgraph as pg
import pytest
from block01.qt import QtCore, QtGui, QtWidgets
from block01.ui.step0.roi_mask_overlay import RoiMaskOverlay


@pytest.fixture
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_mask_pixels_pan_zoom_and_raising_sibling(app):
    parent = QtWidgets.QWidget()
    parent.resize(240, 240)
    graphics = pg.GraphicsLayoutWidget(parent=parent)
    graphics.setGeometry(parent.rect())
    box = graphics.addViewBox(lockAspect=False, enableMenu=False)
    box.setRange(xRange=(0, 100), yRange=(0, 100), padding=0)
    # White tissue, beneath the overlay, like a CPU picture.
    box.setBackgroundColor('w')
    parent.show()
    app.processEvents()
    view = SimpleNamespace(view_box=box, graphics=graphics)
    overlay = RoiMaskOverlay(view, parent)
    roi = {'polygon_fullres': [[10, 10], [90, 10], [10, 90]]}
    overlay.set_masks([roi], [True], True)
    app.processEvents()

    def pixel(x, y):
        scene = box.mapViewToScene(QtCore.QPointF(x, y))
        point = graphics.mapFromScene(scene)
        point = graphics.viewport().mapTo(parent, point)
        return parent.grab().toImage().pixelColor(point)

    assert pixel(20, 20) == QtGui.QColor('black')
    assert pixel(65, 20) == QtGui.QColor('black')
    assert pixel(75, 35) == QtGui.QColor('white')  # across the slanted edge
    sibling = QtWidgets.QWidget(parent)
    sibling.setGeometry(parent.rect())
    sibling.setStyleSheet('background: white')
    sibling.show()
    sibling.raise_()
    app.processEvents()
    assert pixel(20, 20) == QtGui.QColor('black')
    sibling.hide()
    overlay.set_masks([roi], [False], False)
    box.setRange(xRange=(0, 50), yRange=(0, 50), padding=0)
    app.processEvents()
    assert pixel(20, 20) == QtGui.QColor('white')
    assert pixel(5, 5) == QtGui.QColor('black')
    overlay.set_masks([roi], [True], False)
    app.processEvents()
    assert pixel(20, 20) == QtGui.QColor('black')
    parent.close()


def test_outside_toggle_and_roi_focus(app, tmp_path, monkeypatch):
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        import numpy as np
        import tifffile
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16),
                         ome=True, metadata={"axes": "CYX"})
        rois = _rois()[:2]
        assert page._outside_roi.isChecked() and not page._outside_roi.isEnabled()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert page._outside_roi.isEnabled() and page._outside_roi.isChecked()
        first = w._step0_active_roi_id
        page._roi_strip.buttons[0].click()
        assert w._step0_active_roi_id == first
        page._roi_strip.visibility_changed.emit(0, False)
        assert w._step0_active_roi_id == w._roi_id(rois[1])
        page._roi_strip.buttons[0].click()
        assert w._step0_active_roi_id == w._roi_id(rois[1])
        page._roi_strip.visibility_changed.emit(1, False)
        assert w._step0_active_roi_id is None
        page._roi_strip.visibility_changed.emit(0, True)
        assert w._step0_active_roi_id == first
        page._outside_roi.setChecked(False)
        page._update_hidden_roi_masks([], [])
        assert page._outside_roi.isChecked() and not page._outside_roi.isEnabled()
    finally:
        w.close()


def test_patch_overflow_at_narrow_and_wide_width(app):
    import test_step0_step1_surface_details as surface
    from test_step1_channel_panel import _window
    w = _window(app)
    try:
        w.resize(1500, 950)
        w.show()
        surface._show_step(w, 0)
        page = w._step0
        page.patches = [(0, 64, 0, 64)] * 9
        page._rebuild_patch_buttons()
        for width in (1250, 1920, 1250, 1920):
            w.resize(width, 950)
            surface._pump(10)
            buttons = [page._patch_buttons_row.itemAt(i).widget()
                       for i in range(page._patch_buttons_row.count())]
            shown = [b for b in buttons if b.isVisible()]
            rectangles = [surface._geo(b, w) for b in shown]
            assert all(not a.intersects(b) for a, b in zip(rectangles, rectangles[1:]))
            assert len(page._patch_menu.actions()) == len(page.patches)
            assert all(page._patch_menu.actions()[int(b.property('patch_index'))].text() == b.text()
                       for b in buttons if not b.isVisible())
            if width == 1250:
                assert len(shown) < len(buttons)
                hidden = next(b for b in buttons if not b.isVisible())
                index = int(hidden.property('patch_index'))
                page._patch_menu.actions()[index].trigger()
                assert page.current_patch_idx == index
                assert page._patch_menu.actions()[index].isChecked()
            else:
                assert len(shown) == len(buttons)
    finally:
        w.close()
        surface._pump()


def test_patch_overflow_follows_channel_splitter(app):
    import test_step0_step1_surface_details as surface
    from test_step1_channel_panel import _window
    w = _window(app)
    try:
        w.resize(1920, 950)
        w.show()
        surface._show_step(w, 0)
        page = w._step0
        page.patches = [(0, 64, 0, 64)] * 9
        page._rebuild_patch_buttons()
        surface._pump(10)
        splitter = page._bg_c_split
        original_sizes = splitter.sizes()
        initial_width = page._view_toolbar.parentWidget().width()
        buttons = [page._patch_buttons_row.itemAt(i).widget()
                   for i in range(page._patch_buttons_row.count())]
        assert all(b.isVisible() for b in buttons)
        splitter.moveSplitter(original_sizes[0] + 540, 1)
        surface._pump(10)
        assert w.width() == 1920
        assert page._view_toolbar.parentWidget().width() < initial_width
        shown = [b for b in buttons if b.isVisible()]
        assert len(shown) < len(buttons)
        rectangles = [surface._geo(b, w) for b in shown]
        original = surface._geo(page._full_method_buttons['original'], w)
        assert all(not a.intersects(b) for a, b in zip(rectangles, rectangles[1:]))
        assert all(rect.right() < original.left() for rect in rectangles)
        splitter.moveSplitter(original_sizes[0], 1)
        surface._pump(10)
        assert w.width() == 1920
        assert all(b.isVisible() for b in buttons)
    finally:
        w.close()
        surface._pump()


def test_tool_row_blank_right_click_keeps_compare_open(app):
    from block01.qt import QtTest
    from test_step0_compare_tiles import _enter, _page

    page = _page(app)
    try:
        _enter(page)
        assert page._compare_mode()
        row = page._view_toolbar.parentWidget()
        point = next(QtCore.QPoint(x, row.height() // 2)
                     for x in range(row.width())
                     if row.childAt(x, row.height() // 2) is None)
        QtTest.QTest.mouseClick(row, QtCore.Qt.RightButton, pos=point)
        assert page._compare_mode()
    finally:
        page.close()


def test_inline_and_overflow_right_click(app):
    from block01.qt import QtTest
    from block01.ui.roi_strip import RoiStrip
    strip = RoiStrip()
    rois = [{'name': f'ROI {i}'} for i in range(9)]
    shown = [True] * len(rois)
    observed = []
    def select():
        menu = app.activePopupWidget()
        assert isinstance(menu, QtWidgets.QMenu)
        observed.append([a.text() for a in menu.actions()])
        menu.actions()[0].trigger()
        menu.close()
    strip.visibility_changed.connect(lambda index, value: (shown.__setitem__(index, value),
                                                            strip.rebuild(rois, shown, 0)))
    strip.rebuild(rois, shown, 0)
    strip.show()
    app.processEvents()
    QtCore.QTimer.singleShot(0, select)
    QtTest.QTest.mouseClick(strip.buttons[1], QtCore.Qt.RightButton)
    assert observed[-1] == ['Hide'] and not shown[1]
    QtCore.QTimer.singleShot(0, select)
    QtTest.QTest.mouseClick(strip.buttons[1], QtCore.Qt.RightButton)
    assert observed[-1] == ['Show'] and shown[1]
    strip.menu.popup(strip.menu_button.mapToGlobal(QtCore.QPoint(0, 0)))
    app.processEvents()
    pos = strip.menu.actionGeometry(strip.menu_actions[8]).center()
    QtCore.QTimer.singleShot(0, select)
    QtTest.QTest.mouseClick(strip.menu, QtCore.Qt.RightButton, pos=pos)
    assert observed[-1] == ['Hide'] and not shown[8]
    strip.close()


def test_focus_visibility_patch_and_navigator(app, tmp_path, monkeypatch):
    import copy
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois
    from block01.ui.step0.roi_context_model import Patch
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16),
                         ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        patches = [Patch((1, 8, 1, 8), 1), Patch((1, 8, 21, 28), 2)]
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, patches, False)
        page.patches = patches
        page._rebuild_patch_buttons()
        w._sync_step0_roi_blocks()
        model_before = copy.deepcopy((page.overview._rois, page.overview._patches))
        writes = []
        monkeypatch.setattr(w, '_save_roi_visibility', lambda path: writes.append(path))
        page._roi_strip.buttons[1].click()
        assert w._step0_active_roi_id == w._roi_id(rois[1]) and not writes
        page._roi_strip.visibility_changed.emit(1, False)
        assert w._step0_active_roi_id == w._roi_id(rois[2])
        assert all(not a.isVisible() for a in page.overview._roi_artists[1])
        assert (page.overview._rois, page.overview._patches) == model_before
        before_patch = page.current_patch_idx
        page._select_patch(1)
        assert page.current_patch_idx == before_patch
        assert w._step0_active_roi_id == w._roi_id(rois[2])
        page._roi_strip.visibility_changed.emit(1, True)
        assert w._step0_active_roi_id == w._roi_id(rois[2])
        page._roi_strip.visibility_changed.emit(2, False)
        assert w._step0_active_roi_id == w._roi_id(rois[0])
        page._roi_strip.visibility_changed.emit(0, False)
        page._roi_strip.visibility_changed.emit(1, False)
        assert w._step0_active_roi_id is None
        page._roi_strip.visibility_changed.emit(2, True)
        assert w._step0_active_roi_id == w._roi_id(rois[2])
        page._outside_roi.setChecked(False)
        page._reset_dataset_view_state()
        assert page._outside_roi.isChecked() and not page._outside_roi.isEnabled()
    finally:
        w.close()


def test_cpu_landing_applies_restored_hidden_mask(app):
    import test_step0_explore_tab as tabtest
    import test_step0_step1_surface_details as surface
    from test_step0_dataset_switch import _GpuPathLoader
    from test_step1_channel_panel import _window
    from block01.viewer.explore_view import ExploreView

    w = _window(app)
    try:
        w.resize(1920, 980)
        w.show()
        surface._show_step(w, 0)
        page = w._step0
        page.loader = _GpuPathLoader()
        page.nucleus_channel = 'DAPI'
        page.ome_path = 'synthetic.ome.tif'
        page._ensure_tissue_navigator()
        tab = page._ensure_explore_tab()
        def factory(path, channel, parent, **kwargs):
            stack = tabtest.make_factory()[0](path, channel, parent, **kwargs)
            stack.view = ExploreView(parent)
            return stack
        tab._stack_factory = factory
        page._unbind_viewers_for_dataset_switch()
        page._reset_dataset_view_state()
        tab.set_dataset(page.ome_path)
        page._rebuild_channel_list()
        roi = {'name': 'A', 'bbox_fullres': [10, 90, 10, 90],
               'polygon_fullres': [[10, 10], [90, 10], [10, 90]]}
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._roi_slide_id = 'synthetic'
        w._disabled_region_ids = {w._roi_id(roi)}
        w._sync_step0_roi_blocks()
        assert tab.stack is None
        page._enter_full_image_landing()
        page._auto_open_tissue_navigator()
        surface._pump()
        overlay = next(o for o in page._roi_mask_overlays if o._view is tab.stack.view)
        assert overlay.isVisible()
        assert overlay._hidden == [True]
        assert overlay._rois == [roi]
    finally:
        w.close()
        surface._pump()


def test_hidden_patch_restores_selection_marks_in_both_steps(app):
    import test_step0_step1_surface_details as surface
    from test_step1_channel_panel import _window
    from block01.ui.step0.roi_context_model import Patch

    w = _window(app)
    try:
        w.resize(1920, 980)
        w.show()
        surface._show_step(w, 0)
        page = w._step0
        rois = [dict(name=name, bbox_fullres=[0, 10, x, x + 10],
                     polygon_fullres=[[x, 0], [x + 10, 0], [x + 10, 10], [x, 10]])
                for name, x in zip('AB', (0, 20))]
        patches = [Patch((1, 8, 1, 8), 1), Patch((1, 8, 21, 28), 2)]
        w._roi_slide_id = 'synthetic'
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        page.patches = patches
        page._rebuild_patch_buttons()
        w._disabled_region_ids = {w._roi_id(rois[1])}
        w._sync_step0_roi_blocks()
        buttons = [page._patch_buttons_row.itemAt(i).widget() for i in range(2)]
        actions = page._patch_menu.actions()
        for activate in (buttons[1].click, actions[1].trigger):
            activate()
            assert page.current_patch_idx == 0
            assert [b.isChecked() for b in buttons] == [True, False]
            assert [a.isChecked() for a in actions] == [True, False]
        w._rois = rois
        w._active_roi = rois[0]
        w.step0_output = {'patches': patches}
        w._all_patches = patches
        w._preview_patch_idx = 0
        w._rebuild_patch_buttons(w._all_patches)
        surface._show_step(w, 1)
        for activate in (w._patch_strip.buttons[1].click, w._patch_strip.menu_actions[1].trigger):
            activate()
            assert w._preview_patch_idx == 0
            assert [b.isChecked() for b in w._patch_strip.buttons] == [True, False]
            assert [a.isChecked() for a in w._patch_strip.menu_actions] == [True, False]
    finally:
        w.close()
        surface._pump()


@pytest.mark.skip(reason='Offscreen Qt segfaults when rendering the real Full Image overlay')
def test_real_step0_view_masks(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    import test_step0_step1_surface_details as surface
    from test_step1_preseg_run_ui import _window
    from block01.ui.step0 import engine_mount
    monkeypatch.setattr(engine_mount, 'engine_refusal', lambda: 'python')
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.full((2, 128, 128), 500, dtype=np.uint16),
                         ome=True, metadata={'axes': 'CYX', 'Channel': {'Name': ['DAPI', 'CD3']}})
        w.resize(1500, 950)
        w.show()
        surface._show_step(w, 0)
        tab = page._ensure_explore_tab()
        tab.activate()
        assert tab.stack is not None, f'Full Image could not be built: {tab._build_error}'
        view = tab.stack.view
        view.view_box.setBackgroundColor('w')
        view.view_box.setRange(xRange=(0, 100), yRange=(0, 100), padding=0)
        roi = {'polygon_fullres': [[10, 10], [90, 10], [10, 90]]}
        page._update_hidden_roi_masks([roi], [True])
        surface._pump(10)
        overlay = next(o for o in page._roi_mask_overlays if o._view is view)
        assert overlay.parentWidget() is view.graphics.viewport()
        assert overlay.width() > 0 and overlay.height() > 0
        def pixel(x, y):
            point = view.graphics.mapFromScene(view.view_box.mapViewToScene(QtCore.QPointF(x, y)))
            image = QtGui.QImage(overlay.size(), QtGui.QImage.Format_ARGB32)
            image.fill(QtGui.QColor('white'))
            overlay.render(image, QtCore.QPoint(), QtGui.QRegion(),
                           QtWidgets.QWidget.DrawChildren)
            return image.pixelColor(point - overlay.pos())
        assert pixel(20, 20) == QtGui.QColor('black')
        assert pixel(65, 20) == QtGui.QColor('black')
        assert pixel(75, 35) != QtGui.QColor('black')
        page._outside_roi.setChecked(False)
        view.view_box.setRange(xRange=(0, 50), yRange=(0, 50), padding=0)
        surface._pump(10)
        assert pixel(5, 5) == QtGui.QColor('black')
    finally:
        w.close()
        surface._pump()


def test_three_compare_like_panes_mask_pixels(app):
    parent = QtWidgets.QWidget()
    layout = QtWidgets.QHBoxLayout(parent)
    panes = []
    for _ in range(3):
        graphics = pg.GraphicsLayoutWidget()
        layout.addWidget(graphics)
        box = graphics.addViewBox(lockAspect=False, enableMenu=False)
        box.setBackgroundColor('w')
        box.setRange(xRange=(0, 100), yRange=(0, 100), padding=0)
        panes.append((graphics, box))
    parent.resize(750, 250)
    parent.show()
    app.processEvents()
    roi = {'polygon_fullres': [[10, 10], [90, 10], [10, 90]]}
    overlays = [RoiMaskOverlay(SimpleNamespace(graphics=g, view_box=b), g.viewport())
                for g, b in panes]
    for overlay in overlays:
        overlay.set_masks([roi], [True], True)
    app.processEvents()
    for graphics, box in panes:
        def pixel(x, y):
            point = graphics.mapFromScene(box.mapViewToScene(QtCore.QPointF(x, y)))
            return graphics.viewport().grab().toImage().pixelColor(point)
        assert pixel(20, 20) == QtGui.QColor('black')
        assert pixel(75, 35) == QtGui.QColor('white')
    for overlay, (_, box) in zip(overlays, panes):
        overlay.set_masks([roi], [False], False)
        box.setRange(xRange=(0, 50), yRange=(0, 50), padding=0)
    app.processEvents()
    for graphics, box in panes:
        def pixel(x, y):
            point = graphics.mapFromScene(box.mapViewToScene(QtCore.QPointF(x, y)))
            return graphics.viewport().grab().toImage().pixelColor(point)
        assert pixel(20, 20) == QtGui.QColor('white')
        assert pixel(5, 5) == QtGui.QColor('black')
    parent.close()


def test_visibility_session_round_trip_and_legacy(app, tmp_path, monkeypatch):
    from test_step1_preseg_run_ui import _window, _quiet
    from test_multiroi_roi_ui import _rois
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L
    from block01.utils import run_store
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
        hidden_id = w._roi_id(rois[1])
        page._roi_strip.visibility_changed.emit(1, False)
        monkeypatch.setattr(page, '_persist_step0_remap_config', lambda: True)
        handoffs = []
        page.step0_complete.connect(handoffs.append)
        page._save_and_continue()
        handoff = dict(handoffs[-1], opened_workspace=True)
        workspace = handoff['roi_dir']
        assert run_store.load_session(workspace)['roi_view']['hidden_region_ids'] == [hidden_id]
        for view, expected in [({'disabled_region_ids': [hidden_id]}, {hidden_id}),
                               ({'disabled_region_ids': [hidden_id], 'hidden_region_ids': []}, set()),
                               ({'hidden_region_ids': [hidden_id]}, {hidden_id})]:
            run_store.update_session(workspace, roi_view=view)
            w._on_step0_complete(handoff)
            assert w._disabled_region_ids == expected
            assert w._active_roi['name'] == 'A'
    finally:
        w.close()


@pytest.fixture
def intensity_case(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    page = w._step0
    tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16),
                     ome=True, metadata={'axes': 'CYX'})
    image = np.full((128, 128), 900, np.float32)
    image[:11, :11] = np.arange(121).reshape(11, 11) + 10
    image[:11, 20:31] = np.arange(121).reshape(11, 11) + 300
    page.install_tissue_lowres('CD3', page.tissue_dataset_token(), image)
    page.install_tissue_lowres('DAPI', page.tissue_dataset_token(), image + 1000)
    page._rebuild_channel_list()
    page._roi_model.adopt(rois=_rois()[:2], patches=[], full_wsi_mode=False)
    w._sync_step0_roi_blocks()
    calls = []
    sample = page._roi_intensity_samples
    def record(array, *args, **kwargs):
        calls.append((page.intensity_roi_key(), array))
        return sample(array, *args, **kwargs)
    monkeypatch.setattr(page, '_roi_intensity_samples', record)
    yield w, page, image, calls
    w.close()
    w.deleteLater()
    app.processEvents()


def test_closed_intensity_samples_nothing(app, intensity_case):
    w, page, image, calls = intensity_case
    page._roi_strip.buttons[1].click()
    page._roi_strip.buttons[0].click()
    assert calls == []
    w._display.show_intensity('CD3')
    app.processEvents()
    w._display.intensity_window().hide()
    calls.clear()
    page._roi_strip.buttons[1].click()
    page.wake_intensity_pixels('CD3')
    assert calls == []


def test_open_intensity_samples_only_inspected_channel(app, intensity_case):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    assert wb.active_channel() == 'CD3'
    calls.clear()
    page._roi_strip.buttons[1].click()
    assert not calls
    assert wb._raw['DAPI'] is None
    assert wb._histogram._data_range == pytest.approx((10, 408))
    calls.clear()
    page.wake_intensity_pixels('DAPI')
    assert not calls


def test_reopen_and_late_overview_use_latest_roi(app, intensity_case, monkeypatch):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    w._display.intensity_window().hide()
    page._roi_strip.buttons[1].click()
    calls.clear()
    page.wake_intensity_pixels('CD3')
    assert not calls
    w._display.show_intensity('CD3')
    app.processEvents()
    assert wb._histogram._data_range == pytest.approx((10, 408))
    original_lowres = page._slide_lowres_array
    pending = [True]
    def delayed(channel, **kwargs):
        if channel == 'CD3' and pending[0]:
            return None
        return original_lowres(channel, **kwargs)
    monkeypatch.setattr(page, '_slide_lowres_array', delayed)
    monkeypatch.setattr(page.display, 'ensure_lowres', lambda channels: None)
    page._roi_strip.buttons[0].click()
    page._roi_strip.buttons[1].click()
    assert wb._raw['CD3'] is not None
    pending[0] = False
    page.install_tissue_lowres('CD3', page.tissue_dataset_token(), image)
    page.wake_intensity_pixels('CD3')
    assert wb._histogram._data_range == pytest.approx((10, 408))
    assert calls and all(key == page.intensity_roi_key() for key, _ in calls[-1:])


def test_shared_title_windows_reset_and_dots_survive_focus(app, intensity_case):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    assert wb._inspector.title() == 'Intensity — Shared'
    assert w._display.intensity_window().windowTitle() == 'Intensity — Shared'
    wb._sp_min.setValue(20)
    wb._sp_max.setValue(110)
    before = page.display.state.mapping('CD3')
    row = page._channel_rows['CD3']['row_widget']
    dot = row.state_slot.property('state')
    page._roi_strip.buttons[1].click()
    assert page.display.state.mapping('CD3') == before
    assert row.state_slot.property('state') == dot
    assert wb._inspector.title() == 'Intensity — Shared'
    wb._btn_reset.click()
    from block01.core.display_mapping import seed_display_range
    assert wb._sp_min.value() == pytest.approx(seed_display_range(image)[0], abs=0.05)
    assert wb._sp_max.value() == pytest.approx(seed_display_range(image)[1], abs=0.05)
    page._roi_strip.visibility_changed.emit(0, False)
    page._roi_strip.visibility_changed.emit(1, False)
    assert not wb._inspector.isEnabled()
    assert not wb._btn_auto.isEnabled() and not wb._btn_reset.isEnabled()
    assert wb._roi_samples_hint.text() == 'Show an ROI first.'


def test_reopen_with_all_rois_hidden_clears_histogram(app, intensity_case):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    assert wb._histogram._data_range == pytest.approx((10, 408))
    w._display.intensity_window().hide()
    page._roi_strip.buttons[1].click()
    page._roi_strip.visibility_changed.emit(0, False)
    page._roi_strip.visibility_changed.emit(1, False)
    w._display.show_intensity('CD3')
    app.processEvents()
    assert wb._raw['CD3'] is None
    assert wb._histogram._data_range == pytest.approx((0, 1))
    assert wb._inspector.title() == 'Intensity — Shared'
    assert w._display.intensity_window().windowTitle() == 'Intensity — Shared'
    assert not wb._inspector.isEnabled()


def test_noncurrent_roi_visibility_preserves_histogram_zoom(app, intensity_case):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    histogram = page._cond_workbench._histogram
    view = histogram._plot.getPlotItem().getViewBox()
    view.setXRange(30, 60, padding=0)
    zoom = view.viewRange()[0]
    calls.clear()
    page._roi_strip.visibility_changed.emit(1, False)
    page._roi_strip.visibility_changed.emit(1, True)
    app.processEvents()
    assert calls == []
    assert view.viewRange()[0] == pytest.approx(zoom)
    assert histogram._data_range == pytest.approx((10, 408))


def test_reopen_after_deleting_last_roi_shows_whole_slide(app, intensity_case):
    w, page, image, calls = intensity_case
    from test_multiroi_roi_ui import _rois

    rois = _rois()[:2]
    page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
    page._on_rois_changed(rois)
    w._sync_step0_roi_blocks()
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    assert wb._histogram._data_range == pytest.approx((10, 408))
    w._display.intensity_window().close()
    navigator = page._ensure_tissue_navigator()
    navigator.show()
    app.processEvents()
    for index in (1, 0):
        page._roi_list.setCurrentRow(index)
        assert page._btn_del_roi.isEnabled()
        page._btn_del_roi.click()
        app.processEvents()
    assert page.intensity_roi_key() == 'full_wsi'
    w._display.show_intensity('CD3')
    app.processEvents()
    assert wb._inspector.title() == 'Intensity'
    assert w._display.intensity_window().windowTitle() == 'Intensity'
    assert wb._histogram._data_range == pytest.approx((10, 900))
    assert wb._btn_auto.isEnabled() and wb._btn_reset.isEnabled()


def test_step0_focus_defers_step1_viewer_until_entry(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois
    from test_step1_viewer_mount import _stack_factory
    from block01.ui.step1_viewer_host import Step1ViewerHost
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount

    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois, w._active_roi = rois, rois[0]
        w._sync_step0_roi_blocks()
        factory = _stack_factory([])
        host = Step1ViewerHost(stack_factory=lambda path, channel, table, parent:
                               factory(path, channel or 'DAPI', table, parent))
        mount = Step1WholeSlideMount(w, host=host, parent=w, gpu=False)
        w._step1_mount = mount
        assert mount.open('DAPI')
        calls = []
        original = mount.sync_source
        def record(reason='source'):
            calls.append((reason, w._active_roi))
            return original(reason)
        monkeypatch.setattr(mount, 'sync_source', record)
        w._set_step_active(0)
        for index in (1, 0, 1, 2):
            page._roi_strip.buttons[index].click()
        assert calls == []
        assert w._active_roi is rois[2]
        w._set_step_active(1)
        assert calls == [('handoff', rois[2])]
        assert mount.viewer.source_moved() is False
        w._set_step_active(0)
        page._roi_strip.buttons[0].click()
        w._set_step_active(1)
        calls.clear()
        w._set_step_active(0)
        page._roi_strip.buttons[1].click()
        page._roi_strip.buttons[0].click()
        assert calls == []
        w._set_step_active(1)
        assert w._active_roi is rois[0]
        assert mount.viewer.source_moved() is False
        w._set_step_active(0)
        calls.clear()
        page._roi_strip.buttons[2].click()
        page._roi_strip.visibility_changed.emit(2, False)
        assert w._active_roi is rois[0]
        assert calls == []
        w._set_step_active(1)
        assert calls == [('handoff', rois[0])]
        assert mount.viewer.source_moved() is False
        w._set_step_active(0)
        page._roi_strip.visibility_changed.emit(0, False)
        page._roi_strip.visibility_changed.emit(1, False)
        calls.clear()
        w._set_step_active(1)
        assert w._active_roi is None and not calls and mount._black_cover.isVisibleTo(host)
        w._set_step_active(0)
        page._roi_strip.visibility_changed.emit(1, True)
        assert w._active_roi is rois[1] and not calls
        w._set_step_active(1)
        assert calls == [('handoff', rois[1])]
        assert mount.viewer.source_moved() is False
    finally:
        w.close()
        app.processEvents()


@pytest.mark.parametrize("scenario", ["roi", "colour", "dataset"])
def test_hidden_montage_requests_and_reentry_pixels(app, monkeypatch, scenario, tmp_path):
    import numpy as np
    import test_step1_viewer_mount as tm
    from block01.ui.main_window import MainWindow
    from block01.ui.step0.roi_context_model import Patch
    from block01.ui.step1_presegmentation.montage_supply import MontageSupply
    from test_multiroi_roi_ui import _rois

    w = MainWindow()
    w._step1_session_timer.blockSignals(True)
    page = w._step0
    rois = _rois()
    patches = [Patch((1, 8, 1, 8), 1), Patch((1, 8, 22, 29), 2)]
    page.nucleus_channel = 'DAPI'
    page.overview.full_h = page.overview.full_w = 2048
    page.overview.set_rois_and_patches(rois, patches, full_wsi_mode=False)
    page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
    w._rois, w._active_roi = rois, rois[0]
    w._roi_slide_id = 'synthetic'
    import json
    config = tmp_path / 'correction_config.json'
    rois_file = tmp_path / 'roi_config.json'
    manifest = tmp_path / 'step0_roi_result.json'
    config.write_text(json.dumps({'channel_decisions': {}}))
    rois_file.write_text(json.dumps([]))
    manifest.write_text(json.dumps({'correction_config_path': str(config), 'roi_config_path': str(rois_file)}))
    w.step0_output = {'patches': patches, 'step0_manifest_path': str(manifest)}
    w._sync_step0_roi_blocks()
    w._on_rois_changed(rois)
    w._on_patches(patches)
    w._step1_context_ready = True
    original_raw = tm._RawPyramid
    class Second(original_raw):
        def source_identity(self):
            from block01.viewer.tile_types import SourceIdentity
            return SourceIdentity(dataset_path='/x/second.ome.tif', dataset_fingerprint='2:2', stage='raw')
        def read_region(self, *args, **kwargs):
            data, offset = super().read_region(*args, **kwargs)
            return data * .25, offset
    def factory(path, channel, table, parent):
        monkeypatch.setattr(tm, '_RawPyramid', Second if 'second' in path else original_raw)
        return tm._stack_factory([])(path, channel or 'DAPI', table, parent)
    host = tm.Step1ViewerHost(stack_factory=factory)
    mount = tm.Step1WholeSlideMount(w, host=host, parent=w, gpu=False)
    w._step1_mount = mount
    mount.install(w.viewer_tab.layout(), w.prev_gv)
    w.loader = SimpleNamespace(ch_map={'DAPI': 0}, read_region=lambda ch, y0, y1, x0, x1, **kw:
                               np.zeros((y1-y0, x1-x0), np.uint16), filepath='/x/c4.ome.tif',
                               shape=(2048, 2048), channel_names=lambda: list(tm.CHANNELS))
    state, domain = w._display.state, w._display.fusion
    def configure(identity):
        state.bind(identity, install={'order': tm.CHANNELS})
        domain.prepare_restore(identity, {'groups': {}, 'nucleus': {'channel': 'DAPI', 'weight': 1.0}, 'enabled': ['DAPI']})
        domain.commit_restore('fixture')
        with state.using_scope(tm.STEP1_SCOPE):
            state.set_display_visible('DAPI', True)
            state.set_color('DAPI', '#0000ff')
            state.set_mapping('DAPI', 0, 500, 1)
            state.set_selected_channel('DAPI')
    configure(tm._identity())
    view = w._preseg_montage
    painted, requests = [], []
    original_paint = pg.ImageItem.paint
    def paint(item, *args):
        result = original_paint(item, *args)
        if any(item is image for image in view._images) and item.image is not None and item.qimage is not None:
            painted.append((view.bboxes(), item.qimage.pixelColor(3, 3).getRgb()))
        return result
    monkeypatch.setattr(pg.ImageItem, 'paint', paint)
    original_request = MontageSupply.request
    def request(supply, *args, **kwargs):
        requests.append(w._current_step)
        return original_request(supply, *args, **kwargs)
    monkeypatch.setattr(MontageSupply, 'request', request)
    def wait():
        loop = QtCore.QEventLoop()
        QtCore.QTimer.singleShot(150, loop.quit)
        loop.exec()
    try:
        w.resize(1200, 800)
        w.show()
        w._step1_session_timer.stop()
        w._go_to_step1()
        wait()
        w.right_tabs.setCurrentIndex(w._montage_tab_index)
        wait()
        assert painted and any(pixel[2] > 0 for boxes, pixel in painted)
        old_pixel = next(pixel for boxes, pixel in painted if pixel[2] > 0)
        w._go_to_step0()
        wait()
        requests.clear()
        if scenario == 'dataset':
            identity = tm.DatasetIdentity(path='/x/second.ome.tif', fingerprint='2:2')
            loader = SimpleNamespace(**dict(vars(w.loader), filepath=identity.path))
            state.bind(identity, install={'order': tm.CHANNELS})
            page.dataset_committed.emit({'gen': w._dataset_gen_seen + 1, 'ome_path': identity.path})
            configure(identity)
            rois = [rois[1], rois[0], rois[2]]
            page.overview.set_rois_and_patches(rois, patches, full_wsi_mode=False)
            page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
            def handoff(*args, **kwargs):
                w._rois, w._active_roi = rois, rois[0]
                w._roi_slide_id = 'second'
                w.step0_output['patches'] = patches
                w._on_rois_changed(rois)
                w._on_patches(w._workspace_patches(patches))
                w._step1_sync_whole_slide_source('handoff')
                w._step0_active_roi_id = w._roi_id(w._active_roi)
                w._sync_step0_roi_blocks()
                return True
            monkeypatch.setattr(w, '_load_step0_roi_result', handoff)
            w._on_step0_complete(dict(channel_remap_config_hash='second', opened_workspace=True,
                                      step0_manifest_path=str(manifest),
                                      loader=loader, ome_tiff_path=identity.path))
            wait()
            page._roi_strip.buttons[1].click()
        else:
            page._roi_strip.buttons[1].click()
            if scenario == 'colour':
                page._cond_workbench.channel_color_changed.emit('DAPI', '#00ff00')
                page._roi_strip.buttons[0].click()
        wait()
        assert requests == []
        painted.clear()
        w._go_to_step1()
        wait()
        assert painted
        assert all(boxes == [tuple(p) for p in patches] for boxes, pixel in painted)
        visible = [image.qimage.pixelColor(3, 3).getRgb() for image in view._images if image.qimage is not None]
        visible = [pixel for pixel in visible if pixel[3] and any(pixel[:3])]
        assert visible
        visible += [pixel for boxes, pixel in painted if pixel[3] and any(pixel[:3])]     # every frame
        if scenario == 'colour':
            assert all(pixel[1] > 0 and pixel[2] == 0 for pixel in visible), visible
        elif scenario == 'dataset':
            assert all(pixel != old_pixel and 0 < pixel[2] < old_pixel[2] for pixel in visible)
    finally:
        w._close_montage_supply()
        mount.close()
        w.close()
        app.processEvents()


def test_union_counts_overlap_once_and_keeps_polygon_rules(app, intensity_case):
    import numpy as np
    _, page, image, _ = intensity_case
    a = {'bbox_fullres': [0, 10, 0, 10]}
    b = {'bbox_fullres': [0, 10, 5, 15]}
    first = page._roi_intensity_samples(image, a)
    second = page._roi_intensity_samples(image, b)
    union = page._roi_intensity_samples(image, [a, b])
    assert first.size == second.size == 100
    assert union.size == 150
    np.testing.assert_array_equal(union, image[:10, :15].reshape(1, -1))


def test_union_auto_focus_and_hidden(app, intensity_case):
    import numpy as np
    from block01.core.channel_remap import compute_qupath_auto_minmax
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    expected = compute_qupath_auto_minmax(np.concatenate((image[:10, :10].ravel(), image[:10, 20:30].ravel())), saturation=wb._auto_saturation, exclude_zero=False)
    view = wb._histogram._plot.getPlotItem().getViewBox()
    view.setXRange(30, 60, padding=0)
    zoom = view.viewRange()[0]
    calls.clear()
    for i in (0, 1):
        page._roi_strip.buttons[i].click()
        wb._btn_auto.click()
        assert (wb._sp_min.value(), wb._sp_max.value()) == pytest.approx(expected, abs=0.05)
    view.setXRange(30, 60, padding=0)
    zoom = view.viewRange()[0]
    page._roi_strip.buttons[0].click()
    page._roi_strip.visibility_changed.emit(1, False)
    page._roi_strip.visibility_changed.emit(1, True)
    assert not calls
    assert view.viewRange()[0] == pytest.approx(zoom)
    page._roi_strip.visibility_changed.emit(0, False)
    page._roi_strip.visibility_changed.emit(1, False)
    assert not wb._inspector.isEnabled()
    page._roi_strip.visibility_changed.emit(0, True)
    assert wb._inspector.isEnabled()
    wb._btn_auto.click()
    assert (wb._sp_min.value(), wb._sp_max.value()) == pytest.approx(expected, abs=0.05)


@pytest.mark.parametrize('closed', [False, True])
def test_union_updates_on_region_changes_without_changing_window(app, intensity_case, closed):
    from test_multiroi_roi_ui import _rois
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    wb._sp_min.setValue(20)
    wb._sp_max.setValue(110)
    wb._sp_gamma.setValue(1.7)
    before = page.display.state.mapping('CD3')
    if closed:
        w._display.intensity_window().hide()
    rois = _rois()[:2]
    for regions, extent in ((rois[:1], (10, 118)), (rois, (10, 408)),
                            ([rois[0], dict(rois[1], bbox_fullres=[0, 10, 40, 50], polygon_fullres=[[40, 0], [50, 0], [50, 10], [40, 10]])], (10, 900))):
        calls.clear()
        page._roi_model.adopt(rois=regions, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert page.display.state.mapping('CD3') == before
        assert wb._sp_gamma.value() == pytest.approx(1.7)
        if closed:
            assert not calls
            w._display.show_intensity('CD3')
            app.processEvents()
        assert wb._histogram._data_range == pytest.approx(extent)
        if closed:
            w._display.intensity_window().hide()


def test_roi_metadata_changes_keep_histogram_zoom(app, intensity_case, monkeypatch):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    view = page._cond_workbench._histogram._plot.getPlotItem().getViewBox()
    view.setXRange(30, 60, padding=0)
    zoom = view.viewRange()[0]
    calls.clear()
    panel = page.overview
    panel.full_wsi_mode = False
    panel.set_rois_and_patches(page._roi_model.rois, [])
    calls.clear()
    assert panel.add_patch_rect(2, 8, 2, 8) is not None
    assert panel._rois[0]['patch_indices'] == [0]
    from block01.qt.QtWidgets import QInputDialog
    monkeypatch.setattr(QInputDialog, 'getText', lambda *args, **kwargs: ('Renamed', True))
    page._roi_selected_idx = 0
    page._rename_selected_roi()
    assert panel._rois[0]['name'] == 'Renamed'
    assert not calls
    assert view.viewRange()[0] == pytest.approx(zoom)


def test_inplace_polygon_edit_updates_histogram(app, intensity_case):
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    rois = page._roi_model.rois
    for point in rois[1]['polygon_fullres']:
        point[0] += 20
    calls.clear()
    w._sync_step0_roi_blocks()
    assert calls
    assert page._cond_workbench._histogram._data_range == pytest.approx((10, 900))


def test_late_pixels_use_latest_union(app, intensity_case, monkeypatch):
    from test_multiroi_roi_ui import _rois
    w, page, image, calls = intensity_case
    w._display.show_intensity('CD3')
    app.processEvents()
    wb = page._cond_workbench
    original = page._slide_lowres_array
    pending = [True]
    def delayed(channel, **kwargs):
        if channel == 'CD3' and pending[0]:
            return None
        return original(channel, **kwargs)
    monkeypatch.setattr(page, '_slide_lowres_array', delayed)
    monkeypatch.setattr(page.display, 'ensure_lowres', lambda channels: None)
    page._roi_model.adopt(rois=_rois()[:1], patches=[], full_wsi_mode=False)
    w._sync_step0_roi_blocks()
    page._roi_model.adopt(rois=_rois()[:2], patches=[], full_wsi_mode=False)
    w._sync_step0_roi_blocks()
    assert wb._raw['CD3'] is None
    pending[0] = False
    page.wake_intensity_pixels('CD3')
    assert wb._histogram._data_range == pytest.approx((10, 408))
