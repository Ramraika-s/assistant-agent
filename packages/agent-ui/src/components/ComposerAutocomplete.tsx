import type { SkillSource } from "../types";
import { SkillSourceBadge } from "./WorkspaceContextBadges";

export interface ActiveTrigger {
  trigger: "/" | "@";
  query: string;
  start: number;
  end: number;
}

export interface AutocompleteOption {
  id: string;
  key: string;
  label: string;
  badge: string;
  badgeTone: "command" | "skill" | "mcp" | "builtin";
  description: string;
  kind: "command" | "skill" | "connector";
  requiresArgument?: boolean;
  argumentHint?: string;
  command?: string;
  slug?: string;
  connectorId?: string;
  skillSource?: SkillSource;
  skillResources?: string[];
}

export function detectActiveTrigger(text: string, cursorPos: number): ActiveTrigger | null {
  const safePos = Math.max(0, Math.min(cursorPos, text.length));
  const beforeCursor = text.slice(0, safePos);
  let tokenStart = beforeCursor.length;
  while (tokenStart > 0 && !/\s/.test(beforeCursor[tokenStart - 1] ?? "")) {
    tokenStart -= 1;
  }
  const token = beforeCursor.slice(tokenStart);
  if (!token) {
    return null;
  }
  const firstChar = token[0];
  if (firstChar !== "/" && firstChar !== "@") {
    return null;
  }
  // Once @file: is inserted, let the user type their file path uninterrupted
  if (firstChar === "@" && token.startsWith("@file:")) {
    return null;
  }
  return {
    trigger: firstChar,
    query: token.slice(1),
    start: tokenStart,
    end: safePos,
  };
}

export function extractInlineFileConnectors(text: string): {
  cleanedText: string;
  fileConnectors: string[];
} {
  const fileConnectors: string[] = [];
  const seen = new Set<string>();
  const cleaned = text.replace(/(^|\s)@file:([^\s]+)/g, (match, prefix: string, rawPath: string) => {
    const path = rawPath.trim();
    if (!path) {
      return match;
    }
    const connectorToken = `file:${path}`;
    if (!seen.has(connectorToken)) {
      seen.add(connectorToken);
      fileConnectors.push(connectorToken);
    }
    return prefix;
  });
  const normalized = cleaned.replace(/[ \t]{2,}/g, " ").trim();
  return {
    cleanedText: normalized || text.trim(),
    fileConnectors,
  };
}

interface ComposerAutocompleteProps {
  open: boolean;
  trigger: "/" | "@";
  options: AutocompleteOption[];
  highlightedIndex: number;
  onHighlight: (index: number) => void;
  onSelect: (option: AutocompleteOption) => void;
}

export function ComposerAutocomplete({
  open,
  trigger,
  options,
  highlightedIndex,
  onHighlight,
  onSelect,
}: ComposerAutocompleteProps) {
  if (!open || options.length === 0) {
    return null;
  }

  return (
    <div
      className="composer-autocomplete-popover"
      role="listbox"
      aria-label={trigger === "/" ? "Commands and skills" : "Connectors"}
    >
      <div className="composer-autocomplete-header">
        {trigger === "/"
          ? "Commands & Enabled Skills (↑/↓, Tab/Enter, Esc)"
          : "Connectors & Context Sources (↑/↓, Tab/Enter, Esc)"}
      </div>
      <div className="composer-autocomplete-list">
        {options.map((opt, idx) => {
          const isActive = idx === highlightedIndex;
          const badgeClass =
            opt.badgeTone === "command"
              ? "pill pill-amber"
              : opt.badgeTone === "skill"
                ? "pill pill-ok"
                : opt.badgeTone === "mcp"
                  ? "pill pill-neutral"
                  : "pill pill-neutral";
          return (
            <button
              key={opt.key}
              type="button"
              role="option"
              aria-selected={isActive}
              className={
                isActive ? "composer-autocomplete-item is-active" : "composer-autocomplete-item"
              }
              onMouseEnter={() => onHighlight(idx)}
              onMouseDown={(e) => {
                e.preventDefault();
                onSelect(opt);
              }}
            >
              <div className="composer-autocomplete-row">
                <span className="composer-autocomplete-label">
                  <code>{opt.label}</code>
                  {opt.argumentHint ? (
                    <span className="composer-autocomplete-hint"> {opt.argumentHint}</span>
                  ) : null}
                </span>
                {opt.kind === "skill" ? (
                  <SkillSourceBadge
                    source={opt.skillSource}
                    resources={opt.skillResources}
                  />
                ) : (
                  <span className={badgeClass}>{opt.badge}</span>
                )}
              </div>
              <div className="composer-autocomplete-desc">{opt.description}</div>
              {opt.kind === "skill" && opt.skillResources && opt.skillResources.length > 0 && (
                <div
                  className="composer-autocomplete-resources"
                  title={opt.skillResources.join(", ")}
                >
                  {opt.skillResources.slice(0, 3).join(", ")}
                  {opt.skillResources.length > 3
                    ? ` (+${opt.skillResources.length - 3} more)`
                    : ""}
                </div>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}
