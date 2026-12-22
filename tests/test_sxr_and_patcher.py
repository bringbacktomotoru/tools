"""Tests for SXR repacker, .sk string table patcher, and URL patching."""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SXR_DIR = ROOT / ".cache" / "sxr"

from tools.assets.sxr_extract import decode_trailer, decrypt_entity, extract_sxr, parse_entities, read_u32_be, read_u64_be
from tools.assets.sxr_pack import (
    append_entities_to_sxr,
    decompress_data,
    parse_trailer_full,
    register_pkg_entries,
    repack_sxr,
)
from tools.build.build_apk import (
    CURATED_ASSETS_DIR,
    _update_pkg_json,
    load_curated_entities,
    patch_sakana_proj,
    patch_sk_strings,
    patch_sxr_bundle,
)
from tools.squirrel.patch import (
    apply_debug_patch,
    patch_furniture_hitbox_min_size,
    patch_missing_pm_fallback,
)
from tools.squirrel.sk_encoder import encode_sk
from tools.squirrel.sk_decompiler import Decompiler
from tools.squirrel.sk_parser import parse_func_data, parse_header


@pytest.mark.parametrize("compression", ["none", "zlib", "lz4"])
@pytest.mark.parametrize("encrypt", [False, True])
def test_sxr_repack_extract_roundtrip(tmp_path, compression, encrypt):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    sample_files = {
        "alpha.txt": b"hello tomotoru world " * 20,
        "beta.bin": bytes(range(256)) * 4,
    }
    for name, content in sample_files.items():
        (src_dir / name).write_bytes(content)

    out_sxr = tmp_path / "bundle.sxr"
    repack_sxr(str(src_dir), str(out_sxr), compression=compression, encrypt=encrypt)

    ext_dir = tmp_path / "extracted"
    assert extract_sxr(str(out_sxr), str(ext_dir))

    # Verify extracted contents match originals
    extracted_blobs = {p.name: p.read_bytes() for p in ext_dir.iterdir() if p.is_file()}
    assert len(extracted_blobs) == len(sample_files)
    for orig_name, orig_bytes in sample_files.items():
        matches = [b for k, b in extracted_blobs.items() if k.startswith(orig_name)]
        assert matches == [orig_bytes]


def test_patch_sk_strings_preserves_string_table_indices():
    src_1 = SXR_DIR / "1-011b.sxr"
    if not src_1.exists():
        pytest.skip(".cache/sxr/1-011b.sxr not present")

    orig_bytes = _read_sxr_entity(src_1, "194")
    _, orig_code, orig_strs = parse_header(orig_bytes)

    new_url = "http://127.0.0.1:5000"
    patched_bytes, count = patch_sk_strings(
        orig_bytes,
        {
            "http://13.113.101.2:8080": new_url,
            "http://52.194.165.198:8080": new_url,
        },
    )
    assert count == 2

    _, new_code, new_strs = parse_header(patched_bytes)
    assert new_code == orig_code
    assert len(new_strs) == len(orig_strs)
    assert new_strs[1] == new_url
    assert new_strs[3] == new_url
    # Critical: subsequent indices must NOT shift!
    assert new_strs[4] == "CMD_URL"
    assert new_strs[5] == "/app_kitty"
    assert new_strs[7] == "/entrance"
    assert new_strs[9] == "/main"
    assert new_strs[11] == "/report"


def test_patch_sxr_bundle_real_bundles(tmp_path):
    mock_url = "http://127.0.0.1:5000"

    # 1. Patch 1-011b.sxr (entity 194)
    src_1 = SXR_DIR / "1-011b.sxr"
    if src_1.exists():
        dst_1 = tmp_path / "1-011b.sxr"
        dst_1.write_bytes(src_1.read_bytes())
        assert patch_sxr_bundle(dst_1, mock_url) == 2

        # Verify entity 194 inside patched bundle
        raw = dst_1.read_bytes()
        to, tl = read_u64_be(raw, 10), read_u32_be(raw, 18)
        ents = parse_entities(decode_trailer(to, tl, raw[to : to + tl]), raw)
        ent_194 = next(e for e in ents if e["name"] == "194")
        payload = raw[ent_194["data_offset"] : ent_194["data_offset"] + ent_194["data_size"]]
        plain = decrypt_entity("194", payload)
        _, _, strs = parse_header(plain)
        assert strs[1] == mock_url
        assert strs[3] == mock_url
        assert strs[5] == "/app_kitty"

    # 2. Patch main.sxr (LZ4-compressed sakana.proj)
    src_main = SXR_DIR / "main.sxr"
    if src_main.exists():
        dst_main = tmp_path / "main.sxr"
        dst_main.write_bytes(src_main.read_bytes())
        assert patch_sxr_bundle(dst_main, mock_url) == 3

        raw = dst_main.read_bytes()
        to, tl = read_u64_be(raw, 10), read_u32_be(raw, 18)
        ents = parse_entities(decode_trailer(to, tl, raw[to : to + tl]), raw)
        ent_proj = next(e for e in ents if e["name"] == "sakana.proj")
        payload = raw[ent_proj["data_offset"] : ent_proj["data_offset"] + ent_proj["data_size"]]
        plain = decompress_data(
            decrypt_entity("sakana.proj", payload),
            ent_proj["compression"],
            ent_proj["decompressed_size"],
        ).decode("utf-8")
        assert f'"{mock_url}"' in plain
        assert f'"{mock_url}/dl"' in plain
        assert "download.tomotoru.cyberstep.com" not in plain
        assert "52.69.85.104" not in plain


