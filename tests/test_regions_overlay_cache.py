"""Regions overlay: what the static-picture optimisation must not lose.

docs/v17_pyside6_plan.md §8 / the block RT2 report: `set_items` prepares the
point array and the level-0 box, `_paint_static` culls on the transformed box
before the per-point work. These tests pin the parts a fast path can quietly
break:

* a shape whose outline crosses the viewport edge still draws (the cull must
  not eat a half-visible outline);
* a shape entirely off screen draws nothing;
* the cached picture is invalidated by data, transform, size and DPR, and is
  reused when none of them changed;
* the dynamic layer (the shape under a drag, its handles, a marquee) is
  painted from the same code as before.
"""

import numpy as np
import pytest

pytest.importorskip("block01.qt")
pg = pytest.importorskip("pyqtgraph")

from block01.qt import QtCore, QtGui, QtWidgets  # noqa: E402

from block01.ui.regions.overlay import RegionsOverlay  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _rig(app):
    view = pg.GraphicsView()
    view.resize(600, 400)
    vb = pg.ViewBox()
    view.setCentralItem(vb)
    view.show()
    ov = RegionsOverlay(view, vb, None)
    vb.setRange(xRange=(0, 600), yRange=(0, 400), padding=0)
    app.processEvents()
    return view, vb, ov


def _square(x0, y0, size):
    return [(x0, y0), (x0 + size, y0), (x0 + size, y0 + size), (x0, y0 + size)]


def _paint(ov, tr=None, size=(600, 400)):
    """Render the static picture to a pixmap and return its non-empty count."""
    pm = QtGui.QPixmap(*size)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    ov._paint_static(p, tr if tr is not None else ov.canvas_transform())
    p.end()
    img = pm.toImage()
    n = 0
    for y in range(0, size[1], 4):
        for x in range(0, size[0], 4):
            if img.pixelColor(x, y).alpha():
                n += 1
    return n


def test_a_shape_crossing_the_edge_still_draws(app):
    view, vb, ov = _rig(app)
    try:
        # Half of the square is left of x=0: its outline crosses the edge.
        ov.set_items([{"id": "1", "label": "R1", "polygon": _square(-40, 180, 80),
                       "color": "#6bcb77"}])
        app.processEvents()
        assert _paint(ov) > 0
    finally:
        view.close()


def test_a_shape_entirely_off_screen_draws_nothing(app):
    view, vb, ov = _rig(app)
    try:
        ov.set_items([{"id": "1", "label": "R1", "polygon": _square(-2000, -2000, 50),
                       "color": "#6bcb77"}])
        app.processEvents()
        assert _paint(ov) == 0
    finally:
        view.close()


def test_the_cache_is_reused_until_something_changes(app):
    view, vb, ov = _rig(app)
    try:
        ov.set_items([{"id": "1", "label": "R1", "polygon": _square(100, 100, 100),
                       "color": "#6bcb77"}])
        app.processEvents()
        for _ in range(3):                 # settle: show/resize deliver first
            app.processEvents()
        ov.render(QtGui.QImage(600, 400, QtGui.QImage.Format_ARGB32))
        first = ov._static
        assert first is not None
        # Nothing changed: the same key, the same pixmap object.
        ov.render(QtGui.QImage(600, 400, QtGui.QImage.Format_ARGB32))
        assert ov._static[0] == first[0]
        # A transform change invalidates it.
        vb.setRange(xRange=(50, 650), yRange=(0, 400), padding=0)
        app.processEvents()
        ov.render(QtGui.QImage(600, 400, QtGui.QImage.Format_ARGB32))
        assert ov._static[0] != first[0]
        # A data change invalidates it again.
        second = ov._static
        ov.set_items([{"id": "2", "label": "R2",
                       "polygon": _square(300, 150, 80), "color": "#ff8800"}])
        app.processEvents()
        ov.render(QtGui.QImage(600, 400, QtGui.QImage.Format_ARGB32))
        assert ov._static[0] != second[0]
    finally:
        view.close()


