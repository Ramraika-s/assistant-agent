import {
  Fragment,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type ClipboardEvent,
  type KeyboardEvent,
} from "react";

import type {
  ApprovalDecision,
  ApprovalResponse,
  CloneWorkspaceRepoRequest,
  CodingChangeActionResponse,
  CodingMode,
  CodingStagedChange,
  CodingZedOpenResponse,
  CompactionRecord,
  ConnectorItem,
  ContextUsage,
  EditImpactResponse,
  LiveBrowserRunState,
  MessageResponse,
  ModelProfileSummary,
  SessionMode,
  SkillSummaryResponse,
  SlashCommandItem,
  SubagentBatchResponse,
  ThinkingLevel,
  ToolEventResponse,
  ToolTraceItem,
  UploadImageRequest,
  UploadImageResponse,
  VisionInspectResponse,
  WebLlmProviderStatus,
  WebLlmSiteId,
  WebLlmStatusResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "../types";
import { ApprovalDeck } from "./ApprovalDeck";
import {
  ComposerAutocomplete,
  detectActiveTrigger,
  extractInlineFileConnectors,
  type AutocompleteOption,
} from "./ComposerAutocomplete";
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
import { PendingChangesCard } from "./PendingChangesCard";
import { SubagentBatchPanel } from "./SubagentBatchPanel";
import { ThinkingDropdown } from "./ThinkingDropdown";
import { ToolCallsDropdown } from "./ToolCallsDropdown";
import { VisionInspectPanel } from "./VisionInspectPanel";
import { getNeedsHumanLoginProviders } from "./WebLlmSection";
import { useSpeechRecognition } from "../hooks/useSpeechRecognition";

interface ConsoleViewProps {
  activeSessionId: string | null;
  sessionMode?: SessionMode;
  updatingMode?: boolean;
  onChangeSessionMode?: (mode: SessionMode) => Promise<void> | void;
  codingMode?: CodingMode;
  updatingCodingMode?: boolean;
  onChangeCodingMode?: (mode: CodingMode) => Promise<void> | void;
  activeWorkspace?: string | null;
  onOpenWorkspace?: () => void;
  webLlmMainActive?: boolean;
  onSelectWebLlmMain?: (active: boolean) => void;
  pendingChanges?: CodingStagedChange[];
  onAcceptChange?: (changeId: string) => Promise<CodingChangeActionResponse>;
  onRevertChange?: (
    changeId: string,
    opts?: { force?: boolean },
  ) => Promise<CodingChangeActionResponse>;
  onAcceptAllChanges?: () => Promise<CodingChangeActionResponse>;
  onRevertAllChanges?: (opts?: { force?: boolean }) => Promise<CodingChangeActionResponse>;
  onOpenInZed?: (opts: {
    path?: string;
    diff_change_ids?: string[];
  }) => Promise<CodingZedOpenResponse>;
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
  liveSubagentBatches?: SubagentBatchResponse[];
  persistedSubagentBatches?: SubagentBatchResponse[];
  liveContent?: string;
  liveBrowserRun?: LiveBrowserRunState | null;
  browserRunBusy?: string | null;
  onContinueBrowserRun?: (runId: string) => Promise<void>;
  onTakeoverBrowserRun?: (runId: string) => Promise<void>;
  onDismissBrowserRun?: () => void;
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
    decision: ApprovalDecision,
    options?: {
      send_pin?: string;
      payload_sha256?: string;
      approved_by?: string;
      feedback?: string;
    },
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
  webLlmStatus?: WebLlmStatusResponse | null;
  dismissedWebLlmAlerts?: ReadonlySet<string>;
  onDismissWebLlmAlerts?: (fingerprints: string[]) => void;
  onFocusWebLlm?: () => Promise<void>;
  onResumeWebLlm?: (site: WebLlmSiteId) => Promise<void>;
  onOpenBrowser?: () => void;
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

const WEB_LLM_AUTOCOMPLETE_CONNECTORS: AutocompleteOption[] = [
  {
    id: "web_llm",
    key: "conn:web_llm",
    label: "@web_llm",
    badge: "Web-LLM",
    badgeTone: "builtin",
    description: "Prioritize Web-LLM Chrome tab ahead of cloud APIs.",
    kind: "connector",
    connectorId: "web_llm",
  },
  {
    id: "web_llm:gemini",
    key: "conn:web_llm:gemini",
    label: "@web_llm:gemini",
    badge: "Web-LLM",
    badgeTone: "builtin",
    description: "Prioritize Google Gemini in a Web-LLM Chrome tab ahead of cloud APIs.",
    kind: "connector",
    connectorId: "web_llm:gemini",
  },
  {
    id: "web_llm:chatgpt",
    key: "conn:web_llm:chatgpt",
    label: "@web_llm:chatgpt",
    badge: "Web-LLM",
    badgeTone: "builtin",
    description: "Prioritize ChatGPT in a Web-LLM Chrome tab ahead of cloud APIs.",
    kind: "connector",
    connectorId: "web_llm:chatgpt",
  },
];

function detectWebLlmMention(
  draft: string,
  activeConnectors: string[],
): { active: boolean; site: WebLlmSiteId | null; label: string } | null {
  let active = false;
  let site: WebLlmSiteId | null = null;

  for (const conn of activeConnectors) {
    const low = conn.trim().toLowerCase();
    if (low === "web_llm") {
      active = true;
    } else if (low === "web_llm:gemini") {
      active = true;
      site = "gemini";
    } else if (low === "web_llm:chatgpt") {
      active = true;
      site = "chatgpt";
    }
  }

  const pattern = /(?:^|\s)@web_llm(?::(gemini|chatgpt))?(?=$|[\s.,;:!?)\]])/gi;
  let match: RegExpExecArray | null;
  while ((match = pattern.exec(draft)) !== null) {
    active = true;
    const rawSite = match[1]?.toLowerCase();
    if (rawSite === "gemini" || rawSite === "chatgpt") {
      site = rawSite;
    }
  }

  if (!active) {
    return null;
  }
  const suffix = site === "gemini" ? "Gemini" : site === "chatgpt" ? "ChatGPT" : "Default";
  return {
    active: true,
    site,
    label: `Web-LLM Priority · ${suffix}`,
  };
}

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