def test_patch_sakana_proj():
    sample = (
        b'{"serverurl":"http://52.69.85.104:8080",'
        b'"pkgurl":"http://download.tomotoru.cyberstep.com/bin/main",'
        b'"inspect_pkgurl":"http://download.tomotoru.cyberstep.com/bin/bin_inspect"}'
    )
    out, count = patch_sakana_proj(sample, "http://10.0.2.2:5000")
    assert count == 3
    assert b"http://10.0.2.2:5000" in out
    assert b"http://10.0.2.2:5000/dl" in out


def test_patched_offline_apk_integrity():
    """Verify the built offline APK's manifest checksums, SXR endpoints, and DNS fix."""
    import hashlib
    import json
    import zipfile

    apk_path = ROOT / "dist" / "tomotoru-offline.apk"
    if not apk_path.exists():
        pytest.skip("dist/tomotoru-offline.apk not built")

    with zipfile.ZipFile(apk_path, "r") as z:
        assert z.read("lib/arm64-v8a/libsakanagl.so")[0x16ABF8:0x16ABFC] == bytes.fromhex("2c000014")
        assert z.read("lib/armeabi-v7a/libsakanagl.so")[0x139338:0x13933C] == bytes.fromhex("250000ea")

        pkg = json.loads(z.read("assets/sxr/pkg.json"))
        checks = [("main.sxr", pkg["mainsxr"]["md5"], pkg["mainsxr"]["size"])] + [
            (f"{x['sxrname']}-0{x['version']:x}.sxr", x["md5"], x["size"])
            for x in pkg["sxrlist"]
            if x["sxrname"] in ("1", "0", "5")
        ]
        for fn, expected_md5, expected_size in checks:
            raw = z.read(f"assets/sxr/{fn}")
            assert len(raw) == expected_size, f"{fn} size mismatch"
            assert hashlib.md5(raw).hexdigest().upper() == expected_md5, f"{fn} md5 mismatch"

        # Verify 194 inside 1-011b.sxr
        r1 = z.read("assets/sxr/1-011b.sxr")
        to, tl = read_u64_be(r1, 10), read_u32_be(r1, 18)
        e194 = next(
            e for e in parse_entities(decode_trailer(to, tl, r1[to : to + tl]), r1) if e["name"] == "194"
        )
        strs = parse_header(
            decrypt_entity("194", r1[e194["data_offset"] : e194["data_offset"] + e194["data_size"]])
        )[2]
        assert "http://127.0.0.1:18080" in strs
        assert "http://13.113.101.2:8080" not in strs
        assert "http://52.194.165.198:8080" not in strs
        assert "/app_kitty" in strs

        # Verify sakana.proj inside main.sxr
        rm = z.read("assets/sxr/main.sxr")
        to, tl = read_u64_be(rm, 10), read_u32_be(rm, 18)
        ep = next(
            e for e in parse_entities(decode_trailer(to, tl, rm[to : to + tl]), rm)
            if e["name"] == "sakana.proj"
        )
        proj = decompress_data(
            decrypt_entity("sakana.proj", rm[ep["data_offset"] : ep["data_offset"] + ep["data_size"]]),
            ep["compression"],
            ep["decompressed_size"],
        ).decode("utf-8")
        assert "http://127.0.0.1:18080" in proj
        assert "download.tomotoru.cyberstep.com" not in proj


def _read_sxr_entity(sxr_path: Path, entity_name: str) -> bytes:
    raw = sxr_path.read_bytes()
    to, tl = read_u64_be(raw, 10), read_u32_be(raw, 18)
    ents = parse_entities(decode_trailer(to, tl, raw[to : to + tl]), raw)
    ent = next(e for e in ents if e["name"] == entity_name)
    payload = raw[ent["data_offset"] : ent["data_offset"] + ent["data_size"]]
    decrypted = decrypt_entity(entity_name, payload)
    if ent["compression"] != 0:
        return decompress_data(decrypted, ent["compression"], ent["decompressed_size"])
    return decrypted


def _decompile_sk(sk_bytes: bytes) -> str:
    _, token_data, strings = parse_header(sk_bytes)
    return Decompiler(parse_func_data(token_data, strings), strings).decompile()


