import { useState } from "react";

import type {
  LiveSubagentBatchSnapshot,
  SubagentBatchResponse,
  SubagentRunResponse,
} from "../types";
import { MarkdownContent } from "./MarkdownContent";
import { ToolCallsDropdown } from "./ToolCallsDropdown";

interface SubagentBatchPanelProps {
  batches: SubagentBatchResponse[];
  pendingApprovalIds?: Set<string> | string[];
  onReviewApproval?: (approvalId: string) => void;
  defaultExpanded?: boolean;
}

const STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  awaiting_approval: "Awaiting Approval",
  completed: "Completed",
  denied: "Denied",
  failed: "Failed",
  cancelled: "Cancelled",
};

export function normalizeLiveSubagentBatches(
  sessionId: string,
  snapshots?: LiveSubagentBatchSnapshot[] | null,
): SubagentBatchResponse[] {
  if (!Array.isArray(snapshots) || snapshots.length === 0) {
    return [];
  }
  return snapshots.map((snap) => ({
    id: snap.batch_id,
    session_id: sessionId,
    parent_turn_user_message_id: null,
    coordinator_tool_call_id: "",
    coordinator_model_profile: "",
    status: snap.status || "running",
    runs: (snap.runs ?? []).map((run, idx) => ({
      id: run.subagent_id,
      batch_id: snap.batch_id,
      session_id: sessionId,
      slot_index: typeof run.slot_index === "number" ? run.slot_index : idx,
      role: run.role || `Subagent ${idx + 1}`,
      goal: run.goal ?? "",
      connectors: Array.isArray(run.connectors) ? run.connectors : [],
      model_profile: run.model ?? "",
      provider_id: run.provider_id ?? null,
      key_id: run.key_id ?? null,
      key_label: run.key_label ?? null,
      status: run.status || "queued",
      pending_approval_id: run.pending_approval_id ?? null,
      tool_trace: Array.isArray(run.tool_trace) ? run.tool_trace : [],
      summary: run.summary ?? null,
      error: run.error ?? null,
      duration_ms: run.duration_ms ?? null,
      created_at: "",
      updated_at: "",
    })),
    created_at: "",
    updated_at: "",
  }));
}

function formatDuration(durationMs: number | null | undefined): string | null {
  if (durationMs === null || durationMs === undefined || !Number.isFinite(durationMs)) {
    return null;
  }
  if (durationMs >= 1000) {
    return `${(durationMs / 1000).toFixed(1)}s`;
  }
  return `${Math.round(durationMs)} ms`;
}

function formatSubagentModelBadge(run: SubagentRunResponse): string {
  const rawModel = (run.model_profile || "").trim();
  let shortModel = rawModel || "primary";
  let providerFromSlug: string | null = null;
  if (rawModel.startsWith("cloud:")) {
    const parts = rawModel.split(":");
    providerFromSlug = parts[1] || null;
    shortModel = parts.slice(2).join(":") || rawModel;
  }
  const keyOrProvider =
    run.key_label?.trim() ||
    run.provider_id?.trim() ||
    providerFromSlug ||
    "Local";
  return `${shortModel} · ${keyOrProvider}`;
}

function formatBatchHeaderSummary(batch: SubagentBatchResponse): string {
  const runs = batch.runs ?? [];
  const total = runs.length;
  if (total === 0) {
    return `Subagents (0) · ${STATUS_LABELS[batch.status] ?? batch.status}`;
  }

  let runningOrQueued = 0;
  let completed = 0;
  let awaiting = 0;
  let denied = 0;
  let failed = 0;
  let cancelled = 0;

  for (const run of runs) {
    if (run.status === "running" || run.status === "queued") {
      runningOrQueued += 1;
    } else if (run.status === "completed") {
      completed += 1;
    } else if (run.status === "awaiting_approval") {
      awaiting += 1;
    } else if (run.status === "denied") {
      denied += 1;
    } else if (run.status === "failed") {
      failed += 1;
    } else if (run.status === "cancelled") {
      cancelled += 1;
    }
  }

  const parts: string[] = [];
  if (runningOrQueued > 0) {
    parts.push(`Running ${runningOrQueued}/${total}`);
  }
  if (completed > 0) {
    parts.push(`${completed} Completed`);
  }
  if (awaiting > 0) {
    parts.push(`${awaiting} Awaiting Approval`);
  }
  if (denied > 0) {
    parts.push(`${denied} Denied`);
  }
  if (failed > 0) {
    parts.push(`${failed} Failed`);
  }
  if (cancelled > 0) {
    parts.push(`${cancelled} Cancelled`);
  }

  if (parts.length === 0) {
    parts.push(STATUS_LABELS[batch.status] ?? batch.status);
  }
  return `Subagents (${total}) · ${parts.join(" · ")}`;
}

