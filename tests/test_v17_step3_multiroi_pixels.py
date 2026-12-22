"""Synthetic checks for the Step3 multi-ROI image source."""

from types import SimpleNamespace

if __name__ == "__main__":
    import pathlib as _pathlib, sys as _sys
    _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parents[1]))
    import conftest  # noqa: F401

from block01.ui import step1_core_adapter as adapter
from block01.ui.step1_core_binding import Step1CoreBinding
from block01.ui.step1_viewer_binding import Step1ViewerBinding
from block01.ui.step1_viewer_mount import Step1WholeSlideMount
from block01.viewer.step1_source import Step1SourceTable


def test_manifest_combines_rois(monkeypatch):
    manifests = [
        {"roi": [0, 10, 0, 10], "revision": "a", "budget": 100,
         "channels": {"a": {"source": "raw", "index": 0},
                      "b": {"source": "missing", "index": 1}}},
        {"roi": [10, 20, 10, 20], "revision": "b", "budget": 100,
         "channels": {"a": {"source": "missing", "index": 0},
                      "b": {"source": "raw", "index": 1}}},
    ]
    monkeypatch.setattr(adapter, "build_corrected_manifest", lambda table, *_: manifests[table])
    result = adapter.build_grouped_manifest(
        [0, 1], SimpleNamespace(num_channels=2), [1],
        [([0, 10, 0, 10], None), ([10, 20, 10, 20], None)])
    assert result["groups"] == [
        {"channels": [0, 1], "bbox": [0, 10, 0, 10], "polygon": None},
        {"channels": [2, 3], "bbox": [10, 20, 10, 20], "polygon": None},
    ]
    assert result["channels"]["1:b"]["index"] == 3
    assert result["channels"]["1:b"]["raw_channel"] == 1
    assert result["channels"]["1:a"]["source"] == "missing"
    invalid = adapter.build_grouped_manifest(
        [0, 1], SimpleNamespace(num_channels=2), [1],
        [([0, 10, 0, 10], [(0, 0)]), ([10, 20, 10, 20], None)])
    assert invalid["groups"][0]["polygon"] is None
    assert invalid["roi_polygon_error"]


def test_rows_repeat_per_roi():
    tables = [SimpleNamespace(source_of=lambda name: "raw"),
              SimpleNamespace(source_of=lambda name: "missing" if name == "a" else "raw")]
    binding = SimpleNamespace(_roi_tables=tables, _names=("a", "b"),
                              _index={"a": 0, "b": 1}, stack=None)
    display = SimpleNamespace(mode="overlay", weights={"a": 1, "b": 1},
                              mappings={"a": (0, 1, 1), "b": (0, 1, 1)}, colors={})
    rows, active, missing = Step1CoreBinding._rows(binding, display)
    assert [row[0] for row in rows] == [0, 1, 3]
    assert active == ("a", "b")
    assert not missing


def test_identity_changes_with_geometry_hidden_and_resave():
    kwargs = dict(decisions={}, corrected_zarr_path="", roi_name="A",
                  roi_bbox=(0, 10, 0, 10), handoff_revision="one")
    rois = [{"name": "A", "bbox": (0, 10, 0, 10), "polygon": None},
            {"name": "B", "bbox": (20, 30, 20, 30), "polygon": None}]
    parts = [(Step1SourceTable(**dict(kwargs, roi_name=r["name"], roi_bbox=r["bbox"])).identity_token(),
              r["bbox"], r["polygon"]) for r in rois]
    binding = SimpleNamespace(_token=SimpleNamespace(corrected_artifact=repr((Step1SourceTable(**kwargs).identity_token(), parts))))
    moved = Step1ViewerBinding._source_moved
    assert not moved(binding, **kwargs, roi_sources=rois)
    altered = [dict(r) for r in rois]
    altered[1]["polygon"] = ((20, 20), (30, 20), (30, 30))
    assert moved(binding, **kwargs, roi_sources=altered)
    assert moved(binding, **kwargs, roi_sources=rois[:1])
    assert moved(binding, **dict(kwargs, handoff_revision="two"), roi_sources=rois)


def test_old_core_falls_back_with_the_notice():
    provider = SimpleNamespace(_roi_tables=[object(), object()], _roi_sources=[1, 2])
    stack = SimpleNamespace(provider=provider)
    calls = []
    def start(_stack):
        calls.append(hasattr(provider, "_roi_tables"))
        return len(calls) == 2
    mount = SimpleNamespace(_gpu_wanted=True, gpu_binding=None, _rust_wanted=True,
                            _rust_refused="", _groups_notice="", _start_rust_backend=start)
    mount._refresh_notice = lambda: None
    assert Step1WholeSlideMount._start_gpu_backend(mount, stack)
    assert calls == [True, False]
    assert mount._groups_notice == "Showing all ROIs needs a newer viewer core. Only the current ROI is shown."


