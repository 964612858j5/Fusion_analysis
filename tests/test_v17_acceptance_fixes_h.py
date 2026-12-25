"""The fixes of the Windows acceptance (user ruling 2026-12-24, v17H): the ROI
blocks at one place in every step, no session buttons in Step1, Step2's input
box without the Shape / ROIs lines, and a run of several ROIs that shows where
it is -- every core and every tile in its own ROI's colours."""
import os
import threading
import time
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")
pytest.importorskip("pyqtgraph")

from block01.qt import QtCore, QtGui, QtWidgets  # noqa: E402

import test_step0_step1_surface_details as T  # noqa: E402
import test_v17_acceptance_fixes as F  # noqa: E402

win, app, rig = T.win, T.app, F.rig
BOXES = F.BOXES
STEPS = (0, "regions", 1, 2, 3)


# ── 1: the ROI blocks' place ─────────────────────────────────────────────

def _show(w, step):
    if step == "regions":
        w._stack.setCurrentWidget(w._regions)
        w._set_step_active(w.REGIONS_STEP)
    else:
        w._stack.setCurrentWidget({0: w._step0, 1: w._step1_page_widget, 2: w._step2, 3: w._step3}[step])
        w._set_step_active(step)
    T._pump()


def _strip(w, step):
    return {0: w._step0._roi_strip, "regions": w._regions_roi_strip, 1: w._roi_strip,
            2: w._step2_roi_strip, 3: w._step3_roi_strip}[step]


def _overview_read():
    """Step2's overview is read on a thread: let it end before the page goes."""
    for t in threading.enumerate():
        if t.name == "step2-overview":
            t.join(10)
    T._pump()


def _set_rois(w, n):
    w._rois = [{"name": f"ROI_{i + 1}", "bbox_fullres": [0, 50, 60 * i, 60 * i + 50]} for i in range(n)]
    w._active_roi = w._rois[0] if n else None
    w._roi_slide_id, w._disabled_region_ids = "synthetic", set()
    w._step0._roi_model.adopt(rois=w._rois, patches=[], full_wsi_mode=False)
    w._refresh_roi_strip()
    w._sync_step0_roi_blocks()
    T._pump()


def _set_patches(w, n):
    from block01.ui.step0.roi_context_model import Patch
    w._on_patches([Patch((0, 48, 0, 48), i + 1) for i in range(n)])
    w._step0.patches = [(0, 64, 0, 64)] * n
    w._step0._rebuild_patch_buttons()
    T._pump()


def _switches(w, on):
    for name in ("_btn_tma_cores_step1", "_btn_exclusions_step1", "_btn_tma_cores_step2",
                 "_btn_exclusions_step2", "_btn_tma_cores_step3", "_btn_exclusions_step3"):
        getattr(w, name).setVisible(on)
    T._pump()


def _controls(row):
    """The controls on screen in a tool row, left to right."""
    for b in row.findChildren(QtWidgets.QAbstractButton):          # the blocks already replaced
        QtWidgets.QApplication.sendPostedEvents(b, QtCore.QEvent.DeferredDelete)
    return sorted((T._geo(b, row) for b in row.findChildren(QtWidgets.QAbstractButton) if b.isVisible()),
                  key=lambda g: g.x())


def _need(strip, n):
    return strip.menu_button.sizeHint().width() + 46 * min(n, 7)


def _check_row(w, step, n):
    """Flush right, exactly as wide as its blocks need, over nothing."""
    strip = _strip(w, step)
    row = strip.parentWidget()
    geo, inside = T._geo(strip, w), T._geo(strip, row)
    assert inside.right() == row.width() - 1, step
    assert strip.width() == _need(strip, n), step
    assert [b.isVisible() for b in strip.buttons] == [True] * min(n, 7), step
    rects = _controls(row)
    assert all(a.right() < b.x() for a, b in zip(rects, rects[1:])), (step, rects)
    return geo.x(), geo.width()


