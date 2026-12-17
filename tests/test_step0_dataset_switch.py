"""Cross-dataset correctness for the Step0 Background Correction page.

Three separate guarantees, tested separately because they fail separately:

  1. A committed switch CLEARS the previous dataset -- no pixels, metrics or
     caches of dataset A survive into dataset B, not even until B's first
     result arrives.
  2. The dataset GENERATION, captured when a worker is created, drops every
     late signal that worker emits after the switch. This is about state
     mutation, not about resources.
  3. `_stop_bg_workers` releases the RESOURCES: it requests a stop and then
     waits for the thread to actually finish, and reports what did not.
     A thread that refuses to finish aborts the switch instead of being
     abandoned or destroyed while running.

Plus: the load is transactional -- a failure before the commit point leaves
dataset A fully loaded and displayed.

Own module (not appended to test_step0_background_correction_tab.py) for the
same reason test_step0_full_image.py is: that file already builds 32
`Step0Page` instances and more pages tip a whole-file run into the known
pyqtgraph/offscreen segfault.

No sleeps anywhere: the fake workers block on `threading.Event`.
"""

import gc
import os
import threading

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("block01.qt")

from block01.qt import QtCore  # noqa: E402

from block01.ui.step0 import step0_page as sp  # noqa: E402

from test_step0_background_correction_tab import (  # noqa: E402
    _GpuPathLoader,
    app,            # noqa: F401  (pytest fixture)
)


# ── helpers ───────────────────────────────────────────────────────────────

class _RecordingExploreTab:
    """Stands in for Step0ExploreTab and records WHEN it was rebound.

    `set_dataset` snapshots the page's loader identity, which is what makes
    the ordering assertion possible: the old stack must be torn down while
    the page still holds the OLD loader.
    """

    def __init__(self, page):
        self._page = page
        self.calls = []          # [(path, loader_at_call_time)]
        self.released = []
        self.shown = []          # [(channel, method, params)]
        self.stack = None

    def set_dataset(self, path):
        self.calls.append((path, getattr(self._page, "loader", None)))

    def show_source(self, channel, method, params=(), **_kw):
        # The landing view opens the full image at the end of every load, so
        # a stand-in for the Explore tab has to be able to be asked for one.
        self.shown.append((channel, method, tuple(params)))
        return True

    def release_for_production(self, reason, keep_picture=False):
        self.released.append(reason)

    def teardown(self, **_kw):
        pass


class _BlockingWorker(QtCore.QThread):
    """A real QThread that runs until it is told to stop.

    `stop()`/`cancel()` are the two spellings the page uses (batch/preview vs
    preload); both release the thread, and both record that they were called.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._release = threading.Event()
        self.started_running = threading.Event()
        self.stop_calls = []

    def run(self):
        self.started_running.set()
        self._release.wait(30)

    def stop(self):
        self.stop_calls.append("stop")
        self._release.set()

    def cancel(self):
        self.stop_calls.append("cancel")
        self._release.set()

    def start_and_wait_until_running(self):
        self.start()
        assert self.started_running.wait(10)
        return self


class _UnstoppableWorker(_BlockingWorker):
    """Stop is requested and observed, but the thread reports NOT finished.

    Overriding `wait` (rather than actually hanging a thread) keeps the test
    deterministic: what is under test is the page's reaction to
    `wait() == False`, not the OS scheduler.
    """

    def wait(self, *_a, **_kw):          # noqa: D102
        self._release.set()              # never leave a real thread running
        super().wait(10000)
        return False


@pytest.fixture(autouse=True)
def _collect_before_the_flush():
    """Collect this module's dead Qt objects BEFORE anything is flushed.

    Every test here builds a Step0Page, loads a second dataset into it and
    then simply drops it: the page dies by refcount when the test's frame
    does, and pyqtgraph's `GraphicsScene` -- a Python object in a reference
    cycle -- outlives the view that owned it, still holding items that are
    already gone. The repo-wide fixture flushes the event loop FIRST (for a
    different crash: a queued slot delivered to an object the collection
    then destroys), and that flush delivers the scene's pending update into
    those dead items -- a segfault in `QGraphicsScene::itemsBoundingRect`.

    Collecting first takes the scene down WITH its items, so there is no
    half-dead scene left for the flush to walk. Module-local because the
    ordering it needs is the opposite of the repo-wide one, and autouse
    fixtures declared here tear down before those from the conftest, which
    is exactly the slot this needs.
    """
    yield
    gc.collect()


def _fresh_page(tmp_path, monkeypatch, loader=None):
    """A page in the state 'dataset A is loaded and displayed'."""
    page = sp.Step0Page()
    page.loader = loader if loader is not None else _GpuPathLoader()
    page.ome_path = str(tmp_path / "A.tif")
    page.patches = [(0, 32, 0, 32)]
    page.current_patch_idx = 0
    page.nucleus_channel = "DAPI"
    page._rebuild_channel_list()
    page.current_channel = "CD3"
    return page


def _display_a_payload(page):
    """Put dataset A's pixels and metrics on screen, the way a finished
    patch does -- by driving the page's own patch-done slot."""
    disp = np.linspace(0.0, 1.0, 32 * 32, dtype=np.float32).reshape(32, 32)
    metrics = {"snr": 4.0, "bg_cv": 0.25}
    payload = {
        "original_disp": disp, "tophat_disp": disp, "cucim_disp": disp,
        "original_metrics": metrics, "tophat_metrics": metrics,
        "cucim_metrics": metrics,
        "nucleus_disp": None,
    }
    page._on_batch_patch_done("CD3", 0, payload)
    page._process_completed = True
    page._computed_channels = {"CD3"}
    assert page._last_payload is payload
    return payload


