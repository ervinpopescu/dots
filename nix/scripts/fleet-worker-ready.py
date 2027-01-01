"""Report if this host can run fleet worker jobs. Changes no configuration.

The browser check uses a temporary profile and removes it. Exit codes:
0 ready, 1 not ready, 2 usage error.
"""

import argparse
import http.client
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

SERVICE_URL = "http://127.0.0.1:3773/"
GIB = 1024**3


def run(argv, timeout, *, env=None):
    """Run argv in its own process group; kill the whole group on timeout."""
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd="/",
        env=env,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    return proc.returncode, out, err


def check_tools(manifest):
    versions, failed = {}, []
    for tool in manifest["tools"]:
        try:
            code, out, err = run([tool["path"], *tool["args"]], 15)
            lines = (out or err).strip().splitlines()
            # Some tools print a title line before the version.
            versions[tool["name"]] = next(
                (line for line in lines if any(c.isdigit() for c in line)), None
            )
            if code != 0 or versions[tool["name"]] is None:
                failed.append(tool["name"])
        except (OSError, subprocess.TimeoutExpired):
            versions[tool["name"]] = None
            failed.append(tool["name"])
    return {"ok": not failed, "failed": failed, "versions": versions}


def check_disk(min_gib):
    free = {
        path: shutil.disk_usage(path).free
        for path in (os.path.expanduser("~"), "/nix/store", "/tmp")
    }
    # /tmp can be a small tmpfs, so it is reported but has no threshold.
    ok = all(size >= min_gib * GIB for path, size in free.items() if path != "/tmp")
    free_gib = {path: round(size / GIB, 1) for path, size in free.items()}
    return {"ok": ok, "minFreeGib": min_gib, "freeGib": free_gib}


def check_io(max_pressure):
    """On slow disks, a heavy job must wait while they are busy."""
    with open("/proc/pressure/io", encoding="ascii") as handle:
        fields = dict(f.split("=") for f in handle.readline().split()[1:])
    avg60 = float(fields["avg60"])
    return {"ok": avg60 <= max_pressure, "avg60": avg60, "maxAvg60": max_pressure}


def check_browser(manifest):
    chromium = next(t["path"] for t in manifest["tools"] if t["name"] == "chromium")
    page = "data:text/html,<body><script>document.body.textContent='rea'+'dy'</script>"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(
        prefix="worker-ready-", ignore_cleanup_errors=True
    ) as profile:
        argv = [
            chromium,
            "--headless",
            "--disable-gpu",
            "--no-first-run",
            f"--user-data-dir={profile}",
            "--dump-dom",
            page,
        ]
        try:
            # Keep headless Chromium from activating desktop services.
            code, out, err = run(
                argv, 45, env=os.environ | {"DBUS_SESSION_BUS_ADDRESS": "disabled:"}
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"ok": False, "path": chromium, "error": type(exc).__name__}
    ok = code == 0 and "<body>ready</body>" in out
    result = {
        "ok": ok,
        "path": chromium,
        "launchMs": round((time.monotonic() - started) * 1000),
    }
    if not ok:
        result["error"] = f"exit {code}: {err.strip()[-300:]}"
    return result


def check_service(unit):
    keys = "ActiveState,SubState,UnitFileState,MainPID,NRestarts"
    env_dir = f"/run/user/{os.getuid()}"
    os.environ.setdefault("XDG_RUNTIME_DIR", env_dir)
    result = {"ok": False, "unit": unit, "url": SERVICE_URL, "http": None}
    try:
        code, out, err = run(["systemctl", "--user", "show", unit, "-p", keys], 10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {**result, "error": type(exc).__name__}
    if code != 0:
        return {**result, "error": f"systemctl exit {code}: {err.strip()[-300:]}"}
    props = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    result.update(
        active=props.get("ActiveState"),
        sub=props.get("SubState"),
        enabled=props.get("UnitFileState"),
        mainPid=int(props.get("MainPID") or 0),
        restarts=int(props.get("NRestarts") or 0),
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(SERVICE_URL, timeout=5) as response:
            result["http"] = response.status
    except (OSError, http.client.HTTPException) as exc:
        result["error"] = str(exc) or type(exc).__name__
    result["ok"] = result["active"] == "active" and result["http"] == 200
    return result


def finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(text)
    return value


def main():
    parser = argparse.ArgumentParser(prog="worker-ready", description=__doc__)
    parser.add_argument("--manifest", required=True, help=argparse.SUPPRESS)
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    parser.add_argument("--min-disk-gib", type=finite, default=20, metavar="N")
    parser.add_argument("--max-io-pressure", type=finite, metavar="N")
    args = parser.parse_args()
    with open(args.manifest, encoding="utf-8") as handle:
        manifest = json.load(handle)

    checks = {}
    if args.max_io_pressure is not None:
        checks["io"] = check_io(args.max_io_pressure)
    checks |= {
        "tools": check_tools(manifest),
        "disk": check_disk(args.min_disk_gib),
        "browser": check_browser(manifest),
        "service": check_service(manifest["t3Unit"]),
    }
    ready = all(check["ok"] for check in checks.values())
    if args.json:
        report = {
            "schema": 1,
            "host": os.uname().nodename,
            "checkedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "nixpkgsRev": manifest["nixpkgsRev"],
            "ready": ready,
            "checks": checks,
        }
        print(json.dumps(report, separators=(",", ":")))
    else:
        for name, check in checks.items():
            detail = {k: v for k, v in check.items() if k != "ok"}
            print(f"{'ok  ' if check['ok'] else 'FAIL'} {name}: {json.dumps(detail)}")
        print("READY" if ready else "NOT READY")
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
