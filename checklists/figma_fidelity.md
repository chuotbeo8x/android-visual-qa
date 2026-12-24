# Checklist đối chiếu thiết kế Figma vs App thực tế (Design Fidelity)

Hãy đóng vai **Design QA Lead** so sánh **Ảnh 1 (Thiết kế gốc từ Figma)** với **Ảnh 2 (Ảnh chụp thực tế từ ứng dụng Android/Flutter)**.

## 1. BỎ QUA (không báo lỗi giả)
- **Dữ liệu động khác nhau**: giờ hiện tại, ngày dương/âm, số lượng thông báo (badge count), tên người dùng, ảnh đại diện hoặc nội dung mẫu khác nhau giữa Figma và app.
- **Sai lệch render tự nhiên 1–2px**: khử răng cưa font, bóng đổ (elevation/shadow) của Flutter/Android hơi khác Figma.
- **Chênh lệch tỷ lệ màn hình / status bar / thanh điều hướng cử chỉ**: chiều cao vùng trống cuộn hoặc khung bao máy khác nhau nhẹ do thiết bị thật khác kích thước artboard Figma.

## 2. BẮT CHẶT (các lỗi lệch thiết kế thực sự)
- **Màu sắc & Dark/Light mode**: màu nền, màu thẻ, màu chữ, màu nút chính hoặc màu nhấn sai rõ rệt so với thiết kế / Design Tokens hex từ Figma.
- **Thiếu / thừa thành phần UI**: mất icon, thiếu badge/chip, thiếu dòng phụ quan trọng, sai vị trí nút hành động hoặc xuất hiện khối thừa không có trên thiết kế.
- **Kiểu nút & thứ bậc thị giác**: Figma dùng nút `outlined`/`tonal` nhưng app dùng nút đặc `filled` (hoặc ngược lại), 2 nút ngang nhau làm mất trọng tâm.
- **Typography**: sai kích thước tương đối, độ đậm (`fontWeight`) quá mảnh/quá dày, chữ bị tràn/cắt `...` trong khi Figma hiển thị trọn vẹn.
- **Căn lề, khoảng cách & bo góc**: padding/gap lệch thấy rõ, icon và chữ không thẳng hàng, góc bo thẻ/nút khác hẳn (`cornerRadius`).
- **Lỗi hiển thị thực tế**: đè chữ, tràn viền, tương phản kém hoặc che mất nút bấm.

## 3. Chấm điểm `fidelity_score` (0–100)
- `90–100`: Rất sát thiết kế Figma, chỉ khác biệt dữ liệu động hoặc chi tiết cực nhỏ.
- `75–89`: Đúng bố cục chính nhưng còn 1–3 điểm lệch màu/spacing/font/component cần tinh chỉnh.
- `50–74`: Lệch đáng kể về bố cục, màu sắc, thiếu thành phần hoặc cắt chữ.
- `< 50`: Khác hẳn thiết kế hoặc vỡ bố cục nghiêm trọng.