def test_the_live_shape_and_its_handles_are_still_painted(app):
    view, vb, ov = _rig(app)
    try:
        live = {"id": "1", "label": "R1", "polygon": _square(100, 100, 100),
                "color": "#6bcb77", "dash": False, "hatch": False}
        ov.set_live(live, _square(100, 100, 120))
        app.processEvents()
        tr = ov.canvas_transform()
        pm = QtGui.QPixmap(600, 400)
        pm.fill(QtCore.Qt.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.Antialiasing, True)
        ov._paint_dynamic(p, tr)
        p.end()
        img = pm.toImage()
        assert any(img.pixelColor(x, y).alpha()
                   for y in range(0, 400, 4) for x in range(0, 600, 4))
    finally:
        view.close()


def test_a_shape_smaller_than_the_label_threshold_gets_no_label_but_draws(app):
    view, vb, ov = _rig(app)
    try:
        # 6 px on screen: under LABEL_MIN_PX (14), so no label box -- the
        # outline is still painted.
        ov.set_items([{"id": "1", "label": "R1", "polygon": _square(200, 200, 6),
                       "color": "#6bcb77"}])
        app.processEvents()
        assert _paint(ov) > 0
    finally:
        view.close()


def _image(ov, size=(600, 400)):
    pm = QtGui.QPixmap(*size)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    ov._paint_static(p, ov.canvas_transform())
    p.end()
    return pm.toImage()


def _ink(img, x0, x1, y):
    return sum(1 for x in range(int(x0), int(x1)) if img.pixelColor(x, int(y)).alpha())


def test_regions_items_paint_as_before_and_the_optional_keys_only_when_set(app):
    """docs/v17_step2_skip_tiles_ux_plan.md §2: `fill` and `width` are
    optional; a Regions item sets neither and is painted as before (no fill,
    a 1.5 px border, 3 px when selected)."""
    view, vb, ov = _rig(app)
    try:
        plain = {"id": "a", "polygon": _square(100, 100, 100), "color": "#6bcb77"}
        centre = ov.to_widget(150, 150)
        edge = ov.to_widget(100, 150)                                  # the left side, mid-height
        cx, cy = int(centre.x()), int(centre.y())
        ex, ey = edge.x(), edge.y()
        ov.set_items([plain])
        img = _image(ov)
        assert img.pixelColor(cx, cy).alpha() == 0                    # no fill inside
        thin = _ink(img, ex - 10, ex + 10, ey)
        assert thin > 0
        ov.set_items([plain], selected={"a"})
        assert _ink(_image(ov), ex - 10, ex + 10, ey) > thin          # selected: 3 px, as before
        ov.set_items([dict(plain, fill="#4dc678dd", width=4.0)])
        img = _image(ov)
        inside = img.pixelColor(cx, cy)
        assert inside.alpha() > 0 and inside.blue() > inside.green()
        assert _ink(img, ex - 10, ex - 1, ey) > _ink(_image_of(ov, plain), ex - 10, ex - 1, ey)   # the 4 px border
    finally:
        view.close()


def _image_of(ov, item):
    ov.set_items([item])
    return _image(ov)


def test_raised_item_is_above_line_and_static_pixmap_is_reused(app):
    view, vb, ov = _rig(app)
    try:
        plain = {"id": "plain", "polygon": _square(30, 30, 40), "color": "#43a047"}
        raised = {"id": "raised", "polygon": _square(200, 150, 100),
                  "color": "#fdd835", "width": 3, "raise_group": True}
        ov.set_items([plain, raised], selected={"raised"})
        ov.set_line(((200, 150), (200, 350), 10))
        app.processEvents()
        image = ov.grab().toImage()
        cached = ov._static[1]
        point = ov.to_widget(200, 200)
        dpr = image.devicePixelRatio()
        x, y = round(point.x() * dpr), round(point.y() * dpr)
        pixel = image.pixelColor(x, y)
        assert pixel.red() > pixel.blue() and pixel.green() > pixel.blue()
        static_pixel = cached.toImage().pixelColor(x, y)
        assert static_pixel.alpha() == 0
        ov.set_marquee(("rect", (50, 50), (100, 100)))
        ov.grab()
        assert ov._static[1] is cached
    finally:
        view.close()


