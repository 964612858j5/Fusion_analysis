"""Seven pre-segmentation fixes (v17, 2026-12-24), through the real buttons and signals.

1 the result in use survives a reopening when it is an earlier run's;
2 another slide clears ticks and montage; 3 Run / Save plan wait for the patch
save; 4 a late random patch never overlaps; 5 one patch per rectangle; 6 a
loaded plan keeps the selected patch; 7 Load plan checks before it changes.
"""
import json
import os
import threading
import time

import pytest

from block01.core import preseg_run, step0_handoff
from block01.core.random_patches import Generation
from block01.qt import QtWidgets
from block01.ui import main_window as mw
from block01.ui.step0.roi_context_model import Patch
from block01.utils import run_store
import test_preseg_contract as contract
from test_step1_method_plan import CP, SDX, _published_window, _settle, _state
from test_step1_preseg_run_ui import SNAP, _quiet, _vals, _window, app  # noqa: F401
from test_v17_multiroi_preseg_ui import _finished_multi_window

NOT_SAVED = "The new patch positions could not be saved; nothing was started."


def _pump(seconds=0.0, until=None):
    end = time.monotonic() + (seconds or 10.0)
    while time.monotonic() < end and not (until is not None and until()):
        QtWidgets.QApplication.processEvents()
        time.sleep(0.005)


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    """One ROI over the slide, P1 and P2, a published handoff; runs are only recorded."""
    w = _published_window(app, tmp_path, [Patch((0, 16, 0, 16), 1), Patch((16, 32, 16, 32), 2)])
    w.told, w.runs = _quiet(monkeypatch), []
    w.loader.name_map, w.loader.correction_config = {}, None
    monkeypatch.setattr(w._step0, "_warn_load_row", lambda text: None)

    class Job:
        def __init__(self, root, run, factory, **kwargs):
            w.runs.append(run)

        def start(self): pass
        def is_running(self): return False
        def close(self): pass
    monkeypatch.setattr(mw, "PresegRunJob", Job)
    w._committed_fusion_settings = lambda: json.loads(json.dumps(SNAP))
    w._preseg_methods.adopt(SDX, _vals(SDX))
    yield w
    w.close()


@pytest.fixture
def gate(monkeypatch):
    """Step0's writer waits here until the test lets it go (or makes it fail)."""
    real, opened = step0_handoff.commit_geometry_only, threading.Event()
    opened.error = None

    def commit(*args, **kwargs):
        opened.wait(20)
        if opened.error:
            raise opened.error
        return real(*args, **kwargs)
    monkeypatch.setattr(step0_handoff, "commit_geometry_only", commit)
    yield opened
    opened.set()


def _plan(w, monkeypatch, records, ticks=(), methods=None, mode="both", restore=True):
    """`Load plan…` pressed, with this plan and these answers."""
    from block01.ui.theme import dialogs
    plan = {"patches": [{"id": i, "name": f"P{i}", "bbox": list(b)} for i, b in records],
            "selected_ids": list(ticks),
            "methods": w._preseg_methods.methods() if methods is None else methods}
    monkeypatch.setattr(mw.plan_store, "list_plans", lambda *_: [{"file": "plan.json"}])
    monkeypatch.setattr(mw.plan_store, "load_plan", lambda *_: plan)
    monkeypatch.setattr(w, "_choose_preseg_plan", lambda entries, runs: entries[0])
    monkeypatch.setattr(w, "_choose_patch_restore_mode", lambda n: mode)
    monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: True)
    monkeypatch.setattr(QtWidgets.QMessageBox, "question", staticmethod(
        lambda *a, **k: QtWidgets.QMessageBox.Yes if restore else QtWidgets.QMessageBox.No))
    w._preseg_methods.btn_load.click()


def _method_names(w):
    return [b.method for b in w._preseg_methods.blocks()]