export interface ConsultProviderBadge {
  label: string;
  providerId: string | null;
  modelSlug: string | null;
  hasFailover: boolean;
  failoverAttempts: string[];
  tooltip: string;
}

export function getWebLlmAlertFingerprint(prov: WebLlmProviderStatus): string {
  return `${prov.id}:${prov.last_error_at ?? prov.last_error ?? "active"}`;
}

function decodeJsonStringFragment(fragment: string): string {
  try {
    return JSON.parse(`"${fragment}"`) as string;
  } catch {
    return fragment;
  }
}

function extractTruncatedJsonStringField(raw: string, fieldName: string): string | null {
  const escaped = fieldName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const re = new RegExp(`"${escaped}"\\s*:\\s*"((?:[^"\\\\]|\\\\.)*)"`);
  const match = raw.match(re);
  if (!match) {
    return null;
  }
  const value = decodeJsonStringFragment(match[1]).trim();
  return value || null;
}

function extractTruncatedFailoverAttempts(raw: string): string[] {
  const startMatch = raw.match(/"failover_attempts"\s*:\s*\[/);
  if (!startMatch || startMatch.index === undefined) {
    return [];
  }
  const startIdx = startMatch.index + startMatch[0].length;
  let inString = false;
  let escaped = false;
  let endIdx = -1;

  for (let i = startIdx; i < raw.length; i += 1) {
    const ch = raw[i];
    if (escaped) {
      escaped = false;
      continue;
    }
    if (ch === "\\" && inString) {
      escaped = true;
      continue;
    }
    if (ch === '"') {
      inString = !inString;
      continue;
    }
    if (!inString && ch === "]") {
      endIdx = i;
      break;
    }
  }

  if (endIdx !== -1) {
    const arrayText = `[${raw.slice(startIdx, endIdx)}]`;
    try {
      const parsed = JSON.parse(arrayText) as unknown;
      if (Array.isArray(parsed)) {
        return parsed
          .map((entry) => (typeof entry === "string" ? entry.trim() : String(entry ?? "").trim()))
          .filter(Boolean);
      }
    } catch {
      /* fall through to token extraction */
    }
  }

  const tail = raw.slice(startIdx, endIdx === -1 ? raw.length : endIdx);
  const attempts: string[] = [];
  const itemRe = /"((?:[^"\\]|\\.)*)"/g;
  let match: RegExpExecArray | null;
  let lastMatchedEnd = 0;
  while ((match = itemRe.exec(tail)) !== null) {
    const val = decodeJsonStringFragment(match[1]).trim();
    if (val) {
      attempts.push(val);
    }
    lastMatchedEnd = match.index + match[0].length;
  }

  if (endIdx === -1) {
    const remainder = tail.slice(lastMatchedEnd);
    const partialMatch = remainder.match(/"([^"]*)$/);
    if (partialMatch) {
      const cleaned = partialMatch[1]
        .replace(/\.\.\.\s*\[truncated\]$/i, "")
        .replace(/…\s*\(truncated\)$/i, "")
        .trim();
      if (cleaned) {
        attempts.push(cleaned);
      }
    }
  }

  return attempts;
}

