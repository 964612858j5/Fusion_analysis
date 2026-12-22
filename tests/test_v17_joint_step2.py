"""C1: validate each published synthetic fusion product without reading pixels."""
from types import SimpleNamespace

import numpy as np
import pytest
import zarr

from block01.utils import run_store
from block01.workers.segment_merge_worker import SegmentMergeWorker, validate_joint_inputs


@pytest.fixture
def joint(tmp_path):
    (tmp_path / 'project_manifest.json').write_text('{}')
    workspace = tmp_path / 'rois' / 'workspace'
    workspace.mkdir(parents=True)
    correct = run_store.new_run(str(workspace), 'correct')
    run_store.write_params(correct, {'kind': 'correct'})
    run_store.write_inputs(correct, None)
    run_store.publish(correct)
    run = run_store.new_run(str(workspace), 'fuse')
    rois = [{'name': f'R{i}', 'bbox_fullres': [0, 8 if i == 1 else 10, i * 20, i * 20 + 10],
             'polygon_fullres': [[i * 20, 0], [i * 20 + 10, 0], [i * 20, 8 if i == 1 else 10]]}
            for i in range(1, 4)]
    identity = {'artifact_kind': 'step1_dapi_input_zarr', 'fusion_formula_version': 'v', 'config_hash': 'hash'}
    geometry = [dict(roi_name=r['name'], bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]
    products = []
    for r in rois:
        filename = r['name'] + '.zarr'
        a = zarr.open(f'{run}/{filename}', mode='w', shape=(r['bbox_fullres'][1], 10, 2), dtype='uint16')
        a[:] = int(r['name'][1:])
        a.attrs.update(dict(identity, roi_name=r['name'], bbox_fullres=r['bbox_fullres'], complete=True))
        products.append({'roi_name': r['name'], 'zarr_name': filename})
    params = {'kind': 'fuse', 'geometry': {'regions': geometry}, 'regions': products, 'identity': identity}
    run_store.write_params(run, params)
    run_store.write_inputs(run, correct)
    run_store.publish(run)
    return run, rois, params


def check(run, rois):
    validate_joint_inputs(run, rois)
    return [f'{run}/{r["name"]}.zarr' for r in rois]


@pytest.mark.parametrize('count', [2, 3])
def test_distinct_and_renamed(joint, count):
    run, rois, _ = joint
    if count == 2:
        params = run_store.read_params(run)
        params['geometry']['regions'] = params['geometry']['regions'][:2]
        params['regions'] = params['regions'][:2]
        run_store.write_params(run, params)
    rois = rois[:count]
    rois[1]['name'] = 'renamed'
    validate_joint_inputs(run, rois)


@pytest.mark.parametrize('defect', ['missing', 'incomplete', 'swapped', 'bbox', 'polygon', 'record', 'duplicate'])
def test_reject_second(joint, defect):
    run, rois, params = joint
    if defect == 'missing':
        import shutil
        shutil.rmtree(f'{run}/R2.zarr')
    elif defect == 'incomplete':
        zarr.open(f'{run}/R2.zarr', mode='a').attrs['complete'] = False
    elif defect == 'swapped':
        params['regions'][1]['zarr_name'], params['regions'][2]['zarr_name'] = params['regions'][2]['zarr_name'], params['regions'][1]['zarr_name']
    elif defect == 'bbox':
        zarr.open(f'{run}/R2.zarr', mode='a').attrs['bbox_fullres'] = [0, 10, 99, 109]
    elif defect == 'polygon':
        rois[1]['polygon_fullres'] = [[99, 99], [30, 0], [20, 10]]
    elif defect == 'record':
        params['regions'].pop(1)
    else:
        params['regions'][1]['zarr_name'] = 'R1.zarr'
    run_store.write_params(run, params)
    with pytest.raises(ValueError, match='ROI “R2”'):
        check(run, rois)


def test_worker_rechecks_before_backend(joint, tmp_path, monkeypatch):
    run, rois, _ = joint
    zarr.open(f'{run}/R2.zarr', mode='a').attrs['complete'] = False
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'output'))
    started = []
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: started.append(True))
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert not started
    assert errors and 'ROI “R2” has no complete Step1 input.' in errors[0]
    assert not list((tmp_path / 'output').rglob('.done'))


def test_page_refuses_before_creating_worker(joint, monkeypatch):
    from block01.ui import step2_page
    run, rois, _ = joint
    zarr.open(f'{run}/R2.zarr', mode='a').attrs['complete'] = False
    page = SimpleNamespace(_rois=rois, _zarr_path=f'{run}/R1.zarr',
                           _region_fused_paths={}, _box_cancel=lambda: None, selected_fuse_run=lambda: run)
    messages = []
    monkeypatch.setattr(step2_page.QMessageBox, 'warning', lambda *args: messages.append(args[-1]))
    step2_page.Step2Page._run(page)
    assert messages == ['ROI “R2” has no complete Step1 input. Generate again in Step1. No ROI was started.']
    assert not list(__import__('pathlib').Path(run).parent.glob('segment_*'))


@pytest.mark.parametrize('defect, name, missing', [
    ('first', 'R1', True), ('last', 'R3', True), ('all', 'R1', True),
    ('unreadable', 'R2', True), ('shape', 'R2', False), ('dtype', 'R2', False),
    ('superset', 'R1', False),
])
def test_additional_refusals(joint, defect, name, missing):
    import os
    import shutil
    run, rois, params = joint
    if defect in ('first', 'last', 'all', 'unreadable', 'shape', 'dtype'):
        names = ['R1', 'R2', 'R3'] if defect == 'all' else [
            {'first': 'R1', 'last': 'R3'}.get(defect, 'R2')]
        for item in names:
            path = os.path.join(run, item + '.zarr')
            shutil.rmtree(path)
            if defect == 'unreadable':
                os.mkdir(path)
            elif defect in ('shape', 'dtype'):
                arr = zarr.open(path, mode='w', shape=(9 if defect == 'shape' else 10, 10, 2),
                                dtype='uint8' if defect == 'dtype' else 'uint16')
                arr.attrs.update(dict(params['identity'], roi_name=item,
                                      bbox_fullres=rois[1]['bbox_fullres'], complete=True))
    if defect == 'superset':
        rois = rois[:2]
    reason = 'has no complete Step1 input' if missing else 'does not match its saved Step1 input'
    with pytest.raises(ValueError) as exc:
        validate_joint_inputs(run, rois)
    assert str(exc.value) == f'ROI “{name}” {reason}. Generate again in Step1. No ROI was started.'

@pytest.fixture
def page(app, monkeypatch):
    from block01.ui import step2_page
    p = step2_page.Step2Page()
    monkeypatch.setattr(p, '_draw_tile_grid', lambda: None)
    p.get_seg_config = lambda: {'method': 'cellpose_wholecell_fusion'}
    p._stardist_grid_ok_for_run = lambda: True
    p._is_stardist = lambda: False
    p._auto_tile_strategy.setChecked(False)
    yield p
    p.deleteLater()


@pytest.fixture(scope='module')
def app():
    from block01.qt import QtWidgets
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def select(page, run, rois, params):
    paths = {p['roi_name']: f"{run}/{p['zarr_name']}" for p in params['regions']}
    page.set_fuse_runs([dict(run=run, label='synthetic', zarr=next(iter(paths.values()), ''),
                             rois=rois, regions=paths)], selected=run)


def capture(monkeypatch):
    from block01.ui import step2_page
    messages, starts = [], []
    monkeypatch.setattr(step2_page.QMessageBox, 'warning', lambda *args: messages.append(args[-1]))
    class Started(Exception):
        pass
    def worker(**kwargs):
        starts.append(kwargs)
        raise Started()
    monkeypatch.setattr(step2_page, 'SegmentMergeWorker', worker)
    return messages, starts, Started


@pytest.mark.parametrize('defect', ['first_missing', 'last_missing', 'all_missing', 'incomplete', 'unreadable', 'wrong_shape', 'wrong_dtype', 'swapped', 'wrong_bbox', 'wrong_polygon', 'superset'])
def test_public_run_refuses(page, joint, monkeypatch, defect):
    import os, shutil
    run, rois, params = joint
    name = 'R1' if defect in ('first_missing', 'all_missing', 'superset') else 'R3' if defect == 'last_missing' else 'R2'
    missing = defect in ('first_missing', 'last_missing', 'all_missing', 'incomplete', 'unreadable')
    path = f'{run}/{name}.zarr'
    if defect.endswith('missing') or defect in ('unreadable', 'wrong_shape', 'wrong_dtype'):
        for n in (['R1', 'R2', 'R3'] if defect == 'all_missing' else [name]):
            shutil.rmtree(f'{run}/{n}.zarr')
        if defect == 'unreadable':
            os.mkdir(path)
        elif defect in ('wrong_shape', 'wrong_dtype'):
            a = zarr.open(path, mode='w', shape=(9 if defect == 'wrong_shape' else 10, 10, 2), dtype='uint8' if defect == 'wrong_dtype' else 'uint16')
            a.attrs.update(dict(params['identity'], roi_name=name, bbox_fullres=rois[1]['bbox_fullres'], complete=True))
    elif defect == 'incomplete':
        zarr.open(path, mode='a').attrs['complete'] = False
    elif defect == 'swapped':
        params['regions'][1]['zarr_name'], params['regions'][2]['zarr_name'] = params['regions'][2]['zarr_name'], params['regions'][1]['zarr_name']
    elif defect == 'wrong_bbox':
        zarr.open(path, mode='a').attrs['bbox_fullres'] = [0, 10, 99, 109]
    elif defect == 'wrong_polygon':
        rois[1]['polygon_fullres'] = [[99, 99], [30, 0], [20, 10]]
    elif defect == 'superset':
        rois = rois[:2]
    run_store.write_params(run, params)
    select(page, run, rois, params)
    messages, starts, _ = capture(monkeypatch)
    page._run()
    reason = 'has no complete Step1 input' if missing else 'does not match its saved Step1 input'
    assert messages == [f'ROI “{name}” {reason}. Generate again in Step1. No ROI was started.']
    assert not starts
    assert not run_store.list_runs(run_store.roi_dir_of(run), 'segment')
    assert not list(__import__('pathlib').Path(run_store.runs_dir(run_store.roi_dir_of(run))).glob('segment_*'))


def test_public_run_refuses_a_broken_run_after_a_valid_one(page, joint, monkeypatch):
    import shutil
    run, rois, params = joint
    select(page, run, rois, params)
    workspace = run_store.roi_dir_of(run)
    broken = run_store.new_run(workspace, 'fuse')
    run_store.write_params(broken, params)
    run_store.write_inputs(broken, run_store.upstream_of(run))
    run_store.publish(broken)
    select(page, broken, rois, params)
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert messages == ['ROI “R1” has no complete Step1 input. Generate again in Step1. No ROI was started.']
    assert not starts
    assert not run_store.list_runs(run_store.roi_dir_of(run), 'segment')
    assert not list(__import__('pathlib').Path(run_store.runs_dir(run_store.roi_dir_of(run))).glob('segment_*'))


@pytest.mark.parametrize('case', ['two', 'three', 'one_hidden', 'all_hidden', 'renamed', 'reordered'])
def test_public_run_starts(page, joint, monkeypatch, case, app, tmp_path):
    run, rois, params = joint
    if case == 'two':
        rois = rois[:2]
        params['regions'] = params['regions'][:2]
        params['geometry']['regions'] = params['geometry']['regions'][:2]
        run_store.write_params(run, params)
    frozen = [dict(r) for r in rois]
    window = None
    if case in ('renamed', 'reordered', 'one_hidden', 'all_hidden'):
        from test_v16_rm1_run_store import _rm_window
        window, _ = _rm_window(app, tmp_path / 'window')
        window._step2 = page
        window._rm_roi_dir = lambda: run_store.roi_dir_of(run)
        window._rm_current_correct_run = lambda: run_store.upstream_of(run)
        window._roi_slide_id = 'slide'
        current = [dict(r) for r in frozen]
        if case == 'renamed':
            current[1]['name'] = 'renamed'
        else:
            current.reverse()
        window._rois = current
        if case in ('one_hidden', 'all_hidden'):
            hidden = current[:1] if case == 'one_hidden' else current
            window._disabled_region_ids = {window._roi_id(r) for r in hidden}
        window._rm_bind_step2()
        assert page.selected_fuse_run() == run
    else:
        select(page, run, frozen, params)
    messages, starts, Started = capture(monkeypatch)
    with pytest.raises(Started):
        page._run()
    assert not messages
    assert starts[0]['rois'] == frozen
    if window is not None:
        window._step2 = None
        window.close()


@pytest.mark.parametrize('case', ['single', 'full'])
def test_single_roi_and_full_slide_skip_the_joint_check(page, joint, monkeypatch, case):
    from block01.workers import segment_merge_worker
    run, rois, params = joint
    select(page, run, rois[:1] if case == 'single' else [], params)
    monkeypatch.setattr(segment_merge_worker, 'validate_joint_inputs', lambda *a: pytest.fail('joint validator called'))
    messages, starts, Started = capture(monkeypatch)
    with pytest.raises(Started):
        page._run()
    assert starts


