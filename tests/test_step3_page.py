"""Block 2c-1: the new Step3 page -- a simplified Step1.

User ruling, 2026-09-26: Step1's layout and look, the channel panel and the
viewer only; Step3 shares Step1's ticks, weights, draft and mode (block 2b).
Until block 2c-2 the viewer slot holds a notice (functional gap, accepted).

  * the page: Step1's `Channels` frame with `Show all` / `Intensity…`,
    `Reset weights` / `Load weights` and the one dock (Step1's rows) in a
    host of its own; the Overlay / Fusion pair over the viewer notice; the
    controls take Step1's style sources;
  * `Show all` is Step1's sweep: markers shown and fused, the nucleus left
    alone; `Reset weights` zeroes the markers; `Load weights` reads the chosen
    session without writing it (a historical file, and the current session
    file) -- the committed snapshot never moves;
  * the Overlay / Fusion pairs of the two pages are one mode, and the Tissue
    Preview follows a switch made in Step3;
  * one channel-column share over four pages;
  * entering: ready -> opens, no session save; a bound unread handoff is read
    first; not ready -> stays where it was, the reason in a dialog on screen.
"""

import json
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("block01.qt")

from block01.qt import QtWidgets  # noqa: E402

import test_block01_tissue_preview_contract as tp  # noqa: E402
import test_downstream_display_seed as ds  # noqa: E402
import test_fusion_domain_model as fdm  # noqa: E402
import test_step1_load_weights as lw  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture(autouse=True)
def _no_modal_dialogs(monkeypatch):
    for name in ("information", "critical", "warning"):
        monkeypatch.setattr(QtWidgets.QMessageBox, name,
                            staticmethod(lambda *a, **k: None))


def _window(app, tmp_path):
    w = ds._window(app, tmp_path)
    from test_step3_viewer import _complete_step0_record
    _complete_step0_record(w, tmp_path)
    saves = []
    w._schedule_step1_session_save = lambda: saves.append(1)
    return w, saves


# ── the page ──────────────────────────────────────────────────────────

def test_the_page_is_step1_s_channels_frame_and_a_viewer_slot(app, tmp_path):
    from block01.ui.step3_page import VIEWER_PENDING_TEXT
    from block01.ui.widgets.channel_dock import template as channel_template
    w, _saves = _window(app, tmp_path)
    try:
        page = w._step3
        boxes = [b for b in page.findChildren(QtWidgets.QGroupBox) if b.title() == "Channels"]
        assert len(boxes) == 1 and boxes[0].property("ds") == "channel_frame"
        expected = QtWidgets.QGroupBox()
        channel_template.apply_frame_style(expected)
        assert boxes[0].styleSheet() == expected.styleSheet()
        texts = {b.text() for b in page.findChildren(QtWidgets.QPushButton)}
        assert {"Intensity…", "Reset weights", "Load weights", "Overlay", "Fusion",
                "Tissue Navigator"} <= texts
        assert "← Back to Step 2" not in texts        # removed, user ruling 2026-11-03
        assert w._step3_cb_all.text() == "Show all"
        # Step1's style sources
        assert w._step3_cb_all.styleSheet() == w._step0._cb_all.styleSheet()
        assert w._btn_step3_mode_fusion.property("ds") == "toggle"
        assert w._btn_step3_mode_fusion.styleSheet() == w._btn_mode_fusion.styleSheet()
        assert page.viewer_notice().text() == VIEWER_PENDING_TEXT
        # nothing of the old page
        assert not page.findChildren(QtWidgets.QTabWidget, "") or all(
            t.tabText(i) in ("Fusion", "Viewer")
            for t in page.findChildren(QtWidgets.QTabWidget) for i in range(t.count()))
        # its own host, and the one dock with Step1's rows mounted there
        assert w._channels_host_for(3) is not w._channels_host_for(1)
        ds._in(w, 3)
        dock = w._channel_dock
        assert dock.parentWidget() is page.channels_host().parentWidget()
        row = dock.row("CD3")
        assert not row.spin.isHidden() and row.spin.isEnabled()
    finally:
        ds._close(w)


