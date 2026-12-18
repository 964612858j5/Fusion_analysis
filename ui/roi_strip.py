"""Compact Step1 ROI switches and editing selection."""
from ..qt import QtCore
from ..qt.QtCore import Qt, Signal
from ..qt.QtWidgets import QCheckBox, QHBoxLayout, QPushButton, QScrollArea, QWidget, QSizePolicy
from .patch_strip import STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_SPACING
from .step0.step0_page import patch_button_qss
from .theme import widgets as theme_widgets


class RoiStrip(QScrollArea):
    toggled = Signal(int, bool)
    chosen = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QScrollArea.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFixedHeight(STEP1_PATCH_BTN_H)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.body = QWidget()
        self.row = QHBoxLayout(self.body)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(STEP1_PATCH_BTN_SPACING)
        self.setWidget(self.body)
        self.checkboxes, self.buttons = [], []
        self.hide()

    def rebuild(self, rois, enabled, active):
        while self.row.count():
            item = self.row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.checkboxes, self.buttons = [], []
        for i, roi in enumerate(rois):
            box = QCheckBox()
            box.setChecked(enabled[i])
            box.toggled.connect(lambda checked, index=i: self.toggled.emit(index, checked))
            btn = QPushButton(str(roi.get('name') or f'ROI {i + 1}'))
            btn.setCheckable(True)
            btn.setChecked(i == active)
            btn.setEnabled(enabled[i])
            btn.setFixedHeight(STEP1_PATCH_BTN_H)
            btn.setMinimumWidth(42)
            btn.setStyleSheet(patch_button_qss(theme_widgets.accent('#61afef')))
            btn.clicked.connect(lambda _checked=False, index=i: self.chosen.emit(index))
            self.row.addWidget(box)
            self.row.addWidget(btn)
            self.checkboxes.append(box)
            self.buttons.append(btn)
        self.row.addStretch(1)
        self.setVisible(len(rois) > 1)

    def wheelEvent(self, event):
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - event.angleDelta().y())
        event.accept()
