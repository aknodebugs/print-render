"""Seite „Eigene Ansicht“: Teil in einer physikalisch berechneten Lage wie in CAD betrachten,
Kamera und Drehung auf dem Tisch wählen, Probebild in Cycles rendern, Ansicht am Auftrag speichern."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QComboBox, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QProgressBar,
                               QPushButton, QVBoxLayout, QWidget)

from . import core
from .viewer3d import Viewer3D

POSE_DIR = core.DATA / "lagen"
PROBE_DIR = core.DATA / "probebild"
LIVE = core.DATA / "live_eigen.png"        # Live-Bild der Seite (getrennt vom Live-Bild der Warteschlange)


def _key(job: core.Job) -> str:
    # Filament/Material/Druckrichtung ändern die Bahnen und damit die Liegelage -> eigener Eintrag
    s = job.settings
    # "v3": Vorschau zeigt die Modellform (alte Vorschauen werden neu berechnet)
    extra = json.dumps([s.get("filament"), s.get("material"), s.get("print_rot"), "v3",
                        *([s["explode_seed"]] if s.get("explode_seed") not in (None, 5) else [])], sort_keys=True)
    return hashlib.md5(((job.content or job.source) + extra).encode("utf-8")).hexdigest()[:12]


class CustomViewPage(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.proc: QProcess | None = None
        self.meta: dict | None = None
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        left = QVBoxLayout()
        self.view = Viewer3D()
        self.view.message = "Auftrag wählen und „Lagen berechnen“ klicken"
        left.addWidget(self.view, 3)
        hint = QLabel("Linke Maustaste ziehen: Kamera kreisen  ·  rechte oder mittlere Maustaste: Ausschnitt "
                      "verschieben  ·  Umschalt + links (oder ⟲ ⟳): Teil auf dem Tisch drehen  ·  Mausrad: näher / weiter. Das Teil liegt immer so, wie es "
                      "die Physik berechnet hat – es kann nicht schweben oder im Tisch stecken.")
        hint.setWordWrap(True)
        hint.setObjectName("pagesub")
        left.addWidget(hint)
        self.probe = QLabel("Noch kein Probebild")
        self.probe.setAlignment(Qt.AlignCenter)
        self.probe.setMinimumHeight(160)
        self.probe.setStyleSheet("background:#111;border-radius:8px;color:#888")
        left.addWidget(self.probe, 2)
        self.prog = QProgressBar()
        self.prog.setRange(0, 100)
        self.prog.setFixedHeight(10)
        self.prog.setTextVisible(False)
        self.prog.hide()
        left.addWidget(self.prog)
        self.prog_text = QLabel("")
        self.prog_text.setObjectName("muted")
        self.prog_text.hide()
        left.addWidget(self.prog_text)
        self._live_timer = QTimer(self, interval=700)
        self._live_timer.timeout.connect(self._poll_live)
        self._live_mtime = 0.0
        root.addLayout(left, 1)

        side = QVBoxLayout()
        side.setSpacing(8)
        side.addWidget(QLabel("Auftrag"))
        self.job_box = QComboBox()
        self.job_box.currentIndexChanged.connect(self._job_changed)
        side.addWidget(self.job_box)
        self.b_poses = QPushButton("Lagen berechnen")
        self.b_poses.clicked.connect(self._export)
        side.addWidget(self.b_poses)
        side.addWidget(QLabel("Lage auf dem Tisch"))
        self.layout_box = QComboBox()
        self.layout_box.currentIndexChanged.connect(self._layout_changed)
        side.addWidget(self.layout_box)
        side.addWidget(QLabel("Bildformat"))
        self.fmt_box = QComboBox()
        self.fmt_box.addItems(["16:9", "9:16"])
        self.fmt_box.currentTextChanged.connect(lambda t: self.view.set_params(fmt=t))
        side.addWidget(self.fmt_box)
        b_reset = QPushButton("Ansicht zurücksetzen")
        b_reset.clicked.connect(lambda: self.view.set_params(az=-35.0, el=20.0, yaw=0.0, zoom=1.0,
                                                             pan_x=0.0, pan_y=0.0))
        side.addWidget(b_reset)
        self.b_probe = QPushButton("Probebild (schnell, Vorschau)")
        self.b_probe.clicked.connect(self._probe)
        side.addWidget(self.b_probe)
        self.b_render = QPushButton("Bild rendern (4K, fertig)")
        self.b_render.setObjectName("primary")
        self.b_render.setToolTip("Genau diese Ansicht sofort als fertiges Bild in den Ausgabeordner rendern")
        self.b_render.clicked.connect(lambda: self._render_now())
        side.addWidget(self.b_render)
        self.b_video = QPushButton("Video rendern (4K, ab dieser Ansicht)")
        self.b_video.setObjectName("primary")
        self.b_video.setToolTip("Kamerafahrt, die genau in dieser Perspektive beginnt, nach beiden Seiten "
                                "schwenkt und dorthin zurückkehrt (dauert deutlich länger als ein Bild)")
        self.b_video.clicked.connect(lambda: self._render_now(video=True))
        side.addWidget(self.b_video)
        self.b_save = QPushButton("Ansicht am Auftrag speichern")
        self.b_save.clicked.connect(self._save)
        side.addWidget(self.b_save)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        side.addWidget(self.status)
        side.addSpacing(10)
        side.addWidget(QLabel("Gespeicherte Ansichten (werden mitgerendert)"))
        self.saved = QListWidget()
        self.saved.itemDoubleClicked.connect(self._load_saved)
        side.addWidget(self.saved, 1)
        b_del = QPushButton("Ansicht entfernen")
        b_del.clicked.connect(self._delete_saved)
        side.addWidget(b_del)
        holder = QWidget()
        holder.setLayout(side)
        holder.setFixedWidth(300)
        root.addWidget(holder)
        self._busy(False)

    # ------------------------------------------------------------------ Aufträge
    def refresh_jobs(self):
        cur = self.job()
        with self.win.store.lock:
            jobs = list(self.win.store.jobs)
        self.job_box.blockSignals(True)
        self.job_box.clear()
        for j in reversed(jobs):
            self.job_box.addItem(j.name, j.id)
        if cur:
            i = self.job_box.findData(cur.id)
            if i >= 0:
                self.job_box.setCurrentIndex(i)
        self.job_box.blockSignals(False)
        if self.job() is not cur:
            self._job_changed()

    def job(self) -> core.Job | None:
        jid = self.job_box.currentData()
        with self.win.store.lock:
            return next((j for j in self.win.store.jobs if j.id == jid), None)

    def select_job(self, job: core.Job):
        self.refresh_jobs()
        i = self.job_box.findData(job.id)
        if i >= 0:
            self.job_box.setCurrentIndex(i)

    def _job_changed(self, *_):
        self.meta = None
        self.layout_box.clear()
        self._fill_saved()
        j = self.job()
        if not j:
            return
        d = POSE_DIR / _key(j)
        if (d / "poses.json").is_file():
            self._load_poses(d)
        else:
            self.view.verts = None
            self.view.message = "„Lagen berechnen“ klicken (dauert je nach Teil 10 s bis einige Minuten)"
            self.view.update()

    # ------------------------------------------------------------------ Lagen
    def _run(self, args: list[str], done):
        self.proc = QProcess(self)
        self.proc.setProgram(args[0])
        self.proc.setArguments(args[1:])
        self.proc.setWorkingDirectory(str(core.ROOT))
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        for k, v in (("PRINTRENDER_LIVE", str(LIVE)), ("PRINTRENDER_LIVE_TILE", "512"),
                     ("PRINTRENDER_LIVE_EVERY", "1.2"), ("PYTHONUNBUFFERED", "1"), ("PYTHONIOENCODING", "utf-8")):
            env.insert(k, v)
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda code, _s: (self._busy(False), self._live_stop(), done(code)))
        self._busy(True)
        for f in [LIVE.with_name(LIVE.name + ".json")] + list(LIVE.parent.glob(LIVE.stem + ".*" + LIVE.suffix)):
            f.unlink(missing_ok=True)
        self._live_mtime = 0.0
        self._t_start = __import__("time").time()
        self.proc.start()
        self._live_timer.start()

    def _read(self):
        txt = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in txt.splitlines():
            if line.startswith("Schritt:"):
                t, _, p = line[8:].partition("|")
                self.status.setText(t.strip() + (f"  ({float(p):.0f} %)" if p.strip() else ""))

    # ------------------------------------------------------------------ Live-Bild + Fortschritt
    def _poll_live(self):
        import time as _t
        info = None
        try:
            info = json.loads(LIVE.with_name(LIVE.name + ".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
        if info:
            pct = int(info.get("percent", 0))
            el = float(info.get("elapsed", 0.0))
            self.prog.show()
            self.prog_text.show()
            self.prog.setValue(pct)
            if info.get("state") == "startet" or pct == 0:
                txt = f"Cycles baut die Szene auf und lädt Texturen …  ({el:.0f} s)"
            else:
                left = el * (100 - pct) / pct if pct >= 3 else None
                txt = (f"{info.get('name', '')}  ·  {pct} % der Kacheln fertig  ·  {el:.0f} s"
                       + (f"  ·  noch ca. {left:.0f} s" if left is not None else ""))
            self.prog_text.setText(txt)
        li = core.live_image(LIVE, info)
        try:
            m = li.stat().st_mtime if li else 0.0
        except OSError:
            m = 0.0
        if m and m != self._live_mtime:
            self._live_mtime = m
            pm = QPixmap(str(li))
            if not pm.isNull():
                self.probe.setPixmap(pm.scaled(self.probe.width(), self.probe.height(), Qt.KeepAspectRatio,
                                               Qt.SmoothTransformation))
        if not info:
            self.prog_text.show()
            self.prog_text.setText(f"Vorbereitung (Szene laden, ggf. slicen) …  "
                                   f"{_t.time() - getattr(self, '_t_start', _t.time()):.0f} s")

    def _live_stop(self):
        self._live_timer.stop()
        self.prog.hide()
        self.prog_text.hide()

    def _busy(self, on: bool):
        for b in (self.b_poses, self.b_probe, self.b_save, self.b_render, self.b_video):
            b.setEnabled(not on)
        if on:
            self.status.setText("Blender startet …")

    def _cmd(self, job: core.Job, **settings) -> list[str]:
        j = core.Job(job.source, dict(job.settings, **settings))
        cfg = self.win.runner.effective(self.win.cfg)
        cmd = core.render_command(cfg, j, self.win.runner.resolve_source(job, cfg) or job.source)
        cmd.remove("--skip-existing")
        return cmd

    def _export(self):
        j = self.job()
        if not j:
            return
        d = POSE_DIR / _key(j)
        shutil.rmtree(d, ignore_errors=True)
        cmd = self._cmd(j, layouts="all", video=False, custom_views=[]) + ["--export-poses", str(d)]
        self._run(cmd, lambda code: self._load_poses(d) if code == 0 else
                  self.status.setText("Lagen konnten nicht berechnet werden (Details im Protokoll)."))
        core.log(f"Eigene Ansicht: Lagen berechnen für {j.name}")

    def _load_poses(self, d: Path):
        try:
            self.meta = json.loads((d / "poses.json").read_text(encoding="utf-8"))
        except Exception:
            self.status.setText("Lagen fehlen – bitte neu berechnen.")
            return
        self.pose_dir = d
        self.view.set_params(lens=self.meta["lens_mm"], margin=self.meta["frame_margin"],
                             shift=self.meta["frame_shift"], real=self.meta.get("real_camera", False))
        self.layout_box.blockSignals(True)
        self.layout_box.clear()
        for L in self.meta["layouts"]:
            self.layout_box.addItem(L["label"], L["key"])
        self.layout_box.blockSignals(False)
        self.status.setText(f"{len(self.meta['layouts'])} Lagen verfügbar.")
        self._layout_changed()

    def _layout_changed(self, *_):
        key = self.layout_box.currentData()
        if not key or not self.meta:
            return
        z = np.load(self.pose_dir / f"{key}.npz")
        self.view.set_mesh(z["verts"], z["faces"])

    # ------------------------------------------------------------------ Ansicht
    def current(self, name: str) -> dict:
        v = self.view
        return {"name": name, "layout": self.layout_box.currentData(), "yaw": round(v.yaw, 1),
                "azimuth": round(v.az, 1), "elevation": round(v.el, 1), "zoom": round(v.zoom, 3),
                "pan_x": round(v.pan_x, 4), "pan_y": round(v.pan_y, 4)}

    def _probe(self):
        j = self.job()
        if not j or not self.layout_box.currentData():
            self.status.setText("Erst Auftrag wählen und Lagen berechnen.")
            return
        d = PROBE_DIR
        shutil.rmtree(d, ignore_errors=True)
        cv = self.current("probe")
        cmd = self._cmd(j, custom_views=[cv], quality="preview", format=self.fmt_box.currentText(), video=False)
        cmd += ["--only-custom", "--image-dir", str(d), "--samples", "128"]
        self._run(cmd, lambda code: self._show_probe(d / f"{cv['layout']}_probe"
                                                     f"{'' if self.fmt_box.currentText() == '16:9' else '_9x16'}.png",
                                                     code))

    def _render_now(self, video: bool = False):
        """Diese Ansicht als fertiges 4K-Bild oder als Kamerafahrt ab dieser Ansicht: als eigener Auftrag
        mit Vorrang über die Warteschlange (Fortschritt und Live-Bild auf der Übersicht)."""
        j = self.job()
        if not j or not self.layout_box.currentData():
            self.status.setText("Erst Auftrag wählen und Lagen berechnen.")
            return
        import time as _t
        name = ("video_" if video else "bild_") + _t.strftime("%Y%m%d_%H%M%S")
        st = dict(j.settings, what="ansichtvideo" if video else "ansicht", custom_views=[self.current(name)],
                  format=self.fmt_box.currentText(), quality="final")
        new = self.win.store.add(j.source, st)
        new.message = ("Video" if video else "Bild") + " aus „Eigene Ansicht“"
        self.win.runner.prioritize([new])
        core.log(f"{'Video' if video else 'Bild'} rendern (eigene Ansicht): {j.name} -> {name} – "
                 f"über die Warteschlange, sofort")
        self.status.setText(f"{name} wird gerendert – Fortschritt auf der Übersicht.")
        self.win._refresh()
        self.win._goto(0)

    def mouseDoubleClickEvent(self, e):
        f = getattr(self, "_last_image", None)
        if f and f.is_file() and self.probe.geometry().contains(e.position().toPoint()):
            import os
            os.startfile(str(f))

    def _show_probe(self, f: Path, code: int):
        if code != 0 or not f.is_file():
            self.status.setText("Probebild fehlgeschlagen (Details im Protokoll).")
            return
        pm = QPixmap(str(f))
        self.probe.setPixmap(pm.scaled(self.probe.width(), self.probe.height(), Qt.KeepAspectRatio,
                                       Qt.SmoothTransformation))
        self.status.setText("Probebild fertig – so sieht die Ansicht im echten Render aus.")

    def _views(self, j) -> list[dict]:
        return list(j.settings.get("custom_views") or [])

    def _save(self):
        j = self.job()
        if not j or not self.layout_box.currentData():
            return
        views = self._views(j)
        used = {v["name"] for v in views}
        n = 1
        while f"eigene_{n}" in used:
            n += 1
        views.append(self.current(f"eigene_{n}"))
        with self.win.store.lock:
            j.settings["custom_views"] = views
            if j.state in ("fertig", "fehler", "abgebrochen", "übersprungen"):
                j.state = "wartend"            # vorhandene Bilder werden übersprungen, nur die neue Ansicht kommt dazu
                j.message = "eigene Ansicht hinzugefügt"
            self.win.store.save()
        self._fill_saved()
        self.status.setText(f"Gespeichert als „eigene_{n}“ – wird beim nächsten Durchlauf dieses Auftrags gerendert.")

    def _fill_saved(self):
        self.saved.clear()
        j = self.job()
        if not j:
            return
        for v in self._views(j):
            it = QListWidgetItem(f"{v['name']}  ·  {v['layout']}  ·  {v['azimuth']:+.0f}°/{v['elevation']:.0f}°  "
                                 f"·  Teil {v['yaw']:.0f}°")
            it.setData(Qt.UserRole, v)
            self.saved.addItem(it)

    def _load_saved(self, it):
        v = it.data(Qt.UserRole)
        i = self.layout_box.findData(v["layout"])
        if i >= 0:
            self.layout_box.setCurrentIndex(i)
        self.view.set_params(az=v["azimuth"], el=v["elevation"], yaw=v["yaw"], zoom=v["zoom"],
                             pan_x=v.get("pan_x", 0.0), pan_y=v.get("pan_y", 0.0))

    def _delete_saved(self):
        j, it = self.job(), self.saved.currentItem()
        if not j or not it:
            return
        name = it.data(Qt.UserRole)["name"]
        with self.win.store.lock:
            j.settings["custom_views"] = [v for v in self._views(j) if v["name"] != name]
            self.win.store.save()
        self._fill_saved()