def test_step3_channels_follow_theme_and_preserve_dark_background(app, tmp_path):
    from block01.qt import QtGui
    from block01.ui import theme
    theme.apply(app, "dark")
    w, _ = _window(app, tmp_path)
    cold = None
    try:
        ds._in(w, 3)
        box = next(b for b in w._step3.findChildren(QtWidgets.QGroupBox)
                   if b.title() == "Channels")
        buttons = {b.text(): b for b in box.findChildren(QtWidgets.QPushButton)}
        dock = w._channel_dock
        app.processEvents()
        for button in (buttons["Reset weights"], buttons["Load weights"]):
            assert button.palette().color(QtGui.QPalette.Button).name() == "#1c1c1c"
            assert button.grab().toImage().pixelColor(4, 4).name() == "#1c1c1c"
        assert dock.palette().color(QtGui.QPalette.Window).name() == "#1c1c1c"
        channel_list = dock.findChild(QtWidgets.QListWidget)
        assert channel_list.palette().color(QtGui.QPalette.Base).name() == "#1c1c1c"
        fields = (dock.search, dock.row("CD3").spin)
        def field_pixels():
            return tuple(field.grab().toImage().pixelColor(5, 5).name()
                         for field in fields)
        assert field_pixels() == ("#1c1c1c", "#1c1c1c")
        dark_size = buttons["Reset weights"].sizeHint()
        theme.apply(app, "light")
        app.processEvents()
        light_pixels = field_pixels()
        live = box.palette().color(QtGui.QPalette.WindowText).name()
        (tmp_path / "cold").mkdir()
        cold, _ = _window(app, tmp_path / "cold")
        ds._in(cold, 3)
        cold_fields = (cold._channel_dock.search, cold._channel_dock.row("CD3").spin)
        assert light_pixels == tuple(field.grab().toImage().pixelColor(5, 5).name()
                                     for field in cold_fields)
        cold_box = next(b for b in cold._step3.findChildren(QtWidgets.QGroupBox)
                        if b.title() == "Channels")
        cold_box.ensurePolished()
        assert live == cold_box.palette().color(QtGui.QPalette.WindowText).name() == "#4176e6"
        theme.apply(app, "dark")
        app.processEvents()
        assert field_pixels() == ("#1c1c1c", "#1c1c1c")
        assert buttons["Reset weights"].sizeHint() == dark_size
    finally:
        if cold is not None:
            ds._close(cold)
        ds._close(w)
        theme.apply(app, "dark")


def test_step0_workspace_editing_tag_keeps_baseline_contrast(app, tmp_path):
    from block01.qt import QtCore, QtGui
    from block01.ui import theme
    from test_step3_step4_g3_theme import contrast
    theme.apply(app, "light")
    w, _ = _window(app, tmp_path)
    seen = []
    class Workspace:
        def label(self):
            return "Synthetic workspace"
    def inspect_dialog():
        dialog = app.activeModalWidget()
        listing = dialog.findChild(QtWidgets.QListWidget)
        image = listing.viewport().grab().toImage()
        # The selected tag is actually painted in the baseline's gold; count
        # antialiased pixels close to that colour as well as solid ones.
        gold = QtGui.QColor("#e5c07b")
        pixels = [image.pixelColor(x, y) for y in range(image.height())
                  for x in range(image.width())]
        seen.append((any(abs(c.red()-gold.red()) < 8 and
                         abs(c.green()-gold.green()) < 8 and
                         abs(c.blue()-gold.blue()) < 8 for c in pixels),
                     contrast(gold, listing.palette().color(QtGui.QPalette.Highlight))))
        dialog.reject()
    try:
        QtCore.QTimer.singleShot(0, inspect_dialog)
        w._step0._choose_workspace([(Workspace(), None, "editing")])
        assert seen and seen[0][0]
        assert seen[0][1] >= 2.45
    finally:
        ds._close(w)
        theme.apply(app, "dark")


