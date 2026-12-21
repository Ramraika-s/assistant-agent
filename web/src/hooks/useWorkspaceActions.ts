import { useCallback, type MutableRefObject } from "react";

import { DaemonApiError, type DaemonApiClient } from "../lib/api";
import { useAppStore } from "../store/useAppStore";
import type {
  ApprovalDecision,
  CloneWorkspaceRepoRequest,
  SubagentBatchResponse,
  UploadImageRequest,
  WebLlmStatusResponse,
  WorkspaceRepoResponse,
} from "../types";
import { hasSuccessfulCloudConsult } from "./chatHelpers";

export interface UseWorkspaceActionsOptions {
  client: DaemonApiClient;
  activeSessionId: string | null;
  activeWorkspacePath: string | null;
  ensureActiveSession: (defaultTitle: string) => Promise<string>;
  setDraftWorkspacePath: (path: string | null) => void;
  setDiagnosticError: (err: string | null) => void;
  loadSessionWorkspace: (sessionId: string) => Promise<void>;
  loadSessionMessages: (sessionId: string) => Promise<void>;
  loadSessionSubagents: (sessionId: string) => Promise<void>;
  refreshPendingChanges: () => Promise<void>;
  refreshGlobals: (options?: { autoDismissWebLlm?: boolean }) => Promise<void>;
  dismissWebLlmAlertsForStatus: (status: WebLlmStatusResponse | null) => void;
  webLlmStatusRef: MutableRefObject<WebLlmStatusResponse | null>;
  setPersistedSubagentBatches: (
    updater: (prev: SubagentBatchResponse[]) => SubagentBatchResponse[],
  ) => void;
  setLiveSubagentBatches: (batches: SubagentBatchResponse[]) => void;
}

/**
 * Owns workspace folder attach/clear, GitHub repo clone/manage, file/image uploads,
 * vision inspection, staged diff accept/revert, and approval resolution callbacks.
 */
