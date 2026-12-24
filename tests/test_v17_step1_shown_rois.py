"""Checks for the shared ROI display behavior."""

import os

from block01.qt import QtWidgets
from block01.ui.roi_strip import RoiStrip

# The offscreen fixture module supplies a default at import time. Preserve
# the caller's choice so GPU subprocesses can use the real display.
_qt_platform = os.environ.get("QT_QPA_PLATFORM")
import test_step3_viewer as viewer
if _qt_platform is None:
    os.environ.pop("QT_QPA_PLATFORM", None)
else:
    os.environ["QT_QPA_PLATFORM"] = _qt_platform
from test_v17_step3_multiroi_pixels import _GPU, _prepare_two_rois, _run_action, multiroi_project
import json
import subprocess
import sys
import numpy as np
import pytest


@_GPU
@pytest.mark.parametrize("mode", ["overlay", "fusion"])
@pytest.mark.parametrize("corrected", [False, True])
def test_step1_equals_step3(multiroi_project, tmp_path, mode, corrected):
    root, store, rois = _prepare_two_rois(multiroi_project)
    output = tmp_path / "pictures.npz"
    script = r'''
import json, os, sys
import numpy as np
sys.path.insert(0, os.path.join(os.getcwd(), "scripts"))
import sraw_rig
import conftest
from block01.ui.main_window import MainWindow
from block01.ui.step1_viewer_mount import LEGACY_FUSION
cfg = json.loads(sys.argv[1])
shots = []
for labels in (False, True):
    roi = cfg["rois"][0]
    decisions = {"a": "original", "b": "cucim" if cfg["corrected"] else "original", "d": "original", "f": "original"}
    rig = sraw_rig.open_rig("rust", cfg["slide"], channels=["a", "b", "d", "f"], roi=roi["bbox"], polygon=roi["polygon"], decisions=decisions, zarr=cfg["store"], size=700, labels=labels)
    rig.window._rois = [{"name": r["name"], "bbox_fullres": r["bbox"], "polygon_fullres": r["polygon"]} for r in cfg["rois"]]
    rig.window._disabled_region_ids = set()
    rig.window._roi_id = lambda r: r["name"]
    mount = rig.mount
    mount.viewer.roi_sources = lambda: MainWindow._viewer_roi_sources(rig.window)
    mount._gpu_source_changed("test")
    if cfg["mode"] == "fusion":
        mount.set_mode(LEGACY_FUSION)
    mount.host.stack.view.view_box.setRange(xRange=(0, 5000), yRange=(0, 6000), padding=0)
    shot, ok = sraw_rig.stable(rig, timeout=45)
    assert ok and shot is not None
    assert np.any(shot[..., :3])
    shots.append(shot.copy())
    mount.close()
np.savez(cfg["output"], step1=shots[0], step3=shots[1])
os._exit(0)
'''
    cfg = {"slide": str(root / "slide.ome.tif"), "store": store, "rois": rois,
           "mode": mode, "corrected": corrected, "output": str(output)}
    proc = subprocess.run([sys.executable, "-c", script, json.dumps(cfg)],
                          capture_output=True, text=True, timeout=200, env=dict(os.environ))
    assert proc.returncode == 0, proc.stdout[-2000:] + proc.stderr[-4000:]
    with np.load(output) as shots:
        assert np.array_equal(shots["step1"], shots["step3"])


