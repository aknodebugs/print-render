"""Filament -> Material-Preset (reines Python, kein bpy).

Presets liegen als ``presets/materials/<key>.json``. Welcher Key passt, ergibt sich aus
``filament_type`` (z. B. "PETG", "ASA-CF") und dem Profilnamen (z. B. "Bambu PETG HF @BBL X1C",
"Bambu PLA Matte @BBL X1C"): Kandidatenliste vom spezifischsten zum allgemeinsten Key,
der erste vorhandene gewinnt.

Preset-Format (alle Felder optional, fehlende kommen aus ``default.json``; ``inherits``
übernimmt ein anderes Preset als Basis)::

    {
      "label": "PETG HF",
      "inherits": "default",
      "roughness": 0.15,            # Grundrauheit 0..1
      "roughness_variation": 0.04,  # ± Rauschen auf der Rauheit
      "ior": 1.57,
      "specular": 0.6,              # Principled "Specular IOR Level"
      "coat": 0.2, "coat_roughness": 0.05,
      "sheen": 0.0, "sheen_roughness": 0.5,
      "subsurface": 0.4,            # Transluzenz (Gewicht)
      "subsurface_radius_mm": 1.5,  # mittlere Eindringtiefe
      "colour": {"saturation": 1.0, "value": 1.0, "min_albedo": 0.012},
      "micro_bump": {"strength": 0.05, "size_mm": 0.3},
      "fibres": null                # oder {"density", "size_mm", "aspect", "roughness", "specular", "brightness"}
                                    # aspect > 1: Fasern waagrecht gestreckt (liegen in Bahnrichtung)
    }
"""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

from .threemf import Filament

PRESET_DIR = Path(__file__).resolve().parents[2] / "presets" / "materials"


class PresetError(Exception):
    pass


# Erlaubte Felder mit Wertebereich (min, max); dict = verschachtelt.
SCHEMA: dict = {
    "label": str,
    "inherits": str,
    "notes": str,
    "roughness": (0.0, 1.0),
    "roughness_variation": (0.0, 0.5),
    "ior": (1.0, 3.0),
    "specular": (0.0, 2.0),
    "coat": (0.0, 1.0),
    "coat_roughness": (0.0, 1.0),
    "sheen": (0.0, 1.0),
    "sheen_roughness": (0.0, 1.0),
    "subsurface": (0.0, 1.0),
    "subsurface_radius_mm": (0.0, 20.0),
    "colour": {"saturation": (0.0, 2.0), "value": (0.0, 3.0), "min_albedo": (0.0, 0.5)},
    "micro_bump": {"strength": (0.0, 2.0), "size_mm": (0.005, 10.0), "aspect": (1.0, 20.0)},
    "fibres": {"density": (0.0, 1.0), "size_mm": (0.005, 2.0), "aspect": (1.0, 20.0),
               "roughness": (0.0, 1.0), "specular": (0.0, 2.0), "brightness": (0.0, 10.0)},
    # Metallischer Anteil / Glanzlicht in Filamentfarbe (Silk, Metal)
    "metallic": (0.0, 1.0),
    "specular_tint": (0.0, 1.0),
    # Lichtdurchlässigkeit (Translucent-Linien)
    "transmission": (0.0, 1.0),
    # Glitzerplättchen (Sparkle, Galaxy, Metal): tint 0 = silbern, 1 = Filamentfarbe;
    # tilt = zufällige Neigung der Plättchen (lässt sie nur unter manchen Winkeln aufblitzen)
    "flakes": {"density": (0.0, 1.0), "size_mm": (0.005, 2.0), "brightness": (0.0, 10.0),
               "tint": (0.0, 1.0), "metallic": (0.0, 1.0), "roughness": (0.0, 1.0), "tilt": (0.0, 2.0)},
    # Farbkörner (Marble, Wood): value < 1 dunkler, > 1 heller als die Grundfarbe
    "speckle": {"density": (0.0, 1.0), "size_mm": (0.005, 2.0), "aspect": (1.0, 20.0), "value": (0.0, 5.0)},
    "grain": {"size_mm": (0.005, 1.0), "strength": (0.0, 1.0), "height": (0.05, 3.0)},
    # Schicht-Streifigkeit, Staub/Flecken und Kantenverrundung (siehe blender_materials.py)
    "layer_var": {"rough": (0.0, 0.5), "albedo": (0.0, 0.5), "patch_mm": (1.0, 200.0), "layer_mm": (0.05, 1.0),
                  "bump": (0.0, 2.0), "step": (0.1, 10.0), "white": (0.0, 1.0)},
    "dust": {"specks": (0.0, 0.5), "speck_mm": (0.02, 2.0), "blotch": (0.0, 2.0), "blotch_mm": (1.0, 200.0)},
    "edge_round_mm": (0.0, 2.0),
    # Bahnquerschnitt: exponent 2 = rund … 8 = fast eckig; overlap > 1 = flachere Fugen
    "bead": {"exponent": (2.0, 10.0), "overlap": (1.0, 1.6)},
    # Bahnen auf Ober-/Unterseiten: Fuge (Stärke, Tiefe, Breite als Anteil der Bahn) und Unterschiede je Bahn
    "seam_groove": (0.0, 1.0),
    "bead_rough_jitter": (0.0, 1.0),
    "top_lines": {"depth_mm": (0.0, 0.3), "width": (0.05, 1.0), "albedo": (0.0, 1.0), "tilt": (0.0, 0.5),
                  "melt": (0.0, 1.0)},
}
# Foto-Finish: abweichende Werte für Produktfotos (Szene mit "finish": "photo")
SCHEMA["photo"] = dict(SCHEMA)

