"""The active theme must win over the startup environment at runtime."""
from block01.qt import QtGui, QtWidgets
from block01.ui import theme


def test_runtime_theme_overrides_startup_environment(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    monkeypatch.setenv("BLOCK01_THEME", "dark")
    theme.apply(app, "dark")
    theme.apply(app, "light")
    assert theme.current_name() == "light"
    assert app.property("block01_theme") == "light"
    assert app.palette().color(QtGui.QPalette.Window).name() == theme.tokens.THEMES["light"]["canvas"].lower()
    theme.apply(app, "dark")


def test_frame_tab_style_keeps_colours_in_application_sheet():
    from block01.ui.theme.widgets import frame_tab_qss
    local = frame_tab_qss()
    assert "color:" not in local
    assert "background:" not in local
    for name in ("dark", "light"):
        sheet = theme.stylesheet(theme.tokens.THEMES[name])
        assert "QTabWidget::pane" in sheet
        assert theme.tokens.THEMES[name]["border"] in sheet


def test_neutral_box_follows_theme_without_local_colour():
    from block01.ui.theme import widgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, "dark")
    box = QtWidgets.QGroupBox("Segmentation Method")
    theme.role(box, "neutral_box")
    box.setStyleSheet(widgets.neutral_box_qss())
    box.show()
    theme.apply(app, "light")
    app.processEvents()
    assert "color:" not in box.styleSheet()
    assert box.palette().color(QtGui.QPalette.WindowText).name() == theme.tokens.LIGHT["text2"].lower()
    box.close()


def test_role_button_switch_matches_cold_light():
    from block01.ui.theme import widgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    button = QtWidgets.QPushButton('Action')
    widgets.button(button, 'panel', 'padding:2px;')
    button.show()
    app.processEvents()
    theme.apply(app, 'light')
    app.processEvents()
    live = button.palette().color(QtGui.QPalette.ButtonText).name()
    cold = QtWidgets.QPushButton('Action')
    widgets.button(cold, 'panel', 'padding:2px;')
    cold.show()
    app.processEvents()
    assert live == cold.palette().color(QtGui.QPalette.ButtonText).name()
    assert live == theme.tokens.THEMES['light']['text2'].lower()
    assert 'color:' not in button.styleSheet()
    button.close()
    cold.close()


def test_channel_list_and_name_follow_live_theme():
    from block01.ui.widgets.channel_dock import template
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    listing = QtWidgets.QListWidget()
    template.apply_list_style(listing)
    row = QtWidgets.QWidget()
    core = template.build_row_core(row, 'DAPI')
    listing.show()
    row.show()
    app.processEvents()
    theme.apply(app, 'light')
    app.processEvents()
    assert listing.palette().color(QtGui.QPalette.Base).name() == theme.tokens.THEMES['light']['layer1'].lower()
    assert core.name_label.palette().color(QtGui.QPalette.WindowText).name() == theme.tokens.THEMES['light']['text'].lower()
    listing.close()
    row.close()


def test_role_button_roundtrip_matches_cold_dark_and_light():
    from block01.ui.theme import widgets
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    live = QtWidgets.QPushButton('Action')
    widgets.button(live, 'panel')
    live.show()
    for name in ('light', 'dark', 'light'):
        theme.apply(app, name)
        fresh = QtWidgets.QPushButton('Action')
        widgets.button(fresh, 'panel')
        fresh.show()
        app.processEvents()
        assert live.palette().color(QtGui.QPalette.ButtonText) == fresh.palette().color(QtGui.QPalette.ButtonText)
        assert live.palette().color(QtGui.QPalette.Button) == fresh.palette().color(QtGui.QPalette.Button)
        assert app.styleSheet() == theme.stylesheet(theme.tokens.THEMES[name])
        fresh.close()
    live.close()


