"""Loaded synthetic workspaces retain the published geometry barrier."""
import json
import os
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
import tifffile

from block01.qt import QtWidgets
from block01.ui.step0 import step0_page as sp
from block01.ui.main_window import MainWindow
from block01.core import step0_handoff


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def roi(bbox=(4, 36, 4, 36), name="ROI_A"):
    y0, y1, x0, x1 = bbox
    return {"name": name, "bbox_fullres": [y0, y1, x0, x1],
            "polygon_fullres": [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]}


def settle(page):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        QtWidgets.QApplication.processEvents()
        worker = page._geometry_persist_worker
        if worker is None or not worker.is_busy():
            QtWidgets.QApplication.processEvents()
            return
        time.sleep(.01)
    raise AssertionError("geometry worker did not settle")


def overviews(page):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        QtWidgets.QApplication.processEvents()
        if len(page._auto_window_cache or {}) >= 2:
            return
        time.sleep(.02)


def geometry(page, rois, patches=()):
    page._roi_model.adopt(rois=list(rois), patches=list(patches), full_wsi_mode=False)
    for panel in page._registered_roi_overviews():
        panel.set_rois_and_patches(list(rois), list(patches), False)
    assert page._persist_geometry_edit()


def choose(page, monkeypatch, workspace_id):
    def select(rows):
        return next(row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace_id)
    monkeypatch.setattr(page, "_choose_workspace", select)
    page._reload_from_paths()
    overviews(page)
    settle(page)
    assert page._roi_context["roi_id"] == workspace_id


def gate(page):
    win = SimpleNamespace(_step0=page, _step1_entry_waits=40,
                          prev_status=SimpleNamespace(setText=lambda _: None),
                          _step1_context_ready=True, step0_output={"step0_manifest_path": os.path.join(page._roi_context["step_dirs"]["step0"], "step0_roi_result.json")})
    win._check_correction_results = lambda: MainWindow._check_correction_results(win)
    return MainWindow._handoff_ready(win, lambda: None, lambda _: None)


def assert_entries_open(page):
    stack = SimpleNamespace(index=None, widget=None)
    stack.setCurrentIndex = lambda value: setattr(stack, "index", value)
    stack.setCurrentWidget = lambda value: setattr(stack, "widget", value)
    regions = SimpleNamespace(set_context=lambda _context: None)
    win = SimpleNamespace(
        _step0=page, _step1_entry_waits=40,
        prev_status=SimpleNamespace(setText=lambda _: None),
        _step1_context_ready=True, step0_output={"step0_manifest_path": os.path.join(page._roi_context["step_dirs"]["step0"], "step0_roi_result.json")}, _current_step=0,
        REGIONS_STEP=MainWindow.REGIONS_STEP, _rois=[], _active_roi=None,
        _regions=regions, _stack=stack, _set_step_active=lambda _: None,
        _regions_context=lambda: {"workspace_dir": "workspace", "handoff_path": "manifest", "handoff_sha256": "hash"},
        _regions_refused=lambda text: pytest.fail(text),
        _log_step1_layout=lambda _: None)
    win._check_correction_results = lambda: MainWindow._check_correction_results(win)
    win._handoff_ready = lambda retry, say: MainWindow._handoff_ready(win, retry, say)
    win._go_to_regions = lambda: MainWindow._go_to_regions(win)
    win._go_to_step1 = lambda: MainWindow._go_to_step1(win)
    win._go_to_regions()
    assert stack.widget is regions
    win._go_to_step1()
    assert stack.index == 1


@pytest.fixture
def saved(app, tmp_path, monkeypatch):
    slide = tmp_path / "synthetic.ome.tif"
    data = np.zeros((2, 64, 64), dtype=np.uint16)
    data[0, 10:50, 10:50] = 2000
    data[1, 15:45, 15:45] = 1000
    tifffile.imwrite(str(slide), data, ome=True,
                     metadata={"axes": "CYX", "Channel": {"Name": ["DAPI", "CD8"]}})
    project = tmp_path / "project"
    project.mkdir()
    for name in ("information", "warning", "critical"):
        monkeypatch.setattr(QtWidgets.QMessageBox, name, staticmethod(lambda *_a, **_k: None))
    page = sp.Step0Page()
    page._ome_path_edit.setText(str(slide))
    page._out_path_edit.setText(str(project))
    page._reload_from_paths()
    overviews(page)
    geometry(page, [roi()])
    settle(page)
    page._save_and_continue()
    settle(page)
    ws = page._roi_context["roi_id"]
    manifest_path = os.path.join(page._roi_context["step_dirs"]["step0"], "step0_roi_result.json")
    with open(manifest_path) as f:
        manifest = json.load(f)
    yield page, ws, manifest, slide, project
    page.stop_background_jobs()
    page.close()


