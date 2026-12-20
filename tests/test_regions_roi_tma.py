"""Synthetic mixed slide: Step2 freezes each ROI's own analysis domain."""
import json
import types

from test_regions_r1 import SHAPE, SID, project  # noqa: F401
from block01.core.regions import analysis as A, document as D, geometry as G, lock as K


def test_roi_append_preserves_other_cores_and_deduplicates():
    import copy
    doc = D.new_document(SID, SHAPE)
    old = D.add_drawn_core(doc, G.circle_polygon(200, 200, 40, SHAPE))
    before = copy.deepcopy(doc["pieces"][old])
    parent = {"bbox_fullres": [0, 500, 500, 1000], "polygon_fullres": None}
    rec = {"slide_id": SID, "version": 1, "core_diameter_px": 80,
           "candidates": [{"candidate_id": 1, "cy": 200, "cx": 700, "radius": 40, "area": 5000},
                          {"candidate_id": 2, "cy": 200, "cx": 200, "radius": 40, "area": 5000}]}
    result = D.append_candidates(doc, rec, parent)
    assert result["cores"] == 1 and doc["pieces"][old] == before
    assert D.append_candidates(doc, rec, parent)["duplicates"] == 1
    assert len(doc["cores"]) == 2


def test_roi_first_append_attaches_map_without_changing_existing_geometry():
    import copy
    from test_regions_r1 import _study
    doc = D.new_document(SID, SHAPE)
    pid = D.add_drawn_core(doc, G.circle_polygon(200, 200, 40, SHAPE))
    uid = doc["pieces"][pid]["owner"]
    before = copy.deepcopy(doc["pieces"][pid])
    rec = {"slide_id": SID, "version": 1, "core_diameter_px": 80,
           "candidates": [{"candidate_id": 1, "cy": 200, "cx": 700, "radius": 40, "area": 5000}]}
    parent = {"bbox_fullres": [0, 500, 500, 1000], "polygon_fullres": None}
    D.append_candidates(doc, rec, parent, _study())
    assert doc["pieces"][pid] == before and doc["cores"][uid]["pieces"] == [pid]
    assert doc["map_sha256"] == _study()["map_sheet"]["sha256"]
    assert doc["positions"] and not any(p["run"] for p in doc["positions"].values())
    assert all("run" not in core for core in doc["cores"].values())


def test_roi_append_skips_conflicts_without_attaching_map():
    import copy
    from test_regions_r1 import _study
    doc = D.new_document(SID, SHAPE)
    D.add_drawn_core(doc, G.circle_polygon(200, 200, 40, SHAPE))
    rec = {"slide_id": SID, "version": 1, "core_diameter_px": 80,
           "candidates": [{"candidate_id": 1, "cy": 200, "cx": 200, "radius": 40, "area": 5000}]}
    parent = {"bbox_fullres": [0, 400, 0, 400], "polygon_fullres": None}
    before = copy.deepcopy(doc)
    result = D.append_candidates(doc, rec, parent, _study())
    assert result["conflicts"] == 1 and not result["cores"] and doc == before


def test_baseline_project_with_a_core_elsewhere_now_runs_roi(tmp_path):
    project_dir = tmp_path / "legacy"
    project_dir.mkdir()
    (project_dir / "project_manifest.json").write_text(json.dumps({"version": 1, "project_schema_version": 2}))
    ws = project_dir / "rois" / "full"
    ws.mkdir(parents=True)
    (ws / "roi_manifest.json").write_text("{}")
    doc = D.new_document(SID, SHAPE)
    D.add_drawn_core(doc, G.circle_polygon(200, 200, 80, SHAPE))
    for core in doc["cores"].values():
        core.pop("run", None)  # legacy documents lacked this field
    K.save(str(ws), doc, None)
    parent = {"bbox_fullres": [800, 1000, 900, 1100], "polygon_fullres": None}
    snapshot = A.build_snapshot(str(ws), SID, ["DAPI"], parent=parent)
    assert snapshot["mode"] == "roi" and not snapshot["cores"]


