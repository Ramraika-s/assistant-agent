import * as crypto from "node:crypto";
import * as path from "node:path";
import * as vscode from "vscode";

import type { PromptContextPayload } from "./protocol";

export const MAX_DIAGNOSTICS = 20;
export const CONTEXT_PADDING_LINES = 3;
const MAX_CODE_SNIPPET_CHARS = 5000;

export interface PositionLike {
  line: number;
  character: number;
}

export interface RangeLike {
  start: PositionLike;
  end: PositionLike;
}

export interface DiagnosticLike {
  range: RangeLike;
  message: string;
  severity?: number;
  source?: string;
  code?: string | number | { value: string | number; target?: unknown };
}

export interface TextDocumentLike {
  uri: { fsPath: string };
  languageId: string;
  lineCount: number;
  lineAt(line: number): { text: string };
}

function rangesIntersect(a: RangeLike, b: RangeLike): boolean {
  if (a.end.line < b.start.line || b.end.line < a.start.line) {
    return false;
  }
  if (a.end.line === b.start.line && a.end.character < b.start.character) {
    return false;
  }
  if (b.end.line === a.start.line && b.end.character < a.start.character) {
    return false;
  }
  return true;
}

function formatDiagnosticCode(code: DiagnosticLike["code"]): string | null {
  if (code === undefined || code === null) {
    return null;
  }
  if (typeof code === "object" && "value" in code) {
    return String(code.value);
  }
  return String(code);
}

function severityLabel(severity?: number): "error" | "warning" {
  // vscode.DiagnosticSeverity.Error === 0, Warning === 1
  return severity === 1 ? "warning" : "error";
}

function mergeLineIntervals(intervals: Array<[number, number]>): Array<[number, number]> {
  if (intervals.length === 0) {
    return [];
  }
  const sorted = [...intervals].sort((a, b) => a[0] - b[0]);
  const merged: Array<[number, number]> = [sorted[0]];
  for (let i = 1; i < sorted.length; i += 1) {
    const prev = merged[merged.length - 1];
    const curr = sorted[i];
    if (curr[0] <= prev[1] + 1) {
      prev[1] = Math.max(prev[1], curr[1]);
    } else {
      merged.push([...curr]);
    }
  }
  return merged;
}

export function extractFileDiagnostics(
  document: TextDocumentLike,
  rawDiagnostics: readonly DiagnosticLike[],
  selection?: RangeLike | null,
  workspaceFolder?: string | null,
): PromptContextPayload | null {
  // Keep only Errors (0) and Warnings (1)
  const relevant = rawDiagnostics.filter((d) => d.severity === 0 || d.severity === 1);
  if (relevant.length === 0) {
    return null;
  }

  const intersecting = selection
    ? relevant.filter((d) => rangesIntersect(d.range, selection))
    : [];
  const chosenPool = intersecting.length > 0 ? intersecting : relevant;

  const sorted = [...chosenPool].sort((a, b) => {
    const sevDiff = (a.severity ?? 0) - (b.severity ?? 0);
    if (sevDiff !== 0) {
      return sevDiff;
    }
    return a.range.start.line - b.range.start.line;
  });

  const truncated = sorted.length > MAX_DIAGNOSTICS;
  const selected = sorted.slice(0, MAX_DIAGNOSTICS);

  const filePath = document.uri.fsPath;
  let displayPath = path.basename(filePath);
  if (workspaceFolder) {
    const rel = path.relative(path.resolve(workspaceFolder), path.resolve(filePath));
    if (rel && !rel.startsWith("..") && !path.isAbsolute(rel)) {
      displayPath = rel;
    }
  }

  const diagLines = selected.map((d) => {
    const line = d.range.start.line + 1;
    const col = d.range.start.character + 1;
    const sev = severityLabel(d.severity);
    const code = formatDiagnosticCode(d.code);
    const meta = [d.source, code].filter(Boolean).join(" ");
    const tag = meta ? `[${sev} · ${meta}]` : `[${sev}]`;
    return `- Line ${line}:${col} ${tag} ${d.message.trim()}`;
  });

  const intervals: Array<[number, number]> = selected.map((d) => [
    Math.max(0, d.range.start.line - CONTEXT_PADDING_LINES),
    Math.min(Math.max(0, document.lineCount - 1), d.range.end.line + CONTEXT_PADDING_LINES),
  ]);
  const merged = mergeLineIntervals(intervals);

  let snippetChars = 0;
  const snippetBlocks: string[] = [];
  for (const [startLine, endLine] of merged) {
    const lines: string[] = [];
    for (let ln = startLine; ln <= endLine; ln += 1) {
      const entry = `${ln + 1}: ${document.lineAt(ln).text}`;
      if (snippetChars + entry.length + 1 > MAX_CODE_SNIPPET_CHARS) {
        lines.push("... (snippet truncated)");
        snippetChars = MAX_CODE_SNIPPET_CHARS;
        break;
      }
      lines.push(entry);
      snippetChars += entry.length + 1;
    }
    if (lines.length > 0) {
      snippetBlocks.push(lines.join("\n"));
    }
    if (snippetChars >= MAX_CODE_SNIPPET_CHARS) {
      break;
    }
  }

  const lang = document.languageId || "";
  const extraCount = sorted.length - selected.length;
  const linesOut = [
    `Fix the following diagnostic${selected.length === 1 ? "" : "s"} in \`${displayPath}\`:`,
    "",
    ...diagLines,
    ...(truncated ? [`- ... (${extraCount} more diagnostics omitted)`] : []),
  ];

  if (snippetBlocks.length > 0) {
    linesOut.push(
      "",
      `Relevant code from \`${displayPath}\`:`,
      `\`\`\`${lang}`,
      snippetBlocks.join("\n...\n"),
      "```",
    );
  }

  const count = selected.length;
  return {
    id: crypto.randomUUID(),
    kind: "diagnostics",
    label: `Problems: ${path.basename(displayPath)} (${count})`,
    title: `${displayPath} — ${count} error${count === 1 ? "" : "s"}/warning${count === 1 ? "" : "s"}`,
    text: linesOut.join("\n"),
  };
}

export function buildActiveEditorDiagnosticsContext(
  workspaceFolder?: string | null,
): PromptContextPayload | null {
  const editor = vscode.window.activeTextEditor;
  if (!editor) {
    return null;
  }
  const diagnostics = vscode.languages.getDiagnostics(editor.document.uri);
  return extractFileDiagnostics(
    editor.document,
    diagnostics,
    editor.selection,
    workspaceFolder,
  );
}

export class AssistantDiagnosticsCodeActionProvider implements vscode.CodeActionProvider {
  static readonly providedCodeActionKinds = [vscode.CodeActionKind.QuickFix];

  provideCodeActions(
    _document: vscode.TextDocument,
    _range: vscode.Range | vscode.Selection,
    context: vscode.CodeActionContext,
  ): vscode.CodeAction[] {
    const actionable = context.diagnostics.filter(
      (d) =>
        d.severity === vscode.DiagnosticSeverity.Error ||
        d.severity === vscode.DiagnosticSeverity.Warning,
    );
    if (actionable.length === 0) {
      return [];
    }
    const action = new vscode.CodeAction(
      "Ask Assistant Agent to Fix",
      vscode.CodeActionKind.QuickFix,
    );
    action.command = {
      command: "assistantAgent.fixDiagnostics",
      title: "Ask Assistant Agent to Fix",
    };
    action.diagnostics = actionable;
    return [action];
  }
}
