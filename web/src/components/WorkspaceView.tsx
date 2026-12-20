import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  CodingCommandHistoryItem,
  CodingDoctorResponse,
  CodingMode,
  CodingPolicyResponse,
  ExecutionMode,
  ModelProfileSummary,
  OrchestratorSettingsResponse,
  ZedWindowMode,
} from "../types";

const PROTECTED_CONFIRM_PHRASE = "CONFIRM PROTECTED";

interface WorkspaceViewProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  onCodingPolicyChanged?: (next: CodingPolicyResponse) => void;
  onOrchestratorSettingsChanged?: (next: OrchestratorSettingsResponse) => void;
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

function formatModelLabel(model: ModelProfileSummary): string {
  return model.short_label || model.display_name || model.name;
}

export function WorkspaceView({
  client,
  models,
  onCodingPolicyChanged,
  onOrchestratorSettingsChanged,
}: WorkspaceViewProps) {
  const [policy, setPolicy] = useState<CodingPolicyResponse | null>(null);
  const [orchestratorSettings, setOrchestratorSettings] =
    useState<OrchestratorSettingsResponse | null>(null);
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
  const [confirmResetZed, setConfirmResetZed] = useState(false);

  // Protected path / git-hooks confirm modal state
  const [protectedModal, setProtectedModal] = useState<ProtectedModalAction | null>(null);
  const [protectedModalPathDraft, setProtectedModalPathDraft] = useState("");
  const [protectedModalAck, setProtectedModalAck] = useState(false);
  const [protectedModalPhrase, setProtectedModalPhrase] = useState("");

  const onCodingPolicyChangedRef = useRef(onCodingPolicyChanged);
  onCodingPolicyChangedRef.current = onCodingPolicyChanged;
  const onOrchestratorSettingsChangedRef = useRef(onOrchestratorSettingsChanged);
  onOrchestratorSettingsChangedRef.current = onOrchestratorSettingsChanged;

  const syncPolicy = useCallback((next: CodingPolicyResponse) => {
    setPolicy(next);
    setActiveWorkspaceDraft(next.active_workspace ?? "");
    onCodingPolicyChangedRef.current?.(next);
  }, []);

  const syncOrchestrator = useCallback((next: OrchestratorSettingsResponse) => {
    setOrchestratorSettings(next);
    onOrchestratorSettingsChangedRef.current?.(next);
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [polRes, orchRes, histRes, docRes] = await Promise.all([
        client.getCodingPolicy(),
        client.getOrchestratorSettings(),
        client.getCodingHistory(100),
        client.getCodingDoctor().catch(() => null),
      ]);
      syncPolicy(polRes);
      syncOrchestrator(orchRes);
      setHistory(histRes.entries);
      if (docRes) {
        setDoctor(docRes);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, syncOrchestrator, syncPolicy]);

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

  const handleExecutionModeChange = (mode: ExecutionMode) =>
    runAction("execution_mode", async () => {
      const next = await client.updateOrchestratorSettings({ default_execution_mode: mode });
      syncOrchestrator(next);
      setNotice(`Default execution mode set to ${mode}.`);
    });

  const handleToggleCustomSubagentModels = (enabled: boolean) =>
    runAction("custom_subagent_toggle", async () => {
      const next = await client.updateOrchestratorSettings({
        custom_subagent_models_enabled: enabled,
      });
      syncOrchestrator(next);
      setNotice(
        enabled
          ? "Custom sub-agent model pool enabled."
          : "Switched sub-agent selection to Smart Auto.",
      );
    });

  const handleToggleSubagentPoolModel = (modelId: string) => {
    if (!orchestratorSettings) {
      return;
    }
    const exists = orchestratorSettings.subagent_model_pool.includes(modelId);
    const nextPool = exists
      ? orchestratorSettings.subagent_model_pool.filter((m) => m !== modelId)
      : [...orchestratorSettings.subagent_model_pool, modelId];
    void runAction(`pool:${modelId}`, async () => {
      const next = await client.updateOrchestratorSettings({
        subagent_model_pool: nextPool,
      });
      syncOrchestrator(next);
    });
  };

  const handleZedWindowModeChange = (mode: ZedWindowMode) =>
    runAction("zed_window_mode", async () => {
      const next = await client.updateCodingPolicy({ zed_window_mode: mode });
      syncPolicy(next);
      setNotice(`Zed window behavior set to ${mode}.`);
    });

  const handleOpenInZed = () =>
    runAction("zed_open", async () => {
      const targetPath = policy?.active_workspace || policy?.allowed_directories[0];
      if (!targetPath) {
        setErrorMsg("Set an active workspace or add an allowed directory first.");
        return;
      }
      const res = await client.openInZed({
        path: targetPath,
        window_mode: policy?.zed_window_mode ?? "sidebar",
      });
      if (!res.zed_available) {
        setErrorMsg(
          res.message ||
            "Local Zed binaries not found. Use the inline Pending Changes diff viewer.",
        );
      } else if (res.launched) {
        setNotice(`Opened ${targetPath} in Zed (${policy?.zed_window_mode ?? "sidebar"}).`);
      }
    });

  const handleSyncZed = () =>
    runAction("zed_sync", async () => {
      await client.syncZedConfig();
      const docRes = await client.getCodingDoctor().catch(() => null);
      if (docRes) {
        setDoctor(docRes);
      }
      setNotice("Synced enforced Zed security settings into runtime/zed-data/config/settings.json.");
    });

  const handleResetZed = () =>
    runAction("zed_reset", async () => {
      await client.resetZedConfig();
      setConfirmResetZed(false);
      const docRes = await client.getCodingDoctor().catch(() => null);
      if (docRes) {
        setDoctor(docRes);
      }
      setNotice("Reset Zed settings.json to template defaults.");
    });

  const handleRunDoctor = () =>
    runAction("zed_doctor", async () => {
      const res = await client.getCodingDoctor();
      setDoctor(res);
      setNotice(
        res.ok
          ? "CodingDoctor reported all core checks ready."
          : "CodingDoctor reported one or more missing or unready checks.",
      );
    });

  const subagentModelOptions = useMemo(() => {
    const options: Array<{ id: string; label: string; group: string }> = [];
    for (const m of models) {
      if (m.hidden_in_selector || m.deprecated) {
        continue;
      }
      options.push({
        id: m.name,
        label: formatModelLabel(m),
        group: m.is_cloud ? (m.pool === "paid" ? "Cloud Paid" : "Cloud Free") : "Local",
      });
    }
    options.push({ id: "@web_llm", label: "@web_llm (Browser Fallback)", group: "Web-LLM" });
    return options;
  }, [models]);

  const isBusy = Boolean(busyAction);
  const canConfirmProtected =
    protectedModalAck && protectedModalPhrase.trim() === PROTECTED_CONFIRM_PHRASE;

  const doctorChecks = useMemo(() => {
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
        key: "assistant_acp",
        label: "assistant-acp (Phase 14D)",
        ok: doctor.assistant_acp.ok,
        detail: doctor.assistant_acp.status,
      },
      {
        key: "zed_launcher",
        label: "Zed Launcher (./bin/zed)",
        ok: doctor.zed_launcher.ok,
        detail: doctor.zed_launcher.status,
      },
      {
        key: "zed_bin",
        label: "Zed CLI (./zed/bin/zed)",
        ok: doctor.zed_bin.ok,
        detail: doctor.zed_bin.status,
      },
      {
        key: "zed_editor",
        label: "Zed Editor (zed-editor)",
        ok: doctor.zed_editor.ok,
        detail: doctor.zed_editor.status,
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
        key: "acp_dir",
        label: "runtime/acp (0700)",
        ok: doctor.runtime_acp_dir.ok,
        detail: doctor.runtime_acp_dir.mode || "missing",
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
        key: "zed_settings_sync",
        label: "Zed settings.json Sync",
        ok: doctor.zed_settings_sync.ok,
        detail: doctor.zed_settings_sync.synced
          ? "synced"
          : doctor.zed_settings_sync.reason || "out of sync",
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

  return (
    <main className="page-view">
      <div className="page-header">
        <div>
          <h1 className="page-title">Workspace, Coding &amp; Zed</h1>
          <p className="page-subtitle">
            Manage the active coding workspace, rootless <code>bwrap</code> sandbox isolation,
            protected path masks, command policies, orchestrator sub-agent model pool, and local
            Zed IDE integration.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadAll()}
            disabled={loading || isBusy}
          >
            {loading ? "Refreshing..." : "Refresh"}
          </button>
        </div>
      </div>

      {notice && (
        <div className="status-banner status-ok" role="status">
          {notice}
        </div>
      )}
      {errorMsg && (
        <div className="status-banner status-err" role="alert">
          {errorMsg}
        </div>
      )}

      {/* 1. Active Workspace & Mode Header */}
      <section className="panel-card browser-card" aria-label="Active Workspace and Mode">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Active Workspace &amp; Default Mode</h2>
            <p className="page-subtitle">
              Controls the default repository root and coding mode (<code>Plan</code>,{" "}
              <code>Ask</code>, or <code>Code</code>).
            </p>
          </div>
          <div className="page-header-actions">
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={isBusy || !policy}
              onClick={() => void handleOpenInZed()}
            >
              Open in Zed
            </button>
          </div>
        </div>

        <form
          className="workspace-inline-form"
          onSubmit={(e) => {
            e.preventDefault();
            const trimmed = activeWorkspaceDraft.trim();
            void handleSaveActiveWorkspace(trimmed ? trimmed : null);
          }}
        >
          <div className="workspace-field-grow">
            <label className="field-label" htmlFor="ws-active-workspace-input">
              Active Workspace Path
            </label>
            <input
              id="ws-active-workspace-input"
              name="ws_active_workspace"
              type="text"
              className="text-input"
              placeholder="/home/user/Projects/my-app"
              value={activeWorkspaceDraft}
              onChange={(e) => setActiveWorkspaceDraft(e.target.value)}
              disabled={isBusy || !policy}
            />
          </div>
          <button
            type="submit"
            className="btn-primary btn-xs"
            disabled={isBusy || !policy}
          >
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
          <div className="workspace-quick-picks" aria-label="Quick pick workspace roots">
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

        <div className="cloud-provider-settings-bar">
          <div className="cloud-limit-group">
            <label className="field-label" htmlFor="ws-default-coding-mode">
              Default Coding Mode
            </label>
            <select
              id="ws-default-coding-mode"
              name="ws_default_coding_mode"
              className="select-input select-compact"
              value={policy?.default_coding_mode ?? "ask"}
              disabled={isBusy || !policy}
              onChange={(e) => void handleDefaultCodingModeChange(e.target.value as CodingMode)}
            >
              <option value="plan">Plan (Read-Only)</option>
              <option value="ask">Ask (Approve Writes &amp; Commands)</option>
              <option value="code">Code (Auto-Write Inside Workspace)</option>
            </select>
          </div>
        </div>
      </section>

      {/* 2. Sandbox & Isolation Controls */}
      <section className="panel-card browser-card" aria-label="Sandbox and Isolation Controls">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Sandbox &amp; Isolation Controls</h2>
            <p className="page-subtitle">
              Rootless <code>bubblewrap</code> containment for coding commands and git hook
              protection.
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost btn-xs"
            disabled={isBusy || !policy}
            onClick={() => void handleClearCache()}
          >
            {busyAction === "clear_cache" ? "Clearing..." : "Clear Sandbox Cache"}
          </button>
        </div>

        <div className="workspace-toggles-grid">
          <label className="cloud-inline-toggle" htmlFor="ws-sandbox-enabled">
            <input
              id="ws-sandbox-enabled"
              name="ws_sandbox_enabled"
              type="checkbox"
              checked={policy?.sandbox_enabled ?? true}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleSandbox(e.target.checked)}
            />
            <span>
              <strong>bwrap Sandbox</strong>{" "}
              <span className="muted-note">Run coding commands in rootless sandbox</span>
            </span>
          </label>

          <label className="cloud-inline-toggle" htmlFor="ws-sandbox-network-enabled">
            <input
              id="ws-sandbox-network-enabled"
              name="ws_sandbox_network_enabled"
              type="checkbox"
              checked={policy?.sandbox_network_enabled ?? true}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleSandboxNetwork(e.target.checked)}
            />
            <span>
              <strong>Sandbox Network Access</strong>{" "}
              <span className="muted-note">Allow package installs &amp; git fetch in sandbox</span>
            </span>
          </label>

          <label className="cloud-inline-toggle" htmlFor="ws-block-git-hooks">
            <input
              id="ws-block-git-hooks"
              name="ws_block_git_hooks"
              type="checkbox"
              checked={policy?.block_git_hooks_write ?? true}
              disabled={isBusy || !policy}
              onChange={(e) => void handleToggleGitHooks(e.target.checked)}
            />
            <span>
              <strong>.git/hooks Write Protection</strong>{" "}
              <span className="muted-note">Mount hooks read-only inside sandbox</span>
            </span>
          </label>
        </div>
      </section>

      {/* 3. Directory Allowlist & Editable Protected Blocklist */}
      <section
        className="panel-card browser-card"
        aria-label="Directory Allowlist and Protected Blocklist"
      >
        <h2 className="panel-title">Directory Allowlist &amp; Protected Blocklist</h2>
        <div className="workspace-two-col">
          <div className="workspace-col-box">
            <h3 className="workspace-subhead">Allowed Workspace Roots</h3>
            <form className="workspace-inline-form" onSubmit={(e) => void handleAddAllowedDir(e)}>
              <label className="sr-only" htmlFor="ws-add-allowed-dir">
                Add allowed directory
              </label>
              <input
                id="ws-add-allowed-dir"
                name="ws_add_allowed_dir"
                type="text"
                className="text-input text-input-compact workspace-field-grow"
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
            <ul className="workspace-item-list">
              {(policy?.allowed_directories ?? []).map((dir) => (
                <li key={dir} className="workspace-list-row">
                  <code className="tool-name">{dir}</code>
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
          </div>

          <div className="workspace-col-box">
            <h3 className="workspace-subhead">
              Protected / Blocked Directories{" "}
              <span className="pill pill-err">Protected</span>
            </h3>
            <form
              className="workspace-inline-form"
              onSubmit={(e) => void handleRequestAddProtectedDir(e)}
            >
              <label className="sr-only" htmlFor="ws-add-protected-dir">
                Add protected path
              </label>
              <input
                id="ws-add-protected-dir"
                name="ws_add_protected_dir"
                type="text"
                className="text-input text-input-compact workspace-field-grow"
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
            <ul className="workspace-item-list">
              {(policy?.protected_directories ?? []).map((dir, index) => (
                <li key={`${dir}-${index}`} className="workspace-list-row">
                  <span className="workspace-protected-label">
                    <span className="pill pill-err">Blocked</span>
                    <code className="tool-name">{dir}</code>
                  </span>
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
      </section>

      {/* 4. Command Allowlist, Blocklist & SQLite History */}
      <section
        className="panel-card browser-card"
        aria-label="Command Allowlist Blocklist and History"
      >
        <h2 className="panel-title">Command Allowlist, Blocklist &amp; History</h2>
        <div className="workspace-two-col">
          <div className="workspace-col-box">
            <h3 className="workspace-subhead">Allowed Command Patterns</h3>
            <form className="workspace-inline-form" onSubmit={(e) => void handleAddAllowedCmd(e)}>
              <label className="sr-only" htmlFor="ws-add-allowed-cmd">
                Add allowed command pattern
              </label>
              <input
                id="ws-add-allowed-cmd"
                name="ws_add_allowed_cmd"
                type="text"
                className="text-input text-input-compact workspace-field-grow"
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
              {(policy?.allowed_commands ?? []).map((cmd) => (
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
              ))}
            </div>
          </div>

          <div className="workspace-col-box">
            <h3 className="workspace-subhead">Blocked Command Patterns</h3>
            <form className="workspace-inline-form" onSubmit={(e) => void handleAddBlockedCmd(e)}>
              <label className="sr-only" htmlFor="ws-add-blocked-cmd">
                Add blocked command pattern
              </label>
              <input
                id="ws-add-blocked-cmd"
                name="ws_add_blocked_cmd"
                type="text"
                className="text-input text-input-compact workspace-field-grow"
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

        <div className="workspace-history-head">
          <h3 className="workspace-subhead">Recent Command History ({history.length})</h3>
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
          <p className="muted-note">No coding commands recorded yet.</p>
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
                    <td>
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
      </section>

      {/* 5. Orchestrator & Sub-Agent Models */}
      <section className="panel-card browser-card" aria-label="Orchestrator and Sub-Agent Models">
        <h2 className="panel-title">Orchestrator &amp; Sub-Agent Models</h2>
        <p className="page-subtitle">
          Shared defaults for both the Web UI and Zed Agent Panel (backed by{" "}
          <code>/orchestrator/settings</code>).
        </p>

        <div className="cloud-provider-settings-bar">
          <div className="cloud-limit-group">
            <label className="field-label" htmlFor="ws-default-execution-mode">
              Default Execution Mode
            </label>
            <select
              id="ws-default-execution-mode"
              name="ws_default_execution_mode"
              className="select-input select-compact"
              value={orchestratorSettings?.default_execution_mode ?? "individual"}
              disabled={isBusy || !orchestratorSettings}
              onChange={(e) => void handleExecutionModeChange(e.target.value as ExecutionMode)}
            >
              <option value="individual">Individual</option>
              <option value="orchestrator">Orchestrator</option>
            </select>
          </div>

          <label className="cloud-inline-toggle" htmlFor="ws-custom-subagent-models">
            <input
              id="ws-custom-subagent-models"
              name="ws_custom_subagent_models"
              type="checkbox"
              checked={orchestratorSettings?.custom_subagent_models_enabled ?? false}
              disabled={isBusy || !orchestratorSettings}
              onChange={(e) => void handleToggleCustomSubagentModels(e.target.checked)}
            />
            <span>Custom Sub-Agent Models</span>
          </label>
        </div>

        {!orchestratorSettings?.custom_subagent_models_enabled ? (
          <div className="status-banner status-ok" role="status">
            <strong>Smart Auto</strong> — the orchestrator automatically selects the best available
            model per sub-task.
          </div>
        ) : (
          <div className="workspace-model-pool" role="group" aria-label="Sub-agent model pool">
            {subagentModelOptions.map((opt) => {
              const checked = orchestratorSettings.subagent_model_pool.includes(opt.id);
              const safeId = opt.id.replace(/[^a-zA-Z0-9_-]/g, "_");
              return (
                <label
                  key={opt.id}
                  htmlFor={`ws-subagent-model-${safeId}`}
                  className={`workspace-model-chip ${checked ? "is-selected" : ""}`}
                >
                  <input
                    id={`ws-subagent-model-${safeId}`}
                    name={`ws_subagent_model_${safeId}`}
                    type="checkbox"
                    checked={checked}
                    disabled={isBusy}
                    onChange={() => handleToggleSubagentPoolModel(opt.id)}
                  />
                  <span>{opt.label}</span>
                  <span className="pill pill-neutral">{opt.group}</span>
                </label>
              );
            })}
          </div>
        )}
      </section>

      {/* 6. Zed IDE & CodingDoctor Panel */}
      <section className="panel-card browser-card" aria-label="Zed IDE and CodingDoctor">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Zed IDE &amp; CodingDoctor</h2>
            <p className="page-subtitle">
              Hardened rootless <code>bwrap --unshare-net</code> launcher with enforced privacy and
              ACP settings sync.
            </p>
          </div>
          <div className="page-header-actions">
            <button
              type="button"
              className="btn-primary btn-xs"
              disabled={isBusy || !policy}
              onClick={() => void handleOpenInZed()}
            >
              Open Workspace in Zed
            </button>
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={isBusy}
              onClick={() => void handleSyncZed()}
            >
              Sync Zed Config
            </button>
            {confirmResetZed ? (
              <>
                <button
                  type="button"
                  className="btn-deny btn-xs"
                  disabled={isBusy}
                  onClick={() => void handleResetZed()}
                >
                  Confirm Reset
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  disabled={isBusy}
                  onClick={() => setConfirmResetZed(false)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn-ghost btn-xs"
                disabled={isBusy}
                onClick={() => setConfirmResetZed(true)}
              >
                Reset to Template
              </button>
            )}
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={isBusy}
              onClick={() => void handleRunDoctor()}
            >
              {busyAction === "zed_doctor" ? "Running..." : "Run Doctor"}
            </button>
          </div>
        </div>

        <div className="cloud-provider-settings-bar">
          <div className="cloud-limit-group">
            <label className="field-label" htmlFor="ws-zed-window-mode">
              Window Behavior
            </label>
            <select
              id="ws-zed-window-mode"
              name="ws_zed_window_mode"
              className="select-input select-compact"
              value={policy?.zed_window_mode ?? "sidebar"}
              disabled={isBusy || !policy}
              onChange={(e) => void handleZedWindowModeChange(e.target.value as ZedWindowMode)}
            >
              <option value="sidebar">Same Window Sidebar</option>
              <option value="replace">Replace Window</option>
              <option value="new">New Window</option>
            </select>
          </div>
        </div>

        {doctorChecks.length === 0 ? (
          <p className="muted-note">Click Run Doctor to inspect coding and Zed readiness.</p>
        ) : (
          <div className="workspace-doctor-grid" role="list" aria-label="CodingDoctor checks">
            {doctorChecks.map((check) => (
              <div key={check.key} className="workspace-doctor-item" role="listitem">
                <div className="workspace-doctor-top">
                  <strong>{check.label}</strong>
                  <span className={check.ok ? "pill pill-ok" : "pill pill-amber"}>
                    {check.ok ? "OK" : "Attention"}
                  </span>
                </div>
                {check.detail && <code className="tool-name">{check.detail}</code>}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Protected Path Confirm Modal */}
      {protectedModal && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Confirm Protected Path Change"
        >
          <form
            className="modal-card"
            onSubmit={(e) => void handleConfirmProtectedModal(e)}
          >
            <h2 className="panel-title">Confirm Sensitive Isolation Change</h2>
            <p className="muted-note">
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
              <div>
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

            <div>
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
    </main>
  );
}
