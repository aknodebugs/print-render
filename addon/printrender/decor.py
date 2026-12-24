"""Schreibtisch-Umgebung mit Deko, prozedural und offline (bpy).

Alles in echten Massen (Meter). Koordinaten im "Rig"-System: Teil-Mitte im Ursprung,
Kamera bei -Y. Deko steht hinter bzw. seitlich vom Teil und wird um die Teilgrösse nach
aussen geschoben, damit nichts ins Teil ragt; mit Schärfentiefe bleibt sie weich im Hintergrund.
"""
from __future__ import annotations

import math

import bmesh
import bpy
import numpy as np

# ------------------------------------------------------------------ Materialien


def _mat(name, colour, rough=0.5, **kw):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    b = m.node_tree.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (*colour, 1)
    b.inputs["Roughness"].default_value = rough
    for k, v in kw.items():
        b.inputs[k].default_value = v
    return m


def _emit(name, colour, strength):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*colour, 1)
    em.inputs["Strength"].default_value = strength
    nt.links.new(em.outputs[0], out.inputs[0])
    return m


def _gradient_emit(name, c1, c2, strength):
    """Bildschirm: Verlauf zwischen zwei Farben über die Breite (lokale X-Koordinate)."""
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        nt.nodes.remove(n)
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (*c1, 1)
    ramp.color_ramp.elements[1].color = (*c2, 1)
    nt.links.new(tc.outputs["Generated"], sep.inputs[0])
    nt.links.new(sep.outputs["X"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], em.inputs["Color"])
    em.inputs["Strength"].default_value = strength
    nt.links.new(em.outputs[0], out.inputs[0])
    return m


WOODS = {   # (helle Maserung, dunkle Maserung) sRGB
    "oak": ((0.72, 0.54, 0.35), (0.52, 0.35, 0.20)),
    "walnut": ((0.42, 0.27, 0.18), (0.22, 0.13, 0.08)),
    "white": ((0.90, 0.89, 0.87), (0.86, 0.85, 0.83)),
    "black": ((0.075, 0.075, 0.08), (0.05, 0.05, 0.055)),
}


