from types import SimpleNamespace

from block01.ui.step0.overview_panel import OverviewPanel
from test_step0_geometry_commit import app
import pytest


def test_patch_centre_requires_one_polygon_hit():
    a = {"polygon_display": [(0, 0), (10, 0), (10, 10), (0, 10)]}
    b = {"polygon_display": [(5, 0), (15, 0), (15, 10), (5, 10)]}
    panel = SimpleNamespace(_rois=[a, b], ds=1,
                            _point_in_polygon=OverviewPanel._point_in_polygon)
    find = lambda y, x: OverviewPanel._find_roi_for_patch(panel, y, x)
    assert find(5, 2) == 0
    assert find(5, 12) == 1
    assert find(5, 7) is None
    assert find(5, 20) is None


def test_serialized_patch_owner_uses_polygon_and_never_first_fallback():
    from block01.ui.step0.step0_page import Step0Page
    a = {"name": "A", "bbox_fullres": [0, 10, 0, 10],
         "polygon_fullres": [[0, 0], [10, 0], [0, 10]]}
    b = {"name": "B", "bbox_fullres": [0, 10, 0, 10],
         "polygon_fullres": [[10, 0], [10, 10], [0, 10]]}
    assert Step0Page._patch_roi_name((1, 3, 1, 3), [a, b])[0] == "A"
    assert Step0Page._patch_roi_name((7, 9, 7, 9), [a, b])[0] == "B"
    assert Step0Page._patch_roi_name((15, 17, 15, 17), [a, b])[0] == ""
    assert Step0Page._patch_roi_name((1, 3, 1, 3), [a, a])[0] == ""


def test_filter_keeps_ids_and_uses_unique_polygon_owner():
    from block01.ui.main_window import MainWindow
    from block01.ui.step0.roi_context_model import Patch
    a = {"name": "A", "bbox_fullres": [0, 20, 0, 20],
         "polygon_fullres": [[0, 0], [20, 0], [0, 20]]}
    b = {"name": "B", "bbox_fullres": [0, 20, 0, 20],
         "polygon_fullres": [[20, 0], [20, 20], [0, 20]]}
    patches = [Patch((1, 3, 1, 3), 4, "first"),
               Patch((16, 18, 16, 18), 9, "second")]
    window = SimpleNamespace(_rois=[a, b],
                             _patch_inside_roi_bbox=MainWindow._patch_inside_roi_bbox)
    window._patch_owner = lambda p: MainWindow._patch_owner(window, p)
    assert [p.id for p in MainWindow._workspace_patches(window, patches)] == [4, 9]
    assert [p.id for p in patches] == [4, 9]


def test_geometry_commit_keeps_the_complete_workspace_patch_list():
    from block01.ui.main_window import MainWindow
    a = {"name": "A", "bbox_fullres": [0, 10, 0, 10]}
    b = {"name": "B", "bbox_fullres": [20, 30, 20, 30]}
    selected = []
    window = SimpleNamespace(
        step0_output={"step0_manifest_path": "/tmp/synthetic-manifest"},
        _patches_from_records=MainWindow._patches_from_records,
        _patch_inside_roi_bbox=MainWindow._patch_inside_roi_bbox,
        _on_rois_changed=lambda rois: None,
        _on_patches=lambda patches: selected.extend(patches))
    window._patch_owner = lambda p: MainWindow._patch_owner(window, p)
    window._workspace_patches = lambda patches: MainWindow._workspace_patches(window, patches)
    MainWindow._on_step0_geometry_committed(window, {
        "step0_manifest_path": "/tmp/synthetic-manifest", "rois": [a, b],
        "patches": [{"id": 4, "bbox_fullres": [1, 3, 1, 3]},
                    {"id": 9, "bbox_fullres": [21, 23, 21, 23]}]})
    assert [p.id for p in selected] == [4, 9]
    assert [p.id for p in window.step0_output["patches"]] == [4, 9]


