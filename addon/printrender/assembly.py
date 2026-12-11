"""Baugruppen aus STEP: zerlegen, jedes Druckteil einzeln slicen, Einbaulage zurückrechnen.

Ablauf (reines Python + numpy, läuft ausserhalb von Blender):

1. ``split_step``: OpenCASCADE schreibt ein STL je Körper in Konstruktionslage + ``manifest.json``.
   Schrauben, Muttern, Einschmelzmuttern, Dummies usw. werden als ``hardware`` erkannt und nicht gedruckt.
2. ``slice_assembly``: jedes Druckteil wird in die beste Drucklage gelegt (``print_orientation``)
   und geslict, mehrere Teile parallel.
3. ``registration``: Bambu behält beim Laden die Reihenfolge der Eckpunkte. Aus Konstruktions-STL
   und dem Netz in der erzeugten 3MF (mit Bauplatten-Transformation) ergibt sich die starre
   Transformation Druckplatte -> Einbaulage (Kabsch). So steht jedes gedruckte Teil im
   zusammengebauten Zustand exakt an seinem Platz.

Ergebnis: ``assembly.json`` mit allen Teilen, ihren ``*.gcode.3mf`` und 4x4-Matrizen (mm).
"""
from __future__ import annotations

import json
import re
import struct
import subprocess
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import numpy as np

from .slicer import SliceError, SliceSettings, ocp_python, slice_model

TOOL = Path(__file__).resolve().parents[2] / "tools" / "step_to_stl.py"


def split_step(src: Path, out_dir: Path, log=print) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    t = time.perf_counter()
    r = subprocess.run([ocp_python(), "-I", str(TOOL), str(src), str(out_dir), "--split"],
                       capture_output=True, text=True, errors="replace")
    man = out_dir / "manifest.json"
    if r.returncode != 0 or not man.is_file():
        raise SliceError(f"STEP-Zerlegung fehlgeschlagen: {(r.stderr or r.stdout).strip()[-400:]}")
    m = json.loads(man.read_text(encoding="utf-8"))
    n_print = sum(p["kind"] == "print" for p in m["parts"])
    log(f"STEP zerlegt: {n_print} Druckteil(e), {len(m['parts']) - n_print} Kaufteil(e) "
        f"({time.perf_counter() - t:.1f} s)")
    return m


def count_print_parts(src: Path, work: Path, log=print) -> dict:
    return split_step(src, work, log)


# --------------------------------------------------------------------------- Registrierung

def read_stl(path: Path) -> np.ndarray:
    """Eckpunkte (3 je Dreieck) eines binären STL."""
    d = path.read_bytes()
    n = struct.unpack("<I", d[80:84])[0]
    a = np.frombuffer(d[84:84 + n * 50], dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]))
    return a["v"].reshape(-1, 3).astype(np.float64)


def _ordered_unique(v: np.ndarray, limit: int) -> np.ndarray:
    _, idx = np.unique(v, axis=0, return_index=True)
    return v[np.sort(idx)[:limit]]


def _matrix_3mf(s: str | None) -> np.ndarray:
    """3MF-Transformation (12 Zahlen, Zeilenvektor-Konvention) -> 4x4 für Spaltenvektoren."""
    m = np.eye(4)
    if s:
        a = np.array([float(x) for x in s.split()]).reshape(4, 3)
        m[:3, :3] = a[:3].T
        m[:3, 3] = a[3]
    return m


