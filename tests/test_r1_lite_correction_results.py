import pytest
import zarr

from block01.ui.step0.search_ctrl import correction_product_problem, read_corrected_zarr_state


@pytest.fixture
def product(tmp_path):
    path = str(tmp_path / 'product.zarr')
    root = zarr.open_group(path, mode='w')
    rois = [{'name': 'Tumour 1', 'bbox_fullres': [0, 3, 0, 4]},
            {'name': 'Tumour 2!', 'bbox_fullres': [4, 9, 2, 8], 'closed': True}]
    root.attrs['roi_names'] = [r['name'] for r in rois]
    for key, roi in zip(('Tumour_1', 'Tumour_2_'), rois):
        box = roi['bbox_fullres']
        group = root.create_group(key)
        group.attrs.update({'roi_name': roi['name'], 'bbox_fullres': box})
        for channel in ('CD68', 'CD3'):
            array = group.create_dataset(channel, shape=(box[1]-box[0], box[3]-box[2]), chunks=(2, 2))
            array.attrs.update({'roi_bbox_fullres': box, 'correction_method': 'tophat',
                                'correction_param_value': 1, 'bg_compute_path': 'cpu'})
    return path, root, rois


DECISIONS = {'CD68': 'TopHat', 'CD3': 'cuCIM', 'DAPI': 'original'}


def test_healthy_and_legacy(product):
    path, root, rois = product
    assert correction_product_problem(root, rois, DECISIONS) is None
    before = read_corrected_zarr_state(path)
    signatures, geometry = read_corrected_zarr_state(path, include_polygons=True)
    assert signatures == before[0] and len(geometry) == 2
    del root['Tumour_2_']['CD3'].attrs['roi_bbox_fullres']
    assert correction_product_problem(root, rois, DECISIONS) is None


@pytest.mark.parametrize('damage', ['group', 'channel', 'group_bbox', 'array_bbox', 'shape', 'rename'])
def test_damage(product, damage):
    path, root, rois = product
    group = root['Tumour_2_']
    if damage == 'group':
        del root['Tumour_2_']
    elif damage == 'channel':
        del group['CD68']
    elif damage == 'group_bbox':
        group.attrs['bbox_fullres'] = [5, 10, 2, 8]
    elif damage == 'array_bbox':
        group['CD68'].attrs['roi_bbox_fullres'] = [5, 10, 2, 8]
    elif damage == 'shape':
        del group['CD68']
        array = group.create_dataset('CD68', shape=(4, 6))
        array.attrs.update({'correction_method': 'tophat', 'correction_param_value': 1, 'bg_compute_path': 'cpu'})
    else:
        zarr.copy_store(root.store, root.store, source_path='Tumour_2_', dest_path='renamed')
        del root['Tumour_2_']
    assert correction_product_problem(root, rois, DECISIONS)
    signatures, geometry = read_corrected_zarr_state(path, include_polygons=True)
    if damage in ('array_bbox', 'shape'):
        assert 'CD68' not in signatures and 'CD3' in signatures
    if damage == 'rename':
        assert not geometry


def test_absent_and_full_wsi(tmp_path):
    assert correction_product_problem(None, [], {'DAPI': 'original'}) is None
    assert correction_product_problem(None, [], {'CD68': 'tophat'})
    root = zarr.open_group(str(tmp_path / 'full.zarr'), mode='w')
    roi = {'name': 'Full WSI', 'bbox_fullres': [0, 4, 0, 6]}
    group = root.create_group('Full_WSI')
    group.attrs['bbox_fullres'] = roi['bbox_fullres']
    group.create_dataset('CD68', shape=(4, 6))
    assert correction_product_problem(root, [roi], {'CD68': 'cucim'}) is None
    del group['CD68']
    assert correction_product_problem(root, [roi], {'CD68': 'cucim'})
    assert correction_product_problem(root, [roi], {'CD68': 'original'}) is None


