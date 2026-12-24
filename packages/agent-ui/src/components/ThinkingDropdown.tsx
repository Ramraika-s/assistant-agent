import { useEffect, useRef, useState } from "react";

import { MarkdownContent } from "./MarkdownContent";

interface ThinkingDropdownProps {
  reasoningContent: string | null;
  isStreaming?: boolean;
}

export function ThinkingDropdown({
  reasoningContent,
  isStreaming = false,
}: ThinkingDropdownProps) {
  // Auto-expand while actively streaming so reasoning_chunk deltas are visible live,
  // then collapse cleanly once streaming finishes.
  const [expanded, setExpanded] = useState<boolean>(isStreaming);
  const prevStreamingRef = useRef<boolean>(isStreaming);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const pinnedToBottomRef = useRef<boolean>(true);

  useEffect(() => {
    if (isStreaming && !prevStreamingRef.current) {
      setExpanded(true);
      pinnedToBottomRef.current = true;
    } else if (!isStreaming && prevStreamingRef.current) {
      setExpanded(false);
    }
    prevStreamingRef.current = isStreaming;
  }, [isStreaming]);

  useEffect(() => {
    if (expanded && isStreaming && pinnedToBottomRef.current && bodyRef.current) {
      bodyRef.current.scrollTop = bodyRef.current.scrollHeight;
    }
  }, [reasoningContent, expanded, isStreaming]);

  const handleScroll = () => {
    const el = bodyRef.current;
    if (!el) {
      return;
    }
    pinnedToBottomRef.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 24;
  };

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
        <div
          ref={bodyRef}
          className={isStreaming ? "thinking-body is-streaming" : "thinking-body"}
          onScroll={handleScroll}
        >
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
