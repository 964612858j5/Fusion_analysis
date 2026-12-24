"""ROI selector using the same compact layout as the patch selector."""
from ..qt.QtCore import Qt, Signal, QEvent
from ..qt.QtWidgets import QHBoxLayout, QMenu, QPushButton, QSizePolicy, QToolButton
from .patch_strip import (MENU_BUTTON_QSS, STEP1_INLINE_PATCH_BUTTONS,
                          STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_SPACING,
                          STEP1_PATCH_BTN_W, _StripHolder, step1_patch_menu_width)


class RoiStrip(_StripHolder):
    chosen = Signal(int)
    visibility_changed = Signal(int, bool)

    def __init__(self, parent=None, apply_button=False, choose_current=False):
        super().__init__(self)
        self.setParent(parent)
        self._choose_current = choose_current
        self.menu_button = QToolButton()
        self.menu_button.setText("ROI")
        self.menu_button.setPopupMode(QToolButton.InstantPopup)
        self.menu_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.menu_button.setFixedHeight(STEP1_PATCH_BTN_H)
        self.menu_button.setProperty("ds", "ghost")
        self.menu_button.setStyleSheet(MENU_BUTTON_QSS)
        self.menu = QMenu(self.menu_button)
        self.menu.setMinimumWidth(step1_patch_menu_width())
        self.menu.installEventFilter(self)
        self.menu_button.setMenu(self.menu)
        self.menu_actions, self.buttons = [], []
        self.container = QHBoxLayout()
        self.container.setSpacing(STEP1_PATCH_BTN_SPACING)
        layout = QHBoxLayout(self)
        layout.setSizeConstraint(QHBoxLayout.SetNoConstraint)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(STEP1_PATCH_BTN_SPACING)
        layout.addWidget(self.menu_button)
        layout.addLayout(self.container)
        layout.addStretch(1)
        self.apply_button = None
        if apply_button:
            self.apply_button = QToolButton(self)
            self.apply_button.setText("Apply to")
            self.apply_button.setPopupMode(QToolButton.InstantPopup)
            self.apply_button.setFixedHeight(STEP1_PATCH_BTN_H)
            self.apply_button.setProperty("ds", "ghost")
            self.apply_button.setStyleSheet(MENU_BUTTON_QSS)
            layout.addWidget(self.apply_button)
        # A fixed area as wide as the menu and seven blocks; when the row is
        # short of room it gives way first, hiding its last blocks (the patch
        # strip's rule) rather than pushing into the controls on its left.
        self._full_width = (self.menu_button.sizeHint().width() + STEP1_INLINE_PATCH_BUTTONS *
                            (STEP1_PATCH_BTN_W + STEP1_PATCH_BTN_SPACING))
        if self.apply_button is not None:
            self._full_width += self.apply_button.sizeHint().width() + STEP1_PATCH_BTN_SPACING
        self.setMaximumWidth(self._full_width)
        # Only the leftover width of the row: never taken from the controls
        # on the left; added to its row with a stretch so it fills up to the
        # full area when there is room.
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.setMinimumWidth(0 if apply_button else self.menu_button.sizeHint().width())
        self.rebuild([], [], -1)

    def _fit_buttons(self, width):
        available = max(0, width - self.menu_button.sizeHint().width())
        if self.apply_button is not None:
            available = max(0, available - self.apply_button.sizeHint().width() - STEP1_PATCH_BTN_SPACING)
        count = min(len(self.buttons), available // (STEP1_PATCH_BTN_W + STEP1_PATCH_BTN_SPACING))
        for i, button in enumerate(self.buttons):
            button.setVisible(i < count)

    def rebuild(self, rois, enabled, active):
        from .step0.step0_page import patch_button_qss
        for button in self.buttons:
            self.container.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.buttons.clear()
        self.menu.clear()
        self.menu_actions.clear()
        self.menu.setMinimumWidth(step1_patch_menu_width())
        self.menu_button.setEnabled(bool(rois))
        self.menu_button.setToolTip(f"{len(rois)} ROI{'s' if len(rois) != 1 else ''} — click to choose" if rois else "No ROIs yet")
        self._shown = list(enabled)
        self._current = active
        for i, roi in enumerate(rois):
            name = str(roi.get('name') or f'ROI {i + 1}')
            action = self.menu.addAction(f"R{i + 1}  {name}")
            action.setCheckable(True)
            action.setChecked(enabled[i])
            action.triggered.connect(lambda _=False, idx=i: self.set_current(idx))
            self.menu_actions.append(action)
            if i < STEP1_INLINE_PATCH_BUTTONS:
                button = QPushButton(f"R{i + 1}")
                button.setCheckable(True)
                button.setFixedSize(STEP1_PATCH_BTN_W, STEP1_PATCH_BTN_H)
                button.setToolTip(name)
                button.setProperty("ds", "patch_color")
                qss = patch_button_qss(roi.get('color') or '#61afef')
                if i == active:
                    button.setProperty("roi_current", "1")
                    qss = qss.replace(f'border:1px solid {roi.get("color") or "#61afef"};',
                                      'border-width:2px;border-style:solid;')
                button.setStyleSheet(qss)
                button.setChecked(enabled[i])
                button.clicked.connect(lambda _=False, idx=i: self.set_current(idx))
                button.installEventFilter(self)
                self.container.addWidget(button)
                self.buttons.append(button)
        self._fit_buttons(self.width())

    def set_current(self, index):
        # Restore check state after keyboard or programmatic activation.
        if index < len(self.buttons):
            self.buttons[index].setChecked(self._shown[index])
        if index < len(self.menu_actions):
            self.menu_actions[index].setChecked(self._shown[index])
        if self._shown[index] and (self._choose_current or index != self._current):
            self.chosen.emit(index)

    def eventFilter(self, obj, event):
        if obj is self.menu:
            if event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
                action = self.menu.actionAt(event.pos())
                if action in self.menu_actions:
                    index = self.menu_actions.index(action)
                    if event.type() == QEvent.MouseButtonRelease:
                        if event.button() == Qt.RightButton:
                            self._show_visibility_menu(index, event.globalPosition().toPoint())
                        elif event.button() == Qt.LeftButton:
                            self.menu.hide()
                            if self._shown[index] and (self._choose_current or index != self._current):
                                self.chosen.emit(index)
                    return True
        elif obj in self.buttons and event.type() in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            index = self.buttons.index(obj)
            if event.type() == QEvent.MouseButtonRelease:
                if event.button() == Qt.RightButton:
                    self._show_visibility_menu(index, event.globalPosition().toPoint())
                elif event.button() == Qt.LeftButton and self._shown[index] and (self._choose_current or index != self._current):
                    self.chosen.emit(index)
            return True
        return super().eventFilter(obj, event)

    def _show_visibility_menu(self, index, pos):
        menu = QMenu(self)
        shown = self._shown[index]
        action = menu.addAction("Hide" if shown else "Show")
        action.triggered.connect(lambda: self.visibility_changed.emit(index, not shown))
        menu.exec(pos)
        menu.deleteLater()
