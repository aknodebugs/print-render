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
import numpy as np
from mathutils import Matrix, Vector

from . import arrange as arr
from . import blender_build as bb
from .blender_materials import apply_finish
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


def _render_animation(sc, cam, out_file: Path, n: int, fps: int, res, quality: str,
                      samples: int | None, log) -> None:
    """Die fertig animierte Szene als MP4 (oder Einzelbilder für die Studio-Vorschau) rendern."""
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
    apply_finish(objs, mood.get("finish"))
    rig = build_mood(_video_mood(mood), lo, hi)
    rig.rotation_euler = (0, 0, math.radians(start_azimuth))
    from . import assets
    assets.rotate_world(math.radians(start_azimuth))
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

    _render_animation(sc, cam, out_file, n, fps, res, quality, samples, log)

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


def _video_mood(mood: dict) -> dict:
    """MP4 kennt keine Transparenz: Freisteller-Weiss im Video als weisse Hohlkehle bauen."""
    if (mood.get("environment") or {}).get("type") != "white":
        return mood
    return dict(mood, environment={"type": "cyclorama", "colour": "#FFFFFF", "roughness": 0.7,
                                   "behind": 1.3, "radius": 3.0, "height": 9.0, "width": 16.0, "front": 10.0})


SWAY_DEG = 25.0      # Schwenk zu jeder Seite bei der Kamerafahrt aus einer eigenen Ansicht
SWAY_MIN = 8.0       # mindestens so weit, auch wenn das Teil dabei an den Bildrand kommt


def sway_limits(points: np.ndarray, target, cam_pos, cam_rot, lens_mm: float, aspect: float,
                shift_y: float, sway: float) -> tuple[float, float]:
    """Wie weit die Kamera je Seite schwenken darf (Grad), ohne dass das Teil weiter aus dem Bild
    rutscht als im ersten Bild. Der Abstand bleibt fest (kein Zoom).
    cam_rot: 3x3, Spalten = rechts, oben, hinten der Kamera."""
    target, cam_pos, cam_rot = np.asarray(target), np.asarray(cam_pos), np.asarray(cam_rot)
    tan_w = 18.0 / lens_mm if aspect >= 1 else 18.0 / lens_mm * aspect
    tan_h = tan_w / aspect
    sy = shift_y * 36.0 / lens_mm

    def extent(deg):                      # Ausdehnung im Bild: links, rechts, unten, oben
        a = math.radians(deg)
        m = np.array(((math.cos(a), -math.sin(a), 0), (math.sin(a), math.cos(a), 0), (0, 0, 1)))
        q = (points - (target + m @ (cam_pos - target))) @ (m @ cam_rot)
        depth = np.maximum(-q[:, 2], 1e-6)
        x, y = q[:, 0] / depth, q[:, 1] / depth - sy
        return np.array((-x.min(), x.max(), -y.min(), y.max()))

    bound = np.maximum(np.array((tan_w, tan_w, tan_h, tan_h)), extent(0.0)) * 1.005
    out = []
    for sign in (1.0, -1.0):
        ok = 0.0
        for deg in np.arange(1.0, sway + 0.5, 1.0):
            if (extent(sign * deg) > bound).any():
                break
            ok = float(deg)
        out.append(max(ok, min(SWAY_MIN, sway)))
    return out[0], out[1]


def sway_angle(t: float, right: float, left: float) -> float:
    """Gleichmäßige Schwingung zwischen +right und -left, die bei t=0 und t=1 genau bei 0 ist."""
    mid, amp = (right - left) / 2, (right + left) / 2
    phase = math.asin(-mid / amp) if amp > 0 else 0.0
    return mid + amp * math.sin(2 * math.pi * t + phase)


