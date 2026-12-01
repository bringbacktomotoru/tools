# Tomotoru Tools

Build Android APKs and inspect the game data of **Tomotoru** (*Hello Kitty Happy Life*) by CyberStep. The APK builder downloads and verifies the original game APK, then creates original, offline, or server-connected builds. Asset tools extract and repack SakanaGL SXR archives; Squirrel tools parse, encode, decompile, and index game scripts and configuration metadata.

[Download game APKs][apk-releases] · [Browse preserved game files][game] · [Technical wiki][wiki]

For ready-to-install APKs, use [Tomotoru Builds][apk-releases]. The **Offline APK** has a server built into the app, needs no Internet or separate server, and saves progress on your device. The **official Online APK** connects over the Internet to the server run by this project's maintainer. That server must be available to play, and it stores your progress.

## Quick start

Use Python 3.10 or newer. Install a JDK (CI uses JDK 17). Patched APK builds need Android SDK build-tools (`zipalign` and `apksigner`); offline builds additionally need an Android platform JAR, `dalvik-exchange` or `dx`, and `smali` and `baksmali` on `PATH`. On Ubuntu 24.04:

```bash
sudo apt-get install openjdk-17-jdk-headless zipalign apksigner smali \
    dalvik-exchange libandroid-23-java
```

Clone this repository. The `tomoffline` submodule pins the [embedded Java server][offline] used by offline APKs and Java integration tests.

```bash
git clone https://github.com/bringbacktomotoru/tools.git
cd tools
git submodule update --init --recursive
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

The recursive submodule command is also suitable for older checkouts or after pulling an updated pin.

`tomoffline` is a submodule pinned to an exact commit, so the tools build uses that revision reproducibly; it does not automatically follow the latest offline-server commit. To test offline-server changes before pinning them, check out the `offline` repository separately and temporarily point the local submodule worktree at the desired revision (or use a local branch). Once verified, update the submodule pointer in this repository and commit that pointer. Do not commit generated changes inside the submodule as tools changes.

### Windows offline-test builds

The Windows offline builder uses `d8` from the Android SDK (the Linux builder continues to use `dx`). Set `ANDROID_HOME` to an SDK with `build-tools` and a platform `android.jar`, and `JAVA_HOME` to JDK 17. Smali and baksmali can be run from Maven Central's `org.smali` 2.5.2 artifacts and their runtime dependencies; set `TOMOTORU_SMALI_JAR` to a Java classpath such as `C:\tools\smali\*`. The tested Maven Central JAR set was `org.smali:{smali,baksmali,dexlib2,util}:2.5.2`, `org.antlr:{antlr,antlr-runtime}:3.5.2`, `org.antlr:stringtemplate:3.2.1`, `com.beust:jcommander:1.64`, `com.google.guava:guava:27.1-android`, `com.google.guava:failureaccess:1.0.1`, `com.google.code.findbugs:jsr305:3.0.2`, `com.google.errorprone:error_prone_annotations:2.1.3`, `com.google.j2objc:j2objc-annotations:1.1`, and `com.google.guava:listenablefuture:9999.0-empty-to-avoid-conflict-with-guava`. Obtain the SDK build-tools/platform and JDK from their official Android and JDK distributions. Set `TOMOTORU_ANDROID_JAR` to select a specific platform JAR instead of SDK auto-detection.

To build against a separate offline-server checkout without changing the `tomoffline` submodule, set `TOMOTORU_OFFLINE_SOURCE` to either that checkout's root or its `src/main/java/com/tomotoru/offline` directory. For example, in PowerShell:

```powershell
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
$env:JAVA_HOME = "C:\path\to\jdk-17"
$env:PATH = "$env:JAVA_HOME\bin;$env:ANDROID_HOME\build-tools\android-15;$env:PATH"
$env:TOMOTORU_ANDROID_JAR = "$env:ANDROID_HOME\platforms\android-35\android.jar"
$env:TOMOTORU_SMALI_JAR = "C:\tools\smali\*"
$env:TOMOTORU_OFFLINE_SOURCE = "C:\path\to\tomoffline-integration"
python -m tools.build.build_apk --mode offline-test --apk C:\path\to\verified-original.apk `
    -o dist\tomotoru-offline-gameplay-test.apk
& "$env:ANDROID_HOME\build-tools\android-15\apksigner.bat" verify --verbose `
    dist\tomotoru-offline-gameplay-test.apk