function parseConsultOutput(output: unknown): {
  ok: boolean | null;
  providerId: string | null;
  modelSlug: string | null;
  failoverAttempts: string[];
} | null {
  if (output === null || output === undefined) {
    return null;
  }

  if (typeof output === "object" && !Array.isArray(output)) {
    const obj = output as Record<string, unknown>;
    const ok = typeof obj.ok === "boolean" ? obj.ok : null;
    const providerId =
      typeof obj.provider_id === "string" && obj.provider_id.trim()
        ? obj.provider_id.trim()
        : null;
    const modelSlug =
      typeof obj.model_slug === "string" && obj.model_slug.trim()
        ? obj.model_slug.trim()
        : null;
    const failoverAttempts = Array.isArray(obj.failover_attempts)
      ? obj.failover_attempts
          .map((entry) => (typeof entry === "string" ? entry.trim() : String(entry ?? "").trim()))
          .filter(Boolean)
      : [];
    return { ok, providerId, modelSlug, failoverAttempts };
  }

  if (typeof output === "string") {
    const trimmed = output.trim();
    if (!trimmed) {
      return null;
    }
    try {
      const parsed = JSON.parse(trimmed) as unknown;
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parseConsultOutput(parsed);
      }
      return null;
    } catch {
      const okFalse = /"ok"\s*:\s*false\b/.test(trimmed);
      const okTrue = /"ok"\s*:\s*true\b/.test(trimmed);
      const providerId = extractTruncatedJsonStringField(trimmed, "provider_id");
      const modelSlug = extractTruncatedJsonStringField(trimmed, "model_slug");
      const failoverAttempts = extractTruncatedFailoverAttempts(trimmed);
      if (!providerId && !modelSlug) {
        return null;
      }
      return {
        ok: okFalse ? false : okTrue ? true : null,
        providerId,
        modelSlug,
        failoverAttempts,
      };
    }
  }

  return null;
}

