"""Step0's per-ROI intensity file is one validated, hashed document."""

import copy

import pytest

from block01.utils.channel_remap_config import (
    channel_remap_config_hash, default_channel_remap_config,
    load_channel_remap_config, save_channel_remap_config,
)


def test_roi_remap_round_trip_and_hash(tmp_path):
    config = default_channel_remap_config()
    config.pop("channels")
    config["rois"] = {
        "reg_tma": {"name": "TMA", "channels": {"CD3": {"min": 5, "max": 50}}},
        "reg_tonsil": {"name": "Tonsil", "channels": {"CD3": {"min": 100, "max": 500}}},
    }
    path = tmp_path / "step0_channel_remap.json"
    saved = save_channel_remap_config(config, str(path))
    loaded = load_channel_remap_config(str(path))
    assert loaded == saved
    assert "channels" not in loaded
    assert loaded["rois"]["reg_tma"]["channels"]["CD3"]["gamma"] == 1.0
    changed = copy.deepcopy(loaded)
    changed["rois"]["reg_tonsil"]["channels"]["CD3"]["max"] = 600
    assert channel_remap_config_hash(changed) != channel_remap_config_hash(loaded)


def test_roi_remap_rejects_invalid_channel_window(tmp_path):
    config = default_channel_remap_config()
    config.pop("channels")
    config["rois"] = {"reg_a": {"name": "A", "channels": {"CD3": {"min": 9, "max": 2}}}}
    with pytest.raises(ValueError, match="max"):
        save_channel_remap_config(config, str(tmp_path / "remap.json"))


def test_change_detection_includes_each_roi():
    from block01.ui.step0.step0_page import Step0Page
    config = {"rois": {"a": {"name": "A", "channels": {"CD3": {"min": 3, "max": 30}}},
                       "b": {"name": "B", "channels": {"CD3": {"min": 40, "max": 80}}}}}
    changed = copy.deepcopy(config)
    changed["rois"]["b"]["channels"]["CD3"]["max"] = 90
    assert Step0Page._intensity_state_from_config(config) != Step0Page._intensity_state_from_config(changed)


def test_preseg_result_uses_run_windows_after_roi_changes(tmp_path, monkeypatch):
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        w._preseg_run = {"fusion": {"display_mapping": {"CD3": {"min": 5, "max": 50, "gamma": 1.4}}}}
        w._step0.set_display_mapping("CD3", 100, 500, 0.8)
        assert w._montage_spec()["mappings"]["CD3"] == pytest.approx((5, 50, 1.4))
    finally:
        w.close()


