"""The fixes of the Windows acceptance (user ruling 2026-12-25, v17I): one
position and magnification in all five steps, a valid first frame on entering
Step2, ROI blocks that stay usable during a Step2 run, and a click on a Step0
ROI block that moves the picture."""
import copy
import os
from itertools import permutations
from types import SimpleNamespace
from unittest import mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")
pytest.importorskip("pyqtgraph")

from block01.qt import QtCore, QtTest, QtWidgets  # noqa: E402

import test_step3_viewer as viewer  # noqa: E402
import test_v17_acceptance_fixes as F  # noqa: E402
import test_v17_acceptance_fixes_h as H  # noqa: E402
from test_step0_compare_tiles import _fake_compare_factory  # noqa: E402
from test_step0_compare_toggle_drift import _RealTab  # noqa: E402

app, rig, step2 = F.app, F.rig, H.step2
REGIONS, CENTRES, BOXES = F.REGIONS, F.CENTRES, F.BOXES
STEPS = (0, REGIONS, 1, 2, 3)
RUNNING = "a Step2 segmentation is running"


def _step0_picture(w):
    """A real full image in Step0, of the window's slide."""
    page = w._step0
    page.loader, page.ome_path = w.loader, w.loader.filepath
    page._explore_tab = tab = _RealTab()
    page._full_image_host.addWidget(tab, stretch=1)
    page._connect_full_image_view_rect(tab.stack)
    page._compare_strip_widget._stack_factory = _fake_compare_factory([])


def _enter(rig, step):
    if step == 0:
        rig.w._stack.setCurrentIndex(0)
        rig.w._set_step_active(0)
        viewer._pump(20)
    else:
        F._enter(rig, step)


@pytest.fixture
def five(rig):
    """All five steps with a picture; Step0 on screen, on the whole slide."""
    _step0_picture(rig.w)
    _enter(rig, 0)
    page = rig.w._step0
    page._apply_full_image_view_rect((0.0, 0.0, F.SLIDE, F.SLIDE))
    page.publish_camera("test", jump=True)
    return rig


def _strip(rig, step):
    return rig.w._step0._roi_strip if step == 0 else F._of(rig, step)[1]


def _camera(rig, step):
    return rig.w._step0.current_camera_snapshot() if step == 0 else F._of(rig, step)[0].current_camera()


def _same(got, want):
    assert got == pytest.approx(want, rel=1e-6), (got, want)


# ── 1: one position and magnification ────────────────────────────────────

def test_a_roi_click_is_where_every_other_step_opens(five):
    """Every ordered pair of the five steps; the first visits open the viewers."""
    w = five.w
    for k, (a, b) in enumerate(permutations(STEPS, 2)):
        _enter(five, a)
        i = k % 3
        _strip(five, a).buttons[i].click()
        viewer._pump(3)
        camera = _camera(five, a)
        assert w._active_roi is w._rois[i]
        assert camera[:2] == pytest.approx(CENTRES[i], abs=1), (a, i)
        _enter(five, b)
        _same(_camera(five, b), camera)
        assert _strip(five, b)._current == i


def test_a_wheel_and_a_drag_in_step2_are_kept(five):
    for other in (0, REGIONS, 1, 3):
        _enter(five, 2)
        mount = five.w._step2_viewer.mount
        before = mount.current_camera()
        F._wheel(mount)
        F._drag(mount, 40, 20)
        moved = mount.current_camera()
        assert moved[2] > before[2] and moved[:2] != pytest.approx(before[:2], abs=1)
        _enter(five, other)
        _same(_camera(five, other), moved)


def test_a_navigator_click_in_step2_is_kept_and_its_rectangle_is_not_step2s(five):
    w = five.w
    _enter(five, 1)
    _enter(five, 2)
    rect = five.nav._current_view_full
    w._on_step1_tissue_navigate(1300, 800)
    F._wheel(w._step2_viewer.mount)
    assert five.nav._current_view_full == rect
    camera = _camera(five, 2)
    assert camera[:2] == pytest.approx((800, 1300), abs=1)
    _enter(five, 1)
    _same(_camera(five, 1), camera)


def test_step2_all_hidden_shares_the_camera_both_ways(five):
    w = five.w
    _enter(five, 2)
    _enter(five, 1)
    w._roi_strip.buttons[1].click()
    F._wheel(w._step1_mount, 2)
    for i in range(3):
        F._show_roi(w._roi_strip, i, False)
    camera = _camera(five, 1)
    _enter(five, 2)
    mount = w._step2_viewer.mount
    assert F._all_black(mount) and mount.paused
    _same(mount.current_camera(), camera)
    F._wheel(mount, 2)
    F._drag(mount, 30, 10)
    moved = mount.current_camera()
    assert moved[2] > camera[2]
    F._show_roi(w._step2_roi_strip, 0, True)
    assert not mount.paused
    _same(mount.current_camera(), moved)
    _enter(five, 3)
    _same(_camera(five, 3), moved)