def test_normal_mode_leaves_squirrel_logic_untouched(tmp_path):
    """Normal mode (debug=False) must only patch URLs and leave all Squirrel logic scripts untouched."""
    src_1 = SXR_DIR / "1-011b.sxr"
    src_main = SXR_DIR / "main.sxr"
    if not src_1.exists() or not src_main.exists():
        pytest.skip("sxr/1-011b.sxr or sxr/main.sxr not present")

    mock_url = "http://127.0.0.1:5000"
    dst_1 = tmp_path / "1-011b.sxr"
    dst_main = tmp_path / "main.sxr"
    dst_1.write_bytes(src_1.read_bytes())
    dst_main.write_bytes(src_main.read_bytes())

    assert patch_sxr_bundle(dst_1, mock_url, debug=False) == 2
    assert patch_sxr_bundle(dst_main, mock_url, debug=False) == 3

    # All non-URL scripts in 1-011b.sxr must be byte-for-byte identical to original
    for name in ("114", "129", "158", "267", "270", "384"):
        assert _read_sxr_entity(dst_1, name) == _read_sxr_entity(src_1, name), (
            f"Normal mode unexpectedly modified {name}.sk"
        )

    # SK3DObject.sk in main.sxr must be byte-for-byte identical to original
    assert _read_sxr_entity(dst_main, "SK3DObject.sk") == _read_sxr_entity(src_main, "SK3DObject.sk")

    # 194.sk must have URLs patched, but ENABLE_AR logic left untouched
    src_194 = _decompile_sk(_read_sxr_entity(dst_1, "194"))
    assert f'SERVER_URL <- "{mock_url}";' in src_194
    assert f'INSPECT_SERVER_URL <- "{mock_url}";' in src_194
    assert 'ENABLE_AR <- _os.equals("Android") || _os.equals("iOS");' in src_194


def test_debug_mode_applies_all_debug_patches_and_roundtrips(tmp_path):
    """--debug mode must apply all 7 debug patches cleanly (chaining 194.sk URL + AR disable) and produce valid .sk."""
    src_1 = SXR_DIR / "1-011b.sxr"
    src_main = SXR_DIR / "main.sxr"
    if not src_1.exists() or not src_main.exists():
        pytest.skip("sxr/1-011b.sxr or sxr/main.sxr not present")

    mock_url = "http://127.0.0.1:5000"
    dst_1 = tmp_path / "1-011b.sxr"
    dst_main = tmp_path / "main.sxr"
    dst_1.write_bytes(src_1.read_bytes())
    dst_main.write_bytes(src_main.read_bytes())

    assert patch_sxr_bundle(dst_1, mock_url, debug=True) == 2
    assert patch_sxr_bundle(dst_main, mock_url, debug=True) == 3

    # 1. 114.sk: UserData.load + changeSceneBody stack-trace hooks
    src_114 = _decompile_sk(_read_sxr_entity(dst_1, "114"))
    assert "USERDATA_LOAD_ERR: " in src_114
    assert "CHANGESCENE_ERR(" in src_114
    assert "sendReportToServer(_dbg_msg);" in src_114

    # 2. 129.sk: _pressedStart stack-trace hook
    src_129 = _decompile_sk(_read_sxr_entity(dst_1, "129"))
    assert "PRESSED_START_ERR: " in src_129
    assert "::gamesession.sendReportToServer(_dbg_msg);" in src_129

    # 3. 158.sk: alternating BGM01/BGM02 fallback + character voice fallback
    src_158 = _decompile_sk(_read_sxr_entity(dst_1, "158"))
    assert "/music/BGM01.ogg" in src_158
    assert "/music/BGM02.ogg" in src_158
    assert "/snd/voice/kitty/KT01.wav" in src_158
    assert "/snd/voice/mymelo/MM01.wav" in src_158
    assert "/snd/voice/purin/PN01.wav" in src_158
    assert "/snd/voice/cinnamon/CN01.wav" in src_158
    assert "/snd/voice/keroppi/KR01.wav" in src_158

    # 4. 194.sk: URLs patched FIRST, then ENABLE_AR <- false chained on top
    src_194 = _decompile_sk(_read_sxr_entity(dst_1, "194"))
    assert f'SERVER_URL <- "{mock_url}";' in src_194
    assert f'INSPECT_SERVER_URL <- "{mock_url}";' in src_194
    assert "ENABLE_AR <- false;" in src_194
    assert 'ENABLE_AR <- _os.equals("Android")' not in src_194

    # 5. 267.sk: StageObject.setEffectScript(null) guard
    src_267 = _decompile_sk(_read_sxr_entity(dst_1, "267"))
    assert "if (!r) return;" in src_267

    # 6. 270.sk: smart missing icon/bg fallback
    src_270 = _decompile_sk(_read_sxr_entity(dst_1, "270"))
    assert "_resolveFallbackImage" in src_270
    assert "/image/icon/costume/" in src_270
    assert "/image/icon/furniture/cat_" in src_270
    assert "/dl/panelmission/default_piece.png" in src_270
    assert "/image/icon/gacha/gacha_image" in src_270
    assert "/ui/image/base/icon_change.png" in src_270
    assert "/ui/image/base/back_y.png" in src_270

    # 7. 384.sk: HomeUI.movePanel eventstopper guard + MOVEPANEL_ERR + AR alert + screenshot fix
    src_384 = _decompile_sk(_read_sxr_entity(dst_1, "384"))
    assert "MOVEPANEL_ERR: " in src_384
    assert "::gamesession.sendReportToServer(_dbg_msg);" in src_384
    assert 'prev_clazz ? (prev_clazz["unique_bgm"] != null) : false' in src_384
    assert '::dict.get("can_not_use_AR")' in src_384
    assert "RGBAImage(int(w), int(h))" in src_384

    # 7b. 107.sk: skLoadAddon("sksmartar") loaded outside ENABLE_AR for ARUtils
    src_107 = _decompile_sk(_read_sxr_entity(dst_1, "107"))
    assert 'if (skGetOSName() == "Android")' in src_107
    assert 'skLoadAddon("sksmartar");' in src_107

    # 7c. 376.sk & 421.sk: dialogue bubble end-of-talk softlock fix (_mdl -> this.model + cleanup guard)
    src_376 = _decompile_sk(_read_sxr_entity(dst_1, "376"))
    assert "showGetHapinessEffect(this.model);" in src_376
    assert "showGetHapinessEffect(_mdl);" not in src_376
    src_421 = _decompile_sk(_read_sxr_entity(dst_1, "421"))
    assert "printexception(ex);" in src_421

    # 8. SK3DObject.sk: smart missing .pm fallback + findBone null-bones guard
    src_sk3d = _decompile_sk(_read_sxr_entity(dst_main, "SK3DObject.sk"))
    assert "/res/goods/goods_1/flower.pm" in src_sk3d
    assert "/res/goods/mv/table_mv.pm" in src_sk3d
    assert "/res/goods/goods_1/balloon.pm" in src_sk3d
    assert "/res/goods/goods_1/wateringcan.pm" in src_sk3d
    assert "/res/goods/goods_1/book_diary.pm" in src_sk3d
    assert "/res/goods/goods_1/applepie_tray.pm" in src_sk3d
    assert "/res/facial/kitty_face.pm" in src_sk3d
    assert "/efx/furniture_select/plane_1010.pm" in src_sk3d
    assert "/res/clothes/" in src_sk3d
    assert "lastIndexOf(\"/\")" in src_sk3d
    assert "if (!bones) return null;" in src_sk3d


