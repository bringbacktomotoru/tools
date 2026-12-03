"""Runtime workarounds and test-only diagnostics for Tomotoru Squirrel (.sk) files.

Runtime compatibility fixes apply to normal and test builds. Test builds additionally
enable selected /app_kitty/report telemetry:

  - 114.sk         : Live stack-trace reporting in UserData.load() and changeSceneBody()
  - 129.sk         : Live stack-trace reporting in TitleScene._pressedStart()
  - 130.sk         : Guard missing furniture/delivery scripts, hide missing hands, and skip missing shadows
  - 288.sk         : Test-only logging of furniture appeal-balloon types at creation
  - 383.sk         : Test-only tutorial furniture-balloon wait diagnostics
  - 158.sk         : SoundManagerKitty alternating BGM01/BGM02 fallback and character voice fallback
  - 194.sk         : Disable AR (ENABLE_AR <- false) to avoid libsksmartar.so segfault on Android 12+
  - 267.sk         : Guard StageObject.setEffectScript(null) against missing effect resources
  - 270.sk         : Smart category/character fallbacks for missing CDN /image/icon/* and /dl/* assets
  - 384.sk         : Fix HomeUI.movePanel early-return + try/catch MOVEPANEL_ERR + guaranteed setEventStopper(false)
  - SK3DObject.sk  : Smart character-face, furniture-prop, and shadow fallbacks for missing CDN .pm models
"""

from __future__ import annotations

import sys
from pathlib import Path

from tools.squirrel.sk_decompiler import Decompiler
from tools.squirrel.sk_encoder import encode_sk
from tools.squirrel.sk_parser import parse_func_data, parse_header


def _decompile_sk_bytes(sk_bytes: bytes) -> str:
    _, token_data, strings = parse_header(sk_bytes)
    root = parse_func_data(token_data, strings)
    return Decompiler(root, strings).decompile()


def _fmt_exception_snippet(prefix_expr: str, report_call: str) -> str:
    """Build a Squirrel snippet that formats ex.message + ex.getStackInfo() and sends it."""
    return (
        f"local _dbg_msg = {prefix_expr};\n"
        "try {\n"
        '  _dbg_msg = _dbg_msg + ex.message + "\\n";\n'
        "  foreach (_si in ex.getStackInfo()) {\n"
        '    _dbg_msg = _dbg_msg + "  at " + _si[0] + "(" + _si[1] + ":" + _si[2] + ")\\n";\n'
        "  }\n"
        "} catch (_e2) {\n"
        '  _dbg_msg = _dbg_msg + ex;\n'
        "}\n"
        f"{report_call}(_dbg_msg);"
    )


def patch_debug_hooks(entity_name: str, sk_bytes: bytes) -> tuple[bytes, int]:
    """Inject live exception reporting to /app_kitty/report into 114.sk and 129.sk."""
    if sk_bytes[:2] != b"\xfa\xfa" or entity_name not in ("114", "129"):
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    hooks = 0

    if entity_name == "114":
        # 1. Report UserData.load() exceptions live with stack trace
        target_ud = 'printf("userdata broken.....\\n");'
        if target_ud in src:
            snippet = _fmt_exception_snippet('"USERDATA_LOAD_ERR: "', "sendReportToServer")
            src = src.replace(target_ud, snippet + "\n          " + target_ud, 1)
            hooks += 1

        # 2. Report changeScene setup failures live with stack trace
        target_scn = 'print("changeScene setup failure " <+ scn <+ "\\n");'
        if target_scn in src:
            snippet = _fmt_exception_snippet('"CHANGESCENE_ERR(" <+ scn <+ "): "', "sendReportToServer")
            src = src.replace(target_scn, snippet + "\n      " + target_scn, 1)
            hooks += 1

    elif entity_name == "129":
        # 3. Catch & report uncaught exceptions inside TitleScene._pressedStart() worker thread
        target_start = "this.is_starting = true;\n        _pressedStart();"
        if target_start in src:
            snippet = _fmt_exception_snippet('"PRESSED_START_ERR: "', "::gamesession.sendReportToServer")
            replacement = (
                "try {\n"
                "          this.is_starting = true;\n"
                "          _pressedStart();\n"
                "        } catch (ex) {\n"
                f"          {snippet}\n"
                "          this.is_starting = false;\n"
                "        }"
            )
            src = src.replace(target_start, replacement, 1)
            hooks += 1

    if hooks == 0:
        return sk_bytes, 0

    return encode_sk(src), hooks


