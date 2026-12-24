"""Poly-Haven-Assets (CC0, offline in assets/polyhaven/): Scan-Texturen, HDRIs, Modelle (bpy).

Laden mit ``python tools/fetch_assets.py``. Fehlt ein Asset, liefern die Funktionen None und die
Szene fällt auf die prozeduralen Varianten zurück.
"""
from __future__ import annotations

import math
import os
from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(os.environ.get("PRINTRENDER_ASSETS") or (Path(__file__).resolve().parents[2] / "assets" / "polyhaven"))

# echte Kachelgrösse der Scan-Texturen in Metern (Poly-Haven-Angabe)
TEXTURE_SIZE_M = {
    "wood_table_001": 1.5, "dark_wood": 2.0, "kitchen_wood": 0.6, "brown_leather": 0.4,
    "beige_wall_001": 3.0, "white_rough_plaster": 1.0, "painted_concrete": 2.0,
    "plywood": 0.5, "concrete_wall_006": 2.0,      # echte Scan-Grösse laut Poly Haven
    "worn_asphalt": 2.0, "brown_mud_dry": 1.3, "concrete_floor_worn_001": 3.0,
    "raw_wooden_floor_01": 2.0,
}

# Faserrichtung der Holz-Scans im Mapping-Raum (x/y der Box-Projektion von oben; im Bild gedreht)
GRAIN_AXIS = {"wood_table_001": "u", "dark_wood": "v", "kitchen_wood": "u", "plywood": "v",
              "raw_wooden_floor_01": "v"}


def available() -> bool:
    return ROOT.is_dir()


def _img(path: Path, colour: bool):
    img = bpy.data.images.load(str(path), check_existing=True)
    if not colour:
        img.colorspace_settings.name = "Non-Color"
    return img


def _displace(m, height_socket, scale: float, midlevel: float = 0.5, fade=None):
    """Höhe -> echte Verschiebung (Material-Ausgang „Displacement“), Rest als Bump (Methode BOTH).
    fade=(r0, r1): Relief nur rund ums Teil (Abstand zur Objektmitte in m), nach aussen weich auf 0 –
    in der Ferne ist die Fläche grob unterteilt, feines Relief flimmert dort als fleckiges Muster."""
    nt = m.node_tree
    out = next(n for n in nt.nodes if n.type == "OUTPUT_MATERIAL")
    dn = nt.nodes.new("ShaderNodeDisplacement")
    dn.inputs["Midlevel"].default_value = midlevel
    dn.inputs["Scale"].default_value = scale
    if fade:
        tc = nt.nodes.new("ShaderNodeTexCoord")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(tc.outputs["Object"], sep.inputs[0])
        cxy = nt.nodes.new("ShaderNodeCombineXYZ")
        nt.links.new(sep.outputs["X"], cxy.inputs["X"])
        nt.links.new(sep.outputs["Y"], cxy.inputs["Y"])
        ln = nt.nodes.new("ShaderNodeVectorMath")
        ln.operation = "LENGTH"
        nt.links.new(cxy.outputs[0], ln.inputs[0])
        fr = nt.nodes.new("ShaderNodeMapRange")
        fr.interpolation_type = "SMOOTHSTEP"
        fr.inputs["From Min"].default_value = fade[0]
        fr.inputs["From Max"].default_value = fade[1]
        fr.inputs["To Min"].default_value = scale
        fr.inputs["To Max"].default_value = 0.0
        nt.links.new(ln.outputs["Value"], fr.inputs["Value"])
        nt.links.new(fr.outputs["Result"], dn.inputs["Scale"])
    nt.links.new(height_socket, dn.inputs["Height"])
    nt.links.new(dn.outputs["Displacement"], out.inputs["Displacement"])
    m.displacement_method = "BOTH"


