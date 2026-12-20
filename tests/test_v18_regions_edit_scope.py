"""FX-3 row permissions on synthetic ROI workspaces."""
from block01.core.regions import document as D
from block01.qt.QtCore import Qt
from test_tma_f3_page import app, env, _page  # noqa: F401


def _fixture(app, env, monkeypatch):
    ctx, xlsx = env
    parents = [{'bbox_fullres': [0, 400, x, x + 200], 'polygon_fullres': None} for x in (0, 200, 400)]
    page = _page(app, (dict(ctx, full_wsi=False, parent=parents[0], parents=parents,
                            visible_rois=parents[:2], hidden_rois=parents[2:]), xlsx), monkeypatch, find=False)
    rec = {'slide_id': ctx['slide_id'], 'version': 1, 'core_diameter_px': 40,
           'candidates': [{'candidate_id': i, 'cy': 100, 'cx': x, 'radius': 20, 'area': 1300}
                          for i, x in enumerate((100, 300, 500), 1)]}
    page.edit(D.append_candidates, rec, parents)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    return page, parents, list(page.holder.d['cores'])


def test_fx_frozen_row_actions(app, env, monkeypatch):
    page, parents, uids = _fixture(app, env, monkeypatch)
    try:
        table = page.cores.table
        assert [r['scope_editable'] for r in table._rows] == [True, False, False]
        page.cores.row_clicked('core', uids[1], False)
        assert len(page.jumps) == 1 and not page.selection
        page.cores.row_clicked('core', uids[2], False)
        assert len(page.jumps) == 1 and not page.selection
        page.cores.run_toggled(uids[1], False)
        assert D.core_runs(page.holder.d, uids[1])
        page.cores.row_clicked('core', uids[0], False)
        assert page.selected_core() == uids[0]
        old_rows = table._rows
        def unexpected(*args, **kwargs):
            raise AssertionError('focus switch recomputed membership')
        monkeypatch.setattr(D, 'crosses_regions', unexpected)
        monkeypatch.setattr(D, 'intersecting_regions', unexpected)
        page.refresh_roi_scope(parents[1], geometry_changed=False)
        assert table._rows is old_rows
        assert [r['scope_editable'] for r in table._rows] == [False, True, False]
        page.refresh_roi_scope(None, geometry_changed=False)
        assert not table.isEnabled()
    finally:
        page.shutdown()


def test_fx_filtered_select_all_and_numbering(app, env, monkeypatch):
    page, parents, uids = _fixture(app, env, monkeypatch)
    try:
        table = page.cores.table
        D.set_core_run(page.holder.d, uids[1], False)
        page.cores.refresh()
        assert table.select_all.checkState() == Qt.Checked
        table._set_shown_runs(False)
        assert not D.core_runs(page.holder.d, uids[0])
        assert not D.core_runs(page.holder.d, uids[1])
        assert D.core_runs(page.holder.d, uids[2])
        table.find.setText('no match')
        assert not table.select_all.isEnabled()
        page.selection = [page.holder.d['cores'][u]['pieces'][0] for u in uids]
        assert page.cores.base_sequence() == [uids[0]]
        page.refresh_roi_scope(parents[1], geometry_changed=False)
        assert page.cores.base_sequence() == [uids[1]]
    finally:
        page.shutdown()


def test_fx_focus_updates_loose_rows_and_preview(app, env, monkeypatch):
    from test_tma_f3_page import _set_target
    page, parents, uids = _fixture(app, env, monkeypatch)
    try:
        page.cores.btn_map.click()
        _set_target(page, 'X1-Y01', 'X1-Y01')
        pieces = [page.edit(D.add_piece, [[x, 150], [x + 20, 150], [x + 20, 170], [x, 170]])
                  for x in (20, 220)]
        masks = [page.edit(D.add_exclusion, [[x, 200], [x + 20, 200], [x + 20, 220], [x, 220]], [])
                 for x in (20, 220)]
        page.selection = list(pieces)
        page.numbering_changed()
        assert pieces[0] in page.viewer.overlay.order_labels
        assert pieces[1] not in page.viewer.overlay.order_labels
        assert {r['id'] for r in page.cores.table._rows if r['kind'] in ('piece', 'mask')} == {pieces[0], masks[0]}
        page.refresh_roi_scope(parents[1], geometry_changed=False)
        assert {r['id'] for r in page.cores.table._rows if r['kind'] in ('piece', 'mask')} == {pieces[1], masks[1]}
        assert set(page.cores.base_sequence()) == {pieces[1]}
        assert pieces[1] in page.viewer.overlay.order_labels
        assert pieces[0] not in page.viewer.overlay.order_labels
        assert {r['id'] for r in page.cores.table._rows if r['kind'] == 'core'} == set(uids)
    finally:
        page.shutdown()


def test_fx_disjoint_core_skips_scope_probe(app, env, monkeypatch):
    page, parents, uids = _fixture(app, env, monkeypatch)
    try:
        original = page.cores.in_scope
        seen = []
        def count(obj, probe=None):
            seen.append(obj)
            return original(obj, probe)
        monkeypatch.setattr(page.cores, 'in_scope', count)
        page.refresh_roi_scope(parents[1], geometry_changed=False)
        assert not set(uids) & set(seen)
        assert [r['scope_editable'] for r in page.cores.table._rows] == [False, True, False]
    finally:
        page.shutdown()


def test_fx_disjoint_loose_items_skip_scope_probe(app, env, monkeypatch):
    page, parents, _ = _fixture(app, env, monkeypatch)
    try:
        poly = [[450, 150], [470, 150], [470, 170], [450, 170]]
        page.edit(D.add_piece, poly)
        page.edit(D.add_exclusion, poly, [])
        calls = []
        original = page.cores._scope_probe
        def count(*args, **kwargs):
            calls.append(1)
            return original(*args, **kwargs)
        monkeypatch.setattr(page.cores, '_scope_probe', count)
        page.refresh_roi_scope(parents[1], geometry_changed=False)
        assert not calls
        assert not [r for r in page.cores.table._rows if r['kind'] in ('piece', 'mask')]
    finally:
        page.shutdown()