def patch_missing_bgm_fallback(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 158.sk (SoundManagerKitty) for missing BGM (alternating BGM01/BGM02) and voice fallbacks."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    patches = 0

    target_bgm = '    local r = ::getResource("/music/" <+ name);'
    repl_bgm = (
        '    local r = ::getResource("/music/" <+ name);\n'
        "    if (!r) {\n"
        '      local _bgm_fb = "/music/BGM01.ogg";\n'
        '      local _dot = name.indexOf(".ogg");\n'
        '      if (_dot > 0 && "02468".indexOf(name.slice(_dot - 1, _dot)) >= 0) {\n'
        '        _bgm_fb = "/music/BGM02.ogg";\n'
        "      }\n"
        "      r = ::getResource(_bgm_fb);\n"
        "    }"
    )
    if "_bgm_fb" not in src and target_bgm in src:
        src = src.replace(target_bgm, repl_bgm, 1)
        patches += 1

    target_voice = "    if (!wav) {\n      return null;\n    }"
    repl_voice = (
        '    if (!wav && name && name.indexOf("voice/") >= 0) {\n'
        '      local _vfb = "/snd/voice/kitty/KT01.wav";\n'
        '      if (name.indexOf("voice/mymelo/") >= 0) _vfb = "/snd/voice/mymelo/MM01.wav";\n'
        '      else if (name.indexOf("voice/purin/") >= 0) _vfb = "/snd/voice/purin/PN01.wav";\n'
        '      else if (name.indexOf("voice/cinnamon/") >= 0) _vfb = "/snd/voice/cinnamon/CN01.wav";\n'
        '      else if (name.indexOf("voice/keroppi/") >= 0) _vfb = "/snd/voice/keroppi/KR01.wav";\n'
        "      local _vr = ::getResource(_vfb);\n"
        "      if (_vr) {\n"
        "        wav = _vr.getContent();\n"
        "        _vr.flush();\n"
        "      }\n"
        "    }\n"
        "    if (!wav) {\n"
        "      return null;\n"
        "    }"
    )
    if 'name.indexOf("voice/")' not in src and target_voice in src:
        src = src.replace(target_voice, repl_voice, 1)
        patches += 1

    if patches == 0:
        return sk_bytes, 0

    return encode_sk(src), patches


def patch_load_arutils_addon(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 107.sk so skLoadAddon("sksmartar") registers ARUtils on Android even when ENABLE_AR is false.

    ARModuleAndroid.sk remains gated behind ENABLE_AR so Sony SmartAR camera/SLAM is never started,
    while ARUtils (storage/gallery/share JNI bindings) stays available for screenshots.
    """
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    target = (
        "if (ENABLE_AR) {\n\n"
        "  local os_name = skGetOSName();\n"
        '  if (os_name == "iOS") {\n'
        '    skLoadAddon("skARKit");\n'
        '    runsk("/src/ar/ARModuleIOS.sk");\n'
        "  }\n"
        '  else if (os_name == "Android") {\n'
        '    skLoadAddon("sksmartar");\n'
        '    runsk("/src/ar/ARModuleAndroid.sk");\n'
        "  }\n"
        "}"
    )
    repl = (
        'if (skGetOSName() == "Android") {\n'
        '  skLoadAddon("sksmartar");\n'
        "}\n"
        "if (ENABLE_AR) {\n"
        "  local os_name = skGetOSName();\n"
        '  if (os_name == "iOS") {\n'
        '    skLoadAddon("skARKit");\n'
        '    runsk("/src/ar/ARModuleIOS.sk");\n'
        "  }\n"
        '  else if (os_name == "Android") {\n'
        '    runsk("/src/ar/ARModuleAndroid.sk");\n'
        "  }\n"
        "}"
    )
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, repl, 1)), 1


def patch_disable_ar(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 194.sk to set ENABLE_AR <- false so tapping AR doesn't segfault libsksmartar.so."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    target = 'ENABLE_AR <- _os.equals("Android") || _os.equals("iOS");'
    repl = "ENABLE_AR <- false;"
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, repl, 1)), 1


def patch_stageobject_null_effect(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 267.sk (StageObject.setEffectScript) to ignore null effect resources."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    target = "  function setEffectScript(r) {\n    local sk3 = r.getContent();"
    repl = "  function setEffectScript(r) {\n    if (!r) return;\n    local sk3 = r.getContent();"
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, repl, 1)), 1


def patch_missing_icon_fallback(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 270.sk (getTexture/getSprite) so missing CDN images route to matching curated assets."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    if "_resolveFallbackImage" in src:
        return sk_bytes, 0

    helper = (
        "function _resolveFallbackImage(p) {\n"
        '  if (!(p.endsWith(".png") || p.endsWith(".jpg"))) return null;\n'
        "  local _fb = null;\n"
        '  if (p.indexOf("/image/icon/costume/") >= 0) {\n'
        '    local _sl = p.indexOf("/costume/");\n'
        '    local _dot = p.indexOf(".", _sl);\n'
        "    if (_sl >= 0 && _dot > _sl + 9) {\n"
        "      try {\n"
        "        local _cid = int(p.slice(_sl + 9, _dot)) % 1000;\n"
        "        local _cmap = {\n"
        '          [1] = "kitty",\n'
        '          [2] = "mymelo",\n'
        '          [3] = "lala",\n'
        '          [4] = "mell",\n'
        '          [7] = "ribon",\n'
        '          [101] = "purin",\n'
        '          [102] = "cinnamon",\n'
        '          [103] = "kiki",\n'
        '          [104] = "pocha",\n'
        '          [105] = "keroppi",\n'
        '          [107] = "mello"\n'
        "        };\n"
        "        if (_cid in _cmap) {\n"
        '          _fb = "/image/icon/character/ss_chara_icon/icon_" + _cmap[_cid] + ".png";\n'
        "        }\n"
        "      } catch (_e1) {}\n"
        "    }\n"
        '    if (!_fb) _fb = "/image/icon/character/ss_chara_icon/default_icon.png";\n'
        '  } else if (p.indexOf("/image/icon/furniture/") >= 0) {\n'
        '    local _cat = "default";\n'
        '    local _fl = p.indexOf("/furniture/");\n'
        "    if (_fl >= 0) {\n"
        "      local _rest = p.slice(_fl + 11);\n"
        '      local _u = _rest.indexOf("_");\n'
        '      local _d = _rest.indexOf(".");\n'
        "      local _end = (_u >= 0 && (_d < 0 || _u < _d)) ? _u : _d;\n"
        "      if (_end > 0) {\n"
        "        try {\n"
        "          local _fid = int(_rest.slice(0, _end));\n"
        '          if (("gamesetting" in getroottable()) && ::gamesetting && (_fid in ::gamesetting.furniture_settings)) {\n'
        "            local _ft = ::gamesetting.furniture_settings[_fid].type;\n"
        "            local _fmap = {\n"
        '              [1] = "sewing",\n'
        '              [2] = "dresser",\n'
        '              [3] = "decor",\n'
        '              [6] = "lamp",\n'
        '              [7] = "bed",\n'
        '              [8] = "table",\n'
        '              [9] = "chair",\n'
        '              [10] = "bookshelf",\n'
        '              [11] = "rug",\n'
        '              [12] = "tv",\n'
        '              [13] = "plant",\n'
        '              [14] = "fireplace",\n'
        '              [15] = "decor",\n'
        '              [16] = "decor",\n'
        '              [17] = "lamp",\n'
        '              [19] = "decor",\n'
        '              [20] = "bookshelf",\n'
        '              [21] = "lamp",\n'
        '              [22] = "bookshelf",\n'
        '              [23] = "dresser",\n'
        '              [24] = "lamp",\n'
        '              [30] = "dresser",\n'
        '              [31] = "dining",\n'
        '              [32] = "dining",\n'
        '              [33] = "table",\n'
        '              [34] = "swing",\n'
        '              [35] = "piano",\n'
        '              [36] = "rocking",\n'
        '              [37] = "decor",\n'
        '              [38] = "trampoline",\n'
        '              [39] = "fishbowl",\n'
        '              [43] = "phone"\n'
        "            };\n"
        "            if (_ft in _fmap) _cat = _fmap[_ft];\n"
        "          }\n"
        "        } catch (_e2) {}\n"
        "      }\n"
        "    }\n"
        '    _fb = "/image/icon/furniture/cat_" + _cat + ".png";\n'
        '  } else if (p.indexOf("/image/icon/gacha/") >= 0 || p.indexOf("/ui/image/gacha/") >= 0) {\n'
        '    if (p.indexOf("aurora") >= 0) _fb = "/image/icon/gacha/gacha_image_aurora.png";\n'
        '    else if (p.indexOf("happiness") >= 0) _fb = "/image/icon/gacha/gacha_image_happiness.png";\n'
        '    else _fb = "/image/icon/gacha/gacha_image.png";\n'
        '  } else if (p.indexOf("/image/icon/room/") >= 0) {\n'
        '    _fb = "/image/icon/room/room/999.png";\n'
        '  } else if (p.indexOf("/image/icon/shop/") >= 0) {\n'
        '    _fb = "/image/icon/shop/rm_default.png";\n'
        '  } else if (p.indexOf("/image/icon/item/") >= 0) {\n'
        '    _fb = "/image/icon/item/item.png";\n'
        '  } else if (p.indexOf("/image/icon/motion/") >= 0) {\n'
        '    _fb = "/image/icon/motion/motion1/random.png";\n'
        '  } else if (p.indexOf("/image/icon/series/") >= 0) {\n'
        '    _fb = "/image/icon/series/none.png";\n'
        '  } else if (p.indexOf("/image/icon/diary/") >= 0) {\n'
        '    _fb = "/image/icon/diary/page1/1.png";\n'
        '  } else if (p.indexOf("/image/icon/character/ss_chara_icon/") >= 0) {\n'
        '    _fb = "/image/icon/character/ss_chara_icon/default_icon.png";\n'
        '  } else if (p.indexOf("/image/icon/chara_diary/") >= 0) {\n'
        '    _fb = "/image/icon/chara_diary/chara_diary/1.png";\n'
        '  } else if (p.indexOf("/image/icon/chara_slot/") >= 0) {\n'
        '    _fb = "/image/icon/chara_slot/chara_slot/1.png";\n'
        '  } else if (p.indexOf("/menu/bg_") >= 0) {\n'
        '    _fb = "/ui/image/base/back_y.png";\n'
        '  } else if (p.indexOf("/image/icon/menu/menu/") >= 0) {\n'
        '    _fb = "/image/icon/menu/menu/icon_0.png";\n'
        '  } else if (p.indexOf("/image/icon/title/title/") >= 0) {\n'
        '    _fb = "/image/icon/title/title/icon_999.png";\n'
        '  } else if (p.indexOf("/dl/panelmission/") >= 0) {\n'
        '    _fb = "/dl/panelmission/default_piece.png";\n'
        '  } else if (p.indexOf("/dl/loadingbg/") >= 0) {\n'
        '    _fb = "/dl/loadingbg/pop/EN/room2.png";\n'
        "  } else {\n"
        '    _fb = "/image/icon/character/ss_chara_icon/icon_kitty.png";\n'
        "  }\n"
        "  local _res = ::getResource(_fb);\n"
        '  if (!_res) _res = ::getResource(p.indexOf("/menu/bg_") >= 0 ? "/ui/image/base/back_y.png" : "/ui/image/base/icon_change.png");\n'
        "  return _res;\n"
        "}\n\n"
    )

    patches = 0

    target_tex = (
        "  if (src instanceof SS_STRING) {\n"
        "    src = ::getResource(src);\n"
        "    if (!src) return null;\n"
        "  }"
    )
    repl_tex = (
        "  if (src instanceof SS_STRING) {\n"
        "    local _orig_path = src;\n"
        "    src = ::getResource(src);\n"
        "    if (!src) src = _resolveFallbackImage(_orig_path);\n"
        "    if (!src) return null;\n"
        "  }"
    )
    if target_tex in src:
        src = src.replace(target_tex, repl_tex, 1)
        patches += 1

    target_sp = (
        "    if (!r && old_path) {\n"
        "      r = ::getResource(old_path);\n"
        "    }\n"
        "\n"
        "    if (!r) {\n"
        "      return errsp ? getErrorSprite(path) : null;\n"
        "    }"
    )
    repl_sp = (
        "    if (!r && old_path) {\n"
        "      r = ::getResource(old_path);\n"
        "    }\n"
        "    if (!r) r = _resolveFallbackImage(path);\n"
        "\n"
        "    if (!r) {\n"
        "      return errsp ? getErrorSprite(path) : null;\n"
        "    }"
    )
    if target_sp in src:
        src = src.replace(target_sp, repl_sp, 1)
        patches += 1

    if patches == 0:
        return sk_bytes, 0

    return encode_sk(helper + src), patches


def patch_charafocus_finish_mdl(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 376.sk (CharaFocusPanel.CharaSentenceProcessor._finishProcess) undefined `_mdl` bug.

    Original CyberStep v1.0.4 bytecode calls showGetHapinessEffect(_mdl) where `_mdl` is undefined
    (the member is `this.model`). When MAIN_CMD_COMUNICATION_TAP returns add_gm > 0, that throws
    an uncaught exception before SentenceProcessor sets `this.thread = null`, permanently softlocking
    the character at the end of dialogue bubbles.
    """
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    target = "::gamesession.getCurrentScene().showGetHapinessEffect(_mdl);"
    repl = "::gamesession.getCurrentScene().showGetHapinessEffect(this.model);"
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, repl, 1)), 1


