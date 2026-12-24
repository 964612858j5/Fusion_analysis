"""Step0.5 (Regions) with several ROIs: every Shown ROI is drawn and edited,
what lies only in Hidden ROIs cannot be reached, and a ROI block changes only
what is on the picture (docs: UI_SURFACE_RULES.md, "ROI blocks")."""
import copy
import importlib.util
import os
import sys

import pytest

from block01.core.regions import document as D
from block01.core.regions import geometry as G
from block01.core.regions import lock as K
from block01.qt import QtCore, QtWidgets

_spec = importlib.util.spec_from_file_location(
    "_multiroi_regions_helpers", os.path.join(os.path.dirname(__file__), "test_tma_f3_page.py"))
f3 = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = f3
_spec.loader.exec_module(f3)
app, env = f3.app, f3.env


def roi(x0, x1, y0=0, y1=400):
    return {"region_id": None, "bbox_fullres": [y0, y1, x0, x1], "polygon_fullres": None}


A, B, C = roi(0, 200), roi(200, 400), roi(400, 600)
ROIS = [A, B, C]
#: name -> centre (y, x): one core in each ROI, one across A and B, one in none
CORES = {"a": (200, 100), "b": (200, 300), "c": (200, 500), "ab": (60, 200), "none": (700, 300)}


def _square(cy, cx, r=20):
    return [[cx - r, cy - r], [cx + r, cy - r], [cx + r, cy + r], [cx - r, cy + r]]


def _open(app, env, monkeypatch, *, rois=ROIS, with_map=False, cores=CORES):
    """The page in a workspace with `rois`, the cores already in its document."""
    page = f3._page(app, env, monkeypatch, find=False)
    if with_map:
        page.cores.btn_map.click()
    page.ids = {name: page.edit(D.add_drawn_core, _square(*at)) for name, at in cores.items()}
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="rois", parent=rois[0], parents=list(rois)))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    return page


def _show(page, *shown, current=None):
    page.set_shown_rois(current or (shown[0] if shown else None), list(shown))


def _drawn(page):
    names = {pid: name for name, pid in page.ids.items()}
    return {names.get(it["id"], it["id"]) for it in page.view.items}


def _listed(page):
    d = page.holder.d
    names = {pid: name for name, pid in page.ids.items()}
    out = set()
    for r in page.cores.table._rows:
        uid = r["id"] if r["kind"] == "core" else D.holder_of(d, r["id"]) if r["kind"] == "position" else None
        if uid in d["cores"]:
            out.update(names[p] for p in d["cores"][uid]["pieces"] if p in names)
    return out


def _click(page, at):
    y, x = at
    page.ctl.press(y, x)
    page.ctl.click(y, x)
    page.ctl.released()
    return page.selected


def _drag(page, a, b):
    page.ctl.band = 30.0                                   # a Line's half width
    page.ctl.press(*a)
    page.ctl.drag(*b, finish=True, screen_moved=True)
    page.ctl.released()


# ── what can be seen and edited ───────────────────────────────────────

def test_every_shown_roi_is_drawn_listed_and_selectable(app, env, monkeypatch):
    page = _open(app, env, monkeypatch)
    for current in ROIS:                                   # whichever ROI is current
        _show(page, *ROIS, current=current)
        assert _drawn(page) == set(CORES)
        assert _listed(page) == {"a", "b", "c", "ab"}      # the one in no ROI is drawn, not listed: as before
        for name in CORES:
            assert _click(page, CORES[name]) == page.ids[name]
    page.shutdown()


