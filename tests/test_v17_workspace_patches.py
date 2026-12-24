"""Random patch requests use the workspace ROI set."""
import json
from types import SimpleNamespace

import pytest
from block01.core.random_patches import Generation
from test_step1_preseg_run_ui import _window, app  # noqa: F401


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    w.loader.read_region_lowres = lambda *a, **k: None
    w._rois = [dict(name='A', bbox_fullres=[0, 50, 0, 50], polygon_fullres=None),
               dict(name='B', bbox_fullres=[60, 110, 0, 50], polygon_fullres=None)]
    w._active_roi = w._rois[0]
    w._random_patch_cores = lambda roi: (None, None, '')
    w._random_patch_job = SimpleNamespace(start=lambda request: True, is_running=lambda: False, wait=lambda *a: None)
    w._refresh_roi_lock = lambda: None
    w.notices = []
    w._random_patches_notice = lambda text, **kw: w.notices.append(text)
    w.added = []
    w._step0.add_patches = lambda patches: w.added.extend(patches) or patches
    yield w
    w.close()


def answer(w, gen):
    w._on_random_patches_done(dict(loader=w.loader, dataset_gen=w._dataset_gen_seen, generation=gen, error=''))


def test_random_domains_cover_all_rois(window):
    w = window
    w._roi_slide_id = 'synthetic-slide'
    w._disabled_region_ids = {w._roi_id(w._rois[1])}
    w._active_roi = None
    w._random_patch_cores = lambda roi: ([[roi['name']]], [[roi['name']]], '')
    request, why = w._random_patches_request(2, 5, 5)
    assert not why
    assert [d['name'] for d in request['domains']] == ['A', 'B']
    assert [d['cores'] for d in request['domains']] == [[['A']], [['B']]]
    assert [d['avoid'] for d in request['domains']] == [[['A']], [['B']]]


def test_random_refusal_names_the_roi(window):
    window._random_patch_cores = lambda roi: (None, None, 'bad cores' if roi['name'] == 'B' else '')
    request, why = window._random_patches_request(2, 5, 5)
    assert request is None and 'ROI “B”' in why and 'bad cores' in why


def test_random_late_answer_kept_after_focus_change(window):
    w = window
    w._on_random_patches_requested(2, 5, 5)
    w._active_roi = w._rois[1]
    answer(w, Generation(patches=[(1, 5, 1, 5), (61, 65, 1, 5)], requested=2))
    assert len(w.added) == 2


def test_random_late_answer_dropped_after_geometry_change(window):
    w = window
    w._on_random_patches_requested(2, 5, 5)
    w._rois[1]['bbox_fullres'][1] += 1
    answer(w, Generation(patches=[(1, 5, 1, 5)], requested=1))
    assert not w.added


def test_random_texts(window):
    w = window
    w._on_random_patches_requested(2, 5, 5)
    answer(w, Generation(patches=[(1, 5, 1, 5)], requested=3, empty=['B']))
    assert 'Only 1 of 3' in w.notices[-1] and 'inside the ROIs' in w.notices[-1]
    assert 'No patch could be placed in ROI “B”.' in w.notices[-1]
    answer(w, Generation(patches=[(1, 5, 1, 5)], requested=1, empty=['B']))
    assert 'No patch could be placed in ROI “B”.' in w.notices[-1]
    w._random_patch_cores = lambda roi: ([[]], [], '')
    w._on_random_patches_requested(2, 5, 5)
    answer(w, Generation(requested=2))
    assert 'inside the selected cores' in w.notices[-1]


def test_random_single_roi_request_unchanged(window):
    w = window
    w._rois = w._rois[:1]
    w._active_roi = None
    request, why = w._random_patches_request(1, 5, 5)
    assert not why and 'domains' not in request
    assert request['region'] == (0, 50, 0, 50) and request['cores'] is None


def _workspace(w):
    from block01.ui.step0.roi_context_model import Patch
    patches = [Patch((1, 5, 1, 5), 1, 'one'), Patch((61, 65, 1, 5), 2, 'two')]
    w.step0_output['patches'] = patches
    w._on_patches(patches)
    return patches


def test_list_has_all_rois_patches_in_all_steps(window):
    patches = _workspace(window)
    assert window._step1_patch_choices() == patches
    assert window._all_patches == patches
    assert len(window._preseg_patches.selected_ids()) == 2


def test_focus_and_visibility_change_nothing(window):
    patches = _workspace(window)
    window._preseg_patches.set_selected_ids([2])
    window._set_edit_roi(window._rois[1])
    assert window._all_patches == patches
    assert window._preseg_patches.selected_ids() == [2]


