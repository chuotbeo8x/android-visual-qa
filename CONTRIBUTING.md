# Hướng dẫn đóng góp (Contributing Guide)

Cảm ơn bạn đã quan tâm và đóng góp cho **ui-visual-qa** (UI Visual QA cho Android, iOS & Web)!

## 1. Thiết lập môi trường phát triển

Yêu cầu **Python 3.10+** (dependency runtime bắt buộc tối thiểu: chỉ `Pillow>=10.0.0`; `playwright>=1.44.0` là gói tuỳ chọn `[web]` nếu kiểm thử trình duyệt).

```bash
git clone https://github.com/chuotbeo8x/ui-visual-qa.git
cd ui-visual-qa
python3 -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python3 -m pip install -e ".[web]"   # Windows: python -m pip install -e ".[web]"
# (hoặc nếu chỉ cài core không có Web: python3 -m pip install -r requirements.txt)
python3 -m ui_visual_qa doctor
```

## 2. Chạy kiểm thử (Unit Tests)

Trước khi mở Pull Request, hãy đảm bảo toàn bộ unit test đều pass (không cần cắm máy thật hay API key):

```bash
python3 -m unittest discover -s tests -v
```

## 3. Quy ước đóng góp

- **Độc lập ứng dụng**: Không đưa tên app, package, design token hay checklist đặc thù của một dự án riêng vào repo chính.
- **Tách bạch nền tảng Web UI**:
  - Chế độ mặc định Windows/Linux là `android` (hiện Android + Web, chỉ nhận `.apk` / `Package name`, từ chối `.ipa`).
  - Chế độ mặc định macOS là `ios` (hiện iOS + Web, chỉ nhận `.ipa` / `Bundle ID`, từ chối `.apk`).
  - Khi viết unit test khởi tạo `WebUiServer(...)`, hãy truyền tường minh `ui_platform="android"`, `ui_platform="ios"`, hoặc `ui_platform="web"` để test pass trên mọi hệ điều hành.
- **Không lưu/in secrets**: Không ghi log, commit, hay lưu `api_key` / `figma_token` ra file cấu hình hoặc báo cáo.
- **Tối thiểu dependency**: Ưu tiên thư viện chuẩn của Python (`stdlib`) và `Pillow`.
- **Tương thích Windows `cp1252` & PyInstaller `.exe`**: Mọi dữ liệu người dùng ghi (như `custom_checklists/`) phải nằm dưới `resolve_writable_root()`, không ghi vào `TOOL_ROOT` (`sys._MEIPASS`).

## 4. Quy trình gửi Pull Request

1. Fork repo hoặc tạo nhánh mới từ `main` (vd: `feat/add-new-detector`, `fix/logcat-regex`).
2. Thực hiện thay đổi gọn, rõ ràng kèm unit test tương ứng.
3. Chạy `python3 -m unittest discover -s tests -v`.
4. Mở Pull Request mô tả rõ lý do, phạm vi thay đổi và kết quả test.

## 5. Gợi ý các đóng góp hữu ích

- Bổ sung static/pixel/WCAG detector mới trong `ui_visual_qa/detectors.py`.
- Bổ sung checklist dùng chung trong `checklists/`.
- Cải thiện driver Android (`ui_visual_qa/adb.py`), iOS WDA (`ui_visual_qa/ios.py`), hoặc Web Playwright (`ui_visual_qa/web.py`).
- Bổ sung dịch thuật hoặc cải thiện giao diện báo cáo HTML (`reporter.py`) và Web UI (`web_ui.py`).
