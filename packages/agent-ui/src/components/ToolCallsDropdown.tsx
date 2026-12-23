import { useState } from "react";

import type { ToolTraceItem } from "../types";
import { PolicyBadge } from "./PolicyBadge";

interface ToolCallsDropdownProps {
  toolTrace: ToolTraceItem[];
}

function formatPrettyJson(value: unknown): string {
  if (typeof value === "string") {
    const trimmed = value.trim();
    if (!trimmed) {
      return "";
    }
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      return JSON.stringify(parsed, null, 2);
    } catch {
      return value;
    }
  }
  try {
    return JSON.stringify(value ?? {}, null, 2);
  } catch {
    return String(value);
  }
}

function parseObjectSafe(value: unknown): Record<string, unknown> | null {
  if (!value) {
    return null;
  }
  if (typeof value === "object" && !Array.isArray(value)) {
    return value as Record<string, unknown>;
  }
  if (typeof value === "string") {
    try {
      const parsed = JSON.parse(value) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      return null;
    }
  }
  return null;
}

function extractActivatedToolsets(item: ToolTraceItem): {
  label: string;
} {
  const outObj = parseObjectSafe(item.output);
  const argObj = parseObjectSafe(item.arguments);

  const activated: string[] = [];
  const pushUnique = (vals: unknown) => {
    if (Array.isArray(vals)) {
      for (const v of vals) {
        if (typeof v === "string" && v.trim() && !activated.includes(v.trim())) {
          activated.push(v.trim());
        }
      }
    } else if (typeof vals === "string" && vals.trim() && !activated.includes(vals.trim())) {
      activated.push(vals.trim());
    }
  };

  if (outObj) {
    pushUnique(outObj.activated);
    pushUnique(outObj.already_active);
  }
  if (activated.length === 0 && argObj) {
    pushUnique(argObj.servers);
  }

  if (activated.length > 0) {
    return { label: `Loaded toolsets: ${activated.join(", ")}` };
  }
  const query = typeof argObj?.query === "string" ? argObj.query.trim() : "";
  if (query) {
    return { label: `Discovering toolsets: ${query}` };
  }
  return { label: item.status === "running" ? "Loading toolsets..." : "Loaded toolsets" };
}

interface SingleToolCallRowProps {
  item: ToolTraceItem;
}

function ToolActivateChip({ item }: SingleToolCallRowProps) {
  const [open, setOpen] = useState(false);
  const { label } = extractActivatedToolsets(item);
  const isRunning = item.status === "running";

  return (
    <div className="tool-activate-wrap">
      <button
        type="button"
        className="tool-activate-chip"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span
          className={isRunning ? "thinking-dot thinking-dot-pulse" : "tool-activate-dot"}
          aria-hidden="true"
        />
        <span className="tool-activate-label">{label}</span>
        {item.duration_ms !== null && (
          <span className="tool-activate-duration">{item.duration_ms} ms</span>
        )}
        <span className="tool-chevron" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
      </button>

      {open && (
        <div className="tool-call-nested">
          <pre className="mono-preview">
            {formatPrettyJson({
              tool_name: item.tool_name,
              arguments: item.arguments,
              output: parseObjectSafe(item.output) ?? item.output,
            })}
          </pre>
        </div>
      )}
    </div>
  );
}

const OUTPUT_CHAR_THRESHOLD = 1200;
const OUTPUT_LINE_THRESHOLD = 25;
const PREVIEW_MAX_LINES = 20;
const PREVIEW_MAX_CHARS = 1000;

function truncateToolOutput(lines: string[]): string {
  let clipped = lines.slice(0, PREVIEW_MAX_LINES).join("\n");
  if (clipped.length > PREVIEW_MAX_CHARS) {
    clipped = clipped.slice(0, PREVIEW_MAX_CHARS);
  }
  return `${clipped.trimEnd()}\n… (truncated)`;
}

