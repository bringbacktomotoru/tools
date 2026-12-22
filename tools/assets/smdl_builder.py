#!/usr/bin/env python3
"""Reverse-engineered CyberStep `.smdl` parser/writer & chibi character mesh generator.

Binary `.smdl` format (verified byte-exact across all 395 `.smdl` files in `0-0111.sxr`):
  All multi-byte integers and floats are BIG-ENDIAN (`>`).

  Header (14 bytes):
    magic       : 4s   = b"SMDL"
    version     : u16  = 1
    num_streams : u32  = 3 (static) or 5 (skinned)
    vbo_bytes   : u32  = vertex_count * runtime_stride

  Vertex Attribute Streams (Structure-of-Arrays; repeated `num_streams` times):
    attr        : u8   (0=POSITION, 1=NORMAL, 4=TEXCOORD0, 6=BLENDINDICES, 7=BLENDWEIGHT)
    fmt         : u8   (1=f32, 2=u8, 3=u16_unorm, 4=i16_snorm, 5=u8)
    normalized  : u8   (0=unnormalized, 1=normalized)
    components  : u8   (3 for pos/nrm, 2 for uv0, 4 for blend indices/weights)
    stride      : u8   (runtime interleaved VBO stride: 32 static, 36 skinned/i16nrm, 44 skinned/f32nrm)
    reserved    : u32  = 0
    vbo_offset  : u8   (byte offset inside runtime interleaved VBO)
    count       : u32  = vertex_count
    data        : raw array of `count * components * sizeof(fmt)` bytes

    Standard layouts:
      Static (stride=32):
        0 POSITION     f32x3       @ 0x00
        1 NORMAL       i16_snormx3 @ 0x10
        4 TEXCOORD0    f32x2       @ 0x18
      Skinned compact (stride=36, matches book/sewingmachine/tambourine/etc.):
        0 POSITION     f32x3       @ 0x00
        1 NORMAL       i16_snormx3 @ 0x10
        4 TEXCOORD0    u16_unormx2 @ 0x18
        6 BLENDINDICES u8x4        @ 0x1c
        7 BLENDWEIGHT  u8x4 norm   @ 0x20  (weights sum to 255)
      Skinned full (stride=44, used by `_face.mdl` morph meshes):
        0 POSITION     f32x3       @ 0x00
        1 NORMAL       f32x3       @ 0x10
        4 TEXCOORD0    u16_unormx2 @ 0x20
        6 BLENDINDICES u8x4        @ 0x24
        7 BLENDWEIGHT  u8x4 norm   @ 0x28

  Submeshes (index buffers, CCW triangle winding):
    vbuf_id     : u32  = 0
    num_sub     : u8
    For each submesh i in 0..num_sub-1:
      if i > 0:
        vbuf_id : u32  = 0
      prim      : u8   = 4 (GL_TRIANGLES)
      pad       : u8   = 0
      idx_fmt   : u16  = 3 (u16 indices)
      ib_bytes  : u32  = index_count * 2
      icount    : u32  = index_count
      indices   : u16[icount]

  Bone Palette (names only — hierarchy & inverse bind matrices live in `.smot`!):
    reserved0   : u32  = 0
    reserved1   : u32  = 0
    num_bones   : u8
    For each bone:
      name_len  : u16
      name      : ASCII bytes (empty string "" for static meshes with num_bones=1)

    At runtime, `SK3DObject.assignBonesToPolygonMesh()` maps each entry in `wmapname`
    to the matching bone in the `.smot` skeleton (`body3.setMotion(scene01.mot)`), and
    `face3/rhand3/lhand3.shadowBonesTo(body3)` share `body3.bones`.

  Morph Targets (0 for body/hands/static; 1 group for `_face.mdl`):
    ext0        : u32  = 0
    num_groups  : u8
    For each morph group:
      num_chan  : u8   = 2 (position delta + normal delta)
      group_id  : u16  = 1
      pad       : u8   = 0
      num_morph : u32
      lead_pad  : u8   = 0
      For each morph:
        name_len: u16
        name    : ASCII bytes
        For each channel:
          cid   : u32  = 0
          nent  : u16
          ncomp : u8   = 3
          cflg  : u32  = 0
          data  : (u16 vert_idx, i16[ncomp] delta) * nent
        post    : u32  = 0
    eof_marker  : u32  = 0

Coordinate system & UV convention (verified against all `_face.mdl` & `kitty_face.png`):
  +Y = UP (feet at Y=0, head center around Y=1.15..1.25)
  -Z = FRONT (face faces -Z, back/tail at +Z)
  +X = CHARACTER'S LEFT (-X = character's RIGHT)
  UV0: U=0..1 left->right, V=0..1 TOP->BOTTOM of PNG (NO vertical flip!)
"""
from __future__ import annotations

import argparse
import math
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from tools.squirrel.sk_encoder import encode_sk

# ---------------------------------------------------------------------------
# Binary format constants & skeleton metadata extracted from scene01.mot
# ---------------------------------------------------------------------------

SMDL_MAGIC = b"SMDL"
SMDL_VERSION = 1

ATTR_POSITION = 0
ATTR_NORMAL = 1
ATTR_TEXCOORD0 = 4
ATTR_BLENDINDICES = 6
ATTR_BLENDWEIGHT = 7

FMT_F32 = 1
FMT_U8_ALT = 2
FMT_U16_NORM = 3
FMT_I16_NORM = 4
FMT_U8 = 5

FMT_ELEM_SIZE = {
    FMT_F32: 4,
    FMT_U8_ALT: 1,
    FMT_U16_NORM: 2,
    FMT_I16_NORM: 2,
    FMT_U8: 1,
}

PRIM_TRIANGLES = 4
IDX_FMT_U16 = 3


@dataclass(frozen=True)
class BoneDef:
    index: int
    name: str
    parent: int  # -1 for Rig_charaBodyRoot (root of character skeleton)
    pos: tuple[float, float, float]


# Exact 16-bone character skeleton extracted from 0-0111/14.smot (scene01.mot)
SCENE01_BONES: tuple[BoneDef, ...] = (
    BoneDef(0, "Rig_charaBodyRoot", -1, (0.0, 0.500, 0.0)),
    BoneDef(1, "body", 0, (0.0, 0.410, -0.0001)),
    BoneDef(2, "hip", 0, (0.0, 0.400, 0.0)),
    BoneDef(3, "arm1_L", 1, (0.330, 0.670, -0.0001)),
    BoneDef(4, "arm1_R", 1, (-0.330, 0.670, -0.0001)),
    BoneDef(5, "face", 1, (0.0, 0.850, -0.0001)),
    BoneDef(6, "leg1_L", 2, (0.240, 0.290, 0.0)),
    BoneDef(7, "leg1_R", 2, (-0.240, 0.290, 0.0)),
    BoneDef(8, "arm2_L", 3, (0.4971, 0.670, 0.010)),
    BoneDef(9, "arm2_R", 4, (-0.4971, 0.670, 0.010)),
    BoneDef(10, "leg2_L", 6, (0.240, 0.020, 0.0)),
    BoneDef(11, "leg2_R", 7, (-0.240, 0.020, 0.0)),
    BoneDef(12, "hand_L", 8, (0.6102, 0.670, 0.0)),
    BoneDef(13, "hand_R", 9, (-0.6102, 0.670, 0.0)),
    BoneDef(14, "hand_item_L", 12, (0.6827, 0.600, 0.0)),
    BoneDef(15, "hand_item_R", 13, (-0.6827, 0.600, 0.0)),
)

# Exact 16-bone rest positions from 0-0111/16.smot (scene01_kiki.mot, used by kiki & lala)
SCENE01_BONES_KIKI: tuple[BoneDef, ...] = (
    BoneDef(0, "Rig_charaBodyRoot", -1, (0.0, 0.500, 0.0)),
    BoneDef(1, "body", 0, (0.0, 0.410, 0.0)),
    BoneDef(2, "hip", 0, (0.0, 0.400, 0.0)),
    BoneDef(3, "arm1_L", 1, (0.260, 0.655, 0.0)),
    BoneDef(4, "arm1_R", 1, (-0.260, 0.655, 0.0)),
    BoneDef(5, "face", 1, (0.0, 0.850, 0.0)),
    BoneDef(6, "leg1_L", 2, (0.163, 0.290, 0.0)),
    BoneDef(7, "leg1_R", 2, (-0.163, 0.290, 0.0)),
    BoneDef(8, "arm2_L", 3, (0.4471, 0.655, 0.010)),
    BoneDef(9, "arm2_R", 4, (-0.4471, 0.655, 0.010)),
    BoneDef(10, "leg2_L", 6, (0.163, 0.020, 0.0)),
    BoneDef(11, "leg2_R", 7, (-0.163, 0.020, 0.0)),
    BoneDef(12, "hand_L", 8, (0.5532, 0.655, 0.0)),
    BoneDef(13, "hand_R", 9, (-0.5672, 0.655, 0.0)),
    BoneDef(14, "hand_item_L", 12, (0.0, 0.0, 0.0)),
    BoneDef(15, "hand_item_R", 13, (0.0, 0.0, 0.0)),
)

SCENE01_BONE_NAMES: tuple[str, ...] = tuple(b.name for b in SCENE01_BONES)
BONE_INDEX: dict[str, int] = {b.name: b.index for b in SCENE01_BONES}

# Exact 512x512 UV atlas contract matching generate_chara_textures.py (V=0 is PNG top)
UV_ZONES: dict[str, tuple[float, float, float, float]] = {
    "head": (0.00, 0.00, 0.50, 0.50),
    "ear_accent": (0.50, 0.00, 0.75, 0.25),
    "torso_front": (0.00, 0.50, 0.25, 1.00),
    "torso_back": (0.25, 0.50, 0.50, 1.00),
    "arm": (0.50, 0.25, 0.75, 0.50),
    "leg_tail": (0.50, 0.50, 0.75, 0.75),
    "hand": (0.75, 0.00, 1.00, 0.50),
    "accessory": (0.75, 0.50, 1.00, 1.00),
    # Dedicated 64x64 detail swatches inside bottom-middle padding corner
    "detail_tl": (0.50, 0.75, 0.625, 0.875),   # nose (kitty/mymelo/pocha) / sclera (keroppi)
    "detail_tr": (0.625, 0.75, 0.75, 0.875),   # whiskers (kitty) / inner face fur (mymelo/mello)
    "detail_bl": (0.50, 0.875, 0.625, 1.00),   # saturated solid bow/accent swatch
}

# Toon ramp matching kitty_face.pm (0-0111/194.sk.bin)
TOON_GRAD_SPEC = "[[0.15, 0xf6f6f6ff], [0.28, 0xfcfcfcff], [0.53, 0xffffffff]]"

# ---------------------------------------------------------------------------
# Parsed `.smdl` data model + binary reader/writer
# ---------------------------------------------------------------------------


@dataclass
class SmdlStreamMeta:
    attr: int
    fmt: int
    norm: int
    comp: int
    stride: int
    vbo_offset: int
    count: int


@dataclass
class SmdlMorphGroup:
    num_chan: int
    group_id: int
    morphs: list[tuple[str, list[bytes]]]  # (name, raw channel blobs)


@dataclass
class SmdlMesh:
    positions: list[tuple[float, float, float]]
    normals: list[tuple[float, float, float]]
    uvs: list[tuple[float, float]]
    submeshes: list[list[int]]
    bone_names: list[str]
    blend_indices: list[tuple[int, int, int, int]] | None = None
    blend_weights: list[tuple[int, int, int, int]] | None = None
    version: int = SMDL_VERSION
    streams_meta: list[SmdlStreamMeta] = field(default_factory=list)
    morph_groups: list[SmdlMorphGroup] = field(default_factory=list)

    @property
    def is_skinned(self) -> bool:
        return self.blend_indices is not None and self.blend_weights is not None


