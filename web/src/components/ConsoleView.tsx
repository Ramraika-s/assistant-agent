import {
  Fragment,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
} from "react";

import type {
  ApprovalResponse,
  CompactionRecord,
  ContextUsage,
  MessageResponse,
  ModelProfileSummary,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  UploadImageRequest,
  UploadImageResponse,
  VisionInspectResponse,
} from "../types";
import { ApprovalCard } from "./ApprovalCard";
import { PolicyBadge } from "./PolicyBadge";
import { ThinkingDropdown } from "./ThinkingDropdown";
import { ToolCallsDropdown } from "./ToolCallsDropdown";
import { VisionInspectPanel } from "./VisionInspectPanel";

interface ConsoleViewProps {
  activeSessionId: string | null;
  messages: MessageResponse[];
  toolEvents: ToolEventResponse[];
  pendingApprovals: ApprovalResponse[];
  models: ModelProfileSummary[];
  selectedProfile: string;
  onSelectProfile: (profile: string) => void;
  reasoningEffort: ThinkingLevel;
  onChangeReasoningEffort: (effort: ThinkingLevel) => void;
  sending: boolean;
  compacting?: boolean;
  contextUsage?: ContextUsage | null;
  compactions?: CompactionRecord[];
  compactionNotice?: string | null;
  onDismissCompactionNotice?: () => void;
  onCompactSession?: () => Promise<void>;
  liveReasoning: string | null;
  liveToolTrace: ToolTraceItem[];
  diagnosticError: string | null;
  onSendMessage: (content: string, attachments?: string[]) => Promise<void>;
  onResolveApproval: (approvalId: string, decision: "approved" | "denied") => Promise<void>;
  onInspectVision: (path: string, prompt?: string) => Promise<VisionInspectResponse>;
  onUploadImage: (payload: UploadImageRequest) => Promise<UploadImageResponse>;
  onFetchAttachmentPreview: (urlOrPath: string) => Promise<string>;
}

function readBlobAsBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const result = typeof reader.result === "string" ? reader.result : "";
      const b64 = result.includes(",") ? result.split(",", 2)[1] : result;
      resolve(b64);
    };
    reader.onerror = () => reject(reader.error ?? new Error("Failed to read image"));
    reader.readAsDataURL(blob);
  });
}