@pytest.mark.parametrize("size,selected,visible", [(59, False, False), (60, False, True),
                                                   (61, False, True), (59, True, True)])
def test_core_label_threshold_and_selection_in_real_render(app, size, selected, visible):
    view, vb, ov = _rig(app)
    try:
        scale = abs(ov.canvas_transform().m11())
        side = size / scale
        x, y = 200, 150
        item = {"id": "core", "polygon": _square(x, y, side), "color": "#43a047",
                "label": "Core", "label_geometry": (x + side / 2, y + side / 2,
                x, y, x + side, y + side), "label_min_px": 60,
                "raise_group": selected, "selected_group": selected}
        ov.set_items([item], selected={"core"} if selected else ())
        app.processEvents()
        image = ov.grab().toImage()
        center = ov.to_widget(x + side / 2, y + side / 2)
        dpr = image.devicePixelRatio()
        # The label background occupies the centre; the square's edges are distant.
        alpha = image.pixelColor(round(center.x() * dpr), round(center.y() * dpr)).alpha()
        assert bool(alpha) == visible
    finally:
        view.close()


def test_raised_label_and_handles_cover_line_in_real_render(app):
    view, vb, ov = _rig(app)
    try:
        item = {"id": "core", "polygon": _square(200, 150, 100), "color": "#fdd835",
                "width": 3, "label": "Core", "label_geometry": (250, 200, 200, 150, 300, 250),
                "label_min_px": 60, "raise_group": True, "selected_group": True}
        ov.set_items([item], selected={"core"}, handles_for=_square(200, 150, 100))
        ov.set_line(((200, 150), (200, 350), 10))
        app.processEvents()
        image = ov.grab().toImage()
        dpr = image.devicePixelRatio()
        q = ov.to_widget(250, 200)
        x, y = round(q.x() * dpr), round(q.y() * dpr)
        # Text is antialiased and need not cover the exact centre pixel.
        pixels = [image.pixelColor(px, py) for px in range(x - 15, x + 16)
                  for py in range(y - 8, y + 9)]
        assert any(c.red() > 220 and abs(c.red() - c.blue()) < 20 for c in pixels)
        q = ov.to_widget(200, 150)
        corner = image.pixelColor(round(q.x() * dpr), round(q.y() * dpr))
        assert abs(corner.red() - corner.blue()) < 15  # dark handle covers yellow outline
    finally:
        view.close()


def test_raised_overlaps_follow_item_order_not_selection_order(app):
    view, vb, ov = _rig(app)
    try:
        items = [{"id": "a", "polygon": _square(200, 150, 100), "color": "#43a047",
                  "width": 4, "raise_group": True},
                 {"id": "b", "polygon": _square(200, 150, 100), "color": "#fdd835",
                  "width": 4, "raise_group": True}]
        ov.set_items(items, selected=["b", "a"])
        app.processEvents()
        image = ov.grab().toImage()
        dpr = image.devicePixelRatio()
        q = ov.to_widget(200, 200)
        pixel = image.pixelColor(round(q.x() * dpr), round(q.y() * dpr))
        assert pixel.red() > pixel.blue() and pixel.red() > 200
    finally:
        view.close()


def test_offscreen_carrier_and_live_geometry_draw_label_once(app):
    view, vb, ov = _rig(app)
    try:
        item = {"id": "first", "owner": "core", "polygon": _square(-160, 150, 100),
                "color": "#43a047", "label": "Core", "label_min_px": 60,
                "label_geometry": (100, 200, -160, 150, 360, 250),
                "raise_group": True, "selected_group": True}
        ov.set_items([item], selected={"second"})
        live = {"id": "second", "owner": "core", "polygon": _square(310, 150, 100),
                "color": "#43a047", "raise_group": True,
                "label_geometry": (180, 200, -160, 150, 410, 250)}
        ov.set_live(live, None)
        app.processEvents()
        image = ov.grab().toImage()
        dpr = image.devicePixelRatio()
        def alpha(x, y):
            q = ov.to_widget(x, y)
            return image.pixelColor(round(q.x() * dpr), round(q.y() * dpr)).alpha()
        assert alpha(180, 200) > 0
        assert alpha(100, 200) == 0
    finally:
        view.close()


