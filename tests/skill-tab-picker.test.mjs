import assert from "node:assert/strict";
import test from "node:test";
import skillTabPicker, {
  extractSkillTokenBeforeCursor,
  fallbackVisibleWidth,
  filterSkills,
  SkillPickerOverlay,
} from "../dot_pi/private_agent/extensions/skill-tab-picker.ts";

const SAMPLE_SKILLS = [
  { name: "ponytail", description: "Manage parallel feature worktrees" },
  {
    name: "code-review",
    description: "Review diffs for correctness and style",
  },
  { name: "grill-me", description: "Stress-test design assumptions (pny)" },
  { name: "learn", description: "Distill lessons from recent sessions" },
  { name: "ship-swarm", description: "Run release checks and land changes" },
];

function createMockTheme() {
  return {
    fg: (_token, text) => text,
    bg: (_token, text) => text,
    bold: (text) => text,
  };
}

function createMockTui(rows = 24) {
  let renders = 0;
  return {
    terminal: { rows, columns: 100 },
    requestRender() {
      renders += 1;
    },
    get renderCount() {
      return renders;
    },
  };
}

function createMockKeybindings(overrides = {}) {
  return {
    matches(data, action) {
      if (overrides[action]) {
        return overrides[action](data);
      }
      if (action === "tui.input.tab") return data === "\t";
      if (action === "tui.select.up") return data === "\x1b[A";
      if (action === "tui.select.down") return data === "\x1b[B";
      if (action === "tui.select.pageUp") return data === "\x1b[5~";
      if (action === "tui.select.pageDown") return data === "\x1b[6~";
      if (action === "tui.select.confirm") return data === "\r";
      if (action === "tui.select.cancel")
        return data === "\x1b" || data === "\x03";
      if (action === "tui.editor.deleteCharBackward") return data === "\x7f";
      if (action === "tui.editor.deleteToLineStart") return data === "\x15";
      if (action === "tui.editor.deleteWordBackward") return data === "\x17";
      return false;
    },
  };
}

function createMockEditorClass() {
  return class MockCustomEditor {
    constructor(tui, theme, keybindings, options) {
      this.tui = tui;
      this.theme = theme;
      this.keybindings = keybindings;
      this.options = options;
      this.lines = [""];
      this.cursor = { line: 0, col: 0 };
      this.showingAutocomplete = false;
      this.forwardedInputs = [];
      this.history = [];
      this.actionHandlers = new Map();
    }

    setState(lines, cursor) {
      this.lines = [...lines];
      this.cursor = { ...cursor };
    }

    getLines() {
      return [...this.lines];
    }

    getCursor() {
      return { ...this.cursor };
    }

    getText() {
      return this.lines.join("\n");
    }

    setText(text) {
      this.lines = text.split("\n");
      const lastLine = this.lines.length - 1;
      this.cursor = { line: lastLine, col: this.lines[lastLine].length };
    }

    addToHistory(entry) {
      this.history.push(entry);
    }

    isShowingAutocomplete() {
      return this.showingAutocomplete;
    }

    insertTextAtCursor(text) {
      const line = this.lines[this.cursor.line] ?? "";
      this.lines[this.cursor.line] =
        line.slice(0, this.cursor.col) + text + line.slice(this.cursor.col);
      this.cursor.col += text.length;
    }

    handleInput(data) {
      this.forwardedInputs.push(data);
      if (data === "\x1b") {
        this.showingAutocomplete = false;
        return;
      }
      if (data === "\x7f") {
        if (this.cursor.col > 0) {
          const line = this.lines[this.cursor.line] ?? "";
          this.lines[this.cursor.line] =
            line.slice(0, this.cursor.col - 1) + line.slice(this.cursor.col);
          this.cursor.col -= 1;
        }
        return;
      }
      if (data.length === 1 && data.charCodeAt(0) >= 32) {
        this.insertTextAtCursor(data);
      }
    }

    invalidate() {}
    render() {
      return this.lines;
    }
  };
}

