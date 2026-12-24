import type { RefObject } from "react";

import type {
  ApprovalDecision,
  ApprovalResponse,
  CheckpointRecord,
  CodingChangeActionResponse,
  CodingStagedChange,
  CompactionRecord,
  EditImpactResponse,
  LiveBrowserRunState,
  SubagentBatchResponse,
  ToolEventResponse,
  ToolTraceItem,
  TurnDiffFileItem,
  TurnDiffSummary,
} from "../../types";
import { ApprovalDeck } from "../ApprovalDeck";
import { MarkdownContent } from "../MarkdownContent";
import { PendingChangesCard } from "../PendingChangesCard";
import { PolicyBadge } from "../PolicyBadge";
import { SubagentBatchPanel } from "../SubagentBatchPanel";
import { ThinkingDropdown } from "../ThinkingDropdown";
import type { TimelineEntry } from "./chatUtils";
import { MessageItem } from "./MessageItem";
import { ToolStepGroup } from "./ToolStepGroup";
import { TurnCheckpointBar, type CheckpointRestoreResult } from "./TurnCheckpointBar";
import { TurnDurationBadge } from "./TurnDurationBadge";
import { WelcomeHero } from "./WelcomeHero";

export interface MessageListProps {
  activeSessionId: string | null;
  timelineEntries: TimelineEntry[];
  compactionsByMessageId: Map<string, CompactionRecord[]>;
  editingMessageId: string | null;
  onStartEditMessage: (id: string) => void;
  onCancelEditMessage: () => void;
  actionLocked: boolean;
  sending: boolean;
  liveContent: string;
  liveReasoning: string | null;
  liveToolTrace: ToolTraceItem[];
  liveBrowserRun: LiveBrowserRunState | null;
  browserRunBusy: string | null;
  onContinueBrowserRun?: (runId: string) => Promise<void>;
  onTakeoverBrowserRun?: (runId: string) => Promise<void>;
  onDismissBrowserRun?: () => void;
  unattachedBatches: SubagentBatchResponse[];
  hasStructuredToolTrace: boolean;
  toolEvents: ToolEventResponse[];
  pendingChanges: CodingStagedChange[];
  onAcceptChange?: (changeId: string) => Promise<CodingChangeActionResponse>;
  onRevertChange?: (
    changeId: string,
    opts?: { force?: boolean },
  ) => Promise<CodingChangeActionResponse>;
  onAcceptAllChanges?: () => Promise<CodingChangeActionResponse>;
  onRevertAllChanges?: (opts?: { force?: boolean }) => Promise<CodingChangeActionResponse>;
  onViewDiffChange?: (change: CodingStagedChange) => void;
  checkpoints?: CheckpointRecord[];
  onRestoreCheckpoint?: (
    turnId: string,
    opts?: { force?: boolean },
  ) => Promise<CheckpointRestoreResult | void>;
  onViewCheckpointDiff?: (filePath: string) => void;
  welcomeTitle?: string;
  welcomeSubtitle?: string;
  welcomeCompact?: boolean;
  pendingApprovals: ApprovalResponse[];
  pendingApprovalIdSet: Set<string>;
  onResolveApproval: (
    approvalId: string,
    decision: ApprovalDecision,
    options?: {
      send_pin?: string;
      payload_sha256?: string;
      approved_by?: string;
      feedback?: string;
    },
  ) => Promise<void>;
  onReviewApproval: (approvalId: string) => void;
  focusedApprovalId: string | null;
  focusRequestNonce: number;
  approvalDeckRef: RefObject<HTMLDivElement | null>;
  onFetchEditImpact?: (messageId: string) => Promise<EditImpactResponse>;
  onEditMessage?: (messageId: string, content: string) => Promise<void>;
  onRegenerateMessage?: (messageId: string) => Promise<void>;
  onBranchMessage?: (messageId: string) => Promise<void>;
  onFetchAttachmentPreview: (urlOrPath: string) => Promise<string>;
  onQuickPrompt?: (prompt: string) => void;
  turnSummariesByMessageId?: Map<string, TurnDiffSummary>;
  onReviewTurnDiff?: (summary: TurnDiffSummary, file?: TurnDiffFileItem) => void;
  liveRunStartedAtMs?: number | null;
  liveActivityLabel?: string | null;
}