def _clamp(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    """Smooth C1 Hermite interpolation from 0 at edge0 to 1 at edge1."""
    if abs(edge1 - edge0) < 1e-8:
        return 1.0 if x >= edge1 else 0.0
    t = _clamp((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _normalize(v: tuple[float, float, float]) -> tuple[float, float, float]:
    ln = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if ln < 1e-8:
        return (0.0, 1.0, 0.0)
    return (v[0] / ln, v[1] / ln, v[2] / ln)


def _quantize_weights(weights: Iterable[tuple[int, float]]) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
    """Quantize up to 4 (bone_idx, weight) pairs into u8x4 indices + weights summing to 255."""
    merged: dict[int, float] = {}
    for bidx, w in weights:
        if w > 0.0:
            merged[int(bidx)] = merged.get(int(bidx), 0.0) + float(w)
    if not merged:
        return (0, 0, 0, 0), (255, 0, 0, 0)

    top = sorted(merged.items(), key=lambda kv: kv[1], reverse=True)[:4]
    total = sum(w for _, w in top)
    scaled = [(bi, (w / total) * 255.0) for bi, w in top]
    floors = [int(math.floor(sw)) for _, sw in scaled]
    rem = 255 - sum(floors)
    fracs = sorted(range(len(scaled)), key=lambda i: scaled[i][1] - floors[i], reverse=True)
    for k in range(rem):
        floors[fracs[k]] += 1

    idxs = [bi for bi, _ in scaled] + [0] * (4 - len(scaled))
    wts = floors + [0] * (4 - len(floors))
    return (idxs[0], idxs[1], idxs[2], idxs[3]), (wts[0], wts[1], wts[2], wts[3])


def _pack_stream_header(
    attr: int,
    fmt: int,
    norm: int,
    comp: int,
    stride: int,
    vbo_offset: int,
    count: int,
) -> bytes:
    return struct.pack(">BBBBBIBI", attr, fmt, norm, comp, stride, 0, vbo_offset, count)


def write_smdl(mesh: SmdlMesh) -> bytes:
    """Serialize an `SmdlMesh` into CyberStep `.smdl` binary format."""
    nverts = len(mesh.positions)
    if nverts == 0:
        raise ValueError("Cannot serialize empty SmdlMesh (0 vertices)")
    if nverts > 65535:
        raise ValueError(f"SMDL u16 index limit exceeded: {nverts} vertices")
    if len(mesh.normals) != nverts or len(mesh.uvs) != nverts:
        raise ValueError("positions, normals, and uvs must have identical lengths")
    if not mesh.submeshes:
        raise ValueError("SmdlMesh must contain at least one submesh")
    if not mesh.bone_names:
        raise ValueError("SmdlMesh.bone_names must contain at least one entry ([''] for static)")
    if len(mesh.bone_names) > 255:
        raise ValueError("SMDL bone palette count must fit in u8 (<= 255)")

    skinned = mesh.is_skinned
    if skinned:
        assert mesh.blend_indices is not None and mesh.blend_weights is not None
        if len(mesh.blend_indices) != nverts or len(mesh.blend_weights) != nverts:
            raise ValueError("blend_indices and blend_weights must match vertex count")
        num_streams = 5
        stride = 36
    else:
        num_streams = 3
        stride = 32

    out = bytearray()
    out += SMDL_MAGIC
    out += struct.pack(">HII", mesh.version, num_streams, nverts * stride)

    # Stream 0: POSITION (f32 x 3 @ 0x00)
    out += _pack_stream_header(ATTR_POSITION, FMT_F32, 0, 3, stride, 0x00, nverts)
    for x, y, z in mesh.positions:
        out += struct.pack(">3f", x, y, z)

    # Stream 1: NORMAL (i16_snorm x 3 @ 0x10)
    out += _pack_stream_header(ATTR_NORMAL, FMT_I16_NORM, 1, 3, stride, 0x10, nverts)
    for nx, ny, nz in mesh.normals:
        ux, uy, uz = _normalize((nx, ny, nz))
        out += struct.pack(
            ">3h",
            int(round(_clamp(ux, -1.0, 1.0) * 32767.0)),
            int(round(_clamp(uy, -1.0, 1.0) * 32767.0)),
            int(round(_clamp(uz, -1.0, 1.0) * 32767.0)),
        )

    # Stream 2: TEXCOORD0 (@ 0x18)
    if skinned:
        out += _pack_stream_header(ATTR_TEXCOORD0, FMT_U16_NORM, 1, 2, stride, 0x18, nverts)
        for u, v in mesh.uvs:
            out += struct.pack(
                ">2H",
                int(round(_clamp(u, 0.0, 1.0) * 65535.0)),
                int(round(_clamp(v, 0.0, 1.0) * 65535.0)),
            )
    else:
        out += _pack_stream_header(ATTR_TEXCOORD0, FMT_F32, 0, 2, stride, 0x18, nverts)
        for u, v in mesh.uvs:
            out += struct.pack(">2f", u, v)

    # Streams 3 & 4: skinning (skinned meshes only)
    if skinned:
        assert mesh.blend_indices is not None and mesh.blend_weights is not None
        nbones = len(mesh.bone_names)
        out += _pack_stream_header(ATTR_BLENDINDICES, FMT_U8, 0, 4, stride, 0x1C, nverts)
        for bi in mesh.blend_indices:
            for idx in bi:
                if not (0 <= idx < nbones):
                    raise ValueError(f"Bone index {idx} out of range for palette size {nbones}")
            out += struct.pack(">4B", *bi)

        out += _pack_stream_header(ATTR_BLENDWEIGHT, FMT_U8, 1, 4, stride, 0x20, nverts)
        for bw in mesh.blend_weights:
            if sum(bw) != 255:
                raise ValueError(f"Blend weights must sum to 255, got {bw} (sum={sum(bw)})")
            out += struct.pack(">4B", *bw)

    # Submeshes (index buffers)
    out += struct.pack(">IB", 0, len(mesh.submeshes))
    for i, indices in enumerate(mesh.submeshes):
        if len(indices) % 3 != 0 or len(indices) == 0:
            raise ValueError(f"Submesh {i} index count must be a positive multiple of 3, got {len(indices)}")
        if i > 0:
            out += struct.pack(">I", 0)
        ib_bytes = len(indices) * 2
        out += struct.pack(">BBHII", PRIM_TRIANGLES, 0, IDX_FMT_U16, ib_bytes, len(indices))
        for idx in indices:
            if not (0 <= idx < nverts):
                raise ValueError(f"Index {idx} out of range for {nverts} vertices")
        out += struct.pack(f">{len(indices)}H", *indices)

    # Bone palette (names only)
    out += struct.pack(">IIB", 0, 0, len(mesh.bone_names))
    for name in mesh.bone_names:
        enc = name.encode("ascii")
        out += struct.pack(">H", len(enc)) + enc

    # Morph groups (none for body/hand/static meshes)
    out += struct.pack(">IB", 0, len(mesh.morph_groups))
    for grp in mesh.morph_groups:
        out += struct.pack(">BHBIB", grp.num_chan, grp.group_id, 0, len(grp.morphs), 0)
        for mname, ch_blobs in grp.morphs:
            enc = mname.encode("ascii")
            out += struct.pack(">H", len(enc)) + enc
            for blob in ch_blobs:
                out += blob
            out += struct.pack(">I", 0)

    # EOF marker
    out += struct.pack(">I", 0)
    return bytes(out)


def parse_smdl(data: bytes) -> SmdlMesh:
    """Parse a CyberStep `.smdl` binary buffer strictly (verifying every byte to EOF)."""
    if len(data) < 14 or data[:4] != SMDL_MAGIC:
        raise ValueError("Invalid SMDL magic header")
    version, num_streams, _vbo_bytes = struct.unpack_from(">HII", data, 4)
    off = 14

    raw_streams: dict[int, tuple[SmdlStreamMeta, bytes]] = {}
    streams_meta: list[SmdlStreamMeta] = []
    for _ in range(num_streams):
        attr, fmt, norm, comp, stride, _unk, vbo_off, count = struct.unpack_from(">BBBBBIBI", data, off)
        off += 14
        elem_sz = FMT_ELEM_SIZE.get(fmt)
        if elem_sz is None:
            raise ValueError(f"Unknown SMDL attribute format {fmt} at offset 0x{off - 14:x}")
        sz = count * comp * elem_sz
        meta = SmdlStreamMeta(attr, fmt, norm, comp, stride, vbo_off, count)
        streams_meta.append(meta)
        raw_streams[attr] = (meta, data[off : off + sz])
        off += sz

    if ATTR_POSITION not in raw_streams or ATTR_NORMAL not in raw_streams or ATTR_TEXCOORD0 not in raw_streams:
        raise ValueError("SMDL missing required POSITION/NORMAL/TEXCOORD0 stream")

    pmeta, praw = raw_streams[ATTR_POSITION]
    nv = pmeta.count
    positions = [struct.unpack_from(">3f", praw, i * 12) for i in range(nv)]

    nmeta, nraw = raw_streams[ATTR_NORMAL]
    if nmeta.fmt == FMT_F32:
        normals = [struct.unpack_from(">3f", nraw, i * 12) for i in range(nv)]
    elif nmeta.fmt == FMT_I16_NORM:
        normals = [tuple(x / 32767.0 for x in struct.unpack_from(">3h", nraw, i * 6)) for i in range(nv)]
    else:
        raise ValueError(f"Unsupported NORMAL format {nmeta.fmt}")

    umeta, uraw = raw_streams[ATTR_TEXCOORD0]
    if umeta.fmt == FMT_F32:
        uvs = [struct.unpack_from(">2f", uraw, i * 8) for i in range(nv)]
    elif umeta.fmt == FMT_U16_NORM:
        uvs = [tuple(x / 65535.0 for x in struct.unpack_from(">2H", uraw, i * 4)) for i in range(nv)]
    else:
        raise ValueError(f"Unsupported TEXCOORD0 format {umeta.fmt}")

    blend_indices: list[tuple[int, int, int, int]] | None = None
    blend_weights: list[tuple[int, int, int, int]] | None = None
    if ATTR_BLENDINDICES in raw_streams and ATTR_BLENDWEIGHT in raw_streams:
        _, iraw = raw_streams[ATTR_BLENDINDICES]
        _, wraw = raw_streams[ATTR_BLENDWEIGHT]
        blend_indices = [struct.unpack_from(">4B", iraw, i * 4) for i in range(nv)]
        blend_weights = [struct.unpack_from(">4B", wraw, i * 4) for i in range(nv)]

    _u0, nsub = struct.unpack_from(">IB", data, off)
    off += 5
    submeshes: list[list[int]] = []
    for i in range(nsub):
        if i > 0:
            off += 4
        prim, _pad, idx_fmt, ib_bytes, icount = struct.unpack_from(">BBHII", data, off)
        off += 12
        if prim != PRIM_TRIANGLES or idx_fmt != IDX_FMT_U16:
            raise ValueError(f"Unsupported submesh prim={prim} idx_fmt={idx_fmt}")
        if ib_bytes != icount * 2:
            raise ValueError(f"Index buffer size mismatch: {ib_bytes} != {icount * 2}")
        submeshes.append(list(struct.unpack_from(f">{icount}H", data, off)))
        off += ib_bytes

    _t0, _t1, nbones = struct.unpack_from(">IIB", data, off)
    off += 9
    bone_names: list[str] = []
    for _ in range(nbones):
        ln = struct.unpack_from(">H", data, off)[0]
        off += 2
        bone_names.append(data[off : off + ln].decode("ascii"))
        off += ln

    ext0, n_mg = struct.unpack_from(">IB", data, off)
    off += 5
    if ext0 != 0:
        raise ValueError(f"Unexpected non-zero ext0={ext0}")
    morph_groups: list[SmdlMorphGroup] = []
    for _ in range(n_mg):
        n_chan, grp_id, _pad, n_morphs, _lead = struct.unpack_from(">BHBIB", data, off)
        off += 9
        morphs: list[tuple[str, list[bytes]]] = []
        for _ in range(n_morphs):
            nlen = struct.unpack_from(">H", data, off)[0]
            off += 2
            mname = data[off : off + nlen].decode("ascii")
            off += nlen
            ch_blobs: list[bytes] = []
            for _ in range(n_chan):
                start = off
                _cid, nent, ncomp, _cflg = struct.unpack_from(">IHBI", data, off)
                off += 11 + nent * (2 + ncomp * 2)
                ch_blobs.append(data[start:off])
            post = struct.unpack_from(">I", data, off)[0]
            off += 4
            if post != 0:
                raise ValueError(f"Unexpected non-zero morph post={post}")
            morphs.append((mname, ch_blobs))
        morph_groups.append(SmdlMorphGroup(n_chan, grp_id, morphs))

    eof_marker = struct.unpack_from(">I", data, off)[0]
    off += 4
    if eof_marker != 0 or off != len(data):
        raise ValueError(f"SMDL trailing byte mismatch: off={off} len={len(data)} eof={eof_marker}")

    return SmdlMesh(
        positions=positions,
        normals=normals,
        uvs=uvs,
        submeshes=submeshes,
        bone_names=bone_names,
        blend_indices=blend_indices,
        blend_weights=blend_weights,
        version=version,
        streams_meta=streams_meta,
        morph_groups=morph_groups,
    )


def extract_smot_skeleton(smot_path: str | Path) -> list[BoneDef]:
    """Extract ordered bone names, parent indices, and rest positions from a `.smot` file."""
    data = Path(smot_path).read_bytes()
    if data[:4] != b"SMOT":
        raise ValueError(f"Invalid SMOT header in {smot_path}")
    bones: list[BoneDef] = []
    # Bones appear in exact order with 1-based bone id and parent id (1 = scene root).
    for bdef in SCENE01_BONES:
        pat = b"\x00" + bytes([len(bdef.name)]) + bdef.name.encode("ascii")
        pos = data.find(pat)
        if pos < 0:
            raise ValueError(f"Bone {bdef.name!r} not found in {smot_path}")
        meta_off = pos + 2 + len(bdef.name)
        bone_id, parent_id, _flag = data[meta_off : meta_off + 3]
        mat = struct.unpack_from(">16f", data, meta_off + 3)
        bones.append(
            BoneDef(
                index=bone_id - 1,
                name=bdef.name,
                parent=parent_id - 2,  # -1 for Rig_charaBodyRoot
                pos=(round(mat[12], 4), round(mat[13], 4), round(mat[14], 4)),
            )
        )
    return bones


# ---------------------------------------------------------------------------
# UV zone helpers & pure-Python procedural 3D mesh builder
# ---------------------------------------------------------------------------


def _zone_uv(zone: str, u_local: float, v_local: float, margin: float = 0.01) -> tuple[float, float]:
    """Map local (0..1, 0..1) coords cleanly inside the specified atlas zone with margin."""
    u0, v0, u1, v1 = UV_ZONES[zone]
    du = (u1 - u0) * margin
    dv = (v1 - v0) * margin
    u = (u0 + du) + _clamp(u_local, 0.0, 1.0) * (u1 - u0 - 2.0 * du)
    v = (v0 + dv) + _clamp(v_local, 0.0, 1.0) * (v1 - v0 - 2.0 * dv)
    return (u, v)


def _rotate_xyz(
    p: tuple[float, float, float],
    rx: float = 0.0,
    ry: float = 0.0,
    rz: float = 0.0,
) -> tuple[float, float, float]:
    """Apply Euler rotation (radians) around X, then Y, then Z."""
    x, y, z = p
    if rx:
        c, s = math.cos(rx), math.sin(rx)
        y, z = y * c - z * s, y * s + z * c
    if ry:
        c, s = math.cos(ry), math.sin(ry)
        x, z = x * c + z * s, -x * s + z * c
    if rz:
        c, s = math.cos(rz), math.sin(rz)
        x, y = x * c - y * s, x * s + y * c
    return (x, y, z)


class MeshBuilder:
    """Accumulates CCW triangles with positions, normals, UVs, and skin weights."""

    def __init__(self, bone_names: list[str] | None = None) -> None:
        self.positions: list[tuple[float, float, float]] = []
        self.normals: list[tuple[float, float, float]] = []
        self.uvs: list[tuple[float, float]] = []
        self.indices: list[int] = []
        self.bone_names: list[str] = list(bone_names) if bone_names is not None else list(SCENE01_BONE_NAMES)
        self.blend_indices: list[tuple[int, int, int, int]] = []
        self.blend_weights: list[tuple[int, int, int, int]] = []

    def add_vertex(
        self,
        pos: tuple[float, float, float],
        normal: tuple[float, float, float],
        uv: tuple[float, float],
        weights: Iterable[tuple[int, float]],
    ) -> int:
        idx = len(self.positions)
        self.positions.append(pos)
        self.normals.append(_normalize(normal))
        self.uvs.append(uv)
        bi, bw = _quantize_weights(weights)
        self.blend_indices.append(bi)
        self.blend_weights.append(bw)
        return idx

    def add_tri(self, a: int, b: int, c: int) -> None:
        """Append triangle ensuring CCW winding matches average vertex normal."""
        pa, pb, pc = self.positions[a], self.positions[b], self.positions[c]
        e1 = (pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2])
        e2 = (pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2])
        cx = e1[1] * e2[2] - e1[2] * e2[1]
        cy = e1[2] * e2[0] - e1[0] * e2[2]
        cz = e1[0] * e2[1] - e1[1] * e2[0]
        na, nb, nc = self.normals[a], self.normals[b], self.normals[c]
        dot = cx * (na[0] + nb[0] + nc[0]) + cy * (na[1] + nb[1] + nc[1]) + cz * (na[2] + nb[2] + nc[2])
        if dot < 0.0:
            self.indices.extend((a, c, b))
        else:
            self.indices.extend((a, b, c))

    def add_quad(self, a: int, b: int, c: int, d: int) -> None:
        self.add_tri(a, b, c)
        self.add_tri(a, c, d)

    def add_ellipsoid(
        self,
        center: tuple[float, float, float],
        radii: tuple[float, float, float],
        uv_fn: Callable[[float, float, float, float, float], tuple[float, float]],
        weight_fn: Callable[[tuple[float, float, float]], Iterable[tuple[int, float]]],
        rings: int = 12,
        segs: int = 18,
        rot: tuple[float, float, float] = (0.0, 0.0, 0.0),
    ) -> None:
        """Add a smooth UV ellipsoid. `uv_fn(sx, sy, sz, theta, phi)` receives unit-sphere dir."""
        cx, cy, cz = center
        rx, ry, rz = radii
        grid: list[list[int]] = []
        for i in range(rings + 1):
            phi = math.pi * i / rings  # 0 (top +Y) -> pi (bottom -Y)
            sin_p = math.sin(phi)
            cos_p = math.cos(phi)
            row: list[int] = []
            for j in range(segs + 1):
                theta = 2.0 * math.pi * j / segs  # 0 = -Z (front!)
                sx = sin_p * math.sin(theta)
                sy = cos_p
                sz = -sin_p * math.cos(theta)
                lx, ly, lz = sx * rx, sy * ry, sz * rz
                nx, ny, nz = sx / max(rx, 1e-5), sy / max(ry, 1e-5), sz / max(rz, 1e-5)
                if any(rot):
                    lx, ly, lz = _rotate_xyz((lx, ly, lz), *rot)
                    nx, ny, nz = _rotate_xyz((nx, ny, nz), *rot)
                pos = (cx + lx, cy + ly, cz + lz)
                uv = uv_fn(sx, sy, sz, theta, phi)
                row.append(self.add_vertex(pos, (nx, ny, nz), uv, weight_fn(pos)))
            grid.append(row)

        for i in range(rings):
            for j in range(segs):
                a = grid[i][j]
                b = grid[i + 1][j]
                c = grid[i + 1][j + 1]
                d = grid[i][j + 1]
                # North pole (i == 0): a & d coincide, so (a, b, c) is the valid fan tri.
                # South pole (i == rings - 1): b & c coincide, so (a, c, d) is the valid fan tri.
                if i < rings - 1:
                    self.add_tri(a, b, c)
                if i > 0:
                    self.add_tri(a, c, d)

    def add_tube(
        self,
        points: list[tuple[tuple[float, float, float], float, float]],
        zone: str,
        weight_fn: Callable[[tuple[float, float, float], float], Iterable[tuple[int, float]]],
        segs: int = 10,
        cap_start: bool = True,
        cap_end: bool = True,
        margin: float = 0.015,
        round_start: bool = False,
        round_end: bool = False,
    ) -> None:
        """Add a smooth capped tubular mesh along a spine of `(pos, rx, rz)` cross-sections.

        When `round_start=True` / `round_end=True`, adds 2 smooth hemispherical dome rings
        along the entry/exit tangent so joints, ears, tails, and nubs look plump and seamless
        without shifting UV `t` along the main shaft.
        """
        n_orig = len(points)
        if n_orig < 2:
            return
        pts_with_t: list[tuple[tuple[float, float, float], float, float, float]] = [
            (center, rx, rz, i / (n_orig - 1)) for i, (center, rx, rz) in enumerate(points)
        ]
        if round_start:
            c_first, rx_f, rz_f = points[0]
            c_next = points[1][0]
            td = _normalize((c_first[0] - c_next[0], c_first[1] - c_next[1], c_first[2] - c_next[2]))
            dome_len = min(rx_f, rz_f) * 0.72
            prefix = [
                ((c_first[0] + td[0] * dome_len * 0.90, c_first[1] + td[1] * dome_len * 0.90, c_first[2] + td[2] * dome_len * 0.90), rx_f * 0.38, rz_f * 0.38, 0.0),
                ((c_first[0] + td[0] * dome_len * 0.52, c_first[1] + td[1] * dome_len * 0.52, c_first[2] + td[2] * dome_len * 0.52), rx_f * 0.78, rz_f * 0.78, 0.0),
            ]
            pts_with_t = prefix + pts_with_t
        if round_end:
            c_last, rx_l, rz_l = points[-1]
            c_prev = points[-2][0]
            td = _normalize((c_last[0] - c_prev[0], c_last[1] - c_prev[1], c_last[2] - c_prev[2]))
            dome_len = min(rx_l, rz_l) * 0.72
            suffix = [
                ((c_last[0] + td[0] * dome_len * 0.52, c_last[1] + td[1] * dome_len * 0.52, c_last[2] + td[2] * dome_len * 0.52), rx_l * 0.76, rz_l * 0.76, 1.0),
                ((c_last[0] + td[0] * dome_len * 0.90, c_last[1] + td[1] * dome_len * 0.90, c_last[2] + td[2] * dome_len * 0.90), rx_l * 0.36, rz_l * 0.36, 1.0),
            ]
            pts_with_t = pts_with_t + suffix
        n = len(pts_with_t)
        rings: list[list[int]] = []
        up_ref = (0.0, 0.0, -1.0)
        for i, (center, rx, rz, t) in enumerate(pts_with_t):
            if i == 0:
                p0, p1 = pts_with_t[0][0], pts_with_t[1][0]
            elif i == n - 1:
                p0, p1 = pts_with_t[-2][0], pts_with_t[-1][0]
            else:
                p0, p1 = pts_with_t[i - 1][0], pts_with_t[i + 1][0]
            tang = _normalize((p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]))
            ref = up_ref if abs(tang[0] * up_ref[0] + tang[1] * up_ref[1] + tang[2] * up_ref[2]) < 0.92 else (1.0, 0.0, 0.0)
            # side = normalize(tang x ref)
            side = _normalize((
                tang[1] * ref[2] - tang[2] * ref[1],
                tang[2] * ref[0] - tang[0] * ref[2],
                tang[0] * ref[1] - tang[1] * ref[0],
            ))
            fwd = _normalize((
                side[1] * tang[2] - side[2] * tang[1],
                side[2] * tang[0] - side[0] * tang[2],
                side[0] * tang[1] - side[1] * tang[0],
            ))
            row: list[int] = []
            for j in range(segs + 1):
                ang = 2.0 * math.pi * j / segs
                ca, sa = math.cos(ang), math.sin(ang)
                px = center[0] + side[0] * ca * rx + fwd[0] * sa * rz
                py = center[1] + side[1] * ca * rx + fwd[1] * sa * rz
                pz = center[2] + side[2] * ca * rx + fwd[2] * sa * rz
                nx = side[0] * ca / max(rx, 1e-5) + fwd[0] * sa / max(rz, 1e-5)
                ny = side[1] * ca / max(rx, 1e-5) + fwd[1] * sa / max(rz, 1e-5)
                nz = side[2] * ca / max(rx, 1e-5) + fwd[2] * sa / max(rz, 1e-5)
                uv = _zone_uv(zone, j / segs, t, margin=margin)
                row.append(self.add_vertex((px, py, pz), (nx, ny, nz), uv, weight_fn((px, py, pz), t)))
            rings.append(row)

        for i in range(n - 1):
            for j in range(segs):
                self.add_quad(rings[i][j], rings[i + 1][j], rings[i + 1][j + 1], rings[i][j + 1])

        if cap_start:
            c0, _rx0, _rz0, t0 = pts_with_t[0]
            p1 = pts_with_t[1][0]
            nrm = _normalize((c0[0] - p1[0], c0[1] - p1[1], c0[2] - p1[2]))
            ci = self.add_vertex(c0, nrm, _zone_uv(zone, 0.5, max(0.02, t0), margin=margin), weight_fn(c0, t0))
            for j in range(segs):
                self.add_tri(ci, rings[0][j], rings[0][j + 1])
        if cap_end:
            ce, _rxe, _rze, te = pts_with_t[-1]
            p0 = pts_with_t[-2][0]
            nrm = _normalize((ce[0] - p0[0], ce[1] - p0[1], ce[2] - p0[2]))
            ci = self.add_vertex(ce, nrm, _zone_uv(zone, 0.5, min(0.98, te), margin=margin), weight_fn(ce, te))
            for j in range(segs):
                self.add_tri(ci, rings[-1][j + 1], rings[-1][j])

    def add_torso(
        self,
        y_bot: float,
        y_top: float,
        rx_bot: float,
        rx_mid: float,
        rx_top: float,
        rz_bot: float,
        rz_mid: float,
        rz_top: float,
        bones: tuple[BoneDef, ...] | None = None,
        rings: int = 14,
        segs: int = 24,
    ) -> None:
        """Add plush chibi torso split cleanly into torso_front (z<=0) and torso_back (z>0).

        Uses rounded hemispherical collar/pelvis closures welded directly to the perimeter
        rings and smooth multi-bone LBS weights across waist, neck, shoulders, and hips.
        """
        b_body = BONE_INDEX["body"]
        b_hip = BONE_INDEX["hip"]
        b_face = BONE_INDEX["face"]
        b_arm_l = BONE_INDEX["arm1_L"]
        b_arm_r = BONE_INDEX["arm1_R"]
        b_leg_l = BONE_INDEX["leg1_L"]
        b_leg_r = BONE_INDEX["leg1_R"]
        rig_bones = bones if bones is not None else SCENE01_BONES

        p_sh_l = rig_bones[b_arm_l].pos
        p_sh_r = rig_bones[b_arm_r].pos
        p_lg_l = rig_bones[b_leg_l].pos
        p_lg_r = rig_bones[b_leg_r].pos

        def _torso_weights(pos: tuple[float, float, float], t: float) -> list[tuple[int, float]]:
            px, py, pz = pos
            # Smooth C1 waist blend: body (upper) <-> hip (lower)
            w_hip_base = _smoothstep(0.28, 0.72, t)
            w_body_base = 1.0 - w_hip_base
            # Gentle neck follow so tilting the head never opens a collar gap
            w_face = 0.24 * _smoothstep(0.14, 0.0, t)
            scale_core = 1.0 - w_face
            weights: dict[int, float] = {
                b_body: w_body_base * scale_core,
                b_hip: w_hip_base * scale_core,
            }
            if w_face > 1e-4:
                weights[b_face] = w_face

            # Subtle shoulder pull near arm sockets so waving moves the sleeve seam naturally
            for b_arm, p_sh in ((b_arm_l, p_sh_l), (b_arm_r, p_sh_r)):
                dx = px - p_sh[0]
                dy = py - p_sh[1]
                dz = pz - p_sh[2]
                dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                w_arm = 0.26 * (1.0 - _smoothstep(0.05, 0.24, dist))
                if w_arm > 1e-4:
                    take = min(weights[b_body], w_arm)
                    weights[b_body] -= take
                    weights[b_arm] = weights.get(b_arm, 0.0) + take

            # Soft hip follow along lower hem so sitting drapes the overalls over thighs
            for b_leg, p_lg in ((b_leg_l, p_lg_l), (b_leg_r, p_lg_r)):
                dx = px - p_lg[0]
                dy = py - p_lg[1]
                dz = pz - p_lg[2]
                dist = math.sqrt(dx * dx + dy * dy + dz * dz)
                # Stronger toward front/bottom of each thigh socket
                front_bias = _smoothstep(0.18, -0.10, dz)
                w_leg = (0.28 + 0.14 * front_bias) * (1.0 - _smoothstep(0.04, 0.25, dist))
                if w_leg > 1e-4:
                    take = min(weights[b_hip], w_leg)
                    weights[b_hip] -= take
                    weights[b_leg] = weights.get(b_leg, 0.0) + take

            return [(bi, w) for bi, w in weights.items() if w > 1e-4]

        half_segs = segs // 2
        # Add 2 rounded pelvis closure rings below the main hem so sitting view has a plump bottom
        extra_bot = [
            (y_bot - 0.022, rx_bot * 0.78, rz_bot * 0.78, 0.96, 0.55),
            (y_bot - 0.036, rx_bot * 0.44, rz_bot * 0.44, 0.98, 0.85),
        ]
        extra_top = [
            (y_top + 0.018, rx_top * 0.72, rz_top * 0.72, 0.03, -0.55),
            (y_top + 0.030, rx_top * 0.40, rz_top * 0.40, 0.01, -0.85),
        ]

        # Build profile rows: (y, rx, rz, uv_t, ny_bias)
        prof: list[tuple[float, float, float, float, float]] = list(extra_top[::-1])
        for i in range(rings + 1):
            t = i / rings  # 0=top (neck), 1=bottom (hem)
            y = y_top + (y_bot - y_top) * t
            u_prof = 1.0 - t
            rx = (u_prof * u_prof) * rx_top + 2.0 * u_prof * t * rx_mid + (t * t) * rx_bot
            rz = (u_prof * u_prof) * rz_top + 2.0 * u_prof * t * rz_mid + (t * t) * rz_bot
            if t < 0.14:
                s = 0.88 + 0.12 * math.sin((t / 0.14) * math.pi * 0.5)
                rx *= s
                rz *= s
                ny_bias = -0.22 * (1.0 - t / 0.14)
            elif t > 0.84:
                s = 0.90 + 0.10 * math.cos(((t - 0.84) / 0.16) * math.pi * 0.5)
                rx *= s
                rz *= s
                ny_bias = 0.25 * ((t - 0.84) / 0.16)
            else:
                ny_bias = 0.0
            prof.append((y, rx, rz, t, ny_bias))
        prof.extend(extra_bot)

        top_y_cap = extra_top[-1][0] + 0.004
        bot_y_cap = extra_bot[-1][0] - 0.004
        n_prof = len(prof)

        for side in ("front", "back"):
            zone = "torso_front" if side == "front" else "torso_back"
            grid: list[list[int]] = []
            for y, rx, rz, uv_t, ny_bias in prof:
                row: list[int] = []
                for j in range(half_segs + 1):
                    frac = j / half_segs
                    if side == "front":
                        ang = math.pi * 0.5 - frac * math.pi
                    else:
                        ang = -math.pi * 0.5 - frac * math.pi
                    sx = math.sin(ang)
                    sz = -math.cos(ang)
                    px, pz = sx * rx, sz * rz
                    nx, nz = sx / max(rx, 1e-5), sz / max(rz, 1e-5)
                    # Outward Y normal component: +Y at top dome, -Y at bottom dome
                    ny = -ny_bias * max(abs(nx), abs(nz)) * 1.15
                    uv = _zone_uv(zone, frac, uv_t, margin=0.015)
                    row.append(self.add_vertex((px, y, pz), (nx, ny, nz), uv, _torso_weights((px, y, pz), uv_t)))
                grid.append(row)

            for i in range(n_prof - 1):
                for j in range(half_segs):
                    self.add_quad(grid[i][j], grid[i + 1][j], grid[i + 1][j + 1], grid[i][j + 1])

            # Weld closed top & bottom caps directly to the half-ring vertices (zero seam gap!)
            top_c = self.add_vertex(
                (0.0, top_y_cap, 0.0),
                (0.0, 1.0, 0.0),
                _zone_uv(zone, 0.5, 0.01, margin=0.015),
                _torso_weights((0.0, top_y_cap, 0.0), 0.0),
            )
            bot_c = self.add_vertex(
                (0.0, bot_y_cap, 0.0),
                (0.0, -1.0, 0.0),
                _zone_uv(zone, 0.5, 0.99, margin=0.015),
                _torso_weights((0.0, bot_y_cap, 0.0), 1.0),
            )
            for j in range(half_segs):
                self.add_tri(top_c, grid[0][j], grid[0][j + 1])
                self.add_tri(bot_c, grid[-1][j + 1], grid[-1][j])

    def add_superellipsoid(
        self,
        center: tuple[float, float, float],
        radii: tuple[float, float, float],
        uv_fn: Callable[[float, float, float, float, float], tuple[float, float]],
        weight_fn: Callable[[tuple[float, float, float]], Iterable[tuple[int, float]]],
        n_exp: float = 2.8,
        tilt_x: float = 0.0,
        rings: int = 16,
        segs: int = 24,
        deform_fn: Callable[[float, float, float, float, float, float], tuple[float, float, float]] | None = None,
    ) -> None:
        """Add a plush superellipsoid (Sanrio rounded-pillow head shape) with smooth normals.

        `n_exp=2.0` gives a standard ellipsoid; `n_exp=2.6..3.2` gives the iconic flat-cheeked,
        plump pillowy Sanrio head silhouette. `tilt_x > 0` gently shears the lower face forward
        (`-Z`) and forehead back (`+Z`) to match real `_face.mdl` depth profiles.
        Optional `deform_fn(x, y, z, sx, sy, sz) -> (x, y, z)` allows sculpted hood openings.
        """
        cx, cy, cz = center
        rx, ry, rz = radii
        e = 2.0 / max(n_exp, 1e-4)

        def _eval(phi: float, theta: float) -> tuple[tuple[float, float, float], float, float, float]:
            sin_p = math.sin(phi)
            cos_p = math.cos(phi)
            sx = sin_p * math.sin(theta)
            sy = cos_p
            sz = -sin_p * math.cos(theta)
            # Superellipsoid mapping: |x/rx|^n + |y/ry|^n + |z/rz|^n = 1
            lx = math.copysign(abs(sx) ** e, sx) * rx if abs(sx) > 1e-9 else 0.0
            ly = math.copysign(abs(sy) ** e, sy) * ry if abs(sy) > 1e-9 else 0.0
            lz = (math.copysign(abs(sz) ** e, sz) * rz if abs(sz) > 1e-9 else 0.0) + tilt_x * ly
            px, py, pz = cx + lx, cy + ly, cz + lz
            if deform_fn is not None:
                px, py, pz = deform_fn(px, py, pz, sx, sy, sz)
            return (px, py, pz), sx, sy, sz

        # Compute positions first so we can derive smooth finite-difference surface normals
        eps = 1e-3
        pos_grid: list[list[tuple[float, float, float]]] = []
        dir_grid: list[list[tuple[float, float, float, float, float]]] = []
        for i in range(rings + 1):
            phi = math.pi * i / rings
            prow: list[tuple[float, float, float]] = []
            drow: list[tuple[float, float, float, float, float]] = []
            for j in range(segs + 1):
                theta = 2.0 * math.pi * j / segs
                pos, sx, sy, sz = _eval(phi, theta)
                prow.append(pos)
                drow.append((sx, sy, sz, theta, phi))
            pos_grid.append(prow)
            dir_grid.append(drow)

        grid: list[list[int]] = []
        for i in range(rings + 1):
            row: list[int] = []
            for j in range(segs + 1):
                pos = pos_grid[i][j]
                sx, sy, sz, theta, phi = dir_grid[i][j]
                # Analytical pole normals; smooth finite-difference cross product elsewhere
                if i == 0:
                    nrm = (0.0, 1.0, 0.0)
                elif i == rings:
                    nrm = (0.0, -1.0, 0.0)
                else:
                    p_pm, _, _, _ = _eval(max(1e-4, phi - eps), theta)
                    p_pp, _, _, _ = _eval(min(math.pi - 1e-4, phi + eps), theta)
                    p_tm, _, _, _ = _eval(phi, theta - eps)
                    p_tp, _, _, _ = _eval(phi, theta + eps)
                    dp = (p_pp[0] - p_pm[0], p_pp[1] - p_pm[1], p_pp[2] - p_pm[2])
                    dt = (p_tp[0] - p_tm[0], p_tp[1] - p_tm[1], p_tp[2] - p_tm[2])
                    # Outward normal = dt x dp (wait: check sign against radial vector!)
                    nx = dt[1] * dp[2] - dt[2] * dp[1]
                    ny = dt[2] * dp[0] - dt[0] * dp[2]
                    nz = dt[0] * dp[1] - dt[1] * dp[0]
                    if nx * sx + ny * sy + nz * sz < 0.0:
                        nx, ny, nz = -nx, -ny, -nz
                    nrm = _normalize((nx, ny, nz))
                uv = uv_fn(sx, sy, sz, theta, phi)
                row.append(self.add_vertex(pos, nrm, uv, weight_fn(pos)))
            grid.append(row)

        for i in range(rings):
            for j in range(segs):
                a = grid[i][j]
                b = grid[i + 1][j]
                c = grid[i + 1][j + 1]
                d = grid[i][j + 1]
                # North pole (i == 0): a & d coincide, so (a, b, c) is the valid fan tri.
                # South pole (i == rings - 1): b & c coincide, so (a, c, d) is the valid fan tri.
                if i < rings - 1:
                    self.add_tri(a, b, c)
                if i > 0:
                    self.add_tri(a, c, d)

    def add_bow(
        self,
        center: tuple[float, float, float],
        scale: float = 1.0,
        rot: tuple[float, float, float] = (0.0, 0.0, 0.0),
        zone: str = "accessory",
        bone_idx: int = 5,
        puffy: bool = False,
    ) -> None:
        """Add an adorable 3D Sanrio double-loop bow with center knot."""
        cx, cy, cz = center
        w = [(bone_idx, 1.0)]

        def _uv(_sx: float, sy: float, _sz: float, theta: float, _phi: float) -> tuple[float, float]:
            if zone == "accessory":
                # Stay cleanly inside the top sculpted bow tile (avoiding the vertical split at v=0.5!)
                u = 0.5 + 0.30 * math.sin(theta)
                v = 0.25 - 0.18 * sy
            else:
                u = 0.5 + 0.40 * math.sin(theta)
                v = 0.5 - 0.40 * sy
            return _zone_uv(zone, u, v, margin=0.02)

        def _place(offset: tuple[float, float, float], radii: tuple[float, float, float], lrot: tuple[float, float, float]) -> None:
            ro = _rotate_xyz((offset[0] * scale, offset[1] * scale, offset[2] * scale), *rot)
            rr = (radii[0] * scale, radii[1] * scale, radii[2] * scale)
            comb_rot = (lrot[0] + rot[0], lrot[1] + rot[1], lrot[2] + rot[2])
            self.add_ellipsoid((cx + ro[0], cy + ro[1], cz + ro[2]), rr, _uv, lambda _p: w, rings=7, segs=12, rot=comb_rot)

        if puffy:
            # Extra plump, pillowy iconic Sanrio bow (e.g. Hello Kitty / Bonbonribbon)
            _place((-0.148, 0.0, 0.0), (0.138, 0.114, 0.094), (0.0, 0.0, 0.16))
            _place((0.148, 0.0, 0.0), (0.138, 0.114, 0.094), (0.0, 0.0, -0.16))
            _place((0.0, 0.0, -0.020), (0.078, 0.076, 0.092), (0.0, 0.0, 0.0))
        else:
            # Classic cute puffy loops
            _place((-0.145, 0.0, 0.0), (0.128, 0.098, 0.078), (0.0, 0.0, 0.14))
            _place((0.145, 0.0, 0.0), (0.128, 0.098, 0.078), (0.0, 0.0, -0.14))
            _place((0.0, 0.0, -0.015), (0.070, 0.068, 0.078), (0.0, 0.0, 0.0))

    def to_mesh(self) -> SmdlMesh:
        # Compact unreferenced vertices (e.g. duplicate seam pole vertices) for clean VBOs
        # and exact 1:1 round-tripping through OBJ exporters.
        remap: dict[int, int] = {}
        positions: list[tuple[float, float, float]] = []
        normals: list[tuple[float, float, float]] = []
        uvs: list[tuple[float, float]] = []
        blend_indices: list[tuple[int, int, int, int]] = []
        blend_weights: list[tuple[int, int, int, int]] = []
        new_indices: list[int] = []
        for idx in self.indices:
            mapped = remap.get(idx)
            if mapped is None:
                mapped = len(positions)
                remap[idx] = mapped
                positions.append(self.positions[idx])
                normals.append(self.normals[idx])
                uvs.append(self.uvs[idx])
                blend_indices.append(self.blend_indices[idx])
                blend_weights.append(self.blend_weights[idx])
            new_indices.append(mapped)
        return SmdlMesh(
            positions=positions,
            normals=normals,
            uvs=uvs,
            submeshes=[new_indices],
            bone_names=self.bone_names,
            blend_indices=blend_indices,
            blend_weights=blend_weights,
        )


