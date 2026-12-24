# Android Visual QA

Công cụ tự động cài file `.apk` lên Android Emulator (headless) hoặc thiết bị thật qua `adb`, để Vision LLM (**Gemini**, **Claude**, **OpenAI** hoặc proxy tương thích) tự khám phá các màn hình, bắt lỗi `logcat` (Crash, ANR, Flutter `RenderFlex overflowed`, `EXCEPTION CAUGHT BY`), soi lỗi giao diện theo checklist Markdown và xuất báo cáo **HTML / Markdown / JSON** kèm ảnh khoanh vùng lỗi.

## Kiến trúc 4 lớp

1. **Môi trường & Cài đặt** ([`emulator.py`](android_visual_qa/emulator.py), [`adb.py`](android_visual_qa/adb.py))
   - Tự bật Android Emulator headless (`-no-window -no-audio -no-boot-anim -gpu swiftshader_indirect`) hoặc kết nối thiết bị/emulator đang chạy.
   - Kiểm tra `/dev/kvm`, cài APK (`adb install -r -g`), phát hiện lỗi lệch ABI (`INSTALL_FAILED_NO_MATCHING_ABIS`), chụp ảnh có kiểm tra PNG header, thu & phân tích `logcat`.
2. **Đọc giao diện & Thao tác** ([`ui_tree.py`](android_visual_qa/ui_tree.py), [`annotator.py`](android_visual_qa/annotator.py))
   - Parse XML `uiautomator dump` cho cả Android View thuần và Flutter `Semantics` (`content-desc`).
   - Vẽ **Set-of-Mark** (đánh số phần tử trực tiếp lên ảnh) để VLM bấm chính xác; fallback sang tọa độ chuẩn hóa `x_norm/y_norm` khi màn hình Flutter ít node semantics.
   - Tính chữ ký màn hình kết hợp UI tree + perceptual dHash để chống lặp.
3. **Não AI** ([`vlm/`](android_visual_qa/vlm/), [`agent.py`](android_visual_qa/agent.py), [`visual_qa.py`](android_visual_qa/visual_qa.py))
   - Hỗ trợ đa provider qua biến môi trường (thuần `urllib` stdlib, không cần cài SDK nặng): **Gemini** (gửi key qua header `x-goog-api-key`), **Claude**, **OpenAI** (hỗ trợ `OPENAI_BASE_URL` cho OpenRouter/vLLM/proxy) và **Mock** (offline).
   - Tự chấp nhận hộp thoại quyền Android, tự gỡ kẹt khi lặp màn (`scroll_down` / `back` / dừng an toàn).
   - Hỗ trợ chế độ **`replay`** đọc lại `recorded_flow.json` không tốn token điều hướng.
   - Hỗ trợ chuyển **Dark mode**, đổi `wm size` và `font_scale` (luôn tự khôi phục trong `finally:`).
   - Chấm lỗi theo [`checklists/default.md`](checklists/default.md) (có thêm ví dụ thực tế [`checklists/family_hub.md`](checklists/family_hub.md)) và khoanh vùng `bbox` theo mức độ nghiêm trọng.
4. **Báo cáo** ([`reporter.py`](android_visual_qa/reporter.py))
   - Xuất `report.html` (tự chứa, mở offline được, lọc theo mức độ, đổi ảnh gốc/khoanh lỗi), `report.md`, `session.json`, `recorded_flow.json`, `logcat.txt`.

## Cài đặt & Kiểm tra môi trường

Yêu cầu Python 3.10+ và `Pillow`:

```bash
python3 -m pip install -r requirements.txt
# hoặc cài dạng package editable (có lệnh `android-visual-qa`):
# python3 -m pip install -e .

python3 -m android_visual_qa doctor
```

## Cấu hình Vision LLM

```bash
# Gemini (mặc định nếu có GEMINI_API_KEY / GOOGLE_API_KEY)
export VLM_PROVIDER=gemini
export GEMINI_API_KEY="your-key"

# Claude
export VLM_PROVIDER=claude
export ANTHROPIC_API_KEY="your-key"

# OpenAI hoặc proxy tương thích OpenAI (OpenRouter, vLLM...)
export VLM_PROVIDER=openai
export OPENAI_API_KEY="your-key"
# export OPENAI_BASE_URL="https://openrouter.ai/api/v1"

# Tuỳ chọn model riêng cho điều hướng và chấm Visual QA
# export VLM_MODEL="gemini-2.5-flash"
# export VLM_QA_MODEL="gemini-2.5-pro"
```

> API key không bao giờ được đưa vào URL query string, log, `session.json`, `report.md` hay `report.html`.

## Cách sử dụng

### 1. AI tự khám phá + Chấm Visual QA (`run`)

```bash
python3 -m android_visual_qa run \
  --apk path/to/app-debug.apk \
  --package com.example.app \
  --max-steps 15 \
  --test-dark-mode \
  --output output/latest
```

Tự khởi động headless AVD trên máy có KVM, kèm giả lập màn nhỏ & chữ to:

```bash
python3 -m android_visual_qa run \
  --avd Pixel_6_API_34 \
  --apk path/to/app-debug.apk \
  --package com.example.app \
  --checklist checklists/family_hub.md \
  --test-dark-mode \
  --wm-size 720x1280 \
  --font-scale 1.25
```

### 2. Chạy lại luồng cố định tiết kiệm token (`replay`)

Sau lần `run` đầu tiên sẽ có `recorded_flow.json`. Các lần hồi quy sau chỉ replay bằng ADB (0 lần gọi VLM để click), sau đó mới gửi bộ ảnh mới cho VLM soi lỗi:

```bash
python3 -m android_visual_qa replay \
  --flow output/latest/recorded_flow.json \
  --apk path/to/app-debug.apk \
  --package com.example.app \
  --test-dark-mode \
  --output output/regression
```

### 3. Chấm lại thư mục ảnh PNG có sẵn (`audit`)

Không cần emulator/ADB — phù hợp khi muốn đổi checklist hoặc so sánh model khác:

```bash
python3 -m android_visual_qa audit \
  --screenshots-dir path/to/screenshots \
  --provider claude \
  --output output/reaudit
```

## Lưu ý về kiến trúc CPU (ABI) của APK

Android Emulator trên máy Linux/VPS/CI KVM thường chạy **`x86_64`**. Nếu APK chỉ đóng gói `arm64-v8a` sẽ gặp lỗi `INSTALL_FAILED_NO_MATCHING_ABIS`. Với ứng dụng Flutter, hãy build bản hỗ trợ `x86_64`:

```bash
flutter build apk --debug --target-platform android-x64
```

## Chạy trên GitHub Actions

- [`.github/workflows/ci.yml`](.github/workflows/ci.yml): tự chạy unit test và `doctor` trên mỗi lần push/PR.
- [`.github/workflows/visual-qa.yml`](.github/workflows/visual-qa.yml): chạy tay qua **Actions → Run Android Visual QA**, truyền `apk_url` và chọn `provider` (cần thêm Secret `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` hoặc `OPENAI_API_KEY`). Báo cáo tải về ở artifact `android-visual-qa-report`.

## Unit tests

```bash
python3 -m unittest discover -s tests -v
```