def test_worker_refusal_emits_the_exact_text_and_computes_nothing(joint, tmp_path, monkeypatch):
    run, rois, _ = joint
    zarr.open(f'{run}/R2.zarr', mode='a').attrs['complete'] = False
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'output'))
    starts, errors = [], []
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: starts.append(True))
    worker.error.connect(errors.append)
    worker.run()
    assert errors == ['ROI “R2” has no complete Step1 input. Generate again in Step1. No ROI was started.']
    assert not starts
    assert not run_store.list_runs(run_store.roi_dir_of(run), 'segment')


def test_broken_first_product_does_not_leave_the_previous_result_shown(page, joint, monkeypatch, app, tmp_path):
    import shutil
    from test_v16_rm1_run_store import _rm_window
    run, rois, params = joint
    window, _ = _rm_window(app, tmp_path / 'window')
    window._step2 = page
    window._rm_roi_dir = lambda: run_store.roi_dir_of(run)
    window._rm_current_correct_run = lambda: run_store.upstream_of(run)
    window._roi_slide_id = 'slide'
    window._rois = rois
    window._rm_bind_step2()
    assert page._zarr_path == f'{run}/R1.zarr'
    old_token = page._ov_token
    broken = run_store.new_run(run_store.roi_dir_of(run), 'fuse')
    for name in ('R2', 'R3'):
        shutil.copytree(f'{run}/{name}.zarr', f'{broken}/{name}.zarr')
    __import__('os').mkdir(f'{broken}/R1.zarr')
    run_store.write_params(broken, params)
    run_store.write_inputs(broken, run_store.upstream_of(run))
    run_store.publish(broken)
    window._rm_bind_step2()
    assert page.selected_fuse_run() == broken
    assert page._zarr_path == f'{broken}/R2.zarr'
    assert page._ov_token is not old_token
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert messages == ['ROI “R1” has no complete Step1 input. Generate again in Step1. No ROI was started.']
    assert not starts
    window._step2 = None
    window.close()


def test_product_lost_during_the_run_cleans_up(joint, monkeypatch):
    import shutil
    from pathlib import Path
    run, rois, _ = joint
    workspace = Path(run_store.roi_dir_of(run))
    (workspace / 'roi_manifest.json').write_text('{"roi_id":"workspace"}')
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(workspace / 'step2'))
    assert worker.roi_dir == str(workspace)
    worker.seg_config['region_fused_paths'] = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    def segment(**kwargs):
        shutil.rmtree(f'{run}/R2.zarr')
        worker._last_region_meta = {}
        return 0
    monkeypatch.setattr(worker, '_segment_one_zarr', segment)
    finished_monitor = []
    original = worker._finish_runtime_monitor
    def finish():
        finished_monitor.append(True)
        return original()
    monkeypatch.setattr(worker, '_finish_runtime_monitor', finish)
    errors, finished = [], []
    worker.error.connect(errors.append)
    worker.job_finished.connect(lambda *args: finished.append(args))
    worker.run()
    assert finished_monitor and worker._run_finished_at is not None
    assert not worker._mem_log_active
    assert 'Segmentation failed in ROI “R2”. No result was published.' in errors[0]
    assert not finished
    assert not run_store.list_runs(str(workspace), 'segment')
    assert not list(Path(worker.output_dir).rglob('.done'))


def test_worker_refusal_publishes_nothing_in_the_workspace(joint, monkeypatch):
    from pathlib import Path
    run, rois, _ = joint
    workspace = Path(run_store.roi_dir_of(run))
    (workspace / 'roi_manifest.json').write_text('{"roi_id":"workspace"}')
    zarr.open(f'{run}/R2.zarr', mode='a').attrs['complete'] = False
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(workspace / 'step2'))
    assert worker.roi_dir == str(workspace)
    assert Path(worker.output_dir).parent == Path(run_store.runs_dir(str(workspace)))
    errors, finished = [], []
    worker.error.connect(errors.append)
    worker.job_finished.connect(lambda *args: finished.append(args))
    worker.run()
    assert errors == ['ROI “R2” has no complete Step1 input. Generate again in Step1. No ROI was started.']
    assert not finished
    assert not run_store.list_runs(str(workspace), 'segment')
    assert not list(Path(worker.output_dir).rglob('.done'))

# C2 exercises real, synthetic Regions Saves through the Step2 freeze.
from test_regions_r1 import project, _finished, SID  # noqa: F401
from test_f5_manual_regions import _window
from block01.core.regions import document as RD, lock as RK


@pytest.fixture
def c2(project, monkeypatch, tmp_path):
    study, doc = _finished()
    rois = [dict(name='R1', bbox_fullres=[100, 400, 100, 400], polygon_fullres=None),
            dict(name='R2', bbox_fullres=[100, 400, 400, 700], polygon_fullres=None),
            dict(name='R3', bbox_fullres=[0, 100, 0, 100], polygon_fullres=None)]
    _, fused = _window(project, monkeypatch, tmp_path, study)
    from block01.ui.main_window import MainWindow
    w = SimpleNamespace(_regions_files_present=lambda: True,
                        _regions_context=lambda: {'workspace_dir': project, 'slide_id': SID,
                                                  'workspace_id': 'workspace'})
    def run(ask=lambda _: True):
        return MainWindow._step2_manual_regions(w, 'stardist_nuclei_expansion', fused, rois, ask)
    return study, doc, rois, run


def test_public_path_freezes_every_roi(c2, project):
    study, doc, rois, run = c2
    RK.save(project, doc, study)
    request, why = run()
    assert why == '' and request['joint'] and [e['roi_name'] for e in request['entries']] == [r['name'] for r in rois]


def test_joint_reads_the_save_once(c2, project, monkeypatch):
    study, doc, _, run = c2
    RK.save(project, doc, study)
    from block01.core.tma import study as st
    original_study = st.load_study
    study_reads = []
    def load_study(*args, **kwargs):
        study_reads.append(1)
        return original_study(*args, **kwargs)
    monkeypatch.setattr(st, 'load_study', load_study)
    original = RK.load_saved
    reads = []
    def load(*args, **kwargs):
        reads.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(RK, 'load_saved', load)
    result, why = run()
    assert why == '' and result['joint'] and len(reads) == 1 and len(study_reads) == 1
    assert result['content_sha256'] == RK.load_saved(project, SID)['content_sha256']
    assert len({e['request']['snapshot']['regions']['content_sha256'] for e in result['entries'] if e['request']}) == 1


def test_nothing_ticked_asks_once_and_runs_those_snapshots(c2, project, monkeypatch):
    study, doc, _, run = c2
    RK.save(project, doc, study)
    from block01.core.regions import analysis as RA
    original = RA.build_snapshot
    built, questions = [], []
    def build(*args, **kwargs):
        assert not questions
        snap = original(*args, **kwargs)
        built.append(snap)
        return snap
    monkeypatch.setattr(RA, 'build_snapshot', build)
    result, why = run(lambda text: questions.append(text) or True)
    assert why == '' and len(questions) == 1
    assert all(any(e['request']['snapshot'] is snap for snap in built) for e in result['entries'] if e['request'])
    assert questions[0].startswith('No core is selected in Regions. Run all eligible cores for this run only?')
    assert [e['request']['selection_mode'] for e in result['entries'] if e['request']] == ['all_eligible', 'all_eligible']
    assert 'R3 — grid' in questions[0]


def test_nothing_ticked_no_starts_nothing(c2, project):
    study, doc, _, run = c2
    RK.save(project, doc, study)
    asked = []
    assert run(lambda text: asked.append(text) and False) == (None, None)
    assert len(asked) == 1


def test_empty_and_unclassified_saves_stay_plain(c2, project):
    study, doc, _, run = c2
    for pid in list(doc['pieces']):
        RD.delete_pieces(doc, [pid])
    RK.save(project, doc, study)
    assert run() == (None, '')
    RD.add_exclusion(doc, [[1, 1], [1, 10], [10, 10], [10, 1]], [], 'all', '')
    RK.save(project, doc, study)
    assert run() == (None, '')


def test_exclusions_alone_give_roi_requests(c2, project):
    study, doc, _, run = c2
    for pid in list(doc['pieces']):
        RD.delete_pieces(doc, [pid])
    RD.add_exclusion(doc, [[1, 1], [1, 10], [10, 10], [10, 1]], ['fold'], 'all', '')
    RK.save(project, doc, study)
    result, why = run()
    assert why == '' and len(result['entries']) == 3
    assert all(len(e['request']['snapshot']['exclusions']) == 1 for e in result['entries'])


@pytest.mark.parametrize("mapless", [False, True])
def test_joint_requests_equal_each_single_run(c2, project, monkeypatch, mapless):
    from block01.core import tile_tissue
    from block01.ui.main_window import MainWindow
    study, doc, rois, run = c2
    if mapless:
        from test_cores_mode_step2_step4 import _map_less_save
        from block01.core.tma import study as study_module
        _map_less_save(project)
        study = None
        rois[1]['bbox_fullres'] = [100, 400, 400, 850]
        monkeypatch.setattr(study_module, 'load_study', lambda _: None)
    else:
        for key in doc['positions']:
            RD.set_run(doc, key, True)
        RK.save(project, doc, study)
    result, why = run()
    assert why == ''
    _, fused = _window(project, monkeypatch, __import__('pathlib').Path(project).parent, study)
    w = SimpleNamespace(_regions_files_present=lambda: True,
                        _regions_context=lambda: {'workspace_dir': project, 'slide_id': SID})
    assert len(result['entries']) == len(rois)
    assert [e['roi_name'] for e in result['entries']] == [r['name'] for r in rois]
    for roi, entry in zip(rois, result['entries']):
        monkeypatch.setattr(tile_tissue, 'fused_region', lambda p, b=roi['bbox_fullres']: (b, 's', 'DAPI'))
        single, why = MainWindow._step2_manual_regions(w, 'stardist_nuclei_expansion', fused, [roi], lambda _: True)
        assert why == ''
        assert (single is None) == (entry['request'] is None)
        if single:
            assert single == entry['request']


def test_only_another_roi_is_ticked(c2, project):
    from test_regions_r1 import _key
    study, doc, _, run = c2
    RD.set_run(doc, _key(1, 1), True)
    RK.save(project, doc, study)
    asked = []
    result, why = run(lambda text: asked.append(text) or True)
    assert why == '' and len(asked) == 1
    assert 'R2 — no core is ticked to run' in asked[0]
    assert result['entries'][1]['skip'] == 'no core is ticked to run'


def test_missing_study_refuses_a_cored_roi(c2, project, monkeypatch):
    from block01.core.tma import study as st
    study, doc, _, run = c2
    RK.save(project, doc, study)
    monkeypatch.setattr(st, 'load_study', lambda _: None)
    result, why = run()
    assert result is None and 'ROI “R1” cannot run.' in why



def test_unrunnable_roi_is_named_and_skipped_on_yes(c2, project):
    from test_regions_r1 import _key
    study, doc, _, run = c2
    RD.set_run(doc, _key(1, 1), True)
    RD.set_run(doc, _key(2, 1), True)
    RD.set_qc(doc, _key(2, 1), 'excluded', ['torn'])
    RK.save(project, doc, study)
    questions = []
    result, why = run(lambda text: questions.append(text) or True)
    assert why == '' and len(questions) == 1
    assert 'R2 — no core is eligible (check numbering and QC in Regions)' in questions[0]
    assert result['entries'][1]['skip'] == 'no core is eligible (check numbering and QC in Regions)'
    assert result['entries'][0]['request']


def test_unrunnable_roi_no_starts_nothing(c2, project):
    from test_regions_r1 import _key
    study, doc, _, run = c2
    RD.set_run(doc, _key(1, 1), True)
    RD.set_run(doc, _key(2, 1), True)
    RD.set_qc(doc, _key(2, 1), 'excluded', ['torn'])
    RK.save(project, doc, study)
    questions = []
    assert run(lambda text: questions.append(text) and False) == (None, None)
    assert len(questions) == 1 and 'R2' in questions[0]


def test_no_roi_can_run_is_a_refusal_without_a_question(c2, project):
    from test_regions_r1 import _key
    study, doc, rois, run = c2
    del rois[2:]
    for key in (_key(1, 1), _key(2, 1)):
        RD.set_run(doc, key, True)
        RD.set_qc(doc, key, 'excluded', ['torn'])
    RK.save(project, doc, study)
    questions = []
    result, why = run(lambda text: questions.append(text) or True)
    assert result is None and not questions
    assert 'R1 — no core is eligible' in why and 'R2 — no core is eligible' in why
    assert 'Continue' not in why


@pytest.mark.parametrize('empty', [False, True])
def test_interrupted_save_refuses(c2, project, empty, monkeypatch):
    import os
    study, doc, _, run = c2
    if empty:
        for pid in list(doc['pieces']):
            RD.delete_pieces(doc, [pid])
    RK.save(project, doc, study)
    RD.add_exclusion(doc, [[150, 150], [150, 250], [250, 250], [250, 150]], ['fold'], 'all', '')
    from block01.core import provenance as prov
    def interrupted(*args, **kwargs):
        raise OSError('interrupted')
    monkeypatch.setattr(prov, 'write_json_atomic', interrupted)
    with pytest.raises(OSError, match='interrupted'):
        RK.save(project, doc, study)
    assert not RK.table_matches(project, RK.load_saved(project, SID))
    result, why = run()
    assert result is None and why == 'ROI “R1” cannot run. the last Regions Save was interrupted: Save again in Regions. No ROI was started.'


