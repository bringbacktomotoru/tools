#!/usr/bin/env python3
"""Parametric 3D furniture model & matching 128x128 UI icon generator.

Builds 25 charming Tier 1 + Tier 2 Tomotoru furniture assets using
`tools.assets.smdl_builder` (`MeshBuilder`, `write_smdl`, `encode_pm` /
`encode_sk`), keeping every mesh:

- Static (`is_skinned=False`, `bone_names=[""]`, stride 32)
- Counter-clockwise (CCW) outward winding matching vertex normals
- Centered in X/Z with `min_y >= 0.0` (floor = `Y=0.0`, front = `-Z`)
- Sized in Tomotoru world units (`FURNITURE_MODE_DIST = 1.0`, chibi body = `1.83`)
- Paired with a compact 256x256 pastel RGBA texture (`tex/<stem>.png`)
- Paired with a compiled `.pm` descriptor (`toon.basic` + accurate `bnd`)
- Paired with a crisp 128x128 RGBA UI icon (`image/icon/furniture/<id>_0.png`)
  rendered directly from the generated 3D geometry & texture via a 3/4
  supersampled isometric software renderer.

CLI usage:
    python -m tools.assets.furniture_builder --out-dir tools/tools/assets/curated
"""
from __future__ import annotations

import argparse
import io
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageFilter

from tools.assets.smdl_builder import (
    MeshBuilder,
    SmdlMesh,
    _clamp,
    _normalize,
    _rotate_xyz,
    compute_bounds,
    encode_pm,
    write_smdl,
)

# ---------------------------------------------------------------------------
# 256x256 UV Atlas layout (V=0 is PNG top, matching smdl_builder convention)
# ---------------------------------------------------------------------------
# Generous 128x128 quadrants for primary/secondary hero surfaces + eight
# 64x64 swatches for trims, accents, books, dishes, fire, soil, and gold.

FURN_UV_ZONES: dict[str, tuple[float, float, float, float]] = {
    "primary": (0.00, 0.00, 0.50, 0.50),    # 128x128 main wood / ceramic / rug top / brick
    "secondary": (0.50, 0.00, 1.00, 0.50),  # 128x128 fabric / cushion / leaves / screen / dial
    "trim": (0.00, 0.50, 0.25, 0.75),       # 64x64 molding / rim / border / legs
    "accent": (0.25, 0.50, 0.50, 0.75),     # 64x64 runner / pillow / brass / lace / bow
    "detail1": (0.50, 0.50, 0.75, 0.75),    # 64x64 soil / hearth dark / book coral / leaf dark
    "detail2": (0.75, 0.50, 1.00, 0.75),    # 64x64 flame / book mint / mug / speaker / inner
    "detail3": (0.00, 0.75, 0.25, 1.00),    # 64x64 book butter / plate / knob / handle
    "detail4": (0.25, 0.75, 0.50, 1.00),    # 64x64 book lavender / gold finial / shadow
    "detail5": (0.50, 0.75, 0.75, 1.00),    # 64x64 book sky / glass / side frame
    "detail6": (0.75, 0.75, 1.00, 1.00),    # 64x64 book peach / highlight / berry
}

RGB = tuple[int, int, int]
Vec3 = tuple[float, float, float]


def _zone_uv(zone: str, u_local: float, v_local: float, margin: float = 0.04) -> tuple[float, float]:
    u0, v0, u1, v1 = FURN_UV_ZONES[zone]
    du = (u1 - u0) * margin
    dv = (v1 - v0) * margin
    return (
        (u0 + du) + _clamp(u_local, 0.0, 1.0) * (u1 - u0 - 2.0 * du),
        (v0 + dv) + _clamp(v_local, 0.0, 1.0) * (v1 - v0 - 2.0 * dv),
    )


def _zone_px(zone: str, size: int = 256) -> tuple[int, int, int, int]:
    u0, v0, u1, v1 = FURN_UV_ZONES[zone]
    return int(round(u0 * size)), int(round(v0 * size)), int(round(u1 * size)), int(round(v1 * size))


def _tint(color: RGB, factor: float) -> RGB:
    return (
        int(_clamp(round(color[0] * factor), 0, 255)),
        int(_clamp(round(color[1] * factor), 0, 255)),
        int(_clamp(round(color[2] * factor), 0, 255)),
    )


def _mix(a: RGB, b: RGB, t: float) -> RGB:
    t = _clamp(t, 0.0, 1.0)
    return (
        int(round(a[0] + (b[0] - a[0]) * t)),
        int(round(a[1] + (b[1] - a[1]) * t)),
        int(round(a[2] + (b[2] - a[2]) * t)),
    )


# ---------------------------------------------------------------------------
# Furniture specification table (exact paths & grid sizes from furnitures.conf.sq)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FurnitureSpec:
    fid: int
    name: str
    rel_pm: str          # relative to res/furniture/, e.g. "country/chair_1.pm"
    size_w: float        # furnitures.conf.sq size_w (1.0 = 1 world unit)
    size_d: float        # furnitures.conf.sq size_d
    kind: str            # geometry family
    variant: str         # visual sub-variant
    primary: RGB         # main wood / pot / rug base / brick
    secondary: RGB       # fabric / cushion / leaf / dial / screen
    trim: RGB            # darker/lighter trim, border, frame
    accent: RGB          # runner, pillow, bow, gold, flame
    icon_yaw: float = 28.0
    icon_pitch: float = 20.0


FURNITURE_SPECS: tuple[FurnitureSpec, ...] = (
    # --- Tier 1: Room 1 starter + tutorial + first 8 shop items (10) ---
    FurnitureSpec(
        10806, "Pink Cafe Plant", "creamycafe_old_pink/foliageplants_1.pm",
        0.5, 0.5, "plant", "cafe",
        primary=(244, 188, 204), secondary=(116, 186, 134),
        trim=(252, 238, 240), accent=(168, 218, 160),
        icon_yaw=24.0, icon_pitch=18.0,
    ),
    FurnitureSpec(
        8401, "Orange Country Chair", "country/chair_1.pm",
        1.0, 1.0, "chair", "country_heart",
        primary=(226, 148, 86), secondary=(250, 230, 198),
        trim=(190, 112, 58), accent=(242, 166, 108),
        icon_yaw=32.0, icon_pitch=20.0,
    ),
    FurnitureSpec(
        1703, "Round Orange Rug", "naturalwood/rug_1_3.pm",
        4.0, 4.0, "rug", "braided",
        primary=(244, 184, 126), secondary=(252, 236, 208),
        trim=(222, 144, 86), accent=(250, 214, 168),
        icon_yaw=0.0, icon_pitch=46.0,
    ),
    FurnitureSpec(
        8407, "Orange Country Bed", "country/bed_1.pm",
        2.5, 3.5, "bed", "country",
        primary=(226, 148, 86), secondary=(244, 164, 102),
        trim=(188, 110, 56), accent=(252, 242, 224),
        icon_yaw=32.0, icon_pitch=24.0,
    ),
    FurnitureSpec(
        8402, "Orange Country Table", "country/table_1.pm",
        3.0, 2.0, "table", "country",
        primary=(226, 150, 88), secondary=(252, 240, 222),
        trim=(188, 112, 58), accent=(244, 182, 126),
        icon_yaw=28.0, icon_pitch=22.0,
    ),
    FurnitureSpec(
        8403, "Orange Country Rocking Chair", "country/rockingchair_1.pm",
        1.0, 1.0, "rockingchair", "country_heart",
        primary=(224, 146, 84), secondary=(252, 232, 202),
        trim=(186, 108, 54), accent=(242, 164, 106),
        icon_yaw=38.0, icon_pitch=18.0,
    ),
    FurnitureSpec(
        5405, "Sepia Wood Bookcase", "naturalwood/bookshelf_2.pm",
        1.0, 0.5, "bookshelf", "classic",
        primary=(172, 128, 92), secondary=(136, 98, 68),
        trim=(130, 90, 60), accent=(238, 198, 138),
        icon_yaw=26.0, icon_pitch=14.0,
    ),
    FurnitureSpec(
        8207, "Brown Wood Hearth", "naturalwood/fireplace_1.pm",
        2.0, 1.0, "fireplace", "brick",
        primary=(148, 98, 66), secondary=(198, 112, 86),
        trim=(108, 68, 44), accent=(255, 194, 84),
        icon_yaw=24.0, icon_pitch=16.0,
    ),
    FurnitureSpec(
        8405, "Orange Country Cupboard", "country/cupboard_0.pm",
        2.0, 0.5, "cupboard", "country",
        primary=(226, 150, 88), secondary=(252, 238, 214),
        trim=(188, 112, 58), accent=(238, 198, 108),
        icon_yaw=24.0, icon_pitch=14.0,
    ),
    FurnitureSpec(
        812, "Honey Country Lamp", "country/roomlignt_2.pm",
        0.5, 0.5, "floorlamp", "country",
        primary=(222, 156, 86), secondary=(252, 232, 184),
        trim=(184, 118, 56), accent=(242, 198, 102),
        icon_yaw=20.0, icon_pitch=14.0,
    ),
    # --- Tier 2: Rooms 2-5 starter + shop highlights (15) ---
    FurnitureSpec(
        10201, "Pink Princess Chair", "classicalprincess_old/chair_1.pm",
        1.0, 1.0, "chair", "princess",
        primary=(248, 234, 224), secondary=(242, 160, 190),
        trim=(232, 192, 106), accent=(252, 214, 228),
        icon_yaw=32.0, icon_pitch=20.0,
    ),
    FurnitureSpec(
        8009, "Pink Wood Television", "naturalwood_pink/tv_1.pm",
        1.5, 1.0, "tv", "retro",
        primary=(244, 178, 198), secondary=(148, 212, 240),
        trim=(218, 138, 164), accent=(252, 238, 224),
        icon_yaw=28.0, icon_pitch=18.0,
    ),
    FurnitureSpec(
        907, "Mint Latte Plant", "creamycafe/foliageplants_2.pm",
        1.0, 1.0, "plant", "tall_mint",
        primary=(176, 222, 206), secondary=(98, 174, 126),
        trim=(246, 244, 232), accent=(238, 188, 162),
        icon_yaw=24.0, icon_pitch=16.0,
    ),
    FurnitureSpec(
        11201, "Blue Cafe Chair", "creamycafe_old/chair_1.pm",
        1.0, 1.0, "chair", "cafe",
        primary=(236, 224, 206), secondary=(144, 188, 228),
        trim=(198, 178, 152), accent=(212, 232, 248),
        icon_yaw=32.0, icon_pitch=20.0,
    ),
    FurnitureSpec(
        9001, "Pink Flower Chair", "flowerantiquedoll/chair_1.pm",
        1.0, 1.0, "chair", "flower",
        primary=(244, 228, 216), secondary=(242, 156, 184),
        trim=(212, 176, 152), accent=(252, 230, 146),
        icon_yaw=32.0, icon_pitch=20.0,
    ),
    FurnitureSpec(
        5702, "Sepia Country Table", "country_sepia/table_2.pm",
        3.0, 2.0, "table", "country",
        primary=(178, 134, 98), secondary=(244, 230, 206),
        trim=(138, 96, 66), accent=(212, 174, 136),
        icon_yaw=28.0, icon_pitch=22.0,
    ),
    FurnitureSpec(
        5701, "Sepia Country Chair", "country_sepia/chair_2.pm",
        1.0, 1.0, "chair", "country_heart",
        primary=(178, 134, 98), secondary=(244, 230, 206),
        trim=(138, 96, 66), accent=(212, 174, 136),
        icon_yaw=32.0, icon_pitch=20.0,
    ),
    FurnitureSpec(
        1713, "Round Orange Dot Rug", "naturalwood/rug_2_3.pm",
        4.0, 4.0, "rug", "polkadot",
        primary=(246, 186, 128), secondary=(254, 246, 232),
        trim=(226, 146, 86), accent=(250, 216, 166),
        icon_yaw=0.0, icon_pitch=46.0,
    ),
    FurnitureSpec(
        14205, "Cherry Doll Lamp", "flowerantiquedoll_old_pink/standlamp_2.pm",
        0.5, 0.5, "floorlamp", "doll",
        primary=(226, 140, 164), secondary=(252, 214, 224),
        trim=(188, 102, 128), accent=(248, 228, 152),
        icon_yaw=20.0, icon_pitch=14.0,
    ),
    FurnitureSpec(
        8005, "Pink Wood Bookcase", "naturalwood_pink/bookshelf_1.pm",
        1.0, 0.5, "bookshelf", "scallop",
        primary=(244, 182, 200), secondary=(252, 232, 236),
        trim=(218, 142, 166), accent=(252, 222, 136),
        icon_yaw=26.0, icon_pitch=14.0,
    ),
    FurnitureSpec(
        1711, "Round Pink Dot Rug", "naturalwood/rug_2_1.pm",
        4.0, 4.0, "rug", "polkadot",
        primary=(246, 182, 204), secondary=(254, 248, 250),
        trim=(224, 136, 166), accent=(252, 216, 228),
        icon_yaw=0.0, icon_pitch=46.0,
    ),
    FurnitureSpec(
        10801, "Pink Cafe Chair", "creamycafe_old_pink/chair_1.pm",
        1.0, 1.0, "chair", "cafe",
        primary=(246, 232, 224), secondary=(242, 170, 194),
        trim=(212, 184, 170), accent=(252, 220, 230),
        icon_yaw=32.0, icon_pitch=20.0,
    ),
    FurnitureSpec(
        12602, "Pink Low Picnic Table", "sopranopicnic_pink/table_1.pm",
        2.0, 2.0, "lowtable", "picnic",
        primary=(246, 184, 204), secondary=(254, 244, 246),
        trim=(222, 144, 170), accent=(248, 204, 218),
        icon_yaw=32.0, icon_pitch=26.0,
    ),
    FurnitureSpec(
        8502, "Pink Country Table", "country_pink/table_1.pm",
        3.0, 2.0, "table", "country",
        primary=(244, 182, 202), secondary=(254, 244, 246),
        trim=(216, 140, 166), accent=(250, 206, 220),
        icon_yaw=28.0, icon_pitch=22.0,
    ),
    FurnitureSpec(
        9504, "Brown Flower Clock", "flowerantiquedoll_sepia/clock_1.pm",
        0.5, 0.5, "clock", "flower_tall",
        primary=(162, 118, 86), secondary=(252, 244, 226),
        trim=(118, 82, 56), accent=(232, 194, 100),
        icon_yaw=22.0, icon_pitch=12.0,
    ),
)

