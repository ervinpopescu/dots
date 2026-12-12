import assert from "node:assert/strict";
import test from "node:test";
import geminiSystemPrefix, {
  applySystemPrefixToPayload,
  isGoogleGeminiModel,
  resolveSystemPrefix,
} from "../dot_pi/private_agent/extensions/gemini-system-prefix.ts";

function createHarness(
  env = {},
  identity = { username: "alice", hostname: "workstation" },
) {
  const handlers = new Map();
  const pi = {
    on(name, handler) {
      handlers.set(name, handler);
    },
  };
  geminiSystemPrefix(pi, env, identity);
  return { handlers };
}

test("isGoogleGeminiModel matches google provider and google-generative-ai api only", () => {
  assert.equal(isGoogleGeminiModel(undefined), false);
  assert.equal(
    isGoogleGeminiModel({ provider: "google", api: "google-generative-ai" }),
    true,
  );
  assert.equal(isGoogleGeminiModel({ provider: "google" }), true);
  assert.equal(
    isGoogleGeminiModel({ provider: "custom", api: "google-generative-ai" }),
    true,
  );
  assert.equal(
    isGoogleGeminiModel({
      provider: "claude-bridge",
      api: "anthropic-messages",
    }),
    false,
  );
  assert.equal(
    isGoogleGeminiModel({ provider: "openai-codex", api: "openai-responses" }),
    false,
  );
  assert.equal(
    isGoogleGeminiModel({ provider: "antigravity", api: "google-gemini-cli" }),
    false,
  );
  assert.equal(
    isGoogleGeminiModel({ provider: "llamacpp", api: "openai-completions" }),
    false,
  );
});

test("resolveSystemPrefix is deterministic per user+host and distinct across hosts, salts, sessions, and epochs", () => {
  const a1 = resolveSystemPrefix({}, { username: "alice", hostname: "host-a" });
  const a2 = resolveSystemPrefix({}, { username: "alice", hostname: "host-a" });
  const b = resolveSystemPrefix({}, { username: "alice", hostname: "host-b" });
  const salted = resolveSystemPrefix(
    { PI_GEMINI_SYSTEM_PREFIX_SALT: "lane-2" },
    { username: "alice", hostname: "host-a" },
  );
  const s1 = resolveSystemPrefix(
    {},
    { username: "alice", hostname: "host-a" },
    { sessionId: "sess-1" },
  );
  const s1Epoch0 = resolveSystemPrefix(
    {},
    { username: "alice", hostname: "host-a" },
    { sessionId: "sess-1", epoch: 0 },
  );
  const s1Epoch1 = resolveSystemPrefix(
    {},
    { username: "alice", hostname: "host-a" },
    { sessionId: "sess-1", epoch: 1 },
  );
  const s2 = resolveSystemPrefix(
    {},
    { username: "alice", hostname: "host-a" },
    { sessionId: "sess-2" },
  );

  assert.equal(a1, a2);
  assert.match(a1, /^Session scope: [0-9a-f]{32}\.$/);
  assert.notEqual(a1, b);
  assert.notEqual(a1, salted);
  assert.notEqual(a1, s1);
  assert.equal(s1, s1Epoch0);
  assert.match(s1Epoch1, /^Session scope: [0-9a-f]{32}\.$/);
  assert.notEqual(s1, s1Epoch1);
  assert.notEqual(s1, s2);
});

test("resolveSystemPrefix honors explicit override and opt-out values", () => {
  for (const disabled of [
    "",
    "   ",
    "0",
    "false",
    "FALSE",
    "no",
    "off",
    "OFF",
  ]) {
    assert.equal(
      resolveSystemPrefix({ PI_GEMINI_SYSTEM_PREFIX: disabled }, undefined, {
        sessionId: "sess-1",
        epoch: 2,
      }),
      undefined,
    );
  }
  assert.equal(
    resolveSystemPrefix(
      { PI_GEMINI_SYSTEM_PREFIX: "  Custom header  " },
      undefined,
      { sessionId: "sess-1", epoch: 2 },
    ),
    "Custom header",
  );
});