def test_a_shape_only_in_hidden_rois_cannot_be_reached(app, env, monkeypatch):
    page = _open(app, env, monkeypatch)
    _show(page, A, C)
    assert _drawn(page) == {"a", "c", "ab", "none"} and _listed(page) == {"a", "c", "ab"}
    hidden = page.ids["b"]
    uid = page.holder.d["pieces"][hidden]["owner"]
    assert _click(page, CORES["b"]) is None                                          # click
    page._set_tool("select_rect")
    _drag(page, (1, 1), (395, 595))                                                   # marquee
    assert set(page.selection) == {page.ids[n] for n in ("a", "c", "ab")}
    page._set_tool("select_polygon")                                                  # lasso
    for y, x in ((1, 1), (1, 595), (395, 595), (395, 1)):
        page.ctl.press(y, x)
        page.ctl.released()
    page._key("enter")
    assert set(page.selection) == {page.ids[n] for n in ("a", "c", "ab")}
    page._set_tool("line")
    _drag(page, (200, 20), (200, 580))                                                # Line, straight through it
    assert page.selection == [page.ids["a"], page.ids["c"]]
    page.ctl.cancel()
    page.select(None)
    page.cores.table.find.setText("core at (200, 300)")                               # search
    page.cores.search_rows("core at (200, 300)", True)
    assert page.selected is None
    page.cores.table.find.clear()
    before = copy.deepcopy(page.holder.d)
    page.cores.row_clicked("core", uid, False)                                        # table, Run, menu
    page.cores.run_toggled(uid, False)
    page.cores.runs_set([uid], False)
    menus = []
    monkeypatch.setattr(page, "shape_menu", menus.append)
    page.ctl.context(*CORES["b"])
    assert page.selected is None and page.holder.d == before and not menus
    _show(page, *ROIS)                                                                # shown again: all back
    page._set_tool("select")
    assert _drawn(page) == set(CORES) and _click(page, CORES["b"]) == hidden
    page.shutdown()


def test_a_core_across_a_shown_and_a_hidden_roi_is_drawn_whole(app, env, monkeypatch):
    page = _open(app, env, monkeypatch)
    for shown in ((A,), (B,)):
        _show(page, *shown)
        item = next(it for it in page.view.items if it["id"] == page.ids["ab"])
        assert item["polygon"] == _square(*CORES["ab"]) and "clip" not in item
        assert "ab" in _listed(page)
        assert _click(page, (60, 190)) == _click(page, (60, 210)) == page.ids["ab"]
    _show(page, C)
    assert "ab" not in _drawn(page)
    page.shutdown()


def test_exclusions_keep_their_numbers_and_leave_the_list(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, cores={})
    uids = [page.edit(D.add_exclusion, _square(300, x), why) for x, why in
            ((100, ["blur"]), (300, []), (500, ["fold"]))]
    outside = page.edit(D.add_exclusion, _square(700, 300), ["other"])
    page.frame.left_tabs.setCurrentWidget(page.exclusions)

    def numbers():
        t = page.exclusions.table
        return [t.item(i, 0).text() for i in range(t.rowCount())]

    def labels():
        return [it["label"].split()[0] for it in page.view.items]
    assert numbers() == ["1", "2", "3", "4"]
    _show(page, A, C)
    assert numbers() == ["1", "3", "4"] and labels() == ["E1", "E3", "E4"]
    assert page.exclusions._rows == [uids[0], uids[2], outside]
    page.exclusions._row_clicked(1, 0)                     # the second ROW is E3
    assert page.selected == uids[2]
    assert _click(page, (300, 300)) is None and not page.ctl.editable_shape(uids[1])
    _show(page, B)
    assert numbers() == ["2", "4"] and labels() == ["E2", "E4"]
    assert [r["position"] for r in page.cores.table._rows if r["kind"] == "mask"] == ["Mask E2"]
    page.shutdown()


@pytest.mark.parametrize("tool", ["circle", "polygon"])
def test_a_mask_drawn_only_in_a_hidden_roi_is_not_made(app, env, monkeypatch, tool):
    page = _open(app, env, monkeypatch, cores={})
    _show(page, A, C)

    def draw(x0, x1):
        page._set_tool(tool)
        if tool == "circle":
            _drag(page, (150, x0), (250, x1))
            return
        for y, x in ((150, x0), (150, x1), (250, x1), (250, x0)):
            page.ctl.press(y, x)
            page.ctl.released()
        page._key("enter")
    before, said = copy.deepcopy(page.holder.d), page.cores.lbl_info.text()
    draw(270, 330)
    assert page.holder.d == before and page.selected is None and page.cores.lbl_info.text() == said
    assert page.ctl.draft_points() == [] and page.ctl.preview_circle() is None
    draw(180, 260)                                         # across A and B: made, whole
    assert len(page.holder.d["exclusions"]) == 1 and page.selected in page.holder.d["exclusions"]
    draw(620, 660)                                         # in no ROI: as before
    assert len(page.holder.d["exclusions"]) == 2
    page.shutdown()