def _lin3(c):
    return tuple(x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


LAMINATES = {   # beschichtete Spanplatte (Melamin), sRGB – wie die weissen IKEA-Tischplatten
    "ikea_white": (0.86, 0.86, 0.845),
    "ikea_black": (0.06, 0.06, 0.065),
}


def laminate_material(kind: str, fade=None):
    """Melamin-beschichtete Platte: gleichmässige Farbe, feine Orangenhaut-Prägung (~0,15 mm),
    seidenmatter Glanz mit leichten Wischspuren und ein paar Staubkörnern. Alles prozedural und
    in echter Grösse – bleibt auch bei Nahaufnahmen scharf."""
    base = _lin3(LAMINATES.get(kind, LAMINATES["ikea_white"]))
    m = bpy.data.materials.new(f"desk_{kind}")
    m.use_nodes = True
    nt = m.node_tree
    N, L = nt.nodes, nt.links.new
    b = N["Principled BSDF"]
    tc = N.new("ShaderNodeTexCoord")
    # Orangenhaut: feines Korn als Relief
    peel = N.new("ShaderNodeTexNoise")
    peel.inputs["Scale"].default_value = 6500.0          # ~0,15 mm
    peel.inputs["Detail"].default_value = 3.0
    peel.inputs["Roughness"].default_value = 0.5
    L(tc.outputs["Object"], peel.inputs["Vector"])
    bump = N.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 1.0
    bump.inputs["Distance"].default_value = 0.00012
    L(peel.outputs["Fac"], bump.inputs["Height"])
    L(bump.outputs["Normal"], b.inputs["Normal"])
    from .assets import _displace
    _displace(m, peel.outputs["Fac"], 0.00004, fade=fade)       # Orangenhaut als echte Prägung (~0,04 mm)
    # Wischspuren / Fingerfett: grossflächig leicht glänzender oder matter
    smear = N.new("ShaderNodeTexNoise")
    smear.inputs["Scale"].default_value = 18.0
    smear.inputs["Detail"].default_value = 6.0
    smear.inputs["Roughness"].default_value = 0.7
    L(tc.outputs["Object"], smear.inputs["Vector"])
    rr = N.new("ShaderNodeMapRange")
    rr.inputs["From Min"].default_value = 0.35
    rr.inputs["From Max"].default_value = 0.65
    rr.inputs["To Min"].default_value = 0.24
    rr.inputs["To Max"].default_value = 0.40
    L(smear.outputs["Fac"], rr.inputs["Value"])
    # Staub: wenige winzige graue Körnchen, matt
    dv = N.new("ShaderNodeTexVoronoi")
    dv.inputs["Scale"].default_value = 260.0
    L(tc.outputs["Object"], dv.inputs["Vector"])
    dd = N.new("ShaderNodeMapRange")
    dd.inputs["From Min"].default_value = 0.03
    dd.inputs["From Max"].default_value = 0.0
    L(dv.outputs["Distance"], dd.inputs["Value"])
    dg = N.new("ShaderNodeMapRange")
    dg.inputs["From Min"].default_value = 0.55
    dg.inputs["From Max"].default_value = 0.6
    L(dv.outputs["Color"], dg.inputs["Value"])
    df = N.new("ShaderNodeMath")
    df.operation = "MULTIPLY"
    L(dd.outputs["Result"], df.inputs[0])
    L(dg.outputs["Result"], df.inputs[1])
    dust_col = (0.45, 0.44, 0.42, 1) if sum(base) > 1.0 else (0.35, 0.34, 0.33, 1)
    cm = N.new("ShaderNodeMix")
    cm.data_type = "RGBA"
    cm.inputs[6].default_value = (*base, 1)
    cm.inputs[7].default_value = dust_col
    L(df.outputs[0], cm.inputs[0])
    L(cm.outputs[2], b.inputs["Base Color"])
    rd = N.new("ShaderNodeMix")
    rd.data_type = "FLOAT"
    rd.inputs[3].default_value = 0.9
    L(df.outputs[0], rd.inputs[0])
    L(rr.outputs["Result"], rd.inputs[2])
    L(rd.outputs[0], b.inputs["Roughness"])
    if "Coat Weight" in b.inputs:                      # Melaminharz: dünne, leicht glänzende Deckschicht
        b.inputs["Coat Weight"].default_value = 0.3
        b.inputs["Coat Roughness"].default_value = 0.14
    return m


def wood_material(kind: str):
    """Holzplatte mit Maserung (Wellentextur + Rauschen), leicht lackiert."""
    light, dark = (_lin3(c) for c in WOODS.get(kind, WOODS["oak"]))
    m = bpy.data.materials.new(f"desk_{kind}")
    m.use_nodes = True
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (1.0, 9.0, 1.0)      # Maserung längs X, fein in Y
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.wave_type = "BANDS"
    wave.bands_direction = "Y"
    wave.inputs["Scale"].default_value = 3.0
    wave.inputs["Distortion"].default_value = 6.0
    wave.inputs["Detail"].default_value = 4.0
    wave.inputs["Detail Roughness"].default_value = 0.6
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 6.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (*dark, 1)
    ramp.color_ramp.elements[1].color = (*light, 1)
    ramp.color_ramp.elements[0].position = 0.2
    ramp.color_ramp.elements[1].position = 0.85
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "FLOAT"
    mix.inputs[0].default_value = 0.25
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], wave.inputs["Vector"])
    nt.links.new(tc.outputs["Object"], noise.inputs["Vector"])
    nt.links.new(wave.outputs["Fac"], mix.inputs[2])
    nt.links.new(noise.outputs["Fac"], mix.inputs[3])
    nt.links.new(mix.outputs[0], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], b.inputs["Base Color"])
    rr = nt.nodes.new("ShaderNodeMapRange")
    rr.inputs["To Min"].default_value = 0.28
    rr.inputs["To Max"].default_value = 0.45
    nt.links.new(wave.outputs["Fac"], rr.inputs["Value"])
    nt.links.new(rr.outputs["Result"], b.inputs["Roughness"])
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.08
    bump.inputs["Distance"].default_value = 0.0005
    nt.links.new(wave.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return m


def _textured(name, colour, rough, bump_scale, bump_strength):
    """Matte Fläche mit feinem Rauschrelief (Wandputz, Filz)."""
    m = _mat(name, colour, rough)
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    noise = nt.nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = bump_scale
    noise.inputs["Detail"].default_value = 8.0
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = bump_strength
    bump.inputs["Distance"].default_value = 0.0005
    nt.links.new(noise.outputs["Fac"], bump.inputs["Height"])
    nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return m


def _cloth(name, colour):
    """Schreibtischunterlage aus Stoff (Mauspad): feine Köperbindung (~0,5 mm Fadenabstand),
    einzelne Fasern und Fusseln. Die Struktur steckt in Helligkeit, Rauheit und Bump, damit der
    Stoff in der Schärfeebene genauso scharf wirkt wie das Teil (eine glatte Fläche sieht unscharf aus)."""
    m = _mat(name, colour, 0.9, **{"Sheen Weight": 0.35, "Sheen Roughness": 0.45, "Specular IOR Level": 0.25})
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    L = nt.links.new
    tc = nt.nodes.new("ShaderNodeTexCoord")
    # Köper: diagonal versetzte Fäden. Koordinaten um 45° drehen, zwei Wellenscharen.
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Rotation"].default_value = (0, 0, 0.7854)
    L(tc.outputs["Object"], mp.inputs["Vector"])
    w1 = nt.nodes.new("ShaderNodeTexWave")
    w2 = nt.nodes.new("ShaderNodeTexWave")
    for w, d, sc in ((w1, "X", 1250.0), (w2, "Y", 1250.0)):
        w.bands_direction = d
        w.wave_profile = "SIN"
        w.inputs["Scale"].default_value = sc          # Periode 2*pi/(10*Scale) m = 0,5 mm Fadenabstand
        w.inputs["Distortion"].default_value = 0.25   # Fäden leicht unregelmässig, aber als Gewebe erkennbar
        w.inputs["Detail"].default_value = 1.0
        w.inputs["Detail Scale"].default_value = 1.0
        L(mp.outputs["Vector"], w.inputs["Vector"])
    weave = nt.nodes.new("ShaderNodeMath")
    weave.operation = "MULTIPLY"
    L(w1.outputs["Fac"], weave.inputs[0])
    L(w2.outputs["Fac"], weave.inputs[1])
    # einzelne Fasern: langgezogenes Rauschen (~0,1 mm)
    fmap = nt.nodes.new("ShaderNodeMapping")
    fmap.inputs["Scale"].default_value = (1.0, 6.0, 1.0)
    L(mp.outputs["Vector"], fmap.inputs["Vector"])
    fib = nt.nodes.new("ShaderNodeTexNoise")
    fib.inputs["Scale"].default_value = 1500.0
    fib.inputs["Detail"].default_value = 4.0
    L(fmap.outputs["Vector"], fib.inputs["Vector"])
    # grobe Fusseln / Abnutzung (~3 mm)
    blot = nt.nodes.new("ShaderNodeTexNoise")
    blot.inputs["Scale"].default_value = 300.0
    blot.inputs["Detail"].default_value = 6.0
    L(tc.outputs["Object"], blot.inputs["Vector"])
    h = nt.nodes.new("ShaderNodeMath")
    h.operation = "MULTIPLY_ADD"                      # weave + 0.25 * fibre
    L(fib.outputs["Fac"], h.inputs[0])
    h.inputs[1].default_value = 0.25
    L(weave.outputs[0], h.inputs[2])
    bump = nt.nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 1.0
    bump.inputs["Distance"].default_value = 0.0004
    L(h.outputs[0], bump.inputs["Height"])
    L(bump.outputs["Normal"], b.inputs["Normal"])
    # Helligkeit: Fadenkuppen heller, Täler dunkler; dazu grobe Fusseln
    r1 = nt.nodes.new("ShaderNodeMapRange")
    r1.inputs["From Min"].default_value = 0.0
    r1.inputs["From Max"].default_value = 1.2
    r1.inputs["To Min"].default_value = 0.45
    r1.inputs["To Max"].default_value = 1.7
    L(h.outputs[0], r1.inputs["Value"])
    r2 = nt.nodes.new("ShaderNodeMapRange")
    r2.inputs["To Min"].default_value = 0.85
    r2.inputs["To Max"].default_value = 1.12
    L(blot.outputs["Fac"], r2.inputs["Value"])
    f = nt.nodes.new("ShaderNodeMath")
    f.operation = "MULTIPLY"
    L(r1.outputs["Result"], f.inputs[0])
    L(r2.outputs["Result"], f.inputs[1])
    mul = nt.nodes.new("ShaderNodeMix")
    mul.data_type = "RGBA"
    mul.blend_type = "MULTIPLY"
    mul.inputs[0].default_value = 1.0
    mul.inputs[6].default_value = (*colour, 1)
    L(f.outputs[0], mul.inputs[7])
    L(mul.outputs[2], b.inputs["Base Color"])
    # Fadenkuppen etwas glatter (Glanzpunkte im Streiflicht), Täler stumpf
    rr = nt.nodes.new("ShaderNodeMapRange")
    rr.inputs["From Max"].default_value = 1.2
    rr.inputs["To Min"].default_value = 0.97
    rr.inputs["To Max"].default_value = 0.72
    L(h.outputs[0], rr.inputs["Value"])
    L(rr.outputs["Result"], b.inputs["Roughness"])
    return m


# Scan-Hölzer: Holz-Art -> (Poly-Haven-Textur, lineare Einfärbung oder None, Rauheitsfaktor,
# Drehung der Maserung in Grad, damit sie quer zur Kamera läuft wie bei einer echten Tischplatte)
SCAN_DESKS = {
    "oak": ("wood_table_001", (0.88, 0.8, 0.74), 1.6, 0),     # entsättigt, seidenmatt geölt
    "walnut": ("dark_wood", (0.72, 0.66, 0.64), 1.5, 90),
    "light": ("kitchen_wood", None, 1.3, 0),
    "black": ("dark_wood", (0.13, 0.12, 0.12), 1.2, 90),   # schwarz gebeizt, Maserung bleibt sichtbar
    "black_fine": ("kitchen_wood", (0.05, 0.045, 0.048), 1.2, 0),   # schwarz gebeizt, feiner Scan (0,6 m)
    # schwarz gebeizte Massivholz-Tischplatte: Bretter, Bogenmaserung, Poren (1,5 m, 8K = 0,18 mm/px)
    "black_table": ("wood_table_001", (0.3, 0.3, 0.32), 1.2, 0),
    "workbench": ("plywood", (0.7, 0.66, 0.62), 1.1, 0),   # Multiplex-Werkbankplatte, benutzt
    # rohe, benutzte Bretter mit Fugen, Ästen, Nagellöchern und Farbspritzern (echte Werkbank)
    "planks": ("raw_wooden_floor_01", None, 1.0, 90),
    # gebrauchte Stahlplatte: Kratzer, Scheuerstellen und Glanzwechsel kommen aus dem Betonboden-Scan
    "steel": ("concrete_floor_worn_001", (2.6, 2.55, 2.5), 0.62, 20),
}


# ------------------------------------------------------------------ Bausteine


def _obj(name, me, parent, mat=None, smooth=False):
    ob = bpy.data.objects.new(name, me)
    bpy.context.scene.collection.objects.link(ob)
    ob.parent = parent
    if mat:
        me.materials.append(mat)
    if smooth:
        me.shade_smooth()
    return ob


def displaced_plane(name, half: float, parent, mat, pixel: float = 1.0, cells: int = 96,
                    back: float | None = None):
    """Tischplatte als echtes Modell: Raster + adaptive Unterteilung (Cycles zerlegt die Fläche aus
    Kamerasicht bis auf ~1 Pixel). Das Material-Relief (Poren, Fasern, Prägung) wird dadurch
    Geometrie – wie die Druckrillen am Teil – statt nur Schattierung auf einer flachen Fläche."""
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=cells, y_segments=cells, size=half)
    if back is not None:                     # Hinterkante (Werkbank): alles dahinter weg, letzte Reihe auf Mass
        bmesh.ops.delete(bm, geom=[v for v in bm.verts if v.co.y > back + 2 * half / cells], context="VERTS")
        for v in bm.verts:
            v.co.y = min(v.co.y, back)
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = _obj(name, me, parent, mat)
    md = ob.modifiers.new("relief", "SUBSURF")
    md.subdivision_type = "SIMPLE"           # bleibt eben, nur das Material verschiebt
    md.levels = 0
    if hasattr(md, "use_adaptive_subdivision"):
        md.use_adaptive_subdivision = True
        md.adaptive_space = "PIXEL"
        md.adaptive_pixel_size = pixel
    sc = bpy.context.scene
    sc.cycles.max_subdivisions = 10          # 6 cm Raster / 1024 = 0,06 mm – feiner als ein Pixel im Bild
    sc.cycles.offscreen_dicing_scale = 32.0  # ausserhalb des Bildes fast nicht unterteilen (Speicher/Zeit)
    return ob