function AttachmentThumbnail({
  attachmentPath,
  onFetchAttachmentPreview,
}: {
  attachmentPath: string;
  onFetchAttachmentPreview: (urlOrPath: string) => Promise<string>;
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

const THINKING_OPTION_LABELS: Record<ThinkingLevel, string> = {
  low: "Thinking: Low",
  medium: "Thinking: Medium",
  high: "Thinking: High",
  off: "Thinking: Off",
  on: "Thinking: On",
};

function getThinkingOptions(model?: ModelProfileSummary): ThinkingLevel[] {
  if (!model) {
    return [];
  }
  if (model.thinking_options && model.thinking_options.length > 0) {
    return model.thinking_options;
  }
  if (model.supports_reasoning_effort) {
    return model.reasoning_efforts && model.reasoning_efforts.length > 0
      ? model.reasoning_efforts
      : ["low", "medium", "high"];
  }
  return [];
}

function formatTokenShort(tokens: number): string {
  if (tokens >= 1000) {
    const k = tokens / 1000;
    return Number.isInteger(k) ? `${k}k` : `${k.toFixed(1)}k`;
  }
  return String(tokens);
}

function CompactionDivider({ compaction }: { compaction: CompactionRecord }) {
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

export function ConsoleView({
  activeSessionId,
  messages,
  toolEvents,
  pendingApprovals,
  models,
  selectedProfile,
  onSelectProfile,
  reasoningEffort,
  onChangeReasoningEffort,
  sending,
  compacting = false,
  contextUsage = null,
  compactions = [],
  compactionNotice = null,
  onDismissCompactionNotice,
  onCompactSession,
  liveReasoning,
  liveToolTrace,
  diagnosticError,
  onSendMessage,
  onResolveApproval,
  onInspectVision,
  onUploadImage,
  onFetchAttachmentPreview,
}: ConsoleViewProps) {
  const [draft, setDraft] = useState("");
  const [visionOpen, setVisionOpen] = useState(false);
  const [attachments, setAttachments] = useState<string[]>([]);
  const [localPathDraft, setLocalPathDraft] = useState("");
  const [uploadingImage, setUploadingImage] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const visibleModels = models.filter((m) => !m.hidden_in_selector);
  const activeModel = models.find((m) => m.name === selectedProfile);
  const thinkingOptions = getThinkingOptions(activeModel);
  const resolvedThinkingValue = thinkingOptions.includes(reasoningEffort)
    ? reasoningEffort
    : (activeModel?.default_thinking ?? thinkingOptions[0] ?? reasoningEffort);
  const supportsVision = Boolean(activeModel?.supports_vision);

  const hasStructuredToolTrace = messages.some(
    (m) => Array.isArray(m.tool_trace) && m.tool_trace.length > 0,
  );
  const compactionsByMessageId = new Map<string, CompactionRecord[]>();
  for (const c of compactions) {
    const existing = compactionsByMessageId.get(c.compacted_through_message_id);
    if (existing) {
      existing.push(c);
    } else {
      compactionsByMessageId.set(c.compacted_through_message_id, [c]);
    }
  }
  const fillPct = contextUsage ? Math.round(contextUsage.fill_ratio * 100) : 0;
  const meterToneClass =
    fillPct >= 80
      ? "context-meter-pill context-meter-danger"
      : fillPct >= 65
        ? "context-meter-pill context-meter-warn"
        : "context-meter-pill context-meter-ok";

  const uploadBlob = async (blob: Blob, filename: string) => {
    const mime = blob.type;
    if (mime !== "image/png" && mime !== "image/jpeg" && mime !== "image/webp") {
      setUploadError("Only PNG, JPEG, or WEBP images are supported.");
      return;
    }
    if (attachments.length >= 4) {
      setUploadError("Maximum of 4 image attachments per message.");
      return;
    }
    setUploadingImage(true);
    setUploadError(null);
    try {
      const dataBase64 = await readBlobAsBase64(blob);
      const uploaded = await onUploadImage({
        filename,
        mime_type: mime,
        data_base64: dataBase64,
      });
      setAttachments((prev) => (prev.includes(uploaded.path) ? prev : [...prev, uploaded.path]));
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingImage(false);
    }
  };

  const handleFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) {
      return;
    }
    await uploadBlob(file, file.name);
  };

  const handlePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    if (!supportsVision || !event.clipboardData) {
      return;
    }
    for (const item of Array.from(event.clipboardData.items)) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const blob = item.getAsFile();
        if (blob) {
          event.preventDefault();
          void uploadBlob(blob, blob.name || "pasted-image.png");
          break;
        }
      }
    }
  };

  const handleAddLocalPath = () => {
    const cleaned = localPathDraft.trim();
    if (!cleaned) {
      return;
    }
    if (attachments.length >= 4) {
      setUploadError("Maximum of 4 image attachments per message.");
      return;
    }
    setUploadError(null);
    setAttachments((prev) => (prev.includes(cleaned) ? prev : [...prev, cleaned]));
    setLocalPathDraft("");
  };

  const submitDraft = async () => {
    const trimmed = draft.trim();
    if (!trimmed || sending || uploadingImage) {
      return;
    }
    const outgoingAttachments = supportsVision ? [...attachments] : [];
    setDraft("");
    if (supportsVision) {
      setAttachments([]);
    }
    setUploadError(null);
    await onSendMessage(trimmed, outgoingAttachments);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      void submitDraft();
    }
  };

  return (
    <main className="console-main">
      {diagnosticError && (
        <div className="diagnostic-banner" role="alert">
          <strong>Local Inference / Daemon Diagnostic:</strong> {diagnosticError}
        </div>
      )}

      {compactionNotice && (
        <div className="compaction-notice-banner" role="status">
          <span>{compactionNotice}</span>
          {onDismissCompactionNotice && (
            <button
              type="button"
              className="btn-ghost btn-xs"
              aria-label="Dismiss compaction notice"
              onClick={onDismissCompactionNotice}
            >
              ×
            </button>
          )}
        </div>
      )}

      <div className="timeline" aria-label="Conversation timeline">
        {!activeSessionId && messages.length === 0 ? (
          <div className="empty-state">
            <h2>Local-First Fedora Operator Console</h2>
            <p>
              Start a session or send a message below. Tier 0 read-only checks auto-run; Tier 1
              local writes and Tier 2 <code>pkexec</code> actions pause for explicit approval.
            </p>
          </div>
        ) : (
          messages.map((msg) => {
            if (msg.role === "tool") {
              if (hasStructuredToolTrace) {
                return null;
              }
              return (
                <article key={msg.id} className="msg-card msg-tool">
                  <div className="msg-header">
                    <span className="msg-role">Tool Output</span>
                  </div>
                  <pre className="mono-preview">{msg.content}</pre>
                </article>
              );
            }

            // Hide intermediate empty tool-request assistant turns when final trace is rendered
            if (
              msg.role === "assistant" &&
              hasStructuredToolTrace &&
              !msg.content.trim() &&
              Boolean(msg.tool_calls_json)
            ) {
              return null;
            }

            const msgTrace = msg.tool_trace ?? [];
            const msgCompactions = compactionsByMessageId.get(msg.id) ?? [];

            return (
              <Fragment key={msg.id}>
                <article
                  className={`msg-card ${msg.role === "user" ? "msg-user" : "msg-assistant"}`}
                >
                  <div className="msg-header">
                    <span className="msg-role">
                      {msg.role === "user" ? "Operator" : "Assistant"}
                    </span>
                  </div>

                  {msg.role === "assistant" && msg.reasoning_content && (
                    <ThinkingDropdown
                      reasoningContent={msg.reasoning_content}
                      isStreaming={false}
                    />
                  )}

                  {msg.role === "assistant" && msgTrace.length > 0 && (
                    <ToolCallsDropdown toolTrace={msgTrace} />
                  )}

                  {msg.content && <div className="msg-body">{msg.content}</div>}

                  {msg.role === "user" && msg.attachments && msg.attachments.length > 0 && (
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

                  {msg.tool_calls_json && msg.role === "assistant" && !hasStructuredToolTrace && (
                    <details className="tool-calls-raw">
                      <summary>Requested tool calls</summary>
                      <pre className="mono-preview">{msg.tool_calls_json}</pre>
                    </details>
                  )}
                </article>
                {msgCompactions.map((comp) => (
                  <CompactionDivider key={comp.id} compaction={comp} />
                ))}
              </Fragment>
            );
          })
        )}

        {sending && (
          <article className="msg-card msg-assistant msg-streaming" aria-live="polite">
            <div className="msg-header">
              <span className="msg-role">Assistant</span>
            </div>
            <ThinkingDropdown reasoningContent={liveReasoning} isStreaming={true} />
            {liveToolTrace.length > 0 && <ToolCallsDropdown toolTrace={liveToolTrace} />}
          </article>
        )}

        {!hasStructuredToolTrace && liveToolTrace.length === 0 && toolEvents.length > 0 && (
          <section className="tool-events-section" aria-label="Tool executions">
            <div className="section-heading">Policy & Tool Execution Trace</div>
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

        {pendingApprovals.map((approval) => (
          <ApprovalCard
            key={approval.id}
            approval={approval}
            onResolve={onResolveApproval}
          />
        ))}
      </div>

      {visionOpen && (
        <VisionInspectPanel
          onInspectVision={onInspectVision}
          onPrefillComposer={(text) => setDraft(text)}
          onClose={() => setVisionOpen(false)}
        />
      )}

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          void submitDraft();
        }}
      >
        {supportsVision && (
          <div className="vision-attachment-bar" aria-label="Vision image attachments">
            <div className="vision-attachment-controls">
              <label className="sr-only" htmlFor="composer-image-upload">
                Upload image
              </label>
              <input
                ref={fileInputRef}
                id="composer-image-upload"
                name="composer_image_upload"
                type="file"
                accept="image/png,image/jpeg,image/webp"
                className="sr-only"
                onChange={(e) => void handleFileChange(e)}
                disabled={sending || uploadingImage}
              />
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => fileInputRef.current?.click()}
                disabled={sending || uploadingImage}
              >
                {uploadingImage ? "Uploading..." : "Upload Image"}
              </button>

              <label className="sr-only" htmlFor="composer-attach-path">
                Attach local image path
              </label>
              <input
                id="composer-attach-path"
                name="composer_attach_path"
                type="text"
                className="text-input text-input-compact"
                placeholder="Attach local path (e.g. runtime/screenshots/shot.png)"
                value={localPathDraft}
                onChange={(e) => setLocalPathDraft(e.target.value)}
                disabled={sending || uploadingImage}
              />
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={handleAddLocalPath}
                disabled={sending || uploadingImage || !localPathDraft.trim()}
              >
                Attach Path
              </button>
            </div>

            {uploadError && (
              <div className="upload-error-text" role="status">
                {uploadError}
              </div>
            )}

            {attachments.length > 0 && (
              <div className="attachment-chips">
                {attachments.map((att) => (
                  <span key={att} className="attachment-chip">
                    <span className="attachment-chip-label">{att}</span>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove attachment ${att}`}
                      onClick={() =>
                        setAttachments((prev) => prev.filter((item) => item !== att))
                      }
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        <label className="sr-only" htmlFor="chat-composer-input">
          Message
        </label>
        <textarea
          id="chat-composer-input"
          name="chat_message"
          className="composer-input"
          rows={2}
          placeholder={
            supportsVision
              ? "Ask about the attached image or paste a screenshot... (Enter to send, Shift+Enter for newline)"
              : "Ask about systemd, journald, dnf5, disk usage, git, or rootless Podman... (Enter to send, Shift+Enter for newline)"
          }
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          onPaste={handlePaste}
          onKeyDown={handleKeyDown}
          disabled={sending}
        />
        <div className="composer-bar">
          <div className="composer-left">
            <label className="sr-only" htmlFor="composer-profile-select">
              Active model profile
            </label>
            <select
              id="composer-profile-select"
              name="composer_model_profile"
              className="select-input select-compact"
              value={selectedProfile}
              onChange={(e) => onSelectProfile(e.target.value)}
              disabled={sending}
            >
              {visibleModels.length === 0 ? (
                <option value={selectedProfile}>{selectedProfile}</option>
              ) : (
                visibleModels.map((m) => (
                  <option key={m.name} value={m.name}>
                    {m.short_label || m.display_name || m.name}
                  </option>
                ))
              )}
            </select>

            {thinkingOptions.length > 0 && (
              <div className="reasoning-control">
                <label className="sr-only" htmlFor="composer-reasoning-select">
                  Thinking level
                </label>
                <select
                  id="composer-reasoning-select"
                  name="composer_reasoning_effort"
                  className="select-input select-compact"
                  value={resolvedThinkingValue}
                  onChange={(e) => onChangeReasoningEffort(e.target.value as ThinkingLevel)}
                  disabled={sending}
                >
                  {thinkingOptions.map((opt) => (
                    <option key={opt} value={opt}>
                      {THINKING_OPTION_LABELS[opt] ?? `Thinking: ${opt}`}
                    </option>
                  ))}
                </select>
              </div>
            )}

            {contextUsage && (
              <span className={meterToneClass} aria-label="Context window usage">
                {formatTokenShort(contextUsage.prompt_tokens)} /{" "}
                {formatTokenShort(contextUsage.context_window)} · {fillPct}%
              </span>
            )}

            <button
              id="console-compact-btn"
              type="button"
              className="btn-ghost btn-xs"
              disabled={!activeSessionId || sending || compacting}
              onClick={() => void onCompactSession?.()}
            >
              {compacting ? "Compacting..." : "Compact"}
            </button>

            <button
              type="button"
              className={visionOpen ? "btn-ghost btn-xs active-toggle" : "btn-ghost btn-xs"}
              aria-expanded={visionOpen}
              onClick={() => setVisionOpen((prev) => !prev)}
            >
              Inspect Image
            </button>
            {sending && <span className="streaming-note">Running local turn...</span>}
          </div>
          <button
            type="submit"
            className="btn-primary"
            disabled={sending || uploadingImage || !draft.trim()}
          >
            {sending ? "Running..." : "Send"}
          </button>
        </div>
      </form>
    </main>
  );
}
