"""Synthetic overlapping ROI products exercise the public readers."""
import numpy as np
import pytest
import tifffile
import zarr

from block01.core.quant_sources import QuantSourceError
from block01.sources.corrected_zarr import CorrectedZarrSource
from block01.ui.step0.search_ctrl import read_corrected_zarr_state
from block01.ui.step1_presegmentation.run_job import open_loader
from block01.utils.calibration_source import open_corrected_channel_array
from block01.viewer.step1_source import Step1SourceTable, SOURCE_MISSING, read_tile


@pytest.fixture
def product(tmp_path):
    path = str(tmp_path / 'corrected.zarr')
    root = zarr.open_group(path, mode='w')
    root.attrs['mode'] = 'roi_only'
    for name, roi, box, value in [('A_one', 'A one', [0, 8, 0, 8], 11),
                                  ('B', 'B', [2, 10, 2, 10], 22)]:
        g = root.create_group(name)
        g.attrs.update({'roi_name': roi, 'bbox_fullres': box,
                        'polygon_fullres': [[box[2], box[0]], [box[3], box[0]], [box[3], box[1]]]})
        arr = g.create_dataset('C', data=np.full((8, 8), value, np.float32))
        arr.attrs.update({'roi_bbox_fullres': box, 'correction_method': 'tophat',
                          'correction_param_value': 1, 'bg_compute_path': 'cpu'})
    slide = str(tmp_path / 'slide.ome.tif')
    tifffile.imwrite(slide, np.zeros((12, 12), np.uint16), ome=True,
                     metadata={'axes': 'YX', 'Channel': {'Name': ['C']}})
    return path, slide


def test_readers_agree_on_overlapping_roi(product):
    path, slide = product
    table = Step1SourceTable({'C': 'tophat'}, path, 'B', roi_bbox=(2, 10, 2, 10))
    pixels, valid = read_tile(table, 'C', (3, 6, 3, 6), 1, lambda *_: pytest.fail('raw'))
    formal = CorrectedZarrSource(path, 'B', slide_shape=(12, 12))
    expected, _ = formal.read_region('C', 0, 3, 6, 3, 6)
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'},
                          'roi_name': 'B', 'roi_bbox': [2, 10, 2, 10]})
    np.testing.assert_array_equal(pixels, expected)
    np.testing.assert_array_equal(loader.read_region('C', 3, 6, 3, 6, normalize=False), expected)
    assert valid.all() and np.all(expected == 22)
    assert np.all(open_corrected_channel_array(path, 'C', 'A one')[:] == 11)
    assert open_corrected_channel_array(path, 'C', None) is not None


def test_missing_ambiguous_and_geometry_are_refused(product):
    path, slide = product
    assert open_corrected_channel_array(path, 'C', 'absent') is None
    assert Step1SourceTable({'C': 'tophat'}, path, 'absent', roi_bbox=(2, 10, 2, 10)).source_of('C') == SOURCE_MISSING
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'},
                          'roi_name': 'absent', 'roi_bbox': [2, 10, 2, 10]})
    with pytest.raises(QuantSourceError):
        loader.read_region('C', 3, 6, 3, 6, normalize=False)
    loader.set_corrected_roi('B', [1, 9, 1, 9])
    with pytest.raises(QuantSourceError):
        loader.read_region('C', 3, 6, 3, 6, normalize=False)
    root = zarr.open_group(path, mode='a')
    root['A_one'].attrs['roi_name'] = 'B'
    assert open_corrected_channel_array(path, 'C', 'B') is None
    with pytest.raises(QuantSourceError):
        loader.set_corrected_roi('B', [2, 10, 2, 10])
        loader.read_region('C', 3, 6, 3, 6, normalize=False)


def test_polygon_is_part_of_incremental_geometry(product):
    path, _ = product
    _, geometry = read_corrected_zarr_state(path, include_polygons=True)
    root = zarr.open_group(path, mode='a')
    root['B'].attrs['polygon_fullres'] = [[2, 2], [9, 2], [9, 10]]
    _, changed = read_corrected_zarr_state(path, include_polygons=True)
    assert geometry != changed
    assert read_corrected_zarr_state(path)[1] == [(0, 8, 0, 8), (2, 10, 2, 10)]


