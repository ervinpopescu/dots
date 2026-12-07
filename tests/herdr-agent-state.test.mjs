import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import herdrAgentState, {
  isHerdrAgentStateEnabled,
  parseDurationEnv,
} from "../dot_pi/private_agent/extensions/herdr-agent-state.ts";

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function waitFor(predicate, timeoutMs = 1500) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (predicate()) {
      return;
    }
    await sleep(10);
  }
  assert.fail(`condition not met within ${timeoutMs}ms`);
}

function createExtensionHarness() {
  const handlers = new Map();
  const eventHandlers = new Map();
  const pi = {
    on(event, handler) {
      handlers.set(event, handler);
    },
    events: {
      on(event, handler) {
        eventHandlers.set(event, handler);
        return () => {};
      },
    },
  };
  return { handlers, eventHandlers, pi };
}

function piContext(
  isIdle,
  {
    mode = "tui",
    sessionFile = "/tmp/pi-session.jsonl",
    sessionId = "sess-1",
  } = {},
) {
  return {
    mode,
    isIdle,
    sessionManager: {
      getSessionFile: () => sessionFile,
      getSessionId: () => sessionId,
    },
  };
}

function stateReports(requests) {
  return requests
    .filter((req) => req.method === "pane.report_agent")
    .map((req) => req.params.state);
}

async function withRecordingServer(fn) {
  const dir = await mkdtemp(join(tmpdir(), "herdr-agent-state-test-"));
  const socketPath = join(dir, "herdr.sock");
  const requests = [];

  const server = createServer((socket) => {
    let buffer = "";
    socket.setEncoding("utf8");
    socket.on("data", (chunk) => {
      buffer += chunk;
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (!line.trim()) continue;
        requests.push(JSON.parse(line));
        socket.write('{"ok":true}\n');
      }
    });
  });

  await new Promise((resolve) => server.listen(socketPath, resolve));
  try {
    await fn({ socketPath, requests });
  } finally {
    await new Promise((resolve, reject) =>
      server.close((err) => (err ? reject(err) : resolve())),
    );
    await rm(dir, { recursive: true, force: true });
  }
}

async function startWorkingSession(socketPath, requests, extraEnv = {}) {
  const harness = createExtensionHarness();
  herdrAgentState(harness.pi, {
    HERDR_ENV: "1",
    HERDR_SOCKET_PATH: socketPath,
    HERDR_PANE_ID: "%42",
    HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS: "0",
    ...extraEnv,
  });

  const session = { idle: true };
  const context = piContext(() => session.idle);

  await harness.handlers.get("session_start")?.({ reason: "startup" }, context);
  await waitFor(() => stateReports(requests).length === 1);

  session.idle = false;
  harness.handlers.get("agent_start")?.({}, context);
  await waitFor(() => stateReports(requests).length === 2);

  return { ...harness, context, session };
}

test("isHerdrAgentStateEnabled requires HERDR_ENV=1, socket, and pane id", () => {
  assert.equal(isHerdrAgentStateEnabled({}), false);
  assert.equal(
    isHerdrAgentStateEnabled({
      HERDR_ENV: "0",
      HERDR_SOCKET_PATH: "/tmp/s.sock",
      HERDR_PANE_ID: "%1",
    }),
    false,
  );
  assert.equal(
    isHerdrAgentStateEnabled({
      HERDR_ENV: "1",
      HERDR_SOCKET_PATH: "/tmp/s.sock",
      HERDR_PANE_ID: "%1",
    }),
    true,
  );
});

test("parseDurationEnv falls back on unset, empty, negative, or non-numeric values", () => {
  assert.equal(parseDurationEnv("X", 1500, {}), 1500);
  assert.equal(parseDurationEnv("X", 1500, { X: "" }), 1500);
  assert.equal(parseDurationEnv("X", 1500, { X: "-5" }), 1500);
  assert.equal(parseDurationEnv("X", 1500, { X: "abc" }), 1500);
  assert.equal(parseDurationEnv("X", 1500, { X: "0" }), 0);
  assert.equal(parseDurationEnv("X", 1500, { X: "250" }), 250);
});

test("keeps pane working after agent_settled while herdr:busy is active", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers, eventHandlers } =
      await startWorkingSession(socketPath, requests);

    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    session.idle = true;
    handlers.get("agent_settled")?.({}, context);
    await sleep(30);
    assert.deepEqual(stateReports(requests), ["idle", "working"]);

    eventHandlers.get("herdr:busy")?.({ active: false });
    await waitFor(() => stateReports(requests).length === 3);
    assert.deepEqual(stateReports(requests), ["idle", "working", "idle"]);
  });
});

test("busy relabel pair does not flash idle", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers, eventHandlers } =
      await startWorkingSession(socketPath, requests, {
        HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS: "50",
      });

    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    session.idle = true;
    handlers.get("agent_settled")?.({}, context);

    // pi-subagents closes the previous raise before re-raising with a new label.
    eventHandlers.get("herdr:busy")?.({ active: false });
    eventHandlers.get("herdr:busy")?.({ active: true, label: "2 subagents" });
    await sleep(80);
    assert.deepEqual(stateReports(requests), ["idle", "working"]);
  });
});