function SingleToolCallRow({ item }: SingleToolCallRowProps) {
  const [open, setOpen] = useState(false);
  const [reqOpen, setReqOpen] = useState(false);
  const [outOpen, setOutOpen] = useState(false);
  const [fullOutputExpanded, setFullOutputExpanded] = useState(false);

  if (item.tool_name === "tools.activate") {
    return <ToolActivateChip item={item} />;
  }

  const isRunning = item.status === "running";
  const displayStatus = resolveToolItemDisplayStatus(item);
  const formattedOutput = item.output ? formatPrettyJson(item.output) : "";
  const outputLines = formattedOutput ? formattedOutput.split("\n") : [];
  const isLargeOutput =
    formattedOutput.length > OUTPUT_CHAR_THRESHOLD ||
    outputLines.length > OUTPUT_LINE_THRESHOLD;
  const isBrowserTool =
    item.tool_name.startsWith("browser.") || item.tool_name.startsWith("browser__");
  const displayedOutput =
    isLargeOutput && !fullOutputExpanded
      ? truncateToolOutput(outputLines)
      : formattedOutput;

  const expandButtonLabel = isBrowserTool
    ? fullOutputExpanded
      ? "Collapse Snapshot"
      : "Expand Full Snapshot"
    : fullOutputExpanded
      ? "Collapse Output"
      : "Expand Full Output";

  return (
    <div className="tool-call-item">
      <button
        type="button"
        className="tool-call-toggle"
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className="tool-call-left">
          <span className="tool-chevron" aria-hidden="true">
            {open ? "▾" : "▸"}
          </span>
          <code className="tool-name">{item.tool_name}</code>
        </span>
        <span className="tool-call-right">
          {item.tier && item.tier !== "pending" && (
            <PolicyBadge tier={item.tier} decision={item.decision} />
          )}
          <span className={`tool-status-pill status-${displayStatus}`}>{displayStatus}</span>
          {item.duration_ms !== null && (
            <span className="duration-tag">{item.duration_ms} ms</span>
          )}
          {isRunning && <span className="thinking-dot thinking-dot-pulse" aria-hidden="true" />}
        </span>
      </button>

      {open && (
        <div className="tool-call-nested">
          <div className="tool-sub-section">
            <button
              type="button"
              className="tool-sub-toggle"
              aria-expanded={reqOpen}
              onClick={() => setReqOpen((prev) => !prev)}
            >
              <span aria-hidden="true">{reqOpen ? "▾" : "▸"}</span>
              <span>Requested Tool Call</span>
            </button>
            {reqOpen && (
              <pre className="mono-preview">
                {formatPrettyJson({
                  tool_name: item.tool_name,
                  arguments: item.arguments,
                })}
              </pre>
            )}
          </div>

          <div className="tool-sub-section">
            <button
              type="button"
              className="tool-sub-toggle"
              aria-expanded={outOpen}
              onClick={() => setOutOpen((prev) => !prev)}
            >
              <span aria-hidden="true">{outOpen ? "▾" : "▸"}</span>
              <span>Tool Output</span>
            </button>
            {outOpen && (
              <>
                <pre
                  className={
                    fullOutputExpanded
                      ? "mono-preview tool-output-pre is-expanded"
                      : "mono-preview tool-output-pre"
                  }
                >
                  {item.output ? displayedOutput : "(no output yet)"}
                </pre>
                {item.output && isLargeOutput && (
                  <div className="tool-output-expand-bar">
                    <span className="muted-note">
                      {outputLines.length} lines · {formattedOutput.length.toLocaleString()} chars
                    </span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-expanded={fullOutputExpanded}
                      onClick={() => setFullOutputExpanded((prev) => !prev)}
                    >
                      {expandButtonLabel}
                    </button>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function resolveToolItemDisplayStatus(item: ToolTraceItem): string {
  if (item.status === "running") {
    return "running";
  }
  if (item.status === "awaiting_approval" || item.status === "pending") {
    return item.status;
  }
  const outObj = parseObjectSafe(item.output);
  if (
    item.status === "denied" ||
    item.decision === "deny" ||
    item.decision === "denied" ||
    item.decision === "deny_once" ||
    item.decision === "block" ||
    outObj?.policy_denied === true ||
    outObj?.blocked === true
  ) {
    return "denied";
  }
  if (
    item.status === "failed" ||
    item.status === "error" ||
    outObj?.ok === false ||
    (typeof outObj?.exit_code === "number" && outObj.exit_code !== 0) ||
    (typeof outObj?.error === "string" && outObj.error.trim().length > 0)
  ) {
    return "failed";
  }
  return item.status || "completed";
}

function isToolCallFailed(item: ToolTraceItem): boolean {
  const status = resolveToolItemDisplayStatus(item);
  return status === "failed" || status === "denied" || status === "error";
}

export function ToolCallsDropdown({ toolTrace }: ToolCallsDropdownProps) {
  const [expanded, setExpanded] = useState(false);

  if (!toolTrace || toolTrace.length === 0) {
    return null;
  }

  const hasRunning = toolTrace.some((t) => t.status === "running");
  const failedCount = toolTrace.filter(isToolCallFailed).length;

  return (
    <div className="tool-calls-dropdown">
      <button
        type="button"
        className={hasRunning ? "tool-calls-toggle running" : "tool-calls-toggle"}
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
      >
        <span className="tool-calls-title">
          <span
            className={
              hasRunning
                ? "thinking-dot thinking-dot-pulse"
                : failedCount > 0
                  ? "tool-dot-failed"
                  : "tool-dot-idle"
            }
            aria-hidden="true"
          />
          <span>
            {failedCount > 0
              ? `Tool Calls (${toolTrace.length} · ${failedCount} failed)`
              : `Tool Calls (${toolTrace.length})`}
          </span>
          {failedCount > 0 && (
            <span className="pill pill-err tool-calls-failed-badge" aria-label={`${failedCount} failed tool call${failedCount === 1 ? "" : "s"}`}>
              {failedCount} failed
            </span>
          )}
        </span>
        <span className="thinking-chevron" aria-hidden="true">
          {expanded ? "▾" : "▸"}
        </span>
      </button>

      {expanded && (
        <div className="tool-calls-list">
          {toolTrace.map((item) => (
            <SingleToolCallRow key={item.call_id} item={item} />
          ))}
        </div>
      )}
    </div>
  );
}