def test_offscreen_label_bounds_are_culled_independently_of_carrier(app):
    view, vb, ov = _rig(app)
    try:
        item = {"id": "first", "polygon": _square(-2000, -2000, 100),
                "color": "#43a047", "label": "Core",
                "label_geometry": (-1950, -1950, -2000, -2000, -1900, -1900)}
        ov.set_items([item])
        assert _paint(ov) == 0
        item["label_geometry"] = (100, 200, -2000, -2000, 2200, 2400)
        ov.set_items([item])
        app.processEvents()
        image = ov.grab().toImage()
        q = ov.to_widget(100, 200)
        dpr = image.devicePixelRatio()
        assert image.pixelColor(round(q.x() * dpr), round(q.y() * dpr)).alpha() > 0
    finally:
        view.close()


def test_plain_selected_item_is_unchanged_when_mixed_with_opt_in_item(app):
    view, vb, ov = _rig(app)
    try:
        plain = {"id": "plain", "polygon": _square(80, 80, 80), "color": "#43a047", "label": "plain"}
        opt = {"id": "core", "polygon": _square(350, 200, 80), "color": "#fdd835",
               "raise_group": True, "selected_group": True, "label": "Core",
               "label_min_px": 60, "label_geometry": (390, 240, 350, 200, 430, 280)}
        ov.set_items([plain], selected={"plain"})
        app.processEvents()
        before = ov.grab().toImage()
        ov.set_items([plain, opt], selected={"plain", "core"})
        app.processEvents()
        after = ov.grab().toImage()
        q1, q2 = ov.to_widget(60, 60), ov.to_widget(200, 180)
        dpr = before.devicePixelRatio()
        left, right = sorted((round(q1.x() * dpr), round(q2.x() * dpr)))
        top, bottom = sorted((round(q1.y() * dpr), round(q2.y() * dpr)))
        assert before.copy(left, top, right - left, bottom - top) == after.copy(left, top, right - left, bottom - top)
    finally:
        view.close()


def test_dotted_and_dashed_borders_have_visible_gaps(app):
    view, vb, ov = _rig(app)
    try:
        item = {"id": "core", "polygon": _square(200, 150, 200), "color": "#fdd835", "width": 3}
        def ink(style):
            ov.set_items([dict(item, **style)])
            app.processEvents()
            image = ov.grab().toImage()
            dpr = image.devicePixelRatio()
            hits = []
            for x in range(220, 380):
                q = ov.to_widget(x, 150)
                hits.append(image.pixelColor(round(q.x() * dpr), round(q.y() * dpr)).alpha() > 0)
            return sum(hits)
        solid, dotted, dashed = ink({}), ink({"dot": True}), ink({"dash": True})
        assert dotted < solid and dashed < solid and dotted > 0 and dashed > 0
    finally:
        view.close()


def test_core_label_font_scales_and_is_clamped_in_real_render(app):
    view, vb, ov = _rig(app)
    try:
        scale = abs(ov.canvas_transform().m11())
        def label_height(size, selected=False):
            half = size / (2 * scale)
            item = {"id": "core", "polygon": _square(-300, -300, 30), "color": "#43a047",
                    "label": "Core", "label_min_px": 60,
                    "label_geometry": (250, 200, 250 - half, 200 - half, 250 + half, 200 + half),
                    "raise_group": selected, "selected_group": selected}
            ov.set_items([item], selected={"core"} if selected else ())
            app.processEvents()
            img = ov.grab().toImage()
            dpr = img.devicePixelRatio()
            q = ov.to_widget(250, 200)
            cx, cy = round(q.x() * dpr), round(q.y() * dpr)
            rows = [y for y in range(cy - 30, cy + 31)
                    if any(img.pixelColor(x, y).alpha() for x in range(cx - 50, cx + 51))]
            return len(rows)
        small = label_height(60)
        medium = label_height(120)
        large = label_height(400)
        larger = label_height(500)
        chosen = label_height(60, True)
        assert small < medium < large == larger
        assert small < chosen <= large
    finally:
        view.close()
