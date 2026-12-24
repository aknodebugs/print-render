"""Blender-Teil von Meilenstein 2: MeshData -> Blender-Objekte, einfache Kontrollszene.

Die richtige Studio-Szene, Materialien und Kameras kommen in Meilenstein 3/4; hier nur so
viel Licht und Kamera, dass man Schichtlinien und Naht beurteilen kann.
"""
from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path

import bpy
import numpy as np
from mathutils import Matrix, Vector

from .blender_materials import build_material
from .gcode import ToolPath
from .geometry import MeshData, sweep_paths
from .materials import find_filament, library_colour, load_preset, resolve_preset
from .threemf import Filament, parse_hex_colour

MM = 0.001   # Blender arbeitet in Metern


# --------------------------------------------------------------------------- Material

def filament_material(f: Filament, preset_override: str | None = None,
                      colour_override: str | None = None,
                      filament_override: str | None = None) -> tuple[bpy.types.Material, dict]:
    """Material aus dem passenden JSON-Preset (presets/materials) und der Filamentfarbe.

    filament_override: Bambu-Filament aus der Bibliothek, z. B. "PLA Silk+/Gold" (Preset + Farbe).
    Verlaufs-/Mehrfarbfilamente bekommen alle Farbtöne aus der Bibliothek.
    """
    lib_col = None
    if filament_override:
        _, line, lib_col = find_filament(filament_override)
        preset = load_preset(preset_override or line["preset"])
    else:
        preset = resolve_preset(f, override=preset_override)
        if not colour_override:
            lib_col = library_colour(f.tray_info_idx, f.colour)
    if colour_override:
        colours, kind = [parse_hex_colour(colour_override)], "solid"
    elif lib_col:
        colours, kind = [parse_hex_colour(h) for h in lib_col["hex"]], lib_col["kind"]
    else:
        colours, kind = [f.rgba], "solid"
    mat = build_material(preset, colours[0], f"filament_{f.index}_{preset['key']}",
                         colours=colours, colour_kind=kind)
    lin = [(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4) for c in colours[0][:3]]
    mat["pr_lum"] = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]
    if lib_col:
        mat["pr_colour_name"] = lib_col["name"].get("de") or lib_col["name"].get("en", "")
    return mat, preset


# --------------------------------------------------------------------------- Mesh

def mesh_from_data(name: str, m: MeshData, offset_mm: np.ndarray, tool_to_slot: dict[int, int]) -> bpy.types.Mesh:
    me = bpy.data.meshes.new(name)
    verts = (m.verts.astype(np.float64) - offset_mm) * MM
    me.vertices.add(m.n_verts)
    me.vertices.foreach_set("co", verts.astype(np.float32).ravel())
    me.loops.add(len(m.loop_verts))
    me.loops.foreach_set("vertex_index", m.loop_verts)
    me.polygons.add(m.n_faces)
    me.polygons.foreach_set("loop_start", m.loop_start)
    me.update(calc_edges=True)

    slots = np.vectorize(lambda t: tool_to_slot.get(int(t), 0), otypes=[np.int32])(m.face_tool) \
        if m.n_faces else np.zeros(0, np.int32)
    me.polygons.foreach_set("material_index", slots)

    feat = me.attributes.new("pr_feature", "INT", "FACE")
    feat.data.foreach_set("value", m.face_feature)
    layer = me.attributes.new("pr_layer", "INT", "FACE")
    layer.data.foreach_set("value", m.face_layer)
    if m.vert_plate is not None and len(m.vert_plate) == m.n_verts:
        pl = me.attributes.new("pr_plate", "FLOAT", "POINT")
        pl.data.foreach_set("value", m.vert_plate)
    for an, arr in (("pr_edge", m.vert_edge), ("pr_bead", m.vert_bead), ("pr_support", m.vert_support)):
        if arr is not None and len(arr) == m.n_verts:
            at = me.attributes.new(an, "FLOAT", "POINT")
            at.data.foreach_set("value", arr)

    # Rund schattieren, die flachen Deckel (k-Ecke) scharf lassen
    sharp = me.attributes.new("sharp_face", "BOOLEAN", "FACE")
    sharp.data.foreach_set("value", m.loop_total != 4)
    return me


