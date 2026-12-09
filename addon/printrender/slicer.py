"""Unge-slicte Modelle (STEP/STL/OBJ/3MF ohne G-Code) im Hintergrund mit Bambu Studio slicen.

Reines Python (kein bpy). Ablauf:
1. System-Profile von Bambu Studio lesen (resources/profiles/BBL), ``inherits``-Ketten auflösen.
2. Drucker + Düse -> Maschinenprofil; Prozessprofil passend zur Schichthöhe; Filamentprofil.
3. Eigene Werte (Schichthöhe, Wände, Füllung, ...) überschreiben, als vollständige JSON schreiben.
4. ``bambu-studio.exe`` per CLI: ausrichten, anordnen, slicen, ``*.gcode.3mf`` exportieren.

CLI-Parameter geprüft an Bambu Studio 2.x (Optionsnamen aus BambuStudio.dll):
``--orient``, ``--arrange``, ``--load-settings "machine;process"``, ``--load-filaments``,
``--slice 0``, ``--export-3mf``, ``--outputdir``.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

STUDIO_DIRS = [Path(os.environ.get("BAMBU_STUDIO", r"C:\Program Files\Bambu Studio")),
               Path(r"C:\Program Files (x86)\Bambu Studio")]
SLICEABLE = {".step", ".stp", ".stl", ".obj", ".3mf"}

# Kurzbezeichnungen für --printer
PRINTERS = {
    "x1c": "X1 Carbon", "x1": "X1", "x1e": "X1E", "p1s": "P1S", "p1p": "P1P", "p2s": "P2S",
    "a1": "A1", "a1m": "A1 mini", "a1mini": "A1 mini", "a2l": "A2L", "h2d": "H2D", "h2dp": "H2D Pro",
    "h2s": "H2S", "h2c": "H2C", "x2d": "X2D",
}
# bevorzugte Prozess-Varianten je Schichthöhe (Reihenfolge = Priorität)
QUALITY_ORDER = ("Standard", "Optimal", "Fine", "Draft", "Extra Draft", "High Quality", "Strength",
                 "Extra Fine")


class SliceError(RuntimeError):
    pass


def studio_exe() -> Path:
    for d in STUDIO_DIRS:
        exe = d / "bambu-studio.exe"
        if exe.is_file():
            return exe
    raise SliceError("Bambu Studio nicht gefunden (Umgebungsvariable BAMBU_STUDIO auf den "
                     "Installationsordner setzen)")


def profile_dir() -> Path:
    return studio_exe().parent / "resources" / "profiles" / "BBL"


def needs_slicing(path: str | Path) -> bool:
    p = Path(path)
    ext = p.suffix.lower()
    if ext not in SLICEABLE:
        return False
    if ext != ".3mf":
        return True
    with zipfile.ZipFile(p) as z:
        return not any(n.startswith("Metadata/plate_") and n.endswith(".gcode") for n in z.namelist())


# --------------------------------------------------------------------------- Profile

class Profiles:
    def __init__(self, root: Path | None = None):
        self.root = root or profile_dir()
        self.files: dict[str, Path] = {}
        self.kind: dict[str, str] = {}
        for sub in ("machine", "process", "filament"):
            for f in (self.root / sub).glob("*.json"):
                try:
                    name = json.loads(f.read_text(encoding="utf-8")).get("name")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if name:
                    self.files[name] = f
                    self.kind[name] = sub
        self._cache: dict[str, dict] = {}

    def raw(self, name: str) -> dict:
        return json.loads(self.files[name].read_text(encoding="utf-8"))

    def resolve(self, name: str) -> dict:
        """Profil mit allen geerbten Werten (Eltern zuerst, Kind überschreibt)."""
        if name in self._cache:
            return dict(self._cache[name])
        d = self.raw(name)
        parent = d.get("inherits")
        out = self.resolve(parent) if parent and parent in self.files else {}
        out.update(d)
        out.pop("inherits", None)
        self._cache[name] = out
        return dict(out)

    def instances(self, kind: str) -> list[str]:
        return [n for n, k in self.kind.items() if k == kind and self.raw(n).get("instantiation") == "true"]

    # ----------------------------------------------------------------- Auswahl
    def machine(self, printer: str, nozzle: float) -> str:
        model = PRINTERS.get(printer.lower().replace(" ", ""), printer)
        name = f"Bambu Lab {model} {nozzle:g} nozzle"
        if name not in self.files:
            avail = sorted({n.split(" nozzle")[0].rsplit(" ", 1)[0].replace("Bambu Lab ", "")
                            for n in self.instances("machine")})
            raise SliceError(f"Kein Profil '{name}'. Drucker: {', '.join(avail)}; Düsen: 0.2, 0.4, 0.6, 0.8")
        return name

    def process(self, machine: str, layer_height: float | None, quality: str | None = None) -> str:
        cands = []
        for n in self.instances("process"):
            if machine not in (self.raw(n).get("compatible_printers") or []):
                continue
            lh = float(self.resolve(n).get("layer_height", 0) or 0)
            cands.append((n, lh))
        if not cands:
            raise SliceError(f"Kein Prozessprofil für {machine}")
        if layer_height is None:
            default = self.resolve(machine).get("default_print_profile")
            if default in dict(cands):
                return default
            layer_height = 0.2

        def score(c):
            n, lh = c
            q = next((i for i, w in enumerate(QUALITY_ORDER) if f" {w} @" in n), len(QUALITY_ORDER))
            if quality and quality.lower() in n.lower():
                q = -1
            return (abs(lh - layer_height), q)
        return min(cands, key=score)[0]

    def filament(self, machine: str, query: str = "Bambu PLA Basic") -> str:
        q = query.lower()
        cands = [n for n in self.instances("filament")
                 if machine in (self.raw(n).get("compatible_printers") or [])]
        exact = [n for n in cands if n.lower().split(" @")[0] == q]
        part = [n for n in cands if q in n.lower()]
        hit = exact or part
        if not hit:
            generic = [n for n in cands if n.lower().startswith("generic pla")]
            if not generic:
                raise SliceError(f"Kein Filamentprofil '{query}' für {machine}")
            hit = generic
        return sorted(hit, key=len)[0]


# --------------------------------------------------------------------------- Einstellungen

@dataclass
class SliceSettings:
    printer: str = "X1C"
    nozzle: float = 0.4
    layer_height: float | None = None       # None = Standard des Druckers
    quality: str | None = None              # z. B. "Fine", "Strength"
    filament: str = "Bambu PLA Basic"
    walls: int | None = None
    infill: float | None = None             # Prozent
    top_layers: int | None = None
    bottom_layers: int | None = None
    line_width: float | None = None         # mm (äussere + innere Wände)
    seam: str | None = None                 # aligned | back | nearest | random
    supports: bool | None = None
    orient: bool = True
    extra: dict = field(default_factory=dict)   # beliebige Bambu-Schlüssel, z. B. {"ironing_type": "top"}

    def overrides(self) -> dict:
        o = {}
        if self.layer_height is not None:
            o["layer_height"] = self.layer_height
        if self.walls is not None:
            o["wall_loops"] = self.walls
        if self.infill is not None:
            o["sparse_infill_density"] = f"{self.infill:g}%"
        if self.top_layers is not None:
            o["top_shell_layers"] = self.top_layers
        if self.bottom_layers is not None:
            o["bottom_shell_layers"] = self.bottom_layers
        if self.line_width is not None:
            o["outer_wall_line_width"] = o["inner_wall_line_width"] = self.line_width
        if self.seam:
            o["seam_position"] = self.seam
        if self.supports is not None:
            o["enable_support"] = int(self.supports)
        o.update(self.extra)
        return o


def _coerce(old, new):
    """Wert im Format des Profils (Bambu speichert Strings, oft als Liste je Extruder)."""
    if isinstance(old, list):
        return [str(new)] * max(1, len(old))
    return str(new)


MACHINE_KEEP = ("printable_height", "printable_area", "bed_exclude_area", "extruder_printable_height",
                "extruder_clearance_height_to_lid", "extruder_clearance_height_to_rod",
                "extruder_clearance_radius", "extruder_clearance_max_radius", "nozzle_diameter",
                "bed_custom_texture", "bed_custom_model")


def build_profiles(s: SliceSettings, work: Path, prof: Profiles | None = None) -> tuple[list[Path], Path, dict]:
    """Benutzer-Presets wie aus Bambu Studio exportiert: ``inherits`` = System-Preset, dazu nur die
    geänderten Werte. (Vollständig aufgelöste Kopien lehnt die CLI als "nicht kompatibel" ab.)"""
    prof = prof or Profiles()
    m_name = prof.machine(s.printer, s.nozzle)
    p_name = prof.process(m_name, s.layer_height, s.quality)
    f_name = prof.filament(m_name, s.filament)
    full = {"machine": prof.resolve(m_name), "process": prof.resolve(p_name), "filament": prof.resolve(f_name)}
    user = {k: {} for k in full}
    unknown = []
    for k, v in s.overrides().items():
        kind = next((t for t in ("process", "machine", "filament") if k in full[t]), None)
        if kind is None:
            unknown.append(k)
            kind = "process"
            user[kind][k] = str(v)
        else:
            user[kind][k] = _coerce(full[kind][k], v)
    paths = {}
    # Maschine: Kopie der System-Datei (Name/inherits bleiben, sonst "nicht kompatibel"), dazu die
    # Bauraum-Werte aus dem Basisprofil ausdrücklich: die CLI löst sie nicht auf und rechnet sonst
    # mit 100 mm Druckhöhe -> jedes höhere Teil "has no object fully inside" (Code -50).
    m_file = json.loads(prof.files[m_name].read_text(encoding="utf-8"))
    for k in MACHINE_KEEP:
        if k not in m_file and k in full["machine"]:
            m_file[k] = full["machine"][k]
    m_file.update(user["machine"])
    work.mkdir(parents=True, exist_ok=True)
    (work / "machine.json").write_text(json.dumps(m_file, indent=1, ensure_ascii=False), encoding="utf-8")
    for kind, base in (("machine", m_name), ("process", p_name), ("filament", f_name)):
        if kind == "machine":
            paths[kind] = work / "machine.json"
            continue
        if not user[kind]:
            paths[kind] = prof.files[base]            # unverändert: System-Datei direkt
            continue
        d = {"type": kind, "name": f"{base} (print-render)", "inherits": base, "from": "User",
             "instantiation": "true", **user[kind]}
        if kind != "machine":
            d["compatible_printers"] = [m_name]
        f = work / f"{kind}.json"
        f.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
        paths[kind] = f
    info = {"machine": m_name, "process": p_name, "filament": f_name,
            "layer_height": float(user["process"].get("layer_height", full["process"].get("layer_height", 0)) or 0),
            "overrides": s.overrides(), "unknown_keys": unknown}
    return [paths["machine"], paths["process"]], paths["filament"], info


# --------------------------------------------------------------------------- STEP

OCP_PYTHONS = [os.environ.get("PRINTRENDER_OCP_PYTHON", ""),
               str(Path(os.environ.get("LOCALAPPDATA", "")) / "Splitwerk" / "venv" / "Scripts" / "python.exe")]


def ocp_python() -> str:
    """Python mit OpenCASCADE (cadquery-ocp) zum Vernetzen von STEP."""
    import sys
    for cand in [sys.executable] + [c for c in OCP_PYTHONS if c]:
        if not Path(cand).is_file():
            continue
        r = subprocess.run([cand, "-I", "-c", "import OCP.STEPControl"], capture_output=True)
        if r.returncode == 0:
            return cand
    raise SliceError("STEP braucht OpenCASCADE: 'pip install cadquery-ocp' in einer Python-3.12-Umgebung "
                     "und deren python.exe in PRINTRENDER_OCP_PYTHON eintragen.")


def step_to_stl(src: Path, dst: Path, deflection: float = 0.005, log=print) -> Path:
    tool = Path(__file__).resolve().parents[2] / "tools" / "step_to_stl.py"
    t = time.perf_counter()
    r = subprocess.run([ocp_python(), "-I", str(tool), str(src), str(dst), "--deflection", str(deflection)],
                       capture_output=True, text=True, errors="replace")
    if r.returncode != 0 or not dst.is_file():
        raise SliceError(f"STEP-Vernetzung fehlgeschlagen: {(r.stderr or r.stdout).strip()[-400:]}")
    log(f"STEP vernetzt ({dst.stat().st_size / 1e6:.1f} MB STL, {time.perf_counter() - t:.1f} s)")
    return dst


def slice_model(model: str | Path, s: SliceSettings, out_dir: Path, log=print,
                timeout: int = 1800, settings_key: str | None = None) -> Path:
    """Modell slicen; Rückgabe: Pfad der erzeugten ``*.gcode.3mf``."""
    model = Path(model).resolve()
    if not model.is_file():
        raise SliceError(f"Datei nicht gefunden: {model}")
    out_dir = Path(out_dir).resolve()
    work = out_dir / "_slice"
    if work.exists():
        shutil.rmtree(work)
    settings, filament, info = build_profiles(s, work)
    log(f"Slicen mit Bambu Studio: {info['machine']} | {info['process']} | {info['filament']}"
        + (f" | geändert: {info['overrides']}" if info["overrides"] else ""))
    if info["unknown_keys"]:
        log(f"Hinweis: unbekannte Einstellungen (unverändert weitergegeben): {info['unknown_keys']}")
    out = out_dir / f"{model.stem}.gcode.3mf"
    out_dir.mkdir(parents=True, exist_ok=True)
    if model.suffix.lower() in (".step", ".stp"):
        model = step_to_stl(model, work / f"{model.stem}.stl", log=log)
    cmd = [str(studio_exe()),
           "--orient", "1" if s.orient else "0", "--arrange", "1",
           "--load-settings", ";".join(str(p) for p in settings),
           "--load-filaments", str(filament),
           "--slice", "0", "--outputdir", str(work),
           "--export-3mf", out.name, str(model)]
    t = time.perf_counter()
    r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, cwd=work)
    produced = work / out.name
    if r.returncode != 0 or not produced.is_file():
        tail = (r.stdout + r.stderr).strip().splitlines()[-15:]
        raise SliceError(f"Bambu Studio meldet Fehler (Code {r.returncode}).\n" + "\n".join(tail)
                         + f"\nBefehl: {' '.join(cmd)}")
    shutil.move(str(produced), out)
    info["settings"] = settings_key or repr(s)
    (work / "slice_info.json").write_text(json.dumps(info, indent=1, ensure_ascii=False), encoding="utf-8")
    log(f"Gesliced in {time.perf_counter() - t:.0f} s -> {out}")
    if needs_slicing(out):
        raise SliceError("Export enthält keinen G-Code – Slicing fehlgeschlagen")
    return out
