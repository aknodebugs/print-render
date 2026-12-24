"""Preset (dict aus materials.load_preset) + Filamentfarbe -> Blender-Material.

Aufbau (Principled BSDF):
* Grundfarbe aus dem Filament (sRGB -> linear), per Preset in Sättigung/Helligkeit angepasst
* Rauheit = Preset-Wert ± feines Rauschen (bricht Glanzlichter wie bei echtem Kunststoff)
* Mikro-Relief über Bump (Rauschen in Objekt-Koordinaten; Szene ist in Metern)
* Transluzenz über Subsurface (Random Walk), Radius farbgetönt
* Fasern (CF/GF), Glitzerplättchen (Sparkle/Galaxy/Metal), Farbkörner (Marble/Wood):
  seltene Voronoi-Zellen mit eigener Farbe, Rauheit, Spiegelung bzw. Neigung
* Metallic / getöntes Glanzlicht (Silk), Transmission (Translucent),
  Verlaufs- und Mehrfarbfilamente als Farbverlauf über die Objekthöhe
"""
from __future__ import annotations

import colorsys
import json

import bpy

MM = 0.001

# Druckplatte, auf der die Unterseite lag. Bambu "curr_bed_type":
#   "Textured PEI Plate" -> textured;  "High Temp Plate" (Smooth PEI), "Cool Plate",
#   "Engineering Plate", "Supertack Plate" -> smooth.
PLATE = "smooth"
PLATE_FINISH = {
    # Smooth PEI: Unterseite spiegelglatt und glänzend, die Bahnen der 1. Schicht nur als
    # feine Linien sichtbar.
    "smooth": {"roughness": 0.07, "specular": 0.6, "grain_mm": 0.0, "grain_bump": 0.0},
    # Textured PEI: feine, unregelmäßige Körnung (Pulverbeschichtung) wird abgeformt,
    # matt mit winzigen Glanzpunkten; Bahnen der 1. Schicht verschwinden fast.
    "textured": {"roughness": 0.42, "specular": 0.5, "grain_mm": 0.09, "grain_bump": 0.9},
}


def plate_kind(bed_type: str | None) -> str:
    return "textured" if bed_type and "textured" in bed_type.lower() else "smooth"


def srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def filament_linear_rgb(rgba: tuple, colour_cfg: dict) -> tuple[float, float, float]:
    r, g, b = rgba[:3]
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    s = min(1.0, s * colour_cfg.get("saturation", 1.0))
    v = min(1.0, v * colour_cfg.get("value", 1.0))
    r, g, b = colorsys.hsv_to_rgb(h, s, v)
    lo = colour_cfg.get("min_albedo", 0.012)
    return tuple(max(srgb_to_linear(x), lo) for x in (r, g, b))


