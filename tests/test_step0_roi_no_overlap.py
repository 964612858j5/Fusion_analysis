import json

import pytest

from block01.core.regions.geometry import polygons_overlap_area
from block01.ui.step0 import overview_panel as ovp
from block01.qt import QtCore, QtTest
from block01.qt.QtCore import Qt
from test_overview_patch_editing import app, _panel, _viewport_pos


def box(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


@pytest.mark.parametrize('other, expected', [
    (box(11, 0, 20, 10), False), (box(10, 0, 20, 10), False),
    (box(10, 10, 20, 20), False), (box(9, 2, 20, 8), True),
    (box(2, 2, 8, 8), True), (box(-1, -1, 11, 11), True),
    (box(0, 0, 10, 10), True), (box(10 - 1e-10, 1, 11, 9), True),
    (box(10 + 1e-10, 1, 11, 9), False),
])
def test_area_and_float_boundaries(other, expected):
    a = box(0, 0, 10, 10)
    assert polygons_overlap_area(a, other) == expected
    assert polygons_overlap_area(other, a) == expected


def test_concave_crossing_and_shared_edge():
    a = [(0, 0), (6, 0), (6, 2), (2, 2), (2, 6), (0, 6)]
    assert polygons_overlap_area(a, box(1, 1, 5, 5))
    assert not polygons_overlap_area(a, box(2, 2, 5, 5))


def draw(panel, points):
    for x, y in points:
        QtTest.QTest.mouseClick(panel.gview.viewport(), Qt.LeftButton,
                                pos=_viewport_pos(panel, y, x))
    QtTest.QTest.keyClick(panel.gview.viewport(), Qt.Key_Return)
    QtTest.QTest.qWait(20)


def test_draw_refusal_and_hint_recovery(app):
    panel = _panel('roi')
    draw(panel, box(40, 40, 140, 140))
    assert len(panel.get_rois()) == 1
    draw(panel, box(100, 100, 200, 200)[1:] + [(100, 100)])
    assert len(panel.get_rois()) == 1
    assert 'cannot overlap' in panel.hint.text()
    # Undo the rejected polygon and draw an independent ROI.
    while panel._cur_pts:
        QtTest.QTest.keyClick(panel.gview.viewport(), Qt.Key_Z)
    draw(panel, box(250, 250, 350, 350))
    assert len(panel.get_rois()) == 2
    assert 'cannot overlap' not in panel.hint.text()
    panel.close()


def test_import_refuses_before_changing_existing_rois(app, tmp_path, monkeypatch):
    panel = _panel('roi')
    draw(panel, box(40, 40, 140, 140))
    before = panel.get_rois()
    path = tmp_path / 'rois.json'
    path.write_text(json.dumps([{'polygon_fullres': box(0, 0, 10, 10)},
                                {'polygon_fullres': box(5, 5, 15, 15)}]))
    messages = []
    monkeypatch.setattr(ovp.QFileDialog, 'getOpenFileName', lambda *args: (str(path), ''))
    monkeypatch.setattr(ovp.QMessageBox, 'warning', lambda *args: messages.append(args[-1]))
    panel.load_rois()
    assert panel.get_rois() == before
    assert 'cannot overlap' in messages[0]
    panel.close()


def test_workspace_overlap_is_refused_before_restore_cleanup(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from block01.ui.step0 import step0_page as sp

    rois = [{'polygon_fullres': box(0, 0, 10, 10)},
            {'polygon_fullres': box(5, 5, 15, 15)}]
    ws = SimpleNamespace(step0_dir=str(tmp_path), region_type='roi',
                         workspace_dir=str(tmp_path))
    monkeypatch.setattr(sp.step0_handoff, 'published_handoff',
                        lambda path: ('', '', '', {}, {}))
    monkeypatch.setattr(sp.step0_handoff, 'manifest_geometry_paths',
                        lambda manifest, directory: ('rois', 'patches'))
    monkeypatch.setattr(sp.workspace_session, '_load',
                        lambda path: rois if path == 'rois' else [])
    with pytest.raises(ValueError, match='ROIs cannot overlap'):
        sp.Step0Page._restore_workspace(object(), ws)


def test_self_intersection_and_diagonal_contacts():
    butterfly = [(100, 100), (300, 300), (300, 100), (100, 300)]
    assert polygons_overlap_area(butterfly, box(50, 50, 350, 350))
    a = [(100, 100), (270, 260), (110, 270)]
    b = [(270, 100), (270, 260), (100, 100)]
    for first in (a, a[::-1]):
        for second in (b, b[::-1]):
            assert not polygons_overlap_area(first, second)
    assert not polygons_overlap_area([(0, 0), (1, 0), (3, 0), (3, 4)],
                                     [(0, 0), (3, 4), (0, 4)])
    assert not polygons_overlap_area([(0, 0), (12, 12), (12, 0)],
                                     [(3, 3), (9, 9), (3, 9)])


def test_random_shared_diagonals_and_real_overlaps():
    import random
    rng = random.Random(1837)
    for _ in range(200):
        x, y = rng.randint(1000, 30000), rng.randint(1000, 30000)
        dx, dy = rng.randint(1, 9000), rng.randint(1, 9000)
        a = [(x, y), (x + dx, y + dy), (x + dx, y)]
        adjacent = [(x, y), (x + dx, y + dy), (x, y + dy)]
        assert not polygons_overlap_area(a, adjacent)
        assert polygons_overlap_area(a, [(x, y), (x + dx, y + dy),
                                         (x + dx, y - 1)])


def test_500_vertex_performance():
    import math
    import time
    a = [(1000 * math.cos(i * math.tau / 500),
          1000 * math.sin(i * math.tau / 500)) for i in range(500)]
    b = [(x + 1000, y) for x, y in a]
    started = time.perf_counter()
    assert polygons_overlap_area(a, b)
    elapsed = time.perf_counter() - started
    assert elapsed < 0.5, f'500 vertices: {elapsed:.3f}s'


def test_import_shared_diagonal_is_allowed(app, tmp_path, monkeypatch):
    panel = _panel('roi')
    rois = [{'polygon_fullres': [(0, 0), (3, 0), (3, 4)]},
            {'polygon_fullres': [(0, 0), (3, 4), (0, 4)]}]
    for index, roi in enumerate(rois):
        roi['name'] = f'ROI_{index + 1}'
        roi['polygon_display'] = roi['polygon_fullres']
    path = tmp_path / 'adjacent.json'
    path.write_text(json.dumps(rois))
    messages = []
    monkeypatch.setattr(ovp.QFileDialog, 'getOpenFileName', lambda *args: (str(path), ''))
    monkeypatch.setattr(ovp.QMessageBox, 'information', lambda *args: messages.append(args[-1]))
    panel.load_rois()
    assert len(panel.get_rois()) == 2
    assert '2 ROIs loaded' in messages[0]
    panel.close()


def test_workspace_shared_diagonal_passes_validation(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from block01.ui.step0 import step0_page as sp
    rois = [{'polygon_fullres': [(0, 0), (3, 0), (3, 4)]},
            {'polygon_fullres': [(0, 0), (3, 4), (0, 4)]}]
    ws = SimpleNamespace(step0_dir=str(tmp_path), region_type='roi', workspace_dir=str(tmp_path))
    monkeypatch.setattr(sp.step0_handoff, 'published_handoff', lambda path: ('', '', '', {}, {}))
    monkeypatch.setattr(sp.step0_handoff, 'manifest_geometry_paths', lambda *args: ('rois', 'patches'))
    monkeypatch.setattr(sp.workspace_session, '_load', lambda path: rois if path == 'rois' else [])
    monkeypatch.setattr(sp.run_store, 'cleanup_incomplete', lambda path: [])
    monkeypatch.setattr(sp.run_store, 'list_runs', lambda *args: [])
    monkeypatch.setattr(sp.run_store, 'validate_session', lambda path: [])
    monkeypatch.setattr(sp.workspace_session, 'open_context', lambda ws: object())
    monkeypatch.setattr(sp, 'read_corrected_zarr_state', lambda path: ({}, {}))
    model = SimpleNamespace(rois=[], patches=[])
    def adopt(*, rois, patches, full_wsi_mode):
        model.rois, model.patches = rois, patches
    model.adopt = adopt
    noop = lambda *args: None
    page = SimpleNamespace(_roi_model=model, _registered_roi_overviews=lambda: [],
                           _feed_popup_from_model=noop, _on_patches_changed=noop,
                           adopt_published_geometry_revision=noop, overview=None,
                           _is_full_wsi_mode=lambda: False, rois=rois,
                           _roi_context_signature=lambda records: (),
                           _rm_step0_draft=lambda ws: None,
                           _apply_correction_config_to_ui=noop,
                           _channel_order=[], nucleus_channel=None,
                           _restore_workspace_windows=noop, _rm_after_restore=noop)
    sp.Step0Page._restore_workspace(page, ws)
    assert model.rois == rois


def test_open_workspace_overlap_warning_visible(app, monkeypatch):
    from types import SimpleNamespace
    from block01.ui.step0 import step0_page as sp
    from block01.qt import QtWidgets
    widget = QtWidgets.QWidget()
    widget.output_dir = '/synthetic'
    widget.ome_path = '/synthetic/slide'
    widget._rm_old_project_refused = lambda: False
    widget._rm_purge_trash = lambda: None
    widget._workspace_rows = lambda found: found
    ws = SimpleNamespace(workspace_id='synthetic')
    widget._choose_workspace = lambda rows: ws
    def refuse(workspace):
        raise ValueError('ROIs cannot overlap. This workspace was not opened.')
    widget._restore_workspace = refuse
    monkeypatch.setattr(sp.workspace_session, 'find_workspaces', lambda *args: ('id', [ws]))
    observed = []
    def inspect_dialog():
        dialog = app.activeModalWidget()
        observed.append((dialog is not None and dialog.isVisible(), dialog.text()))
        dialog.accept()
    QtCore.QTimer.singleShot(0, inspect_dialog)
    assert sp.Step0Page._open_existing_workspace(widget) is None
    assert observed and observed[0][0] and 'cannot overlap' in observed[0][1]
    widget.close()
