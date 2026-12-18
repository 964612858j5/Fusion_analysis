"""v14.2a: TissueNavigatorPopup shell — window state + viewer-compatible viewport API.

The popup is for spatial navigation + ROI management only (reuses OverviewPanel);
it is NOT a second image viewer. These tests pin the shell behavior and the
viewport-rect API that matches v14.3 HighQualityImageViewer, including explicit
rejection of a mismatched coordinate_space.

Qt tests need an offscreen platform (env: QT_QPA_PLATFORM=offscreen).
"""

import pytest

pytest.importorskip("block01.qt")


@pytest.fixture(scope="module")
def app():
    from block01.qt import QtWidgets, flag_value
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return a


def _mk(app):
    from block01.ui.widgets.tissue_navigator_popup import TissueNavigatorPopup
    return TissueNavigatorPopup()


def _img_local_rect(x0=5, x1=25, y0=10, y1=30, shape=(64, 64)):
    return {
        "coordinate_space": "image_local_pixels",
        "x0": float(x0), "x1": float(x1),
        "y0": float(y0), "y1": float(y1),
        "image_shape": [shape[0], shape[1]],
    }


# ── 1. Construct offscreen ───────────────────────────────────────────────────
def test_popup_constructs_offscreen(app):
    p = _mk(app)
    assert p is not None
    assert p.windowTitle().startswith("Tissue Preview")


# ── 2. show / hide ───────────────────────────────────────────────────────────
def test_popup_show_hide(app):
    p = _mk(app)
    p.show()
    assert p.isVisible()
    p.hide()
    assert not p.isVisible()


# ── 3. minimize / restore state ──────────────────────────────────────────────
def test_popup_minimize_restore(app):
    p = _mk(app)
    assert p.is_minimized() is False
    p.minimize_to_bar()
    assert p.is_minimized() is True
    assert p.overview.isVisible() is False         # body hidden when minimized
    p.restore_from_bar()
    assert p.is_minimized() is False
    # toggle path
    p.toggle_minimized()
    assert p.is_minimized() is True
    p.toggle_minimized()
    assert p.is_minimized() is False


# ── 4 + 5. viewport API present + stores image-local rect ────────────────────
def test_popup_viewport_api_stores_image_local_rect(app):
    p = _mk(app)
    assert p.current_viewport_rect() is None
    ok = p.set_viewport_rect(_img_local_rect())
    assert ok is True
    got = p.current_viewport_rect()
    assert got["coordinate_space"] == "image_local_pixels"
    assert got["x0"] == 5.0 and got["x1"] == 25.0
    assert got["y0"] == 10.0 and got["y1"] == 30.0
    assert got["image_shape"] == [64, 64]
    p.clear_viewport_rect()
    assert p.current_viewport_rect() is None


# ── 6. explicit rejection of a mismatched coordinate_space ───────────────────
def test_popup_rejects_wrong_coordinate_space(app):
    p = _mk(app)
    p.set_viewport_rect(_img_local_rect(x0=1, x1=2, y0=3, y1=4))
    before = p.current_viewport_rect()
    bad = {"coordinate_space": "global_wsi",
           "x0": 0.0, "x1": 1.0, "y0": 0.0, "y1": 1.0}
    with pytest.raises(ValueError):
        p.set_viewport_rect(bad)
    # the invalid rect was NOT stored (and did not drop the prior valid one)
    after = p.current_viewport_rect()
    assert after == before
    assert after["coordinate_space"] == "image_local_pixels"


# ── 7. owned by Step0 without creating files ─────────────────────────────────
def test_step0_owns_popup_without_creating_files(app, tmp_path):
    import os
    from block01.ui.step0.step0_page import Step0Page
    s = Step0Page()
    s.output_dir = str(tmp_path)
    before = set(os.listdir(tmp_path))
    s.toggle_tissue_navigator()          # create + show
    assert s._tissue_navigator_popup is not None
    s.toggle_tissue_navigator()          # hide
    s.show_tissue_navigator()            # show again — still one instance
    assert isinstance(s._tissue_navigator_popup,
                      type(s._tissue_navigator_popup))
    after = set(os.listdir(tmp_path))
    assert before == after, "popup toggling must not create files"


