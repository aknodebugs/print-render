"""Bambu-G-Code -> Druckbahnen (reines Python, kein bpy).

Ergebnis ist eine Liste von :class:`ToolPath`: zusammenhängende Extrusions-Polylinien
mit Feature (``Outer wall`` …), Werkzeug (Filament-Index), Objekt-ID, Schicht, Schichthöhe
und Linienbreite pro Punkt. Daraus baut Meilenstein 2 die Blender-Geometrie.

Berücksichtigt:
* ``G0/G1`` linear, ``G2/G3`` Bögen (Bambu nutzt Arc Fitting stark), auch Vollkreise
* ``G90/G91`` (XYZ absolut/relativ), ``M82/M83`` (E absolut/relativ), ``G92``
* Bambu-Kommentare ``; FEATURE:``, ``; LINE_WIDTH:``, ``; LAYER_HEIGHT:``, ``; Z_HEIGHT:``,
  ``; layer num/total_layer_count:`` (sonst ``; CHANGE_LAYER`` gezählt, z. B. G-Code aus der
  Bambu-Studio-CLI), ``; start/stop printing object``
* Werkzeugwechsel ``M620 S<n>A`` / ``T<n>`` (n < 255; T1000 usw. sind Sonderbefehle)
* Wipe-/Retract-Bewegungen (E <= 0) zählen nicht als Druck
* Vor Schicht 1 (Purge-Linie) und ausserhalb von Objekt-Blöcken wird nichts übernommen,
  sofern die Datei Objekt-Labels hat.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Iterable

# Detailstufen: welche Features werden zu Geometrie.
FEATURES_OUTER = {"Outer wall", "Overhang wall"}
# sichtbar = alles, was durch Stufen an Fasen, Senkungen und Ecken zu sehen ist: Innenwände,
# Lückenfüllung und massive Füllung unter Oberflächen schliessen diese Stufen wie beim echten Druck
# (sonst blickt man ins hohle Innere). Nur die lockere Füllung im Kern bleibt weg.
FEATURES_VISIBLE = FEATURES_OUTER | {"Top surface", "Bottom surface", "Bridge", "Ironing",
                                     "Inner wall", "Gap infill", "Floating vertical shell",
                                     "Internal solid infill", "Internal Bridge"}
FEATURES_FULL = FEATURES_VISIBLE | {
    "Inner wall", "Gap infill", "Sparse infill", "Internal solid infill",
    "Floating vertical shell", "Internal Bridge",
}
FEATURES_SUPPORT = {"Support", "Support interface", "Support transition"}

DETAIL_LEVELS = {
    "outer": FEATURES_OUTER,
    "visible": FEATURES_VISIBLE,
    "full": FEATURES_FULL,
}

ARC_MAX_SEG_LEN = 0.5      # mm, max. Sehnenlänge bei Bogen-Interpolation
ARC_MAX_SEG_ANGLE = math.radians(10)

_WORD_RE = re.compile(r"([A-Za-z])\s*([-+]?(?:\d+\.?\d*|\.\d+))")
_LAYER_RE = re.compile(r"^; layer num/total_layer_count:\s*(\d+)\s*/\s*(\d+)")
_TOOL_T_RE = re.compile(r"^T(\d+)\b")
_TOOL_M620_RE = re.compile(r"^M620\s+S(\d+)A", re.IGNORECASE)


@dataclass
class ToolPath:
    feature: str
    tool: int
    object_id: int | None
    layer: int                       # 1-basiert
    height: float                    # Schichthöhe (mm)
    points: list[tuple[float, float, float]] = field(default_factory=list)
    widths: list[float] = field(default_factory=list)   # Breite je Punkt (mm)

    @property
    def length(self) -> float:
        return sum(math.dist(a, b) for a, b in zip(self.points, self.points[1:]))


@dataclass
class ParseResult:
    paths: list[ToolPath]
    layer_count: int
    has_object_labels: bool
    feature_counts: dict[str, int]          # Extrusions-Bewegungen je Feature (alle, ungefiltert)
    tools_used: set[int]
    bbox: tuple[float, float, float, float, float, float] | None   # xmin,ymin,zmin,xmax,ymax,zmax
    # Support-Bahnen (auch wenn Support nicht gerendert wird): (x0, y0, x1, y1, z, Breite, Höhe, Interface)
    support: list = field(default_factory=list)

    def summary(self) -> dict:
        by_feature: dict[str, dict] = {}
        for p in self.paths:
            d = by_feature.setdefault(p.feature, {"paths": 0, "points": 0, "length_mm": 0.0})
            d["paths"] += 1
            d["points"] += len(p.points)
            d["length_mm"] += p.length
        for d in by_feature.values():
            d["length_mm"] = round(d["length_mm"], 1)
        return {
            "layers": self.layer_count,
            "paths": len(self.paths),
            "points": sum(len(p.points) for p in self.paths),
            "object_labels": self.has_object_labels,
            "tools_used": sorted(self.tools_used),
            "bbox_mm": [round(v, 3) for v in self.bbox] if self.bbox else None,
            "kept_by_feature": by_feature,
            "moves_by_feature_all": dict(sorted(self.feature_counts.items())),
        }


def _words(code: str) -> dict[str, float]:
    return {k.upper(): float(v) for k, v in _WORD_RE.findall(code)}


def _arc_points(x0, y0, z0, x1, y1, z1, i, j, clockwise):
    """Zwischenpunkte eines Bogens (ohne Startpunkt, mit Endpunkt)."""
    cx, cy = x0 + i, y0 + j
    r = math.hypot(i, j)
    if r < 1e-9:
        return [(x1, y1, z1)]
    a0 = math.atan2(y0 - cy, x0 - cx)
    a1 = math.atan2(y1 - cy, x1 - cx)
    sweep = a1 - a0
    full = math.hypot(x1 - x0, y1 - y0) < 1e-6
    if clockwise:
        if sweep >= 0:
            sweep -= 2 * math.pi
        if full:
            sweep = -2 * math.pi
    else:
        if sweep <= 0:
            sweep += 2 * math.pi
        if full:
            sweep = 2 * math.pi
    arc_len = abs(sweep) * r
    n = max(1, math.ceil(arc_len / ARC_MAX_SEG_LEN), math.ceil(abs(sweep) / ARC_MAX_SEG_ANGLE))
    pts = []
    for k in range(1, n + 1):
        t = k / n
        a = a0 + sweep * t
        pts.append((cx + r * math.cos(a), cy + r * math.sin(a), z0 + (z1 - z0) * t))
    pts[-1] = (x1, y1, z1)   # exakt auf dem Endpunkt landen
    return pts


def parse_gcode(
    lines: Iterable[str],
    features: set[str] | None = None,
    include_support: bool = False,
    initial_tool: int = 0,
) -> ParseResult:
    """G-Code-Zeilen parsen.

    features: Menge der zu übernehmenden Features (Standard: ``FEATURES_VISIBLE``).
    """
    keep = set(features if features is not None else FEATURES_VISIBLE)
    if include_support:
        keep |= FEATURES_SUPPORT

    x = y = z = 0.0
    e_abs = 0.0
    abs_xyz = True
    rel_e = False
    feature = ""
    width = 0.0
    height = 0.0
    layer = 0
    layer_total = 0
    changes = 0              # gezählte "; CHANGE_LAYER" (CLI-G-Code hat kein "layer num/…")
    seen_layer_num = False
    tool = initial_tool
    obj: int | None = None
    has_labels = False

    paths: list[ToolPath] = []
    cur: ToolPath | None = None
    counts: dict[str, int] = {}
    tools_used: set[int] = set()
    support: list = []
    bb = [math.inf, math.inf, math.inf, -math.inf, -math.inf, -math.inf]

    def end_path():
        nonlocal cur
        if cur is not None and len(cur.points) >= 2:
            paths.append(cur)
        cur = None

    for raw in lines:
        line = raw.strip()
        if not line:
            continue

        if line[0] == ";":
            c = line[1:].strip()
            if c.startswith("FEATURE:"):
                feature = c[8:].strip()
                end_path()
            elif c.startswith("LINE_WIDTH:"):
                try:
                    width = float(c[11:])
                except ValueError:
                    pass
            elif c.startswith("LAYER_HEIGHT:"):
                try:
                    height = float(c[13:])
                except ValueError:
                    pass
            elif c.startswith("layer num/total_layer_count:"):
                m = _LAYER_RE.match(line)
                if m:
                    layer, layer_total = int(m.group(1)), int(m.group(2))
                    seen_layer_num = True
                    end_path()
            elif c == "CHANGE_LAYER":
                changes += 1
                if not seen_layer_num:
                    layer = changes
                    end_path()
            elif c.startswith("start printing object"):
                has_labels = True
                try:
                    obj = int(c.rsplit(":", 1)[1])
                except (IndexError, ValueError):
                    obj = -1
                end_path()
            elif c.startswith("stop printing object"):
                obj = None
                end_path()
            elif c.startswith("model label id:"):
                has_labels = True
            continue

        code = line.split(";", 1)[0].strip()
        if not code:
            continue
        cmd = code.split(None, 1)[0].upper()

        if cmd in ("G0", "G1", "G2", "G3"):
            w = _words(code[len(cmd):])
            if abs_xyz:
                nx, ny, nz = w.get("X", x), w.get("Y", y), w.get("Z", z)
            else:
                nx, ny, nz = x + w.get("X", 0.0), y + w.get("Y", 0.0), z + w.get("Z", 0.0)
            de = 0.0
            if "E" in w:
                if rel_e:
                    de = w["E"]
                else:
                    de = w["E"] - e_abs
                    e_abs = w["E"]

            is_arc = cmd in ("G2", "G3")
            moved_xy = (nx != x or ny != y) or (is_arc and ("I" in w or "J" in w))
            extruding = de > 1e-9 and moved_xy and layer >= 1

            if extruding:
                counts[feature] = counts.get(feature, 0) + 1
                wanted = feature in keep and (obj is not None or not has_labels)
                if feature in FEATURES_SUPPORT and not include_support and not is_arc:
                    support.append((x, y, nx, ny, nz, width, height, feature == "Support interface"))
            else:
                wanted = False

            if wanted:
                same = (
                    cur is not None
                    and cur.feature == feature and cur.tool == tool and cur.object_id == obj
                    and cur.layer == layer and cur.points[-1] == (x, y, z)
                )
                if is_arc:
                    new_pts = _arc_points(x, y, z, nx, ny, nz, w.get("I", 0.0), w.get("J", 0.0), cmd == "G2")
                else:
                    new_pts = [(nx, ny, nz)]
                if not same:
                    end_path()
                    cur = ToolPath(feature, tool, obj, layer, height or (nz - z), [(x, y, z)], [width])
                    new_pts = [(x, y, z)] + new_pts     # Startpunkt für die Box
                    cur.points.extend(new_pts[1:])
                    cur.widths.extend([width] * (len(new_pts) - 1))
                else:
                    cur.points.extend(new_pts)
                    cur.widths.extend([width] * len(new_pts))
                tools_used.add(tool)
                for px, py, pz in new_pts:
                    if px < bb[0]: bb[0] = px
                    if py < bb[1]: bb[1] = py
                    if pz < bb[2]: bb[2] = pz
                    if px > bb[3]: bb[3] = px
                    if py > bb[4]: bb[4] = py
                    if pz > bb[5]: bb[5] = pz
            elif moved_xy or nz != z:
                # Fahrt / Wipe / Z-Hop beendet die Bahn
                end_path()

            x, y, z = nx, ny, nz

        elif cmd == "G90":
            abs_xyz = True
        elif cmd == "G91":
            abs_xyz = False
        elif cmd == "M82":
            rel_e = False
        elif cmd == "M83":
            rel_e = True
        elif cmd == "G92":
            w = _words(code[3:])
            if "E" in w:
                e_abs = w["E"]
            x, y, z = w.get("X", x), w.get("Y", y), w.get("Z", z)
        elif cmd == "G28":
            end_path()
        else:
            m = _TOOL_M620_RE.match(code) or _TOOL_T_RE.match(code)
            if m:
                n = int(m.group(1))
                if n < 255:
                    if n != tool:
                        end_path()
                    tool = n

    end_path()
    bbox = None if bb[0] == math.inf else tuple(bb)  # type: ignore[assignment]
    return ParseResult(
        paths=paths,
        layer_count=layer_total or layer,
        has_object_labels=has_labels,
        feature_counts=counts,
        tools_used=tools_used,
        bbox=bbox,
        support=support,
    )