def _box(name, size, loc, parent, mat, rot_z=0.0, bevel=0.0):
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=size, verts=bm.verts)
    if bevel > 0:
        bmesh.ops.bevel(bm, geom=bm.edges[:], offset=bevel, segments=2, affect="EDGES")
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = _obj(name, me, parent, mat)
    ob.location = loc
    ob.rotation_euler = (0, 0, rot_z)
    return ob


def _cylinder(name, r_bottom, r_top, h, loc, parent, mat, segs=48, cap_top=True, cap_bottom=True):
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=segs, radius1=r_bottom, radius2=r_top, depth=h)
    if not cap_top:
        top = [f for f in bm.faces if f.normal.z > 0.9]
        bmesh.ops.delete(bm, geom=top, context="FACES_ONLY")
    if not cap_bottom:
        bot = [f for f in bm.faces if f.normal.z < -0.9]
        bmesh.ops.delete(bm, geom=bot, context="FACES_ONLY")
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    ob = _obj(name, me, parent, mat, smooth=True)
    ob.location = (loc[0], loc[1], loc[2] + h / 2)
    # nur die Mantelfläche weich, Deckel bleiben scharf (Auto Smooth gibt es nicht mehr)
    for p in me.polygons:
        p.use_smooth = abs(p.normal.z) < 0.9
    return ob


