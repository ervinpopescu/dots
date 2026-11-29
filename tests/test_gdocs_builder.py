"""Regression tests for dot_agents/skills/gws-docs/gdocs_builder.py."""

import importlib.util
import json
from pathlib import Path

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