def test_map_roi_and_tonsil_share_a_saved_document(project, tmp_path, monkeypatch):
    from test_regions_r1 import _finished
    from block01.core import tile_tissue
    from block01.core.tma import study as study_module
    from block01.ui.main_window import MainWindow
    study, doc = _finished()
    for key in doc["positions"]:
        D.set_run(doc, key, True)
    K.save(project, doc, study)
    poly = next(iter(doc["pieces"].values()))["polygon"]
    bbox = G.bbox_of(poly, SHAPE)
    a = {"bbox_fullres": list(bbox), "polygon_fullres": None}
    b = {"bbox_fullres": [SHAPE[0]-10, SHAPE[0], SHAPE[1]-10, SHAPE[1]], "polygon_fullres": None}
    snap_a = A.build_snapshot(project, SID, ["DAPI"], study=study, parent=a)
    snap_b = A.build_snapshot(project, SID, ["DAPI"], study=study, parent=b)
    assert snap_a["mode"] == "tma" and snap_a["cores"]
    assert snap_b["mode"] == "roi" and not snap_b["display_cores"]
    run = tmp_path / "map_run"
    run.mkdir()
    (run / "params.json").write_text(json.dumps({"fusion_settings": {"fusion_config": {
        "nucleus": {"channel": "DAPI", "weight": 1.0}, "groups": {}}}}))
    box = [a["bbox_fullres"]]
    monkeypatch.setattr(tile_tissue, "fused_region", lambda _: (box[0], "s", "DAPI"))
    monkeypatch.setattr(study_module, "load_study", lambda _: study)
    window = types.SimpleNamespace(_regions_files_present=lambda: True,
                                   _regions_context=lambda: {"workspace_dir": project, "slide_id": SID})
    def freeze():
        return MainWindow._step2_manual_regions(window, "stardist_nuclei_expansion", str(run / "fused.zarr"),
                                                None, lambda _: True)
    request, reason = freeze()
    assert reason == "" and request["snapshot"]["mode"] == "tma"
    box[0] = b["bbox_fullres"]
    assert freeze() == (None, "")


def test_two_rois_share_a_save_but_not_an_analysis_domain(project, tmp_path, monkeypatch):
    from block01.core import tile_tissue
    from block01.core.tma import study
    from block01.ui.main_window import MainWindow

    doc = D.new_document(SID, SHAPE)
    D.add_drawn_core(doc, G.circle_polygon(200, 200, 80, SHAPE))
    # A legacy document may have no per-core Run field.
    for core in doc["cores"].values():
        core.pop("run")
    K.save(project, doc, None)
    parent_a = {"bbox_fullres": [0, 400, 0, 400], "polygon_fullres": None}
    parent_b = {"bbox_fullres": [800, 1000, 1000, 1200], "polygon_fullres": None}
    a = A.build_snapshot(project, SID, ["DAPI"], parent=parent_a)
    b = A.build_snapshot(project, SID, ["DAPI"], parent=parent_b)
    assert a["mode"] == "cores" and len(a["cores"]) == 1
    assert b["mode"] == "roi" and not b["cores"] and not b["display_cores"]
    assert A.is_current(project, a) and A.is_current(project, b)

    run = tmp_path / "run"
    run.mkdir()
    (run / "params.json").write_text(json.dumps({"fusion_settings": {"fusion_config": {
        "nucleus": {"channel": "DAPI", "weight": 1.0}, "groups": {}}}}))
    monkeypatch.setattr(study, "load_study", lambda _: None)
    box = [parent_a["bbox_fullres"]]
    monkeypatch.setattr(tile_tissue, "fused_region", lambda _: (box[0], "s", "DAPI"))
    window = types.SimpleNamespace(_regions_files_present=lambda: True,
                                   _regions_context=lambda: {"workspace_dir": project, "slide_id": SID})
    def freeze():
        return MainWindow._step2_manual_regions(window, "stardist_nuclei_expansion", str(run / "fused.zarr"),
                                                None, lambda _: True)
    request, reason = freeze()
    assert reason == "" and request["snapshot"]["mode"] == "cores"
    box[0] = parent_b["bbox_fullres"]
    assert freeze() == (None, "")