def test_core_crossing_two_rois_is_in_both(c2, project):
    from test_regions_r1 import _key
    study, doc, rois, run = c2
    rois[0]['bbox_fullres'] = [100, 400, 100, 250]
    rois[1]['bbox_fullres'] = [100, 400, 250, 400]
    RD.set_run(doc, _key(1, 1), True)
    RK.save(project, doc, study)
    result, why = run()
    assert why == ''
    cores = [e['request']['snapshot']['cores'] for e in result['entries'][:2]]
    assert {c['position_key'] for c in cores[0]} & {c['position_key'] for c in cores[1]} == {_key(1, 1)}


@pytest.mark.parametrize('defect', ['name', 'bbox', 'polygon', 'region_id', 'identity', 'kind', 'slide', 'parent', 'save', 'fusion'])
def test_worker_checks_every_entry_before_writing(c2, project, tmp_path, monkeypatch, defect):
    import copy
    from block01.core.regions import analysis as RA
    study, doc, rois, run = c2
    RK.save(project, doc, study)
    req, why = run()
    assert why == ''
    req = copy.deepcopy(req)
    entry = req['entries'][1]
    candidate = entry['request']
    snap = candidate['snapshot']
    if defect == 'name': entry['roi_name'] = 'wrong'
    elif defect == 'bbox': entry['bbox_fullres'] = [1, 2, 3, 4]
    elif defect == 'polygon': entry['polygon_fullres'] = [[0, 0], [1, 0], [0, 1]]
    elif defect == 'region_id': entry['region_id'] = 'wrong'
    elif defect == 'identity': candidate['identity'] = 'wrong'
    elif defect == 'kind': candidate['input_kind'] = 'wrong'
    elif defect == 'slide': snap['slide_id'] = 'wrong'
    elif defect == 'parent': snap['parent']['bbox_fullres'] = [0, 10, 0, 10]
    elif defect == 'save': snap['regions']['content_sha256'] = 'wrong'
    elif defect == 'fusion': candidate['fusion_settings_hash'] = 'wrong'
    if defect in ('slide', 'parent'):
        candidate['identity'] = snap['identity'] = RA.identity(snap)
    worker = SegmentMergeWorker('unused', rois=rois, output_dir=str(tmp_path))
    worker.method = 'stardist_nuclei_expansion'
    worker._regions_request = req
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*'))
    from block01.core.regions import raster
    def unexpected(*args, **kwargs):
        pytest.fail('AnalysisRaster was built')
    monkeypatch.setattr(raster, 'AnalysisRaster', unexpected)
    messages = {'name': 'entries do not match', 'bbox': 'entries do not match',
                'polygon': 'entries do not match', 'region_id': 'entries do not match',
                'identity': 'does not match its identity', 'kind': 'snapshot is for the wrong input',
                'slide': 'snapshot is for slide wrong', 'parent': 'frozen for the region',
                'save': 'do not share the same Save', 'fusion': 'do not share the same Save'}
    with pytest.raises(RuntimeError, match=messages[defect]):
        worker._regions_begin()
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*')) == before


@pytest.mark.parametrize('case', ['qc', 'review', 'unbound', 'mapless_degenerate'])
def test_ineligible_tick_in_another_roi_is_not_this_rois(c2, project, monkeypatch, case):
    from test_regions_r1 import _key
    from block01.core.tma import study as st
    study, doc, rois, run = c2
    if case == 'mapless_degenerate':
        from test_cores_mode_step2_step4 import _map_less_save
        doc = _map_less_save(project, 2)
        uid = next(iter(doc['cores']))
        RD.set_core_runs(doc, [u for u in doc['cores'] if u != uid], False)
        RD.translate_shape(doc, doc['cores'][uid]['pieces'][0], 0, -10000)
        rois[1]['bbox_fullres'] = [100, 400, 400, 850]
        RK.save(project, doc, None)
        monkeypatch.setattr(st, 'load_study', lambda _: None)
    else:
        key = _key(1, 1)
        uid = next(u for u, core in doc['cores'].items() if core['position_key'] == key)
        if case == 'unbound':
            RD.delete_pieces(doc, list(doc['cores'][uid]['pieces']))
        elif case == 'review':
            doc['cores'][uid]['mapping'] = 'review'
        else:
            RD.set_qc(doc, key, 'excluded', ['torn'])
        RD.set_run(doc, key, True)
        RK.save(project, doc, study)
    questions = []
    result, why = run(lambda text: questions.append(text) or True)
    assert why == '' and result is not None
    assert len(questions) == 1
    if case == 'unbound':
        assert questions[0].startswith('No core is selected in Regions.')
        assert result['entries'][1]['request']['selection_mode'] == 'all_eligible'
    else:
        assert 'R2 — no core is ticked to run' in questions[0]
        assert result['entries'][1]['skip'] == 'no core is ticked to run'