@pytest.mark.parametrize("second_workspace", [False, True])
def test_reload_a_and_entry_gate(saved, monkeypatch, second_workspace):
    page, ws, manifest, _, _ = saved
    if second_workspace:
        geometry(page, [roi((20, 56, 20, 56), "ROI_B")])
        settle(page)
        page._save_as_new_workspace()
        settle(page)
        assert page._roi_context["roi_id"] != ws
        assert page._geometry_revision > int(manifest["geometry_revision"])
    choose(page, monkeypatch, ws)
    assert page._geometry_revision == int(manifest["geometry_revision"])
    assert_entries_open(page)


def test_fresh_window_load_does_not_create_worker(saved, app, monkeypatch):
    _, ws, _, slide, project = saved
    page = sp.Step0Page()
    try:
        page._ome_path_edit.setText(str(slide))
        page._out_path_edit.setText(str(project))
        choose(page, monkeypatch, ws)
        assert page._geometry_persist_worker is None
        assert gate(page) == "ready"
    finally:
        page.stop_background_jobs()
        page.close()


def test_patch_waits_then_publishes_and_roi_requires_save(saved, monkeypatch):
    page, ws, manifest, _, _ = saved
    choose(page, monkeypatch, ws)
    started, release = threading.Event(), threading.Event()
    real_commit = step0_handoff.commit_geometry_only
    def delayed(*args, **kwargs):
        started.set()
        assert release.wait(10)
        return real_commit(*args, **kwargs)
    monkeypatch.setattr(step0_handoff, "commit_geometry_only", delayed)
    try:
        geometry(page, [roi()], [(8, 24, 8, 24)])
        assert started.wait(5)
        assert gate(page) == "refused"
        release.set()
        settle(page)
        assert gate(page) == "ready"
        assert page._geometry_revision > int(manifest["geometry_revision"])
        geometry(page, [roi((4, 40, 4, 40))], [(8, 24, 8, 24)])
        settle(page)
        assert page.geometry_blocked_reason() == "roi_changed"
        assert gate(page) == "refused"
        monkeypatch.setattr(page, "_ask_region_changed", lambda: "overwrite")
        page._save_and_continue()
        settle(page)
        assert gate(page) == "ready"
    finally:
        release.set()


def test_old_queued_publication_is_ignored(saved, monkeypatch):
    page, ws, manifest, _, _ = saved
    old_gen = page._dataset_gen
    choose(page, monkeypatch, ws)
    emitted = []
    page.geometry_committed.connect(emitted.append)
    page._on_geometry_persist_published({"task": {"dataset_gen": old_gen},
                                         "revision": 9999})
    assert page._geometry_revision == int(manifest["geometry_revision"])
    assert not emitted
    assert gate(page) == "ready"


@pytest.mark.parametrize("failure", ["restore", "manifest", "differs"])
def test_failed_restore_or_invalid_manifest_is_not_confirmed(saved, monkeypatch, failure):
    page, ws, _, _, _ = saved
    worker = page._geometry_persist_worker
    calls = []
    real_adopt = worker.adopt_authoritative_publish
    monkeypatch.setattr(worker, "adopt_authoritative_publish", lambda *a: (calls.append(a), real_adopt(*a))[1])
    if failure == "restore":
        monkeypatch.setattr(page, "_restore_workspace_windows", lambda *_a: (_ for _ in ()).throw(ValueError("synthetic failure")))
    elif failure == "differs":
        # what is restored on screen is not the published geometry (Astra's
        # cancelled-overwrite case): the file comparison refuses it
        monkeypatch.setattr(step0_handoff, "geometry_matches", lambda *_a: False)
    else:
        real_published = step0_handoff.published_handoff
        def invalid(*a):
            value = real_published(*a)
            if value is None:
                return None
            directory, path, zarr, config, manifest = value
            return directory, path, zarr, config, dict(manifest, geometry_revision="invalid")
        monkeypatch.setattr(step0_handoff, "published_handoff", invalid)
    monkeypatch.setattr(page, "_choose_workspace", lambda rows: next(row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == ws))
    page._reload_from_paths()
    settle(page)
    assert calls == []
    if failure != "differs":
        assert page._roi_context is None
    win = SimpleNamespace(_step0=page, _step1_entry_waits=40,
                          prev_status=SimpleNamespace(setText=lambda _: None),
                          _step1_context_ready=False, step0_output={})
    assert MainWindow._handoff_ready(win, lambda: None, lambda _: None) == "refused"
