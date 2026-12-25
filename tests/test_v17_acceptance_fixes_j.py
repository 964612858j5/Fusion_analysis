"""v17J: what the page shows after a run, or when the input / result changes during one.

  1 Step4: a ROI without cells can be exported with Median / P90 ...
  2 Step1: the CPU picture works when the graphics card cannot be used
  3 Step2: back on the page after a run ended, its last result is shown
  4 Step2: another input during a run does not keep the old input's progress
  5 Step4: B chosen and then A again during a run on A: the page stays on A
  6 Step4: B opened at the end of a run: the output folder is B's

Synthetic projects in the test's temporary directory only.
Own module: page-heavy PyQt suites crash pyqtgraph offscreen when combined.
"""

import csv
import json
import os
import sys

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("block01.qt")
zarr = pytest.importorskip("zarr")
sys.path.insert(0, os.path.dirname(__file__))

from block01.qt import QtCore, QtWidgets  # noqa: E402

import test_step1_gpu_takeover as gpu  # noqa: E402
from test_quant_sources import build_project  # noqa: E402
from test_v16_a6_async import _pump, app, step2, step4  # noqa: E402,F401
from test_v17_joint_step2 import joint  # noqa: E402,F401

NO_CELLS = "Total cells detected: 0"


@pytest.fixture(autouse=True)
def _pages_deleted_before_the_collection():
    """A page's `deleteLater` is carried out here, not by conftest's garbage
    collection (as in `test_step1_gpu_takeover._close`): PySide6 crashed there
    on the replaced tile grids, with the product unchanged too."""
    yield
    QtWidgets.QApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)


# ── 1: a ROI without cells ──────────────────────────────────────────────

def _export(project, out, **kw):
    import anndata
    from block01.workers.feature_extract_worker import run_extraction
    done = run_extraction(project["run_dir"], str(out), statistics=["mean"], write_csv=True, **kw)
    with open(done["csv"], newline="") as f:
        rows = list(csv.reader(f))
    with open(done["provenance"]) as f:
        return anndata.read_h5ad(done["h5ad"]), rows, json.load(f)


@pytest.mark.parametrize("nuclei", [False, True])
def test_a_roi_without_cells_exports_the_distribution_columns(tmp_path, nuclei):
    full, empty = tmp_path / "full", tmp_path / "empty"
    full.mkdir()
    empty.mkdir()
    chosen = dict(distribution=["median", "p90", "p95", "gini"], markers=["DAPI", "CD3"],
                  regions=["nucleus", "cytoplasm"] if nuclei else None)
    with_cells = build_project(full, nuclei=nuclei)
    none = build_project(empty, nuclei=nuclei)
    zarr.open(os.path.join(none["run_dir"], "global_mask_Full WSI.zarr"), mode="a")[:] = 0
    data, rows, prov = _export(with_cells, tmp_path / "out_full", **chosen)
    data0, rows0, prov0 = _export(none, tmp_path / "out_empty", **chosen)
    assert data.n_obs > 0 and len(rows) == data.n_obs + 1
    assert data0.n_obs == 0
    assert len(rows0) == 1 and rows0[0] == rows[0]             # every column, no row
    assert any("median" in name for name in rows0[0])
    assert list(data0.layers) == list(data.layers)
    assert list(data0.obsm) == list(data.obsm)
    assert list(data0.var_names) == list(data.var_names)

    def find(node):
        if isinstance(node, dict):
            if "total_tile_reads" in node:
                return node
            node = list(node.values())
        return next((hit for hit in map(find, node) if hit), None) if isinstance(node, list) else None
    record, record0 = find(prov), find(prov0)
    for key in ("markers", "statistics", "regions", "definitions", "budget_bytes"):
        assert record0[key] == record[key]
    assert record["total_tile_reads"] > 0
    assert record0["total_tile_reads"] == record0["unique_tiles_read"] == record0["passes"] == 0


# ── 2: the CPU picture without a graphics card ──────────────────────────

