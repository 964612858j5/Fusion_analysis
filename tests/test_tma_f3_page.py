"""The Regions page (docs/region_qc_module_plan.md §4, R2; F3's TMA page
tests moved onto it), offscreen: choose the map sheet, find cores, number
by line / clicks / one core, merge, undo, lock, reopen read-only, the draft
back after a reopen, a late result of another context dropped, closing
while a job runs; the overlay as the one input path (a drag the tool does
not take pans the view).

The page is built on its own; a pyqtgraph view stands in for the Step1
viewer (the overlay attaches to any graphics view + ViewBox).
"""

import importlib.util
import json
import os
import sys

import numpy as np
import pytest

pytest.importorskip("openpyxl")
tifffile = pytest.importorskip("tifffile")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pyqtgraph as pg  # noqa: E402
from block01.qt import QtCore, flag_value  # noqa: E402
from block01.qt.QtWidgets import QApplication, QMessageBox  # noqa: E402

from block01.core.regions import document as D  # noqa: E402
from block01.core.regions import lock as K  # noqa: E402

_F1 = os.path.join(os.path.dirname(__file__), "test_tma_f1.py")
_spec = importlib.util.spec_from_file_location("_tma_f1_helpers", _F1)
f1 = importlib.util.module_from_spec(_spec)
sys.modules["_tma_f1_helpers"] = f1
_spec.loader.exec_module(f1)

ROWS, COLS = f1.ROWS, f1.COLS          # 3 x 2, position 6 empty
DIA = 120
H, W = 900, 700


def _centre(x, y):
    return 200 + (y - 1) * 250, 220 + (x - 1) * 260


def _slide(path):
    rng = np.random.default_rng(5)
    yy, xx = np.mgrid[0:H, 0:W]
    img = np.zeros((H, W), np.float32)
    for x in range(1, COLS + 1):
        for y in range(1, ROWS + 1):
            if (x - 1) * ROWS + y == 6:
                continue
            cy, cx = _centre(x, y)
            disc = (yy - cy) ** 2 + (xx - cx) ** 2 <= (DIA / 2) ** 2
            img[disc] = rng.uniform(20, 200, disc.sum())
    base = np.stack([img.astype(np.uint8), np.zeros((H, W), np.uint8)])
    with tifffile.TiffWriter(str(path), ome=True) as tw:
        tw.write(base, subifds=1, tile=(128, 128),
                 metadata={"axes": "CYX", "Channel": {"Name": ["DAPI", "CD8"]},
                           "PhysicalSizeX": 0.5, "PhysicalSizeY": 0.5})
        tw.write(base[:, ::2, ::2], subfiletype=1, tile=(128, 128))
    return str(path)


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def env(tmp_path, monkeypatch):
    from block01.core import provenance as prov
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "project_manifest.json").write_text(json.dumps({"version": 1, "project_schema_version": 2}))
    slide = _slide(tmp_path / "tma.ome.tif")
    xlsx = str(tmp_path / "map.xlsx")
    f1._workbook(xlsx)
    from block01.core.tma import map_sheet as ms
    real_parse = ms.parse

    def parse(p):
        s = real_parse(p)
        s.diameter_mm = DIA * 0.5 / 1000.0
        return s
    monkeypatch.setattr(ms, "parse", parse)
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: QMessageBox.Yes))
    # "New candidates" is a danger confirmation (button restyle plan §3)
    from block01.ui.theme import dialogs as theme_dialogs
    monkeypatch.setattr(theme_dialogs, "confirm_danger", lambda *a, **k: True)
    ws = proj / "rois" / "full"
    ws.mkdir(parents=True)
    (ws / "roi_manifest.json").write_text("{}")
    ctx = {"workspace_dir": str(ws), "project_dir": str(proj), "slide_path": slide, "slide_id": prov.ensure_raw_slide(str(proj), slide),
           "shape": (H, W), "pixel_um": (0.5, 0.5), "workspace_id": "full", "handoff_path": "/h.json",
           "handoff_sha256": "ab" * 32, "full_wsi": True, "channel_names": ["DAPI", "CD8"]}
    yield ctx, xlsx
    from block01.ui.tma import workers
    workers.shutdown(30000)
    a = QApplication.instance()
    for _ in range(20):
        a.processEvents()


def _wait(app, cond, ms=20000):
    import time
    t = time.time()
    while not cond():
        app.processEvents()
        if time.time() - t > ms / 1000:
            raise AssertionError("timed out")
        time.sleep(0.01)


class _Viewer:
    """A pyqtgraph view standing in for the Step1 viewer."""

    def __init__(self, page):
        from block01.ui.regions.overlay import RegionsOverlay
        self.graphics = pg.GraphicsLayoutWidget()
        self.view_box = pg.ViewBox(lockAspect=True, invertY=True)
        self.graphics.addItem(self.view_box)
        page._viewer_layout.addWidget(self.graphics, 1)
        self.view_box.setRange(QtCore.QRectF(0, 0, W, H), padding=0)
        self.overlay = RegionsOverlay(self.graphics, self.view_box, page.ctl)
        page.set_view(self.overlay)


def _page(app, env, monkeypatch, find=True):
    from block01.ui.regions.page import RegionsPage
    ctx, xlsx = env
    page = RegionsPage()
    page.resize(1300, 850)
    page.jump_box = lambda bbox: page.__dict__.setdefault("jumps", []).append(bbox)
    page.set_context(ctx)
    page.show()
    page.viewer = _Viewer(page)
    from block01.qt.QtWidgets import QFileDialog
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *a, **k: (xlsx, "")))
    if find:
        page.cores.btn_map.click()
        assert page.cores.study is not None
        page.cores.btn_find.click()
        _wait(app, lambda: not page.cores._detecting)
        assert page.holder is not None and len(page.holder.d["pieces"]) == 5
    return page


def _set_target(page, start_label, end_label, order_text=None):
    """Start and end records (there is no order to choose any more)."""
    nb = page.cores.numbering
    for box, lab in ((nb.start, start_label), (nb.end, end_label)):
        box.setCurrentIndex(next(i for i in range(box.count()) if box.itemText(i).startswith(lab)))


def _label_of(page, uid):
    key = page.holder.d["cores"][uid]["position_key"]
    return page.cores.labels_by_key()[key]["label"] if key else None


def _drag(page, a, b, steps=4, ctrl=False):
    """A left drag on the viewer, as the overlay feeds it to the tool."""
    assert page.ctl.press(*a, ctrl) is True
    for k in range(1, steps + 1):
        f = k / steps
        page.ctl.drag(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, finish=k == steps)
    page.ctl.released()                                               # the button comes up (the overlay says so)


def _merge(page, mode="Group"):
    """Merge ▾ -> an item (the button only opens its menu)."""
    act = next(a for a in page.btn_merge.menu().actions() if a.text().startswith(mode))
    act.trigger()


def _line(page, a, b):
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool("line")
    _drag(page, _centre(*a), _centre(*b))


