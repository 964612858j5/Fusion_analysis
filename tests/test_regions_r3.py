"""Regions R3 (docs/region_qc_module_plan.md §3, §4, §5 R3): the Polygon and
Vertex tools and blur / fold exclusion annotation on the Regions page --
drawn on the viewer while the Exclusions tab is open, edited with Select /
Vertex, reasons / channels / note in the tab (one undo step each), deleted
with Delete; editable in an ROI workspace (where the cores are read-only);
kept when the cores are replaced; locked with the link to the core they lie
in. Offscreen, with the page tests' synthetic project and stand-in viewer.
"""

import json

import pytest

from test_tma_f3_page import _centre, _drag, _line, _merge, _page, _set_target, app, env  # noqa: F401

from block01.core.regions import geometry as G  # noqa: E402
from block01.core.regions import lock as K  # noqa: E402
from block01.qt import flag_value  # noqa: E402


def _open_exclusions(page):
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    assert page.exclusions_tab_open()


def _square(page, y0, x0, s):
    page._set_tool("polygon")
    for y, x in ((y0, x0), (y0, x0 + s), (y0 + s, x0 + s), (y0 + s, x0)):
        page.ctl.click(y, x)


def _drawn_mask_as_piece(page):
    """Set up an independent core for tests of existing piece operations."""
    from block01.core.regions import document as D
    [pid] = page.edit(D.exclusions_to_cores, [page.selected], restore_source=False)
    page.select(pid)
    return pid


@pytest.mark.parametrize("workspace", ["no_map", "map", "roi"])
@pytest.mark.parametrize("tab", ["cores", "exclusions"])
def test_a2_draw_default_by_workspace_and_tab(app, env, monkeypatch, workspace, tab):
    page = _page(app, env, monkeypatch, find=workspace == "map")
    if workspace == "roi":
        page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    page.frame.left_tabs.setCurrentWidget(getattr(page, tab))
    _square(page, 40, 40, 30)
    page._key("enter")
    d = page.holder.d
    if workspace == "no_map":
        assert page.selected in d["pieces"] and d["pieces"][page.selected]["owner"]
    else:
        assert d["exclusions"][page.selected]["reasons"] == []
    page.shutdown()