# ------------------------------------------------------------------ Deko-Objekte


def plant(parent, x, y, rot=0.0, pot="#ECE8E1", leaf="#3F6B3A", height=0.32, seed=5):
    """Bogenhanf im Keramiktopf: schlanke, leicht gekielte Blätter."""
    from .scene import _lin
    pot_m = _mat("plant_pot", _lin(pot), 0.32, **{"Specular IOR Level": 0.6})
    _cylinder("plant_pot", 0.052, 0.064, 0.12, (x, y, 0), parent, pot_m)
    soil = _mat("plant_soil", (0.03, 0.022, 0.015), 0.95)
    _cylinder("plant_soil", 0.06, 0.06, 0.004, (x, y, 0.108), parent, soil)
    leaf_m = _mat("plant_leaf", _lin(leaf), 0.45, **{"Subsurface Weight": 0.15})
    rng = np.random.default_rng(seed)
    n_rows = 10
    for i in range(9):
        ang = i * 2.39996 + rot
        h = height * rng.uniform(0.6, 1.0)
        w = 0.016 * rng.uniform(0.8, 1.2)
        lean = rng.uniform(0.05, 0.25)
        verts, faces = [], []
        for j in range(n_rows + 1):
            t = j / n_rows
            hw = w * math.sin(math.pi * (0.12 + 0.88 * t)) ** 0.7 if t < 1 else 0.0
            off = lean * h * t * t
            verts += [(off - 0.002, -hw, t * h), (off + 0.004 * (1 - t), 0.0, t * h), (off - 0.002, hw, t * h)]
            if j:
                a = 3 * (j - 1)
                faces += [(a, a + 1, a + 4, a + 3), (a + 1, a + 2, a + 5, a + 4)]
        me = bpy.data.meshes.new("plant_leaf")
        me.from_pydata(verts, [], faces)
        ob = _obj("plant_leaf", me, parent, leaf_m, smooth=True)
        r0 = rng.uniform(0.005, 0.03)
        ob.location = (x + r0 * math.cos(ang), y + r0 * math.sin(ang), 0.105)
        ob.rotation_euler = (0, 0, ang)


