"""Web browser driver via optional Playwright (prefers installed Chrome/Edge)."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import time
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from .adb import AdbError, DeviceInfo, PerfSnapshot
from .annotator import get_image_size

_SIZE_RE = re.compile(r"^\s*(\d+)\s*x\s*(\d+)\s*$", re.IGNORECASE)
_DISALLOWED_SCHEMES = {"file", "javascript", "data", "vbscript", "chrome", "about"}

_DOM_EXTRACT_JS = r"""
() => {
  const vw = window.innerWidth || document.documentElement.clientWidth || 1280;
  const vh = window.innerHeight || document.documentElement.clientHeight || 720;
  const results = [];
  const seen = new Set();
  const selector = [
    'a[href]', 'button', 'input', 'textarea', 'select',
    '[role="button"]', '[role="link"]', '[role="tab"]', '[role="menuitem"]',
    '[role="checkbox"]', '[role="radio"]', '[role="switch"]', '[role="textbox"]',
    '[onclick]', 'h1', 'h2', 'h3', 'h4', 'p', 'label', 'img', 'span', 'div'
  ].join(',');

  const nodes = document.querySelectorAll(selector);
  for (const el of nodes) {
    if (results.length >= 120) break;
    const tag = (el.tagName || '').toLowerCase();
    const rect = el.getBoundingClientRect();
    if (!rect || rect.width < 8 || rect.height < 8) continue;
    if (rect.bottom < 0 || rect.top > vh || rect.right < 0 || rect.left > vw) continue;

    const style = window.getComputedStyle(el);
    if (!style || style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') <= 0.05) {
      continue;
    }

    const role = (el.getAttribute('role') || '').toLowerCase();
    const inputType = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : '';
    const isEditable = (
      tag === 'textarea' ||
      (tag === 'input' && !['hidden', 'checkbox', 'radio', 'button', 'submit', 'reset', 'image', 'file'].includes(inputType)) ||
      role === 'textbox' ||
      el.isContentEditable
    );
    const isCheckable = (
      (tag === 'input' && (inputType === 'checkbox' || inputType === 'radio')) ||
      role === 'checkbox' || role === 'radio' || role === 'switch'
    );
    const isClickable = (
      tag === 'a' || tag === 'button' || tag === 'select' ||
      (tag === 'input' && ['button', 'submit', 'reset', 'checkbox', 'radio'].includes(inputType)) ||
      ['button', 'link', 'tab', 'menuitem', 'checkbox', 'radio', 'switch'].includes(role) ||
      el.hasAttribute('onclick') ||
      style.cursor === 'pointer' ||
      isEditable || isCheckable
    );
    const isScrollable = (
      (style.overflowY === 'auto' || style.overflowY === 'scroll' || style.overflowX === 'auto' || style.overflowX === 'scroll') &&
      (el.scrollHeight > el.clientHeight + 20 || el.scrollWidth > el.clientWidth + 20)
    );
    const isImg = tag === 'img';

    let text = '';
    if (tag === 'input' || tag === 'textarea') {
      text = (el.value || el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').trim();
    } else if (isImg) {
      text = (el.getAttribute('alt') || el.getAttribute('title') || '').trim();
    } else if (tag === 'div' || tag === 'span') {
      // Skip large wrapper divs/spans unless they are interactive or direct leaf text
      const hasBlockChildren = el.children.length > 0 && Array.from(el.children).some(c =>
        ['DIV', 'SECTION', 'ARTICLE', 'MAIN', 'HEADER', 'FOOTER', 'NAV', 'UL', 'OL', 'TABLE', 'FORM'].includes(c.tagName)
      );
      if (!isClickable && !isScrollable && hasBlockChildren) continue;
      const direct = (el.innerText || '').trim();
      if (!isClickable && (!direct || el.children.length > 2)) continue;
      text = direct;
    } else {
      text = (el.innerText || el.textContent || el.getAttribute('aria-label') || '').trim();
    }
    text = text.replace(/\s+/g, ' ').slice(0, 120);
    const ariaLabel = (el.getAttribute('aria-label') || '').trim().slice(0, 120);
    const placeholder = (el.getAttribute('placeholder') || '').trim().slice(0, 120);

    if (!isClickable && !isEditable && !isCheckable && !isImg && !text && !ariaLabel) continue;
    const x1 = Math.max(0, Math.round(rect.left));
    const y1 = Math.max(0, Math.round(rect.top));
    const w = Math.round(Math.min(vw - x1, rect.width));
    const h = Math.round(Math.min(vh - y1, rect.height));
    if (w < 8 || h < 8) continue;

    const dedupKey = `${tag}|${role}|${text}|${x1}|${y1}|${w}|${h}`;
    if (seen.has(dedupKey)) continue;
    seen.add(dedupKey);

    results.push({
      tag,
      role,
      text,
      ariaLabel,
      placeholder,
      id: (el.id || '').slice(0, 80),
      name: (el.getAttribute('name') || '').slice(0, 80),
      inputType,
      x: x1,
      y: y1,
      width: w,
      height: h,
      clickable: isClickable,
      editable: isEditable,
      checkable: isCheckable,
      scrollable: isScrollable,
    });
  }
  return results;
}
"""

_DOM_DIAGNOSTICS_JS = r"""
() => {
  const docEl = document.documentElement;
  const body = document.body;
  const innerW = window.innerWidth || docEl.clientWidth || 0;
  const scrollW = Math.max(docEl.scrollWidth || 0, body ? (body.scrollWidth || 0) : 0);
  const broken = [];
  for (const img of document.querySelectorAll('img')) {
    const r = img.getBoundingClientRect();
    const visible = r.width > 0 && r.height > 0 && window.getComputedStyle(img).display !== 'none' && window.getComputedStyle(img).visibility !== 'hidden';
    if (visible && img.complete && img.naturalWidth === 0) {
      broken.push((img.getAttribute('src') || img.getAttribute('alt') || 'img').slice(0, 180));
    }
  }
  return {
    innerWidth: innerW,
    scrollWidth: scrollW,
    overflowPx: Math.max(0, Math.round(scrollW - innerW)),
    brokenImages: broken.slice(0, 20),
    url: window.location.href || ''
  };
}
"""


class WebError(AdbError):
    """Raised when Playwright or browser automation fails."""


def is_playwright_installed() -> bool:
    """Check if the optional `playwright` package is importable without importing it."""
    return importlib.util.find_spec("playwright") is not None


def detect_system_browsers() -> list[dict[str, str]]:
    """Detect locally installed Chrome / Edge / Chromium binaries across OSes."""
    candidates: list[tuple[str, str, list[str]]] = [
        (
            "chrome",
            "Google Chrome",
            [
                shutil.which("google-chrome") or "",
                shutil.which("google-chrome-stable") or "",
                shutil.which("chrome") or "",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                os.path.expandvars(r"%PROGRAMFILES%\Google\Chrome\Application\chrome.exe"),
                os.path.expandvars(r"%PROGRAMFILES(X86)%\Google\Chrome\Application\chrome.exe"),
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
            ],
        ),
        (
            "msedge",
            "Microsoft Edge",
            [
                shutil.which("microsoft-edge") or "",
                shutil.which("microsoft-edge-stable") or "",
                shutil.which("msedge") or "",
                "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                os.path.expandvars(r"%PROGRAMFILES%\Microsoft\Edge\Application\msedge.exe"),
                os.path.expandvars(r"%PROGRAMFILES(X86)%\Microsoft\Edge\Application\msedge.exe"),
            ],
        ),
        (
            "chromium",
            "Chromium",
            [
                shutil.which("chromium") or "",
                shutil.which("chromium-browser") or "",
                "/Applications/Chromium.app/Contents/MacOS/Chromium",
            ],
        ),
    ]
    found: list[dict[str, str]] = []
    seen_channels: set[str] = set()
    for channel, name, paths in candidates:
        for raw_path in paths:
            if not raw_path or "%" in raw_path:
                continue
            if Path(raw_path).is_file():
                if channel not in seen_channels:
                    seen_channels.add(channel)
                    found.append({"channel": channel, "name": name, "path": str(raw_path)})
                break
    return found


def check_web_env() -> dict[str, Any]:
    """Return Playwright and system browser availability without launching a browser."""
    pw_ok = is_playwright_installed()
    browsers = detect_system_browsers()
    return {
        "playwright_installed": pw_ok,
        "browsers": browsers,
        "ready": bool(pw_ok and (browsers or True)),
    }


def normalize_web_url(raw: str) -> str:
    """Validate and normalize a user-supplied HTTP/HTTPS URL."""
    val = (raw or "").strip()
    if not val:
        raise ValueError("Chưa nhập URL trang web cần kiểm tra.")

    scheme_match = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*):", val)
    if scheme_match:
        prefix = scheme_match.group(1).lower()
        if prefix in _DISALLOWED_SCHEMES:
            raise ValueError(f"URL chỉ hỗ trợ giao thức http:// hoặc https:// (nhận: {raw!r}).")

    if "://" in val:
        parsed = urllib.parse.urlparse(val)
        scheme = parsed.scheme.lower()
        if scheme in _DISALLOWED_SCHEMES or scheme not in ("http", "https"):
            raise ValueError(f"URL chỉ hỗ trợ giao thức http:// hoặc https:// (nhận: {raw!r}).")
        if not parsed.netloc:
            raise ValueError(f"URL không hợp lệ: {raw!r}")
        return val

    # Bare hostname like `localhost:3000` or `example.com`
    if re.match(r"^(localhost|127\.0\.0\.1|0\.0\.0\.0|\d{1,3}(?:\.\d{1,3}){3})(:\d+)?(/|$)", val, re.IGNORECASE):
        candidate = f"http://{val}"
    else:
        candidate = f"https://{val}"
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"URL không hợp lệ: {raw!r}")
    return candidate


def _parse_viewport_size(raw: str | None, fallback: tuple[int, int]) -> tuple[int, int]:
    if not raw:
        return fallback
    match = _SIZE_RE.match(raw)
    if not match:
        return fallback
    w = max(240, min(3840, int(match.group(1))))
    h = max(240, min(3840, int(match.group(2))))
    return (w, h)


def convert_dom_elements_to_android_xml(dom_nodes: list[dict[str, Any]], scale: float = 1.0) -> str:
    """Convert extracted DOM nodes into Android uiautomator-compatible XML."""
    eff_scale = scale if scale and scale > 0 else 1.0
    hierarchy = ET.Element("hierarchy", {"rotation": "0"})

    for node in dom_nodes or []:
        if not isinstance(node, dict):
            continue
        try:
            x = float(node.get("x", 0))
            y = float(node.get("y", 0))
            w = float(node.get("width", 0))
            h = float(node.get("height", 0))
        except (TypeError, ValueError):
            continue
        if w <= 0 or h <= 0:
            continue

        x1 = int(round(x * eff_scale))
        y1 = int(round(y * eff_scale))
        x2 = int(round((x + w) * eff_scale))
        y2 = int(round((y + h) * eff_scale))
        if x2 <= x1 or y2 <= y1:
            continue

        tag = str(node.get("tag") or "div").strip().lower()
        role = str(node.get("role") or "").strip().lower()
        input_type = str(node.get("inputType") or "").strip().lower()
        text = str(node.get("text") or "").strip()
        aria_label = str(node.get("ariaLabel") or "").strip()
        placeholder = str(node.get("placeholder") or "").strip()
        elem_id = str(node.get("id") or node.get("name") or "").strip()

        editable = bool(node.get("editable", False))
        checkable = bool(node.get("checkable", False))
        clickable = bool(node.get("clickable", False))
        scrollable = bool(node.get("scrollable", False))

        if editable:
            cls_name = "android.widget.EditText"
        elif checkable:
            cls_name = "android.widget.Switch"
        elif tag in ("button", "a") or role in ("button", "link", "tab", "menuitem"):
            cls_name = "android.widget.Button"
        elif tag == "img":
            cls_name = "android.widget.ImageView"
        elif tag in ("h1", "h2", "h3", "h4", "p", "label", "span"):
            cls_name = "android.widget.TextView"
        else:
            cls_name = f"web.{tag}"

        display_text = text or aria_label or placeholder
        content_desc = aria_label or placeholder or text
        password = "true" if input_type == "password" else "false"

        ET.SubElement(
            hierarchy,
            "node",
            {
                "class": cls_name,
                "text": display_text,
                "content-desc": content_desc,
                "resource-id": elem_id,
                "bounds": f"[{x1},{y1}][{x2},{y2}]",
                "clickable": "true" if clickable else "false",
                "scrollable": "true" if scrollable else "false",
                "editable": "true" if editable else "false",
                "checkable": "true" if checkable else "false",
                "long-clickable": "true" if clickable else "false",
                "password": password,
                "focused": "false",
            },
        )

    return ET.tostring(hierarchy, encoding="unicode")


class WebClient:
    """Browser driver implementing the ExplorationAgent device contract via Playwright."""

    def __init__(
        self,
        url: str,
        *,
        browser: str = "auto",
        headless: bool = True,
        viewport: tuple[int, int] = (1440, 900),
        storage_state: Path | None = None,
        full_page: bool = False,
        device_scale_factor: float = 1.0,
        playwright_factory: Any = None,
    ) -> None:
        self.url = normalize_web_url(url)
        self.browser_name = (browser or "auto").strip().lower()
        self.headless = bool(headless)
        self._default_viewport = (int(viewport[0]), int(viewport[1]))
        self._viewport = (int(viewport[0]), int(viewport[1]))
        self.storage_state = Path(storage_state) if storage_state else None
        self.full_page = bool(full_page)
        self._scale = float(device_scale_factor) if device_scale_factor > 0 else 1.0
        self._density_dpi = int(round(160 * self._scale))
        self._playwright_factory = playwright_factory

        self._dark_mode = False
        self._offline = False
        self._font_scale: float | None = None
        self._animations_disabled = False
        self._pixel_size: tuple[int, int] | None = None

        self._pw_cm: Any = None
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._active_browser_label = "Chromium"
        self._active_browser_version = ""
        self._logs: list[str] = []

    def __enter__(self) -> WebClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close page, context, browser, and Playwright manager safely."""
        for obj in (self._page, self._context, self._browser):
            if obj is not None:
                try:
                    obj.close()
                except Exception:
                    pass
        self._page = None
        self._context = None
        self._browser = None
        if self._pw_cm is not None:
            try:
                self._pw_cm.__exit__(None, None, None)
            except Exception:
                pass
            self._pw_cm = None
            self._pw = None

    def _record_log(self, line: str) -> None:
        clean = " ".join(str(line).splitlines()).strip()[:500]
        if clean:
            self._logs.append(clean)
            if len(self._logs) > 2000:
                self._logs = self._logs[-2000:]

    def _launch_browser(self, pw: Any) -> tuple[Any, str]:
        choice = self.browser_name or "auto"
        launch_args = ["--disable-dev-shm-usage"]
        if choice == "firefox":
            return (pw.firefox.launch(headless=self.headless), "Firefox")
        if choice == "webkit":
            return (pw.webkit.launch(headless=self.headless), "WebKit")

        if choice == "auto":
            attempts: list[tuple[str | None, str]] = [
                ("chrome", "Google Chrome"),
                ("msedge", "Microsoft Edge"),
                (None, "Chromium"),
            ]
        elif choice == "chrome":
            attempts = [("chrome", "Google Chrome")]
        elif choice == "msedge":
            attempts = [("msedge", "Microsoft Edge")]
        else:
            attempts = [(None, "Chromium")]

        last_err: Exception | None = None
        for channel, label in attempts:
            kwargs: dict[str, Any] = {"headless": self.headless, "args": launch_args}
            if channel:
                kwargs["channel"] = channel
            try:
                return (pw.chromium.launch(**kwargs), label)
            except Exception as exc:
                last_err = exc
        raise WebError(
            "Không khởi động được trình duyệt cho Playwright. "
            "Hãy đảm bảo máy đã cài Google Chrome / Microsoft Edge hoặc chạy "
            "`python -m playwright install chromium`.\n"
            f"Chi tiết: {last_err}"
        )

    def _attach_listeners(self, page: Any) -> None:
        def on_pageerror(err: Any) -> None:
            self._record_log(f"[WEB_JS_ERROR] {err}")

        def on_console(msg: Any) -> None:
            try:
                mtype = msg.type if isinstance(msg.type, str) else msg.type()
                if mtype == "error":
                    text = msg.text if isinstance(msg.text, str) else msg.text()
                    self._record_log(f"[WEB_CONSOLE_ERROR] {text}")
            except Exception:
                pass

        def on_response(resp: Any) -> None:
            try:
                status = int(resp.status)
                if status >= 400:
                    self._record_log(f"[WEB_HTTP_ERROR] HTTP {status} {resp.url}")
            except Exception:
                pass

        def on_requestfailed(req: Any) -> None:
            try:
                failure = getattr(req, "failure", None) or "request_failed"
                self._record_log(f"[WEB_HTTP_ERROR] FAILED {req.url} ({failure})")
            except Exception:
                pass

        try:
            page.on("pageerror", on_pageerror)
            page.on("console", on_console)
            page.on("response", on_response)
            page.on("requestfailed", on_requestfailed)
        except Exception:
            pass

    def _ensure_started(self) -> Any:
        if self._page is not None:
            return self._page

        if self._pw is None:
            factory = self._playwright_factory
            if factory is None:
                try:
                    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]
                except ImportError as exc:
                    raise WebError(
                        "Chưa cài Playwright. Để test Web, hãy chạy: "
                        "`pip install \"mobile-visual-qa[web]\"` (hoặc `pip install playwright`)."
                    ) from exc
                factory = sync_playwright
            self._pw_cm = factory()
            self._pw = self._pw_cm.__enter__()

        if self._browser is None:
            self._browser, self._active_browser_label = self._launch_browser(self._pw)
            try:
                self._active_browser_version = str(getattr(self._browser, "version", "") or "")
            except Exception:
                self._active_browser_version = ""

        ctx_kwargs: dict[str, Any] = {
            "viewport": {"width": self._viewport[0], "height": self._viewport[1]},
            "color_scheme": "dark" if self._dark_mode else "light",
            "device_scale_factor": self._scale,
            "ignore_https_errors": True,
        }
        if self.storage_state and self.storage_state.is_file():
            ctx_kwargs["storage_state"] = str(self.storage_state)
        self._context = self._browser.new_context(**ctx_kwargs)
        if self._offline:
            try:
                self._context.set_offline(True)
            except Exception:
                pass
        self._page = self._context.new_page()
        self._attach_listeners(self._page)
        return self._page

    def _apply_page_styles(self) -> None:
        if self._page is None:
            return
        try:
            self._page.evaluate(
                """({fontScale, disableAnim}) => {
                  const fsId = '__mvqa_font_scale';
                  let fsEl = document.getElementById(fsId);
                  if (fontScale && Math.abs(fontScale - 1.0) > 0.01) {
                    if (!fsEl) {
                      fsEl = document.createElement('style');
                      fsEl.id = fsId;
                      (document.head || document.documentElement).appendChild(fsEl);
                    }
                    const pct = Math.round(fontScale * 100);
                    fsEl.textContent = `html { font-size: ${pct}% !important; }`;
                  } else if (fsEl) {
                    fsEl.remove();
                  }

                  const anId = '__mvqa_no_anim';
                  let anEl = document.getElementById(anId);
                  if (disableAnim) {
                    if (!anEl) {
                      anEl = document.createElement('style');
                      anEl.id = anId;
                      (document.head || document.documentElement).appendChild(anEl);
                    }
                    anEl.textContent = '*, *::before, *::after { transition: none !important; animation: none !important; }';
                  } else if (anEl) {
                    anEl.remove();
                  }
                }""",
                {"fontScale": self._font_scale, "disableAnim": self._animations_disabled},
            )
        except Exception:
            pass

    def _collect_dom_diagnostics(self) -> None:
        if self._page is None:
            return
        try:
            diag = self._page.evaluate(_DOM_DIAGNOSTICS_JS)
        except Exception:
            return
        if not isinstance(diag, dict):
            return
        overflow = int(diag.get("overflowPx") or 0)
        page_url = str(diag.get("url") or self.url)
        if overflow > 2:
            self._record_log(
                f"[WEB_HORIZONTAL_OVERFLOW] Tràn ngang {overflow}px "
                f"(scrollWidth={diag.get('scrollWidth')}, innerWidth={diag.get('innerWidth')}) tại {page_url}"
            )
        for src in diag.get("brokenImages") or []:
            self._record_log(f"[WEB_BROKEN_IMAGE] Ảnh không tải được: {src} tại {page_url}")

    # -- Device contract methods --

    def install_apk(self, apk_path: Path, grant_permissions: bool = True) -> None:
        return None

    def detect_package_from_apk(self, apk_path: Path) -> str | None:
        return None

    def force_stop(self, package: str) -> None:
        return None

    def clear_app_data(self, package: str) -> None:
        if self._context is not None:
            try:
                self._context.clear_cookies()
            except Exception:
                pass

    def launch_app(self, package: str = "", activity: str = "") -> None:
        page = self._ensure_started()
        try:
            page.set_viewport_size({"width": self._viewport[0], "height": self._viewport[1]})
        except Exception:
            pass
        try:
            page.emulate_media(color_scheme="dark" if self._dark_mode else "light")
        except Exception:
            pass
        if self._context is not None:
            try:
                self._context.set_offline(bool(self._offline))
            except Exception:
                pass
        try:
            page.goto(self.url, wait_until="domcontentloaded", timeout=30000)
        except Exception as exc:
            if not self._offline:
                raise WebError(f"Không mở được URL {self.url}: {exc}") from exc
            self._record_log(f"[WEB_HTTP_ERROR] OFFLINE {self.url} ({exc})")
        try:
            page.wait_for_load_state("networkidle", timeout=3000)
        except Exception:
            pass
        self._apply_page_styles()

    def open_deep_link(self, uri: str, package: str = "") -> None:
        page = self._ensure_started()
        target = urllib.parse.urljoin(self.url, (uri or "").strip())
        if target:
            page.goto(target, wait_until="domcontentloaded", timeout=30000)
            try:
                page.wait_for_load_state("networkidle", timeout=2500)
            except Exception:
                pass
            self._apply_page_styles()

    def screencap(self, dest_path: Path) -> Path:
        page = self._ensure_started()
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            page.screenshot(path=str(dest), full_page=self.full_page)
        except Exception as exc:
            raise WebError(f"Không chụp được ảnh trình duyệt: {exc}") from exc
        self._collect_dom_diagnostics()
        size = get_image_size(dest)
        if size:
            self._pixel_size = size
        return dest

    def get_screen_size(self) -> tuple[int, int]:
        if self._pixel_size and not self.full_page:
            return self._pixel_size
        return (int(round(self._viewport[0] * self._scale)), int(round(self._viewport[1] * self._scale)))

    def dump_ui_xml(self, retries: int = 2) -> str:
        page = self._ensure_started()
        for attempt in range(max(1, retries)):
            try:
                nodes = page.evaluate(_DOM_EXTRACT_JS)
                if isinstance(nodes, list):
                    return convert_dom_elements_to_android_xml(nodes, scale=self._scale)
            except Exception:
                if attempt + 1 >= retries:
                    return ""
                time.sleep(0.25)
        return ""

    def get_current_package(self) -> str:
        if self._page is not None:
            try:
                host = urllib.parse.urlparse(str(self._page.url or "")).netloc
                if host:
                    return host
            except Exception:
                pass
        return urllib.parse.urlparse(self.url).netloc or self.url

    def _px_to_css(self, x: int, y: int) -> tuple[float, float]:
        s = self._scale if self._scale > 0 else 1.0
        return (round(x / s, 1), round(y / s, 1))

    def tap(self, x: int, y: int) -> None:
        page = self._ensure_started()
        cx, cy = self._px_to_css(x, y)
        page.mouse.click(cx, cy)

    def double_tap(self, x: int, y: int) -> None:
        page = self._ensure_started()
        cx, cy = self._px_to_css(x, y)
        page.mouse.dblclick(cx, cy)

    def long_press(self, x: int, y: int, duration_ms: int = 800) -> None:
        page = self._ensure_started()
        cx, cy = self._px_to_css(x, y)
        page.mouse.move(cx, cy)
        page.mouse.down()
        time.sleep(max(0.1, duration_ms / 1000.0))
        page.mouse.up()

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 300) -> None:
        page = self._ensure_started()
        s = self._scale if self._scale > 0 else 1.0
        dx = (x1 - x2) / s
        dy = (y1 - y2) / s
        page.mouse.wheel(dx, dy)

    def scroll(self, direction: str, width: int, height: int) -> tuple[int, int, int, int]:
        cx = width // 2
        cy = height // 2
        if direction == "scroll_down":
            coords = (cx, int(height * 0.78), cx, int(height * 0.25))
        elif direction == "scroll_up":
            coords = (cx, int(height * 0.25), cx, int(height * 0.78))
        elif direction == "scroll_left":
            coords = (int(width * 0.20), cy, int(width * 0.80), cy)
        elif direction == "scroll_right":
            coords = (int(width * 0.80), cy, int(width * 0.20), cy)
        else:
            coords = (cx, int(height * 0.75), cx, int(height * 0.30))
        self.swipe(*coords, duration_ms=300)
        return coords

    def input_text(self, text: str) -> None:
        page = self._ensure_started()
        page.keyboard.type(str(text), delay=15)

    def keyevent(self, key: str | int) -> None:
        page = self._ensure_started()
        k = str(key).strip().lower()
        if k == "back":
            try:
                page.go_back(wait_until="domcontentloaded", timeout=10000)
            except Exception:
                pass
        elif k == "enter":
            page.keyboard.press("Enter")
        elif k == "escape":
            page.keyboard.press("Escape")
        elif k == "home":
            page.goto(self.url, wait_until="domcontentloaded", timeout=30000)

    def hide_keyboard(self) -> bool:
        if self._page is None:
            return False
        try:
            self._page.evaluate("() => { if (document.activeElement && document.activeElement.blur) document.activeElement.blur(); }")
            return True
        except Exception:
            try:
                self._page.keyboard.press("Escape")
                return True
            except Exception:
                return False

    def set_dark_mode(self, enabled: bool) -> None:
        self._dark_mode = bool(enabled)
        if self._page is not None:
            try:
                self._page.emulate_media(color_scheme="dark" if self._dark_mode else "light")
            except Exception:
                pass

    def set_wm_size(self, size: str | None) -> None:
        if not size:
            self._viewport = self._default_viewport
        else:
            self._viewport = _parse_viewport_size(size, self._default_viewport)
        self._pixel_size = None
        if self._page is not None:
            try:
                self._page.set_viewport_size({"width": self._viewport[0], "height": self._viewport[1]})
            except Exception:
                pass

    def set_density(self, density: int | None) -> None:
        if density and density > 0:
            self._density_dpi = int(density)

    def set_font_scale(self, scale: float | None) -> None:
        self._font_scale = float(scale) if scale is not None else None
        self._apply_page_styles()

    def set_orientation(self, orientation: str) -> None:
        norm = (orientation or "auto").strip().lower()
        w, h = self._viewport
        if norm == "landscape" and w < h:
            self._viewport = (h, w)
        elif norm == "portrait" and w > h:
            self._viewport = (h, w)
        else:
            return
        self._pixel_size = None
        if self._page is not None:
            try:
                self._page.set_viewport_size({"width": self._viewport[0], "height": self._viewport[1]})
            except Exception:
                pass

    def set_offline(self, offline: bool) -> None:
        self._offline = bool(offline)
        if self._context is not None:
            try:
                self._context.set_offline(self._offline)
            except Exception:
                pass

    def set_animations_enabled(self, enabled: bool) -> None:
        self._animations_disabled = not bool(enabled)
        self._apply_page_styles()

    def set_stay_awake(self, enabled: bool) -> None:
        return None

    def ensure_screen_awake(self) -> None:
        return None

    def get_device_info(self) -> DeviceInfo:
        w, h = self._viewport
        return DeviceInfo(
            serial=self.url,
            model=f"{self._active_browser_label} {w}x{h}",
            manufacturer="Web",
            android_version=self._active_browser_version or "Playwright",
            sdk_int=0,
            abi="web",
            screen_size=self.get_screen_size(),
            density_dpi=self._density_dpi,
            platform="web",
        )

    def get_perf_snapshot(self, package: str) -> PerfSnapshot:
        return PerfSnapshot()

    def clear_logcat(self) -> None:
        self._logs.clear()

    def dump_logcat(self, max_lines: int = 2000) -> str:
        if not self._logs:
            return ""
        return "\n".join(self._logs[-max_lines:])