Get-FileHash dist\tomotoru-offline-gameplay-test.apk -Algorithm SHA256
```

`TOMOTORU_OFFLINE_SOURCE` only selects Java inputs; the builder does not write to that checkout.

### Build APKs

The builder downloads the unmodified Android v1.0.4 APK from the [`v0.0.1` base-assets release][base-release] and verifies its SHA-256. The original APK is neither revival edition. A game source checkout is unnecessary. Use `--apk PATH` to supply an existing base APK. Outputs default to `dist/`.

```bash
tomotoru-build --mode original
tomotoru-build --mode offline
tomotoru-build --mode offline-test
tomotoru-build --mode online --url https://your-server.example.com
tomotoru-build --mode online-test
```

| Mode | Behavior |
| --- | --- |
| `original` | Copies the base APK byte for byte. |
| `offline` | Starts the embedded Java server at `127.0.0.1:18080` and saves progress on the device. |
| `offline-test` | Adds debug telemetry and test settings to the offline APK. |
| `online` | Builds a custom APK for the server you set with `--url` or `ONLINE_SERVER_URL`. Progress is saved on that server. |
| `online-test` | Builds a test APK with debug telemetry. It defaults to `http://127.0.0.1:18880` for local testing. |

All four patched modes include the runtime compatibility and dual-stack DNS fixes. They use temporary debug signing keys by default. To install updates over a previous patched build, sign both with the same keystore (`--keystore`, `SIGNING_KS_PASS`, `SIGNING_KEY_PASS`, `SIGNING_KEY_ALIAS`).

CC0 replacement artwork and audio are opt-in diagnostics for `offline-test` and `online-test`; normal builds are unchanged. See [the CC0 asset notes](docs/debug-assets.md) for options, provenance, and verification details.

The runtime fixes guard missing furniture scripts in dialogue scenes: if the
script resource is absent, the builder preserves the scene instead of calling
`setScript(null)`. This does not restore the missing script or model.

`python -m tools.build.build_apk` and `python -m tools.assets.fetch_base` are equivalent to `tomotoru-build` and `tomotoru-fetch-base`.

### Run tomoserver locally

Build `online-test` as above. With Node.js installed, extract the base assets and set up [tomoserver][server] in a sibling directory:

```bash
tomotoru-fetch-base --extract-sxr
git clone https://github.com/bringbacktomotoru/server.git ../server
cd ../server
npm ci
node scripts/sync-assets.mjs ../tools/.cache/sxr
PORT=18880 SESSION_SECRET="$(openssl rand -hex 32)" npm start
```

In another terminal, run `adb reverse tcp:18880 tcp:18880` to let the app on a connected Android device reach that server. For LAN testing instead, build with `--url http://<computer-lan-ip>:18880` and start the server with `HOST=0.0.0.0`. The default manifest and assets are for the original APK; for a patched APK, follow the server README's `prepare-apk-assets.py` instructions and serve its matching `pkg.json` and bundles. Otherwise the client can download original files over patched ones.

## Inspect the game assets

Run these commands from the tools checkout:

```bash
tomotoru-fetch-base --extract-sxr
python -m tools.assets.sxr_extract
python -m tools.squirrel.decompile
python -m tools.squirrel.export_conf
python -m tools.squirrel.strings
```

The extractor reads `.cache/sxr/` by default, or `sxr/` when present. It unpacks entities into `extracted/`. The batch decompiler writes `.sq` files by SXR bundle into `decompiled/squirrel/`, builds `decompiled/resource_index.json`, and mirrors scripts by game path in `decompiled/tree/`. Use `--force` to re-decompile existing outputs, `--no-tree` to omit the mirror, or `--no-index` to skip both indexing and mirroring.

