import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { DaemonApiClient } from "../src/lib/api";
import { PromptsSettingsPage } from "../src/pages/settings/PromptsSettingsPage";
import type {
  CodingMode,
  PromptFamily,
  PromptGroup,
  PromptSectionResponse,
  PromptTier,
} from "../src/types";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeItem(
  key: string,
  group: PromptGroup,
  title: string,
  opts?: Partial<PromptSectionResponse>,
): PromptSectionResponse {
  const stem = key.startsWith("namespace_") ? key.slice("namespace_".length) : key;
  const full = opts?.default_full ?? `Full body for ${title}.`;
  const compact = opts?.default_compact ?? `Compact ${title}.`;
  return {
    key,
    group,
    title,
    description: opts?.description ?? `Description for ${title}.`,
    warn_on_edit: opts?.warn_on_edit ?? false,
    max_length: opts?.max_length ?? 4000,
    content: opts?.full_content ?? full,
    default_content: full,
    is_customized: opts?.is_overridden_full ?? false,
    is_overridden: opts?.is_overridden_full ?? false,
    full_content: opts?.full_content ?? full,
    compact_content: opts?.compact_content ?? compact,
    default_full: full,
    default_compact: compact,
    is_overridden_full: opts?.is_overridden_full ?? false,
    is_overridden_compact: opts?.is_overridden_compact ?? false,
    source_path: `prompts/${group}/${stem}.md`,
  };
}

function buildAll27Prompts(): PromptSectionResponse[] {
  return [
    makeItem("persona", "core", "Persona & Style", {
      full_content: "Custom full persona.",
      default_full: "Default full persona.",
      is_overridden_full: true,
    }),
    makeItem("tool_guidance", "core", "Execution & Tool Discovery", {
      default_full: "Rules {{tool_call_parallelism_rule}}",
      default_compact: "Compact rules {{tool_call_parallelism_rule}}",
    }),
    makeItem("security_guardrails", "core", "Operational Security Rules", {
      warn_on_edit: true,
    }),
    makeItem("custom_instructions", "core", "Custom Instructions", {
      default_full: "",
      default_compact: "",
    }),
    makeItem("mode_plan", "modes", "Plan Mode"),
    makeItem("mode_ask", "modes", "Ask Mode"),
    makeItem("mode_code", "modes", "Code Mode"),
    makeItem("orchestrator_coordinator", "workers", "Orchestrator Coordinator"),
    makeItem("subagent_worker", "workers", "Subagent Worker"),
    makeItem("browser_subagent", "workers", "Browser Subagent"),
    makeItem("compaction", "workers", "Context Compaction"),
    makeItem("commit_message", "workers", "Commit Message Generator"),
    makeItem("cloud_consultant", "workers", "Cloud Consultant"),
    makeItem("memory_summarizer", "workers", "Episodic Memory Summarizer"),
    makeItem("vision_inspector", "workers", "Vision Inspector"),
    makeItem("namespace_coding", "namespaces", "Coding Workspace"),
    makeItem("namespace_fedora_sys", "namespaces", "Fedora System"),
    makeItem("namespace_dev_ops", "namespaces", "DevOps & Git"),
    makeItem("namespace_files_rag", "namespaces", "Files & RAG"),
    makeItem("namespace_browser", "namespaces", "Browser Automation"),
    makeItem("namespace_kde_wayland", "namespaces", "KDE Wayland"),
    makeItem("namespace_web_search", "namespaces", "Web Search"),
    makeItem("namespace_google", "namespaces", "Google Workspace"),
    makeItem("namespace_github", "namespaces", "GitHub"),
    makeItem("namespace_data", "namespaces", "Data Vault"),
    makeItem("namespace_vision", "namespaces", "Vision Analysis"),
    makeItem("namespace_cloud", "namespaces", "Cloud Model Consult"),
  ];
}