def test_apply_debug_patch_ignores_unknown_and_non_sk():
    raw = b"not a sk file"
    assert apply_debug_patch("158", raw) == (raw, None)
    fake_sk = b"\xfa\xfa\x00\x00\x00\x00\x00\x00"
    assert apply_debug_patch("999", fake_sk) == (fake_sk, None)


@pytest.mark.parametrize("include_telemetry", [False, True])
def test_talk_furniture_missing_script_is_guarded(include_telemetry):
    source = """class ViewFactory {
  static function buildFurnitureModelByID(obj, id) {
    local furniture_setting = ::gamesetting.furniture_settings[id];
    local body = obj.sk3d;
    if (furniture_setting.script && furniture_setting.script != "") {
      body.setScript(::getResource("/res/furniture" <+ furniture_setting.script));
      body.startScript("start");
    }
  }
}
"""
    original = encode_sk(source)
    patched, description = apply_debug_patch("130", original, include_telemetry)
    decoded = _decompile_sk(patched)
    assert description
    assert 'local _res = ::getResource("/res/furniture" <+ furniture_setting.script);' in decoded
    assert "if (_res) {" in decoded
    assert "body.setScript(_res);" in decoded
    assert 'body.startScript("start");' in decoded
    assert apply_debug_patch("130", patched, include_telemetry) == (patched, None)


def test_runtime_patches_match_real_client_entities():
    bundle = SXR_DIR / "1-011b.sxr"
    if not bundle.exists():
        pytest.skip(".cache/sxr/1-011b.sxr not present")
    furniture = _read_sxr_entity(bundle, "130")
    for telemetry in (False, True):
        patched, description = apply_debug_patch("130", furniture, telemetry)
        assert description and patched != furniture
        decoded = _decompile_sk(patched)
        assert "body.setScript(_res);" in decoded
        assert "body.setScript(_deliv_res);" in decoded
        assert "rhand3.visible = false;" in decoded
        assert "lhand3.visible = false;" in decoded
        assert 'if (!::getResource("/res/shadow/shadow_" <+ _shadow.id <+ ".pm")) continue;' in decoded
        assert apply_debug_patch("130", patched, telemetry) == (patched, None)


def test_furniture_balloon_diagnostic_real_entity_288_is_test_only_and_idempotent():
    bundle = SXR_DIR / "1-011b.sxr"
    if not bundle.exists():
        pytest.skip(".cache/sxr/1-011b.sxr not present")

    original = _read_sxr_entity(bundle, "288")
    source = _decompile_sk(original)
    assert "class CharaAppealLayer {" in source
    assert "function addNewBalloon(model, type, param = null)" in source
    assert "BALLOON_TYPE_SELECT_FURNTIURE = 5;" in source
    assert "BALLOON_TYPE_APPROACH_FURNITURE = 7;" in source

    # A normal build (include_telemetry=False) must leave this entity byte-for-byte intact.
    assert apply_debug_patch("288", original, include_telemetry=False) == (original, None)

    patched, description = apply_debug_patch("288", original, include_telemetry=True)
    assert description == "Logged furniture appeal-balloon types in test build (288.sk)"
    decoded = _decompile_sk(patched)
    diagnostic = (
        "if (type == BALLOON_TYPE_SELECT_FURNTIURE || "
        "type == BALLOON_TYPE_APPROACH_FURNITURE)"
    )
    assert decoded.count(diagnostic) == 1
    assert 'printf("CHARA_BALLOON_TYPE: %d\\n", type);' in decoded
    assert "addNewBalloon(model, BALLOON_TYPE_SELECT_FURNTIURE)" in decoded
    assert "addNewBalloon(model, BALLOON_TYPE_APPROACH_FURNITURE)" in decoded
    # The injected change is confined to addNewBalloon: no touch or progression code changes.
    assert "function mouseevent(e)" in decoded
    assert "if (this.tap_lock) return;" in decoded
    assert "e.consume();" in decoded
    assert "function actionevent_tap(e)" in decoded
    assert "this.furniture_data.getProductData().addTapped();" in decoded
    assert "this.production_manager.updateSendPoolTapTime();" in decoded
    assert apply_debug_patch("288", patched, include_telemetry=True) == (patched, None)


