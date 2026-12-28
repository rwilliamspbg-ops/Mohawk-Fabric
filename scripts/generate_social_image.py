#!/usr/bin/env python3
"""Generate the public Mohawk Fabric social/README images.

Outputs:
  docs/assets/social/mohawk-fabric-og.png       1200x630 Open Graph/social card
  docs/assets/social/mohawk-fabric-banner.png   1600x500 README banner
  docs/assets/social/mohawk-fabric-avatar.png    512x512 square avatar

Requires Pillow and qrcode. The artwork is deterministic; no network access.
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import qrcode
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "assets" / "social"

FONT_SANS = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_SANS_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_SERIF_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"
FONT_MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"

INK = (248, 250, 252)
MUTED = (185, 195, 210)
DIM = (140, 155, 175)
TEAL = (45, 212, 191)
TEAL_DARK = (13, 148, 136)
AMBER = (245, 158, 11)
AMBER_SOFT = (251, 191, 36)
SLATE = (30, 41, 59)
PANEL = (15, 23, 42)
PANEL_2 = (2, 6, 23)


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def lerp(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def vertical_gradient(width: int, height: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    strip = Image.new("RGB", (1, height))
    px = strip.load()
    for y in range(height):
        px[0, y] = lerp(top, bottom, y / max(1, height - 1))
    return strip.resize((width, height), Image.Resampling.BICUBIC)


def radial_glow(size: tuple[int, int], center: tuple[int, int], radius: int, color: tuple[int, int, int], alpha: int) -> Image.Image:
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    x, y = center
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(*color, alpha))
    return overlay.filter(ImageFilter.GaussianBlur(radius / 3))


def tracked_width(draw: ImageDraw.ImageDraw, text: str, fnt: ImageFont.FreeTypeFont, tracking: int) -> float:
    if not text:
        return 0
    return sum(draw.textlength(ch, font=fnt) for ch in text) + tracking * max(0, len(text) - 1)


def draw_tracked(
    draw: ImageDraw.ImageDraw,
    xy: tuple[float, float],
    text: str,
    fnt: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int],
    tracking: int = 0,
    anchor: str = "la",
) -> float:
    """Draw text with letter spacing. anchor is the first char's anchor."""
    x, y = xy
    # Handle common anchors manually for the first character.
    if anchor[0] == "m":
        x -= tracked_width(draw, text, fnt, tracking) / 2
    elif anchor[0] == "r":
        x -= tracked_width(draw, text, fnt, tracking)
    if anchor[1] == "m":
        # Approximate vertical centering using ascent/descent.
        bbox = draw.textbbox((0, 0), "Ag", font=fnt)
        h = bbox[3] - bbox[1]
        y -= h / 2
    elif anchor[1] == "a":
        bbox = draw.textbbox((0, 0), "Ag", font=fnt)
        y -= bbox[1]
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + tracking
    return x


def pill(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    text: str,
    fnt: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int],
    text_fill: tuple[int, int, int],
    pad_x: int = 14,
    pad_y: int = 7,
    tracking: int = 1,
) -> tuple[float, float, float, float]:
    width = tracked_width(draw, text, fnt, tracking) + pad_x * 2
    bbox = draw.textbbox((0, 0), "Ag", font=fnt)
    height = bbox[3] - bbox[1] + pad_y * 2
    draw.rounded_rectangle((x, y, x + width, y + height), radius=height / 2, fill=fill, outline=outline, width=1)
    draw_tracked(draw, (x + pad_x, y + pad_y), text, fnt, text_fill, tracking=tracking, anchor="la")
    return x, y, width, height


