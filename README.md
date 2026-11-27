# XSTK Lô Tô Lab — Game Mô Phỏng & Phòng Thí Nghiệm Xác Suất Thống Kê (23 ăn 80)

Ứng dụng web chạy local (và sẵn sàng publish lên Cloud) mô phỏng đánh lô XSKT Miền Bắc theo đúng luật **23.000đ ăn 80.000đ / 1 nháy** trên 27 giải, kết hợp phân tích Xác suất – Thống kê chuyên sâu trên dữ liệu thực tế **500 ngày gần nhất**.

## Tính năng chính
1. **Tự động cập nhật & lưu dữ liệu gọn trong thư mục `data/`:**
   - Tự động tải 500 ngày kết quả 2 số cuối của 27 giải XSMB về `data/xsmb_500.json` mỗi khi khởi động (kết hợp kho dữ liệu lịch sử JSON + nguồn RSS `xskt.com.vn` cập nhật real-time).
   - Chạy offline hoàn toàn bình thường nếu mất kết nối.
2. **Sàn Chơi với 2 chế độ:**
   - **Đấu Trường Replay (Chống lộ tương lai / Zero-Lookahead):** Bắt đầu tại một mốc trong 500 ngày lịch sử, chơi cuốn chiếu từng ngày, mở thưởng ngay lập tức mà không cần đợi 18:15.
   - **Thực Chiến Live:** Chốt vé cho kỳ mở thưởng tiếp theo; khi mở lại app sau giờ quay, hệ thống tự động tải KQXS mới nhất và **tự động quyết toán lỗ–lãi**.
   - **Phiếu cược tính toán XSTK tức thời:** Hiển thị chính xác xác suất có nháy $1 - (1 - m/100)^{27}$, xác suất có lãi ròng, kỳ vọng $EV = -6.09\%$ và độ lệch chuẩn Multinomial $\sigma$.
3. **Sổ Tài Chính & Bảng Xếp Hạng (Multi-Player):**
   - Lưu lịch sử tài chính trong `data/game.db` (SQLite), theo dõi Số dư, Lãi/Lỗ ròng, ROI%, Tỷ lệ ngày thắng, Max Drawdown, **Luck Alpha** (lệch so với kỳ vọng toán học), biểu đồ Đường vốn vs Đường EV lý thuyết và Bảng xếp hạng nhiều người chơi.
4. **Phòng Lab XSTK (Randomness Audit & Bayesian):**
   - Kiểm định Chi-squared & G-test, kiểm định đa kiểm định Benjamini–Hochberg (BH-FDR), kiểm định khớp $\text{Binomial}(27, 0.01)$, kiểm định Lô Rơi (Markov), phân phối Lô Gan vs Hình học $\text{Geometric}(p = 23.77\%)$, và bảng xếp hạng 100 số kèm khoảng tin cậy Bayesian 95%.
5. **Đấu Trường Chiến Lược (Walk-Forward Backtest & Monte Carlo):**
   - Backtest cuốn chiếu 5 chiến lược chọn số trên 500 ngày thật.
   - Mô phỏng Monte Carlo so sánh quản lý vốn: **Bold Play (Định lý Dubins–Savage)** vs **Cược đều (Flat)** vs **Rải 10 số** vs **Gấp thếp (Martingale)**.

## Cách chạy Local (không lo xung đột port)
```bash
pip install -r requirements.txt
python app.py
```
Hoặc nhấp đúp trực tiếp file `start_app.bat`.
- App ưu tiên chạy tại port cao ít đụng hàng (`18080`), **tự động kiểm tra và nhảy sang port trống kế tiếp** nếu bị tiến trình khác chiếm dụng, và tự mở trình duyệt.
- Muốn chạy không tự mở trình duyệt: `python app.py --no-browser`.

## Chạy bộ kiểm thử toán học & API
```bash
pytest -v
```

## Cách Publish thành Web App công khai
Ứng dụng tự đọc biến môi trường `PORT` và phục vụ cả API lẫn giao diện tĩnh qua một tiến trình duy nhất (`uvicorn backend.server:app --host 0.0.0.0 --port $PORT`), có thể deploy trực tiếp lên **Render**, **Railway**, **Fly.io** hoặc VPS Linux/Windows.
