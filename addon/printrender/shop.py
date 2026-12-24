"""Shop-Fotosatz: ein Teil in mehreren Produktfoto-Szenen und allen Farbvarianten, immer in derselben Perspektive.

Ergebnis je Teil:
    <Teil>/Shop/<teil>-<szene>-<farbe>[-<ansicht>][-scharf][-4x5].jpg      fertig zum Hochladen (sRGB, volle Auflösung)
    <Teil>/Shop/original/<szene>-<filament>/….png                 Originale ohne Kompression

Welche Ansicht eine Szene bekommt, steht im Mood unter "shop":
    {"slug": "asphalt", "view": "hero", "extra": [], "azimuth": -24, "elevation": 11}
Kamerastandort (azimuth/elevation) je Szene verschieden, wie bei echten Aufnahmen; "extra" (weitere Ansichten) wird nur für die erste Farbe gerendert.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

from .materials import PresetError, find_filament
from .moods import VIEWS, available_moods, load_mood, parse_formats

DEFAULT = {
    "scenes": ["shop_weiss", "shop_dunkel", "shop_asphalt", "shop_enduro", "shop_werkstatt", "shop_tageslicht"],
    "variants": [{"name": "Schwarz", "filament": "ASA/Schwarz"},
                 {"name": "Orange", "filament": "ASA/#F75403"},
                 {"name": "Carbon", "filament": "ASA-CF/Schwarz"}],
    "format": "1:1,4:5",
    "extra": True,
    "aperture": "open",
}
# "aperture" (Komma-Liste): open = Blende der Szene (f/2.8), closed = abgeblendet, bis das ganze Teil scharf ist
APERTURES = {"open": "", "closed": "scharf"}
_UMLAUT = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def slug(s: str) -> str:
    """Dateiname für Web und Suchmaschinen: klein, nur a-z 0-9 und Bindestrich."""
    return re.sub(r"[^a-z0-9]+", "-", s.lower().translate(_UMLAUT)).strip("-")


def scenes() -> list[str]:
    """Alle Moods mit "shop"-Eintrag, in der Reihenfolge von DEFAULT, eigene dahinter."""
    have = [m for m in available_moods() if load_mood(m).get("shop")]
    return [m for m in DEFAULT["scenes"] if m in have] + sorted(m for m in have if m not in DEFAULT["scenes"])


def parse(spec: str | dict | None) -> dict:
    """JSON-Text oder dict prüfen und mit den Standardwerten ergänzen."""
    if isinstance(spec, str):
        try:
            spec = json.loads(spec) if spec.strip() else {}
        except json.JSONDecodeError as e:
            raise PresetError(f"Shop-Fotosatz: kein gültiges JSON ({e})") from e
    cfg = {**DEFAULT, **(spec or {})}
    if not cfg["scenes"]:
        raise PresetError("Shop-Fotosatz: keine Szene gewählt")
    for s in cfg["scenes"]:
        if not load_mood(s).get("shop"):
            raise PresetError(f"Shop-Fotosatz: '{s}' ist keine Shop-Szene")
    cfg["variants"] = [v for v in cfg["variants"] if v.get("on", True)]
    if not cfg["variants"]:
        raise PresetError("Shop-Fotosatz: keine Farbvariante gewählt")
    names = [slug(v["name"]) for v in cfg["variants"]]
    if "" in names or len(set(names)) < len(names):
        raise PresetError("Shop-Fotosatz: jede Farbvariante braucht einen eigenen Namen")
    for v in cfg["variants"]:
        find_filament(v["filament"])
    parse_formats(cfg["format"])
    ap = [a.strip() for a in cfg["aperture"].split(",") if a.strip()]
    if not ap or set(ap) - set(APERTURES):
        raise PresetError("Shop-Fotosatz: keine gültige Schärfe gewählt (open, closed)")
    cfg["aperture"] = ",".join(dict.fromkeys(ap))
    return cfg


def shots(cfg: dict, part: str, custom: list[dict] | None = None) -> list[dict]:
    """Alle Fotos des Satzes: variant (Index), scene, view (Key) oder custom, format, aperture, png und jpg (relativ zu Shop/)."""
    out = []
    p = slug(part)
    cv = (custom or [None])[0]
    for i, v in enumerate(cfg["variants"]):
        for sc in cfg["scenes"]:
            sh = load_mood(sc)["shop"]
            views = [(sh["view"], cv)] + ([(e, None) for e in sh.get("extra", [])] if cfg["extra"] and i == 0 else [])
            for k, (view, c) in enumerate(views):
                for fmt, ap in ((f, a) for f in parse_formats(cfg["format"]) for a in cfg["aperture"].split(",")):
                    fx = "" if fmt == "16:9" else "_" + fmt.replace(":", "x")
                    key = view
                    if c:            # andere Perspektive -> anderer Name, sonst hielte "Fortsetzen" das alte Bild für fertig
                        key = "eigene_" + hashlib.md5(json.dumps(c, sort_keys=True).encode()).hexdigest()[:6]
                    name = "-".join(x for x in (p, sh["slug"], slug(v["name"]), slug(view) if k else "", APERTURES[ap],
                                                "" if fmt == "1:1" else fmt.replace(":", "x")) if x)
                    folder = "-".join(x for x in (sc.removeprefix("shop_"), slug(v["filament"]), APERTURES[ap]) if x)
                    out.append({"variant": i, "scene": sc, "view": view, "custom": c and {**c, "name": key},
                                "format": fmt, "aperture": ap, "dir": f"original/{folder}",
                                "stem": f"{key}{fx}.png", "jpg": name + ".jpg"})
    return out


def layout_for(objs) -> str:
    """Baugruppen zusammengebaut. Einzelteile wie gedruckt, wenn sie so sicher liegen (Sichtseite oben),
    sonst so, wie sie von selbst zum Liegen kommen."""
    if any(o.get("pr_asm") is not None for o in objs):
        return "assembled"
    from . import arrange
    return "upright" if arrange.print_pose_stable(arrange.prepare(objs)) else "stable"


def export_jpg(png: Path, jpg: Path, quality: int = 92) -> None:
    """PNG -> JPEG in Blender (ohne weitere Farbumrechnung)."""
    import bpy
    img = bpy.data.images.load(str(png), check_existing=False)
    try:
        sc = bpy.context.scene
        s, keep = sc.render.image_settings, None
        keep = (s.file_format, s.color_mode, s.quality)
        vs = sc.view_settings
        view = (vs.view_transform, vs.look, vs.exposure, vs.gamma)
        vs.look = "None"
        vs.view_transform, vs.exposure, vs.gamma = "Standard", 0.0, 1.0
        s.file_format, s.color_mode, s.quality = "JPEG", "RGB", quality
        img.save_render(str(jpg), scene=sc)
        s.file_format, s.color_mode, s.quality = keep
        vs.look = "None"
        vs.view_transform = view[0]
        vs.look, vs.exposure, vs.gamma = view[1:]
    finally:
        bpy.data.images.remove(img)


def render_variant(objs, cfg: dict, todo: list[dict], out: Path, quality: str, samples=None, log=print,
                   progress=None) -> int:
    """Alle noch fehlenden Fotos einer Farbvariante rendern und als JPEG ablegen."""
    from . import scene
    layout = layout_for(objs)
    n = 0
    for sc in dict.fromkeys(s["scene"] for s in todo):
        mood = load_mood(sc)
        mine = [s for s in todo if s["scene"] == sc]
        sh = mood["shop"]
        stand = {k: sh[k] for k in ("azimuth", "elevation") if k in sh}
        for s in mine:
            d = out / s["dir"]
            png = d / f"{layout}_{s['stem']}"
            if progress:
                progress(s["jpg"])
            m = {**mood, "dof": {**mood["dof"], "sharp": True}} if s["aperture"] == "closed" and mood.get("dof") else mood
            scene.render_views(objs, m, [] if s["custom"] else [layout], [] if s["custom"] else
                               [replace(VIEWS[s["view"]], **(stand if s["view"] == sh["view"] else {}))],
                               [s["format"]], quality, d, samples=samples, skip_existing=True,
                               custom=[s["custom"]] if s["custom"] else [], distances=["normal"], distance_var=0.0,
                               log=lambda t: None if t.startswith("Geplant") else log(t))
            if s["custom"]:
                png = d / f"{s['custom']['layout']}_{s['stem']}"
            if not png.is_file():
                log(f"FEHLER: {s['jpg']} wurde nicht gerendert")
                continue
            jpg = out / s["jpg"]
            if not jpg.is_file() or jpg.stat().st_mtime < png.stat().st_mtime:
                export_jpg(png, jpg)
            n += 1
    return n
