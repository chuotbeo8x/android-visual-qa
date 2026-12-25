# UI Visual QA (Android, iOS & Web)

[![CI](https://github.com/chuotbeo8x/ui-visual-qa/actions/workflows/ci.yml/badge.svg)](https://github.com/chuotbeo8x/ui-visual-qa/actions/workflows/ci.yml)
[![Build Windows (.exe)](https://github.com/chuotbeo8x/ui-visual-qa/actions/workflows/build-windows.yml/badge.svg)](https://github.com/chuotbeo8x/ui-visual-qa/actions/workflows/build-windows.yml)
[![Build macOS](https://github.com/chuotbeo8x/ui-visual-qa/actions/workflows/build-macos.yml/badge.svg)](https://github.com/chuotbeo8x/ui-visual-qa/actions/workflows/build-macos.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](pyproject.toml)

Công cụ mã nguồn mở tự động kiểm thử giao diện **Android (USB / Emulator qua `adb`)**, **iOS (Simulator / iPhone thật qua WebDriverAgent)** và **Web (Responsive qua Playwright)** — kết hợp **bộ dò lỗi tất định (static XML/DOM + pixel + WCAG 2.2 AA + SSIM baseline diff)** với **Vision LLM** (**Gemini**, **Claude**, **OpenAI** hoặc proxy tương thích) để khám phá giao diện, bắt crash/ANR/OOM/overflow, thu **Core Web Vitals**, so sánh **Figma** và xuất báo cáo **HTML / Markdown / JUnit XML / JSON / Playwright Trace**.

## Tính năng nổi bật

1. **Đa nền tảng trên cùng một công cụ (Android, iOS & Web)**
   - **Android (`--platform android`, mặc định)**: cài `.apk` hoặc chạy app đã cài sẵn qua `adb`, tự đánh thức màn hình, giữ sáng khi cắm USB (`--keep-awake`), tắt animation (`--disable-animations`), quay video MP4 (`--record-video`), thu RAM PSS + Janky frames %.
   - **iOS (`--platform ios`, trên macOS + Xcode + WebDriverAgent)**: tự nhận iOS Simulator (`xcrun simctl`) và iPhone USB (`xcrun devicectl`), cài `.app`/`.ipa` hoặc chạy app đã cài sẵn bằng `--bundle-id`, kiểm tra chuẩn vùng chạm `< 44pt` / clipping / overlap / VoiceOver labels.
   - **Web (`--platform web`, hoặc tự bật khi truyền `--url`)**: dùng **Playwright** (tuỳ chọn `[web]`, ưu tiên **Google Chrome / Microsoft Edge sẵn có trên máy**), bắt lỗi `pageerror`, `console.error`, HTTP 4xx/5xx, ảnh vỡ (`naturalWidth === 0`), tràn ngang responsive, lỗi **WCAG 2.2 AA** và thu **Core Web Vitals** (`LCP`, `CLS`, `FCP`, `TTFB`, `JS Heap`).
   - Hỗ trợ đầy đủ cử chỉ: `tap`, `long_press`, `double_tap`, `input_text`, `scroll_*`, `hide_keyboard`, `enter`, `back`, `open_deep_link`.

2. **Ma trận kiểm thử đa chế độ (`--matrix`) & Replay tự phục hồi (Self-healing)**
   - AI khám phá 1 lần ở profile đầu, sau đó tự **replay không tốn token** qua các profile còn lại:
     - Mobile: `light`, `dark`, `large-font`, `xl-font`, `dark-large-font`, `compact`, `tablet`, `landscape`, `offline`
     - Web: `web-desktop`, `web-desktop-dark`, `web-tablet`, `web-mobile`, `web-mobile-dark`, `offline`
     - Hoặc profile tuỳ chỉnh: `custom:dark=1,font=1.3,size=720x1280,orient=landscape`
   - **Self-healing semantic replay**: [`FlowStep`](ui_visual_qa/agent.py) lưu kèm `target_label`, `target_resource_id`, `target_class`, `x_norm`, `y_norm`; khi đổi viewport/thiết bị (`1440×900` → `390×844`), replay tự tìm lại phần tử theo thứ tự: `resource_id` → nhãn chính xác → nhãn gần đúng → tọa độ chuẩn hoá → `x/y` gốc.
   - Mọi cài đặt thiết bị luôn tự khôi phục trong `finally:`.

3. **Giảm báo lỗi nhầm (Masking + SSIM + Known Issues)**
   - **Vùng bỏ qua động (`--ignore-region`)**: bỏ qua thanh trạng thái/banner động khi diff (thang `0..1000`, dạng `ymin,xmin,ymax,xmax; ...`).
   - **Che CSS selector trên Web (`--mask-selector`)**: tự che đồng hồ, quảng cáo, biểu đồ động khi chụp ảnh Playwright.
   - **Perceptual SSIM (thuần Pillow)**: so sánh cấu trúc 8×8 kèm loại bỏ nhiễu khử răng cưa (antialiasing) khi `SSIM >= 0.995`.
   - **Known issues (`.vqa-ignore.json` / `--ignore-file`)**: lọc các lỗi đã biết kèm thống kê số lượng đã bỏ qua trên báo cáo.

4. **Kiểm tra trợ năng & độ tương phản WCAG 2.2 AA tất định**
   - **Static XML / Pixel**: vùng chạm nhỏ (`< 44dp/pt`), phần tử tràn/bị cắt, nút chồng lấp, thiếu nhãn trợ năng (TalkBack/VoiceOver), chuỗi rò rỉ (`NaN`, `undefined`, `Instance of '...'`, `null`, `TODO:`, `Lorem ipsum`), màn hình trắng/đen bất thường, **sọc vàng-đen Flutter `RenderFlex overflow`**.
   - **Độ tương phản WCAG 2.2 AA**: đo tỷ lệ tương phản chữ/nền chính xác trên cả Mobile và Web (`4.5:1` chữ thường / `3.0:1` chữ lớn → `[WEB_A11Y_CONTRAST]`).
   - **Cấu trúc trợ năng Web**: kiểm tra `<html lang>`, ảnh thiếu `alt`, nút/input thiếu tên truy cập, nhảy cấp heading (`[WEB_A11Y_VIOLATION]`).
   - **Logcat mở rộng**: `FATAL EXCEPTION`, `SIGSEGV`/`SIGABRT`, `ANR`, `OutOfMemoryError`, `StrictMode`, `RenderFlex overflowed`, `Unhandled Exception`.

5. **Core Web Vitals & Playwright Trace (`trace.zip`)**
   - Tự thu `LCP`, `CLS`, `FCP`, `TTFB`, `JS Heap` trên mỗi phiên Web; cảnh báo `[WEB_CLS_SHIFT]` khi `CLS > 0.1`.
   - Bật `--web-trace` để xuất **`trace.zip`** gắn trực tiếp trong báo cáo HTML/Markdown/`session.json` (mở bằng `playwright show-trace trace.zip`).

6. **Đăng nhập Web tương tác & lưu phiên (`storage_state.json`)**
   - Hỗ trợ luồng OTP/SSO/Captcha: chạy `python3 -m ui_visual_qa web-login --url ... --output storage_state.json` hoặc bấm **Mở trình duyệt đăng nhập / Lưu phiên** ngay trên Control Panel (API `/api/web/login-{start,save,cancel}` có bảo vệ CSRF).

7. **Prompt theo nền tảng, Guardrail & Smoke Assertions**
   - Prompt điều hướng, QA, Figma và `Mission` mặc định tự thích ứng theo `android` / `ios` / `web` (không ghi đè nếu bạn tự sửa `Mission` trên UI).
   - 4 chiến lược khám phá: `breadth`, `deep`, `chaos`, `guided` (với `--scenario`).
   - Guardrail `--forbid-label` chặn cứng thao tác nguy hiểm (*xoá tài khoản, SOS, thanh toán...*).
   - Smoke Assertions tất định: `--expect-text` (bắt buộc xuất hiện) và `--forbid-text` (cấm xuất hiện, vd `500 Internal Error, undefined`).

8. **Đa Checklist chuẩn nghiệp vụ, Figma Compare, Bảng điều khiển Web UI & Quality Gate CI**
   - **9 checklist chuẩn hoá dùng chung** (độc lập ứng dụng, có đầy đủ tiêu chí Bắt chặt / Bỏ qua chống báo nhầm / Ma trận Severity, có thể ghép nhiều checklist cùng lúc hoặc thêm/sửa/xoá ngay trên Web UI lưu tại `custom_checklists/`):
     - `default.md` (tổng quát đa nền tảng), `web_responsive.md` (Web Desktop/Tablet/Mobile), `accessibility.md` (WCAG 2.2 AA & phóng to chữ), `strict_release.md` (Go/No-Go trước release), `figma_fidelity.md` (đối chiếu Figma + điểm `fidelity_score`), `forms_and_data.md` (biểu mẫu, bảng dữ liệu, số liệu/tiền tệ), `states_and_overlays.md` (Empty/Loading/Error, Modal/Bottom-sheet/Toast), `i18n_and_typography.md` (đa ngôn ngữ, dấu tiếng Việt & font fallback), `webview_mobile.md` (HTML/WebView nhúng trong app mobile).
   - **`figma-compare`**: so sánh với ảnh export PNG hoặc **Figma REST API + Design Tokens**, tự cắt thanh hệ thống Android/iOS, chấm `fidelity_score / 100`, xuất ảnh **Side-by-Side**.
   - **Web Control Panel (`ui`)**: giao diện 3 bước gọn gàng, chạy local (`127.0.0.1:8765`, bảo vệ CSRF token, không lưu API key), tách biệt Android/iOS theo hệ điều hành và tích hợp chế độ Web.
   - Đóng gói sẵn **`UiVisualQA.exe`** ([`build-windows.yml`](.github/workflows/build-windows.yml)) và **`UiVisualQA-macOS.zip`** ([`build-macos.yml`](.github/workflows/build-macos.yml)).
   - Xuất `report.html`, `report.md`, `session.json`, `recorded_flow.json`, `junit.xml`, `trace.zip`; `--fail-on critical|high|medium|low` trả exit code `3`.

## Cài đặt & Mở nhanh

### Cách 1: Tải bản chạy ngay — không cần cài Python (khuyên dùng)

Bản đóng gói sẵn (**Windows `.exe`** / **macOS binary**) đã tích hợp sẵn **Python, Pillow và Playwright** (tự dùng Google Chrome / Microsoft Edge sẵn có trên máy).

#### Windows (`UiVisualQA.exe`)
1. Vào trang **[GitHub Releases](https://github.com/chuotbeo8x/ui-visual-qa/releases)** (hoặc mục *Artifacts* của [Build Windows](.github/workflows/build-windows.yml)) và tải **`UiVisualQA-Windows-x64.zip`**.
2. **Giải nén toàn bộ file `.zip`** ra một thư mục riêng (ví dụ `D:\UiVisualQA`) — *không chạy trực tiếp bên trong cửa sổ file nén*.
3. Nháy đúp **`UiVisualQA.exe`**:
   - Nếu Windows hiện cảnh báo xanh *"Windows protected your PC"* (SmartScreen), bấm **More info** → **Run anyway**.
   - Một cửa sổ dòng lệnh màu đen sẽ mở (**giữ nguyên cửa sổ này khi đang dùng**; đóng cửa sổ hoặc nhấn `Ctrl+C` để tắt) và trình duyệt tự động mở Bảng điều khiển tại `http://127.0.0.1:8765`.
4. Trên Bảng điều khiển trình duyệt:
   - **API Key**: dán trực tiếp key **Gemini / Claude / OpenAI** vào ô *API Key* (không cần gõ lệnh hay cấu hình biến môi trường), hoặc bật chế độ chỉ chạy bộ kiểm tra tĩnh (không cần AI).
   - **Test Web**: chọn nền tảng **Web**, nhập URL và bấm **Chạy** (chỉ cần máy có sẵn Chrome hoặc Edge).
   - **Test Android** *(tuỳ chọn)*: tải [Android Platform-Tools](https://developer.android.com/tools/releases/platform-tools), giải nén thư mục `platform-tools` (chứa `adb.exe`) đặt **ngay cạnh `UiVisualQA.exe`**, cắm điện thoại bật *USB Debugging* rồi bấm **Quét lại thiết bị**.

#### macOS (`UiVisualQA`)
1. Tải **`UiVisualQA-macOS.zip`** từ **[GitHub Releases](https://github.com/chuotbeo8x/ui-visual-qa/releases)** và giải nén ra thư mục riêng (ví dụ `~/Applications/UiVisualQA`).
2. Mở Terminal tại thư mục đó để gỡ cảnh báo Gatekeeper lần đầu rồi chạy:
   ```bash
   xattr -cr ./UiVisualQA && chmod +x ./UiVisualQA
   ./UiVisualQA
   ```
3. Trình duyệt sẽ tự mở `http://127.0.0.1:8765` (chế độ **iOS & Web**).

---

### Cách 2: Chạy từ mã nguồn (Python 3.10+)

> **Lưu ý**: Gói `ui-visual-qa` hiện chưa phát hành lên PyPI, nên khi cài từ mã nguồn hãy cài bằng `.[web]` (trong thư mục repo) hoặc `playwright`, và **luôn dùng `python -m pip`** (thay vì gõ trần `pip`) để tránh lệch môi trường Python trên Windows.

#### Dùng launcher script (nhanh nhất sau khi `git clone`)
- **Windows**: nháy đúp [`Start-Visual-QA.bat`](Start-Visual-QA.bat) (tự cài Pillow & Playwright rồi mở Bảng điều khiển).
- **macOS**: nháy đúp [`Start-Visual-QA.command`](Start-Visual-QA.command) (tự tạo `.venv`, cài Pillow & Playwright rồi mở Bảng điều khiển).

#### Cài thủ công qua dòng lệnh (khuyên dùng `.venv`)

**Windows (PowerShell):**
```powershell
git clone https://github.com/chuotbeo8x/ui-visual-qa.git
cd ui-visual-qa
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Cài đủ cho cả Android & Web (Pillow + Playwright):
python -m pip install -e ".[web]"
# (hoặc: python -m pip install -r requirements.txt playwright)
# Nếu chỉ test Android/audit ảnh (không cần Web): python -m pip install -r requirements.txt

python -m ui_visual_qa ui
```

**macOS / Linux (Bash / Zsh):**
```bash
git clone https://github.com/chuotbeo8x/ui-visual-qa.git
cd ui-visual-qa
python3 -m venv .venv
source .venv/bin/activate

# Cài đủ cho cả Mobile & Web (Pillow + Playwright):
python3 -m pip install -e ".[web]"
# (hoặc: python3 -m pip install -r requirements.txt playwright)

python3 -m ui_visual_qa ui
```

> **Lưu ý trình duyệt**: Playwright tự ưu tiên dùng **Google Chrome** hoặc **Microsoft Edge** đã cài sẵn trên máy. Chỉ khi máy chưa có Chrome/Edge (hoặc chạy trên server Linux headless) mới cần chạy thêm: `python -m playwright install chromium`.

### Kiểm tra môi trường CLI
```bash
python -m ui_visual_qa doctor      # macOS/Linux: python3 -m ui_visual_qa doctor
python -m ui_visual_qa profiles
```

## Cấu hình Vision LLM (khi dùng CLI)

*(Nếu dùng Bảng điều khiển Web UI, bạn có thể dán trực tiếp API Key ngay trên giao diện — không cần đặt biến môi trường.)*

**Windows (PowerShell):**
```powershell
$env:GEMINI_API_KEY="your-key"      # hoặc ANTHROPIC_API_KEY / OPENAI_API_KEY
# tuỳ chọn: $env:VLM_PROVIDER="gemini"  # gemini | claude | openai
# tuỳ chọn: $env:OPENAI_BASE_URL="https://openrouter.ai/api/v1"
# tuỳ chọn: $env:VLM_MODEL="gemini-2.5-flash"; $env:VLM_QA_MODEL="gemini-2.5-pro"
```

**Windows (CMD):**
```cmd
set GEMINI_API_KEY=your-key
```

**macOS / Linux (Bash / Zsh):**
```bash
export GEMINI_API_KEY="your-key"      # hoặc ANTHROPIC_API_KEY / OPENAI_API_KEY
# tuỳ chọn: export VLM_PROVIDER=gemini | claude | openai
# tuỳ chọn: export OPENAI_BASE_URL="https://openrouter.ai/api/v1"
# tuỳ chọn: export VLM_MODEL="gemini-2.5-flash"  VLM_QA_MODEL="gemini-2.5-pro"
```

## Ví dụ sử dụng

### 1. Android (USB / Emulator)
```bash
python3 -m ui_visual_qa init-config --preset standard --output qa_config.json
python3 -m ui_visual_qa run --config qa_config.json --apk path/to/app.apk

# Hoặc chạy trực tiếp bằng cờ CLI:
python3 -m ui_visual_qa run \
  --apk path/to/app.apk \
  --package com.example.app \
  --strategy deep \
  --matrix light,dark,large-font,compact \
  --checklist checklists/default.md \
  --checklist checklists/accessibility.md \
  --ignore-region "0,0,60,1000" \
  --ignore-file .vqa-ignore.json \
  --expect-text "Trang chủ" \
  --forbid-text "500 Internal Error" \
  --keep-awake --disable-animations --record-video \
  --fail-on high \
  --output output/full_qa
```

### 2. Replay tự phục hồi (0 token điều hướng)
```bash
python3 -m ui_visual_qa replay \
  --flow output/full_qa/recorded_flow.json \
  --apk path/to/app_v2.apk \
  --matrix light,dark,large-font \
  --baseline-dir output/full_qa/screenshots \
  --fail-on high
```

### 3. Web / Responsive (Playwright + Core Web Vitals + Trace)
```bash
# Bước 1 (tuỳ chọn): đăng nhập thủ công và lưu session
python3 -m ui_visual_qa web-login --url https://app.example.com/login --output storage_state.json

# Bước 2: chạy kiểm thử đa kích thước kèm mask, trace và assertions
python3 -m ui_visual_qa run \
  --url https://app.example.com \
  --storage-state storage_state.json \
  --matrix web-desktop,web-mobile,web-desktop-dark \
  --checklist checklists/web_responsive.md \
  --mask-selector ".live-clock" \
  --web-trace \
  --expect-text "Dashboard" \
  --forbid-text "undefined" \
  --fail-on high
```

### 4. iOS trên macOS (iOS Simulator & iPhone thật)
Cần **macOS + Xcode** và **WebDriverAgent (WDA)** (cổng mặc định `http://127.0.0.1:8100`):
```bash
# Nếu macOS Gatekeeper cảnh báo file chưa ký Developer ID:
xattr -cr ./UiVisualQA && chmod +x ./UiVisualQA

python3 -m ui_visual_qa run \
  --platform ios \
  --wda-url http://127.0.0.1:8100 \
  --bundle-id com.example.myapp \
  --matrix light,dark,large-font \
  --provider gemini
```
- **Lưu ý Windows**: vẫn dùng được `audit`, `compare`, `figma-compare` cho ảnh chụp iPhone (nút mẫu *iOS / iPhone 5.8% / 3.0%* tự cắt Dynamic Island & Home Indicator).

### 5. So sánh hồi quy (`compare`), chấm ảnh (`audit`) & Figma (`figma-compare`)
```bash
# So sánh hồi quy 2 thư mục ảnh (SSIM + masking, không cần máy thật)
python3 -m ui_visual_qa compare \
  --baseline-dir path/to/v1_screenshots \
  --current-dir path/to/v2_screenshots \
  --ignore-region "0,0,60,1000" \
  --no-vlm --fail-on high \
  --output output/diff_report

# Chấm trực tiếp thư mục ảnh PNG
python3 -m ui_visual_qa audit \
  --screenshots-dir path/to/screenshots \
  --checklist checklists/default.md \
  --checklist checklists/strict_release.md \
  --provider claude

# Đối chiếu thiết kế Figma (PNG folder hoặc API + Design Tokens)
python3 -m ui_visual_qa figma-compare \
  --app-dir output/latest/screenshots \
  --figma-dir path/to/figma_pngs \
  --provider gemini

export FIGMA_TOKEN="figd_..."
python3 -m ui_visual_qa figma-compare \
  --app-dir output/latest/screenshots/step_01_light.png \
  --figma-url "https://www.figma.com/design/<file_key>/App?node-id=12-34" \
  --provider gemini
```

## Lưu ý ABI cho Android Emulator
Emulator Linux/CI KVM thường chạy `x86_64`, còn điện thoại thật chạy `arm64-v8a`. Nếu gặp `INSTALL_FAILED_NO_MATCHING_ABIS` với app Flutter:
```bash
flutter build apk --debug --target-platform android-x64
```

## Lưu ý Web UI theo hệ điều hành
- Trên **Windows / Linux**, bảng điều khiển mặc định cho chọn **Android** hoặc **Web** (`.apk`, `Package name`, `ADB`/`KVM`, ẩn iOS và từ chối `.ipa`).
- Trên **macOS**, bảng điều khiển mặc định cho chọn **iOS** hoặc **Web** (`.ipa`/`.app`, `Bundle ID`, `Xcode`/`WDA`, ẩn Android và từ chối `.apk`).
- Dùng cờ nâng cao nếu muốn ép chế độ: `python3 -m ui_visual_qa ui --platform auto|android|ios|web|all`.

## Unit tests
```bash
python3 -m unittest discover -s tests -v
```

## Mã nguồn mở & Cộng đồng
- **Đóng góp**: Xem [CONTRIBUTING.md](CONTRIBUTING.md)
- **Lịch sử phiên bản**: Xem [CHANGELOG.md](CHANGELOG.md)
- **Báo cáo lỗ hổng bảo mật**: Xem [SECURITY.md](SECURITY.md)
- **Quy tắc ứng xử**: Xem [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- **Giấy phép**: Phát hành theo giấy phép [MIT License](LICENSE) — © 2026 chuotbeo8x.
