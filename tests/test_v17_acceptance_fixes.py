"""The fixes of the V17 F/G acceptance (user ruling 2026-12-24): no `Load
ROIs` row, Step0.5's ROI blocks at the right end, Hide / Show without a camera
move, a black picture that still zooms and drags, the nucleus weight's number,
patch names from the highest one there is, and Step2 with every Shown ROI."""
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")
pytest.importorskip("pyqtgraph")

from block01.qt import QtCore, QtGui, QtWidgets  # noqa: E402
from block01.qt.QtCore import Qt  # noqa: E402

import test_step3_viewer as viewer  # noqa: E402
from test_v17_multiroi_regions import BOXES, _set_rois  # noqa: E402
from test_v17_workspace_patches import _load_plan, _workspace, window  # noqa: E402,F401

REGIONS = "regions"
CENTRES = [((b[2] + b[3]) / 2, (b[0] + b[1]) / 2) for b in BOXES]
SLIDE = viewer.vm.SLIDE


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def rig(app, tmp_path, monkeypatch):
    """The main window with three ROIs on a synthetic pyramid, a Step2 input
    of the first one, and the Tissue Navigator open."""
    from block01.core import tile_tissue
    from block01.ui.main_window import MainWindow
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount
    made = viewer._rig(app, tmp_path, monkeypatch)
    w = made.w
    ws = tmp_path / "project" / "rois" / "ws"
    ws.mkdir(parents=True)
    (tmp_path / "project" / "project_manifest.json").write_text('{"project_schema_version": 1}')
    (ws / "roi_manifest.json").write_text("{}")
    w.step0_output["roi_dir"] = str(ws)
    w._roi_slide_id = "synthetic"
    _set_rois(w, BOXES)
    monkeypatch.setattr(w, "_regions_context", lambda: dict(
        MainWindow._regions_context(w), slide_id="slide_synthetic", shape=(SLIDE,) * 2, channel_names=["DAPI"]))
    monkeypatch.setattr(w, "_regions_refused", lambda text: pytest.fail(text))
    # Step2's picture never draws on the CPU; its stack and camera are real here
    monkeypatch.setattr(Step1WholeSlideMount, "_start_gpu_backend", lambda self, _s, real=Step1WholeSlideMount._start_gpu_backend:
                        True if self._camera_reason == "step2" else real(self, _s))
    run = tmp_path / "fuse_run"
    run.mkdir()
    (run / "roi_config.json").write_text(json.dumps([{"bbox_fullres": BOXES[0], "polygon_fullres": None}]))
    monkeypatch.setattr(tile_tissue, "fused_region",
                        lambda _p: (tuple(BOXES[0]), w.loader.filepath, w._step2_viewer.nucleus()))
    w._step2._zarr_path = str(run / "fused.zarr")
    w.resize(1500, 900)
    w.show()
    w._show_tissue_navigator()
    made.nav = w._step0._tissue_navigator_popup.overview
    yield made
    w.close()
    viewer._pump(5)


def _enter(rig, step):
    w = rig.w
    if step == REGIONS:
        w._go_to_regions()
    elif step == 2:
        w._stack.setCurrentWidget(w._step2)
        w._set_step_active(2)
    else:
        viewer._enter(rig, step)
    viewer._pump(20)
    assert w._current_step == (w.REGIONS_STEP if step == REGIONS else step)


def _of(rig, step):
    """(viewer, ROI strip) of a step."""
    w = rig.w
    return {1: lambda: (w._step1_mount, w._roi_strip), 2: lambda: (w._step2_viewer.mount, w._step2_roi_strip),
            3: lambda: (w._step3_mount, w._step3_roi_strip),
            REGIONS: lambda: (w._regions_view.mount, w._regions_roi_strip)}[step]()


def _show_roi(strip, index, on):
    strip.visibility_changed.emit(index, on)
    viewer._pump(8)


def _target(mount):
    """The widget the mouse reaches in the middle of the picture."""
    point = mount.host.rect().center()
    target = mount.host.childAt(point)
    assert target is not None and target is not mount._black_cover
    return target, target.mapFrom(mount.host, point)