def test_a2_unclassified_selection_survives_tabs_and_roi_core_is_read_only(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    assert page.selected == uid and page.ctl.editable_shape(uid)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    assert page.selected == uid and page.ctl.editable_shape(uid)
    pid = next(iter(page.holder.d["pieces"]))
    page.select(pid)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page.select(pid)
    page.refresh()
    assert page.selected == pid and not page.ctl.editable_shape(pid)
    page.shutdown()


def test_a2_mixed_classification_is_one_undo(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    pid = next(iter(page.holder.d["pieces"]))
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page.select_many([uid, pid])
    page.exclusions.cb["fold"].setChecked(True)
    assert page.holder.d["exclusions"][uid]["reasons"] == ["fold"]
    assert pid not in page.holder.d["pieces"]
    page.undo()
    assert page.holder.d["exclusions"][uid]["reasons"] == []
    assert pid in page.holder.d["pieces"]
    page.shutdown()


def test_a2_line_selects_crossed_outline_without_map(app, env, monkeypatch):
    page = _page(app, env, monkeypatch, find=False)
    page.finish_shape([[100, 100], [100, 300], [300, 300], [300, 100]])
    sid = page.selected
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page._set_tool("line")
    page.ctl.band = 2
    page.ctl.press(110, 50)
    page.ctl.drag(110, 350, finish=True)
    assert page.selection == [sid] and page.ctl.sequence == [sid]
    page.shutdown()


def test_a2_line_numbering_existing_cores(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03")
    _line(page, (1, 1), (1, 3))
    assert page.cores.numbering.btn_confirm.isEnabled(), (page.selection, page.ctl.sequence, page.cores.current_plan())
    page.shutdown()


@pytest.mark.parametrize("workspace", ["map", "roi"])
def test_a2_forward_classifies_and_saves_current_workspace(app, env, monkeypatch, workspace):
    page = _page(app, env, monkeypatch, find=workspace == "map")
    if workspace == "roi":
        page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    monkeypatch.setattr(page, "_confirm_forward", lambda *_: True)
    assert page.prepare_for_next_step()
    saved = K.load_saved(page.ctx["workspace_dir"])["document"]
    if workspace == "roi":
        assert saved["exclusions"][uid]["reasons"] == ["other"]
    else:
        assert uid not in saved["exclusions"] and len(saved["cores"]) == 6
    page.shutdown()


def test_a2_forward_save_failure_restores_pending_mask(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    monkeypatch.setattr(page, "_confirm_forward", lambda *_: True)
    monkeypatch.setattr(page, "_save", lambda: False)
    assert not page.prepare_for_next_step()
    assert page.holder.d["exclusions"][uid]["reasons"] == []
    page.shutdown()



def test_a2_forward_cancel_and_workspace_isolation(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    full = page.selected
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    page.finish_shape([[100, 100], [100, 130], [130, 130], [130, 100]])
    roi = page.selected
    messages = []
    monkeypatch.setattr(page, "_confirm_forward", lambda msg, changed, details: messages.append((msg, changed)) or False)
    before = json.dumps(page.holder.d, sort_keys=True)
    assert not page.prepare_for_next_step()
    assert json.dumps(page.holder.d, sort_keys=True) == before
    assert "2 unclassified mask(s) in this workspace" in messages[0][0]
    assert messages[0][1] and "Other unsaved changes" in messages[0][0]
    monkeypatch.setattr(page, "_confirm_forward", lambda *_: True)
    assert page.prepare_for_next_step()
    assert page.holder.d["exclusions"][roi]["reasons"] == ["other"]
    assert page.holder.d["exclusions"][full]["reasons"] == ["other"]
    page.shutdown()


def test_a2_forward_study_without_attach_stays(app, env, monkeypatch):
    from test_regions_find_cores_without_map import _without_map
    page = _without_map(app, env, monkeypatch)
    page.cores.btn_map.click()
    page.undo()
    assert page.cores.study is not None and not page.holder.d["map_sha256"]
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    from block01.qt.QtWidgets import QMessageBox
    messages = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a: messages.append(a[2])))
    assert not page.prepare_for_next_step()
    assert messages and "Attach" in messages[0]
    page.shutdown()

def test_a_polygon_drawn_in_the_exclusions_tab_is_an_exclusion_with_the_defaults(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page.exclusions.cb["fold"].setChecked(True)
    page.exclusions.cb["blur"].setChecked(False)
    n_pieces = len(page.holder.d["pieces"])
    _square(page, 100, 100, 80)
    assert page.viewer.overlay.draft and len(page.viewer.overlay.draft) == 4
    page._key("backspace")
    assert len(page.ctl.poly_pts) == 3
    page.ctl.click(180, 100)
    page._key("enter")                                                # closes it
    ex = page.holder.d["exclusions"]
    assert len(ex) == 1 and len(page.holder.d["pieces"]) == n_pieces
    e = next(iter(ex.values()))
    assert e["reasons"] == [] and e["channels"] == "all" and len(e["polygon"]) == 4
    assert page.selected in ex and page.exclusions.table.rowCount() == 1
    items = {it["id"]: it for it in page.viewer.overlay.items}
    assert not items[page.selected]["hatch"]
    page._set_tool("polygon")
    page.ctl.click(10, 10)
    page.ctl.click(10, 40)
    page.undo()                                                       # Ctrl+Z: the polygon in progress goes
    assert page.ctl.poly_pts == [] and len(ex) == 1 and page.ctl.tool == "polygon"
    page.ctl.click(10, 10)
    page._escape()                                                    # Esc: too, and the tool goes off
    assert page.ctl.poly_pts == [] and len(ex) == 1 and page.ctl.tool is None
    page.shutdown()


def test_clicking_the_first_vertex_closes_and_a_circle_works_too(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 300, 300, 60)
    page.ctl.click(301, 301)                                          # on the first vertex
    assert len(page.holder.d["exclusions"]) == 1
    page._set_tool("circle")
    assert page.ctl.press(600, 500)
    page.ctl.drag(620, 520)
    page.ctl.drag(640, 540, finish=True)
    page.ctl.released()
    assert len(page.holder.d["exclusions"]) == 2
    page.shutdown()


def test_select_vertex_reasons_channels_and_delete_each_one_undo_step(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 80)
    page._key("enter")
    page.exclusions.cb["blur"].setChecked(True)
    uid = page.selected
    poly0 = [list(q) for q in page.holder.d["exclusions"][uid]["polygon"]]
    page._set_tool("select")
    page.ctl.click(140, 140)
    assert page.ctl.press(140, 140)
    page.ctl.drag(150, 160, finish=True)                              # moved by (10, 20)
    page.ctl.released()
    page._key("enter")                                                # the transform applied
    poly1 = page.holder.d["exclusions"][uid]["polygon"]
    assert all(b[0] - a[0] == 20 and b[1] - a[1] == 10 for a, b in zip(poly0, poly1))
    page._set_tool("vertex")
    page.ctl.click(150, 160)
    vx, vy = poly1[0]
    monkeypatch.setattr(page.ctl, "vertex_at", lambda y, x: 0)
    assert page.ctl.press(vy, vx)
    page.ctl.drag(vy - 30, vx - 30, finish=True)
    page.ctl.released()
    assert page.holder.d["exclusions"][uid]["polygon"][0] == [vx - 30, vy - 30]
    page.exclusions.cb["other"].setChecked(True)                      # an edit of the selected one
    assert page.holder.d["exclusions"][uid]["reasons"] == ["blur", "other"]
    page.exclusions.set_channel_choice(["CD8"])
    assert page.holder.d["exclusions"][uid]["channels"] == ["CD8"]
    page.exclusions.cb["blur"].setChecked(False)
    page.exclusions.cb["other"].setChecked(False)                     # native mask becomes unclassified
    assert page.holder.d["exclusions"][uid]["reasons"] == []
    page.undo()                                                       # the exclusion back
    assert page.holder.d["exclusions"][uid]["reasons"] == ["other"]
    page.undo()                                                       # blur back
    assert page.holder.d["exclusions"][uid]["reasons"] == ["blur", "other"]
    page.undo()                                                       # channels back
    assert page.holder.d["exclusions"][uid]["channels"] == "all"
    page.select(uid)
    page._delete_selected()
    assert uid not in page.holder.d["exclusions"]
    page.undo()
    assert uid in page.holder.d["exclusions"]
    page.shutdown()


def test_an_roi_workspace_draws_exclusions_but_not_cores(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    assert not page.cores_editable()
    page.frame.left_tabs.setCurrentWidget(page.cores)
    n = len(page.holder.d["pieces"])
    _square(page, 100, 100, 50)
    page._key("enter")
    assert len(page.holder.d["pieces"]) == n                          # cores tab: nothing drawn
    _open_exclusions(page)
    _square(page, 100, 100, 50)
    page._key("enter")
    e = next(iter(page.holder.d["exclusions"].values()))
    assert e["created_in_workspace"] == "roi_a"
    page.shutdown()


def test_exclusions_stay_when_the_cores_are_replaced_and_save_with_their_core(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    cy, cx = _centre(1, 1)
    _square(page, cy - 20, cx - 20, 40)                               # inside core X1-Y01
    page._key("enter")
    page.exclusions.cb["blur"].setChecked(True)
    _square(page, 850, 650, 30)                                       # on glass
    page._key("enter")
    page.exclusions.cb["blur"].setChecked(True)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.cores.btn_find.click()                                       # new candidates replace the cores
    from test_tma_f3_page import _wait
    _wait(app, lambda: not page.cores._detecting)
    assert len(page.holder.d["exclusions"]) == 2
    # number everything, save
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.select_many([sid for sid in page.selection if sid in page.holder.d["pieces"]])
    page.cores.numbering.btn_confirm.click()
    _set_target(page, "X2-Y01", "X2-Y02", "Along column")
    _line(page, (2, 1), (2, 2))
    page.cores.numbering.btn_confirm.click()
    page.btn_save.click()
    rec = K.load_saved(page.ctx["workspace_dir"])
    assert rec["complete"], rec["open_issues"]
    links = sorted(bool(e["core_uid"]) for e in rec["exclusions"].values())
    assert links == [False, True]
    assert all(e["type"] == "blur" and e["region_id"].startswith("reg_") for e in rec["exclusions"].values())
    page.shutdown()


def test_a_row_click_jumps_to_the_exclusion(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 80)
    page._key("enter")
    page.selected = None
    page.exclusions._row_clicked(0, 0)
    assert page.selected in page.holder.d["exclusions"] and page.jumps
    y0, y1, x0, x1 = page.jumps[-1]
    assert y0 < 100 and y1 > 180 and x0 < 100 and x1 > 180
    page.shutdown()


# ── R3 review fixes (codex_regions_r3_1.out) ───────────────────────────

def test_delete_crosses_tab_boundary(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    pid = next(iter(page.holder.d["pieces"]))
    page.select(pid)                                                  # a core piece selected (a row click)
    page._delete_selected()
    assert pid not in page.holder.d["pieces"]
    page.undo()
    assert pid in page.holder.d["pieces"]
    page.shutdown()


def test_a_tool_switch_shows_the_selected_exclusions_handles(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page._set_tool("polygon")
    page.ctl.click(100, 100)
    page.ctl.click(100, 180)
    page.ctl.click(180, 180)
    page._key("enter")
    uid = page.selected
    page._set_tool("select")
    page.select(uid)
    assert page.viewer.overlay.handles_for is not None and page.viewer.overlay.vertices_for is None
    page._set_tool("vertex")
    assert page.viewer.overlay.handles_for is None and page.viewer.overlay.vertices_for is not None
    page.shutdown()


def test_deselecting_shows_the_defaults_again_and_drags_are_logged(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page.exclusions.cb["blur"].setChecked(True)
    page.exclusions.cb["fold"].setChecked(True)                       # defaults: blur + fold
    _square(page, 100, 100, 80)
    page._key("enter")
    uid = page.selected
    page.exclusions.cb["blur"].setChecked(False)                      # the selected one: fold only
    page._set_tool("select")
    page.ctl.click(5, 5)                                              # blank: nothing selected
    assert page.selected is None
    assert page.exclusions.lbl_target.text() == "Select a mask to classify."
    assert page.exclusions.reasons() == []
    assert page.exclusions.table.selectedItems() == []
    page.select(uid)
    n = len(page.holder.d["operations"])
    assert page.ctl.press(140, 140)
    page.ctl.drag(150, 150, finish=True)
    page.ctl.released()
    assert len(page.holder.d["operations"]) == n                      # a preview until Enter
    page._key("enter")
    op = page.holder.d["operations"][-1]
    assert len(page.holder.d["operations"]) == n + 1 and op["kind"] == "reshape" and op["workspace_id"] == "full"
    page.shutdown()


def test_revert_to_saved_drops_later_changes_and_a_reopen_keeps_unsaved_work(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    assert not page.btn_revert.isEnabled() and page.lbl_saved.text() == "Not saved yet"
    _square(page, 700, 500, 60)
    page._key("enter")
    page.btn_save.click()
    _square(page, 300, 300, 60)
    page._key("enter")
    assert len(page.holder.d["exclusions"]) == 2
    page.flush_draft()
    from block01.ui.regions.page import RegionsPage
    again = RegionsPage()                                             # a reopen: the working copy
    again.set_context(page.ctx)
    assert len(again.holder.d["exclusions"]) == 2 and "unsaved changes" in again.lbl_saved.text()
    page._revert_to_saved()
    assert len(page.holder.d["exclusions"]) == 1 and "unsaved" not in page.lbl_saved.text()
    page.shutdown()


def test_an_old_locked_version_is_the_starting_point_when_nothing_was_saved(app, env, monkeypatch):
    import os
    page = _page(app, env, monkeypatch)
    pd = page.ctx["workspace_dir"]
    _open_exclusions(page)
    _square(page, 700, 500, 60)
    page._key("enter")
    page.exclusions.cb["blur"].setChecked(True)
    rec = K.save(pd, page.holder.d, page.cores.study)
    old = dict(rec, version=3, based_on=None)                         # as an earlier build's lock
    old.pop("document")
    with open(K.version_path(pd, 3), "w") as f:
        json.dump(old, f)
    os.remove(K.saved_path(pd))
    page.flush_draft()
    K.discard_draft(pd)
    from block01.ui.regions.page import RegionsPage
    again = RegionsPage()
    again.set_context(page.ctx)
    assert len(again.holder.d["exclusions"]) == 0 and not again.holder.read_only
    assert again.lbl_saved.text() == "Not saved yet"
    page.shutdown()


# ── the tool row redesign (docs/regions_tools_redesign.md §9) ───────────

def test_marquees_select_by_centre_and_delete_removes_several_in_one_step(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    pieces = page.holder.d["pieces"]
    centres = {pid: G.centroid(p["polygon"]) for pid, p in pieces.items()}
    a, b = _centre(1, 1), _centre(1, 2)
    page._set_tool("select_rect")
    assert page.family_buttons["Select"].text() == "Select: Rectangle ▾"
    lo = (min(a[0], b[0]) - 5, min(a[1], b[1]) - 5)
    hi = (max(a[0], b[0]) + 5, max(a[1], b[1]) + 5)
    _drag(page, lo, hi)
    want = sorted(pid for pid, (cy, cx) in centres.items() if lo[0] <= cy <= hi[0] and lo[1] <= cx <= hi[1])
    assert sorted(page.selection) == want and len(want) == 2
    page._set_tool("select_ellipse")
    c = _centre(2, 1)
    with monkeypatch.context() as m:                                # Shift+click adds (B25)
        m.setattr(type(page), "shift_held", staticmethod(lambda: True))
        _drag(page, (c[0] - 20, c[1] - 20), (c[0] + 20, c[1] + 20))
    assert len(page.selection) == 3
    page._set_tool("select_polygon")
    for y, x in ((lo[0], lo[1]), (lo[0], hi[1]), (hi[0], hi[1]), (hi[0], lo[1])):
        page.ctl.click(y, x)
    page._key("enter")
    assert sorted(page.selection) == want
    n_ops = len(page.holder.d["operations"])
    page._delete_selected()
    assert not any(p in page.holder.d["pieces"] for p in want)
    assert len(page.holder.d["operations"]) == n_ops + 1
    page.undo()
    assert all(p in page.holder.d["pieces"] for p in want)
    page.shutdown()


def test_merge_keeps_the_smallest_number_after_asking_and_ids_are_never_reused(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMessageBox
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    d = page.holder.d
    by_label = {page.cores.labels_by_key()[c["position_key"]]["label"]: u
                for u, c in d["cores"].items() if c["position_key"]}
    p1, p3 = d["cores"][by_label["X1-Y01"]]["pieces"][0], d["cores"][by_label["X1-Y03"]]["pieces"][0]
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: (asked.append(a[2]), QMessageBox.No)[1]))
    page.select(p3)
    page.toggle_selection(p1)
    _merge(page)
    assert asked and "X1-Y01" in asked[0] and "X1-Y03" in asked[0]
    assert d["pieces"][p1]["owner"] != d["pieces"][p3]["owner"]               # No: nothing changed
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    _merge(page)
    d = page.holder.d
    owner = d["pieces"][p1]["owner"]
    assert d["pieces"][p3]["owner"] == owner
    assert page.cores.labels_by_key()[d["cores"][owner]["position_key"]]["label"] == "X1-Y01"
    assert not any(page.cores.labels_by_key()[c["position_key"]]["label"] == "X1-Y03"
                   for c in d["cores"].values() if c["position_key"])     # released
    top = D.piece_counter(d)
    page.select(p3)
    page._delete_selected()
    page._set_tool("circle")
    _drag(page, (800, 600), (830, 630))
    _drawn_mask_as_piece(page)
    assert page.selected != p3 and int(page.selected[1:]) > top                # a fresh number
    page.shutdown()


def test_space_held_pans_whatever_the_tool(app, env, monkeypatch):
    from block01.qt.QtCore import QEvent, QPointF, Qt
    from block01.qt.QtGui import QKeyEvent, QMouseEvent
    page = _page(app, env, monkeypatch)
    ov = page.viewer.overlay
    vp, gw = page.viewer.graphics.viewport(), page.viewer.graphics
    page._set_tool("circle")
    ov.eventFilter(gw, QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier))
    pos = QPointF(ov.to_widget(600, 400))
    press = QMouseEvent(QEvent.MouseButtonPress, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    assert ov.eventFilter(vp, press) is False                                 # pyqtgraph pans
    ov.eventFilter(vp, QMouseEvent(QEvent.MouseButtonRelease, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    ov.eventFilter(gw, QKeyEvent(QEvent.KeyRelease, Qt.Key_Space, Qt.NoModifier))
    assert ov.eventFilter(vp, press) is True                                  # Circle again
    page.shutdown()


def test_several_selected_exclusions_have_no_shared_fields(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 50)
    page._key("enter")
    _square(page, 300, 300, 50)
    page._key("enter")
    page.select_many(list(page.holder.d["exclusions"]))
    assert "2 classifiable" in page.exclusions.lbl_target.text()
    assert page.exclusions.cb["blur"].isEnabled() and page.btn_merge.isEnabled()
    page._delete_selected()
    assert page.holder.d["exclusions"] == {}
    page.shutdown()


# ── tool row review fixes (codex_regions_tools_1.out) ───────────────────

def test_an_old_document_without_a_counter_never_reuses_a_deleted_id(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    d = page.holder.d
    d.pop("piece_counter", None)                                      # as an old draft
    top = max(int(k[1:]) for k in d["pieces"])
    page.select(f"p{top}")
    page._delete_selected()
    assert D.piece_counter(page.holder.d) == top
    page._set_tool("circle")
    _drag(page, (800, 600), (830, 630))
    _drawn_mask_as_piece(page)
    assert int(page.selected[1:]) == top + 1
    page.shutdown()


def test_last_piece_deletion_keeps_qc_clears_run_and_the_counter_survives_lock(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    d = page.holder.d
    uid, c = next((u, c) for u, c in d["cores"].items() if c["position_key"])
    key = c["position_key"]
    page.edit(D.set_qc, key, "accepted")
    page.edit(D.set_run, key, True)
    page.select_many(list(page.holder.d["cores"][uid]["pieces"]))
    page._delete_selected()
    pos = page.holder.d["positions"][key]
    assert uid not in page.holder.d["cores"] and pos["qc"] == "accepted" and not pos["run"]
    page.undo()                                                       # one step brings it all back
    assert uid in page.holder.d["cores"] and page.holder.d["positions"][key]["run"]
    counter = D.piece_counter(page.holder.d)
    page._set_tool("circle")
    _drag(page, (800, 600), (830, 630))
    _drawn_mask_as_piece(page)
    page.select(page.selected)
    page._delete_selected()                                           # the counter now runs past the pieces
    assert D.piece_counter(page.holder.d) == counter + 1
    page.holder.d["map_sha256"] = None                                # an exclusions-only lock is enough here
    page.cores.study = None
    page.btn_save.click()
    assert K.load_saved(page.ctx["workspace_dir"])["piece_counter"] == counter + 1
    page._revert_to_saved()                                           # reopened from the Save
    assert D.piece_counter(page.holder.d) == counter + 1
    page.shutdown()


def test_a_numbered_merge_leaves_unselected_pieces_and_undoes_in_one_step(app, env, monkeypatch):
    import json as _json
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    d = page.holder.d
    labels = page.cores.labels_by_key()
    core = {labels[c["position_key"]]["label"]: u for u, c in d["cores"].items() if c["position_key"]}
    a, b = core["X1-Y01"], core["X1-Y02"]
    page._set_tool("circle")
    cy, cx = _centre(1, 2)
    _drag(page, (cy - 5, cx + 90), (cy + 5, cx + 100))                       # an extra piece, merged into X1-Y02
    _drawn_mask_as_piece(page)
    extra = page.selected
    page.select_many([d["cores"][b]["pieces"][0], extra])
    _merge(page)
    assert page.holder.d["pieces"][extra]["owner"] == b
    before = _json.dumps(page.holder.d, sort_keys=True)
    pa, pb = page.holder.d["cores"][a]["pieces"][0], page.holder.d["cores"][b]["pieces"][0]
    page.select_many([pa, pb])                                        # only one piece of X1-Y02
    _merge(page)
    d = page.holder.d
    assert d["pieces"][pb]["owner"] == a and d["pieces"][extra]["owner"] == b       # left behind
    assert d["cores"][b]["position_key"] is None                      # its number released
    page.undo()
    after = json.loads(_json.dumps(page.holder.d, sort_keys=True))
    want = json.loads(before)
    after.pop("operations"), want.pop("operations")
    assert after == want
    page.shutdown()


def test_ctrl_z_or_a_tab_switch_while_the_button_is_down_drops_that_click(app, env, monkeypatch):
    from block01.qt.QtCore import QEvent, QPointF, Qt
    from block01.qt.QtGui import QMouseEvent
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    ov, vp = page.viewer.overlay, page.viewer.graphics.viewport()

    def ev(kind, y, x):
        return QMouseEvent(kind, QPointF(ov.to_widget(x, y)), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    page._set_tool("polygon")
    for y, x in ((100, 100), (100, 180)):
        ov.eventFilter(vp, ev(QEvent.MouseButtonPress, y, x))
        ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, y, x))
    ov.eventFilter(vp, ev(QEvent.MouseButtonPress, 180, 180))
    page.undo()                                                       # Ctrl+Z with the button down
    ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 180, 180))
    assert page.ctl.poly_pts == []
    ov.eventFilter(vp, ev(QEvent.MouseButtonPress, 300, 300))
    ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 300, 300))
    assert page.ctl.poly_pts == [(300, 300)] or len(page.ctl.poly_pts) == 1     # the next click counts
    ov.eventFilter(vp, ev(QEvent.MouseButtonPress, 300, 380))
    page.frame.left_tabs.setCurrentWidget(page.cores)                 # a tab switch with the button down
    ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 300, 380))
    assert page.ctl.poly_pts == []
    page.shutdown()


def test_a_double_click_closes_a_polygon_or_counts_as_a_press(app, env, monkeypatch):
    from block01.qt.QtCore import QEvent, QPointF, Qt
    from block01.qt.QtGui import QKeyEvent, QMouseEvent
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    ov, vp, gw = page.viewer.overlay, page.viewer.graphics.viewport(), page.viewer.graphics

    def ev(kind, y, x):
        return QMouseEvent(kind, QPointF(ov.to_widget(x, y)), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    page._set_tool("polygon")
    for y, x in ((100, 100), (100, 180), (180, 180)):
        ov.eventFilter(vp, ev(QEvent.MouseButtonPress, y, x))
        ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, y, x))
    assert ov.eventFilter(vp, ev(QEvent.MouseButtonDblClick, 180, 180)) is True
    ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 180, 180))
    assert len(page.holder.d["exclusions"]) == 1 and page.ctl.poly_pts == []      # closed, no stray point
    page._set_tool("circle")                                          # a quick second press: still a circle
    assert ov.eventFilter(vp, ev(QEvent.MouseButtonDblClick, 500, 400)) is True
    ov.eventFilter(vp, QMouseEvent(QEvent.MouseMove, QPointF(ov.to_widget(430, 530)), Qt.NoButton,
                                   Qt.LeftButton, Qt.NoModifier))
    ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 530, 430))
    assert len(page.holder.d["exclusions"]) == 2
    page._set_tool("polygon")                                         # Space held: the tool gets nothing
    for y, x in ((600, 100), (600, 180), (680, 180)):
        page.ctl.click(y, x)
    ov.eventFilter(gw, QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.NoModifier))
    assert ov.eventFilter(vp, ev(QEvent.MouseButtonDblClick, 680, 180)) is False
    assert len(page.holder.d["exclusions"]) == 2 and len(page.ctl.poly_pts) == 3
    ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 680, 180))
    from block01.qt.QtGui import QFocusEvent
    ov.eventFilter(gw, QFocusEvent(QEvent.FocusOut))                  # Space released elsewhere
    assert ov._space is False
    page.shutdown()