def test_number_by_line_and_clicks_merge_undo_and_lock(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    assert all(len(p["polygon"]) >= 3 for p in page.holder.d["pieces"].values())      # outlines, not circles
    # every entry starts on Select ▸ Click (the user, 2026-11-12, B19)
    assert page.ctl.tool == "select" and [f for f, b in page.family_buttons.items() if b.isChecked()] == ["Select"]
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))                                       # a drag along the column
    assert page.cores.numbering.btn_confirm.isEnabled()
    page.cores.numbering.btn_confirm.click()
    assert sorted(filter(None, (_label_of(page, u) for u in page.holder.d["cores"]))) == ["X1-Y01", "X1-Y02", "X1-Y03"]
    page._set_tool("select")
    assert page.family_buttons["Select"].text() == "Select: Click ▾"
    _set_target(page, "X2-Y01", "X2-Y02", "Along column")
    page.ctl.click(*_centre(2, 1))
    with monkeypatch.context() as m:
        m.setattr(type(page), "shift_held", staticmethod(lambda: True))
        page.ctl.click(*_centre(2, 2))
    assert len(page.cores.numbering_sequence()) == 2
    page.cores.numbering.btn_confirm.click()
    assert sum(1 for u in page.holder.d["cores"] if _label_of(page, u)) == 5
    # a circle drawn by a drag, merged into X1-Y01 with the Merge button, then undone
    page._set_tool("circle")
    cy, cx = _centre(1, 1)
    _drag(page, (cy - 10, cx + 90), (cy + 10, cx + 110))              # one corner, then the opposite
    [frag] = page.edit(D.exclusions_to_cores, [page.selected], restore_source=False)
    page.select(frag)
    assert page.holder.d["pieces"][frag]["source"] == "drawn"
    drawn = page.holder.d["pieces"][frag]["owner"]                    # a core of its own: yellow
    assert drawn and page.holder.d["cores"][drawn]["mapping"] == "unmatched"
    assert next(it for it in page.viewer.overlay.items if it["id"] == frag)["color"] == "#fdd835"
    page._set_tool("select")
    page.ctl.click(cy, cx)
    core = page.selected_core()
    assert not page.btn_merge.isEnabled()                             # one piece: nothing to merge
    with monkeypatch.context() as m:                                # Shift+click adds (B25)
        m.setattr(type(page), "shift_held", staticmethod(lambda: True))
        page.ctl.click(cy, cx + 100)
    assert page.selection[-1] == frag and page.selected is None and page.btn_merge.isEnabled()
    _merge(page)
    assert page.holder.d["pieces"][frag]["owner"] == core
    assert page.holder.d["cores"][core]["mapping"] == "review"
    page.undo()
    own = page.holder.d["pieces"][frag]["owner"]                      # back to its own core (drawn = a core)
    assert own != core and page.holder.d["cores"][own]["pieces"] == [frag]
    page.select(frag)
    page._delete_selected()                                           # Delete: the piece is gone
    assert frag not in page.holder.d["pieces"]
    page.btn_save.click()                                             # Save: any time, editing goes on
    rec = K.load_saved(page.ctx["workspace_dir"])
    assert rec["save_count"] == 1 and not page.holder.read_only
    assert page.lbl_saved.text().startswith("Saved ")
    key = next(iter(page.holder.d["positions"]))
    page.edit(D.set_run, key, not page.holder.d["positions"][key]["run"])
    assert "unsaved changes" in page.lbl_saved.text()
    page.btn_save.click()
    assert K.load_saved(page.ctx["workspace_dir"])["save_count"] == 2 and "unsaved" not in page.lbl_saved.text()
    page.shutdown()


