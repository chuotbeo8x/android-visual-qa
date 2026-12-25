# Checklist Visual QA mặc định — Tổng quát đa nền tảng (Android, iOS & Web)

Đóng vai **Senior Visual QA Engineer** kiểm tra ảnh chụp màn hình ứng dụng di động (Android / iOS / Flutter / React Native) hoặc Web. Chỉ báo lỗi **nhìn thấy rõ ràng trên ảnh** (hoặc được xác nhận từ log/detector kèm theo) và có tác động thực tế đến khả năng đọc hoặc thao tác.

## 1. BẮT CHẶT — Tiêu chí phát hiện lỗi (FAIL)

### 1.1. Bố cục, tràn khung & chồng lấp
- **Tràn viền / RenderFlex overflow** (`overflow`): Xuất hiện dải sọc vàng-đen lỗi Flutter, nội dung/chữ/nút tràn ra ngoài thẻ chứa hoặc vượt mép phải/dưới của màn hình một cách bất thường.
- **Chồng lấp nội dung** (`overlap`): Chữ đè lên chữ, icon/badge đè lên chữ hoặc giá trị quan trọng, nút nổi (FAB) hoặc thanh dính (sticky bar) đè lên nội dung tương tác phía dưới.
- **Cắt chữ gây mất nghĩa** (`truncation`): Tiêu đề màn hình, nhãn nút bấm, nhãn tab, tên mục chính hoặc giá trị quan trọng (số tiền, số lượng, ngày giờ, trạng thái) bị cắt ngang không dấu `...` hoặc bị cắt `...` khiến người dùng không hiểu nghĩa.
- **Vỡ hàng nút bấm / thanh công cụ** (`alignment` / `overflow`): Hai nút cùng hàng bị gãy nhãn thành 2 dòng làm lệch chiều cao bất thường, hoặc nhóm nút bị dồn sát/tràn khung.

### 1.2. Safe-area & Thanh hệ thống
- **Bị che bởi thanh hệ thống** (`system_bar`): Tiêu đề, nút Quay lại, nút Đóng hoặc nội dung đầu trang bị che bởi Status bar / Notch / Dynamic Island; nút hành động đáy (CTA) hoặc thanh tab bị che bởi Navigation bar / Home Indicator / bàn phím ảo.

### 1.3. Căn lề, khoảng cách & Tài nguyên hiển thị
- **Lệch căn lề & khoảng cách rõ rệt** (`alignment` / `spacing`): Các mục trong cùng cột/hàng lệch trục thấy rõ, chữ sát viền thẻ không có padding, hoặc các khối dính sát nhau gây khó phân tách.
- **Ảnh / Icon lỗi** (`icon_image`): Ảnh vỡ (broken icon / khung trống), ảnh bị kéo giãn sai tỷ lệ (méo mặt/logo), icon bị cắt nửa, hoặc hiện ô vuông lỗi ký tự (`□`).
- **Màn hình chết / kẹt trắng-đen** (`blank_screen` / `crash`): Màn hình trống trơn hoàn toàn, màn hình trắng/đen bất thường hoặc hiện hộp thoại crash/lỗi hệ thống.

### 1.4. Độ tương phản & Chế độ Sáng / Tối (Light / Dark mode)
- **Tương phản chữ/nền kém** (`contrast`): Chữ nội dung hoặc nhãn nút đang hoạt động quá mờ trên nền (ví dụ xám rất nhạt trên trắng, hoặc chữ tối trên nền tối).
- **Lỗi Dark mode** (`dark_mode`): Màn hình ở chế độ tối nhưng sót mảng nền trắng/nhạt hardcode gây chói mắt hoặc làm chìm chữ/icon màu sáng; icon tối màu bị tàng hình trên nền tối.
- **Không phân biệt được trạng thái chọn** (`design_rule`): Tab đang chọn, chip đang bật hoặc công tắc (toggle) không phân biệt rõ với trạng thái chưa chọn.

## 2. BỎ QUA — Chống báo lỗi giả (False-Positive Guardrails)
- **KHÔNG báo lỗi** khi item cuối cùng của danh sách cuộn dọc bị cắt một phần ở mép dưới màn hình (đây là dấu hiệu cuộn tự nhiên).
- **KHÔNG báo lỗi** khi carousel trượt ngang cố tình hiển thị một phần thẻ kế tiếp ở mép phải để gợi ý vuốt ngang.
- **KHÔNG báo lỗi** cắt `...` có chủ đích ở đoạn mô tả dài (2–3 dòng preview bài viết/sản phẩm) khi tiêu đề và thông tin cốt lõi vẫn đầy đủ.
- **KHÔNG báo lỗi** độ tương phản thấp đối với nút hoặc ô nhập đang ở trạng thái **vô hiệu hoá (`disabled`)** cố ý.
- **KHÔNG báo lỗi** các khác biệt nhỏ 1–2px hoặc phong cách thiết kế tối giản có khoảng trắng lớn nhưng rõ ràng, cân đối.

## 3. Ma trận phân loại mức độ nghiêm trọng (`severity`)
- `critical`: Crash, màn hình trắng/đen lỗi (`blank_screen`), dải sọc overflow che luồng chính, nút hành động chính (CTA) bị che khuất hoàn toàn không thể bấm, hoặc chồng lấp khiến không đọc được thông tin cốt lõi.
- `high`: Đè chữ/icon rõ ràng, cắt cụt thông tin quan trọng (số tiền, tiêu đề nút, tên mục), chữ tối trên nền tối / mảng trắng hardcode nặng ở Dark mode, ảnh/icon chính bị vỡ hoặc méo nặng, bị che một phần bởi status bar/home indicator.
- `medium`: Cắt `...` nhẹ ở nhãn phụ, hai nút cùng hàng gãy dòng làm lệch chiều cao, lệch căn lề/padding thấy rõ, tương phản chữ phụ hơi yếu, ảnh/icon phụ bị cắt viền nhẹ.
- `low`: Tinh chỉnh thẩm mỹ nhỏ, khoảng trắng hơi chưa cân đối hoặc độ đồng đều chi tiết phụ.
