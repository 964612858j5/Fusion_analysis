import copy
import importlib.util
import os
import sys
from types import SimpleNamespace

from block01.core.regions import document as D
from block01.ui.main_window import MainWindow

_spec = importlib.util.spec_from_file_location('_v17_helpers', os.path.join(os.path.dirname(__file__), 'test_tma_f3_page.py'))
f3 = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = f3
_spec.loader.exec_module(f3)
app = f3.app
env = f3.env


def roi(a, b):
    return {'bbox_fullres': [0, 400, a, b], 'polygon_fullres': None}


def record(sid):
    return {'slide_id': sid, 'version': 1, 'core_diameter_px': 40, 'candidates': [
        {'candidate_id': i, 'cy': 200, 'cx': x, 'radius': 15, 'area': 2000}
        for i, x in enumerate([100, 300, 500, 700], 1)]}


def test_append_all_and_order():
    parents = [roi(0, 200), roi(200, 400), roi(400, 600)]
    rec = record('slide')
    docs = []
    for pp in (parents, parents[::-1]):
        d = D.new_document('slide', (800, 800))
        assert D.append_candidates(d, rec, pp)['cores'] == 3
        assert [p['candidate_id'] for p in d['pieces'].values()] == [1, 2, 3]
        docs.append([p['polygon'] for p in d['pieces'].values()])
    assert docs[0] == docs[1]
    a, b = D.new_document('slide', (800, 800)), D.new_document('slide', (800, 800))
    assert D.append_candidates(a, rec, parents[0]) == D.append_candidates(b, rec, parents[:1])
    for doc in (a, b):
        ids = {uid: str(i) for i, uid in enumerate(doc['cores'])}
        doc['cores'] = {ids[uid]: core for uid, core in doc['cores'].items()}
        for piece in doc['pieces'].values():
            piece['owner'] = ids.get(piece['owner'])
        for op in doc['operations']:
            op.pop('at')
    assert a == b


def test_page_find_undo_redo_and_repeat(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMessageBox
    page = f3._page(app, env, monkeypatch, find=False)
    parents = [roi(0, 150), roi(200, 400), roi(400, 600)]
    page.set_context(dict(page.ctx, full_wsi=False, parent=parents[0], parents=parents))
    said = []
    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda _p, _t, text, *a, **k: said.append(text)))
    before = copy.deepcopy(page.holder.d)
    rec = record(page.ctx['slide_id'])
    page.cores._detect_done(page.cores._gen, rec)
    assert len(page.holder.d['cores']) == 3 and not said
    after = copy.deepcopy(page.holder.d)
    page.cores._detect_done(page.cores._gen, rec)
    assert said == ['No new cores found.'] and page.holder.d == after
    page.undo()
    assert page.holder.d == before
    page.redo()
    assert page.holder.d == after
    page.shutdown()


def test_context_all_rois():
    rois = [dict(roi(0, 100), hidden=True), roi(100, 200), {'type': 'full_wsi'}, {}]
    stub = SimpleNamespace(step0_output={}, loader=SimpleNamespace(filepath='', ch_map={}),
                           _active_roi=rois[1], _rois=rois)
    stub._step1_core_parent = lambda: MainWindow._step1_core_parent(stub)
    ctx = MainWindow._regions_context(stub)
    assert ctx['parent'] == ctx['parents'][1]
    assert [p['bbox_fullres'] for p in ctx['parents']] == [[0, 400, 0, 100], [0, 400, 100, 200]]


def test_actual_pixels_crossing_and_one_raster(monkeypatch):
    import weakref
    from block01.core.regions import raster
    original = raster.AnalysisRaster
    live = []

    def tracked(*args, **kwargs):
        assert not any(ref() is not None for ref in live)
        obj = original(*args, **kwargs)
        live.append(weakref.ref(obj))
        return obj

    monkeypatch.setattr(raster, 'AnalysisRaster', tracked)
    concave = {'bbox_fullres': [0, 100, 0, 100],
               'polygon_fullres': [[0, 0], [0, 100], [30, 100], [30, 30], [100, 30], [100, 0]]}
    parents = [concave, {'bbox_fullres': [100, 200, 0, 100], 'polygon_fullres': None},
               {'bbox_fullres': [200, 300, 0, 100], 'polygon_fullres': None}]
    rec = {'slide_id': 'slide', 'version': 1, 'core_diameter_px': 20, 'candidates': [
        {'candidate_id': i, 'cy': y, 'cx': x, 'radius': 8, 'area': 500}
        for i, (y, x) in enumerate([(15, 50), (150, 50), (250, 50), (75, 75), (200, 50), (350, 50)], 1)]}
    d = D.new_document('slide', (400, 400))
    D.append_candidates(d, rec, parents)
    assert [p['candidate_id'] for p in d['pieces'].values()] == [1, 2, 3, 5]
    assert all(ref() is None for ref in live)


