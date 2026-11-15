# Kiểm thử Receiver Flow Control

Bộ test chính cho phần bạn phụ trách nằm trong `test/flow_receive/`.
Giữ nguyên code khung và interface hiện tại; dùng bảng `receive_buffers` riêng.
Chỉ dùng Python standard library, không cần raw socket thật, sudo hay firewall.

## Cách chạy

Chạy từ thư mục gốc `CO3094_streaprous` bằng PowerShell:

```powershell
# 31 ca trọng tâm: buffer, window, tích hợp nhận byte stream
.\.venv\Scripts\python.exe test/run_flow_receive_tests.py --core

# 36 ca: trọng tâm + 5 ca bổ trợ FIN/RST/cleanup
.\.venv\Scripts\python.exe test/run_flow_receive_tests.py

# Chạy riêng một file
.\.venv\Scripts\python.exe -m unittest discover -s test/flow_receive -p "test_window.py" -v
```

Runner trả exit code 0 khi pass, khác 0 khi fail/error. Log thường của skeleton
được ẩn; log của ca fail vẫn được hiển thị. Không dùng kết quả chạy toàn bộ thư
mục `test/` để kết luận riêng phần receiver: bộ cũ còn test cả các phần khác.

## Căn cứ và phạm vi

- PDF `CO3094_assignment_streaprous.pdf`, mục 2.1, trang 7–8 mô tả ordered byte
  stream, bảng kết nối và interface socket. Phụ lục trang 29–32 mô tả raw
  connection và dispatcher.
- PDF không chốt công thức window khi có dữ liệu sai thứ tự, số ACK cho mỗi
  packet hoặc một packet WINDOW_UPDATE riêng. Đây là lựa chọn thiết kế nhóm.
- Email của thầy và nội dung Chapter 3 bạn cung cấp xác định ba phần lý thuyết:
  reliable, flow control, congestion control. Bộ này tập trung receiver flow control.
- Duplicate, overlap, out-of-order và cumulative ACK được kiểm tra tại điểm
  giao với RDT vì chúng ảnh hưởng dung lượng buffer và thứ tự giao dữ liệu.
- Dùng sequence theo byte và cumulative ACK, không áp dụng ACK riêng từng
  packet của SR làm tiêu chí cho TCP-like byte stream.

## Các file test

| File trong `flow_receive/` | Số ca | Mục tiêu |
| --- | ---: | --- |
| `test_buffer.py` | 13 | Bộ nhớ theo byte; byte đã ACK vẫn chiếm chỗ tới khi ứng dụng đọc; gap, trùng, overlap; cửa sổ hữu hạn; byte stream; nhiều vòng truyền qua buffer nhỏ |
| `test_window.py` | 8 | Phân biệt free memory và advertised window; biên phải cửa sổ; window 16-bit; đóng cửa sổ, đọc rồi mở lại; window trên TCP header |
| `test_stream.py` | 10 | Tích hợp `run_conn_recv`, ACK theo byte, PSH tùy chọn, dữ liệu trùng/sai thứ tự/vượt cửa sổ, trạng thái nhận và hai buffer độc lập |
| `test_lifecycle.py` | 5 | Bổ trợ B05: FIN chờ gap, DATA+FIN trước EOF, RST hợp lệ, close và close-all giải phóng buffer |
| `flow_receive_support.py` | — | Fixture ESTABLISHED, packet hợp lệ, socket ghi nhận ACK; không thực hiện handshake |

## Hai giá trị window đã thống nhất

Theo lựa chọn bạn xác nhận, giữ thiết kế hiện tại và kiểm tra riêng:

1. `get_rwnd()` là `capacity - occupied`: dung lượng vật lý còn trống. Occupied
   tính bằng byte duy nhất thực sự còn lưu. Byte trùng không chiếm thêm chỗ;
   byte đã ACK nhưng ứng dụng chưa đọc vẫn chiếm chỗ.
2. `get_advertised_rwnd()` là độ dài dải sequence từ cumulative ACK tới biên
   phải, tối đa 65535 trên TCP header. Khi chưa hoàn tất FIN, biên phải dựa trên
   `read_seq + capacity`, không lùi chỉ vì lưu thêm dữ liệu sai thứ tự.

Ví dụ capacity=8, đang chờ byte 100, nhận trước `gh` ở sequence 106–107:

| Giá trị | Kết quả |
| --- | ---: |
| Bộ nhớ đang dùng | 2 byte |
| `get_rwnd()` | 6 byte |
| Cumulative ACK | 100 |
| `get_advertised_rwnd()` | 8 |
| Biên phải, không bao gồm | 108 |

Window=8 cho phép sequence 100–107, trong đó 106–107 đã được lưu; không có
nghĩa còn chỗ cho 8 byte mới bất kỳ. Kiểm tra sequence và loại trùng cùng bảo
vệ buffer. Ứng dụng đọc dữ liệu làm biên phải tiến lên. Khi nhận liên tục và
chưa FIN, hai giá trị window thường trùng nhau.