def test_select_drag_moves_the_selected_piece_as_a_preview_until_enter(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    assert page.ctl.press(5.0, 5.0) is False                          # glass: the view pans
    assert page.ctl.press(*_centre(1, 1)) is True and page.ctl._drag is None   # not selected yet: a click
    page.ctl.released()
    page.ctl.click(*_centre(1, 1))
    pid = page.selected
    before = [list(q) for q in page.holder.d["pieces"][pid]["polygon"]]
    cy, cx = _centre(1, 1)
    _drag(page, (cy, cx), (cy + 10, cx + 20))
    _drag(page, (cy + 10, cx + 20), (cy + 20, cx + 40))               # a second drag, same transform
    assert page.holder.d["pieces"][pid]["polygon"] == before          # the document waits for Enter
    shown = page.viewer.overlay.live
    assert shown["id"] == pid and shown["dash"] and shown["polygon"] != before   # a dashed live preview
    assert pid not in [it["id"] for it in page.viewer.overlay.items]  # not in the cached layer
    page.undo()                                                       # Ctrl+Z: back one drag
    assert page.ctl.transform is not None and page.ctl.transform.history
    page._key("enter")
    after = page.holder.d["pieces"][pid]["polygon"]
    assert all(a[0] - b[0] == 20 and a[1] - b[1] == 10 for a, b in zip(after, before))
    page.undo()
    assert page.holder.d["pieces"][pid]["polygon"] == before          # the whole transform = one step
    _drag(page, (cy, cx), (cy + 30, cx + 30))
    page._escape()                                                    # Esc: dropped, the tool stays
    assert page.ctl.transform is None and page.ctl.tool == "select"
    assert page.holder.d["pieces"][pid]["polygon"] == before
    page.shutdown()


def test_the_overlay_routes_a_left_drag_to_the_tool_or_to_the_view(app, env, monkeypatch):
    from block01.qt.QtGui import QMouseEvent
    page = _page(app, env, monkeypatch)
    ov = page.viewer.overlay
    vp = page.viewer.graphics.viewport()
    for _ in range(20):
        app.processEvents()

    def ev(kind, y, x, button=QtCore.Qt.LeftButton, buttons=None):
        pos = ov.to_widget(x, y)
        return QMouseEvent(kind, QtCore.QPointF(pos), button, button if buttons is None else buttons,
                           QtCore.Qt.NoModifier)
    assert ov.eventFilter(vp, ev(QtCore.QEvent.MouseButtonPress, 5, 5)) is False          # no tool: pans
    ov.eventFilter(vp, ev(QtCore.QEvent.MouseButtonRelease, 5, 5))
    page._set_tool("select")
    assert ov.eventFilter(vp, ev(QtCore.QEvent.MouseButtonPress, 5, 5)) is False          # blank ground: pans
    assert ov.eventFilter(vp, ev(QtCore.QEvent.MouseButtonRelease, 5, 5)) is False
    page._set_tool("circle")
    cy, cx = _centre(1, 1)
    n = len(page.holder.d["exclusions"])
    assert ov.eventFilter(vp, ev(QtCore.QEvent.MouseButtonPress, cy, cx + 100)) is True    # Circle takes it
    ov.eventFilter(vp, ev(QtCore.QEvent.MouseMove, cy + 12, cx + 112, QtCore.Qt.NoButton, QtCore.Qt.LeftButton))
    assert page.viewer.overlay.circle is not None                                         # the preview follows
    assert ov.eventFilter(vp, ev(QtCore.QEvent.MouseButtonRelease, cy + 15, cx + 115)) is True
    assert len(page.holder.d["exclusions"]) == n + 1
    page.shutdown()


def test_single_number_conflict_and_draft_restored_on_reopen(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    page.cores.edit_cell("core", page.selected_core(), 1, "X1-Y02")
    uid = page.selected_core()
    assert _label_of(page, uid) == "X1-Y02"
    monkeypatch.setattr(QMessageBox, "exec", lambda self: (setattr(self, "_clicked", self.buttons()[0]), 0)[1])
    monkeypatch.setattr(QMessageBox, "clickedButton", lambda self: getattr(self, "_clicked", None))
    page.ctl.click(*_centre(1, 2))
    page.cores.edit_cell("core", page.selected_core(), 1, "X1-Y02")
    assert _label_of(page, page.selected_core()) == "X1-Y02" and _label_of(page, uid) is None
    page.flush_draft()
    from block01.ui.regions.page import RegionsPage
    again = RegionsPage()
    again.set_context(page.ctx)
    assert again.holder is not None and not again.holder.read_only
    assert again.holder.d["cores"] == page.holder.d["cores"]
    assert again.holder.d["session"]["workspace_id"] == "full"
    page.shutdown()


def test_an_roi_workspace_allows_numbering_but_not_geometry(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.flush_draft()
    ctx = dict(page.ctx, full_wsi=False, workspace_id="roi_a",
               parent={"bbox_fullres": [0, 350, 0, 350], "polygon_fullres": None})
    from block01.ui.regions.page import RegionsPage
    roi = RegionsPage()
    roi.set_context(ctx)
    assert roi.holder is not None and not roi.cores_editable()
    roi.frame.left_tabs.setCurrentWidget(roi.cores)
    assert roi.cores.btn_find.isEnabled() and roi.cores.numbering.isEnabled()
    assert not hasattr(roi.cores, "lbl_roi")      # explanation line removed (user ruling 2026-12-19)
    roi._set_tool("line")
    assert roi.ctl.tool == "line" and roi.ctl._drag is None      # Line selects in an ROI too
    page.shutdown()


def test_roi_numbering_and_run_reject_objects_outside_parent(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a",
                          parent={"bbox_fullres": [0, 350, 0, 350], "polygon_fullres": None}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    d = page.holder.d
    inside = next(u for u in d["cores"] if page.cores.in_scope(u))
    outside = next(u for u in d["cores"] if not page.cores.in_scope(u))
    inside_piece, outside_piece = (d["cores"][u]["pieces"][0] for u in (inside, outside))
    page.selection = [inside_piece, outside_piece]
    assert page.cores.base_sequence() == [inside]
    page.selected = outside_piece
    assert page.cores._selected_object() is None
    before = dict(d["cores"][outside])
    page.cores.edit_cell("core", outside, 1, "outside")
    assert d["cores"][outside] == before
    page.shutdown()


def test_new_candidates_over_existing_cores_ask_a_danger_question(app, env, monkeypatch):
    """Button restyle plan §3: replacing the draft's cores is the red
    choice; No (also Enter / Esc) leaves the cores as they are."""
    import copy
    page = _page(app, env, monkeypatch)
    from block01.ui.theme import dialogs as theme_dialogs
    asked = []
    monkeypatch.setattr(theme_dialogs, "confirm_danger",
                        lambda parent, title, text, **k: (asked.append((title, k)), False)[1])
    before = copy.deepcopy(page.holder.d["cores"])
    assert before
    page.cores._detect_done(page.cores._gen, page.cores.candidates)
    assert asked == [("New candidates", {"action": "Yes", "cancel": "No"})]
    assert page.holder.d["cores"] == before
    page.shutdown()


def test_a_late_result_of_another_context_is_dropped_and_closing_waits(app, env, monkeypatch):
    from block01.ui.tma import workers
    page = _page(app, env, monkeypatch)
    gen = page.cores._gen
    page.set_context({})                                              # the dataset went away
    page.cores._detect_done(gen, page.cores.candidates or {"candidates": [], "version": 9})
    assert page.holder is None
    page.set_context(env[0])
    page.cores.btn_find.click()
    assert workers.LIVE
    assert page.shutdown()


def test_the_table_shows_the_map_sheet_before_find_cores(app, env, monkeypatch):
    page = _page(app, env, monkeypatch, find=False)
    page.cores.btn_map.click()
    assert page.cores.table.table.rowCount() == ROWS * COLS
    page.shutdown()


def test_row_clicks_jump_the_shared_camera(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    assert not hasattr(page, "btn_next") and not hasattr(page, "btn_outlines")        # removed (user 2026-10-18)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    key = next(c["position_key"] for c in page.holder.d["cores"].values() if c["position_key"])
    page.cores.row_clicked("position", key, False)
    assert len(page.jumps) == 1 and len(page.jumps[0]) == 4 and page.selected is not None
    page.shutdown()


def test_search_locates_and_preserves_a_hidden_selection_filter(app, env, monkeypatch):
    from block01.qt.QtTest import QTest
    page = _page(app, env, monkeypatch)
    table = page.cores.table
    row = next(r for r in table._rows if r["kind"] == "core")
    table.find.setFocus()
    QTest.keyClicks(table.find, row["position"].upper())
    assert page.selected in page.holder.d["cores"][row["id"]]["pieces"]
    assert page.jumps
    table.find.setText("no such core")
    before = len(page.jumps)
    page.cores.search_rows(table.find.text(), False)
    table.select_ident(row["id"])
    assert len(page.jumps) == before
    assert table.find.text() == "no such core"
    assert "hidden" in page.cores.lbl_info.text()
    page.shutdown()


def _c3_click_edit(app, page, row, column, value, cancel=False):
    from block01.qt.QtTest import QTest
    from block01.qt.QtWidgets import QLineEdit
    table = page.cores.table.table
    page.activateWindow()
    table.scrollToItem(table.item(row, column))
    app.processEvents()
    QTest.mouseClick(table.viewport(), QtCore.Qt.LeftButton,
                     pos=table.visualItemRect(table.item(row, column)).center())
    assert table.currentColumn() == column
    assert table.item(row, column).flags() & QtCore.Qt.ItemIsEditable
    QTest.keyClick(table, QtCore.Qt.Key_F2)
    app.processEvents()
    editor = app.focusWidget()
    assert isinstance(editor, QLineEdit)
    editor.selectAll()
    QTest.keyClicks(editor, value)
    QTest.keyClick(editor, QtCore.Qt.Key_Escape if cancel else QtCore.Qt.Key_Return)
    app.processEvents()


def _c3_numbered(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _set_target(page, 'X1-Y01', 'X1-Y03')
    _line(page, (1, 1), (1, 3))
    page.cores.numbering.btn_confirm.click()
    page._set_tool('select')
    app.processEvents()
    return page


def test_c3_hidden_current_and_keyboard_edit(app, env, monkeypatch):
    from block01.qt.QtTest import QTest
    page = _c3_numbered(app, env, monkeypatch)
    widget = page.cores.table
    row = next(i for i, r in enumerate(widget._rows) if r['position'] == 'X1-Y01')
    _c3_click_edit(app, page, row, 1, 'ignored', cancel=True)
    revision = page.holder.revision
    widget.find.setFocus()
    QTest.keyClicks(widget.find, 'X1-Y02')
    assert widget.table.currentRow() == -1 or not widget.table.isRowHidden(widget.table.currentRow())
    widget.table.setFocus()
    QTest.keyClick(widget.table, QtCore.Qt.Key_Space)
    assert page.holder.revision == revision
    page.shutdown()


def test_c3_original_ambiguity_and_same_position_keyboard(app, env, monkeypatch):
    page = _c3_numbered(app, env, monkeypatch)
    records = page.cores.records()
    first, second = records[:2]
    original = first['sample']
    assert original and original != second['sample']
    monkeypatch.setattr(QMessageBox, 'exec', lambda self: QMessageBox.Apply)
    def row(key):
        return next(i for i, r in enumerate(page.cores.table._rows) if r['id'] == key)
    _c3_click_edit(app, page, row(first['position_key']), 3, '0007')
    _c3_click_edit(app, page, row(second['position_key']), 3, original)
    third = records[2]
    revision = page.holder.revision
    _c3_click_edit(app, page, row(third['position_key']), 1, original)
    assert page.holder.revision == revision
    assert 'explicit position' in page.cores.lbl_info.text()
    _c3_click_edit(app, page, row(first['position_key']), 1, first['label'].lower())
    assert page.holder.revision == revision
    _c3_click_edit(app, page, row(first['position_key']), 1, '0007')
    assert page.holder.revision == revision
    page.shutdown()


def test_c3_exchange_custom_selection_and_single_undo(app, env, monkeypatch):
    from block01.qt.QtCore import QTimer
    page = _c3_numbered(app, env, monkeypatch)
    table = page.cores.table
    first = next(i for i, r in enumerate(table._rows) if r['position'] == 'X1-Y01')
    uid = D.holder_of(page.holder.d, table._rows[first]['id'])
    def exchange():
        box = app.activeModalWidget()
        next(b for b in box.buttons() if b.text() == 'Exchange').click()
    QTimer.singleShot(50, exchange)
    _c3_click_edit(app, page, first, 1, 'X1-Y02')
    key = page.holder.d['cores'][uid]['position_key']
    assert page.selected_core() == uid
    assert table._rows[table.table.currentRow()]['id'] == key
    row = table.table.currentRow()
    _c3_click_edit(app, page, row, 1, 'custom-1')
    assert page.selected_core() == uid
    assert table._rows[table.table.currentRow()]['id'] == uid
    page.btn_undo.click()
    assert page.holder.d['cores'][uid]['position_key'] == key
    page.shutdown()


def test_c3_set_records_emits_once(app):
    from block01.ui.tma.numbering_panel import NumberingPanel
    panel = NumberingPanel()
    calls = []
    panel.target_changed.connect(lambda: calls.append(1))
    panel.set_records([{'label': 'X1-Y01', 'donor': 'A', 'position_id': 1},
                       {'label': 'X1-Y02', 'donor': 'B', 'position_id': 2}])
    assert len(calls) == 1


def test_c3_empty_and_unchanged_edit_leave_transform_pending(app, env, monkeypatch):
    page = _c3_numbered(app, env, monkeypatch)
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    _drag(page, (cy, cx), (cy + 10, cx + 10))
    assert page.ctl.transform is not None
    table = page.cores.table
    row = next(i for i, r in enumerate(table._rows) if r['position'] == 'X1-Y01')
    revision = page.holder.revision
    _c3_click_edit(app, page, row, 1, ' ')
    assert page.ctl.transform is not None and page.holder.revision == revision
    _c3_click_edit(app, page, row, 1, 'X1-Y01')
    assert page.ctl.transform is not None and page.holder.revision == revision
    page.shutdown()


def test_sample_override_apply_cancel_and_undo(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single("X1-Y01")
    key = page.holder.d["cores"][page.selected_core()]["position_key"]
    table = page.cores.table
    index = next(i for i, row in enumerate(table._rows) if row["id"] == key)
    revision = page.holder.revision
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Cancel)
    table.table.item(index, 3).setText("0007")
    assert page.holder.revision == revision
    monkeypatch.setattr(QMessageBox, "exec", lambda self: QMessageBox.Apply)
    index = next(i for i, row in enumerate(table._rows) if row["id"] == key)
    table.table.item(index, 3).setText("0007")
    assert page.holder.d["positions"][key]["sample_override"] == "0007"
    page.btn_undo.click()
    assert "sample_override" not in page.holder.d["positions"][key]
    page.shutdown()


def test_sample_override_rechecks_revision_after_confirmation(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single("X1-Y01")
    key = page.holder.d["cores"][page.selected_core()]["position_key"]
    table = page.cores.table
    index = next(i for i, row in enumerate(table._rows) if row["id"] == key)

    def apply_after_another_edit(box):
        page.edit(D.set_run, key, not page.holder.d["positions"][key]["run"])
        return QMessageBox.Apply

    monkeypatch.setattr(QMessageBox, "exec", apply_after_another_edit)
    table.table.item(index, 3).setText("0007")
    assert "sample_override" not in page.holder.d["positions"][key]
    assert "changed" in page.cores.lbl_info.text()
    page.shutdown()


# ── R2 review fixes (codex_regions_r2_1.out) ───────────────────────────

def test_the_overlay_is_shown_and_stays_above_a_new_picture_layer(app, env, monkeypatch):
    from block01.qt.QtWidgets import QWidget
    page = _page(app, env, monkeypatch)
    ov = page.viewer.overlay
    assert ov.isVisible()
    layer = QWidget(ov.viewport())                                    # a new GL layer appears
    layer.show()
    layer.raise_()
    for _ in range(10):
        app.processEvents()
    kids = [w for w in ov.viewport().children() if isinstance(w, QWidget) and w.isVisible()]
    assert kids[-1] is ov
    page.shutdown()


def test_an_roi_workspace_cannot_edit_shapes(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.flush_draft()
    from block01.ui.regions.page import RegionsPage
    roi = RegionsPage()
    roi.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))
    roi.set_view(page.viewer.overlay)
    roi._set_tool("select")
    roi.ctl.click(*_centre(1, 1))
    pid = roi.selected
    assert pid is not None                                            # selecting is fine
    with monkeypatch.context() as m:                                # Shift+click adds (B25)
        m.setattr(type(roi), "shift_held", staticmethod(lambda: True))
        roi.ctl.click(*_centre(1, 2))
    assert len(roi.selection) == 2 and not roi.btn_merge.isEnabled()
    before = json.dumps(roi.holder.d, sort_keys=True)
    roi.select(pid)
    assert roi.ctl.press(*_centre(1, 1)) is True and roi.ctl._drag is None   # a click, no move / scale
    roi._set_tool("circle")
    roi.ctl.press(*_centre(1, 1))
    roi.ctl.drag(*_centre(1, 2), finish=True)                         # no new piece
    roi.ctl.released()
    roi._delete_selected()
    roi.merge_selected()
    assert json.dumps(roi.holder.d, sort_keys=True) == before
    page.shutdown()


def test_a_click_on_a_core_adjusts_the_line_instead_of_starting_a_new_one(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    assert len(page.ctl.sequence) == 3
    assert page.ctl.press(*_centre(1, 2)) is True
    page.ctl.drag(*_centre(1, 2), finish=True)
    page.ctl.released()
    page.ctl.click(*_centre(1, 2))                                    # on a core of the finished line
    assert len(page.ctl.sequence) == 2 and page.ctl.line is not None
    page.shutdown()


def test_save_works_before_find_cores_and_lists_it_as_open(app, env, monkeypatch):
    page = _page(app, env, monkeypatch, find=False)
    page.cores.btn_map.click()
    page.btn_save.click()                                             # never refused
    rec = K.load_saved(page.ctx["workspace_dir"])
    assert rec["document"]["map_sha256"] and rec["open_issues"] and not rec["complete"]
    assert "open" in page.lbl_saved.text()
    assert any("neither bound nor confirmed missing" in issue for issue in rec["open_issues"])
    assert all(issue in page.lbl_saved.toolTip() for issue in rec["open_issues"])
    page.shutdown()


def test_undo_keeps_the_live_session_and_unreadable_versions_are_refused(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    key = next(iter(page.holder.d["positions"]))
    page.edit(D.set_run, key, True)
    page.ctx["handoff_sha256"] = "cd" * 32                            # Step0 saved again meanwhile
    page._apply_session()
    page.undo()
    assert page.holder.d["session"]["handoff_sha256"] == "cd" * 32
    assert any(h["sha256"] == "cd" * 32 for h in page.holder.d["handoffs"].values())
    import os as _os
    pd = page.ctx["workspace_dir"]
    for name in ("regions.json", "regions_v7.json"):                  # another slide's files
        with open(_os.path.join(pd, "tma", name), "w") as f:
            json.dump({"schema_version": 2, "kind": "regions_layout", "slide_id": "slide_ffffffffffffffff",
                       "document": {}}, f)
    page.flush_draft()
    K.discard_draft(pd)
    from block01.ui.regions.page import RegionsPage
    again = RegionsPage()
    again.set_context(page.ctx)                                       # refused with a message, no crash
    assert again.holder is not None and again.holder.d["slide_id"] == page.ctx["slide_id"]
    assert "cannot be read" in again.cores.lbl_info.text()
    page.shutdown()


def test_another_workspace_starts_a_fresh_undo_history(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))
    page._delete_selected()                                           # a whole-slide core edit
    assert page.holder.can_undo
    from pathlib import Path
    ws = Path(page.ctx["workspace_dir"]).parent / "roi_a"
    ws.mkdir()
    (ws / "roi_manifest.json").write_text("{}")
    page.set_context(dict(page.ctx, workspace_dir=str(ws), full_wsi=False, workspace_id="roi_a"))
    assert not page.holder.can_undo and not page.btn_undo.isEnabled()
    page.shutdown()


def test_the_transform_box_works_as_photoshops_and_autosave_waits_for_enter(app, env, monkeypatch):
    import numpy as np
    from block01.core.regions import geometry as G
    from block01.core.regions import lock as KK
    from block01.core.regions import transform as T
    page = _page(app, env, monkeypatch)
    page.flush_draft()
    writes = []
    real = KK.save_draft
    monkeypatch.setattr(KK, "save_draft", lambda p, d: (writes.append(1), real(p, d))[1])
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    pid = page.selected
    poly = page.holder.d["pieces"][pid]["polygon"]
    q = T.box_quad(poly)
    (x0, y0), (x1, y1) = q[0], q[2]
    assert page.viewer.overlay.handles_for is not None
    # the bottom-right corner, freely: the top-left corner stays put
    _drag(page, (y1, x1), (y1 + 30, x1 + 10))
    p2 = np.array(page.ctl.transform.preview())
    assert abs(p2[:, 0].min() - x0) < 1 and abs(p2[:, 1].min() - y0) < 1
    assert abs(p2[:, 0].max() - (x1 + 10)) < 1 and abs(p2[:, 1].max() - (y1 + 30)) < 1
    page.undo()
    # Shift keeps the ratio, Alt scales about the centre
    from block01.qt.QtCore import Qt
    assert page.ctl.press(y1, x1)
    page.ctl.drag(y1 + 40, x1 + 40, finish=True, mods=flag_value(Qt.ShiftModifier | Qt.AltModifier))
    page.ctl.released()
    p3 = np.array(page.ctl.transform.preview())
    w0, h0 = x1 - x0, y1 - y0
    w3, h3 = np.ptp(p3[:, 0]), np.ptp(p3[:, 1])
    assert abs(w3 / w0 - h3 / h0) < 0.02 and w3 > w0
    assert abs(p3[:, 0].mean() - np.array(poly)[:, 0].mean()) < 2
    page.undo()
    # just outside a corner: a rotation about the centre (Shift: 15 degrees)
    tol = 8 * page.view.screen_px()
    assert page.ctl.box_hit(y0 - 2 * tol, x0 - 2 * tol) == ("rotate", 0)
    assert page.ctl.press(y0 - 2 * tol, x0 - 2 * tol)
    page.ctl.drag(y0 - 2 * tol, x1 + 4 * tol, finish=True, mods=flag_value(Qt.ShiftModifier))
    page.ctl.released()
    th = page.ctl.transform.theta
    assert abs(th) > 0.1 and abs(th / np.radians(15) - round(th / np.radians(15))) < 1e-9
    # rotated, an edge handle still scales along the box's own side
    quad = page.ctl.transform.quad
    right = T.handle_points(quad)[5]
    assert page.ctl.press(right[1], right[0])
    page.ctl.drag(right[1] + 20 * np.sin(th), right[0] + 20 * np.cos(th), finish=True)
    page.ctl.released()
    q2 = page.ctl.transform.quad
    assert np.allclose(q2[0], quad[0]) and np.allclose(q2[3], quad[3])  # the left side stays
    # Ctrl on a corner: only that corner moves (distort)
    c = q2[2]
    assert page.ctl.press(c[1], c[0], True)
    page.ctl.drag(c[1] + 15, c[0] + 5, finish=True)
    page.ctl.released()
    q3 = page.ctl.transform.quad
    assert np.allclose(q3[:2], q2[:2]) and np.allclose(q3[3], q2[3]) and not np.allclose(q3[2], q2[2])
    a0 = G.area(poly)
    assert writes == []
    page._key("enter")
    assert page.ctl.transform is None and G.area(page.holder.d["pieces"][pid]["polygon"]) != a0
    _wait(app, lambda: writes, ms=3000)
    assert len(writes) == 1
    page.shutdown()


def test_a_pending_transform_is_applied_before_anything_else(app, env, monkeypatch):
    from block01.core.regions import document as D
    page = _page(app, env, monkeypatch)
    page._set_tool("select")
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    pid = page.selected
    before = [list(q) for q in page.holder.d["pieces"][pid]["polygon"]]
    _drag(page, (cy, cx), (cy + 10, cx + 10))
    page.ctl.click(*_centre(1, 2))                                    # another selection
    assert page.holder.d["pieces"][pid]["polygon"] != before and page.ctl.transform is None
    page.select(pid)
    _drag(page, (cy + 10, cx + 10), (cy + 20, cx + 20))
    key = next(iter(page.holder.d["positions"]))
    page.edit(D.set_run, key, True)                                   # any edit
    assert page.ctl.transform is None
    page.undo()                                                       # the Run tick
    page.undo()                                                       # the second move
    assert page.holder.d["pieces"][pid]["polygon"][0][0] == before[0][0] + 10
    _drag(page, (cy + 10, cx + 10), (cy + 30, cx + 30))
    page.frame.left_tabs.setCurrentWidget(page.exclusions)           # a tab switch
    assert page.holder.d["pieces"][pid]["polygon"][0][0] == before[0][0] + 30
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.select(pid)
    _drag(page, (cy + 30, cx + 30), (cy + 40, cx + 40))
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a"))   # another workspace
    assert page.holder.d["pieces"][pid]["polygon"][0][0] == before[0][0] + 40
    page.shutdown()


def test_a_late_find_cores_result_does_not_touch_an_roi_workspace(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    gen = page.cores._gen
    rec = page.cores.candidates
    from pathlib import Path
    ws = Path(page.ctx["workspace_dir"]).parent / "roi_a"
    ws.mkdir()
    (ws / "roi_manifest.json").write_text("{}")
    page.set_context(dict(page.ctx, workspace_dir=str(ws), full_wsi=False, workspace_id="roi_a"))
    before = json.dumps(page.holder.d["pieces"], sort_keys=True)
    page.cores._detect_done(gen, rec)                                 # the old workspace's job
    page.cores._detect_done(page.cores._gen, rec)                     # no valid ROI scope, even for current job
    assert json.dumps(page.holder.d["pieces"], sort_keys=True) == before
    assert not page.holder.can_undo
    page.shutdown()


def test_line_and_circle_drags_hold_the_view_and_the_wheel_zooms_between_them(app, env, monkeypatch):
    """User 2026-10-18: Line and Circle are drags; while one is lit a left
    drag never pans, the wheel zooms unless a drag is under way (a Line
    drag's wheel sets the band width); Select / no tool pans again."""
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    page._set_tool("line")
    assert page.ctl.wheel(120, dragging=False) is False               # zooms
    assert page.ctl.press(*_centre(1, 1)) is True                     # the drag is the line's
    page.ctl.drag(*_centre(1, 2))
    assert page.ctl.line is not None and len(page.ctl.sequence) == 2
    band = page.ctl.band
    assert page.ctl.wheel(120, dragging=True) is True and page.ctl.band > band
    page.ctl.drag(*_centre(1, 3), finish=True)
    page.ctl.released()
    assert len(page.ctl.sequence) == 3
    assert page.ctl.press(5.0, 5.0) is True                           # still no pan with Line lit
    page.ctl.drag(5.0, 5.0, finish=True)
    page.ctl.released()
    page._set_tool("circle")
    assert page.ctl.press(400.0, 600.0) is True
    page.ctl.drag(440.0, 640.0)
    assert page.ctl.wheel(120, dragging=True) is True                 # swallowed mid-drag
    page._escape()                                                    # Esc: the circle goes, the tool off
    assert page.ctl.preview_circle() is None and page.ctl.tool is None
    page.ctl.drag(400.0, 650.0, finish=True)                          # the late release commits nothing
    page.ctl.released()
    n = len(page.holder.d["pieces"])
    assert n == 5 and page.ctl.press(5.0, 5.0) is False               # no tool: pans
    page.shutdown()


def test_esc_cancels_a_line_and_its_preview_and_ctrl_z_steps_back_one_level(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    _set_target(page, "X1-Y01", "X1-Y03", "Along column")
    _line(page, (1, 1), (1, 3))
    assert page.ctl.sequence
    page._escape()
    assert page.ctl.line is None and page.ctl.sequence == [] and page.ctl.tool is None
    assert not page.cores.numbering.btn_confirm.isEnabled()
    # Ctrl+Z: the half-done drag, then the unconfirmed preview, then the last edit; the tool stays lit
    key = next(iter(page.holder.d["positions"]))
    page.edit(D.set_run, key, False)
    page.edit(D.set_run, key, True)
    _line(page, (1, 1), (1, 3))
    assert page.ctl.press(*_centre(2, 1)) is True
    page.ctl.drag(*_centre(2, 2))
    assert page.ctl.busy()
    page.undo()
    assert not page.ctl.busy() and page.ctl.tool == "line"
    page.ctl.drag(*_centre(2, 2), finish=True)                        # the release after it: nothing
    page.ctl.released()
    _line(page, (1, 1), (1, 3))
    assert page.ctl.has_preview()
    page.undo()
    assert not page.ctl.has_preview() and page.holder.d["positions"][key]["run"] and page.ctl.tool == "line"
    page.undo()
    assert not page.holder.d["positions"][key]["run"] and page.ctl.tool == "line"
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    assert page.ctl.tool == "line"                                    # Line remains available across tabs
    page._set_tool("select")
    page.ctl.click(*_centre(1, 1))                                    # a core mask, in the Exclusions tab:
    assert page.selected in page.holder.d["pieces"]                   # picked, a reason would convert it
    assert "tick a reason" in page.exclusions.lbl_target.text()
    page.shutdown()




def test_roi_cannot_take_number_held_by_another_roi(app, env, monkeypatch):
    import copy
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(2, 1))
    page.cores.edit_cell("core", page.selected_core(), 1, 'X1-Y01')
    outside = page.selected_core()
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350], 'polygon_fullres': None}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    before = copy.deepcopy(page.holder.d)
    page.cores.edit_cell("core", page.selected_core(), 1, 'X1-Y01')
    assert page.holder.d == before and _label_of(page, outside) == 'X1-Y01'
    assert 'outside this ROI' in page.cores.lbl_info.text()
    _set_target(page, 'X1-Y01', 'X1-Y01')
    page.cores.confirm_numbering()
    assert page.holder.d == before and _label_of(page, outside) == 'X1-Y01'
    page.shutdown()


def test_roi_numbering_preserves_confirmed_missing(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    key = page.cores.records()[0]['position_key']
    page.edit(D.set_missing, key, True, 'manual confirmation')
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350], 'polygon_fullres': None}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single('X1-Y01')
    assert page.holder.d['positions'][key]['observed'] == 'missing'
    assert page.holder.d['positions'][key]['missing_reason'] == 'manual confirmation'
    _set_target(page, 'X1-Y01', 'X1-Y01')
    page.cores.confirm_numbering()
    assert page.holder.d['positions'][key]['observed'] == 'missing'
    assert 'workspace' in page.cores.lbl_info.text()
    page.shutdown()


def test_roi_refresh_constructs_one_parent_raster(app, env, monkeypatch):
    from block01.core.regions import raster
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 600, 0, 600],
                                  'polygon_fullres': [[0, 0], [599, 0], [0, 599]]}))
    original = raster.AnalysisRaster
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(raster, 'AnalysisRaster', counted)
    page.cores.refresh()
    assert len(calls) <= 1                       # kept per ROI (user 2026-12-18): later refreshes draw none
    before = len(calls)
    page.cores.refresh()
    page.refresh()
    assert len(calls) == before
    page.shutdown()


def test_roi_batch_run_changes_only_intersecting_cores(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single('X1-Y01')
    page.ctl.click(*_centre(2, 1))
    page.cores.bind_single('X2-Y01')
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350], 'polygon_fullres': None}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    inside, outside = (next(r['position_key'] for r in page.cores.records() if r['label'] == label)
                       for label in ('X1-Y01', 'X2-Y01'))
    page.edit(D.set_run, inside, False)
    page.edit(D.set_run, outside, True)
    page.cores.table.select_all.click()
    assert page.holder.d['positions'][inside]['run']
    assert page.holder.d['positions'][outside]['run']
    page.cores.table.select_all.click()
    assert not page.holder.d['positions'][inside]['run']
    assert page.holder.d['positions'][outside]['run']
    page.shutdown()


