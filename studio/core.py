"""Kern von print-render Studio (ohne Oberfläche): Einstellungen, Aufträge, Ordnerüberwachung,
Leistungsregeln und die Ausführung von Blender im Hintergrund.

Zustand liegt in ``%LOCALAPPDATA%\\print-render\\`` (config.json, jobs.json, studio.log).
"""
from __future__ import annotations

import fnmatch
import hashlib
import zipfile
import json
import re
import os
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import system

ROOT = Path(__file__).resolve().parents[1]
RENDER_PY = ROOT / "render.py"
LEGACY_DATA = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "print-render"


def _data_dir() -> Path:
    """Zustand neben dem Programm (_data). Nicht mehr unter %LOCALAPPDATA%/print-render: Programme aus
    App-Paketen (MSIX, z. B. Claude) sehen dort einen umgeleiteten Ordner -> zwei Studios mit
    verschiedenen Einstellungen. Der Programmordner ist für alle gleich."""
    d = ROOT / "_data"
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / ".schreibtest").write_text("x")
        (d / ".schreibtest").unlink()
        return d
    except OSError:
        LEGACY_DATA.mkdir(parents=True, exist_ok=True)
        return LEGACY_DATA


DATA = _data_dir()
LIVE_FILE = DATA / "live.png"              # Live-Vorschau des laufenden Renders (schreibt Blender, liest die Oberfläche)


def live_image(base: Path, info: dict | None) -> Path | None:
    """Aktuelles Live-Bild zu einer Live-JSON. Blender schreibt reihum live.0/1/2.png und nennt die
    aktuelle Datei in "file"; ohne "file" (noch kein Bild) gibt es keins – nie ein altes zeigen."""
    if not info or not info.get("file"):
        return None
    p = base.with_name(info["file"])
    return p if p.is_file() else None
CONFIG_FILE = DATA / "config.json"
JOBS_FILE = DATA / "jobs.json"
LOG_FILE = DATA / "studio.log"
PAUSE_FILE = DATA / "pausiert"            # vorhanden = von Hand pausiert (übersteht einen Neustart)


def _migrate_legacy() -> None:
    """Einmalig: Einstellungen und Aufträge aus dem alten Ordner übernehmen (Aufträge zusammenführen)."""
    mark = LEGACY_DATA / f"uebernommen_{hashlib.md5(str(DATA).lower().encode()).hexdigest()[:8]}.txt"
    if DATA == LEGACY_DATA or not LEGACY_DATA.is_dir() or mark.exists():
        return
    try:
        if not CONFIG_FILE.exists() and (LEGACY_DATA / "config.json").exists():
            shutil.copy2(LEGACY_DATA / "config.json", CONFIG_FILE)
        old = LEGACY_DATA / "jobs.json"
        if old.exists():
            mine = json.loads(JOBS_FILE.read_text(encoding="utf-8")) if JOBS_FILE.exists() else []
            keys = {(os.path.normcase(j["source"]), j.get("added")) for j in mine}
            for j in json.loads(old.read_text(encoding="utf-8")):
                if (os.path.normcase(j["source"]), j.get("added")) not in keys:
                    mine.append(j)
            JOBS_FILE.write_text(json.dumps(mine, indent=1, ensure_ascii=False), encoding="utf-8")
        mark.write_text(f"Daten liegen jetzt in {DATA}\n", encoding="utf-8")
    except Exception:
        pass


_migrate_legacy()

BLENDER_CANDIDATES = [r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe",
                      r"C:\Program Files\Blender Foundation\Blender 5.2\blender.exe"]
RUNTIME = ROOT / "_runtime"               # vom Setup mitgebrachtes Blender/Git (ohne Adminrechte)


def find_blender(configured: str | None = None) -> str | None:
    """Blender suchen: Einstellung -> vom Setup geladenes Blender -> installierte Versionen (neueste zuerst)."""
    if configured and Path(configured).is_file():
        return configured
    for b in sorted(RUNTIME.glob("blender*/blender.exe"), reverse=True):
        return str(b)
    found = []
    for base in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("LOCALAPPDATA", "")):
        if not base:
            continue
        for b in Path(base, "Blender Foundation").glob("Blender */blender.exe"):
            m = re.search(r"Blender (\d+)\.(\d+)", str(b))
            if m and int(m.group(1)) >= 5:
                found.append(((int(m.group(1)), int(m.group(2))), str(b)))
    return max(found)[1] if found else None


def git_exe() -> str | None:
    """Git aus dem PATH, sonst das vom Setup mitgebrachte MinGit."""
    g = RUNTIME / "git" / "cmd" / "git.exe"
    return shutil.which("git") or (str(g) if g.is_file() else None)