def test_the_cpu_picture_draws_with_the_scheduler_that_starts_late(app, monkeypatch):
    from block01.ui.step1_viewer_host import DeferredScheduler
    made = gpu._RecordingScheduler
    monkeypatch.setattr(gpu, "_RecordingScheduler", lambda provider, compute, raw, corrected, **kw:
                        DeferredScheduler(lambda: made(provider, compute, raw, corrected, **kw),
                                          raw, corrected, provider=provider, compute=compute))
    errors = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: errors.append(a[1]))

    class NoCard:
        def attach(self, _view):
            raise RuntimeError("no OpenGL 3.3 context on this machine")

        def dispose(self):
            pass

        setParent = lambda self, _parent: None
        deleteLater = dispose
    rig = gpu._mount(app, gpu_layer_factory=lambda _s: NoCard())
    try:
        gpu._wait(app, lambda: errors or rig.mount.layer.tiles_blitted > 0)
        assert not errors
        assert rig.mount.backend == gpu.BACKEND_CPU_FALLBACK
        assert rig.mount.layer.tiles_blitted > 0
        assert rig.schedulers[0].started
    finally:
        gpu._close(rig)


def test_asking_for_a_cache_starts_no_worker():
    from block01.ui.step1_viewer_host import DeferredScheduler
    from block01.viewer.scheduler import TileScheduler
    from block01.viewer.tile_types import RawKey
    raw, corrected = object(), object()
    deferred = DeferredScheduler(lambda: pytest.fail("started"), raw, corrected)
    for key in (RawKey.__new__(RawKey), object()):
        assert deferred._cache_for(key) is TileScheduler._cache_for(deferred, key)
    assert deferred._cache_for(RawKey.__new__(RawKey)) is raw
    assert deferred._cache_for(object()) is corrected
    assert not deferred.started


# ── 3 and 4: Step2's progress ───────────────────────────────────────────

def _shown(p):
    return p._prog_bar.value(), p._prog_lbl.text(), p._cells_lbl.text()


def _again(p):
    """What MainWindow does each time Step2 is entered."""
    p.set_roi_context(roi_id=p._roi_id, roi_dir=p._roi_dir, step2_dir=p._step2_dir)
    _pump()


def _open(p, path):
    p.set_zarr_path(path)
    _pump()


@pytest.fixture
def running(step2):
    """A 2 x 2 run on its first input, one tile done; a second input beside it."""
    p, seen, tmp_path = step2
    p._auto_tile_strategy.setChecked(False)
    p._rows_spin.setValue(2)
    p._cols_spin.setValue(2)
    p._run()
    p._worker.output_dir = str(tmp_path / "written")
    p._worker.tile_done.emit(0, 4, 5)
    p._worker.progress.emit(1, 4, "tile 2 of 4")
    _pump()
    other = str(tmp_path / "fused_two.zarr")
    zarr.open(other, mode="w", shape=(64, 64, 2), chunks=(64, 64, 2), dtype=np.uint16)[...] = 3
    return p, seen, p._zarr_path, other


@pytest.mark.parametrize("end", ["finished", "stopped", "failed"])
def test_step2_shows_the_last_result_after_leaving_and_coming_back(running, end):
    p, seen, own, other = running
    if end == "finished":
        p._worker.job_finished.emit("/run", 5)
    else:
        p._worker.error.emit("Stopped by user." if end == "stopped" else "engine died")
    _pump()
    last = _shown(p)
    assert last[1].startswith("✓ Done!  5 cells") if end == "finished" else last[1] == "✗ Error — see terminal"
    assert last[0] == (100 if end == "finished" else 25)
    _again(p)
    assert _shown(p) == last
    _open(p, other)                          # another input afterwards, and back
    assert p._old_run_lbl.isHidden()
    _open(p, own)
    assert _shown(p) == last


