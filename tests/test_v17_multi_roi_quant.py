"""D1 synthetic multi-ROI source checks."""
import os
import json
from pathlib import Path

import pytest
from block01.core import quant_sources as qs
from test_quant_sources import build_project


needs_spatialdata = pytest.mark.skipif(not os.environ.get('BLOCK01_SPATIALDATA_PYTHON'),
                                       reason='BLOCK01_SPATIALDATA_PYTHON is not set')


def _project(tmp_path):
    p = build_project(tmp_path, rois=[('R2', [0, 60, 0, 60]), ('R1', [60, 120, 60, 120])])
    path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text())
    for i, record in enumerate(meta['rois']):
        record['region_id'] = f'id{i}'
    path.write_text(json.dumps(meta))
    return p, path, meta


def test_resolve_all_rois_in_recorded_order(tmp_path):
    p, _, _ = _project(tmp_path)
    jobs, skipped = qs.resolve_run_jobs(p['run_dir'])
    assert [(k, j.roi_name) for k, j in jobs] == [('id0', 'R2'), ('id1', 'R1')]
    assert not skipped
    assert qs.resolve_quant_job(p['run_dir']).roi_name == 'R2'


def test_skipped_rois_are_returned_not_run(tmp_path):
    p, path, meta = _project(tmp_path)
    skipped = {'roi_name': 'R3', 'region_id': 'id3', 'reason': 'empty'}
    meta['skipped_rois'] = [skipped]
    path.write_text(json.dumps(meta))
    jobs, got = qs.resolve_run_jobs(p['run_dir'])
    assert got == [skipped] and len(jobs) == 2
    meta['skipped_rois'].append({'roi_name': 'R2', 'reason': 'duplicate'})
    path.write_text(json.dumps(meta))
    with pytest.raises(qs.QuantSourceError, match='R2.*skipped'):
        qs.resolve_run_jobs(p['run_dir'])


def test_missing_or_duplicate_record_is_refused_by_name(tmp_path):
    p, path, meta = _project(tmp_path)
    meta['rois'][1]['bbox_fullres'] = None
    path.write_text(json.dumps(meta))
    with pytest.raises(qs.QuantSourceError, match='R1'):
        qs.resolve_run_jobs(p['run_dir'])
    meta['rois'][1]['region_id'] = 'id0'
    path.write_text(json.dumps(meta))
    with pytest.raises(qs.QuantSourceError, match='R1.*duplicate'):
        qs.resolve_run_jobs(p['run_dir'])


def test_different_channels_or_compartment_refused(tmp_path):
    import zarr
    p, path, meta = _project(tmp_path)
    arr = zarr.open_group(p['zarr'], mode='a')['R1']['CD3']
    arr.attrs['correction_param_value'] = 99
    with pytest.raises(qs.QuantSourceError, match='R1.*parameter'):
        qs.resolve_run_jobs(p['run_dir'])
    arr.attrs['correction_param_value'] = 10
    store = meta['rois'][1]['label_store']
    store['nucleus'], store['cell'] = store['cell'], None
    path.write_text(json.dumps(meta))
    with pytest.raises(qs.QuantSourceError, match='R1.*compartment'):
        qs.resolve_run_jobs(p['run_dir'])


def test_old_run_without_region_ids_uses_names(tmp_path):
    p, path, meta = _project(tmp_path)
    for record in meta['rois']:
        del record['region_id']
    path.write_text(json.dumps(meta))
    jobs, _ = qs.resolve_run_jobs(p['run_dir'])
    assert [k for k, _ in jobs] == ['R2', 'R1']


def test_mixed_nuclei_are_resolved(tmp_path):
    p = build_project(tmp_path, rois=[('R1', [0, 60, 0, 60]), ('R2', [60, 120, 60, 120])], nuclei=True)
    path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text())
    meta['rois'][1]['label_store']['nucleus'] = None
    path.write_text(json.dumps(meta))
    jobs, _ = qs.resolve_run_jobs(p['run_dir'])
    assert [job.has_nuclei for _, job in jobs] == [True, False]


def test_missing_nuclei_refused_before_any_output(tmp_path):
    from block01.workers.feature_extract_worker import run_extraction
    p = build_project(tmp_path, rois=[('R1', [0, 60, 0, 60]),
                                      ('R2', [60, 120, 60, 120])], nuclei=True)
    path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text())
    meta['rois'][1]['label_store']['nucleus'] = None
    path.write_text(json.dumps(meta))
    out = tmp_path / 'out'
    for opts in ({'regions': ['nucleus']}, {'features': ['nuclear_summary']}):
        with pytest.raises(ValueError, match='R2 — this run has no nuclei beside its cells'):
            run_extraction(p['run_dir'], str(out), all_rois=True, **opts)
        assert not out.exists()


