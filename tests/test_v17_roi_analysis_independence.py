"""Synthetic checks for the formal ROI set and frozen pre-segmentation source."""
import copy
import json
from types import SimpleNamespace

import pytest

from block01.core import preseg_run
from block01.core.project_identity import region_id_of_roi
from block01.ui import main_window as mw
from block01.utils import run_store
from test_step1_preseg_run_ui import _quiet, _window, app  # noqa: F401
import test_preseg_contract as contract


def _rois():
    return [dict(name=name, bbox_fullres=[i * 20, i * 20 + 10, 0, 10], polygon_fullres=None)
            for i, name in enumerate('ABC')]


def test_generate_visibility_and_focus_keep_metadata_and_worker(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch)
    _quiet(monkeypatch)
    workers = []
    monkeypatch.setattr(mw, 'FullFusionWorker', lambda **kw: workers.append(kw))
    monkeypatch.setattr(type(w), '_start_fusion_worker', lambda *a, **k: None)
    w._fusion_settings_dirty = lambda: False
    try:
        w._rois, w._roi_slide_id = _rois(), 'slide'
        reference = None
        for hidden in ((), (0,), (0, 1), (0, 1, 2), ()):
            w._disabled_region_ids = {region_id_of_roi('slide', w._rois[i]) for i in hidden}
            w._active_roi = None if len(hidden) == 3 else w._rois[2]
            w._save()
            assert workers[-1]['rois'] == w._rois
            meta = copy.deepcopy(w._pending_dapi_input_meta)
            if reference is None:
                reference = meta
            assert meta == reference
            assert meta['roi_bbox'] == w._rois[0]['bbox_fullres']
    finally:
        w.close()


