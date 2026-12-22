"""Regression tests for dot_agents/skills/gws-docs/gdocs_builder.py."""

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

MODULE_PATH = Path(__file__).resolve().parents[1] / "dot_agents/skills/gws-docs/gdocs_builder.py"
SPEC = importlib.util.spec_from_file_location("gdocs_builder", MODULE_PATH)
gdocs = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(gdocs)


def test_utf16_inline_and_paragraph_offsets():
    clean, spans = gdocs.extract_inline_formatting("🚀 **bold** end")
    assert clean == "🚀 bold end"
    assert len(spans) == 1
    # '🚀' is 2 UTF-16 code units + ' ' (1) = 3; 'bold' is 4 -> [3, 7)
    assert spans[0]["start"] == 3
    assert spans[0]["end"] == 7


def test_render_markdown_utf16_paragraph_offsets(monkeypatch):
    batches = []
    docs_state = {
        "doc": {"body": {"content": [{"endIndex": 2}]}},
    }

    def fake_get_doc(doc_id):
        return docs_state["doc"]

    def fake_execute_batch(doc_id, reqs):
        batches.append(reqs)
        return {}

    monkeypatch.setattr(gdocs, "get_doc", fake_get_doc)
    monkeypatch.setattr(gdocs, "execute_batch", fake_execute_batch)

    gdocs.render_markdown("doc1", "🚀\n\n**bold**\n", clear=False)

    # First batch inserts text, second applies styles
    style_reqs = batches[1]
    bold_reqs = [
        r["updateTextStyle"]
        for r in style_reqs
        if "updateTextStyle" in r and r["updateTextStyle"]["textStyle"].get("bold")
    ]
    assert len(bold_reqs) == 1
    # insert_pos = 1; '🚀\n' is 3 UTF-16 code units -> bold paragraph starts at 4
    assert bold_reqs[0]["range"] == {"startIndex": 4, "endIndex": 8}


def test_render_ragged_table_and_bulleted_cell_spans(monkeypatch):
    # Simulate Google Docs responses for a 2x3 table with bulleted inline formatting
    # Table rows: [["Header A", "Header B", "Header C"], ["• **Alpha** one; • `beta` two"]]
    initial_doc = {"body": {"content": [{"endIndex": 2}]}}

    def make_table_doc(populated=False):
        if not populated:
            rows = []
            idx = 5
            for r in range(2):
                cells = []
                for c in range(3):
                    cells.append(
                        {
                            "content": [
                                {
                                    "paragraph": {
                                        "elements": [{"startIndex": idx, "endIndex": idx + 1}]
                                    }
                                }
                            ]
                        }
                    )
                    idx += 2
                rows.append({"tableCells": cells})
            return {"body": {"content": [{"startIndex": 4, "table": {"tableRows": rows}}]}}

        # Populated: cell (1, 0) has two paragraphs ("Alpha one\n" and "beta two\n")
        return {
            "body": {
                "content": [
                    {
                        "startIndex": 4,
                        "table": {
                            "tableRows": [
                                {
                                    "tableCells": [
                                        {
                                            "content": [
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {"startIndex": 5, "endIndex": 14}
                                                        ]
                                                    }
                                                }
                                            ]
                                        },
                                        {
                                            "content": [
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {"startIndex": 16, "endIndex": 25}
                                                        ]
                                                    }
                                                }
                                            ]
                                        },
                                        {
                                            "content": [
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {"startIndex": 27, "endIndex": 36}
                                                        ]
                                                    }
                                                }
                                            ]
                                        },
                                    ]
                                },
                                {
                                    "tableCells": [
                                        {
                                            "content": [
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {
                                                                "startIndex": 40,
                                                                "endIndex": 50,
                                                                "textRun": {
                                                                    "content": "Alpha one\n"
                                                                },
                                                            }
                                                        ]
                                                    }
                                                },
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {
                                                                "startIndex": 50,
                                                                "endIndex": 59,
                                                                "textRun": {
                                                                    "content": "beta two\n"
                                                                },
                                                            }
                                                        ]
                                                    }
                                                },
                                            ]
                                        },
                                        {
                                            "content": [
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {
                                                                "startIndex": 61,
                                                                "endIndex": 62,
                                                                "textRun": {"content": "\n"},
                                                            }
                                                        ]
                                                    }
                                                }
                                            ]
                                        },
                                        {
                                            "content": [
                                                {
                                                    "paragraph": {
                                                        "elements": [
                                                            {
                                                                "startIndex": 64,
                                                                "endIndex": 65,
                                                                "textRun": {"content": "\n"},
                                                            }
                                                        ]
                                                    }
                                                }
                                            ]
                                        },
                                    ]
                                },
                            ]
                        },
                    }
                ]
            }
        }

    doc_calls = iter(
        [initial_doc, make_table_doc(False), make_table_doc(True), make_table_doc(True)]
    )
    batches = []

    monkeypatch.setattr(gdocs, "get_doc", lambda _doc_id: next(doc_calls))
    monkeypatch.setattr(gdocs, "execute_batch", lambda _doc_id, reqs: batches.append(reqs) or {})

    md = "| Header A | Header B | Header C |\n| --- | --- | --- |\n| • **Alpha** one; • `beta` two |\n"
    gdocs.render_markdown("doc1", md, clear=False)

    insert_table_req = batches[0][0]["insertTable"]
    assert insert_table_req["rows"] == 2
    assert insert_table_req["columns"] == 3

    insert_texts = [r["insertText"]["text"] for r in batches[1]]
    assert "Alpha one\nbeta two\n" in insert_texts

    style_reqs = batches[2]
    # Body cell (1, 0) spans both paragraphs [40, 59) for 10pt fontSize
    body_font_ranges = [
        r["updateTextStyle"]["range"]
        for r in style_reqs
        if "updateTextStyle" in r
        and r["updateTextStyle"]["fields"] == "fontSize"
        and r["updateTextStyle"]["range"]["startIndex"] == 40
    ]
    assert body_font_ranges == [{"startIndex": 40, "endIndex": 59}]

    # Bold "Alpha" is in paragraph 0 [40, 45); code "beta" is in paragraph 1 [50, 54)
    inline_ranges = [
        (r["updateTextStyle"]["range"], r["updateTextStyle"]["fields"])
        for r in style_reqs
        if "updateTextStyle" in r
        and r["updateTextStyle"]["range"]["startIndex"] in (40, 50)
        and r["updateTextStyle"]["fields"] != "fontSize"
    ]
    assert ({"startIndex": 40, "endIndex": 45}, "bold") in inline_ranges
    assert any(rng == {"startIndex": 50, "endIndex": 54} for rng, _ in inline_ranges)