def test_roi_selection_updates_intensity_title_and_all_closed(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page._roi_model.adopt(rois=_rois()[:1], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        panel = page.intensity_panel_widget()
        win = page.display.ensure_intensity()
        assert panel.title() == "Intensity — R1 A"
        assert not page._roi_strip.apply_button.isEnabled()
        assert win.windowTitle() == panel.title()
        assert not panel.isEnabled()
        assert not page._roi_strip.apply_button.isEnabled()
        assert not page._cond_workbench._sp_min.isEnabled()
        assert not page._cond_workbench._btn_auto.isEnabled()
        assert not page._cond_workbench._btn_reset.isEnabled()
        assert "activate" in panel.toolTip().lower()
        assert "activate an roi" in page._cond_workbench._roi_samples_hint.text().lower()
        assert not page._cond_workbench._roi_samples_hint.isHidden()
        page._roi_strip.buttons[0].click()
        assert panel.isEnabled()
    finally:
        w.close()


def test_two_roi_controls_use_local_pixels_and_keep_edits(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.core.display_mapping import seed_display_range
    from block01.core.channel_remap import compute_qupath_auto_minmax
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.full((128, 128), 900, np.float32)
        image[:11, :11] = np.arange(121).reshape(11, 11) + 10
        image[:11, 20:31] = np.arange(121).reshape(11, 11) + 300
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        page._roi_model.adopt(rois=_rois()[:2], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        assert page._roi_strip.apply_button.isEnabled()
        page.current_channel = "CD3"
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        app.processEvents()
        assert wb._histogram._data_range == pytest.approx((10, 118))
        expected_auto = compute_qupath_auto_minmax(wb._raw["CD3"], saturation=wb._auto_saturation, exclude_zero=False)
        wb._btn_auto.click()
        assert (wb._sp_min.value(), wb._sp_max.value()) == pytest.approx(expected_auto, abs=0.05)
        wb._btn_reset.click()
        assert wb._sp_min.value() == pytest.approx(seed_display_range(image)[0], abs=0.05)
        assert wb._sp_max.value() == pytest.approx(seed_display_range(image)[1], abs=0.05)
        wb._sp_min.setValue(20)
        wb._sp_max.setValue(110)
        wb._sp_gamma.setValue(1.4)
        page._roi_strip.buttons[1].click()
        app.processEvents()
        assert wb._histogram._data_range == pytest.approx((300, 408))
        wb._btn_auto.click()
        assert wb._sp_min.value() >= 300
        wb._btn_reset.click()
        assert wb._sp_min.value() == pytest.approx(seed_display_range(image)[0], abs=0.05)
        assert wb._sp_max.value() == pytest.approx(seed_display_range(image)[1], abs=0.05)
        wb._sp_min.setValue(310)
        wb._sp_gamma.setValue(0.7)
        page._roi_strip.buttons[0].click()
        assert wb._sp_min.value() == pytest.approx(20)
        assert wb._sp_max.value() == pytest.approx(110)
        assert wb._sp_gamma.value() == pytest.approx(1.4)
        page._roi_strip.buttons[1].click()
        assert wb._sp_min.value() == pytest.approx(310)
        assert wb._sp_gamma.value() == pytest.approx(0.7)
    finally:
        w.close()


def test_patch_choice_opens_owning_roi_in_both_steps(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from block01.ui.step0.roi_context_model import Patch
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()[:2]
        patches = [Patch((1, 8, 1, 8), 1), Patch((1, 8, 21, 29), 2),
                   Patch((1, 8, 18, 30), 3)]
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, patches, full_wsi_mode=False)
        page._on_patches_changed(patches)
        w._sync_step0_roi_blocks()
        page._patch_menu_actions[2].trigger()
        assert w._step0_active_roi_id == w._roi_id(rois[1])
        page._roi_strip.buttons[0].click()
        w._rois = rois
        w._active_roi = rois[0]
        w.step0_output["patches"] = patches
        w._set_edit_roi(rois[0])
        assert len(w._patch_strip.buttons) == 2
        assert [p.id for p in w._step1_patch_choices()] == [1, 2]
        w._patch_strip.buttons[1].click()
        assert w._active_roi is rois[1]
        assert w._all_patches[w._selected_step1_patch_idx].id == 2
        assert [p.id for p in w._all_patches] == [2]
        assert 3 not in w._preseg_patches.selected_ids()
        assert w._step0_active_roi_id == w._roi_id(rois[1])
        w._toggle_roi(0, False)
        w._patch_strip.menu_actions[0].trigger()
        assert w._active_roi is rois[1]
        assert w._roi_id(rois[0]) in w._disabled_region_ids
    finally:
        w.close()


def test_slide_seed_arriving_after_roi_switch_is_used(tmp_path, monkeypatch):
    import threading
    import time
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from block01.workers import display_seed_worker
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    started, release = threading.Event(), threading.Event()
    original = display_seed_worker.seed_display_range
    def delayed(array):
        started.set()
        release.wait(3)
        return original(array)
    monkeypatch.setattr(display_seed_worker, "seed_display_range", delayed)
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page._roi_model.adopt(rois=_rois()[:2], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert w._display.request_mapping_seed("CD3")
        assert started.wait(2)
        page._roi_strip.buttons[1].click()
        release.set()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and w._display._seed_worker.is_busy():
            app.processEvents()
            time.sleep(.005)
        app.processEvents()
        assert w._display.state.mapping("CD3") == pytest.approx((*original(image), 1.0))
    finally:
        release.set()
        w.close()




def test_tiny_roi_without_overview_samples_keeps_window(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), np.arange(256, dtype=np.float32).reshape(16, 16))
        page._rebuild_channel_list()
        roi = dict(_rois()[0], bbox_fullres=[1, 2, 1, 2], polygon_fullres=[[1, 1], [2, 1], [2, 2], [1, 2]])
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        before = (wb._sp_min.value(), wb._sp_max.value())
        assert not wb._btn_auto.isEnabled()
        assert wb._btn_reset.isEnabled()
        assert not wb._roi_samples_hint.isHidden()
        wb._btn_auto.click()
        wb._btn_reset.click()
        assert (wb._sp_min.value(), wb._sp_max.value()) == before
    finally:
        w.close()


def test_first_save_handoff_keeps_the_current_roi_window(tmp_path, monkeypatch):
    import numpy as np
    from block01.qt import QtWidgets
    from block01.ui.step0.roi_context_model import Patch
    from test_step1_preseg_run_ui import _window, _quiet
    from test_multiroi_roi_ui import _rois
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    notices = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *args: notices.append(args[2]))
    try:
        page = w._step0
        slide = _write_slide(tmp_path / "real.ome.tif", shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path, page.output_dir = slide, str(tmp_path / "project")
        page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
        page._analysis_region_mode = "roi"
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        rois = _rois()
        patches = [Patch((1, 8, 21, 28), 1)]
        page.overview.set_rois_and_patches(rois, patches, False)
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        w._roi_slide_id = ""
        w._sync_step0_roi_blocks()
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999))
        for channel in ("DAPI", "CD8"):
            page.install_tissue_lowres(channel, page.tissue_dataset_token(), np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999))
        page._rebuild_channel_list()
        page._roi_strip.buttons[1].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_max.setValue(9000)
        wb._sp_min.setValue(100)
        page.set_display_mapping("DAPI", 3, 9000, 1)
        expected = (wb._sp_min.value(), wb._sp_max.value(), wb._sp_gamma.value())
        page._roi_strip.buttons[0].click()
        wb._sp_min.setValue(20)
        page._roi_strip.buttons[1].click()
        assert (wb._sp_min.value(), wb._sp_max.value(), wb._sp_gamma.value()) == pytest.approx(expected)
        page._btn_continue.click()
        assert w.step0_done
        saved = load_channel_remap_config(page._step0_conditioning_config_path())
        assert set(saved["rois"]) == {w._roi_id(roi) for roi in rois}
        from block01.core.display_mapping import seed_display_range
        slide_window = seed_display_range(np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999))
        for ch in ("DAPI", "CD3", "CD8"):
            params = saved["rois"][w._roi_id(rois[2])]["channels"][ch]
            assert (params["min"], params["max"]) == pytest.approx(slide_window)
        assert any("remap: A CD3; B CD3" in str(message) for message in notices)
        r2_saved = saved["rois"][w._roi_id(rois[1])]
        assert r2_saved["channels"]["CD3"]["min"] == pytest.approx(expected[0])
        assert r2_saved["channels"]["CD3"]["calibration_source_identity"]["roi_bbox_fullres"] == rois[1]["bbox_fullres"]
        assert r2_saved["source_mixture_mode"]
        assert r2_saved["camp_source_policy"]
        assert w._roi_id(w._active_roi) == w._roi_id(rois[1])
        assert w._display.state.mapping("CD3") == pytest.approx(expected)
        assert w._load_step0_remap_params()[0]["CD3"]["min"] == pytest.approx(expected[0])
        wb._sp_min.setValue(120)
        page._roi_strip.buttons[0].click()
        wb._sp_min.setValue(25)
        assert page.rm_save_shared_windows()
        from block01.utils import run_store
        session = run_store.load_session(page._roi_context["roi_dir"])
        drafts = session["drafts"]["shared_windows"]["rois"]
        assert drafts[w._roi_id(rois[0])]["params"]["CD3"]["min"] == 25
        assert drafts[w._roi_id(rois[1])]["params"]["CD3"]["min"] == 120
        drafts[w._roi_id(rois[1])]["params"].pop("DAPI", None)
        drafts[w._roi_id(rois[1])]["user_adjusted"] = [
            ch for ch in drafts[w._roi_id(rois[1])]["user_adjusted"] if ch != "DAPI"]
        run_store.save_session(page._roi_context["roi_dir"], session)
        remap_path = page._step0_conditioning_config_path()
        with open(remap_path, "rb") as f:
            remap_bytes = f.read()
        with open(remap_path, "wb") as f:
            f.write(b"temporarily unavailable")
        monkeypatch.setattr(page, "_choose_workspace", lambda rows: rows[0] if rows else None)
        assert page._open_existing_workspace() is not None
        page.dataset_committed.emit({"gen": page._dataset_gen, "ome_path": page.ome_path, "output_dir": page.output_dir})
        assert page._announce_opened_workspace()
        assert not w._step1_context_ready
        page._roi_strip.buttons[1].click() if w._step0_active_roi_id != w._roi_id(rois[1]) else None
        page.set_display_mapping("CD8", 7, 8000, 1)
        page._roi_strip.buttons[0].click()
        page.set_display_mapping("CD8", 9, 8000, 1)
        with open(remap_path, "wb") as f:
            f.write(remap_bytes)
        assert w._handoff_ready(lambda: None, lambda _: None) == "ready"
        session = run_store.load_session(page._roi_context["roi_dir"])
        restored = session["drafts"]["shared_windows"]["rois"][w._roi_id(rois[1])]
        assert restored["params"]["DAPI"]["min"] == pytest.approx(3)
        assert restored["params"]["CD3"]["min"] == pytest.approx(120)
        assert restored["params"]["CD8"]["min"] == pytest.approx(7)
        assert session["drafts"]["shared_windows"]["rois"][w._roi_id(rois[0])]["params"]["CD8"]["min"] == pytest.approx(9)
        page._roi_strip.buttons[0].click() if w._step0_active_roi_id != w._roi_id(rois[0]) else None
        assert wb._sp_min.value() == pytest.approx(25)
        page._roi_strip.buttons[1].click()
        assert wb._sp_min.value() == pytest.approx(120)
        page._btn_save_menu.menu().actions()[0].trigger()
        copied = load_channel_remap_config(page._step0_conditioning_config_path())
        assert copied["rois"][w._roi_id(rois[0])]["channels"]["CD3"]["min"] == 25
        assert copied["rois"][w._roi_id(rois[1])]["channels"]["CD3"]["min"] == 120
        page._roi_strip.buttons[0].click()
        page._apply_roi_menu.actions()[0].trigger()
        session = run_store.load_session(page._roi_context["roi_dir"])
        applied = session["drafts"]["shared_windows"]["rois"][w._roi_id(rois[1])]
        assert applied["params"]["CD3"]["min"] == 25
        assert "CD3" in applied["user_adjusted"]
    finally:
        w.close()


