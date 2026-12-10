"""Übersicht – Arbeitsbereich „Als Nächstes“: Warteschlange anklicken, wählen was gerendert wird,
Perspektive direkt neben der 3D-Vorschau einstellen. Nichts davon steckt in einem Untermenü."""
from __future__ import annotations

import json
import shutil
import time
from html import escape

import numpy as np
from PySide6.QtCore import QEvent, QProcess, Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QListWidget,
                               QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from . import core, theme
from .custom_page import POSE_DIR, _key
from .viewer3d import Viewer3D

VIEW_NAME = "ansicht"          # die auf der Übersicht eingestellte Perspektive (eine je Auftrag)
NEW_SECONDS = 180


class QueuePanel(QFrame):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setObjectName("card")
        self.proc: QProcess | None = None
        self.proc_job: str | None = None
        self.meta: dict | None = None
        self.pose_dir = None
        self._loading = False
        self._ids: list[str] = []
        self._save_timer = QTimer(self, singleShot=True, interval=700)
        self._save_timer.timeout.connect(self._save_view)

        root = QHBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(14)

        # --- links: Warteschlange
        lv = QVBoxLayout()
        t = QLabel("ALS NÄCHSTES")
        t.setObjectName("cardtitle")
        lv.addWidget(t)
        self.list = QListWidget()
        self.list.setMinimumWidth(240)
        self.list.setMaximumWidth(320)
        self.list.currentRowChanged.connect(self._select)
        lv.addWidget(self.list, 1)
        hint = QLabel("Anklicken zum Einstellen")
        hint.setObjectName("muted")
        lv.addWidget(hint)
        root.addLayout(lv)

        # --- Mitte: 3D-Vorschau
        mv = QVBoxLayout()
        self.title = QLabel("")
        self.title.setStyleSheet("font-size: 15px; font-weight: 600;")
        mv.addWidget(self.title)
        self.view = Viewer3D()
        self.view.setMinimumHeight(300)
        self.view.message = "Auftrag links anklicken"
        self.view.changed.connect(self._view_changed)
        mv.addWidget(self.view, 1)
        self.status = QLabel("Ziehen: Kamera kreisen · rechts ziehen: Teil drehen · Mausrad: Abstand · "
                             "Mitte/Strg ziehen: Ausschnitt")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        mv.addWidget(self.status)
        root.addLayout(mv, 1)

        # --- rechts: was rendern + Perspektive
        side = QVBoxLayout()
        side.setSpacing(6)
        side.addWidget(self._label("Was rendern"))
        self.what = QButtonGroup(self)
        g = QGridLayout()
        g.setSpacing(6)
        for i, (k, txt) in enumerate(core.WHAT.items()):
            b = QPushButton(txt)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setProperty("what", k)
            self.what.addButton(b, i)
            g.addWidget(b, i, 0)
        self.what.buttonClicked.connect(self._what_changed)
        side.addLayout(g)
        side.addSpacing(8)
        side.addWidget(self._label("Perspektive"))
        pg = QGridLayout()
        pg.setSpacing(6)
        tools = [("◀", "Kamera nach links", lambda: self._nudge(az=-15)),
                 ("▲", "Kamera höher", lambda: self._nudge(el=6)),
                 ("▶", "Kamera nach rechts", lambda: self._nudge(az=15)),
                 ("⟲", "Teil auf dem Tisch drehen", lambda: self._nudge(yaw=-15)),
                 ("▼", "Kamera tiefer", lambda: self._nudge(el=-6)),
                 ("⟳", "Teil auf dem Tisch drehen", lambda: self._nudge(yaw=15)),
                 ("＋", "näher heran", lambda: self._nudge(zoom=0.88)),
                 ("↺", "Perspektive zurücksetzen", self._reset),
                 ("－", "weiter weg", lambda: self._nudge(zoom=1 / 0.88))]
        for i, (sym, tip, fn) in enumerate(tools):
            b = QPushButton(sym)
            b.setObjectName("tool")
            b.setToolTip(tip)
            b.setAutoRepeat(sym not in "↺")
            b.clicked.connect(fn)
            pg.addWidget(b, i // 3, i % 3)
        side.addLayout(pg)
        side.addSpacing(4)
        side.addWidget(self._label("Lage"))
        self.layout_box = QComboBox()
        self.layout_box.currentIndexChanged.connect(self._layout_changed)
        side.addWidget(self.layout_box)
        side.addWidget(self._label("Format"))
        self.fmt = QComboBox()
        self.fmt.addItems(["16:9", "9:16"])
        self.fmt.currentTextChanged.connect(lambda t: self.view.set_params(fmt=t))
        side.addWidget(self.fmt)
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        side.addWidget(self.note)
        side.addStretch(1)
        sw = QWidget()
        sw.setLayout(side)
        sw.setFixedWidth(250)
        root.addWidget(sw)
        self.view.installEventFilter(self)

    @staticmethod
    def _label(t):
        lb = QLabel(t)
        lb.setStyleSheet(f"color: {theme.MUTED}; font-size: 12px;")
        return lb

    # ------------------------------------------------------------------ Liste
    def update_jobs(self, jobs, current):
        wait = [j for j in jobs if j.state in ("wartend", "pausiert") and j is not current]
        self.setVisible(bool(wait))
        ids = [j.id for j in wait]
        now = time.time()
        if ids != self._ids:
            sel = self.job_id()
            self.list.blockSignals(True)
            self.list.clear()
            for i, j in enumerate(wait, 1):
                it = QListWidgetItem()
                it.setData(Qt.UserRole, j.id)
                self.list.addItem(it)
            self._ids = ids
            row = ids.index(sel) if sel in ids else 0
            self.list.setCurrentRow(row)
            self.list.blockSignals(False)
            if self.job_id() != getattr(self, "_shown", None):
                self._select(self.list.currentRow())
        for i, j in enumerate(wait):
            tags = []
            if j.message == "Vorrang":
                tags.append("Vorrang")
            if now - j.added < NEW_SECONDS:
                tags.append("neu")
            w = core.WHAT[core.render_what(j.settings)]
            txt = f"{i + 1}.  {j.name}\n      {w}" + (f"  ·  {' · '.join(tags)}" if tags else "")
            it = self.list.item(i)
            if it.text() != txt:
                it.setText(txt)
                it.setToolTip(j.source)

    def job_id(self):
        it = self.list.currentItem()
        return it.data(Qt.UserRole) if it else None

    def job(self) -> core.Job | None:
        jid = self.job_id()
        with self.win.store.lock:
            return next((j for j in self.win.store.jobs if j.id == jid), None)

    def _select(self, _row):
        j = self.job()
        self._shown = j.id if j else None
        self.meta = None
        if not j:
            return
        self.title.setText(j.name)
        self._loading = True
        b = next(b for b in self.what.buttons() if b.property("what") == core.render_what(j.settings))
        b.setChecked(True)
        self._loading = False
        self._update_note(j)
        self.layout_box.blockSignals(True)
        self.layout_box.clear()
        self.layout_box.blockSignals(False)
        d = POSE_DIR / _key(j)
        if (d / "poses.json").is_file():
            self._load_poses(d)
        else:
            self.view.verts = None
            self.view.message = "3D-Vorschau wird vorbereitet …"
            self.view.update()
            self._compute(j)

    # ------------------------------------------------------------------ Lagen (Hintergrund)
    def _compute(self, j: core.Job):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            return                          # nach dem laufenden geht es mit dem gewählten weiter
        d = POSE_DIR / _key(j)
        shutil.rmtree(d, ignore_errors=True)
        jj = core.Job(j.source, dict(j.settings, layouts="all", video=False, what="bilder", custom_views=[]))
        cfg = self.win.runner.effective(self.win.cfg)
        cmd = core.render_command(cfg, jj, self.win.runner.resolve_source(j, cfg) or j.source)
        cmd.remove("--skip-existing")
        cmd += ["--export-poses", str(d)]
        self.proc = QProcess(self)
        self.proc.setProgram(cmd[0])
        self.proc.setArguments(cmd[1:])
        self.proc.setWorkingDirectory(str(core.ROOT))
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(lambda code, _s, jid=j.id, d=d: self._computed(jid, d, code))
        self.proc_job = j.id
        core.log(f"Übersicht: 3D-Vorschau vorbereiten für {j.name}")
        self.proc.start()

    def _read(self):
        txt = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in txt.splitlines():
            if line.startswith("Schritt:") and self.proc_job == self.job_id():
                t, _, p = line[8:].partition("|")
                self.view.message = ("3D-Vorschau wird vorbereitet: " + t.strip()
                                     + (f" ({float(p):.0f} %)" if p.strip() else ""))
                self.view.update()

    def _computed(self, jid, d, code):
        self.proc_job = None
        if jid == self.job_id():
            if code == 0 and (d / "poses.json").is_file():
                self._load_poses(d)
            else:
                self.view.message = "3D-Vorschau fehlgeschlagen (Details im Protokoll)"
                self.view.update()
        j = self.job()
        if j and j.id != jid and not (POSE_DIR / _key(j) / "poses.json").is_file():
            self._compute(j)

    def _load_poses(self, d):
        try:
            self.meta = json.loads((d / "poses.json").read_text(encoding="utf-8"))
        except Exception:
            return
        self.pose_dir = d
        self._loading = True
        self.view.set_params(lens=self.meta["lens_mm"], margin=self.meta["frame_margin"],
                             shift=self.meta["frame_shift"])
        self.layout_box.blockSignals(True)
        self.layout_box.clear()
        for L in self.meta["layouts"]:
            self.layout_box.addItem(L["label"], L["key"])
        self.layout_box.blockSignals(False)
        j = self.job()
        v = self._saved(j) if j else None
        if v:
            i = self.layout_box.findData(v["layout"])
            if i >= 0:
                self.layout_box.setCurrentIndex(i)
            self.view.set_params(az=v["azimuth"], el=v["elevation"], yaw=v["yaw"], zoom=v["zoom"],
                                 pan_x=v.get("pan_x", 0.0), pan_y=v.get("pan_y", 0.0))
        else:
            i = self.layout_box.findData((j.settings.get("video_layout") if j else None) or "stable")
            self.layout_box.setCurrentIndex(max(i, 0))
            self.view.set_params(az=-35.0, el=20.0, yaw=0.0, zoom=1.0, pan_x=0.0, pan_y=0.0)
        self._layout_changed()
        self._loading = False

    def _layout_changed(self, *_):
        key = self.layout_box.currentData()
        if not key or not self.pose_dir:
            return
        z = np.load(self.pose_dir / f"{key}.npz")
        self.view.set_mesh(z["verts"], z["faces"])
        self._view_changed()

    # ------------------------------------------------------------------ Einstellen
    def eventFilter(self, obj, e):
        if obj is self.view and e.type() in (QEvent.MouseButtonPress, QEvent.Wheel):
            self._loading = False
        return False

    def _nudge(self, az=0.0, el=0.0, yaw=0.0, zoom=1.0):
        v = self.view
        v.set_params(az=v.az + az, el=v.el + el, yaw=v.yaw + yaw, zoom=v.zoom * zoom)

    def _reset(self):
        self.view.set_params(az=-35.0, el=20.0, yaw=0.0, zoom=1.0, pan_x=0.0, pan_y=0.0)

    def _view_changed(self):
        if not self._loading and self.meta and self.job():
            self._save_timer.start()

    def _saved(self, j) -> dict | None:
        return next((v for v in (j.settings.get("custom_views") or []) if v.get("name") == VIEW_NAME), None)

    def _save_view(self):
        j, key = self.job(), self.layout_box.currentData()
        if not j or not key:
            return
        v = self.view
        cv = {"name": VIEW_NAME, "layout": key, "yaw": round(v.yaw, 1), "azimuth": round(v.az, 1),
              "elevation": round(v.el, 1), "zoom": round(v.zoom, 3), "pan_x": round(v.pan_x, 4),
              "pan_y": round(v.pan_y, 4)}
        with self.win.store.lock:
            others = [x for x in (j.settings.get("custom_views") or []) if x.get("name") != VIEW_NAME]
            j.settings["custom_views"] = others + [cv]
            self.win.store.save()
        self._update_note(j)

    def _what_changed(self, b):
        j = self.job()
        if not j or self._loading:
            return
        k = b.property("what")
        with self.win.store.lock:
            j.settings["what"] = k
            if k in ("alles", "video"):
                j.settings["video"] = True
            if k == "ansicht" and not self._saved(j) and self.layout_box.currentData():
                self._save_view()
            self.win.store.save()
        self._update_note(j)
        self.update_jobs_text()

    def update_jobs_text(self):
        with self.win.store.lock:
            jobs = list(self.win.store.jobs)
        self.update_jobs(jobs, self.win.runner.job)

    def _update_note(self, j):
        w = core.render_what(j.settings)
        has = self._saved(j) is not None
        txt = {"alles": "Alle Fotos und die Kamerafahrt (4K).",
               "bilder": "Alle Fotos, keine Kamerafahrt.",
               "video": "Nur die Kamerafahrt (4K), keine Fotos.",
               "ansicht": "Nur ein Bild – genau so, wie links eingestellt (4K)."}[w]
        if has and w in ("alles", "bilder"):
            txt += " Die eingestellte Perspektive kommt als zusätzliches Bild dazu."
        if w == "ansicht" and not has:
            txt += " Perspektive einstellen, sobald die Vorschau da ist."
        self.note.setText(txt)