# ── one edit over several ROIs ────────────────────────────────────────

def test_numbering_and_delete_span_the_shown_rois(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, with_map=True)
    f3._set_target(page, "X1-Y01", "X1-Y03")
    page._set_tool("line")
    _drag(page, (200, 20), (200, 580))
    assert page.selection == [page.ids[n] for n in "abc"]
    page.cores.numbering.btn_confirm.click()
    owner = {n: page.holder.d["pieces"][page.ids[n]]["owner"] for n in "abc"}
    assert [f3._label_of(page, owner[n]) for n in "abc"] == ["X1-Y01", "X1-Y02", "X1-Y03"]
    keys = [page.holder.d["cores"][owner[n]]["position_key"] for n in "abc"]
    page.cores.runs_set(keys, True)
    assert all(page.holder.d["positions"][k]["run"] for k in keys)
    page.cores.run_toggled(keys[1], False)
    assert [page.holder.d["positions"][k]["run"] for k in keys] == [True, False, True]
    page.selection = [page.ids["a"], page.ids["c"], page.ids["none"]]
    page._delete_selected()
    assert set(page.ids.values()) & set(page.holder.d["pieces"]) == {page.ids[n] for n in ("b", "ab", "none")}
    assert page.cores.lbl_info.text() == "Core pieces outside the shown ROIs were not deleted."
    page.undo()
    assert set(page.ids.values()) <= set(page.holder.d["pieces"])
    page.shutdown()


@pytest.mark.parametrize("several", [True, False])
def test_a_number_held_out_of_reach(app, env, monkeypatch, several):
    page = _open(app, env, monkeypatch, with_map=True, rois=ROIS if several else [A])
    held = page.ids["b"]
    page.frame.left_tabs.setCurrentWidget(page.cores)
    if several:
        page.select(held)
        page.cores.bind_single("X1-Y01")
        _show(page, A, C)
    else:                                                  # one ROI: a core in none holds the number
        ctx = dict(page.ctx)
        page.set_context(dict(ctx, full_wsi=True, parent=None, parents=[]))
        page.select(held)
        page.cores.bind_single("X1-Y01")
        page.set_context(ctx)
    uid = page.holder.d["pieces"][held]["owner"]
    assert f3._label_of(page, uid) == "X1-Y01"
    before = copy.deepcopy(page.holder.d)
    where = "the shown ROIs" if several else "this ROI"
    page.select(page.ids["a"])
    page.cores.bind_single("X1-Y01")
    assert page.cores.lbl_info.text() == (
        f"This number is held outside {where}; edit the number within this workspace.")
    f3._set_target(page, "X1-Y01", "X1-Y01")
    page.cores.confirm_numbering()
    assert page.cores.lbl_info.text() == (
        f"A number is held outside {where}; edit the number within this workspace.")
    assert page.holder.d == before
    page.selection = [page.ids["none"]]
    page._delete_selected()
    assert page.cores.lbl_info.text() == (
        f"Core pieces outside {'the shown ROIs' if several else 'the current ROI'} were not deleted.")
    page.shutdown()


# ── a block changes only the picture ──────────────────────────────────

def test_a_click_on_a_block_keeps_everything(app, env, monkeypatch):
    page = _open(app, env, monkeypatch)
    page.finish_shape(_square(300, 100))
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page._set_tool("polygon")
    for y, x in ((10, 10), (10, 60)):
        page.ctl.press(y, x)
        page.ctl.released()
    holder, gen, selection = page.holder, page.cores._gen, list(page.selection)
    doc, saved = copy.deepcopy(holder.d), page.lbl_saved.text()
    assert selection and holder.can_undo
    _show(page, *ROIS, current=C)                          # a click
    page.set_context(dict(page.ctx, parent=B))             # ... and one made in Step1, then back here
    page._set_tool("polygon")
    for y, x in ((10, 10), (10, 60)):
        page.ctl.press(y, x)
        page.ctl.released()
    _show(page, *ROIS, current=A)
    assert page.holder is holder and holder.can_undo and holder.d == doc and page.cores._gen == gen
    assert page.ctl.tool == "polygon" and page.ctl.poly_pts == [(10, 10), (10, 60)]
    assert page.selection == selection and page.exclusions_tab_open() and page.lbl_saved.text() == saved
    _show(page, A, C)                                      # Hide
    assert page.holder is holder and holder.can_undo and page.cores._gen == gen
    assert page.ctl.tool == "polygon" and page.ctl.poly_pts == [(10, 10), (10, 60)]
    assert page.selection == selection and page.exclusions_tab_open()
    page.ctl.abort_gesture()
    page.undo()
    assert not page.holder.d["exclusions"]
    page.redo()
    assert page.holder.d == doc
    page.shutdown()


