import { execFile } from "node:child_process";
import * as crypto from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

import type { CodingStagedChange, SessionChangeDiffResponse } from "@assistant-agent/ui/types";

import { reverseApplyUnifiedDiff } from "./diffUtils";

export { reverseApplyUnifiedDiff };

function execGit(cwd: string, args: string[]): Promise<string | null> {
  return new Promise((resolve) => {
    execFile(
      "git",
      args,
      { cwd, encoding: "utf8", maxBuffer: 4 * 1024 * 1024, timeout: 5000 },
      (err, stdout) => {
        if (err) {
          resolve(null);
          return;
        }
        resolve(stdout);
      },
    );
  });
}

export const STAGED_DIFF_SCHEME = "assistant-staged";
export const BASELINE_DIFF_SCHEME = "assistant-baseline";

export class StagedDiffContentProvider implements vscode.TextDocumentContentProvider {
  private readonly onDidChangeEmitter = new vscode.EventEmitter<vscode.Uri>();
  readonly onDidChange = this.onDidChangeEmitter.event;
  private readonly contents = new Map<string, string>();

  setContent(uri: vscode.Uri, content: string): void {
    this.contents.set(uri.toString(), content);
    this.onDidChangeEmitter.fire(uri);
  }

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.contents.get(uri.toString()) ?? "";
  }

  clear(): void {
    this.contents.clear();
  }

  dispose(): void {
    this.contents.clear();
    this.onDidChangeEmitter.dispose();
  }
}

export async function openStagedDiffEditor(
  provider: StagedDiffContentProvider,
  change: CodingStagedChange,
): Promise<void> {
  const baseName = path.basename(change.path) || "file";
  const safeId = change.change_id.replace(/[^a-zA-Z0-9_-]/g, "_");
  const targetUri = vscode.Uri.file(change.path);
  const existsOnDisk = fs.existsSync(change.path);

  if (change.operation === "create" || !change.existed_before) {
    const emptyUri = vscode.Uri.parse(`${STAGED_DIFF_SCHEME}:/before/${safeId}/${baseName}`);
    provider.setContent(emptyUri, "");
    const title = `Staged Create: ${baseName}`;
    await vscode.commands.executeCommand("vscode.diff", emptyUri, targetUri, title);
    return;
  }

  if (existsOnDisk) {
    const currentText = fs.readFileSync(change.path, "utf8");
    const restoredBefore = reverseApplyUnifiedDiff(currentText, change.unified_diff);
    if (restoredBefore !== null) {
      const beforeUri = vscode.Uri.parse(`${STAGED_DIFF_SCHEME}:/before/${safeId}/${baseName}`);
      provider.setContent(beforeUri, restoredBefore);
      const title = `Staged Diff: ${baseName} (Original ↔ Staged)`;
      await vscode.commands.executeCommand("vscode.diff", beforeUri, targetUri, title);
      return;
    }
  }

  // Fallback when the file was externally edited or deleted: open the recorded unified diff patch.
  const patchUri = vscode.Uri.parse(`${STAGED_DIFF_SCHEME}:/patch/${safeId}/${baseName}.diff`);
  provider.setContent(patchUri, change.unified_diff || "(no diff recorded)");
  const doc = await vscode.workspace.openTextDocument(patchUri);
  await vscode.window.showTextDocument(doc, { preview: true });
}

