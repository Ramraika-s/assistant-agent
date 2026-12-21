import * as vscode from "vscode";

export interface AgentStatusState {
  offline: boolean;
  running: boolean;
  stagedCount: number;
  approvalCount: number;
}

export interface FormattedStatusBar {
  text: string;
  tooltip: string;
  isWarning: boolean;
}

export function formatStatusBarState(state: AgentStatusState): FormattedStatusBar {
  if (state.offline) {
    return {
      text: "$(debug-disconnect) Agent · Offline",
      tooltip: "Assistant Agent daemon IPC is unreachable. Click to open Agent panel.",
      isWarning: false,
    };
  }
  if (state.approvalCount > 0) {
    return {
      text: "$(shield) Agent · Approval",
      tooltip: `${state.approvalCount} pending approval${state.approvalCount === 1 ? "" : "s"} waiting. Click to review.`,
      isWarning: true,
    };
  }
  if (state.running) {
    return {
      text: "$(sync~spin) Agent · Running",
      tooltip: "Assistant Agent is generating a response. Click to focus.",
      isWarning: false,
    };
  }
  if (state.stagedCount > 0) {
    return {
      text: `$(diff) Agent · ${state.stagedCount} Staged`,
      tooltip: `${state.stagedCount} staged file change${state.stagedCount === 1 ? "" : "s"} waiting for review.`,
      isWarning: false,
    };
  }
  return {
    text: "$(sparkle) Agent",
    tooltip: "Assistant Agent is ready. Click to open.",
    isWarning: false,
  };
}

export class AgentStatusBar implements vscode.Disposable {
  private readonly item: vscode.StatusBarItem;
  private state: AgentStatusState = {
    offline: false,
    running: false,
    stagedCount: 0,
    approvalCount: 0,
  };

  constructor() {
    this.item = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 100);
    this.item.command = "assistantAgent.focus";
    this.render();
    this.item.show();
  }

  update(patch: Partial<AgentStatusState>): void {
    this.state = { ...this.state, ...patch };
    this.render();
  }

  getState(): AgentStatusState {
    return { ...this.state };
  }

  private render(): void {
    const formatted = formatStatusBarState(this.state);
    this.item.text = formatted.text;
    this.item.tooltip = formatted.tooltip;
    this.item.backgroundColor = formatted.isWarning
      ? new vscode.ThemeColor("statusBarItem.warningBackground")
      : undefined;
  }

  dispose(): void {
    this.item.dispose();
  }
}