function createHarness({
  commands = SAMPLE_SKILLS.map((s) => ({
    name: `skill:${s.name}`,
    description: s.description,
    source: "skill",
  })),
  prevFactory = undefined,
  MockCustomEditor = createMockEditorClass(),
  tui = createMockTui(),
  theme = createMockTheme(),
  keybindings = createMockKeybindings(),
} = {}) {
  const lifecycle = new Map();
  let registeredFactory = prevFactory;
  let activeEditor;
  const notifications = [];
  const overlayCalls = [];
  let pendingOverlay = null;

  const pi = {
    on(name, handler) {
      if (!lifecycle.has(name)) lifecycle.set(name, []);
      lifecycle.get(name).push(handler);
    },
    getCommands() {
      return commands;
    },
  };

  const ui = {
    getEditorComponent() {
      return registeredFactory;
    },
    setEditorComponent(factory) {
      registeredFactory = factory;
      if (factory) {
        activeEditor = factory(tui, theme, keybindings);
      }
    },
    notify(message, type) {
      notifications.push({ message, type });
    },
    custom(factory, options) {
      return new Promise((resolve) => {
        let settled = false;
        const done = (value) => {
          if (settled) return;
          settled = true;
          pendingOverlay = null;
          resolve(value);
        };
        const component = factory(tui, theme, keybindings, done);
        const entry = { component, options, done };
        overlayCalls.push(entry);
        pendingOverlay = entry;
      });
    },
  };

  skillTabPicker(pi, { CustomEditor: MockCustomEditor });

  const triggerSessionStart = async (mode) => {
    for (const handler of lifecycle.get("session_start") ?? []) {
      await handler({}, { mode, ui });
    }
  };

  return {
    pi,
    ui,
    tui,
    theme,
    keybindings,
    triggerSessionStart,
    getEditor: () => activeEditor,
    getRegisteredFactory: () => registeredFactory,
    getPendingOverlay: () => pendingOverlay,
    notifications,
    overlayCalls,
  };
}

async function flushMicrotasks() {
  await new Promise((resolve) => setTimeout(resolve, 0));
}

// ─── extractSkillTokenBeforeCursor ───────────────────────────────────────────

test("extractSkillTokenBeforeCursor matches start of prompt, mid-prompt after whitespace, and multi-line prompts", () => {
  assert.deepEqual(
    extractSkillTokenBeforeCursor(["/skill:"], { line: 0, col: 7 }),
    {
      line: 0,
      cursorCol: 7,
      tokenStartCol: 0,
      queryStartCol: 7,
      query: "",
      fullToken: "/skill:",
    },
  );

  assert.deepEqual(
    extractSkillTokenBeforeCursor(["/skill:pny"], { line: 0, col: 10 }),
    {
      line: 0,
      cursorCol: 10,
      tokenStartCol: 0,
      queryStartCol: 7,
      query: "pny",
      fullToken: "/skill:pny",
    },
  );

  assert.deepEqual(
    extractSkillTokenBeforeCursor(["please run /skill:rev"], {
      line: 0,
      col: 21,
    }),
    {
      line: 0,
      cursorCol: 21,
      tokenStartCol: 11,
      queryStartCol: 18,
      query: "rev",
      fullToken: "/skill:rev",
    },
  );

  assert.deepEqual(
    extractSkillTokenBeforeCursor(["\t/skill:learn"], { line: 0, col: 13 }),
    {
      line: 0,
      cursorCol: 13,
      tokenStartCol: 1,
      queryStartCol: 8,
      query: "learn",
      fullToken: "/skill:learn",
    },
  );

  assert.deepEqual(
    extractSkillTokenBeforeCursor(
      ["first line", "use /skill:pny world", "third line"],
      { line: 1, col: 14 },
    ),
    {
      line: 1,
      cursorCol: 14,
      tokenStartCol: 4,
      queryStartCol: 11,
      query: "pny",
      fullToken: "/skill:pny",
    },
  );
});

test("extractSkillTokenBeforeCursor rejects non-matching contexts", () => {
  assert.equal(extractSkillTokenBeforeCursor([""], { line: 0, col: 0 }), null);
  assert.equal(
    extractSkillTokenBeforeCursor(["foo/skill:bar"], { line: 0, col: 13 }),
    null,
  );
  assert.equal(
    extractSkillTokenBeforeCursor(["/skill:foo bar"], { line: 0, col: 14 }),
    null,
  );
  assert.equal(
    extractSkillTokenBeforeCursor(["/skill:foo"], { line: -1, col: 5 }),
    null,
  );
  assert.equal(
    extractSkillTokenBeforeCursor(["/skill:foo"], { line: 2, col: 5 }),
    null,
  );
});

// ─── filterSkills ────────────────────────────────────────────────────────────