def books(parent, x, y, rot=0.0, colours=("#2F4A6B", "#B8863B", "#7A2E2E")):
    """Bücherstapel: Deckel + Rücken farbig, Seitenblock cremefarben."""
    from .scene import _lin
    pages = _mat("book_pages", (0.78, 0.74, 0.64), 0.85)
    sizes = [(0.24, 0.17, 0.032), (0.22, 0.155, 0.026), (0.205, 0.145, 0.036)]
    z = 0.0
    rng = np.random.default_rng(11)
    for i, ((lx, ly, lz), col) in enumerate(zip(sizes, colours)):
        cover = _mat(f"book_cover{i}", _lin(col), 0.55)
        rz = rot + rng.uniform(-0.12, 0.12)
        holder = bpy.data.objects.new("book", None)
        bpy.context.scene.collection.objects.link(holder)
        holder.parent = parent
        holder.location = (x + rng.uniform(-0.01, 0.01), y + rng.uniform(-0.01, 0.01), z)
        holder.rotation_euler = (0, 0, rz)
        t = 0.0025
        _box("book_bottom", (lx, ly, t), (0, 0, t / 2), holder, cover, bevel=0.0008)
        _box("book_top", (lx, ly, t), (0, 0, lz - t / 2), holder, cover, bevel=0.0008)
        _box("book_spine", (lx, t, lz), (0, -ly / 2 + t / 2, lz / 2), holder, cover, bevel=0.0008)
        _box("book_block", (lx - 0.008, ly - 0.006, lz - 2 * t), (0, 0.0, lz / 2), holder, pages)
        z += lz


def mug(parent, x, y, rot=0.0, colour="#E9E4DA", coffee=True):
    from .scene import _lin
    cer = _mat("mug", _lin(colour), 0.2, **{"Specular IOR Level": 0.7})
    ob = _cylinder("mug", 0.041, 0.042, 0.095, (x, y, 0), parent, cer, cap_top=False)
    sol = ob.modifiers.new("wall", "SOLIDIFY")
    sol.thickness = 0.004
    sol.offset = -1
    if coffee:
        cm = _mat("coffee", (0.02, 0.008, 0.003), 0.08)
        _cylinder("coffee", 0.037, 0.037, 0.002, (x, y, 0.075), parent, cm)
    # Henkel: C-förmiger Bogen in der senkrechten Ebene durch die Tassenachse,
    # beide Enden stecken in der Tassenwand
    r_h, c = 0.024, 0.041 + 0.002
    angs = np.radians(np.linspace(-118, 118, 25))
    verts = [(c + r_h * math.cos(a) * 0.8, 0.0, r_h * math.sin(a)) for a in angs]
    me = bpy.data.meshes.new("mug_handle")
    me.from_pydata(verts, [(i, i + 1) for i in range(len(verts) - 1)], [])
    h = _obj("mug_handle", me, parent, cer)
    h.location = (x, y, 0.052)
    h.rotation_euler = (0, 0, rot)
    h.modifiers.new("skin", "SKIN")
    for v in h.data.skin_vertices[0].data:
        v.radius = (0.0045, 0.0065)
    h.modifiers.new("sub", "SUBSURF").levels = 2
    return ob


def monitor(parent, x, y, rot=0.0, width=0.62, screen=None, strength=2.0):
    """Monitor mit Fuss; screen = None (aus, dunkles Glas) oder (Farbe1, Farbe2) linear."""
    bezel = _mat("monitor_body", (0.02, 0.02, 0.022), 0.35)
    holder = bpy.data.objects.new("monitor", None)
    bpy.context.scene.collection.objects.link(holder)
    holder.parent = parent
    holder.location = (x, y, 0)
    holder.rotation_euler = (0, 0, rot)
    h = width * 0.58
    _box("monitor_base", (0.24, 0.17, 0.012), (0, 0.02, 0.006), holder, bezel, bevel=0.003)
    _box("monitor_neck", (0.05, 0.025, 0.16), (0, 0.045, 0.09), holder, bezel, bevel=0.004)
    _box("monitor_panel", (width, 0.022, h), (0, 0.03, 0.14 + h / 2), holder, bezel, bevel=0.004)
    if screen:
        sm = _gradient_emit("monitor_screen", screen[0], screen[1], strength)
    else:
        sm = _mat("monitor_screen", (0.004, 0.004, 0.005), 0.05, **{"Specular IOR Level": 1.0})
    me = bpy.data.meshes.new("monitor_screen")
    w2, h2 = width / 2 - 0.008, h / 2 - 0.008
    me.from_pydata([(-w2, 0, -h2), (w2, 0, -h2), (w2, 0, h2), (-w2, 0, h2)], [], [(0, 1, 2, 3)])
    ob = _obj("monitor_screen", me, holder, sm)
    ob.location = (0, 0.0185, 0.14 + h / 2)


