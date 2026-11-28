import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import process from "node:process";
import { StringDecoder } from "node:string_decoder";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const CACHE_TTL_MS = 180_000;
const EXEC_TIMEOUT_MS = 15_000;
const DEFAULT_GOOGLE_DAILY_USD = 50;
const READ_CHUNK_BYTES = 64 * 1024;

export interface QuotaStartupOptions {
  env?: Record<string, string | undefined>;
  sessionsDir?: string;
  now?: () => Date;
  spentFn?: () => number;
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

function scanSessionFile(filePath: string, utcDayStartMs: number): number {
  let fd: number | undefined;
  let total = 0;
  try {
    fd = fs.openSync(filePath, "r");
    const buf = Buffer.allocUnsafe(READ_CHUNK_BYTES);
    const decoder = new StringDecoder("utf8");
    let leftover = "";
    let bytesRead: number;
    while ((bytesRead = fs.readSync(fd, buf, 0, buf.length, null)) > 0) {
      const chunk = leftover + decoder.write(buf.subarray(0, bytesRead));
      let start = 0;
      while (true) {
        const nl = chunk.indexOf("\n", start);
        if (nl === -1) {
          leftover = chunk.slice(start);
          break;
        }
        total += parseGoogleCostLine(chunk.slice(start, nl), utcDayStartMs);
        start = nl + 1;
      }
    }
    const tail = leftover + decoder.end();
    if (tail) total += parseGoogleCostLine(tail, utcDayStartMs);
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
  return total;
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
        try {
          if (fs.statSync(fullPath).mtimeMs < utcDayStartMs) continue;
        } catch {
          continue;
        }
        total += scanSessionFile(fullPath, utcDayStartMs);
      }
    }
  }

  return total;
}

function checkGoogleCap(options: QuotaStartupOptions): string | undefined {
  const cap = googleDailyCapUsd(options.env ?? process.env);
  if (cap === undefined) return undefined;
  const spent = options.spentFn
    ? options.spentFn()
    : scanGoogleSpentTodayUsd(options.sessionsDir, options.now?.());
  if (spent < cap) return undefined;
  return `Google daily spend cap reached ($${spent.toFixed(2)} >= $${cap.toFixed(2)}). Switch away from google/* or set GOOGLE_DAILY_USD=0 to override.`;
}

function isGoogleModelRef(value: unknown): boolean {
  return typeof value === "string" && value.trim().toLowerCase().startsWith("google/");
}

function hasGoogleTaskModel(tasks: unknown): boolean {
  return (
    Array.isArray(tasks) &&
    tasks.some((t) => t && typeof t === "object" && isGoogleModelRef((t as Record<string, unknown>).model))
  );
}

function targetsGoogleToolCall(event: {
  toolName?: string;
  input?: Record<string, unknown>;
}): boolean {
  const input = event.input;
  if (!input || typeof input !== "object") return false;
  if (event.toolName === "subagent") {
    if (isGoogleModelRef(input.model)) return true;
    const args = input.args as Record<string, unknown> | undefined;
    if (hasGoogleTaskModel(args?.tasks) || hasGoogleTaskModel(input.tasks)) return true;
  }
  if (event.toolName === "OrchestrationCreate") {
    if (isGoogleModelRef(input.model)) return true;
    if (hasGoogleTaskModel(input.work)) return true;
  }
  return false;
}

function isGoogleProvider(ctx: ExtensionContext | undefined): boolean {
  return ctx?.model?.provider === "google";
}

function cacheFilePath(): string {
  return path.join(process.env.XDG_RUNTIME_DIR || os.tmpdir(), "quota-watch-cache.txt");
}

function readFreshCache(filePath: string): string | undefined {
  try {
    const stat = fs.statSync(filePath);
    if (Date.now() - stat.mtimeMs >= CACHE_TTL_MS) return undefined;
    const line = fs.readFileSync(filePath, "utf8").trim().split(/\r?\n/)[0]?.trim();
    return line || undefined;
  } catch {
    return undefined;
  }
}

function writeCacheAtomic(filePath: string, line: string): void {
  const tmp = `${filePath}.${process.pid}.${Date.now()}.tmp`;
  try {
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

async function loadQuotaBaseline(): Promise<string | undefined> {
  const cachePath = cacheFilePath();
  const cached = readFreshCache(cachePath);
  if (cached) return cached;
  try {
    const { stdout } = await execFileAsync(quotaWatchBinary(), ["--once"], {
      timeout: EXEC_TIMEOUT_MS,
      encoding: "utf8",
    });
    const line = stdout.trim().split(/\r?\n/)[0]?.trim();
    if (!line) return undefined;
    writeCacheAtomic(cachePath, line);
    return line;
  } catch {
    return undefined;
  }
}

export default function quotaStartup(pi: ExtensionAPI, options: QuotaStartupOptions = {}) {
  let injected = false;
  let baseline: string | undefined;

  pi.on("session_start", () => {
    injected = false;
    baseline = undefined;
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
    if (!injected) {
      injected = true;
      baseline = await loadQuotaBaseline();
    }
    if (!baseline) return;
    if (event.systemPromptOptions?.sections) {
      event.systemPromptOptions.sections.quota_baseline = baseline;
      return;
    }
    const content = baseline;
    baseline = undefined;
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
    if (!isGoogleProvider(ctx) && !targetsGoogleToolCall(event)) return;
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