test("filterSkills sorts alphabetically when query is empty and prioritizes name matches over descriptions", () => {
  const alpha = filterSkills(SAMPLE_SKILLS, "");
  assert.deepEqual(
    alpha.map((s) => s.name),
    ["code-review", "grill-me", "learn", "ponytail", "ship-swarm"],
  );

  // "grill-me" has "(pny)" in description, while "ponytail" matches "pny" in its name.
  // Name match must rank before description match despite alphabetical order.
  const pny = filterSkills(SAMPLE_SKILLS, "pny");
  assert.deepEqual(
    pny.map((s) => s.name),
    ["ponytail", "grill-me"],
  );

  // Prefix / exact match ordering
  const code = filterSkills(SAMPLE_SKILLS, "code");
  assert.equal(code[0].name, "code-review");

  // Description-only match
  const distill = filterSkills(SAMPLE_SKILLS, "distill");
  assert.deepEqual(
    distill.map((s) => s.name),
    ["learn"],
  );
});

// ─── SkillPickerOverlay ──────────────────────────────────────────────────────

test("SkillPickerOverlay enforces width bounds, caches renders, and handles keyboard editing & navigation", () => {
  const tui = createMockTui(24);
  const results = [];
  const overlay = new SkillPickerOverlay(
    tui,
    createMockTheme(),
    createMockKeybindings(),
    SAMPLE_SKILLS,
    "pny",
    (val) => results.push(val),
  );

  assert.equal(overlay.getQuery(), "pny");
  assert.deepEqual(
    overlay.getFilteredSkills().map((s) => s.name),
    ["ponytail", "grill-me"],
  );

  // Check width bounds across narrow and wide widths
  for (const width of [12, 24, 48, 80, 120]) {
    const rendered = overlay.render(width);
    assert.ok(rendered.length >= 4);
    for (const line of rendered) {
      assert.ok(
        fallbackVisibleWidth(line) <= width,
        `line exceeded width ${width}: ${fallbackVisibleWidth(line)}`,
      );
    }
  }

  // Render cache returns exact array reference for same width until invalidated
  const firstRender = overlay.render(60);
  const secondRender = overlay.render(60);
  assert.equal(firstRender, secondRender);

  // Focus emits CURSOR_MARKER and invalidates when toggled/edited
  overlay.focused = true;
  overlay.invalidate();
  const focusedRender = overlay.render(60);
  assert.notEqual(focusedRender, firstRender);
  assert.ok(focusedRender.some((l) => l.includes("\u001B_pi:c\u0007")));

  // Backspace deletes last char ("pny" -> "pn")
  overlay.handleInput("\x7f");
  assert.equal(overlay.getQuery(), "pn");

  // Ctrl+U clears query
  overlay.handleInput("\x15");
  assert.equal(overlay.getQuery(), "");
  assert.equal(overlay.getFilteredSkills().length, 5);

  // Typing printable chars filters again, Ctrl+W deletes previous word
  overlay.handleInput("code rev");
  assert.equal(overlay.getQuery(), "code rev");
  assert.deepEqual(
    overlay.getFilteredSkills().map((s) => s.name),
    ["code-review"],
  );
  overlay.handleInput("\x17");
  assert.equal(overlay.getQuery(), "code ");
  overlay.handleInput("\x15");
  assert.equal(overlay.getQuery(), "");

  // Navigation: Down, Up, Ctrl+N, Ctrl+P
  assert.equal(overlay.getSelectedIndex(), 0);
  overlay.handleInput("\x1b[B"); // Down
  assert.equal(overlay.getSelectedIndex(), 1);
  overlay.handleInput("\x0e"); // Ctrl+N
  assert.equal(overlay.getSelectedIndex(), 2);
  overlay.handleInput("\x10"); // Ctrl+P
  assert.equal(overlay.getSelectedIndex(), 1);
  overlay.handleInput("\x1b[A"); // Up
  assert.equal(overlay.getSelectedIndex(), 0);
  overlay.handleInput("\x1b[A"); // Wrap to bottom
  assert.equal(overlay.getSelectedIndex(), 4);

  // Enter confirms highlighted skill ("ship-swarm")
  overlay.handleInput("\r");
  assert.deepEqual(results, ["ship-swarm"]);
});