def test_one_roi_and_full_slide_use_todays_path():
    for bbox, name, rois in ((None, "", None), ((0, 10, 0, 10), "A", [
            {"name": "A", "bbox": (0, 10, 0, 10), "polygon": None}])):
        kwargs = dict(decisions={}, corrected_zarr_path="", roi_name=name,
                      roi_bbox=bbox, handoff_revision="one")
        token = Step1SourceTable(**kwargs).identity_token()
        binding = SimpleNamespace(_token=SimpleNamespace(corrected_artifact=token))
        assert not Step1ViewerBinding._source_moved(binding, **kwargs, roi_sources=rois)


def test_step1_never_gets_several_rois():
    binding = Step1ViewerBinding(SimpleNamespace(), host=SimpleNamespace())
    assert binding.roi_sources is None

def test_capacity_reason_uses_the_memory_notice(monkeypatch):
    from block01.ui import step1_core_binding as binding_module
    monkeypatch.setattr(binding_module, "raw_provider_of", lambda provider: None)
    monkeypatch.setattr(Step1CoreBinding, "_connect_controller", lambda self: None)
    reasons = []
    monkeypatch.setattr(Step1CoreBinding, "_fallback", lambda self, why: reasons.append(why))
    for tables in ([1, 2], None):
        provider = SimpleNamespace(_roi_tables=tables, level_shape=lambda level: (10, 10))
        layer = SimpleNamespace()
        binding = Step1CoreBinding(stack=SimpleNamespace(provider=provider, controller=None),
                                   layer=layer, core=None, channel_names=[],
                                   build_display_snapshot=lambda: None,
                                   build_viewport_snapshot=lambda: None,
                                   on_unsupported=lambda why: None)
        layer.on_capacity()
    assert reasons[0] == "groups_insufficient"
    assert reasons[1] != "groups_insufficient"
    provider = SimpleNamespace(_roi_tables=[1, 2], _roi_sources=[1, 2])
    provider._groups_failure = reasons[0]
    mount = SimpleNamespace(_gpu_wanted=True, gpu_binding=None, _rust_wanted=True, _rust_refused="", _start_rust_backend=lambda stack: True)
    assert Step1WholeSlideMount._start_gpu_backend(mount, SimpleNamespace(provider=provider))
    assert mount._groups_notice == "Not enough graphics memory to show all ROIs. Only the current ROI is shown."


def test_black_style_is_restored():
    from block01.ui.main_window import MainWindow
    class Notice:
        style = "color: red;"
        def styleSheet(self): return self.style
        def setStyleSheet(self, style): self.style = style
        def setText(self, text): self.text = text
        def show(self): pass
    notice = Notice()
    window = SimpleNamespace(_rois=[{"id": 1}], _disabled_region_ids={1}, _roi_id=lambda r: r["id"], _step3=SimpleNamespace(viewer_notice=lambda: notice))
    mount = SimpleNamespace(paused=False, pause_requests=lambda: None, resume_requests=lambda: None,
                            host=SimpleNamespace(hide=lambda: None, stack=None))
    window.loader = SimpleNamespace(filepath="slide")
    window._step3_whole_slide = lambda: mount
    window._step3_mount = mount
    refreshed = []
    window._step3_refresh_masks = lambda: refreshed.append(1)
    assert MainWindow._step3_follow_step(window, 3)
    assert refreshed == [1]                       # Results are listed with every ROI Hidden
    window._disabled_region_ids.clear()
    window._step3_mount_refused_for = "slide"
    # Restoration occurs before any normal viewer work.
    del window._step3_mount_refused_for
    mount.host.stack = SimpleNamespace()
    mount.sync_source = lambda reason: None
    mount.set_mode = lambda mode: None
    mount.activate = lambda: None
    window._step1_preview_mode = "overlay"
    window._step3_viewer_shown = lambda mount: None
    window._step3_refresh_masks = lambda: None
    assert MainWindow._step3_follow_step(window, 3)
    assert notice.styleSheet() == "color: red;"

def test_choosing_another_current_roi_rebinds_after_fallback():
    kwargs = dict(decisions={}, corrected_zarr_path="", roi_name="A", roi_bbox=(0, 10, 0, 10), handoff_revision="one")
    rois = [{"name": "A", "bbox": (0, 10, 0, 10), "polygon": None}, {"name": "B", "bbox": (20, 30, 20, 30), "polygon": None}]
    parts = [(Step1SourceTable(**dict(kwargs, roi_name=r["name"], roi_bbox=r["bbox"])).identity_token(), r["bbox"], r["polygon"]) for r in rois]
    binding = SimpleNamespace(_token=SimpleNamespace(corrected_artifact=repr((Step1SourceTable(**kwargs).identity_token(), parts))))
    assert not Step1ViewerBinding._source_moved(binding, **kwargs, roi_sources=rois)
    assert Step1ViewerBinding._source_moved(binding, **dict(kwargs, roi_name="B", roi_bbox=rois[1]["bbox"]), roi_sources=rois)