@pytest.mark.parametrize("switches", [False, True])
@pytest.mark.parametrize("width", [1536, 1700, 1920])
def test_the_blocks_stand_at_one_place_in_every_step(win, width, switches):
    win.resize(width, 900)
    win._step0._full_source_lbl.setText("DAPI · Top-hat radius 25  (nucleus is excluded from correction)")
    for step in STEPS:
        _show(win, step)
    for n_rois in (1, 3, 7, 9):
        _set_rois(win, n_rois)
        for n_patches in (0, 5, 9):
            _set_patches(win, n_patches)
            places = set()
            for step in STEPS:
                _show(win, step)
                _switches(win, switches)
                places.add(_check_row(win, step, n_rois))
            assert len(places) == 1, (n_rois, n_patches, places)


def test_the_patch_blocks_give_way_first(win):
    """Narrower and narrower: ROI blocks are hidden only when no patch block
    is left, the last ones first; nothing overlaps."""
    _set_rois(win, 7)
    _set_patches(win, 9)
    lost_patches = lost_rois = 0
    for step in STEPS:
        _show(win, step)
        _switches(win, True)
        patches = {0: lambda: [win._step0._patch_buttons_row.itemAt(i).widget() for i in range(7)],
                   "regions": lambda: win._regions_patch_strip.buttons, 1: lambda: win._patch_sel_btns,
                   2: list, 3: lambda: win._step3_patch_strip.buttons}[step]()
        for width in range(1900, 1240, -33):
            win.resize(width, 900)
            T._pump()
            strip = _strip(win, step)
            rois = [b.isVisible() for b in strip.buttons]
            shown = [b.isVisible() for b in patches]
            assert rois == sorted(rois, reverse=True) and shown == sorted(shown, reverse=True)
            assert T._geo(strip, strip.parentWidget()).right() == strip.parentWidget().width() - 1
            if not all(rois):
                assert not any(shown), (step, width)
                lost_rois += 1
            lost_patches += not all(shown)
            rects = _controls(strip.parentWidget())
            assert all(a.right() < b.x() for a, b in zip(rects, rects[1:])), (step, width, rects)
            assert len(strip.menu_actions) == 7
    assert lost_patches and lost_rois                              # both really happened


def test_the_blocks_do_not_hold_the_window_open(win):
    wide = {}
    for step in STEPS:
        _show(win, step)
        for n in (1, 9):
            _set_rois(win, n)
            _show(win, step)
            wide[step, n] = win.minimumSizeHint().width()
        assert wide[step, 1] == wide[step, 9], step


def test_a_new_roi_widens_the_blocks_in_every_step(win):
    win.resize(1536, 900)
    for step in STEPS:                                             # shown once, then behind
        _show(win, step)
    _set_patches(win, 9)
    for n in (2, 6, 3):
        _set_rois(win, n)
        assert len({_check_row(win, step, n) for step in STEPS if _show(win, step) is None}) == 1


def test_step1_has_no_session_buttons(win):
    _show(win, 1)
    texts = {b.text() for b in win._step1_page_widget.findChildren(QtWidgets.QPushButton)}
    assert not texts & {"Load Step0 ROI Result", "Load Previous Step1 Session", "Save Session", "⟳ Update"}
    for name in ("_load_step0_roi_result", "_load_previous_step1_session", "_save_step1_session"):
        assert callable(getattr(win, name))                        # what runs by itself stays
    for name in ("_on_load_previous_session_clicked", "_force_update_all"):
        assert not hasattr(win, name)


def test_the_refusals_name_no_button(win, monkeypatch):
    said = []
    for ready in (False, True):
        win._step1_context_ready, win.step0_output = ready, {}
        monkeypatch.setattr(win, "_check_correction_results", lambda: False)
        assert win._handoff_ready(lambda: None, said.append) == "refused"
        assert win._step3_entry_ready() is False
        said.append(win._step3_refusal_box.text())
    assert said == ["Step1 is not ready: save Step0 first.", "Step3 is not ready: save Step0 first."] * 2


# ── 2: Step2's input box ─────────────────────────────────────────────────

