import { useEffect, useRef, useState } from "react";

import type { ApprovalDecision, ApprovalResponse, PayloadPreview } from "../types";
import { DraftApprovalPreview, isDraftPreviewTool } from "./DraftApprovalPreview";
import { PolicyBadge } from "./PolicyBadge";

export interface ResolveApprovalOptions {
  send_pin?: string;
  payload_sha256?: string;
  approved_by?: string;
  feedback?: string;
}

interface ApprovalDeckProps {
  approvals: ApprovalResponse[];
  onResolve: (
    approvalId: string,
    decision: ApprovalDecision,
    options?: ResolveApprovalOptions,
  ) => Promise<void>;
  focusedApprovalId?: string | null;
  focusRequestNonce?: number;
}

interface CardDraftState {
  sendPin: string;
  changesOpen: boolean;
  feedback: string;
  shaExpanded: boolean;
  errorMsg: string | null;
}

const DEFAULT_CARD_STATE: CardDraftState = {
  sendPin: "",
  changesOpen: false,
  feedback: "",
  shaExpanded: false,
  errorMsg: null,
};

function formatShortModel(modelName: string): string {
  const trimmed = modelName.trim();
  if (!trimmed) {
    return "";
  }
  if (trimmed.startsWith("cloud:")) {
    const parts = trimmed.split(":");
    return parts.slice(2).join(":") || trimmed;
  }
  return trimmed;
}

function getTabOriginLabel(approval: ApprovalResponse): string {
  if (approval.subagent_role && approval.subagent_role.trim()) {
    return approval.subagent_role.trim();
  }
  const tool = approval.tool_name.trim();
  if (tool.includes(".")) {
    return tool.split(".")[0] || "Tool";
  }
  if (tool.includes("__")) {
    return tool.split("__")[0] || "Tool";
  }
  return "Action";
}

function getTabActionLabel(approval: ApprovalResponse): string {
  const tool = approval.tool_name.trim();
  if (tool.includes(".")) {
    return tool.split(".").slice(1).join(".") || tool;
  }
  if (tool.includes("__")) {
    return tool.split("__").slice(1).join("__") || tool;
  }
  return tool || "action";
}

function formatPreviewValue(val: unknown): string {
  if (val === null || val === undefined) {
    return "";
  }
  if (typeof val === "string") {
    return val;
  }
  if (Array.isArray(val)) {
    return val.map((item) => (typeof item === "string" ? item : JSON.stringify(item))).join(", ");
  }
  if (typeof val === "object") {
    return JSON.stringify(val, null, 2);
  }
  return String(val);
}

function extractPayloadSummary(approval: ApprovalResponse): {
  summaryFields: Record<string, unknown>;
  fullSha256: string;
  shortFingerprint: string;
} {
  const preview = approval.payload_preview as
    | Partial<PayloadPreview>
    | Record<string, unknown>
    | null
    | undefined;
  let summaryFields: Record<string, unknown> = {};
  let fullSha256 = approval.payload_sha256 ?? "";
  let shortFingerprint = "";

  if (preview && typeof preview === "object") {
    if ("payload_sha256" in preview && typeof preview.payload_sha256 === "string" && !fullSha256) {
      fullSha256 = preview.payload_sha256;
    }
    if ("short_fingerprint" in preview && typeof preview.short_fingerprint === "string") {
      shortFingerprint = preview.short_fingerprint;
    }
    if (
      "summary_fields" in preview &&
      preview.summary_fields &&
      typeof preview.summary_fields === "object" &&
      !Array.isArray(preview.summary_fields)
    ) {
      summaryFields = preview.summary_fields as Record<string, unknown>;
    } else {
      const ignored = new Set(["tool_name", "payload_sha256", "short_fingerprint"]);
      for (const [key, val] of Object.entries(preview)) {
        if (!ignored.has(key)) {
          summaryFields[key] = val;
        }
      }
    }
  }

  if (!shortFingerprint && fullSha256) {
    shortFingerprint = fullSha256.slice(0, 12);
  }

  return { summaryFields, fullSha256, shortFingerprint };
}

