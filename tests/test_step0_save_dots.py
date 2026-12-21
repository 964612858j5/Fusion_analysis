"""Step0 channel dots describe saved settings, not preview computation."""

from test_step0_full_image_first import _finish_run, _no_workers, _page, app


def test_preview_computation_does_not_change_unchanged_dot(app, monkeypatch):
    _no_workers(monkeypatch)
    page = _page(app)
    row = page._channel_rows["CD3"]["row_widget"]
    assert row.state_lbl.text() == "○"

    page._channel_rows["CD3"]["method_cb"].setCurrentText("TopHat")
    _finish_run(page, ["CD3"], method="tophat")
    assert page._channel_compute_state("CD3") == "computed"
    assert row.state_lbl.text() == "○"
    page.close()


def test_editing_roi_window_marks_channel_unsaved(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = window._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16),
                         ome=True, metadata={"axes": "CYX"})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128) + 10
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        page._roi_model.adopt(rois=_rois()[:1], patches=[], full_wsi_mode=False)
        window._sync_step0_roi_blocks()
        window._display.show_intensity("CD3")
        page._cond_workbench.set_active_channel("CD3")
        app.processEvents()
        row = page._channel_rows["CD3"]["row_widget"]
        assert row.state_lbl.text() == "○"
        spin = page._cond_workbench._sp_min
        spin.setValue(spin.value() + 10)
        app.processEvents()
        assert row.state_lbl.text() == "●"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_auto_matching_seed_immediately_marks_unsaved(tmp_path, monkeypatch):
    import numpy as np
    import tifffile
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    from test_multiroi_roi_ui import _rois

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = window._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16),
                         ome=True, metadata={"axes": "CYX"})
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(),
                                   np.full((128, 128), 10, dtype=np.float32))
        page._rebuild_channel_list()
        page._roi_model.adopt(rois=_rois()[:1], patches=[], full_wsi_mode=False)
        window._sync_step0_roi_blocks()
        window._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        app.processEvents()
        row = page._channel_rows["CD3"]["row_widget"]
        before = page.display.state.mapping("CD3")
        assert row.state_slot.property("state") == "unchanged"
        assert wb._btn_auto.isEnabled()
        wb._btn_auto.click()
        assert page.display.state.mapping("CD3") == before
        assert row.state_slot.property("state") == "unsaved"
    finally:
        window.close()
        window.deleteLater()
        app.processEvents()


