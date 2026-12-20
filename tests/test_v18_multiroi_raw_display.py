import numpy as np
import pytest

from block01.viewer.step1_compose import compose, composition_key
from block01.viewer.step1_source import Step1SourceTable, read_tile


WINDOW = (0, 100, 1)
OTHER = (0, 200, 1)


def inputs(shape=(6, 8)):
    values = np.full(shape, 60, np.float32)
    tiles = {ch: (values, np.ones(shape, bool)) for ch in ('C', 'N')}
    options = dict(weights={'C': 1, 'N': 1}, colors={'C': (1, 0, 0), 'N': (0, 0, 1)},
                   groups={'g': {'C': 1}}, group_weights={'g': 1}, nucleus=('N', 1))
    return tiles, options


def region(rid, polygon, bbox, visible=True, window=WINDOW):
    return (rid, polygon, bbox, visible, (('C', window), ('N', window)))


def spatial(regions, **kwargs):
    return dict(regions=regions, tile_xy=(0, 0), tile_size=8, level_scale=(1, 1), **kwargs)


@pytest.fixture
def fx_mounts(app, tmp_path, monkeypatch, request):
    import tifffile
    from block01.qt import QtCore, QtGui, QtTest
    from block01.ui.step1_core_binding import Step1CoreBinding
    from test_step1_preseg_run_ui import _window
    from test_tma_f3_page import env as regions_env

    backend = getattr(request, 'param', 'cpu')
    if backend == 'rust':
        core = pytest.importorskip('fusion_viewer_core')
        if getattr(core, 'CORE_API', None) != 2:
            pytest.skip('requires fusion_viewer_core API 2')
        context = QtGui.QOpenGLContext()
        if not context.create():
            pytest.skip('Qt could not create an OpenGL context')
        surface = QtGui.QOffscreenSurface()
        surface.setFormat(context.format())
        surface.create()
        if not surface.isValid() or not context.makeCurrent(surface):
            pytest.skip('Qt could not make an OpenGL context current')
        context.doneCurrent()
        monkeypatch.setenv('BLOCK01_STEP1_BACKEND', 'rust')
    else:
        monkeypatch.setenv('BLOCK01_STEP1_BACKEND', 'python')
        from block01.ui.step1_viewer_mount import Step1WholeSlideMount
        original_init = Step1WholeSlideMount.__init__
        def cpu_init(self, *args, **kwargs):
            kwargs['gpu'] = False
            original_init(self, *args, **kwargs)
        monkeypatch.setattr(Step1WholeSlideMount, '__init__', cpu_init)
    fixture = regions_env.__wrapped__(tmp_path, monkeypatch)
    ctx, _ = next(fixture)
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), np.uint16), ome=True,
                         metadata={'axes': 'CYX', 'Channel': {'Name': ['DAPI', 'CD3']}})
        rois = [dict(name='R1', bbox_fullres=[0, 60, 0, 60],
                     polygon_fullres=[[0, 0], [60, 0], [60, 60], [0, 60]]),
                dict(name='R2', bbox_fullres=[64, 124, 64, 124],
                     polygon_fullres=[[64, 64], [124, 64], [124, 124], [64, 124]])]
        page._roi_model.adopt(rois=rois, patches=[], full_wsi_mode=False)
        w._rois = rois
        w._sync_step0_roi_blocks()
        parents = [dict(bbox_fullres=r['bbox_fullres'], polygon_fullres=r['polygon_fullres']) for r in rois]
        w._regions.set_context(dict(ctx, full_wsi=False, parent=parents[0], parents=parents))
        w.show()
        w._current_step = 0
        w._stack.setCurrentWidget(page)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], QtCore.Qt.LeftButton)
        w._current_step = 1
        assert w._step1_follow_step(1)
        step1 = w._step1_mount
        step1.pause_requests()
        w._current_step = w.REGIONS_STEP
        w._stack.setCurrentWidget(w._regions)
        assert w._regions_view.follow(w.REGIONS_STEP, w.REGIONS_STEP)
        regions = w._regions_view.mount
        if backend == 'rust':
            assert isinstance(step1.gpu_binding, Step1CoreBinding)
            assert isinstance(regions.gpu_binding, Step1CoreBinding)
        else:
            assert step1.host.stack.provider.source_table.whole_slide_raw
            assert regions.host.stack.provider.source_table.whole_slide_raw
        app.processEvents()
        yield w, step1, regions, backend
    finally:
        w.close()
        fixture.close()


@pytest.mark.parametrize('fx_mounts', ['cpu', 'rust'], indirect=True)
def test_fx_raw_focus_keeps_mounts(fx_mounts):
    from block01.qt import QtCore, QtTest
    w, step1, regions, backend = fx_mounts
    step_stack, regions_stack = step1.host.stack, regions.host.stack
    overlay = w._regions_view.overlay
    step_core = step1.gpu_binding.core if backend == 'rust' else None
    regions_core = regions.gpu_binding.core if backend == 'rust' else None
    QtTest.QTest.mouseClick(w._regions._roi_strip.buttons[1], QtCore.Qt.LeftButton)
    assert step1.host.stack is step_stack and regions.host.stack is regions_stack
    assert not step1.source_pending_while_paused and not regions.source_pending_while_paused
    assert w._regions_view.overlay is overlay
    if backend == 'rust':
        assert step1.gpu_binding.core is step_core and regions.gpu_binding.core is regions_core
        snap = regions._gpu_viewport_snapshot()
        assert snap.roi_world_rect == (64., 124., 64., 124.)
        assert snap.roi_polygon_world == ((64., 64.), (124., 64.), (124., 124.), (64., 124.))
    strip = w._regions._roi_strip
    for _ in range(2):
        QtTest.QTest.mouseClick(strip.buttons[0], QtCore.Qt.RightButton)
        strip._context_menu.actions()[0].trigger()
    QtTest.QTest.mouseClick(w._regions._btn_outside_roi, QtCore.Qt.LeftButton)
    w._display.state.set_mapping('CD3', 0, 200, 1)
    assert step1.host.stack is step_stack and regions.host.stack is regions_stack
    assert not step1.source_pending_while_paused and not regions.source_pending_while_paused
    if backend == 'rust':
        assert step1.gpu_binding.core is step_core and regions.gpu_binding.core is regions_core


@pytest.mark.parametrize('fx_mounts', ['cpu', 'rust'], indirect=True)
def test_fx_corrected_and_handoff_rebind(fx_mounts):
    from block01.qt import QtCore, QtTest
    w, step1, regions, backend = fx_mounts
    w._corrected_decisions['CD3'] = 'tophat'
    old = regions.host.stack
    old_core = regions.gpu_binding.core if backend == 'rust' else None
    assert regions.sync_source('corrected')
    assert regions.host.stack is not old
    if backend == 'rust':
        assert regions.gpu_binding.core is not old_core
    old = regions.host.stack
    old_core = regions.gpu_binding.core if backend == 'rust' else None
    QtTest.QTest.mouseClick(w._regions._roi_strip.buttons[1], QtCore.Qt.LeftButton)
    assert regions.host.stack is not old
    if backend == 'rust':
        assert regions.gpu_binding.core is not old_core
    assert step1.source_pending_while_paused
    old = regions.host.stack
    old_core = regions.gpu_binding.core if backend == 'rust' else None
    w.step0_output['channel_remap_config_hash'] = 'fx-republished'
    assert regions.sync_source('handoff')
    assert regions.host.stack is not old
    if backend == 'rust':
        assert regions.gpu_binding.core is not old_core


