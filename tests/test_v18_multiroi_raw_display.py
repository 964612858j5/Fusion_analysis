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