def test_the_input_box_only_says_what_went_wrong(win, tmp_path):
    import zarr
    page, label = win._step2, win._step2._zarr_info
    _show(win, 2)
    assert label.isHidden() and label.text() == ""
    rois = [{"name": "ROI_1", "bbox_fullres": [0, 64, 0, 64]}, {"name": "ROI_2", "bbox_fullres": [0, 64, 80, 144]}]
    good = str(tmp_path / "fused.zarr")
    zarr.open(good, mode="w", shape=(64, 64, 2), chunks=(64, 64, 2), dtype="u2")
    (tmp_path / "bad.zarr").write_text("no store")
    page._zarr_edit.setText(good)
    page._load_zarr_info()
    page.set_rois(rois)
    page.set_rois(rois)
    assert page._full_h == 64 and label.isHidden() and label.text() == ""
    page._zarr_edit.setText(str(tmp_path / "gone.zarr"))
    page._load_zarr_info()
    page.set_rois(rois)
    assert label.isVisible() and label.text() == "⚠ Path not found"
    page._zarr_edit.setText(good)
    page._load_zarr_info()
    assert label.isHidden() and label.text() == ""
    page._zarr_edit.setText(str(tmp_path / "bad.zarr"))
    page._load_zarr_info()
    assert label.isVisible() and label.text().startswith("⚠ Failed to open zarr: ") and "\n" not in label.text().strip()
    _overview_read()


# ── 3: a run of several ROIs ─────────────────────────────────────────────

GREEN, AMBER, RED, GREY = "#43a047", "#ffc832", "#dc3c3c", "#808080"
DONE_TILE = "#3cc850"


class _Worker(QtCore.QObject):
    """Emits what `SegmentMergeWorker.run` does, in its order; `_units_meta`
    is replaced at each ROI's start, as there."""
    progress = QtCore.Signal(int, int, str)
    tile_done = QtCore.Signal(int, int, int)
    tile_skipped = QtCore.Signal(int, int)
    job_finished = QtCore.Signal(str, int)
    error = QtCore.Signal(str)
    made = []

    def __init__(self, **kw):
        super().__init__()
        self.rois, self.output_dir = kw.get("rois") or [], kw["output_dir"]
        self._units_meta = {}
        _Worker.made.append(self)

    def start(self):
        pass

    def isRunning(self):
        return False

    def stop(self):
        pass

    def begin(self, k, n, name, units=None):
        self._units_meta = {}
        self.progress.emit(k - 1, n, f"Segmenting ROI [{k}/{n}]: {name}…")
        if units:
            self._units_meta[name] = [{"core_uid": u} for u in units]

    def tile(self, name, i, n):
        self.progress.emit(i, n, f"[{name}] Tile [{i + 1}/{n}]  (10×10px)")

    def done(self, i, n, cells=1):
        self.tile_done.emit(i, n, cells)

    def end(self, k, n, name):
        self.progress.emit(3, 8, "DAPI image 3/8")                 # counts blocks
        self.progress.emit(k, n, f"✓ ROI {name}: 4 cells  (cumulative: 4)")


_KEPT = []
UIDS = [["a", "b", "both"], ["both", "d"], ["e", "f"]]


