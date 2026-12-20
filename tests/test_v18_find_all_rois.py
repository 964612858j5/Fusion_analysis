"""B2.1: all-ROI Find and shared crossing cores on synthetic workspaces."""
import copy
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from block01.core.regions import analysis as A, document as D, geometry as G, lock as K
from block01.core.regions.raster import AnalysisRaster, ShapeRaster
from block01.ui.main_window import MainWindow
from test_tma_f3_page import app, env, _page, _drag  # noqa: F401

SHAPE = (120, 120)
SID = 'slide_b2_synthetic'
PARENTS = [{'bbox_fullres': [0, 120, x, x + 40], 'polygon_fullres': None} for x in (0, 40, 80)]
POLY = [[30, 30], [90, 30], [90, 70], [30, 70]]


def candidates(sid=SID, polygon=POLY):
    return {'slide_id': sid, 'version': 1, 'core_diameter_px': 20,
            'candidates': [{'candidate_id': 1, 'outline': polygon, 'area': 2000,
                            'cy': 50, 'cx': 60, 'radius': 10}]}


@pytest.fixture
def workspace(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'project_manifest.json').write_text(json.dumps({'version': 1, 'project_schema_version': 2}))
    ws = project / 'rois' / 'full'
    ws.mkdir(parents=True)
    (ws / 'roi_manifest.json').write_text('{}')
    return str(ws)


def test_find_all_rois_once(app, env, monkeypatch):
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200, 400)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents), xlsx), monkeypatch, find=False)
    try:
        rec = {'slide_id': ctx['slide_id'], 'version': 1, 'core_diameter_px': 40,
               'candidates': [{'candidate_id': i, 'cy': 100, 'cx': x, 'radius': 20, 'area': 1300}
                              for i, x in enumerate((100, 300, 500), 1)]}
        page.cores._detect_done(page.cores._gen, rec)
        assert len(page.holder.d['cores']) == 3
        assert len(page.holder._undo) == 1
    finally:
        page.shutdown()


def test_find_reuses_bound_version(app, env, monkeypatch):
    from block01.core.tma import dearray
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200, 400)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents), xlsx), monkeypatch, find=False)
    try:
        result = {'schema_version': 2, 'level': 0, 'channel': 'DAPI', 'params': {}, 'core_diameter_px': 40,
                  'candidates': [{'candidate_id': i, 'cy': 100, 'cx': x, 'radius': 20, 'area': 1300}
                                 for i, x in enumerate((100, 300, 500), 1)]}
        rec = dearray.save_candidates(ctx['workspace_dir'], result, ctx['slide_id'])
        page.edit(D.append_candidates, dict(rec, candidates=rec['candidates'][:1]), parents[0])
        page.cores.find_cores()
        assert len(page.holder.d['cores']) == 3
        assert len(page.holder._undo) == 2
        page.undo()
        assert len(page.holder.d['cores']) == 1
    finally:
        page.shutdown()


def test_crossing_core_is_one_object():
    doc = D.new_document(SID, SHAPE)
    assert D.append_candidates(doc, candidates(), PARENTS)['cores'] == 1
    uid, core = next(iter(doc['cores'].items()))
    assert doc['pieces'][core['pieces'][0]]['polygon'] == POLY
    assert D.intersecting_regions(POLY, PARENTS, SHAPE) == [0, 1, 2]
    assert 'owner_region_id' not in core and uid


def test_membership_uses_actual_pixels():
    concave = {'bbox_fullres': [0, 40, 0, 40], 'polygon_fullres': [[0, 0], [39, 0], [39, 5], [5, 5], [5, 39], [0, 39]]}
    assert D.intersecting_regions([[20, 20], [25, 20], [25, 25], [20, 25]], [concave], SHAPE) == []
    pixel = {'bbox_fullres': [30, 31, 30, 31], 'polygon_fullres': None}
    assert D.intersecting_regions(POLY, [pixel], SHAPE) == [0]
    gap = {'bbox_fullres': [0, 20, 0, 20], 'polygon_fullres': None}
    assert D.intersecting_regions(POLY, [gap], SHAPE) == []
    touching = {'bbox_fullres': [30, 71, 0, 30], 'polygon_fullres': None}
    doc = D.new_document(SID, SHAPE)
    assert D.append_candidates(doc, candidates(), touching)['cores'] == 0
    assert not doc['pieces']


def test_find_preserves_annotations():
    doc = D.new_document(SID, SHAPE)
    D.append_candidates(doc, candidates(), PARENTS)
    uid = next(iter(doc['cores']))
    D.set_core_run(doc, uid, False)
    before = copy.deepcopy(doc)
    assert D.append_candidates(doc, candidates(), PARENTS)['duplicates'] == 1
    conflict = candidates(); conflict['candidates'][0]['candidate_id'] = 2
    assert D.append_candidates(doc, conflict, PARENTS)['conflicts'] == 1
    assert doc == before


