import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import process from "node:process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const CACHE_TTL_MS = 180_000;
const DEFAULT_REFRESH_INTERVAL_MS = 600_000;
const EXEC_TIMEOUT_MS = 15_000;
const DEFAULT_GOOGLE_DAILY_USD = 50;
const READ_CHUNK_BYTES = 64 * 1024;

export interface QuotaStartupOptions {
  env?: Record<string, string | undefined>;
  sessionsDir?: string;
  settingsPath?: string;
  now?: () => Date;
  spentFn?: () => number;
  dirCacheTtlMs?: number;
  refreshIntervalMs?: number;
}

interface FileSpendCache {
  utcDayStartMs: number;
  mtimeMs: number;
  size: number;
  offset: number;
  committedSpent: number;
  totalSpent: number;
}

const DIR_SCAN_TTL_MS = 5_000;
const MAX_WORKFLOW_FILE_BYTES = 256 * 1024;
const fileSpendCache = new Map<string, FileSpendCache>();
const dirSpendCache = new Map<
  string,
  { checkedAtMs: number; utcDayStartMs: number; spent: number }
>();

export function resetSpendCacheForTesting(): void {
  fileSpendCache.clear();
  dirSpendCache.clear();
}

export function googleDailyCapUsd(
  env: Record<string, string | undefined> = process.env,
): number | undefined {
  const raw = env.GOOGLE_DAILY_USD;
  if (raw === undefined || raw.trim() === "") return DEFAULT_GOOGLE_DAILY_USD;
  const parsed = Number(raw);
  if (!Number.isFinite(parsed) || parsed <= 0) return undefined;
  return parsed;
}

function parseGoogleCostLine(line: string, utcDayStartMs: number): number {
  if (!line.includes('"google"')) return 0;
  let obj: unknown;
  try {
    obj = JSON.parse(line);
  } catch {
    return 0;
  }
  if (!obj || typeof obj !== "object") return 0;
  const rec = obj as Record<string, unknown>;
  if (rec.type !== "message") return 0;
  const msg = rec.message as Record<string, unknown> | undefined;
  if (!msg || typeof msg !== "object") return 0;
  if (msg.role !== "assistant" || msg.provider !== "google") return 0;
  if (typeof rec.timestamp !== "string") return 0;
  const ts = Date.parse(rec.timestamp);
  if (!Number.isFinite(ts) || ts < utcDayStartMs) return 0;
  const usage = msg.usage as Record<string, unknown> | undefined;
  const cost = usage?.cost as Record<string, unknown> | undefined;
  const total = cost?.total;
  return typeof total === "number" && Number.isFinite(total) ? total : 0;
}

function scanSessionFileIncremental(
  filePath: string,
  utcDayStartMs: number,
  stat: fs.Stats,
): number {
  const cached = fileSpendCache.get(filePath);
  if (
    cached &&
    cached.utcDayStartMs === utcDayStartMs &&
    cached.mtimeMs === stat.mtimeMs &&
    cached.size === stat.size
  ) {
    return cached.totalSpent;
  }

  let offset = 0;
  let committedSpent = 0;
  if (
    cached &&
    cached.utcDayStartMs === utcDayStartMs &&
    stat.size > cached.size &&
    cached.offset <= stat.size
  ) {
    offset = cached.offset;
    committedSpent = cached.committedSpent;
  }

  let fd: number | undefined;
  let tailSpent = 0;
  try {
    fd = fs.openSync(filePath, "r");
    const buf = Buffer.allocUnsafe(READ_CHUNK_BYTES);
    let pending: Buffer | undefined;
    let pos = offset;
    let bytesRead: number;
    while ((bytesRead = fs.readSync(fd, buf, 0, buf.length, pos)) > 0) {
      const slice = buf.subarray(0, bytesRead);
      let start = 0;
      while (true) {
        const nl = slice.indexOf(0x0a, start);
        if (nl === -1) {
          const rem = slice.subarray(start);
          if (rem.length > 0) {
            pending = pending ? Buffer.concat([pending, rem]) : Buffer.from(rem);
          }
          break;
        }
        const segment = slice.subarray(start, nl);
        const lineBuf = pending ? Buffer.concat([pending, segment]) : segment;
        pending = undefined;
        committedSpent += parseGoogleCostLine(lineBuf.toString("utf8"), utcDayStartMs);
        offset = pos + nl + 1;
        start = nl + 1;
      }
      pos += bytesRead;
    }
    if (pending && pending.length > 0) {
      tailSpent = parseGoogleCostLine(pending.toString("utf8"), utcDayStartMs);
    }
  } catch {
    /* ignore unreadable session files */
  } finally {
    if (fd !== undefined) {
      try {
        fs.closeSync(fd);
      } catch {
        /* best-effort close */
      }
    }
  }

  const totalSpent = committedSpent + tailSpent;
  fileSpendCache.set(filePath, {
    utcDayStartMs,
    mtimeMs: stat.mtimeMs,
    size: stat.size,
    offset,
    committedSpent,
    totalSpent,
  });
  return totalSpent;
}

