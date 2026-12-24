import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { AlertTriangle, FileDiff, FolderGit2, Minimize2, Pencil } from "lucide-react";

import {
  buildTimelineEntries,
  ChangedFilesTray,
  ChatComposer,
  FileDiffDrawer,
  formatTokenShort,
  getWebLlmAlertFingerprint,
  mergeBatchLists,
  MessageList,
  type AgentsMdSummary,
  type ApprovalDecision,
  type ApprovalResponse,
  type CheckpointRecord,
  type CheckpointRestoreResult,
  type CodingChangeActionResponse,
  type CodingMode,
  type CodingStagedChange,
  type CompactionRecord,
  type ConnectorItem,
  type ContextUsage,
  type EditImpactResponse,
  type FileDiffDrawerFileRef,
  type LiveBrowserRunState,
  type MessageResponse,
  type ModelProfileSummary,
  type PermissionMode,
  type SessionChangeDiffResponse,
  type SessionClientSource,
  type SessionMode,
  type SkillSummaryResponse,
  type SkillWarning,
  type SlashCommandItem,
  type SubagentBatchResponse,
  type ThinkingLevel,
  type ToolEventResponse,
  type ToolTraceItem,
  type TrayFileItem,
  type TurnDiffFileItem,
  type TurnDiffSummary,
  type UnreviewedFileChange,
  type UploadImageRequest,
  type UploadImageResponse,
  type WebLlmSiteId,
  type WebLlmStatusResponse,
  type WorkspaceAttachmentResponse,
  type WorkspaceRepoResponse,
} from "@assistant-agent/ui";

import type { CloneWorkspaceRepoRequest, VisionInspectResponse } from "../../types";
import { GitHubCloneModal } from "../GitHubCloneModal";
import { VisionInspectPanel } from "../VisionInspectPanel";
import { getNeedsHumanLoginProviders } from "../WebLlmSection";