DEFAULT_CONFIG = {
    "blender": find_blender() or BLENDER_CANDIDATES[0],
    "output": str(ROOT / "output"),
    "autostart_initialized": False,       # beim allerersten Start wird der Windows-Autostart einmal eingeschaltet
    "update": {"check_on_start": True, "auto_install": True, "repo": "aknodebugs/print-render"},
    # Standard-Rendereinstellungen für neue Aufträge
    "render": {
        "mood": "gaming", "filament": "ASA-CF/Schwarz", "bed": "auto", "layouts": "all",
        "views": "three_quarter,three_quarter_back,front,left,top,detail", "format": "16:9,9:16",
        "quality": "final", "res": "4k", "video": True, "video_layout": "auto",
        "distances": "nah,normal,weit", "distance_var": 15,
        "printer": "X1C", "nozzle": 0.4, "layer_height": 0.2, "process": "", "walls": None, "infill": None,
        "extra": "",
    },
    # Shop-Fotosatz (Szenen × Farbvarianten); leer = Standard aus addon/printrender/shop.py
    "shop": {},
    # Automatik
    "watch": {
        "enabled": False,
        "folders": [],
        "patterns": ["*.step", "*.stp", "*.3mf", "*.stl"],
        "exclude": ["#recycle", "kicad", "BoardLab-Bibliothek", "\\output\\", "_slice"],
        "min_age_minutes": 10,            # Datei erst rendern, wenn sie so lange unverändert ist
        "rerender_before": 0,             # Unix-Zeit: früher fertig gewordene Aufträge werden neu gerendert (neuer Look)
    },
    # Leistung
    "power": {
        "mode": "load",                   # load = immer, außer andere Programme lasten GPU/CPU stark aus
                                          # idle = nur im Leerlauf, always = immer, manual = nur auf Knopfdruck
        "pause_gpu_percent": 35,          # Last durch ANDERE Programme (ohne Blender) -> kurz anhalten
        "pause_after_seconds": 8,         # so lange muss die Last anhalten, bevor pausiert wird
        "resume_after_seconds": 30,       # so lange muss sie weg sein, bevor es weitergeht
        "idle_minutes": 5,                # so lange keine Eingabe -> Leerlauf
        "pause_fullscreen": False,        # Vollbild-Anwendung im Vordergrund -> anhalten
        "pause_processes": [],            # Programme, bei deren Start immer angehalten wird (z. B. "cs2")
        "pause_cpu_percent": 60,          # andere Programme lasten die CPU so stark aus -> anhalten
        "night_from": "23:00",            # in diesem Zeitfenster ohne Leerlauf-Bedingung rendern
        "night_to": "07:00",
        "night_enabled": True,
        "release_gpu_after_minutes": 10,  # so lange pausiert -> Blender beenden, GPU-Speicher frei, später fortsetzen
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def load_config() -> dict:
    try:
        return _migrate(_merge(DEFAULT_CONFIG, json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))))
    except Exception:
        return json.loads(json.dumps(DEFAULT_CONFIG))


def _migrate(cfg: dict) -> dict:
    w = cfg.get("watch", {})
    if [p.lower() for p in w.get("patterns", [])] == ["*.step", "*.stp"]:
        w["patterns"] = ["*.step", "*.stp", "*.3mf", "*.stl"]     # 3MF/STL gehören dazu
    out = cfg.get("output", "")
    if out.startswith("\\") and not out.startswith("\\\\"):
        # Netzwerkpfad mit verlorenem Backslash: Windows schreibt sonst nach C:\NAS...\ statt aufs NAS
        cfg["output"] = "\\" + out
    return cfg


def save_config(cfg: dict) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2, ensure_ascii=False), encoding="utf-8")


def log(msg: str) -> None:
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + msg
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# --------------------------------------------------------------------------- Aufträge

SKIPPED = "übersprungen"              # von Hand: dieses Bauteil nie rendern

@dataclass
class Job:
    source: str
    settings: dict
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    state: str = "wartend"            # wartend, läuft, pausiert, fertig, fehler, abgebrochen, übersprungen
    phase: str = ""                   # aktueller Arbeitsschritt ("Schritt: ..." aus render.py)
    phase_pct: float = -1.0           # Prozent des Schritts, -1 = unbekannt
    phase_t0: float = 0.0
    auto: bool = False                # von der Ordnerüberwachung angelegt
    added: float = field(default_factory=time.time)
    finished: float = 0.0
    images: int = 0
    planned: int = 0                  # angekündigte Bilder (Blender: "Geplant: N Bilder")
    img_secs: float = 0.0             # Summe der Renderzeiten fertiger Bilder (für die Restzeit)
    img_timed: int = 0                # Anzahl Bilder mit gemessener Zeit
    started: float = 0.0
    video_frames: int = 0             # Kamerafahrt: Frames gesamt / fertig / Startzeit
    video_done: int = 0
    video_t0: float = 0.0
    message: str = ""
    source_mtime: float = 0.0
    content: str = ""                 # Inhalts-Fingerabdruck (Duplikaterkennung)

    @property
    def name(self) -> str:
        return Path(self.source).name


class JobStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.jobs: list[Job] = []
        try:
            for d in json.loads(JOBS_FILE.read_text(encoding="utf-8")):
                j = Job(**d)
                if j.state in ("läuft", "pausiert"):
                    j.state = "wartend"          # nach Neustart fortsetzen (vorhandene Bilder bleiben)
                self.jobs.append(j)
        except Exception:
            pass
        # Auflösungsschalter gilt für alle noch nicht begonnenen Aufträge (auch nach Neustart)
        try:
            res = load_config().get("render", {}).get("res", "4k")
            for j in self.jobs:
                if j.state == "wartend" and j.images == 0 and j.settings.get("res") != res:
                    j.settings["res"] = res
        except Exception:
            pass

    def save(self):
        with self.lock:
            JOBS_FILE.write_text(json.dumps([asdict(j) for j in self.jobs], indent=1, ensure_ascii=False),
                                 encoding="utf-8")

    def add(self, source: str, settings: dict, auto=False) -> Job:
        settings = dict(settings)
        if "res" not in settings:                      # Auflösung (4K/1080p) beim Hinzufügen festhalten
            try:
                settings["res"] = load_config().get("render", {}).get("res", "4k")
            except Exception:
                settings["res"] = "4k"
        with self.lock:
            j = Job(str(source), dict(settings), auto=auto,
                    source_mtime=Path(source).stat().st_mtime if Path(source).exists() else 0.0,
                    content=fingerprint(str(source)))
            self.jobs.append(j)
            self.save()
            return j

    def to_front(self, jobs: list[Job]) -> None:
        """Aufträge an die Spitze der Warteschlange (Vorrang). Der laufende Auftrag wird nicht
        unterbrochen – die Aufträge kommen direkt danach dran, in der angegebenen Reihenfolge."""
        with self.lock:
            ids = {id(j) for j in jobs}
            for j in jobs:
                if j.state in ("wartend", "pausiert", "abgebrochen", "fehler", SKIPPED):
                    j.state = "wartend"
                j.message = "Vorrang"
            self.jobs[:] = list(jobs) + [j for j in self.jobs if id(j) not in ids]
            self.save()

    def skip(self, jobs: list[Job]) -> None:
        """Bauteile dauerhaft nicht rendern: die Ordnerüberwachung legt sie auch nach Änderungen
        nicht neu an (Inhaltsgleiche Kopien ebenfalls nicht). „Erneut“ hebt das wieder auf."""
        with self.lock:
            for j in jobs:
                j.state, j.message, j.finished = SKIPPED, "übersprungen – wird nicht gerendert", time.time()
                log(f"Übersprungen (von Hand): {j.source}")
            self.save()

    def next_waiting(self) -> Job | None:
        with self.lock:
            return next((j for j in self.jobs if j.state == "wartend"), None)

    def known(self, source: str) -> Job | None:
        with self.lock:
            src = os.path.normcase(source)
            cands = [j for j in self.jobs if os.path.normcase(j.source) == src]
            return max(cands, key=lambda j: j.added) if cands else None


# --------------------------------------------------------------------------- Duplikate

CAD_EXT = (".3mf", ".step", ".stp", ".stl")
_RANK = {".3mf": 0, ".step": 1, ".stp": 1, ".stl": 2}      # gleicher Name im selben Ordner: 3MF gewinnt
_fp_cache: dict = {}


def fingerprint(path: str) -> str:
    """Inhalts-Fingerabdruck, der Exportdatum und Dateinamen ignoriert:
    STEP ohne HEADER-Abschnitt, 3MF nur die Modell- und Slicedaten, sonst die ganzen Bytes."""
    try:
        st = os.stat(path)
    except OSError:
        return ""
    key = (os.path.normcase(path), st.st_mtime, st.st_size)
    if key in _fp_cache:
        return _fp_cache[key]
    h = hashlib.sha1()
    ext = Path(path).suffix.lower()
    try:
        if ext == ".3mf":
            with zipfile.ZipFile(path) as z:
                for n in sorted(z.namelist()):
                    nl = n.lower()
                    if nl.endswith(".model") or nl.endswith(".gcode"):
                        h.update(n.encode())
                        with z.open(n) as f:
                            for chunk in iter(lambda: f.read(1 << 20), b""):
                                h.update(chunk)
        elif ext in (".step", ".stp"):
            with open(path, "rb") as f:
                data = f.read()
            i = data.find(b"DATA;")
            h.update(data[i:] if i >= 0 else data)
        else:
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
    except (OSError, zipfile.BadZipFile):
        return ""
    fp = {".stp": "step"}.get(ext, ext.lstrip(".")) + ":" + h.hexdigest()[:20]
    _fp_cache[key] = fp
    return fp


def collect(paths, exclude=(), patterns=None) -> list[str]:
    """Dateien und Ordner (rekursiv, alle Unterordner) -> CAD-Dateien, Ausnahmen beachtet."""
    excl = [e.lower() for e in exclude]
    out = []
    for p in paths:
        p = str(p)
        if os.path.isfile(p):
            out.append(p)
            continue
        for dirpath, dirnames, files in os.walk(p):
            if any(e in dirpath.lower() + "\\" for e in excl):
                dirnames[:] = []
                continue
            for fn in files:
                ok = (any(fnmatch.fnmatch(fn.lower(), q) for q in patterns) if patterns
                      else fn.lower().endswith(CAD_EXT))
                if ok:
                    out.append(os.path.join(dirpath, fn))
    return out


