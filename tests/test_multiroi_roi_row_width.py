"""The ROI area takes only the row's leftover width (user ruling 2026-12-18:
ROI blocks sit at the right end of the patch row, like the patch blocks)."""
import pytest

import test_step0_step1_surface_details as T
from block01.ui.step0.roi_context_model import Patch

win = T.win
app = T.app
ROIS = [dict(name=f"ROI_{i}", color="#e5c07b") for i in range(9)]


def _no_overlap(widgets, win):
    rects = [T._geo(b, win) for b in widgets if b.isVisible()]
    return all(not a.intersects(b) for a, b in zip(rects, rects[1:]))


@pytest.mark.parametrize("width", [1250, 1400, 1500, 1600, 1920])
def test_step1_roi_area_gives_way_to_patch_blocks(win, width):
    T._show_step(win, 1)
    win._on_patches([Patch((0, 48, 0, 48), i + 1) for i in range(9)])
    win.resize(width, 950)
    T._pump()
    strip = win._roi_strip
    strip.rebuild(ROIS[:3], [True] * 3, 0)
    T._pump()
    patches = win._patch_sel_btns
    assert _no_overlap(patches, win)
    if sum(b.isVisible() for b in patches) < len(patches):
        assert strip.width() == strip.minimumWidth()
    assert strip.width() <= strip.maximumWidth()


@pytest.mark.parametrize("caption", ["—", "DAPI · Top-hat radius 25  (nucleus is excluded from correction)"])
@pytest.mark.parametrize("width", [1250, 1500, 1920])
def test_step0_roi_area_never_reaches_the_patch_blocks(win, width, caption):
    T._show_step(win, 0)
    page = win._step0
    page.patches = [(0, 64, 0, 64)] * 9
    page._rebuild_patch_buttons()
    page._full_source_lbl.setText(caption)
    win.resize(width, 950)
    T._pump()
    page._roi_strip.rebuild(ROIS, [True] * 9, 0)
    T._pump()
    inline = [page._patch_buttons_row.itemAt(i).widget()
              for i in range(page._patch_buttons_row.count())]
    original = T._geo(page._full_method_buttons["original"], win)
    assert _no_overlap(inline, win)
    assert all(T._geo(b, win).right() < original.left() for b in inline)
    roi = T._geo(page._roi_strip, win)
    assert roi.left() > original.right()
