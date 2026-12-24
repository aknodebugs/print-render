"""Stabile Auflage starrer Körper auf dem Tisch (reines numpy, ohne Blender)."""
from __future__ import annotations

import numpy as np


def _cross2(a, b) -> float:
    return float(a[0] * b[1] - a[1] * b[0])


def _hull2d(xy: np.ndarray) -> np.ndarray:
    """Konvexe Hülle in 2D (Monotone Chain), gegen den Uhrzeigersinn."""
    pts = np.unique(np.round(xy, 7), axis=0)
    if len(pts) < 3:
        return pts

    def half(ps):
        h = []
        for q in ps:
            while len(h) >= 2 and _cross2(h[-1] - h[-2], q - h[-2]) <= 0:
                h.pop()
            h.append(q)
        return h
    lower, upper = half(pts), half(pts[::-1])
    return np.array(lower[:-1] + upper[:-1])


def _inside_margin(poly: np.ndarray, q: np.ndarray) -> float:
    """Kleinster Abstand von q zu den Kanten des (ccw) Polygons, negativ wenn ausserhalb."""
    if len(poly) < 3:
        return -1.0
    d = np.inf
    for a, b in zip(poly, np.roll(poly, -1, axis=0)):
        e = b - a
        ln = np.linalg.norm(e)
        if ln < 1e-12:
            continue
        d = min(d, _cross2(e, q - a) / ln)
    return d


def _rot_to(n: np.ndarray, target=np.array([0.0, 0.0, -1.0])) -> np.ndarray:
    """Kleinste Drehung, die Richtung n auf target dreht (3x3)."""
    n = n / np.linalg.norm(n)
    v = np.cross(n, target)
    c = float(np.dot(n, target))
    if np.linalg.norm(v) < 1e-9:
        return np.eye(3) if c > 0 else np.diag([1.0, -1.0, -1.0])
    k = np.array([[0, -v[2], v[1]], [v[2], 0, -v[0]], [-v[1], v[0], 0]])
    return np.eye(3) + k + k @ k * (1.0 / (1.0 + c))


def _poly_area(poly: np.ndarray) -> float:
    if len(poly) < 3:
        return 0.0
    x, y = poly[:, 0], poly[:, 1]
    return 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))


def stable_rest(pts: np.ndarray, normals: np.ndarray, com: np.ndarray | None = None,
                tol: float = 0.0006, margin_rel: float = 0.04, min_tip_deg: float = 20.0,
                verbose: bool = False) -> np.ndarray:
    """Drehung (3x3), mit der ein starrer Körper (Punktwolke) auf dem Tisch stabil liegt.

    Wie man ein Teil auf die Werkbank legt: sicher stehend (Kippwinkel = Winkel, um den man es
    neigen muss, bis es umfällt, mindestens min_tip_deg), bevorzugt die Lage mit dem grössten
    Kippwinkel; nah an der Einbaulage gibt einen kleinen Bonus. Balancieren auf einem Rohrende o. ä.
    scheidet so aus. normals: Kandidaten-
    Richtungen (Aussennormalen der konvexen Hülle)."""
    com = pts.mean(axis=0) if com is None else com
    size = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
    # gedruckte Oberflächen sind durch die Bahnen leicht wellig -> die Hülle zerfällt in viele
    # minimal verkippte Facetten. Was innerhalb ~0,5 % der Teilgrösse liegt, liegt mit auf.
    tol = max(tol, 0.005 * size)
    best, best_key = np.eye(3), None
    fb, fb_tip = None, -1.0          # Rückfall: sicherste Lage, falls keine min_tip_deg schafft
    seen = []
    # Ausgangslage immer zuerst prüfen: die Hülle einer welligen Unterseite hat evtl. nur schräge Facetten
    for n in [np.array([0.0, 0.0, -1.0]), *normals]:
        n = n / np.linalg.norm(n)
        if any(np.dot(n, m) > 0.9998 for m in seen):
            continue
        R = _rot_to(n)
        q = pts @ R.T
        zmin = q[:, 2].min()
        sup = q[q[:, 2] <= zmin + tol][:, :2]
        poly = _hull2d(sup)
        c = (com @ R.T)[:2]
        mrg = _inside_margin(poly, c)
        if mrg < margin_rel * size * 0.25:
            continue
        # erst eine brauchbare Lage sperrt ihre Nachbarn – eine leicht schräge Facette, die nur auf einer
        # Kante aufliegt, würde sonst die flache Lage daneben verhindern (Teil stünde hochkant)
        seen.append(n)
        tilt = float(np.dot(n, [0.0, 0.0, -1.0]))     # 1 = keine Drehung nötig
        h = float((com @ R.T)[2] - zmin)
        tip = float(np.degrees(np.arctan2(mrg, max(h, 1e-6))))
        # flächig aufliegen (Seite der Box) statt auf Kante + Rohrende: Auflagefläche zählt
        area = _poly_area(poly) / (size * size)
        key = (tip + 8.0 * tilt + 150.0 * area, mrg)
        if verbose:
            print(f"  Lage n={np.round(n, 2)} Kipp {tip:5.1f}° Drehung {np.degrees(np.arccos(np.clip(tilt, -1, 1))):5.1f}° "
                  f"Auflage {area * 100:5.2f} % -> {key[0]:.1f}")
        if tip > fb_tip:
            fb, fb_tip = R, tip
        if tip < min_tip_deg:
            continue

        if best_key is None or key > best_key:
            best, best_key = R, key
    if best_key is None and fb is not None:
        return fb
    return best


def tip_angle(pts: np.ndarray, com: np.ndarray, tol: float = 0.0006) -> float:
    """Kippwinkel (Grad) in der aktuellen Lage: um wie viel man das Teil neigen muss, bis der
    Schwerpunkt über die Auflagekante wandert. Negativ = fällt sofort um (balanciert)."""
    size = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
    tol = max(tol, 0.005 * size)
    zmin = pts[:, 2].min()
    poly = _hull2d(pts[pts[:, 2] <= zmin + tol][:, :2])
    mrg = _inside_margin(poly, com[:2])
    if mrg <= 0:
        return -90.0
    return float(np.degrees(np.arctan2(mrg, max(float(com[2] - zmin), 1e-6))))