def test_metadata_only(product):
    _, root, rois = product
    class CountingStore(zarr.storage.BaseStore):
        def __init__(self, wrapped):
            self.wrapped = wrapped
            self.reads = []
        def __getitem__(self, key):
            self.reads.append(key)
            return self.wrapped[key]
        def __iter__(self):
            return iter(self.wrapped)
        def __len__(self):
            return len(self.wrapped)
        def __setitem__(self, key, value):
            self.wrapped[key] = value
        def __delitem__(self, key):
            del self.wrapped[key]
    store = CountingStore(root.store)
    opened = zarr.open_group(store, mode='r')
    assert correction_product_problem(opened, rois, DECISIONS) is None
    assert not [k for k in store.reads if k.split('/')[-1][0].isdigit()]


def test_duplicate_sanitized_names_and_malformed(tmp_path):
    root = zarr.open_group(str(tmp_path / 'duplicate.zarr'), mode='w')
    rois = [{'name': 'A B', 'bbox_fullres': [0, 2, 0, 3]},
            {'name': 'A_B', 'bbox_fullres': [2, 4, 0, 3]}]
    for key, roi in zip(('A_B', 'A_B_2'), rois):
        group = root.create_group(key)
        group.attrs.update({'roi_name': roi['name'], 'bbox_fullres': roi['bbox_fullres']})
        group.create_dataset('C', shape=(2, 3))
    assert correction_product_problem(root, rois, {'C': 'tophat'}) is None
    assert correction_product_problem(root, rois, {'C': {'method': 'tophat'}})
    assert correction_product_problem(root, [{'name': 'bad'}], {'C': 'tophat'})


def test_swapped_groups_not_reusable(product):
    path, root, _ = product
    zarr.copy_store(root.store, root.store, source_path='Tumour_1', dest_path='temp')
    del root['Tumour_1']
    zarr.copy_store(root.store, root.store, source_path='Tumour_2_', dest_path='Tumour_1')
    del root['Tumour_2_']
    zarr.copy_store(root.store, root.store, source_path='temp', dest_path='Tumour_2_')
    del root['temp']
    assert read_corrected_zarr_state(path, include_polygons=True) == ({}, [])


@pytest.mark.parametrize('which', ['saved', 'group', 'array'])
def test_fractional_bbox(product, which):
    path, root, rois = product
    if which == 'saved':
        rois[1]['bbox_fullres'][0] = 4.5
    elif which == 'group':
        root['Tumour_2_'].attrs['bbox_fullres'] = [4.5, 9, 2, 8]
    else:
        root['Tumour_2_']['CD68'].attrs['roi_bbox_fullres'] = [4.5, 9, 2, 8]
    assert correction_product_problem(root, rois, DECISIONS)
    if which == 'array':
        assert 'CD68' not in read_corrected_zarr_state(path, include_polygons=True)[0]


def test_malformed_root_attrs(product):
    path, _, _ = product
    with open(path + '/.zattrs', 'w') as f:
        f.write('{')
    assert read_corrected_zarr_state(path, include_polygons=True) == ({}, [])


def test_unreadable_config_ready_gates_report_existing_refusals(tmp_path, monkeypatch):
    from test_v17_shared_intensity import _saved_workspace
    from block01.core import step0_handoff
    w, page, _, _ = _saved_workspace(tmp_path, monkeypatch)
    try:
        manifest = step0_handoff.read_manifest(w.step0_output['step0_manifest_path'])
        with open(manifest['correction_config_path'], 'w') as f:
            f.write('{')
        w._step1_context_ready = True
        messages = []
        assert w._handoff_ready(lambda: None, messages.append) == 'refused'
        assert messages == ['Step1 is not ready: load a valid Step0 handoff or use Load Previous Step1 Session.']
        assert not w._step3_entry_ready()
        assert w._step3_refusal_box.text() == ('Step3 is not ready: load a valid Step0 handoff or use '
                                                'Load Previous Step1 Session.')
    finally:
        w.close()