def test_tutorial_furniture_diagnostic_real_entity_383_is_atomic_test_only_and_idempotent():
    bundle = SXR_DIR / "1-011b.sxr"
    if not bundle.exists():
        pytest.skip(".cache/sxr/1-011b.sxr not present")

    original = _read_sxr_entity(bundle, "383")
    source = _decompile_sk(original)
    function_start = source.index("  function tutorialUseFurniture(setting) {")
    next_function = source.find("\n  function ", function_start + 1)
    function_end = next_function if next_function >= 0 else len(source)
    function_source = source[function_start:function_end]
    assert function_source.count("    local _bl;\n    while (!_bl) {") == 1
    assert function_source.count("    }\n    _scene.setLockTapChara(true);") == 1
    assert function_source.count("    while (!_cm.isStateApproachFurniture()) {") == 1
    assert function_source.count("    }\n\n    _tl.focusOut();") == 1

    assert apply_debug_patch("383", original, include_telemetry=False) == (original, None)

    patched, description = apply_debug_patch("383", original, include_telemetry=True)
    assert description == "Logged tutorial furniture wait transitions in test build (383.sk)"
    decoded = _decompile_sk(patched)
    messages = (
        '[tomotoru-tutorial] furniture balloon wait',
        '[tomotoru-tutorial] furniture balloon ready',
        '[tomotoru-tutorial] furniture approach wait',
        '[tomotoru-tutorial] furniture approach ready',
    )
    positions = [decoded.index(message) for message in messages]
    assert positions == sorted(positions)
    assert all(decoded.count(message) == 1 for message in messages)

    patched_start = decoded.index("  function tutorialUseFurniture(setting) {")
    patched_next_function = decoded.find("\n  function ", patched_start + 1)
    patched_end = patched_next_function if patched_next_function >= 0 else len(decoded)
    patched_function = decoded[patched_start:patched_end]
    assert all(patched_function.count(message) == 1 for message in messages)
    balloon_wait = patched_function.index(messages[0])
    balloon_loop = patched_function.index("while (!_bl) {")
    balloon_ready = patched_function.index(messages[1])
    lock_after_balloon = patched_function.index("_scene.setLockTapChara(true);", balloon_ready)
    approach_wait = patched_function.index(messages[2])
    approach_loop = patched_function.index("while (!_cm.isStateApproachFurniture()) {")
    approach_ready = patched_function.index(messages[3])
    focus_out = patched_function.index("_tl.focusOut();")
    assert balloon_wait < balloon_loop < balloon_ready < lock_after_balloon
    assert approach_wait < approach_loop < approach_ready < focus_out
    assert 'printf("[tomotoru-tutorial] furniture balloon wait\\n");' in patched_function
    assert 'printf("[tomotoru-tutorial] furniture balloon ready\\n");' in patched_function
    assert 'printf("[tomotoru-tutorial] furniture approach wait\\n");' in patched_function
    assert 'printf("[tomotoru-tutorial] furniture approach ready\\n");' in patched_function
    assert "sleep(1000);" in patched_function
    assert "_scene.setLockTapChara(true);" in patched_function
    assert "_tl.focusOut();" in patched_function
    assert apply_debug_patch("383", patched, include_telemetry=True) == (patched, None)


