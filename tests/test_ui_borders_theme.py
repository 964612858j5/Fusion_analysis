"""Visible ROI and Step0 method borders in both live themes."""
import os
from pathlib import Path

from block01.qt import QtCore, QtGui, QtWidgets
from block01.ui import theme
from block01.ui.theme import widgets as theme_widgets
from block01.ui.step0.step0_page import Step0Page


def _image(widget):
    QtWidgets.QApplication.processEvents()
    parent = widget.parentWidget()
    pos = widget.mapTo(parent, QtCore.QPoint(0, 0))
    return parent.grab(QtCore.QRect(pos, widget.size())).toImage()


def _rgb(image, x, y):
    return image.pixelColor(x, y).name()


def test_borders_follow_theme_and_match_cold_start():
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    theme.apply(app, 'dark')
    page = Step0Page()
    page.resize(1600, 900)
    page._roi_strip.rebuild([{'name': 'ROI 1', 'color': '#61afef'}], [True], 0)
    page.show()
    app.processEvents()
    buttons = list(page._full_method_buttons.values())
    roi = page._roi_strip.buttons[0]
    for button in buttons:
        button.setEnabled(True)
        old = QtWidgets.QPushButton(button.text())
        old.setCheckable(True)
        theme_widgets.button(old, 'seg', 'border-left-width:0px;padding:2px 10px;font-size:10px;border-radius:0px;')
        old.setStyleSheet(old.styleSheet() + 'QPushButton:checked{font-weight:bold;}')
        assert button.sizeHint() == old.sizeHint()
    try:
        for name, roi_color in [('light', '#111111'), ('dark', '#ffffff')]:
            theme.apply(app, name)
            app.processEvents()
            live = _image(roi)
            assert _rgb(live, 0, live.height() // 2) == roi_color
            assert _rgb(live, live.width() // 2, live.height() // 2) == '#61afef'
            cold_page = Step0Page()
            try:
                cold_page.resize(1600, 900)
                cold_page._roi_strip.rebuild([{'name': 'ROI 1', 'color': '#61afef'}], [True], 0)
                cold_page.show()
                cold = _image(cold_page._roi_strip.buttons[0])
                assert live == cold
            finally:
                cold_page.close()
            for selected in buttons:
                selected.setChecked(True)
                for button in buttons:
                    image = _image(button)
                    mid_y, mid_x = image.height() // 2, image.width() // 2
                    fill = _rgb(image, 3, mid_y)
                    parent = button.parentWidget()
                    background = parent.grab().toImage().pixelColor(button.x() - 2, button.y() + mid_y).name()
                    assert _rgb(image, 0, mid_y) != background, (name, button.text(), button.isChecked(), 'left')
                    assert _rgb(image, 0, mid_y) != fill
                    assert _rgb(image, image.width() - 1, mid_y) != fill
                    assert _rgb(image, mid_x, 0) != fill
                    assert _rgb(image, mid_x, image.height() - 1) != fill
            buttons[0].setChecked(True)
            if not os.environ.get("BLOCK01_BORDER_SCREENSHOTS"):
                continue
            # Keep a magnified view of the actual controls for visual review.
            images = [_image(roi)] + [_image(button) for button in buttons]
            gap = 8
            canvas = QtGui.QImage(sum(i.width() for i in images) + gap * 5,
                                  max(i.height() for i in images) + gap * 2,
                                  QtGui.QImage.Format_RGB32)
            canvas.fill(QtGui.QColor(theme.tokens.THEMES[name]['canvas']))
            painter = QtGui.QPainter(canvas)
            x = gap
            for image in images:
                painter.drawImage(x, gap, image)
                x += image.width() + gap
            painter.end()
            output = Path(os.environ['BLOCK01_BORDER_SCREENSHOTS']) / f'borders_{name}.png'
            assert canvas.scaled(canvas.width() * 4, canvas.height() * 4,
                                 QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.FastTransformation).save(str(output))
    finally:
        page.close()