def _core(box, uid, k):
    y, x = box[0] + 60 + 150 * (k // 3), box[2] + 60 + 150 * (k % 3)
    return {"uid": uid, "polygons": [[[x, y], [x + 80, y], [x + 80, y + 80], [x, y + 80]]], "run": True}


def _snapshot(i, uids=None):
    uids = UIDS[i] if uids is None else uids
    cores = [_core(BOXES[i], u, k) for k, u in enumerate(uids)]
    return {"mode": "cores", "display_cores": cores, "exclusions": [],
            "cores": [{"uid": u, "polygon": c["polygons"][0]} for u, c in zip(uids, cores)]}


@pytest.fixture
def step2(rig, monkeypatch):
    """Step2 on screen with three ROIs and a fused input of each; `run(layouts,
    skip)` presses Run and gives the worker."""
    from block01.core.regions import display as RD
    from block01.ui import step2_page
    w, page = rig.w, rig.w._step2
    layouts = ["cores"] * 3
    monkeypatch.setattr(w, "_regions_files_present", lambda: True)
    monkeypatch.setattr(w, "_regions_ids", lambda: (str(w.step0_output["roi_dir"]), w.loader.filepath, "slide"))
    monkeypatch.setattr(w, "_compute_step1_core_items", lambda _pd, _sid, parents: [
        RD.snapshot_items(_snapshot(i)) if layouts[i] == "cores" else [] for i in range(len(parents))])
    monkeypatch.setattr(w, "_saved_exclusion_items", lambda: [])
    w._step1_cores_held = None
    real_draw = page._draw_tile_grid

    def draw():                          # offscreen, collecting replaced pyqtgraph ROIs crashes Qt now and then
        _KEPT.extend(page._tile_rects.values())
        real_draw()
    page._draw_tile_grid = draw
    page.set_rois([dict(r) for r in w._rois])
    folder = os.path.dirname(page._zarr_path)
    paths = {n: os.path.join(folder, f"fused_{n}.zarr") for n in "ABC"}
    import zarr
    for n, b in zip("ABC", BOXES):
        zarr.open(paths[n], mode="w", shape=(b[1] - b[0], b[3] - b[2], 2), chunks=(512, 512, 2), dtype="u2")
    page._zarr_edit.setText(paths["A"])
    page._zarr_path = paths["A"]
    page.set_region_inputs(paths)
    page._load_zarr_info()
    _overview_read()
    page._roi_dir, page._step2_dir = "", folder
    # which ROI goes by cores: the last Regions Save's, as the preview reads it
    from block01.core.regions import analysis, lock
    monkeypatch.setattr(lock, "load_saved", lambda _d: {"document": {}})
    monkeypatch.setattr(analysis, "analysis_mode", lambda _doc, _study, parent: (
        "cores" if layouts[[list(b) for b in BOXES].index(parent["bbox_fullres"])] == "cores" else "roi"))
    monkeypatch.setattr(step2_page, "SegmentMergeWorker", _Worker)
    monkeypatch.setattr(page, "_stardist_grid_ok_for_run", lambda *_a: True)
    errors, texts = [], []
    monkeypatch.setattr(QtWidgets.QMessageBox, "critical", staticmethod(lambda *a: errors.append(a[-1])))
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", staticmethod(lambda *a: pytest.fail(a[-1])))
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec", lambda self: texts.append((self.text(), self.detailedText())))
    page._auto_tile_strategy.setChecked(False)
    page._skip_empty_cb.setChecked(False)
    page._rows_spin.setValue(2)
    page._cols_spin.setValue(2)
    F._enter(rig, 2)

    def preview(*wanted):
        layouts[:] = wanted
        w._step1_cores_held = None
        page._roi_dir = folder
        page.refresh_core_outlines()
        page._roi_dir = ""

    def run(*wanted, skip=()):
        layouts[:] = wanted
        w._step1_cores_held = None
        entries = [{"roi_name": n, "region_id": n, "bbox_fullres": BOXES[i], "polygon_fullres": None,
                    **({"skip": "no core"} if n in skip else
                       {"request": {"snapshot": _snapshot(i)} if wanted[i] == "cores" else None})}
                   for i, n in enumerate("ABC")]
        page.manual_regions = lambda *_a: ({"joint": True, "entries": entries}, "")
        page._run()
        assert page._run_active and page._worker is _Worker.made[-1]
        return page._worker
    yield SimpleNamespace(w=w, page=page, run=run, preview=preview, errors=errors, texts=texts,
                          viewer=w._step2_viewer)
    page._run_active, page._worker = False, None


def _looks(items):
    """{ROI name: {core uid: look}} of what is drawn."""
    out = {}
    for it in items:
        roi = next(n for n, b in zip("ABC", BOXES)
                   if b[2] <= it["polygon"][0][0] < b[3] and b[0] <= it["polygon"][0][1] < b[1])
        look = {(GREEN, None): "wait", (GREEN, "#4043a047"): "done", (AMBER, "#59ffc832"): "run",
                (RED, None): "failed"}[it["color"].lower(), it.get("fill")]
        out.setdefault(roi, {})[str(it["id"]).split("#")[0]] = look
    return out


def _cores(s):
    return _looks(s.viewer.cores.overlay.items)


def _tiles(s):
    """{ROI name: colours of its tiles, row by row}, as drawn."""
    out = {}
    for it in s.viewer.grid.items:
        x, y = it["polygon"][0]
        roi = next(n for n, b in zip("ABC", BOXES) if b[2] <= x < b[3] and b[0] <= y < b[1])
        out.setdefault(roi, []).append(((y, x), it["color"]))
    return {n: [c for _at, c in sorted(v)] for n, v in out.items()}


def _all(look, i):
    return dict.fromkeys(UIDS[i], look)


def test_the_cores_show_where_the_run_is(step2):
    s = step2
    k = s.run("cores", "cores", "cores")
    assert _cores(s) == {"A": _all("wait", 0), "B": _all("wait", 1), "C": _all("wait", 2)} and _tiles(s) == {}
    k.begin(1, 3, "A", UIDS[0])
    assert _cores(s)["A"] == _all("wait", 0)                       # a count of ROIs is no tile
    k.tile("A", 0, 3)
    assert _cores(s) == {"A": {"a": "run", "b": "wait", "both": "wait"}, "B": _all("wait", 1), "C": _all("wait", 2)}
    k.done(0, 3)
    k.tile("A", 1, 3)
    k.done(1, 3)
    k.tile("A", 2, 3)
    assert _cores(s)["A"] == {"a": "done", "b": "done", "both": "run"}
    assert _cores(s)["B"] == _all("wait", 1)                       # the same core in the next ROI
    assert _looks(s.page._core_items()) == {"A": _cores(s)["A"]}   # the small overview: the input's
    k.done(2, 3)
    k.end(1, 3, "A")
    assert _cores(s) == {"A": _all("done", 0), "B": _all("wait", 1), "C": _all("wait", 2)}
    k.begin(2, 3, "B", UIDS[1])
    assert _cores(s)["B"] == _all("wait", 1)
    k.tile("B", 0, 2)
    assert _cores(s) == {"A": _all("done", 0), "B": {"both": "run", "d": "wait"}, "C": _all("wait", 2)}
    k.done(0, 2)
    k.tile("B", 1, 2)
    k.done(1, 2)
    k.end(2, 3, "B")
    k.begin(3, 3, "C", UIDS[2])
    for i in range(2):
        k.tile("C", i, 2)
        k.done(i, 2)
    k.end(3, 3, "C")
    finished = {n: _all("done", i) for i, n in enumerate("ABC")}
    assert _cores(s) == finished
    k.job_finished.emit(k.output_dir, 7)
    s.page.refresh_core_outlines()
    assert not s.page._run_active and _cores(s) == finished        # kept until the next run
    text, details = s.texts[-1]
    assert text.startswith("Completed 3 ROIs. Total cells: 7.") and "Per-tile outputs:" in text and not details
    s.run("cores", "cores", "cores")
    assert _cores(s) == {n: _all("wait", i) for i, n in enumerate("ABC")}


def test_a_core_in_parts_is_done_with_its_last_part(step2):
    s = step2
    k = s.run("cores", "cores", "cores")
    k.begin(1, 3, "A", ["a", "a", "b", "both"])
    k.tile("A", 0, 4)
    k.done(0, 4)
    assert _cores(s)["A"]["a"] == "wait"
    k.tile("A", 1, 4)
    assert _cores(s)["A"]["a"] == "run"
    k.done(1, 4)
    assert _cores(s)["A"] == {"a": "done", "b": "wait", "both": "wait"}


def test_signals_read_late_colour_their_own_roi(step2):
    """The worker is in the next ROI, its units replaced, before the page has
    read anything of this one."""
    s = step2
    k = s.run("cores", "cores", "cores")
    k.begin(1, 3, "A")
    k._units_meta = {"B": [{"core_uid": u} for u in UIDS[1]]}
    k.tile("A", 0, 3)
    k.done(0, 3)
    k.tile("A", 1, 3)
    assert _cores(s) == {n: _all("wait", i) for i, n in enumerate("ABC")}
    k.progress.emit(1, 3, "✓ ROI A: 4 cells  (cumulative: 4)")
    assert _cores(s) == {"A": _all("done", 0), "B": _all("wait", 1), "C": _all("wait", 2)}
    k.progress.emit(1, 3, "Segmenting ROI [2/3]: B…")
    k.tile("B", 1, 2)
    assert _cores(s) == {"A": _all("done", 0), "B": {"both": "wait", "d": "run"}, "C": _all("wait", 2)}


def test_an_error_marks_only_the_running_core(step2):
    s = step2
    k = s.run("cores", "cores", "cores")
    k.begin(1, 3, "A", UIDS[0])
    for i in range(3):
        k.tile("A", i, 3)
        k.done(i, 3)
    k.end(1, 3, "A")
    k.begin(2, 3, "B", UIDS[1])
    k.tile("B", 0, 2)
    k.error.emit("Segmentation failed in ROI “B”. No result was published.")
    want = {"A": _all("done", 0), "B": {"both": "failed", "d": "wait"}, "C": _all("wait", 2)}
    assert s.errors and _cores(s) == want
    s.page.refresh_core_outlines()
    assert _cores(s) == want
    assert [it["label"] for it in s.viewer.cores.overlay.items if it["color"].lower() == RED] == ["failed"]


@pytest.mark.parametrize("layout", ["cores", "grid"])
def test_a_stop_puts_the_running_one_back(step2, layout):
    s = step2
    k = s.run(layout, layout, layout)
    k.begin(1, 3, "A", UIDS[0] if layout == "cores" else None)
    k.tile("A", 0, 4)
    k.done(0, 4)
    k.tile("A", 1, 4)
    k.error.emit("Stopped by user.")
    if layout == "cores":
        assert _cores(s)["A"] == {"a": "done", "b": "wait", "both": "wait"}
    else:
        assert _tiles(s) == {"A": [DONE_TILE, GREY, GREY, GREY], "B": [GREY] * 4, "C": [GREY] * 4}


def test_a_roi_left_out_is_not_coloured_and_shifts_nothing(step2):
    s = step2
    k = s.run("cores", "cores", "cores", skip="B")
    assert s.page._run_progress["rois"] == [("A", "cores"), ("C", "cores")]
    k.begin(1, 2, "A", UIDS[0])
    k.end(1, 2, "A")
    k.begin(2, 2, "C", UIDS[2])
    k.tile("C", 0, 2)
    assert _cores(s) == {"A": _all("done", 0), "B": _all("wait", 1), "C": {"e": "run", "f": "wait"}}
    assert s.page._prog_lbl.text() == "ROI 2/2 · C · cores · 4 cells so far"


def test_a_hidden_roi_runs_unseen(step2):
    s = step2
    strip = s.w._step2_roi_strip
    k = s.run("cores", "cores", "grid")
    F._show_roi(strip, 1, False)
    F._show_roi(strip, 2, False)
    k.begin(1, 3, "A", UIDS[0])
    k.end(1, 3, "A")
    k.begin(2, 3, "B", UIDS[1])
    k.tile("B", 0, 2)
    k.done(0, 2)
    assert _cores(s) == {"A": _all("done", 0)} and _tiles(s) == {}
    F._show_roi(strip, 1, True)
    assert _cores(s)["B"] == {"both": "done", "d": "wait"}
    k.end(2, 3, "B")
    k.begin(3, 3, "C")
    k.tile("C", 0, 4)
    assert _tiles(s) == {}
    F._show_roi(strip, 2, True)
    assert _tiles(s) == {"C": [AMBER, GREY, GREY, GREY]}


def test_every_grid_roi_has_its_own_grid(step2):
    s = step2
    s.preview("grid", "grid", "grid")
    assert _tiles(s) == {n: [GREY] * 4 for n in "ABC"}
    s.page._cols_spin.setValue(3)                                  # the grid settings: for all of them
    assert _tiles(s) == {n: [GREY] * 6 for n in "ABC"}
    # cut as the worker cuts them, the last tile a smaller one
    from block01.utils.tile_scheduler import TileScheduler
    s.page._cols_spin.setValue(7)
    drawn = {(it["polygon"][0][1], it["polygon"][2][1], it["polygon"][0][0], it["polygon"][2][0])
             for it in s.viewer.grid.items}
    want = {(b[0] + t.own_bbox[0], b[0] + t.own_bbox[1], b[2] + t.own_bbox[2], b[2] + t.own_bbox[3])
            for b in BOXES for t in TileScheduler(b[1] - b[0], b[3] - b[2], 2, 7, 0).iter_tiles()}
    assert drawn == want and len(drawn) == 42
    s.page._cols_spin.setValue(2)
    F._show_roi(s.w._step2_roi_strip, 2, False)
    assert set(_tiles(s)) == {"A", "B"}
    F._show_roi(s.w._step2_roi_strip, 0, False)                    # the input's own
    assert set(_tiles(s)) == {"B"}
    s.preview("grid", "cores", "grid")                             # B by cores now: no grid
    assert _tiles(s) == {} and s.viewer.grid.controller._tile_at(BOXES[1][0] + 5, BOXES[1][2] + 5) is None


def test_a_grid_run_colours_every_roi_tile_by_tile(step2):
    s = step2
    k = s.run("grid", "grid", "grid")
    k.begin(1, 3, "A")
    k.tile("A", 0, 4)
    assert _tiles(s) == {"A": [AMBER, GREY, GREY, GREY], "B": [GREY] * 4, "C": [GREY] * 4}
    assert s.page._tile_look(0, 0)[0] == AMBER                     # the small overview, the input's
    k.done(0, 4)
    k.tile_skipped.emit(3, 4)
    k.tile("A", 1, 4)
    assert _tiles(s)["A"] == [DONE_TILE, AMBER, GREY, s.page.SKIP_PURPLE]
    k.done(1, 4)
    k.end(1, 3, "A")
    assert _tiles(s)["A"] == [DONE_TILE] * 3 + [s.page.SKIP_PURPLE]
    k.begin(2, 3, "B")
    k.tile("B", 2, 4)
    assert _tiles(s) == {"A": [DONE_TILE] * 3 + [s.page.SKIP_PURPLE], "B": [GREY, GREY, AMBER, GREY], "C": [GREY] * 4}
    k.error.emit("Segmentation failed in ROI “B”. No result was published.")
    assert _tiles(s)["B"] == [GREY, GREY, RED, GREY] and _tiles(s)["C"] == [GREY] * 4
    s.page._rows_spin.setValue(3)                                  # another grid: its tiles are others
    assert _tiles(s) == {n: [GREY] * 6 for n in "ABC"}
    s.page._rows_spin.setValue(2)
    assert _tiles(s)["B"] == [GREY, GREY, RED, GREY]
    s.run("grid", "grid", "grid")
    assert _tiles(s) == {n: [GREY] * 4 for n in "ABC"}


def test_cores_and_grid_together(step2):
    s = step2
    k = s.run("cores", "grid", "cores")                            # the input's ROI goes by cores
    assert _tiles(s) == {"B": [GREY] * 4} and not s.page._tile_rects
    k.begin(1, 3, "A", UIDS[0])
    k.tile("A", 1, 3)
    assert _cores(s) == {"A": {"a": "wait", "b": "run", "both": "wait"}, "C": _all("wait", 2)}
    assert _tiles(s) == {"B": [GREY] * 4}                          # unit 1 is not B's tile 1
    k.end(1, 3, "A")
    k.begin(2, 3, "B")
    k.tile("B", 1, 4)
    assert _tiles(s) == {"B": [GREY, AMBER, GREY, GREY]} and _cores(s) == {"A": _all("done", 0), "C": _all("wait", 2)}
    k.end(2, 3, "B")
    k.begin(3, 3, "C", UIDS[2])
    k.tile("C", 1, 2)
    assert _tiles(s) == {"B": [DONE_TILE] * 4} and _cores(s)["C"] == {"e": "wait", "f": "run"}


def test_an_input_roi_left_out_of_the_run_has_no_grid(step2):
    s = step2
    k = s.run("cores", "grid", "grid", skip="A")
    assert s.page._run_progress["rois"] == [("B", "grid"), ("C", "grid")]
    assert _tiles(s) == {"B": [GREY] * 4, "C": [GREY] * 4} and not s.page._tile_rects
    k.begin(1, 2, "B")
    k.tile("B", 0, 4)
    assert _tiles(s) == {"B": [AMBER, GREY, GREY, GREY], "C": [GREY] * 4}


def test_a_grid_stays_inside_its_own_polygon(step2):
    s = step2
    page = s.page
    polygons = {"A": [[100, 100], [700, 100], [100, 700]], "B": [[900, 100], [1500, 100], [900, 700]]}
    for roi in s.w._rois + page._rois:
        if roi["name"] in polygons:
            roi["polygon_fullres"] = polygons[roi["name"]]
    s.viewer._input["polygon_fullres"] = polygons["A"]
    s.preview("grid", "grid", "grid")
    page._box_preview = {(0, 1): "plan_skip"}                      # under a Shift+drag box: framed
    s.viewer.draw_grid()
    clips = {}
    for it in s.viewer.grid.items:
        roi = next(n for n, b in zip("ABC", BOXES) if b[2] <= it["polygon"][0][0] < b[3]
                   and b[0] <= it["polygon"][0][1] < b[1])
        clips.setdefault(roi, []).append(it.get("clip"))
    assert clips == {"A": [polygons["A"]] * 5, "B": [polygons["B"]] * 4, "C": [None] * 4}
    page.set_rois(page._rois[:1])                                  # one ROI: as it always was
    assert len(page.tile_items()) == 5 and not any("clip" in it for it in page.tile_items())


def test_one_roi_runs_as_before(rig):
    """One ROI: the page's own record and grid, nothing per ROI."""
    page = rig.w._step2
    page.set_rois([{"name": "A", "bbox_fullres": BOXES[0]}])
    page._begin_run_progress(2, 2)
    page._record_tile(1, "running")
    assert page._run_progress["state"] == {1: "running"} and "runs" not in page._run_progress
    page._run_active = False


def test_one_redraw_is_quick(step2):
    """3 ROIs with 100 cores each: one recorded tile redraws them all."""
    s = step2
    many = [[f"{n}{k}" for k in range(100)] for n in "abc"]

    def core(i, k):
        b = BOXES[i]
        y, x = b[0] + 10 + 58 * (k // 10), b[2] + 10 + 58 * (k % 10)
        path = QtGui.QPainterPath()
        path.addEllipse(QtCore.QRectF(x, y, 50, 50))
        return [[p.x(), p.y()] for p in path.toFillPolygon()]
    snaps = [{"mode": "cores", "exclusions": [], "cores": [{"uid": u} for u in many[i]], "display_cores": [
        {"uid": u, "polygons": [core(i, k)], "run": True, "name": f"A-{k}"} for k, u in enumerate(many[i])]}
        for i in range(3)]
    k = s.run("cores", "cores", "cores")
    s.page._run_roi_snapshots = [(dict(r), snap) for r, snap in zip(s.w._rois, snaps)]
    s.page._run_core_snapshot = snaps[0]
    s.page.refresh_core_outlines()
    k.begin(1, 3, "A", many[0])
    took = []
    for i in range(20):
        t0 = time.perf_counter()
        k.tile("A", i, 100)
        t1 = time.perf_counter()
        k.done(i, 100)
        took += [t1 - t0, time.perf_counter() - t1]
    assert len(s.viewer.cores.overlay.items) == 300
    print(f"\none redraw, 3 ROIs x 100 cores: median {sorted(took)[20] * 1000:.1f} ms, "
          f"worst {max(took) * 1000:.1f} ms")
    assert sorted(took)[20] < 0.5


def test_one_grid_redraw_is_quick(step2):
    """3 grid ROIs of 10 x 10 tiles, polygons on all: one recorded tile."""
    s = step2
    s.page._rows_spin.setValue(10)
    s.page._cols_spin.setValue(10)
    for roi in s.w._rois + s.page._rois:
        y0, y1, x0, x1 = roi["bbox_fullres"]
        roi["polygon_fullres"] = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    k = s.run("grid", "grid", "grid")
    took = []
    for n, name in enumerate("AB", 1):                             # the input's own, and another
        k.begin(n, 3, name)
        for i in range(20):
            t0 = time.perf_counter()
            k.tile(name, i, 100)
            took.append(time.perf_counter() - t0)
            k.done(i, 100)
    items = s.viewer.grid.items
    assert len(items) == 300 and all(it.get("clip") for it in items)
    print(f"\none redraw, 3 grid ROIs 10x10: median {sorted(took)[20] * 1000:.1f} ms, worst {max(took) * 1000:.1f} ms")
    assert sorted(took)[20] < 0.5
