// HERDR_INTEGRATION_ID=pi
// HERDR_INTEGRATION_VERSION=9
//
// Tracked in dots (Home Manager / chezmoi) as a direct replacement for herdr's
// managed Pi integration so panes stay "working" while async subagents emit
// `herdr:busy`.
//
// Attribution (Apache-2.0):
// - Derived from herdrdev/herdr `src/integration/assets/pi/herdr-agent-state.ts`
//   (integration version 9), licensed under the Apache License, Version 2.0.
// - `herdr:busy` tracking and idle handoff debounce adapted from
//   zeekrey/herdr-pi-subagents (`extensions/herdr-agent-state.ts`), licensed
//   under the Apache License, Version 2.0.

import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import net from "node:net";
import path from "node:path";
import process from "node:process";

const SOURCE = "herdr:pi";
const DEFAULT_BUSY_IDLE_DEBOUNCE_MS = 1500;

type AgentState = "working" | "blocked" | "idle";

type QueuedState = {
  state: AgentState;
  message?: string;
  seq: number;
};

type SessionStartEventLike = {
  reason?: string;
};

type SessionManagerLike = {
  getSessionFile?: () => unknown;
  getSessionId?: () => unknown;
};

type ContextLike = {
  mode?: string;
  isIdle?: () => boolean;
  sessionManager?: SessionManagerLike;
};

type HerdrSignalPayload = {
  active?: boolean;
  label?: string;
};

export function parseDurationEnv(
  name: string,
  fallback: number,
  env: NodeJS.ProcessEnv = process.env,
): number {
  const raw = env[name];
  if (raw === undefined || raw.trim() === "") {
    return fallback;
  }
  const value = Number(raw);
  return Number.isFinite(value) && value >= 0 ? value : fallback;
}

export function isHerdrAgentStateEnabled(
  env: NodeJS.ProcessEnv = process.env,
): boolean {
  return (
    env.HERDR_ENV === "1" &&
    Boolean(env.HERDR_SOCKET_PATH) &&
    Boolean(env.HERDR_PANE_ID)
  );
}

