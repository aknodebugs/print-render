"""Live-Vorschau während des Renderns (wie die Kacheln im Blender-Fenster).

Cycles schreibt bei gekacheltem Rendern jede fertige Kachel in eine Zwischendatei
(``cycles-tile-buffer-*.exr`` im Blender-Temp-Ordner). Ein Hintergrund-Thread liest daraus alle
fertigen Kacheln, teilt die aufsummierte Strahlung durch die Sample-Zahl je Pixel, verkleinert,
wendet eine einfache Tonkurve an und schreibt eine PNG-Vorschau + JSON mit dem Fortschritt.
Das Studio zeigt diese Datei an. Eingeschaltet über die Umgebungsvariable ``PRINTRENDER_LIVE``
(Zielpfad der PNG). Rechenaufwand: wenige 100 ms alle paar Sekunden, auf der CPU.
"""
from __future__ import annotations

import glob
import json
import os
import threading
import time

import numpy as np

# Kachelgröße beim Rendern mit Live-Vorschau (Blender-Standard 2048 = nur 4 Kacheln bei 4K);
# das Studio kann kleinere Kacheln wählen, damit man das Bild Stück für Stück entstehen sieht
TILE_SIZE = int(os.environ.get("PRINTRENDER_LIVE_TILE") or 1024)
PREVIEW_W = 1600
EVERY_S = float(os.environ.get("PRINTRENDER_LIVE_EVERY") or 2.5)


def enabled() -> str | None:
    return os.environ.get("PRINTRENDER_LIVE") or None


