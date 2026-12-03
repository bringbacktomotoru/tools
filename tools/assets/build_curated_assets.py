#!/usr/bin/env python3
"""Generate curated Sanrio character and UI PNG assets into tools/assets/curated/.

Run locally with Pillow installed whenever updating curated assets; the resulting
optimized PNG files live in tools/assets/curated/ so build_apk.py can inject them
into 5-0109.sxr + main.sxr/pkg.json with pure stdlib and zero network calls.
"""
from __future__ import annotations

import io
import json
import math
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from tools.assets.sxr_extract import (
    decode_trailer,
    decrypt_entity,
    parse_entities,
    read_u32_be,
    read_u64_be,
)
from tools.assets.sxr_pack import decompress_data

TOOLS_ROOT = Path(__file__).resolve().parent.parent.parent
APK_PATH = TOOLS_ROOT / ".cache" / "tomotoru_v1.0.4.apk"
CURATED_DIR = Path(__file__).resolve().parent / "curated"

# All 11 playable characters from sanrio_charas.conf.sq with pastel badge colors
CHARACTERS: dict[int, dict[str, object]] = {
    1: {"key": "kitty", "color": (200, 92, 120), "bg": (255, 224, 234), "bundle": ("a-0108.sxr", "454")},
    2: {"key": "mymelo", "color": (255, 106, 160), "bg": (255, 220, 236), "bundle": ("a-0108.sxr", "455")},
    3: {"key": "lala", "color": (244, 143, 188), "bg": (255, 228, 242), "wiki": "File:Sanrio Characters Lala Image001.png"},
    4: {"key": "mell", "color": (236, 148, 168), "bg": (255, 236, 230), "wiki": "File:Sanrio Characters Wish me mell Image002.png"},
    7: {"key": "ribon", "color": (235, 105, 175), "bg": (255, 220, 244), "wiki": "File:Sanrio Characters Bonbonribbon Image005.png"},
    101: {"key": "purin", "color": (181, 151, 1), "bg": (255, 244, 198), "bundle": ("a-0108.sxr", "456")},
    102: {"key": "cinnamon", "color": (76, 173, 255), "bg": (218, 242, 255), "bundle": ("a-0108.sxr", "453")},
    103: {"key": "kiki", "color": (104, 184, 246), "bg": (220, 240, 255), "wiki": "File:Sanrio Characters Kiki Image001.png"},
    104: {"key": "pocha", "color": (92, 192, 176), "bg": (220, 248, 242), "wiki": "File:List-Pochacco.png"},
    105: {"key": "keroppi", "color": (108, 143, 63), "bg": (228, 246, 208), "wiki": "File:List-kerokerokeroppi.png"},
    107: {"key": "mello", "color": (228, 102, 114), "bg": (255, 224, 226), "wiki": "File:Sanrio Characters Littleforestfellow Image003.png"},
}


def _read_sxr_image(apk_zip: zipfile.ZipFile, sxr_name: str, entity_id: str) -> Image.Image:
    raw = apk_zip.read(f"assets/sxr/{sxr_name}")
    to, tl = read_u64_be(raw, 10), read_u32_be(raw, 18)
    ents = parse_entities(decode_trailer(to, tl, raw[to : to + tl]), raw)
    ent = next(e for e in ents if e["name"] == entity_id)
    payload = raw[ent["data_offset"] : ent["data_offset"] + ent["data_size"]]
    dec = decrypt_entity(entity_id, payload) if ent["encrypted"] else payload
    data = decompress_data(dec, ent["compression"], ent["decompressed_size"]) if ent["compression"] else dec
    return Image.open(io.BytesIO(data)).convert("RGBA")


