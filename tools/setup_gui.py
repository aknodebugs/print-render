"""Grafischer Installer fuer print-render Studio (Assistent: Willkommen -> Optionen -> Installation -> Fertig).
Als Setup.exe gebaut mit tools/build_setup.ps1; laeuft auch direkt: python tools/setup_gui.py"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QProgressBar, QPushButton, QStackedWidget, QVBoxLayout, QWidget, QPlainTextEdit)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
try:
    from studio import theme
except Exception:                                        # als eigenstaendige exe ohne Repo daneben
    theme = None

REPO = "aknodebugs/print-render"
NOWIN = 0x08000000


def find_python() -> str | None:
    for name in ("pythonw", "python"):
        p = shutil.which(name)
        if p:
            return str(Path(p).with_name("python.exe"))
    return None


def run(cmd, log, cwd=None):
    log(" ".join(str(c) for c in cmd))
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, creationflags=NOWIN)
    if r.stdout.strip():
        log(r.stdout.strip()[-600:])
    if r.returncode:
        raise RuntimeError((r.stderr or r.stdout or "Fehler").strip()[-400:])


class Worker(QThread):
    log = Signal(str)
    step = Signal(int, str)
    done = Signal(bool, str)

    def __init__(self, opt):
        super().__init__()
        self.o = opt

    def run(self):
        try:
            self._install()
            self.done.emit(True, "")
        except Exception as e:
            self.done.emit(False, str(e))

    def _install(self):
        o, log = self.o, self.log.emit
        d = Path(o["dir"])
        if not shutil.which("git"):
            raise RuntimeError("Git fehlt (https://git-scm.com). Bitte installieren und Setup erneut starten.")
        py = find_python()
        if not py:
            raise RuntimeError("Python 3.12 fehlt (https://python.org).")
        self.step.emit(10, "Programm laden ...")
        if (d / ".git").exists():
            run(["git", "-C", str(d), "pull", "--ff-only"], log)
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            run(["git", "clone", f"https://github.com/{REPO}.git", str(d)], log)
        self.step.emit(45, "Bibliotheken pruefen ...")
        if subprocess.run([py, "-c", "import PySide6"], capture_output=True, creationflags=NOWIN).returncode:
            run([py, "-m", "pip", "install", "--quiet", "PySide6"], log)
        self.step.emit(60, "Texturen und Umgebungen ...")
        assets = d / "assets" / "polyhaven"
        if not assets.exists():
            src = Path(o["assets"]) if o["assets"] else None
            if src and src.exists():
                shutil.copytree(src, assets)
            else:
                run([py, str(d / "tools" / "fetch_assets.py")], log)
        self.step.emit(85, "Einstellungen und Verknuepfungen ...")
        cfgdir = Path(os.environ["LOCALAPPDATA"]) / "print-render"
        cfgdir.mkdir(parents=True, exist_ok=True)
        cf = cfgdir / "config.json"
        cfg = json.loads(cf.read_text(encoding="utf-8-sig")) if cf.exists() else {}
        cfg["output"] = o["output"]
        cfg.setdefault("power", {})
        cfg.setdefault("render", {})["mood"] = o["mood"]
        cf.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")
        pyw = str(Path(py).with_name("pythonw.exe"))
        app = str(d / "studio" / "app.pyw")
        ps = ["$s=New-Object -ComObject WScript.Shell"]
        targets = []
        if o["desktop"]:
            targets.append("[Environment]::GetFolderPath('Desktop')")
        if o["startmenu"]:
            targets.append("[Environment]::GetFolderPath('Programs')")
        for t in targets:
            ps.append(f"$l=$s.CreateShortcut((Join-Path ({t}) 'print-render Studio.lnk'));$l.TargetPath='{pyw}';"
                      f"$l.Arguments='\"{app}\"';$l.WorkingDirectory='{d}';$l.Save()")
        if targets:
            run(["powershell", "-NoProfile", "-Command", ";".join(ps)], log)
        if o["autostart"]:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                                winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, "print-render Studio", 0, winreg.REG_SZ, f'"{pyw}" "{app}" --tray')
        self.step.emit(100, "Fertig")


class Wizard(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("print-render Studio – Setup")
        self.resize(640, 580)
        if theme:
            self.setWindowIcon(theme.app_icon())
        v = QVBoxLayout(self)
        v.setContentsMargins(36, 30, 36, 24)
        head = QHBoxLayout()
        if theme:
            lg = QLabel()
            lg.setPixmap(theme.logo_pixmap(56))
            head.addWidget(lg)
        t = QVBoxLayout()
        t.setSpacing(0)
        a = QLabel("print-render Studio")
        a.setObjectName("pagetitle")
        b = QLabel("Fotorealistische Renders deiner 3D-Drucke")
        b.setObjectName("pagesub")
        t.addWidget(a)
        t.addWidget(b)
        head.addLayout(t, 1)
        v.addLayout(head)
        v.addSpacing(16)
        self.stack = QStackedWidget()
        v.addWidget(self.stack, 1)
        self._welcome()
        self._options()
        self._progress()
        self._finish()
        row = QHBoxLayout()
        row.addStretch(1)
        self.back = QPushButton("Zurück")
        self.next = QPushButton("Weiter")
        self.next.setObjectName("primary")
        self.back.clicked.connect(lambda: self._go(self.stack.currentIndex() - 1))
        self.next.clicked.connect(self._next)
        row.addWidget(self.back)
        row.addWidget(self.next)
        v.addLayout(row)
        self._go(0)

    def _page(self, text):
        w = QWidget()
        l = QVBoxLayout(w)
        l.setContentsMargins(0, 0, 0, 0)
        if text:
            lab = QLabel(text)
            lab.setWordWrap(True)
            l.addWidget(lab)
        self.stack.addWidget(w)
        return l

    def _welcome(self):
        l = self._page("Willkommen! Dieser Assistent installiert print-render Studio auf diesem PC.\n\n"
                       "• rendert deine STEP-/3MF-Dateien im Hintergrund mit Blender (Cycles)\n"
                       "• pausiert nur kurz, wenn du selbst GPU oder CPU stark nutzt\n"
                       "• startet mit Windows und aktualisiert sich bei jedem Start selbst\n\n"
                       "Voraussetzungen: Blender, Git und Python 3.12 sind installiert.")
        l.addStretch(1)

    def _pick(self, l, label, default, folder=True):
        l.addWidget(QLabel(label))
        r = QHBoxLayout()
        e = QLineEdit(default)
        bt = QPushButton("Durchsuchen …")
        bt.clicked.connect(lambda: e.setText(QFileDialog.getExistingDirectory(self, label, e.text()) or e.text()))
        r.addWidget(e, 1)
        r.addWidget(bt)
        l.addLayout(r)
        return e

    def _options(self):
        l = self._page(None)
        self.e_dir = self._pick(l, "Installationsordner", str(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "print-render"))
        default_out = r"\\NAS920\Projekte\AI Developement\Blender_Render\output"
        self.e_out = self._pick(l, "Ausgabeordner für die Bilder", default_out if Path(default_out).parent.exists()
                                else str(Path.home() / "Pictures" / "print-render"))
        self.e_assets = self._pick(l, "Vorhandene Assets (optional, spart den Download)", "")
        l.addWidget(QLabel("Raum / Stimmung der Bilder"))
        self.c_mood = QComboBox()
        for key, name in (("gaming", "Gaming-Raum (LED-Licht, dunkler Schreibtisch)"), ("desk", "Schreibtisch (Holz, Tageslicht)"),
                          ("workbench", "Werkbank"), ("cozy", "Gemütlich"), ("dark", "Dunkel"), ("studio", "Fotostudio (neutral)")):
            self.c_mood.addItem(name, key)
        l.addWidget(self.c_mood)
        l.addSpacing(8)
        self.c_auto = QCheckBox("Mit Windows starten (immer rendern, im Hintergrund)")
        self.c_desk = QCheckBox("Desktop-Verknüpfung")
        self.c_menu = QCheckBox("Startmenü-Eintrag")
        for c in (self.c_auto, self.c_desk, self.c_menu):
            c.setChecked(True)
            l.addWidget(c)
        l.addStretch(1)

    def _progress(self):
        l = self._page("Installation läuft …")
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.stat = QLabel("")
        self.logv = QPlainTextEdit()
        self.logv.setReadOnly(True)
        l.addSpacing(10)
        l.addWidget(self.bar)
        l.addWidget(self.stat)
        l.addWidget(self.logv, 1)

    def _finish(self):
        self.fin_label = QLabel("")
        self.fin_label.setWordWrap(True)
        l = self._page(None)
        l.addWidget(self.fin_label)
        self.c_launch = QCheckBox("print-render Studio jetzt starten")
        self.c_launch.setChecked(True)
        l.addWidget(self.c_launch)
        l.addStretch(1)

    def _go(self, i):
        i = max(0, min(3, i))
        self.stack.setCurrentIndex(i)
        self.back.setVisible(i == 1)
        self.next.setVisible(i != 2)
        self.next.setText({0: "Weiter", 1: "Installieren", 3: "Fertigstellen"}.get(i, "Weiter"))

    def _next(self):
        i = self.stack.currentIndex()
        if i == 0:
            self._go(1)
        elif i == 1:
            self._start()
        elif i == 3:
            if self.ok and self.c_launch.isChecked():
                d = Path(self.opt["dir"])
                pyw = str(Path(find_python()).with_name("pythonw.exe"))
                subprocess.Popen([pyw, str(d / "studio" / "app.pyw")], cwd=str(d), creationflags=NOWIN)
            self.close()

    def _start(self):
        self.opt = {"dir": self.e_dir.text().strip(), "output": self.e_out.text().strip(),
                    "assets": self.e_assets.text().strip(), "mood": self.c_mood.currentData(), "autostart": self.c_auto.isChecked(),
                    "desktop": self.c_desk.isChecked(), "startmenu": self.c_menu.isChecked()}
        self._go(2)
        self.w = Worker(self.opt)
        self.w.log.connect(self.logv.appendPlainText)
        self.w.step.connect(lambda p, t: (self.bar.setValue(p), self.stat.setText(t)))
        self.w.done.connect(self._done)
        self.w.start()

    def _done(self, ok, err):
        self.ok = ok
        self.fin_label.setText("Fertig! print-render Studio ist installiert. Es läuft im Infobereich der Taskleiste "
                               "weiter und rendert, sobald Aufträge da sind." if ok else
                               f"Die Installation ist fehlgeschlagen:\n\n{err}")
        self.c_launch.setVisible(ok)
        self._go(3)


def main():
    app = QApplication(sys.argv)
    if theme:
        theme.apply(app)
    w = Wizard()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