def scan_material(tex_id: str, name: str | None = None, tint=None, roughness_scale=1.0,
                  bump=1.0, rotate_deg=0.0, size_m: float | None = None, antitile: bool = False,
                  grime: float = 0.0, micro: float = 1.0, dust: float = 0.0,
                  coat: float = 0.0, coat_roughness: float = 0.18, rough_range=(0.22, 0.62),
                  displace: float = 0.0, displace_fade=None, detail_fade=None,
                  coat_detail: float = 0.0, relief: float = 0.0, relief_top: float = 0.85,
                  metallic: float = 0.0, saturation: float = 1.0, offset=(0.0, 0.0),
                  relief_flat: bool = False):
    """Material aus Scan-Texturen (Farbe, Rauheit, Normal), Projektion über Objektkoordinaten
    in echter Grösse. tint: lineare RGB-Multiplikation (z. B. Wand umfärben).
    offset: Verschiebung des Scans in Kachelbreiten (welche Stelle der Platte unter dem Teil liegt).
    saturation: 0 = Scan ohne Farbe (Farbkleckse und Flecken werden grau, für einfarbige Hintergründe).
    antitile: zweite, gedrehte und verschobene Abtastung, per Rauschen eingeblendet -> keine sichtbare
    Kachelwiederholung bei kleinen Scans (Spiel-Look). grime: 0..1 Gebrauchsspuren (dunkle Flecken,
    angegriffene Stellen matter/glänzender, feine Kratzer) wie auf einer echten Werkbank.
    micro: prozedurale Mikrostruktur unter der Scan-Auflösung (Holzfasern/Poren, sonst feines Korn).
    relief: Höhe des gescannten Reliefs (Displacement-Karte) in m als echte Geometrie; relief_top: Höhenwert
    der Karte, der auf der Auflageebene liegt – das Teil liegt auf den höchsten Steinen auf, dazwischen ist Luft.
    relief_flat: alles über relief_top ist eben (gehobelte Bretter), nur Fugen, Löcher und Risse sind vertieft –
    sonst wird das Rauschen der 8-Bit-Höhenkarte (1 Stufe = 0,03 mm) zu einer sandigen Oberfläche.
    Ein 4K-Scan hat 0,15-0,5 mm pro Pixel; bei Nahaufnahmen wird er sonst mehrfach vergrössert und
    wirkt neben dem scharfen Teil matschig, wie unscharf hineinkopiert."""
    d = ROOT / "textures" / tex_id
    diff = next(iter(d.glob("diff.*")), None)
    if diff is None:
        return None
    m = bpy.data.materials.new(name or tex_id)
    m.use_nodes = True
    nt = m.node_tree
    b = nt.nodes["Principled BSDF"]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    s = 1.0 / (size_m or TEXTURE_SIZE_M.get(tex_id, 1.0))
    mp.inputs["Scale"].default_value = (s, s, s)
    mp.inputs["Rotation"].default_value = (0, 0, math.radians(rotate_deg))
    mp.inputs["Location"].default_value = (offset[0], offset[1], 0)
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])

    mask = None
    mp2 = None
    if antitile:
        mp2 = nt.nodes.new("ShaderNodeMapping")
        mp2.inputs["Scale"].default_value = (s * 0.93, s * 0.93, s)
        mp2.inputs["Rotation"].default_value = (0, 0, math.radians(rotate_deg + 3.0))
        mp2.inputs["Location"].default_value = (0.37, 0.61, 0)
        nt.links.new(tc.outputs["Object"], mp2.inputs["Vector"])
        nz = nt.nodes.new("ShaderNodeTexNoise")
        nz.inputs["Scale"].default_value = 1.3 * s
        nz.inputs["Detail"].default_value = 3.0
        nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
        mr = nt.nodes.new("ShaderNodeMapRange")
        mr.inputs["From Min"].default_value = 0.44
        mr.inputs["From Max"].default_value = 0.56
        nt.links.new(nz.outputs["Fac"], mr.inputs["Value"])
        mask = mr.outputs["Result"]

    def _one(path, colour, mapping):
        n = nt.nodes.new("ShaderNodeTexImage")
        n.image = _img(path, colour)
        n.projection = "BOX"
        n.projection_blend = 0.2
        n.interpolation = "Linear"        # Cubic (B-Spline) zeichnet den Scan sichtbar weich
        if relief_flat:
            # nur von oben projizieren (gleiche Lage wie die Box-Projektion: u = -y, v = x): an den steilen
            # Fugenwänden wechselt die Box-Projektion sonst auf die Seitenbilder -> helle Zacken in der Fuge
            n.projection = "FLAT"
            sp_ = nt.nodes.new("ShaderNodeSeparateXYZ")
            nt.links.new(mapping.outputs["Vector"], sp_.inputs[0])
            ng = nt.nodes.new("ShaderNodeMath")
            ng.operation = "MULTIPLY"
            ng.inputs[1].default_value = -1.0
            nt.links.new(sp_.outputs["Y"], ng.inputs[0])
            cb = nt.nodes.new("ShaderNodeCombineXYZ")
            nt.links.new(ng.outputs[0], cb.inputs["X"])
            nt.links.new(sp_.outputs["X"], cb.inputs["Y"])
            nt.links.new(cb.outputs[0], n.inputs["Vector"])
            return n
        nt.links.new(mapping.outputs["Vector"], n.inputs["Vector"])
        return n

    class _Out:            # gleiche Schnittstelle wie ein Bildknoten: .outputs["Color"]
        def __init__(self, sock):
            self.outputs = {"Color": sock}

    def tex(path, colour):
        a = _one(path, colour, mp)
        if mask is None:
            return a
        b2 = _one(path, colour, mp2)
        mx = nt.nodes.new("ShaderNodeMix")
        mx.data_type = "RGBA"
        nt.links.new(mask, mx.inputs[0])
        nt.links.new(a.outputs["Color"], mx.inputs[6])
        nt.links.new(b2.outputs["Color"], mx.inputs[7])
        return _Out(mx.outputs[2])

    cd = tex(diff, True)
    col = cd.outputs["Color"]
    if saturation != 1.0:
        hs = nt.nodes.new("ShaderNodeHueSaturation")
        hs.inputs["Saturation"].default_value = saturation
        nt.links.new(col, hs.inputs["Color"])
        col = hs.outputs["Color"]
    if tint is not None:
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"
        mix.inputs[0].default_value = 1.0
        nt.links.new(col, mix.inputs[6])
        mix.inputs[7].default_value = (*tint, 1)
        col = mix.outputs[2]
    grime_fac = None
    if grime > 0:
        # grossflächige Verschmutzung + Flecken (Öl, Kaffee) + Abrieb, alles in Metern
        g1 = nt.nodes.new("ShaderNodeTexNoise")
        g1.inputs["Scale"].default_value = 4.0
        g1.inputs["Detail"].default_value = 8.0
        g1.inputs["Roughness"].default_value = 0.65
        nt.links.new(tc.outputs["Object"], g1.inputs["Vector"])
        g2 = nt.nodes.new("ShaderNodeTexVoronoi")
        g2.inputs["Scale"].default_value = 9.0
        nt.links.new(tc.outputs["Object"], g2.inputs["Vector"])
        gr = nt.nodes.new("ShaderNodeMapRange")
        gr.inputs["From Min"].default_value = 0.45
        gr.inputs["From Max"].default_value = 0.75
        nt.links.new(g1.outputs["Fac"], gr.inputs["Value"])
        sp = nt.nodes.new("ShaderNodeMapRange")          # einzelne runde Flecken
        sp.inputs["From Min"].default_value = 0.06
        sp.inputs["From Max"].default_value = 0.02
        nt.links.new(g2.outputs["Distance"], sp.inputs["Value"])
        mx = nt.nodes.new("ShaderNodeMath")
        mx.operation = "MAXIMUM"
        nt.links.new(gr.outputs["Result"], mx.inputs[0])
        sps = nt.nodes.new("ShaderNodeMath")
        sps.operation = "MULTIPLY"
        sps.inputs[1].default_value = 0.6
        nt.links.new(sp.outputs["Result"], sps.inputs[0])
        nt.links.new(sps.outputs[0], mx.inputs[1])
        amt = nt.nodes.new("ShaderNodeMath")
        amt.operation = "MULTIPLY"
        amt.use_clamp = True
        amt.inputs[1].default_value = grime
        nt.links.new(mx.outputs[0], amt.inputs[0])
        grime_fac = amt.outputs[0]
        dk = nt.nodes.new("ShaderNodeMix")
        dk.data_type = "RGBA"
        dk.blend_type = "MULTIPLY"
        dk.inputs[7].default_value = (0.42, 0.38, 0.34, 1)
        nt.links.new(grime_fac, dk.inputs[0])
        nt.links.new(col, dk.inputs[6])
        col = dk.outputs[2]
    micro_h = None
    pore = None
    near = None
    nfade = detail_fade or displace_fade          # Nahdetail (Albedo/Glanz) – weit draussen, im Unscharfen
    if nfade:
        # 1 rund ums Teil, nach aussen weich 0: Nahdetail (Poren, Maserung, Staub, Relief) nur dort,
        # in der Ferne bleibt der ruhige Scan – sonst wirkt die glänzende Fläche fleckig
        ntc = nt.nodes.new("ShaderNodeTexCoord")
        nsp = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(ntc.outputs["Object"], nsp.inputs[0])
        ncx = nt.nodes.new("ShaderNodeCombineXYZ")
        nt.links.new(nsp.outputs["X"], ncx.inputs["X"])
        nt.links.new(nsp.outputs["Y"], ncx.inputs["Y"])
        nln = nt.nodes.new("ShaderNodeVectorMath")
        nln.operation = "LENGTH"
        nt.links.new(ncx.outputs[0], nln.inputs[0])
        nfr = nt.nodes.new("ShaderNodeMapRange")
        nfr.interpolation_type = "SMOOTHSTEP"
        nfr.inputs["From Min"].default_value = nfade[0]
        nfr.inputs["From Max"].default_value = nfade[1]
        nfr.inputs["To Min"].default_value = 1.0
        nfr.inputs["To Max"].default_value = 0.0
        nt.links.new(nln.outputs["Value"], nfr.inputs["Value"])
        near = nfr.outputs["Result"]

    def _scaled(value: float):
        """Konstante value, mit `near` ausgeblendet (ohne fade: Konstante)."""
        if near is None:
            return None
        mm = nt.nodes.new("ShaderNodeMath")
        mm.operation = "MULTIPLY"
        mm.inputs[1].default_value = value
        nt.links.new(near, mm.inputs[0])
        return mm.outputs[0]
    if micro > 0:
        size = size_m or TEXTURE_SIZE_M.get(tex_id, 1.0)
        axis = GRAIN_AXIS.get(tex_id)
        if axis:                         # Holz: Poren als kurze, feine Rillen (~2 mm x 0,15 mm), dicht
            along, across = size / 0.0025, size / 0.00015
            sc = (along, across, across) if axis == "u" else (across, along, across)
        else:                            # Wand, Leder, Beton: feines, gleichmässiges Korn
            sc = (size / 0.0004,) * 3
        ms = nt.nodes.new("ShaderNodeMapping")
        ms.vector_type = "POINT"
        ms.inputs["Scale"].default_value = sc
        nt.links.new(mp.outputs["Vector"], ms.inputs["Vector"])
        fn = nt.nodes.new("ShaderNodeTexNoise")
        fn.inputs["Scale"].default_value = 1.0
        fn.inputs["Detail"].default_value = 6.0
        fn.inputs["Roughness"].default_value = 0.6
        if axis:
            # Holz: Grundrauschen ungerichtet und schwach – gerichtetes Feinrauschen überall
            # ergibt Haarlinien wie gebürstetes Aluminium
            fs = nt.nodes.new("ShaderNodeMapping")
            fs.vector_type = "POINT"
            fs.inputs["Scale"].default_value = (size / 0.0012,) * 3
            nt.links.new(mp.outputs["Vector"], fs.inputs["Vector"])
            nt.links.new(fs.outputs["Vector"], fn.inputs["Vector"])
        else:
            nt.links.new(ms.outputs["Vector"], fn.inputs["Vector"])
        pv = nt.nodes.new("ShaderNodeTexVoronoi")        # Poren / Vertiefungen
        pv.inputs["Scale"].default_value = 0.9 if axis else 0.35
        nt.links.new(ms.outputs["Vector"], pv.inputs["Vector"])
        pr = nt.nodes.new("ShaderNodeMapRange")
        pr.inputs["From Min"].default_value = 0.1 if axis else 0.12     # Holz: vereinzelte Poren, nicht flächig
        pr.inputs["From Max"].default_value = 0.04 if axis else 0.0     # Holz: Poren mit weichem Rand
        nt.links.new(pv.outputs["Distance"], pr.inputs["Value"])
        pore = pr.outputs["Result"]
        hsum = nt.nodes.new("ShaderNodeMath")
        hsum.operation = "MULTIPLY_ADD"
        nt.links.new(pr.outputs["Result"], hsum.inputs[0])
        hsum.inputs[1].default_value = -0.6 if axis else -0.8
        if axis:
            fw = nt.nodes.new("ShaderNodeMath")
            fw.operation = "MULTIPLY_ADD"
            nt.links.new(fn.outputs["Fac"], fw.inputs[0])
            fw.inputs[1].default_value = 0.35
            fw.inputs[2].default_value = 0.33
            nt.links.new(fw.outputs[0], hsum.inputs[2])
        else:
            nt.links.new(fn.outputs["Fac"], hsum.inputs[2])
        micro_h = hsum.outputs[0]
        if axis:
            # ungerichtete Feinstruktur (~0,05 mm, Schleifspuren/Fasern quer): gleiche Detailgrösse
            # wie die Körnung des Druckteils – sonst wirkt die Platte daneben verwischt
            fi = nt.nodes.new("ShaderNodeTexNoise")
            fi.inputs["Scale"].default_value = 1.0 / 0.00007
            fi.inputs["Detail"].default_value = 3.0
            fi.inputs["Roughness"].default_value = 0.65
            nt.links.new(tc.outputs["Object"], fi.inputs["Vector"])
            fa = nt.nodes.new("ShaderNodeMath")
            fa.operation = "MULTIPLY_ADD"
            nt.links.new(fi.outputs["Fac"], fa.inputs[0])
            fa.inputs[1].default_value = 0.2
            nt.links.new(hsum.outputs[0], fa.inputs[2])
            micro_h = fa.outputs[0]
        alb = nt.nodes.new("ShaderNodeMapRange")
        alb.inputs["From Min"].default_value = 0.0
        alb.inputs["From Max"].default_value = 1.0 if axis else 0.65
        alb.inputs["To Min"].default_value = 1.0 - (0.3 if axis else 0.25) * micro
        alb.inputs["To Max"].default_value = 1.0 + (0.25 if axis else 0.08) * micro
        nt.links.new(micro_h, alb.inputs["Value"])
        am = nt.nodes.new("ShaderNodeMix")
        am.data_type = "RGBA"
        am.blend_type = "MULTIPLY"
        am.inputs[0].default_value = 1.0
        if near is not None:
            nt.links.new(near, am.inputs[0])
        nt.links.new(col, am.inputs[6])
        nt.links.new(alb.outputs["Result"], am.inputs[7])
        col = am.outputs[2]
        if axis:
            # Maserung im Massstab des Teils: lange Streifen (Jahresringe ~3 mm breit, dm-lang),
            # mal heller, mal dunkler – der 2-m-Scan liefert das in Nahaufnahmen nicht
            l2, a2 = size / 0.12, size / 0.003        # weiche Farbbänder (~3 mm), keine Haarlinien
            gs = nt.nodes.new("ShaderNodeMapping")
            gs.vector_type = "POINT"
            gs.inputs["Scale"].default_value = (l2, a2, a2) if axis == "u" else (a2, l2, a2)
            nt.links.new(mp.outputs["Vector"], gs.inputs["Vector"])
            gn = nt.nodes.new("ShaderNodeTexNoise")
            gn.inputs["Scale"].default_value = 1.0
            gn.inputs["Detail"].default_value = 5.0
            gn.inputs["Roughness"].default_value = 0.55
            gn.inputs["Distortion"].default_value = 1.6
            nt.links.new(gs.outputs["Vector"], gn.inputs["Vector"])
            gr2 = nt.nodes.new("ShaderNodeMapRange")
            gr2.inputs["From Min"].default_value = 0.3
            gr2.inputs["From Max"].default_value = 0.7
            gr2.inputs["To Min"].default_value = 1.0 - 0.18 * micro
            gr2.inputs["To Max"].default_value = 1.0 + 0.12 * micro
            nt.links.new(gn.outputs["Fac"], gr2.inputs["Value"])
            gm = nt.nodes.new("ShaderNodeMix")
            gm.data_type = "RGBA"
            gm.blend_type = "MULTIPLY"
            gm.inputs[0].default_value = 1.0
            if near is not None:
                nt.links.new(near, gm.inputs[0])
            nt.links.new(col, gm.inputs[6])
            nt.links.new(gr2.outputs["Result"], gm.inputs[7])
            col = gm.outputs[2]
    hmap = next(iter(d.glob("disp.*")), None) if relief > 0 else None
    height = tex(hmap, False).outputs["Color"] if hmap is not None else None
    if height is not None and relief_flat:
        # Fugen und Löcher: nach unten hin dunkel (Schmutz, kein Licht). Sonst wird die helle Farbe der
        # Brettkante über die ganze Fugenwand gezogen und leuchtet als Streifen. Massgebend ist die echte
        # Tiefe der verschobenen Fläche (Objekt-z); die Höhenkarte allein ist feiner als das Netz
        zs = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(tc.outputs["Object"], zs.inputs[0])
        gd = nt.nodes.new("ShaderNodeMapRange")
        gd.inputs["From Min"].default_value = -0.0006
        gd.inputs["From Max"].default_value = -0.00005
        gd.inputs["To Min"].default_value = 0.05
        nt.links.new(zs.outputs["Z"], gd.inputs["Value"])
        gx = nt.nodes.new("ShaderNodeMix")
        gx.data_type = "RGBA"
        gx.blend_type = "MULTIPLY"
        gx.inputs[0].default_value = 1.0
        nt.links.new(col, gx.inputs[6])
        nt.links.new(gd.outputs["Result"], gx.inputs[7])
        col = gx.outputs[2]
    dust_fac = None
    if dust > 0:
        # Staub: wenige winzige helle Körnchen (nur jede ~20. Zelle), matt – fällt im Streiflicht auf
        dv = nt.nodes.new("ShaderNodeTexVoronoi")
        dv.inputs["Scale"].default_value = 420.0
        nt.links.new(tc.outputs["Object"], dv.inputs["Vector"])
        dd = nt.nodes.new("ShaderNodeMapRange")
        dd.inputs["From Min"].default_value = 0.035
        dd.inputs["From Max"].default_value = 0.0
        nt.links.new(dv.outputs["Distance"], dd.inputs["Value"])
        dg = nt.nodes.new("ShaderNodeMapRange")
        dg.inputs["From Min"].default_value = 0.48
        dg.inputs["From Max"].default_value = 0.52
        nt.links.new(dv.outputs["Color"], dg.inputs["Value"])
        df = nt.nodes.new("ShaderNodeMath")
        df.operation = "MULTIPLY"
        nt.links.new(dd.outputs["Result"], df.inputs[0])
        nt.links.new(dg.outputs["Result"], df.inputs[1])
        dfa = nt.nodes.new("ShaderNodeMath")
        dfa.operation = "MULTIPLY"
        dfa.use_clamp = True
        dfa.inputs[1].default_value = dust
        nt.links.new(df.outputs[0], dfa.inputs[0])
        dust_fac = dfa.outputs[0]
        dm = nt.nodes.new("ShaderNodeMix")
        dm.data_type = "RGBA"
        dm.inputs[7].default_value = (0.30, 0.29, 0.28, 1)
        if near is not None:
            dn_ = nt.nodes.new("ShaderNodeMath")
            dn_.operation = "MULTIPLY"
            nt.links.new(dust_fac, dn_.inputs[0])
            nt.links.new(near, dn_.inputs[1])
            dust_fac = dn_.outputs[0]
        nt.links.new(dust_fac, dm.inputs[0])
        nt.links.new(col, dm.inputs[6])
        col = dm.outputs[2]
    nt.links.new(col, b.inputs["Base Color"])
    rough = next(iter(d.glob("rough.*")), None)
    if rough:
        r = tex(rough, False)
        mth = nt.nodes.new("ShaderNodeMath")
        mth.operation = "MULTIPLY"
        mth.use_clamp = True
        mth.inputs[1].default_value = roughness_scale
        nt.links.new(r.outputs["Color"], mth.inputs[0])
        rout = mth.outputs[0]
        if grime_fac is not None:
            # Flecken sind fettig (glänzender), Abrieb matter
            rg = nt.nodes.new("ShaderNodeMix")
            rg.data_type = "FLOAT"
            rg.inputs[3].default_value = 0.38
            nt.links.new(grime_fac, rg.inputs[0])
            nt.links.new(rout, rg.inputs[2])
            rout = rg.outputs[0]
        if micro_h is not None and GRAIN_AXIS.get(tex_id):
            # Holz: Glanz folgt Fasern und Poren -> die Maserung ist im Spiegelbild scharf zu sehen,
            # statt nur als (vergrösserter, weicher) Scan
            mrr = nt.nodes.new("ShaderNodeMapRange")
            mrr.inputs["From Min"].default_value = 0.0
            mrr.inputs["From Max"].default_value = 1.2
            mrr.inputs["To Min"].default_value = rough_range[0]
            mrr.inputs["To Max"].default_value = rough_range[1]
            nt.links.new(micro_h, mrr.inputs["Value"])
            rmx = nt.nodes.new("ShaderNodeMix")
            rmx.data_type = "FLOAT"
            rmx.inputs[0].default_value = min(0.3, 0.3 * micro)
            nt.links.new(rout, rmx.inputs[2])
            nt.links.new(mrr.outputs["Result"], rmx.inputs[3])
            rout = rmx.outputs[0]
        if dust_fac is not None:
            rd = nt.nodes.new("ShaderNodeMix")
            rd.data_type = "FLOAT"
            rd.inputs[3].default_value = 0.9
            nt.links.new(dust_fac, rd.inputs[0])
            nt.links.new(rout, rd.inputs[2])
            rout = rd.outputs[0]
        nt.links.new(rout, b.inputs["Roughness"])
    nor = next(iter(d.glob("nor_gl.*")), None)
    if nor and bump > 0:
        n = tex(nor, False)
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.inputs["Strength"].default_value = bump
        nt.links.new(n.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], b.inputs["Normal"])
    if micro_h is not None:
        mb = nt.nodes.new("ShaderNodeBump")
        bs = min(1.0, (0.4 if GRAIN_AXIS.get(tex_id) else 0.9) * micro)
        mb.inputs["Strength"].default_value = bs
        if near is not None:
            nt.links.new(_scaled(bs), mb.inputs["Strength"])
        # Holz: tiefere Poren (0,4 mm) – sonst bleibt die Platte in Nahaufnahmen glatt wie Plastik
        mb.inputs["Distance"].default_value = 0.0004 if GRAIN_AXIS.get(tex_id) else 0.0001
        nt.links.new(micro_h, mb.inputs["Height"])
        if nor and bump > 0:
            nt.links.new(nm.outputs["Normal"], mb.inputs["Normal"])
        nt.links.new(mb.outputs["Normal"], b.inputs["Normal"])
    wave = None
    if GRAIN_AXIS.get(tex_id):
        # Lackfläche nie spiegelglatt: leichte Welligkeit (~3-5 cm) vom Hobeln/Lackauftrag –
        # bricht Spiegelungen unregelmässig wie bei einer echten Tischplatte
        wn = nt.nodes.new("ShaderNodeTexNoise")
        wn.inputs["Scale"].default_value = 1.0 / 0.04
        wn.inputs["Detail"].default_value = 2.0
        nt.links.new(tc.outputs["Object"], wn.inputs["Vector"])
        wb = nt.nodes.new("ShaderNodeBump")
        wb.inputs["Strength"].default_value = 0.12
        wb.inputs["Distance"].default_value = 0.0005
        nt.links.new(wn.outputs["Fac"], wb.inputs["Height"])
        wave = wb.outputs["Normal"]
    b.inputs["Metallic"].default_value = metallic
    if height is not None:
        h = height
        if relief_flat:
            cl = nt.nodes.new("ShaderNodeMath")
            cl.operation = "MINIMUM"
            cl.inputs[1].default_value = relief_top
            nt.links.new(h, cl.inputs[0])
            h = cl.outputs[0]
        _displace(m, h, relief, midlevel=relief_top, fade=displace_fade)
    elif displace > 0 and micro_h is not None:
        # echtes Relief statt nur Schattierung: Poren, Fasern und Maserung werden Geometrie
        # (adaptive Unterteilung am Objekt, siehe decor.displaced_plane) und werfen eigene Mikroschatten
        # echtes Relief enger als die übrige Nahstruktur: dort ist die Fläche noch fein unterteilt
        dfade = None if not displace_fade else (displace_fade[0] * 0.5, displace_fade[0] * 1.1)
        _displace(m, micro_h, displace, midlevel=0.45, fade=dfade)
    if coat > 0 and "Coat Weight" in b.inputs:
        # Lack/Öl-Finish: glatte Deckschicht über den Poren -> weiche Spiegelung von Teil und Licht,
        # das verankert das Teil optisch auf der Platte
        b.inputs["Coat Weight"].default_value = coat
        b.inputs["Coat Roughness"].default_value = coat_roughness
        if coat_detail > 0:
            _coat_detail(nt, b, tc, coat, coat_roughness, coat_detail, wave, micro_h, pore, near)
        elif wave is not None and "Coat Normal" in b.inputs:
            nt.links.new(wave, b.inputs["Coat Normal"])
    return m