def _fetch_wiki_images(titles: list[str]) -> dict[str, Image.Image]:
    url = "https://hellokitty.fandom.com/api.php?" + urllib.parse.urlencode(
        {
            "action": "query",
            "titles": "|".join(titles),
            "prop": "imageinfo",
            "iiprop": "url",
            "format": "json",
        }
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    pages = data.get("query", {}).get("pages", {})
    urls = {p["title"]: p["imageinfo"][0]["url"] for p in pages.values() if p.get("imageinfo")}

    result: dict[str, Image.Image] = {}
    for title in titles:
        img_url = urls.get(title)
        if not img_url:
            raise RuntimeError(f"Wiki image URL not found for {title}")
        req2 = urllib.request.Request(
            img_url,
            headers={
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
                "Referer": "https://hellokitty.fandom.com/",
            },
        )
        with urllib.request.urlopen(req2, timeout=20) as r2:
            raw = r2.read()
        im = Image.open(io.BytesIO(raw)).convert("RGBA")
        # Verify valid non-empty transparent character art
        w, h = im.size
        if w < 64 or h < 64 or im.getbbox() is None:
            raise RuntimeError(f"Invalid downloaded character image for {title}: {im.size}")
        result[title] = im
    return result


def _save_png(im: Image.Image, rel_path: str, max_colors: int | None = None) -> Path:
    out = CURATED_DIR / rel_path
    out.parent.mkdir(parents=True, exist_ok=True)
    rgba = im.convert("RGBA")
    rgba.save(out, format="PNG", optimize=True, compress_level=9)
    return out


def _trim_and_fit(sprite: Image.Image, box_w: int, box_h: int) -> Image.Image:
    bbox = sprite.getbbox()
    trimmed = sprite.crop(bbox) if bbox else sprite
    tw, th = trimmed.size
    scale = min(box_w / tw, box_h / th)
    nw = max(1, int(round(tw * scale)))
    nh = max(1, int(round(th * scale)))
    return trimmed.resize((nw, nh), Image.Resampling.LANCZOS)


def _paste_centered(canvas: Image.Image, fg: Image.Image, cx: int, cy: int) -> None:
    x = cx - fg.width // 2
    y = cy - fg.height // 2
    canvas.alpha_composite(fg, (x, y))


def _make_chara_circle_badge(sprite: Image.Image, bg: tuple[int, int, int], accent: tuple[int, int, int], size: int = 128) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pad = 4
    d.ellipse((pad, pad, size - pad, size - pad), fill=bg + (255,), outline=accent + (255,), width=4)
    inner = 10
    d.ellipse((inner, inner, size - inner, size - inner), outline=(255, 255, 255, 210), width=2)
    fg = _trim_and_fit(sprite, size - 28, size - 28)
    _paste_centered(im, fg, size // 2, size // 2)
    return im


def _make_chara_diary_badge(sprite: Image.Image, bg: tuple[int, int, int], accent: tuple[int, int, int], size: int = 128) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((4, 4, size - 4, size - 4), radius=22, fill=(255, 252, 248, 255), outline=accent + (255,), width=4)
    d.rounded_rectangle((11, 11, size - 11, size - 24), radius=14, fill=bg + (255,))
    fg = _trim_and_fit(sprite, size - 32, size - 40)
    _paste_centered(im, fg, size // 2, (size - 14) // 2)
    _draw_heart(d, size // 2, size - 14, 6, accent + (255,))
    return im


def _make_chara_slot_badge(sprite: Image.Image, bg: tuple[int, int, int], accent: tuple[int, int, int], size: int = 128) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((4, 4, size - 4, size - 4), radius=28, fill=bg + (255,), outline=(255, 255, 255, 255), width=4)
    d.rounded_rectangle((8, 8, size - 8, size - 8), radius=24, outline=accent + (220,), width=3)
    fg = _trim_and_fit(sprite, size - 28, size - 28)
    _paste_centered(im, fg, size // 2, size // 2)
    return im


def _draw_heart(d: ImageDraw.ImageDraw, cx: int, cy: int, r: int, fill: tuple[int, int, int, int]) -> None:
    pts = []
    for deg in range(0, 360, 12):
        t = math.radians(deg)
        x = 16 * (math.sin(t) ** 3)
        y = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((cx + x * r / 16.0, cy + y * r / 16.0))
    d.polygon(pts, fill=fill)


def _draw_star(d: ImageDraw.ImageDraw, cx: int, cy: int, r_out: float, r_in: float, fill: tuple[int, int, int, int], outline=None) -> None:
    pts = []
    for i in range(10):
        ang = math.radians(-90 + i * 36)
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    d.polygon(pts, fill=fill, outline=outline)


def _pastel_tile(size: int, bg: tuple[int, int, int], border: tuple[int, int, int]) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((4, 4, size - 4, size - 4), radius=24, fill=bg + (255,), outline=border + (255,), width=4)
    d.rounded_rectangle((10, 10, size - 10, size - 10), radius=18, outline=(255, 255, 255, 220), width=2)
    return im


def _make_menu_icon(kind: int, size: int = 128) -> Image.Image:
    palettes = {
        0: ((255, 226, 236), (232, 110, 150)),  # Shop
        1: ((255, 240, 210), (235, 165, 70)),   # Gacha
        2: ((224, 248, 240), (92, 184, 156)),   # Property/Bag
        3: ((255, 228, 242), (236, 118, 178)),  # Friends
        4: ((226, 240, 255), (104, 164, 232)),  # Layout
        5: ((238, 230, 255), (154, 124, 224)),  # Rooms
        6: ((242, 244, 248), (132, 146, 168)),  # Settings
        7: ((255, 234, 224), (228, 134, 112)),  # Diary
        999: ((255, 236, 246), (230, 120, 170)),
    }
    bg, ac = palettes[kind]
    im = _pastel_tile(size, bg, ac)
    d = ImageDraw.Draw(im)
    c = size // 2
    if kind == 0:  # Shop awning + storefront
        d.rounded_rectangle((30, 52, 98, 98), radius=8, fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.polygon([(24, 54), (34, 32), (94, 32), (104, 54)], fill=ac + (255,))
        for x in range(34, 94, 20):
            d.rectangle((x, 34, x + 10, 52), fill=(255, 255, 255, 220))
        d.rounded_rectangle((52, 68, 76, 98), radius=6, fill=bg + (255,), outline=ac + (255,), width=3)
    elif kind == 1:  # Gacha capsule
        d.ellipse((28, 26, 100, 98), fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.chord((28, 26, 100, 98), 0, 180, fill=ac + (255,))
        d.line((28, 62, 100, 62), fill=(255, 255, 255, 255), width=4)
        _draw_star(d, c, 46, 14, 6, (255, 205, 80, 255))
    elif kind == 2:  # Handbag
        d.arc((44, 24, 84, 58), 180, 360, fill=ac + (255,), width=5)
        d.rounded_rectangle((28, 46, 100, 98), radius=14, fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.polygon([(28, 56), (64, 72), (100, 56), (100, 48), (28, 48)], fill=ac + (200,))
        _draw_heart(d, c, 74, 8, (255, 130, 165, 255))
    elif kind == 3:  # Friends hearts
        _draw_heart(d, 50, 60, 22, (255, 255, 255, 255))
        _draw_heart(d, 50, 60, 17, ac + (255,))
        _draw_heart(d, 78, 66, 18, (255, 255, 255, 255))
        _draw_heart(d, 78, 66, 13, (255, 175, 205, 255))
    elif kind == 4:  # Furniture chair/lamp layout
        d.rounded_rectangle((36, 36, 92, 66), radius=10, fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.rounded_rectangle((32, 62, 96, 80), radius=8, fill=ac + (255,))
        d.line((42, 80, 42, 98), fill=ac + (255,), width=6)
        d.line((86, 80, 86, 98), fill=ac + (255,), width=6)
    elif kind == 5:  # Room house
        d.polygon([(24, 60), (64, 26), (104, 60)], fill=ac + (255,))
        d.rounded_rectangle((34, 58, 94, 98), radius=6, fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.rounded_rectangle((54, 70, 74, 98), radius=6, fill=ac + (200,))
    elif kind == 6:  # Settings flower gear
        for i in range(8):
            ang = math.radians(i * 45)
            px = c + 26 * math.cos(ang)
            py = c + 26 * math.sin(ang)
            d.ellipse((px - 10, py - 10, px + 10, py + 10), fill=ac + (255,))
        d.ellipse((c - 22, c - 22, c + 22, c + 22), fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.ellipse((c - 9, c - 9, c + 9, c + 9), fill=ac + (255,))
    elif kind == 7:  # Diary book
        d.rounded_rectangle((32, 28, 96, 100), radius=10, fill=(255, 255, 255, 255), outline=ac + (255,), width=4)
        d.rectangle((32, 28, 46, 100), fill=ac + (255,))
        _draw_heart(d, 70, 62, 14, ac + (255,))
    else:  # 999 star emblem
        _draw_star(d, c, c, 34, 15, (255, 255, 255, 255), outline=ac + (255,))
        _draw_star(d, c, c, 24, 10, ac + (255,))
    return im


def _make_menu_bg(idx: int, w: int = 600, h: int = 95) -> Image.Image:
    palettes = {
        1: ((255, 224, 236), (255, 200, 220), (242, 145, 180)),
        2: ((224, 248, 240), (198, 238, 226), (120, 198, 174)),
        3: ((226, 240, 255), (206, 226, 252), (132, 178, 236)),
        4: ((255, 244, 214), (252, 232, 186), (222, 178, 98)),
    }
    c1, c2, border = palettes[idx]
    im = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((2, 4, w - 2, h - 4), radius=22, fill=c1 + (245,), outline=border + (255,), width=3)
    d.rounded_rectangle((6, h // 2, w - 6, h - 8), radius=16, fill=c2 + (140,))
    for x in range(40, w - 20, 48):
        d.ellipse((x - 5, 16, x + 5, 26), fill=(255, 255, 255, 150))
        d.ellipse((x + 18, h - 28, x + 28, h - 18), fill=(255, 255, 255, 130))
    return im


def _make_room_icon(room_bg: Image.Image, sprites: list[Image.Image], border: tuple[int, int, int], size: int = 128) -> Image.Image:
    im = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rw, rh = room_bg.size
    crop_s = min(rw, rh)
    cx, cy = rw // 2, rh // 2
    cropped = room_bg.crop((cx - crop_s // 2, cy - crop_s // 2, cx + crop_s // 2, cy + crop_s // 2))
    thumb = cropped.resize((size - 12, size - 12), Image.Resampling.LANCZOS)

    mask = Image.new("L", (size - 12, size - 12), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 13, size - 13), radius=22, fill=255)
    im.paste(thumb, (6, 6), mask)

    if len(sprites) == 1:
        fg = _trim_and_fit(sprites[0], 78, 78)
        _paste_centered(im, fg, size // 2 + 12, size // 2 + 10)
    elif len(sprites) >= 2:
        fg1 = _trim_and_fit(sprites[0], 64, 64)
        fg2 = _trim_and_fit(sprites[1], 64, 64)
        _paste_centered(im, fg1, 46, size // 2 + 14)
        _paste_centered(im, fg2, 86, size // 2 + 14)

    d = ImageDraw.Draw(im)
    d.rounded_rectangle((4, 4, size - 4, size - 4), radius=24, outline=border + (255,), width=4)
    d.rounded_rectangle((8, 8, size - 8, size - 8), radius=20, outline=(255, 255, 255, 220), width=2)
    return im


def _make_gacha_banner(base_jpg: Image.Image, sprites: list[Image.Image], tint: tuple[int, int, int], accent: tuple[int, int, int], w: int = 560, h: int = 200) -> Image.Image:
    bg = base_jpg.resize((w, h), Image.Resampling.LANCZOS).convert("RGBA")
    overlay = Image.new("RGBA", (w, h), tint + (120,))
    im = Image.alpha_composite(bg, overlay)
    d = ImageDraw.Draw(im)
    # Soft gradient band & sparkles
    d.rounded_rectangle((8, 8, w - 8, h - 8), radius=24, outline=(255, 255, 255, 230), width=5)
    d.rounded_rectangle((4, 4, w - 4, h - 4), radius=26, outline=accent + (255,), width=4)
    for sx, sy, sr in [(52, 42, 12), (w - 48, 44, 12), (w // 2, 32, 10), (140, 165, 9), (w - 140, 165, 9)]:
        _draw_star(d, sx, sy, sr, sr * 0.45, (255, 250, 200, 235))
    positions = [int(w * 0.22), int(w * 0.50), int(w * 0.78)]
    for sp, px in zip(sprites, positions):
        fg = _trim_and_fit(sp, 145, 145)
        _paste_centered(im, fg, px, h // 2 + 4)
    return im


def _make_furniture_cat_icon(cat: str, size: int = 128) -> Image.Image:
    specs = {
        "chair": ((255, 234, 240), (225, 118, 152)),
        "bed": ((240, 232, 255), (156, 122, 220)),
        "table": ((255, 242, 222), (218, 154, 88)),
        "bookshelf": ((236, 244, 228), (128, 174, 96)),
        "dresser": ((255, 228, 246), (222, 116, 182)),
        "rug": ((228, 244, 255), (108, 174, 228)),
        "lamp": ((255, 248, 214), (224, 178, 66)),
        "dining": ((255, 236, 224), (224, 134, 96)),
        "plant": ((224, 248, 232), (88, 178, 122)),
        "piano": ((238, 234, 248), (138, 118, 196)),
        "tv": ((228, 242, 248), (96, 162, 198)),
        "fireplace": ((255, 232, 224), (224, 108, 88)),
        "sewing": ((255, 232, 244), (218, 116, 166)),
        "swing": ((226, 246, 252), (98, 178, 214)),
        "rocking": ((255, 240, 226), (218, 144, 96)),
        "phone": ((255, 228, 234), (220, 98, 124)),
        "decor": ((255, 238, 248), (224, 128, 184)),
        "fishbowl": ((220, 246, 255), (86, 176, 226)),
        "trampoline": ((246, 234, 255), (178, 120, 224)),
        "default": ((246, 240, 250), (178, 142, 206)),
    }
    bg, ac = specs[cat]
    im = _pastel_tile(size, bg, ac)
    d = ImageDraw.Draw(im)
    w = (255, 255, 255, 255)
    a = ac + (255,)
    if cat == "chair":
        d.rounded_rectangle((38, 30, 90, 62), radius=10, fill=w, outline=a, width=4)
        d.rounded_rectangle((32, 60, 96, 78), radius=8, fill=a)
        d.line((42, 78, 42, 98), fill=a, width=6)
        d.line((86, 78, 86, 98), fill=a, width=6)
    elif cat == "bed":
        d.rounded_rectangle((24, 56, 104, 88), radius=10, fill=w, outline=a, width=4)
        d.rounded_rectangle((24, 40, 40, 96), radius=6, fill=a)
        d.rounded_rectangle((90, 50, 104, 96), radius=6, fill=a)
        d.rounded_rectangle((42, 46, 62, 60), radius=6, fill=a)
    elif cat in ("table", "dining"):
        d.rounded_rectangle((24, 48, 104, 62), radius=7, fill=a)
        d.line((38, 62, 38, 98), fill=a, width=6)
        d.line((90, 62, 90, 98), fill=a, width=6)
        if cat == "dining":
            d.ellipse((52, 34, 76, 48), fill=w, outline=a, width=3)
    elif cat == "bookshelf":
        d.rounded_rectangle((30, 26, 98, 100), radius=8, fill=w, outline=a, width=4)
        d.line((30, 52, 98, 52), fill=a, width=4)
        d.line((30, 76, 98, 76), fill=a, width=4)
        for bx, col in [(40, a), (52, (255, 175, 195, 255)), (64, (145, 200, 240, 255))]:
            d.rectangle((bx, 32, bx + 9, 50), fill=col)
    elif cat == "dresser":
        d.ellipse((42, 24, 86, 60), fill=w, outline=a, width=4)
        d.rounded_rectangle((30, 58, 98, 98), radius=8, fill=a)
        d.line((36, 78, 92, 78), fill=w, width=3)
    elif cat == "rug":
        d.rounded_rectangle((22, 42, 106, 88), radius=18, fill=w, outline=a, width=4)
        _draw_heart(d, 64, 65, 14, a)
    elif cat == "lamp":
        d.polygon([(38, 56), (50, 26), (78, 26), (90, 56)], fill=a)
        d.line((64, 56, 64, 92), fill=a, width=6)
        d.rounded_rectangle((44, 88, 84, 98), radius=5, fill=a)
    elif cat == "plant":
        d.polygon([(42, 68), (86, 68), (78, 98), (50, 98)], fill=a)
        d.ellipse((36, 36, 66, 68), fill=(130, 210, 150, 255), outline=a, width=3)
        d.ellipse((60, 32, 92, 66), fill=(130, 210, 150, 255), outline=a, width=3)
        d.ellipse((48, 24, 80, 56), fill=(150, 224, 168, 255), outline=a, width=3)
    elif cat == "piano":
        d.rounded_rectangle((28, 32, 100, 94), radius=8, fill=a)
        d.rectangle((34, 60, 94, 78), fill=w)
        for kx in range(40, 90, 12):
            d.rectangle((kx, 60, kx + 5, 70), fill=(70, 60, 90, 255))
    elif cat == "tv":
        d.line((50, 26, 64, 40), fill=a, width=4)
        d.line((78, 26, 64, 40), fill=a, width=4)
        d.rounded_rectangle((26, 38, 102, 88), radius=12, fill=a)
        d.rounded_rectangle((34, 46, 94, 80), radius=6, fill=w)
    elif cat == "fireplace":
        d.rounded_rectangle((28, 34, 100, 98), radius=8, fill=w, outline=a, width=4)
        d.chord((42, 54, 86, 98), 180, 360, fill=a)
        d.ellipse((54, 68, 74, 94), fill=(255, 196, 92, 255))
    elif cat == "sewing":
        d.rounded_rectangle((28, 76, 100, 94), radius=6, fill=a)
        d.rounded_rectangle((74, 34, 94, 82), radius=6, fill=a)
        d.rounded_rectangle((34, 34, 92, 52), radius=6, fill=a)
        d.line((44, 52, 44, 72), fill=a, width=4)
    elif cat == "swing":
        d.line((32, 28, 96, 28), fill=a, width=5)
        d.line((44, 28, 44, 80), fill=a, width=3)
        d.line((84, 28, 84, 80), fill=a, width=3)
        d.rounded_rectangle((34, 78, 94, 92), radius=6, fill=a)
    elif cat == "rocking":
        d.arc((24, 62, 104, 98), 10, 170, fill=a, width=6)
        d.ellipse((42, 34, 86, 74), fill=w, outline=a, width=4)
    elif cat == "phone":
        d.arc((32, 28, 96, 64), 180, 360, fill=a, width=10)
        d.rounded_rectangle((36, 54, 92, 92), radius=12, fill=w, outline=a, width=4)
        d.ellipse((54, 64, 74, 84), fill=a)
    elif cat == "fishbowl":
        d.ellipse((30, 34, 98, 96), fill=w, outline=a, width=4)
        d.chord((34, 44, 94, 92), 0, 180, fill=(160, 224, 255, 220))
        d.ellipse((54, 62, 74, 74), fill=(255, 150, 120, 255))
    elif cat == "trampoline":
        d.ellipse((24, 52, 104, 80), fill=w, outline=a, width=5)
        d.line((36, 72, 36, 96), fill=a, width=5)
        d.line((92, 72, 92, 96), fill=a, width=5)
        _draw_star(d, 64, 36, 12, 5, a)
    else:  # decor / default
        _draw_star(d, 64, 64, 34, 15, w, outline=a)
        _draw_heart(d, 64, 66, 12, a)
    return im


def build_all() -> None:
    if not APK_PATH.exists():
        raise FileNotFoundError(f"Base APK not found at {APK_PATH}")

    wiki_titles = [str(info["wiki"]) for info in CHARACTERS.values() if "wiki" in info]
    print(f"Fetching {len(wiki_titles)} official Sanrio character PNGs from hellokitty.fandom.com...")
    wiki_imgs = _fetch_wiki_images(wiki_titles)

    chara_sprites: dict[int, Image.Image] = {}
    with zipfile.ZipFile(APK_PATH, "r") as apk_zip:
        for cid, info in CHARACTERS.items():
            if "bundle" in info:
                sxr_name, eid = info["bundle"]  # type: ignore[misc]
                chara_sprites[cid] = _read_sxr_image(apk_zip, sxr_name, eid)
            else:
                chara_sprites[cid] = wiki_imgs[str(info["wiki"])]

        room_bgs = {
            1: _read_sxr_image(apk_zip, "a-0108.sxr", "379"),  # first_room
            2: _read_sxr_image(apk_zip, "a-0108.sxr", "374"),  # chara_mymelo
            3: _read_sxr_image(apk_zip, "a-0108.sxr", "368"),  # chara_cinnamon
            4: _read_sxr_image(apk_zip, "a-0108.sxr", "371"),  # chara_kitty
            5: _read_sxr_image(apk_zip, "a-0108.sxr", "392"),  # mystery_room
            999: _read_sxr_image(apk_zip, "a-0108.sxr", "379"),
        }
        pm_first = _read_sxr_image(apk_zip, "a-0108.sxr", "380")  # first_room_panelmission
        room_frame = _read_sxr_image(apk_zip, "a-0108.sxr", "440")  # room_frame.png
        gacha_rule = _read_sxr_image(apk_zip, "5-0109.sxr", "10")  # image/rule/gacha.jpg

    # 1. Character icons (ss_chara_icon, chara_diary, chara_slot)
    for cid, info in CHARACTERS.items():
        key = str(info["key"])
        color = info["color"]  # type: ignore[assignment]
        bg = info["bg"]  # type: ignore[assignment]
        sp = chara_sprites[cid]

        _save_png(_make_chara_circle_badge(sp, bg, color, 128), f"image/icon/character/ss_chara_icon/icon_{key}.png", max_colors=128)
        _save_png(_make_chara_diary_badge(sp, bg, color, 128), f"image/icon/chara_diary/chara_diary/{cid}.png", max_colors=128)
        _save_png(_make_chara_slot_badge(sp, bg, color, 128), f"image/icon/chara_slot/chara_slot/{cid}.png", max_colors=128)

    # Default character icon
    _save_png(
        _make_chara_circle_badge(chara_sprites[1], (255, 224, 234), (200, 92, 120), 128),
        "image/icon/character/ss_chara_icon/default_icon.png",
        max_colors=128,
    )

    # 2. Room icons & frames
    room_casts = {
        1: ([chara_sprites[1]], (232, 130, 160)),
        2: ([chara_sprites[2]], (255, 120, 175)),
        3: ([chara_sprites[102]], (95, 180, 245)),
        4: ([chara_sprites[1]], (225, 105, 140)),
        5: ([chara_sprites[2], chara_sprites[102]], (160, 125, 215)),
        999: ([chara_sprites[1], chara_sprites[101]], (235, 165, 195)),
    }
    for rid, (cast, border) in room_casts.items():
        _save_png(_make_room_icon(room_bgs[rid], cast, border, 128), f"image/icon/room/room/{rid}.png", max_colors=128)

    _save_png(_make_menu_icon(5, 128), "image/icon/room/room/icon_room_slot.png", max_colors=64)
    _save_png(room_frame, "image/icon/room/room/frame_room.png", max_colors=64)

    # 3. Gacha banners
    _save_png(
        _make_gacha_banner(gacha_rule, [chara_sprites[103], chara_sprites[102], chara_sprites[3]], (210, 225, 255), (125, 165, 245)),
        "image/icon/gacha/gacha_image_aurora.png",
        max_colors=128,
    )
    _save_png(
        _make_gacha_banner(gacha_rule, [chara_sprites[2], chara_sprites[1], chara_sprites[101]], (255, 218, 236), (242, 120, 170)),
        "image/icon/gacha/gacha_image_happiness.png",
        max_colors=128,
    )
    _save_png(
        _make_gacha_banner(gacha_rule, [chara_sprites[1], chara_sprites[104], chara_sprites[105]], (255, 236, 215), (236, 158, 118)),
        "image/icon/gacha/gacha_image.png",
        max_colors=128,
    )

    # 4. Menu icons, menu backgrounds, and title icons
    for idx in range(8):
        icon = _make_menu_icon(idx, 128)
        _save_png(icon, f"image/icon/menu/menu/icon_{idx}.png", max_colors=64)
        _save_png(icon, f"image/icon/title/title/icon_{idx}.png", max_colors=64)
    _save_png(_make_menu_icon(999, 128), "image/icon/title/title/icon_999.png", max_colors=64)

    for bg_idx in range(1, 5):
        _save_png(_make_menu_bg(bg_idx), f"image/icon/menu/menu/bg_{bg_idx}.png", max_colors=64)

    # 5. Shop, item, motion, series, diary defaults
    shop_im = _pastel_tile(128, (255, 240, 246), (232, 124, 164))
    sd = ImageDraw.Draw(shop_im)
    sd.polygon([(64, 28), (94, 60), (64, 98), (34, 60)], fill=(150, 220, 255, 255), outline=(255, 255, 255, 255))
    _draw_star(sd, 64, 62, 16, 7, (255, 255, 255, 230))
    _save_png(shop_im, "image/icon/shop/rm_default.png", max_colors=64)

    item_im = _pastel_tile(128, (255, 238, 226), (232, 140, 112))
    itd = ImageDraw.Draw(item_im)
    itd.rounded_rectangle((32, 48, 96, 98), radius=10, fill=(255, 255, 255, 255), outline=(232, 140, 112, 255), width=4)
    itd.rectangle((58, 48, 70, 98), fill=(255, 130, 165, 255))
    itd.rectangle((32, 66, 96, 78), fill=(255, 130, 165, 255))
    itd.ellipse((42, 30, 64, 48), fill=(255, 130, 165, 255))
    itd.ellipse((64, 30, 86, 48), fill=(255, 130, 165, 255))
    _save_png(item_im, "image/icon/item/item.png", max_colors=64)

    mot_im = _pastel_tile(128, (236, 234, 255), (146, 126, 226))
    md = ImageDraw.Draw(mot_im)
    _draw_star(md, 46, 46, 16, 7, (255, 212, 92, 255))
    _draw_star(md, 84, 54, 12, 5, (255, 145, 185, 255))
    _draw_star(md, 64, 84, 18, 8, (255, 255, 255, 255))
    _save_png(mot_im, "image/icon/motion/motion1/random.png", max_colors=64)

    ser_im = _pastel_tile(128, (255, 232, 244), (226, 124, 172))
    srd = ImageDraw.Draw(ser_im)
    _draw_heart(srd, 64, 64, 26, (255, 255, 255, 255))
    _draw_heart(srd, 64, 64, 18, (226, 124, 172, 255))
    _save_png(ser_im, "image/icon/series/none.png", max_colors=64)

    diary_im = _make_room_icon(pm_first, [chara_sprites[1], chara_sprites[2]], (232, 130, 165), 224)
    _save_png(diary_im, "image/icon/diary/page1/1.png", max_colors=128)

    # 6. Furniture category placeholder icons
    for cat in (
        "chair", "bed", "table", "bookshelf", "dresser", "rug", "lamp",
        "dining", "plant", "piano", "tv", "fireplace", "sewing", "swing",
        "rocking", "phone", "decor", "fishbowl", "trampoline", "default",
    ):
        _save_png(_make_furniture_cat_icon(cat, 128), f"image/icon/furniture/cat_{cat}.png", max_colors=64)

    # 7. Panel mission piece placeholder
    pm_piece = pm_first.resize((390, 260), Image.Resampling.LANCZOS).convert("RGBA")
    pm_draw = ImageDraw.Draw(pm_piece)
    fg_k = _trim_and_fit(chara_sprites[1], 130, 130)
    fg_m = _trim_and_fit(chara_sprites[2], 130, 130)
    _paste_centered(pm_piece, fg_k, 135, 145)
    _paste_centered(pm_piece, fg_m, 255, 145)
    pm_draw.rounded_rectangle((4, 4, 385, 255), radius=18, outline=(255, 255, 255, 235), width=5)
    _save_png(pm_piece, "dl/panelmission/default_piece.png", max_colors=128)

    all_pngs = sorted(CURATED_DIR.rglob("*.png"))
    total_bytes = sum(p.stat().st_size for p in all_pngs)
    print(f"Generated {len(all_pngs)} curated PNGs in {CURATED_DIR} ({total_bytes / 1024:.1f} KB total)")


if __name__ == "__main__":
    build_all()