def test_hide_applies_the_transform_then_drops_what_is_hidden(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, cores={})
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    b = page.edit(D.add_exclusion, _square(200, 300), ["blur"])
    a = page.edit(D.add_exclusion, _square(200, 100), ["blur"])
    page.select(b)
    _drag(page, (200, 300), (230, 310))                    # a free transform, not applied yet
    assert page.ctl.transform is not None
    _show(page, *ROIS, current=B)
    assert page.ctl.transform is not None                  # a click leaves it pending
    _show(page, A, C)
    assert page.ctl.transform is None and page.selection == []
    assert G.centroid(page.holder.d["exclusions"][b]["polygon"]) == pytest.approx((230, 310), abs=1)
    _show(page, *ROIS)
    page.selection = [a, b]
    page._selection_changed()
    _show(page, A, C)
    assert page.selection == [a]
    page.undo()                                            # the transform was one ordinary step
    assert page.holder.d["exclusions"][b]["polygon"] == _square(200, 300)
    page.shutdown()


def test_a_mask_moved_into_a_hidden_roi_is_not_selected_again(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, cores={})
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    uid = page.edit(D.add_exclusion, _square(200, 100), [], "all", "")
    _show(page, A, C)
    page._set_tool("select")
    page.select(uid)
    page.ctl.press(200, 100)                               # dragged from A into the hidden B, still pending
    page.ctl.drag(200, 300, finish=True, screen_moved=True)
    page.ctl.released()
    assert page.ctl.transform is not None
    page.toggle_selection(uid)                             # Shift+click on it
    assert page.selection == [] and page.cores.hidden(uid)
    page._delete_selected()
    assert uid in page.holder.d["exclusions"]
    page.shutdown()


@pytest.mark.parametrize("to, reasons", [((200, 300), []), ((200, 120), ["blur"])])
def test_a_reason_ticked_during_a_move(app, env, monkeypatch, to, reasons):
    """Moved into the hidden B: not classified; moved within A: classified."""
    page = _open(app, env, monkeypatch, cores={})
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    uid = page.edit(D.add_exclusion, _square(200, 100), [], "all", "")
    _show(page, A, C)
    page._set_tool("select")
    page.select(uid)
    page.ctl.press(200, 100)
    page.ctl.drag(*to, finish=True, screen_moved=True)
    page.ctl.released()
    page.exclusions.cb["blur"].click()
    assert page.holder.d["exclusions"][uid]["reasons"] == reasons
    assert page.selection == ([uid] if reasons else [])
    assert page.exclusions.cb["blur"].isChecked() is bool(reasons)
    page.shutdown()


def test_subtract_does_not_select_a_remainder_in_a_hidden_roi(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, cores={})
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    left = page.edit(D.add_exclusion, [[150, 100], [250, 100], [250, 200], [150, 200]], [], "all", "")
    right = page.edit(D.add_exclusion, [[190, 100], [300, 100], [300, 200], [190, 200]], [], "all", "")
    _show(page, A, C)
    page.select_many([left, right])
    page.mask_operation(True)
    kept = page.holder.d["exclusions"]
    hidden = [u for u in kept if page.cores.hidden(u)]
    assert hidden and page.selection and not set(hidden) & set(page.selection)
    page._delete_selected()
    assert set(page.holder.d["exclusions"]) == set(hidden)
    page.shutdown()