def test_step2_another_input_during_a_run_and_back(running):
    p, seen, own, other = running
    before = _shown(p)
    assert before == (25, "tile 2 of 4", "Total cells detected: 5")
    _open(p, other)
    assert _shown(p) == (0, "—", NO_CELLS)
    assert not p._old_run_lbl.isHidden()
    assert p._old_run_lbl.text().startswith("An older run (workspace roi_A) is still computing; ")
    assert set(p._tile_status.values()) == {"idle"}
    p._worker.tile_done.emit(1, 4, 7)         # the run goes on, unseen
    p._worker.progress.emit(2, 4, "tile 3 of 4")
    _pump()
    assert _shown(p) == (0, "—", NO_CELLS)
    _open(p, own)
    assert _shown(p) == (50, "tile 3 of 4", "Total cells detected: 12")
    assert p._old_run_lbl.isHidden()
    assert [p._tile_status[k] for k in ((0, 0), (0, 1), (1, 0))] == ["done", "done", "running"]
    p._worker.job_finished.emit("/run", 12)
    _pump()
    assert seen["done"] == ["/run"] and p._prog_lbl.text().startswith("✓ Done!  12 cells")


@pytest.mark.parametrize("end", ["finished", "stopped"])
def test_step2_a_run_ends_while_another_input_is_shown(running, end):
    p, seen, own, other = running
    _open(p, other)
    if end == "finished":
        p._worker.job_finished.emit("/run", 5)
    else:
        p._worker.error.emit("Stopped by user.")
    _pump()
    assert _shown(p) == (0, "—", NO_CELLS)
    assert ("has finished" if end == "finished" else "has stopped") in p._old_run_lbl.text()
    assert seen["marked"] == (["roi_A"] if end == "finished" else [])
    assert seen["boxes"] == [] and seen["done"] == []
    assert not p._run_active and p._btn_run.isEnabled() and not p._btn_stop.isEnabled()
    _open(p, own)                             # its own input again: how it ended
    want = (100, "✓ Done!  5 cells → /run") if end == "finished" else (25, "✗ Error — see terminal")
    assert _shown(p) == want + ("Total cells detected: 5",)
    assert p._old_run_lbl.isHidden()


def test_step2_the_next_runs_skip_plan_is_not_covered_by_the_last_run(running):
    p, seen, own, other = running
    p._worker.tile_skipped.emit(3, 4)
    p._worker.job_finished.emit("/run", 5)
    _pump()
    p._skip_plan = {"grid": [2, 2], "overlap": p._overlap_spin.value(), "auto": [1], "fractions": [1, 0, 1, 1],
                    "user_kept": set(), "user_forced": set()}
    p._draw_tile_grid()
    want = dict(p._tile_status)
    assert want[(0, 1)] == "plan_skip" and want[(1, 1)] == "idle"
    _again(p)
    assert p._tile_status == want
    assert p._prog_lbl.text().startswith("✓ Done!  5 cells")


def test_step2_a_first_input_shows_no_run(app, tmp_path):
    from block01.ui.step2_page import Step2Page
    path = str(tmp_path / "proj" / "rois" / "roi_A" / "step1" / "fused.zarr")
    zarr.open(path, mode="w", shape=(64, 64, 2), chunks=(64, 64, 2), dtype=np.uint16)[...] = 7
    p = Step2Page()
    try:
        before = _shown(p)
        _open(p, path)                        # binds roi_A on its way, before the grid is drawn
        assert p._roi_id == "roi_A" and p._zarr_path == path and p._tile_rects
        assert _shown(p) == before and p._old_run_lbl.isHidden() and p._zarr_info.isHidden()
    finally:
        p.deleteLater()