def dedupe(files: list[str], store: "JobStore") -> tuple[list[str], list[tuple[str, str]]]:
    """-> (neu hinzuzufügen, [(Datei, Grund)] übersprungen).

    Übersprungen wird: gleicher Inhalt schon in der Liste/Warteschlange (auch unter anderem Namen oder
    in einem anderen Ordner), und STEP/STL neben einer gleichnamigen 3MF im selben Ordner."""
    skipped = []
    by_stem: dict = {}
    for f in files:
        k = (os.path.normcase(os.path.dirname(f)), Path(f).stem.lower().split(".")[0])
        by_stem.setdefault(k, []).append(f)
    keep = []
    for group in by_stem.values():
        group.sort(key=lambda f: _RANK.get(Path(f).suffix.lower(), 9))
        keep.append(group[0])
        for f in group[1:]:
            skipped.append((f, f"gleichnamige {Path(group[0]).suffix.upper().lstrip('.')} im selben Ordner"))
    with store.lock:
        seen = {j.content: j for j in store.jobs if j.content and j.state not in ("fehler", "abgebrochen")}
    out = []
    for f in keep:
        fp = fingerprint(f)
        if fp and fp in seen:
            other = seen[fp]
            if os.path.normcase(other.source) != os.path.normcase(f):
                skipped.append((f, f"gleicher Inhalt wie {Path(other.source).name}"))
                continue
        if fp:
            seen[fp] = Job(f, {}, content=fp)
        out.append(f)
    return out, skipped


# --------------------------------------------------------------------------- Ordnerüberwachung

_skip_logged: set = set()


def scan_folders(cfg: dict, store: JobStore) -> list[str]:
    """Neue oder geänderte CAD-Dateien in den überwachten Ordnern -> Aufträge."""
    w = cfg["watch"]
    if not w["enabled"]:
        return []
    added, cands = [], []
    now = time.time()
    excl = [e.lower() for e in w["exclude"]]
    for folder in w["folders"]:
        for dirpath, dirnames, files in os.walk(folder):
            low = dirpath.lower() + "\\"
            if any(e in low for e in excl):
                dirnames[:] = []
                continue
            for fn in files:
                if not any(fnmatch.fnmatch(fn.lower(), p) for p in w["patterns"]):
                    continue
                f = os.path.join(dirpath, fn)
                try:
                    mt = os.stat(f).st_mtime
                except OSError:
                    continue
                if now - mt < w["min_age_minutes"] * 60:
                    continue                          # wird vermutlich gerade noch bearbeitet
                j = store.known(f)
                if j is not None and j.state == SKIPPED:
                    continue                          # von Hand übersprungen: nie automatisch rendern
                stale = j is not None and j.state == "fertig" and j.finished < w.get("rerender_before", 0)
                if j is not None and j.source_mtime >= mt and not stale:
                    continue
                cands.append(f)
    new, skipped = dedupe(cands, store)
    for f in new:
        store.add(f, cfg["render"], auto=True)
        added.append(f)
    for f, why in skipped:
        if f not in _skip_logged:
            _skip_logged.add(f)
            log(f"Überwachung: übersprungen {Path(f).name} – {why}")
    if added:
        log(f"Überwachung: {len(added)} neue/geänderte Datei(en)")
    return added


# --------------------------------------------------------------------------- Leistungsregeln

def _in_window(start: str, end: str) -> bool:
    t = time.localtime()
    now = t.tm_hour * 60 + t.tm_min
    a = int(start[:2]) * 60 + int(start[3:5])
    b = int(end[:2]) * 60 + int(end[3:5])
    return a <= now < b if a <= b else (now >= a or now < b)


class PowerGate:
    """Entscheidet, ob gerade gerendert werden darf. Gibt (erlaubt, Grund) zurück.

    Modus „load“: gerendert wird immer – außer andere Programme (nicht unser Blender) belasten GPU oder
    CPU spürbar. Eine Messung im Hintergrund trennt die eigene Last von der des Nutzers."""

    def __init__(self):
        self.cpu = system.CpuMeter()
        self.own_cpu = system.OwnCpu()
        self.ncpu = os.cpu_count() or 8
        self._procs: set[str] = set()
        self._procs_t = 0.0
        self.own_pid: int | None = None
        self.gpu_others: float | None = None
        self.cpu_others = 0.0
        self.gpu_own = 0.0             # Last durch print-render selbst (Blender-Prozessbaum)
        self.cpu_own = 0.0
        self.busy_since = 0.0          # Beginn der aktuellen Lastphase
        self.free_since = time.time()  # Beginn der aktuellen lastfreien Phase
        self.paused_for_load = False
        self._stop = threading.Event()
        threading.Thread(target=self._sample, daemon=True).start()

    def _sample(self):
        while not self._stop.is_set():
            pid = self.own_pid
            own = set(system._process_tree(pid)) if pid else set()
            split = system.gpu_split(own)                     # dauert ~2 s
            total = self.cpu.percent()
            mine = self.own_cpu.percent(pid, self.ncpu)
            self.gpu_others = None if split is None else split[0]
            self.gpu_own = 0.0 if split is None or not pid else split[1]
            self.cpu_others = max(0.0, total - mine)
            self.cpu_own = mine if pid else 0.0
            self._stop.wait(1.0)

    def check(self, cfg: dict, own_running: bool, own_pid: int | None = None) -> tuple[bool, str]:
        p = cfg["power"]
        self.own_pid = own_pid
        if p["mode"] == "manual":
            return True, "manuell"
        if p["pause_processes"]:
            if time.time() - self._procs_t > 15:
                own = set(system._process_tree(own_pid)) if own_pid else set()
                self._procs = system.running_processes(own)
                self._procs_t = time.time()
            blocked = [n for n in p["pause_processes"] if n.lower() in self._procs]
            if blocked:
                return False, f"{blocked[0]} läuft"
        if p["pause_fullscreen"] and system.foreground_fullscreen():
            return False, "Vollbild-Anwendung aktiv"
        if p["mode"] == "load":
            now = time.time()
            gpu = self.gpu_others or 0.0
            busy = gpu > p["pause_gpu_percent"] or self.cpu_others > p["pause_cpu_percent"]
            if busy:
                self.busy_since = self.busy_since or now
                self.free_since = 0.0
            else:
                self.free_since = self.free_since or now
                self.busy_since = 0.0
            if not self.paused_for_load and busy and now - self.busy_since >= p["pause_after_seconds"]:
                self.paused_for_load = True
            elif self.paused_for_load and not busy and now - self.free_since >= p["resume_after_seconds"]:
                self.paused_for_load = False
            if self.paused_for_load:
                return False, f"Last durch andere Programme (GPU {gpu:.0f} %, CPU {self.cpu_others:.0f} %)"
            return True, f"frei (GPU {gpu:.0f} %, CPU {self.cpu_others:.0f} % durch andere)"
        cpu = self.cpu_others
        if not own_running and cpu > p["pause_cpu_percent"]:
            return False, f"CPU {cpu:.0f} % belegt"
        if p["mode"] == "always":
            return True, "immer"
        if p["night_enabled"] and _in_window(p["night_from"], p["night_to"]):
            return True, "Nachtfenster"
        idle = system.idle_seconds()
        if idle >= p["idle_minutes"] * 60:
            return True, f"Leerlauf seit {idle / 60:.0f} min"
        return False, f"in Benutzung (Eingabe vor {idle:.0f} s)"


