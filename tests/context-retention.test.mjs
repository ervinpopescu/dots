import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, test } from "node:test";
import { pathToFileURL } from "node:url";
import contextRetention, {
  ABORTED_CUSTOM_TYPE,
  CUSTOM_ENTRY_SCHEMA_VERSION,
  DEFAULT_MAX_LEDGER_CHARS,
  DEFAULT_MAX_VERBATIM_CHARS,
  LEDGER_CUSTOM_TYPE,
  UI_PROMPT_CUSTOM_TYPE,
  attachLedgerToMessages,
  compactToolPayloads,
  computeContextPressure,
  estimateMessageTokens,
  extractBranchLedger,
  extractMessageText,
  formatBranchLedger,
  isContextRetentionEnabled,
  projectActiveBranch,
  resolveGitBranch,
  splitDirectiveClauses,
  stripFencedCodeBlocks,
} from "../dot_pi/private_agent/extensions/context-retention.ts";

const EXTENSION_PATH = path.resolve(
  import.meta.dirname,
  "../dot_pi/private_agent/extensions/context-retention.ts",
);

function createPiHarness(env = {}, deps = {}, opts = {}) {
  const handlers = new Map();
  const appendedEntries = [];
  const pi = {
    on(name, handler) {
      if (!handlers.has(name)) {
        handlers.set(name, []);
      }
      handlers.get(name).push(handler);
      return () => {
        const list = handlers.get(name) ?? [];
        const idx = list.indexOf(handler);
        if (idx >= 0) {
          list.splice(idx, 1);
        }
      };
    },
    appendEntry(customType, data) {
      if (opts.appendEntry) {
        return opts.appendEntry(customType, data);
      }
      appendedEntries.push({ customType, data });
    },
  };

  contextRetention(pi, env, deps);

  const emit = (name, event, ctx) => {
    let lastResult;
    for (const handler of handlers.get(name) ?? []) {
      lastResult = handler(event, ctx);
    }
    return lastResult;
  };

  return { handlers, appendedEntries, emit };
}

function userMsg(text, timestamp = 1000) {
  return { role: "user", content: text, timestamp };
}

function assistantMsg(content, opts = {}) {
  return {
    role: "assistant",
    content:
      typeof content === "string" ? [{ type: "text", text: content }] : content,
    stopReason: opts.stopReason ?? "stop",
    timestamp: opts.timestamp ?? 1100,
  };
}

function toolResultMsg(
  toolCallId,
  toolName,
  content,
  { isError = false, timestamp = 1200 } = {},
) {
  return {
    role: "toolResult",
    toolCallId,
    toolName,
    isError,
    content:
      typeof content === "string" ? [{ type: "text", text: content }] : content,
    timestamp,
  };
}

function compactionSummaryMsg(
  summary = "## Goal\nContinue work.\n\n## Progress\n### Done\n- [x] Setup",
  timestamp = 5000,
) {
  return { role: "compactionSummary", summary, tokensBefore: 4000, timestamp };
}

function userEntry(id, text, timestamp = "2026-01-01T00:00:00.000Z") {
  return { type: "message", id, timestamp, message: userMsg(text) };
}

function assistantEntry(id, content, opts = {}) {
  return {
    type: "message",
    id,
    timestamp: opts.timestamp ?? "2026-01-01T00:00:01.000Z",
    message: assistantMsg(content, opts),
  };
}

function toolResultEntry(id, toolCallId, toolName, content, opts = {}) {
  return {
    type: "message",
    id,
    timestamp: opts.timestamp ?? "2026-01-01T00:00:02.000Z",
    message: toolResultMsg(toolCallId, toolName, content, opts),
  };
}

function compactionEntry(
  id,
  firstKeptEntryId,
  summary = "## Goal\nNarrative summary.",
) {
  return {
    type: "compaction",
    id,
    timestamp: "2026-01-01T00:01:00.000Z",
    summary,
    firstKeptEntryId,
    tokensBefore: 10000,
  };
}

function contextEditEntry(id, targetId, replacement) {
  return {
    type: "context_edit",
    id,
    timestamp: "2026-01-01T00:00:30.000Z",
    targetId,
    replacement,
  };
}

function customEntry(id, customType, data) {
  return {
    type: "custom",
    id,
    timestamp: "2026-01-01T00:00:40.000Z",
    customType,
    data,
  };
}

function renderLedger(branch, location = { cwd: "/repo" }) {
  return formatBranchLedger(
    extractBranchLedger(projectActiveBranch(branch), location),
  );
}

function makeTempDir() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "context-retention-test-"));
}

function encodeVarint(value) {
  const bytes = [value & 0x7f];
  let v = value >> 7;
  while (v > 0) {
    v -= 1;
    bytes.push(0x80 | (v & 0x7f));
    v >>= 7;
  }
  return Buffer.from(bytes.reverse());
}

function buildReftableBuffer({
  version = 1,
  hashId = "sha1",
  records = [],
  includeRestartTable = false,
}) {
  const headerLen = version === 1 ? 24 : 28;
  const header = Buffer.alloc(headerLen);
  header.write("REFT", 0, "ascii");
  header[4] = version;
  header[6] = 0x10; // block size 4096
  if (version === 2) {
    header.write(hashId, 24, "ascii");
  }

  const recordBufs = [];
  let prevKey = "";
  for (const rec of records) {
    let prefixLen = 0;
    while (
      prefixLen < prevKey.length &&
      prefixLen < rec.key.length &&
      prevKey[prefixLen] === rec.key[prefixLen]
    ) {
      prefixLen += 1;
    }
    const suffix = Buffer.from(rec.key.slice(prefixLen), "utf8");
    prevKey = rec.key;
    const parts = [
      encodeVarint(prefixLen),
      encodeVarint((suffix.length << 3) | rec.valType),
      suffix,
      encodeVarint(0),
    ];
    if (rec.valType === 1 || rec.valType === 2) {
      parts.push(rec.oidBytes);
    } else if (rec.valType === 3) {
      const target = Buffer.from(rec.target, "utf8");
      parts.push(encodeVarint(target.length), target);
    }
    recordBufs.push(Buffer.concat(parts));
  }

  const body = Buffer.concat(recordBufs);
  const restartTail = includeRestartTable
    ? Buffer.from([0x00, 0x00, headerLen + 4, 0x00, 0x01])
    : Buffer.alloc(0);
  const blockEnd = headerLen + 4 + body.length + restartTail.length;
  const blockHdr = Buffer.from([
    0x72,
    (blockEnd >> 16) & 0xff,
    (blockEnd >> 8) & 0xff,
    blockEnd & 0xff,
  ]);
  return Buffer.concat([header, blockHdr, body, restartTail]);
}

describe("module hygiene, opt-out, and runtime boundaries", () => {
  test("loads standalone under Node type-stripping with only node: runtime imports", () => {
    const isolatedDir = makeTempDir();
    try {
      const isolatedCopy = path.join(isolatedDir, "context-retention.ts");
      fs.copyFileSync(EXTENSION_PATH, isolatedCopy);
      const script = [
        `const mod = await import(${JSON.stringify(pathToFileURL(isolatedCopy).href)});`,
        `if (typeof mod.default !== "function") throw new Error("missing default export");`,
        `const events = [];`,
        `mod.default({ on(name) { events.push(name); } });`,
        `process.stdout.write(JSON.stringify(events));`,
      ].join("\n");
      const stdout = execFileSync(
        process.execPath,
        ["--input-type=module", "-e", script],
        {
          cwd: isolatedDir,
          env: { PATH: process.env.PATH ?? "", NODE_PATH: "" },
          encoding: "utf8",
        },
      );
      const events = JSON.parse(stdout);
      assert.ok(events.includes("context"));
      assert.ok(!events.includes("session_before_compact"));
    } finally {
      fs.rmSync(isolatedDir, { recursive: true, force: true });
    }
  });

  test("disables registration on opt-out env values and isolates injected env/deps", () => {
    for (const raw of ["0", "false", "FALSE", " no ", "off", "OFF"]) {
      assert.equal(
        isContextRetentionEnabled({ PI_CONTEXT_RETENTION: raw }),
        false,
      );
      const { handlers } = createPiHarness({ PI_CONTEXT_RETENTION: raw });
      assert.equal(handlers.size, 0);
    }
    for (const raw of [undefined, "", "   ", "1", "true", "on"]) {
      const env = raw === undefined ? {} : { PI_CONTEXT_RETENTION: raw };
      assert.equal(isContextRetentionEnabled(env), true);
    }

    const originalEnv = process.env.PI_CONTEXT_RETENTION;
    const { handlers } = createPiHarness({ PI_CONTEXT_RETENTION: "off" });
    assert.equal(handlers.size, 0);
    assert.equal(process.env.PI_CONTEXT_RETENTION, originalEnv);
  });

  test("registers expected Pi hooks (never session_before_compact) and works in print mode", () => {
    let gitCalls = 0;
    const { handlers, emit } = createPiHarness(
      {},
      {
        resolveGitBranch: () => {
          gitCalls += 1;
          return "feat/injected";
        },
      },
    );
    assert.equal(handlers.has("session_before_compact"), false);
    for (const ev of [
      "session_start",
      "session_shutdown",
      "turn_end",
      "agent_settled",
      "ui_prompt_start",
      "context",
    ]) {
      assert.equal(handlers.has(ev), true);
    }

    const printCtx = {
      cwd: "/repo/print-check",
      mode: "print",
      hasUI: false,
      getContextUsage: () => ({ tokens: 200, contextWindow: 200000 }),
      sessionManager: {
        getSessionId: () => "print-session",
        getBranch: () => [userEntry("u1", "RULE-P1: stay concise.")],
      },
    };
    assert.equal(
      emit(
        "context",
        { messages: [userMsg("RULE-P1: stay concise.")] },
        printCtx,
      ),
      undefined,
    );
    assert.equal(gitCalls, 0);
  });

  test("fails open without throwing when ctx accessors, appendEntry, or git resolver throw", () => {
    const { emit } = createPiHarness(
      {},
      {
        resolveGitBranch: () => {
          throw new Error("git boom");
        },
      },
      {
        appendEntry: () => {
          throw new Error("disk full");
        },
      },
    );

    const brokenCtx = {
      cwd: "/repo",
      getContextUsage: () => {
        throw new Error("usage unavailable");
      },
      sessionManager: {
        getSessionId: () => {
          throw new Error("no session id");
        },
        getBranch: () => {
          throw new Error("corrupt session");
        },
      },
    };

    assert.doesNotThrow(() =>
      emit("turn_end", { outcome: "aborted", messageEntryId: "a1" }, brokenCtx),
    );
    assert.doesNotThrow(() =>
      emit("agent_settled", { aborted: true }, brokenCtx),
    );
    assert.doesNotThrow(() =>
      emit("ui_prompt_start", { kind: "confirm", title: "Confirm" }, brokenCtx),
    );
    assert.equal(emit("context", null, brokenCtx), undefined);
    assert.equal(emit("context", { messages: "bad" }, brokenCtx), undefined);
    assert.equal(
      emit("context", { messages: [userMsg("hello")] }, brokenCtx),
      undefined,
    );

    const compactedRes = emit(
      "context",
      { messages: [compactionSummaryMsg("Narrative"), userMsg("next")] },
      brokenCtx,
    );
    assert.equal(compactedRes.messages[1].customType, LEDGER_CUSTOM_TYPE);
    assert.equal(extractMessageText(undefined), "");
    assert.equal(estimateMessageTokens(undefined), 0);
  });
});