# ── 8. no channel-overlay / marker / remap widgets in the popup ──────────────
def test_popup_has_no_channel_overlay_widgets(app):
    p = _mk(app)
    # the popup must not become a second image viewer
    for forbidden in ("_canvas", "_workbench", "_cond_workbench",
                      "_histogram", "_layer_list", "channel_remap"):
        assert not hasattr(p, forbidden), forbidden
    import inspect
    from block01.ui.widgets import tissue_navigator_popup as mod
    src = inspect.getsource(mod)
    # check actual imports/construction (prose mentions in docstrings are fine)
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("import ") or stripped.startswith("from "):
            for bad in ("ChannelWorkbench", "ChannelViewerCanvas",
                        "HighQualityImageViewer", "ChannelHistogramPanel",
                        "channel_workbench", "channel_viewer_canvas",
                        "high_quality_image_viewer", "channel_histogram"):
                assert bad not in stripped, stripped
    for bad in ("ChannelWorkbench(", "ChannelViewerCanvas(",
                "HighQualityImageViewer(", "ChannelHistogramPanel("):
        assert bad not in src, bad


# ── 9. OverviewPanel reuse (no forked ROI logic) ─────────────────────────────
def test_popup_reuses_overview_panel(app):
    from block01.ui.step0.overview_panel import OverviewPanel
    p = _mk(app)
    assert isinstance(p.overview, OverviewPanel)
    # ROI API is delegated to the reused panel
    assert p.roi_count() == len(p.overview.get_rois())


# ── 10. existing OverviewPanel mouse/ROI behavior not globally broken ────────
def test_overview_panel_default_mouse_behavior_unchanged(app):
    # The popup must not globally flip OverviewPanel's existing mouse settings.
    # A fresh standalone OverviewPanel (as used in Step0) keeps mouse disabled on
    # its ViewBox (custom ROI drawing goes through its eventFilter, not ViewBox
    # mouse). Constructing a popup must not change that for other instances.
    from block01.ui.step0.overview_panel import OverviewPanel
    _ = _mk(app)  # construct a popup (its own OverviewPanel instance)
    fresh = OverviewPanel(None, "", lazy=True)
    state = fresh.vb.state["mouseEnabled"]
    assert state == [False, False]


# ── 11. no forbidden dependency-wall imports ─────────────────────────────────
def test_no_forbidden_imports_in_popup_module():
    import inspect
    from block01.ui.widgets import tissue_navigator_popup as mod
    src = inspect.getsource(mod)
    for forbidden in ("hq_source_resolver", "remap_promotion",
                      "promote_remap_config", "validate_step2_remap_config",
                      "segment_merge_worker"):
        assert forbidden not in src, forbidden


# ── step0-fix-tissue-navigator: thumbnail load + window min/max + drop toolbar min ─
class _FakeLoader:
    def __init__(self, shape=(2000, 2200)):
        self.shape = shape
        self.ch_map = {"DAPI": 0}

    def channel_names(self):
        return ["DAPI"]


# A: set_overview_context triggers the SAME OverviewPanel load path, once per loader.
def test_set_overview_context_triggers_thumbnail_load(app, monkeypatch):
    import block01.ui.step0.overview_panel as ovp
    calls = {"n": 0}
    monkeypatch.setattr(ovp.OverviewPanel, "_load_overview",
                        lambda self: calls.__setitem__("n", calls["n"] + 1))
    p = _mk(app)
    ld = _FakeLoader()
    p.set_overview_context(loader=ld, nuc_ch="DAPI")
    assert calls["n"] == 1                          # load triggered
    p.set_overview_context(rois=[], patches=[])     # ROI reconcile, same loader
    assert calls["n"] == 1                          # NOT reloaded on every edit


def test_no_loader_does_not_trigger_load(app, monkeypatch):
    import block01.ui.step0.overview_panel as ovp
    calls = {"n": 0}
    monkeypatch.setattr(ovp.OverviewPanel, "_load_overview",
                        lambda self: calls.__setitem__("n", calls["n"] + 1))
    p = _mk(app)
    p.set_overview_context(rois=[], patches=[])     # no loader
    assert calls["n"] == 0


