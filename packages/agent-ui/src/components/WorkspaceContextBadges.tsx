import { useMemo, useState } from "react";
import { AlertTriangle, FileText, ShieldAlert, X } from "lucide-react";

import type { AgentsMdSummary, SkillSource, SkillWarning } from "../types";
import { formatTokenShort } from "./chat/chatUtils";

function formatAgentsTokenCount(estTokens: number): string {
  const safe = Math.max(0, Math.round(estTokens));
  return safe >= 1000 ? formatTokenShort(safe) : String(safe);
}

export interface AgentsMdPillProps {
  agentsMd?: AgentsMdSummary | null;
  className?: string;
}

export function AgentsMdPill({ agentsMd, className }: AgentsMdPillProps) {
  if (!agentsMd) {
    return null;
  }
  if (!agentsMd.exists && agentsMd.status === "missing") {
    return null;
  }

  const extra = className ? ` ${className}` : "";

  if (agentsMd.status === "loaded" && agentsMd.mode === "heading_map") {
    const tok = formatAgentsTokenCount(agentsMd.est_tokens);
    const title =
      `${agentsMd.path} — ${agentsMd.lines} lines · ${agentsMd.chars} chars — ` +
      "exceeds inline tier budget; model reads needed sections via code_read. " +
      "Move deep guides to .assistant-agent/skills/.";
    return (
      <span className={`agent-agents-md-pill is-warn${extra}`} title={title}>
        <FileText size={11} aria-hidden="true" />
        <span>AGENTS.md · Map (~{tok} tok)</span>
      </span>
    );
  }

  if (agentsMd.status === "loaded") {
    const tok = formatAgentsTokenCount(agentsMd.est_tokens);
    const title = `${agentsMd.path} — ${agentsMd.lines} lines · ${agentsMd.chars} chars · loaded verbatim`;
    return (
      <span className={`agent-agents-md-pill is-loaded${extra}`} title={title}>
        <FileText size={11} aria-hidden="true" />
        <span>AGENTS.md · ~{tok} tok</span>
      </span>
    );
  }

  if (agentsMd.status === "skipped_untrusted") {
    return (
      <span
        className={`agent-agents-md-pill is-untrusted${extra}`}
        title="AGENTS.md skipped while workspace is untrusted / Restricted Mode"
      >
        <ShieldAlert size={11} aria-hidden="true" />
        <span>AGENTS.md · Untrusted</span>
      </span>
    );
  }

  const blockedTitle =
    agentsMd.warning?.message || "AGENTS.md could not be loaded safely.";
  return (
    <span className={`agent-agents-md-pill is-warn${extra}`} title={blockedTitle}>
      <AlertTriangle size={11} aria-hidden="true" />
      <span>AGENTS.md · Blocked</span>
    </span>
  );
}

export interface SkillSourceBadgeProps {
  source?: SkillSource;
  resourceCount?: number;
  resources?: string[];
  className?: string;
}

export function SkillSourceBadge({
  source,
  resourceCount,
  resources,
  className,
}: SkillSourceBadgeProps) {
  const isWorkspace = source === "workspace";
  const count = resourceCount ?? resources?.length ?? 0;
  const extra = className ? ` ${className}` : "";

  return (
    <span className={`agent-skill-badge-group${extra}`}>
      <span
        className={
          isWorkspace
            ? "agent-skill-source-badge is-workspace"
            : "agent-skill-source-badge is-system"
        }
      >
        {isWorkspace ? "Workspace" : "System"}
      </span>
      {count > 0 && (
        <span
          className="agent-skill-resource-count"
          title={resources && resources.length > 0 ? resources.join(", ") : undefined}
        >
          {count} {count === 1 ? "file" : "files"}
        </span>
      )}
    </span>
  );
}

export function deduplicateWorkspaceWarnings(warnings?: SkillWarning[]): SkillWarning[] {
  if (!warnings || warnings.length === 0) {
    return [];
  }

  const untrustedWarnings: SkillWarning[] = [];
  const others: SkillWarning[] = [];
  for (const w of warnings) {
    if (w.code === "workspace_untrusted") {
      untrustedWarnings.push(w);
    } else {
      others.push(w);
    }
  }

  const result: SkillWarning[] = [];
  if (untrustedWarnings.length === 1) {
    result.push(untrustedWarnings[0]);
  } else if (untrustedWarnings.length >= 2) {
    result.push({
      code: "workspace_untrusted",
      message:
        "Workspace is untrusted — AGENTS.md and .assistant-agent/skills/ were skipped.",
    });
  }

  const seen = new Set<string>();
  for (const w of others) {
    const key = `${w.code}::${w.skill_name ?? ""}::${w.message}`;
    if (seen.has(key)) {
      continue;
    }
    seen.add(key);
    result.push(w);
  }
  return result;
}

export function getWorkspaceWarningsFingerprint(warnings: SkillWarning[]): string {
  if (warnings.length === 0) {
    return "";
  }
  return warnings
    .map((w) => `${w.code}:${w.skill_name ?? ""}:${w.path ?? ""}:${w.message}`)
    .sort()
    .join("|");
}

export interface WorkspaceWarningsBannerProps {
  warnings?: SkillWarning[];
  className?: string;
}

export function WorkspaceWarningsBanner({ warnings, className }: WorkspaceWarningsBannerProps) {
  const deduped = useMemo(() => deduplicateWorkspaceWarnings(warnings), [warnings]);
  const fingerprint = useMemo(() => getWorkspaceWarningsFingerprint(deduped), [deduped]);
  const [dismissedFingerprint, setDismissedFingerprint] = useState<string>("");

  if (deduped.length === 0 || (fingerprint && dismissedFingerprint === fingerprint)) {
    return null;
  }

  const extra = className ? ` ${className}` : "";

  return (
    <div
      className={`agent-workspace-warnings-banner${extra}`}
      role="status"
      aria-label="Workspace context warnings"
    >
      <div className="agent-workspace-warnings-body">
        <AlertTriangle size={13} aria-hidden="true" className="agent-workspace-warnings-icon" />
        <ul className="agent-workspace-warnings-list">
          {deduped.map((w, idx) => (
            <li
              key={`${w.code}-${w.skill_name ?? "none"}-${idx}`}
              className="agent-workspace-warnings-item"
              title={w.path ?? undefined}
            >
              {w.message}
            </li>
          ))}
        </ul>
      </div>
      <button
        type="button"
        className="agent-workspace-warnings-dismiss"
        aria-label="Dismiss workspace warnings"
        title="Dismiss workspace warnings"
        onClick={() => setDismissedFingerprint(fingerprint)}
      >
        <X size={12} aria-hidden="true" />
      </button>
    </div>
  );
}
