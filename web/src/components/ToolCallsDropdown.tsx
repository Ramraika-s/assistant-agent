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

interface SingleToolCallRowProps {
  item: ToolTraceItem;
}

function SingleToolCallRow({ item }: SingleToolCallRowProps) {
  const [open, setOpen] = useState(false);
  const [reqOpen, setReqOpen] = useState(false);
  const [outOpen, setOutOpen] = useState(false);

  const isRunning = item.status === "running";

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
          <span className={`tool-status-pill status-${item.status}`}>{item.status}</span>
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
              <pre className="mono-preview">
                {item.output ? formatPrettyJson(item.output) : "(no output yet)"}
              </pre>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

export function ToolCallsDropdown({ toolTrace }: ToolCallsDropdownProps) {
  const [expanded, setExpanded] = useState(false);

  if (!toolTrace || toolTrace.length === 0) {
    return null;
  }

  const hasRunning = toolTrace.some((t) => t.status === "running");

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
            className={hasRunning ? "thinking-dot thinking-dot-pulse" : "tool-dot-idle"}
            aria-hidden="true"
          />
          <span>Tool Calls ({toolTrace.length})</span>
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
