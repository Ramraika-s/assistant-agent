import { useState } from "react";

import { MarkdownContent } from "./MarkdownContent";

interface ThinkingDropdownProps {
  reasoningContent: string | null;
  isStreaming?: boolean;
}

export function ThinkingDropdown({
  reasoningContent,
  isStreaming = false,
}: ThinkingDropdownProps) {
  // Closed by default even during live streaming.
  const [expanded, setExpanded] = useState(false);

  const trimmed = reasoningContent?.trim() ?? "";
  if (!isStreaming && !trimmed) {
    return null;
  }

  return (
    <div className="thinking-dropdown">
      <button
        type="button"
        className={isStreaming ? "thinking-toggle streaming" : "thinking-toggle"}
        aria-expanded={expanded}
        onClick={() => setExpanded((prev) => !prev)}
      >
        <span
          className={isStreaming ? "thinking-dot thinking-dot-pulse" : "thinking-dot"}
          aria-hidden="true"
        />
        <span className="thinking-label">{isStreaming ? "Thinking..." : "Thinking"}</span>
        <span className="thinking-chevron" aria-hidden="true">
          {expanded ? "▾" : "▸"}
        </span>
      </button>

      {expanded && (
        <div className="thinking-body">
          {trimmed ? (
            <MarkdownContent content={trimmed} variant="thinking" />
          ) : (
            <p className="thinking-placeholder">Reasoning in progress...</p>
          )}
        </div>
      )}
    </div>
  );
}