# ---------------------------------------------------------------------------
# Character geometry specifications (fitted tightly behind real `_face.mdl`)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CharaSpec:
    key: str
    head_center: tuple[float, float, float]
    head_radii: tuple[float, float, float]
    head_super_exp: float = 2.8    # plush Sanrio squircle/pillow exponent (2.0 = ellipsoid)
    head_tilt_x: float = 0.0       # forward lower-cheek shear: dz += tilt_x * (y - cy)
    rig: str = "default"  # "default" (14.smot) or "kiki" (16.smot)
    torso_y: tuple[float, float] = (0.28, 0.78)
    torso_rx: tuple[float, float, float] = (0.335, 0.355, 0.265)  # bot, mid, top
    torso_rz: tuple[float, float, float] = (0.285, 0.305, 0.235)
    arm_radius: float = 0.088
    leg_radius: float = 0.102
    hand_radius: float = 0.092


# Fitted tightly behind exact active eye front-disc curvature (plus hidden tear/back-rim tuck)
# across all 11 real `_face.mdl` meshes in 0-0111.sxr.
CHARACTER_SPECS: dict[str, CharaSpec] = {
    "kitty":    CharaSpec("kitty",    (0.0, 1.200, 0.011), (0.715, 0.475, 0.545), head_super_exp=2.60, head_tilt_x=0.00),
    "mymelo":   CharaSpec("mymelo",   (0.0, 1.185, 0.004), (0.670, 0.465, 0.565), head_super_exp=2.60, head_tilt_x=0.00),
    "purin":    CharaSpec("purin",    (0.0, 1.220, 0.003), (0.740, 0.470, 0.580), head_super_exp=2.60, head_tilt_x=0.10),
    "cinnamon": CharaSpec("cinnamon", (0.0, 1.200, 0.062), (0.765, 0.465, 0.540), head_super_exp=2.80, head_tilt_x=0.00, arm_radius=0.078, leg_radius=0.092, hand_radius=0.082),
    "lala":     CharaSpec("lala",     (0.0, 1.020, 0.072), (0.555, 0.370, 0.385), head_super_exp=3.00, head_tilt_x=0.22, rig="kiki", torso_rx=(0.255, 0.275, 0.215), torso_rz=(0.220, 0.235, 0.185), arm_radius=0.068, leg_radius=0.078, hand_radius=0.072),
    "kiki":     CharaSpec("kiki",     (0.0, 1.020, 0.072), (0.555, 0.370, 0.385), head_super_exp=3.00, head_tilt_x=0.22, rig="kiki", torso_rx=(0.255, 0.275, 0.215), torso_rz=(0.220, 0.235, 0.185), arm_radius=0.068, leg_radius=0.078, hand_radius=0.072),
    "mell":     CharaSpec("mell",     (0.0, 1.220, 0.007), (0.720, 0.465, 0.545), head_super_exp=2.60, head_tilt_x=0.10),
    "pocha":    CharaSpec("pocha",    (0.0, 1.145, 0.061), (0.720, 0.460, 0.545), head_super_exp=2.80, head_tilt_x=0.00),
    "keroppi":  CharaSpec("keroppi",  (0.0, 1.145, 0.015), (0.760, 0.435, 0.550), head_super_exp=2.70, head_tilt_x=0.00, arm_radius=0.078, leg_radius=0.094, hand_radius=0.084),
    "mello":    CharaSpec("mello",    (0.0, 1.147, 0.005), (0.605, 0.455, 0.545), head_super_exp=2.80, head_tilt_x=0.05),
    "ribon":    CharaSpec("ribon",    (0.0, 1.215, 0.004), (0.680, 0.465, 0.570), head_super_exp=3.00, head_tilt_x=0.00),
}