def test_deleting_current_roi_restores_the_next_roi_window(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtTest, QtWidgets
    from test_step1_preseg_run_ui import _window

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = [dict(name=name, bbox_fullres=[32, 64, x, x + 32],
                     polygon_fullres=[[x, 32], [x + 32, 32], [x + 32, 64], [x, 64]],
                     polygon_display=[[x / 32, 1], [(x + 32) / 32, 1], [(x + 32) / 32, 2], [x / 32, 2]],
                     color="#61afef") for name, x in (("A", 0), ("B", 64))]
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page._on_rois_changed(rois)
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[1].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_min.setValue(5001)
        assert wb._sp_min.value() == 5001
        popup = page._ensure_tissue_navigator()
        popup.resize(700, 600)
        popup.show()
        QtTest.QTest.qWaitForWindowExposed(popup)
        page._roi_list.setCurrentRow(1)
        page._btn_del_roi.click()
        assert w._step0_active_roi_id == w._roi_id(rois[0])
        assert len(page._roi_model.rois) == 1
        assert not w._active_region_ids
        assert wb._sp_min.value() == 5001
        page._roi_strip.buttons[0].click()
        assert wb._sp_min.value() != 5001
    finally:
        w.close()


def test_apply_all_and_choose_roi_windows(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtCore, QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), np.arange(128 * 128, dtype=np.float32).reshape(128, 128))
        page.install_tissue_lowres("DAPI", page.tissue_dataset_token(), np.arange(128 * 128, dtype=np.float32).reshape(128, 128))
        page._rebuild_channel_list()
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._analysis_region_mode = "roi"
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        page.current_channel = "CD3"
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        app.processEvents()
        wb._sp_max.setValue(1000)
        wb._sp_min.setValue(30)
        wb._sp_gamma.setValue(1.4)
        assert wb._sp_min.value() == pytest.approx(30)
        wb.set_active_channel("DAPI")
        wb._sp_max.setValue(900)
        wb._sp_min.setValue(50)
        wb.set_active_channel("CD3")
        page._apply_roi_menu.actions()[0].trigger()
        assert page._roi_window_records[w._roi_id(rois[1])]["params"]["CD3"]["min"] == pytest.approx(30)
        assert page._roi_window_records[w._roi_id(rois[1])]["params"]["DAPI"]["min"] == pytest.approx(50)
        page._roi_strip.buttons[1].click()
        assert wb._sp_min.value() == pytest.approx(30)
        assert wb._sp_gamma.value() == pytest.approx(1.4)
        wb._sp_min.setValue(40)
        def choose():
            dlg = app.activeModalWidget()
            assert "Apply B settings to" in dlg.windowTitle()
            boxes = dlg.findChildren(QtWidgets.QCheckBox)
            boxes[0].setChecked(True)
            dlg.accept()
        QtCore.QTimer.singleShot(0, choose)
        page._apply_roi_menu.actions()[1].trigger()
        page._roi_strip.buttons[0].click()
        assert wb._sp_min.value() == pytest.approx(40)
        page._roi_strip.buttons[2].click()
        assert wb._sp_min.value() == pytest.approx(30)
    finally:
        w.close()


