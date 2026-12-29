"""Tests for dot_agents/skills/session-audit/scripts/scan_sessions.py."""

from __future__ import annotations

import gzip
import json
import lzma
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = (
    REPO_ROOT / "dot_agents" / "skills" / "session-audit" / "scripts" / "scan_sessions.py"
)

# Spawned processes on macOS must also be able to import the scanner.
sys.path.insert(0, str(SCRIPT_PATH.parent))
import scan_sessions  # noqa: E402


def test_parse_timestamp_formats_and_edge_cases() -> None:
    iso, ts = scan_sessions.parse_timestamp("2026-12-15T10:00:00Z")
    assert iso == "2026-12-15T10:00:00Z"
    assert ts == pytest.approx(1797328800.0)

    # Millisecond numeric epoch converts to seconds.
    iso_ms, ts_ms = scan_sessions.parse_timestamp(1797328800000)
    assert iso_ms == "2026-12-15T10:00:00Z"
    assert ts_ms == pytest.approx(1797328800.0)

    assert scan_sessions.parse_timestamp(True) is None
    assert scan_sessions.parse_timestamp(False) is None
    assert scan_sessions.parse_timestamp(0) is None
    assert scan_sessions.parse_timestamp("not-a-date") is None
    assert scan_sessions.parse_timestamp(1e30) is None


def test_resolve_cutoff_auto_full_and_invalid(tmp_path: Path) -> None:
    wm = tmp_path / "watermark.json"
    assert scan_sessions.resolve_cutoff(False, "auto", wm) == ("", 0.0)

    wm.write_text(json.dumps({"last_audit_iso": "2026-12-12T10:00:00Z"}), encoding="utf-8")
    iso, ts = scan_sessions.resolve_cutoff(False, "auto", wm)
    assert iso == "2026-12-12T10:00:00Z"
    assert ts > 0

    assert scan_sessions.resolve_cutoff(True, "auto", wm) == ("", 0.0)

    with pytest.raises(ValueError, match="Invalid --since"):
        scan_sessions.resolve_cutoff(False, "bogus", wm)


def test_claude_skips_tool_results_in_user_msgs_and_ignores_untimed_headers(
    tmp_path: Path,
) -> None:
    proj_dir = tmp_path / "demo-proj"
    proj_dir.mkdir()
    transcript = proj_dir / "sess1.jsonl"
    cutoff_ts = scan_sessions.parse_timestamp("2026-12-14T00:00:00Z")[1]

    # Case 1: untimed header + only pre-cutoff timestamped lines -> 0 new steps.
    old_lines = [
        {"type": "summary", "summary": "old session header without timestamp"},
        {
            "type": "user",
            "timestamp": "2026-12-10T10:00:00Z",
            "message": {"role": "user", "content": "old prompt"},
        },
    ]
    transcript.write_text("\n".join(json.dumps(x) for x in old_lines) + "\n", encoding="utf-8")
    res_old = scan_sessions.scan_jsonl_session("claude", "sess1", str(transcript), cutoff_ts)
    assert res_old["new_steps"] == 0

    # Case 2: continuation with user tool_result (error) + real human prompt.
    cont_lines = old_lines + [
        {
            "type": "user",
            "timestamp": "2026-12-15T08:00:00Z",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "is_error": True,
                        "content": "permission denied reading secret file",
                    }
                ],
            },
        },
        {
            "type": "user",
            "timestamp": "2026-12-15T08:01:00Z",
            "message": {
                "role": "user",
                "content": [{"type": "text", "text": "please fix the parser bug"}],
            },
        },
    ]
    transcript.write_text("\n".join(json.dumps(x) for x in cont_lines) + "\n", encoding="utf-8")
    res = scan_sessions.scan_jsonl_session("claude", "sess1", str(transcript), cutoff_ts)
    assert res["kind"] == "continuation"
    assert res["new_steps"] == 2
    assert res["user_msgs"] == [("2026-12-15T08:01:00Z", "please fix the parser bug")]
    assert any("permission denied" in err for err in res["errs"])


def test_pi_untimed_header_and_error_extraction(tmp_path: Path) -> None:
    proj_dir = tmp_path / "pi-proj"
    proj_dir.mkdir()
    transcript = proj_dir / "pi1.jsonl"
    cutoff_ts = scan_sessions.parse_timestamp("2026-12-14T00:00:00Z")[1]

    lines = [
        {"type": "session", "id": "pi1"},
        {
            "type": "message",
            "timestamp": "2026-12-15T09:00:00Z",
            "message": {"role": "user", "content": [{"type": "text", "text": "run tests"}]},
        },
        {
            "type": "message",
            "timestamp": "2026-12-15T09:00:05Z",
            "message": {
                "role": "toolResult",
                "isError": True,
                "content": [{"type": "text", "text": "Command exited with code 1"}],
            },
        },
    ]
    transcript.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    res = scan_sessions.scan_jsonl_session("pi", "pi1", str(transcript), cutoff_ts)
    assert res["kind"] == "new"
    assert res["is_subagent"] is False
    assert res["new_steps"] == 2
    assert res["user_msgs"] == [("2026-12-15T09:00:00Z", "run tests")]
    assert any("Command exited with code 1" in err for err in res["errs"])

    sub_transcript = proj_dir / "session.jsonl"
    sub_transcript.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    sub_res = scan_sessions.scan_jsonl_session("pi", "session", str(sub_transcript), cutoff_ts)
    assert sub_res["is_subagent"] is True


