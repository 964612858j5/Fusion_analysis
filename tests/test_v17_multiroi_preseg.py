import pytest
from block01.core import preseg_run


def test_owners_and_staleness():
    a = {"roi": {"bbox_fullres": [0, 10, 0, 10]}, "channels": {"DAPI": {"decision": "original"}}}
    b = {"roi": {"bbox_fullres": [0, 10, 10, 20]}, "channels": {"DAPI": {"decision": "original"}}}
    run = {"rois": {"a": {"source": {"pixel_identity": a}}, "b": {"source": {"pixel_identity": b}}}, "fusion": {"hash": "f"}}
    assert preseg_run.owner(run, {"region_id": "b"}) is run["rois"]["b"]
    assert not preseg_run.is_stale(run, None, "f", {"a": a, "b": b})
    assert preseg_run.is_stale(run, None, "f", {"a": a})
    assert preseg_run.is_stale(run, None, "changed", {"a": a, "b": b})
    changed = dict(b, roi={"bbox_fullres": [0, 10, 11, 20]})
    assert preseg_run.is_stale(run, None, "f", {"a": a, "b": changed})
    correction = dict(b, channels={"DAPI": {"decision": "corrected"}})
    assert not preseg_run.is_stale(run, None, "f", {"a": a, "b": correction})
    assert preseg_run.combined_pixel_key({"a": "1", "b": "2"}) == preseg_run.combined_pixel_key({"b": "2", "a": "1"})