def test_outside_notice_knows_the_other_rois():
    from block01.ui.step1_viewer_host import STATUS_OUTSIDE_ROI
    rect = SimpleNamespace(x=lambda: 20, y=lambda: 20, width=lambda: 5, height=lambda: 5)
    provider = SimpleNamespace(_roi_tables=[1, 2], _roi_sources=[{"bbox": (0, 10, 0, 10)}, {"bbox": (20, 30, 20, 30)}])
    stack = SimpleNamespace(provider=provider, view=SimpleNamespace(view_box=SimpleNamespace(viewRect=lambda: rect)))
    host = SimpleNamespace(status=STATUS_OUTSIDE_ROI, stack=stack, missing_notice=[])
    mount = SimpleNamespace(host=host, gpu_binding=SimpleNamespace(_roi_tables=[1, 2]), _groups_notice="", _missing_windows=[], _gpu_refusals=lambda: "")
    assert STATUS_OUTSIDE_ROI not in Step1WholeSlideMount.notice(mount)


def test_groups_notice_is_reset_on_open_and_source_change():
    seen = []
    mount = SimpleNamespace(_groups_notice="old", viewer=SimpleNamespace(open=lambda channel: None))
    assert Step1WholeSlideMount.open(mount) is None
    assert mount._groups_notice == ""
    mount = SimpleNamespace(_groups_notice="old", host=SimpleNamespace(stack=object()),
                            viewer=SimpleNamespace(source_moved=lambda: True), gpu_binding=None,
                            source_changed=lambda reason: seen.append(reason) or object())
    assert Step1WholeSlideMount.sync_source(mount)
    assert mount._groups_notice == "" and seen == ["source"]


def test_failed_viewer_is_not_shown_again_by_a_sync():
    from block01.ui.main_window import MainWindow
    mount = SimpleNamespace(host=SimpleNamespace(stack=None))
    notice = SimpleNamespace()
    window = SimpleNamespace(_step3_mount=mount, _rois=[], _current_step=3,
                             _step3=SimpleNamespace(viewer_notice=lambda: notice))
    assert not MainWindow._step3_sync_whole_slide_source(window)


def test_refused_polygon_never_paints_over_another_roi(monkeypatch):
    from block01.ui import main_window
    class Signal:
        def connect(self, *args): pass
    class Mount:
        def __init__(self, *args, **kwargs):
            self.viewer = SimpleNamespace()
            self.mask_status_changed = Signal()
        def install(self, *args): pass
    monkeypatch.setattr(main_window, "Step1WholeSlideMount", Mount)
    invalid = {"id": 2, "name": "bad", "bbox_fullres": (0, 10, 0, 10), "polygon_fullres": [(0, 0)]}
    valid = {"id": 1, "name": "good", "bbox_fullres": (0, 10, 0, 10), "polygon_fullres": [(0, 0), (10, 0), (10, 10)]}
    strip = SimpleNamespace(visibility_changed=Signal())
    window = SimpleNamespace(_rois=[valid, invalid], _disabled_region_ids=set(), _roi_id=lambda r: r["id"],
        _on_step3_camera=None, _on_step3_jump=None, _step3_update_mask_hint=None, _roi_strip=strip,
        _step0=SimpleNamespace(_roi_strip=strip), _display=SimpleNamespace(navigator_created=Signal()),
        _wire_step1_tissue_navigation=lambda: None, _step3=SimpleNamespace(viewer_layout=lambda: None))
    mount = main_window.MainWindow._step3_whole_slide(window)
    assert [r["name"] for r in mount.viewer.roi_sources()] == ["bad", "good"]


def test_too_many_layers_use_the_memory_notice(monkeypatch):
    import pytest
    from block01.ui import step1_core_binding as module
    raw = SimpleNamespace(num_channels=64, num_levels=1, level_downsample=lambda level: 1)
    monkeypatch.setattr(module, "raw_provider_of", lambda provider: raw)
    monkeypatch.setattr(adapter, "build_raw_manifest", lambda raw: {})
    provider = SimpleNamespace(source_table=SimpleNamespace(roi_bbox=lambda: None), _roi_tables=[object()] * 33)
    with pytest.raises(RuntimeError, match="groups_insufficient"):
        module.build(None, SimpleNamespace(provider=provider), None)
    assert provider._groups_failure == "groups_insufficient"
    mount = SimpleNamespace(_gpu_wanted=True, gpu_binding=None, _rust_wanted=True, _rust_refused="", _start_rust_backend=lambda stack: True)
    provider._roi_sources = [None] * 33
    assert Step1WholeSlideMount._start_gpu_backend(mount, SimpleNamespace(provider=provider))
    assert mount._groups_notice.startswith("Not enough graphics memory")


# The image checks use one isolated process per viewer, as the existing R2
# probe does: OpenGL contexts and their teardown never cross test processes.
import json
import os
import pathlib
import subprocess
import sys
import pytest
import numpy as np

_GPU = pytest.mark.skipif(os.environ.get("BLOCK01_REQUIRE_STEP1_GPU") != "1",
                          reason="GPU tests require BLOCK01_REQUIRE_STEP1_GPU=1")
_ROOT = pathlib.Path(__file__).resolve().parents[1]

@pytest.fixture(scope="module")
def multiroi_project(tmp_path_factory):
    root = tmp_path_factory.mktemp("multiroi")
    sys.path.insert(0, str(_ROOT / "scripts"))
    import r2_synth_project as synth
    import zarr
    synth.H0, synth.W0 = 6000, 5000
    synth.raw_slide(root / "slide.ome.tif", "uint8", synth.NAMES)
    store = str(root / "corrected_channels.zarr")
    g = zarr.open_group(store, mode="w")
    g.attrs["mode"] = "roi_only"
    # Full size products let each geometry choose its own slice below.
    return root, g, store

