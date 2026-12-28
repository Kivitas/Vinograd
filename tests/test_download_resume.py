"""Resume, 416-complete, stale-partial and truncation handling in osm_fetch.download."""

import contextlib
import hashlib
import http.server
import io
import os
import sys
import tempfile
import threading
import unittest

ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import osm_fetch  # noqa: E402

PAYLOAD = b"\x00\x00OSMHeader" + bytes(range(256)) * 8192  # ~2 MB
STATE = {"truncate": False, "md5": True}


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.endswith(".md5"):
            if not STATE["md5"]:
                self.send_error(404)
                return
            body = (hashlib.md5(PAYLOAD, usedforsecurity=False).hexdigest() + "  m.pbf\n").encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        rng = self.headers.get("Range")
        start = 0
        if rng and rng.startswith("bytes="):
            start = int(rng[6:].split("-")[0])
            if start >= len(PAYLOAD):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(PAYLOAD)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(PAYLOAD) - 1}/{len(PAYLOAD)}")
        else:
            self.send_response(200)
        body = PAYLOAD[start:]
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body[: len(body) // 2] if STATE["truncate"] else body)


class TestResume(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.httpd.server_address[1]}/m.pbf"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["VINOGRAD_MAPS"] = self.tmp.name
        self.orig = osm_fetch._resolve
        osm_fetch._resolve = lambda key: self.url
        STATE.update(truncate=False, md5=True)
        self.part = osm_fetch.target_path("t") + ".part"
        self.final = osm_fetch.target_path("t")

    def tearDown(self):
        osm_fetch._resolve = self.orig
        os.environ.pop("VINOGRAD_MAPS", None)
        self.tmp.cleanup()

    def _dl(self):
        with contextlib.redirect_stderr(io.StringIO()):
            return osm_fetch.download("t", quiet=True)

    def _content_ok(self):
        with open(self.final, "rb") as fh:
            self.assertEqual(fh.read(), PAYLOAD)

    def test_resume_from_partial(self):
        with open(self.part, "wb") as fh:
            fh.write(PAYLOAD[:700000])
        self.assertEqual(self._dl(), 0)
        self._content_ok()
        self.assertFalse(os.path.exists(self.part))

    def test_complete_part_gets_416_and_is_finished(self):
        with open(self.part, "wb") as fh:
            fh.write(PAYLOAD)
        self.assertEqual(self._dl(), 0)
        self._content_ok()

    def test_stale_partial_restarts_from_zero(self):
        with open(self.part, "wb") as fh:
            fh.write(b"\x00\x00OSMHeader" + b"STALE" * 100000)  # different upstream version
        self.assertEqual(self._dl(), 0)
        self._content_ok()

    def test_truncated_stream_is_an_error_and_keeps_part(self):
        STATE["truncate"] = True
        self.assertEqual(self._dl(), 2)
        self.assertFalse(os.path.exists(self.final))
        self.assertTrue(os.path.exists(self.part))
        STATE["truncate"] = False
        self.assertEqual(self._dl(), 0)  # next try resumes and completes
        self._content_ok()

    def test_no_md5_sidecar_still_downloads(self):
        STATE["md5"] = False
        self.assertEqual(self._dl(), 0)
        self._content_ok()


if __name__ == "__main__":
    unittest.main()
