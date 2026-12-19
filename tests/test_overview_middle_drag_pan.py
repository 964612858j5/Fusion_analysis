"""The middle button pans the Tissue Preview, in every mode.

The thumbnail is a map you have to be able to move under a zoom, and the
left button is spoken for everywhere: it draws rectangles in patch mode,
adds vertices in ROI mode, navigates with no tool out, and edits the
selected rectangle in the adjust state. The middle button is the one gesture
that means the same thing in all four, so it is the one that pans.

Pinned here because it is a cross-cutting gesture: every branch of the event
filter has to let it through, and none of them may let it also draw, also
navigate or also edit.

The gesture belongs to the VIEWPORT -- `OverviewPanel.eventFilter` on
`gview.viewport()` -- and the choice is measured rather than assumed. A
four-move middle drag delivered to the window in the real assembled
hierarchy reaches the viewport as press=1, move=4, release=1, while every
other object on the path (the window, the graphics view, the panel, the
scene) sees at most the press. pyqtgraph's `GraphicsScene` built a drag
event for only two of those four moves, which is the stutter; on the user's
machine, for the Tissue Navigator popup, it built none and the middle button
did nothing at all.

So the tests below pin the entry point itself, not just the outcome: that
the viewport receives the whole sequence, that each move pans exactly once,
and that the picture follows the cursor 1:1 rather than at some multiple of
it. `OverviewPanel` is one class with two instances -- the page's own
thumbnail and the popup's -- so there is one implementation to test, and the
last section drives both of them through a real window to say so.
"""


import os


import pytest


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


pytest.importorskip("block01.qt")


from block01.qt import QtCore, QtGui, QtTest, QtWidgets  # noqa: E402


from block01.qt.QtCore import Qt  # noqa: E402


from block01.ui.step0 import overview_panel as ovp  # noqa: E402


from test_step0_background_correction_tab import app  # noqa: E402,F401


SLIDE_H, SLIDE_W = 8000, 6000


DS = 10


P1 = (1000, 2000, 1000, 2000)      # overview x=100 y=100 w=100 h=100


