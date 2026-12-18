"""V2 ROI controls on a synthetic slide and workspace."""
import pytest
import numpy as np
import tifffile
from block01.qt import QtWidgets
from block01.ui.roi_strip import RoiStrip
from test_step1_preseg_run_ui import _window


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _rois():
    return [dict(name=name, bbox_fullres=[0, 10, x, x + 10],
                 polygon_fullres=[[x, 0], [x + 10, 0], [x + 10, 10], [x, 10]],
                 polygon_display=[[x, 0], [x + 10, 0], [x + 10, 10], [x, 10]],
                 color="#61afef") for name, x in zip("ABC", (0, 20, 40))]


def test_step0_blocks_follow_click_rules_and_outline(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        strip = page._roi_strip
        assert page._view_box.layout().itemAt(1).widget() is strip
        assert len(strip.buttons) == len(strip.delete_buttons) == 3
        assert all(not button.isCheckable() for button in strip.buttons)
        ids = [w._roi_id(r) for r in rois]
        assert w._step0_active_roi_id == ids[0]
        strip.buttons[1].click()
        assert w._step0_active_roi_id == ids[1]
        strip.buttons[1].click()
        assert w._step0_active_roi_id == ids[2] and ids[1] in w._disabled_region_ids
        strip.buttons[1].click()
        assert w._step0_active_roi_id == ids[1] and ids[1] not in w._disabled_region_ids
        outline = page.overview._v2_roi_outline
        assert outline.selected == {"current_roi"}
        assert outline.items[0]["polygon"] == [[x / page.overview.ds, y / page.overview.ds]
                                                  for x, y in rois[1]["polygon_fullres"]]
        # User ruling 2026-12-18: the viewers draw no ROI outline.
        w._refresh_roi_outlines()
        assert getattr(page, "_v2_roi_outline", None) is None
        assert getattr(w, "_v2_roi_outline", None) is None
    finally:
        w.close()


def test_single_block_can_close_and_reopen(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        page._roi_model.adopt(rois=_rois()[:1], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert not page._roi_strip.isHidden()
        page._roi_strip.buttons[0].click()
        assert w._step0_active_roi_id is None
        page._roi_strip.buttons[0].click()
        assert w._step0_active_roi_id == w._roi_id(_rois()[0])
    finally:
        w.close()


def test_full_wsi_hides_strip(app):
    strip = RoiStrip(deletable=True)
    strip.rebuild([], [], -1)
    assert strip.isHidden()


def test_delete_confirmation_and_busy_guard(app, tmp_path, monkeypatch):
    from block01.ui.theme import dialogs
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        calls = []
        monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: calls.append(a) or False)
        page._roi_strip.delete_buttons[1].click()
        assert len(page.overview._rois) == 3 and len(calls) == 1
        page.deletion_blocker = lambda: "busy"
        page._roi_strip.delete_buttons[1].click()
        assert len(page.overview._rois) == 3 and len(calls) == 1
    finally:
        w.close()


def test_delete_current_moves_to_next_open(app, tmp_path, monkeypatch):
    from block01.ui.theme import dialogs
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        ids = [w._roi_id(r) for r in rois]
        page._roi_strip.buttons[1].click()
        monkeypatch.setattr(dialogs, "confirm_danger", lambda *a, **k: True)
        page._roi_strip.delete_buttons[1].click()
        assert [r['name'] for r in page.overview._rois] == ['A', 'C']
        assert w._step0_active_roi_id == ids[2]
    finally:
        w.close()


def test_step1_blocks_share_selection_and_do_not_commit_parameters(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={"axes": "CYX"})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w._rois = rois
        w._active_roi = rois[0]
        w._refresh_roi_strip()
        snapshot = dict(w._test_snapshot["value"])
        w._roi_strip.buttons[1].click()
        assert w._active_roi is rois[1]
        assert w._step0_active_roi_id == w._roi_id(rois[1])
        assert w._test_snapshot["value"] == snapshot
        w._roi_strip.buttons[1].click()
        assert w._active_roi is rois[2]
        assert w._roi_id(rois[1]) in w._disabled_region_ids
    finally:
        w.close()


def test_long_names_fit_and_scroll(app):
    strip = RoiStrip(deletable=True)
    strip.resize(180, 40)
    strip.rebuild([{'name': 'A very long ROI name number ' + str(i)} for i in range(5)], [True] * 5, 0)
    strip.show()
    app.processEvents()
    assert strip.buttons[0].width() >= strip.buttons[0].fontMetrics().horizontalAdvance(strip.buttons[0].text()) + 14
    assert strip.horizontalScrollBar().maximum() > 0
    strip.close()


def test_new_unsaved_roi_remains_current(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w._rois = rois[:2]
        w._active_roi = w._rois[0]
        page._roi_strip.buttons[2].click()
        assert w._step0_active_roi_id == w._roi_id(rois[2])
    finally:
        w.close()


def test_deleted_closed_roi_can_be_redrawn_open(app, tmp_path, monkeypatch):
    from block01.ui.theme import dialogs
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        page.overview.set_rois_and_patches(rois, [], full_wsi_mode=False)
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        rid = w._roi_id(rois[1])
        page._roi_strip.buttons[1].click()
        page._roi_strip.buttons[1].click()
        assert rid in w._disabled_region_ids
        monkeypatch.setattr(dialogs, 'confirm_danger', lambda *a, **k: True)
        page._roi_strip.delete_buttons[1].click()
        assert rid not in w._disabled_region_ids
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert rid not in w._disabled_region_ids
    finally:
        w.close()


def test_degenerate_draw_is_refused_and_next_draw_works(app):
    from test_overview_patch_editing import _panel
    from test_step0_roi_no_overlap import draw, box
    from block01.qt import QtTest
    from block01.qt.QtCore import Qt
    panel = _panel('roi')
    try:
        draw(panel, [(100, 50), (100, 100), (100, 150)])
        assert not panel.get_rois()
        assert 'ROI' in panel.hint.text()
        while panel._cur_pts:
            QtTest.QTest.keyClick(panel.gview.viewport(), Qt.Key_Z)
        draw(panel, box(250, 250, 350, 350))
        assert len(panel.get_rois()) == 1
    finally:
        panel.close()


def test_full_wsi_handoff_keeps_full_slide_active(app, tmp_path, monkeypatch):
    from test_step1_preseg_run_ui import _quiet
    w = _window(app, tmp_path, monkeypatch, n_patches=1)
    _quiet(monkeypatch)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        page._write_step0_handoff(
            {"method_params": {"tophat_radius": 25, "cucim_sigma": 30}, "channel_decisions": {}},
            str(tmp_path / 'full' / 'step0' / 'corrected_channels.zarr'))
        w._sync_step0_roi_blocks()
        assert w._roi_slide_id and w._step0_active_roi_id is None
        page.loader.set_correction_config = lambda config: None
        page.loader.set_corrected_zarr_store = lambda path, decisions: None
        payload = dict(w.step0_output, roi_dir=str(tmp_path / 'full'), loader=page.loader)
        w._on_step0_complete(payload)
        assert w.step0_done
        assert w._active_roi is not None
        assert (w._active_roi.get('type') or w._active_roi.get('analysis_region_type')) == 'full_wsi'
        assert page._roi_strip.isHidden() and w._roi_strip.isHidden()
    finally:
        w.close()


def test_dataset_commit_clears_stale_blocks_and_outlines(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert len(page._roi_strip.buttons) == 3
        assert page.overview._v2_roi_outline.items
        new_slide = tmp_path / 'another.ome.tif'
        tifffile.imwrite(new_slide, np.ones((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        page.ome_path = str(new_slide)
        page._roi_model.adopt(rois=[], patches=[], full_wsi_mode=False)
        w._on_step0_dataset_committed({'gen': w._dataset_gen_seen + 1, 'ome_path': str(new_slide)})
        assert page._roi_strip.isHidden()
        assert not page.overview._v2_roi_outline.items
        assert w._step0_active_roi_id is None
    finally:
        w.close()


def test_first_save_transfers_switches_and_current_roi(app, tmp_path, monkeypatch):
    import json
    from test_v16_project_identity import _write_slide
    from test_v16_a6_workspace import _L
    from test_step1_preseg_run_ui import _quiet
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    _quiet(monkeypatch)
    try:
        page = w._step0
        slide = _write_slide(tmp_path / 'real.ome.tif', shape=(1001, 999), seed=0)
        page.loader = _L(slide)
        page.ome_path = slide
        page.output_dir = str(tmp_path / 'project')
        page.nucleus_channel = 'DAPI'
        page._channel_order = ['DAPI', 'CD3', 'CD8']
        page._analysis_region_mode = 'roi'
        page._roi_context = None
        page._roi_context_sig = None
        page.overview.loader = page.loader
        page.overview.full_h, page.overview.full_w = page.loader.shape
        rois = _rois()
        from block01.ui.step0.roi_context_model import Patch
        patches = [Patch((1, 8, 41, 48), 1, 'C patch')]
        page.overview.set_rois_and_patches(rois, patches, False)
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        w._roi_slide_id = ''
        w._sync_step0_roi_blocks()
        bid = w._roi_id(rois[1])
        page._roi_strip.buttons[1].click()
        page._roi_strip.buttons[1].click()
        assert w._step0_active_roi_id == w._roi_id(rois[2])
        monkeypatch.setattr(page, '_persist_step0_remap_config', lambda: True)
        handoffs, displayed = [], []
        page.step0_complete.connect(handoffs.append)
        original_rois_changed = w._on_rois_changed
        def observe_rois_changed(items):
            displayed.append((w._active_roi or {}).get('name'))
            original_rois_changed(items)
        monkeypatch.setattr(w, '_on_rois_changed', observe_rois_changed)
        page._save_and_continue()
        assert w.step0_done
        assert w._active_roi['name'] == 'C'
        assert displayed and set(displayed) == {'C'}
        assert [p.name for p in w._all_patches] == ['C patch']
        with open(page._roi_context['roi_dir'] + '/session.json') as f:
            assert json.load(f)['roi_view']['disabled_region_ids'] == [bid]
        first_handoff = dict(handoffs[-1])
        w._on_step0_complete(dict(first_handoff, opened_workspace=True))
        assert w._active_roi['name'] == 'A'
        assert bid in w._disabled_region_ids
        # Start an empty workspace on the same slide, then save different switches.
        page._roi_context = None
        page._roi_context_sig = None
        page._roi_model.adopt(rois=[], patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert page._roi_strip.isHidden() and not w._disabled_region_ids
        page.overview.set_rois_and_patches(rois, patches, False)
        page._roi_model.adopt(rois=rois, patches=patches, full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        cid = w._roi_id(rois[2])
        page._roi_strip.buttons[2].click()
        page._roi_strip.buttons[2].click()
        page._save_and_continue()
        second_handoff = dict(handoffs[-1])
        assert first_handoff['roi_dir'] != second_handoff['roi_dir']
        with open(second_handoff['roi_dir'] + '/session.json') as f:
            assert json.load(f)['roi_view']['disabled_region_ids'] == [cid]
        w._on_step0_complete(dict(first_handoff, opened_workspace=True))
        assert w._disabled_region_ids == {bid}
        w._on_step0_complete(dict(second_handoff, opened_workspace=True))
        assert w._disabled_region_ids == {cid}
    finally:
        w.close()


def test_busy_locks_both_rows_and_preserves_selection(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w._rois, w._active_roi = rois, rois[0]
        w._refresh_roi_strip()
        monkeypatch.setattr(w, '_busy_reason', lambda: 'running')
        w._refresh_roi_lock()
        assert not page._roi_strip.isEnabled() and not w._roi_strip.isEnabled()
        page._roi_strip.buttons[1].click()
        w._roi_strip.buttons[1].click()
        assert w._active_roi is rois[0]
        assert w._step0_active_roi_id == w._roi_id(rois[0])
    finally:
        w.close()


def test_all_closed_clears_navigator_outline_and_reopens(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()[:1]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        assert page.overview._v2_roi_outline.items
        page._roi_strip.buttons[0].click()
        assert w._step0_active_roi_id is None
        assert not page.overview._v2_roi_outline.items
        page._roi_strip.buttons[0].click()
        assert page.overview._v2_roi_outline.items
    finally:
        w.close()


def test_switching_rois_preserves_edited_fusion_draft(app, tmp_path, monkeypatch):
    import copy
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        rois = _rois()
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._sync_step0_roi_blocks()
        w._rois, w._active_roi = rois, rois[0]
        w._bind_fusion_dataset(page.ome_path, reason='synthetic slide')
        w.config.set_channels(['DAPI', 'CD3'])
        w.config.load_panel({'markers': {'CD3': 0.0}}, 'DAPI')
        w.config.set_nucleus('DAPI', 1.0)
        w._set_step_active(1)
        model = w._display.fusion
        before_edit = copy.deepcopy(model.draft_snapshot())
        w.config._rows['CD3'].spin.setValue(0.37)
        assert model.draft_snapshot() != before_edit
        draft, revision = copy.deepcopy(model.draft_snapshot()), model.draft_revision()
        committed = copy.deepcopy(w._test_snapshot['value'])
        w._refresh_roi_strip()
        w._roi_strip.buttons[1].click()
        w._roi_strip.buttons[2].click()
        assert model.draft_snapshot() == draft
        assert model.draft_revision() == revision
        assert w._test_snapshot['value'] == committed
    finally:
        w.close()