@pytest.mark.parametrize('reasons', [[], ['fold']])
def test_roi_diagonal_excludes_mask_from_numbering(app, env, monkeypatch, reasons):
    page = _page(app, env, monkeypatch, find=False)
    page.cores.btn_map.click()
    sid = page.edit(D.add_exclusion, [[48, 173], [62, 173], [62, 187], [48, 187]], reasons)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 201, 0, 350],
                                  'polygon_fullres': [[0, 0], [349, 0], [0, 200]]}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.selection = [sid]
    _set_target(page, 'X1-Y01', 'X1-Y01')
    assert not page.cores.in_scope(sid)
    assert page.cores.base_sequence() == []
    before = __import__('copy').deepcopy(page.holder.d)
    page.cores.confirm_numbering()
    assert page.holder.d == before
    page.shutdown()


def test_roi_batch_run_reuses_probe(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 600, 0, 600],
                                  'polygon_fullres': [[0, 0], [599, 0], [0, 599]]}))
    calls = []
    original = page.cores._scope_probe
    def counted():
        calls.append(1)
        return original()
    monkeypatch.setattr(page.cores, '_scope_probe', counted)
    monkeypatch.setattr(page, 'edit', lambda *args, **kwargs: None)
    keys = list(page.holder.d['cores'])
    page.cores.runs_set(keys, True)
    assert len(calls) == 1
    calls.clear()
    page.cores.runs_set(keys, False)
    assert len(calls) == 1
    page.shutdown()