class _Loader:
    shape = (SLIDE_H, SLIDE_W)
    ch_map = {"DAPI": 0}

    def channel_names(self):
        return ["DAPI"]

    def read_channel(self, *_a, **_kw):
        import numpy as np
        return np.zeros((SLIDE_H // DS, SLIDE_W // DS), "float32")


def _panel(mode=None, *, zoomed=True):
    panel = ovp.OverviewPanel(_Loader(), "DAPI", lazy=True)
    panel.ds = DS
    panel.ov_h, panel.ov_w = SLIDE_H // DS, SLIDE_W // DS
    panel.full_h, panel.full_w = SLIDE_H, SLIDE_W
    panel.resize(500, 500)
    panel.show()
    QtTest.QTest.qWaitForWindowExposed(panel)
    if zoomed:
        # Zoomed IN, which is the only state in which panning means
        # anything -- and the state the complaint was made from.
        panel.vb.setRange(QtCore.QRectF(100, 100, 200, 200), padding=0)
    else:
        panel.vb.setRange(
            QtCore.QRectF(0, 0, panel.ov_w, panel.ov_h), padding=0)
    QtTest.QTest.qWait(20)
    panel._set_mode(mode)
    return panel


def _send(panel, kind, pos, button=Qt.LeftButton, buttons=None,
          mods=Qt.NoModifier):
    ev = QtGui.QMouseEvent(
        kind, QtCore.QPointF(pos), button,
        buttons if buttons is not None else button, mods)
    QtWidgets.QApplication.instance().sendEvent(panel.gview.viewport(), ev)


def _middle_drag(panel, dx, dy, steps=4, start=(250, 250)):
    """Press the middle button and move by `(dx, dy)` viewport pixels."""
    p0 = QtCore.QPoint(*start)
    _send(panel, QtCore.QEvent.MouseButtonPress, p0, button=Qt.MiddleButton)
    for i in range(1, steps + 1):
        _send(panel, QtCore.QEvent.MouseMove,
              QtCore.QPoint(p0.x() + dx * i // steps,
                            p0.y() + dy * i // steps),
              button=Qt.NoButton, buttons=Qt.MiddleButton)
    _send(panel, QtCore.QEvent.MouseButtonRelease,
          QtCore.QPoint(p0.x() + dx, p0.y() + dy),
          button=Qt.MiddleButton, buttons=Qt.NoButton)


def _range(panel):
    (x0, x1), (y0, y1) = panel.vb.viewRange()
    return (x0, x1, y0, y1)


def _viewport_pos(panel, r, c):
    scene = panel.vb.mapViewToScene(QtCore.QPointF(float(c), float(r)))
    p = panel.gview.mapFromScene(scene)
    return QtCore.QPoint(int(round(p.x())), int(round(p.y())))


@pytest.mark.parametrize("mode", [None, "patch", "roi"])
def test_a_middle_drag_pans_the_thumbnail(app, mode):
    panel = _panel(mode)
    before = _range(panel)

    _middle_drag(panel, -60, -40)

    after = _range(panel)
    assert after != before, f"mode {mode!r}: the thumbnail did not move"
    # Dragging the mouse LEFT moves the content left, i.e. the view moves
    # RIGHT: the thumbnail follows the hand, as a map does.
    assert after[0] > before[0] and after[2] > before[2]
    # A pan is a translation: the magnification is untouched.
    assert (after[1] - after[0]) == pytest.approx(before[1] - before[0])
    assert (after[3] - after[2]) == pytest.approx(before[3] - before[2])


@pytest.mark.parametrize("mode", [None, "patch", "roi"])
def test_a_middle_drag_pans_while_a_patch_is_being_adjusted(app, mode):
    """The adjust state owns the mouse -- a press on it edits the rectangle
    and a press off it ends the state -- but panning is not an edit, so the
    middle button still moves the map and the patch stays selected."""
    panel = _panel(mode)
    panel.add_patch_rect(*P1)
    panel._select_patch_artist(0)
    assert panel.is_adjusting_patch() is True
    before = _range(panel)
    rect_before = tuple(panel._patches[0]["coords"])

    _middle_drag(panel, -50, -30)

    assert _range(panel) != before
    assert panel.is_adjusting_patch() is True, "panning ended the adjustment"
    assert tuple(panel._patches[0]["coords"]) == rect_before


def test_a_middle_drag_draws_no_patch(app):
    panel = _panel("patch")
    _middle_drag(panel, -60, -40)
    assert panel._patches == []
    assert not panel._temp.isVisible()


def test_a_middle_drag_adds_no_roi_vertex(app):
    panel = _panel("roi")
    _middle_drag(panel, -60, -40)
    assert panel._cur_pts == []


def test_a_middle_drag_does_not_navigate(app):
    """With no tool out a left CLICK navigates. A middle drag must not."""
    panel = _panel(None)
    seen = []
    panel.navigate_requested.connect(lambda y, x: seen.append((y, x)))

    _middle_drag(panel, -60, -40)

    assert seen == []


def test_a_middle_drag_does_not_select_a_patch(app):
    """The border and the label are the patch's own furniture, so a LEFT
    click there enters the adjust state. A middle drag over the same pixels
    must not."""
    panel = _panel(None)
    panel.add_patch_rect(*P1)
    start = _viewport_pos(panel, 100, 100)      # P1's top-left corner

    _middle_drag(panel, 40, 40, start=(start.x(), start.y()))

    assert panel.is_adjusting_patch() is False


def test_the_pan_stops_at_the_release(app):
    panel = _panel(None)
    _middle_drag(panel, -40, -40)

    after_release = _range(panel)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(400, 400),
          button=Qt.NoButton, buttons=Qt.NoButton)
    assert _range(panel) == after_release


def test_a_move_with_no_middle_press_pans_nothing(app):
    """A stray move with the middle button held but no press seen (the
    press went to another widget) must not jump the map."""
    panel = _panel(None)
    before = _range(panel)

    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(300, 300),
          button=Qt.NoButton, buttons=Qt.MiddleButton)

    assert _range(panel) == before


from block01.ui.step0 import step0_page as sp            # noqa: E402


from test_step0_tissue_preview import _LowresLoader, _Tab  # noqa: E402


def _give_slide(panel, loader):
    """The geometry a loaded panel has: the slide, the downsample, and the
    thumbnail's own size in overview pixels."""
    panel.loader = loader
    panel.full_h, panel.full_w = loader.shape
    panel.ds = DS
    panel.ov_h = panel.full_h // DS
    panel.ov_w = panel.full_w // DS


def _loaded_page():
    page = sp.Step0Page()
    page.loader = _LowresLoader()
    page.ome_path = "/fake/slide.ome.tif"
    page.patches = []
    page.nucleus_channel = "DAPI"
    page._rebuild_channel_list()
    page.current_channel = "CD3"
    page._explore_tab = _Tab()
    _give_slide(page.overview, page.loader)
    page._sync_step0_to_workbench()
    # The page's own thumbnail lives in a section the Background Correction
    # layout keeps hidden; a gesture cannot be delivered to a widget that is
    # not on screen, so this test shows it.
    page._roi_patch_section.setVisible(True)
    page.resize(1800, 1100)
    page.show()
    QtTest.QTest.qWaitForWindowExposed(page)
    return page


def _window_drag(panel, dx, dy, steps=4):
    """Deliver a middle drag over `panel`'s thumbnail to its WINDOW.

    The window is where the platform puts a mouse event; Qt then routes it
    to the child widget under the point and to that widget's filters. This
    is the flow the running application has and the direct-to-viewport
    helper above does not.
    """
    host = panel.window()
    handle = host.windowHandle()
    assert handle is not None, "the panel's window was never created"
    vp = panel.gview.viewport()
    p0 = vp.mapTo(host, QtCore.QPoint(vp.width() // 2, vp.height() // 2))
    app_ = QtWidgets.QApplication.instance()

    def deliver(kind, pos, button, buttons):
        ev = QtGui.QMouseEvent(
            kind, QtCore.QPointF(pos),
            QtCore.QPointF(host.mapToGlobal(pos)), button, buttons,
            Qt.NoModifier)
        app_.sendEvent(handle, ev)
        app_.processEvents()

    deliver(QtCore.QEvent.MouseButtonPress, p0, Qt.MiddleButton,
            Qt.MiddleButton)
    for i in range(1, steps + 1):
        deliver(QtCore.QEvent.MouseMove,
                p0 + QtCore.QPoint(dx * i // steps, dy * i // steps),
                Qt.NoButton, Qt.MiddleButton)
    deliver(QtCore.QEvent.MouseButtonRelease, p0 + QtCore.QPoint(dx, dy),
            Qt.MiddleButton, Qt.NoButton)


def _zoom_in(panel):
    """A pan only means something under a zoom -- and the zoom is what the
    user has when they reach for the middle button."""
    panel.vb.setRange(
        QtCore.QRectF(panel.ov_w * 0.25, panel.ov_h * 0.25,
                      panel.ov_w * 0.5, panel.ov_h * 0.5),
        padding=0)
    QtTest.QTest.qWait(20)


def test_the_pages_own_thumbnail_pans_in_the_real_hierarchy(app):
    page = _loaded_page()
    panel = page.overview
    _zoom_in(panel)
    before = _range(panel)

    _window_drag(panel, -60, -40)

    after = _range(panel)
    assert after != before, "the page's Tissue Preview did not move"
    assert after[0] > before[0] and after[2] > before[2]
    assert (after[1] - after[0]) == pytest.approx(before[1] - before[0])

    # ...and the viewport rectangle the full image keeps pushing at it is
    # an overlay, not a camera: it must not put the map back.
    panel.set_current_view_rect((100, 900, 100, 500))
    QtTest.QTest.qWait(20)
    assert _range(panel) == pytest.approx(after)
    page.hide()


def test_the_navigator_popups_thumbnail_pans_too(app):
    """The popup's OverviewPanel is a SECOND instance, in a window of its
    own -- and it is the one the user actually drags."""
    page = _loaded_page()
    popup = page._ensure_tissue_navigator()
    _give_slide(popup.overview, page.loader)
    popup.show()
    QtTest.QTest.qWaitForWindowExposed(popup)
    panel = popup.overview
    assert panel is not page.overview
    # Let the asynchronous initial overview and its first fit settle.
    QtTest.QTest.qWait(200)
    _zoom_in(panel)
    before = _range(panel)

    _window_drag(panel, -60, -40)

    after = _range(panel)
    assert after != before, "the Tissue Navigator's preview did not move"
    assert after[0] > before[0] and after[2] > before[2]

    panel.set_current_view_rect((100, 900, 100, 500))
    QtTest.QTest.qWait(20)
    assert _range(panel) == pytest.approx(after)
    popup.hide()
    page.hide()


def test_the_box_would_have_swallowed_the_drag_on_its_own(app):
    """Why the gesture cannot be left to pyqtgraph: `ViewBox.mouseDragEvent`
    accepts every button and then multiplies the translation by
    `mouseEnabled`, which this panel turns off so the left button can draw.
    A stock box therefore takes the middle drag and does nothing with it --
    silently, which is exactly what the running application did."""
    import pyqtgraph as pg

    panel = _panel(None)
    assert panel.vb.state["mouseEnabled"] == [False, False]
    assert isinstance(panel.vb, ovp._PanViewBox)
    # The base class, on the very same state, is the do-nothing.
    before = _range(panel)
    pg.ViewBox.mouseDragEvent(panel.vb, _StubDrag())
    assert _range(panel) == before


class _StubDrag:
    """The minimum of a pyqtgraph MouseDragEvent the base class reads."""

    def accept(self):
        pass

    def button(self):
        return Qt.MiddleButton

    def pos(self):
        from pyqtgraph.Point import Point
        return Point(60, 40)

    def lastPos(self):
        from pyqtgraph.Point import Point
        return Point(0, 0)


def _spy_on(obj):
    """Record the middle-button mouse events `obj` receives.

    Installed AFTER the panel's own filter, so it runs FIRST and sees the
    event whether or not the panel goes on to consume it.
    """
    seen = []

    class _Spy(QtCore.QObject):
        def eventFilter(self, _o, ev):
            t = ev.type()
            if t in (QtCore.QEvent.MouseButtonPress,
                     QtCore.QEvent.MouseButtonRelease,
                     QtCore.QEvent.MouseMove):
                try:
                    mid = (ev.button() == Qt.MiddleButton
                           or bool(ev.buttons() & Qt.MiddleButton))
                except RuntimeError:
                    mid = False
                if mid:
                    seen.append(t)
            return False

    spy = _Spy()
    obj.installEventFilter(spy)
    return seen, spy


def test_the_viewport_receives_the_whole_gesture():
    """One press, every move, one release -- all at the object that owns
    the pan. This is the measurement the design rests on."""
    panel = _panel()
    seen, spy = _spy_on(panel.gview.viewport())
    try:
        _middle_drag(panel, 60, 40, steps=4)
    finally:
        panel.gview.viewport().removeEventFilter(spy)
    assert seen.count(QtCore.QEvent.MouseButtonPress) == 1
    assert seen.count(QtCore.QEvent.MouseMove) == 4
    assert seen.count(QtCore.QEvent.MouseButtonRelease) == 1


def test_each_move_pans_exactly_once():
    """Four moves, four translations.

    The version this replaced went through pyqtgraph's scene, which built a
    drag event for two of the four and then double-counted each one. Both
    halves of that are wrong and only this assertion catches the first.
    """
    panel = _panel()
    calls = []
    orig = panel.vb.translateBy

    def counting(*a, **kw):
        calls.append((a, kw))
        return orig(*a, **kw)

    panel.vb.translateBy = counting
    try:
        _middle_drag(panel, 80, 40, steps=4)
    finally:
        panel.vb.translateBy = orig
    assert len(calls) == 4


def test_a_move_that_goes_nowhere_pans_nothing():
    """A move event at the same point is not a pan. Qt sends these, and a
    handler that translated by zero would still reset the target and emit a
    range change for a gesture that did not happen."""
    panel = _panel()
    p0 = QtCore.QPoint(250, 250)
    _send(panel, QtCore.QEvent.MouseButtonPress, p0, button=Qt.MiddleButton)
    calls = []
    orig = panel.vb.translateBy
    panel.vb.translateBy = lambda *a, **kw: (calls.append(1),
                                             orig(*a, **kw))[1]
    try:
        for _ in range(3):
            _send(panel, QtCore.QEvent.MouseMove, p0,
                  button=Qt.NoButton, buttons=Qt.MiddleButton)
    finally:
        panel.vb.translateBy = orig
    _send(panel, QtCore.QEvent.MouseButtonRelease, p0,
          button=Qt.MiddleButton, buttons=Qt.NoButton)
    assert calls == []


def test_the_picture_follows_the_cursor_one_to_one():
    """The slide point under the cursor at the press is under it at the
    release.

    This is what "drag the map" means, and it is the property the previous
    version got wrong: going through the scene it panned twice as far as the
    cursor moved, which is why the gesture felt like it was running away.
    """
    panel = _panel()
    start = QtCore.QPoint(250, 250)
    dx, dy = 60, 40
    grabbed = panel.vb.mapSceneToView(panel.gview.mapToScene(start))
    _middle_drag(panel, dx, dy, steps=4, start=(start.x(), start.y()))
    end = QtCore.QPoint(start.x() + dx, start.y() + dy)
    under_cursor = panel.vb.mapSceneToView(panel.gview.mapToScene(end))
    assert under_cursor.x() == pytest.approx(grabbed.x(), abs=0.5)
    assert under_cursor.y() == pytest.approx(grabbed.y(), abs=0.5)


def test_a_release_outside_the_thumbnail_still_ends_the_gesture():
    """Qt's implicit grab delivers the release here wherever the cursor is,
    and the gesture must not survive it: a later move with no button down
    would otherwise keep panning."""
    panel = _panel()
    p0 = QtCore.QPoint(250, 250)
    _send(panel, QtCore.QEvent.MouseButtonPress, p0, button=Qt.MiddleButton)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(300, 280),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    # Well outside the 500x500 widget.
    _send(panel, QtCore.QEvent.MouseButtonRelease, QtCore.QPoint(9000, 9000),
          button=Qt.MiddleButton, buttons=Qt.NoButton)
    assert panel._mid_pan_last is None
    settled = _range(panel)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(400, 400),
          button=Qt.NoButton, buttons=Qt.NoButton)
    assert _range(panel) == settled


def test_both_thumbnails_run_the_same_implementation():
    """The page's own and the popup's are two instances of ONE class, which
    is what makes "one gesture, not two copies" checkable rather than a
    claim about how the code looks."""
    page = _loaded_page()
    page._ensure_tissue_navigator()
    popup = page._tissue_navigator_popup
    assert popup is not None
    assert type(popup.overview) is type(page.overview)
    assert (type(popup.overview)._middle_pan_move
            is type(page.overview)._middle_pan_move)
    assert popup.overview is not page.overview


def test_the_viewbox_no_longer_takes_the_gesture():
    """The pan is owned in one place. If the ViewBox grew its own middle
    handler again there would be two, and they would both fire."""
    assert "mouseDragEvent" not in vars(ovp._PanViewBox)


@pytest.mark.parametrize("mode", [None, "patch", "roi"])
def test_a_middle_drag_pans_while_the_status_still_says_loading(app, mode):
    """"Loading" is a LABEL. Once there is a thumbnail on screen it is a map,
    and the wheel already treated it as one -- zoom worked in this state and
    the middle button did not, which is what said the picture was never the
    problem.

    Nothing has been left-clicked in this panel: the gesture may not need an
    activating click, because the left button is not free to give one (it
    draws, it navigates, it edits)."""
    panel = _panel(mode)
    before = _range(panel)

    _middle_drag(panel, -60, -40)

    assert _range(panel) != before, "the thumbnail did not move while loading"
    assert after_is_a_translation(before, _range(panel))


def after_is_a_translation(before, after):
    return ((after[1] - after[0]) == pytest.approx(before[1] - before[0])
            and (after[3] - after[2]) == pytest.approx(before[3] - before[2]))


def test_a_middle_drag_pans_immediately_after_a_patch_is_drawn(app):
    """Draw a rectangle with the left button and reach straight for the
    middle one. No intervening click of any kind."""
    panel = _panel("patch")
    a, b = QtCore.QPoint(120, 120), QtCore.QPoint(220, 220)
    _send(panel, QtCore.QEvent.MouseButtonPress, a, button=Qt.LeftButton)
    for i in range(1, 4):
        _send(panel, QtCore.QEvent.MouseMove,
              QtCore.QPoint(a.x() + (b.x() - a.x()) * i // 3,
                            a.y() + (b.y() - a.y()) * i // 3),
              button=Qt.NoButton, buttons=Qt.LeftButton)
    _send(panel, QtCore.QEvent.MouseButtonRelease, b,
          button=Qt.LeftButton, buttons=Qt.NoButton)
    assert len(panel._patches) == 1, "the fixture did not draw a patch"
    rect_before = tuple(panel._patches[0]["coords"])
    before = _range(panel)

    _middle_drag(panel, -60, -40, start=(300, 300))

    assert _range(panel) != before, "the thumbnail did not move after a draw"
    assert len(panel._patches) == 1
    assert tuple(panel._patches[0]["coords"]) == rect_before


def test_a_middle_drag_changes_no_patches_and_no_rois(app):
    """The gesture is a camera move. Nothing downstream may hear about it."""
    panel = _panel("patch")
    panel.add_patch_rect(*P1)
    seen = []
    panel.patches_changed.connect(lambda *_a: seen.append("patches"))
    panel.rois_changed.connect(lambda *_a: seen.append("rois"))
    panel.navigate_requested.connect(lambda *_a: seen.append("navigate"))

    _middle_drag(panel, -60, -40)

    assert seen == []


def test_a_second_gesture_starts_from_its_own_press(app):
    """Two drags in a row: the second must measure from where IT started.

    An inherited anchor would make the second drag's first move jump by the
    distance between the two presses -- which, at a zoom, is the whole
    thumbnail.
    """
    panel = _panel()
    _middle_drag(panel, -40, -20, start=(250, 250))
    after_first = _range(panel)

    # The second gesture starts a long way from where the first ended.
    _send(panel, QtCore.QEvent.MouseButtonPress, QtCore.QPoint(100, 100),
          button=Qt.MiddleButton)
    assert panel._mid_pan_last is not None
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(110, 100),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    moved = _range(panel)
    _send(panel, QtCore.QEvent.MouseButtonRelease, QtCore.QPoint(110, 100),
          button=Qt.MiddleButton, buttons=Qt.NoButton)

    # 10 viewport pixels, at this panel's scale, and nothing like the 150
    # an inherited anchor would have produced.
    per_px = (after_first[1] - after_first[0]) / panel.gview.viewport().width()
    assert (after_first[0] - moved[0]) == pytest.approx(10 * per_px, rel=0.2)


def _midpan_lines(text):
    return [line for line in text.splitlines() if line.startswith("MIDPAN")]


def test_the_log_can_be_collected_from_a_file(app, capsys, monkeypatch,
                                              tmp_path):
    """The run is driven by whoever has the mouse; it is read by whoever has
    the question. stderr on a real desktop run is a terminal nobody is
    watching mid-gesture -- and writing one costs the gesture, which is why
    naming a file turns stderr OFF rather than doubling the output."""
    path = tmp_path / "midpan.log"
    monkeypatch.setenv(ovp.MID_PAN_DEBUG_ENV, "1")
    monkeypatch.setenv(ovp.MID_PAN_LOG_ENV, str(path))
    monkeypatch.delenv(ovp.MID_PAN_STDERR_ENV, raising=False)
    monkeypatch.setattr(ovp, "_MID_PAN_LOG_FILE", None)
    panel = _panel()
    _middle_drag(panel, -40, -24)

    in_file = _midpan_lines(path.read_text(encoding="utf-8"))
    assert "MIDPAN pan" in in_file
    assert "MIDPAN press" in in_file
    assert _midpan_lines(capsys.readouterr().err) == [], \
        "a run being measured must not also pay for a terminal"


def test_stderr_is_still_available_alongside_the_file(app, capsys, monkeypatch,
                                                      tmp_path):
    """Explicit, for watching a run live."""
    path = tmp_path / "midpan.log"
    monkeypatch.setenv(ovp.MID_PAN_DEBUG_ENV, "1")
    monkeypatch.setenv(ovp.MID_PAN_LOG_ENV, str(path))
    monkeypatch.setenv(ovp.MID_PAN_STDERR_ENV, "1")
    monkeypatch.setattr(ovp, "_MID_PAN_LOG_FILE", None)
    panel = _panel()
    _middle_drag(panel, -40, -24)

    assert _midpan_lines(path.read_text(encoding="utf-8")) == \
        _midpan_lines(capsys.readouterr().err)


def test_with_no_file_the_lines_still_reach_stderr(app, capsys, monkeypatch):
    """The interactive case: somebody is watching the terminal, and that is
    the only readout there is."""
    monkeypatch.setenv(ovp.MID_PAN_DEBUG_ENV, "1")
    monkeypatch.delenv(ovp.MID_PAN_LOG_ENV, raising=False)
    monkeypatch.setattr(ovp, "_MID_PAN_LOG_FILE", None)
    panel = _panel()
    _middle_drag(panel, -40, -24)

    assert _midpan_lines(capsys.readouterr().err)


def test_one_file_named_by_both_diagnostics_has_one_writer(app, monkeypatch,
                                                           tmp_path):
    """MIDPAN and PERF on one file: the gesture lines go through the
    performance timeline's background writer, so the mouse thread appends to a
    queue instead of flushing a disk."""
    from block01.utils import perf_trace

    path = tmp_path / "both.log"
    monkeypatch.setenv(ovp.MID_PAN_DEBUG_ENV, "1")
    monkeypatch.setenv(ovp.MID_PAN_LOG_ENV, str(path))
    monkeypatch.setenv(perf_trace.PERF_ENV, "1")
    monkeypatch.setenv(perf_trace.PERF_LOG_ENV, str(path))
    monkeypatch.delenv(perf_trace.PERF_STDERR_ENV, raising=False)
    monkeypatch.setattr(ovp, "_MID_PAN_LOG_FILE", None)
    panel = _panel()
    _middle_drag(panel, -40, -24)

    assert ovp._MID_PAN_LOG_FILE is None, \
        "the gesture opened the file itself instead of queueing the line"
    perf_trace.shutdown()
    text = path.read_text(encoding="utf-8")
    assert _midpan_lines(text), "the queued gesture lines never landed"


def test_an_unwritable_log_file_does_not_break_the_drag(app, capsys,
                                                        monkeypatch,
                                                        tmp_path):
    """A diagnostic that can break the gesture it is diagnosing is worse
    than no diagnostic."""
    monkeypatch.setenv(ovp.MID_PAN_DEBUG_ENV, "1")
    monkeypatch.setenv(ovp.MID_PAN_LOG_ENV, str(tmp_path / "no" / "such.log"))
    monkeypatch.setattr(ovp, "_MID_PAN_LOG_FILE", None)
    panel = _panel()
    before = _range(panel)
    _middle_drag(panel, -40, -24)

    assert _range(panel) != before, "the pan still happened"
    err = capsys.readouterr().err
    assert "log-file-failed" in err
    assert _midpan_lines(err), "and the lines still reached stderr"


def test_no_signal_is_emitted_per_move_that_nothing_listens_to(app):
    """`sigRangeChangedManually` had no subscriber: nothing in this
    application connects it, and in pyqtgraph only PlotItem forwards it --
    this plot is a bare ViewBox. The camera work is _resetTarget() +
    translateBy(), which is what moves the view and disables the
    auto-range that would fight it."""
    panel = _panel()
    seen = []
    panel.vb.sigRangeChangedManually.connect(lambda *a: seen.append(a))
    before = _range(panel)
    _middle_drag(panel, -40, -24)

    assert _range(panel) != before, "the camera still moves"
    assert seen == [], \
        "the pan announced itself once per move to nobody at all"


def test_a_middle_double_click_opens_the_gesture_like_a_press(app):
    """A press within the double-click interval of the last one reaches the
    viewport ONLY as MouseButtonDblClick: it must open the gesture."""
    panel = _panel(None)
    p0 = QtCore.QPoint(250, 250)
    _send(panel, QtCore.QEvent.MouseButtonPress, p0, button=Qt.MiddleButton)       # the quick tap
    _send(panel, QtCore.QEvent.MouseButtonRelease, p0, button=Qt.MiddleButton, buttons=Qt.NoButton)
    before = _range(panel)
    _send(panel, QtCore.QEvent.MouseButtonDblClick, p0, button=Qt.MiddleButton)    # the retry
    for i in range(1, 5):
        _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(250 - 15 * i, 250 - 10 * i),
              button=Qt.NoButton, buttons=Qt.MiddleButton)
    _send(panel, QtCore.QEvent.MouseButtonRelease, QtCore.QPoint(190, 210),
          button=Qt.MiddleButton, buttons=Qt.NoButton)
    after = _range(panel)
    assert after != before and after[0] > before[0]



def test_small_immediate_steps_and_deactivation(app):
    panel = _panel()
    before = _range(panel)
    start = QtCore.QPoint(250, 250)
    _send(panel, QtCore.QEvent.MouseButtonPress, start, button=Qt.MiddleButton)
    app.sendEvent(panel.gview.viewport(), QtCore.QEvent(QtCore.QEvent.WindowDeactivate))
    for i in range(1, 6):
        previous = _range(panel)
        _send(panel, QtCore.QEvent.MouseMove, start + QtCore.QPoint(-i, -2*i),
              button=Qt.NoButton, buttons=Qt.MiddleButton)
        assert _range(panel) != previous
    assert _range(panel) != before


def test_lost_press_and_release_recover(app):
    panel = _panel()
    before = _range(panel)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(250, 250),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    assert _range(panel) == before
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(240, 240),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    assert _range(panel) != before
    settled = _range(panel)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(300, 300),
          button=Qt.NoButton, buttons=Qt.NoButton)
    assert _range(panel) == settled
    assert panel._mid_pan_last is None
    _middle_drag(panel, -20, -20)
    assert _range(panel) != settled


def test_replaced_viewport_receives_middle_drag(app):
    panel = _panel()
    panel.gview.setViewport(QtWidgets.QWidget())
    app.processEvents()
    before = _range(panel)
    _middle_drag(panel, -40, -20)
    assert _range(panel) != before


def test_navigator_reopens_and_pans(app):
    page = _loaded_page()
    try:
        popup = page.show_tissue_navigator()
        _give_slide(popup.overview, page.loader)
        popup.show()
        app.processEvents()
        popup.close()
        app.processEvents()
        popup = page.show_tissue_navigator()
        panel = popup.overview
        _give_slide(panel, page.loader)
        app.processEvents()
        _zoom_in(panel)
        before = _range(panel)
        _middle_drag(panel, -30, -20)
        assert _range(panel) != before
        popup.close()
    finally:
        page.close()


def test_diagnostic_reports_late_anchor_and_clear(app, capsys, monkeypatch):
    monkeypatch.setenv(ovp.MID_PAN_DEBUG_ENV, "1")
    monkeypatch.delenv(ovp.MID_PAN_LOG_ENV, raising=False)
    panel = _panel()
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(250, 250),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(240, 240),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(230, 230),
          button=Qt.NoButton, buttons=Qt.NoButton)
    assert _midpan_lines(capsys.readouterr().err) == [
        "MIDPAN late-anchor", "MIDPAN pan", "MIDPAN clear"]


# Restored from the old suite (user 2026-12-19), in terms of the new
# anchor-only implementation: no grab, no blank-move tolerance.

def test_a_focus_change_does_not_end_a_live_drag(app):
    """Which widget holds the keyboard is not a fact about the pointer."""
    panel = _panel()
    _send(panel, QtCore.QEvent.MouseButtonPress, QtCore.QPoint(250, 250),
          button=Qt.MiddleButton)
    before = _range(panel)
    QtWidgets.QApplication.instance().sendEvent(
        panel.gview.viewport(),
        QtGui.QFocusEvent(QtCore.QEvent.FocusOut, Qt.OtherFocusReason))
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(320, 300),
          button=Qt.NoButton, buttons=Qt.MiddleButton)
    assert _range(panel) != before, "a focus change killed a live drag"
    _send(panel, QtCore.QEvent.MouseButtonRelease, QtCore.QPoint(320, 300),
          button=Qt.MiddleButton, buttons=Qt.NoButton)


