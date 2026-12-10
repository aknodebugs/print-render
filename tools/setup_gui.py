"""Grafischer Installer fuer print-render Studio (Assistent: Willkommen -> Optionen -> Installation -> Fertig).
Als Setup.exe gebaut mit tools/build_setup.ps1; laeuft auch direkt: python tools/setup_gui.py"""
from __future__ import annotations

import json
import os
import shutil
import re
import subprocess
import sys
import urllib.request
import zipfile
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


PY_URL = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe"
MINGIT_API = "https://api.github.com/repos/git-for-windows/git/releases/latest"
BLENDER_ZIP = "blender-5.3.1-windows-x64.zip"           # getestete Version; portabel, ohne Adminrechte
BLENDER_MIRRORS = ["https://download.blender.org/release/Blender5.3/",
                   "https://mirrors.dotsrc.org/blender/release/Blender5.3/"]


def find_python() -> str | None:
    for name in ("pythonw", "python"):
        p = shutil.which(name)
        if p and "WindowsApps" not in p:                 # Store-Platzhalter ohne echtes Python
            return str(Path(p).with_name("python.exe"))
    for b in sorted(Path(os.environ.get("LOCALAPPDATA", ""), "Programs", "Python").glob("Python3*/python.exe"),
                    reverse=True):
        return str(b)
    return None


def find_blender(install_dir: Path | None = None) -> str | None:
    if install_dir:
        for b in sorted((install_dir / "_runtime").glob("blender*/blender.exe"), reverse=True):
            return str(b)
    found = []
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
        if base:
            for b in Path(base, "Blender Foundation").glob("Blender */blender.exe"):
                m = re.search(r"Blender (\d+)\.(\d+)", str(b))
                if m and int(m.group(1)) >= 5:
                    found.append(((int(m.group(1)), int(m.group(2))), str(b)))
    return max(found)[1] if found else None