@pytest.mark.parametrize('fx_mounts', ['cpu', 'rust'], indirect=True)
def test_fx_step3_focus_rebuilds_mask_scope(fx_mounts, tmp_path, monkeypatch):
    import os
    import zarr
    from block01.core.step3_masks import MaskSource
    from block01.core.label_pyramid import pyramid_path_for
    from block01.qt import QtCore, QtTest
    from block01.ui.step3_label_binding import DEFAULT_STYLES

    w, _, _, backend = fx_mounts
    path = str(tmp_path / 'mask.zarr')
    zarr.open(path, mode='w', shape=(128, 128), chunks=(64, 64), dtype='<u4')[:] = 1
    source = MaskSource(kind='cell', mask_path=os.path.realpath(path), bbox=(0, 128, 0, 128),
                        pyramid_path=pyramid_path_for(os.path.realpath(path)), pyramid_kind='cell',
                        pyramid=None, pyramid_reason='no label pyramid')
    slots = [('cell', source, DEFAULT_STYLES['cell'])]
    monkeypatch.setattr(w, '_step3_refresh_masks', lambda *args: w._step3_mount.set_mask_slots(slots))
    assert w._step3_follow_step(3)
    mount = w._step3_mount
    old_stack = mount.host.stack
    old_core = mount.gpu_binding.core if backend == 'rust' else None
    assert mount._mask_slots
    mount.pause_requests()
    w._current_step = 0
    w._stack.setCurrentWidget(w._step0)
    QtTest.QTest.mouseClick(w._step0._roi_strip.buttons[1], QtCore.Qt.LeftButton)
    assert w._step3_follow_step(3)
    assert mount.host.stack is not old_stack
    assert mount._mask_slots
    rect = mount._gpu_roi_world_rect(mount.host.stack)
    assert rect == (64., 124., 64., 124.)
    assert mount._gpu_roi_polygon(rect) == ((64., 64.), (124., 64.), (124., 124.), (64., 124.))
    if backend == 'rust':
        assert mount.gpu_binding.core is not old_core
        snapshot = mount._gpu_viewport_snapshot()
        assert snapshot.roi_world_rect == rect
        assert snapshot.roi_polygon_world == mount._gpu_roi_polygon(rect)


def test_fx_focus_click_updates_loose_rows_and_numbering(fx_mounts, tmp_path, monkeypatch):
    from block01.core.regions import document as D
    from block01.qt import QtCore, QtTest, QtWidgets
    from test_tma_f3_page import _set_target

    w, _, _, _ = fx_mounts
    page = w._regions
    page.frame.left_tabs.setCurrentWidget(page.cores)
    monkeypatch.setattr(QtWidgets.QFileDialog, 'getOpenFileName',
                        staticmethod(lambda *args, **kwargs: (str(tmp_path / 'map.xlsx'), '')))
    page.cores.btn_map.click()
    _set_target(page, 'X1-Y01', 'X1-Y01')
    pieces = [page.edit(D.add_piece, [[x, x], [x + 10, x], [x + 10, x + 10], [x, x + 10]])
              for x in (10, 80)]
    masks = [page.edit(D.add_exclusion, [[x, x], [x + 8, x], [x + 8, x + 8], [x, x + 8]], [])
             for x in (35, 100)]
    table = page.cores.table
    def select_piece(pid):
        row = next(i for i, r in enumerate(table._rows) if r['id'] == pid)
        item = table.table.item(row, 1)
        QtTest.QTest.mouseClick(table.table.viewport(), QtCore.Qt.LeftButton,
                               pos=table.table.visualItemRect(item).center())
    select_piece(pieces[0])
    assert pieces[0] in w._regions_view.overlay.order_labels
    QtTest.QTest.mouseClick(page._roi_strip.buttons[1], QtCore.Qt.LeftButton)
    assert {r['id'] for r in table._rows if r['kind'] in ('piece', 'mask')} == {pieces[1], masks[1]}
    assert pieces[0] not in w._regions_view.overlay.order_labels
    select_piece(pieces[1])
    assert page.cores.base_sequence() == [pieces[1]]
    assert pieces[1] in w._regions_view.overlay.order_labels


@pytest.mark.parametrize('mode', ['overlay', 'fusion'])
def test_region_windows_match_existing_composition(mode):
    tiles, opts = inputs()
    regions = (region('a', None, (0, 6, 0, 4)), region('b', None, (0, 6, 4, 8), window=OTHER))
    image, valid, missing = compose(mode, tiles, **opts, **spatial(regions))
    for sl, win in [(np.s_[:, :4], WINDOW), (np.s_[:, 4:], OTHER)]:
        reference, _, _ = compose(mode, tiles, **opts, mappings={'C': win, 'N': win})
        assert np.array_equal(image[sl], reference[sl])
    assert valid.all() and missing == []
    # Active and Shown have the same supplied representation and brightness.
    assert np.array_equal(image, compose(mode, tiles, **opts, **spatial(regions))[0])


def test_shared_diagonal_concave_narrow_and_bbox():
    tiles, opts = inputs((6, 8))
    # Two triangles share a diagonal, including sample centres on that edge.
    a = region('a', ((0, 0), (6, 0), (0, 6)), (0, 6, 0, 6))
    b = region('b', ((6, 0), (6, 6), (0, 6)), (0, 6, 0, 6), window=OTHER)
    masks = [compose('overlay', tiles, **opts, **spatial((r,)))[1] for r in (a, b)]
    assert not (masks[0] & masks[1]).any()
    assert (masks[0] | masks[1])[:, :6].all()
    assert not (masks[0] | masks[1])[:, 6:].any()
    concave = region('c', ((0, 0), (4, 0), (4, 2), (1, 2), (1, 6), (0, 6)), (0, 6, 0, 4))
    mask = compose('overlay', tiles, **opts, **spatial((concave,)))[1]
    expected = np.zeros((6, 8), bool)
    expected[:2, :4] = True
    expected[2:, :1] = True
    assert np.array_equal(mask, expected)


def test_scaled_partial_tile_and_outside_hidden():
    tiles, opts = inputs((3, 4))
    # Centres x=9,11,13,15 and y=10.5,13.5,16.5.
    visible = region('v', None, (10, 15, 8, 12))
    hidden = region('h', None, (10, 18, 12, 14), False)
    spec = dict(regions=(visible, hidden), tile_xy=(1, 1), tile_size=4, level_scale=(3, 2))
    # Use unequal non-integer scales as well.
    spec['level_scale'] = (2.5, 1.5)
    visible = region('v', None, (10, 15, 6, 9))
    hidden = region('h', None, (10, 20, 9, 10.5), False)
    spec['regions'] = (visible, hidden)
    off, offvalid, _ = compose('overlay', tiles, **opts, **spec)
    on, onvalid, _ = compose('overlay', tiles, **opts, **spec, outside_roi=True,
                             outside_mappings={'C': OTHER, 'N': OTHER})
    bg = compose('overlay', tiles, **opts, mappings={'C': OTHER, 'N': OTHER})[0]
    # centres x=6.75,8.25,9.75,11.25; y=11.25,13.75,16.25
    assert offvalid.tolist() == [[True, True, False, False], [True, True, False, False], [False]*4]
    assert np.array_equal(on[:, 2, :], np.zeros((3, 4), np.uint8))
    exterior = np.ones((3, 4), bool)
    exterior[:2, :2] = False
    exterior[:, 2] = False
    assert np.array_equal(on[exterior], bg[exterior])
    assert not off[~offvalid].any() and not onvalid[:, 2].any()
    all_hidden = (region('h', None, (0, 100, 0, 100), False),)
    image, validity, _ = compose('overlay', tiles, **opts, **dict(spec, regions=all_hidden), outside_roi=True, outside_mappings={'C': WINDOW})
    assert image is not None and not image.any() and not validity.any()


