"""V17-A shared intensity, using synthetic slide pixels."""
import numpy as np
import pytest
import tifffile

from block01.core.channel_remap import compute_qupath_auto_minmax
from block01.core.display_mapping import seed_display_range
from block01.qt import QtWidgets
from test_multiroi_roi_ui import _rois
from test_step1_preseg_run_ui import _window


def test_three_rois_share_edits_auto_reset_and_dots(tmp_path, monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16),
                         ome=True, metadata={"axes": "CYX"})
        image = np.full((128, 128), 900, dtype=np.float32)
        for x, base in ((0, 10), (20, 300), (40, 600)):
            image[:11, x:x + 11] = np.arange(121).reshape(11, 11) + base
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert page._roi_strip.apply_button is None
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        wb._sp_min.setValue(20)
        wb._sp_max.setValue(110)
        wb._sp_gamma.setValue(1.4)
        row = page._channel_rows["CD3"]["row_widget"]
        for i in (1, 2, 0, 2):
            page._roi_strip.buttons[i].click()
            assert (wb._sp_min.value(), wb._sp_max.value(), wb._sp_gamma.value()) == pytest.approx((20, 110, 1.4))
            assert row.state_slot.property("state") == "unsaved"
        expected = compute_qupath_auto_minmax(np.concatenate([image[:10, x:x + 10].ravel() for x in (0, 20, 40)]), saturation=wb._auto_saturation, exclude_zero=False)
        wb._btn_auto.click()
        assert (wb._sp_min.value(), wb._sp_max.value()) == pytest.approx(expected, abs=0.05)
        auto = (wb._sp_min.value(), wb._sp_max.value(), wb._sp_gamma.value())
        page._roi_strip.buttons[1].click()
        assert (wb._sp_min.value(), wb._sp_max.value(), wb._sp_gamma.value()) == pytest.approx(auto)
        wb._btn_reset.click()
        assert w._display.state.mapping("CD3") == pytest.approx((*seed_display_range(image), 1.0))
        for i in (0, 2, 1):
            page._roi_strip.buttons[i].click()
            assert w._display.state.mapping("CD3") == pytest.approx((*seed_display_range(image), 1.0))
            assert row.state_slot.property("state") == "unchanged"
    finally:
        w.close()


