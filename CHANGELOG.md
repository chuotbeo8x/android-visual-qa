# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- Open-source community files: `LICENSE` (MIT), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CHANGELOG.md`, GitHub Issue/PR templates, and `dependabot.yml`.
- Updated `pyproject.toml` open-source metadata (license, authors, keywords, classifiers, URLs).
- Safe release asset attachment (`--clobber` fallback) in `build-windows.yml` to avoid races with `build-macos.yml` on tag pushes.

### Changed
- Renamed repository, Python package, and CLI entrypoint from `android-visual-qa` / `android_visual_qa` to `mobile-visual-qa` / `mobile_visual_qa` to reflect full Android and iOS support.

## [0.1.0] - 2026-12-24

### Added
- **4-layer automated mobile Visual QA**: Android (`adb` / headless Emulator) and iOS (iOS Simulator `xcrun simctl` / physical iPhone via WebDriverAgent HTTP API).
- **Multi-provider Vision LLM support**: Gemini, Claude, OpenAI (with custom `OPENAI_BASE_URL`), and offline `mock` provider.
- **Exploration strategies & guardrails**: `breadth`, `deep`, `chaos`, `guided` (with `--scenario`), forbidden-label safety guardrails, deep links, and anti-loop recovery.
- **Matrix testing (`--matrix`)**: 9 built-in profiles (`light`, `dark`, `large-font`, `xl-font`, `dark-large-font`, `compact`, `tablet`, `landscape`, `offline`) plus inline custom specs, with guaranteed device restore in `finally:`.
- **Deterministic detectors**: static XML checks (touch targets `< 44dp/pt`, clipping, overlapping clickables, missing accessibility labels, suspicious leaked text), pixel checks (blank screen, Flutter yellow-black overflow stripes), extended logcat crash/ANR/OOM/overflow parser, and baseline pixel diff (`compare`).
- **Semantic Figma comparison (`figma-compare`)**: local PNG folder or Figma REST API (`--figma-url` + Design Tokens extraction), system-bar cropping presets (Android & iOS), side-by-side images, and `fidelity_score`.
- **App-agnostic multi-checklist management**: built-in shared checklists (`default.md`, `accessibility.md`, `strict_release.md`, `figma_fidelity.md`), Web UI checklist CRUD/override/revert (`custom_checklists/`), quick inline rules (`--extra-rule`), and generic JSON presets (`standard.json`, `full_matrix.json`).
- **Installed-app & foreground-app pickers**: detect current foreground app and scan/filter installed packages directly from connected Android or iOS devices without requiring an `.apk`/`.ipa`.
- **Platform-separated Web Control Panel (`ui`)**: loopback (`127.0.0.1`) with CSRF protection, strictly scoped per host OS (`android` on Windows/Linux, `ios` on macOS, overridable via `--platform`).
- **Packaged apps & CI workflows**: standalone Windows `AndroidVisualQA.exe` (`build-windows.yml`), macOS `MobileVisualQA` binary (`build-macos.yml` on `macos-15`), `Start-Visual-QA.bat`, `Start-Visual-QA.command`, and HTML / Markdown / JSON / JUnit XML reporting with CI quality gate (`--fail-on`).