def test_roi_context_menu_only_number_actions(app, env, monkeypatch):
    from block01.ui.regions import cores_actions
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single('X1-Y01')
    pid = page.selected
    uid = page.holder.d['pieces'][pid]['owner']
    page.holder.d['cores'][uid]['mapping'] = 'review'
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350], 'polygon_fullres': None}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    labels = []
    class Menu:
        def __init__(self, _parent):
            pass
        def addAction(self, text, callback):
            labels.append(text)
        def actions(self):
            return labels
        def exec(self, *_args):
            pass
    monkeypatch.setattr(cores_actions, 'QMenu', Menu)
    page.cores.piece_menu(pid)
    assert labels == ['Confirm number', 'Remove number']
    page.shutdown()


@pytest.mark.parametrize('fold', [False, True])
def test_roi_line_drag_does_not_rasterize_parent_repeatedly(app, env, monkeypatch, fold):
    from block01.core.regions import raster
    page = _page(app, env, monkeypatch)
    if fold:                                   # (Astra, ROI-TMA r3) a Fold on the line's way
        sid = page.edit(D.add_exclusion, [[190, 190], [210, 190], [210, 210], [190, 210]], ['fold'])
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 600, 0, 600],
                                  'polygon_fullres': [[0, 0], [599, 0], [0, 599]]}))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('line')
    original = raster.AnalysisRaster
    calls = []
    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(raster, 'AnalysisRaster', counted)
    page.ctl.press(100, 100)
    calls.clear()
    page.ctl.drag(300, 300, finish=False)
    assert len(calls) <= 1
    if fold:
        assert sid in page.selection and sid in page.cores.base_sequence()
        calls.clear()
        page.ctl.drag(310, 310, finish=False)
        assert len(calls) == 0
    page.shutdown()