def mohawk_crest(
    size: tuple[int, int],
    box: tuple[int, int, int, int],
    accent: tuple[int, int, int] = AMBER,
    detail: bool = True,
) -> Image.Image:
    """A jagged mohawk/lightning crest with a teal gradient and amber highlights."""
    w, h = size
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    mask = Image.new("L", size, 0)
    md = ImageDraw.Draw(mask)

    x0, y0, x1, y1 = box
    cw, ch = x1 - x0, y1 - y0
    # A heraldic mohawk: a baseline with jagged spikes, leaning slightly right.
    pts = [
        (x0 + cw * 0.06, y0 + ch * 0.94),
        (x0 + cw * 0.12, y0 + ch * 0.72),
        (x0 + cw * 0.20, y0 + ch * 0.55),
        (x0 + cw * 0.25, y0 + ch * 0.66),
        (x0 + cw * 0.34, y0 + ch * 0.40),
        (x0 + cw * 0.40, y0 + ch * 0.60),
        (x0 + cw * 0.49, y0 + ch * 0.22),
        (x0 + cw * 0.55, y0 + ch * 0.48),
        (x0 + cw * 0.64, y0 + ch * 0.30),
        (x0 + cw * 0.69, y0 + ch * 0.56),
        (x0 + cw * 0.79, y0 + ch * 0.38),
        (x0 + cw * 0.84, y0 + ch * 0.62),
        (x0 + cw * 0.94, y0 + ch * 0.50),
        (x0 + cw * 1.00, y0 + ch * 0.94),
    ]
    md.polygon(pts, fill=255)

    # Gradient fill inside the crest silhouette.
    fill = vertical_gradient(w, h, (45, 212, 191), (13, 110, 105)).convert("RGBA")
    crest = Image.new("RGBA", size, (0, 0, 0, 0))
    crest.paste(fill, (0, 0), mask)
    overlay = Image.alpha_composite(overlay, crest)

    # Amber spine/highlights along selected spikes.
    d = ImageDraw.Draw(overlay)
    highlight = [
        (x0 + cw * 0.34, y0 + ch * 0.40),
        (x0 + cw * 0.40, y0 + ch * 0.60),
        (x0 + cw * 0.49, y0 + ch * 0.22),
        (x0 + cw * 0.55, y0 + ch * 0.48),
    ]
    d.line(highlight, fill=(*accent, 235), width=max(3, int(ch * 0.018)), joint="curve")
    highlight2 = [
        (x0 + cw * 0.64, y0 + ch * 0.30),
        (x0 + cw * 0.69, y0 + ch * 0.56),
        (x0 + cw * 0.79, y0 + ch * 0.38),
        (x0 + cw * 0.84, y0 + ch * 0.62),
    ]
    d.line(highlight2, fill=(*accent, 190), width=max(2, int(ch * 0.012)), joint="curve")

    # Base rule and a few circuit ticks.
    if detail:
        d.line((x0 + cw * 0.04, y0 + ch * 0.95, x0 + cw * 0.98, y0 + ch * 0.95), fill=(226, 232, 240, 120), width=2)
        for fx in (0.18, 0.46, 0.72, 0.90):
            px = x0 + cw * fx
            d.line((px, y0 + ch * 0.94, px, y0 + ch * 0.99), fill=(*accent, 220), width=3)
            d.ellipse((px - 4, y0 + ch * 0.99 - 4, px + 4, y0 + ch * 0.99 + 4), fill=(248, 250, 252, 240))
    return overlay


def make_background_simple(size: tuple[int, int]) -> Image.Image:
    """Avatar-safe background: no edge traces or fine grid decoration."""
    w, h = size
    img = vertical_gradient(w, h, (6, 15, 30), (11, 29, 51)).convert("RGBA")
    img = Image.alpha_composite(img, radial_glow((w, h), (int(w * 0.5), int(h * 0.55)), int(w * 0.55), (13, 148, 136), 50))
    return img


def make_background(size: tuple[int, int]) -> Image.Image:
    w, h = size
    img = vertical_gradient(w, h, (6, 15, 30), (11, 29, 51)).convert("RGBA")
    # Faint blueprint grid.
    grid = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grid)
    for x in range(0, w, 40):
        gd.line((x, 0, x, h), fill=(148, 163, 184, 10), width=1)
    for y in range(0, h, 40):
        gd.line((0, y, w, y), fill=(148, 163, 184, 10), width=1)
    img = Image.alpha_composite(img, grid)

    # Glows.
    img = Image.alpha_composite(img, radial_glow((w, h), (int(w * 0.18), int(h * 0.92)), int(max(w, h) * 0.55), (13, 148, 136), 55))
    img = Image.alpha_composite(img, radial_glow((w, h), (int(w * 0.92), int(h * 0.18)), int(max(w, h) * 0.42), (245, 158, 11), 32))
    # A few circuit traces.
    traces = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(traces)
    td.line((int(w * 0.72), 0, int(w * 0.72), int(h * 0.38)), fill=(45, 212, 191, 45), width=2)
    td.line((int(w * 0.72), int(h * 0.22), int(w * 0.86), int(h * 0.22)), fill=(45, 212, 191, 45), width=2)
    td.line((int(w * 0.86), int(h * 0.22), int(w * 0.86), int(h * 0.52)), fill=(245, 158, 11, 35), width=2)
    for x, y in ((int(w * 0.72), int(h * 0.22)), (int(w * 0.86), int(h * 0.52))):
        td.ellipse((x - 4, y - 4, x + 4, y + 4), fill=(248, 250, 252, 120))
    img = Image.alpha_composite(img, traces)
    return img


