# Hướng Dẫn Đưa XSTK Lô Tô Lab Lên Cloud 24/7 + Bot Telegram + Google Drive

Toàn bộ Web App, Bot Telegram và bộ đồng bộ Google Drive chạy chung trong **1 tiến trình duy nhất** — không phụ thuộc máy tính cá nhân, tự động **push gợi ý số lúc 16:30 hằng ngày** (trước 18:30 2 tiếng) và tự động cập nhật KQXS + quyết toán vé + báo lãi/lỗ lúc **18:35 hằng ngày**, đồng thời tự sao lưu toàn bộ dữ liệu sang Google Drive.

---

## Bước 1: Tạo Bot Telegram (1 phút)
1. Mở Telegram, tìm **@BotFather** → gõ `/newbot`.
2. Đặt tên hiển thị (VD: `XSTK Lo To Lab`) và username kết thúc bằng `bot` (VD: `xstk_loto_lab_bot`).
3. Copy đoạn **Bot Token** dạng `123456789:ABCdef...` → dùng cho biến `TELEGRAM_BOT_TOKEN`.
4. *(Tùy chọn riêng tư)* Muốn chỉ mình bạn dùng bot: nhắn `@userinfobot` để lấy ID số của bạn → điền vào `TELEGRAM_ALLOWED_IDS`. Để trống thì ai cũng chơi được và đua bảng xếp hạng cùng nhau.

---

## Bước 2: Kết Nối Google Drive Để Lưu Dữ Liệu Bền Vững (3 phút)
Do server Cloud miễn phí có thể reset ổ cứng khi restart, kết nối Google Drive giúp app **tự khôi phục `game.db` + `xsmb_500.json` lúc khởi động** và **tự sao lưu sau mỗi lần cược + xuất thêm bảng `tai_chinh_xstk.csv`** để mở xem trên Google Sheets.

1. Vào [Google Cloud Console](https://console.cloud.google.com/) → tạo 1 Project mới (miễn phí).
2. Vào **APIs & Services → Library** → tìm **Google Drive API** → bấm **Enable**.
3. Vào **IAM & Admin → Service Accounts** → **Create Service Account** (đặt tên bất kỳ, VD `xstk-backup`) → bấm vào tài khoản vừa tạo → tab **Keys → Add Key → Create new key (JSON)** → tải file `.json` về máy.
4. Mở file `.json` vừa tải, copy địa chỉ `client_email` (dạng `xstk-backup@....iam.gserviceaccount.com`).
5. Mở **Google Drive** của bạn → tạo 1 thư mục mới (VD `Gold_Mining`) → bấm **Chia sẻ (Share)** cho địa chỉ `client_email` ở bước 4 với quyền **Người chỉnh sửa (Editor)**.
   - *(Lưu ý với Gmail cá nhân)*: kéo thả sẵn 3 file `game.db`, `xsmb_500.json`, `tai_chinh_xstk.csv` từ `data/` vào thư mục Drive đó đúng **1 lần duy nhất** để bạn là chủ sở hữu (dùng dung lượng 15 GB Gmail); từ đó về sau Service Account tự ghi đè cập nhật vĩnh viễn!
6. Copy **Folder ID** trên thanh địa chỉ của thư mục Drive đó (`https://drive.google.com/drive/folders/<FOLDER_ID_Ở_ĐÂY>`) → dùng cho biến `GDRIVE_FOLDER_ID`.
7. Nội dung file `.json` ở bước 3 dùng cho biến `GDRIVE_SERVICE_ACCOUNT_JSON` (dán nguyên JSON hoặc chuyển sang 1 dòng base64).

---

## Bước 3: Deploy 24/7 Lên Cloud (Render / Railway / Koyeb)
Dự án đã có sẵn [Dockerfile](Dockerfile) và [render.yaml](render.yaml).

### Cách nhanh nhất (Render.com — miễn phí):
1. Đẩy thư mục `x:\XSTK` lên một repo **GitHub** (đã có `.gitignore` chặn lộ `.env` và key).
2. Đăng nhập [render.com](https://render.com/) → **New → Web Service** → chọn repo GitHub của bạn (Render tự nhận `Dockerfile` / `render.yaml`).
3. Vào tab **Environment**, điền các biến môi trường:
   - **Bảo mật & Quản trị kín (bắt buộc):**
     - `ADMIN_USERNAME` — tên tài khoản quản trị của bạn (VD: `admin`)
     - `ADMIN_PASSWORD` — mật khẩu quản trị của bạn (tối thiểu 6 ký tự, khó đoán)
   - **Telegram & Google Drive:**
     - `TELEGRAM_BOT_TOKEN`
     - `GDRIVE_FOLDER_ID`
     - `GDRIVE_SERVICE_ACCOUNT_JSON`
     - *(Tùy chọn)* `TELEGRAM_ALLOWED_IDS`
4. Bấm **Deploy**! Khi web chạy lên, người ngoài mở link sẽ **chỉ thấy màn hình đăng nhập** — không xem được tính năng hay số liệu nào và không tự đăng ký được. Chỉ mình bạn đăng nhập tài khoản Admin, bấm nút **🛡 Quản trị** trên góc phải để tạo/cấp tài khoản, đổi mật khẩu hộ hoặc khóa/xóa tài khoản bất cứ lúc nào.
5. *(Mẹo giữ Render Free không ngủ 24/7)*: Dùng dịch vụ ping miễn phí như [cron-job.org](https://cron-job.org/) hoặc UptimeRobot gọi `GET https://<ten-app>.onrender.com/api/health` mỗi **10 phút** (đặc biệt đảm bảo thức lúc **16:30** và **18:35**). Hoặc dùng **Railway / Fly.io / VPS** thì luôn thức 24/7 sẵn!

---

## Các lệnh Telegram Bot
- `/start` hoặc `/menu` — Mở bảng nút bấm nhanh
- `/kq` — Xem bảng 27 giải XSMB mới nhất
- `/goiy 10` — Lấy Top 10 số hôm nay + nút đặt cược nhanh 1 chạm
- `/chia 30` — Chia tối ưu 30 điểm (`9-9-9-3`, `10-10-10`, dàn 10 số, bạch thủ) + nút chốt vé 1 chạm
- `/chienthuat 15000 30` — Gợi ý chiến thuật lên `15.000k` trong `30 ngày` + nút áp dụng
- `/cuoc 27:10 62:5` — Tự đặt cược nhanh theo ý
- `/ve` — Xem hoặc hủy vé đang chờ mở thưởng
- `/vi` — Xem số dư, tổng lãi/lỗ, lịch sử 5 ngày gần nhất
- `/bxh` — Bảng xếp hạng người chơi
- `/sync` — Cập nhật KQXS mới nhất, quyết toán vé & backup ngay lên Google Drive
