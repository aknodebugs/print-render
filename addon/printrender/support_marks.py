"""Spuren von entferntem Support (numpy, ohne bpy).

Echte Unterseiten über Support sind nie sauber: Die erste Schicht über dem Support-Interface hängt
zwischen den Interface-Linien leicht durch, die Oberfläche ist matt, rau und zeigt den Abdruck der
Interface-Linien; hier und da bleiben abgebrochene Stückchen Interface-Linie kleben. Unter
Support, der auf dem Teil stand, bleiben raue Fußabdrücke.

Ablauf:
  SupportMap(res.support)        Höhenkarte der Support-Oberkante / -Unterkante (0,1-mm-Raster)
  m.contact(V)                   Kontaktwert 0…1 je Vertex (für Verformung und Material)
  m.remnants(paths)              kurze Reststücke als ToolPaths (wie Interface-Linien)
"""
from __future__ import annotations

import numpy as np

CELL = 0.1          # mm Rasterweite
DILATE = 0.15       # mm: Lücken zwischen Interface-Linien schliessen (die ganze Fläche hatte Kontakt);
                    # klein genug, dass Seitenwände neben dem Support (xy-Abstand ~0,35 mm) frei bleiben
GAP_TOP = (-0.08, 0.30, 0.45)   # Vertex-Höhe über Support-Oberkante: voll … Rand … aus
GAP_BOT = (-0.08, 0.20, 0.35)   # unter Support-Unterkante (Support stand auf dem Teil)
DROOP = 0.07        # mm, max. Durchhängen der ersten Schicht über Support
ROUGH_Z = 0.025     # mm, unruhige Unterseite
REMNANT_FRACTION = 0.035   # Anteil der Interface-Linienlänge, der als Rest kleben bleibt


def _stamp(segs: np.ndarray, value: np.ndarray, x0, y0, nx, ny, reduce):
    """Liniensegmente mit ihrer Breite ins Raster stempeln (max/min von value)."""
    p0, p1, w = segs[:, 0:2], segs[:, 2:4], segs[:, 5]
    d = p1 - p0
    L = np.linalg.norm(d, axis=1)
    n_along = np.maximum(1, np.ceil(L / (CELL * 0.7)).astype(int)) + 1
    idx = np.repeat(np.arange(len(segs)), n_along)
    t = np.concatenate([np.linspace(0, 1, n) for n in n_along]) if len(segs) else np.zeros(0)
    pts = p0[idx] + d[idx] * t[:, None]
    nrm = np.stack([-d[:, 1], d[:, 0]], 1) / np.maximum(L, 1e-9)[:, None]
    out_x, out_y, out_v = [], [], []
    for f in np.linspace(-0.5, 0.5, 5):
        q = pts + nrm[idx] * (w[idx] * f)[:, None]
        out_x.append(q[:, 0])
        out_y.append(q[:, 1])
        out_v.append(value[idx])
    qx, qy, v = np.concatenate(out_x), np.concatenate(out_y), np.concatenate(out_v)
    ix = np.clip(((qx - x0) / CELL).astype(int), 0, nx - 1)
    iy = np.clip(((qy - y0) / CELL).astype(int), 0, ny - 1)
    grid = np.full((ny, nx), -np.inf if reduce is np.maximum else np.inf)
    reduce.at(grid, (iy, ix), v)
    return grid


def _dilate(g: np.ndarray, r: int, reduce) -> np.ndarray:
    out = g.copy()
    for axis in (0, 1):
        src = out.copy()
        for s in range(1, r + 1):
            for sh in (s, -s):
                out = reduce(out, np.roll(src, sh, axis=axis))
    return out


def _ramp(gap, lo, mid, hi):
    w = np.where(gap < lo, 0.0, 1.0)
    return w * np.clip((hi - gap) / (hi - mid), 0.0, 1.0)


