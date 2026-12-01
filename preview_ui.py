"""Serve the TV6 UI locally, with an explicit TV7 mock via ?mock=1."""

from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PORT = 8080
BASE_DIR = Path(__file__).resolve().parent
PAGES = {
    "": "chat.html",
    "chat": "chat.html",
    "chat.html": "chat.html",
    "www/chat.html": "chat.html",
    "login": "login.html",
    "login.html": "login.html",
    "www/login.html": "login.html",
    "index": "index.html",
    "index.html": "index.html",
}
MOCK_SCRIPTS = (
    "<script>window.TV7_USE_MOCK = true;</script>\n"
    '  <script defer src="/static/js/mock-api.js"></script>\n  '
)
MOCK_NOTICES = {
    "login.html": "Mock API preview. Use any username and the password demo.",
    "chat.html": "Mock API preview. No real P2P traffic.",
}
APP_SCRIPT = '<script defer src="/static/js/app.js">'


class UIPreviewHandler(SimpleHTTPRequestHandler):
    """Serve the static pages and inject mock scripts on explicit request."""

    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
    }

    def __init__(self, *args, **kwargs):
        """Serve assets from the repository regardless of the working path."""
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def translate_path(self, path):
        """Resolve the preview page aliases before serving other files."""
        page = PAGES.get(urlsplit(path).path.strip("/"))
        if page:
            return str(BASE_DIR / "www" / page)
        return super().translate_path(path)

    def send_head(self):
        """Inject the mock only for the chat pages requested with mock=1."""
        url = urlsplit(self.path)
        page = PAGES.get(url.path.strip("/"))
        mock_requested = parse_qs(url.query).get("mock") == ["1"]
        if page not in MOCK_NOTICES or not mock_requested:
            return super().send_head()

        html = (BASE_DIR / "www" / page).read_text(encoding="utf-8")
        html = html.replace(APP_SCRIPT, MOCK_SCRIPTS + APP_SCRIPT)
        html = html.replace(
            '<p id="mock-mode" class="mock-mode" hidden></p>',
            '<p id="mock-mode" class="mock-mode">'
            f'{MOCK_NOTICES[page]}</p>',
        )
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        return BytesIO(data)

    def do_POST(self):
        """Reject API requests because preview only serves static files."""
        self.send_error(404, "Preview only. Use /login.html?mock=1.")


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", PORT), UIPreviewHandler) as httpd:
        print(f"TV7 mock preview http://localhost:{PORT}/login.html?mock=1")
        httpd.serve_forever()
