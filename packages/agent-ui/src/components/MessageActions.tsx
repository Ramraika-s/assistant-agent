import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import type { EditImpactResponse } from "../types";

function copyTextFallback(text: string): void {
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.opacity = "0";
  document.body.appendChild(textarea);
  textarea.select();
  document.execCommand("copy");
  document.body.removeChild(textarea);
}

async function writeClipboardText(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    copyTextFallback(text);
    return true;
  } catch {
    try {
      copyTextFallback(text);
      return true;
    } catch {
      return false;
    }
  }
}

function CopyIcon() {
  return (
    <svg
      className="msg-action-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <rect x="9" y="9" width="13" height="13" rx="2" ry="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg
      className="msg-action-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <polyline points="20 6 9 17 4 12" />
    </svg>
  );
}

function EditIcon() {
  return (
    <svg
      className="msg-action-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <path d="M12 20h9" />
      <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4Z" />
    </svg>
  );
}

function RegenerateIcon() {
  return (
    <svg
      className="msg-action-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <polyline points="23 4 23 10 17 10" />
      <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" />
    </svg>
  );
}

function BranchIcon() {
  return (
    <svg
      className="msg-action-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      <line x1="6" y1="3" x2="6" y2="15" />
      <circle cx="18" cy="6" r="3" />
      <circle cx="6" cy="18" r="3" />
      <path d="M18 9a9 9 0 0 1-9 9" />
    </svg>
  );
}

function useCopyState(durationMs = 1500) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
    };
  }, []);

  const copy = async (text: string) => {
    const ok = await writeClipboardText(text);
    if (!ok) {
      return;
    }
    setCopied(true);
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
    }
    timerRef.current = window.setTimeout(() => {
      setCopied(false);
    }, durationMs);
  };

  return { copied, copy };
}

export function StoppedBadge() {
  return <span className="pill pill-stopped">Stopped</span>;
}

export interface UserMessageActionsProps {
  messageId: string;
  content: string;
  editDisabled?: boolean;
  onStartEdit: (messageId: string) => void;
}

export function UserMessageActions({
  messageId,
  content,
  editDisabled = false,
  onStartEdit,
}: UserMessageActionsProps) {
  const { copied, copy } = useCopyState(1500);

  return (
    <div className="msg-actions-bar" role="group" aria-label="User message actions">
      <button
        type="button"
        className="msg-action-btn"
        title="Copy message"
        onClick={() => void copy(content)}
      >
        {copied ? <CheckIcon /> : <CopyIcon />}
        <span>{copied ? "Copied" : "Copy"}</span>
      </button>
      <button
        type="button"
        className="msg-action-btn"
        title={editDisabled ? "Wait for active local model run to finish" : "Edit message and resend"}
        disabled={editDisabled}
        onClick={() => onStartEdit(messageId)}
      >
        <EditIcon />
        <span>Edit</span>
      </button>
    </div>
  );
}

export interface UserMessageEditorProps {
  messageId: string;
  initialContent: string;
  onFetchEditImpact: (messageId: string) => Promise<EditImpactResponse>;
  onConfirmEdit: (messageId: string, content: string) => Promise<void>;
  onCancel: () => void;
  disabled?: boolean;
}

