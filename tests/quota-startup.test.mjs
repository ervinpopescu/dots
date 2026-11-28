import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import quotaStartup from "../dot_pi/private_agent/extensions/quota-startup.ts";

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

function setupFixture() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "quota-startup-test-"));
  const runtimeDir = path.join(root, "runtime");
  const binDir = path.join(root, ".local", "bin");
  fs.mkdirSync(runtimeDir, { recursive: true });
  fs.mkdirSync(binDir, { recursive: true });

  const handlers = new Map();
  quotaStartup({
    on(name, handler) {
      handlers.set(name, handler);
    },
  });

  const runBeforeStart = (sections = {}) => {
    const event = {
      type: "before_agent_start",
      messageType: "user",
      prompt: "hi",
      systemPrompt: "",
      systemPromptOptions: { sections },
    };
    return handlers
      .get("before_agent_start")(event, {})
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