test("applySystemPrefixToPayload prepends to string and parts systemInstruction idempotently", () => {
  const prefix = "Session scope: 0123456789abcdef0123456789abcdef.";

  const stringPayload = {
    model: "gemini-4-neon",
    contents: [{ role: "user", parts: [{ text: "hi" }] }],
    config: {
      systemInstruction: "You are an expert coding assistant.",
      temperature: 0.2,
    },
  };

  const next = applySystemPrefixToPayload(stringPayload, prefix);
  assert.equal(
    next.config.systemInstruction,
    `${prefix}\n\nYou are an expert coding assistant.`,
  );
  assert.equal(next.config.temperature, 0.2);
  // Original payload is not mutated in place.
  assert.equal(
    stringPayload.config.systemInstruction,
    "You are an expert coding assistant.",
  );
  // Idempotent on second pass.
  assert.equal(applySystemPrefixToPayload(next, prefix), undefined);

  const objectPayload = {
    model: "gemini-4-neon",
    config: {
      systemInstruction: {
        role: "user",
        parts: [{ text: "Base prompt" }, { text: "Extra" }],
      },
    },
  };
  const nextObj = applySystemPrefixToPayload(objectPayload, prefix);
  assert.equal(
    nextObj.config.systemInstruction.parts[0].text,
    `${prefix}\n\nBase prompt`,
  );
  assert.equal(nextObj.config.systemInstruction.parts[1].text, "Extra");
  assert.equal(applySystemPrefixToPayload(nextObj, prefix), undefined);

  // Missing or empty systemInstruction leaves payload untouched.
  assert.equal(
    applySystemPrefixToPayload({ model: "gemini-4-neon", config: {} }, prefix),
    undefined,
  );
  assert.equal(
    applySystemPrefixToPayload(
      { model: "gemini-4-neon", config: { systemInstruction: "" } },
      prefix,
    ),
    undefined,
  );
});

test("extension hooks before_provider_request only for Google Gemini models", () => {
  const { handlers } = createHarness();
  const handler = handlers.get("before_provider_request");
  assert.equal(typeof handler, "function");

  const payload = {
    model: "gemini-4-neon",
    config: { systemInstruction: "Default Pi system prompt." },
  };

  assert.equal(
    handler(
      { payload },
      { model: { provider: "claude-bridge", api: "anthropic-messages" } },
    ),
    undefined,
  );
  assert.equal(
    handler(
      { payload },
      { model: { provider: "openai-codex", api: "openai-responses" } },
    ),
    undefined,
  );
  assert.equal(handler({ payload }, {}), undefined);

  const rewritten = handler(
    { payload },
    { model: { provider: "google", api: "google-generative-ai" } },
  );
  assert.ok(rewritten.config.systemInstruction.startsWith("Session scope: "));
  assert.ok(
    rewritten.config.systemInstruction.endsWith(
      "\n\nDefault Pi system prompt.",
    ),
  );
});

test("extension scopes prefixes per sessionId and preserves fallback stability per instance", () => {
  const payload = {
    model: "gemini-4-neon",
    config: { systemInstruction: "Default Pi system prompt." },
  };
  const googleModel = { provider: "google", api: "google-generative-ai" };

  const ext1 = createHarness();
  const req1 = ext1.handlers.get("before_provider_request");
  const ext2 = createHarness();
  const req2 = ext2.handlers.get("before_provider_request");

  // Explicit session IDs are stable across turns and distinct across sessions.
  const ctxA = {
    model: googleModel,
    sessionManager: { getSessionId: () => "session-alpha" },
  };
  const ctxB = {
    model: googleModel,
    sessionManager: { getSessionId: () => "session-beta" },
  };
  const turnA1 = req1({ payload }, ctxA);
  const turnA2 = req1({ payload }, ctxA);
  const turnB1 = req1({ payload }, ctxB);
  assert.equal(
    turnA1.config.systemInstruction,
    turnA2.config.systemInstruction,
  );
  assert.notEqual(
    turnA1.config.systemInstruction,
    turnB1.config.systemInstruction,
  );

  // Missing or throwing getSessionId falls back to a stable per-instance UUID.
  const fallbackCtx1 = { model: googleModel };
  const fallbackCtxThrows = {
    model: googleModel,
    sessionManager: {
      getSessionId: () => {
        throw new Error("no session");
      },
    },
  };
  const fb1a = req1({ payload }, fallbackCtx1);
  const fb1b = req1({ payload }, fallbackCtxThrows);
  const fb2 = req2({ payload }, fallbackCtx1);
  assert.equal(fb1a.config.systemInstruction, fb1b.config.systemInstruction);
  assert.notEqual(
    fb1a.config.systemInstruction,
    turnA1.config.systemInstruction,
  );
  assert.notEqual(fb1a.config.systemInstruction, fb2.config.systemInstruction);
});

