"""Unit tests for tools.assets.smdl_builder and curated asset loading."""
from __future__ import annotations

import math
import struct
import tempfile
from pathlib import Path

import pytest

from tools.assets.smdl_builder import (
    CHARACTER_SPECS,
    SCENE01_BONES,
    SCENE01_BONES_KIKI,
    SCENE01_BONE_NAMES,
    SmdlMesh,
    UV_ZONES,
    build_character_body,
    build_hand_mesh,
    build_pm_source,
    compute_bounds,
    encode_pm,
    extract_smot_skeleton,
    generate_all_characters,
    generate_alternate_costumes,
    generate_character_assets,
    parse_smdl,
    write_smdl,
)
from tools.build.build_apk import load_curated_entities
from tools.squirrel.sk_decompiler import decompile_sk

REPO_ROOT = Path(__file__).resolve().parent.parent
EXTRACTED_0 = REPO_ROOT / "extracted" / "0-0111"


def _check_ccw_winding(mesh: SmdlMesh) -> None:
    ccw = 0
    cw = 0
    degen = 0
    for sub in mesh.submeshes:
        assert len(sub) > 0 and len(sub) % 3 == 0
        for i in range(0, len(sub), 3):
            a, b, c = mesh.positions[sub[i]], mesh.positions[sub[i + 1]], mesh.positions[sub[i + 2]]
            e1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            e2 = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            cx = e1[1] * e2[2] - e1[2] * e2[1]
            cy = e1[2] * e2[0] - e1[0] * e2[2]
            cz = e1[0] * e2[1] - e1[1] * e2[0]
            area2 = math.sqrt(cx * cx + cy * cy + cz * cz)
            if area2 < 1e-10:
                degen += 1
                continue
            na, nb, nc = mesh.normals[sub[i]], mesh.normals[sub[i + 1]], mesh.normals[sub[i + 2]]
            dot = cx * (na[0] + nb[0] + nc[0]) + cy * (na[1] + nb[1] + nc[1]) + cz * (na[2] + nb[2] + nc[2])
            if dot > 1e-10:
                ccw += 1
            elif dot < -1e-10:
                cw += 1
    assert ccw > 0
    assert degen == 0, f"Found {degen} degenerate zero-area triangles"
    assert cw == 0, f"Found {cw} inverted (CW) triangles out of {ccw + cw}"


def _point_in_tri_xz(px: float, pz: float, a: tuple[float, float, float], b: tuple[float, float, float], c: tuple[float, float, float]) -> float | None:
    """Return hit Y if vertical ray at (px, pz) intersects triangle (a, b, c), else None."""
    ax, ay, az = a
    bx, by, bz = b
    cx, cy, cz = c
    v0x, v0z = cx - ax, cz - az
    v1x, v1z = bx - ax, bz - az
    v2x, v2z = px - ax, pz - az
    denom = v0x * v1z - v1x * v0z
    if abs(denom) < 1e-12:
        return None
    inv = 1.0 / denom
    u = (v2x * v1z - v1x * v2z) * inv
    v = (v0x * v2z - v2x * v0z) * inv
    if u >= -1e-6 and v >= -1e-6 and (u + v) <= 1.0 + 1e-6:
        return ay + u * (cy - ay) + v * (by - ay)
    return None


def test_scene01_bone_hierarchy_valid():
    assert len(SCENE01_BONES) == 16
    assert SCENE01_BONES[0].name == "Rig_charaBodyRoot"
    assert SCENE01_BONES[0].parent == -1
    for i, b in enumerate(SCENE01_BONES):
        assert b.index == i
        assert -1 <= b.parent < i


@pytest.mark.skipif(not (EXTRACTED_0 / "14.smot").is_file(), reason="extracted 0-0111 fixtures missing")
def test_extract_smot_skeleton_matches_constants():
    bones_default = extract_smot_skeleton(EXTRACTED_0 / "14.smot")
    assert bones_default == list(SCENE01_BONES)
    bones_kiki = extract_smot_skeleton(EXTRACTED_0 / "16.smot")
    assert bones_kiki == list(SCENE01_BONES_KIKI)


