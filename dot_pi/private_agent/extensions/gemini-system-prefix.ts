// Prepends a stable, host-local scope header to Gemini API `systemInstruction`
// payloads so shared egress NAT environments do not collide on identical
// default system-prompt prefix hashes while keeping prompt caching intact.

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import crypto from "node:crypto";
import os from "node:os";
import process from "node:process";

const DISABLED_VALUES = new Set(["0", "false", "no", "off"]);

type ModelLike = {
  provider?: unknown;
  api?: unknown;
};

type ContextLike = {
  model?: ModelLike;
};

type BeforeProviderRequestEventLike = {
  payload?: unknown;
};

type IdentitySource = {
  username?: string;
  hostname?: string;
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
  const seed = salt
    ? `${username}@${hostname}:${salt}`
    : `${username}@${hostname}`;
  const digest = crypto.createHash("sha256").update(seed).digest("hex").slice(0, 32);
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

export default function geminiSystemPrefix(
  pi: ExtensionAPI,
  env: NodeJS.ProcessEnv = process.env,
  identity?: IdentitySource,
): void {
  const prefix = resolveSystemPrefix(env, identity);
  if (!prefix) {
    return;
  }

  pi.on(
    "before_provider_request",
    (event: BeforeProviderRequestEventLike, ctx?: ContextLike) => {
      if (!isGoogleGeminiModel(ctx?.model)) {
        return undefined;
      }
      return applySystemPrefixToPayload(event?.payload, prefix);
    },
  );
}
