import * as crypto from "node:crypto";
import * as vscode from "vscode";

import type { PromptContextPayload } from "./protocol";

export const MAX_TERMINAL_OUTPUT_BYTES = 4096;

// Matches OSC sequences, CSI sequences, and single-char ESC codes.
const ANSI_ESCAPE_RE =
  // eslint-disable-next-line no-control-regex
  /\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~]|\x1b[@-Z\\-_]/g;

export interface TerminalExecutionRecord {
  commandLine: string;
  cwd: string | null;
  exitCode: number | undefined;
  outputTail: string;
  capturedAt: string;
}

export function stripAnsi(input: string): string {
  if (!input) {
    return "";
  }
  return input
    .replace(ANSI_ESCAPE_RE, "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "");
}

export function boundedUtf8Tail(
  rawText: string,
  maxBytes = MAX_TERMINAL_OUTPUT_BYTES,
): string {
  const clean = stripAnsi(rawText).trimEnd();
  if (!clean) {
    return "";
  }
  const buf = Buffer.from(clean, "utf8");
  if (buf.length <= maxBytes) {
    return clean;
  }
  // Slice from the end and trim any leading UTF-8 continuation bytes (10xxxxxx).
  let start = buf.length - maxBytes;
  while (start < buf.length && (buf[start] & 0xc0) === 0x80) {
    start += 1;
  }
  return buf.subarray(start).toString("utf8");
}

/**
 * Strictly ignores undefined, 0 (success), and 130 (Ctrl+C SIGINT).
 */
export function shouldPromptForTerminalExit(exitCode: number | undefined): boolean {
  if (exitCode === undefined || exitCode === 0 || exitCode === 130) {
    return false;
  }
  return true;
}

export function buildTerminalPromptContext(
  record: TerminalExecutionRecord,
): PromptContextPayload {
  const cmdLabel = record.commandLine.trim() || "(terminal command)";
  const shortCmd = cmdLabel.length > 40 ? `${cmdLabel.slice(0, 39)}…` : cmdLabel;
  const exitText = record.exitCode !== undefined ? `exit ${record.exitCode}` : "output";
  const outputBody = record.outputTail.trim()
    ? record.outputTail.trim()
    : "(No output was captured from shell integration. Linux subshell or multi-line OSC-633 output may be empty—paste terminal output if needed.)";

  const lines = [
    `Help diagnose and fix this terminal command (${exitText}):`,
    "",
    `Command: \`${cmdLabel}\``,
    ...(record.cwd ? [`Working directory: \`${record.cwd}\``] : []),
    ...(record.exitCode !== undefined ? [`Exit code: \`${record.exitCode}\``] : []),
    "",
    "Output:",
    "```text",
    outputBody,
    "```",
  ];

  return {
    id: crypto.randomUUID(),
    kind: "terminal",
    label: `Terminal (${exitText}): ${shortCmd}`,
    title: cmdLabel,
    text: lines.join("\n"),
  };
}

interface ShellExecutionLike {
  commandLine: { value: string };
  cwd?: { fsPath?: string };
  read(): AsyncIterable<string>;
}

interface ShellExecutionStartEventLike {
  terminal: vscode.Terminal;
  execution: ShellExecutionLike;
}

interface ShellExecutionEndEventLike {
  terminal: vscode.Terminal;
  execution: ShellExecutionLike;
  exitCode: number | undefined;
}

export async function readExecutionOutputTail(
  execution: ShellExecutionLike,
  maxBytes = MAX_TERMINAL_OUTPUT_BYTES,
): Promise<string> {
  try {
    const stream = execution.read();
    if (!stream || typeof stream[Symbol.asyncIterator] !== "function") {
      return "";
    }
    let collected = "";
    for await (const chunk of stream) {
      collected += chunk;
      // Keep rolling buffer bounded at 2x maxBytes to prevent memory blowup.
      if (collected.length > maxBytes * 2) {
        collected = collected.slice(-maxBytes * 2);
      }
    }
    return boundedUtf8Tail(collected, maxBytes);
  } catch {
    return "";
  }
}

export class TerminalFixController implements vscode.Disposable {
  private readonly disposables: vscode.Disposable[] = [];
  private readonly lastByTerminal = new WeakMap<vscode.Terminal, TerminalExecutionRecord>();
  private readonly activeStreams = new WeakMap<ShellExecutionLike, Promise<string>>();
  private lastExecution: TerminalExecutionRecord | null = null;

  constructor(private readonly onAskAgent: (context: PromptContextPayload) => Promise<void> | void) {
    const win = vscode.window as unknown as {
      onDidStartTerminalShellExecution?: (
        listener: (e: ShellExecutionStartEventLike) => unknown,
      ) => vscode.Disposable;
      onDidEndTerminalShellExecution?: (
        listener: (e: ShellExecutionEndEventLike) => unknown,
      ) => vscode.Disposable;
    };

    if (typeof win.onDidStartTerminalShellExecution === "function") {
      this.disposables.push(
        win.onDidStartTerminalShellExecution((event) => {
          const streamPromise = readExecutionOutputTail(event.execution);
          this.activeStreams.set(event.execution, streamPromise);
        }),
      );
    }

    if (typeof win.onDidEndTerminalShellExecution === "function") {
      this.disposables.push(
        win.onDidEndTerminalShellExecution((event) => {
          void this.handleExecutionEnd(event);
        }),
      );
    }
  }

  getLastExecution(terminal?: vscode.Terminal): TerminalExecutionRecord | null {
    if (terminal) {
      return this.lastByTerminal.get(terminal) ?? this.lastExecution;
    }
    return this.lastExecution;
  }

  async handleExecutionEnd(
    event: ShellExecutionEndEventLike,
    notify?: (message: string, actionLabel: string, dismissLabel: string) => Thenable<string | undefined>,
  ): Promise<TerminalExecutionRecord> {
    const existingStream = this.activeStreams.get(event.execution);
    const outputTail = existingStream
      ? await existingStream
      : await readExecutionOutputTail(event.execution);
    this.activeStreams.delete(event.execution);

    const record: TerminalExecutionRecord = {
      commandLine: event.execution.commandLine?.value?.trim() || "",
      cwd: event.execution.cwd?.fsPath ?? null,
      exitCode: event.exitCode,
      outputTail,
      capturedAt: new Date().toISOString(),
    };
    this.lastByTerminal.set(event.terminal, record);
    this.lastExecution = record;

    if (!shouldPromptForTerminalExit(event.exitCode)) {
      return record;
    }

    const displayCmd =
      record.commandLine.length > 60
        ? `${record.commandLine.slice(0, 59)}…`
        : record.commandLine || "command";
    const promptFn =
      notify ??
      ((msg, ask, dismiss) => vscode.window.showWarningMessage(msg, ask, dismiss));
    const choice = await promptFn(
      `Command failed (exit ${event.exitCode}): ${displayCmd}`,
      "Ask Agent to Fix",
      "Dismiss",
    );
    if (choice === "Ask Agent to Fix") {
      await this.onAskAgent(buildTerminalPromptContext(record));
    }
    return record;
  }

  async sendManualTerminalOutput(): Promise<boolean> {
    const activeTerminal = vscode.window.activeTerminal;
    const record = this.getLastExecution(activeTerminal);
    if (record) {
      await this.onAskAgent(buildTerminalPromptContext(record));
      return true;
    }

    // Fallback: try copying the current terminal selection without modifying clipboard if empty.
    if (activeTerminal) {
      try {
        const previous = await vscode.env.clipboard.readText();
        await vscode.commands.executeCommand("workbench.action.terminal.copySelection");
        const copied = await vscode.env.clipboard.readText();
        if (copied && copied !== previous && copied.trim()) {
          const fallbackRecord: TerminalExecutionRecord = {
            commandLine: "(terminal selection)",
            cwd: vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? null,
            exitCode: undefined,
            outputTail: boundedUtf8Tail(copied),
            capturedAt: new Date().toISOString(),
          };
          await this.onAskAgent(buildTerminalPromptContext(fallbackRecord));
          return true;
        }
      } catch {
        /* ignore clipboard fallback errors */
      }
    }

    await vscode.window.showInformationMessage(
      "No captured terminal output yet. Select text in the terminal or run a command with shell integration enabled.",
    );
    return false;
  }

  dispose(): void {
    for (const d of this.disposables) {
      d.dispose();
    }
    this.disposables.length = 0;
  }
}
