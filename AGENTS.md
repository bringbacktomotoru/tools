# AGENTS.md — Tomotoru Tools

## Project in one minute

This repository is the **Tomotoru Tools** toolkit: a Python 3.10+ package that builds,
patches, signs, and inspects Android APKs for **Tomotoru** (*Hello Kitty Happy Life*) by
CyberStep. It downloads and SHA-256-verifies the unmodified v1.0.4 base APK, produces
`original`, `offline`, `offline-test`, `online`, and `online-test` variants, patches SXR
asset archives and CyberStep `.sk` Squirrel bytecode, can embed the Java offline server
from the `tomoffline` submodule into `classes.dex`, and can decompile/index the game's
scripts and `.conf` metadata.

It is **not** the game source, the Node server, the offline-server source, or the
distributable-release repository. Those live in sibling repositories
(`game`, `server`, `offline`, `builds`). The Git repository is the `tools/` directory;
the workspace parent is not a Git repository.

## Read the wiki first

Before making changes, read the repository wiki for onboarding, architecture, file map,
build flow, testing, and known limitations:

**https://github.com/bringbacktomotoru/tools/wiki**

Start with `Home`, `Architecture`, `Build-Pipeline`, `Testing-and-CI`, and
`Contributing-and-Safety`. If the wiki has not been initialized yet, use `README.md`,
`docs/debug-assets.md`, `ANDROID_DEVICE_SMOKE.md`, and the source docstrings as the
fallback. The wiki is a guide; the code and tests are the source of truth.

## Scope and boundaries

- Work only in this repository unless the user explicitly asks otherwise.
- Do not modify or commit changes in sibling repositories. `tomoffline` is a pinned
  submodule: do not commit changes made inside it as if they were tools changes.
- Do not rewrite history, force-push, or run destructive Git commands.
- Preserve unrelated user work. Inspect `git status` and the diff before staging.
- Do not commit generated content: `.cache/`, `dist/`, `extracted/`, `decompiled/`,
  `tests/.cache/`, `*.idsig`, or `extracted_strings.json`.
- Never commit keystores, passwords, tokens, or signing secrets.

## Safety rules

- Never update, uninstall, clear data from, or debug the installed production app
  `com.cyberstep.sanriocharacters`. It contains user progress and a different signing
  certificate.
- The documented workflows do **not** use ADB. Do not add ADB/device operations unless
  the user explicitly requests them and understands the risk.
- Use test package IDs, test builds, and test accounts. The parallel-APK workflow
  defaults to `com.cyberstep.sanriocharacters.smoketest`.
- Debug PNG replacement is restricted to `offline-test`/`online-test`; debug audio is
  opt-in. Do not make either implicit.
- Keep test keystores private. Default temporary debug keys are not stable update keys.

## Setup

```bash
cd tools
git status --short --branch
git submodule update --init -- tomoffline   # needed for offline builds and Java tests
python -m venv .venv
source .venv/bin/activate                    # Windows: .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

Fetch the verified base APK and prepare inspection fixtures:

```bash
tomotoru-fetch-base --extract-sxr
python -m tools.assets.sxr_extract
python -m tools.squirrel.decompile
python -m tools.squirrel.export_conf
```

## Common commands

```bash
# APK builds
tomotoru-build --mode original
tomotoru-build --mode offline
tomotoru-build --mode offline-test
tomotoru-build --mode online --url https://your-server.example.com
tomotoru-build --mode online-test

# Equivalent module entry points
python -m tools.build.build_apk --mode offline
python -m tools.assets.fetch_base --extract-sxr

# Tests
python -m pytest -v
python -m pytest tests/test_decompiler.py -v
python -m pytest tests/test_sxr_and_patcher.py -v
```

## Key files

| Path | Purpose |
| --- | --- |
| `tools/build/build_apk.py` | Main build orchestration and URL/debug patching. |
| `tools/assets/fetch_base.py` | Download/verify base APK; extract SXR assets. |
| `tools/assets/sxr_extract.py` | SXR parsing, decryption, decompression, extraction. |
| `tools/assets/sxr_pack.py` | SXR patching/repacking. |
| `tools/squirrel/sk_parser.py` | `.sk` header/token/string parser. |
| `tools/squirrel/sk_decompiler.py` | `.sk` token stream to readable source. |
| `tools/squirrel/sk_encoder.py` | Squirrel source to `.sk` bytecode. |
| `tools/squirrel/patch.py` | Exact-text runtime/debug Squirrel patches. |
| `tools/android/embed_server.py` | Compile/merge the embedded Java offline server into DEX. |
| `tools/android/sign_apk.py` | `zipalign` + `apksigner` + verify. |
| `tools/android/parallel_apk.py` | Opt-in separate application ID via apktool. |
| `tests/sakana_wire.py` | Reference Blowfish/zlib wire codec for tests. |
| `.github/workflows/ci.yml` | CI contract and Builds dispatch. |

## Verification before finishing

- Run the narrow tests for the area you changed, then `python -m pytest -v` when
  fixtures and toolchains are available.
- For build-pipeline changes, build all modes that CI builds:
  `original`, `offline`, `offline-test`, `online`, and `online-test`; compare the
  `original` output byte-for-byte with `.cache/tomotoru_v1.0.4.apk`.
- For SXR or Squirrel changes, verify both normal mode (URL-only, no telemetry) and
  test/debug mode (runtime patches and telemetry) as applicable.
- For submodule updates, test against the desired `offline` revision first, then update
  and commit only the submodule pointer in `tools`.
- Update `README.md`, `docs/`, and the wiki when behavior or prerequisites change.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `ANDROID_HOME` / `ANDROID_SDK_ROOT` | Locate Android SDK build-tools/platforms. |
| `JAVA_HOME` | Locate JDK tools (`java`, `javac`, `keytool`). |
| `TOMOTORU_ANDROID_JAR` | Override `android.jar` selection. |
| `TOMOTORU_SMALI_JAR` | Java classpath for smali/baksmali JARs on Windows. |
| `TOMOTORU_D8_JAR` | Override the Android SDK `d8.jar`. |
| `TOMOTORU_OFFLINE_SOURCE` | Read-only alternate `tomoffline` Java source checkout. |
| `ONLINE_SERVER_URL` | Default URL for `--mode online`. |
| `SIGNING_KS_PASS`, `SIGNING_KEY_PASS`, `SIGNING_KEY_ALIAS` | Signing credentials. |
| `GITHUB_TOKEN` / `GH_TOKEN` | Optional token for the base-APK download. |

See the wiki for details, caveats, and version-specific limitations.