@pytest.mark.skipif(not EXTRACTED_0.is_dir(), reason="extracted 0-0111 fixtures missing")
def test_parse_all_extracted_smdl_files():
    smdl_files = sorted(EXTRACTED_0.glob("*.smdl"))
    assert len(smdl_files) >= 300
    for path in smdl_files:
        mesh = parse_smdl(path.read_bytes())
        assert len(mesh.positions) > 0
        assert len(mesh.normals) == len(mesh.positions)
        assert len(mesh.uvs) == len(mesh.positions)
        assert len(mesh.submeshes) >= 1
        assert len(mesh.bone_names) >= 1


def test_static_smdl_round_trip():
    tri = SmdlMesh(
        positions=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)],
        normals=[(0.0, 0.0, 1.0)] * 3,
        uvs=[(0.0, 0.0), (1.0, 0.0), (0.0, 1.0)],
        submeshes=[[0, 1, 2]],
        bone_names=[""],
    )
    raw = write_smdl(tri)
    assert raw[:4] == b"SMDL"
    parsed = parse_smdl(raw)
    assert not parsed.is_skinned
    assert len(parsed.streams_meta) == 3
    assert parsed.streams_meta[0].stride == 32
    assert parsed.bone_names == [""]
    assert parsed.submeshes == [[0, 1, 2]]
    for (a, b) in zip(tri.positions, parsed.positions):
        assert all(abs(x - y) < 1e-6 for x, y in zip(a, b))
    for (a, b) in zip(tri.uvs, parsed.uvs):
        assert all(abs(x - y) < 1e-6 for x, y in zip(a, b))


