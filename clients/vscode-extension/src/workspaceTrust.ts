import * as fs from "node:fs";
import * as path from "node:path";
import * as vscode from "vscode";

export const NO_WORKSPACE_KEY = "__no_workspace__";
export const WORKSPACE_SESSION_STATE_KEY = "assistantAgent.lastSessionByWorkspace";

export interface MementoLike {
  get<T>(key: string): T | undefined;
  update(key: string, value: unknown): Thenable<void>;
}

export interface GitHeadLike {
  name?: string;
  commit?: string;
}

export interface GitRepositoryLike {
  rootUri: { fsPath: string };
  state?: { HEAD?: GitHeadLike };
  inputBox: { value: string };
  ui?: { selected?: boolean };
}

export interface GitApiLike {
  repositories: GitRepositoryLike[];
}

export function normalizeWorkspaceKey(folderPath: string | null | undefined): string {
  const trimmed = folderPath?.trim();
  if (!trimmed) {
    return NO_WORKSPACE_KEY;
  }
  const resolved = path.resolve(trimmed);
  return resolved.length > 1 ? resolved.replace(/[\\/]+$/, "") : resolved;
}

export function isDirectoryCoveredByAllowlist(
  folderPath: string,
  allowedDirectories: readonly string[],
): boolean {
  const target = normalizeWorkspaceKey(folderPath);
  if (target === NO_WORKSPACE_KEY) {
    return false;
  }
  for (const rawEntry of allowedDirectories) {
    const entry = normalizeWorkspaceKey(rawEntry);
    if (entry === NO_WORKSPACE_KEY) {
      continue;
    }
    if (target === entry) {
      return true;
    }
    const rel = path.relative(entry, target);
    if (rel && !rel.startsWith("..") && !path.isAbsolute(rel)) {
      return true;
    }
  }
  return false;
}

export function getWorkspaceSessionId(
  state: MementoLike,
  workspaceFolder: string | null | undefined,
): string | null {
  const map = state.get<Record<string, string>>(WORKSPACE_SESSION_STATE_KEY);
  if (!map || typeof map !== "object") {
    return null;
  }
  const key = normalizeWorkspaceKey(workspaceFolder);
  const val = map[key];
  return typeof val === "string" && val.trim() ? val.trim() : null;
}

export async function setWorkspaceSessionId(
  state: MementoLike,
  workspaceFolder: string | null | undefined,
  sessionId: string | null,
): Promise<void> {
  const existing = state.get<Record<string, string>>(WORKSPACE_SESSION_STATE_KEY);
  const next: Record<string, string> =
    existing && typeof existing === "object" ? { ...existing } : {};
  const key = normalizeWorkspaceKey(workspaceFolder);
  if (sessionId && sessionId.trim()) {
    next[key] = sessionId.trim();
  } else {
    delete next[key];
  }
  await state.update(WORKSPACE_SESSION_STATE_KEY, next);
}

export function findDeepestContainingRepo<T extends { rootUri: { fsPath: string } }>(
  targetPath: string,
  repositories: readonly T[],
): T | null {
  const normalizedTarget = normalizeWorkspaceKey(targetPath);
  if (normalizedTarget === NO_WORKSPACE_KEY) {
    return null;
  }
  let best: T | null = null;
  let bestLen = -1;
  for (const repo of repositories) {
    const repoRoot = normalizeWorkspaceKey(repo.rootUri.fsPath);
    if (repoRoot === NO_WORKSPACE_KEY) {
      continue;
    }
    const rel = path.relative(repoRoot, normalizedTarget);
    const contains =
      normalizedTarget === repoRoot ||
      (Boolean(rel) && !rel.startsWith("..") && !path.isAbsolute(rel));
    if (contains && repoRoot.length > bestLen) {
      best = repo;
      bestLen = repoRoot.length;
    }
  }
  return best;
}

export function getGitApi(): GitApiLike | null {
  try {
    const ext = vscode.extensions.getExtension<{ getAPI(version: number): GitApiLike }>(
      "vscode.git",
    );
    if (!ext || !ext.isActive) {
      return null;
    }
    return ext.exports?.getAPI?.(1) ?? null;
  } catch {
    return null;
  }
}

export function resolveGitBranchFromFs(folderPath: string): string | null {
  try {
    let dir = path.resolve(folderPath);
    for (let i = 0; i < 8; i += 1) {
      const dotGit = path.join(dir, ".git");
      if (fs.existsSync(dotGit)) {
        const stat = fs.statSync(dotGit);
        let gitDir = dotGit;
        if (stat.isFile()) {
          const content = fs.readFileSync(dotGit, "utf8").trim();
          const match = /^gitdir:\s*(.+)$/m.exec(content);
          if (!match) {
            return null;
          }
          gitDir = path.resolve(dir, match[1].trim());
        }
        const headPath = path.join(gitDir, "HEAD");
        if (!fs.existsSync(headPath)) {
          return null;
        }
        const head = fs.readFileSync(headPath, "utf8").trim();
        const refMatch = /^ref:\s*refs\/heads\/(.+)$/.exec(head);
        if (refMatch) {
          return refMatch[1].trim();
        }
        if (/^[0-9a-f]{7,40}$/i.test(head)) {
          return head.slice(0, 7);
        }
        return null;
      }
      const parent = path.dirname(dir);
      if (parent === dir) {
        break;
      }
      dir = parent;
    }
  } catch {
    return null;
  }
  return null;
}

export function resolveGitBranch(
  folderPath: string | null | undefined,
  gitApi?: GitApiLike | null,
): string | null {
  if (!folderPath) {
    return null;
  }
  const api = gitApi === undefined ? getGitApi() : gitApi;
  if (api && api.repositories.length > 0) {
    const repo = findDeepestContainingRepo(folderPath, api.repositories);
    const head = repo?.state?.HEAD;
    if (head?.name) {
      return head.name;
    }
    if (head?.commit) {
      return head.commit.slice(0, 7);
    }
  }
  return resolveGitBranchFromFs(folderPath);
}

export class WorkspaceTrustController implements vscode.Disposable {
  private readonly disposables: vscode.Disposable[] = [];
  private readonly onDidChangeEmitter = new vscode.EventEmitter<boolean>();
  readonly onDidChange = this.onDidChangeEmitter.event;

  constructor() {
    if (typeof vscode.workspace.onDidGrantWorkspaceTrust === "function") {
      this.disposables.push(
        vscode.workspace.onDidGrantWorkspaceTrust(() => {
          this.onDidChangeEmitter.fire(true);
        }),
      );
    }
  }

  get isTrusted(): boolean {
    return vscode.workspace.isTrusted !== false;
  }

  dispose(): void {
    this.onDidChangeEmitter.dispose();
    for (const d of this.disposables) {
      d.dispose();
    }
    this.disposables.length = 0;
  }
}