def test_multi_piece_preview_uses_one_label_carrier(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    try:
        page.frame.left_tabs.setCurrentWidget(page.cores)
        page._set_tool("circle")
        cy, cx = _centre(1, 1)
        _drag(page, (cy - 10, cx + 90), (cy + 10, cx + 110))
        [frag] = page.edit(D.exclusions_to_cores, [page.selected], restore_source=False)
        page._set_tool("select")
        page.ctl.click(cy, cx)
        owner = page.selected_core()
        with monkeypatch.context() as m:
            m.setattr(type(page), "shift_held", staticmethod(lambda: True))
            page.ctl.click(cy, cx + 100)
        _merge(page)
        first = page.holder.d["cores"][owner]["pieces"][0]
        assert frag != first
        page.select(first)
        page.cores.bind_single('X1-Y01')
        page._set_tool("line")
        _drag(page, (cy, cx - 30), (cy, cx + 30))
        overlay_items = {it["id"]: it for it in page.viewer.overlay.items}
        assert first in page.selection and frag not in page.selection
        assert overlay_items[first]["dash"] and overlay_items[frag]["dash"]
        assert frag in page.viewer.overlay.selected
        page._set_tool("select")
        page.select(frag)
        formal = next(it for it in page.viewer.overlay.items if it["id"] == first)["label"]
        assert 'X1-Y01' in formal
        _set_target(page, "X1-Y01", "X1-Y01")
        page.refresh_view()
        overlay = page.viewer.overlay
        assert overlay.order_labels == {first: "1 → X1-Y01"}
        assert sum(bool(it.get("label")) for it in overlay.items if it.get("owner") == owner) <= 1
        assert next(it for it in overlay.items if it["id"] == first)["raise_group"]
        assert not next(it for it in overlay.items if it["id"] == frag).get("label")
        from block01.ui.regions.overlay import RegionsOverlay
        drawn = []
        original_label = RegionsOverlay._label
        def count_label(self, painter, item, *args, **kwargs):
            if item.get("owner") == owner and (self.order_labels.get(item["id"]) or item.get("label")):
                drawn.append(self.order_labels.get(item["id"]) or item["label"])
            return original_label(self, painter, item, *args, **kwargs)
        monkeypatch.setattr(RegionsOverlay, "_label", count_label)
        overlay.grab().toImage()
        assert drawn == ["1 → X1-Y01"]
        original = next(it for it in overlay.items if it["id"] == first)["label_geometry"]
        _drag(page, (cy, cx + 100), (cy + 30, cx + 140))
        assert overlay.live["id"] == frag
        moved = overlay.live["label_geometry"]
        assert moved[:2] != original[:2]
        assert overlay.order_labels == {first: "1 → X1-Y01"}
        assert not overlay.grab().toImage().isNull()
        page._escape()
        assert page.viewer.overlay.live is None
        page._set_tool("select")
        page.select(frag)
        _set_target(page, "X1-Y01", "X1-Y03")
        page.refresh_view()
        assert not overlay.order_labels
        drawn.clear()
        overlay.grab().toImage()
        assert drawn == [formal]
    finally:
        page.shutdown()


@pytest.mark.parametrize('tab', [0, 1, 2])
def test_line_shift_and_exclusions_in_each_tab(app, env, monkeypatch, tab):
    page = _page(app, env, monkeypatch)
    try:
        mask = page.edit(D.add_exclusion, [[290, 190], [310, 190], [310, 210], [290, 210]], [])
        fold = page.edit(D.add_exclusion, [[340, 190], [360, 190], [360, 210], [340, 210]], ['fold'])
        page.frame.left_tabs.setCurrentIndex(tab)
        page._set_tool('select')
        page.ctl.click(*_centre(2, 1))
        base = page.selected
        page._set_tool('line')
        with monkeypatch.context() as m:
            m.setattr(type(page), 'shift_held', staticmethod(lambda: True))
            _drag(page, (200, 200), (200, 380))
        items = {it['id']: it for it in page.viewer.overlay.items}
        assert {base, mask, fold} <= set(page.selection)
        assert not items[base].get('dash') and items[base]['raise_group']
        assert items[mask]['dash'] and items[fold]['dash'] and items[fold]['hatch']
        assert {mask, fold} <= page.viewer.overlay.selected
        page.frame.left_tabs.setCurrentIndex((tab + 1) % 3)
        items = {it['id']: it for it in page.viewer.overlay.items}
        assert not items[fold].get('dash') and items[fold]['hatch']
    finally:
        page.shutdown()


def test_outside_roi_keeps_numbering_style_and_label(app, env, monkeypatch):
    from block01.ui.regions.cores_panel import COLOR
    page = _page(app, env, monkeypatch)
    try:
        page.frame.left_tabs.setCurrentWidget(page.cores)
        page._set_tool('select')
        for xy, label in [((1, 2), 'X1-Y02'), ((2, 1), 'X2-Y01')]:
            page.ctl.click(*_centre(*xy))
            page.cores.bind_single(label)
        d = page.holder.d
        bound = [c for c in d['cores'].values() if c['position_key']]
        assert len(bound) == 2
        for core in bound:
            page.holder.do(D.set_run, core['position_key'], True)
        bound[1]['mapping'] = 'review'
        page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                              parent={'bbox_fullres': [0, 300, 0, 300], 'polygon_fullres': None}))
        items = {it['id']: it for it in page.cores.draw_parts()[0]}
        for core in bound:
            it = items[core['pieces'][0]]
            assert it['color'] == COLOR['not_analysed'] and not it['dot'] and it['label']
        outside_unbound = next(c for uid, c in d['cores'].items() if not c['position_key']
                               and D.core_centre(d, uid)[0] > 300)
        it = items[outside_unbound['pieces'][0]]
        assert it['color'] == COLOR['not_analysed'] and it['dot']
    finally:
        page.shutdown()


