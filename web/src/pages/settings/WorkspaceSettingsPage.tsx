import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { SettingsBanner } from "../../components/settings/SettingsBanner";
import { SettingsGroup } from "../../components/settings/SettingsGroup";
import { SettingsLayout } from "../../components/settings/SettingsLayout";
import { SettingsRow } from "../../components/settings/SettingsRow";
import { DaemonApiClient } from "../../lib/api";
import type {
  CodingCommandHistoryItem,
  CodingDoctorResponse,
  CodingMode,
  CodingPolicyResponse,
  ModelProfileSummary,
  PermissionMode,
} from "../../types";

const PROTECTED_CONFIRM_PHRASE = "CONFIRM PROTECTED";

export interface WorkspaceSettingsPageProps {
  client: DaemonApiClient;
  models?: ModelProfileSummary[];
  onCodingPolicyChanged?: (next: CodingPolicyResponse) => void;
  onOpenModels?: () => void;
}

type ProtectedModalAction =
  | { kind: "add_path"; initialPath: string }
  | { kind: "edit_path"; index: number; oldPath: string; initialPath: string }
  | { kind: "remove_path"; index: number; oldPath: string }
  | { kind: "disable_git_hooks" };

function shortenDir(fullPath: string): string {
  const parts = fullPath.split("/").filter(Boolean);
  if (parts.length <= 2) {
    return fullPath;
  }
  return parts[parts.length - 1] || fullPath;
}

