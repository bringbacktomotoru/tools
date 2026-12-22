#!/usr/bin/env python3
"""Bidirectional SakanaGL (`.mdl`/`.pm`) <-> Blender (`.obj`/`.mtl` & `.glb`) converter.

Coordinate & UV conventions:
  SakanaGL (`.smdl`):
    - +Y up, -Z front, +X character left
    - UV0: U=0..1 left->right, V=0..1 TOP->BOTTOM of PNG (no vertical flip)
  Wavefront `.obj` / Blender UV editor:
    - V=0..1 BOTTOM->TOP of PNG, so this converter flips `v_obj = 1.0 - v_smdl`
      on export and `v_smdl = 1.0 - v_obj` on import.
  glTF 2.0 binary (`.glb`):
    - UV0: (0, 0) is TOP-LEFT of image, matching SakanaGL directly (no flip).
      Blender's glTF importer/exporter flips V automatically.

Pure Python stdlib (optional Pillow for non-PNG texture conversion & alpha inspection).
"""
from __future__ import annotations

import argparse
import io
import json
import math
import os
import struct
from pathlib import Path
from typing import Sequence

from tools.assets.smdl_builder import (
    SmdlMesh,
    TOON_GRAD_SPEC,
    compute_bounds,
    encode_pm,
    parse_smdl,
    write_smdl,
)
from tools.squirrel.sk_encoder import encode_sk

# glTF 2.0 binary constants
GLB_MAGIC = b"glTF"
GLB_VERSION = 2
GLB_CHUNK_JSON = 0x4E4F534A  # b"JSON"
GLB_CHUNK_BIN = 0x004E4942   # b"BIN\x00"

GLTF_BYTE = 5120
GLTF_UNSIGNED_BYTE = 5121
GLTF_SHORT = 5122
GLTF_UNSIGNED_SHORT = 5123
GLTF_UNSIGNED_INT = 5125
GLTF_FLOAT = 5126

GLTF_ARRAY_BUFFER = 34962
GLTF_ELEMENT_ARRAY_BUFFER = 34963

GLTF_MODE_TRIANGLES = 4

GLTF_COMPONENT_INFO: dict[int, tuple[str, int]] = {
    GLTF_BYTE: ("b", 1),
    GLTF_UNSIGNED_BYTE: ("B", 1),
    GLTF_SHORT: ("h", 2),
    GLTF_UNSIGNED_SHORT: ("H", 2),
    GLTF_UNSIGNED_INT: ("I", 4),
    GLTF_FLOAT: ("f", 4),
}

GLTF_TYPE_COUNT: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}

SKIN_FORMAT_TAG = "tomotoru-smdl-skin-v1"

Vec3 = tuple[float, float, float]
Vec2 = tuple[float, float]


# ---------------------------------------------------------------------------
# Math & geometry helpers
# ---------------------------------------------------------------------------


def _normalize(v: Vec3) -> Vec3:
    length = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    if length < 1e-12:
        return (0.0, 1.0, 0.0)
    inv = 1.0 / length
    return (v[0] * inv, v[1] * inv, v[2] * inv)


def _compute_smooth_normals(positions: Sequence[Vec3], submeshes: Sequence[Sequence[int]]) -> list[Vec3]:
    """Compute area-weighted smooth vertex normals from triangle indices."""
    accum = [[0.0, 0.0, 0.0] for _ in range(len(positions))]
    for indices in submeshes:
        for i in range(0, len(indices) - 2, 3):
            ia, ib, ic = indices[i], indices[i + 1], indices[i + 2]
            ax, ay, az = positions[ia]
            bx, by, bz = positions[ib]
            cx, cy, cz = positions[ic]
            e1x, e1y, e1z = bx - ax, by - ay, bz - az
            e2x, e2y, e2z = cx - ax, cy - ay, cz - az
            nx = e1y * e2z - e1z * e2y
            ny = e1z * e2x - e1x * e2z
            nz = e1x * e2y - e1y * e2x
            for idx in (ia, ib, ic):
                accum[idx][0] += nx
                accum[idx][1] += ny
                accum[idx][2] += nz
    return [_normalize((n[0], n[1], n[2])) for n in accum]


def _mat4_mul(a: Sequence[float], b: Sequence[float]) -> list[float]:
    """Multiply two column-major 4x4 glTF matrices."""
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            s = 0.0
            for k in range(4):
                s += a[k * 4 + row] * b[col * 4 + k]
            out[col * 4 + row] = s
    return out