test("extension rotates epoch per session on Gemini 429, RESOURCE_EXHAUSTED, and affix errors", () => {
  const { handlers } = createHarness();
  const onRequest = handlers.get("before_provider_request");
  const onMessageEnd = handlers.get("message_end");
  assert.equal(typeof onMessageEnd, "function");

  const payload = {
    model: "gemini-4-neon",
    config: { systemInstruction: "Default Pi system prompt." },
  };
  const googleModel = { provider: "google", api: "google-generative-ai" };
  const ctxS1 = {
    model: googleModel,
    sessionManager: { getSessionId: () => "sess-1" },
  };
  const ctxS2 = {
    model: googleModel,
    sessionManager: { getSessionId: () => "sess-2" },
  };

  const s1Epoch0 = onRequest({ payload }, ctxS1).config.systemInstruction;
  const s2Epoch0 = onRequest({ payload }, ctxS2).config.systemInstruction;

  // Non-matching events must not rotate epoch.
  onMessageEnd(
    {
      message: {
        role: "user",
        stopReason: "error",
        provider: "google",
        errorMessage: "429 RESOURCE_EXHAUSTED",
      },
    },
    ctxS1,
  );
  onMessageEnd(
    {
      message: {
        role: "assistant",
        stopReason: "stop",
        provider: "google",
        errorMessage: "429 RESOURCE_EXHAUSTED",
      },
    },
    ctxS1,
  );
  onMessageEnd(
    {
      message: {
        role: "assistant",
        stopReason: "error",
        provider: "claude-bridge",
        api: "anthropic-messages",
        errorMessage: "429 rate limit",
      },
    },
    ctxS1,
  );
  onMessageEnd(
    {
      message: {
        role: "assistant",
        stopReason: "error",
        provider: "google",
        errorMessage: "request 14290 failed with timeout",
      },
    },
    ctxS1,
  );
  assert.equal(
    onRequest({ payload }, ctxS1).config.systemInstruction,
    s1Epoch0,
  );

  // 429 error rotates sess-1 to epoch 1 while leaving sess-2 untouched.
  onMessageEnd(
    {
      message: {
        role: "assistant",
        stopReason: "error",
        provider: "google",
        api: "google-generative-ai",
        errorMessage: "HTTP 429 Too Many Requests",
      },
    },
    ctxS1,
  );
  const s1Epoch1a = onRequest({ payload }, ctxS1).config.systemInstruction;
  const s1Epoch1b = onRequest({ payload }, ctxS1).config.systemInstruction;
  assert.notEqual(s1Epoch1a, s1Epoch0);
  assert.equal(s1Epoch1a, s1Epoch1b);
  assert.equal(
    onRequest({ payload }, ctxS2).config.systemInstruction,
    s2Epoch0,
  );

  // RESOURCE_EXHAUSTED rotates sess-1 to epoch 2.
  onMessageEnd(
    {
      message: {
        role: "assistant",
        stopReason: "error",
        provider: "google",
        errorMessage: "RESOURCE_EXHAUSTED: quota exceeded",
      },
    },
    ctxS1,
  );
  const s1Epoch2 = onRequest({ payload }, ctxS1).config.systemInstruction;
  assert.notEqual(s1Epoch2, s1Epoch1a);
  assert.notEqual(s1Epoch2, s1Epoch0);

  // affix error (using ctx.model fallback when message omits provider/api) rotates to epoch 3.
  onMessageEnd(
    {
      message: {
        role: "assistant",
        stopReason: "error",
        errorMessage: "shared system prompt affix throttled",
      },
    },
    ctxS1,
  );
  const s1Epoch3 = onRequest({ payload }, ctxS1).config.systemInstruction;
  assert.notEqual(s1Epoch3, s1Epoch2);
  assert.notEqual(s1Epoch3, s1Epoch1a);
  assert.notEqual(s1Epoch3, s1Epoch0);
});

test("extension skips registration when disabled via env", () => {
  const { handlers } = createHarness({ PI_GEMINI_SYSTEM_PREFIX: "off" });
  assert.equal(handlers.size, 0);
});
