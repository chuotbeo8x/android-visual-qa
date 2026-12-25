# Checklist giao diện Web & Responsive (Desktop / Tablet / Mobile)

Đóng vai **Frontend & Responsive Visual QA Engineer** kiểm tra giao diện Web trên các kích thước màn hình tiêu chuẩn: **Desktop (`1440×900` / `1280×800`)**, **Tablet (`768×1024`)** và **Mobile (`390×844` / `360×800`)**. Tập trung vào các lỗi nhìn thấy trực tiếp trên ảnh chụp (lỗi console/HTTP đã được bộ dò tự động của Playwright ghi nhận riêng).

## 1. BẮT CHẶT — Tiêu chí phát hiện lỗi (FAIL)

### 1.1. Tràn ngang & Thanh điều hướng (Header / Navbar)
- **Tràn ngang (Horizontal Overflow)** (`overflow`): Nội dung, bảng, ảnh hoặc khối thẻ vượt quá mép phải khung nhìn, xuất hiện thanh cuộn ngang toàn trang hoặc chữ bị cắt xén ở cạnh phải.
- **Vỡ Header / Navbar theo breakpoint** (`alignment` / `overflow`): Ở Tablet hoặc Desktop hẹp, các mục menu rớt xuống thành 2 hàng lệch nhau, đè lên logo/nút đăng nhập, hoặc không chuyển sang menu di động (hamburger) kịp thời.
- **Sticky bar / Banner che nội dung** (`system_bar` / `overlap`): Header cố định, thanh thông báo, banner cookie hoặc nút chat nổi đè lên tiêu đề trang, ô tìm kiếm hoặc nút CTA chính.

### 1.2. Hệ thống lưới (Grid), Thẻ (Card) & Hình ảnh
- **Vỡ bố cục lưới theo breakpoint** (`alignment` / `spacing`): Ở Mobile (`390px`), nhiều cột không xếp chồng xuống 1 cột khiến nội dung bị ép hẹp khó đọc; ở Desktop/Tablet, các thẻ trong cùng một hàng có kích thước/căn lề xộc xệch hoặc nút hành động lệch hàng rõ rệt.
- **Ảnh / Banner / SVG lỗi** (`icon_image`): Ảnh vỡ (broken image), ảnh hero hoặc thumbnail bị kéo méo tỷ lệ (aspect ratio sai), chữ đặt trên ảnh nền không có lớp phủ tối (overlay) làm mất độ đọc, hoặc SVG/icon phình to bất thường (mất CSS width/height).

### 1.3. Bảng dữ liệu, Bộ lọc & Lớp phủ (Dropdown / Modal)
- **Bảng (`<table>`) vỡ trên màn hình hẹp** (`overflow` / `truncation`): Cột bị ép quá nhỏ khiến từ bị bẻ gãy từng chữ cái theo chiều dọc, tiêu đề cột đè nhau, hoặc bảng tràn khỏi khung card không gọn gàng.
- **Cắt cụt thành phần nổi** (`overlap` / `overflow`): Dropdown, menu chọn, tooltip hoặc popover bị vùng chứa `overflow: hidden` cắt mất một phần.
- **Modal / Drawer trên Mobile** (`system_bar` / `overflow`): Hộp thoại vượt quá chiều rộng màn hình, mất nút đóng (`X`), hoặc nút xác nhận bị đẩy khuất khỏi viewport.

### 1.4. Typography, Form & Chế độ Sáng / Tối (Dark Mode)
- **Chữ & Link tràn khung** (`overflow` / `truncation`): Chuỗi dài (URL, email, mã đơn hàng) tràn ra khỏi thẻ chứa; cỡ chữ trên Mobile quá nhỏ khó đọc hoặc tiêu đề quá lớn gây vỡ dòng xấu.
- **Biểu mẫu (Form) mất cấu trúc** (`alignment` / `overlap`): Nhãn trường (label), ô input, nút gửi hoặc thông báo lỗi bị lệch hàng, dính sát nhau hoặc chồng lấp khi thu hẹp cửa sổ.
- **Dark mode Web không đồng nhất** (`dark_mode` / `contrast`): Nền trang đã chuyển tối nhưng card, bảng, ô input, dropdown hoặc biểu đồ vẫn sót nền trắng chói / chữ đen chìm vào nền tối.

## 2. BỎ QUA — Chống báo lỗi giả (False-Positive Guardrails)
- **KHÔNG báo lỗi** phần nội dung nằm ở mép dưới viewport bị cắt ngang (trang Web cuộn dọc bình thường).
- **KHÔNG báo lỗi** khi bảng dữ liệu rộng có khung cuộn ngang cục bộ gọn gàng bên trong container (không làm tràn toàn trang).
- **KHÔNG báo lỗi** khoảng trống hai bên lề trên màn hình Desktop rộng (`1440px+`) nếu trang sử dụng `max-width` container căn giữa có chủ đích.
- **KHÔNG báo lỗi** nút hoặc ô input đang ở trạng thái `disabled` có màu xám nhạt.
- **KHÔNG suy đoán** lỗi JavaScript/API nếu không thấy biểu hiện lỗi trên giao diện và không có log detector đi kèm.

## 3. Ma trận phân loại mức độ nghiêm trọng (`severity`)
- `critical`: Trang trắng/lỗi render toàn màn (`blank_screen`), mất hoặc bị che hoàn toàn nút CTA/menu chính trên Mobile, lỗi vỡ CSS toàn trang (mất stylesheet, SVG khổng lồ che màn hình).
- `high`: Tràn ngang rõ rệt cắt mất nội dung/nút trên Mobile hoặc Tablet, Header/Navbar đè lên nội dung chính, bảng dữ liệu ép vỡ chữ không đọc được, ảnh sản phẩm/hero vỡ hoặc lỗi Dark mode khiến chữ không đọc được.
- `medium`: Navbar rớt dòng nhẹ ở Tablet, các thẻ cùng hàng lệch chiều cao/padding rõ, dropdown/badge bị cắt nhẹ, chữ phụ hoặc bảng bị chật hẹp cần tối ưu responsive.
- `low`: Tinh chỉnh khoảng trắng, căn lề nhỏ hoặc tỷ lệ cỡ chữ giữa các breakpoint.