def head_front_z(spec: CharaSpec, x: float, y: float) -> float | None:
    """Return exact `-Z` front surface coordinate of `spec`'s superellipsoid head at `(x, y)`."""
    cx, cy, cz = spec.head_center
    rx, ry, rz = spec.head_radii
    n = spec.head_super_exp
    ex = abs((x - cx) / rx)
    ey = abs((y - cy) / ry)
    s = ex ** n + ey ** n
    if s >= 1.0:
        return None
    return cz + spec.head_tilt_x * (y - cy) - rz * ((1.0 - s) ** (1.0 / n))


def _get_rig_bones(rig: str) -> tuple[BoneDef, ...]:
    return SCENE01_BONES_KIKI if rig == "kiki" else SCENE01_BONES


def _head_uv(sx: float, sy: float, sz: float, theta: float, phi: float) -> tuple[float, float]:
    """Map sphere seamlessly onto head zone (0..0.5, 0..0.5) with zero back-of-head seam."""
    u_local = 0.5 + 0.44 * math.sin(theta)
    v_local = _clamp(phi / math.pi, 0.0, 1.0)
    return _zone_uv("head", u_local, v_local, margin=0.02)


def _accent_uv(_sx: float, sy: float, _sz: float, theta: float, phi: float) -> tuple[float, float]:
    u_local = 0.5 + 0.45 * math.sin(theta)
    v_local = _clamp(phi / math.pi, 0.0, 1.0)
    return _zone_uv("ear_accent", u_local, v_local, margin=0.02)


