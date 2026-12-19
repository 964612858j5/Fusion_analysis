"""G3: existing Step3 and Step4 controls follow live theme changes."""
from block01.qt import QtGui, QtWidgets
from block01.ui import theme
from block01.ui.main_window import MainWindow
from block01.ui.step3_results_window import RowInfo, Step3ResultsWindow
from block01.ui.step3_mask_bar import MaskPanel
from block01.ui.step3_label_binding import CELL
from block01.ui.step4_page import Step4Page
from block01.ui.batch_step4_dialog import BatchStep4Dialog, COL_STATUS, COL_OME_TIFF


def contrast(a, b):
    def lum(c):
        def lin(v):
            v /= 255
            return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
        return sum(x * lin(y) for x, y in zip((.2126, .7152, .0722), (c.red(), c.green(), c.blue())))
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def test_live_light_and_cold_match_with_open_windows(monkeypatch):
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    host = QtWidgets.QWidget()
    page = Step4Page(host)
    results = Step3ResultsWindow(host)
    results.set_rows([RowInfo('one', '', 'Synthetic result', 'Fusion A')], 'one')
    results.set_row_status('one', 'Review required', True)
    panel = MaskPanel(CELL, host)
    batch = BatchStep4Dialog(host)
    for status in ('done', 'running', 'error', 'skipped'):
        row = batch._add_row(sample_name=status)
        batch._set_status(row, status)
    for w in (host, page, results, panel, batch):
        w.show()
    app.processEvents()
    dark_status = [batch.table.item(row, COL_STATUS).background().color().name()
                   for row in range(4)]
    assert dark_status == ['#143c14', '#3c3c14', '#501414', '#3c3c3c']
    dark = page._slide_lbl.palette().color(QtGui.QPalette.WindowText)
    size = page._btn_run.sizeHint()
    class Settings:
        def setValue(self, *args):
            pass
    from block01.ui import main_window
    monkeypatch.setattr(main_window.QtCore, 'QSettings', lambda *args: Settings())
    MainWindow._toggle_theme(host)
    app.processEvents()
    cold = Step4Page()
    cold_results = Step3ResultsWindow()
    cold_results.set_rows([RowInfo('one', '', 'Synthetic result', 'Fusion A')], 'one')
    cold_results.set_row_status('one', 'Review required', True)
    cold_panel = MaskPanel(CELL)
    cold_batch = BatchStep4Dialog()
    cold_row = cold_batch._add_row(sample_name='done')
    cold_batch._set_status(cold_row, 'done')
    for w in (cold, cold_results, cold_panel, cold_batch):
        w.ensurePolished()
    app.processEvents()
    assert page._slide_lbl.palette().color(QtGui.QPalette.WindowText) == cold._slide_lbl.palette().color(QtGui.QPalette.WindowText)
    for live, fresh in ((results._rows['one'].title, cold_results._rows['one'].title),
                        (results._rows['one'].status, cold_results._rows['one'].status),
                        (panel.opacity_value, cold_panel.opacity_value)):
        assert live.palette().color(QtGui.QPalette.WindowText) == fresh.palette().color(QtGui.QPalette.WindowText)
    assert batch.table.item(0, COL_STATUS).foreground() == cold_batch.table.item(0, COL_STATUS).foreground()
    labels = [page._slide_lbl, results._rows['one'].title, results._rows['one'].status, panel.opacity_value]
    for label in labels:
        assert contrast(label.palette().color(QtGui.QPalette.WindowText), QtGui.QColor('#ffffff')) >= 3
    for row in range(4):
        for col in (COL_STATUS, COL_OME_TIFF):
            item = batch.table.item(row, col)
            assert contrast(item.foreground().color(), item.background().color()) >= 3
    assert [batch.table.item(row, COL_STATUS).background().color().name()
            for row in range(4)] == ['#d9efdf', '#fff0c2', '#f9dada', '#e8eaed']
    MainWindow._toggle_theme(host)
    app.processEvents()
    assert page._slide_lbl.palette().color(QtGui.QPalette.WindowText) == dark
    assert page._btn_run.sizeHint() == size
    assert [batch.table.item(row, COL_STATUS).background().color().name()
            for row in range(4)] == dark_status
    for w in (batch, panel, results, page, host, cold, cold_results, cold_panel, cold_batch):
        w.close()
