# Security Policy / Chính sách bảo mật

## Supported Versions

| Version | Supported |
| ------- | --------- |
| `0.1.x` / `main` | ✅ |

## Design & Privacy Guarantees

- **No hardcoded credentials**: API keys (`GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `FIGMA_TOKEN`) are never bundled in source code or packaged binaries.
- **No secret persistence**: Keys entered in the Web Control Panel stay in memory only and are stripped from saved JSON configs, `session.json`, and HTML/Markdown reports.
- **Local-only Web UI**: The control panel binds to loopback (`127.0.0.1`) by default and protects all mutating endpoints with a per-session `X-VQA-Token` CSRF header.
- **Safe file handling**: APK/IPA uploads, custom checklist CRUD, and report serving strictly validate filenames and reject directory traversal (`..`, nested paths).

## Reporting a Vulnerability

**Do not open a public GitHub Issue for security vulnerabilities.**

Please report security issues privately using GitHub Security Advisories:
https://github.com/chuotbeo8x/android-visual-qa/security/advisories/new

Include:
1. A clear description of the vulnerability and its potential impact.
2. Steps or a proof-of-concept to reproduce the issue.
3. Your environment (OS, Python version, packaged binary vs source).

We aim to acknowledge reports within **72 hours** and coordinate a fix before public disclosure.
