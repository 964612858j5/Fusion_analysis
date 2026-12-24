"""Synthetic contract checks for physical-channel ROI manifests."""

from types import SimpleNamespace

import pytest

from block01.ui import step1_core_adapter as adapter


@pytest.mark.parametrize("count,channels", [(2, 3), (4, 3), (7, 300)])
def test_grouped_manifest_uses_physical_raw_channels(monkeypatch, count, channels):
    names = [f"channel_{i}" for i in range(channels)]
    manifest = {
        "roi": [0, 10, 0, 10], "revision": "synthetic", "budget": 100,
        "channels": {name: {"source": "raw", "index": i}
                     for i, name in enumerate(names)},
    }
    monkeypatch.setattr(adapter, "build_corrected_manifest", lambda *_: manifest)
    geometries = [([i * 10, (i + 1) * 10, 0, 10], None)
                  for i in range(count)]
    result = adapter.build_grouped_manifest(
        list(range(count)), SimpleNamespace(num_channels=channels), [1], geometries)
    assert result["roi"] is None
    assert set(result["channels"]) == set(names)
    assert [result["channels"][name]["index"] for name in names] == list(range(channels))
    assert all(entry["source"] == "raw" for entry in result["channels"].values())
    assert [group["bbox"] for group in result["groups"]] == [g[0] for g in geometries]
    assert all("channels" not in group for group in result["groups"])

# Use the same isolated real-viewer harness and synthetic project as the
# Step3 pixel tests; every _run_viewer call starts a separate process.
import numpy as np
from test_v17_step3_multiroi_pixels import (
    _GPU, _prepare_two_rois, _run_viewer, _run_action, multiroi_project,
    test_refused_polygon_pixels as _refused_polygon_pixels,
)


@_GPU
def test_refused_polygon_keeps_the_later_product(multiroi_project, tmp_path):
    _refused_polygon_pixels(multiroi_project, tmp_path)


@_GPU
def test_missing_corrected_product_only_removes_that_roi(multiroi_project, tmp_path):
    root, store, rois = _prepare_two_rois(multiroi_project)
    before = _run_viewer(root, store, rois, -1, 'overlay', tmp_path / 'before.npz')
    first = _run_viewer(root, store, rois, 0, 'overlay', tmp_path / 'first.npz')
    second = _run_viewer(root, store, rois, 1, 'overlay', tmp_path / 'second.npz')
    import zarr
    del zarr.open_group(store, mode='a')['ROI_2']['b']
    after = _run_viewer(root, store, rois, -1, 'overlay', tmp_path / 'after.npz')
    changed = 0
    for i in range(7):
        a, b = before[f'case{i}'], after[f'case{i}']
        clip1 = first[f'case{i}'][..., 3] != 0
        clip2 = second[f'case{i}'][..., 3] != 0
        assert np.array_equal(a[clip1], b[clip1])
        changed += int(np.any(a[clip2] != b[clip2], axis=-1).sum())
    assert changed > 0


@_GPU
def test_hide_all_and_show_again_reuses_the_core(multiroi_project, tmp_path):
    shots = _run_action(multiroi_project, tmp_path, "shared_visibility")
    assert np.all(shots["black"] == 0)
    assert np.array_equal(shots["before"], shots["restored"])
    assert shots["reads_before"] == shots["reads_after"]
    assert shots["uploads_before"] == shots["uploads_after"]


@_GPU
def test_shared_tile_counters_match_full_slide(multiroi_project, tmp_path):
    root, _, store = multiroi_project
    bbox = (0, 6000, 0, 5000)
    def run(count, full=False):
        rois = [{"name": f"ROI_{i+1}", "bbox": bbox, "polygon": None} for i in range(count)]
        result = _run_viewer(root, store, rois, -1 if count > 1 else 0, "overlay",
                             tmp_path / f"counters-{count}-{full}.npz",
                             action="counters", raw_only=True, full_slide=full)
        values = {k: int(result[k]) for k in ("unique_reads", "gpu_uploads", "gpu_tiles", "gpu_bytes", "cache_bytes", "admitted_level")}
        assert set(result['drawn_channels']) <= set(result['read_channels']) & set(result['upload_channels'])
        assert len(result['drawn_channels']) > 0
        # The first load may read a coarsest tile twice, on the full slide too.
        assert int(result["repeated_fine"]) == 0 and int(result["most_repeats"]) <= 2
        assert int(result["traced_uploads"]) == int(result["unique_uploads"])
        print(f"ROIs={count} full={full} {values}; traced reads={int(result['traced_reads'])}, uploads={int(result['traced_uploads'])}")
        return values
    slide = run(1, True)
    one = run(1)
    for count in (2, 4, 7):
        current = run(count)
        assert current["admitted_level"] == slide["admitted_level"] == one["admitted_level"]
        for key in ("unique_reads", "gpu_uploads", "gpu_tiles", "gpu_bytes", "cache_bytes"):
            assert current[key] <= slide[key]
            assert current[key] <= one[key]

