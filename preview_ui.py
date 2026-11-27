"""
Script chạy thử nghiệm giao diện (UI Preview Server)
Mục đích: Phục vụ file tĩnh (HTML, CSS, JS) cho TV 6 / TV 7 xem thử giao diện
mà không cần quyền raw socket Linux của backend.
"""

import http.server
import socketserver
import os
import sys

PORT = 8080
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

class UIPreviewHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def translate_path(self, path):
        # Tách query parameters nếu có
        clean_path = path.split('?')[0].split('#')[0].lstrip('/')
        
        # Mặc định khi vào trang chủ -> mở thẳng chat.html để xem UI
        if clean_path == '':
            clean_path = 'chat.html'
        
        # Nếu truy cập các file trong www/
        if clean_path in ('index.html', 'chat.html', 'login.html', 'form.html'):
            return os.path.join(BASE_DIR, 'www', clean_path)
            
        # Các đường dẫn khác (như /static/css/chat.css) giữ nguyên theo thư mục gốc
        return super().translate_path(path)

    def log_message(self, format, *args):
        # In log truy cập ngắn gọn
        print(f"[UI Preview] {args[0]} - Mã phản hồi: {args[1]}")

if __name__ == "__main__":
    # Cho phép tái sử dụng cổng ngay khi tắt
    socketserver.TCPServer.allow_reuse_address = True
    try:
        with socketserver.TCPServer(("127.0.0.1", PORT), UIPreviewHandler) as httpd:
            print("=" * 65)
            print(f"🚀 SERVER XEM TRƯỚC GIAO DIỆN ĐANG CHẠY TẠI CỔNG {PORT}:")
            print(f"👉 Trang Chat P2P:   http://127.0.0.1:{PORT}/chat.html")
            print(f"👉 Trang Đăng nhập:  http://127.0.0.1:{PORT}/login.html")
            print(f"👉 Trang Giới thiệu: http://127.0.0.1:{PORT}/index.html")
            print("=" * 65)
            print("Nhấn Ctrl + C để dừng server bất kỳ lúc nào.\n")
            # poll_interval=0.5 giúp Windows bắt phím Ctrl+C ngay lập tức
            httpd.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        print("\n[UI Preview] Đã dừng server.")
        sys.exit(0)
    except OSError as e:
        print(f"Lỗi: Cổng {PORT} đang bận hoặc không thể mở ({e}). Bạn hãy thử đổi cổng khác.")
