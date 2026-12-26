"""Tests for check_no_mistakes_version.sh. Run: python3 -m unittest -v

Each test puts fake `no-mistakes` and `curl` executables first on PATH; the
fake curl serves canned GitHub API responses per URL and logs every URL.
"""

import json
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, "..", "..", "..", ".."))
SCRIPT = os.path.join(HERE, "check_no_mistakes_version.sh")
API = "https://api.github.com/repos/kunchenguid/no-mistakes"

FAKE_CURL = """#!/usr/bin/env python3
import os, sys

args = sys.argv[1:]
fail = False
write_out = ""
url = ""
i = 0
while i < len(args):
    arg = args[i]
    if arg in ("-w", "--write-out"):
        write_out = args[i + 1]
        i += 2
    elif arg.startswith("--write-out="):
        write_out = arg.split("=", 1)[1]
        i += 1
    elif arg == "--max-time":
        i += 2
    elif arg.startswith("--"):
        if arg == "--fail":
            fail = True
        i += 1
    elif arg.startswith("-") and arg != "-":
        if "f" in arg[1:]:
            fail = True
        if "w" in arg[1:]:
            rest = arg.split("w", 1)[1]
            if rest:
                write_out = rest
                i += 1
            else:
                write_out = args[i + 1]
                i += 2
            continue
        i += 1
    else:
        url = arg
        i += 1

root = os.environ["FAKE_GH_DIR"]
with open(os.path.join(root, "urls.log"), "a", encoding="utf-8") as log:
    log.write(url + "\\n")
responses = {}
with open(os.path.join(root, "responses.tsv"), encoding="utf-8") as table:
    for line in table:
        name, status, path = line.rstrip("\\n").split("\\t", 2)
        responses[name] = (int(status), path)
entry = responses.get(url) or responses.get("*")
if entry is None:
    if write_out:
        sys.stdout.write(
            write_out.replace("\\\\n", "\\n").replace("%{http_code}", "000")
        )
    sys.stderr.write("curl: (7) Failed to connect to api.github.com port 443\\n")
    sys.exit(7)
status, path = entry
if fail and status >= 400:
    if write_out:
        sys.stdout.write(
            write_out.replace("\\\\n", "\\n").replace("%{http_code}", f"{status:03d}")
        )
    sys.stderr.write(f"curl: (22) The requested URL returned error: {status}\\n")
    sys.exit(22)
with open(path, encoding="utf-8") as body:
    sys.stdout.write(body.read())
if write_out:
    sys.stdout.write(
        write_out.replace("\\\\n", "\\n").replace("%{http_code}", f"{status:03d}")
    )
"""


def release(tag, prerelease=False):
    return {"tag_name": tag, "prerelease": prerelease, "draft": False}


def prereleases(count, minor_start):
    return [release(f"v1.{minor_start + i}.0", True) for i in range(count)]


