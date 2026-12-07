import type {
  ExtensionAPI,
  ExtensionContext,
  KeybindingsManager,
  SlashCommandInfo,
  Theme,
} from "@earendil-works/pi-coding-agent";
import type {
  Component,
  EditorComponent,
  EditorTheme,
  Focusable,
  KeyId,
  TUI,
} from "@earendil-works/pi-tui";

export interface SkillItem {
  name: string;
  description: string;
}

export interface SkillTokenMatch {
  line: number;
  cursorCol: number;
  tokenStartCol: number;
  queryStartCol: number;
  query: string;
  fullToken: string;
}

export interface SkillTabCapableEditor extends EditorComponent {
  getLines?(): string[];
  getCursor?(): { line: number; col: number };
  isShowingAutocomplete?(): boolean;
  insertTextAtCursor?(text: string): void;
}

export type CustomEditorConstructor = new (
  tui: TUI,
  theme: EditorTheme,
  keybindings: KeybindingsManager,
  options?: { embedWorkingStatus?: boolean },
) => SkillTabCapableEditor;

export interface SkillPickerDeps {
  CustomEditor?: CustomEditorConstructor;
  matchesKey: (data: string, keyId: KeyId) => boolean;
  decodePrintableKey: (data: string) => string | undefined;
  truncateToWidth: (text: string, width: number, ellipsis?: string) => string;
  visibleWidth: (text: string) => number;
  fuzzyFilter: <T>(
    items: T[],
    query: string,
    getText: (item: T) => string,
  ) => T[];
  CURSOR_MARKER: string;
  renderFakeCursor: (text: string) => string;
}

const DEFAULT_CURSOR_MARKER = "\u001B_pi:c\u0007";
const DEFAULT_FAKE_CURSOR_START = "\u001B_pi:fc\u0007";
const DEFAULT_FAKE_CURSOR_END = "\u001B_pi:/fc\u0007";
const MAX_VISIBLE_ITEMS = 10;
const MIN_VISIBLE_ITEMS = 3;
const SKILL_PREFIX = "/skill:";
const SKILL_TOKEN_RE = /(?:^|\s)(\/skill:([^\s]*))$/;

const ANSI_ESCAPE_RE =
  /\x1b(?:\[[0-9;?]*[ -/]*[@-~]|_[^\x07\x1b]*(?:\x07|\x1b\\)|\][^\x07\x1b]*(?:\x07|\x1b\\))/g;

const GRAPHEME_SEGMENTER =
  typeof Intl !== "undefined" && typeof Intl.Segmenter === "function"
    ? new Intl.Segmenter(undefined, { granularity: "grapheme" })
    : undefined;

function stripAnsiForWidth(text: string): string {
  return text.replace(ANSI_ESCAPE_RE, "");
}

export function fallbackVisibleWidth(text: string): number {
  const plain = stripAnsiForWidth(text);
  if (GRAPHEME_SEGMENTER) {
    let count = 0;
    for (const _ of GRAPHEME_SEGMENTER.segment(plain)) {
      count += 1;
    }
    return count;
  }
  return [...plain].length;
}

export function fallbackTruncateToWidth(
  text: string,
  width: number,
  ellipsis = "...",
): string {
  if (width <= 0) return "";
  if (fallbackVisibleWidth(text) <= width) return text;

  const ellipsisWidth = fallbackVisibleWidth(ellipsis);
  const actualEllipsis =
    ellipsisWidth <= width ? ellipsis : ellipsis.slice(0, width);
  const limit = Math.max(0, width - fallbackVisibleWidth(actualEllipsis));

  let visible = 0;
  let out = "";
  let sawCsi = false;

  for (let i = 0; i < text.length; ) {
    if (text[i] === "\x1b") {
      const rest = text.slice(i);
      const match =
        /^\x1b(?:\[[0-9;?]*[ -/]*[@-~]|_[^\x07\x1b]*(?:\x07|\x1b\\)|\][^\x07\x1b]*(?:\x07|\x1b\\))/.exec(
          rest,
        );
      if (match) {
        if (match[0].startsWith("\x1b[")) sawCsi = true;
        out += match[0];
        i += match[0].length;
        continue;
      }
    }

    const cp = text.codePointAt(i);
    const ch = cp !== undefined ? String.fromCodePoint(cp) : text[i]!;
    if (visible >= limit) break;
    out += ch;
    visible += 1;
    i += ch.length;
  }

  return `${out}${actualEllipsis}${sawCsi ? "\x1b[0m" : ""}`;
}

