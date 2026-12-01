# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Optional CC0 loading-art and audio replacements for test APKs.
- A separate application ID workflow for installing Android test APKs side by side.
- CI notification to Tomotoru Builds after successful checks on `main`.

### Changed

- Documented Windows Android tooling for offline APK builds.
- Improved resilience of the Maven test-fixture download with retries and a mirror.
- Expanded repository onboarding and APK usage documentation.

### Fixed

- Preserve dialogue scenes when a referenced furniture script is missing.

## [0.4.0] - 2026-11-26

### Added

- Extracted the Android APK build pipeline and reverse-engineering tools into this repository.
- Added tools for SXR asset archives and Squirrel bytecode, including extraction, packing, parsing, encoding, decompilation, and metadata export.
- Added support for original, offline, offline-test, online, and online-test APK builds, including the pinned `tomoffline` server submodule.
- Added automated tests, CI build verification, and onboarding documentation.

[Unreleased]: https://github.com/bringbacktomotoru/tools/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/bringbacktomotoru/tools/releases/tag/v0.4.0