export interface ChatWorkspaceProps {
  activeSessionId: string | null;
  activeSessionTitle?: string | null;
  activeSessionClientSource?: SessionClientSource;
  onRenameSession?: (sessionId: string, title: string) => Promise<void>;
  /** Persisted last_model_id that is currently unavailable/disabled (guards against silent fallback). */
  unavailableModelId?: string | null;
  sessionMode?: SessionMode;
  updatingMode?: boolean;
  onChangeSessionMode?: (mode: SessionMode) => Promise<void> | void;
  codingMode?: CodingMode;
  updatingCodingMode?: boolean;
  onChangeCodingMode?: (mode: CodingMode) => Promise<void> | void;
  permissionMode?: PermissionMode;
  updatingPermissionMode?: boolean;
  onChangePermissionMode?: (mode: PermissionMode) => Promise<void> | void;
  autoApplyEdits?: boolean;
  onChangeAutoApplyEdits?: (enabled: boolean) => Promise<void> | void;
  workspacePath?: string | null;
  workspaceExists?: boolean | null;
  workspaceBranch?: string | null;
  agentsMd?: AgentsMdSummary | null;
  workspaceWarnings?: SkillWarning[];
  onAttachFolder?: () => void;
  onClearWorkspaceFolder?: () => void;
  onNewChat?: () => Promise<void> | void;
  checkpoints?: CheckpointRecord[];
  onRestoreCheckpoint?: (
    turnId: string,
    opts?: { force?: boolean },
  ) => Promise<CheckpointRestoreResult | void>;
  activeWorkspace?: string | null;
  onOpenWorkspace?: () => void;
  webLlmMainActive?: boolean;
  onSelectWebLlmMain?: (active: boolean) => void;
  pendingChanges?: CodingStagedChange[];
  unreviewedFiles?: UnreviewedFileChange[];
  sessionStagedChanges?: CodingStagedChange[];
  turnDiffSummaries?: TurnDiffSummary[];
  changesBusy?: boolean;
  liveRunStartedAtMs?: number | null;
  onKeepChanges?: (paths?: string[]) => Promise<void>;
  onUndoChanges?: (paths?: string[]) => Promise<void>;
  onFetchChangeDiff?: (filePath: string) => Promise<SessionChangeDiffResponse>;
  onAcceptChange?: (changeId: string) => Promise<CodingChangeActionResponse>;
  onRevertChange?: (
    changeId: string,
    opts?: { force?: boolean },
  ) => Promise<CodingChangeActionResponse>;
  onAcceptAllChanges?: () => Promise<CodingChangeActionResponse>;
  onRevertAllChanges?: (opts?: { force?: boolean }) => Promise<CodingChangeActionResponse>;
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
  wsState?: "connected" | "reconnecting" | "disconnected";
  liveStatusLabel?: string | null;
  pauseHint?: string | null;
  onDismissPauseHint?: () => void;
  composerFocusNonce?: number;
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

export function ChatWorkspace({
  activeSessionId,
  activeSessionTitle = null,
  activeSessionClientSource,
  onRenameSession,
  unavailableModelId = null,
  sessionMode = "solo",
  updatingMode = false,
  onChangeSessionMode,
  codingMode = "ask",
  updatingCodingMode = false,
  onChangeCodingMode,
  permissionMode = "request_review",
  updatingPermissionMode = false,
  onChangePermissionMode,
  autoApplyEdits = false,
  onChangeAutoApplyEdits,
  workspacePath = null,
  workspaceExists = null,
  workspaceBranch = null,
  agentsMd = null,
  workspaceWarnings = [],
  onAttachFolder,
  onClearWorkspaceFolder,
  onNewChat,
  checkpoints: _checkpoints = [],
  onRestoreCheckpoint: _onRestoreCheckpoint,
  activeWorkspace = null,
  onOpenWorkspace,
  webLlmMainActive = false,
  onSelectWebLlmMain,
  pendingChanges = [],
  unreviewedFiles = [],
  sessionStagedChanges = [],
  turnDiffSummaries = [],
  changesBusy = false,
  liveRunStartedAtMs = null,
  onKeepChanges,
  onUndoChanges,
  onFetchChangeDiff,
  onAcceptChange,
  onRevertChange,
  onAcceptAllChanges,
  onRevertAllChanges,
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
  wsState = "connected",
  liveStatusLabel = null,
  pauseHint = null,
  onDismissPauseHint,
  composerFocusNonce = 0,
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
}: ChatWorkspaceProps) {
  const [draft, setDraft] = useState("");
  const [visionOpen, setVisionOpen] = useState(false);
  const [cloneModalOpen, setCloneModalOpen] = useState(false);
  const [webLlmAlertBusy, setWebLlmAlertBusy] = useState<string | null>(null);
  const [editingMessageId, setEditingMessageId] = useState<string | null>(null);
  const [focusedApprovalId, setFocusedApprovalId] = useState<string | null>(null);
  const [focusRequestNonce, setFocusRequestNonce] = useState(0);
  const [editingTitle, setEditingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  const [savingTitle, setSavingTitle] = useState(false);
  const [dismissedMissingWsKey, setDismissedMissingWsKey] = useState<string | null>(null);
  const [diffDrawerOpen, setDiffDrawerOpen] = useState(false);
  const [diffDrawerFiles, setDiffDrawerFiles] = useState<FileDiffDrawerFileRef[]>([]);
  const [diffDrawerIndex, setDiffDrawerIndex] = useState(0);
  const [diffDrawerContent, setDiffDrawerContent] = useState<SessionChangeDiffResponse | null>(
    null,
  );
  const [diffDrawerLoading, setDiffDrawerLoading] = useState(false);
  const [diffDrawerError, setDiffDrawerError] = useState<string | null>(null);

  const approvalDeckRef = useRef<HTMLDivElement | null>(null);
  const pendingChangesAnchorRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setEditingMessageId(null);
    setEditingTitle(false);
    setDismissedMissingWsKey(null);
    setDiffDrawerOpen(false);
    setDiffDrawerContent(null);
    setDiffDrawerError(null);
  }, [activeSessionId, workspacePath]);

