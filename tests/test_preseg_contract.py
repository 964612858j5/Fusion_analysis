"""The Step1 -> Step2 hand-over of a chosen pre-segmentation result.

Step2 hook-up, step 2. For every method the new UI offers, a combination
chosen with Use goes: Save's params file -> Step2's page (loaded through the
index, as after a real Save) -> `get_seg_config()` -> the Step2 worker's
config -> `preseg_contract.runner_params`, and arrives unchanged, with no
Cellpose defaults added. The file carries the HALO, pixels, Fusion settings,
run, combination and the engine identity of THAT run. Since step 3 the page
lets such a file run and the worker takes it to the engine process, never
to the old path (tests/test_step2_runner_path.py); a Step2 edit is refused
as a mismatch; a broken contract refuses to load or to save.
"""

import json
import os
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from block01.core import preseg_contract as pc
from block01.core import preseg_run

pytest.importorskip("block01.qt")
from block01.qt import QtWidgets  # noqa: E402

IDENT = {
    "cellpose": {"engine": "cellpose", "lock_hash": "L1", "lib_versions": {"cellpose": "4.0.1"},
                 "model_checksum": "m1", "runner_version": "r1"},
    "stardist": {"engine": "stardist", "lock_hash": "L1", "lib_versions": {"stardist": "0.9"},
                 "model_checksum": "m2", "runner_version": "r1"},
    "mesmer": {"engine": "mesmer", "lock_hash": "L1", "lib_versions": {"deepcell": "0.12"},
               "model_checksum": "m3", "runner_version": "r1"},
    "hybrid": {"engine": "hybrid", "lock_hash": "L1", "lib_versions": {"cellpose": "4.0.1"},
               "model_checksum": "m4", "runner_version": "r1"},
}

# One non-default combination per method; every key the method editor offers.
COMBOS = {
    "cellpose_wholecell_fusion": {"diameter": 25.0, "flow_threshold": 0.6,
                                  "cellprob_threshold": -1.0, "min_size": 30},
    # v17: non-default nucleus values, an auto nucleus diameter (plan §4)
    "cellpose_wholecell_nuclei": {"diameter": 25.0, "flow_threshold": 0.6,
                                  "cellprob_threshold": -1.0, "min_size": 30,
                                  "nucleus_diameter": None, "nucleus_flow_threshold": 0.7,
                                  "nucleus_cellprob_threshold": -0.5, "nucleus_min_size": 9,
                                  "split_cells_by_nuclei": False},      # v1.4 switch off
    # the hybrid (plan §4): non-default and auto StarDist thresholds
    "hybrid_cellpose_stardist": {"diameter": 25.0, "flow_threshold": 0.6,
                                 "cellprob_threshold": -1.0, "min_size": 30,
                                 "prob_thresh": 0.55, "nms_thresh": None,
                                 "model_name": "2D_versatile_fluo",
                                 "split_cells_by_nuclei": False},
    "cellpose_nuclei_dapi": {"diameter": None, "flow_threshold": 0.4,
                             "cellprob_threshold": 0.5, "min_size": 40},
    "cellpose_nuclei_expansion": {"diameter": 18.5, "flow_threshold": 0.8,
                                  "cellprob_threshold": 0.0, "min_size": 20,
                                  "expand_distance": 5.5},
    "stardist_nuclei_dapi": {"prob_thresh": 0.55, "nms_thresh": None,
                             "model_name": "2D_versatile_fluo"},
    "stardist_nuclei_expansion": {"prob_thresh": None, "nms_thresh": 0.35,
                                  "expand_distance": 12.0, "model_name": "2D_versatile_fluo"},
    "mesmer_whole_cell": {"maxima_threshold": 0.05, "interior_threshold": 0.3,
                          "image_mpp": 0.325, "postprocess_min_size": 12},   # 3 decimals
    "mesmer_nuclei": {"maxima_threshold": 0.125, "interior_threshold": 0.15,
                      "image_mpp": 0.5, "postprocess_min_size": 0},
    "mesmer_nuclear_guided": {"maxima_threshold": 0.075, "interior_threshold": 0.25,
                              "image_mpp": 0.4, "postprocess_min_size": 7},
}
CELLPOSE_ONLY = {"flow_threshold", "cellprob_threshold", "min_size", "diameter",
                 "phase1_diameter", "model_type"}


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def _run_on_disk(step1_dir, method, params, n_patches=2, identity=None, run_engine=None,
                 halo=200, pairing="current"):
    """A finished run of one combination, published the way run_job does:
    params.json (with the engine that started) and one record + mask per patch."""
    import numpy as np
    engine = preseg_run.ps_engine(method)
    ident = identity if identity is not None else IDENT[engine]
    cid = "c_" + method
    run_ident = run_engine if run_engine is not None else (
        ident[0] if isinstance(ident, list) else ident)
    run = {"run_id": "run_" + method, "halo_px": halo,
           "source": {"pixel_key": "px1"}, "fusion": {"hash": "fh1"},
           "combos": [{"combo_id": cid, "method": method, "params": dict(params)}],
           "tasks": [], "engines": {engine: run_ident}}
    rdir = preseg_run.write_run(step1_dir, run)
    for i in range(n_patches):
        task = {"task_id": f"{cid}__p{i}", "combo_id": cid, "method": method,
                "params": dict(params), "patch_bbox": [0, 8, 8 * i, 8 * i + 8]}
        run["tasks"].append(task)
        lab = np.zeros((8, 8), np.uint32)
        lab[2:5, 2:5] = 1
        # plan §15.5: a cell + nucleus record carries its pairing rules, as
        # run_job writes it ("current"); None = a v1.3 record
        extra = {}
        if pairing is not None and "pairing_rules" in pc.fixed_rules(method):
            extra["pairing_rules"] = (pc.fixed_rules(method)["pairing_rules"]
                                      if pairing == "current" else pairing)
        rec = preseg_run.publish_result(rdir, run, task, preseg_run.OK,
                                        masks={"cell": lab, "nucleus": lab}, **extra)
        # What the engine said at hello, per patch (params.json may disagree).
        rec["engine_identity"] = ident[i] if isinstance(ident, list) else ident
        with open(preseg_run.record_path(rdir, task["task_id"]), "w") as f:
            json.dump(rec, f)
    preseg_run.write_run(step1_dir, run)
    return run, rdir


