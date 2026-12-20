"""M2a ROI switches, editing selection and workspace persistence."""
from types import SimpleNamespace
import json
import pytest
from block01.qt import QtWidgets
from block01.ui.roi_strip import RoiStrip
from block01.ui.patch_strip import STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_SPACING
from block01.ui.main_window import MainWindow
from block01.core.project_identity import region_id_of_roi


@pytest.fixture(scope='module')
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def rois():
    return [dict(name=name, bbox_fullres=[i*20, i*20+10, 0, 10])
            for i, name in enumerate('ABC')]


def test_strip_controls_and_style(app, rois):
    strip = RoiStrip()
    strip.rebuild(rois, [True, False, True], 0)
    seen = []
    strip.chosen.connect(seen.append)
    strip.buttons[1].click()
    assert seen == [1]
    strip.buttons[2].click()
    assert seen == [1, 2]
    assert all(not b.isCheckable() for b in strip.buttons)
    assert strip.layout().spacing() == STEP1_PATCH_BTN_SPACING
    assert all(b.height() == STEP1_PATCH_BTN_H for b in strip.buttons)
    strip.rebuild(rois[:1], [True], 0)
    assert strip.menu_button.isEnabled()
    strip.rebuild([], [], -1)
    assert not strip.menu_button.isEnabled()


