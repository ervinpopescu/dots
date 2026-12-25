import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import quotaStartup, {
  cacheFilePath,
  googleDailyCapUsd,
  resetSpendCacheForTesting,
  scanGoogleSpentTodayUsd,
} from "../dot_pi/private_agent/extensions/quota-startup.ts";

function withEnv(values, fn) {
  const prev = new Map();
  for (const [k, v] of Object.entries(values)) {
    prev.set(k, process.env[k]);
    if (v === undefined) delete process.env[k];
    else process.env[k] = v;
  }
  return Promise.resolve()
    .then(fn)
    .finally(() => {
      for (const [k, v] of prev) {
        if (v === undefined) delete process.env[k];
        else process.env[k] = v;
      }
    });
}

function setupFixture(options) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "quota-startup-test-"));
  const runtimeDir = path.join(root, "runtime");
  const binDir = path.join(root, ".local", "bin");
  fs.mkdirSync(runtimeDir, { recursive: true });
  fs.mkdirSync(binDir, { recursive: true });

  const handlers = new Map();
  quotaStartup(
    {
      on(name, handler) {
        handlers.set(name, handler);
      },
    },
    options,
  );

  const runBeforeStart = (sections = {}, ctx = {}) => {
    const event = {
      type: "before_agent_start",
      messageType: "user",
      prompt: "hi",
      systemPrompt: "",
      systemPromptOptions: { sections },
    };
    return handlers
      .get("before_agent_start")(event, ctx)
      .then((res) => ({ event, res }));
  };

  return { root, runtimeDir, binDir, handlers, runBeforeStart };
}

function writeFakeQuotaWatch(binDir, scriptBody) {
  const target = path.join(binDir, "quota-watch");
  fs.writeFileSync(target, `#!/bin/sh\n${scriptBody}\n`, { mode: 0o755 });
  return target;
}