@pytest.mark.parametrize('where', ['group', 'array', 'shape'])
def test_conflicting_ownership_or_shape_is_refused(product, where):
    path, slide = product
    root = zarr.open_group(path, mode='a')
    group = root['B']
    if where == 'group':
        group.attrs['roi_name'] = 'another ROI'
    elif where == 'array':
        group['C'].attrs['roi_name'] = 'another ROI'
    else:
        del group['C']
        group.create_dataset('C', data=np.ones((7, 8), np.float32))
    assert open_corrected_channel_array(path, 'C', 'B') is None
    table = Step1SourceTable({'C': 'tophat'}, path, 'B', roi_bbox=(2, 10, 2, 10))
    assert table.source_of('C') == SOURCE_MISSING
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'},
                          'roi_name': 'B', 'roi_bbox': [2, 10, 2, 10]})
    with pytest.raises(QuantSourceError):
        loader.read_region('C', 3, 6, 3, 6, normalize=False)


def test_incremental_geometry_keeps_group_ownership(product):
    path, _ = product
    root = zarr.open_group(path, mode='a')
    root['B'].attrs['bbox_fullres'] = [0, 8, 0, 8]
    before = read_corrected_zarr_state(path, include_polygons=True)[1]
    a = root['A_one'].attrs['polygon_fullres']
    b = root['B'].attrs['polygon_fullres']
    root['A_one'].attrs['polygon_fullres'] = b
    root['B'].attrs['polygon_fullres'] = a
    assert read_corrected_zarr_state(path, include_polygons=True)[1] != before


def test_invalid_bbox_is_rejected_at_binding(product):
    path, slide = product
    with pytest.raises((ValueError, QuantSourceError)):
        open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                     'corrected_decisions': {'C': 'tophat'},
                     'roi_name': 'B', 'roi_bbox': [2, 10, 2]})


@pytest.mark.parametrize('name', ['A one', 'B'])
def test_normalized_name_readers_agree_after_reopen(product, name):
    from block01.core.preseg_input import fused_window
    path, slide = product
    box = (0, 8, 0, 8) if name == 'A one' else (2, 10, 2, 10)
    win = (3, 6, 3, 6)
    table = Step1SourceTable({'C': 'tophat'}, path, name, roi_bbox=box)
    pixels, valid = read_tile(table, 'C', win, 1, lambda *_: pytest.fail('raw'))
    expected, _ = CorrectedZarrSource(path, name, slide_shape=(12, 12)).read_region('C', 0, *win)
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'}, 'roi_name': name, 'roi_bbox': box})
    np.testing.assert_array_equal(pixels, expected)
    np.testing.assert_array_equal(loader.read_region('C', *win, normalize=False), expected)
    class FormalLoader:
        ch_map = {'C': 0}
        def read_region(self, channel, y0, y1, x0, x1, **_kwargs):
            return formal.read_region(channel, 0, y0, y1, x0, x1)[0]
    formal = CorrectedZarrSource(path, name, slide_shape=(12, 12))
    fusion = {'fusion_config': {'groups': {}, 'nucleus': {'channel': 'C', 'weight': 1}},
              'display_mapping': {'C': {'min': 0, 'max': 255, 'gamma': 1}}}
    np.testing.assert_array_equal(fused_window(loader, win, fusion),
                                  fused_window(FormalLoader(), win, fusion))
    assert valid.all()


def test_full_wsi_and_legacy_missing_array_attrs(product):
    path, slide = product
    root = zarr.open_group(path, mode='a')
    del root['A_one']
    del root['B']
    group = root.create_group('Full_WSI')
    group.attrs.update({'roi_name': 'Full WSI', 'bbox_fullres': [0, 12, 0, 12]})
    group.create_dataset('C', data=np.full((12, 12), 42, np.float32))
    box = (0, 12, 0, 12)
    assert open_corrected_channel_array(path, 'C', 'Full WSI') is not None
    table = Step1SourceTable({'C': 'tophat'}, path, 'Full WSI', roi_bbox=box)
    got, valid = read_tile(table, 'C', (0, 4, 0, 4), 1, lambda *_: pytest.fail('raw'))
    expected, _ = CorrectedZarrSource(path, 'Full WSI', slide_shape=(12, 12)).read_region('C', 0, 0, 4, 0, 4)
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'}, 'roi_name': 'Full WSI', 'roi_bbox': box})
    np.testing.assert_array_equal(got, expected)
    np.testing.assert_array_equal(loader.read_region('C', 0, 4, 0, 4, normalize=False), expected)
    assert valid.all()