def _wheel(mount, notches=1):
    target, at = _target(mount)
    for _ in range(notches):
        QtWidgets.QApplication.sendEvent(target, QtGui.QWheelEvent(
            QtCore.QPointF(at), QtCore.QPointF(target.mapToGlobal(at)), QtCore.QPoint(0, 0), QtCore.QPoint(0, 120),
            Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False))
    viewer._pump(5)


def _drag(mount, dx, dy):
    target, start = _target(mount)
    kinds = [(QtCore.QEvent.MouseButtonPress, 0, Qt.LeftButton, Qt.LeftButton)] + [
        (QtCore.QEvent.MouseMove, k / 4, Qt.NoButton, Qt.LeftButton) for k in range(1, 5)] + [
        (QtCore.QEvent.MouseButtonRelease, 1, Qt.LeftButton, Qt.NoButton)]
    for kind, part, button, buttons in kinds:
        at = QtCore.QPointF(start.x() + dx * part, start.y() + dy * part)
        QtWidgets.QApplication.sendEvent(target, QtGui.QMouseEvent(
            kind, at, QtCore.QPointF(target.mapToGlobal(at.toPoint())), button, buttons, Qt.NoModifier))
        viewer._pump(1)
    viewer._pump(5)


def _all_black(mount):
    """The black cover lies over the whole viewer, above everything in it
    (its pixels: `test_the_cover_is_opaque_black`)."""
    cover = mount._black_cover
    return (cover is not None and cover.isVisible() and cover.geometry() == mount.host.rect()
            and [c for c in mount.host.children() if c.isWidgetType()][-1] is cover)


# ── 1, 2: the Navigator's row, the blocks' place ─────────────────────────

def test_the_preview_keeps_its_size_in_every_mode(rig):
    nav = rig.nav
    _enter(rig, 0)                                                 # where both modes may be used
    assert not any("Load ROIs" in b.text() for b in nav.findChildren(QtWidgets.QPushButton))
    sizes = []
    for mode in (None, "roi", "patch", None):
        nav._set_mode(mode)
        assert nav._mode == mode
        viewer._pump(5)
        sizes.append((nav.gview.width(), nav.gview.height()))
    assert len(set(sizes)) == 1


def test_the_blocks_are_the_last_thing_in_the_row(rig):
    w = rig.w
    for row, strip in ((w._regions.tools_row, w._regions_roi_strip), (w._step2.tools_row, w._step2_roi_strip)):
        assert row.itemAt(row.count() - 1).widget() is strip and row.stretch(row.count() - 1) == 0
    _enter(rig, REGIONS)
    strip = w._regions_roi_strip
    assert strip.mapTo(w, QtCore.QPoint(0, 0)).x() > w._regions.btn_redo.mapTo(w, QtCore.QPoint(0, 0)).x()


# ── 3: Hide and Show move nothing ────────────────────────────────────────

@pytest.mark.parametrize("step", [1, 2, 3, REGIONS])
def test_hide_and_show_keep_the_picture_where_it_is(rig, step):
    w = rig.w
    _enter(rig, step)
    mount, strip = _of(rig, step)
    strip.buttons[1].click()                                       # a left click still moves
    assert w._active_roi is w._rois[1]
    assert mount.current_camera()[:2] == pytest.approx(CENTRES[1], abs=1)
    _wheel(mount)
    camera = mount.current_camera()
    _show_roi(strip, 1, False)                                     # the current one: on to the next
    assert w._active_roi is w._rois[2] and mount.current_camera() == pytest.approx(camera)
    _show_roi(strip, 1, True)
    _show_roi(strip, 0, False)
    assert w._active_roi is w._rois[2] and mount.current_camera() == pytest.approx(camera)
    strip.buttons[2].click()
    assert mount.current_camera()[:2] == pytest.approx(CENTRES[2], abs=1)


# ── 4: all hidden ────────────────────────────────────────────────────────

def test_the_cover_is_opaque_black(app):
    from block01.ui.step1_viewer_mount import _BlackCover
    host = QtWidgets.QWidget()
    host.setStyleSheet("background:white;")
    host.resize(90, 60)
    cover = _BlackCover(host)
    QtWidgets.QLabel("status", host)                               # built later: still under it
    host.resize(120, 80)
    host.show()
    viewer._pump(3)
    image = host.grab().toImage()
    assert all(image.pixelColor(x, y).getRgb() == (0, 0, 0, 255)
               for y in range(image.height()) for x in range(image.width()))
    assert cover.testAttribute(Qt.WA_TransparentForMouseEvents)
    host.close()