def _use_and_save(tmp_path, method, params, **kw):
    """Use (the real `_on_preseg_use`) then Save's params file (the real
    `_preseg_segmentation_config` + `save_segmentation_params`)."""
    from block01.ui.main_window import MainWindow
    from block01.utils.segmentation_params import save_segmentation_params
    step1 = str(tmp_path / "step1")
    run, rdir = _run_on_disk(step1, method, params, **kw)
    w = types.SimpleNamespace(
        _preseg_run=run, _preseg_records=preseg_run.load_records(rdir),
        _preseg_current=lambda: ("px1", "fh1"), _preseg_current_for_run=lambda _run: ("px1", "fh1"), _check_save_unlock=lambda: None,
        _refresh_preseg_results=lambda: None, _preseg_step1_dir=lambda: step1,
        _preseg_runs_root=lambda: step1)          # block RM: runs sit in a runs root
    assert MainWindow._on_preseg_use(w, run["combos"][0]["combo_id"]) is True
    cfg = MainWindow._preseg_segmentation_config(w)
    out = str(tmp_path / "out")
    path, _ = save_segmentation_params(out, cfg)
    return run, out, path


def _page_config(app, out):
    from block01.ui.step2_page import Step2Page
    page = Step2Page()
    assert page._load_seg_params_index(out, silent=False, apply_active=True)
    page._set_param_source("index")
    return page


@pytest.mark.parametrize("method", sorted(COMBOS))
def test_the_chosen_combination_reaches_the_engine_unchanged(app, tmp_path, method):
    from block01.utils.segmentation_config import normalize_segmentation_config
    from block01.workers.segment_merge_worker import SegmentMergeWorker
    params = COMBOS[method]
    run, out, path = _use_and_save(tmp_path, method, params)

    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    block = saved[pc.CONTRACT_KEY]
    rules = pc.fixed_rules(method)
    want = dict(params, **rules)                     # combination + fixed rules
    assert block == {
        "version": 1, "method": method, "params": want, "fixed_rules": sorted(rules),
        "halo_px": 200,
        "pixel_key": "px1", "fusion_settings_hash": "fh1", "preseg_run_id": run["run_id"],
        "combo_id": run["combos"][0]["combo_id"],
        "engine_identity": IDENT[preseg_run.ps_engine(method)]}
    for k, v in want.items():                        # the file's own params: the same
        assert saved["params"][k] == v and saved[k] == v, k
    if not method.startswith(("cellpose_", "hybrid_")):     # the hybrid's cells ARE Cellpose
        assert not CELLPOSE_ONLY & set(saved["params"]), "Cellpose defaults leaked in"
    if method.startswith("mesmer_"):
        assert saved["params"]["normalize_input"] is False
        assert saved["params"]["threshold_target"] == (
            "nuclear" if method == "mesmer_nuclei" else "whole_cell")

    page = _page_config(app, out)
    seg = page.get_seg_config()
    assert pc.validate(seg) == block
    assert pc.mismatches(block, normalize_segmentation_config(seg)) == []
    worker = SegmentMergeWorker("unused.zarr", seg_config=seg, output_dir=str(tmp_path / "s2"))
    assert pc.runner_params(worker.seg_config) == dict(want, method=method)


