"""ROI selector using the same compact layout as the patch selector."""
from ..qt.QtCore import Qt, Signal
from ..qt.QtWidgets import QHBoxLayout, QMenu, QPushButton, QSizePolicy, QToolButton
from .patch_strip import (MENU_BUTTON_QSS, STEP1_INLINE_PATCH_BUTTONS,
                          STEP1_PATCH_BTN_H, STEP1_PATCH_BTN_SPACING,
                          STEP1_PATCH_BTN_W, _StripHolder, step1_patch_menu_width)


class RoiButton(QPushButton):
    def mouseReleaseEvent(button, event):
        if event.button() in (Qt.LeftButton, Qt.RightButton) and not button.rect().contains(event.position().toPoint()):
            button.setDown(False)
            button._double = False
            return
        if event.button() == Qt.LeftButton:
            button.setDown(False)
            if not getattr(button, "_double", False):
                button.strip.clicked.emit(button._index, bool(event.modifiers() & Qt.ShiftModifier))
            button._double = False
            return
        if event.button() == Qt.RightButton:
            index = button._index
            menu = QMenu(button)
            menu.setAttribute(Qt.WA_DeleteOnClose)
            menu.addAction("Show" if not button.strip._enabled[index] else "Hide",
                           lambda: button.strip.visibility_changed.emit(index, not button.strip._enabled[index]))
            button.strip._context_menu = menu
            menu.popup(event.globalPosition().toPoint())
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(button, event):
        if event.button() == Qt.LeftButton:
            button._double = True
            button.strip.double_clicked.emit(button._index)
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(button, event):
        event.accept()



class RoiStrip(_StripHolder):
    chosen = Signal(int)
    clicked = Signal(int, bool)
    double_clicked = Signal(int)
    visibility_changed = Signal(int, bool)

    def __init__(self, parent=None, apply_button=False):
        super().__init__(self)
        self.setParent(parent)
        self.menu_button = QToolButton()
        self.menu_button.setText("ROI")
        self.menu_button.setPopupMode(QToolButton.InstantPopup)
        self.menu_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        self.menu_button.setFixedHeight(STEP1_PATCH_BTN_H)
        self.menu_button.setProperty("ds", "ghost")
        self.menu_button.setStyleSheet(MENU_BUTTON_QSS)
        strip = self
        class RoiMenu(QMenu):
            def mouseReleaseEvent(menu, event):
                action = menu.actionAt(event.position().toPoint())
                if action in strip.menu_actions:
                    index = strip.menu_actions.index(action)
                    if event.button() == Qt.RightButton:
                        menu.hide()
                        context = QMenu(strip)
                        context.setAttribute(Qt.WA_DeleteOnClose)
                        context.addAction("Show" if not strip._enabled[index] else "Hide",
                                          lambda: strip.visibility_changed.emit(index, not strip._enabled[index]))
                        context.popup(event.globalPosition().toPoint())
                        strip._context_menu = context
                        return
                    if event.button() == Qt.LeftButton:
                        menu.hide()
                        strip.clicked.emit(index, bool(event.modifiers() & Qt.ShiftModifier))
                        return
                super().mouseReleaseEvent(event)
        self.menu = RoiMenu(self.menu_button)
        self.menu.setMinimumWidth(step1_patch_menu_width())
        self.menu_button.setMenu(self.menu)
        self.menu_actions, self.buttons = [], []
        self._enabled = []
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
        from .theme import current_name
        strip = self
        while len(self.buttons) > min(len(rois), STEP1_INLINE_PATCH_BUTTONS):
            button = self.buttons.pop()
            self.container.removeWidget(button)
            button.hide()
            button.deleteLater()
        self.menu.clear()
        self.menu_actions.clear()
        self._enabled = list(enabled)
        active = {active} if isinstance(active, int) else set(active)
        self.menu.setMinimumWidth(step1_patch_menu_width())
        self.menu_button.setEnabled(bool(rois))
        self.menu_button.setText("ROI" if rois else "Full slide")
        minimum = self.menu_button.sizeHint().width()
        if self.apply_button is not None:
            minimum += self.apply_button.sizeHint().width() + STEP1_PATCH_BTN_SPACING
        self.setMinimumWidth(minimum)
        self.menu_button.setToolTip(f"{len(rois)} ROI{'s' if len(rois) != 1 else ''} — click to choose" if rois else "No ROIs yet")
        for i, roi in enumerate(rois):
            name = str(roi.get('name') or f'ROI {i + 1}')
            state = "Hidden" if not enabled[i] else "Active" if i in active else "Shown"
            action = self.menu.addAction(f"R{i + 1}  {name}    {state}")
            action.triggered.connect(lambda _checked=False, idx=i: (strip.clicked.emit(idx, False), strip.chosen.emit(idx)))
            self.menu_actions.append(action)
            if i < STEP1_INLINE_PATCH_BUTTONS:
                if i < len(self.buttons):
                    button = self.buttons[i]
                else:
                    button = RoiButton(f"R{i + 1}")
                    button.strip = self
                    button.clicked.connect(lambda _checked=False, b=button: (strip.clicked.emit(b._index, False), strip.chosen.emit(b._index)))
                    self.container.addWidget(button)
                    self.buttons.append(button)
                button._index = i
                button.setFixedSize(STEP1_PATCH_BTN_W, STEP1_PATCH_BTN_H)
                button.setToolTip(name)
                color = roi.get('color') or '#61afef'
                if state == "Hidden":
                    qss = "background:transparent;color:#888;border:1px dashed #888;border-radius:3px;font-size:10px;font-weight:bold;text-decoration:line-through;"
                else:
                    border = ("#ffffff" if current_name() == "dark" else "#111111") if state == "Active" else color
                    qss = f"background:{color};color:#111;border:{2 if state == 'Active' else 1}px solid {border};border-radius:3px;font-size:10px;font-weight:bold;"
                button.setStyleSheet("QPushButton{" + qss + "}")
        self._fit_buttons(self.width())