def test_show_all_is_step1_s_sweep(app, tmp_path):
    w, _saves = _window(app, tmp_path)
    try:
        fusion, state = w._display.fusion, w._display.state
        ds._in(w, 3)
        nucleus_before = state.display_visible("DAPI")
        w._step3_cb_all.setChecked(True)
        QtWidgets.QApplication.processEvents()
        for ch in ("CD3", "CD8", "CD20"):
            assert state.display_visible(ch) is True and fusion.fusion_enabled(ch) is True, ch
        assert state.display_visible("DAPI") == nucleus_before
        w._step3_cb_all.setChecked(False)
        QtWidgets.QApplication.processEvents()
        for ch in ("CD3", "CD8", "CD20"):
            assert state.display_visible(ch) is False and fusion.fusion_enabled(ch) is False, ch
        assert state.display_visible("DAPI") == nucleus_before
    finally:
        ds._close(w)


def test_reset_weights_zeroes_the_markers_and_leaves_the_commit(app, tmp_path):
    w, _saves = _window(app, tmp_path)
    try:
        fusion = w._display.fusion
        ds._enable(w, "CD3", True, weight=0.8)
        ds._commit(w)
        committed = fusion.committed_snapshot()
        ds._in(w, 3)
        reset = [b for b in w._step3.findChildren(QtWidgets.QPushButton)
                 if b.text() == "Reset weights"][0]
        reset.click()
        QtWidgets.QApplication.processEvents()
        assert fusion.channel_weight("CD3") == pytest.approx(0.0)
        ds._in(w, 1)
        assert w._channel_dock.row("CD3").spin.value() == pytest.approx(0.0)
        assert fusion.committed_snapshot() == committed
    finally:
        ds._close(w)


@pytest.mark.parametrize("which", ["historical", "current"])
def test_load_weights_reads_the_chosen_session(app, tmp_path, monkeypatch, which):
    src = fdm._window(app)
    try:
        path = lw._session_from(src, tmp_path, enabled=("CD8",), weights=(("CD8", 0.6),))
    finally:
        src.close()
    before = open(path, "rb").read()
    w = fdm._window(app)
    try:
        saved = []
        w._schedule_step1_session_save = lambda: saved.append(1)
        if which == "current":
            # the chosen file IS the current session's file
            monkeypatch.setattr(w, "_step1_session_path", lambda: path)
        committed = w._display.fusion.committed_snapshot()
        w._set_step_active(3)
        asked = []
        monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName",
                            staticmethod(lambda parent, *a, **k: (asked.append(parent), (path, ""))[1]))
        load = [b for b in w._step3.findChildren(QtWidgets.QPushButton)
                if b.text() == "Load weights"][0]
        load.click()
        fdm._pump()
        assert asked == [w._step3], "the dialog was not asked from Step3"
        assert w._display.fusion.fusion_enabled("CD8") is True
        assert w._display.fusion.channel_weight("CD8") == pytest.approx(0.6)
        assert open(path, "rb").read() == before, "loading wrote the chosen file"
        assert w._display.fusion.committed_snapshot() == committed
        # the current session is saved as any edit is (the save itself is
        # stubbed here; for the current file that save is what rewrites it)
        assert saved
        w._set_step_active(1)
        assert w._channel_dock.row("CD8").spin.value() == pytest.approx(0.6)
    finally:
        w.close()


# ── one mode ──────────────────────────────────────────────────────────

