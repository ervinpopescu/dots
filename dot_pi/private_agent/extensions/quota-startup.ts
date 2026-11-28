import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { execFile } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import process from "node:process";
import { promisify } from "node:util";

const execFileAsync = promisify(execFile);
const CACHE_TTL_MS = 180_000;
const EXEC_TIMEOUT_MS = 15_000;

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

export default function quotaStartup(pi: ExtensionAPI) {
  let injected = false;
  let baseline: string | undefined;

  pi.on("session_start", () => {
    injected = false;
    baseline = undefined;
  });

  pi.on("before_agent_start", async (event) => {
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
}