def _corrected_workspace(tmp_path, monkeypatch):
    import time
    import tifffile
    from block01.qt import QtWidgets
    from block01.core import step0_handoff
    from test_v17_shared_intensity import _saved_workspace
    w, page, _, _ = _saved_workspace(tmp_path, monkeypatch)
    messages = []
    for kind in ('warning', 'information', 'critical'):
        monkeypatch.setattr(QtWidgets.QMessageBox, kind, lambda *a: messages.append((a[1], a[2])))
    pixels = tifffile.imread(page.ome_path)
    page.loader._read_roi_zarr = lambda i, y0, y1, x0, x1: pixels[i, y0:y1, x0:x1]
    page._channel_decisions['CD3'] = 'tophat'
    w.step0_done = False
    page._btn_continue.click()
    deadline = time.monotonic() + 30
    while not w.step0_done and time.monotonic() < deadline:
        QtWidgets.QApplication.processEvents()
        time.sleep(.02)
    assert w.step0_done, messages
    manifest = step0_handoff.read_manifest(w.step0_output['step0_manifest_path'])
    return w, page, manifest, messages


@pytest.mark.parametrize("damage", ["group", "channel", "group_bbox", "array_bbox", "shape", "rename", "store"])
def test_real_save_repairs_damage(tmp_path, monkeypatch, damage):
    import time
    from block01.qt import QtWidgets
    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    try:
        root = zarr.open_group(manifest['corrected_zarr_path'], mode='a')
        key = list(root.group_keys())[1]
        group = root[key]
        if damage == 'group':
            del root[key]
        elif damage == 'channel':
            del group['CD3']
        elif damage == 'group_bbox':
            box = list(group.attrs['bbox_fullres'])
            box[0] += 1
            box[1] += 1
            group.attrs['bbox_fullres'] = box
        elif damage == 'array_bbox':
            box = list(group['CD3'].attrs['roi_bbox_fullres'])
            box[0] += 1
            group['CD3'].attrs['roi_bbox_fullres'] = box
        elif damage == 'shape':
            attrs = dict(group['CD3'].attrs)
            del group['CD3']
            group.create_dataset('CD3', shape=(1, 1)).attrs.update(attrs)
        elif damage == 'rename':
            zarr.copy_store(root.store, root.store, source_path=key, dest_path='renamed')
            del root[key]
        else:
            import shutil
            shutil.rmtree(manifest['corrected_zarr_path'])
        assert w._check_correction_results() is None
        assert messages[-1] == ('Correction results', 'Correction results are incomplete. Save again in Step0.')
        page._btn_continue.click()
        deadline = time.monotonic() + 30
        while not w.step0_done and time.monotonic() < deadline:
            QtWidgets.QApplication.processEvents()
            time.sleep(.02)
        assert w.step0_done, messages
        assert w._check_correction_results() is True
    finally:
        w.close()


@pytest.mark.parametrize('target,location', [('', "group='Tumour_2_'"), ('/CD68', "channel='CD68'")])
def test_unreadable_metadata_identifies_location(product, target, location):
    path, _, rois = product
    with open(path + '/Tumour_2_' + target + '/.zattrs', 'w') as f:
        f.write('{')
    root = zarr.open_group(path, mode='r')
    reason = correction_product_problem(root, rois, DECISIONS)
    assert "ROI='Tumour 2!'" in reason and location in reason


@pytest.mark.parametrize('entry', ['_go_to_step1', '_go_to_regions', '_go_to_step3'])
def test_entry_after_array_deleted(tmp_path, monkeypatch, capsys, entry):
    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    try:
        root = zarr.open_group(manifest['corrected_zarr_path'], mode='a')
        del root[list(root.group_keys())[1]]['CD3']
        messages.clear()
        capsys.readouterr()
        getattr(w, entry)()
        output = capsys.readouterr().out
        assert messages == [('Correction results', 'Correction results are incomplete. Save again in Step0.')]
        assert w._stack.currentWidget() is page
        assert not getattr(w, '_step3_refusal_box', None) or not w._step3_refusal_box.isVisible()
        assert output.count('[Step0] Correction results incomplete: ') == 1
    finally:
        w.close()


