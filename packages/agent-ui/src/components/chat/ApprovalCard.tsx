import { useState } from "react";
import { Shield, ShieldAlert, ShieldCheck } from "lucide-react";

import type { ApprovalDecision, ApprovalResponse } from "../../types";
import { PolicyBadge } from "../PolicyBadge";

export interface ApprovalCardProps {
  approval: ApprovalResponse;
  onResolve: (
    approvalId: string,
    decision: ApprovalDecision,
    options?: {
      send_pin?: string;
      payload_sha256?: string;
      approved_by?: string;
      feedback?: string;
    },
  ) => Promise<void>;
}

interface CodingPayloadPreview {
  kind?: string;
  summary?: string;
  command?: string;
  cwd?: string;
  path?: string;
  suggested_pattern?: string;
  sandboxed?: boolean;
  coding_mode?: string;
  allow_network?: boolean;
  choices?: string[];
}

function getCodingPreview(approval: ApprovalResponse): CodingPayloadPreview | null {
  const preview = approval.payload_preview;
  if (!preview || typeof preview !== "object" || Array.isArray(preview)) {
    return null;
  }
  const obj = preview as Record<string, unknown>;
  const choices = Array.isArray(obj.choices)
    ? obj.choices.filter((c): c is string => typeof c === "string")
    : [];
  const isCoding =
    obj.kind === "coding_command" ||
    obj.kind === "coding_write" ||
    obj.kind === "coding_network" ||
    (choices.includes("allow_once") &&
      choices.includes("always_allow") &&
      choices.includes("deny_once") &&
      choices.includes("block"));
  if (!isCoding) {
    return null;
  }
  return {
    kind: typeof obj.kind === "string" ? obj.kind : undefined,
    summary: typeof obj.summary === "string" ? obj.summary : undefined,
    command: typeof obj.command === "string" ? obj.command : undefined,
    cwd: typeof obj.cwd === "string" ? obj.cwd : undefined,
    path: typeof obj.path === "string" ? obj.path : undefined,
    suggested_pattern:
      typeof obj.suggested_pattern === "string" ? obj.suggested_pattern : undefined,
    sandboxed: typeof obj.sandboxed === "boolean" ? obj.sandboxed : undefined,
    coding_mode: typeof obj.coding_mode === "string" ? obj.coding_mode : undefined,
    allow_network: obj.allow_network === true,
    choices,
  };
}

export function ApprovalCard({ approval, onResolve }: ApprovalCardProps) {
  const [submitting, setSubmitting] = useState<string | null>(null);
  const codingInfo = getCodingPreview(approval);
  const isNetwork = codingInfo?.kind === "coding_network";
  const isTier2 = approval.policy_tier === "tier_2_privileged";

  const handleAction = async (decision: ApprovalDecision) => {
    if (submitting) {
      return;
    }
    setSubmitting(decision);
    try {
      await onResolve(approval.id, decision);
    } finally {
      setSubmitting(null);
    }
  };

  return (
    <section
      className={`obs-approval-card ${isTier2 ? "is-tier2" : ""}`}
      aria-label={`Pending approval for ${approval.tool_name}`}
    >
      <div className="obs-approval-head">
        <div className="obs-approval-title-group">
          <span className="obs-approval-kicker">
            {isNetwork
              ? "One-Time Network Access Approval"
              : codingInfo
                ? "Coding Approval Required"
                : "Approval Required"}
          </span>
          <code className="tool-name">{approval.tool_name}</code>
        </div>
        <div className="obs-approval-badges">
          {isNetwork && <span className="pill pill-amber">One-Time Network</span>}
          {codingInfo?.sandboxed !== undefined && (
            <span className={`pill ${codingInfo.sandboxed ? "pill-ok" : "pill-amber"}`}>
              {codingInfo.sandboxed ? (
                <>
                  <ShieldCheck size={12} aria-hidden="true" />
                  <span>Sandboxed (bwrap)</span>
                </>
              ) : (
                <>
                  <ShieldAlert size={12} aria-hidden="true" />
                  <span>Unsandboxed</span>
                </>
              )}
            </span>
          )}
          <PolicyBadge tier={approval.policy_tier} />
        </div>
      </div>

      {isTier2 && (
        <div className="pkexec-callout" role="note">
          <Shield size={14} aria-hidden="true" /> Polkit / <code>pkexec</code> prompt expected on
          desktop when approved.
        </div>
      )}

      {codingInfo ? (
        <div className="obs-approval-details">
          {isNetwork && (
            <p className="muted-note">
              {codingInfo.summary || "Allow one-time network access for this sandboxed command"}
            </p>
          )}
          {codingInfo.command && (
            <div className="obs-approval-detail-row">
              <span className="obs-approval-detail-label">Command</span>
              <code className="obs-approval-code">{codingInfo.command}</code>
            </div>
          )}
          {codingInfo.path && (
            <div className="obs-approval-detail-row">
              <span className="obs-approval-detail-label">Path</span>
              <code className="obs-approval-code">{codingInfo.path}</code>
            </div>
          )}
          {codingInfo.cwd && (
            <div className="obs-approval-detail-row">
              <span className="obs-approval-detail-label">CWD</span>
              <code className="obs-approval-code">{codingInfo.cwd}</code>
            </div>
          )}
          {!isNetwork && codingInfo.suggested_pattern && (
            <div className="obs-approval-detail-row">
              <span className="obs-approval-detail-label">Rule</span>
              <code className="obs-approval-code">{codingInfo.suggested_pattern}</code>
            </div>
          )}
        </div>
      ) : (
        <div className="obs-approval-details">
          <pre className="mono-preview">
            {approval.dry_run_preview ?? approval.arguments_json}
          </pre>
        </div>
      )}

      {codingInfo ? (
        <div className="obs-approval-actions">
          <button
            type="button"
            className="obs-btn obs-btn-allow"
            disabled={Boolean(submitting)}
            onClick={() => void handleAction("allow_once")}
          >
            {submitting === "allow_once" ? "Allowing..." : "Allow Once"}
          </button>
          {!isNetwork && (
            <button
              type="button"
              className="obs-btn obs-btn-accent"
              disabled={Boolean(submitting)}
              onClick={() => void handleAction("always_allow")}
            >
              {submitting === "always_allow" ? "Saving..." : "Always Allow"}
            </button>
          )}
          <button
            type="button"
            className={isNetwork ? "obs-btn obs-btn-deny" : "obs-btn"}
            disabled={Boolean(submitting)}
            onClick={() => void handleAction("deny_once")}
          >
            {submitting === "deny_once" ? "Denying..." : isNetwork ? "Deny" : "Deny Once"}
          </button>
          {!isNetwork && (
            <button
              type="button"
              className="obs-btn obs-btn-deny"
              disabled={Boolean(submitting)}
              onClick={() => void handleAction("block")}
            >
              {submitting === "block" ? "Blocking..." : "Block"}
            </button>
          )}
        </div>
      ) : (
        <div className="obs-approval-actions">
          <button
            type="button"
            className="obs-btn obs-btn-allow"
            disabled={Boolean(submitting)}
            onClick={() => void handleAction("approved")}
          >
            {submitting === "approved" ? "Executing..." : "Approve"}
          </button>
          <button
            type="button"
            className="obs-btn obs-btn-deny"
            disabled={Boolean(submitting)}
            onClick={() => void handleAction("denied")}
          >
            {submitting === "denied" ? "Denying..." : "Deny"}
          </button>
        </div>
      )}
    </section>
  );
}