def test_saved_window_reset_and_closing_rois(tmp_path, monkeypatch):
    import os
    import numpy as np
    from block01.qt import QtWidgets, QtGui, QtCore
    from block01.ui import theme
    from block01.ui.step0.roi_context_model import Patch
    from test_step1_preseg_run_ui import _window, _quiet
    from test_multiroi_roi_ui import _rois
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    try:
        page = w._step0
        slide = _write_slide(tmp_path / "dots.ome.tif", shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path, page.output_dir = slide, str(tmp_path / "project")
        page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
        page._analysis_region_mode = "roi"
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        rois = _rois()
        page.overview.set_rois_and_patches(rois, [Patch((1, 8, 21, 28), 1)], False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._roi_slide_id = ""
        w._sync_step0_roi_blocks()
        image = np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999)
        for channel in ("DAPI", "CD3", "CD8"):
            page.install_tissue_lowres(channel, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        row = page._channel_rows["CD3"]["row_widget"]
        captures = []
        screenshot = os.environ.get("BLOCK01_DOTS_SCREENSHOT")
        def capture():
            if screenshot:
                for name in ("dark", "light"):
                    theme.apply(app, name)
                    app.processEvents()
                    image = page._channel_list.grab().toImage()
                    captures.append(image.copy(0, 0, image.width(), min(image.height(), 90)))
        capture()
        wb._sp_max.setValue(9000)
        wb._sp_min.setValue(100)
        assert row.state_slot.property("state") == "unsaved"
        page._btn_continue.click()
        assert w.step0_done
        assert row.state_slot.property("state") == "saved"
        for name, color in (("dark", "#56d990"), ("light", "#178348")):
            theme.apply(app, name)
            app.processEvents()
            assert row.state_slot.palette().color(QtGui.QPalette.WindowText).name() == color
        page._roi_strip.buttons[1].click()
        assert row.state_slot.property("state") == "saved"
        page._roi_strip.buttons[0].click()
        assert row.state_slot.property("state") == "saved"
        saved_min = wb._sp_min.value()
        wb._sp_min.setValue(saved_min + 10)
        assert row.state_slot.property("state") == "unsaved"
        for name, color in (("dark", "#f4c45e"), ("light", "#a66a00")):
            theme.apply(app, name)
            app.processEvents()
            assert row.state_slot.palette().color(QtGui.QPalette.WindowText).name() == color
        with monkeypatch.context() as failed_save:
            failed_save.setattr(page, "_persist_step0_remap_config", lambda: False)
            page._btn_continue.click()
        assert row.state_slot.property("state") == "unsaved"
        # Exercise the existing changed-region Save question's Cancel answer.
        with monkeypatch.context() as cancelled_save:
            cancelled_save.setattr(page, "_roi_context_signature", lambda _rois: ("changed",))
            cancelled_save.setattr(page, "_ask_region_changed", lambda: "cancel")
            page._btn_continue.click()
        assert row.state_slot.property("state") == "unsaved"
        wb._sp_min.setValue(saved_min)
        assert row.state_slot.property("state") == "saved"
        if screenshot:
            wb.set_active_channel("CD8")
            wb._sp_max.setValue(8000)
            wb._sp_min.setValue(200)
            capture()
            wb.set_active_channel("CD3")
            width = max(image.width() for image in captures)
            height = max(image.height() for image in captures)
            canvas = QtGui.QImage(width * 2, height * 2, QtGui.QImage.Format_ARGB32)
            canvas.fill(QtCore.Qt.transparent)
            painter = QtGui.QPainter(canvas)
            for i, image in enumerate(captures):
                painter.drawImage((i // 2) * width, (i % 2) * height, image)
            painter.end()
            assert canvas.save(screenshot)
        wb._btn_reset.click()
        assert row.state_slot.property("state") == "unsaved"
        page._btn_continue.click()
        assert row.state_slot.property("state") == "unchanged"
        wb._sp_min.setValue(wb._sp_min.value() + 10)
        assert row.state_slot.property("state") == "unsaved"
        # Close the currently selected ROI until no ROI remains open.
        for _ in rois:
            if page.intensity_roi_key() is None:
                break
            previous = row.state_slot.property("state")
            index = next(i for i, roi in enumerate(rois)
                         if w._roi_id(roi) == w._step0_active_roi_id)
            page._roi_strip.visibility_changed.emit(index, False)
        assert page.intensity_roi_key() is None
        assert row.state_slot.property("state") == previous
        page._roi_strip.visibility_changed.emit(0, True)
        row.checkbox.click()
        page._dec_top.setChecked(True)
        page._apply_btn.click()
        assert row.state_slot.property("state") == "unsaved"
        page._roi_strip.buttons[1].click()
        assert row.state_slot.property("state") == "unsaved"
        page._dec_radius.setValue(page._dec_radius.value() + 1)
        assert row.state_slot.property("state") == "unsaved"
    finally:
        w.close()
        w.deleteLater()
        app.processEvents()


def test_saved_auto_window_reopens_saved_then_edit_is_unsaved(tmp_path, monkeypatch):
    import numpy as np
    from block01.qt import QtWidgets
    from block01.ui.step0.roi_context_model import Patch
    from test_step1_preseg_run_ui import _window, _quiet
    from test_multiroi_roi_ui import _rois
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    _quiet(monkeypatch)
    slide = _write_slide(tmp_path / "auto.ome.tif", shape=(1001, 999), seed=0)
    image = np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999)
    rois = _rois()

    def prepare(w):
        page = w._step0
        page.loader = _L(slide)
        page.ome_path, page.output_dir = slide, str(tmp_path / "project")
        page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
        page._analysis_region_mode = "roi"
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        page.overview.set_rois_and_patches(rois, [Patch((1, 8, 21, 28), 1)], False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._roi_slide_id = ""
        w._sync_step0_roi_blocks()
        for channel in ("DAPI", "CD3", "CD8"):
            page.install_tissue_lowres(channel, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        w._display.show_intensity("CD3")
        page._cond_workbench.set_active_channel("CD3")
        app.processEvents()
        return page

    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        w._step0._roi_context = w._step0._roi_context_sig = None
        page = prepare(w)
        wb = page._cond_workbench
        assert wb._btn_auto.isEnabled()
        wb._btn_auto.click()
        page._btn_continue.click()
        assert w.step0_done
        workspace = page._roi_context["roi_dir"]
        context = page._roi_context.copy()
        context_sig = page._roi_context_sig
    finally:
        w.close()
        w.deleteLater()
        app.processEvents()

    reopened = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = prepare(reopened)
        page._roi_context = context
        page._roi_context_sig = context_sig
        page._restore_workspace_windows(workspace)
        row = page._channel_rows["CD3"]["row_widget"]
        assert row.state_lbl.text() == "●"
        assert row.state_slot.property("state") == "saved"
        wb = page._cond_workbench
        wb._btn_reset.click()
        assert row.state_lbl.text() == "●"
        assert row.state_slot.property("state") == "unsaved"
        page._btn_continue.click()
        assert row.state_slot.property("state") == "unchanged"
    finally:
        reopened.close()
        reopened.deleteLater()
        app.processEvents()