def test_find_one_undo_redo():
    from block01.ui.tma.draft import DraftHolder
    holder = DraftHolder(D.new_document(SID, SHAPE))
    holder.do(D.append_candidates, candidates(), PARENTS)
    after = copy.deepcopy(holder.d)
    holder.do(D.append_candidates, candidates(), PARENTS)
    assert len(holder._undo) == 1 and holder.undo() and not holder.d['cores']
    assert holder.redo() and holder.d == after


def test_status_suffix_and_filters(app, env, monkeypatch):
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200, 400)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents), xlsx), monkeypatch, find=False)
    try:
        rec = candidates(ctx['slide_id'], [[190, 80], [410, 80], [410, 120], [190, 120]])
        page.cores._detect_done(page.cores._gen, rec)
        table = page.cores.table
        assert table.table.item(0, 4).text() == 'Not numbered · Multi-ROI'
        assert table.table.item(0, 4).foreground().color().name() == '#c62828'
        table.filter.setCurrentText('Not numbered')
        assert not table.table.isRowHidden(0)
        table.filter.setCurrentText('Numbered')
        assert table.table.isRowHidden(0)
        table.filter.setCurrentText('All')
        page.ctx['parents'] = parents[:1]
        page.cores.refresh()
        assert table.table.item(0, 4).text() == 'Not numbered'
    finally:
        page.shutdown()


def test_status_suffix_numbered_excluded_custom(app, env, monkeypatch):
    from block01.core.regions import numbering as N
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents), xlsx), monkeypatch, find=False)
    try:
        page.cores.btn_map.click()
        rec = candidates(ctx['slide_id'], [[190, 80], [210, 80], [210, 120], [190, 120]])
        page.cores._detect_done(page.cores._gen, rec)
        uid = next(iter(page.holder.d['cores']))
        record = next(r for r in page.cores.records() if r['occupied'])
        page.edit(N.apply_binding, N.plan_binding(page.holder.d, [uid], [record]), 'single')
        table = page.cores.table.table
        assert table.item(0, 4).text() == 'Numbered · Multi-ROI'
        page.edit(D.set_qc, record['position_key'], 'excluded', ['other'])
        assert table.item(0, 4).text() == 'Numbered · Excluded · Multi-ROI'
        page.edit(N.set_custom, uid, 'Custom A')
        assert table.item(0, 4).text() == 'Custom: information to complete · Multi-ROI'
    finally:
        page.shutdown()


def test_windowed_membership_matches_analysis_raster_at_sloping_boundary():
    polygon = [[45, 77], [18, 61], [0, 47], [9, 24], [31, 8]]
    core = [[45, 69], [50, 69], [50, 74], [45, 74]]
    parent = {'bbox_fullres': [0, 100, 0, 100], 'polygon_fullres': polygon}
    snap = {'mode': 'cores', 'slide_shape': [100, 100], 'parent': parent,
            'cores': [{'polygon': core}], 'exclusions': []}
    assert bool(D.intersecting_regions(core, [parent], (100, 100))) == AnalysisRaster(snap).core_meets_parent(0)


def test_marker_geometry_excludes_boundary_contact_and_includes_multiple_pieces():
    parents = [{'bbox_fullres': [0, 100, 0, 100], 'polygon_fullres': poly} for poly in (
        [[0, 0], [100, 0], [0, 100]], [[100, 0], [100, 100], [0, 100]])]
    assert not D.crosses_regions([[[10, 10], [50, 10], [10, 50]]], parents, (100, 100))
    assert not D.crosses_regions([[[10, 10], [90, 10], [10, 90]]], parents, (100, 100))
    assert D.crosses_regions([[[40, 40], [60, 40], [60, 60], [40, 60]]], parents, (100, 100))
    assert D.crosses_regions([[[10, 10], [20, 10], [10, 20]],
                              [[80, 80], [90, 80], [80, 90]]], parents, (100, 100))


def test_shared_core_without_map(workspace):
    doc = D.new_document(SID, SHAPE)
    D.append_candidates(doc, candidates(), PARENTS)
    uid = next(iter(doc['cores']))
    K.save(workspace, doc, None)
    snaps = [A.build_snapshot(workspace, SID, ['DAPI'], parent=p) for p in PARENTS]
    assert all(s['cores'][0]['uid'] == uid for s in snaps)
    D.set_core_runs(doc, [uid], False)
    K.save(workspace, doc, None)
    for p in PARENTS:
        with pytest.raises(A.NothingTicked):
            A.build_snapshot(workspace, SID, ['DAPI'], parent=p)
        assert A.build_snapshot(workspace, SID, ['DAPI'], parent=p, select=A.SELECT_ALL_ELIGIBLE)['cores'][0]['uid'] == uid


