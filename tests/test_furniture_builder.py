"""Unit tests for tools.assets.furniture_builder and generated furniture assets."""
from __future__ import annotations

import io
import math
import re
from pathlib import Path

import pytest
from PIL import Image

from tools.assets.furniture_builder import (
    FURNITURE_BY_ID,
    FURNITURE_SPECS,
    build_furniture_mesh,
    generate_furniture_assets,
)
from tools.assets.smdl_builder import SmdlMesh, compute_bounds, parse_smdl
from tools.build.build_apk import load_curated_entities
from tools.squirrel.sk_decompiler import decompile_sk

REPO_ROOT = Path(__file__).resolve().parent.parent
CURATED_DIR = REPO_ROOT / "tools" / "assets" / "curated"
FURN_CONF = REPO_ROOT / "decompiled" / "tree" / "project" / "conf" / "furnitures.conf.sq"

EXPECTED_IDS = {
    # Tier 1 (10)
    10806, 8401, 1703, 8407, 8402, 8403, 5405, 8207, 8405, 812,
    # Tier 2 (15)
    10201, 8009, 907, 11201, 9001, 5702, 5701, 1713, 14205, 8005,
    1711, 10801, 12602, 8502, 9504,
}


def _check_ccw_winding(mesh: SmdlMesh) -> None:
    ccw = 0
    cw = 0
    for sub in mesh.submeshes:
        assert len(sub) > 0 and len(sub) % 3 == 0
        for i in range(0, len(sub), 3):
            a, b, c = mesh.positions[sub[i]], mesh.positions[sub[i + 1]], mesh.positions[sub[i + 2]]
            e1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            e2 = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
            cx = e1[1] * e2[2] - e1[2] * e2[1]
            cy = e1[2] * e2[0] - e1[0] * e2[2]
            cz = e1[0] * e2[1] - e1[1] * e2[0]
            na, nb, nc = mesh.normals[sub[i]], mesh.normals[sub[i + 1]], mesh.normals[sub[i + 2]]
            dot = cx * (na[0] + nb[0] + nc[0]) + cy * (na[1] + nb[1] + nc[1]) + cz * (na[2] + nb[2] + nc[2])
            if dot > 1e-10:
                ccw += 1
            elif dot < -1e-10:
                cw += 1
    assert ccw > 0
    assert cw == 0, f"Found {cw} inverted (CW) triangles out of {ccw + cw}"


def test_furniture_spec_table_complete_and_unique():
    assert len(FURNITURE_SPECS) == 25
    assert {s.fid for s in FURNITURE_SPECS} == EXPECTED_IDS
    assert len({s.rel_pm for s in FURNITURE_SPECS}) == 25


@pytest.mark.skipif(not FURN_CONF.is_file(), reason="decompiled furnitures.conf.sq missing")
def test_furniture_specs_match_conf_paths_and_grid_sizes():
    text = FURN_CONF.read_text(encoding="utf-8")
    for spec in FURNITURE_SPECS:
        m = re.search(rf"furniture_settings\[{spec.fid}\]\s*<-\s*FurnitureSetting\(\{{(.*?)\}}\)", text, re.S)
        assert m is not None, f"Missing furniture_settings[{spec.fid}]"
        body = m.group(1)
        view_m = re.search(r'view_list\s*=\s*\["([^"]+)"', body)
        w_m = re.search(r"\bsize_w\s*=\s*([0-9.]+)", body)
        d_m = re.search(r"\bsize_d\s*=\s*([0-9.]+)", body)
        assert view_m is not None and view_m.group(1) == "/" + spec.rel_pm
        assert w_m is not None and abs(float(w_m.group(1)) - spec.size_w) < 1e-6
        assert d_m is not None and abs(float(d_m.group(1)) - spec.size_d) < 1e-6