export function fallbackMatchesKey(data: string, keyId: KeyId): boolean {
  if (!data) return false;
  switch (keyId) {
    case "tab":
      return data === "\t" || data === "\x1b[9u" || data === "\x1b[9;1u";
    case "enter":
    case "return":
      return (
        data === "\r" ||
        data === "\n" ||
        data === "\x1b[13u" ||
        data === "\x1b[13;1u"
      );
    case "escape":
    case "esc":
      return data === "\x1b" || data === "\x1b[27u" || data === "\x1b[27;1u";
    case "backspace":
      return (
        data === "\x7f" ||
        data === "\x08" ||
        data === "\x1b[127u" ||
        data === "\x1b[127;1u"
      );
    case "up":
      return data === "\x1b[A" || data === "\x1bOA";
    case "down":
      return data === "\x1b[B" || data === "\x1bOB";
    case "left":
      return data === "\x1b[D" || data === "\x1bOD";
    case "right":
      return data === "\x1b[C" || data === "\x1bOC";
    case "pageUp":
      return data === "\x1b[5~";
    case "pageDown":
      return data === "\x1b[6~";
    case "home":
      return data === "\x1b[H" || data === "\x1bOH" || data === "\x1b[1~";
    case "end":
      return data === "\x1b[F" || data === "\x1bOF" || data === "\x1b[4~";
    default: {
      if (typeof keyId === "string" && keyId.startsWith("ctrl+")) {
        const key = keyId.slice(5);
        if (key.length === 1 && key >= "a" && key <= "z") {
          const code = key.charCodeAt(0) - 96;
          if (data === String.fromCharCode(code)) return true;
          const kittyCode = key.charCodeAt(0);
          return data === `\x1b[${kittyCode};5u`;
        }
      }
      return false;
    }
  }
}