class SupportMap:
    def __init__(self, support: list, offset_xy=(0.0, 0.0)):
        self.ok = bool(support)
        if not self.ok:
            return
        s = np.asarray(support, dtype=np.float64)        # x0 y0 x1 y1 z w h iface
        s[:, [0, 2]] -= offset_xy[0]
        s[:, [1, 3]] -= offset_xy[1]
        self.segs = s
        pad = 2.0
        self.x0 = min(s[:, 0].min(), s[:, 2].min()) - pad
        self.y0 = min(s[:, 1].min(), s[:, 3].min()) - pad
        self.nx = int((max(s[:, 0].max(), s[:, 2].max()) + pad - self.x0) / CELL) + 1
        self.ny = int((max(s[:, 1].max(), s[:, 3].max()) + pad - self.y0) / CELL) + 1
        r = max(1, round(DILATE / CELL))
        self.top = _dilate(_stamp(s, s[:, 4], self.x0, self.y0, self.nx, self.ny, np.maximum), r, np.maximum)
        self.bot = _dilate(_stamp(s, s[:, 4] - s[:, 6], self.x0, self.y0, self.nx, self.ny, np.minimum), r,
                           np.minimum)
        # oberste Interface-Linien (für Reststücke): Segment liegt auf der lokalen Oberkante
        self.iface_top = s[(s[:, 7] > 0) & (s[:, 4] >= self._lookup(self.top, (s[:, 0] + s[:, 2]) / 2,
                                                                       (s[:, 1] + s[:, 3]) / 2) - 1e-3)]

    def _cells(self, x, y):
        ix = ((x - self.x0) / CELL).astype(int)
        iy = ((y - self.y0) / CELL).astype(int)
        inside = (ix >= 0) & (ix < self.nx) & (iy >= 0) & (iy < self.ny)
        return np.clip(ix, 0, self.nx - 1), np.clip(iy, 0, self.ny - 1), inside

    def _lookup(self, grid, x, y):
        ix, iy, inside = self._cells(x, y)
        return np.where(inside, grid[iy, ix], np.nan)

    def contact(self, V: np.ndarray, down=None, up=None) -> np.ndarray:
        """V: (..., 3) mm -> Kontakt 0…1 gleicher Form ohne letzte Achse.
        down/up: Gewicht je Vertex, wie sehr er nach unten/oben zeigt (Unterseite der Bahn liegt
        auf dem Interface, Oberseite trägt Support, der auf dem Teil stand)."""
        if not self.ok:
            return np.zeros(V.shape[:-1], np.float32)
        flat = V.reshape(-1, 3)
        top = self._lookup(self.top, flat[:, 0], flat[:, 1])
        bot = self._lookup(self.bot, flat[:, 0], flat[:, 1])
        with np.errstate(invalid="ignore"):
            c_top = np.nan_to_num(_ramp(flat[:, 2] - top, *GAP_TOP))
            c_bot = np.nan_to_num(_ramp(bot - flat[:, 2], *GAP_BOT)) * 0.7
        if down is not None:
            c_top = c_top * np.broadcast_to(down, V.shape[:-1]).reshape(-1)
        if up is not None:
            c_bot = c_bot * np.broadcast_to(up, V.shape[:-1]).reshape(-1)
        return np.maximum(c_top, c_bot).reshape(V.shape[:-1]).astype(np.float32)

    def deform(self, V: np.ndarray, contact: np.ndarray, seed=11):
        """Erste Schicht über Support: leicht durchgehangen und unruhig (in place)."""
        if not self.ok or not contact.any():
            return
        rng = np.random.default_rng(seed)
        flat = V.reshape(-1, 3)
        c = contact.reshape(-1)
        sel = c > 0
        x, y = flat[sel, 0], flat[sel, 1]
        # weiche Welle (Durchhängen zwischen Interface-Linien) + feines Rauschen
        wave = 0.5 + 0.5 * np.sin(x * 2.9 + np.sin(y * 1.7) * 2.0) * np.sin(y * 3.3 + np.sin(x * 1.3) * 2.0)
        flat[sel, 2] -= c[sel] * (DROOP * wave + ROUGH_Z * rng.random(sel.sum()))

    def remnants(self, part_paths, tool: int, seed=5):
        """Abgebrochene Interface-Stückchen, die am Teil kleben geblieben sind."""
        from .gcode import ToolPath
        if not self.ok or len(self.iface_top) == 0:
            return []
        # nur dort, wo das Teil wirklich auf dem Interface lag
        lay_z = {}
        for p in part_paths:
            pts = np.asarray(p.points)
            bottom = pts[:, 2] - p.height
            top = self._lookup(self.top, pts[:, 0], pts[:, 1])
            with np.errstate(invalid="ignore"):
                hit = np.abs(bottom - top - 0.2) < 0.17
            for x, y, b in zip(pts[hit, 0], pts[hit, 1], bottom[hit]):
                lay_z[(round(x / 1.0), round(y / 1.0))] = (b, p.layer)
        if not lay_z:
            return []
        rng = np.random.default_rng(seed)
        s = self.iface_top
        L = np.hypot(s[:, 2] - s[:, 0], s[:, 3] - s[:, 1])
        n_want = int(L.sum() * REMNANT_FRACTION / 1.3)
        if n_want == 0:
            return []
        pick = rng.choice(len(s), size=min(n_want * 3, len(s) * 4), p=L / L.sum())
        out = []
        for i in pick:
            x0, y0, x1, y1, z, w, h, _ = s[i]
            t = rng.random()
            cx, cy = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            key = (round(cx / 1.0), round(cy / 1.0))
            if key not in lay_z:
                continue
            d = np.array([x1 - x0, y1 - y0])
            d /= max(np.linalg.norm(d), 1e-9)
            half = rng.uniform(0.25, 1.2)
            zb, layer = lay_z[key]
            zt = zb + rng.uniform(0.0, 0.03)          # Oberkante klebt an der Teilunterseite
            hh = h * rng.uniform(0.5, 1.0)                    # abgebrochen: oft nur ein Teil der Höhe
            ww = w * rng.uniform(0.6, 1.0)
            n = 4
            pts = [(cx + d[0] * half * u, cy + d[1] * half * u, zt) for u in np.linspace(-1, 1, n)]
            out.append(ToolPath("Support interface", tool, None, layer, hh, pts,
                                [ww * (0.75 + 0.25 * np.sin(np.pi * k / (n - 1))) for k in range(n)]))
            if len(out) >= n_want:
                break
        return out