def test_deleted_roi_redrawn_in_same_place_does_not_restore_window_or_draft(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtCore, QtTest, QtWidgets
    from block01.utils import run_store
    from test_step1_preseg_run_ui import _window
    from test_step0_roi_no_overlap import draw, box

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), np.arange(128 * 128, dtype=np.float32).reshape(128, 128))
        page._rebuild_channel_list()
        popup = page._ensure_tissue_navigator()
        popup.resize(700, 600)
        popup.show()
        QtTest.QTest.qWaitForWindowExposed(popup)
        panel = popup.overview
        panel.ds = 1
        panel.full_h = panel.full_w = panel.ov_h = panel.ov_w = 128
        panel.vb.setRange(QtCore.QRectF(0, 0, 128, 128), padding=0)
        panel.set_rois_and_patches([], [], full_wsi_mode=False)
        page._roi_model.adopt(rois=[], patches=[], full_wsi_mode=False)
        page._analysis_region_mode = "roi"
        page._btn_mode_roi.click()
        points = box(20, 20, 80, 80)
        draw(panel, points)
        assert len(page._roi_model.rois) == 1
        roi = page._roi_model.rois[0]
        old_id = w._roi_id(roi)
        page._roi_strip.buttons[0].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_max.setValue(15000)
        wb._sp_min.setValue(5001)
        assert wb._sp_min.value() == 5001
        ws = tmp_path / "project" / "rois" / "ws"
        ws.mkdir(parents=True)
        (ws / "roi_manifest.json").write_text("{}")
        session = run_store.load_session(str(ws))
        session["editing"] = {"correct_run": "rois/ws/runs/correct_a", "geometry_revision": 0}
        run_store.save_session(str(ws), session)
        page._roi_context = {"roi_dir": str(ws)}
        page._windows_workspace = (str(ws), session["editing"]["correct_run"])
        assert page.rm_save_shared_windows()
        assert old_id in run_store.load_session(str(ws))["drafts"]["shared_windows"]["rois"]
        page._roi_list.setCurrentRow(0)
        page._btn_del_roi.click()
        assert not page._roi_model.rois
        assert old_id not in run_store.load_session(str(ws))["drafts"]["shared_windows"]["rois"]
        draw(panel, [(x + .5, y + .5) for x, y in roi["polygon_display"]])
        assert len(page._roi_model.rois) == 1
        assert w._roi_id(page._roi_model.rois[0]) == old_id
        assert not page._roi_strip.apply_button.isEnabled()
        page._roi_strip.buttons[0].click()
        assert wb._sp_min.value() != 5001
        assert old_id not in run_store.load_session(str(ws))["drafts"]["shared_windows"]["rois"]
    finally:
        w.close()


