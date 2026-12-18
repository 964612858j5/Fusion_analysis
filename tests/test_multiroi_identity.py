import pytest

from block01.core.project_identity import region_id_of_roi
from block01.core.step0_handoff import roi_geometries, roi_records_match
from test_step0_background_correction_outputs import (
    app, no_modal_dialogs, _run_worker, _step0_dispatch_capture, _V, _T,
)


def test_geometry_identity_includes_all_regions_and_ignores_order_and_names():
    a = {"name": "A", "bbox_fullres": [0, 10, 0, 10],
         "polygon_fullres": [[0, 0], [10, 0], [10, 10], [0, 10]]}
    b = {"name": "B", "bbox_fullres": [10, 20, 10, 20],
         "polygon_fullres": [[10, 10], [20, 10], [20, 20], [10, 20]]}
    renamed = dict(a, name="renamed", polygon_fullres=list(reversed(a["polygon_fullres"])))
    assert region_id_of_roi("slide", a) == region_id_of_roi("slide", renamed)
    assert roi_geometries([a, b]) == roi_geometries([b, renamed])
    assert not roi_records_match([a, b], [b, renamed])
    changed = dict(b, polygon_fullres=[[10, 10], [20, 10], [15, 20], [10, 20]])
    assert region_id_of_roi("slide", b) != region_id_of_roi("slide", changed)
    assert roi_geometries([a, b]) != roi_geometries([a, changed])
    assert roi_geometries([a, b]) != roi_geometries([a])


def test_rename_dispatches_a_fresh_product(app, tmp_path, monkeypatch):
    signatures = {ch: (("tophat", 15, _V) + _T) for ch in ("CD68", "Ki67")}
    cap, _ = _step0_dispatch_capture(
        tmp_path, monkeypatch, signatures, [("Old name", (0, 80, 0, 100), ())])
    assert cap["started"] and cap["incremental"] is False
    assert cap["process"] == {"CD68", "Ki67"}


def test_two_roi_reorder_reuses_and_rename_recomputes(app, tmp_path, monkeypatch):
    from block01.ui.step0.step0_page import Step0Page
    from block01.ui.step0.overview_panel import OverviewPanel
    a = {"name": "A", "bbox_fullres": [0, 40, 0, 50]}
    b = {"name": "B", "bbox_fullres": [40, 80, 50, 100]}
    monkeypatch.setattr(Step0Page, "_is_full_wsi_mode", lambda self: False)
    monkeypatch.setattr(OverviewPanel, "get_rois", lambda self: [b, a])
    signatures = {ch: (("tophat", 15, _V) + _T) for ch in ("CD68", "Ki67")}
    geometry = [("A", (0, 40, 0, 50), ()), ("B", (40, 80, 50, 100), ())]
    cap, page = _step0_dispatch_capture(tmp_path / "ordered", monkeypatch, signatures, geometry)
    assert not cap["started"]
    page.deleteLater()
    monkeypatch.setattr(OverviewPanel, "get_rois", lambda self: [dict(a, name="new A"), b])
    cap, page = _step0_dispatch_capture(tmp_path / "renamed", monkeypatch, signatures, geometry)
    assert cap["started"] and cap["incremental"] is False
    assert cap["process"] == {"CD68", "Ki67"}
    page.deleteLater()
    changed = dict(b, polygon_fullres=[[50, 40], [100, 40], [90, 80], [50, 80]])
    c = {"name": "C", "bbox_fullres": [0, 20, 60, 80]}
    for label, rois in (("polygon", [a, changed]), ("added", [a, b, c]),
                        ("deleted", [a])):
        monkeypatch.setattr(OverviewPanel, "get_rois", lambda self, rs=rois: rs)
        cap, page = _step0_dispatch_capture(tmp_path / label, monkeypatch, signatures, geometry)
        assert cap["started"] and cap["incremental"] is False
        assert cap["process"] == {"CD68", "Ki67"}
        page.deleteLater()