function createPromptClientMock() {
  let items = buildAll27Prompts();
  const requests: Array<{ method: string; url: string; body: unknown }> = [];

  const toResponse = () => ({
    sections: items,
    groups: {
      core: items.filter((i) => i.group === "core"),
      modes: items.filter((i) => i.group === "modes"),
      workers: items.filter((i) => i.group === "workers"),
      namespaces: items.filter((i) => i.group === "namespaces"),
    },
    total: items.length,
    composed_preview: "Preview",
  });

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const parsedBody = init?.body ? JSON.parse(String(init.body)) : null;
    requests.push({ method, url, body: parsedBody });

    if (url.includes("/settings/prompts/preview") && method === "GET") {
      const u = new URL(url);
      const tier = (u.searchParams.get("tier") ?? "full") as PromptTier;
      const family = (u.searchParams.get("family") ?? "markdown") as PromptFamily;
      const codingMode = (u.searchParams.get("coding_mode") ?? "ask") as CodingMode;
      const staticCore =
        family === "xml"
          ? `<persona>\n${tier} xml core\n</persona>`
          : family === "flat"
            ? `Persona & Style:\n${tier} flat core`
            : `## Persona & Style\n${tier} md core`;
      const dynamicSuffix = `mode=${codingMode} family=${family}`;
      return jsonResponse({
        tier,
        family,
        coding_mode: codingMode,
        static_core: staticCore,
        dynamic_suffix: dynamicSuffix,
        composed_prompt: `${staticCore}\n\n${dynamicSuffix}`,
        static_core_chars: staticCore.length,
        static_core_estimated_tokens: Math.ceil(staticCore.length / 4),
      });
    }

    if (url.endsWith("/settings/prompts") && method === "GET") {
      return jsonResponse(toResponse());
    }

    if (url.endsWith("/settings/prompts") && method === "PUT") {
      const body = parsedBody as { tier: PromptTier; updates: Record<string, string> };
      items = items.map((item) => {
        if (!(item.key in body.updates)) return item;
        const val = body.updates[item.key];
        if (body.tier === "compact") {
          return {
            ...item,
            compact_content: val,
            is_overridden_compact: val !== item.default_compact,
          };
        }
        return {
          ...item,
          content: val,
          full_content: val,
          is_overridden_full: val !== item.default_full,
          is_overridden: val !== item.default_full,
          is_customized: val !== item.default_full,
        };
      });
      return jsonResponse(toResponse());
    }

    if (url.endsWith("/settings/prompts/reset") && method === "POST") {
      const body = parsedBody as { section_key: string | null; tier: PromptTier | "all" };
      items = items.map((item) => {
        if (body.section_key !== null && item.key !== body.section_key) return item;
        const next = { ...item };
        if (body.tier === "full" || body.tier === "all") {
          next.full_content = next.default_full ?? next.default_content;
          next.content = next.default_full ?? next.default_content;
          next.is_overridden_full = false;
          next.is_overridden = false;
          next.is_customized = false;
        }
        if (body.tier === "compact" || body.tier === "all") {
          next.compact_content = next.default_compact;
          next.is_overridden_compact = false;
        }
        return next;
      });
      return jsonResponse(toResponse());
    }

    return jsonResponse({}, 404);
  });

  return {
    client: new DaemonApiClient("http://127.0.0.1:8787", fetchMock),
    requests,
  };
}

