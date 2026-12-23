import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ChatWorkspace } from "../src/components/chat/ChatWorkspace";
import { SkillsView } from "../src/components/SkillsView";
import { DaemonApiClient } from "../src/lib/api";
import type {
  AgentsMdSummary,
  ModelProfileSummary,
  SkillListResponse,
  SkillWarning,
} from "../src/types";

const MOCK_MODEL: ModelProfileSummary = {
  name: "primary",
  model: "primary",
  temperature: 0.2,
  top_p: 0.9,
  top_k: 40,
  min_p: 0.05,
  repeat_penalty: 1.0,
  presence_penalty: 0.0,
  reasoning_effort: "medium",
  enable_thinking: null,
  display_name: "Primary",
  short_label: "Primary",
  supports_vision: false,
  supports_tools: true,
};

const WS_AGENTS_MD: AgentsMdSummary = {
  exists: true,
  path: "/tmp/demo-ws/AGENTS.md",
  status: "loaded",
  mode: "full",
  chars: 320,
  lines: 12,
  est_tokens: 80,
  budget_compact: 6000,
  budget_full: 20000,
  headings_count: 2,
  warning: null,
};

const WS_WARNINGS: SkillWarning[] = [
  {
    code: "skill_name_collision",
    skill_name: "fedora-ops",
    message:
      "Workspace skill 'fedora-ops' was ignored because a system skill with the same name already exists.",
  },
];

const MERGED_SKILLS_RESPONSE: SkillListResponse = {
  skills_dir: "skills",
  revision: 1,
  total: 2,
  enabled_count: 2,
  warnings: WS_WARNINGS,
  agents_md: WS_AGENTS_MD,
  skills: [
    {
      slug: "fedora-ops",
      name: "fedora-ops",
      description: "System Fedora operations guide.",
      tags: ["fedora"],
      enabled: true,
      path: "skills/fedora-ops/SKILL.md",
      references: [],
      resources: [],
      source: "system",
      updated_at: "2026-12-23T00:00:00Z",
      line_count: 20,
      char_count: 400,
      argument_hint: "",
      license: "",
      compatibility: "",
      parse_error: null,
      revision: 1,
    },
    {
      slug: "demo-ws-skill",
      name: "demo-ws-skill",
      description: "Repo-scoped demo workflow.",
      tags: ["repo"],
      enabled: true,
      path: "/tmp/demo-ws/.assistant-agent/skills/demo-ws-skill/SKILL.md",
      references: ["references/guide.md", "scripts/check.sh"],
      resources: ["references/guide.md", "scripts/check.sh"],
      source: "workspace",
      updated_at: "2026-12-23T00:00:00Z",
      line_count: 10,
      char_count: 200,
      argument_hint: "",
      license: "",
      compatibility: "",
      parse_error: null,
      revision: 0,
    },
  ],
};

describe("Task 19B — Web UI Workspace AGENTS.md pill, SkillSourceBadge & collision banner", () => {
  it("passes workspace_path and workspace_trusted query params in DaemonApiClient.listSkills", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () =>
      new Response(JSON.stringify(MERGED_SKILLS_RESPONSE), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "tok");

    await client.listSkills();
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("http://127.0.0.1:8787/skills");

    await client.listSkills({ workspacePath: "/tmp/demo-ws", workspaceTrusted: true });
    expect(String(fetchMock.mock.calls[1]?.[0])).toBe(
      "http://127.0.0.1:8787/skills?workspace_path=%2Ftmp%2Fdemo-ws&workspace_trusted=true",
    );

    await client.listSkills({ workspacePath: "/tmp/demo-ws", workspaceTrusted: false });
    expect(String(fetchMock.mock.calls[2]?.[0])).toBe(
      "http://127.0.0.1:8787/skills?workspace_path=%2Ftmp%2Fdemo-ws&workspace_trusted=false",
    );
  });

  it("renders AgentsMdPill, collision banner, and System/Workspace badges in ChatWorkspace skill picker", async () => {
    const user = userEvent.setup();
    render(
      <ChatWorkspace
        activeSessionId="s1"
        workspacePath="/tmp/demo-ws"
        agentsMd={WS_AGENTS_MD}
        workspaceWarnings={WS_WARNINGS}
        availableSkills={MERGED_SKILLS_RESPONSE.skills}
        messages={[]}
        toolEvents={[]}
        pendingApprovals={[]}
        models={[MOCK_MODEL]}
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
        onInspectVision={vi.fn().mockResolvedValue({} as never)}
        onUploadImage={vi.fn().mockResolvedValue({} as never)}
        onFetchAttachmentPreview={vi.fn().mockResolvedValue("")}
      />,
    );

    expect(screen.getByText("AGENTS.md · ~80 tok")).toBeInTheDocument();
    expect(
      screen.getByText(/Workspace skill 'fedora-ops' was ignored/i),
    ).toBeInTheDocument();

    const input = screen.getByLabelText("Message");
    await user.type(input, "/");

    expect(await screen.findByText("/demo-ws-skill")).toBeInTheDocument();
    expect(screen.getByText("Workspace")).toBeInTheDocument();
    expect(screen.getByText("System")).toBeInTheDocument();
    expect(screen.getByText("2 files")).toBeInTheDocument();
    expect(screen.getByText("references/guide.md, scripts/check.sh")).toBeInTheDocument();
  });

  it("keeps unbound chat free of AGENTS.md pill and workspace warning clutter", () => {
    render(
      <ChatWorkspace
        activeSessionId={null}
        workspacePath={null}
        agentsMd={null}
        workspaceWarnings={[]}
        availableSkills={[MERGED_SKILLS_RESPONSE.skills[0]]}
        messages={[]}
        toolEvents={[]}
        pendingApprovals={[]}
        models={[MOCK_MODEL]}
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
        onInspectVision={vi.fn().mockResolvedValue({} as never)}
        onUploadImage={vi.fn().mockResolvedValue({} as never)}
        onFetchAttachmentPreview={vi.fn().mockResolvedValue("")}
      />,
    );

    expect(screen.queryByText(/AGENTS\.md/i)).toBeNull();
    expect(screen.queryByRole("status", { name: "Workspace context warnings" })).toBeNull();
  });

  it("renders System/Workspace badges, resource paths, and warning banner in SkillsView", async () => {
    const fetchMock = vi.fn<typeof fetch>(async () =>
      new Response(JSON.stringify(MERGED_SKILLS_RESPONSE), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "tok");

    render(<SkillsView client={client} workspacePath="/tmp/demo-ws" workspaceTrusted={true} />);

    await waitFor(() => {
      expect(screen.getByText("/demo-ws-skill")).toBeInTheDocument();
    });
    expect(screen.getByText("Workspace")).toBeInTheDocument();
    expect(screen.getByText("System")).toBeInTheDocument();
    expect(screen.getByText("Repo Skill")).toBeInTheDocument();
    expect(screen.getByText("references/guide.md")).toBeInTheDocument();
    expect(screen.getByText("scripts/check.sh")).toBeInTheDocument();
    expect(screen.getByText(/Workspace skill 'fedora-ops' was ignored/i)).toBeInTheDocument();
  });
});