def test_curated_assets_present_and_compact():
    """Verify all curated Sanrio/UI PNGs, character/costume, and furniture assets are valid and compact."""
    import struct

    entities = load_curated_entities(CURATED_ASSETS_DIR)
    assert len(entities) == 344
    paths = {vp for vp, _ in entities}

    # All 11 Sanrio characters + default_icon + diary + slot
    for key in ("kitty", "mymelo", "lala", "mell", "ribon", "purin", "cinnamon", "kiki", "pocha", "keroppi", "mello"):
        assert f"/project/image/icon/character/ss_chara_icon/icon_{key}.png" in paths
        assert f"/project/res/clothes/default/tex/{key}.png" in paths
        assert f"/project/res/clothes/default/{key}.pm" in paths
        assert f"/project/res/clothes/default/{key}.mdl" in paths
        assert f"/project/res/hand/{key}/paR.pm" in paths
        assert f"/project/res/hand/{key}/paR.mdl" in paths
        assert f"/project/res/hand/{key}/paL.pm" in paths
        assert f"/project/res/hand/{key}/paL.mdl" in paths
    assert "/project/image/icon/character/ss_chara_icon/default_icon.png" in paths

    # Every alternate costume texture has matching .pm and .mdl in the same directory
    alt_tex_paths = [
        vp for vp in paths
        if vp.startswith("/project/res/clothes/")
        and not vp.startswith("/project/res/clothes/default/")
        and vp.endswith(".png")
    ]
    assert len(alt_tex_paths) == 19
    for vp in alt_tex_paths:
        # /project/res/clothes/<folder>/tex/<key>[_<variant>].png -> <folder>/<key>.{pm,mdl}
        folder = vp.rsplit("/tex/", 1)[0]
        tex_stem = vp.rsplit("/", 1)[1][:-4]
        key = tex_stem.split("_", 1)[0]
        assert f"{folder}/{key}.pm" in paths, f"Missing .pm for {vp}"
        assert f"{folder}/{key}.mdl" in paths, f"Missing .mdl for {vp}"

    # All 25 priority furniture 3D models have matching .pm, .mdl, and tex/<stem>.png
    furn_pm_paths = sorted(
        vp for vp in paths if vp.startswith("/project/res/furniture/") and vp.endswith(".pm")
    )
    assert len(furn_pm_paths) == 25
    for vp in furn_pm_paths:
        stem = vp.rsplit("/", 1)[1][:-3]
        folder = vp.rsplit("/", 1)[0]
        assert f"{folder}/{stem}.mdl" in paths, f"Missing .mdl for {vp}"
        assert f"{folder}/tex/{stem}.png" in paths, f"Missing texture for {vp}"

    # Matching 25 numbered furniture icons + 20 category fallback icons
    furn_icon_paths = [
        vp for vp in paths if vp.startswith("/project/image/icon/furniture/") and vp.endswith(".png")
    ]
    assert len(furn_icon_paths) == 45
    assert sum(1 for vp in furn_icon_paths if vp.rsplit("/", 1)[1].startswith("cat_")) == 20
    assert sum(1 for vp in furn_icon_paths if not vp.rsplit("/", 1)[1].startswith("cat_")) == 25

    for cid in (1, 2, 3, 4, 7, 101, 102, 103, 104, 105, 107):
        assert f"/project/image/icon/chara_diary/chara_diary/{cid}.png" in paths
        assert f"/project/image/icon/chara_slot/chara_slot/{cid}.png" in paths

    for rid in (1, 2, 3, 4, 5, 999):
        assert f"/project/image/icon/room/room/{rid}.png" in paths
    assert "/project/image/icon/room/room/icon_room_slot.png" in paths
    assert "/project/image/icon/room/room/frame_room.png" in paths
    assert "/project/image/icon/gacha/gacha_image_aurora.png" in paths
    assert "/project/image/icon/gacha/gacha_image_happiness.png" in paths
    assert "/project/image/icon/gacha/gacha_image.png" in paths

    # Panel Mission 100–102 + default_piece + UI branding PNGs
    assert "/project/dl/panelmission/default_piece.png" in paths
    assert "/project/dl/panelmission/100_complete.png" in paths
    for i in range(4):
        assert f"/project/dl/panelmission/101_{i}.png" in paths
    assert "/project/dl/panelmission/101_complete.png" in paths
    for i in range(9):
        assert f"/project/dl/panelmission/102_{i}.png" in paths
    assert "/project/dl/panelmission/102_complete.png" in paths
    assert "/project/ui/image/JP/gacha_logo.png" in paths
    assert "/project/ui/image/decoration/decoration/letter_danielstamp.png" in paths

    png_count = 0
    pm_count = 0
    mdl_count = 0
    total_size = 0
    for vp, raw in entities:
        suffix = Path(vp).suffix.lower()
        if suffix == ".png":
            assert raw[:8] == b"\x89PNG\r\n\x1a\n", f"{vp} invalid PNG signature"
            w, h = struct.unpack_from(">II", raw, 16)
            assert w >= 64 and h >= 64, f"{vp} too small: {w}x{h}"
            png_count += 1
        elif suffix == ".pm":
            assert raw[:2] == b"\xfa\xfa", f"{vp} invalid PM/SK magic"
            pm_count += 1
        elif suffix == ".mdl":
            assert raw[:4] == b"SMDL", f"{vp} invalid SMDL magic"
            mdl_count += 1
        else:
            pytest.fail(f"Unexpected curated asset type: {vp}")
        total_size += len(raw)

    assert png_count == 190
    assert pm_count == 77  # 11 bodies + 22 hands + 19 alt costumes + 25 furniture
    assert mdl_count == 77
    assert total_size < 12 * 1024 * 1024, f"Curated assets too large: {total_size} bytes"


