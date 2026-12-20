"""B1 ROI gestures on synthetic ROIs."""
import pytest
from block01.qt import QtTest, QtWidgets
from block01.qt.QtCore import Qt
from block01.ui.roi_strip import RoiStrip


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])



def test_fx_roi_click_latency(app, tmp_path, monkeypatch):
    import time
    import numpy as np
    import tifffile
    from block01.core.regions import document as D
    from test_step1_preseg_run_ui import _window
    from test_tma_f3_page import env as regions_env
    fixture = regions_env.__wrapped__(tmp_path, monkeypatch)
    ctx, _ = next(fixture)
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        names = ['DAPI', 'CD3'] + [f'C{i}' for i in range(55)]
        page.loader.ch_map = {name: i for i, name in enumerate(names)}
        page.loader.channel_names = lambda: names
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        for name in names:
            page.install_tissue_lowres(name, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = []
        for y in (0, 64):
            for x in (0, 64):
                rois.append({'name': f'R{len(rois) + 1}', 'bbox_fullres': [y, y + 60, x, x + 60],
                             'polygon_fullres': [[x, y], [x + 60, y], [x + 60, y + 60], [x, y + 60]]})
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        parents = [dict(bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]
        regions = w._regions
        regions.set_context(dict(ctx, full_wsi=False, parent=parents[0], parents=parents))
        candidates = []
        for r in rois:
            y, _, x, _ = r['bbox_fullres']
            for dy in (12, 27, 42):
                for dx in (18, 42):
                    candidates.append({'candidate_id': len(candidates) + 1, 'cy': y + dy, 'cx': x + dx,
                                       'radius': 4, 'area': 50})
        regions.edit(D.append_candidates, {'slide_id': ctx['slide_id'], 'version': 1,
                     'core_diameter_px': 8, 'candidates': candidates}, parents)
        assert len(regions.holder.d['cores']) == 24
        w.show()
        w._current_step = 0
        w._stack.setCurrentWidget(page)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        w._display.show_intensity('CD3')
        w._display.intensity_window().hide()
        app.processEvents()

        def measure(strip):
            values = []
            for i in range(36):
                start = time.perf_counter()
                QtTest.QTest.mouseClick(strip.buttons[(i + 1) % 4], Qt.LeftButton)
                elapsed = (time.perf_counter() - start) * 1000
                if i >= 4:
                    values.append(elapsed)
            return float(np.median(values)), float(np.percentile(values, 95))

        step0 = measure(page._roi_strip)
        w._current_step = w.REGIONS_STEP
        w._stack.setCurrentWidget(regions)
        assert w._regions_view.follow(w.REGIONS_STEP, w.REGIONS_STEP)
        assert w._regions_view.mount.host.stack is not None
        from block01.ui.step1_viewer_mount import BACKEND_CPU_FALLBACK
        assert w._regions_view.mount.backend == BACKEND_CPU_FALLBACK
        regions.frame.left_tabs.setCurrentWidget(regions.cores)
        app.processEvents()
        probe_calls, item_calls = [], []
        original_probe, original_items = regions.cores._scope_probe, regions.view.set_items
        def count_probe(*args, **kwargs):
            probe_calls.append(1)
            return original_probe(*args, **kwargs)
        def count_items(*args, **kwargs):
            item_calls.append(1)
            return original_items(*args, **kwargs)
        monkeypatch.setattr(regions.cores, '_scope_probe', count_probe)
        monkeypatch.setattr(regions.view, 'set_items', count_items)
        QtTest.QTest.mouseClick(regions._roi_strip.buttons[1], Qt.LeftButton)
        QtTest.QTest.mouseClick(regions._roi_strip.buttons[2], Qt.LeftButton)
        assert not probe_calls and not item_calls
        regional = measure(regions._roi_strip)
        print(f'FX latency ms: Step0 median={step0[0]:.2f} p95={step0[1]:.2f}; '
              f'Regions median={regional[0]:.2f} p95={regional[1]:.2f}')
        assert step0[1] < 40
        assert regional[1] < 30
    finally:
        w.close()
        fixture.close()


@pytest.mark.parametrize("count", [0, 1, 3, 8])
def test_strip_rows_and_mouse_events(app, count):
    rois = [{"name": f"ROI {i + 1}", "color": "#61afef"} for i in range(count)]
    strip = RoiStrip()
    strip.rebuild(rois, [True] * count, [])
    strip.resize(600, 30)
    strip.show()
    app.processEvents()
    assert len(strip.buttons) == min(count, 7)
    assert len(strip.menu_actions) == count
    if count:
        seen = []
        strip.clicked.connect(lambda index, shift: seen.append((index, shift)))
        QtTest.QTest.mouseClick(strip.buttons[0], Qt.LeftButton)
        QtTest.QTest.mouseClick(strip.buttons[0], Qt.LeftButton, Qt.ShiftModifier)
        assert seen == [(0, False), (0, True)]
        assert strip.menu_actions[-1].text().endswith("Shown")
        doubles = []
        strip.double_clicked.connect(doubles.append)
        QtTest.QTest.mouseDClick(strip.buttons[0], Qt.LeftButton)
        assert doubles == [0]
        strip.menu.popup(strip.mapToGlobal(strip.rect().bottomLeft()))
        app.processEvents()
        QtTest.QTest.mouseClick(strip.menu, Qt.LeftButton, Qt.ShiftModifier,
                                strip.menu.actionGeometry(strip.menu_actions[-1]).center())
        assert seen[-1] == (count - 1, True)
        strip.menu.popup(strip.mapToGlobal(strip.rect().bottomLeft()))
        app.processEvents()
        QtTest.QTest.mouseClick(strip.menu, Qt.RightButton, Qt.NoModifier,
                                strip.menu.actionGeometry(strip.menu_actions[-1]).center())
        assert [a.text() for a in strip._context_menu.actions()] == ["Hide"]
        strip._context_menu.close()
        QtTest.QTest.mouseClick(strip.buttons[0], Qt.RightButton)
        app.processEvents()
        assert [a.text() for a in strip._context_menu.actions()] == ["Hide"]
        strip._context_menu.close()
    else:
        assert strip.menu_button.text() == "Full slide"
        assert not strip.menu_button.isEnabled()
    strip.close()


def test_shared_state_through_real_blocks(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = [{"name": str(i), "bbox_fullres": [0, 10, i * 20, i * 20 + 10],
                 "polygon_fullres": [[i * 20, 0], [i * 20 + 10, 0], [i * 20 + 10, 10], [i * 20, 10]],
                 "color": "#61afef"} for i in range(3)]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        w._refresh_roi_strip()
        assert page.overview._roi_artists[0][0].opts['pen'].style() == Qt.SolidLine
        assert page.overview._roi_artists[0][0].opts['fillBrush'].color().alpha() > 0
        manifest = tmp_path / "full" / "step0" / "step0_roi_result.json"
        before = manifest.read_bytes()
        w.show()
        app.processEvents()
        ids = [w._roi_id(r) for r in rois]
        assert not w._active_region_ids
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert w._active_region_ids == ids[:1]
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton, Qt.ShiftModifier)
        assert w._active_region_ids == ids[:2]
        assert len(page.overview._v2_roi_outline.selected) == 2
        assert w._roi_strip.menu_actions[1].text().endswith("Active")
        assert w._regions._roi_strip.menu_actions[0].text().endswith("Active")
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.RightButton)
        menu = page._roi_strip._context_menu
        menu.actions()[0].trigger()
        assert w._active_region_ids == ids[:1]
        assert ids[1] in w._disabled_region_ids
        hidden = page.overview._roi_artists[1][0]
        assert hidden.opts['pen'].style() == Qt.DashLine
        assert hidden.opts['pen'].color().name() == rois[1]['color']
        assert hidden.opts['fillBrush'] is None
        assert hidden.opts['fillLevel'] is None
        assert page.overview._roi_artists[0][0].opts['pen'].style() == Qt.SolidLine
        assert len(page.overview._v2_roi_outline.selected) == 1
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton, Qt.ShiftModifier)
        assert w._active_region_ids == ids[:1]
        QtTest.QTest.mouseDClick(page._roi_strip.buttons[2], Qt.LeftButton)
        assert w._active_region_ids == [ids[2]]
        assert manifest.read_bytes() == before
    finally:
        w.close()


