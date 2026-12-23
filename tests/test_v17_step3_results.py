"""Synthetic Step3 regression checks for the shared ROI strip."""

import pytest
import json
from pathlib import Path

from block01.qt import QtWidgets
import test_step3_viewer as viewer
import test_step3_mask_wiring as wiring


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _joint_window(app, tmp_path, monkeypatch, names=("R1", "R2", "R3")):
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    rois = [{"name": name, "bbox_fullres": [100 + i * 300, 300 + i * 300, 100, 300]}
            for i, name in enumerate(names)]
    w._rois = rois
    w._roi_slide_id = "synthetic"
    w._step0._roi_model.adopt_rois(rois)
    w._step0_active_roi_id = w._roi_id(rois[0])
    w._active_roi = rois[0]
    w._disabled_region_ids = set()
    viewer._complete_step0_record(w, tmp_path, rois)
    mh = wiring.mh
    workspace = mh._workspace(tmp_path / "project", bbox=rois[0]["bbox_fullres"])
    run = mh._run(workspace, "joint", roi_name=names[0], bbox=rois[0]["bbox_fullres"],
                  shapes=wiring.SHAPES, pyramid=False)
    meta_path = Path(run.dir) / "segmentation_meta.json"
    meta = json.loads(meta_path.read_text())
    records = []
    for i, roi in enumerate(rois):
        mask = Path(run.dir) / (roi["name"] + ".zarr")
        mh._zarr(str(mask), mh._labels((200, 200), i))
        records.append({"roi_name": roi["name"], "bbox_fullres": roi["bbox_fullres"],
                        "region_id": w._roi_id(roi), "polygon_fullres": None,
                        "regions_snapshot": None, "layout": "grid",
                        "paths": {"mask_zarr": str(mask)}})
    meta["rois"] = records
    meta_path.write_text(json.dumps(meta))
    w.step0_output["roi_dir"] = workspace
    w._refresh_roi_strip()
    w._sync_step0_roi_blocks()
    return rig, Path(run.dir)


def test_strip_mirrors_step1(app, tmp_path, monkeypatch):
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        viewer._enter(rig, 3)
        strips = (w._step3_roi_strip, w._roi_strip, w._step0._roi_strip)
        w._step3_roi_strip.chosen.emit(1)
        assert all(s._current == 1 for s in strips)
        w._roi_strip.visibility_changed.emit(1, False)
        assert all(s._shown == [True, False, True] and s._current == 2 for s in strips)
        w._step3_roi_strip.visibility_changed.emit(1, True)
        w._roi_strip.chosen.emit(0)
        assert all(s._shown == [True, True, True] and s._current == 0 for s in strips)
        w._step0._roi_strip.chosen.emit(2)
        assert all(s._current == 2 for s in strips)
        w._step0._roi_strip.visibility_changed.emit(2, False)
        assert all(s._shown == [True, True, False] and s._current == 0 for s in strips)
        monkeypatch.setattr(w, "_busy_reason", lambda: "running")
        w._refresh_roi_lock()
        assert all(not s.isEnabled() for s in strips)
    finally:
        w.close()


def test_choosing_moves_the_camera_and_keeps_picture_and_masks(app, tmp_path, monkeypatch):
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        viewer._enter(rig, 3)
        mount = w._step3_mount
        assert mount.label_binding is None and mount.host.stack.provider._roi_sources
        stack = mount.host.stack
        calls = wiring._counting(mount)
        w._step3_roi_strip.chosen.emit(1)
        cx, cy, _ = mount.current_camera()
        y0, y1, x0, x1 = w._rois[1]["bbox_fullres"]
        assert x0 <= cx <= x1 and y0 <= cy <= y1
        assert mount.host.stack is stack and not calls
    finally:
        w.close()


def test_hide_and_show_keep_ticks_and_styles(app, tmp_path, monkeypatch):
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        viewer._enter(rig, 3)
        win = w._step3_results
        ticks = list(win.ticked())
        key = next(k for k in win.keys() if w._step3_entries[k].roi_name == "R2")
        win.row(key).swatches["cell"].panel.opacity.setValue(30)
        before = win.style(key, "cell")
        w._step3_roi_strip.visibility_changed.emit(1, False)
        viewer._pump(10)
        assert win.ticked() == ticks and win.style(key, "cell") == before
        assert not any(k.startswith(key) for k, _, _ in w._step3_mount.mask_slots())
        w._step3_roi_strip.visibility_changed.emit(1, True)
        viewer._pump(10)
        assert win.ticked() == ticks and win.style(key, "cell") == before
        assert any(k.startswith(key) for k, _, _ in w._step3_mount.mask_slots())
    finally:
        w.close()


def test_every_roi_of_the_run_is_ticked_once(app, tmp_path, monkeypatch):
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        w._disabled_region_ids.add(w._roi_id(w._rois[1]))
        viewer._enter(rig, 3)
        win = w._step3_results
        assert len(win.keys()) == 3 and set(win.ticked()) == {(k, "cell") for k in win.keys()}
        key = win.keys()[1]
        win.row(key).ticks["cell"].setChecked(False)
        viewer._enter(rig, 1)
        viewer._enter(rig, 3)
        assert (key, "cell") not in win.ticked()
    finally:
        w.close()


def test_one_roi_defaults_are_unchanged(app, tmp_path, monkeypatch):
    rig, run_dir = _joint_window(app, tmp_path, monkeypatch, names=("R1",))
    w = rig.w
    try:
        workspace = w.step0_output["roi_dir"]
        wiring.mh._run(workspace, "other", roi_name="R1", bbox=w._rois[0]["bbox_fullres"],
                       shapes=wiring.SHAPES, pyramid=False)
        wiring.mh._index(workspace, active_segmentation_run="joint")
        viewer._enter(rig, 3)
        win = w._step3_results
        assert len(win.keys()) == 2
        active = next(k for k in win.keys() if k.startswith(str(run_dir)))
        assert win.ticked() == [(active, "cell")]
        assert win.row(active).btn_use.text() == "In use"
    finally:
        w.close()