@needs_spatialdata
def test_spatialdata_all_rois_one_store(tmp_path):
    import os, subprocess
    from block01.workers.feature_extract_worker import run_extraction
    project, _, _ = _project(tmp_path)
    res = run_extraction(project['run_dir'], str(tmp_path / 'out'), all_rois=True,
                         spatialdata=True, spatialdata_python=os.environ['BLOCK01_SPATIALDATA_PYTHON'])
    code = """import spatialdata as sd, anndata as ad, sys, numpy as np, zarr, json
from spatialdata.transformations import get_transformation
s=sd.read_zarr(sys.argv[1]); a=ad.read_h5ad(sys.argv[2]); paths=json.loads(sys.argv[3])
for i, name in enumerate(('R2','R1')):
 t=s.tables['table_'+name]; sub=a[a.obs.roi_name == name]
 assert t.obs_names.tolist()==sub.obs_names.tolist()
 assert np.array_equal(t.X, sub.X, equal_nan=True)
 assert t.uns['spatialdata_attrs']['instance_key']=='cell_id'
 assert set(t.obs.region.astype(str))=={'cell_labels_'+name}
 assert np.array_equal(np.asarray(s.labels['cell_labels_'+name]), zarr.open(paths[i], mode='r')[:])
 assert list(get_transformation(s.labels['cell_labels_'+name], 'global').translation)==([0.,0.] if i==0 else [60.,60.])
"""
    p = subprocess.run([os.environ['BLOCK01_SPATIALDATA_PYTHON'], '-I', '-c', code,
                        res['spatialdata'], res['h5ad'], json.dumps([j.label_path for _, j in res['jobs']])], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    prov = json.loads(Path(res['provenance']).read_text())
    assert [r['table'] for r in prov['spatialdata']['rois']] == ['table_R2', 'table_R1']


@needs_spatialdata
def test_spatialdata_suffixes_are_unique(tmp_path):
    import os
    from block01.workers.feature_extract_worker import run_extraction
    project = build_project(tmp_path, rois=[('A b', [0,60,0,60]), ('a_b', [60,120,60,120]), ('R-1.x.', [0,60,60,120])], decisions={})
    res = run_extraction(project['run_dir'], str(tmp_path / 'out'), all_rois=True,
                         spatialdata=True, spatialdata_python=os.environ['BLOCK01_SPATIALDATA_PYTHON'])
    prov = json.loads(Path(res['provenance']).read_text())
    assert [r['suffix'] for r in prov['spatialdata']['rois']] == ['A_b', 'a_b_2', 'R-1.x']


@needs_spatialdata
def test_spatialdata_stop_or_error_leaves_nothing(tmp_path, monkeypatch):
    import os
    from block01.core import quant_engine as qe
    from block01.workers import feature_extract_worker as worker
    project, _, _ = _project(tmp_path)
    out = tmp_path / 'out'
    python = os.environ['BLOCK01_SPATIALDATA_PYTHON']
    seen = []
    def stop():
        if any(f.endswith('_spatialdata_job.json') for _, _, files in os.walk(tmp_path) for f in files):
            seen.append(True)
        return bool(seen)
    with pytest.raises(qe.QuantStopped):
        worker.run_extraction(project['run_dir'], str(out), all_rois=True, spatialdata=True,
                              spatialdata_python=python, should_stop=stop)
    assert seen
    # an outline that cannot be written for the second ROI: the error names it
    calls = []
    with monkeypatch.context() as m:
        def shapes(_facts):
            calls.append(1)
            return [] if len(calls) == 1 else [{'kind': 'core', 'rings': [['bad', 'bad', 'bad']]}]
        m.setattr(worker, '_spatialdata_shapes', shapes)
        with pytest.raises(ValueError, match='^R1 — the SpatialData export failed: .*No results were published'):
            worker.run_extraction(project['run_dir'], str(out), all_rois=True, spatialdata=True,
                                  spatialdata_python=python)
    bad_script = tmp_path / 'bad_export.py'
    bad_script.write_text("import json, sys\nprint(json.dumps({'ok': False, 'error': 'synthetic failure'}))\nsys.exit(1)\n")
    monkeypatch.setattr(worker, 'SPATIALDATA_SCRIPT', str(bad_script))
    with pytest.raises(ValueError, match='synthetic failure.*No results were published'):
        worker.run_extraction(project['run_dir'], str(out), all_rois=True, spatialdata=True,
                              spatialdata_python=python)
    leftovers = [f for _, dirs, files in os.walk(tmp_path / 'proj') for f in dirs + files
                 if f.endswith('.partial') or f.endswith('_job.json') or f.endswith('.spatialdata.zarr')
                 or f.startswith('.roi_parts_') or f.startswith('quant_')]
    assert leftovers == []


@needs_spatialdata
def test_spatialdata_zero_cell_roi(tmp_path):
    import os, zarr
    from block01.workers.feature_extract_worker import run_extraction
    project, _, _ = _project(tmp_path)
    zarr.open(qs.resolve_quant_job(project['run_dir'], 'R1').label_path, mode='r+')[:] = 0
    res = run_extraction(project['run_dir'], str(tmp_path / 'out'), all_rois=True,
                         spatialdata=True, spatialdata_python=os.environ['BLOCK01_SPATIALDATA_PYTHON'])
    prov = json.loads(Path(res['provenance']).read_text())
    assert prov['spatialdata']['rois'][1]['n_obs'] == 0


def test_progress_names_the_roi(tmp_path):
    from block01.workers.feature_extract_worker import run_extraction
    project = build_project(tmp_path, rois=[('R1', [0, 60, 0, 60]),
                                            ('R2', [60, 120, 60, 120])], decisions={})
    events = []
    run_extraction(project['run_dir'], str(tmp_path / 'out'), all_rois=True,
                   progress=lambda done, total, msg: events.append((done, total, msg)))
    assert any('ROI 2 of 2 · R2 — ' in e[2] for e in events)
    assert all(a[0] <= b[0] for a, b in zip(events, events[1:]))


def test_merge_array_blocks_handles_missing_qc_and_stop(tmp_path, monkeypatch):
    import h5py
    import numpy as np
    from block01.core import quant_engine as qe
    from block01.workers import feature_extract_worker as worker
    monkeypatch.setattr(worker, 'H5AD_BLOCK_ROWS', 2)
    with h5py.File(tmp_path / 'parts.h5', 'w') as f:
        parts = [f.create_group(str(i)) for i in range(3)]
        parts[0].create_dataset('qc', data=np.array([[1], [2], [3]], dtype='u1'))
        parts[2].create_dataset('qc', data=np.array([[4]], dtype='u1'))
        out = f.create_group('out')
        result = worker._merge_array_blocks(out, 'qc', parts, [3, 2, 1], allow_missing=True)
        np.testing.assert_array_equal(result[:].ravel(), [1, 2, 3, 0, 0, 4])
        with pytest.raises(qe.QuantStopped):
            worker._merge_array_blocks(f.create_group('stopped'), 'qc', parts, [3, 2, 1],
                                       should_stop=lambda: True, allow_missing=True)


def test_merge_obs_column_keeps_missing_values(tmp_path):
    import h5py
    import pandas as pd
    from anndata.io import read_elem, write_elem
    from block01.workers.feature_extract_worker import _merge_obs_column
    with h5py.File(tmp_path / 'obs.h5', 'w') as f:
        parts = [f.create_group(str(i)) for i in range(2)]
        write_elem(parts[0], 'category', pd.Categorical(['alpha', 'beta']))
        write_elem(parts[0], 'integer', pd.Series([1, 2]).to_numpy())
        write_elem(parts[0], 'boolean', pd.Series([True, False]).to_numpy())
        write_elem(parts[0], 'fraction', pd.Series([0.5, 0.8]).to_numpy())
        out = f.create_group('out')
        for name in ('category', 'integer', 'boolean', 'fraction'):
            _merge_obs_column(out, name, parts, [2, 1])
            values = read_elem(out[name])
            assert pd.isna(values[-1])
            assert not pd.isna(values[0])


def test_h5ad_part_merge_opens_with_anndata(tmp_path):
    import anndata as ad
    import numpy as np
    import pandas as pd
    from block01.workers.feature_extract_worker import _merge_h5ad_parts
    paths = []
    for i in range(2):
        obs = pd.DataFrame({'cell_id': [1, 2], 'roi_name': pd.Categorical([f'R{i}'] * 2)},
                           index=['1', '2'])
        a = ad.AnnData(X=np.array([[i, 1], [i, 2]], dtype='f4'), obs=obs)
        a.layers['cell_mean'] = a.X.copy()
        a.obsm['dist'] = pd.DataFrame({'m': [1., 2.]}, index=obs.index)
        a.uns['seam_merge'] = 'absent'
        path = tmp_path / f'{i}.h5ad'
        a.write_h5ad(path)
        paths.append(path)
    out = tmp_path / 'combined.h5ad'
    _merge_h5ad_parts(out, paths, ['a', 'b'], ['cell_id', 'roi_name'], {'test': True})
    merged = ad.read_h5ad(out)
    assert list(merged.obs_names) == ['a:1', 'a:2', 'b:1', 'b:2']
    np.testing.assert_array_equal(merged.obs['cell_id'], [1, 2, 1, 2])
    np.testing.assert_array_equal(merged.layers['cell_mean'], merged.X)
    assert list(merged.obsm['dist']['m']) == [1, 2, 1, 2]


def test_h5ad_part_merge_qc_from_later_roi_and_safe_keys(tmp_path):
    import anndata as ad
    import numpy as np
    import pandas as pd
    from block01.workers.feature_extract_worker import _merge_h5ad_parts
    paths = []
    for i, count in enumerate((2, 1)):
        obs = pd.DataFrame({'cell_id': range(1, count + 1)},
                           index=[str(n) for n in range(1, count + 1)])
        a = ad.AnnData(X=np.ones((count, 1), dtype='f4'), obs=obs)
        if i:
            a.layers['measurement_qc'] = np.full((count, 1), 2, dtype='u1')
            a.uns['measurement_qc_codes'] = {'bad': 2}
        path = tmp_path / f'{i}.h5ad'
        a.write_h5ad(path)
        paths.append(path)
    out = tmp_path / 'combined.h5ad'
    _merge_h5ad_parts(out, paths, ['a/b', 'a%2Fb'], ['cell_id'], {})
    merged = ad.read_h5ad(out)
    np.testing.assert_array_equal(merged.layers['measurement_qc'].ravel(), [0, 0, 2])
    assert merged.uns['measurement_qc_codes']['bad'] == 2
    assert set(merged.uns['regions_by_id']) == {'a%2Fb', 'a%252Fb'}


@pytest.mark.parametrize('use_rust', [False, True])
def test_csv_append_missing_fields_and_quoted_roi(tmp_path, monkeypatch, use_rust):
    import csv
    import types
    import numpy as np
    import pandas as pd
    from block01.workers import feature_extract_worker as worker
    formatter = worker._csv_formatter()
    if use_rust and formatter is None:
        pytest.skip('viewer CSV formatter unavailable')
    monkeypatch.setattr(worker, '_csv_formatter', lambda: formatter if use_rust else None)
    result = types.SimpleNamespace(columns=['cell_id', 'area'], ids=np.array([1, 2]),
                                   block=lambda a, b: np.array([[1., 1.5], [2., 2.5]])[a:b])
    frame = pd.DataFrame({'flag': [True, False], 'count': [1, 2], 'fraction': [0.5, np.nan],
                          'roi_name': ['R,"1"', 'R2']})
    path = tmp_path / 'out.csv'
    for column in ('flag', 'count', 'fraction'):
        frame[column] = ''                       # fields this ROI does not have
    worker._write_csv(path, result, frame)
    worker._write_csv(path, result, frame, append=True)
    with path.open(newline='') as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 4
    assert rows[0]['roi_name'] == 'R,"1"'
    assert [rows[1][k] for k in ('flag', 'count', 'fraction')] == ['', '', '']


def test_full_slide_roi_name(tmp_path):
    import anndata
    import csv
    from block01.workers.feature_extract_worker import run_extraction
    p = build_project(tmp_path, decisions={})
    path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text())
    meta['mode'] = 'full_wsi'
    meta['label_store'] = meta.pop('rois')[0]['label_store']
    path.write_text(json.dumps(meta))
    manifest_path = Path(p['ws']) / 'roi_manifest.json'
    manifest = json.loads(manifest_path.read_text())
    manifest['bbox_fullres'] = [10, 140, 20, 150]
    manifest['display_name'] = 'Whole slide'
    manifest_path.write_text(json.dumps(manifest))
    result = run_extraction(p['run_dir'], str(tmp_path / 'out'), write_csv=True)
    ad = anndata.read_h5ad(result['h5ad'])
    assert list(ad.obs['roi_name'].unique()) == ['Full WSI']
    with open(result['csv'], newline='') as f:
        rows = list(csv.DictReader(f))
    assert rows and {r['roi_name'] for r in rows} == {'Full WSI'}


