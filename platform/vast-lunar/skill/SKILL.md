---
name: lunar-rewind-edit
description: End-to-end TheDemonTuan videos from a Lunar Client Rewind recording (.rewind), the owner's brief and music link - analyze it, build the Lunar project with POV and freecam shots, render it with shaders on a rented Vast.ai GPU (vast-lunar), then edit with minecraft-showcase-edit.
version: 2.0.0
---

# Lunar Rewind → video TheDemonTuan

Dùng khi người dùng gửi file `.rewind` (qua Telegram, hoặc tên/link trên Drive) kèm yêu cầu dựng và thường kèm link nhạc, hoặc nhắc Lunar Rewind, freecam, render shader, máy Vast. Bot tự làm hết từ bản ghi tới video cuối: phân tích, viết kịch bản, đặt góc máy, thuê máy GPU render, tải nhạc, dựng, giao. Với nguồn `.rewind`, skill này thay câu "không dựng replay, không tạo góc máy mới" trong `minecraft-showcase-edit`.

## Công cụ

`vast-lunar` (lệnh có sẵn trong container) điều khiển một máy GPU thuê ở Vast.ai: desktop Linux có Lunar Client 26.3, shader Complementary Unbound luôn bật (chỉnh sáng cho cảnh đêm, sắc nét, tầm nhìn 32 chunk). Key Vast của bot chỉ tìm, thuê, xem và huỷ máy, không nạp tiền được. Giá tối đa $0.10/giờ, lấy máy rẻ nhất.

| Lệnh | Việc |
|---|---|
| `vast-lunar up` | thuê máy rẻ nhất, chờ cài xong (5–10 phút) |
| `vast-lunar status` | máy đang thuê: giá, tiền đã tốn, có NVENC không |
| `vast-lunar push rewind FILE` / `push project DIR` / `push rp ZIP` | đưa bản ghi, project Lunar, resource pack lên máy |
| `vast-lunar render "TÊN"` | mở game, mở project TÊN trong Rewind Editor, render ra `TÊN.mp4` (độ phân giải, fps của project), chờ xong rồi kéo về `lunar-rewind/<giờ>/` |
| `vast-lunar music URL [DIR]` | tải bài nhạc từ link người dùng gửi (YouTube, TikTok, SoundCloud…) thành WAV |
| `vast-lunar shot FILE.png` | chụp màn hình máy (1920×1080) để xem khi có lỗi |
| `vast-lunar ui click X Y` / `key K` / `type CHỮ` / `scroll X Y N` / `drag X1 Y1 X2 Y2` | chuột, phím trên máy đó, toạ độ theo ảnh chụp |
| `vast-lunar game` | khởi động lại game tới menu chính |
| `vast-lunar get PATH [DIR]` | lấy file hoặc thư mục từ máy về (log, project) |
| `vast-lunar pull` | kéo các video render chưa lấy, tự chờ nếu còn đang render |
| `vast-lunar down` | huỷ máy; từ chối nếu còn video chưa kéo về |

Script phân tích nằm trong skill `minecraft-showcase-edit`, đặt `S=/opt/data/skills/media/minecraft-showcase-edit/scripts`:
- `lunar_rewind.py`: giải mã `.rewind` (quỹ đạo người chơi, vị trí mob, sự kiện theo thời gian).
- `lunar_build_multi.py`: viết project Lunar (POV + freecam, tự tìm góc).
- `world_cam.py` và `mc_world.py`: tìm góc freecam nhìn thoáng theo block thật của save world.

Đọc docstring của chúng trước lần dùng đầu. Cách đặt góc và sở thích đã được người dùng duyệt: [freecam.md](references/freecam.md). Bản đồ giao diện để gỡ lỗi bằng tay: [editor.md](references/editor.md).

## Quy trình

1. **Nhận việc.**
   - Thư mục làm việc `W=/opt/data/workspace/lunar-rewind/<YYYYMMDD-tên>`.
   - Chép bản ghi vào `$W/rewind/rewinds/26.3/`, giữ nguyên tên file. File gửi qua Telegram nằm trong cache; file trên Drive thì `drive get`.
   - Người dùng gửi save world (zip của `saves/<World>`) thì giải nén vào `$W/world/`.
   - Ghi `$W/BRIEF.md`: yêu cầu, link nhạc, Short hay Long, tên pack, trạng thái (released / coming soon), phiên bản in lên video.
   - Thiếu thứ không tự suy được (trạng thái, phiên bản, tên pack mới) thì hỏi **một lần**, gộp mọi câu hỏi; trong lúc chờ vẫn làm các bước không phụ thuộc. Không nói định dạng thì làm một Short 9:16.
   - Bản ghi phải quay trên Lunar 26.3 (bộ script đọc giao thức 777). `analyze` lỗi hoặc ra dữ liệu vô nghĩa thì hỏi người dùng đã quay bằng phiên bản nào.
2. **Phân tích bản ghi.**
   - Chạy `cd $W && python3 $S/lunar_rewind.py analyze rewind/rewinds/26.3/<file> --out traj_main.json > events.txt`.
   - Từ `events.txt` (chữ action-bar, âm thanh, tên vật phẩm và skill theo thời gian), quỹ đạo và các đợt `add_entity` (block rơi là phá huỷ), lập danh sách khoảnh khắc. Mỗi skill gồm charge → release → impact → 1–2 s dư âm. Ghi cả các đoạn chết: bay, đi bộ, chờ hồi chiêu.
   - Viết `$W/KICH_BAN.md`: hook (cảnh mạnh nhất), thứ tự cảnh, góc máy từng cảnh, chữ trên màn hình, chỗ drop nhạc rơi vào.