def test_new_product_after_rename_is_readable_by_strict_reader(app, tmp_path):
    import numpy as np
    import tifffile
    from block01.core.quant_sources import QuantSourceError
    from block01.ui.step1_presegmentation.run_job import open_loader
    from block01.utils.calibration_source import open_corrected_channel_array
    from block01.viewer.step1_source import Step1SourceTable, read_tile
    a = {"name": "A", "bbox_fullres": [0, 32, 0, 32]}
    b = {"name": "B", "bbox_fullres": [40, 72, 40, 72]}
    decisions = {"CD68": "tophat"}
    initial = _run_worker(str(tmp_path), decisions, [a, b])
    assert not initial.get("err")
    path = initial["path"]
    assert open_corrected_channel_array(path, "CD68", "A") is not None
    renamed = dict(a, name="A renamed")
    assert region_id_of_roi("slide", a) == region_id_of_roi("slide", renamed)
    result = _run_worker(str(tmp_path), decisions, [renamed, b], incremental=False)
    assert not result.get("err")
    assert open_corrected_channel_array(path, "CD68", "A renamed") is not None
    assert open_corrected_channel_array(path, "CD68", "A") is None
    assert open_corrected_channel_array(path, "CD68", "B") is not None
    expected = open_corrected_channel_array(path, "CD68", "A renamed")[:8, :8]
    table = Step1SourceTable(decisions, path, "A renamed", roi_bbox=(0, 32, 0, 32))
    pixels, valid = read_tile(table, "CD68", (0, 8, 0, 8), 1,
                              lambda *_: pytest.fail("unexpected raw fallback"))
    np.testing.assert_array_equal(pixels, expected)
    assert valid.all()
    slide = str(tmp_path / "synthetic.ome.tif")
    tifffile.imwrite(slide, np.zeros((200, 200), np.uint16), ome=True,
                     metadata={"axes": "YX", "Channel": {"Name": ["CD68"]}})
    def loader(name):
        return open_loader({"ome_path": slide, "corrected_zarr_path": path,
                            "corrected_decisions": decisions, "roi_name": name,
                            "roi_bbox": [0, 32, 0, 32]})
    np.testing.assert_array_equal(loader("A renamed").read_region(
        "CD68", 0, 8, 0, 8, normalize=False), expected)
    with pytest.raises(QuantSourceError):
        loader("A").read_region("CD68", 0, 8, 0, 8, normalize=False)


