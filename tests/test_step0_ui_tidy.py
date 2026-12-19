"""Step0 navigator and Save wording, on synthetic data."""
import pytest
from block01.qt import QtCore, QtGui, QtWidgets
from block01.qt.QtCore import Qt
from block01.ui.step0 import step0_page as sp
from test_step0_background_correction_tab import app
from test_overview_middle_drag_pan import _panel


def test_navigator_view_has_no_navigation_hint_or_bottom_status_and_pans(app):
    panel = _panel(None)
    try:
        assert not hasattr(panel, 'status')
        assert not panel.hint.isVisible()
        view = panel.gview.viewport()
        point = QtCore.QPoint(view.width() // 2, view.height() - 8)
        assert panel.childAt(view.mapTo(panel, point)) is view
        before = panel.vb.viewRange()
        for kind, pos, button, buttons in (
                (QtCore.QEvent.MouseButtonPress, point, Qt.MiddleButton, Qt.MiddleButton),
                (QtCore.QEvent.MouseMove, point + QtCore.QPoint(25, 0), Qt.NoButton, Qt.MiddleButton),
                (QtCore.QEvent.MouseButtonRelease, point + QtCore.QPoint(25, 0), Qt.MiddleButton, Qt.NoButton)):
            event = QtGui.QMouseEvent(kind, QtCore.QPointF(pos), button, buttons, Qt.NoModifier)
            QtWidgets.QApplication.sendEvent(view, event)
        assert panel.vb.viewRange() != before
        panel._show_notice('Patch centre must be inside exactly one ROI')
        assert panel.hint.isVisible() and 'exactly one ROI' in panel.hint.text()
    finally:
        panel.close()


def test_list_rename_gestures_and_save_lock(app, monkeypatch):
    page = sp.Step0Page()
    try:
        assert not hasattr(page, '_btn_rename_roi')
        page._roi_list.addItem('ROI')
        page._patch_list.addItem('P1')
        calls = []
        monkeypatch.setattr(page, '_rename_selected_roi', lambda: calls.append('roi'))
        monkeypatch.setattr(page, '_rename_patch_at', lambda idx: calls.append(('patch', idx)))
        roi = page._roi_list.item(0)
        patch = page._patch_list.item(0)
        page._roi_list.itemDoubleClicked.emit(roi)
        page._patch_list.itemDoubleClicked.emit(patch)
        monkeypatch.setattr(QtWidgets.QMenu, 'exec_', lambda menu, pos: menu.actions()[0])
        for widget in (page._roi_list, page._patch_list):
            widget.resize(200, 100)
            widget.show()
            app.processEvents()
            widget.customContextMenuRequested.emit(widget.visualItemRect(widget.item(0)).center())
        assert calls == ['roi', ('patch', 0), 'roi', ('patch', 0)]
    finally:
        page.close()


def test_save_messages_and_groups(app, monkeypatch):
    page = sp.Step0Page()
    try:
        messages = []
        monkeypatch.setattr(sp.QMessageBox, 'information', lambda parent, title, text: messages.append((title, text)))
        page._show_save_no_changes()
        assert messages[-1] == ('No changes', 'No changes. Nothing saved.')
        monkeypatch.setattr(page, '_records', lambda *args: {'user_adjusted': {'CD3', 'CD8'}})
        page._show_step0_saved({'CD3': 'tophat', 'CD20': 'cucim', 'CD8': 'original'})
        assert messages[-1] == ('Step0', 'Saved!\nFull slide\nremap: Full slide CD3, CD8\ntophat: CD3\ncucim: CD20')
        monkeypatch.setattr(page, '_records', lambda *args: {'user_adjusted': set()})
        page._show_step0_saved({})
        assert messages[-1] == ('Step0', 'Saved!\nFull slide')
    finally:
        page.close()


def test_save_runs_without_raw_question_and_announces_success(app, tmp_path, monkeypatch):
    from test_step0_correction_param_inheritance import (
        _no_patch_full_wsi_page_with_saved_correction, _prepare_no_patch_intensity_save)
    page, _ = _no_patch_full_wsi_page_with_saved_correction(app, tmp_path)
    _prepare_no_patch_intensity_save(page, monkeypatch)
    messages = []
    monkeypatch.setattr(sp.QMessageBox, 'information', lambda parent, title, text: messages.append((title, text)))
    monkeypatch.setattr(sp.QMessageBox, 'question', lambda *args, **kwargs: pytest.fail('unexpected confirmation'))
    page._save_and_continue()
    assert messages[-1][0] == 'Step0'
    assert messages[-1][1].startswith('Saved!')
    assert 'tophat: CD3' in messages[-1][1]
    page.close()


def test_roi_rename_stays_locked_during_save(app, monkeypatch):
    page = sp.Step0Page()
    try:
        page.overview._rois = [{'name': 'ROI_1'}]
        page._roi_list.addItem('ROI_1')
        page._roi_list.setCurrentRow(0)
        called = []
        monkeypatch.setattr(sp.QInputDialog, 'getText', lambda *args, **kwargs: called.append(True) or ('new', True))
        page._set_save_enabled(False)
        page._roi_list.itemDoubleClicked.emit(page._roi_list.item(0))
        assert called == []
        assert page.overview._rois[0]['name'] == 'ROI_1'
    finally:
        page.close()


def test_failed_worker_handoff_does_not_announce_saved(app, monkeypatch, tmp_path):
    page = sp.Step0Page()
    try:
        messages = []
        page._wsi_dialog = None
        monkeypatch.setattr(page, '_apply_corrected_store', lambda *args, **kwargs: None)
        monkeypatch.setattr(page, '_emit_complete', lambda *args: False)
        monkeypatch.setattr(sp.QMessageBox, 'information', lambda *args: messages.append(args))
        page._on_wsi_finished({}, str(tmp_path / 'corrected.zarr'), {'CD3': 'tophat'})
        assert messages == []
    finally:
        page.close()


def test_ambiguous_patch_is_refused_with_visible_notice(app):
    panel = _panel('patch')
    try:
        panel.full_wsi_mode = False
        panel._rois = [{'name': 'ROI_1', 'color': '#fff', 'bbox_fullres': [0, 10 * panel.ds, 0, 10 * panel.ds],
                        'polygon_display': [(0, 0), (10, 0), (10, 10), (0, 10)], 'patch_indices': []}]
        panel._add_patch(4000, 4200, 4000, 4200, 400, 420, 400, 420, None)
        assert not panel._patches
        assert panel.hint.isVisible()
        assert 'inside exactly one ROI' in panel.hint.text()
        panel._add_patch(2 * panel.ds, 8 * panel.ds, 2 * panel.ds, 8 * panel.ds, 2, 8, 2, 8, None)
        assert len(panel._patches) == 1
        assert 'inside exactly one ROI' not in panel.hint.text()
    finally:
        panel.close()


def test_notice_clears_after_successful_roi_and_patch(app):
    panel = _panel('roi')
    try:
        panel._cur_pts = [(10, 10), (100, 10)]
        panel._finish_roi()
        assert 'at least 3' in panel.hint.text()
        assert panel._cur_pts == []
        panel._cur_pts = [(10, 10), (100, 10), (100, 100)]
        panel._finish_roi()
        assert 'at least 3' not in panel.hint.text()
        panel._set_mode('patch')
        panel._show_notice('old rejection')
        panel.full_wsi_mode = True
        panel._add_patch(100, 200, 100, 200, 10, 20, 10, 20, None)
        assert 'old rejection' not in panel.hint.text()
    finally:
        panel.close()


def test_no_usage_instructions_after_first_load(app):
    """Usage instructions were removed (user ruling 2026-12-19)."""
    from test_tissue_navigator_popup import _shown_popup, _load_overview
    popup = _shown_popup(app)
    try:
        panel = popup.overview
        assert panel._mode == 'patch'
        _load_overview(app, panel)
        assert not panel.hint.isVisible()
        assert panel.hint.text() == ''
        panel._set_mode('roi')
        assert not panel.hint.isVisible() and 'Enter' not in panel.hint.text()
    finally:
        popup.close()


def test_locked_roi_rename_menu_and_double_click_give_feedback(app, monkeypatch):
    page = sp.Step0Page()
    try:
        page._roi_list.addItem('ROI_1')
        page._roi_list.resize(200, 100)
        page._roi_list.show()
        app.processEvents()
        page._set_save_enabled(False)
        enabled = []
        monkeypatch.setattr(QtWidgets.QMenu, 'exec_', lambda menu, pos: enabled.append(menu.actions()[0].isEnabled()))
        page._roi_list.customContextMenuRequested.emit(page._roi_list.visualItemRect(page._roi_list.item(0)).center())
        assert enabled == [False]
        page._roi_list.itemDoubleClicked.emit(page._roi_list.item(0))
        assert 'save' in page._drawing_overview().hint.text().lower()
    finally:
        page.close()


def test_save_unlock_and_patch_removal_restore_hint(app):
    page = sp.Step0Page()
    try:
        panel = page._drawing_overview()
        panel._set_mode('patch')
        panel.full_wsi_mode = True
        page._roi_list.addItem('ROI_1')
        panel._add_patch(100, 200, 100, 200, 10, 20, 10, 20, None)
        page._set_save_enabled(False)
        page._roi_list.itemDoubleClicked.emit(page._roi_list.item(0))
        assert 'ROI rename is unavailable' in panel.hint.text()
        page._set_save_enabled(True)
        assert panel.hint.text() == '' and panel.hint.isHidden()

        panel._show_notice('old rejection')
        panel._remove_last_patch()
        assert not panel._patches
        assert panel.hint.text() == '' and panel.hint.isHidden()

        panel._add_patch(100, 200, 100, 200, 10, 20, 10, 20, None)
        panel._show_notice('old rejection')
        panel.clear_patches()
        assert not panel._patches
        assert panel.hint.text() == '' and panel.hint.isHidden()
    finally:
        page.close()


def test_original_status_band_is_viewport_and_accepts_drag_and_click(app):
    from block01.qt import QtTest
    from test_step0_tissue_preview_dataset_identity import _Loader
    page = sp.Step0Page()
    page.ome_path = '/fake/synthetic.ome.tif'
    page.loader = _Loader(8, (16000, 14000))
    page._roi_model.loader = page.loader
    popup = page.show_tissue_navigator()
    try:
        popup.resize(1100, 980)
        for _ in range(20):
            app.processEvents()
        page._btn_mode_roi.click()
        for _ in range(8):
            app.processEvents()
        panel = popup.overview
        view = panel.gview.viewport()
        # Baseline at this window size: old status row y=541..552.
        point = QtCore.QPoint(550, 546)
        assert popup.childAt(point) is view
        local = view.mapFrom(popup, point)
        before = panel.vb.viewRange()
        for kind, pos, button, buttons in (
                (QtCore.QEvent.MouseButtonPress, local, Qt.MiddleButton, Qt.MiddleButton),
                (QtCore.QEvent.MouseMove, local + QtCore.QPoint(25, 0), Qt.NoButton, Qt.MiddleButton),
                (QtCore.QEvent.MouseButtonRelease, local + QtCore.QPoint(25, 0), Qt.MiddleButton, Qt.NoButton)):
            app.sendEvent(view, QtGui.QMouseEvent(kind, QtCore.QPointF(pos), button, buttons, Qt.NoModifier))
        assert panel.vb.viewRange() != before
        panel._set_mode(None)
        seen = []
        panel.navigate_requested.connect(lambda y, x: seen.append((y, x)))
        QtTest.QTest.mouseClick(view, Qt.LeftButton, Qt.NoModifier, view.mapFrom(popup, point))
        assert len(seen) == 1
        assert 0 <= seen[0][0] < panel.full_h and 0 <= seen[0][1] < panel.full_w
    finally:
        popup.close()
        page.close()
