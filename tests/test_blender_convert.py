"""Unit tests for tools.assets.blender_convert (SakanaGL <-> Blender)."""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from tools.assets.blender_convert import (
    GLB_CHUNK_BIN,
    GLB_CHUNK_JSON,
    GLB_MAGIC,
    GLB_VERSION,
    glb_to_smdl,
    main as cli_main,
    obj_to_smdl,
    parse_glb,
    smdl_to_glb,
    smdl_to_obj,
)
from tools.assets.smdl_builder import compute_bounds, parse_smdl
from tools.squirrel.sk_decompiler import decompile_sk

CURATED_DIR = Path(__file__).resolve().parent.parent / "tools" / "assets" / "curated"
CHAIR_MDL = CURATED_DIR / "res" / "furniture" / "country" / "chair_1.mdl"
CHAIR_TEX = CURATED_DIR / "res" / "furniture" / "country" / "tex" / "chair_1.png"
KITTY_MDL = CURATED_DIR / "res" / "clothes" / "default" / "kitty.mdl"
KITTY_TEX = CURATED_DIR / "res" / "clothes" / "default" / "tex" / "kitty.png"


def _uv_bounds(uvs: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    us = [u for u, _ in uvs]
    vs = [v for _, v in uvs]
    return (min(us), min(vs), max(us), max(vs))


def _tri_count(submeshes: list[list[int]]) -> int:
    return sum(len(s) // 3 for s in submeshes)


def test_static_chair_obj_round_trip(tmp_path: Path):
    orig = parse_smdl(CHAIR_MDL.read_bytes())
    obj_path = tmp_path / "chair_1.obj"
    mtl_path = tmp_path / "chair_1.mtl"
    out_mdl = tmp_path / "chair_1_rt.mdl"
    out_pm = tmp_path / "chair_1_rt.pm"

    smdl_to_obj(CHAIR_MDL, obj_path, texture_path=CHAIR_TEX)
    assert obj_path.is_file()
    assert mtl_path.is_file()
    assert not (tmp_path / "chair_1.skin.json").exists()

    mtl_text = mtl_path.read_text(encoding="utf-8")
    assert "map_Kd " in mtl_text
    assert "chair_1.png" in mtl_text

    # Confirm V was flipped for Blender
    vt_lines = [line for line in obj_path.read_text(encoding="utf-8").splitlines() if line.startswith("vt ")]
    assert len(vt_lines) == len(orig.uvs)
    u0_obj, v0_obj = (float(x) for x in vt_lines[0].split()[1:3])
    assert abs(u0_obj - orig.uvs[0][0]) < 1e-6
    assert abs(v0_obj - (1.0 - orig.uvs[0][1])) < 1e-6

    obj_to_smdl(obj_path, out_mdl, pm_path=out_pm, texture_rel="tex/chair_1.png")
    rt = parse_smdl(out_mdl.read_bytes())
    assert not rt.is_skinned
    assert len(rt.positions) == len(orig.positions)
    assert _tri_count(rt.submeshes) == _tri_count(orig.submeshes)

    for a, b in zip(_uv_bounds(orig.uvs), _uv_bounds(rt.uvs)):
        assert abs(a - b) < 1e-5
    for (p1, p2) in zip(orig.positions, rt.positions):
        assert all(abs(x - y) < 1e-5 for x, y in zip(p1, p2))

    # Verify .pm compiles and decompiles cleanly with accurate bounds
    pm_src = decompile_sk(str(out_pm))
    assert "chair_1_rt.mdl" in pm_src
    assert "tex/chair_1.png" in pm_src
    assert "toon.basic" in pm_src
    import re

    m = re.search(r"bnd = \[([^\]]+)\]", pm_src)
    assert m is not None
    pm_bnd = [float(x.strip()) for x in m.group(1).split(",")]
    expected_bnd = compute_bounds(rt.positions)
    for got, exp in zip(pm_bnd, expected_bnd):
        assert abs(got - exp) < 1e-5


def test_skinned_kitty_obj_round_trip(tmp_path: Path):
    orig = parse_smdl(KITTY_MDL.read_bytes())
    assert orig.is_skinned
    obj_path = tmp_path / "kitty.obj"
    skin_path = tmp_path / "kitty.skin.json"
    out_mdl = tmp_path / "kitty_rt.mdl"
    out_pm = tmp_path / "kitty_rt.pm"

    smdl_to_obj(KITTY_MDL, obj_path, texture_path=KITTY_TEX)
    assert obj_path.is_file()
    assert skin_path.is_file()

    skin = json.loads(skin_path.read_text(encoding="utf-8"))
    assert skin["bone_names"] == orig.bone_names
    assert len(skin["joints"]) == len(orig.positions)
    assert len(skin["weights"]) == len(orig.positions)

    obj_to_smdl(
        obj_path,
        out_mdl,
        pm_path=out_pm,
        texture_rel="tex/kitty.png",
        skin_json_path=skin_path,
    )
    rt = parse_smdl(out_mdl.read_bytes())
    assert rt.is_skinned
    assert rt.bone_names == orig.bone_names
    assert len(rt.positions) == len(orig.positions)
    assert _tri_count(rt.submeshes) == _tri_count(orig.submeshes)
    assert rt.blend_indices == orig.blend_indices
    assert rt.blend_weights == orig.blend_weights
    for bw in rt.blend_weights or []:
        assert sum(bw) == 255
    for a, b in zip(_uv_bounds(orig.uvs), _uv_bounds(rt.uvs)):
        assert abs(a - b) < 1e-4

    pm_src = decompile_sk(str(out_pm))
    assert "kitty_rt.mdl" in pm_src
    assert "tex/kitty.png" in pm_src


def test_obj_quads_missing_normals_and_nearest_skin_transfer(tmp_path: Path):
    # Quad OBJ with no normals (vn)
    obj_path = tmp_path / "quad.obj"
    obj_path.write_text(
        "\n".join([
            "v 0 0 0",
            "v 1 0 0",
            "v 1 1 0",
            "v 0 1 0",
            "vt 0 1",
            "vt 1 1",
            "vt 1 0",
            "vt 0 0",
            "f 1/1 2/2 3/3 4/4",
        ]) + "\n",
        encoding="utf-8",
    )
    # Skin JSON with different vertex count (triggers nearest-vertex transfer)
    skin_path = tmp_path / "quad.skin.json"
    skin_path.write_text(
        json.dumps({
            "bone_names": ["root", "tip"],
            "positions": [[0.0, 0.0, 0.0], [1.0, 1.0, 0.0]],
            "joints": [[0, 0, 0, 0], [1, 0, 0, 0]],
            "weights": [[255, 0, 0, 0], [200, 55, 0, 0]],
        }),
        encoding="utf-8",
    )
    out_mdl = tmp_path / "quad.mdl"
    obj_to_smdl(obj_path, out_mdl, skin_json_path=skin_path)
    parsed = parse_smdl(out_mdl.read_bytes())
    assert parsed.is_skinned
    assert len(parsed.positions) == 4
    assert _tri_count(parsed.submeshes) == 2  # quad fan-triangulated into 2 tris
    # V flipped: v_obj=1 -> v_smdl=0, v_obj=0 -> v_smdl=1
    assert abs(parsed.uvs[0][1] - 0.0) < 1e-4
    assert abs(parsed.uvs[2][1] - 1.0) < 1e-4
    # Smooth normals computed pointing +Z
    for nx, ny, nz in parsed.normals:
        assert abs(nx) < 1e-3 and abs(ny) < 1e-3 and nz > 0.99
    # Vertex 0 nearest to [0,0,0] -> bone 0, vertex 2 nearest to [1,1,0] -> bone 1
    assert parsed.blend_indices is not None
    assert parsed.blend_indices[0][0] == 0
    assert parsed.blend_indices[2][0] == 1


@pytest.mark.parametrize(
    ("mdl_path", "tex_path", "expect_skinned"),
    [
        (CHAIR_MDL, CHAIR_TEX, False),
        (KITTY_MDL, KITTY_TEX, True),
    ],
)
def test_glb_binary_and_round_trip(tmp_path: Path, mdl_path: Path, tex_path: Path, expect_skinned: bool):
    orig = parse_smdl(mdl_path.read_bytes())
    glb_path = tmp_path / f"{mdl_path.stem}.glb"
    out_mdl = tmp_path / f"{mdl_path.stem}_glb_rt.mdl"
    out_pm = tmp_path / f"{mdl_path.stem}_glb_rt.pm"

    smdl_to_glb(mdl_path, glb_path, texture_path=tex_path)
    raw = glb_path.read_bytes()

    # Validate binary GLB header & chunk framing
    magic, version, total_len = struct.unpack_from("<4sII", raw, 0)
    assert magic == GLB_MAGIC
    assert version == GLB_VERSION
    assert total_len == len(raw)

    json_len, json_type = struct.unpack_from("<II", raw, 12)
    assert json_type == GLB_CHUNK_JSON
    assert json_len % 4 == 0
    bin_off = 20 + json_len
    bin_len, bin_type = struct.unpack_from("<II", raw, bin_off)
    assert bin_type == GLB_CHUNK_BIN
    assert bin_len % 4 == 0
    assert bin_off + 8 + bin_len == len(raw)

    gltf, bin_data = parse_glb(glb_path)
    assert gltf["asset"]["version"] == "2.0"
    assert len(gltf["images"]) == 1
    img_bv = gltf["bufferViews"][gltf["images"][0]["bufferView"]]
    embedded = bin_data[img_bv["byteOffset"] : img_bv["byteOffset"] + img_bv["byteLength"]]
    assert embedded[:8] == b"\x89PNG\r\n\x1a\n"
    assert embedded == tex_path.read_bytes()
    assert gltf["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"]["index"] == 0

    skin_path = None
    if expect_skinned:
        obj_tmp = tmp_path / f"{mdl_path.stem}.obj"
        smdl_to_obj(mdl_path, obj_tmp)
        skin_path = tmp_path / f"{mdl_path.stem}.skin.json"

    glb_to_smdl(
        glb_path,
        out_mdl,
        pm_path=out_pm,
        texture_rel=f"tex/{tex_path.name}",
        skin_json_path=skin_path,
    )
    rt = parse_smdl(out_mdl.read_bytes())
    assert rt.is_skinned == expect_skinned
    assert len(rt.positions) == len(orig.positions)
    assert _tri_count(rt.submeshes) == _tri_count(orig.submeshes)
    for a, b in zip(_uv_bounds(orig.uvs), _uv_bounds(rt.uvs)):
        assert abs(a - b) < 1e-4

    pm_src = decompile_sk(str(out_pm))
    assert out_mdl.name in pm_src
    assert f"tex/{tex_path.name}" in pm_src


def test_glb_node_transform_and_missing_normals(tmp_path: Path):
    # Minimal GLB with translation [2, 3, -1] and no NORMAL accessor
    positions = struct.pack("<9f", 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
    uvs = struct.pack("<6f", 0.0, 0.0, 1.0, 0.0, 0.0, 1.0)
    bin_buf = bytearray(positions + uvs)
    while len(bin_buf) % 4:
        bin_buf.append(0)
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0, "translation": [2.0, 3.0, -1.0]}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "TEXCOORD_0": 1}}]}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3", "min": [0, 0, 0], "max": [1, 1, 0]},
            {"bufferView": 1, "componentType": 5126, "count": 3, "type": "VEC2"},
        ],
        "bufferViews": [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(positions)},
            {"buffer": 0, "byteOffset": len(positions), "byteLength": len(uvs)},
        ],
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    json_bytes = bytearray(json.dumps(gltf).encode("utf-8"))
    while len(json_bytes) % 4:
        json_bytes.extend(b" ")
    glb = (
        struct.pack("<4sII", GLB_MAGIC, GLB_VERSION, 12 + 8 + len(json_bytes) + 8 + len(bin_buf))
        + struct.pack("<II", len(json_bytes), GLB_CHUNK_JSON)
        + json_bytes
        + struct.pack("<II", len(bin_buf), GLB_CHUNK_BIN)
        + bin_buf
    )
    glb_path = tmp_path / "xform.glb"
    glb_path.write_bytes(glb)
    out_mdl = tmp_path / "xform.mdl"
    glb_to_smdl(glb_path, out_mdl)
    parsed = parse_smdl(out_mdl.read_bytes())
    assert len(parsed.positions) == 3
    assert abs(parsed.positions[0][0] - 2.0) < 1e-5
    assert abs(parsed.positions[0][1] - 3.0) < 1e-5
    assert abs(parsed.positions[0][2] - (-1.0)) < 1e-5
    assert parsed.normals[0][2] > 0.99