def _switch_to_b(page, tmp_path, monkeypatch, *, new_loader=None, raises=None):
    """Drive the real `_reload_from_paths` for a second dataset.

    Only two things are stubbed, and neither belongs to this round's
    behaviour: the loader constructor (no OME-TIFF on disk) and the
    post-commit navigator auto-open / overview repaint, which pull in
    unrelated widget machinery.

    """
    b = tmp_path / "B.tif"
    b.write_bytes(b"not-really-a-tiff")
    made = new_loader if new_loader is not None else _GpuPathLoader()

    def _ctor(*_a, **_kw):
        if raises is not None:
            raise raises
        return made

    monkeypatch.setattr(sp, "OMETIFFLoader", _ctor)
    warnings = []
    monkeypatch.setattr(sp.QMessageBox, "warning",
                        lambda *a, **k: warnings.append(a[1:3]))
    monkeypatch.setattr(sp.QMessageBox, "critical",
                        lambda *a, **k: warnings.append(a[1:3]))
    monkeypatch.setattr(sp.QMessageBox, "information",
                        lambda *a, **k: warnings.append(a[1:3]))
    monkeypatch.setattr(type(page), "_auto_open_tissue_navigator",
                        lambda self: None)
    monkeypatch.setattr(type(page.overview), "_load_overview",
                        lambda self: None)
    page._ome_path_edit.setText(str(b))
    page._out_path_edit.setText(str(tmp_path / "out"))
    page._reload_from_paths()
    return made, warnings


# ── 1. the switch clears dataset A ────────────────────────────────────────