interface DaemonApiErrorLike {
  status: number;
  detail: string;
  code?: string | null;
  remaining_attempts?: number | null;
  retry_after_seconds?: number | null;
}

function isDaemonApiErrorLike(err: unknown): err is DaemonApiErrorLike {
  return (
    typeof err === "object" &&
    err !== null &&
    "status" in err &&
    typeof (err as { status?: unknown }).status === "number" &&
    "detail" in err &&
    typeof (err as { detail?: unknown }).detail === "string"
  );
}

function formatResolveError(err: unknown): string {
  if (isDaemonApiErrorLike(err)) {
    if (err.status === 403 && err.code === "invalid_send_pin") {
      const remaining =
        typeof err.remaining_attempts === "number" ? err.remaining_attempts : null;
      const attemptsNote =
        remaining !== null && !err.detail.toLowerCase().includes("attempt")
          ? ` (${remaining} attempt(s) remaining)`
          : "";
      return `${err.detail}${attemptsNote}`;
    }
    if (err.status === 429 || err.code === "send_pin_locked") {
      const retryAfter =
        typeof err.retry_after_seconds === "number" ? err.retry_after_seconds : null;
      const retryNote =
        retryAfter !== null && !err.detail.includes(`${retryAfter}`)
          ? ` Retry in ${retryAfter}s.`
          : "";
      return `${err.detail}${retryNote}`;
    }
    return err.detail;
  }
  return err instanceof Error ? err.message : String(err);
}

function getBrowserDomainPreview(approval: ApprovalResponse): {
  isBrowserDomain: boolean;
  domain: string;
  url: string;
  reason: string;
} {
  const preview = approval.payload_preview;
  if (!preview || typeof preview !== "object" || Array.isArray(preview)) {
    return { isBrowserDomain: false, domain: "", url: "", reason: "" };
  }
  const rec = preview as Record<string, unknown>;
  if (rec.kind !== "browser_domain") {
    return { isBrowserDomain: false, domain: "", url: "", reason: "" };
  }
  return {
    isBrowserDomain: true,
    domain: typeof rec.domain === "string" ? rec.domain : "",
    url: typeof rec.url === "string" ? rec.url : "",
    reason: typeof rec.reason === "string" ? rec.reason : "",
  };
}

function getCodingApprovalInfo(approval: ApprovalResponse): {
  isCodingApproval: boolean;
  isNetworkApproval: boolean;
  kind: string;
  summary: string;
  command: string;
  cwd: string;
  path: string;
  suggestedPattern: string;
  sandboxed: boolean | null;
  codingMode: string;
  insideWorkspace: boolean | null;
  allowNetwork: boolean;
} {
  const preview = approval.payload_preview;
  if (!preview || typeof preview !== "object" || Array.isArray(preview)) {
    return {
      isCodingApproval: false,
      isNetworkApproval: false,
      kind: "",
      summary: "",
      command: "",
      cwd: "",
      path: "",
      suggestedPattern: "",
      sandboxed: null,
      codingMode: "",
      insideWorkspace: null,
      allowNetwork: false,
    };
  }
  const rec = preview as Record<string, unknown>;
  const choices = Array.isArray(rec.choices)
    ? rec.choices.filter((c): c is string => typeof c === "string")
    : [];
  const hasFourChoices =
    choices.includes("allow_once") &&
    choices.includes("always_allow") &&
    choices.includes("deny_once") &&
    choices.includes("block");
  const isNetworkApproval = rec.kind === "coding_network";
  const isCodingKind =
    rec.kind === "coding_command" || rec.kind === "coding_write" || isNetworkApproval;
  return {
    isCodingApproval: hasFourChoices || isCodingKind,
    isNetworkApproval,
    kind: typeof rec.kind === "string" ? rec.kind : "",
    summary: typeof rec.summary === "string" ? rec.summary : "",
    command: typeof rec.command === "string" ? rec.command : "",
    cwd: typeof rec.cwd === "string" ? rec.cwd : "",
    path: typeof rec.path === "string" ? rec.path : "",
    suggestedPattern: typeof rec.suggested_pattern === "string" ? rec.suggested_pattern : "",
    sandboxed: typeof rec.sandboxed === "boolean" ? rec.sandboxed : null,
    codingMode: typeof rec.coding_mode === "string" ? rec.coding_mode : "",
    insideWorkspace: typeof rec.inside_workspace === "boolean" ? rec.inside_workspace : null,
    allowNetwork: rec.allow_network === true,
  };
}