def test_mixed_focus_crop_only_raw_validity():
    tiles, opts = inputs((4, 4))
    # Level tile origin (4, 4); bbox rounded outward by stride 3 to [5,7) x [4,6).
    opts.update(weights={'C': 1, 'N': 1}, colors={'C': (1, 0, 0), 'N': (0, 0, 1)})
    image, valid, _ = compose('overlay', tiles, **opts, mappings={'C': WINDOW, 'N': WINDOW},
                              focus_bbox=(16, 20, 13, 17), focus_stride=3,
                              raw_channels=('C',), tile_xy=(1, 1), tile_size=4)
    expected = np.zeros((4, 4), bool)
    expected[1:3, :2] = True
    assert np.array_equal(image[..., 0] > 0, expected)
    assert (image[..., 2] > 0).all() and valid.all()
    assert tiles['C'][1].all()


def test_read_tile_whole_slide_raw_and_legacy_clip():
    table = Step1SourceTable({'C': 'original'}, None, 'roi', roi_bbox=(2, 5, 1, 4))
    calls = []
    def read(channel, rect):
        calls.append(rect)
        y0, y1, x0, x1 = rect
        return np.ones((y1-y0, x1-x0))
    _, valid = read_tile(table, 'C', (0, 6, 0, 6), read_raw=read)
    assert calls[-1] == (2, 5, 1, 4) and valid.sum() == 9
    table.whole_slide_raw = True
    _, valid = read_tile(table, 'C', (0, 6, 0, 6), read_raw=read)
    assert calls[-1] == (0, 6, 0, 6) and valid.all()


def test_keys_preserve_legacy_and_include_spatial_inputs():
    base = composition_key('overlay', [('C', 0)], weights={'C': 1})
    assert base == ('overlay', (('C', 0),), (('C', 1.0),), (), (), (), (), ('', 0.0))
    assert composition_key('overlay', [('C', 0)], weights={'C': 1}, regions=None) == base
    r = region('a', None, (0, 4, 0, 4))
    kw = spatial((r,), outside_roi=True, outside_mappings={'C': WINDOW})
    key = composition_key('overlay', [('C', 0)], **kw)
    for update in (dict(regions=(region('a', None, (0, 4, 0, 4), window=OTHER),)),
                   dict(regions=(region('a', None, (0, 4, 0, 4), False),)),
                   dict(outside_roi=False), dict(outside_mappings={'C': OTHER}),
                   dict(level_scale=(1, 1.5))):
        assert composition_key('overlay', [('C', 0)], **dict(kw, **update)) != key
    focus = dict(focus_bbox=(1, 5, 2, 6), focus_stride=2, raw_channels=('C',), tile_xy=(0, 0), tile_size=4)
    assert composition_key('overlay', [], **focus) != composition_key('overlay', [], **dict(focus, focus_stride=3))


def test_mount_cpu_regions_published_pixels_and_focus_fallback(tmp_path):
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    import zarr
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount, BACKEND_CPU_FALLBACK
    from block01.ui.step1_viewer_host import Step1ViewerHost
    from block01.ui.step0 import window_tables
    from block01.qt import QtWidgets

    module_spec = importlib.util.spec_from_file_location('b4_mount_fixture', Path(__file__).with_name('test_step1_viewer_mount.py'))
    fixture = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(fixture)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    state, domain = fixture._state(app), fixture._domain()
    product = str(tmp_path / 'corrected.zarr')
    root = zarr.open_group(product, mode='w')
    root.attrs['mode'] = 'roi_only'
    group = root.create_group('ROI_1')
    group.attrs.update({'roi_name': 'ROI_1', 'bbox_fullres': list(fixture.ROI)})
    array = group.create_dataset('CD8', data=np.full((1024, 1024), 500, np.float32))
    array.attrs.update({'roi_bbox_fullres': list(fixture.ROI), 'correction_method': 'tophat',
                        'correction_param_value': 1, 'bg_compute_path': 'cpu'})
    window = fixture._Window(state, domain, corrected_path=product)
    window._roi_id = lambda roi: roi['id']
    rois = [dict(id='a', bbox_fullres=(512, 1024, 512, 640)),
            dict(id='b', bbox_fullres=(512, 1024, 640, 768)),
            dict(id='h', bbox_fullres=(512, 1024, 768, 896))]
    records = {rid: {'params': {ch: window_tables.window_params(0, hi, 1)
                               for ch in fixture.CHANNELS}, 'user_adjusted': set()}
               for rid, hi in [('a', 1000), ('b', 2000), ('h', 3000)]}
    page = SimpleNamespace(_roi_window_records=records, _saved_roi_windows={},
                           intensity_roi_key=lambda: None,
                           _resident_overview_record=lambda ch: SimpleNamespace(display_lo=0, display_hi=4000),
                           _seed_display_mapping=lambda *a, **k: (0, 1, False))
    outside = [False]
    hidden_ids = {'h'}
    host = Step1ViewerHost(stack_factory=fixture._stack_factory([]))
    mount = Step1WholeSlideMount(window, host=host, gpu=False)
    mount.display_regions_source = lambda: (rois, hidden_ids, outside[0], page)
    try:
        mount.open('CD3')
        assert mount.backend == BACKEND_CPU_FALLBACK
        fixture._settle(app)
        mount.host.jump_to(512, 512, 512, 512)
        fixture._settle(app)
        entries = mount.layer.pool.entries
        entry = entries[(0, 1, 1)]
        a, b, hidden, bg = [fixture._pixel(entry.item, 20, x) for x in (20, 148, 276, 404)]
        assert a[3] == b[3] == 255 and a[1] > b[1] > 0
        assert hidden[3] == bg[3] == 0
        outside[0] = True
        stack = mount.host.stack
        mount.compose.refresh('source')
        fixture._settle(app)
        assert mount.host.stack is stack
        entry = mount.layer.pool.entries[(0, 1, 1)]
        assert fixture._pixel(entry.item, 20, 276)[3] == 0
        assert fixture._pixel(entry.item, 20, 404)[3] == 255
        hidden_ids.add('b')
        mount.compose.refresh('source')
        fixture._settle(app)
        entry = mount.layer.pool.entries[(0, 1, 1)]
        assert fixture._pixel(entry.item, 20, 148)[3] == 0
        hidden_ids.remove('b')
        mount.compose.refresh('source')
        fixture._settle(app)
        entry = mount.layer.pool.entries[(0, 1, 1)]
        assert fixture._pixel(entry.item, 20, 148)[3] == 255
        assert mount.host.stack is stack
        coarse = mount.layer.on_tile_composed(1, 0, 0, np.full((512, 512, 4), 255, np.uint8))
        mount.layer.on_tile_composed(0, 1, 1, entry.item.image)
        assert not coarse.item.isVisible()
        # A corrected contributor makes the mixed picture focus-only.
        window._corrected_decisions['CD8'] = 'tophat'
        mount.source_changed()
        fixture._settle(app)
        spec = mount.compose.spec()
        assert 'regions' not in spec and tuple(spec['focus_bbox']) == fixture.ROI
        assert 'CD3' in spec['raw_channels'] and 'CD8' not in spec['raw_channels']
        from block01.viewer.step1_source import SOURCE_CORRECTED
        assert mount.host.stack.provider.source_table.source_of('CD8') == SOURCE_CORRECTED
        mount.host.jump_to(512, 512, 512, 512)
        fixture._settle(app)
        inside = mount.layer.pool.entries[(0, 1, 1)]
        assert fixture._pixel(inside.item, 20, 276)[3] == 255
    finally:
        mount.close()
        app.processEvents()


