"""G2: existing Step1 and Step2 controls follow the live application theme."""
from block01.qt import QtGui, QtWidgets
from block01.ui import theme
from block01.ui.step1_presegmentation.method_blocks import MethodsPanel
from block01.ui.step1_presegmentation.method_editor import MethodEditorDialog
from block01.ui.step1_presegmentation.results_panel import ResultsPanel
from block01.ui.step1_5_bg_page import Step15BackgroundCorrectionPage
from block01.ui.step2_page import Step2Page
from block01.utils import segmentation_param_schema as ps


def _contrast(a, b):
    def luminance(color):
        def linear(value):
            value /= 255.0
            return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        return sum(weight * linear(value) for weight, value in zip(
            (0.2126, 0.7152, 0.0722), (color.red(), color.green(), color.blue())))
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_unselected_patch_contrast_and_live_switch(monkeypatch):
    from block01.ui import main_window
    from block01.ui.main_window import MainWindow
    from block01.ui.step0.roi_context_model import Patch, patch_color_for_id
    from block01.ui.step1_presegmentation.patches_panel import PatchesPanel
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    host = QtWidgets.QWidget()
    panel = PatchesPanel(host)
    panel.set_patches([Patch((0, 16, 0, 16), i) for i in range(1, 5)])
    panel._btn_none.click()
    host.show()
    app.processEvents()
    for i, tile in enumerate(panel.tiles(), 1):
        assert tile._label.palette().color(QtGui.QPalette.WindowText).name() == patch_color_for_id(i, i - 1)
    class Settings:
        def setValue(self, key, value):
            pass
    monkeypatch.setattr(main_window.QtCore, 'QSettings', lambda *args: Settings())
    MainWindow._toggle_theme(host)
    app.processEvents()
    cold = PatchesPanel()
    cold.set_patches([Patch((0, 16, 0, 16), i) for i in range(1, 5)])
    cold._btn_none.click()
    cold.show()
    app.processEvents()
    for i, (live, fresh) in enumerate(zip(panel.tiles(), cold.tiles()), 1):
        fg = live._label.palette().color(QtGui.QPalette.WindowText)
        bg = live.palette().color(QtGui.QPalette.Window)
        assert _contrast(fg, bg) >= 3
        assert fg == fresh._label.palette().color(QtGui.QPalette.WindowText)
        assert bg == fresh.palette().color(QtGui.QPalette.Window)
        assert patch_color_for_id(i, i - 1) in live.styleSheet()
    host.close()
    cold.close()
    theme.apply(app, 'dark')


def test_step2_dark_resolved_path_and_running_grid_colors():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    page = Step2Page()
    page.show()
    app.processEvents()
    assert page._resolved_param_edit.palette().color(QtGui.QPalette.Text).name() == '#aaaaaa'
    assert page._run_grid_lbl.palette().color(QtGui.QPalette.WindowText).name() == '#f59e0b'
    theme.apply(app, 'light')
    theme.apply(app, 'dark')
    app.processEvents()
    assert page._resolved_param_edit.palette().color(QtGui.QPalette.Text).name() == '#aaaaaa'
    assert page._run_grid_lbl.palette().color(QtGui.QPalette.WindowText).name() == '#f59e0b'
    page.close()


def test_live_light_matches_new_controls_and_preserves_dark_geometry():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    method = ps.UI_METHODS[0]
    methods = MethodsPanel()
    methods.set_methods([{'method': method, 'values': ps.default_values(method)}])
    editor = MethodEditorDialog(method=method)
    results = ResultsPanel()
    step15 = Step15BackgroundCorrectionPage()
    step2 = Step2Page()
    widgets = [methods, editor, results, step15, step2]
    for w in widgets:
        w.ensurePolished()
    editor.show()
    app.processEvents()
    size = methods.blocks()[0].sizeHint()
    assert methods.blocks()[0].count.palette().color(QtGui.QPalette.WindowText).name() == '#bbbbbb'
    theme.apply(app, 'light')
    app.processEvents()
    cold_step2 = Step2Page()
    cold_step2.ensurePolished()
    assert step2._method_hint.palette().color(QtGui.QPalette.WindowText) == cold_step2._method_hint.palette().color(QtGui.QPalette.WindowText)
    assert step2._prog_lbl.palette().color(QtGui.QPalette.WindowText) == cold_step2._prog_lbl.palette().color(QtGui.QPalette.WindowText)
    cold = MethodsPanel()
    cold.set_methods([{'method': method, 'values': ps.default_values(method)}])
    cold.ensurePolished()
    live = methods.blocks()[0].count.palette().color(QtGui.QPalette.WindowText)
    assert live == cold.blocks()[0].count.palette().color(QtGui.QPalette.WindowText)
    assert live.lightness() < 150
    assert step15._channel_list.palette().color(QtGui.QPalette.Base).lightness() > 200
    assert step2._prog_lbl.palette().color(QtGui.QPalette.WindowText).lightness() < 150
    assert editor.count_label.palette().color(QtGui.QPalette.WindowText).lightness() < 150
    theme.apply(app, 'dark')
    app.processEvents()
    assert methods.blocks()[0].sizeHint() == size
    assert methods.blocks()[0].count.palette().color(QtGui.QPalette.WindowText).name() == '#bbbbbb'
    for w in widgets + [cold, cold_step2]:
        w.close()
