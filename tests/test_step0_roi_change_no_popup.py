"""A saved full slide stays editable in the open Tissue Navigator."""

import time

import numpy as np

from block01.qt import QtCore, QtTest, QtWidgets
from block01.qt.QtCore import Qt
from test_overview_patch_editing import _viewport_pos
from test_step1_preseg_run_ui import _quiet, _window, app
from test_v16_a6_workspace import _L
from test_v16_project_identity import _write_slide


def test_full_slide_save_then_two_rois_keeps_navigator_open(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)  # Dismiss the normal Save confirmation.
    try:
        page = w._step0
        slide = _write_slide(tmp_path / "slide.ome.tif", shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path, page.output_dir = slide, str(tmp_path / "project")
        page.nucleus_channel, page._channel_order = "DAPI", ["DAPI", "CD3", "CD8"]
        page._roi_context = page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        page.overview.set_rois_and_patches([], [], True)
        page._roi_model.adopt(rois=[], patches=[], full_wsi_mode=True,
                              loader=page.loader, nucleus_channel="DAPI")
        for channel in page._channel_order:
            page.install_tissue_lowres(channel, page.tissue_dataset_token(),
                                       np.arange(1001 * 999, dtype=np.float32).reshape(1001, 999))
        page._rebuild_channel_list()
        w.show()
        page._btn_continue.click()
        assert w.step0_done and w._step1_context_ready
        page.show_tissue_navigator()
        popup = page._tissue_navigator_popup
        panel = popup.overview
        panel.ds = 1
        panel.ov_h, panel.ov_w = panel.full_h, panel.full_w = page.loader.shape
        popup.resize(700, 700)
        QtTest.QTest.qWaitForWindowExposed(popup)
        panel.vb.setRange(QtCore.QRectF(0, 0, panel.ov_w, panel.ov_h), padding=0)
        QtTest.QTest.qWait(20)
        page._btn_mode_roi.click()
        invalidations = []
        page.handoff_invalidated.connect(invalidations.append)
        for count, points in enumerate(([(100, 100), (300, 100), (300, 300)],
                                        [(500, 500), (700, 500), (700, 700)]), 1):
            for x, y in points:
                QtTest.QTest.mouseClick(panel.gview.viewport(), Qt.LeftButton,
                                        pos=_viewport_pos(panel, y, x))
            QtTest.QTest.keyClick(panel.gview, Qt.Key_Return)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                QtWidgets.QApplication.processEvents()
                worker = page._geometry_persist_worker
                if worker is None or not worker.is_busy():
                    break
                QtTest.QTest.qWait(5)
            QtTest.QTest.qWait(50)
            assert len(panel.get_rois()) == count
            assert QtWidgets.QApplication.activeModalWidget() is None
            assert not any(isinstance(widget, QtWidgets.QMessageBox) and widget.isVisible()
                           for widget in QtWidgets.QApplication.topLevelWidgets())
            assert popup.isVisible()
            assert not w.step0_done and not w._step1_context_ready
            assert "ROI changed" not in page._load_status.text()
            assert "ROI changed" not in popup._bar_label.text()
        assert invalidations and invalidations[0]["reason"] == "roi_changed"
    finally:
        w.close()