def test_each_roi_reads_its_own_snapshot(app, tmp_path):
    import json
    import numpy as np
    import tifffile
    import zarr
    from block01.core import step3_masks
    from block01.core.regions import analysis
    from block01.ui.main_window import MainWindow

    slide = tmp_path / "slide.ome.tif"
    tifffile.imwrite(slide, np.zeros((64, 64), dtype=np.uint16))
    workspace = tmp_path / "rois" / "workspace"
    run_dir = workspace / "runs" / "segment_joint"
    run_dir.mkdir(parents=True)
    (workspace / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace"}))
    window = MainWindow()
    try:
        window._roi_slide_id = str(slide)
        window._rois = [{"name": "A", "bbox_fullres": [0, 10, 0, 10]},
                        {"name": "B", "bbox_fullres": [20, 30, 0, 10]}]
        records = []
        for roi in window._rois:
            name = roi["name"]
            mask = run_dir / (name + ".zarr")
            zarr.open(str(mask), mode="w", shape=(10, 10), chunks=(10, 10), dtype="u4")[:] = 1
            y0, y1, x0, x1 = roi["bbox_fullres"]
            polygon = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
            snap = {"snapshot_version": analysis.SNAPSHOT_VERSION, "mode": "cores", "slide_id": str(slide),
                    "parent": {"bbox_fullres": roi["bbox_fullres"], "polygon_fullres": None},
                    "map_sheet": None, "cores": [], "exclusions": [], "seg_channels": [], "policies": {},
                    "display_cores": [{"uid": name, "polygons": [polygon], "name": name, "run": True}]}
            snap["identity"] = analysis.identity(snap)
            (run_dir / (name + ".json")).write_text(json.dumps(snap))
            records.append({"roi_name": name, "bbox_fullres": roi["bbox_fullres"],
                            "region_id": window._roi_id(roi), "regions_snapshot": name + ".json",
                            "paths": {"mask_zarr": str(mask)}, "layout": "cores"})
        (run_dir / "segmentation_meta.json").write_text(json.dumps({"mode": "roi", "run_id": "joint",
            "method": "cellpose_wholecell_fusion", "rois": records}))
        (run_dir / ".done").write_text("{}")
        entries = step3_masks.entries([step3_masks.load_run(str(run_dir))])
        window._step3_entries = {entry.key: entry for entry in entries}
        window._step3_mask_key = entries[0].key
        window._step3_core_run_dir = str(run_dir)
        window._step3_mask_roi_dir = str(workspace)
        items = window._step3_core_items()
        assert [item["label"] for item in items] == ["A", "B"]
        assert [item["clip"] for item in items] == [[(0, 0), (10, 0), (10, 10), (0, 10)],
                                                   [(0, 20), (10, 20), (10, 30), (0, 30)]]
    finally:
        window.close()


def test_skipped_roi_hint(app, tmp_path, monkeypatch):
    from block01.qt import QtCore
    from block01.ui.step3_core_labels import CoreLabelBinding
    class Recorder:
        def core_label_stats(self): return {}
        def set_label_slots(self, slots): pass
    class Layer(QtCore.QObject):
        frameSwapped = QtCore.Signal()
        def __init__(self):
            super().__init__()
            self.core = Recorder()
        def update(self): pass
        def devicePixelRatioF(self): return 1.0
    rig, run_dir = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    binding = None
    try:
        path = run_dir / "segmentation_meta.json"
        meta = json.loads(path.read_text())
        meta["skipped_rois"] = [{"roi_name": "R2", "reason": "no input"}]
        path.write_text(json.dumps(meta))
        viewer._enter(rig, 3)
        mount = w._step3_mount
        layer = Layer()
        binding = CoreLabelBinding(controller=mount.host.stack.controller, layer=layer,
                                   level_shapes=[(2048, 2048)], tile_size=256)
        mount.label_binding = binding
        assert w._step3_mask_hint_text() == "R2 was skipped in this run: no input"
    finally:
        if binding is not None:
            binding.dispose()
        w._step3_mount.label_binding = None
        w.close()


def test_old_runs_read_as_before(app, tmp_path):
    import json
    import numpy as np
    import tifffile
    import zarr
    from block01.core import step3_masks
    from block01.core.regions import analysis
    from block01.ui.main_window import MainWindow

    slide = tmp_path / "slide.ome.tif"
    tifffile.imwrite(slide, np.zeros((64, 64), dtype=np.uint16))
    workspace = tmp_path / "rois" / "workspace"
    run_dir = workspace / "runs" / "segment_old"
    run_dir.mkdir(parents=True)
    (workspace / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace"}))
    mask = run_dir / "mask.zarr"
    zarr.open(str(mask), mode="w", shape=(10, 10), chunks=(10, 10), dtype="u4")[:] = 1
    roi = {"name": "R1", "bbox_fullres": [0, 10, 0, 10]}
    record = {"roi_name": "R1", "bbox_fullres": roi["bbox_fullres"],
              "paths": {"mask_zarr": str(mask)}}
    (run_dir / "segmentation_meta.json").write_text(json.dumps({"mode": "roi", "run_id": "old",
        "method": "cellpose_wholecell_fusion", "rois": [record]}))
    (run_dir / ".done").write_text("{}")
    snap = {"snapshot_version": analysis.SNAPSHOT_VERSION, "mode": "cores", "slide_id": str(slide),
            "parent": {"bbox_fullres": roi["bbox_fullres"], "polygon_fullres": None},
            "map_sheet": None, "cores": [], "exclusions": [], "seg_channels": [], "policies": {},
            "display_cores": [{"uid": "old", "polygons": [[[0, 0], [10, 0], [10, 10]]],
                               "name": "old core", "run": True}]}
    snap["identity"] = analysis.identity(snap)
    (run_dir / "regions_snapshot.json").write_text(json.dumps(snap))
    window = MainWindow()
    try:
        run = step3_masks.load_run(str(run_dir))
        entry = step3_masks.entries([run])[0]
        window._rois = [roi]
        window._step3_entries = {entry.key: entry}
        window._step3_mask_key = entry.key
        window._step3_core_run_dir = str(run_dir)
        window._step3_mask_roi_dir = str(workspace)
        items = window._step3_core_items()
        assert len(items) == 1 and items[0]["label"] == "old core"
        assert "clip" not in items[0]
    finally:
        window.close()


def _shared_core_label(app, tmp_path):
    import json
    import numpy as np
    import tifffile
    import zarr
    from block01.core import step3_masks
    from block01.core.regions import analysis
    from block01.ui.main_window import MainWindow

    slide = tmp_path / "slide.ome.tif"
    tifffile.imwrite(slide, np.zeros((64, 64), dtype=np.uint16))
    workspace = tmp_path / "rois" / "workspace"
    run_dir = workspace / "runs" / "segment_joint"
    run_dir.mkdir(parents=True)
    (workspace / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace"}))
    window = MainWindow()
    try:
        window._roi_slide_id = str(slide)
        window._rois = [{"name": "A", "bbox_fullres": [0, 10, 0, 10]},
                        {"name": "B", "bbox_fullres": [20, 30, 0, 10]}]
        records = []
        for roi in window._rois:
            name = roi["name"]
            mask = run_dir / (name + ".zarr")
            zarr.open(str(mask), mode="w", shape=(10, 10), chunks=(10, 10), dtype="u4")[:] = 1
            y0, y1, x0, x1 = roi["bbox_fullres"]
            polygon = [[2, 22], [8, 22], [8, 28], [2, 28]]
            snap = {"snapshot_version": analysis.SNAPSHOT_VERSION, "mode": "cores", "slide_id": str(slide),
                    "parent": {"bbox_fullres": roi["bbox_fullres"], "polygon_fullres": None},
                    "map_sheet": None, "cores": [], "exclusions": [], "seg_channels": [], "policies": {},
                    "display_cores": [{"uid": "shared", "polygons": [polygon], "name": "shared core", "run": True}]}
            snap["identity"] = analysis.identity(snap)
            (run_dir / (name + ".json")).write_text(json.dumps(snap))
            records.append({"roi_name": name, "bbox_fullres": roi["bbox_fullres"],
                            "region_id": window._roi_id(roi), "regions_snapshot": name + ".json",
                            "paths": {"mask_zarr": str(mask)}, "layout": "cores"})
        (run_dir / "segmentation_meta.json").write_text(json.dumps({"mode": "roi", "run_id": "joint",
            "method": "cellpose_wholecell_fusion", "rois": records}))
        (run_dir / ".done").write_text("{}")
        entries = step3_masks.entries([step3_masks.load_run(str(run_dir))])
        window._step3_entries = {entry.key: entry for entry in entries}
        window._step3_mask_key = entries[0].key
        window._step3_core_run_dir = str(run_dir)
        window._step3_mask_roi_dir = str(workspace)
        items = window._step3_core_items()
        assert [item.get("label") for item in items] == [None, "shared core"]
        # a run of another workspace: every record follows the current ROI
        window._step3_mask_roi_dir = str(tmp_path)
        window._active_roi = window._rois[0]
        assert {tuple(i["clip"]) for i in window._step3_core_items()} == {((0, 0), (10, 0), (10, 10), (0, 10))}
        window._step3_mask_roi_dir = str(workspace)
        # its only ROI Hidden: no name stays behind
        rid = window._roi_id(window._rois[1])
        window._disabled_region_ids.add(rid)
        hidden = window._step3_core_items()
        assert hidden and not any(i.get("label") for i in hidden)
        window._disabled_region_ids.discard(rid)
        import pyqtgraph as pg
        from block01.qt import QtCore, QtGui
        from block01.ui.regions.overlay import RegionsOverlay
        view = pg.GraphicsView()
        view.resize(600, 400)
        vb = pg.ViewBox()
        view.setCentralItem(vb)
        view.show()
        overlay = RegionsOverlay(view, vb, None, label_min_px=0)
        overlay.set_items(items)
        def picture(labels):
            pixmap = QtGui.QPixmap(600, 400)
            pixmap.fill(QtCore.Qt.transparent)
            painter = QtGui.QPainter(pixmap)
            transform = QtGui.QTransform().scale(10, 10)
            overlay._paint_shapes(painter, transform, overlay._shapes, labels=labels)
            painter.end()
            return pixmap.toImage()
        assert picture(True) != picture(False)
        view.close()
        assert [item["clip"] for item in items] == [[(0, 0), (10, 0), (10, 10), (0, 10)],
                                                   [(0, 20), (10, 20), (10, 30), (0, 30)]]
    finally:
        window.close()



def test_core_label_once(app, tmp_path):
    _shared_core_label(app, tmp_path)


def test_shared_core_keeps_one_visible_label(app, tmp_path):
    _shared_core_label(app, tmp_path)


def test_broken_snapshot_is_named(app, tmp_path):
    import json
    import numpy as np
    import tifffile
    import zarr
    from block01.core import step3_masks
    from block01.core.regions import analysis
    from block01.ui.main_window import MainWindow
    from block01.ui.step3_results_window import RowInfo

    slide = tmp_path / "slide.ome.tif"
    tifffile.imwrite(slide, np.zeros((64, 64), dtype=np.uint16))
    workspace = tmp_path / "rois" / "workspace"
    run_dir = workspace / "runs" / "segment_joint"
    run_dir.mkdir(parents=True)
    (workspace / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace"}))
    window = MainWindow()
    try:
        window._roi_slide_id = str(slide)
        window._rois = [{"name": "R1", "bbox_fullres": [0, 10, 0, 10]},
                        {"name": "R2", "bbox_fullres": [20, 30, 0, 10]}]
        records = []
        for roi in window._rois:
            name = roi["name"]
            mask = run_dir / (name + ".zarr")
            zarr.open(str(mask), mode="w", shape=(10, 10), chunks=(10, 10), dtype="u4")[:] = 1
            records.append({"roi_name": name, "bbox_fullres": roi["bbox_fullres"],
                            "region_id": window._roi_id(roi), "regions_snapshot": name + ".json",
                            "paths": {"mask_zarr": str(mask)}, "layout": "cores"})
        snap = {"snapshot_version": analysis.SNAPSHOT_VERSION, "mode": "cores", "slide_id": str(slide),
                "parent": {"bbox_fullres": [0, 10, 0, 10], "polygon_fullres": None},
                "map_sheet": None, "cores": [], "exclusions": [], "seg_channels": [], "policies": {},
                "display_cores": [{"uid": "first", "polygons": [[[0, 0], [10, 0], [10, 10]]],
                                   "name": "first", "run": True}]}
        snap["identity"] = analysis.identity(snap)
        (run_dir / "R1.json").write_text(json.dumps(snap))
        (run_dir / "R2.json").write_text("invalid JSON")
        (run_dir / "segmentation_meta.json").write_text(json.dumps({"mode": "roi", "run_id": "joint",
            "method": "cellpose_wholecell_fusion", "rois": records}))
        (run_dir / ".done").write_text("{}")
        entries = step3_masks.entries([step3_masks.load_run(str(run_dir))])
        window._step3_entries = {entry.key: entry for entry in entries}
        window._step3_mask_roi_dir = str(workspace)
        window._step3_mask_key = entries[0].key
        window._step3_core_run_dir = str(run_dir)
        window._step3_results_window()
        window._step3_results.set_rows([RowInfo(entry.key, str(run_dir), entry.roi_name)
                                         for entry in entries], entries[0].key)
        items = window._step3_core_items()
        assert [item["label"] for item in items] == ["first"]
        (run_dir / "R2.json").unlink()
        assert window._step3_row_statuses()[entries[1].key] == (
            "R2 — the run's Regions snapshot cannot be read. Re-run Step2.", True)
    finally:
        window.close()


def test_outside_status_not_said_for_own_roi(app, tmp_path):
    """A different live ROI does not make this run foreign."""
    import json
    import numpy as np
    import tifffile
    import zarr
    from block01.core import step3_masks
    from block01.ui.main_window import MainWindow
    from block01.ui.step3_results_window import RowInfo

    slide = tmp_path / "slide.ome.tif"
    tifffile.imwrite(slide, np.zeros((64, 64), dtype=np.uint16))
    workspace = tmp_path / "rois" / "workspace"
    run_dir = workspace / "runs" / "segment_joint"
    run_dir.mkdir(parents=True)
    (workspace / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace"}))
    rois = [{"name": "R1", "bbox_fullres": [0, 20, 0, 20]},
            {"name": "R2", "bbox_fullres": [30, 50, 30, 50]}]
    window = MainWindow()
    try:
        window._roi_slide_id = str(slide)
        window._rois = rois
        window._active_roi = rois[0]
        records = []
        for roi in rois:
            name = roi["name"]
            mask = run_dir / (name + ".zarr")
            zarr.open(str(mask), mode="w", shape=(20, 20), chunks=(20, 20), dtype="u4")[:] = 1
            records.append({"roi_name": name, "bbox_fullres": roi["bbox_fullres"],
                            "region_id": window._roi_id(roi), "regions_snapshot": None,
                            "paths": {"mask_zarr": str(mask)}, "layout": "grid"})
        (run_dir / "segmentation_meta.json").write_text(json.dumps({
            "mode": "roi", "run_id": "joint", "method": "cellpose_wholecell_fusion", "rois": records}))
        (run_dir / ".done").write_text("{}")
        run = step3_masks.load_run(str(run_dir))
        entries = step3_masks.entries([run])
        assert len(entries) == 2
        window._step3_entries = {entry.key: entry for entry in entries}
        window._step3_mask_roi_dir = str(workspace)
        window._step3_results_window()
        entry = entries[1]
        window._step3_results.set_rows([RowInfo(entry.key, str(run_dir), "R2")], entry.key)
        window._step3_roi_bbox = tuple(rois[0]["bbox_fullres"])
        assert window._step3_row_statuses()[entry.key] == ("", False)
        window._disabled_region_ids = {window._roi_id(rois[1])}
        assert window._step3_row_statuses()[entry.key] == ("Hidden — still included in Step4", False)
        assert window._step3_results._rows[entry.key].btn_use.toolTip() == "Step4 quantifies all ROIs of this run."
    finally:
        window.close()


def test_record_without_region_id_matches_by_name_and_bbox(app, tmp_path, monkeypatch):
    rig, run_dir = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        path = run_dir / "segmentation_meta.json"
        meta = json.loads(path.read_text())
        del meta["rois"][1]["region_id"]
        path.write_text(json.dumps(meta))
        viewer._enter(rig, 3)
        key = next(k for k in w._step3_results.keys() if w._step3_entries[k].roi_name == "R2")
        assert any(k.startswith(key) for k, _, _ in w._step3_mount.mask_slots())
    finally:
        w.close()


def test_changed_outline_is_named_and_not_drawn(app, tmp_path):
    """The row reports a frozen region whose geometry no longer exists."""
    import json
    import numpy as np
    import tifffile
    import zarr
    from block01.core import step3_masks
    from block01.ui.main_window import MainWindow
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount
    from block01.core.io_loader import OMETIFFLoader
    from block01.ui.step3_results_window import RowInfo

    slide = tmp_path / "slide.ome.tif"
    tifffile.imwrite(slide, np.zeros((2, 64, 64), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
    workspace = tmp_path / "rois" / "workspace"
    run_dir = workspace / "runs" / "segment_joint"
    run_dir.mkdir(parents=True)
    (workspace / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace"}))
    rois = [{"name": "R1", "bbox_fullres": [0, 20, 0, 20]},
            {"name": "R2", "bbox_fullres": [30, 50, 30, 50]}]
    window = MainWindow()
    try:
        window._roi_slide_id = str(slide)
        window._rois = rois
        window._active_roi = rois[0]
        window.loader = OMETIFFLoader(str(slide))
        window._step0.loader = window.loader
        window._step0.ome_path = str(slide)
        window._step0._rebuild_channel_list()
        mount = Step1WholeSlideMount(window, parent=window, camera_reason="step3", labels=True, gpu=False)
        window._step3_mount = mount
        mount.viewer.roi_sources = lambda: [{"name": r["name"], "bbox": r["bbox_fullres"], "polygon": None}
                                             for r in rois]
        assert mount.open() is not None
        records = []
        for roi in rois:
            name = roi["name"]
            mask = run_dir / (name + ".zarr")
            zarr.open(str(mask), mode="w", shape=(20, 20), chunks=(20, 20), dtype="u4")[:] = 1
            records.append({"roi_name": name, "bbox_fullres": roi["bbox_fullres"],
                            "region_id": window._roi_id(roi), "regions_snapshot": None,
                            "paths": {"mask_zarr": str(mask)}, "layout": "grid"})
        (run_dir / "segmentation_meta.json").write_text(json.dumps({
            "mode": "roi", "run_id": "joint", "method": "cellpose_wholecell_fusion", "rois": records}))
        (run_dir / ".done").write_text("{}")
        run = step3_masks.load_run(str(run_dir))
        entries = step3_masks.entries([run])
        assert len(entries) == 2
        window._step3_entries = {entry.key: entry for entry in entries}
        window._step3_mask_roi_dir = str(workspace)
        window._step3_results_window()
        entry = entries[1]
        window._step3_results.set_rows([RowInfo(e.key, str(run_dir), e.roi_name) for e in entries], entry.key)
        for e in entries:
            window._step3_results.tick_default(e.key)
        window._step3_apply_masks()
        assert any(k.startswith(entry.key) for k, _, _ in mount.mask_slots())
        rois[1]["bbox_fullres"] = [31, 51, 30, 50]
        window._step3_apply_masks()
        assert not any(k.startswith(entry.key) for k, _, _ in mount.mask_slots())
        assert window._step3_row_statuses()[entry.key] == (
            "R2 — its outline has changed since this run.", True)
    finally:
        window.close()


def test_slots_carry_their_group(app, tmp_path, monkeypatch):
    import numpy as np
    from block01.qt import QtCore
    from block01.ui.step3_core_labels import CoreLabelBinding
    from block01.ui.step1_core_labels import CoreLabelSurface
    from block01.ui.step1_display_types import LabelLayer, LabelPlane, LabelSnapshot

    class Recorder:
        def __init__(self):
            self.slots = []
            self.labels = []
        def set_label_slots(self, slots): self.slots = slots
        def set_label_slot_style(self, *args): pass
        def core_label_stats(self): return {}
        def labels_missing(self, ids): return ids
        def set_labels(self, labels): self.labels = labels

    class Layer(QtCore.QObject, CoreLabelSurface):
        frameSwapped = QtCore.Signal()
        def __init__(self):
            super().__init__()
            self.core = Recorder()
            self._init_labels(True)
        def devicePixelRatioF(self): return 1.0
        def update(self): pass

    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    binding = None
    try:
        viewer._enter(rig, 3)
        mount = w._step3_mount
        def install():
            layer = Layer()
            b = CoreLabelBinding(controller=mount.host.stack.controller, layer=layer,
                                 level_shapes=[(2048, 2048)], tile_size=256)
            mount.label_binding = b
            w._step3_apply_masks()
            return b, layer
        binding, layer = install()
        assert {desc["group"] for _, desc, _ in layer.core.slots} == {0, 1, 2}
        key = next(k for k in binding.slot_groups if "R2" in k)
        plane = LabelPlane("p", (0, 2, 0, 2), np.ones((2, 2), dtype="u4"))
        layer._label_snapshot = LabelSnapshot((LabelLayer(key, (plane,)),))
        layer._send_labels()
        assert layer.core.labels[0][6] == binding.slot_groups[key]
        binding.dispose()
        mount.label_binding = None
        w._step3_roi_strip.visibility_changed.emit(1, False)
        viewer._pump(10)
        binding, layer = install()
        assert len(layer.core.slots) == 2
        assert all("R2" not in key for key in binding.slot_groups)
        assert all("group" in desc for _, desc, _ in layer.core.slots)
    finally:
        if binding is not None:
            binding.dispose()
        w._step3_mount.label_binding = None
        w.close()


def test_foreign_record_uses_the_current_roi(app, tmp_path, monkeypatch):
    _foreign_follows_chosen(app, tmp_path, monkeypatch, False)


def test_fallback_draws_only_the_current_roi(app, tmp_path, monkeypatch):
    _runtime_fallback(app, tmp_path, monkeypatch)


def test_first_entry_all_hidden_lists_results_then_ticks_on_show(app, tmp_path, monkeypatch):
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        for i in range(len(w._rois)):
            w._roi_strip.visibility_changed.emit(i, False)
        viewer._enter(rig, 3)
        assert len(w._step3_results.keys()) == 3
        assert not w._step3_results.ticked()
        assert w._step3_mount.host.stack is None
        w._step3_roi_strip.visibility_changed.emit(1, True)
        viewer._pump(20)
        assert len(w._step3_results.ticked()) == 3
    finally:
        w.close()


def test_legacy_bbox_from_its_own_meta_file(app, tmp_path, monkeypatch):
    rig, run_dir = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        path = run_dir / 'segmentation_meta.json'
        meta = json.loads(path.read_text())
        record = meta['rois'][1]
        bbox = record.pop('bbox_fullres')
        record.pop('region_id')
        (run_dir / 'segmentation_meta_R2.json').write_text(json.dumps({'bbox': bbox}))
        path.write_text(json.dumps(meta))
        viewer._enter(rig, 3)
        key = next(k for k in w._step3_results.keys() if w._step3_entries[k].roi_name == 'R2')
        assert any(slot.startswith(key) for slot, _, _ in w._step3_mount.mask_slots())
        assert 'outline has changed' not in w._step3_row_statuses()[key][0]
    finally:
        w.close()


def test_joint_run_loaded_into_one_roi_workspace_reads_as_today(app, tmp_path, monkeypatch):
    from block01.core.regions import analysis
    rig, run_dir = _joint_window(app, tmp_path, monkeypatch, names=('R1',))
    w = rig.w
    try:
        path = run_dir / 'segmentation_meta.json'
        meta = json.loads(path.read_text())
        meta['rois'][0]['regions_snapshot'] = 'roi_snapshot.json'
        other = dict(meta['rois'][0], roi_name='R2', bbox_fullres=[400, 600, 100, 300])
        meta['rois'].append(other)
        meta['skipped_rois'] = [{'roi_name': 'R2', 'reason': 'test'}]
        path.write_text(json.dumps(meta))
        reads = []
        original = analysis.load_snapshot
        def load(path):
            reads.append(str(path))
            return original(path)
        monkeypatch.setattr(analysis, 'load_snapshot', load)
        viewer._enter(rig, 3)
        assert not any(p.endswith('roi_snapshot.json') for p in reads)
        assert 'skipped in this run' not in w._step3_mask_hint_text()
    finally:
        w.close()


def _foreign_follows_chosen(app, tmp_path, monkeypatch, matching):
    from block01.qt import QtCore
    from block01.ui.step3_core_labels import CoreLabelBinding
    from block01.core import step3_masks
    class Recorder:
        def set_label_slots(self, slots): pass
        def set_label_slot_style(self, *args): pass
        def core_label_stats(self): return {}
    class Layer(QtCore.QObject):
        frameSwapped = QtCore.Signal()
        def __init__(self):
            super().__init__()
            self.core = Recorder()
        def update(self): pass
        def devicePixelRatioF(self): return 1.0
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    binding = None
    try:
        viewer._enter(rig, 3)
        foreign_dir = wiring.mh._workspace(tmp_path / 'foreign')
        foreign = wiring.mh._run(foreign_dir, 'foreign', roi_name='Elsewhere',
                                 bbox=w._rois[1]["bbox_fullres"] if matching else wiring.BBOX,
                                 shapes=wiring.SHAPES, pyramid=False)
        if matching:
            path = Path(foreign.dir) / 'segmentation_meta.json'
            meta = json.loads(path.read_text())
            record = meta['rois'][0]
            record['roi_name'] = w._rois[1]['name']
            record['bbox_fullres'] = w._rois[1]['bbox_fullres']
            record['region_id'] = w._roi_id(w._rois[1])
            path.write_text(json.dumps(meta))
        monkeypatch.setattr(w, '_step3_pick_run_folder', lambda: foreign.dir)
        monkeypatch.setattr(step3_masks, 'same_slide', lambda *_: True)
        mount = w._step3_mount
        binding = CoreLabelBinding(controller=mount.host.stack.controller, layer=Layer(),
                                   level_shapes=[(2048, 2048)], tile_size=256)
        mount.label_binding = binding
        w._step3_results.load_requested.emit()
        key = next(k for k in w._step3_results.keys() if k.startswith(foreign.dir))
        slot = next(k for k in binding.slot_groups if k.startswith(key))
        assert binding.slot_groups[slot] == 0
        w._step3_roi_strip.chosen.emit(1)
        assert binding.slot_groups[slot] == 1
    finally:
        if binding is not None:
            binding.dispose()
        w._step3_mount.label_binding = None
        w.close()


def test_foreign_record_follows_the_chosen_roi(app, tmp_path, monkeypatch):
    _foreign_follows_chosen(app, tmp_path, monkeypatch, False)


def test_foreign_record_with_matching_geometry_stays_foreign(app, tmp_path, monkeypatch):
    _foreign_follows_chosen(app, tmp_path, monkeypatch, True)


@pytest.mark.parametrize('full_slide', [False, True])
def test_full_slide_has_no_strip_and_reads_files_once(app, tmp_path, monkeypatch, full_slide):
    from block01.core import step3_masks
    from block01.core.regions import analysis
    rig, run_dir = _joint_window(app, tmp_path, monkeypatch, names=('R1',))
    w = rig.w
    try:
        if full_slide:
            w._rois = []
            w._active_roi = None
            w._refresh_roi_strip()
        (run_dir / 'regions_snapshot.json').write_text('{}')
        viewer._enter(rig, 3)
        assert w._step3_roi_strip.isHidden() == full_slide
        calls = []
        original = analysis.load_snapshot
        def load(path):
            calls.append(str(path))
            return original(path)
        monkeypatch.setattr(analysis, 'load_snapshot', load)
        monkeypatch.setattr(w, '_step3_pick_run_folder', lambda: str(run_dir))
        monkeypatch.setattr(step3_masks, 'same_slide', lambda *_: True)
        w._step3_results.load_requested.emit()
        assert len(calls) == 2
    finally:
        w.close()


def _runtime_fallback(app, tmp_path, monkeypatch, same_bbox=False, follow=False):
    from block01.qt import QtCore
    from block01.ui.step1_core_binding import Step1CoreBinding
    from block01.ui.step3_core_labels import CoreLabelBinding
    class Recorder:
        def set_label_slots(self, slots): pass
        def set_label_slot_style(self, *args): pass
        def core_label_stats(self): return {}
    class Layer(QtCore.QObject):
        frameSwapped = QtCore.Signal()
        def __init__(self):
            super().__init__()
            self.core = Recorder()
        def update(self): pass
        def devicePixelRatioF(self): return 1.0
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    binding = None
    try:
        viewer._enter(rig, 3)
        mount = w._step3_mount
        w._step3_roi_strip.chosen.emit(1)
        provider = mount.host.stack.provider
        assert getattr(provider, '_roi_sources', None)
        fake_gpu = Step1CoreBinding.__new__(Step1CoreBinding)
        QtCore.QObject.__init__(fake_gpu)
        fake_gpu._roi_tables = None
        mount.gpu_binding = fake_gpu
        mount._gpu_wanted = True
        mount._rust_wanted = True
        mount._rust_refused = ''
        monkeypatch.setattr(mount, '_adopt_label_sources', lambda: None)
        def stop(**kwargs):
            mount.gpu_binding = None
            mount.label_binding = None
        monkeypatch.setattr(mount, '_stop_gpu_backend', stop)
        def start(stack):
            nonlocal binding
            if follow and getattr(stack.provider, '_roi_tables', None):
                return False
            if follow:
                mount.gpu_binding = fake_gpu
            binding = CoreLabelBinding(controller=stack.controller, layer=Layer(),
                                       level_shapes=[(2048, 2048)], tile_size=256)
            mount.label_binding = binding
            mount.mask_status_changed.emit()
            return True
        monkeypatch.setattr(mount, '_start_rust_backend', start)
        def activate():
            if follow and getattr(mount.host.stack.provider, '_roi_tables', None):
                mount.gpu_binding = None
                mount._start_gpu_backend(mount.host.stack)
        monkeypatch.setattr(mount, 'activate', activate)
        calls = []
        original = w._step3_sync_whole_slide_source
        def sync(reason='handoff'):
            calls.append(reason)
            return original(reason)
        monkeypatch.setattr(w, '_step3_sync_whole_slide_source', sync)
        if same_bbox:                       # two triangles of one rectangle differ by name only
            provider.source_table._roi_bbox = tuple(w._rois[1]['bbox_fullres'])
            assert provider.source_table._roi_name == 'R1'
        assert mount._rust_unsupported('GL error')
        viewer._pump(20)
        assert calls.count('fallback') == 1
        assert {w._step3_entries[k.partition('\x1e')[0]].roi_name
                for k, _, _ in mount.mask_slots()} == {'R2'}
        viewer._pump(20)
        assert calls.count('fallback') == 1
        if follow:
            if getattr(mount.host.stack.provider, '_roi_tables', None):
                mount.gpu_binding = None
                assert mount._start_gpu_backend(mount.host.stack)
            w._step3_roi_strip.chosen.emit(0)
            viewer._pump(20)
            assert w._active_roi['name'] == 'R1'
            assert not getattr(mount.host.stack.provider, '_roi_sources', None)
            assert mount.host.stack.provider.source_table._roi_name == 'R1'
            w._step3_roi_strip.visibility_changed.emit(1, False)
            viewer._pump(20)
            assert mount.host.stack.provider.source_table._roi_name == 'R1'
            w._step3_roi_strip.visibility_changed.emit(1, True)
            w._step3_roi_strip.chosen.emit(1)
            w._step3_roi_strip.visibility_changed.emit(0, False)
            w._step3_roi_strip.visibility_changed.emit(2, False)
            viewer._pump(20)
            assert mount.host.stack.provider.source_table._roi_name == 'R2'
            w._step3_roi_strip.visibility_changed.emit(0, True)
            viewer._pump(20)
            w._step3_roi_strip.chosen.emit(0)
            w._step3_roi_strip.visibility_changed.emit(1, False)
            viewer._pump(20)
            assert mount.host.stack.provider.source_table._roi_name == 'R1'
    finally:
        if binding is not None:
            binding.dispose()
        w._step3_mount.label_binding = None
        w._step3_mount.gpu_binding = None
        w.close()


@pytest.mark.parametrize("same_bbox", [False, True])
def test_runtime_fallback_shows_the_current_roi_once(app, tmp_path, monkeypatch, same_bbox):
    _runtime_fallback(app, tmp_path, monkeypatch, same_bbox)


@pytest.mark.parametrize("names, index", [(("R1",), 0), (("R1", "R2", "R3"), 1), (("R1", "R2", "R3"), 0)])
def test_each_visibility_change_reads_the_outlines_once(app, tmp_path, monkeypatch, names, index):
    rig, _ = _joint_window(app, tmp_path, monkeypatch, names=names)
    w = rig.w
    try:
        viewer._enter(rig, 3)
        viewer._pump(20)
        calls = []
        original = w._refresh_core_outlines
        monkeypatch.setattr(w, "_refresh_core_outlines",
                            lambda which: (calls.append(which), original(which))[1])
        for shown in (False, True):
            calls.clear()
            w._step3_roi_strip.visibility_changed.emit(index, shown)
            viewer._pump(20)
            assert calls.count("step3") == 1, (shown, calls)
    finally:
        w.close()


def test_group_capacity_keeps_the_binding_and_reports_once(monkeypatch):
    from types import SimpleNamespace
    from block01.ui import step1_core_binding as module
    from block01.ui.step1_core_binding import Step1CoreBinding
    monkeypatch.setattr(module, 'raw_provider_of', lambda provider: None)
    monkeypatch.setattr(Step1CoreBinding, '_connect_controller', lambda self: None)
    provider = SimpleNamespace(_roi_tables=[object(), object()], level_shape=lambda _: (10, 10))
    layer = SimpleNamespace(last_report={})
    errors, changes = [], []
    binding = Step1CoreBinding(stack=SimpleNamespace(provider=provider, controller=None),
        layer=layer, core=SimpleNamespace(stats=lambda: {}), channel_names=[],
        build_display_snapshot=lambda: None, build_viewport_snapshot=lambda: None,
        on_unsupported=errors.append)
    binding.on_status_changed = lambda: changes.append(1)
    layer.on_capacity()
    layer.on_capacity()
    assert not errors
    assert changes == [1]
    assert 'GPU blocks' in binding.stats()['last_error']


def test_fallback_follows_a_newly_chosen_roi(app, tmp_path, monkeypatch):
    _runtime_fallback(app, tmp_path, monkeypatch, follow=True)


def test_fallback_same_bbox_rois_rebind(app, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from block01.ui.step1_viewer_binding import Step1ViewerBinding
    from block01.viewer.step1_source import Step1SourceTable
    bbox = (0, 100, 0, 100)
    table = Step1SourceTable(roi_name='A', roi_bbox=bbox)
    binding = SimpleNamespace(_single_roi_fallback=True,
        host=SimpleNamespace(stack=SimpleNamespace(provider=SimpleNamespace(source_table=table))),
        _token=SimpleNamespace(corrected_artifact=table.identity_token()))
    assert not Step1ViewerBinding._source_moved(binding, roi_name='A', roi_bbox=bbox)
    assert Step1ViewerBinding._source_moved(binding, roi_name='B', roi_bbox=bbox)


def test_outside_notice_uses_shown_rois():
    from types import SimpleNamespace
    from block01.ui.step1_viewer_host import STATUS_OUTSIDE_ROI
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount
    class Rect:
        def x(self): return 0
        def y(self): return 0
        def width(self): return 10
        def height(self): return 10
    rois = [dict(bbox=(0, 10, 0, 10), visible=False), dict(bbox=(20, 30, 20, 30), visible=True)]
    provider = SimpleNamespace(_roi_sources=rois)
    stack = SimpleNamespace(provider=provider, view=SimpleNamespace(view_box=SimpleNamespace(viewRect=Rect)))
    mount = SimpleNamespace(host=SimpleNamespace(status='', stack=stack, missing_notice=[]),
        gpu_binding=SimpleNamespace(_roi_tables=[1, 2]), viewer=SimpleNamespace(roi_sources=lambda: rois),
        _groups_notice='', _missing_windows=[], _gpu_refusals=lambda: '')
    assert STATUS_OUTSIDE_ROI in Step1WholeSlideMount.notice(mount)
    rois[0]['visible'] = True
    assert STATUS_OUTSIDE_ROI not in Step1WholeSlideMount.notice(mount)
    refreshed = []
    mount._keep_camera_unless_resizing = mount.publish_view_rect = lambda: None
    mount._refresh_notice = lambda: refreshed.append(True)
    Step1WholeSlideMount._on_range_changed(mount)
    assert refreshed == [True]


def test_cpu_fallback_keeps_following_the_roi(app, tmp_path, monkeypatch):
    rig, _ = _joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        viewer._enter(rig, 3)
        mount = w._step3_mount
        mount._gpu_wanted = mount._rust_wanted = True
        monkeypatch.setattr(mount, '_start_rust_backend', lambda stack: False)
        monkeypatch.setattr(mount, '_build_gpu_layer', lambda stack: None)
        assert not mount._start_gpu_backend(mount.host.stack)
        assert mount.viewer._single_roi_fallback
        for index in (1, 2, 0):
            w._step3_roi_strip.chosen.emit(index)
            viewer._pump(10)
            provider = mount.host.stack.provider
            assert provider.source_table._roi_name == w._rois[index]['name']
            assert not getattr(provider, '_roi_sources', None)
        assert mount._groups_notice
    finally:
        w.close()


def test_toggle_reaches_the_picture(app, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from block01.ui.step1_core_binding import Step1CoreBinding
    for name in ('information', 'critical', 'warning'):
        monkeypatch.setattr(QtWidgets.QMessageBox, name, staticmethod(lambda *args, **kwargs: None))
    rig, _ = _joint_window(app, tmp_path, monkeypatch, names=('A', 'B'))
    w = rig.w
    try:
        viewer._enter(rig, 3)
        mount = w._step3_mount
        calls = []
        core = SimpleNamespace(set_group_visible=lambda i, shown: calls.append((i, shown)))
        binding = SimpleNamespace(_roi_tables=[1, 2], core=core, layer=SimpleNamespace(update=lambda: None))
        def set_visibility():
            return Step1CoreBinding.set_group_visibility(binding, mount.viewer.roi_sources())
        monkeypatch.setattr(mount, 'set_group_visibility', set_visibility)
        from block01.ui import roi_strip
        class Menu(QtWidgets.QMenu):
            def exec(self, pos):
                self.actions()[0].trigger()
        monkeypatch.setattr(roi_strip, 'QMenu', Menu)
        strip = w._step3_roi_strip
        def toggle(i):
            calls.clear()
            strip._show_visibility_menu(i, strip.mapToGlobal(strip.rect().center()))
            viewer._pump(10)
        toggle(0)
        assert calls[-2:] == [(0, False), (1, True)]
        toggle(1)
        toggle(0)
        assert calls[-2:] == [(0, True), (1, False)]
    finally:
        w.close()
