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
    def run(ask=lambda _: True, joint=True):
        return MainWindow._step2_manual_regions(w, 'stardist_nuclei_expansion', fused, rois, ask, joint=joint)
    return study, doc, rois, run


def test_public_path_still_refuses_several_rois(c2, project):
    study, doc, _, run = c2
    RK.save(project, doc, study)
    assert 'separate workspaces' in run(joint=False)[1]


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


def test_worker_still_refuses_a_valid_joint_request(c2, project, tmp_path, monkeypatch):
    study, doc, rois, run = c2
    RK.save(project, doc, study)
    req, why = run()
    assert why == ''
    worker = SegmentMergeWorker('unused', rois=rois, output_dir=str(tmp_path))
    worker.method = 'stardist_nuclei_expansion'
    worker._regions_request = req
    monkeypatch.setattr(worker, '_workspace_slide_id', lambda: SID)
    before = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*'))
    with pytest.raises(RuntimeError, match='covers one region'):
        worker._regions_begin()
    assert sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob('*')) == before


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