@pytest.mark.parametrize("coords", [(4, 6, 8, 10), (40, 42, 40, 42)])
def test_save_refuses_ambiguous_patch(app, tmp_path, monkeypatch, coords):
    from test_step0_geometry_commit import _page, _roi
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    page.overview._rois = [_roi((0, 20, 0, 15)),
                           dict(_roi((0, 20, 5, 20)), name="B")]
    page.overview._patches = [{"coords": coords, "id": 12}]
    warnings = []
    monkeypatch.setattr(step0_page.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    page._save_and_continue()
    assert any("exactly one ROI" in message for message in warnings)
    page.deleteLater()


def test_restore_plan_replaces_only_active_roi_and_validates_atomically(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page, _roi
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    panel = page.overview
    panel.full_wsi_mode = False
    panel.ds = 1
    panel._rois = [dict(_roi((0, 20, 0, 20)), polygon_display=[]), dict(_roi((30, 50, 30, 50)), name="B", polygon_display=[])]
    panel._patches = [{"coords": (32, 34, 32, 34), "id": 9, "name": "B patch", "roi_idx": 1}]
    warnings = []
    monkeypatch.setattr(step0_page.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    page.restore_patches([{"id": 4, "bbox": [2, 4, 2, 4]}], replace=True)
    assert {p["id"] for p in panel._patches} == {4, 9}
    before = [dict(p) for p in panel._patches]
    page.restore_patches([{"id": 6, "bbox": [70, 72, 70, 72]}], replace=True)
    assert panel._patches == before
    assert warnings
    page.deleteLater()


def test_restore_plan_rejects_overlap_without_changing_patches(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page, _roi
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    page._analysis_region_mode = "roi"
    page.overview._rois = [_roi((0, 20, 0, 20)), dict(_roi((0, 20, 10, 30)), name="B")]
    page.overview._patches = [{"coords": (1, 3, 1, 3), "id": 4, "roi_idx": 0}]
    before = [dict(p) for p in page.overview._patches]
    warnings = []
    monkeypatch.setattr(step0_page.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    page.restore_patches([{"id": 5, "bbox": [4, 6, 14, 16]}], replace=True)
    assert page.overview._patches == before
    assert warnings
    page.deleteLater()


def test_full_slide_plan_replace_replaces_all_patches(app, tmp_path):
    from test_step0_geometry_commit import _page
    page, _, _ = _page(app, tmp_path, patches=())
    panel = page.overview
    panel._rois = []
    panel.full_wsi_mode = False  # as restored by _open_existing_workspace
    panel._patches = [{"coords": (1, 3, 1, 3), "id": 1, "roi_idx": None},
                      {"coords": (5, 7, 5, 7), "id": 2, "roi_idx": None}]
    page.restore_patches([{"id": 1, "bbox": [10, 12, 10, 12]}], replace=True)
    assert [(p["id"], p["coords"]) for p in panel._patches] == [(1, (10, 12, 10, 12))]
    page.deleteLater()


def test_plan_for_other_roi_is_rejected_atomically(app, tmp_path, monkeypatch):
    from test_step0_geometry_commit import _page, _roi
    from block01.ui.step0 import step0_page
    page, _, _ = _page(app, tmp_path, patches=())
    panel = page.overview
    panel.ds = 1
    panel._rois = [dict(_roi((0, 20, 0, 20)), polygon_display=[]),
                   dict(_roi((30, 50, 30, 50)), name="B", polygon_display=[])]
    panel._patches = [{"coords": (2, 4, 2, 4), "id": 2, "roi_idx": 0}]
    before = [dict(p) for p in panel._patches]
    warnings = []
    monkeypatch.setattr(step0_page.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    page.restore_patches([{"id": 1, "bbox": [32, 34, 32, 34]}], replace=True)
    assert panel._patches == before
    assert warnings
    page.deleteLater()


def test_cancel_save_keeps_tool_and_drawing_mode_in_sync(app, tmp_path, monkeypatch):
    import threading
    from block01.qt import QtCore, QtTest
    from test_step0_geometry_commit import _page
    page, _, _ = _page(app, tmp_path, patches=())
    popup = page.display.ensure_navigator()
    popup.show()
    app.processEvents()
    panel = popup.overview
    panel._patches = [{"coords": (1, 3, 1, 3), "id": 3, "roi_idx": 0}]
    page._btn_mode_roi.click()
    monkeypatch.setattr(page, "_begin_release_explore_for_production",
                        lambda *a, **k: (threading.Event(), {}))
    page._rm_prepare_save(str(tmp_path / "unused.zarr"), "test", lambda _: None)
    page._wsi_dialog._cancel.click()
    QtTest.QTest.qWait(150)
    assert (page._btn_mode_roi.isChecked(), page._btn_mode_patch.isChecked()) == (False, True)
    assert panel._mode == "patch"
    page._btn_mode_roi.click()
    assert panel._mode == "roi"
    QtTest.QTest.mouseClick(panel.gview.viewport(), QtCore.Qt.RightButton)
    assert [p["id"] for p in panel._patches] == [3]
    popup.close()
    page.deleteLater()