LIBRARY_FILE = PRESET_DIR.parent / "bambu_library.json"
_library_cache: dict = {}


def load_library(path: str | Path = LIBRARY_FILE) -> dict:
    """Bambu-Filamentbibliothek (tools/import_bambu_library.py): {fila_id: {name, preset, colours}}."""
    p = Path(path)
    key = str(p)
    if key not in _library_cache:
        if not p.is_file():
            _library_cache[key] = {}
        else:
            _library_cache[key] = json.loads(p.read_text(encoding="utf-8")).get("lines", {})
    return _library_cache[key]


def _norm_hex(h: str) -> str:
    h = h.strip().upper().lstrip("#")
    return "#" + h[:6]


def library_colour(fila_id: str, hex_colour: str, library: dict | None = None) -> dict | None:
    """Bibliotheksfarbe zu einer Filament-ID und Farbe (erster Ton), z. B. für Verlaufsfarben."""
    lib = load_library() if library is None else library
    line = lib.get(fila_id or "")
    if not line or not hex_colour:
        return None
    want = _norm_hex(hex_colour)
    for c in line["colours"]:
        if c["hex"] and c["hex"][0] == want:
            return c
    return None


def find_filament(query: str, library: dict | None = None) -> tuple[str, dict, dict | None]:
    """'PLA Silk+', 'PLA Silk+/Gold' (deutsch oder englisch, Gross/klein egal) oder 'PLA Matte/#3A3F47'.
    -> (fila_id, Linie, Farbe oder None). Wirft PresetError mit Vorschlägen."""
    lib = load_library() if library is None else library
    names = {l["name"].lower() for l in lib.values()}
    if query.strip().lower() in names:            # Linienname mit '/' (z. B. "Support for PA/PET")
        line_q, col_q = query, ""
    else:
        line_q, _, col_q = query.rpartition("/")
        if not line_q:
            line_q, col_q = col_q, ""
    lq = line_q.strip().lower()
    hits = [(fid, l) for fid, l in lib.items() if l["name"].lower() == lq or fid.lower() == lq]
    if not hits:
        names = sorted(l["name"] for l in lib.values())
        close = [n for n in names if lq and lq in n.lower()]
        raise PresetError(f"Bambu-Linie '{line_q}' unbekannt. "
                          f"{'Meintest du: ' + ', '.join(close) if close else 'Verfügbar: ' + ', '.join(names)}")
    fid, line = hits[0]
    if not col_q.strip():
        return fid, line, None
    cq = col_q.strip().lower()
    if re.fullmatch(r"#?[0-9a-f]{6}", cq):         # eigene Farbe, z. B. "PLA Matte/#3A3F47"
        h = _norm_hex(cq)
        return fid, line, {"code": "", "name": {"de": h, "en": h}, "hex": [h], "kind": "solid"}
    for c in line["colours"]:
        if cq in (c["name"].get("de", "").lower(), c["name"].get("en", "").lower(), c["code"].lower()):
            return fid, line, c
    # eindeutiger Teilname, z. B. "walnuss" -> "Schwarze Walnuss"
    part = [c for c in line["colours"]
            if cq in c["name"].get("de", "").lower() or cq in c["name"].get("en", "").lower()]
    if len(part) == 1:
        return fid, line, part[0]
    opts = ", ".join(c["name"].get("de") or c["name"].get("en", "") for c in line["colours"])
    raise PresetError(f"Farbe '{col_q}' gibt es bei {line['name']} nicht. Verfügbar: {opts}")


