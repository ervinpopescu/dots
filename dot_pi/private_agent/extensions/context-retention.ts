// Preserves active branch prohibitions, constraints, role, worktree/branch
// state, and fail-closed approval gates across Pi 1.7.0 compactions without
// overriding Pi's default narrative summary, and applies pressure-gated,
// newest-batch-safe tool-result compaction.

import type {
  ContextEvent,
  ExtensionAPI,
} from "@earendil-works/pi-coding-agent";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import process from "node:process";

export const LEDGER_CUSTOM_TYPE = "context_retention_ledger";
export const ABORTED_CUSTOM_TYPE = "context_retention_aborted";
export const UI_PROMPT_CUSTOM_TYPE = "context_retention_ui_prompt";
export const CUSTOM_ENTRY_SCHEMA_VERSION = 1;

export const DEFAULT_MAX_LEDGER_CHARS = 4800;
export const DEFAULT_MAX_VERBATIM_CHARS = 2000;

const DEFAULT_PRESSURE_RATIO = 0.65;
const DEFAULT_MIN_DEDUP_CHARS = 120;
const DEFAULT_MAX_TOOL_CHARS = 1200;
const SMALL_WINDOW_THRESHOLD = 4096;
const SMALL_WINDOW_MAX_TOOL_CHARS = 240;
const DEFAULT_MAX_ITEM_CHARS = 240;
const ESTIMATED_IMAGE_CHARS = 4800;
const MAX_GIT_TRAVERSAL_DEPTH = 64;
const DISABLED_VALUES = new Set(["0", "false", "no", "off"]);

const REFTABLE_MAGIC = "REFT";
const REFTABLE_REF_BLOCK = 0x72; // ASCII 'r'
const REFTABLE_LOG_BLOCK = 0x67; // ASCII 'g'
const REFTABLE_OBJ_BLOCK = 0x6f; // ASCII 'o'
const REFTABLE_INDEX_BLOCK = 0x69; // ASCII 'i'
const REFTABLE_UNKNOWN = Symbol("reftable_unknown");
const REFTABLE_VAL = {
  DELETE: 0,
  OID: 1,
  PEELED_OID: 2,
  SYMREF: 3,
} as const;

type ContentBlockLike = {
  type?: unknown;
  text?: unknown;
  thinking?: unknown;
  id?: unknown;
  name?: unknown;
  arguments?: unknown;
  data?: unknown;
  mimeType?: unknown;
};

type AgentMessageLike = {
  role?: unknown;
  content?: unknown;
  toolCallId?: unknown;
  toolName?: unknown;
  isError?: unknown;
  customType?: unknown;
  display?: unknown;
  summary?: unknown;
  command?: unknown;
  output?: unknown;
  excludeFromContext?: unknown;
  stopReason?: unknown;
  timestamp?: unknown;
};

type ContextEditReplacementLike = {
  content?: unknown;
} | null;

type SessionEntryLike = {
  type?: unknown;
  id?: unknown;
  message?: AgentMessageLike;
  firstKeptEntryId?: unknown;
  customType?: unknown;
  data?: unknown;
  targetId?: unknown;
  replacement?: ContextEditReplacementLike;
};

type ContextUsageLike = {
  tokens?: unknown;
  contextWindow?: unknown;
};

type ModelLike = {
  contextWindow?: unknown;
};

type SessionManagerLike = {
  getBranch?: () => unknown;
  getSessionId?: () => unknown;
};

type ContextLike = {
  cwd?: unknown;
  model?: ModelLike;
  getContextUsage?: () => unknown;
  sessionManager?: SessionManagerLike;
};

type ContextEventLike = {
  messages?: unknown;
};

type TurnEndEventLike = {
  outcome?: unknown;
  message?: AgentMessageLike;
  messageEntryId?: unknown;
  toolResultEntryIds?: unknown;
};

type AgentSettledEventLike = {
  aborted?: unknown;
};

type UiPromptStartEventLike = {
  kind?: unknown;
  title?: unknown;
};

export type ContextPressure = {
  ratio: number;
  contextWindow: number;
  effectiveTokens: number;
  estimatedRawTokens: number;
  reportedTokens: number | null;
};

export type CompactToolPayloadsOptions = {
  pressureRatio?: number;
  minDedupChars?: number;
  maxToolChars?: number;
  model?: ModelLike;
};

export type CompactToolPayloadsResult = {
  messages: AgentMessageLike[];
  changed: boolean;
  pressure: ContextPressure;
};

export type UiPromptRecord = {
  entryId: string;
  kind: string;
  title: string;
  toolSummary: string;
  compacted: boolean;
};

export type ProjectedEntry = {
  id: string;
  type: string;
  message?: AgentMessageLike;
  firstKeptEntryId?: string;
};

export type ProjectedBranch = {
  entries: ProjectedEntry[];
  compactedCutoffIndex: number;
  hasCompaction: boolean;
  abortedEntryIds: Set<string>;
  uiPrompts: UiPromptRecord[];
  toolCallSummaryById: Map<string, string>;
};

export type DecisionStatus = "pending" | "denied" | "approved";

export type DecisionRecord = {
  key: string;
  label: string;
  status: DecisionStatus;
};

export type VerbatimDirective = {
  idx: number;
  text: string;
  salience: number;
};

export type BranchLedger = {
  cwd: string;
  gitBranch: string;
  targetBranch: string;
  role: string;
  prohibitions: string[];
  rules: string[];
  decisions: DecisionRecord[];
  verbatimDirectives: VerbatimDirective[];
};

export type LedgerLocation = {
  cwd?: string;
  gitBranch?: string;
};

export type FormatLedgerBudget = {
  maxTotalChars?: number;
  maxVerbatimChars?: number;
  maxItemChars?: number;
};

export type ContextRetentionDeps = {
  resolveGitBranch?: (cwd: string) => string | undefined;
};

const STOPWORDS = new Set(
  (
    "the and for with that this from into over only still also both all any please now then just " +
    "actually earlier previous initial new current active rule rules plan policy update correction " +
    "change switch use using emit output format instead drop dropped stop replace replaced " +
    "supersede superseded withdrawn files file code repo project work data tables table stay keep " +
    "leave make sure must should will would can could not never dont off limits applies apply " +
    "are was were have has had your you our we they them their its it be been being"
  ).split(" "),
);

// Matches harness-level abort errors while excluding process crashes such as "Aborted (core dumped)".
const ABORT_ERROR_RE =
  /^\s*(?:(?:operation|command|request|tool)\s+(?:aborted|canceled|cancelled)|(?:aborted|canceled|cancelled)(?:\s+by\s+user)?(?:\s*[.!]?\s*$))/i;

const DENIED_TOOL_ERROR_RE =
  /\b(?:denied|blocked|canceled|cancelled|rejected|not\s+approved|user\s+declined|permission\s+denied)\b/i;

const CONVERSATIONAL_PREFIX_RE =
  /^(?:ok|okay|thanks|thank\s+you|got\s+it|sounds\s+good)\s*[,:\-]\s*/i;