def test_sample_edit_risks_restore_and_reopen(app, env, monkeypatch):
    import copy
    from pathlib import Path
    from block01.ui.regions.page import RegionsPage
    page = _page(app, env, monkeypatch)
    study_before = copy.deepcopy(page.cores.study)
    excel_before = Path(env[1]).read_bytes()
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single('X1-Y01')
    key = page.holder.d['cores'][page.selected_core()]['position_key']
    records = page.cores.records()
    rec = next(r for r in records if r['position_key'] == key)
    other = next(r for r in records if r['occupied'] and r['position_key'] != key)
    messages = []
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: messages.append(box.text()) or QMessageBox.Apply)
    page.cores.edit_cell('position', key, 2, other['donor'])
    assert 'differs from the original' in messages[-1] and 'Also used at:' in messages[-1]
    page.cores.edit_cell('position', key, 3, other['sample'])
    assert 'ambiguous' in messages[-1]
    page.undo()
    page.redo()
    assert page.holder.d['positions'][key]['sample_override'] == other['sample']
    rev = page.holder.revision
    page.cores.edit_cell('position', key, 2, '')
    page.cores.edit_cell('position', key, 3, '')
    assert page.holder.revision == rev
    page.cores.edit_cell('position', key, 2, rec['donor'])
    page.cores.edit_cell('position', key, 3, rec['sample'])
    assert 'donor_override' not in page.holder.d['positions'][key]
    assert 'sample_override' not in page.holder.d['positions'][key]
    assert 'override will be removed' in messages[-1]
    page.cores.edit_cell('position', key, 2, 'Corrected')
    page.flush_draft()
    again = RegionsPage()
    again.set_context(page.ctx)
    assert again.holder.d['positions'][key]['donor_override'] == 'Corrected'
    assert page.cores.study == study_before and Path(env[1]).read_bytes() == excel_before
    again.shutdown()
    page.shutdown()


def test_roi_sample_edit_is_shared_and_rejects_outside(app, env, monkeypatch):
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    keys = []
    for y in (1, 2):
        page.ctl.click(*_centre(1, y))
        page.cores.bind_single(f'X1-Y{y:02d}')
        keys.append(page.holder.d['cores'][page.selected_core()]['position_key'])
    page.flush_draft()
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id='roi_a',
                          parent={'bbox_fullres': [0, 350, 0, 350], 'polygon_fullres': None}))
    messages = []
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: messages.append(box.text()) or QMessageBox.Apply)
    page.cores.edit_cell('position', keys[0], 2, 'ROI correction')
    assert page.holder.d['positions'][keys[0]]['donor_override'] == 'ROI correction'
    assert 'workspace' in messages[-1]
    page.cores.edit_cell('position', keys[1], 2, 'Outside')
    assert 'donor_override' not in page.holder.d['positions'][keys[1]]
    assert len(messages) == 1
    page.shutdown()


