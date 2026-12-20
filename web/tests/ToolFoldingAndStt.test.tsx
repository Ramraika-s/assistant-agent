import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { extractConsultProviderBadge } from "../src/components/chat/chatUtils";
import { ToolCallsDropdown } from "../src/components/ToolCallsDropdown";
import type {
  ApprovalResponse,
  MessageResponse,
  ModelProfileSummary,
  ToolTraceItem,
} from "../src/types";

const TEST_MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "gpt-oss-20b",
    temperature: 1.0,
    top_p: 1.0,
    top_k: 0,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 0.0,
    reasoning_effort: "medium",
    enable_thinking: null,
    display_name: "GPT-OSS",
    parameter_size: "20B",
    short_label: "GPT-OSS (20B)",
    supports_reasoning_effort: true,
    reasoning_efforts: ["low", "medium", "high"],
    default_reasoning_effort: "medium",
    thinking_mode: "effort",
    thinking_options: ["low", "medium", "high"],
    default_thinking: "medium",
    context_window: 32768,
    supports_vision: false,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

function makeBaseConsoleProps() {
  return {
    activeSessionId: "sess-1",
    messages: [] as MessageResponse[],
    toolEvents: [],
    pendingApprovals: [] as ApprovalResponse[],
    models: TEST_MODELS,
    selectedProfile: "primary",
    onSelectProfile: vi.fn(),
    reasoningEffort: "medium" as const,
    onChangeReasoningEffort: vi.fn(),
    sending: false,
    liveReasoning: null,
    liveToolTrace: [],
    diagnosticError: null,
    onSendMessage: vi.fn().mockResolvedValue(undefined),
    onResolveApproval: vi.fn().mockResolvedValue(undefined),
    onInspectVision: vi.fn(),
    onUploadImage: vi.fn(),
    onFetchAttachmentPreview: vi.fn(),
    onRegenerateMessage: vi.fn().mockResolvedValue(undefined),
    onBranchMessage: vi.fn().mockResolvedValue(undefined),
  };
}

