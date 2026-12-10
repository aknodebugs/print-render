"""Filamentauswahl: Bambu-Linie (gruppiert) + Farbe mit Farbfeld, Suche und eigener Farbe.

Wert wie auf der Kommandozeile: "" (aus der Datei), "PLA Matte/Kohlschwarz" oder "PLA Matte/#3A3F47".
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (QColorDialog, QComboBox, QCompleter, QHBoxLayout, QPushButton, QWidget)

FROM_FILE = "aus der Datei (3MF)"
CUSTOM = "Eigene Farbe …"
GROUPS = [("PLA", "PLA"), ("PETG / PET", "PET"), ("ABS / ASA", "AS"), ("PC", "PC"),
          ("PA / PPA / PPS (technisch)", "P"), ("TPU (flexibel)", "TPU"), ("Stütz-Material", "")]


def _group(name: str) -> int:
    n = name.upper()
    if n.startswith("SUPPORT") or n.startswith("PVA"):
        return 6
    if n.startswith("TPU"):
        return 5
    if n.startswith("PLA"):
        return 0
    if n.startswith("PET"):
        return 1
    if n.startswith("ABS") or n.startswith("ASA"):
        return 2
    if n.startswith("PC"):
        return 3
    return 4


def swatch(hexes: list[str], size: int = 18) -> QIcon:
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    if len(hexes) > 1:
        g = QLinearGradient(0, 0, size, size)
        for i, h in enumerate(hexes):
            g.setColorAt(i / (len(hexes) - 1), QColor(h))
        p.setBrush(g)
    else:
        p.setBrush(QColor(hexes[0] if hexes else "#888888"))
    p.setPen(QColor(255, 255, 255, 60))
    p.drawRoundedRect(1, 1, size - 2, size - 2, 4, 4)
    p.end()
    return QIcon(pm)


def _library() -> dict:
    try:
        from printrender.materials import load_library
        return load_library()
    except Exception:
        return {}


class FilamentPicker(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.lib = _library()
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.line = QComboBox()
        self.line.setMinimumWidth(220)
        self.colour = QComboBox()
        self.colour.setMinimumWidth(230)
        self.colour.setEditable(True)               # tippen filtert die Farben
        self.colour.setInsertPolicy(QComboBox.NoInsert)
        self.colour.completer().setFilterMode(Qt.MatchContains)
        self.colour.completer().setCompletionMode(QCompleter.PopupCompletion)
        self.custom = QPushButton("Eigene Farbe …")
        lay.addWidget(self.line, 3)
        lay.addWidget(self.colour, 3)
        lay.addWidget(self.custom, 0)
        self._fill_lines()
        self.line.currentIndexChanged.connect(self._line_changed)
        self.colour.currentIndexChanged.connect(lambda _: self.changed.emit())
        self.custom.clicked.connect(self._pick_custom)
        self._line_changed()

    # ------------------------------------------------------------------ Aufbau
    def _fill_lines(self):
        self.line.addItem(FROM_FILE, None)
        lines = sorted(self.lib.values(), key=lambda l: (_group(l["name"]), l["name"]))
        last = None
        for l in lines:
            g = _group(l["name"])
            if g != last:
                self.line.insertSeparator(self.line.count())
                last = g
            first = l["colours"][0]["hex"] if l["colours"] else []
            self.line.addItem(swatch(first, 14), f"{l['name']}  ({len(l['colours'])} Farben)", l["name"])

    def _line_changed(self):
        name = self.line.currentData()
        self.colour.blockSignals(True)
        self.colour.clear()
        self.colour.setEnabled(name is not None)
        self.custom.setEnabled(name is not None)
        if name is not None:
            line = next(l for l in self.lib.values() if l["name"] == name)
            for c in line["colours"]:
                label = c["name"].get("de") or c["name"].get("en", "")
                extra = " (Verlauf)" if c.get("kind") == "gradient" else " (mehrfarbig)" if c.get("kind") == "multi" else ""
                self.colour.addItem(swatch(c["hex"]), label + extra, label)
        self.colour.blockSignals(False)
        self.changed.emit()

    def _pick_custom(self):
        c = QColorDialog.getColor(QColor("#3A3F47"), self, "Eigene Filamentfarbe")
        if c.isValid():
            h = c.name().upper()
            i = self.colour.findData(h)
            if i < 0:
                self.colour.addItem(swatch([h]), f"Eigene Farbe {h}", h)
                i = self.colour.count() - 1
            self.colour.setCurrentIndex(i)

    # ------------------------------------------------------------------ Wert
    def value(self) -> str:
        name = self.line.currentData()
        if name is None:
            return ""
        col = self.colour.currentData()
        if col is None:                               # frei getippt
            txt = self.colour.currentText().strip()
            col = txt.split(" (")[0] if txt else ""
        return f"{name}/{col}" if col else name

    def set_value(self, v: str):
        v = (v or "").strip()
        if not v:
            self.line.setCurrentIndex(0)
            return
        names = [l["name"] for l in self.lib.values()]
        if v in names:
            line_n, col = v, ""
        else:
            line_n, _, col = v.rpartition("/")
        i = self.line.findData(next((n for n in names if n.lower() == line_n.lower()), line_n))
        if i < 0:
            return
        self.line.setCurrentIndex(i)
        if col:
            j = next((k for k in range(self.colour.count())
                      if str(self.colour.itemData(k)).lower() == col.lower()), -1)
            if j < 0 and col.startswith("#"):
                self.colour.addItem(swatch([col]), f"Eigene Farbe {col.upper()}", col.upper())
                j = self.colour.count() - 1
            if j >= 0:
                self.colour.setCurrentIndex(j)