def _trs_to_mat4(
    translation: Sequence[float] | None,
    rotation: Sequence[float] | None,
    scale: Sequence[float] | None,
) -> list[float]:
    """Build column-major 4x4 matrix from glTF TRS components."""
    tx, ty, tz = translation if translation is not None else (0.0, 0.0, 0.0)
    qx, qy, qz, qw = rotation if rotation is not None else (0.0, 0.0, 0.0, 1.0)
    sx, sy, sz = scale if scale is not None else (1.0, 1.0, 1.0)

    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz

    return [
        (1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy + wz)) * sx, (2.0 * (xz - wy)) * sx, 0.0,
        (2.0 * (xy - wz)) * sy, (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz + wx)) * sy, 0.0,
        (2.0 * (xz + wy)) * sz, (2.0 * (yz - wx)) * sz, (1.0 - 2.0 * (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _is_identity_mat4(m: Sequence[float], eps: float = 1e-6) -> bool:
    ident = (
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    )
    return all(abs(a - b) <= eps for a, b in zip(m, ident))


def _transform_point(m: Sequence[float], p: Vec3) -> Vec3:
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def _transform_normal(m: Sequence[float], n: Vec3) -> Vec3:
    # For rigid/uniform-scale transforms upper 3x3 matches; compute cofactor transpose
    # so non-uniform scaling still produces correct normals.
    a00, a10, a20 = m[0], m[1], m[2]
    a01, a11, a21 = m[4], m[5], m[6]
    a02, a12, a22 = m[8], m[9], m[10]
    c00 = a11 * a22 - a12 * a21
    c01 = -(a10 * a22 - a12 * a20)
    c02 = a10 * a21 - a11 * a20
    c10 = -(a01 * a22 - a02 * a21)
    c11 = a00 * a22 - a02 * a20
    c12 = -(a00 * a21 - a01 * a20)
    c20 = a01 * a12 - a02 * a11
    c21 = -(a00 * a12 - a02 * a10)
    c22 = a00 * a11 - a01 * a10
    nx, ny, nz = n
    return _normalize((
        c00 * nx + c01 * ny + c02 * nz,
        c10 * nx + c11 * ny + c12 * nz,
        c20 * nx + c21 * ny + c22 * nz,
    ))


# ---------------------------------------------------------------------------
# Skinning JSON helpers
# ---------------------------------------------------------------------------


def _normalize_weights_u8(weights: Sequence[int | float]) -> tuple[int, int, int, int]:
    """Normalize 4 weights so they are non-negative integers summing to 255."""
    vals = [max(0.0, float(w)) for w in weights[:4]]
    while len(vals) < 4:
        vals.append(0.0)
    total = sum(vals)
    if total <= 0.0:
        return (255, 0, 0, 0)
    scaled = [v * 255.0 / total for v in vals]
    ints = [int(math.floor(s)) for s in scaled]
    rem = 255 - sum(ints)
    if rem != 0:
        fracs = sorted(range(4), key=lambda i: (scaled[i] - ints[i], ints[i]), reverse=True)
        for i in range(rem):
            ints[fracs[i % 4]] += 1
    return (ints[0], ints[1], ints[2], ints[3])


def _write_skin_json(mesh: SmdlMesh, path: Path) -> None:
    assert mesh.is_skinned and mesh.blend_indices is not None and mesh.blend_weights is not None
    payload = {
        "format": SKIN_FORMAT_TAG,
        "bone_names": list(mesh.bone_names),
        "vertex_count": len(mesh.positions),
        "positions": [[round(p[0], 7), round(p[1], 7), round(p[2], 7)] for p in mesh.positions],
        "joints": [list(j) for j in mesh.blend_indices],
        "weights": [list(w) for w in mesh.blend_weights],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _apply_skin_json(
    positions: Sequence[Vec3],
    skin_json_path: str | Path,
) -> tuple[list[str], list[tuple[int, int, int, int]], list[tuple[int, int, int, int]]]:
    """Load skinning metadata and map `(joints, weights)` to `positions`.

    Uses exact index match when vertex count matches and (if stored positions are
    present) average distance is small; otherwise transfers by nearest vertex.
    """
    data = json.loads(Path(skin_json_path).read_text(encoding="utf-8"))
    bone_names = [str(name) for name in data.get("bone_names", [])]
    if not bone_names:
        raise ValueError(f"Skin JSON {skin_json_path} has empty bone_names")
    src_joints = data.get("joints", [])
    src_weights = data.get("weights", [])
    if len(src_joints) != len(src_weights) or not src_joints:
        raise ValueError(f"Skin JSON {skin_json_path} has invalid joints/weights arrays")
    src_positions = data.get("positions")
    nbones = len(bone_names)

    def _sanitize_pair(j_raw: Sequence[int], w_raw: Sequence[int | float]) -> tuple[tuple[int, int, int, int], tuple[int, int, int, int]]:
        jj = [max(0, min(nbones - 1, int(x))) for x in list(j_raw)[:4]]
        while len(jj) < 4:
            jj.append(0)
        ww = _normalize_weights_u8(w_raw)
        return ((jj[0], jj[1], jj[2], jj[3]), ww)

    use_index_match = len(positions) == len(src_joints)
    if use_index_match and isinstance(src_positions, list) and len(src_positions) == len(positions):
        # If vertices were reordered in Blender despite keeping the same count,
        # nearest-vertex transfer preserves skinning much better than blind index copy.
        for (px, py, pz), (sx, sy, sz) in zip(positions, src_positions):
            d2 = (px - sx) ** 2 + (py - sy) ** 2 + (pz - sz) ** 2
            if d2 > 1e-4 ** 2:
                use_index_match = False
                break

    blend_indices: list[tuple[int, int, int, int]] = []
    blend_weights: list[tuple[int, int, int, int]] = []

    if use_index_match:
        for j_raw, w_raw in zip(src_joints, src_weights):
            j, w = _sanitize_pair(j_raw, w_raw)
            blend_indices.append(j)
            blend_weights.append(w)
    else:
        if not isinstance(src_positions, list) or len(src_positions) != len(src_joints):
            raise ValueError(
                f"Vertex count mismatch ({len(positions)} vs {len(src_joints)}) and "
                f"skin JSON {skin_json_path} lacks 'positions' for nearest-vertex transfer"
            )
        src_pts: list[Vec3] = [(float(p[0]), float(p[1]), float(p[2])) for p in src_positions]
        for px, py, pz in positions:
            best_i = 0
            best_d2 = float("inf")
            for i, (sx, sy, sz) in enumerate(src_pts):
                d2 = (px - sx) ** 2 + (py - sy) ** 2 + (pz - sz) ** 2
                if d2 < best_d2:
                    best_d2 = d2
                    best_i = i
            j, w = _sanitize_pair(src_joints[best_i], src_weights[best_i])
            blend_indices.append(j)
            blend_weights.append(w)

    return bone_names, blend_indices, blend_weights


# ---------------------------------------------------------------------------
# `.pm` writer helper
# ---------------------------------------------------------------------------


def _write_pm_file(
    pm_path: Path,
    mdl_path: Path,
    mesh: SmdlMesh,
    texture_rel: str | None,
    tec: str = "toon.basic",
) -> None:
    stem = mdl_path.stem
    tex = texture_rel if texture_rel else f"tex/{stem}.png"
    bnd = compute_bounds(mesh.positions)
    pm_path.parent.mkdir(parents=True, exist_ok=True)
    if tec == "toon.basic":
        blob = encode_pm(
            model_filename=mdl_path.name,
            texture_path=tex,
            material_name=f"{stem}_mt",
            bnd=bnd,
        )
    else:
        cx, cy, cz, hx, hy, hz = bnd
        src = (
            "return {\n"
            f'  modeldata = "{mdl_path.name}"\n'
            f"  bnd = [{cx:.6f}, {cy:.6f}, {cz:.6f}, {hx:.6f}, {hy:.6f}, {hz:.6f}]\n"
            "\n"
            "  material = [\n"
            "  {\n"
            f'    name = "{stem}_mt"\n'
            f'    tec = "{tec}"\n'
            "    Ka = 1128481791\n"
            "    Kd = 1717987071\n"
            "    Ks = 2122219263\n"
            "    Ke = 0\n"
            "    shiness = 20.0\n"
            f'    texture0 = "{tex}"\n'
            f"    texture3 = #texgen() {{ width = 128; height = 8; grad({TOON_GRAD_SPEC}); }}\n"
            "  }\n"
            "  ]\n"
            "}\n"
        )
        blob = encode_sk(src)
    pm_path.write_bytes(blob)


# ---------------------------------------------------------------------------
# Engine -> Blender: SMDL -> OBJ/MTL (+ skin JSON)
# ---------------------------------------------------------------------------


def _relative_tex_ref(tex_path: Path, base_dir: Path) -> str:
    try:
        rel = os.path.relpath(tex_path.resolve(), base_dir.resolve())
        return rel.replace("\\", "/")
    except ValueError:
        return tex_path.name


def smdl_to_obj(
    mdl_path: str | Path,
    obj_path: str | Path,
    texture_path: str | Path | None = None,
    skin_json_path: str | Path | None = None,
) -> Path:
    """Export a SakanaGL `.mdl`/`.smdl` file to Wavefront `.obj` + `.mtl`.

    Flips UV vertical coordinate (`v_obj = 1.0 - v_smdl`) so textures align in Blender.
    When the mesh is skinned, also writes `<stem>.skin.json` (or `skin_json_path`).
    """
    src = Path(mdl_path)
    dst = Path(obj_path)
    dst.parent.mkdir(parents=True, exist_ok=True)
    mtl_path = dst.with_suffix(".mtl")
    mat_name = f"{dst.stem}_mat"

    mesh = parse_smdl(src.read_bytes())

    # Write .mtl
    mtl_lines = [
        f"# Exported from {src.name} by tomotoru-blender",
        f"newmtl {mat_name}",
        "Ka 0.700000 0.700000 0.700000",
        "Kd 1.000000 1.000000 1.000000",
        "Ks 0.150000 0.150000 0.150000",
        "Ns 20.000000",
        "d 1.000000",
        "illum 2",
    ]
    if texture_path is not None:
        tex_ref = _relative_tex_ref(Path(texture_path), dst.parent)
        mtl_lines.append(f"map_Kd {tex_ref}")
    mtl_path.write_text("\n".join(mtl_lines) + "\n", encoding="utf-8")

    # Write .obj (flip V for Blender UV convention)
    obj_lines = [
        f"# Exported from {src.name} by tomotoru-blender",
        f"mtllib {mtl_path.name}",
        f"o {dst.stem}",
    ]
    for x, y, z in mesh.positions:
        obj_lines.append(f"v {x:.7f} {y:.7f} {z:.7f}")
    for u, v in mesh.uvs:
        obj_lines.append(f"vt {u:.7f} {1.0 - v:.7f}")
    for nx, ny, nz in mesh.normals:
        obj_lines.append(f"vn {nx:.7f} {ny:.7f} {nz:.7f}")

    obj_lines.append(f"usemtl {mat_name}")
    obj_lines.append("s 1")
    for sub_idx, indices in enumerate(mesh.submeshes):
        if len(mesh.submeshes) > 1:
            obj_lines.append(f"g submesh_{sub_idx}")
        for i in range(0, len(indices), 3):
            a, b, c = indices[i] + 1, indices[i + 1] + 1, indices[i + 2] + 1
            obj_lines.append(f"f {a}/{a}/{a} {b}/{b}/{b} {c}/{c}/{c}")

    dst.write_text("\n".join(obj_lines) + "\n", encoding="utf-8")

    if mesh.is_skinned:
        skin_out = Path(skin_json_path) if skin_json_path is not None else dst.with_suffix(".skin.json")
        _write_skin_json(mesh, skin_out)
    elif skin_json_path is not None:
        # Explicitly requested skin path on a static mesh: do not emit bogus weights.
        pass

    return dst


# ---------------------------------------------------------------------------
# Engine -> Blender: SMDL -> glTF 2.0 binary (.glb)
# ---------------------------------------------------------------------------


def _load_png_bytes(texture_path: Path) -> tuple[bytes, bool]:
    """Return `(png_bytes, has_alpha)` for `texture_path`."""
    raw = texture_path.read_bytes()
    has_alpha = False
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        try:
            from PIL import Image

            with Image.open(io.BytesIO(raw)) as im:
                if im.mode in ("RGBA", "LA") or ("transparency" in im.info):
                    alpha = im.convert("RGBA").getchannel("A")
                    lo, _hi = alpha.getextrema()
                    has_alpha = lo < 255
        except ImportError:
            pass
        return raw, has_alpha

    # Non-PNG fallback requires Pillow
    from PIL import Image

    buf = io.BytesIO()
    with Image.open(texture_path) as im:
        rgba = im.convert("RGBA")
        lo, _hi = rgba.getchannel("A").getextrema()
        has_alpha = lo < 255
        rgba.save(buf, format="PNG")
    return buf.getvalue(), has_alpha


def _pad4(buf: bytearray, pad_byte: bytes) -> None:
    rem = len(buf) % 4
    if rem:
        buf.extend(pad_byte * (4 - rem))


def smdl_to_glb(
    mdl_path: str | Path,
    glb_path: str | Path,
    texture_path: str | Path | None = None,
) -> Path:
    """Export a SakanaGL `.mdl`/`.smdl` file to binary glTF 2.0 (`.glb`).

    glTF 2.0 uses (0, 0) = top-left for UV0, matching SakanaGL directly (no flip).
    Embeds `texture_path` (PNG bytes) inside the BIN chunk when provided.
    """
    src = Path(mdl_path)
    dst = Path(glb_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    mesh = parse_smdl(src.read_bytes())
    nverts = len(mesh.positions)
    if nverts == 0:
        raise ValueError(f"Cannot export empty mesh {src}")

    bin_buf = bytearray()
    buffer_views: list[dict] = []
    accessors: list[dict] = []

    def _append_view(payload: bytes, target: int | None = None) -> int:
        _pad4(bin_buf, b"\x00")
        offset = len(bin_buf)
        bin_buf.extend(payload)
        bv: dict = {
            "buffer": 0,
            "byteOffset": offset,
            "byteLength": len(payload),
        }
        if target is not None:
            bv["target"] = target
        idx = len(buffer_views)
        buffer_views.append(bv)
        return idx

    # POSITION (VEC3 float32)
    pos_bytes = bytearray()
    min_pos = [float("inf"), float("inf"), float("inf")]
    max_pos = [float("-inf"), float("-inf"), float("-inf")]
    for x, y, z in mesh.positions:
        pos_bytes += struct.pack("<3f", x, y, z)
        if x < min_pos[0]: min_pos[0] = x
        if y < min_pos[1]: min_pos[1] = y
        if z < min_pos[2]: min_pos[2] = z
        if x > max_pos[0]: max_pos[0] = x
        if y > max_pos[1]: max_pos[1] = y
        if z > max_pos[2]: max_pos[2] = z
    bv_pos = _append_view(bytes(pos_bytes), GLTF_ARRAY_BUFFER)
    acc_pos = len(accessors)
    accessors.append({
        "bufferView": bv_pos,
        "componentType": GLTF_FLOAT,
        "count": nverts,
        "type": "VEC3",
        "min": min_pos,
        "max": max_pos,
    })

    # NORMAL (VEC3 float32)
    nrm_bytes = bytearray()
    for nx, ny, nz in mesh.normals:
        ux, uy, uz = _normalize((nx, ny, nz))
        nrm_bytes += struct.pack("<3f", ux, uy, uz)
    bv_nrm = _append_view(bytes(nrm_bytes), GLTF_ARRAY_BUFFER)
    acc_nrm = len(accessors)
    accessors.append({
        "bufferView": bv_nrm,
        "componentType": GLTF_FLOAT,
        "count": nverts,
        "type": "VEC3",
    })

    # TEXCOORD_0 (VEC2 float32; no vertical flip for glTF)
    uv_bytes = bytearray()
    for u, v in mesh.uvs:
        uv_bytes += struct.pack("<2f", u, v)
    bv_uv = _append_view(bytes(uv_bytes), GLTF_ARRAY_BUFFER)
    acc_uv = len(accessors)
    accessors.append({
        "bufferView": bv_uv,
        "componentType": GLTF_FLOAT,
        "count": nverts,
        "type": "VEC2",
    })

    # Material (+ optional embedded PNG)
    material: dict = {
        "name": f"{dst.stem}_mat",
        "pbrMetallicRoughness": {
            "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
            "metallicFactor": 0.0,
            "roughnessFactor": 0.9,
        },
        "doubleSided": False,
    }
    images: list[dict] = []
    samplers: list[dict] = []
    textures: list[dict] = []
    if texture_path is not None:
        png_bytes, has_alpha = _load_png_bytes(Path(texture_path))
        bv_img = _append_view(png_bytes, target=None)
        images.append({
            "bufferView": bv_img,
            "mimeType": "image/png",
            "name": Path(texture_path).stem,
        })
        samplers.append({
            "magFilter": 9729,  # LINEAR
            "minFilter": 9987,  # LINEAR_MIPMAP_LINEAR
            "wrapS": 10497,     # REPEAT
            "wrapT": 10497,     # REPEAT
        })
        textures.append({
            "sampler": 0,
            "source": 0,
        })
        material["pbrMetallicRoughness"]["baseColorTexture"] = {"index": 0}
        if has_alpha:
            material["alphaMode"] = "BLEND"

    # Submesh primitives (triangle indices)
    primitives: list[dict] = []
    for sub in mesh.submeshes:
        if not sub:
            continue
        max_idx = max(sub)
        if max_idx <= 65535:
            comp_type = GLTF_UNSIGNED_SHORT
            idx_bytes = struct.pack(f"<{len(sub)}H", *sub)
        else:
            comp_type = GLTF_UNSIGNED_INT
            idx_bytes = struct.pack(f"<{len(sub)}I", *sub)
        bv_idx = _append_view(idx_bytes, GLTF_ELEMENT_ARRAY_BUFFER)
        acc_idx = len(accessors)
        accessors.append({
            "bufferView": bv_idx,
            "componentType": comp_type,
            "count": len(sub),
            "type": "SCALAR",
            "min": [min(sub)],
            "max": [max_idx],
        })
        primitives.append({
            "attributes": {
                "POSITION": acc_pos,
                "NORMAL": acc_nrm,
                "TEXCOORD_0": acc_uv,
            },
            "indices": acc_idx,
            "material": 0,
            "mode": GLTF_MODE_TRIANGLES,
        })

    _pad4(bin_buf, b"\x00")

    gltf: dict = {
        "asset": {
            "version": "2.0",
            "generator": "tomotoru-blender",
        },
        "scene": 0,
        "scenes": [{"name": "Scene", "nodes": [0]}],
        "nodes": [{"name": dst.stem, "mesh": 0}],
        "meshes": [{"name": dst.stem, "primitives": primitives}],
        "materials": [material],
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    if images:
        gltf["images"] = images
        gltf["samplers"] = samplers
        gltf["textures"] = textures

    json_bytes = bytearray(json.dumps(gltf, separators=(",", ":")).encode("utf-8"))
    _pad4(json_bytes, b" ")

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_buf)
    out = bytearray()
    out += struct.pack("<4sII", GLB_MAGIC, GLB_VERSION, total_len)
    out += struct.pack("<II", len(json_bytes), GLB_CHUNK_JSON)
    out += json_bytes
    out += struct.pack("<II", len(bin_buf), GLB_CHUNK_BIN)
    out += bin_buf

    dst.write_bytes(bytes(out))
    return dst


# ---------------------------------------------------------------------------
# Blender -> Engine: OBJ -> SMDL (+ optional PM)
# ---------------------------------------------------------------------------


def _resolve_obj_index(token: str, count: int) -> int:
    idx = int(token)
    return idx - 1 if idx > 0 else count + idx


def obj_to_smdl(
    obj_path: str | Path,
    mdl_path: str | Path,
    pm_path: str | Path | None = None,
    texture_rel: str | None = None,
    skin_json_path: str | Path | None = None,
    tec: str = "toon.basic",
) -> SmdlMesh:
    """Convert a Blender-exported Wavefront `.obj` back into SakanaGL `.mdl` (+ optional `.pm`).

    Handles triangles, quads, and n-gons via fan triangulation; flips `v_smdl = 1.0 - v_obj`;
    computes smooth vertex normals when missing; and optionally applies skinning weights from
    `skin_json_path` (index match or nearest-vertex transfer).
    """
    src = Path(obj_path)
    dst = Path(mdl_path)

    raw_pos: list[Vec3] = []
    raw_uv: list[Vec2] = []
    raw_nrm: list[Vec3] = []

    positions: list[Vec3] = []
    uvs: list[Vec2] = []
    normals: list[Vec3] = []
    vert_map: dict[tuple[int, int, int], int] = {}
    has_any_nrm = False

    submeshes: list[list[int]] = []
    current_sub: list[int] = []

    for line in src.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split()
        cmd = parts[0]
        if cmd == "v" and len(parts) >= 4:
            raw_pos.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif cmd == "vt" and len(parts) >= 3:
            u = float(parts[1])
            v_obj = float(parts[2])
            raw_uv.append((u, 1.0 - v_obj))
        elif cmd == "vn" and len(parts) >= 4:
            raw_nrm.append((float(parts[1]), float(parts[2]), float(parts[3])))
        elif cmd == "g":
            if current_sub:
                submeshes.append(current_sub)
                current_sub = []
        elif cmd == "f" and len(parts) >= 4:
            face_verts: list[int] = []
            for corner in parts[1:]:
                fields = corner.split("/")
                vi = _resolve_obj_index(fields[0], len(raw_pos))
                ti = _resolve_obj_index(fields[1], len(raw_uv)) if len(fields) > 1 and fields[1] else -1
                ni = _resolve_obj_index(fields[2], len(raw_nrm)) if len(fields) > 2 and fields[2] else -1
                key = (vi, ti, ni)
                out_idx = vert_map.get(key)
                if out_idx is None:
                    out_idx = len(positions)
                    vert_map[key] = out_idx
                    positions.append(raw_pos[vi])
                    uvs.append(raw_uv[ti] if 0 <= ti < len(raw_uv) else (0.0, 0.0))
                    if 0 <= ni < len(raw_nrm):
                        normals.append(_normalize(raw_nrm[ni]))
                        has_any_nrm = True
                    else:
                        normals.append((0.0, 0.0, 0.0))
                face_verts.append(out_idx)
            # Fan triangulation (handles triangles, quads, and convex n-gons)
            for i in range(1, len(face_verts) - 1):
                current_sub.extend((face_verts[0], face_verts[i], face_verts[i + 1]))

    if current_sub:
        submeshes.append(current_sub)
    if not positions or not submeshes:
        raise ValueError(f"OBJ file {src} contains no triangle geometry")
    if len(positions) > 65535:
        raise ValueError(f"OBJ vertex count {len(positions)} exceeds SMDL u16 limit (65535)")

    # Preserve original vertex indexing when every OBJ `v` maps 1:1 to a unique corner
    # tuple (e.g. round-tripping an SMDL-exported OBJ keeps seam bone weights exact).
    if len(vert_map) == len(raw_pos):
        unique_vis = {k[0] for k in vert_map}
        if len(unique_vis) == len(raw_pos):
            old_to_new = [0] * len(positions)
            for (vi, _ti, _ni), old_idx in vert_map.items():
                old_to_new[old_idx] = vi
            new_pos = [positions[0]] * len(positions)
            new_uvs = [uvs[0]] * len(uvs)
            new_nrm = [normals[0]] * len(normals)
            for old_idx, new_idx in enumerate(old_to_new):
                new_pos[new_idx] = positions[old_idx]
                new_uvs[new_idx] = uvs[old_idx]
                new_nrm[new_idx] = normals[old_idx]
            positions, uvs, normals = new_pos, new_uvs, new_nrm
            submeshes = [[old_to_new[idx] for idx in sub] for sub in submeshes]

    if not has_any_nrm:
        normals = _compute_smooth_normals(positions, submeshes)
    else:
        # Fill any vertices that lacked an explicit normal
        missing = [i for i, n in enumerate(normals) if n[0] == 0.0 and n[1] == 0.0 and n[2] == 0.0]
        if missing:
            computed = _compute_smooth_normals(positions, submeshes)
            for i in missing:
                normals[i] = computed[i]

    bone_names = [""]
    blend_indices = None
    blend_weights = None
    if skin_json_path is not None:
        bone_names, blend_indices, blend_weights = _apply_skin_json(positions, skin_json_path)

    mesh = SmdlMesh(
        positions=positions,
        normals=normals,
        uvs=uvs,
        submeshes=submeshes,
        bone_names=bone_names,
        blend_indices=blend_indices,
        blend_weights=blend_weights,
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(write_smdl(mesh))

    if pm_path is not None:
        _write_pm_file(Path(pm_path), dst, mesh, texture_rel, tec=tec)

    return mesh


# ---------------------------------------------------------------------------
# Blender -> Engine: glTF 2.0 binary (.glb) -> SMDL (+ optional PM)
# ---------------------------------------------------------------------------


def _read_accessor(gltf: dict, bin_data: bytes, acc_idx: int) -> list[tuple[float | int, ...]]:
    acc = gltf["accessors"][acc_idx]
    bv_idx = acc.get("bufferView")
    if bv_idx is None:
        raise ValueError(f"glTF accessor {acc_idx} missing bufferView (sparse accessors unsupported)")
    bv = gltf["bufferViews"][bv_idx]
    comp_type = acc["componentType"]
    acc_type = acc["type"]
    count = acc["count"]
    normalized = bool(acc.get("normalized", False))

    fmt_char, comp_size = GLTF_COMPONENT_INFO[comp_type]
    num_comp = GLTF_TYPE_COUNT[acc_type]
    elem_size = comp_size * num_comp
    stride = bv.get("byteStride") or elem_size
    base_off = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    unpack_fmt = f"<{num_comp}{fmt_char}"

    out: list[tuple[float | int, ...]] = []
    for i in range(count):
        off = base_off + i * stride
        vals = struct.unpack_from(unpack_fmt, bin_data, off)
        if normalized and comp_type != GLTF_FLOAT:
            if comp_type == GLTF_UNSIGNED_BYTE:
                vals = tuple(v / 255.0 for v in vals)
            elif comp_type == GLTF_UNSIGNED_SHORT:
                vals = tuple(v / 65535.0 for v in vals)
            elif comp_type == GLTF_BYTE:
                vals = tuple(max(-1.0, v / 127.0) for v in vals)
            elif comp_type == GLTF_SHORT:
                vals = tuple(max(-1.0, v / 32767.0) for v in vals)
        out.append(vals)
    return out


def _collect_mesh_nodes(gltf: dict) -> list[tuple[int, list[float]]]:
    """Return `(mesh_index, world_mat4)` pairs walking the default scene hierarchy."""
    nodes = gltf.get("nodes", [])
    scenes = gltf.get("scenes", [])
    if not scenes:
        return [(i, _trs_to_mat4(None, None, None)) for i in range(len(gltf.get("meshes", [])))]

    scene_idx = gltf.get("scene", 0)
    roots = scenes[scene_idx].get("nodes", [])
    result: list[tuple[int, list[float]]] = []
    ident = _trs_to_mat4(None, None, None)

    def _walk(node_idx: int, parent_mat: list[float]) -> None:
        node = nodes[node_idx]
        if "matrix" in node:
            local = [float(x) for x in node["matrix"]]
        else:
            local = _trs_to_mat4(node.get("translation"), node.get("rotation"), node.get("scale"))
        world = _mat4_mul(parent_mat, local)
        if "mesh" in node:
            result.append((node["mesh"], world))
        for child in node.get("children", []):
            _walk(child, world)

    for r in roots:
        _walk(r, ident)
    return result


def parse_glb(glb_path: str | Path) -> tuple[dict, bytes]:
    """Parse a `.glb` file into `(gltf_json, bin_chunk_bytes)`."""
    raw = Path(glb_path).read_bytes()
    if len(raw) < 20:
        raise ValueError(f"GLB file too small: {glb_path}")
    magic, version, length = struct.unpack_from("<4sII", raw, 0)
    if magic != GLB_MAGIC:
        raise ValueError(f"Invalid GLB magic {magic!r} in {glb_path}")
    if version != GLB_VERSION:
        raise ValueError(f"Unsupported GLB version {version} in {glb_path}")
    if length > len(raw):
        raise ValueError(f"Truncated GLB: header length {length} > file size {len(raw)}")

    off = 12
    gltf: dict | None = None
    bin_data = b""
    while off < length:
        if off + 8 > length:
            raise ValueError("Truncated GLB chunk header")
        chunk_len, chunk_type = struct.unpack_from("<II", raw, off)
        off += 8
        chunk = raw[off : off + chunk_len]
        if len(chunk) != chunk_len:
            raise ValueError("Truncated GLB chunk payload")
        off += chunk_len
        if chunk_type == GLB_CHUNK_JSON:
            gltf = json.loads(chunk.decode("utf-8"))
        elif chunk_type == GLB_CHUNK_BIN:
            bin_data = chunk

    if gltf is None:
        raise ValueError(f"GLB {glb_path} missing JSON chunk")
    return gltf, bin_data


def glb_to_smdl(
    glb_path: str | Path,
    mdl_path: str | Path,
    pm_path: str | Path | None = None,
    texture_rel: str | None = None,
    skin_json_path: str | Path | None = None,
    tec: str = "toon.basic",
) -> SmdlMesh:
    """Convert a Blender-exported glTF 2.0 binary (`.glb`) back into SakanaGL `.mdl` (+ optional `.pm`)."""
    src = Path(glb_path)
    dst = Path(mdl_path)
    gltf, bin_data = parse_glb(src)

    positions: list[Vec3] = []
    normals: list[Vec3] = []
    uvs: list[Vec2] = []
    submeshes: list[list[int]] = []
    need_normals = False

    # Cache accessor tuples so multi-primitive meshes sharing vertex buffers keep
    # identical vertex indices and do not duplicate vertices.
    mesh_entries = _collect_mesh_nodes(gltf)
    if not mesh_entries:
        raise ValueError(f"GLB {src} contains no meshes")

    for mesh_idx, world_mat in mesh_entries:
        gmesh = gltf["meshes"][mesh_idx]
        apply_xform = not _is_identity_mat4(world_mat)
        prim_attr_cache: dict[tuple[int, int | None, int | None, bool], int] = {}

        for prim in gmesh.get("primitives", []):
            mode = prim.get("mode", GLTF_MODE_TRIANGLES)
            if mode != GLTF_MODE_TRIANGLES:
                raise ValueError(f"Unsupported glTF primitive mode {mode} (expected TRIANGLES=4)")
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                raise ValueError("glTF primitive missing POSITION attribute")

            pos_acc = attrs["POSITION"]
            nrm_acc = attrs.get("NORMAL")
            uv_acc = attrs.get("TEXCOORD_0")
            cache_key = (pos_acc, nrm_acc, uv_acc, apply_xform)

            base_vert = prim_attr_cache.get(cache_key)
            pos_vals = _read_accessor(gltf, bin_data, pos_acc)
            if base_vert is None:
                base_vert = len(positions)
                prim_attr_cache[cache_key] = base_vert
                n_v = len(pos_vals)

                if apply_xform:
                    positions.extend(_transform_point(world_mat, (float(p[0]), float(p[1]), float(p[2]))) for p in pos_vals)
                else:
                    positions.extend((float(p[0]), float(p[1]), float(p[2])) for p in pos_vals)

                if nrm_acc is not None:
                    nrm_vals = _read_accessor(gltf, bin_data, nrm_acc)
                    if apply_xform:
                        normals.extend(_transform_normal(world_mat, (float(n[0]), float(n[1]), float(n[2]))) for n in nrm_vals)
                    else:
                        normals.extend(_normalize((float(n[0]), float(n[1]), float(n[2]))) for n in nrm_vals)
                else:
                    normals.extend([(0.0, 0.0, 0.0)] * n_v)
                    need_normals = True

                if uv_acc is not None:
                    uv_vals = _read_accessor(gltf, bin_data, uv_acc)
                    uvs.extend((float(u[0]), float(u[1])) for u in uv_vals)
                else:
                    uvs.extend([(0.0, 0.0)] * n_v)

            if "indices" in prim:
                idx_vals = _read_accessor(gltf, bin_data, prim["indices"])
                sub_indices = [base_vert + int(v[0]) for v in idx_vals]
            else:
                sub_indices = [base_vert + i for i in range(len(pos_vals))]

            if len(sub_indices) % 3 != 0 or not sub_indices:
                raise ValueError(f"glTF primitive index count must be a positive multiple of 3, got {len(sub_indices)}")
            submeshes.append(sub_indices)

    if not positions or not submeshes:
        raise ValueError(f"GLB {src} contains no triangle geometry")
    if len(positions) > 65535:
        raise ValueError(f"GLB vertex count {len(positions)} exceeds SMDL u16 limit (65535)")

    if need_normals:
        computed = _compute_smooth_normals(positions, submeshes)
        for i, n in enumerate(normals):
            if n[0] == 0.0 and n[1] == 0.0 and n[2] == 0.0:
                normals[i] = computed[i]

    bone_names = [""]
    blend_indices = None
    blend_weights = None
    if skin_json_path is not None:
        bone_names, blend_indices, blend_weights = _apply_skin_json(positions, skin_json_path)

    mesh = SmdlMesh(
        positions=positions,
        normals=normals,
        uvs=uvs,
        submeshes=submeshes,
        bone_names=bone_names,
        blend_indices=blend_indices,
        blend_weights=blend_weights,
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(write_smdl(mesh))

    if pm_path is not None:
        _write_pm_file(Path(pm_path), dst, mesh, texture_rel, tec=tec)

    return mesh


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tomotoru-blender",
        description="Convert SakanaGL (.mdl) meshes to/from Blender-ready .obj/.mtl and .glb formats.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_eobj = sub.add_parser("export-obj", help="Export .mdl -> .obj + .mtl (+ .skin.json if skinned)")
    p_eobj.add_argument("input_mdl", type=Path, help="Input SakanaGL .mdl/.smdl file")
    p_eobj.add_argument("output_obj", type=Path, help="Output Wavefront .obj path")
    p_eobj.add_argument("--texture", type=Path, default=None, help="Optional PNG texture referenced in .mtl")
    p_eobj.add_argument("--skin", type=Path, default=None, help="Optional explicit output path for .skin.json")

    p_eglb = sub.add_parser("export-glb", help="Export .mdl -> binary glTF 2.0 (.glb)")
    p_eglb.add_argument("input_mdl", type=Path, help="Input SakanaGL .mdl/.smdl file")
    p_eglb.add_argument("output_glb", type=Path, help="Output .glb path")
    p_eglb.add_argument("--texture", type=Path, default=None, help="Optional PNG texture embedded inside .glb")

    p_iobj = sub.add_parser("import-obj", help="Import .obj -> .mdl (+ optional .pm)")
    p_iobj.add_argument("input_obj", type=Path, help="Input Wavefront .obj path")
    p_iobj.add_argument("output_mdl", type=Path, help="Output SakanaGL .mdl path")
    p_iobj.add_argument("--pm", type=Path, default=None, help="Optional output .pm descriptor path")
    p_iobj.add_argument("--texture-rel", type=str, default=None, help="Relative texture path written into .pm")
    p_iobj.add_argument("--skin", type=Path, default=None, help="Optional .skin.json to reapply bone weights")
    p_iobj.add_argument("--tec", type=str, default="toon.basic", help="Shader technique for .pm (default: toon.basic)")

    p_iglb = sub.add_parser("import-glb", help="Import .glb -> .mdl (+ optional .pm)")
    p_iglb.add_argument("input_glb", type=Path, help="Input .glb path")
    p_iglb.add_argument("output_mdl", type=Path, help="Output SakanaGL .mdl path")
    p_iglb.add_argument("--pm", type=Path, default=None, help="Optional output .pm descriptor path")
    p_iglb.add_argument("--texture-rel", type=str, default=None, help="Relative texture path written into .pm")
    p_iglb.add_argument("--skin", type=Path, default=None, help="Optional .skin.json to reapply bone weights")
    p_iglb.add_argument("--tec", type=str, default="toon.basic", help="Shader technique for .pm (default: toon.basic)")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "export-obj":
        out = smdl_to_obj(args.input_mdl, args.output_obj, texture_path=args.texture, skin_json_path=args.skin)
        print(f"Exported OBJ: {out} (+ {out.with_suffix('.mtl').name})")
    elif args.command == "export-glb":
        out = smdl_to_glb(args.input_mdl, args.output_glb, texture_path=args.texture)
        print(f"Exported GLB: {out} ({out.stat().st_size} bytes)")
    elif args.command == "import-obj":
        mesh = obj_to_smdl(
            args.input_obj,
            args.output_mdl,
            pm_path=args.pm,
            texture_rel=args.texture_rel,
            skin_json_path=args.skin,
            tec=args.tec,
        )
        tris = sum(len(s) // 3 for s in mesh.submeshes)
        print(f"Imported OBJ -> {args.output_mdl} ({len(mesh.positions)} verts, {tris} tris, skinned={mesh.is_skinned})")
    elif args.command == "import-glb":
        mesh = glb_to_smdl(
            args.input_glb,
            args.output_mdl,
            pm_path=args.pm,
            texture_rel=args.texture_rel,
            skin_json_path=args.skin,
            tec=args.tec,
        )
        tris = sum(len(s) // 3 for s in mesh.submeshes)
        print(f"Imported GLB -> {args.output_mdl} ({len(mesh.positions)} verts, {tris} tris, skinned={mesh.is_skinned})")
    else:
        parser.error(f"Unknown command: {args.command}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