def test_a_committed_switch_clears_pixels_metrics_and_caches(app, tmp_path,
                                                             monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    _display_a_payload(page)
    page._preview_cache[("CD20", 0)] = {"original_metrics": {"snr": 1,
                                                             "bg_cv": 1}}
    page._preload_scheduler().put((0, 4, 0, 4), "CD3",
                                 np.zeros((4, 4), np.float32))
    # Dataset A's batch selection: CD3 ticked, cucim. B has a CD3 too.
    page._channel_methods = {"CD3": "cucim"}
    page._channel_colors = {"CD3": (1.0, 0.0, 0.0)}
    # A's result is what the page is holding. It is no longer PAINTED into
    # three ImageItems of the page's own -- the viewing area is the full
    # image or three tile viewers, and neither is a place to put a patch --
    # but it is still the payload the metrics and the display seed read.
    assert page._last_payload is not None
    assert "SNR" in page._metrics_original.text()

    _switch_to_b(page, tmp_path, monkeypatch)

    assert page._last_payload is None
    assert "—" in page._metrics_original.text()
    assert "—" in page._metrics_tophat.text()
    assert "—" in page._metrics_cucim.text()
    assert page._preview_status.text().startswith("Select a channel")
    assert page._preview_cache == {}
    # The patch reads belonged to dataset A: dropped by identity, not waited
    # for (a read inside the loader cannot be interrupted).
    assert page._preload.resident((0, 4, 0, 4), "CD3") is None
    assert page._computed_channels == set()
    assert page._process_completed is False
    # Channel names repeat across datasets: B must not inherit A's ticks.
    assert page._channel_methods == {}
    # ...but a display preference is not dataset state and is left alone.
    assert page._channel_colors == {"CD3": (1.0, 0.0, 0.0)}
    assert page._full_image_source == "original"
    # Full-image-first: a committed switch LANDS on the new slide's full
    # image, and the compare strip -- a whole second backend holding the
    # OLD slide's provider, three controllers, their tile pools and two
    # caches whose keys carry a channel and a method but say nothing about
    # which SLIDE they came from -- is torn down entirely.
    assert page._compare_mode() is False
    assert page._compare_strip_widget.built is False
    assert page._compare_strip_widget.stacks is None
    assert page._compare_opened is False
    assert page._compare_entry_full_camera is None


def test_the_clearing_happens_before_the_new_loader_is_bound(app, tmp_path,
                                                             monkeypatch):
    """Not just 'ends up clear': A's pixels must be gone before B exists."""
    page = _fresh_page(tmp_path, monkeypatch)
    _display_a_payload(page)
    seen = {}
    real = type(page)._reset_dataset_view_state

    def spy(self):
        seen["loader_at_reset"] = self.loader
        return real(self)

    monkeypatch.setattr(type(page), "_reset_dataset_view_state", spy)
    old_loader = page.loader
    made, _ = _switch_to_b(page, tmp_path, monkeypatch)

    assert seen["loader_at_reset"] is old_loader
    assert page.loader is made


# ── 2. generation captured at creation drops late signals ────────────────

_LATE_CALLS = [
    ("channel_patch_done", "_on_batch_patch_done",
     ("CD3", 0, {"original_disp": None, "tophat_disp": None,
                 "cucim_disp": None,
                 "original_metrics": {"snr": 9.0, "bg_cv": 9.0},
                 "tophat_metrics": {"snr": 9.0, "bg_cv": 9.0},
                 "cucim_metrics": {"snr": 9.0, "bg_cv": 9.0}})),
    ("channel_done", "_on_batch_channel_done", ("CD3",)),
    ("all_done", "_on_batch_all_done", ()),
    ("progress", "_on_batch_progress", (1, 2, "stale progress")),
    ("error_signal", "_on_batch_error", ("__global__", 0, "stale error")),
    ("canceled", "_on_batch_canceled", ()),
    # A finished preload READ is no longer a page slot per channel: the
    # scheduler owns the array and the page is only told one arrived. The
    # stale-generation case is covered by `preload_loaded` here and, on the
    # scheduler's own side, by
    # `test_step0_preload_scheduler.py::test_a_read_in_flight_when_the_dataset_changes_is_not_kept`.
    ("preload_loaded", "_on_preload_loaded",
     ({"dataset_gen": 0, "bbox": (0, 4, 0, 4), "channel": "CD3",
       "array": np.ones((4, 4), np.float32)},)),
]


@pytest.mark.parametrize(("label", "slot_name", "args"), _LATE_CALLS,
                         ids=[c[0] for c in _LATE_CALLS])
def test_a_late_signal_from_the_old_dataset_cannot_write_page_state(
        app, tmp_path, monkeypatch, label, slot_name, args):
    page = _fresh_page(tmp_path, monkeypatch)
    _display_a_payload(page)
    # Connection time: this is where the generation is captured.
    late = page._gen_slot(getattr(page, slot_name))

    _switch_to_b(page, tmp_path, monkeypatch)
    page.current_channel = "CD3"
    page.current_patch_idx = 0
    status_before = page._proc_status.text()

    late(*args)

    assert page._preview_cache == {}
    assert page._preload is None or page._preload.stats()["resident"] == 0
    assert page._last_payload is None
    assert page._process_completed is False
    assert page._computed_channels == set()
    assert "—" in page._metrics_original.text()
    assert page._preview_status.text().startswith("Select a channel")
    assert page._proc_status.text() == status_before


def test_the_current_generations_slot_still_delivers(app, tmp_path,
                                                     monkeypatch):
    """The guard must reject the OLD generation only -- proving the previous
    test is not passing because every slot is dead."""
    page = _fresh_page(tmp_path, monkeypatch)
    _switch_to_b(page, tmp_path, monkeypatch)
    page.patches = [(0, 32, 0, 32)]
    fresh = page._gen_slot(page._on_batch_all_done)

    fresh()

    assert page._process_completed is True


def test_a_late_wsi_finish_cannot_rebind_the_new_datasets_loader(
        app, tmp_path, monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    late = page._gen_slot(
        lambda path, decisions: page._on_wsi_finished({}, path, decisions))
    made, _ = _switch_to_b(page, tmp_path, monkeypatch)

    late(str(tmp_path / "stale.zarr"), {"CD3": "tophat"})

    assert made._corrected_zarr_path is None
    assert made._corrected_decisions == {}


def test_a_late_preview_result_cannot_write_the_new_datasets_display(
        app, tmp_path, monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    late = page._gen_slot(page._on_preview_ready)
    _switch_to_b(page, tmp_path, monkeypatch)
    page.current_channel = "CD3"
    disp = np.ones((8, 8), np.float32)
    metrics = {"snr": 7.0, "bg_cv": 7.0}

    late(page._preview_req_id, {"original_disp": disp, "tophat_disp": disp,
                                "cucim_disp": disp, "nucleus_disp": None,
                                "original_metrics": metrics,
                                "tophat_metrics": metrics,
                                "cucim_metrics": metrics})

    assert page._last_payload is None
    assert page._preview_cache == {}


def test_every_batch_worker_signal_is_connected_through_a_generation_slot(
        app, tmp_path, monkeypatch):
    """Behavioural, not source-shaped: start a real correction worker, bump
    the generation the way a switch does, then emit each of its signals and
    require that none of them writes the page.

    Driven through `_process_current_channel` since on-demand computing was
    removed (a row click no longer starts anything): the Per-Channel Process
    path is now the shortest real route to a live `BatchProcessWorker` with
    the full signal set connected.
    """
    page = _fresh_page(tmp_path, monkeypatch)

    class _IdleBatch(QtCore.QThread):
        channel_patch_done = QtCore.Signal(str, int, dict)
        channel_done = QtCore.Signal(str)
        all_done = QtCore.Signal()
        progress = QtCore.Signal(int, int, str)
        error_signal = QtCore.Signal(str, int, str)
        canceled = QtCore.Signal()

        def __init__(self, *_a, **kw):
            super().__init__(kw.get("parent"))

        def run(self):
            return

    monkeypatch.setattr(sp, "BatchProcessWorker", _IdleBatch)
    page._process_current_channel()
    worker = page._batch_worker

    page._dataset_gen += 1          # what the commit block does
    status_before = page._proc_status.text()
    payload = {"original_disp": None, "tophat_disp": None, "cucim_disp": None,
               "original_metrics": {"snr": 3.0, "bg_cv": 3.0},
               "tophat_metrics": {"snr": 3.0, "bg_cv": 3.0},
               "cucim_metrics": {"snr": 3.0, "bg_cv": 3.0}}
    worker.channel_patch_done.emit("CD3", 0, payload)
    worker.channel_done.emit("CD3")
    worker.all_done.emit()
    worker.progress.emit(1, 2, "stale")
    worker.error_signal.emit("__global__", 0, "stale")
    worker.canceled.emit()
    app.processEvents()

    assert page._preview_cache == {}
    assert page._last_payload is None
    assert page._process_completed is False
    assert page._proc_status.text() == status_before


# ── 3. real workers are stopped AND waited ───────────────────────────────

def test_live_workers_are_stopped_waited_and_their_handles_released(
        app, tmp_path, monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    batch = _BlockingWorker(page).start_and_wait_until_running()
    ondemand = _BlockingWorker(page).start_and_wait_until_running()
    preview = _BlockingWorker(page).start_and_wait_until_running()
    page._batch_worker = batch
    page._ondemand_workers = [ondemand]
    page._preview_worker = preview

    _switch_to_b(page, tmp_path, monkeypatch)

    for w in (batch, ondemand, preview):
        assert w.stop_calls == ["stop"]
    for w in (batch, ondemand, preview):
        assert not w.isRunning()                 # waited, not just requested
    # The preload scheduler is deliberately NOT in this list: it is cancelled
    # by identity and never joined from the GUI thread. A reader inside the
    # loader cannot be interrupted, and waiting for it here is exactly the
    # freeze the scheduler replaced.
    assert page._batch_worker is None
    assert page._preview_worker is None
    assert page._ondemand_workers == []


def test_finished_ondemand_workers_are_pruned_without_error(app, tmp_path,
                                                            monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    done = _BlockingWorker(page).start_and_wait_until_running()
    done.stop()
    assert done.wait(10000)
    page._ondemand_workers = [done]

    assert page._stop_bg_workers() == []
    assert page._ondemand_workers == []
    assert done.stop_calls == ["stop"]           # not stopped a second time


def test_a_thread_that_will_not_finish_aborts_the_switch(app, tmp_path,
                                                         monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    payload = _display_a_payload(page)
    old_loader = page.loader
    gen_before = page._dataset_gen
    stubborn = _UnstoppableWorker(page).start_and_wait_until_running()
    page._batch_worker = stubborn

    made, warnings = _switch_to_b(page, tmp_path, monkeypatch)

    assert page.loader is old_loader             # dataset A still valid
    assert page.loader is not made
    assert page._dataset_gen == gen_before       # generation did NOT move
    assert page._last_payload is payload         # A still displayed
    assert page._batch_worker is stubborn        # handle kept, not abandoned
    assert any("did not stop" in str(m) for pair in warnings for m in pair)
    stubborn.stop()
    assert QtCore.QThread.wait(stubborn, 10000)


# ── 4. transactional loading ─────────────────────────────────────────────

def test_a_failed_new_loader_leaves_the_current_dataset_valid(app, tmp_path,
                                                              monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    payload = _display_a_payload(page)
    old_loader = page.loader
    old_path = page.ome_path
    gen_before = page._dataset_gen

    _switch_to_b(page, tmp_path, monkeypatch,
                 raises=RuntimeError("corrupt OME-TIFF"))

    assert page.loader is old_loader
    assert page.ome_path == old_path
    assert page._dataset_gen == gen_before
    assert page._last_payload is payload
    assert "SNR" in page._metrics_original.text()
    assert page._computed_channels == {"CD3"}


def test_a_running_whole_slide_correction_refuses_the_switch(app, tmp_path,
                                                             monkeypatch):
    """WsiCorrectionWorker has no stop that preserves the zarr it is writing,
    so the page refuses the switch rather than racing it."""
    page = _fresh_page(tmp_path, monkeypatch)
    old_loader = page.loader
    gen_before = page._dataset_gen
    wsi = _BlockingWorker(page).start_and_wait_until_running()
    page._wsi_worker = wsi

    made, warnings = _switch_to_b(page, tmp_path, monkeypatch)

    assert page.loader is old_loader
    assert page.loader is not made
    assert page._dataset_gen == gen_before
    assert wsi.stop_calls == []                  # never asked to stop
    assert any("whole-slide" in str(m) for pair in warnings for m in pair)
    wsi.stop()
    assert wsi.wait(10000)


def test_the_old_loaders_corrected_store_is_released(app, tmp_path,
                                                     monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    page.loader.set_corrected_zarr_store(str(tmp_path / "a.zarr"),
                                         {"CD3": "tophat"})
    old_loader = page.loader

    _switch_to_b(page, tmp_path, monkeypatch)

    assert old_loader._corrected_zarr_path is None
    assert old_loader._corrected_decisions == {}


def test_an_open_full_image_is_unbound_before_the_new_dataset_is_bound(
        app, tmp_path, monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    tab = _RecordingExploreTab(page)
    page._explore_tab = tab
    page._full_image_source = "tophat"
    page._set_compare_mode(True)
    old_loader = page.loader

    made, _ = _switch_to_b(page, tmp_path, monkeypatch)

    # First call unbinds (path None) and happens while the OLD loader is
    # still the page's loader; only afterwards is the new path bound.
    assert tab.calls[0] == (None, old_loader)
    assert tab.calls[-1][0] == page.ome_path
    assert tab.calls[-1][1] is made
    assert page._compare_mode() is False, (
        "a snapshot of the previous slide must not survive the switch")
    assert page._full_image_source == "original"
    # ...and it was reopened for the NEW dataset, as Original.
    assert tab.shown and tab.shown[-1][1] is None


# ── the queued-signal case ────────────────────────────────────────────────
#
# Every other generation test either calls the wrapper directly or emits
# from the GUI thread. Neither exercises the claim the design actually
# rests on: that a signal ALREADY SITTING IN QT'S QUEUE when the switch
# happens is dropped. Here the worker thread emits first, the GUI thread
# deliberately does not pump the event loop, the generation moves, and only
# then are events processed.

class _EmitOnceBatch(QtCore.QThread):
    """Emits one full set of signals from the WORKER thread, then stops.

    The cross-thread connections the page makes are queued connections, so
    every emit below parks in the GUI thread's event queue until someone
    pumps it -- which is exactly the window under test.
    """

    channel_patch_done = QtCore.Signal(str, int, dict)
    channel_done = QtCore.Signal(str)
    all_done = QtCore.Signal()
    progress = QtCore.Signal(int, int, str)
    error_signal = QtCore.Signal(str, int, str)
    canceled = QtCore.Signal()

    PAYLOAD = {"original_disp": None, "tophat_disp": None, "cucim_disp": None,
               "original_metrics": {"snr": 8.0, "bg_cv": 8.0},
               "tophat_metrics": {"snr": 8.0, "bg_cv": 8.0},
               "cucim_metrics": {"snr": 8.0, "bg_cv": 8.0}}

    def __init__(self, *_a, **kw):
        super().__init__(kw.get("parent"))
        self.emitted = threading.Event()

    def run(self):
        self.channel_patch_done.emit("CD3", 0, dict(self.PAYLOAD))
        self.channel_done.emit("CD3")
        self.progress.emit(1, 2, "queued progress")
        self.all_done.emit()
        self.error_signal.emit("__global__", 0, "queued error")
        self.canceled.emit()
        self.emitted.set()

    def stop(self):
        pass


def _start_a_worker_that_has_already_emitted(page, monkeypatch):
    monkeypatch.setattr(sp, "BatchProcessWorker", _EmitOnceBatch)
    page._process_current_channel()
    worker = page._batch_worker
    # Block the GUI thread WITHOUT pumping events: the emits land in the
    # queue and stay there.
    assert worker.emitted.wait(10)
    assert worker.wait(10000)
    return worker


def test_signals_already_queued_when_the_generation_moves_are_dropped(
        app, tmp_path, monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    _start_a_worker_that_has_already_emitted(page, monkeypatch)
    status_before = page._proc_status.text()
    # Proof that they really are still queued and not already delivered:
    assert page._preview_cache == {}

    page._dataset_gen += 1          # what the commit block does
    app.processEvents()             # NOW the queued signals are delivered

    assert page._preview_cache == {}
    assert page._last_payload is None
    assert page._process_completed is False
    assert page._computed_channels == set()
    assert "—" in page._metrics_original.text()
    assert page._proc_status.text() == status_before


def test_the_same_queued_signals_do_arrive_when_the_generation_holds(
        app, tmp_path, monkeypatch):
    """Control for the test above: without the generation bump the very same
    queued emits DO reach the page. Otherwise that test would pass on a
    connection that never delivers anything."""
    page = _fresh_page(tmp_path, monkeypatch)
    _start_a_worker_that_has_already_emitted(page, monkeypatch)

    app.processEvents()

    # One footprint per signal, so a connection that quietly went missing
    # is visible rather than masked by whichever handler wrote last.
    assert ("CD3", 0) in page._preview_cache          # channel_patch_done
    assert "CD3" in page._computed_channels           # channel_done
    assert page._process_completed is True            # all_done
    assert page._last_payload is not None
    assert "8.00" in page._metrics_original.text()
    assert page._proc_pbar.value() == 100             # progress, then all_done
    assert not page._proc_pbar.isVisible(), "the headless bar came up as a window"
    # error_signal and canceled both write the status line; canceled is
    # emitted last, so it is the one that shows.
    assert page._proc_status.text() == "Stopped."


# ── dataset-scoped state that is not pixels ──────────────────────────────
#
# Four more things are keyed by channel NAME or patch/ROI BBOX, both of
# which repeat across slides. Inheriting them is not a cosmetic glitch: two
# of them decide where dataset B's OUTPUTS get written and which pixel
# source its calibration is derived from.

def test_a_forced_channel_source_does_not_survive_into_the_next_dataset(
        app, tmp_path, monkeypatch):
    """A's CD3 is forced to raw_ome even though corrected pixels exist. B has
    a CD3 with corrected pixels too -- it must fall back to AUTO-detection
    (corrected_zarr), not inherit A's override.

    Driven through the real save-path stamper, so what is asserted is the
    resolved source identity, not just an empty dict.
    """
    zarr = pytest.importorskip("zarr")
    from block01.core.bg_correction import stamp_corrected_channel_identity

    def _corrected(name):
        path = str(tmp_path / name)
        root = zarr.open_group(path, mode="w")
        g = root.create_group("ROI_1")
        g.attrs["bbox_fullres"] = [0, 64, 0, 64]
        ds = g.create_dataset("CD3", data=np.ones((64, 64), np.float32))
        stamp_corrected_channel_identity(
            ds, "CD3", channel_index=1, correction_method="tophat",
            roi_name="ROI_1", roi_bbox_fullres=[0, 64, 0, 64])
        return path

    class _Loader(_GpuPathLoader):
        filepath = "/data/raw.ome.tif"

    loader_a = _Loader()
    loader_a._corrected_zarr_path = _corrected("a_corrected.zarr")
    page = _fresh_page(tmp_path, monkeypatch, loader=loader_a)
    page.patches = [(0, 64, 0, 64)]

    def _cfg():
        return {"channels": {"CD3": {"min": 0.0, "max": 1.0}},
                "source_policy": {"preview_only": True, "step2_ready": False}}

    page.set_channel_source_request("CD3", "raw_ome")
    cfg_a = _cfg()
    page._apply_source_aware_identity(cfg_a)
    assert (cfg_a["channels"]["CD3"]["calibration_source_identity"]
            ["actual_source_kind"]) == "raw_ome"          # override in force

    loader_b = _Loader()
    _switch_to_b(page, tmp_path, monkeypatch, new_loader=loader_b)
    page.patches = [(0, 64, 0, 64)]
    page.current_patch_idx = 0
    # B's own corrected pixels, produced by B's own Save. (The load path
    # clears the new loader's corrected store, so this is the only way B can
    # have one -- which is exactly the realistic sequence.)
    loader_b.set_corrected_zarr_store(_corrected("b_corrected.zarr"),
                                      {"CD3": "tophat"})

    assert page._channel_source_requests == {}
    cfg_b = _cfg()
    page._apply_source_aware_identity(cfg_b)
    assert (cfg_b["channels"]["CD3"]["calibration_source_identity"]
            ["actual_source_kind"]) == "corrected_zarr"   # auto again


def test_the_next_dataset_cannot_reuse_the_previous_roi_context_at_the_same_bbox(
        app, tmp_path, monkeypatch):
    """The reuse signature is (mode, first ROI bbox) -- it does not mention
    the dataset. B drawing an ROI where A had one must not reuse A's
    roi_context, or B's outputs land in A's roi_dir."""
    page = _fresh_page(tmp_path, monkeypatch)
    rois = [{"bbox_fullres": [0, 64, 0, 64], "name": "ROI_1"}]
    page._roi_context = {"roi_id": "A_20260101_000000",
                         "roi_dir": str(tmp_path / "A_roi"),
                         "step_dirs": {"step0": str(tmp_path / "A_roi" / "step0")}}
    page._roi_context_sig = page._roi_context_signature(rois)
    sig_a = page._roi_context_sig

    _switch_to_b(page, tmp_path, monkeypatch)

    assert page._roi_context is None
    assert page._roi_context_sig is None
    # Same bbox on B -> same signature, so ONLY the cleared context stops the
    # reuse branch. Show that the reuse condition is now false.
    assert page._roi_context_signature(rois) == sig_a
    reuse = (page._roi_context is not None
             and page._roi_context_sig == page._roi_context_signature(rois))
    assert reuse is False


def test_the_last_saved_remap_path_does_not_survive_into_the_next_dataset(
        app, tmp_path, monkeypatch):
    """MainWindow prefers this exact path over re-resolving, so A's path would
    feed A's remap config to B's Step1."""
    page = _fresh_page(tmp_path, monkeypatch)
    page._last_saved_remap_path = str(tmp_path / "A_roi" / "channel_remap.json")

    _switch_to_b(page, tmp_path, monkeypatch)

    # "" is exactly what MainWindow's getattr default is, i.e. "nothing
    # remembered" -- not a path that merely does not exist.
    assert page._last_saved_remap_path == ""


def test_a_committed_switch_lands_on_the_new_slides_dapi(app, tmp_path,
                                                         monkeypatch):
    """The landing is the same whether the slide is the first one or the
    tenth: DAPI, with no marker chosen. A switch that kept the previous
    slide's marker would be answering a question the user asked about a
    different image -- and channel names repeat across datasets, so the
    answer would even look plausible."""
    page = _fresh_page(tmp_path, monkeypatch)
    page._on_channel_selected_by_id("CD20")
    assert page.current_channel == "CD20"

    _switch_to_b(page, tmp_path, monkeypatch)

    assert page.current_channel == "DAPI"
    assert page._showing_nucleus() is True
    assert page._inspector_channel is None
    assert page._channel_list.currentRow() == page._channel_order.index("DAPI")
    # ...and the correction switch is shut over it, as it is over any DAPI.
    assert not page._full_method_buttons["tophat"].isEnabled()
    assert not page._full_method_buttons["cucim"].isEnabled()


def test_a_slide_that_comes_back_shows_its_ticked_marker(app, tmp_path, monkeypatch):
    """Acceptance 2026-11-02: a marker ticked on slide A, a switch to B and
    back to A -- the tick is remembered with A, and the ticked Step0 marker is
    the selected one (user ruling 2026-10-27), so A comes back ON it: the row,
    the selection and the picture agree. Before, A landed on DAPI with CD20
    still ticked and nothing drawing it."""
    page = _fresh_page(tmp_path, monkeypatch)
    a = tmp_path / "A.tif"
    a.write_bytes(b"not-really-a-tiff")
    page._ome_path_edit.setText(str(a))
    page._out_path_edit.setText(str(tmp_path / "out"))
    _switch_to_b(page, tmp_path, monkeypatch)         # (the helper's switch, to B)
    page._ome_path_edit.setText(str(a))
    page._reload_from_paths()                         # A, bound for real
    page._channel_rows["CD20"]["checkbox"].setChecked(True)
    assert page.current_channel == "CD20"
    _switch_to_b(page, tmp_path, monkeypatch)
    assert page.current_channel == "DAPI"             # B: a fresh slide, DAPI
    page._ome_path_edit.setText(str(a))
    page._out_path_edit.setText(str(tmp_path / "out"))
    page._reload_from_paths()
    state = page.display.state
    assert state.display_visible("CD20") is True
    assert page.current_channel == "CD20"
    assert state.selected_channel() == "CD20"
    assert page._channel_list.currentRow() == page._channel_order.index("CD20")


# ── a pasted path in quotes (user 2026-12-17) ────────────────────────────

def test_the_path_helpers_remove_one_pair_of_surrounding_quotes():
    f = sp._unquoted_path
    assert f('"C:\\My Slides\\a b.tif"') == "C:\\My Slides\\a b.tif"
    assert f("  '/data/my slides/a b.tif'  ") == "/data/my slides/a b.tif"
    assert f("/data/plain.tif") == "/data/plain.tif"
    assert f("/data/it's.tif") == "/data/it's.tif"          # inner quote kept
    assert f('"/data/a.tif\'') == '"/data/a.tif\''           # unmatched: kept
    assert f('""') == ""
    assert f('"/data/name ends with space "') == "/data/name ends with space "   # inside kept


@pytest.mark.parametrize("q", ['"', "'"])
def test_a_quoted_pasted_path_with_spaces_loads(app, tmp_path, monkeypatch, q):
    page = _fresh_page(tmp_path, monkeypatch)
    folder = tmp_path / "my slides"
    folder.mkdir()
    b = folder / "slide B.tif"
    b.write_bytes(b"not-really-a-tiff")
    seen = []

    def _ctor(path, *_a, **_kw):
        seen.append(path)
        return _GpuPathLoader()

    monkeypatch.setattr(sp, "OMETIFFLoader", _ctor)
    warnings = []
    for name in ("warning", "critical", "information"):
        monkeypatch.setattr(sp.QMessageBox, name, lambda *a, **k: warnings.append(a[1:3]))
    monkeypatch.setattr(type(page), "_auto_open_tissue_navigator", lambda self: None)
    monkeypatch.setattr(type(page.overview), "_load_overview", lambda self: None)
    out = tmp_path / "my out"
    page._ome_path_edit.setText(f"{q}{b}{q}")
    page._out_path_edit.setText(f" {q}{out}{q} ")
    page._reload_from_paths()
    assert not any(w and w[0] == "File not found" for w in warnings), warnings
    assert seen and seen[0] == str(b)
    assert page._ome_path_edit.text() == str(b)
    assert page._out_path_edit.text() == str(out)
    assert sp.OUTPUT_DIR == str(out)


def test_editing_finished_unquotes_the_output_dir_field(app, tmp_path, monkeypatch):
    page = _fresh_page(tmp_path, monkeypatch)
    page._out_path_edit.setText('"/data/my out"')
    page._out_path_edit.editingFinished.emit()
    assert page._out_path_edit.text() == "/data/my out"
    page._ome_path_edit.setText("'/data/my slides/a b.tif'")
    page._ome_path_edit.editingFinished.emit()
    assert page._ome_path_edit.text() == "/data/my slides/a b.tif"