export default function herdrAgentState(
  pi: ExtensionAPI,
  env: NodeJS.ProcessEnv = process.env,
): void {
  if (!isHerdrAgentStateEnabled(env)) {
    return;
  }

  const socketPath = env.HERDR_SOCKET_PATH!;
  const socketEndpoint =
    process.platform === "win32" ? `\\\\.\\pipe\\${socketPath}` : socketPath;
  const paneId = env.HERDR_PANE_ID!;

  // When the last background run finishes, pi-subagents wakes the parent with a
  // new turn. Holding idle briefly bridges that handoff (and synchronous
  // active:false -> active:true relabels) so herdr does not flash "done".
  const busyIdleDebounceMs = parseDurationEnv(
    "HERDR_PI_SUBAGENTS_IDLE_DEBOUNCE_MS",
    DEFAULT_BUSY_IDLE_DEBOUNCE_MS,
    env,
  );

  let reportSeq = Date.now() * 1000;
  let currentAgentSessionId: string | undefined;
  let currentAgentSessionPath: string | undefined;
  let sendInFlight = false;
  let queuedState: QueuedState | undefined;

  function nextReportSeq(): number {
    reportSeq += 1;
    return reportSeq;
  }

  function sendRequestAttempt(
    request: unknown,
    timeoutMs: number,
  ): Promise<boolean> {
    return new Promise((resolve) => {
      let done = false;
      let timeout: ReturnType<typeof setTimeout> | undefined;
      const finish = (delivered: boolean) => {
        if (done) return;
        done = true;
        if (timeout) {
          clearTimeout(timeout);
        }
        socket.destroy();
        resolve(delivered);
      };

      const socket = net.createConnection(socketEndpoint);
      socket.on("error", () => finish(false));
      socket.on("connect", () => socket.write(`${JSON.stringify(request)}\n`));
      socket.on("data", () => finish(true));
      socket.on("end", () => finish(false));
      timeout = setTimeout(() => finish(false), timeoutMs);
      timeout.unref?.();
    });
  }

  async function sendRequest(request: unknown): Promise<void> {
    if (await sendRequestAttempt(request, 500)) {
      return;
    }
    await sendRequestAttempt(request, 1500);
  }

  function updateSessionRef(ctx: ContextLike | undefined): void {
    try {
      const file = ctx?.sessionManager?.getSessionFile?.();
      currentAgentSessionPath =
        typeof file === "string" &&
        (path.posix.isAbsolute(file) || path.win32.isAbsolute(file))
          ? file
          : undefined;
    } catch {
      currentAgentSessionPath = undefined;
    }

    try {
      const id = ctx?.sessionManager?.getSessionId?.();
      currentAgentSessionId =
        typeof id === "string" && id.length > 0 ? id : undefined;
    } catch {
      currentAgentSessionId = undefined;
    }
  }

  function withSessionRef(
    params: Record<string, unknown>,
  ): Record<string, unknown> {
    if (currentAgentSessionPath) {
      return { ...params, agent_session_path: currentAgentSessionPath };
    }
    if (currentAgentSessionId) {
      return { ...params, agent_session_id: currentAgentSessionId };
    }
    return params;
  }

  function currentSessionRef(): Record<string, unknown> | undefined {
    if (currentAgentSessionPath) {
      return { agent_session_path: currentAgentSessionPath };
    }
    if (currentAgentSessionId) {
      return { agent_session_id: currentAgentSessionId };
    }
    return undefined;
  }

  function reportSession(sessionStartSource?: string): Promise<void> {
    const sessionRef = currentSessionRef();
    if (!sessionRef) {
      return Promise.resolve();
    }

    return sendRequest({
      id: `${SOURCE}:session:${Date.now()}:${Math.random().toString(36).slice(2)}`,
      method: "pane.report_agent_session",
      params: {
        pane_id: paneId,
        source: SOURCE,
        agent: "pi",
        seq: nextReportSeq(),
        session_start_source: sessionStartSource,
        ...sessionRef,
      },
    });
  }

  function sendState(
    state: AgentState,
    message?: string,
    seq = nextReportSeq(),
  ): Promise<void> {
    return sendRequest({
      id: `${SOURCE}:${Date.now()}:${Math.random().toString(36).slice(2)}`,
      method: "pane.report_agent",
      params: withSessionRef({
        pane_id: paneId,
        source: SOURCE,
        agent: "pi",
        state,
        message,
        seq,
      }),
    });
  }

  function queueState(state: AgentState, message?: string): void {
    queuedState = { state, message, seq: nextReportSeq() };
    if (!sendInFlight) {
      void drainStateQueue();
    }
  }

  async function drainStateQueue(): Promise<void> {
    if (sendInFlight) {
      return;
    }

    sendInFlight = true;
    try {
      while (queuedState) {
        const next = queuedState;
        queuedState = undefined;
        await sendState(next.state, next.message, next.seq);
      }
    } finally {
      sendInFlight = false;
      if (queuedState) {
        void drainStateQueue();
      }
    }
  }

  let agentActive = false;
  let blockedCount = 0;
  let blockedMessage: string | undefined;
  // Counted like herdr:blocked; pi-subagents closes a raise before re-raising
  // it with an updated label.
  let busyCount = 0;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;
  let lastState: AgentState | undefined;
  let lastMessage: string | undefined;
  let rootSession = false;

  function desiredState(): { state: AgentState; message: string | undefined } {
    if (blockedCount > 0) {
      return { state: "blocked", message: blockedMessage };
    }
    if (agentActive || busyCount > 0) {
      return { state: "working", message: undefined };
    }
    return { state: "idle", message: undefined };
  }

  function cancelIdle(): void {
    if (idleTimer) {
      clearTimeout(idleTimer);
      idleTimer = undefined;
    }
  }

  function publishState(force = false): void {
    cancelIdle();
    const next = desiredState();
    if (!force && next.state === lastState && next.message === lastMessage) {
      return;
    }
    lastState = next.state;
    lastMessage = next.message;
    queueState(next.state, next.message);
  }

  function publishStateSoon(): void {
    const next = desiredState();
    if (next.state !== "idle" || lastState !== "working") {
      publishState();
      return;
    }
    if (idleTimer) {
      return;
    }
    idleTimer = setTimeout(() => {
      idleTimer = undefined;
      publishState();
    }, busyIdleDebounceMs);
    idleTimer.unref?.();
  }

  pi.events.on("herdr:busy", (raw) => {
    const data = raw as HerdrSignalPayload | undefined;
    // Track before the root session is known: on reload, pi-subagents may
    // re-raise busy from its own session_start before ours runs.
    busyCount = data?.active ? busyCount + 1 : Math.max(0, busyCount - 1);
    if (!rootSession) {
      return;
    }
    if (data?.active) {
      publishState();
    } else {
      publishStateSoon();
    }
  });

  pi.events.on("herdr:blocked", (raw) => {
    const data = raw as HerdrSignalPayload | undefined;
    if (!rootSession) {
      return;
    }
    if (!data?.active) {
      blockedCount = Math.max(0, blockedCount - 1);
      if (blockedCount === 0) {
        blockedMessage = undefined;
      }
      publishState();
      return;
    }

    blockedCount += 1;
    blockedMessage = data.label;
    publishState();
  });

  pi.on(
    "session_start",
    async (event: SessionStartEventLike, ctx?: ContextLike) => {
      // TUI only: RPC/JSON/print modes are headless (no PTY herdr can display),
      // and RPC still reports hasUI=true, so mode is the reliable gate.
      if (ctx?.mode !== "tui") {
        return;
      }
      rootSession = true;
      updateSessionRef(ctx);
      await reportSession(event?.reason);
      // A reload can replace this extension mid-run without emitting another agent_start.
      agentActive = ctx?.isIdle?.() === false;
      publishState(true);
    },
  );

  pi.on("agent_start", (_event: unknown, ctx?: ContextLike) => {
    if (!rootSession) {
      return;
    }
    updateSessionRef(ctx);
    void reportSession();
    agentActive = true;
    publishState();
  });

  pi.on("agent_settled", (_event: unknown, ctx?: ContextLike) => {
    if (!rootSession || ctx?.isIdle?.() !== true) {
      return;
    }

    agentActive = false;
    publishState();
  });

  pi.on("session_shutdown", () => {
    cancelIdle();
  });
}