def test_min_size_is_no_longer_forced_to_15(app, tmp_path):
    _, out, path = _use_and_save(tmp_path, "cellpose_wholecell_fusion",
                                 COMBOS["cellpose_wholecell_fusion"])
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    assert saved["min_size"] == saved["params"]["min_size"] == 30
    page = _page_config(app, out)
    assert page._cp_minsize.value() == 30 and page.get_seg_config()["min_size"] == 30


def _told(monkeypatch):
    said = []
    for name in ("information", "warning"):
        monkeypatch.setattr(QtWidgets.QMessageBox, name,
                            staticmethod(lambda *a, **k: said.append((name, a[2]))))
    return said


def test_step2_lets_an_unchanged_hand_over_run(app, tmp_path, monkeypatch):
    _, out, _ = _use_and_save(tmp_path, "stardist_nuclei_dapi", COMBOS["stardist_nuclei_dapi"])
    page = _page_config(app, out)
    said = _told(monkeypatch)
    assert page._check_preseg_contract(page.get_seg_config()) is True
    assert said == []


def test_a_step2_edit_is_refused_as_a_mismatch(app, tmp_path, monkeypatch):
    _, out, _ = _use_and_save(tmp_path, "cellpose_wholecell_fusion",
                              COMBOS["cellpose_wholecell_fusion"])
    page = _page_config(app, out)
    page._cp_minsize.setValue(31)
    said = _told(monkeypatch)
    assert page._check_preseg_contract(page.get_seg_config()) is False
    assert "not the ones chosen in Step1" in said[-1][1] and "min_size" in said[-1][1]


def test_manual_parameters_drop_the_hand_over(app, tmp_path, monkeypatch):
    """Manual source: the user's own parameters, old path -- the contract
    of an earlier loaded file must not ride along."""
    _, out, _ = _use_and_save(tmp_path, "cellpose_nuclei_dapi", COMBOS["cellpose_nuclei_dapi"])
    page = _page_config(app, out)
    page._set_param_source("manual")
    started = {}
    monkeypatch.setattr(page, "_zarr_path", str(tmp_path))
    from block01.ui import step2_page as s2

    class _Stop(Exception):
        pass

    def fake_worker(**kw):
        started.update(kw)
        raise _Stop()

    monkeypatch.setattr(s2, "SegmentMergeWorker", fake_worker)
    with pytest.raises(_Stop):
        page._run()
    assert pc.CONTRACT_KEY not in started["seg_config"]


def test_the_worker_takes_a_hand_over_to_the_engine_process(app, tmp_path, monkeypatch):
    """Never the old in-process Mesmer path: the worker starts the contract's
    engine process (refused to start here, so nothing runs)."""
    from block01.seg_runner.client import EngineProcess, EngineStartError
    from block01.workers.segment_merge_worker import SegmentMergeWorker
    run, out, path = _use_and_save(tmp_path, "mesmer_whole_cell", COMBOS["mesmer_whole_cell"])
    with open(path, encoding="utf-8") as f:
        seg = json.load(f)
    started = []

    def start(self):
        started.append(self.engine)
        raise EngineStartError("not in this test")

    monkeypatch.setattr(EngineProcess, "start", start)
    worker = SegmentMergeWorker("unused.zarr", seg_config=seg, output_dir=str(tmp_path / "s2"))
    errors = []
    worker.error.connect(errors.append)
    worker.run()
    assert started == ["mesmer"]
    assert errors and "the mesmer engine did not start" in errors[0]


