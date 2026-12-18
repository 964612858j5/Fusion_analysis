"""ROI scope in the Regions panel: the vertex shortcut gives exactly the
answer of the full raster test (`AnalysisRaster.core_meets_parent`), so a
refresh no longer rasterises every shape inside the ROI."""
import math
import random

from block01.core.regions import geometry as G
from block01.core.regions.raster import AnalysisRaster, ShapeRaster
from block01.ui.regions.cores_panel import CoresPanel
from test_tma_f3_page import _page, app, env  # noqa: F401

SHAPE = (3000, 2600)


def _probe(parent_poly, parent_bbox):
    return AnalysisRaster({"mode": "cores", "slide_shape": SHAPE, "cores": [], "exclusions": [],
                          "parent": {"polygon_fullres": parent_poly, "bbox_fullres": parent_bbox}})


def _old(probe, poly):
    if not probe.parent.overlaps(tuple(G.bbox_of(poly, SHAPE))):
        return False
    probe.cores = [ShapeRaster(poly, SHAPE)]
    return probe.core_meets_parent(0)


def _blob(rng, cy, cx, r, n, jitter=0.45, floats=False):
    pts = []
    for k in range(n):
        a = 2 * math.pi * k / n
        rr = r * (1 - jitter * rng.random())
        x, y = cx + rr * math.cos(a), cy + rr * math.sin(a)
        pts.append([x, y] if floats else [int(x), int(y)])
    return pts


def test_windowed_scope_matches_the_full_raster():
    rng = random.Random(7)
    parents = [
        (None, [400, 2500, 300, 2200]),                                   # rectangle ROI
        (_blob(rng, 1500, 1300, 1100, 40), None),                         # concave ROI
        ([[300, 300], [2300, 400], [400, 2600]], None),                   # triangle (thin edges)
        (_blob(rng, 200, 100, 900, 30, floats=True), None),               # past the slide's corner
    ]
    checked = hits = shortcuts = 0
    for poly, box in parents:
        box = box or G.bbox_of(poly, SHAPE)
        probe = _probe(poly, box)
        for _ in range(400):
            cy, cx = rng.uniform(-200, SHAPE[0] + 200), rng.uniform(-200, SHAPE[1] + 200)
            shape = _blob(rng, cy, cx, rng.uniform(3, 220), rng.choice((3, 5, 12, 48)),
                          floats=rng.random() < 0.3)
            want = _old(probe, shape)
            fast = (probe.parent.overlaps(tuple(G.bbox_of(shape, SHAPE)))
                    and CoresPanel._vertex_inside(probe, shape, SHAPE))
            assert fast <= want, (poly is None, shape)            # never a pixel the raster lacks
            assert (fast or (probe.parent.overlaps(tuple(G.bbox_of(shape, SHAPE)))
                             and CoresPanel._polygon_meets(probe, ShapeRaster(shape, SHAPE)))) == want
            shortcuts += fast
            checked += 1
            hits += want
    assert checked == 1600 and 100 < hits < 1500                          # both outcomes exercised
    assert shortcuts > hits // 2                                          # the shortcut does the work


def test_the_kept_roi_raster_follows_the_roi(app, env, monkeypatch):
    """The ROI's raster is drawn once per ROI: a refresh reuses it, a changed
    ROI (same box, new polygon) or a cleared one is drawn again."""
    from block01.core.regions import raster as R
    page = _page(app, env, monkeypatch)
    ids = list(page.holder.d["pieces"])
    bbox = G.bbox_of(page.holder.d["pieces"][ids[0]]["polygon"], page.holder.d["slide_shape"])
    drawn = []
    real = R.AnalysisRaster.__init__
    monkeypatch.setattr(R.AnalysisRaster, "__init__", lambda self, snap: (drawn.append(1), real(self, snap))[1])
    page.set_context(dict(page.ctx, full_wsi=False, workspace_id="roi_a",
                          parent={"bbox_fullres": list(bbox), "polygon_fullres": None}))
    first = page.cores._scope_probe()
    page.refresh()
    page.frame.left_tabs.setCurrentWidget(page.exclusions)
    page.frame.left_tabs.setCurrentWidget(page.cores)
    assert page.cores._scope_probe() is first and len(drawn) == 1
    assert page.cores.in_scope(ids[0]) and not page.cores.in_scope(ids[-1])
    y0, y1, x0, x1 = bbox
    tri = [[x0, y0], [x1 - 1, y0], [x0, y1 - 1]]                 # same box, another shape
    page.set_context(dict(page.ctx, parent={"bbox_fullres": list(bbox), "polygon_fullres": tri}))
    assert page.cores._scope_probe() is not first and len(drawn) == 2
    page.set_context(dict(page.ctx, full_wsi=True, workspace_id="full", parent=None))
    assert page.cores._scope_probe() is None and page.cores._scope_kept is None
    page.shutdown()