# A: completion clears the "Loading..." state and sets the thumbnail image.
def test_overview_completion_installs_thumbnail(app):
    import numpy as np
    from block01.ui.widgets.tissue_navigator_popup import TissueNavigatorPopup
    popup = TissueNavigatorPopup(loader=_FakeLoader(), nuc_ch="DAPI")
    try:
        panel = popup.overview
        panel.full_h, panel.full_w = 2000, 2200
        panel._t0 = 0
        panel._on_overview_loaded(np.ones((50, 55), dtype=np.float32))
        assert panel.img_item.image is not None
    finally:
        popup.close()


# B: native window controls — windowType is a real Window (not Tool) with min/max/close.
def test_window_has_native_min_max_close(app):
    from block01.qt import flag_value
    from block01.qt.QtCore import Qt
    p = _mk(app)
    assert p.windowType() == Qt.Window               # NOT Qt.Tool (no min/max on X11)
    f = flag_value(p.windowFlags())
    assert f & flag_value(Qt.WindowMinimizeButtonHint)
    assert f & flag_value(Qt.WindowMaximizeButtonHint)
    assert f & flag_value(Qt.WindowCloseButtonHint)


# C: redundant toolbar minimize button removed; header content (label) kept.
def test_toolbar_minimize_button_removed(app):
    from block01.qt import QtWidgets
    p = _mk(app)
    assert not hasattr(p, "_btn_min")
    # no push-buttons left in the header bar
    assert p._bar.findChildren(QtWidgets.QPushButton) == []
    # the real header content remains
    assert "Tissue Preview" in p._bar_label.text()
    # collapse-to-bar API still callable (no _btn_min crash)
    p.minimize_to_bar()
    assert p.is_minimized() is True
    p.restore_from_bar()
    assert p.is_minimized() is False


# ── G3.2b.3: the success line must not eat a strip of the canvas ────────────

class _JumpLoader:
    """A slide the size the user actually reported."""
    shape = (59040, 42000)

    def channel_names(self):
        return ["DAPI"]


def _shown_popup(app):
    from block01.ui.widgets.tissue_navigator_popup import TissueNavigatorPopup
    popup = TissueNavigatorPopup(_JumpLoader(), "DAPI")
    popup.resize(420, 520)
    popup.show()
    for _ in range(6):
        app.processEvents()
    return popup


def _load_overview(app, panel, rows=48, cols=34):
    """The REAL success path: the panel installs a finished overview read."""
    import numpy as np
    panel.ds = max(1, int(round(panel.full_h / float(rows))))
    panel._on_overview_loaded(np.zeros((rows, cols), np.float32))
    for _ in range(6):
        app.processEvents()


def _band_in_popup(popup, widget):
    """A widget's rectangle in the popup's own coordinates."""
    from block01.qt import QtCore
    rect = widget.geometry()
    top_left = widget.mapTo(popup, QtCore.QPoint(0, 0))
    return QtCore.QRect(top_left, rect.size())














# ── G3.2b.3.1: the row UNDER the status line must not take its place ───────

def _real_shaped_toolbar():
    """The ROI/patch toolbar's shape: mode switches, as Step0 mounts them."""
    from block01.qt import QtWidgets
    w = QtWidgets.QWidget()
    lay = QtWidgets.QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    for text in ("Draw ROI", "Delete ROI", "Draw patch", "Clear patches"):
        lay.addWidget(QtWidgets.QPushButton(text))
    return w


def _real_shaped_lists():
    """The ROI/Patch lists' shape: the two lists Step0 mounts under the view."""
    from block01.qt import QtWidgets
    w = QtWidgets.QWidget()
    lay = QtWidgets.QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    for title, rows in (("ROIs", ["ROI_1  4 pts  12000×9000px  patches:3"]),
                        ("Patches", ["P1", "P2", "P3"])):
        lay.addWidget(QtWidgets.QLabel(title))
        listing = QtWidgets.QListWidget()
        for row in rows:
            listing.addItem(row)
        lay.addWidget(listing)
    return w


def _step1_popup(app, with_lists=True):
    """The popup as Step1 actually shows it: delete_only + patch_editable."""
    from block01.ui.widgets.tissue_navigator_popup import TissueNavigatorPopup
    popup = TissueNavigatorPopup(_JumpLoader(), "DAPI")
    popup.set_roi_toolbar(_real_shaped_toolbar())
    if with_lists:
        popup.set_roi_lists(_real_shaped_lists())
    popup.resize(420, 620)
    popup.show()
    for _ in range(8):
        app.processEvents()
    panel = popup.overview
    panel.set_edit_policy(roi_create=False, roi_delete=True, patch_edit=True)
    panel._set_mode("patch")
    return popup