def test_mount_focus_clipped_table_keeps_legacy_spec():
    import importlib.util
    from pathlib import Path
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount, BACKEND_CPU_FALLBACK
    from block01.ui.step1_viewer_host import Step1ViewerHost
    from block01.qt import QtWidgets
    module_spec = importlib.util.spec_from_file_location('b4_mount_fixture_clipped', Path(__file__).with_name('test_step1_viewer_mount.py'))
    fixture = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(fixture)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = fixture._Window(fixture._state(app), fixture._domain())
    mount = Step1WholeSlideMount(window, host=Step1ViewerHost(stack_factory=fixture._stack_factory([])), gpu=False)
    try:
        mount.open('CD3')
        assert mount.backend == BACKEND_CPU_FALLBACK
        mount.display_regions_source = lambda: ([{'bbox_fullres': fixture.ROI}], set(), False, None)
        assert not getattr(mount.host.stack.provider.source_table, 'whole_slide_raw', False)
        assert 'regions' not in mount.compose.spec()
    finally:
        mount.close()
        app.processEvents()


def test_outside_buttons_share_state_and_placement(tmp_path, monkeypatch):
    from block01.qt import QtWidgets
    from test_step1_preseg_run_ui import _window
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    try:
        buttons = (w._btn_outside_roi, w._regions._btn_outside_roi,
                   w._btn_step3_outside_roi)
        assert all(not b.isChecked() and not b.isEnabled() for b in buttons)
        rois = [dict(name='R1', bbox_fullres=[0, 10, 0, 10]),
                dict(name='R2', bbox_fullres=[0, 10, 20, 30])]
        w._rois = rois
        w._refresh_roi_strip()
        assert all(b.isEnabled() for b in buttons)
        for b in buttons:
            b.click()
            assert all(other.isChecked() == w._outside_roi for other in buttons)
        assert w._step1_patch_row.itemAt(w._step1_patch_row.indexOf(w._roi_strip) - 1).widget() is buttons[0]
        row = w._regions.tools_row
        assert row.itemAt(row.indexOf(w._regions._roi_strip) - 1).widget() is buttons[1]
        row3 = buttons[2].parentWidget().layout()
        assert row3.itemAt(row3.indexOf(buttons[2]) - 1).widget() is w._btn_step3_mode_fusion
        assert all(row3.itemAt(i).widget() is None for i in range(row3.indexOf(buttons[2]) + 1, row3.count()))
        w._toggle_outside_roi(False)
        assert all(not b.isChecked() for b in buttons)
        w._rois = []
        w._refresh_roi_strip()
        assert all(not b.isEnabled() for b in buttons)
    finally:
        w.close()


def test_shared_diagonal_noninteger_scale_partitions_every_sample():
    tiles, opts = inputs((1025, 1025))
    a = region('a', ((100, 100), (1900, 100), (100, 1900)), (100, 1900, 100, 1900))
    b = region('b', ((1900, 100), (1900, 1900), (100, 1900)), (100, 1900, 100, 1900))
    scale = 2049 / 1025
    masks = [compose('overlay', tiles, **opts, regions=(r,), tile_xy=(0, 0),
                     tile_size=1025, level_scale=(scale, scale))[1] for r in (a, b)]
    centers = (np.arange(1025) + .5) * scale
    square = ((centers[:, None] >= 100) & (centers[:, None] < 1900)
              & (centers[None, :] >= 100) & (centers[None, :] < 1900))
    assert np.array_equal(masks[0] | masks[1], square)
    assert not (masks[0] & masks[1]).any()


def test_regions_circle_cannot_edit_when_roi_scope_is_hidden(app, env, monkeypatch):
    from test_tma_f3_page import _page, _drag
    page = _page(app, env, monkeypatch)
    try:
        page.frame.left_tabs.setCurrentWidget(page.exclusions)
        page._set_tool('circle')
        page.refresh_roi_scope({'bbox_fullres': [0, 900, 0, 700]})
        page.refresh_roi_scope(None)
        before = len(page.holder.d['exclusions'])
        _drag(page, (150, 150), (200, 200))
        assert len(page.holder.d['exclusions']) == before
    finally:
        page.shutdown()


from test_tma_f3_page import app, env  # noqa: E402,F401


def test_paused_visibility_show_and_all_hidden_mixed_publish_transparency(tmp_path):
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    from block01.qt import QtWidgets
    from block01.ui.step1_viewer_mount import Step1WholeSlideMount
    from block01.ui.step1_viewer_host import Step1ViewerHost
    fixture_spec = importlib.util.spec_from_file_location('b4_fix_fixture', Path(__file__).with_name('test_step1_viewer_mount.py'))
    fixture = importlib.util.module_from_spec(fixture_spec)
    fixture_spec.loader.exec_module(fixture)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    window = fixture._Window(fixture._state(app), fixture._domain())
    window._roi_id = lambda r: r['id']
    rois = [dict(id='a', bbox_fullres=(512, 1024, 512, 768)),
            dict(id='b', bbox_fullres=(512, 1024, 768, 1024))]
    hidden = set()
    page = SimpleNamespace(_roi_window_records={}, _saved_roi_windows={}, intensity_roi_key=lambda: None,
                           _resident_overview_record=lambda ch: SimpleNamespace(display_lo=0, display_hi=3000),
                           _seed_display_mapping=lambda *a, **k: (0, 1, False))
    mount = Step1WholeSlideMount(window, host=Step1ViewerHost(stack_factory=fixture._stack_factory([])), gpu=False)
    mount.display_regions_source = lambda: (rois, hidden, False, page)
    try:
        mount.open('CD3')
        mount.host.jump_to(512, 512, 512, 512)
        fixture._settle(app)
        pixel = lambda x: fixture._pixel(mount.layer.pool.entries[(0, 1, 1)].item, 20, x)
        assert pixel(20)[3] == pixel(276)[3] == 255
        mount.pause_requests()
        hidden.add('b')
        mount.resume_requests()
        fixture._settle(app)
        assert pixel(276)[3] == 0
        hidden.add('a')
        mount.compose.refresh('source')
        fixture._settle(app)
        assert pixel(20)[3] == 0
        hidden.remove('a')
        mount.compose.refresh('source')
        fixture._settle(app)
        assert pixel(20)[3] == 255
        hidden.add('a')
        window._corrected_decisions['CD8'] = 'tophat'
        mount.source_changed()
        fixture._settle(app)
        assert pixel(20)[3] == 0
    finally:
        mount.close()
        app.processEvents()