def build_print(paths: list[ToolPath], filaments: list[Filament], name: str,
                k: int = 8, center: bool = True, preset_override: str | None = None,
                colour_override: str | None = None,
                filament_override: str | None = None, support: list | None = None) -> tuple[bpy.types.Object, dict]:
    """Ein Objekt je G-Code-Objekt-ID, alle unter einem Empty ``name``.

    Rückgabe: (Empty, Statistik). Das Teil steht mittig auf z=0 (wenn center=True).
    """
    by_obj: dict = defaultdict(list)
    for p in paths:
        by_obj[p.object_id].append(p)

    # gemeinsamer Ursprung: Mitte der XY-Box, Unterkante z=0
    if center and paths:
        xs = np.concatenate([np.asarray(p.points)[:, 0] for p in paths])
        ys = np.concatenate([np.asarray(p.points)[:, 1] for p in paths])
        zmin = min(p.points[0][2] - p.height for p in paths)
        offset = np.array([(xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2, zmin])
    else:
        offset = np.zeros(3)

    mats, presets = {}, {}
    for f in filaments:
        mats[f.index], presets[f.index] = filament_material(f, preset_override, colour_override, filament_override)
    root = bpy.data.objects.new(name, None)
    bpy.context.scene.collection.objects.link(root)

    stats = {"objects": 0, "verts": 0, "faces": 0, "offset_mm": offset,
             "materials": {i: p["key"] for i, p in presets.items()}}
    # Bahnform je Material: CF/GF füllen die Fugen, Schichtlinien sind flacher (Preset "bead")
    bead = next((p.get("bead") for p in presets.values() if p.get("bead")), None) or {}
    # Support wurde entfernt: Kontaktstellen rau/durchgehangen, ein paar Reste kleben noch
    smap = None
    import os
    if os.environ.get("PR_NO_SUPPORT_MARKS"):
        support = None
    if support:
        from .support_marks import SupportMap
        smap = SupportMap(support)
        main = max(by_obj, key=lambda o: len(by_obj[o]))
        rem = smap.remnants(by_obj[main], by_obj[main][0].tool)
        by_obj[main] = by_obj[main] + rem
        print(f"Support-Spuren: {len(support):,} Support-Bahnen, {len(rem)} Reststücke")
    for oid, ps in sorted(by_obj.items(), key=lambda kv: (kv[0] is None, kv[0] or 0)):
        kw = {"support": smap}
        if "exponent" in bead:
            kw["profile_exponent"] = bead["exponent"]
        if "overlap" in bead:
            kw["layer_overlap"] = bead["overlap"]
        m = sweep_paths(ps, k=k, **kw)
        if m.n_verts == 0:
            continue
        tools = sorted(set(int(t) for t in np.unique(m.face_tool)))
        tool_to_slot = {t: i for i, t in enumerate(tools)}
        me = mesh_from_data(f"{name}_obj{oid}", m, offset, tool_to_slot)
        for t in tools:
            if t not in mats:   # Werkzeug ohne Filament-Info
                mats[t], _ = filament_material(Filament(t, "?", "#808080"), preset_override, colour_override, filament_override)
            me.materials.append(mats[t])
        ob = bpy.data.objects.new(f"{name}_obj{oid}", me)
        ob.parent = root
        bpy.context.scene.collection.objects.link(ob)
        stats["objects"] += 1
        stats["verts"] += m.n_verts
        stats["faces"] += m.n_faces
    return root, stats


def world_bbox(objs) -> tuple[Vector, Vector]:
    """Exakte Welt-Bounding-Box aus den Vertices (auch für gedrehte Teile eng)."""
    lo = np.full(3, np.inf)
    hi = np.full(3, -np.inf)
    for ob in objs:
        if ob.type != "MESH" or not len(ob.data.vertices) or ob.hide_render:
            continue
        n = len(ob.data.vertices)
        co = np.empty(n * 3, np.float32)
        ob.data.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        m = np.array(ob.matrix_world, dtype=np.float64)
        w = co @ m[:3, :3].T.astype(np.float32) + m[:3, 3].astype(np.float32)
        lo = np.minimum(lo, w.min(axis=0))
        hi = np.maximum(hi, w.max(axis=0))
    return Vector(lo), Vector(hi)


# --------------------------------------------------------------------------- Kontrollszene

def enable_gpu(prefer=("OPTIX", "CUDA")) -> str:
    prefs = bpy.context.preferences.addons["cycles"].preferences
    for t in prefer:
        try:
            prefs.compute_device_type = t
            prefs.get_devices()
        except TypeError:
            continue
        devs = [d for d in prefs.devices if d.type == t]
        if devs:
            for d in prefs.devices:
                d.use = d.type == t
            bpy.context.scene.cycles.device = "GPU"
            return t
    bpy.context.scene.cycles.device = "CPU"
    return "CPU"


def clear_scene():
    for ob in list(bpy.data.objects):
        bpy.data.objects.remove(ob, do_unlink=True)
    for coll in (bpy.data.meshes, bpy.data.materials, bpy.data.lights, bpy.data.cameras):
        for block in list(coll):
            if block.users == 0:
                coll.remove(block)


def _look_at(ob, target: Vector):
    d = target - ob.location
    ob.rotation_euler = d.to_track_quat("-Z", "Y").to_euler()


def _area_light(name, loc, target, power, size, colour=(1, 1, 1), size_y=None, spread_deg=None):
    """Flächenlicht; mit size_y eine Rechteck-/Streifen-Softbox (size = Breite, size_y = Länge),
    spread_deg < 180 bündelt das Licht wie ein Wabengitter (härtere, gerichtete Kanten)."""
    ld = bpy.data.lights.new(name, "AREA")
    ld.energy = power
    ld.color = colour
    if size_y:
        ld.shape = "RECTANGLE"
        ld.size, ld.size_y = size, size_y
    else:
        ld.size = size
    if spread_deg:
        ld.spread = math.radians(spread_deg)
    ob = bpy.data.objects.new(name, ld)
    ob.location = loc
    bpy.context.scene.collection.objects.link(ob)
    _look_at(ob, target)
    return ob


def check_scene(lo: Vector, hi: Vector):
    """Neutrale Kontrollszene: heller Boden, drei Flächenlichter, graue Welt."""
    sc = bpy.context.scene
    size = (hi - lo).length
    centre = (lo + hi) / 2

    me = bpy.data.meshes.new("ground")
    s = size * 20
    me.from_pydata([(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [], [(0, 1, 2, 3)])
    ground = bpy.data.objects.new("ground", me)
    sc.collection.objects.link(ground)
    gm = bpy.data.materials.new("ground")
    gm.use_nodes = True
    gb = gm.node_tree.nodes["Principled BSDF"]
    gb.inputs["Base Color"].default_value = (0.35, 0.35, 0.35, 1)
    gb.inputs["Roughness"].default_value = 0.8
    me.materials.append(gm)

    world = bpy.data.worlds.new("check") if sc.world is None else sc.world
    sc.world = world
    world.use_nodes = True
    world.node_tree.nodes["Background"].inputs["Color"].default_value = (0.05, 0.05, 0.055, 1)

    d = size * 1.6
    # Leistung ~ Abstand^2, damit die Helligkeit unabhängig von der Teilgrösse ist
    for name, direc, k, sz in (("key", (-0.9, -1.0, 1.1), 22, 0.8),
                               ("fill", (1.2, -0.6, 0.5), 6, 1.2),
                               ("rim", (0.3, 1.3, 0.9), 18, 0.6)):
        v = Vector(direc).normalized() * d
        _area_light(name, centre + v, centre, k * v.length ** 2, size * sz)


def add_camera(name: str, location: Vector, target: Vector, lens_mm: float) -> bpy.types.Object:
    cd = bpy.data.cameras.new(name)
    cd.lens = lens_mm
    cd.clip_start = 0.001
    cd.clip_end = 100
    ob = bpy.data.objects.new(name, cd)
    ob.location = location
    bpy.context.scene.collection.objects.link(ob)
    _look_at(ob, target)
    return ob


def frame_camera(lo: Vector, hi: Vector, direction: Vector, lens_mm=50.0, aspect=1.6, margin=1.15):
    """Kamera aus Richtung `direction` auf die Box gerahmt (Kugel-Näherung)."""
    centre = (lo + hi) / 2
    radius = (hi - lo).length / 2
    sensor = 36.0
    fov = 2 * math.atan(sensor / 2 / lens_mm)
    fov_v = 2 * math.atan(math.tan(fov / 2) / aspect)
    dist = radius * margin / math.sin(min(fov, fov_v) / 2)
    return add_camera("cam_overview", centre + direction.normalized() * dist, centre, lens_mm)


def closeup_camera(objs, lo: Vector, hi: Vector, field_mm=14.0, lens_mm=100.0):
    """Nahaufnahme der Vorderwand (kleinstes Y) auf halber Höhe: zeigt Schichtlinien."""
    zmid = (lo.z + hi.z) / 2
    best = None
    for ob in objs:
        if ob.type != "MESH":
            continue
        n = len(ob.data.vertices)
        co = np.empty(n * 3, np.float32)
        ob.data.vertices.foreach_get("co", co)
        co = co.reshape(-1, 3)
        band = co[np.abs(co[:, 2] - zmid) < 0.002]
        if len(band):
            i = np.argmin(band[:, 1])
            if best is None or band[i, 1] < best[1]:
                best = band[i]
    target = Vector(best) if best is not None else (lo + hi) / 2
    dist = field_mm * MM * lens_mm / 36.0
    loc = target + Vector((0.25, -1.0, 0.35)).normalized() * dist
    return add_camera("cam_closeup", loc, target, lens_mm)


def seam_point_mm(paths: list[ToolPath]) -> np.ndarray | None:
    """Typische Nahtstelle: Median der Startpunkte der Aussenwände im mittleren Höhenband
    des grössten Objekts (in G-Code-Koordinaten, mm)."""
    walls = [p for p in paths if p.feature == "Outer wall" and len(p.points) > 20]
    if not walls:
        return None
    big = max({p.object_id for p in walls},
              key=lambda o: sum(len(p.points) for p in walls if p.object_id == o))
    # je Schicht die längste Aussenwand = äussere Hülle (Bohrungen sind auch "Outer wall")
    longest: dict[int, ToolPath] = {}
    for p in walls:
        if p.object_id == big and (p.layer not in longest or p.length > longest[p.layer].length):
            longest[p.layer] = p
    layers = sorted(longest)
    mid = layers[int(len(layers) * 0.35):int(len(layers) * 0.65) + 1]
    starts = np.array([longest[l].points[0] for l in mid])
    return np.median(starts, axis=0) if len(starts) else None


def seam_camera(target_mm: np.ndarray, offset_mm: np.ndarray, lo: Vector, hi: Vector,
                field_mm=10.0, lens_mm=100.0):
    target = Vector((target_mm - offset_mm) * MM)
    centre = (lo + hi) / 2
    out = Vector((target.x - centre.x, target.y - centre.y, 0))
    out = out.normalized() if out.length > 1e-9 else Vector((0, 1, 0))
    dist = field_mm * MM * lens_mm / 36.0
    loc = target + (out + Vector((0, 0, 0.3))).normalized() * dist
    return add_camera("cam_seam", loc, target, lens_mm)


def configure_cycles(samples: int, noise_threshold: float = 0.01):
    """Pfadverfolgung (Cycles) auf Fotoqualität: adaptive Abtastung bis zur Rauschschwelle,
    genug Lichtsprünge für Glanz und Transluzenz, scharfer Pixelfilter, Denoiser mit Albedo- und
    Normalen-Pass (erhält Kanten und Schichtlinien statt sie weichzuzeichnen)."""
    sc = bpy.context.scene
    c = sc.cycles
    sc.render.engine = "CYCLES"
    c.samples = samples
    # Freisteller: die adaptive Abtastung misst nur die Farbe, nicht die Deckkraft – unscharfe Kanten eines
    # schwarzen Teils würden sonst zu früh aufhören und ausfransen
    c.use_adaptive_sampling = not bpy.context.scene.render.film_transparent
    c.adaptive_threshold = noise_threshold
    # feine Schichtlinien liegen nahe am Pixelraster: genug Mindest-Samples, sonst Moiré
    c.adaptive_min_samples = min(256, samples)
    c.max_bounces = 16
    c.diffuse_bounces = 6
    c.glossy_bounces = 10
    c.transmission_bounces = 16
    c.transparent_max_bounces = 16
    c.volume_bounces = 2
    c.caustics_reflective = True
    c.caustics_refractive = True
    c.blur_glossy = 0.3            # nur gegen Glüh-Pixel, Reflexionen bleiben scharf
    c.sample_clamp_indirect = 20.0
    c.use_light_tree = True
    # 1,5 px Blackman-Harris wirkt wie der Tiefpassfilter einer echten Kamera: verhindert Moiré
    # zwischen Schichtlinien und Pixelraster (bei 1,0 px entstehen schräge Scheinlinien)
    c.filter_width = 1.5
    c.use_denoising = True
    c.denoiser = "OPENIMAGEDENOISE"
    c.denoising_input_passes = "RGB_ALBEDO_NORMAL"
    c.denoising_prefilter = "ACCURATE"
    if hasattr(c, "denoising_quality"):
        c.denoising_quality = "HIGH"
    sc.render.use_persistent_data = True


POST: dict | bool | None = None      # Kamera-Finish (post.py); False = aus, dict = Werte, None = Standard


def render_still(cam, path: Path, res=(1600, 1000), samples=96, view_transform="AgX",
                 noise_threshold: float = 0.01):
    sc = bpy.context.scene
    configure_cycles(samples, noise_threshold)
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.image_settings.file_format = "PNG"
    if view_transform:                      # None = Einstellung des Moods beibehalten
        sc.view_settings.view_transform = view_transform
    sc.camera = cam
    sc.render.filepath = str(path)
    import os
    crop = os.environ.get("PRINTRENDER_CROP")          # Entwicklung: nur Ausschnitt rendern "x0,y0,x1,y1" (0..1, y von unten)
    if crop:
        x0, y0, x1, y1 = (float(v) for v in crop.split(","))
        sc.render.use_border, sc.render.use_crop_to_border = True, False
        sc.render.border_min_x, sc.render.border_min_y, sc.render.border_max_x, sc.render.border_max_y = x0, y0, x1, y1
    if os.environ.get("PRINTRENDER_FILTER"):
        sc.cycles.filter_width = float(os.environ["PRINTRENDER_FILTER"])
    from . import live
    target = live.enabled()
    if target and not crop:
        sc.cycles.use_auto_tile = True
        sc.cycles.tile_size = live.TILE_SIZE
        with live.Live(target, Path(path).name, samples, sc.view_settings.exposure, res):
            bpy.ops.render.render(write_still=True)
    else:
        bpy.ops.render.render(write_still=True)
    if POST is not False and not os.environ.get("PRINTRENDER_NOPOST"):
        from . import post
        post.finish_file(path, POST)


# --------------------------------------------------------------------------- Kaufteile (Baugruppe)

def _hardware_material(name: str) -> bpy.types.Material:
    """Schrauben ISO 4762 schwarz brüniert, Scheiben/Muttern verzinkt, Einschmelzmuttern Messing,
    Dummies dunkler Kunststoff."""
    n = name.lower()
    if "einschmelz" in n or "insert" in n or "gewindeeinsatz" in n:
        key, col, metal, rough = "pr_hw_messing", (0.78, 0.56, 0.28), 1.0, 0.28
    elif "dummy" in n:
        key, col, metal, rough = "pr_hw_dummy", (0.04, 0.04, 0.045), 0.0, 0.55
    elif "schraube" in n or "screw" in n or "4762" in n:
        key, col, metal, rough = "pr_hw_bruniert", (0.06, 0.06, 0.065), 1.0, 0.32
    else:
        key, col, metal, rough = "pr_hw_verzinkt", (0.72, 0.73, 0.75), 1.0, 0.22
    mat = bpy.data.materials.get(key)
    if mat is None:
        mat = bpy.data.materials.new(key)
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes["Principled BSDF"]
        bsdf.inputs["Base Color"].default_value = (*col, 1.0)
        bsdf.inputs["Metallic"].default_value = metal
        bsdf.inputs["Roughness"].default_value = rough
    return mat


def hardware_object(name: str, stl_path, parent=None) -> bpy.types.Object:
    """Kaufteil aus STL (mm, Einbaulage) als Objekt; nur im zusammengebauten Zustand sichtbar."""
    from .assembly import read_stl
    tri = read_stl(Path(stl_path))
    verts, inv = np.unique(tri.round(5), axis=0, return_inverse=True)
    faces = inv.reshape(-1, 3)
    me = bpy.data.meshes.new(name)
    me.from_pydata((verts * MM).tolist(), [], faces.tolist())
    me.validate()
    me.materials.append(_hardware_material(name))
    for poly in me.polygons:
        poly.use_smooth = True
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    if parent is not None:
        ob.parent = parent
    ob["pr_hardware"] = True
    ob["pr_asm"] = [x for row in Matrix.Identity(4) for x in row]
    ob.hide_render = True
    return ob