def test_hide_takes_hidden_cores_out_of_the_numbering_preview(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, with_map=True)
    f3._set_target(page, "X1-Y01", "X1-Y02")
    page._set_tool("line")
    _drag(page, (200, 20), (200, 580))
    assert not page.cores.current_plan()["ok"]             # three cores for two records
    _show(page, A, C)
    assert page.ctl.tool == "line" and page.ctl.line is not None
    assert page.selection == page.ctl.sequence == [page.ids["a"], page.ids["c"]]
    plan = page.cores.current_plan()
    assert plan["ok"] and set(page.view.order_labels) == {page.ids["a"], page.ids["c"]}
    page.cores.numbering.btn_confirm.click()
    owner = page.holder.d["pieces"][page.ids["b"]]["owner"]
    assert page.holder.d["cores"][owner]["position_key"] is None
    page.shutdown()


def test_a_note_being_typed_survives_hide(app, env, monkeypatch):
    from block01.qt.QtTest import QTest
    page = _open(app, env, monkeypatch, cores={})
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    uid = page.edit(D.add_exclusion, _square(200, 100), ["blur"])
    page.select(uid)
    QTest.keyClicks(page.exclusions.note, "smear")
    _show(page, A, C)
    assert page.holder.d["exclusions"][uid]["note"] == "smear" == page.exclusions.note.text()
    page.shutdown()


def test_only_a_real_change_resets(app, env, monkeypatch):
    page = _open(app, env, monkeypatch)
    page.edit(D.add_exclusion, _square(300, 100), ["blur"])
    gen = page.cores._gen
    page.set_context(dict(page.ctx, parent=C, shown=[C]))
    assert page.holder.can_undo and page.cores._gen == gen
    for changed in ([A, B], [A, B, roi(400, 620)]):        # another set of ROIs; another outline
        page.edit(D.add_exclusion, _square(330, 100), ["blur"])
        gen = page.cores._gen
        page.set_context(dict(page.ctx, parent=A, parents=changed, shown=changed))
        assert not page.holder.can_undo and page.cores._gen == gen + 1
    page.shutdown()


# ── everything hidden ─────────────────────────────────────────────────

@pytest.mark.parametrize("rois", [ROIS, [A]])
def test_with_every_roi_hidden_find_map_and_save_work(app, env, monkeypatch, rois):
    page = _open(app, env, monkeypatch, rois=rois, cores={"a": CORES["a"]})
    _show(page)
    assert _drawn(page) == set() and _listed(page) == set() and not page.cores_editable()
    assert page.cores.btn_find.isEnabled() and page.cores.btn_map.isEnabled() and page.btn_save.isEnabled()
    page.cores.btn_map.click()
    assert page.holder.d["map_sha256"]
    sid = page.ctx["slide_id"]
    found = {"slide_id": sid, "version": 1, "core_diameter_px": 40, "candidates": [
        {"candidate_id": i, "cy": 330, "cx": x, "radius": 15, "area": 2000}
        for i, x in enumerate([100, 300, 500], 1)]}
    monkeypatch.setattr(QtWidgets.QMessageBox, "information", staticmethod(lambda *a, **k: pytest.fail(a[2])))
    page.cores._detect_done(page.cores._gen, found)
    assert len(page.holder.d["cores"]) == 1 + len(rois) and _drawn(page) == set()
    page.btn_save.click()
    saved = K.load_saved(page.ctx["workspace_dir"], sid)["document"]
    assert set(saved["cores"]) == set(page.holder.d["cores"])
    page.shutdown()


def test_leaving_still_asks_about_hidden_masks(app, env, monkeypatch):
    page = _open(app, env, monkeypatch, cores={})
    masks = [page.edit(D.add_exclusion, _square(200, x), []) for x in (100, 300)]
    asked = []
    monkeypatch.setattr(page, "_confirm_forward", lambda message, *a: (asked.append(message), True)[1])
    _show(page, A)
    assert page.prepare_for_next_step() is True
    assert asked and asked[0].startswith("2 unclassified mask(s)")
    saved = K.load_saved(page.ctx["workspace_dir"], page.ctx["slide_id"])["document"]
    assert [saved["exclusions"][u]["reasons"] for u in masks] == [["other"], ["other"]]
    page.shutdown()


# ── the work of one refresh; the whole slide ──────────────────────────