def test_append_entities_to_sxr_and_register_pkg_entries(tmp_path):
    """Verify appending entities to 5-0109.sxr updates child_count and main.sxr/pkg.json registers them."""
    import hashlib
    import json

    src_5 = SXR_DIR / "5-0109.sxr"
    src_main = SXR_DIR / "main.sxr"
    if not src_5.exists() or not src_main.exists():
        pytest.skip(".cache/sxr/5-0109.sxr or main.sxr not present")

    dst_5 = tmp_path / "5-0109.sxr"
    dst_main = tmp_path / "main.sxr"
    dst_5.write_bytes(src_5.read_bytes())
    dst_main.write_bytes(src_main.read_bytes())

    curated = load_curated_entities(CURATED_ASSETS_DIR)
    assigned = append_entities_to_sxr(dst_5, curated)
    assert len(assigned) == len(curated)
    assert min(assigned.values()) == 12
    assert max(assigned.values()) == 12 + len(curated) - 1

    raw_5 = dst_5.read_bytes()
    assert len(raw_5) < 25 * 1024 * 1024, f"5-0109.sxr exceeds Cloudflare Pages 25 MiB limit: {len(raw_5)} bytes"
    to5, tl5 = read_u64_be(raw_5, 10), read_u32_be(raw_5, 18)
    ents5 = parse_trailer_full(decode_trailer(to5, tl5, raw_5[to5 : to5 + tl5]))
    assert ents5[0]["name"] == ""
    assert ents5[0]["child_count"] == 12 + len(curated)
    assert len(ents5) == 1 + 12 + len(curated)

    # Verify a few appended payloads match byte-for-byte
    by_name = {e["name"]: e for e in ents5}
    for vp, expected_bytes in curated[:5]:
        ent = by_name[str(assigned[vp])]
        stored = raw_5[ent["data_offset"] : ent["data_offset"] + ent["data_size"]]
        assert stored == expected_bytes

    # Register in main.sxr/pkg.json and verify both 5-0109.sxr metadata and virtual paths
    meta = {"5-0109.sxr": (len(raw_5), hashlib.md5(raw_5).hexdigest().upper())}
    assert patch_sxr_bundle(dst_main, "http://127.0.0.1:18080", updated_sxr_meta=meta, extra_pkg_entries=assigned) == 3

    pkg = json.loads(_read_sxr_entity(dst_main, "pkg.json").decode("utf-8"))
    item_5 = next(x for x in pkg["sxrlist"] if x["sxrname"] == "5")
    assert item_5["size"] == len(raw_5)
    assert item_5["md5"] == hashlib.md5(raw_5).hexdigest().upper()

    def _walk(node, prefix=""):
        if node[0] == 1:
            for c in node[2]:
                yield from _walk(c, f"{prefix}/{node[1]}")
        else:
            yield (f"{prefix}/{node[1]}", node[2], node[3])

    tree_map = {p: (idx, eid) for p, idx, eid in _walk(pkg["entries"][0])}
    for vp, eid in assigned.items():
        assert tree_map[vp] == (3, eid)

    # Verify register_pkg_entries is idempotent on existing entries
    register_pkg_entries(pkg, [("/project/image/icon/shop/rm_default.png", 3, 999)])
    assert any(
        p == "/project/image/icon/shop/rm_default.png" and idx == 3 and eid == 999
        for p, idx, eid in _walk(pkg["entries"][0])
    )


@pytest.mark.parametrize("include_telemetry", [False, True])
def test_furniture_bone_guards_match_real_client_entities_and_are_idempotent(include_telemetry):
    """Ensure missing/static fallback furniture models cannot crash bone/parts lookups."""
    bundle = SXR_DIR / "1-011b.sxr"
    main_bundle = SXR_DIR / "main.sxr"
    if not bundle.exists() or not main_bundle.exists():
        pytest.skip(".cache/sxr/1-011b.sxr or main.sxr not present")

    expected = {
        "126": ("1", "if (sk3d.parent && sk3d.parentbone && sk3d.parentbone.parts)"),
        "152": ("4", "if (!_b || !_b.parts) return {"),
        "249": ("1", "if (sk3d && sk3d.motion && sk3d.motion.parts)"),
        "256": ("1", "if (sk3d && sk3d.motion && sk3d.motion.parts)"),
        "258": ("3", "if (_b && _b.parts)"),
        "262": ("2", "if (_b && _b.parts)"),
        "308": ("1", "if (sk3d.parent && sk3d.parentbone && sk3d.parentbone.parts)"),
    }
    for eid, (expected_count, expected_snippet) in expected.items():
        original = _read_sxr_entity(bundle, eid)
        patched, description = apply_debug_patch(eid, original, include_telemetry)
        if eid == "262":
            assert description == (
                "Guarded 2 furniture bone/parts lookup(s) in 262.sk; "
                "Clamped min raytest hitbox size (2) in 262.sk"
            )
        else:
            assert description == f"Guarded {expected_count} furniture bone/parts lookup(s) in {eid}.sk"
        assert patched != original
        decoded = _decompile_sk(patched)
        assert expected_snippet in decoded
        if eid == "152":
            assert "if (!bone || !bone.parts)" in decoded
            assert "if (this.sk3d.parent) return {" in decoded
        if eid in ("258", "262"):
            assert "if (this.obj && this.obj.sk3d && this.obj.sk3d.motion && this.obj.sk3d.motion.parts)" in decoded
        assert apply_debug_patch(eid, patched, include_telemetry) == (patched, None)

    sk3d_orig = _read_sxr_entity(main_bundle, "SK3DObject.sk")
    sk3d_patched, sk3d_desc = apply_debug_patch("SK3DObject.sk", sk3d_orig, include_telemetry)
    assert sk3d_desc and "if (!bones) return null;" in _decompile_sk(sk3d_patched)
    assert apply_debug_patch("SK3DObject.sk", sk3d_patched, include_telemetry) == (sk3d_patched, None)

    # Verify unrelated entities sharing IDs in 0-0111.sxr are untouched
    bundle_0 = SXR_DIR / "0-0111.sxr"
    if bundle_0.exists():
        for eid in ("152", "258", "262"):
            raw0 = _read_sxr_entity(bundle_0, eid)
            assert apply_debug_patch(eid, raw0, include_telemetry) == (raw0, None)


