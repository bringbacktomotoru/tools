#!/usr/bin/env python3
"""Generate curated pastel Sanrio-style UI art for BringBackTomotoru.

Reads high-resolution master illustrations from ``ui_art_sources/`` and produces
engine-ready, optimized RGBA PNGs inside ``curated/``:

  - Panel Mission / Diary 100 (780x480 complete):
      dl/panelmission/100_complete.png
  - Panel Mission / Diary 101 (780x480 complete + 2x2 grid of 390x240):
      dl/panelmission/101_complete.png
      dl/panelmission/101_0.png .. 101_3.png
  - Panel Mission / Diary 102 (780x480 complete + 3x3 grid of 260x160):
      dl/panelmission/102_complete.png
      dl/panelmission/102_0.png .. 102_8.png
  - Standalone missing UI graphics:
      ui/image/JP/gacha_logo.png                             (360x150 RGBA)
      ui/image/decoration/decoration/letter_danielstamp.png  (150x148 RGBA)

Usage:
    python3 tools/tools/assets/generate_ui_art.py
"""

from __future__ import annotations

from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ASSETS_DIR = Path(__file__).resolve().parent
SOURCES_DIR = ASSETS_DIR / "ui_art_sources"
CURATED_DIR = ASSETS_DIR / "curated"

# Matches img_illust & pnl_mission_list dimensions in a-0108/17.bin and 102.bin
PANEL_W, PANEL_H = 780, 480
PANEL_RADIUS = 24
PANEL_BORDER = 6

# Matches img_stamp dimensions in a-0108/32.bin
STAMP_W, STAMP_H = 150, 148

# Clean header/emblem size for gacha title logo
GACHA_LOGO_W, GACHA_LOGO_H = 360, 150


def save_png(im: Image.Image, rel_path: str) -> Path:
    """Save an optimized RGBA PNG inside curated/."""
    out = CURATED_DIR / rel_path
    out.parent.mkdir(parents=True, exist_ok=True)
    rgba = im.convert("RGBA")
    rgba.save(out, format="PNG", optimize=True, compress_level=9)
    return out