def test_product_components_and_complete_reuse(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch)
    try:
        w._rois, w._roi_slide_id = _rois(), 'slide'
        manifest = tmp_path / 'manifest.json'
        manifest.write_text(json.dumps({'corrected_decisions': {'CD3': 'tophat'}}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        tokens = {r['name']: r['name'] + '1' for r in w._rois}
        def product(path, ch, name):
            return SimpleNamespace(shape=(10, 10), dtype='uint16',
                                   attrs={'source_identity': tokens[name]}) if ch == 'CD3' else None
        monkeypatch.setattr(mw, 'open_corrected_channel_array', product)
        cfg = {'groups': {'T': {'channels': {'CD3': 1}, 'group_weight': 1}}}
        w._test_snapshot['value']['fusion_config'] = cfg
        components = w._fusion_component_identity(cfg)
        w._test_snapshot['value']['bound_to'] = {'components': components}
        meta = w._expected_dapi_input_meta(cfg)
        key = w._rm_fuse_reuse_key(meta)
        for active in (w._rois[1], None, w._rois[0]):
            w._active_roi = active
            w._disabled_region_ids = {region_id_of_roi('slide', w._rois[0])}
            assert w._rm_fuse_reuse_key(w._expected_dapi_input_meta(cfg)) == key
            assert not w._changed_fusion_components(w._committed_fusion_settings())
        run = tmp_path / 'fuse'
        run.mkdir()
        for name in ('A', 'B', 'C'):
            (run / name).mkdir()
        run_store.write_params(str(run), {'regions': [{'roi_name': x, 'zarr_name': x} for x in 'AB']})
        assert not w._rm_reuse_fuse_run(str(run))
        tokens['B'] = 'B2'
        assert w._changed_fusion_components(w._committed_fusion_settings()) == ['CD3']
        assert w._rm_fuse_reuse_key(meta) != key
        w._rois[1]['bbox_fullres'][1] += 1
        assert w._rm_fuse_reuse_key(w._expected_dapi_input_meta(cfg)) != key
    finally:
        w.close()


def test_use_tracks_frozen_roi_and_product(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch)
    _quiet(monkeypatch)
    try:
        w._rois, w._roi_slide_id = _rois(), 'slide'
        w._rois[0]['polygon_fullres'] = [[0, 0], [10, 0], [10, 10], [0, 10]]
        w._active_roi = w._rois[0]
        manifest = tmp_path / 'roi_manifest.json'
        manifest.write_text(json.dumps({'analysis_region_type': 'roi',
                                        'corrected_decisions': {'CD3': 'tophat'}}))
        w._settings_binding = lambda: {'manifest_path': str(manifest)}
        tokens = {'A': 'a1', 'B': 'b1', 'C': 'c1'}
        monkeypatch.setattr(mw, 'open_corrected_channel_array',
                            lambda path, ch, name: SimpleNamespace(
                                shape=(10, 10), dtype='uint16',
                                attrs={'source_identity': tokens[name]}))
        key, source, _ = w._preseg_source()
        run, rdir = contract._run_on_disk(w._preseg_runs_root(), 'cellpose_nuclei_dapi',
                                         contract.COMBOS['cellpose_nuclei_dapi'])
        run['source'] = source
        run['roi'] = source['pixel_identity']['roi']
        w._preseg_run, w._preseg_records = run, preseg_run.load_records(rdir)
        w._start_results_for_run(run['combos'])
        assert w._on_preseg_use(run['combos'][0]['combo_id'])
        # A geometry-only commit after a patch edit returns tuple vertices.
        w._rois[0]['polygon_fullres'] = [tuple(p) for p in w._rois[0]['polygon_fullres']]
        provider = SimpleNamespace(num_levels=1, level_downsample=lambda level: 1)
        monkeypatch.setattr(w, '_montage_provider', lambda: provider)
        assert w._montage_supply() is not None
        assert w._preseg_selection_valid()[0]
        w._rois[0]['polygon_fullres'][1] = (9, 0)
        assert not w._preseg_selection_valid()[0]
        assert w._montage_supply() is None
        w._rois[0]['polygon_fullres'][1] = (10, 0)
        w._active_roi = w._rois[1]
        w._disabled_region_ids.add(region_id_of_roi('slide', w._rois[0]))
        w._refresh_preseg_results()
        assert w._preseg_selected is not None
        assert w._preseg_selection_valid()[0]
        assert w._preseg_current_for_run(run)[0] == key
        run['patches'] = []
        preseg_run.write_run(w._preseg_runs_root(), run)
        run_store.publish(rdir)
        w._preseg_selected = None
        assert w._rm_restore_preseg({'run_dir': rdir, 'used_combo': run['combos'][0]['combo_id']})
        assert w._preseg_selection_valid()[0]
        monkeypatch.setattr(mw, 'save_segmentation_params', lambda *args: ('params.json', None))
        monkeypatch.setattr(mw, 'FullFusionWorker', lambda **kwargs: kwargs)
        monkeypatch.setattr(type(w), '_start_fusion_worker', lambda *args, **kwargs: None)
        w._fusion_settings_dirty = lambda: False
        w._preseg_segmentation_config = lambda: {'method': 'cellpose_nuclei_dapi'}
        w._save()
        assert w._preseg_selected is not None
        tokens['A'] = 'a2'
        assert not w._preseg_selection_valid()[0]
        tokens['A'] = 'a1'
        w._rois[0]['bbox_fullres'][1] += 1
        assert not w._preseg_selection_valid()[0]
    finally:
        w.close()


def test_step2_passes_all_saved_rois_for_each_visibility(app, tmp_path, monkeypatch):
    from block01.ui import step2_page
    page = step2_page.Step2Page()
    rois = _rois()
    page.set_rois(rois)
    import zarr
    (tmp_path / 'project_manifest.json').write_text('{}')
    workspace = tmp_path / 'rois' / 'workspace'
    workspace.mkdir(parents=True)
    correct = run_store.new_run(str(workspace), 'correct')
    run_store.write_inputs(correct, None, slide_id='slide')
    run_store.publish(correct)
    fuse = run_store.new_run(str(workspace), 'fuse')
    identity = {'artifact_kind': 'step1_dapi_input_zarr',
                'fusion_formula_version': 'v', 'config_hash': 'hash'}
    products = []
    geometry = []
    for r in rois:
        name = r['name']
        path = f'{fuse}/{name}.zarr'
        arr = zarr.open(path, mode='w', shape=(10, 10, 2), dtype='uint16')
        arr.attrs.update(dict(identity, roi_name=name, bbox_fullres=r['bbox_fullres'], complete=True))
        products.append({'roi_name': name, 'zarr_name': f'{name}.zarr'})
        geometry.append(dict(roi_name=name, bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']))
    run_store.write_params(fuse, {'kind': 'fuse', 'identity': identity,
                                  'geometry': {'regions': geometry}, 'regions': products})
    run_store.write_inputs(fuse, correct)
    run_store.publish(fuse)
    page._zarr_path = f'{fuse}/A.zarr'
    page.set_region_inputs({p['roi_name']: f"{fuse}/{p['zarr_name']}" for p in products})
    page.get_seg_config = lambda: {'method': 'cellpose_wholecell_fusion'}
    page._stardist_grid_ok_for_run = lambda: True
    page._is_stardist = lambda: False
    page._auto_tile_strategy.setChecked(False)
    captured = []
    class Stop(Exception):
        pass
    def worker(**kwargs):
        captured.append(kwargs['rois'])
        raise Stop()
    monkeypatch.setattr(step2_page, 'SegmentMergeWorker', worker)
    try:
        for hidden in ((0,), (0, 1), (0, 1, 2)):
            page.enabled_rois = lambda source: [r for i, r in enumerate(source) if i not in hidden]
            with pytest.raises(Stop):
                page._run()
            assert captured[-1] == rois
    finally:
        page.deleteLater()


def test_regional_arrays_match_when_rois_are_hidden(app, tmp_path, monkeypatch):
    import numpy as np
    import zarr
    from test_v16_pa_fusion_parity import _run
    w = _window(app, tmp_path, monkeypatch)
    _quiet(monkeypatch)
    workers = []
    monkeypatch.setattr(mw, 'FullFusionWorker', lambda **kw: workers.append(kw))
    monkeypatch.setattr(type(w), '_start_fusion_worker', lambda *a, **k: None)
    w._fusion_settings_dirty = lambda: False
    try:
        w._rois, w._roi_slide_id = _rois(), 'slide'
        reference = None
        for index, hidden in enumerate(((), (0,), (0, 1), (0, 1, 2))):
            w._active_roi = None if len(hidden) == 3 else w._rois[2]
            w._disabled_region_ids = {region_id_of_roi('slide', w._rois[i]) for i in hidden}
            w._save()
            saved = workers[-1]['rois']
            directory = 'result' + str(index)
            _run(tmp_path, directory, 16, 1, saved)
            arrays = [np.array(zarr.open(str(tmp_path / directory / ('fused_' + r['name'] + '.zarr')), mode='r')[:]) for r in saved]
            if reference is None:
                reference = arrays
            assert len(arrays) == len(reference) == 3
            assert all(np.array_equal(a, b) for a, b in zip(arrays, reference))
    finally:
        w.close()


def test_step4_lists_and_resolves_completed_regions(app, tmp_path):
    from test_quant_sources import build_project
    from block01.ui.step4_page import Step4Page
    regions = [('A', [0, 40, 0, 50]), ('B', [50, 90, 60, 110]),
               ('C', [100, 140, 120, 170])]
    project = build_project(tmp_path, rois=regions)
    page = Step4Page()
    try:
        page.set_run(project['run_dir'], open_slide=project['slide'])
        assert [page._roi_combo.itemText(i) for i in range(page._roi_combo.count())] == ['All ROIs (3)', 'A', 'B', 'C']
        for i, (name, _) in enumerate(regions, 1):
            page._roi_combo.setCurrentIndex(i)
            assert page._job.roi_name == name
    finally:
        page.deleteLater()


def test_montage_reads_frozen_roi_after_focus_moves(app, tmp_path, monkeypatch):
    import numpy as np
    from block01.ui.step1_viewer_host import Step1TileProvider
    from block01.viewer.step1_source import Step1SourceTable
    w = _window(app, tmp_path, monkeypatch)
    class Raw:
        num_levels = 1
        def level_downsample(self, level):
            return 1
        def level_shape(self, level):
            return (128, 128)
        def read_region(self, channel, level, y0, y1, x0, x1):
            return np.ones((y1-y0, x1-x0), dtype=np.float32), (y0, x0)
    try:
        w._rois = _rois()
        w._active_roi = w._rois[1]
        w._corrected_decisions = {}
        w._corrected_zarr_path = ''
        w._preseg_run = {'roi': {'bbox_fullres': w._rois[0]['bbox_fullres']}}
        display = Step1TileProvider(Raw(), Step1SourceTable(roi_name='B', roi_bbox=w._rois[1]['bbox_fullres']))
        w._montage_provider = lambda: display
        w._preseg_current_for_run = lambda run: ('key', 'hash', None, None)
        w._start_montage_gpu = lambda: None
        supply = w._montage_supply()
        assert supply.provider.source_table._roi_name == 'A'
        pixels, _ = supply.provider.read_region('DAPI', 0, 0, 30, 0, 10)
        assert np.isfinite(pixels[:10]).all()
        assert np.isnan(pixels[10:]).all()
    finally:
        w._close_montage_supply()
        w.close()
