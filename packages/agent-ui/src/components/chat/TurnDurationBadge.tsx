import { useEffect, useState } from "react";
import { ChevronRight } from "lucide-react";

export interface TurnDurationBadgeProps {
  isRunning?: boolean;
  startedAtMs?: number | null;
  durationMs?: number | null;
  activityLabel?: string | null;
  expanded?: boolean;
  onToggle?: () => void;
}

export function formatTurnDuration(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  if (totalSeconds < 60) {
    return `${totalSeconds}s`;
  }
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}m ${seconds < 10 ? "0" : ""}${seconds}s`;
}

function formatRunningTimer(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${minutes}m ${seconds < 10 ? "0" : ""}${seconds}s`;
}

export function TurnDurationBadge({
  isRunning = false,
  startedAtMs = null,
  durationMs = null,
  activityLabel = null,
  expanded = false,
  onToggle,
}: TurnDurationBadgeProps) {
  const [elapsedMs, setElapsedMs] = useState<number>(() => {
    if (isRunning && typeof startedAtMs === "number") {
      return Math.max(0, Date.now() - startedAtMs);
    }
    return 0;
  });

  useEffect(() => {
    if (!isRunning || typeof startedAtMs !== "number") {
      return;
    }
    const tick = () => setElapsedMs(Math.max(0, Date.now() - startedAtMs));
    tick();
    const timer = window.setInterval(tick, 1000);
    return () => window.clearInterval(timer);
  }, [isRunning, startedAtMs]);

  if (isRunning) {
    const cleaned = activityLabel
      ? activityLabel.replace(/\s*\(\d+s\)\s*$/i, "").replace(/…$/, "").trim()
      : "";
    const label = cleaned || "Thinking";
    const timeStr = typeof startedAtMs === "number" ? formatRunningTimer(elapsedMs) : "0m 00s";
    return (
      <span className="turn-duration-badge is-running" role="status" aria-live="polite">
        <span className="turn-duration-dot" aria-hidden="true" />
        <span className="turn-duration-text">
          {label} · {timeStr}
        </span>
      </span>
    );
  }

  if (typeof durationMs !== "number" || !Number.isFinite(durationMs) || durationMs < 0) {
    return null;
  }

  const labelText = `Worked for ${formatTurnDuration(durationMs)}`;

  if (!onToggle) {
    return (
      <span className="turn-duration-badge">
        <span className="turn-duration-text">{labelText}</span>
      </span>
    );
  }

  return (
    <button
      type="button"
      className={`turn-duration-badge is-interactive ${expanded ? "is-open" : ""}`}
      aria-expanded={expanded}
      onClick={onToggle}
    >
      <span className="turn-duration-text">{labelText}</span>
      <ChevronRight size={13} className="turn-duration-chevron" aria-hidden="true" />
    </button>
  );
}
