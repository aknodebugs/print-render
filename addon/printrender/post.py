"""Kamera-Finish: macht aus dem sauberen Render ein Foto-Bild (läuft in Blender, nur numpy).

* Bloom      – helle Lichter (LED, Monitor, Glanzlichter) streuen leicht in die Umgebung
* Vignette   – Randabdunklung des Objektivs
* Farbsaum   – minimale chromatische Aberration zum Bildrand
* Korn       – Sensorrauschen, in den Schatten stärker (wie bei Smartphone/Spiegelreflex)

Alles dezent: das Teil soll wie fotografiert wirken, nicht wie gefiltert. Werte pro Mood im Schlüssel ``post``.
"""
from __future__ import annotations

import numpy as np

DEFAULTS = {"bloom": 0.16, "bloom_threshold": 0.80, "bloom_radius": 0.006, "vignette": 0.10,
            "aberration_px": 0.7, "grain": 0.009, "seed": 7}


def _blur(a: np.ndarray, r: int, passes: int = 3) -> np.ndarray:
    """Näherung eines Gauss-Weichzeichners: mehrfacher Box-Filter (Summentabelle), je Achse."""
    r = max(1, int(r))
    for axis in (0, 1):
        for _ in range(passes):
            pad = [(0, 0)] * a.ndim
            pad[axis] = (r + 1, r)
            c = np.cumsum(np.pad(a, pad, mode="edge"), axis=axis, dtype=np.float64)
            n = 2 * r + 1
            hi = np.take(c, np.arange(n, c.shape[axis]), axis=axis)
            lo = np.take(c, np.arange(0, c.shape[axis] - n), axis=axis)
            a = ((hi - lo) / n).astype(np.float32)
    return a


def apply(rgb: np.ndarray, cfg: dict | None = None, seed_text: str = "") -> np.ndarray:
    """rgb: float32 (h, w, 3), anzeigebezogen 0..1. Gibt das Ergebnis zurück."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    h, w, _ = rgb.shape
    out = rgb.astype(np.float32)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    rx, ry = (xx - w / 2) / (w / 2), (yy - h / 2) / (h / 2)
    r2 = rx * rx + ry * ry

    if c["aberration_px"] > 0:                                   # Rot nach aussen, Blau nach innen
        k = c["aberration_px"]
        for ch, sign in ((0, 1.0), (2, -1.0)):
            sx = np.clip(xx + sign * k * rx * r2, 0, w - 1).astype(np.int32)
            sy = np.clip(yy + sign * k * ry * r2, 0, h - 1).astype(np.int32)
            out[..., ch] = out[sy, sx, ch]

    if c["bloom"] > 0:
        lum = out.max(axis=2)
        bright = np.clip((lum - c["bloom_threshold"]) / (1.0 - c["bloom_threshold"] + 1e-6), 0, 1)
        glow = out * bright[..., None]
        small = _blur(glow[::2, ::2], max(2, int(c["bloom_radius"] * w / 2)))
        big = _blur(glow[::4, ::4], max(2, int(c["bloom_radius"] * w * 3 / 4)))
        up = lambda g, f: np.repeat(np.repeat(g, f, 0), f, 1)[:h, :w]  # noqa: E731
        out = out + c["bloom"] * (0.6 * up(small, 2) + 0.4 * up(big, 4))

    if c["vignette"] > 0:
        out *= (1.0 - c["vignette"] * np.clip(r2 / 2.0, 0, 1) ** 1.3)[..., None]

    if c["grain"] > 0:
        rng = np.random.default_rng(c["seed"] + (sum(map(ord, seed_text)) if seed_text else 0))
        lum = np.clip(out.mean(axis=2), 0, 1)
        sigma = c["grain"] * (1.35 - lum)                          # Schatten rauschen stärker
        g = _blur(rng.standard_normal((h, w, 3)).astype(np.float32) * 0.5, 1, passes=1) * 2.0
        mono = rng.standard_normal((h, w)).astype(np.float32)
        out += (0.7 * mono[..., None] + 0.3 * g) * sigma[..., None]

    return np.clip(out, 0.0, 1.0)


def finish_file(path, cfg: dict | None = None) -> None:
    """PNG in Blender laden, Finish anwenden, wieder speichern."""
    import bpy
    img = bpy.data.images.load(str(path), check_existing=False)
    try:
        w, h = img.size
        buf = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        px = buf.reshape(h, w, 4)
        px[..., :3] = apply(px[..., :3], cfg, seed_text=str(path))
        img.pixels.foreach_set(px.ravel())
        img.filepath_raw = str(path)
        img.file_format = "PNG"
        img.save()
    finally:
        bpy.data.images.remove(img)