def test_one_region_with_all_rois_is_todays_output(tmp_path):
    import anndata as ad
    from pandas.testing import assert_frame_equal
    from block01.workers.feature_extract_worker import run_extraction
    p = build_project(tmp_path, rois=[('R1', [10, 140, 20, 150])])
    one = run_extraction(p['run_dir'], str(tmp_path / 'one'), write_csv=True)
    all_one = run_extraction(p['run_dir'], str(tmp_path / 'all'), write_csv=True,
                             all_rois=True)
    assert_frame_equal(ad.read_h5ad(one['h5ad']).obs, ad.read_h5ad(all_one['h5ad']).obs)
    assert Path(one['csv']).read_bytes() == Path(all_one['csv']).read_bytes()
    assert len(all_one['jobs']) == 1 and all_one['skipped'] == []


from test_v17_joint_step2 import c5_joint_regions, c2, project  # noqa: F401,E402


def test_joint_worker_run_resolves_with_its_own_facts(c5_joint_regions):
    import tifffile
    import numpy as np
    from block01.utils import run_store
    from block01.core.regions import quant_apply as qa
    worker, _, meta = c5_joint_regions
    workspace = Path(worker.output_dir).parent.parent
    manifest = json.loads((workspace / 'roi_manifest.json').read_text())
    tifffile.imwrite(manifest['source_ome'], np.zeros((2, 800, 800), np.uint16),
                     ome=True, photometric='minisblack', metadata={'axes': 'CYX'})
    fuse = str(Path(worker.zarr_path).parent)
    correct = run_store.correct_run_of(fuse)
    run_store.write_params(correct, {'kind': 'correct', 'channel_decisions': {'unused': 'original'}})
    run_store.write_inputs(worker.output_dir, fuse)
    jobs, _ = qs.resolve_run_jobs(worker.output_dir)
    for (key, job), record in zip(jobs, meta['rois']):
        assert key == record['region_id']
        assert job.regions == record['label_store'].get('regions')
        if job.regions:
            assert job.regions['source'] == 'step2'
            assert Path(qa.load_regions(job).snapshot_path).name == record['regions_snapshot']
    with_regions = [job for _, job in jobs if job.regions]
    assert len(with_regions) >= 2
    from dataclasses import replace
    other = dict(with_regions[0].regions, snapshot=with_regions[1].regions['snapshot'])
    with pytest.raises(qa.RegionsInputError, match='not the one'):     # another ROI's snapshot
        qa.load_regions(replace(with_regions[0], regions=other))