  const turnSummariesByMessageId = useMemo(() => {
    const map = new Map<string, TurnDiffSummary>();
    for (const s of turnDiffSummaries) {
      if (s.message_id) {
        map.set(s.message_id, s);
      }
    }
    return map;
  }, [turnDiffSummaries]);

  const effectiveStagedChanges =
    sessionStagedChanges.length > 0 ? sessionStagedChanges : pendingChanges;
  const trayMode: "staged" | "unreviewed" =
    effectiveStagedChanges.length > 0 ? "staged" : "unreviewed";
  const showChangedFilesTray =
    effectiveStagedChanges.length > 0 || unreviewedFiles.length > 0;

  const loadDiffAtIndex = async (files: FileDiffDrawerFileRef[], idx: number) => {
    const target = files[idx];
    if (!target || !onFetchChangeDiff) {
      return;
    }
    setDiffDrawerIndex(idx);
    setDiffDrawerLoading(true);
    setDiffDrawerError(null);
    try {
      const resp = await onFetchChangeDiff(target.path);
      setDiffDrawerContent(resp);
    } catch (err) {
      setDiffDrawerContent(null);
      setDiffDrawerError(err instanceof Error ? err.message : String(err));
    } finally {
      setDiffDrawerLoading(false);
    }
  };

  const openDiffDrawer = (files: FileDiffDrawerFileRef[], startIndex = 0) => {
    if (files.length === 0) {
      return;
    }
    setDiffDrawerFiles(files);
    setDiffDrawerOpen(true);
    void loadDiffAtIndex(files, Math.min(Math.max(0, startIndex), files.length - 1));
  };

  useEffect(() => {
    if (composerFocusNonce > 0) {
      setDraft("");
    }
  }, [composerFocusNonce]);

  const activeModel = models.find((m) => m.name === selectedProfile);
  const currentModelPool = activeModel
    ? (activeModel.resource_pool ?? (activeModel.is_cloud ? "cloud_api" : "local_gpu"))
    : selectedProfile.startsWith("cloud:")
      ? "cloud_api"
      : "local_gpu";
  const effectiveLocalGpuBusyNotice =
    currentModelPool === "local_gpu" ? localGpuBusyNotice : null;
  const localGpuLocked = Boolean(effectiveLocalGpuBusyNotice);
  const actionLocked = sending || localGpuLocked;

  const rawTimelineEntries = useMemo(() => buildTimelineEntries(messages), [messages]);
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
        result[targetIdx].subagentBatches = mergeBatchLists(result[targetIdx].subagentBatches, [
          batch,
        ]);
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
          const existingRunMap = new Map(existing.runs.map((r) => [r.id, r]));
          const mergedRuns = b.runs.map((r) => {
            const prev = existingRunMap.get(r.id);
            if (!prev) return r;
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
  const compactionsByMessageId = useMemo(() => {
    const map = new Map<string, CompactionRecord[]>();
    for (const c of compactions) {
      const existing = map.get(c.compacted_through_message_id);
      if (existing) {
        existing.push(c);
      } else {
        map.set(c.compacted_through_message_id, [c]);
      }
    }
    return map;
  }, [compactions]);

  const blockedWebLlmProviders = useMemo(
    () =>
      getNeedsHumanLoginProviders(webLlmStatus).filter(
        (prov) => !dismissedWebLlmAlerts?.has(getWebLlmAlertFingerprint(prov)),
      ),
    [dismissedWebLlmAlerts, webLlmStatus],
  );

  const fillPct = contextUsage ? Math.round(contextUsage.fill_ratio * 100) : 0;
  const meterClass =
    fillPct >= 80
      ? "chat-context-pill context-meter-danger is-danger"
      : fillPct >= 65
        ? "chat-context-pill context-meter-warn is-warn"
        : "chat-context-pill context-meter-ok";

  const workspaceLabel = activeWorkspace
    ? activeWorkspace.split("/").filter(Boolean).pop() || activeWorkspace
    : null;
  const isWorkspaceMissing = Boolean(workspacePath && workspaceExists === false);
  const missingWsKey = isWorkspaceMissing ? `${activeSessionId ?? "draft"}:${workspacePath}` : null;
  const showMissingWorkspaceBanner = Boolean(
    isWorkspaceMissing && missingWsKey && dismissedMissingWsKey !== missingWsKey,
  );

  const startTitleEdit = () => {
    if (!activeSessionId || !onRenameSession) return;
    setTitleDraft(activeSessionTitle ?? "");
    setEditingTitle(true);
  };

  const commitTitleEdit = async () => {
    const trimmed = titleDraft.trim();
    if (!activeSessionId || !onRenameSession || !trimmed || savingTitle) {
      setEditingTitle(false);
      return;
    }
    if (trimmed === (activeSessionTitle ?? "").trim()) {
      setEditingTitle(false);
      return;
    }
    setSavingTitle(true);
    try {
      await onRenameSession(activeSessionId, trimmed);
      setEditingTitle(false);
    } finally {
      setSavingTitle(false);
    }
  };

  const handleTitleKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      setEditingTitle(false);
    } else if (e.key === "Enter") {
      e.preventDefault();
      void commitTitleEdit();
    }
  };

