"""Step0 keeps its own Min/Max/Gamma: the page, the ONE Intensity window and
the workspace records.

User ruling 2026-10-27 (docs/v17_step0_own_ranges_plan.md): Step0's windows
(STEP0) are its own; Step1/2/3/Regions share one set (SHARED). The Intensity
window edits the table of the step on screen. An Intensity-only Step0 Save
does not touch SHARED; Step1's uncommitted windows survive a restart.

Own module: page-heavy PyQt suites crash pyqtgraph offscreen when combined.
"""

import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")

from block01.qt import QtWidgets  # noqa: E402

from block01.core import display_identity as di  # noqa: E402
from block01.core.display_identity import SHARED_TABLE, STEP0_TABLE  # noqa: E402
from block01.core.display_mapping import seed_display_range  # noqa: E402
from block01.ui.step0 import step0_page as sp  # noqa: E402
from block01.utils import channel_remap_config as crc  # noqa: E402
from block01.utils import run_store as rs  # noqa: E402

from test_step0_background_correction_tab import _GpuPathLoader, app  # noqa: E402,F401

A = di.DatasetIdentity("/tmp/own_windows_page_A.ome.tiff", "1:1")

_RNG = np.random.default_rng(7)
PIXELS = {
    "DAPI": _RNG.uniform(10, 200, (64, 64)).astype(np.float32),
    "CD3": _RNG.uniform(5, 900, (64, 64)).astype(np.float32),
    # a float channel whose whole range is below one: the canonical seed must
    # not be widened to `lo + 1` the way the editor's own seed is
    "CD20": _RNG.uniform(0.2, 0.8, (64, 64)).astype(np.float32),
}


def _page(app):
    page = sp.Step0Page()
    page.loader = _GpuPathLoader()
    page.patches = [(0, 32, 0, 32)]
    page.current_patch_idx = 0
    page.nucleus_channel = "DAPI"
    page._rebuild_channel_list()
    page.current_channel = "CD3"
    page.display.state.bind(A)
    page._slide_lowres_array = (lambda ch, blocking=False, resident_only=False:
                                PIXELS.get(ch))
    page._sync_step0_to_workbench()
    page._cond_workbench.set_pixel_provider(lambda ch: PIXELS.get(ch))
    return page


def _win(params):
    return (float(params["min"]), float(params["max"]), float(params.get("gamma", 1.0)))


def _record(page, table, ch):
    p = page._records(table)["params"].get(ch)
    return None if p is None else _win(p)


def _type(wb, ch, lo=None, hi=None):
    """Type into the Intensity window's spin boxes, as a user does."""
    wb.set_active_channel(ch)
    if hi is not None:
        wb._sp_max.setValue(float(hi))
    if lo is not None:
        wb._sp_min.setValue(float(lo))
    QtWidgets.QApplication.processEvents()


# ── Step0's own writes ─────────────────────────────────────────────────────

def test_a_step0_window_reaches_the_shared_table(app):
    page = _page(app)
    state = page.display.state
    state.set_mapping("CD3", 50, 400, origin="step1")
    page.set_display_mapping("CD3", 100, 900, 1.2)
    assert state.mapping("CD3") == state.mapping("CD3", table=STEP0_TABLE) == (100., 900., 1.2)
    assert _record(page, SHARED_TABLE, "CD3") == (100., 900., 1.2)


# ── the ONE Intensity window ───────────────────────────────────────────────

def test_the_intensity_window_edits_the_same_window_in_each_step(app):
    page = _page(app)
    state, wb = page.display.state, page._cond_workbench
    page.set_display_mapping("CD3", 100, 900, 1)
    for scope, high in (("step1", 300), ("regions", 250), ("step0", 200)):
        state.set_scope(scope)
        _type(wb, "CD3", hi=high)
        assert state.mapping("CD3")[1] == high
        assert _record(page, STEP0_TABLE, "CD3")[1] == high


def test_a_lazy_load_seeds_every_table_with_the_canonical_window(app):
    page = _page(app)
    wb = page._cond_workbench
    expected = seed_display_range(PIXELS["CD20"])
    assert expected[1] - expected[0] < 1.0        # the case the clamp got wrong

    wb.set_active_channel("CD20")                 # the provider delivers here
    QtWidgets.QApplication.processEvents()

    for table in (STEP0_TABLE, SHARED_TABLE):
        got = _record(page, table, "CD20")
        assert got == pytest.approx((expected[0], expected[1], 1.0)), table
        assert "CD20" not in page._records(table)["user_adjusted"], table
    assert _win(wb._params["CD20"]) == pytest.approx((expected[0], expected[1], 1.0))


