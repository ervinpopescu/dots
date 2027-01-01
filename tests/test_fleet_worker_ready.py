"""Tests for the fleet worker readiness report."""

from __future__ import annotations

import importlib.util
import json
import socket
import threading
from collections import namedtuple
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "nix/scripts/fleet-worker-ready.py"
spec = importlib.util.spec_from_file_location("fleet_worker_ready", SCRIPT)
assert spec and spec.loader
ready = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ready)


def test_invalid_http_answer_is_not_ok(monkeypatch) -> None:
    def answer(server: socket.socket) -> None:
        connection, _ = server.accept()
        with connection:
            connection.recv(1024)
            connection.sendall(b"garbage\r\n\r\n")

    monkeypatch.setattr(ready, "run", lambda *_: (0, "ActiveState=active\n", ""))
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(ready, "SERVICE_URL", f"http://127.0.0.1:{server.getsockname()[1]}/")
        threading.Thread(target=answer, args=(server,), daemon=True).start()
        result = ready.check_service("t3.service")
    assert not result["ok"]
    assert "garbage" in result["error"]


def test_failed_systemctl_is_not_active(monkeypatch) -> None:
    monkeypatch.setattr(ready, "run", lambda *_: (1, "ActiveState=active\n", "no bus"))
    result = ready.check_service("t3.service")
    assert not result["ok"]
    assert "active" not in result
    assert result["error"] == "systemctl exit 1: no bus"


def test_only_headless_chromium_gets_disabled_session_bus(monkeypatch, tmp_path) -> None:
    address = "unix:path=/run/user/1000/bus"
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", address)
    chromium = tmp_path / "chromium"
    chromium.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$DBUS_SESSION_BUS_ADDRESS" >> "$0.env"\n'
        'case "$1" in\n'
        '    --headless) echo "<body>ready</body>" ;;\n'
        '    --version) echo "Chromium 1" ;;\n'
        "esac\n"
    )
    chromium.chmod(0o755)
    manifest = {"tools": [{"name": "chromium", "path": str(chromium), "args": ["--version"]}]}

    assert ready.check_browser(manifest)["ok"]
    assert ready.check_tools(manifest)["ok"]
    assert chromium.with_suffix(".env").read_text().splitlines() == ["disabled:", address]


@pytest.mark.parametrize(("missing", "ok"), [(0, True), (1, False)])
def test_disk_limit_is_exact(monkeypatch, missing, ok) -> None:
    usage = namedtuple("usage", "free")
    monkeypatch.setattr(ready.shutil, "disk_usage", lambda _: usage(20 * ready.GIB - missing))
    assert ready.check_disk(20)["ok"] is ok


@pytest.mark.parametrize("flag", ["--max-io-pressure", "--min-disk-gib"])
@pytest.mark.parametrize("value", ["inf", "nan"])
def test_limits_must_be_finite(monkeypatch, flag, value) -> None:
    monkeypatch.setattr("sys.argv", ["worker-ready", "--manifest", "unused", flag, value])
    with pytest.raises(SystemExit) as error:
        ready.main()
    assert error.value.code == 2


@pytest.mark.parametrize(
    ("flags", "names", "code"),
    [
        ([], ["tools", "disk", "browser", "service"], 0),
        (["--max-io-pressure", "-1"], ["io", "tools", "disk", "browser", "service"], 1),
    ],
)
def test_io_check_needs_a_limit(monkeypatch, tmp_path, capsys, flags, names, code) -> None:
    for name in ("check_tools", "check_disk", "check_browser", "check_service"):
        monkeypatch.setattr(ready, name, lambda _: {"ok": True})
    monkeypatch.setattr(ready, "check_io", lambda limit: {"ok": limit >= 0})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"nixpkgsRev": "rev", "t3Unit": "t3", "tools": []}))
    monkeypatch.setattr(
        "sys.argv", ["worker-ready", "--manifest", str(manifest), "--json", *flags]
    )

    assert ready.main() == code
    report = json.loads(capsys.readouterr().out)
    assert report["schema"] == 1
    assert list(report["checks"]) == names
