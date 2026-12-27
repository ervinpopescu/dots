"""Tests for page-check.mjs. Run: python3 -m unittest -v

Argument checks always run. Browser checks serve a local HTTP fixture with one
good page and one page that triggers a 404 image and a script error, and skip
when Playwright or Chromium is unavailable.
"""

from __future__ import annotations

import base64
import functools
import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
SCRIPT = os.path.join(HERE, "page-check.mjs")

# Valid 1x1 transparent PNG
PIXEL_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

GOOD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>Good Page</title>
</head>
<body style="margin:0"><h1>Hello</h1><img src="/pixel.png" alt="ok" width="1" height="1"></body>
</html>
"""

BAD_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" href="data:,">
<title>Bad Page</title>
</head>
<body style="margin:0">
<h1>Broken</h1>
<img src="/missing.png" alt="bad">
<script>throw new Error("boom");</script>
</body>
</html>
"""


class _QuietHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/good":
            self._send(200, "text/html; charset=utf-8", GOOD_HTML.encode("utf-8"))
        elif self.path == "/bad":
            self._send(200, "text/html; charset=utf-8", BAD_HTML.encode("utf-8"))
        elif self.path == "/pixel.png":
            self._send(200, "image/png", PIXEL_PNG)
        else:
            self._send(404, "text/plain; charset=utf-8", b"not found")

    def _send(self, code: int, ctype: str, body: bytes):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        return


def _find_playwright_project() -> str | None:
    env_dir = os.environ.get("PAGE_CHECK_TEST_PROJECT")
    if env_dir:
        return env_dir
    for pkg in ("playwright", "@playwright/test"):
        if os.path.isdir(os.path.join(REPO_ROOT, "node_modules", pkg)):
            return REPO_ROOT
    return None


@unittest.skipUnless(shutil.which("node"), "node not installed")
class PageCheckTest(unittest.TestCase):
    def setUp(self):
        tmp_root = os.path.join(REPO_ROOT, "tmp")
        os.makedirs(tmp_root, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(dir=tmp_root)
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def run_script(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["node", SCRIPT, *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def _start_server(self):
        handler = functools.partial(_QuietHandler)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_argument_errors(self):
        cases = [
            (),
            ("http://127.0.0.1:1/", "--unknown"),
            ("not-a-url",),
            ("ftp://example.com/",),
            ("http://127.0.0.1:1/", "--resolve", "missing-equals"),
            ("http://127.0.0.1:1/", "--wait", "abc"),
            ("http://127.0.0.1:1/", "--project"),
        ]
        for args in cases:
            with self.subTest(args=args):
                res = self.run_script(*args)
                self.assertEqual(res.returncode, 2, res.stderr)
                self.assertIn("Usage:", res.stderr)

    def test_missing_playwright_reports_how_to_continue(self):
        res = self.run_script("http://127.0.0.1:1/", "--project", self.tmp)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn("Playwright not found", res.stderr)
        self.assertIn("--project", res.stderr)
        self.assertEqual(len(res.stderr.strip().splitlines()), 1)

    def test_good_and_bad_pages(self):
        project = _find_playwright_project()
        if not project:
            self.skipTest("Playwright not installed (set PAGE_CHECK_TEST_PROJECT)")

        extra = ["--project", project]
        chrome = os.environ.get("PAGE_CHECK_TEST_CHROME")
        if chrome:
            extra.extend(["--chrome", chrome])

        port = self._start_server()

        good = self.run_script(f"http://127.0.0.1:{port}/good", *extra)
        if "Chromium browser not found" in good.stderr or "Playwright not found" in good.stderr:
            self.skipTest(good.stderr.strip())

        self.assertEqual(good.returncode, 0, good.stderr + good.stdout)
        good_rows = [json.loads(line) for line in good.stdout.strip().splitlines()]
        self.assertEqual([r["viewport"] for r in good_rows], ["390x844", "1440x900"])
        for row in good_rows:
            self.assertEqual(row["title"], "Good Page")
            self.assertEqual(row["h1"], "Hello")
            self.assertEqual(row["imagesLoaded"], 1)
            self.assertEqual(row["imagesTotal"], 1)
            self.assertFalse(row["horizontalScroll"])
            self.assertEqual(row["consoleErrors"], [])
            self.assertEqual(row["pageErrors"], [])
            self.assertEqual(row["failedResponses"], [])

        bad = self.run_script(f"http://127.0.0.1:{port}/bad", *extra)
        self.assertEqual(bad.returncode, 1, bad.stderr + bad.stdout)
        bad_rows = [json.loads(line) for line in bad.stdout.strip().splitlines()]
        self.assertEqual([r["viewport"] for r in bad_rows], ["390x844", "1440x900"])
        for row in bad_rows:
            self.assertEqual(row["title"], "Bad Page")
            self.assertEqual(row["h1"], "Broken")
            self.assertEqual(row["imagesLoaded"], 0)
            self.assertEqual(row["imagesTotal"], 1)
            self.assertTrue(any("boom" in e for e in row["pageErrors"]), row)
            self.assertTrue(
                any(
                    r["status"] == 404 and r["url"].endswith("/missing.png")
                    for r in row["failedResponses"]
                ),
                row,
            )


if __name__ == "__main__":
    unittest.main()