def test_other_roi_find_delete_and_save(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMessageBox
    from block01.core.regions import analysis as A, lock as K
    page = f3._page(app, env, monkeypatch, find=False)
    parents = [roi(600, 700), roi(200, 400), roi(400, 600)]
    page.set_context(dict(page.ctx, full_wsi=False, parent=parents[0], parents=parents))
    said = []
    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda _p, _t, text, *a, **k: said.append(text)))
    rec = record(page.ctx['slide_id'])
    rec['candidates'] = rec['candidates'][1:2]
    page.cores._detect_done(page.cores._gen, rec)
    assert len(page.holder.d['cores']) == 1 and not said
    uid = next(iter(page.holder.d['cores']))
    assert D.core_runs(page.holder.d, uid)
    page.btn_save.click()
    saved = K.load_saved(page.ctx['workspace_dir'], page.ctx['slide_id'])['document']
    for parent, expected in zip(parents, ['roi', 'cores', 'roi']):
        assert A.analysis_mode(saved, None, parent=parent) == expected
    page.edit(D.delete_pieces, list(page.holder.d['pieces']))
    page.cores._detect_done(page.cores._gen, rec)
    assert len(page.holder.d['cores']) == 1
    page.shutdown()


def test_map_find_preserves_annotations_and_history(app, env, monkeypatch):
    from block01.core.regions import geometry as G
    from block01.qt.QtWidgets import QMessageBox
    page = f3._page(app, env, monkeypatch, find=False)
    page.edit(D.add_drawn_core, G.circle_polygon(100, 100, 15, page.shape()))
    page.edit(D.add_exclusion, G.circle_polygon(50, 50, 10, page.shape()), ['blur'])
    page.cores.btn_map.click()
    uid = next(iter(page.holder.d['cores']))
    page.frame.left_tabs.setCurrentWidget(page.cores)
    page.select(page.holder.d['cores'][uid]['pieces'][0])
    page.cores.bind_single('X1-Y01')
    key = page.holder.d['cores'][uid]['position_key']
    assert key
    page.cores.run_toggled(key, True)
    parents = [roi(0, 200), roi(200, 400), roi(400, 600)]
    page.set_context(dict(page.ctx, full_wsi=False, parent=parents[0], parents=parents))
    before = copy.deepcopy(page.holder.d)
    said = []
    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda _p, _t, text, *a, **k: said.append(text)))
    rec = record(page.ctx['slide_id'])
    rec['candidates'] = rec['candidates'][1:3]
    page.cores._detect_done(page.cores._gen, rec)
    after = copy.deepcopy(page.holder.d)
    assert len(after['cores']) == 3 and after['cores'][uid] == before['cores'][uid]
    assert after['positions'] == before['positions'] and after['positions'][key]['run']
    assert after['exclusions'] == before['exclusions']
    assert after['map_sha256'] == before['map_sha256']
    page.cores._detect_done(page.cores._gen, rec)
    assert said == ['No new cores found.'] and page.holder.d == after
    page.undo()
    assert page.holder.d == before
    page.redo()
    assert page.holder.d == after
    page.shutdown()


def test_outside_every_roi_says_no_cores(app, env, monkeypatch):
    from block01.qt.QtWidgets import QMessageBox
    page = f3._page(app, env, monkeypatch, find=False)
    parents = [roi(0, 40), roi(40, 80)]
    page.set_context(dict(page.ctx, full_wsi=False, parent=parents[0], parents=parents))
    said = []
    monkeypatch.setattr(QMessageBox, 'information', staticmethod(lambda _p, _t, text, *a, **k: said.append(text)))
    before = copy.deepcopy(page.holder.d)
    page.cores._detect_done(page.cores._gen, record(page.ctx['slide_id']))
    assert said == ['No cores found.'] and page.holder.d == before
    page.shutdown()


def test_first_find_attaches_map_once(app, env, monkeypatch):
    page = f3._page(app, env, monkeypatch, find=False)
    page.cores.btn_map.click()
    page.undo()
    parents = [roi(0, 200), roi(200, 400)]
    page.set_context(dict(page.ctx, full_wsi=False, parent=parents[0], parents=parents))
    rec = record(page.ctx['slide_id'])
    page.cores._detect_done(page.cores._gen, rec)
    d = page.holder.d
    assert d['map_sha256'] and len(d['cores']) == 2
    assert d['positions'] and not any(p['run'] for p in d['positions'].values())
    assert sum(o['kind'] == 'attach_map' for o in d['operations']) == 1
    page.shutdown()


def test_find_button_and_full_slide(app, env, monkeypatch):
    from block01.ui.tma import workers
    class Signal:
        def connect(self, fn):
            self.fn = fn
    class Worker:
        def __init__(self, gen, _dir, _slide, sid, _kw):
            self.gen, self.rec = gen, record(sid)
            self.done, self.failed = Signal(), Signal()
        def start(self):
            self.done.fn(self.gen, self.rec)
    monkeypatch.setattr(workers, 'DetectWorker', Worker)
    monkeypatch.setattr(workers, 'keep', lambda w: w)
    page = f3._page(app, env, monkeypatch, find=False)
    parents = [roi(0, 200), roi(200, 400), roi(400, 600)]
    page.set_context(dict(page.ctx, full_wsi=False, parent=parents[0], parents=parents))
    page.cores.btn_find.click()
    assert len(page.holder.d['cores']) == 3
    page.shutdown()
    page = f3._page(app, env, monkeypatch, find=False)
    assert page.ctx['full_wsi']
    page.cores.btn_find.click()
    assert len(page.holder.d['cores']) == 4
    page.shutdown()