def test_find_replacement_confirms_and_clears_sample_overrides(app, env, monkeypatch):
    from block01.ui.theme import dialogs as theme_dialogs
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single('X1-Y01')
    key = page.holder.d['cores'][page.selected_core()]['position_key']
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: QMessageBox.Apply)
    page.cores.edit_cell('position', key, 2, 'Corrected')
    prompts = []
    monkeypatch.setattr(theme_dialogs, 'confirm_danger',
                        lambda parent, title, text, **kw: prompts.append(text) or False)
    page.cores._detect_done(page.cores._gen, page.cores.candidates)
    assert 'sample overrides' in prompts[-1]
    assert page.holder.d['positions'][key]['donor_override'] == 'Corrected'
    monkeypatch.setattr(theme_dialogs, 'confirm_danger', lambda *args, **kw: True)
    page.cores._detect_done(page.cores._gen, page.cores.candidates)
    assert 'donor_override' not in page.holder.d['positions'][key]
    page.shutdown()


def test_sample_override_save_revert_and_reopen(app, env, monkeypatch):
    from block01.ui.regions.page import RegionsPage
    page = _page(app, env, monkeypatch)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page._set_tool('select')
    page.ctl.click(*_centre(1, 1))
    page.cores.bind_single('X1-Y01')
    key = page.holder.d['cores'][page.selected_core()]['position_key']
    monkeypatch.setattr(QMessageBox, 'exec', lambda box: QMessageBox.Apply)
    page.cores.edit_cell('position', key, 2, 'Saved donor')
    page.btn_save.click()
    page.cores.edit_cell('position', key, 2, 'Draft donor')
    page.btn_revert.click()
    assert page.holder.d['positions'][key]['donor_override'] == 'Saved donor'
    page.flush_draft()
    again = RegionsPage()
    again.set_context(page.ctx)
    assert again.holder.d['positions'][key]['donor_override'] == 'Saved donor'
    again.shutdown()
    page.shutdown()


@pytest.mark.parametrize('value', ['x1-y01', 'sample'])
def test_c3_equivalent_number_keeps_pending_transform(app, env, monkeypatch, value):
    import copy
    page = _c3_numbered(app, env, monkeypatch)
    cy, cx = _centre(1, 1)
    page.ctl.click(cy, cx)
    _drag(page, (cy, cx), (cy + 10, cx + 10))
    table = page.cores.table
    row = next(i for i, r in enumerate(table._rows) if r['position'] == 'X1-Y01')
    if value == 'sample':
        value = table._rows[row]['sample']
    before, revision = copy.deepcopy(page.holder.d), page.holder.revision
    _c3_click_edit(app, page, row, 1, value)
    assert page.ctl.transform is not None
    assert page.holder.revision == revision and page.holder.d == before
    page.shutdown()


def test_c3_search_replacement_and_no_results_use_current_filter(app, env, monkeypatch):
    from block01.qt.QtTest import QTest
    page = _c3_numbered(app, env, monkeypatch)
    table = page.cores.table
    first, second = table._rows[:2]
    table.find.setFocus()
    QTest.keyClicks(table.find, first['position'])
    assert page.selected_core() == D.holder_of(page.holder.d, first['id'])
    table.find.selectAll()
    QApplication.clipboard().setText(second['position'])
    QTest.keyClick(table.find, QtCore.Qt.Key_V, QtCore.Qt.ControlModifier)
    assert page.selected_core() == D.holder_of(page.holder.d, second['id'])
    jumps = len(page.jumps)
    QTest.keyClicks(table.find, 'no-match')
    assert len(page.jumps) == jumps
    page.refresh()
    page.btn_undo.click()
    page.btn_redo.click()
    assert len(page.jumps) == jumps
    page.shutdown()


def test_c3_refresh_selection_after_exchange_and_custom_undo(app, env, monkeypatch):
    from block01.qt.QtCore import QTimer
    page = _c3_numbered(app, env, monkeypatch)
    table = page.cores.table
    first = next(i for i, r in enumerate(table._rows) if r['position'] == 'X1-Y01')
    uid = D.holder_of(page.holder.d, table._rows[first]['id'])
    def exchange():
        box = app.activeModalWidget()
        next(b for b in box.buttons() if b.text() == 'Exchange').click()
    QTimer.singleShot(50, exchange)
    _c3_click_edit(app, page, first, 1, 'X1-Y02')
    jumps = len(page.jumps)
    page.btn_undo.click()
    key = page.holder.d['cores'][uid]['position_key']
    assert page.selected_core() == uid and table._rows[table.table.currentRow()]['id'] == key
    assert len(page.jumps) == jumps
    page.btn_redo.click()
    key = page.holder.d['cores'][uid]['position_key']
    assert table._rows[table.table.currentRow()]['id'] == key
    _c3_click_edit(app, page, table.table.currentRow(), 1, 'custom-1')
    page.btn_undo.click()
    assert page.selected_core() == uid and table._rows[table.table.currentRow()]['id'] == key
    table.find.setText('no match')
    jumps = len(page.jumps)
    page.refresh()
    assert table.find.text() == 'no match' and table.table.currentRow() == -1
    assert len(page.jumps) == jumps
    page.shutdown()


def test_c3_keyboard_run_follows_current_row(app, env, monkeypatch):
    from block01.qt.QtTest import QTest
    from block01.ui.regions.page import RegionsPage
    from block01.ui.tma.draft import DraftHolder
    import test_regions_r1 as r1
    study, document = r1._finished()
    D.set_session(document, 'full', '', '')
    page = RegionsPage()
    page.set_context(dict(shape=r1.SHAPE, full_wsi=True, workspace_id='full', channel_names=['DAPI']))
    page.holder = DraftHolder(document)
    page.cores.study = study
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.resize(1700, 1050)
    page.jumps = []
    page.jump_box = page.jumps.append
    page.refresh()
    page.show()
    app.processEvents()
    table = page.cores.table
    grid = table.table
    rows = [next(i for i, r in enumerate(table._rows) if r['position'] == f'X1-Y0{n}')
            for n in (1, 2, 3)]
    keys = [table._rows[i]['id'] for i in rows]
    before = [page.holder.d['positions'][key]['run'] for key in keys]
    page.activateWindow()
    grid.scrollToItem(grid.item(rows[0], 1))
    app.processEvents()
    QTest.mouseClick(grid.viewport(), QtCore.Qt.LeftButton,
                     pos=grid.visualItemRect(grid.item(rows[0], 1)).center())
    grid.setFocus()
    jumps = len(page.jumps)
    QTest.keyClick(grid, QtCore.Qt.Key_Left)
    QTest.qWait(40)
    assert grid.currentColumn() == 0
    for row in rows[1:]:
        QTest.keyClick(grid, QtCore.Qt.Key_Down)
        QTest.qWait(40)
        assert grid.currentRow() == row
        assert grid.currentColumn() == 0
        assert [i.row() for i in grid.selectionModel().selectedRows()] == [row]
        assert grid.item(row, 0).flags() & QtCore.Qt.ItemIsUserCheckable
        assert grid.item(row, 0).flags() & QtCore.Qt.ItemIsEnabled
        assert page.selected_core() == D.holder_of(page.holder.d, table._rows[row]['id'])
        QTest.keyClick(grid, QtCore.Qt.Key_Space)
        QTest.qWait(40)
        assert grid.currentRow() == row
    assert [page.holder.d['positions'][key]['run'] for key in keys] == [before[0], not before[1], not before[2]]
    assert len(page.jumps) == jumps
    page.shutdown()