export function MessageList({
  activeSessionId,
  timelineEntries,
  compactionsByMessageId,
  editingMessageId,
  onStartEditMessage,
  onCancelEditMessage,
  actionLocked,
  sending,
  liveContent,
  liveReasoning,
  liveToolTrace,
  liveBrowserRun,
  browserRunBusy,
  onContinueBrowserRun,
  onTakeoverBrowserRun,
  onDismissBrowserRun,
  unattachedBatches,
  hasStructuredToolTrace,
  toolEvents,
  pendingChanges,
  onAcceptChange,
  onRevertChange,
  onAcceptAllChanges,
  onRevertAllChanges,
  onViewDiffChange,
  checkpoints = [],
  onRestoreCheckpoint,
  onViewCheckpointDiff,
  welcomeTitle,
  welcomeSubtitle,
  welcomeCompact,
  pendingApprovals,
  pendingApprovalIdSet,
  onResolveApproval,
  onReviewApproval,
  focusedApprovalId,
  focusRequestNonce,
  approvalDeckRef,
  onFetchEditImpact,
  onEditMessage,
  onRegenerateMessage,
  onBranchMessage,
  onFetchAttachmentPreview,
  onQuickPrompt,
  turnSummariesByMessageId,
  onReviewTurnDiff,
  liveRunStartedAtMs = null,
  liveActivityLabel = null,
}: MessageListProps) {
  const showWelcome = !activeSessionId && timelineEntries.length === 0 && !sending;

  // BUG-10: When a turn is actively streaming, merge/suppress a trailing
  // intermediate-only tool-step entry so we never stack two Assistant headers
  // ("ASSISTANT TOOL STEP" directly above "ASSISTANT Generating...").
  const lastEntry =
    timelineEntries.length > 0 ? timelineEntries[timelineEntries.length - 1] : null;
  const hasActiveLiveTurnState =
    liveToolTrace.length > 0 ||
    Boolean(liveReasoning && liveReasoning.trim()) ||
    Boolean(liveContent && liveContent.trim()) ||
    unattachedBatches.length > 0;
  const suppressedIntermediateEntry =
    sending && lastEntry?.isIntermediateOnly && hasActiveLiveTurnState ? lastEntry : null;
  const visibleTimelineEntries = suppressedIntermediateEntry
    ? timelineEntries.slice(0, -1)
    : timelineEntries;

  const mergedLiveToolTrace: ToolTraceItem[] = (() => {
    if (!suppressedIntermediateEntry || suppressedIntermediateEntry.toolTrace.length === 0) {
      return liveToolTrace;
    }
    const existingIds = new Set(liveToolTrace.map((item) => item.call_id));
    const prior = suppressedIntermediateEntry.toolTrace.filter(
      (item) => !existingIds.has(item.call_id),
    );
    return prior.length > 0 ? [...prior, ...liveToolTrace] : liveToolTrace;
  })();

  const mergedLiveReasoning =
    liveReasoning && liveReasoning.trim()
      ? liveReasoning
      : (suppressedIntermediateEntry?.reasoningContent ?? null);
  const showStreamingThinking = Boolean(mergedLiveReasoning && mergedLiveReasoning.trim());

  return (
    <div className="chat-timeline-scroll" aria-label="Conversation timeline">
      <div className="chat-timeline-column">
        {showWelcome ? (
          <WelcomeHero
            onSelectPrompt={onQuickPrompt}
            disabled={actionLocked}
            title={welcomeTitle}
            subtitle={welcomeSubtitle}
            compact={welcomeCompact}
          />
        ) : (
          visibleTimelineEntries.map((entry, idx) => {
            const msgCompactions = entry.foldedMessageIds.flatMap(
              (fid) => compactionsByMessageId.get(fid) ?? [],
            );
            const isEditingUser =
              entry.kind === "user" &&
              editingMessageId === entry.message.id &&
              Boolean(onFetchEditImpact && onEditMessage);
            const hasLaterMessages = visibleTimelineEntries
              .slice(idx + 1)
              .some((later) => later.kind === "user" || !later.isIntermediateOnly);
            const hasLaterTurns = hasLaterMessages || pendingApprovals.length > 0;

            return (
              <MessageItem
                key={entry.key}
                entry={entry}
                compactions={msgCompactions}
                isEditingUser={isEditingUser}
                hasLaterTurns={hasLaterTurns}
                actionLocked={actionLocked}
                pendingApprovalIds={pendingApprovalIdSet}
                onReviewApproval={onReviewApproval}
                onStartEdit={onStartEditMessage}
                onCancelEdit={onCancelEditMessage}
                onFetchEditImpact={onFetchEditImpact}
                onEditMessage={onEditMessage}
                onRegenerateMessage={onRegenerateMessage}
                onBranchMessage={onBranchMessage}
                onFetchAttachmentPreview={onFetchAttachmentPreview}
                turnDiffSummary={
                  entry.kind === "assistant"
                    ? (turnSummariesByMessageId?.get(entry.message.id) ??
                      entry.foldedMessageIds
                        .map((fid) => turnSummariesByMessageId?.get(fid))
                        .find((s): s is TurnDiffSummary => Boolean(s)) ??
                      entry.message.turn_diff_summary ??
                      null)
                    : null
                }
                onReviewTurnDiff={onReviewTurnDiff}
              />
            );
          })
        )}

        {sending && (
          <article className="chat-turn chat-turn-assistant msg-streaming" aria-live="polite">
            <div className="chat-turn-meta">
              <span className="msg-role">Assistant</span>
              <TurnDurationBadge
                isRunning={true}
                startedAtMs={liveRunStartedAtMs}
                activityLabel={liveActivityLabel}
              />
            </div>
            {showStreamingThinking && (
              <ThinkingDropdown reasoningContent={mergedLiveReasoning} isStreaming={true} />
            )}
            {liveBrowserRun &&
              liveBrowserRun.status !== "checkpoint_reached" &&
              liveBrowserRun.status !== "takeover_requested" && (
                <div
                  className="browser-live-step-strip"
                  role="status"
                  aria-label="Live browser subagent step"
                >
                  <div className="browser-live-step-info">
                    <span className="pill pill-mcp">
                      Step {liveBrowserRun.step}/{liveBrowserRun.step_limit}
                    </span>
                    <span className="browser-live-step-summary">
                      {liveBrowserRun.summary ||
                        `${liveBrowserRun.action}${liveBrowserRun.target ? ` · ${liveBrowserRun.target}` : ""}`}
                    </span>
                    {liveBrowserRun.url && <code className="tool-name">{liveBrowserRun.url}</code>}
                  </div>
                  {onTakeoverBrowserRun && (
                    <button
                      type="button"
                      className="btn-deny btn-xs"
                      disabled={Boolean(browserRunBusy)}
                      onClick={() => void onTakeoverBrowserRun(liveBrowserRun.run_id)}
                    >
                      {browserRunBusy === "takeover" ? "Stopping..." : "Stop & Take Over"}
                    </button>
                  )}
                </div>
              )}
            {mergedLiveToolTrace.length > 0 && <ToolStepGroup toolTrace={mergedLiveToolTrace} />}
            {unattachedBatches.length > 0 && (
              <SubagentBatchPanel
                batches={unattachedBatches}
                pendingApprovalIds={pendingApprovalIdSet}
                onReviewApproval={onReviewApproval}
                defaultExpanded={true}
              />
            )}
            {liveContent && (
              <div className="chat-assistant-prose msg-body-assistant">
                <MarkdownContent content={liveContent} />
              </div>
            )}
          </article>
        )}

        {!sending && unattachedBatches.length > 0 && (
          <SubagentBatchPanel
            batches={unattachedBatches}
            pendingApprovalIds={pendingApprovalIdSet}
            onReviewApproval={onReviewApproval}
            defaultExpanded={true}
          />
        )}

        {!hasStructuredToolTrace && liveToolTrace.length === 0 && toolEvents.length > 0 && (
          <section className="tool-events-section" aria-label="Tool executions">
            <div className="section-heading">Policy &amp; Tool Execution Trace</div>
            {toolEvents.map((ev) => (
              <div key={ev.audit_id} className="tool-event-card">
                <div className="tool-event-top">
                  <code className="tool-name">{ev.tool_name}</code>
                  <div className="tool-event-badges">
                    <PolicyBadge tier={ev.policy_tier} decision={ev.decision} />
                    {ev.duration_ms !== null && (
                      <span className="duration-tag">{ev.duration_ms} ms</span>
                    )}
                  </div>
                </div>
                {ev.result_summary && <pre className="mono-preview">{ev.result_summary}</pre>}
                {ev.error_text && (
                  <div className="tool-error-text" role="status">
                    {ev.error_text}
                  </div>
                )}
              </div>
            ))}
          </section>
        )}

        {liveBrowserRun && liveBrowserRun.status === "checkpoint_reached" && (
          <section
            className="browser-checkpoint-card"
            role="region"
            aria-label="Browser Checkpoint Reached"
          >
            <div className="browser-checkpoint-head">
              <div className="web-llm-site-title-line">
                <strong>Browser Checkpoint Reached</strong>
                <span className="pill pill-amber">
                  Step {liveBrowserRun.steps_completed}/{liveBrowserRun.step_limit}
                </span>
                {liveBrowserRun.url && <code className="tool-name">{liveBrowserRun.url}</code>}
              </div>
            </div>
            {liveBrowserRun.summary && (
              <p className="browser-checkpoint-summary">{liveBrowserRun.summary}</p>
            )}
            <div className="approval-actions">
              {onContinueBrowserRun && (
                <button
                  type="button"
                  className="btn-primary btn-xs"
                  disabled={Boolean(browserRunBusy)}
                  onClick={() => void onContinueBrowserRun(liveBrowserRun.run_id)}
                >
                  {browserRunBusy === "continue" ? "Continuing..." : "Continue (+15 Steps)"}
                </button>
              )}
              {onTakeoverBrowserRun && (
                <button
                  type="button"
                  className="btn-deny btn-xs"
                  disabled={Boolean(browserRunBusy)}
                  onClick={() => void onTakeoverBrowserRun(liveBrowserRun.run_id)}
                >
                  {browserRunBusy === "takeover" ? "Stopping..." : "Stop & Take Over"}
                </button>
              )}
            </div>
          </section>
        )}

        {!sending &&
          liveBrowserRun &&
          (liveBrowserRun.status === "takeover_requested" ||
            liveBrowserRun.status === "completed" ||
            liveBrowserRun.status === "failed" ||
            liveBrowserRun.status === "loop_breaker_triggered") && (
            <section
              className="browser-checkpoint-card"
              role="status"
              aria-label="Browser Subagent Status"
            >
              <div className="browser-checkpoint-head">
                <div className="web-llm-site-title-line">
                  <strong>
                    {liveBrowserRun.status === "takeover_requested"
                      ? "Human Takeover Active"
                      : liveBrowserRun.status === "completed"
                        ? "Browser Subagent Completed"
                        : "Browser Subagent Paused"}
                  </strong>
                  <span
                    className={`pill ${
                      liveBrowserRun.status === "completed"
                        ? "pill-ok"
                        : liveBrowserRun.status === "takeover_requested"
                          ? "pill-amber"
                          : "pill-err"
                    }`}
                  >
                    {liveBrowserRun.status}
                  </span>
                  {liveBrowserRun.url && <code className="tool-name">{liveBrowserRun.url}</code>}
                </div>
                {onDismissBrowserRun && (
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    aria-label="Dismiss browser run status"
                    onClick={onDismissBrowserRun}
                  >
                    ×
                  </button>
                )}
              </div>
              {liveBrowserRun.summary && (
                <p className="browser-checkpoint-summary">{liveBrowserRun.summary}</p>
              )}
              {liveBrowserRun.error && (
                <div className="tool-error-text">{liveBrowserRun.error}</div>
              )}
            </section>
          )}

        {pendingChanges.length > 0 &&
          onAcceptChange &&
          onRevertChange &&
          onAcceptAllChanges &&
          onRevertAllChanges && (
            <PendingChangesCard
              changes={pendingChanges}
              onAccept={onAcceptChange}
              onRevert={onRevertChange}
              onAcceptAll={onAcceptAllChanges}
              onRevertAll={onRevertAllChanges}
              onViewDiff={onViewDiffChange}
            />
          )}

        {onRestoreCheckpoint && checkpoints.length > 0 && (
          <TurnCheckpointBar
            checkpoints={checkpoints}
            onRestoreCheckpoint={onRestoreCheckpoint}
            onViewDiff={onViewCheckpointDiff}
            disabled={actionLocked}
          />
        )}

        {pendingApprovals.length > 0 && (
          <div ref={approvalDeckRef} className="approval-deck-anchor">
            <ApprovalDeck
              approvals={pendingApprovals}
              onResolve={onResolveApproval}
              focusedApprovalId={focusedApprovalId}
              focusRequestNonce={focusRequestNonce}
            />
          </div>
        )}
      </div>
    </div>
  );
}