test("holds idle during handoff while parent wakes after last subagent finishes", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers, eventHandlers } =
      await startWorkingSession(socketPath, requests, {
        HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS: "120",
      });

    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    session.idle = true;
    handlers.get("agent_settled")?.({}, context);

    eventHandlers.get("herdr:busy")?.({ active: false });
    await sleep(30);
    session.idle = false;
    handlers.get("agent_start")?.({}, context);
    await sleep(160);
    assert.deepEqual(stateReports(requests), ["idle", "working"]);

    session.idle = true;
    handlers.get("agent_settled")?.({}, context);
    await waitFor(() => stateReports(requests).length === 3);
    assert.deepEqual(stateReports(requests), ["idle", "working", "idle"]);
  });
});

test("reports idle once handoff debounce expires without a new turn", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers, eventHandlers } =
      await startWorkingSession(socketPath, requests, {
        HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS: "60",
      });

    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    session.idle = true;
    handlers.get("agent_settled")?.({}, context);

    eventHandlers.get("herdr:busy")?.({ active: false });
    await sleep(20);
    assert.deepEqual(stateReports(requests), ["idle", "working"]);

    await waitFor(() => stateReports(requests).length === 3);
    assert.deepEqual(stateReports(requests), ["idle", "working", "idle"]);
  });
});

test("counts busy raised before session_start (reload mid-run)", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { handlers, eventHandlers, pi } = createExtensionHarness();
    herdrAgentState(pi, {
      HERDR_ENV: "1",
      HERDR_SOCKET_PATH: socketPath,
      HERDR_PANE_ID: "%42",
      HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS: "0",
    });

    const context = piContext(() => true);
    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    await handlers.get("session_start")?.({ reason: "reload" }, context);
    await waitFor(() => stateReports(requests).length === 1);
    assert.deepEqual(stateReports(requests), ["working"]);
  });
});

test("blocked takes precedence over busy and restores working on unblock", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers, eventHandlers } =
      await startWorkingSession(socketPath, requests);

    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    eventHandlers.get("herdr:blocked")?.({ active: true, label: "Approval" });
    await waitFor(() => stateReports(requests).length === 3);

    session.idle = true;
    handlers.get("agent_settled")?.({}, context);
    eventHandlers.get("herdr:blocked")?.({ active: false });
    await waitFor(() => stateReports(requests).length === 4);

    assert.deepEqual(stateReports(requests), [
      "idle",
      "working",
      "blocked",
      "working",
    ]);
    const blockedReq = requests.find(
      (r) => r.method === "pane.report_agent" && r.params.state === "blocked",
    );
    assert.equal(blockedReq.params.message, "Approval");
  });
});

test("normal turn without subagents transitions idle -> working -> idle with monotonic seq", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers } = await startWorkingSession(
      socketPath,
      requests,
    );

    session.idle = true;
    handlers.get("agent_settled")?.({}, context);
    await waitFor(() => stateReports(requests).length === 3);
    assert.deepEqual(stateReports(requests), ["idle", "working", "idle"]);

    const seqs = requests.map((r) => r.params.seq);
    for (let i = 1; i < seqs.length; i += 1) {
      assert.ok(seqs[i] > seqs[i - 1], `seq must strictly increase: ${seqs}`);
    }
    const sessionReq = requests.find(
      (r) => r.method === "pane.report_agent_session",
    );
    assert.equal(sessionReq.params.agent_session_path, "/tmp/pi-session.jsonl");
  });
});

test("ignores non-TUI sessions and cancels pending idle timer on shutdown", async () => {
  await withRecordingServer(async ({ socketPath, requests }) => {
    const { handlers, pi } = createExtensionHarness();
    herdrAgentState(pi, {
      HERDR_ENV: "1",
      HERDR_SOCKET_PATH: socketPath,
      HERDR_PANE_ID: "%42",
    });

    const rpcCtx = piContext(() => false, { mode: "rpc" });
    await handlers.get("session_start")?.({ reason: "startup" }, rpcCtx);
    handlers.get("agent_start")?.({}, rpcCtx);
    await sleep(30);
    assert.deepEqual(requests, []);
  });

  await withRecordingServer(async ({ socketPath, requests }) => {
    const { context, session, handlers, eventHandlers } =
      await startWorkingSession(socketPath, requests, {
        HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS: "80",
      });

    eventHandlers.get("herdr:busy")?.({ active: true, label: "1 subagent" });
    session.idle = true;
    handlers.get("agent_settled")?.({}, context);
    eventHandlers.get("herdr:busy")?.({ active: false });
    handlers.get("session_shutdown")?.({}, context);
    await sleep(120);
    assert.deepEqual(stateReports(requests), ["idle", "working"]);
  });
});
