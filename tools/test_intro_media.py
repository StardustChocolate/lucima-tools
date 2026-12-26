"""Offline delivery of the login films through the same server as both WebViews."""

from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
import unittest

from backend.server import Handler, LocalHTTPServer


MEDIA = Path(__file__).resolve().parents[1] / "frontend/intro/media"
LAYOUTS = ("wide", "panel", "phone")


class IntroMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # No schedulers, account operations or external update checks.
        server = LocalHTTPServer(("127.0.0.1", 0), Handler)
        cls.address = server.server_address
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(worker.join)
        cls.addClassCleanup(server.shutdown)

    def fetch(self, name, byte_range=None):
        conn = HTTPConnection(*self.address, timeout=5)
        try:
            headers = {} if byte_range is None else {"Range": byte_range}
            conn.request("GET", "/static/intro/media/" + name, headers=headers)
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(int(response.headers["Content-Length"]), len(body))
            return response.status, response.headers, body
        finally:
            conn.close()

    def test_only_active_compositions_are_shipped(self):
        expected = {layout + suffix for layout in LAYOUTS
                    for suffix in ("-intro.mp4", "-hold.mp4", ".webp")}
        self.assertEqual({p.name for p in MEDIA.iterdir() if p.is_file()}, expected | {"field.webp"})

    def test_all_compositions_are_seekable(self):
        for layout in LAYOUTS:
            for section in ("intro", "hold"):
                name = f"{layout}-{section}.mp4"
                with self.subTest(name=name):
                    status, headers, data = self.fetch(name, "bytes=0-31")
                    self.assertEqual(status, 206)
                    self.assertEqual(headers["Content-Type"], "video/mp4")
                    self.assertEqual(headers["Accept-Ranges"], "bytes")
                    self.assertEqual(
                        headers["Content-Range"], f"bytes 0-31/{(MEDIA / name).stat().st_size}"
                    )
                    self.assertEqual(data[4:8], b"ftyp")
            self.assertEqual(self.fetch(layout + ".webp")[0], 200)

    def test_full_and_partial_media_reads(self):
        name = "wide-hold.mp4"
        original = (MEDIA / name).read_bytes()
        n = len(original)
        status, headers, data = self.fetch(name)
        self.assertEqual((status, headers["Content-Type"]), (200, "video/mp4"))
        self.assertEqual(data, original)
        for value, start, stop in (
            ("bytes=0-", 0, n),
            ("bytes=125-161", 125, 162),
            ("bytes=-8", n - 8, n),
            (f"bytes=90-{n + 2}", 90, n),
        ):
            with self.subTest(value=value):
                status, headers, data = self.fetch(name, value)
                self.assertEqual(status, 206)
                self.assertEqual(headers["Content-Range"], f"bytes {start}-{stop - 1}/{n}")
                self.assertEqual(data, original[start:stop])
        status, headers, data = self.fetch(name, f"bytes={n}-")
        self.assertEqual((status, headers["Content-Range"], data), (416, f"bytes */{n}", b""))