def test_twenty_consecutive_gestures_all_pan(app):
    """Every one of twenty drags in a row pans -- counted one by one, not
    judged by the final range."""
    panel = _panel()
    panned = 0
    for i in range(20):
        before = _range(panel)
        _send(panel, QtCore.QEvent.MouseButtonPress, QtCore.QPoint(250, 250),
              button=Qt.MiddleButton)
        _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(240, 244),
              button=Qt.NoButton, buttons=Qt.MiddleButton)
        _send(panel, QtCore.QEvent.MouseButtonRelease, QtCore.QPoint(240, 244),
              button=Qt.MiddleButton, buttons=Qt.NoButton)
        if _range(panel) != before:
            panned += 1
    assert panned == 20


def test_a_blank_move_does_not_claim_the_camera_for_the_panel(app):
    """A move without the middle button pans nothing and must not cost the
    slide its one automatic fit."""
    panel = _panel()
    panel._thumbnail_camera_touched = False
    before = _range(panel)
    _send(panel, QtCore.QEvent.MouseButtonPress, QtCore.QPoint(250, 250),
          button=Qt.MiddleButton)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(250, 250),
          button=Qt.NoButton, buttons=Qt.NoButton)
    _send(panel, QtCore.QEvent.MouseMove, QtCore.QPoint(230, 240),
          button=Qt.NoButton, buttons=Qt.NoButton)
    assert panel._thumbnail_camera_touched is False
    assert _range(panel) == before