@pytest.mark.parametrize("method", ["stardist_nuclei_dapi", "cellpose_nuclei_dapi", "mesmer_nuclei"])
@pytest.mark.parametrize("mode", ["roi", "tma"])
def test_two_rois_match_single_roi_inputs_and_masks(tmp_path, monkeypatch, method, mode):
    import json
    import numpy as np
    from test_preseg_run import _job_run, _vals
    from block01.ui.step1_presegmentation import run_job

    import weakref
    from block01.core import preseg_input
    refs = []
    original_mask = preseg_input.RoiMask
    def checked_mask(*args):
        assert not any(ref() is not None for ref in refs)
        mask = original_mask(*args)
        refs.append(weakref.ref(mask))
        return mask
    monkeypatch.setattr(preseg_input, 'RoiMask', checked_mask)
    captured = {}
    class Loader:
        def __init__(self):
            self.name = None
            self.ch_map = {"DAPI": 0, "CD3": 1}
        def set_corrected_roi(self, name, bbox):
            self.name = name
        def read_region(self, ch, y0, y1, x0, x1, downsample=1, normalize=False):
            return np.full((y1-y0, x1-x0), 60 if self.name == 'a' else 180, np.uint8)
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
    methods = [{'method': method, 'values': _vals(method)}]
    patches = [{'id': 1, 'bbox': [10, 30, 25, 50], 'region_id': 'a'},
               {'id': 2, 'bbox': [10, 30, 50, 75], 'region_id': 'b'}]
    rois = {name: {'name': name, 'bounds': [0, 100, x, x+50],
                   'roi': {'bbox_fullres': [0, 100, x, x+50],
                           'polygon_fullres': [[x, 0], [x+49, 0], [x+49, 99], [x, 99]]},
                   'source': {'pixel_key': name, 'pixel_identity': {'raw': {'dataset_path': name},
                                                                   'roi': {'bbox_fullres': [0, 100, x, x+50]}}}}
            for name, x in [('a', 0), ('b', 50)]}
    from block01.core.regions import analysis
    for name, owner in rois.items():
        x = owner['bounds'][2]
        exclusions = ([{'polygon': [[x+5, 5], [x+45, 5], [x+45, 35], [x+5, 35]],
                        'channels': ['DAPI'], 'seg_invalid': True}] if name == 'b' else [])
        core = {'polygon': [[x, 0], [x+49, 0], [x+49, 99], [x, 99]],
                'position_key': '1', 'donor_block_id': None, 'tma_unique_sample_id': None,
                'annotation': None, 'qc': None}
        snap = {'snapshot_version': analysis.SNAPSHOT_VERSION, 'mode': mode, 'slide_id': name,
                'slide_shape': [100, 100], 'parent': owner['roi'], 'map_sheet': None,
                'cores': [core] if mode == 'tma' else [], 'exclusions': exclusions,
                'seg_channels': ['DAPI'], 'policies': {}}
        snap['identity'] = analysis.identity(snap)
        path = str(tmp_path / (name + '_snapshot.json'))
        analysis.save_snapshot(path, snap)
        kind = preseg_input.INPUT_KIND[method]
        owner['regions'] = {kind: {'path': path, 'identity': snap['identity']}}
    run = _job_run(tmp_path, methods, patches, halo=20)
    run['rois'] = rois
    run.pop('bounds'); run.pop('roi')
    from block01.core.regions import raster as raster_module
    original_raster = raster_module.AnalysisRaster
    raster_refs = []
    def checked_raster(*args):
        assert not any(ref() is not None for ref in raster_refs)
        raster = original_raster(*args)
        raster_refs.append(weakref.ref(raster))
        return raster
    monkeypatch.setattr(raster_module, 'AnalysisRaster', checked_raster)
    job = run_job.PresegRunJob(str(tmp_path), run, Loader)
    job._main()
    monkeypatch.setattr(raster_module, 'AnalysisRaster', original_raster)
    assert len(raster_refs) == 2
    assert all(r['status'] == 'ok' for r in job.records.values()), [r['error'] for r in job.records.values()]
    assert {r['region_id']: r['nucleus']['count'] for r in job.records.values()} == {'a': 1, 'b': 0}
    single_records = {}
    for patch in patches:
        task = next(t for t in run['tasks'] if t['region_id'] == patch['region_id'])
        image = captured[task['task_id']].copy()
        multi_mask = np.load(job.records[task['task_id']]['nucleus']['path'])
        owner = rois[patch['region_id']]
        one = _job_run(tmp_path, methods, [patch], halo=20, roi=owner['roi'])
        one['bounds'] = owner['bounds']
        one['source'] = owner['source']
        one['regions'] = owner['regions']
        def loader(name=patch['region_id']):
            obj = Loader(); obj.name = name; return obj
        single = run_job.PresegRunJob(str(tmp_path), one, loader)
        single._main()
        np.testing.assert_array_equal(image, captured[task['task_id']])
        assert image.dtype == captured[task['task_id']].dtype
        assert image.tobytes() == captured[task['task_id']].tobytes()
        np.testing.assert_array_equal(multi_mask, np.load(single.records[task['task_id']]['nucleus']['path']))
        assert job.records[task['task_id']]['source'] == owner['source']
        multi_rec = job.records[task['task_id']]
        one_rec = single.records[task['task_id']]
        for field in ('method', 'params', 'patch_bbox', 'patch_id', 'patch_label', 'source',
                      'fusion_settings_hash', 'halo_px', 'engine_identity', 'status', 'region_id'):
            assert multi_rec.get(field) == one_rec.get(field)
        for output in ('cell', 'nucleus'):
            assert {k: v for k, v in multi_rec[output].items() if k != 'path'} == {
                k: v for k, v in one_rec[output].items() if k != 'path'}
        single_records[task['task_id']] = single.records[task['task_id']]

    from block01.seg_runner import engines
    monkeypatch.setattr(engines, 'behavior_identity', lambda engine: {'engine': engine})
    next_run = _job_run(tmp_path, methods, patches, halo=20)
    next_run['rois'] = rois
    next_run.pop('bounds'); next_run.pop('roi')
    for task in next_run['tasks']:
        identity = rois[task['region_id']]['source']['pixel_identity']
        assert preseg_run.reusable(single_records[task['task_id']], task, identity, 'fh1', 20)
    kept = run_job.PresegRunJob(str(tmp_path), next_run, Loader, reused=single_records)
    kept._main()
    assert all(r.get('reused_from_run') for r in kept.records.values())
    for task in next_run['tasks']:
        identity = rois[task['region_id']]['source']['pixel_identity']
        assert preseg_run.reusable(kept.records[task['task_id']], task, identity, 'fh1', 20)
        changed = dict(identity, roi={'bbox_fullres': [0, 99, 0, 50]})
        assert not preseg_run.reusable(kept.records[task['task_id']], task, changed, 'fh1', 20)

    import copy
    updated_rois = copy.deepcopy(rois)
    updated_rois['b']['source']['pixel_identity']['correction'] = 'new product'
    updated = _job_run(tmp_path, methods, patches, halo=20)
    updated['rois'] = updated_rois
    updated.pop('bounds'); updated.pop('roi')
    reusable = {task['task_id']: kept.records[task['task_id']] for task in updated['tasks']
                if preseg_run.reusable(kept.records[task['task_id']], task,
                                       updated_rois[task['region_id']]['source']['pixel_identity'],
                                       'fh1', 20)}
    assert len(reusable) == 1
    updated_job = run_job.PresegRunJob(str(tmp_path), updated, Loader, reused=reusable)
    updated_job._main()
    by_roi = {rec['region_id']: rec for rec in updated_job.records.values()}
    assert by_roi['a'].get('reused_from_run') == next_run['run_id']
    assert 'reused_from_run' not in by_roi['b'] and by_roi['b']['status'] == 'ok'

    class FailedLoader(Loader):
        def set_corrected_roi(self, name, bbox):
            if name == 'a':
                raise OSError('synthetic input failure')
            super().set_corrected_roi(name, bbox)
    retry = _job_run(tmp_path, methods, patches, halo=20)
    retry['rois'] = rois
    retry.pop('bounds'); retry.pop('roi')
    failure_job = run_job.PresegRunJob(str(tmp_path), retry, FailedLoader)
    failure_job._main()
    statuses = {record['region_id']: record['status'] for record in failure_job.records.values()}
    assert statuses == {'a': 'failed', 'b': 'ok'}