def test_one_roi_h5ad_and_csv_gain_only_roi_name(tmp_path):
    import csv
    import importlib.util
    import subprocess
    import anndata as ad
    import numpy as np
    from pandas.testing import assert_frame_equal
    from block01.workers import feature_extract_worker as current
    p = build_project(tmp_path, rois=[('R1', [10, 140, 20, 150])])
    source = subprocess.check_output(['git', 'show', 'db48a11:workers/feature_extract_worker.py'])
    baseline_path = tmp_path / 'baseline.py'
    baseline_path.write_bytes(source)
    spec = importlib.util.spec_from_file_location('block01.workers._d1_baseline', baseline_path)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    outputs = []
    for module in (baseline, current):
        output = module.run_extraction(p['run_dir'], str(tmp_path / 'out'), write_csv=True)
        data = ad.read_h5ad(output['h5ad'])
        with open(output['csv'], newline='') as f:
            rows = list(csv.reader(f))
        outputs.append((data, rows, json.loads(Path(output['provenance']).read_text()),
                        Path(output['csv']).read_bytes()))
        for path in (output['h5ad'], output['csv'], output['provenance']):
            Path(path).unlink()
    old, new = outputs[0][0], outputs[1][0]
    assert list(new.obs['roi_name']) == ['R1'] * new.n_obs
    assert str(new.obs['roi_name'].dtype) == 'category'
    assert_frame_equal(old.obs, new.obs.drop(columns='roi_name'))
    assert_frame_equal(old.var, new.var)
    np.testing.assert_array_equal(old.X, new.X)
    assert list(old.layers) == list(new.layers)
    for key in old.layers:
        np.testing.assert_array_equal(old.layers[key], new.layers[key])
    assert list(old.obsm) == list(new.obsm)
    assert old.uns.keys() == new.uns.keys()
    def normalized_provenance(value):
        value = dict(value)
        for key in ('created_at', 'timing_seconds', 'total_seconds', 'process_peak_rss_bytes'):
            value.pop(key, None)
        return value
    old_uns, new_uns = dict(old.uns), dict(new.uns)
    assert normalized_provenance(json.loads(old_uns.pop('provenance_json'))) == normalized_provenance(json.loads(new_uns.pop('provenance_json')))
    np.testing.assert_equal(old_uns, new_uns)
    assert normalized_provenance(outputs[0][2]) == normalized_provenance(outputs[1][2])
    old_rows, new_rows = outputs[0][1], outputs[1][1]
    assert new_rows[0][1] == 'roi_name'
    assert all(row[1] == 'R1' for row in new_rows[1:])
    assert [row[:1] + row[2:] for row in new_rows] == old_rows
    assert b''.join(line.replace(b',roi_name,', b',', 1) if i == 0 else
                    line.replace(b',R1,', b',', 1)
                    for i, line in enumerate(outputs[1][3].splitlines(keepends=True))) == outputs[0][3]


# ── all ROIs of a mixed run in one output ───────────────────────────────

PLAIN = 'Plain, "a"'
MIXED = ['Empty', 'TMA', 'Cores', PLAIN, 'Ünregioned']         # the ROI without a cell comes first


