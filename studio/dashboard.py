"""Übersichtsseite: Status, aktuelles Bild, Warteschlange, Last der anderen Programme."""
from __future__ import annotations

import json
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QFrame, QGridLayout, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QMessageBox,
                               QVBoxLayout, QWidget)

from . import core, theme


def card(title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame()
    f.setObjectName("card")
    v = QVBoxLayout(f)
    v.setContentsMargins(18, 14, 18, 16)
    v.setSpacing(6)
    if title:
        t = QLabel(title.upper())
        t.setObjectName("cardtitle")
        v.addWidget(t)
    return f, v


class Sparkline(QWidget):
    """Verlauf von zwei Messreihen (GPU, CPU durch print-render), optional mit Grenzlinie."""

    def __init__(self):
        super().__init__()
        self.setMinimumHeight(120)
        self.series: dict[str, deque] = {"gpu": deque(maxlen=120), "cpu": deque(maxlen=120)}
        self.limit = 35.0

    def push(self, gpu: float, cpu: float, limit: float):
        self.series["gpu"].append(gpu)
        self.series["cpu"].append(cpu)
        self.limit = limit
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(2, 6, -2, -6)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        for frac in (0.0, 0.5, 1.0):
            y = r.bottom() - r.height() * frac
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
        if self.limit is not None:
            ly = r.bottom() - r.height() * min(1.0, self.limit / 100.0)
            pen = QPen(QColor(theme.WARN), 1, Qt.DashLine)
            p.setPen(pen)
            p.drawLine(QPointF(r.left(), ly), QPointF(r.right(), ly))
        for name, col in (("cpu", theme.INFO), ("gpu", theme.ACCENT)):
            pts = list(self.series[name])
            if len(pts) < 2:
                continue
            step = r.width() / (self.series[name].maxlen - 1)
            x0 = r.right() - step * (len(pts) - 1)
            path = QPainterPath()
            for i, v in enumerate(pts):
                pt = QPointF(x0 + i * step, r.bottom() - r.height() * min(100.0, v) / 100.0)
                path.moveTo(pt) if i == 0 else path.lineTo(pt)
            c = QColor(col)
            p.setPen(QPen(c, 2))
            p.drawPath(path)
            fill = QPainterPath(path)
            fill.lineTo(QPointF(x0 + (len(pts) - 1) * step, r.bottom()))
            fill.lineTo(QPointF(x0, r.bottom()))
            g = QLinearGradient(0, r.top(), 0, r.bottom())
            c.setAlpha(60)
            g.setColorAt(0, c)
            c.setAlpha(0)
            g.setColorAt(1, c)
            p.fillPath(fill, g)
        p.end()


class ImageCard(QLabel):
    """Bild mit abgerundeten Ecken, füllt die Fläche (Ausschnitt statt Verzerrung)."""

    def __init__(self, min_h=260):
        super().__init__()
        self._pm: QPixmap | None = None
        self.setMinimumHeight(min_h)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.path = ""

    clicked = None

    def mousePressEvent(self, e):
        if callable(self.clicked):
            self.clicked()

    def load(self, path: str | None, force=False):
        if path == self.path and not force:
            return
        self.path = path or ""
        self._pm = None
        if path:
            img = QImage(path)
            if not img.isNull():
                self._pm = QPixmap.fromImage(img.scaledToWidth(min(img.width(), 1600), Qt.SmoothTransformation))
                # stark verschwommene Kopie für die Ränder (winzig verkleinern, beim Zeichnen weich vergrössern)
                self._bg = QPixmap.fromImage(img.scaledToWidth(24, Qt.SmoothTransformation)
                                             .scaledToWidth(240, Qt.SmoothTransformation))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        r = QRectF(self.rect())
        clip = QPainterPath()
        clip.addRoundedRect(r, 12, 12)
        p.setClipPath(clip)
        p.fillRect(r, QColor(theme.SURFACE))
        if self._pm is None:
            p.setPen(QColor(theme.MUTED))
            p.drawText(r, Qt.AlignCenter, getattr(self, "placeholder", "Noch kein Bild"))
        else:
            pw, ph = self._pm.width(), self._pm.height()
            fit = getattr(self, "fit", False)
            if fit:
                # ganzes Bild zeigen; die freien Ränder füllt das Bild selbst, groß und abgedunkelt
                # (so ändert sich beim Skalieren des Fensters nie der Bildausschnitt)
                c = max(r.width() / pw, r.height() / ph)
                cw, ch = pw * c, ph * c
                bg = getattr(self, "_bg", None) or self._pm
                p.setOpacity(0.45)
                p.drawPixmap(QRectF(r.center().x() - cw / 2, r.center().y() - ch / 2, cw, ch), bg,
                             QRectF(bg.rect()))
                p.setOpacity(1.0)
            s = (min if fit else max)(r.width() / pw, r.height() / ph)
            w, h = pw * s, ph * s
            p.drawPixmap(QRectF(r.center().x() - w / 2, r.center().y() - h / 2, w, h), self._pm,
                         QRectF(self._pm.rect()))
            if getattr(self, "video", False):
                # Video: runder Play-Knopf in der Mitte
                d = min(r.width(), r.height()) * 0.34
                c = r.center()
                p.setPen(Qt.NoPen)
                p.setBrush(QColor(0, 0, 0, 140))
                p.drawEllipse(c, d / 2, d / 2)
                tri = QPainterPath()
                tri.moveTo(c.x() - d * 0.13, c.y() - d * 0.2)
                tri.lineTo(c.x() + d * 0.22, c.y())
                tri.lineTo(c.x() - d * 0.13, c.y() + d * 0.2)
                tri.closeSubpath()
                p.fillPath(tri, QColor(255, 255, 255, 230))
        p.end()


class Stat(QFrame):
    def __init__(self, title: str):
        super().__init__()
        self.setObjectName("card")
        v = QVBoxLayout(self)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(2)
        t = QLabel(title.upper())
        t.setObjectName("cardtitle")
        self.value = QLabel("–")
        self.value.setObjectName("big")
        self.sub = QLabel("")
        self.sub.setObjectName("muted")
        v.addWidget(t)
        v.addWidget(self.value)
        v.addWidget(self.sub)

    def set(self, value: str, sub: str = "", colour: str | None = None):
        self.value.setText(value)
        self.sub.setText(sub)
        self.value.setStyleSheet(f"color: {colour};" if colour else "")


class Dashboard(QWidget):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self._recent: list[str] = []
        self._recent_t = 0.0
        self._posters: dict[str, str] = {}      # Vorschaubild -> Video (fertige Kamerafahrten)
        self._poster_busy: set[str] = set()
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(16)

        # --- Hero: Status + aktuelles Bild
        hero, hv = card()
        hv.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.setSpacing(0)
        left = QVBoxLayout()
        left.setContentsMargins(24, 22, 18, 20)
        left.setSpacing(8)
        self.dot = QLabel("●")
        self.state = QLabel("Bereit")
        self.state.setObjectName("big")
        h = QHBoxLayout()
        h.addWidget(self.dot)
        h.addWidget(self.state, 1)
        left.addLayout(h)
        self.file = QLabel("")
        self.file.setStyleSheet("font-size: 15px; font-weight: 600;")
        self.file.setWordWrap(True)
        self.msg = QLabel("")
        self.msg.setObjectName("muted")
        self.msg.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.setFixedHeight(10)
        self.why = QLabel("")
        self.why.setObjectName("chip")
        left.addWidget(self.file)
        left.addWidget(self.msg)
        left.addSpacing(6)
        left.addWidget(self.bar)
        self.eta = QLabel("")
        self.eta.setStyleSheet(f"color: {theme.TEXT}; font-size: 13px;")
        left.addWidget(self.eta)
        left.addWidget(self.why, alignment=Qt.AlignLeft)
        left.addStretch(1)
        btns = QGridLayout()                             # 2 x 2: passt auch in schmale Fenster
        btns.setHorizontalSpacing(10)
        btns.setVerticalSpacing(8)
        self.b_pause = QPushButton("Pause")
        self.b_pause.clicked.connect(win._toggle_pause)
        self.b_now = QPushButton("Auto rendern")
        self.b_now.setObjectName("primary")
        self.b_now.setToolTip("Alles: alle Anordnungen (wie gedruckt, hingelegt, angelehnt, gestapelt …; Baugruppe "
                              "zusammengebaut und auseinandergebaut), mehrere Perspektiven und je Anordnung ein Video.\n"
                              "Wirkt auf die Datei unten in „Schnell ansehen“, sonst auf den nächsten Auftrag.")
        self.b_now.clicked.connect(lambda: self._render_kind("alles"))
        self.b_photo = QPushButton("Foto rendern")
        self.b_photo.setToolTip("Schnell ansehen: genau die eingestellte Ansicht als Foto.\n"
                                "Sonst: alle Fotos des nächsten Auftrags, ohne Video.")
        self.b_photo.clicked.connect(lambda: self._render_kind("foto"))
        self.b_video = QPushButton("Video rendern")
        self.b_video.setToolTip("Nur die Kamerafahrt(en) – je Anordnung ein Video (Baugruppe: zusammen- und "
                                "auseinandergebaut).\nWirkt auf „Schnell ansehen“, sonst auf den nächsten Auftrag.")
        self.b_video.clicked.connect(lambda: self._render_kind("video"))
        self.b_pause = QPushButton("Pause")
        self.b_pause.clicked.connect(win._toggle_pause)
        self.b_add = QPushButton("+ Datei …")
        self.b_add.setToolTip("STEP/3MF/STL-Dateien wählen – werden sofort gerendert, der Rest rückt nach hinten")
        self.b_add.clicked.connect(win._add_files)
        self.b_folder = QPushButton("+ Ordner …")
        self.b_folder.setToolTip("Alle STEP/3MF/STL im Ordner und allen Unterordnern rendern; Duplikate werden übersprungen")
        self.b_folder.clicked.connect(win._add_folder)
        self.b_stop = QPushButton("Abbrechen")
        self.b_stop.setToolTip("Den Auftrag, der gerade gerendert wird, sofort beenden und aus der Warteschlange "
                               "nehmen (Seite „Aufträge“: „Erneut“ holt ihn zurück; fertige Bilder bleiben)")
        self.b_stop.clicked.connect(self._stop_current)
        self.b_skip = QPushButton("Überspringen")
        self.b_skip.setToolTip("Dieses Bauteil nie rendern: der laufende Auftrag wird beendet, es geht direkt mit dem "
                               "nächsten weiter.\nAuch die Ordnerüberwachung legt es nicht wieder an "
                               "(Seite „Aufträge“: „Erneut“ hebt das auf).")
        self.b_skip.clicked.connect(self._skip_current)
        # Auflösung für neue Aufträge: 4K oder 1080p (1080p etwa 4x schneller)
        self.res_group = QButtonGroup(self)
        res_w = QWidget()
        rl = QHBoxLayout(res_w)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(4)
        cur = core.load_config().get("render", {}).get("res", "4k")
        for key, txt in (("4k", "4K"), ("1080", "1080p")):
            b = QPushButton(txt)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setChecked(key == cur)
            b.setProperty("res", key)
            b.setToolTip("Auflösung für neue Aufträge (Fotos und Videos). 1080p rendert etwa viermal so schnell.")
            self.res_group.addButton(b)
            rl.addWidget(b)
        self.res_group.buttonClicked.connect(self._res_changed)
        for i, b in enumerate((self.b_now, self.b_photo, self.b_video, self.b_pause, self.b_stop,
                               self.b_skip, self.b_add, self.b_folder)):
            # nie schmaler als die Beschriftung
            b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            f = QFont(b.font())
            f.setBold(True)                              # fett ist am breitesten (Hauptknopf)
            texts = ["Pause", "Fortsetzen"] if b is self.b_pause else [b.text()]
            w = max(QFontMetrics(f).horizontalAdvance(t) for t in texts)
            b.setMinimumWidth(w + 2 * 16 + 18)           # Stylesheet-Innenabstand 16 px je Seite
        btns.addWidget(self.b_now, 0, 0, 1, 2)           # Auto | Foto | Video
        btns.addWidget(self.b_photo, 0, 2, 1, 2)
        btns.addWidget(self.b_video, 0, 4, 1, 2)
        btns.addWidget(self.b_pause, 1, 0, 1, 2)         # Pause | Abbrechen | 4K/1080p
        btns.addWidget(self.b_stop, 1, 2, 1, 2)
        btns.addWidget(res_w, 1, 4, 1, 2)
        btns.addWidget(self.b_skip, 2, 0, 1, 2)          # Überspringen | + Datei | + Ordner
        btns.addWidget(self.b_add, 2, 2, 1, 2)
        btns.addWidget(self.b_folder, 2, 4, 1, 2)
        left.addLayout(btns)
        lw = QWidget()
        lw.setLayout(left)
        lw.setMinimumWidth(380)
        self.hero_img = ImageCard(300)
        self.hero_img.fit = True
        self.hero_img.clicked = self.open_big
        self.hero_img.setCursor(Qt.PointingHandCursor)
        self.hero_img.setToolTip("Klicken: groß anzeigen (während des Renderns live)")
        # Video-Vorschau: Einzelbilder aus Blender als Schleife abspielen (auch schon während des Renderns)
        self._vp_i = -1
        self._vp_timer = QTimer(self)
        self._vp_timer.timeout.connect(self._vp_step)
        row.addWidget(lw, 5)
        pad = QVBoxLayout()
        pad.setContentsMargins(0, 12, 12, 12)
        pad.addWidget(self.hero_img)
        pw = QWidget()
        pw.setLayout(pad)
        row.addWidget(pw, 6)
        hv.addLayout(row)
        root.addWidget(hero)

        # --- Schnell ansehen & rendern: eine hineingezogene Datei ausrichten und rendern
        from .queue_panel import JobEditor
        self.quick = JobEditor(win, quick=True)
        root.addWidget(self.quick)

        # --- Kennzahlen
        grid = QGridLayout()
        grid.setSpacing(14)
        self.s_queue = Stat("Warteschlange")
        self.s_done = Stat("Fertig")
        self.s_gpu = Stat("GPU durch print-render")
        self.s_cpu = Stat("CPU durch print-render")
        for i, s in enumerate((self.s_queue, self.s_done, self.s_gpu, self.s_cpu)):
            grid.addWidget(s, 0, i)
        root.addLayout(grid)

        # --- Verlauf + zuletzt gerendert
        lower = QHBoxLayout()
        lower.setSpacing(14)
        c1, v1 = card("Last durch print-render (die letzten Minuten)")
        self.spark = Sparkline()
        v1.addWidget(self.spark)
        leg = QLabel(f'<span style="color:{theme.ACCENT}">●</span> GPU &nbsp; '
                     f'<span style="color:{theme.INFO}">●</span> CPU')
        leg.setObjectName("muted")
        v1.addWidget(leg)
        c2, v2 = card("Zuletzt gerendert")
        thumbs = QHBoxLayout()
        thumbs.setSpacing(8)
        self.thumbs = [ImageCard(90) for _ in range(3)]
        for t in self.thumbs:
            t.clicked = (lambda t=t: self._open_thumb(t.path))
            t.setCursor(Qt.PointingHandCursor)
            t.setToolTip("Klicken: Bild in voller Auflösung ansehen bzw. Video abspielen")
            thumbs.addWidget(t)
        v2.addLayout(thumbs)
        lower.addWidget(c1, 3)
        lower.addWidget(c2, 4)
        root.addLayout(lower)
        root.addStretch(1)

    # ------------------------------------------------------------------ Fortschritt
    @staticmethod
    def _fmt(sec: float) -> str:
        sec = max(0, int(sec))
        if sec >= 3600:
            return f"{sec // 3600} h {sec % 3600 // 60:02d} min"
        if sec >= 60:
            return f"{sec // 60} min"
        return f"{sec} s"

    def estimate(self, job) -> tuple[float | None, float | None, str]:
        """(Gesamtfortschritt 0..1, Restzeit s, Text) des laufenden Auftrags."""
        if not job:
            return None, None, ""
        live = self._live(job)
        if live and live.get("frames"):                   # Video mit Live-Vorschau
            k, n = live.get("frame", 0), live["frames"]
            f = live.get("total_percent", 0.0) / 100.0
            el = time.time() - job.video_t0 if job.video_t0 else live.get("elapsed", 0.0)
            left = el * (1 - f) / f if f > 0.02 else None
            txt = (f"Video: Frame {max(k, 1)} von {n}  ·  aktueller Frame {live.get('percent', 0)} %  ·  "
                   + (f"noch ca. {self._fmt(left)}" if left is not None else "Restzeit wird berechnet …"))
            return f, left, txt
        if job.video_frames and job.video_done < job.video_frames:
            f = job.video_done / job.video_frames
            el = time.time() - job.video_t0
            left = el * (1 - f) / f if job.video_done >= 3 else None
            txt = f"Kamerafahrt: Frame {job.video_done} von {job.video_frames}  ·  " +                 (f"noch ca. {self._fmt(left)}" if left is not None else "Restzeit wird berechnet …")
            return f, left, txt
        cur = (live.get("percent", 0) / 100.0) if live else 0.0
        cur_elapsed = live.get("elapsed", 0.0) if live else 0.0
        done = job.images
        plan = max(job.planned, done + (1 if live else 0))
        if not plan:
            return None, None, self.phase_text(job) or "Blender startet …"
        frac = min(1.0, (done + cur) / plan)
        avg = job.img_secs / job.img_timed if job.img_timed else None
        cur_left = None
        if live and cur > 0.05:
            cur_left = cur_elapsed * (1 - cur) / cur
            if avg is None:
                avg = cur_elapsed / cur
        elif avg is not None:
            cur_left = max(avg - cur_elapsed, avg * 0.1)
        left = None
        if avg is not None and cur_left is not None:
            left = cur_left + avg * max(0, plan - done - 1)
        parts = [f"Bild {min(done + 1, plan)} von {plan}"]
        if live:
            parts.append(f"aktuelles Bild {live.get('percent', 0)} %")
        parts.append(f"noch ca. {self._fmt(left)}" if left is not None else "Restzeit wird berechnet …")
        return frac, left, "  ·  ".join(parts)

    def phase_text(self, job) -> str:
        """Aktueller Arbeitsschritt mit Prozent (falls bekannt), sonst mit verstrichener Zeit."""
        if not job or not getattr(job, "phase", ""):
            return ""
        txt = job.phase
        live = self._live(job)
        if txt.startswith(("Bild ", "Video ")) and live:
            if live.get("state") == "startet" or (live.get("percent", 0) == 0 and live.get("elapsed", 0) < 600):
                return txt + "  ·  Cycles lädt Texturen und baut die Szene auf …"
            return txt + f"  ·  {live.get('percent', 0)} %"
        if job.phase_pct >= 0 and not txt.startswith("Bild "):
            return txt + f"  ·  {job.phase_pct:.0f} %"
        el = int(time.time() - job.phase_t0) if job.phase_t0 else 0
        return txt + f"  ·  {el // 60}:{el % 60:02d}"

    def _progress(self, job):
        frac, left, text = self.estimate(job)
        paused = bool(self.win.runner.paused_since)
        if frac is None:
            self.bar.setRange(0, 0 if (job and not paused) else 1)
            self.bar.setValue(0)
        else:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(frac * 1000))
        self.eta.setText(("Pausiert  ·  " if paused else "") + text if job else "")

    # ------------------------------------------------------------------ Live
    big = None

    def _live(self, job) -> dict | None:
        if not job:
            return None
        try:
            info = json.loads(core.LIVE_FILE.with_name(core.LIVE_FILE.name + ".json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if time.time() - info.get("time", 0) > 90:
            return None
        if job.started and info.get("time", 0) < job.started:
            return None                                    # stammt vom vorigen Auftrag
        return info

    def _job_latest(self, job) -> str | None:
        """Neuestes fertiges Bild des laufenden Auftrags (alle 12 s neu gesucht)."""
        key = (id(job), int(time.time() // 12))
        if getattr(self, "_jl_key", None) == key:
            return self._jl
        self._jl_key, self._jl = key, None
        try:
            d = core.image_dir_for(self.win.cfg, job)        # nur der aktuelle Ordner, keine Archive (_alt)
            best = max(((f.stat().st_mtime, f) for f in d.iterdir()
                        if f.suffix in (".png", ".jpg")), default=None) if d.is_dir() else None
            if best:
                self._jl = str(best[1])
        except OSError:
            pass
        return self._jl

    @staticmethod
    def _live_fresh(info) -> bool:
        """Es gibt schon ein Live-Bild des laufenden Renders (sonst bleibt das letzte fertige Bild stehen)."""
        return core.live_image(core.LIVE_FILE, info) is not None

    def _vp_frames(self) -> list:
        v = getattr(self.win, "vprev", None)
        if not v:
            return []
        fr = sorted(Path(v["dir"]).glob("f_*.jpg"))
        return fr if v.get("done") else fr[:-1]          # letztes Bild schreibt Blender evtl. gerade

    def _vp_step(self):
        fr = self._vp_frames()
        if not fr:
            if not getattr(self.win, "vprev", None):
                self._vp_timer.stop()
            return
        self._vp_i = (self._vp_i + 1) % len(fr)
        self.hero_img.load(str(fr[self._vp_i]), force=True)

    viewer = None

    def _res_changed(self, b):
        """Auflösung gilt für neue und alle noch wartenden Aufträge. Läuft gerade einer in der
        anderen Auflösung, entscheidet der Nutzer: neu starten (bisherige Bilder verfallen) oder
        in der alten Auflösung fertig rendern."""
        res = b.property("res")
        cfg = core.load_config()
        cfg.setdefault("render", {})["res"] = res
        core.save_config(cfg)
        self.win.cfg = cfg
        r, store = self.win.runner, self.win.store
        cur = r.job
        n = 0
        with store.lock:
            for j in store.jobs:
                if j is not cur and j.state in ("wartend", "pausiert") and j.settings.get("res") != res:
                    j.settings["res"] = res
                    n += 1
        store.save()
        core.log(f"Auflösung: {b.text()} – für neue und {n} wartende Aufträge")
        if cur is not None and cur.settings.get("res", "4k") != res:
            old = "1080p" if cur.settings.get("res") == "1080" else "4K"
            box = QMessageBox(self)
            box.setWindowTitle("Auflösung geändert")
            box.setText(f"„{cur.name}“ wird gerade in {old} gerendert.\n\n"
                        f"Jetzt neu in {b.text()} starten? Die bisher gerenderten {old}-Bilder dieses "
                        f"Auftrags werden dann nicht weiterverwendet.\n\n"
                        f"Oder diesen Auftrag noch in {old} fertig rendern – alle folgenden kommen in {b.text()}.")
            again = box.addButton(f"Neu in {b.text()} rendern", QMessageBox.AcceptRole)
            box.addButton(f"In {old} fertig rendern", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is again:
                with store.lock:
                    cur.settings["res"] = res
                r.restart_current(f"neu in {b.text()}")
        self.win._refresh()

    def _render_kind(self, kind: str):
        """Auto / Foto / Video: auf die Datei in „Schnell ansehen“, sonst auf den nächsten wartenden Auftrag."""
        w = self.win
        res = core.load_config().get("render", {}).get("res", "4k")
        q = getattr(self, "quick", None)
        if q is not None and q.job is not None:
            if kind == "foto" and not q._saved(q.job):
                q._save_view()                       # eingestellte Perspektive am Auftrag festhalten
            st = json.loads(json.dumps(q.job.settings))
            if kind == "foto":
                st["what"] = "ansicht"
            elif kind == "video":
                st.update(what="video", video=True, video_layout="auto")
            else:
                # Auto: alles, was geht – alle Lagen, alle Perspektiven, eigene Ansichten, ein Video
                # je Lage, und das für jede Tischplatte (Holz und weiss beschichtet)
                st.update(what="alles", video=True, video_layout="auto", layouts="all", views="all")
            st["res"] = res
            moods = core.desk_variants(st.get("mood") or "gaming") if kind == "alles" else [st.get("mood")]
            new = []
            for m in moods:
                s2 = dict(st, mood=m) if m else dict(st)
                new.append(w.store.add(q.job.source, s2))
            w.runner.prioritize(new)
            core.log(f"{ {'alles': 'Auto', 'foto': 'Foto', 'video': 'Video'}[kind]} rendern: {new[0].name} "
                     f"({res}{', ' + ' + '.join(moods) if len(moods) > 1 else ''})")
            w._refresh()
            return
        with w.store.lock:
            nxt = next((j for j in w.store.jobs if j.state == "wartend"), None)
        if nxt is None:
            core.log("Nichts zu rendern: keine Datei in „Schnell ansehen“ und kein wartender Auftrag")
            w._force()
            return
        with w.store.lock:
            if kind == "foto":
                nxt.settings["what"] = "bilder"
            elif kind == "video":
                nxt.settings.update(what="video", video=True, video_layout="auto")
            else:
                nxt.settings.update(what="alles", video=True, video_layout="auto", layouts="all", views="all")
            nxt.settings.setdefault("res", res)
        todo = [nxt]
        if kind == "alles":
            mood = nxt.settings.get("mood") or "gaming"
            for m in core.desk_variants(mood):
                if m != mood:
                    todo.append(w.store.add(nxt.source, dict(json.loads(json.dumps(nxt.settings)), mood=m)))
        w.runner.prioritize(todo)
        w._refresh()

    def show_full(self, path: str):
        """Fertiges Bild in voller Auflösung (Zoom, Verschieben)."""
        if not path:
            return
        from .image_view import ImageViewer
        if self.viewer is None:
            self.viewer = ImageViewer(self.win)
        self.viewer.show_image(path)

    def open_big(self):
        v = getattr(self.win, "vprev", None)
        if v and v.get("done"):
            mp4 = Path(v["dir"]).parent / "vorschau.mp4"
            if mp4.exists():
                import os
                os.startfile(str(mp4))
                return
        if self.big is None:
            from PySide6.QtWidgets import QDialog
            self.big = QDialog(self.win)
            self.big.resize(1500, 880)
            lay = QVBoxLayout(self.big)
            lay.setContentsMargins(10, 10, 10, 10)
            self.big.img = ImageCard(400)
            self.big.img.fit = True
            lay.addWidget(self.big.img)
        lv = self._live(self.win.runner.job)
        li = core.live_image(core.LIVE_FILE, lv)
        if not li and self.hero_img.path and Path(self.hero_img.path).suffix.lower() == ".png"                 and "live" not in Path(self.hero_img.path).name:
            self.show_full(self.hero_img.path)           # fertiges Bild: volle Auflösung
            return
        self.big.img.load(str(li) if li else self.hero_img.path, force=True)
        self.big.setWindowTitle("Vorschau")
        self.big.show()
        self.big.raise_()

    # ------------------------------------------------------------------ Daten
    def _recent_images(self, n=4) -> list[str]:
        if time.time() - self._recent_t < 12:
            return self._recent
        self._recent_t = time.time()
        found: list[tuple[float, str]] = []
        cfg = self.win.cfg
        with self.win.store.lock:
            jobs = list(self.win.store.jobs)
        seen = set()
        # zuletzt gestartete zuerst (Vorrang-Aufträge stehen vorn in der Liste, nicht hinten)
        for j in sorted(jobs, key=lambda j: j.started or 0, reverse=True)[:16]:
            d = core.output_dir_for(cfg, j)
            if d in seen or not d.is_dir():
                continue
            seen.add(d)
            try:
                for sub in d.iterdir():
                    if sub.is_dir() and sub.name != "slice" and "_alt" not in sub.name and not sub.name.startswith("alt_"):   # Archivordner (…_v1_alt) nicht zeigen
                        for f in [*sub.glob("*.png"), *sub.glob("*.jpg")]:       # jpg: Shop-Fotos
                            if "_9x16" not in f.name and not f.name.lower().startswith(("sheet", "contact", "uebersicht", "overview")):
                                found.append((f.stat().st_mtime, str(f)))
                        for f in sub.glob("*.mp4"):
                            if "_9x16" in f.name or ".teil." in f.name:
                                continue
                            poster = self._poster(f)
                            if poster:
                                found.append((f.stat().st_mtime, poster))
            except OSError:
                continue
            if len(found) >= 40:
                break
        found.sort(reverse=True)
        self._recent = [p for _, p in found[:n]]
        return self._recent

    @staticmethod
    def _res_label(job) -> str:
        return "1080p" if job.settings.get("res") == "1080" else "4K"

    def _poster(self, mp4: Path) -> str | None:
        """Vorschaubild eines fertigen Videos (Bild aus der Mitte, zwischengespeichert in _data/thumbs).
        Fehlt es noch, wird es im Hintergrund erzeugt und erscheint beim nächsten Auffrischen."""
        import hashlib
        try:
            st = mp4.stat()
        except OSError:
            return None
        if time.time() - st.st_mtime < 15:          # wird evtl. noch geschrieben
            return None
        key = hashlib.md5(f"{mp4}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
        poster = core.DATA / "thumbs" / f"{key}.jpg"
        if poster.is_file():
            self._posters[str(poster)] = str(mp4)
            return str(poster)
        if key in self._poster_busy:
            return None
        self._poster_busy.add(key)

        def run():
            import subprocess
            try:
                import imageio_ffmpeg
                ff = imageio_ffmpeg.get_ffmpeg_exe()
                poster.parent.mkdir(parents=True, exist_ok=True)
                tmp = poster.with_suffix(".tmp.jpg")
                subprocess.run([ff, "-y", "-loglevel", "error", "-ss", "4", "-i", str(mp4), "-frames:v", "1",
                                "-vf", "scale=960:-2", "-q:v", "3", str(tmp)],
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=60)
                if tmp.is_file():
                    tmp.replace(poster)
                    self._recent_t = 0.0                # beim nächsten Auffrischen neu einsammeln
            except Exception:
                pass
            finally:
                self._poster_busy.discard(key)
        import threading
        threading.Thread(target=run, daemon=True).start()
        return None

    def _open_thumb(self, path: str):
        mp4 = self._posters.get(path)
        if mp4:
            import os
            try:
                os.startfile(mp4)
            except OSError:
                pass
        elif path:
            self.show_full(path)

    def _stop_current(self):
        r = self.win.runner
        j = r.job
        if not j:
            return
        r.cancel_current()
        r.user_paused = True          # danach nichts von selbst starten – weiter mit "Fortsetzen"
        j.message = "von Hand abgebrochen"
        core.log(f"Abgebrochen (Übersicht): {j.name} – pausiert, weiter mit „Fortsetzen“")
        self.win.store.save()
        self.win._refresh()

    def _skip_current(self):
        """Laufendes Bauteil dauerhaft überspringen und ohne Pause mit dem nächsten weitermachen."""
        r = self.win.runner
        j = r.job
        if not j:
            return
        r.cancel_current(core.SKIPPED)
        self.win.store.skip([j])
        self.win._refresh()

    def refresh(self):
        w = self.win
        r = w.runner
        with w.store.lock:
            jobs = list(w.store.jobs)
        waiting = sum(1 for j in jobs if j.state == "wartend")
        done = sum(1 for j in jobs if j.state == "fertig")
        images = sum(j.images for j in jobs)
        job = r.job
        if job and r.paused_since:
            colour, text = theme.WARN, "Pausiert"
        elif job:
            colour, text = theme.OK, "Rendert"
        elif waiting:
            colour, text = theme.INFO, "Wartet"
        else:
            colour, text = theme.MUTED, "Bereit"
        vp = getattr(w, "vprev", None)
        if not (vp and not job):        # sonst gehört die Statuskarte der Video-Vorschau (kein Hin und Her = kein Flackern)
            self.dot.setStyleSheet(f"color: {colour}; font-size: 20px;")
            self.state.setText(text)
            self.file.setText(f"{job.name}  ·  {self._res_label(job)}" if job
                              else (f"{waiting} Auftrag/Aufträge in der Warteschlange" if waiting
                                                   else "Keine offenen Aufträge"))
            self.msg.setText((self.phase_text(job) or job.message if job else "") or "Lege STEP-Dateien in einen "
                             "überwachten Ordner oder ziehe sie in dieses Fenster.")
            self._progress(job)
        if not vp:
            self.why.setText(r.status.split(": ", 1)[-1] if ":" in r.status else r.status)
        self.b_pause.setText("Fortsetzen" if r.user_paused else "Pause")
        self.b_stop.setEnabled(job is not None)
        self.b_skip.setEnabled(job is not None)
        self.s_queue.set(str(waiting), "wartend")
        self.s_done.set(str(done), f"{images} Bilder")
        g = r.gate
        lim = w.cfg["power"]["pause_gpu_percent"]
        gpu = g.gpu_others or 0.0
        lim_c = w.cfg["power"]["pause_cpu_percent"]
        # angezeigt wird die eigene Last; die der anderen Programme (Pausengrund) steht klein darunter
        self.s_gpu.set(f"{g.gpu_own:.0f} %", f"andere {gpu:.0f} % · Pause ab {lim} %",
                       theme.WARN if gpu > lim else None)
        self.s_cpu.set(f"{g.cpu_own:.0f} %", f"andere {g.cpu_others:.0f} % · Pause ab {lim_c} %",
                       theme.WARN if g.cpu_others > lim_c else None)
        self.spark.push(g.gpu_own, g.cpu_own, None)
        imgs = self._recent_images()
        live = self._live(job)
        fresh = bool(live) and self._live_fresh(live)
        v = getattr(w, "vprev", None)
        if v and v.get("done") and (fresh or time.time() - v.get("t_done", 0) > 900):
            w.vprev = v = None                    # nach 15 min oder sobald ein Render live ist: wieder normal
        if v:
            if not self._vp_timer.isActive():
                self._vp_i = -1
                self._vp_timer.start(int(1000 / v.get("fps", 15)))
            # Fortschritt aus den fertigen Einzelbildern (Blender 5 meldet keine "Fra:"-Zeilen mehr)
            n, tot = len(list(Path(v["dir"]).glob("f_*.jpg"))), v.get("total", 0)
            if n and not v.get("t_first"):
                v["t_first"], v["n_first"] = time.time(), n
            if not v.get("done") and tot and n:
                spf = (time.time() - v["t_first"]) / max(n - v["n_first"], 1) if n > v["n_first"] else 0
                left = f"  ·  noch ca. {max(1, round((tot - n) * spf))} s" if spf else ""
                v["label"] = f"Bild {n} von {tot}"
                prog, eta = n / tot, f"{100 * n / tot:.0f} %{left}"
            elif v.get("done"):
                prog, eta = 1.0, "fertig – läuft in Schleife, Klick aufs Bild: als MP4 öffnen"
            else:
                prog, eta = None, v.get("label", "")
            if not job:                         # nichts anderes läuft: Statuskarte gehört der Vorschau
                css = f"color: {theme.OK}; font-size: 20px;"
                if self.dot.styleSheet() != css:
                    self.dot.setStyleSheet(css)
                self.state.setText("Video-Vorschau" if not v.get("done") else "Video-Vorschau fertig")
                self.file.setText(v.get("name", ""))
                self.msg.setText(v.get("label", "") + f"  ·  {v.get('fps', 15)} Bilder/s, klein und grob – "
                                 "nur für Tempo und Kamerafahrt")
                if prog is None:
                    self.bar.setRange(0, 0)
                else:
                    self.bar.setRange(0, 1000)
                    self.bar.setValue(int(prog * 1000))
                self.eta.setText(eta)
            self.why.setText(f"VIDEO-VORSCHAU  ·  {v.get('name', '')}  ·  {v.get('label', '')}")
            self.hero_img.setToolTip("Video-Vorschau läuft in Schleife – klicken: als MP4 öffnen"
                                     if v.get("done") else "Video-Vorschau wird gerendert")
            for t, path in zip(self.thumbs, imgs[1:] + [None] * 3):
                t.video = bool(path and path in self._posters)
                t.load(path)
            return
        if self._vp_timer.isActive():
            self._vp_timer.stop()
            self.hero_img.setToolTip("Klicken: groß anzeigen (während des Renderns live)")
            self.hero_img.load(None)
        if live:
            if fresh:
                self.hero_img.load(str(core.live_image(core.LIVE_FILE, live)), force=True)
            fr = f"  ·  Frame {live.get('frame', 0)}/{live['frames']}" if live.get("frames") else ""
            px = live.get("res") or []
            px = f"  ·  {px[0]}×{px[1]} px" if len(px) == 2 else ""
            self.why.setText(f"LIVE  ·  {live.get('name', '')}{fr}{px}")
            if self.big and self.big.isVisible() and fresh:
                self.big.img.load(str(core.live_image(core.LIVE_FILE, live)), force=True)
                self.big.setWindowTitle(f"Live – {live.get('name', '')} – {live.get('percent', 0)} %")
        if not fresh and job:
            # läuft ein Auftrag: nur dessen Bilder zeigen, nie ein fremdes
            self.hero_img.placeholder = "Erstes Bild wird vorbereitet …"
            self.hero_img.load(self._job_latest(job))
        if imgs:
            if not fresh and not job:
                self.hero_img.placeholder = "Noch kein Bild"
                self.hero_img.load(imgs[0])
            for t, path in zip(self.thumbs, imgs[1:] + [None] * 3):
                t.video = bool(path and path in self._posters)
                t.load(path, force=t.video != getattr(t, "_was_video", False))
                t._was_video = t.video