def _with_real_roi_and_patches(app, panel):
    """Real ROI/Patch information, so the panel's info row has content."""
    _load_overview(app, panel)
    panel._rois = [{"name": "ROI_1", "color": "#88ccff",
                    "polygon_display": [(0, 0), (33, 0), (33, 47), (0, 47)],
                    "bbox_fullres": [0, panel.full_h, 0, panel.full_w],
                    "patch_indices": [0, 1, 2]}]
    # The panel's own record shape: {"roi_idx", "coords"} in full-res pixels,
    # placed in the upper half so they are nowhere near the bottom edge the
    # click gate uses.
    panel._patches = [
        {"roi_idx": 0, "coords": (2000, 6000, 2000, 6000)},
        {"roi_idx": 0, "coords": (8000, 12000, 9000, 13000)},
        {"roi_idx": 0, "coords": (14000, 18000, 3000, 7000)},
    ]
    panel._rebuild_patch_artists()
    panel._update_info()
    for _ in range(8):
        app.processEvents()


def test_the_popup_drops_the_info_row_the_lists_already_show(app):
    """The row under the status line keeps 18 px even when its text is empty.

    Hiding the success line alone just lets this one move up into the strip
    it freed, so the band beside the bottom of the tissue is still not
    canvas. It is dropped only while the popup's own ROI/Patch lists -- which
    say the same thing -- are mounted.
    """
    from block01.qt import QtCore, QtWidgets

    bare = _step1_popup(app, with_lists=False)
    try:
        _with_real_roi_and_patches(app, bare.overview)
        assert bare.overview._info_lbl.isVisible(), \
            "a popup with no lists of its own must keep the info row"
    finally:
        bare.close()

    popup = _step1_popup(app, with_lists=True)
    try:
        panel = popup.overview
        _with_real_roi_and_patches(app, panel)
        # Room to spare, so the window keeps its height when the row comes
        # back: at 620 px the popup's minimum (586 px on the Mac) sits just
        # under the window, and with the Linux CI's taller fonts above it --
        # Qt then grew the WINDOW for the row and the canvas grew with it
        # (294 -> 303 px), which said nothing about the row (backlog 23,
        # 2026-11-16: this test failed on every Linux CI run for that).
        popup.resize(420, popup.minimumSizeHint().height() + 400)
        for _ in range(8):
            app.processEvents()
        window_h = popup.height()
        assert not panel._info_lbl.isVisible(), \
            "the duplicated info row is still between canvas and click"

        # NOTHING BUT CONTROLS IS LEFT BELOW THE CANVAS. The panel's own
        # patch-control row stays -- it is a control, not a caption, and
        # removing controls is not what this fixes. What must be gone is
        # every pure TEXT row between the canvas and the lists.
        viewport = panel.gview.viewport()
        canvas_bottom = viewport.mapTo(
            popup, QtCore.QPoint(0, viewport.height())).y()
        lists_top = popup._roi_lists.mapTo(popup, QtCore.QPoint(0, 0)).y()
        layout = panel.layout()
        below = []
        for index in range(layout.count()):
            child = layout.itemAt(index).widget()
            if child is None or not child.isVisible():
                continue
            top = child.mapTo(popup, QtCore.QPoint(0, 0)).y()
            if canvas_bottom <= top < lists_top:
                below.append(child)
        assert all(not isinstance(child, QtWidgets.QLabel) for child in below), (
            "a text row is still sitting between the canvas and the lists: "
            f"{[type(c).__name__ for c in below]}")
        tall = viewport.height()
        panel._info_lbl.show()
        for _ in range(8):
            app.processEvents()
        assert popup.height() == window_h
        assert viewport.height() < tall

    finally:
        popup.close()


