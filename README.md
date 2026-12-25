# Mobile Visual QA (Android & iOS)

[![CI](https://github.com/chuotbeo8x/mobile-visual-qa/actions/workflows/ci.yml/badge.svg)](https://github.com/chuotbeo8x/mobile-visual-qa/actions/workflows/ci.yml)
[![Build Windows (.exe)](https://github.com/chuotbeo8x/mobile-visual-qa/actions/workflows/build-windows.yml/badge.svg)](https://github.com/chuotbeo8x/mobile-visual-qa/actions/workflows/build-windows.yml)
[![Build macOS](https://github.com/chuotbeo8x/mobile-visual-qa/actions/workflows/build-macos.yml/badge.svg)](https://github.com/chuotbeo8x/mobile-visual-qa/actions/workflows/build-macos.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](pyproject.toml)

Công cụ mã nguồn mở tự động kiểm thử giao diện **Android (USB / Emulator qua `adb`)** và **iOS (iOS Simulator / iPhone thật qua WebDriverAgent)**, kết hợp **bộ dò lỗi tất định (static XML + pixel + baseline diff)** với **Vision LLM** (**Gemini**, **Claude**, **OpenAI** hoặc proxy tương thích) để khám phá giao diện, bắt crash/ANR/OOM/overflow, chấm nhiều checklist, so sánh **Figma** và xuất báo cáo **HTML / Markdown / JUnit XML / JSON**.

## Tính năng nổi bật

1. **Chạy trực tiếp trên điện thoại thật hoặc Simulator/Emulator**
   - **Android (`--platform android`, mặc định)**: cài `.apk` hoặc chạy app đã cài sẵn qua `adb`, tự đánh thức màn hình (`ensure_screen_awake`), giữ sáng khi cắm USB (`--keep-awake`), tắt animation (`--disable-animations`), quay video MP4 (`--record-video`), thu thông tin máy + RAM PSS + Janky frames % (`dumpsys meminfo/gfxinfo`).
   - **iOS (`--platform ios`, trên macOS + Xcode + WebDriverAgent)**: tự nhận iOS Simulator (`xcrun simctl`) và iPhone USB (`xcrun devicectl`), cài `.app`/`.ipa` hoặc chạy app đã cài sẵn bằng `--bundle-id`, tái sử dụng toàn bộ bộ dò lỗi `< 44pt` / clipping / overlap / VoiceOver labels.
   - Hỗ trợ đầy đủ cử chỉ: `tap`, `long_press`, `double_tap`, `input_text`, `scroll_*`, `hide_keyboard`, `enter`, `back`, `open_deep_link`.
2. **Ma trận kiểm thử đa chế độ (`--matrix`) — tốn token đúng 1 lần**
   - AI khám phá 1 lần ở profile đầu (vd `light`), sau đó tự **replay không tốn token** qua các profile còn lại (`dark`, `large-font`, `xl-font`, `dark-large-font`, `compact`, `tablet`, `landscape`, `offline` hoặc profile tuỳ chỉnh dạng `custom:dark=1,font=1.3,size=720x1280,orient=landscape`).
   - Mọi cài đặt thiết bị (`dark_mode`, `wm size`, `density`, `font_scale`, `orientation`, `offline`, `animations`, `stay_awake`) luôn tự khôi phục trong `finally:`.
3. **Bộ dò lỗi tất định (Static + Pixel + Baseline Diff) — không phụ thuộc AI**
   - **Static XML**: vùng chạm nhỏ (`< 44dp`), phần tử tràn/bị cắt ngoài màn hình, hai nút bấm chồng lấp, nút thiếu nhãn trợ năng (TalkBack), chuỗi lỗi rò rỉ (`NaN`, `undefined`, `Instance of '...'`, `null`, `TODO:`, `Lorem ipsum`, `%s`, `{0}`).
   - **Pixel**: màn hình trắng/đen/trống bất thường, **dải sọc vàng-đen Flutter `RenderFlex overflow`** (kèm bounding box chính xác).
   - **Logcat mở rộng**: `FATAL EXCEPTION`, `Fatal signal / SIGSEGV / SIGABRT`, `ANR`, `OutOfMemoryError`, `StrictMode`, `RenderFlex overflowed`, `EXCEPTION CAUGHT BY`, `Unhandled Exception`.
   - **Baseline Diff (`compare` / `--baseline-dir`)**: tạo ảnh diff tím magenta, gửi cả ảnh baseline + ảnh mới cho VLM phân tích hồi quy.
4. **4 chiến lược khám phá (`--strategy`) & Guardrail an toàn**
   - `breadth` (quét rộng mọi tab), `deep` (mở form/sheet/chi tiết sâu), `chaos` (thử stress dễ crash), `guided` (theo `--scenario` có bảng PASS/FAIL).
   - Guardrail lập trình `--forbid-label` chặn cứng việc bấm các nút nguy hiểm (*xoá tài khoản, SOS, thanh toán, xoá vĩnh viễn...*) ngay cả khi AI lỡ chọn.
5. **Đa Checklist (Thêm / Sửa / Xoá thoải mái) & File cấu hình JSON**
   - Hoàn toàn **độc lập ứng dụng** — không gắn cứng quy tắc của bất kỳ app cụ thể nào.
   - Có sẵn 4 checklist chung: `checklists/default.md`, `checklists/accessibility.md`, `checklists/strict_release.md`, `checklists/figma_fidelity.md`.
   - **Trên Web UI**: bấm **+ Thêm checklist mới**, **sửa** trực tiếp nội dung Markdown, **xoá** checklist tuỳ chỉnh hoặc **khôi phục** bản mặc định (tự lưu an toàn vào `custom_checklists/`, dùng tốt cả với `AndroidVisualQA.exe`), hoặc gõ nhanh **Quy tắc bổ sung nhanh** cho riêng từng lần chạy.
   - **Trên CLI**: truyền `--checklist` nhiều lần để gộp nhiều file `.md`, dùng `--extra-rule "..."` để thêm quy tắc nhanh, và hỗ trợ `--config configs/standard.json` hoặc `--config configs/full_matrix.json` (cờ CLI tường minh luôn ghi đè file JSON).
6. **Quality Gate & Báo cáo chuẩn CI**
   - Xuất `report.html` (lọc theo mức độ **và** theo profile, nhãn nguồn lỗi `AI`/`STATIC`/`PIXEL`/`DIFF`, đổi giữa ảnh *Khoanh lỗi / Ảnh gốc / Diff*, dải thông tin thiết bị & hiệu năng), `report.md`, `session.json`, `recorded_flow.json` và **`junit.xml`**.
   - `--fail-on critical|high|medium|low` trả exit code `3` khi vi phạm ngưỡng.
7. **Bảng điều khiển trực quan (Web UI) & App Windows (`AndroidVisualQA.exe`)**
   - `python3 -m mobile_visual_qa ui` mở bảng điều khiển local (`127.0.0.1:8765`, bảo vệ CSRF token, không lưu API key ra file): tự quét điện thoại USB, kéo thả `.apk` **hoặc test trực tiếp app đã cài sẵn** (nút *Lấy app đang mở* và *Quét app đã cài trên máy* kèm lọc nhanh), tick chọn Matrix/Checklist/Chiến lược, xem log trực tiếp, nút Dừng an toàn và xem báo cáo HTML ngay trong giao diện.
   - Đóng gói sẵn file chạy đơn **`AndroidVisualQA.exe`** qua GitHub Actions ([`.github/workflows/build-windows.yml`](.github/workflows/build-windows.yml)) — chỉ cần tải về, đặt thư mục `platform-tools` cạnh `.exe` (nếu máy chưa có `adb`), rồi **nháy đúp** là dùng ngay (hoặc chạy [`Start-Visual-QA.bat`](Start-Visual-QA.bat) nếu máy đã có Python).
8. **Tự nhận kích thước thực tế khi xoay ngang (`landscape`) & màn gập**
   - Mỗi bước chụp ảnh đều đọc trực tiếp `width × height` thật từ file PNG `screencap` (kèm fallback đọc `dumpsys window displays`), đảm bảo tọa độ `tap`/`scroll` và `bbox` chuẩn 100% cả khi điện thoại xoay ngang.

## Cài đặt & Mở nhanh

### Dùng giao diện trực quan (khuyên dùng)
```bash
# Cách 1: Tải AndroidVisualQA-Windows-x64.zip từ GitHub Actions (Build Windows App)
#         rồi nháy đúp AndroidVisualQA.exe

# Cách 2: Trên Windows có sẵn Python -> nháy đúp Start-Visual-QA.bat

# Cách 3: Dùng lệnh trên Windows / macOS / Linux
python3 -m pip install -r requirements.txt
python3 -m mobile_visual_qa ui
```

### Kiểm tra môi trường CLI
```bash
python3 -m mobile_visual_qa doctor
python3 -m mobile_visual_qa profiles
```

## Cấu hình Vision LLM

```bash
export GEMINI_API_KEY="your-key"      # hoặc ANTHROPIC_API_KEY / OPENAI_API_KEY
# tuỳ chọn: export VLM_PROVIDER=gemini | claude | openai
# tuỳ chọn: export OPENAI_BASE_URL="https://openrouter.ai/api/v1"
# tuỳ chọn: export VLM_MODEL="gemini-2.5-flash"  VLM_QA_MODEL="gemini-2.5-pro"
```

## Ví dụ sử dụng

### 1. Tạo config mẫu & chạy matrix trên điện thoại thật / emulator
```bash
python3 -m mobile_visual_qa init-config --preset standard --output qa_config.json
# hoặc: python3 -m mobile_visual_qa init-config --preset full_matrix --output qa_config.json
python3 -m mobile_visual_qa run --config qa_config.json --apk path/to/app.apk
```

Hoặc chạy trực tiếp bằng cờ CLI:
```bash
python3 -m mobile_visual_qa run \
  --apk path/to/app.apk \
  --package com.example.app \
  --strategy deep \
  --matrix light,dark,large-font,compact \
  --checklist checklists/default.md \
  --checklist checklists/accessibility.md \
  --deep-link myapp://settings \
  --keep-awake --disable-animations --record-video \
  --fail-on high \
  --output output/full_qa
```

### 2. Replay luồng cố định tiết kiệm token
```bash
python3 -m mobile_visual_qa replay \
  --flow output/full_qa/recorded_flow.json \
  --apk path/to/app_v2.apk \
  --matrix light,dark,large-font \
  --baseline-dir output/full_qa/screenshots \
  --fail-on high
```

### 3. So sánh hồi quy 2 thư mục ảnh (`compare`) — không cần emulator
```bash
python3 -m mobile_visual_qa compare \
  --baseline-dir path/to/v1_screenshots \
  --current-dir path/to/v2_screenshots \
  --no-vlm \
  --fail-on high \
  --output output/diff_report
```

### 4. Chấm lại thư mục ảnh PNG (`audit`)
```bash
python3 -m mobile_visual_qa audit \
  --screenshots-dir path/to/screenshots \
  --checklist checklists/default.md \
  --checklist checklists/strict_release.md \
  --provider claude
```

### 5. So sánh App với thiết kế Figma (`figma-compare`)
Đối chiếu theo ngữ nghĩa thiết kế (bỏ qua giờ/ngày/dữ liệu động, tự cắt status bar & navigation bar, chấm điểm `fidelity_score / 100`, tạo ảnh **Side-by-Side**):

```bash
# Cách A: Export frame Figma ra PNG rồi so với ảnh chụp app
python3 -m mobile_visual_qa figma-compare \
  --app-dir output/latest/screenshots \
  --figma-dir path/to/figma_pngs \
  --provider gemini

# Cách B: Tự tải ảnh & trích Design Tokens (màu hex, font, radius, Auto Layout) từ Figma API
export FIGMA_TOKEN="figd_..."
python3 -m mobile_visual_qa figma-compare \
  --app-dir output/latest/screenshots/step_01_light.png \
  --figma-url "https://www.figma.com/design/<file_key>/App?node-id=12-34" \
  --provider gemini
```

### 6. Kiểm thử app iOS trên macOS (iOS Simulator & iPhone thật)
Cần chạy trên **macOS có Xcode** và bật **WebDriverAgent (WDA)** (cổng mặc định `http://127.0.0.1:8100`):
- Dùng bản build đóng gói sẵn **`MobileVisualQA-macOS.zip`** từ GitHub Actions ([`.github/workflows/build-macos.yml`](.github/workflows/build-macos.yml)) hoặc nháy đúp [`Start-Visual-QA.command`](Start-Visual-QA.command).
- Nếu macOS Gatekeeper cảnh báo file chưa ký Developer ID:
  ```bash
  xattr -cr ./MobileVisualQA && chmod +x ./MobileVisualQA
  ```
- Ví dụ chạy CLI cho iOS:
  ```bash
  python3 -m mobile_visual_qa doctor
  python3 -m mobile_visual_qa run \
    --platform ios \
    --wda-url http://127.0.0.1:8100 \
    --bundle-id com.example.myapp \
    --matrix light,dark,large-font \
    --provider gemini
  # Hoặc cài file .app / .ipa trước khi test:
  python3 -m mobile_visual_qa run --platform ios --app path/to/MyApp.app --bundle-id com.example.myapp
  ```
- **Lưu ý Windows**: bạn vẫn dùng được 3 chế độ `audit`, `compare`, `figma-compare` cho ảnh chụp màn hình iPhone (chọn nút *Mẫu iOS / iPhone 5.8% / 3.0%* để tự cắt Dynamic Island & Home Indicator).

### 7. Kiểm thử Website / Web App (Playwright)
Cài thêm gói tuỳ chọn `playwright` (không bắt buộc nếu chỉ test mobile; ưu tiên dùng **Google Chrome / Microsoft Edge sẵn có trên máy**, không cần tải thêm Chromium):
```bash
python3 -m pip install "mobile-visual-qa[web]"   # hoặc: pip install playwright
python3 -m mobile_visual_qa doctor
```
Ví dụ chạy CLI cho Web Responsive:
```bash
python3 -m mobile_visual_qa run \
  --url https://example.com \
  --matrix web-desktop,web-mobile,web-desktop-dark \
  --checklist checklists/web_responsive.md \
  --provider gemini

# Hoặc mở cửa sổ trình duyệt, chụp full-page và truyền session đăng nhập:
python3 -m mobile_visual_qa run \
  --url http://localhost:3000 \
  --browser chrome \
  --show-browser \
  --full-page \
  --storage-state path/to/storage_state.json
```
Hệ thống tự gom thêm lỗi **JS runtime (`pageerror`)**, **`console.error`**, **HTTP 4xx/5xx**, **ảnh vỡ (`naturalWidth === 0`)** và **tràn ngang màn hình (`scrollWidth > innerWidth`)** vào báo cáo HTML.

## Lưu ý ABI cho Emulator
Emulator Linux/CI KVM thường chạy `x86_64`, còn điện thoại thật chạy `arm64-v8a`. Nếu gặp `INSTALL_FAILED_NO_MATCHING_ABIS` với app Flutter, build bản debug cho emulator bằng:
```bash
flutter build apk --debug --target-platform android-x64
```

## Unit tests
```bash
python3 -m unittest discover -s tests -v
```

## Lưu ý Web UI theo hệ điều hành
- Trên **Windows / Linux**, bảng điều khiển mặc định cho chọn **Android** hoặc **Web** (`.apk`, `Package name`, `ADB`/`KVM`, ẩn iOS và từ chối `.ipa`).
- Trên **macOS**, bảng điều khiển mặc định cho chọn **iOS** hoặc **Web** (`.ipa`/`.app`, `Bundle ID`, `Xcode`/`WDA`, ẩn Android và từ chối `.apk`).
- Dùng cờ nâng cao nếu muốn ép chế độ: `python3 -m mobile_visual_qa ui --platform auto|android|ios|web|all`.

## Mã nguồn mở & Cộng đồng
- **Đóng góp**: Xem [CONTRIBUTING.md](CONTRIBUTING.md)
- **Lịch sử phiên bản**: Xem [CHANGELOG.md](CHANGELOG.md)
- **Báo cáo lỗ hổng bảo mật**: Xem [SECURITY.md](SECURITY.md)
- **Quy tắc ứng xử**: Xem [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- **Giấy phép**: Phát hành theo giấy phép [MIT License](LICENSE) — © 2026 chuotbeo8x.
