"""Seite „Druckrichtung“: wie das Teil gedruckt (geslict) wird – getrennt davon, wie es später
fotografiert wird. Vorschläge mit Bewertung (Stützmaterial, Auflage, Höhe), frei nachdrehbar."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import QProcess, Qt
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QMessageBox, QPushButton, QVBoxLayout, QWidget)

from . import core
from .viewer3d import Viewer3D

sys.path.insert(0, str(core.ROOT / "addon"))
from printrender.assembly import orientation_score  # noqa: E402

CAND_DIR = core.DATA / "druckrichtung"


def _key(job: core.Job) -> str:
    return hashlib.md5((job.content or job.source).encode("utf-8")).hexdigest()[:12]


def _rot(axis: str, deg: float) -> np.ndarray:
    c, s = np.cos(np.radians(deg)), np.sin(np.radians(deg))
    return {"x": np.array([[1, 0, 0], [0, c, -s], [0, s, c]]),
            "y": np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]),
            "z": np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])}[axis]


class PrintDirectionPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.proc = None
        self.meta = None
        self.mesh = None             # (verts m, faces) in Ausgangslage (CAD)
        self.R = np.eye(3)
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        left = QVBoxLayout()
        self.view = Viewer3D()
        self.view.message = "Auftrag wählen und „Druckrichtungen berechnen“ klicken"
        self.view.set_params(az=-35.0, el=28.0, zoom=1.0, shift=0.0, margin=1.25)
        left.addWidget(self.view, 1)
        hint = QLabel("So liegt das Teil auf der Druckplatte. Das bestimmt Schichtlinien, Stützmaterial und "
                      "Festigkeit – nicht, wie es auf den Fotos liegt (das regeln die Anordnungen bzw. "
                      "„Eigene Ansicht“). Linke Maustaste: Ansicht drehen, rechte oder mittlere Maustaste: "
                      "verschieben, Mausrad: Zoom.")
        hint.setWordWrap(True)
        hint.setObjectName("pagesub")
        left.addWidget(hint)
        root.addLayout(left, 1)

        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(QLabel("Auftrag"))
        self.job_box = QComboBox()
        self.job_box.currentIndexChanged.connect(self._job_changed)
        side.addWidget(self.job_box)
        self.b_calc = QPushButton("Druckrichtungen berechnen")
        self.b_calc.clicked.connect(self._calc)
        side.addWidget(self.b_calc)
        self.part_lbl = QLabel("Teil")
        side.addWidget(self.part_lbl)
        self.part_box = QComboBox()
        self.part_box.currentIndexChanged.connect(self._part_changed)
        side.addWidget(self.part_box)
        side.addWidget(QLabel("Vorschläge"))
        self.cands = QListWidget()
        self.cands.setMinimumHeight(150)
        self.cands.setWordWrap(True)
        self.cands.currentRowChanged.connect(self._cand_changed)
        side.addWidget(self.cands, 1)
        side.addWidget(QLabel("Selbst nachdrehen"))
        g = QGridLayout()
        for i, ax in enumerate("xyz"):
            for j, d in enumerate((-90, 90)):
                b = QPushButton(f"{ax.upper()} {d:+d}°")
                b.clicked.connect(lambda _=False, a=ax, dd=d: self._turn(a, dd))
                g.addWidget(b, i, j)
        self.free_ax = QComboBox()
        self.free_ax.addItems(["X", "Y"])
        self.free_deg = QDoubleSpinBox()
        self.free_deg.setRange(-180, 180)
        self.free_deg.setSuffix(" °")
        self.free_deg.setValue(45)
        b_free = QPushButton("neigen")
        b_free.clicked.connect(lambda: self._turn(self.free_ax.currentText().lower(), self.free_deg.value()))
        g.addWidget(self.free_ax, 3, 0)
        g.addWidget(self.free_deg, 3, 1)
        g.addWidget(b_free, 4, 0, 1, 2)
        side.addLayout(g)
        self.score = QLabel("")
        self.score.setWordWrap(True)
        side.addWidget(self.score)
        self.b_apply = QPushButton("Diese Druckrichtung verwenden")
        self.b_apply.setObjectName("primary")
        self.b_apply.clicked.connect(self._apply)
        side.addWidget(self.b_apply)
        self.b_auto = QPushButton("Automatisch wählen lassen")
        self.b_auto.clicked.connect(self._auto)
        side.addWidget(self.b_auto)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        side.addWidget(self.status)
        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(320)
        root.addWidget(holder)

    # ------------------------------------------------------------------ Aufträge
    extra_job = None          # Datei aus "Schnell ansehen" (noch nicht in der Warteschlange)

    def job(self):
        jid = self.job_box.currentData()
        if self.extra_job is not None and self.extra_job.id == jid:
            return self.extra_job
        with self.win.store.lock:
            return next((j for j in self.win.store.jobs if j.id == jid), None)

    def refresh_jobs(self, select=None):
        cur = select or self.job()
        with self.win.store.lock:
            jobs = [j for j in self.win.store.jobs]
        self.job_box.blockSignals(True)
        self.job_box.clear()
        if self.extra_job is not None:
            self.job_box.addItem(f"{self.extra_job.name}  (Schnell ansehen)", self.extra_job.id)
        for j in reversed(jobs):
            self.job_box.addItem(j.name, j.id)
        if cur:
            i = self.job_box.findData(cur.id)
            if i >= 0:
                self.job_box.setCurrentIndex(i)
        self.job_box.blockSignals(False)
        self._job_changed()

    def _job_changed(self, *_):
        self.meta, self.mesh = None, None
        self.part_box.clear()
        self.cands.clear()
        j = self.job()
        if not j:
            return
        d = CAND_DIR / _key(j)
        if (d / "candidates.json").is_file():
            self._load(d)
        else:
            self.view.verts = None
            self.view.message = "„Druckrichtungen berechnen“ klicken (wenige Sekunden)"
            self.view.update()
        self._show_status()

    def _show_status(self):
        j = self.job()
        if not j:
            return
        rots = j.settings.get("print_rot") or {}
        self.status.setText("Aktuell: selbst gewählte Druckrichtung." if rots else
                            "Aktuell: automatisch (wenig Stützmaterial, gute Auflage).")

    # ------------------------------------------------------------------ berechnen
    def _calc(self):
        j = self.job()
        if not j:
            return
        d = CAND_DIR / _key(j)
        shutil.rmtree(d, ignore_errors=True)
        cfg = self.win.runner.effective(self.win.cfg)
        src = self.win.runner.resolve_source(j, cfg) or j.source
        self.proc = QProcess(self)
        self.proc.setProgram(sys.executable)
        self.proc.setArguments([str(core.RENDER_PY), "--input", src, "--output", cfg["output"],
                                "--orient-candidates", str(d)])
        self.proc.setWorkingDirectory(str(core.ROOT))
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.finished.connect(lambda code, _s: self._done(d, code))
        self.b_calc.setEnabled(False)
        self.status.setText("Berechne Druckrichtungen …")
        self.proc.start()

    def _done(self, d: Path, code: int):
        self.b_calc.setEnabled(True)
        if code != 0 or not (d / "candidates.json").is_file():
            out = bytes(self.proc.readAll()).decode("utf-8", "replace")
            core.log(f"Druckrichtung: Berechnung fehlgeschlagen: {out[-500:]}")
            self.status.setText("Berechnung fehlgeschlagen (Details im Protokoll).")
            return
        self._load(d)
        self._show_status()

    def _load(self, d: Path):
        self.dir = d
        self.meta = json.loads((d / "candidates.json").read_text(encoding="utf-8"))
        if self.meta.get("fixed"):
            self.view.verts = None
            self.view.message = "Die Datei ist schon geslict – die Druckrichtung ist darin festgelegt."
            self.view.update()
            return
        self.part_box.blockSignals(True)
        self.part_box.clear()
        for p in self.meta["parts"]:
            self.part_box.addItem(p["label"], p["name"])
        self.part_box.blockSignals(False)
        many = len(self.meta["parts"]) > 1
        self.part_lbl.setVisible(many)
        self.part_box.setVisible(many)
        self._part_changed()

    def _part(self):
        if not self.meta or self.meta.get("fixed"):
            return None
        return self.meta["parts"][max(0, self.part_box.currentIndex())]

    def _part_changed(self, *_):
        p = self._part()
        if not p:
            return
        z = np.load(self.dir / p["mesh"])
        self.mesh = (z["verts"].astype(np.float64), z["faces"])
        self.cands.blockSignals(True)
        self.cands.clear()
        for i, c in enumerate(p["candidates"]):
            tag = "★ empfohlen (automatisch)" if c["auto"] else ("wie im CAD" if c["cad"] else f"Vorschlag {i + 1}")
            it = QListWidgetItem(f"{tag}\nSupport ~{c['overhang_cm2']:.0f} cm² · Auflage "
                                 f"{c['contact_cm2']:.0f} cm² · {c['height_mm']:.0f} mm hoch")
            self.cands.addItem(it)
        self.cands.blockSignals(False)
        chosen = (self.job().settings.get("print_rot") or {}).get(p["name"]) if self.job() else None
        if chosen is not None:
            self.R = np.array(chosen, float)
            self.cands.setCurrentRow(-1)
            self._show()
        else:
            self.cands.setCurrentRow(0)

    def _cand_changed(self, row):
        p = self._part()
        if p and 0 <= row < len(p["candidates"]):
            self.R = np.array(p["candidates"][row]["rot"], float)
            self._show()

    def _turn(self, axis, deg):
        if self.mesh is None:
            return
        self.R = _rot(axis, deg) @ self.R
        self.cands.blockSignals(True)
        self.cands.setCurrentRow(-1)
        self.cands.blockSignals(False)
        self._show()

    def _show(self):
        v, f = self.mesh
        w = v @ self.R.T
        lo, hi = w.min(0), w.max(0)
        w = w - np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]])
        self.view.set_mesh(w.astype(np.float32), f)
        sc = orientation_score((v * 1000.0)[f].reshape(-1, 3), self.R)
        self.score.setText(f"Diese Lage: Support ~{sc['overhang'] / 100:.0f} cm², Auflage "
                           f"{sc['contact'] / 100:.0f} cm², Höhe {sc['height']:.0f} mm")

    # ------------------------------------------------------------------ übernehmen
    def _set_rot(self, value):
        j, p = self.job(), self._part()
        if not j or not p:
            return
        old = dict(j.settings.get("print_rot") or {})
        rots = dict(old)
        if value is None:
            rots.pop(p["name"], None)
        else:
            rots[p["name"]] = np.round(value, 9).tolist()
        if rots == old:
            self.status.setText("Keine Änderung.")
            return
        if j is self.extra_job:                       # nur angesehen, noch kein Auftrag: nichts zu archivieren
            if rots:
                j.settings["print_rot"] = rots
            else:
                j.settings.pop("print_rot", None)
            self._editors_reload(j)
            self._show_status()
            self.status.setText(self.status.text() + " Zurück zur Übersicht – die Vorschau wird neu berechnet.")
            return
        out = core.output_dir_for(self.win.cfg, j)
        imgs = [x for x in out.rglob("*") if x.suffix.lower() in (".png", ".mp4")] if out.is_dir() else []
        if imgs:
            r = QMessageBox.question(self, "Druckrichtung ändern",
                                     f"Für diesen Auftrag gibt es schon {len(imgs)} Bilder/Videos in der alten "
                                     "Druckrichtung. Sie werden in einen Unterordner „alt_…“ verschoben und "
                                     "neu gerendert. Fortfahren?")
            if r != QMessageBox.Yes:
                return
            arch = out / f"alt_{time.strftime('%Y%m%d_%H%M')}"
            for x in imgs:
                if "alt_" in str(x.relative_to(out)).split("\\")[0].split("/")[0]:
                    continue
                dst = arch / x.relative_to(out)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(x), str(dst))
        if j is self.win.runner.job:
            self.win.runner.cancel_current()
        with self.win.store.lock:
            if rots:
                j.settings["print_rot"] = rots
            else:
                j.settings.pop("print_rot", None)
            j.state = "wartend"
            j.images = 0
            j.message = "Druckrichtung geändert – wird neu geslict und gerendert"
            self.win.store.save()
        self._show_status()
        self._editors_reload(j)
        self.status.setText(self.status.text() + " Der Auftrag wird neu geslict und gerendert.")

    def _editors_reload(self, j):
        for ed in (getattr(self.win.dashboard, "quick", None), getattr(self.win, "job_editor", None)):
            if ed is not None and ed.job is j:
                ed.reload()

    def _apply(self):
        if self.mesh is not None:
            self._set_rot(self.R)

    def _auto(self):
        self._set_rot(None)