def led_strip(parent, x, y, z, length, colour, strength=40.0, vertical=False, rot=0.0):
    """LED-Streifen wie verbaut: in einem schwarz eloxierten Alu-Profil mit Opal-Abdeckung.

    Die eigentliche Lichtquelle liegt verdeckt im Profil und ist für Kamera und Spiegelungen
    unsichtbar – sie beleuchtet nur Wand und Tisch. Sichtbar ist die milchige Abdeckung mit
    weichem, nicht ausgebranntem Leuchten und ein Profil mit geschlossenen Endkappen; so gibt es
    keine harte weisse Lichtkante und kein frei auf dem Tisch liegendes Lichtende."""
    holder = bpy.data.objects.new("led", None)
    bpy.context.scene.collection.objects.link(holder)
    holder.parent = parent
    # liegend: wie üblich montiert, Öffnung schräg zur Wand (indirektes Licht, Leuchtfläche
    # von vorn kaum zu sehen); senkrecht: Profil-Längsachse (lokal X) nach oben
    holder.location = (x, y - 0.004, z + 0.0075) if not vertical else (x, y, z + length / 2)
    holder.rotation_euler = (0, -math.pi / 2, rot) if vertical else (-math.radians(55), 0, rot)
    W, H, wall = 0.016, 0.009, 0.0012
    alu = _mat("led_profile", (0.012, 0.012, 0.014), 0.38, Metallic=1.0)
    # U-Profil: Boden, Rückwand, Vorderwand, Endkappen
    _box("led_profile_floor", (length, W, wall), (0, 0, wall / 2), holder, alu)
    for sy in (-1, 1):
        _box("led_profile_side", (length, wall, H), (0, sy * (W - wall) / 2, H / 2), holder, alu)
    for sx in (-1, 1):
        _box("led_profile_cap", (0.003, W + 0.0006, H + 0.0004), (sx * (length / 2 + 0.0015), 0, H / 2),
             holder, alu, bevel=0.0004)
    # verdeckte Lichtquelle: volle Stärke, aber nicht direkt sichtbar
    src = _box("led_strip", (length - 0.002, W - 2 * wall - 0.001, 0.0015), (0, 0, wall + 0.001), holder,
               _emit("led", colour, strength))
    src.visible_camera = False
    src.visible_glossy = False
    src.visible_shadow = False
    # Opal-Abdeckung: leuchtet gestreut und gedämpft, lässt das Licht durch (wirft keinen Schatten)
    dm = bpy.data.materials.new("led_diffuser")
    dm.use_nodes = True
    nt = dm.node_tree
    b = nt.nodes["Principled BSDF"]
    b.inputs["Base Color"].default_value = (0.9, 0.9, 0.9, 1)
    b.inputs["Roughness"].default_value = 0.35
    b.inputs["Emission Color"].default_value = (*colour, 1)
    b.inputs["Emission Strength"].default_value = strength * 0.07
    dif = _box("led_diffuser", (length - 0.001, W - 2 * wall, 0.0012), (0, 0, H - 0.0012), holder, dm)
    dif.visible_shadow = False
    return src


# ------------------------------------------------------------------ Gesamtszene


def _scan_size(tex_id: str, cfg: dict, radius: float):
    """Kantenlänge (m), die ein Scan auf der Platte abdeckt. Bei kleinen Teilen rückt die Kamera so nah,
    dass ein 8K-Scan der vollen Grösse (0,18 mm/px) 5-10fach vergrössert und verwaschen wirkt: dann
    den Scan kleiner legen (feinere Maserung), höchstens bis desk_min_size_m."""
    from . import assets
    full = cfg.get("desk_size_m") or assets.TEXTURE_SIZE_M.get(tex_id, 1.0)
    ref = cfg.get("desk_ref_radius_m", 0.05)          # ab diesem Teilradius volle Grösse
    lo = cfg.get("desk_min_size_m", full * 0.35)
    return max(lo, min(full, full * radius / ref))