def test_previous_session_damaged_product_has_one_message(tmp_path, monkeypatch):
    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    try:
        root = zarr.open_group(manifest['corrected_zarr_path'], mode='a')
        del root[list(root.group_keys())[1]]['CD3']
        messages.clear()
        session = {'source_identity': w.step0_output.get('source_identity')}
        assert not w._restore_step1_session_v2(session, w.step0_output['step0_manifest_path'])
        assert messages == [('Correction results', 'Correction results are incomplete. Save again in Step0.')]
        assert w._stack.currentWidget() is page
        for entry in ('_go_to_step1', '_go_to_regions', '_go_to_step3'):
            messages.clear()
            getattr(w, entry)()
            assert messages == [('Correction results', 'Correction results are incomplete. Save again in Step0.')]
    finally:
        w.close()


def test_unchanged_save_does_not_recompute(tmp_path, monkeypatch):
    import os
    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    try:
        path = manifest['corrected_zarr_path']
        before = {os.path.join(d, f): os.stat(os.path.join(d, f)).st_mtime_ns
                  for d, _, files in os.walk(path) for f in files}
        messages.clear()
        page._btn_continue.click()
        after = {os.path.join(d, f): os.stat(os.path.join(d, f)).st_mtime_ns
                 for d, _, files in os.walk(path) for f in files}
        assert after == before
        assert any('no changes' in text.lower() for _, text in messages)
    finally:
        w.close()


@pytest.mark.parametrize("destination", ["roi_config.json", "patch_config.json", "step0_roi_result.json"])
@pytest.mark.parametrize("reopen", [False, True])
def test_interrupted_publication_refused_then_save_repairs(tmp_path, monkeypatch, destination, reopen):
    import copy
    import os
    import time
    from block01.qt import QtWidgets
    from block01.core import step0_handoff
    from test_step0_workspace_geometry_ready import geometry, settle
    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    try:
        rois = copy.deepcopy(page._roi_model.rois)
        roi = rois[1]
        roi['bbox_fullres'][0] += 1
        roi['bbox_fullres'][1] += 1
        for point in roi['polygon_fullres']:
            point[1] += 1
        geometry(page, rois, list(page._roi_model.patches))
        settle(page)
        monkeypatch.setattr(page, '_ask_region_changed', lambda: 'overwrite')
        real_replace = os.replace
        failures = []
        def fail_publication(src, dst):
            if os.path.basename(dst) == destination:
                failures.append(dst)
                raise OSError('disk full')
            return real_replace(src, dst)
        messages.clear()
        w.step0_done = False
        with monkeypatch.context() as m:
            m.setattr(step0_handoff.os, 'replace', fail_publication)
            page._btn_continue.click()
            deadline = time.monotonic() + 30
            while not failures and time.monotonic() < deadline:
                QtWidgets.QApplication.processEvents()
                time.sleep(.02)
            assert failures, messages
            QtWidgets.QApplication.processEvents()
        if reopen:
            import tifffile
            from block01.ui.main_window import MainWindow
            import json
            old_manifest = step0_handoff.read_manifest(os.path.join(page._roi_context['step_dirs']['step0'], 'step0_roi_result.json'))
            with open(old_manifest['roi_config_path']) as f:
                published_rois = json.load(f)
            with open(old_manifest['correction_config_path']) as f:
                published_config = json.load(f)
            decisions = dict(published_config.get('channel_decisions') or {})
            decisions.update(old_manifest.get('corrected_decisions') or {})
            mismatch = correction_product_problem(
                zarr.open(old_manifest['corrected_zarr_path'], mode='r'), published_rois, decisions)
            slide, output = page.ome_path, page.output_dir
            workspace = page._roi_context['roi_id']
            w.close()
            w = MainWindow()
            page = w._step0
            monkeypatch.setattr(page, '_choose_workspace', lambda rows: next(
                row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace))
            page._ome_path_edit.setText(slide)
            page._out_path_edit.setText(output)
            messages.clear()
            page._reload_from_paths()
            QtWidgets.QApplication.processEvents()
            assert messages == ([('Correction results', 'Correction results are incomplete. Save again in Step0.')] if mismatch else [])
            pixels = tifffile.imread(slide)
            page.loader._read_roi_zarr = lambda i, y0, y1, x0, x1: pixels[i, y0:y1, x0:x1]
        monkeypatch.setattr(page, '_ask_region_changed', lambda: 'overwrite')
        w.step0_done = False
        page._btn_continue.click()
        deadline = time.monotonic() + 30
        while not w.step0_done and time.monotonic() < deadline:
            QtWidgets.QApplication.processEvents()
            time.sleep(.02)
        assert w.step0_done, messages
        assert w._check_correction_results() is True
        current = step0_handoff.read_manifest(w.step0_output['step0_manifest_path'])
        import json
        with open(current['roi_config_path']) as f:
            saved_rois = json.load(f)
        assert step0_handoff.roi_records_match(saved_rois, page._roi_model.rois)
        w._go_to_step1()
        assert w._stack.currentIndex() == 1
    finally:
        w.close()