def test_a_broken_contract_does_not_load(app, tmp_path, monkeypatch):
    _, out, path = _use_and_save(tmp_path, "stardist_nuclei_dapi", COMBOS["stardist_nuclei_dapi"])
    with open(path, encoding="utf-8") as f:
        saved = json.load(f)
    del saved[pc.CONTRACT_KEY]["engine_identity"]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(saved, f)
    from block01.ui.step2_page import Step2Page
    page = Step2Page()
    said = _told(monkeypatch)
    assert page._load_seg_params_file(path, silent=False) is False
    assert "lacks: engine_identity" in said[-1][1]


# ── the contract itself ─────────────────────────────────────────────────────
@pytest.mark.parametrize("case,expect", [
    ("no_identity", "engine identity is missing"),
    ("mixed", "different engines"),
    ("run_differs", "disagree on the engine"),
    ("no_halo", "does not record: halo_px"),
])
def test_build_refuses_what_it_cannot_vouch_for(tmp_path, case, expect):
    method, params = "stardist_nuclei_dapi", COMBOS["stardist_nuclei_dapi"]
    other = dict(IDENT["stardist"], lib_versions={"stardist": "0.8"})
    kw = {"no_identity": {"identity": {}},
          "mixed": {"identity": [IDENT["stardist"], other]},
          "run_differs": {"run_engine": other},
          "no_halo": {"halo": None}}[case]
    if case == "mixed":
        kw["run_engine"] = IDENT["stardist"]
    run, rdir = _run_on_disk(str(tmp_path), method, params, **kw)
    with pytest.raises(pc.ContractError, match=expect):
        pc.build(run, run["combos"][0]["combo_id"], preseg_run.load_records(rdir))


def test_a_refused_save_writes_nothing(app, tmp_path, monkeypatch):
    """Save builds the contract before writing anything."""
    from block01.ui import main_window as mw
    monkeypatch.setattr(mw, "OUTPUT_DIR", str(tmp_path / "out"))
    run, rdir = _run_on_disk(str(tmp_path / "step1"), "stardist_nuclei_dapi",
                             COMBOS["stardist_nuclei_dapi"], identity={})
    said = _told(monkeypatch)
    w = types.SimpleNamespace(
        _p2_params={"method": "stardist_nuclei_dapi", "params": {}},
        _params_source=mw.PRESEG_SOURCE,
        _preseg_selected={"run": run, "combo_id": run["combos"][0]["combo_id"]},
        _preseg_selection_valid=lambda: (True, ""),
        _preseg_step1_dir=lambda: str(tmp_path / "step1"),
        _preseg_runs_root=lambda: str(tmp_path / "step1"),     # block RM
        search=types.SimpleNamespace(_method_combo=types.SimpleNamespace(currentData=lambda: None)),
        _rois=[], _enabled_rois=lambda: [])          # M2a: Generate first checks the enabled ROIs
    w._preseg_segmentation_config = lambda: mw.MainWindow._preseg_segmentation_config(w)
    w._save_allowed = lambda: mw.MainWindow._save_allowed(w)
    mw.MainWindow._save(w)
    assert "cannot be saved for Step2: the engine identity is missing" in said[-1][1]
    assert not os.path.exists(tmp_path / "out")


@pytest.mark.parametrize("mutate,expect", [
    (lambda b: b.update(version=2), "unknown pre-segmentation contract version 2"),
    (lambda b: b.pop("pixel_key"), "lacks: pixel_key"),
    (lambda b: b.update(engine_identity=dict(b["engine_identity"], engine="mesmer")),
     "engine identity does not fit"),
])
def test_validate_goes_by_the_version_and_the_fields(mutate, expect):
    block = {"version": 1, "method": "stardist_nuclei_dapi", "params": {"prob_thresh": 0.5},
             "halo_px": 200, "pixel_key": "px", "fusion_settings_hash": "fh",
             "preseg_run_id": "r", "combo_id": "c", "engine_identity": IDENT["stardist"]}
    assert pc.validate({"method": "stardist_nuclei_dapi"}) is None          # old file
    assert pc.validate({"method": "stardist_nuclei_dapi", pc.CONTRACT_KEY: block}) == block
    with pytest.raises(pc.ContractError, match="not the contract's"):
        pc.validate({"method": "cellpose_nuclei_dapi", pc.CONTRACT_KEY: block})
    mutate(block)
    with pytest.raises(pc.ContractError, match=expect):
        pc.validate({pc.CONTRACT_KEY: block})