def test_shared_core_with_map(workspace):
    from block01.core.regions import numbering as N
    from test_regions_r1 import _study
    study = _study()
    study['slide_id'] = SID
    doc = D.new_document(SID, SHAPE)
    D.append_candidates(doc, candidates(), PARENTS, study)
    uid = next(iter(doc['cores']))
    record = N.records_by_ids(study, [1])[0]
    N.apply_binding(doc, N.plan_binding(doc, [uid], [record]), 'single')
    key = record['position_key']
    D.set_sample_field(doc, key, 'donor', 'Corrected', record['donor'])
    D.set_sample_field(doc, key, 'sample', 'Sample corrected', record['sample'])
    D.set_run(doc, key, True)
    K.save(workspace, doc, study)
    snaps = [A.build_snapshot(workspace, SID, ['DAPI'], study=study, parent=p) for p in PARENTS]
    assert all(s['cores'][0]['uid'] == uid and s['cores'][0]['position_key'] == key for s in snaps)
    assert all(s['cores'][0]['donor_block_id'] == 'Corrected' and
               s['cores'][0]['tma_unique_sample_id'] == 'Sample corrected' for s in snaps)
    assert len({s['identity'] for s in snaps}) == 3
    D.set_qc(doc, key, 'excluded', ['other'])
    K.save(workspace, doc, study)
    for parent in PARENTS:
        with pytest.raises(A.AnalysisError):
            A.build_snapshot(workspace, SID, ['DAPI'], study=study, parent=parent, select=A.SELECT_ALL_ELIGIBLE)


def test_crossing_snapshot_pixels(workspace):
    doc = D.new_document(SID, SHAPE)
    D.append_candidates(doc, candidates(), PARENTS)
    K.save(workspace, doc, None)
    parents = [PARENTS[0], {'bbox_fullres': [0, 120, 40, 120], 'polygon_fullres': [[40, 0], [119, 40], [75, 60], [80, 119], [40, 119]]}]
    win = (0, 120, 0, 120)
    for p in parents:
        snap = A.build_snapshot(workspace, SID, ['DAPI'], parent=p)
        expected = ShapeRaster(POLY, SHAPE).window(win) & ShapeRaster(p['polygon_fullres'], SHAPE, p['bbox_fullres']).window(win)
        np.testing.assert_array_equal(AnalysisRaster(snap).core_index(win) > 0, expected)


def test_snapshot_identity_and_save(workspace):
    doc = D.new_document(SID, SHAPE)
    D.append_candidates(doc, candidates(), PARENTS)
    K.save(workspace, doc, None)
    a, b = [A.build_snapshot(workspace, SID, ['DAPI'], parent=p) for p in PARENTS[:2]]
    assert a['cores'][0]['uid'] == b['cores'][0]['uid'] and a['identity'] != b['identity']
    D.set_core_run(doc, a['cores'][0]['uid'], False)
    assert A.build_snapshot(workspace, SID, ['DAPI'], parent=PARENTS[0]) == a
    assert K.load_saved(workspace, SID)['document']['cores'][a['cores'][0]['uid']]['run']


def test_no_eligible_and_ordinary_roi(workspace):
    doc = D.new_document(SID, SHAPE)
    D.append_candidates(doc, candidates(), PARENTS)
    D.set_core_run(doc, next(iter(doc['cores'])), False)
    K.save(workspace, doc, None)
    with pytest.raises(A.NothingTicked):
        A.build_snapshot(workspace, SID, ['DAPI'], parent=PARENTS[0])
    empty = {'bbox_fullres': [0, 10, 0, 10], 'polygon_fullres': None}
    assert A.build_snapshot(workspace, SID, ['DAPI'], parent=empty)['mode'] == 'roi'


def test_find_workspace_switch(app, env, monkeypatch, tmp_path):
    ctx, xlsx = env
    page = _page(app, (dict(ctx, full_wsi=False, parent=PARENTS[0], parents=PARENTS), xlsx), monkeypatch, find=False)
    try:
        old_gen = page.cores._gen
        other = tmp_path / 'proj' / 'rois' / 'other'
        other.mkdir()
        (other / 'roi_manifest.json').write_text('{}')
        page.set_context(dict(page.ctx, workspace_dir=str(other), workspace_id='other'))
        before = copy.deepcopy(page.holder.d)
        page.cores._detect_done(old_gen, candidates(ctx['slide_id']))
        assert page.holder.d == before
    finally:
        page.shutdown()


