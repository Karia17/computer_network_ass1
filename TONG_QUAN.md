# Tổng quan phiên bản Băng

## Nguồn và mục đích nhánh

- Repo nguồn: https://github.com/Mazy486/Network-ass1-vibe
- Nhánh nguồn: `main`.
- Commit nguồn: `34eed176b891843a35764dd82465ddea8fd87a47` (`final-unslop`).
- Repo nhận: `Karia17/computer_network_ass1`, nhánh `Băng`.
- Giữ nguyên code chạy của phiên bản nguồn để review và đối chiếu trước khi ghép.
  Chỉ thêm tài liệu này, liên kết trong README và quy tắc giữ test/cache local.
- `test_case.py` của nguồn đã chạy tại local, được bỏ theo dõi trên nhánh này
  theo yêu cầu giữ test trên máy. File vẫn còn trong worktree local.
- Chưa merge vào `main` hoặc `integration/flow-control` của repo nhận.

## Thành phần chính

| File/module | Nội dung |
| --- | --- |
| `streaprous_socket/cubic.py` | `CubicCongestionControl`: slow start, tăng cửa sổ theo CUBIC, giảm khi mất gói, fast recovery và xử lý timeout |
| `streaprous_socket/flow_buffer.py` | `SendBufferManager`, `ReceiveBufferManager`, `SenderFlowControl` |
| `streaprous_socket/constant.py` | MSS, kích thước cửa sổ/buffer, RTO, ngưỡng duplicate ACK và tham số CUBIC |
| `streaprous_socket/streaprous_raw_connection.py` | Handshake, packet TCP/IP, nhận/gửi dữ liệu, tích hợp các manager vào raw socket |
| `streaprous_socket/streaprous_packet_dispatcher.py` | Một luồng đọc raw socket và phân packet vào queue theo peer |
| `daemon/` | HTTP request/response, adapter, backend, proxy, routing |
| `apps/`, `www/`, `static/`, `config/` | Ứng dụng mẫu, nội dung web, giao diện và cấu hình proxy |

## Reliable data transfer

Sender chia payload theo MSS, lưu segment chưa được ACK, theo dõi byte đang
truyền (`InFlight`) và timer. `on_ack_received()` xử lý cumulative ACK, có thể
giữ suffix của segment chỉ được ACK một phần. Duplicate ACK có thể kích hoạt
fast retransmit; timeout kích hoạt gửi lại các segment hết hạn.

Các phương thức có ý nghĩa khác bản flow-control của repo nhận:

- `get_next_packet_to_send()` chỉ lấy segment đang chờ.
- `mark_packet_sent()` mới cập nhật pending queue, InFlight và timer.
- `get_timed_out_packets()` liệt kê packet hết hạn; sau lần gửi lại phải gọi
  `mark_retransmission_sent()` để cập nhật timer.

Đây là logic gửi lại theo segment kết hợp cumulative ACK; tài liệu này không
khẳng định implementation đã đáp ứng đầy đủ TCP hoặc mọi yêu cầu Selective Repeat.

## Flow control

Receiver lưu byte duy nhất, xử lý duplicate/overlap/out-of-order và chỉ đọc phần
liên tục thành byte stream. Buffer nhận mặc định là 32 MSS, với MSS=1024 byte.
`get_rwnd()` trả dung lượng trống, còn `get_advertised_rwnd()` biểu diễn dải
sequence được phép nhận đến biên phải của cửa sổ, giới hạn 65535 trên wire.

Trong đường gửi tích hợp, `SendBufferManager.can_send()` kiểm tra giới hạn từ
rwnd và cwnd. Class `SenderFlowControl` cũng có trong file, nhưng session của
raw socket sử dụng `send_mgr`, `recv_mgr` và `cubic` làm các thành phần chính.

## Congestion control

`CubicCongestionControl` có các phương thức `on_ack()`, `on_loss()`,
`on_timeout()` và `get_cwnd()`. Cửa sổ nội bộ tính theo đơn vị MSS/segment;
raw sender chuyển kết quả `get_cwnd()` sang byte trước khi xét gửi.

Các giá trị trong nguồn: cửa sổ khởi tạo 10 MSS, CUBIC C=0.4, beta=0.7,
RTO ban đầu 1 giây và ngưỡng duplicate ACK=3.

## Luồng tích hợp raw socket

1. `accept()` hoàn tất handshake và khởi tạo `cubic`, `send_mgr`, `recv_mgr`, lock.
2. `run_conn_send()` xếp payload vào buffer, gửi các segment được cửa sổ cho phép,
   đọc ACK từ queue và xử lý retransmission/CUBIC.
3. `run_conn_recv()` xử lý ACK cho sender, đưa DATA vào receiver và gửi ACK/window.
4. Đường nhận hiện còn gom dữ liệu theo HTTP headers/Content-Length trước khi
   trả về; hành vi khác API chỉ trả chunk byte stream của nhánh flow-control.

## Điểm cần thống nhất trước khi ghép với flow-control

| Điểm | Nhánh Băng | Nhánh integration/flow-control |
| --- | --- | --- |
| Trạng thái sender | `session.send_mgr` | `snd_base`, `next_seq`, `send_buffer`, `flow_sender` |
| Trạng thái receiver | `session.recv_mgr` | `receive_buffers[key]` và `rcv_nxt` |
| Đọc packet khi gửi | `run_conn_send()` tự lấy packet từ queue | Receive path xử lý ACK/window |
| Hợp đồng gửi | Vòng chờ ACK/timeout, báo số byte payload | Có thể gửi một phần khi hết peer window |
| Hàm nhận | Có logic gom HTTP message | Trả byte stream liên tục đang có |

Những điểm cần review từ code nguồn, chưa sửa trong nhánh nhập:

- `can_send()` đang đoán đơn vị cwnd/rwnd theo độ lớn giá trị. Nhóm cần chốt
  byte/MSS rõ ràng để window nhỏ theo byte không bị nhân MSS ngoài ý muốn.
- Send và recv có thể cùng đọc queue của một peer; cần chốt cơ chế nhận packet
  khi ghép các luồng, tránh hai bên lấy mất ACK/DATA của nhau.
- `push_data()` bị giới hạn dung lượng buffer; vòng gửi cần xử lý cả suffix chưa
  được xếp buffer. Hiện đường gửi còn báo `len(payload)` khi thoát vì idle timeout.
- Nhánh FIN trong raw receive ACK bằng `pkt_seq+1` rồi xóa connection ngay,
  khác xử lý FIN chờ gap và half-close của nhánh receiver hiện tại.
- Khởi tạo handshake, xử lý FIN/RST, cleanup và validation packet cần kiểm tra
  chung; không chọn nguyên file raw connection của một bên để ghi đè bên kia.

## Kiểm thử đã thực hiện

Bộ `test_case.py` của nguồn: **35/35 pass** trong môi trường local với Python.
Test tập trung vào hợp đồng CUBIC và các phép tính giới hạn gửi ở mức mô hình;
không chứng minh toàn bộ đường raw socket, retransmission thực tế hoặc ứng dụng
HTTP đã hoạt động đúng. Chưa chạy live raw-socket end-to-end.

Mã nguồn có hỗ trợ `netifaces` tùy chọn, kèm fallback khi không có thư viện;
việc chạy server thật cần môi trường và quyền raw socket thích hợp.
Không cài thêm dependency hoặc thay đổi firewall
trong lần nhập nhánh này.
