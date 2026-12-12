// Prepends a stable, session-scoped header to Gemini API `systemInstruction`
// payloads so shared egress NAT environments and parallel sessions do not
// collide on identical system-prompt prefix hashes while keeping prompt
// caching intact across turns, and rotates the scope epoch on 429/affix errors.

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import crypto from "node:crypto";
import os from "node:os";
import process from "node:process";

const DISABLED_VALUES = new Set(["0", "false", "no", "off"]);
const RATE_LIMIT_ERROR_RE = /affix|RESOURCE_EXHAUSTED|\b429\b/i;

type ModelLike = {
  provider?: unknown;
  api?: unknown;
};

type SessionManagerLike = {
  getSessionId?: () => unknown;
};

type ContextLike = {
  model?: ModelLike;
  sessionManager?: SessionManagerLike;
};

type BeforeProviderRequestEventLike = {
  payload?: unknown;
};

type AssistantMessageLike = {
  role?: unknown;
  stopReason?: unknown;
  errorMessage?: unknown;
  provider?: unknown;
  api?: unknown;
};

type MessageEndEventLike = {
  message?: AssistantMessageLike;
};

type IdentitySource = {
  username?: string;
  hostname?: string;
};

type ScopeOptions = {
  sessionId?: string;
  epoch?: number;
};

type ContentPartLike = {
  text?: unknown;
  [key: string]: unknown;
};

type SystemInstructionObjectLike = {
  parts?: unknown;
  [key: string]: unknown;
};

export function isGoogleGeminiModel(model: ModelLike | undefined): boolean {
  if (!model || typeof model !== "object") {
    return false;
  }
  return model.provider === "google" || model.api === "google-generative-ai";
}

function defaultUsername(): string {
  try {
    return os.userInfo().username || "user";
  } catch {
    return process.env.USER || process.env.LOGNAME || "user";
  }
}

export function resolveSystemPrefix(
  env: NodeJS.ProcessEnv = process.env,
  identity?: IdentitySource,
  scope?: ScopeOptions,
): string | undefined {
  const override = env.PI_GEMINI_SYSTEM_PREFIX;
  if (typeof override === "string") {
    const trimmed = override.trim();
    if (trimmed.length === 0 || DISABLED_VALUES.has(trimmed.toLowerCase())) {
      return undefined;
    }
    return trimmed;
  }

  const username = identity?.username ?? defaultUsername();
  const hostname = identity?.hostname ?? os.hostname();
  const salt = env.PI_GEMINI_SYSTEM_PREFIX_SALT?.trim() ?? "";
  const baseSeed = salt
    ? `${username}@${hostname}:${salt}`
    : `${username}@${hostname}`;

  const parts = [baseSeed];
  const sessionId = scope?.sessionId?.trim();
  if (sessionId) {
    parts.push(`session:${sessionId}`);
  }
  const epoch = scope?.epoch;
  if (typeof epoch === "number" && Number.isFinite(epoch) && epoch > 0) {
    parts.push(`epoch:${epoch}`);
  }

  const digest = crypto
    .createHash("sha256")
    .update(parts.join(":"))
    .digest("hex")
    .slice(0, 32);
  return `Session scope: ${digest}.`;
}

export function applySystemPrefixToPayload(
  payload: unknown,
  prefix: string,
): unknown {
  if (!payload || typeof payload !== "object") {
    return undefined;
  }

  const record = payload as Record<string, unknown>;
  const config = record.config;
  if (!config || typeof config !== "object") {
    return undefined;
  }

  const configRecord = config as Record<string, unknown>;
  const instruction = configRecord.systemInstruction;

  if (typeof instruction === "string") {
    if (instruction.length === 0 || instruction.startsWith(prefix)) {
      return undefined;
    }
    return {
      ...record,
      config: {
        ...configRecord,
        systemInstruction: `${prefix}\n\n${instruction}`,
      },
    };
  }

  if (instruction && typeof instruction === "object") {
    const obj = instruction as SystemInstructionObjectLike;
    if (!Array.isArray(obj.parts) || obj.parts.length === 0) {
      return undefined;
    }
    const first = obj.parts[0] as ContentPartLike | undefined;
    if (typeof first?.text === "string") {
      if (first.text.length === 0 || first.text.startsWith(prefix)) {
        return undefined;
      }
      const nextParts = [
        { ...first, text: `${prefix}\n\n${first.text}` },
        ...obj.parts.slice(1),
      ];
      return {
        ...record,
        config: {
          ...configRecord,
          systemInstruction: { ...obj, parts: nextParts },
        },
      };
    }
  }

  return undefined;
}

function readSessionId(ctx: ContextLike | undefined): string | undefined {
  try {
    const id = ctx?.sessionManager?.getSessionId?.();
    if (typeof id === "string") {
      const trimmed = id.trim();
      if (trimmed.length > 0) {
        return trimmed;
      }
    }
  } catch {
    // Fall back to the per-extension-instance UUID if sessionManager throws.
  }
  return undefined;
}

function isGeminiRateLimitError(
  event: MessageEndEventLike | undefined,
  ctx: ContextLike | undefined,
): boolean {
  const msg = event?.message;
  if (!msg || typeof msg !== "object") {
    return false;
  }
  if (msg.role !== "assistant" || msg.stopReason !== "error") {
    return false;
  }
  const hasMsgModel = msg.provider !== undefined || msg.api !== undefined;
  const geminiModel = hasMsgModel
    ? isGoogleGeminiModel(msg)
    : isGoogleGeminiModel(ctx?.model);
  if (!geminiModel) {
    return false;
  }
  if (typeof msg.errorMessage !== "string") {
    return false;
  }
  return RATE_LIMIT_ERROR_RE.test(msg.errorMessage);
}

export default function geminiSystemPrefix(
  pi: ExtensionAPI,
  env: NodeJS.ProcessEnv = process.env,
  identity?: IdentitySource,
): void {
  if (!resolveSystemPrefix(env, identity)) {
    return;
  }

  const fallbackSessionId = crypto.randomUUID();
  const epochBySession = new Map<string, number>();

  function getSessionId(ctx?: ContextLike): string {
    return readSessionId(ctx) ?? fallbackSessionId;
  }

  pi.on(
    "before_provider_request",
    (event: BeforeProviderRequestEventLike, ctx?: ContextLike) => {
      if (!isGoogleGeminiModel(ctx?.model)) {
        return undefined;
      }
      const sessionId = getSessionId(ctx);
      const epoch = epochBySession.get(sessionId) ?? 0;
      const prefix = resolveSystemPrefix(env, identity, { sessionId, epoch });
      if (!prefix) {
        return undefined;
      }
      return applySystemPrefixToPayload(event?.payload, prefix);
    },
  );

  pi.on("message_end", (event: MessageEndEventLike, ctx?: ContextLike) => {
    if (!isGeminiRateLimitError(event, ctx)) {
      return undefined;
    }
    const sessionId = getSessionId(ctx);
    epochBySession.set(sessionId, (epochBySession.get(sessionId) ?? 0) + 1);
    return undefined;
  });
}