def test_step0_and_regions_visible_text_contrast_in_light():
    from block01.ui.step0.step0_page import Step0Page
    from block01.ui.regions.page import RegionsPage
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    step = Step0Page()
    regions = RegionsPage()
    theme.apply(app, 'light')
    app.processEvents()
    assert step._channels_box.palette().color(QtGui.QPalette.WindowText).name() == theme.tokens.LIGHT['accent'].lower()
    cold = Step0Page()
    assert step._btn_full_marker.palette().color(QtGui.QPalette.ButtonText) == cold._btn_full_marker.palette().color(QtGui.QPalette.ButtonText)
    for widget, foreground, background in (
        (step._dec_radius, QtGui.QPalette.Text, QtGui.QPalette.Base),
        (step._method_tophat_param, QtGui.QPalette.Text, QtGui.QPalette.Base),
        (step._roi_list, QtGui.QPalette.Text, QtGui.QPalette.Base),
        (step._patch_list, QtGui.QPalette.Text, QtGui.QPalette.Base),
        (regions._viewer_notice, QtGui.QPalette.WindowText, QtGui.QPalette.Window),
    ):
        pal = widget.palette()
        def brightness(color):
            return (299 * color.red() + 587 * color.green() + 114 * color.blue()) / 1000
        assert brightness(pal.color(background)) >= 200
        assert abs(brightness(pal.color(foreground)) - brightness(pal.color(background))) >= 100
    step.close()
    cold.close()
    regions.close()


def test_open_navigator_follows_theme_without_changing_canvas():
    from block01.ui.widgets.tissue_navigator_popup import TissueNavigatorPopup
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    popup = TissueNavigatorPopup()
    popup.show()
    app.processEvents()
    canvas_background = popup.overview.gview.backgroundBrush().color()
    theme.apply(app, 'light')
    app.processEvents()
    assert popup._bar_label.palette().color(QtGui.QPalette.WindowText).name() == theme.tokens.LIGHT['text'].lower()
    assert popup.overview.gview.backgroundBrush().color() == canvas_background
    popup.close()


def test_open_intensity_frame_follows_theme():
    from block01.ui.step0.step0_page import Step0Page
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    page = Step0Page()
    window = page.display.ensure_intensity()
    assert window is not None
    window.show()
    app.processEvents()
    theme.apply(app, 'light')
    app.processEvents()
    assert window.palette().color(QtGui.QPalette.Window).name() == theme.tokens.LIGHT['canvas'].lower()
    page.display.shutdown('test')
    page.close()


def test_patch_data_color_is_stable_and_hover_uses_active_theme():
    from block01.ui.step0.step0_page import patch_button_qss
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    dark = patch_button_qss('#00aa88')
    theme.apply(app, 'light')
    assert theme.tokens.DARK['hover'] in dark
    assert theme.tokens.LIGHT['hover'] in patch_button_qss('#00aa88')
    assert '#00aa88' in dark
    assert 'QPushButton[ds="patch_color"]:hover' in app.styleSheet()


