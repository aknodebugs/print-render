"""Eigene Ansichten: Lage + Drehung des Teils auf dem Tisch + Kamerawinkel, im Studio frei gewählt.

Das Teil schwebt nie frei: die Lage ist immer eine physikalisch berechnete Anordnung (arrange.py),
der Nutzer dreht es nur um die Hochachse und bewegt die Kamera (immer über der Tischplatte).

Format einer eigenen Ansicht (JSON):
  {"name": "eigene_1", "layout": "upright", "yaw": 30, "azimuth": -35, "elevation": 20, "zoom": 1.0}
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np

ELEV_MIN, ELEV_MAX = 2.0, 85.0      # Kamera nie unter die Tischkante, nie exakt senkrecht
ZOOM_MIN, ZOOM_MAX = 0.12, 4.0
PREVIEW_MAX_TRIS = 2_000_000           # bis hierhin das volle Netz zeigen
PREVIEW_CELLS = 520.0                # Vorschau-Netz: Zellgröße = Teilgröße / Wert (feiner = weniger Treppen)
PAN_MAX = 4.0                        # Kamera seitlich/hoch verschieben: in Bildbreiten/-höhen (auf Teilmitte)


def sanitize(v: dict, i: int = 1) -> dict:
    """Eingaben begrenzen (realistische Kamera, gültiger Dateiname)."""
    name = re.sub(r"[^a-z0-9_]+", "_", str(v.get("name") or f"eigene_{i}").lower()).strip("_") or f"eigene_{i}"
    return {
        "name": name,
        "layout": str(v.get("layout", "upright")),
        "yaw": float(v.get("yaw", 0.0)) % 360.0,
        "azimuth": ((float(v.get("azimuth", -35.0)) + 180.0) % 360.0) - 180.0,
        "elevation": min(ELEV_MAX, max(ELEV_MIN, float(v.get("elevation", 20.0)))),
        "zoom": min(ZOOM_MAX, max(ZOOM_MIN, float(v.get("zoom", 1.0)))),
        "pan_x": min(PAN_MAX, max(-PAN_MAX, float(v.get("pan_x", 0.0)))),
        "pan_y": min(PAN_MAX, max(-PAN_MAX, float(v.get("pan_y", 0.0)))),
    }


def load(spec: str) -> list[dict]:
    """--custom-views: JSON-Datei oder JSON-Text (Liste oder einzelnes Objekt)."""
    p = Path(spec)
    data = json.loads(p.read_text(encoding="utf-8") if p.is_file() else spec)
    if isinstance(data, dict):
        data = [data]
    return [sanitize(v, i + 1) for i, v in enumerate(data)]


def cluster_decimate(verts: np.ndarray, faces: np.ndarray, cell: float) -> tuple[np.ndarray, np.ndarray]:
    """Netz vereinfachen: Punkte in Würfeln der Kantenlänge `cell` zusammenfassen.
    Reicht für die Vorschau im Studio (Form und Silhouette), ist schnell und braucht nur numpy."""
    key = np.floor(verts / cell).astype(np.int64)
    key -= key.min(axis=0)
    dims = key.max(axis=0) + 1
    lin = (key[:, 0] * dims[1] + key[:, 1]) * dims[2] + key[:, 2]
    uniq, inv = np.unique(lin, return_inverse=True)
    inv = inv.reshape(-1)
    cnt = np.bincount(inv, minlength=len(uniq)).astype(np.float64)
    nv = np.stack([np.bincount(inv, weights=verts[:, k], minlength=len(uniq)) for k in range(3)], 1) / cnt[:, None]
    f = inv[faces]
    ok = (f[:, 0] != f[:, 1]) & (f[:, 1] != f[:, 2]) & (f[:, 0] != f[:, 2])
    f = f[ok]
    f = np.unique(np.sort(f, axis=1), axis=0) if len(f) else f.reshape(0, 3)
    return nv.astype(np.float32), f.astype(np.int32)


# --------------------------------------------------------------------------- nur in Blender

_MODEL_CACHE: dict = {}


def _model_world(ob, done: set, log=print):
    """Modellnetz aus der 3MF in die Lage des Druckbahn-Objekts bringen (Vorschau).
    None: keine Modellform (Kaufteil, alte Szene, Form passt nicht) -> Bahnen nehmen.
    Leeres Netz: Modell dieser Datei steckt schon in einem anderen Objekt desselben Teils."""
    src = ob.get("pr_src3mf")
    if not src:
        return None
    if src in done:
        return np.zeros((0, 3)), np.zeros((0, 3), np.int64)
    try:
        if src not in _MODEL_CACHE:
            from .assembly import plate_model_mesh
            _MODEL_CACHE[src] = plate_model_mesh(Path(src))
        v_mm, f = _MODEL_CACHE[src]
    except Exception as e:                              # Vorschau darf nie scheitern
        log(f"Vorschau: Modellform nicht lesbar ({e}) – Druckbahnen werden gezeigt")
        return None
    off = np.array(list(ob.get("pr_offset_mm", (0, 0, 0))), np.float64)
    local = (v_mm - off) * 0.001
    # Sicherheitsprüfung: Modell muss auf den Bahnen liegen (Höhe und Mitte), sonst Bahnen zeigen
    tv, _ = _mesh_local(ob)
    lo_t, hi_t, lo_m, hi_m = tv.min(0), tv.max(0), local.min(0), local.max(0)
    tol = 0.003 + 0.03 * float(np.linalg.norm(hi_t - lo_t))
    if abs((hi_m[2] - lo_m[2]) - (hi_t[2] - lo_t[2])) > tol or             np.abs((lo_m + hi_m)[:2] / 2 - (lo_t + hi_t)[:2] / 2).max() > tol:
        log("Vorschau: Modellform passt nicht exakt auf die Druckbahnen – Druckbahnen werden gezeigt")
        return None
    done.add(src)
    m = np.array(ob.matrix_world)
    return local @ m[:3, :3].T + m[:3, 3], f


def _mesh_local(ob) -> tuple[np.ndarray, np.ndarray]:
    me = ob.data
    n = len(me.vertices)
    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    return co.reshape(-1, 3).astype(np.float64), None


def _mesh_world(ob) -> tuple[np.ndarray, np.ndarray]:
    me = ob.data
    me.calc_loop_triangles()
    n = len(me.vertices)
    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3).astype(np.float64)
    m = np.array(ob.matrix_world)
    co = co @ m[:3, :3].T + m[:3, 3]
    tri = np.empty(len(me.loop_triangles) * 3, np.int32)
    me.loop_triangles.foreach_get("vertices", tri)
    return co, tri.reshape(-1, 3)


def export_poses(objs, layouts: list[str], out_dir: Path, mood: dict, log=print) -> dict:
    """Jede passende Anordnung herstellen und als vereinfachtes Netz speichern (Studio-Vorschau)."""
    from . import arrange as arr
    from . import blender_build as bb
    from .moods import LAYOUT_LABELS
    from .progress import step

    out_dir.mkdir(parents=True, exist_ok=True)
    parts = arr.prepare(objs)
    meta = {"lens_mm": mood["lens_mm"], "frame_margin": mood.get("frame_margin", 1.2),
            "frame_shift": mood.get("frame_shift", 0.0),
            "real_camera": bool((mood.get("dof") or {}).get("real")), "layouts": []}
    for i, layout in enumerate(layouts):
        step(f"Lage {LAYOUT_LABELS.get(layout, layout)} berechnen (Physik)", 100 * i / max(len(layouts), 1))
        if not arr.apply(layout, parts, log=log):
            continue
        import bpy
        bpy.context.view_layer.update()      # matrix_world erst danach aktuell (sonst alte Lage)
        vis = [o for o in objs if not o.hide_render and o.type == "MESH"]
        vs, fs, off = [], [], 0
        done_src = set()
        for ob in vis:
            mv = _model_world(ob, done_src, log)       # glatte Modellform statt Druckbahnen
            v, f = mv if mv is not None else _mesh_world(ob)
            if len(v) == 0:
                continue
            vs.append(v)
            fs.append(f + off)
            off += len(v)
        v, f = np.concatenate(vs), np.concatenate(fs)
        lo, hi = bb.world_bbox(vis)
        size = max((hi - lo).length, 1e-3)
        if len(f) <= PREVIEW_MAX_TRIS:
            v2, f2 = v.astype(np.float32), f.astype(np.int32)      # unverändert: keine Treppen/Löcher
        else:
            v2, f2 = cluster_decimate(v, f, size / PREVIEW_CELLS)
        np.savez_compressed(out_dir / f"{layout}.npz", verts=v2, faces=f2)
        meta["layouts"].append({"key": layout, "label": LAYOUT_LABELS.get(layout, layout),
                                "lo": list(lo), "hi": list(hi), "tris": int(len(f2))})
        log(f"Lage {layout}: {len(f2):,} Dreiecke (aus {len(f):,})")
    arr.reset(parts)
    (out_dir / "poses.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    return meta


class Yaw:
    """Teile um die Hochachse durch ihre gemeinsame Mitte drehen (liegen danach genauso auf)."""

    def __init__(self, objs, deg: float):
        self.objs, self.deg = objs, deg

    def __enter__(self):
        import bpy
        from mathutils import Matrix

        from . import blender_build as bb
        self.saved = [o.matrix_world.copy() for o in self.objs]
        if abs(self.deg) > 1e-6:
            lo, hi = bb.world_bbox([o for o in self.objs if not o.hide_render])
            c = (lo + hi) / 2
            c.z = 0.0
            m = Matrix.Translation(c) @ Matrix.Rotation(math.radians(self.deg), 4, "Z") @ Matrix.Translation(-c)
            for o in self.objs:
                o.matrix_world = m @ o.matrix_world
            bpy.context.view_layer.update()
        return self

    def __exit__(self, *exc):
        import bpy
        for o, m in zip(self.objs, self.saved):
            o.matrix_world = m
        bpy.context.view_layer.update()
