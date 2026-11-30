# Góc máy và dựng từ Rewind

Kinh nghiệm từ các video trước (Gojo, Sukuna, Saitama, Mahoraga, Shadow Monarch, Hand of God), đã được người dùng duyệt.

## Đọc dữ liệu `analyze`

- **Độ chính xác.** Quỹ đạo người chơi đúng khoảng 0.3 block; vị trí mob lấy từ gói 0x23.
- **Gói không dùng được.** Gói di chuyển tương đối đã đổi định dạng ở 26.x: chỉ tin bản ghi người chơi (type 2/3) và 0x23.
- **Mob "đối thủ".** Tìm UUID trong chữ action-bar, ví dụ "Infinity: Warden 500/500" → `eid=`.
- **Đọc sự kiện.**
  - Số máu: lúc trúng đòn.
  - Âm thanh: skill nào (`entity.warden.sonic_boom`, `tdt_gojo:purple_charge`).
  - Loạt `add_entity` block rơi: phá huỷ.
- **Thời gian.** Phần POV: giờ render bằng giờ bản ghi (lệch dưới 0.1 s), nên danh sách sự kiện chính là danh sách cắt.
- **Đoạn thừa, nhận ra từ dữ liệu:**
  - bay: tốc độ trên 15 block/s, y gần như không đổi, chat "Set own game mode to Spectator Mode";
  - đi bộ giữa các mục tiêu: 5–6 block/s, không có sự kiện;
  - chờ hồi chiêu.

## Cấu trúc project

- Chưa xem được toàn bộ bản ghi thì **không cắt trong Lunar**: shot 1 là cả bản ghi ở POV (không có `cam`), sau đó nối mỗi khoảnh khắc lớn một freecam. Cắt khi dựng.
- Nhiều bản ghi (mỗi skill một file) gộp vào một project: `rewinds` trong `shots_multi.json` có nhiều key, mỗi shot ghi `"rw": key`.
- Không thêm clip thừa vào bản render; người dùng coi đó là lỗi.

## Đặt freecam

- **Có save world.**
  - Đặt `"world": "<$W/world>"` và `"cam": {"auto": "wide"|"top", "t": <giây>, "face": "front|side|behind|any"}`.
  - `world_cam` tìm trên một vòm quanh hành động (wide: 7–13 block, nghiêng 18–48°; top: 4.5–7.5 block, 55–78°). Nó chỉ giữ chỗ nhìn thấy thân, đầu và vùng skill (y+2.5) suốt cả shot.
  - Tuỳ chọn: `want`, `elev`, `elevs`, `dists`, `azs` (0 = nam, 90 = đông, 180 = bắc, 270 = tây; dùng để nhìn qua phía trống của một hố), `look_xyz`, `also`.
  - Sau đó luôn chạy `world_cam.py preview` và xem `cams_all.png` (người chơi màu đỏ, mob màu xanh lá). Sửa mọi shot có người chơi bị che hoặc nằm sát mép khung.
- **Save là thế giới hiện tại.** Block bị phá sau lúc quay đã là không khí. Người dùng xoá world thì dùng lại góc cũ: `"cam": {"fixed": <cam trong layout.json cũ>}` (giữ các bản `layout_vN.json`).
- **Không có save.** Dùng `"cam": {"auto": "behind|side|front", "t": …}` (chỉ theo quỹ đạo). Chỉ đặt camera trên **đường người chơi đã đi**, vì chỗ đó chắc chắn là không khí. Không đặt ở vị trí mob: skill đẩy mob xuyên tường, camera sẽ nằm trong đá.
- **Lỗi hay gặp.**
  - Đặt freecam đúng chỗ người chơi đứng cùng lúc: camera nằm trong đầu.
  - Người chơi lùi vào camera.
  - Mob đuổi theo đi xuyên qua camera: để ý cảnh báo `other mob`.
  - Đường bay của người chơi làm `no clear camera`: bỏ shot đó.
- **Hang và đêm.** Freecam không có Night Vision của người chơi nên có thể tối đen: dùng POV cho cảnh đó.

## Chọn góc

- **POV nhiều.** Lần đầu bật skill, charge (orb trên tay, % trên HUD), chiêu bay đi, đòn bị chặn trước mặt, ngắm cảnh phá huỷ lúc cuối. Domain và Teleport chỉ dùng POV, không freecam. "POV" của người dùng nhiều khi quay ở góc F5 phía trước, đã thấy nhân vật: vẫn coi là POV.
- **Freecam** rộng hoặc nhìn từ trên cho phá huỷ diện rộng: mạng nhện từ trên, nổ lớn, chém thế giới, domain dâng lên. Skill nhỏ hoặc cảnh đêm thì freecam xa thường quá nhỏ hoặc quá tối: dùng POV.
- **Người dùng ghét** cảnh bị tường, mob hoặc chính nhân vật che, và "góc tào lao, quay không thấy gì". Góc phải xa hơn, bao quát hơn.
- **Theo thứ tự thời gian, không replay.** Đổi góc trong thời gian liên tục: POV tới lúc release, góc rộng từ lúc release, góc từ trên cho phần dư âm. Không chèn freecam replay giữa lúc kích hoạt và cinematic của nó.
- **Không cắt skill giữa chừng** hoặc ngay sau khi dùng: charge → release → 1–2 s dư âm.
- **Bài test lặp lại** (nhảy từ vách 10 lần…): chỉ giữ lần đầu, các lần có thay đổi, lần hoàn tất và một lần sau đó; cắt hết đoạn leo lại.

## Dựng

- **Khung hình.** Không zoom, crop, spin, shake ở bất kỳ video nào. Short đặt nguyên khung 16:9 trong canvas 9:16, giữ HUD Lunar.
- **Nhạc.** Nhạc đều, không duck dưới tiếng game (nhạc ~0.6, game ~1.4). Drop rơi đúng lúc kích hoạt skill hoặc domain. Hook là cảnh nổ lớn nhất.
- **Chữ.** Tiêu đề kiểu "BEST <THING> IN MINECRAFT"; chữ, intro, outro theo theme Minecraft.
- **Thông tin pack.** Trạng thái và phiên bản lấy từ người dùng, không lấy từ trang web (trang có thể ghi một bản beta khác). Changelog người dùng dán chỉ để hiểu footage, không đưa vào video.
- **Độ dài.** Short khoảng 25–45 s. Long: hook → từng skill theo thứ tự → finale.
