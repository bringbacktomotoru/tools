#!/usr/bin/env python3
"""Generate authentic Sanrio *Tomotoru* character body & costume textures.

Produces 512x512 RGBA PNG atlases matching the game's UV layout contract:
  - (0..256, 0..256)     Head & ears base (smooth fur/skin gradient, no face)
  - (256..384, 0..128)   Ears / hood / hat / hair accent
  - (0..128, 256..512)   Torso / outfit front
  - (128..256, 256..512) Torso / outfit back
  - (256..384, 128..256) Arms / sleeves
  - (256..384, 256..384) Legs / feet / tail
  - (384..512, 0..256)   Hands (also bound as hand_tex for paR.pm / paL.pm)
  - (384..512, 256..512) Accessory / bow / beret / ribbon

Outputs:
  - 11 default textures:
      tools/tools/assets/curated/res/clothes/default/tex/{key}.png
  - Starter alternate costume textures matching costumes.conf.sq:
      Tshirt_simple_pink/tex/{key}_pink.png       (5 starters)
      Tshirt_simple_blue/tex/{key}_blue.png       (5 starters)
      Tshirt_simple_purple/tex/{key}_purple.png   (5 starters)
      Tshirt_simple_orange/tex/kitty_orange.png   (defined in costumes.conf.sq)
      Tshirt_kyaraface/tex/{key}.png              (kitty, mymelo, cinnamon)

Colors are sampled from the official Tomotoru 3D portraits (a-0108/453..456),
bringbacktomotoru.github.io/images/tomotoru-characters.jpg, and the game's
curated ss_chara_icon badges.
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ASSETS_DIR = Path(__file__).resolve().parent
CURATED_DIR = ASSETS_DIR / "curated"

# Render internally at 2x resolution for crisp anti-aliased artwork, then
# downsample with LANCZOS to the exact 512x512 engine atlas size.
SIZE = 512
SS = 2
W = SIZE * SS
H = SIZE * SS

RGB = tuple[int, int, int]
RGBA = tuple[int, int, int, int]

STARTERS = ("kitty", "mymelo", "purin", "cinnamon", "keroppi")


@dataclass(frozen=True)
class CharaPalette:
    key: str
    head_top: RGB
    head_mid: RGB
    head_shadow: RGB
    hand_light: RGB
    hand_mid: RGB
    hand_shadow: RGB
    sleeve_top: RGB
    sleeve_shadow: RGB
    foot_top: RGB
    foot_shadow: RGB
    accent_main: RGB
    accent_light: RGB
    accent_shadow: RGB
    line_color: RGB = (122, 96, 86)


PALETTES: dict[str, CharaPalette] = {
    "kitty": CharaPalette(
        key="kitty",
        head_top=(255, 253, 254),
        head_mid=(251, 246, 248),
        head_shadow=(218, 210, 228),
        hand_light=(255, 253, 254),
        hand_mid=(250, 244, 247),
        hand_shadow=(218, 210, 227),
        sleeve_top=(255, 234, 110),
        sleeve_shadow=(236, 198, 72),
        foot_top=(253, 249, 251),
        foot_shadow=(220, 208, 225),
        accent_main=(238, 120, 126),   # Tomotoru coral-red bow
        accent_light=(255, 174, 178),
        accent_shadow=(202, 84, 92),
    ),
    "mymelo": CharaPalette(
        key="mymelo",
        head_top=(255, 202, 216),
        head_mid=(248, 168, 190),
        head_shadow=(218, 134, 162),
        hand_light=(255, 252, 253),
        hand_mid=(249, 242, 246),
        hand_shadow=(216, 206, 224),
        sleeve_top=(255, 252, 254),
        sleeve_shadow=(224, 212, 228),
        foot_top=(253, 247, 250),
        foot_shadow=(218, 206, 224),
        accent_main=(248, 166, 188),
        accent_light=(255, 216, 228),
        accent_shadow=(214, 128, 154),
    ),
    "purin": CharaPalette(
        key="purin",
        head_top=(255, 248, 196),
        head_mid=(252, 237, 160),
        head_shadow=(228, 204, 140),
        hand_light=(255, 249, 198),
        hand_mid=(250, 235, 158),
        hand_shadow=(224, 198, 136),
        sleeve_top=(255, 243, 174),
        sleeve_shadow=(228, 200, 130),
        foot_top=(253, 239, 166),
        foot_shadow=(220, 192, 124),
        accent_main=(138, 82, 46),     # Chocolate-brown beret
        accent_light=(172, 114, 72),
        accent_shadow=(92, 50, 26),
    ),
    "cinnamon": CharaPalette(
        key="cinnamon",
        head_top=(255, 255, 255),
        head_mid=(249, 249, 255),
        head_shadow=(210, 215, 236),
        hand_light=(255, 255, 255),
        hand_mid=(248, 248, 254),
        hand_shadow=(210, 215, 236),
        sleeve_top=(254, 254, 255),
        sleeve_shadow=(214, 218, 238),
        foot_top=(251, 251, 255),
        foot_shadow=(208, 214, 238),
        accent_main=(146, 208, 246),   # Sky-blue bow / sparkle
        accent_light=(208, 238, 255),
        accent_shadow=(106, 172, 218),
    ),
    "keroppi": CharaPalette(
        key="keroppi",
        head_top=(204, 240, 132),
        head_mid=(176, 224, 104),
        head_shadow=(136, 186, 78),
        hand_light=(206, 240, 134),
        hand_mid=(176, 224, 104),
        hand_shadow=(136, 186, 78),
        sleeve_top=(184, 230, 110),
        sleeve_shadow=(140, 188, 78),
        foot_top=(178, 226, 108),
        foot_shadow=(130, 178, 74),
        accent_main=(102, 74, 64),     # Warm dark cocoa bow tie
        accent_light=(146, 114, 102),
        accent_shadow=(68, 46, 40),
    ),
    "kiki": CharaPalette(
        key="kiki",
        head_top=(255, 240, 226),
        head_mid=(252, 228, 208),
        head_shadow=(228, 194, 174),
        hand_light=(255, 242, 228),
        hand_mid=(250, 224, 202),
        hand_shadow=(224, 190, 168),
        sleeve_top=(255, 254, 255),
        sleeve_shadow=(216, 228, 242),
        foot_top=(252, 228, 206),
        foot_shadow=(224, 190, 168),
        accent_main=(156, 208, 246),   # Pastel sky-blue hair
        accent_light=(202, 234, 255),
        accent_shadow=(116, 172, 218),
    ),
    "lala": CharaPalette(
        key="lala",
        head_top=(255, 240, 228),
        head_mid=(252, 226, 208),
        head_shadow=(228, 194, 176),
        hand_light=(255, 242, 230),
        hand_mid=(250, 224, 204),
        hand_shadow=(224, 190, 172),
        sleeve_top=(255, 228, 238),
        sleeve_shadow=(234, 192, 210),
        foot_top=(252, 226, 208),
        foot_shadow=(224, 190, 172),
        accent_main=(248, 178, 198),   # Pastel blush-pink hair
        accent_light=(255, 220, 232),
        accent_shadow=(214, 138, 164),
    ),
    "pocha": CharaPalette(
        key="pocha",
        head_top=(255, 255, 255),
        head_mid=(248, 247, 249),
        head_shadow=(214, 214, 224),
        hand_light=(255, 255, 255),
        hand_mid=(248, 247, 249),
        hand_shadow=(214, 214, 224),
        sleeve_top=(234, 72, 74),      # Sporty red t-shirt sleeves
        sleeve_shadow=(188, 44, 48),
        foot_top=(253, 251, 253),
        foot_shadow=(212, 212, 222),
        accent_main=(54, 46, 48),      # Velvety black-espresso ears
        accent_light=(96, 86, 90),
        accent_shadow=(30, 24, 26),
    ),
    "mell": CharaPalette(
        key="mell",
        head_top=(255, 254, 249),
        head_mid=(250, 245, 236),
        head_shadow=(226, 214, 208),
        hand_light=(255, 254, 250),
        hand_mid=(250, 245, 236),
        hand_shadow=(224, 212, 206),
        sleeve_top=(255, 252, 246),
        sleeve_shadow=(228, 216, 210),
        foot_top=(253, 248, 242),
        foot_shadow=(224, 210, 204),
        accent_main=(246, 178, 192),   # Soft blush bunny accent
        accent_light=(255, 222, 228),
        accent_shadow=(216, 142, 160),
    ),
    "ribon": CharaPalette(
        key="ribon",
        head_top=(255, 220, 230),
        head_mid=(250, 192, 210),
        head_shadow=(224, 152, 178),
        hand_light=(255, 222, 232),
        hand_mid=(250, 192, 210),
        hand_shadow=(222, 150, 178),
        sleeve_top=(255, 210, 224),
        sleeve_shadow=(226, 162, 186),
        foot_top=(253, 200, 218),
        foot_shadow=(220, 152, 178),
        accent_main=(236, 78, 140),    # Hot-pink / magenta bow & dress
        accent_light=(255, 142, 186),
        accent_shadow=(190, 46, 104),
    ),
    "mello": CharaPalette(
        key="mello",
        head_top=(234, 214, 190),
        head_mid=(218, 194, 166),
        head_shadow=(186, 158, 134),
        hand_light=(236, 216, 192),
        hand_mid=(218, 194, 166),
        hand_shadow=(184, 156, 132),
        sleeve_top=(228, 204, 178),
        sleeve_shadow=(188, 162, 138),
        foot_top=(226, 202, 176),
        foot_shadow=(184, 156, 132),
        accent_main=(226, 62, 60),     # Bright warm-red hood
        accent_light=(248, 118, 112),
        accent_shadow=(176, 36, 38),
    ),
}


def _lerp_rgb(c1: RGB, c2: RGB, t: np.ndarray) -> np.ndarray:
    t = np.clip(t, 0.0, 1.0)[..., None]
    a = np.array(c1, dtype=np.float32)
    b = np.array(c2, dtype=np.float32)
    return a * (1.0 - t) + b * t


def _mix(c1: RGB, c2: RGB, t: float) -> RGB:
    return tuple(int(round(c1[i] * (1.0 - t) + c2[i] * t)) for i in range(3))


def _soft_radial_glow(
    img: Image.Image,
    cx_f: float,
    cy_f: float,
    rx_f: float,
    ry_f: float,
    color: RGB,
    strength: float = 0.65,
    power: float = 2.0,
) -> Image.Image:
    """Blend a pure, halo-free elliptical Gaussian glow directly onto an RGBA image."""
    arr = np.array(img, dtype=np.float32)
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / max(1, w - 1)
    yn = yy / max(1, h - 1)
    d2 = ((xn - cx_f) / rx_f) ** 2 + ((yn - cy_f) / ry_f) ** 2
    mask = np.exp(-(d2 ** (power * 0.5)) * 1.45) * strength
    col = np.array(color, dtype=np.float32)
    arr[..., :3] = arr[..., :3] * (1.0 - mask[..., None]) + col * mask[..., None]
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")


def _make_region_gradient(
    w: int,
    h: int,
    top: RGB,
    mid: RGB,
    bottom: RGB,
    radial_ao: float = 0.25,
    highlight_xy: tuple[float, float] = (0.45, 0.28),
    highlight_strength: float = 0.14,
) -> Image.Image:
    """Create a silky pastel vertical + radial gradient matching Tomotoru 3D lighting."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    yn = yy / max(1, h - 1)
    xn = xx / max(1, w - 1)

    upper = _lerp_rgb(top, mid, np.clip(yn / 0.58, 0.0, 1.0))
    lower = _lerp_rgb(mid, bottom, np.clip((yn - 0.58) / 0.42, 0.0, 1.0))
    rgb = np.where((yn <= 0.58)[..., None], upper, lower)

    # Soft spherical ambient occlusion near edges
    dx = (xn - 0.5) * 2.0
    dy = (yn - 0.46) * 2.0
    r2 = np.clip(dx * dx + dy * dy, 0.0, 1.6)
    ao = np.clip((r2 - 0.35) / 1.15, 0.0, 1.0) * radial_ao
    shadow_col = np.array(bottom, dtype=np.float32)
    rgb = rgb * (1.0 - ao[..., None]) + shadow_col * ao[..., None]

    # Gentle plush crown specular highlight
    hx = (xn - highlight_xy[0]) * 1.9
    hy = (yn - highlight_xy[1]) * 2.1
    hl = np.exp(-(hx * hx + hy * hy) * 2.6) * highlight_strength
    rgb = rgb * (1.0 - hl[..., None]) + 255.0 * hl[..., None]

    rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    alpha = np.full((h, w, 1), 255, dtype=np.uint8)
    return Image.fromarray(np.concatenate([rgb, alpha], axis=2), mode="RGBA")


