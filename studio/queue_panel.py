"""3D-Ausrichten + „Was rendern“ für einen Auftrag, an zwei Stellen:

* Übersicht (quick=True): „Schnell ansehen & rendern“ – eine hineingezogene Datei ansehen, ausrichten
  und mit einem Klick rendern. Sie kommt erst beim Klick auf „Rendern“ in die Warteschlange.
* Seite „Aufträge“ (quick=False): Einstellungen des in der Tabelle gewählten Auftrags.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
from PySide6.QtCore import QProcess, Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from . import core, theme
from .custom_page import POSE_DIR, _key
from .viewer3d import Viewer3D

VIEW_NAME = "ansicht"          # die hier eingestellte Perspektive (eine je Auftrag)
EXTS = (".step", ".stp", ".stl", ".3mf")


class JobEditor(QFrame):
    def __init__(self, win, quick: bool):
        super().__init__()
        self.win = win
        self.quick = quick
        self.setObjectName("card")
        self.job: core.Job | None = None
        self.proc: QProcess | None = None
        self.proc_job = None
        self.meta: dict | None = None
        self.pose_dir = None
        self._loading = False
        self._save_timer = QTimer(self, singleShot=True, interval=500)
        self._save_timer.timeout.connect(self._save_view)

        root = QHBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(14)

        if quick:
            lv = QVBoxLayout()
            t = QLabel("SCHNELL ANSEHEN & RENDERN")
            t.setObjectName("cardtitle")
            lv.addWidget(t)
            self.file_lbl = QLabel("Eine STEP/STL/3MF-Datei ins Fenster ziehen und „Ansehen & ausrichten“ "
                                   "wählen – oder hier öffnen.")
            self.file_lbl.setWordWrap(True)
            self.file_lbl.setObjectName("muted")
            lv.addWidget(self.file_lbl)
            b_open = QPushButton("Datei öffnen …")
            b_open.clicked.connect(self._open_file)
            lv.addWidget(b_open)
            lv.addStretch(1)
            self.b_now = QPushButton("Jetzt rendern")
            self.b_now.setObjectName("primary")
            self.b_now.setToolTip("Sofort rendern – ein laufender Auftrag wird unterbrochen und läuft danach weiter")
            self.b_now.clicked.connect(lambda: self._submit(now=True))
            lv.addWidget(self.b_now)
            self.b_queue = QPushButton("Als Nächstes einreihen")
            self.b_queue.setToolTip("An die Spitze der Warteschlange, der laufende Auftrag wird noch fertig")
            self.b_queue.clicked.connect(lambda: self._submit(now=False))
            lv.addWidget(self.b_queue)
            lw = QWidget()
            lw.setLayout(lv)
            lw.setFixedWidth(230)
            root.addWidget(lw)

        mv = QVBoxLayout()
        self.title = QLabel("")
        self.title.setStyleSheet("font-size: 15px; font-weight: 600;")
        mv.addWidget(self.title)
        self.view = Viewer3D()
        self.view.setMinimumHeight(300 if quick else 240)
        self.view.message = "Datei hineinziehen" if quick else "Auftrag in der Tabelle anklicken"
        self.view.changed.connect(self._view_changed)
        mv.addWidget(self.view, 1)
        self.status = QLabel("Links ziehen: Kamera kreisen · rechts ziehen: verschieben · Mausrad: Abstand · "
                             "Umschalt + links: Teil drehen")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        mv.addWidget(self.status)
        root.addLayout(mv, 1)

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
            b.setAutoRepeat(sym != "↺")
            b.clicked.connect(fn)
            pg.addWidget(b, i // 3, i % 3)
        side.addLayout(pg)
        side.addSpacing(4)
        side.addWidget(self._label("Lage"))
        self.layout_box = QComboBox()
        self.layout_box.currentIndexChanged.connect(self._layout_changed)
        side.addWidget(self.layout_box)
        self.b_shuffle = QPushButton("Teile neu verteilen (zufällig)")
        self.b_shuffle.setToolTip("Auseinandergebaut: andere Reihenfolge, Drehung und Abstände der Teile – "
                                  "so oft klicken, bis es gefällt. Gilt für Bilder und Video dieses Auftrags.")
        self.b_shuffle.clicked.connect(self._shuffle_exploded)
        self.b_shuffle.setVisible(False)
        side.addWidget(self.b_shuffle)
        side.addWidget(self._label("Format"))
        self.fmt = QComboBox()
        self.fmt.addItems(["16:9", "9:16"])
        self.fmt.currentTextChanged.connect(lambda t: self.view.set_params(fmt=t))
        side.addWidget(self.fmt)
        side.addWidget(self._label("Filament (nur dieser Auftrag)"))
        from .filament import FilamentPicker
        self.filament = FilamentPicker(vertical=True)
        self.filament.setToolTip("Material und Farbe für diesen Auftrag – ändert auch das Slicen (Bambu-Profil)")
        self._fil_timer = QTimer(self, singleShot=True, interval=700)
        self._fil_timer.timeout.connect(self._filament_changed)
        self.filament.changed.connect(lambda: None if self._loading else self._fil_timer.start())
        side.addWidget(self.filament)
        self.b_print = QPushButton("Druckrichtung ändern …")
        self.b_print.setToolTip("Wie das Teil gedruckt wird (Schichtrichtung, Stützen) – öffnet die Seite Druckrichtung")
        self.b_print.clicked.connect(self._open_print_dir)
        side.addWidget(self.b_print)
        side.addSpacing(6)
        self.b_vprev = QPushButton("Video-Vorschau (schnell)")
        self.b_vprev.setToolTip("Die Kamerafahrt klein und grob rendern (960 px, 15 Bilder/s, wenige Samples) – "
                                "gleiche Länge und gleicher Bogen wie das fertige Video, also genau dieselbe "
                                "Geschwindigkeit. Dauert Minuten statt Stunden und öffnet sich danach.")
        self.b_vprev.clicked.connect(self._video_preview)
        side.addWidget(self.b_vprev)
        self.vprev_lbl = QLabel("")
        self.vprev_lbl.setObjectName("muted")
        self.vprev_lbl.setWordWrap(True)
        side.addWidget(self.vprev_lbl)
        self.vproc: QProcess | None = None
        self.note = QLabel("")
        self.note.setWordWrap(True)
        self.note.setObjectName("muted")
        side.addWidget(self.note)
        side.addStretch(1)
        sw = QWidget()
        sw.setLayout(side)
        # Seitenleiste scrollt, statt Knöpfe zusammenzuquetschen, wenn das Fenster niedrig ist
        from PySide6.QtWidgets import QScrollArea
        for b in sw.findChildren(QPushButton):
            b.setMinimumHeight(30)
        for c in sw.findChildren(QComboBox):
            c.setMinimumHeight(30)
        sw.setFixedWidth(250)
        sa = QScrollArea()
        sa.setWidget(sw)
        # Mausrad über Auswahllisten: Leiste scrollen statt die Auswahl zu ändern (erst nach Klick ändern)
        self._wheel_target = sa.verticalScrollBar()
        for c in sw.findChildren(QComboBox):
            c.setFocusPolicy(Qt.StrongFocus)
            c.installEventFilter(self)
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.NoFrame)
        sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sa.setFixedWidth(266)
        sa.setStyleSheet("QScrollArea { background: transparent; } QScrollArea > QWidget > QWidget { background: transparent; }")
        root.addWidget(sa)
        self._enable(False)

    def eventFilter(self, obj, ev):
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication
        if ev.type() == QEvent.Wheel and isinstance(obj, QComboBox) and not obj.view().isVisible():
            QApplication.sendEvent(self._wheel_target, ev)
            return True
        return super().eventFilter(obj, ev)

    @staticmethod
    def _label(t):
        lb = QLabel(t)
        lb.setStyleSheet(f"color: {theme.MUTED}; font-size: 12px;")
        return lb

    def _enable(self, on: bool):
        for b in self.what.buttons():
            b.setEnabled(on)
        self.layout_box.setEnabled(on)
        self.filament.setEnabled(on)
        self.b_print.setEnabled(on)
        self.b_vprev.setEnabled(on or bool(self.vproc))
        if self.quick:
            self.b_now.setEnabled(on)
            self.b_queue.setEnabled(on)

    # ------------------------------------------------------------------ Auftrag
    def open_path(self, path: str):
        """Übersicht: Datei zum Ansehen laden (noch nicht in der Warteschlange)."""
        j = core.Job(str(path), dict(self.win.settings.value()), content=core.fingerprint(str(path)))
        j.settings["what"] = "ansicht"            # schnell ein Bild – genau so wie ausgerichtet
        self.file_lbl.setText("Ausrichten wie gewünscht, dann rendern. Die Datei kommt erst mit "
                              "„Jetzt rendern“ oder „Als Nächstes“ in die Warteschlange.")
        self.set_job(j)

    def _open_file(self):
        f, _ = QFileDialog.getOpenFileName(self, "Datei ansehen und ausrichten", "", "CAD/3MF (*.step *.stp *.stl *.3mf)")
        if f:
            self.open_path(f)

    def set_job(self, j: core.Job | None):
        if j is self.job:
            return
        self.job = j
        self.meta = None
        self.pose_dir = None
        self.layout_box.blockSignals(True)
        self.layout_box.clear()
        self.layout_box.blockSignals(False)
        if not j:
            self.title.setText("")
            self.view.verts = None
            self.view.message = "Auftrag in der Tabelle anklicken"
            self.view.update()
            self._enable(False)
            self.note.setText("")
            return
        self.title.setText(j.name)
        self._enable(True)
        self._loading = True
        self.filament.set_value(j.settings.get("filament") or "")
        w = j.settings.get("what") if self.quick else core.render_what(j.settings)
        b = next(b for b in self.what.buttons() if b.property("what") == (w if w in core.WHAT else "alles"))
        b.setChecked(True)
        self._loading = False
        self._update_note()
        d = POSE_DIR / _key(j)
        if (d / "poses.json").is_file():
            self._load_poses(d)
        else:
            self.view.verts = None
            self.view.message = "3D-Vorschau wird vorbereitet …"
            self.view.update()
            self._compute(j)

    def reload(self):
        """Auftrag neu laden (z. B. nach geänderter Druckrichtung oder Filament: neue Lagen berechnen)."""
        j, self.job = self.job, None
        self.set_job(j)

    def _filament_changed(self):
        j = self.job
        if not j:
            return
        v = self.filament.value()
        if v == (j.settings.get("filament") or ""):
            return
        if v:
            j.settings["filament"] = v
        else:
            j.settings.pop("filament", None)
        j.settings.pop("material", None)             # Filament legt das Material fest
        core.log(f"Filament für {j.name}: {v or 'aus der Datei'}")
        if not self.quick and j.state in ("fertig", "abgebrochen", "fehler", "übersprungen"):
            self.status.setText("Filament geändert – mit „Erneut“ wird der Auftrag damit gerendert.")
        self._store()
        self.reload()

    def _open_print_dir(self):
        j = self.job
        if not j:
            return
        pp = self.win.print_page
        pp.extra_job = None if any(x is j for x in self.win.store.jobs) else j
        self.win._goto(self.win.page_titles.index("Druckrichtung"))
        pp.refresh_jobs(j)

    def _store(self):
        """Änderungen am Auftrag speichern (nur wenn er in der Warteschlange steht)."""
        if not self.quick and self.job is not None:
            self.win.store.save()
            self.win._refresh()

    # ------------------------------------------------------------------ Lagen (Hintergrund)
    def _compute(self, j: core.Job):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            return                          # danach geht es mit dem gewählten weiter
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
        self.proc.finished.connect(lambda code, _s, job=j, d=d: self._computed(job, d, code))
        self.proc_job = j
        core.log(f"3D-Vorschau vorbereiten für {j.name}")
        self.proc.start()

    def _read(self):
        txt = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        self._tail = (getattr(self, "_tail", []) + txt.splitlines())[-40:]   # für das Protokoll bei Fehlern
        for line in txt.splitlines():
            if line.startswith("Schritt:") and self.proc_job is self.job:
                t, _, p = line[8:].partition("|")
                self.view.message = ("3D-Vorschau wird vorbereitet: " + t.strip()
                                     + (f" ({float(p):.0f} %)" if p.strip() else ""))
                self.view.update()

    def _computed(self, job, d, code):
        self.proc_job = None
        self._tail, tail_all = [], getattr(self, "_tail", [])
        if job is self.job:
            if code == 0 and (d / "poses.json").is_file():
                self._load_poses(d)
            else:
                tail = [l for l in tail_all if l.strip()]
                err = next((l for l in reversed(tail) if "FEHLER" in l or "Error" in l), tail[-1] if tail else "")
                core.log(f"3D-Vorschau fehlgeschlagen für {job.name} (Code {code}): " + " | ".join(tail[-12:]))
                self.view.message = "3D-Vorschau fehlgeschlagen: " + (err.strip()[:110] or "siehe Protokoll")
                self.view.update()
        elif self.job and not (POSE_DIR / _key(self.job) / "poses.json").is_file():
            self._compute(self.job)

    def _load_poses(self, d):
        try:
            self.meta = json.loads((d / "poses.json").read_text(encoding="utf-8"))
        except Exception:
            return
        self.pose_dir = d
        self._loading = True
        self.view.set_params(lens=self.meta["lens_mm"], margin=self.meta["frame_margin"],
                             shift=self.meta["frame_shift"], real=self.meta.get("real_camera", False))
        self.layout_box.blockSignals(True)
        self.layout_box.clear()
        for L in self.meta["layouts"]:
            self.layout_box.addItem(L["label"], L["key"])
        self.layout_box.blockSignals(False)
        j = self.job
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
        if self.quick and j and not v:
            self._save_view()                  # Schnell-Render: die Standardansicht gilt sofort

    def _shuffle_exploded(self):
        import random
        j = self.job
        if not j:
            return
        j.settings["explode_seed"] = random.randint(6, 999_999)
        core.log(f"Auseinandergebaut neu verteilt: {j.name} (Variante {j.settings['explode_seed']})")
        self._store()
        self.reload()

    def _layout_changed(self, *_):
        key = self.layout_box.currentData()
        self.b_shuffle.setVisible(key == "exploded")
        if not key or not self.pose_dir:
            return
        z = np.load(self.pose_dir / f"{key}.npz")
        self.view.set_mesh(z["verts"], z["faces"])
        self._view_changed()

    # ------------------------------------------------------------------ Einstellen
    def _nudge(self, az=0.0, el=0.0, yaw=0.0, zoom=1.0):
        v = self.view
        v.set_params(az=v.az + az, el=v.el + el, yaw=v.yaw + yaw, zoom=v.zoom * zoom)

    def _reset(self):
        self.view.set_params(az=-35.0, el=20.0, yaw=0.0, zoom=1.0, pan_x=0.0, pan_y=0.0)

    def _view_changed(self):
        if not self._loading and self.meta and self.job:
            self._save_timer.start()

    @staticmethod
    def _saved(j) -> dict | None:
        return next((v for v in (j.settings.get("custom_views") or []) if v.get("name") == VIEW_NAME), None)

    def _save_view(self):
        j, key = self.job, self.layout_box.currentData()
        if not j or not key:
            return
        v = self.view
        cv = {"name": VIEW_NAME, "layout": key, "yaw": round(v.yaw, 1), "azimuth": round(v.az, 1),
              "elevation": round(v.el, 1), "zoom": round(v.zoom, 3), "pan_x": round(v.pan_x, 4),
              "pan_y": round(v.pan_y, 4)}
        with self.win.store.lock:
            others = [x for x in (j.settings.get("custom_views") or []) if x.get("name") != VIEW_NAME]
            j.settings["custom_views"] = others + [cv]
            j.settings["video_layout"] = key           # die Kamerafahrt zeigt dieselbe Lage
        self._store()
        self._update_note()

    def _what_changed(self, b):
        j = self.job
        if not j or self._loading:
            return
        k = b.property("what")
        with self.win.store.lock:
            j.settings["what"] = k
            if k in ("alles", "video"):
                j.settings["video"] = True
        if k in ("ansicht", "ansichtvideo") and not self._saved(j) and self.layout_box.currentData():
            self._save_view()
        self._store()
        self._update_note()

    def _update_note(self):
        j = self.job
        if not j:
            return
        w = j.settings.get("what") if self.quick else core.render_what(j.settings)
        w = w if w in core.WHAT else "alles"
        has = self._saved(j) is not None
        txt = {"alles": "Alle Fotos und die Kamerafahrt (4K).",
               "bilder": "Alle Fotos, keine Kamerafahrt.",
               "video": "Nur die Kamerafahrt (4K), keine Fotos.",
               "ansicht": "Ein Bild in 4K – genau so, wie in der Vorschau ausgerichtet.",
               "ansichtvideo": "Kamerafahrt in 4K: beginnt genau in dieser Perspektive und schwenkt von dort.",
               "shop": "Produktfotos für den Shop: alle gewählten Szenen in allen Farben, immer gleiche Perspektive "
                       "(Auswahl unter „Render-Einstellungen“). Fertige JPEGs im Ordner „Shop“."}[w]
        if has and w == "shop":
            txt += " Es wird die hier eingestellte Perspektive verwendet."
        if has and w in ("alles", "bilder"):
            txt += " Die eingestellte Perspektive kommt als zusätzliches Bild dazu."
        if w in ("ansicht", "ansichtvideo") and not has:
            txt += " Die Perspektive lässt sich einstellen, sobald die Vorschau da ist."
        if not self.quick and j.state in ("fertig", "abgebrochen", "fehler", "übersprungen"):
            txt += " Mit „Erneut“ wird der Auftrag mit diesen Einstellungen gerendert."
        self.note.setText(txt)

    # ------------------------------------------------------------------ Video-Vorschau
    VPREV_FPS, VPREV_SAMPLES = 15, 8

    def _video_preview(self):
        if self.vproc and self.vproc.state() != QProcess.NotRunning:
            self.vproc.kill()                          # zweiter Klick: abbrechen
            return
        j, key = self.job, self.layout_box.currentData()
        if not j:
            return
        d = core.DATA / "videovorschau"
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True, exist_ok=True)
        st = dict(j.settings, what="video", video=True, quality="preview", custom_views=[],
                  format=self.fmt.currentText(), video_layout=key or j.settings.get("video_layout") or "stable")
        jj = core.Job(j.source, st)
        cfg = self.win.runner.effective(self.win.cfg)
        cmd = core.render_command(cfg, jj, self.win.runner.resolve_source(j, cfg) or j.source)
        cmd.remove("--skip-existing")
        cmd += ["--image-dir", str(d), "--samples", str(self.VPREV_SAMPLES), "--fps", str(self.VPREV_FPS)]
        self._vframes = 0
        self._vtotal = 0
        self.vproc = QProcess(self)
        self.vproc.setProgram(cmd[0])
        self.vproc.setArguments(cmd[1:])
        self.vproc.setWorkingDirectory(str(core.ROOT))
        self.vproc.setProcessChannelMode(QProcess.MergedChannels)
        from PySide6.QtCore import QProcessEnvironment
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PRINTRENDER_VIDEO_FRAMES", str(d / "frames"))   # Einzelbilder: Übersicht spielt sie sofort ab
        self.vproc.setProcessEnvironment(env)
        self.win.vprev = {"dir": str(d / "frames"), "fps": self.VPREV_FPS, "name": j.name,
                          "label": "Szene wird vorbereitet …", "done": False}
        self.vproc.readyReadStandardOutput.connect(self._vread)
        self.vproc.finished.connect(lambda code, _s, d=d: self._vdone(d, code))
        self.b_vprev.setText("Video-Vorschau abbrechen")
        self.vprev_lbl.setText("Szene wird vorbereitet … – läuft auf der Übersicht")
        core.log(f"Video-Vorschau: {j.name}")
        self.vproc.start()
        self.win._goto(0)

    def _vread(self):
        import re
        txt = bytes(self.vproc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in txt.splitlines():
            m = re.search(r"\((\d+) Frames\)", line)
            if line.startswith("Schritt:") and m:
                self._vtotal = int(m.group(1))
                if getattr(self.win, "vprev", None):
                    self.win.vprev["total"] = self._vtotal
            m = re.match(r"Fra:(\d+)", line)
            if m:
                self._vframes = max(self._vframes, int(m.group(1)))
            elif line.startswith("Schritt:") and not self._vtotal:
                self.vprev_lbl.setText(line[8:].partition("|")[0].strip() + " – läuft auf der Übersicht")
                if getattr(self.win, "vprev", None):
                    self.win.vprev["label"] = line[8:].partition("|")[0].strip()
        if self._vtotal:
            self.vprev_lbl.setText("Kamerafahrt wird gerendert – Fortschritt und Bild auf der Übersicht")

    def _vdone(self, d, code):
        self.b_vprev.setText("Video-Vorschau (schnell)")
        self.b_vprev.setEnabled(self.job is not None)
        import time
        frames = sorted((d / "frames").glob("f_*.jpg"))
        v = getattr(self.win, "vprev", None)
        if code == 0 and frames:
            self.vprev_lbl.setText("Fertig – läuft auf der Übersicht in Schleife (gleiche Geschwindigkeit wie das "
                                   "fertige Video, nur kleiner). Klick aufs Bild dort: als MP4 öffnen.")
            if v:
                v.update(done=True, t_done=time.time(), label="fertig – läuft in Schleife, Klick: als MP4 öffnen")
            self._encode_mp4(d)
        else:
            self.vprev_lbl.setText("Abgebrochen." if code != 0 and self._vframes else
                                   "Video-Vorschau fehlgeschlagen (Details im Protokoll).")
            self.win.vprev = None
        self.vproc = None

    def _encode_mp4(self, d: Path):
        """Einzelbilder im Hintergrund zu vorschau.mp4 zusammenfügen (zum Öffnen/Weitergeben)."""
        import subprocess
        import threading

        def run():
            try:
                import imageio_ffmpeg
                ff = imageio_ffmpeg.get_ffmpeg_exe()
            except Exception:
                return
            subprocess.run([ff, "-y", "-loglevel", "error", "-framerate", str(self.VPREV_FPS),
                            "-i", str(d / "frames" / "f_%04d.jpg"), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                            "-crf", "20", str(d / "vorschau.mp4")],
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        threading.Thread(target=run, daemon=True).start()

    # ------------------------------------------------------------------ Übersicht: rendern
    def _submit(self, now: bool):
        j = self.job
        if not j:
            return
        if j.settings.get("what") in ("ansicht", "ansichtvideo") and not self._saved(j):
            self._save_view()
        new = self.win.store.add(j.source, j.settings)
        if now:
            self.win.runner.prioritize([new])
            msg = "wird jetzt gerendert"
        else:
            self.win.store.to_front([new])
            msg = "kommt als Nächstes dran"
        core.log(f"Schnell rendern: {new.name} ({core.WHAT[core.render_what(new.settings)]}) – {msg}")
        self.status.setText(f"{new.name} {msg} – Fortschritt oben, Bild danach in der Galerie.")
        # ab hier eine neue Kopie bearbeiten (der eingereihte Auftrag bleibt so, wie er abgeschickt wurde)
        self.job = core.Job(j.source, json.loads(json.dumps(j.settings)), content=j.content)
        self.win._refresh()
