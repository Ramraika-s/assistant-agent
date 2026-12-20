import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

import type { CodingStagedChange } from "@assistant-agent/ui/types";

import { reverseApplyUnifiedDiff } from "./diffUtils";

export { reverseApplyUnifiedDiff };

export const STAGED_DIFF_SCHEME = "assistant-staged";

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