def test_step2_several_rois_another_input_and_back(step2, joint, monkeypatch):
    p, seen, tmp_path = step2
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a: pytest.fail(a[-1]))
    run, rois, params = joint
    p.set_roi_context("workspace", str(tmp_path / "rois" / "workspace"), str(tmp_path / "step2"))
    regions = {r["roi_name"]: os.path.join(run, r["zarr_name"]) for r in params["regions"]}
    p._auto_tile_strategy.setChecked(False)
    p.set_fuse_runs([dict(run=run, label="joint", zarr=regions["R1"], rois=rois, regions=regions),
                     dict(run="/runs/other", label="other", zarr=p._zarr_path, rois=[], regions={})],
                    selected=run)
    p._run()
    w = p._worker
    w.rois = rois
    w.progress.emit(0, 3, "Segmenting ROI [1/3]: R1…")
    w.tile_done.emit(0, 1, 6)
    w.progress.emit(1, 3, "✓ ROI R1: 6 cells  (cumulative: 6)")
    _pump()
    before = _shown(p)
    assert before == (33, "ROI 1/3 · R1 · grid · 6 cells so far", "Total cells detected: 6")
    p._on_fuse_activated(1)
    _pump()
    assert _shown(p) == (0, "—", NO_CELLS) and not p._old_run_lbl.isHidden()
    p._on_fuse_activated(0)
    _pump()
    assert _shown(p) == before and p._old_run_lbl.isHidden()
    w.job_finished.emit("/run", 6)
    _pump()
    last = _shown(p)
    assert last[0] == 100 and last[1].startswith("✓ Done!  6 cells")
    assert seen["boxes"][-1].startswith("Completed 3 ROIs. Total cells: 6.")
    _again(p)
    assert _shown(p) == last


# ── 5 and 6: Step4, a result handed over during a run ───────────────────

@pytest.fixture
def other(tmp_path):
    d = tmp_path / "other"
    d.mkdir()
    return build_project(d)


def _finish(page, written=None):
    if written:
        page._worker.outputs = {"h5ad": os.path.join(written, "cell_features.h5ad")}
    page._worker.go.set()
    page._worker.wait(5000)
    _pump()
    assert not page._running and len(page._announced) == 1 and not page._errors


@pytest.mark.parametrize("name", [None, "Full WSI"])
def test_step4_stays_on_a_when_a_is_chosen_again(step4, other, tmp_path, name):
    page, a, slide = step4, step4._job.run_dir, step4._open_slide
    written = str(tmp_path / "written")
    page._run()
    page.set_run(other["run_dir"], open_slide=other["slide"])
    assert not page._pending_lbl.isHidden()
    page.set_run("")                               # nothing chosen: changes nothing
    assert not page._pending_lbl.isHidden()
    page.set_run(a, name, open_slide=slide)
    assert page._pending_lbl.isHidden()
    _finish(page, written)
    assert page._job.run_dir == a
    assert page._out_edit.text() == written        # nothing waits: the folder really written


def test_step4_b_chosen_last_is_still_opened(step4, other):
    page, a, slide = step4, step4._job.run_dir, step4._open_slide
    page._run()
    page.set_run(other["run_dir"], open_slide=other["slide"])
    page.set_run(a, open_slide=slide)
    page.set_run(other["run_dir"], open_slide=other["slide"])
    _finish(page)
    assert os.path.realpath(page._job.run_dir) == os.path.realpath(other["run_dir"])


def test_step4_the_output_folder_is_the_opened_results(step4, other, tmp_path):
    from block01.workers.feature_extract_worker import default_output_dir
    page, written = step4, str(tmp_path / "written")
    page._run()
    page.set_run(other["run_dir"], open_slide=other["slide"])
    _finish(page, written)
    assert os.path.realpath(page._job.run_dir) == os.path.realpath(other["run_dir"])
    assert page._out_edit.text() == default_output_dir(page._job) != written
    assert os.path.join(written, "cell_features.h5ad") in page._announced[0]     # the box names A's file


@pytest.mark.parametrize("name, opened", [("R2", "R2"), (None, "R1"), ("R1", "R1")])
def test_step4_another_roi_of_the_same_run_still_waits(step4, tmp_path, name, opened):
    d = tmp_path / "two"
    d.mkdir()
    two = build_project(d, rois=[("R1", [0, 60, 0, 60]), ("R2", [60, 120, 60, 120])])
    page = step4
    page.set_run(two["run_dir"], "R1", open_slide=two["slide"])
    page._run()
    page.set_run(two["run_dir"], name, open_slide=two["slide"])
    assert page._pending_lbl.isHidden() is (opened == "R1")
    _finish(page)
    assert page._job.roi_name == opened