export function scanGoogleSpentTodayUsd(sessionsDir?: string, now: Date = new Date()): number {
  const utcDayStartMs = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
  const home = process.env.HOME || os.homedir();
  const root = sessionsDir || path.join(home, ".pi", "agent", "sessions");
  const stack: string[] = [root];
  let total = 0;

  while (stack.length > 0) {
    const dir = stack.pop()!;
    let entries: fs.Dirent[];
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const entry of entries) {
      const fullPath = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        stack.push(fullPath);
      } else if (entry.isFile() && entry.name.endsWith(".jsonl")) {
        let stat: fs.Stats;
        try {
          stat = fs.statSync(fullPath);
          if (stat.mtimeMs < utcDayStartMs) continue;
        } catch {
          continue;
        }
        total += scanSessionFileIncremental(fullPath, utcDayStartMs, stat);
      }
    }
  }

  return total;
}

function checkGoogleCap(options: QuotaStartupOptions): string | undefined {
  const cap = googleDailyCapUsd(options.env ?? process.env);
  if (cap === undefined) return undefined;
  let spent: number;
  if (options.spentFn) {
    spent = options.spentFn();
  } else {
    const now = options.now?.() ?? new Date();
    const utcDayStartMs = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate());
    const home = process.env.HOME || os.homedir();
    const root = options.sessionsDir || path.join(home, ".pi", "agent", "sessions");
    const ttlMs = options.dirCacheTtlMs ?? (options.now ? 0 : DIR_SCAN_TTL_MS);
    const cached = ttlMs > 0 ? dirSpendCache.get(root) : undefined;
    if (
      cached &&
      cached.utcDayStartMs === utcDayStartMs &&
      Date.now() - cached.checkedAtMs < ttlMs
    ) {
      spent = cached.spent;
    } else {
      spent = scanGoogleSpentTodayUsd(options.sessionsDir, now);
      if (ttlMs > 0) {
        dirSpendCache.set(root, { checkedAtMs: Date.now(), utcDayStartMs, spent });
      }
    }
  }
  if (spent < cap) return undefined;
  return `Google daily spend cap reached ($${spent.toFixed(2)} >= $${cap.toFixed(2)}). Switch away from google/* or set GOOGLE_DAILY_USD=0 to override.`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isGoogleModelRef(value: unknown): boolean {
  return typeof value === "string" && value.trim().toLowerCase().startsWith("google/");
}