function SingleApprovalCard({
  approval,
  cardState,
  submitting,
  onPatchState,
  onSubmitAction,
}: {
  approval: ApprovalResponse;
  cardState: CardDraftState;
  submitting: boolean;
  onPatchState: (patch: Partial<CardDraftState>) => void;
  onSubmitAction: (
    decision: ApprovalDecision,
    options?: ResolveApprovalOptions,
  ) => Promise<void>;
}) {
  const browserDomainInfo = getBrowserDomainPreview(approval);
  const codingInfo = getCodingApprovalInfo(approval);
  const isTier3 = Boolean(
    !browserDomainInfo.isBrowserDomain &&
      !codingInfo.isCodingApproval &&
      (approval.requires_send_pin || approval.policy_tier === "tier_3_external_send"),
  );
  const isTier2 =
    !browserDomainInfo.isBrowserDomain &&
    !codingInfo.isCodingApproval &&
    approval.policy_tier === "tier_2_privileged";
  const isDraftCard =
    !browserDomainInfo.isBrowserDomain &&
    !codingInfo.isCodingApproval &&
    isDraftPreviewTool(approval.tool_name);
  const { summaryFields, fullSha256, shortFingerprint } = extractPayloadSummary(approval);
  const summaryEntries = Object.entries(summaryFields);
  const pinValid = cardState.sendPin.length >= 6 && Boolean(cardState.sendPin.trim());
  const shortModel = approval.subagent_model ? formatShortModel(approval.subagent_model) : "";

  if (codingInfo.isCodingApproval) {
    const isNetwork = codingInfo.isNetworkApproval;
    const isCommand = isNetwork || codingInfo.kind === "coding_command" || Boolean(codingInfo.command);
    return (
      <section
        className="approval-card approval-tier1 approval-coding"
        aria-label={
          isNetwork
            ? `One-time network access approval for ${codingInfo.command || approval.tool_name}`
            : `Coding approval for ${codingInfo.command || codingInfo.path || approval.tool_name}`
        }
      >
        <div className="approval-header">
          <div className="approval-title-group">
            <span className="approval-kicker">
              {isNetwork
                ? "One-Time Network Access Approval"
                : isCommand
                  ? "Coding Command Approval"
                  : "Coding File Write Approval"}
            </span>
            <code className="tool-name">{approval.tool_name}</code>
            {isNetwork && <span className="pill pill-amber">One-Time Network</span>}
            {codingInfo.sandboxed !== null && (
              <span
                className={codingInfo.sandboxed ? "pill pill-ok" : "pill pill-amber"}
                title={
                  codingInfo.sandboxed
                    ? "Runs inside rootless bwrap sandbox"
                    : "Sandbox disabled for this command"
                }
              >
                {codingInfo.sandboxed ? "Sandboxed (bwrap)" : "Unsandboxed"}
              </span>
            )}
            {codingInfo.codingMode && (
              <span className="pill pill-neutral">Mode: {codingInfo.codingMode}</span>
            )}
          </div>
          <PolicyBadge tier={approval.policy_tier} />
        </div>

        <div className="coding-approval-body">
          {isNetwork && (
            <p className="muted-note">
              {codingInfo.summary || "Allow one-time network access for this sandboxed command"}
            </p>
          )}
          <dl className="payload-preview-grid">
            {codingInfo.command && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">Command</dt>
                <dd className="payload-preview-val">
                  <code className="tool-name">{codingInfo.command}</code>
                </dd>
              </div>
            )}
            {codingInfo.cwd && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">Directory</dt>
                <dd className="payload-preview-val">
                  <code className="tool-name">{codingInfo.cwd}</code>
                </dd>
              </div>
            )}
            {codingInfo.path && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">Path</dt>
                <dd className="payload-preview-val">
                  <code className="tool-name">{codingInfo.path}</code>
                </dd>
              </div>
            )}
            {codingInfo.insideWorkspace !== null && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">Workspace</dt>
                <dd className="payload-preview-val">
                  {codingInfo.insideWorkspace
                    ? "Inside active workspace"
                    : "Outside active workspace"}
                </dd>
              </div>
            )}
            {!isNetwork && codingInfo.suggestedPattern && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">Always Allow Pattern</dt>
                <dd className="payload-preview-val">
                  <code className="tool-name">{codingInfo.suggestedPattern}</code>
                </dd>
              </div>
            )}
          </dl>
        </div>

        {cardState.errorMsg && (
          <div className="status-banner status-err tier3-security-alert" role="alert">
            {cardState.errorMsg}
          </div>
        )}

        <div className="approval-actions coding-approval-actions">
          <button
            type="button"
            className="btn-approve"
            disabled={submitting}
            onClick={() => {
              onPatchState({ errorMsg: null });
              void onSubmitAction("allow_once");
            }}
          >
            {submitting ? "Resolving..." : "Allow Once"}
          </button>
          {!isNetwork && (
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={submitting}
              title={
                codingInfo.suggestedPattern
                  ? `Persist pattern "${codingInfo.suggestedPattern}" to allowlist`
                  : "Persist to allowlist"
              }
              onClick={() => {
                onPatchState({ errorMsg: null });
                void onSubmitAction("always_allow");
              }}
            >
              Always Allow
            </button>
          )}
          <button
            type="button"
            className={isNetwork ? "btn-deny" : "btn-ghost"}
            disabled={submitting}
            onClick={() => {
              onPatchState({ errorMsg: null });
              void onSubmitAction("deny_once");
            }}
          >
            {isNetwork ? "Deny" : "Deny Once"}
          </button>
          {!isNetwork && (
            <button
              type="button"
              className="btn-deny"
              disabled={submitting}
              onClick={() => {
                onPatchState({ errorMsg: null });
                void onSubmitAction("block");
              }}
            >
              Block
            </button>
          )}
        </div>
      </section>
    );
  }

  if (browserDomainInfo.isBrowserDomain) {
    return (
      <section
        className="approval-card approval-tier1 approval-browser-domain"
        aria-label={`Unknown domain approval for ${browserDomainInfo.domain || approval.tool_name}`}
      >
        <div className="approval-header">
          <div className="approval-title-group">
            <span className="approval-kicker">Unknown Domain Approval</span>
            <code className="tool-name">{approval.tool_name}</code>
          </div>
          <PolicyBadge tier={approval.policy_tier} />
        </div>

        <div className="browser-domain-approval-body">
          <dl className="payload-preview-grid">
            <div className="payload-preview-row">
              <dt className="payload-preview-key">Domain</dt>
              <dd className="payload-preview-val">
                <code className="tool-name">{browserDomainInfo.domain || "unknown"}</code>
              </dd>
            </div>
            {browserDomainInfo.url && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">URL</dt>
                <dd className="payload-preview-val">{browserDomainInfo.url}</dd>
              </div>
            )}
            {browserDomainInfo.reason && (
              <div className="payload-preview-row">
                <dt className="payload-preview-key">Reason</dt>
                <dd className="payload-preview-val">{browserDomainInfo.reason}</dd>
              </div>
            )}
          </dl>
        </div>

        {cardState.errorMsg && (
          <div className="status-banner status-err tier3-security-alert" role="alert">
            {cardState.errorMsg}
          </div>
        )}

        <div className="approval-actions">
          <button
            type="button"
            className="btn-approve"
            disabled={submitting}
            onClick={() => {
              onPatchState({ errorMsg: null });
              void onSubmitAction("allow_once");
            }}
          >
            {submitting ? "Resolving..." : "Allow Once (This Run)"}
          </button>
          <button
            type="button"
            className="btn-ghost"
            disabled={submitting}
            onClick={() => {
              onPatchState({ errorMsg: null });
              void onSubmitAction("always_allow");
            }}
          >
            Always Allow
          </button>
          <button
            type="button"
            className="btn-deny"
            disabled={submitting}
            onClick={() => {
              onPatchState({ errorMsg: null });
              void onSubmitAction("block");
            }}
          >
            Block Domain
          </button>
        </div>
      </section>
    );
  }

  const handleApprove = async () => {
    if (submitting) {
      return;
    }
    if (isTier3) {
      if (!pinValid) {
        return;
      }
      const pinToSend = cardState.sendPin;
      onPatchState({ sendPin: "", errorMsg: null });
      await onSubmitAction("approved", {
        send_pin: pinToSend,
        ...(fullSha256 ? { payload_sha256: fullSha256 } : {}),
      });
      return;
    }
    onPatchState({ errorMsg: null });
    await onSubmitAction("approved");
  };

  const handleDeny = async () => {
    if (submitting) {
      return;
    }
    onPatchState({ sendPin: "", errorMsg: null });
    await onSubmitAction(
      "denied",
      isTier3 && fullSha256 ? { payload_sha256: fullSha256 } : undefined,
    );
  };

  const handleSubmitChanges = async () => {
    if (submitting) {
      return;
    }
    const cleanFeedback = cardState.feedback.trim();
    if (!cleanFeedback) {
      return;
    }
    onPatchState({ sendPin: "", errorMsg: null });
    await onSubmitAction("request_changes", {
      feedback: cleanFeedback,
      ...(fullSha256 ? { payload_sha256: fullSha256 } : {}),
    });
  };

  return (
    <section
      className={`approval-card ${
        isTier3 ? "approval-tier3" : isTier2 ? "approval-tier2" : "approval-tier1"
      }`}
      aria-label={
        isTier3
          ? `Pending Tier 3 external send approval for ${approval.tool_name}`
          : `Pending approval for ${approval.tool_name}`
      }
    >
      <div className="approval-header">
        <div className="approval-title-group">
          <span className={isTier3 ? "approval-kicker approval-kicker-tier3" : "approval-kicker"}>
            {isTier3 ? "External Send Authorization" : "Approval Required"}
          </span>
          <code className="tool-name">{approval.tool_name}</code>
          {approval.subagent_role && (
            <span className="pill pill-subagent-origin">
              Subagent: {approval.subagent_role}
              {shortModel ? ` · ${shortModel}` : ""}
            </span>
          )}
        </div>
        {isTier3 ? (
          <span className="badge badge-tier3">Tier 3 · External Send / Write</span>
        ) : (
          <PolicyBadge tier={approval.policy_tier} />
        )}
      </div>

      {isTier2 && (
        <div className="pkexec-callout" role="note">
          Polkit / <code>pkexec</code> prompt expected on desktop when approved.
        </div>
      )}

      {isTier3 && (
        <>
          <div className="tier3-fingerprint-bar">
            <span className="sha-fingerprint-pill">
              SHA-256 Fingerprint: <code>{shortFingerprint || "unavailable"}</code>
            </span>
            {fullSha256 && (
              <button
                type="button"
                className="btn-ghost btn-xs"
                aria-expanded={cardState.shaExpanded}
                onClick={() => onPatchState({ shaExpanded: !cardState.shaExpanded })}
              >
                {cardState.shaExpanded ? "Hide Full SHA-256" : "Inspect Full SHA-256"}
              </button>
            )}
          </div>

          {cardState.shaExpanded && fullSha256 && (
            <pre className="mono-preview sha-full-pre" aria-label="Full SHA-256 payload digest">
              {fullSha256}
            </pre>
          )}
        </>
      )}

      {isDraftCard ? (
        <DraftApprovalPreview approval={approval} showRawDrawer={true} />
      ) : isTier3 ? (
        <div className="tier3-preview-section">
          <div className="preview-label">Outbound Payload Preview (Verify Every Field)</div>
          {summaryEntries.length > 0 ? (
            <dl className="payload-preview-grid">
              {summaryEntries.map(([field, value]) => (
                <div key={field} className="payload-preview-row">
                  <dt className="payload-preview-key">{field}</dt>
                  <dd className="payload-preview-val">{formatPreviewValue(value)}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="muted-note">
              No structured outbound summary fields; inspect raw preview below.
            </p>
          )}

          <details className="tier3-raw-preview">
            <summary>Raw Payload &amp; SHA-256</summary>
            <pre className="mono-preview">
              {approval.dry_run_preview ?? approval.arguments_json}
            </pre>
          </details>
        </div>
      ) : (
        <div className="approval-preview-block">
          <div className="preview-label">Dry-Run Preview / Command Diff</div>
          <pre className="mono-preview">
            {approval.dry_run_preview ?? approval.arguments_json}
          </pre>
        </div>
      )}

      {isTier3 && (
        <div className="tier3-pin-auth-box">
          <label className="field-label" htmlFor={`approval-send-pin-${approval.id}`}>
            Step-Up Send PIN
          </label>
          <input
            id={`approval-send-pin-${approval.id}`}
            name={`approval_send_pin_${approval.id}`}
            type="password"
            autoComplete="off"
            className="text-input tier3-pin-input"
            placeholder="Enter 6+ char Send PIN to authorize"
            value={cardState.sendPin}
            onChange={(e) => onPatchState({ sendPin: e.target.value })}
            disabled={submitting}
          />
        </div>
      )}

      {cardState.changesOpen && (
        <div className="approval-changes-drawer">
          <label className="field-label" htmlFor={`approval-changes-feedback-${approval.id}`}>
            Requested Changes Feedback
          </label>
          <textarea
            id={`approval-changes-feedback-${approval.id}`}
            name={`approval_changes_feedback_${approval.id}`}
            className="composer-input approval-changes-textarea"
            rows={2}
            placeholder="Describe what to revise (e.g. shorten body, change recipient, adjust title)..."
            value={cardState.feedback}
            onChange={(e) => onPatchState({ feedback: e.target.value })}
            disabled={submitting}
          />
          <div className="approval-changes-actions">
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={submitting || !cardState.feedback.trim()}
              onClick={() => void handleSubmitChanges()}
            >
              {submitting ? "Sending Request..." : "Send Change Request"}
            </button>
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={submitting}
              onClick={() => onPatchState({ changesOpen: false })}
            >
              Cancel
            </button>
          </div>
        </div>
      )}

      {cardState.errorMsg && (
        <div className="status-banner status-err tier3-security-alert" role="alert">
          {cardState.errorMsg}
        </div>
      )}

      <div className="approval-actions">
        <button
          type="button"
          className="btn-approve"
          disabled={submitting || (isTier3 && !pinValid)}
          onClick={() => void handleApprove()}
        >
          {isTier3
            ? submitting
              ? "Verifying & Sending..."
              : "Approve & Send"
            : submitting
              ? "Executing..."
              : "Approve & Execute"}
        </button>

        <button
          type="button"
          className="btn-ghost"
          aria-expanded={cardState.changesOpen}
          disabled={submitting}
          onClick={() => onPatchState({ changesOpen: !cardState.changesOpen })}
        >
          Request Changes
        </button>

        <button
          type="button"
          className="btn-deny"
          disabled={submitting}
          onClick={() => void handleDeny()}
        >
          {isTier3 ? "Reject" : "Deny"}
        </button>
      </div>
    </section>
  );
}

export function ApprovalDeck({
  approvals,
  onResolve,
  focusedApprovalId = null,
  focusRequestNonce = 0,
}: ApprovalDeckProps) {
  const [activeId, setActiveId] = useState<string | null>(() => approvals[0]?.id ?? null);
  const [cardStateById, setCardStateById] = useState<Record<string, CardDraftState>>({});
  const [submittingById, setSubmittingById] = useState<Record<string, boolean>>({});

  const prevIdsRef = useRef<string[]>(approvals.map((a) => a.id));
  const lastResolvedRef = useRef<{
    id: string;
    index: number;
    subagentId: string | null;
    decision: ApprovalDecision;
  } | null>(null);
  const pendingRevisedSubagentRef = useRef<{
    subagentId: string;
    oldApprovalId: string;
  } | null>(null);

  useEffect(() => {
    if (focusedApprovalId && approvals.some((a) => a.id === focusedApprovalId)) {
      setActiveId(focusedApprovalId);
    }
  }, [approvals, focusedApprovalId, focusRequestNonce]);

  useEffect(() => {
    const currentIds = approvals.map((a) => a.id);
    const prevIds = prevIdsRef.current;

    if (approvals.length === 0) {
      setActiveId(null);
      prevIdsRef.current = currentIds;
      lastResolvedRef.current = null;
      pendingRevisedSubagentRef.current = null;
      return;
    }

    const lastResolved = lastResolvedRef.current;
    const prevIdSet = new Set(prevIds);
    const revisedTarget =
      lastResolved?.decision === "request_changes" && lastResolved.subagentId
        ? { subagentId: lastResolved.subagentId, oldApprovalId: lastResolved.id }
        : pendingRevisedSubagentRef.current;

    // If a revised approval appeared for the same subagent that just received Request Changes,
    // immediately focus the revised card while preserving sibling cards.
    if (revisedTarget) {
      const revised = approvals.find(
        (a) =>
          a.subagent_id === revisedTarget.subagentId &&
          a.id !== revisedTarget.oldApprovalId &&
          !prevIdSet.has(a.id),
      );
      if (revised) {
        setActiveId(revised.id);
        lastResolvedRef.current = null;
        pendingRevisedSubagentRef.current = null;
        prevIdsRef.current = currentIds;
        return;
      }
    }

    const activeStillPresent = Boolean(activeId && approvals.some((a) => a.id === activeId));
    if (!activeStillPresent) {
      const fallbackIdx = lastResolved
        ? Math.min(Math.max(0, lastResolved.index), approvals.length - 1)
        : 0;
      setActiveId(approvals[fallbackIdx]?.id ?? approvals[0].id);
      lastResolvedRef.current = null;
    }

    prevIdsRef.current = currentIds;
  }, [activeId, approvals]);

  if (approvals.length === 0) {
    return null;
  }

  const resolvedIndex = Math.max(
    0,
    activeId ? approvals.findIndex((a) => a.id === activeId) : 0,
  );
  const activeApproval = approvals[resolvedIndex] ?? approvals[0];

  const getCardState = (id: string): CardDraftState => cardStateById[id] ?? DEFAULT_CARD_STATE;

  const patchCardState = (id: string, patch: Partial<CardDraftState>) => {
    setCardStateById((prev) => ({
      ...prev,
      [id]: {
        ...(prev[id] ?? DEFAULT_CARD_STATE),
        ...patch,
      },
    }));
  };

  const handleSubmitCardAction = async (
    approval: ApprovalResponse,
    idx: number,
    decision: ApprovalDecision,
    options?: ResolveApprovalOptions,
  ) => {
    const id = approval.id;
    lastResolvedRef.current = {
      id,
      index: idx,
      subagentId: approval.subagent_id ?? null,
      decision,
    };
    if (decision === "request_changes" && approval.subagent_id) {
      pendingRevisedSubagentRef.current = {
        subagentId: approval.subagent_id,
        oldApprovalId: id,
      };
    } else {
      pendingRevisedSubagentRef.current = null;
    }
    setSubmittingById((prev) => ({ ...prev, [id]: true }));
    try {
      await onResolve(id, decision, options);
      setCardStateById((prev) => {
        if (!(id in prev)) {
          return prev;
        }
        const next = { ...prev };
        delete next[id];
        return next;
      });
    } catch (err) {
      lastResolvedRef.current = null;
      pendingRevisedSubagentRef.current = null;
      patchCardState(id, { errorMsg: formatResolveError(err) });
    } finally {
      setSubmittingById((prev) => {
        if (!(id in prev)) {
          return prev;
        }
        const next = { ...prev };
        delete next[id];
        return next;
      });
    }
  };

  if (approvals.length === 1) {
    const sole = approvals[0];
    return (
      <SingleApprovalCard
        approval={sole}
        cardState={getCardState(sole.id)}
        submitting={Boolean(submittingById[sole.id])}
        onPatchState={(patch) => patchCardState(sole.id, patch)}
        onSubmitAction={(decision, options) => handleSubmitCardAction(sole, 0, decision, options)}
      />
    );
  }

  return (
    <section className="approval-deck" aria-label="Pending approvals deck">
      <div className="approval-deck-header">
        <span className="approval-deck-counter">
          Pending Approvals · {resolvedIndex + 1} of {approvals.length}
        </span>
        <div className="approval-deck-nav">
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Previous approval"
            disabled={resolvedIndex <= 0}
            onClick={() => {
              const prevCard = approvals[resolvedIndex - 1];
              if (prevCard) {
                setActiveId(prevCard.id);
              }
            }}
          >
            Prev
          </button>
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Next approval"
            disabled={resolvedIndex >= approvals.length - 1}
            onClick={() => {
              const nextCard = approvals[resolvedIndex + 1];
              if (nextCard) {
                setActiveId(nextCard.id);
              }
            }}
          >
            Next
          </button>
        </div>
      </div>

      <div className="approval-deck-tabs" role="tablist" aria-label="Pending approval cards">
        {approvals.map((ap, idx) => {
          const isSelected = ap.id === activeApproval.id;
          const isTier3Tab = Boolean(
            ap.requires_send_pin || ap.policy_tier === "tier_3_external_send",
          );
          const tabLabel = `${idx + 1} · ${getTabOriginLabel(ap)} · ${getTabActionLabel(ap)}`;
          return (
            <button
              key={ap.id}
              type="button"
              role="tab"
              id={`approval-deck-tab-${ap.id}`}
              aria-selected={isSelected}
              className={isSelected ? "approval-deck-tab is-active" : "approval-deck-tab"}
              onClick={() => setActiveId(ap.id)}
            >
              <span>{tabLabel}</span>
              {isTier3Tab && (
                <span
                  className="approval-tab-lock"
                  aria-label="Requires Send PIN"
                  title="Tier 3 · Requires Send PIN"
                >
                  🔒
                </span>
              )}
            </button>
          );
        })}
      </div>

      <div
        role="tabpanel"
        aria-labelledby={`approval-deck-tab-${activeApproval.id}`}
        className="approval-deck-panel"
      >
        <SingleApprovalCard
          key={activeApproval.id}
          approval={activeApproval}
          cardState={getCardState(activeApproval.id)}
          submitting={Boolean(submittingById[activeApproval.id])}
          onPatchState={(patch) => patchCardState(activeApproval.id, patch)}
          onSubmitAction={(decision, options) =>
            handleSubmitCardAction(activeApproval, resolvedIndex, decision, options)
          }
        />
      </div>
    </section>
  );
}