def test_get_doc_requests_tabs_content(monkeypatch):
    captured = {}

    monkeypatch.setattr(gdocs, "ensure_gws_available", lambda: None)

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"body": {"content": []}})
        stderr = ""

    def fake_run(cmd, **_kwargs):
        captured["cmd"] = cmd
        return FakeProc()

    monkeypatch.setattr(gdocs.subprocess, "run", fake_run)
    gdocs.get_doc("doc-123")
    params_idx = captured["cmd"].index("--params") + 1
    assert json.loads(captured["cmd"][params_idx]) == {
        "documentId": "doc-123",
        "includeTabsContent": True,
    }


def test_get_doc_unwraps_first_tab_body_when_top_level_body_absent(monkeypatch):
    monkeypatch.setattr(gdocs, "ensure_gws_available", lambda: None)
    payload = {
        "documentId": "doc-123",
        "tabs": [
            {
                "tabProperties": {"tabId": "t.0", "title": "Tab 1"},
                "documentTab": {
                    "body": {"content": [{"endIndex": 15}]},
                    "lists": {"kix.1": {"listProperties": {}}},
                },
            }
        ],
    }

    class FakeProc:
        returncode = 0
        stdout = json.dumps(payload)
        stderr = ""

    monkeypatch.setattr(gdocs.subprocess, "run", lambda _cmd, **_kw: FakeProc())
    doc = gdocs.get_doc("doc-123")
    assert doc["body"] == {"content": [{"endIndex": 15}]}
    assert doc["lists"] == {"kix.1": {"listProperties": {}}}
    assert doc["tabs"] == payload["tabs"]
    assert "_tab_id" not in doc

    batches = []
    monkeypatch.setattr(
        gdocs, "execute_batch", lambda doc_id, reqs, tab_id=None: batches.append((tab_id, reqs))
    )
    gdocs.clear_doc("doc-123")
    assert len(batches) == 1
    assert batches[0][0] is None
    assert batches[0][1][-1] == {
        "deleteContentRange": {"range": {"startIndex": 1, "endIndex": 14}}
    }


def test_read_doc_preserves_hr_and_multiparagraph_cells_and_tabs(monkeypatch):
    fake_doc = {
        "tabs": [
            {
                "tabProperties": {"title": "Overview"},
                "documentTab": {
                    "body": {
                        "content": [
                            {
                                "paragraph": {
                                    "paragraphStyle": {"namedStyleType": "TITLE"},
                                    "elements": [{"textRun": {"content": "Doc Title\n"}}],
                                }
                            },
                            {
                                "paragraph": {
                                    "paragraphStyle": {
                                        "borderBottom": {"width": {"magnitude": 1}}
                                    },
                                    "elements": [{"textRun": {"content": "\n"}}],
                                }
                            },
                            {
                                "table": {
                                    "tableRows": [
                                        {
                                            "tableCells": [
                                                {
                                                    "content": [
                                                        {
                                                            "paragraph": {
                                                                "elements": [
                                                                    {
                                                                        "textRun": {
                                                                            "content": "Col A\n"
                                                                        }
                                                                    }
                                                                ]
                                                            }
                                                        }
                                                    ]
                                                }
                                            ]
                                        },
                                        {
                                            "tableCells": [
                                                {
                                                    "content": [
                                                        {
                                                            "paragraph": {
                                                                "bullet": {"listId": "l1"},
                                                                "elements": [
                                                                    {
                                                                        "textRun": {
                                                                            "content": "First\n"
                                                                        }
                                                                    }
                                                                ],
                                                            }
                                                        },
                                                        {
                                                            "paragraph": {
                                                                "bullet": {"listId": "l1"},
                                                                "elements": [
                                                                    {
                                                                        "textRun": {
                                                                            "content": "Second\n"
                                                                        }
                                                                    }
                                                                ],
                                                            }
                                                        },
                                                    ]
                                                }
                                            ]
                                        },
                                    ]
                                }
                            },
                        ]
                    }
                },
            }
        ]
    }
    monkeypatch.setattr(gdocs, "get_doc", lambda _doc_id: fake_doc)
    md = gdocs.read_doc("doc-123")
    assert "<!-- TAB: Overview -->" in md
    assert "---" in md
    assert "| • First; • Second |" in md


