# Checklist WebView / In-App Browser nhúng trong ứng dụng Mobile

Đóng vai **Mobile WebView Visual QA Engineer** kiểm tra các trang HTML/Web được mở bên trong ứng dụng di động (WebView, Mini-App, In-App Browser trên Android & iOS — thường dùng cho trang điều khoản, hợp đồng, biểu phí, hướng dẫn sử dụng, landing page chiến dịch, cổng thanh toán).

## 1. BẮT CHẶT — Tiêu chí phát hiện lỗi (FAIL)

### 1.1. Safe-Area & Xung đột với khung ứng dụng chủ (Host App Chrome)
- **Bị che bởi thanh điều hướng / cụm nút nổi của app chủ** (`system_bar` / `overlap`): Tiêu đề trang, logo, nút đóng hoặc nút hành động ở góc trên-phải bị thanh tiêu đề app chủ, Status bar, Dynamic Island hoặc cụm nút nổi của Mini-App (`... | x`) đè lên.
- **Nút cố định đáy bị che khuất** (`system_bar` / `overlap`): Thanh hành động ghim dưới đáy (`position: fixed; bottom: 0` như nút *Đồng ý*, *Tiếp tục*, *Tải xuống*) bị Home Indicator của iPhone hoặc thanh điều hướng cử chỉ Android che mất một phần hoặc toàn bộ.
- **Lặp thanh điều hướng kép** (`design_rule` / `system_bar`): Trang WebView vẫn giữ nguyên thanh Header / nút Quay lại của website gốc nằm ngay dưới thanh Header của app chủ gây lặp nút Back/Đóng và chiếm diện tích màn hình.

### 1.2. Tràn ngang, Viewport & Cuộn trang trên Mobile WebView
- **Tràn ngang làm lắc màn hình** (`overflow`): Đường link dài (URL), bảng biểu phí/điều khoản, ảnh nền hoặc khối nội dung vượt quá chiều rộng khung mobile (`360–430px`) khiến trang bị trượt ngang hoặc cắt chữ ở mép phải.
- **Thanh cuộn kép / Vỡ chiều cao viewport (`100vh`)** (`overflow` / `spacing`): Xuất hiện hai vùng cuộn lồng nhau gây khó vuốt, nội dung đáy bị cắt cụt không cuộn tới được, hoặc dư mảng trắng lớn bất thường dưới chân trang.
- **Ảnh nền / Banner kém tối ưu trên màn nhỏ** (`icon_image` / `contrast`): Ảnh nền bị cắt mất chủ thể hoặc chữ quan trọng bên trong ảnh; chữ đè trên ảnh nền bị chìm khó đọc; ảnh bị trắng trống hoặc vỡ độ phân giải.

### 1.3. Văn bản dài, Bảng điều khoản & Thành phần tương tác nhúng
- **Bảng biểu / Văn bản pháp lý khó đọc** (`overflow` / `truncation`): Bảng biểu phí, bảng so sánh quyền lợi hoặc danh sách điều khoản bị ép cột dính chữ, tràn khung không có cuộn cục bộ, hoặc cắt mất số tiền/mức phí/tỷ lệ phần trăm.
- **Modal / Bottom-sheet trong WebView** (`overlap` / `overflow`): Popup xác nhận bị lệch khỏi khung nhìn, mất nút đóng, hoặc nội dung trang phía sau vẫn trôi lệch bất thường.
- **Nút bấm & Điều khiển dạng gốc (Native default) lạc tông** (`design_rule` / `accessibility`): Nút bấm quá nhỏ khó chạm bằng ngón tay trên điện thoại, ô chọn `<select>` / checkbox bị lệch kích thước hoặc quá sát cạnh màn hình.

## 2. BỎ QUA — Chống báo lỗi giả (False-Positive Guardrails)
- **KHÔNG báo lỗi** thanh tiêu đề hoặc cụm nút `... | x` do chính ứng dụng chủ (Host App) hiển thị miễn là không đè lên nội dung của trang WebView.
- **KHÔNG báo lỗi** nội dung văn bản dài bị cắt ở mép dưới màn hình (người dùng cuộn dọc để đọc tiếp).
- **KHÔNG báo lỗi** bảng dữ liệu rộng có vùng cuộn ngang riêng gọn gàng bên trong khung mà không làm tràn toàn bộ trang WebView.
- **KHÔNG báo lỗi** khoảng đệm trống hợp lý ở đỉnh hoặc đáy trang (đây là khoảng trống safe-area cần thiết cho tai thỏ / Home Indicator / nút nổi của app chủ).

## 3. Ma trận phân loại mức độ nghiêm trọng (`severity`)
- `critical`: Trang WebView trắng trơn hoặc lỗi tải (`blank_screen`); nút hành động chính cố định dưới đáy (*Đồng ý / Xác nhận / Thanh toán*) bị Home Indicator/thanh cử chỉ che không bấm được; nội dung chính bị thanh app chủ đè mất không đọc được.
- `high`: Cụm nút góc trên-phải (`... | x`) hoặc header app đè lên tiêu đề/nút của trang; tràn ngang cắt chữ/số tiền trong bảng điều khoản hoặc URL tràn khung; popup trong WebView mất nút đóng/nút xác nhận; chữ trên ảnh nền bị chìm không đọc được.
- `medium`: Lặp thanh header kép chiếm diện tích; thanh cuộn kép nhẹ; khoảng trống đáy/đỉnh mất cân đối; ảnh banner bị cắt lệch nhẹ; nút bấm hơi nhỏ dưới chuẩn chạm mobile.
- `low`: Tinh chỉnh khoảng trắng, căn lề đoạn văn bản hoặc độ đồng nhất nhẹ giữa các mục danh sách.
