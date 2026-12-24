import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

import { AgentChatViewProvider, CHAT_VIEW_ID } from "./chatViewProvider";
import { runGenerateCommitMessageCommand } from "./commitMessage";
import {
  AssistantDiagnosticsCodeActionProvider,
  buildActiveEditorDiagnosticsContext,
} from "./diagnosticsFix";
import { DaemonIpcClient } from "./ipcClient";
import { AgentLogger } from "./logger";
import {
  BASELINE_DIFF_SCHEME,
  openStagedDiffEditor,
  STAGED_DIFF_SCHEME,
  StagedDiffContentProvider,
} from "./stagedDiff";
import { AgentStatusBar } from "./statusBar";
import { TerminalFixController } from "./terminalFix";
import { WorkspaceTrustController } from "./workspaceTrust";

let activeClient: DaemonIpcClient | null = null;
let activeProvider: AgentChatViewProvider | null = null;

function findCandidateSocketPath(extensionPath: string): string {
  const configured = vscode.workspace
    .getConfiguration("assistantAgent")
    .get<string>("ipcSocketPath", "")
    .trim();
  if (configured) {
    return configured;
  }

  const envOverride = process.env.ASSISTANT_IPC_SOCK?.trim();
  if (envOverride) {
    return envOverride;
  }

  const candidates: string[] = [];
  const wsFolder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
  if (wsFolder) {
    candidates.push(path.join(wsFolder, "runtime", "ipc", "assistant-agent.sock"));
  }
  // When running from <repo>/clients/vscode-extension
  candidates.push(path.resolve(extensionPath, "..", "..", "runtime", "ipc", "assistant-agent.sock"));
  // Walk parents of extensionPath in case packaged under <repo>/vscode/...
  let dir = extensionPath;
  for (let i = 0; i < 6; i += 1) {
    const candidate = path.join(dir, "runtime", "ipc", "assistant-agent.sock");
    if (!candidates.includes(candidate)) {
      candidates.push(candidate);
    }
    const parent = path.dirname(dir);
    if (parent === dir) {
      break;
    }
    dir = parent;
  }

  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return candidate;
    }
  }
  return candidates[0];
}

function getOrCreateClient(extensionPath: string): DaemonIpcClient {
  const desiredPath = findCandidateSocketPath(extensionPath);
  if (activeClient && activeClient.socketPath === desiredPath) {
    return activeClient;
  }
  if (activeClient) {
    activeClient.dispose();
  }
  activeClient = new DaemonIpcClient(desiredPath);
  return activeClient;
}

