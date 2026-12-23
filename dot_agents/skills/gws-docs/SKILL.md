---
name: gws-docs
description: Manages bidirectional conversion between Markdown and Google Docs via gws and the Google Docs REST API. Creates documents, renders Markdown into styled Google Docs (headings, tables, code blocks, lists, inline formatting), and parses Google Docs (including multi-tab docs) back into Markdown. Use when reading, creating, formatting, or updating Google Docs.
---

# Google Docs Bidirectional Markdown Skill (`gws-docs`)

## Overview

`gws-docs` converts between **Markdown** and **Google Docs** via the `gws` CLI and the Google Docs REST API (`batchUpdate` / `get`), handling rate-limit retries (`429 Quota Exceeded`), request chunking, and multi-tab documents.

**Required CLI dependencies:** `python3`, `gws` (authenticated with Google Docs API scope).

**Optional enhancements:**

- `pylatexenc` for extended LaTeX math-to-Unicode conversion (falls back to built-in regex symbol replacements when absent).
- External `gdocs2` CLI (resolved via `GDOCS2_BIN` or `PATH`) for automatic tab creation/renaming during `<!-- TAB: ... -->` multi-tab rendering and applying an optional look JSON (`GDOCS2_LOOK_FILE`, `${XDG_CONFIG_HOME:-~/.config}/gdocs2/look.json`, or a sole `${XDG_CONFIG_HOME:-~/.config}/gdocs2/*.look.json`).

---

## Utility Script (`gdocs_builder.py`)

Run `~/.agents/skills/gws-docs/gdocs_builder.py` directly (do not load the script into context unless debugging AST conversion logic).

### 1. Read & Parse a Google Doc to Markdown

```bash
python3 ~/.agents/skills/gws-docs/gdocs_builder.py read <DOCUMENT_ID>
```

Outputs clean Markdown preserving headings, bold/italic/strikethrough/code spans, hyperlinks, nested lists, and tables (including `<!-- TAB: ... -->` dividers for multi-tab documents).

### 2. Validate Markdown AST Before Rendering (`parse`)

```bash
python3 ~/.agents/skills/gws-docs/gdocs_builder.py parse /path/to/content.md
```

Outputs the parsed AST segment JSON without modifying any remote Google Doc.

### 3. Render Markdown into a Google Doc (`render`)

Replaces document content by default, or appends when `--append` is passed:

```bash
# Replace existing document content with rendered Markdown
python3 ~/.agents/skills/gws-docs/gdocs_builder.py render <DOCUMENT_ID> /path/to/content.md

# Append rendered Markdown to the end of the document
python3 ~/.agents/skills/gws-docs/gdocs_builder.py render <DOCUMENT_ID> /path/to/content.md --append
```

Or stream Markdown via `stdin` (`-`):

```bash
cat << 'EOF' | python3 ~/.agents/skills/gws-docs/gdocs_builder.py render <DOCUMENT_ID> -
# Document Title
## Document Subtitle
*Status: Draft*

# 1. Section
- **Key finding:** Supporting detail with `inline_code` and [link](https://example.com)

| Column 1 | Column 2 |
| :--- | :--- |
| Value A | Value B |
EOF
```

### 4. Create a New Google Doc (`create`)

```bash
python3 ~/.agents/skills/gws-docs/gdocs_builder.py create "Document Title"
```

### 5. Clear a Google Doc (`clear`)

```bash
python3 ~/.agents/skills/gws-docs/gdocs_builder.py clear <DOCUMENT_ID>
```

---

## Validation Feedback Loop for Document Updates

When publishing or updating an important Google Doc, follow this plan-validate-execute loop:

```text
Document Update Progress:
- [ ] Step 1: Write Markdown draft to tmp/draft.md
- [ ] Step 2: Validate AST structure locally (run gdocs_builder.py parse tmp/draft.md)
- [ ] Step 3: Render into target Google Doc (run gdocs_builder.py render <DOC_ID> tmp/draft.md)
- [ ] Step 4: Read back and verify structure (run gdocs_builder.py read <DOC_ID>)
```

If Step 2 or Step 4 reveals malformed tables, unclosed code fences, or unintended heading levels, fix `tmp/draft.md` and re-run `render`.

---

## Supported Syntax & Styling Matrix

| Markdown Element                                 | Google Doc Element              | Visual Style / Attributes                                                                                                           |
| :----------------------------------------------- | :------------------------------ | :---------------------------------------------------------------------------------------------------------------------------------- |
| First `# Line`                                   | Document `TITLE`                | 26pt font, bold                                                                                                                     |
| `## Line` (under `# Title`, or standalone)       | `HEADING_1` / `HEADING_2`       | 20pt / 16pt section header                                                                                                          |
| `To:` / `From:` / `Case ID:` / `*Italic*` header | Metadata Block                  | Compact spacing, 10pt gray/bold-key metadata                                                                                        |
| `### Subtopic` .. `##### Detail`                 | `HEADING_2` .. `HEADING_4`      | 16pt / 14pt / 12pt subsection headers (or `##`..`####` w/o title)                                                                   |
| `- item` / `1. item` / `- [x] item`              | Bulleted / Numbered / Checklist | Nested list indentation and inline styles                                                                                           |
| ` ```lang ... ``` `                              | Fenced Code Block               | `Consolas` monospace, shaded box, left accent border                                                                                |
| `> quote`                                        | Blockquote                      | Indented italic paragraph with left border                                                                                          |
| `---`                                            | Horizontal Rule                 | Bottom paragraph border                                                                                                             |
| `\| Col 1 \| Col 2 \|`                           | Native `Table`                  | `#E8F0FE` header, `#DADCE0` 0.75pt borders, 6pt padding, proportional Pageless widths, pinned header row, blank-left vertical merge |
| `<!-- TAB: Name -->`                             | Multi-Tab Document              | Splits tabs, resolves cross-tab `#heading` / `#tab-*` anchors, manages tabs when `gdocs2` is available                              |

## Formatting Defaults & Schema Traps

- Default new or restyled Google Docs to **pageless** layout with readable font sizes (`>= 11pt` body, `>= 10pt` tables).
- Escape literal pipes (`\|`) inside backticked code in Markdown table cells so table rows do not split into extra columns during parsing or rendering.
- `gdocs2_find` does not accept a `"query"` field; use the schema-defined filter fields.
- `format_text` does not accept `"in_table_with"`; `insert_table_row` with a row quote must omit both `"in_table_with"` and `"row"`.
- `style_table` requires both `"row"` and `"column"`.
- `gws files export` does not accept `--download`; use `--format` and `--params`.