def test_baseline_frozen_snapshot_keeps_identity_and_display(project, tmp_path):
    from block01.core.regions import display

    doc = D.new_document(SID, SHAPE)
    piece = D.add_drawn_core(doc, G.circle_polygon(200, 200, 80, SHAPE))
    old_uid = doc["pieces"][piece]["owner"]
    doc["cores"]["synthetic-core"] = doc["cores"].pop(old_uid)
    doc["pieces"][piece]["owner"] = "synthetic-core"
    K.save(project, doc, None)
    path = tmp_path / 'old_snapshot.json'
    parent = {'bbox_fullres': [0, 400, 0, 400], 'polygon_fullres': None}
    frozen = A.build_snapshot(project, SID, ['DAPI'], parent=parent)
    # Identity generated by v17 0df09c0 on the same synthetic geometry.
    assert frozen['identity'] == '81677275cdcff0cc2ce961e3f87dbfb7b8ec97a4eb3e19db174d3ce5febef8a3'
    path.write_text(json.dumps(frozen))
    current = A.build_snapshot(project, SID, ['DAPI'], parent=parent)
    assert frozen['mode'] == 'cores' and frozen['identity'] == current['identity']
    assert A.identity(frozen) == frozen['identity'] and A.is_current(project, frozen)
    drawn = display.snapshot_items(frozen)
    D.set_core_runs(doc, list(doc['cores']), False)
    K.save(project, doc, None)
    assert not A.is_current(project, frozen)
    assert display.snapshot_items(json.loads(path.read_text())) == drawn
    assert json.loads(path.read_text()) == frozen


def test_baseline_roi_and_tma_snapshots_remain_current(project, tmp_path):
    from test_regions_r1 import _finished

    study, mapped = _finished()
    for key in mapped['positions']:
        D.set_run(mapped, key, True)
    cases = [
        (D.new_document(SID, SHAPE), None, {'bbox_fullres': [0, 400, 0, 400], 'polygon_fullres': None},
         '19b7e6e4f82db37ec36bfb68186baf2d55deb874fbd9b2bd93be86488a8ad4ad'),
        (mapped, study, None, '4a7c786a4c329d1489a5b4b92fa545f1e87d0d554518a9e5016b0ba901def59c'),
        (mapped, study, {'bbox_fullres': list(G.bbox_of(next(iter(mapped['pieces'].values()))['polygon'], SHAPE)),
                         'polygon_fullres': None}, 'f737466b43e0eb9ce6ff5099aac9b444f5ac98a1812bacad926407bca46f9904'),
    ]
    for doc, sheet, parent, expected in cases:
        K.save(project, doc, sheet)
        snap = A.build_snapshot(project, SID, ['DAPI'], study=sheet, parent=parent)
        assert snap['identity'] == expected and A.is_current(project, snap, study=sheet)


def test_concave_parent_excludes_bbox_only_overlap():
    doc = D.new_document(SID, SHAPE)
    D.add_drawn_core(doc, [[250, 250], [280, 250], [280, 280], [250, 280]])
    parent = {'bbox_fullres': [0, 400, 0, 400],
              'polygon_fullres': [[0, 0], [399, 0], [399, 80], [80, 80], [80, 399], [0, 399]]}
    assert A.analysis_mode(doc, None, parent) == 'roi'
    from block01.qt.QtWidgets import QApplication
    from block01.ui.regions.page import RegionsPage
    from block01.ui.tma.draft import DraftHolder
    app = QApplication.instance() or QApplication([])
    page = RegionsPage()
    page.ctx = {'full_wsi': False, 'parent': parent}
    page.holder = DraftHolder(doc)
    assert not page.cores.in_scope(next(iter(doc['cores'])))
    page.shutdown()


def test_candidate_conflict_uses_combined_core_outline():
    doc = D.new_document(SID, SHAPE)
    a = D.add_drawn_core(doc, [[100, 100], [140, 100], [140, 140], [100, 140]])
    b = D.add_drawn_core(doc, [[300, 100], [340, 100], [340, 140], [300, 140]])
    D.merge_pieces(doc, [a, b], None)
    parent = {'bbox_fullres': [90, 150, 200, 240], 'polygon_fullres': None}
    assert A.analysis_mode(doc, None, parent) == 'cores'
    from block01.qt.QtWidgets import QApplication
    from block01.ui.regions.page import RegionsPage
    from block01.ui.tma.draft import DraftHolder
    app = QApplication.instance() or QApplication([])
    page = RegionsPage()
    page.ctx = {'full_wsi': False, 'parent': parent}
    page.holder = DraftHolder(doc)
    assert page.cores.in_scope(doc['pieces'][a]['owner'])
    page.shutdown()
    rec = {'slide_id': SID, 'version': 1, 'core_diameter_px': 20,
           'candidates': [{'candidate_id': 1, 'cy': 140, 'cx': 220, 'radius': 10, 'area': 314}]}
    result = D.append_candidates(doc, rec, parent)
    assert result['conflicts'] == 1 and result['cores'] == 0