def build_desk(rig, cfg: dict, radius: float, resolve_colour):
    """Tischplatte (+ optional Schreibtischunterlage), Wand und Deko an `rig` hängen.

    radius: halbe Teilgrösse (m) – Deko rückt um diesen Betrag nach aussen.
    resolve_colour: '#hex' oder 'accent1' -> lineare RGB
    """
    from . import assets
    mat_cfg = cfg.get("mat")
    mat_t = 0.003 if mat_cfg else 0.0
    # Tischplatte: Scan-Holz (Poly Haven), sonst prozedural
    kind = cfg.get("desk", "oak")
    scan = SCAN_DESKS.get(kind)
    desk = None
    if scan:
        desk = assets.scan_material(scan[0], f"desk_{kind}", tint=tuple(cfg["tint"]) if cfg.get("tint") else scan[1], roughness_scale=cfg.get("roughness_scale", scan[2]),
                                    rotate_deg=scan[3] + cfg.get("rotate_deg", 0.0),
                                    offset=tuple(cfg.get("desk_offset", (0.0, 0.0))),
                                    saturation=cfg.get("saturation", 1.0),
                                    relief=cfg.get("relief_m", 0.0), relief_top=cfg.get("relief_top", 0.85),
                                    relief_flat=cfg.get("relief_flat", False),
                                    antitile=cfg.get("antitile", True),
                                    grime=cfg.get("grime", 0.0), dust=cfg.get("dust", 1.0),
                                    micro=cfg.get("micro", 1.0), coat=cfg.get("coat", 0.0),
                                    coat_roughness=cfg.get("coat_roughness", 0.18),
                                    coat_detail=cfg.get("coat_detail", 1.0),
                                    size_m=_scan_size(scan[0], cfg, radius),
                                    metallic=0.9 if kind == "steel" else 0.0,
                                    bump=cfg.get("bump", 1.0),
                                    rough_range=tuple(cfg.get("rough_range", (0.22, 0.62))),
                                    displace=cfg.get("displace_m", 0.0),
                                    displace_fade=(radius * 2.5 + 0.03, radius * 6.0 + 0.12),
                                    detail_fade=(radius * 8.0 + 0.25, radius * 20.0 + 0.8))
    if desk is None and kind in LAMINATES:
        desk = laminate_material(kind, fade=(radius * 2.5 + 0.03, radius * 6.0 + 0.12))
    desk = desk or wood_material(kind)
    s = 3.0                                          # halbe Plattengrösse (m), auch für die Wand
    depth = cfg.get("desk_depth")                    # Tiefe hinter dem Teil (m): Werkbank mit Hinterkante
    back = None if depth is None else depth + radius
    ob = displaced_plane("desk", s, rig, desk, pixel=cfg.get("dice_px", 2.0), back=back)
    if back is not None:
        _box("desk_edge", (2 * s, 0.02, 0.045), (0, back - 0.0101, -mat_t - 0.0235), rig, desk, bevel=0.002)
    ob.location = (0, 0, -mat_t)
    ob["pr_desk"] = True
    # Schreibtischunterlage (Filz/Leder) unter dem Teil
    if mat_cfg:
        mw = max(0.8, radius * 5.0)
        md = max(0.35, radius * 3.2)
        if mat_cfg == "leather":
            felt = assets.scan_material("brown_leather", "desk_mat", roughness_scale=1.1)
        else:
            felt = None
        felt = felt or _cloth("desk_mat", resolve_colour(mat_cfg if mat_cfg != "leather" else "#5E4433"))
        _box("desk_mat", (mw, md, mat_t), (0, md * 0.12, -mat_t / 2), rig, felt, bevel=0.0012)
    # Wand (null = offener Raum, die HDRI-Umgebung ist der Hintergrund)
    wall_y = cfg.get("wall_distance", 0.55) + radius
    if cfg.get("wall", "") is None:
        _decor(rig, cfg, radius, resolve_colour, wall_y)
        return wall_y
    wall_lin = resolve_colour(cfg.get("wall", "#D9D4CC"))
    # glatt gestrichene Wand (Scan), mit der Wandfarbe eingefärbt (Albedo des Scans ~0,75);
    # wall_tint: direkter Farbfaktor für dunkle Scans (z. B. Beton), darf über 1 liegen
    wm = assets.scan_material(cfg.get("wall_texture", "beige_wall_001"), "wall",
                              tint=tuple(cfg.get("wall_tint") or (min(1.0, c / 0.75) for c in wall_lin)),
                              saturation=cfg.get("wall_saturation", 1.0), bump=cfg.get("wall_bump", 0.6),
                              micro=cfg.get("wall_micro", 1.0))
    wm = wm or _textured("wall", wall_lin, 0.9, 60.0, 0.05)
    me = bpy.data.meshes.new("wall")
    me.from_pydata([(-s, 0, -mat_t), (s, 0, -mat_t), (s, 0, 2.0), (-s, 0, 2.0)], [], [(0, 1, 2, 3)])
    w = _obj("wall", me, rig, wm)
    w.location = (0, wall_y, 0)
    _decor(rig, cfg, radius, resolve_colour, wall_y)
    return wall_y