# --------------------------------------------------------------------------- Ausführung

WHAT = {"alles": "Bilder + Video", "bilder": "Nur Bilder", "video": "Nur Video", "ansicht": "Nur diese Ansicht",
        "ansichtvideo": "Video dieser Ansicht", "shop": "Shop-Fotos"}


def desk_variants(mood: str) -> list[str]:
    """Stimmung + ihr Gegenstück mit der anderen Tischplatte (z. B. gaming <-> gaming_weiss),
    soweit das Preset existiert. Für „Auto rendern“: jede Tischplatte bekommt alle Bilder und Videos."""
    base = mood[:-len("_weiss")] if mood.endswith("_weiss") else mood
    out = []
    for m in (base, base + "_weiss"):
        if (ROOT / "presets" / "moods" / f"{m}.json").is_file() and m not in out:
            out.append(m)
    return out or [mood]


def render_what(s: dict) -> str:
    """Was für einen Auftrag gerendert wird: alles | bilder | video | ansicht (nur eigene Ansicht(en))."""
    w = s.get("what")
    if w in ("ansicht", "ansichtvideo") and not s.get("custom_views"):
        w = "bilder"                       # ohne gespeicherte Ansicht gäbe es nichts zu rendern
    if w in WHAT:
        return w
    return "alles" if s.get("video") else "bilder"


def render_command(cfg: dict, job: Job, source: str | None = None) -> list[str]:
    s = job.settings
    # --python-exit-code: ein Python-Fehler im Skript beendet Blender mit 1 statt 0 (sonst "fertig" ohne Bilder)
    cmd = [cfg["blender"], "-b", "--factory-startup", "--python-exit-code", "1", "-P", str(RENDER_PY), "--",
           "--input", source or job.source, "--output", cfg["output"], "--skip-existing",
           "--mood", s["mood"], "--layouts", s["layouts"], "--views", s["views"],
           "--format", s["format"], "--quality", s["quality"], "--bed", s["bed"],
           "--printer", s["printer"], "--nozzle", str(s["nozzle"])]
    what = render_what(s)
    vlay = ["--video-layout", s.get("video_layout") or "stable"]
    if s.get("res") == "1080":
        cmd += ["--long-edge", "1920"]
    if s.get("explode_seed") not in (None, 5):
        cmd += ["--explode-seed", str(int(s["explode_seed"]))]
    if what == "alles":
        cmd += ["--video", "turntable", "--with-images"] + vlay
    elif what == "video":
        cmd += ["--video", "turntable"] + vlay
    elif what == "ansicht":
        cmd += ["--only-custom"]
    elif what == "ansichtvideo":
        cmd += ["--custom-video"]
    elif what == "shop":
        cmd += ["--shop-set", json.dumps(cfg.get("shop") or {}, separators=(",", ":"), ensure_ascii=False)]
    if s.get("filament"):
        cmd += ["--filament", s["filament"]]
    if s.get("layer_height"):
        cmd += ["--layer-height", str(s["layer_height"])]
    if s.get("process"):
        cmd += ["--process", s["process"]]
    if s.get("walls"):
        cmd += ["--walls", str(int(s["walls"]))]
    if s.get("infill") not in (None, ""):
        cmd += ["--infill", str(s["infill"])]
    for kv in (s.get("extra") or "").split():
        cmd += ["--set", kv]
    cmd += ["--distances", s.get("distances") or "normal", "--distance-var", str(s.get("distance_var", 15))]
    if s.get("print_rot"):
        cmd += ["--print-rot", json.dumps(s["print_rot"], separators=(",", ":"))]
    if s.get("custom_views"):
        cmd += ["--custom-views", json.dumps(s["custom_views"], separators=(",", ":"))]
    return cmd