describe("ToolCallsDropdown & Folded Intermediate Tool Bubbles", () => {
  it("folds consecutive intermediate assistant tool stubs + raw tool outputs into one unified assistant turn with Copy/Regenerate/Branch ONLY on final reply", async () => {
    const user = userEvent.setup();
    const messages: MessageResponse[] = [
      {
        id: "m-u1",
        session_id: "sess-1",
        role: "user",
        content: "Open example.com and summarize it",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T10:00:00Z",
      },
      {
        id: "m-stub-1",
        session_id: "sess-1",
        role: "assistant",
        content: "",
        reasoning_content: "Activating browser tools first.",
        tool_calls_json: JSON.stringify([
          {
            id: "call_1",
            type: "function",
            function: { name: "tools__activate", arguments: '{"servers":["browser"]}' },
          },
        ]),
        created_at: "2026-12-17T10:00:01Z",
      },
      {
        id: "m-tool-1",
        session_id: "sess-1",
        role: "tool",
        content: '{"activated":["browser"]}',
        reasoning_content: null,
        tool_calls_json: JSON.stringify({ tool_call_id: "call_1", name: "tools__activate" }),
        created_at: "2026-12-17T10:00:02Z",
      },
      {
        id: "m-stub-2",
        session_id: "sess-1",
        role: "assistant",
        content: "Checking page snapshot...",
        reasoning_content: null,
        tool_calls_json: JSON.stringify([
          {
            id: "call_2",
            type: "function",
            function: { name: "browser__browser_snapshot", arguments: "{}" },
          },
        ]),
        created_at: "2026-12-17T10:00:03Z",
      },
      {
        id: "m-tool-2",
        session_id: "sess-1",
        role: "tool",
        content: "- heading \"Example Domain\"",
        reasoning_content: null,
        tool_calls_json: JSON.stringify({
          tool_call_id: "call_2",
          name: "browser__browser_snapshot",
        }),
        created_at: "2026-12-17T10:00:04Z",
      },
      {
        id: "m-final",
        session_id: "sess-1",
        role: "assistant",
        content: "The page shows Example Domain.",
        reasoning_content: null,
        tool_calls_json: null,
        tool_trace: [],
        created_at: "2026-12-17T10:00:05Z",
      },
    ];

    render(<ChatWorkspace {...makeBaseConsoleProps()} messages={messages} />);

    // Zero standalone "Requested tool calls" or "Tool Output" cards
    expect(screen.queryByText("Requested tool calls")).not.toBeInTheDocument();
    expect(screen.queryByText("Tool Output")).not.toBeInTheDocument();
    expect(screen.queryByText("Checking page snapshot...")).not.toBeInTheDocument();

    // Only ONE assistant card and ONE set of Copy / Regenerate / Branch buttons
    const actionGroups = screen.getAllByRole("group", { name: "Assistant message actions" });
    expect(actionGroups).toHaveLength(1);
    expect(within(actionGroups[0]!).getByRole("button", { name: "Copy" })).toBeInTheDocument();
    expect(within(actionGroups[0]!).getByRole("button", { name: "Regenerate" })).toBeInTheDocument();
    expect(within(actionGroups[0]!).getByRole("button", { name: "Branch" })).toBeInTheDocument();
    expect(screen.getByText("The page shows Example Domain.")).toBeInTheDocument();

    // Tool Calls (2) folds both intermediate steps
    const dropdownBtn = screen.getByRole("button", { name: /Tool Calls \(2\)/i });
    await user.click(dropdownBtn);
    expect(screen.getByText(/Loaded toolsets: browser/i)).toBeInTheDocument();
    expect(screen.getByText("browser.browser_snapshot")).toBeInTheDocument();
  });

  it("folds paused intermediate tool stubs above ApprovalCard without showing Copy/Regenerate/Branch", () => {
    const messages: MessageResponse[] = [
      {
        id: "m-u1",
        session_id: "sess-1",
        role: "user",
        content: "Edit config file",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T10:00:00Z",
      },
      {
        id: "m-stub-1",
        session_id: "sess-1",
        role: "assistant",
        content: "",
        reasoning_content: null,
        tool_calls_json: JSON.stringify([
          {
            id: "call_read",
            type: "function",
            function: { name: "files_rag__read_file", arguments: '{"path":"a.txt"}' },
          },
        ]),
        created_at: "2026-12-17T10:00:01Z",
      },
      {
        id: "m-tool-1",
        session_id: "sess-1",
        role: "tool",
        content: "line1\nline2",
        reasoning_content: null,
        tool_calls_json: JSON.stringify({ tool_call_id: "call_read", name: "files_rag__read_file" }),
        created_at: "2026-12-17T10:00:02Z",
      },
    ];

    render(<ChatWorkspace {...makeBaseConsoleProps()} messages={messages} />);

    expect(screen.queryByText("Requested tool calls")).not.toBeInTheDocument();
    expect(screen.queryByText("Tool Output")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Tool Calls \(1\)/i })).toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: "Assistant message actions" }),
    ).not.toBeInTheDocument();
  });

  it("truncates large Playwright YAML snapshot outputs (>25 lines / >1200 chars) with 1-click Expand Full Snapshot toggle", async () => {
    const user = userEvent.setup();
    const yamlLines = Array.from({ length: 45 }, (_, idx) => `  - generic [ref=e${idx + 1}]: Row item ${idx + 1} with extended accessibility text`);
    const snapshotYaml = yamlLines.join("\n");

    render(
      <ToolCallsDropdown
        toolTrace={[
          {
            call_id: "c-snap",
            tool_name: "browser.browser_snapshot",
            arguments: {},
            output: snapshotYaml,
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 42,
            status: "completed",
          },
        ]}
      />,
    );

    await user.click(screen.getByRole("button", { name: /Tool Calls \(1\)/i }));
    await user.click(screen.getByRole("button", { name: /browser\.browser_snapshot/i }));
    await user.click(screen.getByRole("button", { name: /Tool Output/i }));

    expect(screen.getByText(/… \(truncated\)/)).toBeInTheDocument();
    expect(screen.queryByText(/Row item 45/)).not.toBeInTheDocument();

    const expandBtn = screen.getByRole("button", { name: "Expand Full Snapshot" });
    await user.click(expandBtn);
    expect(screen.getByText(/Row item 45/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Collapse Snapshot" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Collapse Snapshot" }));
    expect(screen.queryByText(/Row item 45/)).not.toBeInTheDocument();
  });
});