export function WorkspaceSettingsPage({
  client,
  onCodingPolicyChanged,
  onOpenModels,
}: WorkspaceSettingsPageProps) {
  const [policy, setPolicy] = useState<CodingPolicyResponse | null>(null);
  const [history, setHistory] = useState<CodingCommandHistoryItem[]>([]);
  const [doctor, setDoctor] = useState<CodingDoctorResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [activeWorkspaceDraft, setActiveWorkspaceDraft] = useState("");
  const [allowedDirDraft, setAllowedDirDraft] = useState("");
  const [protectedDirDraft, setProtectedDirDraft] = useState("");
  const [allowedCmdDraft, setAllowedCmdDraft] = useState("");
  const [blockedCmdDraft, setBlockedCmdDraft] = useState("");

  // Inspect Protected Paths modal toggle
  const [blocklistModalOpen, setBlocklistModalOpen] = useState(false);

  // Protected path / git-hooks confirm modal state
  const [protectedModal, setProtectedModal] = useState<ProtectedModalAction | null>(null);
  const [protectedModalPathDraft, setProtectedModalPathDraft] = useState("");
  const [protectedModalAck, setProtectedModalAck] = useState(false);
  const [protectedModalPhrase, setProtectedModalPhrase] = useState("");

  const onCodingPolicyChangedRef = useRef(onCodingPolicyChanged);
  onCodingPolicyChangedRef.current = onCodingPolicyChanged;

  const syncPolicy = useCallback((next: CodingPolicyResponse) => {
    setPolicy(next);
    setActiveWorkspaceDraft(next.active_workspace ?? "");
    onCodingPolicyChangedRef.current?.(next);
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [polRes, histRes, docRes] = await Promise.all([
        client.getCodingPolicy(),
        client.getCodingHistory(100),
        client.getCodingDoctor().catch(() => null),
      ]);
      syncPolicy(polRes);
      setHistory(histRes.entries);
      if (docRes) {
        setDoctor(docRes);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, syncPolicy]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const runAction = async (key: string, fn: () => Promise<void>) => {
    setBusyAction(key);
    setNotice(null);
    setErrorMsg(null);
    try {
      await fn();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  };

  const openProtectedModal = (action: ProtectedModalAction) => {
    setProtectedModal(action);
    setProtectedModalAck(false);
    setProtectedModalPhrase("");
    if (action.kind === "add_path" || action.kind === "edit_path") {
      setProtectedModalPathDraft(action.initialPath);
    } else {
      setProtectedModalPathDraft("");
    }
  };

  const closeProtectedModal = () => {
    setProtectedModal(null);
    setProtectedModalAck(false);
    setProtectedModalPhrase("");
    setProtectedModalPathDraft("");
  };

  const handleSaveActiveWorkspace = async (value: string | null) => {
    await runAction("active_workspace", async () => {
      const next = await client.updateCodingPolicy({ active_workspace: value });
      syncPolicy(next);
      setNotice(
        next.active_workspace
          ? `Active workspace set to ${next.active_workspace}.`
          : "Active workspace cleared.",
      );
    });
  };

  const handleDefaultCodingModeChange = (mode: CodingMode) =>
    runAction("default_coding_mode", async () => {
      const next = await client.updateCodingPolicy({ default_coding_mode: mode });
      syncPolicy(next);
      setNotice(`Default coding mode set to ${mode}.`);
    });

  const handleDefaultPermissionModeChange = (mode: PermissionMode) =>
    runAction("default_permission_mode", async () => {
      const next = await client.updateCodingPolicy({ default_permission_mode: mode });
      syncPolicy(next);
      const label =
        mode === "turbo" ? "Turbo" : mode === "auto" ? "Auto" : "Request Review";
      setNotice(`Default permission mode set to ${label}.`);
    });

  const handleToggleDefaultAutoApplyEdits = (checked: boolean) =>
    runAction("default_auto_apply_edits", async () => {
      const next = await client.updateCodingPolicy({ default_auto_apply_edits: checked });
      syncPolicy(next);
      setNotice(
        checked
          ? "Default auto-apply file edits enabled."
          : "Default auto-apply file edits disabled.",
      );
    });

  const handleToggleSandbox = (checked: boolean) =>
    runAction("sandbox_enabled", async () => {
      const next = await client.updateCodingPolicy({ sandbox_enabled: checked });
      syncPolicy(next);
      setNotice(checked ? "bwrap sandbox enabled." : "bwrap sandbox disabled.");
    });

  const handleToggleSandboxNetwork = (checked: boolean) =>
    runAction("sandbox_network_enabled", async () => {
      const next = await client.updateCodingPolicy({ sandbox_network_enabled: checked });
      syncPolicy(next);
      setNotice(
        checked ? "Sandbox network access enabled." : "Sandbox network access disabled.",
      );
    });

  const handleToggleGitHooks = (checked: boolean) => {
    if (!checked && policy?.block_git_hooks_write) {
      openProtectedModal({ kind: "disable_git_hooks" });
      return;
    }
    void runAction("block_git_hooks_write", async () => {
      const next = await client.updateProtectedCodingPolicy({
        confirm_protected_override: true,
        confirmation_text: "Re-enable .git/hooks write protection",
        block_git_hooks_write: true,
      });
      syncPolicy(next);
      setNotice(".git/hooks write protection enabled.");
    });
  };

  const handleClearCache = () =>
    runAction("clear_cache", async () => {
      const res = await client.clearCodingSandboxCache();
      setNotice(`Cleared ${res.removed_entries} sandbox cache entry(s).`);
    });

  const handleAddAllowedDir = async (event: FormEvent) => {
    event.preventDefault();
    const cleaned = allowedDirDraft.trim();
    if (!cleaned || !policy) {
      return;
    }
    if (policy.allowed_directories.includes(cleaned)) {
      setAllowedDirDraft("");
      return;
    }
    await runAction("add_allowed_dir", async () => {
      const next = await client.updateCodingPolicy({
        allowed_directories: [...policy.allowed_directories, cleaned],
      });
      syncPolicy(next);
      setAllowedDirDraft("");
      setNotice(`Added ${cleaned} to allowed workspace roots.`);
    });
  };

  const handleRemoveAllowedDir = (dir: string) => {
    if (!policy) {
      return;
    }
    void runAction(`rm_allowed_dir:${dir}`, async () => {
      const next = await client.updateCodingPolicy({
        allowed_directories: policy.allowed_directories.filter((d) => d !== dir),
      });
      syncPolicy(next);
      setNotice(`Removed ${dir} from allowed workspace roots.`);
    });
  };

  const handleRequestAddProtectedDir = (event: FormEvent) => {
    event.preventDefault();
    const cleaned = protectedDirDraft.trim();
    if (!cleaned) {
      return;
    }
    openProtectedModal({ kind: "add_path", initialPath: cleaned });
  };

  const handleConfirmProtectedModal = async (event: FormEvent) => {
    event.preventDefault();
    if (!policy || !protectedModal) {
      return;
    }
    if (!protectedModalAck || protectedModalPhrase.trim() !== PROTECTED_CONFIRM_PHRASE) {
      return;
    }

    await runAction("protected_modal_submit", async () => {
      if (protectedModal.kind === "disable_git_hooks") {
        const next = await client.updateProtectedCodingPolicy({
          confirm_protected_override: true,
          confirmation_text: protectedModalPhrase.trim(),
          block_git_hooks_write: false,
        });
        syncPolicy(next);
        closeProtectedModal();
        setNotice("Disabled .git/hooks write protection.");
        return;
      }

      const currentList = [...policy.protected_directories];
      if (protectedModal.kind === "add_path") {
        const val = protectedModalPathDraft.trim();
        if (!val) {
          throw new Error("Protected path must not be empty.");
        }
        if (!currentList.includes(val)) {
          currentList.push(val);
        }
        const next = await client.updateProtectedCodingPolicy({
          confirm_protected_override: true,
          confirmation_text: protectedModalPhrase.trim(),
          protected_directories: currentList,
        });
        syncPolicy(next);
        setProtectedDirDraft("");
        closeProtectedModal();
        setNotice(`Added ${val} to protected directories.`);
      } else if (protectedModal.kind === "edit_path") {
        const val = protectedModalPathDraft.trim();
        if (!val) {
          throw new Error("Protected path must not be empty.");
        }
        currentList[protectedModal.index] = val;
        const next = await client.updateProtectedCodingPolicy({
          confirm_protected_override: true,
          confirmation_text: protectedModalPhrase.trim(),
          protected_directories: currentList,
        });
        syncPolicy(next);
        closeProtectedModal();
        setNotice(`Updated protected path to ${val}.`);
      } else if (protectedModal.kind === "remove_path") {
        const nextList = currentList.filter((_, idx) => idx !== protectedModal.index);
        const next = await client.updateProtectedCodingPolicy({
          confirm_protected_override: true,
          confirmation_text: protectedModalPhrase.trim(),
          protected_directories: nextList,
        });
        syncPolicy(next);
        closeProtectedModal();
        setNotice(`Removed ${protectedModal.oldPath} from protected directories.`);
      }
    });
  };

  const handleAddAllowedCmd = async (event: FormEvent) => {
    event.preventDefault();
    const cleaned = allowedCmdDraft.trim();
    if (!cleaned || !policy) {
      return;
    }
    await runAction("add_allowed_cmd", async () => {
      const next = await client.updateCodingPolicy({
        allowed_commands: policy.allowed_commands.includes(cleaned)
          ? policy.allowed_commands
          : [...policy.allowed_commands, cleaned],
        blocked_commands: policy.blocked_commands.filter((c) => c !== cleaned),
      });
      syncPolicy(next);
      setAllowedCmdDraft("");
      setNotice(`Added "${cleaned}" to allowed commands.`);
    });
  };

  const handleRemoveAllowedCmd = (cmd: string) => {
    if (!policy) {
      return;
    }
    void runAction(`rm_allowed_cmd:${cmd}`, async () => {
      const next = await client.updateCodingPolicy({
        allowed_commands: policy.allowed_commands.filter((c) => c !== cmd),
      });
      syncPolicy(next);
    });
  };

  const handleAddBlockedCmd = async (event: FormEvent) => {
    event.preventDefault();
    const cleaned = blockedCmdDraft.trim();
    if (!cleaned || !policy) {
      return;
    }
    await runAction("add_blocked_cmd", async () => {
      const next = await client.updateCodingPolicy({
        blocked_commands: policy.blocked_commands.includes(cleaned)
          ? policy.blocked_commands
          : [...policy.blocked_commands, cleaned],
        allowed_commands: policy.allowed_commands.filter((c) => c !== cleaned),
      });
      syncPolicy(next);
      setBlockedCmdDraft("");
      setNotice(`Added "${cleaned}" to blocked commands.`);
    });
  };

  const handleRemoveBlockedCmd = (cmd: string) => {
    if (!policy) {
      return;
    }
    void runAction(`rm_blocked_cmd:${cmd}`, async () => {
      const next = await client.updateCodingPolicy({
        blocked_commands: policy.blocked_commands.filter((c) => c !== cmd),
      });
      syncPolicy(next);
    });
  };

  const handleAllowFromHistory = (cmd: string) => {
    if (!policy) {
      return;
    }
    void runAction(`hist_allow:${cmd}`, async () => {
      const next = await client.updateCodingPolicy({
        allowed_commands: policy.allowed_commands.includes(cmd)
          ? policy.allowed_commands
          : [...policy.allowed_commands, cmd],
        blocked_commands: policy.blocked_commands.filter((c) => c !== cmd),
      });
      syncPolicy(next);
      setNotice(`Allowed "${cmd}".`);
    });
  };

  const handleBlockFromHistory = (cmd: string) => {
    if (!policy) {
      return;
    }
    void runAction(`hist_block:${cmd}`, async () => {
      const next = await client.updateCodingPolicy({
        blocked_commands: policy.blocked_commands.includes(cmd)
          ? policy.blocked_commands
          : [...policy.blocked_commands, cmd],
        allowed_commands: policy.allowed_commands.filter((c) => c !== cmd),
      });
      syncPolicy(next);
      setNotice(`Blocked "${cmd}".`);
    });
  };

  const handleClearHistory = () =>
    runAction("clear_history", async () => {
      const res = await client.clearCodingHistory();
      setHistory([]);
      setNotice(`Cleared ${res.deleted} command history entry(s).`);
    });

  const handleRunDoctor = () =>
    runAction("coding_doctor", async () => {
      const res = await client.getCodingDoctor();
      setDoctor(res);
      setNotice(
        res.ok
          ? "CodingDoctor reported all core checks ready."
          : "CodingDoctor reported one or more missing or unready checks.",
      );
    });

  const isBusy = Boolean(busyAction);
  const canConfirmProtected =
    protectedModalAck && protectedModalPhrase.trim() === PROTECTED_CONFIRM_PHRASE;

  const coreDoctorChecks = useMemo(() => {
    if (!doctor) {
      return [];
    }
    return [
      {
        key: "bwrap",
        label: "bubblewrap (bwrap)",
        ok: doctor.bwrap.ok,
        detail: doctor.bwrap.version || doctor.bwrap.error || doctor.bwrap.path || "",
      },
      {
        key: "rustc",
        label: "rustc",
        ok: doctor.rustc.ok,
        detail: doctor.rustc.version || doctor.rustc.error || "",
      },
      {
        key: "cargo",
        label: "cargo",
        ok: doctor.cargo.ok,
        detail: doctor.cargo.version || doctor.cargo.error || "",
      },
      {
        key: "assistant_code",
        label: "assistant-code MCP",
        ok: doctor.assistant_code.ok,
        detail: doctor.assistant_code.status,
      },
      {
        key: "inotify",
        label: "inotify max_user_watches",
        ok: doctor.inotify_max_user_watches.ok,
        detail:
          doctor.inotify_max_user_watches.value !== null
            ? String(doctor.inotify_max_user_watches.value)
            : doctor.inotify_max_user_watches.error || "unknown",
      },
      {
        key: "ipc_dir",
        label: "runtime/ipc (0700)",
        ok: doctor.runtime_ipc_dir.ok,
        detail: doctor.runtime_ipc_dir.mode || "missing",
      },
      {
        key: "ipc_socket",
        label: "IPC socket (0600)",
        ok: doctor.ipc_socket.ok,
        detail: doctor.ipc_socket.ok
          ? doctor.ipc_socket.mode || "connected"
          : doctor.ipc_socket.error || doctor.ipc_socket.mode || "missing",
      },
      {
        key: "sandbox_cache",
        label: "runtime/sandbox-cache",
        ok: doctor.runtime_sandbox_cache_dir.ok,
        detail: doctor.runtime_sandbox_cache_dir.exists
          ? doctor.runtime_sandbox_cache_dir.mode || "present"
          : "missing",
      },
      {
        key: "coding_mcp",
        label: "coding MCP Runtime",
        ok: Boolean(doctor.coding_mcp?.connected),
        detail: doctor.coding_mcp
          ? doctor.coding_mcp.connected
            ? `connected (${doctor.coding_mcp.tool_count} tools)`
            : doctor.coding_mcp.last_error || "disconnected"
          : "unknown",
      },
    ];
  }, [doctor]);

  const ideDoctorChecks = useMemo(() => {
    if (!doctor) {
      return [];
    }
    const items: Array<{ key: string; label: string; ok: boolean; detail: string }> = [];
    if (doctor.vscodium_binary) {
      items.push({
        key: "vscodium_binary",
        label: "VSCodium Binary",
        ok: doctor.vscodium_binary.ok,
        detail: doctor.vscodium_binary.status || doctor.vscodium_binary.path,
      });
    }
    if (doctor.ide_launcher) {
      items.push({
        key: "ide_launcher",
        label: "IDE Launcher",
        ok: doctor.ide_launcher.ok,
        detail: doctor.ide_launcher.status || doctor.ide_launcher.path,
      });
    }
    if (doctor.ide_proposed_api) {
      items.push({
        key: "ide_proposed_api",
        label: "IDE Proposed API",
        ok: doctor.ide_proposed_api.ok,
        detail: doctor.ide_proposed_api.status || doctor.ide_proposed_api.path,
      });
    }
    if (doctor.ide_extension) {
      items.push({
        key: "ide_extension",
        label: "IDE Agent Extension",
        ok: doctor.ide_extension.ok,
        detail:
          doctor.ide_extension.matches && doctor.ide_extension.matches.length > 0
            ? doctor.ide_extension.matches.join(", ")
            : doctor.ide_extension.status || doctor.ide_extension.path,
      });
    }
    return items;
  }, [doctor]);

  return (
    <SettingsLayout
      title="Workspace & Sandbox"
      subtitle="Configure active workspace boundaries, bwrap isolation rules, command governance, and Coding Doctor."
      actions={
        <button
          type="button"
          className="btn-ghost"
          onClick={() => void loadAll()}
          disabled={loading || isBusy}
        >
          {loading ? "Refreshing..." : "Refresh"}
        </button>
      }
    >
      {notice && <SettingsBanner tone="ok">{notice}</SettingsBanner>}
      {errorMsg && <SettingsBanner tone="err">{errorMsg}</SettingsBanner>}

      {/* 1. Active Workspace & Allowed Directories */}
      <SettingsGroup
        title="Active Workspace & Allowed Directories"
        description="IDE windows auto-bind per-session; Web and Telegram chats stay flexible unless pinned to an active workspace below."
        ariaLabel="Active Workspace and Allowed Directories"
      >
        <form
          className="settings-inline-form"
          onSubmit={(e) => {
            e.preventDefault();
            const trimmed = activeWorkspaceDraft.trim();
            void handleSaveActiveWorkspace(trimmed ? trimmed : null);
          }}
        >
          <label className="sr-only" htmlFor="ws-active-workspace-input">
            Active Workspace Path
          </label>
          <input
            id="ws-active-workspace-input"
            name="ws_active_workspace"
            type="text"
            className="text-input settings-grow"
            placeholder="/home/user/Projects/my-app"
            value={activeWorkspaceDraft}
            onChange={(e) => setActiveWorkspaceDraft(e.target.value)}
            disabled={isBusy || !policy}
          />
          <button type="submit" className="btn-primary btn-xs" disabled={isBusy || !policy}>
            Set Workspace
          </button>
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={isBusy || !policy || policy.active_workspace === null}
            onClick={() => void handleSaveActiveWorkspace(null)}
          >
            Clear
          </button>
        </form>

        {policy && policy.allowed_directories.length > 0 && (
          <div className="settings-chip-row" aria-label="Quick pick workspace roots">
            <span className="muted-note">Quick pick:</span>
            {policy.allowed_directories.map((dir) => (
              <button
                key={dir}
                type="button"
                className={`pill workspace-pick-chip ${
                  policy.active_workspace === dir ? "pill-ok" : "pill-neutral"
                }`}
                disabled={isBusy}
                onClick={() => void handleSaveActiveWorkspace(dir)}
                title={dir}
              >
                {shortenDir(dir)}
              </button>
            ))}
          </div>
        )}

        <div className="settings-rows-list">
          <SettingsRow
            label="Default Permission Mode"
            htmlFor="ws-default-permission-mode"
            description="Controls how new coding sessions handle write and command approvals."
          >
            <select
              id="ws-default-permission-mode"
              name="ws_default_permission_mode"
              className="select-input"
              value={policy?.default_permission_mode ?? "request_review"}
              disabled={isBusy || !policy}
              onChange={(e) =>
                void handleDefaultPermissionModeChange(e.target.value as PermissionMode)
              }
            >
              <option value="request_review">Request Review</option>
              <option value="auto">Auto</option>
              <option value="turbo">Turbo</option>
            </select>
          </SettingsRow>

          <SettingsRow
            label="Default Auto-Apply File Edits"
            htmlFor="ws-default-auto-apply-edits"
            description="Automatically apply staged file edits inside the bound workspace without extra confirmation."
          >
            <input
              id="ws-default-auto-apply-edits"
              name="ws_default_auto_apply_edits"
              type="checkbox"
              className="settings-switch-input"
              checked={policy?.default_auto_apply_edits ?? false}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleDefaultAutoApplyEdits(e.target.checked)}
            />
          </SettingsRow>

          <SettingsRow
            label="Default Coding Mode"
            htmlFor="ws-default-coding-mode"
            description="Plan is read-only, Ask confirms writes & commands, Code auto-writes inside workspace."
          >
            <select
              id="ws-default-coding-mode"
              name="ws_default_coding_mode"
              className="select-input"
              value={policy?.default_coding_mode ?? "ask"}
              disabled={isBusy || !policy}
              onChange={(e) => void handleDefaultCodingModeChange(e.target.value as CodingMode)}
            >
              <option value="plan">Plan (Read-Only)</option>
              <option value="ask">Ask (Approve Writes &amp; Commands)</option>
              <option value="code">Code (Auto-Write Inside Workspace)</option>
            </select>
          </SettingsRow>
        </div>

        <div className="settings-sub-divider" />

        <div className="settings-group-heading">
          <h3 className="workspace-subhead">Allowed Workspace Roots</h3>
        </div>
        <form className="settings-inline-form" onSubmit={(e) => void handleAddAllowedDir(e)}>
          <label className="sr-only" htmlFor="ws-add-allowed-dir">
            Add allowed directory
          </label>
          <input
            id="ws-add-allowed-dir"
            name="ws_add_allowed_dir"
            type="text"
            className="text-input settings-grow"
            placeholder="/home/user/Projects"
            value={allowedDirDraft}
            onChange={(e) => setAllowedDirDraft(e.target.value)}
            disabled={isBusy || !policy}
          />
          <button
            type="submit"
            className="btn-primary btn-xs"
            disabled={isBusy || !allowedDirDraft.trim()}
          >
            Add
          </button>
        </form>
        <ul className="settings-rule-list">
          {(policy?.allowed_directories ?? []).map((dir) => (
            <li key={dir} className="settings-rule-row">
              <div className="settings-rule-label">
                <code className="tool-name">{dir}</code>
              </div>
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={isBusy}
                aria-label={`Remove allowed directory ${dir}`}
                onClick={() => handleRemoveAllowedDir(dir)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      </SettingsGroup>

      {/* 2. Sandbox & Isolation (bwrap) */}
      <SettingsGroup
        title="Sandbox & Isolation (bwrap)"
        description={
          <>
            Rootless <code>bubblewrap</code> containment for coding commands and git hook
            protection.
          </>
        }
        ariaLabel="Sandbox and Isolation Controls"
        actions={
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={isBusy || !policy}
            onClick={() => void handleClearCache()}
          >
            {busyAction === "clear_cache" ? "Clearing..." : "Clear Sandbox Cache"}
          </button>
        }
      >
        <div className="settings-rows-list">
          <SettingsRow
            label="bwrap Sandbox"
            htmlFor="ws-sandbox-enabled"
            description="Run coding commands inside an isolated rootless bubblewrap namespace."
          >
            <input
              id="ws-sandbox-enabled"
              name="ws_sandbox_enabled"
              type="checkbox"
              className="settings-switch-input"
              checked={policy?.sandbox_enabled ?? true}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleSandbox(e.target.checked)}
            />
          </SettingsRow>

          <SettingsRow
            label="Sandbox Network Access"
            htmlFor="ws-sandbox-network-enabled"
            description="Allow package installs and git fetch inside sandboxed commands."
          >
            <input
              id="ws-sandbox-network-enabled"
              name="ws_sandbox_network_enabled"
              type="checkbox"
              className="settings-switch-input"
              checked={policy?.sandbox_network_enabled ?? true}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleSandboxNetwork(e.target.checked)}
            />
          </SettingsRow>

          <SettingsRow
            label=".git/hooks Write Protection"
            htmlFor="ws-block-git-hooks"
            description="Mount repository hooks read-only inside the sandbox to prevent persistent tampering."
          >
            <input
              id="ws-block-git-hooks"
              name="ws_block_git_hooks"
              type="checkbox"
              className="settings-switch-input"
              checked={policy?.block_git_hooks_write ?? true}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleGitHooks(e.target.checked)}
            />
          </SettingsRow>
        </div>
      </SettingsGroup>

      {/* 3. Command Governance */}
      <SettingsGroup
        title="Command Governance"
        description="Manage Always Allowed and Blocked command rules, inspect protected paths, and review recent runs."
        ariaLabel="Command Governance"
        actions={
          <button
            type="button"
            className="btn-ghost btn-xs"
            onClick={() => setBlocklistModalOpen(true)}
            disabled={!policy}
          >
            Protected Paths Blocklist ({policy?.protected_directories.length ?? 0})
          </button>
        }
      >
        <div className="workspace-two-col">
          <div className="workspace-col-box">
            <h3 className="workspace-subhead">Always Allowed Commands</h3>
            <form className="settings-inline-form" onSubmit={(e) => void handleAddAllowedCmd(e)}>
              <label className="sr-only" htmlFor="ws-add-allowed-cmd">
                Add allowed command pattern
              </label>
              <input
                id="ws-add-allowed-cmd"
                name="ws_add_allowed_cmd"
                type="text"
                className="text-input settings-grow"
                placeholder="cargo test"
                value={allowedCmdDraft}
                onChange={(e) => setAllowedCmdDraft(e.target.value)}
                disabled={isBusy || !policy}
              />
              <button
                type="submit"
                className="btn-primary btn-xs"
                disabled={isBusy || !allowedCmdDraft.trim()}
              >
                Allow Pattern
              </button>
            </form>
            <div className="workspace-chip-wrap">
              {(policy?.allowed_commands ?? []).length === 0 ? (
                <span className="muted-note">No allowed command patterns.</span>
              ) : (
                (policy?.allowed_commands ?? []).map((cmd) => (
                  <span key={cmd} className="attachment-chip">
                    <code className="tool-name">{cmd}</code>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove allowed command ${cmd}`}
                      disabled={isBusy}
                      onClick={() => handleRemoveAllowedCmd(cmd)}
                    >
                      ×
                    </button>
                  </span>
                ))
              )}
            </div>
          </div>

          <div className="workspace-col-box">
            <h3 className="workspace-subhead">Blocked Commands</h3>
            <form className="settings-inline-form" onSubmit={(e) => void handleAddBlockedCmd(e)}>
              <label className="sr-only" htmlFor="ws-add-blocked-cmd">
                Add blocked command pattern
              </label>
              <input
                id="ws-add-blocked-cmd"
                name="ws_add_blocked_cmd"
                type="text"
                className="text-input settings-grow"
                placeholder="rm -rf /"
                value={blockedCmdDraft}
                onChange={(e) => setBlockedCmdDraft(e.target.value)}
                disabled={isBusy || !policy}
              />
              <button
                type="submit"
                className="btn-deny btn-xs"
                disabled={isBusy || !blockedCmdDraft.trim()}
              >
                Block Pattern
              </button>
            </form>
            <div className="workspace-chip-wrap">
              {(policy?.blocked_commands ?? []).length === 0 ? (
                <span className="muted-note">No blocked command patterns.</span>
              ) : (
                (policy?.blocked_commands ?? []).map((cmd) => (
                  <span key={cmd} className="attachment-chip">
                    <code className="tool-name">{cmd}</code>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove blocked command ${cmd}`}
                      disabled={isBusy}
                      onClick={() => handleRemoveBlockedCmd(cmd)}
                    >
                      ×
                    </button>
                  </span>
                ))
              )}
            </div>
          </div>
        </div>

        <div className="settings-sub-divider" />

        <details className="settings-disclosure" open={history.length > 0 && history.length <= 5}>
          <summary className="settings-disclosure-summary">
            <span>Recent Command History ({history.length})</span>
            <span className="settings-row-desc">
              {history.length === 0 ? "No recorded commands" : "Expand to allow or block past commands"}
            </span>
          </summary>
          <div className="settings-disclosure-body">
            <div className="workspace-history-head">
              <span className="muted-note">Commands executed inside the coding sandbox</span>
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={isBusy || history.length === 0}
                onClick={() => void handleClearHistory()}
              >
                Clear History
              </button>
            </div>

            {history.length === 0 ? (
              <p className="settings-empty-note">No coding commands recorded yet.</p>
            ) : (
              <div className="table-scroll">
                <table className="audit-table">
                  <thead>
                    <tr>
                      <th>Command</th>
                      <th>Directory</th>
                      <th>Exit</th>
                      <th>Duration</th>
                      <th>Decision</th>
                      <th>Sandbox</th>
                      <th>Actions</th>
                    </tr>
                  </thead>
                  <tbody>
                    {history.map((row) => (
                      <tr key={row.id}>
                        <td>
                          <code className="tool-name">{row.command}</code>
                        </td>
                        <td className="workspace-dir-cell" title={row.cwd}>
                          <code className="tool-name">{shortenDir(row.cwd)}</code>
                        </td>
                        <td>
                          <span className={row.exit_code === 0 ? "pill pill-ok" : "pill pill-err"}>
                            {row.exit_code}
                          </span>
                        </td>
                        <td>{row.duration_ms} ms</td>
                        <td>{row.decision}</td>
                        <td>{row.sandboxed ? "bwrap" : "host"}</td>
                        <td>
                          <div className="workspace-row-actions">
                            <button
                              type="button"
                              className="btn-approve btn-xs"
                              disabled={isBusy}
                              onClick={() => handleAllowFromHistory(row.command)}
                            >
                              Allow
                            </button>
                            <button
                              type="button"
                              className="btn-deny btn-xs"
                              disabled={isBusy}
                              onClick={() => handleBlockFromHistory(row.command)}
                            >
                              Block
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </details>
      </SettingsGroup>

      {/* 4. Environment Diagnostics (Coding Doctor) */}
      <SettingsGroup
        title="Environment Diagnostics (Coding Doctor)"
        description={
          <>
            Readiness checks for rootless <code>bwrap</code>, Rust toolchain,{" "}
            <code>assistant-code</code>, and local IPC socket permissions.
          </>
        }
        ariaLabel="CodingDoctor"
        actions={
          <button
            type="button"
            className="btn-primary btn-xs"
            disabled={isBusy}
            onClick={() => void handleRunDoctor()}
          >
            {busyAction === "coding_doctor" ? "Running..." : "Run Doctor"}
          </button>
        }
      >
        {coreDoctorChecks.length === 0 ? (
          <p className="settings-empty-note">
            Click <strong>Run Doctor</strong> to inspect coding sandbox, IPC, and VSCodium IDE
            readiness.
          </p>
        ) : (
          <div className="settings-doctor-sections">
            <div className="settings-doctor-section">
              <div className="settings-doctor-section-head">
                <h3 className="workspace-subhead">
                  Core Sandbox Runtime ({coreDoctorChecks.length})
                </h3>
                <span className={doctor?.ok ? "pill pill-ok" : "pill pill-warn"}>
                  {doctor?.ok ? "OK" : "Warn"}
                </span>
              </div>
              <div className="settings-doctor-list" role="list" aria-label="Core Sandbox Runtime checks">
                {coreDoctorChecks.map((check) => (
                  <div key={check.key} className="settings-doctor-row" role="listitem">
                    <div className="settings-doctor-row-main">
                      <span className="settings-doctor-label">{check.label}</span>
                      {check.detail && (
                        <code className="settings-doctor-detail">{check.detail}</code>
                      )}
                    </div>
                    <span className={check.ok ? "pill pill-ok" : "pill pill-warn"}>
                      {check.ok ? "OK" : "Warn"}
                    </span>
                  </div>
                ))}
              </div>
            </div>

            {ideDoctorChecks.length > 0 && (
              <div className="settings-doctor-section">
                <div className="settings-doctor-section-head">
                  <h3 className="workspace-subhead">
                    VSCodium IDE ({ideDoctorChecks.length})
                  </h3>
                  <span className={doctor?.ide_ok ? "pill pill-ok" : "pill pill-warn"}>
                    {doctor?.ide_ok ? "OK" : "Warn"}
                  </span>
                </div>
                <div className="settings-doctor-list" role="list" aria-label="VSCodium IDE checks">
                  {ideDoctorChecks.map((check) => (
                    <div key={check.key} className="settings-doctor-row" role="listitem">
                      <div className="settings-doctor-row-main">
                        <span className="settings-doctor-label">{check.label}</span>
                        {check.detail && (
                          <code className="settings-doctor-detail">{check.detail}</code>
                        )}
                      </div>
                      <span className={check.ok ? "pill pill-ok" : "pill pill-warn"}>
                        {check.ok ? "OK" : "Warn"}
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {onOpenModels && (
          <div className="settings-row">
            <div className="settings-row-info">
              <span className="settings-row-desc">
                Orchestrator execution mode and custom sub-agent model pool are managed in{" "}
                <strong>Models &amp; Providers</strong>.
              </span>
            </div>
            <div className="settings-row-control">
              <button type="button" className="btn-ghost btn-xs" onClick={onOpenModels}>
                Open Models &amp; Orchestrator
              </button>
            </div>
          </div>
        )}
      </SettingsGroup>

      {/* Protected Paths Blocklist Modal */}
      {blocklistModalOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Protected Paths Blocklist"
        >
          <div className="modal-card">
            <div className="settings-group-header">
              <div className="settings-group-heading">
                <h2 className="settings-group-title">
                  Protected Paths Blocklist <span className="pill pill-err">Protected</span>
                </h2>
                <p className="settings-group-desc">
                  Sensitive paths masked read-only or blocked inside the <code>bwrap</code> sandbox.
                  Changes require explicit confirmation.
                </p>
              </div>
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setBlocklistModalOpen(false)}
              >
                Close
              </button>
            </div>

            <form
              className="settings-inline-form"
              onSubmit={(e) => void handleRequestAddProtectedDir(e)}
            >
              <label className="sr-only" htmlFor="ws-add-protected-dir">
                Add protected path
              </label>
              <input
                id="ws-add-protected-dir"
                name="ws_add_protected_dir"
                type="text"
                className="text-input settings-grow"
                placeholder="~/.secrets"
                value={protectedDirDraft}
                onChange={(e) => setProtectedDirDraft(e.target.value)}
                disabled={isBusy || !policy}
              />
              <button
                type="submit"
                className="btn-ghost btn-xs"
                disabled={isBusy || !protectedDirDraft.trim()}
              >
                Add Protected
              </button>
            </form>

            <ul className="settings-rule-list">
              {(policy?.protected_directories ?? []).map((dir, index) => (
                <li key={`${dir}-${index}`} className="settings-rule-row">
                  <div className="settings-rule-label">
                    <span className="pill pill-err">Blocked</span>
                    <code className="tool-name">{dir}</code>
                  </div>
                  <div className="workspace-row-actions">
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      disabled={isBusy}
                      aria-label={`Edit protected path ${dir}`}
                      onClick={() =>
                        openProtectedModal({
                          kind: "edit_path",
                          index,
                          oldPath: dir,
                          initialPath: dir,
                        })
                      }
                    >
                      Edit
                    </button>
                    <button
                      type="button"
                      className="btn-deny btn-xs"
                      disabled={isBusy}
                      aria-label={`Remove protected path ${dir}`}
                      onClick={() =>
                        openProtectedModal({
                          kind: "remove_path",
                          index,
                          oldPath: dir,
                        })
                      }
                    >
                      Remove
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}

      {/* Protected Path Confirm Modal */}
      {protectedModal && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Confirm Protected Path Change"
        >
          <form className="modal-card" onSubmit={(e) => void handleConfirmProtectedModal(e)}>
            <h2 className="settings-group-title">Confirm Sensitive Isolation Change</h2>
            <p className="settings-group-desc">
              {protectedModal.kind === "add_path" &&
                "Adding a protected directory/file updates bwrap sandbox masking."}
              {protectedModal.kind === "edit_path" &&
                `Editing protected path "${protectedModal.oldPath}".`}
              {protectedModal.kind === "remove_path" &&
                `Removing "${protectedModal.oldPath}" from protected paths exposes it inside allowed roots.`}
              {protectedModal.kind === "disable_git_hooks" &&
                "Disabling .git/hooks write protection allows sandboxed commands to write repository hooks."}
            </p>

            {(protectedModal.kind === "add_path" || protectedModal.kind === "edit_path") && (
              <div className="form-field">
                <label className="field-label" htmlFor="ws-protected-modal-path">
                  Protected Path
                </label>
                <input
                  id="ws-protected-modal-path"
                  name="ws_protected_modal_path"
                  type="text"
                  className="text-input"
                  value={protectedModalPathDraft}
                  onChange={(e) => setProtectedModalPathDraft(e.target.value)}
                  disabled={isBusy}
                />
              </div>
            )}

            <label className="cloud-inline-toggle" htmlFor="ws-protected-modal-ack">
              <input
                id="ws-protected-modal-ack"
                name="ws_protected_modal_ack"
                type="checkbox"
                checked={protectedModalAck}
                onChange={(e) => setProtectedModalAck(e.target.checked)}
                disabled={isBusy}
              />
              <span>I understand this changes sensitive path isolation</span>
            </label>

            <div className="form-field">
              <label className="field-label" htmlFor="ws-protected-modal-phrase">
                Type <code>{PROTECTED_CONFIRM_PHRASE}</code> to confirm
              </label>
              <input
                id="ws-protected-modal-phrase"
                name="ws_protected_modal_phrase"
                type="text"
                className="text-input"
                placeholder={PROTECTED_CONFIRM_PHRASE}
                value={protectedModalPhrase}
                onChange={(e) => setProtectedModalPhrase(e.target.value)}
                disabled={isBusy}
                autoComplete="off"
              />
            </div>

            <div className="approval-actions">
              <button
                type="submit"
                className="btn-deny"
                disabled={isBusy || !canConfirmProtected}
              >
                {busyAction === "protected_modal_submit"
                  ? "Applying..."
                  : "Confirm Protected Change"}
              </button>
              <button
                type="button"
                className="btn-ghost"
                disabled={isBusy}
                onClick={closeProtectedModal}
              >
                Cancel
              </button>
            </div>
          </form>
        </div>
      )}
    </SettingsLayout>
  );
}