test("SkillPickerOverlay supports PageUp/PageDown viewport navigation, Tab confirm, and Esc/Ctrl+C cancel", () => {
  const manySkills = Array.from({ length: 25 }, (_, i) => ({
    name: `skill-${String(i).padStart(2, "0")}`,
    description: `Skill number ${i}`,
  }));

  const confirmResults = [];
  const overlay1 = new SkillPickerOverlay(
    createMockTui(24),
    createMockTheme(),
    createMockKeybindings(),
    manySkills,
    "",
    (v) => confirmResults.push(v),
  );

  overlay1.handleInput("\x1b[6~"); // PageDown (page size 10 for rows=24)
  assert.equal(overlay1.getSelectedIndex(), 10);
  overlay1.handleInput("\x1b[6~"); // PageDown
  assert.equal(overlay1.getSelectedIndex(), 20);
  overlay1.handleInput("\x1b[5~"); // PageUp
  assert.equal(overlay1.getSelectedIndex(), 10);

  // Render shows scroll position indicator
  const lines = overlay1.render(70);
  assert.ok(lines.some((l) => l.includes("[11/25]")));

  // Tab confirms highlighted skill
  overlay1.handleInput("\t");
  assert.deepEqual(confirmResults, ["skill-10"]);

  // Escape cancels
  const cancelResults = [];
  const overlay2 = new SkillPickerOverlay(
    createMockTui(24),
    createMockTheme(),
    createMockKeybindings(),
    manySkills,
    "",
    (v) => cancelResults.push(v),
  );
  overlay2.handleInput("\x1b");
  assert.deepEqual(cancelResults, [null]);

  // Ctrl+C cancels
  const ctrlCResults = [];
  const overlay3 = new SkillPickerOverlay(
    createMockTui(24),
    createMockTheme(),
    createMockKeybindings(),
    manySkills,
    "",
    (v) => ctrlCResults.push(v),
  );
  overlay3.handleInput("\x03");
  assert.deepEqual(ctrlCResults, [null]);

  // Empty filter match does not confirm on Enter
  const emptyResults = [];
  const overlay4 = new SkillPickerOverlay(
    createMockTui(24),
    createMockTheme(),
    createMockKeybindings(),
    manySkills,
    "zzzz-no-match",
    (v) => emptyResults.push(v),
  );
  overlay4.handleInput("\r");
  assert.deepEqual(emptyResults, []);
  overlay4.handleInput("\x1b");
  assert.deepEqual(emptyResults, [null]);
});

test("SkillPickerOverlay re-renders with CURSOR_MARKER when focused changes without invalidate()", () => {
  const overlay = new SkillPickerOverlay(
    createMockTui(24),
    createMockTheme(),
    createMockKeybindings(),
    SAMPLE_SKILLS,
    "",
    () => {},
  );

  overlay.focused = false;
  const unfocusedLines = overlay.render(60);
  assert.ok(!unfocusedLines.some((l) => l.includes("\u001B_pi:c\u0007")));

  overlay.focused = true;
  const focusedLines = overlay.render(60);
  assert.notEqual(focusedLines, unfocusedLines);
  assert.ok(focusedLines.some((l) => l.includes("\u001B_pi:c\u0007")));
});

// ─── End-to-End Editor Integration ───────────────────────────────────────────

test("Tab on /skill: inserts /skill:<name> with trailing space and requests render", async () => {
  const h = createHarness();
  await h.triggerSessionStart("tui");

  const editor = h.getEditor();
  assert.equal(editor.options?.embedWorkingStatus, true);

  editor.setState(["/skill:"], { line: 0, col: 7 });
  editor.handleInput("\t");

  assert.equal(h.overlayCalls.length, 1);
  assert.equal(h.overlayCalls[0].component.getQuery(), "");

  // Select "ponytail"
  h.overlayCalls[0].component.handleInput("p");
  h.overlayCalls[0].component.handleInput("n");
  h.overlayCalls[0].component.handleInput("y");
  const rendersBeforeConfirm = h.tui.renderCount;
  h.overlayCalls[0].component.handleInput("\r");
  await flushMicrotasks();

  assert.equal(editor.getText(), "/skill:ponytail ");
  assert.deepEqual(editor.getCursor(), { line: 0, col: 16 });
  assert.equal(h.tui.renderCount, rendersBeforeConfirm + 1);
});

test("Tab on /skill:pny mid-line before trailing space avoids double space and preserves multi-line + paste markers", async () => {
  const h = createHarness();
  await h.triggerSessionStart("tui");

  const editor = h.getEditor();
  editor.setState(
    ["[paste #1 +4 lines]", "use /skill:pny world", "last line"],
    { line: 1, col: 14 },
  );

  editor.handleInput("\t");
  assert.equal(h.overlayCalls.length, 1);
  assert.equal(h.overlayCalls[0].component.getQuery(), "pny");

  // First fuzzy match for "pny" is "ponytail"; press Enter immediately
  h.overlayCalls[0].component.handleInput("\r");
  await flushMicrotasks();

  assert.equal(
    editor.getText(),
    "[paste #1 +4 lines]\nuse /skill:ponytail world\nlast line",
  );
  assert.deepEqual(editor.getCursor(), { line: 1, col: 19 });
});