def mesh_on_plate(gcode_3mf: Path, limit: int) -> np.ndarray:
    """Erste Eckpunkte des Teilnetzes in Druckplatten-Koordinaten (mm), Reihenfolge wie geladen."""
    with zipfile.ZipFile(gcode_3mf) as z:
        root = z.read("3D/3dmodel.model").decode("utf-8", "replace")
        item = re.search(r'<item [^>]*objectid="(\d+)"[^>]*?(?:transform="([^"]+)")?', root)
        comp = re.search(r'<component [^>]*?p:path="([^"]+)"[^>]*?transform="([^"]+)"', root)
        if not item:
            raise SliceError("3MF ohne Bauteil")
        item_t = re.search(r'<item [^>]*transform="([^"]+)"', root)
        m = _matrix_3mf(item_t.group(1) if item_t else None)
        if comp:
            m = m @ _matrix_3mf(comp.group(2))
            obj = z.read(comp.group(1).lstrip("/")).decode("utf-8", "replace")
        else:
            obj = root
    pts = []
    for mm in re.finditer(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"', obj):
        pts.append((float(mm.group(1)), float(mm.group(2)), float(mm.group(3))))
        if len(pts) >= limit:
            break
    v = np.asarray(pts)
    return v @ m[:3, :3].T + m[:3, 3]


def plate_model_mesh(gcode_3mf: Path) -> tuple[np.ndarray, np.ndarray]:
    """Ganzes Modellnetz (alle druckbaren Bauteile) in Druckplatten-Koordinaten (mm): (verts, faces).
    Glatte Form aus der 3MF – für die Studio-Vorschau statt der Druckbahnen."""
    vs, fs, off = [], [], 0
    with zipfile.ZipFile(gcode_3mf) as z:
        root = z.read("3D/3dmodel.model").decode("utf-8", "replace")
        objs = {m.group(1): m.group(2) for m in
                re.finditer(r'<object id="(\d+)"[^>]*>(.*?)</object>', root, re.S)}

        def mesh(text):
            v = np.array([(float(a), float(b), float(c)) for a, b, c in
                          re.findall(r'<vertex x="([^"]+)" y="([^"]+)" z="([^"]+)"', text)]).reshape(-1, 3)
            f = np.array([(int(a), int(b), int(c)) for a, b, c in
                          re.findall(r'<triangle v1="(\d+)" v2="(\d+)" v3="(\d+)"', text)]).reshape(-1, 3)
            return v, f

        def add(text, m):
            nonlocal off
            v, f = mesh(text)
            if len(v) and len(f):
                vs.append(v @ m[:3, :3].T + m[:3, 3])
                fs.append(f + off)
                off += len(v)

        for it in re.finditer(r'<item [^>]*>', root):
            tag = it.group(0)
            if 'printable="0"' in tag:
                continue
            oid = re.search(r'objectid="(\d+)"', tag).group(1)
            t = re.search(r'transform="([^"]+)"', tag)
            m_item = _matrix_3mf(t.group(1) if t else None)
            body = objs.get(oid, "")
            comps = list(re.finditer(r'<component [^>]*>', body))
            if not comps:
                add(body, m_item)
            for c in comps:
                ct = c.group(0)
                path = re.search(r'p:path="([^"]+)"', ct)
                cid = re.search(r'objectid="(\d+)"', ct).group(1)
                tt = re.search(r'transform="([^"]+)"', ct)
                m = m_item @ _matrix_3mf(tt.group(1) if tt else None)
                if path:
                    sub = z.read(path.group(1).lstrip("/")).decode("utf-8", "replace")
                    so = re.search(rf'<object id="{cid}"[^>]*>(.*?)</object>', sub, re.S)
                    add(so.group(1) if so else sub, m)
                else:
                    add(objs.get(cid, ""), m)
    if not vs:
        raise SliceError("3MF ohne Modellnetz")
    return np.concatenate(vs), np.concatenate(fs)


def kabsch(src: np.ndarray, dst: np.ndarray) -> tuple[np.ndarray, float]:
    """Starre Transformation (4x4) mit dst ≈ R·src + t; Rückgabe (Matrix, max. Abweichung mm)."""
    cs, cd = src.mean(0), dst.mean(0)
    h = (src - cs).T @ (dst - cd)
    u, _, vt = np.linalg.svd(h)
    d = np.sign(np.linalg.det(vt.T @ u.T))
    r = vt.T @ np.diag([1, 1, d]) @ u.T
    t = cd - r @ cs
    m = np.eye(4)
    m[:3, :3], m[:3, 3] = r, t
    err = float(np.abs(src @ r.T + t - dst).max())
    return m, err


def registration(stl: Path, gcode_3mf: Path, n: int = 4000) -> np.ndarray:
    """Matrix Druckplatte -> Einbaulage (mm)."""
    a = _ordered_unique(read_stl(stl), n)
    b = mesh_on_plate(gcode_3mf, len(a))
    k = min(len(a), len(b))
    m, err = kabsch(a[:k], b[:k])
    if err > 0.05:
        raise SliceError(f"Einbaulage von {stl.stem} nicht bestimmbar (Abweichung {err:.3f} mm)")
    return np.linalg.inv(m)


# --------------------------------------------------------------------------- Hinlegen

def lay_flat_rotation(tri: np.ndarray, top: int = 40) -> np.ndarray:
    """Drehung (3x3), die das Teil auf seine grösste ebene Auflagefläche legt ("Auf Fläche legen")."""
    t = tri.reshape(-1, 3, 3)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = np.linalg.norm(n, axis=1) / 2
    ok = area > 1e-9
    n, area, t = n[ok] / (2 * area[ok, None]), area[ok], t[ok]
    keys = np.round(n * 200).astype(np.int32)
    uniq, inv = np.unique(keys, axis=0, return_inverse=True)
    inv = inv.ravel()
    sums = np.bincount(inv, weights=area)
    pts = t.reshape(-1, 3)
    best, best_area = np.array([0.0, 0.0, -1.0]), -1.0
    for g in np.argsort(-sums)[:top]:
        d = uniq[g] / np.linalg.norm(uniq[g])          # Flächennormale zeigt nach unten = Auflage
        h = pts @ d
        plane = h.max()
        sel = (inv == g) & (np.abs(t.reshape(-1, 3, 3) @ d - plane).max(axis=1) < 0.05)
        a = area[sel].sum()
        if a > best_area:
            best, best_area = d, a
    # best -> (0, 0, -1)
    z = np.array([0.0, 0.0, -1.0])
    v = np.cross(best, z)
    c = float(best @ z)
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx / (1 + c)


ORIENT_VERSION = 3       # bei Änderung der Bewertung: Cache ungültig, neu slicen
PRINT_MIN_TIP_DEG = 10.0  # so sicher muss ein Teil auf der Platte stehen (ohne Stützen umfallend = nie)


def _rot_down(d: np.ndarray) -> np.ndarray:
    """Drehung, die Richtung d nach (0, 0, -1) bringt."""
    d = d / np.linalg.norm(d)
    z = np.array([0.0, 0.0, -1.0])
    v = np.cross(d, z)
    c = float(d @ z)
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    vx = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + vx + vx @ vx / (1 + c)


def orientation_score(tri: np.ndarray, R: np.ndarray, overhang_deg: float = 45.0) -> dict:
    """Bewertung einer Drucklage: Auflage (mm²), Überhang mit Stützbedarf (mm²), Höhe (mm)."""
    t = (tri.reshape(-1, 3) @ R.T).reshape(-1, 3, 3)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    a = np.linalg.norm(n, axis=1) / 2
    ok = a > 1e-9
    t, n, a = t[ok], n[ok] / (2 * a[ok, None]), a[ok]
    zmin = t[..., 2].min()
    low = t[..., 2].max(axis=1) < zmin + 0.05
    contact = float(a[(n[:, 2] < -0.99) & low].sum())
    over = float(a[(n[:, 2] < -np.cos(np.radians(overhang_deg))) & ~low].sum())
    h = float(t[..., 2].max() - zmin)
    # Steht das Teil von selbst? Schwerpunkt (dünnwandig: Masse ~ Fläche) über der Auflage.
    # Schmale Streifen oder einzelne Pads (z. B. Fasen der Zähne einer Schiene) tragen nicht.
    from .rest import tip_angle
    com = (t.mean(axis=1) * a[:, None]).sum(axis=0) / max(a.sum(), 1e-12)
    tip = tip_angle(t.reshape(-1, 3), com, 0.05)
    return {"contact": contact, "overhang": over, "height": h, "tip": tip,
            "cost": over - 0.25 * contact + 2.0 * h}


def _stable(sc: dict) -> bool:
    return sc["tip"] >= PRINT_MIN_TIP_DEG


def _scored_candidates(tri: np.ndarray, top: int = 24):
    """[(score, R, d)], Index 0 = Lage aus dem CAD; Gesamtfläche."""
    t = tri.reshape(-1, 3, 3)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = np.linalg.norm(n, axis=1) / 2
    ok = area > 1e-9
    n, area = n[ok] / (2 * area[ok, None]), area[ok]
    keys = np.round(n * 200).astype(np.int32)
    uniq, inv = np.unique(keys, axis=0, return_inverse=True)
    sums = np.bincount(inv.ravel(), weights=area)
    cands = [np.array(d, float) for d in ((0, 0, -1), (0, 0, 1), (1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))]
    cands += [uniq[g] / np.linalg.norm(uniq[g]) for g in np.argsort(-sums)[:top]]
    scored = [(orientation_score(tri, _rot_down(d)), _rot_down(d), d) for d in cands]
    return scored, float(area.sum())


def print_orientation(tri: np.ndarray, top: int = 24) -> tuple[np.ndarray, dict]:
    """Drucklage wie ein erfahrener Drucker sie wählt: so wenig Stützmaterial wie möglich, satte
    Auflage auf der Platte, nicht unnötig hoch. Kandidaten: die Lage aus dem CAD, die sechs
    Achsrichtungen und die grössten ebenen Flächen. Ist die CAD-Lage (fast) gleich gut, bleibt sie –
    Konstrukteure legen Druckteile meist schon richtig hin. Nur Lagen, in denen das Teil von selbst
    sicher auf der Platte steht – kein Balancieren auf Kanten oder kleinen Pads."""
    scored, total = _scored_candidates(tri, top)
    cad = scored[0]
    pool = [s for s in scored if _stable(s[0])] or scored
    best = min(pool, key=lambda x: x[0]["cost"])
    if (_stable(cad[0]) or not _stable(best[0])) and cad[0]["cost"] <= best[0]["cost"] + 0.03 * total:
        best = cad
    return best[1], best[0]


def orientation_candidates(tri: np.ndarray, n: int = 6) -> list[dict]:
    """Sinnvolle Druckrichtungen zur Auswahl, beste zuerst; "auto" = die automatische Wahl."""
    scored, _ = _scored_candidates(tri)
    R_auto, _ = print_orientation(tri)
    out, seen = [], []
    for sc, R, d in sorted(scored, key=lambda x: (not _stable(x[0]), x[0]["cost"])):
        d = d / np.linalg.norm(d)
        if any(float(d @ e) > 0.995 for e in seen):
            continue
        seen.append(d)
        out.append({"rot": R.round(9).tolist(), "overhang_cm2": round(sc["overhang"] / 100, 1),
                    "contact_cm2": round(sc["contact"] / 100, 1), "height_mm": round(sc["height"], 1),
                    "auto": bool(np.allclose(R, R_auto, atol=1e-6)),
                    "cad": bool(np.allclose(d, scored[0][2] / np.linalg.norm(scored[0][2]), atol=1e-6))})
    if not any(c["auto"] for c in out):              # automatische Wahl immer anbieten
        sc = orientation_score(tri, R_auto)
        out.insert(0, {"rot": R_auto.round(9).tolist(), "overhang_cm2": round(sc["overhang"] / 100, 1),
                       "contact_cm2": round(sc["contact"] / 100, 1), "height_mm": round(sc["height"], 1),
                       "auto": True, "cad": False})
    auto = [c for c in out if c["auto"]]
    rest = [c for c in out if not c["auto"]]
    return (auto + rest)[:n]


def oriented_copy(stl: Path, dst: Path, log=print, R=None) -> Path:
    """STL in der gewählten Drucklage (R: vom Nutzer gewählt, sonst automatisch), mittig auf der
    Platte (Eckpunkt-Reihenfolge bleibt)."""
    v = read_stl(stl)
    if R is None:
        R, sc = print_orientation(v)
    else:
        R = np.asarray(R, float)
        sc = orientation_score(v, R)
        log("Drucklage vom Nutzer gewählt")
    w = v @ R.T
    lo, hi = w.min(0), w.max(0)
    w += np.array([128 - (lo[0] + hi[0]) / 2, 128 - (lo[1] + hi[1]) / 2, -lo[2]])
    write_stl(dst, w)
    log(f"Drucklage: Überhang {sc['overhang'] / 100:.0f} cm², Auflage {sc['contact'] / 100:.0f} cm², "
        f"Höhe {sc['height']:.0f} mm")
    return dst


def write_stl(path: Path, tri: np.ndarray):
    t = tri.reshape(-1, 3, 3).astype(np.float32)
    n = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-12)
    rec = np.zeros(len(t), dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]))
    rec["n"], rec["v"] = n, t.reshape(-1, 9)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"print-render".ljust(80, b" ") + struct.pack("<I", len(t)) + rec.tobytes())