# CPU viewer spatial transitions on a synthetic whole-slide pyramid.
from types import SimpleNamespace  # noqa: E402

from block01.qt import QtWidgets  # noqa: E402
from block01.ui.step1_draft_spec import STEP1_SCOPE  # noqa: E402
from block01.ui.step1_viewer_host import Step1ViewerHost, STATUS_OUTSIDE_ROI  # noqa: E402
from block01.ui.step1_viewer_mount import Step1WholeSlideMount  # noqa: E402
from test_step1_viewer_mount import _Window, _domain, _pixel, _settle, _stack_factory, _state  # noqa: E402


def test_spatial_transitions_publish_pixels_and_status(tmp_path):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    state, domain = _state(app), _domain()
    with state.using_scope(STEP1_SCOPE):
        state.set_display_visible('CD8', False)
    state.set_scope(STEP1_SCOPE)
    window = _Window(state, domain, decisions={'CD8': 'tophat'},
                     corrected_path=str(tmp_path / 'missing.zarr'))
    window._roi_id = lambda roi: roi['id']
    rois = [dict(id='a', name='ROI_1', bbox_fullres=(512, 1536, 512, 1536)),
            dict(id='b', name='ROI_2', bbox_fullres=(512, 1536, 1536, 2048))]
    page = SimpleNamespace(_roi_window_records={}, _saved_roi_windows={}, intensity_roi_key=lambda: None,
                           _resident_overview_record=lambda ch: SimpleNamespace(display_lo=0, display_hi=3000),
                           _seed_display_mapping=lambda *a, **k: (0, 1, False))
    mount = Step1WholeSlideMount(window, host=Step1ViewerHost(stack_factory=_stack_factory([])), gpu=False)
    mount.display_regions_source = lambda: (rois, set(), False, page)
    try:
        mount.open('CD3')
        mount.host.jump_to(0, 0, 2048, 2048)
        _settle(app)
        assert any(key[0] == 1 for key in mount.layer.pool.entries)
        mount.host.jump_to(600, 1800, 160, 160)
        _settle(app)
        assert _pixel(mount.layer.pool.entries[(0, 3, 1)].item, 20, 20)[3] == 255
        with state.using_scope(STEP1_SCOPE):
            state.set_display_visible('CD8', True)
        _settle(app)
        assert _pixel(mount.layer.pool.entries[(0, 3, 1)].item, 20, 20)[:3] == (0, 0, 0)
        assert not any(e.item.isVisible() for k, e in mount.layer.pool.entries.items() if k[0] != 0)
        assert mount.host.status == STATUS_OUTSIDE_ROI
        assert STATUS_OUTSIDE_ROI in mount.host.stack.view.status_label.text()
        assert not mount.host.stack.view.status_label.isHidden()
        with state.using_scope(STEP1_SCOPE):
            state.set_display_visible('CD8', False)
        _settle(app)
        assert _pixel(mount.layer.pool.entries[(0, 3, 1)].item, 20, 20)[3] == 255
        assert mount.host.status != STATUS_OUTSIDE_ROI
        badge = mount.host.stack.view.status_label
        assert badge.isHidden() or STATUS_OUTSIDE_ROI not in badge.text()
        window._active_roi = rois[1]
        mount.source_changed()
        _settle(app)
        mount.host.jump_to(600, 600, 160, 160)
        mount._recompose_for_the_camera()
        _settle(app)
        assert _pixel(mount.layer.pool.entries[(0, 1, 1)].item, 20, 20)[3] == 255
        assert mount.host.status != STATUS_OUTSIDE_ROI
        badge = mount.host.stack.view.status_label
        assert badge.isHidden() or STATUS_OUTSIDE_ROI not in badge.text()
    finally:
        mount.close()
        app.processEvents()

# B4d-2: exercise the native renderer with a real current Qt GL context.
@pytest.fixture
def b4d_gl(tmp_path, request):
    import time
    import tifffile
    core_module = pytest.importorskip('fusion_viewer_core')
    if getattr(core_module, 'CORE_API', None) != 2:
        pytest.skip('requires fusion_viewer_core API 2')
    from block01.qt import QtCore, QtGui, QtWidgets
    from block01.ui.step1_core_adapter import build_raw_manifest
    from block01.ui.step1_core_binding import core_config
    from block01.ui.step1_viewer_mount import demo_budgets
    from block01.viewer.raw_tile_provider import RawTileProvider
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    fmt = QtGui.QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QtGui.QSurfaceFormat.CoreProfile)
    context = QtGui.QOpenGLContext()
    context.setFormat(fmt)
    if not context.create():
        pytest.skip('Qt could not create an OpenGL context')
    surface = QtGui.QOffscreenSurface()
    surface.setFormat(context.format())
    surface.create()
    if not surface.isValid() or not context.makeCurrent(surface):
        pytest.skip('Qt could not make the OpenGL context current')
    y, x = np.indices((64, 64))
    data = np.stack(((40 + x % 20), (50 + y % 20))).astype(np.uint8)
    path = tmp_path / 'b4d.ome.tif'
    with tifffile.TiffWriter(str(path), ome=True) as writer:
        writer.write(data, tile=(64, 64), metadata={'axes': 'CYX', 'Channel': {'Name': ['C', 'N']}})
    raw = RawTileProvider(str(path))
    core = core_module.ViewerCore(build_raw_manifest(raw), dict(core_config(demo_budgets()), threads=2),
                                  roi=getattr(request, "param", None), whole_slide_raw=True)
    core.attach_gl(lambda name: int(context.getProcAddress(QtCore.QByteArray(name)) or 0))
    fbo_format = QtGui.QOpenGLFramebufferObjectFormat()
    fbo_format.setAttachment(QtGui.QOpenGLFramebufferObject.CombinedDepthStencil)
    fbo = QtGui.QOpenGLFramebufferObject(64, 64, fbo_format)
    assert fbo.isValid()
    core.set_view(0, [0, 0, 64, 64], 1, False)

    def frame(rows, *, fusion=False, regions=None, outside=False, outside_rows=None):
        core.set_display(rows, False, fusion, regions=regions, outside_roi=outside,
                         outside_rows=outside_rows)
        end = time.monotonic() + 20
        while time.monotonic() < end:
            report = core.paint(fbo.handle(), 64, 64, [0., 64., 0., 64.])
            assert not report['error'], report
            if core.idle() and report['shown'] and not report['deferred'] and not report['reserving']:
                break
            app.processEvents()
            time.sleep(.01)
        else:
            pytest.fail(f'native frame did not settle: {report}')
        def read(shown=False):
            pixels, w, h = core.readback_final(shown)
            return np.frombuffer(pixels, np.uint8).reshape(h, w, 4).copy()
        first = read()
        time.sleep(.3)
        core.paint(fbo.handle(), 64, 64, [0., 64., 0., 64.])
        second = read()
        np.testing.assert_array_equal(first, second)
        return second

    yield SimpleNamespace(core=core, frame=frame, data=data, context=context, fbo=fbo,
                          read=lambda shown=False: np.frombuffer(core.readback_final(shown)[0], np.uint8).reshape(64, 64, 4).copy())
    core.release_gl()
    core.close()
    raw.close()
    context.doneCurrent()