_REAL_WINDOW = r"""
import importlib.util, json, os, sys, time
from pathlib import Path
import numpy as np, tifffile
ROOT, base = Path(sys.argv[1]), Path(sys.argv[2])
spec = importlib.util.spec_from_file_location("block01", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
module = importlib.util.module_from_spec(spec); sys.modules["block01"] = module; spec.loader.exec_module(module)
from block01.qt import QtWidgets
from block01.core.io_loader import OMETIFFLoader
from block01.ui.main_window import MainWindow
from block01.viewer import step1_source
N = 1600
yy, xx = np.indices((N, N))
image = np.stack([80 + (xx // 7 + yy // 5) % 120, 60 + (xx // 11 + yy // 3) % 150]).astype("uint8")
slide = base / "synthetic.ome.tif"
with tifffile.TiffWriter(slide, ome=True) as tif:
    tif.write(image, tile=(256, 256), metadata={"axes": "CYX", "Channel": {"Name": ["DAPI", "CD3"]}})
ws = base / "project" / "rois" / "workspace"; ws.mkdir(parents=True)
(ws / "roi_manifest.json").write_text(json.dumps({"roi_id": "workspace", "display_name": "Synthetic"}))
(base / "project" / "project_manifest.json").write_text("{}")
app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
w = MainWindow(); w.loader = OMETIFFLoader(str(slide)); s0 = w._step0
s0.loader = w.loader; s0.ome_path = str(slide); s0.nucleus_channel = "DAPI"; s0._rebuild_channel_list()
w.config.set_channels(w.loader.channel_names())
w.config.load_panel({"markers": {"CD3": 1.0}}, "DAPI"); w.config.set_nucleus("DAPI", 1.0)
w._roi_slide_id = str(slide)
boxes = [[150, 750, 100, 620], [120, 820, 760, 1500], [950, 1480, 420, 1200]]
w._rois = [{"name": f"R{i+1}", "bbox_fullres": b, "color": "#61afef",
            "polygon_fullres": [[b[2], b[0]], [b[3], b[0]], [b[3], b[1]], [b[2], b[1]]]} for i, b in enumerate(boxes)]
w._active_roi = w._rois[0]
s0._roi_model.adopt(rois=w._rois, patches=[], full_wsi_mode=False)
w._refresh_roi_strip(); w._sync_step0_roi_blocks()
w.step0_output = {"roi_dir": str(ws), "output_dir": str(base / "project"), "step1_dir": str(ws), "channel_remap_config_hash": "x"}
# One core and one exclusion crossing R1 and R2, as the last Regions Save would give them.
poly = [(500, 300), (900, 300), (900, 600), (500, 600)]
w._regions_files_present = lambda: True
w._regions_ids = lambda: (str(base), str(slide), "slide")
w._compute_step1_core_items = lambda pd, sid, parents: [[{"id": "core", "label": "7", "polygon": poly, "color": "#00ff00"}] for _ in parents]
w._saved_exclusion_items = lambda: [{"id": "excl", "polygon": poly, "color": "#ff0000"}]
def settle(rounds=60):
    for _ in range(rounds):
        app.processEvents(); time.sleep(.01)
w.resize(1200, 900)
w._stack.setCurrentIndex(1)
for page in [w._stack.widget(i) for i in range(w._stack.count()) if w._stack.widget(i) is not w._stack.currentWidget()]:
    page.hide(); page.setParent(None)
w._set_step_active(1); w.show()
assert w._step1_follow_step(1)
mount = w._step1_mount
def whole():
    mount.host.stack.view.view_box.setRange(xRange=(0, N), yRange=(0, N), padding=.02); settle()
def picture():
    img = mount.gpu_layer.grabFramebuffer(); img = img.convertToFormat(img.Format.Format_RGB32)
    return np.frombuffer(img.constBits(), "u1").reshape(img.height(), img.bytesPerLine() // 4, 4)[:, :img.width(), :3].copy()
def areas(pic):
    (x0, x1), (y0, y1) = mount.host.stack.view.view_box.viewRange()
    h, width = pic.shape[:2]; out = []
    for b in boxes:
        r = [int((b[0] - y0) / (y1 - y0) * h) + 3, int((b[1] - y0) / (y1 - y0) * h) - 3,
             int((b[2] - x0) / (x1 - x0) * width) + 3, int((b[3] - x0) / (x1 - x0) * width) - 3]
        out.append(pic[r[0]:r[1], r[2]:r[3]])
    return out
def lit(pic):
    return [bool((a.max(axis=-1) > 0).mean() > .5) for a in areas(pic)]
def drawn(which):
    w._refresh_core_outlines("step1")
    items = (w._step1_display_core_items() if which == "core" else w._step1_exclusion_items())
    return sorted(int(i["clip"][0][0]) for i in items)
whole()
assert mount.gpu_binding is not None, "this test needs the real viewer"
core, stack = mount.gpu_binding.core, mount.host.stack
first = picture()
assert lit(first) == [True, True, True], [(a.shape, float((a.max(axis=-1) > 0).mean())) for a in areas(first)]
assert drawn("core") == drawn("excl") == [100, 420, 760]
# A click moves the camera only: same stack and core, no source table opened.
made = []
original = step1_source.Step1SourceTable.__init__
step1_source.Step1SourceTable.__init__ = lambda self, *a, **k: (made.append(k.get("roi_name")), original(self, *a, **k))[1]
for index in (1, 1, 0):
    w._roi_strip.buttons[index].click(); settle(20)
    b = boxes[index]; cx, cy = mount.current_camera()[:2]
    assert abs(cx - (b[2] + b[3]) / 2) < 3 and abs(cy - (b[0] + b[1]) / 2) < 3, (index, cx, cy)
    assert w._active_roi is w._rois[index]
assert mount.host.stack is stack and mount.gpu_binding.core is core and not made, made
# Hide / Show redraws: no read, no upload, the other ROIs byte for byte.
whole(); assert np.array_equal(picture(), first)
before = core.stats()
w._roi_strip.visibility_changed.emit(1, False); settle()
hidden = picture()
assert lit(hidden) == [True, False, True] and not areas(hidden)[1].any()
assert np.array_equal(areas(hidden)[0], areas(first)[0]) and np.array_equal(areas(hidden)[2], areas(first)[2])
assert drawn("core") == drawn("excl") == [100, 420]
w._roi_strip.visibility_changed.emit(1, True); settle()
assert np.array_equal(picture(), first)
after = core.stats()
assert (after["reads"], after["gpu_uploads"]) == (before["reads"], before["gpu_uploads"])
# Hide all: a black slot; Show another one: only that one, picture and outlines.
for index in (1, 0, 2):
    w._roi_strip.visibility_changed.emit(index, False); settle(10)
notice = w._step1_black_notice
assert not notice.isVisible() and mount.host.isVisible() and mount._black_cover.isVisible() and w._active_roi is None
shot = mount._black_cover.grab().toImage(); point = shot.pixelColor(shot.width() // 2, shot.height() // 2)
assert (point.red(), point.green(), point.blue()) == (0, 0, 0)
w._roi_strip.visibility_changed.emit(1, True); settle()
assert mount.host.isVisible() and not mount._black_cover.isVisible() and mount.host.stack is stack
whole(); only = picture()
assert lit(only) == [False, True, False], lit(only)
assert np.array_equal(areas(only)[1], areas(first)[1])
assert drawn("core") == drawn("excl") == [760]
# Step3 shows the same picture for the same state.
for index in (0, 2):
    w._roi_strip.visibility_changed.emit(index, True)
settle(); whole(); assert np.array_equal(picture(), first)
print("REAL WINDOW OK", flush=True)
os._exit(0)
"""