def test_full_wsi_unchanged():
    rois = [{'bbox_fullres': [0, 10, 0, 10], 'polygon_fullres': None}]
    window = SimpleNamespace(step0_output={}, loader=SimpleNamespace(filepath='', ch_map={}),
                             _rois=rois, _active_roi=None, _step1_core_parent=lambda: None)
    context = MainWindow._regions_context(window)
    assert not context['full_wsi'] and len(context['parents']) == 1 and context['parent'] is None
    window._rois = []
    assert MainWindow._regions_context(window)['full_wsi']


def test_context_includes_hidden_and_type_precedence():
    rois = [dict(PARENTS[0], state='Active'), dict(PARENTS[1], state='Hidden'),
            dict(PARENTS[2], type='full_wsi', analysis_region_type='roi')]
    window = SimpleNamespace(step0_output={}, loader=SimpleNamespace(filepath='', ch_map={}),
                             _rois=rois, _step1_core_parent=lambda: PARENTS[0])
    context = MainWindow._regions_context(window)
    assert [p['bbox_fullres'] for p in context['parents']] == [r['bbox_fullres'] for r in rois]


def test_find_button_noop_keeps_mask_transform(app, env, monkeypatch):
    from block01.core.tma import dearray
    from block01.qt.QtWidgets import QMessageBox
    ctx, xlsx = env
    parent = {'bbox_fullres': [0, 900, 0, 700], 'polygon_fullres': None}
    page = _page(app, (dict(ctx, full_wsi=False, parent=parent, parents=[parent]), xlsx), monkeypatch, find=False)
    messages = []
    monkeypatch.setattr(QMessageBox, 'information', lambda *args: messages.append(args[2]))
    try:
        result = {'schema_version': 2, 'level': 0, 'channel': 'DAPI', 'params': {}, 'core_diameter_px': 40,
                  'candidates': [{'candidate_id': 1, 'cy': 100, 'cx': 100, 'radius': 20, 'area': 1300}]}
        rec = dearray.save_candidates(ctx['workspace_dir'], result, ctx['slide_id'])
        page.edit(D.append_candidates, rec, [parent])
        mask = page.edit(D.add_exclusion, [[300, 300], [340, 300], [340, 340], [300, 340]], [])
        page._set_tool('select')
        page.ctl.click(320, 320)
        _drag(page, (320, 320), (330, 330))
        assert page.ctl.transform is not None and page.ctl.transform.sid == mask
        before, revision, undo, redo = copy.deepcopy(page.holder.d), page.holder.revision, len(page.holder._undo), len(page.holder._redo)
        page.cores.btn_find.click()
        assert messages == ['No new cores found.']
        assert page.ctl.transform is not None
        assert page.holder.d == before and page.holder.revision == revision
        assert (len(page.holder._undo), len(page.holder._redo)) == (undo, redo)
    finally:
        page.shutdown()


def test_large_roi_refresh_timing(app, env, monkeypatch):
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 24000, 0, 24000], 'polygon_fullres': poly} for poly in (
        [[0, 0], [23999, 0], [0, 23999]], [[23999, 0], [23999, 23999], [0, 23999]])]
    page = _page(app, (dict(ctx, shape=(24000, 24000), full_wsi=False, parent=parents[0], parents=parents[:1]), xlsx), monkeypatch, find=False)
    try:
        d = page.holder.d
        for i in range(225):
            x, y = 500 + i % 15 * 500, 500 + i // 15 * 500
            if i < 15:
                x, y = 500 + i * 1200, 23999 - (500 + i * 1200) - 20
            pid = str(i)
            d['pieces'][pid] = {'polygon': [[x, y], [x + 40, y], [x + 40, y + 40], [x, y + 40]],
                                'source': 'detected', 'candidate_id': i, 'tissue': None, 'owner': None, 'dropped': None}
            D.new_core(d, [pid])
        page.cores.refresh()
        def measure():
            start = time.perf_counter()
            page.cores.refresh()
            return time.perf_counter() - start
        one = min(measure() for _ in range(3))
        page.ctx['parents'] = parents
        two = min(measure() for _ in range(3))
        print(f'large ROI refresh: one={one * 1000:.1f} ms two={two * 1000:.1f} ms')
        assert two < 1.5 * one + 0.020
    finally:
        page.shutdown()