def _b4d_rows(hi, fusion=False):
    if fusion:
        return [(0, 0., hi, 1., 1., 0., 0., 1., 0., 1.),
                (1, 0., hi, 1., 0., 0., 1., 1., -1., 1.)]
    return [(0, 0., hi, 1., 1., 0., 0., 1.), (1, 0., hi, 1., 0., 0., 1., 1.)]


def _b4d_region(name, bbox, rows, visible=True, polygon=None):
    return (name, bbox, polygon, visible, rows)


def _b4d_diff(a, b):
    return int(np.abs(a.astype(np.int16) - b.astype(np.int16)).max(initial=0))


@pytest.mark.parametrize('mode', ['overlay', 'fusion'])
def test_b4d_gl_regional_windows_and_cpu(b4d_gl, mode):
    fusion = mode == 'fusion'
    a, b = _b4d_rows(100, fusion), _b4d_rows(200, fusion)
    regions = [_b4d_region('a', (0, 64, 0, 32), a), _b4d_region('b', (0, 64, 32, 64), b)]
    regional = b4d_gl.frame(a, fusion=fusion, regions=regions)
    legacy_a = b4d_gl.frame(a, fusion=fusion)
    legacy_b = b4d_gl.frame(b, fusion=fusion)
    legacy_diff = max(_b4d_diff(regional[:, :31], legacy_a[:, :31]), _b4d_diff(regional[:, 33:], legacy_b[:, 33:]))
    tiles = {name: (b4d_gl.data[i].astype(np.float32), np.ones((64, 64), bool)) for i, name in enumerate(('C', 'N'))}
    opts = dict(weights={'C': 1, 'N': 1}, colors={'C': (1, 0, 0), 'N': (0, 0, 1)},
                groups={'g': {'C': 1}}, group_weights={'g': 1}, nucleus=('N', 1))
    cpu_regions = [region('a', None, (0, 64, 0, 32)), region('b', None, (0, 64, 32, 64), window=OTHER)]
    cpu = compose(mode, tiles, **opts, regions=cpu_regions, tile_xy=(0, 0), tile_size=64, level_scale=(1, 1))[0]
    cpu_diff = _b4d_diff(regional, cpu)
    print(f'{mode}: legacy max LSB={legacy_diff}, CPU max LSB={cpu_diff}')
    assert legacy_diff <= 1 and cpu_diff <= 1
    np.testing.assert_array_equal(regional[..., 3], cpu[..., 3])
    np.testing.assert_array_equal(regional[:, :31, 3], legacy_a[:, :31, 3])
    np.testing.assert_array_equal(regional[:, 33:, 3], legacy_b[:, 33:, 3])


def test_b4d_gl_diagonal_hidden_and_outside(b4d_gl):
    rows, default = _b4d_rows(100), _b4d_rows(200)
    a = _b4d_region('a', (0, 48, 0, 48), rows, polygon=[(0, 0), (48, 0), (0, 48)])
    b = _b4d_region('b', (0, 48, 0, 48), default, polygon=[(48, 0), (48, 48), (0, 48)])
    hidden = _b4d_region('h', (48, 64, 0, 32), rows, False)
    together = b4d_gl.frame(rows, regions=[a, b, hidden])
    one = b4d_gl.frame(rows, regions=[a])
    two = b4d_gl.frame(rows, regions=[b])
    legacy = b4d_gl.frame(rows)
    legacy_b = b4d_gl.frame(default)
    mask_a, mask_b = one[..., 3] != 0, two[..., 3] != 0
    np.testing.assert_array_equal(together[..., 3], np.maximum(one[..., 3], two[..., 3]))
    assert _b4d_diff(together[mask_a], legacy[mask_a]) <= 1
    assert _b4d_diff(together[mask_b], legacy_b[mask_b]) <= 1
    assert not np.any((one[..., 3] != 0) & (two[..., 3] != 0))
    diff = _b4d_diff(together[:48, :48, 3], legacy[:48, :48, 3])
    print(f'diagonal: max LSB={diff}')
    assert diff <= 1
    assert not together[48:, :].any() and not together[:, 48:].any()
    outside = b4d_gl.frame(rows, regions=[a, b, hidden], outside=True, outside_rows=default)
    default_image = b4d_gl.frame(default)
    outside_diff = _b4d_diff(outside[50:62, 50:62], default_image[50:62, 50:62])
    print(f'outside: max LSB={outside_diff}; hidden max={outside[48:, :32].max()}')
    assert outside_diff <= 1 and not outside[48:, :32].any()
    np.testing.assert_array_equal(outside[..., 3], np.where(np.indices((64, 64))[0] >= 48,
        np.where(np.indices((64, 64))[1] < 32, 0, 255), 255))
    np.testing.assert_array_equal(outside[mask_a], together[mask_a])
    np.testing.assert_array_equal(outside[mask_b], together[mask_b])


@pytest.mark.parametrize("b4d_gl", [(0, 64, 0, 32)], indirect=True)
def test_b4d_gl_labels_restore_focus_clip(b4d_gl):
    core = b4d_gl.core
    core.set_polygon([(0., 0.), (32., 0.), (32., 64.), (0., 64.)])
    rows = _b4d_rows(100)
    base = b4d_gl.frame(rows, regions=[_b4d_region('a', (0, 64, 0, 32), rows, polygon=[(0., 0.), (32., 0.), (32., 64.), (0., 64.)]),
                                       _b4d_region('b', (0, 64, 32, 64), rows)])
    ids = np.ones((64, 64), np.uint32)
    core.set_labels([([(1, (0., 64., 0., 64.), ids.tobytes(), 64, 64)], (1., 0., 1.), 1., 0, True, False)])
    assert core.draw_labels(b4d_gl.fbo.handle(), 64, 64)
    shown = b4d_gl.read(True)
    changed = np.any(shown != base, axis=2)
    print(f'labels: inside changed={changed[:, :30].sum()}, outside max LSB={_b4d_diff(shown[:, 34:], base[:, 34:])}')
    assert changed[:, :30].any() and not changed[:, 34:].any()


def test_b4d_gl_labels_no_focus_are_empty(b4d_gl):
    core = b4d_gl.core
    rows = _b4d_rows(100)
    base = b4d_gl.frame(rows, regions=[_b4d_region('a', (0, 64, 0, 32), rows, False)])
    ids = np.ones((64, 64), np.uint32)
    core.set_labels([([(1, (0., 64., 0., 64.), ids.tobytes(), 64, 64)], (1., 0., 1.), 1., 0, True, False)])
    assert core.draw_labels(b4d_gl.fbo.handle(), 64, 64)
    np.testing.assert_array_equal(b4d_gl.read(True), base)