def test_legacy_root_arrays_without_mode(product):
    path, slide = product
    root = zarr.open_group(path, mode='w')
    root.create_dataset('C', data=np.full((12, 12), 13, np.float32))
    box = (0, 12, 0, 12)
    assert open_corrected_channel_array(path, 'C', 'Full WSI') is not None
    source = CorrectedZarrSource(path, 'Full WSI', slide_shape=(12, 12))
    expected, _ = source.read_region('C', 0, 0, 4, 0, 4)
    table = Step1SourceTable({'C': 'tophat'}, path, 'Full WSI', roi_bbox=box)
    got, _ = read_tile(table, 'C', (0, 4, 0, 4), 1, lambda *_: pytest.fail('raw'))
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'}, 'roi_name': 'Full WSI', 'roi_bbox': box})
    np.testing.assert_array_equal(got, expected)
    np.testing.assert_array_equal(loader.read_region('C', 0, 4, 0, 4, normalize=False), expected)


@pytest.mark.parametrize('problem', ['missing', 'ambiguous', 'missing_channel'])
def test_failure_never_reads_raw_or_another_group(product, problem):
    path, slide = product
    root = zarr.open_group(path, mode='a')
    if problem == 'missing':
        del root['B']
    elif problem == 'ambiguous':
        root['A_one'].attrs['roi_name'] = 'B'
    else:
        del root['B']['C']
    table = Step1SourceTable({'C': 'tophat'}, path, 'B', roi_bbox=(2, 10, 2, 10))
    assert table.source_of('C') == SOURCE_MISSING
    read_tile(table, 'C', (3, 6, 3, 6), 1, lambda *_: pytest.fail('raw'))
    loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                          'corrected_decisions': {'C': 'tophat'}, 'roi_name': 'B', 'roi_bbox': [2, 10, 2, 10],
                          'correction_config': {'channel_decisions': {'C': 'tophat'}}})
    with pytest.raises(QuantSourceError):
        loader.read_region('C', 3, 6, 3, 6, normalize=False)


def test_window_outside_bbox_and_missing_lowres(product, tmp_path):
    path, slide = product
    spec = {'ome_path': slide, 'corrected_zarr_path': path,
            'corrected_decisions': {'C': 'tophat'}, 'roi_name': 'B', 'roi_bbox': [2, 10, 2, 10]}
    loader = open_loader(spec)
    with pytest.raises(QuantSourceError):
        loader.read_region('C', 1, 4, 3, 6, normalize=False)
    spec['corrected_zarr_path'] = str(tmp_path / 'absent.zarr')
    loader = open_loader(spec)
    with pytest.raises(ValueError):
        loader.read_region_lowres('C', 2, 10, 2, 10, downsample=2, normalize=False)


def test_missing_product_does_not_apply_configured_correction(product, tmp_path):
    _, slide = product
    spec = {'ome_path': slide, 'corrected_zarr_path': str(tmp_path / 'absent'),
            'corrected_decisions': {}, 'roi_name': 'B', 'roi_bbox': [2, 10, 2, 10],
            'correction_config': {'channel_decisions': {'C': 'tophat'}}}
    loader = open_loader(spec)
    with pytest.raises(ValueError):
        loader.read_region('C', 2, 5, 2, 5, normalize=False)


