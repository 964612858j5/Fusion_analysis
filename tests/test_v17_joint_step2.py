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