def _mixed(tmp_path, nuclei=True):
    """Map-sheet cores, cores without a map, a plain region with a
    measurement exclusion, a ROI without Regions and one without a cell."""
    import os
    import numpy as np
    import zarr
    import test_f4_step4 as T
    from test_cores_mode_step2_step4 import _step4_snapshot
    from block01.core.regions import analysis as RA
    p = build_project(tmp_path, rois=[(n, T.ROI_BBOX) for n in MIXED], nuclei=nuclei)
    run = Path(p['run_dir'])
    path = run / 'segmentation_meta.json'
    tma = T._snapshot(exclusions=[T._excl('m0', ['CD3'])])
    plain = T._snapshot(mode='roi', exclusions=[T._excl('m1', ['CD8'])])
    for name, snap, mode, bits in (('TMA', tma, 'tma', {2: 1, 5: 1}), ('Cores', _step4_snapshot(), 'tma', None),
                                   (PLAIN, plain, 'roi', {1: 1, 7: 1})):
        rec = T._add_regions(p, snap, T._facts(p['labels'][name], 40, bits, mode), roi=name)
        meta = json.loads(path.read_text())
        entry = next(r for r in meta['rois'] if r['roi_name'] == name)
        i = MIXED.index(name)
        for holder, key, new in ((rec, 'snapshot', f'snap_{i}.json'), (rec['cells'], 'path', f'facts_{i}.npz')):
            old = holder[key] if os.path.isabs(holder[key]) else str(run / holder[key])
            os.replace(old, run / new)
            holder[key] = str(run / new)
        entry['label_store']['regions'] = rec
        path.write_text(json.dumps(meta))
    meta = json.loads(path.read_text())
    for i, r in enumerate(meta['rois']):
        r['region_id'] = f'roi_{i:02d}'
    empty = meta['rois'][0]['label_store']
    for kind in ('cell', 'nucleus'):
        if empty.get(kind):
            zarr.open(empty[kind]['path'], mode='a')[:] = 0
            empty[kind]['n_objects'] = 0
    if nuclei:
        table = empty['nucleus_to_cell']
        zarr.open(table['path'], mode='w', shape=(1,), chunks=(1,), dtype='uint32')[:] = 0
        table['length'] = 1
    meta['skipped_rois'] = [{'roi_name': 'R9', 'region_id': 'roi_09', 'bbox_fullres': [0, 5, 0, 5],
                             'polygon_fullres': None, 'reason': 'no core is eligible'}]
    path.write_text(json.dumps(meta))
    return p


OPTIONS = dict(statistics=['mean', 'std', 'max'], regions=['nucleus', 'cytoplasm'],
               features=('morphology', 'nuclear_summary'), distribution=['median', 'p90'],
               markers=['CD3', 'PanCK'], write_csv=True)


def _options(name):
    return dict(OPTIONS, distribution=None, markers=None) if name == 'Empty' else OPTIONS


@pytest.fixture(scope='module')
def mixed_output(tmp_path_factory):
    import anndata as ad
    from block01.workers.feature_extract_worker import run_extraction
    tmp = tmp_path_factory.mktemp('mixed')
    p = _mixed(tmp)
    res = run_extraction(p['run_dir'], '', all_rois=True, **OPTIONS)
    # (the engine's distribution pass refuses a ROI without one object: the old behaviour)
    singles = {n: run_extraction(p['run_dir'], '', roi_name=n, **_options(n)) for n in MIXED}
    return p, res, ad.read_h5ad(res['h5ad']), {n: ad.read_h5ad(r['h5ad']) for n, r in singles.items()}, singles


def _rows_of(data, name):
    return (data.obs['roi_name'] == name).to_numpy()


def test_all_rois_equal_each_roi_alone(mixed_output):
    import numpy as np
    import pandas as pd
    p, res, a, singles, _ = mixed_output
    assert Path(res['h5ad']).parent.name == 'All_ROIs'
    assert a.n_obs == sum(b.n_obs for b in singles.values()) == res['n_cells'] > 100
    start = 0
    for name in MIXED:
        b = singles[name]
        rows = slice(start, start + b.n_obs)
        start += b.n_obs
        assert (a.obs['roi_name'].iloc[rows] == name).all()
        assert a.X.dtype == b.X.dtype == np.float32
        np.testing.assert_array_equal(a.X[rows], b.X)
        assert set(b.layers) <= set(a.layers) and set(a.layers) - set(b.layers) <= {'measurement_qc'}
        for layer in a.layers:
            want = b.layers[layer] if layer in b.layers else np.zeros((b.n_obs, a.n_vars), np.uint8)
            assert a.layers[layer].dtype == want.dtype
            np.testing.assert_array_equal(a.layers[layer][rows], want)
        assert set(a.obsm) == set(singles['TMA'].obsm) and len(a.obsm) == 6
        for key in b.obsm:
            assert list(a.obsm[key].columns) == ['CD3', 'PanCK']
            np.testing.assert_array_equal(a.obsm[key].iloc[rows].to_numpy(), b.obsm[key].to_numpy())
        for col in b.obs.columns:
            x, y = a.obs[col].iloc[rows], b.obs[col]
            if y.dtype.kind in 'fiub':
                np.testing.assert_array_equal(x.to_numpy(dtype=float), y.to_numpy(dtype=float), err_msg=col)
            else:
                assert list(x.astype(object)) == list(y.astype(object)), col
    pd.testing.assert_frame_equal(a.var, singles['TMA'].var)
    assert (a.layers['measurement_qc'] == 1).sum() >= 3
    assert np.isnan(a.X).any()


def test_obs_names_are_unique_and_ids_kept(mixed_output):
    import numpy as np
    _, _, a, singles, _ = mixed_output
    assert a.obs_names.is_unique and a.obs['cell_id'].dtype == np.int64
    want = [f'roi_{i:02d}:{c}' for i, n in enumerate(MIXED) for c in singles[n].obs['cell_id']]
    assert list(a.obs_names) == want
    for frame in a.obsm.values():
        assert list(frame.index) == want