function SubagentRunCard({
  run,
  pendingIdSet,
  onReviewApproval,
}: {
  run: SubagentRunResponse;
  pendingIdSet: Set<string> | null;
  onReviewApproval?: (approvalId: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const statusLabel = STATUS_LABELS[run.status] ?? run.status;
  const durationLabel = formatDuration(run.duration_ms);
  const modelBadge = formatSubagentModelBadge(run);
  const canReviewApproval = Boolean(
    run.status === "awaiting_approval" &&
      run.pending_approval_id &&
      onReviewApproval &&
      (pendingIdSet === null || pendingIdSet.has(run.pending_approval_id)),
  );
  const isRunning = run.status === "running" || run.status === "queued";

  return (
    <div className={`subagent-run-card subagent-status-${run.status}`}>
      <div className="subagent-run-header">
        <button
          type="button"
          className="subagent-run-toggle"
          aria-expanded={expanded}
          onClick={() => setExpanded((prev) => !prev)}
        >
          <span className="tool-chevron" aria-hidden="true">
            {expanded ? "▾" : "▸"}
          </span>
          <span className="subagent-run-role">{run.role}</span>
          <span className={`subagent-status-pill subagent-pill-${run.status}`}>
            {isRunning && <span className="thinking-dot thinking-dot-pulse" aria-hidden="true" />}
            <span>{statusLabel}</span>
          </span>
          <span className="subagent-model-badge">{modelBadge}</span>
          {durationLabel && <span className="duration-tag">{durationLabel}</span>}
        </button>

        {canReviewApproval && run.pending_approval_id && onReviewApproval && (
          <button
            type="button"
            className="btn-primary btn-xs subagent-review-btn"
            onClick={() => onReviewApproval(run.pending_approval_id!)}
          >
            Review Approval →
          </button>
        )}
      </div>

      {expanded && (
        <div className="subagent-run-drawer">
          {run.goal && (
            <div className="subagent-detail-row">
              <span className="subagent-detail-label">Goal</span>
              <div className="subagent-detail-value">{run.goal}</div>
            </div>
          )}

          {run.connectors.length > 0 && (
            <div className="subagent-detail-row">
              <span className="subagent-detail-label">Connectors</span>
              <div className="subagent-connector-pills">
                {run.connectors.map((conn) => (
                  <span key={conn} className="pill pill-neutral subagent-connector-pill">
                    @{conn}
                  </span>
                ))}
              </div>
            </div>
          )}

          {run.tool_trace.length > 0 && (
            <div className="subagent-tool-trace">
              <ToolCallsDropdown toolTrace={run.tool_trace} />
            </div>
          )}

          {run.summary && (
            <div className="subagent-detail-row">
              <span className="subagent-detail-label">Summary</span>
              <div className="subagent-summary-text">
                <MarkdownContent content={run.summary} />
              </div>
            </div>
          )}

          {run.error && (
            <div className="subagent-error-text" role="status">
              {run.error}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function SingleSubagentBatch({
  batch,
  pendingIdSet,
  onReviewApproval,
  defaultExpanded,
}: {
  batch: SubagentBatchResponse;
  pendingIdSet: Set<string> | null;
  onReviewApproval?: (approvalId: string) => void;
  defaultExpanded?: boolean;
}) {
  const hasActiveOrPending =
    batch.status === "running" ||
    batch.status === "awaiting_approval" ||
    batch.runs.some(
      (r) => r.status === "running" || r.status === "queued" || r.status === "awaiting_approval",
    );
  const [open, setOpen] = useState<boolean>(() => defaultExpanded ?? hasActiveOrPending);
  const sortedRuns = [...batch.runs].sort((a, b) => a.slot_index - b.slot_index);
  const isRunning =
    batch.status === "running" ||
    sortedRuns.some((r) => r.status === "running" || r.status === "queued");

  return (
    <section className="subagent-batch-panel" aria-label={formatBatchHeaderSummary(batch)}>
      <button
        type="button"
        className={isRunning ? "subagent-batch-toggle running" : "subagent-batch-toggle"}
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
      >
        <span className="subagent-batch-title">
          <span
            className={isRunning ? "thinking-dot thinking-dot-pulse" : "tool-dot-idle"}
            aria-hidden="true"
          />
          <span>{formatBatchHeaderSummary(batch)}</span>
        </span>
        <span className="thinking-chevron" aria-hidden="true">
          {open ? "▾" : "▸"}
        </span>
      </button>

      {open && (
        <div className="subagent-runs-list">
          {sortedRuns.map((run) => (
            <SubagentRunCard
              key={run.id}
              run={run}
              pendingIdSet={pendingIdSet}
              onReviewApproval={onReviewApproval}
            />
          ))}
        </div>
      )}
    </section>
  );
}

export function SubagentBatchPanel({
  batches,
  pendingApprovalIds,
  onReviewApproval,
  defaultExpanded,
}: SubagentBatchPanelProps) {
  if (!batches || batches.length === 0) {
    return null;
  }

  const pendingIdSet =
    pendingApprovalIds === undefined
      ? null
      : pendingApprovalIds instanceof Set
        ? pendingApprovalIds
        : new Set(pendingApprovalIds);

  return (
    <div className="subagent-batches-stack">
      {batches.map((batch) => (
        <SingleSubagentBatch
          key={batch.id}
          batch={batch}
          pendingIdSet={pendingIdSet}
          onReviewApproval={onReviewApproval}
          defaultExpanded={defaultExpanded}
        />
      ))}
    </div>
  );
}
