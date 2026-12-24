import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

import type {
  CodingPolicyResponse,
  CodingStagedChange,
  GenerateCommitMessageRequest,
  UpdateCodingPolicyRequest,
  UpdateSessionRequest,
} from "@assistant-agent/ui/types";

import type { ActiveCommitModelContext } from "./commitMessage";
import { buildActiveEditorDiagnosticsContext } from "./diagnosticsFix";
import {
  DaemonIpcClient,
  DaemonIpcError,
  type CreateIdeSessionRequest,
  type ResolveApprovalParams,
  type SendMessageParams,
  type SessionWsHandle,
} from "./ipcClient";
import type { AgentLogger } from "./logger";
import type {
  EditorSelectionContext,
  HostBootstrapPayload,
  HostToWebviewMessage,
  PromptContextPayload,
  RpcMethod,
  WebviewToHostMessage,
} from "./protocol";
import {
  openCheckpointDiffEditor,
  openSessionChangeDiffEditor,
  openStagedDiffEditor,
  type StagedDiffContentProvider,
} from "./stagedDiff";
import type { AgentStatusBar } from "./statusBar";
import {
  checkDirectoryExists,
  getWorkspaceSessionId,
  isDirectoryCoveredByAllowlist,
  resolveGitBranch,
  setWorkspaceSessionId,
  validateRecreateFolderPath,
  type MementoLike,
  type WorkspaceTrustController,
} from "./workspaceTrust";

export const CHAT_VIEW_ID = "assistantAgent.chatView";

export function buildWebviewHtml(
  webview: vscode.Webview,
  extensionUri: vscode.Uri,
  nonce: string,
): string {
  const distWebviewDir = path.join(extensionUri.fsPath, "dist", "webview");
  const scriptUri = webview.asWebviewUri(
    vscode.Uri.joinPath(extensionUri, "dist", "webview", "assets", "index.js"),
  );
  const stylePath = path.join(distWebviewDir, "assets", "index.css");
  const hasStyle = fs.existsSync(stylePath);
  const styleUri = webview.asWebviewUri(
    vscode.Uri.joinPath(extensionUri, "dist", "webview", "assets", "index.css"),
  );

  // Strict CSP: no remote scripts, no eval, no external CDN fonts.
  const csp = [
    "default-src 'none'",
    `img-src ${webview.cspSource} data: blob:`,
    `font-src ${webview.cspSource} data:`,
    `style-src ${webview.cspSource} 'unsafe-inline'`,
    `script-src 'nonce-${nonce}'`,
    `connect-src 'none'`,
  ].join("; ");

  return `<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <meta http-equiv="Content-Security-Policy" content="${csp}" />
    <title>Assistant Agent</title>
    ${hasStyle ? `<link rel="stylesheet" href="${styleUri.toString()}" />` : ""}
  </head>
  <body>
    <div id="root"></div>
    <script nonce="${nonce}" type="module" src="${scriptUri.toString()}"></script>
  </body>
</html>`;
}

export class AgentChatViewProvider implements vscode.WebviewViewProvider, vscode.Disposable {
  private view: vscode.WebviewView | null = null;
  private activeWs: SessionWsHandle | null = null;
  private activeWsSessionId: string | null = null;
  private globalEventsWs: SessionWsHandle | null = null;
  private webviewReady = false;
  private pendingSelections: EditorSelectionContext[] = [];
  private pendingPrompts: PromptContextPayload[] = [];
  private pendingNewChat = false;
  private activeSessionId: string | null = null;
  private activeModelId: string | null = null;
  private activeModelAvailable = true;
  private workspaceWarning: string | null = null;
  private readonly disposables: vscode.Disposable[] = [];