test("uses fresh cache without executing quota-watch", async () => {
  const f = setupFixture();
  const countFile = path.join(f.root, "calls");
  writeFakeQuotaWatch(
    f.binDir,
    `echo called >> "${countFile}"\necho "12:00:00Z baseline model=fresh"`,
  );
  const cachePath = path.join(f.runtimeDir, "quota-watch-cache.txt");
  fs.writeFileSync(cachePath, "11:59:00Z baseline model=cached-ok\n");

  try {
    await withEnv(
      { XDG_RUNTIME_DIR: f.runtimeDir, HOME: f.root, PATH: "/usr/bin:/bin" },
      async () => {
        const { event } = await f.runBeforeStart();
        assert.equal(
          event.systemPromptOptions.sections.quota_baseline,
          "11:59:00Z baseline model=cached-ok",
        );
        assert.equal(fs.existsSync(countFile), false);
      },
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("refreshes stale cache, writes atomically, and injects once per session", async () => {
  const f = setupFixture();
  const countFile = path.join(f.root, "calls");
  writeFakeQuotaWatch(
    f.binDir,
    `echo called >> "${countFile}"\necho "12:05:00Z baseline model=refreshed"`,
  );
  const cachePath = path.join(f.runtimeDir, "quota-watch-cache.txt");
  fs.writeFileSync(cachePath, "11:00:00Z baseline model=stale\n");
  const oldTime = new Date(Date.now() - 200_000);
  fs.utimesSync(cachePath, oldTime, oldTime);

  try {
    await withEnv(
      { XDG_RUNTIME_DIR: f.runtimeDir, HOME: f.root, PATH: "/usr/bin:/bin" },
      async () => {
        const turn1 = await f.runBeforeStart();
        assert.equal(
          turn1.event.systemPromptOptions.sections.quota_baseline,
          "12:05:00Z baseline model=refreshed",
        );
        assert.equal(
          fs.readFileSync(cachePath, "utf8").trim(),
          "12:05:00Z baseline model=refreshed",
        );

        // Turn 2: does not re-run quota-watch even if cache deleted, keeps section stable
        fs.unlinkSync(cachePath);
        const turn2 = await f.runBeforeStart();
        assert.equal(
          turn2.event.systemPromptOptions.sections.quota_baseline,
          "12:05:00Z baseline model=refreshed",
        );
        assert.equal(
          fs.readFileSync(countFile, "utf8").trim().split("\n").length,
          1,
        );

        // New session resets injected state and re-fetches
        f.handlers.get("session_start")();
        const turn3 = await f.runBeforeStart();
        assert.equal(
          turn3.event.systemPromptOptions.sections.quota_baseline,
          "12:05:00Z baseline model=refreshed",
        );
        assert.equal(
          fs.readFileSync(countFile, "utf8").trim().split("\n").length,
          2,
        );
      },
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("fails open quietly when quota-watch errors or is missing", async () => {
  const f = setupFixture();
  writeFakeQuotaWatch(f.binDir, "exit 1");

  try {
    await withEnv(
      { XDG_RUNTIME_DIR: f.runtimeDir, HOME: f.root, PATH: "/usr/bin:/bin" },
      async () => {
        const { event, res } = await f.runBeforeStart();
        assert.equal(res, undefined);
        assert.equal(
          event.systemPromptOptions.sections.quota_baseline,
          undefined,
        );
        assert.equal(
          fs.existsSync(path.join(f.runtimeDir, "quota-watch-cache.txt")),
          false,
        );
      },
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

function makeCtx(provider) {
  const notifications = [];
  let aborted = false;
  return {
    model: provider ? { provider } : undefined,
    ui: {
      notify(message, type) {
        notifications.push({ message, type });
      },
    },
    abort() {
      aborted = true;
    },
    get aborted() {
      return aborted;
    },
    notifications,
  };
}

function sessionLine({
  type = "message",
  role = "assistant",
  provider = "google",
  timestamp = "2026-06-15T12:00:00.000Z",
  total = 0,
}) {
  return JSON.stringify({
    type,
    timestamp,
    message: {
      role,
      provider,
      usage: { cost: { total } },
    },
  });
}

test("scanGoogleSpentTodayUsd filters stale mtime, pre-midnight entries, and non-google providers", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "quota-scan-test-"));
  const sessionsDir = path.join(root, "sessions");
  const nestedDir = path.join(sessionsDir, "proj-a", "run-0");
  fs.mkdirSync(nestedDir, { recursive: true });

  const now = new Date("2026-06-15T15:30:00.000Z");
  const beforeMidnight = new Date("2026-06-14T23:59:59.000Z");
  const todayTime = new Date("2026-06-15T12:00:00.000Z");

  const staleFile = path.join(sessionsDir, "stale.jsonl");
  fs.writeFileSync(
    staleFile,
    `${sessionLine({ total: 99.5, timestamp: "2026-06-15T01:00:00.000Z" })}\n`,
  );
  fs.utimesSync(staleFile, beforeMidnight, beforeMidnight);

  const activeFile = path.join(nestedDir, "session.jsonl");
  fs.writeFileSync(
    activeFile,
    [
      "not-json-at-all",
      sessionLine({ total: 20, timestamp: "2026-06-14T23:59:59.999Z" }),
      sessionLine({ provider: "openai-codex", total: 40 }),
      sessionLine({ provider: "antigravity", total: 30 }),
      sessionLine({ type: "compaction", total: 15 }),
      sessionLine({ role: "user", total: 12 }),
      sessionLine({ total: 12.25, timestamp: "2026-06-15T00:00:00.000Z" }),
      sessionLine({ total: 38.5, timestamp: "2026-06-15T14:00:00.000Z" }),
    ].join("\n") + "\n",
  );
  fs.utimesSync(activeFile, todayTime, todayTime);

  try {
    const spent = scanGoogleSpentTodayUsd(sessionsDir, now);
    assert.equal(spent, 50.75);
    assert.equal(scanGoogleSpentTodayUsd(path.join(root, "missing"), now), 0);
  } finally {
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("input blocks google when spent >= 50 and allows openai-codex", () => {
  const f = setupFixture({ spentFn: () => 50 });
  try {
    const googleCtx = makeCtx("google");
    const googleRes = f.handlers.get("input")(
      { type: "input", text: "hi" },
      googleCtx,
    );
    assert.deepEqual(googleRes, { action: "handled" });
    assert.equal(googleCtx.notifications.length, 1);
    assert.equal(googleCtx.notifications[0].type, "error");

    const codexCtx = makeCtx("openai-codex");
    const codexRes = f.handlers.get("input")(
      { type: "input", text: "hi" },
      codexCtx,
    );
    assert.equal(codexRes, undefined);
    assert.equal(codexCtx.notifications.length, 0);
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("before_agent_start and turn_start abort google at cap while preserving baseline otherwise", async () => {
  let spent = 52;
  const f = setupFixture({ spentFn: () => spent });
  const cachePath = path.join(f.runtimeDir, "quota-watch-cache.txt");
  fs.writeFileSync(cachePath, "12:00:00Z baseline model=cached-ok\n");

  try {
    await withEnv({ XDG_RUNTIME_DIR: f.runtimeDir, HOME: f.root }, async () => {
      const googleCtx = makeCtx("google");
      const blocked = await f.runBeforeStart({}, googleCtx);
      assert.equal(blocked.res, undefined);
      assert.equal(
        blocked.event.systemPromptOptions.sections.quota_baseline,
        undefined,
      );
      assert.equal(googleCtx.aborted, true);
      assert.equal(googleCtx.notifications[0].type, "error");

      const turnCtx = makeCtx("google");
      f.handlers.get("turn_start")(
        { type: "turn_start", turnIndex: 0, timestamp: 1 },
        turnCtx,
      );
      assert.equal(turnCtx.aborted, true);
      assert.equal(turnCtx.notifications[0].type, "error");

      // Non-Google still gets baseline even when Google spend >= 50
      const codexCtx = makeCtx("openai-codex");
      const allowedCodex = await f.runBeforeStart({}, codexCtx);
      assert.equal(codexCtx.aborted, false);
      assert.equal(
        allowedCodex.event.systemPromptOptions.sections.quota_baseline,
        "12:00:00Z baseline model=cached-ok",
      );

      // Google under cap gets baseline and is not aborted
      spent = 10;
      f.handlers.get("session_start")();
      const underCapCtx = makeCtx("google");
      const allowedGoogle = await f.runBeforeStart({}, underCapCtx);
      assert.equal(underCapCtx.aborted, false);
      assert.equal(
        allowedGoogle.event.systemPromptOptions.sections.quota_baseline,
        "12:00:00Z baseline model=cached-ok",
      );
    });
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("tool_call blocks google parent and google subagent/OrchestrationCreate while allowing non-google", () => {
  const f = setupFixture({ spentFn: () => 50 });
  const toolCall = f.handlers.get("tool_call");
  const cacheWarm = f.handlers.get("cache_warming_decision");

  try {
    // Parent on google: blocks any tool call and stops cache warming
    const googleCtx = makeCtx("google");
    const directRes = toolCall(
      { type: "tool_call", toolCallId: "1", toolName: "bash", input: {} },
      googleCtx,
    );
    assert.equal(directRes.block, true);
    assert.equal(directRes.terminate, true);
    assert.deepEqual(cacheWarm({ type: "cache_warming_decision" }, googleCtx), {
      action: "stop",
    });

    // Parent on openai-codex: blocks subagent/OrchestrationCreate targeting google/*
    const codexCtx = makeCtx("openai-codex");
    assert.equal(
      cacheWarm({ type: "cache_warming_decision" }, codexCtx),
      undefined,
    );
    assert.equal(
      toolCall(
        { type: "tool_call", toolCallId: "2", toolName: "bash", input: {} },
        codexCtx,
      ),
      undefined,
    );

    const subDirect = toolCall(
      {
        type: "tool_call",
        toolCallId: "3",
        toolName: "subagent",
        input: { model: "Google/gemini-helium:high" },
      },
      codexCtx,
    );
    assert.equal(subDirect.block, true);
    assert.equal(subDirect.terminate, true);

    const subTasks = toolCall(
      {
        type: "tool_call",
        toolCallId: "4",
        toolName: "subagent",
        input: {
          args: {
            tasks: [
              { model: "antigravity/gemini-helium:high" },
              { model: "google/gemini-helium" },
            ],
          },
        },
      },
      codexCtx,
    );
    assert.equal(subTasks.block, true);
    assert.equal(subTasks.terminate, true);

    const orchDirect = toolCall(
      {
        type: "tool_call",
        toolCallId: "5",
        toolName: "OrchestrationCreate",
        input: { model: "google/gemini-helium:high" },
      },
      codexCtx,
    );
    assert.equal(orchDirect.block, true);
    assert.equal(orchDirect.terminate, true);

    const orchWork = toolCall(
      {
        type: "tool_call",
        toolCallId: "6",
        toolName: "OrchestrationCreate",
        input: {
          work: [
            { model: "openai-codex/gpt-6.2-sol:medium" },
            { model: "GOOGLE/gemini-helium:high" },
          ],
        },
      },
      codexCtx,
    );
    assert.equal(orchWork.block, true);
    assert.equal(orchWork.terminate, true);

    // Allows antigravity and openai-codex targets
    assert.equal(
      toolCall(
        {
          type: "tool_call",
          toolCallId: "7",
          toolName: "subagent",
          input: {
            args: { tasks: [{ model: "antigravity/gemini-helium:high" }] },
          },
        },
        codexCtx,
      ),
      undefined,
    );
    assert.equal(
      toolCall(
        {
          type: "tool_call",
          toolCallId: "8",
          toolName: "OrchestrationCreate",
          input: { work: [{ model: "openai-codex/gpt-6.2-sol:medium" }] },
        },
        codexCtx,
      ),
      undefined,
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("GOOGLE_DAILY_USD env override controls cap and 0 disables", async () => {
  assert.equal(googleDailyCapUsd({}), 50);
  assert.equal(googleDailyCapUsd({ GOOGLE_DAILY_USD: "" }), 50);
  assert.equal(googleDailyCapUsd({ GOOGLE_DAILY_USD: "10" }), 10);
  assert.equal(googleDailyCapUsd({ GOOGLE_DAILY_USD: "0" }), undefined);
  assert.equal(googleDailyCapUsd({ GOOGLE_DAILY_USD: "-5" }), undefined);
  assert.equal(googleDailyCapUsd({ GOOGLE_DAILY_USD: "nope" }), undefined);

  const f = setupFixture({ spentFn: () => 10 });
  const googleCtx = makeCtx("google");

  try {
    await withEnv({ GOOGLE_DAILY_USD: "10" }, () => {
      assert.deepEqual(
        f.handlers.get("input")({ type: "input", text: "hi" }, googleCtx),
        {
          action: "handled",
        },
      );
    });

    await withEnv({ GOOGLE_DAILY_USD: "0" }, () => {
      assert.equal(
        f.handlers.get("input")({ type: "input", text: "hi" }, googleCtx),
        undefined,
      );
    });
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("tool_call blocks google via chain, workflow string/file, and omitted defaultModel", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "quota-bypass-test-"));
  const googleSettings = path.join(root, "google-settings.json");
  fs.writeFileSync(
    googleSettings,
    JSON.stringify({
      subagents: {
        defaultModel: "google/gemini-helium:high",
        defaultProvider: "google",
        agentOverrides: {
          codexWorker: { model: "openai-codex/gpt-6.2-sol:medium" },
        },
      },
    }),
  );
  const workflowFile = path.join(root, "flow.js");
  fs.writeFileSync(
    workflowFile,
    'await runs.run({ agent: "worker", model: "google/gemini-helium:high" });\n',
  );

  const f = setupFixture({ spentFn: () => 50, settingsPath: googleSettings });
  const toolCall = f.handlers.get("tool_call");
  const codexCtx = makeCtx("openai-codex");

  try {
    const chainRes = toolCall(
      {
        type: "tool_call",
        toolCallId: "c1",
        toolName: "subagent",
        input: {
          chain: [
            { model: "openai-codex/gpt-6.2-sol:medium" },
            { model: "google/gemini-helium:high" },
          ],
        },
      },
      codexCtx,
    );
    assert.equal(chainRes.block, true);

    const wfInline = toolCall(
      {
        type: "tool_call",
        toolCallId: "w1",
        toolName: "subagent",
        input: {
          workflow: 'runs.run({ model: "google/gemini-helium" })',
        },
      },
      codexCtx,
    );
    assert.equal(wfInline.block, true);

    const wfFile = toolCall(
      {
        type: "tool_call",
        toolCallId: "w2",
        toolName: "subagent",
        input: { workflow: workflowFile },
      },
      codexCtx,
    );
    assert.equal(wfFile.block, true);

    const wfFenced = toolCall(
      {
        type: "tool_call",
        toolCallId: "w3",
        toolName: "subagent",
        input: {
          workflow: true,
          task: '```js workflow\nruns.run({ model: "google/gemini-helium" })\n```',
        },
      },
      codexCtx,
    );
    assert.equal(wfFenced.block, true);

    const omittedModel = toolCall(
      {
        type: "tool_call",
        toolCallId: "d1",
        toolName: "subagent",
        input: { agent: "worker", task: "do work" },
      },
      codexCtx,
    );
    assert.equal(omittedModel.block, true);

    assert.equal(
      toolCall(
        {
          type: "tool_call",
          toolCallId: "ok1",
          toolName: "subagent",
          input: { agent: "codexWorker", task: "do work" },
        },
        codexCtx,
      ),
      undefined,
    );
    assert.equal(
      toolCall(
        {
          type: "tool_call",
          toolCallId: "ok2",
          toolName: "subagent",
          input: { model: "openai-codex/gpt-6.2-sol:medium", task: "do work" },
        },
        codexCtx,
      ),
      undefined,
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("scanGoogleSpentTodayUsd incrementally reads appended bytes without losing totals", () => {
  resetSpendCacheForTesting();
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "quota-inc-test-"));
  const sessionsDir = path.join(root, "sessions");
  fs.mkdirSync(sessionsDir, { recursive: true });
  const now = new Date("2026-06-15T15:30:00.000Z");
  const file = path.join(sessionsDir, "inc.jsonl");

  try {
    fs.writeFileSync(file, `${sessionLine({ total: 10 })}\n`);
    fs.utimesSync(file, now, now);
    assert.equal(scanGoogleSpentTodayUsd(sessionsDir, now), 10);

    fs.appendFileSync(file, `${sessionLine({ total: 15.5 })}\n`);
    const later = new Date(now.getTime() + 2000);
    fs.utimesSync(file, later, later);
    assert.equal(scanGoogleSpentTodayUsd(sessionsDir, now), 25.5);
  } finally {
    resetSpendCacheForTesting();
    fs.rmSync(root, { recursive: true, force: true });
  }
});

test("cacheFilePath falls back to HOME/.cache instead of /tmp when XDG_RUNTIME_DIR is unset", async () => {
  const f = setupFixture();
  writeFakeQuotaWatch(f.binDir, 'echo "12:00:00Z baseline model=home-cache"');

  try {
    await withEnv(
      { XDG_RUNTIME_DIR: undefined, HOME: f.root, PATH: "/usr/bin:/bin" },
      async () => {
        const expected = path.join(f.root, ".cache", "quota-watch-cache.txt");
        assert.equal(cacheFilePath(), expected);
        assert.equal(
          expected.startsWith(os.tmpdir() + path.sep + "quota-watch-cache"),
          false,
        );

        await f.runBeforeStart();
        assert.equal(fs.existsSync(expected), true);
        assert.equal(fs.statSync(path.dirname(expected)).mode & 0o777, 0o700);
      },
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});

test("refreshes baseline mid-session after refreshIntervalMs and immediately on low-threshold cache crossing", async () => {
  let clockMs = Date.now();
  const f = setupFixture({
    now: () => new Date(clockMs),
    refreshIntervalMs: 600_000,
  });
  const countFile = path.join(f.root, "calls");
  writeFakeQuotaWatch(
    f.binDir,
    `n=$(wc -l < "${countFile}" 2>/dev/null || echo 0)
echo call >> "${countFile}"
echo "12:0$((n)).00Z baseline model=antigravity/gemini-helium:high codex=60% gemini=70% claude=50% planner=ok"`,
  );
  const cachePath = path.join(f.runtimeDir, "quota-watch-cache.txt");

  try {
    await withEnv(
      { XDG_RUNTIME_DIR: f.runtimeDir, HOME: f.root, PATH: "/usr/bin:/bin" },
      async () => {
        const t1 = await f.runBeforeStart();
        assert.match(
          t1.event.systemPromptOptions.sections.quota_baseline,
          /gemini=70%/,
        );
        assert.equal(
          fs.readFileSync(countFile, "utf8").trim().split("\n").length,
          1,
        );

        // Within debounce window, healthy cache update does not spawn or swap
        clockMs += 60_000;
        const lowLine =
          "12:01:00Z baseline model=openai-codex/gpt-6.2-sol:medium codex=60% gemini=15% claude=50% planner=ok";
        fs.writeFileSync(cachePath, `${lowLine}\n`);
        const t2Time = new Date(clockMs);
        fs.utimesSync(cachePath, t2Time, t2Time);

        const t2 = await f.runBeforeStart();
        assert.equal(
          t2.event.systemPromptOptions.sections.quota_baseline,
          lowLine,
        );
        assert.equal(
          fs.readFileSync(countFile, "utf8").trim().split("\n").length,
          1,
        );

        // After refreshIntervalMs, stale cache triggers a fresh quota-watch call
        clockMs += 601_000;
        const t3 = await f.runBeforeStart();
        assert.match(
          t3.event.systemPromptOptions.sections.quota_baseline,
          /12:01\.00Z/,
        );
        assert.equal(
          fs.readFileSync(countFile, "utf8").trim().split("\n").length,
          2,
        );
      },
    );
  } finally {
    fs.rmSync(f.root, { recursive: true, force: true });
  }
});