def test_joint_recovery_is_refused_with_the_exact_text(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    messages, starts, _ = capture(monkeypatch)
    page._rec_box.setChecked(True)
    page._rec_edit.setText('/synthetic/recovery')
    page._run()
    assert messages == ['Recovery from .npy is unavailable for multiple ROIs. Untick Recovery to run all ROIs.']
    assert not starts


def test_joint_skip_plan_is_refused_with_the_exact_text(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    messages, starts, _ = capture(monkeypatch)
    page._skip_empty_cb.setChecked(True)
    monkeypatch.setattr(page, 'skip_tiles_config', lambda: {'grid': [1, 1]})
    page._run()
    assert messages == ['Tile skipping is unavailable for multiple ROIs. Untick Skip tiles without tissue to run all ROIs.']
    assert not starts


def test_single_roi_recovery_and_skip_are_unchanged(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois[:1], params)
    messages, starts, stopped = capture(monkeypatch)
    page._rec_box.setChecked(True)
    page._rec_edit.setText('/synthetic/recovery')
    plan = {'grid': [1, 1], 'auto': [], 'user_kept': [], 'user_forced': []}
    monkeypatch.setattr(page, 'skip_tiles_config', lambda: plan)
    with pytest.raises(stopped):
        page._run()
    assert not messages and starts[0]['recovery_npy_dir'] == '/synthetic/recovery'
    assert starts[0]['seg_config']['skip_tiles'] == plan


def _c3_request(rois, modes):
    return {'joint': True, 'entries': [{'roi_name': r['name'], 'skip': 'skip' if mode == 'skip' else '',
            'request': {'snapshot': {'mode': 'cores', 'cores': [1, 2]}} if mode == 'cores' else None}
            for r, mode in zip(rois, modes)]}


def test_joint_all_cores_keeps_the_exemptions(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    req = _c3_request(rois, ['cores'] * 3)
    page.manual_regions = lambda *a: (req, '')
    from block01.ui.step2_page import Step2Page
    from block01.ui.step2_page import STARDIST_NUCLEI_DAPI
    page._method_combo.setCurrentIndex(page._method_combo.findData(STARDIST_NUCLEI_DAPI))
    monkeypatch.setattr(page, '_is_stardist', Step2Page._is_stardist.__get__(page))
    monkeypatch.setattr(page, 'get_seg_config', lambda: {'method': STARDIST_NUCLEI_DAPI})
    monkeypatch.setattr(page, '_stardist_grid_ok_for_run', Step2Page._stardist_grid_ok_for_run.__get__(page))
    monkeypatch.setattr(page, '_stardist_safe_grid', lambda *args: pytest.fail('cores should bypass grid sizing'))
    _c3_index_halo(page, monkeypatch, method=STARDIST_NUCLEI_DAPI)
    messages, starts, stopped = capture(monkeypatch)
    with pytest.raises(stopped):
        page._run()
    assert page._cores_preview == 6 and starts[0]['regions_request'] is req and not messages


def test_joint_skipped_entry_does_not_count(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    req = _c3_request(rois, ['cores', 'skip', 'cores'])
    page.manual_regions = lambda *a: (req, '')
    page._stardist_grid_ok_for_run = lambda *a: True
    _c3_index_halo(page, monkeypatch)
    messages, starts, stopped = capture(monkeypatch)
    with pytest.raises(stopped):
        page._run()
    assert page._cores_preview == 4 and starts and not messages


def test_joint_auto_is_applied_before_the_halo_check(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    page._auto_tile_strategy.setChecked(True)
    order = []
    monkeypatch.setattr(page, '_refresh_tile_suggestion', lambda **kw: order.append('auto'))
    page._stardist_grid_ok_for_run = lambda *a: order.append('grid') or False
    capture(monkeypatch)
    page._run()
    assert order == ['auto', 'grid']


def test_joint_large_grid_roi_triggers_the_stardist_check(page, joint, monkeypatch, tmp_path):
    from block01.ui.step2_page import Step2Page
    run, rois, params = joint
    import shutil
    rois[1]['bbox_fullres'] = [0, 58320, 40, 28840]
    params['geometry']['regions'][1]['bbox_fullres'] = rois[1]['bbox_fullres']
    path = f'{run}/R2.zarr'
    shutil.rmtree(path)
    arr = zarr.open(path, mode='w', shape=(58320, 28800, 2), chunks=(4096, 4096, 2), dtype='u2')
    arr.attrs.update(dict(params['identity'], roi_name='R2', bbox_fullres=rois[1]['bbox_fullres'], complete=True))
    run_store.write_params(run, params)
    select(page, run, rois, params)
    page._is_stardist = lambda: True
    page._set_grid(3, 4)
    monkeypatch.setattr(page, '_stardist_grid_ok_for_run', Step2Page._stardist_grid_ok_for_run.__get__(page))
    from block01.qt.QtWidgets import QMessageBox
    asked = []
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: asked.append(a[2]) or QMessageBox.No)
    capture(monkeypatch)
    for order in (rois, [rois[1], rois[0], rois[2]]):
        modes = ['grid' if r['name'] == 'R2' else 'cores' for r in order]
        page.manual_regions = lambda *a: (_c3_request(order, modes), '')
        page._run()
    assert len(asked) == 2 and all('StarDist' in x for x in asked)


def test_nothing_of_a_joint_check_stays_on_the_page(page, tmp_path, monkeypatch):
    from block01.ui.step2_page import Step2Page
    page._is_stardist = lambda: True
    monkeypatch.setattr(page, '_stardist_grid_ok_for_run', Step2Page._stardist_grid_ok_for_run.__get__(page))
    page._cores_preview = False
    path = str(tmp_path / 'input.zarr')
    zarr.open(path, mode='w', shape=(10, 10, 2), dtype='u2')
    page._stardist_grid_ok_for_run([path])
    assert '_joint_grid_inputs' not in page.__dict__
    from block01.qt.QtWidgets import QMessageBox
    monkeypatch.setattr(page, '_stardist_safe_grid', lambda *a: (999, 999))
    monkeypatch.setattr(QMessageBox, 'question', lambda *a: QMessageBox.No)
    assert not page._stardist_grid_ok_for_run([path])
    assert '_joint_grid_inputs' not in page.__dict__
    def fail(*args):
        raise ValueError('synthetic failure')
    monkeypatch.setattr(page, '_stardist_safe_grid', fail)
    with pytest.raises(ValueError, match='synthetic failure'):
        page._stardist_grid_ok_for_run([path])
    assert '_joint_grid_inputs' not in page.__dict__


def test_joint_mixed_halo_mismatch_refuses(page, joint, monkeypatch):
    from block01.ui import step2_page
    run, rois, params = joint
    select(page, run, rois, params)
    page.manual_regions = lambda *a: (_c3_request(rois, ['cores', 'grid', 'cores']), '')
    page._stardist_grid_ok_for_run = lambda *a: True
    page._param_source_combo.setCurrentIndex(page._param_source_combo.findData('index'))
    page._seg_params_index = {'x': 1}
    page._applied_param_file = run + '/params.json'
    resolved_path = page._applied_param_file
    monkeypatch.setattr(page, '_update_resolved_param_path', lambda: resolved_path)
    monkeypatch.setattr(page, '_apply_selected_index_params', lambda: True)
    monkeypatch.setattr(step2_page.preseg_contract, 'validate', lambda cfg: {'halo_px': 9999, 'method': 'cellpose_wholecell_fusion'})
    monkeypatch.setattr(step2_page.preseg_contract, 'mismatches', lambda *a: [])
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert any('HALO of 9999' in m for m in messages) and not starts


def test_joint_index_parameters_keep_their_confirmations(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    page.manual_regions = lambda *a: (_c3_request(rois, ['cores', 'grid', 'cores']), '')
    page._stardist_grid_ok_for_run = lambda *a: True
    page._param_source_combo.setCurrentIndex(page._param_source_combo.findData('index'))
    page._seg_params_index = {'x': 1}
    page._applied_param_file = run + '/params.json'
    resolved_path = page._applied_param_file
    monkeypatch.setattr(page, '_update_resolved_param_path', lambda: resolved_path)
    monkeypatch.setattr(page, '_apply_selected_index_params', lambda: True)
    calls = []
    monkeypatch.setattr(page, '_check_preseg_contract', lambda *a: calls.append('contract') or True)
    monkeypatch.setattr(page, '_confirm_ignored_settings', lambda *a: calls.append('ignored') or True)
    monkeypatch.setattr(page, '_confirm_engine_identity', lambda *a: (calls.append('engine') or True, None))
    monkeypatch.setattr(page, '_confirm_fusion_settings_match', lambda *a: (calls.append('fusion') or True, None))
    _, starts, stopped = capture(monkeypatch)
    with pytest.raises(stopped):
        page._run()
    assert calls == ['contract', 'ignored', 'engine', 'fusion'] and starts


def test_worker_joint_recovery_skip_and_halo(joint, tmp_path, monkeypatch):
    run, rois, _ = joint
    req = _c3_request(rois, ['cores', 'grid', 'cores'])
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'out'), regions_request=req, recovery_npy_dir='/synthetic')
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert any('Recovery from .npy is unavailable for multiple ROIs.' in e for e in errors)
    assert not worker._requests_cores_run()
    worker.seg_config['skip_tiles'] = {'grid': [999, 999]}
    with pytest.raises(RuntimeError, match='Tile skipping is unavailable for multiple ROIs'):
        worker._tile_skip_set()
    worker.seg_config.pop('skip_tiles')
    worker.recovery_npy_dir = None
    from block01.workers import segment_merge_worker
    monkeypatch.setattr(segment_merge_worker.preseg_contract, 'validate', lambda cfg: {'halo_px': 9999})
    errors.clear()
    worker.run()
    assert any('HALO of 9999' in e for e in errors)
    worker._regions_request = _c3_request(rois, ['cores', 'cores', 'skip'])
    assert worker._requests_cores_run()


def _c3_index_halo(page, monkeypatch, method='cellpose_wholecell_fusion'):
    from block01.ui import step2_page
    page._param_source_combo.setCurrentIndex(page._param_source_combo.findData('index'))
    page._seg_params_index = {'x': 1}
    page._applied_param_file = page.selected_fuse_run() + '/params.json'
    resolved_path = page._applied_param_file
    monkeypatch.setattr(page, '_update_resolved_param_path', lambda: resolved_path)
    monkeypatch.setattr(page, '_apply_selected_index_params', lambda: True)
    monkeypatch.setattr(step2_page.preseg_contract, 'validate', lambda cfg: {'halo_px': 200, 'method': method})
    monkeypatch.setattr(step2_page.preseg_contract, 'mismatches', lambda *a: [])
    monkeypatch.setattr(page, '_confirm_ignored_settings', lambda *a: True)
    monkeypatch.setattr(page, '_confirm_engine_identity', lambda *a: (True, None))
    monkeypatch.setattr(page, '_confirm_fusion_settings_match', lambda *a: (True, None))
    page._overlap_spin.setValue(1000)


def test_skip_refusal_lets_the_user_untick(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    page._skip_empty_cb.setChecked(True)
    page._apply_cores_layout(count=1)
    plan = {'grid': [1, 1], 'overlap': 0, 'auto': {0}, 'user_kept': set(),
            'user_forced': {}, 'fractions': [0.0], 'mask': {}}
    page._skip_plan = plan
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert messages and not starts and page._skip_empty_cb.isEnabled()
    assert page._skip_plan is plan and page.skip_tiles_config() is not None
    page._skip_empty_cb.setChecked(False)
    assert page.skip_tiles_config() is None


@pytest.mark.parametrize('box', ['skip', 'recovery'])
def test_a_ticked_box_is_refused_before_it_has_a_plan(page, joint, monkeypatch, box):
    run, rois, params = joint
    select(page, run, rois, params)
    if box == 'skip':                                       # the tissue is still being found
        page._skip_empty_cb.setChecked(True)
        page._skip_plan = None
        text = 'Tile skipping is unavailable for multiple ROIs. Untick Skip tiles without tissue to run all ROIs.'
    else:                                                   # no folder chosen yet
        page._rec_box.setChecked(True)
        page._rec_edit.setText('')
        text = 'Recovery from .npy is unavailable for multiple ROIs. Untick Recovery to run all ROIs.'
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert messages == [text] and not starts


@pytest.mark.parametrize('joint_request', [True, False], ids=['joint', 'ordinary'])
def test_preview_refresh_during_a_question_keeps_the_halo_check(page, joint, monkeypatch, joint_request):
    from block01.qt.QtWidgets import QMessageBox
    from block01.ui.step2_page import Step2Page
    run, rois, params = joint
    select(page, run, rois, params)
    page.manual_regions = lambda *a: (_c3_request(rois, ['cores', 'grid', 'cores']) if joint_request else {'snapshot': {'mode': 'grid'}}, '')
    page._is_stardist = lambda: True
    monkeypatch.setattr(page, '_stardist_grid_ok_for_run', Step2Page._stardist_grid_ok_for_run.__get__(page))
    monkeypatch.setattr(page, '_stardist_safe_grid', lambda *a, **kw: (2, 2))
    monkeypatch.setattr(page, '_largest_tile_px', lambda *a: 1)
    _saved_cores(page, monkeypatch, [[0, 0], [90, 0], [90, 10], [0, 10]])
    _c3_index_halo(page, monkeypatch)
    def answer(*args):
        page.refresh_core_outlines()
        assert page._cores_preview == 1
        return QMessageBox.Yes
    monkeypatch.setattr(QMessageBox, 'question', answer)
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert any('HALO of 200' in m for m in messages) and not starts


def test_unusable_core_units_refuse_before_the_engine(c2, project, tmp_path, monkeypatch):
    from block01.utils import step2_units
    study, doc, rois, prepare = c2
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    worker = SegmentMergeWorker('unused', rois=rois, output_dir=str(tmp_path), regions_request=request)
    worker.method = 'stardist_nuclei_expansion'
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    original_units = step2_units.core_units
    monkeypatch.setattr(step2_units, 'core_units', lambda *a, **kw: [] if a[4] == 'R2' else original_units(*a, **kw))
    with pytest.raises(RuntimeError, match='ROI “R2”.*No ROI was started'):
        worker._regions_begin()
    assert not list(__import__('pathlib').Path(worker.output_dir).glob('regions_snapshot*.json'))
    from block01.workers import segment_merge_worker as module
    monkeypatch.setattr(module, 'validate_joint_inputs', lambda *args: None)
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert errors == ['ROI “R2” cannot run. none of the selected cores lies in this region. No ROI was started.']


def test_refused_entry_is_named_without_a_traceback(c2, project, tmp_path, monkeypatch):
    from block01.workers import segment_merge_worker as module
    study, doc, rois, prepare = c2
    RD.add_exclusion(doc, [[120, 120], [120, 130], [130, 130], [130, 120]], ['fold'], ['CD8'], '')
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    worker = SegmentMergeWorker('unused', rois=rois, output_dir=str(tmp_path / 'out'), regions_request=request)
    worker.method = 'stardist_nuclei_expansion'
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    monkeypatch.setattr(worker, 'REGIONS_MAX_MEASUREMENT_EXCLUSIONS', 0)
    monkeypatch.setattr(module, 'validate_joint_inputs', lambda *args: None)
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert errors == ['ROI “R1” cannot run. 1 measurement-only exclusions: at most 0 are supported. No ROI was started.']


def test_joint_records_follow_the_format(c2, project, tmp_path, monkeypatch):
    from pathlib import Path
    study, doc, rois, prepare = c2
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    worker = SegmentMergeWorker('unused', rois=rois, output_dir=str(tmp_path), regions_request=request)
    worker.method = 'stardist_nuclei_expansion'
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    assert worker._regions_begin() is None
    for i, entry in enumerate(request['entries']):
        active = worker._regions_begin(activate=i)
        if entry.get('request') and not entry.get('skip'):
            assert active['snapshot_file'] == f"regions_snapshot_{entry['region_id']}.json"
            assert Path(worker.output_dir, active['snapshot_file']).is_file()
            worker._regions = active
            assert worker._regions_run_meta()['snapshot'].endswith(active['snapshot_file'])
        else:
            assert active is None


def test_error_in_the_second_roi_is_named(joint, tmp_path, monkeypatch):
    run, rois, _ = joint
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'out'))
    worker.seg_config['region_fused_paths'] = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    def segment(**kwargs):
        if kwargs['out_prefix'] == 'R2':
            raise ValueError('synthetic engine failure')
        worker._last_region_meta = {}
        return 0
    monkeypatch.setattr(worker, '_segment_one_zarr', segment)
    errors, finished = [], []
    worker.error.connect(errors.append)
    worker.job_finished.connect(lambda *a: finished.append(a))
    worker.run()
    assert errors == ['Segmentation failed in ROI “R2”. No result was published.']
    assert not finished
    assert not __import__('pathlib').Path(worker.output_dir, 'segmentation_meta.json').exists()


@pytest.mark.parametrize('point', ['inside', 'between', 'engine_cancelled', 'engine_error_after_stop'])
def test_stop_between_and_inside_rois_records_nothing(joint, tmp_path, monkeypatch, point):
    from pathlib import Path
    run, rois, _ = joint
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'out'))
    worker.seg_config['region_fused_paths'] = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    calls = []
    def segment(**kwargs):
        calls.append(kwargs['out_prefix'])
        worker._last_region_meta = {}
        if point in ('inside', 'engine_cancelled', 'engine_error_after_stop'):
            worker._stop = True
        if point == 'engine_cancelled':
            from block01.workers.segment_merge_worker import _ContractStopped
            raise _ContractStopped()
        if point == 'engine_error_after_stop':
            raise RuntimeError('engine stopped during request')
        return 0
    monkeypatch.setattr(worker, '_segment_one_zarr', segment)
    if point == 'between':
        worker.progress.connect(lambda a, b, text: setattr(worker, '_stop', True) if text.startswith('✓ ROI') else None)
    errors, finished = [], []
    worker.error.connect(errors.append)
    worker.job_finished.connect(lambda *a: finished.append(a))
    worker.run()
    assert calls == ['R1'] and errors == ['Stopped by user.'] and not finished
    assert not Path(worker.output_dir, 'segmentation_meta.json').exists()


def test_zero_cell_roi_is_a_valid_result(joint, tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from test_step2_ownership_move import _fake_result
    run, rois, _ = joint
    for roi in rois:
        zarr.open(f"{run}/{roi['name']}.zarr", mode='r+')[..., 0] = 0
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'out'),
                                seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
    worker.seg_config['region_fused_paths'] = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(worker, '_segment_tile', lambda data, *a, **k: _fake_result(worker.method, data))
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert not errors, errors
    summary = json.loads(Path(worker.output_dir, 'segmentation_meta.json').read_text())
    assert len(summary['rois']) == 3 and all(r['total_cells'] == 0 for r in summary['rois'])


def test_skipped_roi_is_recorded_and_not_computed(c2, project, tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from block01.workers import segment_merge_worker as module
    from test_regions_r1 import _key
    study, doc, rois, prepare = c2
    RD.set_run(doc, _key(1, 1), True)
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why and request['entries'][1]['skip']
    for roi in rois:
        Path(tmp_path, roi['name'] + '.zarr').mkdir()
    worker = SegmentMergeWorker(str(tmp_path / 'R1.zarr'), rois=rois, output_dir=str(tmp_path / 'out'),
                                seg_config={'method': 'stardist_nuclei_expansion'}, regions_request=request)
    worker.seg_config['region_fused_paths'] = {r['name']: str(tmp_path / (r['name'] + '.zarr')) for r in rois}
    monkeypatch.setattr(module, 'validate_joint_inputs', lambda *args: None)
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    calls = []
    def segment(**kwargs):
        calls.append(kwargs['out_prefix'])
        mask = Path(worker.output_dir, kwargs["out_prefix"] + ".tiff")
        mask.write_bytes(b"synthetic mask")
        worker._last_region_meta = {"mask_path": str(mask)}
        return 0
    monkeypatch.setattr(worker, '_segment_one_zarr', segment)
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert not errors, errors
    summary = json.loads(Path(worker.output_dir, 'segmentation_meta.json').read_text())
    assert calls == ['R1', 'R3']
    assert [r['roi_name'] for r in summary['rois']] == calls
    assert summary['skipped_rois'][0]['roi_name'] == 'R2'
    assert summary['skipped_rois'][0]['reason'] == request['entries'][1]['skip']
    assert not list(Path(worker.output_dir).glob('*R2*'))


def test_every_roi_names_its_own_files(joint, tmp_path, monkeypatch):
    import json
    from pathlib import Path
    from test_step2_ownership_move import _fake_result
    run, rois, _ = joint
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'out'),
                                seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
    worker.roi_id = 'workspace'
    worker.seg_config['region_fused_paths'] = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(worker, '_segment_tile', lambda data, *a, **k: _fake_result(worker.method, data))
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert not errors, errors
    summary = json.loads(Path(worker.output_dir, 'segmentation_meta.json').read_text())
    for record in summary['rois']:
        name = record['roi_name']
        assert Path(record['paths']['mask_ome']).name == f'global_mask_{name}.ome.tiff'
        assert Path(record['paths']['dapi_ome']).name == f'global_dapi_{name}.ome.tiff'
        assert Path(record['paths']['mask_ome']).is_file()
    alias = Path(worker.output_dir, 'global_mask_workspace.ome.tiff')
    assert alias.is_file()
    import tifffile
    np.testing.assert_array_equal(tifffile.imread(alias), tifffile.imread(summary['rois'][0]['paths']['mask_ome']))




