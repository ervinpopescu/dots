import assert from "node:assert/strict";
import test from "node:test";
import herdrUiPromptBridge, {
  isHerdrEnabled,
  resolvePromptLabel,
} from "../dot_pi/private_agent/extensions/herdr-ui-prompt-bridge.ts";

const HERDR_ENV = {
  HERDR_ENV: "1",
  HERDR_SOCKET_PATH: "/tmp/herdr-test.sock",
  HERDR_PANE_ID: "%42",
};

function createPiHarness(env = HERDR_ENV) {
  const lifecycle = new Map();
  const eventListeners = new Map();
  const emitted = [];

  const pi = {
    on(name, handler) {
      if (!lifecycle.has(name)) lifecycle.set(name, []);
      lifecycle.get(name).push(handler);
    },
    events: {
      on(name, handler) {
        if (!eventListeners.has(name)) eventListeners.set(name, []);
        eventListeners.get(name).push(handler);
      },
      emit(name, data) {
        emitted.push({ name, data });
        for (const handler of eventListeners.get(name) ?? []) {
          handler(data);
        }
      },
    },
  };

  herdrUiPromptBridge(pi, env);

  const trigger = (name, event = {}, ctx = undefined) => {
    for (const handler of lifecycle.get(name) ?? []) {
      handler(event, ctx);
    }
  };

  return { pi, lifecycle, eventListeners, emitted, trigger };
}

function tuiContext({ idle = false, mode = "tui" } = {}) {
  return {
    mode,
    isIdle: () => idle,
  };
}

test("isHerdrEnabled requires HERDR_ENV=1, HERDR_SOCKET_PATH, and HERDR_PANE_ID", () => {
  assert.equal(isHerdrEnabled({}), false);
  assert.equal(
    isHerdrEnabled({
      HERDR_ENV: "0",
      HERDR_SOCKET_PATH: "/tmp/s",
      HERDR_PANE_ID: "%1",
    }),
    false,
  );
  assert.equal(
    isHerdrEnabled({
      HERDR_ENV: "1",
      HERDR_SOCKET_PATH: "",
      HERDR_PANE_ID: "%1",
    }),
    false,
  );
  assert.equal(
    isHerdrEnabled({
      HERDR_ENV: "1",
      HERDR_SOCKET_PATH: "/tmp/s",
      HERDR_PANE_ID: "",
    }),
    false,
  );
  assert.equal(isHerdrEnabled(HERDR_ENV), true);
});

test("bridge is a complete no-op outside Herdr environment", () => {
  const h = createPiHarness({ HERDR_ENV: "0" });
  assert.equal(h.lifecycle.size, 0);
});

test("resolvePromptLabel prefers trimmed title, maps known interactive tools, and falls back cleanly", () => {
  assert.equal(
    resolvePromptLabel({ kind: "select", title: "  Choose branch  " }, [
      "question",
    ]),
    "Choose branch",
  );
  assert.equal(
    resolvePromptLabel({ kind: "custom", title: "   " }, ["question"]),
    "Answer question",
  );
  assert.equal(
    resolvePromptLabel({ kind: "custom", title: undefined }, ["questionnaire"]),
    "Answer questionnaire",
  );
  assert.equal(
    resolvePromptLabel({ kind: "custom" }, ["plan_mode_question"]),
    "Answer plan questions",
  );
  assert.equal(
    resolvePromptLabel({ kind: "custom" }, ["question", "custom_picker"]),
    "Waiting for input (custom_picker)",
  );
  assert.equal(resolvePromptLabel({ kind: "custom" }, []), "Waiting for input");
  assert.equal(resolvePromptLabel(undefined, ["   "]), "Waiting for input");
});

test("question, questionnaire, and plan_mode_question mid-turn prompts emit blocked labels and unblock on ui_prompt_end", () => {
  const cases = [
    ["question", "Answer question"],
    ["questionnaire", "Answer questionnaire"],
    ["plan_mode_question", "Answer plan questions"],
  ];

  for (const [toolName, expectedLabel] of cases) {
    const h = createPiHarness();
    h.trigger("session_start", {}, tuiContext({ idle: true }));
    h.trigger("agent_start", {}, tuiContext({ idle: false }));
    h.trigger(
      "tool_execution_start",
      { toolCallId: `call-${toolName}`, toolName },
      tuiContext({ idle: false }),
    );
    h.trigger(
      "ui_prompt_start",
      { type: "ui_prompt_start", reason: "ui_prompt", kind: "custom" },
      tuiContext({ idle: false }),
    );
    h.trigger(
      "ui_prompt_end",
      { type: "ui_prompt_end", reason: "ui_prompt", kind: "custom" },
      tuiContext({ idle: false }),
    );
    h.trigger(
      "tool_execution_end",
      { toolCallId: `call-${toolName}`, toolName },
      tuiContext({ idle: false }),
    );

    assert.deepEqual(h.emitted, [
      {
        name: "herdr:blocked",
        data: { active: true, label: expectedLabel },
      },
      {
        name: "herdr:blocked",
        data: { active: false },
      },
    ]);
  }
});