_CASES = {
    "distant": [(203, 1807, 187, 1911), (3701, 5533, 2903, 4877)],
    "adjacent": [(203, 2807, 187, 2111), (411, 2999, 2114, 4333)],
    "shared_edge": [(203, 2807, 187, 2111), (203, 2807, 2111, 4333)],
    "overlapping_bbox": [(203, 3807, 187, 3111), (1101, 5003, 1203, 4501)],
    "concave": [(203, 2807, 187, 2111), (3101, 5703, 2603, 4801)],
}

def _polygon(bbox, kind, number):
    y0, y1, x0, x1 = bbox
    if kind == "overlapping_bbox":     # disjoint L shapes, boxes overlap widely
        return ([[x0,y0], [x1,y0], [x1,1100], [1200,1100], [1200,y1], [x0,y1]] if number == 0 else
                [[1203,1101], [x1,1101], [x1,y1], [1203,y1]])
    if kind == "concave" and number == 0:
        return [[x0,y0], [x1,y0], [x1,y1], [(x0+x1)//2,(y0+y1)//2], [x0,y1]]
    return [[x0,y0], [x1,y0], [x1,y1], [x0,y1]]

def _run_viewer(root, store, rois, index, mode, out, **options):
    config = {"slide": str(root / "slide.ome.tif"), "store": store, "rois": rois,
              "index": index, "mode": mode, "out": str(out)}
    config.update(options)
    proc = subprocess.run([sys.executable, str(__file__), json.dumps(config)],
                          capture_output=True, text=True, timeout=200, env=dict(os.environ))
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-4000:]
    return np.load(out)

@_GPU
@pytest.mark.parametrize("kind", list(_CASES))
@pytest.mark.parametrize("mode", ["overlay", "fusion"])
def test_each_roi_equals_step1(multiroi_project, tmp_path, kind, mode):
    root, store_group, store = multiroi_project
    import r2_synth_project as synth
    rois = []
    for i, bbox in enumerate(_CASES[kind]):
        name = f"ROI_{i+1}"
        rois.append({"name": name, "bbox": bbox, "polygon": _polygon(bbox, kind, i)})
        group = store_group.require_group(name)
        group.attrs.update({"roi_name": name, "bbox_fullres": list(bbox)})
        shape = (bbox[1]-bbox[0], bbox[3]-bbox[2])
        if "b" in group:
            del group["b"]
        arr = group.create_dataset("b", shape=shape, chunks=(128,128), dtype="f4")
        arr[:] = np.random.default_rng(100+i).integers(0, 256, shape).astype('f4')
        attrs = synth.product_attrs("b", bbox, shape, f"{kind}-{i}")
        attrs["roi_name"] = name
        arr.attrs.update(attrs)
    singles = [_run_viewer(root, store, rois, i, mode, tmp_path / f"single{i}.npz") for i in range(2)]
    combined = _run_viewer(root, store, rois, -1, mode, tmp_path / "combined.npz")
    bad = []
    visible = [0, 0]
    for camera in range(7):
        a, b = [s[f"case{camera}"] for s in singles]
        both = combined[f"case{camera}"]
        for roi_index, single in enumerate((a, b)):
            clip = single[..., 3] != 0
            visible[roi_index] += bool(clip.any())
            d = int(np.any(both[clip] != single[clip], axis=-1).sum())
            print(f"PX {mode} {kind} cam{camera} roi_px={int(clip.sum())} differing={d} distinct={len(np.unique(single[clip], axis=0)) if clip.any() else 0}")
            bad.append(d)
        assert np.array_equal(both[...,3] != 0, (a[...,3] != 0) | (b[...,3] != 0))
        assert np.all(both[~((a[...,3] != 0) | (b[...,3] != 0))] == 0)
    assert not any(bad), bad
    assert all(n >= 3 for n in visible), visible

def _prepare_two_rois(project):
    root, group, store = project
    import r2_synth_project as synth
    rois = []
    for i, bbox in enumerate(_CASES["distant"]):
        name = f"ROI_{i+1}"
        rois.append({"name": name, "bbox": bbox, "polygon": _polygon(bbox, "distant", i)})
        g = group.require_group(name)
        g.attrs.update({"roi_name": name, "bbox_fullres": list(bbox)})
        if "b" in g:
            del g["b"]
        shape = (bbox[1]-bbox[0], bbox[3]-bbox[2])
        a = g.create_dataset("b", shape=shape, chunks=(128,128), dtype="f4")
        a[:] = np.random.default_rng(100+i).integers(0, 256, shape).astype("f4")
        attrs = synth.product_attrs("b", bbox, shape, f"prepare-{i}")
        attrs["roi_name"] = name
        a.attrs.update(attrs)
    for roi in rois:
        table = Step1SourceTable(decisions={"b": "cucim"}, corrected_zarr_path=store,
                                 roi_name=roi["name"], roi_bbox=roi["bbox"])
        assert table.source_of("b") == "corrected"
    return root, store, rois


def _run_action(project, tmp_path, action):
    root, store, rois = _prepare_two_rois(project)
    out = tmp_path / "action.npz"
    cfg = {"slide": str(root / "slide.ome.tif"), "store": store, "rois": rois,
           "index": -1, "mode": "overlay", "out": str(out), "action": action}
    proc = subprocess.run([sys.executable, str(__file__), json.dumps(cfg)],
                          capture_output=True, text=True, timeout=200, env=dict(os.environ))
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-4000:]
    return np.load(out)