@pytest.mark.parametrize('damage', ['healthy', 'array', 'root_attrs', 'array_zarray', 'array_zattrs'])
def test_fresh_window_reload_and_repair(tmp_path, monkeypatch, damage):
    import time
    import tifffile
    from block01.qt import QtWidgets
    from block01.ui.main_window import MainWindow
    from block01.core import step0_handoff
    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    slide, output = page.ome_path, page.output_dir
    workspace = page._roi_context['roi_id']
    original_rois = list(page._roi_model.rois)
    w.close()
    if damage == 'array':
        root = zarr.open_group(manifest['corrected_zarr_path'], mode='a')
        del root[list(root.group_keys())[1]]['CD3']
    elif damage == 'root_attrs':
        with open(manifest['corrected_zarr_path'] + '/.zattrs', 'w') as f:
            f.write('{')
    elif damage in ('array_zarray', 'array_zattrs'):
        root = zarr.open_group(manifest['corrected_zarr_path'], mode='r')
        key = list(root.group_keys())[1]
        with open(f"{manifest['corrected_zarr_path']}/{key}/CD3/.{damage[6:]}", 'w') as f:
            f.write('{')
    w = MainWindow()
    page = w._step0
    try:
        monkeypatch.setattr(page, '_choose_workspace', lambda rows: next(
            row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace))
        page._ome_path_edit.setText(slide)
        page._out_path_edit.setText(output)
        messages.clear()
        page._reload_from_paths()
        QtWidgets.QApplication.processEvents()
        expected = [] if damage == 'healthy' else [('Correction results', 'Correction results are incomplete. Save again in Step0.')]
        assert messages == expected
        assert step0_handoff.roi_records_match(original_rois, page._roi_model.rois)
        assert page._channel_decisions['CD3'].lower() == 'tophat'
        if damage != 'healthy':
            assert w._stack.currentWidget() is page
            pixels = tifffile.imread(slide)
            page.loader._read_roi_zarr = lambda i, y0, y1, x0, x1: pixels[i, y0:y1, x0:x1]
            page._btn_continue.click()
            deadline = time.monotonic() + 30
            while not w.step0_done and time.monotonic() < deadline:
                QtWidgets.QApplication.processEvents()
                time.sleep(.02)
            assert w.step0_done, messages
            assert w._check_correction_results() is True
            assert page._roi_context['roi_id'] == workspace
        w._go_to_step1()
        assert w._stack.currentIndex() == 1
    finally:
        w.close()


@pytest.mark.parametrize('store', [True, False])
def test_no_corrected_channels_reopen(tmp_path, monkeypatch, store):
    import shutil
    from block01.qt import QtWidgets
    from block01.ui.main_window import MainWindow
    from block01.core import step0_handoff
    from test_v17_shared_intensity import _saved_workspace
    w, page, rois, _ = _saved_workspace(tmp_path, monkeypatch)
    manifest = step0_handoff.read_manifest(w.step0_output['step0_manifest_path'])
    slide, output, workspace = page.ome_path, page.output_dir, page._roi_context['roi_id']
    w.close()
    if not store:
        shutil.rmtree(manifest['corrected_zarr_path'])
    messages = []
    for kind in ('warning', 'information', 'critical'):
        monkeypatch.setattr(QtWidgets.QMessageBox, kind, lambda *a: messages.append((a[1], a[2])))
    w = MainWindow()
    page = w._step0
    try:
        monkeypatch.setattr(page, '_choose_workspace', lambda rows: next(
            row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace))
        page._ome_path_edit.setText(slide)
        page._out_path_edit.setText(output)
        page._reload_from_paths()
        assert messages == []
        assert step0_handoff.roi_records_match(rois, page._roi_model.rois)
        w._go_to_step1()
        assert w._stack.currentIndex() == 1
    finally:
        w.close()


