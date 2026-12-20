"""FX-1: ROI histogram loading and retained intensity windows."""
import numpy as np
import pytest
import tifffile

from block01.qt import QtWidgets
from test_multiroi_roi_ui import _rois
from test_step1_preseg_run_ui import _window


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def test_fx_lazy_roi_histogram(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        for name in ("DAPI", "CD3"):
            page.install_tissue_lowres(name, page.tissue_dataset_token(), image)
        page._rebuild_channel_list()
        rois = _rois()[:2]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        wb._sp_min.setValue(20)
        wb._sp_max.setValue(110)
        wb._sp_gamma.setValue(1.4)
        first = dict(page._records("shared")["params"]["CD3"])
        page._roi_strip.buttons[1].click()
        assert wb._raw["CD3"] is not None
        assert wb._raw["DAPI"] is None
        wb._btn_auto.click()
        second = dict(page._records("shared")["params"]["CD3"])
        page._roi_strip.buttons[0].click()
        assert page._records("shared")["params"]["CD3"] == first
        assert "CD3" in page._records("shared")["user_adjusted"]
        page._roi_strip.buttons[1].click()
        assert page._records("shared")["params"]["CD3"] == second
        assert "CD3" in page._records("shared")["user_adjusted"]
    finally:
        w.close()


def test_fx_late_overview_and_reopen(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page._rebuild_channel_list()
        rois = _rois()[:2]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        page._roi_strip.buttons[0].click()
        w._display.show_intensity("CD3")
        wb = page._cond_workbench
        wb.set_active_channel("CD3")
        page._roi_strip.buttons[1].click()
        image = np.arange(128 * 128, dtype=np.float32).reshape(128, 128)
        page.install_tissue_lowres("DAPI", page.tissue_dataset_token(), image)
        page.adopt_tissue_lowres("DAPI")
        assert wb._raw["DAPI"] is None
        page.install_tissue_lowres("CD3", page.tissue_dataset_token(), image)
        page.adopt_tissue_lowres("CD3")
        assert wb._raw["CD3"] is not None
        wb.set_active_channel("DAPI")
        assert wb._raw["DAPI"] is not None
        page._roi_strip.buttons[1].click()
        page._roi_strip.buttons[1].click()
        assert wb._raw["DAPI"] is not None
    finally:
        w.close()