def test_tab_id_injection_and_resolution(monkeypatch):
    reqs = [
        {"insertText": {"location": {"index": 1}, "text": "hello\n"}},
        {
            "updateTextStyle": {
                "range": {"startIndex": 1, "endIndex": 6},
                "textStyle": {"bold": True},
                "fields": "bold",
            }
        },
        {"updateDocumentStyle": {"documentStyle": {}, "fields": "marginTop"}},
    ]
    injected = gdocs._inject_tab_id(reqs, "t.abc")
    assert injected[0]["insertText"]["location"]["tabId"] == "t.abc"
    assert injected[1]["updateTextStyle"]["range"]["tabId"] == "t.abc"
    assert injected[2]["updateDocumentStyle"]["tabId"] == "t.abc"

    monkeypatch.setattr(gdocs, "ensure_gws_available", lambda: None)
    tabs_payload = {
        "tabs": [
            {
                "tabProperties": {"tabId": "t.1", "title": "Overview"},
                "documentTab": {"body": {"content": [{"endIndex": 2}]}},
                "childTabs": [
                    {
                        "tabProperties": {"tabId": "t.2", "title": "Details"},
                        "documentTab": {"body": {"content": [{"endIndex": 5}]}},
                    }
                ],
            }
        ]
    }

    class FakeProc:
        returncode = 0
        stdout = json.dumps(tabs_payload)
        stderr = ""

    monkeypatch.setattr(gdocs.subprocess, "run", lambda _cmd, **_kw: FakeProc())
    resolved = gdocs.get_doc("doc-1", tab_id="Details")
    assert resolved["_tab_id"] == "t.2"
    assert resolved["body"]["content"][-1]["endIndex"] == 5


def test_render_markdown_splits_tabs_and_passes_tab_id(monkeypatch):
    calls = []

    def fake_get_doc(doc_id, tab_id=None):
        return {
            "body": {"content": [{"endIndex": 2}]},
            "_tab_id": "t.1" if tab_id == "Tab One" else "t.2",
        }

    def fake_execute_batch(doc_id, reqs, tab_id=None):
        calls.append((tab_id, reqs))
        return {}

    monkeypatch.setattr(gdocs, "get_doc", fake_get_doc)
    monkeypatch.setattr(gdocs, "execute_batch", fake_execute_batch)

    md = "<!-- TAB: Tab One -->\n\nAlpha\n\n---\n\n<!-- TAB: Tab Two -->\n\nBeta\n"
    gdocs.render_markdown("doc-1", md, clear=False)

    tab_ids = [tid for tid, _ in calls]
    assert "t.1" in tab_ids
    assert "t.2" in tab_ids


def test_compute_pageless_column_widths_invariants():
    assert gdocs._compute_pageless_column_widths([]) == []
    assert gdocs._compute_pageless_column_widths([["Only"]]) == [850.0]

    two_col = [
        ["#", "Detailed Description"],
        [
            "1",
            "Long narrative explaining root cause, mitigation steps, and verification details.",
        ],
    ]
    w2 = gdocs._compute_pageless_column_widths(two_col)
    assert len(w2) == 2
    assert sum(w2) == pytest.approx(850.0, abs=0.1)
    assert all(w > 0 for w in w2)
    assert w2[0] < w2[1]
    assert w2[0] < 425.0

    # Small total_width must stay strictly positive rather than subtracting a hardcoded 240pt.
    w2_small = gdocs._compute_pageless_column_widths(two_col, total_width=200.0)
    assert len(w2_small) == 2
    assert sum(w2_small) == pytest.approx(200.0, abs=0.1)
    assert all(w > 0 for w in w2_small)

    six_col = [
        ["ID", "Step", "Owner", "Status", "Action Description", "Verification Evidence"],
        [
            "1",
            "Prep",
            "ops",
            "PASS",
            "Validate configuration rollout across primary clusters before shifting live traffic.",
            "All readiness probes and synthetic checks stayed green for 15 minutes.",
        ],
    ]
    w6 = gdocs._compute_pageless_column_widths(six_col)
    assert len(w6) == 6
    assert sum(w6) == pytest.approx(850.0, abs=0.1)
    assert all(w > 0 for w in w6)
    assert w6[0] < 850.0 / 6
    assert w6[4] > 850.0 / 6

    seven_col = [
        ["#", "Ref", "Env", "Tier", "Flag", "Rationale", "Notes"],
        [
            "1",
            "R1",
            "prod",
            "1",
            "ON",
            "Enable bounded retry backoff to prevent cascading saturation during brief outages.",
            "Reviewed",
        ],
    ]
    w7 = gdocs._compute_pageless_column_widths(seven_col)
    assert len(w7) == 7
    assert sum(w7) == pytest.approx(850.0, abs=0.1)
    assert all(w > 0 for w in w7)
    assert w7[0] < w7[5]
    assert w7[5] > 850.0 / 7

    ragged = [["A", "B"], ["x", "wide column prose here", "extra"]]
    wr = gdocs._compute_pageless_column_widths(ragged)
    assert len(wr) == 3
    assert sum(wr) == pytest.approx(850.0, abs=0.1)
    assert all(w > 0 for w in wr)

    empty = [["", ""]]
    we = gdocs._compute_pageless_column_widths(empty)
    assert len(we) == 2
    assert sum(we) == pytest.approx(850.0, abs=0.1)
    assert all(w > 0 for w in we)


