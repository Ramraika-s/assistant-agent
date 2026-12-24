import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  ChangedFilesTray,
  FileDiffDrawer,
  TurnChangesSummary,
  TurnDurationBadge,
  type TurnDiffSummary,
  type UnreviewedFileChange,
} from "../src";

const NEW_COMPONENT_FILES = [
  "src/components/chat/TurnDurationBadge.tsx",
  "src/components/chat/TurnChangesSummary.tsx",
  "src/components/chat/ChangedFilesTray.tsx",
  "src/components/chat/FileDiffDrawer.tsx",
];

function extractClassNames(source: string): string[] {
  const found = new Set<string>();
  const staticAttr = /className\s*=\s*"([^"]+)"/g;
  let m: RegExpExecArray | null;
  while ((m = staticAttr.exec(source)) !== null) {
    for (const token of m[1].split(/\s+/)) {
      if (token && !token.includes("${")) {
        found.add(token);
      }
    }
  }
  const tplAttr = /className\s*=\s*\{`([^`]+)`\}/g;
  while ((m = tplAttr.exec(source)) !== null) {
    const cleaned = m[1].replace(/\$\{[^}]+\}/g, " ");
    for (const token of cleaned.split(/\s+/)) {
      if (token) {
        found.add(token);
      }
    }
  }
  return [...found];
}

describe("Phase 20B — Two-Part Diff UX & Elapsed Timer", () => {
  it("renders TurnDurationBadge live running and completed toggle states", async () => {
    const user = userEvent.setup();
    const onToggle = vi.fn();
    const { rerender } = render(
      <TurnDurationBadge
        isRunning={true}
        startedAtMs={Date.now() - 14_000}
        activityLabel="Writing server.js"
      />,
    );
    expect(screen.getByText(/Writing server\.js · 0m 14s/)).toBeInTheDocument();

    rerender(
      <TurnDurationBadge
        isRunning={false}
        durationMs={74_000}
        expanded={false}
        onToggle={onToggle}
      />,
    );
    const btn = screen.getByRole("button", { name: "Worked for 1m 14s" });
    expect(btn).toBeInTheDocument();
    await user.click(btn);
    expect(onToggle).toHaveBeenCalledTimes(1);
  });

  it("renders TurnChangesSummary inline bar, expands file list, and triggers Review", async () => {
    const user = userEvent.setup();
    const onReview = vi.fn();
    const summary: TurnDiffSummary = {
      id: "sum-1",
      session_id: "s1",
      message_id: "m1",
      turn_id: "t1",
      total_files: 2,
      total_additions: 14,
      total_deletions: 3,
      files: [
        {
          path: "/ws/src/a.ts",
          rel_path: "src/a.ts",
          status: "created",
          additions: 10,
          deletions: 0,
          diff_preview: "@@ -0,0 +1,10 @@\n+export const a = 1;",
        },
        {
          path: "/ws/src/b.ts",
          rel_path: "src/b.ts",
          status: "modified",
          additions: 4,
          deletions: 3,
          diff_preview: "@@ -1,3 +1,4 @@\n-old\n+new",
        },
      ],
      created_at: 1700000000,
      expires_at: 1702592000,
    };

    render(<TurnChangesSummary summary={summary} onReview={onReview} />);
    expect(screen.getByText("2 files changed")).toBeInTheDocument();
    expect(screen.getByText("+14")).toBeInTheDocument();
    expect(screen.getByText("-3")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /2 files changed/i }));
    expect(screen.getByText("a.ts")).toBeInTheDocument();
    expect(screen.getByText("b.ts")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Review" }));
    expect(onReview).toHaveBeenCalledWith(summary, summary.files[0]);
  });

  it("renders ChangedFilesTray expanded in Turbo and Request Review modes with collapse toggle", async () => {
    const user = userEvent.setup();
    const onUndoAll = vi.fn();
    const onKeepAll = vi.fn();
    const onOpenFile = vi.fn();
    const onKeepFile = vi.fn();
    const files: UnreviewedFileChange[] = [
      {
        session_id: "s1",
        path: "/ws/src/index.ts",
        canonical_path: "/ws/src/index.ts",
        rel_path: "src/index.ts",
        status: "modified",
        existed_before: true,
        sha256_before: "abc",
        additions: 7,
        deletions: 2,
        first_turn_id: "t1",
        last_turn_id: "t1",
        updated_at: 1700000000,
      },
    ];

    const { rerender } = render(
      <ChangedFilesTray
        mode="unreviewed"
        unreviewedFiles={files}
        onOpenFile={onOpenFile}
        onUndoAll={onUndoAll}
        onKeepAll={onKeepAll}
        onKeepFile={onKeepFile}
      />,
    );

    expect(screen.getByText("1 File With Changes")).toBeInTheDocument();
    expect(screen.getByText("index.ts")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Undo all" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Keep all" })).toBeInTheDocument();

    await user.click(screen.getByText("index.ts"));
    expect(onOpenFile).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Keep index.ts" }));
    expect(onKeepFile).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: "Keep all" }));
    expect(onKeepAll).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: /1 File With Changes/i }));
    expect(screen.queryByText("index.ts")).not.toBeInTheDocument();

    // Request Review staged mode labels
    rerender(
      <ChangedFilesTray
        mode="staged"
        stagedChanges={[
          {
            change_id: "c1",
            run_id: "r1",
            session_id: "s1",
            path: "/ws/src/app.py",
            rel_path: "src/app.py",
            operation: "create",
            existed_before: false,
            sha256_before: null,
            sha256_after: "xyz",
            unified_diff: "@@ -0,0 +1,2 @@\n+print(1)\n+print(2)",
            additions: 2,
            deletions: 0,
            created_at: "2026-12-24T00:00:00Z",
          },
        ]}
      />,
    );
    expect(screen.getByRole("button", { name: "Reject all" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Accept all" })).toBeInTheDocument();
  });

  it("renders FileDiffDrawer with unified diff lines, Prev/Next switching, and actions", async () => {
    const user = userEvent.setup();
    const onSelectIndex = vi.fn();
    const onKeep = vi.fn();
    const onClose = vi.fn();

    render(
      <FileDiffDrawer
        open={true}
        files={[
          { path: "/ws/a.py", rel_path: "a.py", source: "unreviewed" },
          { path: "/ws/b.py", rel_path: "b.py", source: "unreviewed" },
        ]}
        activeIndex={0}
        diff={{
          session_id: "s1",
          path: "/ws/a.py",
          rel_path: "a.py",
          source: "unreviewed",
          status: "modified",
          existed_before: true,
          content_before: "old\n",
          content_after: "new\n",
          unified_diff: "--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,1 @@\n-old\n+new",
          additions: 1,
          deletions: 1,
        }}
        onSelectIndex={onSelectIndex}
        onClose={onClose}
        onKeep={onKeep}
      />,
    );

    expect(screen.getByText("1 / 2")).toBeInTheDocument();
    expect(screen.getByText("old")).toBeInTheDocument();
    expect(screen.getByText("new")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next file" }));
    expect(onSelectIndex).toHaveBeenCalledWith(1);
    await user.click(screen.getByRole("button", { name: "Keep" }));
    expect(onKeep).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Close diff viewer" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("defines every CSS class used by Phase 20B components in agent-ui.css", () => {
    const pkgRoot = path.resolve(__dirname, "..");
    const css = fs.readFileSync(path.join(pkgRoot, "src/styles/agent-ui.css"), "utf8");
    const missing: string[] = [];
    for (const rel of NEW_COMPONENT_FILES) {
      const src = fs.readFileSync(path.join(pkgRoot, rel), "utf8");
      for (const cls of extractClassNames(src)) {
        if (!css.includes(`.${cls}`)) {
          missing.push(`${rel}: .${cls}`);
        }
      }
    }
    expect(missing).toEqual([]);
  });
});