def test_core_crossing_two_rois_is_segmented_in_both(c2, project, tmp_path, monkeypatch):
    import logging
    from pathlib import Path
    from test_step2_ownership_move import _fake_result
    study, doc, rois, prepare = c2
    rois[0]['bbox_fullres'] = [100, 400, 100, 250]
    rois[1]['bbox_fullres'] = [100, 400, 250, 400]
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    from block01.core import preseg_input
    for entry in request['entries']:
        if entry.get('request'):
            entry['request']['input_kind'] = preseg_input.INPUT_KIND['cellpose_wholecell_fusion']
    worker = SegmentMergeWorker('unused', rois=rois, output_dir=str(tmp_path), regions_request=request,
                                seg_config={'method': 'cellpose_wholecell_fusion'})
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    assert worker._regions_begin() is None
    uids = []
    for i, roi in enumerate(rois[:2]):
        worker._regions = worker._regions_begin(activate=i)
        worker._units_meta = {}
        scheduler = worker._make_scheduler(300, 150, roi['name'], roi['bbox_fullres'])
        uids.append({u['core_uid'] for u in worker._units_meta[roi['name']]})
        scheduler.close()
        path = str(tmp_path / (roi['name'] + '.zarr'))
        data = zarr.open(path, mode='w', shape=(300, 150, 2), chunks=(64, 64, 2), dtype='uint16')
        data[:, :, 1] = 100
        data[140:160, 120:140, 0] = 1 if i == 0 else 0
        if i:
            data[140:160, 10:30, 0] = 1
        monkeypatch.setattr(worker, '_segment_tile', lambda tile, *args, **kw: _fake_result(worker.method, tile))
        cells = worker._segment_one_zarr(path, roi['name'], None, False, logging.getLogger('crossing'),
                                         bbox=roi['bbox_fullres'])
        assert cells > 0
        assert np.asarray(zarr.open(str(Path(worker.output_dir, f"global_mask_{roi['name']}.zarr")), mode='r')).any()
    assert uids[0] & uids[1]