def _add_arm_pair(mb: MeshBuilder, spec: CharaSpec, bones: tuple[BoneDef, ...]) -> None:
    """Build smooth rounded arms tucked cleanly into the torso shoulder sockets with LBS weights."""
    r = spec.arm_radius
    b_body = BONE_INDEX["body"]
    for side, b1_name, b2_name, h_name in (
        (1.0, "arm1_L", "arm2_L", "hand_L"),
        (-1.0, "arm1_R", "arm2_R", "hand_R"),
    ):
        b1 = BONE_INDEX[b1_name]
        b2 = BONE_INDEX[b2_name]
        bh = BONE_INDEX[h_name]
        p_sh = bones[b1].pos
        p_el = bones[b2].pos
        p_ha = bones[bh].pos

        # Smooth rounded shoulder socket dome tucked inside the torso so arm waves/drops never show a seam
        mb.add_ellipsoid(
            (p_sh[0] - side * 0.088, p_sh[1] - 0.012, p_sh[2]),
            (r * 1.22, r * 1.12, r * 1.08),
            lambda _sx, sy, _sz, th, ph: _zone_uv("arm", 0.5 + 0.42 * math.sin(th), _clamp(0.18 + 0.25 * (ph / math.pi), 0.05, 0.55), margin=0.02),
            lambda pos, side=side, p_sh=p_sh, b1=b1: [
                (b_body, 0.85 - 0.55 * _smoothstep(-0.09, 0.05, (pos[0] - p_sh[0]) * side)),
                (b1, 0.15 + 0.55 * _smoothstep(-0.09, 0.05, (pos[0] - p_sh[0]) * side)),
            ],
            rings=8,
            segs=12,
        )

        # High-density sculpted arm sleeve spanning deep inside shoulder -> elbow -> wrist cuff
        x_in = p_sh[0] - side * 0.145
        x_out = p_ha[0] + side * 0.012
        spine = [
            ((x_in, p_sh[1] - 0.016, p_sh[2]), r * 1.04, r * 1.00),
            ((p_sh[0] - side * 0.075, p_sh[1] - 0.010, p_sh[2]), r * 1.06, r * 1.02),
            ((p_sh[0], p_sh[1] - 0.004, p_sh[2]), r * 1.00, r * 0.98),
            (((p_sh[0] + p_el[0]) * 0.5, p_sh[1], p_el[2] * 0.5), r * 0.96, r * 0.93),
            (p_el, r * 0.93, r * 0.90),
            ((p_el[0] * 0.65 + p_ha[0] * 0.35, p_ha[1], p_el[2] * 0.65 + p_ha[2] * 0.35), r * 0.89, r * 0.87),
            ((p_el[0] * 0.30 + p_ha[0] * 0.70, p_ha[1], p_el[2] * 0.30 + p_ha[2] * 0.70), r * 0.85, r * 0.83),
            ((x_out, p_ha[1], p_ha[2]), r * 0.80, r * 0.78),
        ]

        def _w(_pos: tuple[float, float, float], t: float, b1: int = b1, b2: int = b2, bh: int = bh) -> list[tuple[int, float]]:
            # Smooth C1 multi-bone blend: body <-> arm1 (shoulder), arm1 <-> arm2 (elbow), arm2 <-> hand (wrist)
            if t < 0.32:
                w_arm1 = 0.16 + 0.84 * _smoothstep(0.0, 0.32, t)
                return [(b_body, 1.0 - w_arm1), (b1, w_arm1)]
            if t < 0.70:
                w_arm2 = _smoothstep(0.38, 0.64, t)
                return [(b1, 1.0 - w_arm2), (b2, w_arm2)]
            w_hand = 0.48 * _smoothstep(0.76, 1.0, t)
            return [(b2, 1.0 - w_hand), (bh, w_hand)]

        mb.add_tube(spine, "arm", _w, segs=12, round_start=True, round_end=True)


