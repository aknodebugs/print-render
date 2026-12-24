"""Druckbahnen -> Mesh-Daten (numpy, ohne bpy).

Jede Bahn wird mit einem abgerundeten Querschnitt ("Stadion": flache Ober-/Unterseite,
halbrunde Flanken) aus Linienbreite x Schichthöhe entlanggezogen. Die Düsenhöhe Z ist die
Oberkante der Schicht; der Querschnitt reicht von Z-h bis Z.

Ergebnis :class:`MeshData` enthält Vertices (in mm) und Faces als Loop-Arrays, so dass
Blender sie per ``foreach_set`` ohne Python-Schleifen übernehmen kann.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .gcode import ToolPath

# Feature-Namen -> kleine Ganzzahl (als Face-Attribut für Shader/Filter).
FEATURE_IDS = {
    "Outer wall": 1, "Overhang wall": 2, "Top surface": 3, "Bottom surface": 4,
    "Bridge": 5, "Ironing": 6, "Inner wall": 7, "Gap infill": 8, "Sparse infill": 9,
    "Internal solid infill": 10, "Floating vertical shell": 11, "Internal Bridge": 12,
    "Support": 13, "Support interface": 14, "Support transition": 15,
}

MIN_SEG = 1e-4        # mm: doppelte Punkte
PROFILE_EXPONENT = 4.5   # Querschnittsform: 2 = runde Röhre, 4-5 = flachgedrückte Bahn mit runden Kanten
# Echte Bahnen werden von Düse und Folgeschicht flachgedrückt: fast ebene Seitenflächen, nur die
# Kanten sind gerundet, Nachbarschichten überlappen. Es bleibt eine schmale, flache Fuge von
# ca. 0,03 mm (0,42 x 0,2 mm) bis 0,04 mm (0,6 x 0,28 mm). Zu tiefe, runde Rillen wirken wie
# gestapelte Stäbe und flimmern aus der Distanz zu "gebürstetem Metall".
LAYER_OVERLAP = 1.18
TANGENT_WINDOW = 0.1  # mm: Bahnrichtung über ± diese Bahnlänge (winzige Segmente verdrehen nichts)

# Druck-Unregelmäßigkeit bei irregularity = 1 (gut eingestellter Drucker):
IRR_WIDTH = 0.012         # ± relative Bahnbreite
IRR_LATERAL = 0.003       # mm, seitliches Wandern der Bahn
IRR_Z = 0.008             # mm, Z-Versatz je Schicht
IRR_HEIGHT = 0.02         # ± relative Schichthöhe je Schicht
# Ganze Schicht wandert leicht in XY (Spindel/Riemen, "Z-Wobble") und ist mal etwas breiter,
# mal schmaler (Extrusionsschwankung). Das ergibt die feinen hellen/dunklen Bänder, an denen man
# einen FDM-Druck auch aus der Distanz erkennt, wenn einzelne Schichten nicht mehr aufgelöst sind.
IRR_LAYER_SHIFT = 0.006   # mm, Standardabweichung der XY-Verschiebung je Schicht
IRR_LAYER_WIDTH = 0.01   # ± relative Bahnbreite je Schicht
IRR_WAVELENGTHS = (4.7, 11.3, 29.0)   # mm, Wellenlängen entlang der Bahn
IRR_RESAMPLE = 0.8        # mm, max. Segmentlänge, damit die Schwankung Stützpunkte hat
MAX_MITER = 2.5       # Begrenzung der Gehrungs-Verbreiterung an spitzen Ecken


@dataclass
class MeshData:
    verts: np.ndarray          # (V, 3) float32, mm
    loop_start: np.ndarray     # (F,) int32
    loop_total: np.ndarray     # (F,) int32
    loop_verts: np.ndarray     # (L,) int32
    face_tool: np.ndarray      # (F,) int32  Werkzeug/Filament-Index
    face_feature: np.ndarray   # (F,) int32  FEATURE_IDS
    face_layer: np.ndarray     # (F,) int32
    vert_plate: np.ndarray | None = None   # (V,) float32: 1 = lag auf der Druckplatte
    vert_edge: np.ndarray | None = None    # (V,) float32: -1 … 0 (Bahnmitte) … 1, quer zur Bahn
    vert_support: np.ndarray | None = None  # (V,) float32: 0 … 1 Kontakt mit (entferntem) Support
    vert_bead: np.ndarray | None = None    # (V,) float32: Zufallswert je Bahn (0..1)
    vert_turn: np.ndarray | None = None    # (V,) float32: 1 an Kehren und Enden der Deckschicht-Linien, sonst 0
    vert_line: np.ndarray | None = None    # (V,) float32: Zufallswert je gerader Linie (Zickzack: jede Linie eigen)

    @property
    def n_verts(self) -> int:
        return len(self.verts)

    @property
    def n_faces(self) -> int:
        return len(self.loop_start)


def profile(k: int, exponent: float = PROFILE_EXPONENT) -> np.ndarray:
    """Einheits-Querschnitt (Superellipse |u|^n + |v|^n = 1) mit k Punkten, (k, 2).

    n = 2 ergibt eine Ellipse (runde "Röhre" mit tiefen Rillen zwischen den Schichten),
    grössere n eine flache Aussenseite mit gerundeten Kanten wie bei echten, von Düse und
    Folgeschicht flachgedrückten Bahnen. Winkel sind versetzt, damit Ober-/Unterseite und
    Aussenseite je zwei gleich hohe bzw. gleich weite Punkte haben.
    """
    th = 2 * np.pi * (np.arange(k) + 0.5) / k
    c, s = np.cos(th), np.sin(th)
    e = 2.0 / exponent
    pts = np.stack([np.sign(c) * np.abs(c) ** e, np.sign(s) * np.abs(s) ** e], axis=1)
    # versetzte Winkel treffen den Rand nicht genau: auf volle Breite/Höhe normieren,
    # sonst würden Wände bei wenigen Profilpunkten dünner als die echte Bahnbreite
    return pts / np.abs(pts).max(axis=0)


def _clean(points: np.ndarray, widths: np.ndarray):
    """Doppelte Punkte entfernen."""
    if len(points) < 2:
        return points, widths
    d = np.linalg.norm(np.diff(points, axis=0), axis=1)
    keep = np.concatenate([[True], d > MIN_SEG])
    return points[keep], widths[keep]


def close_seam(pts: np.ndarray, w: np.ndarray, residual: float | None, max_factor: float = 1.6):
    """Geschlossene Schleife: Ende bis `residual` mm vor den Anfang führen (negativ = Überlappung).

    Der Slicer lässt eine kleine Lücke (Seam Gap), in die beim Drucken Material fliesst.
    Zwei glatt abgeschnittene Bahnenden mit auch nur 0,05 mm Abstand wirfen im Render einen
    tiefen Schatten-Spalt; deshalb standardmässig leicht überlappen.
    """
    if len(pts) < 4 or residual is None or abs(pts[0, 2] - pts[-1, 2]) > 1e-3:
        return pts, w
    gap_v = pts[0] - pts[-1]
    gap_v[2] = 0.0
    gap = float(np.linalg.norm(gap_v))
    if gap >= max_factor * float(w[-1]) or gap <= residual:
        return pts, w
    seg_len = np.linalg.norm(np.diff(pts[:, :2], axis=0), axis=1).sum()
    if seg_len < 5 * max(gap, float(w[-1])):      # kurze Stücke sind keine Schleifen
        return pts, w
    if gap > 1e-6:
        d = gap_v / gap
    else:                                         # Ende liegt genau auf dem Start
        d = pts[1] - pts[0]
        d[2] = 0.0
        d = d / max(np.linalg.norm(d), 1e-12)
    new = pts[-1] + d * (gap - residual)
    return np.vstack([pts, new]), np.append(w, w[-1])


def _resample(pts: np.ndarray, w: np.ndarray, max_len: float):
    """Segmente länger als max_len unterteilen (damit die Unregelmäßigkeit Stützpunkte hat)."""
    d = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    n = np.maximum(1, np.ceil(d / max_len).astype(int))
    if (n == 1).all():
        return pts, w
    seg_idx = np.repeat(np.arange(len(d)), n)
    t = (np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)) / np.repeat(n, n)
    new_p = pts[seg_idx] + (pts[seg_idx + 1] - pts[seg_idx]) * t[:, None]
    new_w = w[seg_idx] + (w[seg_idx + 1] - w[seg_idx]) * t
    return np.vstack([new_p, pts[-1:]]), np.append(new_w, w[-1])


def _wobble(s: np.ndarray, phases: np.ndarray) -> np.ndarray:
    """Glattes Rauschen ~[-1, 1] entlang der Bahnlänge s (mm), je Punkt eigene Phasen."""
    out = np.zeros_like(s)
    for i, lam in enumerate(IRR_WAVELENGTHS):
        out += np.sin(2 * np.pi * s / lam + phases[:, i])
    return out / len(IRR_WAVELENGTHS) * 1.6


def sweep_paths(paths: list[ToolPath], k: int = 8, default_width: float = 0.42,
                seam_residual: float | None = -0.05, irregularity: float = 1.0,
                seed: int = 7, profile_exponent: float = None,
                layer_overlap: float = LAYER_OVERLAP, support=None) -> MeshData:
    """Alle Bahnen in ein gemeinsames Mesh umwandeln (vollständig vektorisiert).

    seam_residual: Restspalt der Naht in mm (negativ = Überlappung, None = wie gesliced).
    irregularity: Stärke der Druck-Unregelmäßigkeit (0 = mathematisch perfekte Bahnen,
        1 = typischer gut eingestellter Drucker). Deterministisch über `seed`.
    """
    if profile_exponent is None:
        profile_exponent = PROFILE_EXPONENT
    pts_l, w_l, h_l, pid_l = [], [], [], []
    meta = []   # (tool, feature_id, layer) je Bahn
    for p in paths:
        pts = np.asarray(p.points, dtype=np.float64)
        w = np.asarray(p.widths, dtype=np.float64)
        pts, w = _clean(pts, w)
        if len(pts) < 2:
            continue
        w = np.where(w > 0, w, default_width)
        if p.feature in ("Outer wall", "Inner wall", "Overhang wall"):
            pts, w = close_seam(pts, w, seam_residual)
        if irregularity > 0:
            pts, w = _resample(pts, w, IRR_RESAMPLE)
        pid = len(meta)
        meta.append((p.tool, FEATURE_IDS.get(p.feature, 0), p.layer))
        pts_l.append(pts)
        w_l.append(w)
        h_l.append(np.full(len(pts), max(p.height, 0.01)))
        pid_l.append(np.full(len(pts), pid, dtype=np.int64))

    if not pts_l:
        z = np.zeros(0, dtype=np.int32)
        return MeshData(np.zeros((0, 3), np.float32), z, z, z, z, z, z)

    P = np.concatenate(pts_l)
    W = np.concatenate(w_l)
    H = np.concatenate(h_l)
    PID = np.concatenate(pid_l)
    N = len(P)
    meta_a = np.asarray(meta, dtype=np.int32)

    first = np.ones(N, bool)
    first[1:] = PID[1:] != PID[:-1]
    last = np.ones(N, bool)
    last[:-1] = PID[1:] != PID[:-1]

    # Segmentrichtungen (nur XY für die Seitenrichtung; Bahnen liegen in einer Schicht)
    seg = np.zeros((N, 3))
    seg[:-1] = P[1:] - P[:-1]
    seg[last] = 0.0
    seg_xy = seg.copy()
    seg_xy[:, 2] = 0.0
    seg_len = np.linalg.norm(seg_xy, axis=1)
    seg_n = np.divide(seg_xy, seg_len[:, None], out=np.zeros_like(seg_xy), where=seg_len[:, None] > 0)

    nxt = seg_n                               # Richtung zum nächsten Punkt
    prv = np.zeros_like(seg_n)
    prv[1:] = seg_n[:-1]
    prv[first] = 0.0
    nxt = np.where(last[:, None], prv, nxt)
    prv = np.where(first[:, None], nxt, prv)
    # Eine Füllung (Zickzack) ist eine einzige Bahn: an jeder Kehre beginnt eine neue Linie
    turn = np.sum(prv * nxt, axis=1) < 0.7
    line_id = np.cumsum(first | turn) - 1
    turn = (turn | first | last) & (meta_a[PID, 1] == FEATURE_IDS["Top surface"])

    # Tangente über ein Bahnlängen-Fenster: Punkt vor s-δ bis Punkt nach s+δ (je Bahn).
    # Bei normalen Segmentlängen (> δ) ist das exakt die Winkelhalbierende der Nachbarsegmente.
    starts = np.nonzero(first)[0]
    ends = np.nonzero(last)[0]
    path_first = np.repeat(starts, ends - starts + 1)
    path_last = np.repeat(ends, ends - starts + 1)
    s = np.zeros(N)
    s[1:] = np.cumsum(seg_len[:-1])
    g = s + PID * (s.max() + 10.0 * TANGENT_WINDOW + 1.0)   # Bahnen weit auseinander
    j_f = np.minimum(np.searchsorted(g, g + TANGENT_WINDOW, side="left"), path_last)
    j_b = np.maximum(np.searchsorted(g, g - TANGENT_WINDOW, side="right") - 1, path_first)
    i_all = np.arange(N)
    fwd = P[j_f] - P[i_all]
    bwd = P[i_all] - P[j_b]
    fwd[:, 2] = 0.0
    bwd[:, 2] = 0.0
    fwd /= np.maximum(np.linalg.norm(fwd, axis=1), 1e-12)[:, None]
    bwd /= np.maximum(np.linalg.norm(bwd, axis=1), 1e-12)[:, None]
    fwd = np.where((j_f == i_all)[:, None], bwd, fwd)      # Bahnende
    bwd = np.where((j_b == i_all)[:, None], fwd, bwd)      # Bahnanfang
    tan = fwd + bwd
    tl = np.linalg.norm(tan, axis=1)
    # 180°-Umkehr: Tangente = vorherige Richtung
    tan = np.where(tl[:, None] > 1e-9, tan / np.maximum(tl, 1e-12)[:, None], prv)
    nxt = fwd

    # Seitenvektor (rechts der Fahrtrichtung) und Gehrung
    side = np.stack([tan[:, 1], -tan[:, 0], np.zeros(N)], axis=1)
    cos_half = np.abs(np.sum(tan * nxt, axis=1))
    miter = 1.0 / np.clip(cos_half, 1.0 / MAX_MITER, 1.0)

    if irregularity > 0:
        # Echte Bahnen sind nie perfekt: Breite und Lage schwanken leicht entlang der Bahn,
        # Höhe und Z leicht von Schicht zu Schicht. Das bricht die Glanzlichter natürlich auf.
        rng = np.random.default_rng(seed)
        n_paths = len(meta)
        ph_w = rng.uniform(0, 2 * np.pi, (n_paths, len(IRR_WAVELENGTHS)))[PID]
        ph_l = rng.uniform(0, 2 * np.pi, (n_paths, len(IRR_WAVELENGTHS)))[PID]
        n_layers = int(meta_a[:, 2].max()) + 2
        layer_rand = rng.uniform(-1, 1, (n_layers, 3))[meta_a[PID, 2]]
        # XY-Versatz je Schicht: weißes Rauschen + langsam laufender Anteil (Spindelsteigung)
        walk = np.cumsum(rng.normal(size=(n_layers, 2)), axis=0)
        if n_layers > 25:                     # Drift entfernen, nur die Welligkeit behalten
            kern = np.ones(25) / 25
            walk -= np.stack([np.convolve(walk[:, i], kern, "same") for i in (0, 1)], axis=1)
        shift = rng.normal(size=(n_layers, 2)) + 0.6 * walk / max(walk.std(), 1e-9)
        shift *= IRR_LAYER_SHIFT / max(shift.std(), 1e-9)
        s_loc = s - s[path_first]
        W = W * (1.0 + irregularity * IRR_WIDTH * _wobble(s_loc, ph_w))               * (1.0 + irregularity * IRR_LAYER_WIDTH * layer_rand[:, 2])
        lat = irregularity * IRR_LATERAL * _wobble(s_loc, ph_l)
        P = P.copy()
        P[:, 0] += side[:, 0] * lat
        P[:, 1] += side[:, 1] * lat
        P[:, :2] += irregularity * shift[meta_a[PID, 2]]
        P[:, 2] += irregularity * IRR_Z * layer_rand[:, 0]
        H = H * (1.0 + irregularity * IRR_HEIGHT * layer_rand[:, 1])

    # Querschnitt: Superellipse mit Halbbreite a, Halbhöhe b
    prof = profile(k, profile_exponent)
    a = W / 2.0
    b = H / 2.0 * layer_overlap
    u = a[:, None] * prof[None, :, 0] * miter[:, None]
    v = b[:, None] * prof[None, :, 1]
    zc = P[:, 2] - H / 2.0                            # Mittelpunkt des Querschnitts (Schichtmitte)

    V = np.empty((N, k, 3), dtype=np.float64)
    V[:, :, 0] = P[:, None, 0] + side[:, None, 0] * u
    V[:, :, 1] = P[:, None, 1] + side[:, None, 1] * u
    V[:, :, 2] = zc[:, None] + v
    # Erste Schicht: auf die Druckplatte gedrückt -> flache Unterseite, die die Plattenstruktur
    # (glatt oder texturiert) abbildet. Markiert für das Material.
    plate = np.zeros((N, k), dtype=np.float32)
    lay = meta_a[PID, 2]
    on_plate = lay == lay.min()
    if on_plate.any():
        bottom = (P[:, 2] - H)[:, None]
        flat = on_plate[:, None] & (V[:, :, 2] < bottom + 1e-4)
        V[:, :, 2] = np.where(on_plate[:, None], np.maximum(V[:, :, 2], bottom), V[:, :, 2])
        plate[flat] = 1.0
    # Spuren von entferntem Support (support_marks.SupportMap): Kontakt markieren, Unterseite verformen
    sup = None
    if support is not None and support.ok:
        pv = prof[:, 1]
        down = np.clip(-pv * 1.6 - 0.1, 0.0, 1.0)[None, :]
        up = np.clip(pv * 1.6 - 0.1, 0.0, 1.0)[None, :]
        sup = support.contact(V, down, up)
        sup[plate > 0] = 0.0
        # weich entlang der Bahn (keine Blöcke an Rasterkanten)
        if len(sup) > 2:
            sup[1:-1] = np.maximum(sup[1:-1], 0.5 * (sup[:-2] + sup[2:]) * 0.8)
        support.deform(V, sup)
    verts = V.reshape(-1, 3).astype(np.float32)
    # Für das Material: Lage quer zur Bahn (Fugen zwischen Nachbarbahnen auf Ober-/Unterseiten)
    # und ein Zufallswert je Bahn (jede Bahn glänzt/liegt minimal anders)
    edge = np.broadcast_to(prof[None, :, 0], (N, k)).astype(np.float32)   # mit Vorzeichen: interpoliert über die Fläche
    bead_rng = np.random.default_rng(seed + 101)
    bead_val = bead_rng.random(int(PID.max()) + 1 if len(PID) else 1).astype(np.float32)
    bead = np.repeat(bead_val[PID][:, None], k, axis=1)
    line_val = np.random.default_rng(seed + 202).random(int(line_id.max()) + 1).astype(np.float32)
    line = np.repeat(line_val[line_id][:, None], k, axis=1)

    # Mantel-Quads zwischen Ring i und i+1 (nur innerhalb einer Bahn)
    i_seg = np.nonzero(~last)[0]                       # Ringe mit Nachfolger
    kk = np.arange(k)
    k1 = (kk + 1) % k
    r0 = (i_seg * k)[:, None]
    r1 = ((i_seg + 1) * k)[:, None]
    quads = np.stack([r0 + kk, r1 + kk, r1 + k1, r0 + k1], axis=2).reshape(-1, 4)
    q_path = np.repeat(PID[i_seg], k)

    # Deckel (k-Eck) an Anfang und Ende (Ende umgekehrt, damit beide nach aussen zeigen)
    i_first = np.nonzero(first)[0]
    i_last = np.nonzero(last)[0]
    cap_s = (i_first * k)[:, None] + kk[None, :]
    cap_e = (i_last * k)[:, None] + kk[::-1][None, :]

    n_q, n_c = len(quads), len(cap_s)
    loop_verts = np.concatenate([quads.ravel(), cap_s.ravel(), cap_e.ravel()]).astype(np.int32)
    loop_total = np.concatenate([np.full(n_q, 4), np.full(2 * n_c, k)]).astype(np.int32)
    loop_start = np.zeros(len(loop_total), dtype=np.int32)
    loop_start[1:] = np.cumsum(loop_total)[:-1]

    face_path = np.concatenate([q_path, PID[i_first], PID[i_last]])
    fm = meta_a[face_path]
    return MeshData(
        verts=verts,
        loop_start=loop_start,
        loop_total=loop_total,
        loop_verts=loop_verts,
        face_tool=fm[:, 0].copy(),
        face_feature=fm[:, 1].copy(),
        face_layer=fm[:, 2].copy(),
        vert_plate=plate.ravel(),
        vert_edge=edge.ravel(),
        vert_bead=bead.ravel(),
        vert_line=line.ravel(),
        vert_turn=np.repeat(turn.astype(np.float32), k),
        vert_support=None if sup is None else sup.ravel(),
    )
