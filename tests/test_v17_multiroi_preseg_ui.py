"""Synthetic window checks for workspace pre-segmentation."""
import json
from types import SimpleNamespace

from block01.ui import main_window as mw
from test_step1_preseg_run_ui import _quiet, _vals, _window, app, SD  # noqa: F401


def test_all_hidden_runs(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    _quiet(monkeypatch)
    jobs = []
    class Job:
        def __init__(self, root, run, factory, **kwargs):
            self.run = run
            jobs.append(self)
        def start(self):
            pass
        def is_running(self):
            return False
        def close(self):
            pass
    monkeypatch.setattr(mw, 'PresegRunJob', Job)
    monkeypatch.setattr(mw, 'open_corrected_channel_array', lambda *args: None)
    try:
        w._rois = [dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
                   dict(name='B', bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
        w._roi_slide_id = 'slide'
        w._active_roi = None
        w._disabled_region_ids = {w._roi_id(r) for r in w._rois}
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi'}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        w._preseg_methods.adopt(SD, _vals(SD))
        w._preseg_methods.btn_run.click()
        assert len(jobs) == 1
        assert set(jobs[0].run['rois']) == w._disabled_region_ids
        assert {p['region_id'] for p in jobs[0].run['patches']} == w._disabled_region_ids
    finally:
        w.close()


def test_unusable_cores_name_the_roi_and_leave_no_run(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    messages = _quiet(monkeypatch)
    monkeypatch.setattr(mw, 'open_corrected_channel_array', lambda *args: None)
    try:
        w._rois = [dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
                   dict(name='B', bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
        w._roi_slide_id = 'slide'
        w._active_roi = w._rois[0]
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi'}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        monkeypatch.setattr(w, '_preseg_regions', lambda methods, fusion, roi, **kwargs:
                            (None, 'unusable') if roi['bbox_fullres'][0] == 64 else (None, ''))
        w._preseg_methods.adopt(SD, _vals(SD))
        w._preseg_methods.btn_run.click()
        assert messages[-1] == 'Cannot run on ROI “B”: unusable.'
        assert w._preseg_run is None
        assert w._preseg_job is None
    finally:
        w.close()


def test_regions_line_counts_cores_once(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch)
    try:
        paths = []
        for i, cores in enumerate(([{'uid': 'a'}, {'uid': 'b'}],
                                   [{'uid': 'b'}, {'uid': 'c'}])):
            path = tmp_path / f'regions_{i}.json'
            path.write_text(json.dumps({'cores': cores, 'omitted': [
                {'uid': 'c', 'reason': 'outside_region'},
                {'uid': 'd', 'reason': 'qc_excluded'}]}))
            paths.append(str(path))
        entry = lambda path: {'path': path, 'workspace_dir': str(tmp_path),
                              'cores': 2, 'omitted': 1}
        run = {'rois': {'a': {'regions': {'nuclear': entry(paths[0]),
                                           'whole': entry(paths[0])}},
                        'b': {'regions': {'nuclear': entry(paths[1])}}}}
        assert w._preseg_regions_line(run) == 'Regions: 3 cores, 1 ticked not run (see the terminal)'
    finally:
        w.close()


def test_run_over_two_rois_equals_two_single_runs(app, tmp_path, monkeypatch):
    import numpy as np
    from block01.ui.step1_presegmentation import run_job
    from test_step1_preseg_run_ui import _wait
    captured = {}
    class Loader:
        ch_map = {'DAPI': 0, 'CD3': 1}
        def set_corrected_roi(self, name, bbox):
            self.name = name
        def read_region(self, ch, y0, y1, x0, x1, **kwargs):
            return np.full((y1-y0, x1-x0), 60 if self.name == 'A' else 180, np.uint8)
    class Engine:
        proc = None
        def __init__(self, engine, **kwargs):
            self.engine = engine
        def start(self):
            return {'identity': {'engine': self.engine}, 'device': 'cpu'}
        def run(self, tasks, on_settle):
            for task in tasks:
                image = np.load(task['input'])
                captured[task['task_id']] = image.copy()
                mask = np.ones(image.shape[:2], dtype=np.uint32)
                path = task['input'] + '.mask.npy'
                np.save(path, mask)
                record = task['input'] + '.json'
                with open(record, 'w') as f:
                    json.dump({'nucleus': {'status': 'ok', 'path': path}}, f)
                on_settle(task['task_id'], 'ok', record)
    monkeypatch.setattr(run_job, 'EngineProcess', Engine)
    monkeypatch.setattr(mw, 'open_loader', lambda spec: Loader())
    monkeypatch.setattr(mw, 'open_corrected_channel_array', lambda *args: None)
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    _quiet(monkeypatch)
    monkeypatch.setattr(mw, 'open_loader', lambda spec: (lambda loader: (loader.set_corrected_roi(spec['roi_name'], spec['roi_bbox']), loader)[1])(Loader()))
    try:
        rois = [dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
                dict(name='B', bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
        w._rois, w._roi_slide_id, w._active_roi = rois, 'slide', rois[0]
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi'}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        w._preseg_methods.adopt(SD, _vals(SD))
        w._preseg_methods.btn_run.click()
        _wait(w, timeout=20)
        multi_inputs = {k: v.copy() for k, v in captured.items()}
        multi_masks = {k: np.load(r['nucleus']['path']).copy() for k, r in w._preseg_records.items()}
        assert len(multi_inputs) == 2 and len(multi_masks) == 2
        for i, roi in enumerate(rois):
            w._rois, w._active_roi = [roi], roi
            w._preseg_run, w._preseg_records = None, {}
            w._preseg_patches.set_selected_ids([i + 1])
            w._preseg_methods.btn_run.click()
            _wait(w, timeout=20)
            tid, rec = next(iter(w._preseg_records.items()))
            np.testing.assert_array_equal(captured[tid], multi_inputs[tid])
            np.testing.assert_array_equal(np.load(rec['nucleus']['path']), multi_masks[tid])
    finally:
        w.close()


def test_second_run_keeps_and_recomputes_only_the_changed_roi(app, tmp_path, monkeypatch):
    from block01.seg_runner import engines
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    _quiet(monkeypatch)
    jobs = []
    class Job:
        def __init__(self, root, run, factory, **kwargs):
            self.run, self.reused = run, kwargs.get('reused', {})
            jobs.append(self)
        def start(self): pass
        def is_running(self): return False
        def close(self): pass
    monkeypatch.setattr(mw, 'PresegRunJob', Job)
    tokens = {'A': 'one', 'B': 'one'}
    monkeypatch.setattr(mw, 'open_corrected_channel_array', lambda path, ch, name:
        SimpleNamespace(shape=(64, 64), dtype='uint16', attrs={'source_identity': tokens[name]}))
    monkeypatch.setattr(engines, 'behavior_identity', lambda engine: {'engine': engine})
    try:
        rois = [dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
                dict(name='B', bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
        w._rois, w._roi_slide_id, w._active_roi = rois, 'slide', rois[0]
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi', 'corrected_decisions': {'DAPI': 'tophat'}}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        w._preseg_methods.adopt(SD, _vals(SD))
        w._preseg_methods.btn_run.click()
        first = jobs[-1].run
        mask = tmp_path / 'mask.npy'
        mask.write_bytes(b'synthetic')
        records = {}
        for task in first['tasks']:
            record = dict(task, status='ok', source=first['rois'][task['region_id']]['source'],
                          fusion_settings_hash=first['fusion']['hash'], halo_px=first['halo_px'],
                          engine_identity={'engine': engines.METHOD_ENGINE[task['method']]},
                          nucleus={'status': 'ok', 'path': str(mask)})
            records[task['task_id']] = record
        w._preseg_records = records
        w._preseg_job = None
        w._preseg_methods.set_running(False)
        tokens['B'] = 'two'
        w._preseg_methods.btn_run.click()
        assert len(jobs) == 2
        kept = list(jobs[-1].reused.values())
        assert len(kept) == 1 and kept[0]['region_id'] == w._roi_id(rois[0])
    finally:
        w.close()


def _finished_multi_window(app, tmp_path, monkeypatch):
    from block01.core import preseg_run
    import test_preseg_contract as contract
    w = _window(app, tmp_path, monkeypatch)
    _quiet(monkeypatch)
    rois = [dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
            dict(name='B', bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
    w._rois, w._roi_slide_id, w._active_roi = rois, 'slide', rois[0]
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'analysis_region_type': 'roi'}))
    w._settings_binding = lambda: {'manifest_path': str(manifest)}
    monkeypatch.setattr(mw, 'open_corrected_channel_array', lambda *args: None)
    owners = {}
    for roi in rois:
        _, source, _ = w._preseg_source(roi)
        owners[w._roi_id(roi)] = {'name': roi['name'], 'roi': {'bbox_fullres': roi['bbox_fullres'][:],
                                                                  'polygon_fullres': None},
                                  'bounds': roi['bbox_fullres'][:], 'source': source}
    run, rdir = contract._run_on_disk(w._preseg_runs_root(), 'cellpose_nuclei_dapi',
                                     contract.COMBOS['cellpose_nuclei_dapi'])
    run['rois'], run['patches'] = owners, []
    run['source'] = {'pixel_key': preseg_run.combined_pixel_key(
        {rid: owner['source']['pixel_key'] for rid, owner in owners.items()})}
    preseg_run.write_run(w._preseg_runs_root(), run)
    w._preseg_run, w._preseg_records = run, preseg_run.load_records(rdir)
    w._start_results_for_run(run['combos'])
    return w, rois, run, rdir


def test_use_and_stale_ignore_focus_and_visibility(app, tmp_path, monkeypatch):
    w, rois, run, _ = _finished_multi_window(app, tmp_path, monkeypatch)
    try:
        assert w._on_preseg_use(run['combos'][0]['combo_id'])
        w._active_roi = rois[1]
        w._disabled_region_ids = {w._roi_id(r) for r in rois}
        w._refresh_preseg_results()
        assert w._preseg_selected is not None
        assert w._preseg_selection_valid()[0]
        rois[1]['bbox_fullres'][0] += 1
        w._refresh_preseg_results()
        assert w._preseg_selected is None
    finally:
        w.close()


def test_restore_after_reopening(app, tmp_path, monkeypatch):
    from block01.utils import run_store
    w, rois, run, rdir = _finished_multi_window(app, tmp_path, monkeypatch)
    try:
        cid = run['combos'][0]['combo_id']
        assert w._on_preseg_use(cid)
        run_store.publish(rdir)
        w._active_roi = rois[1]
        w._disabled_region_ids = {w._roi_id(r) for r in rois}
        w._preseg_run, w._preseg_records, w._preseg_selected = None, {}, None
        assert w._rm_restore_preseg({'run_dir': rdir, 'used_combo': cid})
        assert w._preseg_selected['combo_id'] == cid
        assert w._preseg_selection_valid()[0]
    finally:
        w.close()


def test_products_opened_once_per_roi(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    _quiet(monkeypatch)
    calls = []
    class Job:
        def __init__(self, *args, **kwargs): pass
        def start(self): pass
        def is_running(self): return False
        def close(self): pass
    monkeypatch.setattr(mw, 'PresegRunJob', Job)
    def product(path, ch, name):
        calls.append((name, ch))
        return None
    monkeypatch.setattr(mw, 'open_corrected_channel_array', product)
    try:
        rois = [dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
                dict(name='B', bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
        w._rois, w._roi_slide_id, w._active_roi = rois, 'slide', rois[0]
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi',
                                        'corrected_decisions': {'DAPI': 'tophat', 'CD3': 'tophat'}}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        w._preseg_methods.adopt(SD, _vals(SD))
        w._preseg_methods.btn_run.click()
        assert sorted(calls) == [('A', 'CD3'), ('A', 'DAPI'), ('B', 'CD3'), ('B', 'DAPI')]
    finally:
        w.close()


def test_single_roi_run_file_unchanged(app, tmp_path, monkeypatch):
    from block01.core import preseg_run
    w = _window(app, tmp_path, monkeypatch)
    _quiet(monkeypatch)
    class Job:
        def __init__(self, root, run, factory, **kwargs):
            self.root, self.run = root, run
        def start(self): preseg_run.write_run(self.root, self.run)
        def is_running(self): return False
        def close(self): pass
    monkeypatch.setattr(mw, 'PresegRunJob', Job)
    monkeypatch.setattr(mw, 'open_corrected_channel_array', lambda *args: None)
    try:
        roi = dict(name='A', bbox_fullres=[0, 64, 0, 64], polygon_fullres=None)
        w._rois, w._roi_slide_id, w._active_roi = [roi], 'slide', roi
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi'}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        w._preseg_methods.adopt(SD, _vals(SD))
        w._preseg_methods.btn_run.click()
        run = preseg_run.read_run(preseg_run.run_dir(w._preseg_runs_root(), w._preseg_run['run_id']))
        assert set(run) == {'run_id', 'created_at', 'patches', 'combos', 'tasks',
                            'fusion', 'source', 'halo_px', 'bounds', 'roi'}
        assert all('region_id' not in p for p in run['patches'])
    finally:
        w.close()


def test_a_result_opens_no_product_again(app, tmp_path, monkeypatch):
    w, rois, run, _ = _finished_multi_window(app, tmp_path, monkeypatch)
    try:
        w._refresh_preseg_results()
        calls = []
        monkeypatch.setattr(w, '_preseg_source', lambda *a, **k: calls.append(a) or (None, None, None))
        w._on_preseg_record(dict(next(iter(w._preseg_records.values())), run_id=run['run_id']))
        assert calls == []
        w._refresh_preseg_results()                    # anything else asks the live sources
        assert len(calls) == 2
    finally:
        w.close()


def _montage_multi(app, tmp_path, monkeypatch):
    w, rois, run, _ = _finished_multi_window(app, tmp_path, monkeypatch)
    run['patches'] = [dict(id=i + 1, name=f'P{i+1}', bbox=[i*64, i*64+32, i*64, i*64+32],
                           region_id=w._roi_id(roi)) for i, roi in enumerate(rois)]
    w._show_montage_patches()
    return w, rois, run


def test_montage_lays_out_shown_rois_only(app, tmp_path, monkeypatch):
    w, rois, run = _montage_multi(app, tmp_path, monkeypatch)
    try:
        w._disabled_region_ids.add(w._roi_id(rois[0]))
        w._show_montage_patches()
        assert w._preseg_montage.bboxes() == [tuple(run['patches'][1]['bbox'])]
    finally:
        w.close()


def _outline_requests(w, monkeypatch, rois, run):
    """An `ok` record per patch, and a supply that counts the extractions."""
    asked = []
    w._preseg_records = {f't{i}': dict(task_id=f't{i}', run_id=run['run_id'], combo_id=run['combos'][0]['combo_id'],
                                       patch_bbox=p['bbox'], status='ok', region_id=p['region_id'],
                                       nucleus=dict(status='ok', path=f'm{i}', count=1))
                         for i, p in enumerate(run['patches'])}
    w._montage_outlined = {}
    supply = w._montage_supply()
    monkeypatch.setattr(type(supply), 'request_outlines', lambda self, key, path: asked.append(path))
    w._montage_sync_outlines()
    return asked


def test_montage_hide_show_extracts_nothing_again(app, tmp_path, monkeypatch):
    w, rois, run, _ = _montage_with_supply(app, tmp_path, monkeypatch)
    try:
        asked = _outline_requests(w, monkeypatch, rois, run)
        assert asked == ['m0', 'm1']
        for hidden in ({w._roi_id(rois[0])}, set()):
            w._disabled_region_ids = hidden
            w._show_montage_patches()
            w._montage_sync_outlines()
        assert len(w._preseg_montage.bboxes()) == 2 and asked == ['m0', 'm1']
        assert len(w._preseg_montage.results) == 2
    finally:
        w.close()


def test_hidden_outlines_come_back_after_leaving_step1(app, tmp_path, monkeypatch):
    w, rois, run, _ = _montage_with_supply(app, tmp_path, monkeypatch)
    try:
        asked = _outline_requests(w, monkeypatch, rois, run)
        w._disabled_region_ids = {w._roi_id(rois[1])}
        w._show_montage_patches()
        w._close_montage_supply()                    # what leaving Step1 does
        w._montage_supply()
        w._montage_sync_outlines()
        assert asked == ['m0', 'm1', 'm1']           # only what was never drawn
    finally:
        w.close()


def test_montage_survives_a_removed_roi(app, tmp_path, monkeypatch):
    w, rois, run = _montage_multi(app, tmp_path, monkeypatch)
    try:
        w._rois = rois[1:]
        w._show_montage_patches()
        assert w._preseg_montage.bboxes() == [tuple(run['patches'][1]['bbox'])]
    finally:
        w.close()


def _montage_with_supply(app, tmp_path, monkeypatch):
    w, rois, run = _montage_multi(app, tmp_path, monkeypatch)
    raw = SimpleNamespace(num_levels=1, level_downsample=lambda level: 1,
                          level_downsample_yx=lambda level: (1, 1),
                          read_region=lambda ch, level, y0, y1, x0, x1: (__import__("numpy").zeros((y1-y0, x1-x0)), (y0, x0)))
    monkeypatch.setattr(w, '_montage_provider', lambda: raw)
    monkeypatch.setattr(w, '_start_montage_gpu', lambda: False)
    supply = w._montage_supply()
    return w, rois, run, supply


def test_montage_reads_each_patch_from_its_roi(app, tmp_path, monkeypatch):
    import numpy as np
    from block01.utils import calibration_source
    from block01.ui.step1_presegmentation.montage_supply import spec_hash
    from test_step1_montage_view import OVERLAY
    class Product(np.ndarray):
        pass
    def product(path, ch, name):
        a = np.full((64, 64), 50 if name == 'A' else 200, np.uint16).view(Product)
        a.attrs = {'roi_bbox_fullres': [0, 64, 0, 64] if name == 'A' else [64, 128, 64, 128]}
        return a
    monkeypatch.setattr(calibration_source, 'open_corrected_channel_array', product)
    w, rois, run, supply = _montage_with_supply(app, tmp_path, monkeypatch)
    try:
        w._corrected_decisions = {'DAPI': 'tophat'}
        w._corrected_zarr_path = str(tmp_path / 'corrected')
        supply = w._montage_supply()
        for p, expected in zip(run['patches'], (50, 200)):
            provider = supply.providers[tuple(p['bbox'])]
            values, _ = provider.read_region('DAPI', 0, *p['bbox'])
            np.testing.assert_array_equal(values, np.full((32, 32), expected))
            req = {'bbox': tuple(p['bbox']), 'level': 0, 'spec': OVERLAY, 'stride': 1,
                   'spec_hash': spec_hash(OVERLAY), 'gen': 0}
            assert supply._compose(req)[0] is not None
    finally:
        w.close()


def test_montage_supply_kept_on_focus_change(app, tmp_path, monkeypatch):
    w, rois, run, supply = _montage_with_supply(app, tmp_path, monkeypatch)
    try:
        w._active_roi = rois[1]
        assert w._montage_supply() is supply
    finally:
        w.close()


def test_montage_before_a_run_reads_each_patch_from_its_roi(app, tmp_path, monkeypatch):
    from block01.ui.step0.roi_context_model import Patch
    w, rois, run, _ = _montage_with_supply(app, tmp_path, monkeypatch)
    try:
        w._preseg_run = None
        w._on_patches([Patch((0, 32, 0, 32), 1, ''), Patch((64, 96, 64, 96), 2, '')])
        w._preseg_patches.set_selected_ids([1, 2])
        w._disabled_region_ids.add(w._roi_id(rois[1]))
        supply = w._montage_supply()
        names = {box: p.source_table._roi_name for box, p in supply.providers.items()}
        assert names == {(0, 32, 0, 32): 'A', (64, 96, 64, 96): 'B'}
        key = w._preseg_current()[0]
        w._active_roi = rois[1]
        assert w._preseg_current()[0] == key and w._montage_supply() is supply
        w._active_roi = None
        assert w._preseg_current()[0] == key and w._montage_supply() is supply
    finally:
        w.close()


def test_montage_keeps_a_frozen_run_with_tuple_polygons(app, tmp_path, monkeypatch):
    w, rois, run = _montage_multi(app, tmp_path, monkeypatch)
    try:
        poly = [[0, 0], [64, 0], [64, 64], [0, 64]]
        run['rois'][w._roi_id(rois[0])]['roi']['polygon_fullres'] = poly
        rois[0]['polygon_fullres'] = [tuple(float(v) for v in p) for p in poly]
        rid = w._roi_id(rois[0])
        old = run['patches'][0]['region_id']
        run['rois'][rid] = run['rois'].pop(old)
        run['patches'][0]['region_id'] = rid
        assert len(w._montage_patches()) == 2
    finally:
        w.close()


def test_regions_line_says_newer_only_when_it_is(app, tmp_path, monkeypatch):
    from block01.core.regions import lock
    w, rois, run, _ = _finished_multi_window(app, tmp_path, monkeypatch)
    try:
        frozen, saved = tmp_path / 'frozen.json', tmp_path / 'saved.json'
        frozen.write_text(json.dumps(dict(cores=[dict(uid='a'), dict(uid='b')], omitted=[],
                                          regions=dict(content_sha256='S1'))))
        saved.write_text(json.dumps(dict(content_sha256='S1')))
        monkeypatch.setattr(lock, 'saved_path', lambda workspace: str(saved))
        for owner in run['rois'].values():
            owner['regions'] = {'nucleus': dict(path=str(frozen), cores=1, omitted=0, workspace_dir=str(tmp_path))}
        assert w._preseg_regions_line(run) == 'Regions: 2 cores'
        saved.write_text(json.dumps(dict(content_sha256='S2 now')))
        assert w._preseg_regions_line(run) == 'Regions: 2 cores · a newer Regions Save exists'
    finally:
        w.close()


def test_old_preview_reads_the_patch_owners_product(app, tmp_path, monkeypatch):
    """Two ROIs whose boxes overlap: the patch lies in both boxes, in B only."""
    import numpy as np
    import zarr
    from block01.core.io_loader import OMETIFFLoader
    from block01.ui.step0.roi_context_model import Patch
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        store = str(tmp_path / 'corrected.zarr')
        g = zarr.open_group(store, mode='w')
        g.attrs['mode'] = 'roi_only'
        w._rois = [dict(name='A', bbox_fullres=[0, 60, 0, 60],
                        polygon_fullres=[[0, 0], [60, 0], [60, 10], [10, 10], [10, 60], [0, 60]]),
                   dict(name='B', bbox_fullres=[15, 60, 15, 60],
                        polygon_fullres=[[15, 15], [60, 15], [60, 60], [15, 60]])]
        for value, roi in enumerate(w._rois, 5):
            y0, y1, x0, x1 = roi['bbox_fullres']
            group = g.create_group(roi['name'])
            group.attrs.update(roi_name=roi['name'], bbox_fullres=roi['bbox_fullres'])
            group.create_dataset('DAPI', shape=(y1 - y0, x1 - x0), dtype='f4')[:] = value
        loader = OMETIFFLoader.__new__(OMETIFFLoader)
        loader.__dict__.update(_corrected_roi=None)
        seen = []
        class Reader:
            def __init__(self, idx, loader, *a, **k):
                seen.append((loader, loader.__dict__.get('_corrected_roi')))
                raise RuntimeError('seen')
        monkeypatch.setattr(mw, 'PreviewLoaderThread', Reader)
        w.loader, w._corrected_zarr_path = loader, store
        w._all_patches = [Patch((30, 40, 30, 40), 1, '')]
        w._preview_patch_idx = 0
        try:
            w._start_loader_for(0, ['DAPI'])
        except RuntimeError:
            pass
        assert seen and seen[0][0] is not loader and seen[0][1] == ('B', (15, 60, 15, 60))
        assert loader._corrected_roi is None         # the shared reader is untouched
    finally:
        w.loader = None
        w.close()