def test_save_copies_windows_and_roi_provenance_and_reopens(tmp_path, monkeypatch):
    from block01.ui.step0.roi_context_model import Patch
    from block01.utils.channel_remap_config import load_channel_remap_config
    from test_step1_preseg_run_ui import _quiet
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    notices = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a: notices.append(a[2]))
    try:
        page = w._step0
        slide = _write_slide(tmp_path / "shared.ome.tif", shape=(1001, 999), seed=0)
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
        image = np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999)
        for ch in ("DAPI", "CD3", "CD8"):
            page.install_tissue_lowres(ch, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_max.setValue(9000)
        wb._sp_min.setValue(100)
        wb._sp_gamma.setValue(1.4)
        page._btn_continue.click()
        assert w.step0_done
        saved = load_channel_remap_config(page._step0_conditioning_config_path())
        for roi in rois:
            channels = saved["rois"][w._roi_id(roi)]["channels"]
            entry = channels["CD3"]
            assert (entry["min"], entry["max"], entry["gamma"]) == pytest.approx((100, 9000, 1.4))
            for channel in ("DAPI", "CD3", "CD8"):
                source = channels[channel]["calibration_source_identity"]
                assert source["roi_bbox_fullres"] == roi["bbox_fullres"]
                assert source["roi_name"] == roi["name"]
                assert source["channel_name"] == channel
                assert source["channel_key"] == channel
                assert source["channel_index"] == page.loader.ch_map[channel]
                assert source["actual_source_path"] == slide
                assert channels[channel]["source_request"]["channel_name"] == channel
        assert any("remap: CD3" in message for message in notices)
        del w._committed_fusion_settings
        w._set_step_active(1)
        w.config.set_channel_visible("CD3", True)
        w.config.set_fusion_enabled("CD3", True)
        w.config._rows["CD3"].spin.setValue(0.5)
        assert w._commit_fusion_settings()
        snapshot = w._committed_fusion_settings()
        assert (snapshot["display_mapping"]["CD3"]["min"], snapshot["display_mapping"]["CD3"]["max"],
                snapshot["display_mapping"]["CD3"]["gamma"]) == pytest.approx((100, 9000, 1.4))
        assert not w._fusion_settings_dirty()
        w._roi_strip.menu_actions[1].trigger()
        assert not w._fusion_settings_dirty()
        from block01.ui import main_window as mw
        monkeypatch.setattr(mw, "OUTPUT_DIR", str(tmp_path / "project"))
        monkeypatch.setattr(mw, "OME_TIFF_FILE", slide)
        workers = []
        monkeypatch.setattr(type(w), "_start_fusion_worker",
                            lambda self, worker, *a, **k: workers.append(worker))
        w._save()
        assert len(workers) == 1
        assert workers[0].fusion_cfg["channel_remap_params"] == snapshot["display_mapping"]
        # Run the actual Generate worker on a small synthetic image and compare
        # both ROI stores with the independently composed committed mapping.
        from block01.ui.step0.overview_panel import FullFusionWorker
        from block01.core.channel_remap import apply_channel_remap
        from block01.core.fusion_engine import fuse_channels
        from test_v16_pa_fusion_parity import _Loader as PixelLoader
        import zarr
        loader = PixelLoader()
        cfg = dict(workers[0].fusion_cfg)
        cfg["output_dir"] = str(tmp_path / "generated")
        worker = FullFusionWorker(loader, cfg, 1, 1, rois=rois[:2])
        errors = []
        worker.error.connect(errors.append)
        worker.run()
        assert not errors
        groups = {name: data["channels"] for name, data in cfg["groups"].items()}
        weights = {name: data["group_weight"] for name, data in cfg["groups"].items()}
        for roi in rois[:2]:
            y0, y1, x0, x1 = roi["bbox_fullres"]
            signals = {ch: apply_channel_remap(px[y0:y1, x0:x1], snapshot["display_mapping"][ch]).astype(np.float32)
                       for ch, px in loader._px.items() if ch in snapshot["display_mapping"]}
            cyto, nuc = fuse_channels(signals, groups, weights,
                                      cfg["nucleus"]["channel"], cfg["nucleus"]["weight"])
            expected_pixels = np.stack([(cyto * 65535).astype(np.uint16),
                                        (nuc * 65535).astype(np.uint16)], axis=-1)
            actual = np.asarray(zarr.open(str(tmp_path / "generated" / f"fused_{roi['name']}.zarr"), mode="r"))
            assert np.array_equal(actual, expected_pixels)
        page.set_display_mapping("CD3", 110, 9000, 1.4)
        assert w._fusion_settings_dirty()
        page.set_display_mapping("CD3", 100, 9000, 1.4)
        monkeypatch.setattr(page, "_choose_workspace", lambda rows: rows[0] if rows else None)
        assert page._open_existing_workspace() is not None
        page.dataset_committed.emit({"gen": page._dataset_gen, "ome_path": page.ome_path, "output_dir": page.output_dir})
        assert page._announce_opened_workspace()
        assert page.display.state.mapping("CD3") == pytest.approx((100, 9000, 1.4))
        # Legacy per-ROI windows use the first saved ROI's complete set.
        from block01.utils import run_store
        from block01.utils.channel_remap_config import save_channel_remap_config
        remap_path = page._step0_conditioning_config_path()
        legacy = load_channel_remap_config(remap_path)
        entries = list(legacy["rois"].values())
        entries[1]["channels"]["CD3"]["min"] = 200
        save_channel_remap_config(legacy, remap_path)
        ws = page._roi_context["roi_dir"]
        sess = run_store.load_session(ws)
        (sess.get("drafts") or {}).pop("shared_windows", None)
        run_store.save_session(ws, sess)
        page._restore_workspace_windows(ws)
        assert page.display.state.mapping("CD3") == pytest.approx((100, 9000, 1.4))
    finally:
        w.close()


def test_correction_product_advisory(tmp_path, monkeypatch):
    from block01.ui.step0.roi_context_model import Patch
    from block01.utils.channel_remap_config import load_channel_remap_config
    from test_step1_preseg_run_ui import _quiet
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    monkeypatch.setattr(QtWidgets.QMessageBox, "critical", lambda *a: print("V17_CORRECTION_ERROR", a[2]))
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a: print("V17_CORRECTION_WARNING", a[2]))
    notices = []
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a: notices.append(a[2]))
    try:
        page = w._step0
        slide = _write_slide(tmp_path / "shared.ome.tif", shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        pixels = tifffile.imread(slide)
        page.loader._read_roi_zarr = lambda index, y0, y1, x0, x1: pixels[index, y0:y1, x0:x1]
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
        image = np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999)
        for ch in ("DAPI", "CD3", "CD8"):
            page.install_tissue_lowres(ch, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb._sp_max.setValue(9000)
        wb._sp_min.setValue(100)
        wb._sp_gamma.setValue(1.4)
        page._channel_decisions["CD3"] = "tophat"
        w.step0_done = False
        page._btn_continue.click()
        import time
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not w.step0_done:
            app.processEvents()
            time.sleep(0.02)
        assert w.step0_done
        del w._committed_fusion_settings
        w._set_step_active(1)
        w.config.set_channel_visible("CD3", True)
        w.config.set_fusion_enabled("CD3", True)
        w.config._rows["CD3"].spin.setValue(0.5)
        w._roi_strip.menu_actions[1].trigger()
        assert w._roi_id(w._active_roi) == w._roi_id(rois[1])
        assert w._commit_fusion_settings()
        snapshot = w._committed_fusion_settings()
        assert snapshot["bound_to"]["components"]["CD3"][0] == "tophat"
        assert snapshot["bound_to"]["components"]["CD3"][1]
        monkeypatch.setattr(page, "_choose_workspace", lambda rows: rows[0] if rows else None)
        assert page._open_existing_workspace() is not None
        page.dataset_committed.emit({"gen": page._dataset_gen, "ome_path": page.ome_path, "output_dir": page.output_dir})
        assert page._announce_opened_workspace()
        assert w._roi_id(w._active_roi) == w._roi_id(rois[0])
        assert "CD3" not in w._changed_fusion_components(snapshot)
        # Restore the synthetic overview pixels after reopening, then run a
        # correction with a different parameter.
        for ch in ("DAPI", "CD3", "CD8"):
            page.install_tissue_lowres(ch, page.tissue_dataset_token(), image)
        monkeypatch.setattr(page, "_slide_lowres_array", lambda *a, **k: image)
        page._tophat_slider.setValue(page._tophat_slider.value() + 1)
        w.step0_done = False
        page._btn_continue.click()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not w.step0_done:
            app.processEvents()
            time.sleep(0.02)
        assert w.step0_done
        assert "CD3" in w._changed_fusion_components(snapshot)
    finally:
        w.close()


def _saved_workspace(tmp_path, monkeypatch):
    from block01.ui.step0.roi_context_model import Patch
    from test_step1_preseg_run_ui import _quiet
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", lambda *a: None)
    page = w._step0
    slide = _write_slide(tmp_path / "shared.ome.tif", shape=(1001, 999), seed=0)
    page.loader = _L(slide)
    page.ome_path, page.output_dir = slide, str(tmp_path / "project")
    page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
    page._analysis_region_mode = "roi"
    page._roi_context = page._roi_context_sig = None
    page.overview.loader = page.loader
    page.overview.full_h, page.overview.full_w = page.loader.shape
    rois = _rois()[:2]
    patches = [Patch((1, 8, 21, 28), 1)]
    page.overview.set_rois_and_patches(rois, patches, False)
    page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
    w._roi_slide_id = ""
    w._sync_step0_roi_blocks()
    image = np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999)
    for ch in page._channel_order:
        page.install_tissue_lowres(ch, page.tissue_dataset_token(), image)
    page._rebuild_channel_list()
    w._display.show_intensity("CD3")
    page.set_display_mapping("CD3", 100, 9000, 1.4)
    page._btn_continue.click()
    assert w.step0_done
    monkeypatch.setattr(page, "_choose_workspace", lambda rows: rows[0] if rows else None)
    return w, page, rois, image