@pytest.mark.parametrize("count", [1, 3])
@pytest.mark.parametrize("step", [1, 2, 3, REGIONS])
def test_the_black_picture_still_zooms_and_drags(rig, step, count):
    w = rig.w
    _set_rois(w, BOXES[:count])
    _enter(rig, step)
    mount, strip = _of(rig, step)
    stack = mount.host.stack
    camera, rect = mount.current_camera(), rig.nav._current_view_full
    for i in range(count):
        _show_roi(strip, i, False)
    assert w._active_roi is None and mount.paused and mount.host.stack is stack
    assert _all_black(mount) and mount.current_camera() == pytest.approx(camera)
    reads = {k: sum(len(r.reads) for r in v) for k, v in rig.raws.items()}
    _wheel(mount, 3)
    zoomed, rect2 = mount.current_camera(), rig.nav._current_view_full
    assert zoomed[2] > camera[2] * 1.05
    _drag(mount, 60, 30)
    dragged, rect3 = mount.current_camera(), rig.nav._current_view_full
    assert dragged[0] < zoomed[0] - 1 and dragged[1] < zoomed[1] - 1 and dragged[2] == pytest.approx(zoomed[2])
    if step == 2:                                                  # Step2 never owns the rectangle
        assert rect == rect2 == rect3
    else:
        assert rect2 != rect and rect3 != rect2 and rect3 == pytest.approx(mount.view_rect_l0())
    assert {k: sum(len(r.reads) for r in v) for k, v in rig.raws.items()} == reads, "a black viewer read"
    assert _all_black(mount)
    _show_roi(strip, count - 1, True)
    assert mount.host.isVisible() and not mount._black_cover.isVisible() and not mount.paused
    assert mount.host.stack is stack and mount.current_camera() == pytest.approx(dragged)


def test_no_regions_tool_works_on_the_black_picture(rig):
    w = rig.w
    _enter(rig, REGIONS)
    mount, strip = _of(rig, REGIONS)
    page, host = w._regions, w._regions_view
    page._set_tool("select_rect")
    for i in range(3):
        _show_roi(strip, i, False)
    camera = mount.current_camera()
    asked = []
    page.ctl.context = lambda *a: asked.append(a)
    _drag(mount, 50, 0)
    host._right_click(10, 10)
    assert mount.current_camera()[0] < camera[0] - 1 and host.overlay.marquee is None and not asked
    _show_roi(strip, 0, True)
    assert host.overlay.controller is page.ctl
    camera = mount.current_camera()
    _drag(mount, 50, 0)                                            # the tool again, not the view
    assert mount.current_camera() == pytest.approx(camera)
    host._right_click(10, 10)
    assert len(asked) == 1


def test_the_black_camera_is_the_shared_one_and_a_left_step_is_silent(rig):
    w = rig.w
    _enter(rig, 3)
    _enter(rig, 1)
    m1, m3 = w._step1_mount, w._step3_mount
    for i in range(3):
        _show_roi(w._roi_strip, i, False)
    _wheel(m1, 2)
    moved = m1.current_camera()
    _enter(rig, 3)                                                 # black there too, at the same place
    assert _all_black(m3) and m3.current_camera() == pytest.approx(moved, rel=1e-6)
    rect = rig.nav._current_view_full
    m1.host.stack.view.view_box.setRange(xRange=(0, 100), yRange=(0, 100), padding=0)
    viewer._pump(5)
    assert rig.nav._current_view_full == rect                      # Step1, left while black, says nothing
    _show_roi(w._step3_roi_strip, 1, True)                         # shown from another step
    assert not m3.paused and m3.current_camera() == pytest.approx(moved, rel=1e-6)
    _enter(rig, 1)
    assert not m1._black_cover.isVisible() and not m1.paused
    assert m1.current_camera() == pytest.approx(moved, rel=1e-6)