def _make_cylinder_gradient(w: int, h: int, top: RGB, shadow: RGB, vertical_ao: float = 0.22) -> Image.Image:
    """Soft left-to-right cylindrical shading with gentle top highlight and bottom AO."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    xn = xx / max(1, w - 1)
    yn = yy / max(1, h - 1)

    side = np.abs(xn - 0.5) * 2.0
    t = np.clip(side * side * 0.8 + yn * yn * vertical_ao, 0.0, 1.0)
    rgb = _lerp_rgb(top, shadow, t)

    # Soft sheen band slightly left of center
    hl = np.exp(-((xn - 0.38) * 3.1) ** 2) * (1.0 - yn * 0.45) * 0.14
    rgb = rgb * (1.0 - hl[..., None]) + 255.0 * hl[..., None]
    rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    alpha = np.full((h, w, 1), 255, dtype=np.uint8)
    return Image.fromarray(np.concatenate([rgb, alpha], axis=2), mode="RGBA")


def _paste_region(canvas: Image.Image, img: Image.Image, x0: int, y0: int) -> None:
    canvas.paste(img, (x0 * SS, y0 * SS))


def _draw_five_point_star(
    d: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    r_out: float,
    r_in: float,
    fill: RGBA,
    outline: RGBA | None = None,
    width: int = 0,
    rot_deg: float = -90.0,
) -> None:
    pts = []
    for i in range(10):
        ang = math.radians(rot_deg + i * 36.0)
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    d.polygon(pts, fill=fill)
    if outline and width > 0:
        d.line(pts + [pts[0]], fill=outline, width=width, joint="curve")


def _draw_heart(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill: RGBA, outline: RGBA | None = None, width: int = 0) -> None:
    pts = []
    for deg in range(0, 360, 8):
        t = math.radians(deg)
        x = 16.0 * (math.sin(t) ** 3)
        y = -(13.0 * math.cos(t) - 5.0 * math.cos(2 * t) - 2.0 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((cx + x * r / 16.0, cy + y * r / 16.0))
    d.polygon(pts, fill=fill)
    if outline and width > 0:
        d.line(pts + [pts[0]], fill=outline, width=width, joint="curve")


def _alpha_draw(img: Image.Image, fn) -> None:
    """Draw semi-transparent strokes cleanly via alpha_composite so img stays opaque."""
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(overlay, "RGBA")
    fn(d)
    img.alpha_composite(overlay)


def _draw_soft_bow(
    size: int,
    main: RGB,
    light: RGB,
    shadow: RGB,
    polka_white: bool = False,
    bow_tie: bool = False,
    bg_color: RGB | None = None,
) -> Image.Image:
    """Paint a plush sculpted Sanrio bow with soft halo-free 3D shading."""
    bg = bg_color if bg_color else _mix(main, (255, 255, 255), 0.30)
    bg_hi = _mix(bg, (255, 255, 255), 0.25)
    bg_lo = _mix(bg, shadow, 0.22)
    tile = _make_region_gradient(size, size, bg_hi, bg, bg_lo, radial_ao=0.22, highlight_strength=0.14)

    cx, cy = size * 0.5, size * 0.5
    y_spread = 0.22 * size if bow_tie else 0.28 * size

    # Halo-free soft ambient shadow under the bow
    tile = _soft_radial_glow(tile, 0.50, 0.57, 0.40, 0.24, _mix(bg_lo, shadow, 0.55), strength=0.45, power=2.2)

    # Render bow loop mask cleanly in numpy for silky velvety loop gradients
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    xn = xx / max(1, size - 1)
    yn = yy / max(1, size - 1)
    ry = (y_spread / size) * 0.96

    def _paint_loop(img: Image.Image, lcx: float, sign: float) -> Image.Image:
        arr = np.array(img, dtype=np.float32)
        dx = (xn - lcx) / 0.245
        dy = (yn - 0.50) / ry
        d2 = dx * dx + dy * dy
        # Crisp anti-aliased silhouette
        edge = np.clip((1.0 - np.sqrt(d2)) * (size * 0.14), 0.0, 1.0)
        # Soft dome + upper-outer plush sheen + lower warm shadow
        dome = np.clip(1.0 - d2 * 0.55, 0.0, 1.0)
        t_hl = np.exp(-(((xn - (lcx + sign * 0.03)) / 0.14) ** 2 + ((yn - 0.37) / 0.11) ** 2)) * 0.58
        t_sh = np.clip((yn - 0.52) / 0.24, 0.0, 1.0) * 0.45 + (1.0 - dome) * 0.28
        col = np.array(main, dtype=np.float32)[None, None, :] * (1.0 - t_sh[..., None]) + np.array(shadow, dtype=np.float32)[None, None, :] * t_sh[..., None]
        col = col * (1.0 - t_hl[..., None]) + np.array(light, dtype=np.float32)[None, None, :] * t_hl[..., None]
        # Subtle outer seam rim
        rim = np.clip((np.sqrt(d2) - 0.87) / 0.13, 0.0, 1.0) * 0.38
        col = col * (1.0 - rim[..., None]) + np.array(shadow, dtype=np.float32)[None, None, :] * rim[..., None]
        arr[..., :3] = arr[..., :3] * (1.0 - edge[..., None]) + col * edge[..., None]
        return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")

    tile = _paint_loop(tile, 0.295, -1.0)
    tile = _paint_loop(tile, 0.705, 1.0)

    def _draw_pleats(d: ImageDraw.ImageDraw) -> None:
        # Soft inner fabric pleats radiating from center knot
        for sign in (-1, 1):
            for dy_f in (-0.055, 0.055):
                d.line(
                    (cx + sign * size * 0.10, cy + dy_f * size * 0.35, cx + sign * size * 0.27, cy + dy_f * size * 1.15),
                    fill=shadow + (135,),
                    width=max(2, int(size * 0.015)),
                )
        if polka_white:
            dots = [
                (0.20, 0.38), (0.31, 0.33), (0.24, 0.52), (0.34, 0.61), (0.17, 0.60),
                (0.80, 0.38), (0.69, 0.33), (0.76, 0.52), (0.66, 0.61), (0.83, 0.60),
            ]
            r = size * 0.036
            for px, py in dots:
                d.ellipse((px * size - r, py * size - r, px * size + r, py * size + r), fill=(255, 255, 255, 240))

    _alpha_draw(tile, _draw_pleats)

    # Center sculpted knot painted with smooth radial shading
    krx = 0.115 if bow_tie else 0.145
    kry = 0.135 if bow_tie else 0.175
    tile = _soft_radial_glow(tile, 0.50, 0.535, krx * 1.25, kry * 1.15, shadow, strength=0.35, power=2.0)
    arr = np.array(tile, dtype=np.float32)
    dx = (xn - 0.50) / krx
    dy = (yn - 0.50) / kry
    d2 = dx * dx + dy * dy
    edge = np.clip((1.0 - np.sqrt(d2)) * (size * 0.15), 0.0, 1.0)
    t_hl = np.exp(-(((xn - 0.46) / (krx * 0.65)) ** 2 + ((yn - 0.41) / (kry * 0.55)) ** 2)) * 0.68
    t_sh = np.clip((yn - 0.51) / (kry * 1.2), 0.0, 1.0) * 0.45
    col = np.array(main, dtype=np.float32)[None, None, :] * (1.0 - t_sh[..., None]) + np.array(shadow, dtype=np.float32)[None, None, :] * t_sh[..., None]
    col = col * (1.0 - t_hl[..., None]) + np.array(light, dtype=np.float32)[None, None, :] * t_hl[..., None]
    rim = np.clip((np.sqrt(d2) - 0.85) / 0.15, 0.0, 1.0) * 0.42
    col = col * (1.0 - rim[..., None]) + np.array(shadow, dtype=np.float32)[None, None, :] * rim[..., None]
    arr[..., :3] = arr[..., :3] * (1.0 - edge[..., None]) + col * edge[..., None]
    tile = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8), mode="RGBA")

    if polka_white:
        d = ImageDraw.Draw(tile, "RGBA")
        dr = size * 0.030
        d.ellipse((cx - dr, cy - dr * 0.5, cx + dr, cy + dr * 1.5), fill=(255, 255, 255, 232))

    return tile


def _add_stitch_line(
    d: ImageDraw.ImageDraw,
    p0: tuple[float, float],
    p1: tuple[float, float],
    color: RGBA,
    dash: int = 10,
    gap: int = 7,
    width: int = 3,
) -> None:
    dx, dy = p1[0] - p0[0], p1[1] - p0[1]
    dist = math.hypot(dx, dy)
    if dist < 1:
        return
    ux, uy = dx / dist, dy / dist
    pos = 0.0
    while pos < dist:
        end = min(dist, pos + dash)
        d.line((p0[0] + ux * pos, p0[1] + uy * pos, p0[0] + ux * end, p0[1] + uy * end), fill=color, width=width)
        pos += dash + gap


def _paint_head(canvas: Image.Image, p: CharaPalette) -> None:
    """Head & ears base (0..256, 0..256): silky fur/skin/hood gradient, no face."""
    head = _make_region_gradient(
        256 * SS, 256 * SS, p.head_top, p.head_mid, p.head_shadow,
        radial_ao=0.28, highlight_xy=(0.44, 0.24), highlight_strength=0.16,
    )
    _paste_region(canvas, head, 0, 0)


def _paint_hands(canvas: Image.Image, p: CharaPalette) -> None:
    """Hands (384..512, 0..256): silky radial dome shading for paR.pm / paL.pm."""
    hand = _make_region_gradient(
        128 * SS, 256 * SS, p.hand_light, p.hand_mid, p.hand_shadow,
        radial_ao=0.24, highlight_xy=(0.46, 0.26), highlight_strength=0.16,
    )
    # Two smooth radial dome highlights (no hard circle edges)
    hand = _soft_radial_glow(hand, 0.50, 0.25, 0.34, 0.17, p.hand_light, strength=0.45, power=2.2)
    hand = _soft_radial_glow(hand, 0.50, 0.75, 0.34, 0.17, p.hand_light, strength=0.45, power=2.2)
    _paste_region(canvas, hand, 384, 0)


def _paint_sleeves(canvas: Image.Image, p: CharaPalette, top: RGB | None = None, shadow: RGB | None = None, cuff: RGB | None = None) -> None:
    """Arms / sleeves (256..384, 128..256)."""
    st = top if top else p.sleeve_top
    sh = shadow if shadow else p.sleeve_shadow
    img = _make_cylinder_gradient(128 * SS, 128 * SS, st, sh, vertical_ao=0.25)
    d = ImageDraw.Draw(img, "RGBA")
    if cuff:
        band_h = 16 * SS
        d.rectangle((0, 128 * SS - band_h, 128 * SS, 128 * SS), fill=cuff + (255,))
        d.line((0, 128 * SS - band_h, 128 * SS, 128 * SS - band_h), fill=_mix(sh, (255, 255, 255), 0.25) + (190,), width=2 * SS)
        _add_stitch_line(d, (6 * SS, 128 * SS - band_h - 6 * SS), (122 * SS, 128 * SS - band_h - 6 * SS), (255, 255, 255, 190))
    else:
        hem = 14 * SS
        _add_stitch_line(d, (6 * SS, 128 * SS - hem), (122 * SS, 128 * SS - hem), _mix(sh, (255, 255, 255), 0.38) + (145,))
    _paste_region(canvas, img, 256, 128)


def _paint_legs_feet(
    canvas: Image.Image,
    p: CharaPalette,
    pants_top: RGB | None = None,
    pants_shadow: RGB | None = None,
    cinnamon_swirl: bool = False,
    pocha_paws: bool = False,
) -> None:
    """Legs / feet / tail (256..384, 256..384)."""
    w, h = 128 * SS, 128 * SS
    img = Image.new("RGBA", (w, h), (255, 255, 255, 255))

    if pants_top and pants_shadow:
        legs = _make_cylinder_gradient(w, h // 2, pants_top, pants_shadow, vertical_ao=0.20)
        d_l = ImageDraw.Draw(legs, "RGBA")
        _add_stitch_line(d_l, (6 * SS, h // 2 - 8 * SS), (w - 6 * SS, h // 2 - 8 * SS), (255, 255, 255, 170), dash=8, gap=6, width=3)
        img.paste(legs, (0, 0))
        feet = _make_region_gradient(w, h // 2, p.foot_top, p.foot_top, p.foot_shadow, radial_ao=0.26, highlight_strength=0.14)
        img.paste(feet, (0, h // 2))
    else:
        img = _make_region_gradient(w, h, p.foot_top, p.foot_top, p.foot_shadow, radial_ao=0.26, highlight_strength=0.16)

    d = ImageDraw.Draw(img, "RGBA")
    if cinnamon_swirl:
        cx, cy = w * 0.5, h * 0.52
        pts = []
        for i in range(120):
            ang = i * 0.16
            rad = (i / 120.0) * w * 0.34
            pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        d.line(pts, fill=p.foot_shadow + (225,), width=int(6 * SS), joint="curve")
        pts_hl = [(x - 2 * SS, y - 2 * SS) for x, y in pts]
        d.line(pts_hl, fill=(255, 255, 255, 200), width=int(2.5 * SS), joint="curve")
    elif pocha_paws:
        cx, cy = w * 0.5, h * 0.72
        paw = (68, 56, 56, 225)
        d.ellipse((cx - 11 * SS, cy - 8 * SS, cx + 11 * SS, cy + 8 * SS), fill=paw)
        for ox, oy in ((-14, -14), (0, -18), (14, -14)):
            d.ellipse((cx + (ox - 5) * SS, cy + (oy - 5) * SS, cx + (ox + 5) * SS, cy + (oy + 5) * SS), fill=paw)

    _paste_region(canvas, img, 256, 256)


def _paint_padding_corner(canvas: Image.Image, p: CharaPalette, base: RGB | None = None, shadow: RGB | None = None) -> None:
    """Dedicated 64x64 detail swatches in (256..384, 384..512) (UV u=0.50..0.75, v=0.75..1.00).

    Sub-swatches (each 64x64 px in final 512x512 atlas, zero bleed):
      - detail_tl (256..320, 384..448): nose / keroppi sclera
      - detail_tr (320..384, 384..448): whiskers / inner-face white or cream fur
      - detail_bl (256..320, 448..512): solid bow accent swatch
      - detail_br (320..384, 448..512): clean base fur fill
    """
    b = base if base else p.foot_top
    sh = shadow if shadow else p.foot_shadow
    tile = _make_region_gradient(128 * SS, 128 * SS, _mix(b, (255, 255, 255), 0.18), b, sh, radial_ao=0.18, highlight_strength=0.08)
    sq = 64 * SS

    # detail_tl: iconic 3D nose color (or crisp white eye sclera for Keroppi)
    if p.key in ("kitty", "mymelo"):
        tl = _make_region_gradient(sq, sq, (255, 244, 152), (255, 220, 72), (232, 180, 44), radial_ao=0.18, highlight_xy=(0.42, 0.30), highlight_strength=0.22)
    elif p.key == "keroppi":
        tl = _make_region_gradient(sq, sq, (255, 255, 255), (254, 254, 254), (234, 236, 240), radial_ao=0.16, highlight_xy=(0.45, 0.28), highlight_strength=0.18)
    elif p.key == "pocha":
        tl = _make_region_gradient(sq, sq, (108, 94, 96), (56, 44, 46), (30, 22, 24), radial_ao=0.22, highlight_xy=(0.40, 0.28), highlight_strength=0.24)
    else:
        tl = _make_region_gradient(sq, sq, _mix(b, (255, 255, 255), 0.2), b, sh, radial_ao=0.16)
    tile.paste(tl, (0, 0))

    # detail_tr: whiskers (kitty) or crisp inner-face fur (mymelo/mello) or sclera (keroppi)
    if p.key == "kitty":
        tr = _make_region_gradient(sq, sq, (118, 86, 74), (94, 66, 56), (72, 48, 40), radial_ao=0.14, highlight_strength=0.06)
    elif p.key == "mymelo":
        tr = _make_region_gradient(sq, sq, (255, 255, 255), (252, 248, 250), (226, 218, 232), radial_ao=0.20, highlight_xy=(0.45, 0.28), highlight_strength=0.16)
    elif p.key == "mello":
        tr = _make_region_gradient(sq, sq, (244, 226, 204), (230, 208, 182), (200, 174, 150), radial_ao=0.20, highlight_xy=(0.45, 0.28), highlight_strength=0.14)
    elif p.key == "keroppi":
        tr = _make_region_gradient(sq, sq, (255, 255, 255), (254, 254, 254), (234, 236, 240), radial_ao=0.16, highlight_xy=(0.45, 0.28), highlight_strength=0.18)
    else:
        tr = _make_region_gradient(sq, sq, _mix(b, (255, 255, 255), 0.2), b, sh, radial_ao=0.16)
    tile.paste(tr, (sq, 0))

    # detail_bl: saturated solid bow/accent swatch (no pale corner bleed)
    bl = _make_region_gradient(sq, sq, p.accent_light, p.accent_main, p.accent_shadow, radial_ao=0.22, highlight_xy=(0.42, 0.28), highlight_strength=0.18)
    tile.paste(bl, (0, sq))

    _paste_region(canvas, tile, 256, 384)


def _paint_ear_accent(canvas: Image.Image, p: CharaPalette) -> None:
    """Ears / hood / hat / hair accent (256..384, 0..128) — completely halo-free."""
    w, h = 128 * SS, 128 * SS
    k = p.key

    if k == "kitty":
        img = _make_region_gradient(w, h, (255, 253, 254), (250, 244, 247), (222, 212, 228), radial_ao=0.22)
        img = _soft_radial_glow(img, 0.50, 0.54, 0.30, 0.33, (255, 198, 214), strength=0.78, power=2.4)
        img = _soft_radial_glow(img, 0.50, 0.54, 0.18, 0.22, (255, 224, 232), strength=0.45, power=2.0)
    elif k == "mymelo":
        img = _make_region_gradient(w, h, (255, 204, 218), (248, 166, 188), (216, 130, 158), radial_ao=0.24, highlight_xy=(0.45, 0.25))
        img = _soft_radial_glow(img, 0.50, 0.48, 0.34, 0.30, (255, 222, 232), strength=0.38, power=2.0)
    elif k == "purin":
        img = _make_region_gradient(w, h, (172, 114, 72), (138, 82, 46), (92, 50, 26), radial_ao=0.35, highlight_xy=(0.44, 0.28), highlight_strength=0.18)
        img = _soft_radial_glow(img, 0.45, 0.38, 0.34, 0.30, (186, 126, 80), strength=0.32, power=2.0)

        def _beret_brim(d: ImageDraw.ImageDraw) -> None:
            d.rectangle((0, 102 * SS, w, h), fill=(96, 52, 28, 185))
            _add_stitch_line(d, (8 * SS, 106 * SS), (120 * SS, 106 * SS), (176, 120, 76, 195), dash=8, gap=6, width=2)

        _alpha_draw(img, _beret_brim)
    elif k == "cinnamon":
        img = _make_region_gradient(w, h, (255, 255, 255), (249, 250, 255), (208, 216, 238), radial_ao=0.26)
        img = _soft_radial_glow(img, 0.50, 0.52, 0.32, 0.34, (226, 236, 252), strength=0.55, power=2.2)
    elif k == "keroppi":
        img = _make_region_gradient(w, h, (212, 244, 140), (176, 224, 104), (130, 180, 74), radial_ao=0.28, highlight_xy=(0.45, 0.25))
    elif k in ("kiki", "lala"):
        img = _make_region_gradient(w, h, p.accent_light, p.accent_main, p.accent_shadow, radial_ao=0.26, highlight_xy=(0.42, 0.22), highlight_strength=0.18)
    elif k == "pocha":
        img = _make_region_gradient(w, h, (88, 78, 82), (48, 40, 42), (24, 20, 22), radial_ao=0.34, highlight_xy=(0.42, 0.28), highlight_strength=0.16)
    elif k == "mell":
        img = _make_region_gradient(w, h, (255, 253, 248), (250, 244, 236), (226, 212, 206), radial_ao=0.22)
        d = ImageDraw.Draw(img, "RGBA")
        d.ellipse((24 * SS, 18 * SS, 104 * SS, 114 * SS), fill=(250, 204, 214, 232))
        for px, py in ((46, 42), (76, 38), (60, 62), (42, 82), (80, 78), (60, 98)):
            d.ellipse(((px - 6) * SS, (py - 6) * SS, (px + 6) * SS, (py + 6) * SS), fill=(255, 255, 255, 242))
    elif k == "ribon":
        img = _make_region_gradient(w, h, (255, 222, 232), (250, 190, 210), (222, 148, 176), radial_ao=0.22)
        d = ImageDraw.Draw(img, "RGBA")
        d.ellipse((22 * SS, 16 * SS, 106 * SS, 114 * SS), fill=(242, 128, 168, 236))
        for px, py in ((46, 38), (78, 36), (62, 56), (40, 74), (82, 72), (62, 94)):
            d.ellipse(((px - 6) * SS, (py - 6) * SS, (px + 6) * SS, (py + 6) * SS), fill=(255, 255, 255, 245))
    elif k == "mello":
        img = _make_region_gradient(w, h, (248, 106, 102), (226, 62, 60), (170, 32, 34), radial_ao=0.30, highlight_xy=(0.45, 0.24))
        d = ImageDraw.Draw(img, "RGBA")
        _add_stitch_line(d, (8 * SS, 110 * SS), (120 * SS, 110 * SS), (255, 222, 218, 190), dash=9, gap=6, width=3)
    else:
        img = _make_region_gradient(w, h, p.accent_light, p.accent_main, p.accent_shadow)

    _paste_region(canvas, img, 256, 0)


def _paint_accessory(canvas: Image.Image, p: CharaPalette) -> None:
    """Accessory / bow / beret / ribbon (384..512, 256..512)."""
    w, h = 128 * SS, 256 * SS
    sq = 128 * SS
    k = p.key

    if k == "kitty":
        # Rich coral-red bow fill so 3D bow loops stay vibrant with zero pale edge bleed
        top = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow, bg_color=(236, 114, 120))
        bot = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow, bg_color=(236, 114, 120))
    elif k == "purin":
        top = _make_region_gradient(sq, sq, (176, 118, 76), (138, 82, 46), (92, 50, 26), radial_ao=0.36, highlight_xy=(0.42, 0.30), highlight_strength=0.20)
        top = _soft_radial_glow(top, 0.44, 0.38, 0.35, 0.32, (190, 132, 86), strength=0.28, power=2.0)

        def _beret_top(d: ImageDraw.ImageDraw) -> None:
            d.ellipse((14 * SS, 14 * SS, 114 * SS, 114 * SS), outline=(104, 58, 30, 145), width=3 * SS)
            d.ellipse((54 * SS, 54 * SS, 74 * SS, 74 * SS), fill=(96, 52, 28, 255))
            d.line((64 * SS, 62 * SS, 73 * SS, 30 * SS), fill=(86, 46, 24, 255), width=8 * SS)
            d.ellipse((67 * SS, 24 * SS, 79 * SS, 36 * SS), fill=(116, 68, 38, 255))

        _alpha_draw(top, _beret_top)
        bot = _make_region_gradient(sq, sq, (152, 94, 54), (124, 72, 38), (82, 44, 22), radial_ao=0.30)
        _alpha_draw(bot, lambda db: _add_stitch_line(db, (8 * SS, 108 * SS), (120 * SS, 108 * SS), (176, 122, 78, 175), dash=8, gap=6, width=3))
    elif k == "mymelo":
        top = _draw_soft_bow(sq, (252, 166, 192), (255, 220, 232), (218, 124, 154), bg_color=(248, 164, 190))
        bot = _make_region_gradient(sq, sq, (255, 216, 228), (248, 178, 202), (220, 140, 168), radial_ao=0.24)
        db = ImageDraw.Draw(bot, "RGBA")
        cx, cy = sq * 0.5, sq * 0.5
        for i in range(6):
            ang = math.radians(i * 60)
            px = cx + math.cos(ang) * 26 * SS
            py = cy + math.sin(ang) * 26 * SS
            db.ellipse((px - 17 * SS, py - 17 * SS, px + 17 * SS, py + 17 * SS), fill=(255, 255, 255, 250), outline=(232, 196, 208, 185), width=2 * SS)
        db.ellipse((cx - 14 * SS, cy - 14 * SS, cx + 14 * SS, cy + 14 * SS), fill=(255, 228, 114, 255), outline=(232, 186, 62, 210), width=2 * SS)
    elif k == "cinnamon":
        top = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow, bg_color=(142, 204, 244))
        bot = _make_region_gradient(sq, sq, (236, 248, 255), (190, 226, 250), (138, 192, 232), radial_ao=0.26)
        db = ImageDraw.Draw(bot, "RGBA")
        _draw_five_point_star(db, sq * 0.5, sq * 0.5, 36 * SS, 16 * SS, (255, 250, 218, 255), (144, 202, 242, 220), width=3 * SS)
    elif k == "keroppi":
        top = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow, bow_tie=True, bg_color=(102, 74, 64))
        bot = _make_region_gradient(sq, sq, (252, 130, 130), (230, 92, 96), (190, 58, 62), radial_ao=0.24)
        db = ImageDraw.Draw(bot, "RGBA")
        for x in range(0, sq, 32 * SS):
            db.rectangle((x, 0, x + 16 * SS, sq), fill=(255, 252, 250, 228))
    elif k in ("kiki", "lala"):
        star_fill = (255, 240, 146, 255)
        star_edge = p.accent_shadow + (230,)
        top = _make_region_gradient(sq, sq, p.accent_light, p.accent_main, p.accent_shadow, radial_ao=0.26)
        dt = ImageDraw.Draw(top, "RGBA")
        _draw_five_point_star(dt, sq * 0.5, sq * 0.5, 42 * SS, 20 * SS, star_fill, star_edge, width=4 * SS)
        _draw_five_point_star(dt, sq * 0.48, sq * 0.48, 26 * SS, 12 * SS, (255, 252, 214, 180))
        bot = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow)
    elif k == "pocha":
        top = _make_region_gradient(sq, sq, (246, 98, 96), (228, 62, 62), (176, 36, 40), radial_ao=0.28)
        dt = ImageDraw.Draw(top, "RGBA")
        cx, cy = sq * 0.5, sq * 0.52
        dt.ellipse((cx - 34 * SS, cy - 34 * SS, cx + 34 * SS, cy + 34 * SS), fill=(255, 255, 255, 248))
        dt.ellipse((cx - 12 * SS, cy - 6 * SS, cx + 12 * SS, cy + 16 * SS), fill=(48, 40, 42, 240))
        for ox, oy in ((-14, -14), (0, -20), (14, -14)):
            dt.ellipse((cx + (ox - 6) * SS, cy + (oy - 6) * SS, cx + (ox + 6) * SS, cy + (oy + 6) * SS), fill=(48, 40, 42, 240))
        bot = _make_region_gradient(sq, sq, (78, 68, 70), (48, 40, 42), (24, 20, 22), radial_ao=0.28)
    elif k == "mell":
        top = _make_region_gradient(sq, sq, (255, 248, 244), (252, 226, 232), (234, 192, 208), radial_ao=0.22)
        dt = ImageDraw.Draw(top, "RGBA")
        rainbow = [
            (255, 192, 208), (255, 236, 178), (192, 238, 212),
            (188, 222, 252), (218, 198, 248), (255, 204, 224),
        ]
        cx, cy = sq * 0.5, sq * 0.5
        for i, col in enumerate(rainbow):
            ang = math.radians(i * 60)
            px = cx + math.cos(ang) * 24 * SS
            py = cy + math.sin(ang) * 24 * SS
            dt.ellipse((px - 20 * SS, py - 20 * SS, px + 20 * SS, py + 20 * SS), fill=col + (248,), outline=(255, 255, 255, 230), width=2 * SS)
        dt.ellipse((cx - 14 * SS, cy - 14 * SS, cx + 14 * SS, cy + 14 * SS), fill=(255, 248, 220, 255))
        bot = _draw_soft_bow(sq, (248, 182, 198), (255, 224, 234), (216, 140, 162))
    elif k == "ribon":
        top = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow, polka_white=True, bg_color=(236, 78, 140))
        bot = _draw_soft_bow(sq, (252, 148, 188), (255, 212, 228), (214, 102, 148), polka_white=True, bg_color=(242, 118, 166))
    elif k == "mello":
        top = _make_region_gradient(sq, sq, (252, 118, 114), (226, 62, 60), (170, 32, 34), radial_ao=0.30)
        dt = ImageDraw.Draw(top, "RGBA")
        _draw_heart(dt, sq * 0.5, sq * 0.52, 34 * SS, (255, 246, 238, 250), (186, 46, 48, 220), width=4 * SS)
        bot = _draw_soft_bow(sq, (230, 68, 66), (252, 128, 122), (174, 34, 36), bg_color=(226, 62, 60))
    else:
        top = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow)
        bot = _draw_soft_bow(sq, p.accent_main, p.accent_light, p.accent_shadow)

    img = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    img.paste(top, (0, 0))
    img.paste(bot, (0, sq))
    _paste_region(canvas, img, 384, 256)


# --- Detailed Default Torso Painters (Front 0..128, Back 128..256, Y 256..512) ---

def _make_torso_pair(w: int, h: int, top: RGB, shadow: RGB) -> tuple[Image.Image, Image.Image]:
    front = _make_cylinder_gradient(w, h, top, shadow, vertical_ao=0.26)
    back = _make_cylinder_gradient(w, h, top, shadow, vertical_ao=0.28)
    return front, back


def _paint_default_torso(canvas: Image.Image, p: CharaPalette) -> None:
    w, h = 128 * SS, 256 * SS
    k = p.key

    if k == "kitty":
        blue_top = (54, 154, 216)
        blue_sh = (32, 108, 174)
        yellow_top = (255, 236, 114)
        yellow_sh = (232, 196, 68)
        front, back = _make_torso_pair(w, h, yellow_top, yellow_sh)

        # Overalls bib & lower body (cobalt sky-blue)
        bib_y = 66 * SS
        front.paste(_make_cylinder_gradient(w, h - bib_y, blue_top, blue_sh, vertical_ao=0.24), (0, bib_y))
        df = ImageDraw.Draw(front, "RGBA")

        # Curved yellow neckline peeking smoothly at top center
        df.chord((20 * SS, -28 * SS, 108 * SS, 82 * SS), 0, 180, fill=yellow_top + (255,), outline=yellow_sh + (220,), width=3 * SS)

        # Twin shoulder straps
        for sx in (18 * SS, 90 * SS):
            df.rounded_rectangle((sx, -4 * SS, sx + 20 * SS, bib_y + 20 * SS), radius=6 * SS, fill=blue_top + (255,), outline=blue_sh + (230,), width=2 * SS)
            _add_stitch_line(df, (sx + 4 * SS, 4 * SS), (sx + 4 * SS, bib_y + 12 * SS), (255, 244, 172, 180), dash=7, gap=6, width=2)

        # Two shiny round yellow buttons on the front straps
        for bx in (28 * SS, 100 * SS):
            by = bib_y + 16 * SS
            df.ellipse((bx - 12 * SS, by - 10 * SS, bx + 12 * SS, by + 14 * SS), fill=blue_sh + (165,))
            df.ellipse((bx - 11 * SS, by - 11 * SS, bx + 11 * SS, by + 11 * SS), fill=(255, 232, 92, 255), outline=(218, 174, 38, 255), width=2 * SS)
            df.ellipse((bx - 6 * SS, by - 7 * SS, bx + 2 * SS, by - 1 * SS), fill=(255, 252, 212, 225))
            for ox, oy in ((-3, 1), (3, 1)):
                df.ellipse((bx + (ox - 1.5) * SS, by + (oy - 1.5) * SS, bx + (ox + 1.5) * SS, by + (oy + 1.5) * SS), fill=(196, 150, 30, 215))

        # Front overalls patch pocket & crisp white topstitching
        df.rounded_rectangle((30 * SS, 118 * SS, 98 * SS, 184 * SS), radius=14 * SS, fill=(44, 134, 198, 255), outline=blue_sh + (220,), width=2 * SS)
        _add_stitch_line(df, (35 * SS, 124 * SS), (93 * SS, 124 * SS), (255, 255, 255, 195), dash=7, gap=5, width=2)
        _add_stitch_line(df, (35 * SS, 126 * SS), (35 * SS, 178 * SS), (255, 255, 255, 180), dash=7, gap=5, width=2)
        _add_stitch_line(df, (93 * SS, 126 * SS), (93 * SS, 178 * SS), (255, 255, 255, 180), dash=7, gap=5, width=2)
        _draw_heart(df, 64 * SS, 152 * SS, 12 * SS, (255, 228, 230, 220))
        _add_stitch_line(df, (6 * SS, 236 * SS), (122 * SS, 236 * SS), (255, 255, 255, 190), dash=9, gap=6, width=3)

        # Back overalls with crossed straps & back pockets + fluffy white tail tuft
        back.paste(_make_cylinder_gradient(w, h - 78 * SS, blue_top, blue_sh, vertical_ao=0.26), (0, 78 * SS))
        db = ImageDraw.Draw(back, "RGBA")
        db.line((22 * SS, 0, 96 * SS, 92 * SS), fill=blue_top + (255,), width=20 * SS)
        db.line((106 * SS, 0, 32 * SS, 92 * SS), fill=blue_top + (255,), width=20 * SS)
        db.ellipse((55 * SS, 36 * SS, 73 * SS, 54 * SS), fill=(255, 232, 92, 255), outline=(218, 174, 38, 255), width=2 * SS)
        for px in (16 * SS, 74 * SS):
            db.rounded_rectangle((px, 130 * SS, px + 38 * SS, 178 * SS), radius=10 * SS, fill=(44, 134, 198, 255), outline=blue_sh + (220,), width=2 * SS)
            _add_stitch_line(db, (px + 4 * SS, 136 * SS), (px + 34 * SS, 136 * SS), (255, 255, 255, 180), dash=6, gap=5, width=2)
        db.ellipse((46 * SS, 186 * SS, 82 * SS, 218 * SS), fill=(255, 252, 253, 255), outline=(214, 204, 220, 220), width=3 * SS)
        _add_stitch_line(db, (6 * SS, 236 * SS), (122 * SS, 236 * SS), (255, 255, 255, 185), dash=9, gap=6, width=3)

    elif k == "mymelo":
        pink = (252, 178, 198)
        pink_sh = (224, 140, 168)
        front, back = _make_torso_pair(w, h, (255, 253, 254), (220, 210, 228))
        # Luminous halo-free tummy highlight
        front = _soft_radial_glow(front, 0.50, 0.62, 0.34, 0.25, (255, 255, 255), strength=0.68, power=2.2)

        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")

        for draw, is_front in ((df, True), (db, False)):
            # Clean seamless scalloped pink hood capelet collar
            for i in range(4):
                cx = (i * 32 + 16) * SS
                draw.ellipse((cx - 20 * SS, 24 * SS, cx + 20 * SS, 70 * SS), fill=pink_sh + (185,))
            draw.rectangle((0, 0, w, 46 * SS), fill=pink + (255,))
            for i in range(4):
                cx = (i * 32 + 16) * SS
                draw.ellipse((cx - 19 * SS, 22 * SS, cx + 19 * SS, 67 * SS), fill=pink + (255,))
            if is_front:
                draw.polygon([(16 * SS, 14 * SS), (62 * SS, 20 * SS), (50 * SS, 86 * SS), (12 * SS, 70 * SS)], fill=pink + (255,), outline=pink_sh + (195,), width=2 * SS)
                draw.polygon([(112 * SS, 14 * SS), (66 * SS, 20 * SS), (78 * SS, 86 * SS), (116 * SS, 70 * SS)], fill=pink + (255,), outline=pink_sh + (195,), width=2 * SS)
                draw.ellipse((58 * SS, 22 * SS, 70 * SS, 34 * SS), fill=(255, 255, 255, 250), outline=pink_sh + (175,), width=2 * SS)

        # Fluffy round white bunny tail on back
        db.ellipse((42 * SS, 166 * SS, 86 * SS, 210 * SS), fill=(255, 254, 255, 255), outline=(218, 206, 224, 215), width=3 * SS)
        db.ellipse((49 * SS, 173 * SS, 72 * SS, 192 * SS), fill=(255, 255, 255, 235))

    elif k == "purin":
        front, back = _make_torso_pair(w, h, (255, 246, 178), (228, 200, 134))
        # Warm halo-free butter-cream belly glow
        front = _soft_radial_glow(front, 0.50, 0.58, 0.36, 0.28, (255, 252, 218), strength=0.72, power=2.2)
        db = ImageDraw.Draw(back, "RGBA")
        db.ellipse((46 * SS, 168 * SS, 82 * SS, 204 * SS), fill=(255, 250, 204, 240), outline=(216, 184, 118, 190), width=3 * SS)

    elif k == "cinnamon":
        front, back = _make_torso_pair(w, h, (255, 255, 255), (210, 216, 238))
        # Pure halo-free snowy tummy glow
        front = _soft_radial_glow(front, 0.50, 0.60, 0.36, 0.27, (255, 255, 255), strength=0.75, power=2.2)
        # Curled cinnamon-roll tail spiral on back
        db = ImageDraw.Draw(back, "RGBA")
        cx, cy = 64 * SS, 186 * SS
        pts = []
        for i in range(95):
            ang = i * 0.19
            rad = (i / 95.0) * 28 * SS
            pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
        db.ellipse((34 * SS, 156 * SS, 94 * SS, 216 * SS), fill=(255, 255, 255, 255), outline=(196, 206, 232, 220), width=3 * SS)
        db.line(pts, fill=(182, 196, 228, 225), width=4 * SS, joint="curve")

    elif k == "keroppi":
        stripe_red = (232, 98, 102)
        stripe_white = (252, 250, 248)
        front, back = _make_torso_pair(w, h, stripe_white, (218, 212, 210))
        stripe_w = 16 * SS
        for img in (front, back):
            ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            do = ImageDraw.Draw(ov, "RGBA")
            for idx in range(0, w // stripe_w):
                if idx % 2 == 1:
                    do.rectangle((idx * stripe_w, 0, (idx + 1) * stripe_w, h), fill=stripe_red + (235,))
            arr_b = np.array(img, dtype=np.float32) / 255.0
            arr_o = np.array(ov, dtype=np.float32) / 255.0
            a = arr_o[..., 3:4]
            blended = arr_b[..., :3] * (1.0 - a) + (arr_o[..., :3] * (0.45 + 0.55 * arr_b[..., :3])) * a
            out = np.concatenate([np.clip(blended * 255, 0, 255).astype(np.uint8), np.full((h, w, 1), 255, dtype=np.uint8)], axis=2)
            img.paste(Image.fromarray(out, mode="RGBA"), (0, 0))

        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        for draw in (df, db):
            draw.rectangle((0, 0, w, 20 * SS), fill=(255, 253, 252, 255))
            draw.line((0, 20 * SS, w, 20 * SS), fill=(198, 178, 172, 210), width=3 * SS)
            draw.rectangle((0, h - 18 * SS, w, h), fill=(255, 253, 252, 255))
            _add_stitch_line(draw, (6 * SS, h - 22 * SS), (w - 6 * SS, h - 22 * SS), (220, 128, 128, 190), dash=7, gap=5, width=2)

        # Crisp dark cocoa-brown bow tie centered at top front collar
        bow_col = (94, 68, 58)
        bow_hl = (142, 110, 98)
        bow_sh = (58, 38, 32)
        bcx, bcy = 64 * SS, 38 * SS
        df.polygon([(bcx, bcy), (bcx - 32 * SS, bcy - 17 * SS), (bcx - 34 * SS, bcy), (bcx - 32 * SS, bcy + 17 * SS)], fill=bow_col + (255,), outline=bow_sh + (255,), width=2 * SS)
        df.polygon([(bcx, bcy), (bcx + 32 * SS, bcy - 17 * SS), (bcx + 34 * SS, bcy), (bcx + 32 * SS, bcy + 17 * SS)], fill=bow_col + (255,), outline=bow_sh + (255,), width=2 * SS)
        df.ellipse((bcx - 11 * SS, bcy - 11 * SS, bcx + 11 * SS, bcy + 11 * SS), fill=bow_col + (255,), outline=bow_sh + (255,), width=2 * SS)
        df.ellipse((bcx - 5 * SS, bcy - 7 * SS, bcx + 3 * SS, bcy - 1 * SS), fill=bow_hl + (200,))

    elif k == "kiki":
        sky = (156, 208, 246)
        sky_sh = (114, 170, 218)
        front, back = _make_torso_pair(w, h, (255, 255, 255), (214, 226, 244))
        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        for draw in (df, db):
            draw.rectangle((0, 0, w, 20 * SS), fill=sky + (255,))
            draw.rectangle((0, h - 24 * SS, w, h), fill=sky + (255,))
            _add_stitch_line(draw, (6 * SS, h - 28 * SS), (w - 6 * SS, h - 28 * SS), sky_sh + (190,), dash=8, gap=6, width=2)
        df.rectangle((0, 128 * SS, w, 146 * SS), fill=(248, 186, 208, 235))
        _draw_five_point_star(df, 64 * SS, 78 * SS, 28 * SS, 13 * SS, sky + (255,), sky_sh + (230,), width=3 * SS)
        _draw_five_point_star(df, 64 * SS, 78 * SS, 14 * SS, 6 * SS, (255, 244, 174, 255))
        df.ellipse((34 * SS, 122 * SS, 62 * SS, 152 * SS), fill=(248, 178, 202, 255), outline=(214, 138, 166, 220), width=2 * SS)
        df.ellipse((66 * SS, 122 * SS, 94 * SS, 152 * SS), fill=(248, 178, 202, 255), outline=(214, 138, 166, 220), width=2 * SS)
        df.ellipse((55 * SS, 127 * SS, 73 * SS, 147 * SS), fill=(244, 162, 190, 255))
        db.rectangle((0, 128 * SS, w, 146 * SS), fill=(248, 186, 208, 235))
        _draw_five_point_star(db, 64 * SS, 78 * SS, 22 * SS, 10 * SS, (255, 242, 164, 245), (218, 190, 102, 210), width=2 * SS)

    elif k == "lala":
        pink = (252, 196, 216)
        pink_sh = (224, 152, 180)
        front, back = _make_torso_pair(w, h, (255, 232, 242), pink_sh)
        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        for draw in (df, db):
            draw.rectangle((0, 0, w, 20 * SS), fill=(255, 252, 254, 255))
            draw.rectangle((0, h - 22 * SS, w, h), fill=(255, 252, 254, 255))
            for i in range(6):
                cx = (i * 22 + 9) * SS
                draw.ellipse((cx - 12 * SS, h - 34 * SS, cx + 12 * SS, h - 10 * SS), fill=(255, 252, 254, 255), outline=pink_sh + (120,), width=2 * SS)
            draw.rectangle((0, 122 * SS, w, 138 * SS), fill=pink + (245,))
        _draw_five_point_star(df, 64 * SS, 74 * SS, 28 * SS, 13 * SS, (255, 240, 146, 255), (222, 186, 86, 230), width=3 * SS)
        for sx, sy in ((32, 54), (96, 58)):
            _draw_five_point_star(df, sx * SS, sy * SS, 9 * SS, 4 * SS, (255, 250, 210, 240))
        db.ellipse((34 * SS, 114 * SS, 62 * SS, 144 * SS), fill=(255, 242, 158, 255), outline=(220, 186, 88, 220), width=2 * SS)
        db.ellipse((66 * SS, 114 * SS, 94 * SS, 144 * SS), fill=(255, 242, 158, 255), outline=(220, 186, 88, 220), width=2 * SS)
        db.ellipse((55 * SS, 119 * SS, 73 * SS, 139 * SS), fill=(250, 224, 116, 255))

    elif k == "pocha":
        red = (232, 68, 70)
        red_sh = (182, 40, 44)
        front, back = _make_torso_pair(w, h, (255, 254, 254), (210, 212, 224))
        tee_h = 186 * SS
        front.paste(_make_cylinder_gradient(w, tee_h, red, red_sh, vertical_ao=0.22), (0, 0))
        back.paste(_make_cylinder_gradient(w, tee_h, red, red_sh, vertical_ao=0.22), (0, 0))
        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        for draw in (df, db):
            draw.rectangle((0, 0, w, 18 * SS), fill=(255, 255, 255, 255))
            draw.rectangle((0, 86 * SS, w, 108 * SS), fill=(255, 255, 255, 245))
            draw.rectangle((0, tee_h - 10 * SS, w, tee_h), fill=(255, 255, 255, 240))
            _add_stitch_line(draw, (6 * SS, tee_h - 14 * SS), (w - 6 * SS, tee_h - 14 * SS), (255, 224, 224, 175), dash=7, gap=5, width=2)
        df.ellipse((47 * SS, 37 * SS, 81 * SS, 71 * SS), fill=(255, 255, 255, 248))
        _draw_heart(df, 64 * SS, 55 * SS, 8.5 * SS, red + (245,))
        db.ellipse((48 * SS, 198 * SS, 80 * SS, 232 * SS), fill=(52, 44, 46, 255))

    elif k == "mell":
        front, back = _make_torso_pair(w, h, (255, 254, 249), (222, 210, 204))
        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        rainbow = [
            (255, 188, 206), (255, 236, 176), (186, 236, 212),
            (182, 220, 252), (218, 196, 248),
        ]
        for draw in (df, db):
            for i in range(5):
                col = rainbow[i]
                cx = (i * 26 + 12) * SS
                draw.rectangle((i * 26 * SS, 0, (i + 1) * 26 * SS, 38 * SS), fill=col + (255,))
                draw.ellipse((cx - 17 * SS, 20 * SS, cx + 17 * SS, 56 * SS), fill=col + (255,), outline=(255, 255, 255, 230), width=2 * SS)
        df.ellipse((34 * SS, 42 * SS, 62 * SS, 72 * SS), fill=(248, 176, 198, 255), outline=(218, 138, 164, 220), width=2 * SS)
        df.ellipse((66 * SS, 42 * SS, 94 * SS, 72 * SS), fill=(248, 176, 198, 255), outline=(218, 138, 164, 220), width=2 * SS)
        df.ellipse((55 * SS, 47 * SS, 73 * SS, 67 * SS), fill=(244, 152, 180, 255))
        for i, col in enumerate(rainbow):
            ang = math.radians(-150 + i * 75)
            px = 64 * SS + math.cos(ang) * 14 * SS
            py = 188 * SS + math.sin(ang) * 14 * SS
            db.ellipse((px - 16 * SS, py - 16 * SS, px + 16 * SS, py + 16 * SS), fill=col + (250,), outline=(255, 255, 255, 220), width=2 * SS)

    elif k == "ribon":
        hot_pink = (240, 88, 146)
        hot_sh = (194, 52, 108)
        front, back = _make_torso_pair(w, h, hot_pink, hot_sh)
        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        for draw in (df, db):
            for row, py in enumerate((48, 92, 164, 206)):
                offset = 16 if row % 2 == 1 else 0
                for px in range(18 + offset, 120, 32):
                    r = 8 * SS
                    draw.ellipse((px * SS - r, py * SS - r, px * SS + r, py * SS + r), fill=(255, 255, 255, 238))
            draw.rectangle((0, 0, w, 20 * SS), fill=(255, 255, 255, 255))
            draw.rectangle((0, h - 18 * SS, w, h), fill=(255, 255, 255, 255))
            for i in range(6):
                cx = (i * 22 + 9) * SS
                draw.ellipse((cx - 12 * SS, h - 30 * SS, cx + 12 * SS, h - 8 * SS), fill=(255, 255, 255, 255))
            draw.rectangle((0, 118 * SS, w, 140 * SS), fill=(255, 224, 238, 255))
            draw.line((0, 118 * SS, w, 118 * SS), fill=hot_sh + (180,), width=2 * SS)
            draw.line((0, 140 * SS, w, 140 * SS), fill=hot_sh + (180,), width=2 * SS)
        for draw in (df, db):
            draw.ellipse((34 * SS, 108 * SS, 62 * SS, 148 * SS), fill=(255, 168, 204, 255), outline=hot_sh + (210,), width=2 * SS)
            draw.ellipse((66 * SS, 108 * SS, 94 * SS, 148 * SS), fill=(255, 168, 204, 255), outline=hot_sh + (210,), width=2 * SS)
            draw.ellipse((55 * SS, 116 * SS, 73 * SS, 140 * SS), fill=hot_pink + (255,), outline=hot_sh + (210,), width=2 * SS)

    elif k == "mello":
        red = (228, 66, 62)
        red_sh = (176, 36, 38)
        front, back = _make_torso_pair(w, h, (232, 208, 182), (186, 158, 134))
        df = ImageDraw.Draw(front, "RGBA")
        db = ImageDraw.Draw(back, "RGBA")
        df.ellipse((20 * SS, 78 * SS, 108 * SS, 206 * SS), fill=(255, 252, 248, 255), outline=(206, 186, 166, 200), width=3 * SS)
        for draw in (df, db):
            for i in range(4):
                cx = (i * 32 + 16) * SS
                draw.ellipse((cx - 21 * SS, 30 * SS, cx + 21 * SS, 75 * SS), fill=red_sh + (180,))
            draw.rectangle((0, 0, w, 50 * SS), fill=red + (255,))
            for i in range(4):
                cx = (i * 32 + 16) * SS
                draw.ellipse((cx - 20 * SS, 28 * SS, cx + 20 * SS, 72 * SS), fill=red + (255,))
        df.ellipse((46 * SS, 36 * SS, 82 * SS, 72 * SS), fill=(242, 86, 80, 255), outline=red_sh + (220,), width=2 * SS)
        _draw_heart(df, 64 * SS, 55 * SS, 11 * SS, (255, 240, 232, 245))
        for by in (102, 132):
            df.ellipse((58 * SS, (by - 6) * SS, 70 * SS, (by + 6) * SS), fill=(238, 198, 128, 255), outline=(182, 134, 72, 220), width=2 * SS)
        db.ellipse((42 * SS, 166 * SS, 86 * SS, 210 * SS), fill=(255, 250, 244, 255), outline=(194, 170, 146, 220), width=3 * SS)
    else:
        front, back = _make_torso_pair(w, h, p.head_mid, p.head_shadow)

    _paste_region(canvas, front, 0, 256)
    _paste_region(canvas, back, 128, 256)


# --- Alternate T-Shirt Costume Torso Painters ---

def _paint_tshirt_torso(canvas: Image.Image, p: CharaPalette, variant: str) -> None:
    """Paint crisp Sanrio casual T-shirt front/back + comfy shorts."""
    w, h = 128 * SS, 256 * SS
    styles = {
        "pink": ((252, 178, 200), (222, 134, 164), (242, 232, 238), (206, 192, 206), "heart"),
        "blue": ((142, 206, 248), (94, 162, 214), (108, 136, 178), (74, 98, 138), "star"),
        "purple": ((196, 174, 238), (148, 124, 198), (132, 118, 158), (96, 82, 122), "moon"),
        "orange": ((255, 190, 124), (226, 142, 76), (176, 144, 118), (134, 104, 82), "flower"),
        "kyaraface": ((255, 253, 248), (224, 216, 212), (168, 198, 228), (126, 158, 192), "face"),
    }
    tee_top, tee_sh, bot_top, bot_sh, motif = styles[variant]
    tee_h = 172 * SS
    front = Image.new("RGBA", (w, h), (255, 255, 255, 255))
    back = Image.new("RGBA", (w, h), (255, 255, 255, 255))

    for img in (front, back):
        img.paste(_make_cylinder_gradient(w, tee_h, tee_top, tee_sh, vertical_ao=0.22), (0, 0))
        img.paste(_make_cylinder_gradient(w, h - tee_h, bot_top, bot_sh, vertical_ao=0.28), (0, tee_h))
        d = ImageDraw.Draw(img, "RGBA")
        d.rectangle((0, 0, w, 18 * SS), fill=(255, 255, 255, 250))
        d.line((0, 18 * SS, w, 18 * SS), fill=tee_sh + (180,), width=3 * SS)
        _add_stitch_line(d, (6 * SS, tee_h - 12 * SS), (w - 6 * SS, tee_h - 12 * SS), (255, 255, 255, 185), dash=7, gap=5, width=2)
        d.rectangle((0, tee_h, w, tee_h + 10 * SS), fill=bot_sh + (160,))
        _add_stitch_line(d, (6 * SS, h - 14 * SS), (w - 6 * SS, h - 14 * SS), (255, 255, 255, 175), dash=7, gap=5, width=2)

    df = ImageDraw.Draw(front, "RGBA")
    cx, cy = 64 * SS, 90 * SS
    if motif == "heart":
        _draw_heart(df, cx, cy, 28 * SS, (255, 255, 255, 245), tee_sh + (190,), width=3 * SS)
    elif motif == "star":
        _draw_five_point_star(df, cx, cy, 32 * SS, 14 * SS, (255, 255, 255, 245), tee_sh + (190,), width=3 * SS)
    elif motif == "moon":
        df.ellipse((cx - 26 * SS, cy - 26 * SS, cx + 26 * SS, cy + 26 * SS), fill=(255, 252, 232, 248))
        df.ellipse((cx - 10 * SS, cy - 28 * SS, cx + 36 * SS, cy + 18 * SS), fill=tee_top + (255,))
        _draw_five_point_star(df, cx + 20 * SS, cy - 12 * SS, 9 * SS, 4 * SS, (255, 255, 255, 245))
    elif motif == "flower":
        for i in range(6):
            ang = math.radians(i * 60)
            px = cx + math.cos(ang) * 19 * SS
            py = cy + math.sin(ang) * 19 * SS
            df.ellipse((px - 13 * SS, py - 13 * SS, px + 13 * SS, py + 13 * SS), fill=(255, 255, 255, 245))
        df.ellipse((cx - 11 * SS, cy - 11 * SS, cx + 11 * SS, cy + 11 * SS), fill=(255, 230, 128, 255))
    elif motif == "face":
        ink = (118, 94, 84, 255)
        blush = (255, 194, 206, 210)
        if p.key == "kitty":
            df.ellipse((cx - 38 * SS, cy - 30 * SS, cx + 38 * SS, cy + 30 * SS), fill=(255, 255, 255, 255), outline=(218, 206, 214, 220), width=3 * SS)
            df.ellipse((cx - 21 * SS, cy - 4 * SS, cx - 13 * SS, cy + 8 * SS), fill=ink)
            df.ellipse((cx + 13 * SS, cy - 4 * SS, cx + 21 * SS, cy + 8 * SS), fill=ink)
            df.ellipse((cx - 6 * SS, cy + 6 * SS, cx + 6 * SS, cy + 14 * SS), fill=(255, 224, 96, 255))
            df.ellipse((cx - 30 * SS, cy + 8 * SS, cx - 16 * SS, cy + 18 * SS), fill=blush)
            df.ellipse((cx + 16 * SS, cy + 8 * SS, cx + 30 * SS, cy + 18 * SS), fill=blush)
            for s in (-1, 1):
                for dy in (-6, 0, 6):
                    df.line((cx + s * 28 * SS, cy + dy * SS, cx + s * 44 * SS, cy + (dy + dy // 2) * SS), fill=ink, width=2 * SS)
            df.ellipse((cx + 8 * SS, cy - 36 * SS, cx + 28 * SS, cy - 18 * SS), fill=(239, 118, 124, 255))
            df.ellipse((cx + 22 * SS, cy - 36 * SS, cx + 42 * SS, cy - 18 * SS), fill=(239, 118, 124, 255))
            df.ellipse((cx + 19 * SS, cy - 31 * SS, cx + 31 * SS, cy - 23 * SS), fill=(204, 82, 90, 255))
        elif p.key == "mymelo":
            df.rounded_rectangle((cx - 38 * SS, cy - 30 * SS, cx + 38 * SS, cy + 32 * SS), radius=28 * SS, fill=(250, 174, 196, 255))
            df.ellipse((cx - 28 * SS, cy - 12 * SS, cx + 28 * SS, cy + 28 * SS), fill=(255, 255, 255, 255))
            df.arc((cx - 20 * SS, cy - 2 * SS, cx - 8 * SS, cy + 10 * SS), 190, 350, fill=ink, width=3 * SS)
            df.arc((cx + 8 * SS, cy - 2 * SS, cx + 20 * SS, cy + 10 * SS), 190, 350, fill=ink, width=3 * SS)
            df.ellipse((cx - 5 * SS, cy + 6 * SS, cx + 5 * SS, cy + 14 * SS), fill=(255, 224, 96, 255))
            df.ellipse((cx - 24 * SS, cy + 10 * SS, cx - 12 * SS, cy + 18 * SS), fill=blush)
            df.ellipse((cx + 12 * SS, cy + 10 * SS, cx + 24 * SS, cy + 18 * SS), fill=blush)
        else:  # cinnamon
            sky = (126, 194, 240, 255)
            df.ellipse((cx - 48 * SS, cy - 10 * SS, cx - 18 * SS, cy + 26 * SS), fill=(238, 246, 255, 255), outline=(186, 206, 232, 210), width=2 * SS)
            df.ellipse((cx + 18 * SS, cy - 10 * SS, cx + 48 * SS, cy + 26 * SS), fill=(238, 246, 255, 255), outline=(186, 206, 232, 210), width=2 * SS)
            df.ellipse((cx - 32 * SS, cy - 24 * SS, cx + 32 * SS, cy + 24 * SS), fill=(255, 255, 255, 255), outline=(186, 206, 232, 210), width=2 * SS)
            df.line((cx - 20 * SS, cy, cx - 10 * SS, cy), fill=sky, width=4 * SS)
            df.line((cx + 10 * SS, cy, cx + 20 * SS, cy), fill=sky, width=4 * SS)
            df.arc((cx - 9 * SS, cy + 2 * SS, cx, cy + 12 * SS), 0, 180, fill=ink, width=2 * SS)
            df.arc((cx, cy + 2 * SS, cx + 9 * SS, cy + 12 * SS), 0, 180, fill=ink, width=2 * SS)
            df.ellipse((cx - 26 * SS, cy + 6 * SS, cx - 14 * SS, cy + 15 * SS), fill=blush)
            df.ellipse((cx + 14 * SS, cy + 6 * SS, cx + 26 * SS, cy + 15 * SS), fill=blush)

    db = ImageDraw.Draw(back, "RGBA")
    _draw_five_point_star(db, 64 * SS, 54 * SS, 10 * SS, 4.5 * SS, (255, 255, 255, 215))

    _paste_region(canvas, front, 0, 256)
    _paste_region(canvas, back, 128, 256)

    _paint_sleeves(canvas, p, top=tee_top, shadow=tee_sh, cuff=(255, 255, 255))
    _paint_legs_feet(canvas, p, pants_top=bot_top, pants_shadow=bot_sh)
    _paint_padding_corner(canvas, p, base=p.foot_top, shadow=p.foot_shadow)


def generate_texture(key: str, variant: str = "default") -> Image.Image:
    p = PALETTES[key]
    canvas = Image.new("RGBA", (W, H), p.head_mid + (255,))
    _paint_head(canvas, p)
    _paint_ear_accent(canvas, p)
    _paint_hands(canvas, p)
    _paint_accessory(canvas, p)

    if variant == "default":
        _paint_default_torso(canvas, p)
        _paint_sleeves(canvas, p)
        if key == "kitty":
            _paint_legs_feet(canvas, p, pants_top=(54, 154, 216), pants_shadow=(32, 108, 174))
            _paint_padding_corner(canvas, p, base=(253, 249, 251), shadow=(220, 208, 225))
        else:
            # Keep legs & feet clean smooth fur/skin (cinnamon swirl & pocha paw live on torso back!)
            _paint_legs_feet(canvas, p)
            _paint_padding_corner(canvas, p)
    else:
        _paint_tshirt_torso(canvas, p, variant)

    return canvas.resize((SIZE, SIZE), Image.Resampling.LANCZOS)


def save_png(img: Image.Image, out_path: Path, quant_step: int = 4) -> int:
    """Save 512x512 RGBA PNG compactly so curated assets stay well under 3 MiB.

    Lightly snaps smooth RGB gradient channels to multiples of `quant_step`
    (imperceptible on soft pastel 3D shading) so lossless DEFLATE compresses
    each 512x512 RGBA texture to ~30-55 KiB while preserving exact RGBA format.
    """
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rgba = img.convert("RGBA")
    if quant_step > 1:
        arr = np.array(rgba, dtype=np.uint16)
        rgb = arr[..., :3]
        snapped = ((rgb + quant_step // 2) // quant_step) * quant_step
        arr[..., :3] = np.clip(snapped, 0, 255)
        arr[..., 3] = 255
        rgba = Image.fromarray(arr.astype(np.uint8), mode="RGBA")
    else:
        arr = np.array(rgba, dtype=np.uint8)
        arr[..., 3] = 255
        rgba = Image.fromarray(arr, mode="RGBA")
    rgba.save(out_path, format="PNG", optimize=True, compress_level=9)
    return out_path.stat().st_size


def build_contact_sheet(entries: list[tuple[str, Path]], out_path: Path, cols: int = 5) -> None:
    """Create a labeled contact sheet preview of generated textures."""
    thumb = 256
    pad = 16
    label_h = 26
    rows = math.ceil(len(entries) / cols)
    sw = cols * (thumb + pad) + pad
    sh = rows * (thumb + label_h + pad) + pad + 44
    sheet = Image.new("RGBA", (sw, sh), (250, 246, 242, 255))
    d = ImageDraw.Draw(sheet)
    d.text((pad, 14), "BringBackTomotoru - Generated 512x512 Character & Costume Texture Atlases", fill=(88, 66, 60, 255))

    for i, (label, pth) in enumerate(entries):
        r, c = divmod(i, cols)
        x = pad + c * (thumb + pad)
        y = 44 + pad + r * (thumb + label_h + pad)
        d.rectangle((x - 2, y - 2, x + thumb + 2, y + thumb + 2), fill=(255, 255, 255, 255), outline=(210, 198, 192, 255), width=2)
        im = Image.open(pth).convert("RGBA").resize((thumb, thumb), Image.Resampling.LANCZOS)
        sheet.paste(im, (x, y))
        guide = (120, 96, 92, 65)
        for gx, gy0, gy1 in ((thumb // 2, 0, thumb), (thumb // 4, thumb // 2, thumb), (3 * thumb // 4, 0, thumb)):
            d.line((x + gx, y + gy0, x + gx, y + gy1), fill=guide, width=1)
        for gy, gx0, gx1 in ((thumb // 2, 0, thumb), (thumb // 4, thumb // 2, 3 * thumb // 4), (3 * thumb // 4, thumb // 2, 3 * thumb // 4)):
            d.line((x + gx0, y + gy, x + gx1, y + gy), fill=guide, width=1)
        d.text((x + 2, y + thumb + 6), label, fill=(84, 62, 56, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG", optimize=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheet", type=Path, default=None, help="Optional contact sheet preview PNG output path")
    parser.add_argument("--quant-step", type=int, default=4, help="Lossless-friendly RGB step for compact RGBA PNGs (1 disables)")
    args = parser.parse_args()

    generated: list[tuple[str, Path, int]] = []

    # 1. All 11 playable character default textures
    for key in ("kitty", "mymelo", "purin", "cinnamon", "keroppi", "kiki", "lala", "pocha", "mell", "ribon", "mello"):
        out = CURATED_DIR / "res" / "clothes" / "default" / "tex" / f"{key}.png"
        size = save_png(generate_texture(key, "default"), out, quant_step=args.quant_step)
        generated.append((f"default/{key}", out, size))

    # 2. Alternate costume textures for starter characters (exact paths from costumes.conf.sq)
    for variant in ("pink", "blue", "purple"):
        folder = f"Tshirt_simple_{variant}"
        for key in STARTERS:
            out = CURATED_DIR / "res" / "clothes" / folder / "tex" / f"{key}_{variant}.png"
            size = save_png(generate_texture(key, variant), out, quant_step=args.quant_step)
            generated.append((f"{variant}/{key}", out, size))

    # Only kitty has Tshirt_simple_orange in costumes.conf.sq (610001)
    out = CURATED_DIR / "res" / "clothes" / "Tshirt_simple_orange" / "tex" / "kitty_orange.png"
    size = save_png(generate_texture("kitty", "orange"), out, quant_step=args.quant_step)
    generated.append(("orange/kitty", out, size))

    # Only kitty, mymelo, cinnamon have Tshirt_kyaraface in costumes.conf.sq
    for key in ("kitty", "mymelo", "cinnamon"):
        out = CURATED_DIR / "res" / "clothes" / "Tshirt_kyaraface" / "tex" / f"{key}.png"
        size = save_png(generate_texture(key, "kyaraface"), out, quant_step=args.quant_step)
        generated.append((f"kyaraface/{key}", out, size))

    total = sum(s for _, _, s in generated)
    print(f"Generated {len(generated)} textures ({total:,} bytes, {total/1024:.1f} KiB):")
    for label, pth, sz in generated:
        print(f"  {label:20s} -> {pth.relative_to(CURATED_DIR.parent.parent.parent.parent)} ({sz:,} B)")

    if args.sheet:
        build_contact_sheet([(lbl, pth) for lbl, pth, _ in generated], args.sheet, cols=5)
        print(f"Contact sheet written to {args.sheet}")


if __name__ == "__main__":
    main()
