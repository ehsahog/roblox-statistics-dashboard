"""Draws the app icons in static/icons/. Needs Pillow: python tools/make_icons.py"""
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

S = 1024
OUT = Path(__file__).resolve().parent.parent / "static" / "icons"


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def vertical_gradient(w, h, top, bottom):
    g = Image.new("RGB", (1, h))
    for y in range(h):
        g.putpixel((0, y), lerp(top, bottom, y / (h - 1)))
    return g.resize((w, h))


def tilted_square(cx, cy, size, angle):
    a = math.radians(angle)
    pts = []
    for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        x, y = dx * size / 2, dy * size / 2
        pts.append((cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)))
    return pts


def draw():
    img = vertical_gradient(S, S, (34, 38, 52), (10, 11, 15)).convert("RGBA")

    # faint grid lines, like a chart background
    grid = Image.new("RGBA", (S, S))
    gd = ImageDraw.Draw(grid)
    for y in range(300, 900, 140):
        gd.line((110, y, S - 110, y), fill=(255, 255, 255, 18), width=6)
    img.alpha_composite(grid)

    # three rising bars with an orange gradient
    bars = [(170, 640), (380, 500), (590, 380)]
    w, base = 170, 860
    for x, top in bars:
        fill = vertical_gradient(w, base - top, (255, 176, 0), (255, 110, 0)).convert("RGBA")
        mask = Image.new("L", fill.size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, base - top - 1), radius=34, fill=255)
        img.paste(fill, (x, top), mask)

    # trend line ending in a tilted block, with a glow behind it
    line = [(255, 560), (465, 420), (675, 300), (815, 215)]
    block = tilted_square(815, 215, 140, 15)
    hole = tilted_square(815, 215, 44, 15)
    # blur only the mask, so the glow has no dark fringe
    mask = Image.new("L", (S, S))
    gl = ImageDraw.Draw(mask)
    gl.line(line, fill=150, width=60, joint="curve")
    gl.polygon(block, fill=170)
    glow = Image.new("RGBA", (S, S), (255, 200, 120, 255))
    glow.putalpha(mask.filter(ImageFilter.GaussianBlur(40)))
    img.alpha_composite(glow)

    d = ImageDraw.Draw(img)
    d.line(line, fill=(255, 255, 255, 255), width=34, joint="curve")
    for p in line[:-1]:
        d.ellipse((p[0] - 30, p[1] - 30, p[0] + 30, p[1] + 30), fill=(255, 255, 255, 255))
    d.polygon(block, fill=(255, 255, 255, 255))
    d.polygon(hole, fill=(255, 138, 0, 255))
    return img.convert("RGB")


def main():
    OUT.mkdir(exist_ok=True)
    big = draw()
    for name, size in (("apple-touch-icon.png", 180), ("icon-192.png", 192), ("icon-512.png", 512),
                       ("favicon-32.png", 32)):
        big.resize((size, size), Image.LANCZOS).save(OUT / name, optimize=True)
    big.save(OUT / "icon-1024.png", optimize=True)


if __name__ == "__main__":
    main()