def render_view_video(objs, mood: dict, cv: dict, fmt: str, quality: str, out_file: Path,
                      seconds: float = 12.0, fps: int = 30, sway: float = SWAY_DEG,
                      samples: int | None = None, log=print) -> Path | None:
    """Kamerafahrt aus einer eigenen Ansicht: Bild 1 ist genau die gewählte Perspektive (wie das
    Standbild), von dort schwenkt die Kamera zur einen Seite, zur anderen und zurück (nahtlose Schleife).
    Reicht das Bild auf einer Seite nicht, schwenkt sie dort weniger weit.
    Teil, Raum und Licht stehen still."""
    from .custom import Yaw
    from .moods import View
    from .scene import aim_rig, film_mm, pan_camera, set_dof, view_camera

    sc = bpy.context.scene
    parts = arr.prepare(objs)
    if not arr.apply(cv["layout"], parts, log=log):
        log(f"Anordnung '{cv['layout']}' passt nicht zu diesem Teil – kein Video")
        return None
    res = video_resolution(fmt, quality)
    aspect = res[0] / res[1]
    with Yaw(objs, cv["yaw"]):
        visible = [o for o in objs if not o.hide_render]
        lo, hi = bb.world_bbox(visible)
        target = (lo + hi) / 2
        rig = build_mood(_video_mood(mood), lo, hi, visible)
        view = View(cv["name"], cv["name"], cv["azimuth"], cv["elevation"])
        film = film_mm(mood, aspect)
        cam = view_camera(view, visible, lo, hi, mood["lens_mm"], aspect, None,
                          mood.get("frame_margin", 1.2) * cv["zoom"], mood.get("frame_shift", 0.0), film)
        aim_rig(rig, cam.location - target)
        pan_camera(cam, target, cv.get("pan_x", 0.0), cv.get("pan_y", 0.0), aspect, sensor=film)
        cam.data.shift_y = mood.get("frame_shift", 0.0) * res[1] / max(res)

        # Schärfe muss im ganzen Schwenk reichen: kleinste nötige Öffnung an Start und Umkehrpunkten
        start, rot = cam.location.copy(), cam.rotation_euler.copy()
        stops = []
        pts = []
        for ob in visible:
            if ob.type != "MESH" or not len(ob.data.vertices):
                continue
            co = np.empty(len(ob.data.vertices) * 3, np.float32)
            ob.data.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)[:: max(1, len(ob.data.vertices) // 20000)].astype(np.float64)
            m = np.array(ob.matrix_world)
            pts.append(co @ m[:3, :3].T + m[:3, 3])
        axes = np.array(rot.to_matrix())
        right, left = sway_limits(np.concatenate(pts), target, start, axes, cam.data.lens * 36.0 / film, aspect,
                                  cam.data.shift_y, sway)
        log(f"Schwenk: {right:.0f}° / {left:.0f}°")
        for deg in (right, -left, 0.0):
            m = Matrix.Rotation(math.radians(deg), 4, "Z")
            cam.location = target + m @ (start - target)
            set_dof(cam, lo, hi, mood, res[0])
            stops.append(cam.data.dof.aperture_fstop)
        cam.location, cam.rotation_euler = start, rot
        if cam.data.dof.use_dof:
            cam.data.dof.aperture_fstop = max(stops)

        pivot = bpy.data.objects.new("orbit_pivot", None)
        sc.collection.objects.link(pivot)
        pivot.location = target
        cam.parent = pivot
        cam.matrix_parent_inverse = Matrix.Translation(-target)
        n = max(2, round(seconds * fps))
        sc.frame_start, sc.frame_end = 1, n
        for k in range(n + 1):
            pivot.rotation_euler = (0, 0, math.radians(sway_angle(k / n, right, left)))
            pivot.keyframe_insert("rotation_euler", index=2, frame=k + 1)
        sc.frame_set(1)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        _render_animation(sc, cam, out_file, n, fps, res, quality, samples, log)

        if hasattr(sc.render.image_settings, "media_type"):
            sc.render.image_settings.media_type = "IMAGE"
        sc.render.image_settings.file_format = "PNG"
        sc.frame_set(1)
        clear_rig(rig)
        for ob in (cam, pivot):
            bpy.data.objects.remove(ob, do_unlink=True)
    arr.reset(parts)
    return out_file