test("Tab passes through when not on /skill: token and dismisses open autocomplete before opening overlay", async () => {
  const h = createHarness();
  await h.triggerSessionStart("tui");

  const editor = h.getEditor();
  editor.setState(["plain text"], { line: 0, col: 10 });
  editor.handleInput("\t");
  assert.equal(h.overlayCalls.length, 0);
  assert.deepEqual(editor.forwardedInputs, ["\t"]);

  // Now simulate open autocomplete on /skill:pny
  editor.forwardedInputs.length = 0;
  editor.setState(["/skill:pny"], { line: 0, col: 10 });
  editor.showingAutocomplete = true;
  editor.handleInput("\t");

  assert.deepEqual(editor.forwardedInputs, ["\x1b"]);
  assert.equal(editor.showingAutocomplete, false);
  assert.equal(h.overlayCalls.length, 1);

  // Re-entrancy guard: Tab while overlay open does not open a second overlay
  editor.handleInput("\t");
  assert.equal(h.overlayCalls.length, 1);

  // Cancel overlay, buffer stays intact, and subsequent Tab works again
  h.overlayCalls[0].component.handleInput("\x1b");
  await flushMicrotasks();
  assert.equal(editor.getText(), "/skill:pny");

  editor.handleInput("\t");
  assert.equal(h.overlayCalls.length, 2);
  h.overlayCalls[1].component.handleInput("\x1b");
  await flushMicrotasks();
});

test("composes safely over an existing editor factory (e.g. pi-input-history)", async () => {
  const MockCustomEditor = createMockEditorClass();
  let priorFactoryCalls = 0;

  const priorFactory = (tui, theme, keybindings) => {
    priorFactoryCalls += 1;
    const ed = new MockCustomEditor(tui, theme, keybindings, {
      embedWorkingStatus: true,
    });
    ed.addToHistory("previous prompt");
    ed.customTag = "from-prior-factory";
    return ed;
  };

  const h = createHarness({ prevFactory: priorFactory });
  await h.triggerSessionStart("tui");

  const editor = h.getEditor();
  assert.equal(priorFactoryCalls, 1);
  assert.equal(editor.customTag, "from-prior-factory");
  assert.deepEqual(editor.history, ["previous prompt"]);
  assert.equal(editor.options?.embedWorkingStatus, true);

  editor.setState(["/skill:lea"], { line: 0, col: 10 });
  editor.handleInput("\t");
  assert.equal(h.overlayCalls.length, 1);
  h.overlayCalls[0].component.handleInput("\r");
  await flushMicrotasks();

  assert.equal(editor.getText(), "/skill:learn ");
});

test("non-TUI mode is a no-op and empty skill list notifies instead of opening overlay", async () => {
  for (const mode of ["rpc", "json", "print", undefined]) {
    const h = createHarness();
    await h.triggerSessionStart(mode);
    assert.equal(h.getRegisteredFactory(), undefined);
    assert.equal(h.getEditor(), undefined);
  }

  const emptySkillsHarness = createHarness({
    commands: [
      { name: "model", description: "Pick model", source: "extension" },
      { name: "review", description: "Prompt template", source: "prompt" },
    ],
  });
  await emptySkillsHarness.triggerSessionStart("tui");

  const editor = emptySkillsHarness.getEditor();
  editor.setState(["/skill:"], { line: 0, col: 7 });
  editor.handleInput("\t");

  assert.equal(emptySkillsHarness.overlayCalls.length, 0);
  assert.deepEqual(emptySkillsHarness.notifications, [
    { message: "No skills available", type: "info" },
  ]);
});

test("gracefully avoids corrupting text if buffer changes unexpectedly while overlay is open", async () => {
  const h = createHarness();
  await h.triggerSessionStart("tui");

  const editor = h.getEditor();
  editor.setState(["/skill:pny"], { line: 0, col: 10 });
  editor.handleInput("\t");
  assert.equal(h.overlayCalls.length, 1);

  // Buffer unexpectedly changes to unrelated text before selection resolves
  editor.setState(["unrelated prompt"], { line: 0, col: 16 });
  h.overlayCalls[0].component.handleInput("\r");
  await flushMicrotasks();

  assert.equal(editor.getText(), "unrelated prompt");
});
