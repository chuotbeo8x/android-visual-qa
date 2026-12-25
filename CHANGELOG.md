# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added
- **Web (Playwright) testing support** (`ui_visual_qa/web.py`, optional `[web]` extra): prefers system Chrome/Edge, adds `web-desktop`, `web-desktop-dark`, `web-tablet`, `web-mobile`, `web-mobile-dark` responsive profiles, `checklists/web_responsive.md`, URL scheme validation, and DOM diagnostics (`pageerror`, `console.error`, HTTP 4xx/5xx, broken images, horizontal overflow).
- **6 Enterprise QA upgrades** across mobile & web:
  1. **Self-healing semantic replay** (`FlowStep` stores `target_label`, `target_resource_id`, `target_class`, `x_norm`, `y_norm` and resolves targets semantically across viewports).
  2. **False-positive reduction & baseline diff upgrade**: dynamic `--ignore-region` masking, `--mask-selector` on Web, pure-Pillow 8×8 perceptual **SSIM** with antialiasing suppression (`>= 0.995`), and `.vqa-ignore.json` (`--ignore-file`) known-issue rules.
  3. **Deterministic WCAG 2.2 AA accessibility & contrast checks**: exact W3C contrast ratio on mobile elements and DOM contrast + structural a11y checks (`lang`, `alt`, accessible names, heading order) on Web.
  4. **Core Web Vitals & Playwright Trace**: `LCP`, `CLS`, `FCP`, `TTFB`, `js_heap_mb` in `PerfSnapshot`, `[WEB_CLS_SHIFT]` diagnostic, and `--web-trace` → `trace.zip`.
  5. **Interactive Web Login & Session Saver**: `ui-visual-qa web-login` CLI and Control Panel login/save/cancel buttons (CSRF-protected `/api/web/login-{start,save,cancel}`) exporting `storage_state.json`.
  6. **Platform-aware AI prompts & smoke assertions**: tailored Android/iOS/Web exploration/QA/Figma prompts, auto-switching default Mission text in the Control Panel, and `--expect-text` / `--forbid-text` checks.
- **Redesigned Web Control Panel UI**: streamlined 3-step layout, sticky sidebar, collapsible advanced sections, inline SVG icons, toast notifications, and Web profile ordering (`web-desktop` first, `offline` last).
- Open-source community files: `LICENSE` (MIT), `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CHANGELOG.md`, GitHub Issue/PR templates, and `dependabot.yml`.
- Safe release asset attachment (`--clobber` fallback) in `build-windows.yml` to avoid races with `build-macos.yml` on tag pushes.

### Changed
- Renamed repository, Python package, CLI entrypoint, and packaged executables to **`ui-visual-qa` / `ui_visual_qa` / `UiVisualQA`** (from `android-visual-qa` / `mobile-visual-qa`) to reflect full Android, iOS, and Web support.
- Updated `pyproject.toml` metadata, keywords (`web-testing`, `playwright`, `accessibility`, `wcag`, `core-web-vitals`), classifiers, and repository URLs.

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
