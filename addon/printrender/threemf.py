"""Bambu-Studio-.3mf einlesen (reines Python, kein bpy).

Eine .3mf ist ein ZIP. Gesliced (``*.gcode.3mf``) enthält sie ``Metadata/plate_<n>.gcode``.
Von dort lesen wir:

* G-Code je Platte
* benutzte Filamente je Platte (``Metadata/slice_info.config``): Typ, Farbe, Tray-ID
* Druckeinstellungen (``Metadata/project_settings.config``, JSON): Schichthöhe,
  Linienbreiten, Drucker, Düse, Filament-Profilnamen/-Hersteller
* Objekt-Bounding-Boxes je Platte (``Metadata/plate_<n>.json``)

Achtung: ``project_settings`` listet *alle* Filamente des Projekts, auch unbenutzte.
Welche wirklich gedruckt werden, steht nur in ``slice_info``.
"""
from __future__ import annotations

import json
import re
import zipfile
from dataclasses import dataclass, field, asdict
from pathlib import Path
import xml.etree.ElementTree as ET

_PLATE_GCODE_RE = re.compile(r"^Metadata/plate_(\d+)\.gcode$")


class ThreeMFError(Exception):
    """Datei ist keine lesbare Bambu-3MF."""


@dataclass
class Filament:
    """Ein Filament-Slot (Index 0-basiert = Werkzeugnummer im G-Code)."""
    index: int
    type: str                      # z. B. "PLA", "PETG", "ASA", "PA-CF"
    colour: str                    # "#RRGGBB" oder "#RRGGBBAA"
    settings_id: str = ""          # Profilname, z. B. "Bambu PETG HF @BBL X1C"
    vendor: str = ""
    tray_info_idx: str = ""        # Bambu-Filament-ID, z. B. "GFB00"
    used_g: float | None = None
    used_m: float | None = None

    @property
    def rgba(self) -> tuple[float, float, float, float]:
        """Farbe als sRGB-Tupel 0..1 (noch nicht linearisiert)."""
        return parse_hex_colour(self.colour)


@dataclass
class ObjectInfo:
    id: int
    name: str
    bbox: tuple[float, float, float, float]   # xmin, ymin, xmax, ymax (mm, Plattenkoordinaten)
    layer_height: float | None = None


@dataclass
class Plate:
    index: int                      # 1-basiert wie in Bambu Studio
    gcode_path: str                 # Pfad im ZIP
    filaments: list[Filament] = field(default_factory=list)   # nur benutzte
    objects: list[ObjectInfo] = field(default_factory=list)
    support_used: bool | None = None
    print_time_s: float | None = None
    weight_g: float | None = None


@dataclass
class PrintSettings:
    layer_height: float | None = None
    initial_layer_height: float | None = None
    line_width: float | None = None
    outer_wall_line_width: float | None = None
    inner_wall_line_width: float | None = None
    top_surface_line_width: float | None = None
    nozzle_diameter: float | None = None
    printer_model: str = ""
    print_profile: str = ""
    seam_position: str = ""
    bed_size: tuple[float, float] | None = None
    bed_type: str = ""            # z. B. "Textured PEI Plate", "High Temp Plate"


@dataclass
class ProjectInfo:
    path: str
    name: str                       # Teilname für output/<teilname>/
    sliced: bool
    plates: list[Plate]
    all_filaments: list[Filament]   # alle Slots aus project_settings
    settings: PrintSettings
    slicer_version: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------------------- Hilfen

def parse_hex_colour(s: str) -> tuple[float, float, float, float]:
    h = (s or "").strip().lstrip("#")
    if len(h) not in (6, 8) or not re.fullmatch(r"[0-9a-fA-F]+", h):
        return (0.5, 0.5, 0.5, 1.0)   # unbekannt -> neutrales Grau
    vals = [int(h[i:i + 2], 16) / 255.0 for i in range(0, len(h), 2)]
    if len(vals) == 3:
        vals.append(1.0)
    return tuple(vals)  # type: ignore[return-value]