FURNITURE_BY_ID: dict[int, FurnitureSpec] = {s.fid: s for s in FURNITURE_SPECS}


# ---------------------------------------------------------------------------
# Static geometry builder built on smdl_builder.MeshBuilder
# ---------------------------------------------------------------------------

_STATIC_W = ((0, 1.0),)


class StaticMeshBuilder(MeshBuilder):
    """Extends `smdl_builder.MeshBuilder` with crisp furniture primitives & static export."""

    def __init__(self) -> None:
        super().__init__(bone_names=[""])

    def sv(self, pos: Vec3, normal: Vec3, uv: tuple[float, float]) -> int:
        return self.add_vertex(pos, normal, uv, _STATIC_W)

    def add_box(
        self,
        center: Vec3,
        size: Vec3,
        zone: str,
        rot: Vec3 = (0.0, 0.0, 0.0),
        face_zones: dict[str, str] | None = None,
        uv_margin: float = 0.05,
    ) -> None:
        """Add an axis-aligned (optionally rotated) crisp-normal box."""
        cx, cy, cz = center
        hx, hy, hz = size[0] * 0.5, size[1] * 0.5, size[2] * 0.5
        has_rot = any(rot)
        fz = face_zones or {}

        # Each face defined with CCW outward vertex order & outward normal
        faces: list[tuple[str, Vec3, tuple[Vec3, Vec3, Vec3, Vec3], tuple[tuple[float, float], ...]]] = [
            ("front", (0, 0, -1), ((-hx, -hy, -hz), (hx, -hy, -hz), (hx, hy, -hz), (-hx, hy, -hz)), ((0, 1), (1, 1), (1, 0), (0, 0))),
            ("back", (0, 0, 1), ((hx, -hy, hz), (-hx, -hy, hz), (-hx, hy, hz), (hx, hy, hz)), ((0, 1), (1, 1), (1, 0), (0, 0))),
            ("left", (-1, 0, 0), ((-hx, -hy, hz), (-hx, -hy, -hz), (-hx, hy, -hz), (-hx, hy, hz)), ((0, 1), (1, 1), (1, 0), (0, 0))),
            ("right", (1, 0, 0), ((hx, -hy, -hz), (hx, -hy, hz), (hx, hy, hz), (hx, hy, -hz)), ((0, 1), (1, 1), (1, 0), (0, 0))),
            ("top", (0, 1, 0), ((-hx, hy, -hz), (hx, hy, -hz), (hx, hy, hz), (-hx, hy, hz)), ((0, 0), (1, 0), (1, 1), (0, 1))),
            ("bottom", (0, -1, 0), ((-hx, -hy, hz), (hx, -hy, hz), (hx, -hy, -hz), (-hx, -hy, -hz)), ((0, 0), (1, 0), (1, 1), (0, 1))),
        ]
        for fname, nrm, corners, uvs in faces:
            z = fz.get(fname, zone)
            rn = _rotate_xyz(nrm, *rot) if has_rot else nrm
            idxs = []
            for p, (ul, vl) in zip(corners, uvs):
                rp = _rotate_xyz(p, *rot) if has_rot else p
                idxs.append(self.sv((cx + rp[0], cy + rp[1], cz + rp[2]), rn, _zone_uv(z, ul, vl, uv_margin)))
            self.add_quad(*idxs)

    def add_cylinder(
        self,
        center: Vec3,
        r_bot: float,
        r_top: float,
        height: float,
        zone: str,
        segs: int = 14,
        cap_bot: bool = True,
        cap_top: bool = True,
        cap_zone: str | None = None,
        rot: Vec3 = (0.0, 0.0, 0.0),
        radial_top_uv: bool = False,
        uv_margin: float = 0.05,
    ) -> None:
        """Add a vertical cylinder/frustum centered at `center` (bottom=cy-h/2, top=cy+h/2)."""
        cx, cy, cz = center
        hy = height * 0.5
        has_rot = any(rot)
        slope = (r_bot - r_top) / max(height, 1e-5)

        def _xf(p: Vec3, n: Vec3) -> tuple[Vec3, Vec3]:
            if has_rot:
                p = _rotate_xyz(p, *rot)
                n = _rotate_xyz(n, *rot)
            return (cx + p[0], cy + p[1], cz + p[2]), _normalize(n)

        bot_ring: list[int] = []
        top_ring: list[int] = []
        for j in range(segs + 1):
            ang = 2.0 * math.pi * j / segs
            ca, sa = math.cos(ang), math.sin(ang)
            u = j / segs
            bp, bn = _xf((ca * r_bot, -hy, sa * r_bot), (ca, slope, sa))
            tp, tn = _xf((ca * r_top, hy, sa * r_top), (ca, slope, sa))
            bot_ring.append(self.sv(bp, bn, _zone_uv(zone, u, 0.96, uv_margin)))
            top_ring.append(self.sv(tp, tn, _zone_uv(zone, u, 0.04, uv_margin)))

        for j in range(segs):
            self.add_quad(bot_ring[j], top_ring[j], top_ring[j + 1], bot_ring[j + 1])

        cz_name = cap_zone if cap_zone is not None else zone
        if cap_top and r_top > 1e-5:
            cp, cn = _xf((0.0, hy, 0.0), (0.0, 1.0, 0.0))
            ci = self.sv(cp, cn, _zone_uv(cz_name, 0.5, 0.5, uv_margin))
            ring: list[int] = []
            for j in range(segs + 1):
                ang = 2.0 * math.pi * j / segs
                ca, sa = math.cos(ang), math.sin(ang)
                p, n = _xf((ca * r_top, hy, sa * r_top), (0.0, 1.0, 0.0))
                if radial_top_uv:
                    uv = _zone_uv(cz_name, 0.5 + 0.48 * ca, 0.5 + 0.48 * sa, 0.02)
                else:
                    uv = _zone_uv(cz_name, 0.5 + 0.42 * ca, 0.5 + 0.42 * sa, uv_margin)
                ring.append(self.sv(p, n, uv))
            for j in range(segs):
                self.add_tri(ci, ring[j + 1], ring[j])

        if cap_bot and r_bot > 1e-5:
            cp, cn = _xf((0.0, -hy, 0.0), (0.0, -1.0, 0.0))
            ci = self.sv(cp, cn, _zone_uv(cz_name, 0.5, 0.5, uv_margin))
            ring = []
            for j in range(segs + 1):
                ang = 2.0 * math.pi * j / segs
                ca, sa = math.cos(ang), math.sin(ang)
                p, n = _xf((ca * r_bot, -hy, sa * r_bot), (0.0, -1.0, 0.0))
                ring.append(self.sv(p, n, _zone_uv(cz_name, 0.5 + 0.42 * ca, 0.5 + 0.42 * sa, uv_margin)))
            for j in range(segs):
                self.add_tri(ci, ring[j], ring[j + 1])

    def add_lathe(
        self,
        profile: list[tuple[float, float]],
        zone: str,
        center: Vec3 = (0.0, 0.0, 0.0),
        segs: int = 16,
        cap_bot: bool = True,
        cap_top: bool = True,
        cap_zone: str | None = None,
        uv_margin: float = 0.05,
        radial_cap: bool = False,
    ) -> None:
        """Revolve a `(radius, y)` profile (bottom -> top) around the Y axis."""
        cx, cy, cz = center
        n = len(profile)
        rings: list[list[int]] = []
        for i, (r, y) in enumerate(profile):
            r0, y0 = profile[max(0, i - 1)]
            r1, y1 = profile[min(n - 1, i + 1)]
            dr, dy = r1 - r0, y1 - y0
            # Outward radial/vertical normal for upward profile
            nr, ny = dy, -dr
            if abs(nr) < 1e-6 and abs(ny) < 1e-6:
                nr, ny = 1.0, 0.0
            ln = math.hypot(nr, ny)
            nr, ny = nr / ln, ny / ln
            v = 1.0 - (i / max(1, n - 1))
            row: list[int] = []
            for j in range(segs + 1):
                ang = 2.0 * math.pi * j / segs
                ca, sa = math.cos(ang), math.sin(ang)
                row.append(
                    self.sv(
                        (cx + ca * r, cy + y, cz + sa * r),
                        (ca * nr, ny, sa * nr),
                        _zone_uv(zone, j / segs, v, uv_margin),
                    )
                )
            rings.append(row)
        for i in range(n - 1):
            for j in range(segs):
                self.add_quad(rings[i][j], rings[i + 1][j], rings[i + 1][j + 1], rings[i][j + 1])

        cz_name = cap_zone if cap_zone is not None else zone
        if cap_bot and profile[0][0] > 1e-4:
            r0, y0 = profile[0]
            ci = self.sv((cx, cy + y0, cz), (0.0, -1.0, 0.0), _zone_uv(cz_name, 0.5, 0.5, uv_margin))
            ring = [
                self.sv(
                    (cx + math.cos(2 * math.pi * j / segs) * r0, cy + y0, cz + math.sin(2 * math.pi * j / segs) * r0),
                    (0.0, -1.0, 0.0),
                    _zone_uv(cz_name, 0.5 + 0.4 * math.cos(2 * math.pi * j / segs), 0.5 + 0.4 * math.sin(2 * math.pi * j / segs), uv_margin),
                )
                for j in range(segs + 1)
            ]
            for j in range(segs):
                self.add_tri(ci, ring[j], ring[j + 1])
        if cap_top and profile[-1][0] > 1e-4:
            r1, y1 = profile[-1]
            ci = self.sv((cx, cy + y1, cz), (0.0, 1.0, 0.0), _zone_uv(cz_name, 0.5, 0.5, uv_margin))
            m = 0.02 if radial_cap else uv_margin
            scale = 0.48 if radial_cap else 0.42
            ring = [
                self.sv(
                    (cx + math.cos(2 * math.pi * j / segs) * r1, cy + y1, cz + math.sin(2 * math.pi * j / segs) * r1),
                    (0.0, 1.0, 0.0),
                    _zone_uv(cz_name, 0.5 + scale * math.cos(2 * math.pi * j / segs), 0.5 + scale * math.sin(2 * math.pi * j / segs), m),
                )
                for j in range(segs + 1)
            ]
            for j in range(segs):
                self.add_tri(ci, ring[j + 1], ring[j])

    def add_sphere(
        self,
        center: Vec3,
        radii: Vec3,
        zone: str,
        rings: int = 8,
        segs: int = 12,
        rot: Vec3 = (0.0, 0.0, 0.0),
    ) -> None:
        self.add_ellipsoid(
            center,
            radii,
            lambda _sx, _sy, _sz, th, ph: _zone_uv(zone, 0.5 + 0.42 * math.sin(th), _clamp(ph / math.pi, 0.0, 1.0), 0.05),
            lambda _p: _STATIC_W,
            rings=rings,
            segs=segs,
            rot=rot,
        )

    def add_torus(
        self,
        center: Vec3,
        major_r: float,
        minor_r: float,
        zone: str,
        major_segs: int = 20,
        minor_segs: int = 8,
        rot: Vec3 = (0.0, 0.0, 0.0),
    ) -> None:
        cx, cy, cz = center
        has_rot = any(rot)
        grid: list[list[int]] = []
        for i in range(major_segs + 1):
            u = 2.0 * math.pi * i / major_segs
            cu, su = math.cos(u), math.sin(u)
            row: list[int] = []
            for j in range(minor_segs + 1):
                v = 2.0 * math.pi * j / minor_segs
                cv, sv = math.cos(v), math.sin(v)
                r = major_r + minor_r * cv
                lp = (r * cu, minor_r * sv, r * su)
                ln = (cv * cu, sv, cv * su)
                if has_rot:
                    lp = _rotate_xyz(lp, *rot)
                    ln = _rotate_xyz(ln, *rot)
                row.append(
                    self.sv(
                        (cx + lp[0], cy + lp[1], cz + lp[2]),
                        ln,
                        _zone_uv(zone, i / major_segs, j / minor_segs, 0.04),
                    )
                )
            grid.append(row)
        for i in range(major_segs):
            for j in range(minor_segs):
                self.add_quad(grid[i][j], grid[i + 1][j], grid[i + 1][j + 1], grid[i][j + 1])

    def add_leaf(
        self,
        base: Vec3,
        length: float,
        width: float,
        yaw: float,
        droop: float,
        zone: str,
        curl: float = 0.12,
    ) -> None:
        """Add a cute curved double-sided botanical leaf blade radiating outward from `base`."""
        bx, by, bz = base
        ca, sa = math.cos(yaw), math.sin(yaw)
        # Forward vector along leaf length (horizontal direction rotated by yaw)
        fwd = (ca, 0.0, sa)
        side = (-sa, 0.0, ca)
        segs = 4
        # Build top and bottom skins slightly offset for clean CCW single-sided rendering
        top_left: list[int] = []
        top_right: list[int] = []
        bot_left: list[int] = []
        bot_right: list[int] = []
        thick = 0.014
        for i in range(segs + 1):
            t = i / segs
            # Width profile: narrow stem -> plump leaf belly -> pointed tip
            w = width * math.sin(math.pi * (t ** 0.78))
            arch_y = math.sin(t * math.pi) * curl * length + (t * math.cos(droop) - 0.55 * (t ** 2)) * length * 0.85
            reach = t * length * (0.65 + 0.35 * math.sin(droop))
            px = bx + fwd[0] * reach
            py = by + arch_y
            pz = bz + fwd[2] * reach
            if i == segs:
                w = 0.004
            n_up = _normalize((fwd[0] * 0.15, 1.0, fwd[2] * 0.15))
            n_dn = (-n_up[0], -n_up[1], -n_up[2])
            for side_sign, tl, bl in ((-1.0, top_left, bot_left), (1.0, top_right, bot_right)):
                ox, oz = side[0] * w * 0.5 * side_sign, side[2] * w * 0.5 * side_sign
                u_l = 0.5 + 0.42 * side_sign * (w / max(width, 1e-4))
                v_l = 0.05 + 0.90 * t
                tl.append(self.sv((px + ox, py + thick * 0.5, pz + oz), n_up, _zone_uv(zone, u_l, v_l, 0.05)))
                bl.append(self.sv((px + ox, py - thick * 0.5, pz + oz), n_dn, _zone_uv(zone, u_l, v_l, 0.05)))

        for i in range(segs):
            self.add_quad(top_left[i], top_right[i], top_right[i + 1], top_left[i + 1])
            self.add_quad(bot_right[i], bot_left[i], bot_left[i + 1], bot_right[i + 1])

    def add_extruded_poly_z(
        self,
        points_xy: list[tuple[float, float]],
        z_center: float,
        depth: float,
        zone: str,
        x_center: float = 0.0,
        y_center: float = 0.0,
    ) -> None:
        """Extrude a convex/star-shaped 2D polygon along Z around `(x_center, y_center, z_center)`."""
        hz = depth * 0.5
        n = len(points_xy)
        xs = [p[0] for p in points_xy]
        ys = [p[1] for p in points_xy]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        sx = max(max_x - min_x, 1e-4)
        sy = max(max_y - min_y, 1e-4)

        def _uv(px: float, py: float) -> tuple[float, float]:
            return _zone_uv(zone, (px - min_x) / sx, 1.0 - (py - min_y) / sy, 0.05)

        cx = sum(xs) / n
        cy = sum(ys) / n
        # Front (-Z) & Back (+Z) fan caps
        f_center = self.sv((x_center + cx, y_center + cy, z_center - hz), (0, 0, -1), _uv(cx, cy))
        b_center = self.sv((x_center + cx, y_center + cy, z_center + hz), (0, 0, 1), _uv(cx, cy))
        f_ring = [self.sv((x_center + x, y_center + y, z_center - hz), (0, 0, -1), _uv(x, y)) for x, y in points_xy]
        b_ring = [self.sv((x_center + x, y_center + y, z_center + hz), (0, 0, 1), _uv(x, y)) for x, y in points_xy]
        for i in range(n):
            ni = (i + 1) % n
            self.add_tri(f_center, f_ring[i], f_ring[ni])
            self.add_tri(b_center, b_ring[ni], b_ring[i])
            # Side quad
            x0, y0 = points_xy[i]
            x1, y1 = points_xy[ni]
            dx, dy = x1 - x0, y1 - y0
            nrm = _normalize((dy, -dx, 0.0))
            # Flip normal outward relative to centroid
            mx, my = (x0 + x1) * 0.5 - cx, (y0 + y1) * 0.5 - cy
            if nrm[0] * mx + nrm[1] * my < 0.0:
                nrm = (-nrm[0], -nrm[1], 0.0)
            a = self.sv((x_center + x0, y_center + y0, z_center - hz), nrm, _zone_uv(zone, 0.1, 0.5, 0.05))
            b = self.sv((x_center + x1, y_center + y1, z_center - hz), nrm, _zone_uv(zone, 0.9, 0.5, 0.05))
            c = self.sv((x_center + x1, y_center + y1, z_center + hz), nrm, _zone_uv(zone, 0.9, 0.9, 0.05))
            d = self.sv((x_center + x0, y_center + y0, z_center + hz), nrm, _zone_uv(zone, 0.1, 0.9, 0.05))
            self.add_quad(a, b, c, d)

    def add_curved_rail_x(
        self,
        spine_zy: list[tuple[float, float]],
        x_pos: float,
        thickness_x: float,
        height_y: float,
        zone: str,
    ) -> None:
        """Build a smooth curved wooden rocker runner extruded along `X` through `(z, y)` spine points."""
        hx = thickness_x * 0.5
        hy = height_y * 0.5
        n = len(spine_zy)
        rings: list[list[int]] = []
        for i, (z, y) in enumerate(spine_zy):
            z0, y0 = spine_zy[max(0, i - 1)]
            z1, y1 = spine_zy[min(n - 1, i + 1)]
            tz, ty = z1 - z0, y1 - y0
            ln = max(math.hypot(tz, ty), 1e-5)
            # Perpendicular normal in YZ plane
            nz, ny = -ty / ln, tz / ln
            corners = [
                (x_pos - hx, y + ny * hy, z + nz * hy),
                (x_pos + hx, y + ny * hy, z + nz * hy),
                (x_pos + hx, y - ny * hy, z - nz * hy),
                (x_pos - hx, y - ny * hy, z - nz * hy),
            ]
            norms = [
                (-0.4, ny, nz),
                (0.4, ny, nz),
                (0.4, -ny, -nz),
                (-0.4, -ny, -nz),
            ]
            u = i / max(1, n - 1)
            rings.append([self.sv(c, nm, _zone_uv(zone, u, k / 4.0, 0.06)) for k, (c, nm) in enumerate(zip(corners, norms))])
        for i in range(n - 1):
            for k in range(4):
                nk = (k + 1) % 4
                self.add_quad(rings[i][k], rings[i + 1][k], rings[i + 1][nk], rings[i][nk])
        # Cap ends
        for idx, sign in ((0, -1.0), (n - 1, 1.0)):
            z, y = spine_zy[idx]
            nrm = (0.0, 0.0, sign)
            c = self.sv((x_pos, y, z), nrm, _zone_uv(zone, 0.5, 0.5, 0.06))
            r = rings[idx]
            for k in range(4):
                nk = (k + 1) % 4
                self.add_tri(c, r[k], r[nk])

    def to_static_mesh(self) -> SmdlMesh:
        """Export as a clean static (`is_skinned=False`) `SmdlMesh` with `Y >= 0` check."""
        if not self.positions or not self.indices:
            raise ValueError("Cannot export empty static mesh")
        return SmdlMesh(
            positions=list(self.positions),
            normals=list(self.normals),
            uvs=list(self.uvs),
            submeshes=[list(self.indices)],
            bone_names=[""],
            blend_indices=None,
            blend_weights=None,
        )


