import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  BuiltinExternalMcpStatus,
  CustomMcpDefaultTier,
  CustomMcpListResponse,
  CustomMcpServerItem,
} from "../types";

interface CustomMcpManagerCardProps {
  client: DaemonApiClient;
  onMcpsChanged?: () => void;
}

const CUSTOM_MCP_ID_PATTERN = /^[a-z][a-z0-9_-]{1,31}$/;
const ENV_KEY_PATTERN = /^[A-Z][A-Z0-9_]{0,127}$/;

function formatTierLabel(tier: CustomMcpDefaultTier): string {
  switch (tier) {
    case "tier_0_read_only":
      return "Tier 0 · Read Only";
    case "tier_3_external_send":
      return "Tier 3 · External Send (PIN)";
    case "tier_1_workspace_write":
    default:
      return "Tier 1 · Local Write (Default)";
  }
}

function getTierBadgeClass(tier: CustomMcpDefaultTier): string {
  switch (tier) {
    case "tier_0_read_only":
      return "pill pill-ok";
    case "tier_3_external_send":
      return "pill badge-tier3";
    case "tier_1_workspace_write":
    default:
      return "pill pill-amber";
  }
}

function getBuiltinStatusMeta(item: BuiltinExternalMcpStatus): {
  label: string;
  className: string;
} {
  if (item.connected) {
    return {
      label: `Connected · ${item.tool_count} tools`,
      className: "pill pill-ok",
    };
  }
  if (item.configured) {
    return {
      label: "Configured · Offline",
      className: "pill pill-warn",
    };
  }
  return {
    label: "Opt-In · Not Configured",
    className: "pill pill-neutral",
  };
}

function getCustomStatusMeta(srv: CustomMcpServerItem): {
  label: string;
  className: string;
} {
  if (!srv.enabled) {
    return { label: "Disabled", className: "pill pill-neutral" };
  }
  if (srv.connected) {
    return { label: `Connected · ${srv.tool_count} tools`, className: "pill pill-ok" };
  }
  if (srv.last_error) {
    return { label: "Error", className: "pill pill-err" };
  }
  return { label: "Offline", className: "pill pill-warn" };
}