def test_an_old_left_out_piece_can_be_restored_or_deleted(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMenu
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    pid = next(iter(page.holder.d["pieces"]))
    page.edit(D.drop_piece, pid, "dust")                              # as old data has it
    seen = []
    monkeypatch.setattr(QMenu, "exec", lambda self, *a: seen.extend(x.text() for x in self.actions()))
    page.cores.piece_menu(pid)
    assert "Restore" in seen and "Delete" in seen and not any("Leave out" in t for t in seen)
    page.shutdown()


def test_ctrl_z_on_a_first_press_cancels_only_that_press(app, env, monkeypatch):
    from block01.qt.QtCore import QEvent, QPointF, Qt
    from block01.qt.QtGui import QMouseEvent
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 50)
    page._key("enter")
    ov, vp = page.viewer.overlay, page.viewer.graphics.viewport()
    pos = QPointF(ov.to_widget(400, 400))
    ov.eventFilter(vp, QMouseEvent(QEvent.MouseButtonPress, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    page.undo()
    ov.eventFilter(vp, QMouseEvent(QEvent.MouseButtonRelease, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
    assert len(page.holder.d["exclusions"]) == 1 and page.ctl.poly_pts == []
    page.shutdown()


def test_find_cores_on_an_old_draft_keeps_its_highest_piece_id(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    d = page.holder.d
    d["pieces"]["p40"] = dict(next(iter(d["pieces"].values())), owner=None)   # an old draft's high id
    d.pop("piece_counter", None)
    D.attach_tma(d, page.cores.study, page.cores.candidates)
    assert D.piece_counter(d) == 40 and "p40" not in d["pieces"]
    page.shutdown()


# ── second real-machine round (docs/regions_tools_redesign.md §10) ──────

def test_a_polygon_point_goes_down_with_the_button_even_if_the_mouse_moves(app, env, monkeypatch):
    from block01.qt.QtCore import QEvent, QPointF, Qt
    from block01.qt.QtGui import QMouseEvent
    page = _page(app, env, monkeypatch)
    ov, vp = page.viewer.overlay, page.viewer.graphics.viewport()

    def ev(kind, y, x, buttons=Qt.LeftButton):
        return QMouseEvent(kind, QPointF(ov.to_widget(x, y)), Qt.LeftButton if kind != QEvent.MouseMove
                           else Qt.NoButton, buttons, Qt.NoModifier)
    for tool in ("polygon", "select_polygon"):
        page._set_tool(tool)
        ov.eventFilter(vp, ev(QEvent.MouseButtonPress, 100, 100))
        assert len(page.ctl.poly_pts) == 1                            # at the press already
        ov.eventFilter(vp, ev(QEvent.MouseMove, 100, 160))            # a fast hand: far past the slop
        ov.eventFilter(vp, ev(QEvent.MouseButtonRelease, 100, 160))
        assert page.ctl.poly_pts == [(100.0, 100.0)] or len(page.ctl.poly_pts) == 1
        page._escape()
    page.shutdown()


def test_circle_keeps_the_press_on_its_outline_however_far_the_drag_goes(app, env, monkeypatch):
    import math
    import numpy as np
    from block01.qt.QtCore import Qt
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page._set_tool("circle")

    def near(p, y, x):                                                # the outline passes by (y, x)
        return min(math.hypot(q[1] - y, q[0] - x) for q in p) <= 3.0

    assert page.ctl.press(100, 100)
    for far in (20, 80, 160):                                         # the preview, while dragging
        page.ctl.drag(100 + far / 2, 100 + far)
        y0, x0, y1, x1 = page.ctl.preview_circle()
        cy, cx, ry, rx = (y0 + y1) / 2, (x0 + x1) / 2, (y1 - y0) / 2, (x1 - x0) / 2
        assert abs(((100 - cy) / ry) ** 2 + ((100 - cx) / rx) ** 2 - 1.0) < 1e-9   # the press: on it
    page.ctl.drag(180, 260, finish=True)
    page.ctl.released()
    p = page.holder.d["exclusions"][page.selected]["polygon"]
    assert near(p, 100, 100) and near(p, 180, 260)                    # both points on the outline
    assert page.ctl.press(300, 300)
    page.ctl.drag(340, 360, finish=True, mods=flag_value(Qt.ShiftModifier))
    page.ctl.released()
    p = np.array(page.holder.d["exclusions"][page.selected]["polygon"])
    assert abs(np.ptp(p[:, 0]) - np.ptp(p[:, 1])) <= 2                # a circle
    assert near(p.tolist(), 300, 300) and near(p.tolist(), 340, 360)  # on that diameter
    assert page.ctl.press(600, 400)
    page.ctl.drag(620, 430, finish=True, mods=flag_value(Qt.AltModifier))
    page.ctl.released()
    p = np.array(page.holder.d["exclusions"][page.selected]["polygon"])
    assert abs(p[:, 0].mean() - 400) <= 2 and abs(p[:, 1].mean() - 600) <= 2   # centred on the press
    assert near(p.tolist(), 620, 430)
    page.shutdown()


def test_esc_drops_a_transform_and_a_reopen_never_brings_it_back(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    from block01.core.regions import document as D
    key = next(iter(page.holder.d["positions"]))
    page.edit(D.set_run, key, True)                                   # an edit: the save timer runs
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    pid = page.selected
    before = [list(q) for q in page.holder.d["pieces"][pid]["polygon"]]
    _drag(page, (cy, cx), (cy + 50, cx + 50))
    from test_tma_f3_page import _wait
    _wait(app, lambda: not page._save_timer.isActive(), ms=3000)      # saved meanwhile
    page._escape()
    page.flush_draft()
    from block01.ui.regions.page import RegionsPage
    again = RegionsPage()
    again.set_context(page.ctx)
    assert again.holder.d["pieces"][pid]["polygon"] == before
    page.shutdown()


def test_save_applies_a_pending_transform_first(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 700, 500, 120)                                      # big enough on screen: the centre moves
    page._key("enter")
    page.exclusions.cb["blur"].setChecked(True)
    uid = page.selected
    page._set_tool("select")
    _drag(page, (760, 560), (750, 550))
    page.holder.d["map_sha256"] = None
    page.cores.study = None
    page.btn_save.click()
    rec = K.load_saved(page.ctx["workspace_dir"])
    poly = next(iter(rec["exclusions"].values()))["polygon"]
    assert min(q[1] for q in poly) == 690 and page.ctl.transform is None and uid
    page.shutdown()


def _two_pieces_touching(page):
    """A drawn patch overlapping X1-Y01's piece."""
    d = page.holder.d
    cy, cx = _centre(1, 1)
    base = next(p for p, v in d["pieces"].items() if G.contains(v["polygon"], cy, cx))
    page._set_tool("circle")
    _drag(page, (cy - 30, cx + 40), (cy + 30, cx + 100))             # sticks out of the core's right side
    return base, _drawn_mask_as_piece(page)


def test_union_fuses_a_patch_into_the_numbered_core_and_undoes_in_one_step(app, env, monkeypatch):
    import json as _json
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    base, patch = _two_pieces_touching(page)
    d = page.holder.d
    core = d["pieces"][base]["owner"]
    key = d["cores"][core]["position_key"]
    a_base, a_patch = G.area(d["pieces"][base]["polygon"]), G.area(d["pieces"][patch]["polygon"])
    before = _json.dumps(d, sort_keys=True)
    page.select_many([base, patch])
    _merge(page, "Union")
    d = page.holder.d
    new = page.selected
    assert base not in d["pieces"] and patch not in d["pieces"]
    assert d["pieces"][new]["source"] == "union" and d["pieces"][new]["owner"] == core
    assert d["cores"][core]["position_key"] == key and d["cores"][core]["mapping"] == "review"
    a = G.area(d["pieces"][new]["polygon"])
    assert max(a_base, a_patch) < a < a_base + a_patch
    assert len(d["pieces"][new]["polygon"]) < 400                     # simplified
    page.undo()
    after = json.loads(_json.dumps(page.holder.d, sort_keys=True))
    want = json.loads(before)
    after.pop("operations"), want.pop("operations")
    after.pop("piece_counter"), want.pop("piece_counter")
    assert after == want
    page.shutdown()


def test_union_refuses_pieces_that_do_not_touch_and_works_inside_one_core(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    d = page.holder.d
    a = next(p for p, v in d["pieces"].items() if G.contains(v["polygon"], *_centre(1, 1)))
    b = next(p for p, v in d["pieces"].items() if G.contains(v["polygon"], *_centre(1, 2)))
    page.select_many([a, b])
    n = len(page.holder.d["operations"])
    _merge(page, "Union")
    assert "do not touch" in page.cores.lbl_info.text() and len(page.holder.d["operations"]) == n
    base, patch = _two_pieces_touching(page)
    page.select_many([base, patch])
    _merge(page, "Group")                                             # first one core, two outlines
    core = page.holder.d["pieces"][base]["owner"]
    assert page.holder.d["pieces"][patch]["owner"] == core
    page.select_many([base, patch])
    _merge(page, "Union")                                             # Group would do nothing here
    assert page.holder.d["cores"][core]["pieces"] == [page.selected]
    page.shutdown()


def test_union_outline_fills_holes_and_refuses_a_diagonal_touch():
    ring = [[[0, 0], [30, 0], [30, 10], [0, 10]], [[0, 20], [30, 20], [30, 30], [0, 30]],
            [[0, 0], [10, 0], [10, 30], [0, 30]], [[20, 0], [30, 0], [30, 30], [20, 30]]]
    out, why = G.union_outline(ring, (100, 100))
    assert why is None and G.area(out) >= 29 * 29                     # the hole is filled
    out, why = G.union_outline([[[0, 0], [9, 0], [9, 9], [0, 9]], [[10, 10], [19, 10], [19, 19], [10, 19]]],
                               (100, 100))
    assert out is None and why == "apart"                             # corners only: not one region
    out, why = G.union_outline([[[0, 0], [5, 0], [5, 5], [0, 5]], [[0, 0], [5, 0], [5, 5], [0, 5]]], (10 ** 6, 10 ** 6))
    assert why is None
    big = [[[0, 0], [5, 0], [5, 5], [0, 5]], [[19990, 19990], [19995, 19990], [19995, 19995], [19990, 19995]]]
    assert G.union_outline(big, (10 ** 6, 10 ** 6)) == (None, "too_far")


def test_transform_geometry_rejects_folded_boxes():
    import numpy as np
    from block01.core.regions import transform as T
    q = T.box_quad([[0, 0], [10, 0], [10, 10], [0, 10]])
    assert T.distort(q, 2, (-5, -5)) is None                          # a crossed box
    assert T.scale(q, 0.0, 2, (0, 0)) is None                         # flattened
    flip = T.scale(q, 0.0, 2, (-10, -10))                             # through the anchor: a flip
    assert flip is not None and np.allclose(sorted(flip[:, 0]), [-10, -10, 0, 0])
    s = T.Session("x", [[0, 0], [10, 0], [10, 10], [0, 10]])
    s.begin("move", -1, (5, 5))
    s.move((5, 5))
    s.end()
    assert s.history == [] and not s.changed                          # a drag that moved nothing: no step


# ── implementation review fixes (codex_regions_impl10_1.out) ────────────

def test_an_edit_during_a_transform_drag_ends_that_drag_cleanly(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    pid = page.selected
    assert page.ctl.press(cy, cx)
    page.ctl.drag(cy + 10, cx + 10)
    page._delete_selected()                                           # Delete with the button down
    page.ctl.drag(cy + 20, cx + 20)
    page.ctl.drag(cy + 20, cx + 20, finish=True)                      # no crash, nothing more happens
    page.ctl.released()
    assert pid not in page.holder.d["pieces"] and page.ctl.transform is None
    page.shutdown()


def test_a_one_pixel_move_far_out_on_a_large_slide_counts():
    from block01.core.regions import transform as T
    s = T.Session("x", [[100000, 100000], [100100, 100000], [100100, 100100], [100000, 100100]])
    s.begin("move", -1, (100050, 100050))
    s.move((100051, 100050))
    s.end()
    assert s.changed and s.history and round(s.preview()[0][0]) == 100001


def test_a_click_on_a_handle_without_moving_changes_nothing(app, env, monkeypatch):
    from block01.core.regions import transform as T
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    q = T.box_quad(page.holder.d["pieces"][page.selected]["polygon"])
    x1, y1 = q[2]
    tol = 8 * page.view.screen_px()
    assert page.ctl.press(y1 + tol / 2, x1 + tol / 2)                 # near, not on, the corner
    page.ctl.drag(y1 + tol / 2, x1 + tol / 2, finish=True)
    page.ctl.released()
    assert page.ctl.transform is None
    page.shutdown()


def test_the_rotate_zone_never_hides_a_neighbours_click(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    first = page.selected
    monkeypatch.setattr(type(page.ctl), "box_hit", lambda self, y, x: ("rotate", 2))
    ny, nx = _centre(1, 2)
    assert page.ctl.cursor_at(ny, nx) is None                         # no rotate pointer over it either
    assert page.ctl.press(ny, nx) is True and page.ctl._drag is None  # a plain click on the neighbour
    page.ctl.click(ny, nx)
    page.ctl.released()
    assert page.selected not in (None, first)
    page.shutdown()


def test_esc_during_the_first_transform_drag_keeps_the_tool(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    assert page.ctl.press(cy, cx)
    page.ctl.drag(cy + 10, cx + 10)
    page._escape()
    assert page.ctl.tool == "select" and page.ctl.transform is None
    page._escape()
    assert page.ctl.tool is None
    page.shutdown()


def test_undo_and_redo_buttons_follow_a_pending_transform(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    page.holder._undo.clear()
    key = next(iter(page.holder.d["positions"]))
    page.edit(D.set_run, key, True)
    page.undo()
    assert page.btn_redo.isEnabled() and not page.btn_undo.isEnabled()
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    _drag(page, (cy, cx), (cy + 10, cx + 10))
    assert page.btn_undo.isEnabled() and not page.btn_redo.isEnabled()
    page.cores.row_clicked("piece", page.selected, False)            # the same shape again from the table
    assert page.ctl.transform is not None and page.btn_undo.isEnabled()
    page.shutdown()


def test_a_pending_transform_is_hit_where_it_is_shown_keeps_its_label_and_a_return_trip_clears(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    page.holder._undo.clear()
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    pid = page.selected
    _drag(page, (cy, cx), (cy + 100, cx + 30))                       # onto empty glass below
    assert page.ctl.shape_at(cy + 100, cx + 30) == pid                # hit where it is shown
    assert page.ctl.shape_at(cy, cx) is None
    assert page.viewer.overlay.live.get("label")                      # the number still shows
    _drag(page, (cy + 100, cx + 30), (cy, cx))                        # and back again
    page._key("enter")
    ov = page.viewer.overlay
    assert ov.live is None and pid in [it["id"] for it in ov.items]   # back in the cached layer
    assert not page.btn_undo.isEnabled()                              # nothing was changed
    page.shutdown()


def test_the_circle_rule_holds_for_every_modifier_and_direction(app, env, monkeypatch):
    import itertools
    from block01.qt.QtCore import Qt
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page._set_tool("circle")

    def on(c, y, x):
        y0, x0, y1, x1 = c
        cy, cx, ry, rx = (y0 + y1) / 2, (x0 + x1) / 2, (y1 - y0) / 2, (x1 - x0) / 2
        return abs(((y - cy) / ry) ** 2 + ((x - cx) / rx) ** 2 - 1.0) < 1e-9
    for (dy, dx), shift, alt in itertools.product(((40, 70), (-40, 70), (40, -70), (-40, -70)),
                                                  (False, True), (False, True)):
        mods = (flag_value(Qt.ShiftModifier) if shift else 0) | (flag_value(Qt.AltModifier) if alt else 0)
        assert page.ctl.press(450, 350)
        page.ctl.drag(450 + dy, 350 + dx, mods=mods)
        c = page.ctl.preview_circle()
        assert on(c, 450 + dy, 350 + dx)                              # the pointer: always on it
        if alt:
            assert abs((c[0] + c[2]) / 2 - 450) < 1e-9 and abs((c[1] + c[3]) / 2 - 350) < 1e-9
        else:
            assert on(c, 450, 350)                                    # the press: on it
        if shift:
            assert abs((c[2] - c[0]) - (c[3] - c[1])) < 1e-9
        page._escape()
        page._set_tool("circle")
    n = len(page.holder.d["exclusions"])
    assert page.ctl.press(450, 350)
    page.ctl.drag(450, 450, finish=True)                              # flat: no shape without Shift
    page.ctl.released()
    assert len(page.holder.d["exclusions"]) == n
    assert page.ctl.press(450, 350)
    page.ctl.drag(450, 450, finish=True, mods=flag_value(Qt.ShiftModifier))  # Shift: a circle
    page.ctl.released()
    assert len(page.holder.d["exclusions"]) == n + 1
    page.shutdown()


# ── Save review fixes (codex_regions_save_1.out) ────────────────────────

def test_unsaved_changes_follow_the_document_state_exactly(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 700, 500, 60)
    page._key("enter")
    uid = page.selected
    page.exclusions.note.setText("one")
    page.exclusions.note.editingFinished.emit()
    page.btn_save.click()
    assert "unsaved" not in page.lbl_saved.text()
    page.undo()
    page.exclusions.note.setText("two")                               # same second, same kind of edit
    page.exclusions.note.editingFinished.emit()
    assert page.holder.d["exclusions"][uid]["note"] == "two" and "unsaved changes" in page.lbl_saved.text()
    page.undo()
    page.redo()                                                       # an undo / redo trip is still unsaved here
    assert "unsaved changes" in page.lbl_saved.text()
    page.btn_save.click()
    page.undo()
    page.redo()                                                       # back to exactly the saved state
    assert "unsaved" not in page.lbl_saved.text()
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    assert "unsaved changes" in page.lbl_saved.text()                 # a new workspace is a new handoff
    page.shutdown()


def test_revert_drops_a_half_drawn_polygon(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page.btn_save.click()
    page._set_tool("polygon")
    for y, x in ((100, 100), (100, 200), (200, 200)):
        page.ctl.click(y, x)
    page._revert_to_saved()
    page._key("enter")
    assert page.holder.d["exclusions"] == {} and page.ctl.poly_pts == []
    page.shutdown()


def test_an_unchanged_save_registers_nothing_new_and_an_interrupted_one_is_seen(app, env, monkeypatch):
    from block01.core import provenance as prov
    page = _page(app, env, monkeypatch)
    pd = page.ctx["workspace_dir"]
    page.btn_save.click()
    page.btn_save.click()                                             # nothing changed
    rec = K.load_saved(pd)
    assert rec["save_count"] == 1
    assert len([e for e in prov.load_entries(prov.find_workspace(pd)[0]) if e["kind"] == "regions_layout"]) == 1
    assert K.table_matches(pd, rec)
    with open(K.table_path(pd), "ab") as f:                          # as if the next Save stopped halfway
        f.write(b"x")
    assert not K.table_matches(pd, rec)
    page.flush_draft()
    from block01.ui.regions.page import RegionsPage
    again = RegionsPage()
    again.set_context(page.ctx)
    assert "interrupted" in again.cores.lbl_info.text()
    page.shutdown()


def test_revert_in_another_workspace_shows_its_handoff_as_unsaved(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.btn_save.click()
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_b", handoff_sha256="ee" * 32))
    page._revert_to_saved()
    assert "unsaved changes" in page.lbl_saved.text()                 # roi_b's handoff is not in the Save
    page.btn_save.click()
    for ws in ("full", "roi_b", "full", "roi_b"):                     # holders come and go: still saved
        page.set_context(dict(page.ctx, full_wsi=ws == "full", workspace_id=ws,
                              handoff_sha256=("ab" * 32) if ws == "full" else "ee" * 32))
    assert "unsaved" not in page.lbl_saved.text()
    page.shutdown()


# ── numbering without Order (user 2026-10-18) ────────────────────────────

def test_the_records_walk_from_start_to_end_with_no_order_to_choose():
    from block01.core.regions import numbering as N
    from test_regions_r1 import _study
    s = _study()
    lab = lambda rs: [r["label"] for r in rs]                       # noqa: E731
    assert lab(N.walk_records(s, 1, 3)) == ["X1-Y01", "X1-Y02", "X1-Y03"]          # one column
    assert lab(N.walk_records(s, 3, 1)) == ["X1-Y03", "X1-Y02", "X1-Y01"]          # backwards
    row = N.walk_records(s, 1, 9)                                                  # X1-Y01 .. X3-Y01: one row
    assert lab(row) == ["X1-Y01", "X2-Y01", "X3-Y01"]
    assert lab(N.walk_records(s, 2, 2)) == ["X1-Y02"]                              # one core
    assert len(N.walk_records(s, 1, 6)) > 3                                        # across columns: by position


def test_start_and_end_are_typed_and_matched(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    nb = page.cores.numbering
    nb.start.setEditText("x1-y03")
    nb.start.lineEdit().editingFinished.emit()
    assert nb.start.currentText().startswith("X1-Y03")
    text = nb.end.itemText(1)                                       # "X1-Y02  D1"
    nb.end.setEditText(text.split()[1].lower())                     # the donor id, any case
    nb.end.lineEdit().editingFinished.emit()
    assert nb.end.currentText() == text
    nb.end.setEditText("nothing like this")
    nb.end.lineEdit().editingFinished.emit()
    assert nb.end.currentText() == text                             # unmatched: back to the record
    page.shutdown()


def test_select_click_numbers_cores_in_the_clicked_order_and_one_core_alone(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    nb = page.cores.numbering
    page._set_tool("select")
    for y in (3, 1, 2):                                             # clicked bottom first
        with monkeypatch.context() as m:                            # Shift+click adds (B25)
            m.setattr(type(page), "shift_held", staticmethod(lambda: y != 3))
            page.ctl.click(*_centre(1, y))
    _set_target(page, "X1-Y01", "X1-Y03")
    assert nb.count.text() == "Selected 3 / target 3" and nb.btn_confirm.isEnabled()
    nb.btn_reverse.click()                                          # only the shown numbers turn round
    assert page.cores.numbering_sequence()[0] == page.holder.d["pieces"][page.selection[0]]["owner"]
    nb.btn_reverse.click()
    nb.btn_confirm.click()
    from test_tma_f3_page import _label_of
    at = lambda y: page.ctl.object_at(*_centre(1, y))               # noqa: E731
    assert [_label_of(page, at(y)) for y in (3, 1, 2)] == ["X1-Y01", "X1-Y02", "X1-Y03"]
    page.ctl.click(*_centre(2, 1))                                  # one core, start = end
    _set_target(page, "X2-Y02", "X2-Y02")
    assert nb.btn_confirm.isEnabled()
    nb.btn_confirm.click()
    assert _label_of(page, page.ctl.object_at(*_centre(2, 1))) == "X2-Y02"
    nb.btn_cancel.click()                                           # Cancel clears the selection
    assert page.selection == [] and not nb.btn_confirm.isEnabled()
    page.shutdown()


def test_reverse_goes_by_core_undo_drops_a_ready_selection_first_and_an_empty_line_can_be_cancelled(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    nb = page.cores.numbering
    d = page.holder.d
    a = page.ctl.object_at(*_centre(1, 1))
    b = page.ctl.object_at(*_centre(1, 2))
    page._set_tool("circle")
    cy, cx = _centre(1, 1)
    _drag(page, (cy - 5, cx + 70), (cy + 5, cx + 80))                # a second piece, grouped into core a
    _drawn_mask_as_piece(page)
    extra = page.selected
    page.select_many([d["cores"][a]["pieces"][0], extra])
    _merge(page, "Group")
    page._set_tool("select")
    page.selection = [d["cores"][a]["pieces"][0], d["cores"][b]["pieces"][0], extra]
    page._selection_changed()
    assert page.cores.numbering_sequence() == [a, b]
    nb.btn_reverse.click()                                            # the shown numbers turn, by core
    assert page.cores.numbering_sequence() == [a, b]
    assert [page.cores.shown_number(o, [a, b]) for o in (a, b)] == [2, 1]
    _set_target(page, "X1-Y01", "X1-Y02")
    n = len(page.holder.d["cores"])
    page.undo()                                                       # first: the ready numbering goes
    assert page.selection == [] and len(page.holder.d["cores"]) == n
    page._set_tool("line")
    _drag(page, (850, 50), (850, 300))                                # through no core
    assert page.ctl.line is not None and nb.btn_cancel.isEnabled()
    nb.btn_cancel.click()
    assert page.ctl.line is None
    page.shutdown()


def test_ctrl_z_steps_back_a_pending_transform_before_the_numbering_and_roi_has_no_numbering_preview(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    pid = page.selected
    _set_target(page, "X1-Y01", "X1-Y01")
    assert page.cores.select_preview_pending() and page.btn_undo.isEnabled()
    before = [list(q) for q in page.holder.d["pieces"][pid]["polygon"]]
    _drag(page, (cy, cx), (cy + 15, cx + 15))                       # a transform preview
    page.undo()                                                     # back the drag, nothing written
    assert page.holder.d["pieces"][pid]["polygon"] == before and page.selection == [pid]
    page.undo()                                                     # then the numbering preview
    assert page.selection == [] and page.holder.d["pieces"][pid]["polygon"] == before
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    page.ctl.click(cy, cx)
    assert not page.cores.select_preview_pending()                  # cores are read-only here
    page.shutdown()


def test_after_confirming_a_select_numbering_undo_undoes_the_numbering(app, env, monkeypatch):
    from test_tma_f3_page import _label_of
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    _set_target(page, "X1-Y02", "X1-Y02")
    page.cores.numbering.btn_confirm.click()
    core = page.ctl.object_at(*_centre(1, 1))
    assert _label_of(page, core) == "X1-Y02" and not page.cores.select_preview_pending()
    page.btn_undo.click()                                          # the first Undo takes the numbering back
    assert _label_of(page, page.ctl.object_at(*_centre(1, 1))) != "X1-Y02"
    page.shutdown()


# ── masks <-> exclusions and a visible Reverse (user 2026-10-18) ─────────

def test_a_core_mask_given_a_reason_in_the_exclusions_tab_becomes_an_exclusion(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    with monkeypatch.context() as m:                                # Shift+click adds (B25)
        m.setattr(type(page), "shift_held", staticmethod(lambda: True))
        page.ctl.click(*_centre(1, 2))
    ids = list(page.selection)
    n_cores = len(page.holder.d["cores"])
    _open_exclusions(page)
    assert page.selection == ids                                     # still selected in Exclusions
    assert "tick a reason" in page.exclusions.lbl_target.text()
    assert not any(c.isChecked() for c in page.exclusions.cb.values())
    page.exclusions.cb["fold"].setChecked(True)                      # the reason makes them exclusions
    ex = page.holder.d["exclusions"]
    assert len(ex) == 2 and all(e["reasons"] == ["fold"] for e in ex.values())
    assert not any(p in page.holder.d["pieces"] for p in ids) and len(page.holder.d["cores"]) == n_cores - 2
    assert set(page.selection) == set(ex)
    page.undo()                                                      # one step back: the masks return
    assert all(p in page.holder.d["pieces"] for p in ids) and page.holder.d["exclusions"] == {}
    page.select(None)
    page.ctl.click(*_centre(2, 1))                                   # a click picks a mask here too
    assert page.selected in page.holder.d["pieces"]
    page.shutdown()


def test_right_click_turns_a_mask_into_an_exclusion_and_back(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    pid = page.ctl.piece_at(*_centre(2, 1))
    poly = [list(q) for q in page.holder.d["pieces"][pid]["polygon"]]
    page.pieces_to_exclusions([pid], "blur")
    uid = next(iter(page.holder.d["exclusions"]))
    assert page.holder.d["exclusions"][uid]["polygon"] == poly and page.holder.d["exclusions"][uid]["reasons"] == ["blur"]
    page.exclusion_to_core(uid)
    assert page.holder.d["exclusions"] == {}
    new = next(p for p, v in page.holder.d["pieces"].items() if v["polygon"] == poly)
    assert page.holder.d["pieces"][new]["owner"] in page.holder.d["cores"]        # a yellow core again
    page.shutdown()


def test_reverse_shows_3_2_1_in_the_list_and_turns_the_viewer_numbers_round(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    nb = page.cores.numbering
    page._set_tool("select")
    for y, ctrl in ((1, False), (2, True), (3, True)):
        with monkeypatch.context() as m:                            # Shift+click adds (B25)
            m.setattr(type(page), "shift_held", staticmethod(lambda: ctrl))
            page.ctl.click(*_centre(1, y))
    _set_target(page, "X1-Y01", "X1-Y03")
    rows = lambda: [nb.preview.item(i).text().split(" →")[0] for i in range(nb.preview.count())]   # noqa: E731
    ov = page.viewer.overlay
    first = page.selection[0]
    assert rows() == ["1", "2", "3"] and ov.order_labels[first].startswith("1 ")
    nb.btn_reverse.click()
    assert rows() == ["3", "2", "1"]                                 # the list: 3 2 1
    assert ov.order_labels[first] == "3 → X1-Y01"                    # the viewer: the number turns, the record stays
    nb.btn_confirm.click()
    from test_tma_f3_page import _label_of
    assert _label_of(page, page.ctl.object_at(*_centre(1, 1))) == "X1-Y01"   # each core keeps its record
    page.shutdown()


def test_an_roi_workspace_never_turns_core_masks_into_exclusions(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    _open_exclusions(page)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))                                   # selectable, but read-only
    assert page.selected in page.holder.d["pieces"]
    pid = page.ctl.piece_at(*_centre(1, 1))
    page.masks_to_exclusions([pid], ["blur"], "all", "")
    page.pieces_to_exclusions([pid], "blur")
    assert pid in page.holder.d["pieces"] and page.holder.d["exclusions"] == {}
    page.shutdown()




def test_reverse_then_confirm_is_undone_by_one_ctrl_z_and_roi_shows_no_numbering_labels(app, env, monkeypatch):
    from test_tma_f3_page import _label_of
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    nb = page.cores.numbering
    page._set_tool("select")
    for y, ctrl in ((1, False), (2, True), (3, True)):
        with monkeypatch.context() as m:                            # Shift+click adds (B25)
            m.setattr(type(page), "shift_held", staticmethod(lambda: ctrl))
            page.ctl.click(*_centre(1, y))
    _set_target(page, "X1-Y01", "X1-Y03")
    nb.btn_reverse.click()
    nb.btn_confirm.click()
    assert _label_of(page, page.ctl.object_at(*_centre(1, 1))) == "X1-Y01" and page.selection == []
    page.undo()
    assert _label_of(page, page.ctl.object_at(*_centre(1, 1))) is None   # one Ctrl+Z
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    page.ctl.click(*_centre(1, 1))
    assert page.viewer.overlay.order_labels == {}
    page.shutdown()


def test_unticking_every_reason_turns_an_exclusion_back_into_its_core_mask(app, env, monkeypatch):
    from test_tma_f3_page import _label_of
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y01")
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    page.cores.numbering.btn_confirm.click()                         # a numbered core with one piece
    pid = page.ctl.piece_at(*_centre(1, 1))
    page.ctl.click(*_centre(1, 1))
    _open_exclusions(page)
    page.exclusions.cb["blur"].setChecked(True)                      # a mask -> an exclusion
    uid = page.selected
    assert uid in page.holder.d["exclusions"] and pid not in page.holder.d["pieces"]
    page.exclusions.cb["blur"].setChecked(False)                     # no reason left -> a mask again
    assert page.holder.d["exclusions"] == {}
    back = page.selected
    assert back in page.holder.d["pieces"] and "tick a reason" in page.exclusions.lbl_target.text()
    owner = page.holder.d["pieces"][back]["owner"]
    assert owner in page.holder.d["cores"]
    page.undo()                                                      # one step each way
    assert uid in page.holder.d["exclusions"]
    page.shutdown()


def test_an_exclusion_returns_into_the_core_it_came_from_when_that_core_is_still_there():
    from block01.core.regions import document as D
    from block01.core.regions import geometry as G
    from test_regions_r1 import SHAPE, SID
    d = D.new_document(SID, SHAPE)
    a = D.add_drawn_core(d, G.circle_polygon(300, 300, 40, SHAPE))
    b = D.add_piece(d, G.circle_polygon(300, 380, 30, SHAPE))
    core = d["pieces"][a]["owner"]
    D.merge_pieces(d, [a, b])
    [uid] = D.pieces_to_exclusions(d, [b], ["fold"])
    assert d["exclusions"][uid]["from_core"] == core and core in d["cores"]
    [back] = D.exclusions_to_cores(d, [uid])
    assert d["pieces"][back]["owner"] == core and back in d["cores"][core]["pieces"]


def test_a_mask_selected_in_exclusions_is_dropped_when_the_workspace_becomes_an_roi(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    _open_exclusions(page)
    assert page.selected in page.holder.d["pieces"]
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    assert page.selected in page.holder.d["pieces"] and "tick a reason" not in page.exclusions.lbl_target.text()
    page.shutdown()


@pytest.mark.parametrize('tool,point', [('select', (100, 175)), ('vertex', (175, 100))])
def test_dragging_an_edge_inserts_one_vertex_and_undo_restores_it(app, env, monkeypatch, tool, point):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 300)
    page._key('enter')
    uid = page.selected
    original = [p[:] for p in page.holder.d['exclusions'][uid]['polygon']]
    page._set_tool(tool)
    _drag(page, point, (point[0] - 25, point[1] - 25))
    changed = page.holder.d['exclusions'][uid]['polygon']
    assert len(changed) == len(original) + 1
    page.undo()
    assert page.holder.d['exclusions'][uid]['polygon'] == original
    page.redo()
    assert page.holder.d['exclusions'][uid]['polygon'] == changed
    page.shutdown()


def test_unclassified_mask_classification_and_defaults_are_independent(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 120)
    page._key('enter')
    uid = page.selected
    assert page.holder.d['exclusions'][uid]['reasons'] == []
    item = next(i for i in page.viewer.overlay.items if i['id'] == uid)
    assert item['dash'] and not item['hatch']
    page.exclusions.cb['blur'].setChecked(True)
    assert page.holder.d['exclusions'][uid]['reasons'] == ['blur']
    page.select(None)
    _square(page, 500, 500, 120)
    page._key('enter')
    assert page.holder.d['exclusions'][page.selected]['reasons'] == []
    page.select(uid)
    page.exclusions.cb['blur'].setChecked(False)
    assert page.holder.d['exclusions'][uid]['reasons'] == []
    page.undo()
    assert page.holder.d['exclusions'][uid]['reasons'] == ['blur']
    page.shutdown()


def test_mask_region_menu_merge_and_subtract_undo(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 120)
    page._key('enter')
    a = page.selected
    _square(page, 100, 180, 120)
    page._key('enter')
    b = page.selected
    before = {u: [p[:] for p in page.holder.d['exclusions'][u]['polygon']] for u in (a, b)}
    page.select_many([a, b])
    page._mask_merge.trigger()
    assert len(page.holder.d['exclusions']) == 1
    page.undo()
    assert {u: page.holder.d['exclusions'][u]['polygon'] for u in (a, b)} == before
    page.select_many([a, b])
    page._mask_subtract.trigger()
    assert len(page.holder.d['exclusions']) == 2
    assert all(not G.contains(e['polygon'], 160, 200) for e in page.holder.d['exclusions'].values())
    page.undo()
    assert {u: page.holder.d['exclusions'][u]['polygon'] for u in (a, b)} == before
    page.shutdown()


def test_unclassified_mask_does_not_get_a_core_link_in_the_list(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    cy, cx = _centre(1, 1)
    pending = page.edit(D.add_exclusion, G.circle_polygon(cy, cx, 20, page.shape()), [])
    formal = page.edit(D.add_exclusion, G.circle_polygon(cy, cx, 15, page.shape()), ['fold'])
    _open_exclusions(page)
    links = page.exclusions._links(page.holder.d)
    assert pending not in links and formal in links
    row = page.exclusions._rows.index(pending)
    assert page.exclusions.table.item(row, 1).text() == 'Unclassified'
    assert page.exclusions.table.item(row, 4).text() == ''
    page.shutdown()


def test_edge_drag_cancels_without_leaving_a_vertex(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 300)
    page._key('enter')
    uid = page.selected
    original = [p[:] for p in page.holder.d['exclusions'][uid]['polygon']]
    page._set_tool('select')
    assert page.ctl.press(100, 175)
    page.ctl.drag(80, 175)
    assert len(page.holder.d['exclusions'][uid]['polygon']) == len(original) + 1
    page.undo()
    assert page.holder.d['exclusions'][uid]['polygon'] == original
    assert not page.holder.dragging
    page.ctl.released()
    page.shutdown()


def test_space_pan_preserves_in_progress_polygon_and_line_selection(app, env, monkeypatch):
    from block01.qt import QtCore, QtTest
    from test_f5_regions_camera import _drag as camera_drag
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    _line(page, (1, 1), (1, 3))
    sequence = list(page.ctl.sequence)
    before = page.viewer.view_box.viewRange()
    QtTest.QTest.keyPress(page.viewer.graphics, QtCore.Qt.Key_Space)
    camera_drag(page.viewer, 45, 20)
    QtTest.QTest.keyRelease(page.viewer.graphics, QtCore.Qt.Key_Space)
    assert page.viewer.view_box.viewRange() != before and page.ctl.sequence == sequence
    _open_exclusions(page)
    page._set_tool('polygon')
    page.ctl.click(100, 100)
    page.ctl.click(100, 200)
    points = list(page.ctl.poly_pts)
    before = page.viewer.view_box.viewRange()
    QtTest.QTest.keyPress(page.viewer.graphics, QtCore.Qt.Key_Space)
    camera_drag(page.viewer, -40, 20)
    QtTest.QTest.keyRelease(page.viewer.graphics, QtCore.Qt.Key_Space)
    assert page.viewer.view_box.viewRange() != before and page.ctl.poly_pts == points
    page.ctl.click(200, 200)
    page._key('enter')
    assert page.selected in page.holder.d['exclusions']
    page.shutdown()


def test_edge_click_and_pending_transform_do_not_insert_vertices(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 300)
    page._key('enter')
    uid = page.selected
    original = [p[:] for p in page.holder.d['exclusions'][uid]['polygon']]
    page._set_tool('select')
    step = page.view.screen_px()
    assert page.ctl.press(100, 175)
    page.ctl.drag(100 + step, 175, finish=True)
    page.ctl.released()
    assert page.holder.d['exclusions'][uid]['polygon'] == original
    _drag(page, (250, 250), (260, 260))
    assert page.ctl.transform is not None
    assert page.ctl.cursor_at(100, 175) != 'cross'
    page._escape()
    assert page.holder.d['exclusions'][uid]['polygon'] == original
    page.shutdown()


def test_cancelled_edge_drag_does_not_autosave_temporary_vertex(app, env, monkeypatch):
    from block01.qt import QtTest
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 300)
    page._key("enter")
    uid = page.selected
    page._set_tool("select")
    _drag(page, (100, 175), (80, 175))
    assert len(page.holder.d["exclusions"][uid]["polygon"]) == 5
    assert page.ctl.press(180, 100)
    page.ctl.drag(180, 75)
    assert len(page.holder.d["exclusions"][uid]["polygon"]) == 6
    QtTest.QTest.qWait(750)
    page._escape()
    page.ctl.released()
    QtTest.QTest.qWait(750)
    page.shutdown()
    from block01.ui.regions.page import RegionsPage
    reopened = RegionsPage()
    reopened.set_context(page.ctx)
    assert len(reopened.holder.d["exclusions"][uid]["polygon"]) == 5
    reopened.shutdown()
    reopened.close()


def test_edge_threshold_and_return_to_press_use_screen_pixels(app, env, monkeypatch):
    from block01.qt import QtCore, QtGui, QtWidgets
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    _square(page, 100, 100, 300)
    page._key("enter")
    uid = page.selected
    page._set_tool("select")
    ov = page.viewer.overlay
    vp = ov.viewport()
    start = ov.to_widget(175, 100).toPoint()
    def send(kind, pos, button, buttons):
        ev = QtGui.QMouseEvent(kind, QtCore.QPointF(pos), button, buttons, QtCore.Qt.NoModifier)
        QtWidgets.QApplication.sendEvent(vp, ev)
    for distance in (3, 4, 5):
        page.select(uid)
        send(QtCore.QEvent.MouseButtonPress, start, QtCore.Qt.LeftButton, QtCore.Qt.LeftButton)
        end = start + QtCore.QPoint(0, -distance)
        send(QtCore.QEvent.MouseMove, end, QtCore.Qt.NoButton, QtCore.Qt.LeftButton)
        if distance == 5:
            end = start
            send(QtCore.QEvent.MouseMove, end, QtCore.Qt.NoButton, QtCore.Qt.LeftButton)
        send(QtCore.QEvent.MouseButtonRelease, end, QtCore.Qt.LeftButton, QtCore.Qt.NoButton)
        assert len(page.holder.d["exclusions"][uid]["polygon"]) == (5 if distance == 5 else 4)
        if distance == 5:
            assert page.selected == uid
    page.shutdown()


def test_mask_menu_tooltips_and_merge_preflight(app, env, monkeypatch):
    from block01.core.regions import document as D
    from block01.qt.QtWidgets import QMessageBox
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    assert "at least two" in page.btn_merge.toolTip()
    a = page.edit(D.add_exclusion, [[100,100],[200,100],[200,200],[100,200]], [])
    b = page.edit(D.add_exclusion, [[400,400],[500,400],[500,500],[400,500]], [])
    page.select_many([a, b])
    assert "selected masks" in page.btn_merge.toolTip()
    prompts = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *args: prompts.append(args[2]) or QMessageBox.Yes))
    page.mask_operation()
    assert not prompts and "do not touch" in page.exclusions.lbl_info.text()
    page.edit(D.update_exclusion, b, channels=["CD8"])
    page.mask_operation()
    assert not prompts and "channel scopes" in page.exclusions.lbl_info.text()
    page.edit(D.update_exclusion, b, reasons=["fold"])
    page.select_many([a, b])
    assert "unclassified" in page.btn_merge.toolTip()
    c = page.edit(D.add_exclusion, [[150,100],[250,100],[250,200],[150,200]], [])
    page.select_many([a, c])
    page.mask_operation()
    assert len(prompts) == 1 and "sources" not in prompts[0]
    page.shutdown()


def test_a2_reasons_respect_read_only_and_clicked_reason(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    pid = next(iter(page.holder.d["pieces"]))
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    _open_exclusions(page)
    page.select(pid)
    assert not page.exclusions.cb["other"].isEnabled()
    assert "read-only" in page.exclusions.lbl_target.text()
    ids = []
    for x in (100, 200):
        page.finish_shape([[x, 40], [x, 70], [x + 30, 70], [x + 30, 40]])
        ids.append(page.selected)
    page.select_many(ids + [pid])
    assert "2 classifiable" in page.exclusions.lbl_target.text()
    page.exclusions.cb["blur"].click()
    assert all(page.holder.d["exclusions"][uid]["reasons"] == ["blur"] for uid in ids)
    page.select_many(ids)
    assert not page.exclusions.cb["other"].isEnabled()
    page.shutdown()


def test_a2_line_classification_undo_and_shift_base(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    ids = []
    for x in (100, 300, 400):
        page.finish_shape([[x, 40], [x, 70], [x + 30, 70], [x + 30, 40]])
        ids.append(page.selected)
    page.select(ids[0])
    page._set_tool("line")
    with monkeypatch.context() as m:
        m.setattr(type(page), "shift_held", staticmethod(lambda: True))
        page.ctl.press(55, 280)
        page.ctl.drag(55, 450, finish=True)
        page.ctl.released()
    assert set(page.selection) == set(ids)
    page.ctl.press(55, 115)
    page.ctl.drag(55, 115, finish=True, screen_moved=False)
    page.ctl.click(55, 115)
    page.ctl.released()
    assert set(page.selection) == set(ids[1:])
    page.ctl.press(55, 115)
    page.ctl.drag(55, 115, finish=True, screen_moved=False)
    page.ctl.click(55, 115)
    page.ctl.released()
    assert set(page.selection) == set(ids)
    page.ctl.press(55, 415)
    page.ctl.drag(55, 415, finish=True, screen_moved=False)
    page.ctl.click(55, 415)
    page.ctl.released()
    assert set(page.selection) == set(ids[:2])
    page.exclusions.cb["fold"].click()
    assert all(page.holder.d["exclusions"][uid]["reasons"] == ["fold"] for uid in ids[:2])
    page.undo()
    assert all(not page.holder.d["exclusions"][uid]["reasons"] for uid in ids)
    page.shutdown()


def test_a2_a_click_that_moves_four_screen_pixels_keeps_the_shift_line_selection(app, env, monkeypatch):
    """(Astra, A2 r3) the overlay's click/drag test decides: a press that
    moves exactly CLICK_SLOP_PX screen pixels is a click, not a new line."""
    from block01.ui.regions.overlay import CLICK_SLOP_PX
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    ids = []
    for x in (100, 300, 400):
        page.finish_shape([[x, 40], [x, 70], [x + 30, 70], [x + 30, 40]])
        ids.append(page.selected)
    page.select(ids[0])
    page._set_tool("line")
    with monkeypatch.context() as m:
        m.setattr(type(page), "shift_held", staticmethod(lambda: True))
        page.ctl.press(55, 280)
        page.ctl.drag(55, 450, finish=True)
        page.ctl.released()
    assert set(page.selection) == set(ids)
    step = CLICK_SLOP_PX * page.view.screen_px() * 1.000001   # the slop (the overlay rounds to whole pixels): still a click
    page.ctl.press(55, 415)
    page.ctl.drag(55, 415 + step, screen_moved=False)
    page.ctl.drag(55, 415 + step, finish=True, screen_moved=False)
    page.ctl.click(55, 415 + step)
    page.ctl.released()
    assert set(page.selection) == set(ids[:2])
    # a press that draws out past the slop and comes back is a click (as the
    # overlay says): the line it drew is taken back and the click acts once
    page.ctl.press(55, 315)                                   # on B
    page.ctl.drag(58, 317, screen_moved=True)
    page.ctl.drag(55, 315, finish=True, screen_moved=False)
    page.ctl.click(55, 315)                                   # the overlay's call: the release was "not moved"
    page.ctl.released()
    assert set(page.selection) == {ids[0]}                   # B removed, A kept
    page.ctl.press(55, 415)                                   # on C
    page.ctl.drag(58, 417, screen_moved=True)
    page.ctl.drag(55, 415, finish=True, screen_moved=False)
    page.ctl.click(55, 415)
    page.ctl.released()
    assert set(page.selection) == {ids[0], ids[2]}           # C added, A kept
    page.shutdown()


def test_a2_a_line_press_brought_back_keeps_reverse(app, env, monkeypatch):
    """(Astra, A2 r5) a Line press that draws out and comes back is a click:
    it leaves Reverse and the shown numbers as they were."""
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    nb = page.cores.numbering
    a = page.ctl.object_at(*_centre(1, 1))
    b = page.ctl.object_at(*_centre(1, 2))
    d = page.holder.d
    page.selection = [d["cores"][a]["pieces"][0], d["cores"][b]["pieces"][0]]
    page._selection_changed()
    nb.btn_reverse.click()
    assert [page.cores.shown_number(o, [a, b]) for o in (a, b)] == [2, 1]
    page._set_tool("line")
    page.ctl.press(850, 50)                                   # blank ground
    page.ctl.drag(853, 52, screen_moved=True)
    page.ctl.drag(850, 50, finish=True, screen_moved=False)
    page.ctl.click(850, 50)
    page.ctl.released()
    assert page.cores.numbering_sequence() == [a, b]
    assert [page.cores.shown_number(o, [a, b]) for o in (a, b)] == [2, 1]
    page.shutdown()


@pytest.mark.parametrize("cancel", ["escape", "undo"])
def test_a2_cancel_line_during_drag_clears_numbering(app, env, monkeypatch, cancel):
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03")
    page._set_tool("line")
    page.ctl.press(*_centre(1, 1))
    page.ctl.drag(*_centre(1, 3))
    assert page.selection
    getattr(page, "_escape" if cancel == "escape" else "undo")()
    assert not page.selection and not page.ctl.sequence
    assert not page.cores.numbering.btn_confirm.isEnabled()
    page.shutdown()


def test_a2_forward_waits_and_rejects_changed_draft(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    page.cores._detecting = True
    monkeypatch.setattr(page, "_confirm_forward", lambda *_: pytest.fail("must wait"))
    assert not page.prepare_for_next_step()
    page.cores._detecting = False
    def changed(*_):
        page.cores._detect_done(page.cores._gen, page.cores.candidates)
        return True
    monkeypatch.setattr(page, "_confirm_forward", changed)
    assert not page.prepare_for_next_step()
    assert not page.holder.d["exclusions"][uid]["reasons"]
    assert K.load_saved(page.ctx["workspace_dir"]) is None
    page.shutdown()


def test_a2_forward_one_mask_has_no_other_changes_warning(app, env, monkeypatch):
    env[0].update(full_wsi=False, workspace_id="roi_a", handoff_sha256="abc")
    page = _page(app, env, monkeypatch, find=False)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    calls = []
    monkeypatch.setattr(page, "_confirm_forward", lambda *args: calls.append(args) or True)
    assert page.prepare_for_next_step()
    assert len(calls) == 1 and not calls[0][1]
    assert "Other unsaved changes" not in calls[0][0]
    assert "from other" not in calls[0][0] and calls[0][2] == "E1"
    page.shutdown()


def test_a2_line_single_number_is_undone_once(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    page._set_tool("line")
    _drag(page, (55, 20), (55, 90))
    assert uid in page.selection
    page.frame.left_tabs.setCurrentWidget(page.cores)
    label = page.cores.numbering.start.currentText()
    page.cores.bind_single(label)
    assert uid not in page.holder.d["exclusions"]
    page.undo()
    assert uid in page.holder.d["exclusions"] and not page.holder.d["exclusions"][uid]["reasons"]
    page.shutdown()


def test_a2_read_only_forward_and_delete_menu_permission(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMenu
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    uid = page.selected
    page.exclusions.cb["blur"].click()
    page.frame.left_tabs.setCurrentWidget(page.cores)
    actions = []
    monkeypatch.setattr(QMenu, "exec", lambda menu, *_: actions.extend(a.text() for a in menu.actions()))
    page.exclusions.menu(uid)
    assert "Delete exclusion" not in actions
    page.finish_shape([[100, 100], [100, 130], [130, 130], [130, 100]])
    page.holder.read_only = True
    monkeypatch.setattr(page, "_confirm_forward", lambda *_: pytest.fail("read-only navigation must not confirm"))
    assert page.prepare_for_next_step()
    page.shutdown()


@pytest.mark.parametrize("operation", ["merge", "subtract"])
def test_a2_line_mask_operation_one_toolbar_undo(app, env, monkeypatch, operation):
    import copy
    page = _page(app, env, monkeypatch)
    _open_exclusions(page)
    for x in (100, 120):
        page.finish_shape([[x, 40], [x, 80], [x + 40, 80], [x + 40, 40]])
    before = copy.deepcopy(page.holder.d["exclusions"])
    page._set_tool("line")
    _drag(page, (60, 90), (60, 170))
    assert len(page.selection) == 2
    getattr(page, "_mask_" + operation).trigger()
    assert page.holder.d["exclusions"] != before
    page.btn_undo.click()
    assert page.holder.d["exclusions"] == before
    page.shutdown()


def test_a2_line_restore_core_one_toolbar_undo(app, env, monkeypatch):
    import copy
    page = _page(app, env, monkeypatch)
    pid = page.ctl.piece_at(*_centre(1, 1))
    page.pieces_to_exclusions([pid], "fold")
    _open_exclusions(page)
    before = copy.deepcopy(page.holder.d["exclusions"])
    page._set_tool("line")
    cy, cx = _centre(1, 1)
    _drag(page, (cy, cx - 80), (cy, cx + 80))
    assert page.selected in before
    page.exclusions.cb["fold"].click()
    assert not page.holder.d["exclusions"]
    page.btn_undo.click()
    assert page.holder.d["exclusions"] == before
    page.shutdown()


def test_a2_line_exchange_one_toolbar_undo(app, env, monkeypatch):
    import copy
    from block01.qt.QtWidgets import QMessageBox
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y02")
    _line(page, (1, 1), (1, 2))
    page.cores.numbering.btn_confirm.click()
    before = copy.deepcopy(page.holder.d["cores"])
    cy, cx = _centre(1, 1)
    _drag(page, (cy, cx - 75), (cy, cx + 75))
    assert page.selected_core() is not None
    monkeypatch.setattr(QMessageBox, "exec", lambda box: (setattr(box, "_clicked", next(b for b in box.buttons() if b.text() == "Exchange")), 0)[1])
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda box: getattr(box, "_clicked", None))
    page.cores.edit_cell("core", page.selected_core(), 1, "X1-Y02")
    assert page.holder.d["cores"] != before
    page.btn_undo.click()
    assert page.holder.d["cores"] == before
    page.shutdown()


def test_a2_piece_menu_delete_and_mask_table_label(app, env, monkeypatch):
    from block01.ui.regions import cores_actions
    page = _page(app, env, monkeypatch, find=False)
    page.finish_shape([[40, 40], [40, 70], [70, 70], [70, 40]])
    pid = page.selected
    actions = []
    class CapturedMenu(cores_actions.QMenu):
        def exec(self, *_):
            actions.extend(a.text() for a in self.actions())
    monkeypatch.setattr(cores_actions, "QMenu", CapturedMenu)
    _open_exclusions(page)
    page.shape_menu(pid)
    assert not any(a.startswith("Delete") for a in actions)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    actions.clear()
    page.shape_menu(pid)
    assert "Delete" in actions
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page.finish_shape([[100, 100], [100, 130], [130, 130], [130, 100]])
    # In a no-map workspace drawing makes a core; a synthetic unclassified mask
    # is created through the same document operation used in mapped workspaces.
    from block01.core.regions import document as D
    page.edit(D.add_exclusion, [[150, 150], [150, 180], [180, 180], [180, 150]], ["fold"], "all", "")
    uid = page.edit(D.add_exclusion, [[200, 200], [200, 230], [230, 230], [230, 200]], [], "all", "")
    assert next(row for row in page.cores._mask_rows() if row["id"] == uid)["position"] == "Mask E2"
    assert next(item for item in page.exclusions.draw_items() if item["id"] == uid)["label"] == "E2"
    page.shutdown()


@pytest.mark.parametrize('action', ['confirm', 'single', 'custom'])
def test_roi_numbering_commits_transform_before_scope_check(app, env, monkeypatch, action):
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350], 'polygon_fullres': None}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    _square(page, 40, 40, 120)
    page._key('enter')
    sid = page.selected
    page._set_tool('select')
    _drag(page, (100, 100), (500, 500))
    assert page.ctl.transform is not None
    _set_target(page, 'X1-Y01', 'X1-Y01')
    if action == 'confirm':
        page.cores.confirm_numbering()
    elif action == 'single':
        page.cores.edit_cell('mask', sid, 1, 'X1-Y01')
    else:
        page.cores.edit_cell('mask', sid, 1, 'custom')
    assert page.ctl.transform is None
    assert sid in page.holder.d['exclusions']
    assert not page.cores.in_scope(sid)
    page.shutdown()


def test_roi_classified_exclusion_can_be_numbered_in_line_preview(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350],
                                  'polygon_fullres': [[0, 0], [349, 0], [0, 349]]}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    _square(page, 40, 40, 60)
    page._key('enter')
    sid = page.selected
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page.exclusions.cb['fold'].setChecked(True)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.select(sid)
    assert sid in page.cores.base_sequence()
    page.shutdown()


def test_formal_exclusion_number_then_edit_custom(app, env, monkeypatch):
    import copy
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    from block01.qt.QtWidgets import QLineEdit
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    _square(page, 40, 40, 60)
    page._key('enter')
    sid = page.selected
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page.exclusions.cb['fold'].setChecked(True)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.select(sid)
    label = page.cores.numbering.start.currentText()
    _set_target(page, label, label)
    before = set(page.holder.d['cores'])
    page.cores.numbering.btn_confirm.click()
    assert sid not in page.holder.d['exclusions']
    uid = (set(page.holder.d['cores']) - before).pop()
    key = page.holder.d['cores'][uid]['position_key']
    bound_document = copy.deepcopy(page.holder.d)
    page._set_tool('select')
    table = page.cores.table.table
    row = next(i for i, r in enumerate(page.cores.table._rows) if r['id'] == key)
    page.activateWindow()
    table.scrollToItem(table.item(row, 1))
    app.processEvents()
    QTest.mouseClick(table.viewport(), Qt.LeftButton, pos=table.visualItemRect(table.item(row, 1)).center())
    assert (table.currentRow(), table.currentColumn()) == (row, 1)
    assert table.item(row, 1).flags() & Qt.ItemIsEditable
    table.setFocus()
    QTest.keyClick(table, Qt.Key_F2)
    app.processEvents()
    editor = app.focusWidget()
    assert isinstance(editor, QLineEdit)
    assert editor.parent() is table.viewport(), (editor, editor.parent(), table.state())
    editor.selectAll()
    QTest.keyClicks(editor, 'Custom A')
    QTest.keyClick(editor, Qt.Key_Return)
    app.processEvents()
    assert page.holder.d['cores'][uid]['custom_label'] == 'Custom A'
    custom_document = copy.deepcopy(page.holder.d)
    assert page.cores.select_preview_pending()
    page.btn_undo.click()
    assert not page.cores.select_preview_pending()
    assert page.holder.d == custom_document
    page.btn_undo.click()
    assert page.holder.d == bound_document
    page.shutdown()

@pytest.mark.parametrize("tab", ["channels", "cores", "exclusions"])
def test_delete_mixed_shapes_from_every_tab_in_one_undo(app, env, monkeypatch, tab):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    pid = next(iter(page.holder.d["pieces"]))
    mask = page.edit(D.add_exclusion, [[20, 20], [20, 40], [40, 40], [40, 20]], [], "all", "")
    exclusion = page.edit(D.add_exclusion, [[50, 50], [50, 70], [70, 70], [70, 50]], ["fold"], "all", "")
    page.frame.left_tabs.setCurrentIndex({"channels": 0, "cores": 1, "exclusions": 2}[tab])
    page.select_many([pid, mask, exclusion])
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    page.viewer.graphics.setFocus()
    QTest.keyClick(page.viewer.graphics, Qt.Key_Delete)
    assert pid not in page.holder.d["pieces"]
    assert mask not in page.holder.d["exclusions"] and exclusion not in page.holder.d["exclusions"]
    page.undo()
    assert pid in page.holder.d["pieces"]
    assert mask in page.holder.d["exclusions"] and exclusion in page.holder.d["exclusions"]
    page.shutdown()


def test_roi_delete_keeps_outside_piece_and_reports_it(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMessageBox
    page = _page(app, env, monkeypatch)
    ids = list(page.holder.d["pieces"])
    poly = page.holder.d["pieces"][ids[0]]["polygon"]
    bbox = G.bbox_of(poly, page.holder.d["slide_shape"])
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a",
                          parent={"bbox_fullres": list(bbox), "polygon_fullres": None}))
    assert page.cores.in_scope(ids[0]) and not page.cores.in_scope(ids[-1])
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: pytest.fail("unexpected dialog"))
    page.select_many([ids[0], ids[-1]])
    page._delete_selected()
    assert ids[0] not in page.holder.d["pieces"] and ids[-1] in page.holder.d["pieces"]
    assert "outside" in page.exclusions.lbl_info.text()
    page.undo()
    assert ids[0] in page.holder.d["pieces"]
    page.shutdown()


def test_roi_delete_of_only_outside_shapes_still_syncs_the_selection(app, env, monkeypatch):
    """(Astra, fix r2) nothing deletable: the selection (and its halo) is
    shown again after an aborted gesture."""
    page = _page(app, env, monkeypatch)
    ids = list(page.holder.d["pieces"])
    bbox = G.bbox_of(page.holder.d["pieces"][ids[0]]["polygon"], page.holder.d["slide_shape"])
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a",
                          parent={"bbox_fullres": list(bbox), "polygon_fullres": None}))
    page.select_many([ids[-1]])
    calls = []
    real = page._selection_changed
    monkeypatch.setattr(page, "_selection_changed", lambda: (calls.append(1), real()))
    page._delete_selected()
    assert ids[-1] in page.holder.d["pieces"] and page.selection == [ids[-1]] and calls
    page.shutdown()


def test_delete_clears_core_table_current_row(app, env, monkeypatch):
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.select(next(iter(page.holder.d['pieces'])))
    page.show()
    page.viewer.graphics.setFocus()
    QTest.keyClick(page.viewer.graphics, Qt.Key_Delete)
    assert not page.cores.table.table.selectedItems()
    assert not page.cores.table.table.currentIndex().isValid()
    page.shutdown()


def test_multi_roi_title_survives_refresh(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    message = 'This workspace has 2 ROIs; Regions works on the first one (A) for now.'
    page.set_context(dict(page.ctx, regions_roi_notice=message))
    page.refresh()
    assert 'Slide:' in page.lbl_study.text() and 'Study:' in page.lbl_study.text()
    assert message in page.lbl_study.text()
    page.shutdown()


def _viewer_point(page, y, x):
    return page.viewer.overlay.to_widget(x, y).toPoint()


def test_delete_during_line_gesture_is_one_undo(app, env, monkeypatch):
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('line')
    app.processEvents()
    viewport = page.viewer.graphics.viewport()
    cy, cx = _centre(1, 1)
    pid = page.ctl.piece_at(cy, cx)
    QTest.mousePress(viewport, Qt.LeftButton, pos=_viewer_point(page, cy, cx - 80))
    QTest.mouseMove(viewport, _viewer_point(page, cy, cx + 80))
    app.processEvents()
    assert pid in page.selection
    QTest.keyClick(page.viewer.graphics, Qt.Key_Delete)
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=_viewer_point(page, cy, cx + 80))
    assert pid not in page.holder.d['pieces'] and not page.ctl.has_preview()
    QTest.keyClick(page.viewer.graphics, Qt.Key_Z, Qt.ControlModifier)
    assert pid in page.holder.d['pieces']
    page.shutdown()


def test_delete_during_edge_drag_swallows_release(app, env, monkeypatch):
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    cy, cx = _centre(1, 1)
    pid = page.ctl.piece_at(cy, cx)
    page.select(pid)
    poly = page.holder.d['pieces'][pid]['polygon']
    app.processEvents()
    viewport = page.viewer.graphics.viewport()
    points = [((a[1] + b[1]) / 2, (a[0] + b[0]) / 2)
              for a, b in zip(poly, poly[1:] + poly[:1])]
    y, x = next((y, x) for y, x in points if page.ctl.edge_at(y, x)
                and not (page.ctl.box_hit(y, x) and page.ctl.box_hit(y, x)[0] == 'handle'))
    QTest.mousePress(viewport, Qt.LeftButton, pos=_viewer_point(page, y, x))
    assert page.ctl._drag and page.ctl._drag[0] == 'edge'
    QTest.keyClick(page.viewer.graphics, Qt.Key_Delete)
    QTest.mouseMove(viewport, _viewer_point(page, y - 20, x))
    QTest.mouseRelease(viewport, Qt.LeftButton, pos=_viewer_point(page, y - 20, x))
    assert pid not in page.holder.d['pieces'] and not page.holder.dragging
    QTest.keyClick(page.viewer.graphics, Qt.Key_Z, Qt.ControlModifier)
    assert pid in page.holder.d['pieces']
    page.shutdown()


def test_roi_delete_grouped_core_uses_complete_outline(app, env, monkeypatch):
    from block01.core.regions import document as D
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    page = _page(app, env, monkeypatch)
    a = page.edit(D.add_drawn_core, [[100, 100], [150, 100], [150, 150], [100, 150]])
    b = page.edit(D.add_drawn_core, [[300, 100], [350, 100], [350, 150], [300, 150]])
    page.edit(D.merge_pieces, [a, b])
    owner = page.holder.d['pieces'][a]['owner']
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [90, 160, 90, 160], 'polygon_fullres': None}))
    assert page.cores.in_scope(owner) and not page.cores.in_scope(b)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.select_many([a, b])
    assert page.selection == [a, b]
    page.activateWindow()
    page.viewer.graphics.setFocus()
    app.processEvents()
    QTest.keyClick(page.viewer.graphics, Qt.Key_Delete)
    assert a not in page.holder.d['pieces'] and b not in page.holder.d['pieces']
    assert owner not in page.holder.d['cores']
    QTest.keyClick(page.viewer.graphics, Qt.Key_Z, Qt.ControlModifier)
    assert a in page.holder.d['pieces'] and b in page.holder.d['pieces']
    page.shutdown()


def test_delete_pending_transform_undo_restores_original_position(app, env, monkeypatch):
    from block01.qt.QtCore import Qt
    from block01.qt.QtTest import QTest
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    cy, cx = _centre(1, 1)
    pid = page.ctl.piece_at(cy, cx)
    original = [p[:] for p in page.holder.d['pieces'][pid]['polygon']]
    page.select(pid)
    app.processEvents()
    vp = page.viewer.graphics.viewport()
    QTest.mousePress(vp, Qt.LeftButton, pos=_viewer_point(page, cy, cx))
    QTest.mouseMove(vp, _viewer_point(page, cy + 20, cx + 20))
    QTest.mouseRelease(vp, Qt.LeftButton, pos=_viewer_point(page, cy + 20, cx + 20))
    assert page.ctl.transform is not None and page.ctl.transform.changed
    QTest.keyClick(page.viewer.graphics, Qt.Key_Delete)
    QTest.keyClick(page.viewer.graphics, Qt.Key_Z, Qt.ControlModifier)
    assert page.holder.d['pieces'][pid]['polygon'] == original
    page.shutdown()