def complete_chunks(path: str, n_chunks: int, nx: int | None = None) -> set[int]:
    """Indizes der Kacheln, die vollständig in der (noch wachsenden) EXR-Datei stehen.
    Liest Header und Offset-Tabelle selbst, damit OpenEXR nie eine halb geschriebene Kachel anfasst
    (die Bibliothek druckt sonst Fehlermeldungen ins Protokoll)."""
    import struct
    size = os.path.getsize(path)
    ok: set[int] = set()
    with open(path, "rb") as f:
        head = f.read(min(size, 1 << 20))
        if head[:4] != b"\x76\x2f\x31\x01":
            return ok
        pos = 8
        while True:                                   # Attribute: Name, Typ (je nullterminiert), int32 Groesse, Wert
            if pos >= len(head):
                return ok
            if head[pos] == 0:
                pos += 1
                break
            pos = head.index(b"\x00", pos) + 1
            pos = head.index(b"\x00", pos) + 1
            (n,) = struct.unpack_from("<i", head, pos)
            pos += 4 + n
        f.seek(pos)
        table = f.read(8 * n_chunks)
        if len(table) < 8 * n_chunks:
            return ok
        offs = struct.unpack(f"<{n_chunks}Q", table)
        for i, o in enumerate(offs):
            if o == 0 or o + 20 > size:
                continue
            f.seek(o + 16)
            (packed,) = struct.unpack("<i", f.read(4))
            if 0 < packed and o + 20 + packed <= size:
                ok.add(i)
        if ok or nx is None:
            return ok
        # OpenEXR trägt die Offset-Tabelle erst beim Schliessen ein; bis dahin stehen die fertigen
        # Kacheln nacheinander hinter der Tabelle: (dx, dy, lx, ly, Grösse) + Daten. Durchlaufen.
        o = pos + 8 * n_chunks
        while o + 20 <= size:
            f.seek(o)
            dx, dy, lx, ly, packed = struct.unpack("<5i", f.read(20))
            if not (0 <= dx < nx and 0 <= dy < n_chunks // nx and lx == 0 and ly == 0 and packed > 0):
                break
            if o + 20 + packed > size:
                break
            ok.add(dy * nx + dx)
            o += 20 + packed
    return ok


def _replace(src: str, dst: str) -> None:
    """Atomar ersetzen. Liest die Oberfläche die Datei gerade, sperrt Windows sie kurz
    (WinError 5/32) -> kurz warten; klappt es nicht, wird dieses Bild einfach ausgelassen."""
    for _ in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(0.15)
    try:
        os.remove(src)
    except OSError:
        pass


class Live:
    def __init__(self, target: str, name: str, samples: int, exposure: float, res: tuple[int, int]):
        self.target, self.name, self.samples = target, name, max(1, samples)
        self.gain = 2.0 ** exposure
        self.res = res
        self.frame = self.frames = 0        # Video: aktueller Frame / Anzahl (setzt ein Frame-Handler)
        self._img = self._have = None       # letztes Bild bleibt stehen, neue Kacheln überschreiben es
        self.stop = threading.Event()
        self.t0 = time.time()
        self.th = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        import bpy
        self.tempdir = bpy.app.tempdir
        self._seq = 0
        self._file = None                       # noch kein Bild: die Oberfläche zeigt nichts Altes
        self._write(None, 0, 0, "startet")
        self.th.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.th.join(timeout=10)

    # ------------------------------------------------------------------ Thread
    def _run(self):
        while not self.stop.wait(EVERY_S):
            try:
                self._snapshot()
            except Exception as e:                      # Vorschau darf den Render nie stören
                print(f"Live-Vorschau: {e}", flush=True)

    def _snapshot(self):
        import OpenImageIO as oiio
        files = sorted(glob.glob(os.path.join(self.tempdir, "cycles-tile-buffer-*.exr")), key=os.path.getmtime)
        if not files:
            return
        inp = oiio.ImageInput.open(files[-1])
        if inp is None:
            oiio.geterror()
            return
        try:
            sp = inp.spec()
            names = list(sp.channelnames)
            noisy = next((i for i, n in enumerate(names) if n.endswith("Noisy Image.R")), None)
            if noisy is None:
                noisy = next((i for i, n in enumerate(names) if n.endswith("Combined.R")), 0)
            count = len(names) - 1 if len(names) % 4 == 3 else None   # Sample-Zähler (1 Kanal, uint-Bits)
            tw, th = sp.tile_width or 128, sp.tile_height or 128
            W, H = sp.width, sp.height
            step = max(1, int(np.ceil(W / PREVIEW_W)))
            pw, ph = W // step, H // step
            nx, ny = -(-W // tw), -(-H // th)
            done_chunks = complete_chunks(files[-1], nx * ny, nx)
            if self._img is None or self._img.shape[:2] != (ph, pw):
                self._img = np.zeros((ph, pw, 3), np.float32)
                self._have = np.zeros((ph, pw), bool)
                self._file = None
            img, have = self._img, self._have
            if files[-1] != getattr(self, "_file", None):   # neuer Frame: Fortschritt neu zählen
                self._file, self._fresh = files[-1], np.zeros((ph, pw), bool)
            for y in range(0, H, th):
                for x in range(0, W, tw):
                    x1, y1 = min(x + tw, W), min(y + th, H)
                    if (y // th) * nx + (x // tw) not in done_chunks:
                        continue
                    t = inp.read_tiles(0, 0, x, x1, y, y1, 0, 1, 0, sp.nchannels, "float")
                    if t is None:
                        inp.geterror()              # halb geschriebene Kachel: Meldung abholen, sonst druckt OIIO sie
                        continue
                    a = np.asarray(t, np.float32)
                    rgb = a[..., noisy:noisy + 3]
                    if count is not None:
                        n = a[..., count].copy().view(np.uint32).astype(np.float32)
                        if n.max() <= 0:
                            n[:] = self.samples
                    else:
                        n = np.full(rgb.shape[:2], self.samples, np.float32)
                    rgb = rgb / np.maximum(n, 1.0)[..., None]
                    if not rgb.any():
                        continue
                    sy, sx = slice(y // step, y1 // step), slice(x // step, x1 // step)
                    small = rgb[::step, ::step][: sy.stop - sy.start, : sx.stop - sx.start]
                    img[sy, sx][: small.shape[0], : small.shape[1]] = small
                    have[sy, sx] = True
                    self._fresh[sy, sx] = True
        finally:
            inp.geterror()
            inp.close()
        self._write(self._tonemap(img, have, step), round(float(self._fresh.mean()) * 100), 100, "rendert")

    def _tonemap(self, img, have, step):
        x = np.maximum(img * self.gain, 0.0)
        x = x / (1.0 + x)                                  # weiche Schulter, ähnlich Filmic/AgX
        x = np.power(x, 1 / 2.2) * 1.08
        x = np.clip(x, 0, 1)
        # Noch nicht gerenderte Bereiche: dunkles Schachbrett wie in Blender
        yy, xx = np.mgrid[0:img.shape[0], 0:img.shape[1]]
        chk = (((yy // 16) + (xx // 16)) % 2) * 0.03 + 0.07
        x[~have] = chk[~have][:, None]
        return (x * 255 + 0.5).astype(np.uint8)

    def _write(self, rgb8, done, _total, state):
        if rgb8 is not None:
            # Reihum in drei Dateien schreiben (live.0.png, live.1.png, ...) und im JSON vermerken, welche
            # aktuell ist. Nie eine Datei ersetzen, die die Oberfläche vielleicht gerade liest: Windows
            # verweigert das (WinError 5) – vorher blieb das Live-Bild dann ganz weg.
            import OpenImageIO as oiio
            base, ext = os.path.splitext(self.target)
            for _ in range(3):
                self._seq = (getattr(self, "_seq", 0) + 1) % 3
                fn = f"{base}.{self._seq}{ext}"
                tmp = fn + ".tmp.png"
                try:
                    out = oiio.ImageOutput.create(tmp)
                    out.open(tmp, oiio.ImageSpec(rgb8.shape[1], rgb8.shape[0], 3, "uint8"))
                    out.write_image(np.ascontiguousarray(rgb8[::-1]))   # EXR-Kacheln: y nach unten wie Bild
                    out.close()
                    os.replace(tmp, fn)
                    self._file = os.path.basename(fn)
                    break
                except OSError:                 # gerade gelesen/gesperrt: nächste Datei nehmen
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
        info = {"name": self.name, "percent": done, "state": state, "file": getattr(self, "_file", None),
                "elapsed": round(time.time() - self.t0, 1), "res": list(self.res), "time": time.time()}
        if self.frames:
            info.update(frame=self.frame, frames=self.frames,
                        total_percent=round(100 * (max(self.frame - 1, 0) + done / 100) / self.frames, 1))
        tmpj = self.target + ".json.tmp"
        with open(tmpj, "w", encoding="utf-8") as f:
            json.dump(info, f)
        _replace(tmpj, self.target + ".json")
