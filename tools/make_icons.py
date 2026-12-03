"""
Regenerate the app icons in static/ (the 急 logo)
=================================================
Large icons (icon-512, icon-192, icon-maskable-512): the coloured job ring with a kaishu 急 in the middle.
Small tab icons (icon-32, icon-16): just the 急, slightly thickened so it still reads at 16 px.

Not part of the dashboard: needs Pillow and a kaishu font (default: AR PL UKai, Debian/Ubuntu package fonts-arphic-ukai).
    python tools/make_icons.py [--font /path/to/kai.ttc] [--out static]
"""

import argparse
import os

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_FONT = "/usr/share/fonts/truetype/arphic/ukai.ttc"
CHAR = "急"
BG = (15, 17, 23)        # --bg of the dark theme
TEXT = (230, 232, 238)   # --text of the dark theme
# ring slices, clockwise from the top, in degrees: running / pending / others / won't start (the page's colours)
RING = [(0, 66, (46, 204, 113)), (72, 150, (224, 168, 46)), (157, 334, (57, 135, 229)), (340, 356, (231, 76, 60))]
SS = 8                   # draw 8x larger, then shrink (smooth edges)


def glyph(draw, n, font_path, frac, stroke):
    """the character with its ink box frac * n wide / tall, centred"""
    f = ImageFont.truetype(font_path, 1000)
    x0, y0, x1, y1 = f.getbbox(CHAR)
    f = ImageFont.truetype(font_path, int(1000 * frac * n / max(x1 - x0, y1 - y0)))
    x0, y0, x1, y1 = f.getbbox(CHAR)
    draw.text((n / 2 - (x0 + x1) / 2, n / 2 - (y0 + y1) / 2), CHAR, font=f, fill=TEXT,
              stroke_width=int(n * stroke), stroke_fill=TEXT)


def ring(draw, n, r_out, r_in):
    c = n / 2
    for a0, a1, col in RING:
        draw.pieslice([c - r_out, c - r_out, c + r_out, c + r_out], a0 - 90, a1 - 90, fill=col)
    draw.ellipse([c - r_in, c - r_in, c + r_in, c + r_in], fill=BG)


def large(n, font_path, maskable=False):
    """maskable: shrunk so everything stays inside the central circle Android keeps"""
    N, k = n * SS, (0.82 if maskable else 1.0)
    im = Image.new("RGB", (N, N), BG)
    d = ImageDraw.Draw(im)
    ring(d, N, 0.43 * N * k, 0.335 * N * k)
    glyph(d, N, font_path, 0.44 * k, 0.004)
    return im.resize((n, n), Image.LANCZOS)


def small(n, font_path):
    N = n * SS
    im = Image.new("RGB", (N, N), BG)
    glyph(ImageDraw.Draw(im), N, font_path, 0.86, 0.015)
    return im.resize((n, n), Image.LANCZOS)


def main():
    ap = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    ap.add_argument("--font", default=DEFAULT_FONT, help="a kaishu font (.ttf / .ttc)")
    ap.add_argument("--out", default=os.path.join(HERE, "..", "static"))
    a = ap.parse_args()
    files = {"icon-512.png": large(512, a.font), "icon-192.png": large(192, a.font),
             "icon-maskable-512.png": large(512, a.font, maskable=True),
             "icon-32.png": small(32, a.font), "icon-16.png": small(16, a.font)}
    for name, im in files.items():
        path = os.path.join(a.out, name)
        im.save(path, optimize=True)
        print(path)


if __name__ == "__main__":
    main()