def test_step2_opened_by_a_show_opens_where_the_user_was(five):
    w = five.w
    _enter(five, 1)
    w._roi_strip.buttons[1].click()
    F._wheel(w._step1_mount, 2)
    camera = _camera(five, 1)
    for i in range(3):
        F._show_roi(w._roi_strip, i, False)
    _enter(five, 2)
    mount = w._step2_viewer.mount
    assert mount.host.stack is None                                # plain black
    F._show_roi(w._step2_roi_strip, 0, True)
    assert mount.host.stack is not None
    _same(mount.current_camera(), camera)


def test_an_input_from_elsewhere_keeps_the_old_overview(five):
    w = five.w
    _enter(five, 2)
    _enter(five, 1)
    w._roi_strip.buttons[2].click()
    camera = _camera(five, 1)
    zarr, w._step2._zarr_path = w._step2._zarr_path, None
    _enter(five, 2)
    assert not w._step2_viewer.shown() and w._step2.overview_widget().isVisible()
    w._step2._zarr_path = zarr                                     # ...and back: opened again, at the shared place
    w._step2_viewer.follow(True)
    assert w._step2_viewer.shown()
    _same(_camera(five, 2), camera)


# ── 2: the first frame of Step2 ──────────────────────────────────────────

class _Layer(QtWidgets.QWidget):
    """Stands for the GPU layer: what each paint would have drawn."""

    def __init__(self, mount):
        super().__init__(mount.host)
        self.mount, self.hidden, self.paints = mount, False, []
        self.resize(50, 50)
        self.show()

    def paintEvent(self, _event):
        self.paints.append((self.hidden, self.mount.current_camera()))


def test_a_repaint_before_any_timer_finds_step2_drawn_and_in_place(five):
    from block01.ui.step1_core_binding import Step1CoreBinding
    w = five.w
    _enter(five, 2)
    mount = w._step2_viewer.mount
    layer = _Layer(mount)
    binding = mock.MagicMock(spec=Step1CoreBinding)
    binding.pause.side_effect = lambda: setattr(layer, "hidden", True)
    binding.resume.side_effect = lambda: setattr(layer, "hidden", False)
    mount.gpu_binding = binding
    try:
        for step, page, i in ((0, w._step0, 0), (REGIONS, w._regions, 1), (3, w._step3, 2)):
            _enter(five, step)
            assert layer.hidden
            _strip(five, step).buttons[i].click()
            viewer._pump(3)
            camera = _camera(five, step)
            layer.paints.clear()
            w._stack.setCurrentWidget(w._step2)
            w._set_step_active(2)
            layer.repaint()                                        # served before the 0 ms timers
            assert layer.paints and not any(hidden for hidden, _c in layer.paints)
            _same(layer.paints[0][1], camera)
            viewer._pump(5)
            _same(mount.current_camera(), camera)
    finally:
        mount.gpu_binding = None


def test_a_hide_that_rebuilds_the_single_roi_picture_keeps_it_still(five):
    w = five.w
    _enter(five, 2)
    mount, strip = w._step2_viewer.mount, w._step2_roi_strip
    provider = mount.host.stack.provider
    del provider._roi_sources, provider._roi_tables                # an old viewer core: one ROI at a time
    mount.viewer._token = provider.source_identity()
    mount.viewer._single_roi_fallback = True
    mount.source_changed = lambda _why: mount.viewer.open("DAPI", single_roi=True)
    strip.buttons[0].click()
    mount.apply_camera(401.37, 333.61, 0.7313)                     # not on whole pixels
    mount.publish_camera("step2")
    camera, stack = mount.current_camera(), mount.host.stack
    F._show_roi(strip, 0, False)
    viewer._pump(5)
    assert mount.host.stack is not stack                           # rebuilt for the next Shown ROI
    _same(mount.current_camera(), camera)


# ── 3: the blocks during a Step2 run ─────────────────────────────────────

def _shape(value):
    """A run's record without its worker and its context."""
    return copy.deepcopy({k: v for k, v in value.items() if k not in ("token", "prev_worker")})