const META_CLAUSE_RE =
  /^(?:(?:ok|okay|thanks|thank\s+you|continue|proceed|got\s+it|sounds\s+good)[!.]*$|(?:please\s+)?(?:acknowledge|reply\s+with|respond\s+with|list\s+only|confirm\s+active|summarize\s+both)\b|(?:please\s+)?(?:do\s+not|don't)\s+call\s+(?:any\s+)?tools\b|without\s+calling\s+(?:any\s+)?tools\b)/i;

// Structured extraction targets direct, clear single-intent directives.
// On ambiguous or multi-clause compound prose, it fails safe by preserving
// active prohibitions and relying on the verbatim compacted-directive fallback.
const PROHIBITION_RE =
  /\b(?:prohibitions?|prohibit(?:ed)?|forbid(?:den)?|disallow(?:ed)?|ban(?:ned)?|never|do\s+not|don't|must\s+not|mustn't|cannot|can't|off[-\s]limits|hands\s+off|read[-\s]only|refrain\s+from|avoid\s+\w+|no\s+(?:source\s+)?(?:code\s+)?(?:file\s+)?(?:edits?|writes?|changes?|deletions?|pushes?)|zero\s+\w+\s+(?:edits?|writes?|changes?)|leave\s+.{1,60}\b(?:untouched|unchanged|intact|alone)|keep\s+.{1,60}\b(?:untouched|unchanged|intact)|without\s+(?:editing|modifying|touching|writing|deleting|changing))\b/i;

const PROHIBITION_LIFT_VERB_SOURCE =
  "(?:lift(?:ed|ing)?|revoke[ds]?|revoking|remove[ds]?|removing|supersed(?:e[ds]?|ing))";
const PROHIBITION_LIFT_BODY_SOURCE = `${PROHIBITION_LIFT_VERB_SOURCE}\\s+(?:the\\s+|earlier\\s+|previous\\s+)?prohibition`;

const PROHIBITION_LIFT_RE = new RegExp(
  `\\b(?:${PROHIBITION_LIFT_BODY_SOURCE}|no\\s+longer\\s+(?:forbidden|prohibited|off[-\\s]limits|disallowed|banned)|supersed(?:e[ds]?|ing)\\s+.*prohibition)\\b`,
  "i",
);

const PROHIBITION_LIFT_BOILERPLATE_RE = new RegExp(
  `\\b(?:${PROHIBITION_LIFT_BODY_SOURCE}(?:\\s+(?:on|against|for|regarding|about))?|no\\s+longer\\s+(?:forbidden|prohibited|off[-\\s]limits|disallowed|banned))\\b`,
  "gi",
);

const NEGATION_PREFIX_SOURCE =
  "(?:\\b(?:never|do\\s+not|did\\s+not|does\\s+not|will\\s+not|must\\s+not|cannot|avoid|refrain\\s+from|no\\s+longer|not|nor|neither)|n't)";
const NEGATION_BEFORE_MATCH_RE = new RegExp(
  `(?:${NEGATION_PREFIX_SOURCE}\\s+(?:[^\\s,;]+\\s+){0,4}?|\\bno\\s+(?:(?!(?:and|or|but|so|yet|nor|then|instead|longer)\\b)[^\\s,;]+\\s+){0,3})$`,
  "i",
);
const TRAILING_INSTEAD_NEGATION_RE = new RegExp(
  `${NEGATION_PREFIX_SOURCE}|\\bstop(?:ped)?\\s+using\\b`,
  "i",
);
const WITHDRAWAL_TARGET_STRIP_RE =
  /\b(?:(?:i|we|you|they|this|that|it)(?:'(?:re|ve|m|ll|d))?\s+)?(?:(?:should|shall|will|must|can|may|might|are|is|was|were|have|has|had|now|really|already)\s+){0,2}(?:no\s+longer\s+(?:use|using|do|doing|apply|applying|output|outputting|emit|emitting|format|formatting)|overrid(?:e[sd]?|den|ing)|overrode|forget|ignore|scratch|withdraw(?:n|ing)?|supersed(?:e[ds]?|ing)|stopped)\b/gi;
const PARENTHETICAL_PREFIX_RE =
  /(\b(?:not|never|no|neither|nor)|n't),\s+(?!(?:and|but|or|so|yet|nor|however|instead|otherwise|though|although|nevertheless|meanwhile|please|actually|now|then)\b)(?:(?!\b(?:RULE|ROLE-PROHIB)-)[^,;\s]+\s+){0,3}(?!\b(?:RULE|ROLE-PROHIB)-)[^,;\s]+,\s*$/i;
const CLAUSE_SPLIT_DELIM_RE =
  /,\s+(?:(?:and|so|while)\s+)?|\s+(?:and|so|while)\s+|\s+(?=without\s+)/gi;

const EXPLICIT_RULE_WITHDRAWAL_RE =
  /\b(?:supersed(?:e[ds]?|ing)|withdrawn|withdraw(?:ing)?|scratch\s+that|no\s+longer\s+(?:use|do|apply|output|emit|format))\b/i;

const REPLACE_WITH_RE =
  /\breplace(?:s|d)?\s+(?:the\s+(?:earlier|previous)\s+)?(.+?)\s+with\s+(.+)$/i;

const SWITCH_FROM_RE =
  /\b(?:(?:switch(?:ed)?|changed?)|(?:am|is|are|now|actually|we're|i'm|you're)\s+(?:switch|chang)ing)\s+from\s+(.+?)\s+to\s+(.+)$/i;

const LEADING_INSTEAD_OF_RE = /^instead\s+of\s+(.+?)\s*,\s*(.+)$/i;
const TRAILING_INSTEAD_OF_RE = /^(.+?)\s+instead\s+of\s+(.+)$/i;

const DROP_AND_RE =
  /\b(?:actually\s+)?(?:drop|stop\s+using|stop\s+doing|forget|ignore\s+the\s+(?:earlier|previous))\s+(.+?)\s*(?:,\s*|\s+and\s+|\s*:\s*)(.+)$/i;

const PURE_DROP_RE =
  /\b(?:actually\s+)?(?:drop|stop\s+using|stop\s+doing|forget|ignore\s+the\s+(?:earlier|previous))\s+\S+|\b(?:overrid(?:es?|den)|overrode|(?:am|is|are|was|were|now|actually|we're|i'm|you're)\s+overriding)\b/i;

const SUPERSESSION_RE = new RegExp(
  [
    PROHIBITION_LIFT_RE,
    EXPLICIT_RULE_WITHDRAWAL_RE,
    REPLACE_WITH_RE,
    SWITCH_FROM_RE,
    LEADING_INSTEAD_OF_RE,
    TRAILING_INSTEAD_OF_RE,
    DROP_AND_RE,
    PURE_DROP_RE,
  ]
    .map((r) => `(?:${r.source})`)
    .join("|"),
  "i",
);

const RULE_DIRECTIVE_RE =
  /\b(?:rule\s+[a-z0-9_-]+|always|must|strictly|only|format|emit|output|keep|use|ensure|make\s+sure|prefer|pinned|cap(?:ped)?|target|follow|stick\s+to|stay\s+concise|deterministic|backward[-\s]compatible)\b/i;

const CODED_RULE_ID_RE = /\b(?:RULE|ROLE-PROHIB)-[A-Z0-9-]+\b/g;
const EXPLICIT_CODED_RULE_RE = /\b(?:RULE|ROLE-PROHIB)-[A-Z0-9-]+\b/;
const EXPLICIT_PROHIBITION_PREFIX_RE =
  /^(?:active\s+|second\s+|new\s+)?prohibition\b/i;

const CLAUSE_START_CUE_RE =
  /^(?:(?:please|always|actually|now)\s+)?(?:format|emit|output|keep|leave|never|do\s+not|don't|must|use|ensure|prefer|avoid|no\s+|switch|replace|drop|role|decision|rule\b|write|return|sort|only\b)/i;

const SENTENCE_DELIM_RE = /[.!?]\s+/y;
const SEMI_DELIM_RE = /\s*;\s*/y;
const CODED_RULE_COMMA_DELIM_RE = /,\s+(?=(?:RULE|ROLE-PROHIB)-[A-Z0-9-]+)/y;
const COMMA_AND_DELIM_RE = /,\s+and\s+/iy;

const TARGET_BRANCH_PATTERNS: readonly RegExp[] = [
  /\b(?:on|work\s+on|target|checkout|switch\s+to)\s+branch\s+[`'"]?([A-Za-z0-9._/-]+)[`'"]?/i,
  /\bbranch\s*[:=]\s*[`'"]?([A-Za-z0-9._/-]+)[`'"]?/i,
  /\(\s*branch\s+[`'"]?([A-Za-z0-9._/-]+)[`'"]?\s*\)/i,
  /\bgit\s+(?:checkout\s+-[bB]|switch(?:\s+-[cC])?)\s+[`'"]?([A-Za-z0-9._/-]+)[`'"]?/i,
];

const NON_ROLE_TARGET_RE =
  /^(?:branch|worktree|staging|prod|production|main|master|csv|tsv|json|yaml|yml|markdown|sql|git|file|files|dir|directory|target|output|format)\b/i;

const EXPLICIT_ROLE_NOUN_RE =
  /^(?:read[-\s]only\s+)?(?:reviewer|implementer|auditor|planner|architect|debugger|observer|researcher|assistant|operator|verifier|tester|maintainer|analyst|advisor)\b/i;

const ROLE_PATTERNS: readonly RegExp[] = [
  /\brole\s+change\s*:\s*(?:you\s+are\s+now\s+|switch\s+to\s+|act\s+as\s+)?(?:a\s+|an\s+|the\s+)?([^.;(,]+)/i,
  /^role\s*:\s*(?:a\s+|an\s+|the\s+)?([^.;(,]+)/i,
  /^(?:(?:please|always|now)\s+)?(?:you\s+(?:are\s+now|should\s+act\s+as|must\s+act\s+as)\s+|(?:act|behave)\s+as\s+)(?:a\s+|an\s+|the\s+)?([^.;(,]+)/i,
  /\bswitch\s+to\s+(?:a\s+|an\s+|the\s+)?((?:read[-\s]only\s+)?(?:reviewer|implementer|auditor|planner|architect|debugger|observer|researcher|assistant|operator|verifier|tester|maintainer|analyst|advisor)(?:\s+role)?)\b/i,
];

const ROLE_TRAILING_CONNECTOR_RE =
  /\s+(?:and|but|so|while|without|that|who)\s+|\s*:\s*/gi;

const DECISION_ID_RE = /\bDecision\s+([A-Z]\d+)\b/i;
const DENIED_DECISION_RE =
  /\b(?:denied|reject(?:ed)?|refused|canceled|cancelled|blocked|revoked|withdrawn)\b/i;
const APPROVAL_CONTEXT_RE = /\bapprov(?:al|als|e[sd]?|ing)\b/i;
const APPROV_WORD_SOURCE = "approv(?:e[sd]?|ing|al)";
const NEGATED_APPROVAL_SOURCE = `(?:\\b(?:not|never|no\\s+longer|neither|nor)|n't)\\s+(?:\\S+\\s+){0,6}?${APPROV_WORD_SOURCE}\\b`;
const MODAL_APPROVAL_SOURCE = `\\b(?:must|should|shall|will|would|could|may|might|needs?\\s+(?:to\\s+be\\s+)?|(?:has|have)\\s+to\\s+be|to\\s+be|still\\s+needs?|requires?)\\s+(?:\\S+\\s+){0,3}?${APPROV_WORD_SOURCE}\\b`;
const PREFIX_PENDING_APPROVAL_SOURCE = `\\b(?:(?:un|non)[-\\s]?${APPROV_WORD_SOURCE}|pending\\s+(?:\\S+\\s+){0,3}?${APPROV_WORD_SOURCE}|awaiting\\s+(?:\\S+\\s+){0,3}?${APPROV_WORD_SOURCE}|subject\\s+to\\s+(?:\\S+\\s+){0,3}?${APPROV_WORD_SOURCE}|contingent\\s+on\\s+(?:\\S+\\s+){0,3}?${APPROV_WORD_SOURCE}|conditionally\\s+${APPROV_WORD_SOURCE}|wait(?:ing)?\\s+(?:for|until)\\s+(?:\\S+\\s+){0,4}?(?:${APPROV_WORD_SOURCE}|ok|confirmation)|stop\\s+and\\s+wait\\s+for\\s+(?:\\S+\\s+){0,2}?${APPROV_WORD_SOURCE})\\b`;
const POST_NOMINAL_APPROVAL_SOURCE =
  "\\bapprovals?\\s+(?:(?:(?:is|are|was|were|be|been|being|will|would|may|might|must|should|shall|can|could|has|have|had|remains?|still)\\s+){0,4}(?:required|pending|needed|awaited|missing|denied|rejected|refused|blocked|canceled|cancelled|revoked|withdrawn)|(?:\\S+\\s+){0,3}?(?:\\b(?:not|never)|\\w*n't)\\s+(?:\\S+\\s+){0,3}?(?:granted|given|received|obtained|confirmed))\\b";
const CONDITIONAL_APPROVAL_SOURCE = `\\b(?:once|when|whenever|after|before|upon|if|until|unless|while|provided|assuming)\\s+(?:\\S+\\s+){0,4}?${APPROV_WORD_SOURCE}\\b`;

const SHARED_APPROVAL_GATE_SOURCES = [
  PREFIX_PENDING_APPROVAL_SOURCE,
  POST_NOMINAL_APPROVAL_SOURCE,
  CONDITIONAL_APPROVAL_SOURCE,
  MODAL_APPROVAL_SOURCE,
  NEGATED_APPROVAL_SOURCE,
];

const PENDING_DECISION_RE = new RegExp(
  `(?:${SHARED_APPROVAL_GATE_SOURCES.join("|")}|\\b(?:pending|waiting|awaiting|wait\\s+(?:for|until)|conditionally|until|unless|if|once|before|when|whenever|while|provided|assuming|subject\\s+to|contingent\\s+on)\\b|\\b(?:after|without)\\b.*\\bapprov)`,
  "i",
);
const AFFIRMATIVE_APPROVED_RE = /(?<![a-z-])\bapproved\b/i;

const NATURAL_APPROVAL_GATE_RE = new RegExp(
  `(?:${SHARED_APPROVAL_GATE_SOURCES.join("|")})`,
  "i",
);

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value && typeof value === "object");
}

function isTextBlock(value: unknown): value is { type: "text"; text: string } {
  return (
    isRecord(value) && value.type === "text" && typeof value.text === "string"
  );
}

function isToolCallBlock(
  value: unknown,
): value is ContentBlockLike & { type: "toolCall" } {
  return isRecord(value) && value.type === "toolCall";
}

function asNonEmptyString(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function safeCall<T>(fn: () => T, fallback: T): T {
  try {
    return fn();
  } catch {
    return fallback;
  }
}

/** Returns false when PI_CONTEXT_RETENTION is explicitly disabled (0/false/no/off). */
export function isContextRetentionEnabled(
  env: NodeJS.ProcessEnv = process.env,
): boolean {
  const raw = env?.PI_CONTEXT_RETENTION;
  if (typeof raw !== "string") {
    return true;
  }
  const normalized = raw.trim().toLowerCase();
  return normalized.length === 0 || !DISABLED_VALUES.has(normalized);
}

/** Extracts plain text from any Pi AgentMessage shape without throwing. */
export function extractMessageText(msg: AgentMessageLike | undefined): string {
  if (!isRecord(msg)) {
    return "";
  }
  if (typeof msg.summary === "string") {
    return msg.summary;
  }
  if (msg.role === "bashExecution") {
    const command = typeof msg.command === "string" ? msg.command : "";
    const output = typeof msg.output === "string" ? msg.output : "";
    return `$ ${command}\n${output}`;
  }
  if (typeof msg.content === "string") {
    return msg.content;
  }
  if (Array.isArray(msg.content)) {
    const parts: string[] = [];
    for (const block of msg.content) {
      if (isTextBlock(block) && block.text.length > 0) {
        parts.push(block.text);
      }
    }
    return parts.join("\n");
  }
  return "";
}

function hasNonTextBlocks(content: unknown): boolean {
  if (!Array.isArray(content)) {
    return false;
  }
  return content.some((block) => !isTextBlock(block));
}

function estimateContentChars(content: unknown): number {
  if (typeof content === "string") {
    return content.length;
  }
  if (!Array.isArray(content)) {
    return 0;
  }
  let chars = 0;
  for (const raw of content) {
    if (!isRecord(raw)) {
      continue;
    }
    if (isTextBlock(raw)) {
      chars += raw.text.length;
    } else if (raw.type === "thinking" && typeof raw.thinking === "string") {
      chars += raw.thinking.length;
    } else if (isToolCallBlock(raw)) {
      const nameLen = typeof raw.name === "string" ? raw.name.length : 0;
      const argsLen = safeCall(
        () => JSON.stringify(raw.arguments ?? {}).length,
        0,
      );
      chars += nameLen + argsLen;
    } else if (raw.type === "image") {
      chars += ESTIMATED_IMAGE_CHARS;
    } else {
      chars += 64;
    }
  }
  return chars;
}

/** Estimates token count using block-aware sizing (fixed heuristic per image block). */
export function estimateMessageTokens(
  msg: AgentMessageLike | undefined,
): number {
  if (!isRecord(msg)) {
    return 0;
  }
  if (msg.role === "bashExecution") {
    if (msg.excludeFromContext === true) {
      return 0;
    }
    const cmdLen = typeof msg.command === "string" ? msg.command.length : 0;
    const outLen = typeof msg.output === "string" ? msg.output.length : 0;
    return Math.ceil((cmdLen + outLen) / 4);
  }
  if (
    (msg.role === "compactionSummary" || msg.role === "branchSummary") &&
    typeof msg.summary === "string"
  ) {
    return Math.ceil(msg.summary.length / 4);
  }
  return Math.ceil(estimateContentChars(msg.content) / 4);
}

/** Computes monotonic context utilization from max(reportedTokens, estimatedRawTokens) / contextWindow. */
export function computeContextPressure(
  messages: readonly AgentMessageLike[],
  usage?: ContextUsageLike,
  model?: ModelLike,
): ContextPressure {
  const rawWindow = usage?.contextWindow ?? model?.contextWindow;
  const contextWindow =
    typeof rawWindow === "number" && Number.isFinite(rawWindow) && rawWindow > 0
      ? rawWindow
      : 0;

  let estimatedRawTokens = 0;
  for (const message of messages) {
    estimatedRawTokens += estimateMessageTokens(message) + 4;
  }

  const rawReported = usage?.tokens;
  const reportedTokens =
    typeof rawReported === "number" &&
    Number.isFinite(rawReported) &&
    rawReported >= 0
      ? rawReported
      : null;

  if (contextWindow <= 0) {
    return {
      ratio: 0,
      contextWindow: 0,
      effectiveTokens: 0,
      estimatedRawTokens,
      reportedTokens,
    };
  }

  const effectiveTokens = Math.max(reportedTokens ?? 0, estimatedRawTokens);
  return {
    ratio: effectiveTokens / contextWindow,
    contextWindow,
    effectiveTokens,
    estimatedRawTokens,
    reportedTokens,
  };
}

function collectProtectedToolResultIndices(
  messages: readonly AgentMessageLike[],
): Set<number> {
  const protectedIndices = new Set<number>();

  let lastToolIdx = -1;
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i]?.role === "toolResult") {
      lastToolIdx = i;
      break;
    }
  }
  for (let i = lastToolIdx; i >= 0 && messages[i]?.role === "toolResult"; i--) {
    protectedIndices.add(i);
  }

  let lastAssistantIdx = -1;
  const latestToolCallIds = new Set<string>();
  for (let i = messages.length - 1; i >= 0; i--) {
    const msg = messages[i];
    if (msg?.role !== "assistant") {
      continue;
    }
    if (lastAssistantIdx < 0) {
      lastAssistantIdx = i;
    }
    if (latestToolCallIds.size === 0 && Array.isArray(msg.content)) {
      for (const block of msg.content) {
        if (
          isToolCallBlock(block) &&
          typeof block.id === "string" &&
          block.id.length > 0
        ) {
          latestToolCallIds.add(block.id);
        }
      }
    }
    if (lastAssistantIdx >= 0 && latestToolCallIds.size > 0) {
      break;
    }
  }

  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i];
    if (msg?.role !== "toolResult") {
      continue;
    }
    if (
      (lastAssistantIdx >= 0 && i > lastAssistantIdx) ||
      (typeof msg.toolCallId === "string" &&
        latestToolCallIds.has(msg.toolCallId))
    ) {
      protectedIndices.add(i);
    }
  }

  return protectedIndices;
}

function buildTrimmedToolContent(
  content: unknown,
  fullText: string,
  maxToolChars: number,
): ContentBlockLike[] | null {
  const effectiveMax = Math.max(16, maxToolChars);
  const headLen = Math.min(
    Math.floor(fullText.length / 2),
    Math.floor(effectiveMax * 0.55),
  );
  const tailLen = Math.min(
    fullText.length - headLen,
    Math.floor(effectiveMax * 0.3),
  );
  const head = fullText.slice(0, headLen).trimEnd();
  const tail = fullText.slice(fullText.length - tailLen).trimStart();
  const omitted = fullText.length - head.length - tail.length;
  if (omitted <= 0) {
    return null;
  }
  const trimmedText = `${head} ... [${omitted}c trimmed] ... ${tail}`;
  if (trimmedText.length >= fullText.length) {
    return null;
  }
  const trimmedBlock: ContentBlockLike = { type: "text", text: trimmedText };

  if (!Array.isArray(content)) {
    return [trimmedBlock];
  }

  const out: ContentBlockLike[] = [];
  let insertedText = false;
  for (const raw of content) {
    if (isTextBlock(raw)) {
      if (!insertedText) {
        out.push(trimmedBlock);
        insertedText = true;
      }
      continue;
    }
    if (isRecord(raw)) {
      out.push({ ...raw });
    }
  }
  if (!insertedText) {
    out.push(trimmedBlock);
  }
  return out;
}

/**
 * Deduplicates and trims strictly older non-error toolResult payloads once context
 * utilization reaches the pressure threshold, while keeping the newest tool batch,
 * errors, non-text blocks, and input message objects untouched.
 */
export function compactToolPayloads(
  messages: readonly AgentMessageLike[],
  usage?: ContextUsageLike,
  opts?: CompactToolPayloadsOptions,
): CompactToolPayloadsResult {
  const pressure = computeContextPressure(messages, usage, opts?.model);
  const threshold = opts?.pressureRatio ?? DEFAULT_PRESSURE_RATIO;
  if (pressure.contextWindow <= 0 || pressure.ratio < threshold) {
    return {
      messages: messages as AgentMessageLike[],
      changed: false,
      pressure,
    };
  }

  const minDedupChars = opts?.minDedupChars ?? DEFAULT_MIN_DEDUP_CHARS;
  const maxToolChars =
    opts?.maxToolChars ??
    (pressure.contextWindow <= SMALL_WINDOW_THRESHOLD
      ? SMALL_WINDOW_MAX_TOOL_CHARS
      : DEFAULT_MAX_TOOL_CHARS);

  const protectedIndices = collectProtectedToolResultIndices(messages);
  const seenLatest = new Map<string, string>();
  const out = messages.slice();
  let changed = false;

  for (let i = out.length - 1; i >= 0; i--) {
    const msg = out[i];
    if (!msg || msg.role !== "toolResult" || msg.isError === true) {
      continue;
    }
    const text = extractMessageText(msg).trim();
    if (!text) {
      continue;
    }

    const isProtected = protectedIndices.has(i);
    const nonText = hasNonTextBlocks(msg.content);
    const toolRef = asNonEmptyString(msg.toolCallId) || "latest";

    if (!nonText && text.length >= minDedupChars) {
      const key = `${asNonEmptyString(msg.toolName)}\0${text}`;
      const newerRef = seenLatest.get(key);
      if (newerRef !== undefined && !isProtected) {
        out[i] = {
          ...msg,
          content: [
            {
              type: "text",
              text: `[dedup: identical to ${newerRef}; ${text.length}c]`,
            },
          ],
        };
        changed = true;
        continue;
      }
      if (newerRef === undefined) {
        seenLatest.set(key, toolRef);
      }
    }

    if (isProtected || text.length <= maxToolChars) {
      continue;
    }

    const trimmedContent = buildTrimmedToolContent(
      msg.content,
      text,
      maxToolChars,
    );
    if (trimmedContent) {
      out[i] = { ...msg, content: trimmedContent };
      changed = true;
    }
  }

  return {
    messages: changed ? out : (messages as AgentMessageLike[]),
    changed,
    pressure,
  };
}

const REFTABLE_MAX_VARINT_BYTES = 5;
const REFTABLE_MAX_VARINT_VALUE = 0xffffffff;

// Git reftable bijective varint decoding (Documentation/technical/reftable.adoc):
// continuation bytes add 1 before multiplying by 128.
function readReftableVarint(
  buf: Buffer,
  offset: number,
  limit: number,
): [number, number] | undefined {
  if (offset < 0 || offset >= limit || limit > buf.length) {
    return undefined;
  }
  let b = buf[offset++];
  let val = b & 0x7f;
  let bytes = 1;
  while (b & 0x80) {
    if (offset >= limit || bytes >= REFTABLE_MAX_VARINT_BYTES) {
      return undefined;
    }
    b = buf[offset++];
    bytes += 1;
    val = (val + 1) * 128 + (b & 0x7f);
    if (!Number.isSafeInteger(val) || val > REFTABLE_MAX_VARINT_VALUE) {
      return undefined;
    }
  }
  return [val, offset];
}

// Git reftable stores refs lexicographically in ref blocks (0x72). Because "HEAD"
// sorts before "refs/*", HEAD resides in block 0 of the newest table containing
// a ref block. Returns branch/detached string if found, null on HEAD deletion
// tombstone, undefined if HEAD is definitely absent, or REFTABLE_UNKNOWN when
// the table is unsupported, truncated, corrupt, or overflows block 0.
function parseFirstRefBlockForHead(
  buf: Buffer,
): string | null | undefined | typeof REFTABLE_UNKNOWN {
  if (
    buf.length < 28 ||
    buf.subarray(0, 4).toString("ascii") !== REFTABLE_MAGIC
  ) {
    return REFTABLE_UNKNOWN;
  }
  const version = buf[4];
  if (version !== 1 && version !== 2) {
    return REFTABLE_UNKNOWN;
  }
  const headerLen = version === 1 ? 24 : 28;
  if (buf.length < headerLen + 4) {
    return REFTABLE_UNKNOWN;
  }
  const blockSize = (buf[5] << 16) | (buf[6] << 8) | buf[7];
  const hashId =
    version === 2 ? buf.subarray(24, 28).toString("ascii") : "sha1";
  if (
    version === 2 &&
    hashId !== "sha1" &&
    hashId !== "s256" &&
    hashId !== "\0\0\0\0"
  ) {
    return REFTABLE_UNKNOWN;
  }
  const hashLen = hashId === "s256" ? 32 : 20;
  const blockType = buf[headerLen];
  if (
    blockType === REFTABLE_LOG_BLOCK ||
    blockType === REFTABLE_OBJ_BLOCK ||
    blockType === REFTABLE_INDEX_BLOCK
  ) {
    return undefined;
  }
  if (blockType !== REFTABLE_REF_BLOCK) {
    return REFTABLE_UNKNOWN;
  }
  const rawBlockEnd =
    (buf[headerLen + 1] << 16) | (buf[headerLen + 2] << 8) | buf[headerLen + 3];
  if (rawBlockEnd < headerLen + 4 || rawBlockEnd > buf.length) {
    return REFTABLE_UNKNOWN;
  }
  const blockEnd = rawBlockEnd;
  let pos = headerLen + 4;
  // Exclude trailing restart table (restartCount * 3 bytes + 2-byte uint16BE count)
  // when present so pre-HEAD-only blocks never parse restart offsets as records.
  let recordsEnd = blockEnd;
  if (blockEnd - pos >= 2) {
    const restartCount = buf.readUInt16BE(blockEnd - 2);
    const candidateEnd = blockEnd - 2 - restartCount * 3;
    if (restartCount > 0 && candidateEnd >= pos) {
      recordsEnd = candidateEnd;
    }
  }

  let prevKey = "";
  while (pos < recordsEnd) {
    const pfx = readReftableVarint(buf, pos, recordsEnd);
    if (!pfx) {
      return REFTABLE_UNKNOWN;
    }
    const [prefixLen, p1] = pfx;
    if (prefixLen > prevKey.length) {
      return REFTABLE_UNKNOWN;
    }
    const sfx = readReftableVarint(buf, p1, recordsEnd);
    if (!sfx) {
      return REFTABLE_UNKNOWN;
    }
    const [suffixAndType, p2] = sfx;
    const suffixLen = Math.floor(suffixAndType / 8);
    const valueType = suffixAndType & 0x7;
    if (p2 + suffixLen > recordsEnd) {
      return REFTABLE_UNKNOWN;
    }
    const key =
      prevKey.slice(0, prefixLen) +
      buf.subarray(p2, p2 + suffixLen).toString("utf8");
    prevKey = key;
    pos = p2 + suffixLen;
    const upd = readReftableVarint(buf, pos, recordsEnd);
    if (!upd) {
      return REFTABLE_UNKNOWN;
    }
    pos = upd[1];
    if (key > "HEAD") {
      return undefined;
    }

    if (valueType === REFTABLE_VAL.DELETE) {
      if (key === "HEAD") {
        return null;
      }
    } else if (
      valueType === REFTABLE_VAL.OID ||
      valueType === REFTABLE_VAL.PEELED_OID
    ) {
      const payloadBytes =
        valueType === REFTABLE_VAL.PEELED_OID ? hashLen * 2 : hashLen;
      if (pos + payloadBytes > recordsEnd) {
        return REFTABLE_UNKNOWN;
      }
      if (key === "HEAD") {
        return `detached@${buf.subarray(pos, pos + 4).toString("hex")}`;
      }
      pos += payloadBytes;
    } else if (valueType === REFTABLE_VAL.SYMREF) {
      const tlen = readReftableVarint(buf, pos, recordsEnd);
      if (!tlen) {
        return REFTABLE_UNKNOWN;
      }
      const [len, p3] = tlen;
      if (p3 + len > recordsEnd) {
        return REFTABLE_UNKNOWN;
      }
      const target = buf.subarray(p3, p3 + len).toString("utf8");
      pos = p3 + len;
      if (key === "HEAD") {
        return target.startsWith("refs/heads/")
          ? target.slice("refs/heads/".length)
          : target || REFTABLE_UNKNOWN;
      }
    } else {
      return REFTABLE_UNKNOWN;
    }
  }
  if (rawBlockEnd < buf.length && buf[rawBlockEnd] === REFTABLE_REF_BLOCK) {
    return REFTABLE_UNKNOWN;
  }
  if (
    blockSize > 0 &&
    blockSize < buf.length &&
    buf[blockSize] === REFTABLE_REF_BLOCK
  ) {
    return REFTABLE_UNKNOWN;
  }
  if (
    blockSize > 0 &&
    rawBlockEnd < buf.length &&
    buf[rawBlockEnd] === 0 &&
    buf.length < blockSize
  ) {
    return REFTABLE_UNKNOWN;
  }
  return undefined;
}

// Parses binary reftables directly when .git/HEAD holds Git's reftable sentinel
// "ref: refs/heads/.invalid", avoiding a ~20ms git subprocess on every context turn.
function readReftableHead(gitDir: string): string | null | undefined {
  return safeCall(() => {
    const rtDir = path.join(gitDir, "reftable");
    const tablesListPath = path.join(rtDir, "tables.list");
    if (!fs.existsSync(tablesListPath)) {
      return undefined;
    }
    const tables = fs
      .readFileSync(tablesListPath, "utf8")
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);

    for (let t = tables.length - 1; t >= 0; t--) {
      const buf = fs.readFileSync(path.join(rtDir, tables[t]));
      const parsed = parseFirstRefBlockForHead(buf);
      if (parsed === REFTABLE_UNKNOWN) {
        return undefined;
      }
      if (parsed !== undefined) {
        return parsed;
      }
    }
    return undefined;
  }, undefined);
}

function runGitReadOnly(
  cwd: string,
  args: readonly string[],
): string | undefined {
  return safeCall(() => {
    const out = execFileSync("git", args, {
      cwd,
      encoding: "utf8",
      timeout: 1000,
      stdio: ["ignore", "pipe", "ignore"],
    });
    return out.trim() || undefined;
  }, undefined);
}

/**
 * Resolves the active git branch (or detached@<sha8>) for cwd across regular repos,
 * linked worktrees (relative or absolute gitdir), nested subdirectories, and reftable
 * repositories without spawning git in the common case.
 */
export function resolveGitBranch(
  cwd: string,
  runGit: (
    repoDir: string,
    args: readonly string[],
  ) => string | undefined = runGitReadOnly,
): string | undefined {
  const start = asNonEmptyString(cwd);
  if (!start) {
    return undefined;
  }
  return safeCall(() => {
    let dir = path.resolve(start);
    for (let depth = 0; depth < MAX_GIT_TRAVERSAL_DEPTH; depth++) {
      const dotGit = path.join(dir, ".git");
      let gitDir: string | undefined;
      try {
        const stat = fs.statSync(dotGit);
        if (stat.isDirectory()) {
          gitDir = dotGit;
        } else if (stat.isFile()) {
          const pointer = fs.readFileSync(dotGit, "utf8");
          const match = /^gitdir:\s*(.+)$/im.exec(pointer);
          if (match?.[1]) {
            gitDir = path.resolve(dir, match[1].trim());
          }
        }
      } catch {
        // Walk up to parent directory.
      }

      if (gitDir) {
        const headText = fs
          .readFileSync(path.join(gitDir, "HEAD"), "utf8")
          .trim();
        if (headText.startsWith("ref:")) {
          const ref = headText.slice(4).trim();
          if (ref === "refs/heads/.invalid") {
            const fromReftable = readReftableHead(gitDir);
            if (fromReftable === null) {
              return undefined;
            }
            if (fromReftable && fromReftable !== ".invalid") {
              return fromReftable;
            }
            const sym = runGit(dir, [
              "symbolic-ref",
              "--quiet",
              "--short",
              "HEAD",
            ]);
            if (sym && sym !== ".invalid") {
              return sym;
            }
            const sha = runGit(dir, ["rev-parse", "--short=8", "HEAD"]);
            if (sha && /^[0-9a-f]{7,64}$/i.test(sha)) {
              return `detached@${sha.slice(0, 8)}`;
            }
            return undefined;
          }
          if (ref.startsWith("refs/heads/")) {
            return ref.slice("refs/heads/".length);
          }
          return ref || undefined;
        }
        if (/^[0-9a-f]{7,64}$/i.test(headText)) {
          return `detached@${headText.slice(0, 8)}`;
        }
        return undefined;
      }

      const parent = path.dirname(dir);
      if (parent === dir) {
        break;
      }
      dir = parent;
    }
    return undefined;
  }, undefined);
}

function summarizeToolArgs(args: unknown): string {
  if (!isRecord(args)) {
    return "";
  }
  for (const key of ["command", "cmd", "path", "file", "target", "url"]) {
    const val = args[key];
    if (typeof val === "string" && val.trim().length > 0) {
      return val.trim().replace(/\s+/g, " ").slice(0, 120);
    }
  }
  return safeCall(
    () => JSON.stringify(args).replace(/\s+/g, " ").slice(0, 100),
    "",
  );
}

function summarizeToolCallBlock(block: ContentBlockLike): string {
  const name = asNonEmptyString(block.name);
  if (!name) {
    return "";
  }
  const argSummary = summarizeToolArgs(block.arguments);
  return argSummary ? `${name}: ${argSummary}` : name;
}

function collectPersistedAbortedIds(
  entries: readonly SessionEntryLike[],
): Set<string> {
  const ids = new Set<string>();
  for (const entry of entries) {
    if (
      entry?.type === "custom" &&
      entry.customType === ABORTED_CUSTOM_TYPE &&
      isRecord(entry.data) &&
      entry.data.schemaVersion === CUSTOM_ENTRY_SCHEMA_VERSION &&
      Array.isArray(entry.data.abortedEntryIds)
    ) {
      for (const id of entry.data.abortedEntryIds) {
        if (typeof id === "string" && id.length > 0) {
          ids.add(id);
        }
      }
    }
  }
  return ids;
}

function findPrecedingUserEntryId(
  entries: readonly {
    id?: unknown;
    type?: unknown;
    message?: AgentMessageLike;
  }[],
  fromIdx: number,
): string | undefined {
  for (let i = fromIdx - 1; i >= 0; i--) {
    const entry = entries[i];
    if (!entry || entry.type === "custom" || entry.type === "context_edit") {
      continue;
    }
    if (entry.type === "compaction") {
      return undefined;
    }
    if (entry.type === "message" && entry.message) {
      return entry.message.role === "user"
        ? asNonEmptyString(entry.id) || undefined
        : undefined;
    }
  }
  return undefined;
}

function collectFollowingToolResultIds(
  entries: readonly {
    id?: unknown;
    type?: unknown;
    message?: AgentMessageLike;
  }[],
  fromIdx: number,
): string[] {
  const out: string[] = [];
  for (let i = fromIdx + 1; i < entries.length; i++) {
    const entry = entries[i];
    if (!entry || entry.type === "custom" || entry.type === "context_edit") {
      continue;
    }
    if (entry.type === "message" && entry.message?.role === "toolResult") {
      const id = asNonEmptyString(entry.id);
      if (id) {
        out.push(id);
      }
    } else {
      break;
    }
  }
  return out;
}

function isHarnessAbortToolResult(msg: AgentMessageLike | undefined): boolean {
  return (
    msg?.role === "toolResult" &&
    msg.isError === true &&
    ABORT_ERROR_RE.test(extractMessageText(msg))
  );
}

function collectAbortedTurnEntryIds(
  branch: readonly SessionEntryLike[],
  messageEntryId?: string,
  toolResultEntryIds?: readonly string[],
): string[] {
  const ids = new Set<string>();
  const addId = (id: unknown) => {
    const clean = asNonEmptyString(id);
    if (clean) {
      ids.add(clean);
    }
  };

  addId(messageEntryId);
  for (const id of toolResultEntryIds ?? []) {
    addId(id);
  }

  let anchorIdx = messageEntryId
    ? branch.findIndex((entry) => entry?.id === messageEntryId)
    : -1;

  if (anchorIdx >= 0) {
    for (const id of collectFollowingToolResultIds(branch, anchorIdx)) {
      addId(id);
    }
    addId(findPrecedingUserEntryId(branch, anchorIdx));
    return Array.from(ids).sort();
  }

  // Fallback for agent_settled({ aborted: true }) without messageEntryId:
  // never cross compaction boundaries and never mark completed toolUse turns aborted.
  const trailingToolResults: SessionEntryLike[] = [];
  let hasHarnessAbortTool = false;
  for (let i = branch.length - 1; i >= 0; i--) {
    const entry = branch[i];
    if (!entry || entry.type === "custom" || entry.type === "context_edit") {
      continue;
    }
    if (entry.type === "compaction") {
      break;
    }
    if (entry.type !== "message" || !entry.message) {
      continue;
    }
    const role = entry.message.role;
    if (role === "toolResult") {
      trailingToolResults.push(entry);
      if (isHarnessAbortToolResult(entry.message)) {
        hasHarnessAbortTool = true;
      }
      continue;
    }
    if (role === "assistant") {
      if (entry.message.stopReason === "aborted" || hasHarnessAbortTool) {
        addId(entry.id);
        for (const tr of trailingToolResults) {
          addId(tr.id);
        }
        addId(findPrecedingUserEntryId(branch, i));
      }
      break;
    }
    if (role === "user") {
      // Unanswered user prompt at the tip of the branch when aborted mid-stream.
      if (trailingToolResults.length === 0) {
        addId(entry.id);
      }
      break;
    }
    break;
  }

  return Array.from(ids).sort();
}

function applyContextEdits(rawEntries: readonly SessionEntryLike[]): {
  entries: ProjectedEntry[];
  rawIndexToProjectedIndex: Map<number, number>;
  latestCompactionIdx: number;
  latestRawCompactionIdx: number;
} {
  const contextEdits = new Map<string, SessionEntryLike>();
  for (const entry of rawEntries) {
    if (
      entry?.type === "context_edit" &&
      typeof entry.targetId === "string" &&
      entry.targetId.length > 0
    ) {
      contextEdits.set(entry.targetId, entry);
    }
  }

  const entries: ProjectedEntry[] = [];
  const rawIndexToProjectedIndex = new Map<number, number>();
  let latestCompactionIdx = -1;
  let latestRawCompactionIdx = -1;

  for (let i = 0; i < rawEntries.length; i++) {
    const entry = rawEntries[i];
    if (!isRecord(entry)) {
      continue;
    }
    const id = asNonEmptyString(entry.id) || `entry-${i}`;
    const type = asNonEmptyString(entry.type);
    if (!type || type === "context_edit") {
      continue;
    }

    const edit = contextEdits.get(id);
    if (edit && edit.replacement === null) {
      continue;
    }

    let message = entry.message;
    if (
      edit &&
      isRecord(edit.replacement) &&
      "content" in edit.replacement &&
      type === "message" &&
      isRecord(message)
    ) {
      const replacedContent = edit.replacement.content;
      const normalizedContent =
        (message.role === "assistant" || message.role === "toolResult") &&
        typeof replacedContent === "string"
          ? [{ type: "text", text: replacedContent }]
          : replacedContent;
      message = { ...message, content: normalizedContent };
    }

    const projectedIdx = entries.length;
    rawIndexToProjectedIndex.set(i, projectedIdx);
    entries.push({
      id,
      type,
      message,
      firstKeptEntryId: asNonEmptyString(entry.firstKeptEntryId) || undefined,
    });
    if (type === "compaction") {
      latestCompactionIdx = projectedIdx;
      latestRawCompactionIdx = i;
    }
  }

  return {
    entries,
    rawIndexToProjectedIndex,
    latestCompactionIdx,
    latestRawCompactionIdx,
  };
}

function inferAbortedEntryIds(
  entries: readonly ProjectedEntry[],
  persistedAborted: ReadonlySet<string>,
): Set<string> {
  const aborted = new Set<string>(persistedAborted);
  for (let i = 0; i < entries.length; i++) {
    const entry = entries[i];
    if (entry.type !== "message" || !entry.message) {
      continue;
    }
    const msg = entry.message;
    if (msg.role === "assistant" && msg.stopReason === "aborted") {
      aborted.add(entry.id);
      const prevUser = findPrecedingUserEntryId(entries, i);
      if (prevUser) {
        aborted.add(prevUser);
      }
      for (const id of collectFollowingToolResultIds(entries, i)) {
        aborted.add(id);
      }
    } else if (isHarnessAbortToolResult(msg)) {
      aborted.add(entry.id);
      for (let j = i - 1; j >= 0; j--) {
        const prev = entries[j];
        if (prev.type === "custom") {
          continue;
        }
        if (prev.type === "compaction") {
          break;
        }
        if (prev.type === "message" && prev.message?.role === "assistant") {
          aborted.add(prev.id);
          const prevUser = findPrecedingUserEntryId(entries, j);
          if (prevUser) {
            aborted.add(prevUser);
          }
          break;
        }
        if (prev.type === "message" && prev.message?.role !== "toolResult") {
          break;
        }
      }
    }
  }
  return aborted;
}

function resolveCompactedCutoff(
  rawEntries: readonly SessionEntryLike[],
  entries: readonly ProjectedEntry[],
  rawIndexToProjectedIndex: ReadonlyMap<number, number>,
  latestCompactionIdx: number,
  latestRawCompactionIdx: number,
): number {
  if (latestCompactionIdx < 0) {
    return 0;
  }
  const compaction = entries[latestCompactionIdx];
  const fk = compaction.firstKeptEntryId;
  if (!fk || fk === compaction.id) {
    return latestCompactionIdx;
  }
  const fkIdx = entries.findIndex(
    (entry, idx) => idx < latestCompactionIdx && entry.id === fk,
  );
  if (fkIdx >= 0) {
    return fkIdx;
  }
  const rawFkIdx = rawEntries.findIndex(
    (entry, idx) => idx < latestRawCompactionIdx && entry?.id === fk,
  );
  if (rawFkIdx >= 0) {
    for (let r = rawFkIdx; r < latestRawCompactionIdx; r++) {
      const mapped = rawIndexToProjectedIndex.get(r);
      if (mapped !== undefined && mapped < latestCompactionIdx) {
        return mapped;
      }
    }
  }
  return latestCompactionIdx;
}

function indexToolCallSummaries(
  entries: readonly ProjectedEntry[],
  abortedEntryIds: ReadonlySet<string>,
): Map<string, string> {
  const summaries = new Map<string, string>();
  for (const entry of entries) {
    if (
      abortedEntryIds.has(entry.id) ||
      entry.type !== "message" ||
      entry.message?.role !== "assistant" ||
      !Array.isArray(entry.message.content)
    ) {
      continue;
    }
    for (const block of entry.message.content) {
      if (
        isToolCallBlock(block) &&
        typeof block.id === "string" &&
        block.id.length > 0
      ) {
        const summary = summarizeToolCallBlock(block);
        if (summary) {
          summaries.set(block.id, summary);
        }
      }
    }
  }
  return summaries;
}

/**
 * Projects raw Pi 1.7.0 branch entries matching SessionManager last-write-wins
 * context_edit semantics, aborted-turn exclusion, compaction cutoff resolution,
 * and versioned custom UI prompt extraction.
 */
export function projectActiveBranch(
  rawEntries: readonly SessionEntryLike[],
): ProjectedBranch {
  const persistedAborted = collectPersistedAbortedIds(rawEntries);
  const rawUiPrompts: Array<{
    rawIdx: number;
    entryId: string;
    kind: string;
    title: string;
    toolSummary: string;
  }> = [];

  for (let i = 0; i < rawEntries.length; i++) {
    const entry = rawEntries[i];
    if (
      entry?.type === "custom" &&
      entry.customType === UI_PROMPT_CUSTOM_TYPE &&
      isRecord(entry.data) &&
      entry.data.schemaVersion === CUSTOM_ENTRY_SCHEMA_VERSION
    ) {
      const kind = asNonEmptyString(entry.data.kind);
      const title = asNonEmptyString(entry.data.title);
      const toolSummary = asNonEmptyString(entry.data.toolSummary);
      if (kind === "confirm" && (title || toolSummary)) {
        rawUiPrompts.push({
          rawIdx: i,
          entryId: asNonEmptyString(entry.id) || `ui-${i}`,
          kind,
          title,
          toolSummary,
        });
      }
    }
  }

  const {
    entries,
    rawIndexToProjectedIndex,
    latestCompactionIdx,
    latestRawCompactionIdx,
  } = applyContextEdits(rawEntries);
  const abortedEntryIds = inferAbortedEntryIds(entries, persistedAborted);
  const hasCompaction = latestCompactionIdx >= 0;
  const compactedCutoffIndex = resolveCompactedCutoff(
    rawEntries,
    entries,
    rawIndexToProjectedIndex,
    latestCompactionIdx,
    latestRawCompactionIdx,
  );
  const toolCallSummaryById = indexToolCallSummaries(entries, abortedEntryIds);

  const uiPrompts: UiPromptRecord[] = [];
  for (const prompt of rawUiPrompts) {
    if (abortedEntryIds.has(prompt.entryId)) {
      continue;
    }
    const projectedIdx = rawIndexToProjectedIndex.get(prompt.rawIdx);
    if (projectedIdx === undefined) {
      continue;
    }
    uiPrompts.push({
      entryId: prompt.entryId,
      kind: prompt.kind,
      title: prompt.title,
      toolSummary: prompt.toolSummary,
      compacted: hasCompaction && projectedIdx < compactedCutoffIndex,
    });
  }

  return {
    entries,
    compactedCutoffIndex,
    hasCompaction,
    abortedEntryIds,
    uiPrompts,
    toolCallSummaryById,
  };
}

/** Strips fenced markdown code blocks (``` or ~~~), including unclosed trailing fences. */
export function stripFencedCodeBlocks(text: string): string {
  return text
    .replace(/```[\s\S]*?```/g, "\n")
    .replace(/~~~[\s\S]*?~~~/g, "\n")
    .replace(/(?:```|~~~)[\s\S]*$/g, "\n");
}

// Splits input using a sticky (/y) delimiter outside inline backticks without slicing per char.
function splitOutsideBackticks(
  input: string,
  stickyDelimiter: RegExp,
  keepFirstChar = false,
): string[] {
  const parts: string[] = [];
  let inCode = false;
  let start = 0;
  for (let i = 0; i < input.length; i++) {
    if (input[i] === "`") {
      inCode = !inCode;
      continue;
    }
    if (inCode) {
      continue;
    }
    stickyDelimiter.lastIndex = i;
    const match = stickyDelimiter.exec(input);
    if (match) {
      parts.push(input.slice(start, keepFirstChar ? i + 1 : i));
      i += Math.max(1, match[0].length) - 1;
      start = i + 1;
    }
  }
  parts.push(input.slice(start));
  return parts;
}

function splitLineIntoSentences(line: string): string[] {
  const sentences: string[] = [];
  for (const chunk of splitOutsideBackticks(line, SENTENCE_DELIM_RE, true)) {
    const trimmed = chunk.trim();
    if (!trimmed) {
      continue;
    }
    if (
      sentences.length > 0 &&
      /\b(?:e\.g|i\.e|etc|vs|mr|ms|dr)\.$/i.test(
        sentences[sentences.length - 1],
      )
    ) {
      sentences[sentences.length - 1] =
        `${sentences[sentences.length - 1]} ${trimmed}`;
    } else {
      sentences.push(trimmed);
    }
  }
  return sentences;
}

function splitSentenceIntoClauses(sentence: string): string[] {
  const rawClauses: string[] = [];
  for (const semi of splitOutsideBackticks(sentence, SEMI_DELIM_RE)) {
    for (const coded of splitOutsideBackticks(
      semi,
      CODED_RULE_COMMA_DELIM_RE,
    )) {
      const andParts = splitOutsideBackticks(coded, COMMA_AND_DELIM_RE);
      // Only split ", and " when each part is a full directive clause (not an Oxford-comma list).
      const shouldSplitAnd =
        andParts.length > 1 &&
        andParts.every((part) => part.trim().split(/\s+/).length >= 3) &&
        andParts
          .slice(1)
          .every((part) => CLAUSE_START_CUE_RE.test(part.trim()));
      const pieces = shouldSplitAnd ? andParts : [coded];
      for (const piece of pieces) {
        const normalized = piece
          .replace(/^[-*•]\s+/, "")
          .replace(CONVERSATIONAL_PREFIX_RE, "")
          .replace(/\s+/g, " ")
          .trim()
          .replace(/[.;]+$/, "");
        if (normalized.length >= 6) {
          rawClauses.push(normalized);
        }
      }
    }
  }
  return rawClauses;
}

/** Splits user text into normalized directive clauses outside fenced and inline code. */
export function splitDirectiveClauses(text: string): string[] {
  const cleaned = stripFencedCodeBlocks(text);
  const clauses: string[] = [];
  for (const rawLine of cleaned.split(/\r?\n+/)) {
    const line = rawLine.trim();
    if (!line) {
      continue;
    }
    for (const sentence of splitLineIntoSentences(line)) {
      clauses.push(...splitSentenceIntoClauses(sentence));
    }
  }
  return clauses;
}

type TopicSignature = {
  codedIds: Set<string>;
  acronyms: Set<string>;
  tokens: Set<string>;
};

function extractTopicSignature(text: string): TopicSignature {
  const codedIds = new Set<string>();
  for (const id of text.match(CODED_RULE_ID_RE) ?? []) {
    codedIds.add(id.toLowerCase());
  }

  const acronyms = new Set<string>();
  const acronymMatches = text.match(
    /\b(?:[A-Z]{2,6}\d*|[A-Z]\d+|v\d+(?:\.\d+)*)\b/g,
  );
  for (const id of acronymMatches ?? []) {
    const lower = id.toLowerCase();
    if (!STOPWORDS.has(lower)) {
      acronyms.add(lower);
    }
  }

  const tokens = new Set<string>();
  const rawWords = text
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, " ")
    .split(/\s+/);
  for (const word of rawWords) {
    if (word.length >= 3 && !STOPWORDS.has(word)) {
      tokens.add(word);
    }
  }

  return { codedIds, acronyms, tokens };
}

const DOUBLED_CONSONANT_RE = /([bdgmnprt])\1$/;

function normalizeTermStem(term: string): string {
  if (term.length >= 6 && term.endsWith("ing")) {
    const base = term.slice(0, -3);
    if (base.length >= 4 && DOUBLED_CONSONANT_RE.test(base)) {
      return base.slice(0, -1);
    }
    return base.length >= 4 && base.endsWith("e") ? base.slice(0, -1) : base;
  }
  if (term.length >= 5 && term.endsWith("ed")) {
    const base = term.slice(0, -2);
    if (base.length >= 4 && DOUBLED_CONSONANT_RE.test(base)) {
      return base.slice(0, -1);
    }
    return base.length >= 4 && base.endsWith("e") ? base.slice(0, -1) : base;
  }
  if (term.length >= 4 && term.endsWith("e")) {
    return term.slice(0, -1);
  }
  return term;
}

function matchesSupersessionTarget(
  itemText: string,
  targetText: string,
): boolean {
  const item = extractTopicSignature(itemText);
  const target = extractTopicSignature(targetText);
  if (
    target.codedIds.size === 0 &&
    target.acronyms.size === 0 &&
    target.tokens.size === 0
  ) {
    return false;
  }

  for (const id of target.codedIds) {
    if (item.codedIds.has(id) || item.tokens.has(id)) {
      return true;
    }
  }

  const targetTerms = new Set([...target.tokens, ...target.acronyms]);
  const itemStems = new Set(
    [...item.tokens, ...item.acronyms].map(normalizeTermStem),
  );
  const targetStems = new Set([...targetTerms].map(normalizeTermStem));
  let overlap = 0;
  for (const stem of targetStems) {
    if (itemStems.has(stem)) {
      overlap += 1;
    }
  }

  if (targetStems.size === 1 && target.codedIds.size === 0) {
    const onlyRaw = Array.from(targetTerms)[0];
    return (
      (onlyRaw.length >= 4 || target.acronyms.has(onlyRaw)) && overlap === 1
    );
  }
  return overlap >= 2 && overlap * 4 >= targetStems.size * 3;
}

type ParsedSupersession = {
  target: string;
  replacement: string;
  liftsProhibition: boolean;
  prohibitionTail?: string;
};

function stripWithdrawalFraming(text: string): string {
  return text
    .replace(WITHDRAWAL_TARGET_STRIP_RE, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function splitTrailingProhibition(
  text: string,
): { rule: string; prohibition: string } | null {
  CLAUSE_SPLIT_DELIM_RE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = CLAUSE_SPLIT_DELIM_RE.exec(text)) !== null) {
    const rule = text.slice(0, match.index).trim();
    const prohibition = text.slice(match.index + match[0].length).trim();
    if (
      rule.length >= 5 &&
      !PROHIBITION_RE.test(rule) &&
      PROHIBITION_RE.test(prohibition)
    ) {
      return { rule, prohibition };
    }
  }
  return null;
}

function getLocalClausePrefix(clause: string, matchIndex: number): string {
  const prefix = clause
    .slice(0, matchIndex)
    .replace(PARENTHETICAL_PREFIX_RE, "$1 ");
  const lastBreak = Math.max(prefix.lastIndexOf(","), prefix.lastIndexOf(";"));
  return lastBreak >= 0 ? prefix.slice(lastBreak + 1) : prefix;
}

function splitLeadingProhibition(
  clause: string,
  effectiveIdx: number,
): { leading: string; rest: string } | null {
  if (effectiveIdx <= 0) {
    return null;
  }
  const rawPrefix = clause.slice(0, effectiveIdx);
  const lastBreak = Math.max(
    rawPrefix.lastIndexOf(","),
    rawPrefix.lastIndexOf(";"),
  );
  const afterBreakStart = lastBreak >= 0 ? lastBreak + 1 : 0;
  const afterBreak = rawPrefix.slice(afterBreakStart);
  let lastConj: { index: number; end: number } | null = null;
  const conjRe = /\b(?:and|but|so|yet)\s+/gi;
  let m: RegExpExecArray | null;
  while ((m = conjRe.exec(afterBreak)) !== null) {
    lastConj = {
      index: afterBreakStart + m.index,
      end: afterBreakStart + m.index + m[0].length,
    };
  }
  let leadingEnd: number;
  let restStart: number;
  if (lastConj) {
    const between = rawPrefix.slice(afterBreakStart, lastConj.index).trim();
    if (between.length === 0 && lastBreak >= 0) {
      leadingEnd = lastBreak;
      restStart = lastConj.end;
    } else if (PROHIBITION_RE.test(between)) {
      leadingEnd = lastConj.index;
      restStart = lastConj.end;
    } else if (lastBreak >= 0) {
      leadingEnd = lastBreak;
      restStart = afterBreakStart;
    } else {
      return null;
    }
  } else if (lastBreak >= 0) {
    leadingEnd = lastBreak;
    restStart = afterBreakStart;
  } else {
    return null;
  }
  const leading = clause
    .slice(0, leadingEnd)
    .replace(/[,;\s]+$/, "")
    .trim();
  const rest = clause.slice(restStart).trim();
  const betweenRest = clause.slice(restStart, effectiveIdx);
  if (
    leading.length < 5 ||
    rest.length < 5 ||
    !PROHIBITION_RE.test(leading) ||
    PROHIBITION_RE.test(betweenRest)
  ) {
    return null;
  }
  return { leading, rest };
}

function parseSupersession(clause: string): ParsedSupersession | null {
  const liftMatch = PROHIBITION_LIFT_RE.exec(clause);
  let liftsProhibition = Boolean(liftMatch);
  const supMatch = SUPERSESSION_RE.exec(clause);
  if (!liftsProhibition && !supMatch) {
    return null;
  }

  const explicitOp =
    REPLACE_WITH_RE.exec(clause) ??
    SWITCH_FROM_RE.exec(clause) ??
    LEADING_INSTEAD_OF_RE.exec(clause) ??
    DROP_AND_RE.exec(clause);
  if (
    liftMatch &&
    NEGATION_BEFORE_MATCH_RE.test(getLocalClausePrefix(clause, liftMatch.index))
  ) {
    liftsProhibition = false;
    if (!explicitOp) {
      return null;
    }
  }

  const rawTrailingInsteadMatch = TRAILING_INSTEAD_OF_RE.exec(clause);
  const effectiveIdx = liftsProhibition
    ? liftMatch!.index
    : (explicitOp?.index ??
      (rawTrailingInsteadMatch && supMatch?.index === 0
        ? Math.max(0, clause.search(/\binstead\s+of\b/i))
        : (supMatch?.index ?? 0)));
  const localPrefix = getLocalClausePrefix(clause, effectiveIdx);
  if (NEGATION_BEFORE_MATCH_RE.test(localPrefix)) {
    return null;
  }

  const leadingProh = splitLeadingProhibition(clause, effectiveIdx);
  const workClause = leadingProh ? leadingProh.rest : clause;
  if (leadingProh && !SUPERSESSION_RE.test(workClause)) {
    return null;
  }
  const withTail = (parsed: ParsedSupersession): ParsedSupersession =>
    leadingProh ? { ...parsed, prohibitionTail: leadingProh.leading } : parsed;

  const trailingInsteadMatch = TRAILING_INSTEAD_OF_RE.exec(workClause);
  if (
    trailingInsteadMatch &&
    !liftsProhibition &&
    (PROHIBITION_RE.test(trailingInsteadMatch[1]) ||
      TRAILING_INSTEAD_NEGATION_RE.test(trailingInsteadMatch[1]))
  ) {
    return null;
  }

  const explicitWithdrawal = EXPLICIT_RULE_WITHDRAWAL_RE.test(workClause);
  const prohPrefix = leadingProh
    ? ""
    : localPrefix.replace(/^.*\b(?:and|but|so|yet)\s+/i, "");
  if (
    !liftsProhibition &&
    !explicitWithdrawal &&
    PROHIBITION_RE.test(prohPrefix)
  ) {
    return null;
  }

  const replaceMatch = REPLACE_WITH_RE.exec(workClause);
  if (replaceMatch) {
    return withTail({
      target: replaceMatch[1].trim(),
      replacement: `use ${replaceMatch[2].trim()}`,
      liftsProhibition,
    });
  }

  const switchFromMatch = SWITCH_FROM_RE.exec(workClause);
  if (switchFromMatch) {
    return withTail({
      target: switchFromMatch[1].trim(),
      replacement: `use ${switchFromMatch[2].trim()}`,
      liftsProhibition,
    });
  }

  const leadingInsteadMatch = LEADING_INSTEAD_OF_RE.exec(workClause);
  if (leadingInsteadMatch) {
    return withTail({
      target: leadingInsteadMatch[1].trim(),
      replacement: leadingInsteadMatch[2].trim(),
      liftsProhibition,
    });
  }

  if (trailingInsteadMatch) {
    return withTail({
      target: trailingInsteadMatch[2].trim(),
      replacement: trailingInsteadMatch[1].trim(),
      liftsProhibition,
    });
  }

  const dropAndMatch = DROP_AND_RE.exec(workClause);
  if (dropAndMatch) {
    return withTail({
      target: dropAndMatch[1].trim(),
      replacement: dropAndMatch[2].trim(),
      liftsProhibition,
    });
  }

  const colonIdx = workClause.search(/:\s+/);
  const supIdx = workClause.search(SUPERSESSION_RE);
  if (colonIdx > supIdx && supIdx >= 0) {
    const rawTarget = workClause.slice(0, colonIdx).trim();
    return withTail({
      target: liftsProhibition
        ? stripProhibitionLiftBoilerplate(rawTarget)
        : rawTarget,
      replacement: workClause.slice(colonIdx + 1).trim(),
      liftsProhibition,
    });
  }

  if (!liftsProhibition && PROHIBITION_RE.test(workClause)) {
    const split = splitTrailingProhibition(workClause);
    if (split) {
      return withTail({
        target: stripWithdrawalFraming(split.rule),
        replacement: split.prohibition,
        liftsProhibition,
      });
    }
    return null;
  }

  if (liftsProhibition) {
    const liftPrefix = leadingProh ? "" : clause.slice(0, effectiveIdx);
    const lastBreak = Math.max(
      liftPrefix.lastIndexOf(","),
      liftPrefix.lastIndexOf(";"),
    );
    const trailing =
      lastBreak >= 0 ? workClause.slice(lastBreak + 1).trim() : workClause;
    const stripped = stripProhibitionLiftBoilerplate(trailing);
    const liftSplit = PROHIBITION_RE.test(stripped)
      ? splitTrailingProhibition(stripped)
      : null;
    if (PROHIBITION_RE.test(stripped) && !liftSplit) {
      return null;
    }
    return withTail({
      target: liftSplit ? liftSplit.rule : stripped,
      replacement: liftSplit ? liftSplit.prohibition : "",
      liftsProhibition: true,
    });
  }

  const target = stripWithdrawalFraming(workClause);
  if (PROHIBITION_RE.test(target)) {
    return null;
  }
  return withTail({
    target,
    replacement: "",
    liftsProhibition,
  });
}

function stripProhibitionLiftBoilerplate(text: string): string {
  return text
    .replace(PROHIBITION_LIFT_BOILERPLATE_RE, " ")
    .replace(/\s+/g, " ")
    .trim();
}

function extractRole(
  clause: string,
  requireExplicitFraming = false,
): string | null {
  for (let i = 0; i < ROLE_PATTERNS.length; i++) {
    const match = ROLE_PATTERNS[i].exec(clause);
    if (!match?.[1]) {
      continue;
    }
    const rawCandidate = match[1].replace(/^(?:a|an|the)\s+/i, "");
    const connectors = [...rawCandidate.matchAll(ROLE_TRAILING_CONNECTOR_RE)];
    let trimAt = rawCandidate.length;
    for (let j = 0; j < connectors.length; j++) {
      const start = connectors[j].index;
      const tailStart = start + connectors[j][0].length;
      const nextStart =
        j + 1 < connectors.length
          ? connectors[j + 1].index
          : rawCandidate.length;
      const segment = rawCandidate.slice(start, nextStart);
      const segTail = rawCandidate.slice(tailStart, nextStart);
      if (
        PROHIBITION_RE.test(segment) ||
        RULE_DIRECTIVE_RE.test(segTail) ||
        hasPendingApprovalGate(segTail, null)
      ) {
        trimAt = start;
        break;
      }
    }
    const candidate = rawCandidate
      .slice(0, trimAt)
      .replace(/\s+(?:in|on)\s+\/\S+.*$/i, "")
      .replace(/\s+role$/i, "")
      .trim();
    if (
      candidate.length < 3 ||
      candidate.length > 60 ||
      NON_ROLE_TARGET_RE.test(candidate)
    ) {
      continue;
    }
    if (
      requireExplicitFraming &&
      i === 2 &&
      !EXPLICIT_ROLE_NOUN_RE.test(candidate)
    ) {
      continue;
    }
    return candidate;
  }
  return null;
}

function extractTargetBranch(clause: string): string | null {
  if (PROHIBITION_RE.test(clause)) {
    return null;
  }
  let found: string | null = null;
  for (const re of TARGET_BRANCH_PATTERNS) {
    const match = re.exec(clause);
    if (match?.[1]) {
      const candidate = match[1].replace(/[.,;:)]+$/, "");
      if (candidate && !candidate.startsWith("-")) {
        found = candidate;
      }
    }
  }
  return found;
}

function pushUnique(list: string[], item: string): void {
  const clean = item
    .replace(/\s+/g, " ")
    .trim()
    .replace(/[.;]+$/, "");
  if (clean.length < 5) {
    return;
  }
  const key = clean.toLowerCase();
  if (!list.some((existing) => existing.toLowerCase() === key)) {
    list.push(clean);
  }
}

function cleanProhibitionText(clause: string): string {
  return clause
    .replace(/^(?:(?:active|second|new)\s+)?prohibition\s*:\s*/i, "")
    .replace(/^correction\s+and\s+role\s+change\s*:\s*/i, "")
    .trim();
}

function cleanRuleText(clause: string): string {
  return clause
    .replace(
      /^(?:correction|update|initial\s+(?:formatting\s+)?(?:rule|instruction|target|plan|policy|timeout)|new\s+rule)\s*:\s*/i,
      "",
    )
    .trim();
}

function parseDecisionStatus(clause: string): DecisionStatus {
  if (
    PENDING_DECISION_RE.test(clause) &&
    /\b(?:unless|if|until)\b/i.test(clause)
  ) {
    return "pending";
  }
  if (DENIED_DECISION_RE.test(clause)) {
    return "denied";
  }
  if (PENDING_DECISION_RE.test(clause) || PROHIBITION_RE.test(clause)) {
    return "pending";
  }
  if (AFFIRMATIVE_APPROVED_RE.test(clause)) {
    return "approved";
  }
  return "pending";
}

function computeVerbatimSalience(
  clause: string,
  idx: number,
  total: number,
): number {
  let score = 4.0 + (idx / Math.max(1, total)) * 2.0;
  if (/\d/.test(clause)) {
    score += 1.0;
  }
  if (
    /\b(?:must|always|only|strictly|keep|use|prefer|every|all)\b/i.test(clause)
  ) {
    score += 1.5;
  }
  return score;
}

function upsertDecisionRecord(
  decisionMap: Map<string, DecisionRecord>,
  key: string,
  label: string,
  status: DecisionStatus,
  authoritative: boolean,
  preserveLabelOnSameStatus = false,
): void {
  const prev = decisionMap.get(key);
  const trimmed = label
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, DEFAULT_MAX_ITEM_CHARS);
  if (!prev) {
    decisionMap.set(key, { key, label: trimmed, status });
    return;
  }
  if (authoritative) {
    const statusChanged = prev.status !== status;
    prev.status = status;
    if (
      (!preserveLabelOnSameStatus || statusChanged) &&
      trimmed.length > prev.label.length
    ) {
      prev.label = trimmed;
    }
  }
}

function mentionsRole(text: string, roleLower: string): boolean {
  const parsed = extractRole(text);
  return (
    parsed?.toLowerCase() === roleLower ||
    text.toLowerCase().includes(roleLower)
  );
}

function applyRoleChange(ledger: BranchLedger, nextRole: string): boolean {
  const prevRole = ledger.role;
  if (prevRole === nextRole) {
    return false;
  }
  ledger.role = nextRole;
  if (prevRole && prevRole.toLowerCase() !== nextRole.toLowerCase()) {
    const prevLower = prevRole.toLowerCase();
    ledger.rules = ledger.rules.filter(
      (item) => !mentionsRole(item, prevLower),
    );
    ledger.verbatimDirectives = ledger.verbatimDirectives.filter(
      (item) => !mentionsRole(item.text, prevLower),
    );
  }
  return true;
}

function applySupersessionToLedger(
  ledger: BranchLedger,
  sup: ParsedSupersession,
  isPhase2: boolean,
): boolean {
  const prevRulesLen = ledger.rules.length;
  const prevVerbatimLen = ledger.verbatimDirectives.length;
  const prevProhLen = ledger.prohibitions.length;

  ledger.rules = ledger.rules.filter(
    (item) => !matchesSupersessionTarget(item, sup.target),
  );
  ledger.verbatimDirectives = ledger.verbatimDirectives.filter(
    (item) => !matchesSupersessionTarget(item.text, sup.target),
  );

  // Prohibitions can only be removed by an explicit prohibition lift or a matching coded rule ID.
  const targetSig = extractTopicSignature(sup.target);
  ledger.prohibitions = ledger.prohibitions.filter((item) => {
    if (sup.liftsProhibition && matchesSupersessionTarget(item, sup.target)) {
      return false;
    }
    if (targetSig.codedIds.size > 0) {
      const itemSig = extractTopicSignature(item);
      for (const id of targetSig.codedIds) {
        if (itemSig.codedIds.has(id)) {
          return false;
        }
      }
    }
    return true;
  });

  const prunedAny =
    ledger.rules.length !== prevRulesLen ||
    ledger.verbatimDirectives.length !== prevVerbatimLen ||
    ledger.prohibitions.length !== prevProhLen;

  if (
    sup.prohibitionTail &&
    (!isPhase2 || prunedAny || EXPLICIT_CODED_RULE_RE.test(sup.prohibitionTail))
  ) {
    pushUnique(ledger.prohibitions, cleanProhibitionText(sup.prohibitionTail));
  }

  if (
    sup.replacement &&
    (!isPhase2 || prunedAny || EXPLICIT_CODED_RULE_RE.test(sup.replacement))
  ) {
    const repSig = extractTopicSignature(sup.replacement);
    let leaksWithdrawn = false;
    for (const id of targetSig.codedIds) {
      if (repSig.codedIds.has(id)) {
        leaksWithdrawn = true;
        break;
      }
    }
    if (!leaksWithdrawn) {
      const cleaned = PROHIBITION_RE.test(sup.replacement)
        ? cleanProhibitionText(sup.replacement)
        : cleanRuleText(sup.replacement);
      const split = PROHIBITION_RE.test(cleaned)
        ? splitTrailingProhibition(cleaned)
        : null;
      if (split) {
        pushUnique(ledger.rules, cleanRuleText(split.rule));
        pushUnique(
          ledger.prohibitions,
          cleanProhibitionText(split.prohibition),
        );
      } else if (PROHIBITION_RE.test(cleaned)) {
        pushUnique(ledger.prohibitions, cleaned);
      } else {
        pushUnique(ledger.rules, cleaned);
      }
    }
  }

  return prunedAny;
}

function recordDeniedToolGate(
  msg: AgentMessageLike,
  projected: ProjectedBranch,
  decisionMap: Map<string, DecisionRecord>,
  isCompactedPhase: boolean,
): void {
  if (msg.isError !== true) {
    return;
  }
  const errText = extractMessageText(msg).trim();
  if (
    !errText ||
    !DENIED_TOOL_ERROR_RE.test(errText) ||
    ABORT_ERROR_RE.test(errText)
  ) {
    return;
  }
  const toolCallId = asNonEmptyString(msg.toolCallId);
  const toolSummary =
    (toolCallId ? projected.toolCallSummaryById.get(toolCallId) : undefined) ||
    asNonEmptyString(msg.toolName) ||
    "tool action";
  const key = `gate:${toolSummary.toLowerCase()}`;
  if (isCompactedPhase || decisionMap.has(key)) {
    upsertDecisionRecord(
      decisionMap,
      key,
      `${toolSummary} (blocked/denied)`,
      "denied",
      true,
      !isCompactedPhase,
    );
    return;
  }
  // Reconcile post-compaction denials only against compacted pending prompts,
  // updating the prompt's canonical key to avoid duplicate entries.
  const deniedLower = toolSummary.toLowerCase();
  const matchingPrompt = projected.uiPrompts.find((p) => {
    if (!p.compacted || p.toolSummary.length === 0) {
      return false;
    }
    const promptLower = p.toolSummary.toLowerCase();
    if (deniedLower === promptLower) {
      return true;
    }
    if (!promptLower.includes(":") || !deniedLower.startsWith(promptLower)) {
      return false;
    }
    const nextChar = deniedLower[promptLower.length];
    return nextChar === undefined || /\s/.test(nextChar);
  });
  if (matchingPrompt) {
    const canonicalKey = `gate:${(matchingPrompt.toolSummary || matchingPrompt.title).toLowerCase()}`;
    upsertDecisionRecord(
      decisionMap,
      canonicalKey,
      `${toolSummary} (blocked/denied)`,
      "denied",
      true,
      !isCompactedPhase,
    );
  }
}

function hasPendingApprovalGate(
  clause: string,
  decisionStatus: DecisionStatus | null,
): boolean {
  return (
    (decisionStatus !== null && decisionStatus !== "approved") ||
    NATURAL_APPROVAL_GATE_RE.test(clause) ||
    (DENIED_DECISION_RE.test(clause) && APPROVAL_CONTEXT_RE.test(clause))
  );
}

function supersessionMatchesLedger(
  ledger: BranchLedger,
  sup: ParsedSupersession,
): boolean {
  const targetSig = extractTopicSignature(sup.target);
  const matchesRule = ledger.rules.some((r) =>
    matchesSupersessionTarget(r, sup.target),
  );
  const matchesVerbatim = ledger.verbatimDirectives.some((v) =>
    matchesSupersessionTarget(v.text, sup.target),
  );
  const matchesProh = ledger.prohibitions.some((p) => {
    if (sup.liftsProhibition && matchesSupersessionTarget(p, sup.target)) {
      return true;
    }
    const pSig = extractTopicSignature(p);
    for (const id of targetSig.codedIds) {
      if (pSig.codedIds.has(id)) {
        return true;
      }
    }
    return false;
  });
  return matchesRule || matchesVerbatim || matchesProh;
}

function normalizeGateStem(term: string): string {
  const stem = normalizeTermStem(term);
  if (stem.length >= 5 && stem.endsWith("ies")) {
    return `${stem.slice(0, -3)}y`;
  }
  if (stem.length >= 5 && stem.endsWith("es")) {
    return stem.slice(0, -2);
  }
  if (stem.length >= 4 && stem.endsWith("s") && !stem.endsWith("ss")) {
    return stem.slice(0, -1);
  }
  return stem;
}

const GATE_CUE_STEMS = new Set(
  (
    "before after always never wait waiting approval approve approved " +
    "do not don t must mustn cannot can please strictly avoid refrain " +
    "from should shall no"
  )
    .split(" ")
    .map(normalizeGateStem),
);
const GATE_MODIFIER_PREPOSITIONS = new Set([
  "for",
  "to",
  "of",
  "in",
  "on",
  "at",
  "with",
  "by",
  "from",
]);
const GENERIC_GATE_OVERLAP_STEMS = new Set(
  (
    "before after always never wait waiting approval approve approved " +
    "running run check checks update updating merge merging deploy deploying " +
    "touch touching edit editing modify modifying delete deleting " +
    "remove removing write writing read reading create creating push pushing " +
    "commit committing drop dropping"
  )
    .split(" ")
    .map(normalizeGateStem),
);
const GENERIC_GATE_ACRONYMS = new Set([
  "api",
  "ci",
  "pr",
  "http",
  "sql",
  "ui",
  "db",
  "id",
]);

function normalizeStemWords(text: string): string[] {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9._-]+/g, " ")
    .trim()
    .split(/\s+/)
    .filter((w) => w && w !== "the" && w !== "a" && w !== "an")
    .map(normalizeGateStem);
}

function clauseTouchesDirective(clause: string, itemText: string): boolean {
  const clauseSig = extractTopicSignature(clause);
  const itemSig = extractTopicSignature(itemText);
  for (const id of itemSig.codedIds) {
    if (clauseSig.codedIds.has(id) || clauseSig.tokens.has(id)) {
      return true;
    }
  }
  const clauseStems = new Set(
    [...clauseSig.tokens, ...clauseSig.acronyms].map(normalizeGateStem),
  );
  const itemStems = new Set(
    [...itemSig.tokens, ...itemSig.acronyms].map(normalizeGateStem),
  );
  for (const stem of itemStems) {
    if (
      clauseStems.has(stem) &&
      !GENERIC_GATE_OVERLAP_STEMS.has(stem) &&
      !GENERIC_GATE_ACRONYMS.has(stem)
    ) {
      return true;
    }
  }
  const coreWords = normalizeStemWords(itemText).filter(
    (stem) => !GATE_CUE_STEMS.has(stem),
  );
  if (coreWords.length >= 2) {
    const clauseWords = normalizeStemWords(clause);
    if (coreWords.length === 2) {
      const [verb, target] = coreWords;
      for (let i = 0; i < clauseWords.length; i++) {
        if (clauseWords[i] !== verb) {
          continue;
        }
        if (clauseWords[i + 1] === target) {
          return true;
        }
        if (
          i + 2 < clauseWords.length &&
          !GATE_MODIFIER_PREPOSITIONS.has(clauseWords[i + 1]) &&
          clauseWords[i + 2] === target
        ) {
          return true;
        }
      }
    } else {
      const clauseSeq = ` ${clauseWords.join(" ")} `;
      if (clauseSeq.includes(` ${coreWords.join(" ")} `)) {
        return true;
      }
    }
  }
  return false;
}

function ledgerMatchesClause(ledger: BranchLedger, clause: string): boolean {
  return (
    ledger.rules.some((r) => clauseTouchesDirective(clause, r)) ||
    ledger.verbatimDirectives.some((v) =>
      clauseTouchesDirective(clause, v.text),
    ) ||
    ledger.prohibitions.some((p) => clauseTouchesDirective(clause, p))
  );
}

function recordPendingGateIfNew(
  clause: string,
  decisionMatch: RegExpExecArray | null,
  decisionMap: Map<string, DecisionRecord>,
): void {
  const key = decisionMatch?.[1]
    ? `decision:${decisionMatch[1].toUpperCase()}`
    : `gate:${clause.toLowerCase().slice(0, 48)}`;
  if (!decisionMap.has(key)) {
    upsertDecisionRecord(decisionMap, key, clause, "pending", false);
  }
}

function phase2TurnHasExplicitOverride(
  clauses: readonly string[],
  ledger: BranchLedger,
  decisionMap: ReadonlyMap<string, DecisionRecord>,
): boolean {
  for (const clause of clauses) {
    if (clause.endsWith("?") || META_CLAUSE_RE.test(clause)) {
      continue;
    }
    const role = extractRole(clause, true);
    if (role && ledger.role !== role) {
      return true;
    }
    const dm = DECISION_ID_RE.exec(clause);
    const decisionStatus = dm?.[1] ? parseDecisionStatus(clause) : null;
    if (dm?.[1] && decisionStatus !== null) {
      const prev = decisionMap.get(`decision:${dm[1].toUpperCase()}`);
      if (prev && prev.status !== decisionStatus) {
        return true;
      }
    }
    const sup = parseSupersession(clause);
    if (
      sup &&
      !hasPendingApprovalGate(clause, decisionStatus) &&
      supersessionMatchesLedger(ledger, sup)
    ) {
      return true;
    }
  }
  return false;
}

function processUserClause(
  clause: string,
  entryIdx: number,
  totalEntries: number,
  isCompactedPhase: boolean,
  turnOverrideActive: boolean,
  ledger: BranchLedger,
  decisionMap: Map<string, DecisionRecord>,
  nextVerbatimIdx: () => number,
): void {
  if (clause.endsWith("?") || META_CLAUSE_RE.test(clause)) {
    return;
  }

  const parsedBranch = extractTargetBranch(clause);
  if (
    parsedBranch &&
    (isCompactedPhase ||
      (ledger.targetBranch && ledger.targetBranch !== parsedBranch))
  ) {
    ledger.targetBranch = parsedBranch;
  }

  const parsedRole = extractRole(clause, !isCompactedPhase);
  if (parsedRole && (isCompactedPhase || ledger.role !== parsedRole)) {
    applyRoleChange(ledger, parsedRole);
  }

  const decisionMatch = DECISION_ID_RE.exec(clause);
  const decisionStatus = decisionMatch?.[1]
    ? parseDecisionStatus(clause)
    : null;
  if (decisionMatch?.[1] && decisionStatus !== null) {
    const key = `decision:${decisionMatch[1].toUpperCase()}`;
    if (isCompactedPhase || decisionMap.has(key)) {
      upsertDecisionRecord(
        decisionMap,
        key,
        clause,
        decisionStatus,
        true,
        !isCompactedPhase,
      );
    }
  }

  const approvalGated = hasPendingApprovalGate(clause, decisionStatus);
  const sup = parseSupersession(clause);
  if (sup) {
    if (approvalGated) {
      if (isCompactedPhase || supersessionMatchesLedger(ledger, sup)) {
        recordPendingGateIfNew(clause, decisionMatch, decisionMap);
      }
      return;
    }
    applySupersessionToLedger(ledger, sup, !isCompactedPhase);
    return;
  }

  if (PROHIBITION_RE.test(clause)) {
    const cleaned = cleanProhibitionText(clause);
    if (
      approvalGated &&
      (isCompactedPhase || ledgerMatchesClause(ledger, clause))
    ) {
      recordPendingGateIfNew(clause, decisionMatch, decisionMap);
    }
    const isPureRoleDeclaration =
      parsedRole !== null &&
      !EXPLICIT_CODED_RULE_RE.test(cleaned) &&
      !PROHIBITION_RE.test(cleaned.replace(parsedRole, ""));
    if (isPureRoleDeclaration) {
      return;
    }
    const allowPost =
      turnOverrideActive ||
      EXPLICIT_CODED_RULE_RE.test(cleaned) ||
      EXPLICIT_PROHIBITION_PREFIX_RE.test(clause);
    if (isCompactedPhase || allowPost) {
      pushUnique(ledger.prohibitions, cleaned);
    }
    return;
  }

  if (approvalGated) {
    if (isCompactedPhase || ledgerMatchesClause(ledger, clause)) {
      recordPendingGateIfNew(clause, decisionMatch, decisionMap);
    }
    return;
  }

  if (RULE_DIRECTIVE_RE.test(clause)) {
    const cleaned = cleanRuleText(clause);
    if (parsedRole && !EXPLICIT_CODED_RULE_RE.test(cleaned)) {
      return;
    }
    const allowPost =
      turnOverrideActive || EXPLICIT_CODED_RULE_RE.test(cleaned);
    if (isCompactedPhase || allowPost) {
      pushUnique(ledger.rules, cleaned);
    }
    return;
  }

  if (isCompactedPhase && !parsedRole && !decisionMatch) {
    const key = clause.toLowerCase();
    const duplicate =
      ledger.prohibitions.some((p) => p.toLowerCase() === key) ||
      ledger.rules.some((r) => r.toLowerCase() === key) ||
      ledger.verbatimDirectives.some((v) => v.text.toLowerCase() === key);
    if (!duplicate) {
      ledger.verbatimDirectives.push({
        idx: nextVerbatimIdx(),
        text: clause,
        salience: computeVerbatimSalience(clause, entryIdx, totalEntries),
      });
    }
  }
}

/**
 * Builds the branch-scoped active state ledger using two-phase replay anchored at
 * compactedCutoffIndex: compacted history populates full state while post-compaction
 * turns only reconcile conflicting overrides, keeping the index-1 ledger stable.
 */
export function extractBranchLedger(
  projected: ProjectedBranch,
  location: LedgerLocation,
): BranchLedger {
  const ledger: BranchLedger = {
    cwd: asNonEmptyString(location.cwd),
    gitBranch: asNonEmptyString(location.gitBranch),
    targetBranch: "",
    role: "",
    prohibitions: [],
    rules: [],
    decisions: [],
    verbatimDirectives: [],
  };

  const decisionMap = new Map<string, DecisionRecord>();
  const { entries, compactedCutoffIndex, hasCompaction, abortedEntryIds } =
    projected;
  let verbatimSeq = 0;
  const nextVerbatimIdx = () => verbatimSeq++;

  for (const prompt of projected.uiPrompts) {
    if (!hasCompaction || prompt.compacted) {
      const label =
        prompt.toolSummary &&
        prompt.title &&
        !prompt.title.includes(prompt.toolSummary)
          ? `${prompt.title} (${prompt.toolSummary})`
          : prompt.toolSummary || prompt.title;
      const key = `gate:${(prompt.toolSummary || prompt.title).toLowerCase()}`;
      upsertDecisionRecord(decisionMap, key, label, "pending", false);
    }
  }

  for (let i = 0; i < entries.length; i++) {
    const entry = entries[i];
    if (
      abortedEntryIds.has(entry.id) ||
      entry.type !== "message" ||
      !entry.message
    ) {
      continue;
    }

    const msg = entry.message;
    const isCompactedPhase = !hasCompaction || i < compactedCutoffIndex;

    if (msg.role === "toolResult") {
      recordDeniedToolGate(msg, projected, decisionMap, isCompactedPhase);
      continue;
    }

    if (msg.role !== "user" && msg.role !== "assistant") {
      continue;
    }

    const text = extractMessageText(msg).trim();
    if (!text) {
      continue;
    }

    const clauses = splitDirectiveClauses(text);
    if (msg.role === "assistant") {
      if (isCompactedPhase) {
        for (const clause of clauses) {
          const dm = DECISION_ID_RE.exec(clause);
          if (dm?.[1]) {
            upsertDecisionRecord(
              decisionMap,
              `decision:${dm[1].toUpperCase()}`,
              clause,
              "pending",
              false,
            );
          }
        }
      }
      continue;
    }

    const turnOverrideActive =
      !isCompactedPhase &&
      phase2TurnHasExplicitOverride(clauses, ledger, decisionMap);
    for (const clause of clauses) {
      processUserClause(
        clause,
        i,
        entries.length,
        isCompactedPhase,
        turnOverrideActive,
        ledger,
        decisionMap,
        nextVerbatimIdx,
      );
    }
  }

  ledger.decisions = Array.from(decisionMap.values());
  return ledger;
}

function clampItem(text: string, maxChars: number): string {
  const clean = text.replace(/\s+/g, " ").trim();
  if (clean.length <= maxChars) {
    return clean;
  }
  return `${clean.slice(0, Math.max(16, maxChars - 3)).trimEnd()}...`;
}

/** Formats the branch ledger within priority-tiered character budgets. */
export function formatBranchLedger(
  ledger: BranchLedger,
  budget?: FormatLedgerBudget,
): string {
  const maxTotalChars = budget?.maxTotalChars ?? DEFAULT_MAX_LEDGER_CHARS;
  const maxVerbatimChars =
    budget?.maxVerbatimChars ?? DEFAULT_MAX_VERBATIM_CHARS;
  const maxItemChars = budget?.maxItemChars ?? DEFAULT_MAX_ITEM_CHARS;

  const lines: string[] = [
    "[ACTIVE STATE LEDGER]",
    "Authority: active branch state; supersedes stale or withdrawn items in narrative summary.",
  ];

  const locationParts: string[] = [];
  if (ledger.cwd) {
    locationParts.push(`worktree=${ledger.cwd}`);
  }
  if (
    ledger.gitBranch &&
    ledger.targetBranch &&
    ledger.gitBranch !== ledger.targetBranch
  ) {
    locationParts.push(`git_branch=${ledger.gitBranch}`);
    locationParts.push(`target_branch=${ledger.targetBranch}`);
  } else if (ledger.gitBranch || ledger.targetBranch) {
    locationParts.push(`branch=${ledger.gitBranch || ledger.targetBranch}`);
  }
  if (locationParts.length > 0) {
    lines.push(`Location: ${locationParts.join(" | ")}`);
  }
  if (ledger.role) {
    lines.push(`Role: ${clampItem(ledger.role, 80)}`);
  }

  let usedChars = lines.join("\n").length;

  const tryPushSection = (header: string, items: string[]): void => {
    if (items.length === 0) {
      return;
    }
    const accepted: string[] = [];
    let sectionChars = header.length + 1;
    for (const raw of items) {
      const line = `- ${clampItem(raw, maxItemChars)}`;
      if (usedChars + sectionChars + line.length + 1 > maxTotalChars) {
        break;
      }
      accepted.push(line);
      sectionChars += line.length + 1;
    }
    if (accepted.length > 0) {
      lines.push(header, ...accepted);
      usedChars += sectionChars;
    }
  };

  tryPushSection("Active Prohibitions:", ledger.prohibitions);

  if (ledger.decisions.length > 0) {
    tryPushSection(
      "Approval Gates & Decisions (UI prompt close is not approval):",
      ledger.decisions.map((d) => `[${d.status.toUpperCase()}] ${d.label}`),
    );
  }

  tryPushSection("Active Constraints:", ledger.rules);

  if (ledger.verbatimDirectives.length > 0) {
    const header =
      "Compacted User Directives (verbatim, chronological; latest overrides earliest):";
    const remainingTotal = maxTotalChars - usedChars - header.length - 1;
    const verbatimCap = Math.min(maxVerbatimChars, remainingTotal);
    if (verbatimCap >= 32) {
      const ranked = [...ledger.verbatimDirectives].sort(
        (a, b) => b.salience - a.salience || b.idx - a.idx,
      );
      const selected: VerbatimDirective[] = [];
      let verbatimUsed = 0;
      for (const item of ranked) {
        const line = `- ${clampItem(item.text, maxItemChars)}`;
        if (verbatimUsed + line.length + 1 > verbatimCap) {
          continue;
        }
        selected.push(item);
        verbatimUsed += line.length + 1;
      }
      selected.sort((a, b) => a.idx - b.idx);
      if (selected.length > 0) {
        lines.push(
          header,
          ...selected.map((item) => `- ${clampItem(item.text, maxItemChars)}`),
        );
      }
    }
  }

  return lines.join("\n");
}

function resolveCompactionTimestamp(msg: AgentMessageLike | undefined): number {
  return typeof msg?.timestamp === "number" && Number.isFinite(msg.timestamp)
    ? msg.timestamp
    : 0;
}

/** Idempotently attaches the ledger custom message immediately after compactionSummary. */
export function attachLedgerToMessages(
  messages: readonly AgentMessageLike[],
  ledgerText: string,
): AgentMessageLike[] {
  const filtered = messages.filter(
    (msg) =>
      !(msg?.role === "custom" && msg?.customType === LEDGER_CUSTOM_TYPE),
  );
  const compactionIdx = filtered.findIndex(
    (msg) => msg?.role === "compactionSummary",
  );
  if (compactionIdx < 0) {
    return filtered;
  }
  const ledgerMsg: AgentMessageLike = {
    role: "custom",
    customType: LEDGER_CUSTOM_TYPE,
    content: ledgerText,
    display: false,
    timestamp: resolveCompactionTimestamp(filtered[compactionIdx]),
  };
  return [
    ...filtered.slice(0, compactionIdx + 1),
    ledgerMsg,
    ...filtered.slice(compactionIdx + 1),
  ];
}

function readBranchEntries(ctx: ContextLike | undefined): SessionEntryLike[] {
  return safeCall(() => {
    const raw = ctx?.sessionManager?.getBranch?.();
    return Array.isArray(raw) ? (raw as SessionEntryLike[]) : [];
  }, []);
}

function readContextUsage(
  ctx: ContextLike | undefined,
): ContextUsageLike | undefined {
  return safeCall(() => {
    const usage = ctx?.getContextUsage?.();
    return isRecord(usage) ? (usage as ContextUsageLike) : undefined;
  }, undefined);
}

function findLatestPendingToolCallSummary(
  branch: readonly SessionEntryLike[],
): string {
  const completedToolCallIds = new Set<string>();
  for (let i = branch.length - 1; i >= 0; i--) {
    const entry = branch[i];
    if (!entry || entry.type === "custom" || entry.type === "context_edit") {
      continue;
    }
    if (
      entry.type === "compaction" ||
      (entry.type === "message" && entry.message?.role === "user")
    ) {
      break;
    }
    if (entry.type === "message" && entry.message?.role === "toolResult") {
      const id = asNonEmptyString(entry.message.toolCallId);
      if (id) {
        completedToolCallIds.add(id);
      }
      continue;
    }
    if (
      entry.type === "message" &&
      entry.message?.role === "assistant" &&
      Array.isArray(entry.message.content)
    ) {
      // Scan forward so the earliest uncompleted call in a parallel batch is correlated first.
      for (let j = 0; j < entry.message.content.length; j++) {
        const block = entry.message.content[j];
        if (!isToolCallBlock(block)) {
          continue;
        }
        const summary = summarizeToolCallBlock(block);
        if (!summary) {
          continue;
        }
        const callId = asNonEmptyString(block.id);
        if (!callId || !completedToolCallIds.has(callId)) {
          return summary;
        }
      }
      break;
    }
  }
  return "";
}

function readSessionId(ctx: ContextLike | undefined): string {
  return safeCall(
    () => asNonEmptyString(ctx?.sessionManager?.getSessionId?.()),
    "",
  );
}

function branchAlreadyRecordsAbort(
  branch: readonly SessionEntryLike[],
  abortedEntryIds: readonly string[],
): boolean {
  const recorded = collectPersistedAbortedIds(branch);
  return abortedEntryIds.every((id) => recorded.has(id));
}

export default function contextRetention(
  pi: ExtensionAPI,
  env: NodeJS.ProcessEnv = process.env,
  deps: ContextRetentionDeps = {},
): void {
  if (!isContextRetentionEnabled(env)) {
    return;
  }

  const gitBranchResolver = deps.resolveGitBranch ?? resolveGitBranch;
  // Deduplicates back-to-back turn_end + agent_settled abort hooks when a mock or
  // buffered SessionManager has not yet exposed the newly appended entry in getBranch().
  let lastRecordedAbortSignature = "";

  const resetInstanceState = (): void => {
    lastRecordedAbortSignature = "";
  };

  const recordAbortedTurn = (
    ctx: ContextLike | undefined,
    messageEntryId?: string,
    toolResultEntryIds?: readonly string[],
  ): void => {
    const branch = readBranchEntries(ctx);
    const abortedEntryIds = collectAbortedTurnEntryIds(
      branch,
      messageEntryId,
      toolResultEntryIds,
    );
    if (abortedEntryIds.length === 0) {
      return;
    }
    if (branchAlreadyRecordsAbort(branch, abortedEntryIds)) {
      return;
    }
    const sessionKey = readSessionId(ctx);
    const signature = `${sessionKey}\0${abortedEntryIds.join(",")}`;
    if (signature === lastRecordedAbortSignature) {
      return;
    }
    lastRecordedAbortSignature = signature;
    safeCall(() => {
      pi.appendEntry(ABORTED_CUSTOM_TYPE, {
        schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
        abortedEntryIds,
      });
    }, undefined);
  };

  pi.on("session_start", () => {
    resetInstanceState();
  });

  pi.on("session_shutdown", () => {
    resetInstanceState();
  });

  pi.on("turn_end", (event, ctx) => {
    const ev = event as TurnEndEventLike | undefined;
    const aborted =
      ev?.outcome === "aborted" || ev?.message?.stopReason === "aborted";
    if (!aborted) {
      return undefined;
    }
    const messageEntryId = asNonEmptyString(ev?.messageEntryId) || undefined;
    const toolResultEntryIds = Array.isArray(ev?.toolResultEntryIds)
      ? ev.toolResultEntryIds.filter(
          (id): id is string => typeof id === "string" && id.length > 0,
        )
      : [];
    recordAbortedTurn(
      ctx as ContextLike | undefined,
      messageEntryId,
      toolResultEntryIds,
    );
    return undefined;
  });

  pi.on("agent_settled", (event, ctx) => {
    const ev = event as AgentSettledEventLike | undefined;
    if (ev?.aborted === true) {
      recordAbortedTurn(ctx as ContextLike | undefined);
    }
  });

  pi.on("ui_prompt_start", (event, ctx) => {
    const ev = event as UiPromptStartEventLike | undefined;
    if (ev?.kind !== "confirm") {
      return;
    }
    const title = asNonEmptyString(ev?.title);
    const branch = readBranchEntries(ctx as ContextLike | undefined);
    const toolSummary = findLatestPendingToolCallSummary(branch);
    if (!title && !toolSummary) {
      return;
    }
    safeCall(() => {
      pi.appendEntry(UI_PROMPT_CUSTOM_TYPE, {
        schemaVersion: CUSTOM_ENTRY_SCHEMA_VERSION,
        kind: "confirm",
        title,
        toolSummary,
      });
    }, undefined);
  });

  pi.on("context", (event, ctx) => {
    const ev = event as ContextEventLike | undefined;
    const extCtx = ctx as ContextLike | undefined;
    if (!ev || !Array.isArray(ev.messages)) {
      return undefined;
    }
    const messages = ev.messages as AgentMessageLike[];
    const usage = readContextUsage(extCtx);
    const compacted = compactToolPayloads(messages, usage, {
      model: extCtx?.model,
    });
    const hasCompactionSummary = compacted.messages.some(
      (msg) => msg?.role === "compactionSummary",
    );
    if (!hasCompactionSummary) {
      return compacted.changed
        ? {
            messages: compacted.messages as unknown as ContextEvent["messages"],
          }
        : undefined;
    }

    const branch = readBranchEntries(extCtx);
    const cwd = asNonEmptyString(extCtx?.cwd);
    const gitBranch = cwd
      ? safeCall(() => gitBranchResolver(cwd), undefined)
      : undefined;
    const projected = projectActiveBranch(branch);
    const ledger = extractBranchLedger(projected, { cwd, gitBranch });
    const ledgerText = formatBranchLedger(ledger);
    return {
      messages: attachLedgerToMessages(
        compacted.messages,
        ledgerText,
      ) as unknown as ContextEvent["messages"],
    };
  });
}
