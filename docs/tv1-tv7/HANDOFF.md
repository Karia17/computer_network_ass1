# Bàn giao TV1 và TV7

Cập nhật ngày 01/12/2026. TV1/TV7 được hợp nhất vào `feat/UI-and-Channel-Management` từ đầu nhánh UI `68db621` và bản bàn giao `9ecf23a` có các sửa đổi local.

## Báo cáo hợp nhất trên nhánh UI

Squash merge gộp code, cấu hình và tài liệu TV1/TV7 vào một commit trên nhánh UI. Bốn tệp kiểm thử tích hợp được giữ ở máy local. Phần chỉnh Receiver trước đó vẫn ở workspace bàn giao để rà riêng. Backend tích hợp sẵn trong nhánh UI vẫn là bản làm cơ sở cho lần chạy này.

| Hạng mục | Cách kiểm tra | Kết quả | Ý nghĩa |
| --- | --- | --- | --- |
| Proxy, Tracker và ba Peer | Windows, chạy HTTP thành phần với backend trên nhánh UI | 2/2 đạt, exit 0 | Định tuyến, cookie, hàng đợi và tương thích với backend chưa có logout |
| Tương thích backend mới | Chạy lại với backend tham chiếu `giang` tại `3082d68` | 2/2 đạt, exit 0 | Tracker mới xác nhận logout và cookie cũ bị từ chối |
| JavaScript | Node với phản hồi mô phỏng | 4/4 đạt, exit 0 | Địa chỉ đích, hai schema connect, logout và hủy request |
| QA Python | Compile và lint trên 25 tệp Python trong phạm vi commit UI | Compile 25/25, PEP 8 còn 671, PEP 257 còn 158 | Linter exit 1 do còn cảnh báo ở cây code hợp nhất |
| Raw TCP và broadcast | Cần VM Linux và xác nhận hợp đồng thành viên kênh | Raw TCP chưa chạy. Broadcast vẫn trả 503 | TV1/TV4/TV5/TV7 kiểm chứng delivery. TV3/TV5 chốt cách lấy thành viên |

Cây UI hiện có 16 tệp bytecode `.pyc` đã được theo dõi từ trước. Phần test bên dưới cần các tệp local từ workspace bàn giao hoặc worktree tích hợp hiện tại.