def test_one_raster_per_roi_and_one_test_per_shape(app, env, monkeypatch):
    from block01.core.regions import raster
    polygon = [[0, 0], [199, 0], [199, 399], [0, 399], [40, 200]]
    rois = [{"region_id": None, "bbox_fullres": [0, 400, x, x + 200],
             "polygon_fullres": [[x + px, py] for px, py in polygon]} for x in (0, 200, 400)]
    drawn, tested = [], []
    real = raster.AnalysisRaster
    monkeypatch.setattr(raster, "AnalysisRaster", lambda snap: (drawn.append(1), real(snap))[1])
    page = _open(app, env, monkeypatch, rois=rois)
    page.edit(D.add_exclusion, _square(300, 100), ["blur"])
    assert len(drawn) == 3
    kept = page.cores._scope_kept[1]
    inner = page.cores._polygons_state
    monkeypatch.setattr(page.cores, "_polygons_state", lambda polys, probe: (tested.append(1), inner(polys, probe))[1])
    page.refresh()
    assert len(tested) == len(CORES) + 1                   # five cores and the exclusion
    _show(page, rois[0], rois[2])
    _show(page, *rois)
    page.refresh_view()
    assert len(drawn) == 3 and page.cores._scope_kept[1] is kept
    page.set_context(dict(page.ctx, parents=rois[:2], shown=rois[:2]))
    assert len(drawn) == 3 and len(page.cores._scope_kept[1]) == 2      # the third one's is let go
    page.set_context(dict(page.ctx, full_wsi=True, parent=None, parents=[], shown=[]))
    assert page.cores._scope_kept is None
    page.shutdown()


def test_the_whole_slide_is_unchanged(app, env, monkeypatch):
    page = _open(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=True, parent=None, parents=[], shown=[]))
    assert page.cores_editable() and _drawn(page) == _listed(page) == set(CORES)
    for name in CORES:
        assert _click(page, CORES[name]) == page.ids[name] and page.ctl.editable_shape(page.selected)
    page.shutdown()


# ── the real window ───────────────────────────────────────────────────

BOXES = [[100, 700, 100, 700], [100, 700, 900, 1500], [900, 1500, 300, 1200]]
SPOTS = {"A": (400, 400), "B": (400, 1200), "C": (1200, 700)}


@pytest.fixture
def rig(app, tmp_path, monkeypatch):
    """The main window with three ROIs, in Regions, on a synthetic pyramid."""
    import test_step3_viewer as viewer
    made = viewer._rig(app, tmp_path, monkeypatch)
    w = made.w
    ws = tmp_path / "project" / "rois" / "ws"
    ws.mkdir(parents=True)
    (tmp_path / "project" / "project_manifest.json").write_text('{"project_schema_version": 1}')
    (ws / "roi_manifest.json").write_text("{}")
    w.step0_output["roi_dir"] = str(ws)
    w._roi_slide_id = "synthetic"
    _set_rois(w, BOXES)
    from block01.ui.main_window import MainWindow
    # the pyramid has no file to be identified by; everything else is the window's
    monkeypatch.setattr(w, "_regions_context", lambda: dict(
        MainWindow._regions_context(w), slide_id="slide_synthetic", shape=(viewer.vm.SLIDE,) * 2,
        channel_names=["DAPI"]))
    monkeypatch.setattr(w, "_regions_refused", lambda text: pytest.fail(text))
    w.pump = viewer._pump
    w.enter = lambda step: viewer._enter(made, step)
    w.show()
    yield w
    w.close()
    viewer._pump(5)


def _set_rois(w, boxes):
    w._rois = [{"name": n, "bbox_fullres": list(b)} for n, b in zip("ABC", boxes)]
    w._active_roi = w._rois[0] if w._rois else None
    w._disabled_region_ids = set()
    w._step0._roi_model.adopt(rois=w._rois, patches=[], full_wsi_mode=False)
    w._refresh_roi_strip()
    w._sync_step0_roi_blocks()


def _go(w):
    w._go_to_regions()
    w.pump(10)
    assert w._current_step == w.REGIONS_STEP
    return w._regions


def _add_masks(page):
    return {n: page.edit(D.add_exclusion, _square(*at, 40), ["blur"]) for n, at in SPOTS.items()}


