# Bàn giao TV1 và TV7

Cập nhật ngày 29/11/2026. Bản bàn giao TV1/TV7 nằm trên `feat/tv1-tv7-handoff`, phát triển từ commit frontend `65116e0`.

## Backend và tiến độ

- **TV4–TV5 đã thống nhất trên** [`test/tv4-tv5-connect` tại `4a66872`](https://github.com/Karia17/computer_network_ass1/commit/4a66872). Git xác nhận [`3794e5f`](https://github.com/Karia17/computer_network_ass1/commit/3794e5f) đã gộp nhánh này vào `giang`.
- **TV4 đã xác nhận truyền tin trực tiếp giữa các Peer (P2P) đạt.** Thông tin do người dùng chuyển lại. Commit, môi trường và kết quả chi tiết của lần chạy TV4 chưa được cung cấp.
- **Backend dùng để kiểm thử TV1/TV7** là [`origin/giang` tại `80a5f42`](https://github.com/Karia17/computer_network_ass1/commit/80a5f42). Bản này chứa phần TV4–TV5 đã gộp và có thay đổi tiếp theo ở Peer, Tracker và raw transport. Hai bài HTTP component đã chạy lại và PASS với đúng snapshot này.
- **Bản backend mới hơn** trên `origin/giang` là `c84d702`. Hai bài HTTP component trên Windows đều đạt với bản này (exit code 0). Bảng API và lệnh mẫu bên dưới vẫn ghi theo bản `80a5f42`.
- **TV1 PARTIAL.** Virtual host, round-robin, chuyển tiếp HTTP/Basic Auth/cookie, static MIME và định tuyến đúng Peer đã PASS ở mức Proxy và HTTP component. Startup trên VM và raw delivery qua Proxy còn chờ chạy.
- **TV7 PARTIAL.** T04–T07 đã có bằng chứng Node/Edge cho login, danh sách Peer/kênh, direct và broadcast UI, polling, unread và xử lý lỗi. T08–T09 đã chạy một Proxy, một Tracker, ba Peer ở mức HTTP component. T10 đã audit toàn bộ Python, số cảnh báo còn lại ở mục QA.

## API trên `80a5f42`

`HTTP` là bằng chứng kiểm thử qua Proxy hoặc harness gọi handler thật. `SOURCE` là hành vi đọc từ code. Các path dùng dấu `/` cuối.

| Method và path | Đích và auth | Request → response và tác động | Evidence |
| --- | --- | --- | --- |
| `POST /login/` | Tracker, Basic Auth | Body rỗng → 200 `{status:"success",username,peer_id,ip,port}`, cookie `session_id` HttpOnly, Path=/, SameSite=Lax. 401 kèm `WWW-Authenticate` nếu sai hoặc thiếu credential. 503 nếu cấp Peer lỗi | HTTP với Peer đăng ký sẵn. Auto-spawn raw SOURCE |
| `POST /submit-info/` | Tracker, đăng ký nội bộ từ Peer | `{peer_id,username,ip,port}` → 200 `registered`, 400 schema sai, 409 nếu xung đột | HTTP qua harness. Browser qua Proxy nhận 404 |
| `GET /get-list/` | Tracker, cookie | → mảng `[{peer_id,username,ip,port,status}]` của Peer online hoặc 401 | HTTP |
| `POST /add-list/` | Tracker, cookie | `{channel}` → `{status:"joined",channel}`. `username` nếu có phải khớp phiên. Lỗi 400/401/403 | HTTP |
| `GET /channel-list/` | Tracker, cookie | → `{channels:[{channel,members_count}]}` theo kênh của phiên hoặc 401 | HTTP |
| `POST /submit-message/` | Tracker, cookie | Message đầy đủ `message_id,sender,receiver,channel,type,content,timestamp` → `{status:"stored",message}`, lỗi 400/401/403/409. Lưu history, có kiểm tra sender và membership | SOURCE. UI hiện dùng đường gửi P2P |
| `POST /get-messages/` | Tracker, cookie | `{type:"private",receiver}` hoặc `{type:"broadcast",channel}` → `{type,receiver,channel,messages}`, lỗi 400/401/403 | SOURCE. UI đang poll Peer |
| `POST /connect-peer/` | Peer của phiên, Proxy kiểm tra cookie qua Tracker | `{target_user}`, Proxy bổ sung `peer_list` → `{status:"connected",peer_id,target_user,ip,port}` hoặc lỗi | SOURCE |
| `POST /send-peer/` | Peer của phiên | `{target_ip,target_port,content,channel?}` → `{status:"sent",message_id}` sau ACK đích hoặc lỗi | SOURCE. Contract frontend đã test |
| `POST /broadcast-peer/` | Peer của phiên | `{channel,content}` → `{status:"broadcasted",receivers_count,delivered,failed}`. Peer chỉ lọc khi có `channels` của ứng viên | SOURCE. Proxy hiện trả 503, đã test HTTP |
| `GET /messages/` | Peer của phiên | → snapshot `{messages:[{message_id,sender,receiver,channel,type,content,timestamp}]}` của tin nhận, đọc lặp giữ nguyên dữ liệu | HTTP |
| `POST /receive-message/` | Peer nhận, nội bộ P2P | Message canonical, `type` là `direct` hoặc `broadcast` → `{status:"received",message_id}` hoặc lỗi. Direct kiểm tra đích, ID lặp được bỏ qua | HTTP qua harness. Browser qua Proxy nhận 404 |

Handler Peer có thể trả HTTP 200 với `{status:"error",message}`. Backend chưa có `/logout/`, `/me`, `/notifications/`. UI đếm tin chưa đọc từ danh sách tin nhận. Nút đăng xuất ở chế độ thật thông báo phiên server vẫn còn hiệu lực. Người gửi thấy xác nhận gửi khi Peer chỉ trả ID tin nhắn.

**Wiring TV1.** Một origin, một Tracker cho host chat. Proxy đối chiếu cookie với Tracker và kiểm tra Peer ID cùng endpoint trước khi gửi đến đúng worker. `X-Chat-Peer-ID` giúp phát hiện identity cũ trong tab. Round-robin áp dụng cho host có upstream dùng chung state, mỗi Peer giữ queue riêng. Phản hồi chat dùng `Cache-Control: no-store`.

## Kiểm thử và QA

Bằng chứng Windows/Python 3.12 dùng backend `80a5f42` hoặc `c84d702` và working tree TV1/TV7. Hai bài HTTP đều đạt trên mỗi bản. Bài chạy năm tiến trình đăng ký ba Peer qua TCP thông thường và gọi handler thật để đưa tin vào hàng đợi của B. Bài tích hợp TV1/TV7 qua Proxy và raw TCP trên Linux vẫn **NOT RUN (chưa chạy)**. Cần xác định đúng VM lab và có quyền chạy backend trên VM đó.

| Mã | Kết quả hiện tại |
| --- | --- |
| IT01–IT05 | PASS REAL HTTP component cho login, sai Basic, phiên thiếu/sai, đăng ký và discovery. Auto-spawn/đăng ký raw chưa chạy |
| IT06–IT07 | TV4 xác nhận P2P đạt. TV7 đã kiểm tra kết nối trước khi gửi bằng mô phỏng và cách ly hàng đợi qua HTTP thật. Ca tích hợp qua Proxy với ba Peer thật chưa chạy |
| IT08 | Join/list PASS REAL HTTP. Broadcast theo membership BLOCKED, Proxy trả 503 |
| IT09–IT10 | Snapshot đúng Peer và ID lặp PASS REAL HTTP. Polling và dedup PASS MOCK Edge. Browser + raw chưa chạy |
| IT11–IT12 | Chặn gửi trùng cùng tab và phục hồi UI PASS MOCK. Gửi đồng thời và offline/reconnect đa Peer chưa chạy |
| IT13 | PASS REAL Proxy. Sáu request qua hai upstream luân phiên, giữ method/path/query/body Unicode, auth, cookie và hai `Set-Cookie`. Host sai/upstream lỗi/timeout trả phản hồi |
| IT14–IT15 | UI bất biến và nội dung dạng HTML hiển thị dưới dạng text PASS MOCK Edge. HTML/CSS/JS MIME PASS REAL Proxy |

Đã chạy lại 15 kiểm tra JavaScript bằng Node và 6 nhóm kiểm thử Edge với dữ liệu mô phỏng, tất cả đều đạt. Hai kiểm tra mô phỏng cho `check_live.py` xác nhận chế độ `--direct-only` bỏ qua broadcast và chế độ mặc định vẫn kiểm tra broadcast. Bài `POST /echo` qua Proxy đã đạt ở lần chạy trước. Bộ kiểm thử Receiver trên `5c02376` có 36 bài đạt. Chạy cùng bộ trên baseline `65116e0` và working tree đều có 17 bài đạt, 19 lỗi thiếu `raw.receive_buffers`. Discovery ở thư mục gốc lỗi từ trước do bản sao skeleton local thiếu package `app`.

| QA Python | Compile | PEP 8 | PEP 257 |
| --- | ---: | ---: | ---: |
| Baseline `65116e0`, gồm preview local | 21 | 606 | 166 |
| Backend `80a5f42` | 23 | 720 | 178 |
| Working tree TV1/TV7 | 25 | 568 | 147 |

Đếm bằng `pycodestyle 2.15.0` mặc định và `pydocstyle 6.3.0 --convention=pep257`. Cảnh báo chủ yếu về độ dài dòng, khoảng trắng và docstring. Chạy lại hai công cụ trên `tests/integration/check_live.py` sau khi thêm `--direct-only`, cả hai trả exit code 0. Giữ nguyên mã IT01–IT15 khi cập nhật bảng trên.

## Lệnh chạy

**Windows và HTTP component**. Chạy trong repo TV1/TV7. Bộ Python đã chạy lại và trả `Ran 2 tests`, `OK` (exit 0). Bộ Node và Edge sử dụng fixture QA local trong `tests/tv7/`, hiện được Git ignore.

```powershell
$chatQa = Join-Path $env:TEMP ('co3094-chat-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $chatQa | Out-Null
git archive --format=zip -o "$chatQa/backend.zip" 80a5f42
Expand-Archive -LiteralPath "$chatQa/backend.zip" -DestinationPath "$chatQa/backend"
$env:CO3094_BACKEND_SNAPSHOT = "$chatQa/backend"
python -B -m unittest discover -s tests/integration -v
node --test tests/tv7/test-api.cjs tests/integration/test_direct_contract.cjs
python -B -u tests/tv7/test_browser.py
```

**Mock UI**. Chạy `python preview_ui.py` rồi mở `http://localhost:8080/login.html?mock=1`.

### Kiểm thử tin nhắn riêng trên Linux

Xuất backend bằng `git archive 80a5f42 | tar -x -C "$backendDir"` với thư mục đích đã tạo. Sao chép working tree TV1/TV7 sang thư mục riêng trên VM để có cả `daemon/chat_proxy.py`, `static/js/api.js` và `tests/integration/check_live.py`.

| Cần biết | Đã xác minh từ code TV4–TV5 và `80a5f42` | Khi chạy trên VM |
| --- | --- | --- |
| IP | `config/proxy.conf` dùng `192.168.56.114`. Bảng route cũ trong `daemon/proxy.py` có `192.168.56.103` | Chạy `ip -br -4 addr` để lấy IPv4 thật của VM có thể truy cập từ máy test. Dùng IP đó cho `VM_IP` |
| Interface mạng | `HYBRID_CHAT_INTERFACE` được truyền cho hàm tìm IP của Peer. Hàm dùng `netifaces` để tra interface đã chọn hoặc interface mặc định khi có thư viện | Lấy tên interface ở cùng dòng với IP đã chọn và gán cho `VM_IFACE`. Nếu VM có cả NAT và host-only, chọn interface có IP dùng trong Proxy |
| TCP RST | Mỗi Peer gọi `setup_rst_block()` khi khởi động. Trên Linux hàm thêm rule chặn gói đặt lại kết nối đi ra từ port Peer bằng `iptables`. Điểm khởi động Tracker trên port 8001 chưa gọi hàm này | Backend cần quyền trên VM lab. Hàm dùng `check=False`, nên khởi động Peer chưa chứng minh rule đã được thêm. Sau khi đăng nhập, đối chiếu port trong log từng Peer với rule hiện có bằng `sudo iptables -S OUTPUT`. Nếu Tracker 8001 không bắt tay được, kiểm tra log và cấu hình RST của chính Tracker trên VM |

Mục tiêu lần đầu là ba Peer đăng ký, A gửi riêng tới B đúng một lần và C không nhận. Mẫu dùng Tracker 8001, Peer từ 9000 và Proxy 8080. Dừng các tiến trình test bằng Ctrl+C trong terminal tương ứng.

```sh
# Shell Tracker, tại thư mục backend đã xuất. Đặt VM_IP và VM_IFACE theo VM.
export HYBRID_CHAT_TRACKER_URL="http://$VM_IP:8001"
export HYBRID_CHAT_INTERFACE="$VM_IFACE"
sudo -E python3 -B -u -m hybrid_chat.tracker_api

# Shell Proxy, tại thư mục TV1/TV7. Đặt VM_IP theo VM.
sed "s/192\.0\.2\.10/$VM_IP/g" config/proxy.lab.example.conf > config/proxy.lab.conf
python3 -B start_proxy.py --server-ip 0.0.0.0 --server-port 8080 \
  --config config/proxy.lab.conf --chat-host "$VM_IP:8080" --peer-ip "$VM_IP"

# Shell kiểm thử, tại thư mục TV1/TV7. Đặt VM_IP theo VM.
python3 -B tests/integration/check_live.py --direct-only \
  "http://$VM_IP:8080" user1 user2 user3
```

Script hỏi mật khẩu ba tài khoản và lưu cookie riêng cho từng tài khoản. Nếu đạt, script in hai dòng `PASS` cho đăng nhập/đăng ký và gửi riêng, sau đó báo `NOT RUN` cho broadcast. Lưu log truyền A→B và ID tin nhắn đã che thông tin phiên. Khi TV3/TV5 hoàn thành xác minh thành viên kênh, chạy lại cùng lệnh và bỏ `--direct-only` để kiểm tra thêm broadcast.

## Việc còn lại

| Ưu tiên | Việc và tiêu chí | Owner |
| --- | --- | --- |
| P0 | Xác định VM lab và quyền truy cập. Kiểm tra IP/interface trên VM, rồi chạy bài direct với Proxy, Tracker và ba Peer. Ghi kết quả Tracker tự tạo Peer, IT06–IT07 và định tuyến theo phiên | TV1, TV4, TV5, TV7 |
| P0 | Chờ TV3/TV5 chốt cách lấy thành viên kênh. Đề xuất Tracker kiểm tra phiên và quyền tham gia của người gửi, Peer chỉ gửi tới danh sách đã xác minh. Proxy giữ 503 cho tới khi luồng này sẵn sàng. IT08 đạt khi B cùng kênh nhận đúng một lần, C ngoài kênh không nhận và `receivers_count = 1` | TV3, TV5, TV1 |
| P1 | Chốt canonical ACK hoặc nguồn history cho tin phía sender, cùng semantics logout/expiry và Peer offline | TV2, TV3, TV5, TV7 |
| P1 | Chạy browser live và IT11–IT12, chọn Receiver suite khớp nhánh nộp, cập nhật evidence và QA theo commit demo thực tế | TV1, TV4, TV7 |
