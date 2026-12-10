"""Realistische Anordnung der Teile auf dem Tisch per Starrkörper-Physik (bpy).

Jedes Teil bekommt eine Kollisionshülle (konvexe Hülle aus einer Stichprobe seiner Vertices).
Eine Anordnung legt die Startlage fest (gekippt, kopfüber, an ein anderes Teil gelehnt,
obendrauf gelegt); dann fallen die Teile und kommen von selbst zur Ruhe. Nichts schwebt,
nichts steckt im Tisch. Die echte Druckgeometrie übernimmt am Ende die Lage ihrer Hülle.

Bullet rechnet ungern mit Objekten im cm-Bereich -> simuliert wird 10-fach vergrössert.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import bmesh
import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector

from .rest import stable_rest, tip_angle

SIM_SCALE = 10.0
SIM_FRAMES = 160
DEBUG = False
LAYOUTS = ("upright", "stable", "lean", "stacked", "beside", "lying", "flipped", "assembled", "exploded")
ASSEMBLY_LAYOUTS = ("assembled", "exploded")
EXPLODE_SEED = 5          # Anordnung "auseinandergebaut": andere Zahl = andere Reihenfolge, Drehung, Abstände


@dataclass
class Part:
    ob: bpy.types.Object          # echte Druckgeometrie
    base: Matrix                  # Ausgangslage (wie auf der Druckplatte)
    hull: np.ndarray              # Hüllpunkte (m), relativ zum Hüllschwerpunkt, Ausgangsorientierung
    centre: Vector                # Hüllschwerpunkt in Weltkoordinaten (m), Ausgangslage
    volume: float
    asm: Matrix | None = None     # Weltmatrix im zusammengebauten Zustand (Baugruppe)
    hardware: bool = False        # Kaufteil (Schraube, Mutter …): nur zusammengebaut sichtbar


def _world_coords(ob) -> np.ndarray:
    n = len(ob.data.vertices)
    co = np.empty(n * 3, np.float32)
    ob.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(np.float64)
    m = np.array(ob.matrix_world)
    return co @ m[:3, :3].T + m[:3, 3]


def _hull_points(co: np.ndarray, n_sample=6000, seed=1) -> np.ndarray:
    """Konvexe Hülle (Punkte) aus Stichprobe + Extrempunkten in 26 Richtungen."""
    rng = np.random.default_rng(seed)
    idx = rng.choice(len(co), min(n_sample, len(co)), replace=False)
    dirs = np.array([(x, y, z) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1)
                     if (x, y, z) != (0, 0, 0)], float)
    ext = np.argmax(co @ dirs.T, axis=0)
    pts = co[np.unique(np.concatenate([idx, ext]))]
    bm = bmesh.new()
    for p in pts:
        bm.verts.new(p)
    res = bmesh.ops.convex_hull(bm, input=list(bm.verts))
    drop = {g for g in res["geom_interior"] + res["geom_unused"] if isinstance(g, bmesh.types.BMVert)}
    bmesh.ops.delete(bm, geom=list(drop), context="VERTS")
    out = np.array([v.co[:] for v in bm.verts])
    bm.free()
    return out


def prepare(objs) -> list[Part]:
    """Teile vom gemeinsamen Empty lösen (Weltlage bleibt) und Hüllen berechnen."""
    parts = []
    for ob in objs:
        if ob.type != "MESH" or len(ob.data.vertices) == 0:
            continue
        mw = ob.matrix_world.copy()
        ob.parent = None
        ob.matrix_world = mw
        hull = _hull_points(_world_coords(ob))
        c = hull.mean(axis=0)
        ext = hull.max(axis=0) - hull.min(axis=0)
        asm = ob.get("pr_asm")
        asm = Matrix([list(asm[i * 4:i * 4 + 4]) for i in range(4)]) if asm is not None else None
        parts.append(Part(ob, mw, hull - c, Vector(c), float(np.prod(np.maximum(ext, 1e-4))),
                          asm, bool(ob.get("pr_hardware", False))))
    parts.sort(key=lambda p: -p.volume)            # Hauptteil zuerst
    return parts


def reset(parts: list[Part]):
    for p in parts:
        p.ob.matrix_world = p.base
        if p.hardware:
            p.ob.hide_render = True
    bpy.context.view_layer.update()


# --------------------------------------------------------------------------- Startlagen

@dataclass
class Pose:
    rot: Matrix                   # 3x3 Drehung um den Hüllschwerpunkt
    loc: Vector                   # Lage des Hüllschwerpunkts (m)


def _rotated(p: Part, rot: Matrix) -> np.ndarray:
    return p.hull @ np.array(rot).T


def _on_floor(p: Part, rot: Matrix, xy, lift=0.0005) -> Pose:
    pts = _rotated(p, rot)
    return Pose(rot, Vector((xy[0], xy[1], -pts[:, 2].min() + lift)))


def _row(parts: list[Part], rots: list[Matrix], gap_rel=0.25) -> list[Pose]:
    """Teile nebeneinander entlang X (mittig um 0), jedes mit eigener Drehung, auf dem Boden."""
    exts = [(_rotated(p, r)[:, 0].min(), _rotated(p, r)[:, 0].max()) for p, r in zip(parts, rots)]
    widths = [b - a for a, b in exts]
    gap = gap_rel * float(np.mean(widths))
    total = sum(widths) + gap * (len(parts) - 1)
    x = -total / 2
    poses = []
    for p, r, (a, b) in zip(parts, rots, exts):
        poses.append(_on_floor(p, r, (x - a, 0.0)))
        x += (b - a) + gap
    return poses


_I = Matrix.Identity(3)
_FLIP = Euler((math.pi, 0, 0)).to_matrix()
_SIDE = Euler((math.pi / 2, 0, 0)).to_matrix()


def start_poses(layout: str, parts: list[Part], seed=3) -> list[Pose] | None:
    """Startlagen vor dem Fallenlassen; None = Anordnung passt nicht (z. B. nur ein Teil)."""
    rng = np.random.default_rng(seed)
    n = len(parts)
    if layout == "upright":
        return None                                   # Druckplatten-Lage, keine Physik nötig
    if layout == "flipped":
        return _row(parts, [_FLIP @ Euler((0, 0, rng.uniform(-0.3, 0.3))).to_matrix() for _ in parts])
    if layout == "lying":
        return _row(parts, [_SIDE @ Euler((0, 0, 0.4)).to_matrix()] + [_I] * (n - 1))
    if n < 2:
        return None
    main, sec, rest = parts[0], parts[1], parts[2:]
    if layout == "beside":
        # Nebenteil liegt kopfüber (zeigt die andere Seite) dicht neben dem Hauptteil
        return _row([main, sec] + rest, [_I, _FLIP @ Euler((0, 0, 0.5)).to_matrix()] + [_I] * len(rest),
                    gap_rel=0.08)
    if layout == "lean":
        # Nebenteil fast senkrecht stellen, oben zum Hauptteil hin gekippt -> kippt dagegen
        base = _row([main] + rest, [_I] * (1 + len(rest)))
        m_pose = base[0]
        m_pts = _rotated(main, _I) + np.array(m_pose.loc)
        tilt = Euler((0, math.radians(72), math.radians(rng.uniform(-8, 8)))).to_matrix()
        s_pts = _rotated(sec, tilt)
        x = m_pts[:, 0].max() - s_pts[:, 0].min() + 0.0015
        pose = _on_floor(sec, tilt, (x, m_pose.loc.y), lift=0.001)
        return [m_pose, pose] + base[1:]
    if layout == "stacked":
        base = _row([main] + rest, [_I] * (1 + len(rest)))
        m_pose = base[0]
        top = (_rotated(main, _I) + np.array(m_pose.loc))[:, 2].max()
        rot = Euler((math.radians(rng.uniform(-3, 3)), math.radians(rng.uniform(-3, 3)),
                     rng.uniform(0, math.tau))).to_matrix()
        s_pts = _rotated(sec, rot)
        r_main = float(np.ptp(main.hull[:, 0])) / 2
        off = Vector((r_main * 0.06, -r_main * 0.04, 0))
        pose = Pose(rot, Vector((m_pose.loc.x, m_pose.loc.y, top - s_pts[:, 2].min() + 0.001)) + off)
        return [m_pose, pose] + base[1:]
    raise ValueError(f"Anordnung '{layout}' unbekannt ({', '.join(LAYOUTS)})")


# --------------------------------------------------------------------------- Physik

def _proxy(p: Part, pose: Pose) -> bpy.types.Object:
    me = bpy.data.meshes.new("pr_hull")
    bm = bmesh.new()
    for q in p.hull * SIM_SCALE:
        bm.verts.new(q)
    bmesh.ops.convex_hull(bm, input=list(bm.verts))
    bm.to_mesh(me)
    bm.free()
    ob = bpy.data.objects.new("pr_hull", me)
    bpy.context.scene.collection.objects.link(ob)
    ob.matrix_world = Matrix.Translation(pose.loc * SIM_SCALE) @ pose.rot.to_4x4()
    return ob


def _rb_add(ob, kind):
    with bpy.context.temp_override(object=ob, active_object=ob, selected_objects=[ob],
                                   selected_editable_objects=[ob]):
        bpy.ops.rigidbody.object_add(type=kind)


def simulate(parts: list[Part], poses: list[Pose], frames=SIM_FRAMES) -> list[Pose]:
    sc = bpy.context.scene
    if sc.rigidbody_world is None:
        with bpy.context.temp_override(scene=sc):
            bpy.ops.rigidbody.world_add()
    rbw = sc.rigidbody_world
    rbw.enabled = True
    rbw.substeps_per_frame = 30
    rbw.solver_iterations = 30
    rbw.point_cache.frame_start = 1
    rbw.point_cache.frame_end = frames

    # Boden als Fläche (Kollisionsform MESH): eine BOX wäre um den Objektursprung zentriert
    floor_me = bpy.data.meshes.new("pr_floor")
    s = 50.0
    floor_me.from_pydata([(-s, -s, 0), (s, -s, 0), (s, s, 0), (-s, s, 0)], [], [(0, 1, 2, 3)])
    floor = bpy.data.objects.new("pr_floor", floor_me)
    sc.collection.objects.link(floor)
    _rb_add(floor, "PASSIVE")
    floor.rigid_body.collision_shape = "MESH"
    floor.rigid_body.use_margin = True
    floor.rigid_body.collision_margin = 0.0002 * SIM_SCALE
    floor.rigid_body.friction = 0.9

    proxies = []
    for p, pose in zip(parts, poses):
        ob = _proxy(p, pose)
        _rb_add(ob, "ACTIVE")
        rb = ob.rigid_body
        rb.collision_shape = "CONVEX_HULL"
        rb.use_margin = True
        rb.collision_margin = 0.0002 * SIM_SCALE
        rb.friction = 0.9
        rb.restitution = 0.0
        rb.linear_damping = 0.35
        rb.angular_damping = 0.7
        rb.mass = max(p.volume * 1200 * SIM_SCALE ** 3, 0.05)
        proxies.append(ob)

    sc.frame_set(1)
    for f in range(1, frames + 1):
        sc.frame_set(f)
    dg = bpy.context.evaluated_depsgraph_get()
    if DEBUG:
        for ob, pose in zip(proxies, poses):
            print("  SIM", ob.name, tuple(round(v, 4) for v in pose.loc * SIM_SCALE), "->",
                  tuple(round(v, 4) for v in ob.evaluated_get(dg).matrix_world.translation))
    out = []
    for ob in proxies:
        m = ob.evaluated_get(dg).matrix_world.copy()
        loc, rot, _ = m.decompose()
        out.append(Pose(rot.to_matrix(), loc / SIM_SCALE))

    for ob in proxies + [floor]:
        me = ob.data
        bpy.data.objects.remove(ob, do_unlink=True)
        bpy.data.meshes.remove(me)
    with bpy.context.temp_override(scene=sc):
        bpy.ops.rigidbody.world_remove()
    sc.frame_set(1)
    return out


def _grid(parts: list[Part], rots: list[Matrix], gap_rel=0.18, row_factor=1.5) -> list[Pose]:
    """Teile in Reihen nebeneinander auf dem Tisch (grösste vorne links), mittig um den Ursprung."""
    boxes = []
    for p, r in zip(parts, rots):
        pts = _rotated(p, r)
        boxes.append((pts[:, 0].min(), pts[:, 0].max(), pts[:, 1].min(), pts[:, 1].max()))
    sizes = [max(b[1] - b[0], b[3] - b[2]) for b in boxes]
    gap = gap_rel * float(np.mean(sizes))
    area = sum((b[1] - b[0] + gap) * (b[3] - b[2] + gap) for b in boxes)
    row_w = max(max(b[1] - b[0] for b in boxes), math.sqrt(area) * row_factor)
    placed, x, y, row_d = [], 0.0, 0.0, 0.0
    for p, r, b in zip(parts, rots, boxes):
        w, d = b[1] - b[0], b[3] - b[2]
        if x > 0 and x + w > row_w:
            x, y, row_d = 0.0, y + row_d + gap, 0.0
        placed.append((p, r, x - b[0], y - b[2]))
        x += w + gap
        row_d = max(row_d, d)
    xs = [pl[2] + bb[1] for pl, bb in zip(placed, boxes)]
    cx = max(xs) / 2
    cy = (y + row_d) / 2
    return [_on_floor(p, r, (px - cx, py - cy)) for p, r, px, py in placed]


def _hull_normals(pts: np.ndarray) -> np.ndarray:
    bm = bmesh.new()
    for v in pts:
        bm.verts.new(v)
    bmesh.ops.convex_hull(bm, input=bm.verts[:])
    for f in [f for f in bm.faces]:
        f.normal_update()
    centre = pts.mean(axis=0)
    out = []
    for f in bm.faces:
        n = np.array(f.normal)
        if np.dot(n, np.array(f.calc_center_median()) - centre) < 0:
            n = -n
        out.append(n)
    bm.free()
    out.append(np.array([0.0, 0.0, -1.0]))
    return np.array(out)


def _centre_of_mass(parts: list[Part], key: str = "asm") -> np.ndarray | None:
    """Schwerpunkt der Baugruppe in Einbaulage, flächengewichtet über alle Flächen (gedruckte
    Teile sind dünnwandig: Masse ~ Oberfläche). Das Mittel der Hüllpunkte wäre falsch – die
    Hülle hat dort viele Punkte, wo Rundungen sind (Rohre), nicht wo die Masse ist."""
    tot, acc = 0.0, np.zeros(3)
    for p in parts:
        me = p.ob.data
        n = len(me.polygons)
        if n == 0:
            continue
        area = np.empty(n); cen = np.empty(n * 3)
        me.polygons.foreach_get("area", area)
        me.polygons.foreach_get("center", cen)
        cen = cen.reshape(-1, 3)
        m = np.array(getattr(p, key))
        w = cen @ m[:3, :3].T + m[:3, 3]
        sc = abs(np.linalg.det(m[:3, :3])) ** (2 / 3)
        acc += (w * area[:, None]).sum(axis=0) * sc
        tot += area.sum() * sc
    return acc / tot if tot > 0 else None


def stable_rot(p: Part) -> Matrix:
    """Drehung (um den Hüllschwerpunkt, ausgehend von der Drucklage), mit der das Teil sicher auf
    dem Tisch liegt – so, wie man es hinlegen würde. Ist die Drucklage schon stabil: keine Drehung."""
    pts = p.hull + np.array(p.centre)
    R = stable_rest(pts, _hull_normals(pts), com=_centre_of_mass([p], key="base"))
    return Matrix(R.tolist())


def print_pose_stable(parts: list[Part]) -> bool:
    """True, wenn alle gedruckten Teile schon in der Drucklage sicher stehen."""
    return all(stable_rot(p)[2][2] > 0.999 for p in parts if not p.hardware)


def _assembled(parts: list[Part]):
    """Alle Teile (inkl. Kaufteile) in Einbaulage zueinander. Die Baugruppe liegt mittig und
    physikalisch stabil auf dem Tisch: Kippt sie in Einbaulage (z. B. nur ein Rohr berührt den
    Tisch), legt sie sich auf die nächste stabile Fläche – sie schwebt nie."""
    pts = []
    for p in parts:
        m = np.array(p.asm) @ np.linalg.inv(np.array(p.base))
        h = p.hull + np.array(p.centre)
        pts.append(h @ m[:3, :3].T + m[:3, 3])
    pts = np.concatenate(pts)
    com = _centre_of_mass(parts)
    R = stable_rest(pts, _hull_normals(pts), com=com)
    print(f"Baugruppe liegt: Kippung {np.degrees(np.arccos(np.clip(R[2, 2], -1, 1))):.0f}° aus der Einbaulage "
          f"({len(pts)} Hüllpunkte)")
    q = pts @ R.T
    lo, hi = q.min(axis=0), q.max(axis=0)
    rot = Matrix([list(r) + [0.0] for r in R.tolist()] + [[0.0, 0.0, 0.0, 1.0]])
    shift = Matrix.Translation(Vector((-(lo[0] + hi[0]) / 2, -(lo[1] + hi[1]) / 2, -lo[2] + 0.0003)))
    for p in parts:
        p.ob.matrix_world = shift @ rot @ p.asm
        p.ob.hide_render = False


MIN_TIP_DEG = 8.0          # so weit muss man ein liegendes Teil neigen können, bevor es umfällt


def _current_com(p: Part) -> np.ndarray:
    """Flächengewichteter Schwerpunkt in der aktuellen Weltlage (dünnwandig gedruckt: Masse ~ Fläche)."""
    me = p.ob.data
    n = len(me.polygons)
    area = np.empty(n); cen = np.empty(n * 3)
    me.polygons.foreach_get("area", area)
    me.polygons.foreach_get("center", cen)
    m = np.array(p.ob.matrix_world)
    w = cen.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
    return (w * area[:, None]).sum(axis=0) / max(area.sum(), 1e-12)


def _current_hull(p: Part) -> np.ndarray:
    m = np.array(p.ob.matrix_world @ p.base.inverted())
    pts = p.hull + np.array(p.centre)
    return pts @ m[:3, :3].T + m[:3, 3]


def physically_stable(parts: list[Part], layout: str, log=print) -> bool:
    """Liegt jedes Teil, das auf dem Tisch steht, so, dass es in Wirklichkeit auch so bliebe?
    Teile, die an einem anderen lehnen oder darauf liegen (lean/stacked), stützt das andere Teil."""
    printed = [p for p in parts if not p.hardware and not p.ob.hide_render]
    check = printed[:1] if layout in ("lean", "stacked") else printed
    for p in check:
        pts = _current_hull(p)
        if pts[:, 2].min() > 0.0015:
            continue                                   # liegt auf einem anderen Teil
        tip = tip_angle(pts, _current_com(p))
        if tip < MIN_TIP_DEG:
            log(f"  {layout}: {p.ob.name} würde so umfallen (Kippwinkel {tip:.0f}°) – Anordnung übersprungen")
            return False
    return True


def apply(layout: str, parts: list[Part], log=print) -> bool:
    """Anordnung herstellen. False, wenn sie für diese Teile nicht passt oder ein Teil so in
    Wirklichkeit nicht liegen bliebe (z. B. hochkant gedruckt, nur mit Stützen stehend)."""
    ok = _apply(layout, parts, log)
    if ok and layout != "assembled" and not physically_stable(parts, layout, log):
        reset(parts)
        return False
    return ok


def _apply(layout: str, parts: list[Part], log=print) -> bool:
    reset(parts)
    is_asm = any(p.asm is not None for p in parts)
    if is_asm != (layout in ASSEMBLY_LAYOUTS):
        return False              # Baugruppe: nur zusammengebaut/auseinandergebaut; Einzelteil: der Rest
    printed = [p for p in parts if not p.hardware]
    if layout == "assembled":
        _assembled(parts)
        bpy.context.view_layer.update()
        return True
    if layout == "exploded":
        if len(printed) < 2:
            return False
        # jedes Teil liegt sicher (wie hingelegt, nicht unbedingt wie gedruckt), leicht verdreht
        rng = np.random.default_rng(EXPLODE_SEED)
        if EXPLODE_SEED == 5:                    # Standard wie bisher: grösste zuerst, kaum verdreht
            spin, gap, row = 0.35, 0.18, 1.5
        else:                                    # Variante: andere Reihenfolge, frei gedreht, lockerer verteilt
            printed = [printed[i] for i in rng.permutation(len(printed))]
            spin, gap, row = math.pi, float(rng.uniform(0.12, 0.45)), float(rng.uniform(0.9, 2.4))
        rots = [Euler((0, 0, rng.uniform(-spin, spin))).to_matrix() @ stable_rot(p) for p in printed]
        poses = _grid(printed, rots, gap_rel=gap, row_factor=row)
        final = simulate(printed, poses)
        for p, start, pose in zip(printed, poses, final):
            if pose.loc.z < -0.002 or not all(math.isfinite(v) for v in pose.loc):
                pose = start
            p.ob.matrix_world = (Matrix.Translation(pose.loc) @ pose.rot.to_4x4()
                                 @ Matrix.Translation(-p.centre) @ p.base)
        bpy.context.view_layer.update()
        return True
    if layout == "stable":
        # wie man das Teil hinlegen würde: kein Balancieren auf Kanten (wichtig fürs Video)
        rots = [stable_rot(p) for p in printed]
        tilt = math.degrees(math.acos(max(-1.0, min(1.0, rots[0][2][2]))))
        log(f"  stabil hingelegt: {'wie gedruckt' if tilt < 2 else f'{tilt:.0f}° aus der Drucklage gekippt'}")
        if len(printed) == 1:
            final = [_on_floor(printed[0], rots[0], (0.0, 0.0), lift=0.0003)]
        else:
            poses = _row(printed, rots)
            final = simulate(printed, poses)
            final = [s if (f.loc.z < -0.002 or not all(math.isfinite(v) for v in f.loc)) else f
                     for s, f in zip(poses, final)]
        for p, pose in zip(printed, final):
            p.ob.matrix_world = (Matrix.Translation(pose.loc) @ pose.rot.to_4x4()
                                 @ Matrix.Translation(-p.centre) @ p.base)
        bpy.context.view_layer.update()
        return True
    poses = start_poses(layout, parts)
    if poses is None:
        if layout == "upright":
            return True
        return False
    final = simulate(parts, poses)
    for p, start, pose in zip(parts, poses, final):
        if pose.loc.z < -0.002 or not all(math.isfinite(v) for v in pose.loc):
            log(f"  Physik unplausibel für {p.ob.name}, nehme Startlage")
            pose = start
        # Ausgangslage -> Hülle im Ursprung -> neue Lage
        p.ob.matrix_world = (Matrix.Translation(pose.loc) @ pose.rot.to_4x4()
                             @ Matrix.Translation(-p.centre) @ p.base)
    bpy.context.view_layer.update()
    return True