def test_late_pixels_do_not_override_the_shared_user_window(app):
    page = _page(app)
    page.set_display_mapping("CD20", .25, .5, 1)
    page.display.state.set_scope("step1")
    page._cond_workbench.set_active_channel("CD20")
    QtWidgets.QApplication.processEvents()
    assert _record(page, SHARED_TABLE, "CD20") == (.25, .5, 1.)
    assert _win(page._cond_workbench._params["CD20"]) == (.25, .5, 1.)


def test_a_rebuild_of_the_window_keeps_the_shared_value(app):
    page = _page(app)
    page.set_display_mapping("CD3", 100, 900, 1)
    page.display.state.set_mapping("CD3", 50, 400, origin="step1")
    page._sync_step0_to_workbench()
    assert _record(page, STEP0_TABLE, "CD3") == (50., 400., 1.)
    assert _win(page._cond_workbench._params["CD3"]) == (50., 400., 1.)


def test_step0_save_and_step1_draft_export_the_same_windows(app):
    page = _page(app)
    page.set_display_mapping("CD3", 100, 900, 1)
    page.display.state.set_mapping("CD3", 50, 400, origin="step1")
    assert _win(page._step0_save_params()["CD3"]) == (50., 400., 1.)
    assert _win(page.display_mapping_draft()["CD3"]) == (50., 400., 1.)


# ── the workspace: drafts, reopen, Q2a, handoff ────────────────────────────

SAVED = {"CD3": {"min": 10.0, "max": 100.0, "gamma": 1.0},
         "CD20": {"min": 0.3, "max": 0.6, "gamma": 1.0}}


def _workspace(page, tmp_path, monkeypatch, run="rois/ws/runs/correct_a",
               saved=None):
    ws = tmp_path / "proj" / "rois" / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "roi_manifest.json").write_text("{}")
    (tmp_path / "proj" / "project_manifest.json").write_text("{}")
    sess = rs.load_session(str(ws))
    sess["editing"] = {"correct_run": run, "geometry_revision": 0}
    rs.save_session(str(ws), sess)
    page._roi_context = {"roi_dir": str(ws)}
    remap = {"channels": dict(saved if saved is not None else SAVED)}
    monkeypatch.setattr(crc, "load_channel_remap_config", lambda _p: remap)
    return str(ws), remap


def test_reopen_prefers_step0_draft_over_saved_remap(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws, {"intensity": {"CD3": {"min": 7., "max": 70.}}})
    assert page.display.state.mapping("CD3")[:2] == (7., 70.)
    assert page.display.state.mapping("CD3", table=STEP0_TABLE)[:2] == (7., 70.)
    assert "CD3" not in page._records()["user_adjusted"]


def test_committed_windows_fill_only_missing_values(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch, saved={"CD3": SAVED["CD3"]})
    page._restore_workspace_windows(ws, None)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    assert page.adopt_intensity({"CD3": {"min": 1., "max": 11.}, "CD20": {"min": .1, "max": .2}})
    assert page.display.state.mapping("CD3")[:2] == (10., 100.)
    assert page.display.state.mapping("CD20")[:2] == (.1, .2)
    assert not page.adopt_intensity({"CD20": {"min": .3, "max": .4}})


def test_the_shared_record_comes_back_and_q2a_then_adopts_nothing(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws, None)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    page.display.state.set_mapping("CD3", 33.0, 333.0, origin="step1")
    assert page.rm_save_shared_windows() is True
    record = rs.load_session(ws)["drafts"]["shared_windows"]
    assert record["edited_against"] == {"correct_run": "rois/ws/runs/correct_a"}
    assert set(record["params"]) >= {"CD3", "CD20"}            # the WHOLE table
    assert record["user_adjusted"] == ["CD3"]

    again = _page(app)
    _workspace(again, tmp_path, monkeypatch)
    again._restore_workspace_windows(ws, None)
    state = again.display.state
    assert state.mapping("CD3")[:2] == (33.0, 333.0)
    assert state.mapping("CD20")[:2] == (0.3, 0.6)
    assert again.adopt_intensity({"CD3": {"min": 1.0, "max": 11.0}}, origin="t") is False
    assert state.mapping("CD3")[:2] == (33.0, 333.0)