def test_the_two_pairs_are_one_mode_and_the_preview_follows_step3(app):
    from block01.core import tissue_compose
    from block01.ui import block01_display as bd
    w = tp._window(app)
    try:
        w.config.set_channel_visible("CD3", True)
        w.config._rows["CD3"].spin.setValue(1.0)
        tp._goto(w, 1)
        tp._goto(w, 3)
        w._btn_step3_mode_fusion.click()
        tp._pump(w, 300)
        assert w._step1_preview_mode == "fusion"
        assert w._btn_mode_fusion.isChecked() and not w._btn_mode_overlay.isChecked()
        assert w._btn_step3_mode_fusion.isChecked() and not w._btn_step3_mode_overlay.isChecked()
        published = w._display.coordinator.last_published()
        assert published["owner"] == bd.STEP1 and published["mode"] == tissue_compose.MODE_FUSION
        # clicking the checked button keeps it checked (it is re-set every time)
        w._btn_step3_mode_fusion.click()
        assert w._btn_step3_mode_fusion.isChecked()
        tp._goto(w, 1)
        w._btn_mode_overlay.click()
        tp._pump(w, 100)
        assert w._btn_step3_mode_overlay.isChecked() and not w._btn_step3_mode_fusion.isChecked()
    finally:
        w.close()


# ── one column share ──────────────────────────────────────────────────

def test_four_pages_share_one_channel_column(app):
    from block01.ui.main_window import MainWindow
    w = MainWindow()
    w.resize(1920, 1080)
    w.show()
    try:
        split3 = w._step3.channel_column_splitter()
        assert split3 in w._channel_column_splitters()

        def go(step, page):
            w._set_step_active(step)
            w._stack.setCurrentWidget(page)
            for _ in range(5):
                QtWidgets.QApplication.processEvents()

        go(3, w._step3)
        split3.setSizes([320, split3.width() - 320 - split3.handleWidth()])
        w._on_channel_column_dragged(split3)
        go(0, w._step0)
        s0 = w._step0._bg_c_split.sizes()[0]
        go(1, w._stack.widget(1))
        s1 = w._step1_main_split.sizes()[0]
        go(2, w._step2)
        s2 = w._step2.channel_column_splitter().sizes()[0]
        go(3, w._step3)
        assert all(abs(v - 320) <= 2 for v in (s0, s1, s2, split3.sizes()[0])), (s0, s1, s2)
    finally:
        w.hide()
        w.close()


# ── entering ──────────────────────────────────────────────────────────

def test_a_ready_context_opens_step3_without_a_save(app, tmp_path):
    w, saves = _window(app, tmp_path)
    try:
        w._step1_context_ready = True
        ds._in(w, 1)
        saves.clear()
        w._go_to_step3()
        QtWidgets.QApplication.processEvents()
        assert w._stack.currentIndex() == 3 and w._current_step == 3
        assert saves == []
    finally:
        ds._close(w)


def test_a_bound_unread_handoff_is_read_before_step3_opens(app, tmp_path, monkeypatch):
    w, _saves = _window(app, tmp_path)
    try:
        w._step1_context_ready = False
        w.step0_output.update({"step0_dir": str(tmp_path), "step1_dir": str(tmp_path)})
        reads = []
        monkeypatch.setattr(w, "_load_step0_roi_result",
                            lambda auto=False: (reads.append(auto), True)[1])
        w._go_to_step3()
        assert reads == [True] and w._stack.currentIndex() == 3
        assert w._step1_context_ready is True
    finally:
        ds._close(w)


def test_not_ready_stays_put_and_says_why_on_screen(app, tmp_path):
    w, _saves = _window(app, tmp_path)
    try:
        w._step1_context_ready = False
        w.step0_output = {}
        ds._in(w, 2)
        w._stack.setCurrentIndex(2)
        w._go_to_step3()
        QtWidgets.QApplication.processEvents()
        assert w._stack.currentIndex() == 2 and w._current_step == 2
        box = w._step3_refusal_box
        assert box.isVisible() and not box.isModal()
        assert "Step3 is not ready" in box.text()
        w._go_to_step3()                               # a second refusal reuses the box
        assert w._step3_refusal_box is box
    finally:
        ds._close(w)
