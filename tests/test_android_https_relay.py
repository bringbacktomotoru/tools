"""Unit and integration tests for Android HTTPS relay, online DEX fixes, and IabHelper."""
from __future__ import annotations

import inspect
import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from tools.android.embed_server import (
    _find_android_jar,
    _find_dx,
    _find_smali_command,
    inject_embedded_server_into_dex,
    inject_online_relay_into_dex,
    online_android_java_sources,
    online_relay_java_sources,
    patch_iab_helper_smali,
    patch_online_apk_dex,
    patch_sakana_application_smali,
    patch_sanrio_activity_smali,
)
from tools.assets.sxr_extract import decode_trailer, decrypt_entity, parse_entities, read_u32_be, read_u64_be
from tools.assets.sxr_pack import decompress_data, repack_sxr
from tools.build.build_apk import (
    DEFAULT_ANDROID_RELAY_PORT,
    build_apk,
    patch_sxr_bundle,
    validate_android_relay_url,
)

ROOT = Path(__file__).resolve().parents[1]
BASE_APK = ROOT / ".cache" / "tomotoru_v1.0.4.apk"


def test_build_apk_and_patch_sxr_bundle_signatures() -> None:
    build_params = inspect.signature(build_apk).parameters
    assert "android_https_relay" in build_params
    assert build_params["android_https_relay"].default is False

    patch_params = inspect.signature(patch_sxr_bundle).parameters
    assert "android_https_relay" not in patch_params


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://example.com", "https://example.com"),
        ("https://example.com/", "https://example.com"),
        ("https://example.com:8443/tomotoru/", "https://example.com:8443/tomotoru"),
        ("HTTPS://Sub.Example.com/v1", "HTTPS://Sub.Example.com/v1"),
    ],
)
def test_validate_android_relay_url_accepts_valid_https_urls(raw: str, expected: str) -> None:
    assert validate_android_relay_url(raw) == expected


@pytest.mark.parametrize(
    "bad_url",
    [
        "",
        " https://example.com",
        "https://example.com\n",
        "http://example.com",
        "https://",
        "https://user@example.com",
        "https://example.com?foo=bar",
        "https://example.com#frag",
        "https://example.com:",
        "https://example.com:70000",
    ],
)
def test_validate_android_relay_url_rejects_invalid_urls(bad_url: str) -> None:
    with pytest.raises(ValueError):
        validate_android_relay_url(bad_url)


def test_build_apk_relay_mode_and_option_validation(tmp_path: Path) -> None:
    dummy_apk = tmp_path / "base.apk"
    dummy_apk.write_bytes(b"placeholder")

    for mode in ("original", "offline", "offline-test"):
        with pytest.raises(ValueError, match="online or online-test"):
            build_apk(
                apk_path=dummy_apk,
                mode=mode,
                url="https://example.com",
                android_https_relay=True,
            )

    with pytest.raises(ValueError, match="cannot be combined with the offline embedded server"):
        build_apk(
            apk_path=dummy_apk,
            mode="online",
            url="https://example.com",
            embed_server=True,
            android_https_relay=True,
        )

    for bad_port in (0, 65536):
        with pytest.raises(ValueError, match="between 1 and 65535"):
            build_apk(
                apk_path=dummy_apk,
                mode="online",
                url="https://example.com",
                port=bad_port,
                android_https_relay=True,
            )

    with pytest.raises(ValueError, match="HTTPS URL"):
        build_apk(
            apk_path=dummy_apk,
            mode="online-test",
            android_https_relay=True,
        )


def _make_synthetic_apk(tmp_path: Path) -> Path:
    src_main_dir = tmp_path / "src_main"
    src_main_dir.mkdir()
    (src_main_dir / "sakana.proj").write_text(
        json.dumps(
            {
                "serverurl": "http://52.69.85.104:8080",
                "pkgurl": "http://download.tomotoru.cyberstep.com/bin/main",
                "inspect_pkgurl": "http://download.tomotoru.cyberstep.com/bin/bin_inspect",
            }
        ),
        encoding="utf-8",
    )
    (src_main_dir / "pkg.json").write_text(json.dumps({"sxrlist": []}), encoding="utf-8")
    main_sxr = tmp_path / "main.sxr"
    repack_sxr(str(src_main_dir), str(main_sxr), compression="zlib", encrypt=True)

    pkg_json = json.dumps(
        {"version": 1027, "mainsxr": {"size": 0, "md5": ""}, "sxrlist": []}
    ).encode("utf-8")

    base_apk = tmp_path / "base.apk"
    with zipfile.ZipFile(base_apk, "w") as zout:
        zout.writestr("classes.dex", b"ORIG_DEX")
        zout.writestr("assets/sxr/main.sxr", main_sxr.read_bytes())
        zout.writestr("assets/sxr/pkg.json", pkg_json)
    return base_apk