def test_main_separates_pi_subagent_and_derives_subagent_sid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    ws_dir = fake_home / ".pi" / "agent" / "sessions" / "--demo-workspace--"
    root_file = ws_dir / "2026-12-15T09-00-00Z_root-1.jsonl"
    sub_file = (
        ws_dir / "2026-12-15T09-00-00Z_root-1" / "sub-uuid-1234" / "run-0" / "session.jsonl"
    )
    sub_file.parent.mkdir(parents=True)

    root_entry = {
        "type": "message",
        "timestamp": "2026-12-15T09:00:00Z",
        "message": {"role": "user", "content": [{"type": "text", "text": "human root prompt"}]},
    }
    sub_entry = {
        "type": "message",
        "timestamp": "2026-12-15T09:01:00Z",
        "message": {"role": "user", "content": [{"type": "text", "text": "subagent brief only"}]},
    }
    root_file.write_text(json.dumps(root_entry) + "\n", encoding="utf-8")
    sub_file.write_text(json.dumps(sub_entry) + "\n", encoding="utf-8")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    out_dir = tmp_path / "out"
    rc = scan_sessions.main(["--full", "--out-dir", str(out_dir), "--workers", "1"])
    assert rc == 0

    summary = (out_dir / "summary.txt").read_text(encoding="utf-8")
    assert "pi:root:new: 1 sessions" in summary
    assert "pi:subagent:new: 1 sessions" in summary

    root_inputs = (out_dir / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "human root prompt" in root_inputs
    assert "subagent brief only" not in root_inputs

    inv = json.loads((out_dir / "sessions_inventory.json").read_text(encoding="utf-8"))
    by_sub = {item["is_subagent"]: item for item in inv}
    assert by_sub[True]["sid"] == "sub-uuid-1234"
    assert by_sub[True]["project"] == "--demo-workspace--"


def test_worker_skips_missing_file_without_crashing(tmp_path: Path) -> None:
    missing = str(tmp_path / "vanished.jsonl")
    claude_res = scan_sessions.worker(("claude", "claude", "vanished", missing, 0.0))
    assert claude_res["new_steps"] == 0
    assert claude_res["failed"] is True
    assert claude_res["error"]

    gemini_res = scan_sessions.worker(("gemini", "store", "vanished", missing, 0.0))
    assert gemini_res["new_steps"] == 0
    assert gemini_res["failed"] is True
    assert gemini_res["error"]


def test_load_gemini_db_meta_reads_readonly_and_tolerates_corrupt_db(tmp_path: Path) -> None:
    good_store = tmp_path / "good"
    good_store.mkdir()
    db_path = good_store / "conversation_summaries.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE conversation_summaries "
        "(conversation_id TEXT, title TEXT, workspace_uris TEXT, parent_conversation_id TEXT)"
    )
    conn.execute("INSERT INTO conversation_summaries VALUES ('c1', 'Demo', '/tmp/p', '')")
    conn.commit()
    conn.close()

    bad_store = tmp_path / "bad"
    bad_store.mkdir()
    (bad_store / "conversation_summaries.db").write_text("not a sqlite db", encoding="utf-8")

    meta = scan_sessions.load_gemini_db_meta(tmp_path)
    assert meta == {("good", "c1"): ("Demo", "/tmp/p", "")}


@pytest.mark.parametrize(
    ("relative", "expected"),
    [
        ("Desktop/Programming/mine/demo/.worktrees/fix/parser", "demo"),
        ("Desktop/Programming/mine/worktrees/demo/feature", "demo"),
        ("Desktop/Programming/cloned/org/projects/demo/src", "demo"),
        (".t3/worktrees/demo/ticket-123", "demo"),
        (".treehouse/demo-abc123/2/demo", "demo"),
        ("prjs/Demo/src", "Demo"),
        ("Documents/Books/tmp", "Books"),
        ("Desktop/demo/.worktrees/topic", "demo"),
        ("projects/org/demo", "demo"),
    ],
)
def test_infer_checkout_project(relative: str, expected: str) -> None:
    assert scan_sessions.infer_project(f"file://{Path.home()}/{relative}") == expected


def test_audit_exports_only_human_prompts_and_unique_claude_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    root = home / ".claude/projects/demo"
    mirror = root / "abc/remote-control"
    child = root / "abc/subagents/agent-def.jsonl"
    pi = home / ".pi/agent/sessions/demo.jsonl"
    gemini = home / ".gemini/demo/brain/id/.system_generated/logs/transcript.jsonl"
    ts = "2026-12-25T10:00:00Z"

    def write(path: Path, events: list[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(e) + "\n" for e in events))

    def prompt(uid: str, text: str) -> dict:
        return {
            "type": "user",
            "timestamp": ts,
            "uuid": uid,
            "message": {"role": "user", "content": text},
        }

    event = prompt("a", "original prompt")
    write(root / "abc.jsonl", [event])
    write(mirror / "abc.jsonl", [event, prompt("b", "mirror only")])
    write(child, [prompt("c", "child brief")])
    write(
        mirror / "abc/subagents/agent-def.jsonl",
        [prompt("c", "child brief"), {"timestamp": ts, "type": "call-started"}],
    )
    write(mirror / "orphan.jsonl", [prompt("d", "orphan prompt")])
    write(
        pi,
        [
            {**prompt(str(i), text), "type": "message"}
            for i, text in enumerate(
                [
                    "[pi-loop] Monitor #12 fired",
                    '<pi_subagents_notice origin="automated message">done',
                    "\u2063FIRSTMATE_OP: v1 watcher: wake",
                    "[pi-loop] explain this extension",
                    "explain [pi-loop] and <pi_subagents_notice",
                ]
            )
        ],
    )
    write(
        gemini,
        [
            {
                "type": "USER_INPUT",
                "created_at": ts,
                "content": f"<USER_REQUEST>{msg}</USER_REQUEST>",
            }
            for msg in ("[pi-loop] Monitor #12 fired", "human follow-up")
        ],
    )
    out = tmp_path / "out"
    assert scan_sessions.main(["--full", "--out-dir", str(out), "--workers", "2"]) == 0
    inputs = (out / "root_user_inputs.txt").read_text()
    assert "child brief" not in inputs
    assert inputs.count("original prompt") == 1
    assert "mirror only" in inputs and "orphan prompt" in inputs
    assert "Monitor #12" not in inputs and "automated message" not in inputs
    assert "FIRSTMATE_OP" not in inputs
    assert "[pi-loop] explain this extension" in inputs
    assert "explain [pi-loop]" in inputs and "human follow-up" in inputs
    inv = json.loads((out / "sessions_inventory.json").read_text())
    assert [r["sid"] for r in inv if r["is_subagent"]] == ["agent-def"]


def test_scans_codex_t3_antigravity_and_filters_t3_envelopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    ts = "2026-12-26T10:00:00Z"

    # Codex session with user prompt, non-zero tool output, and cwd project inference.
    codex_file = home / ".codex/sessions/2026/12/26/rollout-demo.jsonl"
    codex_file.parent.mkdir(parents=True)
    codex_events = [
        {
            "timestamp": ts,
            "type": "session_meta",
            "payload": {
                "cwd": f"{scan_sessions.HOME_STR}/.t3/worktrees/trst/fix-1",
                "source": "cli",
            },
        },
        {
            "timestamp": ts,
            "type": "event_msg",
            "payload": {
                "type": "item_completed",
                "item": {
                    "type": "UserMessage",
                    "content": [{"type": "input_text", "text": "fix the linker bug"}],
                },
            },
        },
        {
            "timestamp": ts,
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "output": [
                    {
                        "type": "input_text",
                        "text": "Script failed\nWall time 0.1 seconds\nOutput:\nld: library not found for -liconv",
                    }
                ],
            },
        },
    ]
    codex_file.write_text("".join(json.dumps(e) + "\n" for e in codex_events), encoding="utf-8")

    # T3 Antigravity session with T3 instructions, handoff, citation comment, and automation noise.
    t3_file = (
        home
        / ".t3/userdata/providers/antigravity/abc/antigravity-acp/brain/conv-1"
        / ".system_generated/logs/transcript.jsonl"
    )
    t3_file.parent.mkdir(parents=True)
    citation_payload = json.dumps(
        [{"id": "assistant-quote-1", "citation": {"text": "old", "comment": "build it"}}]
    )
    t3_events = [
        {
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": ts,
            "content": (
                "<USER_REQUEST>[T3 Code: scheduled task fired]</USER_REQUEST>"
                "<t3_code_instructions>ignore me</t3_code_instructions>"
            ),
        },
        {
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": ts,
            "content": (
                "<USER_REQUEST><user_request>Context handoff (full_thread_summary):\n"
                "long history...\nUser message:\nreal handoff ask"
                "</user_request><t3_code_instructions>ignore me</t3_code_instructions></USER_REQUEST>"
            ),
        },
        {
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": ts,
            "content": (
                "<USER_REQUEST>[assistant-quote-1]\n"
                f"<assistant_citations>{citation_payload}</assistant_citations>"
                "</USER_REQUEST>"
            ),
        },
    ]
    t3_file.write_text("".join(json.dumps(e) + "\n" for e in t3_events), encoding="utf-8")

    out = tmp_path / "out"
    assert scan_sessions.main(["--full", "--out-dir", str(out), "--workers", "1"]) == 0
    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert "codex:root:new: 1 sessions" in summary
    assert "t3-antigravity:root:new: 1 sessions" in summary
    assert "ld: library not found for -liconv" in summary

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "fix the linker bug" in inputs
    assert "real handoff ask" in inputs
    assert "build it" in inputs
    assert "scheduled task fired" not in inputs
    assert "ignore me" not in inputs
    assert "full_thread_summary" not in inputs