def test_unsaved_roi_edit_uses_geometry_refusal(tmp_path, monkeypatch, capsys):
    import copy
    from test_step0_workspace_geometry_ready import geometry, settle
    w, page, _, messages = _corrected_workspace(tmp_path, monkeypatch)
    try:
        rois = copy.deepcopy(page._roi_model.rois)
        rois[1]['bbox_fullres'][0] += 1
        rois[1]['bbox_fullres'][1] += 1
        for point in rois[1]['polygon_fullres']:
            point[1] += 1
        geometry(page, rois, list(page._roi_model.patches))
        settle(page)
        assert page.geometry_blocked_reason() == 'roi_changed'
        messages.clear()
        capsys.readouterr()
        w._go_to_step1()
        assert not messages
        assert 'geometry on screen (roi_changed)' in capsys.readouterr().out
        assert w._stack.currentWidget() is page
    finally:
        w.close()


def test_damaged_reopen_preserves_and_restores_step1_draft(tmp_path, monkeypatch):
    import time
    import tifffile
    from block01.qt import QtWidgets
    from block01.ui.main_window import MainWindow
    from block01.utils import run_store

    w, page, manifest, messages = _corrected_workspace(tmp_path, monkeypatch)
    slide, output = page.ome_path, page.output_dir
    workspace = page._roi_context['roi_id']
    roi = w._rm_roi_dir()
    w._go_to_step1()
    w.config._rows['CD3'].spin.setValue(0.37)
    w._save_step1_session()
    w.close()
    before = run_store.load_session(roi)['drafts']['step1']
    root = zarr.open_group(manifest['corrected_zarr_path'], mode='a')
    del root[list(root.group_keys())[1]]['CD3']

    def reopen():
        window = MainWindow()
        p = window._step0
        monkeypatch.setattr(p, '_choose_workspace', lambda rows: next(
            row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace))
        p._ome_path_edit.setText(slide)
        p._out_path_edit.setText(output)
        p._reload_from_paths()
        QtWidgets.QApplication.processEvents()
        return window, p

    w, page = reopen()
    assert w._rm_auto_step1
    w._save_step1_session()
    w.close()
    assert run_store.load_session(roi)['drafts']['step1'] == before
    w, page = reopen()
    try:
        pixels = tifffile.imread(slide)
        page.loader._read_roi_zarr = lambda i, y0, y1, x0, x1: pixels[i, y0:y1, x0:x1]
        page._btn_continue.click()
        deadline = time.monotonic() + 30
        while not w.step0_done and time.monotonic() < deadline:
            QtWidgets.QApplication.processEvents()
            time.sleep(.02)
        assert w.step0_done, messages
        w._go_to_step1()
        assert w.config._rows['CD3'].spin.value() == pytest.approx(0.37)
    finally:
        w.close()


@pytest.mark.parametrize('metadata', ['.zarray', '.zattrs'])
@pytest.mark.parametrize('include_polygons', [False, True])
def test_unreadable_array_metadata_not_reusable(product, metadata, include_polygons):
    path, _, _ = product
    with open(path + '/Tumour_2_/CD68/' + metadata, 'w') as f:
        f.write('{')
    signatures, _ = read_corrected_zarr_state(path, include_polygons=include_polygons)
    assert 'CD68' not in signatures