@_GPU
def test_hidden_roi_is_black(multiroi_project, tmp_path):
    shots = _run_action(multiroi_project, tmp_path, "hide")
    before, after = shots["before"], shots["after"]
    removed = (before[..., 3] != 0) & (after[..., 3] == 0)
    assert removed.any()
    assert np.all(after[removed] == 0)
    root, _, store = multiroi_project
    rois = [{"name": f"ROI_{i+1}", "bbox": b, "polygon": _polygon(b, "distant", i)} for i, b in enumerate(_CASES["distant"])]
    single = _run_viewer(root, store, rois, 0, "overlay", tmp_path / "fresh.npz")["case0"]
    assert np.array_equal(after, single)


@_GPU
def test_resave_refreshes_step3(multiroi_project, tmp_path):
    shots = _run_action(multiroi_project, tmp_path, "resave")
    before, after = shots["before"], shots["after"]
    assert np.array_equal(before[..., 3], after[..., 3])
    assert np.any(before != after)
    root, _, store = multiroi_project
    rois = [{"name": f"ROI_{i+1}", "bbox": b, "polygon": _polygon(b, "distant", i)} for i, b in enumerate(_CASES["distant"])]
    single = _run_viewer(root, store, rois, 0, "overlay", tmp_path / "fresh.npz")["case0"]
    clip = single[..., 3] != 0
    assert clip.any() and np.array_equal(after[clip], single[clip])


@_GPU
def test_all_hidden_is_black(multiroi_project, tmp_path):
    shots = _run_action(multiroi_project, tmp_path, "all_hidden")
    assert np.all(shots["black"] == 0)


@_GPU
def test_insufficient_memory_falls_back_with_the_notice(multiroi_project, tmp_path):
    shots = _run_action(multiroi_project, tmp_path, "insufficient")
    assert np.array_equal(shots["fallback"], shots["single"])


@_GPU
def test_display_edits_reach_the_picture_after_a_runtime_fallback(multiroi_project, tmp_path):
    shots = _run_action(multiroi_project, tmp_path, "edit_fallback")
    assert np.any(shots["before"] != shots["after"])
    assert np.array_equal(shots["after"], shots["single"])


@_GPU
def test_refused_polygon_pixels(multiroi_project, tmp_path):
    root, group, store = multiroi_project
    import r2_synth_project as synth
    rois = []
    for i, bbox in enumerate(_CASES["overlapping_bbox"]):
        name = f"ROI_{i+1}"
        polygon = _polygon(bbox, "overlapping_bbox", i) if i else [(0, 0)]
        rois.append({"name": name, "bbox": bbox, "polygon": polygon})
        g = group.require_group(name)
        g.attrs.update({"roi_name": name, "bbox_fullres": list(bbox)})
        if "b" in g: del g["b"]
        shape = (bbox[1]-bbox[0], bbox[3]-bbox[2])
        a = g.create_dataset("b", shape=shape, chunks=(128,128), dtype="f4")
        a[:] = np.random.default_rng(900+i).integers(0, 256, shape).astype("f4")
        attrs = synth.product_attrs("b", bbox, shape, f"refused-{i}")
        attrs["roi_name"] = name
        a.attrs.update(attrs)
    single = _run_viewer(root, store, rois, 1, "overlay", tmp_path / "valid.npz")
    both = _run_viewer(root, store, rois, -1, "overlay", tmp_path / "both.npz")
    count = 0
    for i in range(7):
        a, b = single[f"case{i}"], both[f"case{i}"]
        mask = a[..., 3] != 0
        count += int(mask.sum())
        assert np.array_equal(a[mask], b[mask])
    assert count



