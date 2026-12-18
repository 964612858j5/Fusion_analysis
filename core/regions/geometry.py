"""Regions geometry (docs/region_qc_module_plan.md §3): every shape is a
polygon ``[[x, y], ...]`` in whole level-0 pixels, clipped to the slide.

* `circle_polygon` -- the Circle tool's shape (a 64-gon), also what old
  circle data becomes.
* Edits: `translate`, `scale` (about the centroid), `move_vertex`.
* `region_outline` -- the region of a core made of one or more pieces:
  one piece is its polygon; several are merged at full resolution and
  their outer contours joined into ONE ring by there-and-back bridges,
  because A3's `region_id` and `core.preseg_input.RoiMask` take a single
  polygon (ported from F3's `core/tma/layout_geometry.py`).
* `fill` is RoiMask's rasterisation; `overlap` / `overlap_area` use it.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Dict, List, Sequence, Tuple

import numpy as np

CIRCLE_VERTICES = 64
Polygon = List[List[int]]


def polygons_overlap_area(a, b):
    """Whether two polygon interiors share positive area, exactly.

    RoiMask uses OpenCV fillPoly's even-odd fill rule. Between consecutive
    vertex and edge-intersection x coordinates, all edge ordering is fixed;
    testing a vertical line in each open slab excludes boundary-only contact.
    Floats are converted to their exact rational values, without a tolerance.
    """
    if len(a) < 3 or len(b) < 3:
        return False
    if (max(min(p[0] for p in a), min(p[0] for p in b))
            >= min(max(p[0] for p in a), max(p[0] for p in b))
            or max(min(p[1] for p in a), min(p[1] for p in b))
            >= min(max(p[1] for p in a), max(p[1] for p in b))):
        return False
    points = [[(Fraction(x), Fraction(y)) for x, y in poly] for poly in (a, b)]
    # A common integer scale keeps the quadratic edge-pair checks fast while
    # preserving the exact values, including binary floating-point inputs.
    scale = 1
    for poly in points:
        for x, y in poly:
            scale = math.lcm(scale, x.denominator, y.denominator)
    a, b = [[(int(x * scale), int(y * scale)) for x, y in poly]
            for poly in points]
    lo = max(min(x for x, y in a), min(x for x, y in b))
    hi = min(max(x for x, y in a), max(x for x, y in b))
    if (lo >= hi or max(min(y for x, y in a), min(y for x, y in b))
            >= min(max(y for x, y in a), max(y for x, y in b))):
        return False

    def edges(poly):
        result = []
        for p, q in zip(poly, poly[1:] + poly[:1]):
            if p[0] > q[0]:
                p, q = q, p
            result.append((p, q, min(p[1], q[1]), max(p[1], q[1])))
        return result

    edges_a, edges_b = edges(a), edges(b)
    all_edges = edges_a + edges_b
    cuts = {Fraction(lo), Fraction(hi)}
    cuts.update(Fraction(x) for x, y in a + b if lo < x < hi)
    for i, (p, q, ymin, ymax) in enumerate(all_edges):
        dx, dy = q[0] - p[0], q[1] - p[1]
        if q[0] < lo or p[0] > hi:
            continue
        for r, s, other_min, other_max in all_edges[i + 1:]:
            if (s[0] < p[0] or q[0] < r[0] or other_max < ymin
                    or ymax < other_min):
                continue
            ex, ey = s[0] - r[0], s[1] - r[1]
            det = dx * ey - dy * ex
            if not det:
                continue  # collinear endpoints are already cuts
            rx, ry = r[0] - p[0], r[1] - p[1]
            t, u = rx * ey - ry * ex, rx * dy - ry * dx
            if det < 0:
                det, t, u = -det, -t, -u
            if 0 <= t <= det and 0 <= u <= det:
                x = Fraction(p[0] * det + t * dx, det)
                if lo < x < hi:
                    cuts.add(x)

    def intervals(edge_list, x):
        ys = sorted(Fraction(p[1]) + (x - p[0]) * (q[1] - p[1]) / (q[0] - p[0])
                    for p, q, _, _ in edge_list if p[0] < x < q[0])
        return list(zip(ys[::2], ys[1::2]))

    cuts = sorted(cuts)
    for left, right in zip(cuts, cuts[1:]):
        x = (left + right) / 2
        ia, ib = intervals(edges_a, x), intervals(edges_b, x)
        i = j = 0
        while i < len(ia) and j < len(ib):
            low_a, high_a = ia[i]
            low_b, high_b = ib[j]
            if max(low_a, low_b) < min(high_a, high_b):
                return True
            if high_a < high_b:
                i += 1
            else:
                j += 1
    return False


def roi_group_overlaps(rois):
    """Test saved ROI polygons, using a bounding rectangle if needed."""
    polygons = []
    for roi in rois:
        poly = roi.get("polygon_fullres")
        if not poly:
            bbox = roi.get("bbox_fullres") or []
            if len(bbox) != 4:
                continue
            y0, y1, x0, x1 = bbox
            poly = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        if any(polygons_overlap_area(poly, other) for other in polygons):
            return True
        polygons.append(poly)
    return False


def _clip(x, y, shape) -> List[int]:
    h, w = shape
    return [min(max(int(round(x)), 0), w - 1), min(max(int(round(y)), 0), h - 1)]


def circle_polygon(cy: float, cx: float, r: float, shape: Tuple[int, int]) -> Polygon:
    """64-gon from due right, counter-clockwise on screen, whole pixels,
    clipped to the slide."""
    out = []
    for k in range(CIRCLE_VERTICES):
        a = 2 * math.pi * k / CIRCLE_VERTICES
        out.append(_clip(cx + r * math.cos(a), cy - r * math.sin(a), shape))
    return out


def ellipse_polygon(y0: float, x0: float, y1: float, x1: float, shape: Tuple[int, int]) -> Polygon:
    """The 64-gon inscribed in the box of two opposite corners (the Circle
    tool, drawn like Photoshop's elliptical marquee), clipped to the slide."""
    cy, cx, ry, rx = (y0 + y1) / 2, (x0 + x1) / 2, abs(y1 - y0) / 2, abs(x1 - x0) / 2
    out = []
    for k in range(CIRCLE_VERTICES):
        a = 2 * math.pi * k / CIRCLE_VERTICES
        out.append(_clip(cx + rx * math.cos(a), cy - ry * math.sin(a), shape))
    return out


UNION_MAX_PIXELS = 100_000_000


def mask_boolean(polys, shape, subtract=False):
    """Return polygon components of a union or the two directed differences."""
    import cv2
    y0, y1, x0, x1 = bbox_of([q for p in polys for q in p], shape)
    if (y1 - y0 + 2) * (x1 - x0 + 2) > UNION_MAX_PIXELS:
        raise ValueError("The selected masks are too far apart.")
    box = (y0, y1, x0, x1)
    if subtract:
        masks = [np.pad(fill(p, box), 1) for p in polys]
        if not np.any(masks[0] & masks[1]):
            raise ValueError("The selected masks do not overlap.")
        results = [masks[0] & ~masks[1], masks[1] & ~masks[0]]
    else:
        canvas = np.zeros((y1 - y0 + 2, x1 - x0 + 2), dtype=np.uint8)
        for poly in polys:
            pts = np.array([[int(x - x0 + 1), int(y - y0 + 1)] for x, y in poly], dtype=np.int32)
            cv2.fillPoly(canvas, [pts], color=1)
        results = [canvas]
    out = []
    for mask in results:
        if not mask.any():
            raise ValueError("The operation would remove an entire mask.")
        n, labels = cv2.connectedComponents(mask.astype(np.uint8), connectivity=4)
        components = []
        for label in range(1, n):
            contours, hierarchy = cv2.findContours((labels == label).astype(np.uint8), cv2.RETR_CCOMP,
                                                   cv2.CHAIN_APPROX_SIMPLE)
            if hierarchy is None or any(h[3] >= 0 for h in hierarchy[0]):
                raise ValueError("The result would contain a hole.")
            for ring in contours:
                poly = [_clip(int(q[0][0]) + x0 - 1, int(q[0][1]) + y0 - 1, shape) for q in ring]
                if len(poly) < 3 or area(poly) <= 0:
                    raise ValueError("The result has no valid area.")
                components.append(poly)
        if not subtract and len(components) != 1:
            raise ValueError("The selected masks do not touch.")
        out.append(components)
    return out


def union_outline(polys: Sequence[Polygon], shape):
    """(outline, None) -- the one outer outline of polygons that touch or
    overlap (Merge ▸ Union; holes inside are filled, vertices simplified
    within one pixel) -- or (None, reason): "apart" when they make more than
    one region (4-connected pixels), "too_far" when their box exceeds
    `UNION_MAX_PIXELS`. Rasterised at full resolution like `fill`."""
    import cv2
    polys = [p for p in polys if len(p) >= 3]
    if not polys:
        return None, "apart"
    y0, y1, x0, x1 = bbox_of([q for p in polys for q in p], shape)
    if (y1 - y0 + 2) * (x1 - x0 + 2) > UNION_MAX_PIXELS:
        return None, "too_far"
    canvas = np.zeros((y1 - y0 + 2, x1 - x0 + 2), dtype=np.uint8)       # a free border: outlines close
    for p in polys:
        cv2.fillPoly(canvas, [np.array([[x - x0 + 1, y - y0 + 1] for x, y in p], dtype=np.int32)], color=1)
    n, _labels = cv2.connectedComponents(canvas, connectivity=4)
    if n != 2:                                                           # background + one region
        return None, "apart"
    found, _ = cv2.findContours(canvas, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    ring = cv2.approxPolyDP(max(found, key=cv2.contourArea), 1.0, True)
    if len(ring) < 3:
        return None, "apart"
    return [_clip(int(q[0][0]) + x0 - 1, int(q[0][1]) + y0 - 1, shape) for q in ring], None


def area(poly: Sequence[Sequence[float]]) -> float:
    if len(poly) < 3:
        return 0.0
    xs = np.asarray([p[0] for p in poly], float)
    ys = np.asarray([p[1] for p in poly], float)
    return float(abs(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1))) / 2)