@pytest.mark.parametrize("include_telemetry", [False, True])
def test_furniture_hitbox_min_size_patch_and_idempotent(include_telemetry):
    """Ensure small non-rug furniture hitboxes cover at least (0.5, 0.6, 0.5) and y in [0, 1.2]."""
    bundle = SXR_DIR / "1-011b.sxr"
    if not bundle.exists():
        pytest.skip(".cache/sxr/1-011b.sxr not present")

    original = _read_sxr_entity(bundle, "262")
    patched, count = patch_furniture_hitbox_min_size(original)
    assert count == 2
    assert patched != original
    assert patch_furniture_hitbox_min_size(patched) == (patched, 0)

    decoded = _decompile_sk(patched)
    assert "local _is_rug = this.furniture_setting && this.furniture_setting.isOverlaid();" in decoded
    assert "local _hx = !_is_rug && _bnd.r < 0.5 ? 0.5 : _bnd.r;" in decoded or "local _hx = (!_is_rug && _bnd.r < 0.5) ? 0.5 : _bnd.r;" in decoded
    assert "local _hy = !_is_rug && _bnd.s < 0.6 ? 0.6 : _bnd.s;" in decoded or "local _hy = (!_is_rug && _bnd.s < 0.6) ? 0.6 : _bnd.s;" in decoded
    assert "local _hz = !_is_rug && _bnd.t < 0.5 ? 0.5 : _bnd.t;" in decoded or "local _hz = (!_is_rug && _bnd.t < 0.5) ? 0.5 : _bnd.t;" in decoded
    assert "local pm = ::PrimitiveMeshes.createBox(_hx, _hy, _hz);" in decoded
    assert "local _cy = !_is_rug && _bnd.s < 0.6 && _bnd.y < 0.6 ? 0.6 : _bnd.y;" in decoded or "local _cy = (!_is_rug && _bnd.s < 0.6 && _bnd.y < 0.6) ? 0.6 : _bnd.y;" in decoded
    assert "Matrix.fromTranslate(_pos.x + _bnd.x, _pos.y + _cy, _pos.z + _bnd.z)" in decoded

    # Combined apply_debug_patch must also be idempotent and leave unrelated 0-0111/262 untouched
    both_patched, desc = apply_debug_patch("262", original, include_telemetry)
    assert desc is not None
    assert "Clamped min raytest hitbox size (2) in 262.sk" in desc
    assert apply_debug_patch("262", both_patched, include_telemetry) == (both_patched, None)

    bundle_0 = SXR_DIR / "0-0111.sxr"
    if bundle_0.exists():
        raw0 = _read_sxr_entity(bundle_0, "262")
        assert patch_furniture_hitbox_min_size(raw0) == (raw0, 0)


def test_furniture_pm_fallback_matches_filename_not_theme_folder():
    """Verify creamycafe/theme folders never override furniture item keywords in SK3DObject.sk."""
    import json
    import re

    source = """class SK3DObject {
  function setSource(src) {
    if (typeof(src) == SS_STRING) {
      local r = ::getResource(src);
      if (!r) throw Exception("source path not found : " <+ src);
      src = r;
    }
  }
  function findBone(name) {
    if (typeof(name) == SS_INTEGER) {
      return null;
    }
  }
}
"""
    original = encode_sk(source)
    patched, count = patch_missing_pm_fallback(original)
    assert count == 2
    assert patch_missing_pm_fallback(patched) == (patched, 0)

    decoded = _decompile_sk(patched)
    assert 'src.lastIndexOf("/")' in decoded
    assert "local _rules = " in decoded

    match = re.search(r"local _rules = (\[.*?\n\s*\]);", decoded, re.DOTALL)
    assert match is not None
    rules = json.loads(match.group(1))
    all_keywords = {kw for _, kws in rules for kw in kws}
    assert "cafe" not in all_keywords

    def resolve_furniture_pm(src: str) -> str:
        assert "/furniture/" in src
        fb = "/res/goods/goods_1/flower.pm"
        fn = src[src.rfind("/") + 1 :].lower()
        for target_pm, keywords in rules:
            for kw in keywords:
                if kw in fn and not (kw == "pot" and "teapot" in fn):
                    return target_pm
        return fb

    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/foliageplants_1.pm")
        == "/res/goods/goods_1/flower.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/chair_1.pm")
        == "/res/goods/mv/table_mv.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/sofa_1.pm")
        == "/res/goods/mv/table_mv.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/table_1.pm")
        == "/res/goods/mv/table_mv.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/garden_cafe/chair_2.pm")
        == "/res/goods/mv/table_mv.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/bookshelf_1.pm")
        == "/res/goods/mv/table_mv.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/lamp_1.pm")
        == "/res/goods/goods_1/balloon.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/teapot_1.pm")
        == "/res/goods/goods_1/wateringcan.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/rug_1.pm")
        == "/res/goods/goods_1/book_diary.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/cake_1.pm")
        == "/res/goods/goods_1/applepie_tray.pm"
    )
    assert (
        resolve_furniture_pm("/res/furniture/creamycafe_old_pink/unknown_1.pm")
        == "/res/goods/goods_1/flower.pm"
    )
