"""CLI-Einstieg von print-render.

In Blender::

    blender -b -P render.py -- --input teil.gcode.3mf [--mood studio] [--views all]
        [--format 16:9,9:16] [--quality preview|final] [--filament "PLA Silk+/Gold"]

Stand Meilenstein 4: liest die 3MF, baut die Druckbahnen als Geometrie, wählt das Material
(Bambu-Filament-ID bzw. Typ/Profilname) und rendert feste Ansichten im gewählten Mood nach
output/<teil>/<mood>/<ansicht>[_9x16].png.
Ohne Blender (``python render.py --input …``) gibt es nur die Auswertung der 3MF;
``python render.py --list-filaments`` listet die Bambu-Filamentbibliothek.
"""
from __future__ import annotations

import argparse
import json
from dataclasses import replace
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "addon"))
# Zeilenweise ausgeben: in Blender ist stdout bei einer Pipe sonst blockgepuffert -> das Studio sähe
# die Meldungen erst am Ende des Auftrags (Blender ignoriert PYTHONUNBUFFERED)
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(line_buffering=True)
    except (AttributeError, ValueError):
        pass

from printrender.gcode import DETAIL_LEVELS, parse_gcode  # noqa: E402
from printrender.inspect3mf import _print_human, inspect  # noqa: E402
from printrender.materials import PresetError  # noqa: E402
from printrender.moods import (VIEWS, apply_overrides, load_mood, parse_formats,  # noqa: E402
                               parse_layouts, parse_views)
from printrender.threemf import ThreeMFError, open_project  # noqa: E402

try:
    import bpy  # noqa: F401
    IN_BLENDER = True
except ImportError:
    IN_BLENDER = False


def step(text, pct=None):
    from printrender.progress import step as _s
    _s(text, pct)


def _script_args() -> list[str]:
    # Blender übergibt Skript-Argumente nach "--".
    if "--" in sys.argv:
        return sys.argv[sys.argv.index("--") + 1:]
    return sys.argv[1:]