  const showUnavailableBanner = Boolean(unavailableModelId) && !webLlmMainActive;

  return (
    <div className="chat-workspace">
      <header className="chat-topbar" aria-label="Chat header">
        <div className="chat-topbar-left">
          {activeSessionId ? (
            editingTitle ? (
              <input
                type="text"
                id="chat-topbar-title-input"
                name="chat_title"
                aria-label="Edit chat title"
                className="chat-topbar-title-input"
                maxLength={120}
                value={titleDraft}
                disabled={savingTitle}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={() => void commitTitleEdit()}
                onKeyDown={handleTitleKeyDown}
                autoFocus
              />
            ) : onRenameSession ? (
              <button
                type="button"
                className="chat-topbar-title-btn"
                title="Rename chat"
                onClick={startTitleEdit}
              >
                <span className="chat-topbar-title-text">
                  {activeSessionTitle || "Untitled Chat"}
                </span>
                <Pencil size={12} aria-hidden="true" style={{ opacity: 0.6, flexShrink: 0 }} />
              </button>
            ) : (
              <h1 className="chat-topbar-title">{activeSessionTitle || "Untitled Chat"}</h1>
            )
          ) : (
            <span className="chat-topbar-title" style={{ color: "var(--obs-text-muted)" }}>
              New Chat
            </span>
          )}

          {activeSessionClientSource === "ide" && (
            <span className="pill pill-client-source" title="Created in IDE">
              IDE
            </span>
          )}
          {activeSessionClientSource === "telegram" && (
            <span className="pill pill-client-source" title="Created in Telegram">
              Telegram
            </span>
          )}
        </div>

        <div className="chat-topbar-right">
          {pendingChanges.length > 0 && (
            <button
              type="button"
              className="chat-topbar-chip is-pending"
              onClick={() =>
                pendingChangesAnchorRef.current?.scrollIntoView?.({
                  behavior: "smooth",
                  block: "nearest",
                })
              }
            >
              <FileDiff size={13} aria-hidden="true" />
              <span>{pendingChanges.length} pending</span>
            </button>
          )}

          <button
            type="button"
            className={
              isWorkspaceMissing
                ? "chat-topbar-chip is-missing composer-workspace-pill"
                : workspaceLabel
                  ? "chat-topbar-chip is-workspace composer-workspace-pill"
                  : "chat-topbar-chip composer-workspace-pill"
            }
            title={
              isWorkspaceMissing
                ? `Workspace missing on disk: ${workspacePath}`
                : activeWorkspace
                  ? `Active workspace: ${activeWorkspace}`
                  : "Configure workspace"
            }
            onClick={() => onOpenWorkspace?.()}
          >
            <FolderGit2 size={13} aria-hidden="true" />
            <span>
              {isWorkspaceMissing && workspaceLabel
                ? `${workspaceLabel} (missing)`
                : workspaceLabel || "No workspace"}
            </span>
          </button>

          {contextUsage && (
            <span className={meterClass} aria-label="Context window usage">
              {formatTokenShort(contextUsage.prompt_tokens)} /{" "}
              {formatTokenShort(contextUsage.context_window)} · {fillPct}%
            </span>
          )}

          <button
            id="console-compact-btn"
            type="button"
            className="chat-topbar-chip"
            disabled={!activeSessionId || sending || compacting}
            onClick={() => void onCompactSession?.()}
            title="Compact older messages to free context"
          >
            <Minimize2 size={12} aria-hidden="true" />
            <span>{compacting ? "Compacting..." : "Compact"}</span>
          </button>
        </div>
      </header>

      {(showMissingWorkspaceBanner ||
        diagnosticError ||
        compactionNotice ||
        connectorWarnings.length > 0) && (
          <div className="chat-banners-stack">
            <div className="chat-banners-inner">
              {showMissingWorkspaceBanner && workspacePath && (
                <div
                  className="missing-workspace-banner"
                  role="region"
                  aria-label="Missing workspace folder"
                >
                  <div className="missing-workspace-copy">
                    <AlertTriangle size={15} aria-hidden="true" style={{ flexShrink: 0 }} />
                    <span>
                      Original workspace <code>{workspacePath}</code> no longer exists on disk.
                    </span>
                  </div>
                  <div className="missing-workspace-actions">
                    {onAttachFolder && (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={onAttachFolder}
                      >
                        Pick Folder
                      </button>
                    )}
                    {onClearWorkspaceFolder && (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={onClearWorkspaceFolder}
                      >
                        Detach Workspace
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label="Dismiss missing workspace banner"
                      onClick={() => setDismissedMissingWsKey(missingWsKey)}
                    >
                      ×
                    </button>
                  </div>
                </div>
              )}

              {diagnosticError && (
                <div className="diagnostic-banner" role="alert">
                  <strong>Inference / Daemon Error:</strong> {diagnosticError}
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
            </div>
          </div>
        )}

      <div ref={pendingChangesAnchorRef} style={{ display: "contents" }}>
        <MessageList
          activeSessionId={activeSessionId}
          timelineEntries={timelineEntries}
          compactionsByMessageId={compactionsByMessageId}
          editingMessageId={editingMessageId}
          onStartEditMessage={setEditingMessageId}
          onCancelEditMessage={() => setEditingMessageId(null)}
          actionLocked={actionLocked}
          sending={sending}
          liveContent={liveContent}
          liveReasoning={liveReasoning}
          liveToolTrace={liveToolTrace}
          liveBrowserRun={liveBrowserRun}
          browserRunBusy={browserRunBusy}
          onContinueBrowserRun={onContinueBrowserRun}
          onTakeoverBrowserRun={onTakeoverBrowserRun}
          onDismissBrowserRun={onDismissBrowserRun}
          unattachedBatches={unattachedBatches}
          hasStructuredToolTrace={hasStructuredToolTrace}
          toolEvents={toolEvents}
          pendingChanges={[]}
          checkpoints={[]}
          turnSummariesByMessageId={turnSummariesByMessageId}
          onReviewTurnDiff={(summary: TurnDiffSummary, file?: TurnDiffFileItem) => {
            const refs: FileDiffDrawerFileRef[] = summary.files.map((f) => ({
              path: f.path,
              rel_path: f.rel_path,
              source: unreviewedFiles.some((u) => u.canonical_path === f.path)
                ? "unreviewed"
                : effectiveStagedChanges.some((s) => s.path === f.path)
                  ? "staged"
                  : "summary",
            }));
            const idx = file
              ? Math.max(
                0,
                refs.findIndex((r) => r.path === file.path || r.rel_path === file.rel_path),
              )
              : 0;
            openDiffDrawer(refs, idx);
          }}
          liveRunStartedAtMs={liveRunStartedAtMs}
          liveActivityLabel={liveStatusLabel}
          pendingApprovals={pendingApprovals}
          pendingApprovalIdSet={pendingApprovalIdSet}
          onResolveApproval={onResolveApproval}
          onReviewApproval={handleReviewApproval}
          focusedApprovalId={focusedApprovalId}
          focusRequestNonce={focusRequestNonce}
          approvalDeckRef={approvalDeckRef}
          onFetchEditImpact={onFetchEditImpact}
          onEditMessage={onEditMessage}
          onRegenerateMessage={onRegenerateMessage}
          onBranchMessage={onBranchMessage}
          onFetchAttachmentPreview={onFetchAttachmentPreview}
          onQuickPrompt={(prompt) => setDraft(prompt)}
        />
      </div>

      {visionOpen && (
        <div className="chat-banners-stack">
          <div className="chat-banners-inner">
            <VisionInspectPanel
              onInspectVision={onInspectVision}
              onPrefillComposer={(text) => setDraft(text)}
              onClose={() => setVisionOpen(false)}
            />
          </div>
        </div>
      )}

      {(wsState === "reconnecting" ||
        showUnavailableBanner ||
        (webLlmStatus && onFocusWebLlm && onResumeWebLlm && blockedWebLlmProviders.length > 0) ||
        effectiveLocalGpuBusyNotice) && (
          <div className="chat-banners-stack">
            <div className="chat-banners-inner">
              {wsState === "reconnecting" && (
                <div className="ws-reconnecting-banner" role="status" aria-live="polite">
                  <span className="composer-live-dot" aria-hidden="true" />
                  <span>Connection interrupted — Reconnecting…</span>
                </div>
              )}
              {showUnavailableBanner && (
                <div className="chat-unavailable-banner" role="alert">
                  <AlertTriangle size={16} aria-hidden="true" style={{ flexShrink: 0 }} />
                  <span>
                    Model <code>{unavailableModelId}</code> used in this chat is currently
                    unavailable or disabled. Select an active model below to continue.
                  </span>
                </div>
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
                        onClick={() =>
                          onJumpToSession(effectiveLocalGpuBusyNotice.activeSessionId)
                        }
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
            </div>
          </div>
        )}

      {showChangedFilesTray && (
        <div className="chat-changes-tray-dock">
          <div className="chat-changes-tray-inner">
            <ChangedFilesTray
              mode={trayMode}
              unreviewedFiles={unreviewedFiles}
              stagedChanges={effectiveStagedChanges}
              busy={changesBusy}
              onOpenFile={(item: TrayFileItem) => {
                const refs: FileDiffDrawerFileRef[] =
                  trayMode === "staged"
                    ? effectiveStagedChanges.map((sc) => ({
                      path: sc.path,
                      rel_path: sc.rel_path || sc.path,
                      source: "staged",
                      change_id: sc.change_id,
                    }))
                    : unreviewedFiles.map((uf) => ({
                      path: uf.canonical_path,
                      rel_path: uf.rel_path || uf.canonical_path,
                      source: "unreviewed",
                    }));
                const idx = Math.max(
                  0,
                  refs.findIndex((r) => r.path === item.path),
                );
                openDiffDrawer(refs, idx);
              }}
              onUndoFile={(item: TrayFileItem) => onUndoChanges?.([item.path])}
              onKeepFile={(item: TrayFileItem) => onKeepChanges?.([item.path])}
              onUndoAll={() => onUndoChanges?.()}
              onKeepAll={() => onKeepChanges?.()}
              onRejectFile={async (changeId: string) => {
                await onRevertChange?.(changeId);
              }}
              onAcceptFile={async (changeId: string) => {
                await onAcceptChange?.(changeId);
              }}
              onRejectAll={async () => {
                await onRevertAllChanges?.();
              }}
              onAcceptAll={async () => {
                await onAcceptAllChanges?.();
              }}
            />
          </div>
        </div>
      )}

      <ChatComposer
        draft={draft}
        onChangeDraft={setDraft}
        sessionMode={sessionMode}
        updatingMode={updatingMode}
        onChangeSessionMode={onChangeSessionMode}
        codingMode={codingMode}
        updatingCodingMode={updatingCodingMode}
        onChangeCodingMode={onChangeCodingMode}
        permissionMode={permissionMode}
        updatingPermissionMode={updatingPermissionMode}
        onChangePermissionMode={onChangePermissionMode}
        autoApplyEdits={autoApplyEdits}
        onChangeAutoApplyEdits={onChangeAutoApplyEdits}
        workspacePath={workspacePath}
        workspaceBranch={workspaceBranch}
        agentsMd={agentsMd}
        workspaceWarnings={workspaceWarnings}
        onAttachFolder={onAttachFolder}
        onClearWorkspaceFolder={onClearWorkspaceFolder}
        onNewChat={onNewChat}
        onCompactSession={onCompactSession}
        models={models}
        selectedProfile={selectedProfile}
        onSelectProfile={onSelectProfile}
        selectedModelUnavailable={showUnavailableBanner}
        webLlmMainActive={webLlmMainActive}
        onSelectWebLlmMain={onSelectWebLlmMain}
        reasoningEffort={reasoningEffort}
        onChangeReasoningEffort={onChangeReasoningEffort}
        sending={sending}
        stopping={stopping}
        localGpuLocked={localGpuLocked}
        currentModelPool={currentModelPool}
        onStopRun={onStopRun}
        onSendMessage={onSendMessage}
        onUploadImage={onUploadImage}
        workspaceAttachments={workspaceAttachments}
        workspaceRepos={workspaceRepos}
        onUploadWorkspaceFile={onUploadWorkspaceFile}
        onDeleteWorkspaceAttachment={onDeleteWorkspaceAttachment}
        onOpenCloneModal={() => setCloneModalOpen(true)}
        onUnshallowWorkspaceRepo={onUnshallowWorkspaceRepo}
        onDetachWorkspaceRepo={onDetachWorkspaceRepo}
        onDeleteWorkspaceRepo={onDeleteWorkspaceRepo}
        availableSkills={availableSkills}
        connectors={connectors}
        slashCommands={slashCommands}
        pinnedSkills={pinnedSkills}
        onUpdatePinnedSkills={onUpdatePinnedSkills}
        webLlmStatus={webLlmStatus}
        onOpenBrowser={onOpenBrowser}
        visionOpen={visionOpen}
        onToggleVision={() => setVisionOpen((prev) => !prev)}
        focusNonce={composerFocusNonce}
        pauseHint={pauseHint}
        onDismissPauseHint={onDismissPauseHint}
        liveStatusLabel={liveStatusLabel}
      />

      {onCloneWorkspaceRepo && (
        <GitHubCloneModal
          open={cloneModalOpen}
          onClose={() => setCloneModalOpen(false)}
          onConfirmClone={onCloneWorkspaceRepo}
        />
      )}

      <FileDiffDrawer
        open={diffDrawerOpen}
        files={diffDrawerFiles}
        activeIndex={diffDrawerIndex}
        diff={diffDrawerContent}
        loading={diffDrawerLoading}
        error={diffDrawerError}
        busy={changesBusy}
        onSelectIndex={(idx) => void loadDiffAtIndex(diffDrawerFiles, idx)}
        onClose={() => setDiffDrawerOpen(false)}
        onUndo={async (file) => {
          if (file.source === "staged" && file.change_id) {
            await onRevertChange?.(file.change_id);
          } else {
            await onUndoChanges?.([file.path]);
          }
          setDiffDrawerOpen(false);
        }}
        onKeep={async (file) => {
          if (file.source === "staged" && file.change_id) {
            await onAcceptChange?.(file.change_id);
          } else {
            await onKeepChanges?.([file.path]);
          }
          setDiffDrawerOpen(false);
        }}
      />
    </div>
  );
}