def test_union_columns_missing_stay_missing(mixed_output):
    import numpy as np
    import pandas as pd
    p, res, a, singles, _ = mixed_output
    cols = list(a.obs.columns)
    assert cols[0] == 'cell_id' and cols.index('roi_name') == cols.index('area') - 1
    assert set(cols) == set().union(*[b.obs.columns for b in singles.values()])
    plain, bare = _rows_of(a, PLAIN), _rows_of(a, 'Ünregioned')
    for col in ('core_position_key', 'donor_block_id', 'core_uid', 'core_position_id', 'core_area_px',
                'core_centre_y', 'cell_core_fraction', 'analysis_include'):
        assert a.obs[col][plain].isna().all() and a.obs[col][bare].isna().all(), col
    assert a.obs['slide_id'][bare].isna().all() and a.obs['touches_region_edge'][bare].isna().all()
    assert str(a.obs['core_position_id'].dtype) == 'Int64' and str(a.obs['analysis_include'].dtype) == 'boolean'
    for col in a.obs.select_dtypes('category'):
        assert not {'nan', 'None', '<NA>', ''} & set(a.obs[col].cat.categories.astype(str)) or \
            '' in set().union(*[set(b.obs[col].astype(str)) for b in singles.values() if col in b.obs]), col
    table = pd.read_csv(res['csv'], dtype=str, keep_default_na=False)
    assert list(table['roi_name']) == list(a.obs['roi_name'])
    assert (table.loc[plain | bare, ['core_uid', 'donor_block_id', 'core_area_px', 'analysis_include']] == '').all().all()
    assert (table.loc[bare, 'slide_id'] == '').all()


@pytest.mark.parametrize('rust', [True, False])
def test_csv_rows_equal_each_roi_alone(tmp_path, monkeypatch, rust):
    import csv
    from block01.workers import feature_extract_worker as few
    if rust and few._csv_formatter() is None:
        pytest.skip('viewer CSV formatter unavailable')
    if not rust:
        monkeypatch.setattr(few, '_csv_formatter', lambda: None)
    p = _mixed(tmp_path)
    res = few.run_extraction(p['run_dir'], '', all_rois=True, **OPTIONS)
    rows = list(csv.DictReader(open(res['csv'], newline='', encoding='utf-8')))
    alone = []
    for name in MIXED:
        one = few.run_extraction(p['run_dir'], '', roi_name=name, **_options(name))
        alone += list(csv.DictReader(open(one['csv'], newline='', encoding='utf-8')))
    assert len(rows) == len(alone)
    for got, want in zip(rows, alone):
        assert {k: got[k] for k in want} == want
        assert all(got[k] == '' for k in set(got) - set(want))


def test_zero_cell_roi_is_included(mixed_output):
    _, res, a, singles, _ = mixed_output
    assert singles['Empty'].n_obs == 0
    prov = json.loads(Path(res['provenance']).read_text())
    assert prov['rois'][0]['name'] == 'Empty' and prov['rois'][0]['row_count'] == 0
    assert 'roi_00' in a.uns['regions_by_id']


def test_uns_and_provenance_name_every_roi_and_the_skipped(mixed_output):
    from block01.utils import run_store
    p, res, a, singles, _ = mixed_output
    prov = json.loads(a.uns['provenance_json'])
    assert prov == json.loads(Path(res['provenance']).read_text())
    assert [r['name'] for r in prov['rois']] == MIXED
    first = 0
    for r in prov['rois']:
        assert r['first_row'] == first and r['row_count'] == singles[r['name']].n_obs
        first += r['row_count']
        assert r['channels'] and r['step0'] and r['label_store']['path']
        assert bool(r['distribution']) == bool(r['row_count'])          # each ROI's own passes
    assert prov['n_valid_cells'] == a.n_obs and not {'channels', 'region', 'distribution'} & set(prov)
    assert [s['roi_name'] for s in prov['skipped_rois']] == ['R9']
    by_id = a.uns['regions_by_id']
    assert set(by_id) == {f'roi_{i:02d}' for i in range(5)}
    for i, name in enumerate(MIXED):
        for key in ('regions', 'regions_dropped', 'tma_cores', 'cores'):
            assert (key in by_id[f'roi_{i:02d}']) == (key in singles[name].uns), (name, key)
            assert key not in a.uns
    assert by_id['roi_01']['regions']['identity'] == singles['TMA'].uns['regions']['identity']
    params = run_store.read_params(str(Path(res['h5ad']).parent.parent))
    assert params['roi_names'] == MIXED and params['skipped_rois'][0]['reason'] == 'no core is eligible'
    assert params['region_folder'] == 'All_ROIs' and params['summary'].startswith('5 ROIs')


@pytest.mark.parametrize('where', ['second_roi', 'merge', 'read_error', 'merge_error'])
def test_stop_or_error_in_a_later_roi_leaves_nothing(tmp_path, monkeypatch, where):
    from block01.core import quant_engine as qe
    from block01.workers import feature_extract_worker as few
    p = _mixed(tmp_path)
    runs = Path(p['run_dir']).parent
    earlier = few.run_extraction(p['run_dir'], '', roi_name='TMA')
    kept = Path(earlier['h5ad']).read_bytes()
    before = sorted(str(f) for f in runs.rglob('*'))
    stop = [False]
    def progress(_done, _total, message):
        stop[0] = stop[0] or (where == 'second_roi' and 'ROI 2 of 5' in message)
    merge, column = few._merge_h5ad_parts, few._merge_obs_column
    def in_merge(*args, **kw):
        stop[0] = where == 'merge'
        if where == 'merge_error':
            raise OSError('disk full')
        return merge(*args, **kw)
    monkeypatch.setattr(few, '_merge_h5ad_parts', in_merge)
    if where == 'read_error':
        quantify = qe.quantify
        def broken(job, *args, **kw):
            if job.roi_name == 'Cores':
                raise OSError('the slide cannot be read.')
            return quantify(job, *args, **kw)
        monkeypatch.setattr(qe, 'quantify', broken)
    want = {'read_error': r'^Cores — the slide cannot be read\. No results were published\.$',
            'merge_error': r'^disk full\. No results were published\.$'}.get(where)
    with pytest.raises(ValueError if want else qe.QuantStopped, match=want):
        few.run_extraction(p['run_dir'], '', all_rois=True, progress=progress,
                           should_stop=lambda: stop[0], **OPTIONS)
    assert sorted(str(f) for f in runs.rglob('*')) == before
    assert Path(earlier['h5ad']).read_bytes() == kept