def test_diagonal_roi_samples_use_every_pixel_center(tmp_path, monkeypatch):
    import numpy as np
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        w._step0.loader.shape = (32768, 32768)
        roi = {"polygon_fullres": [[64, 768], [640, 448], [416, 864]]}
        samples = w._step0._roi_intensity_samples(np.ones((512, 512)), roi)
        assert samples.size == 20
    finally:
        w.close()


def test_switch_to_unsampled_roi_then_apply_and_save_reports_missing_pixels(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    warnings = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), np.arange(256, dtype=np.float32).reshape(16, 16))
        page._rebuild_channel_list()
        rois = _rois()[:2]
        rois[1] = dict(rois[1], bbox_fullres=[1, 2, 21, 22], polygon_fullres=[[21, 1], [22, 1], [22, 2], [21, 2]])
        page._analysis_region_mode = "roi"
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_max.setValue(100)
        wb._sp_min.setValue(10)
        page._roi_strip.buttons[1].click()
        assert wb._raw.get("CD3") is None
        from block01.core.display_mapping import seed_display_range
        assert page.display.state.mapping("CD3") == pytest.approx((*seed_display_range(np.arange(256, dtype=np.float32).reshape(16, 16)), 1.0))
        assert not wb._btn_auto.isEnabled()
        page._roi_strip.buttons[0].click()
        page._apply_roi_menu.actions()[0].trigger()
        assert page._persist_step0_remap_config()
        assert not warnings
    finally:
        w.close()



