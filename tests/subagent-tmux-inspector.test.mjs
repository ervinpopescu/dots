import assert from "node:assert/strict";
import test from "node:test";
import {
  buildInspectorArgv,
  buildOutputLogArgv,
  formatRunOption,
  parseInspectArgs,
  resolveSelectedRun,
  sortRuns,
} from "../dot_pi/private_agent/extensions/subagent-tmux-inspector.ts";

function makeRun(overrides = {}) {
  return {
    id: "abcdef12-3456-7890",
    shortId: "abcdef12",
    asyncDir: "/tmp/pi-subagents/abcdef12-3456-7890",
    outputFile: "/tmp/pi-subagents/abcdef12-3456-7890/output-0.log",
    state: "completed",
    name: "worker",
    startedAtMs: 1000,
    active: false,
    cwd: "/tmp",
    ...overrides,
  };
}

test("parseInspectArgs tokenizes flags instead of matching -s inside run IDs", () => {
  assert.deepEqual(parseInspectArgs("my-subagent-123"), {
    splitMode: false,
    targetId: "my-subagent-123",
  });
  assert.deepEqual(parseInspectArgs("-s my-subagent-123"), {
    splitMode: true,
    targetId: "my-subagent-123",
  });
  assert.deepEqual(parseInspectArgs("my-subagent-123 --split"), {
    splitMode: true,
    targetId: "my-subagent-123",
  });
});

test("formatRunOption and resolveSelectedRun handle status badge spaces and plain hyphens", () => {
  const run1 = makeRun({
    id: "1111aaaa-0000",
    shortId: "1111aaaa",
    active: true,
    name: "scout",
  });
  const run2 = makeRun({
    id: "2222bbbb-0000",
    shortId: "2222bbbb",
    active: false,
    name: "",
  });
  const runs = [run1, run2];

  const opt1 = formatRunOption(run1);
  const opt2 = formatRunOption(run2);
  assert.equal(opt1, "● [running] 1111aaaa - scout");
  assert.equal(opt2, "○ [settled] 2222bbbb");
  assert.equal(opt1.includes("—"), false);

  const optionMap = new Map([
    [opt1, run1],
    [opt2, run2],
  ]);
  assert.equal(resolveSelectedRun(runs, opt1, optionMap), run1);
  assert.equal(resolveSelectedRun(runs, opt2), run2);
});

test("buildInspectorArgv and buildOutputLogArgv pass untrusted paths as argv without shell interpolation", () => {
  const hostile = makeRun({
    id: "run$(touch /tmp/pwn)'\"id",
    asyncDir: "/tmp/dir$(touch /tmp/pwn)",
    outputFile: "/tmp/out$(touch /tmp/pwn)'\"file.log",
  });

  const inspectorArgv = buildInspectorArgv(
    hostile,
    "/path/runner.mjs",
    "/usr/bin/node",
  );
  assert.deepEqual(inspectorArgv, [
    "/usr/bin/node",
    "/path/runner.mjs",
    "--async-dir",
    hostile.asyncDir,
    "--run-id",
    hostile.id,
    "--allow-steer",
    "false",
    "--allow-stop",
    "false",
  ]);

  const outputArgv = buildOutputLogArgv(hostile.outputFile);
  assert.equal(outputArgv[0], "sh");
  assert.equal(outputArgv[1], "-c");
  assert.equal(outputArgv[2].includes(hostile.outputFile), false);
  assert.equal(outputArgv[3], "_");
  assert.equal(outputArgv[4], hostile.outputFile);
});

test("sortRuns puts active runs first and sorts newest startedAtMs first", () => {
  const olderSettled = makeRun({
    id: "a",
    shortId: "a",
    active: false,
    startedAtMs: 100,
  });
  const newerSettled = makeRun({
    id: "b",
    shortId: "b",
    active: false,
    startedAtMs: 500,
  });
  const olderActive = makeRun({
    id: "c",
    shortId: "c",
    active: true,
    startedAtMs: 200,
  });
  const newerActive = makeRun({
    id: "d",
    shortId: "d",
    active: true,
    startedAtMs: 900,
  });

  const sorted = sortRuns([
    olderSettled,
    olderActive,
    newerSettled,
    newerActive,
  ]);
  assert.deepEqual(
    sorted.map((r) => r.id),
    ["d", "c", "b", "a"],
  );
});
