import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import {
  AgentsMdPill,
  deduplicateWorkspaceWarnings,
  SkillSourceBadge,
  WorkspaceWarningsBanner,
  type AgentsMdSummary,
  type SkillWarning,
} from "../src";

function extractDefinedCssClasses(cssText: string): Set<string> {
  const withoutComments = cssText.replace(/\/\*[\s\S]*?\*\//g, "");
  const classes = new Set<string>();
  const selectorRegex = /\.([a-zA-Z_][a-zA-Z0-9_-]*)/g;
  let match: RegExpExecArray | null;
  while ((match = selectorRegex.exec(withoutComments)) !== null) {
    classes.add(match[1]);
  }
  return classes;
}

function extractStaticComponentClasses(tsxText: string): Set<string> {
  const classes = new Set<string>();
  const staticAttr = /className\s*=\s*"([^"]+)"/g;
  let m: RegExpExecArray | null;
  while ((m = staticAttr.exec(tsxText)) !== null) {
    for (const tok of m[1].split(/\s+/)) {
      if (tok) classes.add(tok);
    }
  }
  const ternaryAttr = /className\s*=\s*\{([^}]+)\}/g;
  while ((m = ternaryAttr.exec(tsxText)) !== null) {
    const quoted = m[1].matchAll(/"([^"]+)"/g);
    for (const q of quoted) {
      for (const tok of q[1].split(/\s+/)) {
        if (tok && !tok.includes("${") && !tok.endsWith("-")) {
          classes.add(tok);
        }
      }
    }
    const tpl = m[1].matchAll(/`([^`]+)`/g);
    for (const t of tpl) {
      const cleaned = t[1].replace(/\$\{[^}]+\}/g, " ");
      for (const tok of cleaned.split(/\s+/)) {
        if (tok) classes.add(tok);
      }
    }
  }
  return classes;
}

describe("Task 19B — WorkspaceContextBadges & CSS parity", () => {
  it("renders AgentsMdPill for full, heading_map, skipped_untrusted, blocked_symlink, invalid_encoding, and hides when missing", () => {
    const base: AgentsMdSummary = {
      exists: true,
      path: "/home/user/repo/AGENTS.md",
      status: "loaded",
      mode: "full",
      chars: 480,
      lines: 18,
      est_tokens: 120,
      budget_compact: 6000,
      budget_full: 20000,
      headings_count: 3,
      warning: null,
    };

    const { rerender, container } = render(<AgentsMdPill agentsMd={base} />);
    const fullPill = screen.getByText("AGENTS.md · ~120 tok").parentElement;
    expect(fullPill).toHaveClass("agent-agents-md-pill", "is-loaded");
    expect(fullPill?.getAttribute("title")).toContain("loaded verbatim");
    expect(fullPill?.getAttribute("title")).toContain("18 lines");

    rerender(
      <AgentsMdPill
        agentsMd={{
          ...base,
          mode: "heading_map",
          chars: 9600,
          est_tokens: 2400,
        }}
      />,
    );
    const mapPill = screen.getByText("AGENTS.md · Map (~2.4k tok)").parentElement;
    expect(mapPill).toHaveClass("agent-agents-md-pill", "is-warn");
    expect(mapPill?.getAttribute("title")).toContain("code_read");

    rerender(
      <AgentsMdPill
        agentsMd={{
          ...base,
          exists: false,
          status: "skipped_untrusted",
          mode: null,
        }}
      />,
    );
    const untrustedPill = screen.getByText("AGENTS.md · Untrusted").parentElement;
    expect(untrustedPill).toHaveClass("agent-agents-md-pill", "is-untrusted");

    rerender(
      <AgentsMdPill
        agentsMd={{
          ...base,
          status: "blocked_symlink",
          mode: null,
          warning: { code: "agents_md_blocked_symlink", message: "Escapes workspace root" },
        }}
      />,
    );
    const blockedPill = screen.getByText("AGENTS.md · Blocked").parentElement;
    expect(blockedPill).toHaveClass("agent-agents-md-pill", "is-warn");
    expect(blockedPill?.getAttribute("title")).toBe("Escapes workspace root");

    rerender(
      <AgentsMdPill
        agentsMd={{
          ...base,
          status: "invalid_encoding",
          mode: null,
          warning: { code: "invalid_encoding", message: "Invalid UTF-8 bytes" },
        }}
      />,
    );
    expect(screen.getByText("AGENTS.md · Blocked")).toBeInTheDocument();

    rerender(
      <AgentsMdPill
        agentsMd={{
          ...base,
          exists: false,
          status: "missing",
          mode: null,
        }}
      />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders SkillSourceBadge for System vs Workspace with optional resource count and tooltip", () => {
    const { rerender } = render(
      <SkillSourceBadge source="system" resources={["references/a.md"]} />,
    );
    expect(screen.getByText("System")).toHaveClass("agent-skill-source-badge", "is-system");
    expect(screen.getByText("1 file")).toHaveAttribute("title", "references/a.md");

    rerender(
      <SkillSourceBadge
        source="workspace"
        resources={["references/guide.md", "scripts/check.sh"]}
      />,
    );
    expect(screen.getByText("Workspace")).toHaveClass("agent-skill-source-badge", "is-workspace");
    expect(screen.getByText("2 files")).toHaveAttribute(
      "title",
      "references/guide.md, scripts/check.sh",
    );
  });

  it("deduplicates workspace_untrusted warnings, dismisses by fingerprint, and reappears on new warnings", async () => {
    const user = userEvent.setup();
    const initialWarnings: SkillWarning[] = [
      { code: "workspace_untrusted", message: "AGENTS.md skipped" },
      { code: "workspace_untrusted", message: ".assistant-agent/skills skipped" },
      {
        code: "skill_name_collision",
        skill_name: "fedora-ops",
        message: "Workspace skill 'fedora-ops' was ignored because a system skill with the same name already exists.",
      },
      {
        code: "skill_name_collision",
        skill_name: "fedora-ops",
        message: "Workspace skill 'fedora-ops' was ignored because a system skill with the same name already exists.",
      },
    ];

    const deduped = deduplicateWorkspaceWarnings(initialWarnings);
    expect(deduped).toHaveLength(2);
    expect(deduped[0].code).toBe("workspace_untrusted");
    expect(deduped[1].code).toBe("skill_name_collision");

    const { rerender } = render(<WorkspaceWarningsBanner warnings={initialWarnings} />);
    expect(screen.getByRole("status", { name: "Workspace context warnings" })).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(
      screen.getByText(/Workspace is untrusted — AGENTS\.md and \.assistant-agent\/skills\//i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Dismiss workspace warnings" }));
    expect(screen.queryByRole("status", { name: "Workspace context warnings" })).toBeNull();

    // New warning fingerprint brings banner back automatically
    rerender(
      <WorkspaceWarningsBanner
        warnings={[
          ...initialWarnings,
          { code: "skill_blocked_symlink", skill_name: "evil", message: "Blocked symlink evil" },
        ]}
      />,
    );
    expect(screen.getByText("Blocked symlink evil")).toBeInTheDocument();
  });

  it("defines every CSS class used by WorkspaceContextBadges, ComposerAutocomplete, and ChatComposer", () => {
    const repoRoot = path.resolve(__dirname, "../../..");
    const cssFiles = [
      path.join(repoRoot, "packages/agent-ui/src/styles/agent-ui.css"),
      path.join(repoRoot, "packages/agent-ui/src/styles/chat-base.css"),
      path.join(repoRoot, "web/src/styles/tokens.css"),
      path.join(repoRoot, "web/src/styles/primitives.css"),
      path.join(repoRoot, "web/src/styles/shell.css"),
      path.join(repoRoot, "web/src/styles/settings.css"),
      path.join(repoRoot, "web/src/styles/chat.css"),
    ];
    const defined = new Set<string>();
    for (const file of cssFiles) {
      for (const cls of extractDefinedCssClasses(fs.readFileSync(file, "utf-8"))) {
        defined.add(cls);
      }
    }

    const audited = [
      path.join(repoRoot, "packages/agent-ui/src/components/WorkspaceContextBadges.tsx"),
      path.join(repoRoot, "packages/agent-ui/src/components/ComposerAutocomplete.tsx"),
      path.join(repoRoot, "packages/agent-ui/src/components/chat/ChatComposer.tsx"),
    ];
    const missing: Array<{ file: string; cls: string }> = [];
    for (const file of audited) {
      const used = extractStaticComponentClasses(fs.readFileSync(file, "utf-8"));
      for (const cls of used) {
        if (!defined.has(cls)) {
          missing.push({ file: path.basename(file), cls });
        }
      }
    }
    expect(missing).toEqual([]);
  });
});