def laid_flat_copy(stl: Path, dst: Path) -> Path:
    v = read_stl(stl)
    r = lay_flat_rotation(v)
    w = v @ r.T
    lo, hi = w.min(0), w.max(0)
    w += np.array([128 - (lo[0] + hi[0]) / 2, 128 - (lo[1] + hi[1]) / 2, -lo[2]])
    write_stl(dst, w)
    return dst


# --------------------------------------------------------------------------- Ablauf

def slice_assembly(src: Path, s: SliceSettings, out_dir: Path, log=print, workers: int = 3,
                   manifest: dict | None = None, settings_key: str | None = None,
                   rots: dict | None = None) -> Path:
    """STEP-Baugruppe zerlegen und slicen; Rückgabe: Pfad der ``assembly.json``."""
    parts_dir = out_dir / "parts"
    m = manifest or split_step(src, parts_dir, log)
    printed = [p for p in m["parts"] if p["kind"] == "print"]

    def one(p):
        stl = parts_dir / p["file"]
        plog = lambda msg: log(f"  [{p['name']}] {msg}")       # noqa: E731
        dst = out_dir / "parts" / p["name"]
        R = (rots or {}).get(p["name"], (rots or {}).get("*") if len(printed) == 1 else None)
        if s.orient or R is not None:
            # eigene Drucklage (Bambus --orient legt z. B. offene Kästen auf die Seite) oder vom Nutzer gewählt
            src_stl = oriented_copy(stl, parts_dir / f"{p['name']}__druck.stl", log=plog, R=R)
        else:
            src_stl = stl
        g = slice_model(src_stl, replace(s, orient=False), dst, log=plog)
        if g.name != f"{p['name']}.gcode.3mf":
            g = g.replace(dst / f"{p['name']}.gcode.3mf")
        return p, g, registration(stl, g)

    entries = []
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for p, g, mat in ex.map(one, printed):
            entries.append({"name": p["name"], "kind": "print", "gcode_3mf": str(g.relative_to(out_dir)),
                            "plate_to_assembly": mat.round(9).tolist()})
    for p in m["parts"]:
        if p["kind"] != "print":
            entries.append({"name": p["name"], "kind": p["kind"],
                            "stl": str((parts_dir / p["file"]).relative_to(out_dir))})
    out = out_dir / "assembly.json"
    out.write_text(json.dumps({"name": Path(src).stem, "source": str(src), "settings": settings_key or repr(s),
                              "parts": entries}, indent=1,
                              ensure_ascii=False), encoding="utf-8")
    log(f"Baugruppe fertig: {len(printed)} Druckteil(e) -> {out}")
    return out
