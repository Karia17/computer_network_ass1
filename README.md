# StreapRous - Stream-based Webapp Routing for Course CO3093/CO3094

Webapp Routing Framework with streaming-based socket HTTP server for HCMC University of Technology Course CO3093/CO3094.

## Chạy Hybrid Chat trên một VM Linux

Ví dụ dùng một Tracker ở cổng `8000`, ba Peer ở `9001`–`9003` và một Proxy
ở `8080`. Chạy các lệnh từ thư mục repository. Dùng Python 3.12,
`iptables` và quyền `sudo` cho Tracker và Peer vì hai dịch vụ này dùng raw
socket. Proxy dùng TCP thông thường và chạy bằng tài khoản thường.

### 1. Cấu hình địa chỉ

Dùng `ip -br -4 addr` để tìm IPv4 và tên interface của VM. Đặt `VM_IP` và
`IFACE` theo các giá trị đó trong mỗi terminal. Dùng IPv4 của interface mà
trình duyệt truy cập được.

- Trong `config/peer.conf`, đặt `[tracker]` → `url` thành
  `http://<VM_IP>:8000`. Dùng ba mục Peer có ba tài khoản demo khác nhau.
  Đặt cùng IP của VM và lần lượt dùng các cổng `9001`, `9002`, `9003`.
  Mỗi cặp IP và cổng phải khớp đúng một mục Peer.
- Tạo `config/proxy.lab.conf` từ `config/proxy.lab.example.conf` và thay
  `192.0.2.10` bằng IPv4 của VM ở cả hai dòng. Virtual host
  `<VM_IP>:8080` có một upstream là Tracker ở `<VM_IP>:8000`.

### 2. Khởi động Tracker, Peer và Proxy

Khởi động Tracker trước. Kỳ vọng log báo đang lắng nghe ở cổng `8000`.

```sh
sudo python3 -B start_sampleapp.py --server-ip "$VM_IP" --server-port 8000
```

Trong ba terminal khác, chạy một lệnh cho mỗi Peer. Chờ cả ba tiến trình báo
`Tracker registration succeeded`.

```sh
sudo python3 -B start_backend.py --server-ip "$VM_IP" --server-port 9001 --interface "$IFACE"
sudo python3 -B start_backend.py --server-ip "$VM_IP" --server-port 9002 --interface "$IFACE"
sudo python3 -B start_backend.py --server-ip "$VM_IP" --server-port 9003 --interface "$IFACE"
```

Trong terminal cuối, chỉ định địa chỉ và cổng lắng nghe của Proxy. Giá trị mặc
định là `127.0.0.1:8080`. Dùng IPv4 của VM như lệnh dưới đây để trình duyệt
truy cập được qua mạng. Nếu đặt `--server-ip 0.0.0.0` để lắng nghe trên mọi
interface, vẫn dùng địa chỉ trình duyệt truy cập trong `--chat-host`. Nếu
triển khai trên nhiều máy, thêm một cờ `--peer-ip` cho mỗi IPv4 Peer khác.

```sh
python3 -B start_proxy.py --server-ip "$VM_IP" --server-port 8080 \
  --config config/proxy.lab.conf --chat-host "$VM_IP:8080" --peer-ip "$VM_IP"
```

### 3. Kiểm tra chat

Mở `http://<VM_IP>:8080/login.html` trong ba profile trình duyệt riêng và
đăng nhập A, B, C bằng các tài khoản đã cấu hình.

- Cho A và B vào cùng kênh, giữ C ở ngoài. Gửi từ A trước khi A kết nối trực
  tiếp với B. Kỳ vọng B nhận đúng một tin và C không nhận.
- Gửi riêng từ A tới B. Kỳ vọng B nhận đúng một tin và C không nhận.
- Cho A thiết lập liên hệ trực tiếp với cả B và C. Chọn **Broadcast (Global)**
  ở tab A và gửi tin. Kỳ vọng giao diện báo hai Peer xác nhận. Chọn
  **Broadcast (Global)** ở B và C để kiểm tra mỗi Peer nhận một tin.

Dừng Proxy, các Peer và Tracker bằng `Ctrl+C` trong đúng terminal. Trên VM
lab, hoàn nguyên các rule `iptables` mà lần chạy đã tạo theo quy trình của nhóm.

## License

See [LICENSE](LICENSE) — educational use only for CO3093/CO3094.
