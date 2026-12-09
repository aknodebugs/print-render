"""Einzelbilder aus material_sheet.py zu einem beschrifteten Raster zusammensetzen (Pillow).

    python tools/compose_sheet.py output/<teil>/materials
"""
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def main(folder: str) -> int:
    d = Path(folder)
    meta = json.loads((d / "sheet.json").read_text(encoding="utf-8"))
    views, rows = meta["views"], meta["rows"]
    first = Image.open(d / f"{rows[0]['key']}_{views[0]}.png")
    w, h = first.size
    label_w = 330
    sheet = Image.new("RGB", (label_w + w * len(views), h * len(rows)), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype("arial.ttf", 26)
        small = ImageFont.truetype("arial.ttf", 18)
    except OSError:
        font = small = ImageFont.load_default()
    for r, row in enumerate(rows):
        y = r * h
        # Beschriftung umbrechen, damit lange Bambu-Namen in die Spalte passen
        lines, cur = [], ""
        for word in row["label"].split():
            if cur and draw.textlength(f"{cur} {word}", font=font) > label_w - 30:
                lines.append(cur)
                cur = word
            else:
                cur = f"{cur} {word}".strip()
        lines.append(cur)
        ty = y + h // 2 - 18 * len(lines) - 6
        for ln in lines:
            draw.text((18, ty), ln, fill=(235, 235, 235), font=font)
            ty += 34
        draw.text((18, ty + 6), row["key"].split("__")[0], fill=(150, 150, 150), font=small)
        draw.text((18, ty + 30), row["colour"], fill=(150, 150, 150), font=small)
        for c, v in enumerate(views):
            sheet.paste(Image.open(d / f"{row['key']}_{v}.png").convert("RGB"), (label_w + c * w, y))
    out = d / "sheet.png"
    sheet.save(out)
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
