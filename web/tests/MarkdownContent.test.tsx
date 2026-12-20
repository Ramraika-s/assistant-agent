import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { MarkdownContent } from "../src/components/MarkdownContent";
import { ThinkingDropdown } from "../src/components/ThinkingDropdown";
import { ToolCallsDropdown } from "../src/components/ToolCallsDropdown";
import type { MessageResponse, ModelProfileSummary, ToolTraceItem } from "../src/types";

const SAMPLE_MODELS: ModelProfileSummary[] = [
  {
    name: "primary",
    model: "primary",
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

describe("MarkdownContent (Task 10.2B)", () => {
  it("renders GFM tables inside a horizontally scrollable .md-table-wrap container", () => {
    const md = [
      "| Account | Email | Role | Scopes | Default | Status |",
      "| --- | --- | --- | --- | --- | --- |",
      "| personal | a@gmail.com | owner | gmail,cal | yes | active |",
      "| work | b@corp.com | writer | gmail,drive | no | active |",
    ].join("\n");

    const { container } = render(<MarkdownContent content={md} />);
    const wrap = container.querySelector(".md-table-wrap");
    expect(wrap).not.toBeNull();
    const table = wrap?.querySelector("table");
    expect(table).not.toBeNull();
    expect(screen.getByText("a@gmail.com")).toBeInTheDocument();
    expect(screen.getByText("b@corp.com")).toBeInTheDocument();
  });

  it("renders fenced code blocks with language badge, syntax highlighting, and working Copy button", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const md = [
      "```python",
      "def greet(name: str) -> str:",
      '    return f"Hello, {name}"',
      "```",
    ].join("\n");

    const { container } = render(<MarkdownContent content={md} />);
    expect(container.querySelector(".md-code-lang")?.textContent).toBe("python");
    expect(container.querySelector(".hljs-keyword")?.textContent).toBe("def");

    const copyBtn = screen.getByRole("button", { name: "Copy python code" });
    expect(copyBtn).toHaveTextContent("Copy");

    await user.click(copyBtn);
    expect(writeText).toHaveBeenCalledWith(
      'def greet(name: str) -> str:\n    return f"Hello, {name}"',
    );
    expect(copyBtn).toHaveTextContent("Copied");
  });

  it("never corrupts regexes, shell variables, or prices with single $ into KaTeX math", () => {
    const md = [
      "Regex `^[a-z0-9_-]+$` and `\\d+` and `foo_bar_baz` and `<div>` stay literal.",
      "Prose with $HOME, $PATH, $50 to $100, and bare ^[a-z0-9_-]+$ must NOT become math.",
      "Inline code `\\(a+b\\)` and fenced code:",
      "```regex",
      "^[a-z0-9_-]+$",
      "```",
    ].join("\n\n");

    const { container } = render(<MarkdownContent content={md} />);
    expect(container.querySelector(".katex")).toBeNull();
    expect(screen.getAllByText("^[a-z0-9_-]+$").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("\\d+")).toBeInTheDocument();
    expect(screen.getByText("foo_bar_baz")).toBeInTheDocument();
    expect(screen.getByText("<div>")).toBeInTheDocument();
    expect(screen.getByText(/\$HOME/)).toBeInTheDocument();
    expect(screen.getByText(/\$50 to \$100/)).toBeInTheDocument();
    expect(screen.getByText("\\(a+b\\)")).toBeInTheDocument();
  });

  it("renders KaTeX display $$x^2$$, \\[...\\], and inline \\(a+b\\) math cleanly", () => {
    const md = [
      "Inline sum \\(a + b\\) and function \\(f(x) = x + 1\\).",
      "",
      "$$x^2$$",
      "",
      "\\[",
      "E = mc^2",
      "\\]",
    ].join("\n");

    const { container } = render(<MarkdownContent content={md} />);
    const katexNodes = container.querySelectorAll(".katex");
    expect(katexNodes.length).toBeGreaterThanOrEqual(4);
    expect(container.querySelector(".katex-display")).not.toBeNull();
  });

  it("renders currency-safe inline $...$ LaTeX without turning currency or code into math", () => {
    const mathMd = [
      "Tokens $Q_t, K_{1:t}, V_{1:t}$ attend in $O(N^2)$ time $\\rightarrow$ cached.",
      "Memory: $2 \\times 32 \\text{ bytes} \\approx \\textbf{2.1 GB}$ for $L=32, H=32, D=128$ and $Q_t$.",
    ].join("\n\n");

    const { container: mathContainer } = render(<MarkdownContent content={mathMd} />);
    const inlineKatex = mathContainer.querySelectorAll(".katex");
    expect(inlineKatex.length).toBeGreaterThanOrEqual(6);
    expect(mathContainer.querySelector(".katex-display")).toBeNull();

    const proseMd = "Costs $5 to $10 per month, or $0.00 free tier ($8,400/month max), plus `$HOME`.";
    const { container: proseContainer } = render(<MarkdownContent content={proseMd} />);
    expect(proseContainer.querySelector(".katex")).toBeNull();
    expect(
      within(proseContainer).getByText(
        /Costs \$5 to \$10 per month, or \$0\.00 free tier \(\$8,400\/month max\), plus/,
      ),
    ).toBeInTheDocument();
    expect(within(proseContainer).getByText("$HOME")).toBeInTheDocument();
  });

  it("neutralizes XSS scripts, inline HTML tags, and unsafe link protocols", () => {
    const md = [
      "<script>window.__xss = true;</script>",
      "<img src=x onerror=\"alert(1)\" />",
      "Safe [HTTPS](https://example.com/docs) and [Mail](mailto:ops@example.com).",
      "Unsafe [JS](javascript:alert(1)) and [Data](data:text/html,evil).",
    ].join("\n\n");

    const { container } = render(<MarkdownContent content={md} />);
    expect(container.querySelector("script")).toBeNull();
    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByText(/<script>window\.__xss = true;<\/script>/)).toBeInTheDocument();

    const httpsLink = screen.getByRole("link", { name: "HTTPS" });
    expect(httpsLink).toHaveAttribute("href", "https://example.com/docs");
    expect(httpsLink).toHaveAttribute("target", "_blank");
    expect(httpsLink).toHaveAttribute("rel", "noopener noreferrer");

    const mailLink = screen.getByRole("link", { name: "Mail" });
    expect(mailLink).toHaveAttribute("href", "mailto:ops@example.com");

    expect(screen.queryByRole("link", { name: "JS" })).toBeNull();
    expect(screen.queryByRole("link", { name: "Data" })).toBeNull();
    expect(screen.getByText("JS")).toHaveClass("md-blocked-link");
    expect(screen.getByText("Data")).toHaveClass("md-blocked-link");
  });

  it("handles unclosed streaming code fences and delimiters without throwing", () => {
    const partial = "Streaming...\n\n```bash\necho $HOME\n```\n\nAnd partial math \\(a + ";
    const { container } = render(<MarkdownContent content={partial} />);
    expect(container.querySelector(".md-code-block")).not.toBeNull();
    expect(container.querySelector("code.language-bash")?.textContent).toContain("echo $HOME");
    expect(screen.getByText(/And partial math \(a \+/)).toBeInTheDocument();

    const unclosedFence = "Streaming...\n\n```bash\necho $HOME";
    const { container: c2 } = render(<MarkdownContent content={unclosedFence} />);
    expect(c2.querySelector("code.language-bash")?.textContent).toContain("echo $HOME");
  });

  it("renders Thinking variant inside ThinkingDropdown and subtle tools.activate chip in ToolCallsDropdown", async () => {
    const user = userEvent.setup();
    const trace: ToolTraceItem[] = [
      {
        call_id: "c-act",
        tool_name: "tools.activate",
        arguments: { servers: ["google", "github"] },
        output: JSON.stringify({
          ok: true,
          activated: ["google", "github"],
          tools: ["google.gmail_send", "github.create_issue"],
          already_active: [],
        }),
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 1,
        status: "completed",
      },
      {
        call_id: "c-read",
        tool_name: "google.gmail_list",
        arguments: { max_results: 5 },
        output: '{"messages": []}',
        tier: "tier_0_read_only",
        decision: "auto_allow",
        duration_ms: 42,
        status: "completed",
      },
    ];

    const { container } = render(
      <div>
        <ThinkingDropdown reasoningContent={"1. Check **inbox**\n2. Verify `^[a-z]+$`"} />
        <ToolCallsDropdown toolTrace={trace} />
      </div>,
    );

    await user.click(screen.getByRole("button", { name: /Thinking/i }));
    expect(container.querySelector(".md-content-thinking")).not.toBeNull();
    expect(screen.getByText("inbox").tagName.toLowerCase()).toBe("strong");

    await user.click(screen.getByRole("button", { name: /Tool Calls \(2\)/i }));
    const activateChip = screen.getByRole("button", {
      name: /Loaded toolsets: google, github/i,
    });
    expect(activateChip).toHaveClass("tool-activate-chip");
    expect(screen.getByText("google.gmail_list")).toBeInTheDocument();
  });

  it("renders assistant replies as Markdown and keeps user prompts plain text with @connector highlights", () => {
    const messages: MessageResponse[] = [
      {
        id: "m-u",
        session_id: "s-1",
        role: "user",
        content: "@google check **not bold** $HOME ^[a-z]+$\nline 2",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T02:00:00Z",
      },
      {
        id: "m-a",
        session_id: "s-1",
        role: "assistant",
        content: "Here is **bold** and `^[a-z0-9_-]+$`.",
        reasoning_content: null,
        tool_calls_json: null,
        created_at: "2026-12-17T02:00:01Z",
      },
    ];

    const { container } = render(
      <ChatWorkspace
        activeSessionId="s-1"
        messages={messages}
        toolEvents={[]}
        pendingApprovals={[]}
        models={SAMPLE_MODELS}
        selectedProfile="primary"
        onSelectProfile={vi.fn()}
        reasoningEffort="medium"
        onChangeReasoningEffort={vi.fn()}
        sending={false}
        liveReasoning={null}
        liveToolTrace={[]}
        diagnosticError={null}
        onSendMessage={vi.fn().mockResolvedValue(undefined)}
        onResolveApproval={vi.fn().mockResolvedValue(undefined)}
        onInspectVision={vi.fn()}
        onUploadImage={vi.fn()}
        onFetchAttachmentPreview={vi.fn()}
      />,
    );

    const userCard = container.querySelector(".msg-user") as HTMLElement;
    expect(within(userCard).getByText("@google")).toHaveClass("msg-connector-mention");
    expect(within(userCard).getByText(/\*\*not bold\*\*/)).toBeInTheDocument();
    expect(userCard.querySelector("strong")).toBeNull();

    const assistantCard = container.querySelector(".msg-assistant") as HTMLElement;
    expect(within(assistantCard).getByText("bold").tagName.toLowerCase()).toBe("strong");
    expect(within(assistantCard).getByText("^[a-z0-9_-]+$")).toBeInTheDocument();
  });
});