# ── 1 ───────────────────────────────────────────────────────────────────────
def _two_runs(app, tmp_path, monkeypatch):
    """Run 1 in use, then run 2 finished and on screen."""
    w, rois, first, first_dir = _finished_multi_window(app, tmp_path, monkeypatch)
    root = w._preseg_runs_root()
    second, second_dir = contract._run_on_disk(root, "cellpose_wholecell_fusion",
                                               contract.COMBOS["cellpose_wholecell_fusion"])
    second.update({k: first[k] for k in ("rois", "patches", "source")})
    preseg_run.write_run(root, second)
    for path in (first_dir, second_dir):
        run_store.publish(path)
    assert w._on_preseg_use(first["combos"][0]["combo_id"])
    w._preseg_run, w._preseg_records = second, preseg_run.load_records(second_dir)
    w._start_results_for_run(second["combos"])
    w._refresh_preseg_results()
    assert w._preseg_results.summary.text().startswith("In use: ")
    return w, first, first_dir, second, second_dir


def _reopen(w):
    """What the session file holds, put back into an empty tab."""
    saved = json.loads(json.dumps(w._step1_session_payload()["preseg"]))

    def again():
        w._preseg_run, w._preseg_records, w._preseg_selected, w._p2_params = None, {}, None, None
        w._params_source = mw.PRESEG_SOURCE
        w._preseg_results.clear()
        w._rm_restore_preseg(saved)
        return w._preseg_selected
    return again


def test_an_earlier_runs_result_in_use_comes_back(app, tmp_path, monkeypatch):
    w, first, first_dir, second, _ = _two_runs(app, tmp_path, monkeypatch)
    try:
        before = w._preseg_results.summary.text()
        assert "(from an earlier run)" in before
        reopen = _reopen(w)
        sel = reopen()
        assert sel and sel["run"]["run_id"] == first["run_id"]
        assert w._preseg_run["run_id"] == second["run_id"]
        assert w._p2_params["method"] == first["combos"][0]["method"]
        assert w._preseg_results.summary.text() == before
        w._test_snapshot["value"]["hash"] = "fh2"                  # out of date
        assert reopen() is None
        w._test_snapshot["value"]["hash"] = "fh1"
        told = _quiet(monkeypatch)
        os.rename(first_dir, first_dir + "_deleted")
        assert reopen() is None and w._preseg_run["run_id"] == second["run_id"]
        assert not told
    finally:
        w.close()


def test_the_result_in_use_comes_back_without_the_shown_run(app, tmp_path, monkeypatch):
    w, first, _, _, second_dir = _two_runs(app, tmp_path, monkeypatch)
    try:
        before = w._preseg_results.summary.text()
        os.remove(os.path.join(second_dir, run_store.DONE))        # closed before it finished
        sel = _reopen(w)()
        assert sel and sel["run"]["run_id"] == first["run_id"]
        assert w._preseg_run["run_id"] == first["run_id"]           # its results are the ones shown
        assert w._preseg_results.summary.text().splitlines()[0] == before.splitlines()[0].replace(
            " (from an earlier run)", "")
        w._test_snapshot["value"]["hash"] = "fh2"                  # other Fusion settings saved
        w._refresh_preseg_results()
        assert w._preseg_selected is None and "In use" not in w._preseg_results.summary.text()
    finally:
        w.close()


@pytest.mark.parametrize("why", ["deleted", "stale", "no state", "unreadable"])
def test_a_choice_that_cannot_come_back_leaves_generate_free(app, tmp_path, monkeypatch, why):
    w, first, first_dir, second, second_dir = _two_runs(app, tmp_path, monkeypatch)
    try:
        saved = json.loads(json.dumps(w._step1_session_payload()["preseg"]))
        if why == "deleted":
            os.rename(first_dir, first_dir + "_deleted")
        elif why == "stale":
            w._test_snapshot["value"]["hash"] = "fh2"
        elif why == "no state":
            saved = None
        else:
            with open(os.path.join(second_dir, "params.json"), "w") as f:
                f.write("{")
        # Loaded again over the live session: the old choice is still held
        # (stale: in a new window, where nothing is).
        assert w._preseg_selected is not None and w._params_source == mw.PRESEG_SOURCE
        if why == "stale":
            w._preseg_selected = None
        w._rm_restore_preseg(saved)
        assert (w._preseg_selected, w._params_source, w._p2_params) == (None, None, None)
        assert "In use" not in w._preseg_results.summary.text()
        told, reached = _quiet(monkeypatch), []
        monkeypatch.setattr(w, "_require_committed_fusion_settings", lambda *a: reached.append(1))
        w._save()                                                  # Generate, first click
        assert reached and not told
        w._params_source, w._p2_params = "loaded", {"method": SDX}     # not a chosen result's
        w._rm_restore_preseg(saved)
        assert (w._params_source, w._p2_params) == ("loaded", {"method": SDX})
    finally:
        w.close()


