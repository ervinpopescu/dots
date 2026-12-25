"""Tests for dot_agents/skills/session-audit/scripts/scan_sessions.py."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys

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
    assert scan_sessions.worker(("claude", "claude", "vanished", missing, 0.0)) == {
        "new_steps": 0
    }
    assert scan_sessions.worker(("gemini", "store", "vanished", missing, 0.0)) == {"new_steps": 0}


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