3. **Project Lunar.**
   - Viết `$W/shots_multi.json` theo [freecam.md](references/freecam.md). Mặc định shot đầu là toàn bộ bản ghi ở POV, sau đó nối mỗi khoảnh khắc lớn một freecam rộng hoặc nhìn từ trên.
   - Chạy `cd $W && REWIND_ROOT=$W/rewind TRAJ_DIR=$W python3 $S/lunar_build_multi.py shots_multi.json`. Kết quả là `$W/rewind/projects/26.3/<Tên vN>/` và `$W/layout.json` (giờ render ↔ giờ bản ghi). Sửa hết các cảnh báo `!!`.
   - Có save world thì dùng `auto: wide|top`, rồi chạy `python3 $S/world_cam.py preview layout.json $W/world $W/previews/` và xem `previews/cams_all.png` trước khi render.
   - Mỗi lần build lại thì tăng tên project (v1, v2…).
4. **Render trên máy Vast.**
   - `vast-lunar up`. Từ đây mọi đường kết thúc đều phải `vast-lunar down`: xong, lỗi, người dùng huỷ, hay phải chờ người dùng trả lời lâu. Máy chạy không là tốn tiền thật.
   - Tải nhạc ngay: `vast-lunar music URL $W/music`. Link người dùng gửi là sự cho phép tải đúng bài đó. Không có link thì hỏi; người dùng không muốn nhạc thì làm bản chỉ có tiếng game.
   - Đưa dữ liệu lên:
     - `vast-lunar push rewind $W/rewind/rewinds/26.3/<file>`;
     - `vast-lunar push project "$W/rewind/projects/26.3/<Tên vN>"`;
     - resource pack người dùng gửi (skin, texture skill): `vast-lunar push rp <zip>`, rồi bật trong Packs của layer ([editor.md](references/editor.md)).
   - `vast-lunar render "<Tên vN>"` chạy tới khi in đường dẫn MP4. Render libx264 mất khoảng 1–3 lần độ dài video; báo người dùng thời gian ước tính.
   - Kiểm tra bản render: `ffprobe`, contact sheet 1 fps toàn bộ, rồi 4–8 fps quanh từng skill. Freecam bị che, nhìn lên trời hay tối đen thì bỏ khi dựng. Chỉ build v(N+1) và render lại khi cảnh chính hỏng, trong lúc máy vẫn đang thuê.
   - Ghi giá từ `vast-lunar status`, chạy `vast-lunar down`, rồi chạy lại `vast-lunar status`: phải báo không còn máy.
5. **Dựng.**
   - Theo `minecraft-showcase-edit`: đọc `SKILL.md`, `references/style.md`, `references/tdt.md` và `references/config.md` trước khi viết config, rồi đi đúng trình tự preview → render → QA.
   - Thời điểm từng cảnh lấy từ `layout.json`: giờ render = r0 + (giờ bản ghi − a).
   - Tìm drop của nhạc bằng `loudness.py` khi `beats.py` thiếu NumPy.
   - Shader đã làm sáng cảnh đêm: chỉ nâng tối khi contact sheet vẫn tối.
   - Quy tắc riêng của người dùng: mục Dựng trong [freecam.md](references/freecam.md).
6. **Giao.**
   - Gửi video qua Telegram (dưới 2 GB), kèm một dòng timeline, các giả định đã chọn (tên, trạng thái, hook) và tiền máy đã tốn.
   - Chỉ đưa lên Drive khi được bảo (`drive put`; trùng tên thì đổi tên, không ghi đè).
   - Ghi `$W/NOTES.md`: bản ghi, project, timecode, nhạc, quyết định dựng, góp ý.
   - Góp ý dùng lại được thì đề nghị thêm vào `references/freecam.md` hoặc `style.md`; chỉ thêm khi người dùng đồng ý.

## Khi có lỗi

- `up` báo không có máy hoặc lỗi credit: báo người dùng (credit nạp ở tài khoản Vast của họ), không thử lại liên tục.
- `render` báo "did not start" hoặc chờ quá lâu: `vast-lunar shot x.png`, xem ảnh, xử lý theo [editor.md](references/editor.md) bằng `vast-lunar ui …`, rồi `vast-lunar pull`.
- Game treo hoặc màn hình đen: `vast-lunar game` rồi `render` lại.
- Editor báo bản ghi dùng mod khác ("different mods"): đọc `externalMods` trong `metadata.json` của bản ghi và báo người dùng. Project phải giữ đúng danh sách đó.
- Kẹt quá 30 phút không tiến triển: `pull` những gì đã có, `down`, rồi báo người dùng kèm ảnh chụp màn hình.

## Không làm

- Không để máy Vast chạy khi không render, không thuê hai máy, không đổi giá trần.
- Không đăng video ở đâu; không xoá file trên Drive hay trong `lunar-rewind/`.
- Không chép khoá, token hay file riêng của bot lên máy Vast; chỉ chép bản ghi, project, pack và nhạc của người dùng.
- Không tải nhạc hay footage ngoài link người dùng gửi.