def build_ground(rig, cfg: dict, radius: float, resolve_colour):
    """Boden im Freien oder in der Halle: Scan mit echtem Relief rund ums Teil, flach bis zum Horizont;
    dahinter die HDRI-Umgebung. Das Teil liegt auf den höchsten Steinen auf (relief_top)."""
    from . import assets
    tex = cfg.get("ground", "concrete_floor_worn_001")
    fade = (max(0.5, radius * 5.0), max(1.1, radius * 10.0))
    m = assets.scan_material(tex, f"ground_{tex}", tint=tuple(cfg["tint"]) if cfg.get("tint") else None,
                             roughness_scale=cfg.get("roughness_scale", 1.0), bump=cfg.get("bump", 1.0),
                             rotate_deg=cfg.get("rotate_deg", 0.0), antitile=cfg.get("antitile", True),
                             grime=cfg.get("grime", 0.0), dust=cfg.get("dust", 0.0), micro=cfg.get("micro", 0.6),
                             size_m=cfg.get("size_m"), saturation=cfg.get("saturation", 1.0),
                             relief=cfg.get("relief_m", 0.004),
                             relief_top=cfg.get("relief_top", 0.85), displace_fade=fade)
    m = m or _textured(f"ground_{tex}", resolve_colour(cfg.get("colour", "#3A3A3C")), 0.9, 900.0, 0.6)
    if cfg.get("horizon", True):
        _fade_to_environment(m, *(cfg["horizon"] if isinstance(cfg.get("horizon"), list) else (4.0, 9.0)))
    inner, outer = max(1.4, radius * 12.0), 80.0
    ob = displaced_plane("ground", inner, rig, m, pixel=cfg.get("dice_px", 1.5), cells=64)
    ob["pr_desk"] = True
    a, b = inner, outer
    v = [(-b, -b, 0), (b, -b, 0), (b, b, 0), (-b, b, 0), (-a, -a, 0), (a, -a, 0), (a, a, 0), (-a, a, 0)]
    me = bpy.data.meshes.new("ground_far")
    me.from_pydata(v, [], [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)])
    _obj("ground_far", me, rig, m)
    _decor(rig, cfg, radius, resolve_colour, outer)


def _fade_to_environment(m, low: float, high: float) -> None:
    """Boden flach zum Horizont hin weich in den fotografierten Boden der HDRI-Umgebung überblenden.
    Sonst endet er als harte Kante vor Bäumen und Häusern, deren Fuss er verdeckt. low/high: Blickwinkel
    unter dem Horizont (Grad), unter low nur Umgebung, über high nur Scan. Nur für Kamerastrahlen –
    Licht und Schatten sehen weiter einen geschlossenen Boden."""
    nt = m.node_tree
    out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    surf = out.inputs["Surface"].links[0].from_socket
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(geo.outputs["Incoming"], sep.inputs[0])
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.interpolation_type = "SMOOTHSTEP"
    mr.inputs["From Min"].default_value = math.sin(math.radians(low))
    mr.inputs["From Max"].default_value = math.sin(math.radians(high))
    nt.links.new(sep.outputs["Z"], mr.inputs["Value"])
    lp = nt.nodes.new("ShaderNodeLightPath")
    inv = nt.nodes.new("ShaderNodeMath")                 # kein Kamerastrahl -> immer deckend
    inv.operation = "SUBTRACT"
    inv.inputs[0].default_value = 1.0
    nt.links.new(lp.outputs["Is Camera Ray"], inv.inputs[1])
    mx = nt.nodes.new("ShaderNodeMath")
    mx.operation = "MAXIMUM"
    nt.links.new(mr.outputs["Result"], mx.inputs[0])
    nt.links.new(inv.outputs[0], mx.inputs[1])
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    mix = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(mx.outputs[0], mix.inputs[0])
    nt.links.new(tr.outputs[0], mix.inputs[1])
    nt.links.new(surf, mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])


def build_white(rig, radius: float):
    """Freisteller: unsichtbarer Boden, der nur den Schatten des Teils aufnimmt. Der Hintergrund bleibt
    transparent und wird beim Speichern reines Weiss (post.white) – wie auf einem Leuchttisch."""
    s = max(3.0, radius * 40.0)
    me = bpy.data.meshes.new("white_floor")
    me.from_pydata([(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [], [(0, 1, 2, 3)])
    ob = _obj("white_floor", me, rig, _mat("white_floor", (0.85, 0.85, 0.85), 0.6))
    ob.is_shadow_catcher = True
    ob["pr_desk"] = True
    bpy.context.scene.render.film_transparent = True
    return ob


def _decor(rig, cfg: dict, radius: float, resolve_colour, wall_y: float):
    from . import assets
    builders = {"plant": plant, "books": books, "mug": mug, "monitor": monitor}
    for item in cfg.get("decor", []):
        kind = item["type"]
        x, y = item.get("pos", (0.3, 0.3))
        if kind == "model":
            x = x + math.copysign(radius, x) if abs(x) > 1e-6 else x
            y = y + radius if y >= 0 else y - radius
            assets.model(item["id"], rig, (x, y, 0.0), item.get("rot", 0.0), item.get("height"),
                         item.get("only"))
            continue
        x = x + math.copysign(radius, x) if abs(x) > 1e-6 else x
        y = y + radius if y >= 0 else y - radius
        rot = math.radians(item.get("rot", 0.0))
        if kind == "led":
            led_strip(rig, x, min(y, wall_y - 0.01), item.get("z", 0.004), item.get("length", 1.2),
                      resolve_colour(item.get("colour", "accent1")), item.get("strength", 40.0),
                      item.get("vertical", False), rot)
            continue
        if kind == "monitor":
            scr = item.get("screen")
            screen = None if not scr else (resolve_colour(scr[0]), resolve_colour(scr[1]))
            monitor(rig, x, y, rot, item.get("width", 0.62), screen, item.get("strength", 2.0))
            continue
        kw = {k: v for k, v in item.items() if k not in ("type", "pos", "rot")}
        if kind == "books" and "colours" in kw:
            kw["colours"] = tuple(kw["colours"])
        builders[kind](rig, x, y, rot, **kw)
