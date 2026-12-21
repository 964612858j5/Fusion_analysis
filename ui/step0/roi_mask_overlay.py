"""Display-only ROI masks above Step0's CPU and GPU pictures."""

from ...qt import QtCore, QtGui, QtWidgets


class RoiMaskOverlay(QtWidgets.QWidget):
    def __init__(self, view, parent):
        super().__init__(parent)
        self._view = view
        self._rois = []
        self._hidden = []
        self._outside = True
        self._active = True
        self._syncing = False
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        parent.installEventFilter(self)
        for child in parent.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindDirectChildrenOnly):
            if child is not self and not isinstance(child, RoiMaskOverlay):
                child.installEventFilter(self)
        view.graphics.viewport().installEventFilter(self)
        if isinstance(view, QtWidgets.QWidget):
            view.installEventFilter(self)
            view.destroyed.connect(self.dispose)
        view.view_box.sigRangeChanged.connect(self._sync)
        view.view_box.sigResized.connect(self._sync)
        self._sync()
        self.show()
        self.raise_()

    def set_masks(self, rois, hidden, outside):
        self._rois, self._hidden, self._outside = rois, hidden, outside
        self.update()

    def eventFilter(self, watched, event):
        if not self._active:
            return False
        kind = event.type()
        if (watched is self._view and kind == QtCore.QEvent.ParentChange
                and watched.parentWidget() is None):
            self.dispose()
            return False
        if watched is self.parent() and kind == QtCore.QEvent.ChildAdded:
            child = event.child()
            if isinstance(child, QtWidgets.QWidget) and not isinstance(child, RoiMaskOverlay):
                child.installEventFilter(self)
        if kind in (QtCore.QEvent.Resize, QtCore.QEvent.Move, QtCore.QEvent.Show,
                    QtCore.QEvent.ZOrderChange, QtCore.QEvent.ChildAdded):
            self._sync()
        return False

    def _sync(self, *_args):
        if not self._active or self._syncing:
            return
        self._syncing = True
        try:
            box, graphics = self._view.view_box, self._view.graphics
            scene = box.mapRectToScene(box.rect())
            top_left = graphics.mapFromScene(scene.topLeft())
            viewport = graphics.viewport()
            if viewport is not self.parentWidget():
                top_left = viewport.mapTo(self.parentWidget(), top_left)
            rect = QtCore.QRect(top_left.x(), top_left.y(),
                                int(round(scene.width())), int(round(scene.height())))
            if self.geometry() != rect:
                self.setGeometry(rect)
            self.raise_()
            self.update()
        finally:
            self._syncing = False

    def dispose(self, *_args):
        if not self._active:
            return
        self._active = False
        self.hide()
        parent = self.parentWidget()
        if parent is not None:
            parent.removeEventFilter(self)
            for child in parent.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindDirectChildrenOnly):
                child.removeEventFilter(self)
        try:
            self._view.graphics.viewport().removeEventFilter(self)
            if isinstance(self._view, QtWidgets.QWidget):
                self._view.removeEventFilter(self)
            self._view.view_box.sigRangeChanged.disconnect(self._sync)
            self._view.view_box.sigResized.disconnect(self._sync)
        except RuntimeError:
            pass
        self.deleteLater()

    def paintEvent(self, _event):
        if not self._rois:
            return
        box, graphics = self._view.view_box, self._view.graphics
        paths = []
        for roi in self._rois:
            path = QtGui.QPainterPath()
            points = roi.get("polygon_fullres") or []
            if len(points) >= 3:
                polygon = QtGui.QPolygonF()
                for x, y in points:
                    scene = box.mapViewToScene(QtCore.QPointF(float(x), float(y)))
                    point = graphics.mapFromScene(scene)
                    point = graphics.viewport().mapTo(self.parentWidget(), point)
                    polygon.append(QtCore.QPointF(point - self.pos()))
                path.addPolygon(polygon)
                path.closeSubpath()
            paths.append(path)
        mask = QtGui.QPainterPath()
        if not self._outside:
            mask.addRect(QtCore.QRectF(self.rect()))
            union = QtGui.QPainterPath()
            for path in paths:
                union = union.united(path)
            mask = mask.subtracted(union)
        for path, hidden in zip(paths, self._hidden):
            if hidden:
                mask = mask.united(path)
        painter = QtGui.QPainter(self)
        painter.setPen(QtCore.Qt.NoPen)
        painter.setBrush(QtCore.Qt.black)
        painter.drawPath(mask)