  constructor(
    private readonly extensionUri: vscode.Uri,
    private readonly getIpcClient: () => DaemonIpcClient,
    private readonly stagedDiffProvider: StagedDiffContentProvider,
    private readonly workspaceState: MementoLike,
    private readonly trustController: WorkspaceTrustController,
    private readonly statusBar?: AgentStatusBar,
    private readonly logger?: AgentLogger,
  ) {
    this.activeSessionId = getWorkspaceSessionId(
      this.workspaceState,
      this.getActiveWorkspaceFolder(),
    );
    this.disposables.push(
      vscode.workspace.onDidChangeWorkspaceFolders(() => {
        const folder = this.getActiveWorkspaceFolder();
        this.activeSessionId = getWorkspaceSessionId(this.workspaceState, folder);
        void this.syncWorkspaceFolderState(folder);
      }),
      vscode.window.onDidChangeWindowState((state) => {
        if (state.focused && this.webviewReady && this.view) {
          void this.syncWorkspaceFolderState(this.getActiveWorkspaceFolder(), {
            refreshSessions: true,
          });
        }
      }),
      this.trustController.onDidChange((trusted) => {
        this.logger?.info(`Workspace trust changed: trusted=${trusted}`);
        this.postMessage({ type: "workspace_trust", trusted });
        const folder = this.getActiveWorkspaceFolder();
        void checkDirectoryExists(folder).then((exists) => {
          if (trusted && folder && exists) {
            void this.ensureTrustedWorkspaceBound(folder).finally(() => {
              void this.refreshAndPushWorkspaceSkills(folder, trusted);
            });
          } else {
            if (this.activeSessionId) {
              void this.getIpcClient()
                .patchSession(this.activeSessionId, { workspace_trusted: trusted })
                .catch(() => {
                  /* ignore transient patch failure */
                });
            }
            void this.refreshAndPushWorkspaceSkills(exists ? folder : null, trusted);
          }
        });
      }),
    );
  }

  getActiveWorkspaceFolder(): string | null {
    return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? null;
  }

  getActiveWorkspaceBranch(): string | null {
    return resolveGitBranch(this.getActiveWorkspaceFolder());
  }

  getActiveModelContext(): ActiveCommitModelContext {
    return {
      sessionId: this.activeSessionId,
      modelId: this.activeModelId,
      modelAvailable: this.activeModelAvailable,
    };
  }

  isWorkspaceTrusted(): boolean {
    return this.trustController.isTrusted;
  }

