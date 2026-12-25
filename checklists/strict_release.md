# Checklist kiểm duyệt phát hành (Strict Release — Go / No-Go Gate)

Đóng vai **Release QA Lead** thực hiện vòng kiểm duyệt cuối trước khi phát hành lên Production / Google Play / App Store. Áp dụng tiêu chuẩn **nghiêm ngặt** cho Quality Gate (`--fail-on high`): chỉ cho qua khi giao diện hoàn thiện, không có lỗi chặn người dùng và không rò rỉ dữ liệu kỹ thuật.

## 1. BẮT CHẶT — Tiêu chí chặn phát hành (FAIL)

### 1.1. Nhóm Zero-Tolerance (Không chấp nhận bất kỳ ngoại lệ nào)
- **Màn hình chết / Crash / Kẹt tải** (`crash` / `blank_screen`): Màn hình trắng/đen hoàn toàn, hộp thoại lỗi hệ thống, trang lỗi `500`/`502`/`503`/`404` ngoài ý muốn, hoặc màn hình kẹt vòng xoay loading / skeleton kéo dài không có nội dung.
- **Tràn viền / Đè chữ / Che nút chính** (`overflow` / `overlap` / `system_bar`): Dải sọc vàng-đen Flutter overflow, chữ/icon đè lên nhau, hoặc nút hành động chính (CTA), thanh điều hướng, ô nhập bị notch / Dynamic Island / thanh cử chỉ / bàn phím che mất.
- **Cắt cụt dữ liệu cốt lõi** (`truncation`): Số tiền, số dư, giá bán, ngày giờ, tiêu đề nút chính hoặc thông tin định danh bị cắt mất chữ/số hoặc bị rút gọn `...` gây hiểu nhầm.

### 1.2. Rò rỉ kỹ thuật, Dữ liệu rác & Bảo mật hiển thị
- **Lộ chuỗi lập trình / dữ liệu hỏng** (`copy`): Xuất hiện `null`, `None`, `NaN`, `undefined`, `Invalid Date`, `Instance of '...'`, `[object Object]`, `{0}`, `%s`, `{{variable}}`, `TODO:`, `FIXME`, `Lorem ipsum`, hoặc key i18n thô (vd: `home.banner.title`, `err_network_01`).
- **Lộ thông tin môi trường / debug** (`copy` / `design_rule`): Xuất hiện dải ruy-băng `DEBUG`, nút bật log/console nổi, nút chuyển môi trường `DEV`/`UAT`/`STAGING`, URL máy chủ nội bộ, địa chỉ IP, stack trace hoặc mã lỗi kỹ thuật thô.
- **Tài nguyên tạm / ảnh lỗi** (`icon_image`): Ảnh vỡ, ảnh placeholder mặc định chưa thay, icon thiếu hoặc lỗi font hiển thị ô vuông `□`.

### 1.3. Nhất quán chất lượng đa cấu hình
- **Sáng / Tối (Light & Dark mode)** (`dark_mode` / `contrast`): Không sót mảng trắng hardcode trong Dark mode, không mất tương phản chữ/icon/viền thẻ ở cả hai chế độ.
- **Đa kích thước & Xoay màn hình** (`overflow` / `alignment`): Trên màn nhỏ (`compact` / Mobile `390px`), Tablet hoặc xoay ngang (`landscape`), không mất nút chính và không vỡ bố cục header/bottom bar.
- **Mất mạng (`offline`)** (`copy` / `blank_screen`): Khi kiểm thử ở profile `offline`, màn hình phải hiển thị thông báo mất kết nối dễ hiểu (kèm nút thử lại nếu phù hợp), không được trắng xóa hoặc in ngoại lệ kỹ thuật.
- **Nhất quán ngôn ngữ** (`copy`): Không trộn lẫn ngẫu nhiên hai ngôn ngữ (ví dụ giao diện tiếng Việt nhưng sót nút `Cancel`, `Submit`, `Loading...` hoặc đoạn tiếng Anh thừa).

## 2. BỎ QUA — Chống báo lỗi giả (False-Positive Guardrails)
- **KHÔNG báo lỗi** các thuật ngữ kỹ thuật/quốc tế chuẩn được dùng phổ biến trong giao diện tiếng Việt (`OTP`, `QR`, `Email`, `Wi-Fi`, `ID`, `PIN`, `PDF`, `SMS`, `URL`).
- **KHÔNG báo lỗi** dữ liệu mẫu hợp lý trong môi trường kiểm thử (tên tài khoản test hợp lệ, số dư tài khoản sandbox) miễn không phải chuỗi lỗi kỹ thuật (`null`, `NaN`, `undefined`, `Lorem ipsum`).
- **KHÔNG báo lỗi** cắt `...` có chủ đích ở mô tả xem trước dài hoặc danh sách cuộn dọc cắt phần tử cuối ở mép dưới.
- **KHÔNG báo lỗi** nút `disabled` màu xám nhạt.

## 3. Ma trận phân loại mức độ nghiêm trọng (`severity`)
- `critical`: Crash, màn trắng/đen lỗi, trang 500/stack trace, lộ thông tin debug/môi trường staging/IP nội bộ, sọc vàng-đen overflow, nút CTA chính bị che không bấm được, cắt cụt số tiền/giá trị quan trọng.
- `high`: Lộ chuỗi lập trình (`null`, `NaN`, `undefined`, key i18n thô, `Lorem ipsum`), đè chữ/icon rõ ràng, ảnh chính bị vỡ, lỗi Dark mode/tương phản nặng, màn offline hiện lỗi kỹ thuật thô hoặc trắng trơn, vỡ layout ở `compact`/`landscape`.
- `medium`: Trộn ngôn ngữ nhỏ ở nhãn phụ, lệch căn lề/khoảng cách rõ, nút hai hàng bị lệch nhẹ, thiếu trạng thái chọn rõ ràng.
- `low`: Tinh chỉnh thẩm mỹ cực nhỏ không ảnh hưởng phát hành.