export function useWorkspaceActions({
  client,
  activeSessionId,
  activeWorkspacePath,
  ensureActiveSession,
  setDraftWorkspacePath,
  setDiagnosticError,
  loadSessionWorkspace,
  loadSessionMessages,
  loadSessionSubagents,
  refreshPendingChanges,
  refreshGlobals,
  dismissWebLlmAlertsForStatus,
  webLlmStatusRef,
  setPersistedSubagentBatches,
  setLiveSubagentBatches,
}: UseWorkspaceActionsOptions) {
  const codingPolicy = useAppStore((s) => s.codingPolicy);
  const setSessions = useAppStore((s) => s.setSessions);
  const setPendingApprovals = useAppStore((s) => s.setPendingApprovals);

  const handleAttachWorkspaceFolder = useCallback(async () => {
    const raw = window.prompt(
      "Enter an allowed local workspace folder path to pin to this chat:",
      activeWorkspacePath ?? codingPolicy?.active_workspace ?? "",
    );
    if (raw === null) {
      return;
    }
    const cleaned = raw.trim();
    if (!cleaned) {
      return;
    }
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftWorkspacePath(cleaned);
      return;
    }
    try {
      await useAppStore.getState().updateSession(activeSessionId, { workspace_path: cleaned });
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  }, [
    activeSessionId,
    activeWorkspacePath,
    codingPolicy?.active_workspace,
    setDiagnosticError,
    setDraftWorkspacePath,
  ]);

  const handleClearWorkspaceFolder = useCallback(async () => {
    setDiagnosticError(null);
    if (!activeSessionId) {
      setDraftWorkspacePath(null);
      return;
    }
    try {
      await useAppStore.getState().updateSession(activeSessionId, { workspace_path: null });
    } catch (err) {
      setDiagnosticError(err instanceof Error ? err.message : String(err));
    }
  }, [activeSessionId, setDiagnosticError, setDraftWorkspacePath]);

  const handleAcceptChange = useCallback(
    async (changeId: string) => {
      const res = await client.acceptCodingChange(changeId);
      await refreshPendingChanges();
      return res;
    },
    [client, refreshPendingChanges],
  );

  const handleRevertChange = useCallback(
    async (changeId: string, opts?: { force?: boolean }) => {
      const res = await client.revertCodingChange(changeId, opts);
      if (!res.conflict) {
        await refreshPendingChanges();
      }
      return res;
    },
    [client, refreshPendingChanges],
  );

  const handleAcceptAllChanges = useCallback(async () => {
    const res = await client.acceptAllCodingChanges();
    await refreshPendingChanges();
    return res;
  }, [client, refreshPendingChanges]);

  const handleRevertAllChanges = useCallback(
    async (opts?: { force?: boolean }) => {
      const res = await client.revertAllCodingChanges(opts);
      await refreshPendingChanges();
      return res;
    },
    [client, refreshPendingChanges],
  );

  const handleInspectVision = useCallback(
    async (path: string, prompt?: string) => {
      const resp = await client.inspectVision(path, prompt);
      void refreshGlobals();
      return resp;
    },
    [client, refreshGlobals],
  );

  const handleUploadImage = useCallback(
    async (payload: UploadImageRequest) => {
      return client.uploadImage(payload);
    },
    [client],
  );

  const handleUploadWorkspaceFile = useCallback(
    async (file: File) => {
      setDiagnosticError(null);
      const sid = await ensureActiveSession(file.name.slice(0, 48) || "Workspace Session");
      await client.uploadSessionFile(sid, file);
      await loadSessionWorkspace(sid);
      void refreshGlobals();
    },
    [client, ensureActiveSession, loadSessionWorkspace, refreshGlobals, setDiagnosticError],
  );

  const handleDeleteWorkspaceAttachment = useCallback(
    async (attachmentId: string) => {
      if (!activeSessionId) {
        return;
      }
      setDiagnosticError(null);
      await client.deleteSessionAttachment(activeSessionId, attachmentId);
      await loadSessionWorkspace(activeSessionId);
    },
    [activeSessionId, client, loadSessionWorkspace, setDiagnosticError],
  );

  const handleCloneWorkspaceRepo = useCallback(
    async (payload: Omit<CloneWorkspaceRepoRequest, "session_id">): Promise<WorkspaceRepoResponse> => {
      setDiagnosticError(null);
      const sid = await ensureActiveSession("GitHub Workspace Session");
      const cloned = await client.cloneWorkspaceRepo({
        ...payload,
        session_id: sid,
      });
      await loadSessionWorkspace(sid);
      void refreshGlobals();
      return cloned;
    },
    [client, ensureActiveSession, loadSessionWorkspace, refreshGlobals, setDiagnosticError],
  );

  const handleUnshallowWorkspaceRepo = useCallback(
    async (repoId: string) => {
      setDiagnosticError(null);
      await client.unshallowWorkspaceRepo(repoId);
      if (activeSessionId) {
        await loadSessionWorkspace(activeSessionId);
      }
    },
    [activeSessionId, client, loadSessionWorkspace, setDiagnosticError],
  );

  const handleDetachWorkspaceRepo = useCallback(
    async (repoId: string) => {
      if (!activeSessionId) {
        return;
      }
      setDiagnosticError(null);
      await client.detachSessionRepo(activeSessionId, repoId);
      await loadSessionWorkspace(activeSessionId);
    },
    [activeSessionId, client, loadSessionWorkspace, setDiagnosticError],
  );

  const handleDeleteWorkspaceRepo = useCallback(
    async (repoId: string) => {
      setDiagnosticError(null);
      await client.deleteWorkspaceRepo(repoId);
      if (activeSessionId) {
        await loadSessionWorkspace(activeSessionId);
      }
    },
    [activeSessionId, client, loadSessionWorkspace, setDiagnosticError],
  );

  const handleUpdatePinnedSkills = useCallback(
    async (nextSlugs: string[]) => {
      setDiagnosticError(null);
      const sid = await ensureActiveSession("Skills Session");
      const updated = await client.updateSessionPinnedSkills(sid, nextSlugs);
      setSessions((prev) =>
        prev.map((s) => (s.id === sid ? { ...s, pinned_skills: updated.pinned_skills } : s)),
      );
    },
    [client, ensureActiveSession, setDiagnosticError, setSessions],
  );

  const handleFetchAttachmentPreview = useCallback(
    (urlOrPath: string) => client.fetchUploadedImageBlobUrl(urlOrPath),
    [client],
  );

  const handleResolveApproval = useCallback(
    async (
      approvalId: string,
      decision: ApprovalDecision,
      options?: {
        send_pin?: string;
        payload_sha256?: string;
        approved_by?: string;
        feedback?: string;
      },
    ) => {
      setDiagnosticError(null);
      try {
        const res = await client.resolveApproval(approvalId, {
          decision,
          approved_by: options?.approved_by ?? "web-ui",
          ...(options?.send_pin !== undefined ? { send_pin: options.send_pin } : {}),
          ...(options?.payload_sha256 !== undefined
            ? { payload_sha256: options.payload_sha256 }
            : {}),
          ...(options?.feedback !== undefined ? { feedback: options.feedback } : {}),
        });
        setPendingApprovals((prev) => {
          const withoutResolved = prev.filter((a) => a.id !== approvalId);
          if (Array.isArray(res.pending_approvals) && res.pending_approvals.length > 0) {
            const nonBatch = res.batch_id
              ? withoutResolved.filter((a) => a.batch_id !== res.batch_id)
              : withoutResolved;
            const existingIds = new Set(nonBatch.map((a) => a.id));
            const fresh = res.pending_approvals.filter((a) => !existingIds.has(a.id));
            return [...nonBatch, ...fresh];
          }
          return withoutResolved;
        });
        if (Array.isArray(res.subagent_batches) && res.subagent_batches.length > 0) {
          setPersistedSubagentBatches((prev) => {
            const byId = new Map(prev.map((b) => [b.id, b]));
            for (const b of res.subagent_batches ?? []) {
              byId.set(b.id, b);
            }
            return Array.from(byId.values());
          });
        }
        if (res.batch_remaining_approvals === 0 || res.assistant_message !== null) {
          setLiveSubagentBatches([]);
        }
        const consultSucceeded =
          hasSuccessfulCloudConsult(res.tool_trace) ||
          hasSuccessfulCloudConsult(res.assistant_message?.tool_trace);
        if (consultSucceeded) {
          dismissWebLlmAlertsForStatus(webLlmStatusRef.current);
        }
        if (activeSessionId) {
          await loadSessionMessages(activeSessionId);
          await loadSessionSubagents(activeSessionId);
        }
        await refreshGlobals({ autoDismissWebLlm: consultSucceeded });
      } catch (err) {
        if (err instanceof DaemonApiError && err.isLlmUnavailable) {
          setDiagnosticError(`Local LLM unavailable (HTTP 503): ${err.detail}`);
        } else if (options !== undefined) {
          throw err;
        } else {
          setDiagnosticError(err instanceof Error ? err.message : String(err));
        }
      }
    },
    [
      activeSessionId,
      client,
      dismissWebLlmAlertsForStatus,
      loadSessionMessages,
      loadSessionSubagents,
      refreshGlobals,
      setDiagnosticError,
      setLiveSubagentBatches,
      setPendingApprovals,
      setPersistedSubagentBatches,
      webLlmStatusRef,
    ],
  );

  return {
    handleAttachWorkspaceFolder,
    handleClearWorkspaceFolder,
    handleAcceptChange,
    handleRevertChange,
    handleAcceptAllChanges,
    handleRevertAllChanges,
    handleInspectVision,
    handleUploadImage,
    handleUploadWorkspaceFile,
    handleDeleteWorkspaceAttachment,
    handleCloneWorkspaceRepo,
    handleUnshallowWorkspaceRepo,
    handleDetachWorkspaceRepo,
    handleDeleteWorkspaceRepo,
    handleUpdatePinnedSkills,
    handleFetchAttachmentPreview,
    handleResolveApproval,
  };
}