def test_workspace_reopens_active_and_hidden(app, tmp_path, monkeypatch):
    import json
    from test_step1_preseg_run_ui import _window, _quiet
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    try:
        page = w._step0
        slide = _write_slide(tmp_path / 'synthetic.ome.tif', shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path = slide
        page.output_dir = str(tmp_path / 'project')
        page.nucleus_channel = 'DAPI'
        page._channel_order = ['DAPI', 'CD3', 'CD8']
        page._analysis_region_mode = 'roi'
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        rois = [{"name": str(i), "bbox_fullres": [0, 10, i * 20, i * 20 + 10],
                 "polygon_fullres": [[i * 20, 0], [i * 20 + 10, 0], [i * 20 + 10, 10], [i * 20, 10]],
                 "color": "#61afef"} for i in range(3)]
        page.overview.set_rois_and_patches(rois, [], False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._roi_slide_id = ''
        w._sync_step0_roi_blocks()
        ids = [w._roi_id(r) for r in rois]
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton, Qt.ShiftModifier)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[2], Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        monkeypatch.setattr(page, '_persist_step0_remap_config', lambda: True)
        handoffs = []
        page.step0_complete.connect(handoffs.append)
        QtTest.QTest.mouseClick(page._btn_continue, Qt.LeftButton)
        app.processEvents()
        assert handoffs
        with open(page._roi_context['roi_dir'] + '/session.json') as f:
            view = json.load(f)['roi_view']
        assert view['active_region_ids'] == ids[:2]
        assert view['disabled_region_ids'] == [ids[2]]
        from block01.utils import run_store
        run_store.update_session(page._roi_context['roi_dir'], roi_view={
            'active_region_ids': ids[:2] + ['stale-id'],
            'disabled_region_ids': [ids[2], 'stale-id']})
        w._on_step0_complete(dict(handoffs[-1], opened_workspace=True))
        assert w._active_region_ids == ids[:2]
        assert w._disabled_region_ids == {ids[2]}
    finally:
        w.close()


def test_runs_keep_shown_rois_and_refuse_all_hidden(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window, _quiet
    from block01.ui import main_window as mw
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    workers, warnings = [], []
    class Worker:
        def __init__(self, **kwargs):
            workers.append(kwargs)
    monkeypatch.setattr(mw, 'FullFusionWorker', Worker)
    monkeypatch.setattr(mw.QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(type(w), '_start_fusion_worker', lambda *args, **kwargs: None)
    w._fusion_settings_dirty = lambda: False
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = [{"name": str(i), "bbox_fullres": [0, 10, i * 20, i * 20 + 10],
                 "polygon_fullres": [[i * 20, 0], [i * 20 + 10, 0], [i * 20 + 10, 10], [i * 20, 10]],
                 "color": "#61afef"} for i in range(3)]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        w._refresh_roi_strip()
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert not w._active_region_ids
        w._update_fusion_settings_state()
        assert w.btn_save.isEnabled()
        QtTest.QTest.mouseClick(w.btn_save, Qt.LeftButton)
        assert workers and workers[-1]['rois'] == rois
        for button in page._roi_strip.buttons:
            QtTest.QTest.mouseClick(button, Qt.RightButton)
            page._roi_strip._context_menu.actions()[0].trigger()
        QtTest.QTest.mouseClick(w.btn_save, Qt.LeftButton)
        assert len(workers) == 1
        assert warnings[-1] == 'All ROIs are hidden'
    finally:
        w.close()


def test_unadjusted_window_survives_switch_and_zero_active(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        for channel in ('DAPI', 'CD3'):
            page.install_tissue_lowres(channel, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = [{"name": str(i), "bbox_fullres": [0, 10, i * 20, i * 20 + 10],
                 "polygon_fullres": [[i * 20, 0], [i * 20 + 10, 0], [i * 20 + 10, 10], [i * 20, 10]],
                 "color": "#61afef"} for i in range(2)]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page._analysis_region_mode = 'roi'
        w._sync_step0_roi_blocks()
        w._display.show_intensity('CD3')
        before = w._display.state.mapping('CD3')
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert w._display.state.mapping('CD3') == before
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton)
        assert w._display.state.mapping('CD3') == before
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton)
        assert not w._active_region_ids
        assert page.intensity_roi_key() is None
        assert w._display.state.mapping('CD3') == before
        assert not page._cond_workbench._inspector.isEnabled()
        assert page._cond_workbench._inspector.toolTip() == 'Activate an ROI first.'
        assert page._cond_workbench._roi_samples_hint.text() == 'Activate an ROI first.'
        page.apply_intensity_policy(True)
        assert page._cond_workbench._inspector.toolTip() == 'Activate an ROI first.'
    finally:
        w.close()


def test_patch_edit_controls_follow_active_state(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch, n_patches=1)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        roi = {"name": "ROI", "bbox_fullres": [0, 60, 0, 60],
               "polygon_fullres": [[0, 0], [60, 0], [60, 60], [0, 60]], "color": "#61afef"}
        page._roi_model.adopt(rois=[roi], patches=page._roi_model.patches, full_wsi_mode=False)
        w._rois = [roi]
        w._sync_step0_roi_blocks()
        panel = w._preseg_patches
        assert panel._btn_random.isEnabled()
        assert all(tile.property('roi_rename_connected') is None for tile in panel.tiles())
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert not w._active_region_ids
        assert panel._btn_random.isEnabled()
    finally:
        w.close()


def test_hidden_roi_keeps_patch_style(app):
    from block01.ui.step0.overview_panel import OverviewPanel
    from test_overview_camera_ownership import _Loader
    from block01.ui.step0.roi_context_model import Patch
    panel = OverviewPanel(_Loader(), "DAPI", lazy=True)
    roi = {'name': 'ROI', 'color': '#c678dd',
           'polygon_fullres': [[0, 0], [100, 0], [100, 100], [0, 100]]}
    patch = Patch((10, 30, 10, 30), pid=1)
    try:
        panel.set_rois_and_patches([roi], [patch])
        before = panel._patch_artists[0][0]
        pen, brush = before.pen(), before.brush()
        panel.set_rois_and_patches([roi], [patch], hidden_indices={0})
        after = panel._patch_artists[0][0]
        assert after.pen() == pen
        assert after.brush() == brush
    finally:
        panel.close()


def test_drag_off_release_does_nothing(app):
    from block01.qt.QtCore import QPoint
    strip = RoiStrip()
    strip.rebuild([{'name': 'A'}], [True], [])
    strip.show()
    app.processEvents()
    seen = []
    strip.clicked.connect(lambda *args: seen.append(args))
    button = strip.buttons[0]
    for mouse in (Qt.LeftButton, Qt.RightButton):
        QtTest.QTest.mousePress(button, mouse, pos=button.rect().center())
        QtTest.QTest.mouseRelease(button, mouse, pos=QPoint(button.width() + 10, button.height() + 10))
    assert not seen
    assert not getattr(strip, '_context_menu', None)
    strip.close()


def test_navigator_step1_policy_is_read_only(app, tmp_path, monkeypatch):
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    calls = []
    monkeypatch.setattr(w._display, 'show_navigator', lambda *args, **kwargs: calls.append(kwargs))
    try:
        w._show_tissue_navigator()
        assert calls == [{'roi_policy': 'read_only', 'patch_editable': True}]
    finally:
        w.close()


def test_click_camera_and_double_click_new_viewer(app, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        roi = {'name': 'A', 'bbox_fullres': [10, 30, 20, 50],
               'polygon_fullres': [[20, 10], [50, 10], [50, 30], [20, 30]]}
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._rois = [roi]
        w._sync_step0_roi_blocks()
        landed = []
        mount = SimpleNamespace(host=SimpleNamespace(stack=object()), show_patch=landed.append)
        monkeypatch.setattr(w, '_set_edit_roi', lambda chosen: (setattr(w, '_active_roi', chosen), setattr(w, '_step1_mount', mount)))
        w._current_step = 1
        w._active_roi = None
        w._step1_mount = None
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert landed == []
        w._active_roi = None
        w._step1_mount = None
        QtTest.QTest.mouseDClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert landed == [roi['bbox_fullres']]
    finally:
        w._step1_mount = None
        w.close()


def test_all_hidden_regions_and_show_restores_focus(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    from test_tma_f3_page import env as regions_env
    fixture = regions_env.__wrapped__(tmp_path, monkeypatch)
    ctx, _ = next(fixture)
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        roi = {'name': 'A', 'bbox_fullres': [0, 10, 0, 10],
               'polygon_fullres': [[0, 0], [10, 0], [10, 10], [0, 10]]}
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._rois = [roi]
        w._sync_step0_roi_blocks()
        w._active_roi = roi
        parent = {'id': 'original', 'bbox_fullres': [0, 10, 0, 10], 'polygon_fullres': None}
        w._regions.set_context(dict(ctx, parent=parent, parents=[parent], full_wsi=False))
        w._current_step = w.REGIONS_STEP
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        assert w._regions.ctx['full_wsi'] is False
        assert w._regions.ctx['parent'] == parent
        assert w._regions.cores.isEnabled()
        assert w._regions.cores.btn_find.isEnabled()
        assert not w._regions.cores.table.isEnabled()
        assert not w._regions.exclusions.isEnabled()
        assert not w._regions.btn_save.isEnabled()
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        assert w._active_roi is roi
        assert w._regions.cores.isEnabled()
    finally:
        w.close()
        fixture.close()


def test_step0_double_click_fits_entire_roi_in_full_image(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    from test_step0_compare_tiles import _page
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    viewer_page = _page(app)
    page = w._step0
    old_tab = page._explore_tab
    try:
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        roi = {'name': 'Tall', 'bbox_fullres': [500, 1500, 500, 700],
               'polygon_fullres': [[500, 500], [700, 500], [700, 1500], [500, 1500]]}
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._rois = [roi]
        w._sync_step0_roi_blocks()
        page._explore_tab = viewer_page._explore_tab
        w._current_step = 0
        QtTest.QTest.mouseDClick(page._roi_strip.buttons[0], Qt.LeftButton)
        (x0, x1), (y0, y1) = viewer_page._explore_tab.stack.controller.view_box.viewRange()
        assert x0 <= 500 and x1 >= 700 and y0 <= 500 and y1 >= 1500
    finally:
        page._explore_tab = old_tab
        viewer_page.close()
        w.close()


def test_regions_lock_survives_refresh_and_context_switch(app, tmp_path, monkeypatch):
    from test_tma_f3_page import _page, _slide
    from block01.core import provenance
    import json
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project_manifest.json').write_text(json.dumps({'version': 1, 'project_schema_version': 2}))
    slide = _slide(tmp_path / 'synthetic.ome.tif')
    ws = project / 'roi'
    ws.mkdir()
    (ws / 'roi_manifest.json').write_text('{}')
    ctx = {'workspace_dir': str(ws), 'project_dir': str(project), 'slide_path': slide,
           'slide_id': provenance.ensure_raw_slide(str(project), slide), 'shape': (900, 700),
           'pixel_um': (0.5, 0.5), 'workspace_id': 'roi', 'handoff_path': '/h.json',
           'handoff_sha256': 'ab' * 32, 'full_wsi': False, 'channel_names': ['DAPI', 'CD8'],
           'parent': {'bbox_fullres': [0, 900, 0, 700]}}
    ws2 = project / 'another_roi'
    ws2.mkdir()
    (ws2 / 'roi_manifest.json').write_text('{}')
    page = _page(app, (ctx, ''), monkeypatch, find=False)
    try:
        page.frame.left_tabs.setCurrentWidget(page.cores)
        # Draw a mask with the existing viewer tool, then leave both undo and redo history.
        action = next(a for a in page.family_buttons['Mask'].menu().actions() if a.data() == 'circle')
        action.trigger()
        from test_tma_f3_page import _drag
        _drag(page, (100, 100), (160, 160))
        assert page.btn_undo.isEnabled()
        page.btn_undo.click()
        assert page.btn_redo.isEnabled()
        page.refresh_roi_scope(None)
        page.frame.left_tabs.setCurrentIndex(0)
        page.refresh()
        assert not page.btn_redo.isEnabled()
        page.btn_redo.click()
        QtTest.QTest.keyClick(page, Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        assert page.holder.can_redo
        page.refresh_roi_scope(ctx['parent'])
        page.btn_redo.click()
        before = (len(page.holder.d['pieces']), len(page.holder.d['exclusions']))
        assert sum(before) > 0
        page.refresh_roi_scope(None)
        page.frame.left_tabs.setCurrentIndex(0)
        page.refresh()
        assert not page.btn_undo.isEnabled() and not page.btn_redo.isEnabled()
        assert all(not b.isEnabled() for b in page.family_buttons.values())
        page.btn_undo.click()
        QtTest.QTest.keyClick(page, Qt.Key_Z, Qt.ControlModifier)
        assert (len(page.holder.d['pieces']), len(page.holder.d['exclusions'])) == before
        for new_context in (dict(ctx, workspace_dir=str(ws2), workspace_id='another_roi'),
                            dict(ctx, full_wsi=True, parent=None, workspace_id='full')):
            page.set_context(new_context)
            assert page.cores.isEnabled() and page.exclusions.isEnabled()
            assert page.family_buttons['Select'].isEnabled()
            assert page.family_buttons['Mask'].isEnabled()
            page.frame.left_tabs.setCurrentWidget(page.cores)
            action.trigger()
            _drag(page, (200, 200), (260, 260))
            assert page.btn_undo.isEnabled()
            page.refresh_roi_scope(None)
    finally:
        page.shutdown()
        page.close()


def test_fx_focus_keeps_camera_and_navigator(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()[:2]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        panel = page.overview
        camera = panel.vb.viewRange()
        artists = [entry[0] for entry in panel._roi_artists]
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton)
        assert panel.vb.viewRange() == camera
        assert [entry[0] for entry in panel._roi_artists] == artists
        assert len(panel._v2_roi_outline.selected) == 1
    finally:
        w.close()


def test_fx_focus_preserves_regions_undo(app, tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.core.regions import document as D
    from test_step1_preseg_run_ui import _window
    from test_tma_f3_page import env as regions_env
    from test_multiroi_roi_ui import _rois
    fixture = regions_env.__wrapped__(tmp_path, monkeypatch)
    ctx, _ = next(fixture)
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()[:2]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        parents = [dict(bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]
        regions = w._regions
        regions.set_context(dict(ctx, full_wsi=False, parent=parents[0], parents=parents))
        w._current_step = w.REGIONS_STEP
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        regions.edit(D.add_exclusion, [[1, 1], [8, 1], [8, 8], [1, 8]], [])
        assert regions.holder.can_undo
        QtTest.QTest.mouseClick(page._roi_strip.buttons[1], Qt.LeftButton)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.LeftButton)
        assert regions.holder.can_undo
        regions.btn_undo.click()
        assert not regions.holder.d['exclusions']
    finally:
        w.close()
        fixture.close()