def test_merge_memory_does_not_grow_with_the_number_of_rois(tmp_path, monkeypatch):
    import tracemalloc
    import anndata as ad
    import numpy as np
    import pandas as pd
    from block01.workers import feature_extract_worker as few
    monkeypatch.setattr(few, 'H5AD_BLOCK_ROWS', 500)
    n, c = 4000, 60
    paths = []
    for i in range(6):
        obs = pd.DataFrame({'cell_id': np.arange(1, n + 1), 'area': np.arange(n, dtype=float)},
                           index=[str(k) for k in range(1, n + 1)])
        a = ad.AnnData(X=np.full((n, c), i, np.float32), obs=obs)
        for k in range(4):
            a.layers[f'l{k}'] = a.X
        a.uns['tma_cores'] = pd.DataFrame({'x': np.arange(120000, dtype=float)})   # 1.9 MB of metadata
        paths.append(str(tmp_path / f'{i}.h5ad'))
        a.write_h5ad(paths[-1])
    del a, obs
    peaks = []
    for count in (2, 2, 6):                                   # the first run warms the imports
        tracemalloc.start()
        few._merge_h5ad_parts(str(tmp_path / f'out{count}.h5ad'), paths[:count],
                              [f'r{i}' for i in range(count)], ['cell_id', 'area'], {})
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    one_matrix = n * c * 4
    # only one obs column of all cells is held; never a matrix
    assert peaks[2] - peaks[1] < 4 * n * 8 * 4 < one_matrix, peaks
    assert peaks[2] < one_matrix * 2, peaks


def test_unicode_and_quoted_names(mixed_output):
    import csv
    _, res, a, _, _ = mixed_output
    rows = list(csv.DictReader(open(res['csv'], newline='', encoding='utf-8')))
    assert {r['roi_name'] for r in rows} == set(MIXED[1:]) == set(a.obs['roi_name'].unique())



