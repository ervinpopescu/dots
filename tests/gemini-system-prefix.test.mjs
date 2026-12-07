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

test("resolveSystemPrefix is deterministic per user+host and distinct across hosts or salts", () => {
  const a1 = resolveSystemPrefix({}, { username: "alice", hostname: "host-a" });
  const a2 = resolveSystemPrefix({}, { username: "alice", hostname: "host-a" });
  const b = resolveSystemPrefix({}, { username: "alice", hostname: "host-b" });
  const salted = resolveSystemPrefix(
    { PI_GEMINI_SYSTEM_PREFIX_SALT: "lane-2" },
    { username: "alice", hostname: "host-a" },
  );

  assert.equal(a1, a2);
  assert.match(a1, /^Session scope: [0-9a-f]{32}\.$/);
  assert.notEqual(a1, b);
  assert.notEqual(a1, salted);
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
      resolveSystemPrefix({ PI_GEMINI_SYSTEM_PREFIX: disabled }),
      undefined,
    );
  }
  assert.equal(
    resolveSystemPrefix({ PI_GEMINI_SYSTEM_PREFIX: "  Custom header  " }),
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

test("extension skips registration when disabled via env", () => {
  const { handlers } = createHarness({ PI_GEMINI_SYSTEM_PREFIX: "off" });
  assert.equal(handlers.size, 0);
});