describe("Browser-Native Live Transcription Mic Button (useSpeechRecognition)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;
  });

  it("disables Mic button with unsupported tooltip when SpeechRecognition is absent", () => {
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    delete (window as unknown as Record<string, unknown>).webkitSpeechRecognition;

    render(<ChatWorkspace {...makeBaseConsoleProps()} />);
    const micBtn = screen.getByRole("button", { name: "Start live voice dictation" });
    expect(micBtn).toBeDisabled();
    expect(micBtn).toHaveAttribute("title", "Live dictation is not supported in this browser");
  });

  it("streams live interim + final transcription after existing draft text, prefers processLocally, and stops cleanly on Stop or Submit", async () => {
    const user = userEvent.setup();
    const instances: Array<{
      continuous: boolean;
      interimResults: boolean;
      processLocally?: boolean;
      onresult: ((ev: unknown) => void) | null;
      onerror: ((ev: unknown) => void) | null;
      onend: (() => void) | null;
      start: ReturnType<typeof vi.fn>;
      stop: ReturnType<typeof vi.fn>;
    }> = [];

    class MockSpeechRecognition {
      continuous = false;
      interimResults = false;
      lang = "en-US";
      processLocally?: boolean = false;
      onresult: ((ev: unknown) => void) | null = null;
      onerror: ((ev: unknown) => void) | null = null;
      onend: (() => void) | null = null;
      start = vi.fn();
      stop = vi.fn(() => {
        this.onend?.();
      });
      static available = vi.fn().mockResolvedValue("available");
      static install = vi.fn().mockResolvedValue(true);

      constructor() {
        instances.push(this);
      }
    }

    (window as unknown as Record<string, unknown>).SpeechRecognition = MockSpeechRecognition;

    const onSendMessage = vi.fn().mockResolvedValue(undefined);
    render(<ChatWorkspace {...makeBaseConsoleProps()} onSendMessage={onSendMessage} />);

    const composer = screen.getByLabelText("Message") as HTMLTextAreaElement;
    await user.type(composer, "Check logs");

    const micBtn = screen.getByRole("button", { name: "Start live voice dictation" });
    expect(micBtn).not.toBeDisabled();
    await user.click(micBtn);

    expect(instances).toHaveLength(1);
    const rec = instances[0]!;
    expect(rec.continuous).toBe(true);
    expect(rec.interimResults).toBe(true);
    expect(rec.processLocally).toBe(true);
    expect(rec.start).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Stop live voice dictation" })).toHaveTextContent(
      "Listening…",
    );

    // Emit interim then final transcript -> appends cleanly after "Check logs"
    act(() => {
      rec.onresult?.({
        results: {
          length: 1,
          0: { isFinal: false, length: 1, 0: { transcript: "for nginx" } },
        },
      });
    });
    expect(composer.value).toBe("Check logs for nginx");

    act(() => {
      rec.onresult?.({
        results: {
          length: 2,
          0: { isFinal: true, length: 1, 0: { transcript: "for nginx errors" } },
          1: { isFinal: false, length: 1, 0: { transcript: "today" } },
        },
      });
    });
    expect(composer.value).toBe("Check logs for nginx errors today");

    // Submit stops dictation and sends combined prompt
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(rec.stop).toHaveBeenCalled();
    expect(onSendMessage).toHaveBeenCalledWith(
      "Check logs for nginx errors today",
      [],
      { activeSkills: [], connectors: [] },
    );
  });

  it("handles service-not-allowed by prompting 1-click Download on-device voice pack instead of mic permission error", async () => {
    const user = userEvent.setup();
    const instances: Array<{
      onresult: ((ev: unknown) => void) | null;
      onerror: ((ev: unknown) => void) | null;
      onend: (() => void) | null;
      start: ReturnType<typeof vi.fn>;
      stop: ReturnType<typeof vi.fn>;
    }> = [];

    const installMock = vi.fn().mockResolvedValue(true);

    class MockSpeechRecognition {
      continuous = false;
      interimResults = false;
      lang = "en-US";
      processLocally?: boolean = false;
      onresult = null;
      onerror: ((ev: unknown) => void) | null = null;
      onend: (() => void) | null = null;
      start = vi.fn();
      stop = vi.fn();
      static available = vi.fn().mockResolvedValue("downloadable");
      static install = installMock;

      constructor() {
        instances.push(this);
      }
    }

    (window as unknown as Record<string, unknown>).SpeechRecognition = MockSpeechRecognition;

    render(<ChatWorkspace {...makeBaseConsoleProps()} />);
    await user.click(screen.getByRole("button", { name: "Start live voice dictation" }));

    act(() => {
      instances[0]?.onerror?.({ error: "service-not-allowed" });
    });

    const downloadBtn = await screen.findByRole("button", {
      name: "Download on-device voice pack",
    });
    expect(downloadBtn).toBeInTheDocument();
    expect(screen.queryByText(/Microphone permission denied/i)).not.toBeInTheDocument();

    await user.click(downloadBtn);
    expect(installMock).toHaveBeenCalledWith({ langs: ["en-US"], processLocally: true });
    expect(instances).toHaveLength(2);
    expect(instances[1]?.start).toHaveBeenCalled();

    // Ensure no duplicate or missing form IDs/names
    const container = document.body;
    const controls = Array.from(container.querySelectorAll("input, select, textarea"));
    for (const el of controls) {
      expect(el.getAttribute("id")).toBeTruthy();
      expect(el.getAttribute("name")).toBeTruthy();
    }
    expect(within(document.body).queryByText(/Microphone permission denied/i)).not.toBeInTheDocument();
  });
});