def test_contract_checks_each_snapshot(tmp_path):
    import pytest
    from test_preseg_contract import _run_on_disk, COMBOS
    from block01.core import preseg_contract
    from block01.core.regions import analysis
    method = 'stardist_nuclei_dapi'
    run, rdir = _run_on_disk(str(tmp_path), method, COMBOS[method])
    entries = {}
    for name in ('a', 'b'):
        snap = {'snapshot_version': analysis.SNAPSHOT_VERSION, 'mode': 'roi', 'slide_id': name,
                'parent': {'bbox_fullres': [0, 10, 0, 10], 'polygon_fullres': None},
                'map_sheet': None, 'cores': [], 'exclusions': [], 'seg_channels': ['DAPI'], 'policies': {}}
        snap['identity'] = analysis.identity(snap)
        path = str(tmp_path / (name + '.json'))
        analysis.save_snapshot(path, snap)
        entries[name] = {'regions': {'nucleus': {'path': path, 'identity': snap['identity']}}}
    run['rois'] = entries
    records = preseg_run.load_records(rdir)
    cid = run['combos'][0]['combo_id']
    block = preseg_contract.build(run, cid, records)
    assert 'regions' not in block
    assert preseg_contract.validate({'preseg_contract': block}) == block
    snap['slide_id'] = 'changed'
    snap['identity'] = analysis.identity(snap)
    analysis.save_snapshot(path, snap)
    with pytest.raises(preseg_contract.ContractError, match='not the one'):
        preseg_contract.build(run, cid, records)


def test_reuse_keeps_per_roi_pixels_and_relabels_region(tmp_path, monkeypatch):
    from block01.seg_runner import engines
    ident = {'engine': 'stardist'}
    monkeypatch.setattr(engines, 'behavior_identity', lambda engine: ident)
    task = {'task_id': 'c__0_4_0_4', 'combo_id': 'c', 'method': 'stardist_nuclei_dapi',
            'params': {}, 'patch_bbox': [0, 4, 0, 4], 'region_id': 'a'}
    roi_identity = {'raw': {'dataset_path': 'synthetic'}, 'roi': {'bbox_fullres': [0, 4, 0, 4]}}
    old = {'run_id': 'old', 'task_id': task['task_id'], 'method': task['method'],
           'params': {}, 'patch_bbox': task['patch_bbox'], 'status': 'ok',
           'source': {'pixel_identity': roi_identity}, 'fusion_settings_hash': 'f',
           'halo_px': 4, 'engine_identity': ident,
           'cell': {'status': 'not_produced'}, 'nucleus': {'status': 'not_produced'}}
    assert preseg_run.reusable(old, task, roi_identity, 'f', 4)
    assert not preseg_run.reusable(old, task, dict(roi_identity, raw={}), 'f', 4)
    new = preseg_run.copy_reused(str(tmp_path), {'run_id': 'new'}, task, old)
    assert new['region_id'] == 'a' and new['source'] == old['source']
    task.pop('region_id')
    newer = preseg_run.copy_reused(str(tmp_path), {'run_id': 'newer'}, task, new)
    assert 'region_id' not in newer


