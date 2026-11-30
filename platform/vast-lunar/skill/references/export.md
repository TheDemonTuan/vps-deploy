# Export từ Rewind Editor (máy Vast)

Đây là tài liệu để bot đề nghị người dùng export lại khi nguồn chưa đạt. Bot không tự làm các bước này.

## Thiết lập sẵn trên máy

- Lunar Client mở từ icon trên desktop, bản Minecraft mặc định của launcher. Bản ghi Rewind chỉ hiện trong Editor khi mở cùng phiên bản Minecraft đã dùng để quay.
- Shader Complementary Unbound (bản mới nhất lúc thuê máy) luôn bật và đã chỉnh sẵn: đêm sáng hơn (ánh trăng 1.8, bầu trời đêm 1.5, ambient 150%, hang 200%, đuốc 1.2), bóng đổ xa 256 block, sương xa gấp đôi, ảnh nét hơn (sharpening 7, anisotropic 16×). Nếu vẫn quá tối thì vào Options → Video → Shader Packs → Shader Pack Settings → Lighting, tăng `LIGHT_NIGHT_I` hoặc `AMBIENT_MULT`, rồi export lại.
- Tầm nhìn 32 chunk, khoảng cách hiển thị entity tối đa, độ sáng (Brightness) Bright. Phần thế giới thấy được trong Rewind chỉ gồm những chunk đã được gửi xuống lúc quay, nên lúc quay cũng cần để tầm nhìn cao (máy chủ hoặc singleplayer từ 16 chunk trở lên).
- Bản ghi quay ở máy khác: chép vào `~/.minecraft/rewind/rewinds/` trên máy Vast (`vast-lunar push rewind <file>`). Resource pack dùng lúc quay (texture skill, model) cũng cần có trên máy (`vast-lunar push rp <zip>`); bật nó trong phần Effects (Resource Packs) của Rewind Editor.

## Project và export

| Mục | Long (YouTube) | Short (Shorts/TikTok) |
|---|---|---|
| Create Project → Resolution / Orientation | 1080p, Horizontal (1440p hoặc 4K khi cần nét hơn, export lâu hơn) | 1080p, Vertical |
| Framerate | 60 | 60 |
| Camera (Properties của layer Rewind) | Free Camera hoặc Follow cho cảnh rộng, POV khi HUD/charge/chant là thông tin chính | tương tự, khung chặt hơn |
| Export → Video → File Format / Codec / Encoder | MP4 / H.264 / NVENC nếu có trong danh sách, không thì Software H.264 (libx264) | như bên trái |
| Audio Settings | Export Audio bật, Stereo | Export Audio bật, Stereo |

- Lần export đầu trên mỗi máy, tab Export báo "Rendering Module (ffmpeg) is not installed": bấm Download (~100 MB) một lần. `vast-lunar status` cho biết host có NVENC không; không có thì libx264 (20 Mbps) vẫn dùng được, chỉ chậm hơn.
- Render video mở hộp thoại Save, mặc định vào `~/.minecraft/rewind/videos/`; giữ thư mục đó, chỉ đặt tên file.
- Mỗi góc máy export thành **một file riêng** đặt tên theo góc (`pov.mp4`, `wide.mp4`, `follow.mp4`) trên cùng một timeline để bot căn cảnh. Không chèn chữ, nhạc hay hiệu ứng trong Rewind; bot dựng phần đó.
- Export xong chạy `vast-lunar send "<yêu cầu dựng>"` trên máy người dùng: file vào `lunar-rewind/<batch>/` của bot kèm tin thông báo trong chat.