def test_step2s_image_mpp_box_keeps_step1s_precision(app):
    """Step1 offers image mpp to 3 decimals (0.325 at 20x); Step2's box must
    not round it on the way (approved 2026-09-25)."""
    from block01.ui.step2_page import Step2Page
    from block01.utils import segmentation_param_schema as ps
    spec = next(s for s in ps.specs("mesmer_whole_cell") if s.key == "image_mpp")
    page = Step2Page()
    assert page._mesmer_mpp.decimals() == spec.decimals == 3
    page._mesmer_mpp.setValue(0.325)
    assert page._mesmer_mpp.value() == 0.325


def test_mesmer_fixed_rules_are_the_engines():
    """One statement of the rules, and the engine applies the same target."""
    from block01.seg_runner import engines
    for method, target in engines.MESMER_THRESHOLD_TARGET.items():
        assert pc.fixed_rules(method) == {"normalize_input": False, "threshold_target": target}
    assert pc.fixed_rules("cellpose_nuclei_dapi") == {} == pc.fixed_rules("stardist_nuclei_dapi")


@pytest.mark.parametrize("method", ["mesmer_whole_cell", "mesmer_nuclei", "mesmer_nuclear_guided"])
def test_step2_mesmer_keeps_the_fixed_rules_and_checks_its_thresholds(app, tmp_path, monkeypatch,
                                                                      method):
    # Block M: Step2 has no normalize_input control any more; the fixed rules
    # always go with the config, and the thresholds are checked like the rest.
    _, out, _ = _use_and_save(tmp_path, method, COMBOS[method])
    page = _page_config(app, out)
    assert not hasattr(page, "_mesmer_norm")
    seg = page.get_seg_config()
    assert seg["normalize_input"] is False
    assert seg["threshold_target"] == pc.fixed_rules(method)["threshold_target"]
    page._mesmer_maxima.setValue(page._mesmer_maxima.value() + 0.01)
    said = _told(monkeypatch)
    assert page._check_preseg_contract(page.get_seg_config()) is False
    assert "not the ones chosen in Step1" in said[-1][1] and "maxima_threshold" in said[-1][1]


def test_a_mesmer_contract_without_its_fixed_rules_is_refused():
    block = {"version": 1, "method": "mesmer_nuclei",
             "params": {"maxima_threshold": 0.1, "normalize_input": False},
             "halo_px": 200, "pixel_key": "px", "fusion_settings_hash": "fh",
             "preseg_run_id": "r", "combo_id": "c", "engine_identity": IDENT["mesmer"]}
    with pytest.raises(pc.ContractError, match="fixed rules"):
        pc.validate({pc.CONTRACT_KEY: block})
    block["params"]["threshold_target"] = "whole_cell"                       # wrong target
    with pytest.raises(pc.ContractError, match="fixed rules"):
        pc.validate({pc.CONTRACT_KEY: block})
    block["params"]["threshold_target"] = "nuclear"
    assert pc.validate({pc.CONTRACT_KEY: block}) == block


def test_a_chosen_stardist_result_survives_the_method_widgets(app, tmp_path):
    """Picking the same StarDist method in the editor (as a session restore
    does when it puts the draft back on the widgets) must not replace the
    chosen result's parameters with the widgets' -- Save then refused with
    "the chosen parameters are not the run's"."""
    from block01.ui.main_window import MainWindow, PRESEG_SOURCE
    method = "stardist_nuclei_expansion"
    step1 = str(tmp_path / "step1")
    run, rdir = _run_on_disk(step1, method, COMBOS[method])
    widget_params = {"method": method, "params": dict(COMBOS[method], device_preference="gpu_first",
                                                      diameter=None, flow_threshold=0.4)}
    w = types.SimpleNamespace(
        _preseg_run=run, _preseg_records=preseg_run.load_records(rdir),
        _preseg_current=lambda: ("px1", "fh1"), _preseg_current_for_run=lambda _run: ("px1", "fh1"), _check_save_unlock=lambda: None,
        _refresh_preseg_results=lambda: None, _preseg_runs_root=lambda: step1,
        _schedule_step1_session_save=lambda: None, _log_step1_layout=lambda *_: None,
        config=QtWidgets.QWidget(), result_grid=QtWidgets.QWidget(),
        btn_save=QtWidgets.QPushButton(), _fusion_bar_widget=QtWidgets.QWidget(),
        search=types.SimpleNamespace(get_current_params=lambda: dict(widget_params)))
    assert MainWindow._on_preseg_use(w, run["combos"][0]["combo_id"]) is True
    MainWindow._on_step1_segmentation_mode_changed(w, method)
    assert w._params_source == PRESEG_SOURCE
    MainWindow._preseg_segmentation_config(w)            # no ContractError
    # another method in the editor still replaces them (and leaves the result)
    MainWindow._on_step1_segmentation_mode_changed(w, "stardist_nuclei_dapi")
    assert w._params_source == "direct_method"


