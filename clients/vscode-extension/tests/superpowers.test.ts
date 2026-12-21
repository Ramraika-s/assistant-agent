import { describe, expect, it, vi } from "vitest";

// Mock vscode module for pure Node unit tests of extension helpers.
vi.mock("vscode", () => ({
  extensions: {
    getExtension: () => undefined,
  },
  workspace: {
    isTrusted: true,
    onDidGrantWorkspaceTrust: undefined,
    workspaceFolders: [],
  },
  window: {
    activeTextEditor: undefined,
    activeTerminal: undefined,
    showWarningMessage: vi.fn(),
    showErrorMessage: vi.fn(),
    showInformationMessage: vi.fn(),
    createStatusBarItem: () => ({
      text: "",
      tooltip: "",
      command: "",
      backgroundColor: undefined,
      show: vi.fn(),
      dispose: vi.fn(),
    }),
  },
  StatusBarAlignment: { Left: 1, Right: 2 },
  ThemeColor: class ThemeColor {
    constructor(public readonly id: string) {}
  },
  DiagnosticSeverity: { Error: 0, Warning: 1, Information: 2, Hint: 3 },
  CodeActionKind: { QuickFix: { value: "quickfix" } },
  EventEmitter: class EventEmitter<T> {
    private listeners: Array<(e: T) => void> = [];
    event = (listener: (e: T) => void) => {
      this.listeners.push(listener);
      return { dispose: () => {} };
    };
    fire = (e: T) => {
      for (const l of this.listeners) {
        l(e);
      }
    };
    dispose = () => {
      this.listeners = [];
    };
  },
}));

import {
  generateCommitMessageForRepo,
  resolveTargetGitRepository,
  type CommitMessageUiDeps,
} from "../src/commitMessage";
import { extractFileDiagnostics } from "../src/diagnosticsFix";
import { DaemonIpcError } from "../src/ipcClient";
import { formatStatusBarState } from "../src/statusBar";
import {
  boundedUtf8Tail,
  buildTerminalPromptContext,
  shouldPromptForTerminalExit,
  stripAnsi,
  TerminalFixController,
} from "../src/terminalFix";
import {
  getWorkspaceSessionId,
  isDirectoryCoveredByAllowlist,
  NO_WORKSPACE_KEY,
  normalizeWorkspaceKey,
  setWorkspaceSessionId,
  type GitApiLike,
  type MementoLike,
} from "../src/workspaceTrust";

function createMemoryMemento(): MementoLike {
  const store = new Map<string, unknown>();
  return {
    get: <T,>(key: string) => store.get(key) as T | undefined,
    update: async (key: string, value: unknown) => {
      store.set(key, value);
    },
  };
}

describe("Workspace Trust & Per-Window Last-Chat Memory", () => {
  it("normalizes workspace keys and isolates session IDs per window", async () => {
    const state = createMemoryMemento();

    expect(normalizeWorkspaceKey(null)).toBe(NO_WORKSPACE_KEY);
    expect(normalizeWorkspaceKey("")).toBe(NO_WORKSPACE_KEY);
    expect(normalizeWorkspaceKey("/home/user/assistant-agent/")).toBe(
      "/home/user/assistant-agent",
    );

    await setWorkspaceSessionId(state, "/home/user/assistant-agent", "sess-assistant");
    await setWorkspaceSessionId(state, "/home/user/llmcmp", "sess-llmcmp");
    await setWorkspaceSessionId(state, null, "sess-empty");

    expect(getWorkspaceSessionId(state, "/home/user/assistant-agent/")).toBe("sess-assistant");
    expect(getWorkspaceSessionId(state, "/home/user/llmcmp")).toBe("sess-llmcmp");
    expect(getWorkspaceSessionId(state, undefined)).toBe("sess-empty");

    await setWorkspaceSessionId(state, "/home/user/llmcmp", null);
    expect(getWorkspaceSessionId(state, "/home/user/llmcmp")).toBeNull();
    expect(getWorkspaceSessionId(state, "/home/user/assistant-agent")).toBe("sess-assistant");
  });

  it("checks recursive allowlist containment without sibling prefix bugs", () => {
    const allowed = ["/home/user/projects/repo"];
    expect(isDirectoryCoveredByAllowlist("/home/user/projects/repo", allowed)).toBe(true);
    expect(isDirectoryCoveredByAllowlist("/home/user/projects/repo/sub/dir", allowed)).toBe(true);
    expect(isDirectoryCoveredByAllowlist("/home/user/projects/repo-2", allowed)).toBe(false);
    expect(isDirectoryCoveredByAllowlist("/home/user/other", allowed)).toBe(false);
  });
});