def test_switches_persist_and_follow_order(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window
    import numpy as np
    import tifffile
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        tifffile.imwrite(w._step0.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        for r in rois:
            y0, y1, x0, x1 = r['bbox_fullres']
            r['polygon_display'] = r['polygon_fullres'] = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        w._step0._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        workspace = tmp_path / 'roi_workspace'
        workspace.mkdir()
        (workspace / 'roi_manifest.json').write_text('{}')
        w._rm_roi_dir = lambda: str(workspace)
        w._step0._roi_context = {'roi_dir': str(workspace)}
        w._sync_step0_roi_blocks()
        w._choose_roi(1)
        assert w._active_roi is rois[1]
        w._toggle_roi(1, False)
        assert w._active_roi is rois[0]
        assert w._enabled_rois() == [rois[0], rois[2]]
        data = json.loads((workspace / 'session.json').read_text())
        assert data['roi_view']['disabled_region_ids'] == [w._roi_id(rois[1])]
        assert data['roi_view']['active_region_ids'] == []
        w._disabled_region_ids = set(data['roi_view']['disabled_region_ids'] + ['obsolete'])
        assert w._enabled_rois() == [rois[0], rois[2]]
        new_roi = dict(name='D', bbox_fullres=[80, 90, 0, 10])
        w._rois = rois + [new_roi]
        assert w._enabled_rois()[-1] is new_roi
        w._rois = rois
        w._disabled_region_ids.discard('obsolete')
        w._toggle_roi(1, True)
        assert w._enabled_rois() == rois
        w._busy_reason = lambda: 'running'
        w._toggle_roi(0, False)
        assert w._enabled_rois() == rois
    finally:
        w.close()


def test_patch_filter_follows_edit_roi(rois):
    from block01.ui.step0.roi_context_model import Patch
    patches = [Patch((i*20+1, i*20+3, 1, 3), i+1, f'patch {i}') for i in range(3)]
    window = SimpleNamespace(_rois=rois, _patch_inside_roi_bbox=MainWindow._patch_inside_roi_bbox)
    assert [p.id for p in MainWindow._filter_patches_to_roi(window, patches, rois[1])] == [2]


def test_single_roi_respects_saved_disabled_id(rois):
    w = SimpleNamespace(_rois=rois[:1], _roi_slide_id='slide',
                        _disabled_region_ids={region_id_of_roi('slide', rois[0])})
    w._roi_id = lambda roi: MainWindow._roi_id(w, roi)
    assert MainWindow._enabled_rois(w) == []


def test_single_roi_all_off_refuses_preseg(rois):
    w = SimpleNamespace(_rois=rois[:1], _active_roi=None)
    assert MainWindow._preseg_source(w) == (None, None, None)


def test_all_off_refuses_regions_and_preseg(rois):
    notices, contexts = [], []
    w = SimpleNamespace(_current_step=1, REGIONS_STEP=5, _rois=rois, _active_roi=None,
                        _handoff_ready=lambda *args: 'ready', _go_to_regions=lambda: None,
                        _regions_refused=notices.append, _enabled_rois=lambda: [],
                        _regions_context=lambda: {'workspace_dir': '/synthetic', 'handoff_path': 'h', 'handoff_sha256': 'hash'},
                        _regions=SimpleNamespace(set_context=contexts.append, refresh_roi_scope=lambda parent: None),
                        _refresh_roi_strip=lambda: None, _stop_all_loaders=lambda: None,
                        _stack=SimpleNamespace(setCurrentWidget=lambda widget: None),
                        _set_step_active=lambda step: None)
    MainWindow._go_to_regions(w)
    assert contexts and not notices
    assert MainWindow._preseg_source(w) == (None, None, None)


def test_regions_notice_names_editing_roi(rois):
    notices, contexts = [], []
    w = SimpleNamespace(_current_step=0, REGIONS_STEP=5, _rois=rois, _active_roi=rois[1],
                        _handoff_ready=lambda *args: 'ready', _go_to_regions=lambda: None,
                        _regions_refused=lambda text: pytest.fail(text),
                        _regions_context=lambda: {'workspace_dir': '/synthetic/workspace', 'handoff_path': 'synthetic', 'handoff_sha256': 'hash'},
                        _regions=SimpleNamespace(set_context=contexts.append, say=notices.append),
                        _stack=SimpleNamespace(setCurrentWidget=lambda widget: None),
                        _set_step_active=lambda step: None, _enabled_rois=lambda: rois)
    MainWindow._go_to_regions(w)
    # no multi-ROI notice line in Regions (user ruling 2026-12-19)
    assert notices == [] and 'regions_roi_notice' not in contexts[0]


def test_random_job_locks_roi_controls():
    w = SimpleNamespace(_random_patch_job=SimpleNamespace(is_running=lambda: True))
    assert MainWindow._busy_reason(w)


def test_load_plan_rejects_other_roi_without_replacing_patches(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window, _quiet
    from block01.ui import main_window as mw
    w = _window(app, tmp_path, monkeypatch)
    notices = _quiet(monkeypatch)
    try:
        w._rois, w._active_roi = rois, rois[1]
        before = list(w._step0.overview._patches)
        monkeypatch.setattr(mw.plan_store, 'list_plans', lambda *_: [{'file': 'plan.json'}])
        monkeypatch.setattr(mw.plan_store, 'load_plan', lambda *_: {'patches': [{'id': 42, 'bbox': [1, 3, 1, 3]}]})
        w._choose_preseg_plan = lambda entries, runs: entries[0]
        w._choose_patch_restore_mode = lambda count: 'replace'
        assert w._on_load_preseg_plan() is False
        assert w._step0.overview._patches == before
        assert any('editing ROI' in s for s in notices)
    finally:
        w.close()


def test_load_plan_replace_preserves_other_roi_patches(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window, _quiet
    from test_step0_geometry_commit import _roi
    from block01.ui import main_window as mw
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    try:
        w._rois, w._active_roi = rois, rois[1]
        panel = w._step0.overview
        panel.ds, panel.full_wsi_mode = 1, False
        panel._rois = [dict(_roi(tuple(r['bbox_fullres'])), name=r['name'], polygon_display=[]) for r in rois]
        panel._patches = [{'coords': (1, 3, 1, 3), 'id': 1, 'name': 'A', 'roi_idx': 0}]
        monkeypatch.setattr(mw.plan_store, 'list_plans', lambda *_: [{'file': 'plan.json'}])
        monkeypatch.setattr(mw.plan_store, 'load_plan', lambda *_: {'patches': [{'id': 2, 'bbox': [21, 23, 1, 3]}]})
        w._choose_preseg_plan = lambda entries, runs: entries[0]
        assert w._on_load_preseg_plan()
        assert {p['id'] for p in panel._patches} == {1, 2}
    finally:
        w.close()


def test_load_plan_refuses_an_id_now_held_by_another_roi(app, tmp_path, monkeypatch, rois):
    """(Astra, M2a r2) the plan's P1 was dragged into A since: Replace in B
    would drop B's P2 and then skip P1 -- refused, nothing changes."""
    from test_step1_preseg_run_ui import _window, _quiet
    from test_step0_geometry_commit import _roi
    from block01.ui import main_window as mw
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    notices = _quiet(monkeypatch)
    try:
        w._rois, w._active_roi = rois, rois[1]
        panel = w._step0.overview
        panel.ds, panel.full_wsi_mode = 1, False
        panel._rois = [dict(_roi(tuple(r['bbox_fullres'])), name=r['name'], polygon_display=[]) for r in rois]
        panel._patches = [{'coords': (1, 3, 1, 3), 'id': 1, 'name': 'P1', 'roi_idx': 0},
                          {'coords': (21, 23, 1, 3), 'id': 2, 'name': 'P2', 'roi_idx': 1}]
        before = [dict(p) for p in panel._patches]
        monkeypatch.setattr(mw.plan_store, 'list_plans', lambda *_: [{'file': 'plan.json'}])
        monkeypatch.setattr(mw.plan_store, 'load_plan', lambda *_: {'patches': [{'id': 1, 'bbox': [22, 24, 2, 4]}]})
        w._choose_preseg_plan = lambda entries, runs: entries[0]
        w._choose_patch_restore_mode = lambda count: 'replace'
        assert w._on_load_preseg_plan() is False
        assert [(p['id'], p['coords']) for p in panel._patches] == [(p['id'], p['coords']) for p in before]
        assert any('another ROI' in s for s in notices)
    finally:
        w.close()


def test_clicking_current_roi_closes_it(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window
    import numpy as np
    import tifffile
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        tifffile.imwrite(w._step0.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        for r in rois:
            y0, y1, x0, x1 = r['bbox_fullres']
            r['polygon_display'] = r['polygon_fullres'] = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
        w._step0._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        w._choose_roi(1)
        w._choose_roi(1)
        assert not w._active_region_ids
        assert w._active_roi is rois[1]
        assert w._roi_id(rois[1]) not in w._disabled_region_ids
    finally:
        w.close()


def test_workspace_draft_does_not_save_editing_roi(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window
    from block01.utils import run_store
    w = _window(app, tmp_path, monkeypatch)
    try:
        workspace = tmp_path / 'workspace'
        workspace.mkdir()
        (workspace / 'roi_manifest.json').write_text('{}')
        w._rois, w._active_roi = rois, rois[1]
        w._rm_roi_dir = lambda: str(workspace)
        w._step1_session_payload = lambda: {'active_roi': 'B', 'roi_bbox': rois[1]['bbox_fullres'], 'version': 1}
        w._save_step1_session()
        draft = run_store.load_session(str(workspace))['drafts']['step1']
        assert 'active_roi' not in draft and 'roi_bbox' not in draft
    finally:
        w.close()


def test_random_late_result_for_previous_roi_is_discarded(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch)
    try:
        w._rois, w._active_roi, w._roi_slide_id = rois, rois[1], 'slide'
        w._random_patch_roi_id = region_id_of_roi('slide', rois[0])
        added = []
        w._step0.add_patches = lambda patches: added.extend(patches)
        generation = SimpleNamespace(patches=[(1, 3, 1, 3)], record=lambda: {}, shortfall=0)
        w._on_random_patches_done({'dataset_gen': w._dataset_gen_seen, 'loader': w.loader,
                                   'generation': generation})
        assert not added
    finally:
        w.close()


def test_roi_enable_uses_first_viewer_mount(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch)
    try:
        w._rois, w._active_roi, w._roi_slide_id = rois, None, 'slide'
        w._step1_mount = None
        calls = []
        w._step1_follow_step = lambda step: calls.append(step)
        w._set_edit_roi(rois[1])
        assert w._active_roi is rois[1]
        assert calls == [1]
    finally:
        w.close()


def test_generate_reuse_key_tracks_normalized_polygon(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _window
    w = _window(app, tmp_path, monkeypatch)
    try:
        rois[0]['polygon_fullres'] = [[0, 0], [10, 0], [10, 10], [0, 10]]
        w._rois, w._roi_slide_id = rois, 'slide'
        a = w._rm_fuse_reuse_key({})
        rois[0]['polygon_fullres'].reverse()
        assert w._rm_fuse_reuse_key({}) == a
        rois[0]['polygon_fullres'][0] = [1, 10]
        assert w._rm_fuse_reuse_key({}) != a
    finally:
        w.close()


def test_generate_filters_worker_and_refuses_all_off(app, tmp_path, monkeypatch, rois):
    from test_step1_preseg_run_ui import _quiet, _window
    from block01.ui import main_window as mw
    w = _window(app, tmp_path, monkeypatch)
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
        w._rois, w._active_roi, w._roi_slide_id = rois, rois[0], 'slide'
        w._disabled_region_ids = {region_id_of_roi('slide', rois[1])}
        w._save()
        assert workers and workers[-1]['rois'] == [rois[0], rois[2]]
        assert [r['roi_name'] for r in w._pending_dapi_input_meta['regions']] == ['A', 'C']
        w._disabled_region_ids = {region_id_of_roi('slide', r) for r in rois}
        w._save()
        assert len(workers) == 1
        assert any('All ROIs are hidden' in text for text in warnings)
    finally:
        w.close()


def test_step2_refuses_all_off_before_input_or_worker(app, monkeypatch, rois):
    from block01.ui.step2_page import Step2Page
    page = Step2Page()
    warnings = []
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning', lambda *args: warnings.append(args[2]))
    page.set_rois(rois)
    page.enabled_rois = lambda rois: []
    page._run()
    assert page._worker is None
    assert any('All ROIs are hidden' in text for text in warnings)
    page.set_rois([])  # an empty input list must not become a whole-slide run
    page.enabled_rois = lambda rois: None
    warnings.clear()
    page._run()
    assert any('All ROIs are hidden' in text for text in warnings)
    page.deleteLater()


def test_step2_passes_only_enabled_input_rois(app, tmp_path, monkeypatch, rois):
    from block01.ui import step2_page as module
    page = module.Step2Page()
    page.set_rois(rois)
    page.enabled_rois = lambda source: [r for r in source if r['name'] != 'B']
    page._zarr_path = str(tmp_path)
    page.get_seg_config = lambda: {'method': 'cellpose_wholecell_fusion'}
    page._stardist_grid_ok_for_run = lambda: True
    page._is_stardist = lambda: False
    page._auto_tile_strategy.setChecked(False)
    captured = []
    regions = []
    page.manual_regions = lambda method, fused, selected, ask: (regions.append(list(selected)) or None, '')
    class Captured(Exception):
        pass
    def worker(**kwargs):
        captured.append(kwargs)
        raise Captured()
    monkeypatch.setattr(module, 'SegmentMergeWorker', worker)
    try:
        with pytest.raises(Captured):
            page._run()
        assert captured[0]['rois'] == [rois[0], rois[2]]
        assert regions == [[rois[0], rois[2]]]
    finally:
        page.deleteLater()


def test_step2_filters_its_input_list_by_geometry(rois):
    w = SimpleNamespace(_rois=rois, _enabled_rois=lambda: [rois[0], rois[2]],
                        _roi_id=lambda roi: region_id_of_roi('slide', roi))
    source = [dict(name='renamed', bbox_fullres=rois[0]['bbox_fullres']), rois[1]]
    assert MainWindow._enabled_step2_rois(w, source) == source[:1]
    w._enabled_rois = lambda: []
    assert MainWindow._enabled_step2_rois(w, []) is None


def test_step2_inputs_match_enabled_geometry(app, tmp_path, monkeypatch, rois):
    from block01.utils import run_store as rs
    from test_v16_rm1_run_store import _correct_run, _fuse_run, _rm_window
    w, ws = _rm_window(app, tmp_path)
    try:
        correct = _correct_run(ws)
        run = _fuse_run(ws, correct)
        w._corrected_zarr_path = str(correct) + '/corrected_channels.zarr'
        rois[0]['polygon_fullres'] = [[0, 0], [10, 0], [10, 10], [0, 10]]
        w._rois, w._roi_slide_id = rois, 'slide'
        w._disabled_region_ids = {region_id_of_roi('slide', rois[1])}
        records = [dict(roi_name=r['name'], type='roi', bbox_fullres=r['bbox_fullres'],
                        polygon_fullres=r.get('polygon_fullres')) for r in (rois[2], rois[0])]
        records[1]['polygon_fullres'] = list(reversed(rois[0]['polygon_fullres']))
        rs.write_params(run, dict(rs.read_params(run), geometry={'regions': records}))
        notices = []
        monkeypatch.setattr(QtWidgets.QMessageBox, 'information', lambda *args: notices.append(args[2]))
        monkeypatch.setattr(w._step2, '_load_zarr_info', lambda: None)
        w._rm_bind_step2()
        assert [i['run'] for i in w._step2._fuse_items] == [run]
        rs.write_params(run, dict(rs.read_params(run), geometry={'regions': records[:1]}))
        w._rm_bind_step2()
        assert not w._step2._fuse_items
        rs.write_params(run, dict(rs.read_params(run), geometry={'regions': records + [dict(records[0])]}))
        w._rm_bind_step2()
        assert not w._step2._fuse_items
        rs.write_params(run, dict(rs.read_params(run), geometry={'regions': records}))
        w._disabled_region_ids.clear()
        w._rm_bind_step2()
        assert not w._step2._fuse_items and notices
        w._disabled_region_ids.add(region_id_of_roi('slide', rois[1]))
        records[0]['bbox_fullres'] = [40, 51, 0, 10]
        rs.write_params(run, dict(rs.read_params(run), geometry={'regions': records}))
        w._rm_bind_step2()
        assert not w._step2._fuse_items
        records[0]['bbox_fullres'] = rois[2]['bbox_fullres']
        records[1]['polygon_fullres'] = [[0, 0], [9, 0], [10, 10], [0, 10]]
        rs.write_params(run, dict(rs.read_params(run), geometry={'regions': records}))
        w._rm_bind_step2()
        assert not w._step2._fuse_items
    finally:
        w.close()
