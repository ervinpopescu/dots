import type {
  ExtensionAPI,
  ExtensionContext,
} from "@earendil-works/pi-coding-agent";
import process from "node:process";

export type UiPromptStartEvent = {
  kind?: unknown;
  title?: unknown;
};

type ToolExecutionStartLike = {
  toolCallId?: unknown;
  toolName?: unknown;
};

type ToolExecutionEndLike = {
  toolCallId?: unknown;
};

export function isHerdrEnabled(env: NodeJS.ProcessEnv = process.env): boolean {
  return (
    env.HERDR_ENV === "1" &&
    Boolean(env.HERDR_SOCKET_PATH) &&
    Boolean(env.HERDR_PANE_ID)
  );
}

export function resolvePromptLabel(
  event: UiPromptStartEvent | undefined,
  activeToolNames: readonly string[],
): string {
  if (typeof event?.title === "string" && event.title.trim().length > 0) {
    return event.title.trim();
  }

  const lastTool =
    activeToolNames.length > 0
      ? activeToolNames[activeToolNames.length - 1]
      : undefined;
  const toolName = typeof lastTool === "string" ? lastTool.trim() : "";

  if (toolName === "question") return "Answer question";
  if (toolName === "questionnaire") return "Answer questionnaire";
  if (toolName === "plan_mode_question") return "Answer plan questions";
  if (toolName.length > 0) return `Waiting for input (${toolName})`;
  return "Waiting for input";
}

export default function herdrUiPromptBridge(
  pi: ExtensionAPI,
  env: NodeJS.ProcessEnv = process.env,
): void {
  if (!isHerdrEnabled(env)) {
    return;
  }

  let rootSession = false;
  let agentActive = false;
  let blockedActive = false;
  const activeTools = new Map<string, string>();

  function emitBlocked(label: string): void {
    if (!blockedActive) {
      blockedActive = true;
      pi.events.emit("herdr:blocked", { active: true, label });
    }
  }

  function emitUnblocked(): void {
    if (blockedActive) {
      blockedActive = false;
      pi.events.emit("herdr:blocked", { active: false });
    }
  }

  pi.on("session_start", (_event: unknown, ctx?: ExtensionContext) => {
    emitUnblocked();
    activeTools.clear();
    rootSession = ctx?.mode === "tui";
    agentActive = rootSession ? ctx?.isIdle?.() === false : false;
  });

  pi.on("agent_start", () => {
    if (!rootSession) return;
    agentActive = true;
  });

  pi.on("tool_execution_start", (event: ToolExecutionStartLike) => {
    if (!rootSession) return;
    if (
      typeof event?.toolCallId === "string" &&
      event.toolCallId.length > 0 &&
      typeof event?.toolName === "string" &&
      event.toolName.length > 0
    ) {
      activeTools.set(event.toolCallId, event.toolName);
    }
  });

  pi.on("tool_execution_end", (event: ToolExecutionEndLike) => {
    if (typeof event?.toolCallId === "string" && event.toolCallId.length > 0) {
      activeTools.delete(event.toolCallId);
    }
  });

  pi.on(
    "ui_prompt_start",
    (event: UiPromptStartEvent, ctx?: ExtensionContext) => {
      if (!rootSession) return;
      const isIdle =
        typeof ctx?.isIdle === "function" ? ctx.isIdle() : !agentActive;
      if (isIdle) return;
      emitBlocked(resolvePromptLabel(event, Array.from(activeTools.values())));
    },
  );

  pi.on("ui_prompt_end", () => {
    emitUnblocked();
  });

  pi.on("agent_settled", (_event: unknown, ctx?: ExtensionContext) => {
    if (!rootSession || ctx?.isIdle?.() === false) return;
    agentActive = false;
    activeTools.clear();
    emitUnblocked();
  });

  pi.on("session_shutdown", () => {
    activeTools.clear();
    agentActive = false;
    emitUnblocked();
  });
}