def test_the_blocks_work_during_a_step2_run_and_change_nothing_of_it(step2, monkeypatch):
    from block01.core.regions import lock
    from block01.ui import step2_page
    s, w, page = step2, step2.w, step2.page
    monkeypatch.setattr(lock, "load_saved", lambda *a: {"document": {}} if len(a) == 1 else None)
    five = SimpleNamespace(w=w)
    given = []

    class Worker(H._Worker):
        def __init__(self, **kw):
            given.append((kw, copy.deepcopy(kw)))
            super().__init__(**kw)

        def isRunning(self):
            return True
    monkeypatch.setattr(step2_page, "SegmentMergeWorker", Worker)
    _step0_picture(w)
    k = s.run("cores", "cores", "grid")
    k.begin(1, 3, "A", H.UIDS[0])
    k.tile("A", 0, 3)
    k.done(0, 3)
    k.tile("A", 1, 3)
    assert w._busy_reason() == RUNNING
    drawn = (H._cores(s), H._tiles(s))
    record, snapshots = _shape(page._run_progress), copy.deepcopy(page._run_roi_snapshots)
    core_snapshot, token = copy.deepcopy(page._run_core_snapshot), dict(page._run_token)
    for step in STEPS:
        _enter(five, step)
        w._refresh_roi_lock()
        strip = _strip(five, step)
        assert strip.isEnabled(), step
        strip.buttons[1].click()
        viewer._pump(3)
        assert w._active_roi is w._rois[1]
        camera = _camera(five, step)
        assert camera[:2] == pytest.approx(CENTRES[1], abs=1), step
        for i in (0, 1, 2):
            F._show_roi(strip, i, False)
            assert strip._shown[i] is False, step
            _same(_camera(five, step), camera)
        assert w._active_roi is None
        for i in (2, 1, 0):
            F._show_roi(strip, i, True)
            assert strip._shown[i] is True, step
            _same(_camera(five, step), camera)
        kw, frozen = given[-1]
        assert kw == frozen and page._worker is k and page._run_active
        assert _shape(page._run_progress) == record and page._run_roi_snapshots == snapshots
        assert page._run_core_snapshot == core_snapshot
        assert page._run_token == token == page._run_identity()
        w._stack.setCurrentWidget(page)
        _enter(five, 2)
        assert (H._cores(s), H._tiles(s)) == drawn, step
    # ...and what happens while a ROI is Hidden is recorded for it
    F._show_roi(w._step2_roi_strip, 0, False)
    k.done(1, 3)
    k.tile("A", 2, 3)
    assert "A" not in H._cores(s)
    F._show_roi(w._step2_roi_strip, 0, True)
    assert H._cores(s)["A"] == {"a": "done", "b": "done", "both": "run"}
    k.isRunning = lambda: False
    k.job_finished.emit(k.output_dir, 7)
    assert not page._run_active and w.step2_output["output_dir"] == k.output_dir


def _busy(kind):
    """What `_busy_reason` reads while that job is on."""
    on = SimpleNamespace(isRunning=lambda: True, is_running=lambda: True)
    return {"generate": ("_fusion_worker", on), "save": ("_step0", on), "step4": ("_step4", on),
            "preseg": ("_preseg_job", on), "patches": ("_random_patch_job", on)}[kind]


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("kind", ["generate", "save", "step4", "preseg", "patches"])
def test_every_other_job_still_locks_the_blocks(rig, monkeypatch, kind, beside):
    w = rig.w
    name, on = _busy(kind)
    with monkeypatch.context() as patch:                           # gone before the window closes
        if beside:
            patch.setattr(w._step2, "_worker", on)
            w._refresh_roi_lock()
            assert w._roi_strip.isEnabled() and w._busy_reason() == RUNNING
        if name in ("_step0", "_step4"):
            patch.setattr(getattr(w, name), "_wsi_worker" if kind == "save" else "_worker", on)
        else:
            patch.setattr(w, name, on)
        assert w._busy_reason() not in (None, RUNNING)
        w._refresh_roi_lock()
        strips = (w._step0._roi_strip, w._regions_roi_strip, w._roi_strip, w._step2_roi_strip, w._step3_roi_strip)
        assert not any(s.isEnabled() for s in strips)
        before = w._active_roi
        w._choose_roi(1)
        w._choose_step0_roi(1)
        w._toggle_roi(2, False)
        w._toggle_roi(2, False, step0=True)
        assert w._active_roi is before and not w._disabled_region_ids


# ── 4: Step0's click ─────────────────────────────────────────────────────

@pytest.mark.parametrize("compare", [False, True])
def test_a_step0_click_moves_the_picture_and_nothing_else_does(five, compare):
    w = five.w
    page, strip = w._step0, w._step0._roi_strip
    if compare:
        page._enter_compare_mode()
        viewer._pump(10)
        assert page._compare_mode()
    before = _camera(five, 0)
    F._show_roi(strip, 0, False)                                   # the current one: on to the next
    assert w._active_roi is w._rois[1]
    F._show_roi(strip, 0, True)
    _same(_camera(five, 0), before)
    strip.buttons[2].click()
    camera = _camera(five, 0)
    y0, y1, x0, x1 = BOXES[2]
    w_px, h_px = page._compare_panel_px() if compare else (
        page._full_image_view_box().width(), page._full_image_view_box().height())
    assert camera[:2] == pytest.approx(CENTRES[2], abs=1)
    assert camera[2] == pytest.approx(min(w_px, h_px) / max(y1 - y0, x1 - x0), rel=0.02)
    shot = w._camera_owner.current(w._camera_dataset(0))
    _same(shot.camera, camera)
    page.apply_camera_snapshot(300.0, 400.0, camera[2] * 2)
    strip.buttons[2].click()                                       # the current one again
    _same(_camera(five, 0), camera)


def test_a_patch_in_step0_goes_to_the_patch(five, monkeypatch):
    w = five.w
    page = w._step0
    asked = []
    monkeypatch.setattr(page, "publish_camera", lambda reason="", jump=False: asked.append(reason))
    page.patches = [(1000, 1100, 500, 600)]                        # in the third ROI
    page._select_patch(0)
    assert w._active_roi is w._rois[2]
    assert _camera(five, 0)[:2] == pytest.approx((550, 1050), abs=1)
    assert asked == ["step0-patch"]
