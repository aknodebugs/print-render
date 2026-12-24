"""print-render Studio – Oberfläche (PySide6).

Start:  pythonw studio\\app.pyw   (oder Verknüpfung "print-render Studio")
Fenster schliessen = in den Infobereich (Tray) minimieren, der Dienst arbeitet weiter.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMenu,
                               QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QSpinBox,
                               QScrollArea, QStackedWidget, QSystemTrayIcon, QTableWidget, QTableWidgetItem, QTabWidget, QTimeEdit,
                               QVBoxLayout, QWidget)

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon"))
from studio import core, system, theme, update  # noqa: E402
from studio.dashboard import Dashboard  # noqa: E402

PRESETS = core.ROOT / "presets"
LAYOUTS = {"upright": "wie gedruckt", "stable": "sicher hingelegt", "lean": "angelehnt", "stacked": "aufgelegt", "beside": "daneben",
           "lying": "liegend", "flipped": "kopfüber", "assembled": "Baugruppe zusammengebaut",
           "exploded": "Baugruppe auseinandergebaut"}
VIEWS = {"three_quarter": "3/4 vorne", "three_quarter_back": "3/4 hinten", "front": "vorne", "back": "hinten",
         "left": "links", "right": "rechts", "top": "oben", "detail": "Detail Schichten", "seam": "Naht"}
FORMATS = ["16:9", "9:16", "1:1", "4:5"]
DISTANCES = {"nah": "nah", "normal": "normal", "weit": "weit"}
PRINTERS = ["X1C", "X1E", "P1S", "P1P", "P2S", "A1", "A1M", "A2L", "H2D", "H2S", "H2C", "X2D"]
STATE_COLOURS = {"läuft": "#5BD16A", "pausiert": "#F2B33D", "fertig": "#9AA0A6", "fehler": "#FF6B6B",
                 "abgebrochen": "#7A7D85", "wartend": "#6FA8FF",
                 "übersprungen": "#565A63"}


def _icon() -> QIcon:
    return theme.app_icon()


def _filament_names() -> list[str]:
    try:
        from printrender.materials import load_library
        out = []
        for line in load_library().values():
            for c in line["colours"]:
                out.append(f"{line['name']}/{c['name'].get('de') or c['name'].get('en', '')}")
        return out
    except Exception:
        return ["ASA-CF/Schwarz", "PPA-CF/Schwarz", "PLA Matte/Kohlschwarz"]


class Bridge(QObject):
    changed = Signal()
    update_done = Signal(object, str)      # (UpdateInfo, Meldung)


class Checks(QWidget):
    """Mehrfachauswahl als Kästchen; Wert als Komma-Liste ("all" = alle)."""

    def __init__(self, options: dict | list, cols=3):
        super().__init__()
        self.boxes = {}
        g = QGridLayout(self)
        g.setContentsMargins(0, 0, 0, 0)
        items = options.items() if isinstance(options, dict) else [(o, o) for o in options]
        for i, (k, label) in enumerate(items):
            b = QCheckBox(label)
            self.boxes[k] = b
            g.addWidget(b, i // cols, i % cols)

    def set(self, spec: str):
        keys = list(self.boxes) if spec.strip().lower() == "all" else [s.strip() for s in spec.split(",")]
        for k, b in self.boxes.items():
            b.setChecked(k in keys)

    def get(self) -> str:
        sel = [k for k, b in self.boxes.items() if b.isChecked()]
        return "all" if len(sel) == len(self.boxes) else ",".join(sel)


class RenderSettings(QWidget):
    """Formular für Render- und Slice-Einstellungen (Standard für neue Aufträge)."""

    def __init__(self):
        super().__init__()
        f = QFormLayout(self)
        self.mood = QComboBox()
        self.mood.addItems(sorted(p.stem for p in (PRESETS / "moods").glob("*.json")))
        from studio.filament import FilamentPicker
        self.filament = FilamentPicker()
        self.bed = QComboBox()
        self.bed.addItem("aus der Datei", "auto")
        self.bed.addItem("Smooth PEI (glänzend)", "smooth")
        self.bed.addItem("Textured PEI (gekörnt)", "textured")
        self.layouts = Checks(LAYOUTS)
        self.views = Checks(VIEWS)
        self.formats = Checks(FORMATS, cols=4)
        self.distances = Checks(DISTANCES)
        self.dist_var = QSpinBox()
        self.dist_var.setRange(0, 40)
        self.dist_var.setSuffix(" %")
        self.dist_var.setToolTip("Jedes Bild und Video bekommt zusätzlich einen zufälligen Abstand (± so viel), "
                                 "damit nicht alles aus derselben Entfernung fotografiert wirkt. 0 = aus.")
        self.quality = QComboBox()
        self.quality.addItem("Vorschau (1920 px, schnell)", "preview")
        self.quality.addItem("Final (3840 px)", "final")
        self.printer = QComboBox()
        self.printer.addItems(PRINTERS)
        self.nozzle = QComboBox()
        self.nozzle.addItems(["0.2", "0.4", "0.6", "0.8"])
        self.layer = QDoubleSpinBox()
        self.layer.setRange(0.04, 0.6)
        self.layer.setSingleStep(0.02)
        self.layer.setDecimals(2)
        self.layer.setSuffix(" mm")
        self.process = QComboBox()
        self.process.addItems(["", "Standard", "Fine", "Optimal", "Strength", "Draft"])
        self.walls = QSpinBox()
        self.walls.setRange(0, 20)
        self.walls.setSpecialValueText("Profil")
        self.infill = QSpinBox()
        self.infill.setRange(-1, 100)
        self.infill.setSpecialValueText("Profil")
        self.infill.setSuffix(" %")
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("weitere Bambu-Einstellungen, z. B. seam_position=back ironing_type=top")
        f.addRow("Szene (Mood)", self.mood)
        f.addRow("Filament", self.filament)
        f.addRow("Druckplatte (Unterseite)", self.bed)
        f.addRow("Anordnungen", self.layouts)
        f.addRow("Perspektiven", self.views)
        f.addRow("Formate", self.formats)
        f.addRow("Abstände", self.distances)
        f.addRow("Abstand zufällig ±", self.dist_var)
        dh = QLabel("Jede gewählte Stufe wird als eigenes Foto gerendert (mehr Stufen = mehr Bilder). "
                    "Im Video fährt die Kamera zwischen der weitesten und der nächsten Stufe.")
        dh.setWordWrap(True)
        dh.setObjectName("pagesub")
        f.addRow("", dh)
        f.addRow("Qualität", self.quality)
        self.video = QCheckBox("Kamerafahrt (Video) zusätzlich zu den Bildern")
        f.addRow("", self.video)
        self.video_layout = QComboBox()
        for k, label in (("auto", "automatisch: je Anordnung ein Video (Baugruppe zusammen- + auseinandergebaut)"),
                         ("stable", "sicher hingelegt (realistisch, nichts balanciert)"),
                         ("upright", "wie gedruckt (auch wenn es so nicht stehen bliebe)"),
                         ("lying", "auf der Seite liegend"), ("flipped", "kopfüber")):
            self.video_layout.addItem(label, k)
        self.video_layout.setToolTip("Automatisch: Einzelteil sicher hingelegt; Baugruppe zwei Videos – "
                                     "zusammengebaut und auseinandergebaut.")
        f.addRow("Lage im Video", self.video_layout)
        f.addRow(QLabel("<b>Slicen</b> (STEP/STL werden vorher mit Bambu Studio geslict, Teile automatisch hingelegt)"))
        f.addRow("Drucker", self.printer)
        f.addRow("Düse", self.nozzle)
        f.addRow("Schichthöhe", self.layer)
        f.addRow("Prozess-Variante", self.process)
        f.addRow("Wände", self.walls)
        f.addRow("Füllung", self.infill)
        f.addRow("Weitere", self.extra)

    def load(self, s: dict):
        self.mood.setCurrentText(s["mood"])
        self.filament.set_value(s.get("filament") or "")
        self.bed.setCurrentIndex(max(0, self.bed.findData(s["bed"])))
        self.layouts.set(s["layouts"])
        self.views.set(s["views"])
        self.formats.set(s["format"])
        self.distances.set(s.get("distances") or "normal")
        self.dist_var.setValue(int(s.get("distance_var", 15)))
        self.quality.setCurrentIndex(max(0, self.quality.findData(s["quality"])))
        self.video.setChecked(bool(s.get("video")))
        self.video_layout.setCurrentIndex(max(0, self.video_layout.findData(s.get("video_layout") or "stable")))
        self.printer.setCurrentText(s["printer"])
        self.nozzle.setCurrentText(str(s["nozzle"]))
        self.layer.setValue(float(s.get("layer_height") or 0.2))
        self.process.setCurrentText(s.get("process") or "")
        self.walls.setValue(int(s.get("walls") or 0))
        self.infill.setValue(-1 if s.get("infill") in (None, "") else int(s["infill"]))
        self.extra.setText(s.get("extra") or "")

    def value(self) -> dict:
        return {"mood": self.mood.currentText(), "filament": self.filament.value(),
                "bed": self.bed.currentData(), "layouts": self.layouts.get() or "all",
                "views": self.views.get() or "three_quarter", "format": self.formats.get() or "16:9",
                "quality": self.quality.currentData(), "video": self.video.isChecked(),
                "video_layout": self.video_layout.currentData(),
                "distances": self.distances.get() or "normal", "distance_var": self.dist_var.value(),
                "printer": self.printer.currentText(), "nozzle": float(self.nozzle.currentText()),
                "layer_height": round(self.layer.value(), 2), "process": self.process.currentText(),
                "walls": self.walls.value() or None, "infill": None if self.infill.value() < 0 else self.infill.value(),
                "extra": self.extra.text().strip()}


class ShopSettings(QGroupBox):
    """Shop-Fotosatz: welche Szenen, Farbvarianten und Formate (gilt für alle Aufträge „Shop-Fotos“)."""

    def __init__(self):
        super().__init__("Shop-Fotos (Produktbilder)")
        from printrender import moods, shop
        from studio.filament import FilamentPicker
        self.shop = shop
        f = QFormLayout(self)
        hint = QLabel("Jedes Teil wird in allen gewählten Szenen und Farben fotografiert, wie mit einer Vollformat-Kamera "
                      "(50–75 mm). Je Szene haben alle Farben dieselbe Perspektive. "
                      "Starten: beim Auftrag „Shop-Fotos“ wählen. Die fertigen JPEGs liegen im Ordner „Shop“ des Teils.")
        hint.setWordWrap(True)
        hint.setObjectName("pagesub")
        f.addRow(hint)
        self.scenes = Checks({k: moods.load_mood(k)["label"].removeprefix("Shop: ") for k in shop.scenes()}, cols=2)
        f.addRow("Szenen", self.scenes)
        self.rows = []
        for i in range(4):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            on, name, fil = QCheckBox(), QLineEdit(), FilamentPicker()
            name.setMaximumWidth(140)
            name.setPlaceholderText("Name")
            h.addWidget(on)
            h.addWidget(name)
            h.addWidget(fil, 1)
            self.rows.append((on, name, fil))
            f.addRow(f"Farbe {i + 1}", w)
        self.formats = Checks({"1:1": "1:1 (Produktbild)", "4:5": "4:5 (Hochformat)", "16:9": "16:9 (Banner)",
                               "9:16": "9:16 (Story)"}, cols=2)
        f.addRow("Formate", self.formats)
        self.aperture = Checks({"open": "f/2.8 (nur vorne scharf, Hintergrund sehr weich)",
                                "closed": "Blende geschlossen (ganzes Teil scharf)"}, cols=2)
        self.aperture.setToolTip("Beides angekreuzt: jedes Foto wird zweimal gerendert, "
                                 "die durchgehend scharfen heißen „…-scharf.jpg“.")
        f.addRow("Schärfe", self.aperture)
        self.extra = QCheckBox("weitere Ansichten auf Weiß (hinten, oben) für die erste Farbe")
        f.addRow("", self.extra)

    def load(self, s: dict):
        s = {**self.shop.DEFAULT, **(s or {})}
        self.scenes.set(",".join(s["scenes"]))
        self.formats.set(s["format"])
        self.aperture.set(s["aperture"])
        self.extra.setChecked(bool(s["extra"]))
        for i, (on, name, fil) in enumerate(self.rows):
            v = s["variants"][i] if i < len(s["variants"]) else {}
            on.setChecked(bool(v) and v.get("on", True))
            name.setText(v.get("name", ""))
            fil.set_value(v.get("filament", ""))

    def value(self) -> dict:
        scenes = [k for k, b in self.scenes.boxes.items() if b.isChecked()]
        formats = [k for k, b in self.formats.boxes.items() if b.isChecked()]
        aperture = [k for k, b in self.aperture.boxes.items() if b.isChecked()]
        return {"scenes": scenes, "format": ",".join(formats) or "1:1", "aperture": ",".join(aperture), "extra": self.extra.isChecked(),
                "variants": [{"name": n.text().strip(), "filament": fil.value(), "on": on.isChecked()}
                             for on, n, fil in self.rows if n.text().strip() and fil.value()]}

    def problem(self) -> str:
        try:
            self.shop.parse(self.value())
            return ""
        except Exception as e:
            return str(e)


class DropOverlay(QWidget):
    """Erscheint beim Hineinziehen von Dateien: "Ansehen & ausrichten" (Übersicht, noch nicht in der
    Warteschlange), "Mit Vorrang" oder "Hinten anstellen". Strg gedrückt halten = immer mit Vorrang."""

    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.setAcceptDrops(True)
        self.hot = None
        self.hide()

    def _zone(self, e) -> str:
        if e.modifiers() & Qt.ControlModifier:
            return "front"
        return ("view", "front", "back")[min(2, int(3 * e.position().x() / max(1, self.width())))]

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.hot = self._zone(e)
            self.update()

    def dragMoveEvent(self, e):
        e.acceptProposedAction()
        z = self._zone(e)
        if z != self.hot:
            self.hot = z
            self.update()

    def dragLeaveEvent(self, e):
        self.hide()

    def dropEvent(self, e):
        z = self._zone(e)
        self.hide()
        paths = [u.toLocalFile() for u in e.mimeData().urls()]
        e.acceptProposedAction()
        # erst nach dem Ablegen hinzufügen (Duplikat-Hinweise sind modal)
        if z == "view":
            QTimer.singleShot(0, lambda: self.win._view_file(paths))
        else:
            QTimer.singleShot(0, lambda: self.win._add(paths, front=(z == "front")))

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), QColor(10, 10, 14, 215))
        w, h, m = self.width(), self.height(), 24
        zones = [("view", "Ansehen & ausrichten", "auf der Übersicht ansehen, Perspektive einstellen,\n"
                                                  "dann mit einem Klick rendern", "#EC4899"),
                 ("front", "Mit Vorrang", "als Nächstes rendern\nder laufende Auftrag wird noch fertig", "#8B5CF6"),
                 ("back", "Hinten anstellen", "normal in die Warteschlange", "#5B6270")]
        for i, (key, title, sub, col) in enumerate(zones):
            r = QRectF(m + i * (w - m) / 3, m, (w - m) / 3 - m, h - 2 * m)
            hot = key == self.hot
            c = QColor(col)
            c.setAlpha(110 if hot else 40)
            p.setBrush(c)
            pen = QPen(QColor(col), 3 if hot else 1.5, Qt.SolidLine if hot else Qt.DashLine)
            p.setPen(pen)
            p.drawRoundedRect(r, 18, 18)
            p.setPen(QColor("#FFFFFF" if hot else "#B8BCC6"))
            f = p.font()
            f.setPointSizeF(20)
            f.setBold(True)
            p.setFont(f)
            p.drawText(r.adjusted(0, 0, 0, -40), Qt.AlignCenter, title)
            f.setPointSizeF(11)
            f.setBold(False)
            p.setFont(f)
            p.drawText(r.adjusted(14, 70, -14, 0), Qt.AlignCenter | Qt.TextWordWrap, sub)
        p.setPen(QColor("#9AA0A6"))
        p.drawText(QRectF(0, h - m - 2, w, m), Qt.AlignCenter, "Tipp: Strg gedrückt halten = immer mit Vorrang")


class MainWindow(QMainWindow):
    def __init__(self, store: core.JobStore, runner: core.Runner, bridge: Bridge):
        super().__init__()
        self.store, self.runner, self.bridge = store, runner, bridge
        self.cfg = core.load_config()
        self.setWindowTitle("print-render Studio")
        self.setWindowIcon(_icon())
        self.resize(1180, 760)
        self.setAcceptDrops(True)
        self.drop_overlay = DropOverlay(self)
        self.dashboard = Dashboard(self)
        pages = [("Übersicht", "Status und letzte Bilder", self.dashboard),
                 ("Aufträge", "Warteschlange und Dateien", self._jobs_tab()),
                 ("Druckrichtung", "Wie das Teil gedruckt wird – unabhängig davon, wie es auf den Fotos liegt",
                  self._print_tab()),
                 ("Eigene Ansicht", "Lage und Kamera wie in CAD wählen – das Teil liegt immer physikalisch "
                  "richtig auf dem Tisch", self._custom_tab()),
                 ("Render-Einstellungen", "Qualität, Looks, Formate", self._settings_tab()),
                 ("Automatik && Leistung", "Wann gerendert wird, Autostart, Updates", self._auto_tab()),
                 ("Galerie", "Fertige Bilder", self._gallery_tab()),
                 ("Protokoll", "Was gerade passiert", self._log_tab())]
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(230)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(14, 18, 14, 14)
        sv.setSpacing(4)
        brand = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(theme.logo_pixmap(40))
        bt = QVBoxLayout()
        bt.setSpacing(0)
        t1 = QLabel("print-render")
        t1.setObjectName("brand")
        t2 = QLabel("Studio")
        t2.setObjectName("brandsub")
        bt.addWidget(t1)
        bt.addWidget(t2)
        brand.addWidget(logo)
        brand.addLayout(bt, 1)
        sv.addLayout(brand)
        sv.addSpacing(18)
        self.stack = QStackedWidget()
        self.nav: list[QPushButton] = []
        for idx, (title, sub, page) in enumerate(pages):
            btn = QPushButton(title)
            btn.setObjectName("nav")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _=False, i=idx: self._goto(i))
            sv.addWidget(btn)
            self.nav.append(btn)
            holder = QWidget()
            hv = QVBoxLayout(holder)
            hv.setContentsMargins(32, 26, 32, 20)
            hv.setSpacing(4)
            ht = QLabel(title.replace("&&", "&"))
            ht.setObjectName("pagetitle")
            hs = QLabel(sub)
            hs.setObjectName("pagesub")
            hv.addWidget(ht)
            hv.addWidget(hs)
            hv.addSpacing(12)
            if title in ("Render-Einstellungen", "Automatik && Leistung"):
                sc = QScrollArea()
                sc.setWidgetResizable(True)
                sc.setWidget(page)
                hv.addWidget(sc, 1)
            else:
                hv.addWidget(page, 1)
            self.stack.addWidget(holder)
        sv.addStretch(1)
        quick = QPushButton("Bild rendern …")
        quick.setObjectName("primary")
        quick.setCursor(Qt.PointingHandCursor)
        quick.setToolTip("Schnell ein einzelnes Bild: Teil und Kamera ausrichten, dann „Bild rendern“")
        quick.clicked.connect(lambda: self._goto(self.page_titles.index("Eigene Ansicht")))
        sv.addWidget(quick)
        sv.addSpacing(8)
        self.ver_label = QLabel(f"Version {update.current_version()}")
        self.ver_label.setObjectName("brandsub")
        sv.addWidget(self.ver_label)
        root.addWidget(side)
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)
        self.page_titles = [p[0] for p in pages]
        self._goto(0)
        self.status = QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.sysinfo = QLabel()
        self.statusBar().addPermanentWidget(self.sysinfo)
        bridge.changed.connect(self._refresh)
        bridge.update_done.connect(self._on_update)
        t = QTimer(self)
        t.timeout.connect(self._tick)
        t.start(3000)
        self._refresh()

    def _goto(self, i: int):
        self.stack.setCurrentIndex(i)
        for k, b in enumerate(self.nav):
            b.setChecked(k == i)
        if self.page_titles[i] == "Galerie":
            self._fill_gallery()
        if self.page_titles[i] == "Druckrichtung":
            sel = self._selected() if hasattr(self, "table") else []
            self.print_page.refresh_jobs(sel[0] if sel else None)
        if self.page_titles[i] == "Eigene Ansicht":
            sel = self._selected() if hasattr(self, "table") else []
            if sel:
                self.custom_page.select_job(sel[0])
            else:
                self.custom_page.refresh_jobs()

    # ------------------------------------------------------------------ Aufträge
    def _jobs_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        hint = QLabel("Dateien hierher ziehen oder hinzufügen (STEP, STP, STL, 3MF). STEP-Baugruppen werden "
                      "automatisch zerlegt, jedes Teil wie in Bambu Studio hingelegt und geslict, dann "
                      "zusammengebaut und auseinandergebaut gerendert.")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Datei", "Status", "Bilder", "Meldung", "Ordner"])
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.doubleClicked.connect(self._open_output)
        v.addWidget(self.table, 3)
        h = QHBoxLayout()
        for label, fn in (("Dateien hinzufügen …", self._add_files), ("Ordner hinzufügen …", self._add_folder),
                          ("Jetzt rendern", self._render_selected), ("Pause", self._toggle_pause),
                          ("Abbrechen", self._cancel), ("Überspringen", self._skip), ("Erneut", self._retry),
                          ("Entfernen", self._remove),
                          ("Ausgabe öffnen", self._open_output)):
            b = QPushButton(label)
            b.clicked.connect(fn)
            h.addWidget(b)
            if label == "Pause":
                self.pause_btn = b
            if label == "Überspringen":
                b.setToolTip("Gewählte Bauteile nie rendern – auch die Ordnerüberwachung legt sie nicht wieder an.\n"
                             "Ein laufender Auftrag wird beendet, danach geht es mit dem nächsten weiter.\n"
                             "„Erneut“ hebt das Überspringen auf.")
        v.addLayout(h)
        # Einstellungen des gewählten Auftrags: was rendern, Perspektive, Lage
        from .queue_panel import JobEditor
        self.job_editor = JobEditor(self, quick=False)
        v.addWidget(self.job_editor, 4)
        self.table.itemSelectionChanged.connect(self._job_selected)
        return w

    def _job_selected(self):
        sel = self._selected()
        self.job_editor.set_job(sel[0] if len(sel) == 1 else None)

    def _view_file(self, paths):
        """Hineingezogene Datei auf der Übersicht ansehen und ausrichten (noch nicht einreihen)."""
        files = []
        for p in paths:
            q = Path(p)
            if q.is_dir():
                files += sorted(x for x in q.rglob("*") if x.suffix.lower() in (".step", ".stp", ".stl", ".3mf"))
            elif q.suffix.lower() in (".step", ".stp", ".stl", ".3mf"):
                files.append(q)
        if not files:
            self.status.setText("Keine STEP/STL/3MF-Datei dabei")
            return
        self._goto(0)
        self.dashboard.quick.open_path(str(files[0]))
        if len(files) > 1:
            self.status.setText(f"Angesehen wird {files[0].name} – die anderen {len(files) - 1} bitte einzeln ziehen")

    def _print_tab(self):
        from .print_page import PrintDirectionPage
        self.print_page = PrintDirectionPage(self)
        return self.print_page

    def _custom_tab(self):
        from .custom_page import CustomViewPage
        self.custom_page = CustomViewPage(self)
        return self.custom_page

    def _selected(self) -> list[core.Job]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        with self.store.lock:
            return [self.store.jobs[r] for r in rows if r < len(self.store.jobs)]

    def _add(self, paths, now=False, front=False):
        """Dateien oder Ordner (mit allen Unterordnern); Duplikate werden übersprungen.
        now=True (Knopf "Datei"): die gewählten Dateien sofort rendern, alles andere rückt nach hinten.
        front=True (Ablegen auf "Mit Vorrang"): an die Spitze der Warteschlange, ohne den laufenden
        Auftrag zu unterbrechen."""
        cfg = core.load_config()
        files = core.collect(paths, exclude=cfg["watch"]["exclude"])
        new, skipped = core.dedupe(files, self.store)
        added = [self.store.add(f, self.settings.value()) for f in new]
        if front:
            fps = {core.fingerprint(f) for f, _ in skipped} - {""}
            with self.store.lock:
                added += [j for j in self.store.jobs if j.content in fps and j.state in ("wartend", "pausiert")
                          and j is not self.runner.job and all(j is not a for a in added)]
            if added:
                self.store.to_front(added)
        if now:
            # schon wartende Duplikate der gewählten Dateien ebenfalls vorziehen
            fps = {core.fingerprint(f) for f, _ in skipped} - {""}
            with self.store.lock:
                added += [j for j in self.store.jobs if j.content in fps and j.state in ("wartend", "pausiert")
                          and all(j is not a for a in added)]
            if added:
                self.runner.prioritize(added)
        for f, why in skipped:
            core.log(f"Übersprungen: {f} – {why}")
        msg = f"{len(new)} Auftrag/Aufträge hinzugefügt" + (" – mit Vorrang (als Nächstes)" if front else "")
        if skipped:
            msg += f", {len(skipped)} Duplikat(e) übersprungen (Details im Protokoll)"
        self.status.setText(msg)
        if skipped and len(new) + len(skipped) > 1:
            QMessageBox.information(self, "Duplikate übersprungen",
                                    msg + ":\n\n" + "\n".join(f"• {Path(f).name}: {why}" for f, why in skipped[:25])
                                    + ("\n…" if len(skipped) > 25 else ""))
        self._refresh()

    def _add_files(self):
        fs, _ = QFileDialog.getOpenFileNames(self, "CAD-/Druckdateien – werden sofort gerendert", "",
                                             "CAD/3MF (*.step *.stp *.stl *.3mf)")
        if fs:
            self._add(fs, now=True)

    def _add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Ordner wählen – alle STEP/3MF/STL darin und in allen Unterordnern")
        if d:
            self._add([d])

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self.drop_overlay.setGeometry(self.rect())
            self.drop_overlay.show()
            self.drop_overlay.raise_()

    def _force(self):
        self.runner.user_paused = False
        self.runner.force_run = True
        self._refresh()

    def _render_selected(self):
        """Ausgewählte Aufträge sofort rendern, auch wenn dafür ein laufender unterbrochen wird."""
        sel = [j for j in self._selected() if j.state != "fertig" or j is self.runner.job]
        if not sel:
            return self._force()
        self.runner.prioritize(sel)
        self.table.clearSelection()
        self.status.setText(f"Vorgezogen: {', '.join(j.name for j in sel)}")
        self._refresh()

    def _toggle_pause(self):
        self.runner.user_paused = not self.runner.user_paused
        if self.runner.user_paused:
            self.runner.force_run = False
        self._refresh()

    def _cancel(self):
        for j in self._selected():
            if j is self.runner.job:
                self.runner.cancel_current()
                self.runner.user_paused = True      # danach nichts von selbst starten
            elif j.state in ("wartend", "pausiert"):
                j.state = "abgebrochen"
        self.store.save()
        self._refresh()

    def _skip(self):
        sel = self._selected()
        if not sel:
            return
        for j in sel:
            if j is self.runner.job:
                self.runner.cancel_current(core.SKIPPED)    # weiter mit dem nächsten Auftrag, keine Pause
        self.store.skip(sel)
        self.status.setText(f"Übersprungen: {', '.join(j.name for j in sel[:5])}" + (" …" if len(sel) > 5 else ""))
        self._refresh()

    def _retry(self):
        for j in self._selected():
            if j is not self.runner.job:
                j.state, j.message = "wartend", ""
        self.store.save()
        self._refresh()

    def _remove(self):
        with self.store.lock:
            for j in self._selected():
                if j is not self.runner.job:
                    self.store.jobs.remove(j)
        self.store.save()
        self._refresh()

    def _open_output(self, *_):
        sel = self._selected()
        d = core.output_dir_for(self.cfg, sel[0]) if sel else Path(self.cfg["output"])
        if d.exists():
            os.startfile(str(d))

    # ------------------------------------------------------------------ Einstellungen
    def _settings_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.settings = RenderSettings()
        self.settings.load(self.cfg["render"])
        v.addWidget(self.settings)
        self.shop_settings = ShopSettings()
        self.shop_settings.load(self.cfg.get("shop"))
        v.addWidget(self.shop_settings)
        h = QHBoxLayout()
        save = QPushButton("Als Standard speichern")
        save.clicked.connect(self._save_render)
        apply_sel = QPushButton("Auf ausgewählte Aufträge anwenden")
        apply_sel.clicked.connect(self._apply_to_selected)
        h.addWidget(save)
        h.addWidget(apply_sel)
        h.addStretch()
        v.addLayout(h)
        v.addStretch()
        return w

    def _save_render(self):
        bad = self.shop_settings.problem()
        if bad:
            self.status.setText(f"Nicht gespeichert – {bad}")
            return
        self.cfg["render"] = self.settings.value()
        self.cfg["shop"] = self.shop_settings.value()
        core.save_config(self.cfg)
        self.status.setText("Render-Einstellungen gespeichert")

    def _apply_to_selected(self):
        for j in self._selected():
            if j.state != "läuft":
                j.settings = self.settings.value()
                j.state = "wartend"
        self.store.save()
        self._refresh()

    # ------------------------------------------------------------------ Automatik
    def _auto_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        c = self.cfg
        g1 = QGroupBox("Ordner überwachen – neue und geänderte STEP-Dateien automatisch rendern")
        f1 = QFormLayout(g1)
        self.watch_on = QCheckBox("Überwachung aktiv")
        self.folders = QListWidget()
        self.folders.addItems(c["watch"]["folders"])
        fb = QHBoxLayout()
        b_add = QPushButton("Ordner hinzufügen …")
        b_add.clicked.connect(lambda: (d := QFileDialog.getExistingDirectory(self, "Ordner")) and self.folders.addItem(d))
        b_del = QPushButton("Entfernen")
        b_del.clicked.connect(lambda: [self.folders.takeItem(self.folders.row(i)) for i in self.folders.selectedItems()])
        fb.addWidget(b_add)
        fb.addWidget(b_del)
        fb.addStretch()
        self.patterns = QLineEdit(" ".join(c["watch"]["patterns"]))
        self.exclude = QLineEdit("; ".join(c["watch"]["exclude"]))
        self.min_age = QSpinBox()
        self.min_age.setRange(0, 1440)
        self.min_age.setSuffix(" min unverändert")
        f1.addRow(self.watch_on)
        f1.addRow("Ordner", self.folders)
        f1.addRow("", self._wrap(fb))
        f1.addRow("Dateimuster", self.patterns)
        f1.addRow("Ausnehmen (Pfadteile)", self.exclude)
        f1.addRow("Erst rendern nach", self.min_age)
        g3 = QGroupBox("Programm && Updates")
        f3 = QFormLayout(g3)
        self.upd_check = QCheckBox("Bei jedem Start auf Updates prüfen (GitHub)")
        self.upd_auto = QCheckBox("Updates automatisch einspielen, sobald kein Render läuft")
        self.upd_label = QLabel(f"Version {update.current_version()}")
        b_upd = QPushButton("Jetzt nach Updates suchen")
        b_upd.clicked.connect(lambda: self.check_updates(manual=True))
        self.autostart = QCheckBox("Mit Windows starten (im Infobereich) – dann rendert er ab dem PC-Start")
        f3.addRow(self.autostart)
        f3.addRow(self.upd_check)
        f3.addRow(self.upd_auto)
        f3.addRow(self.upd_label, b_upd)
        g2 = QGroupBox("Leistung – wann gerendert werden darf")
        f2 = QFormLayout(g2)
        self.m_load = QRadioButton("Immer rendern – kurz pausieren, wenn ICH GPU/CPU stark nutze (empfohlen)")
        self.m_idle = QRadioButton("Nur im Leerlauf (keine Eingabe)")
        self.m_always = QRadioButton("Immer, ohne Rücksicht (niedrige Priorität)")
        self.gpu = QSpinBox()
        self.gpu.setRange(5, 100)
        self.gpu.setSuffix(" % GPU durch andere Programme")
        self.pause_after = QSpinBox()
        self.pause_after.setRange(1, 600)
        self.pause_after.setSuffix(" s Last, dann Pause")
        self.resume_after = QSpinBox()
        self.resume_after.setRange(1, 3600)
        self.resume_after.setSuffix(" s ohne Last, dann weiter")
        self.m_manual = QRadioButton("Nur auf Knopfdruck")
        self.idle_min = QSpinBox()
        self.idle_min.setRange(1, 240)
        self.idle_min.setSuffix(" min ohne Maus/Tastatur")
        self.fullscreen = QCheckBox("Anhalten, solange eine Vollbild-Anwendung im Vordergrund ist")
        self.procs = QLineEdit()
        self.cpu = QSpinBox()
        self.cpu.setRange(10, 100)
        self.cpu.setSuffix(" % CPU durch andere Programme")
        self.night_on = QCheckBox("Modus Leerlauf: nachts trotzdem rendern, von")
        self.night_from = QTimeEdit()
        self.night_to = QTimeEdit()
        nh = QHBoxLayout()
        nh.addWidget(self.night_on)
        nh.addWidget(self.night_from)
        nh.addWidget(QLabel("bis"))
        nh.addWidget(self.night_to)
        nh.addStretch()
        self.release = QSpinBox()
        self.release.setRange(1, 240)
        self.release.setSuffix(" min Pause -> Blender beenden, GPU-Speicher frei")
        for wd in (self.m_load, self.m_idle, self.m_always, self.m_manual):
            f2.addRow(wd)
        f2.addRow("Pausieren ab (GPU)", self.gpu)
        f2.addRow("Pausieren nach", self.pause_after)
        f2.addRow("Fortsetzen nach", self.resume_after)
        f2.addRow("Leerlauf ab (nur Modus Leerlauf)", self.idle_min)
        f2.addRow(self.fullscreen)
        f2.addRow("Immer pausieren bei Programmen", self.procs)
        f2.addRow("Pausieren ab (CPU)", self.cpu)
        f2.addRow(self._wrap(nh))
        f2.addRow("Lange Pause", self.release)
        save = QPushButton("Speichern")
        save.clicked.connect(self._save_auto)
        v.addWidget(g1)
        v.addWidget(g2)
        v.addWidget(g3)
        v.addWidget(save, alignment=Qt.AlignLeft)
        v.addStretch()
        self._load_auto()
        return w

    @staticmethod
    def _wrap(layout):
        w = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        w.setLayout(layout)
        return w

    def _load_auto(self):
        from PySide6.QtCore import QTime
        c = self.cfg
        self.watch_on.setChecked(c["watch"]["enabled"])
        self.min_age.setValue(c["watch"]["min_age_minutes"])
        p = c["power"]
        {"load": self.m_load, "idle": self.m_idle, "always": self.m_always, "manual": self.m_manual}[p["mode"]].setChecked(True)
        self.idle_min.setValue(p["idle_minutes"])
        self.gpu.setValue(p["pause_gpu_percent"])
        self.pause_after.setValue(p["pause_after_seconds"])
        self.resume_after.setValue(p["resume_after_seconds"])
        self.fullscreen.setChecked(p["pause_fullscreen"])
        self.procs.setText(", ".join(p["pause_processes"]))
        self.cpu.setValue(p["pause_cpu_percent"])
        self.night_on.setChecked(p["night_enabled"])
        self.night_from.setTime(QTime.fromString(p["night_from"], "HH:mm"))
        self.night_to.setTime(QTime.fromString(p["night_to"], "HH:mm"))
        self.release.setValue(p["release_gpu_after_minutes"])
        self.autostart.setChecked(_autostart_enabled())
        self.upd_check.setChecked(c["update"]["check_on_start"])
        self.upd_auto.setChecked(c["update"]["auto_install"])

    def _save_auto(self):
        c = self.cfg
        c["watch"].update(enabled=self.watch_on.isChecked(),
                          folders=[self.folders.item(i).text() for i in range(self.folders.count())],
                          patterns=self.patterns.text().split(),
                          exclude=[e.strip() for e in self.exclude.text().split(";") if e.strip()],
                          min_age_minutes=self.min_age.value())
        c["power"].update(mode="load" if self.m_load.isChecked() else "idle" if self.m_idle.isChecked() else "always" if self.m_always.isChecked() else "manual",
                          idle_minutes=self.idle_min.value(), pause_gpu_percent=self.gpu.value(),
                          pause_after_seconds=self.pause_after.value(), resume_after_seconds=self.resume_after.value(), pause_fullscreen=self.fullscreen.isChecked(),
                          pause_processes=[x.strip().lower().removesuffix(".exe") for x in self.procs.text().split(",") if x.strip()],
                          pause_cpu_percent=self.cpu.value(), night_enabled=self.night_on.isChecked(),
                          night_from=self.night_from.time().toString("HH:mm"),
                          night_to=self.night_to.time().toString("HH:mm"),
                          release_gpu_after_minutes=self.release.value())
        c["update"].update(check_on_start=self.upd_check.isChecked(), auto_install=self.upd_auto.isChecked())
        core.save_config(c)
        _set_autostart(self.autostart.isChecked())
        self.status.setText("Automatik & Leistung gespeichert")

    # ------------------------------------------------------------------ Updates
    def check_updates(self, manual=False):
        """Prüft im Hintergrund; installiert automatisch, wenn erlaubt und gerade kein Render läuft."""
        def work():
            info = update.check()
            msg = ""
            if info.error:
                msg = f"Update-Prüfung nicht möglich: {info.error}"
            elif not info.available:
                msg = f"Aktuell (Version {info.current})"
            elif self.cfg["update"]["auto_install"] and not info.dirty and self.runner.job is None:
                ok, msg = update.install()
                info.available = ok          # True = neu gestartet werden soll
            else:
                msg = f"Update verfügbar ({info.behind} Änderung(en)): " + "; ".join(info.changes[:3])
                info.available = False
            core.log("Update: " + msg)
            self.bridge.update_done.emit(info, msg if manual or info.available or "verfügbar" in msg else "")
        import threading
        threading.Thread(target=work, daemon=True).start()

    def update_between_jobs(self) -> bool:
        """Zwischen zwei Aufträgen (Runner-Thread): höchstens alle 20 min prüfen und ggf. einspielen.
        True = neu installiert, die App startet gleich neu und der Auftrag wird nicht begonnen."""
        c = self.cfg["update"]
        if not (c["check_on_start"] and c["auto_install"]) or time.time() - getattr(self, "_upd_t", 0) < 1200:
            return False
        self._upd_t = time.time()
        info = update.check()
        if not info.available or info.dirty:
            return False
        ok, msg = update.install()
        core.log("Update zwischen Aufträgen: " + msg)
        if ok:
            info.available = True
            self.bridge.update_done.emit(info, msg)
        return ok

    # ------------------------------------------------------------------ Galerie / Protokoll
    def _gallery_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        self.gallery = QListWidget()
        self.gallery.setViewMode(QListWidget.IconMode)
        self.gallery.setIconSize(QPixmap(320, 180).size())
        self.gallery.setResizeMode(QListWidget.Adjust)
        self.gallery.setSpacing(8)
        # Klick: in voller Auflösung im eigenen Betrachter (Zoom, Verschieben); Videos mit dem Standardprogramm
        self.gallery.itemClicked.connect(lambda it: self.dashboard.show_full(it.data(Qt.UserRole))
                                         if str(it.data(Qt.UserRole)).lower().endswith('.png')
                                         else os.startfile(it.data(Qt.UserRole)))
        from .thumbs import ThumbLoader
        self.thumbs = ThumbLoader()
        self.thumbs.ready.connect(self._thumb_ready)
        v.addWidget(QLabel("Neueste Bilder (Doppelklick öffnet). Auswahl in „Aufträge“ zeigt nur diesen Auftrag."))
        v.addWidget(self.gallery)
        return w

    def _fill_gallery(self):
        """Liste sofort zeigen, Vorschaubilder im Hintergrund nachladen (zwischengespeichert).
        Früher wurden bis zu 60 4K-PNGs vom NAS im Fenster-Thread geladen: ~8 s eingefroren."""
        self.gallery.clear()
        sel = self._selected()
        root = core.output_dir_for(self.cfg, sel[0]) if sel else Path(self.cfg["output"])
        if not root.exists():
            return
        def archived(f):     # alte Stände (…_v1_alt, alt_…): nicht in der Galerie
            return any(p.endswith("_alt") or p.startswith("alt_") or "_alt_" in p for p in f.relative_to(root).parts[:-1])
        files = sorted((f for f in root.rglob("*.png") if "contact" not in f.name and "check" not in f.parts
                        and not archived(f)),
                       key=lambda f: f.stat().st_mtime, reverse=True)[:60]
        blank = QPixmap(320, 180)
        blank.fill(QColor(theme.SURFACE))
        for f in files:
            it = QListWidgetItem(QIcon(blank), f"{f.parent.parent.name}\n{f.parent.name}/{f.name}")
            it.setData(Qt.UserRole, str(f))
            self.gallery.addItem(it)
        self._thumb_gen = self.thumbs.start(files)

    def _thumb_ready(self, gen, i, img):
        if gen != getattr(self, "_thumb_gen", -1) or i >= self.gallery.count():
            return
        self.gallery.item(i).setIcon(QIcon(QPixmap.fromImage(img)))

    def _log_tab(self):
        self.logview = QPlainTextEdit()
        self.logview.setReadOnly(True)
        self.logview.setMaximumBlockCount(3000)
        return self.logview

    # ------------------------------------------------------------------ Aktualisierung
    def _tick(self):
        if self.isVisible():
            self.dashboard.refresh()
        idle = system.idle_seconds()
        g = system.gpu_usage()
        self.sysinfo.setText(f"Leerlauf {idle / 60:.0f} min  |  GPU {g[0]:.0f} %, {g[1] / 1024:.1f} GB" if g
                             else f"Leerlauf {idle / 60:.0f} min")
        try:
            txt = core.LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
            if txt and (self.logview.blockCount() < 2 or not self.logview.toPlainText().endswith(txt[-1])):
                self.logview.setPlainText("\n".join(txt))
                self.logview.verticalScrollBar().setValue(self.logview.verticalScrollBar().maximum())
        except OSError:
            pass

    def _on_update(self, info, msg):
        if msg:
            self.upd_label.setText(msg[:90])
            self.status.setText(msg)
        if info.available and "Aktualisiert" in msg:
            import subprocess
            subprocess.Popen([str(Path(sys.executable).with_name("pythonw.exe")),
                            str(Path(__file__).with_suffix(".pyw")), "--tray"], cwd=str(core.ROOT),
                           creationflags=system.CREATE_NO_WINDOW)
            self.runner.stop()
            self.store.save()
            QApplication.instance().quit()

    def _ask_unreachable(self):
        """Ziel- oder Quellordner offline: Ausweichordner vorübergehend/dauerhaft wählen oder warten."""
        r = self.runner
        if not r.problem:
            self._asking = False
            return
        kind, folder = r.problem
        what = "Zielordner (Ausgabe)" if kind == "output" else "Quellordner"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle(f"{what} nicht erreichbar")
        box.setText(f"Der {what} ist gerade nicht erreichbar:\n\n{folder}\n\n"
                    +("Wohin sollen die Bilder solange gespeichert werden?" if kind == "output" else
                       "Wo liegen die Dateien solange? (gleiche Unterordner-Struktur, z. B. eine lokale Kopie)"))
        b_tmp = box.addButton("Ausweichordner – nur vorübergehend …", QMessageBox.AcceptRole)
        b_perm = box.addButton("Ausweichordner – dauerhaft …", QMessageBox.AcceptRole)
        b_wait = box.addButton("Warten, bis er wieder da ist", QMessageBox.RejectRole)
        box.setDefaultButton(b_tmp)
        box.exec()
        clicked = box.clickedButton()
        alt = ""
        if clicked in (b_tmp, b_perm):
            alt = QFileDialog.getExistingDirectory(self, f"Ausweichordner für {folder}")
        if not alt:
            r.problem_wait.add(folder)
            core.log(f"Warten auf: {folder}")
        else:
            perm = clicked is b_perm
            if kind == "output":
                if perm:
                    cfg = core.load_config()
                    cfg["output"] = alt
                    core.save_config(cfg)
                    r.tmp_output = None
                else:
                    r.tmp_output = alt
            else:
                if perm:
                    cfg = core.load_config()
                    cfg.setdefault("source_map", {})[folder] = alt
                    core.save_config(cfg)
                else:
                    r.tmp_source_map[folder] = alt
            core.log(f"Ausweichordner ({'dauerhaft' if perm else 'vorübergehend'}): {folder} -> {alt}")
            r.reach.cache.clear()
        r.problem = None
        self._asking = False
        self._refresh()

    def _refresh(self):
        r = self.runner
        if r.problem and not getattr(self, "_asking", False):
            self._asking = True
            QTimer.singleShot(0, self._ask_unreachable)
        extra = []
        if r.tmp_output:
            extra.append(f"Ausgabe vorübergehend nach {r.tmp_output}")
        if r.tmp_source_map:
            extra.append("Quelle vorübergehend umgeleitet")
        self.status.setText(f"Dienst: {r.status}" + ("  |  " + "; ".join(extra) if extra else ""))
        self.pause_btn.setText("Fortsetzen" if r.user_paused else "Pause")
        self.dashboard.refresh()
        with self.store.lock:
            jobs = list(self.store.jobs)
        sel_rows = {i.row() for i in self.table.selectedIndexes()}
        self.table.setRowCount(len(jobs))
        for row, j in enumerate(jobs):
            imgs = f"{j.images} / {j.planned}" if j.planned and j.state in ("läuft", "pausiert") else str(j.images)
            vals = [j.name + ("  (auto)" if j.auto else ""), j.state, imgs, j.message,
                    str(Path(j.source).parent)]
            for col, val in enumerate(vals):
                it = self.table.item(row, col)
                if it is None:
                    it = QTableWidgetItem()
                    self.table.setItem(row, col, it)
                if it.text() != val:
                    it.setText(val)
                if col == 1:
                    it.setForeground(QColor(theme.STATE_COLOURS.get(j.state, "#FFFFFF")))
        self.table.resizeColumnToContents(0)
        for row in sel_rows:
            if row < len(jobs):
                self.table.selectRow(row)

    def closeEvent(self, e):
        e.ignore()
        self.hide()


# --------------------------------------------------------------------------- Autostart

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _autostart_cmd() -> str:
    pyw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pyw}" "{Path(__file__).with_suffix(".pyw")}" --tray'


def _autostart_enabled() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "print-render Studio")
            return True
    except OSError:
        return False


def _set_autostart(on: bool):
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "print-render Studio", 0, winreg.REG_SZ, _autostart_cmd())
        else:
            try:
                winreg.DeleteValue(k, "print-render Studio")
            except OSError:
                pass


# --------------------------------------------------------------------------- Dark Mode

def apply_dark(app: QApplication):
    theme.apply(app)


# --------------------------------------------------------------------------- Start

def main():
    if sys.platform == "win32":
        # eigene App-Kennung: sonst gruppiert Windows das Fenster unter pythonw und zeigt das Python-Logo
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("aknodebugs.print-render.studio")
        except Exception:
            pass
    app = QApplication(sys.argv)
    # nur ein Studio gleichzeitig: zwei würden dieselben Aufträge doppelt rendern und sich die GPU teilen
    from PySide6.QtCore import QLockFile
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    lock = QLockFile(str(core.DATA / "studio.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(200):
        sock = QLocalSocket()
        sock.connectToServer("print-render-studio")
        if sock.waitForConnected(1000):
            sock.write(b"show")
            sock.waitForBytesWritten(1000)
        return 0
    app._lock = lock
    app.setWindowIcon(_icon())
    apply_dark(app)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("print-render Studio")
    store = core.JobStore()
    bridge = Bridge()
    runner = core.Runner(store, on_change=bridge.changed.emit)
    win = MainWindow(store, runner, bridge)
    runner.pre_start = win.update_between_jobs
    QLocalServer.removeServer("print-render-studio")
    server = QLocalServer(app)
    server.listen("print-render-studio")

    def _show_from_second_start():
        c = server.nextPendingConnection()
        if c is not None:
            c.close()
        win.showNormal()
        win.raise_()
        win.activateWindow()
    server.newConnection.connect(_show_from_second_start)
    tray = QSystemTrayIcon(_icon(), app)
    menu = QMenu()
    a_show = QAction("Fenster öffnen", menu)
    a_show.triggered.connect(lambda: (win.showNormal(), win.activateWindow()))
    a_pause = QAction("Pause / Fortsetzen", menu)
    a_pause.triggered.connect(win._toggle_pause)
    a_now = QAction("Jetzt rendern", menu)
    a_now.triggered.connect(win._force)
    a_quit = QAction("Beenden", menu)

    def quit_all():
        if runner.job and QMessageBox.question(win, "Beenden", "Gerade läuft ein Render. Trotzdem beenden?\n"
                                               "(Er wird beim nächsten Start fortgesetzt.)") != QMessageBox.Yes:
            return
        runner.stop()
        store.save()
        tray.hide()
        app.quit()

    a_quit.triggered.connect(quit_all)
    for a in (a_show, a_pause, a_now):
        menu.addAction(a)
    menu.addSeparator()
    menu.addAction(a_quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda r: (win.showNormal(), win.activateWindow())
                           if r == QSystemTrayIcon.DoubleClick else None)
    def tip():
        _, _, txt = win.dashboard.estimate(runner.job)
        tray.setToolTip(f"print-render Studio – {runner.job.name if runner.job else runner.status}"
                        + (("\n" + txt) if txt else ""))
    bridge.changed.connect(tip)
    tray.show()
    if "--tray" not in sys.argv:
        win.show()
    runner.start()
    if not core.load_config()["autostart_initialized"]:        # erster Start: Autostart einschalten
        cfg0 = core.load_config()
        cfg0["autostart_initialized"] = True
        core.save_config(cfg0)
        win.cfg["autostart_initialized"] = True
        _set_autostart(True)
        win.autostart.setChecked(True)
    if core.load_config()["update"]["check_on_start"]:
        QTimer.singleShot(5000, win.check_updates)
        QTimer.singleShot(6 * 3600 * 1000, lambda: win.check_updates())
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