def _first(v):
    """project_settings speichert viele Werte als Liste von Strings."""
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _float(v) -> float | None:
    v = _first(v)
    if v is None or v == "":
        return None
    try:
        return float(str(v).rstrip("%"))
    except ValueError:
        return None


def _list(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, list):
        return [str(x) for x in v]
    return [x.strip() for x in str(v).split(";")]


def _bed_size(area) -> tuple[float, float] | None:
    try:
        pts = [tuple(float(c) for c in p.split("x")) for p in _list(area)]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (max(xs) - min(xs), max(ys) - min(ys))
    except (ValueError, IndexError):
        return None


def part_name_from_path(path: str | Path) -> str:
    name = Path(path).name
    for suffix in (".gcode.3mf", ".3mf"):
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return Path(path).stem


# --------------------------------------------------------------------------- Leser

class BambuProject:
    """Offene Bambu-3MF. Nutzung::

        with BambuProject("teil.gcode.3mf") as p:
            info = p.info
            gcode = p.read_gcode(1)
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        try:
            self._zip = zipfile.ZipFile(self.path)
        except (zipfile.BadZipFile, FileNotFoundError, IsADirectoryError) as e:
            raise ThreeMFError(f"Keine lesbare 3MF-Datei: {self.path} ({e})") from e
        self._names = set(self._zip.namelist())
        self.info = self._read_info()

    # Kontextmanager
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self._zip.close()

    # ------------------------------------------------------------------ öffentlich

    def read_gcode(self, plate: int = 1) -> str:
        p = self._plate(plate)
        return self._zip.read(p.gcode_path).decode("utf-8", errors="replace")

    def iter_gcode_lines(self, plate: int = 1):
        """Zeilenweise lesen, ohne den ganzen G-Code als einen String zu halten."""
        p = self._plate(plate)
        with self._zip.open(p.gcode_path) as fh:
            for raw in fh:
                yield raw.decode("utf-8", errors="replace").rstrip("\r\n")

    # ------------------------------------------------------------------ intern

    def _plate(self, plate: int) -> Plate:
        for p in self.info.plates:
            if p.index == plate:
                return p
        avail = ", ".join(str(p.index) for p in self.info.plates) or "keine"
        raise ThreeMFError(f"Platte {plate} hat keinen G-Code (vorhanden: {avail}).")

    def _read_text(self, name: str) -> str | None:
        if name not in self._names:
            return None
        return self._zip.read(name).decode("utf-8", errors="replace")

    def _read_info(self) -> ProjectInfo:
        settings_raw: dict = {}
        txt = self._read_text("Metadata/project_settings.config")
        if txt:
            try:
                settings_raw = json.loads(txt)
            except json.JSONDecodeError:
                settings_raw = {}

        all_fil = self._filaments_from_settings(settings_raw)
        settings = self._print_settings(settings_raw)

        gcode_plates = sorted(
            int(m.group(1)) for n in self._names if (m := _PLATE_GCODE_RE.match(n))
        )
        slice_plates, slicer_version = self._slice_info()

        plates: list[Plate] = []
        for idx in gcode_plates:
            plate = Plate(index=idx, gcode_path=f"Metadata/plate_{idx}.gcode")
            si = slice_plates.get(idx)
            if si:
                plate.support_used = si.get("support_used")
                plate.print_time_s = si.get("prediction")
                plate.weight_g = si.get("weight")
                plate.filaments = [
                    self._merge_filament(f, all_fil) for f in si.get("filaments", [])
                ]
            if not plate.filaments:
                # Ohne slice_info: alle Projekt-Filamente als Kandidaten.
                plate.filaments = list(all_fil)
            plate.objects = self._plate_objects(idx)
            plates.append(plate)

        return ProjectInfo(
            path=str(self.path),
            name=part_name_from_path(self.path),
            sliced=bool(plates),
            plates=plates,
            all_filaments=all_fil,
            settings=settings,
            slicer_version=slicer_version,
        )

    @staticmethod
    def _filaments_from_settings(s: dict) -> list[Filament]:
        types = _list(s.get("filament_type"))
        colours = _list(s.get("filament_colour"))
        ids = _list(s.get("filament_settings_id"))
        vendors = _list(s.get("filament_vendor"))
        out = []
        for i, t in enumerate(types):
            out.append(Filament(
                index=i,
                type=t,
                colour=colours[i] if i < len(colours) else "",
                settings_id=ids[i] if i < len(ids) else "",
                vendor=vendors[i] if i < len(vendors) else "",
            ))
        return out

    @staticmethod
    def _merge_filament(si: dict, all_fil: list[Filament]) -> Filament:
        idx = si["index"]
        base = all_fil[idx] if 0 <= idx < len(all_fil) else None
        return Filament(
            index=idx,
            type=si.get("type") or (base.type if base else ""),
            colour=si.get("color") or (base.colour if base else ""),
            settings_id=base.settings_id if base else "",
            vendor=base.vendor if base else "",
            tray_info_idx=si.get("tray_info_idx", ""),
            used_g=si.get("used_g"),
            used_m=si.get("used_m"),
        )

    @staticmethod
    def _print_settings(s: dict) -> PrintSettings:
        return PrintSettings(
            layer_height=_float(s.get("layer_height")),
            initial_layer_height=_float(s.get("initial_layer_print_height")),
            line_width=_float(s.get("line_width")),
            outer_wall_line_width=_float(s.get("outer_wall_line_width")),
            inner_wall_line_width=_float(s.get("inner_wall_line_width")),
            top_surface_line_width=_float(s.get("top_surface_line_width")),
            nozzle_diameter=_float(s.get("nozzle_diameter")),
            printer_model=str(_first(s.get("printer_model")) or ""),
            print_profile=str(_first(s.get("print_settings_id")) or ""),
            seam_position=str(_first(s.get("seam_position")) or ""),
            bed_size=_bed_size(s.get("printable_area")),
            bed_type=str(_first(s.get("curr_bed_type")) or ""),
        )

    def _slice_info(self) -> tuple[dict[int, dict], str]:
        txt = self._read_text("Metadata/slice_info.config")
        if not txt:
            return {}, ""
        try:
            root = ET.fromstring(txt)
        except ET.ParseError:
            return {}, ""
        version = ""
        for h in root.iter("header_item"):
            if h.get("key") == "X-BBL-Client-Version":
                version = h.get("value", "")
        plates: dict[int, dict] = {}
        for pl in root.iter("plate"):
            meta = {m.get("key"): m.get("value") for m in pl.findall("metadata")}
            try:
                idx = int(meta.get("index", "0"))
            except ValueError:
                continue
            d: dict = {
                "support_used": (meta.get("support_used") == "true") if "support_used" in meta else None,
                "prediction": _float(meta.get("prediction")),
                "weight": _float(meta.get("weight")),
                "filaments": [],
            }
            for f in pl.findall("filament"):
                try:
                    fid = int(f.get("id", "0"))
                except ValueError:
                    continue
                d["filaments"].append({
                    "index": fid - 1,            # slice_info ist 1-basiert
                    "type": f.get("type", ""),
                    "color": f.get("color", ""),
                    "tray_info_idx": f.get("tray_info_idx", ""),
                    "used_g": _float(f.get("used_g")),
                    "used_m": _float(f.get("used_m")),
                })
            plates[idx] = d
        return plates, version

    def _plate_objects(self, idx: int) -> list[ObjectInfo]:
        txt = self._read_text(f"Metadata/plate_{idx}.json")
        if not txt:
            return []
        try:
            data = json.loads(txt)
        except json.JSONDecodeError:
            return []
        out = []
        for o in data.get("bbox_objects", []):
            bb = o.get("bbox") or [0, 0, 0, 0]
            out.append(ObjectInfo(
                id=int(o.get("id", 0)),
                name=str(o.get("name", "")),
                bbox=tuple(float(v) for v in bb[:4]),  # type: ignore[arg-type]
                layer_height=_float(o.get("layer_height")),
            ))
        return out


def open_project(path: str | Path) -> BambuProject:
    return BambuProject(path)