@pytest.mark.parametrize("b4d_gl", [(0, 64, 0, 64)], indirect=True)
def test_b4d_gl_labels_hidden_focus_with_matching_bbox(b4d_gl):
    core = b4d_gl.core
    rows = _b4d_rows(100)
    focus = [(0., 0.), (64., 0.), (0., 64.)]
    other = [(64., 0.), (64., 64.), (0., 64.)]
    core.set_polygon(focus)
    base = b4d_gl.frame(rows, regions=[_b4d_region('focus', (0, 64, 0, 64), rows, False, focus),
                                       _b4d_region('other', (0, 64, 0, 64), rows, True, other)])
    ids = np.ones((64, 64), np.uint32)
    core.set_labels([([(1, (0., 64., 0., 64.), ids.tobytes(), 64, 64)], (1., 0., 1.), 1., 0, True, False)])
    assert core.draw_labels(b4d_gl.fbo.handle(), 64, 64)
    np.testing.assert_array_equal(b4d_gl.read(True), base)


def test_b4d_gl_state_after_regional_frame(b4d_gl):
    import ctypes
    from block01.qt import QtCore
    def func(name, result, *args):
        addr = int(b4d_gl.context.getProcAddress(QtCore.QByteArray(name.encode())) or 0)
        assert addr
        return ctypes.CFUNCTYPE(result, *args)(addr)
    get = func('glGetIntegerv', None, ctypes.c_uint, ctypes.POINTER(ctypes.c_int))
    enabled = func('glIsEnabled', ctypes.c_ubyte, ctypes.c_uint)
    get_bool = func('glGetBooleanv', None, ctypes.c_uint, ctypes.POINTER(ctypes.c_ubyte))
    def state():
        mask = (ctypes.c_ubyte * 4)()
        get_bool(0x0C23, mask)
        values = []
        for key in (0x0B98, 0x0B92, 0x0B97, 0x0B94, 0x0B95, 0x0B96, 0x80C9, 0x80C8, 0x80CB, 0x80CA, 0x8800, 0x8CA3, 0x8CA4, 0x8CA5, 0x8CA6, 0x8CA7, 0x8CA8):
            value = ctypes.c_int()
            get(key, ctypes.byref(value))
            values.append(value.value)
        box = (ctypes.c_int * 4)()
        get(0x0C10, box)
        return (enabled(0x0B90), enabled(0x0BE2), enabled(0x0C11), tuple(box), tuple(mask), tuple(values))
    rows = _b4d_rows(100)
    b4d_gl.frame(rows)
    before = state()
    b4d_gl.frame(rows, regions=[_b4d_region('a', (0, 64, 0, 32), rows)])
    after = state()
    print(f'GL state before={before} after={after}')
    assert after == before


def test_b4d_binding_submits_spatial_rows_and_ahead_cap(app):
    from test_step1_ahead import _binding
    from block01.ui.step1_display_types import DisplaySnapshot
    binding, core, names = _binding(app)
    submitted = []
    core.set_display = lambda *args, **kwargs: submitted.append((args, kwargs))
    windows = {name: (0, 100, 1) for name in names}
    regional = DisplaySnapshot(mode='overlay', mappings=windows, weights={n: 1 for n in names},
        regions=(('a', None, (0, 10, 0, 10), True, tuple(windows.items())),
                 ('b', None, (0, 10, 10, 20), False, tuple(windows.items()))),
        outside_roi=True, outside_mappings={names[0]: (0, 200, 1)})
    binding._display_source = lambda: regional
    assert binding.refresh_display()
    args, kw = submitted[-1]
    assert len(args[0]) == 20 and kw['regions'][1][3:] == (False, [])
    assert kw['outside_roi'] and kw['outside_rows'][0][2] == 200
    assert binding._missing_windows == names[1:]
    binding.pause()
    assert binding.prepare_ahead()
    args, kw = submitted[-1]
    assert {row[0] for row in args[0]} == set(range(15))
    assert {row[0] for row in kw['regions'][0][4]} == set(range(15))
    assert {row[0] for row in kw['outside_rows']} == {0}
    binding.end_ahead()
    binding.dispose()


