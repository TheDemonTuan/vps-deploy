# Bản đồ giao diện máy Vast

Toạ độ theo ảnh `vast-lunar shot` (1920×1080) và cửa sổ game phóng to như `vast-lunar game` để lại. `vast-lunar render` tự đi hết đường dưới đây; chỉ dùng bản đồ này khi lệnh báo lỗi. Cách làm: chụp màn hình, so với bảng, bấm bằng `vast-lunar ui`, chụp lại sau mỗi bước.

## Launcher

Cửa sổ "Lunar Client", chưa phóng to.

| Chỗ | Toạ độ |
|---|---|
| "Continue as Guest" (lần đầu) | 1409, 791 |
| LAUNCH GAME (phiên bản ghi trên nút) | 780, 371 |
| Mũi tên phiên bản trên nút → trang Versions | 921, 371 |
| Versions: thẻ Lunar 26 / Lunar 1.21 | 436, 367 / 633, 367 |
| Versions: ô Version (danh sách bản con) / Launch Game | 1598, 743 / 1512, 875 |

Hộp "KDE Wallet Service" hiện ra thì đóng bằng Cancel.

## Menu chính của game

- Rewind: nút ⏪ ở hàng biểu tượng dưới cùng, (1097, 997).
- Đóng Rewind Editor sẽ ra màn hình "Connection Lost": bấm "Back to Server List" (959, 599) để về menu.

## Rewind home

| Chỗ | Toạ độ |
|---|---|
| Ô tìm kiếm (lọc mọi hàng theo tên) | 958, 67 |
| Thẻ đầu hàng Recent (sau khi tìm: project cần mở) | 169, 220 |
| Thẻ đầu hàng Projects | 169, 570 |
| Create Project / Create | 1763, 67 / 959, 793 |
| Đóng | 1880, 67 |

Hàng Rewinds báo "No Compatible Rewinds" nghĩa là game đang chạy khác phiên bản với bản ghi.

## Rewind Editor

| Chỗ | Toạ độ |
|---|---|
| Tab Properties / Media / Timelines / Export | 1382, 126 / 1450, 126 / 1515, 126 / 1581, 126 |
| Lưu project / đóng editor | 1729, 67 / 1880, 67 |
| Export, lần đầu mỗi máy: Download Rendering Module (~100 MB, khoảng 1 phút) | 1619, 271 |
| File Format (MP4) / Codec (H.264) / Encoder | 1607, 251 / 1607, 302 / 1607, 361 |
| Resolution W / H, Framerate | 1571, 458 / 1660, 458, 1563, 500 |
| Bitrate (Auto - Quality) / Export Audio | 1607, 546 / 1543, 634 |
| Sau `vast-lunar ui scroll 1600 600 6`: Render video | 1611, 678 |

- Preview ở trên bên trái, timeline ở dưới, mỗi shot một layer gameplay. Chọn layer rồi mở Properties để thấy Camera (Mode: POV, Free Camera, Follow, Third Person…), FOV, Speed, Sounds, Packs (bật resource pack ở đây).
- Encoder mặc định là "Software H.264 (libx264)". Chọn NVENC chỉ khi `vast-lunar status` báo host có NVENC.
- Render video mở hộp lưu của KDE ở `~/.minecraft/rewind/videos/`: `ctrl+a`, gõ `<Tên>.mp4`, Enter.
- Trong lúc render có tiến trình `~/.lunarclient/ffmpeg/bin/ffmpeg` và file `.pcm` cạnh video; `vast-lunar pull` tự chờ. Render xong, Lunar mở một cửa sổ Dolphin vào thư mục đó: bỏ qua.
