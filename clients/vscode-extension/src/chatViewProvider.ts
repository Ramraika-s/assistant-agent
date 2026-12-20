import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

import type {
  CodingStagedChange,
  GenerateCommitMessageRequest,
  UpdateCodingPolicyRequest,
  UpdateSessionRequest,
} from "@assistant-agent/ui/types";

import {
  DaemonIpcClient,
  DaemonIpcError,
  type CreateIdeSessionRequest,
  type ResolveApprovalParams,
  type SendMessageParams,
  type SessionWsHandle,
} from "./ipcClient";
import type {
  EditorSelectionContext,
  HostBootstrapPayload,
  HostToWebviewMessage,
  RpcMethod,
  WebviewToHostMessage,
} from "./protocol";
import { openStagedDiffEditor, type StagedDiffContentProvider } from "./stagedDiff";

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
  private webviewReady = false;
  private pendingSelections: EditorSelectionContext[] = [];
  private pendingNewChat = false;
  private readonly disposables: vscode.Disposable[] = [];

  constructor(
    private readonly extensionUri: vscode.Uri,
    private readonly getIpcClient: () => DaemonIpcClient,
    private readonly stagedDiffProvider: StagedDiffContentProvider,
  ) {
    this.disposables.push(
      vscode.workspace.onDidChangeWorkspaceFolders(() => {
        this.postMessage({
          type: "workspace_folder",
          path: this.getActiveWorkspaceFolder(),
        });
      }),
    );
  }

  getActiveWorkspaceFolder(): string | null {
    return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? null;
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

    const disposeSub = webviewView.onDidDispose(() => {
      if (this.view === webviewView) {
        this.view = null;
        this.webviewReady = false;
        this.closeActiveWs();
      }
      msgSub.dispose();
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

  triggerNewChat(): void {
    if (this.webviewReady && this.view) {
      this.postMessage({ type: "new_chat_command" });
    } else {
      this.pendingNewChat = true;
    }
  }

  private flushPendingUiEvents(): void {
    this.postMessage({
      type: "workspace_folder",
      path: this.getActiveWorkspaceFolder(),
    });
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
          if (this.activeWsSessionId === sessionId || state === "disconnected") {
            this.postMessage({ type: "ws_status", sessionId, state, attempt });
          }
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
        this.postMessage({
          type: "rpc_response",
          id: msg.id,
          ok: false,
          error: {
            message: err.detail,
            status: err.status,
            code: err.code,
            ...(err.drifted_files.length > 0 ? { drifted_files: err.drifted_files } : {}),
          },
        });
        return;
      }
      this.postMessage({
        type: "rpc_response",
        id: msg.id,
        ok: false,
        error: {
          message: err instanceof Error ? err.message : String(err),
        },
      });
    }
  }

  private async loadBootstrap(): Promise<HostBootstrapPayload> {
    const client = this.getIpcClient();
    const workspaceFolder = this.getActiveWorkspaceFolder();
    let health = null;
    let healthError: string | null = null;
    try {
      health = await client.getHealth();
    } catch (err) {
      healthError = err instanceof Error ? err.message : String(err);
    }

    if (!health) {
      return {
        socketPath: client.socketPath,
        workspaceFolder,
        health: null,
        healthError,
        models: [],
        sessions: [],
        codingPolicy: null,
        pendingApprovals: [],
        pendingChanges: [],
        activeRuns: [],
      };
    }

    const [models, sessions, codingPolicy, pendingApprovals, changesResp, activeRuns] =
      await Promise.all([
        client.listModels().catch(() => []),
        client.listSessions(100).catch(() => []),
        client.getCodingPolicy().catch(() => null),
        client.listApprovals("pending").catch(() => []),
        client.getPendingChanges().catch(() => ({ changes: [] })),
        client.getActiveRuns().catch(() => []),
      ]);

    return {
      socketPath: client.socketPath,
      workspaceFolder,
      health,
      healthError: null,
      models,
      sessions,
      codingPolicy,
      pendingApprovals,
      pendingChanges: changesResp.changes ?? [],
      activeRuns,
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
      case "createSession":
        return client.createSession({
          ...(params as unknown as CreateIdeSessionRequest),
          client_source: "ide",
        });
      case "patchSession":
        return client.patchSession(
          String(params.sessionId ?? ""),
          (params.body ?? {}) as UpdateSessionRequest,
        );
      case "deleteSession":
        return client.deleteSession(String(params.sessionId ?? ""));
      case "getCodingPolicy":
        return client.getCodingPolicy();
      case "patchCodingPolicy":
        return client.patchCodingPolicy(
          (params.body ?? {}) as UpdateCodingPolicyRequest,
        );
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
        return client.resolveApproval(String(params.approvalId ?? ""), body);
      }
      case "sendMessage":
        return client.sendMessage(
          String(params.sessionId ?? ""),
          (params.body ?? {}) as SendMessageParams,
        );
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
    for (const d of this.disposables) {
      d.dispose();
    }
    this.disposables.length = 0;
  }
}