@pytest.mark.parametrize("fid", sorted(EXPECTED_IDS))
def test_furniture_asset_bundle_valid(fid: int, tmp_path: Path):
    spec = FURNITURE_BY_ID[fid]
    bundle = generate_furniture_assets(spec)
    rel_pm = Path("res/furniture") / spec.rel_pm
    stem = rel_pm.stem
    mdl_key = (rel_pm.parent / f"{stem}.mdl").as_posix()
    pm_key = rel_pm.as_posix()
    tex_key = (rel_pm.parent / "tex" / f"{stem}.png").as_posix()
    icon_key = f"image/icon/furniture/{fid}_0.png"
    assert set(bundle.keys()) == {mdl_key, pm_key, tex_key, icon_key}

    # 1. Parse static .mdl strictly and check invariants
    mdl_raw = bundle[mdl_key]
    assert mdl_raw[:4] == b"SMDL"
    parsed = parse_smdl(mdl_raw)
    assert not parsed.is_skinned
    assert parsed.bone_names == [""]
    assert len(parsed.streams_meta) == 3
    assert parsed.streams_meta[0].stride == 32
    _check_ccw_winding(parsed)

    for x, y, z in parsed.positions:
        assert math.isfinite(x) and math.isfinite(y) and math.isfinite(z)
    for u, v in parsed.uvs:
        assert 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0

    xs = [p[0] for p in parsed.positions]
    ys = [p[1] for p in parsed.positions]
    zs = [p[2] for p in parsed.positions]
    cx, _cy, cz, _hx, _hy, _hz = compute_bounds(parsed.positions)
    assert min(ys) >= -1e-5, f"{fid} dips below floor: min_y={min(ys)}"
    assert abs(cx) < 0.20, f"{fid} not centered in X: cx={cx}"
    assert abs(cz) < 0.20, f"{fid} not centered in Z: cz={cz}"
    assert max(xs) - min(xs) > 0.2
    assert max(zs) - min(zs) > 0.2
    if spec.kind == "rug":
        assert 0.005 <= min(ys) <= 0.02
        assert max(ys) <= 0.055
    else:
        assert max(ys) >= 0.60

    # 2. Decompile .pm and check descriptor fields & bnd accuracy
    pm_path = tmp_path / f"{stem}.pm"
    pm_path.write_bytes(bundle[pm_key])
    pm_src = decompile_sk(str(pm_path))
    assert f'modeldata = "{stem}.mdl"' in pm_src
    assert f'texture0 = "tex/{stem}.png"' in pm_src
    assert 'tec = "toon.basic"' in pm_src
    bnd_m = re.search(r"bnd\s*=\s*\[([^\]]+)\]", pm_src)
    assert bnd_m is not None
    pm_bnd = [float(v.strip()) for v in bnd_m.group(1).split(",")]
    ref_bnd = compute_bounds(parsed.positions)
    for a, b in zip(pm_bnd, ref_bnd):
        assert abs(a - b) < 1e-4

    # 3. Validate 256x256 texture & 128x128 icon PNGs
    tex_im = Image.open(io.BytesIO(bundle[tex_key])).convert("RGBA")
    assert tex_im.size == (256, 256)
    assert tex_im.getbbox() is not None

    icon_im = Image.open(io.BytesIO(bundle[icon_key])).convert("RGBA")
    assert icon_im.size == (128, 128)
    bbox = icon_im.getbbox()
    assert bbox is not None
    # Icon should fill the canvas cleanly while keeping transparent corners
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    assert max(bw, bh) >= 80 and min(bw, bh) >= 24
    assert icon_im.getpixel((0, 0))[3] == 0
    assert icon_im.getpixel((127, 127))[3] == 0


def test_curated_furniture_files_on_disk_and_compact():
    if not (CURATED_DIR / "res" / "furniture").is_dir():
        pytest.skip("curated furniture assets have not been generated yet")
    total_bytes = 0
    count = 0
    for spec in FURNITURE_SPECS:
        rel_pm = Path("res/furniture") / spec.rel_pm
        stem = rel_pm.stem
        paths = [
            CURATED_DIR / rel_pm.parent / f"{stem}.mdl",
            CURATED_DIR / rel_pm,
            CURATED_DIR / rel_pm.parent / "tex" / f"{stem}.png",
            CURATED_DIR / "image" / "icon" / "furniture" / f"{spec.fid}_0.png",
        ]
        for p in paths:
            assert p.is_file(), f"Missing curated furniture file: {p}"
            total_bytes += p.stat().st_size
            count += 1
        # Verify on-disk .mdl parses cleanly
        parse_smdl(paths[0].read_bytes())

    assert count == 100
    assert total_bytes < 1_500_000, f"Furniture assets exceed compact budget: {total_bytes} bytes"

    # Confirm build_apk.load_curated_entities picks them all up
    loaded = {vpath for vpath, _data in load_curated_entities(CURATED_DIR)}
    for spec in FURNITURE_SPECS:
        assert f"/project/res/furniture/{spec.rel_pm}" in loaded
        assert f"/project/image/icon/furniture/{spec.fid}_0.png" in loaded