export function CustomMcpManagerCard({ client, onMcpsChanged }: CustomMcpManagerCardProps) {
  const [data, setData] = useState<CustomMcpListResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const [formMode, setFormMode] = useState<"closed" | "create" | "edit">("closed");
  const [editingServer, setEditingServer] = useState<CustomMcpServerItem | null>(null);

  const [idDraft, setIdDraft] = useState("");
  const [labelDraft, setLabelDraft] = useState("");
  const [descDraft, setDescDraft] = useState("");
  const [commandDraft, setCommandDraft] = useState("");
  const [argsDraft, setArgsDraft] = useState("");
  const [cwdDraft, setCwdDraft] = useState("");
  const [tierDraft, setTierDraft] = useState<CustomMcpDefaultTier>("tier_1_workspace_write");
  const [untrustedDraft, setUntrustedDraft] = useState(true);
  const [enabledDraft, setEnabledDraft] = useState(true);

  const [existingEnvKeys, setExistingEnvKeys] = useState<string[]>([]);
  const [clearEnvKeys, setClearEnvKeys] = useState<string[]>([]);
  const [stagedEnv, setStagedEnv] = useState<Record<string, string>>({});
  const [envKeyDraft, setEnvKeyDraft] = useState("");
  const [envValueDraft, setEnvValueDraft] = useState("");
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const [busyServerId, setBusyServerId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const loadMcps = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await client.listCustomMcps();
      setData(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void loadMcps();
  }, [loadMcps]);

  const clearSecretState = () => {
    setEnvKeyDraft("");
    setEnvValueDraft("");
    setStagedEnv({});
  };

  const resetForm = () => {
    setFormMode("closed");
    setEditingServer(null);
    setIdDraft("");
    setLabelDraft("");
    setDescDraft("");
    setCommandDraft("");
    setArgsDraft("");
    setCwdDraft("");
    setTierDraft("tier_1_workspace_write");
    setUntrustedDraft(true);
    setEnabledDraft(true);
    setExistingEnvKeys([]);
    setClearEnvKeys([]);
    clearSecretState();
    setFormError(null);
  };

  const openCreateForm = () => {
    setNotice(null);
    setErrorMsg(null);
    setConfirmDeleteId(null);
    setFormMode("create");
    setEditingServer(null);
    setIdDraft("");
    setLabelDraft("");
    setDescDraft("");
    setCommandDraft("");
    setArgsDraft("");
    setCwdDraft("");
    setTierDraft("tier_1_workspace_write");
    setUntrustedDraft(true);
    setEnabledDraft(true);
    setExistingEnvKeys([]);
    setClearEnvKeys([]);
    clearSecretState();
    setFormError(null);
  };

  const openEditForm = (srv: CustomMcpServerItem) => {
    setNotice(null);
    setErrorMsg(null);
    setConfirmDeleteId(null);
    setFormMode("edit");
    setEditingServer(srv);
    setIdDraft(srv.id);
    setLabelDraft(srv.label);
    setDescDraft(srv.description);
    setCommandDraft(srv.command);
    setArgsDraft(srv.args.join("\n"));
    setCwdDraft(srv.cwd ?? "");
    setTierDraft(srv.default_tier);
    setUntrustedDraft(srv.untrusted_output);
    setEnabledDraft(srv.enabled);
    setExistingEnvKeys([...srv.env_keys]);
    setClearEnvKeys([]);
    clearSecretState();
    setFormError(null);
  };

  const handleCopyCommand = async (id: string, command: string) => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(command);
      }
      setCopiedId(id);
      window.setTimeout(() => {
        setCopiedId((prev) => (prev === id ? null : prev));
      }, 2000);
    } catch {
      setCopiedId(id);
    }
  };

  const handleStageEnvVar = () => {
    setFormError(null);
    const cleanKey = envKeyDraft.trim();
    if (!cleanKey) {
      setFormError("Enter an environment variable name (e.g. BLENDER_API_KEY).");
      return;
    }
    if (!ENV_KEY_PATTERN.test(cleanKey)) {
      setFormError(
        `Invalid env var name "${cleanKey}"; must match ^[A-Z][A-Z0-9_]{0,127}$ (uppercase letters, digits, underscores).`,
      );
      return;
    }
    setStagedEnv((prev) => ({ ...prev, [cleanKey]: envValueDraft }));
    setClearEnvKeys((prev) => prev.filter((k) => k !== cleanKey));
    setEnvKeyDraft("");
    setEnvValueDraft("");
  };

  const handleRemoveExistingEnvKey = (key: string) => {
    setExistingEnvKeys((prev) => prev.filter((k) => k !== key));
    setClearEnvKeys((prev) => (prev.includes(key) ? prev : [...prev, key]));
  };

  const handleRestoreExistingEnvKey = (key: string) => {
    setClearEnvKeys((prev) => prev.filter((k) => k !== key));
    setExistingEnvKeys((prev) => (prev.includes(key) ? prev : [...prev, key].sort()));
  };

  const handleRemoveStagedEnvKey = (key: string) => {
    setStagedEnv((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const handleSubmitForm = async (event: FormEvent) => {
    event.preventDefault();
    setFormError(null);
    setNotice(null);
    setErrorMsg(null);

    const cleanId = idDraft.trim();
    if (formMode === "create" && !CUSTOM_MCP_ID_PATTERN.test(cleanId)) {
      setFormError("Server ID must match ^[a-z][a-z0-9_-]{1,31}$ (2-32 lowercase characters).");
      return;
    }

    const cleanCommand = commandDraft.trim();
    if (!cleanCommand) {
      setFormError("Command is required (e.g. uvx or /usr/bin/python3).");
      return;
    }

    const parsedArgs = argsDraft
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter((line) => line.length > 0);

    const combinedEnv: Record<string, string> = { ...stagedEnv };
    const pendingKey = envKeyDraft.trim();
    if (pendingKey) {
      if (!ENV_KEY_PATTERN.test(pendingKey)) {
        setFormError(
          `Invalid env var name "${pendingKey}"; must match ^[A-Z][A-Z0-9_]{0,127}$.`,
        );
        return;
      }
      combinedEnv[pendingKey] = envValueDraft;
    } else if (envValueDraft.length > 0) {
      setFormError("Enter an env variable KEY for the entered secret value.");
      return;
    }

    const cleanCwd = cwdDraft.trim();
    const cleanLabel = labelDraft.trim();
    const cleanDesc = descDraft.trim();

    setSaving(true);
    try {
      if (formMode === "create") {
        const created = await client.createCustomMcp({
          id: cleanId,
          label: cleanLabel || null,
          description: cleanDesc,
          command: cleanCommand,
          args: parsedArgs,
          cwd: cleanCwd || null,
          env: combinedEnv,
          default_tier: tierDraft,
          untrusted_output: untrustedDraft,
          enabled: enabledDraft,
        });
        clearSecretState();
        resetForm();
        setNotice(
          created.last_error
            ? `Saved @${created.id}, but live spawn reported an error: ${created.last_error}`
            : `Saved custom MCP @${created.id} (${created.connected ? `${created.tool_count} tools connected` : "configured"}).`,
        );
      } else if (formMode === "edit" && editingServer) {
        const effectiveClearKeys = clearEnvKeys.filter((k) => !(k in combinedEnv));
        const updated = await client.updateCustomMcp(editingServer.id, {
          label: cleanLabel || editingServer.id,
          description: cleanDesc,
          command: cleanCommand,
          args: parsedArgs,
          ...(cleanCwd
            ? { cwd: cleanCwd, clear_cwd: false }
            : editingServer.cwd
              ? { clear_cwd: true }
              : {}),
          ...(Object.keys(combinedEnv).length > 0 ? { env: combinedEnv } : {}),
          ...(effectiveClearKeys.length > 0 ? { clear_env_keys: effectiveClearKeys } : {}),
          default_tier: tierDraft,
          untrusted_output: untrustedDraft,
          enabled: enabledDraft,
        });
        clearSecretState();
        resetForm();
        setNotice(
          updated.last_error
            ? `Updated @${updated.id}, but live spawn reported an error: ${updated.last_error}`
            : `Updated custom MCP @${updated.id}.`,
        );
      }
      await loadMcps();
      onMcpsChanged?.();
    } catch (err) {
      setFormError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  };

  const handleToggleEnabled = async (srv: CustomMcpServerItem) => {
    setBusyServerId(srv.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.updateCustomMcp(srv.id, { enabled: !srv.enabled });
      setNotice(
        `Custom MCP @${updated.id} ${updated.enabled ? "enabled" : "disabled"}.`,
      );
      await loadMcps();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyServerId(null);
    }
  };

  const handleReloadServer = async (srv: CustomMcpServerItem) => {
    setBusyServerId(srv.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      const reloaded = await client.reloadCustomMcp(srv.id);
      setNotice(
        reloaded.last_error
          ? `Reloaded @${reloaded.id} with error: ${reloaded.last_error}`
          : `Reloaded @${reloaded.id} (${reloaded.tool_count} tools).`,
      );
      await loadMcps();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyServerId(null);
    }
  };

  const handleConfirmDelete = async (serverId: string) => {
    setBusyServerId(serverId);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteCustomMcp(serverId);
      setConfirmDeleteId(null);
      if (formMode === "edit" && editingServer?.id === serverId) {
        resetForm();
      }
      setNotice(`Removed custom MCP @${serverId}.`);
      await loadMcps();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyServerId(null);
    }
  };

  const builtinExternal = data?.builtin_external ?? [];
  const customServers = data?.servers ?? [];

  return (
    <section className="panel-card" aria-label="External & Custom MCP Servers">
      <div className="panel-header-row">
        <div>
          <h2 className="panel-title">External &amp; Custom MCP Servers</h2>
          <p className="page-subtitle">
            Inspect opt-in external connectors (<code>@google</code>, <code>@github</code>) and
            register local stdio MCP servers (such as Blender) with Tier 1 approval defaults.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadMcps()}
            disabled={loading || saving}
          >
            Refresh
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={openCreateForm}
            disabled={saving}
          >
            + Add Custom MCP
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

      {builtinExternal.length > 0 && (
        <div className="custom-mcp-subsection">
          <h3 className="custom-mcp-subheading">Opt-In External Connectors</h3>
          <div className="builtin-external-grid">
            {builtinExternal.map((item) => {
              const statusMeta = getBuiltinStatusMeta(item);
              return (
                <article key={item.id} className="builtin-external-card">
                  <div className="builtin-external-top">
                    <div className="builtin-external-title">
                      <span className="pill pill-mcp">@{item.id}</span>
                      <strong>{item.label}</strong>
                    </div>
                    <span className={statusMeta.className}>{statusMeta.label}</span>
                  </div>
                  <div className="builtin-external-meta">
                    <span className="muted-note">Credentials:</span>{" "}
                    <code className="tool-name">{item.credentials_path}</code>
                  </div>
                  <div className="builtin-external-cmd-row">
                    <code className="custom-mcp-cmd-code">{item.setup_command}</code>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Copy ${item.label} setup command`}
                      onClick={() => void handleCopyCommand(item.id, item.setup_command)}
                    >
                      {copiedId === item.id ? "Copied" : "Copy"}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        </div>
      )}

      {formMode !== "closed" && (
        <form
          className="custom-mcp-form"
          aria-label={formMode === "create" ? "Add Custom MCP Form" : "Edit Custom MCP Form"}
          onSubmit={(e) => void handleSubmitForm(e)}
        >
          <div className="panel-header-row">
            <h3 className="custom-mcp-subheading">
              {formMode === "create"
                ? "Add Local Stdio MCP Server"
                : `Edit Custom MCP @${editingServer?.id ?? idDraft}`}
            </h3>
            <button
              type="button"
              className="btn-ghost btn-xs"
              onClick={resetForm}
              disabled={saving}
            >
              Cancel
            </button>
          </div>

          {formError && (
            <div className="status-banner status-err" role="alert">
              {formError}
            </div>
          )}

          <div className="form-grid-2">
            <div className="form-field">
              <label className="field-label" htmlFor="custom-mcp-id">
                Server ID
              </label>
              <input
                id="custom-mcp-id"
                name="custom_mcp_id"
                type="text"
                className="text-input"
                placeholder="blender"
                value={idDraft}
                onChange={(e) => setIdDraft(e.target.value)}
                disabled={formMode === "edit" || saving}
                required
              />
              <span className="muted-note">
                Pattern: <code>^[a-z][a-z0-9_-]&#123;1,31&#125;$</code> (enables{" "}
                <code>@{idDraft.trim() || "id"}</code>)
              </span>
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="custom-mcp-label">
                Label
              </label>
              <input
                id="custom-mcp-label"
                name="custom_mcp_label"
                type="text"
                className="text-input"
                placeholder="Blender MCP"
                value={labelDraft}
                onChange={(e) => setLabelDraft(e.target.value)}
                disabled={saving}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="custom-mcp-command">
                Command
              </label>
              <input
                id="custom-mcp-command"
                name="custom_mcp_command"
                type="text"
                className="text-input"
                placeholder="uvx"
                value={commandDraft}
                onChange={(e) => setCommandDraft(e.target.value)}
                disabled={saving}
                required
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="custom-mcp-cwd">
                Working Directory (optional)
              </label>
              <input
                id="custom-mcp-cwd"
                name="custom_mcp_cwd"
                type="text"
                className="text-input"
                placeholder="/home/user/projects"
                value={cwdDraft}
                onChange={(e) => setCwdDraft(e.target.value)}
                disabled={saving}
              />
            </div>
          </div>

          <div className="form-field">
            <label className="field-label" htmlFor="custom-mcp-description">
              Description
            </label>
            <input
              id="custom-mcp-description"
              name="custom_mcp_description"
              type="text"
              className="text-input"
              placeholder="Local 3D scene modeling & inspection via Blender MCP"
              value={descDraft}
              onChange={(e) => setDescDraft(e.target.value)}
              disabled={saving}
            />
          </div>

          <div className="form-grid-2">
            <div className="form-field">
              <label className="field-label" htmlFor="custom-mcp-args">
                Arguments (one per line)
              </label>
              <textarea
                id="custom-mcp-args"
                name="custom_mcp_args"
                rows={3}
                className="text-input custom-mcp-args-textarea"
                placeholder={"blender-mcp\n--port\n9876"}
                value={argsDraft}
                onChange={(e) => setArgsDraft(e.target.value)}
                disabled={saving}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="custom-mcp-default-tier">
                Default Policy Tier
              </label>
              <select
                id="custom-mcp-default-tier"
                name="custom_mcp_default_tier"
                className="select-input"
                value={tierDraft}
                onChange={(e) => setTierDraft(e.target.value as CustomMcpDefaultTier)}
                disabled={saving}
              >
                <option value="tier_1_workspace_write">
                  Tier 1 — Approval Required (Recommended)
                </option>
                <option value="tier_0_read_only">
                  Tier 0 — Read-Only (Auto-Allow)
                </option>
                <option value="tier_3_external_send">
                  Tier 3 — External Send + PIN
                </option>
              </select>

              <div className="checkbox-stack custom-mcp-checkboxes">
                <label className="checkbox-row" htmlFor="custom-mcp-untrusted">
                  <input
                    id="custom-mcp-untrusted"
                    name="custom_mcp_untrusted"
                    type="checkbox"
                    checked={untrustedDraft}
                    onChange={(e) => setUntrustedDraft(e.target.checked)}
                    disabled={saving}
                  />
                  <span>Wrap outputs in untrusted prompt-injection boundaries</span>
                </label>

                <label className="checkbox-row" htmlFor="custom-mcp-enabled">
                  <input
                    id="custom-mcp-enabled"
                    name="custom_mcp_enabled"
                    type="checkbox"
                    checked={enabledDraft}
                    onChange={(e) => setEnabledDraft(e.target.checked)}
                    disabled={saving}
                  />
                  <span>Enabled (connect &amp; expose tools when daemon runs)</span>
                </label>
              </div>
            </div>
          </div>

          <div className="custom-mcp-env-box">
            <div className="custom-mcp-env-header">
              <span className="field-label">Write-Only Environment Secrets</span>
              <span className="muted-note">
                Stored encrypted/0600 on disk; existing secret values are never displayed.
              </span>
            </div>

            {formMode === "edit" && (existingEnvKeys.length > 0 || clearEnvKeys.length > 0) && (
              <div className="custom-mcp-env-chips">
                {existingEnvKeys.map((key) => (
                  <span key={key} className="attachment-chip">
                    <code>{key}</code>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove stored env key ${key}`}
                      onClick={() => handleRemoveExistingEnvKey(key)}
                      disabled={saving}
                    >
                      ×
                    </button>
                  </span>
                ))}
                {clearEnvKeys.map((key) => (
                  <span key={`clear-${key}`} className="custom-mcp-clear-chip">
                    <span>
                      Clear: <code>{key}</code>
                    </span>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Restore stored env key ${key}`}
                      onClick={() => handleRestoreExistingEnvKey(key)}
                      disabled={saving}
                    >
                      Undo
                    </button>
                  </span>
                ))}
              </div>
            )}

            {Object.keys(stagedEnv).length > 0 && (
              <div className="custom-mcp-env-chips">
                {Object.keys(stagedEnv).map((key) => (
                  <span key={`staged-${key}`} className="attachment-chip">
                    <code>{key}</code>
                    <span className="muted-note">staged</span>
                    <button
                      type="button"
                      className="attachment-chip-remove"
                      aria-label={`Remove staged env key ${key}`}
                      onClick={() => handleRemoveStagedEnvKey(key)}
                      disabled={saving}
                    >
                      ×
                    </button>
                  </span>
                ))}
              </div>
            )}

            <div className="custom-mcp-env-inputs">
              <div className="form-field">
                <label className="field-label" htmlFor="custom-mcp-env-key">
                  Env Key
                </label>
                <input
                  id="custom-mcp-env-key"
                  name="custom_mcp_env_key"
                  type="text"
                  className="text-input"
                  placeholder="BLENDER_API_KEY"
                  value={envKeyDraft}
                  onChange={(e) => setEnvKeyDraft(e.target.value)}
                  disabled={saving}
                />
              </div>

              <div className="form-field grow">
                <label className="field-label" htmlFor="custom-mcp-env-value">
                  Env Value (Write-Only)
                </label>
                <input
                  id="custom-mcp-env-value"
                  name="custom_mcp_env_value"
                  type="password"
                  autoComplete="off"
                  className="text-input"
                  placeholder="Enter secret value"
                  value={envValueDraft}
                  onChange={(e) => setEnvValueDraft(e.target.value)}
                  disabled={saving}
                />
              </div>

              <button
                type="button"
                className="btn-ghost"
                onClick={handleStageEnvVar}
                disabled={saving}
              >
                Add Env Var
              </button>
            </div>
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving
                ? "Saving..."
                : formMode === "create"
                  ? "Save Custom MCP"
                  : "Update Custom MCP"}
            </button>
            <button type="button" className="btn-ghost" onClick={resetForm} disabled={saving}>
              Cancel
            </button>
          </div>
        </form>
      )}

      <div className="custom-mcp-subsection">
        <h3 className="custom-mcp-subheading">Custom Local Stdio MCP Servers</h3>
        {loading && !data ? (
          <p className="muted-note">Loading external &amp; custom MCP servers...</p>
        ) : customServers.length === 0 ? (
          <div className="custom-mcp-empty">
            <p className="muted-note">
              No custom local stdio MCP servers configured yet. Register local MCPs like Blender (
              <code>uvx blender-mcp</code>) with automatic <strong>Tier 1 (Approval Required)</strong>{" "}
              safety and <code>@&lt;id&gt;</code> mention discovery in the Console.
            </p>
          </div>
        ) : (
          <div className="custom-mcp-list">
            {customServers.map((srv) => {
              const statusMeta = getCustomStatusMeta(srv);
              const isBusy = busyServerId === srv.id;
              const isConfirmingDelete = confirmDeleteId === srv.id;
              const commandPreview = [srv.command, ...srv.args].join(" ");
              return (
                <article key={srv.id} className="custom-mcp-card">
                  <div className="custom-mcp-card-top">
                    <div className="custom-mcp-title-group">
                      <span className="pill pill-mcp">@{srv.id}</span>
                      <strong>{srv.label}</strong>
                      <span className={statusMeta.className}>{statusMeta.label}</span>
                      <span className={getTierBadgeClass(srv.default_tier)}>
                        {formatTierLabel(srv.default_tier)}
                      </span>
                      <span className={srv.untrusted_output ? "pill pill-ok" : "pill pill-neutral"}>
                        Untrusted Shield: {srv.untrusted_output ? "ON" : "OFF"}
                      </span>
                    </div>

                    <div className="custom-mcp-actions">
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`${srv.enabled ? "Disable" : "Enable"} ${srv.id}`}
                        disabled={isBusy}
                        onClick={() => void handleToggleEnabled(srv)}
                      >
                        {srv.enabled ? "Disable" : "Enable"}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Reload ${srv.id}`}
                        disabled={isBusy}
                        onClick={() => void handleReloadServer(srv)}
                      >
                        Reload
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Edit ${srv.id}`}
                        disabled={isBusy}
                        onClick={() => openEditForm(srv)}
                      >
                        Edit
                      </button>
                      {isConfirmingDelete ? (
                        <span className="session-confirm-row">
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            aria-label={`Confirm delete ${srv.id}`}
                            disabled={isBusy}
                            onClick={() => void handleConfirmDelete(srv.id)}
                          >
                            Confirm
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            aria-label={`Cancel delete ${srv.id}`}
                            disabled={isBusy}
                            onClick={() => setConfirmDeleteId(null)}
                          >
                            Cancel
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          aria-label={`Delete ${srv.id}`}
                          disabled={isBusy}
                          onClick={() => setConfirmDeleteId(srv.id)}
                        >
                          Delete
                        </button>
                      )}
                    </div>
                  </div>

                  {srv.description && <div className="custom-mcp-desc">{srv.description}</div>}

                  <div className="custom-mcp-meta-row">
                    <span className="muted-note">Command:</span>
                    <code className="custom-mcp-cmd-code">{commandPreview}</code>
                    {srv.cwd && (
                      <>
                        <span className="muted-note">CWD:</span>
                        <code className="tool-name">{srv.cwd}</code>
                      </>
                    )}
                  </div>

                  {srv.env_keys.length > 0 && (
                    <div className="custom-mcp-env-chips">
                      <span className="muted-note">Env Keys:</span>
                      {srv.env_keys.map((key) => (
                        <span key={key} className="tag-chip">
                          <code>{key}</code>
                        </span>
                      ))}
                    </div>
                  )}

                  {srv.last_error && (
                    <div className="status-banner status-err" role="alert">
                      Spawn Error: {srv.last_error}
                    </div>
                  )}

                  {srv.tools.length > 0 && (
                    <details className="custom-mcp-tools-details">
                      <summary>Discovered Tools ({srv.tools.length})</summary>
                      <div className="custom-mcp-tools-chips">
                        {srv.tools.map((toolName) => (
                          <code key={toolName} className="tag-chip">
                            {srv.id}.{toolName}
                          </code>
                        ))}
                      </div>
                    </details>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
}