def test_a_restore_makes_the_chosen_parameters_from_the_run(app, tmp_path):
    """A draft saved with the widgets' parameters under a chosen result (the
    state the bug above left on disk) is healed when the result is restored."""
    from block01.ui.main_window import MainWindow, PRESEG_SOURCE
    method = "stardist_nuclei_expansion"
    step1 = str(tmp_path / "step1")
    run, rdir = _run_on_disk(step1, method, COMBOS[method])
    cid = run["combos"][0]["combo_id"]
    noop = lambda *a, **k: None                       # noqa: E731
    w = types.SimpleNamespace(
        _params_source=PRESEG_SOURCE,
        _p2_params={"method": method, "params": dict(COMBOS[method], device_preference="gpu_first")},
        _preseg_current=lambda: ("px1", "fh1"), _preseg_current_for_run=lambda _run: ("px1", "fh1"), _preseg_runs_root=lambda: step1,
        _preseg_methods=types.SimpleNamespace(set_methods=noop, set_progress=noop),
        _preseg_patches=types.SimpleNamespace(set_selected_ids=noop),
        _start_results_for_run=noop, _refresh_preseg_results=noop, _check_save_unlock=noop,
        _show_montage_patches=noop, _montage_sync_outlines=noop)
    with pytest.MonkeyPatch.context() as mp:
        from block01.ui import main_window as mw
        mp.setattr(mw.run_store, "is_done", lambda d: True)
        assert MainWindow._rm_restore_preseg(w, {"run_dir": rdir, "used_combo": cid}) is True
    assert w._preseg_selected["combo_id"] == cid
    MainWindow._preseg_segmentation_config(w)            # no ContractError


# ── plan §15.5: the pairing rules a cell + nucleus result was made with ───

PAIRED = ("cellpose_wholecell_nuclei", "hybrid_cellpose_stardist")


@pytest.mark.parametrize("method", PAIRED)
def test_a_result_from_older_pairing_rules_cannot_be_used(app, tmp_path, method):
    from block01.ui.main_window import MainWindow
    step1 = str(tmp_path / "step1")
    run, rdir = _run_on_disk(step1, method, COMBOS[method], pairing=None)
    records = preseg_run.load_records(rdir)          # as reloaded from disk
    cid = run["combos"][0]["combo_id"]
    ok, why = preseg_run.selectable(run, records, cid, "px1", "fh1")
    assert not ok and "older cell–nucleus pairing rules" in why
    shown = []
    w = types.SimpleNamespace(_preseg_run=run, _preseg_records=records,
                              _preseg_current=lambda: ("px1", "fh1"), _preseg_current_for_run=lambda _run: ("px1", "fh1"))
    import block01.ui.main_window as mw
    orig = mw.QMessageBox.information
    mw.QMessageBox.information = staticmethod(lambda *a, **k: shown.append(a[2]))
    try:
        assert MainWindow._on_preseg_use(w, cid) is False   # nothing is selected
    finally:
        mw.QMessageBox.information = orig
    assert shown and "older cell–nucleus pairing rules" in shown[0]
    with pytest.raises(pc.ContractError, match="older cell–nucleus pairing rules"):
        pc.build(run, cid, records)


@pytest.mark.parametrize("method", PAIRED)
def test_a_finished_result_reloaded_from_disk_can_be_used(app, tmp_path, method):
    run, rdir = _run_on_disk(str(tmp_path / "step1"), method, COMBOS[method])
    records = preseg_run.load_records(rdir)
    assert all(r["pairing_rules"] == pc.fixed_rules(method)["pairing_rules"]
               for r in records.values())
    assert preseg_run.selectable(run, records, run["combos"][0]["combo_id"], "px1", "fh1")[0]


@pytest.mark.parametrize("method", PAIRED)
def test_an_exported_contract_from_older_pairing_rules_is_refused(app, tmp_path, method):
    _, out, path = _use_and_save(tmp_path, method, COMBOS[method])
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg[pc.CONTRACT_KEY]["params"].pop("pairing_rules")         # as v1.3 wrote it
    with pytest.raises(pc.ContractError, match="older cell–nucleus pairing rules"):
        pc.validate(cfg)
