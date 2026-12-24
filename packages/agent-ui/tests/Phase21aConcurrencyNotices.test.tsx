import fs from "node:fs";
import path from "node:path";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import {
  findConcurrentWorkspaceRun,
  LocalLaneBusyBanner,
  normalizeWorkspacePath,
  SameWorkspaceWarningBanner,
  type ActiveRunResponse,
} from "../src";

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
  return [...found];
}

describe("Phase 21A — Concurrency Notices & CSS Parity", () => {
  it("renders LocalLaneBusyBanner with Open running chat and dismiss, without Stop button", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onDismiss = vi.fn();
    render(
      <LocalLaneBusyBanner
        activeSessionId="s-local-1"
        activeSessionTitle="Build API"
        onOpenRunningChat={onOpen}
        onDismiss={onDismiss}
      />,
    );
    expect(
      screen.getByText(/A local model run is already active in ‘Build API’/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Stop/i })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open running chat" }));
    expect(onOpen).toHaveBeenCalledWith("s-local-1");

    await user.click(screen.getByRole("button", { name: "Dismiss local model busy notice" }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("renders SameWorkspaceWarningBanner and supports dismiss & jump", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onDismiss = vi.fn();
    render(
      <SameWorkspaceWarningBanner
        activeSessionId="s-ws-other"
        activeSessionTitle="Refactor UI"
        onOpenChat={onOpen}
        onDismiss={onDismiss}
      />,
    );
    expect(
      screen.getByText(/Another chat \(‘Refactor UI’\) is actively working in this workspace/i),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open chat" }));
    expect(onOpen).toHaveBeenCalledWith("s-ws-other");

    await user.click(screen.getByRole("button", { name: "Dismiss same-workspace warning" }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });

  it("normalizes workspace paths and finds concurrent active runs in the same workspace", () => {
    expect(normalizeWorkspacePath("/tmp/my-app///")).toBe("/tmp/my-app");
    expect(normalizeWorkspacePath(" /tmp/my-app ")).toBe("/tmp/my-app");
    expect(normalizeWorkspacePath(null)).toBeNull();

    const runs: ActiveRunResponse[] = [
      {
        run_id: "r-self",
        session_id: "s-self",
        session_title: "Self",
        resource_pool: "cloud:nim",
        lane: "cloud",
        workspace_path: "/tmp/my-app",
        status: "running",
        started_at: "2026-12-24T00:00:00Z",
        partial_content: "",
        partial_reasoning: "",
        tool_trace: [],
      },
      {
        run_id: "r-other",
        session_id: "s-other",
        session_title: "Other",
        resource_pool: "cloud:nim",
        lane: "cloud",
        workspace_path: "/tmp/my-app/",
        status: "running",
        started_at: "2026-12-24T00:00:01Z",
        partial_content: "",
        partial_reasoning: "",
        tool_trace: [],
      },
    ];
    expect(findConcurrentWorkspaceRun(runs, "s-self", "/tmp/my-app")?.run_id).toBe("r-other");
    expect(findConcurrentWorkspaceRun(runs, "s-self", "/tmp/different")).toBeNull();
  });

  it("defines every CSS class in ConcurrencyNotices.tsx inside agent-ui.css and has zero @web/ imports", () => {
    const pkgRoot = path.resolve(__dirname, "..");
    const src = fs.readFileSync(
      path.join(pkgRoot, "src/components/chat/ConcurrencyNotices.tsx"),
      "utf8",
    );
    expect(src).not.toMatch(/@web\//);

    const css = fs.readFileSync(path.join(pkgRoot, "src/styles/agent-ui.css"), "utf8");
    const missing: string[] = [];
    for (const cls of extractClassNames(src)) {
      if (cls === "local-gpu-busy-banner") {
        // Legacy alias styled in web/src/styles/chat.css; primary class is .agent-local-busy-banner
        continue;
      }
      if (!css.includes(`.${cls}`)) {
        missing.push(cls);
      }
    }
    expect(missing).toEqual([]);
  });
});
