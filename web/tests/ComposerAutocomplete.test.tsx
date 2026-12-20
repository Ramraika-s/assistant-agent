import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../src/App";
import { DaemonApiClient } from "../src/lib/api";
import type {
  ConnectorsResponse,
  HealthResponse,
  MessageResponse,
  ModelProfileSummary,
  SessionResponse,
  SkillListResponse,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function assertUniqueFormIdsAndNames(container: HTMLElement) {
  const controls = Array.from(container.querySelectorAll("input, select, textarea"));
  const ids = controls.map((el) => el.getAttribute("id"));
  expect(controls.length).toBeGreaterThan(0);
  for (const el of controls) {
    expect(el.getAttribute("id")).toBeTruthy();
    expect(el.getAttribute("name")).toBeTruthy();
  }
  expect(new Set(ids).size).toBe(ids.length);
}

const SAMPLE_HEALTH: HealthResponse = {
  status: "ok",
  daemon_host: "127.0.0.1",
  daemon_port: 8787,
  db_path: "runtime/assistant_agent.db",
  llm_base_url: "http://127.0.0.1:8080/v1",
  llm_reachable: true,
  mcp_servers: { dev_ops: 8, fedora_sys: 9 },
};

const SAMPLE_MODELS: ModelProfileSummary[] = [
  {
    name: "fast",
    model: "fast",
    temperature: 0.7,
    top_p: 0.8,
    top_k: 20,
    min_p: 0.0,
    repeat_penalty: 1.0,
    presence_penalty: 1.5,
    reasoning_effort: null,
    enable_thinking: false,
    display_name: "Qwen 3.5",
    parameter_size: "4B",
    short_label: "Qwen 3.5 (4B)",
    thinking_mode: "toggle",
    thinking_options: ["off", "on"],
    default_thinking: "off",
    context_window: 32768,
    supports_vision: true,
    supports_tools: true,
    hidden_in_selector: false,
  },
];

const SAMPLE_CONNECTORS: ConnectorsResponse = {
  total: 4,
  mcp_count: 1,
  builtin_count: 3,
  commands: [
    {
      name: "compact",
      command: "/compact",
      argument_hint: "[focus]",
      description: "Compact older conversation turns into a lossless summary checkpoint.",
    },
  ],
  connectors: [
    {
      id: "dev_ops",
      mention: "@dev_ops",
      label: "Dev Ops",
      kind: "mcp",
      description: "Prioritize git and rootless Podman development tools.",
      requires_argument: false,
      argument_hint: "",
      tool_count: 8,
      available: true,
    },
    {
      id: "git",
      mention: "@git",
      label: "Git Snapshot",
      kind: "builtin",
      description: "Inject read-only git branch, status, diff-stat, and recent commits.",
      requires_argument: false,
      argument_hint: "",
      tool_count: 0,
      available: true,
    },
    {
      id: "file",
      mention: "@file",
      label: "File Context",
      kind: "builtin",
      description: "Inject a PolicyEngine-checked local file (e.g. @file:README.md).",
      requires_argument: true,
      argument_hint: "<path>",
      tool_count: 0,
      available: true,
    },
    {
      id: "data",
      mention: "@data",
      label: "Data Vault",
      kind: "builtin",
      description: "Prioritize searching and reading files in the personal data/ vault.",
      requires_argument: false,
      argument_hint: "",
      tool_count: 0,
      available: true,
    },
  ],
};

const SAMPLE_SKILLS: SkillListResponse = {
  skills_dir: "skills",
  revision: 1,
  total: 2,
  enabled_count: 1,
  skills: [
    {
      slug: "fedora-ops",
      name: "fedora-ops",
      description: "Fedora 45 diagnostics and safe dnf5 conventions.",
      tags: ["fedora"],
      enabled: true,
      path: "skills/fedora-ops/SKILL.md",
      references: [],
      updated_at: "2026-12-16T12:00:00Z",
      line_count: 18,
      char_count: 420,
      argument_hint: "",
      license: "",
      compatibility: "",
      parse_error: null,
      revision: 1,
    },
    {
      slug: "disabled-skill",
      name: "disabled-skill",
      description: "Should not appear in slash autocomplete.",
      tags: [],
      enabled: false,
      path: "skills/disabled-skill/SKILL.md",
      references: [],
      updated_at: "2026-12-16T12:00:00Z",
      line_count: 5,
      char_count: 80,
      argument_hint: "",
      license: "",
      compatibility: "",
      parse_error: null,
      revision: 1,
    },
  ],
};

describe("Composer / & @ Autocomplete, Skill Pinning & Connector Warnings (Task 8.5B)", () => {
  beforeEach(() => {
    vi.stubGlobal("WebSocket", undefined);
  });

  it("supports keyboard-navigable / and @ popovers, @file:<path>, 1-click skill pinning, per-turn chip clearing, and connector_warnings", async () => {
    const user = userEvent.setup();
    let sessions: SessionResponse[] = [
      {
        id: "sess-auto",
        title: "Autocomplete Session",
        model_profile: "fast",
        pinned_skills: [],
        created_at: "2026-12-16T12:00:00Z",
        updated_at: "2026-12-16T12:00:00Z",
      },
    ];
    let messages: MessageResponse[] = [];
    const sentChatBodies: Array<Record<string, unknown>> = [];
    const pinnedRequests: string[][] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/health")) return jsonResponse(SAMPLE_HEALTH);
      if (url.endsWith("/models")) return jsonResponse(SAMPLE_MODELS);
      if (url.includes("/sessions?limit=")) return jsonResponse(sessions);
      if (url.includes("/approvals")) return jsonResponse([]);
      if (url.includes("/audit")) return jsonResponse([]);
      if (url.endsWith("/profile")) {
        return jsonResponse({
          display_name: "Shivam",
          preferred_model: "fast",
          default_reasoning_effort: "off",
          auto_episodic_summary: true,
          memory_enabled: true,
        });
      }
      if (url.endsWith("/connectors") && method === "GET") return jsonResponse(SAMPLE_CONNECTORS);
      if (url.endsWith("/skills") && method === "GET") return jsonResponse(SAMPLE_SKILLS);
      if (url.endsWith("/sessions/sess-auto/messages")) return jsonResponse(messages);
      if (url.includes("/sessions/sess-auto/context")) {
        return jsonResponse({
          session_id: "sess-auto",
          context_usage: {
            prompt_tokens: 200,
            context_window: 32768,
            fill_ratio: 0.006,
            auto_compact_threshold: 0.8,
            compaction_count: 0,
            last_compacted_at: null,
          },
          compactions: [],
        });
      }
      if (url.endsWith("/sessions/sess-auto/workspace")) {
        return jsonResponse({ session_id: "sess-auto", attachments: [], repos: [] });
      }
      if (url.endsWith("/sessions/sess-auto/skills") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { pinned_skills: string[] };
        pinnedRequests.push(body.pinned_skills);
        sessions = sessions.map((s) =>
          s.id === "sess-auto" ? { ...s, pinned_skills: body.pinned_skills } : s,
        );
        return jsonResponse({ session_id: "sess-auto", pinned_skills: body.pinned_skills });
      }
      if (url.endsWith("/sessions/sess-auto/chat") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        sentChatBodies.push(body);
        messages = [
          ...messages,
          {
            id: `u-${messages.length + 1}`,
            session_id: "sess-auto",
            role: "user",
            content: String(body.content ?? ""),
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-16T12:01:00Z",
          },
          {
            id: `a-${messages.length + 2}`,
            session_id: "sess-auto",
            role: "assistant",
            content: "Checked README and git.",
            reasoning_content: null,
            tool_calls_json: null,
            created_at: "2026-12-16T12:01:01Z",
          },
        ];
        return jsonResponse({
          session_id: "sess-auto",
          status: "completed",
          assistant_message: messages[messages.length - 1],
          tool_events: [],
          pending_approvals: [],
          connector_warnings: ["@file:runtime/daemon.token blocked by policy"],
        });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "ac-tok");
    const { container } = render(
      <MemoryRouter>
        <App client={client} />
      </MemoryRouter>,
    );

    await screen.findByText("Autocomplete Session");
    await user.click(screen.getByText("Autocomplete Session"));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "http://127.0.0.1:8787/connectors",
        expect.anything(),
      );
    });

    const composer = screen.getByLabelText("Message") as HTMLTextAreaElement;
    assertUniqueFormIdsAndNames(container);

    // 1. Typing "/" opens popover with /compact and enabled skills (not disabled-skill)
    await user.type(composer, "/");
    const slashListbox = await screen.findByRole("listbox", { name: "Commands and skills" });
    expect(within(slashListbox).getByText("/compact")).toBeInTheDocument();
    expect(within(slashListbox).getByText("/fedora-ops")).toBeInTheDocument();
    expect(within(slashListbox).queryByText("/disabled-skill")).not.toBeInTheDocument();

    // Filter on "fed" -> ArrowDown / Enter selects /fedora-ops without submitting chat
    await user.type(composer, "fed");
    await user.keyboard("{Enter}");
    expect(sentChatBodies).toHaveLength(0);

    const chipsBar = screen.getByLabelText("Active skills and connectors");
    expect(within(chipsBar).getByText("/fedora-ops")).toBeInTheDocument();

    // 2. Pin /fedora-ops -> calls PATCH /sessions/sess-auto/skills & shows Pinned badge; Unpin works
    await user.click(within(chipsBar).getByRole("button", { name: "Pin" }));
    expect(await within(chipsBar).findByText("Pinned")).toBeInTheDocument();
    expect(pinnedRequests).toEqual([["fedora-ops"]]);

    await user.click(within(chipsBar).getByRole("button", { name: "Unpin skill fedora-ops" }));
    await waitFor(() => {
      expect(within(chipsBar).queryByText("Pinned")).not.toBeInTheDocument();
    });
    expect(pinnedRequests).toEqual([["fedora-ops"], []]);

    // Re-add /fedora-ops via "/" click + Escape dismissal check
    await user.click(screen.getByRole("button", { name: "Insert slash command or skill" }));
    expect(await screen.findByRole("listbox", { name: "Commands and skills" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("listbox")).not.toBeInTheDocument();

    await user.clear(composer);
    await user.type(composer, "/fedora");
    await user.keyboard("{Tab}");
    expect(within(screen.getByLabelText("Active skills and connectors")).getByText("/fedora-ops")).toBeInTheDocument();

    // 3. "@" opens connectors popover, ArrowDown + Tab selects @git, @file inserts @file: and Space converts @file:README.md
    await user.type(composer, "@g");
    const connListbox = await screen.findByRole("listbox", { name: "Connectors" });
    expect(within(connListbox).getByText("@git")).toBeInTheDocument();
    await user.keyboard("{ArrowDown}{Tab}");
    expect(within(screen.getByLabelText("Active skills and connectors")).getByText("@git")).toBeInTheDocument();

    await user.type(composer, "@fi");
    await screen.findByRole("listbox", { name: "Connectors" });
    await user.keyboard("{Enter}");
    expect(composer.value).toContain("@file:");

    await user.type(composer, "README.md ");
    expect(
      within(screen.getByLabelText("Active skills and connectors")).getByText("@file:README.md"),
    ).toBeInTheDocument();

    // 4. Submit message -> forwards active_skills + connectors, clears per-turn chips, shows connector_warnings
    await user.type(composer, "Summarize repo");
    await user.click(screen.getByRole("button", { name: "Send" }));

    await waitFor(() => {
      expect(sentChatBodies).toHaveLength(1);
    });
    expect(sentChatBodies[0]).toMatchObject({
      content: "Summarize repo",
      active_skills: ["fedora-ops"],
      connectors: ["git", "file:README.md"],
    });

    // Per-turn chips cleared
    expect(screen.queryByLabelText("Active skills and connectors")).not.toBeInTheDocument();

    // Dismissible connector_warnings banner rendered
    const warnBanner = await screen.findByText(/@file:runtime\/daemon\.token blocked by policy/);
    expect(warnBanner).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Dismiss connector warnings" }));
    expect(
      screen.queryByText(/@file:runtime\/daemon\.token blocked by policy/),
    ).not.toBeInTheDocument();
  });
});
