import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
} from "react";

import { DaemonApiClient } from "../lib/api";
import type {
  GoogleAccountItem,
  GoogleMcpStatusResponse,
  GoogleServicesConfig,
  StartGoogleOAuthResponse,
} from "../types";

interface GoogleAccountsCardProps {
  client: DaemonApiClient;
  onMcpsChanged?: () => void;
  onStatusLoaded?: (status: GoogleMcpStatusResponse) => void;
}

const DEFAULT_SERVICES: GoogleServicesConfig = {
  gmail: true,
  calendar: true,
  drive: true,
};

const SERVICE_LIST: Array<{ key: keyof GoogleServicesConfig; label: string }> = [
  { key: "gmail", label: "Gmail" },
  { key: "calendar", label: "Calendar" },
  { key: "drive", label: "Drive" },
];

function getHealthBadge(acct: GoogleAccountItem): { label: string; className: string } {
  if (acct.needs_reauth || acct.health === "needs_reauth") {
    return { label: "Needs Re-auth", className: "pill pill-amber" };
  }
  if (acct.health === "error") {
    return { label: "Error", className: "pill pill-err" };
  }
  return { label: "Active", className: "pill pill-ok" };
}

export function GoogleAccountsCard({
  client,
  onMcpsChanged,
  onStatusLoaded,
}: GoogleAccountsCardProps) {
  const [status, setStatus] = useState<GoogleMcpStatusResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [oauthSettingsOpen, setOauthSettingsOpen] = useState(false);
  const [secretPasteOpen, setSecretPasteOpen] = useState(false);
  const [secretJsonDraft, setSecretJsonDraft] = useState("");
  const [secretBusy, setSecretBusy] = useState(false);
  const [confirmRemoveSecret, setConfirmRemoveSecret] = useState(false);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [addFormOpen, setAddFormOpen] = useState(false);
  const [addId, setAddId] = useState("");
  const [addName, setAddName] = useState("");
  const [addServices, setAddServices] = useState<GoogleServicesConfig>({ ...DEFAULT_SERVICES });
  const [startingOAuth, setStartingOAuth] = useState(false);

  const [oauthSession, setOauthSession] = useState<StartGoogleOAuthResponse | null>(null);
  const [oauthStateText, setOauthStateText] = useState<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);

  const [busyAccountId, setBusyAccountId] = useState<string | null>(null);
  const [editingAccountId, setEditingAccountId] = useState<string | null>(null);
  const [editNameDraft, setEditNameDraft] = useState("");

  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [revokeOnDelete, setRevokeOnDelete] = useState<Record<string, boolean>>({});

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => stopPolling(), [stopPolling]);

  useEffect(() => {
    if (!oauthSettingsOpen) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOauthSettingsOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [oauthSettingsOpen]);

  const loadStatus = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const res = await client.getGoogleMcpStatus();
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

  const startPollingOAuth = useCallback(
    (session: StartGoogleOAuthResponse) => {
      stopPolling();
      setOauthSession(session);
      setOauthStateText("Waiting for Google consent…");

      const pollOnce = async () => {
        try {
          const snap = await client.getGoogleOAuthStatus(session.session_id);
          if (snap.status === "pending") {
            return;
          }
          stopPolling();
          setOauthSession(null);
          setOauthStateText(null);

          if (snap.status === "completed") {
            setAddFormOpen(false);
            setAddId("");
            setAddName("");
            setAddServices({ ...DEFAULT_SERVICES });
            const acctLabel = snap.account?.email || snap.account_id || "Google account";
            setNotice(`Connected Google account ${acctLabel}.`);
            await loadStatus();
            onMcpsChanged?.();
          } else {
            setErrorMsg(
              snap.error ||
              (snap.status === "expired"
                ? "Google OAuth session expired before consent completed."
                : "Google OAuth flow failed."),
            );
          }
        } catch (err) {
          stopPolling();
          setOauthSession(null);
          setOauthStateText(null);
          setErrorMsg(err instanceof Error ? err.message : String(err));
        }
      };

      pollTimerRef.current = window.setInterval(() => {
        void pollOnce();
      }, 1500);
    },
    [client, loadStatus, onMcpsChanged, stopPolling],
  );

  const handleFileUpload = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) {
      return;
    }
    setSecretBusy(true);
    setNotice(null);
    setErrorMsg(null);
    setConfirmRemoveSecret(false);
    try {
      const updated = await client.uploadGoogleClientSecret(file);
      setStatus(updated);
      onStatusLoaded?.(updated);
      setNotice(
        updated.client_id_hint
          ? `Uploaded google_client_secret.json (${updated.client_id_hint}).`
          : "Uploaded google_client_secret.json.",
      );
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSecretBusy(false);
      if (fileInputRef.current) {
        fileInputRef.current.value = "";
      }
    }
  };

  const handlePasteSecretSubmit = async (event: FormEvent) => {
    event.preventDefault();
    const raw = secretJsonDraft.trim();
    if (!raw) {
      setErrorMsg("Paste the contents of google_client_secret.json first.");
      return;
    }
    setSecretJsonDraft("");
    setSecretBusy(true);
    setNotice(null);
    setErrorMsg(null);
    setConfirmRemoveSecret(false);
    try {
      const updated = await client.uploadGoogleClientSecret({ raw_json: raw });
      setStatus(updated);
      onStatusLoaded?.(updated);
      setSecretPasteOpen(false);
      setNotice(
        updated.client_id_hint
          ? `Saved Desktop OAuth client secret (${updated.client_id_hint}).`
          : "Saved Desktop OAuth client secret.",
      );
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSecretBusy(false);
    }
  };

  const handleConfirmDeleteSecret = async () => {
    setSecretBusy(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.deleteGoogleClientSecret();
      setConfirmRemoveSecret(false);
      setAddFormOpen(false);
      setNotice("Removed google_client_secret.json.");
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setSecretBusy(false);
    }
  };

  const launchOAuthFlow = async (payload: {
    account_id?: string;
    name?: string;
    services: GoogleServicesConfig;
  }) => {
    setStartingOAuth(true);
    setNotice(null);
    setErrorMsg(null);
    try {
      const started = await client.startGoogleOAuth({
        ...(payload.account_id ? { account_id: payload.account_id } : {}),
        ...(payload.name ? { name: payload.name } : {}),
        services: payload.services,
      });
      if (typeof window !== "undefined" && typeof window.open === "function") {
        window.open(started.auth_url, "_blank", "noopener,noreferrer");
      }
      startPollingOAuth(started);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setStartingOAuth(false);
    }
  };

  const handleStartAddAccount = async (event: FormEvent) => {
    event.preventDefault();
    await launchOAuthFlow({
      account_id: addId.trim() || undefined,
      name: addName.trim() || undefined,
      services: addServices,
    });
  };

  const handleCancelOAuth = () => {
    stopPolling();
    setOauthSession(null);
    setOauthStateText(null);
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
      await client.updateGoogleAccount(accountId, { name: trimmed });
      setEditingAccountId(null);
      setEditNameDraft("");
      setNotice(`Renamed Google account @${accountId}.`);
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
      services?: Partial<GoogleServicesConfig>;
    },
    successMsg: string,
  ) => {
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      await client.updateGoogleAccount(accountId, patch);
      setNotice(successMsg);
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
      const res = await client.testGoogleAccount(accountId);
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

  const handleConfirmDeleteAccount = async (accountId: string) => {
    const revoke = revokeOnDelete[accountId] ?? true;
    setBusyAccountId(accountId);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.deleteGoogleAccount(accountId, revoke);
      setConfirmDeleteId(null);
      setNotice(
        `Removed Google account ${accountId}${res.revoked ? " and revoked token with Google" : ""}.`,
      );
      await loadStatus();
      onMcpsChanged?.();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAccountId(null);
    }
  };

  const secretConfigured = status?.client_secret_configured === true;
  const accounts = status?.accounts ?? [];

  return (
    <section className="panel-card" aria-label="Google Workspace Multi-Account">
      <div className="panel-header-row">
        <div className="connector-card-title">
          <div className="connector-title-line">
            <span className="pill pill-mcp">@google</span>
            <h2 className="panel-title">Google Workspace Accounts</h2>
            <span className={`pill ${status?.connected ? "pill-ok" : "pill-neutral"}`}>
              {status?.connected
                ? `Connected · ${status.tool_count} tools`
                : `${accounts.length} account(s)`}
            </span>
          </div>
          <p className="page-subtitle">
            Connect multiple Gmail, Calendar, and Drive accounts via localhost PKCE OAuth with
            per-account Read-Only / Allow Writes and service scopes.
          </p>
        </div>

        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => setOauthSettingsOpen(true)}
            disabled={secretBusy}
          >
            OAuth Settings
          </button>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void loadStatus()}
            disabled={loading || secretBusy}
          >
            Refresh
          </button>
          <button
            type="button"
            className="btn-primary"
            disabled={!secretConfigured || startingOAuth}
            onClick={() => {
              setErrorMsg(null);
              setNotice(null);
              setAddFormOpen((prev) => !prev);
            }}
          >
            {addFormOpen ? "Close Form" : "+ Add Google Account"}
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

      {!secretConfigured && (
        <div className="status-banner status-warn" role="status">
          Desktop OAuth client secret not configured yet. Click <strong>OAuth Settings</strong> to
          upload or paste <code>google_client_secret.json</code>.
        </div>
      )}

      {/* OAuth Settings Modal */}
      {oauthSettingsOpen && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) {
              setOauthSettingsOpen(false);
            }
          }}
        >
          <div
            className="modal-dialog"
            role="dialog"
            aria-modal="true"
            aria-label="Google OAuth Settings"
          >
            <div className="modal-header">
              <div>
                <h3 className="modal-title">OAuth Settings</h3>
                <p className="settings-row-desc">
                  Manage your Desktop OAuth client secret (<code>google_client_secret.json</code>).
                </p>
              </div>
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setOauthSettingsOpen(false)}
              >
                Close
              </button>
            </div>
            <div className="modal-body">
              <div className="connector-subpanel-top">
                <div className="connector-title-line">
                  <strong>Desktop OAuth Client Secret</strong>
                  <span className={`pill ${secretConfigured ? "pill-ok" : "pill-amber"}`}>
                    {secretConfigured
                      ? `Desktop OAuth Configured · ${status?.client_id_hint ?? "active"}`
                      : "Not Configured"}
                  </span>
                </div>
              </div>

              <div className="connector-actions-row">
                <label
                  className="btn-ghost btn-xs file-upload-btn"
                  htmlFor="google-client-secret-file"
                >
                  {secretConfigured ? "Replace JSON File" : "Upload JSON File"}
                </label>
                <input
                  ref={fileInputRef}
                  id="google-client-secret-file"
                  name="google_client_secret_file"
                  type="file"
                  accept=".json,application/json"
                  className="sr-only"
                  disabled={secretBusy}
                  onChange={(e) => void handleFileUpload(e)}
                />

                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => setSecretPasteOpen((prev) => !prev)}
                  disabled={secretBusy}
                >
                  {secretPasteOpen ? "Hide Paste JSON" : "Paste Raw JSON"}
                </button>

                {secretConfigured &&
                  (confirmRemoveSecret ? (
                    <span className="session-confirm-row">
                      <button
                        type="button"
                        className="btn-deny btn-xs"
                        disabled={secretBusy}
                        onClick={() => void handleConfirmDeleteSecret()}
                      >
                        Confirm Remove
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={secretBusy}
                        onClick={() => setConfirmRemoveSecret(false)}
                      >
                        Cancel
                      </button>
                    </span>
                  ) : (
                    <button
                      type="button"
                      className="btn-deny btn-xs"
                      disabled={secretBusy}
                      onClick={() => setConfirmRemoveSecret(true)}
                    >
                      Remove Secret
                    </button>
                  ))}
              </div>

              {!secretConfigured && (
                <p className="muted-note">
                  Upload a Google Cloud Console <strong>Desktop app</strong> OAuth client JSON file
                  (or paste its JSON) to enable <strong>+ Add Google Account</strong>.
                </p>
              )}

              {secretPasteOpen && (
                <form
                  className="connector-inline-form"
                  aria-label="Paste Google Client Secret JSON"
                  onSubmit={(e) => void handlePasteSecretSubmit(e)}
                >
                  <div className="form-field">
                    <label className="field-label" htmlFor="google-client-secret-json">
                      Paste google_client_secret.json
                    </label>
                    <textarea
                      id="google-client-secret-json"
                      name="google_client_secret_json"
                      rows={4}
                      className="text-input custom-mcp-args-textarea"
                      placeholder='{"installed":{"client_id":"...","client_secret":"..."}}'
                      value={secretJsonDraft}
                      onChange={(e) => setSecretJsonDraft(e.target.value)}
                      disabled={secretBusy}
                    />
                  </div>
                  <div className="form-actions">
                    <button type="submit" className="btn-primary btn-xs" disabled={secretBusy}>
                      {secretBusy ? "Saving..." : "Save Client Secret"}
                    </button>
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      onClick={() => {
                        setSecretJsonDraft("");
                        setSecretPasteOpen(false);
                      }}
                      disabled={secretBusy}
                    >
                      Cancel
                    </button>
                  </div>
                </form>
              )}
            </div>
          </div>
        </div>
      )}

      {/* Active OAuth Waiting Banner */}
      {oauthSession && oauthStateText && (
        <div className="status-banner status-warn oauth-waiting-banner" role="status">
          <div className="oauth-waiting-info">
            <strong>{oauthStateText}</strong>
            <span>
              Complete consent in the opened Google tab, or{" "}
              <a href={oauthSession.auth_url} target="_blank" rel="noopener noreferrer">
                open consent link
              </a>
              .
            </span>
          </div>
          <button type="button" className="btn-ghost btn-xs" onClick={handleCancelOAuth}>
            Cancel
          </button>
        </div>
      )}

      {/* + Add Google Account Form */}
      {addFormOpen && secretConfigured && (
        <form
          className="custom-mcp-form"
          aria-label="Add Google Account Form"
          onSubmit={(e) => void handleStartAddAccount(e)}
        >
          <div className="panel-header-row">
            <h3 className="custom-mcp-subheading">Connect Google Account (PKCE OAuth)</h3>
            <button
              type="button"
              className="btn-ghost btn-xs"
              onClick={() => setAddFormOpen(false)}
              disabled={startingOAuth}
            >
              Cancel
            </button>
          </div>

          <div className="form-grid-2">
            <div className="form-field">
              <label className="field-label" htmlFor="google-add-id">
                Account Slug ID (optional)
              </label>
              <input
                id="google-add-id"
                name="google_add_id"
                type="text"
                className="text-input"
                placeholder="personal"
                value={addId}
                onChange={(e) => setAddId(e.target.value)}
                disabled={startingOAuth}
              />
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="google-add-name">
                Display Name
              </label>
              <input
                id="google-add-name"
                name="google_add_name"
                type="text"
                className="text-input"
                placeholder="Personal Gmail"
                value={addName}
                onChange={(e) => setAddName(e.target.value)}
                disabled={startingOAuth}
              />
            </div>
          </div>

          <div className="service-checkbox-row">
            <span className="field-label">Enabled Services:</span>
            {SERVICE_LIST.map(({ key, label }) => (
              <label
                key={key}
                className="checkbox-row"
                htmlFor={`google-add-svc-${key}`}
              >
                <input
                  id={`google-add-svc-${key}`}
                  name={`google_add_svc_${key}`}
                  type="checkbox"
                  checked={addServices[key]}
                  onChange={(e) =>
                    setAddServices((prev) => ({ ...prev, [key]: e.target.checked }))
                  }
                  disabled={startingOAuth}
                />
                <span>{label}</span>
              </label>
            ))}
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={startingOAuth}>
              {startingOAuth ? "Starting OAuth..." : "Connect with Google"}
            </button>
          </div>
        </form>
      )}

      {/* Connected Accounts List */}
      {loading && !status ? (
        <p className="muted-note">Loading Google Workspace accounts...</p>
      ) : accounts.length === 0 ? (
        <div className="custom-mcp-empty">
          <p className="muted-note">
            No Google accounts connected yet. Connect one or more accounts (e.g.{" "}
            <code>personal</code>, <code>college</code>) with independent Read-Only and service
            controls.
          </p>
        </div>
      ) : (
        <div className="connector-accounts-list">
          {accounts.map((acct) => {
            const healthMeta = getHealthBadge(acct);
            const isBusy = busyAccountId === acct.id;
            const isEditingName = editingAccountId === acct.id;
            const isConfirmingDelete = confirmDeleteId === acct.id;
            const revokeChecked = revokeOnDelete[acct.id] ?? true;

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
                        <label className="sr-only" htmlFor={`google-acct-name-${acct.id}`}>
                          Rename Google account {acct.id}
                        </label>
                        <input
                          id={`google-acct-name-${acct.id}`}
                          name={`google_acct_name_${acct.id}`}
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
                          aria-label={`Edit name for Google ${acct.id}`}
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
                    <span className="muted-note">{acct.email}</span>
                    {acct.is_default ? (
                      <span className="pill pill-ok">Default</span>
                    ) : (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        aria-label={`Set Default Google ${acct.id}`}
                        disabled={isBusy}
                        onClick={() =>
                          void handleUpdateAccount(
                            acct.id,
                            { is_default: true },
                            `Set ${acct.id} as default Google account.`,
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
                      aria-label={`${acct.enabled ? "Pause" : "Resume"} Google ${acct.id}`}
                      disabled={isBusy}
                      onClick={() =>
                        void handleUpdateAccount(
                          acct.id,
                          { enabled: !acct.enabled },
                          `${acct.enabled ? "Paused" : "Resumed"} Google account ${acct.id}.`,
                        )
                      }
                    >
                      {acct.enabled ? "Pause" : "Resume"}
                    </button>

                    <button
                      type="button"
                      className={acct.allow_writes ? "btn-ghost btn-xs" : "btn-ghost btn-xs"}
                      aria-label={`Toggle writes for Google ${acct.id}`}
                      disabled={isBusy}
                      onClick={() =>
                        void handleUpdateAccount(
                          acct.id,
                          { allow_writes: !acct.allow_writes },
                          `${acct.allow_writes ? "Set Read-Only" : "Allowed writes"} for Google account ${acct.id}.`,
                        )
                      }
                    >
                      {acct.allow_writes ? "Set Read-Only" : "Allow Writes"}
                    </button>

                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Test Connection Google ${acct.id}`}
                      disabled={isBusy}
                      onClick={() => void handleTestAccount(acct.id)}
                    >
                      Test Connection
                    </button>

                    {(acct.needs_reauth || acct.missing_services.length > 0) && (
                      <button
                        type="button"
                        className="btn-primary btn-xs"
                        aria-label={`Re-authorize Google ${acct.id}`}
                        disabled={isBusy || !secretConfigured || startingOAuth}
                        onClick={() =>
                          void launchOAuthFlow({
                            account_id: acct.id,
                            name: acct.name,
                            services: acct.services,
                          })
                        }
                      >
                        Re-authorize
                      </button>
                    )}

                    {isConfirmingDelete ? (
                      <span className="session-confirm-row">
                        <label
                          className="checkbox-row revoke-checkbox"
                          htmlFor={`google-acct-${acct.id}-revoke`}
                        >
                          <input
                            id={`google-acct-${acct.id}-revoke`}
                            name={`google_acct_${acct.id}_revoke`}
                            type="checkbox"
                            checked={revokeChecked}
                            onChange={(e) =>
                              setRevokeOnDelete((prev) => ({
                                ...prev,
                                [acct.id]: e.target.checked,
                              }))
                            }
                            disabled={isBusy}
                          />
                          <span>Revoke token with Google</span>
                        </label>
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          aria-label={`Confirm remove Google ${acct.id}`}
                          disabled={isBusy}
                          onClick={() => void handleConfirmDeleteAccount(acct.id)}
                        >
                          Confirm
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-label={`Cancel remove Google ${acct.id}`}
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
                        aria-label={`Remove Google ${acct.id}`}
                        disabled={isBusy}
                        onClick={() => setConfirmDeleteId(acct.id)}
                      >
                        Remove
                      </button>
                    )}
                  </div>
                </div>

                <div className="connector-account-services">
                  <div className="service-checkbox-row">
                    <span className="muted-note">Services:</span>
                    {SERVICE_LIST.map(({ key, label }) => (
                      <label
                        key={key}
                        className="checkbox-row"
                        htmlFor={`google-acct-${acct.id}-svc-${key}`}
                      >
                        <input
                          id={`google-acct-${acct.id}-svc-${key}`}
                          name={`google_acct_${acct.id}_svc_${key}`}
                          type="checkbox"
                          checked={Boolean(acct.services[key])}
                          disabled={isBusy}
                          onChange={(e) =>
                            void handleUpdateAccount(
                              acct.id,
                              {
                                services: {
                                  ...acct.services,
                                  [key]: e.target.checked,
                                },
                              },
                              `Updated ${label} access for ${acct.id}.`,
                            )
                          }
                        />
                        <span>{label}</span>
                      </label>
                    ))}
                  </div>

                  {acct.missing_services.length > 0 && (
                    <span className="pill pill-amber">
                      Missing scopes: {acct.missing_services.join(", ")}
                    </span>
                  )}
                </div>

                {acct.allow_writes && (
                  <div className="status-banner status-warn">
                    Writes enabled for this account — global Tier 3 External Sends kill-switch and
                    Step-Up Send PIN still apply before any send/mutation executes.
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
