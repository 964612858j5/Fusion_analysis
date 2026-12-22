"""Step4 multi-ROI page behaviour on synthetic projects."""
import json
from pathlib import Path

import anndata
from test_step4_page import _page, _app
from test_quant_sources import build_project
from block01.ui.main_window import MainWindow
from block01.core.project_identity import region_id_of_roi


def project(tmp_path, nuclei=False):
    return build_project(tmp_path, rois=[('R1', [0, 60, 0, 60]),
                                         ('R2', [60, 120, 60, 120])], nuclei=nuclei)


def test_all_rois_is_the_default(tmp_path):
    p = project(tmp_path)
    page = _page(); page.set_run(p['run_dir'])
    assert page._roi_combo.currentText() == 'All ROIs (2)'
    assert page._all_note.text() == 'All ROIs are included, even when hidden in Step3.'
    assert page._out_edit.text().endswith('All_ROIs')
    assert page._btn_run.isEnabled()


def test_one_region_page_is_unchanged(tmp_path):
    p = build_project(tmp_path); page = _page(); page.set_run(p['run_dir'])
    assert page._roi_combo.count() == 1 and not page._roi_combo.isEnabled()
    assert page._all_note.isHidden()


def test_choosing_one_roi_quantifies_it_alone(tmp_path):
    p = project(tmp_path); path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text()); meta['skipped_rois'] = [{'roi_name': 'R3', 'reason': 'empty'}]
    path.write_text(json.dumps(meta)); page = _page(); page.set_run(p['run_dir'])
    page._roi_combo.setCurrentIndex(2); page._run(); page._worker.wait(60000)
    for _ in range(50): _app.processEvents()
    assert not page._errors
    data = anndata.read_h5ad(page._worker.outputs['h5ad'])
    assert set(data.obs.roi_name.astype(str)) == {'R2'}
    prov = json.loads(Path(page._worker.outputs['provenance']).read_text())
    assert prov['skipped_rois'][0]['reason'] == 'empty'


def test_same_run_keeps_the_choice_new_run_starts_at_all(tmp_path):
    (tmp_path / 'a').mkdir(); (tmp_path / 'b').mkdir()
    p = project(tmp_path / 'a'); q = project(tmp_path / 'b')
    page = _page(); page.set_run(p['run_dir']); page._roi_combo.setCurrentIndex(2)
    page.set_run(p['run_dir']); assert page._roi_combo.currentData() == 'R2'
    page._load_run(); assert page._roi_combo.currentData() == 'R2'          # Enter in the Run field
    page.set_run(q['run_dir']); assert page._roi_combo.currentData() is None


def test_hidden_rois_are_included(tmp_path):
    p = project(tmp_path)
    window = MainWindow()
    try:
        window._rois = [dict(name='R1', bbox_fullres=[0, 60, 0, 60]),
                        dict(name='R2', bbox_fullres=[60, 120, 60, 120])]
        window._roi_slide_id = 'slide'
        window._disabled_region_ids = {region_id_of_roi('slide', window._rois[1])}
        window._project_state.choose_segmentation_run(p['run_dir'], 'R1', origin='step3')
        run, roi = window._step4_choice()
        window._step4.set_run(run, roi)
        assert [j.roi_name for j in window._step4._jobs] == ['R1', 'R2']
    finally:
        window.close()


def test_skipped_rois_are_named(tmp_path):
    p = project(tmp_path); path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text()); meta['skipped_rois'] = [{'roi_name': 'R3', 'reason': 'empty'}]
    path.write_text(json.dumps(meta)); page = _page(); page.set_run(p['run_dir'])
    assert page._skipped_lbl.text() == 'R3 was skipped in this run: empty'
    page._roi_combo.setCurrentIndex(1); assert 'R3 was skipped' in page._skipped_lbl.text()


def test_refusal_names_the_roi(tmp_path):
    p = project(tmp_path); path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text()); meta['rois'][1]['bbox_fullres'] = None
    path.write_text(json.dumps(meta)); page = _page(); page.set_run(p['run_dir'])
    assert 'R2' in page.refusal() and not page._btn_run.isEnabled()


def test_nuclear_options_need_every_roi(tmp_path):
    p = project(tmp_path, nuclei=True); path = Path(p['run_dir']) / 'segmentation_meta.json'
    meta = json.loads(path.read_text()); meta['rois'][1]['label_store']['nucleus'] = None
    path.write_text(json.dumps(meta)); page = _page(); page.set_run(p['run_dir'])
    for cb in (page._region_checks['nucleus'], page._region_checks['cytoplasm'], page._feature_checks['nuclear_summary']):
        assert not cb.isEnabled()
        assert cb.toolTip() == 'R2 — this run has no nuclei beside its cells: nucleus / cytoplasm are not available'


def test_finished_box_counts_the_rois(tmp_path):
    p = project(tmp_path); page = _page(); page.set_run(p['run_dir']); titles = []
    page._announce = lambda title, text: titles.append(title)
    page._on_finished(str(tmp_path), 'features')
    assert titles == ['Feature extraction complete — 2 ROIs']


def test_page_runs_all_rois_end_to_end(tmp_path):
    p = project(tmp_path); page = _page(); page.set_run(p['run_dir']); page._run()
    page._worker.wait(60000)
    for _ in range(50): _app.processEvents()
    assert not page._errors
    data = anndata.read_h5ad(page._worker.outputs['h5ad'])
    assert set(data.obs.roi_name.astype(str)) == {'R1', 'R2'}


def test_stop_then_page_is_usable(tmp_path):
    p = project(tmp_path); page = _page(); page.set_run(p['run_dir']); page._run(); page._stop()
    page._worker.wait(60000)
    for _ in range(50): _app.processEvents()
    assert page._btn_run.isEnabled()
    page._roi_combo.setCurrentIndex(1)
    assert page._job.roi_name == 'R1'