@_GPU
def test_step1_real_window_click_hide_show(tmp_path):
    from pathlib import Path
    proc = subprocess.run([sys.executable, "-c", _REAL_WINDOW, str(Path(__file__).resolve().parents[1]), str(tmp_path)],
                          capture_output=True, text=True, timeout=120, env=dict(os.environ))
    assert "REAL WINDOW OK" in proc.stdout, proc.stdout[-2000:] + proc.stderr[-4000:]


def test_step0_strip_ignores_the_current_roi():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    strip = RoiStrip()
    strip.rebuild([{"name": "A"}], [True], 0)
    chosen = []
    strip.chosen.connect(chosen.append)
    strip.buttons[0].click()
    strip.menu_actions[0].trigger()
    assert chosen == []
    assert app is not None


def test_ahead_source_and_all_hidden_gate(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        rois = [{"name": "A", "bbox_fullres": [0, 10, 0, 10]},
                {"name": "B", "bbox_fullres": [20, 30, 20, 30]}]
        w._rois = rois
        w._disabled_region_ids = set()
        mount = w._step1_whole_slide()
        assert [r["name"] for r in mount.viewer.roi_sources()] == ["A", "B"]
        w._current_step = 0
        w._disabled_region_ids = {w._roi_id(r) for r in rois}
        assert w._step1_ahead_gate() == ("all ROIs hidden", False)
    finally:
        w.close()


def test_ahead_prepares_all_rois(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        rois = [{"name": "A", "bbox_fullres": [512, 800, 512, 800]},
                {"name": "B", "bbox_fullres": [1000, 1300, 1000, 1300]}]
        w._rois = rois
        w._active_roi = rois[0]
        w._roi_slide_id = "synthetic"
        w._disabled_region_ids = set()
        monkeypatch.setattr(w, "_step1_ahead_build_wait", lambda: 0.0)
        monkeypatch.setattr(w, "_step1_ahead_next", lambda ms: None)
        w._step1_ahead_piece()
        mount = w._step1_mount
        stack = mount.host.stack
        assert stack is not None
        assert [r["name"] for r in stack.provider._roi_sources] == ["A", "B"]
        # The CPU-only fixture cannot create the real GPU backend; retain the
        # already-opened stack while exercising the ahead-to-entry handoff.
        monkeypatch.setattr(mount, "_start_gpu_backend", lambda _stack: True)
        viewer._enter(rig, 1)
        assert mount.host.stack is stack
    finally:
        w.close()


def test_step1_click_moves_the_camera_without_rebuild(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        rois = [{"name": "A", "bbox_fullres": [512, 800, 512, 800]},
                {"name": "B", "bbox_fullres": [1000, 1300, 1000, 1300]}]
        w._rois = rois
        w._active_roi = rois[0]
        w._roi_slide_id = "synthetic"
        w._disabled_region_ids = set()
        w._refresh_roi_strip()
        viewer._enter(rig, 1)
        mount = w._step1_mount
        stack = mount.host.stack
        assert stack is not None
        calls = []
        original = mount.jump_to_point
        def jump(*args):
            calls.append(args)
            return original(*args)
        monkeypatch.setattr(mount, "jump_to_point", jump)
        w._roi_strip.buttons[0].click()
        assert calls[-1] == (656, 656, 288)
        assert mount.current_camera()[:2] == pytest.approx((656, 656))
        w._roi_strip.buttons[1].click()
        assert calls[-1] == (1150, 1150, 300)
        assert mount.current_camera()[:2] == pytest.approx((1150, 1150))
        w._roi_strip.menu_actions[1].trigger()
        assert calls[-1] == (1150, 1150, 300) and len(calls) == 3
        assert mount.host.stack is stack
        w._toggle_roi(1, False)
        assert w._active_roi is rois[0]
        assert mount.current_camera()[:2] == pytest.approx((1150, 1150))   # a Hide moves nothing
        assert mount.host.stack is stack
    finally:
        w.close()


def test_visibility_is_shared_between_steps(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        rois = [{"name": "A", "bbox_fullres": [512, 800, 512, 800]},
                {"name": "B", "bbox_fullres": [1000, 1300, 1000, 1300]}]
        w._roi_slide_id = "synthetic"
        w._rois = rois
        w._active_roi = rois[0]
        w._step0._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w._refresh_roi_strip()
        w._step0._roi_strip.visibility_changed.emit(1, False)
        assert w._roi_id(rois[1]) in w._disabled_region_ids
        viewer._enter(rig, 1)
        assert not w._roi_strip.buttons[1].isChecked()
        viewer._enter(rig, 3)
        assert not w._step3_roi_strip.buttons[1].isChecked()
        w._step3_roi_strip.visibility_changed.emit(1, True)
        viewer._enter(rig, 1)
        assert w._roi_strip.buttons[1].isChecked()
        assert w._step0._roi_strip.buttons[1].isChecked()
    finally:
        w.close()


def test_step1_outlines_cover_shown_rois(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        w._rois = [{"name": "A", "region_id": "A", "bbox_fullres": [0, 10, 0, 10]},
                   {"name": "B", "region_id": "B", "bbox_fullres": [0, 10, 10, 20]}]
        w._active_roi = w._rois[0]
        w._roi_slide_id = "synthetic"
        w._disabled_region_ids = set()
        parents = w._step1_core_parents()
        item = {"id": "core", "label": "core", "polygon": [(5, 1), (15, 1), (15, 9), (5, 9)]}
        result = w._step1_visible_core_items([[item], [item]], parents)
        assert len(result) == 2 and sum(bool(x.get("label")) for x in result) == 1
        assert result[0]["clip"] != result[1]["clip"]
        w._disabled_region_ids.add(w._roi_id(w._rois[0]))
        result = w._step1_visible_core_items([[item], [item]], parents)
        assert len(result) == 1 and result[0]["clip"][0] == (10, 0)
    finally:
        w.close()


def test_single_roi_and_full_slide_unchanged(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        w._disabled_region_ids = set()
        for roi in ({"name": "A", "bbox_fullres": [0, 10, 0, 10]},
                    {"name": "Full slide", "type": "full_wsi", "bbox_fullres": [0, 10, 0, 10]}):
            w._rois = [roi]
            assert w._viewer_roi_sources() is None
    finally:
        w.close()


def test_load_ticks_every_roi(tmp_path, monkeypatch):
    import test_v17_step3_results as results
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig, run_dir = results._joint_window(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        viewer._enter(rig, 3)
        win = w._step3_results
        for key in win.keys():
            win.row(key).ticks["cell"].setChecked(False)
        from block01.ui import main_window
        monkeypatch.setattr(main_window.step3_masks, "same_slide", lambda *_: True)
        monkeypatch.setattr(w, "_step3_pick_run_folder", lambda: str(run_dir))
        assert w._step3_load_run()
        assert set(win.ticked()) == {(key, "cell") for key in win.keys()}
    finally:
        w.close()


def test_core_label_is_clipped():
    from types import SimpleNamespace
    from block01.qt import QtCore, QtGui
    from block01.ui.regions.overlay import RegionsOverlay, _Shape
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    image = QtGui.QImage(100, 100, QtGui.QImage.Format_ARGB32)
    image.fill(0)
    painter = QtGui.QPainter(image)
    def label(p, *_):
        p.fillRect(QtCore.QRectF(0, 0, 100, 100), QtGui.QColor("white"))
    overlay = SimpleNamespace(rect=lambda: QtCore.QRect(0, 0, 100, 100), _label=label)
    shape = _Shape({"id": "a", "polygon": [(0, 0), (99, 0), (99, 99), (0, 99)],
                    "clip": [(0, 0), (50, 0), (50, 100), (0, 100)]})
    RegionsOverlay._paint_shapes(overlay, painter, QtGui.QTransform(), [shape], outlines=False)
    painter.end()
    assert image.pixelColor(25, 50).alpha() == 255
    assert image.pixelColor(75, 50).alpha() == 0
    assert app is not None


def test_label_of_a_core_across_two_rois_stays_visible():
    """The real label painter: a core over two adjacent ROIs, named in the one that holds its centre."""
    from types import SimpleNamespace
    from block01.qt import QtCore, QtGui
    from block01.ui.regions.overlay import RegionsOverlay, _Shape
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    core = [(190, 100), (270, 100), (270, 180), (190, 180)]
    left = [(0, 0), (240, 0), (240, 300), (0, 300)]
    right = [(240, 0), (480, 0), (480, 300), (240, 300)]

    def paint(*items):
        image = QtGui.QImage(480, 300, QtGui.QImage.Format_ARGB32); image.fill(0)
        painter = QtGui.QPainter(image)
        overlay = SimpleNamespace(rect=lambda: QtCore.QRect(0, 0, 480, 300), order_labels={}, live=None, label_min_px=10)
        overlay._label = lambda *a: RegionsOverlay._label(overlay, *a)
        RegionsOverlay._paint_shapes(overlay, painter, QtGui.QTransform(), [_Shape(i) for i in items], outlines=False)
        painter.end()
        return np.array([[image.pixelColor(x, y).alpha() > 0 for x in range(480)] for y in range(300)])

    both = paint({"id": "c", "label": "7", "polygon": core, "clip": left}, {"id": "c", "polygon": core, "clip": right})
    ys, xs = np.nonzero(both)
    assert len(xs) and xs.max() < 240 and 190 <= xs.min() and 100 <= ys.min() and ys.max() < 180
    # A U-shaped ROI: the box's centre lies in its gap, the label in one arm.
    u = [(0, 0), (220, 0), (220, 250), (240, 250), (240, 0), (480, 0), (480, 300), (0, 300)]
    assert paint({"id": "c", "label": "7", "polygon": core, "clip": u}).any()
    # Without a clip the label keeps its place, above the outline's right end.
    ys, xs = np.nonzero(paint({"id": "c", "label": "7", "polygon": core}))
    assert len(xs) and ys.min() < 100
    assert app is not None


def test_navigator_combines_all_products(tmp_path, monkeypatch):
    from block01.ui import block01_display
    from block01.viewer import tissue_grid
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    display = rig.w._display
    captured, reads = {}, []
    class Signal:
        def connect(self, callback): pass
    class Worker:
        def __init__(self, read):
            captured["read"] = read
            self.done, self.failed = Signal(), Signal()
        def start(self): pass
        def submit(self, *args): pass
    monkeypatch.setattr(block01_display, "LowresReadWorker", Worker)
    monkeypatch.setattr(tissue_grid, "corrected_overview", lambda table, *_args, **_kwargs:
                        (reads.append(table), {"a": np.array([[10., 30., 30.]]), "b": np.array([[20., 20., 40.]]),
                                                "missing": None}[table])[1])
    # Cell 0 lies in A, cell 1 in B, cell 2 in neither (the larger value stays).
    stage = {"table": "a", "level0_shape": (10, 30), "stride": 10,
             "roi_tables": [("a", (0, 10, 0, 30), [(0, 0), (10, 0), (10, 10), (0, 10)]),
                            ("b", (0, 10, 0, 30), [(10, 0), (20, 0), (20, 10), (10, 10)]),
                            ("missing", (0, 10, 0, 30), [(0, 0), (10, 0), (10, 10), (0, 10)])]}
    try:
        assert display._submit_saved_read(stage, "ch")
        assert np.array_equal(captured["read"]("ch"), [[10., 20., 40.]])
        assert reads == ["a", "b", "missing"]
        w = rig.w
        w._roi_slide_id = "synthetic"
        w._rois = [{"name": "A", "bbox_fullres": [0, 10, 0, 10]},
                   {"name": "B", "bbox_fullres": [0, 10, 10, 20]}]
        w._active_roi = w._rois[0]
        w._disabled_region_ids = set()
        before = w._saved_stage_port()["key"]
        w._choose_roi(1)
        assert w._saved_stage_port()["key"] == before
    finally:
        display._saved_worker = None
        rig.w.close()


def test_step1_single_roi_hidden_on_cold_entry(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        roi = {"name": "A", "bbox_fullres": [512, 800, 512, 800]}
        w._rois = [roi]
        w._roi_slide_id = "synthetic"
        w._active_roi = None
        w._disabled_region_ids = {w._roi_id(roi)}
        viewer._enter(rig, 1)
        assert not w._step1_black_notice.isHidden()
        assert w._step1_mount.host.isHidden()
        assert w._step1_black_notice.text() == ""
        w._toggle_roi(0, True)
        assert w._active_roi is roi
        assert w._step1_black_notice.isHidden()
    finally:
        w.close()


def test_regions_and_step2_keep_the_current_roi(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        w._roi_slide_id = "synthetic"
        w._rois = [{"name": str(i), "bbox_fullres": [i*20, i*20+10, 0, 10]} for i in range(3)]
        w._active_roi = w._rois[1]
        w._disabled_region_ids = {w._roi_id(w._rois[2])}
        monkeypatch.setattr(w, "_regions_files_present", lambda: True)
        monkeypatch.setattr(w, "_regions_ids", lambda: (str(tmp_path), "slide", "slide"))
        calls = []
        def compute(pd, sid, parents):
            calls.append(parents)
            return [[{"id": str(i)}] for i in range(3)]
        monkeypatch.setattr(w, "_compute_step1_core_items", compute)
        assert w._regions_context()["parent"]["bbox_fullres"] == w._rois[1]["bbox_fullres"]
        assert w._step2.saved_core_items() == [{"id": "1"}]
        assert len(w._step1_display_core_items()) == 2
        w._active_roi = w._rois[2]
        assert w._step2.saved_core_items() == [{"id": "2"}]
        assert w._regions_context()["parent"]["bbox_fullres"] == w._rois[2]["bbox_fullres"]
        assert len(calls) == 1
    finally:
        w.close()


def test_added_roi_before_rebuild_does_not_fail(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        w._roi_slide_id = 'synthetic'
        w._rois = [{'name': str(i), 'bbox_fullres': [i*300, i*300+200, 0, 200]} for i in range(2)]
        w._active_roi = w._rois[0]
        viewer._enter(rig, 1)
        mount = w._step1_mount
        w._step1_follow_step(0)
        w._rois.append({'name': '2', 'bbox_fullres': [600, 800, 0, 200]})
        events = []
        original_resume = mount.resume_requests
        monkeypatch.setattr(mount, 'sync_source', lambda *_: events.append('sync'))
        def resume():
            events.append('rebuilt')
            return original_resume()
        monkeypatch.setattr(mount, 'resume_requests', resume)
        monkeypatch.setattr(mount, 'set_group_visibility', lambda: events.append('visibility'))
        w._step1_follow_step(1)
        assert events.index('rebuilt') < events.index('visibility')
    finally:
        w.close()


def test_fallback_refreshes_outlines_once(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        viewer._enter(rig, 1)
        mount = w._step1_mount
        calls = []
        monkeypatch.setattr(w, '_refresh_core_outlines', lambda step: calls.append(step))
        mount.mask_status_changed.emit()
        assert calls == ['step1']
    finally:
        w.close()


def test_ahead_uses_current_visibility(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    rig = viewer._rig(app, tmp_path, monkeypatch)
    w = rig.w
    try:
        w._roi_slide_id = 'synthetic'
        w._rois = [{'name': str(i), 'bbox_fullres': [i*300, i*300+200, 0, 200]} for i in range(2)]
        w._active_roi = w._rois[0]
        w._disabled_region_ids = {w._roi_id(w._rois[1])}
        mount = w._step1_whole_slide()
        assert [r['visible'] for r in mount.viewer.roi_sources()] == [True, False]
        w._disabled_region_ids = {w._roi_id(w._rois[0])}
        assert [r['visible'] for r in mount.viewer.roi_sources()] == [False, True]
    finally:
        w.close()


def test_a_save_with_all_hidden_reaches_the_paused_viewer(tmp_path, monkeypatch):
    """Step0, one more ROI, all hidden, Save: Step1's paused viewer keeps the
    rebuild for later, so nothing prepares the old ROI list ahead."""
    from test_v16_a6_workspace import _L
    from test_v16_project_identity import _write_slide
    from test_multiroi_roi_ui import _rois
    from test_step1_preseg_run_ui import _quiet, _window
    from test_step1_viewer_mount import _stack_factory
    from block01.ui.step0.roi_context_model import Patch
    from block01.ui.step1_viewer_host import Step1ViewerHost
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    try:
        page, rois = w._step0, _rois()
        slide = _write_slide(tmp_path / "real.ome.tif", shape=(1001, 999), seed=0)
        page.loader, page.ome_path = _L(slide), slide
        page.output_dir = str(tmp_path / "project")
        page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
        page._analysis_region_mode = "roi"
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        w._roi_slide_id = ""
        monkeypatch.setattr(page, "_persist_step0_remap_config", lambda: True)
        monkeypatch.setattr(page, "_ask_region_changed", lambda: "overwrite")

        patches = [Patch((1, 8, 1, 8), 1, "A patch")]

        def adopt(count):
            page.overview.set_rois_and_patches(rois[:count], patches, False)
            page._roi_model.adopt(rois=rois[:count], patches=patches, full_wsi_mode=False)
            w._sync_step0_roi_blocks()

        adopt(2)
        page._save_and_continue()
        assert len(w._rois) == 2
        factory = _stack_factory([])
        host = Step1ViewerHost(stack_factory=lambda path, channel, table, parent: factory(path, channel or "DAPI", table, parent))
        mount = w._step1_mount = Step1WholeSlideMount(w, host=host, parent=w, gpu=False)
        assert mount.open("DAPI")
        mount.pause_requests()
        assert not mount.source_pending_while_paused
        w._set_step_active(0)
        w._current_step = 0
        adopt(3)
        for index in range(3):
            page._roi_strip.visibility_changed.emit(index, False)
        page._save_and_continue()
        assert len(w._rois) == 3 and w._active_roi is None
        assert mount.source_pending_while_paused
        page._roi_strip.visibility_changed.emit(0, True)
        assert w._active_roi is not None and mount.source_pending_while_paused
    finally:
        w.close()
