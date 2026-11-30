---
name: lunar-rewind-edit
description: Turn Lunar Client Rewind shader renders from the Vast.ai GPU desktop (lunar-rewind/<batch>) into TheDemonTuan Shorts and long videos with minecraft-showcase-edit.
version: 1.0.0
---

# Lunar Rewind → video TheDemonTuan

Dùng khi có tin "🎬 Render Lunar Rewind mới" trong chat, khi người dùng nhắc `lunar-rewind/<batch>`, render Lunar, Rewind, hoặc video quay từ máy Vast.

## Nguồn đến từ đâu

- Người dùng quay gameplay bằng **Lunar Client Rewind**: Rewind lưu dữ liệu trận đấu, không lưu hình. Họ mở bản ghi trong Rewind Editor trên máy GPU thuê ở Vast.ai, trên đó có sẵn shader **Complementary Unbound** đã chỉnh sáng cho cảnh đêm và tầm nhìn 32 chunk. Họ chọn góc máy (POV, Free Camera, Follow, Third Person), rồi export MP4 H.264 (NVENC nếu host hỗ trợ, không thì libx264).
- Lệnh `vast-lunar send` trên máy người dùng chép từng file export vào `/opt/data/workspace/lunar-rewind/<batch>/` và lên Drive `lunar-rewind/<batch>/`, rồi gửi tin thông báo kèm thông số từng file và phần `Yêu cầu dựng` (nếu có).
- Bot không điều khiển máy Vast: không thuê hay huỷ máy, không SSH vào, không tự export lại. Thiếu cảnh hay cần góc khác thì nói rõ cần export gì ([export.md](references/export.md)), người dùng sẽ làm.

## Quy trình

1. **Lấy nguồn.** `ls /opt/data/workspace/lunar-rewind/<batch>/`. File chỉ có trên Drive: `drive get lunar-rewind/<batch>/<file> /opt/data/workspace/lunar-rewind/<batch>/<file>`. Không sửa file nguồn; mọi thứ dựng nằm trong `lunar-rewind/<batch>/edit/`.
2. **Đo từng file bằng `ffprobe`**: thời lượng, kích thước, fps (`avg_frame_rate` khác `r_frame_rate` là VFR), codec, có audio hay không. Nguồn VFR hoặc lệch fps thì render ra fps cố định theo skill gốc. Tên file thường là tên góc máy; khi không rõ, xem contact sheet để biết.
3. **Chốt yêu cầu một lần, ngắn gọn.** Lấy từ `Yêu cầu dựng` trong tin thông báo hoặc câu trả lời của người dùng: Short 9:16, Long 16:9 hay cả hai; nhạc đã có quyền (file trong workspace/Drive) hay chỉ tiếng game; tên pack/skill, status, CTA. Thiếu thì hỏi, đừng đoán status hay CTA.
4. **Dựng bằng `minecraft-showcase-edit`.** Đọc `SKILL.md`, `references/style.md`, `references/tdt.md` và `references/config.md` của skill đó trước khi viết config, rồi đi đúng trình tự preview → render → QA của nó (`scripts/render_local.py` mặc định). Những điểm riêng của nguồn Rewind:
   - Nhiều góc của cùng một lần quay chung timeline: căn bằng contact sheet quanh khoảnh khắc activate/impact, đổi góc theo thời gian liên tục, không phát lại cùng cảnh.
   - Ánh sáng và màu đã chỉnh sẵn trong shader: không thêm LUT, color grade, gamma, zoom hay shake. Cảnh đêm vẫn tối tới mức không thấy cơ chế thì báo người dùng và đề nghị export lại sáng hơn ([export.md](references/export.md)), đừng kéo sáng tới vỡ màu. Nâng bóng nhẹ như style.md cho phép thì được.
   - Short: có bản export dọc 1080×1920 thì dùng nguyên khung, không cần canvas. Chỉ có bản ngang thì làm theo quy tắc canvas 9:16 của skill gốc, không crop.
   - Giữ tiếng game của bản export. Export không có audio thì dựng bản có nhạc đã có quyền, hoặc hỏi người dùng.
5. **QA rồi giao.** Đo file cuối và xem lại hook, payoff, outro như skill gốc yêu cầu. Gửi người dùng qua Telegram (dưới 2 GB). Khi được bảo mới `drive put <file> lunar-rewind/<batch>`; Drive từ chối tên trùng, nên đổi tên chứ đừng ghi đè.
6. **Ghi chú dự án** `lunar-rewind/<batch>/edit/NOTES.md`: nguồn và timecode đã dùng, quyết định dựng, tên và phiên bản output, góp ý của người dùng. Góp ý dùng lại được cho lần sau thì đề nghị thêm vào `references/style.md` của skill gốc, và chỉ thêm khi người dùng đồng ý.

## Không làm

- Không đăng YouTube, TikTok hay bất kỳ đâu; không xoá file trên Drive hay trong `lunar-rewind/`.
- Không chạy Python, whisper hay việc tốn credit trên Modal khi chưa được duyệt (`render -- ffmpeg …` cho FFmpeg vẫn theo skill gốc).
- Không tải nhạc hay footage từ web khi chưa được phép.