class _Builder:
    def __init__(self, mat):
        self.nt = mat.node_tree
        self.x = -1400

    def node(self, kind, **props):
        n = self.nt.nodes.new(kind)
        n.location = (self.x, -200 * (len(self.nt.nodes) % 6))
        self.x += 120
        for k, v in props.items():
            setattr(n, k, v)
        return n

    def link(self, out, inp):
        self.nt.links.new(out, inp)

    def math(self, op, a, b=None):
        n = self.node("ShaderNodeMath", operation=op)
        for i, v in enumerate((a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                self.link(v, n.inputs[i])
        return n.outputs[0]

    def mix_float(self, fac, a, b):
        """a*(1-fac) + b*fac; a/b Zahl oder Socket."""
        n = self.node("ShaderNodeMix", data_type="FLOAT")
        self.link(fac, n.inputs[0])
        for idx, v in ((2, a), (3, b)):
            if isinstance(v, (int, float)):
                n.inputs[idx].default_value = v
            else:
                self.link(v, n.inputs[idx])
        return n.outputs[0]

    def _set(self, sock, v):
        if isinstance(v, (int, float)):
            sock.default_value = v
        elif isinstance(v, tuple):
            sock.default_value = (*v[:3], 1.0) if len(sock.default_value) == 4 else v[:3]
        else:
            self.link(v, sock)

    def mix_colour(self, fac, a, b, blend="MIX"):
        """Farbmischung; a/b Farbtupel oder Socket, fac Zahl oder Socket."""
        n = self.node("ShaderNodeMix", data_type="RGBA", blend_type=blend, clamp_result=False)
        self._set(n.inputs[0], fac)
        self._set(n.inputs[6], a)
        self._set(n.inputs[7], b)
        return n.outputs[2]

    def scale_colour(self, c, k):
        """Farbe * k (k darf > 1 sein)."""
        return self.mix_colour(1.0, c, (k, k, k), blend="MULTIPLY")

    def cell_mask(self, coord, size_mm, density, aspect=1.0, offset=0.0):
        """Seltene Voronoi-Zellen als 0/1-Maske (Fasern, Plättchen, Körner) + Zellfarbe."""
        vor = self.node("ShaderNodeTexVoronoi", feature="F1")
        vor.inputs["Scale"].default_value = 1.0 / (size_mm * MM)
        mapping = self.node("ShaderNodeMapping")
        mapping.inputs["Scale"].default_value = (1.0, 1.0, aspect)
        mapping.inputs["Location"].default_value = (offset, offset * 0.7, offset * 1.3)
        self.link(coord, mapping.inputs["Vector"])
        self.link(mapping.outputs["Vector"], vor.inputs["Vector"])
        sep = self.node("ShaderNodeSeparateColor")
        self.link(vor.outputs["Color"], sep.inputs["Color"])
        thr = 1.0 - density
        m = self.node("ShaderNodeMapRange", clamp=True)
        self.link(sep.outputs[0], m.inputs["Value"])
        m.inputs["From Min"].default_value = thr
        m.inputs["From Max"].default_value = min(1.0, thr + 0.002)
        return m.outputs["Result"], vor.outputs["Color"]


def _colour_source(B, bases, kind):
    """Eine Farbe -> Tupel; mehrere (Bambu-Verlauf/Mehrfarbig) -> Farbverlauf über die Objekthöhe."""
    if len(bases) == 1:
        return bases[0]
    gen = B.node("ShaderNodeTexCoord").outputs["Generated"]
    sep = B.node("ShaderNodeSeparateXYZ")
    B.link(gen, sep.inputs[0])
    ramp = B.node("ShaderNodeValToRGB")
    cr = ramp.color_ramp
    n = len(bases)
    if kind == "multi":
        cr.interpolation = "CONSTANT"
        pos = [i / n for i in range(n)]
    else:
        cr.interpolation = "EASE"
        pos = [i / (n - 1) for i in range(n)]
    while len(cr.elements) < n:
        cr.elements.new(0.5)
    for el, p_, c in zip(cr.elements, pos, bases):
        el.position = p_
        el.color = (*c, 1.0)
    B.link(sep.outputs["Z"], ramp.inputs["Fac"])
    return ramp.outputs["Color"]


def build_material(preset: dict, rgba: tuple, name: str,
                   colours: list[tuple] | None = None, colour_kind: str = "solid") -> bpy.types.Material:
    """colours: mehrere Filamentfarben (Bambu-Verlaufs-/Mehrfarbfilament), sonst nur rgba."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    bsdf.subsurface_method = "RANDOM_WALK"
    B = _Builder(mat)

    ccfg = preset.get("colour") or {}
    bases = [filament_linear_rgb(c, ccfg) for c in (colours or [rgba])]
    base = bases[0]
    mat.diffuse_color = (*base, 1.0)          # Viewport-Farbe
    colour = _colour_source(B, bases, colour_kind)

    coord = B.node("ShaderNodeTexCoord").outputs["Object"]

    # --- feines Rauschen für Rauheit und Relief
    mb = preset.get("micro_bump") or {}
    size = mb.get("size_mm", 0.3) * MM
    noise = B.node("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 1.0 / size
    noise.inputs["Detail"].default_value = 6.0
    noise.inputs["Roughness"].default_value = 0.55
    # Düsenriefen: Struktur in Bahnrichtung gestreckt (an Wänden waagrecht)
    nmap = B.node("ShaderNodeMapping")
    nmap.inputs["Scale"].default_value = (1.0, 1.0, mb.get("aspect", 1.0))
    B.link(coord, nmap.inputs["Vector"])
    B.link(nmap.outputs["Vector"], noise.inputs["Vector"])
    nval = noise.outputs["Factor"]                       # ~0..1, Mitte 0.5

    r0 = preset["roughness"]
    rv = preset.get("roughness_variation", 0.0)
    rough = B.node("ShaderNodeMapRange")
    B.link(nval, rough.inputs["Value"])
    rough.inputs["From Min"].default_value = 0.3
    rough.inputs["From Max"].default_value = 0.7
    rough.inputs["To Min"].default_value = max(0.0, r0 - rv)
    rough.inputs["To Max"].default_value = min(1.0, r0 + rv)
    rough_out = rough.outputs["Result"]

    spec_out = preset["specular"]
    metal_out = preset.get("metallic", 0.0)
    height = nval

    # --- Farbkörner (Marble, Wood)
    sp = preset.get("speckle")
    if sp and sp.get("density", 0) > 0:
        mask, _ = B.cell_mask(coord, sp.get("size_mm", 0.05), sp["density"], sp.get("aspect", 1.0), offset=3.1)
        colour = B.mix_colour(mask, colour, B.scale_colour(colour, sp.get("value", 0.4)))

    # --- Fasern (CF/GF): liegen in Bahnrichtung -> waagrechte Glitzerstriche
    fib = preset.get("fibres")
    if fib and fib.get("density", 0) > 0:
        mask, _ = B.cell_mask(coord, fib.get("size_mm", 0.05), fib["density"], fib.get("aspect", 1.0))
        rough_out = B.mix_float(mask, rough_out, fib.get("roughness", 0.3))
        spec_out = B.mix_float(mask, preset["specular"], fib.get("specular", 0.9))
        bright = B.mix_colour(1.0, B.scale_colour(colour, fib.get("brightness", 1.5)), (0.01, 0.01, 0.01), blend="ADD")
        colour = B.mix_colour(mask, colour, bright)
        # nur ein Hauch Relief: Fasern liegen in der Oberfläche, stehen nicht heraus
        height = B.math("ADD", nval, B.math("MULTIPLY", mask, 0.12))

    # --- Glitzerplättchen (Sparkle, Galaxy, Metal)
    fl = preset.get("flakes")
    flake_mask = flake_col = None
    if fl and fl.get("density", 0) > 0:
        flake_mask, flake_col = B.cell_mask(coord, fl.get("size_mm", 0.04), fl["density"], 1.0, offset=7.7)
        k = fl.get("brightness", 2.0)
        silver = (min(1.0, 0.75 * k / 2), ) * 3
        fcol = B.mix_colour(fl.get("tint", 0.3), silver, B.scale_colour(colour, k))
        colour = B.mix_colour(flake_mask, colour, fcol)
        rough_out = B.mix_float(flake_mask, rough_out, fl.get("roughness", 0.15))
        metal_out = B.mix_float(flake_mask, preset.get("metallic", 0.0), fl.get("metallic", 1.0))

    # --- Schicht-Streifigkeit: jede Schicht hat leicht andere Rauheit/Helligkeit (Extrusions-
    # schwankungen, Kühlung), und zwar fleckig entlang des Umfangs. Selbst wenn eine einzelne 0,2-mm-
    # Schicht im Bild nur ~1 px breit ist, bleibt als Mittel über 2-4 Schichten das unregelmässige
    # waagrechte Streifenmuster, an dem man im Foto ein FDM-Teil erkennt.
    lv = {"rough": 0.13, "albedo": 0.09, "patch_mm": 22.0, "layer_mm": 0.2, "bump": 0.25, "step": 1.1, "white": 0.12}
    lv.update(preset.get("layer_var") or {})
    zsep = B.node("ShaderNodeSeparateXYZ")
    B.link(coord, zsep.inputs[0])
    xsep = zsep
    lidx = B.math("FLOOR", B.math("DIVIDE", B.math("ADD", zsep.outputs["Z"], 0.00031), lv["layer_mm"] * MM))
    lcomb = B.node("ShaderNodeCombineXYZ")
    inv_patch = 1.0 / (lv["patch_mm"] * MM)
    B.link(B.math("MULTIPLY", xsep.outputs["X"], inv_patch / 1000.0), lcomb.inputs["X"])
    B.link(B.math("MULTIPLY", xsep.outputs["Y"], inv_patch / 1000.0), lcomb.inputs["Y"])
    B.link(B.math("MULTIPLY", lidx, lv["step"]), lcomb.inputs["Z"])
    lnoise = B.node("ShaderNodeTexNoise")
    lnoise.inputs["Scale"].default_value = 1000.0
    lnoise.inputs["Detail"].default_value = 1.0
    lnoise.inputs["Roughness"].default_value = 0.5
    B.link(lcomb.outputs[0], lnoise.inputs["Vector"])
    lw = B.node("ShaderNodeTexWhiteNoise", noise_dimensions="1D")      # reiner Zufall je Schicht
    B.link(lidx, lw.inputs["W"])
    lay = B.math("ADD", B.math("MULTIPLY", lnoise.outputs["Factor"], 1.0 - lv["white"]), B.math("MULTIPLY", lw.outputs["Value"], lv["white"]))
    lay_c = B.math("SUBTRACT", lay, 0.5)                              # um 0 verteilt
    tn = B.node("ShaderNodeNewGeometry")
    tz = B.node("ShaderNodeSeparateXYZ")
    B.link(tn.outputs["True Normal"], tz.inputs[0])
    vmask = B.node("ShaderNodeMapRange")
    B.link(B.math("ABSOLUTE", tz.outputs["Z"], 0.0), vmask.inputs["Value"])
    vmask.inputs["From Min"].default_value = 0.7
    vmask.inputs["From Max"].default_value = 0.35
    lay_c = B.math("MULTIPLY", lay_c, vmask.outputs["Result"])
    colour = B.mix_colour(1.0, colour, B.math("ADD", 1.0, B.math("MULTIPLY", lay_c, 2.0 * lv["albedo"])), blend="MULTIPLY")
    rough_out = B.math("ADD", rough_out, B.math("MULTIPLY", lay_c, 2.0 * lv["rough"]))
    layer_h = B.math("MULTIPLY", lay_c, 2.0)
    height = B.math("ADD", height, B.math("MULTIPLY", layer_h, lv["bump"]))

    # --- Staub und Gebrauchsspuren: dunkle Teile zeigen im Foto sofort feinen Staub, Flusen und matte
    # Fingerabdruck-Flecken. Ohne das wirkt ein Teil wie frisch aus dem Rechner.
    dust = {"specks": 0.05, "speck_mm": 0.22, "blotch": 0.26, "blotch_mm": 16.0}
    dust.update(preset.get("dust") or {})
    # Flecken nur auf dunklen Teilen: dort liest man sie als Staub/Fingerabdruck; auf hellem oder
    # farbigem Filament wirken grossflächig hellere Stellen wie Wolken.
    lum = 0.2126 * base[0] + 0.7152 * base[1] + 0.0722 * base[2]       # linear
    dark = max(0.0, min(1.0, (0.10 - lum) / 0.08))
    dust["blotch"] *= dark
    if dust["specks"] > 0 or dust["blotch"] > 0:
        bl = B.node("ShaderNodeTexNoise")
        bl.inputs["Scale"].default_value = 1.0 / (dust["blotch_mm"] * MM)
        bl.inputs["Detail"].default_value = 3.0
        bl.inputs["Roughness"].default_value = 0.6
        B.link(coord, bl.inputs["Vector"])
        blot = B.node("ShaderNodeMapRange", interpolation_type="SMOOTHSTEP")
        B.link(bl.outputs["Factor"], blot.inputs["Value"])
        blot.inputs["From Min"].default_value = 0.46
        blot.inputs["From Max"].default_value = 0.72
        blot = blot.outputs["Result"]
        colour = B.mix_colour(1.0, colour, B.math("ADD", 1.0, B.math("MULTIPLY", blot, dust["blotch"])), blend="MULTIPLY")
        rough_out = B.math("ADD", rough_out, B.math("MULTIPLY", blot, 0.12 * dark))
        if dust["specks"] > 0:
            # runde Stäubchen: Voronoi-Zellen zufällig auswählen, dann nur einen kleinen Kreis um den Zellpunkt
            sv = B.node("ShaderNodeTexVoronoi", feature="F1")
            sv.inputs["Scale"].default_value = 1.0 / (dust["speck_mm"] * MM)
            smap = B.node("ShaderNodeMapping")
            smap.inputs["Location"].default_value = (11.3, 7.9, 14.7)
            B.link(coord, smap.inputs["Vector"])
            B.link(smap.outputs["Vector"], sv.inputs["Vector"])
            ssep = B.node("ShaderNodeSeparateColor")
            B.link(sv.outputs["Color"], ssep.inputs["Color"])
            gate = B.node("ShaderNodeMapRange")
            B.link(ssep.outputs[0], gate.inputs["Value"])
            gate.inputs["From Min"].default_value = 1.0 - dust["specks"]
            gate.inputs["From Max"].default_value = 1.0 - dust["specks"] + 0.002
            rnd = B.node("ShaderNodeMapRange", interpolation_type="SMOOTHSTEP")
            B.link(sv.outputs["Distance"], rnd.inputs["Value"])
            rnd.inputs["From Min"].default_value = 0.30
            rnd.inputs["From Max"].default_value = 0.16
            sk = B.math("MULTIPLY", gate.outputs["Result"], rnd.outputs["Result"])
            grey = (0.09, 0.088, 0.096)
            colour = B.mix_colour(sk, colour, grey)
            rough_out = B.mix_float(sk, rough_out, 0.85)

    # --- Unterseite: Abdruck der Druckplatte (Attribut pr_plate aus der Geometrie)
    pf_cfg = PLATE_FINISH[preset.get("plate") or PLATE]
    att = B.node("ShaderNodeAttribute", attribute_name="pr_plate")
    plate_f = B.node("ShaderNodeMapRange")
    B.link(att.outputs["Fac"], plate_f.inputs["Value"])
    plate_f.inputs["From Min"].default_value = 0.6
    plate_f.inputs["From Max"].default_value = 0.95
    plate_f = plate_f.outputs["Result"]
    rough_out = B.mix_float(plate_f, rough_out, pf_cfg["roughness"])
    spec_out = B.mix_float(plate_f, spec_out, pf_cfg["specular"])
    # --- Spuren von entferntem Support (Attribut pr_support): matt, leicht weisslich ausgerissen,
    # dunkle Krümel in den Vertiefungen
    sup_att = B.node("ShaderNodeAttribute", attribute_name="pr_support").outputs["Fac"]
    sup_f = B.node("ShaderNodeMapRange", interpolation_type="SMOOTHSTEP")
    # Rand organisch aufbrechen: Kontakt + Rauschen gegen Schwelle (ausgerissene Kanten statt Kacheln)
    sup_e = B.node("ShaderNodeTexNoise")
    sup_e.inputs["Scale"].default_value = 1.0 / (0.9 * MM)
    sup_e.inputs["Detail"].default_value = 5.0
    B.link(coord, sup_e.inputs["Vector"])
    B.link(B.math("ADD", B.math("MULTIPLY", sup_att, 0.8),
                  B.math("MULTIPLY", B.math("SUBTRACT", sup_e.outputs["Factor"], 0.5), 1.3)),
           sup_f.inputs["Value"])
    sup_f.inputs["From Min"].default_value = 0.25
    sup_f.inputs["From Max"].default_value = 0.6
    sup_f = B.math("MULTIPLY", sup_f.outputs["Result"], B.math("GREATER_THAN", sup_att, 0.02))
    sup_n = B.node("ShaderNodeTexNoise")
    sup_n.inputs["Scale"].default_value = 1.0 / (0.6 * MM)
    sup_n.inputs["Detail"].default_value = 6.0
    sup_n.inputs["Roughness"].default_value = 0.65
    B.link(coord, sup_n.inputs["Vector"])
    # ausgerissene Oberfläche: etwas heller/grauer, körnig (nicht weiss), Stärke schwankt fleckig
    whiten = B.math("MULTIPLY", sup_f, B.math("MULTIPLY", sup_n.outputs["Factor"], 0.4))
    colour = B.mix_colour(whiten, colour, B.mix_colour(0.45, colour, (0.30, 0.30, 0.31)))
    rough_out = B.mix_float(sup_f, rough_out, 0.9)
    spec_out = B.mix_float(sup_f, spec_out, 0.35)
    bsdf_rough_src = [rough_out]
    B.link(rough_out, bsdf.inputs["Roughness"])
    B._set(bsdf.inputs["Specular IOR Level"], spec_out)
    B._set(bsdf.inputs["Metallic"], metal_out)
    B._set(bsdf.inputs["Base Color"], colour)
    st = preset.get("specular_tint", 0.0)
    if st > 0:
        B._set(bsdf.inputs["Specular Tint"], B.mix_colour(st, (1.0, 1.0, 1.0), colour))

    # --- Relief (+ zufällig geneigte Plättchen)
    normal = None
    strength = mb.get("strength", 0.0)
    if strength > 0:
        bump = B.node("ShaderNodeBump")
        bump.inputs["Strength"].default_value = min(1.0, strength)
        bump.inputs["Distance"].default_value = size * 0.15 * max(1.0, strength)
        B.link(height, bump.inputs["Height"])
        normal = bump.outputs["Normal"]
    if flake_mask is not None and fl.get("tilt", 0) > 0:
        if normal is None:
            normal = B.node("ShaderNodeNewGeometry").outputs["Normal"]
        off = B.node("ShaderNodeVectorMath", operation="SUBTRACT")
        B.link(flake_col, off.inputs[0])
        off.inputs[1].default_value = (0.5, 0.5, 0.5)
        sc = B.node("ShaderNodeVectorMath", operation="SCALE")
        B.link(off.outputs[0], sc.inputs[0])
        B.link(B.math("MULTIPLY", flake_mask, 2.0 * fl["tilt"]), sc.inputs["Scale"])
        add = B.node("ShaderNodeVectorMath", operation="ADD")
        B.link(normal, add.inputs[0])
        B.link(sc.outputs[0], add.inputs[1])
        nrm = B.node("ShaderNodeVectorMath", operation="NORMALIZE")
        B.link(add.outputs[0], nrm.inputs[0])
        normal = nrm.outputs[0]
    if pf_cfg["grain_mm"] > 0:
        grain = B.node("ShaderNodeTexNoise")
        grain.inputs["Scale"].default_value = 1.0 / (pf_cfg["grain_mm"] * MM)
        grain.inputs["Detail"].default_value = 4.0
        grain.inputs["Roughness"].default_value = 0.7
        B.link(coord, grain.inputs["Vector"])
        vor = B.node("ShaderNodeTexVoronoi")
        vor.inputs["Scale"].default_value = 0.6 / (pf_cfg["grain_mm"] * MM)
        B.link(coord, vor.inputs["Vector"])
        g = B.math("ADD", grain.outputs["Factor"], B.math("MULTIPLY", vor.outputs["Distance"], 0.8))
        pb = B.node("ShaderNodeBump")
        pb.inputs["Strength"].default_value = pf_cfg["grain_bump"]
        pb.inputs["Distance"].default_value = pf_cfg["grain_mm"] * MM * 0.25
        B.link(g, pb.inputs["Height"])
        base_n = normal if normal is not None else B.node("ShaderNodeNewGeometry").outputs["Normal"]
        mixn = B.node("ShaderNodeMix", data_type="VECTOR")
        B.link(plate_f, mixn.inputs[0])
        B.link(base_n, mixn.inputs[4])
        B.link(pb.outputs["Normal"], mixn.inputs[5])
        normal = mixn.outputs[1]
    # --- Korn (CF/GF, Matte): dicht an dicht winzige Kuppen; jede fängt ihr eigenes Glanzlicht.
    # So entsteht der echte "Schleifpapier"-Look mit feinem Glitzern statt einer glatten,
    # gleichmässig rauen Fläche (Spiel-Look). Wirkt nicht auf der Plattenseite.
    gr = preset.get("grain")
    if gr and gr.get("strength", 0) > 0:
        gsize = gr.get("size_mm", 0.05) * MM
        gv = B.node("ShaderNodeTexVoronoi", feature="SMOOTH_F1")
        gv.inputs["Scale"].default_value = 1.0 / gsize
        gv.inputs["Randomness"].default_value = 1.0
        if "Smoothness" in gv.inputs:
            gv.inputs["Smoothness"].default_value = 0.35
        B.link(coord, gv.inputs["Vector"])
        gv2 = B.node("ShaderNodeTexVoronoi", feature="F1")          # zweite, gröbere Lage
        gv2.inputs["Scale"].default_value = 0.45 / gsize
        B.link(coord, gv2.inputs["Vector"])
        gh = B.math("ADD", B.math("MULTIPLY", gv.outputs["Distance"], -1.0),
                    B.math("MULTIPLY", gv2.outputs["Distance"], -0.6))
        gb = B.node("ShaderNodeBump")
        gb.inputs["Strength"].default_value = gr["strength"]
        gb.inputs["Distance"].default_value = gsize * gr.get("height", 0.5)
        B.link(gh, gb.inputs["Height"])
        if normal is not None:
            B.link(normal, gb.inputs["Normal"])
        gn = gb.outputs["Normal"]
        geo_n = B.node("ShaderNodeNewGeometry").outputs["Normal"]
        keep = B.node("ShaderNodeMix", data_type="VECTOR")          # Plattenseite ohne Korn
        B.link(plate_f, keep.inputs[0])
        B.link(gn, keep.inputs[4])
        B.link(normal if normal is not None else geo_n, keep.inputs[5])
        normal = keep.outputs[1]
    # --- Bahnfugen auf Ober- und Unterseiten: Nachbarbahnen stossen mit gerundeten Kanten
    # aneinander -> feine Rillen; jede Bahn glänzt minimal anders. Auf der Plattenseite sieht man
    # so die einzelnen Bahnen der ersten Schicht (FDM, nicht Resin), oben die Deckschicht.
    edge_att = B.math("ABSOLUTE", B.node("ShaderNodeAttribute", attribute_name="pr_edge").outputs["Fac"], 0.0)
    bead_att = B.node("ShaderNodeAttribute", attribute_name="pr_bead").outputs["Fac"]
    gz = B.node("ShaderNodeSeparateXYZ")
    B.link(B.node("ShaderNodeNewGeometry").outputs["True Normal"], gz.inputs[0])
    horiz = B.node("ShaderNodeMapRange")
    B.link(B.math("ABSOLUTE", gz.outputs["Z"], 0.0), horiz.inputs["Value"])
    horiz.inputs["From Min"].default_value = 0.55
    horiz.inputs["From Max"].default_value = 0.85
    groove = B.node("ShaderNodeMapRange", interpolation_type="SMOOTHERSTEP")
    B.link(edge_att, groove.inputs["Value"])
    tl = {"depth_mm": 0.025, "width": 0.45, "albedo": 0.0, "tilt": 0.0, "melt": 0.0}
    tl.update(preset.get("top_lines") or {})
    groove.inputs["From Min"].default_value = 1.0 - tl["width"]
    groove.inputs["From Max"].default_value = 1.0
    gh2 = B.math("MULTIPLY", B.math("MULTIPLY", groove.outputs["Result"], horiz.outputs["Result"]), -1.0)
    sb = B.node("ShaderNodeBump")
    sb.inputs["Strength"].default_value = preset.get("seam_groove", 0.9)
    sb.inputs["Distance"].default_value = tl["depth_mm"] * MM
    B.link(gh2, sb.inputs["Height"])
    if normal is not None:
        B.link(normal, sb.inputs["Normal"])
    normal = sb.outputs["Normal"]
    # Glanz je Bahn leicht verschieden (nur Ober-/Unterseiten)
    jit = B.math("MULTIPLY", B.math("SUBTRACT", bead_att, 0.5), horiz.outputs["Result"])
    rough_j = B.math("ADD", bsdf_rough_src[0], B.math("MULTIPLY", jit, preset.get("bead_rough_jitter", 0.12)))
    B.link(rough_j, bsdf.inputs["Roughness"])
    line_att = B.node("ShaderNodeAttribute", attribute_name="pr_line").outputs["Fac"] if tl["albedo"] or tl["tilt"] else None
    if tl["albedo"] > 0:
        jl = B.math("MULTIPLY", B.math("SUBTRACT", line_att, 0.5), horiz.outputs["Result"])
        colour = B.mix_colour(1.0, colour, B.math("ADD", 1.0, B.math("MULTIPLY", jl, 2.0 * tl["albedo"])), blend="MULTIPLY")
        rough_j = B.math("ADD", rough_j, B.math("MULTIPLY", jl, preset.get("bead_rough_jitter", 0.12)))
        B.link(rough_j, bsdf.inputs["Roughness"])
        B._set(bsdf.inputs["Base Color"], colour)
    if tl["tilt"] > 0:                      # jede Linie liegt minimal schräg -> fängt das Licht anders als die Nachbarlinie
        toff = B.node("ShaderNodeCombineXYZ")
        B.link(B.math("SUBTRACT", line_att, 0.5), toff.inputs["X"])
        B.link(B.math("MULTIPLY", B.math("SINE", B.math("MULTIPLY", line_att, 40.0), 0.0), 0.5), toff.inputs["Y"])
        tsc = B.node("ShaderNodeVectorMath", operation="SCALE")
        B.link(toff.outputs[0], tsc.inputs[0])
        B.link(B.math("MULTIPLY", horiz.outputs["Result"], 2.0 * tl["tilt"]), tsc.inputs["Scale"])
        tadd = B.node("ShaderNodeVectorMath", operation="ADD")
        B.link(normal, tadd.inputs[0])
        B.link(tsc.outputs[0], tadd.inputs[1])
        tnm = B.node("ShaderNodeVectorMath", operation="NORMALIZE")
        B.link(tadd.outputs[0], tnm.inputs[0])
        normal = tnm.outputs[0]
    # Support-Abdruck: feine Interface-Riefen (ca. 0,5 mm), ausgerissene Fasern, Krater
    sw = B.node("ShaderNodeTexWave", wave_type="BANDS")
    sw.inputs["Scale"].default_value = 1.0 / (0.5 * MM)
    sw.inputs["Distortion"].default_value = 3.0
    sw.inputs["Detail"].default_value = 4.0
    B.link(coord, sw.inputs["Vector"])
    sf_n = B.node("ShaderNodeTexNoise")
    sf_n.inputs["Scale"].default_value = 1.0 / (0.12 * MM)
    sf_n.inputs["Detail"].default_value = 10.0
    sf_n.inputs["Roughness"].default_value = 0.75
    B.link(coord, sf_n.inputs["Vector"])
    sv2 = B.node("ShaderNodeTexVoronoi", feature="F1")
    sv2.inputs["Scale"].default_value = 1.0 / (0.35 * MM)
    B.link(coord, sv2.inputs["Vector"])
    s_h = B.math("ADD", B.math("MULTIPLY", sw.outputs["Fac"], 0.5),
                 B.math("ADD", sf_n.outputs["Factor"], B.math("MULTIPLY", sv2.outputs["Distance"], 0.6)))
    s_b = B.node("ShaderNodeBump")
    B.link(sup_f, s_b.inputs["Strength"])
    s_b.inputs["Distance"].default_value = 0.06 * MM
    B.link(s_h, s_b.inputs["Height"])
    B.link(normal, s_b.inputs["Normal"])
    normal = s_b.outputs["Normal"]
    # --- Kantenverrundung: gedruckte Kanten sind nie rasiermesserscharf (Wulst, Elefantenfuss);
    # der Bevel-Normalenversatz fängt dort feine Glanzlinien und nimmt den CAD-Look.
    bev_r = preset.get("edge_round_mm", 0.22)
    if bev_r > 0:
        bev = B.node("ShaderNodeBevel")
        bev.samples = 6
        bev.inputs["Radius"].default_value = bev_r * MM
        if normal is not None:
            B.link(normal, bev.inputs["Normal"])
        normal = bev.outputs["Normal"]
    if tl["melt"] > 0:
        # An den Kehren läuft der Kunststoff mit der Aussenbahn zusammen: dort zur Oberseite hin glätten,
        # sonst blitzt jedes Linienende einzeln auf und die Kante sieht wie eine gestrichelte Naht aus.
        up = B.node("ShaderNodeVectorTransform", vector_type="NORMAL", convert_from="OBJECT", convert_to="WORLD")
        up.inputs[0].default_value = (0.0, 0.0, 1.0)
        turn = B.node("ShaderNodeAttribute", attribute_name="pr_turn").outputs["Fac"]
        mm = B.node("ShaderNodeMix", data_type="VECTOR")
        B.link(B.math("MULTIPLY", turn, tl["melt"]), mm.inputs[0])
        B.link(normal, mm.inputs[4])
        B.link(up.outputs[0], mm.inputs[5])
        mn = B.node("ShaderNodeVectorMath", operation="NORMALIZE")
        B.link(mm.outputs[1], mn.inputs[0])
        normal = mn.outputs[0]
    if normal is not None:
        B.link(normal, bsdf.inputs["Normal"])

    # --- übrige Principled-Werte
    bsdf.inputs["IOR"].default_value = preset["ior"]
    bsdf.inputs["Coat Weight"].default_value = preset.get("coat", 0.0)
    bsdf.inputs["Coat Roughness"].default_value = preset.get("coat_roughness", 0.1)
    bsdf.inputs["Sheen Weight"].default_value = preset.get("sheen", 0.0)
    bsdf.inputs["Sheen Roughness"].default_value = preset.get("sheen_roughness", 0.5)
    bsdf.inputs["Transmission Weight"].default_value = preset.get("transmission", 0.0)
    sss = preset.get("subsurface", 0.0)
    bsdf.inputs["Subsurface Weight"].default_value = sss
    if sss > 0:
        bsdf.inputs["Subsurface Scale"].default_value = preset.get("subsurface_radius_mm", 0.5) * MM
        # Eindringtiefe je Kanal nach Farbe: die eigene Farbe dringt weiter ein
        bsdf.inputs["Subsurface Radius"].default_value = tuple(0.35 + 0.65 * (c ** 0.5) for c in base)

    mat["pr_preset"] = preset.get("key", "")
    mat["pr_source"] = json.dumps({"preset": preset, "colours": [list(c) for c in (colours or [rgba])], "kind": colour_kind})
    return mat


def apply_finish(objs, finish: str | None) -> None:
    """Druckmaterial der Teile auf das Finish der Szene umstellen (None = normal). Wechselt nur, wenn nötig."""
    from .materials import with_finish
    done = {}
    for o in objs or []:
        for slot in getattr(o, "material_slots", []):
            m = slot.material
            if m is None or not m.get("pr_source") or m.get("pr_finish", "") == (finish or ""):
                continue
            if m.name not in done:
                src = json.loads(m["pr_source"])
                cols = [tuple(c) for c in src["colours"]]
                new = build_material(with_finish(src["preset"], finish), cols[0], m.name, cols, src["kind"])
                for k in ("pr_lum", "pr_colour_name"):
                    if k in m:
                        new[k] = m[k]
                new["pr_source"] = m["pr_source"]
                new["pr_finish"] = finish or ""
                done[m.name] = new
            slot.material = done[m.name]