export function activate(context: vscode.ExtensionContext): void {
  const logger = new AgentLogger();
  const stagedDiffProvider = new StagedDiffContentProvider();
  const trustController = new WorkspaceTrustController();
  const statusBar = new AgentStatusBar();
  const socketPath = findCandidateSocketPath(context.extensionPath);
  const wsFolder = vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? "(none)";
  logger.info(
    `Activating assistant-ide-agent (workspace=${wsFolder}, trusted=${trustController.isTrusted}, socket=${socketPath})`,
  );
  const provider = new AgentChatViewProvider(
    context.extensionUri,
    () => getOrCreateClient(context.extensionPath),
    stagedDiffProvider,
    context.workspaceState,
    trustController,
    statusBar,
    logger,
  );
  activeProvider = provider;

  const terminalFix = new TerminalFixController(async (promptCtx) => {
    await vscode.commands.executeCommand(`${CHAT_VIEW_ID}.focus`);
    provider.sendPromptContextToWebview(promptCtx);
  });

  const refreshInitialStatus = async () => {
    try {
      const client = getOrCreateClient(context.extensionPath);
      await client.getHealth();
      const [approvals, changes, activeRuns] = await Promise.all([
        client.listApprovals("pending").catch(() => []),
        client.getPendingChanges().catch(() => ({ changes: [] })),
        client.getActiveRuns().catch(() => []),
      ]);
      statusBar.update({
        offline: false,
        running: activeRuns.length > 0,
        stagedCount: (changes.changes ?? []).length,
        approvalCount: approvals.length,
      });
    } catch {
      statusBar.update({ offline: true, running: false });
    }
  };
  void refreshInitialStatus();

  context.subscriptions.push(
    logger,
    stagedDiffProvider,
    trustController,
    statusBar,
    terminalFix,
    provider,
    vscode.workspace.registerTextDocumentContentProvider(STAGED_DIFF_SCHEME, stagedDiffProvider),
    vscode.workspace.registerTextDocumentContentProvider(BASELINE_DIFF_SCHEME, stagedDiffProvider),
    vscode.languages.registerCodeActionsProvider(
      { scheme: "file" },
      new AssistantDiagnosticsCodeActionProvider(),
      { providedCodeActionKinds: AssistantDiagnosticsCodeActionProvider.providedCodeActionKinds },
    ),
    vscode.window.registerWebviewViewProvider(CHAT_VIEW_ID, provider, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.commands.registerCommand("assistantAgent.focus", async () => {
      await vscode.commands.executeCommand(`${CHAT_VIEW_ID}.focus`);
    }),
    vscode.commands.registerCommand("assistantAgent.newChat", async () => {
      await vscode.commands.executeCommand(`${CHAT_VIEW_ID}.focus`);
      provider.triggerNewChat();
    }),
    vscode.commands.registerCommand("assistantAgent.generateCommitMessage", async (arg?: unknown) => {
      await runGenerateCommitMessageCommand({
        getClient: () => getOrCreateClient(context.extensionPath),
        getModelContext: () => provider.getActiveModelContext(),
        arg,
      });
    }),
    vscode.commands.registerCommand("assistantAgent.fixDiagnostics", async () => {
      const promptCtx = buildActiveEditorDiagnosticsContext(provider.getActiveWorkspaceFolder());
      if (!promptCtx) {
        vscode.window.showInformationMessage("No errors or warnings found in the active file.");
        return;
      }
      await vscode.commands.executeCommand(`${CHAT_VIEW_ID}.focus`);
      provider.sendPromptContextToWebview(promptCtx);
    }),
    vscode.commands.registerCommand("assistantAgent.sendTerminalOutput", async () => {
      await terminalFix.sendManualTerminalOutput();
    }),
    vscode.commands.registerCommand("assistantAgent.sendSelection", async () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor) {
        vscode.window.showInformationMessage("Open a file in the editor to send a selection.");
        return;
      }
      const selection = editor.selection;
      const text = editor.document.getText(selection);
      if (!text.trim()) {
        vscode.window.showInformationMessage("Select code or text first to send to the agent.");
        return;
      }
      const filePath = editor.document.uri.fsPath;
      const wsFolder = vscode.workspace.getWorkspaceFolder(editor.document.uri)?.uri.fsPath;
      const displayPath = wsFolder ? path.relative(wsFolder, filePath) : path.basename(filePath);
      const startLine = selection.start.line + 1;
      const endLine = selection.end.line + 1;

      await vscode.commands.executeCommand(`${CHAT_VIEW_ID}.focus`);
      provider.sendSelectionToWebview({
        id: crypto.randomUUID(),
        filePath,
        displayPath,
        startLine,
        endLine,
        languageId: editor.document.languageId,
        text,
      });
    }),
    vscode.commands.registerCommand("assistantAgent.openStagedDiff", async () => {
      const client = getOrCreateClient(context.extensionPath);
      try {
        const res = await client.getPendingChanges();
        const changes = res.changes ?? [];
        if (changes.length === 0) {
          vscode.window.showInformationMessage("No pending staged diffs to review.");
          return;
        }
        const picked =
          changes.length === 1
            ? changes[0]
            : (
                await vscode.window.showQuickPick(
                  changes.map((change) => ({
                    label: path.basename(change.path),
                    description: `${change.operation} · ${change.path}`,
                    change,
                  })),
                  { placeHolder: "Select a staged change to review in diff view" },
                )
              )?.change;
        if (picked) {
          await openStagedDiffEditor(stagedDiffProvider, picked);
        }
      } catch (err) {
        vscode.window.showErrorMessage(
          `Failed to load staged diffs: ${err instanceof Error ? err.message : String(err)}`,
        );
      }
    }),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (event.affectsConfiguration("assistantAgent.ipcSocketPath")) {
        if (activeClient) {
          activeClient.dispose();
          activeClient = null;
        }
      }
    }),
  );
}

export function deactivate(): void {
  if (activeProvider) {
    activeProvider.dispose();
    activeProvider = null;
  }
  if (activeClient) {
    activeClient.dispose();
    activeClient = null;
  }
}
