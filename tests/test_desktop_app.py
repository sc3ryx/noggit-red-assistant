import socket
import unittest
import threading
from pathlib import Path

import desktop_app


class WindowIconTest(unittest.TestCase):
    def test_icon_points_to_existing_asset(self):
        icon = desktop_app._window_icon()
        self.assertIsNotNone(icon)
        self.assertTrue(Path(icon).is_file())
        self.assertEqual(Path(icon).name, "assistant.ico")


class PortHelpersTest(unittest.TestCase):
    def test_port_open_reflects_listener_state(self):
        self.assertFalse(desktop_app._port_open(8931))
        server = socket.socket()
        self.addCleanup(server.close)
        server.bind(("127.0.0.1", 8931))
        server.listen(1)
        self.assertTrue(desktop_app._port_open(8931))

    def test_wait_ready_times_out_without_listener(self):
        self.assertFalse(desktop_app._wait_ready(8931, timeout=0.1))

    def test_wait_ready_returns_once_listener_appears(self):
        result = []

        def open_later():
            server = socket.socket()
            server.bind(("127.0.0.1", 8932))
            server.listen(1)
            result.append(server)

        timer = threading.Timer(0.3, open_later)
        timer.start()
        self.addCleanup(timer.cancel)
        self.assertTrue(desktop_app._wait_ready(8932, timeout=5.0))
        self.assertTrue(result)
        result[0].close()


class TextSelectTest(unittest.TestCase):
    def test_window_created_with_text_select(self):
        import inspect
        src = inspect.getsource(desktop_app.main)
        self.assertIn("text_select=True", src)