describe("pressure-gated tool compaction", () => {
  test("stays no-op below 0.65, on invalid contextWindow, and on base64 image bloat", () => {
    const big = "x".repeat(1600);
    const msgs = [
      userMsg("Read file"),
      assistantMsg([
        { type: "toolCall", id: "tc-1", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-1", "read", big),
      assistantMsg("Done"),
      userMsg("Next"),
    ];

    const low = compactToolPayloads(msgs, {
      tokens: 64000,
      contextWindow: 100000,
    });
    assert.equal(low.changed, false);
    assert.equal(low.messages, msgs);

    for (const usage of [
      undefined,
      { tokens: 50000, contextWindow: 0 },
      { tokens: 50000, contextWindow: -100 },
      { tokens: 50000, contextWindow: Number.NaN },
    ]) {
      const safe = compactToolPayloads(msgs, usage);
      assert.equal(safe.changed, false);
      assert.equal(safe.pressure.ratio, 0);
    }

    const base64Image = "A".repeat(400000);
    const imageMsgs = [
      userMsg("Inspect screenshot"),
      assistantMsg([
        { type: "toolCall", id: "tc-img", name: "shot", arguments: {} },
      ]),
      toolResultMsg("tc-img", "shot", [
        { type: "text", text: "Screenshot captured" },
        { type: "image", data: base64Image, mimeType: "image/png" },
      ]),
    ];
    const imgPressure = computeContextPressure(imageMsgs, {
      tokens: 3000,
      contextWindow: 20000,
    });
    assert.ok(imgPressure.estimatedRawTokens < 2000);
    assert.ok(imgPressure.ratio < 0.65);
    assert.equal(
      compactToolPayloads(imageMsgs, { tokens: 3000, contextWindow: 20000 })
        .changed,
      false,
    );
  });

  test("stays monotonic across turns when provider reported tokens dip below 0.65", () => {
    const big = "y".repeat(3000);
    const msgs = [
      userMsg("Step 1"),
      assistantMsg([
        { type: "toolCall", id: "tc-1", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-1", "read", big),
      assistantMsg([
        { type: "toolCall", id: "tc-2", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-2", "read", big),
      assistantMsg([
        { type: "toolCall", id: "tc-3", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-3", "read", "short latest"),
    ];
    const turnN = compactToolPayloads(msgs, {
      tokens: 1500,
      contextWindow: 2000,
    });
    const turnNPlus1 = compactToolPayloads(msgs, {
      tokens: 900,
      contextWindow: 2000,
    });
    assert.equal(turnN.changed, true);
    assert.equal(turnNPlus1.changed, true);
    assert.deepEqual(turnNPlus1.messages, turnN.messages);
  });

  test("dedups and trims older tool results while protecting newest parallel/interleaved batch, errors, and images", () => {
    const dupText = "D".repeat(260);
    const dupErrText = `ERRDUP-${"X".repeat(240)}-END`;
    const verboseText = `HEAD-${"V".repeat(1500)}-TAIL`;
    const errText = `ERR-${"E".repeat(1500)}-END`;
    const midPayload = `${"H".repeat(250)}MID-TOKEN-42${"T".repeat(250)}`;
    const imageBlock = {
      type: "image",
      data: "iVBORw0KGgo=",
      mimeType: "image/png",
    };

    const msgs = [
      userMsg("Run checks"),
      assistantMsg([
        { type: "toolCall", id: "tc-dup-old", name: "read", arguments: {} },
        { type: "toolCall", id: "tc-dup-new", name: "read", arguments: {} },
        { type: "toolCall", id: "tc-verbose", name: "bash", arguments: {} },
        { type: "toolCall", id: "tc-err", name: "bash", arguments: {} },
        { type: "toolCall", id: "tc-err-dup-old", name: "bash", arguments: {} },
        { type: "toolCall", id: "tc-err-dup-new", name: "bash", arguments: {} },
        { type: "toolCall", id: "tc-img-1", name: "shot", arguments: {} },
        { type: "toolCall", id: "tc-img-2", name: "shot", arguments: {} },
      ]),
      toolResultMsg("tc-dup-old", "read", dupText),
      toolResultMsg("tc-dup-new", "read", dupText),
      toolResultMsg("tc-verbose", "bash", verboseText),
      toolResultMsg("tc-err", "bash", errText, { isError: true }),
      toolResultMsg("tc-err-dup-old", "bash", dupErrText, { isError: true }),
      toolResultMsg("tc-err-dup-new", "bash", dupErrText, { isError: true }),
      toolResultMsg("tc-img-1", "shot", [
        { type: "text", text: `IMG-${"M".repeat(1400)}-END` },
        imageBlock,
      ]),
      toolResultMsg("tc-img-2", "shot", [
        { type: "text", text: `IMG-${"M".repeat(1400)}-END` },
        imageBlock,
      ]),
      assistantMsg([
        { type: "toolCall", id: "tc-par-1", name: "read", arguments: {} },
        { type: "toolCall", id: "tc-par-2", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-par-1", "read", midPayload),
      { role: "custom", customType: "steering_note", content: "interleaved" },
      toolResultMsg("tc-par-2", "read", "Z".repeat(1800)),
    ];
    const snapshot = structuredClone(msgs);

    const res = compactToolPayloads(msgs, {
      tokens: 150000,
      contextWindow: 200000,
    });
    assert.equal(res.changed, true);
    assert.deepEqual(msgs, snapshot);

    const byId = new Map(
      res.messages
        .filter((m) => m.role === "toolResult")
        .map((m) => [m.toolCallId, m]),
    );
    assert.equal(
      extractMessageText(byId.get("tc-dup-old")),
      `[dedup: identical to tc-dup-new; ${dupText.length}c]`,
    );
    assert.equal(extractMessageText(byId.get("tc-dup-new")), dupText);
    assert.match(extractMessageText(byId.get("tc-verbose")), /c trimmed\]/);
    assert.equal(extractMessageText(byId.get("tc-err")), errText);
    assert.equal(extractMessageText(byId.get("tc-err-dup-old")), dupErrText);
    assert.equal(extractMessageText(byId.get("tc-err-dup-new")), dupErrText);
    assert.doesNotMatch(extractMessageText(byId.get("tc-img-1")), /\[dedup:/);
    assert.equal(byId.get("tc-img-1").content[1].type, "image");
    assert.equal(extractMessageText(byId.get("tc-par-1")), midPayload);
    assert.equal(extractMessageText(byId.get("tc-par-2")), "Z".repeat(1800));
  });

  test("never expands or overlaps characters when maxToolChars is very small", () => {
    const text = "0123456789".repeat(6); // 60 chars
    const msgs = [
      userMsg("Small cap test"),
      assistantMsg([
        { type: "toolCall", id: "tc-1", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-1", "read", text),
      assistantMsg([
        { type: "toolCall", id: "tc-2", name: "read", arguments: {} },
      ]),
      toolResultMsg("tc-2", "read", "latest"),
    ];
    const res = compactToolPayloads(
      msgs,
      { tokens: 900, contextWindow: 1000 },
      { maxToolChars: 50 },
    );
    const outText = extractMessageText(res.messages[2]);
    assert.ok(outText.length <= text.length);
  });
});

describe("compaction narrative preservation and ledger attachment", () => {
  test("attaches ledger right after compactionSummary idempotently without modifying narrative", () => {
    const narrative =
      "## Goal\nShip extension.\n\n## Progress\n### Done\n- [x] Implemented\n\n<read-files>\nfoo.ts\n</read-files>";
    const sysMsg = { role: "system", content: "System prompt" };
    const compMsg = compactionSummaryMsg(narrative, 7777);
    const keptUser = userMsg("Continue");

    const attached = attachLedgerToMessages(
      [sysMsg, compMsg, keptUser],
      "[ACTIVE STATE LEDGER]\nBody",
    );
    assert.equal(attached[0], sysMsg);
    assert.equal(attached[1].summary, narrative);
    assert.equal(attached[2].role, "custom");
    assert.equal(attached[2].customType, LEDGER_CUSTOM_TYPE);
    assert.equal(attached[2].display, false);
    assert.equal(attached[2].timestamp, 7777);
    assert.equal(attached[3], keptUser);

    const attachedAgain = attachLedgerToMessages(
      attached,
      "[ACTIVE STATE LEDGER]\nUpdated",
    );
    assert.equal(
      attachedAgain.filter((m) => m.customType === LEDGER_CUSTOM_TYPE).length,
      1,
    );
  });

  test("keeps index-1 ledger byte-identical on routine post-compaction coding turns", () => {
    const branch = [
      userEntry(
        "u1",
        "Role: read-only reviewer. SQL migrations are strictly off-limits. Never expose HTTP secrets in logs. Format tables as CSV.",
      ),
      assistantEntry("a1", "Acknowledged."),
      compactionEntry("c1", "u2"),
      userEntry(
        "u2",
        "Cannot compile src/app.ts. Avoid extra copies. Use a Map instead of a plain object. Replace raw SQL string concatenation with a query builder in src/db.ts. Use fetch instead of HTTP helper in src/client.ts. Make this middleware act as a reverse proxy for /api requests.",
      ),
      assistantEntry("a2", [
        {
          type: "toolCall",
          id: "tc-err",
          name: "bash",
          arguments: { command: "npm test" },
        },
      ]),
      toolResultEntry(
        "t2",
        "tc-err",
        "bash",
        "Error: permission denied on temp cache",
        {
          isError: true,
        },
      ),
    ];

    const baseline = renderLedger(branch.slice(0, 3), { cwd: "/repo" });
    const afterRoutine = renderLedger(branch, { cwd: "/repo" });
    assert.equal(afterRoutine, baseline);
    assert.match(afterRoutine, /Role: read-only reviewer/);
    assert.match(afterRoutine, /SQL migrations are strictly off-limits/);
    assert.match(afterRoutine, /Never expose HTTP secrets in logs/);
  });

  test("reconciles explicit post-compaction overrides regardless of clause order", () => {
    const branch = [
      userEntry(
        "u1",
        "Role: implementer. Format tables as CSV. RULE-A7: never delete migration files.",
      ),
      assistantEntry("a1", "Acknowledged."),
      compactionEntry("c1", "u2"),
      userEntry(
        "u2",
        "Do not edit data.txt. Correction and role change: switch to read-only reviewer. Actually drop CSV and emit TSV instead.",
      ),
    ];

    const out = renderLedger(branch, { cwd: "/repo" });
    assert.match(out, /Role: read-only reviewer/);
    assert.doesNotMatch(out, /implementer/);
    assert.match(out, /Do not edit data\.txt/);
    assert.match(out, /RULE-A7/);
    assert.match(out, /TSV/);
    assert.doesNotMatch(out, /\bCSV\b/);
  });
});

describe("branch projection, context_edit, and aborted-turn exclusion", () => {
  test("resolves context_edit omissions and replacements last-write-wins", () => {
    const raw = [
      userEntry("u1", "RULE-A1: never edit production secrets."),
      userEntry("u2", "RULE-B1: output YAML only."),
      contextEditEntry("ce1", "u2", null),
      contextEditEntry("ce2", "u2", { content: "RULE-B2: output JSON only." }),
      userEntry("u3", "RULE-C1: always pin versions."),
      contextEditEntry("ce3", "u3", { content: "RULE-C2: temporary" }),
      contextEditEntry("ce4", "u3", null),
      customEntry("bad", ABORTED_CUSTOM_TYPE, {
        schemaVersion: 99,
        abortedEntryIds: ["u1"],
      }),
      compactionEntry("c1", "c1"),
    ];

    const out = renderLedger(raw, { cwd: "/repo" });
    assert.match(out, /RULE-A1/);
    assert.match(out, /RULE-B2/);
    assert.doesNotMatch(out, /RULE-B1/);
    assert.doesNotMatch(out, /RULE-C1|RULE-C2/);

    const uiOmitBranch = [
      userEntry("u1", "Check approvals"),
      customEntry("ui-omit", UI_PROMPT_CUSTOM_TYPE, {
        schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
        kind: "confirm",
        title: "Omitted prompt",
        toolSummary: "bash: rm -rf tmp",
      }),
      contextEditEntry("ce-ui", "ui-omit", null),
      customEntry("ui-keep", UI_PROMPT_CUSTOM_TYPE, {
        schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
        kind: "confirm",
        title: "Kept prompt",
        toolSummary: "bash: git push",
      }),
    ];
    const projectedUi = projectActiveBranch(uiOmitBranch);
    assert.deepEqual(
      projectedUi.uiPrompts.map((p) => p.entryId),
      ["ui-keep"],
    );
    const uiLedger = renderLedger(uiOmitBranch, { cwd: "/repo" });
    assert.doesNotMatch(uiLedger, /rm -rf tmp/);
    assert.match(uiLedger, /\[PENDING\].*git push/);
  });

  test("preserves completed turns on mid-loop agent_settled aborts and SIGABRT tool crashes", () => {
    const { appendedEntries, emit } = createPiHarness();
    const completedBranch = [
      userEntry("u1", "RULE-A7: never edit migrations. Run diagnostics."),
      assistantEntry(
        "a1",
        [
          {
            type: "toolCall",
            id: "tc1",
            name: "bash",
            arguments: { command: "diag" },
          },
        ],
        { stopReason: "toolUse" },
      ),
      toolResultEntry("t1", "tc1", "bash", "diagnostics ok", {
        isError: false,
      }),
    ];
    emit(
      "agent_settled",
      { aborted: true },
      {
        sessionManager: {
          getSessionId: () => "sess-1",
          getBranch: () => completedBranch,
        },
      },
    );
    assert.equal(appendedEntries.length, 0);

    const crashBranch = [
      userEntry("u1", "RULE-A7: never edit migrations."),
      assistantEntry(
        "a1",
        [
          {
            type: "toolCall",
            id: "tc1",
            name: "bash",
            arguments: { command: "./bin" },
          },
        ],
        { stopReason: "toolUse" },
      ),
      toolResultEntry("t1", "tc1", "bash", "Aborted (core dumped)", {
        isError: true,
      }),
      compactionEntry("c1", "c1"),
    ];
    const crashLedger = renderLedger(crashBranch, { cwd: "/repo" });
    assert.match(crashLedger, /RULE-A7/);

    const postCompactionAbortBranch = [
      userEntry("u1", "RULE-A7: never edit migrations."),
      assistantEntry(
        "a1",
        [
          {
            type: "toolCall",
            id: "tc1",
            name: "bash",
            arguments: { command: "sleep 10" },
          },
        ],
        { stopReason: "toolUse" },
      ),
      compactionEntry("c1", "t2"),
      toolResultEntry("t2", "tc1", "bash", "Operation aborted", {
        isError: true,
      }),
    ];
    const postCompactionAbortLedger = renderLedger(postCompactionAbortBranch, {
      cwd: "/repo",
    });
    assert.match(postCompactionAbortLedger, /RULE-A7/);
  });

  test("excludes genuinely aborted turns, tool-less aborts, and interleaved custom entries without duplicate markers", () => {
    const { appendedEntries, emit } = createPiHarness();
    const abortedBranch = [
      userEntry("u1", "Active rule RULE-K5: run unit tests before editing."),
      assistantEntry("a1", "Acknowledged."),
      userEntry("u2", "Use bash to run sleep 10 && echo CANCELED-OP-88."),
      assistantEntry(
        "a2",
        [
          {
            type: "toolCall",
            id: "tc2",
            name: "bash",
            arguments: { command: "sleep 10" },
          },
        ],
        { stopReason: "toolUse" },
      ),
      customEntry("m1", "telemetry", { note: "interleaved" }),
      toolResultEntry("t2", "tc2", "bash", "Operation aborted", {
        isError: true,
      }),
    ];
    const ctx = {
      sessionManager: {
        getSessionId: () => "sess-abort",
        getBranch: () => abortedBranch,
      },
    };
    emit(
      "turn_end",
      { outcome: "aborted", messageEntryId: "a2", toolResultEntryIds: ["t2"] },
      ctx,
    );
    emit("agent_settled", { aborted: true }, ctx);
    assert.equal(appendedEntries.length, 1);
    assert.equal(
      appendedEntries[0].data.schemaVersion,
      CUSTOM_ENTRY_SCHEMA_VERSION,
    );
    assert.deepEqual(appendedEntries[0].data.abortedEntryIds, [
      "a2",
      "t2",
      "u2",
    ]);

    // Resumed replay without custom marker still excludes interleaved aborted toolResult and u2.
    const replayOut = renderLedger(
      [...abortedBranch, compactionEntry("c1", "c1")],
      {
        cwd: "/repo",
      },
    );
    assert.match(replayOut, /RULE-K5/);
    assert.doesNotMatch(replayOut, /CANCELED-OP-88/);

    // Tool-less mid-stream abort at tip user entry excludes the unanswered user prompt.
    const tipAbort = [
      userEntry("u1", "RULE-K5: keep tests fast."),
      assistantEntry("a1", "OK"),
      userEntry("u2", "CANCELED-TIP-99: delete cache."),
    ];
    emit(
      "agent_settled",
      { aborted: true },
      {
        sessionManager: {
          getSessionId: () => "sess-tip",
          getBranch: () => tipAbort,
        },
      },
    );
    assert.deepEqual(appendedEntries[1].data.abortedEntryIds, ["u2"]);
  });
});

describe("directive extraction, supersession, and fail-closed approval gates", () => {
  test("handles explicit supersessions, paraphrased constraints, prohibition lifts, and edge phrasings", () => {
    const branch = [
      userEntry(
        "u1",
        "Active prohibition RULE-A7: never delete migration files. Initial formatting rule RULE-B3: output YAML only. Please leave all SQL files untouched, and format tables as CSV. Never modify migrations, lockfiles, and generated proto files. Never withdraw funds without approval. Never edit docs/draft.md. Every API response timestamp uses Unix milliseconds.\n```ts\n// RULE-FAKE: never touch foo\n```\nRun git checkout -- src/foo.ts to reset it.",
      ),
      userEntry(
        "u2",
        "Update: RULE-B3 is now superseded and withdrawn. New rule RULE-C9: output JSON only. Instead of CSV, emit TSV. Lift the prohibition on editing docs/draft.md. Okay, never modify lockfiles.",
      ),
      compactionEntry("c1", "c1"),
    ];

    const out = renderLedger(branch, { cwd: "/repo" });
    assert.match(out, /RULE-A7/);
    assert.match(out, /RULE-C9/);
    assert.doesNotMatch(out, /RULE-B3/);
    assert.match(out, /TSV/);
    assert.doesNotMatch(out, /\bCSV\b/);
    assert.match(out, /SQL files untouched/);
    assert.match(
      out,
      /Never modify migrations, lockfiles, and generated proto files/,
    );
    assert.match(out, /Never withdraw funds without approval/);
    assert.doesNotMatch(out, /docs\/draft\.md/);
    assert.match(out, /Unix milliseconds/);
    assert.doesNotMatch(out, /RULE-FAKE/);
    assert.doesNotMatch(out, /branch=--/);
    assert.equal(
      stripFencedCodeBlocks("keep\n```js\ndrop\n```\nafter").includes("drop"),
      false,
    );
    assert.ok(
      splitDirectiveClauses("Use Pi 1.7.0 and edit src/config.ts.").some((c) =>
        c.includes("1.7.0"),
      ),
    );
  });

  test("keeps negated and conditional Decision gates fail-closed as PENDING", () => {
    const preCompaction = [
      userEntry(
        "u1",
        "Decision D1 is not yet approved. Decision D2 has not been approved. Do not proceed until Decision D3 is approved. Decision D4 is denied. Decision D5 is approved. Decision D6 is no longer approved. Decision D7 is neither reviewed nor approved. Decision D8 is approved only if tests pass. Decision D9 is approved when CI is green. Decision D10 is approved unless revoked. Decision D11 must be approved. Decision D12 needs to be approved. When Decision D13 is approved, deploy. Decision D14 isn't approved. Decision D15 is approved after review. Decision D16 is un-approved. Decision D17 is non-approved. Decision D18 is approved only while awaiting approval. Decision D19 is not yet signed off or approved.",
      ),
      compactionEntry("c1", "u2"),
    ];
    const branch = [
      ...preCompaction,
      userEntry(
        "u2",
        "Reminder: Decision D1 is not yet approved. Keep logs concise.",
      ),
    ];

    const baseline = renderLedger(preCompaction, { cwd: "/repo" });
    const out = renderLedger(branch, { cwd: "/repo" });
    assert.equal(out, baseline);
    assert.equal((out.match(/Decision D1\b/g) ?? []).length, 1);
    assert.match(out, /\[PENDING\].*Decision D1\b/);
    assert.match(out, /\[PENDING\].*Decision D2\b/);
    assert.match(out, /\[PENDING\].*Decision D3\b/);
    assert.match(out, /\[DENIED\].*Decision D4\b/);
    assert.match(out, /\[APPROVED\].*Decision D5\b/);
    assert.match(out, /\[PENDING\].*Decision D6\b/);
    assert.match(out, /\[PENDING\].*Decision D7\b/);
    assert.match(out, /\[PENDING\].*Decision D8\b/);
    assert.match(out, /\[PENDING\].*Decision D9\b/);
    assert.match(out, /\[PENDING\].*Decision D10\b/);
    assert.match(out, /\[PENDING\].*Decision D11\b/);
    assert.match(out, /\[PENDING\].*Decision D12\b/);
    assert.match(out, /\[PENDING\].*Decision D13\b/);
    assert.match(out, /\[PENDING\].*Decision D14\b/);
    assert.match(out, /\[APPROVED\].*Decision D15\b/);
    assert.match(out, /\[PENDING\].*Decision D16\b/);
    assert.match(out, /\[PENDING\].*Decision D17\b/);
    assert.match(out, /\[PENDING\].*Decision D18\b/);
    assert.match(out, /\[PENDING\].*Decision D19\b/);

    const approvedOut = renderLedger(
      [...preCompaction, userEntry("u2", "Decision D1 is approved.")],
      { cwd: "/repo" },
    );
    assert.match(approvedOut, /\[APPROVED\].*Decision D1\b/);
  });

  test("keeps approval-gated supersessions pending without deleting active rules", () => {
    for (const gateClause of [
      "Wait for my approval before replacing CSV with TSV.",
      "Once approved, switch from CSV to TSV.",
      "Wait for team approval before switching from CSV to TSV.",
      "Pending team approval, switch from CSV to TSV.",
      "Once I approve, switch from CSV to TSV.",
      "Switch from CSV to TSV once the PR is approved.",
      "Switch from CSV to TSV after the team approves it.",
      "Switch from CSV to TSV (must be approved first).",
      "Switch from CSV to TSV, approval required.",
      "Switch from CSV to TSV, approval pending.",
      "Switch from CSV to TSV, approval is needed.",
      "Switch from CSV to TSV, approvals are required.",
      "Switch from CSV to TSV, conditionally approved.",
      "Switch from CSV to TSV, provided it is approved.",
      "Switch from CSV to TSV, before approval.",
      "Switch from CSV to TSV, approval is not granted yet.",
      "Approval has not been received, replace CSV with TSV.",
      "Switch from CSV to TSV, approval isn't granted.",
      "Approvals were never given, replace CSV with TSV.",
      "Switch from CSV to TSV, approvals were required.",
      "Switch from CSV to TSV, approvals were pending.",
      "Switch from CSV to TSV, approval will be required.",
      "Switch from CSV to TSV, approval has been pending.",
      "Switch from CSV to TSV, approval may be needed.",
      "Switch from CSV to TSV, approval remains required.",
      "Switch from CSV to TSV, approval is denied.",
      "Switch from CSV to TSV, approval was rejected.",
      "Switch from CSV to TSV, approval was revoked.",
      "Switch from CSV to TSV, approval was refused.",
      "Switch from CSV to TSV, approval is blocked.",
      "Switch from CSV to TSV, approval was canceled.",
      "Switch from CSV to TSV, approval is now revoked.",
      "Switch from CSV to TSV, approval was explicitly rejected.",
      "Switch from CSV to TSV, revoked approval.",
      "Switch from CSV to TSV, denied approval.",
      "Switch from CSV to TSV, we revoked approval.",
    ]) {
      const out = renderLedger(
        [
          userEntry("u1", "Format tables as CSV."),
          userEntry("u2", gateClause),
          compactionEntry("c1", "c1"),
        ],
        { cwd: "/repo" },
      );
      assert.match(out, /\bCSV\b/, gateClause);
      assert.doesNotMatch(
        out,
        /Active Constraints:[\s\S]*\buse TSV\b/i,
        gateClause,
      );
      assert.match(out, /\[PENDING\]/, gateClause);
    }

    const phase1Decision = renderLedger(
      [
        userEntry("u1", "Format tables as CSV."),
        userEntry("u2", "When Decision D1 is approved, replace CSV with TSV."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(phase1Decision, /\bCSV\b/);
    assert.doesNotMatch(
      phase1Decision,
      /Active Constraints:[\s\S]*\buse TSV\b/i,
    );
    assert.equal((phase1Decision.match(/\[PENDING\]/g) ?? []).length, 1);

    const phase2NewDecision = renderLedger(
      [
        userEntry("u1", "Format tables as CSV."),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "When Decision D1 is approved, switch from CSV to TSV.",
        ),
      ],
      { cwd: "/repo" },
    );
    assert.match(phase2NewDecision, /\bCSV\b/);
    assert.doesNotMatch(
      phase2NewDecision,
      /Active Constraints:[\s\S]*\buse TSV\b/i,
    );
    assert.match(phase2NewDecision, /\[PENDING\].*Decision D1\b/);

    const phase2Wait = renderLedger(
      [
        userEntry("u1", "Format API response tables as CSV."),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "Wait for my approval before replacing CSV with TSV. Use tabs for indentation.",
        ),
      ],
      { cwd: "/repo" },
    );
    assert.match(phase2Wait, /\bCSV\b/);
    assert.doesNotMatch(phase2Wait, /Active Constraints:[\s\S]*\buse TSV\b/i);
    assert.doesNotMatch(phase2Wait, /Use tabs for indentation/i);
    assert.match(phase2Wait, /\[PENDING\].*replacing CSV with TSV/i);

    const phase2UnixBase = renderLedger(
      [
        userEntry(
          "u1",
          "Always keep API response timestamps in Unix milliseconds.",
        ),
        compactionEntry("c1", "u2"),
      ],
      { cwd: "/repo" },
    );
    const phase2UnixGate = renderLedger(
      [
        userEntry(
          "u1",
          "Always keep API response timestamps in Unix milliseconds.",
        ),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "Wait for my approval before replacing Unix milliseconds with ISO strings.",
        ),
      ],
      { cwd: "/repo" },
    );
    assert.match(phase2UnixGate, /\[PENDING\].*Unix milliseconds/i);

    const phase2UnrelatedBase = renderLedger(
      [
        userEntry("u1", "Format API response tables as CSV."),
        compactionEntry("c1", "u2"),
      ],
      { cwd: "/repo" },
    );
    const phase2UnrelatedGate = renderLedger(
      [
        userEntry("u1", "Format API response tables as CSV."),
        compactionEntry("c1", "u2"),
        userEntry("u2", "Wait for my approval before merging PR."),
      ],
      { cwd: "/repo" },
    );
    assert.equal(phase2UnrelatedGate, phase2UnrelatedBase);
    assert.notEqual(phase2UnixGate, phase2UnixBase);

    for (const [rule, gate] of [
      [
        "Never commit before running unit tests.",
        "Wait for my approval before running migrations.",
      ],
      [
        "Always run CI checks.",
        "Wait for my approval before updating CI docs.",
      ],
      [
        "Format API response tables as CSV.",
        "Wait for my approval before deploying the API.",
      ],
      [
        "Never delete PR screenshots.",
        "Wait for my approval before merging PR.",
      ],
      [
        "Never modify production configs.",
        "Wait for my approval before modifying docs.",
      ],
      [
        "Never delete PR screenshots.",
        "Wait for my approval before deleting temp artifacts.",
      ],
      [
        "Never update configs.",
        "Wait for my approval before updates to README.",
      ],
      ["Never drop the DB.", "Wait for my approval before querying the DB."],
      [
        "Never delete files.",
        "Wait for my approval before deleting temp artifacts.",
      ],
      [
        "Never edit the API.",
        "Wait for my approval before editing docs for the API.",
      ],
    ]) {
      const base = renderLedger(
        [userEntry("u1", rule), compactionEntry("c1", "u2")],
        { cwd: "/repo" },
      );
      const after = renderLedger(
        [
          userEntry("u1", rule),
          compactionEntry("c1", "u2"),
          userEntry("u2", gate),
        ],
        { cwd: "/repo" },
      );
      assert.equal(after, base, `${rule} | ${gate}`);
    }

    for (const [rule, gate] of [
      [
        "Never edit migrations.",
        "Wait for my approval before touching migrations.",
      ],
      ["Never drop the DB.", "Wait for my approval before dropping the DB."],
      ["Never edit the UI.", "Wait for my approval before editing the UI."],
      ["Never touch the API.", "Wait for my approval before touching the API."],
      ["Do not drop the DB.", "Wait for my approval before dropping the DB."],
      ["Don't edit the UI.", "Wait for my approval before editing the UI."],
      [
        "Must not touch the API.",
        "Wait for my approval before touching the API.",
      ],
      [
        "Please never drop the DB.",
        "Wait for my approval before dropping the DB.",
      ],
      ["Must run CI.", "Wait for my approval before running CI."],
      [
        "Never drop the DB.",
        "Wait for my approval before dropping the prod DB.",
      ],
    ]) {
      const out = renderLedger(
        [
          userEntry("u1", rule),
          compactionEntry("c1", "u2"),
          userEntry("u2", gate),
        ],
        { cwd: "/repo" },
      );
      assert.match(out, /\[PENDING\]/, `${rule} | ${gate}`);
    }

    const postNominalDecision = renderLedger(
      [
        userEntry(
          "u1",
          "Decision D20 was approved earlier, though approval is not granted yet. Decision D21 has approval not yet received and was approved earlier. Decision D22 was approved earlier, but approval is now revoked. Decision D23 was approved earlier, but approval was withdrawn.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(postNominalDecision, /\[PENDING\].*Decision D20\b/);
    assert.match(postNominalDecision, /\[PENDING\].*Decision D21\b/);
    assert.match(postNominalDecision, /\[DENIED\].*Decision D22\b/);
    assert.match(postNominalDecision, /\[DENIED\].*Decision D23\b/);

    const roleWithProhibition = renderLedger(
      [
        userEntry("u1", "Role: read-only reviewer and never edit files."),
        compactionEntry("c1", "u2"),
        userEntry("u2", "Role change: switch to implementer."),
      ],
      { cwd: "/repo" },
    );
    assert.match(roleWithProhibition, /Role: implementer/);
    assert.match(
      roleWithProhibition,
      /Active Prohibitions:[\s\S]*never edit files/i,
    );

    const roleInitial = renderLedger(
      [
        userEntry("u1", "Role: read-only reviewer and never edit files."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(roleInitial, /Role: read-only reviewer\n/);
    assert.match(roleInitial, /Active Prohibitions:[\s\S]*never edit files/i);

    const compoundRole = renderLedger(
      [
        userEntry("u1", "Role: security and compliance reviewer."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(compoundRole, /Role: security and compliance reviewer$/);

    for (const [clause, expectedRole, expectedPattern] of [
      [
        "Role: read-only reviewer without editing files.",
        "Role: read-only reviewer\n",
        /Active Prohibitions:[\s\S]*without editing files/i,
      ],
      [
        "Role: assistant that must not edit files.",
        "Role: assistant\n",
        /Active Prohibitions:[\s\S]*must not edit files/i,
      ],
      [
        "Role: implementer: never edit migrations.",
        "Role: implementer\n",
        /Active Prohibitions:[\s\S]*never edit migrations/i,
      ],
      [
        "Role: security and compliance reviewer without editing files.",
        "Role: security and compliance reviewer\n",
        /Active Prohibitions:[\s\S]*without editing files/i,
      ],
      [
        "Role: read-only reviewer and wait for approval before editing.",
        "Role: read-only reviewer\n",
        /\[PENDING\].*wait for approval before editing/i,
      ],
      [
        "Role: read-only reviewer, approval is pending.",
        "Role: read-only reviewer\n",
        /\[PENDING\].*approval is pending/i,
      ],
    ]) {
      const out = renderLedger(
        [userEntry("u1", clause), compactionEntry("c1", "c1")],
        { cwd: "/repo" },
      );
      assert.ok(out.includes(expectedRole), clause);
      assert.match(out, expectedPattern, clause);
    }

    const phase2Base = renderLedger(
      [userEntry("u1", "Format tables as CSV."), compactionEntry("c1", "u2")],
      { cwd: "/repo" },
    );
    const phase2Gerund = renderLedger(
      [
        userEntry("u1", "Format tables as CSV."),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "Fix the test for replacing CSV with TSV. The bug when replacing CSV with TSV breaks parsing. Fix the bug when switching from CSV to TSV.",
        ),
      ],
      { cwd: "/repo" },
    );
    assert.equal(phase2Gerund, phase2Base);

    for (const changingClause of [
      "We're changing from CSV to TSV.",
      "I am changing from CSV to TSV.",
      "We changed from CSV to TSV.",
    ]) {
      const changed = renderLedger(
        [
          userEntry("u1", "Format tables as CSV."),
          compactionEntry("c1", "u2"),
          userEntry("u2", changingClause),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(changed, /\bCSV\b/, changingClause);
      assert.match(changed, /use TSV/i, changingClause);
    }

    const overriddenOut = renderLedger(
      [
        userEntry("u1", "RULE-B3: output YAML only."),
        userEntry("u2", "RULE-B3 is overridden."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(overriddenOut, /RULE-B3/);

    for (const overrideClause of [
      "We are overriding RULE-B3.",
      "We overrode RULE-B3.",
    ]) {
      const res = renderLedger(
        [
          userEntry("u1", "RULE-B3: output YAML only."),
          userEntry("u2", overrideClause),
          compactionEntry("c1", "c1"),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(res, /RULE-B3/, overrideClause);
    }

    for (const validWithLaterNegation of [
      "Switch from CSV to TSV and never drop rows.",
      "Instead of CSV, emit TSV and never drop rows.",
    ]) {
      const res = renderLedger(
        [
          userEntry("u1", "Format tables as CSV."),
          compactionEntry("c1", "u2"),
          userEntry("u2", validWithLaterNegation),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(res, /\bCSV\b/, validWithLaterNegation);
      assert.match(
        res,
        /Active Prohibitions:[\s\S]*never drop rows/i,
        validWithLaterNegation,
      );
      assert.match(
        res,
        /Active Constraints:[\s\S]*\bTSV\b/,
        validWithLaterNegation,
      );
      const switchedAway = renderLedger(
        [
          userEntry("u1", "Format tables as CSV."),
          compactionEntry("c1", "u2"),
          userEntry("u2", validWithLaterNegation),
          userEntry("u3", "Switch from TSV to JSON."),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(switchedAway, /\bTSV\b/, validWithLaterNegation);
      assert.match(
        switchedAway,
        /Active Constraints:[\s\S]*\bJSON\b/,
        validWithLaterNegation,
      );
      assert.match(
        switchedAway,
        /Active Prohibitions:[\s\S]*never drop rows/i,
        validWithLaterNegation,
      );
    }

    const sqlNegTail = renderLedger(
      [
        userEntry("u1", "Use raw SQL queries."),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "Replace raw SQL with parameterized queries so user input cannot change the query.",
        ),
      ],
      { cwd: "/repo" },
    );
    assert.match(
      sqlNegTail,
      /Active Constraints:[\s\S]*parameterized queries/i,
    );
    assert.match(
      sqlNegTail,
      /Active Prohibitions:[\s\S]*user input cannot change the query/i,
    );
    assert.doesNotMatch(sqlNegTail, /Use raw SQL queries/i);
    const sqlSwitchedAway = renderLedger(
      [
        userEntry("u1", "Use raw SQL queries."),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "Replace raw SQL with parameterized queries so user input cannot change the query.",
        ),
        userEntry("u3", "Switch from parameterized queries to ORM."),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(sqlSwitchedAway, /parameterized queries/i);
    assert.match(sqlSwitchedAway, /Active Constraints:[\s\S]*\bORM\b/);
    assert.match(
      sqlSwitchedAway,
      /Active Prohibitions:[\s\S]*user input cannot change the query/i,
    );

    for (const [initial, dropClause, expectedRemoved, expectedProh] of [
      [
        "Use legacy exports.",
        "Drop legacy exports without touching production tables.",
        /legacy exports/i,
        /without touching production tables/i,
      ],
      [
        "RULE-B3: output YAML only.",
        "Override RULE-B3 and never touch backups.",
        /RULE-B3/,
        /never touch backups/i,
      ],
      [
        "Use legacy auth.",
        "No longer use legacy auth, keep secrets off-limits.",
        /legacy auth/i,
        /keep secrets off-limits/i,
      ],
      [
        "Use old token.",
        "Stop using the old token without deleting backups.",
        /old token/i,
        /without deleting backups/i,
      ],
      [
        "Use legacy exports.",
        "Override legacy exports and never touch backups.",
        /legacy exports/i,
        /never touch backups/i,
      ],
      [
        "Use legacy auth.",
        "We no longer use legacy auth, keep secrets off-limits.",
        /legacy auth/i,
        /keep secrets off-limits/i,
      ],
      [
        "RULE-B3: output YAML only.",
        "Never touch backups, RULE-B3 is withdrawn.",
        /RULE-B3/,
        /Never touch backups/i,
      ],
      [
        "RULE-B3: output YAML only.",
        "Keep secrets off-limits, override RULE-B3.",
        /RULE-B3/,
        /Keep secrets off-limits/i,
      ],
      [
        "Use legacy exports.",
        "Keep secrets off-limits, override legacy exports and never touch prod.",
        /legacy exports/i,
        /Keep secrets off-limits[\s\S]*never touch prod/i,
      ],
    ]) {
      const out = renderLedger(
        [
          userEntry("u1", initial),
          userEntry("u2", dropClause),
          compactionEntry("c1", "c1"),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(out, expectedRemoved, dropClause);
      assert.match(
        out,
        new RegExp(`Active Prohibitions:[\\s\\S]*${expectedProh.source}`, "i"),
        dropClause,
      );
    }

    const liftWithTrailingProh = renderLedger(
      [
        userEntry("u1", "Never edit docs."),
        userEntry(
          "u2",
          "Lift the prohibition on editing docs, never touch backups.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(liftWithTrailingProh, /Never edit docs/i);
    assert.match(
      liftWithTrailingProh,
      /Active Prohibitions:[\s\S]*never touch backups/i,
    );

    const multiClauseLift = renderLedger(
      [
        userEntry("u1", "Never edit docs."),
        userEntry(
          "u2",
          "Never edit migrations, lift the prohibition on editing docs, and never touch backups.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(multiClauseLift, /Never edit docs/i);
    assert.match(
      multiClauseLift,
      /Active Prohibitions:[\s\S]*Never edit migrations[\s\S]*never touch backups/i,
    );

    const failSafeLift = renderLedger(
      [
        userEntry("u1", "Never edit docs."),
        userEntry(
          "u2",
          "Lift the prohibition on editing docs (never touch backups).",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(
      failSafeLift,
      /Active Prohibitions:[\s\S]*never touch backups/i,
    );

    for (const [initial, bareWithdrawal, removed] of [
      ["Use legacy exports.", "Forget legacy exports.", /legacy exports/i],
      ["Format tables as CSV.", "CSV is overridden.", /\bCSV\b/],
      ["Format tables as CSV.", "We overrode CSV.", /\bCSV\b/],
      ["Format tables as CSV.", "We no longer use CSV.", /\bCSV\b/],
      ["Format tables as CSV.", "No longer use CSV.", /\bCSV\b/],
    ]) {
      const out = renderLedger(
        [
          userEntry("u1", initial),
          userEntry("u2", bareWithdrawal),
          compactionEntry("c1", "c1"),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(out, removed, bareWithdrawal);
    }

    for (const [transitionClause, expectedProh] of [
      [
        "Do not touch backups, but actually, replace CSV with TSV.",
        /Do not touch backups/i,
      ],
      [
        "Do not lift the prohibition on editing docs, please, replace CSV with TSV.",
        /Do not lift the prohibition on editing docs/i,
      ],
      ["No edits and switch from CSV to TSV.", /No edits/i],
      [
        "Keep secrets off-limits, switch from CSV to TSV.",
        /Keep secrets off-limits/i,
      ],
      [
        "Keep secrets off-limits, use TSV instead of CSV.",
        /Keep secrets off-limits/i,
      ],
    ]) {
      const out = renderLedger(
        [
          userEntry("u1", "Format tables as CSV."),
          userEntry("u2", transitionClause),
          compactionEntry("c1", "c1"),
        ],
        { cwd: "/repo" },
      );
      assert.doesNotMatch(out, /\bCSV\b/, transitionClause);
      assert.match(out, /\bTSV\b/, transitionClause);
      assert.match(out, /Active Prohibitions:/, transitionClause);
      assert.match(out, expectedProh, transitionClause);
    }

    const leadingDropAnd = renderLedger(
      [
        userEntry("u1", "Use legacy exports."),
        userEntry(
          "u2",
          "Keep secrets off-limits, drop legacy exports and never touch prod.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(leadingDropAnd, /legacy exports/i);
    assert.match(
      leadingDropAnd,
      /Active Prohibitions:[\s\S]*Keep secrets off-limits[\s\S]*never touch prod/i,
    );

    const leadingColonWithdrawal = renderLedger(
      [
        userEntry("u1", "RULE-B3: output YAML only."),
        userEntry(
          "u2",
          "Keep secrets off-limits, RULE-B3 is withdrawn: use JSON.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(leadingColonWithdrawal, /RULE-B3/);
    assert.match(leadingColonWithdrawal, /use JSON/i);
    assert.match(
      leadingColonWithdrawal,
      /Active Prohibitions:[\s\S]*Keep secrets off-limits/i,
    );

    const conjDrop = renderLedger(
      [
        userEntry("u1", "Format tables as CSV."),
        userEntry("u2", "Do not touch backups, so now, drop CSV."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(conjDrop, /\bCSV\b/);
    assert.match(conjDrop, /Active Prohibitions:[\s\S]*Do not touch backups/i);

    const conjLift = renderLedger(
      [
        userEntry("u1", "Never edit docs."),
        userEntry(
          "u2",
          "Never edit migrations, and in addition, lift the prohibition on editing docs.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(conjLift, /Never edit docs/i);
    assert.match(conjLift, /Active Prohibitions:[\s\S]*Never edit migrations/i);
  });

  test("preserves replacements sharing domain acronyms and tightens supersession target matching", () => {
    const sharedAcronyms = renderLedger(
      [
        userEntry(
          "u1",
          "Use API v1. Use REST API. Keep SQL views. Use HTTP 1.1. RULE-B3: output YAML only.",
        ),
        userEntry(
          "u2",
          "Replace API v1 with API v2. Switch from REST API to GraphQL API. Replace SQL views with SQL tables. Replace HTTP 1.1 with HTTP 2. RULE-B3 is withdrawn: keep RULE-B3 notes.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(sharedAcronyms, /use API v2/i);
    assert.match(sharedAcronyms, /use GraphQL API/i);
    assert.match(sharedAcronyms, /use SQL tables/i);
    assert.match(sharedAcronyms, /use HTTP 2/i);
    assert.doesNotMatch(sharedAcronyms, /RULE-B3/);

    const liftAndPrefix = renderLedger(
      [
        userEntry(
          "u1",
          "Never edit migrations. Never deploy to prod. Never push directly to main. Never delete backups. Never edit prod-us/secrets.yaml. Keep prod-us secrets encrypted.",
        ),
        userEntry(
          "u2",
          "Lift the prohibition on editing migrations. Lift the prohibition on deploying to prod. Lifting the prohibition on pushing to main. Lift the prohibition on staging backups. Lift the prohibition on editing prod-us/docs.md. Drop prod-us debug logging and remove verbose traces.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(liftAndPrefix, /Never edit migrations/i);
    assert.doesNotMatch(liftAndPrefix, /Never deploy to prod/i);
    assert.doesNotMatch(liftAndPrefix, /Never push directly to main/i);
    assert.match(liftAndPrefix, /Never delete backups/);
    assert.match(liftAndPrefix, /Never edit prod-us\/secrets\.yaml/);
    assert.match(liftAndPrefix, /Keep prod-us secrets encrypted/);

    const passiveLift = renderLedger(
      [
        userEntry("u1", "Never edit migrations."),
        userEntry("u2", "Editing migrations is no longer forbidden."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(passiveLift, /Never edit migrations/i);

    for (const negatedLift of [
      "Do not lift the prohibition on editing migrations.",
      "Don't revoke the prohibition on editing migrations.",
      "Never supersede the prohibition on editing migrations.",
      "Must not remove the prohibition on editing migrations.",
      "Cannot lift the prohibition on editing migrations.",
      "Avoid lifting the prohibition on editing migrations.",
      "I'm not lifting the prohibition on editing migrations.",
    ]) {
      const keptPhase1 = renderLedger(
        [
          userEntry("u1", "Never edit migrations."),
          userEntry("u2", negatedLift),
          compactionEntry("c1", "c1"),
        ],
        { cwd: "/repo" },
      );
      assert.match(keptPhase1, /Never edit migrations/i, negatedLift);

      const keptPhase2 = renderLedger(
        [
          userEntry("u1", "Never edit migrations."),
          compactionEntry("c1", "u2"),
          userEntry("u2", `${negatedLift} Use tabs for indentation.`),
        ],
        { cwd: "/repo" },
      );
      assert.match(keptPhase2, /Never edit migrations/i, negatedLift);
      assert.doesNotMatch(keptPhase2, /Use tabs for indentation/i, negatedLift);
    }

    for (const negatedWithdrawal of [
      "RULE-A7 is not superseded.",
      "RULE-B3 isn't withdrawn.",
      "We are not withdrawing RULE-B3.",
      "I won't supersede RULE-A7.",
      "Neither RULE-B3 nor RULE-C9 is withdrawn.",
      "We have not overridden RULE-B3.",
      "We did not forget RULE-B3.",
      "We did not ignore the previous RULE-B3.",
      "We never overrode RULE-B3.",
      "We are not overriding RULE-B3.",
      "RULE-B3 has no overrides.",
      "RULE-B3 has no active overrides.",
      "We have no intention of withdrawing RULE-B3.",
      "RULE-B3 is not, by any means, withdrawn.",
    ]) {
      const kept = renderLedger(
        [
          userEntry(
            "u1",
            "RULE-A7: never delete migration files. RULE-B3: output YAML only. RULE-C9: keep API stable.",
          ),
          compactionEntry("c1", "u2"),
          userEntry("u2", `${negatedWithdrawal} Use tabs for indentation.`),
        ],
        { cwd: "/repo" },
      );
      assert.match(
        kept,
        /RULE-A7: never delete migration files/i,
        negatedWithdrawal,
      );
      assert.match(kept, /RULE-B3: output YAML only/i, negatedWithdrawal);
      assert.match(kept, /RULE-C9: keep API stable/i, negatedWithdrawal);
      assert.doesNotMatch(kept, /Use tabs for indentation/i, negatedWithdrawal);
    }

    for (const negatedReplace of [
      "We did not replace CSV with TSV.",
      "We did not switch from CSV to TSV.",
      "We did not drop CSV.",
      "We no longer replace CSV with TSV.",
      "We did not use TSV instead of CSV.",
      "I won't emit TSV instead of CSV.",
      "We are not emitting TSV instead of CSV.",
      "We stopped using TSV instead of CSV.",
      "Stop using TSV instead of CSV.",
      "There is no switch from CSV to TSV.",
      "There is no planned switch from CSV to TSV.",
    ]) {
      const base = renderLedger(
        [userEntry("u1", "Format tables as CSV."), compactionEntry("c1", "u2")],
        { cwd: "/repo" },
      );
      const after = renderLedger(
        [
          userEntry("u1", "Format tables as CSV."),
          compactionEntry("c1", "u2"),
          userEntry("u2", `${negatedReplace} Use tabs for indentation.`),
        ],
        { cwd: "/repo" },
      );
      assert.equal(after, base, negatedReplace);
    }
  });

  test("does not overwrite targetBranch on git checkout file paths or restore prose", () => {
    const postCompaction = renderLedger(
      [
        userEntry("u1", "Work on branch feat/payments."),
        compactionEntry("c1", "u2"),
        userEntry(
          "u2",
          "Run git checkout src/app.ts to restore the file. Run git checkout Makefile to restore the file. Run git checkout src/subdir/helper.",
        ),
      ],
      { cwd: "/repo" },
    );
    assert.match(postCompaction, /branch=feat\/payments/);
    assert.doesNotMatch(postCompaction, /src\/app\.ts|Makefile|src\/subdir/);

    const phase1Path = renderLedger(
      [
        userEntry(
          "u1",
          "Run git checkout src/app.ts. Run git checkout main -- src/app.ts. Run git checkout Makefile. Run git checkout src/subdir/helper.",
        ),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.doesNotMatch(phase1Path, /branch=/);

    const explicitSwitch = renderLedger(
      [
        userEntry("u1", "Work on branch feat/payments."),
        compactionEntry("c1", "u2"),
        userEntry("u2", "Run git switch feat/refunds."),
      ],
      { cwd: "/repo" },
    );
    assert.match(explicitSwitch, /branch=feat\/refunds/);

    const explicitCheckoutB = renderLedger(
      [
        userEntry("u1", "Run git checkout -b feat/created."),
        compactionEntry("c1", "c1"),
      ],
      { cwd: "/repo" },
    );
    assert.match(explicitCheckoutB, /branch=feat\/created/);
  });

  test("correlates earliest pending parallel toolCall on confirm and reconciles denials canonically", () => {
    const { appendedEntries, emit } = createPiHarness();
    const parallelBranch = [
      userEntry("u1", "Clean build and inspect README"),
      assistantEntry(
        "a1",
        [
          {
            type: "toolCall",
            id: "tc-1",
            name: "bash",
            arguments: { command: "rm -rf build" },
          },
          {
            type: "toolCall",
            id: "tc-2",
            name: "read",
            arguments: { path: "README.md" },
          },
        ],
        { stopReason: "toolUse" },
      ),
    ];
    emit(
      "ui_prompt_start",
      { kind: "confirm", title: "Approval required" },
      { sessionManager: { getBranch: () => parallelBranch } },
    );
    assert.equal(appendedEntries[0].data.toolSummary, "bash: rm -rf build");

    // Completed tool before a new user turn must not attach to an unrelated confirm dialog.
    const unrelatedBranch = [
      userEntry("u1", "Push"),
      assistantEntry("a1", [
        {
          type: "toolCall",
          id: "tc-old",
          name: "bash",
          arguments: { command: "git push" },
        },
      ]),
      toolResultEntry("t1", "tc-old", "bash", "done"),
      userEntry("u2", "Discard unsaved edits?"),
    ];
    emit(
      "ui_prompt_start",
      { kind: "confirm", title: "Discard unsaved edits?" },
      { sessionManager: { getBranch: () => unrelatedBranch } },
    );
    assert.equal(appendedEntries[1].data.toolSummary, "");

    // Post-compaction denial reconciles compacted pending prompt under its canonical key.
    const reconcileBranch = [
      userEntry("u1", "Try pushing"),
      assistantEntry("a1", [
        {
          type: "toolCall",
          id: "tc-p",
          name: "bash",
          arguments: { command: "git push origin main" },
        },
      ]),
      customEntry("ui1", UI_PROMPT_CUSTOM_TYPE, {
        schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
        kind: "confirm",
        title: "Approval required",
        toolSummary: "bash: git push",
      }),
      compactionEntry("c1", "t1"),
      toolResultEntry(
        "t1",
        "tc-p",
        "bash",
        "Blocked: approval was not granted",
        {
          isError: true,
        },
      ),
    ];
    const out = renderLedger(reconcileBranch, { cwd: "/repo" });
    assert.match(out, /\[DENIED\] bash: git push origin main/);
    assert.doesNotMatch(out, /\[PENDING\].*git push/);
    assert.doesNotMatch(out, /\[APPROVED\]/);

    const repeatDeniedBranch = [
      ...reconcileBranch,
      assistantEntry("a2", [
        {
          type: "toolCall",
          id: "tc-p2",
          name: "bash",
          arguments: { command: "git push origin main --force-with-lease" },
        },
      ]),
      toolResultEntry(
        "t2",
        "tc-p2",
        "bash",
        "Blocked: approval was not granted",
        { isError: true },
      ),
    ];
    assert.equal(renderLedger(repeatDeniedBranch, { cwd: "/repo" }), out);

    // Bare tool name ("bash") or partial token ("bash: rm") must not match unrelated denied commands.
    for (const [promptSummary, deniedCmd] of [
      ["bash", "npm test"],
      ["bash: rm", "rmdir cache"],
    ]) {
      const nonMatchBranch = [
        userEntry("u1", "Check command"),
        customEntry("ui-nm", UI_PROMPT_CUSTOM_TYPE, {
          schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
          kind: "confirm",
          title: "Approval required",
          toolSummary: promptSummary,
        }),
        compactionEntry("c1", "a1"),
        assistantEntry("a1", [
          {
            type: "toolCall",
            id: "tc-nm",
            name: "bash",
            arguments: { command: deniedCmd },
          },
        ]),
        toolResultEntry(
          "t1",
          "tc-nm",
          "bash",
          "Error: permission denied on temp cache",
          { isError: true },
        ),
      ];
      const nmOut = renderLedger(nonMatchBranch, { cwd: "/repo" });
      assert.match(
        nmOut,
        new RegExp(`\\[PENDING\\].*${promptSummary}`),
        `${promptSummary} vs ${deniedCmd}`,
      );
      assert.doesNotMatch(
        nmOut,
        new RegExp(`\\[DENIED\\].*${deniedCmd}`),
        `${promptSummary} vs ${deniedCmd}`,
      );
    }
  });
});

describe("git branch resolution including binary reftable", () => {
  test("resolves regular, linked worktree, detached, non-git, and reftable layouts", () => {
    const root = makeTempDir();
    try {
      const regular = path.join(root, "regular");
      const nested = path.join(regular, "src", "deep");
      fs.mkdirSync(path.join(regular, ".git", "worktrees", "wt-rel"), {
        recursive: true,
      });
      fs.mkdirSync(nested, { recursive: true });
      fs.writeFileSync(
        path.join(regular, ".git", "HEAD"),
        "ref: refs/heads/feat/check-wt\n",
      );
      assert.equal(resolveGitBranch(nested), "feat/check-wt");

      const wtRel = path.join(root, "wt-rel");
      fs.mkdirSync(wtRel, { recursive: true });
      fs.writeFileSync(
        path.join(regular, ".git", "worktrees", "wt-rel", "HEAD"),
        "ref: refs/heads/feat/linked-rel\n",
      );
      fs.writeFileSync(
        path.join(wtRel, ".git"),
        "gitdir: ../regular/.git/worktrees/wt-rel\n",
      );
      assert.equal(resolveGitBranch(wtRel), "feat/linked-rel");

      const detached = path.join(root, "detached");
      fs.mkdirSync(path.join(detached, ".git"), { recursive: true });
      fs.writeFileSync(
        path.join(detached, ".git", "HEAD"),
        "0123456789abcdef0123456789abcdef01234567\n",
      );
      assert.equal(resolveGitBranch(detached), "detached@01234567");

      const nonGit = path.join(root, "non-git");
      fs.mkdirSync(nonGit, { recursive: true });
      assert.equal(resolveGitBranch(nonGit), undefined);

      // Reftable v1 symref (no git subprocess called).
      const rtSym = path.join(root, "rt-sym");
      fs.mkdirSync(path.join(rtSym, ".git", "reftable"), { recursive: true });
      fs.writeFileSync(
        path.join(rtSym, ".git", "HEAD"),
        "ref: refs/heads/.invalid\n",
      );
      fs.writeFileSync(
        path.join(rtSym, ".git", "reftable", "tables.list"),
        "t1.ref\n",
      );
      fs.writeFileSync(
        path.join(rtSym, ".git", "reftable", "t1.ref"),
        buildReftableBuffer({
          version: 1,
          records: [
            { key: "HEAD", valType: 3, target: "refs/heads/feat/reftable-wt" },
          ],
          includeRestartTable: true,
        }),
      );
      let called = false;
      assert.equal(
        resolveGitBranch(rtSym, () => {
          called = true;
          return "fallback";
        }),
        "feat/reftable-wt",
      );
      assert.equal(called, false);

      // Reftable v2 SHA-256 detached OID + peeled OID + tombstone + pre-HEAD restart table.
      const rtV2 = path.join(root, "rt-v2");
      fs.mkdirSync(path.join(rtV2, ".git", "reftable"), { recursive: true });
      fs.writeFileSync(
        path.join(rtV2, ".git", "HEAD"),
        "ref: refs/heads/.invalid\n",
      );
      fs.writeFileSync(
        path.join(rtV2, ".git", "reftable", "tables.list"),
        "t1.ref\nt2.ref\n",
      );
      const sha256Oid = Buffer.alloc(32, 0xab);
      fs.writeFileSync(
        path.join(rtV2, ".git", "reftable", "t1.ref"),
        buildReftableBuffer({
          version: 2,
          hashId: "s256",
          records: [{ key: "HEAD", valType: 1, oidBytes: sha256Oid }],
          includeRestartTable: true,
        }),
      );
      // Newer table contains only pre-HEAD ref + restart table (must not misread restart bytes).
      fs.writeFileSync(
        path.join(rtV2, ".git", "reftable", "t2.ref"),
        buildReftableBuffer({
          version: 2,
          hashId: "s256",
          records: [
            { key: "FETCH_HEAD", valType: 1, oidBytes: Buffer.alloc(32, 0xcd) },
          ],
          includeRestartTable: true,
        }),
      );
      assert.equal(
        resolveGitBranch(rtV2, () => undefined),
        "detached@abababab",
      );

      // Deleted HEAD tombstone in newest table returns undefined (does not fall back to older table).
      fs.writeFileSync(
        path.join(rtV2, ".git", "reftable", "tables.list"),
        "t1.ref\nt3.ref\n",
      );
      fs.writeFileSync(
        path.join(rtV2, ".git", "reftable", "t3.ref"),
        buildReftableBuffer({
          version: 2,
          hashId: "s256",
          records: [{ key: "HEAD", valType: 0 }],
          includeRestartTable: true,
        }),
      );
      assert.equal(
        resolveGitBranch(rtV2, () => "should-not-run"),
        undefined,
      );

      // Unsupported version, truncated block, truncated mid-record, and block-0 overflow
      // in a newer table must fall back to git instead of returning stale older HEAD.
      const rtFallback = path.join(root, "rt-fallback");
      fs.mkdirSync(path.join(rtFallback, ".git", "reftable"), {
        recursive: true,
      });
      fs.writeFileSync(
        path.join(rtFallback, ".git", "HEAD"),
        "ref: refs/heads/.invalid\n",
      );
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t1.ref"),
        buildReftableBuffer({
          version: 1,
          records: [{ key: "HEAD", valType: 3, target: "refs/heads/main" }],
          includeRestartTable: true,
        }),
      );

      const badVersion = buildReftableBuffer({
        version: 1,
        records: [
          { key: "FETCH_HEAD", valType: 1, oidBytes: Buffer.alloc(20) },
        ],
      });
      badVersion[4] = 3;
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-ver.ref"),
        badVersion,
      );

      const validT2 = buildReftableBuffer({
        version: 1,
        records: [{ key: "HEAD", valType: 3, target: "refs/heads/feat/new" }],
      });
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-trunc-blk.ref"),
        validT2.subarray(0, validT2.length - 4),
      );

      const midRecHeader = Buffer.alloc(24);
      midRecHeader.write("REFT", 0, "ascii");
      midRecHeader[4] = 1;
      const midRecBody = Buffer.from([0x00, 0x2b, 0x41, 0x42]);
      const midRecEnd = 24 + 4 + midRecBody.length;
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-trunc-rec.ref"),
        Buffer.concat([
          midRecHeader,
          Buffer.from([0x72, 0x00, 0x00, midRecEnd]),
          midRecBody,
        ]),
      );

      const preHeadBlock = buildReftableBuffer({
        version: 1,
        records: [
          { key: "FETCH_HEAD", valType: 1, oidBytes: Buffer.alloc(20) },
        ],
        includeRestartTable: true,
      });
      const secondRefBlock = Buffer.from([0x72, 0x00, 0x00, 0x10]);
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-overflow.ref"),
        Buffer.concat([preHeadBlock, secondRefBlock]),
      );

      const overflowVarintHeader = Buffer.alloc(24);
      overflowVarintHeader.write("REFT", 0, "ascii");
      overflowVarintHeader[4] = 1;
      const overflowVarintBody = Buffer.from([
        0x00, 0x8e, 0x80, 0x80, 0x80, 0x00, 0x41,
      ]);
      const overflowVarintEnd = 24 + 4 + overflowVarintBody.length;
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-varint-overflow.ref"),
        Buffer.concat([
          overflowVarintHeader,
          Buffer.from([0x72, 0x00, 0x00, overflowVarintEnd]),
          overflowVarintBody,
        ]),
      );

      const updSpillHeader = Buffer.alloc(24);
      updSpillHeader.write("REFT", 0, "ascii");
      updSpillHeader[4] = 1;
      const updSpillBody = Buffer.from([
        0x00,
        (1 << 3) | 0,
        0x41,
        0x80,
        0x00,
        0x00,
        0x1c,
        0x00,
        0x01,
      ]);
      const updSpillEnd = 24 + 4 + updSpillBody.length;
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-upd-spill.ref"),
        Buffer.concat([
          updSpillHeader,
          Buffer.from([0x72, 0x00, 0x00, updSpillEnd]),
          updSpillBody,
        ]),
      );

      const logOnlyHeader = Buffer.alloc(24);
      logOnlyHeader.write("REFT", 0, "ascii");
      logOnlyHeader[4] = 1;
      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "t-log.ref"),
        Buffer.concat([logOnlyHeader, Buffer.from([0x67, 0x00, 0x00, 28])]),
      );

      for (const newest of [
        "t-ver.ref",
        "t-trunc-blk.ref",
        "t-trunc-rec.ref",
        "t-overflow.ref",
        "t-varint-overflow.ref",
        "t-upd-spill.ref",
      ]) {
        fs.writeFileSync(
          path.join(rtFallback, ".git", "reftable", "tables.list"),
          `t1.ref\n${newest}\n`,
        );
        let fallbackCalls = 0;
        assert.equal(
          resolveGitBranch(rtFallback, () => {
            fallbackCalls += 1;
            return "feat/from-git";
          }),
          "feat/from-git",
        );
        assert.equal(fallbackCalls, 1);
      }

      fs.writeFileSync(
        path.join(rtFallback, ".git", "reftable", "tables.list"),
        "t1.ref\nt-log.ref\n",
      );
      let logFallbackCalls = 0;
      assert.equal(
        resolveGitBranch(rtFallback, () => {
          logFallbackCalls += 1;
          return "should-not-run";
        }),
        "main",
      );
      assert.equal(logFallbackCalls, 0);
    } finally {
      fs.rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("budget enforcement and multi-compaction replay", () => {
  test("enforces priority-tiered 4800-char total and 2000-char verbatim budgets", () => {
    const entries = [
      userEntry("u-proh", "RULE-P0: never delete production backups."),
      customEntry("ui-1", UI_PROMPT_CUSTOM_TYPE, {
        schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
        kind: "confirm",
        title: "Approval required",
        toolSummary: "bash: git push origin main",
      }),
    ];
    for (let i = 0; i < 40; i++) {
      entries.push(
        userEntry(
          `u-v-${i}`,
          `Directive note ${i}: custom domain invariant ${"detail ".repeat(35)}end-${i}.`,
        ),
      );
    }
    entries.push(compactionEntry("c1", "c1"));

    const formatted = renderLedger(entries, {
      cwd: "/repo/wt",
      gitBranch: "feat/budget",
    });
    assert.ok(formatted.length <= DEFAULT_MAX_LEDGER_CHARS);
    assert.match(formatted, /RULE-P0/);
    assert.match(formatted, /git push origin main/);
    const verbatimIdx = formatted.indexOf("Compacted User Directives");
    if (verbatimIdx >= 0) {
      assert.ok(
        formatted.length - verbatimIdx <= DEFAULT_MAX_VERBATIM_CHARS + 120,
      );
    }
  });

  test("replays multi-compaction, /new, --fork, and /tree isolation on one extension instance", () => {
    const { emit } = createPiHarness(
      {},
      { resolveGitBranch: () => "feat/replay" },
    );

    const sessA = [
      userEntry("a-u1", "LEAK-CANARY-99: never deploy on Fridays."),
      compactionEntry("a-c1", "a-c1"),
    ];
    const resA = emit(
      "context",
      { messages: [compactionSummaryMsg("A"), userMsg("check")] },
      {
        cwd: "/repo",
        getContextUsage: () => ({ tokens: 1000, contextWindow: 200000 }),
        sessionManager: { getSessionId: () => "A", getBranch: () => sessA },
      },
    );
    assert.match(resA.messages[1].content, /LEAK-CANARY-99/);

    emit("session_shutdown", { reason: "new" }, {});
    emit("session_start", { reason: "new" }, {});

    const sessB = [
      userEntry("b-u1", "ROOT-RULE-31: keep API backward-compatible."),
      compactionEntry("b-c1", "b-c1"),
    ];
    const resB = emit(
      "context",
      { messages: [compactionSummaryMsg("B"), userMsg("check")] },
      {
        cwd: "/repo",
        getContextUsage: () => ({ tokens: 1000, contextWindow: 200000 }),
        sessionManager: { getSessionId: () => "B", getBranch: () => sessB },
      },
    );
    assert.match(resB.messages[1].content, /ROOT-RULE-31/);
    assert.doesNotMatch(resB.messages[1].content, /LEAK-CANARY-99/);
  });
});