@pytest.mark.parametrize("deleted", [0, 1])
def test_deleted_roi_reopen_keeps_shared_draft(tmp_path, monkeypatch, deleted):
    from block01.utils import run_store
    w, page, rois, _image = _saved_workspace(tmp_path, monkeypatch)
    try:
        page.set_display_mapping("CD3", 25, 9000, 1.4)
        page._delete_rois_by_index([deleted])
        ws = page._roi_context["roi_dir"]
        assert page._open_existing_workspace() is not None
        assert page._announce_opened_workspace()
        assert page.display.state.mapping("CD3") == pytest.approx((25, 9000, 1.4))
        draft = run_store.load_session(ws)["drafts"]["shared_windows"]["rois"]
        assert all(entry["params"]["CD3"]["min"] == 25 for entry in draft.values())
    finally:
        w.close()


def test_reset_after_failed_handoff_survives_retry(tmp_path, monkeypatch):
    w, page, _rois_saved, image = _saved_workspace(tmp_path, monkeypatch)
    try:
        path = page._step0_conditioning_config_path()
        with open(path, "rb") as f:
            data = f.read()
        with open(path, "w") as f:
            f.write("invalid")
        assert page._open_existing_workspace() is not None
        assert page._announce_opened_workspace()
        assert not w._step1_context_ready
        w._display.show_intensity("CD3")
        page._cond_workbench.set_active_channel("CD3")
        page._cond_workbench._btn_reset.click()
        expected = (*seed_display_range(image), 1.0)
        assert page.display.state.mapping("CD3") == pytest.approx(expected)
        page.set_display_mapping("CD8", 12, 8000, 1.2)
        with open(path, "wb") as f:
            f.write(data)
        assert w._handoff_ready(lambda: None, lambda _: None) == "ready"
        assert page.display.state.mapping("CD3") == pytest.approx(expected)
        assert page.display.state.mapping("CD8") == pytest.approx((12, 8000, 1.2))
    finally:
        w.close()


def test_add_roi_and_dapi_edit_reset_keep_shared_values(tmp_path, monkeypatch):
    w, page, rois, image = _saved_workspace(tmp_path, monkeypatch)
    try:
        page.set_display_mapping("CD3", 25, 9000, 1.4)
        added = _rois()[2]
        all_rois = rois + [added]
        page.overview.set_rois_and_patches(all_rois, [], False)
        page.overview.rois_changed.emit(all_rois)
        page.overview.patches_changed.emit([])
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[2].click()
        assert page.display.state.mapping("CD3") == pytest.approx((25, 9000, 1.4))
        w._display.show_intensity("DAPI")
        wb = page._cond_workbench
        wb.set_active_channel("DAPI")
        page.set_display_mapping("DAPI", 50, 9000, 1.3)
        assert page.display.state.mapping("DAPI") == pytest.approx((50, 9000, 1.3))
        assert page.display.state.mapping("DAPI", nucleus=True) == pytest.approx((50, 9000, 1.3))
        wb._btn_reset.click()
        expected = (*seed_display_range(image), 1.0)
        assert page.display.state.mapping("DAPI") == pytest.approx(expected)
        assert page.display.state.mapping("DAPI", nucleus=True) == pytest.approx(expected)
    finally:
        w.close()