def test_build_apk_with_android_https_relay_writes_config_and_loopback_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_apk = _make_synthetic_apk(tmp_path)
    captured_dex_inputs: list[bytes] = []

    def fake_inject_relay(orig_dex: bytes) -> bytes:
        captured_dex_inputs.append(orig_dex)
        return b"PATCHED_RELAY_DEX"

    def fake_sign(unsigned_apk: Path, out_path: Path, **_: object) -> Path:
        shutil.copy2(unsigned_apk, out_path)
        return out_path

    monkeypatch.setattr("tools.build.build_apk.inject_online_relay_into_dex", fake_inject_relay)
    monkeypatch.setattr("tools.build.build_apk.align_and_sign_apk", fake_sign)
    monkeypatch.setattr("tools.build.build_apk.load_curated_entities", lambda: [])

    out_apk = tmp_path / "out.apk"
    result = build_apk(
        apk_path=base_apk,
        mode="online",
        url="https://relay.example.com/tomotoru/",
        output_path=out_apk,
        android_https_relay=True,
    )

    assert result == out_apk.resolve()
    assert captured_dex_inputs == [b"ORIG_DEX"]

    with zipfile.ZipFile(out_apk, "r") as zout:
        assert zout.read("classes.dex") == b"PATCHED_RELAY_DEX"
        relay_cfg = json.loads(zout.read("assets/tomotoru_online_relay.json"))
        assert relay_cfg == {
            "url": "https://relay.example.com/tomotoru",
            "port": DEFAULT_ANDROID_RELAY_PORT,
        }

        patched_main = zout.read("assets/sxr/main.sxr")
        to, tl = read_u64_be(patched_main, 10), read_u32_be(patched_main, 18)
        ents = parse_entities(decode_trailer(to, tl, patched_main[to : to + tl]), patched_main)
        ent_proj = next(e for e in ents if e["name"] == "sakana.proj")
        raw_proj = patched_main[ent_proj["data_offset"] : ent_proj["data_offset"] + ent_proj["data_size"]]
        proj_text = decompress_data(
            decrypt_entity("sakana.proj", raw_proj),
            ent_proj["compression"],
            ent_proj["decompressed_size"],
        ).decode("utf-8")
        proj = json.loads(proj_text)
        expected_loopback = f"http://127.0.0.1:{DEFAULT_ANDROID_RELAY_PORT}"
        assert proj["serverurl"] == expected_loopback
        assert proj["pkgurl"] == f"{expected_loopback}/dl"
        assert proj["inspect_pkgurl"] == f"{expected_loopback}/dl"