@pytest.mark.parametrize("char_key", sorted(CHARACTER_SPECS.keys()))
def test_character_body_and_hands_round_trip(char_key: str):
    assets = generate_character_assets(char_key)
    expected_keys = {
        f"res/clothes/default/{char_key}.mdl",
        f"res/clothes/default/{char_key}.pm",
        f"res/hand/{char_key}/paR.mdl",
        f"res/hand/{char_key}/paR.pm",
        f"res/hand/{char_key}/paL.mdl",
        f"res/hand/{char_key}/paL.pm",
    }
    assert set(assets.keys()) == expected_keys

    # Body MDL validation
    body = parse_smdl(assets[f"res/clothes/default/{char_key}.mdl"])
    assert body.is_skinned
    assert len(body.streams_meta) == 5
    assert body.streams_meta[0].stride == 36
    assert tuple(body.bone_names) == SCENE01_BONE_NAMES
    assert len(body.submeshes) == 1
    assert 400 <= len(body.positions) <= 4000
    assert body.blend_indices is not None and body.blend_weights is not None
    for bi, bw in zip(body.blend_indices, body.blend_weights):
        assert all(0 <= idx < len(SCENE01_BONE_NAMES) for idx in bi)
        assert sum(bw) == 255
    for u, v in body.uvs:
        assert 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0
    _check_ccw_winding(body)

    # Smooth multi-bone LBS skinning check across waist/shoulders/hips/limbs
    multi_bone_verts = sum(1 for bw in body.blend_weights if sum(1 for w in bw if w > 0) > 1)
    assert multi_bone_verts >= 500, f"{char_key} expected smooth multi-bone weights, got {multi_bone_verts}"
    used_bones = {
        body.bone_names[idx]
        for bi, bw in zip(body.blend_indices, body.blend_weights)
        for idx, wt in zip(bi, bw)
        if wt > 0
    }
    for req_bone in ("body", "hip", "face", "arm1_L", "arm1_R", "arm2_L", "arm2_R", "hand_L", "hand_R", "leg1_L", "leg1_R", "leg2_L", "leg2_R"):
        assert req_bone in used_bones, f"{char_key} missing skin influence for {req_bone}"

    # Top-down crown watertightness raycast: every ray near the head pole must hit an outward +Y face
    spec = CHARACTER_SPECS[char_key]
    hcx, hcy, hcz = spec.head_center
    hrx, hry, hrz = spec.head_radii
    pole_z = hcz + spec.head_tilt_x * hry
    crown_tris = []
    for sub in body.submeshes:
        for ti in range(0, len(sub), 3):
            ia, ib, ic = sub[ti], sub[ti + 1], sub[ti + 2]
            pa, pb, pc = body.positions[ia], body.positions[ib], body.positions[ic]
            if max(pa[1], pb[1], pc[1]) < hcy + hry * 0.70:
                continue
            e1 = (pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2])
            e2 = (pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2])
            ny = e1[2] * e2[0] - e1[0] * e2[2]
            crown_tris.append((pa, pb, pc, ny))
    for fx in (-0.25, -0.10, 0.0, 0.10, 0.25):
        for fz in (-0.25, -0.10, 0.0, 0.10, 0.25):
            rx = hcx + fx * hrx
            rz = pole_z + fz * hrz
            best_y = -1e9
            best_ny = 0.0
            for pa, pb, pc, ny in crown_tris:
                hy = _point_in_tri_xz(rx, rz, pa, pb, pc)
                if hy is not None and hy > best_y:
                    best_y = hy
                    best_ny = ny
            assert best_y > hcy + hry * 0.75, f"{char_key} crown hole at ({rx:.3f}, {rz:.3f}): best_y={best_y:.3f}"
            assert best_ny > 0.0, f"{char_key} crown inverted face at ({rx:.3f}, {rz:.3f}): ny={best_ny:.5f}"

    # Hands paR/paL validation
    hu0, hv0, hu1, hv1 = UV_ZONES["hand"]
    for side in ("R", "L"):
        hand = parse_smdl(assets[f"res/hand/{char_key}/pa{side}.mdl"])
        assert hand.is_skinned
        assert len(hand.submeshes) == 1
        assert hand.bone_names == [f"hand_{side}"]
        assert hand.blend_indices is not None and hand.blend_weights is not None
        for bi, bw in zip(hand.blend_indices, hand.blend_weights):
            assert bi[0] == 0 and sum(bw) == 255
        for u, v in hand.uvs:
            assert hu0 <= u <= hu1 and hv0 <= v <= hv1, f"{char_key} pa{side} UV out of hand zone: {(u, v)}"
        _check_ccw_winding(hand)

    # `.pm` bytecode validation via sk_decompiler
    for rel, expected_mdl in (
        (f"res/clothes/default/{char_key}.pm", f"{char_key}.mdl"),
        (f"res/hand/{char_key}/paR.pm", "paR.mdl"),
        (f"res/hand/{char_key}/paL.pm", "paL.mdl"),
    ):
        pm_bytes = assets[rel]
        assert pm_bytes[:2] == b"\xfa\xfa"
        with tempfile.NamedTemporaryFile(suffix=".sk.bin") as tmp:
            tmp.write(pm_bytes)
            tmp.flush()
            dec = decompile_sk(tmp.name)
        assert f'modeldata = "{expected_mdl}"' in dec
        assert 'tec = "toon.basic"' in dec
        assert "texgen" in dec
        assert f"{char_key}.png" in dec


@pytest.mark.skipif(not (EXTRACTED_0 / "193.smdl").is_file(), reason="extracted face fixtures missing")
def test_kitty_head_sits_behind_real_face_eyes():
    spec = CHARACTER_SPECS["kitty"]
    cx, cy, cz = spec.head_center
    rx, ry, rz = spec.head_radii
    # Measured default eye centers of kitty_face.mdl (193.smdl): (+0.40, 1.22, -0.47) & (-0.40, 1.22, -0.47)
    for ex in (0.40, -0.40):
        ey, ez = 1.22, -0.47
        inside = 1.0 - ((ex - cx) / rx) ** 2 - ((ey - cy) / ry) ** 2
        assert inside > 0.0
        head_z_at_eye = cz - rz * math.sqrt(inside)
        # Since -Z is front, head_z must be greater (further back) than eye_z
        assert head_z_at_eye > ez + 0.015, f"head clips eye: head_z={head_z_at_eye:.3f} vs eye_z={ez:.3f}"