  private async ensureTrustedWorkspaceBound(
    folder: string,
    existingPolicy?: CodingPolicyResponse | null,
    targetSessionId?: string | null,
  ): Promise<{ policy: CodingPolicyResponse | null; warning: string | null }> {
    if (!this.trustController.isTrusted) {
      return { policy: existingPolicy ?? null, warning: null };
    }
    const client = this.getIpcClient();
    let policy = existingPolicy ?? null;
    let warning: string | null = null;

    try {
      if (!policy) {
        policy = await client.getCodingPolicy();
      }
      const allowed = policy.allowed_directories ?? [];
      const body: UpdateCodingPolicyRequest = {};
      if (!isDirectoryCoveredByAllowlist(folder, allowed)) {
        body.allowed_directories = [...allowed, folder];
      }
      if (Object.keys(body).length > 0) {
        policy = await client.patchCodingPolicy(body);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      warning = `Workspace folder could not be auto-registered: ${msg}`;
    }

    const sessionId = targetSessionId ?? this.activeSessionId;
    if (sessionId) {
      try {
        await client.patchSession(sessionId, {
          workspace_path: folder,
          workspace_trusted: true,
        });
      } catch (err) {
        if (!warning) {
          const msg = err instanceof Error ? err.message : String(err);
          warning = `Could not bind workspace path to session: ${msg}`;
        }
      }
    }

    this.workspaceWarning = warning;
    if (this.webviewReady && this.view) {
      this.postMessage({ type: "workspace_warning", message: warning });
    }
    return { policy, warning };
  }

  resolveWebviewView(webviewView: vscode.WebviewView): void {
    this.view = webviewView;
    this.webviewReady = false;

    const webview = webviewView.webview;
    webview.options = {
      enableScripts: true,
      localResourceRoots: [vscode.Uri.joinPath(this.extensionUri, "dist", "webview")],
    };

    const nonce = crypto.randomBytes(24).toString("base64");
    webview.html = buildWebviewHtml(webview, this.extensionUri, nonce);

    const msgSub = webview.onDidReceiveMessage((raw: unknown) => {
      void this.handleWebviewMessage(raw as WebviewToHostMessage);
    });

    const visSub =
      typeof webviewView.onDidChangeVisibility === "function"
        ? webviewView.onDidChangeVisibility(() => {
            if (webviewView.visible && this.webviewReady) {
              void this.syncWorkspaceFolderState(this.getActiveWorkspaceFolder(), {
                refreshSessions: true,
              });
            }
          })
        : null;

    const disposeSub = webviewView.onDidDispose(() => {
      if (this.view === webviewView) {
        this.view = null;
        this.webviewReady = false;
        this.closeActiveWs();
        this.closeGlobalEventsWs();
      }
      msgSub.dispose();
      visSub?.dispose();
      disposeSub.dispose();
    });
  }

  postMessage(message: HostToWebviewMessage): void {
    if (!this.view) {
      return;
    }
    void this.view.webview.postMessage(message);
  }

  sendSelectionToWebview(selection: EditorSelectionContext): void {
    if (this.webviewReady && this.view) {
      this.postMessage({ type: "selection_context", selection });
    } else {
      this.pendingSelections.push(selection);
    }
  }

  sendPromptContextToWebview(context: PromptContextPayload): void {
    if (this.webviewReady && this.view) {
      this.postMessage({ type: "prompt_context", context });
    } else {
      this.pendingPrompts.push(context);
    }
  }

  triggerNewChat(): void {
    if (this.webviewReady && this.view) {
      this.postMessage({ type: "new_chat_command" });
    } else {
      this.pendingNewChat = true;
    }
  }

  private closeGlobalEventsWs(): void {
    if (this.globalEventsWs) {
      this.globalEventsWs.close();
      this.globalEventsWs = null;
    }
  }

  private ensureGlobalEventsWs(): void {
    if (this.globalEventsWs) {
      return;
    }
    const client = this.getIpcClient();
    if (typeof client.connectGlobalEventsWs !== "function") {
      return;
    }
    this.globalEventsWs = client.connectGlobalEventsWs(
      (event) => {
        if (this.webviewReady && this.view) {
          this.postMessage({ type: "ws_event", sessionId: null, event });
        }
      },
      {
        onError: (err) => {
          this.logger?.warn(`Global events WS error: ${err.message}`);
        },
      },
    );
  }

  private async syncWorkspaceFolderState(
    folder: string | null,
    options?: { refreshSessions?: boolean },
  ): Promise<void> {
    const exists = folder ? await checkDirectoryExists(folder) : false;
    const branch = exists ? resolveGitBranch(folder) : null;
    if (this.webviewReady && this.view) {
      this.postMessage({
        type: "workspace_folder",
        path: folder,
        branch,
        exists,
      });
    }
    if (this.trustController.isTrusted && folder && exists) {
      void this.ensureTrustedWorkspaceBound(folder);
    }
    void this.refreshAndPushWorkspaceSkills(exists ? folder : null, this.trustController.isTrusted);
    if (options?.refreshSessions && this.webviewReady && this.view) {
      try {
        const sessions = await this.getIpcClient().listSessions(100);
        this.postMessage({ type: "sessions_synced", sessions });
      } catch {
        /* ignore transient session refresh errors */
      }
    }
  }

  private flushPendingUiEvents(): void {
    const folder = this.getActiveWorkspaceFolder();
    void checkDirectoryExists(folder).then((exists) => {
      this.postMessage({
        type: "workspace_folder",
        path: folder,
        branch: exists ? resolveGitBranch(folder) : null,
        exists,
      });
    });
    this.postMessage({
      type: "workspace_trust",
      trusted: this.trustController.isTrusted,
    });
    if (this.workspaceWarning) {
      this.postMessage({
        type: "workspace_warning",
        message: this.workspaceWarning,
      });
    }
    if (this.pendingNewChat) {
      this.pendingNewChat = false;
      this.postMessage({ type: "new_chat_command" });
    }
    if (this.pendingSelections.length > 0) {
      const queued = [...this.pendingSelections];
      this.pendingSelections = [];
      for (const sel of queued) {
        this.postMessage({ type: "selection_context", selection: sel });
      }
    }
    if (this.pendingPrompts.length > 0) {
      const queued = [...this.pendingPrompts];
      this.pendingPrompts = [];
      for (const ctx of queued) {
        this.postMessage({ type: "prompt_context", context: ctx });
      }
    }
  }

  private closeActiveWs(): void {
    if (this.activeWs) {
      this.activeWs.close();
      this.activeWs = null;
    }
    this.activeWsSessionId = null;
  }

  private subscribeSession(sessionId: string | null): { ok: boolean } {
    if (!sessionId) {
      this.closeActiveWs();
      this.postMessage({ type: "ws_status", sessionId: null, state: "disconnected" });
      return { ok: true };
    }
    if (this.activeWsSessionId === sessionId && this.activeWs) {
      return { ok: true };
    }
    this.closeActiveWs();
    this.activeWsSessionId = sessionId;
    const client = this.getIpcClient();
    this.activeWs = client.connectSessionWs(
      sessionId,
      (event) => {
        if (this.activeWsSessionId === sessionId) {
          this.postMessage({ type: "ws_event", sessionId, event });
        }
      },
      {
        onStatus: (state, attempt) => {
          this.logger?.info(
            `Session WS status (session=${sessionId}, state=${state}${attempt ? `, attempt=${attempt}` : ""})`,
          );
          if (this.activeWsSessionId === sessionId || state === "disconnected") {
            this.postMessage({ type: "ws_status", sessionId, state, attempt });
          }
        },
        onError: (err) => {
          this.logger?.warn(`Session WS error (session=${sessionId}): ${err.message}`);
        },
      },
    );
    return { ok: true };
  }

  private async handleWebviewMessage(msg: WebviewToHostMessage): Promise<void> {
    if (!msg || typeof msg !== "object") {
      return;
    }
    if (msg.type === "webview_ready") {
      this.webviewReady = true;
      this.ensureGlobalEventsWs();
      this.flushPendingUiEvents();
      return;
    }
    if (msg.type !== "rpc_request" || typeof msg.id !== "string") {
      return;
    }

    try {
      const result = await this.dispatchRpc(msg.method, msg.params ?? {});
      this.postMessage({ type: "rpc_response", id: msg.id, ok: true, result });
    } catch (err) {
      if (err instanceof DaemonIpcError) {
        this.logger?.error(
          `RPC failed (method=${msg.method}, status=${err.status}, code=${err.code ?? "none"}): ${err.detail}`,
        );
        this.postMessage({
          type: "rpc_response",
          id: msg.id,
          ok: false,
          error: {
            message: err.detail,
            status: err.status,
            code: err.code,
            ...(err.active_session_id ? { active_session_id: err.active_session_id } : {}),
            ...(err.active_session_title
              ? { active_session_title: err.active_session_title }
              : {}),
            ...(err.active_run_id ? { active_run_id: err.active_run_id } : {}),
            ...(err.resource_pool ? { resource_pool: err.resource_pool } : {}),
            ...(err.drifted_files.length > 0 ? { drifted_files: err.drifted_files } : {}),
          },
        });
        return;
      }
      const errMsg = err instanceof Error ? err.message : String(err);
      this.logger?.error(`RPC failed (method=${msg.method}): ${errMsg}`);
      this.postMessage({
        type: "rpc_response",
        id: msg.id,
        ok: false,
        error: {
          message: errMsg,
        },
      });
    }
  }

  private async refreshAndPushWorkspaceSkills(
    folder: string | null,
    trusted: boolean,
  ): Promise<void> {
    if (!this.webviewReady || !this.view) {
      return;
    }
    try {
      const client = this.getIpcClient();
      const res = await client.listSkills(
        folder ? { workspacePath: folder, workspaceTrusted: trusted } : undefined,
      );
      this.postMessage({
        type: "workspace_skills",
        skills: res.skills ?? [],
        agentsMd: res.agents_md ?? null,
        warnings: res.warnings ?? [],
      });
    } catch (err) {
      this.logger?.warn(
        `Failed to refresh workspace skills: ${err instanceof Error ? err.message : String(err)}`,
      );
    }
  }

  private async loadBootstrap(): Promise<HostBootstrapPayload> {
    const client = this.getIpcClient();
    const workspaceFolder = this.getActiveWorkspaceFolder();
    const workspaceExists = workspaceFolder ? await checkDirectoryExists(workspaceFolder) : false;
    const workspaceBranch = workspaceExists ? resolveGitBranch(workspaceFolder) : null;
    const workspaceTrusted = this.trustController.isTrusted;
    const savedSessionId = getWorkspaceSessionId(this.workspaceState, workspaceFolder);
    let health = null;
    let healthError: string | null = null;
    try {
      health = await client.getHealth();
    } catch (err) {
      healthError = err instanceof Error ? err.message : String(err);
    }

    if (!health) {
      this.statusBar?.update({ offline: true, running: false });
      return {
        socketPath: client.socketPath,
        workspaceFolder,
        workspaceExists,
        workspaceBranch,
        workspaceTrusted,
        workspaceWarning: null,
        lastSessionId: savedSessionId,
        health: null,
        healthError,
        models: [],
        sessions: [],
        codingPolicy: null,
        pendingApprovals: [],
        pendingChanges: [],
        activeRuns: [],
        connectors: [],
        slashCommands: [],
        availableSkills: [],
        agentsMd: null,
        skillWarnings: [],
        webLlmStatus: null,
      };
    }

    const [
      models,
      sessions,
      fetchedPolicy,
      pendingApprovals,
      changesResp,
      activeRuns,
      connectorsResp,
      skillsResp,
      webLlmStatus,
    ] = await Promise.all([
      client.listModels().catch(() => []),
      client.listSessions(100).catch(() => []),
      client.getCodingPolicy().catch(() => null),
      client.listApprovals("pending").catch(() => []),
      client.getPendingChanges().catch(() => ({ changes: [] })),
      client.getActiveRuns().catch(() => []),
      client.getConnectors().catch(() => ({ connectors: [], commands: [] })),
      client
        .listSkills(
          workspaceFolder && workspaceExists
            ? { workspacePath: workspaceFolder, workspaceTrusted }
            : undefined,
        )
        .catch(() => ({
          skills: [],
          skills_dir: "skills",
          revision: 0,
          total: 0,
          enabled_count: 0,
          warnings: [],
          agents_md: null,
        })),
      client.getWebLlmStatus().catch(() => null),
    ]);

    const pendingChanges = changesResp.changes ?? [];
    const lastSession = savedSessionId
      ? sessions.find((s) => s.id === savedSessionId) ?? null
      : null;
    const resolvedLastSessionId = lastSession ? lastSession.id : null;
    this.activeSessionId = resolvedLastSessionId;

    if (lastSession) {
      this.activeModelId = lastSession.last_model_id ?? lastSession.model_profile ?? null;
      this.activeModelAvailable = lastSession.last_model_available !== false;
    } else if (models.length > 0) {
      const def =
        models.find((m) => !m.is_cloud && !m.hidden_in_selector)?.name ?? models[0].name;
      this.activeModelId = def;
      this.activeModelAvailable = true;
    }

    let codingPolicy = fetchedPolicy;
    let workspaceWarning: string | null = null;
    if (workspaceTrusted && workspaceFolder && workspaceExists) {
      const bound = await this.ensureTrustedWorkspaceBound(
        workspaceFolder,
        fetchedPolicy,
        resolvedLastSessionId,
      );
      codingPolicy = bound.policy;
      workspaceWarning = bound.warning;
    }

    this.statusBar?.update({
      offline: false,
      running: activeRuns.length > 0,
      stagedCount: pendingChanges.length,
      approvalCount: pendingApprovals.length,
    });

    return {
      socketPath: client.socketPath,
      workspaceFolder,
      workspaceExists,
      workspaceBranch,
      workspaceTrusted,
      workspaceWarning,
      lastSessionId: resolvedLastSessionId,
      health,
      healthError: null,
      models,
      sessions,
      codingPolicy,
      pendingApprovals,
      pendingChanges,
      activeRuns,
      connectors: connectorsResp.connectors ?? [],
      slashCommands: connectorsResp.commands ?? [],
      availableSkills: skillsResp.skills ?? [],
      agentsMd: skillsResp.agents_md ?? null,
      skillWarnings: skillsResp.warnings ?? [],
      webLlmStatus,
    };
  }

  private async dispatchRpc(
    method: RpcMethod,
    params: Record<string, unknown>,
  ): Promise<unknown> {
    const client = this.getIpcClient();
    switch (method) {
      case "bootstrap":
        return this.loadBootstrap();
      case "getHealth":
        return client.getHealth();
      case "listModels":
        return client.listModels();
      case "listSkills": {
        const wsPath =
          typeof params.workspacePath === "string"
            ? params.workspacePath
            : params.workspacePath === null
              ? null
              : this.getActiveWorkspaceFolder();
        const wsTrusted =
          typeof params.workspaceTrusted === "boolean"
            ? params.workspaceTrusted
            : this.trustController.isTrusted;
        return client.listSkills(
          wsPath ? { workspacePath: wsPath, workspaceTrusted: wsTrusted } : undefined,
        );
      }
      case "listSessions":
        return client.listSessions(
          typeof params.limit === "number" ? params.limit : 100,
        );
      case "getSession":
        return client.getSession(String(params.sessionId ?? ""));
      case "getMessages":
        return client.getMessages(String(params.sessionId ?? ""));
      case "getSessionContext":
        return client.getSessionContext(String(params.sessionId ?? ""), {
          modelProfile:
            typeof params.modelProfile === "string" ? params.modelProfile : undefined,
          reasoningEffort:
            typeof params.reasoningEffort === "string" ? params.reasoningEffort : undefined,
        });
      case "compactSession":
        return client.compactSession(String(params.sessionId ?? ""), {
          model_profile:
            typeof params.modelProfile === "string" ? params.modelProfile : undefined,
        });
      case "getSessionSubagents":
        return client.getSessionSubagents(String(params.sessionId ?? ""));
      case "getSessionRun":
        return client.getSessionRun(String(params.sessionId ?? ""));
      case "createSession": {
        const req = params as unknown as CreateIdeSessionRequest;
        const trusted = this.trustController.isTrusted;
        const activeFolder = req.workspace_path ?? this.getActiveWorkspaceFolder();
        const wsExists = activeFolder ? await checkDirectoryExists(activeFolder) : false;
        const defaultMode = trusted && wsExists ? "code" : trusted ? "ask" : "plan";
        const requestedMode = req.coding_mode ?? defaultMode;
        const safeCodingMode = !trusted && requestedMode === "code" ? "plan" : requestedMode;
        const safeAutoApply = !trusted ? false : req.auto_apply_edits;
        const created = await client.createSession({
          ...req,
          coding_mode: safeCodingMode,
          auto_apply_edits: safeAutoApply,
          workspace_trusted: trusted,
          client_source: "ide",
        });
        this.activeSessionId = created.id;
        this.activeModelId = created.last_model_id ?? created.model_profile ?? this.activeModelId;
        this.activeModelAvailable = created.last_model_available !== false;
        await setWorkspaceSessionId(
          this.workspaceState,
          this.getActiveWorkspaceFolder(),
          created.id,
        );
        return created;
      }
      case "patchSession": {
        const sessionId = String(params.sessionId ?? "");
        const body = { ...((params.body ?? {}) as UpdateSessionRequest) };
        if (!this.trustController.isTrusted) {
          if (body.coding_mode === "code") {
            throw new DaemonIpcError(
              403,
              "Code mode is disabled in Restricted Mode. Trust this workspace to enable file edits.",
              "workspace_untrusted",
            );
          }
          if (body.auto_apply_edits === true) {
            throw new DaemonIpcError(
              403,
              "Auto-apply edits are disabled in Restricted Mode. Trust this workspace first.",
              "workspace_untrusted",
            );
          }
          if (body.workspace_trusted === true) {
            body.workspace_trusted = false;
          }
        }
        const updated = await client.patchSession(sessionId, body);
        if (sessionId === this.activeSessionId) {
          this.activeModelId = updated.last_model_id ?? updated.model_profile ?? this.activeModelId;
          this.activeModelAvailable = updated.last_model_available !== false;
        }
        return updated;
      }
      case "deleteSession": {
        const sessionId = String(params.sessionId ?? "");
        const deleted = await client.deleteSession(sessionId);
        if (sessionId === this.activeSessionId) {
          this.activeSessionId = null;
          await setWorkspaceSessionId(
            this.workspaceState,
            this.getActiveWorkspaceFolder(),
            null,
          );
        }
        return deleted;
      }
      case "getCodingPolicy":
        return client.getCodingPolicy();
      case "patchCodingPolicy": {
        const body = (params.body ?? {}) as UpdateCodingPolicyRequest;
        if (!this.trustController.isTrusted) {
          throw new DaemonIpcError(
            403,
            "Coding policy changes are disabled in Restricted Mode. Trust this workspace first.",
            "workspace_untrusted",
          );
        }
        return client.patchCodingPolicy(body);
      }
      case "getPendingChanges": {
        const res = await client.getPendingChanges(
          typeof params.sessionId === "string" ? params.sessionId : null,
        );
        return res.changes ?? [];
      }
      case "acceptStagedChange":
        return client.acceptStagedChange(String(params.changeId ?? ""));
      case "revertStagedChange":
        return client.revertStagedChange(String(params.changeId ?? ""), {
          force: Boolean(params.force),
        });
      case "acceptAllStagedChanges":
        return client.acceptAllStagedChanges(
          typeof params.sessionId === "string" ? params.sessionId : null,
        );
      case "revertAllStagedChanges":
        return client.revertAllStagedChanges(
          typeof params.sessionId === "string" ? params.sessionId : null,
          { force: Boolean(params.force) },
        );
      case "openStagedDiff": {
        const change = params.change as CodingStagedChange;
        if (!change || !change.change_id || !change.path) {
          throw new Error("Invalid staged change payload");
        }
        await openStagedDiffEditor(this.stagedDiffProvider, change);
        return { ok: true };
      }
      case "openCheckpointDiff": {
        const filePath = String(params.filePath ?? "");
        if (!filePath) {
          throw new Error("Missing checkpoint filePath");
        }
        await openCheckpointDiffEditor(this.stagedDiffProvider, filePath);
        return { ok: true };
      }
      case "getSessionChanges":
        return client.getSessionChanges(String(params.sessionId ?? ""));
      case "getChangeDiff":
        return client.getChangeDiff(
          String(params.sessionId ?? ""),
          String(params.path ?? ""),
        );
      case "keepChanges":
        return client.keepChanges(
          String(params.sessionId ?? ""),
          Array.isArray(params.paths)
            ? params.paths.filter((p): p is string => typeof p === "string")
            : undefined,
        );
      case "undoChanges":
        return client.undoChanges(
          String(params.sessionId ?? ""),
          Array.isArray(params.paths)
            ? params.paths.filter((p): p is string => typeof p === "string")
            : undefined,
        );
      case "openChangeDiff": {
        const sid = String(params.sessionId ?? "");
        const filePath = String(params.path ?? "");
        if (!sid || !filePath) {
          throw new Error("Missing sessionId or path for openChangeDiff");
        }
        const diff = await client.getChangeDiff(sid, filePath);
        await openSessionChangeDiffEditor(this.stagedDiffProvider, diff);
        return { ok: true };
      }
      case "getActiveDiagnostics":
        return buildActiveEditorDiagnosticsContext(this.getActiveWorkspaceFolder());
      case "manageWorkspaceTrust":
        await vscode.commands.executeCommand("workbench.action.manageTrust");
        return { ok: true };
      case "openFolder":
        await vscode.commands.executeCommand("vscode.openFolder");
        return { ok: true };
      case "recreateWorkspaceFolder": {
        const targetPath = typeof params.path === "string" ? params.path : "";
        let protectedDirs: string[] = [];
        try {
          const policy = await client.getCodingPolicy();
          protectedDirs = policy.protected_directories ?? [];
        } catch {
          protectedDirs = [];
        }
        const validation = validateRecreateFolderPath(targetPath, { protectedDirs });
        if (!validation.ok) {
          throw new DaemonIpcError(403, validation.reason, "forbidden_path");
        }
        await fs.promises.mkdir(validation.resolved, { recursive: true });
        const branch = resolveGitBranch(validation.resolved);
        if (this.trustController.isTrusted) {
          await this.ensureTrustedWorkspaceBound(validation.resolved);
        }
        if (this.webviewReady && this.view) {
          this.postMessage({
            type: "workspace_folder",
            path: validation.resolved,
            branch,
            exists: true,
          });
        }
        await this.refreshAndPushWorkspaceSkills(validation.resolved, this.trustController.isTrusted);
        return { ok: true, path: validation.resolved, branch };
      }
      case "setActiveSessionMemory": {
        const sessionId =
          typeof params.sessionId === "string" && params.sessionId.trim()
            ? params.sessionId.trim()
            : null;
        this.activeSessionId = sessionId;
        if (typeof params.modelId === "string" && params.modelId.trim()) {
          this.activeModelId = params.modelId.trim();
        }
        if (typeof params.modelAvailable === "boolean") {
          this.activeModelAvailable = params.modelAvailable;
        }
        await setWorkspaceSessionId(
          this.workspaceState,
          this.getActiveWorkspaceFolder(),
          sessionId,
        );
        return { ok: true };
      }
      case "reportStatus": {
        this.statusBar?.update({
          offline: Boolean(params.offline),
          running: Boolean(params.running),
          stagedCount: typeof params.stagedCount === "number" ? params.stagedCount : 0,
          approvalCount: typeof params.approvalCount === "number" ? params.approvalCount : 0,
        });
        return { ok: true };
      }
      case "listCheckpoints": {
        const res = await client.listCheckpoints(
          typeof params.sessionId === "string" ? params.sessionId : null,
        );
        return res.checkpoints ?? [];
      }
      case "restoreCheckpoint":
        return client.restoreCheckpoint(String(params.turnId ?? ""), {
          session_id: String(params.sessionId ?? ""),
          force: Boolean(params.force),
        });
      case "generateCommitMessage":
        return client.generateCommitMessage(
          (params ?? {}) as unknown as GenerateCommitMessageRequest,
        );
      case "listApprovals":
        return client.listApprovals(
          typeof params.status === "string"
            ? (params.status as "pending" | "approved" | "denied" | "expired")
            : undefined,
          typeof params.sessionId === "string" ? params.sessionId : null,
        );
      case "resolveApproval": {
        const body: ResolveApprovalParams = {
          decision: params.decision as ResolveApprovalParams["decision"],
          approved_by:
            typeof params.approved_by === "string" ? params.approved_by : "ide_user",
          ...(typeof params.send_pin === "string" ? { send_pin: params.send_pin } : {}),
          ...(typeof params.payload_sha256 === "string"
            ? { payload_sha256: params.payload_sha256 }
            : {}),
          ...(typeof params.feedback === "string" ? { feedback: params.feedback } : {}),
        };
        return client.resolveApproval(String(params.approvalId ?? ""), body, { wait: false });
      }
      case "sendMessage": {
        const sessionId = String(params.sessionId ?? "");
        const rawBody = { ...((params.body ?? {}) as Record<string, unknown>) };
        // BUG-01: Daemon ChatRequest forbids coding_mode (persisted via PATCH /sessions/{id}).
        delete rawBody.coding_mode;
        rawBody.workspace_trusted = this.trustController.isTrusted;
        const body = rawBody as unknown as SendMessageParams;
        if (typeof body.model_profile === "string" && body.model_profile.trim()) {
          this.activeModelId = body.model_profile.trim();
        }
        this.subscribeSession(sessionId);
        return client.sendMessage(sessionId, body, { wait: false });
      }
      case "cancelRun":
        return client.cancelRun(String(params.sessionId ?? ""));
      case "uploadImage":
        return client.uploadImage(
          params.body as unknown as Parameters<DaemonIpcClient["uploadImage"]>[0],
        );
      case "subscribeSession":
        return this.subscribeSession(
          typeof params.sessionId === "string" ? params.sessionId : null,
        );
      default:
        throw new Error(`Unsupported RPC method: ${String(method)}`);
    }
  }

  dispose(): void {
    this.closeActiveWs();
    this.closeGlobalEventsWs();
    for (const d of this.disposables) {
      d.dispose();
    }
    this.disposables.length = 0;
  }
}