describe("extractConsultProviderBadge & ChatWorkspace cloud.consult provider badge", () => {
  it("extracts web_llm:chatgpt, truncated failover JSON for web_llm:gemini, cloud provider_id, and parsed object outputs", () => {
    const chatgptBadge = extractConsultProviderBadge([
      {
        call_id: "c1",
        tool_name: "cloud.consult",
        arguments: { task: "hi" },
        output: JSON.stringify({
          ok: true,
          provider_id: "web_llm",
          model_slug: "web_llm:chatgpt",
          failover_attempts: [],
          content: "Hello",
        }),
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 120,
        status: "completed",
      },
    ]);
    expect(chatgptBadge).toEqual({
      label: "web_llm:chatgpt",
      providerId: "web_llm",
      modelSlug: "web_llm:chatgpt",
      hasFailover: false,
      failoverAttempts: [],
      tooltip: "Model: web_llm:chatgpt",
    });

    const truncatedGeminiOutput =
      '{"ok":true,"provider_id":"web_llm","model_slug":"web_llm:gemini","pool":"free",' +
      '"failover_attempts":["chatgpt: needs_human_login (CAPTCHA wall)","openrouter: 429 rate limit"],' +
      '"content":"Very long answer body that gets clipped right here... [truncated]';
    const geminiTruncatedBadge = extractConsultProviderBadge([
      {
        call_id: "c2",
        tool_name: "cloud.consult",
        arguments: { task: "solve" },
        output: truncatedGeminiOutput,
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 340,
        status: "completed",
      },
    ]);
    expect(geminiTruncatedBadge).not.toBeNull();
    expect(geminiTruncatedBadge?.label).toBe("web_llm:gemini");
    expect(geminiTruncatedBadge?.hasFailover).toBe(true);
    expect(geminiTruncatedBadge?.failoverAttempts).toEqual([
      "chatgpt: needs_human_login (CAPTCHA wall)",
      "openrouter: 429 rate limit",
    ]);
    expect(geminiTruncatedBadge?.tooltip).toContain("web_llm:gemini");
    expect(geminiTruncatedBadge?.tooltip).toContain("chatgpt: needs_human_login (CAPTCHA wall)");

    // Parsed object output + picking the last completed cloud.consult entry
    const nvidiaObjTrace = [
      {
        call_id: "c-old",
        tool_name: "cloud.consult",
        arguments: {},
        output: JSON.stringify({
          ok: true,
          provider_id: "web_llm",
          model_slug: "web_llm:chatgpt",
          failover_attempts: [],
        }),
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 100,
        status: "completed",
      },
      {
        call_id: "c-new",
        tool_name: "cloud__consult",
        arguments: {},
        output: {
          ok: true,
          provider_id: "nvidia_nim",
          model_slug: "cloud:nvidia_nim:nemotron-3-ultra-550b-a55b",
          failover_attempts: [],
        } as unknown as string,
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 210,
        status: "completed",
      },
    ] satisfies ToolTraceItem[];

    const nvidiaBadge = extractConsultProviderBadge(nvidiaObjTrace);
    expect(nvidiaBadge).toEqual({
      label: "nvidia_nim",
      providerId: "nvidia_nim",
      modelSlug: "cloud:nvidia_nim:nemotron-3-ultra-550b-a55b",
      hasFailover: false,
      failoverAttempts: [],
      tooltip: "Model: cloud:nvidia_nim:nemotron-3-ultra-550b-a55b",
    });
  });

  it("renders compact provider & failover badges next to Tool Calls (N) for both persisted messages and live streaming runs", () => {
    const messages: MessageResponse[] = [
      {
        id: "m-u1",
        session_id: "sess-1",
        role: "user",
        content: "Question 1",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-18T00:00:00Z",
      },
      {
        id: "m-a1",
        session_id: "sess-1",
        role: "assistant",
        content: "Answer from ChatGPT",
        reasoning_content: null,
        tool_calls_json: null,
        tool_trace: [
          {
            call_id: "c-chatgpt",
            tool_name: "cloud.consult",
            arguments: { task: "Question 1" },
            output: JSON.stringify({
              ok: true,
              provider_id: "web_llm",
              model_slug: "web_llm:chatgpt",
              failover_attempts: [],
              content: "Answer from ChatGPT",
            }),
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 150,
            status: "completed",
          },
        ],
        created_at: "2026-12-18T00:00:01Z",
      },
      {
        id: "m-u2",
        session_id: "sess-1",
        role: "user",
        content: "Question 2",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-18T00:00:02Z",
      },
      {
        id: "m-a2",
        session_id: "sess-1",
        role: "assistant",
        content: "Answer from Gemini after failover",
        reasoning_content: null,
        tool_calls_json: null,
        tool_trace: [
          {
            call_id: "c-gemini",
            tool_name: "cloud.consult",
            arguments: { task: "Question 2" },
            output:
              '{"ok":true,"provider_id":"web_llm","model_slug":"web_llm:gemini",' +
              '"failover_attempts":["chatgpt: needs_human_login"],"content":"Long... [truncated]',
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 420,
            status: "completed",
          },
        ],
        created_at: "2026-12-18T00:00:03Z",
      },
      {
        id: "m-u3",
        session_id: "sess-1",
        role: "user",
        content: "Question 3",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-18T00:00:04Z",
      },
      {
        id: "m-a3",
        session_id: "sess-1",
        role: "assistant",
        content: "Answer from Nemotron",
        reasoning_content: null,
        tool_calls_json: null,
        tool_trace: [
          {
            call_id: "c-nim",
            tool_name: "cloud.consult",
            arguments: { task: "Question 3" },
            output: JSON.stringify({
              ok: true,
              provider_id: "nvidia_nim",
              model_slug: "cloud:nvidia_nim:nemotron-3-ultra-550b-a55b",
              failover_attempts: [],
              content: "Answer from Nemotron",
            }),
            tier: "tier_0_read_only",
            decision: "auto_allow",
            duration_ms: 210,
            status: "completed",
          },
        ],
        created_at: "2026-12-18T00:00:05Z",
      },
    ];

    const liveToolTrace: ToolTraceItem[] = [
      {
        call_id: "c-live-failover",
        tool_name: "cloud.consult",
        arguments: { task: "Live question" },
        output: JSON.stringify({
          ok: true,
          provider_id: "web_llm",
          model_slug: "web_llm:gemini",
          failover_attempts: ["chatgpt: login wall"],
          content: "Streaming answer",
        }),
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 300,
        status: "completed",
      },
    ];

    render(
      <ChatWorkspace
        {...makeBaseConsoleProps()}
        messages={messages}
        sending={true}
        liveToolTrace={liveToolTrace}
      />,
    );

    const chatgptBadge = screen.getByText("web_llm:chatgpt");
    expect(chatgptBadge).toBeInTheDocument();
    expect(chatgptBadge.textContent).not.toMatch(/failover/i);

    const geminiFailoverBadges = screen.getAllByText(/web_llm:gemini · failover/i);
    // One from persisted m-a2 and one from liveToolTrace
    expect(geminiFailoverBadges).toHaveLength(2);
    expect(geminiFailoverBadges[0]).toHaveAttribute(
      "title",
      expect.stringContaining("chatgpt: needs_human_login"),
    );
    expect(geminiFailoverBadges[1]).toHaveAttribute(
      "title",
      expect.stringContaining("chatgpt: login wall"),
    );

    const nimBadge = screen.getByText("nvidia_nim");
    expect(nimBadge).toBeInTheDocument();
    expect(nimBadge).toHaveAttribute(
      "title",
      expect.stringContaining("cloud:nvidia_nim:nemotron-3-ultra-550b-a55b"),
    );
  });
});