def test_channel_swatch_border_and_correction_states_follow_live_theme():
    from block01.ui.widgets.channel_dock import template
    from block01.ui.step0.search_ctrl import _WsiCorrectionProgressDialog
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    row = QtWidgets.QWidget()
    core = template.build_row_core(row, 'Marker')
    template.apply_swatch_color(core.swatch, '#ffffff')
    dialog = _WsiCorrectionProgressDialog()
    row.show()
    dialog.show()
    theme.apply(app, 'light')
    app.processEvents()
    image = core.swatch.grab().toImage()
    assert image.pixelColor(0, 6) != image.pixelColor(6, 6)
    fresh = QtWidgets.QWidget()
    fresh_core = template.build_row_core(fresh, 'Marker')
    template.apply_swatch_color(fresh_core.swatch, '#ffffff')
    fresh.show()
    app.processEvents()
    assert image.pixelColor(0, 6) == fresh_core.swatch.grab().toImage().pixelColor(0, 6)
    for state in ('computing', 'done'):
        theme.set_flag(row, 'correction', state)
        app.processEvents()
        background = row.grab().toImage().pixelColor(row.width() - 3, 10)
        text = core.name_label.palette().color(QtGui.QPalette.WindowText)
        brightness = lambda c: (299*c.red() + 587*c.green() + 114*c.blue()) / 1000
        assert abs(brightness(background) - brightness(text)) >= 100
    pal = dialog._label.palette()
    assert abs(pal.color(QtGui.QPalette.WindowText).lightness() - pal.color(QtGui.QPalette.Window).lightness()) >= 100
    dialog._bar.setValue(100)
    app.processEvents()
    chunk = dialog._bar.grab().toImage().pixelColor(8, dialog._bar.height() // 2)
    progress_text = dialog._bar.palette().color(QtGui.QPalette.Text)
    assert abs(chunk.lightness() - progress_text.lightness()) >= 100
    row.close()
    fresh.close()
    dialog._allow_close = True
    dialog.close()


def test_patch_button_dark_hover_paints_theme_hover():
    from block01.qt import QtCore, QtTest
    from block01.ui.step0.step0_page import patch_button_qss
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    button = QtWidgets.QPushButton('Patch')
    button.setProperty('ds', 'patch_color')
    button.setStyleSheet(patch_button_qss('#00aa88'))
    button.resize(100, 30)
    button.show()
    app.processEvents()
    QtTest.QTest.mouseMove(button, QtCore.QPoint(-10, -10))
    app.processEvents()
    before = button.grab().toImage().pixelColor(8, 8)
    QtTest.QTest.mouseMove(button, QtCore.QPoint(8, 8))
    app.processEvents()
    after = button.grab().toImage().pixelColor(8, 8)
    assert before != after
    button.close()


def test_channel_checkmark_changes_color_with_theme():
    from block01.ui.widgets.channel_dock import template
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    row = QtWidgets.QWidget()
    core = template.build_row_core(row, 'Marker')
    core.checkbox.setChecked(True)
    row.show()
    app.processEvents()
    dark = core.checkbox.grab().toImage()
    theme.apply(app, 'light')
    app.processEvents()
    light = core.checkbox.grab().toImage()
    # The check's colored stroke has a visibly darker blue in light mode.
    dark_blues = [dark.pixelColor(x, y) for x in range(dark.width()) for y in range(dark.height())
                  if dark.pixelColor(x, y).blue() > dark.pixelColor(x, y).red() + 40]
    light_blues = [light.pixelColor(x, y) for x in range(light.width()) for y in range(light.height())
                   if light.pixelColor(x, y).blue() > light.pixelColor(x, y).red() + 40]
    assert dark_blues and light_blues
    assert min(c.red() for c in light_blues) < min(c.red() for c in dark_blues)
    row.close()


def test_channel_search_and_weight_keep_original_size_on_macos():
    import sys
    import pytest
    if sys.platform != 'darwin':
        pytest.skip('pixel reference measured on macOS Qt')
    from block01.core.fusion_domain import FusionDomainModel
    from block01.ui.widgets.channel_dock.global_dock import GlobalChannelDock, STEP1
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    dock = GlobalChannelDock(None, FusionDomainModel(), title='')
    dock.set_channels(['DAPI', 'CD3'])
    dock.set_step(STEP1)
    dock.show()
    app.processEvents()
    assert (dock.search.sizeHint().width(), dock.search.sizeHint().height()) == (103, 22)
    spin = dock.row('CD3').spin
    assert (spin.sizeHint().width(), spin.sizeHint().height()) == (71, 23)
    dock.close()


def test_white_swatch_live_light_matches_new_process():
    import os
    import subprocess
    import sys
    from pathlib import Path
    from block01.ui.widgets.channel_dock import template
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    row = QtWidgets.QWidget()
    core = template.build_row_core(row, 'Marker')
    template.apply_swatch_color(core.swatch, '#ffffff')
    row.show()
    theme.apply(app, 'light')
    app.processEvents()
    live = core.swatch.grab().toImage().pixelColor(0, 6).name()
    code = '''
import importlib.util, sys
from pathlib import Path
root = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location('block01', root / '__init__.py', submodule_search_locations=[str(root)])
module = importlib.util.module_from_spec(spec)
sys.modules['block01'] = module
spec.loader.exec_module(module)
from block01.qt import QtWidgets
from block01.ui import theme
from block01.ui.widgets.channel_dock import template
app = QtWidgets.QApplication([])
theme.apply(app, 'light')
row = QtWidgets.QWidget()
core = template.build_row_core(row, 'Marker')
template.apply_swatch_color(core.swatch, '#ffffff')
row.show()
app.processEvents()
print(core.swatch.grab().toImage().pixelColor(0, 6).name())
'''
    env = dict(os.environ, QT_QPA_PLATFORM='offscreen', BLOCK01_THEME='light')
    cold = subprocess.check_output([sys.executable, '-c', code, str(Path(__file__).resolve().parents[1])], env=env, text=True).strip()
    assert live == cold
    row.close()
