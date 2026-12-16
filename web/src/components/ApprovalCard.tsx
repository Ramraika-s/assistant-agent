import { useState } from "react";

import type { ApprovalResponse } from "../types";
import { PolicyBadge } from "./PolicyBadge";

interface ApprovalCardProps {
  approval: ApprovalResponse;
  onResolve: (approvalId: string, decision: "approved" | "denied") => Promise<void>;
}

export function ApprovalCard({ approval, onResolve }: ApprovalCardProps) {
  const [submitting, setSubmitting] = useState(false);

  const handleDecision = async (decision: "approved" | "denied") => {
    if (submitting) {
      return;
    }
    setSubmitting(true);
    try {
      await onResolve(approval.id, decision);
    } finally {
      setSubmitting(false);
    }
  };

  const isTier2 = approval.policy_tier === "tier_2_privileged";

  return (
    <section
      className={`approval-card ${isTier2 ? "approval-tier2" : "approval-tier1"}`}
      aria-label={`Pending approval for ${approval.tool_name}`}
    >
      <div className="approval-header">
        <div className="approval-title-group">
          <span className="approval-kicker">Approval Required</span>
          <code className="tool-name">{approval.tool_name}</code>
        </div>
        <PolicyBadge tier={approval.policy_tier} />
      </div>

      {isTier2 && (
        <div className="pkexec-callout" role="note">
          Polkit / <code>pkexec</code> prompt expected on desktop when approved.
        </div>
      )}

      <div className="approval-preview-block">
        <div className="preview-label">Dry-Run Preview / Command Diff</div>
        <pre className="mono-preview">
          {approval.dry_run_preview ?? approval.arguments_json}
        </pre>
      </div>

      <div className="approval-actions">
        <button
          type="button"
          className="btn-approve"
          disabled={submitting}
          onClick={() => void handleDecision("approved")}
        >
          {submitting ? "Executing..." : "Approve & Execute"}
        </button>
        <button
          type="button"
          className="btn-deny"
          disabled={submitting}
          onClick={() => void handleDecision("denied")}
        >
          Deny
        </button>
      </div>
    </section>
  );
}
