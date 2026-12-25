"""v17L: `Export settings` / `Apply settings` -- one slide's settings put on
another slide, through the real window, Step0's Load and Save, and the step
entries. Synthetic slides and projects in the test's own folder only."""

import json
import os
import time

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("block01.qt")
tifffile = pytest.importorskip("tifffile")

from block01.core import settings_file as sf  # noqa: E402
from block01.qt import QtCore, QtWidgets  # noqa: E402
from block01.utils import run_store  # noqa: E402

A = ["DAPI", "CD3", "CD8a", "KI67"]
B = ["KI67", "PanCK", "CD3", "CD8", "DAPI"]          # another order, one renamed, one extra
C = ["CD3", "CD8a", "KI67", "H3"]                  # no name says which one is the nucleus
STARDIST = {"method": "stardist_nuclei_expansion",
            "params": {"prob_thresh": None, "nms_thresh": 0.35, "expand_distance": 6.0}}
MESSAGES = []


def _slide(path, names, dtype=np.uint8, um=0.5):
    rng = np.random.default_rng(len(names))
    data = rng.integers(1, 250, size=(len(names), 192, 160)).astype(dtype)
    tifffile.imwrite(str(path), data, ome=True, tile=(64, 64), metadata={
        "axes": "CYX", "Channel": {"Name": names}, "PhysicalSizeX": um, "PhysicalSizeY": um,
        "PhysicalSizeXUnit": "µm", "PhysicalSizeYUnit": "µm"})
    return str(path)


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def slides(tmp_path):
    return {"A": _slide(tmp_path / "slide_A.ome.tif", A),
            "B": _slide(tmp_path / "slide_B.ome.tif", B, np.uint16, 0.25),
            "C": _slide(tmp_path / "slide_C.ome.tif", C)}


@pytest.fixture
def windows(app, monkeypatch, tmp_path):
    """Opens windows, closes them all at the end; no question waits."""
    from block01.ui.main_window import MainWindow
    from block01.ui.step0.step0_page import Step0Page
    MESSAGES.clear()
    for kind in ("warning", "information", "critical"):
        monkeypatch.setattr(QtWidgets.QMessageBox, kind,
                            staticmethod(lambda *a, **_k: MESSAGES.append(a[1:3])))
    monkeypatch.setattr(QtWidgets.QMessageBox, "question",
                        staticmethod(lambda *a, **_k: QtWidgets.QMessageBox.Yes))
    monkeypatch.setattr(Step0Page, "_choose_workspace", lambda _self, rows: (
        rows[0][0] if isinstance(rows[0], tuple) else rows[0]) if rows else None)
    monkeypatch.setattr(Step0Page, "_auto_open_tissue_navigator", lambda _self: None)
    made = []

    def make():
        made.append(MainWindow())
        return made[-1]
    yield make
    for w in made:
        if not getattr(w, "_test_closed", False):
            w.close()
    app.processEvents()