def _mask_project(project, tmp_path, kind):
    import zarr
    root, group, store = project
    import r2_synth_project as synth
    rois, paths = [], []
    for i, bbox in enumerate(_CASES[kind]):
        name = f"ROI_{i+1}"
        rois.append({"name": name, "bbox": bbox, "polygon": _polygon(bbox, kind, i)})
        g = group.require_group(name)
        g.attrs.update({"roi_name": name, "bbox_fullres": list(bbox)})
        if "b" in g:
            del g["b"]
        shape = (bbox[1]-bbox[0], bbox[3]-bbox[2])
        a = g.create_dataset("b", shape=shape, chunks=(128, 128), dtype="f4")
        a[:] = np.random.default_rng(100+i).integers(0, 256, shape).astype("f4")
        attrs = synth.product_attrs("b", bbox, shape, f"mask-{kind}-{i}")
        attrs["roi_name"] = name
        a.attrs.update(attrs)
        path = str(tmp_path / f"mask{i}.zarr")
        mask = zarr.open(path, mode="w", shape=shape, chunks=(256, 256), dtype="u4")
        yy, xx = np.indices(shape, sparse=True)
        mask[:] = (1 + i * 100000 + (yy // 24) * ((shape[1]+23)//24) + xx // 24).astype("u4")
        paths.append(path)
    return root, store, rois, paths


def _compare_mask_views(project, tmp_path, kind, memory=False):
    root, store, rois, paths = _mask_project(project, tmp_path, kind)
    singles = [_run_viewer(root, store, rois, i, "overlay", tmp_path / f"single-mask{i}.npz",
                           masks=paths, memory=memory) for i in range(2)]
    baseline = _run_viewer(root, store, rois, -1, "overlay", tmp_path / "baseline.npz")
    both = _run_viewer(root, store, rois, -1, "overlay", tmp_path / "both-mask.npz",
                       masks=paths, memory=memory, repeat=True)
    changed = [0, 0]
    visible = [0, 0]
    for camera in range(7):
        a, b = [v[f"case{camera}"] for v in singles]
        combined, plain = both[f"case{camera}"], baseline[f"case{camera}"]
        clips = [a[..., 3] != 0, b[..., 3] != 0]
        for i, (single, clip) in enumerate(zip((a, b), clips)):
            visible[i] += bool(clip.any())
            assert np.array_equal(combined[clip], single[clip]), (kind, camera, i)
            changed[i] += int(np.any(single[clip] != plain[clip], axis=-1).sum())
        assert np.all(combined[~(clips[0] | clips[1])] == 0)
    assert all(n >= 3 for n in visible)
    assert all(n >= 1000 for n in changed), changed
    assert np.array_equal(both["repeat"], both["case0"])
    if memory:
        assert bool(both["l1_reason"])
        assert all(bool(v["l1_reason"]) for v in singles)


@_GPU
@pytest.mark.parametrize("kind", ["overlapping_bbox", "distant"])
def test_masks_are_clipped_to_their_roi(multiroi_project, tmp_path, kind):
    _compare_mask_views(multiroi_project, tmp_path, kind)


@_GPU
def test_hidden_roi_has_no_mask_pixels(multiroi_project, tmp_path):
    root, store, rois, paths = _mask_project(multiroi_project, tmp_path, "distant")
    # both ROIs with their masks first, then ROI 2 is hidden
    shown = _run_viewer(root, store, rois, -1, "overlay", tmp_path / "shown.npz", masks=paths,
                        hide_second=True)
    single = _run_viewer(root, store, rois, 0, "overlay", tmp_path / "single.npz", masks=paths)
    hidden_area = _run_viewer(root, store, rois, 1, "overlay", tmp_path / "hidden.npz")
    changed = 0
    plain = _run_viewer(root, store, rois, 0, "overlay", tmp_path / "plain.npz")
    for camera in range(7):
        image = shown[f"case{camera}"]
        clip = hidden_area[f"case{camera}"][..., 3] != 0
        assert np.all(image[clip] == 0)
        assert np.array_equal(image, single[f"case{camera}"]), camera
        changed += int(np.any(image != plain[f"case{camera}"], axis=-1).sum())
    assert changed >= 1000
    grouped, first = shown["grouped"], hidden_area["case0"]
    clip = first[..., 3] != 0
    assert np.any(grouped[clip] != first[clip], axis=-1).sum() >= 1000      # its masks were there


@_GPU
@pytest.mark.parametrize("kind", ["overlapping_bbox", "distant"])
def test_python_read_masks_are_clipped_too(multiroi_project, tmp_path, kind):
    _compare_mask_views(multiroi_project, tmp_path, kind, memory=True)


if __name__ == "__main__":
    cfg = json.loads(sys.argv[1])
    sys.path.insert(0, str(_ROOT / "scripts"))
    import sraw_rig
    from sraw_rig import open_rig, stable
    def _busy(rig):
        r = rig.mount.gpu_layer.last_report or {}
        st = rig.mount.gpu_binding.stats()
        labels = rig.mount.label_binding
        label_stats = labels.stats() if cfg.get("masks") and labels is not None else {}
        return (not rig.mount.gpu_binding.idle() or r.get("deferred", 1) or r.get("reserving") or st["coarse_pending"]
                or label_stats.get("reading") or label_stats.get("queued") or label_stats.get("building")
                or (index >= 0 and r.get("shown", 0) < r.get("wanted", 0)))
    sraw_rig.busy = _busy
    rois, index = cfg["rois"], cfg["index"]
    selected = rois[max(0, index)]
    rig = open_rig("rust", cfg["slide"], channels=["a", "b", "d", "f"],
                   roi=selected["bbox"], polygon=selected["polygon"], labels=index < 0 or bool(cfg.get("masks")),
                   decisions={"a":"original", "b":"cucim", "d":"cucim", "f":"original"},
                   zarr=cfg["store"], size=700,
                   gpu_bytes=2 * 1024 * 1024 if cfg.get("action") == "insufficient" else None)
    mount = rig.mount
    if cfg.get("action") == "edit_fallback":
        box = mount.host.stack.view.view_box
        box.setRange(xRange=(0, 512), yRange=(0, 512), padding=0)
        rig.domain.edit_channel_weight("b", 0.3)
        rig.pump(0.5)
        single, ok = stable(rig, timeout=15)
        assert ok
        rig.domain.edit_channel_weight("b", 1.0)
        mount.viewer.roi_sources = lambda: rois
        mount._gpu_source_changed("test")
        rig.pump(0.5)
        assert mount._rust_unsupported("groups_insufficient")
        before, ok = stable(rig, timeout=15)
        assert ok
        rig.domain.edit_channel_weight("b", 0.3)
        rig.pump(0.5)
        after, ok = stable(rig, timeout=15)
        assert ok
        np.savez(cfg["out"], single=single, before=before, after=after)
        mount.close()
        os._exit(0)
    if cfg.get("action") == "insufficient":
        box = mount.host.stack.view.view_box
        box.setRange(xRange=(0,512), yRange=(0,512), padding=0)
        single, ok = stable(rig, timeout=15)
        assert ok
        mount.viewer.roi_sources = lambda: rois
        mount._gpu_source_changed("test")
        rig.pump(2)
        assert mount.notice().find("Not enough graphics memory to show all ROIs. Only the current ROI is shown.") >= 0
        fallback, ok = stable(rig, timeout=15)
        assert ok
        np.savez(cfg["out"], single=single, fallback=fallback)
        mount.close()
        os._exit(0)
    if index < 0:
        mount.viewer.roi_sources = lambda: rois
        mount._gpu_source_changed("test")
    elif index > 0:
        rig.window._active_roi = {"name": selected["name"], "bbox_fullres": selected["bbox"],
                                  "polygon_fullres": selected["polygon"]}
        mount._gpu_source_changed("test")
    assert mount.host.stack.provider.source_table.source_of("b") == "corrected"
    if cfg["mode"] == "fusion":
        from block01.ui.step1_viewer_mount import LEGACY_FUSION
        mount.set_mode(LEGACY_FUSION)
    assert type(mount.gpu_binding).__name__ == "Step1CoreBinding"
    if cfg.get("masks"):
        from block01.core import step3_masks as sm, label_pyramid as lp
        from block01.ui.step3_label_binding import MaskStyle
        import zarr
        slots = []
        for i in (range(2) if index < 0 else [index]):
            path, bbox = cfg["masks"][i], tuple(rois[i]["bbox"])
            shapes = mount.label_binding.level_shapes
            if cfg.get("memory"):
                group = lp.build_in_memory(path, shapes, bbox, "cell")
                pyramid = sm.Pyramid(group, dict(group.attrs), "memory")
                pyrpath = path + "_pyramid"
            else:
                pyrpath = path + "_pyramid"
                if not os.path.exists(pyrpath):
                    lp.build(path, pyrpath, shapes, bbox, "cell")
                group = zarr.open_group(pyrpath, mode="r")
                pyramid = sm.Pyramid(group, dict(group.attrs), "disk")
            source = sm.MaskSource("cell", path, bbox, pyrpath, "cell", pyramid)
            slots.append((f"roi{i}", source, MaskStyle(color=(1., 0., 0.) if i == 0 else (0., 1., 1.))))
        def apply_masks():
            binding = mount.label_binding
            if index < 0:
                binding.slot_groups = {f"roi{i}": i for i in range(2)}
            mount.set_mask_slots(slots)
        apply_masks()
        if cfg.get("memory"):
            assert mount.label_binding.l1_reason
        rig.pump(2)
    box = mount.host.stack.view.view_box
    cameras = [(0,5000,0,6000), (900.3,3700.8,700.6,3501.1), (1850.4,2550.4,900.7,1600.7), (4600,5300,5200,5900), (2060.2,2170.2,1050.3,1160.3), (-900,8000,-900,8000), (1500.5,4000.5,1500.5,4000.5)]
    shots = {}
    action = cfg.get("action")
    if action == "all_hidden":
        from block01.ui.main_window import MainWindow
        from block01.qt import QtWidgets
        label = QtWidgets.QLabel()
        label.resize(256, 256)
        window = SimpleNamespace(_step3_mount=mount, _rois=[{"id": 1}, {"id": 2}],
                                 _disabled_region_ids={1, 2}, _roi_id=lambda r: r["id"],
                                 _step3=SimpleNamespace(viewer_notice=lambda: label))
        window.loader = SimpleNamespace(filepath="slide")
        window._step3_whole_slide = lambda: mount
        window._step3_refresh_masks = lambda: None
        assert MainWindow._step3_follow_step(window, 3)
        rig.pump(.2)
        assert mount.paused and not mount.host.isVisible()
        img = label.grab().toImage()
        black = np.array([img.pixelColor(x, y).red() + img.pixelColor(x, y).green() +
                          img.pixelColor(x, y).blue()
                          for y in range(img.height()) for x in range(img.width())])
        np.savez(cfg["out"], black=black)
        mount.close()
        os._exit(0)
    if action:
        box.setRange(xRange=(0,5000), yRange=(0,6000), padding=0)
        shots["before"], ok = stable(rig, timeout=15)
        assert ok
        if action == "hide":
            from block01.ui.main_window import MainWindow
            window = SimpleNamespace(_rois=[dict(id=i, name=r["name"], bbox_fullres=r["bbox"], polygon_fullres=r["polygon"]) for i, r in enumerate(rois)], _disabled_region_ids={1}, _roi_id=lambda r: r["id"])
            mount.viewer.roi_sources = lambda: [r for i, r in enumerate(rois) if i not in window._disabled_region_ids] if len(rois) - len(window._disabled_region_ids) >= 2 else None
            mount._gpu_source_changed("visibility")
        elif action == "resave":
            import zarr
            product = zarr.open_group(cfg["store"], mode="a")["ROI_1"]["b"]
            product[:] = 220
            product.attrs["source_identity"] = "saved-again"
            rig.window.step0_output["channel_remap_config_hash"] = "r2"
            assert mount.sync_source("save")
        rig.pump(0.5)
        shots["after"], ok = stable(rig, timeout=15)
        assert ok
        np.savez(cfg["out"], **shots)
        mount.close()
        os._exit(0)
    def camera_image():
        # stable() reads the unlabelled final texture.  Step3 displays the
        # separate shown texture, which includes the masks.
        import time
        image, settled = stable(rig, timeout=15)
        if not settled or not cfg.get("masks"):
            return image, settled
        deadline = time.monotonic() + 15
        previous = None
        while time.monotonic() < deadline:
            mount.gpu_layer.update()
            rig.pump(.35)
            if sraw_rig.busy(rig):
                previous = None
                continue
            stats = mount.label_binding.stats()
            if stats.get("pending_bytes"):
                previous = None
                continue
            if mount.label_binding.l1_reason is None:
                core = mount.label_binding._core_stats()
                if not set(map(tuple, core.get("wanted_keys", []))) <= set(map(tuple, core.get("held_keys", []))):
                    previous = None
                    continue
                if (mount.gpu_layer.last_report or {}).get("label_deferred", 0):
                    previous = None
                    continue
            image = mount.gpu_layer.readback_shown_for_test()
            if previous is not None and np.array_equal(image, previous):
                return image, True
            previous = image
        return previous, False

    if cfg.get("hide_second"):
        x0, x1, y0, y1 = cameras[0]
        box.setRange(xRange=(x0, x1), yRange=(y0, y1), padding=0)
        shots["grouped"], ok = camera_image()
        assert ok
        mount.viewer.roi_sources = lambda: None
        mount._gpu_source_changed("visibility")
        mount.label_binding.slot_groups = {}
        mount.set_mask_slots(slots[:1])
        rig.pump(2)
        box = mount.host.stack.view.view_box
    for i, (x0,x1,y0,y1) in enumerate(cameras):
        box.setRange(xRange=(x0,x1), yRange=(y0,y1), padding=0)
        image, settled = camera_image()
        assert settled, f"camera {i} did not settle"
        shots[f"case{i}"] = image
    if cfg.get("repeat"):
        mount._gpu_source_changed("test")
        apply_masks()
        rig.pump(2)
        x0, x1, y0, y1 = cameras[0]
        box = mount.host.stack.view.view_box
        box.setRange(xRange=(x0, x1), yRange=(y0, y1), padding=0)
        shots["repeat"], ok = camera_image()
        assert ok
    if cfg.get("memory"):
        shots["l1_reason"] = np.array(mount.label_binding.l1_reason or "")
    np.savez(cfg["out"], **shots)
    mount.close()
    os._exit(0)


def test_cpu_picture_notice_follows_the_source():
    from test_step1_viewer_mount import _mount, _settle
    from block01.qt import QtWidgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    fixture = _mount(app)
    mount = fixture.mount
    rois = [{"name": "A", "bbox": (512, 1536, 512, 1536), "polygon": None},
            {"name": "B", "bbox": (0, 256, 0, 256), "polygon": None}]
    visible = rois[:1]
    mount.viewer.roi_sources = lambda: visible if len(visible) > 1 else None
    message = "Showing all ROIs needs a newer viewer core. Only the current ROI is shown."
    try:
        assert message not in mount.notice()
        for selected, expected in ((rois, True), (rois[:1], False)):
            mount.pause_requests()
            visible = selected
            mount.sync_source()
            mount.resume_requests()
            assert (message in mount.notice()) == expected
            assert mount.notice().count(message) == int(expected)
        _settle(app, rounds=5)
    finally:
        mount.close()


def test_cpu_picture_keeps_the_outside_warning():
    from test_step1_viewer_mount import _mount, _settle
    from block01.qt import QtWidgets
    from block01.ui.step1_viewer_host import STATUS_OUTSIDE_ROI
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    fixture = _mount(app)
    mount = fixture.mount
    rois = [{"name": "A", "bbox": (512, 1536, 512, 1536), "polygon": None},
            {"name": "B", "bbox": (0, 256, 0, 256), "polygon": None}]
    try:
        mount.viewer.roi_sources = lambda: rois
        mount.pause_requests()
        mount.sync_source()
        mount.resume_requests()
        mount.host.jump_to(0, 0, 200, 200)
        _settle(app, rounds=10)
        assert mount.host.status == STATUS_OUTSIDE_ROI
        assert STATUS_OUTSIDE_ROI in mount.notice()
    finally:
        mount.close()
