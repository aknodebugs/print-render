"""Mood-Szene (Studio-Hohlkehle oder Schreibtisch mit Deko), Licht, Kameras, Renderablauf (bpy).

Die Umgebung hängt an einem "Rig" (Empty) in der Teilmitte; für jede Standbild-Ansicht wird es um Z
auf die Kamera gedreht (wie ein Fotograf, der das Teil dreht): jede Seite bekommt dieselbe
Ausleuchtung, die Deko steht immer im Hintergrund.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Euler, Vector

import zlib
from dataclasses import replace as _replace

from mathutils import Matrix

from . import arrange as arr
from . import blender_build as bb
from .blender_materials import apply_finish, srgb_to_linear
from .moods import LAYOUT_LABELS, View, resolution, view_direction
from .threemf import parse_hex_colour

MM = 0.001


def _lin(colour: str, mood: dict | None = None) -> tuple[float, float, float]:
    """'#RRGGBB' oder 'accent1'/'accent2' (Akzentfarben des Moods) -> lineares RGB."""
    if mood is not None and isinstance(colour, str) and colour.startswith("accent"):
        acc = mood.get("accent") or ["#9B30FF", "#FF2D95"]
        i = int(colour[6:] or 1) - 1
        colour = acc[min(i, len(acc) - 1)]
    r, g, b, _ = parse_hex_colour(colour)
    return tuple(srgb_to_linear(c) for c in (r, g, b))


# --------------------------------------------------------------------------- Hohlkehle

def _cyclorama(size: float, cfg: dict) -> bpy.types.Object:
    """Boden -> Viertelkreis -> Rückwand, entlang X extrudiert (Masse in Vielfachen der Teilgrösse)."""
    y0 = size * cfg.get("behind", 1.3)
    r = size * cfg.get("radius", 3.0)
    h = size * cfg.get("height", 9.0)
    w = size * cfg.get("width", 16.0)
    front = size * cfg.get("front", 10.0)
    prof = [(-front, 0.0)]
    prof += [(y0 - (y0 + front) * t, 0.0) for t in (0.66, 0.33)][::-1]
    prof.append((y0, 0.0))
    for i in range(1, 17):
        t = math.pi / 2 * i / 16
        prof.append((y0 + r * math.sin(t), r - r * math.cos(t)))
    prof.append((y0 + r, h))
    prof.sort(key=lambda p: (p[1], p[0]))   # monoton: erst Boden, dann Bogen, dann Wand
    xs = (-w / 2, 0.0, w / 2)
    verts = [(x, y, z) for (y, z) in prof for x in xs]
    nx = len(xs)
    faces = [(i * nx + j, i * nx + j + 1, (i + 1) * nx + j + 1, (i + 1) * nx + j)
             for i in range(len(prof) - 1) for j in range(nx - 1)]
    me = bpy.data.meshes.new("backdrop")
    me.from_pydata(verts, [], faces)
    me.shade_smooth()
    ob = bpy.data.objects.new("backdrop", me)
    bpy.context.scene.collection.objects.link(ob)

    mat = bpy.data.materials.new("backdrop")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*_lin(cfg.get("colour", "#D6D6D9")), 1)
    bsdf.inputs["Roughness"].default_value = cfg.get("roughness", 0.55)
    bsdf.inputs["Specular IOR Level"].default_value = 0.3
    me.materials.append(mat)
    return ob


def build_mood(mood: dict, lo: Vector, hi: Vector, objs=None) -> bpy.types.Object:
    """Umgebung + Licht um das Teil aufbauen. Rückgabe: Rig-Empty (Teilmitte am Boden)."""
    sc = bpy.context.scene
    size = max((hi - lo).length, 0.01)
    centre = (lo + hi) / 2
    radius = max(hi.x - lo.x, hi.y - lo.y) / 2
    apply_finish(objs, mood.get("finish"))
    rig = bpy.data.objects.new("mood_rig", None)
    rig.location = (centre.x, centre.y, 0.0)
    sc.collection.objects.link(rig)
    col = lambda c: _lin(c, mood)  # noqa: E731

    env = mood.get("environment") or {"type": "cyclorama"}
    sc.render.film_transparent = False
    kind = env.get("type", "cyclorama")
    if kind == "cyclorama":
        bd = _cyclorama(size, env)
        bd.parent = rig
        bd["pr_desk"] = True
    elif kind == "ground":
        from .decor import build_ground
        build_ground(rig, env, radius, col)
    elif kind == "white":
        from .decor import build_white
        build_white(rig, radius)
    else:
        from .decor import build_desk
        build_desk(rig, env, radius, col)

    # Produktlicht: Abstand und Leistung skalieren mit der Teilgrösse (gleiche Helligkeit am Teil)
    gain = mood.get("light_gain", 1.0)
    d = size * 1.6
    target = Vector((0, 0, centre.z))
    # "desk": false – Effektlicht wirkt nicht auf die Tischplatte. Sonst spiegelt sich die kleine,
    # helle Fläche im lackierten Tisch als Lichtfleck mitten auf der Platte, ohne dass eine Lampe
    # im Bild ist (sieht aus, als läge eine Lichtquelle auf dem Tisch).
    no_desk = only_desk = None
    desk_ob = next((o for o in rig.children if o.get("pr_desk")), None)
    for l in mood.get("lights", []):
        v = Vector(l["direction"]).normalized() * d * l.get("distance", 1.0)
        ob = bb._area_light(f"light_{l.get('name', 'l')}", target + v, target,
                            l["power"] * v.length ** 2 * gain, size * l.get("size", 1.0),
                            col(l.get("colour", "#FFFFFF")),
                            size * l["size_y"] if l.get("size_y") else None, l.get("spread"))
        if l.get("desk") is False and desk_ob is not None:
            if no_desk is None:
                no_desk = bpy.data.collections.new("pr_not_desk")
                no_desk.objects.link(desk_ob)
                for co in no_desk.collection_objects:
                    co.light_linking.link_state = "EXCLUDE"
            ob.light_linking.receiver_collection = no_desk
        elif l.get("desk") == "only" and desk_ob is not None:      # nur Untergrund (Verlauf im Hintergrund)
            if only_desk is None:
                only_desk = bpy.data.collections.new("pr_only_desk")
                only_desk.objects.link(desk_ob)
            ob.light_linking.receiver_collection = only_desk
            ob.visible_glossy = False
        elif l.get("desk") == "diffuse" and desk_ob is not None:
            # Tisch bekommt Licht und Schatten, aber keinen Spiegelreflex der Lampe im Lack:
            # Zwilling nur für den Tisch ohne Glanz-Strahlen, das Original lässt den Tisch aus.
            if no_desk is None:
                no_desk = bpy.data.collections.new("pr_not_desk")
                no_desk.objects.link(desk_ob)
                for co in no_desk.collection_objects:
                    co.light_linking.link_state = "EXCLUDE"
            ob.light_linking.receiver_collection = no_desk
            twin = ob.copy()
            twin.data = ob.data.copy()
            twin.name = ob.name + "_desk"
            bpy.context.scene.collection.objects.link(twin)
            if only_desk is None:
                only_desk = bpy.data.collections.new("pr_only_desk")
                only_desk.objects.link(desk_ob)
            twin.light_linking.receiver_collection = only_desk
            twin.visible_glossy = False
            twin.parent = rig
        ob.parent = rig
    # Teillicht: wirkt NUR auf das gedruckte Teil (Lichtverknüpfung). Ein kleiner, heller Streifen setzt
    # an jeder Schicht eine feine Glanzlinie – so liest man im Foto die FDM-Struktur, ohne den Raum
    # heller zu machen.
    pl = mood.get("part_lights") or []
    lum = max((o.material_slots[0].material.get("pr_lum", 0.0) for o in objs or []
               if o.material_slots and o.material_slots[0].material), default=0.0)
    if pl and mood.get("part_light_adapt"):
        # helle Farben (Orange, Weiss) brauchen weniger Teillicht als Schwarz, sonst brennen die Kanten aus
        pl = [dict(l, power=l["power"] / (1.0 + 12.0 * lum)) for l in pl]
    if pl and objs:
        recv = bpy.data.collections.new("pr_part_receivers")
        for o in objs:
            if o.name not in recv.objects:
                recv.objects.link(o)
        for l in pl:
            v = Vector(l["direction"]).normalized() * d * l.get("distance", 1.0)
            ob = bb._area_light(f"partlight_{l.get('name', 'l')}", target + v, target,
                                l["power"] * v.length ** 2 * gain, size * l.get("size", 1.0),
                                col(l.get("colour", "#FFFFFF")),
                                size * l["size_y"] if l.get("size_y") else None, l.get("spread"))
            ob.light_linking.receiver_collection = recv
            ob.parent = rig
    # Tischlicht (Meter, Watt): wirkt NUR auf die Tischplatte. Grosse, weiche Flächen in den
    # Akzentfarben spiegeln sich im Lack als breiter Farbverlauf (Glanz der LED-Wand) – kein Fleck,
    # und am Teil ändert sich nichts. Die Lampe selbst ist nie im Bild.
    dl = mood.get("desk_lights") or []
    if dl and desk_ob is not None:
        if only_desk is None:
            only_desk = bpy.data.collections.new("pr_only_desk")
            only_desk.objects.link(desk_ob)
        for l in dl:
            ob = bb._area_light(f"desklight_{l.get('name', 'l')}", Vector(l["location"]),
                                Vector(l.get("target", (0, 0, 0))), l["power"] * gain,
                                l.get("size", 1.0), col(l.get("colour", "#FFFFFF")), l.get("size_y"),
                                l.get("spread"))
            ob.light_linking.receiver_collection = only_desk
            ob.visible_camera = False
            ob.parent = rig
    # Raumlicht in echten Massen (Meter, Watt): beleuchtet Tisch und Deko
    for l in mood.get("room_lights", []):
        loc = Vector(l["location"])
        tgt = Vector(l.get("target", (0, 0, 0)))
        ob = bb._area_light(f"room_{l.get('name', 'l')}", loc, tgt, l["power"] * gain,
                            l.get("size", 0.5), col(l.get("colour", "#FFFFFF")), l.get("size_y"),
                            l.get("spread"))
        ob.parent = rig

    wcfg = mood.get("world") or {}
    world = None
    if wcfg.get("hdri"):
        from . import assets
        tint = col(wcfg["tint"]) if wcfg.get("tint") else None
        world = assets.hdri_world(wcfg["hdri"], wcfg.get("strength", 0.5) * gain,
                                  wcfg.get("rotation", 0.0), tint, wcfg.get("follow", False),
                                  wcfg.get("saturation", 1.0))
    if world is None:
        world = sc.world or bpy.data.worlds.new("mood")
        sc.world = world
        world.use_nodes = True
        bg = world.node_tree.nodes["Background"]
        bg.inputs["Color"].default_value = (*col(wcfg.get("colour", "#FFFFFF")), 1)
        bg.inputs["Strength"].default_value = wcfg.get("strength", 0.2)

    bb.POST = mood.get("post")
    sc.view_settings.look = "None"
    sc.view_settings.view_transform = mood.get("view_transform", "AgX")
    look = mood.get("look")
    if look:
        try:
            sc.view_settings.look = look
        except TypeError:
            print(f"Hinweis: Look '{look}' gibt es in dieser Blender-Version nicht.")
    # exposure_adapt: auf das Teil belichten wie ein Fotograf – helle Farben knapper, sonst wird Orange zu Rosa
    sc.view_settings.exposure = mood.get("exposure", 0.0) - mood.get("exposure_adapt", 0.0) * math.sqrt(lum)
    from . import camera_look
    camera_look.apply(mood)
    return rig


def clear_rig(rig):
    if rig is None:
        return
    for ob in list(rig.children_recursive):
        bpy.data.objects.remove(ob, do_unlink=True)
    bpy.data.objects.remove(rig, do_unlink=True)


def aim_rig(rig, camera_dir: Vector, room_deg: float = 0.0):
    """Umgebung so drehen, dass die Kamera (Richtung vom Teil aus) "vorne" (-Y) steht.

    room_deg: Raum zusätzlich drehen, als stünde der Fotograf weiter links/rechts am Tisch und
    schaute schräg auf die Mitte. Das Produktlicht bleibt dabei relativ zur Kamera gleich."""
    v = Vector((camera_dir.x, camera_dir.y, 0))
    base = math.atan2(v.x, -v.y) if v.length > 1e-6 else 0.0
    room = math.radians(room_deg)
    rig.rotation_euler = Euler((0, 0, base + room))
    from . import assets
    assets.rotate_world(base + room)
    comp = Matrix.Rotation(-room, 4, "Z")
    for ob in rig.children:
        if ob.type == "LIGHT" and ob.name.startswith(("light_", "partlight_")):
            if "_pr_b0" not in ob:
                ob["_pr_b0"] = [v for row in ob.matrix_basis for v in row]
            b0 = ob["_pr_b0"]
            ob.matrix_basis = comp @ Matrix([b0[i * 4:i * 4 + 4] for i in range(4)])


# --------------------------------------------------------------------------- Kamera

def _corners(lo: Vector, hi: Vector):
    return [Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]


def fit_camera(name: str, lo: Vector, hi: Vector, direction: Vector, lens_mm: float,
               aspect: float, margin: float = 1.2, shift: float = 0.0, sensor: float = 36.0) -> bpy.types.Object:
    """Kamera aus `direction` so weit weg, dass alle 8 Box-Ecken mit Rand ins Bild passen.
    shift: spätere Objektivverschiebung nach oben (Anteil der Bildhöhe, frame_shift) – das Bildfenster
    liegt dann höher, unten ist weniger Platz; das wird hier eingerechnet (sonst wird das Teil bei
    tiefer Kamera unten abgeschnitten)."""
    target = (lo + hi) / 2
    fwd = -direction.normalized()                         # Blickrichtung
    up_ref = Vector((0, 0, 1)) if abs(fwd.z) < 0.99 else Vector((0, 1, 0))
    right = fwd.cross(up_ref).normalized()
    up = right.cross(fwd).normalized()
    tan_w = sensor / 2 / lens_mm if aspect >= 1 else sensor / 2 / lens_mm * aspect
    tan_h = tan_w / aspect
    dist = 0.0
    for c in _corners(lo, hi):
        rel = c - target
        x, y, z = rel.dot(right), rel.dot(up), rel.dot(-fwd)   # z: Richtung Kamera
        th = tan_h * max(0.2, 1 + 2 * shift if y > 0 else 1 - 2 * shift)
        dist = max(dist, z + abs(x) * margin / tan_w, z + abs(y) * margin / th)
    cam = bb.add_camera(name, target - fwd * dist, target, lens_mm)
    cam.data.sensor_fit = "HORIZONTAL" if aspect >= 1 else "VERTICAL"
    cam.data.sensor_width = sensor
    if aspect < 1:
        cam.data.sensor_height = sensor
    return cam


MIN_FOCUS_M = 0.35       # Naheinstellgrenze eines 28–75-mm-Zooms: kleinere Teile werden aus dem Bild ausgeschnitten


SHARP_BLUR = 1 / 1500       # geschlossene Blende: erlaubte Unschärfe am Teilrand (rund 2,5 Pixel bei 4K)
SHARP_MAX_FSTOP = 22.0      # kleinste Blende des Zooms; noch weiter zu wirkte der Hintergrund hart und unecht


def mesh_points(objs, limit: int = 20000) -> np.ndarray:
    """Weltkoordinaten der Teile (ausgedünnt), n x 3."""
    out = []
    for o in objs:
        n = len(o.data.vertices)
        co = np.empty(n * 3, np.float32)
        o.data.vertices.foreach_get("co", co)
        m = np.array(o.matrix_world)
        out.append(co.reshape(-1, 3)[:: max(1, n // limit)] @ m[:3, :3].T + m[:3, 3])
    return np.concatenate(out)


def frame_real(cam, objs, target: Vector, aspect: float, margin: float) -> None:
    """Bildausschnitt am echten Umriss des Teils statt am Hüllquader (sonst wirken schräg gesehene Teile zu
    klein). Näher als die Naheinstellgrenze geht nicht: dann bleibt der Abstand und das Bild wird beschnitten."""
    back = (cam.location - target).normalized()
    up_ref = Vector((0, 0, 1)) if abs(back.z) < 0.99 else Vector((0, 1, 0))
    right = (-back).cross(up_ref).normalized()
    up = right.cross(-back).normalized()
    p = mesh_points(objs) - np.array(target)
    x, y, z = np.abs(p @ np.array(right)), np.abs(p @ np.array(up)), p @ np.array(back)
    tan_w = cam.data.sensor_width / 2 / cam.data.lens * min(1.0, aspect)
    tan_h = tan_w / aspect
    dist = float(max((z + x * margin / tan_w).max(), (z + y * margin / tan_h).max()))
    if dist < MIN_FOCUS_M:
        crop = float(max((x * margin / (MIN_FOCUS_M - z)).max() / tan_w, (y * margin / (MIN_FOCUS_M - z)).max() / tan_h))
        dist = MIN_FOCUS_M
        cam.data.sensor_width *= crop
        cam.data.sensor_height = cam.data.sensor_width
    cam.location = target + back * dist


def film_mm(mood: dict, aspect: float) -> float:
    """Lange Bildkante auf dem Sensor (mm). Echte Kamera (dof.real): Vollformat 36 x 24 mm, quadratische und
    4:5-Bilder sind ein Zuschnitt daraus (24 bzw. 30 mm) – sonst wäre es ein 36 x 36-mm-Mittelformat."""
    if not (mood.get("dof") or {}).get("real"):
        return 36.0
    return min(36.0, 24.0 * max(aspect, 1.0 / aspect))


def handheld(cam, target: Vector, mood: dict, aspect: float) -> None:
    """Bildaufbau aus der Hand: Teil nicht exakt mittig, Horizont minimal schief. mood["framing"]:
    {"offset": [x, y] in Bildbreiten/-höhen, "roll": Grad}"""
    fr = mood.get("framing") or {}
    x, y = fr.get("offset", (0.0, 0.0))
    pan_camera(cam, target, -x, -y, aspect, sensor=cam.data.sensor_width)
    if fr.get("roll"):
        cam.rotation_euler = (cam.rotation_euler.to_matrix() @ Matrix.Rotation(math.radians(fr["roll"]), 3, "Z")).to_euler()


def pan_camera(cam, target: Vector, pan_x: float, pan_y: float, aspect: float, lens_mm: float | None = None,
               sensor: float = 36.0):
    """Kamera in der Bildebene verschieben: pan_x/pan_y in Bildbreiten/-höhen auf Höhe von `target`."""
    if not (pan_x or pan_y):
        return
    lens = lens_mm or cam.data.lens
    tan_w = sensor / 2 / lens if aspect >= 1 else sensor / 2 / lens * aspect
    tan_h = tan_w / aspect
    # Achsen wie fit_camera aus der Blickrichtung (matrix_world ist direkt nach dem Anlegen noch nicht aktuell)
    fwd = (target - cam.location).normalized()
    up_ref = Vector((0, 0, 1)) if abs(fwd.z) < 0.99 else Vector((0, 1, 0))
    right = fwd.cross(up_ref).normalized()
    up = right.cross(fwd).normalized()
    dist = (cam.location - target).length
    cam.location = cam.location + right * (pan_x * 2 * dist * tan_w) + up * (pan_y * 2 * dist * tan_h)


def view_camera(view: View, objs, lo, hi, lens_mm, aspect, seam_target=None, margin=1.2, shift=0.0,
                sensor: float = 36.0):
    if view.kind == "detail":
        return bb.closeup_camera(objs, lo, hi, field_mm=14.0)
    if view.kind == "seam":
        return seam_target() if seam_target else None
    d = Vector(view_direction(view.azimuth, view.elevation))
    return fit_camera(f"cam_{view.key}", lo, hi, d, lens_mm, aspect, margin, shift, sensor)


def _real_dof(cam, objs, dof: dict) -> None:
    """Echte Kamera: feste Blende, Fokus auf der vorderen Kante des Teils (dort setzt der Autofokus an) –
    was dahinter liegt, wird unscharf, so wie es die Optik vorgibt."""
    axis = np.array(cam.rotation_euler.to_matrix() @ Vector((0, 0, -1)))
    z = (mesh_points(objs) - np.array(cam.location)) @ axis
    near, far = np.percentile(z, 0.5), z.max()
    d = cam.data.dof
    if dof.get("sharp"):
        # Blende geschlossen: Fokus so, dass Vorder- und Hinterkante gleich scharf sind, und nur so weit
        # abblenden wie nötig (Unschärfe höchstens SHARP_BLUR der Bildbreite) – der Hintergrund bleibt weich.
        s = 2 * near * far / (near + far)
        lens = cam.data.lens / 1000.0
        need = lens * lens * (far - s) / (SHARP_BLUR * cam.data.sensor_width / 1000.0 * far * (s - lens))
        d.focus_distance = float(s)
        d.aperture_fstop = float(min(max(dof["fstop"], need), SHARP_MAX_FSTOP))
    else:
        d.focus_distance = float(near + dof.get("focus", 0.12) * (far - near))
        d.aperture_fstop = float(dof["fstop"])
    d.aperture_blades = 9
    print(f"Kamera Vollformat {cam.data.lens:.0f} mm, f/{d.aperture_fstop:.1f}, Fokus {d.focus_distance * 100:.1f} cm")


def set_dof(cam, lo: Vector, hi: Vector, mood: dict, res_x: int, enabled=True, extra_stops: float = 0.0, objs=None):
    """Schärfentiefe wie beim Produktfotografen: Fokus knapp vor der Teilmitte, Blende so weit
    geschlossen, dass das ganze Teil scharf ist (Unschärfekreis <= max_blur_px an Vorder- und
    Hinterkante, Standard 1 px: das Teil ist knackscharf), aber nicht weiter als nötig – der Hintergrund bleibt weich.
    Die Mood-Blende ist die offenste erlaubte Blende."""
    dof = mood.get("dof")
    cam.data.dof.use_dof = bool(dof) and enabled
    if not cam.data.dof.use_dof:
        return
    if dof.get("real") and objs:
        _real_dof(cam, objs, dof)
        return
    target = (lo + hi) / 2
    view = (target - cam.location).normalized()
    depths = [(c - cam.location).dot(view) for c in _corners(lo, hi)]
    near, far = min(depths), max(depths)
    s = (near + far) / 2 - (far - near) * 0.1          # etwas nach vorne: vorne fällt mehr auf
    f = cam.data.lens / 1000.0
    coc = cam.data.sensor_width / 1000.0 / res_x * dof.get("max_blur_px", 1.0)  # zul. Unschärfe am Teilrand
    need = 0.0
    for d in (near, far):
        need = max(need, f * f * abs(d - s) / (coc * d * max(s - f, 1e-6)))
    cam.data.dof.focus_distance = s
    base = dof.get("fstop", 5.6) * (2.0 ** (extra_stops / 2.0))      # Blendenstufen -> f-Zahl
    # max_fstop > 32 = Focus-Stacking wie in der Produktfotografie: bei Makro-Abständen (Teil wenige
    # cm gross) reicht keine echte Blende, damit Tisch und Teil gleich scharf sind
    cam.data.dof.aperture_fstop = float(min(dof.get("max_fstop", 32.0), max(base, need)))
    print(f"Kamera {cam.data.lens:.0f} mm, f/{cam.data.dof.aperture_fstop:.1f}, Fokus {s * 100:.1f} cm")


# --------------------------------------------------------------------------- Variation

VARIATION = {           # Standard; im Mood unter "variation" änderbar, {"enabled": false} schaltet ab
    "azimuth_deg": 7.0,     # ± Drehung um das Teil
    "elevation_deg": 3.5,   # ± Kamerahöhe
    "lens": 0.08,           # ± relative Brennweite (Bildausschnitt bleibt passend)
    "margin": 0.06,         # ± relativer Rand
    "exposure_ev": 0.15,    # ± Belichtung
    "light_deg": 12.0,      # ± Drehung des Lichtaufbaus
    "room_deg": 30.0,       # ± Standort am Tisch: Raum dreht, Kamera steht mal links, mal rechts
    "light_gain": 0.18,     # ± relative Lichtstärke (alle Lichter)
    "hue_deg": 14.0,        # ± Farbtonverschiebung der farbigen Lichter (RGB-Akzente)
    "warmth": 0.10,         # ± Weissabgleich der weissen Lichter (warm/kalt)
    "fstop": 0.9,           # + zusätzliche Blendenstufen (nur weiter schliessen, nie offener als f/2.8)
}


# Abstandsstufen: Faktor auf den Bildrand (kleiner = Kamera näher am Teil)
DISTANCES = {"nah": 0.72, "normal": 1.0, "weit": 1.6}


def variation(mood: dict, key: str) -> dict:
    """Kleine, natürliche Abweichung je Bild, wie beim Fotografen von Hand: nie exakt gleich, aber
    reproduzierbar (gleiche Datei + Ansicht -> gleiche Abweichung)."""
    cfg = {**VARIATION, **(mood.get("variation") or {})}
    if cfg.get("enabled", True) is False:
        return {k: 0.0 for k in VARIATION}
    rng = np.random.default_rng(zlib.crc32(key.encode("utf-8")))
    # Dreiecksverteilung: meist kleine, selten die volle Abweichung
    out = {k: float(cfg[k] * rng.triangular(-1, 0, 1)) for k in VARIATION if k != "room_deg"}
    out["fstop"] = abs(out["fstop"])
    # Standort am Tisch: deutlich sichtbar verschieden (gleichverteilt, eigener Zufall -> andere Werte
    # bleiben wie bisher)
    rr = np.random.default_rng(zlib.crc32(("room|" + key).encode("utf-8")))
    out["room_deg"] = float(cfg["room_deg"] * rr.uniform(-1, 1))
    return out


def vary_lights(rig, var: dict) -> list:
    """Lichtstärke, Farbton und Weissabgleich je Bild leicht abwandeln (wie anderes Licht am Set).
    Rückgabe: Liste zum Wiederherstellen mit restore_lights()."""
    import colorsys
    saved = []
    for ob in rig.children_recursive:
        if ob.type != "LIGHT":
            continue
        saved.append((ob, ob.data.energy, tuple(ob.data.color)))
        ob.data.energy *= 1.0 + var.get("light_gain", 0.0)
        r, g, b = ob.data.color
        h, sat, v = colorsys.rgb_to_hsv(r, g, b)
        if sat > 0.3:
            h = (h + var.get("hue_deg", 0.0) / 360.0) % 1.0
            r, g, b = colorsys.hsv_to_rgb(h, sat, v)
        else:
            w = var.get("warmth", 0.0)
            r, b = r * (1 + w), b * (1 - w)
        ob.data.color = (min(r, 1.0), min(g, 1.0), min(b, 1.0))
    return saved


def restore_lights(saved: list):
    for ob, energy, color in saved:
        ob.data.energy = energy
        ob.data.color = color


def _varied_view(view: View, v: dict) -> View:
    elev = view.elevation + v["elevation_deg"]
    elev = min(elev, 89.0) if view.elevation < 89 else 90.0 - abs(v["elevation_deg"])
    return _replace(view, azimuth=view.azimuth + v["azimuth_deg"], elevation=max(2.0, elev))


# --------------------------------------------------------------------------- Ablauf

def render_views(objs, mood: dict, layouts: list[str], views: list[View], formats: list[str],
                 quality: str, out_dir: Path, seam_mm=None, offset_mm=None,
                 samples: int | None = None, log=print, skip_existing: bool = False,
                 custom: list[dict] | None = None, distances: list[str] | None = None,
                 distance_var: float = 0.15) -> list[Path]:
    """Anordnungen × Ansichten × Formate rendern. Rückgabe: geschriebene Dateien.
    skip_existing: vorhandene Bilder nicht neu rechnen (Fortsetzen nach Abbruch).

    Dateien: <anordnung>_<ansicht>[_9x16].png; Detail/Naht nur in der Druck-Lage (upright).
    """
    from .moods import QUALITY
    out_dir.mkdir(parents=True, exist_ok=True)
    spp = samples or QUALITY[quality]["samples"]
    parts = arr.prepare(objs)
    written = []
    distances = [d for d in (distances or ["normal"]) if d in DISTANCES] or ["normal"]
    levels = lambda view: distances if view.kind == "full" else ["normal"]  # noqa: E731
    if ("stable" in layouts and "upright" in layouts and not any(p.asm is not None for p in parts)
            and arr.print_pose_stable(parts)):
        log("Anordnung 'sicher hingelegt' = wie gedruckt (Drucklage ist schon stabil) – entfällt")
        layouts = [L for L in layouts if L != "stable"]
    n_plan = sum(len(formats) * len(levels(view)) for layout in layouts for view in views
                 if not (view.kind in ("detail", "seam") and layout != "upright")
                 and not (view.kind == "seam" and seam_mm is None))
    custom = custom or []
    n_plan += len(custom) * len(formats)
    log(f"Geplant: {n_plan} Bilder")
    from .progress import step
    n_done = 0
    all_layouts = list(layouts) + [c["layout"] for c in custom if c["layout"] not in layouts]
    all_layouts = list(dict.fromkeys(all_layouts))
    std_layouts = set(layouts)
    for layout in all_layouts:
        t0 = time.perf_counter()
        step(f"Teil anordnen: {LAYOUT_LABELS.get(layout, layout)} (Physik)")
        if not arr.apply(layout, parts, log=log):
            log(f"Anordnung '{layout}' passt nicht zu diesem Teil – übersprungen")
            continue
        log(f"Anordnung {LAYOUT_LABELS.get(layout, layout)} ({time.perf_counter() - t0:.1f} s Physik)")
        visible = [o for o in objs if not o.hide_render]
        lo, hi = bb.world_bbox(visible)
        target = (lo + hi) / 2
        rig = build_mood(mood, lo, hi, visible)
        for view in (views if layout in std_layouts else []):
            if view.kind in ("detail", "seam") and layout != "upright":
                continue
            for level, fmt in [(lv, fm) for lv in levels(view) for fm in formats]:
                res = resolution(fmt, quality)
                aspect = res[0] / res[1]
                seam_fn = None
                if view.kind == "seam":
                    if seam_mm is None:
                        continue
                    seam_fn = lambda: bb.seam_camera(seam_mm, offset_mm, lo, hi)  # noqa: E731
                vkey = f"{out_dir.parent.name}|{layout}|{view.key}|{fmt}" + ("" if level == "normal" else "|" + level)
                var = variation(mood, vkey)
                full = view.kind == "full"
                v_view = _varied_view(view, var) if full else view
                lens = mood["lens_mm"] * (1 + var["lens"]) if full else mood["lens_mm"]
                if full and mood.get("zoom_mm"):            # echtes Zoomobjektiv, z. B. 28–75 mm
                    lens = min(max(lens, mood["zoom_mm"][0]), mood["zoom_mm"][1])
                margin = mood.get("frame_margin", 1.2) * (1 + var["margin"]) if full else mood.get("frame_margin", 1.2)
                if full:
                    # wie beim Fotografen: kleine Teile eng, grosse mit mehr Raum (Kamera weiter hinten,
                    # mehr vom Zimmer sichtbar). Bezug: 100 mm grosses Teil.
                    size_m = max((hi - lo).length, 1e-3)
                    margin *= min(1.4, max(0.85, (size_m / 0.1) ** 0.18))
                    # Abstand: Stufe (nah/normal/weit) und zufällig je Bild, wie ein Fotograf, der mal
                    # einen Schritt näher rangeht. Das Teil bleibt immer ganz im Bild.
                    rd = np.random.default_rng(zlib.crc32(("dist|" + vkey).encode("utf-8")))
                    margin *= DISTANCES[level] * (1 + distance_var * rd.uniform(-1, 1))
                    margin = max(margin, 1.06)
                cam = view_camera(v_view, visible, lo, hi, lens, aspect, seam_fn, margin,
                                  mood.get("frame_shift", 0.0) if view.kind == "full" else 0.0, film_mm(mood, aspect))
                if cam is None:
                    continue
                if full and (mood.get("dof") or {}).get("real"):
                    frame_real(cam, visible, target, aspect, mood.get("frame_margin", 1.2) * DISTANCES[level])
                aim_rig(rig, Matrix.Rotation(math.radians(var["light_deg"]), 3, "Z") @ (cam.location - target),
                        var["room_deg"] if full else 0.0)
                if full:
                    handheld(cam, target, mood, aspect)
                vs = bpy.context.scene.view_settings
                base_ev = vs.exposure
                vs.exposure = base_ev + var["exposure_ev"]
                set_dof(cam, lo, hi, mood, res[0], enabled=view.kind == "full", extra_stops=var["fstop"], objs=visible)
                lights_saved = vary_lights(rig, var)
                if view.kind == "full":
                    # Objektivverschiebung: Teil tiefer im Bild, mehr Hintergrund/Deko sichtbar
                    # (Blender misst die Verschiebung an der längeren Bildkante; hier: Anteil der Bildhöhe)
                    cam.data.shift_y = mood.get("frame_shift", 0.0) * res[1] / max(res)
                suffix = ("" if level == "normal" else "_" + level) + ("" if fmt == "16:9" else "_" + fmt.replace(":", "x"))
                f = out_dir / f"{layout}_{view.key}{suffix}.png"
                if skip_existing and f.is_file() and f.stat().st_size > 0:
                    log(f"Bild {f.name:<34} vorhanden, übersprungen")
                    n_done += 1
                    written.append(f)
                    restore_lights(lights_saved)
                    vs.exposure = base_ev
                    bpy.data.objects.remove(cam, do_unlink=True)
                    continue
                t = time.perf_counter()
                n_done += 1
                step(f"Bild {n_done} von {n_plan} rendern: {f.name}", 100 * (n_done - 1) / max(n_plan, 1))
                bb.render_still(cam, f, res=res, samples=spp, view_transform=None,
                                noise_threshold=QUALITY[quality]["noise"])
                vs.exposure = base_ev
                restore_lights(lights_saved)
                log(f"Bild {f.name:<34} {res[0]}x{res[1]}  {time.perf_counter() - t:.1f} s")
                written.append(f)
                bpy.data.objects.remove(cam, do_unlink=True)
        # eigene Ansichten aus dem Studio: genau wie gewählt, ohne Zufallsvariation
        from .custom import Yaw
        for cv in [c for c in custom if c["layout"] == layout]:
            with Yaw(objs, cv["yaw"]):
                vis2 = [o for o in objs if not o.hide_render]
                lo2, hi2 = bb.world_bbox(vis2)
                target2 = (lo2 + hi2) / 2
                for fmt in formats:
                    res = resolution(fmt, quality)
                    suffix = "" if fmt == "16:9" else "_" + fmt.replace(":", "x")
                    f = out_dir / f"{layout}_{cv['name']}{suffix}.png"
                    n_done += 1
                    if skip_existing and f.is_file() and f.stat().st_size > 0:
                        log(f"Bild {f.name:<34} vorhanden, übersprungen")
                        written.append(f)
                        continue
                    v = View(cv["name"], cv["name"], cv["azimuth"], cv["elevation"])
                    cam = view_camera(v, vis2, lo2, hi2, mood["lens_mm"], res[0] / res[1], None,
                                      mood.get("frame_margin", 1.2) * cv["zoom"], mood.get("frame_shift", 0.0),
                                      film_mm(mood, res[0] / res[1]))
                    aim_rig(rig, cam.location - target2)
                    # Ausschnitt wie in der Studio-Vorschau: Kamera parallel zur Bildebene verschieben
                    # (pan in Bildbreiten/-höhen, gemessen in der Ebene der Teilmitte)
                    pan_camera(cam, target2, cv.get("pan_x", 0.0), cv.get("pan_y", 0.0), res[0] / res[1],
                               sensor=film_mm(mood, res[0] / res[1]))
                    set_dof(cam, lo2, hi2, mood, res[0], objs=vis2)
                    cam.data.shift_y = mood.get("frame_shift", 0.0) * res[1] / max(res)
                    t = time.perf_counter()
                    step(f"Bild {n_done} von {n_plan} rendern: {f.name} (eigene Ansicht)",
                         100 * (n_done - 1) / max(n_plan, 1))
                    bb.render_still(cam, f, res=res, samples=spp, view_transform=None,
                                    noise_threshold=QUALITY[quality]["noise"])
                    log(f"Bild {f.name:<34} {res[0]}x{res[1]}  {time.perf_counter() - t:.1f} s")
                    written.append(f)
                    bpy.data.objects.remove(cam, do_unlink=True)
        clear_rig(rig)
    arr.reset(parts)
    return written