function fallbackDecodePrintableKey(data: string): string | undefined {
  const csiU = /^\x1b\[(\d+)(?:;(\d+))?u$/.exec(data);
  if (csiU) {
    const codepoint = Number(csiU[1]);
    const mod = csiU[2] ? Number(csiU[2]) : 1;
    if ((mod === 1 || mod === 2) && codepoint >= 32 && codepoint !== 127) {
      return String.fromCodePoint(codepoint);
    }
    return undefined;
  }
  return undefined;
}

function scoreSubsequence(textLower: string, positions: number[]): number {
  let score = 0;
  let lastIdx = -1;
  let consecutive = 0;
  for (const pos of positions) {
    if (lastIdx === pos - 1) {
      consecutive += 1;
      score -= consecutive * 5;
    } else {
      consecutive = 0;
      if (lastIdx >= 0) {
        score += (pos - lastIdx - 1) * 2;
      }
    }
    if (pos === 0 || /[\s\-_./:]/.test(textLower[pos - 1]!)) {
      score -= 10;
    }
    score += pos * 0.1;
    lastIdx = pos;
  }
  return score;
}

function fuzzyMatchToken(
  tokenLower: string,
  textLower: string,
): { matches: boolean; score: number } {
  if (tokenLower.length === 0) return { matches: true, score: 0 };
  if (tokenLower.length > textLower.length) return { matches: false, score: 0 };

  const positions: number[] = [];
  let lastIdx = -1;
  for (let i = 0; i < tokenLower.length; i++) {
    const idx = textLower.indexOf(tokenLower[i]!, lastIdx + 1);
    if (idx === -1) return { matches: false, score: 0 };
    positions.push(idx);
    lastIdx = idx;
  }

  let score = scoreSubsequence(textLower, positions);
  for (
    let start = textLower.indexOf(tokenLower);
    start !== -1;
    start = textLower.indexOf(tokenLower, start + 1)
  ) {
    const contiguous = Array.from(
      { length: tokenLower.length },
      (_, k) => start + k,
    );
    score = Math.min(score, scoreSubsequence(textLower, contiguous));
  }
  if (tokenLower === textLower) score -= 100;
  return { matches: true, score };
}

export function fallbackFuzzyFilter<T>(
  items: T[],
  query: string,
  getText: (item: T) => string,
): T[] {
  const trimmed = query.trim();
  if (!trimmed) return items;
  const tokens = trimmed
    .toLowerCase()
    .split(/[\s/]+/)
    .filter((t) => t.length > 0);
  if (tokens.length === 0) return items;

  const scored: { item: T; score: number }[] = [];
  for (const item of items) {
    const textLower = getText(item).toLowerCase();
    let totalScore = 0;
    let matchedAll = true;
    for (const token of tokens) {
      const m = fuzzyMatchToken(token, textLower);
      if (!m.matches) {
        matchedAll = false;
        break;
      }
      totalScore += m.score;
    }
    if (matchedAll) {
      scored.push({ item, score: totalScore });
    }
  }
  scored.sort((a, b) => a.score - b.score);
  return scored.map((entry) => entry.item);
}

export function fallbackRenderFakeCursor(text: string): string {
  return `${DEFAULT_FAKE_CURSOR_START}${text}${DEFAULT_FAKE_CURSOR_END}`;
}

export const DEFAULT_FALLBACK_DEPS: SkillPickerDeps = {
  matchesKey: fallbackMatchesKey,
  decodePrintableKey: fallbackDecodePrintableKey,
  truncateToWidth: fallbackTruncateToWidth,
  visibleWidth: fallbackVisibleWidth,
  fuzzyFilter: fallbackFuzzyFilter,
  CURSOR_MARKER: DEFAULT_CURSOR_MARKER,
  renderFakeCursor: fallbackRenderFakeCursor,
};

function mergeDeps(
  base: SkillPickerDeps,
  overrides?: Partial<SkillPickerDeps>,
): SkillPickerDeps {
  if (!overrides) return base;
  return {
    CustomEditor: overrides.CustomEditor ?? base.CustomEditor,
    matchesKey: overrides.matchesKey ?? base.matchesKey,
    decodePrintableKey: overrides.decodePrintableKey ?? base.decodePrintableKey,
    truncateToWidth: overrides.truncateToWidth ?? base.truncateToWidth,
    visibleWidth: overrides.visibleWidth ?? base.visibleWidth,
    fuzzyFilter: overrides.fuzzyFilter ?? base.fuzzyFilter,
    CURSOR_MARKER: overrides.CURSOR_MARKER ?? base.CURSOR_MARKER,
    renderFakeCursor: overrides.renderFakeCursor ?? base.renderFakeCursor,
  };
}

async function loadPiRuntimeDeps(): Promise<SkillPickerDeps> {
  const deps: SkillPickerDeps = { ...DEFAULT_FALLBACK_DEPS };
  try {
    const codingAgent = await import("@earendil-works/pi-coding-agent");
    if (typeof codingAgent?.CustomEditor === "function") {
      deps.CustomEditor =
        codingAgent.CustomEditor as unknown as CustomEditorConstructor;
    }
  } catch {
    // Fallback used when running outside Pi runtime.
  }

  try {
    const piTui = await import("@earendil-works/pi-tui");
    if (typeof piTui?.matchesKey === "function") {
      deps.matchesKey = piTui.matchesKey;
    }
    if (typeof piTui?.decodePrintableKey === "function") {
      deps.decodePrintableKey = piTui.decodePrintableKey;
    }
    if (typeof piTui?.truncateToWidth === "function") {
      deps.truncateToWidth = piTui.truncateToWidth;
    }
    if (typeof piTui?.visibleWidth === "function") {
      deps.visibleWidth = piTui.visibleWidth;
    }
    if (typeof piTui?.fuzzyFilter === "function") {
      deps.fuzzyFilter = piTui.fuzzyFilter;
    }
    if (typeof piTui?.CURSOR_MARKER === "string") {
      deps.CURSOR_MARKER = piTui.CURSOR_MARKER;
    }
    if (typeof piTui?.renderFakeCursor === "function") {
      deps.renderFakeCursor = piTui.renderFakeCursor;
    }
  } catch {
    // Fallback used when running outside Pi runtime.
  }

  return deps;
}

export function extractSkillTokenBeforeCursor(
  lines: readonly string[],
  cursor: { line: number; col: number },
): SkillTokenMatch | null {
  if (
    !Array.isArray(lines) ||
    typeof cursor?.line !== "number" ||
    typeof cursor?.col !== "number" ||
    cursor.line < 0 ||
    cursor.line >= lines.length
  ) {
    return null;
  }

  const lineText = lines[cursor.line] ?? "";
  const cursorCol = Math.max(0, Math.min(cursor.col, lineText.length));
  const beforeCursor = lineText.slice(0, cursorCol);
  const match = SKILL_TOKEN_RE.exec(beforeCursor);
  if (!match) return null;

  const fullToken = match[1]!;
  const query = match[2] ?? "";
  const tokenStartCol = cursorCol - fullToken.length;
  const queryStartCol = cursorCol - query.length;

  return {
    line: cursor.line,
    cursorCol,
    tokenStartCol,
    queryStartCol,
    query,
    fullToken,
  };
}

export function getAvailableSkills(
  commands: readonly Pick<SlashCommandInfo, "name" | "description" | "source">[],
): SkillItem[] {
  const seen = new Set<string>();
  const skills: SkillItem[] = [];
  for (const cmd of commands) {
    if (cmd.source !== "skill") continue;
    const name = cmd.name.replace(/^skill:/, "").trim();
    if (!name || seen.has(name)) continue;
    seen.add(name);
    const description =
      typeof cmd.description === "string"
        ? cmd.description.replace(/[\r\n\t]+/g, " ").trim()
        : "";
    skills.push({ name, description });
  }
  return skills;
}

export function filterSkills(
  skills: readonly SkillItem[],
  query: string,
  fuzzyFilterFn: SkillPickerDeps["fuzzyFilter"] = fallbackFuzzyFilter,
): SkillItem[] {
  const sorted = [...skills].sort((a, b) => a.name.localeCompare(b.name));
  const trimmed = query.trim();
  if (!trimmed) return sorted;

  const nameMatches = fuzzyFilterFn(sorted, trimmed, (s) => s.name);
  const nameSet = new Set(nameMatches);
  const remaining = sorted.filter((s) => !nameSet.has(s));
  const descMatches = fuzzyFilterFn(
    remaining,
    trimmed,
    (s) => `${s.name} ${s.description}`,
  );
  return [...nameMatches, ...descMatches];
}

function isTabInput(
  data: string,
  keybindings: KeybindingsManager | undefined,
  matchesKeyFn: SkillPickerDeps["matchesKey"],
): boolean {
  return Boolean(
    keybindings?.matches?.(data, "tui.input.tab") || matchesKeyFn(data, "tab"),
  );
}

function deleteLastGrapheme(text: string): string {
  if (text.length === 0) return "";
  if (GRAPHEME_SEGMENTER) {
    let lastStart = 0;
    for (const seg of GRAPHEME_SEGMENTER.segment(text)) {
      lastStart = seg.index;
    }
    return text.slice(0, lastStart);
  }
  const chars = [...text];
  chars.pop();
  return chars.join("");
}

function deleteWordBackward(text: string): string {
  const trimmedEnd = text.replace(/\s+$/, "");
  return trimmedEnd.replace(/\S+$/, "");
}

function extractPrintableInput(
  data: string,
  decodePrintableKey: SkillPickerDeps["decodePrintableKey"],
): string | undefined {
  let payload = data;
  if (payload.includes("\x1b[200~") || payload.includes("\x1b[201~")) {
    payload = payload.replaceAll("\x1b[200~", "").replaceAll("\x1b[201~", "");
    payload = payload.replace(/[\r\n\t]+/g, " ");
  } else {
    const decoded = decodePrintableKey(payload);
    if (decoded !== undefined) return decoded;
  }

  for (const ch of payload) {
    const code = ch.charCodeAt(0);
    if (code < 32 || code === 0x7f || (code >= 0x80 && code <= 0x9f)) {
      return undefined;
    }
  }
  return payload.length > 0 ? payload : undefined;
}

export class SkillPickerOverlay implements Component, Focusable {
  readonly capturesViewportInput = true;
  focused = false;

  private readonly tui: TUI;
  private readonly theme: Theme;
  private readonly keybindings: KeybindingsManager | undefined;
  private readonly skills: SkillItem[];
  private readonly done: (result: string | null) => void;
  private readonly deps: SkillPickerDeps;

  private query: string;
  private filtered: SkillItem[] = [];
  private selectedIndex = 0;
  private scrollOffset = 0;
  private closed = false;
  private cachedKey: string | undefined;
  private cachedLines: string[] | undefined;

  constructor(
    tui: TUI,
    theme: Theme,
    keybindings: KeybindingsManager | undefined,
    skills: readonly SkillItem[],
    initialQuery: string,
    done: (result: string | null) => void,
    deps: Partial<SkillPickerDeps> = {},
  ) {
    this.tui = tui;
    this.theme = theme;
    this.keybindings = keybindings;
    this.skills = [...skills];
    this.query = initialQuery;
    this.done = done;
    this.deps = mergeDeps(DEFAULT_FALLBACK_DEPS, deps);
    this.recomputeFilter();
  }

  getQuery(): string {
    return this.query;
  }

  getFilteredSkills(): readonly SkillItem[] {
    return this.filtered;
  }

  getSelectedIndex(): number {
    return this.selectedIndex;
  }

  invalidate(): void {
    this.cachedKey = undefined;
    this.cachedLines = undefined;
  }

  private getMaxVisible(): number {
    const rows = this.tui?.terminal?.rows ?? 24;
    return Math.max(
      MIN_VISIBLE_ITEMS,
      Math.min(MAX_VISIBLE_ITEMS, Math.floor(rows * 0.45)),
    );
  }

  private recomputeFilter(): void {
    this.filtered = filterSkills(this.skills, this.query, this.deps.fuzzyFilter);
    this.selectedIndex = 0;
    this.scrollOffset = 0;
    this.invalidate();
  }

  private finish(value: string | null): void {
    if (this.closed) return;
    this.closed = true;
    this.done(value);
  }

  private moveSelection(delta: number): void {
    if (this.filtered.length === 0) return;
    const len = this.filtered.length;
    this.selectedIndex = (((this.selectedIndex + delta) % len) + len) % len;
    this.ensureSelectionVisible();
    this.invalidate();
    this.tui?.requestRender?.();
  }

  private pageSelection(direction: -1 | 1): void {
    if (this.filtered.length === 0) return;
    const page = this.getMaxVisible();
    const next = Math.max(
      0,
      Math.min(this.filtered.length - 1, this.selectedIndex + direction * page),
    );
    if (next === this.selectedIndex) return;
    this.selectedIndex = next;
    this.ensureSelectionVisible();
    this.invalidate();
    this.tui?.requestRender?.();
  }

  private ensureSelectionVisible(): void {
    const maxVisible = this.getMaxVisible();
    if (this.selectedIndex < this.scrollOffset) {
      this.scrollOffset = this.selectedIndex;
    } else if (this.selectedIndex >= this.scrollOffset + maxVisible) {
      this.scrollOffset = this.selectedIndex - maxVisible + 1;
    }
    const maxOffset = Math.max(0, this.filtered.length - maxVisible);
    this.scrollOffset = Math.max(0, Math.min(this.scrollOffset, maxOffset));
  }

  handleInput(data: string): void {
    if (this.closed) return;
    const { matchesKey, decodePrintableKey } = this.deps;
    const kb = this.keybindings;

    if (
      kb?.matches?.(data, "tui.select.cancel") ||
      matchesKey(data, "escape") ||
      matchesKey(data, "ctrl+c")
    ) {
      this.finish(null);
      return;
    }

    if (
      kb?.matches?.(data, "tui.select.confirm") ||
      kb?.matches?.(data, "tui.input.tab") ||
      matchesKey(data, "enter") ||
      matchesKey(data, "return") ||
      matchesKey(data, "tab")
    ) {
      const selected = this.filtered[this.selectedIndex];
      if (selected) {
        this.finish(selected.name);
      }
      return;
    }

    if (
      kb?.matches?.(data, "tui.select.up") ||
      matchesKey(data, "up") ||
      matchesKey(data, "ctrl+p")
    ) {
      this.moveSelection(-1);
      return;
    }

    if (
      kb?.matches?.(data, "tui.select.down") ||
      matchesKey(data, "down") ||
      matchesKey(data, "ctrl+n")
    ) {
      this.moveSelection(1);
      return;
    }

    if (kb?.matches?.(data, "tui.select.pageUp") || matchesKey(data, "pageUp")) {
      this.pageSelection(-1);
      return;
    }

    if (
      kb?.matches?.(data, "tui.select.pageDown") ||
      matchesKey(data, "pageDown")
    ) {
      this.pageSelection(1);
      return;
    }

    if (
      kb?.matches?.(data, "tui.editor.deleteToLineStart") ||
      matchesKey(data, "ctrl+u")
    ) {
      if (this.query.length > 0) {
        this.query = "";
        this.recomputeFilter();
        this.tui?.requestRender?.();
      }
      return;
    }

    if (
      kb?.matches?.(data, "tui.editor.deleteWordBackward") ||
      matchesKey(data, "ctrl+w")
    ) {
      const next = deleteWordBackward(this.query);
      if (next !== this.query) {
        this.query = next;
        this.recomputeFilter();
        this.tui?.requestRender?.();
      }
      return;
    }

    if (
      kb?.matches?.(data, "tui.editor.deleteCharBackward") ||
      matchesKey(data, "backspace")
    ) {
      const next = deleteLastGrapheme(this.query);
      if (next !== this.query) {
        this.query = next;
        this.recomputeFilter();
        this.tui?.requestRender?.();
      }
      return;
    }

    const printable = extractPrintableInput(data, decodePrintableKey);
    if (printable !== undefined) {
      this.query += printable;
      this.recomputeFilter();
      this.tui?.requestRender?.();
    }
  }

  private fg(
    token: "accent" | "border" | "dim" | "muted" | "text" | "warning",
    text: string,
  ): string {
    return typeof this.theme?.fg === "function"
      ? this.theme.fg(token, text)
      : text;
  }

  private bold(text: string): string {
    return typeof this.theme?.bold === "function" ? this.theme.bold(text) : text;
  }

  render(width: number): string[] {
    if (width <= 0) return [];
    const maxVisible = this.getMaxVisible();
    const cacheKey = `${width}:${maxVisible}:${this.focused ? 1 : 0}`;
    if (this.cachedLines && this.cachedKey === cacheKey) {
      return this.cachedLines;
    }

    const { visibleWidth, truncateToWidth, CURSOR_MARKER, renderFakeCursor } =
      this.deps;

    const useBox = width >= 8;
    const innerWidth = useBox ? width - 4 : width;

    const frameLine = (content: string): string => {
      const clipped = truncateToWidth(content, innerWidth, "...");
      if (!useBox) return truncateToWidth(clipped, width, "...");
      const pad = Math.max(0, innerWidth - visibleWidth(clipped));
      const line = `${this.fg("border", "│ ")}${clipped}${" ".repeat(pad)}${this.fg("border", " │")}`;
      return visibleWidth(line) > width ? truncateToWidth(line, width, "") : line;
    };

    const lines: string[] = [];

    if (useBox) {
      const title = ` Skills (${this.filtered.length}/${this.skills.length}) `;
      const titleStyled = this.fg("accent", this.bold(title));
      const titleWidth = visibleWidth(titleStyled);
      const barCount = Math.max(0, width - 3 - titleWidth);
      const top =
        this.fg("border", "╭─") +
        titleStyled +
        this.fg("border", `${"─".repeat(barCount)}╮`);
      lines.push(truncateToWidth(top, width, ""));
    } else {
      lines.push(
        truncateToWidth(
          this.fg("accent", `Skills (${this.filtered.length}/${this.skills.length})`),
          width,
          "",
        ),
      );
    }

    // Search input row
    const label = this.fg("accent", "Filter: ");
    const labelWidth = visibleWidth(label);
    const inputSpace = Math.max(1, innerWidth - labelWidth - 1);
    const marker = this.focused ? CURSOR_MARKER : "";
    let queryDisplay: string;
    if (this.query.length === 0) {
      const placeholder = truncateToWidth(
        "type to filter skills...",
        Math.max(0, inputSpace - 1),
        "",
      );
      queryDisplay = `${marker}${renderFakeCursor(" ")}${this.fg("dim", placeholder)}`;
    } else {
      const chars = [...this.query];
      while (chars.length > 0 && visibleWidth(chars.join("")) > inputSpace) {
        chars.shift();
      }
      const visibleQuery = chars.join("");
      queryDisplay = `${this.fg("text", visibleQuery)}${marker}${renderFakeCursor(" ")}`;
    }
    lines.push(frameLine(`${label}${queryDisplay}`));

    if (useBox) {
      lines.push(
        truncateToWidth(
          this.fg("border", `├${"─".repeat(Math.max(0, width - 2))}┤`),
          width,
          "",
        ),
      );
    }

    this.ensureSelectionVisible();

    if (this.filtered.length === 0) {
      lines.push(frameLine(`  ${this.fg("muted", "No matching skills")}`));
    } else {
      const endIndex = Math.min(
        this.filtered.length,
        this.scrollOffset + maxVisible,
      );
      const visibleItems = this.filtered.slice(this.scrollOffset, endIndex);
      const widestName = visibleItems.reduce(
        (max, item) => Math.max(max, visibleWidth(item.name)),
        0,
      );
      const nameColWidth = Math.min(
        widestName,
        Math.max(8, Math.floor(innerWidth * 0.42)),
      );

      for (let i = this.scrollOffset; i < endIndex; i++) {
        const item = this.filtered[i]!;
        const isSelected = i === this.selectedIndex;
        const prefix = isSelected ? this.fg("accent", "▸ ") : "  ";
        const clippedName = truncateToWidth(item.name, nameColWidth, "...");
        const nameWidth = visibleWidth(clippedName);
        const nameStyled = isSelected
          ? this.fg("accent", this.bold(clippedName))
          : this.fg("text", clippedName);

        if (item.description && innerWidth >= 24) {
          const gap = " ".repeat(Math.max(2, nameColWidth - nameWidth + 2));
          const descBudget =
            innerWidth - 2 - nameWidth - gap.length;
          if (descBudget > 4) {
            const clippedDesc = truncateToWidth(
              item.description,
              descBudget,
              "...",
            );
            const descStyled = isSelected
              ? this.fg("text", clippedDesc)
              : this.fg("muted", clippedDesc);
            lines.push(frameLine(`${prefix}${nameStyled}${gap}${descStyled}`));
            continue;
          }
        }

        lines.push(frameLine(`${prefix}${nameStyled}`));
      }
    }

    const scrollNote =
      this.filtered.length > maxVisible
        ? `[${this.selectedIndex + 1}/${this.filtered.length}] `
        : "";
    const hint = `${scrollNote}↑/↓ move · PgUp/PgDn page · Enter/Tab select · Esc cancel`;
    lines.push(frameLine(this.fg("dim", hint)));

    if (useBox) {
      lines.push(
        truncateToWidth(
          this.fg("border", `╰${"─".repeat(Math.max(0, width - 2))}╯`),
          width,
          "",
        ),
      );
    }

    const clamped = lines.map((line) =>
      visibleWidth(line) > width ? truncateToWidth(line, width, "...") : line,
    );
    this.cachedKey = cacheKey;
    this.cachedLines = clamped;
    return clamped;
  }
}

function applySelectedSkill(
  editor: SkillTabCapableEditor,
  origHandleInput: (data: string) => void,
  match: SkillTokenMatch,
  skillName: string,
): boolean {
  if (
    typeof editor.getLines !== "function" ||
    typeof editor.getCursor !== "function"
  ) {
    return false;
  }

  let currentCursor = editor.getCursor();
  const lines = editor.getLines();
  const currentLine = lines[currentCursor.line] ?? "";
  let activeMatch: SkillTokenMatch | null = null;

  if (
    currentCursor.line === match.line &&
    currentCursor.col >= match.queryStartCol &&
    currentLine.slice(match.tokenStartCol, match.queryStartCol) === SKILL_PREFIX
  ) {
    activeMatch = match;
  } else {
    activeMatch = extractSkillTokenBeforeCursor(lines, currentCursor);
  }

  if (!activeMatch) return false;

  const maxSteps = Math.max(0, currentCursor.col - activeMatch.queryStartCol);
  for (
    let step = 0;
    step < maxSteps && currentCursor.col > activeMatch.queryStartCol;
    step++
  ) {
    origHandleInput("\x7f");
    const nextCursor = editor.getCursor();
    if (nextCursor.line !== activeMatch.line || nextCursor.col >= currentCursor.col) {
      break;
    }
    currentCursor = nextCursor;
  }

  if (
    currentCursor.line !== activeMatch.line ||
    currentCursor.col !== activeMatch.queryStartCol
  ) {
    return false;
  }

  const updatedLines = editor.getLines();
  const updatedLine = updatedLines[currentCursor.line] ?? "";
  const charAfterCursor = updatedLine.slice(
    currentCursor.col,
    currentCursor.col + 1,
  );
  const suffix =
    charAfterCursor.length > 0 && /\s/.test(charAfterCursor) ? "" : " ";
  const insertion = `${skillName}${suffix}`;

  if (typeof editor.insertTextAtCursor === "function") {
    editor.insertTextAtCursor(insertion);
  } else {
    for (const ch of insertion) {
      origHandleInput(ch);
    }
  }
  return true;
}

export default function skillTabPicker(
  pi: ExtensionAPI,
  injectedDeps?: Partial<SkillPickerDeps>,
): void {
  let runtimeDeps: SkillPickerDeps | undefined = injectedDeps
    ? mergeDeps(DEFAULT_FALLBACK_DEPS, injectedDeps)
    : undefined;
  let runtimeLoadPromise: Promise<SkillPickerDeps> | undefined;

  const ensureRuntimeDeps = (): Promise<SkillPickerDeps> => {
    if (runtimeDeps) return Promise.resolve(runtimeDeps);
    if (!runtimeLoadPromise) {
      runtimeLoadPromise = loadPiRuntimeDeps().then((loaded) => {
        runtimeDeps = loaded;
        return loaded;
      });
    }
    return runtimeLoadPromise;
  };

  if (!runtimeDeps) {
    void ensureRuntimeDeps();
  }

  const installEditorComponent = (
    deps: SkillPickerDeps,
    ctx: ExtensionContext,
  ): void => {
    let pickerOpen = false;
    const prevFactory = ctx.ui.getEditorComponent();

    const handleEditorInput = (
      editor: SkillTabCapableEditor,
      data: string,
      origHandleInput: (input: string) => void,
      editorTui: TUI,
      editorKeybindings: KeybindingsManager,
    ): void => {
      if (pickerOpen || !isTabInput(data, editorKeybindings, deps.matchesKey)) {
        origHandleInput(data);
        return;
      }

      if (
        typeof editor.getLines !== "function" ||
        typeof editor.getCursor !== "function"
      ) {
        origHandleInput(data);
        return;
      }

      const match = extractSkillTokenBeforeCursor(
        editor.getLines(),
        editor.getCursor(),
      );
      if (!match) {
        origHandleInput(data);
        return;
      }

      const skills = getAvailableSkills(pi.getCommands?.() ?? []);
      if (skills.length === 0) {
        ctx.ui.notify("No skills available", "info");
        return;
      }

      if (editor.isShowingAutocomplete?.()) {
        origHandleInput("\x1b");
      }

      pickerOpen = true;
      void (async () => {
        let overlayTui: TUI | undefined;
        try {
          const selected = await ctx.ui.custom<string | null>(
            (tui, theme, kb, done) => {
              overlayTui = tui;
              return new SkillPickerOverlay(
                tui,
                theme,
                kb,
                skills,
                match.query,
                done,
                deps,
              );
            },
            {
              overlay: true,
              overlayOptions: {
                anchor: "center",
                width: "75%",
                minWidth: 40,
                maxHeight: "70%",
                margin: 1,
              },
            },
          );

          if (selected !== null) {
            applySelectedSkill(editor, origHandleInput, match, selected);
            (overlayTui ?? editorTui)?.requestRender?.();
          }
        } catch {
          // Keep editor responsive if overlay fails unexpectedly.
        } finally {
          pickerOpen = false;
        }
      })();
    };

    ctx.ui.setEditorComponent((tui, theme, keybindings) => {
      if (prevFactory) {
        const editor = prevFactory(
          tui,
          theme,
          keybindings,
        ) as SkillTabCapableEditor;
        const origHandleInput = editor.handleInput.bind(editor);
        editor.handleInput = (data: string) => {
          handleEditorInput(editor, data, origHandleInput, tui, keybindings);
        };
        return editor;
      }

      if (!deps.CustomEditor) {
        throw new Error(
          "CustomEditor is unavailable outside Pi runtime without an injected editor factory or CustomEditor dependency.",
        );
      }

      const BaseCustomEditor = deps.CustomEditor;
      class SkillTabEditor extends BaseCustomEditor {
        constructor(
          editorTui: TUI,
          editorTheme: EditorTheme,
          editorKeybindings: KeybindingsManager,
        ) {
          super(editorTui, editorTheme, editorKeybindings, {
            embedWorkingStatus: true,
          });
        }

        override handleInput(data: string): void {
          handleEditorInput(
            this as unknown as SkillTabCapableEditor,
            data,
            (input) => super.handleInput(input),
            tui,
            keybindings,
          );
        }
      }

      return new SkillTabEditor(tui, theme, keybindings);
    });
  };

  pi.on("session_start", (_event: unknown, ctx?: ExtensionContext) => {
    if (!ctx || ctx.mode !== "tui") return;
    if (runtimeDeps) {
      installEditorComponent(runtimeDeps, ctx);
      return;
    }
    return ensureRuntimeDeps().then((deps) => {
      installEditorComponent(deps, ctx);
    });
  });
}
