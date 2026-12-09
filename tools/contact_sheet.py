"""Alle PNGs eines Ausgabeordners als Kontaktabzug (Raster mit Dateinamen) zusammenfassen.

    python tools/contact_sheet.py output/<teil>/studio [--cols 4] [--width 480]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--width", type=int, default=480, help="Kachelbreite in px")
    a = ap.parse_args(argv)
    d = Path(a.folder)
    files = sorted(f for f in d.glob("*.png") if f.name != "contact.png")
    if not files:
        print("Keine PNGs in", d, file=sys.stderr)
        return 1
    tiles = []
    for f in files:
        im = Image.open(f).convert("RGB")
        im.thumbnail((a.width, a.width * 2))
        tiles.append((f.stem, im))
    th = max(im.height for _, im in tiles) + 30
    rows = (len(tiles) + a.cols - 1) // a.cols
    sheet = Image.new("RGB", (a.cols * a.width, rows * th), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("arial.ttf", 18)
    except OSError:
        font = ImageFont.load_default()
    for i, (name, im) in enumerate(tiles):
        x, y = (i % a.cols) * a.width, (i // a.cols) * th
        sheet.paste(im, (x + (a.width - im.width) // 2, y))
        draw.text((x + 8, y + th - 26), name, fill=(220, 220, 220), font=font)
    out = d / "contact.png"
    sheet.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