# --------------------------------------------------------------------------- Ausweichordner

def map_path(path: str, mapping: dict) -> str | None:
    """Pfad über eine Umleitung {Original-Ordner: Ausweich-Ordner} abbilden (None = keine passt)."""
    np_ = os.path.normcase(os.path.normpath(path))
    for orig, alt in mapping.items():
        no = os.path.normcase(os.path.normpath(orig))
        if np_ == no or np_.startswith(no.rstrip("\\/") + os.sep):
            return os.path.normpath(os.path.join(alt, os.path.relpath(path, orig)))
    return None


class Reach:
    """Ist ein Ordner erreichbar? Ein NAS, das offline ist, kann Sekunden blockieren -> Ergebnis 30 s merken."""

    def __init__(self, ttl: float = 30.0):
        self.ttl, self.cache = ttl, {}

    def __call__(self, path: str, create: bool = False) -> bool:
        t, ok = self.cache.get(path, (0.0, False))
        if time.time() - t < self.ttl:
            return ok
        try:
            if create:
                Path(path).mkdir(parents=True, exist_ok=True)
            ok = Path(path).is_dir()
        except OSError:
            ok = False
        self.cache[path] = (time.time(), ok)
        return ok


class Runner(threading.Thread):
    """Arbeitet die Aufträge ab: startet Blender mit niedriger Priorität, hält es an, wenn die
    Leistung gebraucht wird, und setzt es fort (bzw. startet neu, ohne fertige Bilder zu wiederholen)."""

    def __init__(self, store: JobStore, on_change=None):
        super().__init__(daemon=True)
        self.store = store
        self.on_change = on_change or (lambda *a: None)
        self.gate = PowerGate()
        self.cfg = load_config()
        self.proc: subprocess.Popen | None = None
        self.job: Job | None = None
        self.paused_since = 0.0
        self.status = "bereit"
        self._user_paused = PAUSE_FILE.exists()   # Knopf "Pause" in der Oberfläche (gespeichert)
        if self._user_paused:
            log("Von Hand pausiert (vor dem Neustart) – bleibt pausiert, bis Pause wieder gelöst wird")
        self.force_run = False            # Knopf "Jetzt rendern": Leistungsregeln ignorieren
        self._stop = threading.Event()
        self.last_line = ""
        self.pre_start = None             # Rückruf vor jedem Auftragsstart; True = Start abbrechen (z. B. Neustart nach Update)
        # Ausweichordner: vorübergehend (bis zum Neustart) – dauerhafte stehen in der Konfiguration
        self.tmp_output: str | None = None
        self.tmp_source_map: dict[str, str] = {}
        self.problem: tuple[str, str] | None = None   # ("output"|"source", Ordner) -> Oberfläche fragt nach
        self.problem_wait: set[str] = set()           # "Warten" gewählt: nicht erneut fragen, bis wieder erreichbar
        self.reach = Reach()

    @property
    def user_paused(self) -> bool:
        return self._user_paused

    @user_paused.setter
    def user_paused(self, on: bool) -> None:
        on = bool(on)
        if on != self._user_paused:
            try:
                if on:
                    PAUSE_FILE.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
                else:
                    PAUSE_FILE.unlink(missing_ok=True)
            except OSError:
                pass
        self._user_paused = on

    def stop(self):
        self._stop.set()
        self._kill()

    def _kill(self):
        if self.proc and self.proc.poll() is None:
            try:
                system.resume(self.proc.pid)
            except Exception:
                pass
            self.proc.kill()

    def prioritize(self, jobs: list[Job]) -> None:
        """Knopf "Jetzt rendern" mit Auswahl: diese Aufträge ganz nach vorn und sofort starten.
        Ein anderer laufender Auftrag wird unterbrochen und kommt direkt danach wieder dran
        (--skip-existing: fertige Bilder bleiben, nur das angefangene Bild wird neu gerendert)."""
        jobs = [j for j in jobs if j is not self.job or self.paused_since]
        if not jobs:
            self.user_paused, self.force_run = False, True
            return
        cur = self.job
        interrupt = cur is not None and all(j is not cur for j in jobs)
        with self.store.lock:
            for j in jobs:
                if j is not cur:
                    j.state, j.message = "wartend", "vorgezogen"
            ids = {id(j) for j in jobs}
            head = list(jobs) + ([cur] if interrupt else [])
            ids |= {id(cur)} if interrupt else set()
            self.store.jobs[:] = head + [j for j in self.store.jobs if id(j) not in ids]
        self.user_paused, self.force_run = False, True
        if interrupt:
            cur.state, cur.message = "wartend", "unterbrochen – geht nach dem vorgezogenen Auftrag weiter"
            log(f"Unterbrochen für vorgezogenen Auftrag: {cur.name}")
            self._kill()
        self.store.save()

    def restart_current(self, message: str) -> None:
        """Laufenden Auftrag beenden und sofort von vorn starten (z. B. in anderer Auflösung)."""
        cur = self.job
        if cur is None:
            return
        with self.store.lock:
            cur.state, cur.message = "wartend", message
            cur.images = cur.planned = cur.img_timed = 0
            cur.img_secs = 0.0
            self.store.jobs[:] = [cur] + [j for j in self.store.jobs if j is not cur]
        self.user_paused, self.force_run = False, True
        log(f"Neu gestartet: {cur.name} – {message}")
        self._kill()
        self.store.save()

    def effective(self, cfg: dict) -> dict:
        """Konfiguration mit den Ausweichordnern dieser Sitzung."""
        cfg = dict(cfg)
        if self.tmp_output:
            cfg["output"] = self.tmp_output
        smap = dict(cfg.get("source_map", {}))
        smap.update(self.tmp_source_map)
        cfg["_source_map"] = smap
        w = dict(cfg["watch"])
        w["folders"] = [map_path(f, smap) or f for f in w.get("folders", [])]
        cfg["watch"] = w
        return cfg

    def _report(self, kind: str, folder: str) -> None:
        if folder in self.problem_wait or (self.problem and self.problem[1] == folder):
            return
        if self.problem is None:
            log(f"Nicht erreichbar ({'Ziel' if kind == 'output' else 'Quelle'}): {folder}")
            self.problem = (kind, folder)
            self.on_change()

    def _ok(self, folder: str, create=False) -> bool:
        ok = self.reach(folder, create)
        if ok:
            self.problem_wait.discard(folder)
            if self.problem and self.problem[1] == folder:
                self.problem = None
        return ok

    def _source_root(self, src: str) -> str:
        """Überwachter Ordner, aus dem die Datei stammt – sonst ihr eigener Ordner."""
        n = os.path.normcase(src)
        for f in load_config()["watch"].get("folders", []):
            if n.startswith(os.path.normcase(f).rstrip("\\/") + os.sep):
                return f
        return str(Path(src).parent)

    def resolve_source(self, job: Job, cfg: dict) -> str | None:
        """Datei des Auftrags, notfalls im Ausweichordner. None = (noch) nicht erreichbar."""
        alt = map_path(job.source, cfg.get("_source_map", {}))
        for cand in ([alt] if alt else []) + [job.source]:
            if os.path.isfile(cand):
                return cand
        root = self._source_root(job.source)
        if not self._ok(root):
            self._report("source", root)
        return None

    def next_startable(self, cfg: dict) -> tuple[Job, str] | tuple[None, None]:
        with self.store.lock:
            waiting = [j for j in self.store.jobs if j.state == "wartend"]
        for j in waiting:
            src = self.resolve_source(j, cfg)
            if src:
                return j, src
            if os.path.isdir(str(Path(j.source).parent)) or self._ok(self._source_root(j.source)):
                # Ordner da, Datei weg -> echter Fehler, nicht ewig warten
                j.state, j.finished, j.message = "fehler", time.time(), f"FEHLER: Datei nicht gefunden: {j.source}"
                log(j.message)
                self.store.save()
            elif not j.message.startswith("Quelle"):
                j.message = "Quelle nicht erreichbar – wartet"
        return None, None

    def cancel_current(self, state: str = "abgebrochen"):
        if self.job:
            self.job.state = state
            self._kill()

    def _reader(self, proc: subprocess.Popen, job: Job):
        for line in proc.stdout:
            line = line.rstrip()
            if not line or line.startswith("Fra:"):
                continue
            if line.startswith("Schritt: "):
                txt, _, pct = line[9:].partition(" | ")
                job.phase, job.phase_t0 = txt.strip(), time.time()
                try:
                    job.phase_pct = float(pct) if pct else -1.0
                except ValueError:
                    job.phase_pct = -1.0
                self.on_change()
                continue
            if line.startswith("Geplant:"):
                m = re.search(r"(\d+)", line)
                if m:
                    job.planned += int(m.group(1))
            m = re.match(r"Video \S+: (\d+) Frames", line)
            if m:
                job.video_frames, job.video_done, job.video_t0 = int(m.group(1)), 0, time.time()
            elif "Video append frame" in line:
                job.video_done += 1
                if job.video_done % 5 == 0:
                    self.on_change()
            if line.startswith("Bild "):
                job.images += 1
                m = re.search(r"([\d.]+) s$", line)
                if m:
                    job.img_secs += float(m.group(1))
                    job.img_timed += 1
            if line.startswith(("Bild ", "Geplant", "FEHLER", "Mood", "Baugruppe", "Teil ", "Anordnung", "Gesliced",
                                "Slicen", "STEP", "  [", "Druckplatte", "Geometrie")):
                self.last_line = line.strip()
                job.message = self.last_line
                self.on_change()
            log(f"[{job.name}] {line}")

    def run(self):
        while not self._stop.is_set():
            self.cfg = self.effective(load_config())
            alive = self.proc is not None and self.proc.poll() is None
            allowed, why = self.gate.check(self.cfg, own_running=alive, own_pid=self.proc.pid if alive else None)
            if self.user_paused:
                allowed, why = False, "von Hand pausiert"
            elif self.force_run:
                allowed, why = True, "von Hand gestartet"
            running = self.proc is not None and self.proc.poll() is None

            if running:
                if not allowed and not self.paused_since:
                    system.suspend(self.proc.pid)
                    self.paused_since = time.time()
                    self.job.state = "pausiert"
                    log(f"Pause ({why}): {self.job.name}")
                elif allowed and self.paused_since:
                    system.resume(self.proc.pid)
                    self.paused_since = 0.0
                    self.job.state = "läuft"
                    log(f"Weiter ({why}): {self.job.name}")
                elif self.paused_since and time.time() - self.paused_since > \
                        self.cfg["power"]["release_gpu_after_minutes"] * 60:
                    # lange Pause: Blender beenden, GPU-Speicher freigeben; später mit --skip-existing weiter
                    log(f"Lange Pause, Blender beendet (GPU frei): {self.job.name}")
                    self.job.state = "wartend"
                    self.job.message = "unterbrochen – wird fortgesetzt"
                    self._kill()
                    self.proc.wait()
                    self.proc, self.job, self.paused_since = None, None, 0.0
            elif self.proc is not None:
                rc = self.proc.wait()
                if self.job.state not in ("abgebrochen", "wartend", SKIPPED):
                    self.job.state = "fertig" if rc == 0 else "fehler"
                    if rc != 0 and not self.job.message.startswith("FEHLER"):
                        self.job.message = f"Blender-Rückgabewert {rc}: {self.last_line}"
                self.job.finished = time.time()
                log(f"Auftrag {self.job.state}: {self.job.name}")
                self.proc, self.job, self.paused_since = None, None, 0.0
                self.force_run = False if self.store.next_waiting() is None else self.force_run
                self.store.save()
            elif allowed and self.store.next_waiting() is not None:
                if not self._ok(self.cfg["output"], create=True):
                    self._report("output", self.cfg["output"])
                    why = "Zielordner nicht erreichbar"
                else:
                    job, src = self.next_startable(self.cfg)
                    if job is not None:
                        if self.pre_start and self.pre_start():
                            continue
                        self._start(job, src)
                    else:
                        why = "Quelle nicht erreichbar"
            if time.time() - getattr(self, "_scan_t", 0) >= 60:      # auch während eines Renders nach neuen Dateien sehen
                self._scan_t = time.time()
                for f in self.cfg["watch"]["folders"] if self.cfg["watch"]["enabled"] else []:
                    if not self._ok(f):
                        self._report("source", f)
                scan_folders(self.cfg, self.store)
            self.status = (f"rendert {self.job.name}" if self.job and not self.paused_since
                           else f"pausiert: {why}" if self.job else f"wartet ({why})")
            self.on_change()
            self._stop.wait(2.0)

    def _start(self, job: Job, source: str | None = None):
        b = find_blender(self.cfg.get("blender"))
        if not b:
            job.state, job.finished = "fehler", time.time()
            job.message = ("FEHLER: Blender nicht gefunden. Setup erneut ausführen (lädt Blender automatisch) "
                           "oder unter Render-Einstellungen den Pfad zu blender.exe angeben.")
            log(job.message)
            self.store.save()
            return
        self.cfg["blender"] = b
        # Noch nichts gerendert: immer in der aktuell eingestellten Auflösung (Standard 4K) starten,
        # egal was beim Hinzufügen galt
        if job.images == 0:
            try:
                job.settings["res"] = load_config().get("render", {}).get("res", "4k")
            except Exception:
                job.settings["res"] = "4k"
        cmd = render_command(self.cfg, job, source)
        if source and source != job.source:
            log(f"Quelle aus Ausweichordner: {source}")
        log("Start: " + " ".join(cmd))
        # PYTHONUNBUFFERED: sonst kommen die Meldungen aus Blender erst am Ende des Auftrags an
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", PRINTRENDER_LIVE=str(LIVE_FILE))
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     encoding="utf-8", errors="replace", cwd=str(ROOT), env=env,
                                     creationflags=system.CREATE_NO_WINDOW | system.BELOW_NORMAL_PRIORITY_CLASS)
        self.job = job
        job.state = "läuft"
        job.images = 0
        job.phase, job.phase_pct, job.phase_t0 = "Blender starten", -1.0, time.time()
        job.planned = job.img_timed = job.video_frames = job.video_done = 0
        job.img_secs = 0.0
        job.started = time.time()
        job.message = "startet …"
        self.store.save()
        threading.Thread(target=self._reader, args=(self.proc, job), daemon=True).start()


def output_dir_for(cfg: dict, job: Job) -> Path:
    return Path(cfg["output"]) / Path(job.source).name.split(".")[0]


def image_dir_for(cfg: dict, job: Job) -> Path:
    """Ordner, in den der Render dieses Auftrags schreibt (wie render.py: <Teil>/<Mood>-<Material/Filament>)."""
    import re
    s = job.settings
    if render_what(s) == "shop":
        return output_dir_for(cfg, job) / "Shop"
    tag = s.get("material") or re.sub(r"[^a-z0-9]+", "_", (s.get("filament") or "").lower()).strip("_")
    return output_dir_for(cfg, job) / (s.get("mood", "") + (f"-{tag}" if tag else "") +
                                       ("-1080p" if s.get("res") == "1080" else ""))