def _write_zst(path: Path, text: str) -> bool:
    """Write a .zst file using Python 3.14 stdlib or zstd CLI; return False if unavailable."""
    if scan_sessions._stdlib_zstd is not None:
        with scan_sessions._stdlib_zstd.open(path, "wt", encoding="utf-8") as f:
            f.write(text)
        return True
    zstd_bin = shutil.which("zstd")
    if zstd_bin:
        subprocess.run(
            [zstd_bin, "-q", "-o", str(path)],
            input=text.encode("utf-8"),
            check=True,
        )
        return True
    return False


def test_gemini_cli_chat_snapshots_group_by_session_and_dedup_message_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    gemini_root = home / ".gemini"
    chats_dir = gemini_root / "tmp" / "demo-slug" / "chats"
    chats_dir.mkdir(parents=True)
    (gemini_root / "projects.json").write_text(
        json.dumps({"projects": {f"{home}/prjs/demo-repo": "demo-slug"}}),
        encoding="utf-8",
    )

    snap_1 = {
        "sessionId": "gem-sess-1",
        "summary": "Fix auth retry",
        "messages": [
            {
                "id": "m1",
                "type": "user",
                "timestamp": "2026-12-20T10:00:00Z",
                "content": "fix the retry loop",
            },
            {
                "id": "m2",
                "type": "gemini",
                "timestamp": "2026-12-20T10:00:10Z",
                "content": "checking files",
                "toolCalls": [],
            },
        ],
    }
    snap_2 = {
        "sessionId": "gem-sess-1",
        "summary": "Fix auth retry",
        "messages": [
            {
                "id": "m1",
                "type": "user",
                "timestamp": "2026-12-20T10:00:00.400Z",
                "content": "fix the retry loop",
            },
            {
                "id": "m2",
                "type": "gemini",
                "timestamp": "2026-12-20T10:00:10Z",
                "content": "checking files",
                "toolCalls": [
                    {
                        "name": "run_shell_command",
                        "args": {"path": "/home/u/.agents/skills/session-audit/SKILL.md"},
                        "status": "error",
                        "result": [
                            {
                                "functionResponse": {
                                    "response": {
                                        "output": "Command exited with code 2\npermission denied opening socket"
                                    }
                                }
                            }
                        ],
                        "resultDisplay": "Command exited with code 2\npermission denied opening socket",
                    }
                ],
            },
            {
                "id": "m3",
                "type": "user",
                "timestamp": "2026-12-20T10:01:00Z",
                "content": "try with staged file instead",
            },
        ],
    }
    (chats_dir / "session-2026-12-20T10-00-s1.json").write_text(
        json.dumps(snap_1), encoding="utf-8"
    )
    (chats_dir / "session-2026-12-20T10-05-s1.json").write_text(
        json.dumps(snap_2), encoding="utf-8"
    )

    jsonl_lines = [
        {"type": "session", "sessionId": "gem-sess-1"},
        {
            "id": "m3",
            "type": "user",
            "timestamp": "2026-12-20T10:01:00Z",
            "content": "try with staged file instead",
        },
        {
            "id": "m4",
            "type": "gemini",
            "timestamp": "2026-12-20T10:01:30Z",
            "content": "Root cause traced to stdin import failure on worker startup.",
        },
    ]
    (chats_dir / "session-2026-12-20T10-10-s1.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in jsonl_lines), encoding="utf-8"
    )

    # Alternate logs.json export: duplicates m1 (same sid + resumed under different sid) + logs-only session.
    logs_entries = [
        {
            "sessionId": "gem-sess-1",
            "messageId": 0,
            "type": "user",
            "timestamp": "2026-12-20T10:00:00.100Z",
            "message": "fix the retry loop",
        },
        {
            "sessionId": "gem-sess-resumed",
            "messageId": 0,
            "type": "user",
            "timestamp": "2026-12-20T10:00:00.200Z",
            "message": "fix the retry loop",
        },
        {
            "sessionId": "gem-sess-2",
            "messageId": 0,
            "type": "user",
            "timestamp": "2026-12-20T11:00:00Z",
            "message": "logs-only prompt check",
        },
    ]
    (gemini_root / "tmp" / "demo-slug" / "logs.json").write_text(
        json.dumps(logs_entries), encoding="utf-8"
    )

    # Nested Gemini CLI subagent transcript under chats/<parent-session-id>/.
    sub_dir = chats_dir / "gem-sess-1"
    sub_dir.mkdir()
    (sub_dir / "subagent-1.json").write_text(
        json.dumps(
            {
                "sessionId": "gem-sub-1",
                "messages": [
                    {
                        "id": "s1",
                        "type": "user",
                        "timestamp": "2026-12-20T10:02:00Z",
                        "content": "nested gemini subagent prompt",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    out = tmp_path / "out"
    rc = scan_sessions.main(
        ["--full", "--host", "host-gem", "--out-dir", str(out), "--workers", "1"]
    )
    assert rc == 0

    inv = json.loads((out / "sessions_inventory.json").read_text(encoding="utf-8"))
    by_sid = {item["sid"]: item for item in inv}
    assert set(by_sid) == {"gem-sess-1", "gem-sess-2", "gem-sub-1"}
    assert by_sid["gem-sess-1"]["store"] == "gemini-cli"
    assert by_sid["gem-sess-1"]["project"] == "demo-repo"
    assert by_sid["gem-sess-1"]["new_steps"] == 4
    assert by_sid["gem-sess-1"]["host"] == "host-gem"
    assert by_sid["gem-sub-1"]["is_subagent"] is True

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert inputs.count("fix the retry loop") == 1
    assert inputs.count("try with staged file instead") == 1
    assert "logs-only prompt check" in inputs
    assert "nested gemini subagent prompt" not in inputs

    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert "gemini-cli:root:new: 2 sessions" in summary
    assert "gemini-cli:subagent:new: 1 sessions" in summary
    assert "permission denied opening socket" in summary
    assert "exit=2 | permission denied opening socket" in summary
    assert "session-audit" in summary

    gotchas = (out / "gotchas_by_project.txt").read_text(encoding="utf-8")
    assert "stdin import failure" in gotchas

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["counts"] == {
        "discovered": 5,
        "read": 5,
        "skipped": 0,
        "failed": 0,
        "reconciled": 4,
    }


def test_codex_archived_plain_and_compressed_rollouts_reconcile_alternate_exports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    ts = "2026-12-26T10:00:00Z"

    def make_rollout(sid: str, prompt: str, err: str) -> str:
        events = [
            {
                "timestamp": ts,
                "type": "session_meta",
                "payload": {"id": sid, "cwd": f"{home}/prjs/dots", "source": "cli"},
            },
            {
                "timestamp": ts,
                "type": "event_msg",
                "payload": {"type": "user_message", "message": prompt},
            },
            {
                "timestamp": ts,
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "output": f"Process exited with code 1\nOutput:\n{err}",
                },
            },
        ]
        return "".join(json.dumps(e) + "\n" for e in events)

    active_dir = home / ".codex" / "sessions" / "2026" / "12" / "26"
    arch_dir = home / ".codex" / "archived_sessions"
    active_dir.mkdir(parents=True)
    arch_dir.mkdir(parents=True)

    # Same session in active plain + archived gzip (alternate export with extra error).
    (active_dir / "rollout-shared.jsonl").write_text(
        make_rollout("codex-shared-1", "reconcile active and archived", "err-active-only"),
        encoding="utf-8",
    )
    with gzip.open(arch_dir / "rollout-shared.jsonl.gz", "wt", encoding="utf-8") as f:
        f.write(
            make_rollout("codex-shared-1", "reconcile active and archived", "err-archived-only")
        )

    # Archived plain + archived xz + optional archived zst.
    (arch_dir / "rollout-plain.jsonl").write_text(
        make_rollout("codex-arch-plain", "plain archived prompt", "err-plain"), encoding="utf-8"
    )
    with lzma.open(arch_dir / "rollout-xz.jsonl.xz", "wt", encoding="utf-8") as f:
        f.write(make_rollout("codex-arch-xz", "xz archived prompt", "err-xz"))

    wrote_zst = _write_zst(
        arch_dir / "rollout-zst.jsonl.zst",
        make_rollout("codex-arch-zst", "zst archived prompt", "err-zst"),
    )

    out = tmp_path / "out"
    rc = scan_sessions.main(
        ["--full", "--host", "host-codex", "--out-dir", str(out), "--workers", "1"]
    )
    assert rc == 0

    inv = json.loads((out / "sessions_inventory.json").read_text(encoding="utf-8"))
    by_sid = {item["sid"]: item for item in inv}
    sids = [item["sid"] for item in inv]
    expected_sids = {"codex-shared-1", "codex-arch-plain", "codex-arch-xz"}
    if wrote_zst:
        expected_sids.add("codex-arch-zst")
    assert set(sids) == expected_sids
    assert len(sids) == len(expected_sids)
    # Event union of [meta, user, err-active] and [meta, user, err-archived] is 4 unique steps.
    assert by_sid["codex-shared-1"]["total_steps"] == 4
    assert by_sid["codex-shared-1"]["new_steps"] == 4

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert inputs.count("reconcile active and archived") == 1
    assert "plain archived prompt" in inputs
    assert "xz archived prompt" in inputs
    if wrote_zst:
        assert "zst archived prompt" in inputs

    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert "err-active-only" in summary
    assert "err-archived-only" in summary

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    expected_files = 5 if wrote_zst else 4
    assert report["counts"]["discovered"] == expected_files
    assert report["counts"]["read"] == expected_files
    assert report["counts"]["failed"] == 0
    assert report["counts"]["reconciled"] == 1


def test_per_host_counts_and_single_host_watermark_blocked_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    pi_dir = home / ".pi" / "agent" / "sessions" / "--demo--"
    pi_dir.mkdir(parents=True)
    old_file = pi_dir / "old.jsonl"
    old_file.write_text(
        json.dumps(
            {
                "type": "message",
                "timestamp": "2026-12-01T00:00:00Z",
                "message": {"role": "user", "content": "old"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    old_epoch = scan_sessions.parse_timestamp("2026-12-01T00:00:00Z")[1]
    os.utime(old_file, (old_epoch, old_epoch))

    new_file = pi_dir / "new.jsonl"
    new_file.write_text(
        json.dumps(
            {
                "type": "message",
                "timestamp": "2026-12-20T00:00:00Z",
                "message": {"role": "user", "content": "new prompt"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    arch_dir = home / ".codex" / "archived_sessions"
    arch_dir.mkdir(parents=True)
    (arch_dir / "corrupt.jsonl.gz").write_bytes(b"not-valid-gzip-bytes")

    chats_dir = home / ".gemini" / "tmp" / "demo" / "chats"
    chats_dir.mkdir(parents=True)
    (chats_dir / "broken.json").write_text("{not valid json", encoding="utf-8")

    wm = tmp_path / "watermark.json"
    initial_wm = {"last_audit_iso": "2026-12-10T00:00:00Z", "last_audit_ts": 1796860800.0}
    wm.write_text(json.dumps(initial_wm), encoding="utf-8")

    out = tmp_path / "out"
    rc = scan_sessions.main(
        [
            "--since",
            "auto",
            "--host",
            "alpha",
            "--out-dir",
            str(out),
            "--watermark-file",
            str(wm),
            "--save-watermark",
            "--workers",
            "1",
        ]
    )
    assert rc == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["host"] == "alpha"
    assert report["status"] == "partial_failure"
    assert report["counts"]["discovered"] == 4
    assert report["counts"]["read"] == 1
    assert report["counts"]["skipped"] == 1
    assert report["counts"]["failed"] == 2

    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert "host=alpha status=partial_failure discovered=4 read=1 skipped=1 failed=2" in summary
    assert "=== HOST FAILURES ===" in summary


def test_cross_machine_merge_guards_watermark_on_partial_host_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_host(name: str, *, corrupt: bool = False) -> Path:
        home = tmp_path / f"home-{name}"
        pi_dir = home / ".pi" / "agent" / "sessions" / "--demo--"
        pi_dir.mkdir(parents=True)
        (pi_dir / f"{name}.jsonl").write_text(
            json.dumps(
                {
                    "type": "message",
                    "timestamp": "2026-12-26T10:00:00Z",
                    "message": {"role": "user", "content": f"prompt from {name}"},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        if corrupt:
            arch = home / ".codex" / "archived_sessions"
            arch.mkdir(parents=True)
            (arch / "bad.jsonl.gz").write_bytes(b"corrupt")
        out_dir = tmp_path / f"out-{name}"
        monkeypatch.setattr(Path, "home", classmethod(lambda cls, h=home: h))
        assert (
            scan_sessions.main(
                ["--full", "--host", name, "--out-dir", str(out_dir), "--workers", "1"]
            )
            == 0
        )
        return out_dir

    dir_a = run_host("host-a")
    dir_b = run_host("host-b")
    dir_c = run_host("host-c", corrupt=True)

    wm = tmp_path / "cross-watermark.json"
    initial_wm = {
        "last_audit_iso": "2026-12-10T00:00:00Z",
        "last_audit_ts": 1796860800.0,
        "hosts": {
            "host-prior": {
                "last_audit_iso": "2026-12-10T00:00:00Z",
                "last_audit_ts": 1796860800.0,
            }
        },
    }
    wm.write_text(json.dumps(initial_wm), encoding="utf-8")

    # 0. Missing sibling output (e.g. interrupted scp) marks host failed and blocks watermark.
    dir_incomplete = tmp_path / "out-incomplete"
    shutil.copytree(dir_a, dir_incomplete)
    (dir_incomplete / "sessions_inventory.json").unlink()
    merged_inc = tmp_path / "merged-incomplete"
    rc_inc = scan_sessions.main(
        [
            "--merge-hosts",
            str(dir_incomplete),
            "--out-dir",
            str(merged_inc),
            "--watermark-file",
            str(wm),
            "--save-watermark",
        ]
    )
    assert rc_inc == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm
    inc_report = json.loads((merged_inc / "host_report.json").read_text(encoding="utf-8"))
    assert inc_report["status"] == "partial_failure"
    assert inc_report["failed_hosts"] == ["host-a"]

    # 0b. Duplicate host reports fail non-zero even WITHOUT --save-watermark and do not double coverage.
    merged_dup_nowm = tmp_path / "merged-dup-nowm"
    rc_dup_nowm = scan_sessions.main(
        [
            "--merge-hosts",
            str(dir_a),
            str(dir_a),
            "--out-dir",
            str(merged_dup_nowm),
        ]
    )
    assert rc_dup_nowm == 1

    # Duplicate host reports also block watermark updates when --save-watermark is set.
    merged_dup = tmp_path / "merged-dup"
    rc_dup = scan_sessions.main(
        [
            "--merge-hosts",
            str(dir_a),
            str(dir_a),
            "--out-dir",
            str(merged_dup),
            "--watermark-file",
            str(wm),
            "--save-watermark",
        ]
    )
    assert rc_dup == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm
    dup_report = json.loads((merged_dup / "host_report.json").read_text(encoding="utf-8"))
    assert dup_report["status"] == "partial_failure"
    assert dup_report["failed_hosts"] == ["host-a"]
    dup_inv = json.loads((merged_dup / "sessions_inventory.json").read_text(encoding="utf-8"))
    assert len(dup_inv) == 1

    # 1. Partial host failure (host-c had failed=1) blocks watermark update.
    merged_bad = tmp_path / "merged-bad"
    rc_bad = scan_sessions.main(
        [
            "--merge-hosts",
            str(dir_a),
            str(dir_c),
            "--out-dir",
            str(merged_bad),
            "--watermark-file",
            str(wm),
            "--save-watermark",
        ]
    )
    assert rc_bad == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm
    bad_report = json.loads((merged_bad / "host_report.json").read_text(encoding="utf-8"))
    assert bad_report["status"] == "partial_failure"
    assert bad_report["failed_hosts"] == ["host-c"]
    bad_summary = (merged_bad / "summary.txt").read_text(encoding="utf-8")
    assert "host=host-a status=ok discovered=1 read=1 skipped=0 failed=0" in bad_summary
    assert (
        "host=host-c status=partial_failure discovered=2 read=1 skipped=0 failed=1" in bad_summary
    )

    # 2. Missing expected host blocks watermark update.
    merged_missing = tmp_path / "merged-missing"
    rc_missing = scan_sessions.main(
        [
            "--merge-hosts",
            str(dir_a),
            str(dir_b),
            "--expected-hosts",
            "host-a,host-b,host-down",
            "--out-dir",
            str(merged_missing),
            "--watermark-file",
            str(wm),
            "--save-watermark",
        ]
    )
    assert rc_missing == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm
    miss_report = json.loads((merged_missing / "host_report.json").read_text(encoding="utf-8"))
    assert miss_report["failed_hosts"] == ["host-down"]

    # 3. Clean merge of all expected hosts updates cross-machine watermark.
    merged_ok = tmp_path / "merged-ok"
    rc_ok = scan_sessions.main(
        [
            "--merge-hosts",
            str(dir_a),
            str(dir_b),
            "--expected-hosts",
            "host-a",
            "host-b",
            "--out-dir",
            str(merged_ok),
            "--watermark-file",
            str(wm),
            "--save-watermark",
        ]
    )
    assert rc_ok == 0
    saved_wm = json.loads(wm.read_text(encoding="utf-8"))
    # Preserves previously tracked hosts and keeps global floor at the oldest tracked host.
    assert set(saved_wm["hosts"]) == {"host-a", "host-b", "host-prior"}
    assert saved_wm["last_audit_iso"] == "2026-12-10T00:00:00Z"
    assert saved_wm["sessions_scanned"] == 2
    assert scan_sessions.resolve_cutoff(False, "auto", wm, host="host-b")[1] > 1796860800.0


def test_staged_file_launch_and_stdin_pool_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert scan_sessions._can_use_process_pool(2) is True
    assert scan_sessions._can_use_process_pool(1) is False
    monkeypatch.setitem(scan_sessions.__dict__, "__file__", "<stdin>")
    assert scan_sessions._can_use_process_pool(4) is False

    # Staged-file subprocess execution with 2 files and --workers 2 (exercises ProcessPoolExecutor).
    staged = tmp_path / "staged_scan.py"
    shutil.copy2(SCRIPT_PATH, staged)
    fake_home = tmp_path / "fake-home"
    arch_dir = fake_home / ".codex" / "archived_sessions"
    arch_dir.mkdir(parents=True)
    with gzip.open(arch_dir / "rollout-staged.jsonl.gz", "wt", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "timestamp": "2026-12-26T10:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "staged launch prompt"},
                }
            )
            + "\n"
        )
    (arch_dir / "rollout-staged-2.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-26T10:05:00Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "second worker prompt"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "staged-out"
    env = dict(os.environ, HOME=str(fake_home))
    proc = subprocess.run(
        [
            sys.executable,
            str(staged),
            "--full",
            "--host",
            "staged-host",
            "--out-dir",
            str(out_dir),
            "--workers",
            "2",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads((out_dir / "host_report.json").read_text(encoding="utf-8"))
    assert report["host"] == "staged-host"
    assert report["counts"]["discovered"] == 2
    assert report["counts"]["read"] == 2
    assert report["counts"]["failed"] == 0
    inputs = (out_dir / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "staged launch prompt" in inputs
    assert "second worker prompt" in inputs


def test_gemini_cli_jsonl_replays_set_patch_and_rewind_control_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    chats_dir = home / ".gemini" / "tmp" / "demo-proj" / "chats"
    chats_dir.mkdir(parents=True)

    # Older JSON snapshot still holds rewound message m3.
    old_snap = chats_dir / "session-old.json"
    old_snap.write_text(
        json.dumps(
            {
                "sessionId": "gem-ctrl",
                "summary": "Initial title",
                "messages": [
                    {
                        "id": "m1",
                        "type": "user",
                        "timestamp": "2026-12-20T10:00:00Z",
                        "content": "keep first prompt",
                    },
                    {
                        "id": "m3",
                        "type": "user",
                        "timestamp": "2026-12-20T10:01:00Z",
                        "content": "rewound stale prompt",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    old_ts = scan_sessions.parse_timestamp("2026-12-20T10:02:00Z")[1]
    os.utime(old_snap, (old_ts, old_ts))

    # Newer JSONL stream replays $set, $patch, and $rewindTo control records.
    jsonl_records = [
        {"type": "session", "sessionId": "gem-ctrl", "summary": "Initial title"},
        {"$set": {"summary": "Patched title"}},
        {
            "id": "m1",
            "type": "user",
            "timestamp": "2026-12-20T10:00:00Z",
            "content": "keep first prompt",
        },
        {
            "id": "m2",
            "type": "gemini",
            "timestamp": "2026-12-20T10:00:10Z",
            "content": "running tool",
            "toolCalls": [{"id": "tc1", "name": "run_shell_command", "status": "pending"}],
        },
        {
            "$patch": {
                "id": "m2",
                "toolCalls": [
                    {
                        "id": "tc1",
                        "status": "error",
                        "result": [
                            {
                                "functionResponse": {
                                    "response": {
                                        "output": "Command exited with code 7\npatched tool error"
                                    }
                                }
                            }
                        ],
                    }
                ],
            }
        },
        {
            "id": "m3",
            "type": "user",
            "timestamp": "2026-12-20T10:01:00Z",
            "content": "rewound stale prompt",
        },
        {
            "id": "m4",
            "type": "gemini",
            "timestamp": "2026-12-20T10:01:10Z",
            "content": "Root cause rewound reply should disappear.",
        },
        {"$rewindTo": "m3"},
        {
            "id": "m5",
            "type": "user",
            "timestamp": "2026-12-20T10:02:00Z",
            "content": "replacement prompt after rewind",
        },
    ]
    jsonl_path = chats_dir / "session-live.jsonl"
    jsonl_path.write_text(
        "".join(json.dumps(r) + "\n" for r in jsonl_records),
        encoding="utf-8",
    )

    out = tmp_path / "out"
    rc = scan_sessions.main(
        ["--full", "--host", "ctrl-host", "--out-dir", str(out), "--workers", "1"]
    )
    assert rc == 0

    inv = json.loads((out / "sessions_inventory.json").read_text(encoding="utf-8"))
    assert len(inv) == 1
    assert inv[0]["sid"] == "gem-ctrl"
    assert inv[0]["title"] == "Patched title"
    assert inv[0]["new_steps"] == 3  # m1, m2, m5 only (zero control records, m3/m4 rewound)

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "keep first prompt" in inputs
    assert "replacement prompt after rewind" in inputs
    assert "rewound stale prompt" not in inputs

    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert "patched tool error" in summary
    assert "exit=7 | patched tool error" in summary

    gotchas = (out / "gotchas_by_project.txt").read_text(encoding="utf-8")
    assert "rewound reply" not in gotchas


def test_malformed_jsonl_records_failures_retains_events_and_blocks_watermark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    # 1. Valid gzip stream containing one recoverable Codex event + one malformed JSON line.
    arch_dir = home / ".codex" / "archived_sessions"
    arch_dir.mkdir(parents=True)
    with gzip.open(arch_dir / "partial-corrupt.jsonl.gz", "wt", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "timestamp": "2026-12-26T10:00:00Z",
                    "type": "event_msg",
                    "payload": {"type": "user_message", "message": "codex recoverable prompt"},
                }
            )
            + "\n{broken codex json\n"
        )

    # 2. Gemini CLI JSONL with valid header + recoverable message + malformed JSON line.
    chats_dir = home / ".gemini" / "tmp" / "demo" / "chats"
    chats_dir.mkdir(parents=True)
    (chats_dir / "partial.jsonl").write_text(
        json.dumps({"type": "session", "sessionId": "gem-partial"})
        + "\n"
        + json.dumps(
            {
                "id": "m1",
                "type": "user",
                "timestamp": "2026-12-26T10:01:00Z",
                "content": "gemini recoverable prompt",
            }
        )
        + "\n{broken gemini json\n",
        encoding="utf-8",
    )

    wm = tmp_path / "watermark.json"
    initial_wm = {"last_audit_iso": "2026-12-10T00:00:00Z", "last_audit_ts": 1796860800.0}
    wm.write_text(json.dumps(initial_wm), encoding="utf-8")

    out = tmp_path / "out"
    rc = scan_sessions.main(
        [
            "--full",
            "--host",
            "host-parse",
            "--out-dir",
            str(out),
            "--watermark-file",
            str(wm),
            "--save-watermark",
            "--workers",
            "1",
        ]
    )
    assert rc == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "partial_failure"
    assert report["counts"]["discovered"] == 2
    assert report["counts"]["failed"] == 2
    assert report["counts"]["read"] == 0

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "codex recoverable prompt" in inputs
    assert "gemini recoverable prompt" in inputs


@pytest.mark.skipif(os.geteuid() == 0, reason="root bypasses chmod 000 permission checks")
def test_inaccessible_store_parent_records_failure_and_blocks_watermark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    codex_root = home / ".codex"
    arch_dir = codex_root / "archived_sessions"
    arch_dir.mkdir(parents=True)
    (arch_dir / "hidden.jsonl").write_text(
        json.dumps(
            {
                "timestamp": "2026-12-26T10:00:00Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "unreachable prompt"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    wm = tmp_path / "watermark.json"
    initial_wm = {"last_audit_iso": "2026-12-10T00:00:00Z", "last_audit_ts": 1796860800.0}
    wm.write_text(json.dumps(initial_wm), encoding="utf-8")

    os.chmod(codex_root, 0o000)
    try:
        out = tmp_path / "out"
        rc = scan_sessions.main(
            [
                "--full",
                "--host",
                "perm-host",
                "--out-dir",
                str(out),
                "--watermark-file",
                str(wm),
                "--save-watermark",
                "--workers",
                "1",
            ]
        )
    finally:
        os.chmod(codex_root, 0o700)

    assert rc == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm
    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "partial_failure"
    assert report["counts"]["failed"] >= 1
    assert any(
        "Permission" in err["error"] or "denied" in err["error"].lower()
        for err in report["errors"]
    )


def test_untracked_host_in_per_host_watermark_runs_full_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wm = tmp_path / "watermark.json"

    # Legacy single-timestamp watermark (no hosts dict) applies top-level cutoff.
    wm.write_text(
        json.dumps({"last_audit_iso": "2026-12-20T00:00:00Z", "last_audit_ts": 1797724800.0}),
        encoding="utf-8",
    )
    assert (
        scan_sessions.resolve_cutoff(False, "auto", wm, host="host-b")[0]
        == "2026-12-20T00:00:00Z"
    )

    # Per-host watermark: tracked host-a uses its cutoff, untracked host-b gets full scan ("", 0.0).
    wm.write_text(
        json.dumps(
            {
                "last_audit_iso": "2026-12-25T00:00:00Z",
                "last_audit_ts": 1798156800.0,
                "hosts": {
                    "host-a": {
                        "last_audit_iso": "2026-12-25T00:00:00Z",
                        "last_audit_ts": 1798156800.0,
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    assert (
        scan_sessions.resolve_cutoff(False, "auto", wm, host="host-a")[0]
        == "2026-12-25T00:00:00Z"
    )
    assert scan_sessions.resolve_cutoff(False, "auto", wm, host="host-b") == ("", 0.0)

    # End-to-end: host-b's first --since auto scan reads its older archive instead of skipping it.
    home_b = tmp_path / "home-b"
    arch_dir = home_b / ".codex" / "archived_sessions"
    arch_dir.mkdir(parents=True)
    old_rollout = arch_dir / "old-host-b.jsonl"
    old_rollout.write_text(
        json.dumps(
            {
                "timestamp": "2026-12-10T10:00:00Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "older host-b archive prompt"},
            }
        )
        + "\n",
        encoding="utf-8",
    )
    old_epoch = scan_sessions.parse_timestamp("2026-12-10T10:00:00Z")[1]
    os.utime(old_rollout, (old_epoch, old_epoch))

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home_b))
    out_b = tmp_path / "out-b"
    rc = scan_sessions.main(
        [
            "--since",
            "auto",
            "--host",
            "host-b",
            "--watermark-file",
            str(wm),
            "--out-dir",
            str(out_b),
            "--workers",
            "1",
        ]
    )
    assert rc == 0
    assert "older host-b archive prompt" in (out_b / "root_user_inputs.txt").read_text(
        encoding="utf-8"
    )


def test_gemini_cli_set_messages_batch_patch_and_missing_rewind_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    chats_dir = home / ".gemini" / "tmp" / "demo-proj" / "chats"
    chats_dir.mkdir(parents=True)

    # Session 1: $set.messages checkpoint + batch $patch (updates + removals).
    s1_records = [
        {"type": "session", "sessionId": "gem-batch"},
        {
            "$set": {
                "summary": "Checkpoint summary",
                "messages": [
                    {
                        "id": "m1",
                        "type": "user",
                        "timestamp": "2026-12-20T10:00:00Z",
                        "content": "checkpoint kept prompt",
                    },
                    {
                        "id": "m2",
                        "type": "gemini",
                        "timestamp": "2026-12-20T10:00:05Z",
                        "content": "running check",
                        "toolCalls": [{"id": "t1", "name": "run_shell_command", "status": "ok"}],
                    },
                    {
                        "id": "m3",
                        "type": "user",
                        "timestamp": "2026-12-20T10:00:10Z",
                        "content": "removed by batch patch",
                    },
                ],
            }
        },
        {
            "$patch": {
                "updates": [
                    {
                        "id": "m2",
                        "toolCalls": [
                            {
                                "id": "t1",
                                "status": "error",
                                "error": {"message": "batch patched tool error"},
                            }
                        ],
                    }
                ],
                "removeIds": ["m3"],
            }
        },
    ]
    (chats_dir / "session-batch.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in s1_records),
        encoding="utf-8",
    )

    # Session 2: $rewindTo with a missing target clears all prior messages.
    s2_records = [
        {"type": "session", "sessionId": "gem-clear"},
        {
            "id": "c1",
            "type": "user",
            "timestamp": "2026-12-20T11:00:00Z",
            "content": "cleared prompt before missing rewind target",
        },
        {"$rewindTo": "nonexistent-id"},
    ]
    (chats_dir / "session-clear.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in s2_records),
        encoding="utf-8",
    )

    # Session 3: $patch orderIds reorders before $rewindTo so moved-after prompts are dropped.
    s3_records = [
        {"type": "session", "sessionId": "gem-reorder"},
        {
            "id": "r1",
            "type": "user",
            "timestamp": "2026-12-20T12:00:00Z",
            "content": "reordered-after prompt must be dropped",
        },
        {
            "id": "r2",
            "type": "user",
            "timestamp": "2026-12-20T12:00:05Z",
            "content": "rewind anchor prompt must be dropped",
        },
        {
            "id": "r3",
            "type": "user",
            "timestamp": "2026-12-20T12:00:10Z",
            "content": "reordered-first prompt must survive",
        },
        {"$patch": {"orderIds": ["r3", "r2", "r1"]}},
        {"$rewindTo": "r2"},
    ]
    (chats_dir / "session-reorder.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in s3_records),
        encoding="utf-8",
    )

    out = tmp_path / "out"
    rc = scan_sessions.main(["--full", "--host", "h1", "--out-dir", str(out), "--workers", "1"])
    assert rc == 0

    inv = json.loads((out / "sessions_inventory.json").read_text(encoding="utf-8"))
    by_sid = {item["sid"]: item for item in inv}
    assert set(by_sid) == {"gem-batch", "gem-reorder"}
    assert by_sid["gem-batch"]["title"] == "Checkpoint summary"
    assert by_sid["gem-batch"]["new_steps"] == 2  # m1 and m2 only (m3 removed via removeIds)
    assert by_sid["gem-reorder"]["new_steps"] == 1  # r3 only (r2 and r1 rewound after orderIds)

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "checkpoint kept prompt" in inputs
    assert "removed by batch patch" not in inputs
    assert "cleared prompt before missing rewind target" not in inputs
    assert "reordered-first prompt must survive" in inputs
    assert "reordered-after prompt must be dropped" not in inputs
    assert "rewind anchor prompt must be dropped" not in inputs

    summary = (out / "summary.txt").read_text(encoding="utf-8")
    assert "batch patched tool error" in summary


def test_gemini_cli_incremental_cutoff_dedups_resumed_logs_against_older_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    cutoff_iso = "2026-12-20T10:00:00Z"
    cutoff_epoch = scan_sessions.parse_timestamp(cutoff_iso)[1]

    # Active project: older chat snapshot (mtime <= cutoff) + newer logs.json (mtime > cutoff).
    active_proj = home / ".gemini" / "tmp" / "active-proj"
    active_chats = active_proj / "chats"
    active_chats.mkdir(parents=True)
    old_chat = active_chats / "session-old.json"
    old_chat.write_text(
        json.dumps(
            {
                "sessionId": "gem-orig",
                "messages": [
                    {
                        "id": "m1",
                        "type": "user",
                        "timestamp": "2026-12-20T10:00:00Z",
                        "content": "already audited chat prompt",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    os.utime(old_chat, (cutoff_epoch, cutoff_epoch))

    logs_file = active_proj / "logs.json"
    logs_file.write_text(
        json.dumps(
            [
                {
                    "sessionId": "gem-resumed",
                    "messageId": 0,
                    "type": "user",
                    "timestamp": "2026-12-20T10:00:00.250Z",
                    "message": "already audited chat prompt",
                },
                {
                    "sessionId": "gem-new",
                    "messageId": 0,
                    "type": "user",
                    "timestamp": "2026-12-20T10:05:00Z",
                    "message": "genuinely new logs prompt",
                },
            ]
        ),
        encoding="utf-8",
    )
    newer_epoch = scan_sessions.parse_timestamp("2026-12-20T10:05:00Z")[1]
    os.utime(logs_file, (newer_epoch, newer_epoch))

    # Idle project: older chat file only, must still be skipped.
    idle_chats = home / ".gemini" / "tmp" / "idle-proj" / "chats"
    idle_chats.mkdir(parents=True)
    idle_chat = idle_chats / "session-idle.json"
    idle_chat.write_text(
        json.dumps(
            {
                "sessionId": "gem-idle",
                "messages": [
                    {
                        "id": "i1",
                        "type": "user",
                        "timestamp": "2026-12-19T10:00:00Z",
                        "content": "idle old prompt",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    old_epoch = scan_sessions.parse_timestamp("2026-12-19T10:00:00Z")[1]
    os.utime(idle_chat, (old_epoch, old_epoch))

    out = tmp_path / "out"
    rc = scan_sessions.main(
        ["--since", cutoff_iso, "--host", "h-gem", "--out-dir", str(out), "--workers", "1"]
    )
    assert rc == 0

    inv = json.loads((out / "sessions_inventory.json").read_text(encoding="utf-8"))
    assert [item["sid"] for item in inv] == ["gem-new"]

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "genuinely new logs prompt" in inputs
    assert "already audited chat prompt" not in inputs
    assert "idle old prompt" not in inputs

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["counts"]["discovered"] == 3
    assert report["counts"]["read"] == 2
    assert report["counts"]["skipped"] == 1
    assert report["counts"]["failed"] == 0


def test_codex_incremental_cutoff_preserves_total_steps_across_older_archive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    cutoff_iso = "2026-12-26T10:10:00Z"
    old_epoch = scan_sessions.parse_timestamp("2026-12-26T10:05:00Z")[1]
    new_epoch = scan_sessions.parse_timestamp("2026-12-26T10:15:00Z")[1]

    meta_event = {
        "timestamp": "2026-12-26T10:00:00Z",
        "type": "session_meta",
        "payload": {"id": "codex-inc-1", "cwd": f"{home}/prjs/dots", "source": "cli"},
    }
    hist_unique_event = {
        "timestamp": "2026-12-26T10:02:00Z",
        "type": "event_msg",
        "payload": {"type": "user_message", "message": "historical archived prompt"},
    }
    new_event = {
        "timestamp": "2026-12-26T10:15:00Z",
        "type": "event_msg",
        "payload": {"type": "user_message", "message": "post-cutoff active prompt"},
    }

    active_dir = home / ".codex" / "sessions" / "2026" / "12" / "26"
    arch_dir = home / ".codex" / "archived_sessions"
    active_dir.mkdir(parents=True)
    arch_dir.mkdir(parents=True)

    # Older archive (mtime <= cutoff) with different filename stem, sharing session_meta id.
    arch_file = arch_dir / "rollout-archived-copy.jsonl.gz"
    with gzip.open(arch_file, "wt", encoding="utf-8") as f:
        f.write(json.dumps(meta_event) + "\n" + json.dumps(hist_unique_event) + "\n")
    os.utime(arch_file, (old_epoch, old_epoch))

    # Active rollout (mtime > cutoff) with meta + new post-cutoff event.
    active_file = active_dir / "rollout-active-live.jsonl"
    active_file.write_text(
        json.dumps(meta_event) + "\n" + json.dumps(new_event) + "\n",
        encoding="utf-8",
    )
    os.utime(active_file, (new_epoch, new_epoch))

    # Unrelated older archive (mtime <= cutoff) must remain skipped.
    unrelated = arch_dir / "rollout-unrelated.jsonl.gz"
    with gzip.open(unrelated, "wt", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {
                    "timestamp": "2026-12-25T10:00:00Z",
                    "type": "session_meta",
                    "payload": {"id": "codex-other", "cwd": f"{home}/prjs/dots", "source": "cli"},
                }
            )
            + "\n"
        )
    os.utime(unrelated, (old_epoch, old_epoch))

    out = tmp_path / "out"
    rc = scan_sessions.main(
        ["--since", cutoff_iso, "--host", "h-codex", "--out-dir", str(out), "--workers", "2"]
    )
    assert rc == 0

    inv = json.loads((out / "sessions_inventory.json").read_text(encoding="utf-8"))
    assert len(inv) == 1
    assert inv[0]["sid"] == "codex-inc-1"
    assert inv[0]["kind"] == "continuation"
    assert inv[0]["total_steps"] == 3  # union of [meta, hist_unique, new]
    assert inv[0]["new_steps"] == 1

    inputs = (out / "root_user_inputs.txt").read_text(encoding="utf-8")
    assert "post-cutoff active prompt" in inputs
    assert "historical archived prompt" not in inputs

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["counts"] == {
        "discovered": 3,
        "read": 2,
        "skipped": 1,
        "failed": 0,
        "reconciled": 1,
    }


def test_invalid_utf8_in_valid_gzip_records_failure_retains_valid_lines_and_blocks_watermark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    arch_dir = home / ".codex" / "archived_sessions"
    arch_dir.mkdir(parents=True)

    # Valid gzip stream with line 1 valid UTF-8 JSON and line 2 invalid UTF-8 bytes inside JSON.
    line1 = (
        json.dumps(
            {
                "timestamp": "2026-12-26T10:00:00Z",
                "type": "event_msg",
                "payload": {"type": "user_message", "message": "valid utf8 prompt kept"},
            }
        ).encode("utf-8")
        + b"\n"
    )
    line2 = (
        b'{"timestamp":"2026-12-26T10:01:00Z","type":"event_msg",'
        b'"payload":{"type":"user_message","message":"bad-\xff-utf8"}}\n'
    )
    with gzip.open(arch_dir / "bad-utf8.jsonl.gz", "wb") as f:
        f.write(line1 + line2)

    wm = tmp_path / "watermark.json"
    initial_wm = {"last_audit_iso": "2026-12-10T00:00:00Z", "last_audit_ts": 1796860800.0}
    wm.write_text(json.dumps(initial_wm), encoding="utf-8")

    out = tmp_path / "out"
    rc = scan_sessions.main(
        [
            "--full",
            "--host",
            "utf8-host",
            "--out-dir",
            str(out),
            "--watermark-file",
            str(wm),
            "--save-watermark",
            "--workers",
            "1",
        ]
    )
    assert rc == 1
    assert json.loads(wm.read_text(encoding="utf-8")) == initial_wm

    report = json.loads((out / "host_report.json").read_text(encoding="utf-8"))
    assert report["status"] == "partial_failure"
    assert report["counts"]["discovered"] == 1
    assert report["counts"]["failed"] == 1
    assert report["counts"]["read"] == 0
    assert any("invalid UTF-8" in err["error"] for err in report["errors"])
    assert "valid utf8 prompt kept" in (out / "root_user_inputs.txt").read_text(encoding="utf-8")