@_GPU
def test_corrected_counters_match_one_roi(multiroi_project, tmp_path):
    root, group, store = multiroi_project
    import r2_synth_project as synth
    measurements = []
    for count in (1, 2, 4, 7):
        rois = []
        for i in range(count):
            bbox = (1000, 3000, 1000 + 2800 * i // count,
                    1000 + 2800 * (i + 1) // count)
            name = f'ROI_{i + 1}'
            roi = {'name': name, 'bbox': bbox, 'polygon': None}
            rois.append(roi)
            g = group.require_group(name)
            g.attrs.update({'roi_name': name, 'bbox_fullres': list(bbox)})
            shape = (bbox[1] - bbox[0], bbox[3] - bbox[2])
            if 'b' in g:
                del g['b']
            a = g.create_dataset('b', shape=shape, chunks=(128, 128), dtype='f4', fill_value=100)
            attrs = synth.product_attrs('b', bbox, shape, name)
            attrs['roi_name'] = name
            a.attrs.update(attrs)
        result = _run_viewer(root, store, rois, -1 if count > 1 else 0, 'overlay',
                             tmp_path / f'corrected-{count}.npz', action='counters')
        keys = ('unique_reads', 'gpu_uploads', 'gpu_tiles', 'gpu_bytes', 'cache_bytes')
        values = {key: int(result[key]) for key in keys}
        print(f'corrected ROIs={count}: {values}')
        assert set(result['drawn_channels']) <= set(result['read_channels']) & set(result['upload_channels'])
        assert len(result['drawn_channels']) > 0
        assert int(result['repeated_fine']) == 0 and int(result['most_repeats']) <= 2
        assert int(result['traced_uploads']) == int(result['unique_uploads'])
        measurements.append(values)
    for values in measurements[1:]:
        for key in measurements[0]:
            assert values[key] <= measurements[0][key], (key, measurements)

@_GPU
def test_u16_and_f32_products_share_one_channel(multiroi_project, tmp_path):
    root, store, rois = _prepare_two_rois(multiroi_project)
    import zarr
    from block01.viewer import display_pyramid as dp
    from block01.viewer.raw_tile_provider import RawTileProvider
    from test_v17_step3_multiroi_pixels import _interior_and_ring
    raw = RawTileProvider(str(root / 'slide.ome.tif'))
    try:
        strides = [max(1, int(round(raw.level_downsample(i)))) for i in range(raw.num_levels)]
    finally:
        raw.close()
    product = zarr.open_group(store, mode='r')['ROI_1']['b']
    values = product[:]
    builder = dp.DisplayBuilder(dp.display_root(store), 'ROI_1', 'b', rois[0]['bbox'], strides)
    builder.add_local(values, 0, 0)
    assert builder.finish(dict(product.attrs), product), builder.refused
    from block01.viewer.step1_source import Step1SourceTable
    raw = RawTileProvider(str(root / 'slide.ome.tif'))
    try:
        for i, roi in enumerate(rois):
            table = Step1SourceTable(decisions={'b': 'cucim'}, corrected_zarr_path=store,
                                     roi_name=roi['name'], roi_bbox=roi['bbox'])
            entry = adapter.build_corrected_manifest(table, raw, strides)['channels']['b']
            assert entry['source'] == 'corrected'
            assert entry.get('display_u16', False) == (i == 0)
    finally:
        raw.close()
    singles = [_run_viewer(root, store, rois, i, 'overlay', tmp_path / f'mixed-single-{i}.npz') for i in range(2)]
    combined = _run_viewer(root, store, rois, -1, 'overlay', tmp_path / 'mixed-both.npz')
    for i, single in enumerate(singles):
        for camera in range(7):
            picture = single[f'case{camera}']
            interior, _ = _interior_and_ring(picture, single[f'texel{camera}'])
            delta = np.abs(combined[f'case{camera}'].astype(np.int16) - picture.astype(np.int16))
            maximum = int(delta[interior].max()) if interior.any() else 0
            # ROI_1 alone uses uint16; its shared tile is float32.
            assert maximum <= (1 if i == 0 else 0), (i, camera, maximum)

@_GPU
def test_step3_visibility_through_the_window(multiroi_project, tmp_path):
    import json
    import os
    import subprocess
    import sys
    from pathlib import Path
    import test_v17_step3_multiroi_pixels as harness
    root, store, rois = _prepare_two_rois(multiroi_project)
    out = tmp_path / 'window-visibility.npz'
    cfg = {'slide': str(root / 'slide.ome.tif'), 'store': store, 'rois': rois,
           'index': -1, 'mode': 'overlay', 'out': str(out), 'action': 'window_visibility'}
    branch = '''
    if action == "window_visibility":
        from block01.ui.main_window import MainWindow
        from block01.qt import QtWidgets
        label = QtWidgets.QLabel()
        label.resize(256, 256)
        wr = [dict(id=i, name=r["name"], bbox_fullres=r["bbox"], polygon_fullres=r["polygon"]) for i, r in enumerate(rois)]
        page = SimpleNamespace(viewer_notice=lambda: label, set_viewer_notice=lambda _: None)
        window = SimpleNamespace(_step3_mount=mount, _rois=wr, _disabled_region_ids=set(),
                                 _roi_id=lambda r: r["id"], _step3=page, _current_step=3,
                                 loader=SimpleNamespace(filepath=cfg["slide"]), _step1_preview_mode="overlay")
        window._step3_whole_slide = lambda: mount
        window._step3_refresh_masks = lambda: None
        window._refresh_core_outlines = lambda _: None
        window._step3_viewer_shown = lambda m: MainWindow._step3_viewer_shown(window, m)
        window._step3_viewer_failed = lambda m, p, e: (_ for _ in ()).throw(AssertionError(e))
        window._step3_follow_step = lambda step: MainWindow._step3_follow_step(window, step)
        mount.viewer.roi_sources = lambda: [dict(r, visible=i not in window._disabled_region_ids) for i, r in enumerate(rois)]
        box.setRange(xRange=(0,5000), yRange=(0,6000), padding=0)
        before, ok = stable(rig, timeout=30)
        assert ok
        core = mount.gpu_binding.core
        reads = core.stats()["reads"]
        def sync():
            MainWindow._step3_sync_whole_slide_source(window, "visibility")
            rig.pump(.5)
        window._disabled_region_ids = {1}
        sync()
        only_a, ok = stable(rig, timeout=30)
        assert ok
        MainWindow._step3_follow_step(window, 1)
        window._current_step = 1
        window._disabled_region_ids = {0}
        window._current_step = 3
        assert MainWindow._step3_follow_step(window, 3)
        rig.pump(.5)
        only_b, ok = stable(rig, timeout=30)
        assert ok
        window._disabled_region_ids = {0, 1}
        sync()
        assert mount.paused and mount._black_cover.isVisibleTo(mount.host)
        image = label.grab().toImage()
        assert all(image.pixelColor(x, y).red() + image.pixelColor(x, y).green() + image.pixelColor(x, y).blue() == 0 for x in range(image.width()) for y in range(image.height()))
        window._disabled_region_ids = {1}
        sync()
        restored, ok = stable(rig, timeout=30)
        assert ok and mount.gpu_binding.core is core and core.stats()["reads"] == reads
        np.savez(cfg["out"], before=before, a=only_a, b=only_b, restored=restored)
        mount.close()
        os._exit(0)
'''
    source = Path(harness.__file__).read_text().replace('    if action == "counters":\n', branch + '    if action == "counters":\n', 1)
    runner = 'import sys; p=sys.argv[1]; sys.argv=[p,sys.argv[2]]; __file__=p; exec(compile(sys.stdin.read(),p,"exec"))'
    proc = subprocess.run([sys.executable, '-c', runner, harness.__file__, json.dumps(cfg)],
                          input=source, capture_output=True, text=True, timeout=200, env=dict(os.environ))
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-4000:]
    shots = np.load(out)
    a, b, before = shots['a'], shots['b'], shots['before']
    ac, bc = a[..., 3] != 0, b[..., 3] != 0
    assert ac.any() and bc.any() and not np.any(ac & bc)
    assert np.array_equal(before[ac], a[ac]) and np.array_equal(before[bc], b[bc])
    assert np.all(a[bc] == 0) and np.all(b[ac] == 0)
    assert np.array_equal(a, shots['restored'])
