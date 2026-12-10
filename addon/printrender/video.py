"""Turntable-/Orbit-Video (bpy): Kamera fährt einmal um das stehende Teil, nahtlos als Schleife.

Licht und Umgebung fahren mit der Kamera mit (wie beim Drehteller im Fotostudio): der
Hintergrund bleibt ruhig, Licht und Schatten bleiben stimmig, das Teil zeigt sich von allen Seiten.
Optional leichtes Heranfahren zur Mitte des Clips. Ausgabe: MP4 (H.264).
"""
from __future__ import annotations

import math
import os
import time
from pathlib import Path

import bpy
from mathutils import Vector

from . import arrange as arr
from . import blender_build as bb
from .moods import view_direction
from .scene import _corners, build_mood, clear_rig

VIDEO_QUALITY = {
    "preview": {"long_edge": 960, "samples": 64, "noise": 0.05},
    "final": {"long_edge": 3840, "samples": 512, "noise": 0.008},    # 4K; wenig Restrauschen gegen Flimmern
}


def _fast_preview(sc) -> None:
    """Video-Vorschau: nur Bewegung und Ausschnitt beurteilen – wenige Lichtsprünge,
    schnelles GPU-Entrauschen, keine Kaustik. Spart pro Frame den festen Aufwand."""
    c = sc.cycles
    c.adaptive_min_samples = 0
    c.max_bounces, c.diffuse_bounces, c.glossy_bounces = 4, 2, 2
    c.transmission_bounces, c.transparent_max_bounces, c.volume_bounces = 2, 4, 0
    c.caustics_reflective = c.caustics_refractive = False
    c.denoiser = "OPTIX"
    c.denoising_input_passes = "RGB_ALBEDO"
    c.denoising_prefilter = "FAST"
    if hasattr(c, "denoising_quality"):
        c.denoising_quality = "FAST"
    c.dicing_rate = 6.0              # Tisch-Relief grob unterteilen: in der Vorschau unsichtbar, spart Zeit
    sc.render.ffmpeg.ffmpeg_preset = "REALTIME"


def _steady_video(sc) -> None:
    """Gegen Flimmern: Jeder Frame wird einzeln entrauscht – was an Restrauschen bleibt, springt
    von Bild zu Bild. Deshalb mehr Mindest-Samples, keine Kaustik (Glanzpunkte durch den Lack, die
    je Frame woanders aufblitzen), stärker begrenzte Ausreisser und – wie bei einer echten Kamera mit
    180°-Verschluss (1/60 s bei 30 fps) – Bewegungsunschärfe, die feine Schichtlinien beim Schwenk
    glättet statt sie schimmern zu lassen."""
    c = sc.cycles
    c.adaptive_min_samples = max(c.adaptive_min_samples, 128)
    c.caustics_reflective = c.caustics_refractive = False
    c.sample_clamp_indirect = 6.0
    c.blur_glossy = 0.6
    c.use_animated_seed = False
    sc.render.use_motion_blur = True
    sc.render.motion_blur_shutter = 0.5


def video_resolution(fmt: str, quality: str) -> tuple[int, int]:
    from .moods import FORMATS
    w, h = FORMATS[fmt]
    edge = VIDEO_QUALITY[quality]["long_edge"]
    if w >= h:
        return edge, round(edge * h / w / 2) * 2
    return round(edge * w / h / 2) * 2, edge


def _orbit_distance(lo, hi, elevation, lens_mm, aspect, margin=1.2, steps=24) -> float:
    """Kameraabstand, bei dem das Teil aus jedem Winkel der Kreisbahn ganz ins Bild passt."""
    target = (lo + hi) / 2
    sensor = 36.0
    tan_w = sensor / 2 / lens_mm if aspect >= 1 else sensor / 2 / lens_mm * aspect
    tan_h = tan_w / aspect
    best = 0.0
    for i in range(steps):
        d = Vector(view_direction(360.0 * i / steps, elevation))
        fwd = -d
        right = fwd.cross(Vector((0, 0, 1))).normalized()
        up = right.cross(fwd).normalized()
        for c in _corners(lo, hi):
            rel = c - target
            x, y, z = rel.dot(right), rel.dot(up), rel.dot(d)
            best = max(best, z + abs(x) * margin / tan_w, z + abs(y) * margin / tan_h)
    return best


