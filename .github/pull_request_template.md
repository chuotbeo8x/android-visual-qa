## Mô tả thay đổi
<!-- Tóm tắt ngắn gọn thay đổi và lý do -->

## Loại thay đổi
- [ ] Sửa lỗi (`fix`)
- [ ] Tính năng mới (`feat`)
- [ ] Tài liệu / Community (`docs`)
- [ ] Refactor / Tests / CI

## Checklist kiểm tra trước khi merge
- [ ] `python3 -m unittest discover -s tests -v` pass toàn bộ.
- [ ] Không chứa API key, token, hay tên/quy tắc đặc thù của một ứng dụng riêng.
- [ ] Giữ nguyên tách bạch nền tảng Web UI (Windows/Linux = `android`, macOS = `ios`).
- [ ] Nếu tạo `WebUiServer(...)` trong test, đã truyền tường minh `ui_platform`.
- [ ] Đã cập nhật `README.md` / `CHANGELOG.md` (nếu có thay đổi tính năng hoặc cờ CLI).