def _validate(data: dict, schema: dict, where: str) -> None:
    for k, v in data.items():
        if k not in schema:
            raise PresetError(f"{where}: unbekanntes Feld '{k}' (erlaubt: {', '.join(schema)})")
        rule = schema[k]
        if v is None:
            if not isinstance(rule, dict):
                raise PresetError(f"{where}: '{k}' darf nicht null sein")
            continue
        if rule is str:
            if not isinstance(v, str):
                raise PresetError(f"{where}: '{k}' muss Text sein")
        elif isinstance(rule, dict):
            if not isinstance(v, dict):
                raise PresetError(f"{where}: '{k}' muss ein Objekt sein")
            _validate(v, rule, f"{where}.{k}")
        else:
            lo, hi = rule
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise PresetError(f"{where}: '{k}' = {v!r} liegt nicht in [{lo}, {hi}]")


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def load_preset(key: str, preset_dir: str | Path = PRESET_DIR, _seen: tuple = ()) -> dict:
    """Preset laden, Vererbung auflösen, gegen das Schema prüfen."""
    d = Path(preset_dir)
    f = d / f"{key}.json"
    if not f.is_file():
        raise PresetError(f"Preset '{key}' nicht gefunden ({f})")
    if key in _seen:
        raise PresetError(f"Zyklische Vererbung: {' -> '.join(_seen + (key,))}")
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise PresetError(f"{f.name}: kein gültiges JSON ({e})") from e
    if not isinstance(data, dict):
        raise PresetError(f"{f.name}: muss ein JSON-Objekt sein")
    _validate(data, SCHEMA, f.name)
    parent = data.get("inherits") or ("default" if key != "default" else None)
    base = load_preset(parent, d, _seen + (key,)) if parent else {}
    merged = _merge(base, {k: v for k, v in data.items() if k != "inherits"})
    merged["key"] = key
    return merged


def with_finish(preset: dict, finish: str | None) -> dict:
    """Preset mit den Werten eines Finish-Blocks (z. B. "photo") überschreiben."""
    out = _merge(preset, preset.get(finish) or {}) if finish else copy.deepcopy(preset)
    out.pop("photo", None)
    return out


def resolve_preset(fil: Filament, preset_dir: str | Path = PRESET_DIR,
                   override: str | None = None) -> dict:
    """Passendes Preset für ein Filament (oder `override`) laden; Fallback 'default'."""
    if override:
        return load_preset(override, preset_dir)
    avail = available_presets(preset_dir)
    # 1. Bambu-Filament-ID aus dem 3MF (eindeutig, z. B. GFA05 = PLA Silk)
    line = load_library().get(fil.tray_info_idx or "")
    if line and line["preset"] in avail:
        return load_preset(line["preset"], preset_dir)
    # 2. sonst über Typ und Profilnamen
    key = choose_preset(fil, avail) or "default"
    return load_preset(key, preset_dir)

# Varianten, die nur im Profilnamen stehen (Reihenfolge = Priorität).
_NAME_VARIANTS = [
    ("hf", re.compile(r"\bHF\b|high[\s-]?flow", re.I)),
    ("matte", re.compile(r"\bmatte?\b", re.I)),
    ("silk_plus", re.compile(r"\bsilk\s?\+", re.I)),
    ("silk", re.compile(r"\bsilk\b", re.I)),
    ("tough_plus", re.compile(r"\btough\s?\+", re.I)),
    ("tough", re.compile(r"\btough\b", re.I)),
    ("aero", re.compile(r"\baero\b", re.I)),
    ("glow", re.compile(r"\bglow\b", re.I)),
    ("basic", re.compile(r"\bbasic\b", re.I)),
    ("translucent", re.compile(r"\btranslucent\b|\btransparent\b", re.I)),
    ("metal", re.compile(r"\bmetal\b", re.I)),
    ("marble", re.compile(r"\bmarble\b", re.I)),
    ("sparkle", re.compile(r"\bsparkle\b|\bglitter\b", re.I)),
    ("galaxy", re.compile(r"\bgalaxy\b", re.I)),
    ("wood", re.compile(r"\bwood\b", re.I)),
]
_FIBRE_RE = re.compile(r"[-\s]?(CF|GF)\b", re.I)


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def candidate_presets(fil: Filament) -> list[str]:
    """z. B. PETG + 'Bambu PETG HF' -> ['petg_hf', 'petg', 'default']."""
    ftype = (fil.type or "").strip()
    name = f"{fil.settings_id} {fil.vendor}"

    fibre = None
    m = _FIBRE_RE.search(ftype) or _FIBRE_RE.search(name)
    if m:
        fibre = m.group(1).lower()
    base = _key(_FIBRE_RE.sub("", ftype)) or "unknown"

    variants = [v for v, rx in _NAME_VARIANTS if rx.search(name)]

    out: list[str] = []
    for v in variants:
        if fibre:
            out.append(f"{base}_{v}_{fibre}")
        out.append(f"{base}_{v}")
    if fibre:
        out.append(f"{base}_{fibre}")
        out.append(f"generic_{fibre}")     # z. B. generic_cf: Faser-Look für unbekannte Basis
    out.append(base)
    out.append("default")
    seen: set[str] = set()
    return [k for k in out if not (k in seen or seen.add(k))]


def available_presets(preset_dir: str | Path) -> set[str]:
    p = Path(preset_dir)
    if not p.is_dir():
        return set()
    return {f.stem for f in p.glob("*.json")}


def choose_preset(fil: Filament, available: set[str]) -> str | None:
    for k in candidate_presets(fil):
        if k in available:
            return k
    return None