def test_a_shared_record_of_another_correct_run_is_not_restored(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws, None)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    page.display.state.set_mapping("CD3", 33.0, 333.0, origin="step1")
    page.rm_save_shared_windows()

    again = _page(app)
    _workspace(again, tmp_path, monkeypatch, run="rois/ws/runs/correct_b")
    again._restore_workspace_windows(ws, None)

    assert again.display.state.mapping("CD3")[:2] == (10.0, 100.0)


def test_an_intensity_only_save_keeps_unified_window_across_restart(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, remap = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws, None)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    page.set_display_mapping("CD3", 500, 800, 1)
    assert page.rm_save_shared_windows()
    again = _page(app)
    _workspace(again, tmp_path, monkeypatch, saved=remap["channels"])
    again._restore_workspace_windows(ws, None)
    assert again.display.state.mapping("CD3")[:2] == (500., 800.)


@pytest.mark.parametrize("regions_edit", [False, True])
def test_an_old_project_keeps_its_committed_windows_across_close_and_reopen(
        app, tmp_path, monkeypatch, regions_edit):
    """Migration: committed fusion settings and NO shared record. Reopen
    adopts the committed windows at once, so a close before Step1 (or after a
    Regions edit) records them rather than the handoff's."""
    committed = {"CD3": {"min": 1.0, "max": 11.0}, "CD20": {"min": 0.1, "max": 0.2}}
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws, None)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    page.adopt_intensity(committed, origin="reopen")
    if regions_edit:
        page.display.state.set_mapping("CD20", 0.4, 0.7, origin="regions")
    assert page.rm_save_shared_windows()                      # close before Step1

    again = _page(app)
    _workspace(again, tmp_path, monkeypatch)
    again._restore_workspace_windows(ws, None)
    again.adopt_intensity(committed, origin="reopen")
    again.adopt_intensity(committed, origin="Step1 entry")

    state = again.display.state
    assert state.mapping("CD3")[:2] == (10.0, 100.0)
    assert state.mapping("CD20")[:2] == ((0.4, 0.7) if regions_edit else (0.3, 0.6))
    assert state.mapping("CD3", table=STEP0_TABLE)[:2] == (10.0, 100.0)