def download(url: str, dest: Path, log, progress=None):
    log(f"Lade {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "print-render-setup"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)


def winget(pkg: str, log) -> bool:
    if not shutil.which("winget"):
        return False
    try:
        run(["winget", "install", "-e", "--id", pkg, "--silent", "--accept-package-agreements",
             "--accept-source-agreements"], log)
        return True
    except Exception as e:
        log(f"winget {pkg}: {e}")
        return False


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
        self.missing_blender = False

    def run(self):
        try:
            self._install()
            self.done.emit(True, "")
        except Exception as e:
            self.done.emit(False, str(e))

    # ---------------------------------------------------------------- Voraussetzungen
    def _git(self, d: Path) -> str:
        """Git aus dem PATH, sonst MinGit (portabel, ohne Adminrechte) nach <Programm>/_runtime/git."""
        g = shutil.which("git")
        if g:
            return g
        # Git für Windows (mit Anmeldung über den Browser für das private Repo) bevorzugen
        self.step.emit(4, "Git installieren ...")
        if winget("Git.Git", self.log.emit):
            for c in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "cmd" / "git.exe",
                      Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Git" / "cmd" / "git.exe"):
                if c.is_file():
                    return str(c)
        rt = d.parent / (d.name + "_git")                     # vor dem Klonen: neben dem Zielordner
        exe = rt / "cmd" / "git.exe"
        if exe.is_file():
            return str(exe)
        self.step.emit(4, "Git laden (portabel) ...")
        import json as _j
        req = urllib.request.Request(MINGIT_API, headers={"User-Agent": "print-render-setup"})
        rel = _j.loads(urllib.request.urlopen(req, timeout=30).read())
        url = next(a["browser_download_url"] for a in rel["assets"]
                   if re.fullmatch(r"MinGit-[\d.]+-64-bit\.zip", a["name"]))
        rt.mkdir(parents=True, exist_ok=True)
        z = rt / "mingit.zip"
        download(url, z, self.log.emit)
        with zipfile.ZipFile(z) as zf:
            zf.extractall(rt)
        z.unlink()
        return str(exe)

    def _python(self) -> str:
        py = find_python()
        if py:
            return py
        self.step.emit(8, "Python 3.12 installieren (nur für diesen Benutzer) ...")
        tmp = Path(os.environ.get("TEMP", ".")) / "python-3.12-setup.exe"
        download(PY_URL, tmp, self.log.emit)
        run([str(tmp), "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_test=0", "Include_launcher=0"],
            self.log.emit)
        py = find_python()
        if not py:
            raise RuntimeError("Python konnte nicht installiert werden. Bitte Python 3.12 von python.org installieren.")
        return py

    def _blender(self, d: Path) -> str | None:
        b = find_blender(d)
        if b:
            self.log.emit(f"Blender gefunden: {b}")
            return b
        self.step.emit(70, "Blender installieren (offizielles Paket, kann ein paar Minuten dauern) ...")
        rt = d / "_runtime"
        rt.mkdir(parents=True, exist_ok=True)
        z = rt / BLENDER_ZIP
        for m in BLENDER_MIRRORS:                       # erst portables Blender (ohne Adminrechte)
            try:
                download(m + BLENDER_ZIP, z, self.log.emit,
                         lambda f: self.step.emit(70 + int(f * 12), f"Blender laden … {int(f * 100)} %"))
                self.step.emit(83, "Blender entpacken ...")
                with zipfile.ZipFile(z) as zf:
                    zf.extractall(rt)
                z.unlink()
                break
            except Exception as e:
                self.log.emit(f"{m}: {e}")
                z.unlink(missing_ok=True)
        b = find_blender(d)
        if not b:                                       # sonst offizielles Paket über winget
            winget("BlenderFoundation.Blender", self.log.emit)
            b = find_blender(d)
        if not b:
            self.log.emit("Blender konnte nicht automatisch installiert werden.")
        return b

    def _install(self):
        o, log = self.o, self.log.emit
        d = Path(o["dir"])
        py = self._python()
        git = self._git(d)
        self.step.emit(10, "Programm laden ...")
        if (d / ".git").exists():
            run([git, "-C", str(d), "pull", "--ff-only"], log)
        else:
            d.parent.mkdir(parents=True, exist_ok=True)
            try:
                run([git, "clone", f"https://github.com/{REPO}.git", str(d)], log)
            except RuntimeError as e:
                raise RuntimeError("Programm konnte nicht von GitHub geladen werden. Internet da? Einladung zum "
                                   f"Repo {REPO} auf github.com angenommen und beim Klonen mit dem eigenen "
                                   f"GitHub-Konto angemeldet?\n\n{e}")
        side = d.parent / (d.name + "_git")
        if side.exists() and not (d / "_runtime" / "git").exists():   # MinGit ins Programm verschieben
            (d / "_runtime").mkdir(exist_ok=True)
            shutil.move(str(side), str(d / "_runtime" / "git"))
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
        self.step.emit(85, "Blender, Einstellungen und Verknuepfungen ...")
        cfgdir = Path(os.environ["LOCALAPPDATA"]) / "print-render"
        cfgdir.mkdir(parents=True, exist_ok=True)
        cf = cfgdir / "config.json"
        cfg = json.loads(cf.read_text(encoding="utf-8-sig")) if cf.exists() else {}
        cfg["output"] = o["output"]
        blender = self._blender(d)
        if blender:
            cfg["blender"] = blender
        else:
            self.missing_blender = True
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
                      f"$l.Arguments='\"{app}\"';$l.WorkingDirectory='{d}';"
                      f"$l.IconLocation='{d / 'studio' / 'icon.ico'},0';$l.Save()")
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
                       "Fehlt etwas, holt der Assistent es selbst (ohne Adminrechte, nur Blender fragt evtl. nach):\n"
                       "Python 3.12, Git (portabel) und Blender 5. Bereits installierte Versionen werden verwendet.")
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
        txt = ("Fertig! print-render Studio ist installiert. Es läuft im Infobereich der Taskleiste "
               "weiter und rendert, sobald Aufträge da sind." if ok else
               f"Die Installation ist fehlgeschlagen:\n\n{err}")
        if ok and getattr(self.w, "missing_blender", False):
            txt += ("\n\nAchtung: Blender 5 wurde nicht gefunden und konnte nicht automatisch installiert werden. "
                    "Bitte Blender von blender.org/download installieren – das Studio findet es danach von selbst.")
        self.fin_label.setText(txt)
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