export function UserMessageEditor({
  messageId,
  initialContent,
  onFetchEditImpact,
  onConfirmEdit,
  onCancel,
  disabled = false,
}: UserMessageEditorProps) {
  const [draft, setDraft] = useState(initialContent);
  const [impact, setImpact] = useState<EditImpactResponse | null>(null);
  const [impactError, setImpactError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const impactPromiseRef = useRef<Promise<EditImpactResponse> | null>(null);

  useEffect(() => {
    let active = true;
    const req = onFetchEditImpact(messageId);
    impactPromiseRef.current = req;
    req
      .then((res) => {
        if (active) {
          setImpact(res);
          setImpactError(null);
        }
      })
      .catch((err) => {
        if (active) {
          setImpactError(err instanceof Error ? err.message : String(err));
        }
      });
    return () => {
      active = false;
    };
  }, [messageId, onFetchEditImpact]);

  const executeEdit = async (trimmedContent: string) => {
    setSubmitting(true);
    setImpactError(null);
    try {
      await onConfirmEdit(messageId, trimmedContent);
    } catch (err) {
      setImpactError(err instanceof Error ? err.message : String(err));
      setSubmitting(false);
    }
  };

  const handleSaveClick = async () => {
    const trimmed = draft.trim();
    if (!trimmed || submitting || disabled) {
      return;
    }

    let resolvedImpact = impact;
    if (!resolvedImpact) {
      try {
        resolvedImpact = impactPromiseRef.current
          ? await impactPromiseRef.current
          : await onFetchEditImpact(messageId);
        setImpact(resolvedImpact);
        setImpactError(null);
      } catch (err) {
        setImpactError(err instanceof Error ? err.message : String(err));
        return;
      }
    }

    if (
      resolvedImpact.later_messages_count > 0 ||
      resolvedImpact.pending_approvals_count > 0
    ) {
      setConfirming(true);
      return;
    }

    await executeEdit(trimmed);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      if (!submitting) {
        onCancel();
      }
    } else if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
      event.preventDefault();
      void handleSaveClick();
    }
  };

  const laterCount = impact?.later_messages_count ?? 0;
  const approvalsCount = impact?.pending_approvals_count ?? 0;

  return (
    <div className="msg-edit-box">
      <label className="sr-only" htmlFor={`edit-message-${messageId}`}>
        Edit message
      </label>
      <textarea
        id={`edit-message-${messageId}`}
        name={`edit_message_${messageId}`}
        className="composer-input msg-edit-textarea"
        rows={3}
        value={draft}
        onChange={(e) => {
          setDraft(e.target.value);
          if (confirming) {
            setConfirming(false);
          }
        }}
        onKeyDown={handleKeyDown}
        disabled={submitting || disabled || confirming}
        autoFocus
      />

      {impactError && (
        <div className="msg-edit-error" role="alert">
          {impactError}
        </div>
      )}

      {confirming && impact ? (
        <div className="msg-edit-confirm-bar" role="region" aria-label="Confirm message edit impact">
          <span className="msg-edit-confirm-text">
            This will delete <strong>{laterCount}</strong> later{" "}
            {laterCount === 1 ? "message" : "messages"} and <strong>{approvalsCount}</strong>{" "}
            pending {approvalsCount === 1 ? "approval" : "approvals"} and regenerate from here.
          </span>
          <div className="msg-edit-confirm-actions">
            <button
              type="button"
              className="btn-deny btn-xs"
              disabled={submitting || disabled}
              onClick={() => void executeEdit(draft.trim())}
            >
              {submitting ? "Resending..." : "Confirm & Resend"}
            </button>
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={submitting}
              onClick={() => setConfirming(false)}
            >
              Back
            </button>
          </div>
        </div>
      ) : (
        <div className="msg-edit-actions">
          <button
            type="button"
            className="btn-primary btn-xs"
            disabled={submitting || disabled || !draft.trim()}
            onClick={() => void handleSaveClick()}
          >
            {submitting ? "Saving..." : "Save & Resend"}
          </button>
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={submitting}
            onClick={onCancel}
          >
            Cancel
          </button>
        </div>
      )}
    </div>
  );
}

export interface AssistantMessageActionsProps {
  messageId: string;
  content: string;
  hasLaterTurns: boolean;
  regenerateDisabled?: boolean;
  branchDisabled?: boolean;
  onRegenerate: (messageId: string) => Promise<void>;
  onBranch: (messageId: string) => Promise<void>;
}

export function AssistantMessageActions({
  messageId,
  content,
  hasLaterTurns,
  regenerateDisabled = false,
  branchDisabled = false,
  onRegenerate,
  onBranch,
}: AssistantMessageActionsProps) {
  const { copied, copy } = useCopyState(1500);
  const [confirmingRegen, setConfirmingRegen] = useState(false);
  const [submittingRegen, setSubmittingRegen] = useState(false);
  const [branching, setBranching] = useState(false);

  const runRegenerate = async () => {
    if (submittingRegen || regenerateDisabled) {
      return;
    }
    setSubmittingRegen(true);
    setConfirmingRegen(false);
    try {
      await onRegenerate(messageId);
    } finally {
      setSubmittingRegen(false);
    }
  };

  const handleRegenerateClick = () => {
    if (regenerateDisabled || submittingRegen || branching) {
      return;
    }
    if (hasLaterTurns) {
      setConfirmingRegen(true);
      return;
    }
    void runRegenerate();
  };

  const handleBranchClick = async () => {
    if (branchDisabled || branching || submittingRegen) {
      return;
    }
    setBranching(true);
    try {
      await onBranch(messageId);
    } finally {
      setBranching(false);
    }
  };

  return (
    <div className="msg-actions-bar" role="group" aria-label="Assistant message actions">
      <button
        type="button"
        className="msg-action-btn"
        title="Copy Markdown response"
        onClick={() => void copy(content)}
      >
        {copied ? <CheckIcon /> : <CopyIcon />}
        <span>{copied ? "Copied" : "Copy"}</span>
      </button>

      {confirmingRegen ? (
        <div className="msg-inline-confirm">
          <button
            type="button"
            className="btn-deny btn-xs"
            disabled={submittingRegen || regenerateDisabled}
            onClick={() => void runRegenerate()}
          >
            {submittingRegen ? "Regenerating..." : "Confirm Regenerate — deletes later turns"}
          </button>
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={submittingRegen}
            onClick={() => setConfirmingRegen(false)}
          >
            Cancel
          </button>
        </div>
      ) : (
        <button
          type="button"
          className="msg-action-btn"
          title={
            regenerateDisabled
              ? "Wait for active local model run to finish"
              : "Regenerate response"
          }
          disabled={regenerateDisabled || submittingRegen || branching}
          onClick={handleRegenerateClick}
        >
          <RegenerateIcon />
          <span>{submittingRegen ? "Regenerating..." : "Regenerate"}</span>
        </button>
      )}

      <button
        type="button"
        className="msg-action-btn"
        title="Branch conversation from this message"
        disabled={branchDisabled || branching || submittingRegen}
        onClick={() => void handleBranchClick()}
      >
        <BranchIcon />
        <span>{branching ? "Branching..." : "Branch"}</span>
      </button>
    </div>
  );
}