def test_a_viewer_opened_by_a_show_opens_where_the_user_was(rig):
    w = rig.w
    _enter(rig, 1)
    w._roi_strip.buttons[1].click()
    _wheel(w._step1_mount, 2)
    camera = w._step1_mount.current_camera()
    for i in range(3):
        _show_roi(w._roi_strip, i, False)
    for step in (3, REGIONS):
        _enter(rig, step)
        mount, strip = _of(rig, step)
        assert mount.host.stack is None and not mount.host.isVisible()     # plain black
        _show_roi(strip, 0, True)
        assert mount.host.stack is not None and mount.current_camera() == pytest.approx(camera, rel=1e-6)
        _show_roi(strip, 0, False)


def test_resizing_the_black_picture_keeps_the_magnification(rig):
    w = rig.w
    _enter(rig, 1)
    for i in range(3):
        _show_roi(w._roi_strip, i, False)
    camera = w._step1_mount.current_camera()
    w.resize(1250, 760)
    viewer._pump(10)
    assert _all_black(w._step1_mount) and w._step1_mount.current_camera() == pytest.approx(camera)


# ── 5: the nucleus weight ────────────────────────────────────────────────

@pytest.mark.parametrize("style", QtWidgets.QStyleFactory.keys())
def test_the_read_only_weight_shows_its_number(app, style):
    from block01.ui.widgets.channel_dock import global_dock as GD
    from block01.ui.widgets.channel_dock import template
    before = app.style().objectName()
    app.setStyle(style)
    try:
        row = next(c for c in vars(GD).values() if isinstance(c, type) and hasattr(c, "set_weight_editable"))("DAPI")
        row.set_step(GD.STEP1)
        row.set_weight(1.0)
        row.resize(400, 24)
        row.show()
        for editable in (False, True, False):
            row.set_weight_editable(editable)
            viewer._pump(3)
            edit = row.spin.lineEdit()
            if editable:
                assert row.spin.styleSheet() == template.ACCESSORY_SPINBOX_QSS
                assert row.spin.buttonSymbols() == QtWidgets.QDoubleSpinBox.UpDownArrows and not row.spin.isReadOnly()
                continue
            assert edit.text().replace(",", ".") == "1.00" and edit.width() >= edit.fontMetrics().horizontalAdvance("1.00") + 4
            assert row.spin.isReadOnly() and row.spin.buttonSymbols() == QtWidgets.QDoubleSpinBox.NoButtons
            assert row.spin.alignment() & Qt.AlignHCenter
        row.close()
    finally:
        app.setStyle(before)


# ── 6: patch names ───────────────────────────────────────────────────────

def test_a_loaded_plan_names_the_patch_it_renamed(window, monkeypatch):
    _workspace(window)
    window._step0.overview._patches = [{"coords": (1, 5, 1, 5), "id": 9, "name": "P1"}]
    told = _load_plan(window, monkeypatch, [{"id": 4, "name": "P1", "bbox": [61, 65, 1, 5]}], [], "both")
    assert window._on_load_preseg_plan() is True
    assert "Renamed to stay unique: P1 → P4." in told[0]


def _names(panel):
    return [panel.patch_name(i) for i in range(len(panel._patches))]


def test_a_new_patch_is_named_after_the_highest_there_is(rig):
    nav = rig.nav
    nav.set_rois_and_patches([], [])
    spots = [(x, x + 40, 0, 40) for x in range(0, 400, 50)]
    nav.add_patch_rects(spots[:4])
    assert _names(nav) == ["P1", "P2", "P3", "P4"]
    ids = [p["id"] for p in nav._patches]
    nav._remove_patch(1)
    nav.add_patch_rects(spots[4:5])
    assert _names(nav) == ["P1", "P3", "P4", "P5"]
    nav.remove_patches(range(4))
    nav.add_patch_rects(spots[:3])
    assert _names(nav) == ["P1", "P2", "P3"]
    assert min(p["id"] for p in nav._patches) > max(ids)           # the ids go on
    assert nav.rename_patch(2, "P3 edge") and nav.rename_patch(0, "edge")
    nav.add_patch_rects(spots[5:6])
    assert _names(nav) == ["edge", "P2", "P3 edge", "P3"]