Phạm vi đối chiếu từ [PDF CO3094, mục 2.2–2.4 và 3.1](../../CO3094_assignment_streaprous.pdf), tài liệu phân công TV1–TV7, tài liệu ID/Class của TV7 và [Technical Context trên Notion](https://app.notion.com/p/424fdad73537810eac59f9647196b239). Hợp đồng DOM dùng HTML hiện tại. Ô `port-input` và nút `connect-peer-btn` vẫn được giữ ẩn. Login dùng mật khẩu, gửi riêng gọi connect trước khi gửi.

## Backend và tiến độ

- **TV4–TV5 đã thống nhất trên** [`test/tv4-tv5-connect` tại `4a66872`](https://github.com/Karia17/computer_network_ass1/commit/4a66872). Git xác nhận [`3794e5f`](https://github.com/Karia17/computer_network_ass1/commit/3794e5f) đã gộp nhánh này vào `giang`.
- **TV4 đã xác nhận truyền tin trực tiếp giữa các Peer (P2P) đạt.** Thông tin do người dùng chuyển lại. Commit, môi trường và kết quả chi tiết của lần chạy TV4 chưa được cung cấp.
- **Backend tham chiếu mới hơn** là [`giang` tại `3082d68`](https://github.com/Karia17/computer_network_ass1/commit/3082d68). Đã đối chiếu đầu nhánh qua GitHub. Bản [`80a5f42`](https://github.com/Karia17/computer_network_ass1/commit/80a5f42) tiếp tục dùng để kiểm tra tương thích. Chạy mỗi bản từ thư mục xuất bằng `git archive`.
- **Đối chiếu nhánh UI.** Đầu nhánh [`feat/UI-and-Channel-Management` tại `68db621`](https://github.com/Karia17/computer_network_ass1/commit/68db621) mới hơn theo thời gian. Kể từ commit chung `af96111`, nhánh UI bổ sung backend và tài liệu. Các thay đổi HTML/CSS/JavaScript của TV7 nằm trên nhánh bàn giao. Giữ các sửa đổi kiểm thử của lượt này ở local.
- **TV1 PARTIAL (mới đạt một phần).** Virtual host, round-robin (luân phiên upstream), chuyển tiếp HTTP/Basic Auth/cookie, MIME và định tuyến đúng Peer đã kiểm tra qua Proxy thật. Startup trên VM và truyền giữa Peer qua raw TCP còn chờ chạy.
- **TV7 PARTIAL (mới đạt một phần).** Edge đã chạy qua Proxy, Tracker và ba Peer với đăng nhập, danh sách Peer/kênh, polling (định kỳ lấy tin), đếm tin chưa đọc và đăng xuất. Gửi trực tiếp và broadcast ở giao diện có bằng chứng mô phỏng. Audit Python có số trước và sau bên dưới.

| Phạm vi đã rà | Phân loại | Kết quả |
| --- | --- | --- |
| `daemon/proxy.py`, `start_proxy.py`, hai cấu hình trong `config/` | KEEP (giữ) | Giữ điểm khởi động và cấu hình virtual host đã kiểm tra |
| `daemon/chat_proxy.py` | REFACTOR (đơn giản hóa) | Duyệt registry một lần, nối cookie và đăng xuất theo hợp đồng mới |
| `static/js/api.js`, `static/js/chat.js` | REFACTOR (đơn giản hóa) | Bỏ bộ danh sách Peer thứ hai, gom xử lý lỗi fetch/JSON vào một khối và chấp nhận hai kiểu phản hồi connect |
| `static/js/app.js`, HTML và CSS TV6 | KEEP (giữ) | Giữ luồng đăng nhập và hợp đồng DOM hiện tại |
| `preview_ui.py`, `ReceiveBufferManager` trong `flow_buffer.py` | CLEAN (chỉnh nhẹ) | Rút gọn preview và khởi tạo bộ đệm, giữ thuật toán nhận |
| Bốn tệp kiểm thử trong `tests/integration/` | CLEAN / ADD (chỉnh và thêm ca) | Giữ entry point, bổ sung kiểm tra hai hợp đồng API và ba phiên độc lập |

## API trên `80a5f42`

`HTTP` là VERIFIED (đã kiểm tra qua Proxy hoặc handler thật). `SOURCE` là hành vi đọc từ code. Các path dùng dấu `/` cuối.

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

### Khác biệt đã đối chiếu trên `3082d68`

| Route | Hợp đồng hiện tại | Bằng chứng |
| --- | --- | --- |
| `POST /login/` | Schema giữ nguyên. Tracker cần `HYBRID_CHAT_TRACKER_URL` là URL IPv4 với cổng 8001, kể cả khi Peer đã đăng ký | HTTP |
| `POST /logout/` | Cookie vào Tracker. HTTP 200 `{status:"success"}`, `Set-Cookie` có `Max-Age=0`. Cookie cũ bị từ chối với 401. Mốc cũ trả 404 | HTTP và Edge |
| `GET /verify-session/` | Nội bộ Tracker. Cookie hợp lệ → `{username,peer_id}`. Phiên sai → 401 | HTTP |
| `GET /messages/` | Peer xác minh cookie và chủ sở hữu qua `/verify-session/`, sau đó trả ảnh chụp hàng đợi. Sai phiên hoặc sai chủ sở hữu trả 401/403 | HTTP qua Proxy. Peer gọi Tracker bằng TCP trong bài kiểm thử thành phần |
| `POST /connect-peer/` | `{target_user}` → `{status:"connected",target_peer}`. Peer tự lấy registry từ Tracker bằng cookie. UI kiểm tra ID, tên, IP và cổng trước khi gửi | SOURCE và mô phỏng Node |
| `POST /send-peer/` | Endpoint đích lấy từ discovery. ACK dùng `msg_id` trên bản mới. Payload tin nhận dùng `message_id` | SOURCE và mô phỏng Node |
| `POST /broadcast-peer/` | `{channel,content}` → `{status:"broadcasted",receivers_count}` ở Peer. Dữ liệu thành viên đáng tin cậy cần TV3/TV5 xác nhận | SOURCE. Proxy trả 503 |
| `POST /submit-message/`, `POST /get-messages/` | Hai route history của Tracker chỉ có trên bản cũ | SOURCE |

Handler Peer có thể trả HTTP 200 với `{status:"error",message}`. UI đếm tin chưa đọc từ hàng đợi tin nhận. Người gửi có thông báo xác nhận dựa trên ACK. Nguồn bản tin đầy đủ để hiển thị phía người gửi còn chờ TV3/TV5.

**Kết nối TV1.** Một origin, một Tracker cho host chat. Proxy đối chiếu cookie với Tracker và kiểm tra Peer ID cùng endpoint trước khi gửi đến đúng tiến trình. `X-Chat-Peer-ID` giúp phát hiện giá trị định danh cũ trong tab. Cookie đến Peer đã được cấu hình để Peer xác minh lại phiên. Basic Auth đến Tracker. Round-robin áp dụng cho host có upstream dùng chung trạng thái. Phản hồi chat dùng `Cache-Control: no-store`.

## Kiểm thử và QA

Windows, Python 3.12.10, Node 26.13.1 và Edge. Hai bài HTTP chạy trên từng bản `80a5f42` và `3082d68`, đều đạt (exit 0). Bài chạy năm tiến trình dùng HTTP qua TCP để đăng ký ba Peer và gọi handler nhận để đưa tin vào hàng đợi của B. Với `3082d68`, riêng cuộc gọi xác minh từ Peer đến Tracker cũng dùng TCP trong bài kiểm thử.

Kiểm tra bổ sung bằng Edge chạy cùng năm tiến trình thật trên `3082d68`. Ba profile có cookie HttpOnly riêng. A/B tham gia cùng kênh, C thấy danh sách kênh rỗng. Cùng một ID đưa hai lần vào handler của B chỉ hiện một lần và có một chỉ báo chưa đọc. C không thấy tin đó. Đăng xuất A xóa cookie và dữ liệu định danh của tab, B vẫn hoạt động. Bài này kiểm tra từ trình duyệt đến handler HTTP. Windows trả `WinError 10013` khi mở raw socket và chưa có WSL. Chưa có VM lab đang chạy được xác nhận, nên bài qua raw TCP vẫn **NOT RUN (chưa chạy)**.

| Mã | Kết quả hiện tại |
| --- | --- |
| IT01–IT05 | PASS (đạt) REAL HTTP component cho login, sai Basic, phiên thiếu/sai, đăng ký và discovery. Tracker tự khởi động Peer và đăng ký qua raw TCP chưa chạy |
| IT06–IT07 | TV4 báo đã chạy P2P đạt. TV7 kiểm tra hợp đồng connect/send bằng mô phỏng và cách ly hàng đợi bằng HTTP thật. Tích hợp raw qua Proxy chưa chạy |
| IT08 | Join/list PASS (đạt) REAL HTTP. Broadcast theo thành viên kênh BLOCKED (chờ TV3/TV5), Proxy trả 503 |
| IT09–IT10 | Snapshot đúng Peer, polling, ID lặp và chỉ báo chưa đọc PASS (đạt) bằng Edge và handler HTTP thật. Delivery raw chưa chạy |
| IT11–IT12 | Chặn gửi trùng cùng tab và phục hồi UI PASS (đạt) MOCK. Gửi đồng thời và ngắt/kết nối lại nhiều Peer qua raw chưa chạy |
| IT13 | PASS (đạt) REAL Proxy. Sáu request qua hai upstream luân phiên, giữ method/path/query/body Unicode, auth, cookie và hai `Set-Cookie`. Host sai, upstream lỗi và timeout trả phản hồi |
| IT14–IT15 | UI bất biến và chuỗi HTML hiển thị dưới dạng chữ PASS (đạt) Edge. HTML/CSS/JS MIME PASS (đạt) REAL Proxy |

Node đạt 18 kiểm tra với dữ liệu giả (4 bài trong Git và 14 kiểm tra fixture local). Edge đạt 6 nhóm kiểm thử với preview/fixture và 1 kịch bản dùng handler HTTP thật. Cả hai exit 0.

Bộ Receiver ở `5c02376` đạt 36/36 (exit 0). Chạy nguyên bộ đó trên `tv7` trước và sau refactor đều đạt 17/36. 19 ca lỗi ở bước chuẩn bị vì fixture cũ dùng `raw.receive_buffers`. Bản hiện tại gắn Receiver vào `conn_struct.recv_mgr` tại `streaprous_socket/streaprous_raw_connection.py:419`.

Sau khi đổi cách nối fixture trong bản sao tạm, cùng bộ đạt 34/36 trên cả baseline lẫn bản sửa (exit 1). Hai ca cũ còn khác kỳ vọng tại `run_conn_recv`. Hàm lấy tham chiếu hàng đợi ở EOF và trả dữ liệu ngay khi đọc được, trước khi dùng hết các gói gửi lại trong fixture. Kiểm tra bổ sung constructor kiểu cũ/kiểu mới và ACK khi số thứ tự vượt 32 bit đều đạt trước và sau. Discovery từ gốc vẫn gặp bản sao skeleton local thiếu package `app`, nên dùng đích `tests/integration` cho bài tích hợp.

| QA Python | Compile | PEP 8 | PEP 257 |
| --- | ---: | ---: | ---: |
| Baseline `9ecf23a` | 25 | 568 | 147 |
| Working tree `feat/tv1-tv7-handoff` | 25 | 555 | 132 |
| Backend `3082d68`, đo riêng | 24 | 823 | 186 |

Đếm bằng `pycodestyle 2.15.0` mặc định và `pydocstyle 6.3.0 --convention=pep257`. Compile exit 0. Hai linter exit 1 vì còn cảnh báo, tập trung ở raw transport, HTTP adapter và backend. Ví dụ `daemon/httpadapter.py` còn 82 cảnh báo PEP 8. TV2 và TV4 có thể đo lại theo lệnh bên dưới.

## Lệnh chạy

**HTTP component và JavaScript trên Windows.** Chạy trong workspace có bộ test local để kiểm tra Proxy cùng bản backend hiện tại. Kết quả mong đợi là hai bài Python và bốn bài Node đạt (exit 0). Đổi mốc archive thành `80a5f42` để kiểm tra tương thích.

```powershell
$chatQa = Join-Path $env:TEMP ('co3094-chat-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $chatQa | Out-Null
git archive --format=zip -o "$chatQa/backend.zip" 3082d68
Expand-Archive -LiteralPath "$chatQa/backend.zip" -DestinationPath "$chatQa/backend"
$env:CO3094_BACKEND_SNAPSHOT = "$chatQa/backend"
python -B -m unittest discover -s tests/integration -v
node --test tests/integration/test_direct_contract.cjs
```

**Fixture local.** Nếu repo có `tests/tv7/` và `static/js/mock-api.js`, chạy `node --test tests/tv7/test-api.cjs` và `python -B -u tests/tv7/test_browser.py`. Edge cần Playwright. Kết quả mong đợi là 14 kiểm tra Node và 6 nhóm Edge đạt. Chạy `python preview_ui.py` và mở `http://localhost:8080/login.html?mock=1` để xem thử giao diện.

**QA Python.** Đo các tệp Python đang được Git theo dõi. Mốc hiện tại báo 555 cảnh báo PEP 8 và 132 cảnh báo PEP 257, exit 1 của hai linter.

```powershell
$chatPythonFiles = @(git ls-files -- '*.py')
python -B -m pycodestyle @chatPythonFiles
python -B -m pydocstyle --convention=pep257 @chatPythonFiles
```

### Kiểm thử tin nhắn riêng trên Linux

Xuất backend bằng `git archive 3082d68 | tar -x -C "$backendDir"` với thư mục đích đã tạo. Sao chép working tree của nhánh UI cùng script kiểm thử local sang thư mục riêng trên VM để có cả `daemon/chat_proxy.py`, `static/js/api.js` và `tests/integration/check_live.py`.

| Cần biết | Cấu hình hoặc hành vi trong code | Khi chạy trên VM |
| --- | --- | --- |
| IP | `config/proxy.lab.example.conf` dùng `192.0.2.10` làm địa chỉ mẫu | Chạy `ip -br -4 addr` để lấy IPv4 thật của VM có thể truy cập từ máy test. Dùng IP đó cho `VM_IP` |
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
| P0 | `tracker_api.py:279` chỉ công bố Peer online. `peer_api.py:647` lọc theo `channels` nếu có, nên có thể gửi ra ngoài kênh khi dữ liệu đó vắng mặt. Đề xuất Tracker xác minh quyền và cung cấp danh sách thành viên cho Peer. IT08 đạt khi B nhận đúng một lần, C ngoài kênh không nhận và `receivers_count = 1` | TV3, TV5, TV1 |
| P1 | Chốt ACK chứa bản tin đầy đủ hoặc nguồn lịch sử phía người gửi. Xác nhận chính sách hết hạn phiên và trạng thái Peer mất kết nối | TV2, TV3, TV5, TV7 |
| P1 | Sau bài gửi riêng qua raw TCP, chạy Edge cùng backend raw và IT11–IT12. Với Receiver, dùng fixture `conn_struct.recv_mgr` và đối chiếu hai kỳ vọng cũ của `run_conn_recv` với nhánh nộp | TV1, TV4, TV7 |
| P2 | Rà cảnh báo còn lại ở `daemon/httpadapter.py`, `streaprous_socket/streaprous_raw_connection.py` và các module chung, dùng đúng cấu hình lint ở trên | TV2, TV4, TV7 |
