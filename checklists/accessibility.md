# Checklist kiểm tra khả năng tiếp cận (Accessibility & Người lớn tuổi)

Kiểm tra ảnh chụp màn hình theo tiêu chuẩn khả năng tiếp cận (WCAG / Material 3 / thân thiện với người lớn tuổi):

## 1. Kích thước & Vùng chạm
- **Vùng chạm tối thiểu 48×48dp**: nút bấm, icon tương tác, ô tick, chip lọc phải đủ lớn và có khoảng cách an toàn tránh bấm nhầm.
- **Không xếp các nút nhỏ sát nhau** ở cạnh màn hình hoặc góc trên.

## 2. Độ dễ đọc & Phóng to chữ (`font_scale >= 1.35`)
- **Độ tương phản chữ / nền**: chữ thường cần tương phản rõ ràng (≥ 4.5:1), chữ lớn ≥ 3:1. Báo lỗi nếu chữ xám nhạt nằm trên nền xám/trắng hoặc chữ màu chói khó nhìn.
- **Không vỡ layout khi chữ phóng to**: khi ở profile `large-font` hoặc `xl-font`, chữ không được chồng lấp, mất dấu tiếng Việt, tràn ra khỏi thẻ hoặc đẩy nút hành động biến mất khỏi màn.
- **Không chỉ dùng màu sắc để phân biệt trạng thái**: trạng thái lỗi/thành công/cảnh báo nên đi kèm icon hoặc nhãn chữ rõ ràng.

## 3. Cấu trúc & Nhãn màn hình
- **Thứ bậc thị giác rõ ràng**: tiêu đề màn hình, tiêu đề mục, nội dung chính và chữ phụ có sự phân biệt cỡ chữ / độ đậm hợp lý.
- **Nút hành động chính dễ tìm**: nhãn ngắn gọn, động từ rõ nghĩa (ví dụ "Lưu", "Đặt lịch", "Thử lại"), tránh chữ mơ hồ như "OK" / "Xác nhận".
- **Nhãn nút chỉ có icon**: các nút icon cần dễ hiểu trực quan (và có `tooltip` / `Semantics` cho TalkBack).