def test_cli_end_to_end(tmp_path: Path):
    obj_path = tmp_path / "c.obj"
    glb_path = tmp_path / "c.glb"
    mdl1 = tmp_path / "c1.mdl"
    pm1 = tmp_path / "c1.pm"
    mdl2 = tmp_path / "c2.mdl"
    pm2 = tmp_path / "c2.pm"

    assert cli_main(["export-obj", str(CHAIR_MDL), str(obj_path), "--texture", str(CHAIR_TEX)]) == 0
    assert cli_main(["export-glb", str(CHAIR_MDL), str(glb_path), "--texture", str(CHAIR_TEX)]) == 0
    assert cli_main([
        "import-obj", str(obj_path), str(mdl1),
        "--pm", str(pm1), "--texture-rel", "tex/c.png", "--tec", "toon.basic",
    ]) == 0
    assert cli_main([
        "import-glb", str(glb_path), str(mdl2),
        "--pm", str(pm2), "--texture-rel", "tex/c.png", "--tec", "custom.shader",
    ]) == 0

    assert parse_smdl(mdl1.read_bytes()).positions
    assert parse_smdl(mdl2.read_bytes()).positions
    assert "toon.basic" in decompile_sk(str(pm1))
    assert "custom.shader" in decompile_sk(str(pm2))