# ── 8: Step2 ─────────────────────────────────────────────────────────────

def _square(box, name):
    y0, y1, x0, x1 = box
    return {"id": name, "polygon": [[x0 + 50, y0 + 50], [x0 + 90, y0 + 50], [x0 + 90, y0 + 90], [x0 + 50, y0 + 90]]}


@pytest.fixture
def step2(rig, monkeypatch):
    """Step2 on screen; the last Regions Save has a core in each ROI and one
    exclusion."""
    from block01.core.regions import display as RD
    w = rig.w
    monkeypatch.setattr(w, "_regions_files_present", lambda: True)
    monkeypatch.setattr(w, "_regions_ids", lambda: (str(w.step0_output["roi_dir"]), w.loader.filepath, "slide"))
    monkeypatch.setattr(w, "_compute_step1_core_items", lambda _pd, _sid, parents: [
        [dict(_square(p["bbox_fullres"], f"c{i}#0"), color=RD.YELLOW)] for i, p in enumerate(parents)])
    monkeypatch.setattr(w, "_saved_exclusion_items", lambda: [dict(_square(BOXES[0], "x"), color="#e040fb")])
    w._step1_cores_held = None
    page = w._step2
    page._full_h, page._full_w = BOXES[0][1] - BOXES[0][0], BOXES[0][3] - BOXES[0][2]
    page._ov_h, page._ov_w, page._ov_ds, page._ov_origin = 75, 75, 8, (BOXES[0][0], BOXES[0][2])
    page._rows_spin.setValue(2)
    page._cols_spin.setValue(2)
    _enter(rig, 2)
    page._draw_tile_grid()
    page.refresh_core_outlines()
    return rig


def _drawn(w):
    v = w._step2_viewer
    cores = [str(i["id"]) for i in v.cores.overlay.items]
    return cores, sorted(i["clip"][0][0] for i in v.exclusions.overlay.items), len(v.grid.items)


def test_step2_draws_every_shown_roi(step2):
    w = step2.w
    v, strip = w._step2_viewer, w._step2_roi_strip
    assert v.shown() and strip.isVisible() and len(strip.buttons) == 3
    stack = v.mount.host.stack
    assert [r["name"] for r in stack.provider._roi_sources] == ["A", "B", "C"]
    assert v.mount._raw_texture_bytes == 256 * 1024 * 1024
    assert _drawn(w) == (["c0#0", "c1#0", "c2#0"], [100, 300, 900], 4)
    page = w._step2
    assert not page._cores_preview                                 # a grid run: the grid is drawn
    before = (page._zarr_path, page.draft(), len(page._tile_rects), page._cores_preview)
    strip.buttons[1].click()                                       # another ROI: the picture goes there
    viewer._pump(5)
    assert w._active_roi is w._rois[1] and v.shown() and v.mount.host.stack is stack
    assert v.mount.current_camera()[:2] == pytest.approx(CENTRES[1], abs=1)
    page.refresh_core_outlines()
    assert _drawn(w) == (["c0#0", "c1#0", "c2#0"], [100, 300, 900], 4)
    assert (page._zarr_path, page.draft(), len(page._tile_rects), page._cores_preview) == before
    assert [i["id"] for i in page._core_items()] == ["c0#0"]       # the input's own, whichever is current
    _show_roi(strip, 1, False)
    assert [s["visible"] for s in v.mount.viewer.roi_sources()] == [True, False, True]
    assert _drawn(w) == (["c0#0", "c2#0"], [100, 300], 4) and v.mount.host.stack is stack
    for other in (w._roi_strip, w._step3_roi_strip, w._regions_roi_strip, w._step0._roi_strip):
        assert other._shown == [True, False, True]                 # one state
    clicked = []
    page._on_tile_clicked = lambda r, c: clicked.append((r, c))
    at = (BOXES[0][0] + 10, BOXES[0][2] + 10)
    assert v.grid.controller._tile_at(*at) == (0, 0)
    _show_roi(strip, 0, False)                                     # the input's: its grid goes with it
    assert _drawn(w) == (["c2#0"], [300], 0) and v.grid.controller._tile_at(*at) is None
    assert page._zarr_path == before[0] and w._enabled_step2_rois(w._rois) == w._rois


