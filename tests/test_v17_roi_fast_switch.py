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
        w._all_patches = patches[:1]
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
