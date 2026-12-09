"""Kamera-Look im Compositor (Blender 5): leichte Farbsäume am Rand, sanfte Vignette, feines
Sensorrauschen. Echte Fotos haben das immer – perfekt saubere Bilder wirken künstlich.
Werte bewusst zurückhaltend; pro Mood über ``"camera": {...}`` einstellbar (0 = aus).
"""
from __future__ import annotations

import bpy

DEFAULTS = {"vignette": 0.22, "grain": 0.012, "dispersion": 0.006}


def apply(mood: dict | None = None):
    cfg = {**DEFAULTS, **((mood or {}).get("camera") or {})}
    sc = bpy.context.scene
    if not any(cfg.values()):
        sc.compositing_node_group = None
        return
    ng = bpy.data.node_groups.new("pr_camera_look", "CompositorNodeTree")
    ng.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    N, L = ng.nodes, ng.links
    rl = N.new("CompositorNodeRLayers")
    out = N.new("NodeGroupOutput")
    img = rl.outputs["Image"]

    if cfg["dispersion"] > 0:
        ld = N.new("CompositorNodeLensdist")
        _set(ld, ("Dispersion",), cfg["dispersion"])
        _set(ld, ("Distortion",), 0.0)
        L.new(img, ld.inputs["Image"])
        img = ld.outputs["Image"]

    co = N.new("CompositorNodeImageCoordinates")
    if cfg["vignette"] > 0:
        # Normierte Koordinaten (-1..1 um die Mitte, Seitenverhältnis berücksichtigt)
        uv = co.outputs.get("Normalized") or co.outputs[0]
        ln = N.new("ShaderNodeVectorMath")
        ln.operation = "LENGTH"
        L.new(uv, ln.inputs[0])
        sq = N.new("ShaderNodeMath")
        sq.operation = "POWER"
        sq.inputs[1].default_value = 2.2
        L.new(ln.outputs["Value"], sq.inputs[0])
        fac = N.new("ShaderNodeMath")
        fac.operation = "MULTIPLY_ADD"
        fac.use_clamp = True
        fac.inputs[1].default_value = -cfg["vignette"] / 2.0
        fac.inputs[2].default_value = 1.0
        L.new(sq.outputs[0], fac.inputs[0])
        mix = N.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"
        mix.inputs[0].default_value = 1.0
        L.new(img, mix.inputs[6])
        L.new(fac.outputs[0], mix.inputs[7])
        img = mix.outputs[2]

    if cfg["grain"] > 0:
        px = co.outputs.get("Pixel") or co.outputs[-1]
        wn = N.new("ShaderNodeTexWhiteNoise")
        wn.noise_dimensions = "4D"
        L.new(px, wn.inputs["Vector"])
        drv = wn.inputs["W"].driver_add("default_value")
        drv.driver.expression = "frame"
        g = N.new("ShaderNodeMath")
        g.operation = "MULTIPLY_ADD"
        g.inputs[1].default_value = 2 * cfg["grain"]
        g.inputs[2].default_value = 1.0 - cfg["grain"]
        L.new(wn.outputs["Value"], g.inputs[0])
        mix = N.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix.blend_type = "MULTIPLY"          # multiplikativ: Korn proportional zur Helligkeit
        mix.inputs[0].default_value = 1.0
        L.new(img, mix.inputs[6])
        L.new(g.outputs[0], mix.inputs[7])
        img = mix.outputs[2]

    L.new(img, out.inputs[0])
    sc.compositing_node_group = ng
    sc.render.use_compositing = True


def _set(node, names, value):
    for n in names:
        if n in node.inputs:
            node.inputs[n].default_value = value
            return
        if hasattr(node, n.lower()):
            setattr(node, n.lower(), value)
            return