test("select/confirm/input/editor prompts with explicit title emit trimmed title", () => {
  for (const kind of ["select", "confirm", "input", "editor"]) {
    const h = createPiHarness();
    h.trigger("session_start", {}, tuiContext({ idle: true }));
    h.trigger("agent_start", {}, tuiContext({ idle: false }));
    h.trigger(
      "ui_prompt_start",
      { kind, title: `  ${kind} prompt  ` },
      tuiContext({ idle: false }),
    );
    h.trigger("ui_prompt_end", { kind }, tuiContext({ idle: false }));

    assert.deepEqual(h.emitted, [
      {
        name: "herdr:blocked",
        data: { active: true, label: `${kind} prompt` },
      },
      {
        name: "herdr:blocked",
        data: { active: false },
      },
    ]);
  }
});

test("tracks nested active tools and falls back when no active tool remains", () => {
  const h = createPiHarness();
  h.trigger("session_start", {}, tuiContext({ idle: true }));
  h.trigger("agent_start", {}, tuiContext({ idle: false }));

  h.trigger("tool_execution_start", { toolCallId: "t1", toolName: "question" });
  h.trigger("tool_execution_start", {
    toolCallId: "t2",
    toolName: "approval_gate",
  });
  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  h.trigger("ui_prompt_end", { kind: "custom" });
  h.trigger("tool_execution_end", { toolCallId: "t2" });

  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  h.trigger("ui_prompt_end", { kind: "custom" });
  h.trigger("tool_execution_end", { toolCallId: "t1" });

  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  h.trigger("ui_prompt_end", { kind: "custom" });

  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [
      { active: true, label: "Waiting for input (approval_gate)" },
      { active: false },
      { active: true, label: "Answer question" },
      { active: false },
      { active: true, label: "Waiting for input" },
      { active: false },
    ],
  );
});

test("ignores idle slash-command prompts and headless/RPC modes", () => {
  const h = createPiHarness();
  h.trigger("session_start", {}, tuiContext({ idle: true }));
  h.trigger(
    "ui_prompt_start",
    { kind: "select", title: "Select model" },
    tuiContext({ idle: true }),
  );
  h.trigger("ui_prompt_end", { kind: "select" });
  assert.deepEqual(h.emitted, []);

  // Without ctx.isIdle function, falls back to !agentActive
  h.trigger(
    "ui_prompt_start",
    { kind: "select", title: "Idle menu" },
    { mode: "tui" },
  );
  assert.deepEqual(h.emitted, []);

  // Headless modes ignore everything
  for (const mode of ["rpc", "json", "print", undefined]) {
    const headless = createPiHarness();
    headless.trigger("session_start", {}, { mode, isIdle: () => false });
    headless.trigger("agent_start", {}, { mode, isIdle: () => false });
    headless.trigger(
      "tool_execution_start",
      { toolCallId: "t1", toolName: "question" },
      { mode, isIdle: () => false },
    );
    headless.trigger(
      "ui_prompt_start",
      { kind: "custom", title: "Prompt" },
      { mode, isIdle: () => false },
    );
    headless.trigger("ui_prompt_end", {});
    assert.deepEqual(headless.emitted, []);
  }
});