class VersionCheckTest(unittest.TestCase):
    def setUp(self):
        tmp_root = os.path.join(REPO_ROOT, "tmp")
        os.makedirs(tmp_root, exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(dir=tmp_root)
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bin)
        self.write_exec("curl", FAKE_CURL)
        self.responses = {}
        self.seq = 0

    def write_exec(self, name, text):
        path = os.path.join(self.bin, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(path, 0o755)

    def serve(self, url, payload, status=200):
        self.seq += 1
        path = os.path.join(self.tmp.name, f"resp{self.seq}.body")
        with open(path, "w", encoding="utf-8") as handle:
            if isinstance(payload, str):
                handle.write(payload)
            else:
                json.dump(payload, handle)
        self.responses[url] = (status, path)

    def page_url(self, page):
        return f"{API}/releases?per_page=100&page={page}"

    def check(self, version_output, max_behind="3"):
        self.write_exec("no-mistakes", f"#!/bin/sh\nprintf '%s\\n' '{version_output}'\n")
        with open(os.path.join(self.tmp.name, "responses.tsv"), "w", encoding="utf-8") as table:
            table.writelines(
                f"{url}\t{status}\t{path}\n" for url, (status, path) in self.responses.items()
            )
        env = dict(
            os.environ,
            PATH=self.bin + os.pathsep + os.environ.get("PATH", ""),
            FAKE_GH_DIR=self.tmp.name,
        )
        proc = subprocess.run(
            ["bash", SCRIPT, max_behind],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        log = os.path.join(self.tmp.name, "urls.log")
        urls = []
        if os.path.exists(log):
            with open(log, encoding="utf-8") as handle:
                urls = handle.read().split()
        return proc.returncode, proc.stdout + proc.stderr, urls

    def test_pages_past_prereleases_to_count_stable_releases(self):
        self.serve(f"{API}/releases/latest", release("v1.84.0"))
        self.serve(self.page_url(1), prereleases(100, 85))
        self.serve(
            self.page_url(2),
            [release(t) for t in ("v1.84.0", "v1.83.0", "v1.82.0", "v1.81.0")]
            + [release("v1.80.0")]
            + prereleases(95, 300),
        )
        code, out, urls = self.check("no-mistakes version v1.81.0 (abc) 2026")
        self.assertEqual(code, 0, out)
        self.assertIn("3 stable releases behind latest stable v1.84.0", out)
        self.assertEqual(urls, [f"{API}/releases/latest", self.page_url(1), self.page_url(2)])

        code, out, _ = self.check("no-mistakes version v1.80.0")
        self.assertEqual(code, 1, out)
        self.assertIn("is 4 stable releases behind v1.84.0", out)

    def test_prerelease_install_is_older_than_its_stable_release(self):
        self.serve(f"{API}/releases/latest", release("v1.86.0"))
        self.serve(
            self.page_url(1),
            [release("v1.87.0-rc.1", True), release("v1.86.0"), release("v1.85.0")],
        )
        code, out, _ = self.check("no-mistakes version v1.86.0-rc.1", "0")
        self.assertEqual(code, 1, out)
        self.assertIn("is 1 stable releases behind v1.86.0", out)
        code, out, _ = self.check("no-mistakes version v1.85.1-dev", "1")
        self.assertEqual(code, 0, out)

    def test_install_at_or_above_latest_stable_needs_no_paging(self):
        self.serve(f"{API}/releases/latest", release("v1.84.0"))
        code, out, urls = self.check("no-mistakes version v1.90.0-rc.1 (abc)")
        self.assertEqual(code, 0, out)
        self.assertEqual(urls, [f"{API}/releases/latest"])

    def test_stops_early_once_too_far_behind(self):
        self.serve(f"{API}/releases/latest", release("v1.84.0"))
        self.serve(
            self.page_url(1),
            [release(f"v1.{m}.0") for m in range(84, 79, -1)] + prereleases(95, 300),
        )
        code, out, urls = self.check("no-mistakes version v1.0.0")
        self.assertEqual(code, 1, out)
        self.assertIn("at least 5 stable releases behind", out)
        self.assertEqual(urls, [f"{API}/releases/latest", self.page_url(1)])

    def test_end_of_list_places_an_install_older_than_every_release(self):
        self.serve(f"{API}/releases/latest", release("v1.2.0"))
        self.serve(self.page_url(1), [release("v1.2.0"), release("v1.1.0")])
        code, out, _ = self.check("no-mistakes version v1.0.0")
        self.assertEqual(code, 0, out)
        self.assertIn("2 stable releases behind", out)

    def test_unplaceable_after_page_cap_cannot_verify(self):
        self.serve(f"{API}/releases/latest", release("v1.84.0"))
        self.serve("*", prereleases(100, 85))
        code, out, urls = self.check("no-mistakes version v1.83.0")
        self.assertEqual(code, 3, out)
        self.assertIn("Could not place v1.83.0 among the newest 1000 releases", out)
        self.assertEqual(urls[-1], self.page_url(10))
        self.assertEqual(len(urls), 11)

    def test_unparseable_version_cannot_verify(self):
        for output in ("garbage output", ""):
            code, out, urls = self.check(output)
            self.assertEqual(code, 3, (output, out))
            self.assertIn("Could not parse", out)
            self.assertEqual(urls, [])

    def test_api_errors_cannot_verify(self):
        code, out, _ = self.check("no-mistakes version v1.0.0")
        self.assertEqual(code, 3, out)
        self.assertIn("Could not reach the GitHub releases API", out)

        self.serve(
            f"{API}/releases/latest",
            {"message": "API rate limit exceeded"},
            status=403,
        )
        code, out, _ = self.check("no-mistakes version v1.0.0")
        self.assertEqual(code, 3, out)
        self.assertIn("GitHub API error: API rate limit exceeded", out)

        self.serve(f"{API}/releases/latest", release("v1.84.0"))
        self.serve(
            self.page_url(1),
            {"message": "You have exceeded a secondary rate limit"},
            status=429,
        )
        code, out, _ = self.check("no-mistakes version v1.80.0")
        self.assertEqual(code, 3, out)
        self.assertIn("GitHub API error: You have exceeded a secondary rate limit", out)

        self.serve(f"{API}/releases/latest", "<html>Bad Gateway</html>", status=502)
        code, out, _ = self.check("no-mistakes version v1.0.0")
        self.assertEqual(code, 3, out)
        self.assertIn("GitHub API error: HTTP 502", out)


if __name__ == "__main__":
    unittest.main()