def test_vertical_table_merges_and_rich_table_requests(monkeypatch):
    assert gdocs._compute_vertical_table_merges([["A", "B"], ["1", "2"]]) == []

    rows = [
        ["Group", "Item", "Detail"],
        ["Alpha", "Sub 1", "First detail"],
        ["", "", "Second detail"],
        ["", "Sub 2", "Third detail"],
        ["Beta", "Sub 3", "Separate group"],
    ]
    assert gdocs._compute_vertical_table_merges(rows) == [
        (1, 0, 3, 1),
        (1, 1, 2, 1),
    ]

    initial_doc = {"body": {"content": [{"endIndex": 2}]}}

    def make_table_doc():
        idx = 5
        t_rows = []
        for _ in range(5):
            cells = []
            for _ in range(3):
                cells.append(
                    {
                        "content": [
                            {
                                "paragraph": {
                                    "elements": [{"startIndex": idx, "endIndex": idx + 2}]
                                }
                            }
                        ]
                    }
                )
                idx += 3
            t_rows.append({"tableCells": cells})
        return {"body": {"content": [{"startIndex": 4, "table": {"tableRows": t_rows}}]}}

    doc_calls = iter(
        [initial_doc, make_table_doc(), make_table_doc(), make_table_doc(), make_table_doc()]
    )
    batches = []
    monkeypatch.setattr(gdocs, "get_doc", lambda _doc_id: next(doc_calls))
    monkeypatch.setattr(gdocs, "execute_batch", lambda _doc_id, reqs: batches.append(reqs) or {})

    md = (
        "| Group | Item | Detail |\n"
        "| --- | --- | --- |\n"
        "| Alpha | Sub 1 | First detail |\n"
        "| | | Second detail |\n"
        "| | Sub 2 | Third detail |\n"
        "| Beta | Sub 3 | Separate group |"
    )
    gdocs.render_markdown("doc1", md, clear=False)

    style_reqs = batches[2]
    cell_style = [
        r["updateTableCellStyle"]
        for r in style_reqs
        if "updateTableCellStyle" in r
        and "borderTop" in r["updateTableCellStyle"]["tableCellStyle"]
    ]
    assert len(cell_style) == 1
    st = cell_style[0]["tableCellStyle"]
    for side in ("paddingTop", "paddingBottom", "paddingLeft", "paddingRight"):
        assert st[side] == {"magnitude": 6.0, "unit": "PT"}
    expected_border = {
        "color": {"color": {"rgbColor": {"red": 0.855, "green": 0.863, "blue": 0.878}}},
        "width": {"magnitude": 0.75, "unit": "PT"},
        "dashStyle": "SOLID",
    }
    for side in ("borderTop", "borderBottom", "borderLeft", "borderRight"):
        assert st[side] == expected_border

    assert any(
        r.get("pinTableHeaderRows")
        == {"tableStartLocation": {"index": 4}, "pinnedHeaderRowsCount": 1}
        for r in style_reqs
    )

    col_reqs = [
        r["updateTableColumnProperties"] for r in style_reqs if "updateTableColumnProperties" in r
    ]
    widths = [r["tableColumnProperties"]["width"]["magnitude"] for r in col_reqs]
    assert len(widths) == 3
    assert sum(widths) == pytest.approx(850.0, abs=0.1)

    merge_batch = batches[3]
    assert [next(iter(r)) for r in merge_batch] == [
        "updateTableCellStyle",
        "mergeTableCells",
        "updateTableCellStyle",
        "mergeTableCells",
    ]
    assert merge_batch[0]["updateTableCellStyle"]["tableCellStyle"] == {
        "contentAlignment": "MIDDLE"
    }
    assert merge_batch[1]["mergeTableCells"]["tableRange"]["rowSpan"] == 3
    assert merge_batch[3]["mergeTableCells"]["tableRange"]["rowSpan"] == 2
    assert (
        merge_batch[3]["mergeTableCells"]["tableRange"]["tableCellLocation"]["columnIndex"] == 1
    )


def test_parse_table_preserves_escaped_pipes():
    segs = gdocs.parse_markdown_to_segments("| A | B |\n| --- | --- |\n| x \\| y | z |\n")
    assert segs == [{"type": "table", "rows": [["A", "B"], ["x | y", "z"]]}]