def test_duplicate_geometry_is_rejected_by_save(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page, _roi
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    page.overview._rois = [_roi(), dict(_roi(), name="second")]
    warnings = []
    monkeypatch.setattr(step0_page.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    page._save_and_continue()
    assert any("identical geometry" in message for message in warnings)
    page.deleteLater()


def test_published_geometry_checks_every_roi_after_reopen(app, tmp_path):
    from test_step0_geometry_commit import _page, _roi
    from block01.core.step0_handoff import geometry_matches
    page, step0_dir, zarr_path = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    a = _roi((0, 24, 0, 24))
    b = dict(_roi((32, 56, 32, 56)), name="B")
    page.overview._rois = [a, b]
    page._write_step0_handoff({"channel_decisions": {}}, zarr_path)
    assert geometry_matches(step0_dir, [a, b], [])
    assert geometry_matches(step0_dir, [b, a], [])
    assert geometry_matches(step0_dir, [dict(a, name="renamed"), b], [])
    changed = dict(b, polygon_fullres=[[32, 32], [56, 32], [50, 56], [32, 56]])
    assert not geometry_matches(step0_dir, [a, changed], [])
    assert not geometry_matches(step0_dir, [a], [])
    c = dict(_roi((0, 16, 32, 48)), name="C")
    assert not geometry_matches(step0_dir, [a, b, c], [])
    page.deleteLater()


def test_raw_only_rename_rebuilds_empty_product(app, tmp_path, monkeypatch):
    import zarr
    from test_step0_geometry_commit import _page
    page, _, path = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    page._roi_context_sig = page._roi_context_signature(page._standard_rois())
    page.overview._rois[0]["name"] = "renamed"
    monkeypatch.setattr(page, "_rm_base_corrected_path", lambda: path)
    monkeypatch.setattr(page, "_rm_base_sigs", lambda _: {})
    monkeypatch.setattr(page, "_correction_settings_changed", lambda *_: False)
    monkeypatch.setattr(page, "_intensity_settings_changed", lambda: False)
    monkeypatch.setattr(page.loader, "set_correction_config", lambda _: None, raising=False)
    monkeypatch.setattr(page, "_emit_complete", lambda *_: True)
    monkeypatch.setattr(page, "_apply_corrected_store", lambda *_: None)
    page._channel_decisions = {}
    page._save_and_continue()
    root = zarr.open_group(path, mode="r")
    assert root["renamed"].attrs["roi_name"] == "renamed"
    assert "ROI_1" not in root
    page.deleteLater()



def test_save_rejects_conflicting_region_folder_names(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page, _roi
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    page.overview._rois = [_roi(), dict(_roi((32, 56, 32, 56)), name="ROI 1")]
    warnings = []
    monkeypatch.setattr(step0_page.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    page._save_and_continue()
    assert any("name" in s.lower() and "conflict" in s.lower() for s in warnings)
    page.deleteLater()


def test_save_disables_roi_identity_edits(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page
    from block01.qt import QtWidgets
    from block01.ui.step0 import step0_page as sp
    page, _, _ = _page(app, tmp_path, patches=())
    page.overview._rois = []
    page.overview._cur_pts = [(1, 1), (20, 1), (20, 20)]
    page.overview._finish_roi()
    page._roi_list.resize(200, 100)
    page._roi_list.show()
    app.processEvents()
    item = page._roi_list.item(0)
    assert item is not None
    calls = []
    monkeypatch.setattr(sp.QInputDialog, 'getText', lambda *a, **k: calls.append(True) or ('Renamed', True))
    menu_enabled = []
    def choose(menu, pos):
        action = menu.actions()[0]
        menu_enabled.append(action.isEnabled())
        return action
    monkeypatch.setattr(QtWidgets.QMenu, 'exec_', choose)
    pos = page._roi_list.visualItemRect(item).center()
    page._set_save_enabled(False)
    assert not page._btn_continue.isEnabled()
    assert not page.overview.edit_policy()["roi_create"]
    page._roi_list.customContextMenuRequested.emit(pos)
    page._roi_list.itemDoubleClicked.emit(item)
    assert menu_enabled == [False] and not calls
    assert page.overview._rois[0]['name'] == 'ROI_1'
    page._set_save_enabled(True)
    assert page._btn_continue.isEnabled()
    page._roi_list.customContextMenuRequested.emit(pos)
    assert menu_enabled == [False, True] and calls == [True]
    assert page.overview._rois[0]['name'] == 'Renamed'
    assert 'Save is running' not in page._drawing_overview().hint.text()
    page.deleteLater()


def test_rename_back_rebinds_unchanged_published_handoff(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    seen = []
    page.step0_complete.connect(seen.append)
    monkeypatch.setattr(step0_page.QMessageBox, "information", lambda *a: None)
    from types import SimpleNamespace
    monkeypatch.setattr(page, "_main_window_holding_this_page", lambda: SimpleNamespace(step0_done=False))
    page._geometry_persist_state = "saving"
    page._on_geometry_persist_skipped({"outcome": "unchanged"})
    page._show_save_no_changes()
    assert len(seen) == 1
    assert seen[0]["rois"][0]["name"] == "ROI_1"
    page.deleteLater()


def test_workspace_continuous_multiroi_save_and_reopen(app, tmp_path, monkeypatch):
    import json
    import zarr
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L
    from block01.ui.step0 import step0_page as sp
    slide = _write_slide(tmp_path / "slide.ome.tif", shape=(1001, 999), seed=0)
    page = sp.Step0Page()
    page.loader = _L(slide)
    page.ome_path = slide
    page.output_dir = str(tmp_path / "project")
    page.nucleus_channel = "DAPI"
    page._channel_order = ["DAPI", "CD3", "CD8"]
    page._analysis_region_mode = "roi"
    page.overview.loader = page.loader
    page.overview.full_h, page.overview.full_w = page.loader.shape
    a = {"name": "A", "bbox_fullres": [0, 100, 0, 100], "polygon_fullres": [[0, 0], [100, 0], [100, 100], [0, 100]]}
    b = {"name": "B", "bbox_fullres": [200, 300, 200, 300], "polygon_fullres": [[200, 200], [300, 200], [300, 300], [200, 300]]}
    page.overview.set_rois_and_patches([a, b], [], False)
    monkeypatch.setattr(page, "_ask_region_changed", lambda: "overwrite")
    monkeypatch.setattr(page, "_persist_step0_remap_config", lambda: True)
    monkeypatch.setattr(page, "_restore_workspace_windows", lambda *a: None)
    monkeypatch.setattr(page, "_choose_workspace", lambda rows: rows[0] if rows else None)
    monkeypatch.setattr(sp.QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr(sp.QMessageBox, "warning", lambda *a, **k: None)
    page._save_and_continue()
    ws = page._open_existing_workspace()
    assert ws is not None
    assert {r['name'] for r in page.overview.get_rois()} == {'A', 'B'}
    def save_rois(rois):
        page.overview.set_rois_and_patches(rois, [], False)
        page._save_and_continue()
    monkeypatch.setattr(page, "_correction_settings_changed", lambda *_: False)
    monkeypatch.setattr(page, "_intensity_settings_changed", lambda: False)
    before = page._published_handoff()
    with open(before[1], 'rb') as f:
        before_manifest = f.read()
    save_rois([b, a])
    with open(before[1], 'rb') as f:
        assert f.read() == before_manifest
    save_rois([dict(a, name="A renamed"), b])
    renamed = page._published_handoff()
    roi_path, _ = sp.step0_handoff.manifest_geometry_paths(renamed[4], renamed[0])
    with open(roi_path) as f:
        assert {r['name'] for r in json.load(f)} == {'A renamed', 'B'}
    assert set(zarr.open_group(renamed[2], mode='r').group_keys()) == {'A renamed', 'B'}
    changed = dict(b, polygon_fullres=[[200, 200], [300, 200], [280, 300], [200, 300]])
    save_rois([dict(a, name="A renamed"), changed])
    reshaped = page._published_handoff()
    roi_path, _ = sp.step0_handoff.manifest_geometry_paths(reshaped[4], reshaped[0])
    with open(roi_path) as f:
        saved = {r['name']: r for r in json.load(f)}
    assert saved['B']['polygon_fullres'] == changed['polygon_fullres']
    assert set(saved) == {'A renamed', 'B'}
    assert set(zarr.open_group(reshaped[2], mode='r').group_keys()) == {'A renamed', 'B'}
    c = {"name": "C", "bbox_fullres": [400, 500, 400, 500], "polygon_fullres": [[400, 400], [500, 400], [500, 500], [400, 500]]}
    save_rois([dict(a, name="A renamed"), c])
    published = page._published_handoff()
    roi_path, _ = sp.step0_handoff.manifest_geometry_paths(published[4], published[0])
    with open(roi_path) as f:
        assert {r['name'] for r in json.load(f)} == {'A renamed', 'C'}
    assert set(zarr.open_group(published[2], mode='r').group_keys()) == {'A renamed', 'C'}
    page.deleteLater()


def test_rename_back_after_async_invalidation_can_rebind(app, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from test_step0_geometry_commit import _page, _settle
    from block01.ui.step0 import step0_page as sp
    page, _, zarr_path = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    page._roi_context_sig = page._roi_context_signature(page._standard_rois())
    page._write_step0_handoff({"channel_decisions": {}}, zarr_path)
    monkeypatch.setattr(page, "_warn_load_row", lambda *_: None)
    monkeypatch.setattr(page, "_main_window_holding_this_page", lambda: SimpleNamespace(step0_done=False))
    monkeypatch.setattr(sp.QMessageBox, "information", lambda *a: None)
    invalidated, rebound = [], []
    page.handoff_invalidated.connect(invalidated.append)
    page.step0_complete.connect(rebound.append)
    page.overview._rois[0]["name"] = "temporary"
    assert page._persist_geometry_edit()
    assert _settle(page) == "failed"
    assert invalidated
    page.overview._rois[0]["name"] = "ROI_1"
    assert page._persist_geometry_edit()
    assert _settle(page) == "staged"
    assert page.geometry_ready_for_consumers()
    page._show_save_no_changes()
    assert len(rebound) == 1
    page.deleteLater()