def test_noninteger_overview_scale_samples_pixel_centres(tmp_path, monkeypatch):
    import numpy as np
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        w._step0.loader.shape = (1000, 1000)
        roi = {"polygon_fullres": [[100, 200], [700, 200], [700, 800], [100, 800]]}
        samples = w._step0._roi_intensity_samples(np.ones((37, 37)), roi)
        assert samples.size == 22 * 23
    finally:
        w.close()


def test_load_new_slide_after_full_window_and_roi_does_not_inherit(tmp_path, monkeypatch):
    from block01.qt import QtWidgets
    from test_step0_dataset_switch import _fresh_page, _switch_to_b
    from test_multiroi_roi_ui import _rois
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    page = _fresh_page(tmp_path, monkeypatch)
    try:
        page.set_display_mapping("CD3", 123, 987, 1.2)
        page._roi_model.adopt(rois=_rois()[:1], patches=[], full_wsi_mode=False)
        roi = page._roi_model.rois[0]
        page.set_intensity_roi("reg_a", roi, 0)
        _switch_to_b(page, tmp_path, monkeypatch)
        assert page.display.state.mapping("CD3") != (123, 987, 1.2)
        assert "reg_a" not in page._roi_window_records
        assert "full_wsi" not in page._roi_window_records or page._roi_window_records["full_wsi"]["params"].get("CD3", {}).get("min") != 123
    finally:
        page.deleteLater()


