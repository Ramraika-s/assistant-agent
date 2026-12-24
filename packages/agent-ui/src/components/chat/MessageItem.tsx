import { Fragment, useEffect, useState } from "react";

import type {
  CompactionRecord,
  EditImpactResponse,
  TurnDiffFileItem,
  TurnDiffSummary,
} from "../../types";
import { MarkdownContent } from "../MarkdownContent";
import {
  AssistantMessageActions,
  StoppedBadge,
  UserMessageActions,
  UserMessageEditor,
} from "../MessageActions";
import { SubagentBatchPanel } from "../SubagentBatchPanel";
import { ThinkingDropdown } from "../ThinkingDropdown";
import { formatTokenShort, type TimelineEntry } from "./chatUtils";
import { ToolStepGroup } from "./ToolStepGroup";
import { TurnChangesSummary } from "./TurnChangesSummary";
import { TurnDurationBadge } from "./TurnDurationBadge";

function AttachmentThumbnail({
  attachmentPath,
  onFetchAttachmentPreview,
}: {
  attachmentPath: string;
  onFetchAttachmentPreview: (urlOrPath: string) => Promise<string>;
  turnDiffSummary?: TurnDiffSummary | null;
  onReviewTurnDiff?: (summary: TurnDiffSummary, file?: TurnDiffFileItem) => void;
}) {
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const isUpload =
    attachmentPath.includes("runtime/uploads/") || attachmentPath.includes("/uploads/image/");

  useEffect(() => {
    if (!isUpload) {
      return;
    }
    let active = true;
    let createdUrl: string | null = null;
    void onFetchAttachmentPreview(attachmentPath)
      .then((url) => {
        if (active) {
          createdUrl = url;
          setBlobUrl(url);
        } else {
          URL.revokeObjectURL(url);
        }
      })
      .catch(() => {
        /* ignore preview fetch errors */
      });

    return () => {
      active = false;
      if (createdUrl) {
        URL.revokeObjectURL(createdUrl);
      }
    };
  }, [attachmentPath, isUpload, onFetchAttachmentPreview]);

  return (
    <div className="attachment-preview-item">
      {blobUrl && <img className="attachment-thumb" src={blobUrl} alt={attachmentPath} />}
      <span className="attachment-path-badge">{attachmentPath}</span>
    </div>
  );
}

function renderUserPromptPlainText(content: string) {
  const parts: Array<{ text: string; isConnector: boolean }> = [];
  const pattern = /(^|\s)(@[a-zA-Z0-9_-]+(?::[^\s]+)?)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = pattern.exec(content)) !== null) {
    const lead = match[1];
    const token = match[2];
    const tokenStart = match.index + lead.length;
    if (tokenStart > lastIndex) {
      parts.push({ text: content.slice(lastIndex, tokenStart), isConnector: false });
    }
    parts.push({ text: token, isConnector: true });
    lastIndex = tokenStart + token.length;
  }

  if (lastIndex === 0) {
    return content;
  }
  if (lastIndex < content.length) {
    parts.push({ text: content.slice(lastIndex), isConnector: false });
  }

  return parts.map((part, idx) =>
    part.isConnector ? (
      <span key={idx} className="msg-connector-mention">
        {part.text}
      </span>
    ) : (
      <Fragment key={idx}>{part.text}</Fragment>
    ),
  );
}

export function CompactionDivider({ compaction }: { compaction: CompactionRecord }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="compaction-divider-wrap">
      <div className="compaction-divider-line">
        <button
          type="button"
          className="compaction-divider-pill"
          aria-expanded={open}
          onClick={() => setOpen((prev) => !prev)}
        >
          Context compacted · {formatTokenShort(compaction.tokens_before)} -&gt;{" "}
          {formatTokenShort(compaction.tokens_after)} tokens · {compaction.trigger}
        </button>
      </div>
      {open && (
        <div className="compaction-summary-box" role="region" aria-label="Compacted handoff summary">
          <div className="compaction-summary-meta">
            {compaction.messages_compacted} messages condensed
            {compaction.tool_outputs_pruned > 0
              ? ` · ${compaction.tool_outputs_pruned} bulky tool outputs pruned`
              : ""}
          </div>
          <pre className="mono-preview">{compaction.summary_text}</pre>
        </div>
      )}
    </div>
  );
}

export interface MessageItemProps {
  entry: TimelineEntry;
  compactions: CompactionRecord[];
  isEditingUser: boolean;
  hasLaterTurns: boolean;
  actionLocked: boolean;
  pendingApprovalIds: Set<string>;
  onReviewApproval: (approvalId: string) => void;
  onStartEdit: (messageId: string) => void;
  onCancelEdit: () => void;
  onFetchEditImpact?: (messageId: string) => Promise<EditImpactResponse>;
  onEditMessage?: (messageId: string, content: string) => Promise<void>;
  onRegenerateMessage?: (messageId: string) => Promise<void>;
  onBranchMessage?: (messageId: string) => Promise<void>;
  onFetchAttachmentPreview: (urlOrPath: string) => Promise<string>;
  turnDiffSummary?: TurnDiffSummary | null;
  onReviewTurnDiff?: (summary: TurnDiffSummary, file?: TurnDiffFileItem) => void;
}

