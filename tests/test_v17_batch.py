"""v17M: `block01-batch` -- one settings file on a folder of slides.

The real command function, the real slide processes with the real (unshown)
window and its real steps; only the segmentation engine is a stand-in
(`CHILD` below, as the other Step2 tests replace it). Synthetic slides and
projects in the test's own folder only."""

import csv
import glob
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")
tifffile = pytest.importorskip("tifffile")

from block01 import batch  # noqa: E402
from block01.core import settings_file as sf  # noqa: E402
from block01.utils import run_store  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"
A = ["DAPI", "CD3", "CD8a"]                          # the settings file's slide
H, W = 320, 480

#: A slide's process: this checkout as `block01`, a threshold instead of the
#: engine, and -- by the slide's name -- a mishap.
CHILD = r'''
import importlib.util, json, os, sys, time
repo = {repo!r}
spec = importlib.util.spec_from_file_location("block01", os.path.join(repo, "__init__.py"),
                                              submodule_search_locations=[repo])
sys.modules["block01"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sys.modules["block01"])

def main():
    import numpy as np
    from scipy import ndimage
    from block01.ui import batch_slide
    from block01.workers.segment_merge_worker import SegmentMergeWorker as Worker
    loaded = batch_slide.Slide.load
    def tile(self, data, *_a, **_k):
        if "slow" in current[0]:
            time.sleep(1.5)
        return ndimage.label(np.asarray(data)[..., -1] > 0)[0].astype(np.uint32)
    current = [""]
    def load(self):
        from block01.qt import QtWidgets
        name = current[0] = os.path.basename(self.job["slide"])
        loaded(self)
        if "crash" in name:
            print("last words", flush=True)
            os._exit(7)
        if "warn" in name:
            self.window._save = lambda: QtWidgets.QMessageBox.warning(self.window, "New", "Nobody knows\nthis one.")
        if "ask" in name:
            self.window._save = lambda: QtWidgets.QDialog(self.window).exec()
    batch_slide.Slide.load = load
    Worker._segment_tile = tile
    Worker._init_segmentation_backend = lambda self, *a, **k: None
    Worker._uses_torch_backend = lambda self: False
    from block01 import batch
    batch.main()

if __name__ == "__main__":
    main()
'''


def _slide(path, names, seed=1):
    """Square cells on a grid; every marker channel is a shifted copy."""
    data = np.zeros((len(names), H, W), np.uint8)
    nucleus = names.index("DAPI")
    for y in range(12, H - 12, 24):
        for x in range(12, W - 12, 24):
            data[nucleus, y:y + 10, x:x + 10] = 200
    for i in range(len(names)):
        if i != nucleus:
            data[i] = np.roll(data[nucleus], 3 + i, axis=1) // 2 + 5
    data[:, 0, 0] = seed                              # another slide, another identity
    tifffile.imwrite(str(path), data, ome=True, tile=(64, 64), metadata={
        "axes": "CYX", "Channel": {"Name": names}, "PhysicalSizeX": 0.5, "PhysicalSizeY": 0.5,
        "PhysicalSizeXUnit": "µm", "PhysicalSizeYUnit": "µm"})
    return str(path)


def _settings(path, prob=None, radius=9, drop=(), **replace):
    parts = {
        "correction": {"method_params": {"tophat_radius": radius, "cucim_sigma": 20},
                       "channel_decisions": {"CD3": "tophat"}, "channel_params": {}},
        "intensity": {ch: {"min": 10.0, "max": 150.0, "gamma": 1.0} for ch in A},
        "fusion": {"draft": {
            "groups": {"markers": {"weight": 1.0, "members": ["CD3", "CD8a"]}},
            "group_weights": {"markers": {"CD3": 1.0, "CD8a": 0.5}},
            "nucleus": {"channel": "DAPI", "weight": 1.0}, "enabled": ["CD3", "CD8a"],
            "provenance": {"CD3": "explicit", "CD8a": "explicit"},
            "channel_weight": {"CD3": 1.0, "CD8a": 0.5}},
            "visibility": {ch: True for ch in A}, "colors": {}},
        "segmentation": {"step2": sf.segmentation_of(
            {"method": "stardist_nuclei_dapi", "params": {"prob_thresh": prob}})},
        "step4": {"statistics": ["mean"], "regions": [], "features": ["morphology"], "csv": False,
                  "spatialdata": False, "distribution": [], "markers": []}}
    parts.update(replace)
    sf.write(str(path), sf.build(
        {"slide": "slide_A.ome.tif", "pixel_size_um": [0.5, 0.5], "dtype": "uint8",
         "channels": A, "nucleus": "DAPI"}, {k: v for k, v in parts.items() if k not in drop}))
    return str(path)