/** Extract provider and failover badge metadata from the last completed cloud.consult call. */
export function extractConsultProviderBadge(
  toolTraces: ToolTraceItem[] | null | undefined,
): ConsultProviderBadge | null {
  if (!Array.isArray(toolTraces) || toolTraces.length === 0) {
    return null;
  }

  for (let i = toolTraces.length - 1; i >= 0; i -= 1) {
    const item = toolTraces[i];
    if (!item || normalizeToolName(item.tool_name) !== "cloud.consult") {
      continue;
    }
    if (item.status !== "completed") {
      continue;
    }
    const parsed = parseConsultOutput(item.output);
    if (!parsed || parsed.ok === false) {
      continue;
    }

    const { providerId, modelSlug, failoverAttempts } = parsed;
    let label: string | null = null;
    if (modelSlug && modelSlug.startsWith("web_llm:")) {
      label = modelSlug;
    } else if (providerId) {
      label = providerId;
    } else if (modelSlug) {
      if (modelSlug.startsWith("cloud:")) {
        const parts = modelSlug.split(":");
        label = parts[1] || modelSlug;
      } else {
        label = modelSlug;
      }
    }

    if (!label) {
      continue;
    }

    const hasFailover = failoverAttempts.length > 0;
    const baseTooltip = modelSlug ? `Model: ${modelSlug}` : `Provider: ${label}`;
    const tooltip = hasFailover
      ? `${baseTooltip} · Failover (${failoverAttempts.length}): ${failoverAttempts.join("; ")}`
      : baseTooltip;

    return {
      label,
      providerId,
      modelSlug,
      hasFailover,
      failoverAttempts,
      tooltip,
    };
  }

  return null;
}

function ToolCallsRow({ toolTrace }: { toolTrace: ToolTraceItem[] }) {
  const consultBadge = extractConsultProviderBadge(toolTrace);
  if (!consultBadge) {
    return <ToolCallsDropdown toolTrace={toolTrace} />;
  }
  return (
    <div
      className="tool-calls-row"
      style={{
        display: "flex",
        alignItems: "flex-start",
        gap: "8px",
        flexWrap: "wrap",
      }}
    >
      <div style={{ flex: "0 1 auto", minWidth: 0, maxWidth: "100%" }}>
        <ToolCallsDropdown toolTrace={toolTrace} />
      </div>
      <span
        className={consultBadge.hasFailover ? "pill pill-amber" : "pill pill-mcp"}
        title={consultBadge.tooltip}
        style={{
          marginTop: "3px",
          fontSize: "11px",
          padding: "2px 8px",
          whiteSpace: "nowrap",
        }}
      >
        {consultBadge.hasFailover ? `${consultBadge.label} · failover` : consultBadge.label}
      </span>
    </div>
  );
}

interface TimelineEntry {
  key: string;
  kind: "user" | "assistant";
  message: MessageResponse;
  toolTrace: ToolTraceItem[];
  subagentBatches: SubagentBatchResponse[];
  reasoningContent: string | null;
  foldedMessageIds: string[];
  isIntermediateOnly: boolean;
}

function mergeBatchLists(
  existing: SubagentBatchResponse[],
  incoming: SubagentBatchResponse[],
): SubagentBatchResponse[] {
  if (incoming.length === 0) {
    return existing;
  }
  const byId = new Map<string, SubagentBatchResponse>();
  for (const batch of existing) {
    byId.set(batch.id, batch);
  }
  for (const batch of incoming) {
    byId.set(batch.id, batch);
  }
  return Array.from(byId.values());
}

