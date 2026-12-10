"""Bild in voller Auflösung ansehen: einpassen, Mausrad zoomt, ziehen verschiebt, Doppelklick 100 % / einpassen."""
from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (QDialog, QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout)

from . import theme


class _View(QGraphicsView):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner
        self.setScene(QGraphicsScene(self))
        self.item = QGraphicsPixmapItem()
        self.item.setTransformationMode(Qt.SmoothTransformation)
        self.scene().addItem(self.item)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setBackgroundBrush(QColor(theme.SURFACE))
        self.setFrameShape(QGraphicsView.NoFrame)
        self.fitted = True

    def fit(self):
        self.fitInView(self.item, Qt.KeepAspectRatio)
        self.fitted = True
        self.owner._zoom_label()

    def actual(self):
        self.resetTransform()
        self.fitted = False
        self.owner._zoom_label()

    def wheelEvent(self, e):
        f = 1.2 if e.angleDelta().y() > 0 else 1 / 1.2
        z = self.transform().m11() * f
        if 0.05 < z < 8:
            self.scale(f, f)
            self.fitted = False
            self.owner._zoom_label()

    def mouseDoubleClickEvent(self, e):
        if self.fitted:
            self.actual()
            self.centerOn(self.mapToScene(e.position().toPoint()))
        else:
            self.fit()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.fitted:
            self.fit()


class ImageViewer(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.resize(1500, 900)
        self.path = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.view = _View(self)
        lay.addWidget(self.view, 1)
        bar = QHBoxLayout()
        self.info = QLabel("")
        self.info.setObjectName("muted")
        bar.addWidget(self.info, 1)
        for txt, fn in (("Einpassen", lambda: self.view.fit()), ("100 %", lambda: self.view.actual()),
                        ("Im Ordner zeigen", self._reveal), ("Mit Standardprogramm öffnen", self._open)):
            b = QPushButton(txt)
            b.clicked.connect(fn)
            bar.addWidget(b)
        lay.addLayout(bar)

    def show_image(self, path: str):
        self.path = path
        pm = QPixmap(path)
        self.view.item.setPixmap(pm)
        self.view.scene().setSceneRect(self.view.item.boundingRect())
        self.setWindowTitle(Path(path).name)
        self._size = f"{pm.width()} × {pm.height()} px"
        self.show()
        self.raise_()
        self.view.fit()

    def _zoom_label(self):
        z = self.view.transform().m11()
        self.info.setText(f"{Path(self.path).name}  ·  {getattr(self, '_size', '')}  ·  {z * 100:.0f} %  ·  "
                          "Mausrad: zoomen · ziehen: verschieben · Doppelklick: 100 % / einpassen")

    def _reveal(self):
        if self.path:
            import subprocess
            subprocess.Popen(["explorer", "/select,", os.path.normpath(self.path)])

    def _open(self):
        if self.path:
            os.startfile(self.path)