describe("Commit Message Generation (multi-repo + fail-closed)", () => {
  it("resolves nested Git repo accurately and populates inputBox.value", async () => {
    const rootRepo = {
      rootUri: { fsPath: "/home/user/assistant-agent" },
      inputBox: { value: "" },
      ui: { selected: true },
    };
    const nestedRepo = {
      rootUri: { fsPath: "/home/user/assistant-agent/llama.cpp" },
      inputBox: { value: "" },
      ui: { selected: false },
    };
    const gitApi: GitApiLike = { repositories: [rootRepo, nestedRepo] };

    expect(
      resolveTargetGitRepository(gitApi, { rootUri: { fsPath: nestedRepo.rootUri.fsPath } }),
    ).toBe(nestedRepo);
    expect(
      resolveTargetGitRepository(
        gitApi,
        null,
        "/home/user/assistant-agent/llama.cpp/src/llama.cpp",
      ),
    ).toBe(nestedRepo);
    expect(resolveTargetGitRepository(gitApi, null, null)).toBe(rootRepo);

    const generateCommitMessage = vi.fn(async () => ({
      message: "feat(ide): wire commit message generator",
      model_id: "primary",
      staged_files: ["src/commitMessage.ts"],
      repo_path: nestedRepo.rootUri.fsPath,
    }));
    const ui: CommitMessageUiDeps = {
      withProgress: async (_title, task) => task(),
      showWarning: vi.fn(),
      showError: vi.fn(),
    };

    const result = await generateCommitMessageForRepo({
      gitApi,
      client: { generateCommitMessage },
      getModelContext: () => ({
        sessionId: "sess-123",
        modelId: "primary",
        modelAvailable: true,
      }),
      arg: { rootUri: { fsPath: nestedRepo.rootUri.fsPath } },
      ui,
    });

    expect(result).toBe("feat(ide): wire commit message generator");
    expect(nestedRepo.inputBox.value).toBe("feat(ide): wire commit message generator");
    expect(rootRepo.inputBox.value).toBe("");
    expect(generateCommitMessage).toHaveBeenCalledWith({
      repo_path: nestedRepo.rootUri.fsPath,
      session_id: "sess-123",
      model_id: "primary",
    });
    expect(ui.showWarning).not.toHaveBeenCalled();
  });

  it("fails closed with warning when model is unavailable or staging is empty (400)", async () => {
    const repo = {
      rootUri: { fsPath: "/home/user/repo" },
      inputBox: { value: "keep-me" },
    };
    const gitApi: GitApiLike = { repositories: [repo] };
    const generateCommitMessage = vi.fn(async () => {
      throw new DaemonIpcError(400, "No staged changes to summarize.");
    });
    const showWarning = vi.fn();
    const ui: CommitMessageUiDeps = {
      withProgress: async (_t, task) => task(),
      showWarning,
      showError: vi.fn(),
    };

    // Unavailable model must NOT call the daemon (zero silent fallback).
    const blocked = await generateCommitMessageForRepo({
      gitApi,
      client: { generateCommitMessage },
      getModelContext: () => ({
        sessionId: "s1",
        modelId: "cloud:openrouter:gone",
        modelAvailable: false,
      }),
      ui,
    });
    expect(blocked).toBeNull();
    expect(generateCommitMessage).not.toHaveBeenCalled();
    expect(showWarning).toHaveBeenCalledTimes(1);

    // 400 empty staging surfaces warning cleanly without overwriting input box.
    const empty = await generateCommitMessageForRepo({
      gitApi,
      client: { generateCommitMessage },
      getModelContext: () => ({
        sessionId: "s1",
        modelId: "primary",
        modelAvailable: true,
      }),
      ui,
    });
    expect(empty).toBeNull();
    expect(repo.inputBox.value).toBe("keep-me");
    expect(showWarning).toHaveBeenCalledTimes(2);
    expect(String(showWarning.mock.calls[1][0])).toContain("No staged changes");
  });
});

describe("Diagnostics Fix extraction", () => {
  it("filters to Error/Warning, prioritizes selection, and formats relative paths + snippets", () => {
    const lines = [
      "import foo from 'foo';",
      "const a: number = 'bad';",
      "const b = 1;",
      "const c = b + 2;",
      "console.log(missingVar);",
    ];
    const doc = {
      uri: { fsPath: "/home/user/repo/src/index.ts" },
      languageId: "typescript",
      lineCount: lines.length,
      lineAt: (i: number) => ({ text: lines[i] }),
    };
    const diagnostics = [
      {
        range: { start: { line: 1, character: 6 }, end: { line: 1, character: 23 } },
        severity: 0,
        source: "ts",
        code: 2322,
        message: "Type 'string' is not assignable to type 'number'.",
      },
      {
        range: { start: { line: 4, character: 12 }, end: { line: 4, character: 22 } },
        severity: 1,
        source: "eslint",
        code: "no-undef",
        message: "'missingVar' is not defined.",
      },
      {
        range: { start: { line: 0, character: 0 }, end: { line: 0, character: 6 } },
        severity: 2, // Information — must be filtered out
        message: "Info message",
      },
    ];

    const all = extractFileDiagnostics(doc, diagnostics, null, "/home/user/repo");
    expect(all).not.toBeNull();
    expect(all!.label).toBe("Problems: index.ts (2)");
    expect(all!.text).toContain("`src/index.ts`");
    expect(all!.text).toContain("Line 2:7 [error · ts 2322]");
    expect(all!.text).toContain("Line 5:13 [warning · eslint no-undef]");
    expect(all!.text).not.toContain("Info message");

    const scoped = extractFileDiagnostics(
      doc,
      diagnostics,
      { start: { line: 4, character: 12 }, end: { line: 4, character: 15 } },
      "/home/user/repo",
    );
    expect(scoped).not.toBeNull();
    expect(scoped!.label).toBe("Problems: index.ts (1)");
    expect(scoped!.text).toContain("missingVar");
    expect(scoped!.text).not.toContain("2322");
  });
});