def _args():
    ap = argparse.ArgumentParser(prog="render.py", description="print-render")
    ap.add_argument("--input", help="Bambu-.3mf (gesliced: *.gcode.3mf) oder STEP/STL/OBJ/3MF zum Slicen")
    sl = ap.add_argument_group("Slicen (STEP/STL/OBJ/ungeslicte 3MF, mit Bambu Studio im Hintergrund)")
    sl.add_argument("--printer", default="X1C", help="X1C, X1E, P1S, P1P, P2S, A1, A1M, A2L, H2D, H2S, H2C, X2D")
    sl.add_argument("--nozzle", type=float, default=0.4, help="Düse in mm: 0.2, 0.4, 0.6, 0.8")
    sl.add_argument("--layer-height", type=float, help="Schichthöhe in mm (Standard: Profil des Druckers)")
    sl.add_argument("--process", dest="slice_quality", help="Prozess-Variante: Standard, Fine, Optimal, Strength, Draft")
    sl.add_argument("--walls", type=int, help="Anzahl Wände")
    sl.add_argument("--infill", type=float, help="Füllung in Prozent")
    sl.add_argument("--set", action="append", default=[], metavar="KEY=WERT",
                    help="beliebige Bambu-Einstellung, z. B. --set seam_position=back --set ironing_type=top")
    sl.add_argument("--no-orient", action="store_true", help="Lage aus der Datei übernehmen, nicht automatisch ausrichten")
    sl.add_argument("--print-rot", default="",
                    help='gewählte Druckrichtung je Teil als JSON {"Teilname" oder "*": 3x3-Drehmatrix}')
    sl.add_argument("--orient-candidates", default="", metavar="ORDNER",
                    help="nur sinnvolle Druckrichtungen berechnen (für die Studio-Vorschau), nicht slicen")
    sl.add_argument("--single", action="store_true",
                    help="STEP mit mehreren Körpern als ein Teil behandeln (keine Baugruppe)")
    sl.add_argument("--reslice", action="store_true", help="auch eine bereits geslicte 3MF neu slicen")
    ap.add_argument("--plate", type=int, default=1)
    ap.add_argument("--detail", choices=sorted(DETAIL_LEVELS), default="visible")
    ap.add_argument("--support", action="store_true")
    ap.add_argument("--profile-points", type=int, default=8, help="Punkte je Bahn-Querschnitt")
    ap.add_argument("--output", default=str(ROOT / "output"))
    ap.add_argument("--skip-existing", action="store_true", help="vorhandene Bilder nicht neu rendern (Fortsetzen)")
    ap.add_argument("--save-blend", action="store_true", help=".blend mit speichern")
    ap.add_argument("--no-render", action="store_true", help="nur Geometrie bauen")
    ap.add_argument("--custom-views", default="",
                    help="eigene Ansichten (JSON-Datei oder -Text), z. B. aus dem Studio: "
                         '[{"name":"eigene_1","layout":"upright","yaw":30,"azimuth":-35,"elevation":20,"zoom":1}]')
    ap.add_argument("--distances", default="normal",
                    help="Abstandsstufen der Fotos: nah, normal, weit (Komma-Liste, jede Stufe wird gerendert)")
    ap.add_argument("--distance-var", type=float, default=15.0,
                    help="zufällige Abstandsänderung je Bild/Video in Prozent (0 = immer gleich)")
    ap.add_argument("--image-dir", default="", help="Bilder hierhin statt in den Ausgabeordner (Probebild)")
    ap.add_argument("--only-custom", action="store_true", help="nur die eigenen Ansichten rendern (kein Video)")
    ap.add_argument("--custom-video", action="store_true",
                    help="statt Bildern: je eigener Ansicht eine Kamerafahrt, die genau dort beginnt")
    ap.add_argument("--shop-set", default=None, metavar="JSON",
                    help="Shop-Fotosatz statt Einzelbildern: Szenen × Farbvarianten in gleicher Perspektive nach "
                         "<Teil>/Shop (\"\" = Standard; siehe addon/printrender/shop.py). Erste eigene Ansicht = Perspektive")
    ap.add_argument("--export-poses", default="", metavar="ORDNER",
                    help="statt zu rendern: alle Lagen als vereinfachte Netze für die Studio-Vorschau speichern")
    ap.add_argument("--samples", type=int, help="Samples (sonst je nach --quality)")
    ap.add_argument("--material", help="Preset erzwingen, z. B. pla_cf, petg_hf (sonst automatisch)")
    ap.add_argument("--colour", "--color", dest="colour", help="Farbe erzwingen, z. B. '#1A1A1A'")
    ap.add_argument("--bed", choices=["auto", "smooth", "textured"], default="auto",
                    help="Druckplatte für die Unterseite: smooth (Smooth PEI, glänzend), textured "
                         "(Textured PEI, gekörnt); auto = aus der 3MF")
    ap.add_argument("--filament", help="Bambu-Filament aus der Bibliothek erzwingen, z. B. 'PLA Silk+/Gold' "
                                       "oder 'PLA Basic' (Liste: python render.py --list-filaments)")
    ap.add_argument("--list-filaments", action="store_true", help="Alle Bambu-Linien und Farben auflisten")
    ap.add_argument("--mood", default="studio",
                    help="Umgebung/Licht aus presets/moods: studio, desk, dark, gaming, cozy")
    ap.add_argument("--layouts", default="all",
                    help="Anordnung der Teile: all | Liste aus upright, lean, stacked, beside, lying, flipped")
    ap.add_argument("--exposure", type=float, help="Belichtung in Blendenstufen (EV) zusätzlich, z. B. -0.5")
    ap.add_argument("--light", type=float, help="Lichtstärke-Faktor, z. B. 1.5")
    ap.add_argument("--accent", help="Akzent-/RGB-Farben, z. B. '#9B30FF,#FF2D95' (gaming)")
    ap.add_argument("--fstop", type=float, help="Blende für Schärfentiefe (0 = aus)")
    ap.add_argument("--views", default="all",
                    help="all | standard | Liste aus " + ", ".join(VIEWS))
    ap.add_argument("--format", default="16:9", help="Bildformat(e): 16:9, 9:16, 1:1, 4:5 (Komma-Liste)")
    ap.add_argument("--quality", choices=["preview", "final"], default="preview",
                    help="preview: 1280 px, 64 Samples · final: 3840 px, 512 Samples")
    ap.add_argument("--video", choices=["turntable"],
                    help="Turntable-Video (MP4) statt Standbildern; Formate über --format (z. B. 16:9,9:16)")
    ap.add_argument("--with-images", action="store_true",
                    help="mit --video: danach auch die Standbilder rendern (Studio: ein Auftrag = Bilder + Kamerafahrt)")
    ap.add_argument("--video-layout", default="stable",
                    help="Anordnung(en) im Video, Komma-Liste (Standard: stable = sicher hingelegt). "
                         "auto = Einzelteil hingelegt + umgedreht, Baugruppe zusammengebaut + auseinandergebaut")
    ap.add_argument("--explode-seed", type=int, default=5,
                    help="Anordnung 'auseinandergebaut' variieren (5 = Standard, andere Zahl = andere Verteilung)")
    ap.add_argument("--long-edge", type=int,
                    help="Lange Bildkante in Pixel für Bilder und Videos (z. B. 1920 = 1080p, 3840 = 4K)")
    ap.add_argument("--seconds", type=float, default=12.0, help="Videolänge in Sekunden")
    ap.add_argument("--arc", type=float, default=80.0, help="Kamerabogen in Grad (Kamera fährt, Teil steht)")
    ap.add_argument("--fps", type=int, default=30)
    ap.add_argument("--push-in", type=float, default=0.0, help="Heranfahren während des Videos (0 = kein Zoom)")
    return ap.parse_args(_script_args())