def test_encode_pm_with_motiondata_and_bounds():
    pts = [(-1.0, 0.0, -0.5), (1.0, 2.0, 0.5)]
    bnd = compute_bounds(pts)
    assert bnd == (0.0, 1.0, 0.0, 1.0, 1.0, 0.5)
    src = build_pm_source("test.mdl", "tex/test.png", "test_mt", bnd, motiondata="scene01.mot")
    assert 'motiondata = "scene01.mot"' in src
    blob = encode_pm("test.mdl", "tex/test.png", "test_mt", bnd, motiondata="scene01.mot")
    assert blob[:2] == b"\xfa\xfa"
    data_sz, num_str = struct.unpack_from(">IH", blob, 2)
    assert len(blob) > 8 + data_sz
    assert num_str > 0


def test_generate_all_characters_and_load_curated_entities(tmp_path: Path):
    files = generate_all_characters(tmp_path)
    assert len(files) == 11 * 6
    # Add a PNG and an unrelated file to confirm filtering
    png_path = tmp_path / "res" / "clothes" / "default" / "tex" / "kitty.png"
    png_path.parent.mkdir(parents=True, exist_ok=True)
    png_bytes = b"\x89PNG\r\n\x1a\nfake"
    png_path.write_bytes(png_bytes)
    (tmp_path / "README.txt").write_text("ignore me", encoding="utf-8")

    entities = load_curated_entities(tmp_path)
    entity_map = dict(entities)
    assert len(entities) == 11 * 6 + 1
    assert "/project/README.txt" not in entity_map
    assert entity_map["/project/res/clothes/default/tex/kitty.png"] == png_bytes
    assert "/project/res/clothes/default/kitty.mdl" in entity_map
    assert "/project/res/clothes/default/kitty.pm" in entity_map
    assert "/project/res/hand/kitty/paR.mdl" in entity_map
    assert "/project/res/hand/kitty/paL.pm" in entity_map
    # Verify deterministic sorted order
    assert [vp for vp, _ in entities] == sorted(vp for vp, _ in entities)


def test_generate_alternate_costumes(tmp_path: Path):
    tex_blue = tmp_path / "res" / "clothes" / "Tshirt_simple_blue" / "tex" / "kitty_blue.png"
    tex_face = tmp_path / "res" / "clothes" / "Tshirt_kyaraface" / "tex" / "cinnamon.png"
    tex_default = tmp_path / "res" / "clothes" / "default" / "tex" / "kitty.png"
    for p in (tex_blue, tex_face, tex_default):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"\x89PNG\r\n\x1a\nfake")

    files = generate_alternate_costumes(tmp_path)
    assert set(files.keys()) == {
        "res/clothes/Tshirt_simple_blue/kitty.mdl",
        "res/clothes/Tshirt_simple_blue/kitty.pm",
        "res/clothes/Tshirt_kyaraface/cinnamon.mdl",
        "res/clothes/Tshirt_kyaraface/cinnamon.pm",
    }
    for rel_mdl, rel_pm, expected_mdl, expected_tex in (
        ("res/clothes/Tshirt_simple_blue/kitty.mdl", "res/clothes/Tshirt_simple_blue/kitty.pm", "kitty.mdl", "tex/kitty_blue.png"),
        ("res/clothes/Tshirt_kyaraface/cinnamon.mdl", "res/clothes/Tshirt_kyaraface/cinnamon.pm", "cinnamon.mdl", "tex/cinnamon.png"),
    ):
        assert files[rel_mdl][:4] == b"SMDL"
        parse_smdl(files[rel_mdl])
        pm_bytes = files[rel_pm]
        assert pm_bytes[:2] == b"\xfa\xfa"
        with tempfile.NamedTemporaryFile(suffix=".sk.bin") as tmp:
            tmp.write(pm_bytes)
            tmp.flush()
            dec = decompile_sk(tmp.name)
        assert f'modeldata = "{expected_mdl}"' in dec
        assert f'texture0 = "{expected_tex}"' in dec
        assert 'tec = "toon.basic"' in dec
