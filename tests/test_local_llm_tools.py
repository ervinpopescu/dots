"""Unit tests for local Apple Silicon LLM/image helper scripts."""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
GEN_IMAGE = REPO_ROOT / "bin" / "executable_gen-image"


def _make_stub(path: Path, body: str) -> None:
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _setup_env(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    model_dir = tmp_path / "flux2-model"
    model_dir.mkdir()
    log = tmp_path / "calls.log"

    _make_stub(stub_bin / "llm", f'printf "llm:%s\\n" "$*" >> "{log}"')
    for tool in ("mflux-generate-flux2", "mflux-generate-flux2-edit"):
        _make_stub(
            stub_bin / tool,
            f'printf "{tool}:offline=%s:%s\\n" "${{HF_HUB_OFFLINE:-}}" "$*" >> "{log}"\n'
            "ob='{' cb='}'\n"
            'for arg in "$@"; do\n'
            '  case "$arg" in\n'
            "    --output=*)\n"
            '      out_path="${arg#--output=}"\n'
            '      out_path="${out_path//"$ob$ob"/$ob}"\n'
            '      out_path="${out_path//"$cb$cb"/$cb}"\n'
            '      : > "$out_path"\n'
            "      ;;\n"
            "  esac\n"
            "done",
        )

    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["GEN_IMAGE_MODEL"] = str(model_dir)
    env["PATH"] = f"{stub_bin}:/usr/bin:/bin"
    return env, model_dir, log


def test_gen_image_releases_llm_and_runs_offline(tmp_path: Path) -> None:
    env, model_dir, log = _setup_env(tmp_path)
    out = tmp_path / "sub" / "out.png"

    res = subprocess.run(
        [
            str(GEN_IMAGE),
            "-W",
            "512",
            "-H",
            "512",
            "--seed",
            "7",
            "-o",
            str(out),
            "a red fox",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert out.parent.is_dir()
    lines = log.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "llm:off"
    assert lines[1].startswith("mflux-generate-flux2:offline=1:")
    assert f"--model {model_dir}" in lines[1]
    assert "--base-model flux2-klein-4b" in lines[1]
    assert "--width 512 --height 512 --steps 4" in lines[1]
    assert "--seed 7" in lines[1]


def test_gen_image_edit_mode_and_keep_llm(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)
    src = tmp_path / "in.png"
    src.write_bytes(b"png")

    res = subprocess.run(
        [str(GEN_IMAGE), "--keep-llm", "--edit", str(src), "make it dusk"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert lines[0].startswith("mflux-generate-flux2-edit:offline=1:")
    assert f"--image-paths {src}" in lines[0]


def test_gen_image_requires_llm_unless_keep_llm(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)
    (tmp_path / "bin" / "llm").unlink()

    res = subprocess.run(
        [str(GEN_IMAGE), "a fox"], env=env, capture_output=True, text=True, check=False
    )

    assert res.returncode != 0
    assert "llm helper not found" in res.stderr
    assert not log.exists()


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("-W", "511"),
        ("-H", "0"),
        ("-s", "0"),
        ("-s", "abc"),
        ("--seed", "abc"),
        ("--seed", "-1"),
    ],
)
def test_gen_image_rejects_invalid_size_before_releasing_llm(
    tmp_path: Path, flag: str, value: str
) -> None:
    env, _, log = _setup_env(tmp_path)
    out = tmp_path / "newdir" / "out.png"

    res = subprocess.run(
        [str(GEN_IMAGE), flag, value, "-o", str(out), "a fox"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 2
    assert not log.exists()
    assert not out.parent.exists()


def test_gen_image_passes_dash_prefixed_prompt_as_option_value(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)

    res = subprocess.run(
        [str(GEN_IMAGE), "--", "-portrait in ink"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert "--prompt=-portrait in ink" in log.read_text(encoding="utf-8")


def test_gen_image_rejects_existing_output_before_releasing_llm(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)
    out = tmp_path / "existing.png"
    out.write_bytes(b"old")

    res = subprocess.run(
        [str(GEN_IMAGE), "-o", str(out), "a fox"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 2
    assert "output path already exists" in res.stderr
    assert not log.exists()


def test_gen_image_rejects_dangling_symlink_before_releasing_llm(
    tmp_path: Path,
) -> None:
    env, _, log = _setup_env(tmp_path)
    out = tmp_path / "dangling.png"
    out.symlink_to(tmp_path / "missing-target.png")

    res = subprocess.run(
        [str(GEN_IMAGE), "-o", str(out), "a fox"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 2
    assert "output path already exists" in res.stderr
    assert not log.exists()


def test_gen_image_escapes_braces_in_output_for_mflux(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)
    out = tmp_path / "image-{seed}.png"

    res = subprocess.run(
        [str(GEN_IMAGE), "-o", str(out), "a fox"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert f"--output={tmp_path / 'image-{{seed}}.png'}" in log.read_text(encoding="utf-8")


def test_gen_image_accepts_dash_prefixed_output_path(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)

    res = subprocess.run(
        [str(GEN_IMAGE), "-o", "-draft.png", "a fox"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert "--output=-draft.png" in log.read_text(encoding="utf-8")


def test_gen_image_rejects_missing_prompt_and_flag_value(tmp_path: Path) -> None:
    env, _, _ = _setup_env(tmp_path)

    for argv in ([str(GEN_IMAGE)], [str(GEN_IMAGE), "-o"]):
        res = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        assert res.returncode == 2


def test_gen_image_rejects_missing_edit_before_releasing_llm(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)

    res = subprocess.run(
        [str(GEN_IMAGE), "--edit", str(tmp_path / "missing.png"), "edit it"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 2
    assert not log.exists()


def test_gen_image_prefixes_dash_leading_edit_path(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)
    src = tmp_path / "-draft.png"
    src.write_bytes(b"png")

    res = subprocess.run(
        [str(GEN_IMAGE), "--edit", "-draft.png", "edit it"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert "--image-paths ./-draft.png" in log.read_text(encoding="utf-8")


def test_gen_image_stops_when_llm_release_fails(tmp_path: Path) -> None:
    env, _, log = _setup_env(tmp_path)
    _make_stub(tmp_path / "bin" / "llm", "exit 1")

    res = subprocess.run(
        [str(GEN_IMAGE), "a red fox"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert not log.exists()


def test_gen_image_fails_when_mflux_exits_zero_without_creating_output(
    tmp_path: Path,
) -> None:
    env, _, _ = _setup_env(tmp_path)
    _make_stub(tmp_path / "bin" / "mflux-generate-flux2", "exit 0")
    out = tmp_path / "missing.png"

    res = subprocess.run(
        [str(GEN_IMAGE), "--keep-llm", "-o", str(out), "a red fox"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "exited 0 without creating" in res.stderr
    assert not out.exists()


def _write_serve_record(home: Path, port: str, payload: dict[str, object]) -> None:
    runtime_dir = home / "Library/Application Support/Splash/runtime"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    (runtime_dir / f"serve-{port}.json").write_text(json.dumps(payload), encoding="utf-8")


def _setup_llm(tmp_path: Path, curl_body: str) -> tuple[dict[str, str], Path]:
    stub_bin = tmp_path / "bin"
    stub_bin.mkdir()
    log = tmp_path / "curl.log"
    args_log = tmp_path / "curl_args.log"
    launchctl_log = tmp_path / "launchctl.log"
    launchctl_list_log = tmp_path / "launchctl_list.log"
    launchctl_state = tmp_path / "launchctl_list.state"
    launchctl_polls = tmp_path / "launchctl_polls.state"
    curl_wrapper = (
        f'printf "%s\\n" "$*" >> "{args_log}"\n'
        'if [[ "${1:-}" != "-q" || "${2:-}" != "--noproxy" || "${3:-}" != "*" ]]; then\n'
        '  echo "missing -q --noproxy * in curl call: $*" >&2\n'
        "  exit 99\n"
        "fi\n"
        "shift 3\n" + curl_body.replace("LOGFILE", str(log))
    )
    _make_stub(stub_bin / "curl", curl_wrapper)
    _make_stub(
        stub_bin / "launchctl",
        (
            'if [[ "${1:-}" == "list" ]]; then\n'
            f'  printf "list\\n" >> "{launchctl_list_log}"\n'
            '  rc="${LAUNCHCTL_RC:-0}"\n'
            f'  if [[ -f "{launchctl_state}" && -n "${{LAUNCHCTL_POLLS_BEFORE_STOP:-}}" ]]; then\n'
            f'    polls=$(cat "{launchctl_polls}")\n'
            "    if ((polls < LAUNCHCTL_POLLS_BEFORE_STOP)); then\n"
            f'      printf "%s\\n" "$((polls + 1))" > "{launchctl_polls}"\n'
            '      printf "%s" "${LAUNCHCTL_LIST:-}"\n'
            f'    else cat "{launchctl_state}"; fi\n'
            f'  elif [[ -f "{launchctl_state}" ]]; then cat "{launchctl_state}"; else printf "%s" "${{LAUNCHCTL_LIST:-}}"; fi\n'
            '  exit "$rc"\n'
            "fi\n"
            f'printf "%s\\n" "$*" >> "{launchctl_log}"\n'
            'if [[ "${1:-}" == "kill" ]]; then\n'
            f'  if [[ -n "${{LAUNCHCTL_POLLS_BEFORE_STOP:-}}" ]]; then printf 0 > "{launchctl_polls}"; fi\n'
            '  if [[ -n "${LAUNCHCTL_LIST_AFTER_KILL+x}" ]]; then\n'
            f'    printf "%s" "$LAUNCHCTL_LIST_AFTER_KILL" > "{launchctl_state}"\n'
            "  fi\n"
            '  exit "${LAUNCHCTL_KILL_RC:-0}"\n'
            "fi\n"
        ),
    )
    _make_stub(stub_bin / "sleep", "exit 0")
    _make_stub(stub_bin / "memory_pressure", 'echo "System-wide memory free percentage: 50%"')
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    env["PATH"] = f"{stub_bin}:/usr/bin:/bin"
    env["CURL_8081"] = "200"
    env["CURL_8082"] = "200"
    return env, log


def test_llm_status_reads_instance_model(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */status ]]; then printf \'{"instance":{"model":"local/custom-model"},"weights":{"released":false,"restoring":false}}\\n200\'; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "custom-model: loaded" in res.stdout
    assert "== llama-server router (:8080) ==\nno models loaded\n" in res.stdout
    args_lines = (tmp_path / "curl_args.log").read_text(encoding="utf-8").splitlines()
    assert args_lines and all(
        line.startswith("-q --noproxy * --connect-timeout 2 ") for line in args_lines
    )


def test_llm_status_rejects_empty_json_objects(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */status ]]; then printf \'{}\\n200\'; elif [[ "$url" == */models ]]; then printf \'{}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== splash qwen4 (:8081) ==\nunreachable\n" in res.stdout
    assert "== splash qwen36 (:8082) ==\nunreachable\n" in res.stdout
    assert "loaded" not in res.stdout
    assert "== llama-server router (:8080) ==\nrouter unreachable\n" in res.stdout


def test_llm_status_distinguishes_starting_stopped_and_unreachable(
    tmp_path: Path,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == *:8081/status ]]; then exit 7; elif [[ "$url" == *:8082/status ]]; then exit "${CURL_8082_RC:-28}"; elif [[ "$url" == */models ]]; then exit 7; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n5678\t0\tlocal.llama-server.router\n"

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== splash qwen4 (:8081) ==\nstarting\n" in res.stdout
    assert "== splash qwen36 (:8082) ==\nunreachable\n" in res.stdout
    assert "== llama-server router (:8080) ==\nrouter starting\n" in res.stdout

    env["CURL_8082_RC"] = "7"
    env["LAUNCHCTL_LIST"] = (
        "-\t0\tlocal.splash.qwen4\n-\t0\tlocal.splash.qwen36\n-\t0\tlocal.llama-server.router\n"
    )
    res2 = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res2.returncode == 0
    assert "== splash qwen4 (:8081) ==\nstopped\n" in res2.stdout
    assert "== splash qwen36 (:8082) ==\nstopped\n" in res2.stdout
    assert "== llama-server router (:8080) ==\nrouter stopped\n" in res2.stdout

    env["LAUNCHCTL_RC"] = "1"
    res3 = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res3.returncode == 0
    assert "== splash qwen4 (:8081) ==\nunreachable\n" in res3.stdout
    assert "== splash qwen36 (:8082) ==\nunreachable\n" in res3.stdout
    assert "== llama-server router (:8080) ==\nrouter unreachable\n" in res3.stdout


def test_llm_status_prefers_restoring_over_released(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == *:8081/status ]]; then printf \'{"weights":{"released":true,"restoring":true},"instance":{"model":"local/qwen4-35b-a3b"}}\\n200\'; elif [[ "$url" == *:8082/status ]]; then printf \'{"weights":{"released":true,"restoring":false}}\\n200\'; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "qwen4-35b-a3b: restoring" in res.stdout
    assert "qwen4-35b-a3b: released" not in res.stdout
    assert "qwen3.6-35b-a3b: released" in res.stdout


def test_llm_status_marks_stale_transport(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == *:8081/status ]]; then printf \'{"weights":{"released":false,"restoring":false},"instance":{"model":"local/qwen4-35b-a3b"},"transport":{"status_stale":true}}\\n200\'; elif [[ "$url" == *:8082/status ]]; then printf \'{"weights":{"released":true,"restoring":false},"transport":{"status_stale":false}}\\n200\'; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "qwen4-35b-a3b: loaded (stale)" in res.stdout
    assert "qwen3.6-35b-a3b: released\n" in res.stdout


def test_llm_status_reports_unreachable_on_http_500_json(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */status ]]; then printf \'{"weights":{"released":false,"restoring":false}}\\n500\'; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n500\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== splash qwen4 (:8081) ==\nunreachable\n" in res.stdout
    assert "== splash qwen36 (:8082) ==\nunreachable\n" in res.stdout
    assert "== llama-server router (:8080) ==\nrouter unreachable\n" in res.stdout


def test_llm_status_reports_unreachable_on_wrong_splash_field_types(
    tmp_path: Path,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */status ]]; then printf \'{"weights":{"released":"true","restoring":false}}\\n200\'; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== splash qwen4 (:8081) ==\nunreachable\n" in res.stdout


def test_llm_status_reports_router_unreachable_on_timeout_and_malformed_item(
    tmp_path: Path,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */status ]]; then printf \'{"weights":{"released":true,"restoring":false}}\\n200\'; elif [[ "$url" == */models ]]; then exit 28; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== llama-server router (:8080) ==\nrouter unreachable\n" in res.stdout

    err_dir = tmp_path / "malformed"
    err_dir.mkdir()
    env2, _ = _setup_llm(
        err_dir,
        'url="${@: -1}"; if [[ "$url" == */status ]]; then printf \'{"weights":{"released":true,"restoring":false}}\\n200\'; elif [[ "$url" == */models ]]; then printf \'{"data":[{"id":"gemma","status":{"value":123}}]}\\n200\'; fi',
    )

    res2 = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env2,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res2.returncode == 0
    assert "== llama-server router (:8080) ==\nrouter unreachable\n" in res2.stdout


def test_llm_off_accepts_200_and_server_down(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then code="$CURL_8081"; [[ "$url" == *:8082/* ]] && code="$CURL_8082"; if [[ "$code" == "refused" ]]; then exit 7; fi; printf "%s" "$code"; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["CURL_8082"] = "refused"

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "all models unloaded/released" in res.stdout


def test_llm_off_accepts_refused_router(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models ]]; then exit 7; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "all models unloaded/released" in res.stdout


@pytest.mark.parametrize(
    ("port", "label", "launchctl_list", "launchctl_rc", "expected_err"),
    [
        (
            "8081",
            "local.splash.qwen4",
            "1234\t0\tlocal.splash.qwen4\n",
            "0",
            "local.splash.qwen4 is starting up",
        ),
        (
            "8081",
            "local.splash.qwen4",
            "",
            "1",
            "failed to verify local.splash.qwen4 state via launchctl",
        ),
        (
            "8082",
            "local.splash.qwen36",
            "2345\t0\tlocal.splash.qwen36\n",
            "0",
            "local.splash.qwen36 is starting up",
        ),
        (
            "8082",
            "local.splash.qwen36",
            "",
            "1",
            "failed to verify local.splash.qwen36 state via launchctl",
        ),
    ],
)
def test_llm_off_fails_closed_on_splash_warmup_race(
    tmp_path: Path,
    port: str,
    label: str,
    launchctl_list: str,
    launchctl_rc: str,
    expected_err: str,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        f'url="${{@: -1}}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:{port}/* ]] && exit 7; printf 200; elif [[ "$url" == */models ]]; then printf \'{{"data":[]}}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = launchctl_list
    env["LAUNCHCTL_RC"] = launchctl_rc

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert expected_err in res.stderr
    assert "all models unloaded/released" not in res.stdout
    assert not (tmp_path / "launchctl.log").exists()


def test_llm_off_fails_closed_when_ready_splash_rejects_release(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && exit 7; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": "ready"})

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "local.splash.qwen4 is starting up" in res.stderr
    assert not (tmp_path / "launchctl.log").exists()


@pytest.mark.parametrize("phase", ["starting", "loading", "warming"])
def test_llm_status_reports_starting_on_splash_connect_timeout_with_serve_record(
    tmp_path: Path, phase: str
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == *:8081/status ]]; then exit 28; elif [[ "$url" == *:8082/status ]]; then exit 7; elif [[ "$url" == */models ]]; then exit 7; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": phase})

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== splash qwen4 (:8081) ==\nstarting\n" in res.stdout


@pytest.mark.parametrize(
    "payload",
    [
        {"pid": 1234, "phase": "ready"},
        {"pid": 1234, "phase": "recovering"},
        {"pid": 1234, "phase": "failed"},
        {"pid": 9999, "phase": "loading"},
        {"pid": True, "phase": "loading"},
        None,
    ],
)
def test_llm_status_reports_unreachable_on_timeout_when_serve_record_not_starting(
    tmp_path: Path, payload: dict[str, object] | None
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == *:8081/status ]]; then exit 28; elif [[ "$url" == *:8082/status ]]; then exit 7; elif [[ "$url" == */models ]]; then exit 7; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    if payload is not None:
        _write_serve_record(tmp_path, "8081", payload)

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "status"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "== splash qwen4 (:8081) ==\nunreachable\n" in res.stdout


def test_llm_qwen36_fails_closed_when_qwen4_is_starting(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && { printf 000; exit 28; }; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": "loading"})

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "qwen36"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "local.splash.qwen4 is starting up" in res.stderr
    assert not (tmp_path / "launchctl.log").exists()
    args_log = tmp_path / "curl_args.log"
    assert ":8082/ready" not in args_log.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("curl_rc", "phase", "after_kill"),
    [
        (28, "starting", "-\t0\tlocal.splash.qwen4\n"),
        (28, "loading", "-\t0\tlocal.splash.qwen4\n"),
        (28, "warming", ""),
        (7, "starting", "-\t0\tlocal.splash.qwen4\n"),
    ],
)
def test_llm_off_stops_starting_splash_agent(
    tmp_path: Path, curl_rc: int, phase: str | None, after_kill: str
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        f'url="${{@: -1}}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && {{ printf 000; exit {curl_rc}; }}; printf 200; elif [[ "$url" == */models ]]; then printf \'{{"data":[]}}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    env["LAUNCHCTL_LIST_AFTER_KILL"] = after_kill
    if phase is not None:
        _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": phase})

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert "all models unloaded/released" in res.stdout
    calls = (tmp_path / "launchctl.log").read_text(encoding="utf-8").splitlines()
    assert calls == [f"kill SIGTERM gui/{os.getuid()}/local.splash.qwen4"]


def test_llm_off_fails_when_starting_splash_stays_up_after_sigterm(
    tmp_path: Path,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && { printf 000; exit 28; }; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    env["LAUNCHCTL_LIST_AFTER_KILL"] = env["LAUNCHCTL_LIST"]
    _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": "loading"})

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert (
        "local.splash.qwen4 did not stop after SIGTERM (still running as pid 1234)" in res.stderr
    )
    assert "all models unloaded/released" not in res.stdout


def test_llm_off_stops_starting_splash_after_delayed_exit(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && { printf 000; exit 28; }; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    env["LAUNCHCTL_LIST_AFTER_KILL"] = "-\t0\tlocal.splash.qwen4\n"
    env["LAUNCHCTL_POLLS_BEFORE_STOP"] = "2"
    _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": "loading"})

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0, res.stderr
    assert "all models unloaded/released" in res.stdout
    assert len((tmp_path / "launchctl_list.log").read_text(encoding="utf-8").splitlines()) >= 4


@pytest.mark.parametrize(
    "payload",
    [
        {"pid": 1234, "phase": "ready"},
        {"pid": 1234, "phase": "recovering"},
        {"pid": 1234, "phase": "failed"},
        {"pid": 9999, "phase": "loading"},
        None,
    ],
)
def test_llm_off_does_not_kill_splash_on_timeout_when_not_starting(
    tmp_path: Path, payload: dict[str, object] | None
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && { printf 000; exit 28; }; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    if payload is not None:
        _write_serve_record(tmp_path, "8081", payload)

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "curl exit 28" in res.stderr
    assert not (tmp_path / "launchctl.log").exists()


def test_llm_off_handles_kill_failure_race_when_starting_splash_exits_or_stays_up(
    tmp_path: Path,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && { printf 000; exit 28; }; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    env["LAUNCHCTL_KILL_RC"] = "3"
    env["LAUNCHCTL_LIST_AFTER_KILL"] = "-\t0\tlocal.splash.qwen4\n"
    _write_serve_record(tmp_path, "8081", {"pid": 1234, "phase": "loading"})

    ok = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    assert "all models unloaded/released" in ok.stdout

    still_up_dir = tmp_path / "still_up"
    still_up_dir.mkdir()
    env2, _ = _setup_llm(
        still_up_dir,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && { printf 000; exit 28; }; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env2["LAUNCHCTL_LIST"] = "1234\t0\tlocal.splash.qwen4\n"
    env2["LAUNCHCTL_KILL_RC"] = "1"
    _write_serve_record(still_up_dir, "8081", {"pid": 1234, "phase": "loading"})

    bad = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env2,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "failed to stop starting local.splash.qwen4 via launchctl" in bad.stderr


def test_llm_off_allows_loaded_non_keepalive_agents_when_refused(
    tmp_path: Path,
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then exit 7; elif [[ "$url" == */models ]]; then exit 7; fi',
    )
    env["LAUNCHCTL_LIST"] = (
        "-\t0\tlocal.splash.qwen4\n-\t0\tlocal.splash.qwen36\n-\t0\tlocal.llama-server.router\n"
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "all models unloaded/released" in res.stdout


def test_llm_off_fails_closed_on_router_warmup_race(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models ]]; then exit 7; fi',
    )
    env["LAUNCHCTL_LIST"] = "5678\t0\tlocal.llama-server.router\n"

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "local.llama-server.router is starting up" in res.stderr
    assert "all models unloaded/released" not in res.stdout


def test_llm_off_fails_on_splash_timeout(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then [[ "$url" == *:8081/* ]] && exit 28; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "curl exit 28" in res.stderr
    assert "all models unloaded/released" not in res.stdout


def test_llm_off_fails_when_splash_is_busy(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then code="$CURL_8081"; [[ "$url" == *:8082/* ]] && code="$CURL_8082"; printf "%s" "$code"; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\\n200\'; fi',
    )
    env["CURL_8081"] = "409"

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "busy serving a request" in res.stderr
    assert "all models unloaded/released" not in res.stdout


def test_llm_qwen4_aborts_when_router_unload_fails(tmp_path: Path) -> None:
    env, log = _setup_llm(
        tmp_path,
        'for arg; do [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/unload* ]]; then exit 22; elif [[ "$url" == */models ]]; then printf \'{"data":[{"id":"gemma4-26b-heretic","status":{"value":"loaded"}}]}\\n200\'; fi; printf "%s\\n" "$url" >> LOGFILE',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "qwen4"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "failed to unload router model" in res.stderr
    assert ":8081/ready" not in log.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("models_stub", "unload_stub"),
    [
        ("printf '{}\\n200'", "printf 200"),
        ('printf \'{"data":[{"id":"m","status":"loaded"}]}\\n200\'', "printf 200"),
        (
            'printf \'{"data":[{"id":"","status":{"value":"loaded"}}]}\\n200\'',
            "printf 200",
        ),
        (
            'printf \'{"data":[{"id":"   ","status":{"value":"loaded"}}]}\\n200\'',
            "printf 200",
        ),
        ("printf '\\n200'", "printf 200"),
        ("exit 28", "printf 200"),
        ("printf 'redirect\\n302'", "printf 200"),
        (
            'printf \'{"data":[{"id":"gemma4-26b-heretic","status":{"value":"loaded"}}]}\\n200\'',
            "printf 302",
        ),
        (
            'printf \'{"data":[{"id":"m","status":{"value":"loading"}}]}\\n200\'',
            "printf 200",
        ),
        (
            'printf \'{"data":[{"id":"m","status":{"value":" loaded "}}]}\\n200\'',
            "printf 200",
        ),
        (
            'printf \'{"data":[{"id":"m","status":{"value":"unknown"}}]}\\n200\'',
            "printf 200",
        ),
        (
            'printf \'{"data":[{"id":"m","status":{"value":""}}]}\\n200\'',
            "printf 200",
        ),
        (
            'printf \'{"data":[{"id":"m","status":{"value":"   "}}]}\\n200\'',
            "printf 200",
        ),
    ],
)
def test_llm_qwen36_aborts_on_router_unload_failures_without_starting(
    tmp_path: Path, models_stub: str, unload_stub: str
) -> None:
    env, log = _setup_llm(
        tmp_path,
        f'for arg; do [[ "$arg" == http* ]] && url="$arg"; done; printf "%s\\n" "$url" >> LOGFILE; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/unload* ]]; then {unload_stub}; elif [[ "$url" == */models ]]; then {models_stub}; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "qwen36"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "ready" not in res.stdout
    logged = log.read_text(encoding="utf-8")
    assert ":8082/ready" not in logged
    assert ":8082/v1/chat/completions" not in logged


@pytest.mark.parametrize("state", ["loading", " loaded ", "unknown", "", "   "])
def test_llm_off_fails_closed_on_router_non_allowlisted_states(
    tmp_path: Path, state: str
) -> None:
    env, _ = _setup_llm(
        tmp_path,
        f'url="${{@: -1}}"; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models ]]; then printf \'{{"data":[{{"id":"m","status":{{"value":"{state}"}}}}]}}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "all models unloaded/released" not in res.stdout


def test_llm_off_skips_unloaded_router_model(tmp_path: Path) -> None:
    env, log = _setup_llm(
        tmp_path,
        'url="${@: -1}"; printf "%s\\n" "$url" >> LOGFILE; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[{"id":"m","status":{"value":"unloaded"}}]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "all models unloaded/released" in res.stdout
    assert "/models/unload" not in log.read_text(encoding="utf-8")


def test_llm_off_unloads_sleeping_router_model(tmp_path: Path) -> None:
    env, log = _setup_llm(
        tmp_path,
        'prev=""; body=""; for arg; do [[ "$prev" == "-d" ]] && body="$arg"; prev="$arg"; [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/unload* ]]; then printf "%s\\t%s\\n" "$url" "$body" >> LOGFILE; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[{"id":"gemma4-26b-heretic","status":{"value":"sleeping"}}]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert "all models unloaded/released" in res.stdout
    assert log.read_text(encoding="utf-8").splitlines() == [
        'http://127.0.0.1:8080/models/unload?wait=1\t{"model": "gemma4-26b-heretic"}'
    ]


def test_llm_off_unloads_router_model_id_with_spaces_without_splitting(
    tmp_path: Path,
) -> None:
    env, log = _setup_llm(
        tmp_path,
        'prev=""; body=""; for arg; do [[ "$prev" == "-d" ]] && body="$arg"; prev="$arg"; [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/unload* ]]; then printf "%s\\n" "$body" >> LOGFILE; printf 200; elif [[ "$url" == */models ]]; then printf \'{"data":[{"id":"gemma 4 26b","status":{"value":"loaded"}}]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode == 0
    assert log.read_text(encoding="utf-8").splitlines() == ['{"model": "gemma 4 26b"}']


def test_llm_gemma_rejects_non_200_load_response(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'for arg; do [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/load ]]; then printf "redirect\\n302"; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "gemma"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "HTTP 302" in res.stderr


def test_llm_gemma_empty_200_succeeds_and_curl_error_with_200_fails(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'for arg; do [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/load ]]; then printf "\\n200"; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\'; fi',
    )

    ok = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "gemma"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr

    err_dir = tmp_path / "err"
    err_dir.mkdir()
    env2, _ = _setup_llm(
        err_dir,
        'for arg; do [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/load ]]; then printf "\\n200"; exit 18; elif [[ "$url" == */models ]]; then printf \'{"data":[]}\'; fi',
    )
    bad = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "gemma"],
        env=env2,
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad.returncode != 0
    assert "curl exit 18" in bad.stderr


def test_llm_off_fails_when_router_unload_fails(tmp_path: Path) -> None:
    env, _ = _setup_llm(
        tmp_path,
        'for arg; do [[ "$arg" == http* ]] && url="$arg"; done; if [[ "$url" == */memory/release ]]; then printf 200; elif [[ "$url" == */models/unload* ]]; then exit 22; elif [[ "$url" == */models ]]; then printf \'{"data":[{"id":"gemma4-26b-heretic","status":{"value":"loaded"}}]}\\n200\'; fi',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "off"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "failed to unload router model" in res.stderr
    assert "all models unloaded/released" not in res.stdout


def test_llm_qwen36_aborts_on_busy_qwen4_without_bootstrapping(tmp_path: Path) -> None:
    env, log = _setup_llm(
        tmp_path,
        'url="${@: -1}"; if [[ "$url" == */memory/release ]]; then printf 409; fi; printf "%s\\n" "$*" >> LOGFILE',
    )

    res = subprocess.run(
        [str(REPO_ROOT / "bin/executable_llm"), "qwen36"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )

    assert res.returncode != 0
    assert "busy serving a request" in res.stderr
    assert log.read_text(encoding="utf-8").count("memory/release") == 1
    assert ":8082/ready" not in log.read_text(encoding="utf-8")