def test_hidden_find_and_display(app, env, monkeypatch, tmp_path):
    from block01.core.tma import dearray
    from block01.core.regions import numbering as N
    from block01.qt import QtCore, QtTest
    from block01.qt.QtCore import Qt
    from test_step1_preseg_run_ui import _window
    from test_tma_f3_page import _Viewer

    ctx, _ = env
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    page = w._regions
    rois = [dict(name='A', bbox_fullres=[0, 400, 0, 200], polygon_fullres=[[0, 0], [200, 0], [200, 400], [0, 400]], polygon_display=[[0, 0], [200, 0], [200, 400], [0, 400]]),
            dict(name='B', bbox_fullres=[0, 400, 200, 400], polygon_fullres=[[200, 0], [400, 0], [400, 400], [200, 400]], polygon_display=[[200, 0], [400, 0], [400, 400], [200, 400]])]
    try:
        import tifffile
        tifffile.imwrite(w._step0.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        w._step0._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._active_roi = rois[0]
        w._sync_step0_roi_blocks()
        parents = [dict(bbox_fullres=r['bbox_fullres'], polygon_fullres=None) for r in rois]
        page.set_context(dict(ctx, full_wsi=False, parent=parents[0], parents=parents))
        viewer = _Viewer(page)
        viewer.view_box.setRange(QtCore.QRectF(0, 0, 400, 400), padding=0)
        page.show()
        w._current_step = w.REGIONS_STEP
        w._refresh_roi_strip()
        result = {'schema_version': 2, 'level': 0, 'channel': 'DAPI', 'params': {}, 'core_diameter_px': 40,
                  'candidates': [{'candidate_id': 1, 'cy': 300, 'cx': 50, 'radius': 10, 'area': 300},
                                 {'candidate_id': 2, 'cy': 150, 'cx': 200, 'radius': 60, 'area': 10000,
                                  'outline': [[120, 100], [280, 100], [280, 200], [120, 200]]}]}
        rec = dearray.save_candidates(ctx['workspace_dir'], result, ctx['slide_id'])
        page.edit(D.append_candidates, dict(rec, candidates=rec['candidates'][:1]), parents)
        mask = page.edit(D.add_exclusion, [[50, 240], [90, 240], [90, 280], [50, 280]], [])
        def toggle(index):
            strip = page._roi_strip
            QtTest.QTest.mouseClick(strip.buttons[index], Qt.RightButton)
            strip._context_menu.actions()[0].trigger()
            app.processEvents()
        toggle(1)
        toggle(0)
        assert page.cores.btn_find.isEnabled()
        assert not page.cores.table.isEnabled() and not page.exclusions.isEnabled()
        assert not page.btn_save.isEnabled() and not page.family_buttons['Mask'].isEnabled()
        original_mask = copy.deepcopy(page.holder.d['exclusions'][mask])
        mask_pos = viewer.overlay.to_widget(70, 260).toPoint()
        QtTest.QTest.mousePress(viewer.graphics.viewport(), Qt.LeftButton, pos=mask_pos)
        QtTest.QTest.mouseMove(viewer.graphics.viewport(), mask_pos + QtCore.QPoint(20, 0))
        QtTest.QTest.mouseRelease(viewer.graphics.viewport(), Qt.LeftButton, pos=mask_pos + QtCore.QPoint(20, 0))
        QtTest.QTest.keyClick(viewer.graphics.viewport(), Qt.Key_Delete)
        assert page.holder.d['exclusions'][mask] == original_mask
        page.cores.btn_find.click()
        from test_tma_f3_page import _wait
        _wait(app, lambda: not page.cores._detecting)
        assert len(page.holder.d['cores']) == 1
        toggle(0)
        assert len(page.holder.d['cores']) == 1
        page.edit(N.set_custom, next(iter(page.holder.d['cores'])), 'Crossing')
        ov = viewer.overlay
        app.processEvents()
        # Select the crossing core through the viewer so its halo is rendered too.
        pos = ov.to_widget(120, 150).toPoint()
        QtTest.QTest.mouseClick(viewer.graphics.viewport(), Qt.LeftButton, pos=pos)
        app.processEvents()
        assert page.selection
        def alpha_at(x, y):
            image = ov.grab().toImage()
            p = ov.to_widget(x, y).toPoint()
            return max(image.pixelColor(p.x() + dx, p.y() + dy).alpha()
                       for dx in range(-2, 3) for dy in range(-2, 3))
        assert alpha_at(150, 100) > 0
        assert alpha_at(250, 100) == 0
        image = ov.grab().toImage()
        a = ov.to_widget(210, 80).toPoint()
        b = ov.to_widget(300, 220).toPoint()
        assert all(image.pixelColor(x, y).alpha() == 0
                   for x in range(min(a.x(), b.x()), max(a.x(), b.x()))
                   for y in range(min(a.y(), b.y()), max(a.y(), b.y())))
        toggle(1)
        assert alpha_at(250, 100) > 0
        toggle(1)
        assert alpha_at(250, 100) == 0
        assert len(page.holder.d['cores']) == 1
    finally:
        page.shutdown()
        w.close()


def test_fx_all_hidden_before_regions_entry(app, env, monkeypatch, tmp_path):
    import tifffile
    from block01.qt import QtCore, QtTest
    from test_step1_preseg_run_ui import _window

    ctx, _ = env
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    rois = [dict(name=name, bbox_fullres=[0, 120, x, x + 60],
                 polygon_fullres=[[x, 0], [x + 60, 0], [x + 60, 120], [x, 120]])
            for name, x in [('A', 0), ('B', 60)]]
    parents = [dict(bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]
    try:
        tifffile.imwrite(w._step0.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        w._step0._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois, w._active_roi = rois, rois[0]
        w._sync_step0_roi_blocks()
        monkeypatch.setattr(w, '_handoff_ready', lambda *args: 'ready')
        monkeypatch.setattr(w, '_regions_context', lambda: dict(ctx, shape=(128, 128), full_wsi=False,
                                                                parent=parents[0], parents=parents))
        w.show()
        for i in range(2):
            strip = w._step0._roi_strip
            QtTest.QTest.mouseClick(strip.buttons[i], QtCore.Qt.RightButton)
            strip._context_menu.actions()[0].trigger()
        w._go_to_regions()
        page = w._regions
        assert page.cores.btn_find.isEnabled()
        assert not page.cores.table.isEnabled()
        assert not page.exclusions.isEnabled()
        assert not page.btn_save.isEnabled()
        assert not page.btn_merge.isEnabled()
        assert all(not button.isEnabled() for button in page.family_buttons.values())
    finally:
        w.close()


def test_real_window_hidden_entry_find_show_and_numbering(app, env, monkeypatch, tmp_path):
    import tifffile
    from block01.core.tma import dearray
    from block01.core.regions import numbering as N
    from block01.qt import QtCore, QtGui, QtTest, QtWidgets
    from block01.qt.QtCore import Qt
    from test_step1_preseg_run_ui import _window
    from test_tma_f3_page import _wait

    ctx, xlsx = env
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    rois = [dict(name=name, bbox_fullres=[0, 120, x, x + 60],
                 polygon_fullres=[[x, 0], [x + 60, 0], [x + 60, 120], [x, 120]])
            for name, x in [('A', 0), ('B', 60)]]
    parents = [dict(bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]
    try:
        tifffile.imwrite(w._step0.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        w._step0._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois, w._active_roi = rois, rois[0]
        w._sync_step0_roi_blocks()
        monkeypatch.setattr(w, '_handoff_ready', lambda *args: 'ready')
        monkeypatch.setattr(w, '_regions_context', lambda: dict(ctx, shape=(128, 128), full_wsi=False,
                                                                parent=parents[0], parents=parents))
        monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileName', staticmethod(lambda *a, **k: (xlsx, '')))
        w.resize(1300, 850)
        w.show()
        app.processEvents()
        def toggle(strip, index):
            QtTest.QTest.mouseClick(strip.buttons[index], Qt.RightButton)
            strip._context_menu.actions()[0].trigger()
            app.processEvents()
        toggle(w._step0._roi_strip, 1)
        w._go_to_regions()
        app.processEvents()
        page = w._regions
        assert w._current_step == w.REGIONS_STEP
        page.frame.left_tabs.setCurrentWidget(page.cores)
        result = {'schema_version': 2, 'level': 0, 'channel': 'DAPI', 'params': {}, 'core_diameter_px': 20,
                  'candidates': [{'candidate_id': 1, 'cy': 50, 'cx': 60, 'radius': 30, 'area': 2400,
                                  'outline': [[30, 30], [90, 30], [90, 70], [30, 70]]},
                                 {'candidate_id': 2, 'cy': 100, 'cx': 30, 'radius': 8, 'area': 200}]}
        rec = dearray.save_candidates(ctx['workspace_dir'], result, ctx['slide_id'])
        page.edit(D.append_candidates, dict(rec, candidates=rec['candidates'][:1]), parents)
        assert len(page.holder.d['cores']) == 1
        ov = w._regions_view.overlay
        ov.vb.setRange(QtCore.QRectF(0, 0, 120, 120), padding=0)
        app.processEvents()
        def alpha_at(overlay, x, y):
            image = QtGui.QImage(overlay.size(), QtGui.QImage.Format_ARGB32_Premultiplied)
            image.fill(Qt.transparent)
            painter = QtGui.QPainter(image)
            painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
            overlay._paint_static(painter, overlay.canvas_transform())
            painter.end()
            p = overlay.to_widget(x, y).toPoint()
            return max(image.pixelColor(p.x() + dx, p.y() + dy).alpha()
                       for dx in range(-2, 3) for dy in range(-2, 3))
        assert alpha_at(ov, 45, 30) > 0
        assert alpha_at(ov, 75, 30) == 0
        page.cores.btn_map.click()
        uid = next(iter(page.holder.d['cores']))
        record = next(r for r in page.cores.records() if r['occupied'])
        page.edit(N.apply_binding, N.plan_binding(page.holder.d, [uid], [record]), 'single')
        extra = page.edit(D.add_piece, [[5, 5], [10, 5], [10, 10], [5, 10]])
        page.edit(D.merge, uid, extra)
        # The right-click offers numbering before hiding the last ROI.
        actions = []
        def capture_menu():
            menu = QtWidgets.QApplication.activePopupWidget()
            if menu is not None:
                actions.extend(a.text() for a in menu.actions())
                menu.close()
        QtCore.QTimer.singleShot(0, capture_menu)
        pos = ov.to_widget(45, 50).toPoint()
        QtTest.QTest.mouseClick(ov.viewport(), Qt.RightButton, pos=pos)
        app.processEvents()
        assert 'Confirm number' in actions and 'Remove number' in actions
        toggle(page._roi_strip, 0)
        before, revision = copy.deepcopy(page.holder.d), page.holder.revision
        actions.clear()
        QtCore.QTimer.singleShot(0, capture_menu)
        QtTest.QTest.mouseClick(ov.viewport(), Qt.RightButton, pos=pos)
        app.processEvents()
        assert 'Confirm number' not in actions and 'Remove number' not in actions
        assert page.holder.d == before and page.holder.revision == revision
        QtTest.QTest.mouseClick(w._step1_lbl, Qt.LeftButton)
        QtTest.QTest.mouseClick(w._regions_lbl, Qt.LeftButton)
        assert w._current_step == w.REGIONS_STEP
        page.cores.btn_find.click()
        _wait(app, lambda: not page.cores._detecting)
        assert len(page.holder.d['cores']) == 2
        toggle(page._roi_strip, 0)
        app.processEvents()
        ov = w._regions_view.overlay
        assert ov is not None and ov.viewport() is w._regions_view.view().graphics.viewport()
        ov.vb.setRange(QtCore.QRectF(0, 0, 120, 120), padding=0)
        app.processEvents()
        assert alpha_at(ov, 45, 30) > 0
    finally:
        w.close()


def test_hidden_unclassified_mask_blocks_step1(app, env, monkeypatch, tmp_path):
    import tifffile
    from block01.qt import QtCore, QtTest
    from block01.qt.QtCore import Qt
    from test_step1_preseg_run_ui import _window

    ctx, _ = env
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    roi = dict(name='A', bbox_fullres=[0, 120, 0, 120],
               polygon_fullres=[[0, 0], [120, 0], [120, 120], [0, 120]])
    try:
        tifffile.imwrite(w._step0.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        w._step0._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._rois, w._active_roi = [roi], roi
        w._sync_step0_roi_blocks()
        w._refresh_roi_strip()
        monkeypatch.setattr(w, '_handoff_ready', lambda *args: 'ready')
        monkeypatch.setattr(w, '_regions_context', lambda: dict(ctx, shape=(128, 128), full_wsi=False,
                                                                parent=roi, parents=[roi]))
        w.show()
        w._go_to_regions()
        page = w._regions
        page.frame.left_tabs.setCurrentWidget(page.exclusions)
        next(a for a in page.family_buttons['Mask'].menu().actions() if a.data() == 'circle').trigger()
        overlay = w._regions_view.overlay
        overlay.vb.setRange(QtCore.QRectF(0, 0, 120, 120), padding=0)
        app.processEvents()
        start, end = overlay.to_widget(20, 20).toPoint(), overlay.to_widget(40, 40).toPoint()
        QtTest.QTest.mousePress(overlay.viewport(), Qt.LeftButton, pos=start)
        QtTest.QTest.mouseMove(overlay.viewport(), end)
        QtTest.QTest.mouseRelease(overlay.viewport(), Qt.LeftButton, pos=end)
        assert len(page.holder.d['exclusions']) == 1
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        before, revision = copy.deepcopy(page.holder.d), page.holder.revision
        QtTest.QTest.mouseClick(w._step1_lbl, Qt.LeftButton)
        assert w._current_step == w.REGIONS_STEP
        assert page.holder.d == before and page.holder.revision == revision
        assert page.cores.lbl_info.text() == 'All ROIs are hidden'
        assert K.load_saved(ctx['workspace_dir'], ctx['slide_id']) is None
    finally:
        w.close()


def test_fx_all_roi_core_colours_and_rows(app, env, monkeypatch):
    from block01.core.regions import display
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200, 400)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents,
                            visible_rois=parents[:2], hidden_rois=parents[2:]), xlsx), monkeypatch, find=False)
    try:
        rec = {'slide_id': ctx['slide_id'], 'version': 1, 'core_diameter_px': 40,
               'candidates': [{'candidate_id': i, 'cy': 100, 'cx': x, 'radius': 20, 'area': 1300}
                              for i, x in enumerate((100, 300, 500), 1)]}
        page.edit(D.append_candidates, rec, parents)
        uids = list(page.holder.d['cores'])
        rows = [r for r in page.cores.table._rows if r['kind'] == 'core']
        assert [r['id'] for r in rows] == uids
        items, *_ = page.cores.draw_parts()
        colours = {it['owner']: it['color'] for it in items if 'owner' in it}
        assert [colours[u] for u in uids] == [display.GREEN, display.GREEN, display.YELLOW]
        D.set_core_run(page.holder.d, uids[1], False)
        assert next(it['color'] for it in page.cores.draw_parts()[0] if it.get('owner') == uids[1]) == display.YELLOW
    finally:
        page.shutdown()


def test_fx_crossing_hidden_and_map(app, env, monkeypatch):
    from block01.core.regions import numbering as N, display
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents,
                            visible_rois=parents[:1], hidden_rois=parents[1:]), xlsx), monkeypatch, find=False)
    try:
        page.cores.btn_map.click()
        rec = candidates(ctx['slide_id'], [[190, 80], [210, 80], [210, 120], [190, 120]])
        page.cores._detect_done(page.cores._gen, rec)
        uid = next(iter(page.holder.d['cores']))
        record = next(r for r in page.cores.records() if r['occupied'])
        key = record['position_key']
        assert page.holder.d['positions'][key]['run'] is True
        page.edit(N.apply_binding, N.plan_binding(page.holder.d, [uid], [record]), 'single')
        rows = [r for r in page.cores.table._rows if r['id'] == key]
        assert len(rows) == 1 and 'Multi-ROI' in rows[0]['status']
        assert rows[0]['scope_editable']
        page.holder.d['cores'][uid]['mapping'] = 'review'
        assert next(it['color'] for it in page.cores.draw_parts()[0] if it.get('owner') == uid) == display.YELLOW
        D.set_run(page.holder.d, key, False)
        K.save_draft(ctx['project_dir'], page.holder.d)
        loaded = K.load_draft(ctx['project_dir'], ctx['slide_id'])
        assert loaded['positions'][key]['run'] is False
    finally:
        page.shutdown()