function buildTimelineEntries(messages: MessageResponse[]): TimelineEntry[] {
  const entries: TimelineEntry[] = [];
  let pendingCalls: ToolTraceItem[] = [];
  let pendingBatches: SubagentBatchResponse[] = [];
  let pendingReasonings: string[] = [];
  let foldedIds: string[] = [];
  let lastIntermediateStub: MessageResponse | null = null;

  const flushIntermediate = () => {
    if (
      pendingCalls.length === 0 &&
      pendingBatches.length === 0 &&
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
      subagentBatches: pendingBatches,
      reasoningContent:
        pendingReasonings.length > 0 ? pendingReasonings.join("\n\n") : null,
      foldedMessageIds: [...foldedIds],
      isIntermediateOnly: true,
    });
    pendingCalls = [];
    pendingBatches = [];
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
        subagentBatches: [],
        reasoningContent: null,
        foldedMessageIds: [msg.id],
        isIntermediateOnly: false,
      });
      continue;
    }

    if (msg.role === "tool") {
      foldedIds.push(msg.id);
      if (Array.isArray(msg.subagent_batches) && msg.subagent_batches.length > 0) {
        pendingBatches = mergeBatchLists(pendingBatches, msg.subagent_batches);
      }
      const meta = parseJsonSafe(msg.tool_calls_json);
      const metaObj =
        meta && typeof meta === "object" && !Array.isArray(meta)
          ? (meta as Record<string, unknown>)
          : null;
      const toolCallId =
        typeof metaObj?.tool_call_id === "string" ? metaObj.tool_call_id : "";
      const rawName =
        typeof metaObj?.name === "string" ? metaObj.name : "tool";

      const parsedContent = parseJsonSafe(msg.content);
      const contentObj =
        parsedContent && typeof parsedContent === "object" && !Array.isArray(parsedContent)
          ? (parsedContent as Record<string, unknown>)
          : null;
      const inferredStatus =
        contentObj?.ok === false ||
        (typeof contentObj?.exit_code === "number" && contentObj.exit_code !== 0)
          ? "failed"
          : contentObj?.status === "awaiting_approval"
            ? "awaiting_approval"
            : "completed";

      let matched = toolCallId
        ? pendingCalls.find((c) => c.call_id === toolCallId)
        : undefined;
      if (!matched && toolCallId.startsWith("approval_")) {
        const approvalId = toolCallId.slice("approval_".length);
        if (approvalId) {
          matched = pendingCalls.find((c) => {
            if (typeof c.output !== "string") return false;
            const outObj = parseJsonSafe(c.output);
            return (
              outObj &&
              typeof outObj === "object" &&
              !Array.isArray(outObj) &&
              (outObj as Record<string, unknown>).approval_id === approvalId
            );
          });
        }
      }
      if (!matched) {
        matched = pendingCalls.find((c) => c.output === null);
      }
      if (matched) {
        matched.output = msg.content;
        if (
          matched.status === "running" ||
          matched.status === "pending" ||
          matched.status === "awaiting_approval"
        ) {
          matched.status = inferredStatus;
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
          status: inferredStatus,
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
      if (Array.isArray(msg.subagent_batches) && msg.subagent_batches.length > 0) {
        pendingBatches = mergeBatchLists(pendingBatches, msg.subagent_batches);
      }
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
    const authoritativeBatches = mergeBatchLists(
      pendingBatches,
      Array.isArray(msg.subagent_batches) ? msg.subagent_batches : [],
    );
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
      subagentBatches: authoritativeBatches,
      reasoningContent: effectiveReasoning,
      foldedMessageIds: [...foldedIds],
      isIntermediateOnly: false,
    });
    pendingCalls = [];
    pendingBatches = [];
    pendingReasonings = [];
    foldedIds = [];
    lastIntermediateStub = null;
  }

  flushIntermediate();
  return entries;
}