def _compare_joint_and_singles(c2, project, tmp_path, monkeypatch, mapless, reverse):
    import logging
    from pathlib import Path
    from block01.core import preseg_input
    from block01.core.tma import study as study_module
    from test_step2_ownership_move import _fake_result
    study, doc, rois, prepare = c2
    if mapless:
        from test_cores_mode_step2_step4 import _map_less_save
        _map_less_save(project)
        monkeypatch.setattr(study_module, 'load_study', lambda _: None)
    else:
        RD.add_exclusion(doc, [[10, 10], [10, 30], [30, 30], [30, 10]], ['fold'], 'all', '')
        RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    for entry in request['entries']:
        if entry.get('request'):
            entry['request']['input_kind'] = preseg_input.INPUT_KIND['cellpose_wholecell_fusion']
    if reverse:
        rois.reverse()
        request['entries'].reverse()
    for roi in rois:
        y0, y1, x0, x1 = roi['bbox_fullres']
        data = zarr.open(str(tmp_path / (roi['name'] + '.zarr')), mode='w',
                         shape=(y1-y0, x1-x0, 2), chunks=(64, 64, 2), dtype='uint16')
        data[..., 1] = 100
        for y in range(10, y1-y0-10, 40):
            for x in range(10, x1-x0-10, 40):
                data[y:y+8, x:x+8, 0] = 1 + (y//40)*10 + x//40
    def make_worker(rois_arg, req, suffix):
        w = SegmentMergeWorker('unused', rois=rois_arg, output_dir=str(tmp_path / suffix),
                               regions_request=req, seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
        monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
        monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
        return w
    joint_worker = make_worker(rois, request, 'joint')
    assert joint_worker._regions_begin() is None
    for i, (roi, entry) in enumerate(zip(rois, request['entries'])):
        if entry.get('skip'):
            continue
        single = make_worker([roi], entry.get('request'), 'single_' + roi['name'])
        single._regions = single._regions_begin()
        joint_worker._regions = joint_worker._regions_begin(activate=i)
        joint_worker._units_meta = {}
        path = str(tmp_path / (roi['name'] + '.zarr'))
        results = []
        for w in (single, joint_worker):
            n = w._segment_one_zarr(path, roi['name'], None, False, logging.getLogger('compare'), bbox=roi['bbox_fullres'])
            mask = np.asarray(zarr.open(str(Path(w.output_dir, f"global_mask_{roi['name']}.zarr")), mode='r'))
            facts_path = Path(w.output_dir, f"global_cell_regions_{roi['name']}.npz")
            facts = {k: v.copy() for k, v in np.load(facts_path).items()} if facts_path.exists() else None
            results.append((n, mask, facts, w._last_region_meta['label_store']))
        assert results[0][0] == results[1][0]
        np.testing.assert_array_equal(results[0][1], results[1][1])
        assert (results[0][2] is None) == (results[1][2] is None)
        if results[0][2] is not None:
            assert results[0][2].keys() == results[1][2].keys()
            for key in results[0][2]:
                np.testing.assert_array_equal(results[0][2][key], results[1][2][key])
            a, b = [v[3]['regions'] for v in results]
            assert a['identity'] == b['identity'] and a['cells']['rows'] == b['cells']['rows']


def test_joint_mapless_cores_equal_single(c2, project, tmp_path, monkeypatch):
    _compare_joint_and_singles(c2, project, tmp_path, monkeypatch, True, False)


def test_single_run_files_are_unchanged(c2, project, tmp_path, monkeypatch):
    import importlib.util
    import json
    import logging
    import subprocess
    from pathlib import Path
    from block01.core import preseg_input
    from test_step2_ownership_move import _fake_result
    source = subprocess.check_output(['git', 'show', '67d73c4:workers/segment_merge_worker.py'])
    baseline_path = tmp_path / 'baseline_worker.py'
    baseline_path.write_bytes(source)
    spec = importlib.util.spec_from_file_location('block01.workers._baseline_c4', baseline_path)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    study, doc, rois, prepare = c2
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    for entry in request['entries']:
        if entry.get('request'):
            entry['request']['input_kind'] = preseg_input.INPUT_KIND['cellpose_wholecell_fusion']
    for i in (0, 2):
        roi = rois[i]
        bbox = roi['bbox_fullres']
        path = str(tmp_path / (roi['name'] + '.zarr'))
        data = zarr.open(path, mode='w', shape=(bbox[1]-bbox[0], bbox[3]-bbox[2], 2),
                         chunks=(64, 64, 2), dtype='uint16')
        data[..., 1] = 100
        data[30:40, 30:40, 0] = 1
        results = []
        for cls, suffix in ((baseline.SegmentMergeWorker, 'baseline'), (SegmentMergeWorker, 'current')):
            w = cls(path, rois=[roi], regions_request=request['entries'][i].get('request'),
                    output_dir=str(tmp_path / (suffix + roi['name'])),
                    seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
            monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
            monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
            w._regions = w._regions_begin()
            w._segment_one_zarr(path, roi['name'], None, False, logging.getLogger('baseline'), bbox=bbox)
            files = sorted(str(p.relative_to(w.output_dir)) for p in Path(w.output_dir).rglob('*') if p.is_file())
            meta = json.loads(Path(w.output_dir, f"segmentation_meta_{roi['name']}.json").read_text())
            def normalize(value):
                if isinstance(value, dict):
                    return {k: normalize(v) for k, v in value.items() if k not in ('created_at', 'run_id')}
                if isinstance(value, list):
                    return [normalize(v) for v in value]
                if isinstance(value, str):
                    return value.replace(w.output_dir, '<run>')
                return value
            results.append((files, normalize(meta)))
        assert results[0] == results[1]


def test_no_state_leaks_between_rois(c2, project, tmp_path, monkeypatch):
    from pathlib import Path
    from block01.core import preseg_input
    from block01.workers import segment_merge_worker as module
    from test_step2_ownership_move import _fake_result
    study, doc, rois, prepare = c2
    target = RD.add_exclusion(doc, [[8, 8], [8, 25], [25, 25], [25, 8]], ['fold'], ['CD8'], '')
    RD.add_exclusion(doc, [[120, 120], [120, 130], [130, 130], [130, 120]], ['fold'], ['CD8'], '')
    RD.add_exclusion(doc, [[140, 140], [140, 145], [145, 145], [145, 140]], ['blur'], ['CD8'], '')
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    from block01.core.regions import analysis as RA
    for entry in request['entries']:
        if entry.get('request'):
            req = entry['request']
            req['input_kind'] = preseg_input.INPUT_KIND['cellpose_wholecell_fusion']
            snap = req['snapshot']
            exclusions = snap['exclusions']
            snap['exclusions'] = [e for e in exclusions if (e['uid'] != target if entry['roi_name'] == 'R1' else e['uid'] == target if entry['roi_name'] == 'R3' else False)]
            req['identity'] = snap['identity'] = RA.identity(snap)
    for roi in rois:
        y0, y1, x0, x1 = roi['bbox_fullres']
        data = zarr.open(str(tmp_path / (roi['name'] + '.zarr')), mode='w',
                         shape=(y1-y0, x1-x0, 2), chunks=(64, 64, 2), dtype='uint16')
        data[..., 1] = 100
        for y in range(10, y1-y0-10, 40):
            for x in range(10, x1-x0-10, 40):
                data[y:y+8, x:x+8, 0] = 1 + y//40*10 + x//40
    w = SegmentMergeWorker(str(tmp_path / 'R1.zarr'), rois=rois, regions_request=request,
                           output_dir=str(tmp_path / 'out'),
                           seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
    w.seg_config['region_fused_paths'] = {r['name']: str(tmp_path / (r['name'] + '.zarr')) for r in rois}
    monkeypatch.setattr(module, 'validate_joint_inputs', lambda *args: None)
    monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
    monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(w, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
    original = w._segment_one_zarr
    seen = []
    def segment(**kwargs):
        name = kwargs['out_prefix']
        assert w._units_meta == {} and w._regions_skipped == {}
        active = w._regions
        if active:
            exclusions = [e['uid'] for e in active['snapshot']['exclusions'] if not e['seg_invalid']]
            assert active['measurement_exclusions'] == exclusions
            assert list(active['bit'].values()) == list(range(len(exclusions)))
        n = original(**kwargs)
        strategy = w._last_region_meta['tile_strategy']
        assert set(strategy.get('units', {})) <= {name}
        regions = strategy.get('regions', {})
        assert set(regions.get('skipped_tiles_without_selected_cores', {})) <= {name}
        seen.append(name)
        return n
    monkeypatch.setattr(w, '_segment_one_zarr', segment)
    errors = []
    w.error.connect(errors.append)
    w.run()
    assert not errors, errors
    assert seen == [r['name'] for r in rois]
    bit_counts = {}
    for name in seen:
        facts = Path(w.output_dir, f'global_cell_regions_{name}.npz')
        if facts.exists():
            with np.load(facts) as f:
                assert np.all(f['meas_bits'] < (1 << len(f['measurement_exclusions'])))
                bit_counts[name] = (len(f['measurement_exclusions']), np.any(f['meas_bits']))
    assert bit_counts['R3'] == (1, True)
    assert bit_counts['R1'][0] == 2
    assert not bit_counts.get('R2', (0, False))[1]


@pytest.mark.parametrize('method', ['cellpose_wholecell_fusion', 'cellpose_wholecell_nuclei'])
@pytest.mark.parametrize('reverse', [False, True])
def test_joint_results_equal_each_single_run(c2, project, tmp_path, monkeypatch, reverse, method):
    import json
    from pathlib import Path
    from block01.core import preseg_input
    from block01.workers import segment_merge_worker as module
    from test_step2_ownership_move import _fake_result
    study, doc, rois, prepare = c2
    rois[1]['bbox_fullres'] = [0, 100, 0, 100]
    rois[2]['bbox_fullres'] = [0, 100, 500, 600]
    RD.add_exclusion(doc, [[10, 10], [10, 30], [30, 30], [30, 10]], ['fold'], 'all', '')
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    assert request['entries'][0]['request']['snapshot']['cores']
    assert not request['entries'][1]['request']['snapshot']['cores']
    request['entries'][2]['request'] = None
    for entry in request['entries']:
        if entry.get('request'):
            entry['request']['input_kind'] = preseg_input.INPUT_KIND[method]
    if reverse:
        rois.reverse()
        request['entries'].reverse()
    (tmp_path / 'project_manifest.json').write_text('{}')
    workspace = tmp_path / 'rois' / 'fixture_workspace'
    workspace.mkdir(parents=True)
    correct = run_store.new_run(str(workspace), 'correct')
    run_store.write_params(correct, {'kind': 'correct'})
    run_store.write_inputs(correct, None)
    run_store.publish(correct)
    fuse = run_store.new_run(str(workspace), 'fuse')
    identity = {'artifact_kind': 'step1_dapi_input_zarr', 'fusion_formula_version': 'v', 'config_hash': 'hash'}
    paths = {}
    for roi in rois:
        y0, y1, x0, x1 = roi['bbox_fullres']
        path = str(Path(fuse, roi['name'] + '.zarr'))
        paths[roi['name']] = path
        data = zarr.open(path, mode='w', shape=(y1-y0, x1-x0, 2), chunks=(64, 64, 2), dtype='uint16')
        data.attrs.update(dict(identity, roi_name=roi['name'], bbox_fullres=roi['bbox_fullres'], complete=True))
        data[..., 1] = 100
        for y in range(10, y1-y0-10, 40):
            for x in range(10, x1-x0-10, 40):
                data[y:y+8, x:x+8, 0] = 1 + y//40*10 + x//40
    run_store.write_params(fuse, {'kind': 'fuse', 'geometry': {'regions': [dict(roi_name=r['name'], bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]}, 'regions': [{'roi_name': r['name'], 'zarr_name': r['name'] + '.zarr'} for r in rois], 'identity': identity})
    run_store.write_inputs(fuse, correct)
    run_store.publish(fuse)
    module.validate_joint_inputs(fuse, rois)
    def run_worker(rs, req, suffix):
        w = SegmentMergeWorker(paths[rs[0]['name']], rois=rs, regions_request=req,
                               output_dir=str(tmp_path / suffix), overlap_px=0,
                               seg_config={'method': method, 'region_fused_paths': paths})
        monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
        monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
        monkeypatch.setattr(w, '_init_segmentation_backend', lambda *a: None)
        def segment(tile, *a, **kw):
            mask = _fake_result(method, tile)
            if method == 'cellpose_wholecell_fusion':
                return mask
            from scipy.ndimage import binary_erosion
            from block01.core.nuclei_pairing import combine_cells_and_nuclei
            labels = np.unique(mask[mask > 0])
            nuclei = np.zeros_like(mask)
            for label in labels[1:]:
                nuclei[binary_erosion(mask == label)] = label
            combined = combine_cells_and_nuclei(mask, nuclei)
            if labels.size:
                assert combined['counts']['cells_without_nucleus'] >= 1
            return {'mask': combined['cells'], 'nuclei': combined['nuclei'],
                    'nuclei_cell': combined['nucleus_cell'], 'nuclei_raw': nuclei,
                    'nuclei_dropped': combined['objects']}
        monkeypatch.setattr(w, '_segment_tile', segment)
        errors = []
        w.error.connect(errors.append)
        w.run()
        assert not errors, errors
        return w, json.loads(Path(w.output_dir, 'segmentation_meta.json').read_text())
    joint_worker, joint_meta = run_worker(rois, request, 'joint_complete')
    assert sum(r['total_cells'] for r in joint_meta['rois']) > 0
    for roi, entry, record in zip(rois, request['entries'], joint_meta['rois']):
        single, single_meta = run_worker([roi], entry.get('request'), 'single_complete_' + roi['name'])
        assert record['total_cells'] == single_meta['rois'][0]['total_cells']
        for stem in ('global_mask_',):
            filename = stem + roi['name'] + '.zarr'
            a = Path(joint_worker.output_dir, filename)
            b = Path(single.output_dir, filename)
            assert a.exists() == b.exists()
            if a.exists():
                np.testing.assert_array_equal(np.asarray(zarr.open(str(a), mode='r')), np.asarray(zarr.open(str(b), mode='r')))
        jr, sr = record, single_meta['rois'][0]
        if method == 'cellpose_wholecell_nuclei':
            for key in ('nuclei_zarr_path', 'nuclei_cell_table_path'):
                a, b = Path(jr[key]), Path(sr[key])
                assert a.exists() and b.exists()
                if key == 'nuclei_zarr_path':
                    assert a.name == f'global_nuclei_mask_{roi["name"]}.zarr'
                    np.testing.assert_array_equal(np.asarray(zarr.open(str(a), mode='r')), np.asarray(zarr.open(str(b), mode='r')))
                else:
                    np.testing.assert_array_equal(np.asarray(zarr.open(str(a), mode='r')), np.asarray(zarr.open(str(b), mode='r')))
        filename = 'global_cell_regions_' + roi['name'] + '.npz'
        a, b = Path(joint_worker.output_dir, filename), Path(single.output_dir, filename)
        assert a.exists() == b.exists()
        if a.exists():
            with np.load(a) as aa, np.load(b) as bb:
                assert aa.files == bb.files
                for key in aa.files:
                    np.testing.assert_array_equal(aa[key], bb[key])
            joint_regions = dict(record['label_store']['regions'])
            single_regions = dict(single_meta['rois'][0]['label_store']['regions'])
            assert joint_regions.pop('source') == 'step2'
            assert Path(joint_regions.pop('snapshot')).name == 'regions_snapshot_' + entry['region_id'] + '.json'
            assert Path(single_regions.pop('snapshot')).name == 'regions_snapshot.json'
            assert Path(joint_regions['cells']['path']).name == Path(single_regions['cells']['path']).name
            joint_regions['cells']['path'] = single_regions['cells']['path']
            assert joint_regions == single_regions


@pytest.mark.parametrize('stopped', [False, True])
def test_error_activating_second_roi_is_named(c2, project, tmp_path, monkeypatch, stopped):
    from pathlib import Path
    from block01.workers import segment_merge_worker as module
    study, doc, rois, prepare = c2
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    for roi in rois:
        Path(tmp_path, roi['name'] + '.zarr').mkdir()
    w = SegmentMergeWorker(str(tmp_path / 'R1.zarr'), rois=rois, regions_request=request,
                           output_dir=str(tmp_path / 'out'),
                           seg_config={'method': 'stardist_nuclei_expansion'})
    w.seg_config['region_fused_paths'] = {r['name']: str(tmp_path / (r['name'] + '.zarr')) for r in rois}
    monkeypatch.setattr(module, 'validate_joint_inputs', lambda *args: None)
    monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
    monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(w, '_init_segmentation_backend', lambda *args: None)
    original = w._regions_begin
    def begin(activate=None):
        if activate == 1:
            w._stop = stopped
            raise RuntimeError('synthetic raster failure')
        return original(activate=activate)
    def segment(**kwargs):
        w._last_region_meta = {}
        return 0
    monkeypatch.setattr(w, '_regions_begin', begin)
    monkeypatch.setattr(w, '_segment_one_zarr', segment)
    errors, finished = [], []
    w.error.connect(errors.append)
    w.job_finished.connect(lambda *args: finished.append(args))
    w.run()
    assert errors == (['Stopped by user.'] if stopped else
                      ['Segmentation failed in ROI “R2”. No result was published.'])
    assert not finished and not Path(w.output_dir, 'segmentation_meta.json').exists()


@pytest.mark.parametrize('collision', [False, True])
def test_alias_never_overwrites_an_roi_named_like_the_workspace(joint, tmp_path, monkeypatch, collision):
    import json
    import tifffile
    from pathlib import Path
    from block01.workers import segment_merge_worker as module
    from test_step2_ownership_move import _fake_result
    run, rois, _ = joint
    paths = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    if collision:
        rois[1]['name'] = 'workspace'
        paths['workspace'] = paths.pop('R2')
    w = SegmentMergeWorker(paths['R1'], rois=rois, output_dir=str(tmp_path / 'out'),
                           seg_config={'method': 'cellpose_wholecell_fusion', 'region_fused_paths': paths}, overlap_px=0)
    w.roi_id = 'workspace'
    monkeypatch.setattr(module, 'validate_joint_inputs', lambda *args: None)
    monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(w, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
    errors = []
    w.error.connect(errors.append)
    w.run()
    assert not errors, errors
    records = json.loads(Path(w.output_dir, 'segmentation_meta.json').read_text())['rois']
    for r in records:
        name = r['roi_name']
        np.testing.assert_array_equal(tifffile.imread(r['paths']['mask_ome']), np.asarray(zarr.open(r['paths']['mask_zarr'], mode='r')))
        expected = np.asarray(zarr.open(paths[name], mode='r'))[..., 1]
        np.testing.assert_array_equal(tifffile.imread(r['paths']['dapi_ome']), expected)
    if not collision:
        for kind in ('mask', 'dapi'):
            np.testing.assert_array_equal(tifffile.imread(Path(w.output_dir, f'global_{kind}_workspace.ome.tiff')),
                                          tifffile.imread(records[0]['paths'][f'{kind}_ome']))


@pytest.mark.parametrize('case', ['stop', 'exception'])
def test_single_roi_stop_and_error_match_head(joint, tmp_path, monkeypatch, case):
    import importlib.util
    import re
    import subprocess
    run, rois, _ = joint
    path = tmp_path / 'baseline_worker.py'
    path.write_bytes(subprocess.check_output(['git', 'show', '67d73c4:workers/segment_merge_worker.py']))
    spec = importlib.util.spec_from_file_location('block01.workers._baseline_stop', path)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    outputs = []
    for cls, name in ((baseline.SegmentMergeWorker, 'baseline'), (SegmentMergeWorker, 'current')):
        w = cls(f'{run}/R1.zarr', rois=rois[:1], output_dir=str(tmp_path / name))
        monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
        monkeypatch.setattr(w, '_init_segmentation_backend', lambda *a: None)
        def segment(**kwargs):
            if case == 'exception':
                raise ValueError('synthetic failure')
            w._stop = True
            w._last_region_meta = {}
            return 0
        monkeypatch.setattr(w, '_segment_one_zarr', segment)
        progress, errors = [], []
        w.progress.connect(lambda *a: progress.append(a))
        w.error.connect(errors.append)
        w.run()
        def normalize(s):
            s = re.sub(r'File "[^"]+", line \d+', 'File <path>, line <n>', s)
            return s.replace(str(tmp_path / name), '<output>')
        outputs.append((progress, [normalize(s) for s in errors]))
    assert outputs[0] == outputs[1]


def test_missing_record_publishes_nothing(joint, tmp_path, monkeypatch):
    from pathlib import Path
    from test_step2_ownership_move import _fake_result
    run, rois, _ = joint
    worker = SegmentMergeWorker(f'{run}/R1.zarr', rois=rois, output_dir=str(tmp_path / 'out'),
                                seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
    worker.seg_config['region_fused_paths'] = {r['name']: f"{run}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(worker, '_segment_tile', lambda tile, *a, **k: _fake_result(worker.method, tile))
    original = worker._segment_one_zarr
    def segment(**kwargs):
        n = original(**kwargs)
        if kwargs['out_prefix'] == 'R2':
            Path(worker._last_region_meta['mask_path']).unlink()
        return n
    monkeypatch.setattr(worker, '_segment_one_zarr', segment)
    errors, finished = [], []
    worker.error.connect(errors.append)
    worker.job_finished.connect(lambda *a: finished.append(a))
    worker.run()
    assert errors == ['Segmentation failed in ROI “R2”. No result was published.']
    assert not finished and not Path(worker.output_dir, '.done').exists()
    assert not Path(worker.output_dir, 'segmentation_meta.json').exists()


@pytest.fixture
def c5_published_joint(joint, monkeypatch):
    import json
    from pathlib import Path
    from test_step2_ownership_move import _fake_result
    fuse, rois, _ = joint
    workspace = Path(run_store.roi_dir_of(fuse))
    (workspace / 'roi_manifest.json').write_text(json.dumps({'roi_id': 'workspace', 'display_name': 'Workspace'}))
    worker = SegmentMergeWorker(f'{fuse}/R1.zarr', rois=rois, output_dir=str(workspace / 'step2'),
                                seg_config={'method': 'cellpose_wholecell_fusion'}, overlap_px=0)
    worker.seg_config['region_fused_paths'] = {r['name']: f"{fuse}/{r['name']}.zarr" for r in rois}
    monkeypatch.setattr(worker, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(worker, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(worker, '_segment_tile', lambda tile, *a, **k: _fake_result(worker.method, tile))
    errors, finished = [], []
    worker.error.connect(errors.append)
    worker.job_finished.connect(lambda *a: finished.append(a))
    worker.run()
    assert not errors, errors
    return worker, workspace, rois, finished


def test_joint_run_is_published_once_and_complete(c5_published_joint):
    import json
    from pathlib import Path
    worker, workspace, rois, finished = c5_published_joint
    runs = run_store.list_runs(str(workspace), 'segment')
    assert len(runs) == 1 and len(finished) == 1
    assert Path(runs[0], '.done').is_file()
    meta = json.loads(Path(runs[0], 'segmentation_meta.json').read_text())
    assert [r['roi_name'] for r in meta['rois']] == [r['name'] for r in rois]
    assert all(Path(r['mask_path']).is_file() for r in meta['rois'])


def test_existing_readers_accept_a_joint_run(c5_published_joint):
    from block01.core import step3_masks, quant_sources
    worker, workspace, rois, _ = c5_published_joint
    runs = step3_masks.list_runs(str(workspace))
    assert len(runs) == 1 and runs[0].display
    assert [e.roi_name for e in step3_masks.entries(runs)] == [r['name'] for r in rois]
    for roi in rois:
        try:
            job = quant_sources.resolve_quant_job(runs[0], roi['name'])
        except quant_sources.QuantSourceError as exc:
            assert str(exc)
        else:
            assert job.roi_name == roi['name']


@pytest.fixture
def c5_joint_regions(c2, project, tmp_path, monkeypatch, request):
    import json
    from pathlib import Path
    from block01.core import preseg_input
    from test_step2_ownership_move import _fake_result
    mode = getattr(request, "param", "mixed")
    study, doc, rois, prepare = c2
    if mode == "cores":
        rois[2]["bbox_fullres"] = [400, 700, 100, 400]
    if mode == "skipped":
        from test_regions_r1 import _key
        RD.set_run(doc, _key(1, 1), True)
    RK.save(project, doc, study)
    request, why = prepare()
    assert not why
    if mode == "only_skipped":
        for entry in request["entries"]:
            if entry.get("request") and entry["request"]["snapshot"]["cores"]:
                entry["skip"] = "no core of this ROI can run"
                entry["request"] = None
    if mode == "grid":
        for entry in request["entries"]:
            entry["request"] = None
            entry["skip"] = None
    for entry in request['entries']:
        if entry.get('request'):
            entry['request']['input_kind'] = preseg_input.INPUT_KIND['cellpose_wholecell_fusion']
    workspace = Path(tmp_path, 'newproject', 'rois', 'workspace')
    workspace.mkdir(parents=True)
    import tifffile
    from block01.core import provenance as prov
    project_root = workspace.parent.parent
    (project_root / 'project_manifest.json').write_text(json.dumps({'version': 1, 'project_schema_version': 1}))
    slide = project_root / 'slide.ome.tif'
    tifffile.imwrite(str(slide), np.zeros((2, 32, 32), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
    (workspace / 'roi_manifest.json').write_text(json.dumps({'roi_id': 'workspace', 'source_ome': str(slide)}))
    settings = workspace / 'settings' / 'step0'
    settings.mkdir(parents=True)
    (settings / 'roi_config.json').write_text(json.dumps(rois))
    correct = run_store.new_run(str(workspace), 'correct')
    run_store.write_params(correct, {'kind': 'correct'})
    run_store.write_inputs(correct, None)
    run_store.publish(correct)
    fuse = run_store.new_run(str(workspace), 'fuse')
    identity = {'artifact_kind': 'step1_dapi_input_zarr', 'fusion_formula_version': 'v', 'config_hash': 'hash'}
    for r in rois:
        y0, y1, x0, x1 = r['bbox_fullres']
        a = zarr.open(str(Path(fuse, r['name'] + '.zarr')), mode='w', shape=(y1-y0, x1-x0, 2), dtype='uint16')
        a.attrs.update(dict(identity, roi_name=r['name'], bbox_fullres=r['bbox_fullres'], complete=True))
    run_store.write_params(fuse, {'kind': 'fuse', 'identity': identity,
        'geometry': {'regions': [dict(roi_name=r['name'], bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]},
        'regions': [{'roi_name': r['name'], 'zarr_name': r['name'] + '.zarr'} for r in rois]})
    run_store.write_inputs(fuse, correct)
    run_store.publish(fuse)
    sid = prov.ensure_raw_slide(str(project_root), str(slide))
    for r in rois:
        assert prov.register_fused(str(Path(fuse, r['name'] + '.zarr')), str(slide), r)
    assert prov.register(str(project_root), 'regions_layout', prov.location(str(project_root), RK.saved_path(str(workspace))),
                         request['content_sha256'], slide_id=sid, workspace_id='workspace')
    w = SegmentMergeWorker(str(Path(fuse, 'R1.zarr')), rois=rois, regions_request=request,
        output_dir=str(workspace / 'step2'), seg_config={'method': 'cellpose_wholecell_fusion',
        'region_fused_paths': {r['name']: str(Path(fuse, r['name'] + '.zarr')) for r in rois}}, overlap_px=0)
    monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
    monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(w, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
    errors = []
    w.error.connect(errors.append)
    w.run()
    assert not errors, errors
    return w, request, json.loads(Path(w.output_dir, 'segmentation_meta.json').read_text())


def test_joint_regions_run_lists_each_roi(c5_joint_regions):
    from pathlib import Path
    worker, request, meta = c5_joint_regions
    rr = meta['regions_run']
    assert rr['joint'] is True and rr['source'] == 'step2'
    expected = [e for e in request['entries'] if e.get('request') and not e.get('skip')]
    assert [(r['roi_name'], r['region_id']) for r in rr['rois']] == [(e['roi_name'], e['region_id']) for e in expected]
    assert all(r['content_sha256'] == rr['content_sha256'] and Path(r['snapshot']).is_file() for r in rr['rois'])
    assert [r['region_id'] for r in meta['rois']] == [e['region_id'] for e in request['entries'] if not e.get('skip')]
    from block01.core import step3_masks, quant_sources
    run = step3_masks.load_run(worker.output_dir)
    assert not isinstance(run, str)
    entries = step3_masks.entries([run])
    assert [e.roi_name for e in entries] == [r['roi_name'] for r in meta['rois']]
    for entry in entries:
        try:
            job = quant_sources.resolve_quant_job(run, entry.roi_name)
        except quant_sources.QuantSourceError as exc:
            assert str(exc)
        else:
            assert job.roi_name == entry.roi_name


@pytest.mark.parametrize('c5_joint_regions', ['cores', 'grid', 'mixed'], indirect=True)
def test_joint_summary_layouts(c5_joint_regions, request):
    import json
    from pathlib import Path
    worker, req, meta = c5_joint_regions
    layouts = [r['layout'] for r in meta['rois']]
    mode = layouts[0] if len(set(layouts)) == 1 else 'mixed'
    assert mode == request.node.callspec.params['c5_joint_regions']
    strategy = meta['tile_strategy']
    assert strategy['layout'] == mode
    assert set(strategy['regions']) == {r['roi_name'] for r in meta['rois']}
    for r in meta['rois']:
        per_roi = json.loads(Path(worker.output_dir, 'segmentation_meta_' + r['roi_name'] + '.json').read_text())
        assert strategy['regions'][r['roi_name']] == per_roi['tile_strategy']
    tiles = run_store.read_params(worker.output_dir)['tiles']
    if mode == 'cores':
        assert tiles == {'layout': 'cores', 'part_overlap_px': worker._part_overlap()}
    elif mode == 'grid':
        assert tiles == {'n_rows': worker.n_rows, 'n_cols': worker.n_cols, 'overlap_px': worker.overlap_px}
    else:
        assert tiles == {'layout': 'mixed', 'n_rows': worker.n_rows, 'n_cols': worker.n_cols,
                         'overlap_px': worker.overlap_px, 'part_overlap_px': worker._part_overlap()}


def test_joint_provenance_names_every_roi_and_one_save(c5_joint_regions):
    from block01.core import provenance as prov
    worker, req, meta = c5_joint_regions
    root = prov.find_workspace(worker.output_dir)[0]
    entries = prov.load_entries(root)
    result = next(e for e in entries if e['kind'] == 'segmentation_run' and e['token'] == worker.result_id)
    by_id = {e['artifact_id']: e for e in entries}
    dependencies = [by_id[x] for x in result['depends_on']]
    assert sorted(e['kind'] for e in dependencies) == ['fused'] * len(meta['rois']) + ['regions_layout']
    assert set(result['operates_on']) == {r['region_id'] for r in meta['rois']}
    assert result['parameters']['regions'] == [{k: v for k, v in r.items() if k != 'snapshot'} for r in meta['regions_run']['rois']]


def test_later_save_does_not_change_joint_provenance(c5_joint_regions, c2):
    import copy
    from block01.core import provenance as prov
    worker, req, meta = c5_joint_regions
    root, ws = prov.find_workspace(worker.output_dir)
    study, doc, _, _ = c2
    RD.add_exclusion(doc, [[10, 10], [10, 30], [30, 30], [30, 10]], ['fold'], 'all', '')
    RK.save(ws, doc, study)
    new_token = RK.load_saved(ws, SID)['content_sha256']
    assert new_token != req['content_sha256']
    later = prov.register(root, 'regions_layout', prov.location(root, RK.saved_path(ws)), new_token)
    again = copy.deepcopy(meta)
    again['run_id'] += '_registration_after_save'
    aid = prov.register_segmentation_run(worker.output_dir, again)
    entries = prov.load_entries(root)
    record = next(e for e in entries if e['artifact_id'] == aid)
    layouts = [e for e in entries if e['artifact_id'] in record['depends_on'] and e['kind'] == 'regions_layout']
    assert len(layouts) == 1 and layouts[0]['token'] == req['content_sha256']
    assert later not in record['depends_on']


@pytest.mark.parametrize('c5_joint_regions', ['skipped'], indirect=True)
def test_skipped_roi_in_provenance(c5_joint_regions):
    from block01.core import provenance as prov
    worker, req, meta = c5_joint_regions
    root = prov.find_workspace(worker.output_dir)[0]
    entries = prov.load_entries(root)
    record = next(e for e in entries if e['kind'] == 'segmentation_run' and e['token'] == worker.result_id)
    skipped = [e for e in req['entries'] if e.get('skip')]
    assert skipped
    assert record['parameters']['skipped_rois'] == [{'roi_name': e['roi_name'], 'region_id': e['region_id'], 'reason': e['skip']} for e in skipped]
    assert not ({e['region_id'] for e in skipped} & set(record['operates_on']))
    fused = [e for e in entries if e['artifact_id'] in record['depends_on'] and e['kind'] == 'fused']
    assert {e['parameters']['roi_name'] for e in fused} == {r['roi_name'] for r in meta['rois']}


@pytest.mark.parametrize('c5_joint_regions', ['only_skipped'], indirect=True)
def test_save_is_recorded_when_every_cored_roi_was_skipped(c5_joint_regions):
    from block01.core import provenance as prov
    worker, req, meta = c5_joint_regions
    assert meta['regions_run'] == {'joint': True, 'source': 'step2', 'content_sha256': req['content_sha256'],
                                   'fusion_settings_hash': None, 'rois': []}
    root = prov.find_workspace(worker.output_dir)[0]
    entries = prov.load_entries(root)
    record = next(e for e in entries if e['kind'] == 'segmentation_run' and e['token'] == worker.result_id)
    layouts = [e for e in entries if e['artifact_id'] in record['depends_on'] and e['kind'] == 'regions_layout']
    assert [e['token'] for e in layouts] == [req['content_sha256']]
    assert record['parameters']['regions'] == [] and record['parameters']['skipped_rois']


def test_stop_while_publishing_publishes_nothing(c5_published_joint, monkeypatch):
    from pathlib import Path
    from test_step2_ownership_move import _fake_result
    seed, workspace, rois, _ = c5_published_joint
    before = run_store.list_runs(str(workspace), 'segment')
    w = SegmentMergeWorker(seed.zarr_path, rois=rois, output_dir=seed.project_output_dir,
                           seg_config=dict(seed.seg_config), overlap_px=0)
    monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
    monkeypatch.setattr(w, '_init_segmentation_backend', lambda *args: None)
    monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
    original = run_store.write_inputs
    def stop_here(*args):
        w._stop = True
        return original(*args)
    monkeypatch.setattr(run_store, 'write_inputs', stop_here)
    errors, finished = [], []
    w.error.connect(errors.append)
    w.job_finished.connect(lambda *a: finished.append(a))
    w.run()
    assert errors == ['Stopped by user.'] and not finished
    assert not Path(w.output_dir, '.done').exists()
    assert run_store.list_runs(str(workspace), 'segment') == before


@pytest.mark.parametrize('case', ['cores', 'plain_single', 'plain_joint'])
def test_single_run_summary_params_and_provenance_match_head(c5_joint_regions, tmp_path, monkeypatch, case):
    import importlib.util
    import json
    import subprocess
    from pathlib import Path
    from block01.core import provenance as prov
    from block01.workers import segment_merge_worker as current
    from test_step2_ownership_move import _fake_result
    source = subprocess.check_output(['git', 'show', 'c9c509f:workers/segment_merge_worker.py'])
    path = tmp_path / 'head_worker.py'
    path.write_bytes(source)
    spec = importlib.util.spec_from_file_location('block01.workers._c5_head', path)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    head_prov_path = tmp_path / 'head_provenance.py'
    head_prov_path.write_bytes(subprocess.check_output(['git', 'show', 'c9c509f:core/provenance.py']))
    spec = importlib.util.spec_from_file_location('block01.core._c5_head_provenance', head_prov_path)
    head_prov = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(head_prov)
    baseline.register_segmentation_run = head_prov.register_segmentation_run
    seed, req, _ = c5_joint_regions
    rois = seed.rois if case == 'plain_joint' else seed.rois[:1]
    regions = req['entries'][0]['request'] if case == 'cores' else None
    outputs = []
    for module in (baseline, current):
        w = module.SegmentMergeWorker(seed.zarr_path, rois=rois, regions_request=regions,
            output_dir=seed.project_output_dir, seg_config=dict(seed.seg_config), overlap_px=0)
        monkeypatch.setattr(w, '_workspace_slide_id', lambda: SID)
        monkeypatch.setattr(w, '_uses_torch_backend', lambda: False)
        monkeypatch.setattr(w, '_init_segmentation_backend', lambda *args: None)
        monkeypatch.setattr(w, '_segment_tile', lambda tile, *a, **k: _fake_result(w.method, tile))
        errors = []
        w.error.connect(errors.append)
        w.run()
        assert not errors, errors
        root = prov.find_workspace(w.output_dir)[0]
        record = next(e for e in prov.load_entries(root) if e['kind'] == 'segmentation_run' and e['token'] == w.result_id)
        summary = json.loads(Path(w.output_dir, 'segmentation_meta.json').read_text())
        params = run_store.read_params(w.output_dir)
        def normalize(value):
            if isinstance(value, dict):
                return {k: normalize(v) for k, v in value.items() if k not in
                        ('created_at', 'run_id', 'result_id', 'segmentation_run_id', 'artifact_id', 'token',
                         'runtime', 'channel_cache', 'software')}
            if isinstance(value, list):
                return [normalize(v) for v in value]
            if isinstance(value, str):
                return value.replace(w.output_dir, '<run>').replace(w.result_id, '<id>')
            return value
        outputs.append(normalize({'summary': summary, 'params': params, 'provenance': record}))
    if case == 'plain_joint':                                   # C6: each ROI's own identity
        from block01.core.project_identity import region_id_of_roi
        for rec, roi in zip(outputs[1]['summary']['rois'], rois):
            assert {k: rec.pop(k) for k in ('region_id', 'polygon_fullres', 'regions_snapshot', 'layout')} == {
                'region_id': region_id_of_roi(SID, roi), 'polygon_fullres': roi['polygon_fullres'],
                'regions_snapshot': None, 'layout': 'grid'}
        assert outputs[1]['provenance'].pop('operates_on') == sorted(region_id_of_roi(SID, r) for r in rois)
        outputs[0]['provenance'].pop('operates_on')         # the fixture's slide id is not the file's
    assert outputs[0] == outputs[1]


# C6: what the page shows
def _saved_cores(page, monkeypatch, *polygons):
    """A last Regions Save with one core per polygon."""
    doc = {'slide_id': 's', 'slide_shape': [100, 100], 'map_sha256': '',
           'cores': {f'c{i}': {'pieces': [f'p{i}']} for i in range(len(polygons))},
           'pieces': {f'p{i}': {'polygon': [list(q) for q in p]} for i, p in enumerate(polygons)}}
    page._roi_dir = 'workspace'
    monkeypatch.setattr(RK, 'load_saved', lambda *a: {'document': doc})


def test_preview_of_a_mixed_run_keeps_the_grid_controls(page, joint, monkeypatch):
    run, rois, params = joint
    _saved_cores(page, monkeypatch, [[42, 1], [48, 1], [42, 6]])                  # in R2, not the shown ROI
    select(page, run, rois, params)
    page._roi_dir = 'workspace'
    page.refresh_core_outlines()
    assert page._run_grid_lbl.text() == '3 ROIs · 1 by cores · 2 by grid. Grid settings apply to the grid ROIs.'
    assert not page._run_grid_lbl.isHidden() and page._rows_spin.isEnabled() and page._cores_preview == 0
    _saved_cores(page, monkeypatch, [[0, 0], [90, 0], [90, 10], [0, 10]])
    page.refresh_core_outlines()
    assert not page._rows_spin.isEnabled() and page._cores_preview
    _saved_cores(page, monkeypatch, [[42, 1], [48, 1], [42, 6]])
    page.refresh_core_outlines()
    assert not page._run_grid_lbl.isHidden()
    page._rois = rois[:1]                                                       # one ROI: nothing of it stays
    page.refresh_core_outlines()
    assert page._rows_spin.isEnabled() and page._run_grid_lbl.isHidden()


@pytest.mark.parametrize('why, shown', [
    ('ROI “R2” cannot run. The outline is broken. No ROI was started.', None),
    ('These ROIs cannot run:\nR1 — no core is ticked to run', None),
    ('the Regions result cannot be read', 'This run cannot follow the Regions result: the Regions result cannot be read.')])
def test_refusals_are_shown_as_written(page, joint, monkeypatch, why, shown):
    run, rois, params = joint
    select(page, run, rois, params)
    page.manual_regions = lambda *a: (None, why)
    messages, starts, _ = capture(monkeypatch)
    page._run()
    assert messages == [shown or why] and not starts


@pytest.mark.parametrize('skip', [False, True])
def test_page_shows_the_progress_of_all_rois(page, joint, monkeypatch, tmp_path, skip):
    from block01.ui import step2_page
    from block01.core.project_identity import region_id_of_roi
    from test_step2_ownership_move import _fake_result
    run, rois, params = joint
    select(page, run, rois, params)
    page._rows_spin.setValue(2)
    page._out_edit.setText(str(tmp_path / 'out'))
    if skip:
        entries = [dict(roi_name=r['name'], region_id=region_id_of_roi('slide', r), bbox_fullres=r['bbox_fullres'],
                        polygon_fullres=r['polygon_fullres'], request=None,
                        skip='no core is ticked to run' if r['name'] == 'R2' else '') for r in rois]
        page._stardist_grid_ok_for_run = lambda *a: True
        page.manual_regions = lambda *a: ({'joint': True, 'entries': entries, 'content_sha256': 'x'}, '')
    seen, tiles, boxes = [], [], []

    class Worker(SegmentMergeWorker):
        _workspace_slide_id = lambda self: 'slide'
        _uses_torch_backend = lambda self: False
        _init_segmentation_backend = lambda self, *a: None

        def _segment_tile(self, tile, *a, **k):
            return _fake_result(self.method, tile)

        def start(self):
            self.error.connect(lambda m: pytest.fail(m))
            self.progress.connect(lambda *a: seen.append((page._prog_bar.value(), page._prog_lbl.text())))
            self.run()
    monkeypatch.setattr(step2_page, 'SegmentMergeWorker', Worker)
    monkeypatch.setattr(step2_page.QMessageBox, 'critical', lambda *a: pytest.fail(a[-1]))
    monkeypatch.setattr(page, '_set_tile_colour', lambda *a: tiles.append(a))
    monkeypatch.setattr(step2_page.QMessageBox, 'exec', lambda self: boxes.append(self.text()))
    page._run()
    names = ['R1', 'R3'] if skip else ['R1', 'R2', 'R3']
    n = len(names)
    texts = [t for _, t in seen]
    for i, name in enumerate(names, 1):
        assert any(t.startswith(f'ROI {i}/{n} · {name} · grid · ') and t.endswith(' cells so far') for t in texts)
    assert all(t.startswith('ROI ') for t in texts)
    percents = [p for p, _ in seen]
    assert percents == sorted(percents) and percents[-1] == 100 and percents[0] == 0
    first = boxes[0].splitlines()[0]
    assert first.startswith(f'Completed {n} ROIs. Total cells: ') and first.endswith('. Skipped: R2.' if skip else '.')
    assert not [t for t in tiles if t[2] != 'idle'] and page._run_progress['state'] == {}
    page._run_progress['token'] = page._run_identity()
    page._refresh_run_view()                                                    # back on the page
    assert page._prog_lbl.text().startswith('✓ Done!')


def test_seam_cells_are_counted_at_the_end_of_each_roi(page):
    page._run_progress = {'grid': (1, 1), 'state': {}, 'rois': [('R1', 'grid'), ('R2', 'grid')]}
    page._on_progress(0, 2, 'Segmenting ROI [1/2]: R1…')
    page._on_tile_done(0, 1, 6)
    page._on_progress(1, 2, '✓ ROI R1: 1,207 cells  (cumulative: 1,207)')
    assert page._prog_lbl.text() == 'ROI 1/2 · R1 · grid · 1207 cells so far' and page._prog_bar.value() == 50
    assert page._cells_lbl.text() == 'Total cells detected: 1,207'


def test_joint_run_shows_the_shown_rois_own_cores(page, joint, monkeypatch):
    run, rois, params = joint
    select(page, run, rois, params)
    req = _c3_request(rois, ['cores', 'grid', 'cores'])
    req['entries'][0]['request']['snapshot'] = {'mode': 'cores', 'cores': [1], 'mine': 'R1'}
    page._stardist_grid_ok_for_run = lambda *a: True
    page.manual_regions = lambda *a: (req, '')
    from block01.ui import step2_page

    class Worker(SegmentMergeWorker):
        def start(self):
            pass
    monkeypatch.setattr(step2_page, 'SegmentMergeWorker', Worker)
    monkeypatch.setattr(page, 'refresh_core_outlines', lambda: None)
    page._run()
    assert page._run_core_snapshot['mine'] == 'R1'
    assert page._run_progress['rois'] == [('R1', 'cores'), ('R2', 'grid'), ('R3', 'cores')]
    page._worker._units_meta = {'R2': [{'core_uid': 'other'}]}
    page._on_tile_done(0, 1, 5)
    assert page._core_states() == {} and page._cells_lbl.text() == 'Total cells detected: 5'


def test_one_click_from_step2_to_step4(page, monkeypatch, tmp_path):
    """Run on the page -> the published run -> Step3's list -> Step4's file of all ROIs."""
    import json
    from pathlib import Path
    import anndata
    from block01.core import quant_sources as qs, step3_masks
    from block01.ui import step2_page
    from block01.workers.feature_extract_worker import run_extraction
    from test_quant_sources import build_project
    from test_step2_ownership_move import _fake_result
    boxes = {'R1': [0, 60, 0, 70], 'R2': [60, 130, 60, 130], 'R3': [0, 50, 80, 150]}
    project = build_project(tmp_path, rois=list(boxes.items()))
    rois = [{'name': n, 'bbox_fullres': b, 'polygon_fullres': None} for n, b in boxes.items()]
    manifest = Path(project['ws'], 'roi_manifest.json')
    manifest.write_text(json.dumps({**json.loads(manifest.read_text()), 'roi_id': 'ws1'}))
    old = {str(f): f.stat().st_mtime_ns for f in Path(project['run_dir']).rglob('*') if f.is_file()}
    fuse = run_store.new_run(project['ws'], 'fuse')
    identity = {'artifact_kind': 'step1_dapi_input_zarr', 'fusion_formula_version': 'v', 'config_hash': 'hash'}
    for name, (y0, y1, x0, x1) in boxes.items():
        a = zarr.open(f'{fuse}/{name}.zarr', mode='w', shape=(y1 - y0, x1 - x0, 2), dtype='uint16')
        a[:] = 7
        a.attrs.update(dict(identity, roi_name=name, bbox_fullres=boxes[name], complete=True))
    params = {'kind': 'fuse', 'identity': identity,
              'geometry': {'regions': [dict(roi_name=r['name'], bbox_fullres=r['bbox_fullres'],
                                            polygon_fullres=None) for r in rois]},
              'regions': [{'roi_name': n, 'zarr_name': f'{n}.zarr'} for n in boxes]}
    run_store.write_params(fuse, params)
    run_store.write_inputs(fuse, project['step0'])
    run_store.publish(fuse)
    page.set_roi_context(roi_id='ws1', roi_dir=project['ws'], step2_dir=str(Path(project['ws'], 'step2')))
    select(page, fuse, rois, params)
    page._overlap_spin.setValue(0)

    class Worker(SegmentMergeWorker):
        _uses_torch_backend = lambda self: False
        _init_segmentation_backend = lambda self, *a: None

        def _segment_tile(self, tile, *a, **k):
            return _fake_result(self.method, tile)

        def start(self):
            self.error.connect(lambda m: pytest.fail(m))
            self.run()
    monkeypatch.setattr(step2_page, 'SegmentMergeWorker', Worker)
    monkeypatch.setattr(step2_page.QMessageBox, 'exec', lambda self: 0)
    page._run()
    run = page._last_output_dir
    assert run != project['run_dir'] and run_store.is_done(run)
    assert [r['layout'] for r in json.loads(Path(run, 'segmentation_meta.json').read_text())['rois']] == ['grid'] * 3
    listed = next(r for r in step3_masks.list_runs(project['ws']) if r.run_dir == run)
    assert [e.roi_name for e in step3_masks.entries([listed])] == list(boxes)
    meta = json.loads(Path(run, 'segmentation_meta.json').read_text())
    counts = {r['roi_name']: r['total_cells'] for r in meta['rois']}
    assert all(counts.values())
    jobs, skipped = qs.resolve_run_jobs(run)
    assert [j.roi_name for _, j in jobs] == list(boxes) and not skipped
    assert all(key.startswith('reg_') for key, _ in jobs)
    result = run_extraction(run, '', all_rois=True)
    data = anndata.read_h5ad(result['h5ad'])
    assert data.obs['roi_name'].value_counts().to_dict() == counts
    for name, (y0, y1, x0, x1) in boxes.items():
        mine = data.obs[data.obs['roi_name'] == name]
        assert mine['centroid_x'].between(x0, x1).all() and mine['centroid_y'].between(y0, y1).all()
    assert old == {str(f): f.stat().st_mtime_ns for f in Path(project['run_dir']).rglob('*') if f.is_file()}