function containsGoogleModelRef(text: string): boolean {
  return /(?:^|[\s"'`:=(,])google\/[a-z0-9._-]+/i.test(text);
}

function workflowTargetsGoogle(value: unknown): boolean {
  if (typeof value !== "string") return false;
  if (containsGoogleModelRef(value)) return true;
  const trimmed = value.trim();
  if (!trimmed || trimmed.includes("\n") || trimmed.length > 4096) return false;
  try {
    const stat = fs.statSync(trimmed);
    if (!stat.isFile()) return false;
    const fd = fs.openSync(trimmed, "r");
    try {
      const buf = Buffer.allocUnsafe(Math.min(stat.size, MAX_WORKFLOW_FILE_BYTES));
      const read = fs.readSync(fd, buf, 0, buf.length, 0);
      return containsGoogleModelRef(buf.subarray(0, read).toString("utf8"));
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    return false;
  }
}

interface SubagentDefaults {
  defaultIsGoogle: boolean;
  agentOverrides: Record<string, string>;
}

function readSubagentDefaults(settingsPath?: string): SubagentDefaults {
  const home = process.env.HOME || os.homedir();
  const target = settingsPath || path.join(home, ".pi", "agent", "settings.json");
  const agentOverrides: Record<string, string> = {};
  try {
    const parsed = JSON.parse(fs.readFileSync(target, "utf8")) as unknown;
    if (!isRecord(parsed)) return { defaultIsGoogle: false, agentOverrides };
    const subagents = isRecord(parsed.subagents) ? parsed.subagents : undefined;
    if (subagents && isRecord(subagents.agentOverrides)) {
      for (const [name, cfg] of Object.entries(subagents.agentOverrides)) {
        if (isRecord(cfg) && typeof cfg.model === "string") {
          agentOverrides[name] = cfg.model;
        }
      }
    }
    const subModel = subagents?.defaultModel;
    const subProvider = subagents?.defaultProvider;
    const defaultIsGoogle =
      isGoogleModelRef(subModel) ||
      (typeof subProvider === "string" && subProvider.trim().toLowerCase() === "google") ||
      (!subModel &&
        !subProvider &&
        ((typeof parsed.defaultProvider === "string" &&
          parsed.defaultProvider.trim().toLowerCase() === "google") ||
          isGoogleModelRef(parsed.defaultModel)));
    return { defaultIsGoogle, agentOverrides };
  } catch {
    return { defaultIsGoogle: false, agentOverrides };
  }
}

function itemTargetsGoogle(item: unknown, defaults: SubagentDefaults): boolean {
  if (!isRecord(item)) return false;
  if (typeof item.model === "string" && item.model.trim() !== "") {
    return isGoogleModelRef(item.model);
  }
  if (typeof item.agent === "string" && item.agent in defaults.agentOverrides) {
    return isGoogleModelRef(defaults.agentOverrides[item.agent]);
  }
  return defaults.defaultIsGoogle;
}

function hasGoogleItems(items: unknown, defaults: SubagentDefaults): boolean {
  return Array.isArray(items) && items.some((item) => itemTargetsGoogle(item, defaults));
}

function hasExplicitGoogleTaskModel(tasks: unknown): boolean {
  return (
    Array.isArray(tasks) &&
    tasks.some((t) => isRecord(t) && isGoogleModelRef(t.model))
  );
}

function targetsGoogleToolCall(
  event: {
    toolName?: string;
    input?: Record<string, unknown>;
  },
  options: QuotaStartupOptions = {},
): boolean {
  const input = event.input;
  if (!isRecord(input)) return false;
  if (event.toolName === "subagent") {
    const args = isRecord(input.args) ? input.args : undefined;
    if (isGoogleModelRef(input.model) || isGoogleModelRef(args?.model)) return true;

    if (
      workflowTargetsGoogle(input.workflow) ||
      workflowTargetsGoogle(args?.workflow) ||
      workflowTargetsGoogle(input.workflowScript) ||
      workflowTargetsGoogle(args?.workflowScript) ||
      workflowTargetsGoogle(input.workflowPath) ||
      workflowTargetsGoogle(args?.workflowPath)
    ) {
      return true;
    }

    const taskText = typeof input.task === "string" ? input.task : typeof args?.task === "string" ? args.task : "";
    if (
      (input.workflow === true || args?.workflow === true || /```[^\n]*workflow/i.test(taskText)) &&
      containsGoogleModelRef(taskText)
    ) {
      return true;
    }

    const defaults = readSubagentDefaults(options.settingsPath);
    if (
      hasGoogleItems(args?.tasks, defaults) ||
      hasGoogleItems(input.tasks, defaults) ||
      hasGoogleItems(args?.chain, defaults) ||
      hasGoogleItems(input.chain, defaults)
    ) {
      return true;
    }

    const hasTasksOrChain =
      Array.isArray(args?.tasks) ||
      Array.isArray(input.tasks) ||
      Array.isArray(args?.chain) ||
      Array.isArray(input.chain);
    if (!hasTasksOrChain) {
      const explicitModel =
        (typeof input.model === "string" && input.model.trim() !== "") ||
        (typeof args?.model === "string" && args.model.trim() !== "");
      if (!explicitModel) {
        const agent =
          typeof input.agent === "string"
            ? input.agent
            : typeof args?.agent === "string"
              ? args.agent
              : undefined;
        if (agent && agent in defaults.agentOverrides) {
          return isGoogleModelRef(defaults.agentOverrides[agent]);
        }
        return defaults.defaultIsGoogle;
      }
    }
  }
  if (event.toolName === "OrchestrationCreate") {
    if (isGoogleModelRef(input.model)) return true;
    if (hasExplicitGoogleTaskModel(input.work)) return true;
  }
  return false;
}

function isGoogleProvider(ctx: ExtensionContext | undefined): boolean {
  return ctx?.model?.provider === "google";
}

export function cacheFilePath(): string {
  const runtimeDir = process.env.XDG_RUNTIME_DIR;
  if (runtimeDir) {
    return path.join(runtimeDir, "quota-watch-cache.txt");
  }
  const home = process.env.HOME || os.homedir();
  return path.join(home, ".cache", "quota-watch-cache.txt");
}

function readFreshCache(filePath: string, nowMs: number = Date.now()): string | undefined {
  try {
    const stat = fs.statSync(filePath);
    if (nowMs - stat.mtimeMs >= CACHE_TTL_MS) return undefined;
    const line = fs.readFileSync(filePath, "utf8").trim().split(/\r?\n/)[0]?.trim();
    return line || undefined;
  } catch {
    return undefined;
  }
}

export function parseLowQuotaAlerts(line: string | undefined): Set<string> {
  const alerts = new Set<string>();
  if (!line) return alerts;
  const modelMatch = line.match(/\bmodel=(\S+)/);
  if (modelMatch?.[1]?.startsWith("PAUSE")) alerts.add("pause");
  const plannerMatch = line.match(/\bplanner=(\S+)/);
  if (plannerMatch?.[1] === "low") alerts.add("planner_low");
  for (const [key, threshold, tag] of [
    ["claude", 30, "claude_low"],
    ["gemini", 20, "gemini_low"],
    ["codex", 30, "codex_low"],
  ] as const) {
    const m = line.match(new RegExp(`\\b${key}=(\\d+)%`));
    if (m && Number(m[1]) <= threshold) alerts.add(tag);
  }
  return alerts;
}

function hasNewAlert(prev: Set<string>, next: Set<string>): boolean {
  for (const tag of next) {
    if (!prev.has(tag)) return true;
  }
  return false;
}

function refreshIntervalMs(options: QuotaStartupOptions): number {
  if (typeof options.refreshIntervalMs === "number" && options.refreshIntervalMs > 0) {
    return options.refreshIntervalMs;
  }
  const env = options.env ?? process.env;
  const raw = env.QUOTA_WATCH_REFRESH_SECS;
  if (raw) {
    const parsed = Number(raw);
    if (Number.isFinite(parsed) && parsed > 0) return parsed * 1000;
  }
  return DEFAULT_REFRESH_INTERVAL_MS;
}

function writeCacheAtomic(filePath: string, line: string): void {
  const tmp = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  try {
    fs.mkdirSync(path.dirname(filePath), { recursive: true, mode: 0o700 });
    fs.writeFileSync(tmp, `${line}\n`, { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, filePath);
  } catch {
    try {
      fs.unlinkSync(tmp);
    } catch {
      /* best-effort cleanup */
    }
  }
}

function quotaWatchBinary(): string {
  const home = process.env.HOME || os.homedir();
  const candidate = path.join(home, ".local", "bin", "quota-watch");
  try {
    fs.accessSync(candidate, fs.constants.X_OK);
    return candidate;
  } catch {
    return "quota-watch";
  }
}

async function loadQuotaBaseline(nowMs: number = Date.now()): Promise<string | undefined> {
  const cachePath = cacheFilePath();
  const cached = readFreshCache(cachePath, nowMs);
  if (cached) return cached;
  try {
    const { stdout } = await execFileAsync(quotaWatchBinary(), ["--cached"], {
      timeout: EXEC_TIMEOUT_MS,
      encoding: "utf8",
    });
    const line = stdout.trim().split(/\r?\n/)[0]?.trim();
    if (!line) return undefined;
    if (!readFreshCache(cachePath, nowMs)) {
      writeCacheAtomic(cachePath, line);
    }
    return line;
  } catch {
    return undefined;
  }
}

export default function quotaStartup(pi: ExtensionAPI, options: QuotaStartupOptions = {}) {
  let injected = false;
  let baseline: string | undefined;
  let lastRefreshMs = 0;
  let lastAlerts = new Set<string>();
  let pendingFallbackMessage: string | undefined;

  pi.on("session_start", () => {
    injected = false;
    baseline = undefined;
    lastRefreshMs = 0;
    lastAlerts = new Set<string>();
    pendingFallbackMessage = undefined;
  });

  pi.on("input", (_event, ctx) => {
    if (!isGoogleProvider(ctx)) return;
    const msg = checkGoogleCap(options);
    if (!msg) return;
    ctx.ui?.notify?.(msg, "error");
    return { action: "handled" };
  });

  pi.on("before_agent_start", async (event, ctx) => {
    if (isGoogleProvider(ctx)) {
      const msg = checkGoogleCap(options);
      if (msg) {
        ctx.ui?.notify?.(msg, "error");
        ctx.abort?.();
        return;
      }
    }
    const nowMs = (options.now?.() ?? new Date()).getTime();
    if (!injected) {
      injected = true;
      baseline = await loadQuotaBaseline(nowMs);
      lastRefreshMs = nowMs;
      lastAlerts = parseLowQuotaAlerts(baseline);
      pendingFallbackMessage = baseline;
    } else if (nowMs - lastRefreshMs >= refreshIntervalMs(options)) {
      const refreshed = await loadQuotaBaseline(nowMs);
      lastRefreshMs = nowMs;
      if (refreshed) {
        const changed = refreshed !== baseline;
        baseline = refreshed;
        lastAlerts = parseLowQuotaAlerts(refreshed);
        if (changed) pendingFallbackMessage = refreshed;
      }
    } else {
      // Fast path: check fresh shared cache for newly crossed low thresholds without spawning.
      const cached = readFreshCache(cacheFilePath(), nowMs);
      if (cached) {
        const nextAlerts = parseLowQuotaAlerts(cached);
        if (hasNewAlert(lastAlerts, nextAlerts)) {
          baseline = cached;
          lastRefreshMs = nowMs;
          lastAlerts = nextAlerts;
          pendingFallbackMessage = cached;
        }
      }
    }
    if (!baseline) return;
    if (event.systemPromptOptions?.sections) {
      event.systemPromptOptions.sections.quota_baseline = baseline;
      pendingFallbackMessage = undefined;
      return;
    }
    if (!pendingFallbackMessage) return;
    const content = pendingFallbackMessage;
    pendingFallbackMessage = undefined;
    return {
      message: {
        customType: "quota-startup",
        content,
        display: false,
      },
    };
  });

  pi.on("turn_start", (_event, ctx) => {
    if (!isGoogleProvider(ctx)) return;
    const msg = checkGoogleCap(options);
    if (!msg) return;
    ctx.ui?.notify?.(msg, "error");
    ctx.abort?.();
  });

  pi.on("tool_call", (event, ctx) => {
    if (!isGoogleProvider(ctx) && !targetsGoogleToolCall(event, options)) return;
    const msg = checkGoogleCap(options);
    if (!msg) return;
    return { block: true, reason: msg, terminate: true };
  });

  pi.on("cache_warming_decision", (_event, ctx) => {
    if (!isGoogleProvider(ctx)) return;
    if (!checkGoogleCap(options)) return;
    return { action: "stop" };
  });
}