describe("PromptsSettingsPage (Task 18B)", () => {
  it("renders all 4 section tiles with all 27 prompts and supports group filtering", async () => {
    const user = userEvent.setup({ delay: null });
    const { client } = createPromptClientMock();

    const { container } = render(
      <MemoryRouter>
        <PromptsSettingsPage client={client} />
      </MemoryRouter>,
    );

    expect(await screen.findByTestId("prompt-group-core")).toBeInTheDocument();
    expect(screen.getByTestId("prompt-group-modes")).toBeInTheDocument();
    expect(screen.getByTestId("prompt-group-workers")).toBeInTheDocument();
    expect(screen.getByTestId("prompt-group-namespaces")).toBeInTheDocument();
    expect(container.querySelectorAll("[data-testid^='prompt-card-']")).toHaveLength(27);
    expect(container.querySelectorAll("h1")).toHaveLength(1);
    expect(container.querySelectorAll("main")).toHaveLength(0);

    await user.click(screen.getByRole("button", { name: "Workers (8)" }));
    expect(screen.queryByTestId("prompt-group-core")).not.toBeInTheDocument();
    expect(screen.getByTestId("prompt-group-workers")).toBeInTheDocument();
    expect(container.querySelectorAll("[data-testid^='prompt-card-']")).toHaveLength(8);

    await user.click(screen.getByRole("button", { name: "All (27)" }));
    expect(container.querySelectorAll("[data-testid^='prompt-card-']")).toHaveLength(27);
  });

  it("toggles Full vs Compact tier, locks security_guardrails behind unlock guard, and shows tool_guidance hint", async () => {
    const user = userEvent.setup({ delay: null });
    const { client } = createPromptClientMock();

    render(
      <MemoryRouter>
        <PromptsSettingsPage client={client} />
      </MemoryRouter>,
    );

    const personaCard = await screen.findByTestId("prompt-card-persona");
    expect(within(personaCard).getByText("Edited")).toBeInTheDocument();

    // Switching to Compact updates badges & content
    await user.click(screen.getByRole("button", { name: /Compact \(4B–9B\)/i }));
    expect(within(personaCard).queryByText("Edited")).not.toBeInTheDocument();

    // Protected security_guardrails starts locked until checkbox is toggled
    await user.click(screen.getByRole("button", { name: "Edit Operational Security Rules" }));
    const secDialog = await screen.findByRole("dialog", { name: "Edit Operational Security Rules" });
    const secTextarea = within(secDialog).getByLabelText("Operational Security Rules");
    expect(secTextarea).toBeDisabled();
    await user.click(within(secDialog).getByLabelText(/Unlock to edit/i));
    expect(secTextarea).not.toBeDisabled();
    await user.click(within(secDialog).getByRole("button", { name: "Close drawer" }));

    // tool_guidance shows parallelism placeholder contract hint
    await user.click(screen.getByRole("button", { name: "Edit Execution & Tool Discovery" }));
    const tgDialog = await screen.findByRole("dialog", { name: "Edit Execution & Tool Discovery" });
    expect(within(tgDialog).getByText("{{tool_call_parallelism_rule}}")).toBeInTheDocument();
  });

  it("saves tier-aware updates and resets individual prompt overrides", async () => {
    const user = userEvent.setup({ delay: null });
    const { client, requests } = createPromptClientMock();

    render(
      <MemoryRouter>
        <PromptsSettingsPage client={client} />
      </MemoryRouter>,
    );

    await screen.findByTestId("prompt-card-custom_instructions");
    await user.click(screen.getByRole("button", { name: /Compact \(4B–9B\)/i }));
    await user.click(screen.getByRole("button", { name: "Edit Custom Instructions" }));

    const dialog = await screen.findByRole("dialog", { name: "Edit Custom Instructions" });
    await user.type(within(dialog).getByLabelText("Custom Instructions"), "Be ultra crisp.");
    await user.click(within(dialog).getByRole("button", { name: "Save (Compact)" }));

    await waitFor(() => {
      expect(
        requests.some(
          (r) =>
            r.method === "PUT" &&
            r.url.endsWith("/settings/prompts") &&
            JSON.stringify(r.body) ===
              JSON.stringify({ tier: "compact", updates: { custom_instructions: "Be ultra crisp." } }),
        ),
      ).toBe(true);
    });

    await user.click(within(dialog).getByRole("button", { name: "Reset to Default (Compact)" }));
    await waitFor(() => {
      expect(
        requests.some(
          (r) =>
            r.method === "POST" &&
            r.url.endsWith("/settings/prompts/reset") &&
            JSON.stringify(r.body) ===
              JSON.stringify({ section_key: "custom_instructions", tier: "compact" }),
        ),
      ).toBe(true);
    });
  });

  it("loads live composed prompt preview for selected tier, family, and coding mode", async () => {
    const user = userEvent.setup({ delay: null });
    const { client, requests } = createPromptClientMock();

    render(
      <MemoryRouter>
        <PromptsSettingsPage client={client} />
      </MemoryRouter>,
    );

    await screen.findByTestId("prompt-group-core");
    await user.click(screen.getByRole("button", { name: /Preview Composed/i }));

    const dialog = await screen.findByRole("dialog", { name: "Composed Prompt Preview" });
    expect(await within(dialog).findByText(/## Persona & Style/)).toBeInTheDocument();

    await user.selectOptions(within(dialog).getByLabelText("Tier"), "compact");
    await user.selectOptions(within(dialog).getByLabelText("Family"), "xml");
    await user.selectOptions(within(dialog).getByLabelText("Coding Mode"), "plan");

    expect(await within(dialog).findByText(/<persona>/)).toBeInTheDocument();
    expect(within(dialog).getByText(/mode=plan family=xml/)).toBeInTheDocument();
    expect(
      requests.some((r) =>
        r.url.includes("/settings/prompts/preview?tier=compact&family=xml&coding_mode=plan"),
      ),
    ).toBe(true);
  });
});