def patch_sentence_processor_cleanup(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 421.sk (SentenceProcessor.startSentence) so `this.thread = null` always runs after _finishProcess."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    target = "      _finishProcess();\n      this.thread = null;"
    repl = (
        "      try {\n"
        "        _finishProcess();\n"
        "      } catch (ex) {\n"
        "        printexception(ex);\n"
        "      }\n"
        "      this.thread = null;"
    )
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, repl, 1)), 1


def patch_missing_furniture_script(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 130.sk (ViewFactory) for missing scripts, missing character hands, and missing shadows."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0
    src = _decompile_sk_bytes(sk_bytes)
    patches = 0

    target_script = (
        '      body.setScript(::getResource("/res/furniture" <+ furniture_setting.script));\n'
        '      body.startScript("start");'
    )
    repl_script = (
        '      local _res = ::getResource("/res/furniture" <+ furniture_setting.script);\n'
        "      if (_res) {\n"
        "        body.setScript(_res);\n"
        '        body.startScript("start");\n'
        "      }"
    )
    if target_script in src:
        src = src.replace(target_script, repl_script, 1)
        patches += 1

    target_delivery = '    body.setScript(::getResource("/res/furniture/delivery/delivery.sk3"));'
    repl_delivery = (
        '    local _deliv_res = ::getResource("/res/furniture/delivery/delivery.sk3");\n'
        "    if (_deliv_res) {\n"
        "      body.setScript(_deliv_res);\n"
        "    }"
    )
    if "_deliv_res" not in src and target_delivery in src:
        src = src.replace(target_delivery, repl_delivery, 1)
        patches += 1

    target_hands = "    body3.visible_distance = visible_distance;"
    repl_hands = (
        "    body3.visible_distance = visible_distance;\n"
        '    if (!::getResource(chara_set.handdir + "/paR.pm")) rhand3.visible = false;\n'
        '    if (!::getResource(chara_set.handdir + "/paL.pm")) lhand3.visible = false;'
    )
    if "rhand3.visible = false" not in src and target_hands in src:
        src = src.replace(target_hands, repl_hands, 1)
        patches += 1

    target_shadow = (
        "    foreach (_shadow in _shadows) {\n"
        '      local _shadow_obj = SK3DObject("/res/shadow/shadow_" <+ _shadow.id <+ ".pm");'
    )
    repl_shadow = (
        "    foreach (_shadow in _shadows) {\n"
        '      if (!::getResource("/res/shadow/shadow_" <+ _shadow.id <+ ".pm")) continue;\n'
        '      local _shadow_obj = SK3DObject("/res/shadow/shadow_" <+ _shadow.id <+ ".pm");'
    )
    if 'if (!::getResource("/res/shadow/shadow_" <+ _shadow.id <+ ".pm")) continue;' not in src and target_shadow in src:
        src = src.replace(target_shadow, repl_shadow)
        patches += 1

    if patches == 0:
        return sk_bytes, 0
    return encode_sk(src), patches


def patch_furniture_balloon_diagnostic(sk_bytes: bytes) -> tuple[bytes, int]:
    """Log confirmed furniture appeal-balloon types at creation in test builds only."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    target = "  function addNewBalloon(model, type, param = null) {\n    local bl;"
    replacement = (
        "  function addNewBalloon(model, type, param = null) {\n"
        "    if (type == BALLOON_TYPE_SELECT_FURNTIURE || type == BALLOON_TYPE_APPROACH_FURNITURE) {\n"
        '      printf("CHARA_BALLOON_TYPE: %d\\n", type);\n'
        "    }\n"
        "    local bl;"
    )
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, replacement, 1)), 1


def patch_tutorial_furniture_diagnostic(sk_bytes: bytes) -> tuple[bytes, int]:
    """Add test-only logs around the two waits in tutorialUseFurniture (383.sk)."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    function_start = src.find("  function tutorialUseFurniture(setting) {")
    if function_start < 0:
        return sk_bytes, 0
    next_function = src.find("\n  function ", function_start + 1)
    function_end = next_function if next_function >= 0 else len(src)
    function_src = src[function_start:function_end]

    anchors = (
        (
            "    local _bl;\n    while (!_bl) {",
            '    local _bl;\n    printf("[tomotoru-tutorial] furniture balloon wait\\n");\n'
            "    while (!_bl) {",
        ),
        (
            "    }\n    _scene.setLockTapChara(true);",
            '    }\n    printf("[tomotoru-tutorial] furniture balloon ready\\n");\n'
            "    _scene.setLockTapChara(true);",
        ),
        (
            "    while (!_cm.isStateApproachFurniture()) {",
            '    printf("[tomotoru-tutorial] furniture approach wait\\n");\n'
            "    while (!_cm.isStateApproachFurniture()) {",
        ),
        (
            "    }\n\n    _tl.focusOut();",
            '    }\n    printf("[tomotoru-tutorial] furniture approach ready\\n");\n\n'
            "    _tl.focusOut();",
        ),
    )
    if any(function_src.count(anchor) != 1 for anchor, _ in anchors):
        return sk_bytes, 0

    patched_function = function_src
    for anchor, replacement in anchors:
        patched_function = patched_function.replace(anchor, replacement, 1)
    if patched_function == function_src:
        return sk_bytes, 0

    patched_src = src[:function_start] + patched_function + src[function_end:]
    return encode_sk(patched_src), 1


def patch_homeui_eventstopper(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch 384.sk (HomeUI.movePanel) so setEventStopper(false) is always reached.

    Fixes an early-return / null prev_clazz bug on initial moveTopPanel() during scene load
    where pnl_eventstopper stayed enabled forever, blocking all touches on Menu and D-pad,
    and reports any movePanel exceptions via /app_kitty/report (MOVEPANEL_ERR).
    """
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    patches = 0

    target_bgm = (
        "        local _scene = ::gamesession.getCurrentScene();\n"
        "        if (getclass(_scene) != ::SanrioGameScene) return;\n"
        '        _scene.playStageBGM(prev_clazz["unique_bgm"] != null);'
    )
    repl_bgm = (
        "        local _scene = ::gamesession.getCurrentScene();\n"
        "        if (getclass(_scene) == ::SanrioGameScene) {\n"
        '          _scene.playStageBGM(prev_clazz ? (prev_clazz["unique_bgm"] != null) : false);\n'
        "        }"
    )
    if target_bgm in src:
        src = src.replace(target_bgm, repl_bgm, 1)
        patches += 1

    target_open = "    newthread().start(function() {\n      setEventStopper(true);"
    target_close = "      setEventStopper(false);\n    }, this)"
    if target_open in src and target_close in src:
        catch_body = _fmt_exception_snippet('"MOVEPANEL_ERR: "', "::gamesession.sendReportToServer")
        src = src.replace(
            target_open,
            "    newthread().start(function() {\n      setEventStopper(true);\n      try {",
            1,
        )
        src = src.replace(
            target_close,
            f"      }} catch (ex) {{\n        {catch_body}\n      }}\n      setEventStopper(false);\n    }}, this)",
            1,
        )
        patches += 1

    # Show clean native SimpleDialog alert when AR is disabled (Home button + movePanel catch-all)
    target_ar_btn = "  function actionevent_movear(e) {\n    e.consume();"
    repl_ar_btn = (
        "  function actionevent_movear(e) {\n"
        "    e.consume();\n"
        "    if (!::ENABLE_AR) {\n"
        "      newthread().start(function() {\n"
        "        try {\n"
        "          local _dlg = ::SimpleDialog();\n"
        '          _dlg.lbl_msg.setText(::dict.get("can_not_use_AR"));\n'
        "          _dlg.show();\n"
        "        } catch (ex) {\n"
        '          ::gamesession.sendReportToServer("AR_DLG_ERR: " + ex);\n'
        "        }\n"
        "      }, this);\n"
        "      return;\n"
        "    }"
    )
    if target_ar_btn in src:
        src = src.replace(target_ar_btn, repl_ar_btn, 1)
        patches += 1

    target_ar_panel = (
        "  function movePanel(clazz, pop = false, param = null, trans = null) {\n"
        "    if (getclass(this.current_panel) == clazz) return;"
    )
    repl_ar_panel = (
        "  function movePanel(clazz, pop = false, param = null, trans = null) {\n"
        "    if (clazz == ::ARPanel && !::ENABLE_AR) {\n"
        "      newthread().start(function() {\n"
        "        local _dlg = ::SimpleDialog();\n"
        '        _dlg.lbl_msg.setText(::dict.get("can_not_use_AR"));\n'
        "        _dlg.show();\n"
        "      }, this);\n"
        "      return;\n"
        "    }\n"
        "    if (getclass(this.current_panel) == clazz) return;"
    )
    if target_ar_panel in src:
        src = src.replace(target_ar_panel, repl_ar_panel, 1)
        patches += 1

    # Fix saveImage RGBAImage dimensions to match sk3dview.bnd.w/h (sprite.tex0)
    target_save_img = (
        "  function saveImage(sprite, path, width, height) {\n"
        "    local rgba_image = RGBAImage(width, height);\n"
        "    local x = 0;\n"
        "    local y = 0;\n"
        "    local w = getGameScene().getStage().sk3dview.bnd.w;\n"
        "    local h = getGameScene().getStage().sk3dview.bnd.h;"
    )
    repl_save_img = (
        "  function saveImage(sprite, path, width, height) {\n"
        "    local x = 0;\n"
        "    local y = 0;\n"
        "    local w = getGameScene().getStage().sk3dview.bnd.w;\n"
        "    local h = getGameScene().getStage().sk3dview.bnd.h;\n"
        "    local rgba_image = RGBAImage(int(w), int(h));"
    )
    if target_save_img in src:
        src = src.replace(target_save_img, repl_save_img, 1)
        patches += 1

    if patches == 0:
        return sk_bytes, 0

    return encode_sk(src), patches


def patch_missing_pm_fallback(sk_bytes: bytes) -> tuple[bytes, int]:
    """Patch SK3DObject.sk (in main.sxr) with smart Sanrio character, furniture, and shadow .pm fallbacks."""
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, 0

    src = _decompile_sk_bytes(sk_bytes)
    if 'src.endsWith(".pm")' in src:
        return sk_bytes, 0

    target = '      if (!r) throw Exception("source path not found : " <+ src);'
    repl = (
        '      if (!r && src.endsWith(".pm")) {\n'
        '        local _fb = "/res/facial/kitty_face.pm";\n'
        '        if (src.indexOf("/res/clothes/") >= 0) {\n'
        '          local _keys = ["mymelo", "purin", "cinnamon", "kiki", "lala", "keroppi", "pocha", "mello", "mell", "ribon", "kitty"];\n'
        "          foreach (_k in _keys) {\n"
        '            if (src.endsWith("/" + _k + ".pm")) {\n'
        '              _fb = "/res/facial/" + _k + "_face.pm";\n'
        "              break;\n"
        "            }\n"
        "          }\n"
        '        } else if (src.indexOf("/furniture/") >= 0) {\n'
        '          _fb = "/res/goods/goods_1/flower.pm";\n'
        '          if (src.indexOf("table") >= 0 || src.indexOf("desk") >= 0 || src.indexOf("dining") >= 0) {\n'
        '            _fb = "/res/goods/mv/table_mv.pm";\n'
        '          } else if (src.indexOf("book") >= 0 || src.indexOf("shelf") >= 0) {\n'
        '            _fb = "/res/goods/goods_1/book.pm";\n'
        '          } else if (src.indexOf("sewing") >= 0 || src.indexOf("machine") >= 0) {\n'
        '            _fb = "/res/goods/goods_1/sewingmachine_cloth_good.pm";\n'
        '          } else if (src.indexOf("balloon") >= 0 || src.indexOf("swing") >= 0 || src.indexOf("trampoline") >= 0) {\n'
        '            _fb = "/res/goods/goods_1/balloon.pm";\n'
        '          } else if (src.indexOf("pie") >= 0 || src.indexOf("cake") >= 0 || src.indexOf("tea") >= 0 || src.indexOf("cafe") >= 0 || src.indexOf("kitchen") >= 0 || src.indexOf("cup") >= 0) {\n'
        '            _fb = "/res/goods/goods_1/applepie_tray.pm";\n'
        '          } else if (src.indexOf("music") >= 0 || src.indexOf("piano") >= 0 || src.indexOf("tambourine") >= 0) {\n'
        '            _fb = "/res/goods/goods_1/tambourine.pm";\n'
        "          }\n"
        '        } else if (src.indexOf("/shadow/") >= 0) {\n'
        '          _fb = "/efx/furniture_select/plane_1010.pm";\n'
        "        }\n"
        "        r = ::getResource(_fb);\n"
        "      }\n"
        '      if (!r) throw Exception("source path not found : " <+ src);'
    )
    if target not in src:
        return sk_bytes, 0

    return encode_sk(src.replace(target, repl, 1)), 1


def apply_debug_patch(
    entity_name: str, sk_bytes: bytes, include_telemetry: bool = True
) -> tuple[bytes, str | None]:
    """Dispatch runtime compatibility & debug Squirrel patches by entity name.

    When include_telemetry=False (release offline/online modes), applies all Android 12+
    and bug fixes (AR alert, MediaStore screenshots, 376/421 dialogue softlock, CDN fallbacks)
    without injecting live /app_kitty/report crash hooks.
    """
    if sk_bytes[:2] != b"\xfa\xfa":
        return sk_bytes, None

    if entity_name == "107":
        patched, count = patch_load_arutils_addon(sk_bytes)
        if count > 0:
            return patched, "Enabled ARUtils addon load (sksmartar) independently of ENABLE_AR in 107.sk"
    elif entity_name in ("114", "129") and include_telemetry:
        patched, count = patch_debug_hooks(entity_name, sk_bytes)
        if count > 0:
            return patched, f"Injected {count} live error hook(s) into {entity_name}.sk"
    elif entity_name == "130":
        patched, count = patch_missing_furniture_script(sk_bytes)
        if count > 0:
            return patched, "Guarded missing furniture scripts in talk scenes (130.sk)"
    elif entity_name == "288" and include_telemetry:
        patched, count = patch_furniture_balloon_diagnostic(sk_bytes)
        if count > 0:
            return patched, "Logged furniture appeal-balloon types in test build (288.sk)"
    elif entity_name == "383" and include_telemetry:
        patched, count = patch_tutorial_furniture_diagnostic(sk_bytes)
        if count > 0:
            return patched, "Logged tutorial furniture wait transitions in test build (383.sk)"
    elif entity_name == "158":
        patched, count = patch_missing_bgm_fallback(sk_bytes)
        if count > 0:
            return patched, f"Injected {count} missing-BGM fallback(s) into 158.sk"
    elif entity_name == "194":
        patched, count = patch_disable_ar(sk_bytes)
        if count > 0:
            return patched, "Disabled AR (ENABLE_AR <- false) in 194.sk"
    elif entity_name == "267":
        patched, count = patch_stageobject_null_effect(sk_bytes)
        if count > 0:
            return patched, "Guarded StageObject.setEffectScript(null) in 267.sk"
    elif entity_name == "270":
        patched, count = patch_missing_icon_fallback(sk_bytes)
        if count > 0:
            return patched, f"Injected {count} missing-icon fallback(s) into 270.sk"
    elif entity_name == "376":
        patched, count = patch_charafocus_finish_mdl(sk_bytes)
        if count > 0:
            return patched, "Fixed undefined _mdl -> this.model in 376.sk (CharaFocusPanel._finishProcess)"
    elif entity_name == "384":
        patched, count = patch_homeui_eventstopper(sk_bytes)
        if count > 0:
            return patched, f"Patched HomeUI guards/AR alert/screenshots ({count}) in 384.sk"
    elif entity_name == "421":
        patched, count = patch_sentence_processor_cleanup(sk_bytes)
        if count > 0:
            return patched, "Guarded SentenceProcessor._finishProcess() cleanup in 421.sk"
    elif entity_name == "SK3DObject.sk":
        patched, count = patch_missing_pm_fallback(sk_bytes)
        if count > 0:
            return patched, f"Injected {count} missing-3D-model fallback(s) into SK3DObject.sk"

    return sk_bytes, None