def test_hidden_patch_click_moves_nothing(window, monkeypatch):
    _workspace(window)
    window._disabled_region_ids = {window._roi_id(window._rois[1])}
    seen = []
    monkeypatch.setattr(window, '_select_preview_patch', lambda i: seen.append(i))
    window._select_step1_patch_choice(1)
    assert not seen


def test_selection_follows_the_id(window):
    patches = _workspace(window)
    window._preview_patch_idx = 1
    window._on_patches(patches[1:])
    assert window._all_patches[window._preview_patch_idx].id == 2


def test_bbox_local_by_owner(window):
    _workspace(window)
    payload = window._step1_session_payload()
    assert [p['bbox_local'] for p in payload['patches']] == [[1, 5, 1, 5], [1, 5, 1, 5]]


def test_session_round_trip_with_empty_ticks(window):
    _workspace(window)
    for ticks in ([], [2]):
        window._preseg_patches.set_selected_ids(ticks)
        saved = json.loads(json.dumps(window._rm_preseg_state()))
        window._preseg_patches.set_selected_ids([1, 2])
        window._rm_restore_preseg(saved)
        assert window._preseg_patches.selected_ids() == ticks


def _load_plan(w, monkeypatch, records, ticks, mode='replace'):
    from block01.ui import main_window as mw
    from block01.qt import QtWidgets
    plan = {'patches': records, 'selected_ids': ticks, 'methods': []}
    monkeypatch.setattr(mw.plan_store, 'list_plans', lambda *_: [{'file': 'plan.json'}])
    monkeypatch.setattr(mw.plan_store, 'load_plan', lambda *_: plan)
    monkeypatch.setattr(w, '_choose_preseg_plan', lambda *_: {'file': 'plan.json'})
    monkeypatch.setattr(w, '_choose_patch_restore_mode', lambda *_: mode)
    monkeypatch.setattr(QtWidgets.QMessageBox, 'question', lambda *_: QtWidgets.QMessageBox.Yes)
    notices = []
    monkeypatch.setattr(QtWidgets.QMessageBox, 'warning', lambda *args: notices.append(args[2]))
    monkeypatch.setattr(QtWidgets.QMessageBox, 'information', lambda *args: notices.append(args[2]))
    return notices


def test_plan_replace_all_rois_in_one_publication(window, monkeypatch):
    _workspace(window)
    ov = window._step0.overview
    ov._patches = [{'coords': (1, 5, 1, 5), 'id': 1}, {'coords': (61, 65, 1, 5), 'id': 2}]
    seen = []
    ov.patches_changed.connect(lambda patches: seen.append(list(patches)))
    _load_plan(window, monkeypatch, [{'id': 3, 'bbox': [62, 66, 2, 6]}], [3])
    assert window._on_load_preseg_plan()
    assert [p['id'] for p in ov._patches] == [3]
    assert len(seen) == 1


def test_plan_keep_both(window, monkeypatch):
    _workspace(window)
    ov = window._step0.overview
    ov._patches = [{'coords': (1, 5, 1, 5), 'id': 1}]
    _load_plan(window, monkeypatch, [{'id': 2, 'bbox': [61, 65, 1, 5]}], [2], 'both')
    assert window._on_load_preseg_plan()
    assert [p['id'] for p in ov._patches] == [1, 2]


def test_invalid_plan_changes_nothing(window, monkeypatch):
    patches = _workspace(window)
    notes = _load_plan(window, monkeypatch, [{'id': 3, 'bbox': [51, 55, 1, 5]}], [])
    assert not window._on_load_preseg_plan()
    assert window._all_patches == patches
    assert notes == ['Every plan patch must belong to one ROI; no patches were changed.']


def test_plan_without_ticks(window, monkeypatch):
    _workspace(window)
    _load_plan(window, monkeypatch, [{'id': 3, 'bbox': [62, 66, 2, 6]}], [])
    assert window._on_load_preseg_plan()
    assert not window._preseg_patches.selected_ids()


def test_preview_loader_uses_the_patch_owner(window, monkeypatch):
    from block01.ui import main_window as mw
    _workspace(window)
    window._active_roi = window._rois[0]
    calls = []
    class Loader:
        def __init__(self, idx, loader, needed, y0, y1, x0, x1, **kw):
            calls.append((y0, y1, x0, x1))
        def start(self): pass
        def isRunning(self): return False
    monkeypatch.setattr(mw, 'PreviewLoaderThread', Loader)
    monkeypatch.setattr(window, '_connect_patch_loader', lambda *_: None)
    window._start_loader_for(1, ['DAPI'])
    assert calls == [(61, 65, 1, 5)]