def _hide(w, i, shown=False):
    w._regions_roi_strip.visibility_changed.emit(i, shown)
    w.pump(5)


def _black(w):
    notice = w._regions.viewer_notice()
    cover = w._regions_view.mount._black_cover
    if cover is not None and cover.isVisible():
        return not notice.isVisible() and cover.size() == cover.parentWidget().size()
    return "black" in notice.styleSheet() and notice.isVisible() and notice.text() == ""


def test_window_click_hide_and_show(rig):
    w = rig
    page = _go(w)
    masks = _add_masks(page)
    mount = w._regions_view.mount
    stack, strip = mount.host.stack, w._regions_roi_strip
    assert strip.isVisible() and [r["name"] for r in stack.provider._roi_sources] == ["A", "B", "C"]
    ids = {n: k for n, k in masks.items()}

    def seen():
        return {n for n, u in ids.items() if u in {it["id"] for it in page.view.items}}
    assert seen() == {"A", "B", "C"}
    holder, tool = page.holder, page._set_tool("select_rect")
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    for i in (1, 1, 2, 0):                                 # a click, the current one again
        strip.buttons[i].click()
        b = BOXES[i]
        assert w._active_roi is w._rois[i]
        assert mount.current_camera()[:2] == pytest.approx(((b[2] + b[3]) / 2, (b[0] + b[1]) / 2), abs=1)
    _hide(w, 0)                                            # the current one: on to the next, the picture stays
    assert w._active_roi is w._rois[1] and seen() == {"B", "C"}
    assert mount.current_camera()[:2] == pytest.approx((400, 400), abs=1)
    _hide(w, 2)
    assert w._active_roi is w._rois[1] and seen() == {"B"}
    assert [s["visible"] for s in mount.viewer.roi_sources()] == [False, True, False]
    for other in (w._roi_strip, w._step3_roi_strip):
        assert other._shown == strip._shown == [False, True, False]
    w._roi_strip.visibility_changed.emit(0, True)          # any step's block
    assert seen() == {"A", "B"}
    assert mount.host.stack is stack and page.holder is holder and holder.can_undo
    assert page.ctl.tool == "select_rect" and page.exclusions_tab_open() and tool is None
    page.undo()
    assert masks["C"] not in page.holder.d["exclusions"]


def test_window_all_hidden_enters_black_and_comes_back(rig):
    w = rig
    for i in range(3):
        w._roi_strip.visibility_changed.emit(i, False)
    assert w._active_roi is None
    page = _go(w)
    assert _black(w) and not w._regions_view.mount.host.isVisible()
    assert not page.cores_editable() and page.cores.btn_find.isEnabled() and page.btn_save.isEnabled()
    assert len(page.ctx["parents"]) == 3 and page.ctx["shown"] == []
    masks = _add_masks(page)
    _hide(w, 1, True)
    mount = w._regions_view.mount
    assert not _black(w) and mount.host.isVisible() and not mount.paused and w._active_roi is w._rois[1]
    assert {it["id"] for it in page.view.items} == {masks["B"]}
    assert mount.current_camera()[:2] == pytest.approx((1024, 1024), abs=1)     # the slide as it opens
    _hide(w, 1)
    assert _black(w) and mount.paused
    w.enter(1)                                             # left while black, shown elsewhere, entered again
    w._roi_strip.visibility_changed.emit(2, True)
    _go(w)
    assert not _black(w) and mount.host.isVisible() and not mount.paused
    assert {it["id"] for it in page.view.items} == {masks["C"]}


def test_window_one_hidden_roi_stays_an_roi_project(rig):
    w = rig
    _set_rois(w, BOXES[:1])
    w._roi_strip.visibility_changed.emit(0, False)
    page = _go(w)
    assert _black(w) and not page.cores_editable() and page.cores.btn_find.isEnabled()
    _hide(w, 0, True)
    assert not _black(w) and page.ctx["shown"] == page.ctx["parents"] == [page.ctx["parent"]]