def draw_header(draw: ImageDraw.ImageDraw, w: int, company_size: int = 18, city_size: int = 14) -> None:
    # Mark.
    draw.rounded_rectangle((58, 44, 104, 90), radius=16, fill=(13, 148, 136, 235), outline=(45, 212, 191, 255), width=2)
    # Simple mohawk glyph in the mark.
    d = draw
    d.polygon([(72, 78), (78, 58), (84, 72), (90, 50), (95, 74)], fill=(248, 250, 252, 255))
    d.line((70, 82, 98, 82), fill=(248, 250, 252, 220), width=3)

    fnt = font(FONT_SANS_BOLD, company_size)
    draw_tracked(draw, (120, 48), "SOVEREIGN MOHAWK PROTO LLC", fnt, (226, 232, 240, 255), tracking=2, anchor="la")
    fnt2 = font(FONT_SANS, city_size)
    draw.text((122, 76), "Seattle, Washington", font=fnt2, fill=MUTED + (255,))


def draw_title(draw: ImageDraw.ImageDraw, x: int, y: int, scale: float = 1.0) -> None:
    f1 = font(FONT_SANS_BOLD, int(92 * scale))
    f2 = font(FONT_SANS_BOLD, int(92 * scale))
    # Soft shadow.
    draw.text((x + 3, y + 4), "MOHAWK", font=f1, fill=(2, 6, 23, 220))
    draw.text((x + 3, y + 104 * scale), "FABRIC", font=f2, fill=(2, 6, 23, 220))
    draw.text((x, y), "MOHAWK", font=f1, fill=(248, 250, 252, 255))
    draw.text((x, y + 104 * scale), "FABRIC", font=f2, fill=(45, 212, 191, 255))


def badge(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    text: str,
    fnt: ImageFont.FreeTypeFont,
    fill: tuple[int, int, int, int],
    outline: tuple[int, int, int, int],
    text_fill: tuple[int, int, int],
    pad_x: int = 14,
    pad_y: int = 7,
) -> tuple[float, float, float, float]:
    tw = draw.textlength(text, font=fnt)
    bbox = draw.textbbox((0, 0), "Ag", font=fnt)
    th = bbox[3] - bbox[1]
    width = tw + pad_x * 2
    height = th + pad_y * 2
    draw.rounded_rectangle((x, y, x + width, y + height), radius=height / 2, fill=fill, outline=outline, width=1)
    draw.text((x + pad_x, y + pad_y), text, font=fnt, fill=text_fill)
    return x, y, width, height


def draw_badges(draw: ImageDraw.ImageDraw, x: int, y: int, scale: float = 1.0) -> None:
    f = font(FONT_SANS_BOLD, int(14 * scale))
    items = [
        ("APACHE-2.0 CORE", (15, 23, 42, 210), (45, 212, 191, 220), (226, 232, 240, 255)),
        ("AGPL PLUGIN SEPARATE", (15, 23, 42, 210), (245, 158, 11, 230), (251, 191, 36, 255)),
        ("PHASE 2 VERIFIED", (15, 23, 42, 210), (45, 212, 191, 255), (240, 253, 250, 255)),
        ("FL BETA IN PROGRESS", (30, 41, 59, 235), (148, 163, 184, 220), (226, 232, 240, 255)),
    ]
    # Two per row, left column only; the crest/QR occupy the right side.
    for i, (text, fill, outline, text_fill) in enumerate(items):
        cx = x + (i % 2) * int(360 * scale)
        cy = y + (i // 2) * int(42 * scale)
        badge(draw, cx, cy, text, f, fill, outline, text_fill, pad_x=15, pad_y=6)


def draw_qr(base: Image.Image, draw: ImageDraw.ImageDraw, x: int, y: int, url: str, scale: float = 1.0) -> None:
    # White card with a quiet zone; the QR itself stays high contrast.
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=4, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color=(15, 23, 42), back_color="white").convert("RGB")
    # Card and soft shadow.
    card_w = int(img.width * 1.18)
    card_h = int(img.height * 1.18)
    draw.rounded_rectangle((x - 8, y - 8, x + card_w + 8, y + card_h + 8), radius=18, fill=(248, 250, 252, 245))
    draw.rounded_rectangle((x - 8, y - 8, x + card_w + 8, y + card_h + 8), radius=18, outline=(45, 212, 191, 180), width=2)
    draw.text((x + 4, y - 26), "SCAN FOR THE REPO", font=font(FONT_SANS_BOLD, int(14 * scale)), fill=(203, 213, 225, 255))
    px = x + (card_w - img.width) // 2
    py = y + (card_h - img.height) // 2
    base.paste(img, (px, py))