# ── 2 ───────────────────────────────────────────────────────────────────────
def test_another_slide_clears_ticks_and_montage_the_same_slide_keeps_ticks(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    try:
        patches = list(w._all_patches)

        def fill():
            w._on_patches(patches)
            w._preseg_patches.tiles()[0].set_checked(False)
            w._show_montage_patches()
            w._preseg_montage.set_result("c", w._preseg_montage.bboxes()[0], "ok", 3)
            w._montage_outlined[("run", "task")] = {}

        def montage():
            return w._preseg_montage.bboxes(), w._preseg_montage.results, w._montage_outlined
        fill()
        w._step0.handoff_invalidated.emit({
            "step0_manifest_path": w.step0_output["step0_manifest_path"], "reason": "roi_changed"})
        assert w._all_patches == [] and montage() == ([], {}, {})
        w._on_patches(patches)
        assert w._preseg_patches.selected_ids() == [2]
        fill()
        w._step0.dataset_committed.emit({"gen": w._dataset_gen_seen + 1,
                                         "ome_path": str(tmp_path / "other.ome.tif")})
        assert montage() == ([], {}, {}) and w._preseg_patches.tiles() == []
        w._on_patches(patches)                                     # the new slide's own P1, P2
        assert w._preseg_patches.selected_ids() == [1, 2]
    finally:
        w.close()


# ── 3 ───────────────────────────────────────────────────────────────────────
MOVED = [(1, (40, 56, 40, 56)), (2, (16, 32, 16, 32))]


def test_run_waits_for_the_new_positions_and_starts_once(win, gate, monkeypatch):
    _plan(win, monkeypatch, MOVED, [1], mode="replace")
    win._preseg_methods.btn_run.click()
    win._preseg_methods.btn_run.click()
    _pump(0.4)
    assert win.runs == []
    gate.set()
    _pump(until=lambda: win.runs)
    _pump(0.4)
    assert [[p["bbox"] for p in r["patches"]] for r in win.runs] == [[[40, 56, 40, 56]]]


def test_run_waits_for_the_signal_of_a_finished_save(win, monkeypatch):
    """The file is written; the signal that brings the patches here is still queued."""
    _plan(win, monkeypatch, MOVED, [1], mode="replace")
    assert win._step0._geometry_persist_worker.wait_idle()
    assert win._step0.geometry_ready_for_consumers()
    win._preseg_methods.btn_run.click()
    assert win.runs == []
    _pump(until=lambda: win.runs)
    assert [p["bbox"] for p in win.runs[0]["patches"]] == [[40, 56, 40, 56]]


def test_a_failed_save_starts_nothing_and_says_so(win, gate, monkeypatch):
    gate.error = OSError("disk full")
    _plan(win, monkeypatch, MOVED, [1], mode="replace")
    win._preseg_methods.btn_run.click()
    gate.set()
    _pump(until=lambda: NOT_SAVED in win.told)
    _pump(0.4)
    assert win.runs == [] and win.told.count(NOT_SAVED) == 1


def test_another_dataset_cancels_the_waiting_run(win, gate, monkeypatch):
    _plan(win, monkeypatch, MOVED, [1], mode="replace")
    win._preseg_methods.btn_run.click()
    win._step0.dataset_committed.emit({"gen": win._dataset_gen_seen + 1, "ome_path": "/other.ome.tif"})
    gate.set()
    _pump(0.6)
    assert win.runs == [] and NOT_SAVED not in win.told


def test_leaving_the_page_cancels_the_waiting_run_and_plan(win, gate, monkeypatch):
    saved = []
    monkeypatch.setattr(mw.plan_store, "save_plan",
                        lambda folder, methods, patches, *a: saved.append(patches) or "plan.json")
    _plan(win, monkeypatch, MOVED, [1], mode="replace")
    win._preseg_methods.btn_run.click()
    win._preseg_methods.btn_save.click()
    win._set_step_active(2)
    _pump(0.4)
    gate.set()
    _settle(win)
    _pump(0.4)
    assert win.runs == [] and saved == [] and NOT_SAVED not in win.told
    win._set_step_active(1)
    win._preseg_methods.btn_run.click()
    assert [p["bbox"] for p in win.runs[0]["patches"]] == [[40, 56, 40, 56]]


def test_save_plan_waits_too_but_not_before_the_first_step0_save(win, gate, monkeypatch):
    saved = []
    monkeypatch.setattr(mw.plan_store, "save_plan",
                        lambda folder, methods, patches, *a: saved.append(patches) or "plan.json")
    _plan(win, monkeypatch, MOVED, [1], mode="replace")
    win._preseg_methods.btn_save.click()
    assert saved == []
    gate.set()
    _pump(until=lambda: saved)
    assert [p["bbox"] for p in saved[0]] == [list(box) for _, box in MOVED]
    # no published handoff to write to: nothing to wait for, as before
    win._step0._roi_context = None
    win._step0.add_patches([(80, 96, 80, 96)])
    assert _settle(win) == "staged"
    win._preseg_methods.btn_save.click()
    assert len(saved) == 2


# ── 4 ───────────────────────────────────────────────────────────────────────
def test_a_random_patch_over_one_added_meanwhile_is_dropped_and_counted(win, monkeypatch):
    notices = []
    monkeypatch.setattr(win, "_random_patches_notice", lambda text, **k: notices.append(text))
    monkeypatch.setattr(win, "_random_patch_cores", lambda roi: (None, None, ""))
    monkeypatch.setattr(win._random_patch_job, "start", lambda request: True)
    type(win.loader).read_region_lowres = lambda *a, **k: None

    def random(boxes):
        win._preseg_patches.random_requested.emit(len(boxes), 16, 16)
        yield
        win._random_patch_job.finished.emit({
            "loader": win.loader, "dataset_gen": win._dataset_gen_seen, "error": "",
            "generation": Generation(patches=boxes, requested=len(boxes))})
    asked = random([(40, 56, 40, 56), (80, 96, 80, 96)])
    next(asked)
    win._step0.add_patches([(50, 66, 50, 66)])                     # drawn while they are generated
    next(asked, None)
    _settle(win)
    assert [tuple(p) for p in win._all_patches][2:] == [(50, 66, 50, 66), (80, 96, 80, 96)]
    assert len(notices) == 1 and notices[0].startswith("Only 1 of 2 patches could be placed inside the ROI")
    asked = random([(100, 116, 100, 116)])
    next(asked)
    next(asked, None)
    assert len(notices) == 1


# ── 5 ───────────────────────────────────────────────────────────────────────
def test_a_plan_patch_in_the_place_of_another_is_not_added_twice(win, monkeypatch):
    win._preseg_patches.set_selected_ids([2])
    new = (40, 56, 40, 56)
    _plan(win, monkeypatch, [(5, (0, 16, 0, 16)), (6, new), (7, new)], [5, 7])
    _settle(win)
    assert _state(win) == [(1, "P1", (0, 16, 0, 16)), (2, "P2", (16, 32, 16, 32)), (6, "P6", new)]
    assert win._preseg_patches.selected_ids() == [1, 6]
    assert not any("do not exist" in text for text in win.told)
    win._preseg_methods.btn_run.click()
    assert [t["patch_bbox"] for t in win.runs[0]["tasks"]] == [[0, 16, 0, 16], list(new)]


def test_a_tick_goes_to_the_patch_at_the_place_even_if_its_id_moved(win, monkeypatch):
    page, place = win._step0, (0, 16, 0, 16)
    page.delete_patches([1])
    page.overview.restore_patch_records([{"id": 1, "bbox": [40, 56, 40, 56]}])      # P1 elsewhere now
    page.add_patches([place])                                                   # P3 where it was
    _settle(win)
    assert [(p.id, tuple(p)) for p in win._all_patches][1:] == [(1, (40, 56, 40, 56)), (3, place)]
    _plan(win, monkeypatch, [(1, place), (2, (64, 80, 64, 80))], [1, 2])
    _settle(win)
    assert win._preseg_patches.selected_ids() == [2, 3]          # nobody is at P2's place: P2 itself
    assert not any("do not exist" in text for text in win.told)


# ── 6 ───────────────────────────────────────────────────────────────────────
def test_a_plan_keeps_the_selected_patch_a_drawn_one_is_selected(win, monkeypatch):
    def selected():
        return win._all_patches[win._preview_patch_idx].id
    win._select_preview_patch(0)
    _plan(win, monkeypatch, [(1, (0, 16, 0, 16)), (2, (16, 32, 16, 32)), (5, (40, 56, 40, 56))],
          [5], mode="replace")
    _settle(win)
    assert [p.id for p in win._all_patches] == [1, 2, 5] and selected() == 1
    win._step0.overview.add_patch_rect(80, 96, 80, 96)
    _settle(win)
    assert selected() == win._all_patches[-1].id == 6


@pytest.mark.parametrize("first", ["plan", "drawn"])
def test_a_patch_drawn_into_the_plans_publication_is_selected(win, gate, monkeypatch, first):
    """One publication brings both; then one whose plan patch IS the drawn one."""
    win._select_preview_patch(0)
    drawn = (80, 96, 80, 96)
    if first == "plan":
        _plan(win, monkeypatch, [(5, (40, 56, 40, 56))], [5])
        win._step0.overview.add_patch_rect(*drawn)
    else:
        win._step0.overview.add_patch_rect(*drawn)
        _plan(win, monkeypatch, [(9, drawn)], [9])
    gate.set()
    _settle(win)
    assert tuple(win._all_patches[win._preview_patch_idx]) == drawn


# ── 7 ───────────────────────────────────────────────────────────────────────
def test_a_refused_plan_changes_nothing_with_one_roi(win, monkeypatch):
    methods = win._preseg_methods.methods()
    win._preseg_methods.set_methods([])
    win._preseg_methods.adopt(CP, _vals(CP))
    win._preseg_patches.set_selected_ids([2])
    before = _state(win), [dict(p) for p in win._step0.overview._patches]
    records = [(5, (40, 56, 40, 56)), (6, (300, 316, 0, 16))]
    _plan(win, monkeypatch, records, [1, 5], methods=methods, mode="replace")
    _settle(win)
    assert win.told == ["Each patch centre must be inside exactly one ROI; no patches were changed."]
    assert (_state(win), win._step0.overview._patches) == before
    assert _method_names(win) == [CP] and win._preseg_patches.selected_ids() == [2]
    # without the patches the plan's methods and ticks still load
    _plan(win, monkeypatch, records, [1], methods=methods, restore=False)
    assert _method_names(win) == [SDX] and win._preseg_patches.selected_ids() == [1]
    assert _state(win) == before[0]


def test_several_rois_no_to_the_patches_still_loads_the_methods(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=2)
    try:
        told = _quiet(monkeypatch)
        w._rois = [dict(name="A", bbox_fullres=[0, 64, 0, 64], polygon_fullres=None),
                   dict(name="B", bbox_fullres=[64, 128, 64, 128], polygon_fullres=None)]
        w._preseg_methods.adopt(SDX, _vals(SDX))
        methods = w._preseg_methods.methods()
        w._preseg_methods.set_methods([])
        foreign = [(5, (0, 16, 100, 116))]
        _plan(w, monkeypatch, foreign, methods=methods, mode="replace")
        assert told == ["Every plan patch must belong to one ROI; no patches were changed."]
        assert _method_names(w) == []
        _plan(w, monkeypatch, foreign, methods=methods, restore=False)
        assert _method_names(w) == [SDX] and len(told) == 1
        assert [p.id for p in w._all_patches] == [1, 2]
    finally:
        w.close()


def test_one_roi_asks_before_replacing_a_patch_that_is_not_used(win, monkeypatch):
    """Its only patch reaches out of the ROI's box: Step1 does not list it, Replace would delete it."""
    y1 = win._rois[0]["bbox_fullres"][1]
    win._step0.overview.clear_patches()
    win._step0.add_patches([(y1 - 12, y1 + 4, 0, 16)])
    _settle(win)
    assert win._all_patches == [] and len(win._step0.overview._patches) == 1
    held = [dict(p) for p in win._step0.overview._patches]
    plan = [(7, (40, 56, 40, 56))]
    _plan(win, monkeypatch, plan, mode=None)                       # asked: Cancel
    assert win._step0.overview._patches == held
    _plan(win, monkeypatch, plan, mode="both")
    assert [p["id"] for p in win._step0.overview._patches] == [held[0]["id"], 7]
