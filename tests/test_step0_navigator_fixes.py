"""F1: exercise drawing and Save through the visible controls."""
import pytest

from block01.qt import QtCore, QtTest, QtWidgets
from block01.qt.QtCore import Qt
from block01.ui.step0 import step0_page as sp
from test_overview_patch_editing import app, _panel, _viewport_pos
from test_step0_correction_param_inheritance import _page


def _vertices(panel, points):
    for x, y in points:
        QtTest.QTest.mouseClick(panel.gview.viewport(), Qt.LeftButton,
                                pos=_viewport_pos(panel, y, x))


def _key(panel, key):
    focus = QtWidgets.QApplication.focusWidget()
    assert focus is panel.gview
    QtTest.QTest.keyClick(focus, key)


@pytest.mark.parametrize('finish', ['enter', 'right'])
def test_rejected_drawing_is_cleared_and_next_roi_can_be_drawn(app, finish):
    panel = _panel('roi')
    try:
        view = panel.gview.viewport()
        _vertices(panel, [(40, 40), (140, 40), (140, 140), (40, 140)])
        _key(panel, Qt.Key_Return)
        _vertices(panel, [(200, 100), (200, 200), (100, 200), (100, 100)])
        if finish == 'enter':
            _key(panel, Qt.Key_Return)
        else:
            QtTest.QTest.mouseClick(view, Qt.RightButton, pos=_viewport_pos(panel, 100, 100))
        assert 'cannot overlap' in panel.hint.text()
        _vertices(panel, [(250, 250), (350, 250), (350, 350), (250, 350)])
        _key(panel, Qt.Key_Return)
        assert [r['name'] for r in panel.get_rois()] == ['ROI_1', 'ROI_2']
        _key(panel, Qt.Key_D)
        assert len(panel.get_rois()) == 1
    finally:
        panel.close()


def test_roi_only_save_reports_count(app, tmp_path, monkeypatch):
    page = _page(app)
    page.output_dir = str(tmp_path / 'project')
    page.patches = []
    panel = page.overview
    panel.ds = 1
    panel.ov_h, panel.ov_w = page.loader.shape
    panel.full_h, panel.full_w = page.loader.shape
    panel.resize(500, 500)
    panel.show()
    panel.vb.setRange(QtCore.QRectF(0, 0, panel.ov_w, panel.ov_h), padding=0)
    QtTest.QTest.qWait(20)
    page._btn_mode_roi.click()
    _vertices(panel, [(3, 3), (18, 3), (18, 18), (3, 18)])
    QtTest.QTest.mouseClick(panel.gview.viewport(), Qt.RightButton,
                            pos=_viewport_pos(panel, 18, 3))
    assert len(panel.get_rois()) == 1
    page._apply_corrected_store = lambda *args: None
    page._emit_complete = lambda *args: True
    messages = []
    monkeypatch.setattr(sp.QMessageBox, 'information', lambda parent, title, text: messages.append((title, text)))
    page._btn_continue.click()
    assert messages[-1] == ('Step0', 'Saved!\nROIs: 1')
    page.close()


@pytest.mark.parametrize('points, finish, reason', [
    ([(30, 30), (100, 30)], 'right', 'at least 3'),
    ([(30, 30), (100, 30), (150, 30)], 'enter', 'bounding box'),
])
def test_invalid_draw_clears_and_z_and_mode_switch_still_work(app, points, finish, reason):
    panel = _panel('roi')
    try:
        view = panel.gview.viewport()
        _vertices(panel, points)
        if finish == 'right':
            QtTest.QTest.mouseClick(view, Qt.RightButton, pos=_viewport_pos(panel, 30, 100))
        else:
            _key(panel, Qt.Key_Return)
        assert reason in panel.hint.text() and 'drawing was cleared' in panel.hint.text()
        _vertices(panel, [(250, 250), (350, 250), (350, 350)])
        _key(panel, Qt.Key_Z)
        _key(panel, Qt.Key_Return)
        assert 'at least 3' in panel.hint.text()
        _vertices(panel, [(250, 250), (350, 250)])
        panel._set_mode('patch')
        panel._set_mode('roi')
        _vertices(panel, [(400, 400), (500, 400), (500, 500)])
        _key(panel, Qt.Key_Return)
        assert len(panel.get_rois()) == 1
    finally:
        panel.close()


def test_full_slide_save_and_unchanged_save_messages(app, tmp_path, monkeypatch):
    from test_step0_correction_param_inheritance import (
        _no_patch_full_wsi_page_with_saved_correction, _prepare_no_patch_intensity_save)
    page, _ = _no_patch_full_wsi_page_with_saved_correction(app, tmp_path)
    _prepare_no_patch_intensity_save(page, monkeypatch)
    messages = []
    monkeypatch.setattr(sp.QMessageBox, 'information', lambda parent, title, text: messages.append((title, text)))
    page._btn_continue.click()
    assert messages[-1][1].startswith('Saved!\nFull slide')
    page._btn_continue.click()
    assert messages[-1] == ('No changes', 'No changes. Nothing saved.')
    page.close()


@pytest.mark.parametrize("key", [Qt.Key_Z, Qt.Key_Return, Qt.Key_D])
def test_popup_keys_follow_canvas_focus(app, key):
    from block01.ui.widgets.tissue_navigator_popup import TissueNavigatorPopup
    from test_overview_patch_editing import _Loader, SLIDE_H, SLIDE_W, DS

    popup = TissueNavigatorPopup(_Loader(), "DAPI")
    panel = popup.overview
    panel.ds = DS
    panel.ov_h, panel.ov_w = SLIDE_H // DS, SLIDE_W // DS
    panel.full_h, panel.full_w = SLIDE_H, SLIDE_W
    popup.resize(500, 500)
    popup.show()
    QtTest.QTest.qWaitForWindowExposed(popup)
    panel.vb.setRange(QtCore.QRectF(0, 0, panel.ov_w, panel.ov_h), padding=0)
    panel._set_mode("roi")
    try:
        _vertices(panel, [(40, 40), (140, 40), (140, 140), (40, 140)])
        focus = QtWidgets.QApplication.focusWidget()
        assert focus is panel.gview
        if key == Qt.Key_D:
            QtTest.QTest.mouseClick(panel.gview.viewport(), Qt.RightButton,
                                    pos=_viewport_pos(panel, 140, 40))
            assert len(panel.get_rois()) == 1
        QtTest.QTest.keyClick(focus, key)
        if key == Qt.Key_Z:
            QtTest.QTest.mouseClick(panel.gview.viewport(), Qt.RightButton,
                                    pos=_viewport_pos(panel, 140, 40))
            assert len(panel.get_rois()[0]["polygon_fullres"]) == 3
        elif key == Qt.Key_Return:
            assert len(panel.get_rois()) == 1
        else:
            assert not panel.get_rois()
    finally:
        popup.close()