Đây là lựa chọn đã thống nhất để kiểm thử, không phải công thức chi tiết trong
PDF. Nếu nhóm đổi chính sách, cập nhật hợp đồng và test window trước khi đổi code.

## Kiểm tra cửa sổ đóng và mở lại

- Unit test giữ dữ liệu chưa đọc để tạo buffer đầy: free=0, window=0. Byte ngoài
  cửa sổ bị từ chối; đọc xong rồi truyền lại thì nhận được.
- Integration test chấp nhận B04 đọc trước khi gửi ACK; không bắt buộc hai ACK
  đóng rồi mở cửa sổ nếu ứng dụng đã đọc ngay.
- Ca slow-reader tạm trì hoãn một lần gọi `read_stream()` để mô phỏng ứng dụng
  chưa tiêu thụ dữ liệu. Peer gửi lại segment trùng: quan sát ACK window=0,
  sau đó ACK mở cửa sổ và chỉ giao dữ liệu một lần.
- Ca đó chứng minh phản hồi của receiver khi peer gửi lại; chưa chứng minh
  sender có persist timer, tự phát probe hoặc phục hồi mọi window update bị mất.
  Những phần này cần kiểm tra khi ghép sender theo thiết kế nhóm.

## Phạm vi không dùng để chấm riêng receiver

Handshake, kiểm tra checksum đầu vào, định tuyến dispatcher, mã phiên tái kết
nối, nhiều reader đồng thời trên một socket, lỗi I/O socket, TCP state machine
đầy đủ, sender retransmission/persist, peer rwnd, cwnd và congestion control.
Các chức năng đó có thể cần cho sản phẩm tích hợp; việc chúng xuất hiện trong
test cũ không tự biến chúng thành yêu cầu cá nhân của bạn.

FIN/RST/cleanup là nhóm bổ trợ B05, không thuộc 31 ca core. Packet giả đều hợp
lệ và kết nối đã ESTABLISHED. Bộ mới không có expectedFailure hay skip.

## Kết quả

- Core: **31/31 pass**.
- Core + lifecycle: **36/36 pass**.
- Chỉ là kiểm thử receiver bằng mô phỏng; chưa kết luận toàn bộ reliable,
  flow control, congestion control hay bài tập đã hoàn tất.
- Không sửa source transport trong lần thiết kế bộ test này.

## Bộ cũ cho tích hợp toàn nhóm

Các test cũ được giữ nguyên trong lần thiết kế lại phạm vi này. Kết quả 107
test, 22 fail và các file `test-results.log/json` bên dưới thuộc bộ cũ, không
phải kết quả bộ receiver mới.

---

Receiver test suite (legacy)
===================

Run from the repository root in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s test -p "test_*.py" -v
```

Use `-p "test_b09_fin_rst.py"` to select the FIN/RST suite.

These tests target `streaprous_socket/streaprous_raw_connection.py`, not the
external `streaprous_raw_connection_modified.py` reference implementation.

Fixture changes
---------------

- Connections are ordinary `raw.conn_struct` values. Buffers are registered in
  `raw.receive_buffers[(client_ip, client_port)]`, not in a `receiver` field.
- `ReceiverTestCase` isolates and restores both connection and receiver tables.
  The shared `session()` helper registers its buffer in the receiver table.
- `receiver_for(conn)` reads that production table directly. Tests that inspect
  discarded buffers retain a reference before cleanup removes the table entry.
- B04 reads contiguous data before sending one ACK. Packet expectations use the
  post-read window, retaining separate ACKs for duplicate/out-of-order packets.
  Zero-window behavior inside the buffer is still tested independently.
- Cleanup races use the public `close_connection()` API instead of the old
  implementation's private `_remove_connection()` helper.
- The reentrant-close test runs in a subprocess with an 8-second timeout, so a
  deadlock is reported as a failure without hanging the entire test run.

Validation after adaptation
---------------------------

107 tests: 81 passed, 22 failed, 0 errors, 1 skipped, 3 expected failures.
The expected-failure decorators were already present for sender integration.
The skipped test requires an explicitly prepared Linux raw-socket environment.

All tests pass in these files:

- `test_receive_buffer.py`
- `test_receiver_integration.py`
- `test_run_conn_recv.py`
- `test_b09_abnormal_packets.py`
- `test_b09_zero_window.py`
- `test_b09_fin_rst.py`
- `test_b09_handshake.py`

Remaining failures concern connection replacement/concurrency, sender sequence
bookkeeping, empty probes, handshake payload/validation, malformed packet
validation, and retaining unread data when ACK transmission fails. They remain
visible rather than changing their expected data/sequence behavior to pass.

`test-results.log` contains the captured run, and `test-results.json` contains
counts and failure tracebacks. The transport source was not edited as part of
this test adaptation.