def test_fx_full_wsi_find_resets_position_run(app, env, monkeypatch):
    from block01.qt import QtTest
    from block01.qt.QtCore import Qt, QPoint
    from block01.ui.theme import dialogs
    from test_tma_f3_page import _centre, _set_target, _wait
    page = _page(app, env, monkeypatch)
    try:
        page.frame.left_tabs.setCurrentWidget(page.cores)
        _set_target(page, 'X1-Y01', 'X1-Y01')
        page.ctl.click(*_centre(1, 1))
        page.cores.numbering.btn_confirm.click()
        key = next(c['position_key'] for c in page.holder.d['cores'].values() if c['position_key'])
        table = page.cores.table
        row = next(i for i, r in enumerate(table._rows) if r['id'] == key)
        grid = table.table
        grid.scrollToItem(grid.item(row, 0))
        app.processEvents()
        rect = grid.visualItemRect(grid.item(row, 0))
        QtTest.QTest.mouseClick(grid.viewport(), Qt.LeftButton, pos=QPoint(rect.left() + 10, rect.center().y()))
        assert page.holder.d['positions'][key]['run'] is False
        confirmed = []
        monkeypatch.setattr(dialogs, 'confirm_danger', lambda *a, **k: confirmed.append(a[2]) or True)
        page.cores.btn_find.click()
        _wait(app, lambda: not page.cores._detecting)
        assert confirmed and 'Run is reset to on' in confirmed[0]
        _set_target(page, 'X1-Y01', 'X1-Y01')
        page.ctl.click(*_centre(1, 1))
        page.cores.numbering.btn_confirm.click()
        assert any(c['position_key'] == key for c in page.holder.d['cores'].values())
        assert page.holder.d['positions'][key]['run'] is True
    finally:
        page.shutdown()