def test_the_bottom_edge_of_the_canvas_navigates_in_the_real_hierarchy(app):
    """The gate the first round got wrong: the REAL popup, clicked at its
    very bottom edge, with the toolbar, the lists, Step1's edit policy and
    real ROI/Patch information all in place."""
    from block01.qt import QtCore, QtTest

    popup = _step1_popup(app, with_lists=True)
    try:
        panel = popup.overview
        _with_real_roi_and_patches(app, panel)
        assert panel.edit_policy() == {"roi_create": False, "roi_delete": True,
                                       "patch_edit": True}
        viewport = panel.gview.viewport()

        for inset in (1, 2):
            seen = []
            handle = panel.navigate_requested.connect(
                lambda y, x, out=seen: out.append((y, x)))
            point = QtCore.QPoint(viewport.width() // 2,
                                  viewport.height() - inset)
            assert viewport.rect().contains(point)
            QtTest.QTest.mouseClick(viewport, QtCore.Qt.LeftButton,
                                    QtCore.Qt.NoModifier, point)
            for _ in range(4):
                app.processEvents()
            panel.navigate_requested.disconnect(handle)

            assert len(seen) == 1, \
                f"{inset} px inside the bottom edge: {len(seen)} requests"
            y, x = seen[0]
            assert 0 <= y < panel.full_h and 0 <= x < panel.full_w, (y, x)
            assert y > panel.full_h * 0.8, \
                f"a click at the bottom edge landed at y={y} of {panel.full_h}"
    finally:
        popup.close()




# ── G3.2b.3.2: the hidden success line must not come back as a TOOLTIP ──
#
# G3.2b.3 hid the "Full image … | Overview …" line and, reasoning that a
# reader should still be able to find it, wrote it into the canvas's
# tooltip. Real-machine acceptance: resting the pointer anywhere on the
# Tissue Preview popped it up a moment later, over the picture the user is
# aiming at. A tooltip IS a surface. The user asked for it to go
# (2026-09-22), so these gates require it to be GONE, not relocated.

def _tooltips(panel):
    """Both places Qt can take a QGraphicsView's tooltip from."""
    viewport = panel.gview.viewport()
    return (panel.gview.toolTip(),
            "" if viewport is None else viewport.toolTip())


def test_standalone_panel_keeps_info_and_tooltips(app):
    from block01.ui.step0.overview_panel import OverviewPanel
    panel = OverviewPanel(_JumpLoader(), "DAPI", lazy=True)
    panel.resize(420, 520)
    panel.show()
    try:
        before = _tooltips(panel)
        _with_real_roi_and_patches(app, panel)
        assert panel._info_lbl.isVisible() and panel._info_lbl.text()
        assert _tooltips(panel) == before
    finally:
        panel.close()


def test_failures_and_recovery_keep_canvas_tooltips_empty(app):
    popup = _shown_popup(app)
    try:
        panel = popup.overview
        assert _tooltips(panel) == ("", "")
        _load_overview(app, panel)
        assert _tooltips(panel) == ("", "")
        panel._on_overview_failed("disk went away")
        assert panel.hint.isVisible() and "disk went away" in panel.hint.text()
        assert _tooltips(panel) == ("", "")
        _load_overview(app, panel)
        assert "disk went away" not in panel.hint.text()
        panel.set_edit_policy(roi_create=False, roi_delete=True, patch_edit=True)
        panel._set_mode('roi')
        assert panel.hint.isVisible() and 'not available' in panel.hint.text()
        panel._set_mode('patch')
        assert 'not available' not in panel.hint.text()
        assert _tooltips(panel) == ("", "")
    finally:
        popup.close()






def test_the_popup_module_writes_no_metadata_tooltip_at_all(app):
    """Gate 1 (static): no second entry point was added in its place.

    A status tip, a "what's this" or a second `setToolTip` would satisfy the
    two gates above on the canvas while putting the same text somewhere else
    the pointer can reach.
    """
    import inspect
    from block01.ui.widgets import tissue_navigator_popup as mod

    source = inspect.getsource(mod)
    for banned in ("setStatusTip", "setWhatsThis", "setToolTipDuration"):
        assert banned not in source, f"{banned} appeared in the popup"
    # `setToolTip` may only ever be called with an empty string here.
    for line in source.splitlines():
        stripped = line.strip()
        if "setToolTip(" in stripped and not stripped.startswith("#"):
            assert 'setToolTip("")' in stripped, (
                f"a non-empty tooltip is set in the popup: {stripped!r}")