def test_apply_material_theme_pageless_and_optional_look_resolution(
    tmp_path, monkeypatch, capsys
):
    fake_home = tmp_path / "home"
    cfg_dir = fake_home / ".config" / "gdocs2"
    cfg_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("GDOCS2_BIN", raising=False)
    monkeypatch.delenv("GDOCS2_LOOK_FILE", raising=False)

    # Sole *.look.json is picked automatically when look.json is absent.
    sole_look = cfg_dir / "custom.look.json"
    sole_look.write_text("{}", encoding="utf-8")
    assert gdocs._resolve_gdocs2_look_file() == str(sole_look)

    # Ambiguous multiple *.look.json files return None.
    other_look = cfg_dir / "other.look.json"
    other_look.write_text("{}", encoding="utf-8")
    assert gdocs._resolve_gdocs2_look_file() is None

    # look.json takes precedence over multiple *.look.json files when XDG_CONFIG_HOME is unset.
    default_look = cfg_dir / "look.json"
    default_look.write_text("{}", encoding="utf-8")
    assert gdocs._resolve_gdocs2_look_file() == str(default_look)

    # XDG_CONFIG_HOME takes precedence over ~/.config when set.
    xdg_dir = tmp_path / "xdg"
    xdg_look = xdg_dir / "gdocs2" / "look.json"
    xdg_look.parent.mkdir(parents=True)
    xdg_look.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    assert gdocs._resolve_gdocs2_look_file() == str(xdg_look)

    # Explicit env override wins, and missing env target returns None instead of falling back.
    env_look = tmp_path / "explicit.look.json"
    env_look.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GDOCS2_LOOK_FILE", str(env_look))
    assert gdocs._resolve_gdocs2_look_file() == str(env_look)
    monkeypatch.setenv("GDOCS2_LOOK_FILE", str(tmp_path / "missing.look.json"))
    assert gdocs._resolve_gdocs2_look_file() is None
    monkeypatch.setenv("GDOCS2_LOOK_FILE", str(env_look))

    # GDOCS2_BIN expands ~ and resolves bare command names via PATH.
    tilde_bin = fake_home / "bin" / "gdocs2"
    tilde_bin.parent.mkdir(parents=True)
    tilde_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tilde_bin.chmod(tilde_bin.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GDOCS2_BIN", "~/bin/gdocs2")
    assert gdocs._resolve_gdocs2_bin() == str(tilde_bin)

    path_bin = tmp_path / "bin" / "my-gdocs2"
    path_bin.parent.mkdir(parents=True)
    path_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path_bin.chmod(path_bin.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(path_bin.parent))
    monkeypatch.setenv("GDOCS2_BIN", "my-gdocs2")
    assert gdocs._resolve_gdocs2_bin() == str(path_bin)

    monkeypatch.setenv("GDOCS2_BIN", str(tmp_path / "missing-gdocs2"))
    assert not gdocs._is_executable_file(gdocs._resolve_gdocs2_bin())

    fake_bin = tmp_path / "gdocs2"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GDOCS2_BIN", str(fake_bin))

    batch_calls = []
    retry_calls = []

    def fake_execute_batch(doc_id, reqs, tab_id=None):
        batch_calls.append((doc_id, reqs, tab_id))
        if tab_id is not None:
            raise RuntimeError("tabId unsupported for documentFormat")
        return {}

    def fake_run_gdocs2(args):
        retry_calls.append(args)
        raise gdocs.subprocess.CalledProcessError(1, args, output="", stderr="look failed")

    monkeypatch.setattr(gdocs, "execute_batch", fake_execute_batch)
    monkeypatch.setattr(gdocs, "_run_gdocs2_with_retry", fake_run_gdocs2)

    gdocs.apply_material_theme("doc-1", tab_id="t.1")

    assert len(batch_calls) == 2
    assert batch_calls[0][2] == "t.1"
    assert batch_calls[1][2] is None
    assert batch_calls[1][1][0]["updateDocumentStyle"]["documentStyle"] == {
        "documentFormat": {"documentMode": "PAGELESS"}
    }
    assert retry_calls == [[str(fake_bin), "look", "doc-1", str(env_look), "--tab", "t.1"]]
    assert "gdocs2 look returned 1: look failed" in capsys.readouterr().err

    # Non-tabId failures (including unrelated errors mentioning "cannot") must propagate.
    batch_calls.clear()

    def fake_quota_error(doc_id, reqs, tab_id=None):
        batch_calls.append((doc_id, reqs, tab_id))
        raise RuntimeError("Failed execute_batch after retries")

    monkeypatch.setattr(gdocs, "execute_batch", fake_quota_error)
    with pytest.raises(RuntimeError, match="Failed execute_batch after retries"):
        gdocs.apply_material_theme("doc-1", tab_id="t.1")
    assert len(batch_calls) == 1

    batch_calls.clear()

    def fake_missing_tab_error(doc_id, reqs, tab_id=None):
        batch_calls.append((doc_id, reqs, tab_id))
        raise RuntimeError("Cannot find tab with tabId t.999")

    monkeypatch.setattr(gdocs, "execute_batch", fake_missing_tab_error)
    with pytest.raises(RuntimeError, match="Cannot find tab with tabId t.999"):
        gdocs.apply_material_theme("doc-1", tab_id="t.999")
    assert len(batch_calls) == 1

    # When GDOCS2_BIN is absent and not on PATH, _run_gdocs2_with_retry is skipped.
    retry_calls.clear()
    monkeypatch.setattr(gdocs, "execute_batch", fake_execute_batch)
    monkeypatch.delenv("GDOCS2_BIN", raising=False)
    monkeypatch.setattr(gdocs.shutil, "which", lambda _name: None)
    gdocs.apply_material_theme("doc-1")
    assert retry_calls == []


def test_apply_material_theme_retries_gdocs2_look_on_429(tmp_path, monkeypatch):
    fake_bin = tmp_path / "gdocs2"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
    look_file = tmp_path / "look.json"
    look_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GDOCS2_BIN", str(fake_bin))
    monkeypatch.setenv("GDOCS2_LOOK_FILE", str(look_file))
    monkeypatch.setattr(gdocs, "execute_batch", lambda *_args, **_kw: {})
    monkeypatch.setattr(gdocs.time, "sleep", lambda _secs: None)

    attempts = []

    class FakeProc:
        def __init__(self, rc, stderr=""):
            self.returncode = rc
            self.stdout = ""
            self.stderr = stderr

    def fake_run(cmd, **_kw):
        attempts.append(cmd)
        if len(attempts) == 1:
            return FakeProc(1, "429 Quota exceeded")
        return FakeProc(0)

    monkeypatch.setattr(gdocs.subprocess, "run", fake_run)
    gdocs.apply_material_theme("doc-1", tab_id="t.1")
    assert len(attempts) == 2
    assert attempts[0] == [str(fake_bin), "look", "doc-1", str(look_file), "--tab", "t.1"]


def test_multitab_split_anchors_and_link_targets(tmp_path, monkeypatch):
    md = "<!-- TAB: Summary -->\n\nIntro\n\n---\n\n<!-- TAB: Findings -->\n\n## F1 Root Cause\n"
    assert gdocs._split_markdown_tabs(md) == [
        ("Summary", "Intro"),
        ("Findings", "## F1 Root Cause"),
    ]
    assert gdocs._split_markdown_tabs("No tabs here") is None

    assert gdocs._build_link_target("#__gdoc_heading__:t.2:h.9") == {
        "heading": {"id": "h.9", "tabId": "t.2"}
    }
    assert gdocs._build_link_target("#__gdoc_tab__:t.2") == {"tabId": "t.2"}
    assert gdocs._build_link_target("#unresolved") is None
    assert gdocs._build_link_target("https://example.com") == {"url": "https://example.com"}

    # Unresolved #slug links emit no invalid Link.url style.
    clean_unres, spans_unres = gdocs.extract_inline_formatting("See [details](#missing)")
    assert clean_unres == "See details"
    assert spans_unres == []

    # Round-trip internal heading/tab links in format_text_run.
    h_run = {
        "textRun": {
            "content": "See F1",
            "textStyle": {"link": {"heading": {"id": "h.9", "tabId": "t.2"}}},
        }
    }
    t_run = {
        "textRun": {
            "content": "Open Tab",
            "textStyle": {"link": {"tabId": "t.2"}},
        }
    }
    assert gdocs.format_text_run(h_run) == "[See F1](#__gdoc_heading__:t.2:h.9)"
    assert gdocs.format_text_run(t_run) == "[Open Tab](#__gdoc_tab__:t.2)"

    # UTF-16 offset stays accurate when an emoji precedes an internal heading link.
    clean, spans = gdocs.extract_inline_formatting("🚀 [F1](#__gdoc_heading__:t.2:h.9)")
    assert clean == "🚀 F1"
    assert spans[0]["start"] == 3
    assert spans[0]["end"] == 5
    assert spans[0]["textStyle"]["link"] == {"heading": {"id": "h.9", "tabId": "t.2"}}

    # _ensure_doc_tabs renames default "Tab 1" and creates missing tabs when gdocs2 exists.
    fake_bin = tmp_path / "gdocs2"
    fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("GDOCS2_BIN", str(fake_bin))

    doc_states = iter(
        [
            {"tabs": [{"tabProperties": {"tabId": "t.1", "title": "Tab 1"}}]},
            {"tabs": [{"tabProperties": {"tabId": "t.1", "title": "Summary"}}]},
            {
                "tabs": [
                    {"tabProperties": {"tabId": "t.1", "title": "Summary"}},
                    {"tabProperties": {"tabId": "t.2", "title": "Findings"}},
                ]
            },
        ]
    )
    tab_cmds = []
    monkeypatch.setattr(gdocs, "get_doc", lambda _doc_id: next(doc_states))
    monkeypatch.setattr(
        gdocs, "_run_gdocs2_with_retry", lambda args: tab_cmds.append(args) or None
    )
    assert gdocs._ensure_doc_tabs("doc-1", ["Summary", "Findings", "Findings"]) == {
        "Summary": "t.1",
        "Findings": "t.2",
    }
    assert tab_cmds == [
        [str(fake_bin), "tabs", "doc-1", "--rename", "t.1", "--title", "Summary"],
        [str(fake_bin), "tabs", "doc-1", "--create", "Findings"],
    ]

    # Second-pass anchor linking resolves same-tab, forward, and cross-tab links from
    # post-render heading IDs only, skips deleted pre-clear headings, and leaves code untouched.
    pre_clear_doc = {
        "tabs": [
            {
                "tabProperties": {"tabId": "t.1", "title": "Summary"},
                "documentTab": {
                    "body": {
                        "content": [
                            {
                                "paragraph": {
                                    "paragraphStyle": {"headingId": "h.old"},
                                    "elements": [{"textRun": {"content": "Old Heading\n"}}],
                                }
                            }
                        ]
                    }
                },
            },
            {
                "tabProperties": {"tabId": "t.2", "title": "Findings"},
                "documentTab": {"body": {"content": []}},
            },
            {
                "tabProperties": {"tabId": "t.3", "title": "Appendix"},
                "documentTab": {"body": {"content": []}},
            },
        ]
    }
    post_render_doc = {
        "tabs": [
            {
                "tabProperties": {"tabId": "t.1", "title": "Summary"},
                "documentTab": {
                    "body": {
                        "content": [
                            {
                                "paragraph": {
                                    "paragraphStyle": {"headingId": "h.sum"},
                                    "elements": [{"textRun": {"content": "Summary\n"}}],
                                }
                            }
                        ]
                    }
                },
            },
            {
                "tabProperties": {"tabId": "t.2", "title": "Findings"},
                "documentTab": {
                    "body": {
                        "content": [
                            {
                                "paragraph": {
                                    "paragraphStyle": {"headingId": "h.f1"},
                                    "elements": [{"textRun": {"content": "F1 Root Cause\n"}}],
                                }
                            }
                        ]
                    }
                },
            },
            {
                "tabProperties": {"tabId": "t.3", "title": "Appendix"},
                "documentTab": {
                    "body": {
                        "content": [
                            {
                                "paragraph": {
                                    "paragraphStyle": {"headingId": "h.app"},
                                    "elements": [{"textRun": {"content": "Appendix A\n"}}],
                                }
                            }
                        ]
                    }
                },
            },
        ]
    }
    tab_bodies = {"t.1": [], "t.2": [], "t.3": []}
    batches_by_tab = []

    def fake_get_doc(doc_id, tab_id=None):
        if tab_id is not None:
            for tid, title, _tdict in gdocs._flatten_tabs(pre_clear_doc["tabs"]):
                if tid == tab_id or title == tab_id:
                    if tid == "t.3" and any("insertTable" in r for r in tab_bodies["t.3"]):
                        return {
                            "body": {
                                "content": [
                                    {
                                        "startIndex": 12,
                                        "table": {
                                            "tableRows": [
                                                {
                                                    "tableCells": [
                                                        {
                                                            "content": [
                                                                {
                                                                    "paragraph": {
                                                                        "elements": [
                                                                            {
                                                                                "startIndex": 20,
                                                                                "endIndex": 24,
                                                                            }
                                                                        ]
                                                                    }
                                                                }
                                                            ]
                                                        }
                                                    ]
                                                },
                                                {
                                                    "tableCells": [
                                                        {
                                                            "content": [
                                                                {
                                                                    "paragraph": {
                                                                        "elements": [
                                                                            {
                                                                                "startIndex": 30,
                                                                                "endIndex": 33,
                                                                            }
                                                                        ]
                                                                    }
                                                                }
                                                            ]
                                                        }
                                                    ]
                                                },
                                            ]
                                        },
                                    }
                                ]
                            },
                            "_tab_id": tid,
                            "_tab_title": title,
                        }
                    return {
                        "body": {"content": [{"endIndex": 2}]},
                        "_tab_id": tid,
                        "_tab_title": title,
                    }
        return post_render_doc if all(tab_bodies.values()) else pre_clear_doc

    def fake_execute_batch(doc_id, reqs, tab_id=None):
        batches_by_tab.append((tab_id, reqs))
        if tab_id in tab_bodies:
            tab_bodies[tab_id].extend(reqs)
        return {}

    monkeypatch.delenv("GDOCS2_BIN", raising=False)
    monkeypatch.setattr(gdocs.shutil, "which", lambda _name: None)
    monkeypatch.setattr(gdocs, "get_doc", fake_get_doc)
    monkeypatch.setattr(gdocs, "execute_batch", fake_execute_batch)
    monkeypatch.setattr(gdocs, "clear_doc", lambda *_args, **_kw: None)
    monkeypatch.setattr(gdocs, "apply_material_theme", lambda *_args, **_kw: None)

    gdocs.render_multitab_markdown(
        "doc-1",
        [
            (
                "Summary",
                "## Summary\n[self](#summary) [f1](#f1) [old](#old-heading) [tab](#tab-findings) [none](#missing)",
            ),
            (
                "Findings",
                "## F1 Root Cause\n[app](#appendix-a) `[lit](#f1)`\n\n```md\nSee [code](#f1)\n```",
            ),
            ("Appendix", "## Appendix A\n\n| Ref |\n| --- |\n| [F1](#f1) |"),
        ],
        clear=True,
    )

    # Pass 1 must not send any invalid {"url": "#..."} links.
    for _, reqs in batches_by_tab:
        for req in reqs:
            link = req.get("updateTextStyle", {}).get("textStyle", {}).get("link")
            if link:
                assert not str(link.get("url", "")).startswith("#")

    link_updates = {}
    for tid, reqs in batches_by_tab:
        if all("updateTextStyle" in r for r in reqs):
            links = [
                (
                    r["updateTextStyle"]["range"]["startIndex"],
                    r["updateTextStyle"]["range"]["endIndex"],
                    r["updateTextStyle"]["textStyle"]["link"],
                )
                for r in reqs
                if "link" in r["updateTextStyle"]["textStyle"]
            ]
            if links:
                link_updates.setdefault(tid, []).extend(links)

    assert link_updates["t.1"] == [
        (9, 13, {"heading": {"id": "h.sum", "tabId": "t.1"}}),
        (14, 16, {"heading": {"id": "h.f1", "tabId": "t.2"}}),
        (21, 24, {"tabId": "t.2"}),
    ]
    assert link_updates["t.2"] == [
        (15, 18, {"heading": {"id": "h.app", "tabId": "t.3"}}),
    ]
    assert link_updates["t.3"] == [
        (30, 32, {"heading": {"id": "h.f1", "tabId": "t.2"}}),
    ]


def test_clean_latex_import_error_fallback_and_utf16_offsets(monkeypatch):
    # Force ImportError on pylatexenc and reload the module from disk.
    monkeypatch.setitem(sys.modules, "pylatexenc", None)
    monkeypatch.setitem(sys.modules, "pylatexenc.latex2text", None)
    spec = importlib.util.spec_from_file_location("gdocs_builder_fallback", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    fallback = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fallback)

    assert fallback._LATEX_CONVERTER is None
    assert (
        fallback.clean_latex_symbols(r"A $\to$ B $\leq$ C $\approx$ D and `$\to$` plus E \to F")
        == "A → B ≤ C ≈ D and `$\\to$` plus E → F"
    )
    clean, spans = fallback.extract_inline_formatting(r"🚀 $\to$ **ok**")
    assert clean == "🚀 → ok"
    # '🚀' (2) + ' ' (1) + '→' (1) + ' ' (1) = 5; 'ok' = [5, 7)
    assert spans[0]["start"] == 5
    assert spans[0]["end"] == 7


def test_clean_latex_with_pylatexenc_if_installed():
    if gdocs._LATEX_CONVERTER is None:
        pytest.skip("pylatexenc not installed in this environment")
    assert gdocs.clean_latex_symbols(r"$\frac{a}{b}$ and `$\frac{c}{d}$`") == (
        "a / b and `$\\frac{c}{d}$`"
    )
    assert gdocs.clean_latex_symbols(r"$\frac{a+b}{c}$") == "(a+b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{a+ b}{c}$") == "(a+ b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{a +b}{c}$") == "(a +b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{a}{b+c}$") == "a / (b+c)"
    assert gdocs.clean_latex_symbols(r"$\frac{a-b}{x-1}$") == "(a-b) / (x-1)"
    assert gdocs.clean_latex_symbols(r"$\frac{a- b}{c}$") == "(a- b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{a -b}{c}$") == "(a -b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{a}{b/c}$") == "a / (b/c)"
    assert gdocs.clean_latex_symbols(r"$\frac{a/ b}{c}$") == "(a/ b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{a /b}{c}$") == "(a /b) / c"
    assert gdocs.clean_latex_symbols(r"$\frac{-x}{y}$") == "-x / y"
    assert gdocs.clean_latex_symbols(r"$\frac{\text{rate-limit}}{n}$") == "rate-limit / n"
    assert gdocs.clean_latex_symbols(r"$x^2 + y_1 = 0$") == "x² + y₁ = 0"
    assert gdocs.clean_latex_symbols("Costs $100 to $200 today") == "Costs $100 to $200 today"


def test_needs_frac_parens_unspaced_and_hyphenated():
    assert gdocs._needs_frac_parens("a+b") is True
    assert gdocs._needs_frac_parens("a + b") is True
    assert gdocs._needs_frac_parens("a+ b") is True
    assert gdocs._needs_frac_parens("a +b") is True
    assert gdocs._needs_frac_parens("a-b") is True
    assert gdocs._needs_frac_parens("a- b") is True
    assert gdocs._needs_frac_parens("a -b") is True
    assert gdocs._needs_frac_parens("x-1") is True
    assert gdocs._needs_frac_parens("a/b") is True
    assert gdocs._needs_frac_parens("a/ b") is True
    assert gdocs._needs_frac_parens("a /b") is True
    assert gdocs._needs_frac_parens("-x") is False
    assert gdocs._needs_frac_parens("+x") is False
    assert gdocs._needs_frac_parens("rate-limit") is False
    assert gdocs._needs_frac_parens("(a+b)") is False