def test_regions_rasters_use_the_task_owner(tmp_path, monkeypatch):
    import numpy as np
    from block01.core import preseg_input
    from block01.core.regions import analysis
    from block01.ui.step1_presegmentation.run_job import PresegRunJob
    import weakref
    from block01.core.regions import raster as raster_module
    original_raster = raster_module.AnalysisRaster
    refs = []
    def checked_raster(*args):
        assert not any(ref() is not None for ref in refs)
        raster = original_raster(*args)
        refs.append(weakref.ref(raster))
        return raster
    monkeypatch.setattr(raster_module, 'AnalysisRaster', checked_raster)
    rois = {}
    for name, x in [('a', 0), ('b', 20)]:
        core = {'polygon': [[x, 0], [x+19, 0], [x+19, 19], [x, 19]],
                'position_key': '1', 'donor_block_id': None, 'tma_unique_sample_id': None,
                'annotation': None, 'qc': None}
        exclusions = [{'polygon': [[x, 0], [x+8, 0], [x+8, 8], [x, 8]],
                       'channels': ['DAPI'], 'seg_invalid': True}]
        snap = {'snapshot_version': analysis.SNAPSHOT_VERSION, 'mode': 'tma', 'slide_id': 's',
                'slide_shape': [20, 40], 'parent': {'bbox_fullres': [0, 20, x, x+20], 'polygon_fullres': None},
                'map_sheet': None, 'cores': [core], 'exclusions': exclusions,
                'seg_channels': ['DAPI'], 'policies': {}}
        snap['identity'] = analysis.identity(snap)
        path = str(tmp_path / (name + '.json'))
        analysis.save_snapshot(path, snap)
        rois[name] = {'regions': {'nucleus': {'path': path, 'identity': snap['identity']}}}
    job = PresegRunJob(str(tmp_path), {'run_id': 'x', 'rois': rois}, lambda: None)
    method = 'stardist_nuclei_dapi'
    for name, x in [('a', 0), ('b', 20)]:
        task = {'region_id': name, 'method': method}
        assert preseg_run.regions_identity(job.run, task) == rois[name]['regions']['nucleus']['identity']
        raster = job._regions_raster(method, task)
        labels = np.zeros((20, 20), np.uint32)
        labels[2:5, 2:5] = 1
        labels[12:15, 12:15] = 2
        result, _ = preseg_input.regions_filter(method, {'cell': None, 'nucleus': labels},
                                                (0, 20, x, x+20), raster)
        assert set(np.unique(result['nucleus'])) == {0, 2}
        del raster


def test_one_run_dispatches_multiple_engines_and_rois(tmp_path, monkeypatch):
    from test_preseg_run import _job_run, _vals
    from block01.ui.step1_presegmentation.run_job import PresegRunJob
    methods = [{'method': m, 'values': _vals(m)} for m in
               ('stardist_nuclei_dapi', 'cellpose_nuclei_dapi', 'mesmer_nuclei')]
    patches = [{'id': 1, 'bbox': [0, 10, 0, 10], 'region_id': 'a'},
               {'id': 2, 'bbox': [0, 10, 10, 20], 'region_id': 'b'}]
    run = _job_run(tmp_path, methods, patches)
    run['rois'] = {name: {'source': {'pixel_key': name}} for name in ('a', 'b')}
    run.pop('bounds'); run.pop('roi')
    calls = []
    def run_engine(self, engine, tasks, loader):
        calls.append((engine, {t['region_id'] for t in tasks}, loader))
        for task in tasks:
            self._settle(task, preseg_run.FAILED, 'synthetic')
    monkeypatch.setattr(PresegRunJob, '_run_engine', run_engine)
    loader = object()
    job = PresegRunJob(str(tmp_path), run, lambda: loader)
    job._main()
    assert [c[0] for c in calls] == ['cellpose', 'stardist', 'mesmer']
    assert all(c[1] == {'a', 'b'} and c[2] is loader for c in calls)
    assert len(job.records) == 6