export async function openCheckpointDiffEditor(
  provider: StagedDiffContentProvider,
  filePath: string,
): Promise<void> {
  const absPath = path.resolve(filePath);
  const baseName = path.basename(absPath) || "file";
  const hash = crypto.createHash("sha256").update(absPath).digest("hex").slice(0, 12);
  const targetUri = vscode.Uri.file(absPath);
  const existsOnDisk = fs.existsSync(absPath);
  const isRegularFile = (() => {
    if (!existsOnDisk) {
      return false;
    }
    try {
      return fs.statSync(absPath).isFile();
    } catch {
      return false;
    }
  })();
  const cwd = existsOnDisk ? path.dirname(absPath) : path.dirname(absPath);

  const topOut = await execGit(cwd, ["rev-parse", "--show-toplevel"]);
  const repoRoot = topOut?.trim();
  if (repoRoot) {
    const relPath = path.relative(repoRoot, absPath).split(path.sep).join("/");
    if (relPath && !relPath.startsWith("..") && !path.isAbsolute(relPath)) {
      const headContent = await execGit(repoRoot, ["show", `HEAD:${relPath}`]);
      const beforeUri = vscode.Uri.parse(
        `${STAGED_DIFF_SCHEME}:/checkpoint/${hash}/${baseName}`,
      );
      provider.setContent(beforeUri, headContent ?? "");
      if (isRegularFile) {
        const label = headContent !== null ? "HEAD ↔ Disk" : "New File ↔ Disk";
        await vscode.commands.executeCommand(
          "vscode.diff",
          beforeUri,
          targetUri,
          `Checkpoint Diff: ${baseName} (${label})`,
        );
        return;
      }
      const doc = await vscode.workspace.openTextDocument(beforeUri);
      await vscode.window.showTextDocument(doc, { preview: true });
      return;
    }
  }

  if (isRegularFile) {
    const doc = await vscode.workspace.openTextDocument(targetUri);
    await vscode.window.showTextDocument(doc, { preview: true });
    vscode.window.showInformationMessage(
      `No Git baseline found for ${baseName}; opened current file on disk.`,
    );
    return;
  }

  vscode.window.showInformationMessage(`File no longer exists on disk: ${absPath}`);
}

export async function openSessionChangeDiffEditor(
  provider: StagedDiffContentProvider,
  diff: SessionChangeDiffResponse,
): Promise<void> {
  const absPath = path.resolve(diff.path);
  const baseName = path.basename(diff.rel_path || absPath) || "file";
  const hash = crypto.createHash("sha256").update(absPath).digest("hex").slice(0, 12);
  const targetUri = vscode.Uri.file(absPath);
  const isRegularFile = (() => {
    try {
      return fs.existsSync(absPath) && fs.statSync(absPath).isFile();
    } catch {
      return false;
    }
  })();

  if (diff.source === "summary" && diff.content_before === null && diff.content_after === null) {
    const patchUri = vscode.Uri.parse(`${BASELINE_DIFF_SCHEME}:/summary/${hash}/${baseName}.diff`);
    provider.setContent(patchUri, diff.unified_diff || "(no diff recorded)");
    const doc = await vscode.workspace.openTextDocument(patchUri);
    await vscode.window.showTextDocument(doc, { preview: true });
    return;
  }

  const beforeUri = vscode.Uri.parse(`${BASELINE_DIFF_SCHEME}:/before/${hash}/${baseName}`);
  provider.setContent(beforeUri, diff.existed_before ? (diff.content_before ?? "") : "");

  if (isRegularFile && diff.status !== "deleted") {
    const label = diff.existed_before ? "Baseline ↔ Disk" : "New File ↔ Disk";
    await vscode.commands.executeCommand(
      "vscode.diff",
      beforeUri,
      targetUri,
      `${baseName} (${label})`,
    );
    return;
  }

  if (diff.content_after !== null) {
    const afterUri = vscode.Uri.parse(`${BASELINE_DIFF_SCHEME}:/after/${hash}/${baseName}`);
    provider.setContent(afterUri, diff.content_after);
    await vscode.commands.executeCommand(
      "vscode.diff",
      beforeUri,
      afterUri,
      `${baseName} (Baseline ↔ Proposed)`,
    );
    return;
  }

  const patchUri = vscode.Uri.parse(`${BASELINE_DIFF_SCHEME}:/patch/${hash}/${baseName}.diff`);
  provider.setContent(patchUri, diff.unified_diff || "(file deleted)");
  const doc = await vscode.workspace.openTextDocument(patchUri);
  await vscode.window.showTextDocument(doc, { preview: true });
}