def center_crop_resize(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Center-crop image to match target aspect ratio and resize with LANCZOS."""
    src_w, src_h = im.size
    target_ratio = target_w / target_h
    src_ratio = src_w / src_h

    if src_ratio > target_ratio:
        crop_w = round(src_h * target_ratio)
        left = (src_w - crop_w) // 2
        box = (left, 0, left + crop_w, src_h)
    else:
        crop_h = round(src_w / target_ratio)
        top = (src_h - crop_h) // 2
        box = (0, top, src_w, top + crop_h)

    return im.crop(box).resize((target_w, target_h), Image.Resampling.LANCZOS)


def apply_rounded_frame(
    im: Image.Image,
    radius: int = PANEL_RADIUS,
    border_width: int = PANEL_BORDER,
    border_color: tuple[int, int, int, int] = (255, 255, 255, 255),
) -> Image.Image:
    """Apply smooth anti-aliased rounded corners and white border matching default_piece.png."""
    w, h = im.size
    ss = 4  # supersampling factor for crisp anti-aliased border

    mask_hi = Image.new("L", (w * ss, h * ss), 0)
    mdraw = ImageDraw.Draw(mask_hi)
    mdraw.rounded_rectangle(
        (0, 0, w * ss - 1, h * ss - 1),
        radius=radius * ss,
        fill=255,
    )
    mask = mask_hi.resize((w, h), Image.Resampling.LANCZOS)

    border_hi = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border_hi)
    bdraw.rounded_rectangle(
        (0, 0, w * ss - 1, h * ss - 1),
        radius=radius * ss,
        outline=border_color,
        width=border_width * ss,
    )
    border = border_hi.resize((w, h), Image.Resampling.LANCZOS)

    framed = im.convert("RGBA").copy()
    framed.alpha_composite(border)
    framed.putalpha(mask)
    return framed


def slice_grid(im: Image.Image, rows: int, cols: int) -> list[Image.Image]:
    """Slice an image cleanly into row-major tiles."""
    w, h = im.size
    assert w % cols == 0 and h % rows == 0, f"Cannot evenly divide {w}x{h} into {rows}x{cols}"
    tile_w = w // cols
    tile_h = h // rows
    tiles: list[Image.Image] = []
    for r in range(rows):
        for c in range(cols):
            box = (c * tile_w, r * tile_h, (c + 1) * tile_w, (r + 1) * tile_h)
            tiles.append(im.crop(box))
    return tiles


def remove_white_background(
    im: Image.Image,
    hard_thresh: float = 246.0,
    soft_thresh: float = 228.0,
) -> Image.Image:
    """Flood-fill remove exterior near-white background while keeping interior whites opaque.

    Uses a 4-connected BFS seeded from the image borders so closed bright regions
    (like white marshmallow letters or cream postage stamp interiors) stay solid.
    """
    rgba = np.array(im.convert("RGBA"), dtype=np.uint8)
    h, w, _ = rgba.shape
    rgb = rgba[:, :, :3].astype(np.float32)

    # Whiteness metric: minimum channel and low saturation both indicate pure/near white
    min_c = rgb.min(axis=2)
    max_c = rgb.max(axis=2)
    sat = max_c - min_c
    is_bg_candidate = (min_c >= soft_thresh) & (sat <= 22.0)

    visited = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()

    # Seed from all four image edges
    for x in range(w):
        for y in (0, h - 1):
            if is_bg_candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                q.append((y, x))
    for y in range(1, h - 1):
        for x in (0, w - 1):
            if is_bg_candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                q.append((y, x))

    while q:
        cy, cx = q.popleft()
        if cy > 0 and not visited[cy - 1, cx] and is_bg_candidate[cy - 1, cx]:
            visited[cy - 1, cx] = True
            q.append((cy - 1, cx))
        if cy + 1 < h and not visited[cy + 1, cx] and is_bg_candidate[cy + 1, cx]:
            visited[cy + 1, cx] = True
            q.append((cy + 1, cx))
        if cx > 0 and not visited[cy, cx - 1] and is_bg_candidate[cy, cx - 1]:
            visited[cy, cx - 1] = True
            q.append((cy, cx - 1))
        if cx + 1 < w and not visited[cy, cx + 1] and is_bg_candidate[cy, cx + 1]:
            visited[cy, cx + 1] = True
            q.append((cy, cx + 1))

    alpha = np.full((h, w), 255.0, dtype=np.float32)
    # Soft ramp for exterior visited fringe pixels to avoid jagged edges
    ramp = np.clip((hard_thresh - min_c) / max(hard_thresh - soft_thresh, 1.0), 0.0, 1.0)
    alpha[visited] = ramp[visited] * 255.0
    rgba[:, :, 3] = np.round(alpha).astype(np.uint8)
    return Image.fromarray(rgba, mode="RGBA")


def fit_transparent_canvas(
    im: Image.Image,
    target_w: int,
    target_h: int,
    padding: int = 4,
) -> Image.Image:
    """Trim transparent margins and fit centered into target_w x target_h canvas."""
    bbox = im.getbbox()
    if bbox is None:
        return Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    cropped = im.crop(bbox)
    cw, ch = cropped.size
    avail_w = max(1, target_w - padding * 2)
    avail_h = max(1, target_h - padding * 2)
    scale = min(avail_w / cw, avail_h / ch)
    new_w = max(1, round(cw * scale))
    new_h = max(1, round(ch * scale))
    resized = cropped.resize((new_w, new_h), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (target_w, target_h), (0, 0, 0, 0))
    offset_x = (target_w - new_w) // 2
    offset_y = (target_h - new_h) // 2
    canvas.alpha_composite(resized, (offset_x, offset_y))
    return canvas


def build_panel_assets(generated: list[Path]) -> None:
    """Generate Panel Mission / Diary 100, 101 (2x2), and 102 (3x3) assets."""
    # Diary 100 complete illustration
    pm100 = Image.open(SOURCES_DIR / "pm_100_welcome.jpg")
    pm100_full = apply_rounded_frame(center_crop_resize(pm100, PANEL_W, PANEL_H))
    generated.append(save_png(pm100_full, "dl/panelmission/100_complete.png"))

    # Panel Mission 101 (2x2 grid + complete)
    pm101 = Image.open(SOURCES_DIR / "pm_101_teaparty.jpg")
    pm101_full = apply_rounded_frame(center_crop_resize(pm101, PANEL_W, PANEL_H))
    generated.append(save_png(pm101_full, "dl/panelmission/101_complete.png"))
    for idx, tile in enumerate(slice_grid(pm101_full, rows=2, cols=2)):
        generated.append(save_png(tile, f"dl/panelmission/101_{idx}.png"))

    # Panel Mission 102 (3x3 grid + complete)
    pm102 = Image.open(SOURCES_DIR / "pm_102_cloudgarden.jpg")
    pm102_full = apply_rounded_frame(center_crop_resize(pm102, PANEL_W, PANEL_H))
    generated.append(save_png(pm102_full, "dl/panelmission/102_complete.png"))
    for idx, tile in enumerate(slice_grid(pm102_full, rows=3, cols=3)):
        generated.append(save_png(tile, f"dl/panelmission/102_{idx}.png"))


def build_standalone_ui_assets(generated: list[Path]) -> None:
    """Generate standalone missing UI graphics (gacha logo and letter stamp)."""
    logo_raw = Image.open(SOURCES_DIR / "gacha_logo_raw.jpg")
    logo_clean = remove_white_background(logo_raw, hard_thresh=246.0, soft_thresh=232.0)
    logo_out = fit_transparent_canvas(logo_clean, GACHA_LOGO_W, GACHA_LOGO_H, padding=4)
    generated.append(save_png(logo_out, "ui/image/JP/gacha_logo.png"))

    stamp_raw = Image.open(SOURCES_DIR / "letter_danielstamp_raw.jpg")
    stamp_clean = remove_white_background(stamp_raw, hard_thresh=246.0, soft_thresh=232.0)
    stamp_out = fit_transparent_canvas(stamp_clean, STAMP_W, STAMP_H, padding=2)
    generated.append(save_png(stamp_out, "ui/image/decoration/decoration/letter_danielstamp.png"))


def main() -> None:
    generated: list[Path] = []
    build_panel_assets(generated)
    build_standalone_ui_assets(generated)

    total_bytes = 0
    for path in generated:
        with Image.open(path) as im:
            w, h = im.size
            mode = im.mode
        size = path.stat().st_size
        total_bytes += size
        rel = path.relative_to(ASSETS_DIR.parent.parent.parent)
        print(f"{rel}: {w}x{h} {mode} ({size:,} bytes)")
    print(f"Total files: {len(generated)}, Total bytes: {total_bytes:,}")


if __name__ == "__main__":
    main()
