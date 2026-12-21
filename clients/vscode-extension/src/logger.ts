import * as vscode from "vscode";

export const OUTPUT_CHANNEL_NAME = "Assistant Agent";

/**
 * Structured output channel logger for extension lifecycle, workspace trust,
 * UDS connectivity, and RPC errors. Never logs secrets or message bodies.
 */
export class AgentLogger implements vscode.Disposable {
  private readonly channel: vscode.OutputChannel;

  constructor(channel?: vscode.OutputChannel) {
    this.channel = channel ?? vscode.window.createOutputChannel(OUTPUT_CHANNEL_NAME);
  }

  private write(level: "INFO" | "WARN" | "ERROR", message: string): void {
    const ts = new Date().toISOString();
    this.channel.appendLine(`[${ts}] [${level}] ${message}`);
  }

  info(message: string): void {
    this.write("INFO", message);
  }

  warn(message: string): void {
    this.write("WARN", message);
  }

  error(message: string): void {
    this.write("ERROR", message);
  }

  dispose(): void {
    this.channel.dispose();
  }
}