def test_collision_names_read_their_own_pixels(product):
    path, slide = product
    root = zarr.open_group(path, mode='w')
    root.attrs['mode'] = 'roi_only'
    for folder, name, value in [('A_B', 'A+B', 11), ('A_B_2', 'A=B', 22)]:
        g = root.create_group(folder)
        g.attrs.update({'roi_name': name, 'bbox_fullres': [0, 8, 0, 8]})
        arr = g.create_dataset('C', data=np.full((8, 8), value, np.float32))
        arr.attrs.update({'roi_name': name, 'roi_bbox_fullres': [0, 8, 0, 8]})
    for name, value in [('A+B', 11), ('A=B', 22)]:
        box = (0, 8, 0, 8)
        expected, _ = CorrectedZarrSource(path, name, slide_shape=(12, 12)).read_region('C', 0, 0, 4, 0, 4)
        table = Step1SourceTable({'C': 'tophat'}, path, name, roi_bbox=box)
        got, _ = read_tile(table, 'C', (0, 4, 0, 4), 1, lambda *_: pytest.fail('raw'))
        loader = open_loader({'ome_path': slide, 'corrected_zarr_path': path,
                              'corrected_decisions': {'C': 'tophat'}, 'roi_name': name, 'roi_bbox': box})
        np.testing.assert_array_equal(got, expected)
        np.testing.assert_array_equal(loader.read_region('C', 0, 4, 0, 4, normalize=False), expected)
        assert np.all(expected == value)


def test_sidecar_uses_validated_group(product):
    from block01.viewer.step1_source import coarse_plane_identity, coarse_block_range
    import os
    path, _ = product
    root = zarr.open_group(path, mode='a')
    side = zarr.open_group(os.path.join(os.path.dirname(path), 'corrected_coarse.zarr'), mode='w')
    for group_name, value in [('A_one', 11), ('B', 22)]:
        array = root[group_name]['C']
        array.attrs['source_identity'] = group_name
        bbox = root[group_name].attrs['bbox_fullres']
        origin, shape = coarse_block_range(bbox, 2)
        plane = side.create_group(group_name).create_dataset('C', data=np.full(shape, value, np.float32))
        attrs = coarse_plane_identity(dict(array.attrs), 2)
        attrs.update({'complete': True, 'block_origin': list(origin)})
        plane.attrs.update(attrs)
    table = Step1SourceTable({'C': 'tophat'}, path, 'B', roi_bbox=(2, 10, 2, 10))
    plane = table.coarse_plane('C', 2)
    assert plane is not None and np.all(plane.array[:] == 22)


def test_calibration_missing_roi_refuses_but_unspecified_can_fallback(product, tmp_path):
    from block01.utils.calibration_source import (resolve_channel_calibration, SourceAwareIdentityError,
                                                   REQUESTED_SOURCE_CORRECTED_ZARR)
    _, slide = product
    calls = []
    def raw(ch):
        calls.append(ch)
        return np.ones((4, 4), np.uint16)
    args = dict(read_raw=raw, raw_path=slide, corrected_zarr_path=str(tmp_path / 'missing'))
    with pytest.raises(SourceAwareIdentityError):
        resolve_channel_calibration('C', REQUESTED_SOURCE_CORRECTED_ZARR, roi_name='B', **args)
    assert not calls
    resolve_channel_calibration('C', REQUESTED_SOURCE_CORRECTED_ZARR, roi_name=None, **args)
    assert calls == ['C']


@pytest.mark.parametrize('problem', ['missing', 'ambiguous'])
def test_preseg_job_settles_missing_input(product, tmp_path, problem):
    from block01.core import preseg_run
    from block01.ui.step1_presegmentation.run_job import PresegRunJob
    path, slide = product
    root = zarr.open_group(path, mode='a')
    if problem == 'missing':
        del root['B']
    else:
        root['A_one'].attrs['roi_name'] = 'B'
    task = {'task_id': 'task', 'method': 'stardist_nuclei_dapi', 'params': {},
            'patch_bbox': [3, 6, 3, 6], 'patch_id': 1, 'patch_label': 'P1', 'combo_id': 'c'}
    run = {'run_id': 'r1', 'tasks': [task], 'bounds': [2, 10, 2, 10], 'roi': {},
           'fusion': {'fusion_config': {'groups': {}, 'nucleus': {'channel': 'C', 'weight': 1}},
                      'display_mapping': {'C': {'min': 0, 'max': 255, 'gamma': 1}}}}
    spec = {'ome_path': slide, 'corrected_zarr_path': path, 'corrected_decisions': {'C': 'tophat'},
            'roi_name': 'B', 'roi_bbox': [2, 10, 2, 10]}
    job = PresegRunJob(str(tmp_path / 'runs'), run, lambda: open_loader(spec))
    job.start()
    assert job.wait(10)
    assert job.records['task']['status'] == preseg_run.FAILED
