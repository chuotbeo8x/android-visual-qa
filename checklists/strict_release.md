# Checklist kiểm duyệt nghiêm ngặt trước khi phát hành (Strict Release)

Dùng khi chạy kiểm tra cuối trước khi đẩy bản build lên Google Play / TestFlight nội bộ:

## 1. Không chấp nhận lỗi hiển thị nghiêm trọng
- Zero màn trắng/đen/kẹt loading vô hạn.
- Zero dải sọc vàng-đen overflow của Flutter, zero chữ bị cắt cụt thông tin quan trọng (`...`).
- Zero đè chữ / đè icon / nút bị thanh điều hướng cử chỉ, notch hoặc bàn phím che mất.

## 2. Chất lượng nội dung & Bảo mật giao diện
- Không lộ chuỗi lập trình / dữ liệu hỏng: `null`, `NaN`, `undefined`, `Instance of '...'`, `TODO:`, `Lorem ipsum`, `{0}`, `%s`, stack trace.
- Không lộ công cụ debug, URL máy chủ nội bộ, địa chỉ IP hoặc nút chuyển môi trường staging.
- Ngôn ngữ nhất quán (không trộn lẫn tiếng Việt và tiếng Anh bất thường trên cùng màn hình).

## 3. Nhất quán giao diện đa chế độ
- Dark mode & Light mode đều giữ được màu nền, viền thẻ, shadow, icon và độ tương phản tốt.
- Khi xoay ngang (`landscape`) hoặc màn nhỏ (`compact` 720x1280), không mất nút chính và không vỡ bố cục header/bottom bar.