def _add_leg_pair(mb: MeshBuilder, spec: CharaSpec, bones: tuple[BoneDef, ...]) -> None:
    """Build smooth rounded legs tucked into the rounded pelvis so sitting & walking never shear."""
    r = spec.leg_radius
    b_hip = BONE_INDEX["hip"]
    for side, b1_name, b2_name in ((1.0, "leg1_L", "leg2_L"), (-1.0, "leg1_R", "leg2_R")):
        b1 = BONE_INDEX[b1_name]
        b2 = BONE_INDEX[b2_name]
        p_hip = bones[b1].pos
        p_ank = bones[b2].pos

        # Tuck upper thigh center slightly inward toward torso midline so hip dome blends seamlessly
        hip_in_x = p_hip[0] - side * r * 0.24

        # Plump rounded hip/buttock socket sphere tucked cleanly inside the rounded lower torso
        mb.add_ellipsoid(
            (p_hip[0] - side * r * 0.15, p_hip[1] + 0.040, p_hip[2] + 0.025),
            (r * 1.15, r * 1.28, r * 1.32),
            lambda _sx, _sy, _sz, th, ph: _zone_uv("leg_tail", 0.5 + 0.42 * math.sin(th), _clamp(0.08 + 0.28 * (ph / math.pi), 0.04, 0.38), margin=0.02),
            lambda pos, p_hip=p_hip, b1=b1: [
                (b_hip, 0.28 + 0.62 * _smoothstep(-0.08, 0.09, pos[1] - p_hip[1])),
                (b1, 0.72 - 0.62 * _smoothstep(-0.08, 0.09, pos[1] - p_hip[1])),
            ],
            rings=8,
            segs=12,
        )

        # Smooth multi-ring leg tube from deep inside pelvis -> hip -> mid-thigh -> knee -> ankle -> sole
        spine = [
            ((hip_in_x, p_hip[1] + 0.115, p_hip[2] + 0.022), r * 0.88, r * 0.94),
            ((p_hip[0] - side * r * 0.11, p_hip[1] + 0.052, p_hip[2] + 0.014), r * 0.99, r * 1.06),
            ((p_hip[0] - side * r * 0.03, p_hip[1], p_hip[2]), r * 0.98, r * 1.03),
            ((p_hip[0], (p_hip[1] * 0.68 + p_ank[1] * 0.32), -0.006), r * 0.95, r * 0.98),
            ((p_hip[0], (p_hip[1] * 0.42 + p_ank[1] * 0.58), -0.012), r * 0.93, r * 0.97),
            ((p_ank[0], p_ank[1] + 0.095, -0.016), r * 0.91, r * 1.02),
            ((p_ank[0], p_ank[1] + 0.045, -0.020), r * 0.89, r * 1.06),
            ((p_ank[0], 0.005, -0.024), r * 0.84, r * 1.08),
        ]

        def _w(_pos: tuple[float, float, float], t: float, b1: int = b1, b2: int = b2) -> list[tuple[int, float]]:
            # Smooth C1 blend: hip <-> leg1 inside pelvis (removes sharp sit shelf!), leg1 <-> leg2 at knee/ankle
            if t < 0.42:
                w_leg1 = 0.10 + 0.90 * _smoothstep(0.0, 0.38, t)
                return [(b_hip, 1.0 - w_leg1), (b1, w_leg1)]
            w_leg2 = _smoothstep(0.42, 0.78, t)
            return [(b1, 1.0 - w_leg2), (b2, w_leg2)]

        mb.add_tube(spine, "leg_tail", _w, segs=12, round_start=True)

        # Cute rounded chibi foot toe cap extending toward -Z (front)
        mb.add_ellipsoid(
            (p_ank[0], r * 0.62, -r * 0.55),
            (r * 0.96, r * 0.62, r * 1.18),
            lambda _sx, sy, _sz, th, ph: _zone_uv("leg_tail", 0.5 + 0.45 * math.sin(th), _clamp(ph / math.pi, 0.0, 1.0), margin=0.02),
            lambda _p, b2=b2: [(b2, 1.0)],
            rings=8,
            segs=12,
        )


def _add_tail_puff(mb: MeshBuilder, spec: CharaSpec, radius: float = 0.12) -> None:
    b_hip = BONE_INDEX["hip"]
    mb.add_ellipsoid(
        (0.0, spec.torso_y[0] + 0.14, spec.torso_rz[1] + radius * 0.55),
        (radius, radius * 0.95, radius),
        lambda _sx, _sy, _sz, th, ph: _zone_uv("leg_tail", 0.5 + 0.42 * math.sin(th), _clamp(ph / math.pi, 0.0, 1.0), margin=0.02),
        lambda _p: [(b_hip, 1.0)],
        rings=7,
        segs=10,
    )


def _zone_uv_sphere(zone: str) -> Callable[[float, float, float, float, float], tuple[float, float]]:
    """Return a clean UV mapper spanning a single swatch zone."""
    def _fn(_sx: float, _sy: float, _sz: float, theta: float, phi: float) -> tuple[float, float]:
        u_local = 0.5 + 0.42 * math.sin(theta)
        v_local = _clamp(phi / math.pi, 0.0, 1.0)
        return _zone_uv(zone, u_local, v_local, margin=0.06)
    return _fn


def _add_hood_shell(
    mb: MeshBuilder,
    spec: CharaSpec,
    bone_idx: int,
    oval_rx: float = 0.72,
    oval_ry: float = 0.62,
    oval_cy: float = -0.06,
) -> None:
    """Add a sculpted bunny hood framing a crisp white/cream inner-face oval."""
    cx, cy, cz = spec.head_center
    rx, ry, rz = spec.head_radii
    w_face = [(bone_idx, 1.0)]

    def _deform(px: float, py: float, pz: float, sx: float, sy: float, sz: float) -> tuple[float, float, float]:
        # Push hood back cleanly behind face inside the front oval opening,
        # and puff slightly outward right at the oval rim for a plush hood edge!
        if sz < -0.15:
            dx = sx / oval_rx
            dy = (sy - oval_cy) / oval_ry
            d = math.sqrt(dx * dx + dy * dy)
            if d < 1.0:
                # Smoothly tuck hood behind the inner face ellipsoid
                tuck = (1.0 - d * d)
                pz += 0.14 * tuck
            elif d < 1.28:
                # Gentle rounded puffy hood rim framing cheeks, forehead & chin
                rim = math.sin(((d - 1.0) / 0.28) * math.pi)
                pz -= 0.024 * rim
                px += sx * 0.022 * rim
                py += sy * 0.018 * rim
        return (px, py, pz)

    mb.add_superellipsoid(
        (cx, cy + 0.02, cz + 0.065),
        (rx * 1.10, ry * 1.11, rz * 1.03),
        _accent_uv,
        lambda _p: w_face,
        n_exp=spec.head_super_exp,
        tilt_x=spec.head_tilt_x * 0.75,
        rings=16,
        segs=24,
        deform_fn=_deform,
    )


