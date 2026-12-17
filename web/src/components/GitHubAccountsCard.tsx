import { useCallback, useEffect, useState, type FormEvent } from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  GitHubAccountItem,
  GitHubMcpStatusResponse,
  GitHubTokenType,
} from "../types";

interface GitHubAccountsCardProps {
  client: DaemonApiClient;
  onMcpsChanged?: () => void;
  onStatusLoaded?: (status: GitHubMcpStatusResponse) => void;
}

function formatTokenType(tokenType: GitHubTokenType): string {
  switch (tokenType) {
    case "pat_fine_grained":
      return "Fine-Grained PAT";
    case "pat_classic":
      return "Classic PAT";
    case "gh_cli":
      return "gh CLI";
    case "oauth":
      return "OAuth";
    default:
      return "Token";
  }
}

function getHealthBadge(acct: GitHubAccountItem): { label: string; className: string } {
  if (acct.health === "needs_reauth") {
    return { label: "Needs Re-auth", className: "pill pill-amber" };
  }
  if (acct.health === "error") {
    return { label: "Error", className: "pill pill-err" };
  }
  return { label: "Active", className: "pill pill-ok" };
}

export function GitHubAccountsCard({
  client,
  onMcpsChanged,
  onStatusLoaded,
}: GitHubAccountsCardProps) {
  const [status, setStatus] = useState<GitHubMcpStatusResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [addFormOpen, setAddFormOpen] = useState(false);
  const [addMode, setAddMode] = useState<"pat" | "gh">("pat");
  const [addId, setAddId] = useState("");
  const [addName, setAddName] = useState("");
  const [patTokenDraft, setPatTokenDraft] = useState("");
  const [adding, setAdding] = useState(false);

  const [busyAccountId, setBusyAccountId] = useState<string | null>(null);
  const [editingAccountId, setEditingAccountId] = useState<string | null>(null);
  const [editNameDraft, setEditNameDraft] = useState("");

  const [swapAccountId, setSwapAccountId] = useState<string | null>(null);
  const [swapTokenDraft, setSwapTokenDraft] = useState("");

  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await client.getGitHubMcpStatus();
      setStatus(res);
      onStatusLoaded?.(res);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [client, onStatusLoaded]);

  useEffect(() => {
    void loadStatus();
  }, [loadStatus]);

  const handleAddAccount = async (event: FormEvent) => {
    event.preventDefault();
    setNotice(null);
    setErrorMsg(null);

    const cleanId = addId.trim() || undefined;
    const cleanName = addName.trim() || undefined;

    if (addMode === "pat") {
      const submittedToken = patTokenDraft.trim();
      setPatTokenDraft("");
      if (!submittedToken) {
        setErrorMsg("Enter a GitHub Personal Access Token.");
        return;
      }
      setAdding(true);
      try {
        const created = await client.connectGitHubPat({
          ...(cleanId ? { id: cleanId } : {}),
          ...(cleanName ? { name: cleanName } : {}),
          token: submittedToken,
        });
        setAddFormOpen(false);
        setAddId("");
        setAddName("");
        setNotice(`Connected GitHub account @${created.username} (${created.id}).`);
        await loadStatus();
        onMcpsChanged?.();
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      } finally {
        setAdding(false);
      }
      return;
    }

    setAdding(true);
    try {
      const imported = await client.importGitHubFromGh({
        ...(cleanId ? { id: cleanId } : {}),
        ...(cleanName ? { name: cleanName } : {}),
      });
      setAddFormOpen(false);
      setAddId("");
      setAddName("");
      setNotice(`Imported GitHub account @${imported.username} (${imported.id}) from gh CLI.`);
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setAdding(false);
    }
  };

  const handleSaveRename = async (accountId: string) => {
    const trimmed = editNameDraft.trim();
    if (!trimmed) {
      setErrorMsg("Account name cannot be empty.");
      return;
    }
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateGitHubAccount(accountId, { name: trimmed });
      setEditingAccountId(null);
      setEditNameDraft("");
      setNotice(`Renamed GitHub account ${accountId}.`);
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const handleUpdateAccount = async (
    accountId: string,
    patch: {
      is_default?: boolean;
      enabled?: boolean;
      allow_writes?: boolean;
    },
    successMsg: string,
  ) => {
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateGitHubAccount(accountId, patch);
      setNotice(successMsg);
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const handleSwapPat = async (event: FormEvent, accountId: string) => {
    event.preventDefault();
    const submittedToken = swapTokenDraft.trim();
    setSwapTokenDraft("");
    if (!submittedToken) {
      setErrorMsg("Enter a replacement GitHub token.");
      return;
    }
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.swapGitHubToken(accountId, { token: submittedToken });
      setSwapAccountId(null);
      setNotice(`Rotated token for GitHub account ${updated.id} (@${updated.username}).`);
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const handleSwapFromGh = async (accountId: string) => {
    setSwapTokenDraft("");
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      const updated = await client.swapGitHubToken(accountId, { from_gh: true });
      setSwapAccountId(null);
      setNotice(`Updated ${updated.id} (@${updated.username}) from gh CLI.`);
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const handleTestAccount = async (accountId: string) => {
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.testGitHubAccount(accountId);
      if (res.ok) {
        setNotice(`@${accountId}: ${res.message}`);
      } else {
        setErrorMsg(`@${accountId}: ${res.message}`);
      }
      await loadStatus();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const handleConfirmDelete = async (accountId: string) => {
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteGitHubAccount(accountId);
      setConfirmDeleteId(null);
      setNotice(`Removed GitHub account ${accountId}.`);
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const ghCliAvailable = status?.gh_cli_available === true;
  const accounts = status?.accounts ?? [];

  return (
    <section className="panel-card" aria-label="GitHub Multi-Account">
      <div className="panel-header-row">
        <div className="connector-card-title">
          <div className="connector-title-line">
            <span className="pill pill-mcp">@github</span>
            <h2 className="panel-title">GitHub Accounts</h2>
            <span className={`pill ${status?.connected ? "pill-ok" : "pill-neutral"}`}>
              {status?.connected
                ? `Connected · ${status.tool_count} tools`
                : `${accounts.length} account(s)`}
            </span>
            {ghCliAvailable && <span className="pill pill-ok">gh CLI Detected</span>}
          </div>
          <p className="page-subtitle">
            Connect multiple GitHub identities using Fine-Grained / Classic PATs or import directly
            from <code>gh</code> CLI with inline token rotation and Read-Only defaults.
          </p>
        </div>

        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadStatus()}
            disabled={loading || adding}
          >
            Refresh
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => {
              setNotice(null);
              setErrorMsg(null);
              setAddFormOpen((prev) => !prev);
            }}
          >
            {addFormOpen ? "Close Form" : "+ Add GitHub Account"}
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

      {addFormOpen && (
        <form
          className="custom-mcp-form"
          aria-label="Add GitHub Account Form"
          onSubmit={(e) => void handleAddAccount(e)}
        >
          <div className="panel-header-row">
            <h3 className="custom-mcp-subheading">Connect GitHub Account</h3>
            <div className="layer-tabs" role="tablist" aria-label="GitHub connection mode">
              <button
                type="button"
                role="tab"
                aria-selected={addMode === "pat"}
                className={addMode === "pat" ? "layer-tab active" : "layer-tab"}
                onClick={() => setAddMode("pat")}
              >
                Personal Access Token
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={addMode === "gh"}
                className={addMode === "gh" ? "layer-tab active" : "layer-tab"}
                disabled={!ghCliAvailable}
                onClick={() => {
                  setPatTokenDraft("");
                  setAddMode("gh");
                }}
              >
                Import from gh CLI
              </button>
            </div>
          </div>

          <div className="form-grid-2">
            <div className="form-field">
              <label className="field-label" htmlFor="github-add-id">
                Account Slug ID (optional)
              </label>
              <input
                id="github-add-id"
                name="github_add_id"
                type="text"
                className="text-input"
                placeholder="personal"
                value={addId}
                onChange={(e) => setAddId(e.target.value)}
                disabled={adding}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="github-add-name">
                Display Name
              </label>
              <input
                id="github-add-name"
                name="github_add_name"
                type="text"
                className="text-input"
                placeholder="Personal GitHub"
                value={addName}
                onChange={(e) => setAddName(e.target.value)}
                disabled={adding}
              />
            </div>
          </div>

          {addMode === "pat" ? (
            <div className="form-field">
              <label className="field-label" htmlFor="github-add-token">
                GitHub Personal Access Token (Write-Only)
              </label>
              <input
                id="github-add-token"
                name="github_add_token"
                type="password"
                autoComplete="off"
                className="text-input"
                placeholder="github_pat_... or ghp_..."
                value={patTokenDraft}
                onChange={(e) => setPatTokenDraft(e.target.value)}
                disabled={adding}
              />
              <span className="muted-note">
                Stored with 0600 permissions under <code>runtime/credentials/</code> and cleared
                from UI memory immediately on submit.
              </span>
            </div>
          ) : (
            <p className="muted-note">
              Imports the active token from <code>gh auth token</code> and verifies the GitHub
              identity live.
            </p>
          )}

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={adding}>
              {adding
                ? "Connecting..."
                : addMode === "pat"
                  ? "Connect GitHub PAT"
                  : "Import from gh CLI"}
            </button>
            <button
              type="button"
              className="btn-ghost"
              disabled={adding}
              onClick={() => {
                setPatTokenDraft("");
                setAddFormOpen(false);
              }}
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      {loading && !status ? (
        <p className="muted-note">Loading GitHub accounts...</p>
      ) : accounts.length === 0 ? (
        <div className="custom-mcp-empty">
          <p className="muted-note">
            No GitHub accounts connected yet. Add a Fine-Grained / Classic PAT or import from{" "}
            <code>gh</code> CLI.
          </p>
        </div>
      ) : (
        <div className="connector-accounts-list">
          {accounts.map((acct) => {
            const healthMeta = getHealthBadge(acct);
            const isBusy = busyAccountId === acct.id;
            const isEditingName = editingAccountId === acct.id;
            const isSwapping = swapAccountId === acct.id;
            const isConfirmingDelete = confirmDeleteId === acct.id;

            return (
              <article key={acct.id} className="connector-account-row">
                <div className="connector-account-top">
                  <div className="connector-title-line">
                    <span className="pill pill-mcp">{acct.id}</span>
                    {isEditingName ? (
                      <form
                        className="inline-rename-form"
                        onSubmit={(e) => {
                          e.preventDefault();
                          void handleSaveRename(acct.id);
                        }}
                      >
                        <label className="sr-only" htmlFor={`github-acct-name-${acct.id}`}>
                          Rename GitHub account {acct.id}
                        </label>
                        <input
                          id={`github-acct-name-${acct.id}`}
                          name={`github_acct_name_${acct.id}`}
                          type="text"
                          className="text-input inline-rename-input"
                          value={editNameDraft}
                          onChange={(e) => setEditNameDraft(e.target.value)}
                          disabled={isBusy}
                        />
                        <button type="submit" className="btn-primary btn-xs" disabled={isBusy}>
                          Save
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          disabled={isBusy}
                          onClick={() => {
                            setEditingAccountId(null);
                            setEditNameDraft("");
                          }}
                        >
                          Cancel
                        </button>
                      </form>
                    ) : (
                      <>
                        <strong>{acct.name}</strong>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-label={`Edit name for GitHub ${acct.id}`}
                          disabled={isBusy}
                          onClick={() => {
                            setEditingAccountId(acct.id);
                            setEditNameDraft(acct.name);
                          }}
                        >
                          Edit
                        </button>
                      </>
                    )}
                    <span className="muted-note">
                      @{acct.username}
                      {acct.display_name ? ` (${acct.display_name})` : ""}
                    </span>
                    <span className="pill pill-neutral">{formatTokenType(acct.token_type)}</span>
                    {acct.is_default ? (
                      <span className="pill pill-ok">Default</span>
                    ) : (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Set Default GitHub ${acct.id}`}
                        disabled={isBusy}
                        onClick={() =>
                          void handleUpdateAccount(
                            acct.id,
                            { is_default: true },
                            `Set ${acct.id} as default GitHub account.`,
                          )
                        }
                      >
                        Set Default
                      </button>
                    )}
                    <span className={healthMeta.className}>{healthMeta.label}</span>
                    {!acct.enabled && <span className="pill pill-neutral">Paused</span>}
                    <span className={`pill ${acct.allow_writes ? "pill-amber" : "pill-ok"}`}>
                      {acct.allow_writes ? "Allow Writes" : "Read-Only"}
                    </span>
                  </div>

                  <div className="connector-actions-row">
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`${acct.enabled ? "Pause" : "Resume"} GitHub ${acct.id}`}
                      disabled={isBusy}
                      onClick={() =>
                        void handleUpdateAccount(
                          acct.id,
                          { enabled: !acct.enabled },
                          `${acct.enabled ? "Paused" : "Resumed"} GitHub account ${acct.id}.`,
                        )
                      }
                    >
                      {acct.enabled ? "Pause" : "Resume"}
                    </button>

                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Toggle writes for GitHub ${acct.id}`}
                      disabled={isBusy}
                      onClick={() =>
                        void handleUpdateAccount(
                          acct.id,
                          { allow_writes: !acct.allow_writes },
                          `${acct.allow_writes ? "Set Read-Only" : "Allowed writes"} for GitHub account ${acct.id}.`,
                        )
                      }
                    >
                      {acct.allow_writes ? "Set Read-Only" : "Allow Writes"}
                    </button>

                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Swap Token GitHub ${acct.id}`}
                      disabled={isBusy}
                      onClick={() => {
                        setSwapTokenDraft("");
                        setSwapAccountId((prev) => (prev === acct.id ? null : acct.id));
                      }}
                    >
                      Swap Token
                    </button>

                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Test Connection GitHub ${acct.id}`}
                      disabled={isBusy}
                      onClick={() => void handleTestAccount(acct.id)}
                    >
                      Test Connection
                    </button>

                    {isConfirmingDelete ? (
                      <span className="session-confirm-row">
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          aria-label={`Confirm remove GitHub ${acct.id}`}
                          disabled={isBusy}
                          onClick={() => void handleConfirmDelete(acct.id)}
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-label={`Cancel remove GitHub ${acct.id}`}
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
                        aria-label={`Remove GitHub ${acct.id}`}
                        disabled={isBusy}
                        onClick={() => setConfirmDeleteId(acct.id)}
                      >
                        Remove
                      </button>
                    )}
                  </div>
                </div>

                {acct.scopes.length > 0 && (
                  <div className="custom-mcp-env-chips">
                    <span className="muted-note">Scopes:</span>
                    {acct.scopes.map((scope) => (
                      <span key={scope} className="tag-chip">
                        <code>{scope}</code>
                      </span>
                    ))}
                  </div>
                )}

                {isSwapping && (
                  <form
                    className="connector-inline-form"
                    aria-label={`Swap Token Form ${acct.id}`}
                    onSubmit={(e) => void handleSwapPat(e, acct.id)}
                  >
                    <div className="custom-mcp-env-inputs">
                      <div className="form-field grow">
                        <label className="field-label" htmlFor={`github-swap-token-${acct.id}`}>
                          New PAT for @{acct.username}
                        </label>
                        <input
                          id={`github-swap-token-${acct.id}`}
                          name={`github_swap_token_${acct.id}`}
                          type="password"
                          autoComplete="off"
                          className="text-input"
                          placeholder="github_pat_... or ghp_..."
                          value={swapTokenDraft}
                          onChange={(e) => setSwapTokenDraft(e.target.value)}
                          disabled={isBusy}
                        />
                      </div>
                      <button type="submit" className="btn-primary btn-xs" disabled={isBusy}>
                        Rotate PAT
                      </button>
                      {ghCliAvailable && (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          disabled={isBusy}
                          onClick={() => void handleSwapFromGh(acct.id)}
                        >
                          Import from gh CLI
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => {
                          setSwapTokenDraft("");
                          setSwapAccountId(null);
                        }}
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                )}

                {acct.allow_writes && (
                  <div className="status-banner status-warn">
                    Writes enabled for this account — global Tier 3 External Sends kill-switch and
                    Step-Up Send PIN still apply before any comment/PR write executes.
                  </div>
                )}

                {acct.last_error && (
                  <div className="status-banner status-err" role="alert">
                    {acct.last_error}
                  </div>
                )}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