def _coat_detail(nt, b, tc, coat, rough, amount, wave, micro_h, pore, near):
    """Benutzte Lackoberfläche statt Kunststoff-Glanz. Eine echte lackierte Tischplatte spiegelt nie
    gleichmässig: Wisch- und Fettspuren (mal matter, mal glänzender), feine Haarkratzer in
    wechselnden Richtungen, Staub AUF dem Lack (stumpf, ohne Lackglanz), Orangenhaut und Poren, in
    die der Lack einsinkt. Gerade bei fast schwarzem Holz sieht man fast nur diese Lackschicht."""
    def node(kind, **inp):
        n = nt.nodes.new(kind)
        for k, v in inp.items():
            if k.startswith("_"):
                setattr(n, k[1:], v)
            else:
                n.inputs[k].default_value = v
        return n

    def op_(op, a, bb=None, clamp=False):
        n = node("ShaderNodeMath", _operation=op, _use_clamp=clamp)
        for i, v in enumerate((a, bb)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                nt.links.new(v, n.inputs[i])
        return n.outputs[0]

    def noise(scale_m, detail=3.0, rough_=0.5, distortion=0.0, vec=None):
        n = node("ShaderNodeTexNoise", Scale=1.0 / scale_m, Detail=detail, Roughness=rough_, Distortion=distortion)
        nt.links.new(vec or tc.outputs["Object"], n.inputs["Vector"])
        return n.outputs["Fac"]

    def ramp(v, lo, hi, to_lo=0.0, to_hi=1.0):
        n = node("ShaderNodeMapRange", **{"From Min": lo, "From Max": hi, "To Min": to_lo, "To Max": to_hi})
        nt.links.new(v, n.inputs["Value"])
        return n.outputs["Result"]

    # Wisch-/Fettspuren: grossflächig (~5-12 cm) leicht matter oder glänzender
    smear = ramp(noise(0.07, 4.0, 0.55), 0.3, 0.7, -0.10, 0.16)
    wipe = ramp(noise(0.012, 2.0, 0.5, distortion=2.5), 0.35, 0.65, -0.04, 0.06)   # feinere Wischbahnen
    r = op_("ADD", op_("ADD", smear, wipe), rough)
    # Haarkratzer: kurze, gerade, sehr feine Linien (3-12 mm) in vielen Richtungen, nur vereinzelt –
    # gestreckte Voronoi-Zellen, deren Längskanten als Kratzer übrig bleiben
    scratches = None
    for ang, length, seed in ((11.0, 0.008, 0.0), (64.0, 0.012, 3.7), (118.0, 0.006, 7.1), (157.0, 0.01, 1.9)):
        mp = node("ShaderNodeMapping", _vector_type="POINT", Rotation=(0.0, 0.0, math.radians(ang)),
                  Location=(seed, seed * 0.6, 0.0), Scale=(1.0 / length, 1.0 / 0.0009, 1.0 / 0.0009))
        nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
        ve = node("ShaderNodeTexVoronoi", _feature="DISTANCE_TO_EDGE", Scale=1.0)
        nt.links.new(mp.outputs["Vector"], ve.inputs["Vector"])
        vc = node("ShaderNodeTexVoronoi", Scale=1.0)
        nt.links.new(mp.outputs["Vector"], vc.inputs["Vector"])
        line = ramp(ve.outputs["Distance"], 0.035, 0.0)                 # feine Kante (~0,03 mm)
        pick = ramp(vc.outputs["Color"], 0.93, 0.935)                   # nur wenige Zellen
        patch = ramp(noise(0.06, 2.0, 0.5), 0.45, 0.62)                 # gehäuft an Arbeitsstellen
        s = op_("MULTIPLY", op_("MULTIPLY", line, pick), patch)
        scratches = s if scratches is None else op_("MAXIMUM", scratches, s)
    scratches = op_("MULTIPLY", scratches, 0.8 * amount, clamp=True)
    r = op_("ADD", r, op_("MULTIPLY", scratches, 0.45))
    if pore is not None:                               # Lack sinkt in die Poren: dort matter
        r = op_("ADD", r, op_("MULTIPLY", pore, 0.18 * amount))
    # Staub auf dem Lack: feine helle Körnchen (0,1-0,4 mm) + ein Hauch Flusen, stumpf
    dv = node("ShaderNodeTexVoronoi", Scale=1.0 / 0.0011, Randomness=1.0)
    nt.links.new(tc.outputs["Object"], dv.inputs["Vector"])
    dot = ramp(dv.outputs["Distance"], 0.16, 0.05)
    keep = ramp(dv.outputs["Color"], 0.86, 0.88)                     # nur jede ~8. Zelle
    dens = ramp(noise(0.04, 2.0, 0.5), 0.35, 0.75, 0.25, 1.0)        # mal mehr, mal weniger Staub
    dust = op_("MULTIPLY", op_("MULTIPLY", dot, keep), op_("MULTIPLY", dens, amount), clamp=True)
    if near is not None:
        dust = op_("MULTIPLY", dust, near)
    r = op_("MAXIMUM", r, op_("MULTIPLY", dust, 0.95))
    r = op_("MAXIMUM", op_("MINIMUM", r, 0.95), 0.04)
    nt.links.new(r, b.inputs["Coat Roughness"])
    # Staub hat keinen Lackglanz und ist hell-grau
    cw = op_("MULTIPLY", op_("SUBTRACT", 1.0, dust), coat, clamp=True)
    nt.links.new(cw, b.inputs["Coat Weight"])
    # helles Streulicht der Staubkörner/Kratzer: etwas Albedo dazu (über Sheen, liegt "oben")
    if "Sheen Weight" in b.inputs:
        nt.links.new(op_("ADD", op_("MULTIPLY", dust, 0.9), op_("MULTIPLY", scratches, 0.25), clamp=True),
                     b.inputs["Sheen Weight"])
        b.inputs["Sheen Roughness"].default_value = 0.6
        b.inputs["Sheen Tint"].default_value = (0.75, 0.73, 0.72, 1.0)
    # Lacknormale: Welligkeit + Orangenhaut (~1,5 mm) + Maserung/Poren schwach durchgedrückt
    nrm = wave
    op = node("ShaderNodeBump", Strength=0.06 * amount, Distance=0.00004)
    nt.links.new(noise(0.0016, 2.0, 0.5), op.inputs["Height"])
    if nrm is not None:
        nt.links.new(nrm, op.inputs["Normal"])
    nrm = op.outputs["Normal"]
    if micro_h is not None:
        gb = node("ShaderNodeBump", Strength=min(1.0, 0.55 * amount), Distance=0.00012)
        nt.links.new(micro_h, gb.inputs["Height"])
        nt.links.new(nrm, gb.inputs["Normal"])
        nrm = gb.outputs["Normal"]
    if "Coat Normal" in b.inputs:
        nt.links.new(nrm, b.inputs["Coat Normal"])


def hdri_world(hdri_id: str, strength: float, rotation_deg: float = 0.0, tint=None, follow: bool = False,
               saturation: float = 1.0):
    """Welt-Beleuchtung aus HDRI: liefert natürliches Umgebungslicht und echte Spiegelungen.
    follow: Umgebung dreht mit dem Rig mit (rotate_world) – Hintergrund und Sonnenstand bleiben bei jeder
    Ansicht gleich, als würde das Teil gedreht und nicht der Fotograf."""
    f = ROOT / "hdris" / f"{hdri_id}.hdr"
    if not f.is_file():
        return None
    sc = bpy.context.scene
    world = bpy.data.worlds.new(f"hdri_{hdri_id}")
    sc.world = world
    world.use_nodes = True
    nt = world.node_tree
    bg = nt.nodes["Background"]
    env = nt.nodes.new("ShaderNodeTexEnvironment")
    env.image = bpy.data.images.load(str(f), check_existing=True)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Rotation"].default_value = (0, 0, math.radians(rotation_deg))
    if follow:
        world["pr_follow"] = math.radians(rotation_deg)
        mp.name = "pr_world_rot"
    nt.links.new(tc.outputs["Generated"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], env.inputs["Vector"])
    out = env.outputs["Color"]
    if saturation != 1.0:
        hs = nt.nodes.new("ShaderNodeHueSaturation")
        hs.inputs["Saturation"].default_value = saturation
        nt.links.new(out, hs.inputs["Color"])
        out = hs.outputs["Color"]
    if tint is not None:
        mix = nt.nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"
        mix.inputs[0].default_value = 1.0
        nt.links.new(out, mix.inputs[6])
        mix.inputs[7].default_value = (*tint, 1)
        out = mix.outputs[2]
    nt.links.new(out, bg.inputs["Color"])
    bg.inputs["Strength"].default_value = strength
    return world


def rotate_world(rig_angle: float) -> None:
    """Mitdrehende HDRI-Umgebung auf den Rig-Winkel (rad) stellen; ohne "follow" keine Wirkung."""
    w = bpy.context.scene.world
    if w is None or "pr_follow" not in w:
        return
    w.node_tree.nodes["pr_world_rot"].inputs["Rotation"].default_value[2] = w["pr_follow"] - rig_angle


_MODEL_CACHE: dict[str, list] = {}


_HELPER_PREFIX = ("wdg_", "hlp_", "Sphere_stash", "cur_")


def model(model_id: str, parent, location, rot_deg=0.0, height_m: float | None = None,
          name_filter: str | None = None):
    """Poly-Haven-Modell anhängen (echte Grösse), auf den Tisch stellen (Unterkante z=0).

    name_filter: nur sichtbare Teile, deren Name dies enthält (z. B. einige Bücher aus einem Set).
    Rigs (Armaturen, Bone-Widgets) werden mitgeladen, aber nicht gerendert.
    Rückgabe: Empty, an dem das Modell hängt, oder None wenn das Asset fehlt.
    """
    f = ROOT / "models" / model_id / f"{model_id}.blend"
    if not f.is_file():
        return None
    with bpy.data.libraries.load(str(f), link=False) as (src, dst):
        dst.objects = list(src.objects)
    obs = [o for o in dst.objects if o is not None]
    sc = bpy.context.scene
    for o in obs:
        # Rig-Treiber der Modelle (z. B. Wecker) brauchen Steuer-Properties, die hier fehlen:
        # entfernen, die Ruhepose reicht für ein Standbild
        if o.animation_data:
            o.animation_data_clear()
        if o.data is not None and getattr(o.data, "animation_data", None):
            o.data.animation_data_clear()
        sc.collection.objects.link(o)
    visible = []
    for o in obs:
        helper = o.name.startswith(_HELPER_PREFIX) or o.type not in ("MESH", "ARMATURE", "EMPTY")
        wanted = o.type == "MESH" and not helper and (not name_filter or name_filter in o.name)
        if o.type == "MESH" and not wanted:
            o.hide_render = o.hide_viewport = True
        if wanted:
            visible.append(o)
    if not visible:
        for o in obs:
            bpy.data.objects.remove(o, do_unlink=True)
        return None
    bpy.context.view_layer.update()
    pts = [o.matrix_world @ Vector(c) for o in visible for c in o.bound_box]
    lo = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    hi = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    centre = Vector(((lo.x + hi.x) / 2, (lo.y + hi.y) / 2, lo.z))
    scale = (height_m / max(hi.z - lo.z, 1e-6)) if height_m else 1.0
    holder = bpy.data.objects.new(f"decor_{model_id}", None)
    sc.collection.objects.link(holder)
    holder.parent = parent
    for o in obs:
        if o.parent is None:                 # nur Wurzeln umhängen, Hierarchie bleibt intakt
            mw = o.matrix_world.copy()
            mw.translation -= centre
            o.parent = holder
            o.matrix_parent_inverse.identity()
            o.matrix_basis = mw              # lokal im Holder: Unterkante-Mitte im Ursprung
    holder.location = location
    holder.rotation_euler = (0, 0, math.radians(rot_deg))
    holder.scale = (scale, scale, scale)
    return holder