describe("Terminal Error handler", () => {
  it("strips ANSI codes and bounds UTF-8 output tail", () => {
    const raw = "\x1b[31mError:\x1b[0m something failed\r\nline 2";
    expect(stripAnsi(raw)).toBe("Error: something failed\nline 2");
    const long = "x".repeat(5000) + "TAIL_MARKER";
    const tail = boundedUtf8Tail(long, 4096);
    expect(Buffer.byteLength(tail, "utf8")).toBeLessThanOrEqual(4096);
    expect(tail.endsWith("TAIL_MARKER")).toBe(true);
  });

  it("strictly ignores exitCode undefined, 0, and 130 (Ctrl+C), and prompts on exitCode 1", async () => {
    expect(shouldPromptForTerminalExit(undefined)).toBe(false);
    expect(shouldPromptForTerminalExit(0)).toBe(false);
    expect(shouldPromptForTerminalExit(130)).toBe(false);
    expect(shouldPromptForTerminalExit(1)).toBe(true);
    expect(shouldPromptForTerminalExit(127)).toBe(true);

    const onAskAgent = vi.fn();
    const controller = new TerminalFixController(onAskAgent);
    const fakeTerminal = {} as never;
    const notify = vi.fn(async () => "Ask Agent to Fix");

    // Helper to create async iterable stream
    const makeExec = (cmd: string, chunks: string[]) => ({
      commandLine: { value: cmd },
      cwd: { fsPath: "/home/user/repo" },
      async *read() {
        for (const c of chunks) {
          yield c;
        }
      },
    });

    await controller.handleExecutionEnd(
      { terminal: fakeTerminal, execution: makeExec("npm test", ["ok"]), exitCode: 0 },
      notify,
    );
    await controller.handleExecutionEnd(
      { terminal: fakeTerminal, execution: makeExec("vite dev", ["^C"]), exitCode: 130 },
      notify,
    );
    expect(notify).not.toHaveBeenCalled();

    await controller.handleExecutionEnd(
      {
        terminal: fakeTerminal,
        execution: makeExec("pytest", ["\x1b[31mFAILED test_x.py\x1b[0m"]),
        exitCode: 1,
      },
      notify,
    );
    expect(notify).toHaveBeenCalledTimes(1);
    expect(onAskAgent).toHaveBeenCalledTimes(1);
    const injected = onAskAgent.mock.calls[0][0];
    expect(injected.kind).toBe("terminal");
    expect(injected.text).toContain("FAILED test_x.py");
    expect(injected.text).not.toContain("\x1b[");
  });

  it("handles empty shell integration stream output gracefully", () => {
    const ctx = buildTerminalPromptContext({
      commandLine: "cargo test",
      cwd: "/home/user/repo",
      exitCode: 101,
      outputTail: "",
      capturedAt: "2026-12-21T00:00:00Z",
    });
    expect(ctx.text).toContain("No output was captured from shell integration");
    expect(ctx.text).toContain("cargo test");
  });
});

describe("Status Bar Pill formatting", () => {
  it("prioritizes Offline > Approval > Running > Staged > Idle", () => {
    expect(
      formatStatusBarState({ offline: true, running: true, stagedCount: 3, approvalCount: 1 }),
    ).toMatchObject({ text: "$(debug-disconnect) Agent · Offline", isWarning: false });

    expect(
      formatStatusBarState({ offline: false, running: true, stagedCount: 3, approvalCount: 2 }),
    ).toMatchObject({ text: "$(shield) Agent · Approval", isWarning: true });

    expect(
      formatStatusBarState({ offline: false, running: true, stagedCount: 3, approvalCount: 0 }),
    ).toMatchObject({ text: "$(sync~spin) Agent · Running", isWarning: false });

    expect(
      formatStatusBarState({ offline: false, running: false, stagedCount: 4, approvalCount: 0 }),
    ).toMatchObject({ text: "$(diff) Agent · 4 Staged", isWarning: false });

    expect(
      formatStatusBarState({ offline: false, running: false, stagedCount: 0, approvalCount: 0 }),
    ).toMatchObject({ text: "$(sparkle) Agent", isWarning: false });
  });
});
