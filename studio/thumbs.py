"""Vorschaubilder für die Galerie: im Hintergrund erzeugen und zwischenspeichern.

Die fertigen Bilder sind 4K-PNGs (~10 MB) auf dem NAS – sie im Fenster-Thread zu laden ließ das Studio
beim Öffnen der Galerie sekundenlang hängen."""
from __future__ import annotations

import hashlib
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QImage, QImageReader

from . import core

CACHE = core.DATA / "thumbs"
SIZE = QSize(320, 180)


def cache_file(path: Path) -> Path:
    st = path.stat()
    h = hashlib.md5(f"{path}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8")).hexdigest()[:16]
    return CACHE / f"{h}.jpg"


def load_thumb(path: Path) -> QImage | None:
    """Vorschaubild (aus dem Zwischenspeicher oder neu). Läuft in einem Hintergrund-Thread (QImage ist dafür sicher)."""
    try:
        c = cache_file(path)
    except OSError:
        return None
    if c.is_file():
        img = QImage(str(c))
        if not img.isNull():
            return img
    r = QImageReader(str(path))
    s = r.size()
    if s.isValid():
        r.setScaledSize(s.scaled(SIZE, Qt.KeepAspectRatio))
    img = r.read()
    if img.isNull():
        return None
    try:
        CACHE.mkdir(parents=True, exist_ok=True)
        img.save(str(c), "JPG", 88)
    except OSError:
        pass
    return img


class ThumbLoader(QObject):
    """Lädt Vorschaubilder nacheinander im Hintergrund; `ready(gen, index, QImage)` kommt im Fenster-Thread an."""
    ready = Signal(int, int, QImage)

    def __init__(self):
        super().__init__()
        self.gen = 0

    def start(self, files: list[Path]) -> int:
        self.gen += 1
        gen = self.gen

        def run():
            for i, f in enumerate(files):
                if gen != self.gen:                      # Galerie wurde neu gefüllt: alte Arbeit verwerfen
                    return
                img = load_thumb(f)
                if img is not None and gen == self.gen:
                    self.ready.emit(gen, i, img)

        threading.Thread(target=run, daemon=True).start()
        return gen