def _slug(s: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def _list_filaments() -> None:
    from printrender.materials import load_library
    sys.stdout.reconfigure(encoding="utf-8")
    for fid, line in load_library().items():
        cols = ", ".join((c["name"].get("de") or c["name"].get("en", "")) + ("*" if c["kind"] != "solid" else "")
                         for c in line["colours"])
        print(f"{line['name']:<22} {fid}  Preset {line['preset']:<17} {cols}")
    print()
    print("* = Verlauf/Mehrfarbig.  Beispiel: --filament \"PLA Silk+/Gold\"")


def _build_assembly(a):
    """Baugruppe (assembly.json): jedes Druckteil aus seinem G-Code, Kaufteile aus STL."""
    import json

    import bpy
    from mathutils import Matrix

    from printrender import blender_build as bb
    from printrender import blender_materials as bm

    f = Path(a.input)
    asm = json.loads(f.read_text(encoding="utf-8"))
    base = f.parent
    bb.clear_scene()
    root = bpy.data.objects.new(asm["name"], None)
    bpy.context.scene.collection.objects.link(root)
    stats_all = {"objects": 0, "verts": 0, "faces": 0, "offset_mm": None, "materials": {}}
    first_res = None
    for e in asm["parts"]:
        if e["kind"] != "print":
            bb.hardware_object(e["name"], base / e["stl"], parent=root)
            continue
        with open_project(base / e["gcode_3mf"]) as proj:
            info = proj.info
            plate = info.plates[0]
            if bm.PLATE is None or a.bed == "auto":
                bm.PLATE = a.bed if a.bed != "auto" else bm.plate_kind(info.settings.bed_type)
            res = parse_gcode(proj.iter_gcode_lines(plate.index), DETAIL_LEVELS[a.detail],
                              include_support=a.support,
                              initial_tool=plate.filaments[0].index if plate.filaments else 0)
        first_res = first_res or res
        proot, stats = bb.build_print(res.paths, plate.filaments, e["name"], k=a.profile_points, center=False,
                                      preset_override=a.material, colour_override=a.colour,
                                      filament_override=a.filament, support=res.support)
        m = Matrix(e["plate_to_assembly"])
        m.translation = m.translation * 0.001
        for ob in [o for o in bpy.data.objects if o.parent == proot]:
            ob["pr_src3mf"] = str((base / e["gcode_3mf"]).resolve())      # Modellform für die Studio-Vorschau
            ob["pr_offset_mm"] = [float(x) for x in stats["offset_mm"]]
            ob.parent = root
            ob["pr_asm"] = [x for row in m for x in row]
        bpy.data.objects.remove(proot, do_unlink=True)
        for k in ("objects", "verts", "faces"):
            stats_all[k] += stats[k]
        stats_all["materials"].update(stats["materials"])
        print(f"Teil {e['name']}: {stats['verts']:,} Vertices, Preset {', '.join(stats['materials'].values())}")
    n_hw = sum(p["kind"] != "print" for p in asm["parts"])
    print(f"Baugruppe '{asm['name']}': {stats_all['objects']} Druckteil(e), {n_hw} Kaufteil(e), "
          f"Druckplatte {bm.PLATE}")
    return asm["name"], root, stats_all, first_res


def run_blender(a) -> int:
    from mathutils import Vector

    from printrender import blender_build as bb

    if str(a.input).lower().endswith("assembly.json"):
        name, root, stats, res = _build_assembly(a)
        return _render_scene(a, name, root, stats, res)

    t0 = time.perf_counter()
    with open_project(a.input) as proj:
        info = proj.info
        if not info.sliced:
            print("FEHLER: Datei ist nicht gesliced und Slicen schlug fehl.", file=sys.stderr)
            return 2
        plate = next((p for p in info.plates if p.index == a.plate), None)
        if plate is None:
            print(f"FEHLER: Platte {a.plate} fehlt.", file=sys.stderr)
            return 2
        first_tool = plate.filaments[0].index if plate.filaments else 0
        step("G-Code einlesen")
        res = parse_gcode(proj.iter_gcode_lines(plate.index), DETAIL_LEVELS[a.detail],
                          include_support=a.support, initial_tool=first_tool)
    t_parse = time.perf_counter() - t0

    from printrender import blender_materials as bm
    settings = getattr(info, "settings", None) or getattr(info, "print_settings", None)
    bed_type = getattr(settings, "bed_type", "") if settings else ""
    bm.PLATE = a.bed if a.bed != "auto" else bm.plate_kind(bed_type)
    print(f"Druckplatte: {bm.PLATE} ({bed_type or 'unbekannt'})")

    bb.clear_scene()
    t1 = time.perf_counter()
    step("Druckbahnen als 3D-Modell aufbauen")
    root, stats = bb.build_print(res.paths, plate.filaments, info.name, k=a.profile_points,
                                 preset_override=a.material, colour_override=a.colour,
                                 filament_override=a.filament, support=res.support)
    t_build = time.perf_counter() - t1
    for ob in [o for o in bpy.data.objects if o.parent == root]:
        ob["pr_src3mf"] = str(Path(a.input).resolve())                    # Modellform für die Studio-Vorschau
        ob["pr_offset_mm"] = [float(x) for x in stats["offset_mm"]]
    print(f"Geometrie: {stats['objects']} Objekt(e), {stats['verts']:,} Vertices, "
          f"{stats['faces']:,} Faces  (G-Code {t_parse:.1f} s, Mesh {t_build:.1f} s)")
    for f in plate.filaments:
        print(f"Material Werkzeug {f.index}: {f.type} {a.colour or f.colour} -> Preset {stats['materials'][f.index]}")

    return _render_scene(a, info.name, root, stats, res)


def _render_shop(a) -> int:
    """Shop-Fotosatz: je Farbvariante das Teil einmal aufbauen, dann alle Szenen fotografieren."""
    from printrender import custom, shop
    cfg = shop.parse(a.shop_set)
    if str(a.input).lower().endswith("assembly.json"):
        name = json.loads(Path(a.input).read_text(encoding="utf-8"))["name"]
    else:
        with open_project(a.input) as proj:
            name = proj.info.name
    out = Path(a.image_dir) if a.image_dir else Path(a.output) / name / "Shop"
    cviews = custom.load(a.custom_views) if a.custom_views else []
    todo = shop.shots(cfg, name, cviews)
    print(f"Geplant: {len(todo)} Bilder")
    if a.long_edge:
        from printrender import moods as _m
        for q in _m.QUALITY.values():
            q["long_edge"] = a.long_edge
    a._shop = {"cfg": cfg, "out": out, "todo": todo, "done": 0}
    for i, v in enumerate(cfg["variants"]):
        mine = [s for s in todo if s["variant"] == i]
        if a.skip_existing and all(_shop_done(out, s) for s in mine):
            for s in mine:
                print(f"Bild {s['jpg']} vorhanden, übersprungen")
            a._shop["done"] += len(mine)
            continue
        a._shop["mine"], a.filament = mine, v["filament"]
        step(f"Farbe {v['name']} ({v['filament']}) aufbauen")
        rc = run_blender(a)
        if rc:
            return rc
    print(f"Shop-Fotos: {a._shop['done']} von {len(todo)} -> {out}")
    return 0 if a._shop["done"] == len(todo) else 1


def _shop_done(out, s) -> bool:
    """JPEG da und mindestens so neu wie sein Original (Original-Ordner enthält die Filamentsorte)."""
    jpg = out / s["jpg"]
    pngs = list((out / s["dir"]).glob(f"*_{s['stem']}"))
    return jpg.is_file() and bool(pngs) and all(jpg.stat().st_mtime >= p.stat().st_mtime for p in pngs)


def _render_scene(a, name, root, stats, res) -> int:
    import bpy

    from printrender import arrange as _arr
    _arr.EXPLODE_SEED = a.explode_seed
    from printrender import blender_build as bb

    tag = a.material or (_slug(a.filament) if a.filament else "")
    out = Path(a.output) / name / (a.mood + (f"-{tag}" if tag else "") + ("-1080p" if a.long_edge == 1920 else ""))
    if getattr(a, "image_dir", ""):
        out = Path(a.image_dir)
    objs = [o for o in bpy.data.objects if o.parent == root]
    lo, hi = bb.world_bbox(objs)
    print(f"Teilgrösse: {(hi.x - lo.x) * 1000:.1f} x {(hi.y - lo.y) * 1000:.1f} x {(hi.z - lo.z) * 1000:.1f} mm")

    if getattr(a, "_shop", None) and not a.no_render:
        from printrender import shop
        sh = a._shop
        bb.enable_gpu()

        def progress(jpg, n=[0]):
            step(f"Bild {sh['done'] + n[0] + 1} von {len(sh['todo'])} rendern: {jpg}",
                 100 * (sh["done"] + n[0]) / max(len(sh["todo"]), 1))
            n[0] += 1
        sh["done"] += shop.render_variant(objs, sh["cfg"], sh["mine"], sh["out"], a.quality, a.samples,
                                          progress=progress)
        return 0

    if a.distances.strip().lower() == "all":
        a.distances = "nah,normal,weit"
    if a.export_poses:
        from printrender import custom
        mood = apply_overrides(load_mood(a.mood), a.exposure, a.light, a.accent, a.fstop)
        custom.export_poses(objs, parse_layouts(a.layouts), Path(a.export_poses), mood)
        return 0

    if not a.no_render:
        from printrender import custom, scene
        mood = apply_overrides(load_mood(a.mood), a.exposure, a.light, a.accent, a.fstop)
        cviews = custom.load(a.custom_views) if a.custom_views else []
        layouts = parse_layouts(a.layouts)
        views = parse_views(a.views)
        formats = parse_formats(a.format)
        step("Raum, Licht und Materialien laden")
        dev = bb.enable_gpu()
        print(f"Mood '{mood['label']}', {len(layouts)} Anordnung(en) × {len(views)} Ansicht(en) × {len(formats)} Format(e), "
              f"Qualität {a.quality} ({dev}) -> {out}")
        t2 = time.perf_counter()
        if a.long_edge:
            from printrender import moods as _m, video as _v
            for q in _m.QUALITY.values():
                q["long_edge"] = a.long_edge
            _v.VIDEO_QUALITY["final"]["long_edge"] = a.long_edge
        if a.custom_video:
            from printrender import video
            for cv, fmt in [(c, f) for c in cviews for f in formats]:
                suffix = "" if fmt == "16:9" else "_" + fmt.replace(":", "x")
                vf = out / f"kamerafahrt_{cv['layout']}_{cv['name']}{suffix}.mp4"
                if a.skip_existing and vf.exists():
                    print(f"Video {vf.name} vorhanden, übersprungen")
                    continue
                video.render_view_video(objs, mood, cv, fmt, a.quality, vf, seconds=a.seconds,
                                        fps=a.fps, samples=a.samples)
            print(f"Video(s) in {time.perf_counter() - t2:.0f} s")
            return 0
        if a.only_custom:
            layouts, views = [], []
        if a.video and not a.only_custom:
            from printrender import video
            if a.video_layout.strip().lower() == "auto":
                asm = [o for o in objs if o.get("pr_asm") is not None]
                # Einzelteil: hingelegt und umgedreht (zeigt die andere Seite), sofern es so stabil liegt
                vlayouts = (["assembled"] + (["exploded"] if len(asm) >= 2 else [])) if asm else ["stable", "flipped"]
            else:
                vlayouts = parse_layouts(a.video_layout)
            for layout, fmt in [(L, f) for L in vlayouts for f in formats]:
                suffix = "" if fmt == "16:9" else "_" + fmt.replace(":", "x")
                vf = out / f"kamerafahrt_{layout}{suffix}.mp4"
                if a.skip_existing and vf.exists():
                    print(f"Video {vf.name} vorhanden, übersprungen")
                    continue
                video.render_turntable(objs, mood, layout, fmt, a.quality,
                                       out / f"kamerafahrt_{layout}{suffix}.mp4", seconds=a.seconds,
                                       fps=a.fps, push_in=a.push_in, samples=a.samples, arc_deg=a.arc,
                                       distance_var=a.distance_var / 100.0, distances=a.distances)
            print(f"Video(s) in {time.perf_counter() - t2:.0f} s")
            if not a.with_images:
                return 0
            t2 = time.perf_counter()
        files = scene.render_views(objs, mood, layouts, views, formats, a.quality, out,
                                   seam_mm=bb.seam_point_mm(res.paths) if stats["offset_mm"] is not None else None,
                                   offset_mm=stats["offset_mm"], samples=a.samples,
                                   skip_existing=a.skip_existing, custom=cviews,
                                   distances=[d.strip() for d in a.distances.split(",") if d.strip()],
                                   distance_var=a.distance_var / 100.0)
        print(f"{len(files)} Bild(er) in {time.perf_counter() - t2:.1f} s")

    if a.save_blend:
        f = out / f"{name}.blend"
        bpy.ops.wm.save_as_mainfile(filepath=str(f), compress=True)
        print(f"Blend: {f}")
    return 0


def _ensure_sliced(a) -> int:
    """STEP/STL/OBJ/ungeslicte 3MF erst mit Bambu Studio slicen; a.input zeigt danach auf die *.gcode.3mf."""
    from printrender import slicer
    src = Path(a.input)
    if not (a.reslice or slicer.needs_slicing(src)):
        return 0
    extra = {}
    for kv in a.set:
        if "=" not in kv:
            print(f"FEHLER: --set erwartet KEY=WERT, nicht '{kv}'", file=sys.stderr)
            return 2
        k, v = kv.split("=", 1)
        extra[k.strip()] = v.strip()
    fil = "Bambu " + a.filament.rpartition("/")[0] if a.filament and "/" in a.filament else (
        "Bambu " + a.filament if a.filament else "Bambu PLA Basic")
    st = slicer.SliceSettings(printer=a.printer, nozzle=a.nozzle, layer_height=a.layer_height,
                              quality=a.slice_quality, filament=fil, walls=a.walls, infill=a.infill,
                              orient=not a.no_orient, extra=extra)
    stem = src.name.split(".")[0]
    work = (Path(a.output) / stem / "slice").resolve()
    from printrender import assembly
    rots = json.loads(a.print_rot) if a.print_rot else {}
    key = repr(st) + f"|orient{assembly.ORIENT_VERSION}"
    if rots:
        import hashlib
        key += "|rot" + hashlib.md5(json.dumps(rots, sort_keys=True).encode()).hexdigest()[:10]
    try:
        if src.suffix.lower() in (".step", ".stp") and not a.single:
            done = work / "assembly.json"
            if done.is_file() and not a.reslice and done.stat().st_mtime > src.stat().st_mtime \
                    and json.loads(done.read_text(encoding="utf-8")).get("settings") == key:
                print(f"Baugruppe bereits geslict: {done}")
                a.input = str(done)
                return 0
            step("STEP-Datei in Einzelteile zerlegen")
            man = assembly.split_step(src, work / "parts")
            if len(man["parts"]) > 1:
                step(f"Baugruppe slicen ({len(man['parts'])} Teile, Bambu Studio)")
                a.input = str(assembly.slice_assembly(src, st, work, manifest=man, settings_key=key, rots=rots))
                return 0
        cached = work / f"{stem}.gcode.3mf"
        info_f = work / "_slice" / "slice_info.json"
        if cached.is_file() and info_f.is_file() and not a.reslice \
                and cached.stat().st_mtime > src.stat().st_mtime \
                and json.loads(info_f.read_text(encoding="utf-8")).get("settings") == key:
            print(f"Bereits geslict: {cached}")
            a.input = str(cached)
            return 0
        if (st.orient or rots) and src.suffix.lower() in (".step", ".stp", ".stl"):
            # Einzelteil: gleiche Drucklagen-Wahl wie bei Baugruppen
            stl = src
            if src.suffix.lower() != ".stl":
                step("STEP-Datei in Einzelteile zerlegen")
                man = assembly.split_step(src, work / "parts")
                stl = work / "parts" / man["parts"][0]["file"]
            R = rots.get("*") or rots.get(stem) or (next(iter(rots.values())) if rots else None)
            step("Drucklage bestimmen (wie in Bambu Studio hinlegen)" if R is None else "Gewählte Drucklage anwenden")
            src = assembly.oriented_copy(stl, work / f"{stem}__druck.stl", R=R)
            st = replace(st, orient=False)
        step("Slicen mit Bambu Studio")
        g = slicer.slice_model(src, st, work, settings_key=key)
        if g != cached:
            g = g.replace(cached)
        a.input = str(g)
    except slicer.SliceError as e:
        print("FEHLER:", e, file=sys.stderr)
        return 2
    return 0


def _orient_candidates(a) -> int:
    """Sinnvolle Druckrichtungen je Druckteil + vereinfachtes Netz für die Vorschau im Studio."""
    import numpy as np

    from printrender import assembly, custom, slicer
    src = Path(a.input)
    out = Path(a.orient_candidates)
    out.mkdir(parents=True, exist_ok=True)
    meta = {"source": str(src), "fixed": False, "parts": []}
    if not slicer.needs_slicing(src) or src.suffix.lower() == ".3mf":
        meta["fixed"] = True                       # 3MF: Lage steht in der Datei
        (out / "candidates.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
        print("Druckrichtung ist durch die Datei vorgegeben.")
        return 0
    stem = src.name.split(".")[0]
    work = (Path(a.output) / stem / "slice").resolve()
    if src.suffix.lower() == ".stl":
        parts = [(stem, src)]
    else:
        step("STEP-Datei in Einzelteile zerlegen")
        man = assembly.split_step(src, work / "parts")
        parts = [(p["name"], work / "parts" / p["file"]) for p in man["parts"] if p["kind"] == "print"]
    for i, (name, stl) in enumerate(parts):
        step(f"Druckrichtungen bewerten: {name}", 100 * i / max(len(parts), 1))
        tri = assembly.read_stl(stl)
        cands = assembly.orientation_candidates(tri)
        v = tri.reshape(-1, 3).astype(np.float64)
        f = np.arange(len(v)).reshape(-1, 3)
        size = float(np.linalg.norm(v.max(0) - v.min(0)))
        v2, f2 = custom.cluster_decimate(v, f, size / 160.0)
        fn = f"part_{i}.npz"
        np.savez_compressed(out / fn, verts=v2 * 0.001, faces=f2)      # Meter, wie im Viewer
        meta["parts"].append({"name": name if len(parts) > 1 else "*", "label": name, "mesh": fn,
                              "candidates": cands})
        print(f"{name}: {len(cands)} Druckrichtungen")
    (out / "candidates.json").write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    return 0


def main() -> int:
    a = _args()
    if a.list_filaments:
        _list_filaments()
        return 0
    if not a.input:
        print("FEHLER: --input fehlt.", file=sys.stderr)
        return 2
    if a.orient_candidates:
        return _orient_candidates(a)
    rc = _ensure_sliced(a)
    if rc:
        return rc
    if not IN_BLENDER and str(a.input).lower().endswith("assembly.json"):
        asm = json.loads(Path(a.input).read_text(encoding="utf-8"))
        for e in asm["parts"]:
            print(f"{e['kind']:<9} {e['name']:<40} {e.get('gcode_3mf') or e.get('stl')}")
        print("\n(Bilder: in Blender starten, siehe README.)")
        return 0
    if not IN_BLENDER:
        try:
            d = inspect(a.input, a.plate, a.detail, a.support)
        except ThreeMFError as e:
            print("FEHLER:", e, file=sys.stderr)
            return 2
        _print_human(d)
        print("\n(Geometrie und Bilder: in Blender starten, siehe README.)")
        return 0
    try:
        return _render_shop(a) if a.shop_set is not None else run_blender(a)
    except (ThreeMFError, PresetError) as e:
        print("FEHLER:", e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    code = main()
    if not IN_BLENDER or code:
        sys.exit(code)
    elif code:
        # im Hintergrundmodus Fehlercode an die Shell weitergeben
        import os
        os._exit(code)