def test_step2_keeps_the_other_rois_cores_while_a_joint_run_is_on(step2):
    w = step2.w
    page = w._step2

    def snap(box, uid):
        shape = _square(box, uid)["polygon"]
        return {"display_cores": [{"uid": uid, "polygons": [shape], "run": True}],
                "exclusions": [{"uid": uid, "polygon": shape, "reasons": ["blur"]}]}
    snaps = [snap(b, f"frozen{i}") for i, b in enumerate(BOXES)]
    page._run_core_snapshot = snaps[0]
    page._run_roi_snapshots = [(dict(w._rois[i]), snaps[i]) for i in (0, 1)]    # the third ran by grid
    page._run_active = True
    page._run_progress = {"rois": [("A", "cores"), ("B", "cores"), ("C", "grid")], "grid": (2, 2), "state": {}}
    try:
        page.refresh_core_outlines()
        cores, _clips, _n = _drawn(w)
        assert cores == ["frozen0#0", "frozen1#0", "c2#0"]
        assert sorted(i["id"] for i in w._step2_viewer.exclusions.overlay.items) == [
            "exclusion:frozen0", "exclusion:frozen1", "x"]
    finally:
        page._run_active, page._run_progress = False, None
    page.refresh_core_outlines()
    assert _drawn(w)[0] == ["c0#0", "c1#0", "c2#0"]


def test_step2_blocks_are_locked_with_the_others(step2, monkeypatch):
    w = step2.w
    strips = (w._step0._roi_strip, w._regions_roi_strip, w._roi_strip, w._step2_roi_strip, w._step3_roi_strip)
    monkeypatch.setattr(w, "_busy_reason", lambda: "busy")
    w._refresh_roi_lock()
    assert not any(s.isEnabled() for s in strips)
    monkeypatch.setattr(w, "_busy_reason", lambda: w.STEP2_RUNNING)    # a Step2 run alone locks none
    w._refresh_roi_lock()
    assert all(s.isEnabled() for s in strips)


def test_step2_entered_with_every_roi_hidden_is_black_until_one_is_shown(rig):
    w = rig.w
    for i in range(3):
        _show_roi(w._roi_strip, i, False)
    _enter(rig, 2)
    v, page = w._step2_viewer, w._step2
    assert v.mount.host.stack is None and v.notice.isVisible() and not page.overview_widget().isVisible()
    _show_roi(w._step2_roi_strip, 2, True)
    assert v.shown() and not v.notice.isVisible() and not v.mount.paused
    assert not page.overview_widget().isVisible()


def test_step2_without_a_gpu_shows_the_overview_with_its_roi(rig, monkeypatch):
    w = rig.w
    v, page = w._step2_viewer, w._step2
    real = v._build()
    monkeypatch.setattr(real, "_start_gpu_backend", lambda _s: False)
    _enter(rig, 2)
    assert v.refused_key is not None and page.overview_widget().isVisible()
    _show_roi(w._step2_roi_strip, 1, False)
    assert page.overview_widget().isVisible()
    _show_roi(w._step2_roi_strip, 0, False)                        # the input's own
    assert v.notice.isVisible() and not page.overview_widget().isVisible()
    _show_roi(w._step2_roi_strip, 0, True)
    assert not v.notice.isVisible() and page.overview_widget().isVisible()


def test_step2_with_an_old_viewer_core_shows_the_current_roi(step2):
    w = step2.w
    v, strip = w._step2_viewer, w._step2_roi_strip
    provider = v.mount.host.stack.provider
    del provider._roi_sources, provider._roi_tables                # as `_start_gpu_backend` does
    v.mount.viewer._token = provider.source_identity()
    v.mount.viewer._single_roi_fallback = True
    w._step2.refresh_core_outlines()
    assert _drawn(w)[0] == ["c0#0"]
    v.mount.source_changed = lambda _why: v.mount.viewer.open("DAPI", single_roi=True)   # its rebuild, without a GPU
    strip.buttons[1].click()
    viewer._pump(5)
    assert v.shown() and v.mount.host.stack.provider.source_table._roi_name == "B"
    assert _drawn(w)[0] == ["c1#0"]