def test_build_apk_plain_online_mode_patches_classes_dex(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base_apk = _make_synthetic_apk(tmp_path)
    captured_dex_inputs: list[bytes] = []

    def fake_patch_online_dex(orig_dex: bytes) -> bytes:
        captured_dex_inputs.append(orig_dex)
        return b"PATCHED_ONLINE_DEX"

    def fake_sign(unsigned_apk: Path, out_path: Path, **_: object) -> Path:
        shutil.copy2(unsigned_apk, out_path)
        return out_path

    monkeypatch.setattr("tools.build.build_apk.patch_online_apk_dex", fake_patch_online_dex)
    monkeypatch.setattr("tools.build.build_apk.align_and_sign_apk", fake_sign)
    monkeypatch.setattr("tools.build.build_apk.load_curated_entities", lambda: [])

    out_apk = tmp_path / "online.apk"
    build_apk(
        apk_path=base_apk,
        mode="online",
        url="http://127.0.0.1:18880",
        output_path=out_apk,
    )

    assert captured_dex_inputs == [b"ORIG_DEX"]
    with zipfile.ZipFile(out_apk, "r") as zout:
        assert zout.read("classes.dex") == b"PATCHED_ONLINE_DEX"
        assert "assets/tomotoru_online_relay.json" not in zout.namelist()


def test_patch_iab_helper_smali_handles_baksmali_labels_and_is_idempotent(tmp_path: Path) -> None:
    iab_smali = tmp_path / "IabHelper.smali"
    iab_smali.write_text(
        ".method public startSetup(Lls/sakana/iap/IabHelper$OnIabSetupFinishedListener;)V\n"
        "    if-nez v1, :cond_41\n\n"
        "    .line 269\n"
        "    invoke-virtual {v1, v0, v2, v3}, Landroid/content/Context;->bindService(Landroid/content/Intent;Landroid/content/ServiceConnection;I)Z\n\n"
        "    .line 279\n"
        "    :cond_40\n"
        "    :goto_40\n"
        "    return-void\n\n"
        "    .line 273\n"
        "    :cond_41\n"
        "    if-eqz p1, :cond_40\n\n"
        "    .line 274\n"
        "    new-instance v1, Lls/sakana/iap/IabResult;\n"
        ".end method\n",
        encoding="utf-8",
    )

    assert patch_iab_helper_smali(iab_smali) is True
    patched = iab_smali.read_text(encoding="utf-8")
    assert "    move-result v1\n\n    if-eqz v1, :cond_41\n" in patched
    assert (
        "    :cond_41\n"
        "    const/4 v1, 0x0\n\n"
        "    iput-object v1, p0, Lls/sakana/iap/IabHelper;->mServiceConn:Landroid/content/ServiceConnection;\n\n"
        "    if-eqz p1, :cond_40\n"
    ) in patched
    assert patch_iab_helper_smali(iab_smali) is False


def test_patch_sakana_application_and_sanrio_activity_for_online(tmp_path: Path) -> None:
    smali_path = tmp_path / "SakanaApplication.smali"
    smali_path.write_text(
        ".class public Lls/sakana/SakanaApplication;\n"
        ".method public onCreate()V\n"
        "    .registers 3\n"
        "    return-void\n"
        ".end method\n",
        encoding="utf-8",
    )

    patch_sakana_application_smali(smali_path, "OnlineRelay", "relay", "start")
    patch_sakana_application_smali(smali_path, "ScreenshotHelper", "android", "init")
    patch_sakana_application_smali(smali_path, "OnlineRelay", "relay", "start")

    text = smali_path.read_text(encoding="utf-8")
    assert text.count("invoke-static {p0}, Lcom/tomotoru/relay/OnlineRelay;->start(Landroid/content/Context;)V") == 1
    assert text.count("invoke-static {p0}, Lcom/tomotoru/android/ScreenshotHelper;->init(Landroid/content/Context;)V") == 1

    act_smali = tmp_path / "SanrioActivity.smali"
    act_smali.write_text(
        ".class public Lcom/cyberstep/sanriocharacters/SanrioActivity;\n"
        ".method public static getExternalStrageDirectory()Ljava/lang/String;\n"
        "    .registers 1\n    return-object v0\n.end method\n"
        ".method public static scanPhotoGallery(Ljava/lang/String;Landroid/content/Context;)V\n"
        "    .registers 2\n    return-void\n.end method\n"
        ".method public static startExternalIntent(Ljava/lang/String;Ljava/lang/String;Landroid/content/Context;)V\n"
        "    .registers 3\n    return-void\n.end method\n"
        ".method public static sarCheckStoragePermission(Landroid/content/Context;)Z\n"
        "    .registers 2\n    return v0\n.end method\n",
        encoding="utf-8",
    )
    patch_sanrio_activity_smali(act_smali, helper_package="android")
    act_text = act_smali.read_text(encoding="utf-8")
    assert act_text.count("Lcom/tomotoru/android/ScreenshotHelper;") == 4


def test_online_relay_and_screenshot_helper_compile_against_android_jar(tmp_path: Path) -> None:
    if not shutil.which("javac"):
        pytest.skip("javac not installed")
    try:
        android_jar = _find_android_jar()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))

    sources = [str(p) for p in online_relay_java_sources() + online_android_java_sources()]
    classes_dir = tmp_path / "classes"
    classes_dir.mkdir()
    res = subprocess.run(
        [
            "javac",
            "-source",
            "1.8",
            "-target",
            "1.8",
            "-cp",
            str(android_jar),
            "-d",
            str(classes_dir),
            *sources,
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"javac failed:\n{res.stderr}"
    assert (classes_dir / "com" / "tomotoru" / "relay" / "OnlineRelay.class").is_file()
    assert (classes_dir / "com" / "tomotoru" / "android" / "ScreenshotHelper.class").is_file()

    try:
        dx_cmd = _find_dx()
    except FileNotFoundError:
        return
    dex_out = tmp_path / "relay.dex"
    dx_res = subprocess.run(
        [*dx_cmd, "--dex", f"--output={dex_out}", str(classes_dir)],
        capture_output=True,
        text=True,
    )
    assert dx_res.returncode == 0, f"dx failed:\n{dx_res.stderr}"
    assert dex_out.is_file() and dex_out.stat().st_size > 0


@pytest.mark.parametrize("variant", ["offline", "online", "online_relay"])
def test_real_classes_dex_patching_for_all_variants(tmp_path: Path, variant: str) -> None:
    if not BASE_APK.is_file():
        pytest.skip(".cache/tomotoru_v1.0.4.apk not present")
    if not shutil.which("javac"):
        pytest.skip("javac not installed")
    try:
        _find_android_jar()
        baksmali_cmd = _find_smali_command("baksmali")
        _find_smali_command("smali")
        _find_dx()
    except FileNotFoundError as exc:
        pytest.skip(str(exc))

    with zipfile.ZipFile(BASE_APK, "r") as zin:
        orig_dex = zin.read("classes.dex")

    if variant == "offline":
        patched_dex = inject_embedded_server_into_dex(orig_dex)
    elif variant == "online_relay":
        patched_dex = inject_online_relay_into_dex(orig_dex)
    else:
        patched_dex = patch_online_apk_dex(orig_dex)

    dex_path = tmp_path / "patched.dex"
    dex_path.write_bytes(patched_dex)
    smali_out = tmp_path / "smali"
    subprocess.run([*baksmali_cmd, "d", str(dex_path), "-o", str(smali_out)], check=True)

    app_text = (smali_out / "ls" / "sakana" / "SakanaApplication.smali").read_text(encoding="utf-8")
    act_text = (smali_out / "com" / "cyberstep" / "sanriocharacters" / "SanrioActivity.smali").read_text(encoding="utf-8")
    iab_text = (smali_out / "ls" / "sakana" / "iap" / "IabHelper.smali").read_text(encoding="utf-8")

    # All variants get the unavailable-billing fix.
    assert (
        "move-result v1\n\n    if-eqz v1, :cond_44\n\n"
        "    .line 279\n"
        "    :cond_43\n"
        "    :goto_43\n"
        "    return-void\n\n"
        "    .line 273\n"
        "    :cond_44\n"
        "    const/4 v1, 0x0\n\n"
        "    iput-object v1, p0, Lls/sakana/iap/IabHelper;->mServiceConn:Landroid/content/ServiceConnection;\n\n"
        "    if-eqz p1, :cond_43"
    ) in iab_text

    if variant == "offline":
        assert "Lcom/tomotoru/offline/OfflineServer;->start(Landroid/content/Context;)V" in app_text
        assert "Lcom/tomotoru/offline/ScreenshotHelper;" in act_text
        assert (smali_out / "com" / "tomotoru" / "offline" / "OfflineServer.smali").is_file()
    else:
        assert "Lcom/tomotoru/android/ScreenshotHelper;->init(Landroid/content/Context;)V" in app_text
        assert "Lcom/tomotoru/android/ScreenshotHelper;" in act_text
        assert (smali_out / "com" / "tomotoru" / "android" / "ScreenshotHelper.smali").is_file()
        if variant == "online_relay":
            assert "Lcom/tomotoru/relay/OnlineRelay;->start(Landroid/content/Context;)V" in app_text
            assert (smali_out / "com" / "tomotoru" / "relay" / "OnlineRelay.smali").is_file()
        else:
            assert not (smali_out / "com" / "tomotoru" / "relay").exists()
