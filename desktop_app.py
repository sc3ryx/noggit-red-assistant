"""Native desktop launcher: runs the local server and opens it in its own window
(Edge WebView2 on Windows) instead of a browser tab. Falls back to the default
browser if pywebview is missing."""

import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn

from app import app, open_browser

HOST = "127.0.0.1"
PORT = 8000
URL = f"http://{HOST}:{PORT}"


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((HOST, port)) == 0


def _start_server(port: int) -> None:
    config = uvicorn.Config(app, host=HOST, port=port, log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()


def _window_icon() -> str | None:
    icon = Path(__file__).resolve().parent / "assets" / "assistant.ico"
    return str(icon) if icon.is_file() else None


def _wait_ready(port: int, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _port_open(port):
            return True
        time.sleep(0.2)
    return False


def main() -> int:
    owned_server = False
    if _port_open(PORT):
        print(f"Assistant is already running at {URL} - opening a window for it.")
    else:
        print(f"Starting Noggit AI Studio at {URL} ...")
        _start_server(PORT)
        if not _wait_ready(PORT):
            print("Server did not start - check the console output above.")
            return 1
        owned_server = True
    try:
        import webview
    except ImportError:
        print("pywebview is not installed - falling back to the default browser (run 'uv sync' to get the desktop window).")
        open_browser()
        if owned_server:
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
        return 0
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.create_window(
        "Noggit AI Studio", URL, width=1440, height=920, min_size=(980, 640),
        maximized=True,
        text_select=True,
    )
    webview.start(private_mode=False, icon=_window_icon())
    return 0


if __name__ == "__main__":
    sys.exit(main())
