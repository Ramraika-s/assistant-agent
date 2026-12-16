import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { SkillsView } from "../src/components/SkillsView";
import { DaemonApiClient } from "../src/lib/api";
import type { SkillDetailResponse } from "../src/types";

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

describe("SkillsView (Task 8.2)", () => {
  it("lists, filters, creates, edits, toggles, rescans, and 2-step deletes skills with unique form ids/names", async () => {
    const user = userEvent.setup();
    let revision = 1;
    let skills: SkillDetailResponse[] = [
      {
        slug: "fedora-ops",
        name: "fedora-ops",
        description: "Fedora Linux 45 diagnostics and systemd helpers.",
        tags: ["fedora", "systemd"],
        enabled: true,
        path: "skills/fedora-ops/SKILL.md",
        references: ["references/tips.md"],
        updated_at: "2026-12-16T22:00:00Z",
        line_count: 24,
        char_count: 680,
        argument_hint: "<unit>",
        license: "",
        compatibility: "",
        parse_error: null,
        revision: 1,
        body: "# Fedora Ops\nCheck journalctl first.",
        frontmatter: { name: "fedora-ops" },
      },
    ];

    const listPayload = () => ({
      skills: skills.map(({ body: _b, frontmatter: _f, ...summary }) => summary),
      skills_dir: "skills",
      revision,
      total: skills.length,
      enabled_count: skills.filter((s) => s.enabled && s.parse_error === null).length,
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";

      if (url.endsWith("/skills") && method === "GET") {
        return jsonResponse(listPayload());
      }
      if (url.endsWith("/skills/reload") && method === "POST") {
        revision += 1;
        return jsonResponse(listPayload());
      }
      if (url.endsWith("/skills") && method === "POST") {
        const body = JSON.parse(String(init?.body)) as {
          slug: string;
          description: string;
          body: string;
          tags?: string[];
          enabled?: boolean;
          argument_hint?: string;
        };
        revision += 1;
        const created: SkillDetailResponse = {
          slug: body.slug,
          name: body.slug,
          description: body.description,
          tags: body.tags ?? [],
          enabled: body.enabled ?? true,
          path: `skills/${body.slug}/SKILL.md`,
          references: [],
          updated_at: "2026-12-16T22:05:00Z",
          line_count: 10,
          char_count: 200,
          argument_hint: body.argument_hint ?? "",
          license: "",
          compatibility: "",
          parse_error: null,
          revision,
          body: body.body,
          frontmatter: { name: body.slug },
        };
        skills = [...skills, created];
        return jsonResponse(created, 201);
      }
      if (url.endsWith("/toggle") && method === "PATCH") {
        const slug = url.split("/skills/")[1]?.replace("/toggle", "") ?? "";
        const body = JSON.parse(String(init?.body)) as { enabled: boolean };
        revision += 1;
        skills = skills.map((s) => (s.slug === slug ? { ...s, enabled: body.enabled } : s));
        return jsonResponse(skills.find((s) => s.slug === slug));
      }
      if (url.includes("/skills/") && method === "GET") {
        const slug = url.split("/skills/")[1] ?? "";
        return jsonResponse(skills.find((s) => s.slug === slug));
      }
      if (url.includes("/skills/") && method === "PUT") {
        const slug = url.split("/skills/")[1] ?? "";
        const patch = JSON.parse(String(init?.body)) as Partial<SkillDetailResponse>;
        revision += 1;
        skills = skills.map((s) => (s.slug === slug ? { ...s, ...patch } : s));
        return jsonResponse(skills.find((s) => s.slug === slug));
      }
      if (url.includes("/skills/") && method === "DELETE") {
        const slug = url.split("/skills/")[1] ?? "";
        revision += 1;
        skills = skills.filter((s) => s.slug !== slug);
        return jsonResponse({ deleted: true, slug });
      }
      return jsonResponse({}, 404);
    });

    const client = new DaemonApiClient("http://127.0.0.1:8787", fetchMock, "skills-test-tok");
    const { container } = render(<SkillsView client={client} />);

    // Initial list renders starter skill
    expect(await screen.findByText("/fedora-ops")).toBeInTheDocument();
    expect(screen.getByText("Total Skills: 1")).toBeInTheDocument();
    expect(screen.getByText("Revision: 1")).toBeInTheDocument();
    assertUniqueFormIdsAndNames(container);

    // Rescan Folder bumps revision
    await user.click(screen.getByRole("button", { name: "Rescan Folder" }));
    expect(await screen.findByText(/Rescanned skills\//i)).toBeInTheDocument();
    expect(screen.getByText("Revision: 2")).toBeInTheDocument();

    // Create a new skill using Load Starter Template
    await user.click(screen.getByRole("button", { name: "+ New Skill" }));
    assertUniqueFormIdsAndNames(container);
    await user.type(screen.getByLabelText("Slug (kebab-case)"), "supabase-ops");
    await user.type(
      screen.getByLabelText("Description (shown in Available Skills index)"),
      "Supabase Postgres RLS helper.",
    );
    await user.type(screen.getByLabelText("Tags (comma-separated)"), "postgres, rls");
    await user.click(screen.getByRole("button", { name: "Load Starter Template" }));
    await user.click(screen.getByRole("button", { name: "Create Skill" }));
    expect(await screen.findByText("/supabase-ops")).toBeInTheDocument();
    expect(screen.getByText("Total Skills: 2")).toBeInTheDocument();

    // Edit existing skill
    const editButtons = screen.getAllByRole("button", { name: "Edit" });
    await user.click(editButtons[1]);
    expect(await screen.findByText("Edit Skill /supabase-ops")).toBeInTheDocument();
    const descInput = screen.getByLabelText("Description (shown in Available Skills index)");
    await user.clear(descInput);
    await user.type(descInput, "Updated Supabase workflow.");
    await user.click(screen.getByRole("button", { name: "Save Skill Changes" }));
    expect(await screen.findByText("Updated Supabase workflow.")).toBeInTheDocument();

    // Toggle disabled + filter by Disabled
    const toggleBox = screen.getByLabelText("On", { selector: "#skill-toggle-supabase-ops" });
    await user.click(toggleBox);
    expect(await screen.findByText("Skill /supabase-ops disabled.")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter skills by status"), "disabled");
    expect(screen.queryByText("/fedora-ops")).not.toBeInTheDocument();
    expect(screen.getByText("/supabase-ops")).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Filter skills by status"), "all");
    await user.type(screen.getByLabelText("Search skills"), "supabase");
    expect(screen.queryByText("/fedora-ops")).not.toBeInTheDocument();
    expect(screen.getByText("/supabase-ops")).toBeInTheDocument();

    // 2-step Delete -> Confirm
    await user.click(screen.getByRole("button", { name: "Delete" }));
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(screen.queryByText("/supabase-ops")).not.toBeInTheDocument();
    });
  });
});