@needs_spatialdata
def test_spatialdata_multiple_roi_shapes_and_nuclei(tmp_path):
    import os, subprocess
    from block01.workers.feature_extract_worker import run_extraction
    project = _mixed(tmp_path)
    python = os.environ['BLOCK01_SPATIALDATA_PYTHON']
    result = run_extraction(project['run_dir'], '', all_rois=True, spatialdata=True,
                            spatialdata_python=python)
    code = """import spatialdata as sd, sys
s=sd.read_zarr(sys.argv[1])
assert 'regions_TMA' in s.shapes and len(s.shapes['regions_TMA']) > 0
assert 'regions_Cores' in s.shapes and len(s.shapes['regions_Cores']) > 0
assert 'regions_Empty' not in s.shapes
assert 'nucleus_labels_TMA' in s.labels
assert s.tables['table_Empty'].n_obs == 0
"""
    p = subprocess.run([python, '-I', '-c', code, result['spatialdata']], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr


def test_a_failed_repeat_into_a_typed_folder_keeps_the_earlier_files(tmp_path, monkeypatch):
    import os
    from block01.workers import feature_extract_worker as few
    p = _mixed(tmp_path)
    (Path(p['run_dir']) / '.done').unlink()                 # not in a project's chain: the typed folder
    out = tmp_path / 'typed'
    few.run_extraction(p['run_dir'], str(out), all_rois=True, write_csv=True)
    before = {f.name: f.read_bytes() for f in out.iterdir()}
    replace = os.replace
    def locked(src, dst):
        if str(src).endswith('.csv'):                       # open in another program on Windows
            raise PermissionError('the file is open')
        return replace(src, dst)
    with monkeypatch.context() as m:
        m.setattr(few.os, 'replace', locked)
        with pytest.raises(ValueError, match='No results were published'):
            few.run_extraction(p['run_dir'], str(out), all_rois=True, write_csv=True, statistics=['max'])
    assert {f.name: f.read_bytes() for f in out.iterdir()} == before
    few.run_extraction(p['run_dir'], str(out), all_rois=True, write_csv=True, statistics=['max'])
    assert sorted(f.name for f in out.iterdir()) == sorted(before)


def test_stop_while_publishing_and_a_full_disk_at_the_start(tmp_path, monkeypatch):
    from block01.core import quant_engine as qe
    from block01.workers import feature_extract_worker as few
    p = _mixed(tmp_path)
    runs = Path(p['run_dir']).parent
    before = sorted(str(f) for f in runs.rglob('*'))
    stop = [False]
    write = few.run_store.write_inputs
    with monkeypatch.context() as m:
        m.setattr(few.run_store, 'write_inputs', lambda *a: (stop.__setitem__(0, True), write(*a))[1])
        with pytest.raises(qe.QuantStopped):
            few.run_extraction(p['run_dir'], '', all_rois=True, should_stop=lambda: stop[0])
    assert sorted(str(f) for f in runs.rglob('*')) == before
    def full(*_a, **_k):
        raise OSError('No space left on device')
    monkeypatch.setattr(few.run_store, 'new_run', full)
    with pytest.raises(ValueError, match=r'^No space left on device\. No results were published\.$'):
        few.run_extraction(p['run_dir'], '', all_rois=True)
    assert sorted(str(f) for f in runs.rglob('*')) == before


def _lineage_fixture(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from block01.core import provenance as p
    project = str(tmp_path)
    monkeypatch.setattr(p, 'find_workspace', lambda path: (project, project))
    monkeypatch.setattr(p, 'ensure_raw_slide', lambda *args: 'slide')
    monkeypatch.setattr(p, 'workspace_regions', lambda *args: {
        'R1': {'region_id': 'reg_' + '1' * 16, 'bbox_fullres': [0, 1, 0, 1]},
        'R2': {'region_id': 'reg_' + '2' * 16, 'bbox_fullres': [1, 2, 1, 2]}})
    monkeypatch.setattr(p, 'lookup', lambda project, kind, loc, token: {'segmentation_run': 'seg', 'regions_layout': 'layout'}.get(kind))
    monkeypatch.setattr(p, 'corrected_artifact', lambda project, path, array, token: path if path != 'missing' else None)
    captured = []
    monkeypatch.setattr(p, 'safe_register', lambda *args, **kwargs: captured.append((args, kwargs)))
    def job(name, bbox, paths):
        channels = [SimpleNamespace(kind='corrected', path=path, array='a', identity={}, name=path) for path in paths]
        return SimpleNamespace(slide='slide', bbox=bbox, roi_name=name, channels=channels, run_dir=project, run_id='run')
    jobs = [('reg_' + 'a' * 16, job('R1', [0, 1, 0, 1], ['shared', 'missing'])),
            ('R2', job('R2', [1, 2, 1, 2], ['shared', 'other', 'missing']))]
    prov = {'rois': [{'regions': {'save_content_sha256': 'x', 'identity': 'first'}},
                     {'regions': {'save_content_sha256': 'x', 'identity': 'second'}}]}
    return p, jobs, prov, captured


def test_step4_lineage_names_every_roi_once(monkeypatch, tmp_path):
    p, jobs, prov, captured = _lineage_fixture(monkeypatch, tmp_path)
    p.register_step4(str(tmp_path / 'out.h5ad'), jobs[0][1], prov, jobs=jobs)
    assert len(captured) == 1
    entry = captured[0][1]
    assert entry['operates_on'] == ['reg_' + 'a' * 16, 'reg_' + '2' * 16]
    assert entry['depends_on'] == ['slide', 'seg', 'shared', 'layout', 'other']
    assert [x['roi_name'] for x in entry['unresolved_inputs']] == ['R1', 'R2']
    assert entry['parameters']['roi_names'] == ['R1', 'R2']
    assert [r['identity'] for r in entry['parameters']['regions']] == ['first', 'second']


def test_step4_lineage_lists_skipped(monkeypatch, tmp_path):
    p, jobs, prov, captured = _lineage_fixture(monkeypatch, tmp_path)
    skipped = [{'roi_name': 'R3', 'region_id': 'reg_' + '3' * 16, 'reason': 'empty'}]
    p.register_step4(str(tmp_path / 'out.h5ad'), jobs[0][1], prov, jobs=jobs, skipped=skipped)
    assert captured[0][1]['parameters']['skipped_rois'] == skipped


def test_an_roi_named_like_an_id_keeps_its_recorded_region(monkeypatch, tmp_path):
    p, jobs, prov, captured = _lineage_fixture(monkeypatch, tmp_path)
    name = 'reg_' + 'c' * 16                                 # an old run: names, no region ids
    regions = {name: {'region_id': 'reg_' + '1' * 16, 'bbox_fullres': [0, 1, 0, 1]}}
    monkeypatch.setattr(p, 'workspace_regions', lambda *args: regions)
    jobs[0][1].roi_name = name
    p.register_step4(str(tmp_path / 'out.h5ad'), jobs[0][1], prov, jobs=[(name, jobs[0][1]), jobs[1]])
    assert captured[0][1]['operates_on'] == ['reg_' + '1' * 16]


def test_one_roi_lineage_is_unchanged(monkeypatch, tmp_path):
    import subprocess
    import types
    p, jobs, prov, captured = _lineage_fixture(monkeypatch, tmp_path)
    source = subprocess.check_output(['git', 'show', 'db48a11:core/provenance.py'], text=True)
    old = types.ModuleType('block01.core._old_provenance')
    old.__package__ = 'block01.core'
    exec(compile(source, '<db48a11 provenance>', 'exec'), old.__dict__)
    for name in ('find_workspace', 'ensure_raw_slide', 'workspace_regions', 'lookup', 'corrected_artifact', 'safe_register'):
        setattr(old, name, getattr(p, name))
    path = str(tmp_path / 'out.h5ad')
    old.register_step4(path, jobs[0][1], prov)
    p.register_step4(path, jobs[0][1], prov, jobs=jobs[:1], skipped=[])
    assert len(captured) == 2 and captured[0] == captured[1]


@needs_spatialdata
def test_spatialdata_of_a_mixed_run(tmp_path):
    import os, subprocess
    from block01.workers.feature_extract_worker import run_extraction
    p = _mixed(tmp_path)
    python = os.environ['BLOCK01_SPATIALDATA_PYTHON']
    res = run_extraction(p['run_dir'], '', all_rois=True, spatialdata=True, spatialdata_python=python, **OPTIONS)
    code = """import spatialdata as sd, anndata as ad, sys, numpy as np
s=sd.read_zarr(sys.argv[1]); a=ad.read_h5ad(sys.argv[2])
names={'Empty':'Empty','TMA':'TMA','Cores':'Cores','Plain, "a"':'Plain___a_','Ünregioned':'Ünregioned'}
assert set(s.tables)=={'table_'+v for v in names.values()}, set(s.tables)
assert set(s.labels)=={k+v for v in names.values() for k in ('cell_labels_','nucleus_labels_')}
assert set(s.shapes)=={'regions_TMA','regions_Cores','regions_Plain___a_'}, set(s.shapes)
for name, suffix in names.items():
    t=s.tables['table_'+suffix]; sub=a[a.obs.roi_name == name]
    assert t.obs_names.tolist()==sub.obs_names.tolist()
    assert np.array_equal(t.X, sub.X, equal_nan=True)
    assert np.allclose(t.obsm['spatial'], sub.obs[['centroid_x','centroid_y']].to_numpy(float))
"""
    assert not list(Path(res['h5ad']).parent.glob('.*'))
    done = subprocess.run([python, '-I', '-c', code, res['spatialdata'], res['h5ad']], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[-1500:]
    from block01.utils import run_store
    assert run_store.is_done(str(Path(res['h5ad']).parent.parent))