def test_new_patch_is_selected_and_a_deleted_one_is_not_replaced_by_position(window):
    from block01.ui.step0.roi_context_model import Patch
    patches = _workspace(window)
    window._preview_patch_idx = 0
    window._on_patches(patches + [Patch((10, 14, 10, 14), 3, 'three')])
    assert window._all_patches[window._preview_patch_idx].id == 3


def test_plan_ticks_wait_for_the_published_patches(window, monkeypatch):
    """Step0 publishes later; patches new to Step1 come in ticked."""
    from block01.ui.step0.roi_context_model import Patch
    patches = _workspace(window)
    monkeypatch.setattr(window._step0.overview, 'restore_patch_records', lambda records: ([5, 6], {}))
    _load_plan(window, monkeypatch, [{'id': 5, 'bbox': [62, 66, 2, 6]}, {'id': 6, 'bbox': [20, 24, 2, 6]}], [6])
    assert window._on_load_preseg_plan()
    window._on_patches(patches)                       # not there yet: still waiting
    window._on_patches([Patch((62, 66, 2, 6), 5, ''), Patch((20, 24, 2, 6), 6, '')])
    assert window._preseg_patches.selected_ids() == [6]
    window._on_patches([Patch((62, 66, 2, 6), 5, ''), Patch((20, 24, 2, 6), 6, '')])
    assert window._preseg_patches.selected_ids() == [6]


def test_random_says_only_what_is_missing(window):
    window._on_random_patches_requested(2, 5, 5)
    answer(window, Generation(patches=[(1, 5, 1, 5), (6, 10, 1, 5)], requested=2, empty=['B']))
    assert window.notices == ['No patch could be placed in ROI “B”.']


def test_step3_and_regions_leave_hidden_patches_alone(window, monkeypatch):
    _workspace(window)
    window._preview_patch_idx = 0
    window._disabled_region_ids = {window._roi_id(window._rois[1])}
    chosen = []
    monkeypatch.setattr(window, '_choose_roi', chosen.append)
    window._select_step3_patch(1)
    window._select_regions_patch(1)
    assert window._preview_patch_idx == 0 and not chosen
    window._disabled_region_ids = set()
    window._select_step3_patch(1)
    assert window._preview_patch_idx == 1 and chosen == [1]


def test_plan_asks_before_replacing_a_patch_that_is_not_used(window, monkeypatch):
    """Step0 holds a patch reaching out of its ROI's box: not listed here, but
    Replace would delete it."""
    window._on_patches([])
    window._step0.overview._patches = [{'coords': (40, 58, 1, 5), 'id': 1}]
    asked = []
    _load_plan(window, monkeypatch, [{'id': 5, 'bbox': [1, 5, 1, 5]}], [])
    monkeypatch.setattr(window, '_choose_patch_restore_mode', lambda n: asked.append(n))   # Cancel
    monkeypatch.setattr(window._step0.overview, 'restore_patch_records',
                        lambda records: (_ for _ in ()).throw(AssertionError('replaced without asking')))
    window._on_load_preseg_plan()
    assert asked == [1] and len(window._step0.overview._patches) == 1


def test_plan_that_changes_nothing_leaves_later_ticks_alone(window, monkeypatch):
    patches = _workspace(window)
    monkeypatch.setattr(window._step0.overview, 'restore_patch_records', lambda records: ([1, 2], {}))
    _load_plan(window, monkeypatch, [{'id': 1, 'bbox': [1, 5, 1, 5]}, {'id': 2, 'bbox': [61, 65, 1, 5]}], [1])
    window._on_load_preseg_plan()
    window._preseg_patches.set_selected_ids([2])             # the user's own ticks
    window._on_patches(patches)                              # a rename publishes
    assert window._preseg_patches.selected_ids() == [2]


def test_plan_ticks_do_not_wait_for_a_patch_that_is_not_used(window, monkeypatch):
    """One restored patch reaches out of its ROI's box and never gets here."""
    from block01.ui.step0.roi_context_model import Patch
    window._on_patches([])
    monkeypatch.setattr(window._step0.overview, 'restore_patch_records', lambda records: ([1, 2, 3], {}))
    boxes = [(1, 5, 1, 5), (10, 14, 1, 5), (44, 50, 1, 5)]
    _load_plan(window, monkeypatch, [{'id': i, 'bbox': list(b)} for i, b in enumerate(boxes, 1)], [1])
    assert window._on_load_preseg_plan()
    window._on_patches([Patch(boxes[0], 1, ''), Patch(boxes[1], 2, '')])
    assert window._preseg_patches.selected_ids() == [1]