@pytest.mark.parametrize('metadata', ['.zattrs', '.zgroup'])
def test_no_correction_unreadable_store_preserves_draft(tmp_path, monkeypatch, metadata):
    import os
    from block01.qt import QtWidgets
    from block01.ui.main_window import MainWindow
    from block01.core import step0_handoff
    from block01.utils import run_store
    from test_v17_shared_intensity import _saved_workspace
    w, page, _, _ = _saved_workspace(tmp_path, monkeypatch)
    manifest = step0_handoff.read_manifest(w.step0_output['step0_manifest_path'])
    slide, output, workspace = page.ome_path, page.output_dir, page._roi_context['roi_id']
    roi = w._rm_roi_dir()
    w._go_to_step1()
    w.config._rows['CD3'].spin.setValue(0.37)
    w._save_step1_session()
    w.close()
    before = run_store.load_session(roi)['drafts']['step1']
    path = os.path.join(manifest['corrected_zarr_path'], metadata)
    if metadata == '.zgroup':
        os.remove(path)
    else:
        with open(path, 'w') as f:
            f.write('{')
    messages = []
    for kind in ('warning', 'information', 'critical'):
        monkeypatch.setattr(QtWidgets.QMessageBox, kind, lambda *a: messages.append((a[1], a[2])))
    w = MainWindow()
    page = w._step0
    try:
        monkeypatch.setattr(page, '_choose_workspace', lambda rows: next(
            row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace))
        page._ome_path_edit.setText(slide)
        page._out_path_edit.setText(output)
        page._reload_from_paths()
        QtWidgets.QApplication.processEvents()
        assert messages == []
        w.close()
        assert run_store.load_session(roi)['drafts']['step1'] == before
        w = MainWindow()
        page = w._step0
        monkeypatch.setattr(page, '_choose_workspace', lambda rows: next(
            row for row in rows if (row[0] if isinstance(row, tuple) else row).workspace_id == workspace))
        page._ome_path_edit.setText(slide)
        page._out_path_edit.setText(output)
        page._reload_from_paths()
        assert messages == []
        w._go_to_step1()
        assert w._stack.currentIndex() == 1
        assert w.config._rows['CD3'].spin.value() == pytest.approx(0.37)
    finally:
        w.close()


@pytest.mark.parametrize('name', ['Full WSI', 'Tumour 2'])
def test_empty_writer_geometry_with_spaces(tmp_path, name):
    from block01.core.step0_handoff import ensure_empty_corrected_zarr
    path = str(tmp_path / 'empty.zarr')
    rois = [{'name': name, 'bbox_fullres': [0, 3, 0, 4],
             'polygon_fullres': [[0, 0], [0, 4], [3, 4]]}]
    ensure_empty_corrected_zarr(path, rois, source_ome='', analysis_region_type='roi')
    assert read_corrected_zarr_state(path, include_polygons=True) == (
        {}, [(name, (0, 3, 0, 4), ((0, 0), (3, 4), (0, 4)))])


def test_no_correction_rename_roi_with_space_saves(tmp_path, monkeypatch):
    import json
    import time
    from block01.qt import QtWidgets
    from block01.core import step0_handoff
    from test_v17_shared_intensity import _saved_workspace
    w, page, _, _ = _saved_workspace(tmp_path, monkeypatch)
    messages = []
    for kind in ('warning', 'information', 'critical'):
        monkeypatch.setattr(QtWidgets.QMessageBox, kind, lambda *a: messages.append((a[1], a[2])))
    try:
        page._roi_selected_idx = 0
        for name in ('Tumour 2', 'Tumour renamed'):
            monkeypatch.setattr(QtWidgets.QInputDialog, 'getText', lambda *a, **k: (name, True))
            page._rename_selected_roi()
            messages.clear()
            w.step0_done = False
            page._btn_continue.click()
            deadline = time.monotonic() + 30
            while not w.step0_done and time.monotonic() < deadline:
                QtWidgets.QApplication.processEvents()
                time.sleep(.02)
            assert w.step0_done, messages
            assert not any('no changes' in text.lower() for _, text in messages)
            manifest = step0_handoff.read_manifest(w.step0_output['step0_manifest_path'])
            with open(manifest['roi_config_path']) as f:
                assert name in [r['name'] for r in json.load(f)]
    finally:
        w.close()
