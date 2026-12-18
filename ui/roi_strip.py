"""Compact, horizontally scrollable ROI blocks."""
from ..qt.QtCore import Qt, Signal
from ..qt.QtWidgets import QHBoxLayout, QPushButton, QScrollArea, QWidget, QSizePolicy
from .theme import widgets as theme_widgets
from .patch_strip import STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_SPACING


class RoiStrip(QScrollArea):
    chosen = Signal(int)
    deleted = Signal(int)

    def __init__(self, parent=None, deletable=False):
        super().__init__(parent)
        self.deletable = deletable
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
        self.buttons, self.delete_buttons = [], []
        self.hide()

    def rebuild(self, rois, enabled, active):
        while self.row.count():
            item = self.row.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self.buttons, self.delete_buttons = [], []
        for i, roi in enumerate(rois):
            holder = QWidget()
            layout = QHBoxLayout(holder)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(0)
            btn = QPushButton(str(roi.get('name') or f'ROI {i + 1}'))
            btn.setFixedHeight(STEP1_PATCH_BTN_H)
            accent = theme_widgets.t()["accent"]
            background = accent if enabled[i] else "transparent"
            foreground = theme_widgets.t()["on_primary"] if enabled[i] else accent
            border = f'2px solid {theme_widgets.t()["text"]}' if i == active else f'1px solid {accent}'
            btn.setStyleSheet(f'QPushButton {{ background: {background}; color: {foreground}; border: {border}; border-radius: 3px; padding: 1px 7px; font-size: 10px; }}')
            btn.setMinimumWidth(max(42, btn.fontMetrics().horizontalAdvance(btn.text()) + 18))
            btn.clicked.connect(lambda _checked=False, index=i: self.chosen.emit(index))
            layout.addWidget(btn)
            self.buttons.append(btn)
            if self.deletable:
                delete = QPushButton('×')
                delete.setFixedSize(STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_H)
                delete.clicked.connect(lambda _checked=False, index=i: self.deleted.emit(index))
                layout.addWidget(delete)
                self.delete_buttons.append(delete)
            self.row.addWidget(holder)
        self.row.addStretch(1)
        self.setVisible(bool(rois))

    def wheelEvent(self, event):
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - event.angleDelta().y())
        event.accept()
