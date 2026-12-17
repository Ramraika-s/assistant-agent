import {
  Fragment,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
} from "react";

import { DaemonApiError } from "../lib/api";
import type {
  ApprovalResponse,
  CloneWorkspaceRepoRequest,
  CompactionRecord,
  ConnectorItem,
  ContextUsage,
  EditImpactResponse,
  MessageResponse,
  ModelProfileSummary,
  PayloadPreview,
  SkillSummaryResponse,
  SlashCommandItem,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  UploadImageRequest,
  UploadImageResponse,
  VisionInspectResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "../types";
import { ApprovalCard } from "./ApprovalCard";
import {
  ComposerAutocomplete,
  detectActiveTrigger,
  extractInlineFileConnectors,
  type AutocompleteOption,
} from "./ComposerAutocomplete";
import { DraftApprovalPreview, isDraftPreviewTool } from "./DraftApprovalPreview";
import { GitHubCloneModal } from "./GitHubCloneModal";
import { MarkdownContent } from "./MarkdownContent";
import {
  AssistantMessageActions,
  StoppedBadge,
  UserMessageActions,
  UserMessageEditor,
} from "./MessageActions";
import { PolicyBadge } from "./PolicyBadge";
import { ModelPicker } from "./ModelPicker";
import { ThinkingDropdown } from "./ThinkingDropdown";
import { ToolCallsDropdown } from "./ToolCallsDropdown";
import { VisionInspectPanel } from "./VisionInspectPanel";
import { useSpeechRecognition } from "../hooks/useSpeechRecognition";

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
  liveContent?: string;
  stopping?: boolean;
  onStopRun?: (sessionId?: string) => Promise<void>;
  localGpuBusyNotice?: {
    activeSessionId: string;
    activeSessionTitle?: string | null;
    activeRunId?: string | null;
  } | null;
  onJumpToSession?: (sessionId: string) => void;
  onFetchEditImpact?: (messageId: string) => Promise<EditImpactResponse>;
  onEditMessage?: (messageId: string, content: string) => Promise<void>;
  onRegenerateMessage?: (messageId: string) => Promise<void>;
  onBranchMessage?: (messageId: string) => Promise<void>;
  diagnosticError: string | null;
  onSendMessage: (
    content: string,
    attachments?: string[],
    options?: { activeSkills?: string[]; connectors?: string[] },
  ) => Promise<void>;
  onResolveApproval: (
    approvalId: string,
    decision: "approved" | "denied",
    options?: { send_pin?: string; payload_sha256?: string; approved_by?: string },
  ) => Promise<void>;
  onInspectVision: (path: string, prompt?: string) => Promise<VisionInspectResponse>;
  onUploadImage: (payload: UploadImageRequest) => Promise<UploadImageResponse>;
  onFetchAttachmentPreview: (urlOrPath: string) => Promise<string>;
  workspaceAttachments?: WorkspaceAttachmentResponse[];
  workspaceRepos?: WorkspaceRepoResponse[];
  onUploadWorkspaceFile?: (file: File) => Promise<void>;
  onDeleteWorkspaceAttachment?: (attachmentId: string) => Promise<void>;
  onCloneWorkspaceRepo?: (
    payload: Omit<CloneWorkspaceRepoRequest, "session_id">,
  ) => Promise<WorkspaceRepoResponse>;
  onUnshallowWorkspaceRepo?: (repoId: string) => Promise<void>;
  onDetachWorkspaceRepo?: (repoId: string) => Promise<void>;
  onDeleteWorkspaceRepo?: (repoId: string) => Promise<void>;
  availableSkills?: SkillSummaryResponse[];
  connectors?: ConnectorItem[];
  slashCommands?: SlashCommandItem[];
  pinnedSkills?: string[];
  onUpdatePinnedSkills?: (nextSlugs: string[]) => Promise<void>;
  connectorWarnings?: string[];
  onDismissConnectorWarnings?: () => void;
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

function formatSizeShort(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "0 B";
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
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
  const preview = approval.payload_preview as Partial<PayloadPreview> | Record<string, unknown> | null | undefined;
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

function Tier3ApprovalCard({
  approval,
  onResolve,
  onRequestChanges,
}: {
  approval: ApprovalResponse;
  onResolve: (
    approvalId: string,
    decision: "approved" | "denied",
    options?: { send_pin?: string; payload_sha256?: string; approved_by?: string },
  ) => Promise<void>;
  onRequestChanges?: (approval: ApprovalResponse) => void;
}) {
  const [sendPin, setSendPin] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [shaExpanded, setShaExpanded] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isDraftCard = isDraftPreviewTool(approval.tool_name);
  const { summaryFields, fullSha256, shortFingerprint } = extractPayloadSummary(approval);
  const summaryEntries = Object.entries(summaryFields);
  const pinValid = sendPin.length >= 6 && Boolean(sendPin.trim());

  const handleApproveAndSend = async () => {
    if (submitting || !pinValid) {
      return;
    }
    const pinToSend = sendPin;
    setSendPin("");
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onResolve(approval.id, "approved", {
        send_pin: pinToSend,
        ...(fullSha256 ? { payload_sha256: fullSha256 } : {}),
      });
    } catch (err) {
      if (err instanceof DaemonApiError) {
        if (err.status === 403 && err.code === "invalid_send_pin") {
          const attemptsNote =
            err.remaining_attempts !== null && !err.detail.toLowerCase().includes("attempt")
              ? ` (${err.remaining_attempts} attempt(s) remaining)`
              : "";
          setErrorMsg(`${err.detail}${attemptsNote}`);
        } else if (err.status === 429 || err.code === "send_pin_locked") {
          const retryNote =
            err.retry_after_seconds !== null && !err.detail.includes(`${err.retry_after_seconds}`)
              ? ` Retry in ${err.retry_after_seconds}s.`
              : "";
          setErrorMsg(`${err.detail}${retryNote}`);
        } else {
          setErrorMsg(err.detail);
        }
      } else {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setSubmitting(false);
    }
  };

  const handleReject = async () => {
    if (submitting) {
      return;
    }
    setSendPin("");
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onResolve(approval.id, "denied", {
        ...(fullSha256 ? { payload_sha256: fullSha256 } : {}),
      });
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleRequestChanges = async () => {
    if (submitting) {
      return;
    }
    setSendPin("");
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onResolve(approval.id, "denied", {
        approved_by: "web-ui: User requested changes to draft",
        ...(fullSha256 ? { payload_sha256: fullSha256 } : {}),
      });
      onRequestChanges?.(approval);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <section
      className="approval-card approval-tier3"
      aria-label={`Pending Tier 3 external send approval for ${approval.tool_name}`}
    >
      <div className="approval-header">
        <div className="approval-title-group">
          <span className="approval-kicker approval-kicker-tier3">External Send Authorization</span>
          <code className="tool-name">{approval.tool_name}</code>
        </div>
        <span className="badge badge-tier3">Tier 3 · External Send / Write</span>
      </div>

      <div className="tier3-fingerprint-bar">
        <span className="sha-fingerprint-pill">
          SHA-256 Fingerprint: <code>{shortFingerprint || "unavailable"}</code>
        </span>
        {fullSha256 && (
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-expanded={shaExpanded}
            onClick={() => setShaExpanded((prev) => !prev)}
          >
            {shaExpanded ? "Hide Full SHA-256" : "Inspect Full SHA-256"}
          </button>
        )}
      </div>

      {shaExpanded && fullSha256 && (
        <pre className="mono-preview sha-full-pre" aria-label="Full SHA-256 payload digest">
          {fullSha256}
        </pre>
      )}

      {isDraftCard ? (
        <DraftApprovalPreview approval={approval} showRawDrawer={true} />
      ) : (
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
      )}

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
          value={sendPin}
          onChange={(e) => setSendPin(e.target.value)}
          disabled={submitting}
        />
      </div>

      {errorMsg && (
        <div className="status-banner status-err tier3-security-alert" role="alert">
          {errorMsg}
        </div>
      )}

      <div className="approval-actions">
        <button
          type="button"
          className="btn-approve"
          disabled={submitting || !pinValid}
          onClick={() => void handleApproveAndSend()}
        >
          {submitting ? "Verifying & Sending..." : "Approve & Send"}
        </button>
        {isDraftCard && (
          <button
            type="button"
            className="btn-ghost"
            disabled={submitting}
            onClick={() => void handleRequestChanges()}
          >
            Request Changes
          </button>
        )}
        <button
          type="button"
          className="btn-deny"
          disabled={submitting}
          onClick={() => void handleReject()}
        >
          Reject
        </button>
      </div>
    </section>
  );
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

function normalizeToolName(rawName: string): string {
  const trimmed = rawName.trim();
  if (!trimmed) {
    return "tool";
  }
  const sepIdx = trimmed.indexOf("__");
  if (sepIdx > 0) {
    return `${trimmed.slice(0, sepIdx)}.${trimmed.slice(sepIdx + 2)}`;
  }
  return trimmed;
}

function parseJsonSafe(raw: string | null | undefined): unknown {
  if (!raw || !raw.trim()) {
    return null;
  }
  try {
    return JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
}

interface TimelineEntry {
  key: string;
  kind: "user" | "assistant";
  message: MessageResponse;
  toolTrace: ToolTraceItem[];
  reasoningContent: string | null;
  foldedMessageIds: string[];
  isIntermediateOnly: boolean;
}

function buildTimelineEntries(messages: MessageResponse[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  let pendingCalls: ToolTraceItem[] = [];
  let pendingReasonings: string[] = [];
  let foldedIds: string[] = [];
  let lastIntermediateStub: MessageResponse | null = null;

  const flushIntermediate = () => {
    if (
      pendingCalls.length === 0 &&
      pendingReasonings.length === 0 &&
      !lastIntermediateStub
    ) {
      return;
    }
    const anchor = lastIntermediateStub ?? {
      id: `folded-${foldedIds[0] ?? entries.length}`,
      session_id: "",
      role: "assistant",
      content: "",
      reasoning_content: null,
      tool_calls_json: null,
      created_at: "",
    };
    entries.push({
      key: anchor.id,
      kind: "assistant",
      message: anchor,
      toolTrace: pendingCalls,
      reasoningContent:
        pendingReasonings.length > 0 ? pendingReasonings.join("\n\n") : null,
      foldedMessageIds: [...foldedIds],
      isIntermediateOnly: true,
    });
    pendingCalls = [];
    pendingReasonings = [];
    foldedIds = [];
    lastIntermediateStub = null;
  };

  for (const msg of messages) {
    if (msg.role === "user") {
      flushIntermediate();
      entries.push({
        key: msg.id,
        kind: "user",
        message: msg,
        toolTrace: [],
        reasoningContent: null,
        foldedMessageIds: [msg.id],
        isIntermediateOnly: false,
      });
      continue;
    }

    if (msg.role === "tool") {
      foldedIds.push(msg.id);
      const meta = parseJsonSafe(msg.tool_calls_json);
      const metaObj =
        meta && typeof meta === "object" && !Array.isArray(meta)
          ? (meta as Record<string, unknown>)
          : null;
      const toolCallId =
        typeof metaObj?.tool_call_id === "string" ? metaObj.tool_call_id : "";
      const rawName =
        typeof metaObj?.name === "string" ? metaObj.name : "tool";

      let matched = toolCallId
        ? pendingCalls.find((c) => c.call_id === toolCallId)
        : undefined;
      if (!matched) {
        matched = pendingCalls.find((c) => c.output === null);
      }
      if (matched) {
        matched.output = msg.content;
        if (matched.status === "running" || matched.status === "pending") {
          matched.status = "completed";
        }
      } else {
        pendingCalls.push({
          call_id: toolCallId || msg.id,
          tool_name: normalizeToolName(rawName),
          arguments: {},
          output: msg.content,
          tier: "pending",
          decision: "pending",
          duration_ms: null,
          status: "completed",
        });
      }
      continue;
    }

    const isIntermediateStub =
      msg.role === "assistant" &&
      Boolean(msg.tool_calls_json && msg.tool_calls_json.trim());

    if (isIntermediateStub) {
      foldedIds.push(msg.id);
      lastIntermediateStub = msg;
      if (msg.reasoning_content && msg.reasoning_content.trim()) {
        pendingReasonings.push(msg.reasoning_content.trim());
      }
      if (Array.isArray(msg.tool_trace) && msg.tool_trace.length > 0) {
        for (const item of msg.tool_trace) {
          pendingCalls.push({ ...item });
        }
      } else {
        const parsedCalls = parseJsonSafe(msg.tool_calls_json);
        if (Array.isArray(parsedCalls)) {
          parsedCalls.forEach((rawCall, idx) => {
            if (!rawCall || typeof rawCall !== "object") {
              return;
            }
            const callObj = rawCall as Record<string, unknown>;
            const fnObj =
              callObj.function && typeof callObj.function === "object"
                ? (callObj.function as Record<string, unknown>)
                : null;
            const callId =
              typeof callObj.id === "string"
                ? callObj.id
                : typeof callObj.call_id === "string"
                  ? callObj.call_id
                  : `${msg.id}-call-${idx}`;
            const rawName =
              typeof fnObj?.name === "string"
                ? fnObj.name
                : typeof callObj.tool_name === "string"
                  ? callObj.tool_name
                  : typeof callObj.name === "string"
                    ? callObj.name
                    : "tool";
            const rawArgs = fnObj?.arguments ?? callObj.arguments ?? {};
            const parsedArgs =
              typeof rawArgs === "string" ? (parseJsonSafe(rawArgs) ?? rawArgs) : rawArgs;
            pendingCalls.push({
              call_id: callId,
              tool_name: normalizeToolName(rawName),
              arguments: parsedArgs,
              output: null,
              tier: "pending",
              decision: "pending",
              duration_ms: null,
              status: "completed",
            });
          });
        }
      }
      continue;
    }

    // Final (or stopped) assistant response
    const authoritativeTrace =
      Array.isArray(msg.tool_trace) && msg.tool_trace.length > 0
        ? msg.tool_trace
        : pendingCalls;
    const effectiveReasoning =
      msg.reasoning_content && msg.reasoning_content.trim()
        ? msg.reasoning_content
        : pendingReasonings.length > 0
          ? pendingReasonings.join("\n\n")
          : null;
    foldedIds.push(msg.id);
    entries.push({
      key: msg.id,
      kind: "assistant",
      message: msg,
      toolTrace: authoritativeTrace,
      reasoningContent: effectiveReasoning,
      foldedMessageIds: [...foldedIds],
      isIntermediateOnly: false,
    });
    pendingCalls = [];
    pendingReasonings = [];
    foldedIds = [];
    lastIntermediateStub = null;
  }

  flushIntermediate();
  return entries;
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
  liveContent = "",
  stopping = false,
  onStopRun,
  localGpuBusyNotice = null,
  onJumpToSession,
  onFetchEditImpact,
  onEditMessage,
  onRegenerateMessage,
  onBranchMessage,
  diagnosticError,
  onSendMessage,
  onResolveApproval,
  onInspectVision,
  onUploadImage,
  onFetchAttachmentPreview,
  workspaceAttachments = [],
  workspaceRepos = [],
  onUploadWorkspaceFile,
  onDeleteWorkspaceAttachment,
  onCloneWorkspaceRepo,
  onUnshallowWorkspaceRepo,
  onDetachWorkspaceRepo,
  onDeleteWorkspaceRepo,
  availableSkills = [],
  connectors = [],
  slashCommands = [],
  pinnedSkills = [],
  onUpdatePinnedSkills,
  connectorWarnings = [],
  onDismissConnectorWarnings,
}: ConsoleViewProps) {
  const [draft, setDraft] = useState("");
  const [cursorPos, setCursorPos] = useState(0);
  const [highlightedIndex, setHighlightedIndex] = useState(0);
  const [dismissedTriggerKey, setDismissedTriggerKey] = useState<string | null>(null);
  const [activeSkills, setActiveSkills] = useState<string[]>([]);
  const [activeConnectors, setActiveConnectors] = useState<string[]>([]);
  const [pinningSlug, setPinningSlug] = useState<string | null>(null);
  const [visionOpen, setVisionOpen] = useState(false);
  const [attachments, setAttachments] = useState<string[]>([]);
  const [localPathDraft, setLocalPathDraft] = useState("");
  const [uploadingImage, setUploadingImage] = useState(false);
  const [uploadingWorkspaceFile, setUploadingWorkspaceFile] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [plusMenuOpen, setPlusMenuOpen] = useState(false);
  const [cloneModalOpen, setCloneModalOpen] = useState(false);
  const [confirmDeleteAttId, setConfirmDeleteAttId] = useState<string | null>(null);
  const [confirmDeleteRepoId, setConfirmDeleteRepoId] = useState<string | null>(null);
  const [expandedTreeRepoId, setExpandedTreeRepoId] = useState<string | null>(null);
  const [busyRepoId, setBusyRepoId] = useState<string | null>(null);
  const [changeRequestNote, setChangeRequestNote] = useState<string | null>(null);
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const composerInputRef = useRef<HTMLTextAreaElement | null>(null);
  const pendingSelectionRef = useRef<number | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const workspaceFileInputRef = useRef<HTMLInputElement | null>(null);
  const plusImageInputRef = useRef<HTMLInputElement | null>(null);
  const plusMenuRef = useRef<HTMLDivElement | null>(null);
  const dictationBaseDraftRef = useRef<string>("");

  const stt = useSpeechRecognition({
    onTranscript: ({ combinedText }) => {
      const base = dictationBaseDraftRef.current;
      const sep = base && combinedText && !/\s$/.test(base) ? " " : "";
      const nextDraft = `${base}${sep}${combinedText}`;
      setDraft(nextDraft);
      setCursorPos(nextDraft.length);
    },
  });

  useEffect(() => {
    setEditingMessageId(null);
  }, [activeSessionId]);

  useEffect(() => {
    if (!plusMenuOpen) {
      return;
    }
    const onDocMouseDown = (event: MouseEvent) => {
      if (plusMenuRef.current && !plusMenuRef.current.contains(event.target as Node)) {
        setPlusMenuOpen(false);
      }
    };
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setPlusMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocMouseDown);
    document.addEventListener("keydown", onDocKeyDown);
    return () => {
      document.removeEventListener("mousedown", onDocMouseDown);
      document.removeEventListener("keydown", onDocKeyDown);
    };
  }, [plusMenuOpen]);

  const activeModel = models.find((m) => m.name === selectedProfile);
  const currentModelPool = activeModel
    ? (activeModel.resource_pool ?? (activeModel.is_cloud ? "cloud_api" : "local_gpu"))
    : selectedProfile.startsWith("cloud:")
      ? "cloud_api"
      : "local_gpu";
  const isCloudModel = Boolean(activeModel?.is_cloud || selectedProfile.startsWith("cloud:"));
  const thinkingOptions = isCloudModel ? [] : getThinkingOptions(activeModel);
  const resolvedThinkingValue = thinkingOptions.includes(reasoningEffort)
    ? reasoningEffort
    : (activeModel?.default_thinking ?? thinkingOptions[0] ?? reasoningEffort);
  const supportsVision = Boolean(activeModel?.supports_vision);
  const effectiveLocalGpuBusyNotice =
    currentModelPool === "local_gpu" ? localGpuBusyNotice : null;
  const localGpuLocked = Boolean(effectiveLocalGpuBusyNotice);
  const actionLocked = sending || localGpuLocked;

  const timelineEntries = buildTimelineEntries(messages);
  const hasStructuredToolTrace = timelineEntries.some((entry) => entry.toolTrace.length > 0);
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

  const handleWorkspaceFileChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file || !onUploadWorkspaceFile) {
      return;
    }
    setUploadingWorkspaceFile(true);
    setUploadError(null);
    try {
      await onUploadWorkspaceFile(file);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingWorkspaceFile(false);
    }
  };

  const handlePlusImageChange = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) {
      return;
    }
    if (supportsVision) {
      await uploadBlob(file, file.name);
      return;
    }
    if (!onUploadWorkspaceFile) {
      return;
    }
    setUploadingWorkspaceFile(true);
    setUploadError(null);
    try {
      await onUploadWorkspaceFile(file);
    } catch (err) {
      setUploadError(err instanceof Error ? err.message : String(err));
    } finally {
      setUploadingWorkspaceFile(false);
    }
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

  const activeTrigger = detectActiveTrigger(draft, cursorPos);
  const triggerKey = activeTrigger
    ? `${activeTrigger.trigger}:${activeTrigger.start}:${activeTrigger.query}`
    : null;

  const autocompleteOptions: AutocompleteOption[] = (() => {
    if (!activeTrigger) {
      return [];
    }
    const q = activeTrigger.query.trim().toLowerCase();
    if (activeTrigger.trigger === "/") {
      const cmdOpts: AutocompleteOption[] = slashCommands
        .filter(
          (cmd) =>
            !q ||
            cmd.name.toLowerCase().includes(q) ||
            cmd.command.toLowerCase().includes(q) ||
            cmd.description.toLowerCase().includes(q),
        )
        .map((cmd) => ({
          id: cmd.name,
          key: `cmd:${cmd.name}`,
          label: cmd.command,
          badge: "Command",
          badgeTone: "command",
          description: cmd.description,
          kind: "command",
          argumentHint: cmd.argument_hint,
          command: cmd.command,
        }));
      const skillOpts: AutocompleteOption[] = availableSkills
        .filter((s) => s.enabled && !s.parse_error)
        .filter(
          (s) =>
            !q ||
            s.slug.toLowerCase().includes(q) ||
            s.name.toLowerCase().includes(q) ||
            s.description.toLowerCase().includes(q),
        )
        .map((s) => ({
          id: s.slug,
          key: `skill:${s.slug}`,
          label: `/${s.slug}`,
          badge: "Skill",
          badgeTone: "skill",
          description: s.description,
          kind: "skill",
          argumentHint: s.argument_hint,
          slug: s.slug,
        }));
      return [...cmdOpts, ...skillOpts];
    }

    return connectors
      .filter(
        (c) =>
          !q ||
          c.id.toLowerCase().includes(q) ||
          c.mention.toLowerCase().includes(q) ||
          c.label.toLowerCase().includes(q) ||
          c.description.toLowerCase().includes(q),
      )
      .map((c) => ({
        id: c.id,
        key: `conn:${c.id}`,
        label: c.mention,
        badge: c.kind === "mcp" ? `MCP · ${c.tool_count} tools` : "Built-in",
        badgeTone: c.kind === "mcp" ? "mcp" : "builtin",
        description: c.description,
        kind: "connector",
        requiresArgument: c.requires_argument,
        argumentHint: c.argument_hint,
        connectorId: c.id,
      }));
  })();

  const autocompleteOpen =
    Boolean(activeTrigger) &&
    autocompleteOptions.length > 0 &&
    dismissedTriggerKey !== triggerKey;

  useEffect(() => {
    setHighlightedIndex(0);
  }, [triggerKey]);

  useLayoutEffect(() => {
    if (pendingSelectionRef.current === null) {
      return;
    }
    const pos = pendingSelectionRef.current;
    pendingSelectionRef.current = null;
    const el = composerInputRef.current;
    if (el) {
      el.focus();
      el.setSelectionRange(pos, pos);
    }
  }, [draft]);

  useEffect(() => {
    if (!autocompleteOpen) {
      return;
    }
    const onDocKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        setDismissedTriggerKey(triggerKey);
      }
    };
    document.addEventListener("keydown", onDocKeyDown);
    return () => document.removeEventListener("keydown", onDocKeyDown);
  }, [autocompleteOpen, triggerKey]);

  const stripTriggerToken = (start: number, end: number, replacement = ""): string => {
    const before = draft.slice(0, start);
    const after = draft.slice(end);
    const combined = `${before}${replacement}${after}`;
    return replacement ? combined : combined.replace(/[ \t]{2,}/g, " ").replace(/^\s+/, "");
  };

  const handleSelectAutocomplete = (opt: AutocompleteOption) => {
    if (!activeTrigger) {
      return;
    }
    const { start, end } = activeTrigger;
    let nextDraft = draft;
    let nextCursor = start;

    if (opt.kind === "command" && opt.command) {
      const insertText = `${opt.command} `;
      nextDraft = `${draft.slice(0, start)}${insertText}${draft.slice(end)}`;
      nextCursor = start + insertText.length;
    } else if (opt.kind === "skill" && opt.slug) {
      const slug = opt.slug;
      if (!pinnedSkills.includes(slug)) {
        setActiveSkills((prev) => (prev.includes(slug) ? prev : [...prev, slug]));
      }
      nextDraft = stripTriggerToken(start, end);
      nextCursor = Math.min(start, nextDraft.length);
    } else if (opt.kind === "connector" && opt.connectorId) {
      if (opt.requiresArgument) {
        const insertText = `@${opt.connectorId}:`;
        nextDraft = `${draft.slice(0, start)}${insertText}${draft.slice(end)}`;
        nextCursor = start + insertText.length;
      } else {
        const cid = opt.connectorId;
        setActiveConnectors((prev) => (prev.includes(cid) ? prev : [...prev, cid]));
        nextDraft = stripTriggerToken(start, end);
        nextCursor = Math.min(start, nextDraft.length);
      }
    }

    pendingSelectionRef.current = nextCursor;
    setDraft(nextDraft);
    setCursorPos(nextCursor);
    setDismissedTriggerKey(null);
  };

  const handleTriggerButtonClick = (char: "/" | "@") => {
    const needsSpace = draft.length > 0 && !/\s$/.test(draft);
    const nextDraft = `${draft}${needsSpace ? " " : ""}${char}`;
    const nextCursor = nextDraft.length;
    pendingSelectionRef.current = nextCursor;
    setDraft(nextDraft);
    setCursorPos(nextCursor);
    setDismissedTriggerKey(null);
  };

  const handlePinSkill = async (slug: string) => {
    if (!onUpdatePinnedSkills || pinningSlug) {
      return;
    }
    setPinningSlug(slug);
    try {
      const next = pinnedSkills.includes(slug) ? pinnedSkills : [...pinnedSkills, slug];
      await onUpdatePinnedSkills(next);
      setActiveSkills((prev) => prev.filter((item) => item !== slug));
    } finally {
      setPinningSlug(null);
    }
  };

  const handleUnpinSkill = async (slug: string) => {
    if (!onUpdatePinnedSkills || pinningSlug) {
      return;
    }
    setPinningSlug(slug);
    try {
      await onUpdatePinnedSkills(pinnedSkills.filter((item) => item !== slug));
    } finally {
      setPinningSlug(null);
    }
  };

  const submitDraft = async () => {
    const trimmed = draft.trim();
    if (!trimmed || sending || uploadingImage || localGpuLocked) {
      return;
    }
    if (stt.isListening) {
      stt.stop();
    }
    dictationBaseDraftRef.current = "";
    const { cleanedText, fileConnectors } = extractInlineFileConnectors(trimmed);
    const outgoingConnectors = [...activeConnectors];
    for (const fc of fileConnectors) {
      if (!outgoingConnectors.includes(fc)) {
        outgoingConnectors.push(fc);
      }
    }
    const outgoingSkills = [...activeSkills];
    const outgoingAttachments = supportsVision ? [...attachments] : [];
    setDraft("");
    setCursorPos(0);
    setActiveSkills([]);
    setActiveConnectors([]);
    setDismissedTriggerKey(null);
    if (supportsVision) {
      setAttachments([]);
    }
    setUploadError(null);
    setChangeRequestNote(null);
    await onSendMessage(cleanedText, outgoingAttachments, {
      activeSkills: outgoingSkills,
      connectors: outgoingConnectors,
    });
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (autocompleteOpen) {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        setHighlightedIndex((prev) => (prev + 1) % autocompleteOptions.length);
        return;
      }
      if (event.key === "ArrowUp") {
        event.preventDefault();
        setHighlightedIndex(
          (prev) => (prev - 1 + autocompleteOptions.length) % autocompleteOptions.length,
        );
        return;
      }
      if (event.key === "Tab" || (event.key === "Enter" && !event.shiftKey)) {
        event.preventDefault();
        const chosen = autocompleteOptions[highlightedIndex] ?? autocompleteOptions[0];
        if (chosen) {
          handleSelectAutocomplete(chosen);
        }
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        setDismissedTriggerKey(triggerKey);
        return;
      }
    }

    if (event.key === " ") {
      const pos = event.currentTarget.selectionStart ?? draft.length;
      const before = draft.slice(0, pos);
      const match = before.match(/(^|\s)@file:([^\s]+)$/);
      if (match) {
        event.preventDefault();
        const fileToken = `file:${match[2]}`;
        setActiveConnectors((prev) => (prev.includes(fileToken) ? prev : [...prev, fileToken]));
        const tokenStart = pos - `@file:${match[2]}`.length;
        const nextDraft = `${draft.slice(0, tokenStart)}${draft.slice(pos)}`.replace(
          /^\s+/,
          "",
        );
        const nextCursor = Math.min(tokenStart, nextDraft.length);
        setDraft(nextDraft);
        setCursorPos(nextCursor);
        return;
      }
    }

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

      {connectorWarnings.length > 0 && (
        <div className="connector-warnings-banner" role="status">
          <div>
            <strong>Connector Notice:</strong> {connectorWarnings.join(" · ")}
          </div>
          {onDismissConnectorWarnings && (
            <button
              type="button"
              className="btn-ghost btn-xs"
              aria-label="Dismiss connector warnings"
              onClick={onDismissConnectorWarnings}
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
          timelineEntries.map((entry, idx) => {
            const msg = entry.message;
            const msgCompactions = entry.foldedMessageIds.flatMap(
              (fid) => compactionsByMessageId.get(fid) ?? [],
            );
            const isEditingUser =
              entry.kind === "user" &&
              editingMessageId === msg.id &&
              Boolean(onFetchEditImpact && onEditMessage);
            const hasLaterMessages = timelineEntries
              .slice(idx + 1)
              .some((later) => later.kind === "user" || !later.isIntermediateOnly);
            const hasLaterTurns = hasLaterMessages || pendingApprovals.length > 0;

            return (
              <Fragment key={entry.key}>
                <article
                  className={`msg-card ${entry.kind === "user" ? "msg-user" : "msg-assistant"} ${
                    entry.isIntermediateOnly ? "msg-assistant-intermediate" : ""
                  }`}
                >
                  <div className="msg-header">
                    <span className="msg-role">
                      {entry.kind === "user" ? "Operator" : "Assistant"}
                    </span>
                    {entry.kind === "assistant" && msg.stopped && <StoppedBadge />}
                    {entry.isIntermediateOnly && (
                      <span className="pill pill-neutral">Tool Step</span>
                    )}
                  </div>

                  {entry.kind === "assistant" && entry.reasoningContent && (
                    <ThinkingDropdown
                      reasoningContent={entry.reasoningContent}
                      isStreaming={false}
                    />
                  )}

                  {entry.kind === "assistant" && entry.toolTrace.length > 0 && (
                    <ToolCallsDropdown toolTrace={entry.toolTrace} />
                  )}

                  {isEditingUser && onFetchEditImpact && onEditMessage ? (
                    <UserMessageEditor
                      messageId={msg.id}
                      initialContent={msg.content}
                      disabled={actionLocked}
                      onFetchEditImpact={onFetchEditImpact}
                      onConfirmEdit={async (id, nextContent) => {
                        await onEditMessage(id, nextContent);
                        setEditingMessageId(null);
                      }}
                      onCancel={() => setEditingMessageId(null)}
                    />
                  ) : (
                    msg.content &&
                    (entry.kind === "assistant" ? (
                      <div className="msg-body msg-body-assistant">
                        <MarkdownContent content={msg.content} />
                      </div>
                    ) : (
                      <div className="msg-body msg-body-user">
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
                      onStartEdit={(id) => setEditingMessageId(id)}
                    />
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
              <span className="pill pill-generating">Generating...</span>
            </div>
            <ThinkingDropdown reasoningContent={liveReasoning} isStreaming={true} />
            {liveToolTrace.length > 0 && <ToolCallsDropdown toolTrace={liveToolTrace} />}
            {liveContent && (
              <div className="msg-body msg-body-assistant">
                <MarkdownContent content={liveContent} />
              </div>
            )}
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

        {pendingApprovals.map((approval) => {
          const handleDraftChangeRequest = (reqApproval: ApprovalResponse) => {
            setChangeRequestNote(
              `Changes requested for ${reqApproval.tool_name} — describe the edits below to generate a revised draft.`,
            );
            composerInputRef.current?.focus();
          };
          return approval.requires_send_pin || approval.policy_tier === "tier_3_external_send" ? (
            <Tier3ApprovalCard
              key={approval.id}
              approval={approval}
              onResolve={onResolveApproval}
              onRequestChanges={handleDraftChangeRequest}
            />
          ) : (
            <ApprovalCard
              key={approval.id}
              approval={approval}
              onResolve={onResolveApproval}
              onRequestChanges={handleDraftChangeRequest}
            />
          );
        })}
      </div>

      {visionOpen && (
        <VisionInspectPanel
          onInspectVision={onInspectVision}
          onPrefillComposer={(text) => setDraft(text)}
          onClose={() => setVisionOpen(false)}
        />
      )}

      {changeRequestNote && (
        <div className="change-request-banner" role="status">
          <span>{changeRequestNote}</span>
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Dismiss change request notice"
            onClick={() => setChangeRequestNote(null)}
          >
            ×
          </button>
        </div>
      )}

      {effectiveLocalGpuBusyNotice && (
        <div className="local-gpu-busy-banner" role="status">
          <div className="local-gpu-busy-text">
            <strong>Local model busy:</strong> Another chat
            {effectiveLocalGpuBusyNotice.activeSessionTitle
              ? ` (“${effectiveLocalGpuBusyNotice.activeSessionTitle}”)`
              : ""}{" "}
            is currently using the local model.
          </div>
          <div className="local-gpu-busy-actions">
            {onJumpToSession && (
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => onJumpToSession(effectiveLocalGpuBusyNotice.activeSessionId)}
              >
                Jump to Active Chat
              </button>
            )}
            {onStopRun && (
              <button
                type="button"
                className="btn-deny btn-xs"
                disabled={stopping}
                onClick={() => void onStopRun(effectiveLocalGpuBusyNotice.activeSessionId)}
              >
                {stopping ? "Stopping..." : "Stop Active Run"}
              </button>
            )}
          </div>
        </div>
      )}

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          void submitDraft();
        }}
      >
        <label className="sr-only" htmlFor="console-workspace-file-input">
          Upload workspace file
        </label>
        <input
          ref={workspaceFileInputRef}
          id="console-workspace-file-input"
          name="workspace_file"
          type="file"
          accept=".pdf,.docx,.xlsx,.xlsm,.csv,.tsv,.md,.txt,.json,.yaml,.yml,.toml,.py,.ts,.tsx,.js,.jsx,.html,.css,.sh,.sql,.xml,.ini,.cfg,.log,.rs,.go,.c,.cpp,.h,.java,.rb,image/*"
          className="sr-only"
          onChange={(e) => void handleWorkspaceFileChange(e)}
          disabled={sending || uploadingWorkspaceFile}
        />

        <label className="sr-only" htmlFor="console-plus-image-input">
          Attach image via plus menu
        </label>
        <input
          ref={plusImageInputRef}
          id="console-plus-image-input"
          name="plus_image_file"
          type="file"
          accept="image/*"
          className="sr-only"
          onChange={(e) => void handlePlusImageChange(e)}
          disabled={sending || uploadingImage || uploadingWorkspaceFile}
        />

        {(workspaceAttachments.length > 0 || workspaceRepos.length > 0) && (
          <div className="workspace-chips-strip" aria-label="Session workspace attachments and repos">
            {workspaceAttachments.map((att) => {
              const isConfirming = confirmDeleteAttId === att.id;
              return (
                <div key={att.id} className="workspace-chip">
                  <span className="pill pill-neutral">{att.file_type.toUpperCase()}</span>
                  <span className="workspace-chip-name" title={att.abs_path}>
                    {att.filename}
                  </span>
                  <span className="workspace-chip-meta">{formatSizeShort(att.size_bytes)}</span>
                  {att.parse_error && (
                    <span className="pill pill-err" title={att.parse_error}>
                      Parse Error
                    </span>
                  )}
                  {onDeleteWorkspaceAttachment &&
                    (isConfirming ? (
                      <>
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          onClick={() => {
                            setConfirmDeleteAttId(null);
                            void onDeleteWorkspaceAttachment(att.id);
                          }}
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setConfirmDeleteAttId(null)}
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="attachment-chip-remove"
                        aria-label={`Delete workspace file ${att.filename}`}
                        onClick={() => setConfirmDeleteAttId(att.id)}
                      >
                        ×
                      </button>
                    ))}
                </div>
              );
            })}

            {workspaceRepos.map((repo) => {
              const isConfirming = confirmDeleteRepoId === repo.id;
              const isTreeOpen = expandedTreeRepoId === repo.id;
              const isBusy = busyRepoId === repo.id;
              return (
                <div key={repo.id} className="workspace-chip workspace-chip-repo">
                  <div className="workspace-repo-row">
                    <span className={`pill ${repo.is_full_clone ? "pill-ok" : "pill-amber"}`}>
                      {repo.is_full_clone ? "full" : "shallow"}
                    </span>
                    <strong className="workspace-chip-name" title={repo.local_path}>
                      {repo.owner}/{repo.repo}
                    </strong>
                    <span className="workspace-chip-meta">{repo.file_count} files</span>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-expanded={isTreeOpen}
                      onClick={() =>
                        setExpandedTreeRepoId((prev) => (prev === repo.id ? null : repo.id))
                      }
                    >
                      {isTreeOpen ? "Hide Tree" : "Tree"}
                    </button>
                    {!repo.is_full_clone && onUnshallowWorkspaceRepo && (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => {
                          setBusyRepoId(repo.id);
                          void onUnshallowWorkspaceRepo(repo.id).finally(() =>
                            setBusyRepoId(null),
                          );
                        }}
                      >
                        {isBusy ? "Fetching..." : "Full Clone"}
                      </button>
                    )}
                    {onDetachWorkspaceRepo && (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => void onDetachWorkspaceRepo(repo.id)}
                      >
                        Detach
                      </button>
                    )}
                    {onDeleteWorkspaceRepo &&
                      (isConfirming ? (
                        <>
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            disabled={isBusy}
                            onClick={() => {
                              setConfirmDeleteRepoId(null);
                              void onDeleteWorkspaceRepo(repo.id);
                            }}
                          >
                            Confirm
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            onClick={() => setConfirmDeleteRepoId(null)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setConfirmDeleteRepoId(repo.id)}
                        >
                          Delete Clone
                        </button>
                      ))}
                  </div>
                  {isTreeOpen && (
                    <div className="workspace-tree-drawer">
                      <pre className="mono-preview workspace-tree-pre">
                        {repo.tree_text || "(empty repository)"}
                      </pre>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {!supportsVision && uploadError && (
          <div className="upload-error-text" role="status">
            {uploadError}
          </div>
        )}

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

        {(pinnedSkills.length > 0 || activeSkills.length > 0 || activeConnectors.length > 0) && (
          <div className="composer-chips-bar" aria-label="Active skills and connectors">
            {pinnedSkills.map((slug) => (
              <span key={`pinned:${slug}`} className="composer-chip composer-chip-pinned">
                <span className="pill pill-ok">Pinned</span>
                <code>/{slug}</code>
                {onUpdatePinnedSkills && (
                  <button
                    type="button"
                    className="attachment-chip-remove"
                    aria-label={`Unpin skill ${slug}`}
                    disabled={pinningSlug === slug}
                    onClick={() => void handleUnpinSkill(slug)}
                  >
                    ×
                  </button>
                )}
              </span>
            ))}

            {activeSkills.map((slug) => (
              <span key={`skill:${slug}`} className="composer-chip composer-chip-skill">
                <code>/{slug}</code>
                {onUpdatePinnedSkills && (
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    disabled={pinningSlug === slug}
                    onClick={() => void handlePinSkill(slug)}
                  >
                    {pinningSlug === slug ? "Pinning..." : "Pin"}
                  </button>
                )}
                <button
                  type="button"
                  className="attachment-chip-remove"
                  aria-label={`Remove skill ${slug}`}
                  onClick={() =>
                    setActiveSkills((prev) => prev.filter((item) => item !== slug))
                  }
                >
                  ×
                </button>
              </span>
            ))}

            {activeConnectors.map((conn) => (
              <span key={`conn:${conn}`} className="composer-chip composer-chip-connector">
                <code>@{conn}</code>
                <button
                  type="button"
                  className="attachment-chip-remove"
                  aria-label={`Remove connector ${conn}`}
                  onClick={() =>
                    setActiveConnectors((prev) => prev.filter((item) => item !== conn))
                  }
                >
                  ×
                </button>
              </span>
            ))}
          </div>
        )}

        {stt.packInstallNeeded && (
          <div className="stt-notice-banner" role="status">
            <span>On-device speech pack is required for local live transcription.</span>
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={stt.installingPack}
              onClick={() => void stt.installVoicePack()}
            >
              {stt.installingPack ? "Downloading..." : "Download on-device voice pack"}
            </button>
          </div>
        )}

        {stt.error && (
          <div className="stt-error-banner" role="status">
            <span>{stt.error}</span>
            <button
              type="button"
              className="btn-ghost btn-xs"
              aria-label="Dismiss dictation notice"
              onClick={stt.clearError}
            >
              ×
            </button>
          </div>
        )}

        <div className="composer-autocomplete-wrap">
          <ComposerAutocomplete
            open={autocompleteOpen}
            trigger={activeTrigger?.trigger ?? "/"}
            options={autocompleteOptions}
            highlightedIndex={highlightedIndex}
            onHighlight={setHighlightedIndex}
            onSelect={handleSelectAutocomplete}
          />
          <label className="sr-only" htmlFor="chat-composer-input">
            Message
          </label>
          <textarea
            ref={composerInputRef}
            id="chat-composer-input"
            name="chat_message"
            className="composer-input"
            rows={2}
            placeholder={
              supportsVision
                ? "Ask about the attached image, or type / for skills & @ for connectors... (Enter to send)"
                : "Ask about systemd, journald, dnf5, disk usage, git, or rootless Podman, or type / for skills & @ for connectors... (Enter to send)"
            }
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
              setCursorPos(e.target.selectionStart ?? e.target.value.length);
              setDismissedTriggerKey(null);
            }}
            onClick={(e) => setCursorPos(e.currentTarget.selectionStart ?? draft.length)}
            onKeyUp={(e) => setCursorPos(e.currentTarget.selectionStart ?? draft.length)}
            onPaste={handlePaste}
            onKeyDown={handleKeyDown}
            disabled={sending}
          />
        </div>
        <div className="composer-bar">
          <div className="composer-left">
            <div className="composer-plus-wrap" ref={plusMenuRef}>
              <button
                id="console-plus-menu-btn"
                type="button"
                className="btn-ghost btn-xs composer-plus-btn"
                aria-label="Add files, images, or GitHub repo"
                aria-expanded={plusMenuOpen}
                aria-haspopup="menu"
                disabled={sending || uploadingWorkspaceFile}
                onClick={() => setPlusMenuOpen((prev) => !prev)}
              >
                {uploadingWorkspaceFile ? "..." : "+"}
              </button>
              {plusMenuOpen && (
                <div className="composer-plus-menu" role="menu">
                  <button
                    type="button"
                    role="menuitem"
                    className="composer-plus-item"
                    onClick={() => {
                      setPlusMenuOpen(false);
                      workspaceFileInputRef.current?.click();
                    }}
                  >
                    Upload File (PDF, DOCX, XLSX, MD, Code)
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="composer-plus-item"
                    onClick={() => {
                      setPlusMenuOpen(false);
                      plusImageInputRef.current?.click();
                    }}
                  >
                    Attach Image
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    className="composer-plus-item"
                    onClick={() => {
                      setPlusMenuOpen(false);
                      setCloneModalOpen(true);
                    }}
                  >
                    Clone GitHub Repo
                  </button>
                </div>
              )}
            </div>

            <button
              id="console-slash-trigger-btn"
              type="button"
              className="btn-ghost btn-xs"
              title="Insert / to browse commands and skills"
              aria-label="Insert slash command or skill"
              disabled={sending}
              onClick={() => handleTriggerButtonClick("/")}
            >
              /
            </button>

            <button
              id="console-at-trigger-btn"
              type="button"
              className="btn-ghost btn-xs"
              title="Insert @ to browse connectors"
              aria-label="Insert @ connector"
              disabled={sending}
              onClick={() => handleTriggerButtonClick("@")}
            >
              @
            </button>

            <ModelPicker
              models={models}
              selectedProfile={selectedProfile}
              onSelectProfile={onSelectProfile}
              disabled={sending}
            />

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
            {sending && (
              <span className="streaming-note">
                {currentModelPool === "local_gpu" ? "Running local turn..." : "Running cloud turn..."}
              </span>
            )}
          </div>
          <div className="composer-actions-right">
            <button
              id="console-mic-dictation-btn"
              type="button"
              className={`btn-ghost btn-xs composer-mic-btn ${stt.isListening ? "is-listening" : ""}`}
              aria-label={
                stt.isListening ? "Stop live voice dictation" : "Start live voice dictation"
              }
              aria-pressed={stt.isListening}
              title={
                !stt.supported
                  ? "Live dictation is not supported in this browser"
                  : stt.isListening
                    ? "Stop live voice dictation"
                    : "Start live voice dictation"
              }
              disabled={!stt.supported || sending || localGpuLocked}
              onClick={() => {
                if (stt.isListening) {
                  stt.stop();
                } else {
                  dictationBaseDraftRef.current = draft;
                  void stt.start();
                }
              }}
            >
              <span
                className={stt.isListening ? "mic-rec-dot is-pulsing" : "mic-icon-dot"}
                aria-hidden="true"
              />
              <span>{stt.isListening ? "Listening…" : "Mic"}</span>
            </button>

            {sending ? (
              <button
                type="button"
                className="btn-stop"
                aria-label="Stop generation"
                disabled={stopping}
                onClick={() => void onStopRun?.()}
              >
                {stopping ? "Stopping..." : "Stop"}
              </button>
            ) : (
              <button
                type="submit"
                className="btn-primary"
                disabled={uploadingImage || !draft.trim() || localGpuLocked}
              >
                Send
              </button>
            )}
          </div>
        </div>
      </form>

      {onCloneWorkspaceRepo && (
        <GitHubCloneModal
          open={cloneModalOpen}
          onClose={() => setCloneModalOpen(false)}
          onConfirmClone={onCloneWorkspaceRepo}
        />
      )}
    </main>
  );
}