def test_save_button_reports_an_unsampled_applied_roi(tmp_path, monkeypatch):
    import numpy as np
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window, _quiet
    from test_multiroi_roi_ui import _rois
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    warnings = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a: warnings.append(a[2]))
    try:
        page = w._step0
        slide = _write_slide(tmp_path / "real.ome.tif", shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path, page.output_dir = slide, str(tmp_path / "project")
        page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
        page._analysis_region_mode = "roi"
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        rois = [_rois()[0], dict(name="Tiny", bbox_fullres=[900, 901, 900, 901],
                                 polygon_fullres=[[900, 900], [901, 900], [901, 901], [900, 901]])]
        page.overview.set_rois_and_patches(rois, [], False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._roi_slide_id = ""
        w._sync_step0_roi_blocks()
        for channel in ("DAPI", "CD3", "CD8"):
            page.install_tissue_lowres(channel, page.tissue_dataset_token(), np.arange(256 * 256, dtype=np.float32).reshape(256, 256))
        page._rebuild_channel_list()
        w._display.show_intensity("CD3")
        page._cond_workbench.set_active_channel("CD3")
        page._apply_roi_menu.actions()[0].trigger()
        page._btn_continue.click()
        assert not warnings
        assert w.step0_done
    finally:
        w.close()
def test_unadjusted_roi_windows_share_slide_seed_and_closed_keeps_display(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from block01.core.display_mapping import seed_display_range
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        for ch in ("DAPI", "CD3"):
            page.install_tissue_lowres(ch, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = _rois()[:2]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._analysis_region_mode = "roi"
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        first_pixels = wb._raw["CD3"].copy()
        first = {ch: w._display.state.mapping(ch, nucleus=(ch == "DAPI")) for ch in ("DAPI", "CD3")}
        page._roi_strip.buttons[1].click()
        assert not np.array_equal(first_pixels, wb._raw["CD3"])
        assert {ch: w._display.state.mapping(ch, nucleus=(ch == "DAPI")) for ch in first} == first
        assert first["CD3"] == pytest.approx((*seed_display_range(image), 1))
        wb._sp_min.setValue(100)
        edited = w._display.state.mapping("CD3")
        page._roi_strip.buttons[0].click()
        assert w._display.state.mapping("CD3") == first["CD3"]
        page._roi_strip.buttons[1].click()
        assert w._display.state.mapping("CD3") == edited
        wb._btn_reset.click()
        assert w._display.state.mapping("CD3") == pytest.approx(first["CD3"])
        assert "CD3" not in page._records()["user_adjusted"]
        page._roi_strip.buttons[0].click()
        before = {ch: w._display.state.mapping(ch, nucleus=(ch == "DAPI")) for ch in first}
        page._roi_strip.buttons[0].click()
        assert page.intensity_roi_key() is None
        assert {ch: w._display.state.mapping(ch, nucleus=(ch == "DAPI")) for ch in first} == before
        assert not wb._inspector.isEnabled()
        page._roi_strip.buttons[0].click()
        assert w._display.state.mapping("CD3") == first["CD3"]
    finally:
        w.close()


def test_roi_switch_before_opening_intensity_keeps_all_seeded_windows(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from block01.core.display_mapping import seed_display_range
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        for ch in ("DAPI", "CD3"):
            page.install_tissue_lowres(ch, page.tissue_dataset_token(), image)
            lo, hi = seed_display_range(image)
            w._display.state.fill_seed(ch, lo, hi, 1.0, nucleus=(ch == "DAPI"))
        keys = [("DAPI", False), ("DAPI", True), ("CD3", False)]
        snapshot = lambda: {key: w._display.state.mapping(key[0], nucleus=key[1]) for key in keys}
        expected = snapshot()
        assert all(value is not None for value in expected.values())
        observed = []
        w._display.state.mapping_changed.connect(lambda _ch: observed.append(snapshot()))
        rois = _rois()[:2]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._analysis_region_mode = "roi"
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[1].click()
        page._roi_strip.buttons[0].click()
        page._roi_strip.buttons[0].click()
        assert page.intensity_roi_key() is None
        assert snapshot() == expected
        assert all(s == expected for s in observed)
        page._roi_strip.buttons[0].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_min.setValue(100)
        edited = snapshot()[('CD3', False)]
        page._roi_strip.buttons[1].click()
        assert snapshot() == expected
        page._roi_strip.buttons[0].click()
        assert snapshot()[('CD3', False)] == edited
        assert snapshot()[('DAPI', True)] == expected[('DAPI', True)]
    finally:
        w.close()


def test_unsampled_roi_enables_reset_when_overview_arrives(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.core.display_mapping import seed_display_range
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        roi = dict(_rois()[0], bbox_fullres=[1, 2, 1, 2], polygon_fullres=[[1, 1], [2, 1], [2, 2], [1, 2]])
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        page.overview.set_rois_and_patches([roi], [], full_wsi_mode=False)
        page._analysis_region_mode = "roi"
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        page._rebuild_channel_list()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        assert not wb._btn_reset.isEnabled()
        image = np.arange(256, dtype=np.float32).reshape(16, 16)
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page.wake_intensity_pixels("CD3")
        assert not wb._btn_auto.isEnabled()
        assert wb._btn_reset.isEnabled()
        lo, hi = seed_display_range(image)
        w._display.state.fill_seed("CD3", lo, hi, 1.0)
        wb._sp_gamma.setValue(1.3)
        assert w._display.state.mapping("CD3")[2] == pytest.approx(1.3)
        wb._btn_reset.click()
        assert w._display.state.mapping("CD3") == pytest.approx((lo, hi, 1.0))
        assert "CD3" not in page._records()["user_adjusted"]
    finally:
        w.close()