export function ConsoleView({
  activeSessionId,
  sessionMode = "solo",
  updatingMode = false,
  onChangeSessionMode,
  codingMode = "ask",
  updatingCodingMode = false,
  onChangeCodingMode,
  activeWorkspace = null,
  onOpenWorkspace,
  webLlmMainActive = false,
  onSelectWebLlmMain,
  pendingChanges = [],
  onAcceptChange,
  onRevertChange,
  onAcceptAllChanges,
  onRevertAllChanges,
  onOpenInZed,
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
  liveSubagentBatches = [],
  persistedSubagentBatches = [],
  liveContent = "",
  liveBrowserRun = null,
  browserRunBusy = null,
  onContinueBrowserRun,
  onTakeoverBrowserRun,
  onDismissBrowserRun,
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
  webLlmStatus = null,
  dismissedWebLlmAlerts,
  onDismissWebLlmAlerts,
  onFocusWebLlm,
  onResumeWebLlm,
  onOpenBrowser,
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
  const [webLlmAlertBusy, setWebLlmAlertBusy] = useState<string | null>(null);
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const [focusedApprovalId, setFocusedApprovalId] = useState<string | null>(null);
  const [focusRequestNonce, setFocusRequestNonce] = useState(0);
  const approvalDeckRef = useRef<HTMLDivElement | null>(null);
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

  const rawTimelineEntries = buildTimelineEntries(messages);
  const timelineEntries = useMemo(() => {
    if (!persistedSubagentBatches || persistedSubagentBatches.length === 0) {
      return rawTimelineEntries;
    }
    const result = rawTimelineEntries.map((entry) => ({
      ...entry,
      subagentBatches: [...entry.subagentBatches],
    }));
    const attachedIds = new Set<string>();
    for (const entry of result) {
      for (const b of entry.subagentBatches) {
        attachedIds.add(b.id);
      }
    }
    for (const batch of persistedSubagentBatches) {
      if (attachedIds.has(batch.id) || !batch.parent_turn_user_message_id) {
        continue;
      }
      const userIdx = result.findIndex(
        (e) => e.kind === "user" && e.message.id === batch.parent_turn_user_message_id,
      );
      if (userIdx === -1) {
        continue;
      }
      // Attach to the assistant entry in the same user turn (before the next user message).
      let targetIdx: number | null = null;
      for (let idx = userIdx + 1; idx < result.length; idx += 1) {
        if (result[idx].kind === "user") {
          break;
        }
        if (result[idx].kind === "assistant") {
          targetIdx = idx;
        }
      }
      if (targetIdx !== null) {
        result[targetIdx].subagentBatches = mergeBatchLists(
          result[targetIdx].subagentBatches,
          [batch],
        );
        attachedIds.add(batch.id);
      }
    }
    return result;
  }, [persistedSubagentBatches, rawTimelineEntries]);

  const attachedBatchIds = useMemo(() => {
    const ids = new Set<string>();
    for (const entry of timelineEntries) {
      for (const b of entry.subagentBatches) {
        ids.add(b.id);
      }
    }
    return ids;
  }, [timelineEntries]);

  const unattachedBatches = useMemo(() => {
    const combined = new Map<string, SubagentBatchResponse>();
    for (const b of persistedSubagentBatches) {
      if (!attachedBatchIds.has(b.id)) {
        combined.set(b.id, b);
      }
    }
    for (const b of liveSubagentBatches) {
      if (!attachedBatchIds.has(b.id)) {
        const existing = combined.get(b.id);
        if (existing) {
          // Merge richer persisted goal/connectors/tool_trace with live status updates
          const existingRunMap = new Map(existing.runs.map((r) => [r.id, r]));
          const mergedRuns = b.runs.map((r) => {
            const prev = existingRunMap.get(r.id);
            if (!prev) {
              return r;
            }
            return {
              ...prev,
              ...r,
              goal: r.goal || prev.goal,
              connectors: r.connectors.length > 0 ? r.connectors : prev.connectors,
              tool_trace: r.tool_trace.length > 0 ? r.tool_trace : prev.tool_trace,
            };
          });
          combined.set(b.id, { ...existing, ...b, runs: mergedRuns });
        } else {
          combined.set(b.id, b);
        }
      }
    }
    return Array.from(combined.values());
  }, [attachedBatchIds, liveSubagentBatches, persistedSubagentBatches]);

  const pendingApprovalIdSet = useMemo(
    () => new Set(pendingApprovals.map((a) => a.id)),
    [pendingApprovals],
  );

  const handleReviewApproval = (approvalId: string) => {
    setFocusedApprovalId(approvalId);
    setFocusRequestNonce((n) => n + 1);
    approvalDeckRef.current?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  };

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

    const backendOpts: AutocompleteOption[] = connectors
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
    const seenIds = new Set(backendOpts.map((opt) => opt.id));
    const webLlmOpts = WEB_LLM_AUTOCOMPLETE_CONNECTORS.filter(
      (opt) =>
        !seenIds.has(opt.id) &&
        (!q ||
          opt.id.toLowerCase().includes(q) ||
          opt.label.toLowerCase().includes(q) ||
          opt.description.toLowerCase().includes(q)),
    );
    return [...backendOpts, ...webLlmOpts];
  })();

  const webLlmMentionInfo = useMemo(
    () => detectWebLlmMention(draft, activeConnectors),
    [draft, activeConnectors],
  );

  const blockedWebLlmProviders = useMemo(
    () =>
      getNeedsHumanLoginProviders(webLlmStatus).filter(
        (prov) => !dismissedWebLlmAlerts?.has(getWebLlmAlertFingerprint(prov)),
      ),
    [dismissedWebLlmAlerts, webLlmStatus],
  );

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
    if (webLlmMainActive && !outgoingConnectors.includes("web_llm")) {
      outgoingConnectors.push("web_llm");
    }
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
                    <ToolCallsRow toolTrace={entry.toolTrace} />
                  )}

                  {entry.kind === "assistant" && entry.subagentBatches.length > 0 && (
                    <SubagentBatchPanel
                      batches={entry.subagentBatches}
                      pendingApprovalIds={pendingApprovalIdSet}
                      onReviewApproval={handleReviewApproval}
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
            {liveBrowserRun &&
              liveBrowserRun.status !== "checkpoint_reached" &&
              liveBrowserRun.status !== "takeover_requested" && (
                <div className="browser-live-step-strip" role="status" aria-label="Live browser subagent step">
                  <div className="browser-live-step-info">
                    <span className="pill pill-mcp">
                      Step {liveBrowserRun.step}/{liveBrowserRun.step_limit}
                    </span>
                    <span className="browser-live-step-summary">
                      {liveBrowserRun.summary ||
                        `${liveBrowserRun.action}${liveBrowserRun.target ? ` · ${liveBrowserRun.target}` : ""}`}
                    </span>
                    {liveBrowserRun.url && (
                      <code className="tool-name">{liveBrowserRun.url}</code>
                    )}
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
            {liveToolTrace.length > 0 && <ToolCallsRow toolTrace={liveToolTrace} />}
            {unattachedBatches.length > 0 && (
              <SubagentBatchPanel
                batches={unattachedBatches}
                pendingApprovalIds={pendingApprovalIdSet}
                onReviewApproval={handleReviewApproval}
                defaultExpanded={true}
              />
            )}
            {liveContent && (
              <div className="msg-body msg-body-assistant">
                <MarkdownContent content={liveContent} />
              </div>
            )}
          </article>
        )}

        {!sending && unattachedBatches.length > 0 && (
          <SubagentBatchPanel
            batches={unattachedBatches}
            pendingApprovalIds={pendingApprovalIdSet}
            onReviewApproval={handleReviewApproval}
            defaultExpanded={true}
          />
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
            {liveBrowserRun.summary && <p className="browser-checkpoint-summary">{liveBrowserRun.summary}</p>}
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
          onRevertAllChanges &&
          onOpenInZed && (
            <PendingChangesCard
              changes={pendingChanges}
              onAccept={onAcceptChange}
              onRevert={onRevertChange}
              onAcceptAll={onAcceptAllChanges}
              onRevertAll={onRevertAllChanges}
              onOpenInZed={onOpenInZed}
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

      {visionOpen && (
        <VisionInspectPanel
          onInspectVision={onInspectVision}
          onPrefillComposer={(text) => setDraft(text)}
          onClose={() => setVisionOpen(false)}
        />
      )}

      {webLlmStatus &&
        onFocusWebLlm &&
        onResumeWebLlm &&
        blockedWebLlmProviders.length > 0 && (
          <div className="web-llm-alert-banner is-compact" role="alert">
            <div className="web-llm-alert-text">
              <strong>Action Needed: Solve CAPTCHA / Sign in</strong>
              <span>
                {" "}
                ({blockedWebLlmProviders.map((p) => p.label).join(" & ")}) — complete login or
                verification in the Chrome window, then click Resume.
              </span>
            </div>
            <div className="web-llm-alert-actions">
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={Boolean(webLlmAlertBusy)}
                onClick={() => {
                  setWebLlmAlertBusy("focus");
                  void Promise.resolve(onFocusWebLlm()).finally(() =>
                    setWebLlmAlertBusy(null),
                  );
                }}
              >
                {webLlmAlertBusy === "focus" ? "Focusing..." : "Bring Window to Front"}
              </button>
              {blockedWebLlmProviders.map((prov) => (
                <button
                  key={prov.id}
                  type="button"
                  className="btn-primary btn-xs"
                  disabled={Boolean(webLlmAlertBusy)}
                  onClick={() => {
                    setWebLlmAlertBusy(`resume:${prov.id}`);
                    void Promise.resolve(onResumeWebLlm(prov.id)).finally(() =>
                      setWebLlmAlertBusy(null),
                    );
                  }}
                >
                  {webLlmAlertBusy === `resume:${prov.id}`
                    ? "Resuming..."
                    : blockedWebLlmProviders.length === 1
                      ? "Resume / Mark Ready"
                      : `Resume / Mark Ready (${prov.label})`}
                </button>
              ))}
              {onOpenBrowser && (
                <button type="button" className="btn-ghost btn-xs" onClick={onOpenBrowser}>
                  Browser
                </button>
              )}
              {onDismissWebLlmAlerts && (
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  disabled={Boolean(webLlmAlertBusy)}
                  onClick={() =>
                    onDismissWebLlmAlerts(
                      blockedWebLlmProviders.map(getWebLlmAlertFingerprint),
                    )
                  }
                >
                  Dismiss
                </button>
              )}
            </div>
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
              includeWebLlm={Boolean(onSelectWebLlmMain)}
              webLlmActive={webLlmMainActive}
              onSelectWebLlm={onSelectWebLlmMain}
            />

            <div className="mode-segmented-control" role="group" aria-label="Coding mode">
              {(["plan", "ask", "code"] as CodingMode[]).map((cm) => (
                <button
                  key={cm}
                  type="button"
                  className={codingMode === cm ? "mode-seg-btn is-active" : "mode-seg-btn"}
                  aria-pressed={codingMode === cm}
                  title={
                    cm === "plan"
                      ? "Plan: read-only exploration"
                      : cm === "ask"
                        ? "Ask: approve file writes and commands"
                        : "Code: auto-write inside active workspace"
                  }
                  disabled={sending || updatingCodingMode}
                  onClick={() => void onChangeCodingMode?.(cm)}
                >
                  {cm === "plan" ? "Plan" : cm === "ask" ? "Ask" : "Code"}
                </button>
              ))}
            </div>

            <div className="mode-segmented-control" role="group" aria-label="Execution mode">
              <button
                type="button"
                className={sessionMode === "solo" ? "mode-seg-btn is-active" : "mode-seg-btn"}
                aria-pressed={sessionMode === "solo"}
                title="Individual: direct execution + cloud.consult"
                disabled={sending || updatingMode}
                onClick={() => void onChangeSessionMode?.("solo")}
              >
                Individual
              </button>
              <button
                type="button"
                className={
                  sessionMode === "orchestrator" ? "mode-seg-btn is-active" : "mode-seg-btn"
                }
                aria-pressed={sessionMode === "orchestrator"}
                title="Orchestrator: delegates up to 4 parallel subagents"
                disabled={sending || updatingMode}
                onClick={() => void onChangeSessionMode?.("orchestrator")}
              >
                Orchestrator
              </button>
            </div>

            <button
              type="button"
              className={
                activeWorkspace
                  ? "pill pill-mcp composer-workspace-pill"
                  : "pill pill-neutral composer-workspace-pill"
              }
              title={activeWorkspace ? `Active workspace: ${activeWorkspace}` : "Configure workspace"}
              onClick={() => onOpenWorkspace?.()}
            >
              {activeWorkspace
                ? activeWorkspace.split("/").filter(Boolean).pop() || activeWorkspace
                : "No workspace"}
            </button>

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

            {webLlmMentionInfo && (
              <>
                <span className="pill pill-mcp web-llm-routing-pill" role="status">
                  {webLlmMentionInfo.label}
                </span>
                {webLlmStatus && !webLlmStatus.enabled && (
                  onOpenBrowser ? (
                    <button
                      type="button"
                      className="pill pill-amber web-llm-routing-warn-btn"
                      onClick={onOpenBrowser}
                    >
                      Enable Web-LLM in Browser
                    </button>
                  ) : (
                    <span className="pill pill-amber">Enable Web-LLM in Browser</span>
                  )
                )}
              </>
            )}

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