The config exporter reads the extracted `.conf` bytecode and writes `decompiled/game_metadata.json`. Pass `--output ../game/game/metadata/game_metadata.json` to explicitly export it into a separate game checkout. `tools.squirrel.strings` writes `extracted_strings.json`.

| Module | Purpose |
| --- | --- |
| [`tools.assets.sxr_pack`](tools/assets/sxr_pack.py) | Repack SXR bundles while preserving compression, encryption, and alignment. Run with `--help` for options. |
| [`tools.squirrel.sk_parser`](tools/squirrel/sk_parser.py) | Inspect a single CyberStep `.sk` bytecode file. |
| [`tools.squirrel.sk_decompiler`](tools/squirrel/sk_decompiler.py) | Decompile a single `.sk` script. |
| [`tools.squirrel.sk_encoder`](tools/squirrel/sk_encoder.py) | Encode Squirrel source to `.sk` bytecode. |
| [`tools.squirrel.map_resources`](tools/squirrel/map_resources.py) | Regenerate the resource index and logical tree from existing outputs. |
| [`tools.android.sign_apk`](tools/android/sign_apk.py) | Align, sign, and verify a repacked APK. |

## Run tests

From the tools checkout, install the test dependencies and prepare the same fixtures used in CI:

```bash
python -m pip install -e ".[dev]"
tomotoru-fetch-base --extract-sxr
python -m tools.assets.sxr_extract
python -m tools.squirrel.decompile
python -m tools.squirrel.export_conf
tomotoru-build --mode offline
mkdir -p tests/.cache
curl -fsSL https://repo.maven.apache.org/maven2/org/json/json/20231013/json-20231013.jar \
    -o tests/.cache/org-json.jar
python -m pytest -v
```

The server's optional Python interoperability test reads `tests/sakana_wire.py`. After installing `.[dev]` in the tools virtual environment, run `npm test` from the server checkout. Set `TOMOTORU_TOOLS_DIR` if the tools checkout is somewhere other than `../tools`.

## APK releases and reproducibility

Tools tags version the Python tooling. [Tomotoru Builds][builds] owns the workflows, original release assets, and distributable APKs. Tools CI builds APKs to verify the CLI and runs tests against the resulting files.

After a successful CI run for a push to `main`, this repository sends the `upstream-changed` `repository_dispatch` event to Tomotoru Builds. The payload contains `repo` (this repository's full `owner/name`) and `sha` (the tested commit). Configure the `BUILDS_DISPATCH_TOKEN` Actions secret with a fine-grained token authorized to access the Builds repository and create repository dispatches. Without the secret, CI still succeeds and simply skips the notification. The destination defaults to `bringbacktomotoru/builds`; set the Actions variable `BUILDS_REPOSITORY` to `owner/name` to override it.

The initial tools import came from [game v0.3.0][pre-split], where the original build entry points remain available for that historical tag. The old fetcher can use the new asset location via `--url`, or the old builder can use a verified base APK via `--apk`. To rebuild an APK published by Tomotoru Builds, use the tools revision recorded there, initialize its pinned `tomoffline` submodule, and supply the same server URL and signing key. Modified APKs need not be byte-for-byte identical across build environments or signing keys.

[game]: https://github.com/bringbacktomotoru/game
[builds]: https://github.com/bringbacktomotoru/builds
[apk-releases]: https://github.com/bringbacktomotoru/builds/releases
[base-release]: https://github.com/bringbacktomotoru/builds/releases/tag/v0.0.1
[wiki]: https://github.com/bringbacktomotoru/tools/wiki
[offline]: https://github.com/bringbacktomotoru/offline
[server]: https://github.com/bringbacktomotoru/server
[pre-split]: https://github.com/bringbacktomotoru/game/tree/v0.3.0