def test_window_find_runs_on_while_blocks_are_used(rig, monkeypatch):
    from block01.ui.tma import workers
    w = rig

    class Signal:
        def connect(self, fn):
            self.emit = fn

    class Worker:
        def __init__(self, gen, *_a):
            self.gen, self.done, self.failed = gen, Signal(), Signal()
            started.append(self)

        def start(self):
            pass
    started = []
    monkeypatch.setattr(workers, "DetectWorker", Worker)
    monkeypatch.setattr(workers, "keep", lambda worker: worker)
    page = _go(w)
    page.cores.btn_find.click()
    w._regions_roi_strip.buttons[2].click()
    _hide(w, 1)
    assert page.cores._detecting
    started[0].done.emit(started[0].gen, {
        "slide_id": "slide_synthetic", "version": 1, "core_diameter_px": 80, "candidates": [
            {"candidate_id": i, "cy": y, "cx": x, "radius": 40, "area": 6000}
            for i, (y, x) in enumerate(SPOTS.values(), 1)]})
    assert not page.cores._detecting and len(page.holder.d["cores"]) == 3      # B, hidden, too
    assert len(page.view.items) == 2


def test_window_viewer_that_shows_one_roi_edits_that_one(rig):
    """The old viewer (`provider._roi_sources` absent)."""
    w = rig
    page = _go(w)
    masks = _add_masks(page)
    mount = w._regions_view.mount
    del mount.host.stack.provider._roi_sources             # as `_start_gpu_backend` does
    del mount.host.stack.provider._roi_tables
    mount.viewer._token = mount.host.stack.provider.source_identity()
    mount.viewer._single_roi_fallback = True
    mount.mask_status_changed.emit()

    def seen():
        return [n for n, u in masks.items() if u in {it["id"] for it in page.view.items}]
    assert seen() == ["A"] and len(page.ctx["parents"]) == 3
    holder = page.holder
    for i, name in ((1, "B"), (2, "C"), (0, "A")):
        w._regions_roi_strip.buttons[i].click()
        w.pump(5)
        assert mount.host.stack.provider.source_table._roi_name == name        # the picture...
        assert seen() == [name] and _click(page, SPOTS[name]) == masks[name]   # ...and what can be edited
        assert page.view is w._regions_view.overlay
        assert page.view.viewport() is mount.host.stack.view.graphics.viewport()
    _hide(w, 0)
    assert seen() == ["B"] and page.holder is holder and holder.can_undo


@pytest.mark.parametrize("width", [900, 1250, 1920])
def test_window_the_blocks_give_way_to_the_tools(rig, width):
    w = rig
    page = _go(w)
    page._set_tool("select_ellipse")                       # the widest caption
    w.resize(width, 650)
    w.pump(10)

    def rect(widget):
        return QtCore.QRect(widget.mapTo(w, QtCore.QPoint(0, 0)), widget.size())
    strip = w._regions_roi_strip
    tools = [*page.family_buttons.values(), page.btn_merge, page.btn_undo, page.btn_redo]
    row = [*tools, strip.menu_button, *(b for b in strip.buttons if b.isVisible())]
    rects = [rect(b) for b in row]
    assert all(a.right() < b.left() for a, b in zip(rects, rects[1:]))
    assert all(b.width() >= b.sizeHint().width() for b in tools)
    assert rect(w._regions_patch_strip.holder()).right() < rects[0].left()
    assert rects[-1].right() <= rect(strip.parentWidget()).right()
    if width == 1920:
        assert all(b.isVisible() for b in strip.buttons)


def test_window_whole_slide_has_no_blocks(rig):
    w = rig
    _set_rois(w, [])
    page = _go(w)
    assert not w._regions_roi_strip.isVisible() and page.cores_editable() and not _black(w)
    assert page.ctx["full_wsi"] and page.ctx["parents"] == page.ctx["shown"] == []
    page.finish_shape(_square(400, 400))
    assert len(page.holder.d["cores"]) == 1 and len(page.view.items) == 1


def test_window_blocks_lock_with_the_others(rig, monkeypatch):
    w = rig
    _go(w)
    monkeypatch.setattr(w, "_busy_reason", lambda: "a Generate (fusion) is running")
    w._refresh_roi_lock()
    assert not w._regions_roi_strip.isEnabled() and not w._roi_strip.isEnabled()
    _hide(w, 1)
    assert not w._disabled_region_ids