#: A slide's process without the app: a result at once, then its window's closing.
QUICK = """
import json, os, sys
out = os.fdopen(os.dup(1), "w")
job = json.loads(sys.stdin.readline())
for message in ({"result": {"status": "ok", "cells": 1, "notes": ""}}, {"name": "closing", "state": "ok"}):
    out.write(json.dumps(message) + "\\n")
    out.flush()
"""


@pytest.fixture
def quick(tmp_path):
    """Two slides, their settings and QUICK."""
    (tmp_path / "slides").mkdir()
    for i in (1, 2):
        _slide(tmp_path / "slides" / f"{i}.tif", A, i)
    child = tmp_path / "quick.py"
    child.write_text(QUICK, encoding="utf-8")
    return child, (_settings(tmp_path / "s.json"), tmp_path / "slides", tmp_path / "r")


@pytest.fixture
def command(monkeypatch, tmp_path_factory, capsys):
    """run(*args, answer="y") -> (exit code, what the terminal shows)."""
    child = tmp_path_factory.mktemp("child") / "slide_process.py"
    child.write_text(CHILD.format(repo=str(REPO)), encoding="utf-8")
    popen = subprocess.Popen

    def start(cmd, *args, **kwargs):
        if batch.ONE_SLIDE in cmd:
            cmd = [cmd[0], "-u", str(run.child), batch.ONE_SLIDE]
        return popen(cmd, *args, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", start)

    def run(*args, answer="y"):
        import io
        stdin = io.StringIO(answer + "\n") if isinstance(answer, str) else None
        monkeypatch.setattr(sys, "stdin", stdin or SimpleNamespace(readline=answer))
        capsys.readouterr()
        code = batch.main([str(a) for a in args])
        return code, capsys.readouterr().out
    run.child = child
    return run


def _window():
    """The app's window in this process, to prepare a slide by hand."""
    from block01.qt import QtWidgets
    from block01.ui.main_window import MainWindow
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = MainWindow()
    w._step0._auto_open_tissue_navigator = lambda: None

    def until(done, seconds=30):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not done():
            app.processEvents()
            time.sleep(0.01)
        assert done()
    return w, until


def _prepare(slide, results, rois, cores=()):
    """A saved workspace with these ROIs, and cores [(ROI box, run?)]."""
    from block01.core.regions import document as D, geometry as G, lock as K
    from block01.qt import QtWidgets
    from block01.utils import workspace_session
    old = QtWidgets.QMessageBox.information
    QtWidgets.QMessageBox.information = staticmethod(lambda *a, **k: None)
    w, until = _window()
    try:
        page = w._step0
        page._ome_path_edit.setText(slide)
        page._out_path_edit.setText(str(results))
        page._btn_load.click()
        records = [{"name": f"ROI_{i}", "bbox_fullres": list(b), "polygon_fullres": [
            [b[2], b[0]], [b[3], b[0]], [b[3], b[1]], [b[2], b[1]]]} for i, b in enumerate(rois, 1)]
        page._roi_model.adopt(rois=records, patches=[], full_wsi_mode=False)
        for panel in page._registered_roi_overviews():
            panel.set_rois_and_patches(list(page._roi_model.rois), [], False)
        page._btn_continue.click()
        until(lambda: w.step0_done and w._update_busy_reason() is None)
        workspace = w._rm_roi_dir()
    finally:
        w.close()
        until(lambda: w._update_close_accepted)
        QtWidgets.QMessageBox.information = old
    if cores:
        doc = D.new_document(workspace_session.slide_id_of(slide), (H, W))
        for (y0, y1, x0, x1), ticked in cores:
            before = set(doc["cores"])
            D.add_drawn_core(doc, G.circle_polygon((y0 + y1) // 2, (x0 + x1) // 2, 50, (H, W)))
            D.set_core_run(doc, (set(doc["cores"]) - before).pop(), ticked)
        K.save(workspace, doc, None)
    return workspace


BOXES = [(10, 150, 10, 200), (10, 150, 240, 460), (170, 310, 10, 200)]


@pytest.fixture(scope="module")
def cohort(tmp_path_factory):
    """Folders with blanks and Chinese names: a slide without a workspace,
    one with three ROIs (the last one's core not ticked) and a renamed
    channel, one without the channel, one that is no image."""
    root = tmp_path_factory.mktemp("批量 run")
    slides = root / "我的 slides"
    (slides / "sub").mkdir(parents=True)
    _slide(slides / "full.ome.tif", A, 1)
    cores = _slide(slides / "tma.ome.tif", ["CD3", "CD8", "DAPI"], 2)
    _slide(slides / "zz_other.ome.tif", ["DAPI", "CD3", "PanCK"], 3)
    (slides / "broken.tif").write_bytes(b"no image")
    (slides / "notes.txt").write_text("x")
    _slide(slides / "sub" / "deeper.ome.tif", A, 4)
    _prepare(cores, root / "results", BOXES, [(BOXES[0], True), (BOXES[1], True), (BOXES[2], False)])
    _settings(root / "settings A.json")
    return root


def _runs(root):
    """{run folder below results: {file: (size, time)}} of every published run."""
    out = {}
    for run in glob.glob(str(root / "results" / "rois" / "*" / "runs" / "*")):
        if run_store.is_done(run):
            out[os.path.relpath(run, root / "results" / "rois")] = {
                os.path.join(d, f): (os.stat(os.path.join(d, f)).st_size, os.stat(os.path.join(d, f)).st_mtime_ns)
                for d, _s, files in os.walk(run) for f in files}
    return out


def _kinds(names):
    return sorted(pathlib.Path(n).name.split("_")[0] for n in names)


def _report(root):
    path = max(glob.glob(str(root / "results" / "batch_report_*.csv")), key=os.path.getmtime)
    with open(path, encoding="utf-8-sig", newline="") as f:
        return {row["slide"]: row for row in csv.DictReader(f)}


@pytest.fixture(scope="module")
def first(cohort):
    return {}


def _first_run(cohort, first, command, monkeypatch):
    """The cohort after one run of the command, made once."""
    if not first:
        monkeypatch.setenv(batch.CWD_ENV, str(cohort))       # relative paths, as typed there
        first["code"], first["out"] = command("settings A.json", "我的 slides", "results", "--map", "CD8a=CD8")
        first["report"] = _report(cohort)
        monkeypatch.delenv(batch.CWD_ENV)
    return cohort / "settings A.json", cohort / "我的 slides", cohort / "results", "--map", "CD8a=CD8"


# ── the check and the refusals (no slide process) ───────────────────────

def test_answer_n_shows_the_check_and_writes_nothing(cohort, command):
    before = sorted(str(p) for p in cohort.rglob("*"))
    code, out = command(cohort / "settings A.json", cohort / "我的 slides", cohort / "results", answer="")
    lines = [" ".join(line.split()) for line in out.splitlines()]
    assert code == 0 and "Settings: settings A.json Slides found: 4" in lines
    assert any(line.startswith("broken.tif SKIP cannot be read:") for line in lines)
    assert "full.ome.tif ok full slide (no ROI saved)" in lines
    assert "tma.ome.tif SKIP channel not found: CD8a" in lines
    assert "zz_other.ome.tif SKIP channel not found: CD8a" in lines
    assert "1 of 4 slides can run. Continue? [y/N]" in out.splitlines()       # a whole line
    assert "deeper" not in out and "notes" not in out and out.rstrip().endswith("Nothing was started.")
    assert sorted(str(p) for p in cohort.rglob("*")) == before


def test_map_matches_a_renamed_channel_per_slide(cohort, command):
    _code, out = command(cohort / "settings A.json", cohort / "我的 slides", cohort / "results",
                         "--map", "CD8a=CD8", answer="n")
    lines = [" ".join(line.split()) for line in out.splitlines()]
    assert "tma.ome.tif ok 3 ROIs (saved), Regions saved" in lines
    at = lines.index("full.ome.tif ok full slide (no ROI saved)")              # its own CD8a, and said
    assert lines[at + 1] == "note: --map CD8a=CD8 not used: this slide has CD8a"
    assert out.count("not used") == 1
    assert "zz_other.ome.tif SKIP channel not found: CD8a (--map: no CD8 here)" in lines


@pytest.mark.parametrize("drop, replace, said", [
    (("intensity",), {}, "Intensity"), (("fusion",), {}, "Fusion"),
    (("segmentation",), {}, "Segmentation (Step2)"),
    ((), {"intensity": {"CD3": {"min": 1.0, "max": 9.0, "gamma": 1.0}}}, "Min / Max of DAPI, Min / Max of CD8a"),
])
def test_a_file_without_what_a_run_needs_is_refused(tmp_path, command, drop, replace, said):
    (tmp_path / "slides").mkdir()
    code, out = command(_settings(tmp_path / "s.json", drop=drop, **replace), tmp_path / "slides",
                        tmp_path / "results")
    assert code == 2 and f"Missing in the settings file: {said}." in out
    assert not (tmp_path / "results").exists()


def test_wrong_arguments_are_refused(tmp_path, command):
    good = _settings(tmp_path / "s.json")
    (tmp_path / "slides").mkdir()
    for args, said in (((good, tmp_path / "slides", "r", "--map", "CD9=CD8"), "--map CD9=CD8"),
                       ((good, tmp_path / "slides", "r", "--map", "CD8a"), "write it as A=B"),
                       ((good, tmp_path / "none", "r"), "No such folder"),
                       ((good, tmp_path / "slides", good), "Not a folder"),
                       ((tmp_path / "none.json", tmp_path / "slides", "r"), "could not be read"),
                       ((good, tmp_path / "slides", "r"), "No .tif")):
        code, out = command(*args)
        assert code == 2 and said in out, out


def test_spatialdata_without_its_python_is_refused_at_once(tmp_path, command, monkeypatch):
    from block01.utils import spatialdata_python
    monkeypatch.setattr(spatialdata_python, "find", lambda *a, **k: (None, "none"))
    (tmp_path / "slides").mkdir()
    path = pathlib.Path(_settings(tmp_path / "s.json"))
    data = json.loads(path.read_text("utf-8"))
    data["parts"]["step4"]["spatialdata"] = True
    sf.write(str(path), data)
    code, out = command(path, tmp_path / "slides", tmp_path / "r")
    assert code == 2 and "no Python with spatialdata was found" in out


def test_differences_and_a_missing_step4_are_said_before_the_question(tmp_path, command):
    (tmp_path / "slides").mkdir()
    _slide(tmp_path / "slides" / "a.tif", A)
    data = json.loads(pathlib.Path(_settings(tmp_path / "s.json", drop=("step4", "correction"))).read_text("utf-8"))
    data["source"].update(pixel_size_um=[0.25, 0.25], dtype="uint16")
    sf.write(str(tmp_path / "s.json"), data)
    _code, out = command(tmp_path / "s.json", tmp_path / "slides", tmp_path / "r", answer="n")
    assert "note: Pixel size differs: 0.25 µm → 0.50 µm" in out and "note: Data type differs: uint16 → uint8" in out
    assert out.index("no Step4 settings") < out.index("Continue?")


# ── whole runs ──────────────────────────────────────────────────────────

def test_the_first_run(cohort, first, command, monkeypatch):
    ad = pytest.importorskip("anndata")
    _first_run(cohort, first, command, monkeypatch)
    out, report = first["out"], first["report"]
    assert first["code"] == 0, out
    assert "[1/2] full   correction ok   fusion ok   segmentation ok   export ok    " in out
    assert "Finished: 2 ok, 0 failed, 2 skipped.  Report: " in out
    assert list(report["full.ome.tif"]) == list(batch.COLUMNS)
    assert {n: r["status"] for n, r in report.items()} == {
        "broken.tif": "skipped", "full.ome.tif": "ok", "tma.ome.tif": "ok", "zz_other.ome.tif": "skipped"}
    assert report["zz_other.ome.tif"]["notes"].startswith("channel not found: CD8a")

    full = report["full.ome.tif"]
    a = ad.read_h5ad(full["h5ad"])
    assert a.n_obs == int(full["cells"]) == 13 * 19 and list(a.var_names) == A      # every square
    assert full["region"] == "full slide" and full["notes"] == "--map CD8a=CD8 not used: this slide has CD8a"
    assert "[Batch] information: Step0: Saved!" in pathlib.Path(full["log"]).read_text("utf-8")
    assert pathlib.Path(full["log"]).parent.name == "batch_logs" and int(full["seconds"]) >= 0

    # three ROIs in one run; the third one's core is not ticked
    tma = report["tma.ome.tif"]
    a = ad.read_h5ad(tma["h5ad"])
    assert pathlib.Path(tma["h5ad"]).parent.name == "All_ROIs"
    assert set(a.obs["roi_name"]) == {"ROI_1", "ROI_2"} and a.n_obs == int(tma["cells"]) > 0
    assert list(a.var_names) == ["CD3", "CD8", "DAPI"]
    assert tma["region"] == "3 ROIs" and "not run: ROI_3" in tma["notes"]
    # (its workspace had no results yet: the correction went into it)
    assert _kinds(k for k in _runs(cohort) if k.startswith("roi_")) == ["correct", "fuse", "quant", "segment"]


def test_the_same_command_again_does_nothing_again(cohort, first, command, monkeypatch):
    args = _first_run(cohort, first, command, monkeypatch)
    before = _runs(cohort)
    code, out = command(*args)
    assert code == 0 and out.count("already done") == 8, out
    assert _runs(cohort) == before
    report = _report(cohort)
    for name in ("full.ome.tif", "tma.ome.tif"):
        assert {k: report[name][k] for k in ("cells", "h5ad", "workspace")} == {
            k: first["report"][name][k] for k in ("cells", "h5ad", "workspace")}
        assert "already done: correction, fusion, segmentation, export" in report[name]["notes"]


def test_another_segmentation_parameter_makes_only_what_follows_it(cohort, first, command, monkeypatch):
    _file, *args = _first_run(cohort, first, command, monkeypatch)
    before = _runs(cohort)
    code, out = command(_settings(cohort / "settings B.json", prob=0.4), *args)
    after = _runs(cohort)
    assert code == 0 and {k: after[k] for k in before} == before, out
    assert _kinds(set(after) - set(before)) == ["quant", "quant", "segment", "segment"]
    assert out.count("already done") == 4


def test_another_window_keeps_the_correction(cohort, first, command, monkeypatch):
    _file, *args = _first_run(cohort, first, command, monkeypatch)
    before = _runs(cohort)
    windows = {ch: {"min": 10.0, "max": 120.0, "gamma": 1.0} for ch in A}
    code, out = command(_settings(cohort / "settings D.json", intensity=windows), *args)
    after = _runs(cohort)
    assert code == 0 and out.count("correction already done") == 2, out
    changed = [f for k in before for f, stat in before[k].items() if after[k].get(f) != stat]
    # (Save's own records of the correction it kept; no pixel, no result)
    assert {pathlib.Path(f).parent.name.split("_")[0] for f in changed} <= {"correct"}, changed
    assert {pathlib.Path(f).name for f in changed} <= {"params.json", "inputs.json", ".done"}, changed
    assert _kinds(set(after) - set(before)) == ["fuse"] * 2 + ["quant"] * 2 + ["segment"] * 2


def test_another_correction_never_rewrites_what_has_results(cohort, first, command, monkeypatch):
    _file, *args = _first_run(cohort, first, command, monkeypatch)
    before = _runs(cohort)
    other = _settings(cohort / "settings C.json", radius=5)
    code, out = command(other, *args)
    after = _runs(cohort)
    assert code == 0 and "1 of 4 slides can run." in out
    lines = [" ".join(line.split()) for line in out.splitlines()]
    assert any(line.startswith("tma.ome.tif SKIP it has results made with another background correction")
               for line in lines)
    assert "a new workspace is made, they are kept" in out
    assert {k: after[k] for k in before} == before
    new = set(after) - set(before)
    assert _kinds(new) == ["correct", "fuse", "quant", "segment"] and len({n.split(os.sep)[0] for n in new}) == 1
    # the new workspace is the newest from now on: again nothing to do
    code, out = command(other, *args)
    assert code == 0 and out.count("already done") == 4 and _runs(cohort) == after


def test_a_slide_that_fails_or_crashes_does_not_stop_the_next(tmp_path, command):
    (tmp_path / "slides").mkdir()
    for i, name in enumerate(("1_crash", "2_warn", "3_ask")):
        _slide(tmp_path / "slides" / f"{name}.ome.tif", A, i + 1)
    code, out = command(_settings(tmp_path / "s.json"), tmp_path / "slides", tmp_path / "r")
    report = _report_of(tmp_path / "r")
    assert code == 1 and [r["status"] for r in report] == ["failed"] * 3, out
    assert "(exit code 7)" in report[0]["notes"] and "last words" in pathlib.Path(report[0]["log"]).read_text("utf-8")
    assert report[1]["notes"] == "Nobody knows this one."
    assert "a window asked for an answer" in report[2]["notes"]
    assert "[2/3] 2_warn   correction ok   FAILED: Nobody knows this one." in out
    assert "Finished: 0 ok, 3 failed (1_crash: " in out


def _report_of(results):
    with open(glob.glob(str(results / "batch_report_*.csv"))[0], encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_ctrl_c_ends_the_slide_and_leaves_no_half_result(tmp_path, command, monkeypatch):
    (tmp_path / "slides").mkdir()
    _slide(tmp_path / "slides" / "1_slow.ome.tif", A, 1)
    _slide(tmp_path / "slides" / "2_next.ome.tif", A, 2)
    step, asked = batch.Progress.step, []

    def interrupted(self, name, **kwargs):
        step(self, name, **kwargs)
        if name == "segmentation" and not asked:
            asked.append(True)
            signal.raise_signal(signal.SIGINT)
    monkeypatch.setattr(batch.Progress, "step", interrupted)
    code, out = command(_settings(tmp_path / "s.json"), tmp_path / "slides", tmp_path / "r")
    slow, following = _report_of(tmp_path / "r")
    assert code == 1 and asked and slow["status"] == "failed" and slow["notes"] == "stopped by Ctrl+C", out
    assert following["status"] == "skipped" and "not started" in following["notes"]
    done = [r for r in glob.glob(str(tmp_path / "r" / "rois" / "*" / "runs" / "*")) if run_store.is_done(r)]
    assert _kinds(done) == ["correct", "fuse"]


@pytest.mark.parametrize("moment", ["step", "end"])          # its window closes; it has just ended
def test_ctrl_c_after_a_result_keeps_it_and_starts_nothing_more(quick, command, monkeypatch, moment):
    command.child, args = quick
    method, before = getattr(batch.Progress, moment), signal.getsignal(signal.SIGINT)

    def pressed(self, *a, **k):
        method(self, *a, **k)
        signal.raise_signal(signal.SIGINT)
    monkeypatch.setattr(batch.Progress, moment, pressed)
    code, out = command(*args)
    assert [r["status"] for r in _report_of(args[2])] == ["ok", "skipped"], out
    assert code == 1 and "Stopped." in out and signal.getsignal(signal.SIGINT) is before


def test_a_slide_that_cannot_be_started_does_not_stop_the_next(quick, command, monkeypatch):
    command.child, args = quick
    start, calls = subprocess.Popen, []

    def refuse_once(cmd, *a, **k):
        if batch.ONE_SLIDE in cmd:
            calls.append(cmd)
            if len(calls) == 1:
                raise OSError("no room")
        return start(cmd, *a, **k)
    monkeypatch.setattr(subprocess, "Popen", refuse_once)
    code, out = command(*args)
    report = _report_of(args[2])
    assert code == 1 and [r["status"] for r in report] == ["failed", "ok"], out
    assert "no room" in report[0]["notes"]


def test_a_report_that_cannot_be_written_is_said_with_the_summary(quick, command, monkeypatch):
    command.child, args = quick

    def full(*_a):
        raise OSError("disk full")
    monkeypatch.setattr(batch, "write_report", full)
    code, out = command(*args)
    assert code == 1 and "Finished: 2 ok, 0 failed, 0 skipped.  Report: could not be written (disk full)" in out


def test_a_long_slide_name_gives_a_short_log_name():
    long = "片" * 80 + "x"
    names = {batch.log_name(long + end, i, "20261225_120000") for i, end in enumerate(("a.tif", "b.tif"))}
    assert len(names) == 2 and all(len(n.encode("utf-8")) <= 200 and n.endswith("_20261225_120000.log") for n in names)
    assert batch.log_name("a.tif", 1, "s") == "a.tif_s.log"


def test_a_slide_replaced_after_the_check_is_not_run(tmp_path, command):
    (tmp_path / "slides").mkdir()
    path = tmp_path / "slides" / "a.ome.tif"
    _slide(path, A, 1)

    def replaced():
        _slide(path, A, 2)
        return "y\n"
    code, out = command(_settings(tmp_path / "s.json"), tmp_path / "slides", tmp_path / "r", answer=replaced)
    assert code == 1 and "FAILED: the slide file changed after the check" in out


def test_saved_cores_with_few_or_no_ticks(tmp_path, command):
    """One ROI left of two; no core ticked in two ROIs and in one: all the
    eligible ones run, and that is said. A rerun finds each result again."""
    ad = pytest.importorskip("anndata")
    (tmp_path / "slides").mkdir()
    for i, (name, ticks) in enumerate((("1_left", (True, False)), ("2_two", (False, False)), ("3_one", (False,)))):
        slide = _slide(tmp_path / "slides" / f"{name}.ome.tif", A, i + 1)
        boxes = BOXES[:len(ticks)]
        _prepare(slide, tmp_path / "r", boxes, list(zip(boxes, ticks)))
    args = _settings(tmp_path / "s.json"), tmp_path / "slides", tmp_path / "r"
    code, out = command(*args)
    left, two, one = _report_of(tmp_path / "r")
    assert code == 0, out
    assert "not run: ROI_2 — no core is ticked to run" in left["notes"]
    assert set(ad.read_h5ad(left["h5ad"]).obs["roi_name"]) == {"ROI_1"}
    assert two["notes"] == "no core was ticked: all 2 eligible cores chosen"
    assert set(ad.read_h5ad(two["h5ad"]).obs["roi_name"]) == {"ROI_1", "ROI_2"}
    assert one["notes"] == "no core was ticked: all 1 eligible cores chosen" and int(one["cells"]) > 0
    os.remove(glob.glob(str(tmp_path / "r" / "batch_report_*.csv"))[0])
    code, out = command(*args)
    assert code == 0 and out.count("already done") == 12, out
    assert "all 2 eligible cores chosen" in _report_of(tmp_path / "r")[1]["notes"]


def test_only_the_known_questions_get_a_yes():
    from block01.qt import QtWidgets
    from block01.ui.batch_slide import Boxes
    yes = QtWidgets.QMessageBox.Yes
    ask = "No TMA core is selected (no Run tick in Regions).\n\nAll 12 eligible cores will be run by default. " \
          "Cores whose numbering awaits review are still left out.\n\nContinue?"
    joint = "No core is selected in Regions. Run all eligible cores for this run only?\n" \
            "A — 3 cores\nB — grid\nC — no core is eligible (check numbering and QC in Regions)"
    boxes = Boxes()
    assert boxes.answer("question", "TMA cores", ask) == yes and boxes.answer("question", "TMA cores", joint) == yes
    assert boxes.notes == ["no core was ticked: all 12 eligible cores chosen",
                           "no core was ticked: all 3 eligible cores chosen",
                           "not run: C — no core is eligible (check numbering and QC in Regions)"]
    assert not boxes.problem
    for title, text in (("Other", ask), ("TMA cores", ask + " Really?"), ("TMA cores", joint + "\nDelete them?")):
        boxes = Boxes()
        assert boxes.answer("question", title, text) != yes and boxes.problem and not boxes.notes


# ── the launchers ───────────────────────────────────────────────────────

@pytest.mark.skipif(os.name == "nt", reason="the bash launcher is Linux's and the Mac's")
def test_the_bash_launcher_starts_the_batch(tmp_path):
    co, prefix, typed = tmp_path / "co", tmp_path / "env", tmp_path / "我的 folder"
    (co / "scripts").mkdir(parents=True)
    typed.mkdir()
    for name in ("block01", "block01-batch"):
        shutil.copy2(SCRIPTS / name, co / "scripts" / name)
    state = co / ".block01"
    (state / "pkg").mkdir(parents=True)
    (state / "run").mkdir()
    (state / "pkg" / "block01").symlink_to(co)
    (prefix / "bin").mkdir(parents=True)
    python = prefix / "bin" / "python"
    python.write_text('#!/bin/sh\n[ "$1" = -c ] && { echo; exit 0; }\n'
                      f'echo "from <${batch.CWD_ENV}>"; for a in "$@"; do echo "<$a>"; done\n'
                      'read answer; echo "answer <$answer>"; exit 3\n')
    python.chmod(0o755)
    (prefix / ".block01_install_ok").write_text("x")
    (state / "install.env").write_text(f"BLOCK01_CHECKOUT={co}\nBLOCK01_PREFIX={prefix}\n")
    env = {k: v for k, v in os.environ.items() if k != batch.CWD_ENV}
    r = subprocess.run([str(co / "scripts" / "block01-batch"), "s 1.json", "片子", "r", "--map", "A 1=B"],
                       cwd=typed, env=env, input="y\n", capture_output=True, text=True, timeout=60)
    assert r.returncode == 3, r.stderr
    assert r.stdout.splitlines() == [f"from <{typed}>", "<-m>", "<block01.batch>", "<s 1.json>", "<片子>", "<r>",
                                     "<--map>", "<A 1=B>", "answer <y>"]
    # without it, the app as before -- its output in the log, not on the pipe
    r = subprocess.run([str(co / "scripts" / "block01"), "x"], cwd=typed, env=env, input="y\n",
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 3 and r.stdout == ""
    assert "<block01.main>\n<x>" in (state / "logs" / "latest.log").read_text("utf-8")


def test_the_windows_launchers():
    cmd = (SCRIPTS / "block01-batch.cmd").read_text(encoding="ascii")
    ps1 = (SCRIPTS / "block01.ps1").read_text(encoding="ascii")
    assert f'set "{batch.CWD_ENV}=%CD%"' in cmd
    assert '-File "%~dp0block01.ps1" %*' in cmd and "exit /b %ERRORLEVEL%" in cmd
    # not through the pipe of the app's start: the question, the answer and
    # the moving line belong to the console
    entry = ps1.index("& $py -m block01.batch @AppArgs")
    assert ps1.index(f"if ($env:{batch.CWD_ENV})") < entry < ps1.index("& $py -m block01.main @AppArgs 2>&1")
    assert "|" not in ps1[entry:].splitlines()[0]
    assert ps1.index("CheckInstall $rec\n") < entry


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell"), reason="Windows PowerShell only")
def test_the_windows_command_passes_its_arguments_on(tmp_path):
    """The real .cmd and PowerShell; block01.ps1 stands in with the same
    parameter line and shows what its Python would get."""
    typed = tmp_path / "我的 folder"
    typed.mkdir()
    shutil.copy2(SCRIPTS / "block01-batch.cmd", tmp_path / "block01-batch.cmd")
    param = next(line for line in (SCRIPTS / "block01.ps1").read_text(encoding="ascii").splitlines()
                 if line.startswith("param("))
    show = tmp_path / "show.py"
    show.write_text("import json, os, sys\n"
                    f"print(json.dumps([os.environ[{batch.CWD_ENV!r}], sys.argv[1:], sys.stdin.readline()]))\n"
                    "sys.exit(3)\n", encoding="utf-8")
    (tmp_path / "block01.ps1").write_text(f'{param}\n& "{sys.executable}" "$PSScriptRoot\\show.py" @AppArgs\n'
                                          "exit $LASTEXITCODE\n", encoding="utf-8-sig")
    r = subprocess.run(["cmd", "/c", str(tmp_path / "block01-batch.cmd"), "s 1.json", "片子", "r",
                        "--map", "CD8a=CD8", "--map", "Ki67=KI67"],
                       cwd=typed, input=b"y\n", capture_output=True, timeout=120)
    assert r.returncode == 3, r.stderr
    where, args, answer = json.loads(r.stdout.decode("ascii").strip().splitlines()[-1])
    assert os.path.samefile(where, typed) and answer.strip() == "y"
    assert args == ["s 1.json", "片子", "r", "--map", "CD8a=CD8", "--map", "Ki67=KI67"]