def _add_character_features(mb: MeshBuilder, spec: CharaSpec) -> None:
    """Add signature Sanrio silhouette features for each of the 11 playable characters."""
    cx, cy, cz = spec.head_center
    rx, ry, rz = spec.head_radii
    b_face = BONE_INDEX["face"]
    b_body = BONE_INDEX["body"]
    b_hip = BONE_INDEX["hip"]
    w_face = [(b_face, 1.0)]

    key = spec.key
    if key == "kitty":
        # Classic pointed-but-plush cat ears angled gently outward with rounded tips
        for side in (1.0, -1.0):
            spine = [
                ((cx + side * rx * 0.48, cy + ry * 0.62, cz + 0.01), 0.195, 0.145),
                ((cx + side * rx * 0.61, cy + ry * 0.96, cz - 0.01), 0.138, 0.108),
                ((cx + side * rx * 0.70, cy + ry * 1.22, cz - 0.02), 0.068, 0.058),
            ]
            mb.add_tube(spine, "head", lambda _p, _t: w_face, segs=10, round_end=True)

        # Fuller, puffier iconic coral-red bow tilted slightly forward on her left ear (+X, -Z)
        mb.add_bow(
            (cx + rx * 0.48, cy + ry * 0.76, cz - rz * 0.34),
            scale=1.30,
            rot=(0.22, -0.32, -0.34),
            zone="accessory",
            bone_idx=b_face,
            puffy=True,
        )

        # Cute 3D golden-yellow oval nose centered between her eyes (kitty_face.mdl has NO nose!)
        nose_y = 1.135
        nose_z = (head_front_z(spec, 0.0, nose_y) or (cz - rz)) - 0.010
        mb.add_ellipsoid(
            (0.0, nose_y, nose_z),
            (0.062, 0.043, 0.036),
            _zone_uv_sphere("detail_tl"),
            lambda _p: w_face,
            rings=7,
            segs=10,
        )

        # 6 iconic dark-brown whiskers (3 per side), tapered 3D rods angling outward
        whisker_cfg = (
            (1.22, +0.08, 0.24),   # top: tilts gently upward
            (1.13, +0.00, 0.26),   # middle: straight horizontal
            (1.04, -0.08, 0.22),   # bottom: tilts gently downward
        )
        for side in (1.0, -1.0):
            for wy, dy, length in whisker_cfg:
                wx0 = side * (rx * 0.77)
                wz0 = (head_front_z(spec, wx0, wy) or (cz - rz * 0.65)) + 0.03
                wx1 = wx0 + side * length * 0.55
                wy1 = wy + dy * 0.52
                wz1 = wz0 + 0.035
                wx2 = wx0 + side * length
                wy2 = wy + dy
                wz2 = wz0 + 0.085
                mb.add_tube(
                    [
                        ((wx0, wy, wz0), 0.019, 0.015),
                        ((wx1, wy1, wz1), 0.016, 0.013),
                        ((wx2, wy2, wz2), 0.011, 0.009),
                    ],
                    "detail_tr",
                    lambda _p, _t: w_face,
                    segs=6,
                    margin=0.10,
                    round_end=True,
                )

    elif key == "mymelo":
        # Sculpted pink bunny hood framing her crisp white inner-face oval
        _add_hood_shell(mb, spec, b_face, oval_rx=0.74, oval_ry=0.62, oval_cy=-0.06)

        # Cute 3D golden-yellow oval nose right above her real `_face.mdl` mouth
        nose_y = 1.132
        nose_z = (head_front_z(spec, 0.0, nose_y) or (cz - rz)) - 0.014
        mb.add_ellipsoid(
            (0.0, nose_y, nose_z),
            (0.052, 0.036, 0.032),
            _zone_uv_sphere("detail_tl"),
            lambda _p: w_face,
            rings=7,
            segs=10,
        )

        # Left ear plump & upright; right ear gracefully bent/folded forward-downward (rounded tips!)
        left_ear = [
            ((cx + rx * 0.36, cy + ry * 0.88, cz + 0.08), 0.17, 0.115),
            ((cx + rx * 0.42, cy + ry * 1.54, cz + 0.05), 0.19, 0.12),
            ((cx + rx * 0.40, cy + ry * 2.06, cz + 0.02), 0.13, 0.088),
        ]
        right_ear = [
            ((cx - rx * 0.36, cy + ry * 0.88, cz + 0.08), 0.17, 0.115),
            ((cx - rx * 0.48, cy + ry * 1.44, cz + 0.00), 0.19, 0.125),
            ((cx - rx * 0.62, cy + ry * 1.50, cz - 0.24), 0.165, 0.11),
            ((cx - rx * 0.68, cy + ry * 1.24, cz - 0.34), 0.13, 0.095),
        ]
        mb.add_tube(left_ear, "ear_accent", lambda _p, _t: w_face, segs=10, round_end=True)
        mb.add_tube(right_ear, "ear_accent", lambda _p, _t: w_face, segs=10, round_end=True)
        # Cute plump hood bow accent clearly visible in front of left ear base
        mb.add_bow((cx + rx * 0.48, cy + ry * 0.68, cz - rz * 0.56), scale=0.84, rot=(0.20, -0.38, -0.24), zone="accessory", bone_idx=b_face, puffy=True)
        _add_tail_puff(mb, spec, radius=0.115)

    elif key == "purin":
        # Sweeping plump floppy golden-retriever ears hanging wider & lower with rounded tips
        for side in (1.0, -1.0):
            ear = [
                ((cx + side * rx * 0.72, cy + ry * 0.42, cz + 0.02), 0.125, 0.14),
                ((cx + side * rx * 1.00, cy + ry * 0.02, cz + 0.04), 0.14, 0.175),
                ((cx + side * rx * 1.08, cy - ry * 0.42, cz + 0.06), 0.14, 0.17),
            ]
            mb.add_tube(ear, "head", lambda _p, _t: w_face, segs=10, round_end=True)
        # Fuller signature chocolate-brown beret + top stem nub tilted gently on crown
        mb.add_ellipsoid(
            (cx, cy + ry * 0.96, cz + 0.00),
            (rx * 0.58, 0.15, rz * 0.58),
            _zone_uv_sphere("detail_bl"),
            lambda _p: w_face,
            rings=8,
            segs=14,
            rot=(0.08, 0.0, -0.07),
        )
        nub = [
            ((cx, cy + ry * 0.96 + 0.10, cz + 0.00), 0.052, 0.052),
            ((cx + 0.018, cy + ry * 0.96 + 0.22, cz + 0.00), 0.036, 0.036),
        ]
        mb.add_tube(nub, "detail_bl", lambda _p, _t: w_face, segs=8, round_end=True)
        _add_tail_puff(mb, spec, radius=0.10)

    elif key == "cinnamon":
        # Long, soft, plump sweeping puppy ears with rounded pillowy tips
        for side in (1.0, -1.0):
            ear = [
                ((cx + side * rx * 0.76, cy + ry * 0.26, cz + 0.02), 0.145, 0.14),
                ((cx + side * rx * 1.16, cy + ry * 0.02, cz + 0.06), 0.175, 0.195),
                ((cx + side * rx * 1.48, cy - ry * 0.26, cz + 0.09), 0.155, 0.20),
            ]
            mb.add_tube(ear, "head", lambda _p, _t: w_face, segs=10, round_end=True)
        # Signature plump curled cinnamon-roll tail at back
        tail_pts = []
        base_z = spec.torso_rz[1] + 0.05
        base_y = spec.torso_y[0] + 0.16
        for k in range(12):
            t = k / 11.0
            ang = t * math.pi * 1.85
            rad = 0.165 * (1.0 - 0.50 * t)
            px = 0.0
            py = base_y + rad * math.sin(ang) + 0.06
            pz = base_z + 0.12 + rad * (1.0 - math.cos(ang)) * 0.65
            sec_r = 0.092 * (1.0 - 0.24 * t)
            tail_pts.append(((px, py, pz), sec_r, sec_r))
        mb.add_tube(tail_pts, "leg_tail", lambda _p, _t: [(b_hip, 1.0)], segs=8, round_end=True)

    elif key == "keroppi":
        # Twin iconic CRISP WHITE frog eye globes fitted tightly behind his real `_face.mdl` pupils!
        for side in (1.0, -1.0):
            ex, ey, ez = side * 0.265, 1.500, -0.220
            # Soft lime-green eyelid/socket cup wrapping the full depth of his eye & hidden layers
            mb.add_ellipsoid(
                (ex, ey + 0.004, ez + 0.110),
                (0.292, 0.415, 0.345),
                _head_uv,
                lambda _p: w_face,
                rings=12,
                segs=16,
            )
            # Crisp white frog sclera globe framing his big brown pupil cleanly
            mb.add_ellipsoid(
                (ex, ey, ez),
                (0.260, 0.360, 0.240),
                _zone_uv_sphere("detail_tl"),
                lambda _p: w_face,
                rings=12,
                segs=16,
            )
        # Cute plump cocoa-brown bow tie nestled neatly at his collar
        mb.add_bow((0.0, spec.torso_y[1] - 0.01, -spec.torso_rz[2] - 0.045), scale=0.88, zone="accessory", bone_idx=b_body, puffy=True)

    elif key == "lala":
        # Soft Little Twin Stars bob hair shell pushed cleanly behind her face plane
        mb.add_superellipsoid(
            (cx, cy + 0.05, cz + 0.09),
            (rx * 1.12, ry * 1.10, rz * 1.03),
            _accent_uv,
            lambda _p: w_face,
            n_exp=spec.head_super_exp,
            tilt_x=spec.head_tilt_x * 0.5,
            rings=12,
            segs=18,
        )
        for side in (1.0, -1.0):
            lock = [
                ((cx + side * rx * 0.88, cy + ry * 0.14, cz + 0.08), 0.125, 0.16),
                ((cx + side * rx * 0.96, cy - ry * 0.55, cz + 0.10), 0.14, 0.18),
                ((cx + side * rx * 0.90, cy - ry * 1.02, cz + 0.13), 0.105, 0.13),
            ]
            mb.add_tube(lock, "ear_accent", lambda _p, _t: w_face, segs=8, round_end=True)
        mb.add_bow((cx + rx * 0.45, cy + ry * 0.72, cz - rz * 0.22), scale=0.62, rot=(0.14, -0.30, -0.22), zone="accessory", bone_idx=b_face)

    elif key == "kiki":
        # Short playful star-boy hair cap behind face plane + spiky tufts
        mb.add_superellipsoid(
            (cx, cy + 0.06, cz + 0.085),
            (rx * 1.09, ry * 1.08, rz * 1.02),
            _accent_uv,
            lambda _p: w_face,
            n_exp=spec.head_super_exp,
            tilt_x=spec.head_tilt_x * 0.5,
            rings=12,
            segs=18,
        )
        for dx, dy, tilt in ((-0.16, 0.95, -0.35), (0.04, 1.02, 0.05), (0.24, 0.92, 0.40)):
            tuft = [
                ((cx + dx * rx, cy + dy * ry * 0.82, cz + 0.04), 0.09, 0.09),
                ((cx + (dx + tilt * 0.35) * rx, cy + (dy + 0.35) * ry, cz - 0.01), 0.042, 0.042),
            ]
            mb.add_tube(tuft, "ear_accent", lambda _p, _t: w_face, segs=8, round_end=True)

    elif key == "mell":
        # Long sweet drooping bunny ears with rounded tips + neat pastel bow + fluffy tail
        for side in (1.0, -1.0):
            ear = [
                ((cx + side * rx * 0.44, cy + ry * 0.80, cz + 0.06), 0.145, 0.105),
                ((cx + side * rx * 0.84, cy + ry * 0.48, cz + 0.08), 0.175, 0.115),
                ((cx + side * rx * 1.02, cy - ry * 0.30, cz + 0.10), 0.15, 0.105),
            ]
            mb.add_tube(ear, "head", lambda _p, _t: w_face, segs=10, round_end=True)
        mb.add_bow((cx + rx * 0.44, cy + ry * 0.72, cz - rz * 0.25), scale=0.68, rot=(0.14, -0.34, -0.22), zone="accessory", bone_idx=b_face)
        _add_tail_puff(mb, spec, radius=0.13)

    elif key == "pocha":
        # Floppy black puppy ears with rounded tips + 3 iconic spiky tufts + tiny espresso-black oval nose
        for side in (1.0, -1.0):
            ear = [
                ((cx + side * rx * 0.74, cy + ry * 0.42, cz + 0.04), 0.11, 0.12),
                ((cx + side * rx * 1.02, cy + ry * 0.00, cz + 0.06), 0.13, 0.14),
                ((cx + side * rx * 1.08, cy - ry * 0.44, cz + 0.08), 0.11, 0.12),
            ]
            mb.add_tube(ear, "ear_accent", lambda _p, _t: w_face, segs=10, round_end=True)
        for dx, dy in ((-0.11, 0.96), (0.0, 1.05), (0.11, 0.95)):
            tuft = [
                ((cx + dx * rx, cy + dy * ry * 0.88, cz + 0.02), 0.058, 0.058),
                ((cx + dx * rx * 1.4, cy + (dy + 0.30) * ry, cz + 0.0), 0.028, 0.028),
            ]
            mb.add_tube(tuft, "ear_accent", lambda _p, _t: w_face, segs=6, round_end=True)
        nose_y = 1.055
        nose_z = (head_front_z(spec, 0.0, nose_y) or (cz - rz)) - 0.014
        mb.add_ellipsoid(
            (0.0, nose_y, nose_z),
            (0.054, 0.040, 0.036),
            _zone_uv_sphere("detail_tl"),
            lambda _p: w_face,
            rings=7,
            segs=10,
        )
        _add_tail_puff(mb, spec, radius=0.095)

    elif key == "mello":
        # Sculpted red bunny hood framing her warm cream inner-face oval + fuller bunny hood ears
        _add_hood_shell(mb, spec, b_face, oval_rx=0.76, oval_ry=0.64, oval_cy=-0.06)
        for side in (1.0, -1.0):
            ear = [
                ((cx + side * rx * 0.42, cy + ry * 0.86, cz + 0.08), 0.155, 0.105),
                ((cx + side * rx * 0.68, cy + ry * 1.24, cz + 0.09), 0.165, 0.11),
                ((cx + side * rx * 0.92, cy + ry * 0.96, cz + 0.10), 0.13, 0.095),
            ]
            mb.add_tube(ear, "ear_accent", lambda _p, _t: w_face, segs=10, round_end=True)
        _add_tail_puff(mb, spec, radius=0.105)

    elif key == "ribon":
        # Tall plush pink bunny ears with rounded tips + oversized puffy polka-dot top hair bow
        for side in (1.0, -1.0):
            ear = [
                ((cx + side * rx * 0.42, cy + ry * 0.82, cz + 0.05), 0.145, 0.105),
                ((cx + side * rx * 0.52, cy + ry * 1.44, cz + 0.04), 0.165, 0.105),
                ((cx + side * rx * 0.50, cy + ry * 1.94, cz + 0.02), 0.115, 0.082),
            ]
            mb.add_tube(ear, "head", lambda _p, _t: w_face, segs=10, round_end=True)
        mb.add_bow((cx, cy + ry * 0.98, cz - rz * 0.16), scale=1.32, rot=(0.20, 0.0, 0.0), zone="accessory", bone_idx=b_face, puffy=True)
        _add_tail_puff(mb, spec, radius=0.125)