def _set_video_output(sc, path: Path, fps: int):
    im = sc.render.image_settings
    if hasattr(im, "media_type"):
        im.media_type = "VIDEO"
    im.file_format = "FFMPEG"
    ff = sc.render.ffmpeg
    ff.format = "MPEG4"
    ff.codec = "H264"
    ff.constant_rate_factor = "HIGH"
    ff.ffmpeg_preset = "GOOD"
    ff.gopsize = fps
    ff.audio_codec = "NONE"
    sc.render.fps = fps
    sc.render.filepath = str(path)


def render_turntable(objs, mood: dict, layout: str, fmt: str, quality: str, out_file: Path,
                     seconds: float = 12.0, fps: int = 30, elevation: float = 18.0,
                     push_in: float = 0.0, start_azimuth: float = -35.0, arc_deg: float = 80.0,
                     samples: int | None = None, log=print, distance_var: float = 0.0,
                     distances: str = "normal") -> Path | None:
    sc = bpy.context.scene
    parts = arr.prepare(objs)
    if not arr.apply(layout, parts, log=log):
        if layout == "flipped":
            log("Video: umgedreht liegt das Teil nicht stabil – kein zweites Video")
            return None
        # Baugruppe: zusammengebaut (liegt stabil); sonst sicher hingelegt
        alt = next((L for L in ("assembled", "stable") if L != layout and arr.apply(L, parts, log=log)), None)
        if alt is None:
            log(f"Anordnung '{layout}' passt nicht zu diesem Teil – kein Video")
            return None
        log(f"Video: Anordnung '{layout}' passt nicht, nehme '{alt}'")
        layout = alt
    lo, hi = bb.world_bbox(objs)
    target = (lo + hi) / 2
    res = video_resolution(fmt, quality)
    aspect = res[0] / res[1]
    lens = mood["lens_mm"]
    dist = _orbit_distance(lo, hi, elevation, lens, aspect)
    # Abstand: fest während des ganzen Videos (kein Zoom); je Video ein zufälliger Grundabstand
    # (reproduzierbar über den Dateinamen). Nur mit push_in > 0 fährt die Kamera heran.
    import zlib

    import numpy as np

    from .scene import DISTANCES
    rnd = 1 + distance_var * np.random.default_rng(zlib.crc32(out_file.name.encode("utf-8"))).uniform(-1, 1)
    far = DISTANCES["normal"] * rnd
    near = far * (1 - push_in)
    near, far = max(0.9, near), max(0.9, far)        # Teil bleibt immer ganz im Bild
    log(f"Video-Abstand: {far:.2f}× -> {near:.2f}× des Grundabstands")

    # Drehpunkt in der Teilmitte; Kamera und Umgebung hängen daran und drehen gemeinsam
    pivot = bpy.data.objects.new("orbit_pivot", None)
    sc.collection.objects.link(pivot)
    pivot.location = (target.x, target.y, 0.0)
    # Raum und Teil stehen still, nur die Kamera fährt (wie ein Kameramann um den Tisch).
    # Die Rückwand steht hinter der Mitte des Kamerabogens.
    rig = build_mood(mood, lo, hi)
    rig.rotation_euler = (0, 0, math.radians(start_azimuth))
    focus = bpy.data.objects.new("orbit_focus", None)
    sc.collection.objects.link(focus)
    focus.location = target

    d0 = Vector(view_direction(0.0, elevation))       # "vorne" im Rig (-Y)
    cam = bb.add_camera("cam_orbit", Vector((0, 0, 0)), Vector((0, 1, 0)), lens)
    cam.parent = pivot
    cam.data.sensor_fit = "HORIZONTAL" if aspect >= 1 else "VERTICAL"
    if aspect < 1:
        cam.data.sensor_height = 36.0
    dof = mood.get("dof")
    cam.data.dof.use_dof = bool(dof)
    if dof:
        # wie bei den Standbildern: Blende so, dass das ganze Teil scharf bleibt
        cam.data.dof.focus_object = focus
        r = (hi - lo).length / 2
        f = lens / 1000.0
        coc = 0.036 / max(res) * 1.0
        s_ = dist * near
        need = max(f * f * r / (coc * d * max(s_ - f, 1e-6)) for d in (s_ - r * 0.8, s_ + r * 0.8))
        cam.data.dof.aperture_fstop = float(min(22.0, max(dof.get("fstop", 5.6), need)))
    track = cam.constraints.new("TRACK_TO")
    track.target = focus
    track.track_axis = "TRACK_NEGATIVE_Z"
    track.up_axis = "UP_Y"

    n = max(2, round(seconds * fps))
    sc.frame_start, sc.frame_end = 1, n
    # Kamerabogen um das ruhende Teil, sanft anfahren und abbremsen (Bezier-Kurve)
    pivot.rotation_euler = (0, 0, math.radians(start_azimuth - arc_deg / 2))
    pivot.keyframe_insert("rotation_euler", index=2, frame=1)
    pivot.rotation_euler = (0, 0, math.radians(start_azimuth + arc_deg / 2))
    pivot.keyframe_insert("rotation_euler", index=2, frame=n)
    # Heranfahren: Abstand per Kosinus (Anfang/Ende gleich -> Schleife bleibt nahtlos)
    z_off = target.z
    for k in range(9):
        f = 1 + round(n * k / 8)
        s = far - (far - near) * 0.5 * (1 - math.cos(2 * math.pi * k / 8))
        cam.location = Vector((d0.x, d0.y, 0)) * dist * s + Vector((0, 0, z_off + d0.z * dist * s))
        cam.keyframe_insert("location", frame=f)
    for fc in _fcurves(pivot):
        for kp in fc.keyframe_points:
            kp.interpolation = "BEZIER"
            kp.handle_left_type = kp.handle_right_type = "AUTO_CLAMPED"

    bb.configure_cycles(samples or VIDEO_QUALITY[quality]["samples"], VIDEO_QUALITY[quality]["noise"])
    if quality == "preview":
        _fast_preview(sc)
    else:
        _steady_video(sc)
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.camera = cam
    out_file.parent.mkdir(parents=True, exist_ok=True)
    # erst unter Zwischennamen schreiben: ein abgebrochenes Video darf nicht als fertig gelten (--skip-existing)
    part = out_file.with_name(out_file.stem + ".teil.mp4")
    if part.exists():
        part.unlink()
    frames_dir = os.environ.get("PRINTRENDER_VIDEO_FRAMES")
    if frames_dir:
        # Vorschau fürs Studio: Einzelbilder statt MP4 – das Studio spielt sie schon während des Renderns ab
        im = sc.render.image_settings
        if hasattr(im, "media_type"):
            im.media_type = "IMAGE"
        im.file_format = "JPEG"
        im.quality = 88
        sc.render.fps = fps
        Path(frames_dir).mkdir(parents=True, exist_ok=True)
        sc.render.filepath = str(Path(frames_dir) / "f_")
    else:
        _set_video_output(sc, part, fps)
    t = time.perf_counter()
    from .progress import step
    step(f"Video rendern: {out_file.name} ({n} Frames)")
    log(f"Video {out_file.name}: {n} Frames, {res[0]}x{res[1]}, {sc.cycles.samples} Samples ...")
    from . import live
    target = live.enabled()
    if target:
        # kleinere Kacheln, damit die Vorschau jeden Frame Stück für Stück zeigt
        sc.cycles.use_auto_tile = True
        sc.cycles.tile_size = 512
        with live.Live(target, out_file.name, sc.cycles.samples, sc.view_settings.exposure, res) as L:
            L.frames = n

            def _frame(scene, *_):
                L.frame = scene.frame_current - scene.frame_start + 1
            bpy.app.handlers.frame_change_pre.append(_frame)
            try:
                bpy.ops.render.render(animation=True)
            finally:
                bpy.app.handlers.frame_change_pre.remove(_frame)
    else:
        bpy.ops.render.render(animation=True)
    if not frames_dir:
        os.replace(part, out_file)
    log(f"Video {out_file.name} fertig ({time.perf_counter() - t:.0f} s)")

    # aufräumen
    if hasattr(sc.render.image_settings, "media_type"):
        sc.render.image_settings.media_type = "IMAGE"
    sc.render.image_settings.file_format = "PNG"
    sc.frame_set(1)
    clear_rig(rig)
    for ob in (cam, focus, pivot):
        bpy.data.objects.remove(ob, do_unlink=True)
    arr.reset(parts)
    return out_file


def _fcurves(ob):
    """F-Curves eines Objekts (Blender 5: Animation in Layern/Slots, ältere: action.fcurves)."""
    ad = ob.animation_data
    if not ad or not ad.action:
        return []
    act = ad.action
    if hasattr(act, "fcurves") and len(getattr(act, "fcurves", [])):
        return list(act.fcurves)
    out = []
    for layer in getattr(act, "layers", []):
        for strip in layer.strips:
            for bag in getattr(strip, "channelbags", []):
                out.extend(bag.fcurves)
    return out