export function MessageItem({
  entry,
  compactions,
  isEditingUser,
  hasLaterTurns,
  actionLocked,
  pendingApprovalIds,
  onReviewApproval,
  onStartEdit,
  onCancelEdit,
  onFetchEditImpact,
  onEditMessage,
  onRegenerateMessage,
  onBranchMessage,
  onFetchAttachmentPreview,
  turnDiffSummary = null,
  onReviewTurnDiff,
}: MessageItemProps) {
  const msg = entry.message;
  const effectiveSummary = turnDiffSummary ?? msg.turn_diff_summary ?? null;
  const [detailsVisible, setDetailsVisible] = useState(true);

  return (
    <Fragment>
      <article
        className={`chat-turn msg-card ${
          entry.kind === "user" ? "chat-turn-user msg-user" : "chat-turn-assistant msg-assistant"
        } ${entry.isIntermediateOnly ? "msg-assistant-intermediate" : ""}`}
      >
        <div className="chat-turn-meta">
          <span className="msg-role">{entry.kind === "user" ? "Operator" : "Assistant"}</span>
          {entry.kind === "assistant" && !entry.isIntermediateOnly && typeof msg.duration_ms === "number" && (
            <TurnDurationBadge
              durationMs={msg.duration_ms}
              expanded={detailsVisible}
              onToggle={() => setDetailsVisible((prev) => !prev)}
            />
          )}
          {entry.kind === "assistant" && msg.stopped && <StoppedBadge />}
          {entry.isIntermediateOnly && <span className="pill pill-neutral">Tool Step</span>}
        </div>

        {detailsVisible && entry.kind === "assistant" && entry.reasoningContent && (
          <ThinkingDropdown reasoningContent={entry.reasoningContent} isStreaming={false} />
        )}

        {detailsVisible && entry.kind === "assistant" && entry.toolTrace.length > 0 && (
          <ToolStepGroup toolTrace={entry.toolTrace} />
        )}

        {entry.kind === "assistant" && entry.subagentBatches.length > 0 && (
          <SubagentBatchPanel
            batches={entry.subagentBatches}
            pendingApprovalIds={pendingApprovalIds}
            onReviewApproval={onReviewApproval}
          />
        )}

        {isEditingUser && onFetchEditImpact && onEditMessage ? (
          <UserMessageEditor
            messageId={msg.id}
            initialContent={msg.content}
            disabled={actionLocked}
            onFetchEditImpact={onFetchEditImpact}
            onConfirmEdit={async (id, nextContent) => {
              await onEditMessage(id, nextContent);
              onCancelEdit();
            }}
            onCancel={onCancelEdit}
          />
        ) : (
          msg.content &&
          (entry.kind === "assistant" ? (
            <div className="chat-assistant-prose msg-body-assistant">
              <MarkdownContent content={msg.content} />
            </div>
          ) : (
            <div className="chat-user-bubble msg-body-user">
              {renderUserPromptPlainText(msg.content)}
            </div>
          ))
        )}

        {entry.kind === "user" && msg.attachments && msg.attachments.length > 0 && (
          <div className="message-attachments">
            {msg.attachments.map((att) => (
              <AttachmentThumbnail
                key={att}
                attachmentPath={att}
                onFetchAttachmentPreview={onFetchAttachmentPreview}
              />
            ))}
          </div>
        )}

        {entry.kind === "user" && !isEditingUser && (
          <UserMessageActions
            messageId={msg.id}
            content={msg.content}
            editDisabled={actionLocked || !onEditMessage}
            onStartEdit={onStartEdit}
          />
        )}

        {entry.kind === "assistant" &&
          !entry.isIntermediateOnly &&
          effectiveSummary &&
          effectiveSummary.total_files > 0 && (
            <TurnChangesSummary summary={effectiveSummary} onReview={onReviewTurnDiff} />
          )}

        {entry.kind === "assistant" &&
          !entry.isIntermediateOnly &&
          onRegenerateMessage &&
          onBranchMessage && (
            <AssistantMessageActions
              messageId={msg.id}
              content={msg.content}
              hasLaterTurns={hasLaterTurns}
              regenerateDisabled={actionLocked}
              onRegenerate={onRegenerateMessage}
              onBranch={onBranchMessage}
            />
          )}
      </article>

      {compactions.map((comp) => (
        <CompactionDivider key={comp.id} compaction={comp} />
      ))}
    </Fragment>
  );
}