def test_the_step0_draft_keeps_old_intensity_until_migration_succeeds(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    sess = rs.load_session(ws)
    sess = rs.put_draft(sess, "step0", {"edited_against": sess["editing"], "intensity": {"CD3": {"min": 7., "max": 70.}}})
    rs.save_session(ws, sess)
    page._restore_workspace_windows(ws, sess["drafts"]["step0"])
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    monkeypatch.setattr(page, "_build_config", lambda: {"channel_decisions": {}})
    monkeypatch.setattr(page, "_clean_correction_config", lambda c: c)
    assert page.rm_save_draft()
    assert rs.load_session(ws)["drafts"]["step0"]["intensity"]["CD3"]["max"] == 70.
    assert page.rm_save_shared_windows()
    drafts = rs.load_session(ws)["drafts"]
    assert "intensity" not in drafts["step0"]
    assert drafts["shared_windows"]["unified"] is True


def test_a_new_correct_run_preserves_the_unified_window(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws, None)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    page.set_display_mapping("CD3", 100, 900, 1)
    page.display.state.set_mapping("CD3", 50, 400, origin="step1")
    assert page.rm_save_shared_windows()
    record = rs.load_session(ws)["drafts"]["shared_windows"]
    assert record["params"]["CD3"]["max"] == 400.
    assert page.display.state.mapping("CD3", table=STEP0_TABLE) == (50., 400., 1.)


def test_only_a_new_correct_run_counts_as_a_new_handoff(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch, run="")

    def correct_run():
        run = rs.new_run(ws, "correct")
        os.makedirs(os.path.join(run, "corrected_channels.zarr"))
        rs.write_params(run, {"kind": "correct", "corrected": {}})
        rs.write_inputs(run, None, slide_id="s1")
        rs.publish(run)
        return {"corrected_zarr_path": os.path.join(run, "corrected_channels.zarr")}

    first = correct_run()
    assert page._rm_note_editing(first) is True                 # first handoff
    assert page._rm_note_editing(first) is False                # Intensity-only
    session = rs.load_session(ws)
    unrelated = {"edited_against": {"correct_run": "another", "geometry_revision": 0},
                 "intensity": {"CD3": {"min": 3., "max": 99.}}}
    rs.save_session(ws, rs.put_draft(session, "step0", unrelated))
    second = correct_run()
    assert page._rm_note_editing(second) is True                # new pixels
    session = rs.load_session(ws)
    assert session["drafts"]["step0"] == unrelated
    assert session["editing"]["correct_run"].endswith(
        os.path.basename(os.path.dirname(second["corrected_zarr_path"])))


def test_another_workspace_on_the_same_slide_starts_from_its_own_windows(app, tmp_path, monkeypatch):
    page = _page(app)
    a = {**SAVED, "DAPI": {"min": 5., "max": 55.}}
    ws_a, _ = _workspace(page, tmp_path / "a", monkeypatch, saved=a)
    page._restore_workspace_windows(ws_a, None)
    assert page.display.state.mapping("DAPI")[:2] == (5., 55.)
    page.display.state.set_mapping("CD3", 33, 333, origin="step1")
    ws_b, _ = _workspace(page, tmp_path / "b", monkeypatch, run="rois/ws/runs/correct_b")
    page._restore_workspace_windows(ws_b, None)
    assert page.display.state.mapping("CD3")[:2] == (10., 100.)
    assert page.display.state.mapping("DAPI") is None
    assert not page.adopt_intensity({"CD3": {"min": 1., "max": 11.}})
    _workspace(page, tmp_path / "a", monkeypatch, saved=a)
    page._restore_workspace_windows(ws_a, None)
    assert page.display.state.mapping("CD3")[:2] == (10., 100.)
    assert page.display.state.mapping("DAPI")[:2] == (5., 55.)


def test_migration_merges_all_channels_and_is_idempotent(app, tmp_path, monkeypatch, capsys):
    page = _page(app)
    names = [f"M{i}" for i in range(57)]
    monkeypatch.setattr(page, "_conditioning_channels", lambda: names)
    saved = {ch: {"min": 9.1, "max": 127., "gamma": 1.} for ch in names}
    ws, _ = _workspace(page, tmp_path, monkeypatch, saved=saved)
    sess = rs.load_session(ws)
    shared = {ch: {"min": 1., "max": 77.4, "gamma": 1.} if i < 50 else saved[ch]
              for i, ch in enumerate(names)}
    sess = rs.put_draft(sess, "shared_windows", {"edited_against": {"correct_run": sess["editing"]["correct_run"]},
                                                   "params": shared, "user_adjusted": ["M0"]})
    sess = rs.put_draft(sess, "step0", {"edited_against": sess["editing"],
                                         "intensity": {"M0": {"min": 2., "max": 100.},
                                                       "M1": {"min": 3., "max": 101.}}})
    rs.save_session(ws, sess)
    page._restore_workspace_windows(ws, sess["drafts"]["step0"])
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    assert len(page._records()["params"]) == 57
    assert page.display.state.mapping("M0")[:2] == (1., 77.4)
    assert page.display.state.mapping("M1")[:2] == (3., 101.)
    assert page.display.state.mapping("M2")[:2] == (9.1, 127.)
    assert "previous_differences=50" in capsys.readouterr().out
    assert page.rm_save_shared_windows(migration_only=True)
    migrated = rs.load_session(ws)
    assert migrated["drafts"]["shared_windows"]["unified"] is True
    assert "intensity" not in migrated["drafts"]["step0"]
    before = (tmp_path / "proj" / "rois" / "ws" / "session.json").read_bytes()
    page._restore_workspace_windows(ws, migrated["drafts"]["step0"])
    page._windows_workspace = (ws, migrated["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    assert page.rm_save_shared_windows(migration_only=True)
    assert (tmp_path / "proj" / "rois" / "ws" / "session.json").read_bytes() == before
    assert "previous_differences=" not in capsys.readouterr().out


def test_failed_migration_keeps_old_intensity_on_disk(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    sess = rs.load_session(ws)
    draft = {"edited_against": sess["editing"], "intensity": {"CD3": {"min": 7., "max": 70.}}}
    rs.save_session(ws, rs.put_draft(sess, "step0", draft))
    page.set_display_mapping("CD3", 100., 900., 1.)  # workspace A
    page._restore_workspace_windows(ws, draft)
    page._windows_workspace = (ws, sess["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    real_save = rs.save_session
    monkeypatch.setattr(rs, "save_session", lambda *_: (_ for _ in ()).throw(OSError("write failed")))
    failures = []
    assert not page.rm_save_shared_windows(failures)
    assert failures == ["the shared Intensity windows"]
    monkeypatch.setattr(rs, "save_session", real_save)
    monkeypatch.setattr(page, "_build_config", lambda: {"channel_decisions": {}})
    monkeypatch.setattr(page, "_clean_correction_config", lambda c: c)
    assert page.rm_save_draft()
    assert rs.load_session(ws)["drafts"]["step0"]["intensity"] == draft["intensity"]
    assert page.rm_save_shared_windows()
    assert "intensity" not in rs.load_session(ws)["drafts"]["step0"]


def test_shared_write_requires_the_accepted_workspace_and_run(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    page._restore_workspace_windows(ws)
    before = (tmp_path / "proj/rois/ws/session.json").read_bytes()
    for binding in (None, (ws, None), (ws, "other"), (str(tmp_path), "rois/ws/runs/correct_a")):
        page._windows_workspace = binding
        assert not page.rm_save_shared_windows(migration_only=True)
        assert (tmp_path / "proj/rois/ws/session.json").read_bytes() == before


def test_public_dapi_window_updates_both_roles(app):
    page = _page(app)
    page.set_display_mapping("DAPI", 0., 40., .7)
    assert page.display.state.mapping("DAPI") == (0., 40., .7)
    assert page.display.state.mapping("DAPI", nucleus=True) == (0., 40., .7)


def test_full_parameters_change_notifies_when_window_triple_is_unchanged(app):
    page = _page(app)
    page.set_display_mapping("CD3", 10., 100., 1.)
    page._records()["params"]["CD3"]["auto"] = True
    heard = []
    page.display.state.mapping_changed.connect(heard.append)
    page.set_display_mapping("CD3", 10., 100., 1.)
    assert page.display.state.mapping("CD3") == (10., 100., 1.)
    assert page._records()["params"]["CD3"]["auto"] is False
    assert heard == ["CD3"]


def test_migration_without_manual_edits_prefers_published_windows(app, tmp_path, monkeypatch):
    page = _page(app)
    names = ["UBE2C"] + [f"M{i}" for i in range(56)]
    monkeypatch.setattr(page, "_conditioning_channels", lambda: names)
    saved = {ch: {"min": 9.1, "max": 127., "gamma": 1.} for ch in names}
    ws, _ = _workspace(page, tmp_path, monkeypatch, saved=saved)
    sess = rs.load_session(ws)
    sess = rs.put_draft(sess, "shared_windows", {
        "edited_against": {"correct_run": sess["editing"]["correct_run"]},
        "params": {ch: {"min": 1., "max": 77.4, "gamma": 1.} for ch in names},
        "user_adjusted": []})
    rs.save_session(ws, sess)
    page._restore_workspace_windows(ws)
    page._windows_workspace = (ws, rs.load_session(ws)["editing"]["correct_run"])
    # This unit fixture represents an accepted workspace handoff.
    page._remerge_draft_on_accept = None
    assert page.display.state.mapping("UBE2C") == (9.1, 127., 1.)
    assert page.rm_save_shared_windows(migration_only=True)
    assert len(rs.load_session(ws)["drafts"]["shared_windows"]["params"]) == 57


def test_rejected_open_does_not_migrate_pending_windows(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    sess = rs.load_session(ws)
    draft = {"edited_against": sess["editing"], "intensity": {"CD3": {"min": 7., "max": 70.}}}
    rs.save_session(ws, rs.put_draft(sess, "step0", draft))
    page.set_display_mapping("CD3", 100., 900., 1.)  # workspace A
    page._restore_workspace_windows(ws, draft)
    assert page.display.state.mapping("CD3")[:2] == (7., 70.)
    assert not page.rm_save_shared_windows()
    assert rs.load_session(ws)["drafts"]["step0"]["intensity"] == draft["intensity"]


def test_historical_manual_windows_survive_reopen_and_late_seeds(app, tmp_path, monkeypatch):
    page = _page(app)
    names = ["DAPI", "CD45RO", "HsBAg"]
    manual = {"DAPI": (0., 40., .7), "CD45RO": (0., 20., .8), "HsBAg": (0., 30., 1.3)}
    old = {"DAPI": (1., 105.2, 1.), "CD45RO": (1., 94.9, 1.), "HsBAg": (1., 255., 1.)}
    monkeypatch.setattr(page, "_conditioning_channels", lambda: names)
    ws, _ = _workspace(page, tmp_path, monkeypatch, saved={})
    sess = rs.load_session(ws)
    sess = rs.put_draft(sess, "shared_windows", {
        "edited_against": {"correct_run": sess["editing"]["correct_run"]},
        "unified": True,
        "params": {ch: {"min": v[0], "max": v[1], "gamma": v[2]} for ch, v in manual.items()},
        "user_adjusted": names})
    rs.save_session(ws, sess)
    page._restore_workspace_windows(ws)
    committed = {ch: {"min": v[0], "max": v[1], "gamma": v[2]} for ch, v in old.items()}
    assert not page.adopt_intensity(committed, origin="reopen")
    assert not page.adopt_intensity(committed, origin="Step1 entry")
    for ch, expected in manual.items():
        page.display.state.fill_seed(ch, 1., 1000.)
        assert page.display.state.mapping(ch) == expected
    assert page.display.state.mapping("DAPI", nucleus=True) == manual["DAPI"]


@pytest.mark.parametrize("workspace", [False, True])
def test_load_landing_order_and_workspace_fallback(app, tmp_path, monkeypatch, workspace):
    page = _page(app)
    raw = tmp_path / "new.tif"
    raw.write_bytes(b"synthetic")
    page._ome_path_edit.setText(str(raw))
    page._out_path_edit.setText(str(tmp_path / "output"))
    monkeypatch.setattr(sp, "OMETIFFLoader", lambda *_a, **_k: _GpuPathLoader())
    monkeypatch.setattr(type(page.overview), "_load_overview", lambda self: None)
    events = []
    def open_workspace():
        page._workspace_handoff_pending = ("workspace",) if workspace else None
    def announce():
        if workspace:
            events.append("fallback")
            page.adopt_intensity({"CD3": {"min": 1., "max": 11.}})
            page._workspace_handoff_pending = None
    def landing():
        events.append("landing")
        if workspace:
            page.display.state.fill_seed("CD3", 2., 200.)
            assert page.display.state.mapping("CD3") == (1., 11., 1.)
    monkeypatch.setattr(page, "_open_existing_workspace", open_workspace)
    monkeypatch.setattr(page, "_announce_opened_workspace", announce)
    monkeypatch.setattr(page, "_enter_full_image_landing", landing)
    monkeypatch.setattr(page, "_auto_open_tissue_navigator", lambda: events.append("navigator"))
    monkeypatch.setattr(page, "_request_all_overviews", lambda: None)
    page.dataset_committed.connect(lambda _: events.append("committed"))
    page._reload_from_paths()
    assert events == (["committed", "fallback", "landing", "navigator"] if workspace
                      else ["landing", "navigator", "committed"])


@pytest.mark.parametrize("case, expected", [
    ("no_manual", (9.1, 127.)),
    ("manual_conflict", (1., 77.4)),
    ("draft_conflict", (3., 101.)),
    ("other_run", (3., 101.)),
    ("rejected", None),
])
def test_workspace_handoff_wires_migration_once(app, tmp_path, monkeypatch, case, expected):
    from block01.ui.main_window import MainWindow
    w = MainWindow()
    page = w._step0
    try:
        names = ["UBE2C"] + [f"M{i}" for i in range(56)]
        monkeypatch.setattr(page, "_conditioning_channels", lambda: names)
        page.loader = _GpuPathLoader()
        page.display.state.bind(A)
        saved = {ch: {"min": 9.1, "max": 127., "gamma": 1.} for ch in names}
        ws, _ = _workspace(page, tmp_path, monkeypatch, saved=saved)
        session = rs.load_session(ws)
        draft_values = {} if case == "no_manual" else {"UBE2C": {"min": 3., "max": 101.}}
        draft = {"edited_against": session["editing"], "intensity": draft_values}
        session = rs.put_draft(session, "step0", draft)
        session = rs.put_draft(session, "shared_windows", {
            "edited_against": {"correct_run": "other" if case == "other_run" else session["editing"]["correct_run"]},
            "params": {ch: {"min": 1., "max": 77.4} for ch in names},
            "user_adjusted": ["UBE2C"] if case in ("manual_conflict", "other_run") else []})
        rs.save_session(ws, session)
        before = (tmp_path / "proj/rois/ws/session.json").read_bytes()
        page._restore_workspace_windows(ws, draft)
        def accept(**kw):
            if case == "rejected":
                return False
            w._bind_accepted_windows_workspace()
            return True
        monkeypatch.setattr(w, "_load_step0_roi_result", accept)
        w._on_step0_complete({"opened_workspace": True, "roi_dir": ws, "corrected_zarr_path": str(tmp_path / "proj/rois/ws/runs/correct_a/corrected.zarr"), "step1_dir": ws, "step2_dir": ws})
        if case == "rejected":
            assert (tmp_path / "proj/rois/ws/session.json").read_bytes() == before
            assert rs.load_session(ws)["drafts"]["step0"]["intensity"] == draft_values
            return
        assert page.display.state.mapping("UBE2C")[:2] == expected
        migrated = rs.load_session(ws)
        assert migrated["drafts"]["shared_windows"]["unified"] is True
        assert len(migrated["drafts"]["shared_windows"]["params"]) == 57
        assert "intensity" not in migrated["drafts"]["step0"]
        after = (tmp_path / "proj/rois/ws/session.json").read_bytes()
        page._restore_workspace_windows(ws, migrated["drafts"]["step0"])
        w._on_step0_complete({"opened_workspace": True, "roi_dir": ws, "corrected_zarr_path": str(tmp_path / "proj/rois/ws/runs/correct_a/corrected.zarr"), "step1_dir": ws, "step2_dir": ws})
        assert (tmp_path / "proj/rois/ws/session.json").read_bytes() == after
    finally:
        w.close()


def test_old_draft_geometry_mismatch_is_not_migrated(app, tmp_path, monkeypatch):
    page = _page(app)
    ws, _ = _workspace(page, tmp_path, monkeypatch)
    session = rs.load_session(ws)
    draft = {"edited_against": {**session["editing"], "geometry_revision": 9},
             "intensity": {"CD3": {"min": 7., "max": 70.}}}
    rs.save_session(ws, rs.put_draft(session, "step0", draft))
    restored = page._rm_step0_draft(type("Workspace", (), {"workspace_dir": ws})())
    assert restored is None
    page._restore_workspace_windows(ws, restored)
    assert page.display.state.mapping("CD3")[:2] == (10., 100.)


def test_missing_committed_candidate_with_changed_component_is_not_adopted(app, tmp_path, monkeypatch):
    from block01.ui.main_window import MainWindow
    w = MainWindow()
    try:
        page = w._step0
        page.loader = _GpuPathLoader()
        page.display.state.bind(A)
        monkeypatch.setattr(page, "_conditioning_channels", lambda: ["CD3"])
        snapshot = {"display_mapping": {"CD3": {"min": 4., "max": 44.}}}
        monkeypatch.setattr(w, "_valid_committed_fusion_settings", lambda: (snapshot, ""))
        monkeypatch.setattr(w, "_changed_fusion_components", lambda _: ["CD3"])
        assert not w._adopt_committed_windows_at_reopen()
        assert page.display.state.mapping("CD3") is None
        assert "CD3" not in page._records()["params"]
    finally:
        w.close()


def test_step4_quantification_unchanged_by_shared_window(app, tmp_path):
    from test_step4_worker import build_project, _rows
    from block01.workers.feature_extract_worker import run_extraction
    project = build_project(tmp_path)
    page = _page(app)
    before = run_extraction(project["run_dir"], str(tmp_path / "before"), statistics=["mean", "max"], write_csv=True)
    page.set_display_mapping("CD3", 3., 37., .7)
    after = run_extraction(project["run_dir"], str(tmp_path / "after"), statistics=["mean", "max"], write_csv=True)
    assert _rows(before["csv"]) == _rows(after["csv"])