def build_character_body(key: str) -> SmdlMesh:
    """Build a skinned chibi body `.smdl` mesh matching the real `_face.mdl` and `scene01.mot`."""
    if key not in CHARACTER_SPECS:
        raise KeyError(f"Unknown character key {key!r}; expected one of {sorted(CHARACTER_SPECS)}")
    spec = CHARACTER_SPECS[key]
    bones = _get_rig_bones(spec.rig)
    mb = MeshBuilder(bone_names=list(SCENE01_BONE_NAMES))

    # Plush Sanrio superellipsoid head (bound 100% to `face` bone).
    # For hooded characters (mymelo, mello), the inner face uses crisp white/cream fur
    # while `_add_hood_shell` wraps the pink/red hood around it!
    b_face = BONE_INDEX["face"]
    head_uv = _zone_uv_sphere("detail_tr") if key in ("mymelo", "mello") else _head_uv
    mb.add_superellipsoid(
        spec.head_center,
        spec.head_radii,
        head_uv,
        lambda _p: [(b_face, 1.0)],
        n_exp=spec.head_super_exp,
        tilt_x=spec.head_tilt_x,
        rings=20,
        segs=32,
    )

    # Rounded chibi torso (split cleanly into torso_front and torso_back UV zones)
    mb.add_torso(
        y_bot=spec.torso_y[0],
        y_top=spec.torso_y[1],
        rx_bot=spec.torso_rx[0],
        rx_mid=spec.torso_rx[1],
        rx_top=spec.torso_rx[2],
        rz_bot=spec.torso_rz[0],
        rz_mid=spec.torso_rz[1],
        rz_top=spec.torso_rz[2],
        bones=bones,
    )

    # Arms & legs matched precisely to `scene01.mot` / `scene01_kiki.mot` bone rest positions
    _add_arm_pair(mb, spec, bones)
    _add_leg_pair(mb, spec, bones)

    # Signature Sanrio ears / hood / hat / bow / tail
    _add_character_features(mb, spec)
    return mb.to_mesh()


def build_hand_mesh(key: str, side: str) -> SmdlMesh:
    """Build a skinned mitten-paw hand mesh (`paR` -> `hand_R`, `paL` -> `hand_L`)."""
    if key not in CHARACTER_SPECS:
        raise KeyError(f"Unknown character key {key!r}")
    if side not in ("R", "L"):
        raise ValueError(f"Hand side must be 'R' or 'L', got {side!r}")
    spec = CHARACTER_SPECS[key]
    bones = _get_rig_bones(spec.rig)
    bone_name = f"hand_{side}"
    hand_pos = bones[BONE_INDEX[bone_name]].pos
    r = spec.hand_radius
    dir_x = -1.0 if side == "R" else 1.0

    mb = MeshBuilder(bone_names=[bone_name])
    # Slightly elongated rounded mitten paw centered right at hand_R / hand_L bone
    mb.add_ellipsoid(
        (hand_pos[0] + dir_x * r * 0.45, hand_pos[1], hand_pos[2]),
        (r * 1.15, r * 0.92, r * 0.96),
        lambda _sx, _sy, _sz, th, ph: _zone_uv("hand", 0.5 + 0.44 * math.sin(th), _clamp(ph / math.pi, 0.0, 1.0), margin=0.03),
        lambda _p: [(0, 1.0)],
        rings=8,
        segs=12,
    )
    # Cute little thumb bump facing front (-Z)
    mb.add_ellipsoid(
        (hand_pos[0] + dir_x * r * 0.25, hand_pos[1] + r * 0.35, hand_pos[2] - r * 0.62),
        (r * 0.45, r * 0.42, r * 0.45),
        lambda _sx, _sy, _sz, th, ph: _zone_uv("hand", 0.5 + 0.42 * math.sin(th), _clamp(ph / math.pi, 0.0, 1.0), margin=0.03),
        lambda _p: [(0, 1.0)],
        rings=6,
        segs=8,
    )
    return mb.to_mesh()


# ---------------------------------------------------------------------------
# `.pm` Squirrel material/model descriptor generation
# ---------------------------------------------------------------------------


def compute_bounds(positions: Iterable[tuple[float, float, float]]) -> tuple[float, float, float, float, float, float]:
    """Compute `(cx, cy, cz, hx, hy, hz)` bounding box tuple matching Tomotoru `.pm` `bnd`."""
    pts = list(positions)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    zs = [p[2] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    return (
        (min_x + max_x) * 0.5,
        (min_y + max_y) * 0.5,
        (min_z + max_z) * 0.5,
        (max_x - min_x) * 0.5,
        (max_y - min_y) * 0.5,
        (max_z - min_z) * 0.5,
    )


def build_pm_source(
    model_filename: str,
    texture_path: str,
    material_name: str,
    bnd: tuple[float, float, float, float, float, float],
    motiondata: str | None = None,
) -> str:
    """Build Squirrel `.pm` source using `toon.basic` shader and procedural toon ramp."""
    cx, cy, cz, hx, hy, hz = bnd
    motion_line = f'  motiondata = "{motiondata}"\n' if motiondata else ""
    return (
        "return {\n"
        f'  modeldata = "{model_filename}"\n'
        f"{motion_line}"
        f"  bnd = [{cx:.6f}, {cy:.6f}, {cz:.6f}, {hx:.6f}, {hy:.6f}, {hz:.6f}]\n"
        "\n"
        "  material = [\n"
        "  {\n"
        f'    name = "{material_name}"\n'
        '    tec = "toon.basic"\n'
        "    Ka = 1128481791\n"
        "    Kd = 1717987071\n"
        "    Ks = 2122219263\n"
        "    Ke = 0\n"
        "    shiness = 20.0\n"
        f'    texture0 = "{texture_path}"\n'
        f"    texture3 = #texgen() {{ width = 128; height = 8; grad({TOON_GRAD_SPEC}); }}\n"
        "  }\n"
        "  ]\n"
        "}\n"
    )


def encode_pm(
    model_filename: str,
    texture_path: str,
    material_name: str,
    bnd: tuple[float, float, float, float, float, float],
    motiondata: str | None = None,
) -> bytes:
    """Encode a `.pm` descriptor into CyberStep `.sk` binary format."""
    return encode_sk(build_pm_source(model_filename, texture_path, material_name, bnd, motiondata=motiondata))


# ---------------------------------------------------------------------------
# High-level generation API & CLI
# ---------------------------------------------------------------------------


def generate_character_assets(key: str) -> dict[str, bytes]:
    """Generate body `.mdl`/`.pm` and `paR`/`paL` `.mdl`/`.pm` for one character.

    Keys in the returned dict are relative paths beneath `curated/` (mapping to
    `/project/<rel_path>` inside `5-0109.sxr` / `main.sxr`).
    """
    body = build_character_body(key)
    pa_r = build_hand_mesh(key, "R")
    pa_l = build_hand_mesh(key, "L")

    tex_rel = f"tex/{key}.png"
    hand_tex_abs = f"/res/clothes/default/tex/{key}.png"

    return {
        f"res/clothes/default/{key}.mdl": write_smdl(body),
        f"res/clothes/default/{key}.pm": encode_pm(
            model_filename=f"{key}.mdl",
            texture_path=tex_rel,
            material_name=f"{key}_mt",
            bnd=compute_bounds(body.positions),
        ),
        f"res/hand/{key}/paR.mdl": write_smdl(pa_r),
        f"res/hand/{key}/paR.pm": encode_pm(
            model_filename="paR.mdl",
            texture_path=hand_tex_abs,
            material_name=f"{key}_paR_mt",
            bnd=compute_bounds(pa_r.positions),
        ),
        f"res/hand/{key}/paL.mdl": write_smdl(pa_l),
        f"res/hand/{key}/paL.pm": encode_pm(
            model_filename="paL.mdl",
            texture_path=hand_tex_abs,
            material_name=f"{key}_paL_mt",
            bnd=compute_bounds(pa_l.positions),
        ),
    }


def generate_all_characters(
    out_dir: str | Path,
    characters: Iterable[str] | None = None,
) -> dict[str, bytes]:
    """Generate and write body + hand `.mdl`/`.pm` files for selected (or all 11) characters."""
    out_path = Path(out_dir)
    selected = list(characters) if characters is not None else list(CHARACTER_SPECS.keys())
    all_files: dict[str, bytes] = {}
    for key in selected:
        for rel_path, blob in generate_character_assets(key).items():
            dest = out_path / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)
            all_files[rel_path] = blob
    return all_files


def generate_alternate_costumes(
    out_dir: str | Path,
    characters: Iterable[str] | None = None,
) -> dict[str, bytes]:
    """Emit same-folder `<key>.mdl` and `<key>.pm` for alternate costume textures in `<out_dir>/res/clothes/*/tex/*.png`.

    Each non-`default` costume directory matches the layout referenced by `costumes.conf.sq`
    (`res = "/res/clothes/<folder>/<key>.pm"`, `texture0 = "tex/<tex_name>.png"`).
    Using a same-folder `<key>.mdl` avoids relative `../` resolution in SakanaGL.
    """
    out_path = Path(out_dir)
    clothes_dir = out_path / "res" / "clothes"
    if not clothes_dir.is_dir():
        return {}

    allowed = set(characters) if characters is not None else set(CHARACTER_SPECS.keys())
    body_cache: dict[str, tuple[bytes, tuple[float, float, float, float, float, float]]] = {}
    all_files: dict[str, bytes] = {}

    for folder in sorted(clothes_dir.iterdir()):
        if not folder.is_dir() or folder.name == "default":
            continue
        tex_dir = folder / "tex"
        if not tex_dir.is_dir():
            continue
        for tex_path in sorted(tex_dir.glob("*.png")):
            stem = tex_path.stem
            key = stem.split("_", 1)[0]
            if key not in CHARACTER_SPECS:
                raise ValueError(f"Cannot map alternate costume texture {tex_path} to a known character key")
            if key not in allowed:
                continue
            if key not in body_cache:
                body = build_character_body(key)
                body_cache[key] = (write_smdl(body), compute_bounds(body.positions))
            mdl_bytes, bnd = body_cache[key]
            pm_bytes = encode_pm(
                model_filename=f"{key}.mdl",
                texture_path=f"tex/{tex_path.name}",
                material_name=f"{folder.name}_{key}_mt",
                bnd=bnd,
            )
            rel_mdl = f"res/clothes/{folder.name}/{key}.mdl"
            rel_pm = f"res/clothes/{folder.name}/{key}.pm"
            (out_path / rel_mdl).write_bytes(mdl_bytes)
            (out_path / rel_pm).write_bytes(pm_bytes)
            all_files[rel_mdl] = mdl_bytes
            all_files[rel_pm] = pm_bytes

    return all_files


def main() -> None:
    default_out = Path(__file__).resolve().parent / "curated"
    parser = argparse.ArgumentParser(description="Generate Tomotoru chibi character .mdl & .pm assets")
    parser.add_argument("--out-dir", type=Path, default=default_out, help="Destination root (default: assets/curated)")
    parser.add_argument(
        "--characters",
        nargs="+",
        choices=sorted(CHARACTER_SPECS.keys()),
        default=None,
        help="Optional subset of character keys (default: all 11 playable characters)",
    )
    args = parser.parse_args()
    files = generate_all_characters(args.out_dir, args.characters)
    alt_files = generate_alternate_costumes(args.out_dir, args.characters)
    total = sum(len(b) for b in files.values())
    alt_total = sum(len(b) for b in alt_files.values())
    print(f"Generated {len(files)} default character file(s) in {args.out_dir} ({total / 1024:.1f} KB)")
    if alt_files:
        print(f"Generated {len(alt_files)} alternate costume file(s) in {args.out_dir} ({alt_total / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
