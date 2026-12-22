"""Synthetic workspace isolation for Regions storage and page switching."""
import json
import os

import pytest

from block01.core import provenance as prov
from block01.core.regions import document as D, geometry as G, lock as K
from block01.core.tma import dearray


@pytest.fixture
def workspaces(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project_manifest.json').write_text(json.dumps({'project_schema_version': 1}))
    result = []
    for name in ('a', 'b', 'c'):
        ws = project / 'rois' / name
        ws.mkdir(parents=True)
        (ws / 'roi_manifest.json').write_text('{}')
        result.append(str(ws))
    return project, result


def test_formal_draft_and_candidates_are_independent(workspaces):
    project, (a, b, c) = workspaces
    sid, shape = 'slide_synthetic', (400, 400)
    da, db = D.new_document(sid, shape), D.new_document(sid, shape)
    uid = D.add_exclusion(da, G.circle_polygon(100, 100, 20, shape), ['fold'])
    K.save_draft(a, da)
    K.save(a, da, None)
    K.save(b, db, None)
    assert uid in K.load_saved(a, sid)['document']['exclusions']
    assert not K.load_saved(b, sid)['document']['exclusions']
    assert K.load_draft(c, sid) is None and K.load_saved(c, sid) is None
    dc = D.new_document(sid, shape)
    cid = D.add_exclusion(dc, G.circle_polygon(300, 300, 20, shape), ['blur'])
    K.save(c, dc, None)
    D.delete_exclusion(dc, cid)
    K.save(c, dc, None)
    assert uid in K.load_saved(a, sid)['document']['exclusions']
    assert not K.load_saved(b, sid)['document']['exclusions']
    D.delete_exclusion(db, D.add_exclusion(db, G.circle_polygon(200, 200, 20, shape), ['blur']))
    K.save(b, db, None)
    assert uid in K.load_saved(a, sid)['document']['exclusions']
    result = {'level': 0, 'channel': 'DAPI', 'core_diameter_px': 20,
              'candidates': [], 'params': {}}
    assert dearray.save_candidates(a, result, sid)['version'] == 1
    assert dearray.save_candidates(b, result, sid)['version'] == 1
    assert dearray.save_candidates(a, result, sid)['version'] == 2
    assert not (project / 'tma').exists()
    entries = prov.load_entries(str(project))
    layouts = [e for e in entries if e['kind'] == 'regions_layout']
    assert {e['workspace_id'] for e in layouts} == {'a', 'b', 'c'}
    assert not os.path.exists(os.path.join(a, 'provenance'))


def test_page_switch_flushes_and_resets(app, workspaces):
    from block01.ui.regions.page import RegionsPage
    project, (a, b, _) = workspaces
    page = RegionsPage()
    ctx = {'project_dir': str(project), 'workspace_dir': a, 'workspace_id': 'a',
           'slide_id': 'slide_synthetic', 'shape': (400, 400), 'full_wsi': True}
    page.set_context(ctx)
    page.finish_shape([[20, 20], [20, 60], [60, 60], [60, 20]])
    assert page.holder.d['pieces']
    page.cores.table.find.setText('old search')
    page.set_context(dict(ctx, workspace_dir=b, workspace_id='b'))
    assert not page.holder.d['pieces'] and not page.selection
    assert page.cores.table.find.text() == ''
    page.set_context(ctx)
    assert page.holder.d['pieces'] and not page.selection
    page.shutdown()


@pytest.fixture
def app():
    from block01.qt.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_same_map_and_candidate_version_resolve_to_each_workspace(workspaces, tmp_path):
    import numpy as np
    import tifffile
    from test_tma_f1 import _workbook
    from block01.core.tma import study
    project, (a, b, _) = workspaces
    slide = tmp_path / 'slide.ome.tif'
    tifffile.imwrite(str(slide), np.zeros((2, 64, 64), np.uint8), ome=True,
                     metadata={'axes': 'CYX', 'Channel': {'Name': ['DAPI', 'CD8']}})
    sheet = _workbook(tmp_path / 'map.xlsx')
    result = {'level': 0, 'channel': 'DAPI', 'core_diameter_px': 20,
              'candidates': [], 'params': {}}
    layouts = []
    for ws in (a, b):
        st = study.create_study(ws, str(slide), sheet)
        cand = dearray.save_candidates(ws, result, st['slide_id'])
        doc = D.new_document(st['slide_id'], (64, 64))
        D.attach_tma(doc, st, cand)
        K.save(ws, doc, st)
    entries = prov.load_entries(str(project))
    for ws in (a, b):
        name = os.path.basename(ws)
        layout = next(e for e in entries if e['kind'] == 'regions_layout' and e['workspace_id'] == name)
        deps = [e for e in entries if e['artifact_id'] in layout['depends_on']]
        assert {e['kind'] for e in deps} == {'raw_slide', 'tma_map_sheet', 'tma_dearray'}
        assert all(e.get('workspace_id') == name for e in deps if e['kind'] != 'raw_slide')
        layouts.append(layout)
    assert layouts[0]['slide_id'] == layouts[1]['slide_id']
    assert not (project / 'tma').exists()


def test_step0_save_as_starts_empty_and_keeps_source(page, tmp_path, slides):
    from test_v16_a6_workspace import _project, _tree
    project, (source,) = _project(tmp_path, slides['a'])
    sid = prov.ensure_raw_slide(project, slides['a'])
    doc = D.new_document(sid, (100, 100))
    D.add_exclusion(doc, G.circle_polygon(50, 50, 10, (100, 100)), ['fold'])
    K.save(source['roi_dir'], doc, None)
    page._open_existing_workspace()
    before = _tree(source['roi_dir'])
    page._save_as_new_workspace()
    target = page._roi_context['roi_dir']
    assert target != source['roi_dir']
    assert K.load_saved(target, sid) is None and K.load_draft(target, sid) is None
    assert _tree(source['roi_dir']) == before


from test_v16_a6_workspace import page, slides  # noqa: E402,F401


def test_regions_entry_rejects_missing_workspace_even_with_output_dir(workspaces):
    from types import SimpleNamespace
    from block01.ui.main_window import MainWindow
    project, _ = workspaces
    window = SimpleNamespace(step0_output={'output_dir': str(project)},
                             loader=SimpleNamespace(filepath='', ch_map={}), _step1_core_parent=lambda: None)
    context = MainWindow._regions_context(window)
    assert context['workspace_dir'] is None
    assert not MainWindow._regions_files_present(window)
    messages = []
    window.REGIONS_STEP = 5
    window._current_step = 0
    window._go_to_regions = lambda: None
    window._handoff_ready = lambda *_: 'ready'
    window._rois = []
    window._regions_context = lambda: dict(context, handoff_path='handoff', handoff_sha256='hash')
    window._regions_refused = messages.append
    MainWindow._go_to_regions(window)
    assert messages and 'workspace' in messages[0]


def test_frozen_snapshot_survives_later_workspace_saves(workspaces, tmp_path):
    import hashlib
    from block01.core.regions import analysis as A
    _, (a, b, _) = workspaces
    sid, shape = 'slide_synthetic', (400, 400)
    doc = D.new_document(sid, shape)
    D.add_exclusion(doc, G.circle_polygon(100, 100, 20, shape), ['fold'])
    K.save(a, doc, None)
    snap = A.build_snapshot(a, sid, ['DAPI'])
    path = A.save_snapshot(str(tmp_path / 'regions_snapshot.json'), snap)
    before = hashlib.sha256(open(path, 'rb').read()).hexdigest()
    D.add_exclusion(doc, G.circle_polygon(200, 200, 20, shape), ['blur'])
    K.save(a, doc, None)
    K.save(b, D.new_document(sid, shape), None)
    assert hashlib.sha256(open(path, 'rb').read()).hexdigest() == before
    assert A.load_snapshot(path) == snap and not A.is_current(a, snap)


def test_delayed_find_writes_to_starting_workspace(app, workspaces, monkeypatch):
    import threading
    from block01.ui.regions.page import RegionsPage
    project, (a, b, _) = workspaces
    started, release = threading.Event(), threading.Event()
    result = {'level': 0, 'channel': 'DAPI', 'core_diameter_px': 20,
              'candidates': [], 'params': {}}
    def detect(*_args, **_kwargs):
        started.set()
        assert release.wait(10)
        return result
    monkeypatch.setattr(dearray, 'detect_cores', detect)
    page = RegionsPage()
    ctx = {'project_dir': str(project), 'workspace_dir': a, 'workspace_id': 'a',
           'slide_path': 'synthetic', 'slide_id': 'slide_synthetic', 'shape': (400, 400),
           'full_wsi': True, 'channel_names': ['DAPI']}
    page.set_context(ctx)
    page.cores.find_cores()
    try:
        assert started.wait(10)
        page.set_context(dict(ctx, workspace_dir=b, workspace_id='b'))
    finally:
        release.set()
        assert page.shutdown(10000)
    app.processEvents()
    assert os.path.isfile(dearray.candidates_path(a, 1))
    assert not os.path.exists(dearray.candidates_path(b, 1))
    assert page.cores.candidates is None and not page.holder.d['cores']


def test_same_workspace_roi_change_invalidates_history_and_jobs(app, workspaces):
    from block01.ui.regions.page import RegionsPage
    project, (a, _, _) = workspaces
    page = RegionsPage()
    ctx = {'project_dir': str(project), 'workspace_dir': a, 'workspace_id': 'a',
           'slide_id': 'slide_synthetic', 'shape': (400, 400), 'full_wsi': True}
    page.set_context(ctx)
    page.finish_shape([[20, 20], [20, 60], [60, 60], [60, 20]])
    assert page.holder.can_undo
    gen = page.cores._gen
    page.set_context(dict(ctx, full_wsi=False, parent={'bbox_fullres': [0, 200, 0, 200]}))
    assert not page.holder.can_undo
    assert page.cores._gen > gen
    page.shutdown()


def test_failed_flush_remains_pending_and_is_retried(app, workspaces, monkeypatch):
    from block01.ui.regions.page import RegionsPage
    project, (a, b, _) = workspaces
    page = RegionsPage()
    ctx = {'project_dir': str(project), 'workspace_dir': a, 'workspace_id': 'a',
           'slide_id': 'slide_synthetic', 'shape': (400, 400), 'full_wsi': True}
    page.set_context(ctx)
    page.finish_shape([[20, 20], [20, 60], [60, 60], [60, 20]])
    save = K.save_draft
    monkeypatch.setattr(K, 'save_draft', lambda *_: (_ for _ in ()).throw(OSError('disk full')))
    with pytest.raises(OSError):
        page.flush_draft()
    assert page._save_timer.isActive()
    with pytest.raises(OSError):
        page.set_context(dict(ctx, workspace_dir=b, workspace_id='b'))
    assert page.ctx['workspace_dir'] == a and page.holder.d['pieces']
    assert page._save_timer.isActive()
    monkeypatch.setattr(K, 'save_draft', save)
    page.set_context(dict(ctx, workspace_dir=b, workspace_id='b'))
    page.set_context(ctx)
    assert page.holder.d['pieces']
    page.shutdown()


def test_entry_refuses_roi_switch_until_draft_is_written(app, workspaces, tmp_path, monkeypatch):
    from test_step1_shared_camera import _window, _close
    project, (a, _, _) = workspaces
    rig = _window(app, monkeypatch, tmp_path)
    w = rig.w
    save = K.save_draft
    try:
        import json
        config = tmp_path / 'correction_config.json'
        rois_file = tmp_path / 'roi_config.json'
        manifest = tmp_path / 'step0_roi_result.json'
        config.write_text(json.dumps({'channel_decisions': {}}))
        rois_file.write_text(json.dumps([]))
        manifest.write_text(json.dumps({'correction_config_path': str(config), 'roi_config_path': str(rois_file)}))
        w.step0_output = dict(w.step0_output or {}, step0_manifest_path=str(manifest))
        w._step1_context_ready = True
        w._rois = [dict(name=n, bbox_fullres=bb) for n, bb in
                   zip('AB', ([0, 200, 0, 200], [200, 400, 200, 400]))]
        w._active_roi = w._rois[0]
        w._refresh_roi_strip()
        ctx = dict(workspace_dir=a, project_dir=str(project), workspace_id='a',
                   slide_path='/fake/slide.ome.tif', shape=(400, 400),
                   slide_id='slide_synthetic', full_wsi=False,
                   handoff_path='manifest', handoff_sha256='hash')
        monkeypatch.setattr(w, '_regions_context', lambda: dict(ctx, parent=w._step1_core_parent()))
        notices = []
        monkeypatch.setattr(w, '_regions_refused', notices.append)
        w._go_to_regions()
        p = w._regions
        p.frame.left_tabs.setCurrentWidget(p.exclusions)
        p.finish_shape([[20, 20], [20, 60], [60, 60], [60, 20]])
        p.exclusions.cb['fold'].click()
        uid = p.selected
        monkeypatch.setattr(K, 'save_draft', lambda *_: (_ for _ in ()).throw(OSError('disk full')))
        w._go_to_step1()
        w._roi_strip.buttons[1].click()
        before = w._stack.currentWidget()
        w._go_to_regions()
        assert w._stack.currentWidget() is before and w._current_step == 1
        assert notices and 'draft' in notices[-1].lower()
        assert p.ctx['parent']['bbox_fullres'] == [0, 200, 0, 200]
        assert p.holder.d['exclusions'][uid]['reasons'] == ['fold']
        assert p._save_timer.isActive()
        monkeypatch.setattr(K, 'save_draft', save)
        w._go_to_regions()
        assert w._current_step == w.REGIONS_STEP
        assert p.ctx['parent']['bbox_fullres'] == [200, 400, 200, 400]
        assert not p.holder.can_undo
        assert K.load_draft(a, 'slide_synthetic')['exclusions'][uid]['reasons'] == ['fold']
    finally:
        monkeypatch.setattr(K, 'save_draft', save)
        _close(rig)


def test_workspace_switch_clears_notices_and_empty_tooltip(app, workspaces):
    from block01.ui.regions.page import RegionsPage
    project, (a, b, _) = workspaces
    page = RegionsPage()
    ctx = {'project_dir': str(project), 'workspace_dir': a, 'workspace_id': 'a',
           'slide_id': 'slide_synthetic', 'shape': (400, 400), 'full_wsi': True}
    page.set_context(ctx)
    page.say('old notice')
    page.set_context(dict(ctx, workspace_dir=b, workspace_id='b'))
    assert page.exclusions.lbl_info.text() == ''
    page.lbl_saved.setToolTip('old tooltip')
    page.set_context({})
    assert page.lbl_saved.toolTip() == ''
    page.shutdown()


def test_no_map_candidates_are_a_workspace_specific_dependency(workspaces, tmp_path):
    import numpy as np
    import tifffile
    project, (a, b, _) = workspaces
    slide = tmp_path / 'slide.tif'
    tifffile.imwrite(str(slide), np.zeros((2, 32, 32), np.uint8), ome=True,
                     metadata={'axes': 'CYX', 'Channel': {'Name': ['DAPI', 'CD8']}})
    sid = prov.ensure_raw_slide(str(project), str(slide))
    result = {'level': 0, 'channel': 'DAPI', 'core_diameter_px': 20, 'candidates': [], 'params': {}}
    for ws in (a, b):
        cand = dearray.save_candidates(ws, result, sid)
        doc = D.new_document(sid, (400, 400))
        D.attach_candidates(doc, cand)
        K.save(ws, doc, None)
    entries = prov.load_entries(str(project))
    for ws in (a, b):
        name = os.path.basename(ws)
        layout = next(e for e in entries if e['kind'] == 'regions_layout' and e['workspace_id'] == name)
        deps = [e for e in entries if e['artifact_id'] in layout['depends_on'] and e['kind'] == 'tma_dearray']
        assert len(deps) == 1 and deps[0]['workspace_id'] == name


def test_preseg_does_not_reuse_another_workspace(workspaces, monkeypatch):
    from types import SimpleNamespace
    from block01.ui import main_window
    from block01.ui.main_window import MainWindow
    _, (a, b, _) = workspaces
    window = SimpleNamespace(_preseg_run={'source': {'workspace_dir': a}},
                             _preseg_records={'task': {'task_id': 'task'}})
    monkeypatch.setattr(main_window.preseg_run, 'reusable', lambda *_: True)
    assert 'task' in MainWindow._preseg_reusable(window, [{'task_id': 'task'}],
                                                 {'workspace_dir': a}, {'hash': 'same'})
    assert MainWindow._preseg_reusable(window, [{'task_id': 'task'}],
                                       {'workspace_dir': b}, {'hash': 'same'}) == {}


def test_step0_workspace_switch_flushes_before_exit(app, workspaces, tmp_path, monkeypatch):
    from test_step1_shared_camera import _window, _close
    project, (a, b, _) = workspaces
    rig = _window(app, monkeypatch, tmp_path)
    try:
        page = rig.w._regions
        ctx = {'project_dir': str(project), 'workspace_dir': a, 'workspace_id': 'a',
               'slide_id': 'slide_synthetic', 'shape': (400, 400), 'full_wsi': True}
        page.set_context(ctx)
        page.finish_shape([[20, 20], [20, 60], [60, 60], [60, 20]])
        rig.w.step0_output['roi_dir'] = a
        monkeypatch.setattr(rig.w, '_load_step0_roi_result', lambda **_: False)
        rig.w._on_step0_complete({'roi_dir': b, 'output_dir': b})
        assert page.holder is None
        assert K.load_draft(a, 'slide_synthetic')['pieces']
    finally:
        _close(rig)
