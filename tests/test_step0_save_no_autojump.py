"""step0-remove-auto-advance: Save is save-only (no auto-jump to Step1) and the
redundant Next button is gone.

#9: _on_step0_complete still performs the Step0->Step1 DATA handoff (state Step1
reads) but no longer navigates. #11: the Next button is removed; navigation is via
the step names. Qt offscreen.
"""

import pytest

pytest.importorskip("block01.qt")


@pytest.fixture(scope="module")
def app():
    from block01.qt import QtWidgets
    a = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    return a


class _FakeLoader:
    def __init__(self):
        self.filepath = "/x.ome.tif"
        self.shape = (100, 100)
        self.ch_map = {"DAPI": 0, "CD68": 1}
        self._cfg = None
        self._zarr = None

    def channel_names(self):
        return ["DAPI", "CD68"]

    def set_correction_config(self, c):
        self._cfg = c

    def set_corrected_zarr_store(self, path, decisions):
        self._zarr = (path, decisions)


def _payload():
    return {
        "loader": _FakeLoader(),
        "patches": [(0, 50, 0, 50)],
        "rois": [{"name": "R1"}],
        "correction_config": {"method_params": {}},
        "corrected_zarr_path": "/x/corrected_channels.zarr",
        "corrected_decisions": {"CD68": "tophat"},
        "ome_tiff_path": "/x.ome.tif",
        "step1_dir": "/tmp/s1", "step2_dir": "/tmp/s2", "output_dir": "/tmp",
        "panel_groups": {}, "panel_nucleus": None,
    }


@pytest.fixture()
def window(app, monkeypatch):
    from block01.ui.main_window import MainWindow
    w = MainWindow()
    # isolate the navigation/handoff-state logic from the deep Step1 ROI loader
    # (its own concern; unchanged here) so the test targets save-vs-jump.
    monkeypatch.setattr(type(w), "_load_step0_roi_result",
                        lambda self, *a, **k: True)
    w._stack.setCurrentIndex(0)
    w._current_step = 0
    yield w
    w.close()


# ── #9: SAVE-ONLY — handoff state set, but NO auto-jump ───────────────────────
def test_step0_complete_sets_handoff_state(window):
    window._on_step0_complete(_payload())
    # the Step0->Step1 data handoff state Step1 reads is still set
    assert window.step0_done is True
    assert window.loader is not None
    assert window._step1_context_ready is True
    # The in-memory payload is only a loader hint.  The authoritative reader
    # (stubbed in this save-only test) owns correction/store state.
    assert window._corrected_zarr_path == ""
    assert window._corrected_decisions == {}
    assert window.loader._cfg is None
    assert window.loader._zarr is None


def test_step0_complete_does_not_auto_jump(window):
    assert window._stack.currentIndex() == 0          # in Step0 before
    window._on_step0_complete(_payload())
    assert window._stack.currentIndex() == 0          # STAYS in Step0 (no jump)
    assert window._current_step == 0


def test_save_button_is_save_only_label(window):
    txt = window._step0._btn_continue.text()
    assert "Continue" not in txt
    assert "Step 1" not in txt and "Step1" not in txt
    assert "Save" in txt


# ── #11: Next button removed; step-name navigation still works ───────────────
def test_next_button_removed(window):
    from block01.qt import QtWidgets
    # not shown in the top nav bar
    assert window._btn_next.isVisible() is False
    # the handler it served is gone
    assert not hasattr(window, "_go_next_step")


def test_step_name_navigation_still_works(window, tmp_path):
    # after save (no jump), the user navigates by the step path; _go_to_stepN
    # (what the step-name clicks call) still switches the view.
    payload = _payload()
    import json
    import zarr
    roi = {"name": "R1", "bbox_fullres": [0, 100, 0, 100]}
    config = tmp_path / "correction_config.json"
    rois = tmp_path / "roi_config.json"
    store = tmp_path / "corrected_channels.zarr"
    manifest = tmp_path / "step0_roi_result.json"
    config.write_text(json.dumps({"channel_decisions": {"CD68": "tophat"}}))
    rois.write_text(json.dumps([roi]))
    group = zarr.open_group(str(store), mode="w").create_group("R1")
    group.attrs.update({"roi_name": "R1", "bbox_fullres": roi["bbox_fullres"]})
    group.create_dataset("CD68", shape=(100, 100))
    manifest.write_text(json.dumps({"correction_config_path": str(config),
                                    "roi_config_path": str(rois),
                                    "corrected_zarr_path": str(store)}))
    payload.update(rois=[roi], corrected_zarr_path=str(store),
                   step0_manifest_path=str(manifest))
    window._on_step0_complete(payload)
    window._go_to_step1()
    assert window._stack.currentIndex() == 1
    window._go_to_step0()
    assert window._stack.currentIndex() == 0