def draw_footer(draw: ImageDraw.ImageDraw, w: int, y: int, scale: float = 1.0) -> None:
    draw.text((64, y), "github.com/rwilliamspbg-ops/Mohawk-Fabric", font=font(FONT_MONO, int(22 * scale)), fill=(226, 232, 240, 255))
    draw.text((64, y + 34 * scale), "Public repository  ·  Apache-2.0 core  ·  AGPL plugin separate", font=font(FONT_SANS, int(15 * scale)), fill=(100, 116, 139, 255))


def render_og(path: Path) -> None:
    w, h = 1200, 630
    img = make_background((w, h))
    draw = ImageDraw.Draw(img, "RGBA")
    draw_header(draw, w)
    draw_title(draw, 64, 132, scale=1.0)
    draw.text((68, 350), "Verified local inference fabric", font=font(FONT_SANS_BOLD, 34), fill=(226, 232, 240, 255))
    draw.text((68, 398), "Ghostlink engine  ·  split inference  ·  FL Beta", font=font(FONT_SANS, 22), fill=MUTED + (255,))
    draw_badges(draw, 64, 444, scale=1.0)
    draw_footer(draw, w, 552, scale=1.0)
    # Crest on the right, above the QR.
    crest = mohawk_crest((w, h), (820, 10, 1140, 280), accent=AMBER, detail=False)
    img = Image.alpha_composite(img, crest)
    draw = ImageDraw.Draw(img, "RGBA")
    draw_qr(img, draw, 900, 370, "https://github.com/rwilliamspbg-ops/Mohawk-Fabric", scale=1.0)
    # A thin top/bottom accent.
    draw.rectangle((0, 0, w, 6), fill=(45, 212, 191, 220))
    draw.rectangle((0, h - 6, w, h), fill=(245, 158, 11, 160))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "PNG", optimize=True)


def render_banner(path: Path) -> None:
    w, h = 1600, 600
    img = make_background((w, h))
    draw = ImageDraw.Draw(img, "RGBA")
    draw_header(draw, w, company_size=20, city_size=15)
    draw_title(draw, 76, 100, scale=1.10)
    draw.text((80, 350), "Verified local inference fabric", font=font(FONT_SANS_BOLD, 40), fill=(226, 232, 240, 255))
    draw.text((80, 404), "Ghostlink engine  ·  split inference  ·  FL Beta", font=font(FONT_SANS, 26), fill=MUTED + (255,))
    draw_badges(draw, 80, 450, scale=1.05)
    draw.text((80, 540), "github.com/rwilliamspbg-ops/Mohawk-Fabric", font=font(FONT_MONO, 24), fill=(226, 232, 240, 255))
    crest = mohawk_crest((w, h), (1180, 90, 1510, 470), accent=AMBER)
    img = Image.alpha_composite(img, crest)
    draw = ImageDraw.Draw(img, "RGBA")
    draw.rectangle((0, 0, w, 8), fill=(45, 212, 191, 220))
    draw.rectangle((0, h - 8, w, h), fill=(245, 158, 11, 150))
    path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "PNG", optimize=True)


def render_avatar(path: Path) -> None:
    w = h = 512
    img = make_background_simple((w, h))
    draw = ImageDraw.Draw(img, "RGBA")
    # A balanced monogram mark: outer ring, dark field, small mohawk accent.
    draw.ellipse((88, 88, 424, 424), fill=(13, 148, 136, 235), outline=(45, 212, 191, 255), width=4)
    draw.ellipse((112, 112, 400, 400), fill=(6, 15, 30, 255))
    draw.text((256, 256), "MF", font=font(FONT_SANS_BOLD, 140), fill=(248, 250, 252, 255), anchor="mm")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.convert("RGB").save(path, "PNG", optimize=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--outdir", type=Path, default=OUT)
    args = parser.parse_args()
    args.outdir.mkdir(parents=True, exist_ok=True)
    render_og(args.outdir / "mohawk-fabric-og.png")
    render_banner(args.outdir / "mohawk-fabric-banner.png")
    render_avatar(args.outdir / "mohawk-fabric-avatar.png")
    print(f"wrote social images to {args.outdir}")


if __name__ == "__main__":
    main()