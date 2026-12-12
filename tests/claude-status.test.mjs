import assert from "node:assert/strict";
import test from "node:test";
import {
  computeUsageTotals,
  fishPath,
  parseGeminiUsage,
} from "../dot_pi/private_agent/extensions/claude-status.ts";

test("computeUsageTotals skips assistant entries missing usage and preserves latest non-zero prompt tokens", () => {
  const totals = computeUsageTotals([
    {
      type: "message",
      message: {
        role: "assistant",
        usage: {
          input: 1200,
          output: 300,
          cacheRead: 400,
          cacheWrite: 100,
          cost: { total: 0.25 },
        },
      },
    },
    {
      type: "message",
      message: {
        role: "assistant",
        usage: undefined,
      },
    },
    {
      type: "message",
      message: {
        role: "assistant",
        usage: {
          input: 0,
          output: 0,
          cacheRead: 0,
          cacheWrite: 0,
          cost: { total: 0 },
        },
      },
    },
  ]);

  assert.equal(totals.input, 1200);
  assert.equal(totals.output, 300);
  assert.equal(totals.cacheRead, 400);
  assert.equal(totals.cacheWrite, 100);
  assert.equal(totals.cost, 0.25);
  assert.equal(totals.latestPromptTokens, 1700);
});

test("parseGeminiUsage requires non-empty modelId and activeModel before substring matching", () => {
  const payload = {
    buckets: [
      { modelId: "", remainingFraction: 0.1 },
      { modelId: "gemini-4-hydrogen", remainingFraction: 0.8 },
    ],
  };

  // Empty modelId bucket must NOT match activeModel via .includes("")
  const flash = parseGeminiUsage(payload, "models/gemini-4-hydrogen");
  assert.equal(flash.length, 1);
  assert.equal(flash[0].windows[0].remainingPercent, 80);

  // Empty activeModel falls back to lowest across all buckets rather than matching non-empty via includes("")
  const fallback = parseGeminiUsage(payload, "");
  assert.equal(fallback.length, 1);
  assert.equal(fallback[0].windows[0].remainingPercent, 10);
});

test("fishPath does not abbreviate sibling directories sharing $HOME prefix", () => {
  assert.equal(fishPath("/home/alice", "/home/alice"), "~");
  assert.equal(fishPath("/home/alice/prjs/dots", "/home/alice"), "~/p/dots");
  assert.equal(
    fishPath("/home/alice2/prjs/dots", "/home/alice"),
    "/h/a/p/dots",
  );
});