# ---------------------------------------------------------------------------
# Parametric 3D furniture builders (front = -Z, floor = Y=0.0)
# ---------------------------------------------------------------------------


def _build_plant(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    tall = spec.variant == "tall_mint"
    pot_h = 0.52 if tall else 0.40
    r_bot = 0.22 if tall else 0.16
    r_mid = 0.30 if tall else 0.22
    r_top = 0.33 if tall else 0.24
    # Rounded ceramic pot
    pot_profile = [
        (r_bot, 0.0),
        (r_bot * 1.12, pot_h * 0.20),
        (r_mid, pot_h * 0.58),
        (r_top * 0.96, pot_h * 0.85),
        (r_top * 1.08, pot_h * 0.90),
        (r_top * 1.08, pot_h),
        (r_top * 0.92, pot_h),
        (r_top * 0.86, pot_h * 0.88),
    ]
    mb.add_lathe(pot_profile, "primary", segs=16, cap_bot=True, cap_top=False)
    # Ceramic rim highlight band
    mb.add_torus((0.0, pot_h * 0.95, 0.0), r_top * 1.04, 0.025 if tall else 0.020, "trim", major_segs=16, minor_segs=6)
    # Dark soil disk
    mb.add_cylinder((0.0, pot_h * 0.86, 0.0), r_top * 0.85, r_top * 0.87, 0.05, "detail1", segs=14)
    # Cute decorative ribbon bow on front (-Z) of tall mint plant
    if tall:
        mb.add_sphere((-0.055, pot_h * 0.58, -r_mid * 1.02), (0.058, 0.042, 0.032), "accent", rings=6, segs=8)
        mb.add_sphere((0.055, pot_h * 0.58, -r_mid * 1.02), (0.058, 0.042, 0.032), "accent", rings=6, segs=8)
        mb.add_sphere((0.0, pot_h * 0.58, -r_mid * 1.06), (0.032, 0.032, 0.032), "accent", rings=5, segs=7)

    # Central woody stems
    stem_h = 0.72 if tall else 0.28
    mb.add_cylinder((0.0, pot_h * 0.85 + stem_h * 0.5, 0.0), 0.045 if tall else 0.032, 0.026 if tall else 0.022, stem_h, "detail1", segs=8)

    if tall:
        # Multi-tier lush tropical foliage
        for tier_y, n_leaf, length, width, droop, phase in (
            (pot_h + 0.14, 8, 0.54, 0.26, 0.76, 0.0),
            (pot_h + 0.42, 7, 0.48, 0.24, 0.52, 0.48),
            (pot_h + 0.68, 6, 0.38, 0.21, 0.30, 0.24),
        ):
            for k in range(n_leaf):
                yaw = 2.0 * math.pi * k / n_leaf + phase
                zone = "secondary" if k % 2 == 0 else "accent"
                mb.add_leaf((0.0, tier_y, 0.0), length, width, yaw, droop, zone, curl=0.14)
        # Crown leaves
        for k in range(4):
            mb.add_leaf((0.0, pot_h + 0.78, 0.0), 0.30, 0.18, 2.0 * math.pi * k / 4.0 + 0.15, 0.14, "secondary", curl=0.16)
    else:
        # Plump cozy cafe plant rosette
        for tier_y, n_leaf, length, width, droop, phase in (
            (pot_h + 0.06, 7, 0.31, 0.17, 0.72, 0.0),
            (pot_h + 0.19, 6, 0.26, 0.15, 0.45, 0.52),
            (pot_h + 0.30, 4, 0.19, 0.12, 0.20, 0.30),
        ):
            for k in range(n_leaf):
                yaw = 2.0 * math.pi * k / n_leaf + phase
                zone = "secondary" if k % 2 == 0 else "accent"
                mb.add_leaf((0.0, tier_y, 0.0), length, width, yaw, droop, zone, curl=0.15)


def _add_chair_base(mb: StaticMeshBuilder, spec: FurnitureSpec, seat_y: float, seat_w: float, seat_d: float, leg_r: float = 0.048) -> None:
    """Shared sturdy 4-legged chair frame with apron rails and plush seat cushion."""
    lx = seat_w * 0.40
    lz = seat_d * 0.38
    leg_h = seat_y - 0.04
    for sx in (-1.0, 1.0):
        for sz in (-1.0, 1.0):
            # Subtle flared legs for charm
            tilt_x = sz * -0.05 if sz > 0 else sz * 0.03
            tilt_z = sx * -0.03
            mb.add_cylinder(
                (sx * lx, leg_h * 0.5, sz * lz),
                leg_r * 0.78, leg_r, leg_h,
                "trim" if spec.variant == "princess" else "primary",
                segs=8, rot=(tilt_x, 0.0, tilt_z),
            )
            # Little foot knob
            if spec.variant == "princess":
                mb.add_sphere((sx * lx, 0.035, sz * lz), (leg_r * 0.9, 0.035, leg_r * 0.9), "trim", rings=5, segs=7)

    # Cross stretchers
    stretcher_y = leg_h * 0.30
    mb.add_box((0.0, stretcher_y, -lz * 0.92), (lx * 1.9, 0.038, 0.038), "primary")
    mb.add_box((0.0, stretcher_y, lz * 0.92), (lx * 1.9, 0.038, 0.038), "primary")
    mb.add_box((-lx * 0.96, stretcher_y + 0.03, 0.0), (0.038, 0.038, lz * 1.85), "primary")
    mb.add_box((lx * 0.96, stretcher_y + 0.03, 0.0), (0.038, 0.038, lz * 1.85), "primary")

    # Wooden seat base slab
    mb.add_box((0.0, seat_y - 0.035, 0.0), (seat_w, 0.08, seat_d), "primary")
    # Plush upholstered cushion
    mb.add_sphere((0.0, seat_y + 0.025, -0.01), (seat_w * 0.47, 0.075, seat_d * 0.46), "secondary", rings=7, segs=12)


def _add_chair_backrest(mb: StaticMeshBuilder, spec: FurnitureSpec, seat_y: float, seat_w: float, seat_d: float) -> None:
    bz = seat_d * 0.39
    post_x = seat_w * 0.40
    back_h = 0.88 if spec.variant == "princess" else 0.78
    # Two rear uprights (slight cozy backward recline)
    for sx in (-1.0, 1.0):
        mb.add_cylinder((sx * post_x, seat_y + back_h * 0.5, bz + 0.04), 0.044, 0.040, back_h, "primary", segs=8, rot=(-0.08, 0.0, 0.0))
        mb.add_sphere((sx * post_x, seat_y + back_h + 0.02, bz + 0.075), (0.050, 0.050, 0.050), "trim", rings=6, segs=8)

    if spec.variant == "country_heart":
        # Top arched rail + middle slat panel with sculpted heart charm
        mb.add_box((0.0, seat_y + back_h - 0.06, bz + 0.07), (post_x * 2.15, 0.14, 0.065), "primary", rot=(-0.08, 0.0, 0.0))
        mb.add_box((0.0, seat_y + back_h * 0.52, bz + 0.045), (post_x * 1.9, 0.44, 0.050), "primary", rot=(-0.08, 0.0, 0.0))
        # Cute heart emblem standing clearly proud on front (-Z) of country backrest
        hx, hy, hz = 0.0, seat_y + back_h * 0.54, bz - 0.008
        mb.add_sphere((hx - 0.068, hy + 0.036, hz), (0.076, 0.070, 0.034), "detail1", rings=6, segs=8)
        mb.add_sphere((hx + 0.068, hy + 0.036, hz), (0.076, 0.070, 0.034), "detail1", rings=6, segs=8)
        mb.add_box((hx, hy - 0.032, hz), (0.125, 0.115, 0.046), "detail1", rot=(0.0, 0.0, 0.785))
    elif spec.variant == "princess":
        # Oval tufted rose velvet backrest + gold frame + tiny crown finial
        oval_y = seat_y + back_h * 0.56
        mb.add_sphere((0.0, oval_y, bz + 0.076), (post_x * 0.98, 0.37, 0.062), "trim", rings=8, segs=12, rot=(-0.08, 0.0, 0.0))
        mb.add_sphere((0.0, oval_y, bz + 0.022), (post_x * 0.78, 0.28, 0.056), "secondary", rings=8, segs=12, rot=(-0.08, 0.0, 0.0))
        # Tiny golden crown at top
        mb.add_sphere((0.0, oval_y + 0.39, bz + 0.09), (0.090, 0.068, 0.048), "trim", rings=6, segs=8)
        for sx in (-0.065, 0.0, 0.065):
            mb.add_sphere((sx, oval_y + 0.46 + (0.024 if sx == 0 else 0.0), bz + 0.09), (0.030, 0.038, 0.030), "trim", rings=5, segs=6)
    elif spec.variant == "flower":
        # Scalloped petal medallion backrest
        fy = seat_y + back_h * 0.56
        for k in range(6):
            ang = 2.0 * math.pi * k / 6.0
            px = math.cos(ang) * 0.20
            py = math.sin(ang) * 0.20
            mb.add_sphere((px, fy + py, bz + 0.055), (0.14, 0.14, 0.055), "secondary", rings=6, segs=8)
        mb.add_sphere((0.0, fy, bz + 0.035), (0.13, 0.13, 0.062), "accent", rings=6, segs=10)
    else:
        # Cozy cafe bistro rounded slat back
        mb.add_box((0.0, seat_y + back_h - 0.06, bz + 0.07), (post_x * 2.1, 0.12, 0.060), "primary", rot=(-0.08, 0.0, 0.0))
        mb.add_box((0.0, seat_y + 0.22, bz + 0.02), (post_x * 1.9, 0.07, 0.048), "primary", rot=(-0.08, 0.0, 0.0))
        for kx in (-0.18, 0.0, 0.18):
            mb.add_cylinder((kx, seat_y + back_h * 0.55, bz + 0.045), 0.024, 0.024, 0.48, "secondary", segs=7, rot=(-0.08, 0.0, 0.0))


def _build_chair(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    _add_chair_base(mb, spec, seat_y=0.56, seat_w=0.84, seat_d=0.80)
    _add_chair_backrest(mb, spec, seat_y=0.56, seat_w=0.84, seat_d=0.80)


def _build_rockingchair(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    seat_y = 0.62
    seat_w = 0.84
    seat_d = 0.80
    lx = seat_w * 0.40
    # Curved wooden rockers resting cleanly at Y=0.0 at midpoint (z=0)
    spine: list[tuple[float, float]] = []
    for i in range(11):
        t = (i / 10.0) * 2.0 - 1.0  # -1..+1
        z = t * 0.58
        y = 0.042 + 0.145 * (t * t)
        spine.append((z, y))
    for sx in (-1.0, 1.0):
        mb.add_curved_rail_x(spine, sx * lx, 0.068, 0.072, "trim")
    # Legs meeting the curved rockers cleanly
    for sx in (-1.0, 1.0):
        for sz in (-0.31, 0.31):
            t = sz / 0.58
            ry = 0.042 + 0.145 * (t * t) + 0.02
            h = seat_y - 0.03 - ry
            mb.add_cylinder((sx * lx, ry + h * 0.5, sz), 0.042, 0.046, h, "primary", segs=8)
    # Seat & cushion
    mb.add_box((0.0, seat_y - 0.035, 0.0), (seat_w, 0.078, seat_d), "primary")
    mb.add_sphere((0.0, seat_y + 0.025, -0.01), (seat_w * 0.46, 0.072, seat_d * 0.45), "secondary", rings=7, segs=12)
    # Armrests
    for sx in (-1.0, 1.0):
        mb.add_cylinder((sx * lx, seat_y + 0.16, -0.28), 0.036, 0.036, 0.30, "primary", segs=7)
        mb.add_box((sx * lx, seat_y + 0.31, 0.04), (0.09, 0.055, 0.72), "primary")
    _add_chair_backrest(mb, spec, seat_y=seat_y, seat_w=seat_w, seat_d=seat_d)


def _build_rug(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    radius = min(spec.size_w, spec.size_d) * 0.485  # ~1.94 for 4x4 grid rug
    # Ultra-flat circular rug pancake sitting right above the floor (Y=0.008..0.038)
    profile = [
        (radius * 0.99, 0.008),
        (radius, 0.018),
        (radius * 0.992, 0.032),
        (radius * 0.96, 0.038),
    ]
    mb.add_lathe(profile, "trim", segs=28, cap_bot=False, cap_top=True, cap_zone="primary", radial_cap=True)
    # Soft braided rim ring around edge
    mb.add_torus((0.0, 0.023, 0.0), radius * 0.975, 0.016, "trim", major_segs=28, minor_segs=6)


def _build_bed(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = 2.36
    d = 3.30
    frame_y = 0.44
    # Sturdy turned legs
    for sx in (-1.0, 1.0):
        for sz in (-1.0, 1.0):
            mb.add_cylinder((sx * (w * 0.46), 0.24, sz * (d * 0.46)), 0.08, 0.095, 0.48, "trim", segs=8)
            mb.add_sphere((sx * (w * 0.46), 0.05, sz * (d * 0.46)), (0.09, 0.05, 0.09), "trim", rings=5, segs=8)
    # Bed frame box
    mb.add_box((0.0, frame_y, 0.0), (w, 0.26, d), "primary")
    # Tall arched headboard at +Z (back)
    hb_z = d * 0.47
    mb.add_box((0.0, 0.98, hb_z), (w * 0.98, 1.18, 0.14), "primary")
    # Arched crest on headboard
    mb.add_sphere((0.0, 1.54, hb_z), (w * 0.48, 0.26, 0.08), "primary", rings=7, segs=12)
    mb.add_box((0.0, 1.02, hb_z - 0.05), (w * 0.78, 0.80, 0.08), "trim")
    # Corner finials on headboard
    for sx in (-1.0, 1.0):
        mb.add_cylinder((sx * (w * 0.47), 0.96, hb_z), 0.095, 0.095, 1.48, "trim", segs=8)
        mb.add_sphere((sx * (w * 0.47), 1.74, hb_z), (0.12, 0.12, 0.12), "trim", rings=6, segs=8)
    # Footboard at -Z (front)
    fb_z = -d * 0.47
    mb.add_box((0.0, 0.76, fb_z), (w * 0.98, 0.62, 0.13), "primary")
    for sx in (-1.0, 1.0):
        mb.add_cylinder((sx * (w * 0.47), 0.66, fb_z), 0.088, 0.088, 0.98, "trim", segs=8)
        mb.add_sphere((sx * (w * 0.47), 1.18, fb_z), (0.105, 0.105, 0.105), "trim", rings=6, segs=8)

    # Cream fitted mattress (top = 0.79)
    mb.add_box((0.0, 0.66, 0.0), (w * 0.92, 0.26, d * 0.90), "accent")
    # Plump cozy pillow near headboard (+Z)
    for sx in (-0.50, 0.50):
        mb.add_sphere((sx, 0.96, hb_z - 0.50), (0.48, 0.17, 0.30), "accent", rings=7, segs=12, rot=(0.18, 0.0, 0.0))
    # Folded sheet cuff cleanly proud of blanket (top = 0.95)
    mb.add_box((0.0, 0.88, 0.38), (w * 0.96, 0.14, 0.40), "accent")
    # Quilted blanket covering front two-thirds (-Z side, top = 0.91)
    mb.add_box((0.0, 0.79, -0.52), (w * 0.97, 0.24, 1.88), "secondary")
    # Rounded side drapes
    for sx in (-1.0, 1.0):
        mb.add_sphere((sx * (w * 0.47), 0.75, -0.52), (0.09, 0.17, 0.94), "secondary", rings=6, segs=10)


def _build_table(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = spec.size_w * 0.96
    d = spec.size_d * 0.96
    top_y = 1.08
    # Four sturdy turned legs
    lx = w * 0.41
    lz = d * 0.39
    leg_profile = [
        (0.055, 0.0),
        (0.070, 0.12),
        (0.048, 0.32),
        (0.082, 0.55),
        (0.058, 0.76),
        (0.076, top_y - 0.10),
    ]
    for sx in (-1.0, 1.0):
        for sz in (-1.0, 1.0):
            mb.add_lathe(leg_profile, "trim", center=(sx * lx, 0.0, sz * lz), segs=10)
    # Apron rails beneath tabletop
    mb.add_box((0.0, top_y - 0.15, 0.0), (w * 0.84, 0.16, d * 0.80), "trim")
    # Tabletop plank slab (top = top_y + 0.005)
    mb.add_box((0.0, top_y - 0.04, 0.0), (w, 0.09, d), "primary")
    # Soft cream/pastel table runner down the middle (cleanly raised above tabletop)
    mb.add_box((0.0, top_y + 0.022, 0.0), (w * 0.38, 0.026, d * 1.03), "secondary")
    # Runner drape ends cleanly proud of tabletop front/back edges
    for sz in (-1.0, 1.0):
        mb.add_box((0.0, top_y - 0.12, sz * (d * 0.50 + 0.032)), (w * 0.38, 0.26, 0.026), "accent")


def _build_lowtable(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = spec.size_w * 0.95
    d = spec.size_d * 0.95
    top_y = 0.62
    # Splayed cute short legs
    lx = w * 0.37
    lz = d * 0.37
    for sx in (-1.0, 1.0):
        for sz in (-1.0, 1.0):
            mb.add_cylinder(
                (sx * lx, top_y * 0.46, sz * lz),
                0.058, 0.072, top_y * 0.94,
                "trim", segs=10,
                rot=(sz * -0.10, 0.0, sx * 0.10),
            )
    # Rounded picnic tabletop (top = top_y)
    mb.add_box((0.0, top_y - 0.05, 0.0), (w, 0.10, d), "primary")
    # Gingham cloth top cleanly proud of tabletop & overhanging skirts
    mb.add_box((0.0, top_y + 0.020, 0.0), (w * 0.98, 0.028, d * 0.98), "secondary")
    for sz in (-1.0, 1.0):
        mb.add_box((0.0, top_y - 0.06, sz * (d * 0.50 + 0.020)), (w * 0.98, 0.15, 0.032), "accent")
    for sx in (-1.0, 1.0):
        mb.add_box((sx * (w * 0.50 + 0.020), top_y - 0.06, 0.0), (0.032, 0.15, d * 0.98), "accent")


def _build_bookshelf(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = 1.04
    d = 0.50
    h = 2.26
    # Side panels & back panel (open face towards -Z)
    mb.add_box((-w * 0.46, h * 0.5, 0.0), (0.08, h, d), "primary")
    mb.add_box((w * 0.46, h * 0.5, 0.0), (0.08, h, d), "primary")
    mb.add_box((0.0, h * 0.5, d * 0.44), (w * 0.94, h * 0.98, 0.06), "trim")
    # Base plinth & crown molding
    mb.add_box((0.0, 0.09, -0.02), (w + 0.06, 0.18, d + 0.04), "trim")
    mb.add_box((0.0, h + 0.05, -0.02), (w + 0.10, 0.10, d + 0.08), "trim")
    if spec.variant == "scallop":
        # Cute scalloped valance strip on top front
        for sx in (-0.34, -0.17, 0.0, 0.17, 0.34):
            mb.add_sphere((sx, h - 0.05, -d * 0.46), (0.095, 0.07, 0.04), "accent", rings=5, segs=8)

    # 3 shelves packed with colorful pastel books
    shelf_ys = (0.18, 0.78, 1.38, 1.98)
    book_zones = ("detail1", "detail2", "detail3", "detail4", "detail5", "detail6")
    for s_i, sy in enumerate(shelf_ys):
        mb.add_box((0.0, sy, 0.0), (w * 0.90, 0.06, d * 0.94), "primary")
        if s_i < 3:
            bx = -w * 0.36
            b_idx = s_i * 3
            while bx < w * 0.32:
                bw = 0.085 + 0.022 * ((b_idx * 7) % 3)
                bh = 0.34 + 0.045 * ((b_idx * 5) % 4)
                bd = d * (0.64 + 0.05 * (b_idx % 2))
                tilt = 0.0
                if b_idx % 7 == 5 and bx + bw < w * 0.25:
                    tilt = -0.18
                mb.add_box(
                    (bx + bw * 0.5, sy + 0.03 + bh * 0.5, -0.03),
                    (bw * 0.92, bh, bd),
                    book_zones[b_idx % len(book_zones)],
                    rot=(0.0, 0.0, tilt),
                )
                bx += bw + 0.012
                b_idx += 1


def _build_fireplace(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = 1.96
    d = 0.92
    h = 1.88
    # Hearth base slab
    mb.add_box((0.0, 0.08, -0.08), (w + 0.14, 0.16, d + 0.18), "trim")
    # Brick surround piers (left, right, back, lintel)
    pier_w = 0.44
    mb.add_box((-w * 0.5 + pier_w * 0.5, 0.90, 0.0), (pier_w, 1.50, d * 0.86), "secondary")
    mb.add_box((w * 0.5 - pier_w * 0.5, 0.90, 0.0), (pier_w, 1.50, d * 0.86), "secondary")
    mb.add_box((0.0, 1.38, 0.0), (w * 0.56, 0.54, d * 0.86), "secondary")
    # Dark soot firebox back
    mb.add_box((0.0, 0.64, d * 0.24), (w * 0.58, 0.98, 0.18), "detail1")
    # Outer walnut wood pilasters & wide mantel shelf (cleanly proud of brick)
    for sx in (-1.0, 1.0):
        mb.add_box((sx * (w * 0.47), 0.92, -0.07), (0.20, 1.54, d * 0.92), "primary")
    mb.add_box((0.0, 1.72, -0.07), (w + 0.18, 0.14, d + 0.16), "primary")
    mb.add_box((0.0, 1.84, -0.08), (w + 0.28, 0.10, d + 0.24), "trim")
    # Little cozy firewood logs crossed inside the hearth
    mb.add_cylinder((-0.08, 0.25, 0.02), 0.075, 0.075, 0.58, "primary", segs=8, rot=(0.0, 0.28, 1.48))
    mb.add_cylinder((0.08, 0.27, 0.04), 0.070, 0.070, 0.56, "trim", segs=8, rot=(0.0, -0.32, 1.52))
    # Glowing hearth flames (layered teardrop ellipsoids)
    for ox, oy, oz, rx, ry, zname in (
        (0.0, 0.46, 0.02, 0.16, 0.26, "detail2"),
        (-0.14, 0.40, 0.04, 0.11, 0.20, "detail2"),
        (0.14, 0.41, 0.03, 0.11, 0.21, "detail2"),
        (0.0, 0.42, -0.02, 0.09, 0.16, "accent"),
    ):
        mb.add_sphere((ox, oy, oz), (rx, ry, rx * 0.8), zname, rings=6, segs=8)
    # Cute decorative hearth medallion centered on mantel frieze
    mb.add_sphere((0.0, 1.48, -d * 0.46 - 0.03), (0.11, 0.11, 0.045), "accent", rings=6, segs=10)


def _build_cupboard(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = 1.94
    d = 0.58
    counter_y = 0.96
    top_y = 2.42
    # Lower sideboard cabinet
    mb.add_box((0.0, 0.48, 0.0), (w, counter_y, d), "primary")
    mb.add_box((0.0, 0.07, -0.01), (w + 0.04, 0.14, d + 0.02), "trim")
    # Recessed door fronts + brass knobs (cleanly proud of cabinet face)
    for sx in (-0.46, 0.46):
        mb.add_box((sx, 0.48, -d * 0.50 - 0.028), (w * 0.41, 0.62, 0.034), "trim")
        mb.add_sphere((sx * 0.24, 0.54, -d * 0.50 - 0.068), (0.042, 0.042, 0.036), "accent", rings=5, segs=7)
    # Counter lip
    mb.add_box((0.0, counter_y + 0.03, -0.03), (w + 0.10, 0.08, d + 0.08), "trim")

    # Upper open hutch cabinet
    hd = d * 0.72
    hz = d * 0.5 - hd * 0.5
    hutch_h = top_y - counter_y
    mb.add_box((-w * 0.46, counter_y + hutch_h * 0.5, hz), (0.08, hutch_h, hd), "primary")
    mb.add_box((w * 0.46, counter_y + hutch_h * 0.5, hz), (0.08, hutch_h, hd), "primary")
    mb.add_box((0.0, counter_y + hutch_h * 0.5, d * 0.45), (w * 0.92, hutch_h, 0.06), "secondary")
    # Crown molding
    mb.add_box((0.0, top_y + 0.04, hz - 0.02), (w + 0.12, 0.10, hd + 0.10), "trim")

    # Two upper shelves filled with pastel plates & mugs
    for sy in (counter_y + 0.48, counter_y + 0.96):
        mb.add_box((0.0, sy, hz), (w * 0.90, 0.05, hd * 0.92), "primary")
        # Upright display plates
        for px, pz_name in ((-0.60, "detail3"), (-0.20, "detail5"), (0.20, "detail2"), (0.60, "detail6")):
            mb.add_cylinder((px, sy + 0.20, hz + 0.08), 0.145, 0.145, 0.028, pz_name, segs=12, rot=(1.42, 0.0, 0.0))
        # Cute little cups in front of plates
        for cx_pos, cz_name in ((-0.42, "detail2"), (0.0, "detail3"), (0.42, "detail4")):
            mb.add_cylinder((cx_pos, sy + 0.095, hz - 0.06), 0.052, 0.064, 0.13, cz_name, segs=10)


def _build_floorlamp(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    # Wide weighted turned pedestal base
    base_profile = [
        (0.24, 0.0),
        (0.23, 0.06),
        (0.17, 0.12),
        (0.10, 0.22),
        (0.05, 0.30),
    ]
    mb.add_lathe(base_profile, "trim", segs=16)
    # Turned wooden lamp pole
    pole_profile = [
        (0.044, 0.28),
        (0.044, 0.85),
        (0.072, 0.95),
        (0.042, 1.05),
        (0.040, 1.62),
        (0.068, 1.68),
        (0.036, 1.78),
    ]
    mb.add_lathe(pole_profile, "primary", segs=12)
    # Pleated bell lampshade (warm glow secondary texture)
    shade_profile = [
        (0.35, 1.64),
        (0.31, 1.84),
        (0.24, 2.04),
        (0.18, 2.16),
    ]
    mb.add_lathe(shade_profile, "secondary", segs=18, cap_bot=False, cap_top=True, cap_zone="accent")
    # Decorative bottom & top scalloped trim rings
    mb.add_torus((0.0, 1.64, 0.0), 0.35, 0.022 if spec.variant == "doll" else 0.016, "accent", major_segs=18, minor_segs=6)
    mb.add_torus((0.0, 2.16, 0.0), 0.18, 0.016, "accent", major_segs=16, minor_segs=6)
    # Finial orb on top
    mb.add_sphere((0.0, 2.24, 0.0), (0.048, 0.058, 0.048), "accent", rings=6, segs=8)


def _build_tv(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    w = 1.44
    d = 0.84
    leg_h = 0.34
    cab_h = 0.78
    cab_y = leg_h + cab_h * 0.5
    # Four splayed tapered wooden legs
    for sx in (-1.0, 1.0):
        for sz in (-1.0, 1.0):
            mb.add_cylinder(
                (sx * (w * 0.36), leg_h * 0.5, sz * (d * 0.32)),
                0.038, 0.058, leg_h + 0.04, "trim", segs=8,
                rot=(sz * -0.14, 0.0, sx * 0.14),
            )
    # Cute pastel pink wooden TV cabinet
    mb.add_box((0.0, cab_y, 0.0), (w, cab_h, d), "primary")
    # Rounded trim bezel around front face (-Z), cleanly proud of cabinet
    mb.add_box((0.0, cab_y, -d * 0.50 - 0.024), (w * 0.94, cab_h * 0.90, 0.042), "trim")
    # Glowing sky-blue CRT screen on left two-thirds, cleanly proud of bezel
    mb.add_box((-0.18, cab_y, -d * 0.50 - 0.056), (0.86, 0.58, 0.028), "secondary")
    # Two retro cream rotary dial knobs & speaker slot on right third
    mb.add_cylinder((0.46, cab_y + 0.17, -d * 0.50 - 0.072), 0.076, 0.072, 0.058, "accent", segs=12, rot=(math.pi * 0.5, 0.0, 0.0))
    mb.add_cylinder((0.46, cab_y - 0.01, -d * 0.50 - 0.072), 0.076, 0.072, 0.058, "accent", segs=12, rot=(math.pi * 0.5, 0.0, 0.0))
    mb.add_box((0.46, cab_y - 0.21, -d * 0.50 - 0.056), (0.26, 0.15, 0.026), "detail1")
    # V-shaped rabbit-ear antennae with cute pastel balls on top
    base_y = leg_h + cab_h
    mb.add_sphere((0.0, base_y + 0.03, -0.02), (0.09, 0.05, 0.07), "trim", rings=5, segs=8)
    for sx in (-1.0, 1.0):
        mb.add_cylinder((sx * 0.16, base_y + 0.22, -0.02), 0.016, 0.012, 0.44, "detail4", segs=6, rot=(0.0, 0.0, sx * -0.58))
        mb.add_sphere((sx * 0.28, base_y + 0.40, -0.02), (0.038, 0.038, 0.038), "accent", rings=6, segs=8)


def _build_clock_clean(mb: StaticMeshBuilder, spec: FurnitureSpec) -> None:
    """Antique sepia grandfather clock with upright front-facing (`-Z`) flower dial."""
    # Stepped plinth base
    mb.add_box((0.0, 0.08, 0.0), (0.58, 0.16, 0.48), "trim")
    mb.add_box((0.0, 0.24, 0.0), (0.50, 0.18, 0.42), "primary")
    # Narrow waist column
    mb.add_box((0.0, 1.02, 0.02), (0.42, 1.40, 0.36), "primary")
    # Pendulum window inset on front (-Z)
    mb.add_box((0.0, 0.98, -0.165), (0.24, 0.88, 0.03), "detail1")
    # Shiny golden pendulum rod & bob
    mb.add_cylinder((0.0, 1.04, -0.19), 0.014, 0.014, 0.56, "accent", segs=6)
    mb.add_cylinder((0.0, 0.74, -0.19), 0.072, 0.072, 0.032, "accent", segs=12, rot=(math.pi * 0.5, 0.0, 0.0))
    # Upper clock hood
    mb.add_box((0.0, 1.98, -0.01), (0.54, 0.58, 0.44), "primary")
    mb.add_box((0.0, 2.29, -0.02), (0.60, 0.08, 0.48), "trim")
    # Arched crest with brass finial
    mb.add_sphere((0.0, 2.34, -0.01), (0.25, 0.18, 0.20), "primary", rings=7, segs=12)
    mb.add_sphere((0.0, 2.54, -0.01), (0.055, 0.070, 0.055), "accent", rings=6, segs=8)
    # Upright circular flower dial disk facing -Z
    segs = 18
    cy, cz, r = 1.98, -0.250, 0.21
    ci = mb.sv((0.0, cy, cz), (0.0, 0.0, -1.0), _zone_uv("secondary", 0.5, 0.5, 0.02))
    ring: list[int] = []
    for j in range(segs + 1):
        ang = 2.0 * math.pi * j / segs
        ca, sa = math.cos(ang), math.sin(ang)
        ring.append(
            mb.sv(
                (ca * r, cy + sa * r, cz),
                (0.0, 0.0, -1.0),
                _zone_uv("secondary", 0.5 + 0.48 * ca, 0.5 - 0.48 * sa, 0.02),
            )
        )
    for j in range(segs):
        mb.add_tri(ci, ring[j], ring[j + 1])
    # Gold clock bezel
    mb.add_torus((0.0, cy, cz - 0.004), 0.212, 0.020, "accent", major_segs=18, minor_segs=6, rot=(math.pi * 0.5, 0.0, 0.0))


_BUILDERS: dict[str, Callable[[StaticMeshBuilder, FurnitureSpec], None]] = {
    "plant": _build_plant,
    "chair": _build_chair,
    "rockingchair": _build_rockingchair,
    "rug": _build_rug,
    "bed": _build_bed,
    "table": _build_table,
    "lowtable": _build_lowtable,
    "bookshelf": _build_bookshelf,
    "fireplace": _build_fireplace,
    "cupboard": _build_cupboard,
    "floorlamp": _build_floorlamp,
    "tv": _build_tv,
    "clock": _build_clock_clean,
}


def build_furniture_mesh(spec: FurnitureSpec) -> SmdlMesh:
    mb = StaticMeshBuilder()
    _BUILDERS[spec.kind](mb, spec)
    mesh = mb.to_static_mesh()
    # Ground cleanly to floor (rugs keep tiny hover offset so they never z-fight)
    min_y = min(p[1] for p in mesh.positions)
    target_min_y = 0.008 if spec.kind == "rug" else 0.0
    dy = target_min_y - min_y
    if abs(dy) > 1e-6:
        mesh = SmdlMesh(
            positions=[(x, y + dy, z) for x, y, z in mesh.positions],
            normals=mesh.normals,
            uvs=mesh.uvs,
            submeshes=mesh.submeshes,
            bone_names=mesh.bone_names,
            blend_indices=None,
            blend_weights=None,
        )
    return mesh


# ---------------------------------------------------------------------------
# Procedural 256x256 pastel RGBA texture generator
# ---------------------------------------------------------------------------


def _paint_wood_grain(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB, seed: int = 0) -> None:
    x0, y0, x1, y1 = box
    draw.rectangle(box, fill=(*base, 255))
    light = _tint(base, 1.12)
    dark = _tint(base, 0.86)
    plank_h = max(16, (y1 - y0) // 4)
    for y in range(y0, y1):
        rel = y - y0
        if rel % plank_h == 0 and rel > 0:
            draw.line([(x0, y), (x1, y)], fill=(*_tint(base, 0.78), 255), width=1)
        wave = math.sin((rel + seed * 7) * 0.24) + 0.5 * math.cos((rel + seed * 3) * 0.55)
        col = light if wave > 0.35 else (dark if wave < -0.55 else None)
        if col is not None:
            draw.line([(x0, y), (x1, y)], fill=(*col, 255), width=1)
    # Subtle soft knot ovals
    if x1 - x0 >= 96:
        for kx, ky, kr in ((x0 + 34, y0 + 24, 5), (x0 + 92, y0 + 78, 4)):
            draw.ellipse((kx - kr, ky - kr // 2, kx + kr, ky + kr // 2), outline=(*dark, 255), width=1)


def _paint_bricks(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB) -> None:
    x0, y0, x1, y1 = box
    mortar = _mix(base, (242, 232, 218), 0.72)
    draw.rectangle(box, fill=(*mortar, 255))
    bh = 16
    bw = 32
    rows = (y1 - y0) // bh + 1
    for r in range(rows):
        ry0 = y0 + r * bh + 2
        ry1 = min(y1, ry0 + bh - 3)
        off = (bw // 2) if (r % 2 == 1) else 0
        x = x0 - off
        idx = r * 5
        while x < x1:
            bx0 = max(x0, x + 2)
            bx1 = min(x1, x + bw - 2)
            if bx1 > bx0 and ry1 > ry0:
                shade = 0.90 + 0.20 * ((idx * 17) % 7) / 6.0
                draw.rounded_rectangle((bx0, ry0, bx1, ry1), radius=2, fill=(*_tint(base, shade), 255))
            x += bw
            idx += 1


def _paint_ceramic(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB, stripe: RGB) -> None:
    x0, y0, x1, y1 = box
    draw.rectangle(box, fill=(*base, 255))
    # Subtle soft vertical highlight glaze band & cute horizontal stripe
    for y in range(y0, y1):
        t = (y - y0) / max(1, y1 - y0 - 1)
        f = 1.08 - 0.16 * t
        draw.line([(x0, y), (x1, y)], fill=(*_tint(base, f), 255))
    sy = y0 + int((y1 - y0) * 0.42)
    draw.rectangle((x0, sy, x1, sy + 12), fill=(*stripe, 255))
    draw.line([(x0, sy - 3), (x1, sy - 3)], fill=(*_tint(stripe, 0.96), 255), width=2)


def _paint_quilted_fabric(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB, accent: RGB) -> None:
    x0, y0, x1, y1 = box
    draw.rectangle(box, fill=(*base, 255))
    stitch = _tint(base, 0.88)
    step = 20
    for d in range(-(y1 - y0), x1 - x0 + (y1 - y0), step):
        draw.line([(x0 + d, y0), (x0 + d + (y1 - y0), y1)], fill=(*stitch, 255), width=1)
        draw.line([(x0 + d, y1), (x0 + d + (y1 - y0), y0)], fill=(*stitch, 255), width=1)
    # Soft tiny dots at diamond corners
    for y in range(y0 + step // 2, y1, step):
        for x in range(x0 + step // 2, x1, step):
            draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=(*accent, 255))


def _paint_gingham(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB, stripe: RGB) -> None:
    x0, y0, x1, y1 = box
    draw.rectangle(box, fill=(*base, 255))
    mid = _mix(base, stripe, 0.50)
    deep = _mix(base, stripe, 0.90)
    step = 16
    for y in range(y0, y1, step):
        if ((y - y0) // step) % 2 == 0:
            draw.rectangle((x0, y, x1, min(y1, y + step)), fill=(*mid, 255))
    for x in range(x0, x1, step):
        if ((x - x0) // step) % 2 == 0:
            for y in range(y0, y1, step):
                col = deep if ((y - y0) // step) % 2 == 0 else mid
                draw.rectangle((x, y, min(x1, x + step), min(y1, y + step)), fill=(*col, 255))


def _paint_rug_top(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], spec: FurnitureSpec) -> None:
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    max_r = (x1 - x0) * 0.5
    draw.rectangle(box, fill=(*spec.primary, 255))
    if spec.variant == "braided":
        # Concentric cozy braided pastel rings
        rings = [
            (1.00, spec.trim),
            (0.90, spec.primary),
            (0.76, spec.secondary),
            (0.66, spec.accent),
            (0.52, spec.primary),
            (0.38, spec.secondary),
            (0.24, spec.accent),
            (0.14, spec.primary),
        ]
        for rf, col in rings:
            r = max_r * rf
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*col, 255))
    else:
        # Polka dot pastel rug with braided outer border
        draw.ellipse((cx - max_r, cy - max_r, cx + max_r, cy + max_r), fill=(*spec.trim, 255))
        r_in = max_r * 0.89
        draw.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=(*spec.primary, 255))
        r_mid = max_r * 0.83
        draw.ellipse((cx - r_mid, cy - r_mid, cx + r_mid, cy + r_mid), outline=(*spec.secondary, 255), width=2)
        # Cheerful evenly spaced polka dots
        draw.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=(*spec.secondary, 255))
        for ring_r, count, dot_r in ((0.34 * max_r, 6, 7), (0.64 * max_r, 12, 7)):
            for k in range(count):
                ang = 2.0 * math.pi * k / count + (0.26 if count == 12 else 0.0)
                dx = cx + math.cos(ang) * ring_r
                dy = cy + math.sin(ang) * ring_r
                draw.ellipse((dx - dot_r, dy - dot_r, dx + dot_r, dy + dot_r), fill=(*spec.secondary, 255))


def _paint_foliage(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB) -> None:
    x0, y0, x1, y1 = box
    cx = (x0 + x1) * 0.5
    draw.rectangle(box, fill=(*base, 255))
    light = _tint(base, 1.18)
    dark = _tint(base, 0.80)
    # Center vein & diagonal leaf veins
    draw.line([(cx, y0 + 8), (cx, y1 - 8)], fill=(*light, 255), width=4)
    for y in range(y0 + 20, y1 - 16, 18):
        draw.line([(cx, y), (x0 + 18, y + 14)], fill=(*dark, 255), width=2)
        draw.line([(cx, y), (x1 - 18, y + 14)], fill=(*dark, 255), width=2)


def _paint_pleats(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB) -> None:
    x0, y0, x1, y1 = box
    for x in range(x0, x1):
        t = (x - x0) / max(1, x1 - x0 - 1)
        pleat = 0.5 + 0.5 * math.cos(t * math.pi * 16.0)
        col = _tint(base, 0.88 + 0.16 * pleat)
        draw.line([(x, y0), (x, y1)], fill=(*col, 255))
    # Soft warm lamp glow gradient toward bottom
    for y in range(y0 + (y1 - y0) // 2, y1):
        t = (y - (y0 + (y1 - y0) // 2)) / max(1, (y1 - y0) // 2)
        draw.line([(x0, y), (x1, y)], fill=(*_mix(_tint(base, 1.02), (255, 248, 224), t * 0.35), 255), width=1)


def _paint_tv_screen(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], base: RGB) -> None:
    x0, y0, x1, y1 = box
    draw.rectangle(box, fill=(*_tint(base, 0.72), 255))
    pad = 8
    draw.rounded_rectangle((x0 + pad, y0 + pad, x1 - pad, y1 - pad), radius=14, fill=(*base, 255))
    # Soft sky gradient & diagonal glass reflection shine
    for y in range(y0 + pad + 4, y1 - pad - 4):
        t = (y - (y0 + pad)) / max(1, y1 - y0 - 2 * pad)
        col = _mix(_tint(base, 1.15), _tint(base, 0.85), t)
        draw.line([(x0 + pad + 6, y), (x1 - pad - 6, y)], fill=(*col, 255))
    # Cute cloud-like shine ribbon
    draw.polygon(
        [(x0 + 22, y0 + 18), (x0 + 48, y0 + 18), (x0 + 24, y0 + 68), (x0 + 14, y0 + 60)],
        fill=(238, 252, 255, 255),
    )
    draw.ellipse((x0 + 66, y0 + 28, x0 + 96, y0 + 48), fill=(240, 250, 255, 255))
    draw.ellipse((x0 + 82, y0 + 22, x0 + 108, y0 + 46), fill=(240, 250, 255, 255))


def _paint_clock_face(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], spec: FurnitureSpec) -> None:
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
    r = (x1 - x0) * 0.46
    draw.rectangle(box, fill=(*spec.secondary, 255))
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(*spec.secondary, 255), outline=(*spec.accent, 255), width=4)
    # Cute soft pastel flower petals in center of clock dial
    petal_col = _mix(spec.accent, (250, 198, 206), 0.55)
    for k in range(6):
        ang = 2.0 * math.pi * k / 6.0
        px = cx + math.cos(ang) * 16
        py = cy + math.sin(ang) * 16
        draw.ellipse((px - 10, py - 10, px + 10, py + 10), fill=(*petal_col, 255))
    draw.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=(*spec.accent, 255))
    # 12 hour tick marks
    for k in range(12):
        ang = 2.0 * math.pi * k / 12.0 - math.pi * 0.5
        r_in = r * (0.72 if k % 3 == 0 else 0.80)
        r_out = r * 0.90
        draw.line(
            [(cx + math.cos(ang) * r_in, cy + math.sin(ang) * r_in), (cx + math.cos(ang) * r_out, cy + math.sin(ang) * r_out)],
            fill=(*spec.trim, 255),
            width=3 if k % 3 == 0 else 2,
        )
    # Clock hands (charming 10:10 pose!)
    draw.line([(cx, cy), (cx - 22, cy - 16)], fill=(*spec.trim, 255), width=5)
    draw.line([(cx, cy), (cx + 28, cy - 22)], fill=(*spec.trim, 255), width=3)
    draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=(*spec.trim, 255))


def generate_furniture_texture(spec: FurnitureSpec, size: int = 256) -> Image.Image:
    im = Image.new("RGBA", (size, size), (*spec.primary, 255))
    draw = ImageDraw.Draw(im)

    p_box = _zone_px("primary", size)
    s_box = _zone_px("secondary", size)
    t_box = _zone_px("trim", size)
    a_box = _zone_px("accent", size)

    # Paint primary hero 128x128 tile
    if spec.kind == "plant":
        _paint_ceramic(draw, p_box, spec.primary, spec.trim)
        _paint_foliage(draw, s_box, spec.secondary)
    elif spec.kind == "rug":
        _paint_rug_top(draw, p_box, spec)
        draw.rectangle(s_box, fill=(*spec.secondary, 255))
    elif spec.kind == "fireplace":
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 11)
        _paint_bricks(draw, s_box, spec.secondary)
    elif spec.kind == "floorlamp":
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 7)
        _paint_pleats(draw, s_box, spec.secondary)
    elif spec.kind == "tv":
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 5)
        _paint_tv_screen(draw, s_box, spec.secondary)
    elif spec.kind == "clock":
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 9)
        _paint_clock_face(draw, s_box, spec)
    elif spec.kind == "lowtable":
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 5)
        _paint_gingham(draw, s_box, spec.secondary, spec.primary)
    elif spec.kind in ("chair", "rockingchair", "bed"):
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 13)
        _paint_quilted_fabric(draw, s_box, spec.secondary, spec.accent)
    else:
        _paint_wood_grain(draw, p_box, spec.primary, seed=spec.fid % 11)
        draw.rectangle(s_box, fill=(*spec.secondary, 255))

    # Paint trim & accent 64x64 tiles
    _paint_wood_grain(draw, t_box, spec.trim, seed=spec.fid % 17)
    draw.rectangle(a_box, fill=(*spec.accent, 255))
    if spec.kind in ("table", "lowtable", "bed"):
        # Subtle delicate lace/stitch border along accent tile
        ax0, ay0, ax1, ay1 = a_box
        for x in range(ax0 + 4, ax1 - 4, 8):
            draw.ellipse((x - 2, ay0 + 4, x + 2, ay0 + 8), fill=(*_tint(spec.accent, 1.12), 255))

    # Paint detail swatches (books, dishes, soil, fire, speaker grille, dark cavity)
    if spec.kind == "plant":
        details = {
            "detail1": (104, 72, 54),       # rich cocoa soil
            "detail2": _tint(spec.secondary, 0.85),
            "detail3": _tint(spec.accent, 1.05),
            "detail4": spec.trim,
            "detail5": spec.secondary,
            "detail6": spec.accent,
        }
    elif spec.kind == "fireplace":
        details = {
            "detail1": (48, 34, 30),        # soot interior
            "detail2": (244, 128, 56),      # warm flame outer
            "detail3": (248, 224, 198),
            "detail4": (232, 194, 100),
            "detail5": spec.secondary,
            "detail6": spec.accent,
        }
    elif spec.kind == "tv":
        details = {
            "detail1": _tint(spec.trim, 0.65),   # speaker grille bg
            "detail2": spec.secondary,
            "detail3": spec.accent,
            "detail4": (214, 218, 224),          # chrome rabbit ears
            "detail5": spec.trim,
            "detail6": spec.accent,
        }
    elif spec.kind == "clock":
        details = {
            "detail1": (68, 52, 42),        # glass pendulum cavity
            "detail2": spec.secondary,
            "detail3": spec.accent,
            "detail4": (232, 194, 100),
            "detail5": (180, 212, 224),
            "detail6": spec.accent,
        }
    elif spec.kind == "country_heart" or spec.kind == "chair":
        # Ensure chair/rockingchair heart emblem reads clearly warm coral/cream
        details = {
            "detail1": _mix(spec.accent, (242, 134, 128), 0.58),  # warm heart coral
            "detail2": (162, 218, 186),
            "detail3": (248, 224, 148),
            "detail4": (198, 174, 232),
            "detail5": (158, 206, 240),
            "detail6": (248, 190, 146),
        }
    else:
        # Cheerful pastel book spines & kitchenware swatches
        details = {
            "detail1": (238, 152, 158),     # strawberry coral
            "detail2": (162, 218, 186),     # mint cream
            "detail3": (248, 224, 148),     # butter lemon
            "detail4": (198, 174, 232),     # soft lavender
            "detail5": (158, 206, 240),     # sky pastel
            "detail6": (248, 190, 146),     # apricot peach
        }
    for zname, col in details.items():
        box = _zone_px(zname, size)
        draw.rectangle(box, fill=(*col, 255))
        if spec.kind == "bookshelf":
            # Gold spine bands on books!
            bx0, by0, bx1, by1 = box
            draw.rectangle((bx0, by0 + 10, bx1, by0 + 15), fill=(248, 236, 186, 255))
            draw.rectangle((bx0, by1 - 15, bx1, by1 - 10), fill=(248, 236, 186, 255))
        elif spec.kind == "tv" and zname == "detail1":
            # Speaker horizontal grille slots
            bx0, by0, bx1, by1 = box
            for y in range(by0 + 8, by1 - 6, 9):
                draw.rectangle((bx0 + 6, y, bx1 - 6, y + 3), fill=(*_tint(spec.accent, 0.90), 255))

    return im


# ---------------------------------------------------------------------------
# Crisp 128x128 RGBA UI icon renderer (3/4 isometric software rasterizer)
# ---------------------------------------------------------------------------


def _rot_view(p: Vec3, yaw_rad: float, pitch_rad: float) -> Vec3:
    # Yaw around Y so front (-Z) rotates cleanly towards camera (+Z look -> screen front)
    cy, sy = math.cos(yaw_rad), math.sin(yaw_rad)
    # Mirror Z into camera space so model front (-Z) points towards viewer (+cam_z)
    x, y, z = p[0], p[1], -p[2]
    x1 = x * cy + z * sy
    z1 = -x * sy + z * cy
    cp, sp = math.cos(pitch_rad), math.sin(pitch_rad)
    y2 = y * cp - z1 * sp
    z2 = y * sp + z1 * cp
    return (x1, y2, z2)


def render_furniture_icon(mesh: SmdlMesh, tex: Image.Image, spec: FurnitureSpec, size: int = 128) -> Image.Image:
    """Render a crisp 128x128 RGBA icon via a true per-pixel Z-buffered UV rasterizer."""
    ss = size * 2  # 256x256 supersampled canvas -> crisp LANCZOS downscale
    canvas = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))

    yaw = math.radians(spec.icon_yaw)
    pitch = math.radians(spec.icon_pitch)

    t_pos = [_rot_view(p, yaw, pitch) for p in mesh.positions]
    t_nrm = [_rot_view(n, yaw, pitch) for n in mesh.normals]

    xs = [p[0] for p in t_pos]
    ys = [p[1] for p in t_pos]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span = max(max_x - min_x, max_y - min_y, 1e-4)
    scale = (ss * 0.78) / span
    mid_x = (min_x + max_x) * 0.5
    mid_y = (min_y + max_y) * 0.5

    # Soft rounded ground drop shadow ellipse
    sh_rx = (max_x - min_x) * scale * 0.44
    sh_ry = max(8.0, (max_y - min_y) * scale * (0.36 if spec.kind == "rug" else 0.14))
    sh_cx = ss * 0.5
    sh_cy = ss * 0.5 + (mid_y - min_y) * scale * (0.04 if spec.kind == "rug" else 0.90)
    shadow = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.ellipse((sh_cx - sh_rx, sh_cy - sh_ry, sh_cx + sh_rx, sh_cy + sh_ry), fill=(120, 88, 72, 62))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=6))

    # Special razor-sharp textured ellipse composite for rugs so braided rings & dots pop!
    if spec.kind == "rug":
        draw = ImageDraw.Draw(canvas)
        p_box = _zone_px("primary", tex.width)
        top_tex = tex.crop(p_box)
        mask = Image.new("L", top_tex.size, 0)
        ImageDraw.Draw(mask).ellipse((2, 2, top_tex.width - 3, top_tex.height - 3), fill=255)
        w_out = int(ss * 0.84)
        h_out = max(24, int(w_out * math.sin(pitch)))
        draw.ellipse(
            (ss * 0.5 - w_out * 0.5, ss * 0.5 - h_out * 0.5 + 8, ss * 0.5 + w_out * 0.5, ss * 0.5 + h_out * 0.5 + 8),
            fill=(*spec.trim, 255),
        )
        disc = top_tex.resize((w_out, h_out), Image.Resampling.LANCZOS)
        disc_mask = mask.resize((w_out, h_out), Image.Resampling.LANCZOS)
        canvas.paste(disc, (int(ss * 0.5 - w_out * 0.5), int(ss * 0.5 - h_out * 0.5)), disc_mask)
        out = Image.alpha_composite(shadow, canvas)
        return out.resize((size, size), Image.Resampling.LANCZOS)

    # Fast pure-Python per-pixel Z-buffer + per-pixel UV sampling + Lambertian shading
    tw, th = tex.size
    tex_px = list(tex.get_flattened_data() if hasattr(tex, "get_flattened_data") else tex.getdata())
    buf = bytearray(ss * ss * 4)
    zbuf = [-1e9] * (ss * ss)
    half = ss * 0.5
    lx, ly, lz = _normalize((0.40, 0.72, 0.56))
    tw_m1, th_m1 = tw - 1, th - 1

    # Pre-project vertices to screen space
    sx_arr = [half + (p[0] - mid_x) * scale for p in t_pos]
    sy_arr = [half - (p[1] - mid_y) * scale for p in t_pos]
    sz_arr = [p[2] for p in t_pos]
    uvs = mesh.uvs

    for sub in mesh.submeshes:
        for i in range(0, len(sub), 3):
            ia, ib, ic = sub[i], sub[i + 1], sub[i + 2]
            ax, ay, az = sx_arr[ia], sy_arr[ia], sz_arr[ia]
            bx, by, bz = sx_arr[ib], sy_arr[ib], sz_arr[ib]
            cx, cy, cz = sx_arr[ic], sy_arr[ic], sz_arr[ic]

            # 2D signed screen area (remember screen Y points down)
            area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
            if abs(area) < 1e-4:
                continue
            # Outward normal check (cull back faces cleanly)
            na, nb, nc = t_nrm[ia], t_nrm[ib], t_nrm[ic]
            nx = na[0] + nb[0] + nc[0]
            ny = na[1] + nb[1] + nc[1]
            nz = na[2] + nb[2] + nc[2]
            nlen = math.sqrt(nx * nx + ny * ny + nz * nz)
            if nlen > 1e-6:
                inv_n = 1.0 / nlen
                nx *= inv_n
                ny *= inv_n
                nz *= inv_n
            if nz < -0.05:
                continue

            minx = max(0, int(math.floor(min(ax, bx, cx))))
            maxx = min(ss - 1, int(math.ceil(max(ax, bx, cx))))
            miny = max(0, int(math.floor(min(ay, by, cy))))
            maxy = min(ss - 1, int(math.ceil(max(ay, by, cy))))
            if minx > maxx or miny > maxy:
                continue

            inv_area = 1.0 / area
            ndotl = nx * lx + ny * ly + nz * lz
            shade = 0.72 + 0.34 * (ndotl if ndotl > 0.0 else 0.0)

            ua, va = uvs[ia]
            ub, vb = uvs[ib]
            uc, vc = uvs[ic]

            # Edge coefficients for fast barycentric rasterization (positive inside when area > 0)
            if area < 0.0:
                bx, by, bz, cx, cy, cz = cx, cy, cz, bx, by, bz
                ub, vb, uc, vc = uc, vc, ub, vb
                inv_area = -inv_area

            dw0x = by - cy
            dw1x = cy - ay
            dw2x = ay - by

            for py in range(miny, maxy + 1):
                fy = py + 0.5
                row_off = py * ss
                sx0 = minx + 0.5
                w0_row = (sx0 - bx) * (by - cy) + (fy - by) * (cx - bx)
                w1_row = (sx0 - cx) * (cy - ay) + (fy - cy) * (ax - cx)
                w2_row = (sx0 - ax) * (ay - by) + (fy - ay) * (bx - ax)
                for px in range(minx, maxx + 1):
                    if w0_row >= -1e-4 and w1_row >= -1e-4 and w2_row >= -1e-4:
                        l0 = w0_row * inv_area
                        l1 = w1_row * inv_area
                        l2 = w2_row * inv_area
                        z = l0 * az + l1 * bz + l2 * cz
                        idx = row_off + px
                        if z > zbuf[idx]:
                            zbuf[idx] = z
                            u = l0 * ua + l1 * ub + l2 * uc
                            v = l0 * va + l1 * vb + l2 * vc
                            tx = int(u * tw_m1 + 0.5)
                            ty = int(v * th_m1 + 0.5)
                            if tx < 0:
                                tx = 0
                            elif tx > tw_m1:
                                tx = tw_m1
                            if ty < 0:
                                ty = 0
                            elif ty > th_m1:
                                ty = th_m1
                            r, g, b, _a = tex_px[ty * tw + tx]
                            rr = int(r * shade)
                            gg = int(g * shade)
                            bb = int(b * shade)
                            o = idx * 4
                            buf[o] = 255 if rr > 255 else rr
                            buf[o + 1] = 255 if gg > 255 else gg
                            buf[o + 2] = 255 if bb > 255 else bb
                            buf[o + 3] = 255
                    w0_row += dw0x
                    w1_row += dw1x
                    w2_row += dw2x

    canvas = Image.frombytes("RGBA", (ss, ss), bytes(buf))

    # Subtle soft outer outline for authentic UI icon pop
    alpha = canvas.split()[3]
    dilated = alpha.filter(ImageFilter.MaxFilter(5))
    outline_col = _tint(spec.trim, 0.62)
    outline = Image.new("RGBA", (ss, ss), (*outline_col, 0))
    outline.putalpha(dilated.point(lambda a: int(a * 0.72)))

    composed = Image.alpha_composite(shadow, outline)
    composed = Image.alpha_composite(composed, canvas)
    return composed.resize((size, size), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Compact PNG serialization & full asset bundle generation
# ---------------------------------------------------------------------------


def _encode_png(im: Image.Image, max_colors: int = 96) -> bytes:
    """Save crisp, compact RGBA PNG (quantized palette when helpful)."""
    # Preserve full RGBA alpha cleanly via FASTOCTREE
    q = im.convert("RGBA").quantize(colors=max_colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
    buf = io.BytesIO()
    q.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def generate_furniture_assets(spec: FurnitureSpec) -> dict[str, bytes]:
    """Generate `.mdl`, `.pm`, `tex/<stem>.png`, and `image/icon/furniture/<id>_0.png`."""
    rel_pm = Path("res/furniture") / spec.rel_pm
    parent = rel_pm.parent
    stem = rel_pm.stem

    mesh = build_furniture_mesh(spec)
    mdl_bytes = write_smdl(mesh)
    bnd = compute_bounds(mesh.positions)
    pm_bytes = encode_pm(
        model_filename=f"{stem}.mdl",
        texture_path=f"tex/{stem}.png",
        material_name=f"{stem}_mt",
        bnd=bnd,
    )
    tex_img = generate_furniture_texture(spec, size=256)
    tex_bytes = _encode_png(tex_img, max_colors=96)
    icon_img = render_furniture_icon(mesh, tex_img, spec, size=128)
    icon_bytes = _encode_png(icon_img, max_colors=96)

    return {
        (parent / f"{stem}.mdl").as_posix(): mdl_bytes,
        rel_pm.as_posix(): pm_bytes,
        (parent / "tex" / f"{stem}.png").as_posix(): tex_bytes,
        f"image/icon/furniture/{spec.fid}_0.png": icon_bytes,
    }


def generate_all_furniture(out_dir: Path | None = None) -> dict[str, bytes]:
    """Generate all 25 Tier 1 + Tier 2 furniture models, `.pm`s, textures, and icons."""
    all_assets: dict[str, bytes] = {}
    for spec in FURNITURE_SPECS:
        bundle = generate_furniture_assets(spec)
        for rel_path, data in bundle.items():
            all_assets[rel_path] = data
            if out_dir is not None:
                dest = out_dir / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
    return all_assets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate 25 curated 3D furniture models and 128x128 UI icons.")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "curated",
        help="Target curated assets directory (default: tools/tools/assets/curated)",
    )
    args = parser.parse_args(argv)
    assets = generate_all_furniture(args.out_dir)
    total = sum(len(v) for v in assets.values())
    print(f"Generated {len(FURNITURE_SPECS)} furniture items ({len(assets)} files, {total:,} bytes / {total / 1024:.1f} KiB) into {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