def _pump(until=lambda: True, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QtWidgets.QApplication.processEvents()
        if until():
            return True
        time.sleep(.01)
    return False


def _load(w, slide, tmp_path, name):
    page = w._step0
    page._ome_path_edit.setText(slide)
    page._out_path_edit.setText(str(tmp_path / f"project_{name}"))
    page._btn_load.click()
    assert page.ome_path == slide
    _pump(lambda: page.display.state.mapping(page.nucleus_channel) is not None, 5)
    return page


def _save(w):
    w.step0_done = False
    w._step0._btn_continue.click()
    assert _pump(lambda: w.step0_done and w._update_busy_reason() is None), MESSAGES
    return w._rm_roi_dir()


def _new_result(w):
    """Step0's patches change and it is saved: another geometry revision, which
    the drafts are no longer edited against."""
    page, roi = w._step0, w._rm_roi_dir()
    before = run_store.load_session(roi)["editing"]
    y = 10 * (len(page._roi_model.patches) + 1)
    patches = list(page._roi_model.patches) + [(y, y + 8, 4, 12)]
    page._roi_model.adopt(patches=patches)
    for panel in page._registered_roi_overviews():
        panel.set_rois_and_patches([], list(page._roi_model.patches), False)
    page._on_patches_changed(list(page._roi_model.patches))
    assert page._persist_geometry_edit()
    assert _pump(lambda: not page.geometry_persist_busy())
    page.set_display_mapping("PanCK", 1, 100 + y, 1.0)      # (patches alone: "No changes")
    _save(w)
    assert run_store.load_session(roi)["editing"] != before


def _reopen(w, windows, slide, tmp_path, name):
    w.close()
    w._test_closed = True
    w = windows()
    _load(w, slide, tmp_path, name)
    assert w.step0_done, MESSAGES
    return w


def _dress(w):
    """Slide A as a user leaves it: every part set, some of it not saved."""
    page = w._step0
    page._tophat_slider.setValue(21)
    page._cucim_slider.setValue(33)
    page._channel_decisions.update({"CD3": "tophat", "CD8a": "cucim", "KI67": "original"})
    page._channel_params["CD3"] = {"tophat_radius": 9}
    for i, ch in enumerate(A):
        page.set_display_mapping(ch, 5 + i, 100 + i, 1.0 + i / 10)
        page.display.state.set_color(ch, f"#1020{i}0")
    w._go_to_step1()
    assert w._current_step == 1, MESSAGES
    for ch, weight in (("CD3", 0.4), ("CD8a", 0.7)):
        w.config._rows[ch].checkbox.click()
        w.config._rows[ch].spin.setValue(weight)
    w._preseg_methods.set_methods([{"method": "stardist_nuclei_dapi",
                                    "values": {"prob_thresh": [None, 0.5]}}])
    w._go_to_step2()
    assert w._step2.apply_draft({"segmentation_config": STARDIST})
    w._go_to_step4()
    step4 = w._step4
    step4._stat_checks["std"].setChecked(False)
    step4._output_checks["csv"].setChecked(True)
    step4._prefix_edit.setText("only_slide_A")
    w._go_to_step0()


@pytest.fixture
def exported(windows, slides, tmp_path):
    """Slide A's settings file, written by the window's own Export."""
    w = windows()
    _load(w, slides["A"], tmp_path, "A")
    _save(w)
    _dress(w)
    path = _export(w, tmp_path / "settings_A.json")
    w.close()
    w._test_closed = True
    return path


def _export(w, path, parts=None):
    from block01.ui import main_window as mw
    shown = {}
    with pytest.MonkeyPatch.context() as m:
        def run(dialog):
            shown.update({k: (box.isEnabled(), box.isChecked()) for k, box in dialog.checks.items()})
            for k, box in dialog.checks.items():
                if parts is not None:
                    box.setChecked(k in parts and box.isEnabled())
            return QtWidgets.QDialog.Accepted if dialog.ok_button.isEnabled() \
                else QtWidgets.QDialog.Rejected
        m.setattr(mw.ExportSettingsDialog, "exec", run)
        m.setattr(QtWidgets.QFileDialog, "getSaveFileName",
                  staticmethod(lambda *_a, **_k: (str(path), "")))
        w._export_action.trigger()
    w._shown_parts = shown
    return str(path)


def _apply(w, path, answers=None, parts=None, accept=True):
    """Step0's own button, its file box and its dialog; returns the dialog."""
    from block01.ui import main_window as mw
    held = []
    w._refresh_roi_lock()
    assert w._step0._btn_apply_settings.isEnabled(), w._update_busy_reason()
    with pytest.MonkeyPatch.context() as m:
        def run(dialog):
            held.append(dialog)
            for k, box in dialog.checks.items():
                if parts is not None:
                    box.setChecked(k in parts and box.isEnabled())
            for ch, target in (answers or {}).items():
                if ch not in dialog._combos:
                    continue                        # the ticked parts do not need it
                combo = dialog.combo(ch)
                combo.setCurrentIndex(combo.findText(target))
            if not accept:
                return QtWidgets.QDialog.Rejected
            assert dialog.ok_button.isEnabled()
            return QtWidgets.QDialog.Accepted
        m.setattr(mw.ApplySettingsDialog, "exec", run)
        m.setattr(QtWidgets.QFileDialog, "getOpenFileName",
                  staticmethod(lambda *_a, **_k: (str(path), "")))
        w._step0._btn_apply_settings.click()
    return held[0] if held else None


def _fusion(w):
    draft = w._display.fusion.draft_snapshot()
    weights = {ch: v for g in draft["group_weights"].values() for ch, v in g.items()}
    return set(draft["enabled"]) - {draft["nucleus"]["channel"]}, weights, draft["nucleus"]["channel"]


def _step2(w):
    return sf.segmentation_of(w._step2.get_seg_config())


def _entry(w):
    return run_store.load_session(w._rm_roi_dir()).get("applied_settings")


def test_export_holds_what_is_on_screen(exported):
    data = json.load(open(exported))
    parts = data["parts"]
    assert set(parts) == set(sf.PARTS)
    assert parts["correction"]["method_params"] == {"tophat_radius": 21, "cucim_sigma": 33}
    assert parts["correction"]["channel_decisions"] == {
        "CD3": "tophat", "CD8a": "cucim", "KI67": "original"}
    assert parts["intensity"]["CD3"] == {"min": 6.0, "max": 101.0, "gamma": 1.1}
    assert parts["segmentation"]["step2"]["params"]["prob_thresh"] is None
    assert parts["segmentation"]["preseg_methods"][0]["values"]["prob_thresh"] == [None, 0.5]
    assert parts["step4"]["csv"] and "std" not in parts["step4"]["statistics"]
    text = json.dumps(data)
    for left_out in ("only_slide_A", "tile_strategy", "skip_tiles", "_path", "bbox", "edited_against"):
        assert left_out not in text
    assert data["source"]["dtype"] == "uint8" and data["source"]["pixel_size_um"] == [0.5, 0.5]


# ── what is exported ────────────────────────────────────────────────────

def test_parts_never_set_are_not_exported(windows, slides, tmp_path):
    w = windows()
    w._settings_button.menu().aboutToShow.emit()
    assert not w._export_action.isEnabled()                 # no slide yet
    _load(w, slides["B"], tmp_path, "B")
    w._settings_button.menu().aboutToShow.emit()
    assert w._export_action.isEnabled()
    target = tmp_path / "nothing.json"
    _export(w, target)
    assert not target.exists()
    assert set(w._shown_parts.values()) == {(False, False)}
    _save(w)                                                # Step0 is set now, the others are not
    data = json.load(open(_export(w, tmp_path / "b.json")))
    assert set(data["parts"]) == {"correction", "intensity"}
    for go in (w._go_to_step1, w._go_to_step2, w._go_to_step4, w._go_to_step0):
        go()                                                # looking at a page sets nothing
    assert set(json.load(open(_export(w, tmp_path / "b.json")))["parts"]) == {"correction", "intensity"}


def test_reopened_slide_exports_its_drafts_not_the_page_defaults(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["A"], tmp_path, "A")
    again = json.load(open(_export(w, tmp_path / "again.json")))
    before = json.load(open(exported))
    assert again["parts"] == before["parts"]


# ── the round trip ──────────────────────────────────────────────────────

def _check_b(w, saved_first=True):
    """Slide A's settings on slide B, on every page."""
    enabled, weights, nucleus = _fusion(w)
    assert enabled == {"CD3", "CD8"} and nucleus == "DAPI"
    assert weights["CD3"] == pytest.approx(.4) and weights["CD8"] == pytest.approx(.7)
    assert weights["PanCK"] == 0
    assert w.config.visible_channels() and "PanCK" not in w.config.visible_channels()
    assert w._preseg_methods.methods() == [{"method": "stardist_nuclei_dapi", "values": {
        "prob_thresh": [None, 0.5], "nms_thresh": [None], "model_name": ["2D_versatile_fluo"]}}]


def test_round_trip_to_a_second_slide(exported, windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["B"], tmp_path, "B")
    roi = _save(w)
    page.set_display_mapping("PanCK", 11, 222, 1.5)
    runs, before = run_store.list_runs(roi), run_store.load_session(roi)
    assert "applied_settings" not in before
    dialog = _apply(w, exported, {"CD8a": "CD8"})
    text = [x.text() for x in dialog.findChildren(QtWidgets.QLabel)]
    assert "settings_A.json  →  slide_B.ome.tif" in text
    assert "Channels: 3 matched by name, 1 not found on this slide" in text
    assert "Only on this slide, not set: PanCK" in text
    assert "⚠ Pixel size differs: 0.50 µm → 0.25 µm. Sizes in pixels are applied unchanged." in text
    assert "⚠ Data type differs: uint8 → uint16. Min / Max are applied unchanged." in text
    # at once in Step0, nothing computed
    config = page._build_config()
    assert config["method_params"] == {"tophat_radius": 21, "cucim_sigma": 33}
    assert config["channel_decisions"] == {
        "KI67": "original", "PanCK": "original", "CD3": "tophat", "CD8": "cucim"}
    assert config["channel_params"] == {"CD3": {"tophat_radius": 9}}
    state = page.display.state
    assert state.mapping("CD8") == pytest.approx((7, 102, 1.2))
    assert state.mapping("PanCK") == pytest.approx((11, 222, 1.5))
    assert state.color("CD8") == "#102020"
    assert w._update_busy_reason() is None and run_store.list_runs(roi) == runs
    after = run_store.load_session(roi)
    assert after.pop("applied_settings")["delivered"] == []
    assert after == before
    # each step when it is entered
    w._go_to_step1()
    _check_b(w)
    assert _entry(w)["delivered"] == ["fusion", "preseg"]
    w._go_to_step2()
    assert _step2(w)["method"] == STARDIST["method"]
    got = _step2(w)["params"]
    assert {k: got[k] for k in STARDIST["params"]} == STARDIST["params"]
    w._step4._prefix_edit.setText("mine")
    w._go_to_step4()
    draft = w._step4.draft()
    assert draft["statistics"] == ["mean", "sum", "min", "max"] and draft["csv"]
    assert draft["prefix"] == "mine"
    assert w._update_busy_reason() is None and run_store.list_runs(roi) == runs


def test_an_unmatched_channel_must_be_answered(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["C"], tmp_path, "C")
    dialog = _apply(w, exported, accept=False)
    combo = dialog.combo("DAPI")
    options = [combo.itemText(i) for i in range(combo.count())]
    assert options == ["Choose…", "H3"]                     # the nucleus is never left out
    assert not dialog.ok_button.isEnabled()
    assert w.__dict__.get("_applied_settings") is None

    w2 = windows()
    _load(w2, slides["B"], tmp_path, "B")
    dialog = _apply(w2, exported, accept=False)
    combo = dialog.combo("CD8a")
    assert [combo.itemText(i) for i in range(combo.count())] == [
        "Choose…", "PanCK", "CD8", "Leave out"]
    assert not dialog.ok_button.isEnabled()
    for key in ("correction", "intensity", "fusion"):       # what is left names no channel
        dialog.checks[key].setChecked(False)
    assert dialog.ok_button.isEnabled() and not dialog._combos
    dialog = _apply(w2, exported, {"CD8a": "Leave out"})
    assert w2._step0._build_config()["channel_decisions"]["CD8"] == "original"


def test_two_channels_never_share_one_target(exported, windows, slides, tmp_path):
    from block01.ui.settings_dialogs import ApplySettingsDialog
    data = sf.read(exported)
    target = {"slide": "x", "channels": ["DAPI", "one", "two"]}
    dialog = ApplySettingsDialog(None, "f", data, target)
    first, second = dialog.combo("CD3"), dialog.combo("CD8a")
    first.setCurrentIndex(first.findText("one"))
    assert not second.model().item(second.findText("one")).isEnabled()
    assert second.model().item(second.findText("two")).isEnabled()
    with pytest.raises(sf.SettingsFileError):
        sf.map_to_slide(data, sf.PARTS, {"CD3": "one", "CD8a": "one", "KI67": None}, target["channels"])


def test_unticked_parts_are_left_alone(exported, windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["B"], tmp_path, "B")
    _save(w)
    before = page._build_config()
    _apply(w, exported, {"CD8a": "CD8"}, parts=("intensity", "step4"))
    assert page._build_config() == before
    assert page.display.state.mapping("CD3") == pytest.approx((6, 101, 1.1))
    w._go_to_step1()
    w._go_to_step2()
    assert _fusion(w)[0] == set() and w._preseg_methods.methods() == []
    assert _step2(w)["method"] == "cellpose_wholecell_fusion"


# ── delivery, restarts, later edits ─────────────────────────────────────

def test_restart_and_new_save_before_the_steps_are_entered(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    w._go_to_step1()                                        # an older draft of its own exists
    w.config._rows["PanCK"].checkbox.click()
    w._go_to_step2()
    w._go_to_step0()
    _apply(w, exported, {"CD8a": "CD8"})
    w._step0.display.state.set_color("CD3", "#abcdef")      # recoloured after Apply
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    config = w._step0._build_config()
    assert config["channel_decisions"]["CD8"] == "cucim"
    assert config["method_params"]["tophat_radius"] == 21
    _new_result(w)
    assert _entry(w)["delivered"] == []
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    w._go_to_step1()
    _check_b(w)
    assert w._display.state.color("CD3") == "#abcdef"
    w._go_to_step2()
    assert _step2(w)["method"] == STARDIST["method"]


def _edit(w):
    w._go_to_step1()
    w.config._rows["CD3"].spin.setValue(0.9)
    w._preseg_methods.set_methods([])
    w._go_to_step2()
    w._step2._sd_expand.setValue(11)
    w._go_to_step4()
    w._step4._stat_checks["max"].setChecked(False)


def _check_edits(w):
    w._go_to_step1()
    assert _fusion(w)[1]["CD3"] == pytest.approx(.9)
    assert w._preseg_methods.methods() == []
    w._go_to_step2()
    assert _step2(w)["params"]["expand_distance"] == 11
    w._go_to_step4()
    assert w._step4.draft()["statistics"] == ["mean", "sum", "min"]
    w._go_to_step0()


def test_later_edits_win_over_the_applied_settings(exported, windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, exported, {"CD8a": "CD8"}, parts=("fusion", "segmentation", "step4"))
    _edit(w)
    _check_edits(w)                                         # across steps
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    _new_result(w)                                          # before any step's draft came back
    _check_edits(w)
    _new_result(w)
    _check_edits(w)
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    _check_edits(w)
    # applied once more: it is the newer choice
    _apply(w, exported, {"CD8a": "CD8"}, parts=("segmentation",))
    w._go_to_step2()
    assert _step2(w)["params"]["expand_distance"] == 6
    w._go_to_step1()
    assert _fusion(w)[1]["CD3"] == pytest.approx(.9)


def test_the_result_step2_had_taken_does_not_come_back(exported, windows, slides, tmp_path):
    """A Step3 result's own parameters load into Step2 once; after Apply and a
    restart they must not replace what the user has now."""
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    roi = _save(w)
    correct = run_store.session_pointers(roi)["editing"]
    run = run_store.new_run(roi, "segment")
    os.makedirs(run, exist_ok=True)
    run_store.write_params(run, {"segmentation_config": {
        "method": "cellpose_nuclei_dapi", "params": {"min_size": 77}}})
    run_store.write_inputs(run, correct, slide_id="")
    run_store.publish(run)
    w._rm_note_viewing(run)
    _apply(w, exported, {"CD8a": "CD8"}, parts=("segmentation",))
    w._go_to_step2()
    assert _step2(w)["method"] == STARDIST["method"]
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    w._go_to_step2()
    assert _step2(w)["method"] == STARDIST["method"]


# ── one slide's settings stay on that slide ─────────────────────────────

def test_a_new_slide_writes_them_at_its_first_save(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _apply(w, exported, {"CD8a": "CD8"}, parts=("intensity", "fusion", "segmentation", "step4"))
    roi = _save(w)
    assert _entry(w)["file"] == "settings_A.json"
    w._go_to_step1()
    _check_b(w)
    w._go_to_step0()
    w._step0._save_as_new_workspace()
    assert _pump(lambda: w._rm_roi_dir() != roi and w._update_busy_reason() is None)
    assert _entry(w)["segmentation"]["method"] == STARDIST["method"]
    w._go_to_step2()
    assert _step2(w)["method"] == STARDIST["method"]
    assert "segmentation" not in run_store.load_session(roi)["applied_settings"]["delivered"]


def test_another_slide_gets_nothing(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _apply(w, exported, {"CD8a": "CD8"})
    _load(w, slides["C"], tmp_path, "C")
    assert w._applied_settings is None
    roi = _save(w)
    assert "applied_settings" not in run_store.load_session(roi)
    w._go_to_step1()
    assert _fusion(w)[0] == set() and w._preseg_methods.methods() == []
    w._go_to_step2()
    assert _step2(w)["method"] == "cellpose_wholecell_fusion"


def test_nucleus_with_another_name(exported, windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["C"], tmp_path, "C")
    assert page.nucleus_channel != "H3"
    _save(w)
    _apply(w, exported, {"DAPI": "H3"})
    assert page.nucleus_channel == page.overview.nuc_ch == page._roi_model.nucleus_channel == "H3"
    assert page.display.state.capabilities("H3").is_nucleus
    assert not page.display.state.capabilities("CD3").is_nucleus
    assert set(page._build_config()["channel_decisions"]) == {"CD3", "CD8a", "KI67"}
    assert page.display.state.mapping("H3", nucleus=True) == pytest.approx((5, 100, 1.0))
    w = _reopen(w, windows, slides["C"], tmp_path, "C")
    assert w._step0.nucleus_channel == "H3"
    assert w._step0._build_config()["channel_decisions"]["CD3"] == "tophat"
    w._go_to_step1()
    enabled, _weights, nucleus = _fusion(w)
    assert nucleus == "H3" and enabled == {"CD3", "CD8a"}
    w._go_to_step0()
    w._step0._channel_decisions.update({"CD3": "original", "CD8a": "original"})
    _save(w)
    assert _fusion(w)[2] == "H3"


# ── B1: Generate without a chosen result ────────────────────────────────

def _generated(w, kind):
    """What `_on_fusion_done` hands to Step2 (the fused image is not needed)."""
    from block01.utils.segmentation_params import save_segmentation_params
    out = run_store.settings_dir(w._rm_roi_dir())
    if kind == "params":
        save_segmentation_params(out, {"method": "cellpose_nuclei_dapi", "min_size": 44})
    w._step2_handover = (kind, out)
    w._rm_step2_draft_pending = False
    assert w._apply_step2_handover()


@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize("entered", [False, True])
def test_generate_without_a_chosen_result(exported, windows, slides, tmp_path, applied, entered):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    if applied:
        _apply(w, exported, {"CD8a": "CD8"}, parts=("segmentation",))
    if entered:
        w._go_to_step2()
    w._step2._sd_expand.setValue(19)
    _generated(w, "manual")
    w._go_to_step2()
    if applied:
        assert _step2(w)["method"] == STARDIST["method"]
        assert _step2(w)["params"]["expand_distance"] == 6
    else:
        assert sf.is_default_segmentation(_step2(w))


def test_generate_with_a_chosen_result_takes_that(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, exported, {"CD8a": "CD8"}, parts=("segmentation",))
    _generated(w, "params")
    w._go_to_step2()
    assert _step2(w)["method"] == "cellpose_nuclei_dapi" and _step2(w)["params"]["min_size"] == 44


# ── refusals ────────────────────────────────────────────────────────────

def _broken(data, how):
    parts = data["parts"]
    if how == "format":
        data["format"] = "something else"
    elif how == "newer":
        data["version"] = sf.VERSION + 1
    elif how == "method":
        parts["segmentation"]["step2"]["method"] = "future_method"
    elif how == "preseg":
        parts["segmentation"]["preseg_methods"][0]["method"] = "future_method"
    elif how == "window":
        parts["intensity"]["CD3"]["max"] = -1
    elif how == "decision":
        parts["correction"]["channel_decisions"]["CD3"] = ["tophat"]
    elif how == "nucleus":
        parts["fusion"]["draft"]["nucleus"]["channel"] = {}
    elif how == "auto":
        parts["segmentation"]["step2"]["params"]["expand_distance"] = None
    elif how == "empty":
        data["parts"] = {}
    return data


@pytest.mark.parametrize("how", ["text", "list", "format", "newer", "method", "preseg", "window",
                                 "decision", "nucleus", "auto", "empty"])
def test_a_refused_file_changes_nothing(exported, windows, slides, tmp_path, how):
    w = windows()
    page = _load(w, slides["B"], tmp_path, "B")
    roi = _save(w)
    path = tmp_path / "bad.json"
    path.write_text({"text": "not json", "list": "[1]"}.get(how) or
                    json.dumps(_broken(json.load(open(exported)), how)))
    before = (page._build_config(), page.display.state.mappings(), page.display.state.colors(B),
              run_store.load_session(roi))
    MESSAGES.clear()
    assert _apply(w, path) is None                          # no dialog came up
    assert len(MESSAGES) == 1 and "Nothing was changed" in MESSAGES[0][1]
    assert before == (page._build_config(), page.display.state.mappings(),
                      page.display.state.colors(B), run_store.load_session(roi))
    assert not w.__dict__.get("_applied_settings")


def test_the_button_waits_for_a_slide_and_for_jobs(windows, slides, tmp_path, monkeypatch):
    w = windows()
    button = w._step0._btn_apply_settings
    row = button.parentWidget().layout()
    assert row.indexOf(button) == row.indexOf(w._step0._btn_load) + 1
    w._refresh_roi_lock()
    assert not button.isEnabled()
    _load(w, slides["B"], tmp_path, "B")
    w._refresh_roi_lock()
    assert button.isEnabled()
    monkeypatch.setattr(w._step0, "production_correction_busy", lambda: True)
    w._refresh_roi_lock()
    assert not button.isEnabled()


# ── Step4, which knows its markers only with a result ───────────────────

@pytest.mark.parametrize("known", [True, False])
def test_step4_fills_the_rest_with_its_first_result(exported, windows, slides, tmp_path, monkeypatch,
                                                    known):
    from test_quant_sources import build_project
    data = json.load(open(exported))
    data["parts"]["step4"].update(distribution=["median"], markers=["CD3", "CD8a"],
                                  features=["morphology"], regions=["nucleus"])
    if not known:                                           # exported without a result chosen
        del data["parts"]["step4"]["regions"]
    path = tmp_path / "with_markers.json"
    path.write_text(json.dumps(data))
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, path, {"CD8a": "CD8"}, parts=("step4",))
    w._go_to_step4()
    assert w._step4.draft()["distribution"] == ["median"]
    w._step4._stat_checks["mean"].setChecked(False)         # the user's, before any result
    again = json.load(open(_export(w, tmp_path / "again.json")))["parts"]["step4"]
    assert again["markers"] == ["CD3", "CD8"] and "mean" not in again["statistics"]
    assert ("regions" in again) == known
    (tmp_path / "quant").mkdir()
    p = build_project(tmp_path / "quant", nuclei=True)
    monkeypatch.setattr(w, "_step3_slide_path", lambda: p["slide"])
    w._go_to_step4(p["run_dir"])
    assert w._step4._job is not None
    draft = w._step4.draft()
    assert draft["statistics"] == ["sum", "min", "max"]
    assert draft["markers"] == ["CD3", "CD8"] and draft["distribution"] == ["median"]
    assert draft["regions"] == (["nucleus"] if known else ["nucleus", "cytoplasm"])
    assert ("nuclear_summary" in draft["features"]) == (not known)
    w._step4._region_checks["nucleus"].setChecked(False)    # filled once
    w._go_to_step4(p["run_dir"])
    assert "nucleus" not in w._step4.draft()["regions"]


# ── review round 1 ──────────────────────────────────────────────────────

def test_the_previous_slides_pages_are_not_the_new_slides_settings(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["A"], tmp_path, "A2")
    _save(w)
    _dress(w)                                               # every page visited and edited for A
    page = _load(w, slides["B"], tmp_path, "B")
    target = tmp_path / "b.json"
    _export(w, target)
    assert not target.exists() and set(w._shown_parts.values()) == {(False, False)}
    _save(w)
    data = json.load(open(_export(w, target)))
    assert set(data["parts"]) == {"correction", "intensity"}
    assert not w._shown_parts["segmentation"][0] and not w._shown_parts["step4"][0]
    _apply(w, exported, {"CD8a": "CD8"}, parts=("segmentation",))
    assert "segmentation" in json.load(open(_export(w, target)))["parts"]       # applied here
    w._go_to_step2()
    w._step2._sd_expand.setValue(13)
    parts = json.load(open(_export(w, target)))["parts"]                        # entered here
    assert parts["segmentation"]["step2"]["params"]["expand_distance"] == 13
    assert page.ome_path == slides["B"]


def _drafts(roi):
    return {k: v for k, v in run_store.load_session(roi)["drafts"].items()
            if k in ("step1", "step2", "step4")}


def test_a_draft_still_waiting_gives_its_values_and_is_not_rewritten(exported, windows, slides,
                                                                     tmp_path):
    """Save to another result, then Save as, with no step entered."""
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, exported, {"CD8a": "CD8"}, parts=("fusion", "segmentation", "step4"))
    _edit(w)
    w._go_to_step1()
    w._display.state.set_color("CD3", "#abcdef")
    w._go_to_step0()
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    first = w._rm_roi_dir()
    drafts = _drafts(first)
    assert set(drafts) == {"step1", "step2", "step4"}
    _new_result(w)
    assert _drafts(first) == drafts
    entry = _entry(w)
    assert entry["delivered"] == [] and entry["preseg"] == []
    assert entry["segmentation"]["params"]["expand_distance"] == 11
    assert "prefix" not in entry["step4"]
    w._step0._save_as_new_workspace()
    assert _pump(lambda: w._rm_roi_dir() != first and w._update_busy_reason() is None)
    _check_edits(w)
    assert w._display.state.color("CD3") == "#abcdef"


def test_save_as_right_after_a_restart_keeps_the_later_edits(exported, windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, exported, {"CD8a": "CD8"}, parts=("fusion", "segmentation", "step4"))
    _edit(w)
    w._go_to_step0()
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    first = w._rm_roi_dir()
    before = _drafts(first)
    w._step0._save_as_new_workspace()
    assert _pump(lambda: w._rm_roi_dir() != first and w._update_busy_reason() is None)
    _check_edits(w)
    assert _drafts(first) == before


def test_a_marker_never_goes_on_the_nucleus_of_this_slide(exported, windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["B"], tmp_path, "B")
    dialog = _apply(w, exported, parts=("correction",), accept=False)       # DAPI is free here
    combo = dialog.combo("CD8a")
    offered = [combo.itemText(i) for i in range(combo.count())]
    assert "CD8" in offered and "DAPI" not in offered
    before = page._build_config()
    MESSAGES.clear()
    assert w._apply_settings(sf.read(exported), ["correction"], {"CD8a": "DAPI"}) is False
    assert len(MESSAGES) == 1 and page._build_config() == before
    assert not w.__dict__.get("_applied_settings")
    data = sf.read(exported)
    data["parts"]["step4"]["markers"] = ["CD8a"]
    with pytest.raises(sf.SettingsFileError):
        sf.map_to_slide(data, ["step4"], {"CD8a": "DAPI"}, B, "DAPI")


def test_a_marker_that_is_the_nucleus_here_by_name(exported, windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["C"], tmp_path, "C")
    page._set_nucleus_channel("CD3")                        # corrected in the file
    before = page._build_config()
    MESSAGES.clear()
    _apply(w, exported, {"DAPI": "H3"}, parts=("correction", "intensity"))
    assert len(MESSAGES) == 1 and MESSAGES[0][1].startswith("CD3 has a background correction")
    assert page._build_config() == before and not w.__dict__.get("_applied_settings")
    _apply(w, exported, {"DAPI": "H3"}, parts=("correction", "fusion"))     # the nucleus moves
    assert page.nucleus_channel == "H3"
    assert page._build_config()["channel_decisions"]["CD3"] == "tophat"


def test_step4_fills_the_rest_when_its_own_chooser_opens_a_result(exported, windows, slides, tmp_path,
                                                                  monkeypatch):
    from test_quant_sources import build_project
    data = json.load(open(exported))
    data["parts"]["step4"].update(distribution=["median"], markers=["CD3", "CD8a"], regions=["nucleus"])
    path = tmp_path / "with_markers.json"
    path.write_text(json.dumps(data))
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, path, {"CD8a": "CD8"}, parts=("step4",))
    w._go_to_step4()
    page = w._step4
    assert page._job is None and "step4" not in _entry(w)["delivered"]
    page._stat_checks["mean"].setChecked(False)
    (tmp_path / "quant").mkdir()
    p = build_project(tmp_path / "quant", nuclei=True)
    page._open_slide = p["slide"]
    monkeypatch.setattr(w, "_step3_slide_path", lambda: p["slide"])
    monkeypatch.setattr(page, "_pick_run_folder", lambda: p["run_dir"])
    page._browse_run()
    assert page._job is not None
    _pump(lambda: "step4" in _entry(w)["delivered"], 5)
    draft = page.draft()
    assert draft["markers"] == ["CD3", "CD8"] and draft["regions"] == ["nucleus"]
    assert "mean" not in draft["statistics"]
    page._region_checks["nucleus"].setChecked(False)        # filled once
    page._browse_run()
    _pump(seconds=.1)
    assert page.draft()["regions"] == []


def test_only_the_gpu_tick_changed_is_set(windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    w._go_to_step2()
    assert "segmentation" not in w._settings_parts()
    w._step2._cp_gpu.setChecked(False)
    assert w._settings_parts()["segmentation"]["step2"]["params"]["use_gpu"] is False


def test_a_typed_zero_to_one_window_is_exported(windows, slides, tmp_path):
    w = windows()
    page = _load(w, slides["B"], tmp_path, "B")
    page.set_display_mapping("PanCK", 0, 1, 1.0)
    assert page.export_settings()["intensity"]["PanCK"] == {"min": 0.0, "max": 1.0, "gamma": 1.0}


@pytest.mark.parametrize("a, b, text", [
    ([.5, .5], [.5, .25], "0.50 µm → 0.50 × 0.25 µm"),
    ([.5, .5], [.25, .25], "0.50 µm → 0.25 µm"),
    ([.5, .25], [.5, .25], None),
    ([.5, .5], None, None)])
def test_both_pixel_sizes_are_compared(app, a, b, text):
    from block01.ui.settings_dialogs import ApplySettingsDialog
    lines = ApplySettingsDialog._differences({"pixel_size_um": a}, {"pixel_size_um": b})
    assert lines == ([f"⚠ Pixel size differs: {text}. Sizes in pixels are applied unchanged."]
                     if text else [])


@pytest.mark.parametrize("source", ["draft", "file"])
def test_expansion_changed_after_a_restore_is_what_step2_uses(app, tmp_path, source):
    from block01.ui.step2_page import Step2Page
    from block01.utils.segmentation_params import save_segmentation_params
    page = Step2Page()
    if source == "draft":
        assert page.apply_draft({"segmentation_config": STARDIST})
    else:
        save_segmentation_params(str(tmp_path), {
            "method": STARDIST["method"], "params": STARDIST["params"], "expand_distance": 6.0})
        assert page.load_step1_active_params(str(tmp_path))
    assert page.get_seg_config()["expand_distance"] == 6
    page._sd_expand.setValue(20)
    cfg = page.get_seg_config()
    assert cfg["expand_distance"] == cfg["params"]["expand_distance"] == 20


# ── review round 2 ──────────────────────────────────────────────────────

def _quant(tmp_path, name, nuclei):
    from test_quant_sources import build_project
    (tmp_path / name).mkdir()
    return build_project(tmp_path / name, nuclei=nuclei)


def _choose_result(w, project, other_slide=False):
    """Step4's own Browse; the result is one of the open slide's, or not."""
    page = w._step4
    if not other_slide:
        w._step3_slide_path = lambda: project["slide"]
    page._open_slide = project["slide"]
    with pytest.MonkeyPatch.context() as m:
        m.setattr(page, "_pick_run_folder", lambda: project["run_dir"])
        page._browse_run()
    assert page._job is not None
    _pump(seconds=.1, until=lambda: False)


def test_regions_unticked_on_purpose_are_exported_after_a_restart(windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    w._go_to_step4()
    _choose_result(w, _quant(tmp_path, "q", True))
    for key in ("nucleus", "cytoplasm"):
        w._step4._region_checks[key].setChecked(False)
    w._step4._output_checks["csv"].setChecked(True)
    w._go_to_step0()
    w = _reopen(w, windows, slides["B"], tmp_path, "B")
    assert w._settings_parts()["step4"]["regions"] == []
    assert "nuclear_summary" in w._settings_parts()["step4"]["features"]


@pytest.mark.parametrize("restart", [False, True])
def test_nuclear_choices_wait_for_a_result_that_offers_them(exported, windows, slides, tmp_path,
                                                            restart):
    data = json.load(open(exported))
    data["parts"]["step4"].update(distribution=["median"], markers=["CD3", "CD8a"],
                                  features=["morphology"], regions=["nucleus"])
    path = tmp_path / "with_regions.json"
    path.write_text(json.dumps(data))
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    _apply(w, path, {"CD8a": "CD8"}, parts=("step4",))
    w._go_to_step4()
    _choose_result(w, _quant(tmp_path, "cells_only", False))
    page = w._step4
    assert page.draft()["markers"] == ["CD3", "CD8"] and page.draft()["regions"] == []
    assert "step4" not in _entry(w)["delivered"]
    # the user's edits, before a result with nuclei is opened
    page._stat_checks["mean"].setChecked(False)
    page._output_checks["csv"].setChecked(False)
    page._feature_checks["morphology"].setChecked(False)
    for i in range(page._marker_list.count()):
        if page._marker_list.item(i).text() == "CD8":
            page._marker_list.item(i).setCheckState(QtCore.Qt.Unchecked)
    now = w._settings_parts()["step4"]
    assert now["markers"] == ["CD3"] and now["regions"] == ["nucleus"]
    w._go_to_step0()
    if restart:
        w = _reopen(w, windows, slides["B"], tmp_path, "B")
        now = w._settings_parts()["step4"]
        assert now["markers"] == ["CD3"] and now["regions"] == ["nucleus"]
    w._go_to_step4()
    _choose_result(w, _quant(tmp_path, "other_cells_only", False))
    assert w._step4.draft()["markers"] == ["CD3"]
    _choose_result(w, _quant(tmp_path, "with_nuclei", True))
    draft = w._step4.draft()
    assert draft["regions"] == ["nucleus"] and draft["markers"] == ["CD3"]
    assert draft["features"] == [] and draft["statistics"] == ["sum", "min", "max"]
    assert not draft["csv"] and draft["distribution"] == ["median"]
    assert "step4" in _entry(w)["delivered"]
    w._step4._region_checks["nucleus"].setChecked(False)    # filled once
    w._go_to_step0()
    w._go_to_step4()
    assert w._step4.draft()["regions"] == []


def test_export_while_step4_extracts_keeps_what_is_ticked(windows, slides, tmp_path):
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    w._go_to_step4()
    _choose_result(w, _quant(tmp_path, "q", True))
    page = w._step4
    page._region_checks["cytoplasm"].setChecked(False)
    page._output_checks["csv"].setChecked(True)
    before = w._settings_parts()["step4"]
    assert before["regions"] == ["nucleus"] and before["features"] == ["morphology", "nuclear_summary"]
    page._freeze(True)                                      # as Run does
    assert w._settings_parts()["step4"] == before
    page._freeze(False)
    for key in ("nucleus", "cytoplasm"):
        page._region_checks[key].setChecked(False)
    page._feature_checks["nuclear_summary"].setChecked(False)
    page._freeze(True)
    assert w._settings_parts()["step4"]["regions"] == []
    page._freeze(False)


def test_another_slides_result_on_the_page_takes_nothing(exported, windows, slides, tmp_path):
    data = json.load(open(exported))
    data["parts"]["step4"].update(distribution=["median"], markers=["CD3", "CD8a"],
                                  features=["morphology"], regions=["nucleus"])
    path = tmp_path / "with_regions.json"
    path.write_text(json.dumps(data))
    w = windows()
    _load(w, slides["B"], tmp_path, "B")
    _save(w)
    w._go_to_step4()
    _choose_result(w, _quant(tmp_path, "previous_slide", True), other_slide=True)
    w._go_to_step0()
    _apply(w, path, {"CD8a": "CD8"}, parts=("step4",))
    w._go_to_step4()
    assert _entry(w)["delivered"] == ["step4_page"]
    _choose_result(w, _quant(tmp_path, "this_slide", True))
    draft = w._step4.draft()
    assert draft["regions"] == ["nucleus"] and draft["markers"] == ["CD3", "CD8"]
    assert "step4" in _entry(w)["delivered"]
