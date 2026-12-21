import * as path from "node:path";
import * as vscode from "vscode";

import { DaemonIpcClient, DaemonIpcError } from "./ipcClient";
import { findDeepestContainingRepo, type GitApiLike, type GitRepositoryLike } from "./workspaceTrust";

export interface SourceControlLike {
  rootUri?: { fsPath: string };
}

export interface ActiveCommitModelContext {
  sessionId: string | null;
  modelId: string | null;
  modelAvailable: boolean;
}

export interface CommitMessageUiDeps {
  withProgress<T>(
    title: string,
    task: () => Promise<T>,
  ): Thenable<T>;
  showWarning(message: string): Thenable<unknown>;
  showError(message: string): Thenable<unknown>;
}

export function resolveTargetGitRepository(
  gitApi: GitApiLike,
  arg?: SourceControlLike | { fsPath: string } | string | null,
  activeEditorPath?: string | null,
): GitRepositoryLike | null {
  const repos = gitApi.repositories ?? [];
  if (repos.length === 0) {
    return null;
  }

  if (arg) {
    if (typeof arg === "string") {
      const matched = findDeepestContainingRepo(arg, repos);
      if (matched) {
        return matched;
      }
    } else if ("rootUri" in arg && arg.rootUri?.fsPath) {
      const matched = findDeepestContainingRepo(arg.rootUri.fsPath, repos);
      if (matched) {
        return matched;
      }
    } else if ("fsPath" in arg && arg.fsPath) {
      const matched = findDeepestContainingRepo(arg.fsPath, repos);
      if (matched) {
        return matched;
      }
    }
  }

  if (activeEditorPath) {
    const matched = findDeepestContainingRepo(activeEditorPath, repos);
    if (matched) {
      return matched;
    }
  }

  const selected = repos.find((r) => r.ui?.selected);
  return selected ?? repos[0];
}

export async function generateCommitMessageForRepo(options: {
  gitApi: GitApiLike | null;
  client: Pick<DaemonIpcClient, "generateCommitMessage">;
  getModelContext: () => ActiveCommitModelContext;
  arg?: SourceControlLike | { fsPath: string } | string | null;
  activeEditorPath?: string | null;
  ui: CommitMessageUiDeps;
}): Promise<string | null> {
  if (!options.gitApi) {
    await options.ui.showWarning(
      "Git extension API is unavailable. Enable the built-in Git extension to generate commit messages.",
    );
    return null;
  }

  const repo = resolveTargetGitRepository(
    options.gitApi,
    options.arg,
    options.activeEditorPath,
  );
  if (!repo) {
    await options.ui.showWarning("No Git repository found in the current workspace.");
    return null;
  }

  const ctx = options.getModelContext();
  if (!ctx.modelAvailable) {
    await options.ui.showWarning(
      ctx.modelId
        ? `Selected model "${ctx.modelId}" is unavailable. Pick an available model in Assistant Agent before generating a commit message.`
        : "Selected model is unavailable. Pick an available model in Assistant Agent before generating a commit message.",
    );
    return null;
  }

  const repoPath = repo.rootUri.fsPath;
  const repoName = path.basename(repoPath) || repoPath;
  try {
    const res = await options.ui.withProgress(
      `Generating commit message for ${repoName}…`,
      () =>
        options.client.generateCommitMessage({
          repo_path: repoPath,
          session_id: ctx.sessionId ?? undefined,
          model_id: ctx.modelId ?? undefined,
        }),
    );
    const cleaned = res.message?.trim();
    if (!cleaned) {
      await options.ui.showWarning("Model returned an empty commit message.");
      return null;
    }
    repo.inputBox.value = cleaned;
    return cleaned;
  } catch (err) {
    if (err instanceof DaemonIpcError) {
      if (err.status === 400 || err.status === 503) {
        await options.ui.showWarning(`Commit message generation failed: ${err.detail}`);
        return null;
      }
      await options.ui.showError(`Commit message generation failed: ${err.detail}`);
      return null;
    }
    await options.ui.showError(
      `Commit message generation failed: ${err instanceof Error ? err.message : String(err)}`,
    );
    return null;
  }
}

export async function getActiveGitApiAsync(): Promise<GitApiLike | null> {
  const ext = vscode.extensions.getExtension<{ getAPI(version: number): GitApiLike }>(
    "vscode.git",
  );
  if (!ext) {
    return null;
  }
  try {
    const exportsObj = ext.isActive ? ext.exports : await ext.activate();
    return exportsObj?.getAPI?.(1) ?? null;
  } catch {
    return null;
  }
}

export async function runGenerateCommitMessageCommand(options: {
  getClient: () => DaemonIpcClient;
  getModelContext: () => ActiveCommitModelContext;
  arg?: unknown;
}): Promise<void> {
  const gitApi = await getActiveGitApiAsync();
  const arg = options.arg as SourceControlLike | vscode.Uri | string | undefined;
  const activeEditorPath = vscode.window.activeTextEditor?.document.uri.fsPath ?? null;

  await generateCommitMessageForRepo({
    gitApi,
    client: options.getClient(),
    getModelContext: options.getModelContext,
    arg,
    activeEditorPath,
    ui: {
      withProgress: (title, task) =>
        vscode.window.withProgress(
          {
            location: vscode.ProgressLocation.SourceControl,
            title,
            cancellable: false,
          },
          task,
        ),
      showWarning: (msg) => vscode.window.showWarningMessage(msg),
      showError: (msg) => vscode.window.showErrorMessage(msg),
    },
  });
}
