"""Moods (Umgebung/Licht), Anordnungen und feste Ansichten – reines Python, kein bpy.

Moods liegen als ``presets/moods/<key>.json``:

* ``environment``: ``{"type": "cyclorama", ...}`` (Studio-Hohlkehle) oder
  ``{"type": "desk", "desk": "oak|walnut|white|black", "mat": "#hex"|null, "wall": "#hex",
  "decor": [{"type": "plant|books|mug|monitor|led", "pos": [x, y], "rot": grad, ...}]}``
  ``{"type": "ground", "ground": "concrete_floor_worn_001", "relief_m": 0.004, "saturation": 0}`` (Boden-Scan mit Relief, HDRI als
  Hintergrund; mit ``world.follow`` dreht die Umgebung mit der Kamera mit) oder
  ``{"type": "white"}`` (Freisteller auf reinem Weiss, ``post.white``)
* ``lights``: Produktlicht relativ zur Teilgrösse (Richtung, Leistungsfaktor, Grössenfaktor)
* ``room_lights``: Raumlicht in Metern/Watt (Position, Ziel), beleuchtet Tisch und Deko
* ``desk_lights``: wie room_lights, wirkt aber nur auf die Tischplatte (farbiger Glanz im Lack)
* ``accent``: Akzentfarben; Farbangaben "accent1"/"accent2" verweisen darauf (RGB-LEDs)
* ``world``, ``exposure``, ``look``, ``lens_mm``, ``dof`` (``{"fstop": 5.6}`` oder null)

Lichtrichtungen gelten relativ zur Kamera ("vorne" = Kamera bei -Y): Für jede Ansicht dreht
sich die Umgebung mit, wie beim Produktfotografen, der das Teil auf dem Tisch dreht.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

from .materials import PresetError

MOOD_DIR = Path(__file__).resolve().parents[2] / "presets" / "moods"


@dataclass(frozen=True)
class View:
    key: str
    label: str
    azimuth: float = 0.0          # Grad; 0 = von vorne (-Y), 90 = von rechts (+X)
    elevation: float = 15.0       # Grad über der Tischebene
    kind: str = "full"            # full = ganzes Teil | detail = Wand-Nahaufnahme | seam = Naht


VIEWS: dict[str, View] = {v.key: v for v in (
    View("three_quarter", "3/4-Ansicht", -35, 22),
    View("front", "Vorne", 0, 10),
    View("back", "Hinten", 180, 10),
    View("left", "Links", -90, 10),
    View("right", "Rechts", 90, 10),
    View("top", "Oben", 0, 89),
    View("three_quarter_back", "3/4 von hinten", 145, 22),
    View("hero", "Produktfoto (tief, mit Umgebung)", -32, 13),
    View("detail", "Detail Schichtlinien", kind="detail"),
    View("seam", "Naht", kind="seam"),
)}

# Anordnungen der Teile auf dem Tisch (Physik, siehe arrange.py)
LAYOUT_LABELS = {
    "upright": "wie gedruckt",
    "stable": "sicher hingelegt (wie man es ablegen würde)",
    "lean": "Nebenteil schräg angelehnt",
    "stacked": "Nebenteil liegt oben auf",
    "beside": "Nebenteil umgedreht daneben",
    "lying": "Hauptteil liegt auf der Seite",
    "flipped": "alle Teile kopfüber",
    "assembled": "Baugruppe zusammengebaut (Einbaulage aus der STEP)",
    "exploded": "Baugruppe auseinandergebaut, Teile liegen nebeneinander",
}


def parse_layouts(spec: str) -> list[str]:
    s = (spec or "all").strip().lower()
    if s == "all":
        return list(LAYOUT_LABELS)
    out = [k.strip() for k in s.split(",") if k.strip()]
    for k in out:
        if k not in LAYOUT_LABELS:
            raise PresetError(f"Anordnung '{k}' unbekannt. Verfügbar: all, {', '.join(LAYOUT_LABELS)}")
    return out


FORMATS = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1), "4:5": (4, 5)}
QUALITY = {   # samples = Obergrenze; adaptive Abtastung hört früher auf, sobald das Rauschen unter der Schwelle liegt
    "preview": {"long_edge": 1920, "samples": 384, "noise": 0.02},
    "final": {"long_edge": 3840, "samples": 1024, "noise": 0.01},     # mit OptiX-Entrauschen sauber; 4096 brauchte ~8 min/Bild
}


def resolution(fmt: str, quality: str) -> tuple[int, int]:
    w, h = FORMATS[fmt]
    edge = QUALITY[quality]["long_edge"]
    if w >= h:
        return edge, round(edge * h / w / 2) * 2
    return round(edge * w / h / 2) * 2, edge


def view_direction(az_deg: float, el_deg: float) -> tuple[float, float, float]:
    """Einheitsvektor vom Teil zur Kamera."""
    az, el = math.radians(az_deg), math.radians(el_deg)
    return (math.sin(az) * math.cos(el), -math.cos(az) * math.cos(el), math.sin(el))


def parse_views(spec: str) -> list[View]:
    """'all' | 'standard' | Komma-Liste von Keys (z. B. 'front,top,detail')."""
    s = (spec or "all").strip().lower()
    if s == "all":
        return [v for k, v in VIEWS.items() if k != "hero"]      # hero: nur gezielt (Shop-Fotosatz)
    if s == "standard":
        return [VIEWS[k] for k in ("three_quarter", "front", "back", "left", "right", "top")]
    out = []
    for k in s.split(","):
        k = k.strip()
        if k not in VIEWS:
            raise PresetError(f"Ansicht '{k}' unbekannt. Verfügbar: all, standard, {', '.join(VIEWS)}")
        out.append(VIEWS[k])
    return out


def parse_formats(spec: str) -> list[str]:
    out = [f.strip() for f in (spec or "16:9").split(",") if f.strip()]
    for f in out:
        if f not in FORMATS:
            raise PresetError(f"Format '{f}' unbekannt. Verfügbar: {', '.join(FORMATS)}")
    return out


# ------------------------------------------------------------------ Mood-Presets

_LIGHT_KEYS = {"desk", "name", "direction", "power", "size", "size_y", "spread", "colour", "distance"}
_ROOM_KEYS = {"name", "location", "target", "power", "size", "size_y", "spread", "colour"}
_TOP_KEYS = {"label", "notes", "environment", "world", "lights", "part_lights", "post", "room_lights", "desk_lights", "exposure", "look",
             "lens_mm", "zoom_mm", "dof", "accent", "light_gain", "frame_margin", "frame_shift", "camera", "variation",
             "view_transform", "part_light_adapt", "exposure_adapt", "framing", "shop", "finish"}


def _check_colour(c, where):
    if isinstance(c, str) and (c.startswith("accent") or (c.startswith("#") and len(c) in (7, 9))):
        return
    raise PresetError(f"{where}: Farbe '{c}' muss '#RRGGBB' oder 'accent1'/'accent2' sein")


def load_mood(key: str, mood_dir: str | Path = MOOD_DIR) -> dict:
    f = Path(mood_dir) / f"{key}.json"
    if not f.is_file():
        raise PresetError(f"Mood '{key}' nicht gefunden. Verfügbar: {', '.join(available_moods(mood_dir)) or '-'}")
    try:
        m = json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise PresetError(f"{f.name}: kein gültiges JSON ({e})") from e
    bad = set(m) - _TOP_KEYS
    if bad:
        raise PresetError(f"{f.name}: unbekannte Felder {sorted(bad)}")
    lights, room = m.get("lights") or [], m.get("room_lights") or []
    if not lights and not room and not (m.get("world") or {}).get("hdri"):
        raise PresetError(f"{f.name}: mindestens ein Licht nötig")
    for i, l in enumerate(lights):
        bad = set(l) - _LIGHT_KEYS
        if bad:
            raise PresetError(f"{f.name}: Licht {i}: unbekannte Felder {sorted(bad)}")
        d = l.get("direction")
        if not (isinstance(d, list) and len(d) == 3 and any(abs(x) > 0 for x in d)):
            raise PresetError(f"{f.name}: Licht {i}: 'direction' muss [x, y, z] ≠ 0 sein")
        if not 0 < float(l.get("power", 0)) <= 1000:
            raise PresetError(f"{f.name}: Licht {i}: 'power' muss in (0, 1000] liegen")
        _check_colour(l.get("colour", "#FFFFFF"), f"{f.name}: Licht {i}")
    for i, l in enumerate(room + (m.get("desk_lights") or [])):
        bad = set(l) - _ROOM_KEYS
        if bad:
            raise PresetError(f"{f.name}: Raumlicht {i}: unbekannte Felder {sorted(bad)}")
        if not (isinstance(l.get("location"), list) and len(l["location"]) == 3):
            raise PresetError(f"{f.name}: Raumlicht {i}: 'location' [x, y, z] in Metern fehlt")
        if not 0 < float(l.get("power", 0)) <= 20000:
            raise PresetError(f"{f.name}: Raumlicht {i}: 'power' (Watt) muss in (0, 20000] liegen")
        _check_colour(l.get("colour", "#FFFFFF"), f"{f.name}: Raumlicht {i}")
    env = m.get("environment") or {"type": "cyclorama"}
    if env.get("type", "cyclorama") not in ("cyclorama", "desk", "ground", "white"):
        raise PresetError(f"{f.name}: environment.type muss 'cyclorama', 'desk', 'ground' oder 'white' sein")
    for i, d in enumerate(env.get("decor", [])):
        if d.get("type") not in ("plant", "books", "mug", "monitor", "led", "model"):
            raise PresetError(f"{f.name}: Deko {i}: Typ '{d.get('type')}' unbekannt")
    if m.get("finish") not in (None, "photo"):
        raise PresetError(f"{f.name}: 'finish' muss 'photo' sein")
    sh = m.get("shop")
    if sh is not None and (not sh.get("slug") or any(v not in VIEWS for v in [sh.get("view")] + sh.get("extra", []))):
        raise PresetError(f"{f.name}: 'shop' braucht 'slug' und bekannte Ansichten in 'view'/'extra'")
    m["environment"] = env
    m.setdefault("lens_mm", 70.0)
    m.setdefault("exposure", 0.0)
    m["key"] = key
    return m


def available_moods(mood_dir: str | Path = MOOD_DIR) -> list[str]:
    return sorted(p.stem for p in Path(mood_dir).glob("*.json"))


def apply_overrides(mood: dict, exposure: float | None = None, light: float | None = None,
                    accent: str | None = None, fstop: float | None = None) -> dict:
    """Belichtung (EV, additiv), Lichtstärke (Faktor), Akzentfarben ('#a,#b'), Blende."""
    m = dict(mood)
    if exposure is not None:
        m["exposure"] = m.get("exposure", 0.0) + exposure
    if light is not None:
        if light <= 0:
            raise PresetError("--light muss > 0 sein")
        m["light_gain"] = m.get("light_gain", 1.0) * light
    if accent:
        cols = [c.strip() for c in accent.split(",") if c.strip()]
        for c in cols:
            _check_colour(c, "--accent")
        m["accent"] = cols
    if fstop is not None:
        m["dof"] = {"fstop": fstop} if fstop > 0 else None
    return m
