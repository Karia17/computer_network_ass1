"""
Script chạy thử nghiệm giao diện (UI Preview Server)
Mục đích: Phục vụ xem trước giao diện Web (HTML, CSS, JS) cho TV 6 / TV 7
Hỗ trợ cả URL có đuôi .html hoặc không có đuôi, và hỗ trợ giả lập POST API.
"""

import http.server
import socketserver
import os
import sys
import json

PORT = 8080
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

class UIPreviewHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def translate_path(self, path):
        # Tách query parameters và anchor
        clean_path = path.split('?')[0].split('#')[0].strip('/')
        
        # 1. Định tuyến linh hoạt cho trang Chat (dù người dùng gõ / hay /chat hay /chat.html)
        if clean_path in ('', 'chat', 'chat.html', 'www/chat.html'):
            return os.path.join(BASE_DIR, 'www', 'chat.html')
            
        # 2. Định tuyến cho trang Login (dù gõ /login hay /login.html)
        if clean_path in ('login', 'login.html', 'www/login.html'):
            return os.path.join(BASE_DIR, 'www', 'login.html')

        # 3. Định tuyến cho trang Index / Welcome
        if clean_path in ('index', 'index.html', 'www/index.html'):
            return os.path.join(BASE_DIR, 'www', 'index.html')

        # 4. Nếu client gọi /www/file.html
        if clean_path.startswith('www/'):
            return os.path.join(BASE_DIR, clean_path)

        # 5. Các đường dẫn khác (như /static/css/chat.css)
        return super().translate_path(path)

    def do_POST(self):
        """Giả lập phản hồi API cho các thao tác Login, Send Message để UI hoạt động mượt mà"""
        clean_path = self.path.split('?')[0].split('#')[0].strip('/')

        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length) if content_length > 0 else b'{}'
        
        try:
            data = json.loads(body.decode('utf-8'))
        except Exception:
            data = {}

        # 1. Giả lập API Đăng nhập
        if clean_path in ('login', 'login/', 'api/login'):
            username = data.get('username', 'User_Demo')
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Set-Cookie', 'session_id=demo_session_token_12345; Path=/; HttpOnly; SameSite=Lax')
            self.end_headers()
            resp = json.dumps({'status': 'ready', 'username': username, 'port': 9001, 'message': 'Đăng nhập thành công'})
            self.wfile.write(resp.encode('utf-8'))
            print(f"[UI Preview POST] Đăng nhập thành công cho user '{username}' (Đã cấp Cookie session_id)")
            return

        # 2. Giả lập API Gửi tin nhắn
        if clean_path in ('broadcast-peer', 'broadcast-peer/', 'send-peer', 'send-peer/'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            resp = json.dumps({'status': 'sent', 'message_id': 'msg_preview_' + str(os.getpid())})
            self.wfile.write(resp.encode('utf-8'))
            print(f"[UI Preview POST] Đã nhận tin nhắn gửi: {data.get('content', '')}")
            return

        # 3. Giả lập API Đăng xuất
        if clean_path in ('logout', 'logout/'):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Set-Cookie', 'session_id=; Path=/; Max-Age=0')
            self.end_headers()
            self.wfile.write(b'{"status": "logged_out"}')
            print("[UI Preview POST] Đã đăng xuất (Hủy Cookie)")
            return

        # Mặc định trả về 200 OK cho các POST khác
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"status": "ok"}')

    def log_message(self, format, *args):
        # In log truy cập ngắn gọn
        print(f"[UI Preview] {args[0]} - Mã phản hồi: {args[1]}")

if __name__ == "__main__":
    socketserver.TCPServer.allow_reuse_address = True
    try:
        with socketserver.TCPServer(("127.0.0.1", PORT), UIPreviewHandler) as httpd:
            print("=" * 65)
            print(f"🚀 SERVER XEM TRƯỚC GIAO DIỆN ĐANG CHẠY TẠI CỔNG {PORT}:")
            print(f"👉 Vào thẳng Chat:   http://127.0.0.1:{PORT}/")
            print(f"👉 Hoặc Chat URL:    http://127.0.0.1:{PORT}/chat.html")
            print(f"👉 Trang Đăng nhập:  http://127.0.0.1:{PORT}/login.html")
            print("=" * 65)
            print("Server hỗ trợ cả gõ /chat hoặc /login (không cần gõ đuôi .html)")
            print("Nhấn Ctrl + C để dừng server bất kỳ lúc nào.\n")
            httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n[UI Preview] Đã dừng server.")
        sys.exit(0)
    except OSError as e:
        print(f"Lỗi: Cổng {PORT} đang bận ({e}).")