def test_b4d_rust_mount_spatial_pixels_and_status(tmp_path, monkeypatch):
    import os
    import sys
    import tifffile
    core = pytest.importorskip('fusion_viewer_core')
    if getattr(core, 'CORE_API', None) != 2:
        pytest.skip('requires fusion_viewer_core API 2')
    from block01.qt import QtGui
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    context = QtGui.QOpenGLContext()
    if not context.create():
        pytest.skip('Qt could not create an OpenGL context')
    surface = QtGui.QOffscreenSurface()
    surface.setFormat(context.format())
    surface.create()
    if not surface.isValid() or not context.makeCurrent(surface):
        pytest.skip('Qt could not make an OpenGL context current')
    context.doneCurrent()
    from block01.core.display_identity import DatasetIdentity
    from block01.core.fusion_domain import FusionDomainModel
    from block01.ui.block01_display import ChannelDisplayState
    from block01.ui.step1_core_binding import Step1CoreBinding
    from block01.ui.step0.window_tables import window_params
    path = tmp_path / 'mount.ome.tif'
    data = np.full((2, 128, 512), 60, np.uint8)
    with tifffile.TiffWriter(str(path), ome=True) as writer:
        writer.write(data, tile=(128, 128), metadata={'axes': 'CYX', 'Channel': {'Name': ['C', 'N']}})
    monkeypatch.setenv('BLOCK01_STEP1_BACKEND', 'rust')
    identity = DatasetIdentity(path=str(path), fingerprint='b4d')
    domain = FusionDomainModel()
    domain.bind_dataset(identity)
    domain.prepare_restore(identity, {'groups': {'g': {'group_weight': 1., 'channels': {'C': 1.}}},
        'nucleus': {'channel': 'N', 'weight': 1.}, 'enabled': ['C', 'N']})
    domain.commit_restore('test')
    domain.install_committed_snapshot({'hash': 'one', 'fusion_config': domain.effective_config()})
    state = ChannelDisplayState()
    state.bind(identity, install={'order': ['C', 'N']})
    with state.using_scope(STEP1_SCOPE):
        for name in ('C', 'N'):
            state.set_display_visible(name, True)
            state.set_color(name, '#ff0000' if name == 'C' else '#0000ff')
            state.set_mapping(name, 0, 100, 1)
        state.set_selected_channel('C')
    state.set_scope(STEP1_SCOPE)
    rois = [dict(id='a', name='ROI_1', bbox_fullres=(0, 128, 0, 128)),
            dict(id='b', name='ROI_2', bbox_fullres=(0, 128, 128, 256)),
            dict(id='c', name='ROI_3', bbox_fullres=(0, 128, 256, 384))]
    hidden, outside = {'c'}, [False]
    page = SimpleNamespace(_roi_window_records={rid: {'params': {ch: window_params(0, hi)
        for ch in ('C', 'N')}} for rid, hi in [('a', 100), ('b', 200), ('c', 100)]},
        _saved_roi_windows={}, intensity_roi_key=lambda: None,
        _resident_overview_record=lambda ch: SimpleNamespace(display_lo=0, display_hi=150),
        _seed_display_mapping=lambda *a, **k: (0, 1, False))
    window = SimpleNamespace(_display=SimpleNamespace(state=state, fusion=domain,
        request_mapping_seed=lambda *a, **k: False), loader=SimpleNamespace(filepath=str(path)),
        _corrected_decisions={}, _corrected_zarr_path=str(tmp_path / 'missing.zarr'),
        _active_roi=rois[0], _roi_id=lambda roi: roi['id'],
        step0_output={'channel_remap_config_hash': 'r1'})
    host = Step1ViewerHost()
    host.resize(640, 300)
    host.show()
    app.processEvents()
    mount = Step1WholeSlideMount(window, host=host, gpu=True)
    mount.display_regions_source = lambda: (rois, hidden, outside[0], page)
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), 'scripts'))
    from sraw_rig import stable
    rig = SimpleNamespace(app=app, mount=mount)
    import time
    def pump(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            app.processEvents()
    rig.pump = pump
    try:
        mount.open('C')
        mount.activate()
        assert isinstance(mount.gpu_binding, Step1CoreBinding)
        mount.host.jump_to(0, 0, 512, 128)
        def frame():
            image, reached = stable(rig)
            assert reached
            return image
        def pixel(image, x):
            rect = mount.host.stack.view.view_box.viewRect()
            ix = int((x - rect.left()) / rect.width() * image.shape[1])
            return image[image.shape[0] // 2, ix]
        image = frame()
        a, b, c, bg = [pixel(image, x) for x in (64, 192, 320, 448)]
        assert a[3] == b[3] == 255 and a[0] > b[0] > 0
        assert c[3] == bg[3] == 0
        outside[0] = True
        mount._refresh_gpu('spatial')
        image = frame()
        assert pixel(image, 320)[3] == 0 and pixel(image, 448)[3] == 255
        outside[0] = False
        hidden.add('b')
        mount._refresh_gpu('spatial')
        assert pixel(frame(), 192)[3] == 0
        hidden.remove('b')
        mount._refresh_gpu('spatial')
        assert pixel(frame(), 192)[3] == 255
        mount.host.jump_to(44, 428, 40, 40)
        frame()
        assert mount.host.status == STATUS_OUTSIDE_ROI
        assert STATUS_OUTSIDE_ROI in mount.host.stack.view.status_label.text()
        mount.host.jump_to(0, 0, 512, 128)
        frame()
        assert mount.host.status != STATUS_OUTSIDE_ROI
        window._active_roi = rois[1]
        mount.source_changed()
        assert pixel(frame(), 64)[3] == 255
        window._corrected_decisions['C'] = 'tophat'
        mount.source_changed()
        image = frame()
        assert pixel(image, 64)[3] == 0 and pixel(image, 192)[3] == 255
        assert pixel(image, 192)[0] == 0
        mount.host.jump_to(20, 20, 40, 40)
        pump(.3)
        assert mount.host.status == STATUS_OUTSIDE_ROI
        window._corrected_decisions.clear()
        mount.source_changed()
        frame()
        assert mount.host.status != STATUS_OUTSIDE_ROI
    finally:
        mount.close()
        app.processEvents()


def test_b4d_binding_fusion_union_missing_and_legacy(app):
    from test_step1_ahead import _binding
    from block01.ui.step1_display_types import DisplaySnapshot
    binding, core, names = _binding(app, n_channels=3)
    submitted = []
    core.set_display = lambda *args, **kwargs: submitted.append((args, kwargs))
    a, b, n = names
    snapshot = DisplaySnapshot(mode='fusion', mappings={a: WINDOW, b: WINDOW, n: WINDOW},
        groups={'one': {a: 1, b: 1}, 'two': {a: .5}},
        group_weights={'one': 1, 'two': 1}, nucleus=(n, 1),
        regions=(('a', None, (0, 10, 0, 10), True, ((a, WINDOW), (n, WINDOW))),
                 ('b', None, (0, 10, 10, 20), True, ((b, OTHER), (n, OTHER)))))
    binding._display_source = lambda: snapshot
    assert binding.refresh_display()
    rows, spatial = submitted[-1][0][0], submitted[-1][1]
    assert [row[0] for row in rows] == [0, 1, 0, 2]
    assert [row[0] for row in spatial['regions'][0][4]] == [0, 0, 2]
    assert [row[0] for row in spatial['regions'][1][4]] == [1, 2]
    assert set(binding._missing_windows) == {a, b}
    binding._display_source = lambda: DisplaySnapshot(mode='overlay', mappings={a: WINDOW}, weights={a: 1})
    assert binding.refresh_display()
    assert submitted[-1][1] == {}
    binding.dispose()


@pytest.mark.parametrize('step_name', ['step1', 'regions'])
@pytest.mark.parametrize('backend', ['cpu', 'rust'])
def test_double_click_reopens_hidden_roi_and_refreshes_spatial(app, tmp_path, monkeypatch, step_name, backend):
    from types import SimpleNamespace
    from block01.qt import QtCore, QtTest
    from block01.ui.step1_core_binding import Step1CoreBinding
    from block01.ui.step1_viewer_mount import BACKEND_CPU_FALLBACK
    from test_step1_preseg_run_ui import _window
    from test_step1_ahead import _binding
    import tifffile

    w = _window(app, tmp_path, monkeypatch, n_patches=0)
    binding = _binding(app)[0] if backend == 'rust' else None
    calls = []
    try:
        page = w._step0
        tifffile.imwrite(page.ome_path, np.zeros((2, 128, 128), dtype=np.uint16), ome=True, metadata={'axes': 'CYX'})
        roi = {'name': 'A', 'bbox_fullres': [0, 10, 0, 10],
               'polygon_fullres': [[0, 0], [10, 0], [10, 10], [0, 10]]}
        page._roi_model.adopt(rois=[roi], patches=[], full_wsi_mode=False)
        w._rois = [roi]
        w._active_roi = roi
        w._step0_active_roi_id = w._roi_id(roi)
        w._sync_step0_roi_blocks()
        monkeypatch.setattr(w, '_set_edit_roi', lambda chosen, **kwargs: setattr(w, '_active_roi', chosen))
        table = SimpleNamespace(whole_slide_raw=True)
        mount = SimpleNamespace(backend=BACKEND_CPU_FALLBACK if backend == 'cpu' else 'rust',
            paused=False, compose=object(), gpu_binding=binding,
            host=SimpleNamespace(stack=SimpleNamespace(provider=SimpleNamespace(source_table=table))),
            _spatial_changed=lambda: calls.append('cpu'),
            _refresh_gpu=lambda reason: calls.append(reason), show_patch=lambda bbox: None)
        if step_name == 'step1':
            w._current_step = 1
            w._step1_mount = mount
        else:
            w._current_step = w.REGIONS_STEP
            w._regions_view = SimpleNamespace(mount=mount)
        QtTest.QTest.mouseClick(page._roi_strip.buttons[0], QtCore.Qt.RightButton)
        page._roi_strip._context_menu.actions()[0].trigger()
        assert w._roi_id(roi) in w._disabled_region_ids
        calls.clear()
        QtTest.QTest.mouseDClick(page._roi_strip.buttons[0], QtCore.Qt.LeftButton)
        assert w._roi_id(roi) not in w._disabled_region_ids
        assert calls == ['cpu' if backend == 'cpu' else 'spatial']
    finally:
        w._step1_mount = None
        w._regions_view = None
        if binding is not None:
            binding.dispose()
        w.close()