def test_three_rois_exclusions_and_unrunnable_core(project):
    import pytest
    doc = D.new_document(SID, SHAPE)
    a = D.add_drawn_core(doc, G.circle_polygon(200, 200, 40, SHAPE))
    c = D.add_drawn_core(doc, G.circle_polygon(800, 200, 40, SHAPE))
    D.set_core_run(doc, doc['pieces'][c]['owner'], False)
    pa = {'bbox_fullres': [100, 300, 100, 300], 'polygon_fullres': None}
    pb = {'bbox_fullres': [350, 500, 780, 900], 'polygon_fullres': None}
    empty = {'bbox_fullres': [500, 600, 780, 900], 'polygon_fullres': None}
    pc = {'bbox_fullres': [700, 900, 100, 300], 'polygon_fullres': None}
    K.save(project, doc, None)
    assert A.build_snapshot(project, SID, ['DAPI'], parent=pa)['mode'] == 'cores'
    assert not A.build_snapshot(project, SID, ['DAPI'], parent=pb)['exclusions']
    D.add_exclusion(doc, [[810, 410], [850, 410], [850, 450], [810, 450]], ['fold'])
    K.save(project, doc, None)
    b = A.build_snapshot(project, SID, ['DAPI'], parent=pb)
    assert b['mode'] == 'roi' and b['exclusions']
    assert A.build_snapshot(project, SID, ['DAPI'], parent=empty)['mode'] == 'roi'
    with pytest.raises(A.AnalysisError):
        A.build_snapshot(project, SID, ['DAPI'], parent=pc)
    doc['pieces'][a]['polygon'] = G.circle_polygon(220, 220, 40, SHAPE)
    K.save(project, doc, None)
    assert A.build_snapshot(project, SID, ['DAPI'], parent=pb)['identity'] == b['identity']


def test_roi_candidate_append_preserves_sample_overrides():
    from test_regions_r1 import _finished
    from block01.core.tma.cores import position_key
    study, doc = _finished()
    original = next(p for p in study['map_sheet']['positions'] if p['donor_block_id'])
    key = position_key(SID, study['map_sheet']['sha256'], original['position_id'])
    D.set_sample_field(doc, key, 'donor', 'Corrected', original['donor_block_id'])
    parent = {'bbox_fullres': [0, SHAPE[0], 0, SHAPE[1]], 'polygon_fullres': None}
    rec = {'slide_id': SID, 'version': doc['candidates_version'], 'core_diameter_px': 20,
           'candidates': [{'candidate_id': 999, 'cy': 1300, 'cx': 1000, 'radius': 10, 'area': 300}]}
    D.append_candidates(doc, rec, parent, study)
    assert doc['positions'][key]['donor_override'] == 'Corrected'


def test_sample_override_changes_each_roi_that_selects_the_shared_core(project):
    from test_regions_r1 import _finished
    from block01.core.tma.cores import position_key
    study, doc = _finished()
    uid, core = next((u, c) for u, c in doc['cores'].items() if c['position_key'])
    key = core['position_key']
    original = next(p for p in study['map_sheet']['positions']
                    if position_key(SID, study['map_sheet']['sha256'], p['position_id']) == key)
    D.set_run(doc, key, True)
    bbox = list(G.bbox_of(doc['pieces'][core['pieces'][0]]['polygon'], SHAPE))
    parents = [{'bbox_fullres': bbox, 'polygon_fullres': None},
               {'bbox_fullres': [max(0, bbox[0]-10), min(SHAPE[0], bbox[1]+10),
                                 max(0, bbox[2]-10), min(SHAPE[1], bbox[3]+10)],
                'polygon_fullres': None}]
    K.save(project, doc, study)
    before = [A.build_snapshot(project, SID, ['DAPI'], study=study, parent=p) for p in parents]
    D.set_sample_field(doc, key, 'donor', 'Shared correction', original['donor_block_id'])
    K.save(project, doc, study)
    after = [A.build_snapshot(project, SID, ['DAPI'], study=study, parent=p) for p in parents]
    for old, new in zip(before, after):
        assert any(c['position_key'] == key for c in new['cores'])
        assert old['identity'] != new['identity']
        assert next(c for c in new['cores'] if c['position_key'] == key)['donor_block_id'] == 'Shared correction'