test("maintains strict 1:1 blocked/unblocked balance across duplicates, missing starts, resets, and shutdown", () => {
  const h = createPiHarness();
  h.trigger("session_start", {}, tuiContext({ idle: true }));
  h.trigger("agent_start", {}, tuiContext({ idle: false }));

  // ui_prompt_end without start is ignored
  h.trigger("ui_prompt_end", {});
  assert.deepEqual(h.emitted, []);

  // Duplicate ui_prompt_start emits once; duplicate ui_prompt_end emits once
  h.trigger(
    "ui_prompt_start",
    { kind: "custom", title: "First" },
    tuiContext({ idle: false }),
  );
  h.trigger(
    "ui_prompt_start",
    { kind: "custom", title: "Second" },
    tuiContext({ idle: false }),
  );
  h.trigger("ui_prompt_end", {});
  h.trigger("ui_prompt_end", {});
  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [{ active: true, label: "First" }, { active: false }],
  );

  // agent_settled with isIdle() === false does NOT unblock
  h.emitted.length = 0;
  h.trigger("tool_execution_start", { toolCallId: "t1", toolName: "question" });
  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  h.trigger("agent_settled", {}, tuiContext({ idle: false }));
  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [{ active: true, label: "Answer question" }],
  );

  // agent_settled with isIdle() === true unblocks and clears activeTools
  h.trigger("agent_settled", {}, tuiContext({ idle: true }));
  h.trigger("agent_settled", {}, tuiContext({ idle: true }));
  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [{ active: true, label: "Answer question" }, { active: false }],
  );

  // session_start cleanup (simulating resetExtensionUI)
  h.emitted.length = 0;
  h.trigger("agent_start", {}, tuiContext({ idle: false }));
  h.trigger("tool_execution_start", {
    toolCallId: "t2",
    toolName: "questionnaire",
  });
  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  h.trigger("session_start", {}, tuiContext({ idle: true }));
  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [{ active: true, label: "Answer questionnaire" }, { active: false }],
  );

  // session_shutdown cleanup
  h.emitted.length = 0;
  h.trigger("agent_start", {}, tuiContext({ idle: false }));
  h.trigger(
    "ui_prompt_start",
    { kind: "confirm", title: "Proceed?" },
    tuiContext({ idle: false }),
  );
  h.trigger("session_shutdown", {});
  h.trigger("session_shutdown", {});
  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [{ active: true, label: "Proceed?" }, { active: false }],
  );
});

test("mid-turn reload (session_start with isIdle()===false and no prior agent_start) supports fallback idle check", () => {
  const h = createPiHarness();
  h.trigger("session_start", {}, tuiContext({ idle: false }));
  h.trigger("tool_execution_start", { toolCallId: "t1", toolName: "question" });
  // Simulate context without isIdle function so internal agentActive is tested
  h.trigger("ui_prompt_start", { kind: "custom" }, { mode: "tui" });
  h.trigger("ui_prompt_end", {});

  assert.deepEqual(
    h.emitted.map((e) => e.data),
    [{ active: true, label: "Answer question" }, { active: false }],
  );
});

test("end-to-end simulation with herdr-agent-state blockedCount state machine transitions working -> blocked -> working -> idle", () => {
  const h = createPiHarness();

  // Replica of herdr-agent-state.ts state machine
  const stateTransitions = [];
  let stateAgentActive = false;
  let blockedCount = 0;
  let blockedMessage;
  let lastState;
  let lastMessage;
  let stateRootSession = false;

  function desiredState() {
    if (blockedCount > 0) {
      return { state: "blocked", message: blockedMessage };
    }
    if (stateAgentActive) {
      return { state: "working", message: undefined };
    }
    return { state: "idle", message: undefined };
  }

  function publishState(force = false) {
    const next = desiredState();
    if (!force && next.state === lastState && next.message === lastMessage) {
      return;
    }
    lastState = next.state;
    lastMessage = next.message;
    stateTransitions.push(next);
  }

  h.pi.events.on("herdr:blocked", (data) => {
    if (!stateRootSession) return;
    if (!data?.active) {
      blockedCount = Math.max(0, blockedCount - 1);
      if (blockedCount === 0) {
        blockedMessage = undefined;
      }
      publishState();
      return;
    }
    blockedCount += 1;
    blockedMessage = data.label;
    publishState();
  });

  h.pi.on("session_start", (_event, ctx) => {
    if (ctx?.mode !== "tui") return;
    stateRootSession = true;
    stateAgentActive = ctx?.isIdle?.() === false;
    publishState(true);
  });

  h.pi.on("agent_start", () => {
    if (!stateRootSession) return;
    stateAgentActive = true;
    publishState();
  });

  h.pi.on("agent_settled", (_event, ctx) => {
    if (!stateRootSession || ctx?.isIdle?.() !== true) return;
    stateAgentActive = false;
    publishState();
  });

  h.trigger("session_start", {}, tuiContext({ idle: true }));
  h.trigger("agent_start", {}, tuiContext({ idle: false }));
  h.trigger("tool_execution_start", { toolCallId: "q1", toolName: "question" });
  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  // Duplicate ui_prompt_start must NOT increment blockedCount twice
  h.trigger("ui_prompt_start", { kind: "custom" }, tuiContext({ idle: false }));
  h.trigger("ui_prompt_end", { kind: "custom" });
  h.trigger("tool_execution_end", { toolCallId: "q1" });
  h.trigger("agent_settled", {}, tuiContext({ idle: true }));

  assert.equal(blockedCount, 0);
  assert.deepEqual(stateTransitions, [
    { state: "idle", message: undefined },
    { state: "working", message: undefined },
    { state: "blocked", message: "Answer question" },
    { state: "working", message: undefined },
    { state: "idle", message: undefined },
  ]);
});