def centroid(poly: Sequence[Sequence[float]]) -> Tuple[float, float]:
    """(y, x) area centroid; the vertex mean for a degenerate polygon."""
    xs = np.asarray([p[0] for p in poly], float)
    ys = np.asarray([p[1] for p in poly], float)
    cross = xs * np.roll(ys, -1) - np.roll(xs, -1) * ys
    a = cross.sum() / 2
    if abs(a) < 1e-9:
        return float(ys.mean()), float(xs.mean())
    cx = ((xs + np.roll(xs, -1)) * cross).sum() / (6 * a)
    cy = ((ys + np.roll(ys, -1)) * cross).sum() / (6 * a)
    return float(cy), float(cx)


def segment_intersects_polygon(a, b, poly):
    """Test a (y, x) segment against an (x, y) polygon."""
    ayx, byx = a, b
    a, b = (a[1], a[0]), (b[1], b[0])
    if max(a[0], b[0]) < min(p[0] for p in poly) or min(a[0], b[0]) > max(p[0] for p in poly) or \
       max(a[1], b[1]) < min(p[1] for p in poly) or min(a[1], b[1]) > max(p[1] for p in poly):
        return False
    if contains(poly, *ayx) or contains(poly, *byx):
        return True
    def cross(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
    for c, d in zip(poly, poly[1:] + poly[:1]):
        if (max(min(a[0], b[0]), min(c[0], d[0])) <= min(max(a[0], b[0]), max(c[0], d[0])) and
            max(min(a[1], b[1]), min(c[1], d[1])) <= min(max(a[1], b[1]), max(c[1], d[1])) and
            cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0):
            return True
    return False


def contains(poly: Sequence[Sequence[float]], y: float, x: float) -> bool:
    import cv2
    if len(poly) < 3:
        return False
    return cv2.pointPolygonTest(np.asarray(poly, np.float32).reshape(-1, 1, 2), (float(x), float(y)), False) >= 0


def translate(poly: Polygon, dy: float, dx: float, shape) -> Polygon:
    return [_clip(p[0] + dx, p[1] + dy, shape) for p in poly]


def scale(poly: Polygon, factor: float, shape, about=None) -> Polygon:
    if not (factor > 0 and math.isfinite(factor)):
        raise ValueError("a scale needs a positive finite factor")
    cy, cx = about if about is not None else centroid(poly)
    return [_clip(cx + (p[0] - cx) * factor, cy + (p[1] - cy) * factor, shape) for p in poly]


def move_vertex(poly: Polygon, index: int, y: float, x: float, shape) -> Polygon:
    out = [list(p) for p in poly]
    out[index] = _clip(x, y, shape)
    return out


def bbox_of(polygon, shape) -> List[int]:
    """``[y0, y1, x0, x1]``, half-open: max + 1, clipped to the slide."""
    h, w = shape
    xs = [p[0] for p in polygon]
    ys = [p[1] for p in polygon]
    return [max(min(ys), 0), min(max(ys) + 1, h), max(min(xs), 0), min(max(xs) + 1, w)]


def fill(polygon, bbox) -> np.ndarray:
    """The polygon filled over `bbox` exactly as `core.preseg_input.RoiMask`
    does (vertices truncated relative to the bbox, `cv2.fillPoly`)."""
    import cv2
    y0, y1, x0, x1 = (int(v) for v in bbox)
    canvas = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
    pts = np.array([[int(x - x0), int(y - y0)] for x, y in polygon], dtype=np.int32)
    cv2.fillPoly(canvas, [pts], color=1)
    return canvas.astype(bool)


def region_outline(polys: Sequence[Polygon], shape) -> Dict:
    """``polygon_fullres`` and ``bbox_fullres`` of one region made of
    `polys` (pieces)."""
    polys = [p for p in polys if len(p) >= 3]
    if not polys:
        raise ValueError("a region needs at least one polygon")
    poly = [list(q) for q in polys[0]] if len(polys) == 1 else _union_ring(polys, shape)
    return {"polygon_fullres": poly, "bbox_fullres": bbox_of(poly, shape)}


def _union_ring(polys, shape) -> Polygon:
    import cv2
    box = bbox_of([q for p in polys for q in p], shape)
    y0, y1, x0, x1 = box
    canvas = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
    for p in polys:
        cv2.fillPoly(canvas, [np.array([[x - x0, y - y0] for x, y in p], dtype=np.int32)], color=1)
    found, _ = cv2.findContours(canvas, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = [[[int(q[0][0]) + x0, int(q[0][1]) + y0] for q in c] for c in found]
    contours.sort(key=lambda c: (min(q[1] for q in c), min(q[0] for q in c)))
    return contours[0] if len(contours) == 1 else keyhole(contours)


def keyhole(contours: List[Polygon]) -> Polygon:
    """Join contours into one ring: a minimum spanning tree over the nearest
    vertex pairs (Prim from contour 0; ties by index), each tree edge walked
    there and back. Deterministic for the same input."""
    n = len(contours)
    arrs = [np.asarray(c, dtype=np.float64) for c in contours]

    def nearest(i, j):
        dist = ((arrs[i][:, None, :] - arrs[j][None, :, :]) ** 2).sum(-1)
        k = int(np.argmin(dist))
        return float(dist.flat[k]), k // dist.shape[1], k % dist.shape[1]

    pair = {(i, j): nearest(i, j) for i in range(n) for j in range(i + 1, n)}
    inside, children = {0}, {i: [] for i in range(n)}
    while len(inside) < n:
        best = None
        for i in sorted(inside):
            for j in range(n):
                if j in inside:
                    continue
                dist, a, b = pair[(i, j)] if i < j else (pair[(j, i)][0], pair[(j, i)][2], pair[(j, i)][1])
                if best is None or (dist, i, j) < best[0]:
                    best = ((dist, i, j), i, j, a, b)
        _, i, j, a, b = best
        children[i].append((a, j, b))
        inside.add(j)

    def walk(i, entry):
        c, m = contours[i], len(contours[i])
        out = []
        for k in range(m + 1):
            idx = (entry + k) % m
            out.append(list(c[idx]))
            if k < m:
                for a, j, b in sorted(children[i]):
                    if a == idx:
                        out.extend(walk(j, b))
                        out.append(list(c[idx]))
        return out

    return walk(0, 0)[:-1]                 # the closing vertex is implicit


def has_area(g: Dict) -> bool:
    from ..project_identity import normalize_polygon
    y0, y1, x0, x1 = g["bbox_fullres"]
    if normalize_polygon(g["polygon_fullres"]) is None or y1 - y0 < 2 or x1 - x0 < 2:
        return False
    return area(g["polygon_fullres"]) > 0


def overlap_area(ga: Dict, gb: Dict) -> int:
    """Pixels the two regions' fills share (bridges included)."""
    ay0, ay1, ax0, ax1 = ga["bbox_fullres"]
    by0, by1, bx0, bx1 = gb["bbox_fullres"]
    y0, y1, x0, x1 = max(ay0, by0), min(ay1, by1), max(ax0, bx0), min(ax1, bx1)
    if y0 >= y1 or x0 >= x1:
        return 0
    fa = fill(ga["polygon_fullres"], ga["bbox_fullres"])[y0 - ay0:y1 - ay0, x0 - ax0:x1 - ax0]
    fb = fill(gb["polygon_fullres"], gb["bbox_fullres"])[y0 - by0:y1 - by0, x0 - bx0:x1 - bx0]
    return int((fa & fb).sum())


def overlap(ga: Dict, gb: Dict) -> bool:
    return overlap_area(ga, gb) > 0
