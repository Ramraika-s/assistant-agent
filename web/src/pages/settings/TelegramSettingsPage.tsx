import { useCallback, useEffect, useMemo, useState } from "react";
import { RefreshCw, Send, ShieldCheck, Trash2, X } from "lucide-react";

import { SettingsBanner } from "../../components/settings/SettingsBanner";
import { SettingsGroup } from "../../components/settings/SettingsGroup";
import { SettingsLayout } from "../../components/settings/SettingsLayout";
import { SettingsRow } from "../../components/settings/SettingsRow";
import type { DaemonApiClient } from "../../lib/api";
import type {
  CodingMode,
  ModelProfileSummary,
  TelegramConfigUpdateRequest,
  TelegramServiceState,
  TelegramStatusResponse,
  WebLlmStatusResponse,
} from "../../types";

const TELEGRAM_COMMANDS: ReadonlyArray<{ command: string; description: string }> = [
  { command: "/new [title]", description: "Create and switch to a fresh Telegram session" },
  { command: "/sessions", description: "List recent daemon sessions with source badges" },
  { command: "/resume <id_or_index>", description: "Attach to an existing Web, IDE, or Telegram chat" },
  { command: "/model [id_or_index]", description: "Show available models or switch session model" },
  { command: "/mode [plan|ask|code]", description: "Show or change the active session coding mode" },
  { command: "/workspace [path|clear]", description: "Show, set (allowed only), or clear workspace" },
  { command: "/stop", description: "Cancel the active run on the current session" },
  { command: "/help", description: "Show command summary and current session status" },
];

const CODING_MODE_OPTIONS: ReadonlyArray<{ value: CodingMode; label: string }> = [
  { value: "plan", label: "Plan" },
  { value: "ask", label: "Ask" },
  { value: "code", label: "Code" },
];

function getStatusBadge(status: TelegramStatusResponse | null): {
  label: string;
  tone: "ok" | "warn" | "err" | "neutral";
} {
  if (!status) {
    return { label: "Loading", tone: "neutral" };
  }
  const map: Record<TelegramServiceState, { label: string; tone: "ok" | "warn" | "err" | "neutral" }> =
  {
    running: { label: "Running", tone: "ok" },
    starting: { label: "Starting", tone: "warn" },
    stopping: { label: "Stopping", tone: "warn" },
    disabled: { label: status.configured ? "Stopped" : "Disabled", tone: "neutral" },
    unconfigured: { label: "Unconfigured", tone: "neutral" },
    error: { label: "Error", tone: "err" },
  };
  return map[status.state] ?? { label: "Unconfigured", tone: "neutral" };
}

function parsePositiveUserId(raw: string): { value: number | null; error: string | null } {
  const trimmed = raw.trim();
  if (!trimmed) {
    return { value: null, error: "Enter a numeric Telegram user ID." };
  }
  if (!/^\d+$/.test(trimmed)) {
    return {
      value: null,
      error: "Telegram user ID must contain digits only (positive integer).",
    };
  }
  const parsed = Number.parseInt(trimmed, 10);
  if (!Number.isSafeInteger(parsed) || parsed <= 0) {
    return {
      value: null,
      error: "Telegram user ID must be a positive integer greater than 0.",
    };
  }
  return { value: parsed, error: null };
}

export interface TelegramSettingsPageProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  webLlmStatus?: WebLlmStatusResponse | null;
}

export function TelegramSettingsPage({
  client,
  models,
  webLlmStatus,
}: TelegramSettingsPageProps) {
  const [status, setStatus] = useState<TelegramStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [noticeMsg, setNoticeMsg] = useState<string | null>(null);

  // Editable draft fields (token input is write-only and cleared after save).
  const [tokenInput, setTokenInput] = useState("");
  const [enabledDraft, setEnabledDraft] = useState(false);
  const [allowedIdsDraft, setAllowedIdsDraft] = useState<number[]>([]);
  const [userIdInput, setUserIdInput] = useState("");
  const [userIdError, setUserIdError] = useState<string | null>(null);
  const [defaultModelDraft, setDefaultModelDraft] = useState<string>("");
  const [defaultModeDraft, setDefaultModeDraft] = useState<CodingMode>("ask");
  const [confirmRemoveToken, setConfirmRemoveToken] = useState(false);

  const [pingResult, setPingResult] = useState<{
    ok: boolean;
    message: string;
  } | null>(null);

  const applyServerStatus = useCallback((next: TelegramStatusResponse) => {
    setStatus(next);
    setEnabledDraft(next.enabled);
    setAllowedIdsDraft(Array.isArray(next.allowed_user_ids) ? next.allowed_user_ids : []);
    setDefaultModelDraft(next.default_model_id ?? "");
    setDefaultModeDraft(next.default_coding_mode ?? "ask");
  }, []);

  const refreshStatus = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const next = await client.getTelegramStatus();
      applyServerStatus(next);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [applyServerStatus, client]);

  useEffect(() => {
    void refreshStatus();
  }, [refreshStatus]);

  const modelOptions = useMemo(() => {
    const items: Array<{ value: string; label: string }> = [];
    const seen = new Set<string>();
    for (const model of models) {
      if (model.hidden_in_selector || seen.has(model.name)) {
        continue;
      }
      seen.add(model.name);
      const kind = model.is_cloud ? `Cloud · ${model.pool ?? "api"}` : "Local";
      items.push({
        value: model.name,
        label: `${model.display_name || model.name} (${kind})`,
      });
    }
    if (webLlmStatus?.enabled) {
      for (const [site, prov] of Object.entries(webLlmStatus.providers ?? {})) {
        if (!prov?.enabled) {
          continue;
        }
        const value = `web_llm:${site}`;
        if (!seen.has(value)) {
          seen.add(value);
          items.push({
            value,
            label: `${prov.label || site} (@web_llm)`,
          });
        }
      }
    }
    if (defaultModelDraft && !seen.has(defaultModelDraft)) {
      items.push({
        value: defaultModelDraft,
        label: `${defaultModelDraft} (Unavailable)`,
      });
    }
    return items;
  }, [defaultModelDraft, models, webLlmStatus]);

  const hasSavedToken = status?.has_token === true;
  const hasDraftOrSavedToken = hasSavedToken || tokenInput.trim().length > 0;
  const canStartPolling = Boolean(status?.configured && !status.running);
  const canTestPing = Boolean(status?.configured && status.allowed_user_ids.length > 0);
  const badge = getStatusBadge(status);

  const savedIds = status?.allowed_user_ids ?? [];
  const whitelistDirty =
    allowedIdsDraft.length !== savedIds.length ||
    allowedIdsDraft.some((id, idx) => id !== savedIds[idx]);
  const enabledDirty = status !== null && enabledDraft !== status.enabled;
  const defaultsDirty =
    status !== null &&
    ((defaultModelDraft.trim() || null) !== (status.default_model_id ?? null) ||
      defaultModeDraft !== (status.default_coding_mode ?? "ask"));
  const tokenDirty = tokenInput.trim().length > 0;
  const hasUnsavedChanges = Boolean(
    status && (whitelistDirty || enabledDirty || defaultsDirty || tokenDirty),
  );
  const unsavedParts: string[] = [];
  if (tokenDirty) unsavedParts.push("bot token");
  if (whitelistDirty) unsavedParts.push("allowed user IDs");
  if (enabledDirty) unsavedParts.push("enable toggle");
  if (defaultsDirty) unsavedParts.push("session defaults");

  const handleAddUserId = () => {
    setUserIdError(null);
    const { value, error } = parsePositiveUserId(userIdInput);
    if (error || value === null) {
      setUserIdError(error);
      return;
    }
    if (allowedIdsDraft.includes(value)) {
      setUserIdError(`User ID ${value} is already in the whitelist.`);
      return;
    }
    setAllowedIdsDraft((prev) => [...prev, value]);
    setUserIdInput("");
  };

  const handleRemoveUserId = (targetId: number) => {
    setAllowedIdsDraft((prev) => prev.filter((id) => id !== targetId));
  };

  const handleSaveConfig = async (options?: { tokenOnly?: boolean }) => {
    setErrorMsg(null);
    setNoticeMsg(null);
    setPingResult(null);

    const trimmedToken = tokenInput.trim();
    if (options?.tokenOnly && !trimmedToken) {
      setErrorMsg("Enter a @BotFather token before saving.");
      return;
    }

    if (!options?.tokenOnly && enabledDraft) {
      if (!hasDraftOrSavedToken) {
        setErrorMsg("Configure a Telegram bot token before enabling polling.");
        return;
      }
      if (allowedIdsDraft.length === 0) {
        setErrorMsg("Add at least one positive numeric Telegram user ID before enabling polling.");
        return;
      }
    }

    const payload: TelegramConfigUpdateRequest = options?.tokenOnly
      ? { bot_token: trimmedToken }
      : {
        enabled: enabledDraft,
        allowed_user_ids: allowedIdsDraft,
        default_model_id: defaultModelDraft.trim() ? defaultModelDraft.trim() : null,
        default_coding_mode: defaultModeDraft,
      };
    if (!options?.tokenOnly && trimmedToken.length > 0) {
      payload.bot_token = trimmedToken;
    }

    setBusyAction(options?.tokenOnly ? "save_token" : "save_config");
    try {
      const updated = await client.updateTelegramConfig(payload);
      applyServerStatus(updated);
      if (trimmedToken.length > 0) {
        setTokenInput("");
      }
      setConfirmRemoveToken(false);
      setNoticeMsg(
        options?.tokenOnly
          ? "Bot token saved securely to runtime/credentials/telegram.json (0600)."
          : "Telegram configuration saved.",
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  };

  const handleDeleteToken = async () => {
    if (!confirmRemoveToken) {
      setConfirmRemoveToken(true);
      return;
    }
    setBusyAction("delete_token");
    setErrorMsg(null);
    setNoticeMsg(null);
    setPingResult(null);
    try {
      const updated = await client.deleteTelegramToken();
      applyServerStatus(updated);
      setTokenInput("");
      setConfirmRemoveToken(false);
      setNoticeMsg("Bot token removed and Telegram polling stopped.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  };

  const handleStart = async () => {
    setBusyAction("start");
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const updated = await client.startTelegramBot();
      applyServerStatus(updated);
      setNoticeMsg(
        updated.bot_username
          ? `Telegram bot @${updated.bot_username} is now polling.`
          : "Telegram polling started.",
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  };

  const handleStop = async () => {
    setBusyAction("stop");
    setErrorMsg(null);
    setNoticeMsg(null);
    try {
      const updated = await client.stopTelegramBot();
      applyServerStatus(updated);
      setNoticeMsg("Telegram polling stopped.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyAction(null);
    }
  };

  const handleTestPing = async () => {
    setBusyAction("test_ping");
    setPingResult(null);
    setErrorMsg(null);
    try {
      const res = await client.sendTelegramTestPing();
      if (res.ok) {
        const recipients = res.sent_to.length > 0 ? res.sent_to.join(", ") : "whitelisted users";
        setPingResult({
          ok: true,
          message: `Test ping sent to: ${recipients}.`,
        });
      } else {
        setPingResult({
          ok: false,
          message: res.error || "Telegram test ping failed.",
        });
      }
    } catch (err) {
      setPingResult({
        ok: false,
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <SettingsLayout
      title="Telegram Remote"
      subtitle="Control your local daemon remotely over outbound long-polling with a strict numeric whitelist and desktop-only Tier 2/Tier 3 approval guardrails."
      actions={
        <button
          type="button"
          className="btn-ghost"
          onClick={() => void refreshStatus()}
          disabled={loading || busyAction !== null}
        >
          <RefreshCw size={14} aria-hidden="true" style={{ marginRight: 6, verticalAlign: -2 }} />
          Refresh
        </button>
      }
    >
      {errorMsg && <SettingsBanner tone="err">{errorMsg}</SettingsBanner>}
      {noticeMsg && <SettingsBanner tone="ok">{noticeMsg}</SettingsBanner>}
      {hasUnsavedChanges && (
        <SettingsBanner tone="warn">
          <div
            style={{
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              flexWrap: "wrap",
            }}
            data-testid="telegram-unsaved-banner"
          >
            <span>
              Unsaved changes ({unsavedParts.join(", ")}). Save to apply them to{" "}
              <code>runtime/credentials/telegram.json</code>.
            </span>
            <button
              type="button"
              className="btn-primary btn-xs"
              onClick={() => void handleSaveConfig()}
              disabled={busyAction !== null}
            >
              {busyAction === "save_config" ? "Saving…" : "Save Now"}
            </button>
          </div>
        </SettingsBanner>
      )}
      {status?.last_error && (
        <SettingsBanner tone="warn">Last Telegram error: {status.last_error}</SettingsBanner>
      )}

      {/* Group 1: Status & Polling Control */}
      <SettingsGroup
        title={
          <>
            <span>Status &amp; Polling Control</span>
            <span
              className={badge.tone === "neutral" ? "settings-badge" : `settings-badge ${badge.tone}`}
              data-testid="telegram-status-badge"
            >
              {badge.label}
            </span>
          </>
        }
        description="Outbound long-polling only — zero inbound ports are opened and the daemon stays bound strictly to 127.0.0.1:8787."
        actions={
          <>
            {status?.running ? (
              <button
                type="button"
                className="btn-deny"
                onClick={() => void handleStop()}
                disabled={busyAction !== null}
              >
                {busyAction === "stop" ? "Stopping…" : "Stop"}
              </button>
            ) : (
              <button
                type="button"
                className="btn-primary"
                onClick={() => void handleStart()}
                disabled={!canStartPolling || busyAction !== null}
                title={
                  !canStartPolling
                    ? "Save a bot token and at least one numeric user ID before starting."
                    : undefined
                }
              >
                {busyAction === "start" ? "Starting…" : "Start"}
              </button>
            )}
          </>
        }
      >
        <div className="settings-rows-list">
          <SettingsRow
            label="Enable Telegram Bot"
            htmlFor="telegram-enabled-toggle"
            description={
              !status?.configured
                ? "Requires a saved bot token and at least one allowed numeric user ID before polling can start."
                : "Automatically starts outbound long-polling when the daemon boots."
            }
          >
            <input
              id="telegram-enabled-toggle"
              name="telegram_enabled"
              type="checkbox"
              className="settings-switch-input"
              checked={enabledDraft}
              onChange={(e) => setEnabledDraft(e.target.checked)}
              disabled={busyAction !== null}
            />
          </SettingsRow>

          <SettingsRow
            label="Bot Identity & Active Threads"
            description="Shows the connected @BotFather username and persisted Telegram chat-to-session mappings."
          >
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className={status?.bot_username ? "settings-badge accent" : "settings-badge"}>
                {status?.bot_username ? `@${status.bot_username}` : "No active bot"}
              </span>
              <span className="settings-badge">
                {status?.active_chat_count ?? 0} active chat
                {(status?.active_chat_count ?? 0) === 1 ? "" : "s"}
              </span>
            </div>
          </SettingsRow>
        </div>

        <SettingsBanner tone="neutral">
          <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
            <ShieldCheck size={15} aria-hidden="true" style={{ flexShrink: 0 }} />
            <span>
              Security guardrail: Outbound long-polling only (no webhooks or open ports). Tier 2
              (<code>pkexec</code>) and Tier 3 Send-PIN approvals remain strictly desktop-only and
              cannot be approved from Telegram.
            </span>
          </span>
        </SettingsBanner>
      </SettingsGroup>

      {/* Group 2: Bot Token (0600 Credential Store) */}
      <SettingsGroup
        title={
          <>
            <span>Bot Token</span>
            <span className={hasSavedToken ? "settings-badge ok" : "settings-badge"}>
              {hasSavedToken
                ? `Saved (${status?.token_hint ?? "****"})`
                : "Not configured"}
            </span>
          </>
        }
        description="Stored strictly on disk at runtime/credentials/telegram.json (0600) and registered in the runtime DLP scrubber. Raw tokens are never returned by the API."
      >
        <form
          className="settings-inline-form"
          onSubmit={(e) => {
            e.preventDefault();
            void handleSaveConfig({ tokenOnly: true });
          }}
        >
          <input
            id="telegram-bot-username-hidden"
            name="telegram_bot_username"
            type="text"
            autoComplete="username"
            value={status?.bot_username ?? "telegram-bot"}
            readOnly
            className="sr-only"
            aria-hidden="true"
            tabIndex={-1}
          />
          <label
            htmlFor="telegram-bot-token"
            className="settings-row-label"
            style={{ minWidth: 110 }}
          >
            @BotFather Token
          </label>
          <input
            id="telegram-bot-token"
            name="telegram_bot_token"
            type="password"
            autoComplete="new-password"
            spellCheck={false}
            className="text-input settings-grow"
            placeholder={
              hasSavedToken
                ? "Leave blank to keep saved token, or paste a new token to rotate"
                : "Paste token from @BotFather (e.g. 123456:ABC-DEF…)"
            }
            value={tokenInput}
            onChange={(e) => setTokenInput(e.target.value)}
            disabled={busyAction !== null}
          />
          <button
            type="submit"
            className="btn-primary"
            disabled={!tokenInput.trim() || busyAction !== null}
          >
            {busyAction === "save_token" ? "Saving…" : "Save Token"}
          </button>
        </form>

        {hasSavedToken && (
          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
            <button
              type="button"
              className="btn-deny btn-xs"
              onClick={() => void handleDeleteToken()}
              disabled={busyAction !== null}
            >
              <Trash2 size={13} aria-hidden="true" style={{ marginRight: 5, verticalAlign: -2 }} />
              {busyAction === "delete_token"
                ? "Removing…"
                : confirmRemoveToken
                  ? "Confirm Remove Token"
                  : "Remove Token"}
            </button>
            {confirmRemoveToken && (
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setConfirmRemoveToken(false)}
                disabled={busyAction !== null}
              >
                Cancel
              </button>
            )}
            <span className="settings-row-desc">
              {confirmRemoveToken
                ? "Click Confirm Remove Token to stop polling and wipe the stored bot token."
                : "Removing the token immediately stops polling and clears the saved credential."}
            </span>
          </div>
        )}
      </SettingsGroup>

      {/* Group 3: Allowed Telegram User IDs (Strict Numeric Whitelist) */}
      <SettingsGroup
        title={
          <>
            <span>Allowed Telegram User IDs</span>
            {whitelistDirty && <span className="settings-badge warn">Unsaved</span>}
          </>
        }
        description="Strict numeric whitelist. Messages, commands, and button taps from any unlisted user ID are silently dropped with zero reply. Find your numeric ID via @userinfobot."
      >
        <div className="settings-inline-form">
          <label
            htmlFor="telegram-user-id-input"
            className="settings-row-label"
            style={{ minWidth: 110 }}
          >
            Numeric User ID
          </label>
          <input
            id="telegram-user-id-input"
            name="telegram_allowed_user_id"
            type="text"
            inputMode="numeric"
            autoComplete="off"
            className="text-input settings-grow"
            placeholder="e.g. 123456789"
            value={userIdInput}
            onChange={(e) => {
              setUserIdInput(e.target.value);
              if (userIdError) setUserIdError(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleAddUserId();
              }
            }}
            disabled={busyAction !== null}
          />
          <button
            type="button"
            className="btn-ghost"
            onClick={handleAddUserId}
            disabled={busyAction !== null}
          >
            Add ID
          </button>
        </div>

        {userIdError && <SettingsBanner tone="err">{userIdError}</SettingsBanner>}

        {allowedIdsDraft.length === 0 ? (
          <p className="settings-empty-note">
            No allowed user IDs configured yet. Polling cannot start until at least one positive
            numeric ID is added.
          </p>
        ) : (
          <div className="settings-domain-chips" aria-label="Allowed numeric Telegram user IDs">
            {allowedIdsDraft.map((uid) => (
              <span key={uid} className="settings-domain-chip">
                <code>{uid}</code>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  style={{ padding: "2px 5px", border: "none", background: "transparent" }}
                  aria-label={`Remove user ID ${uid}`}
                  onClick={() => handleRemoveUserId(uid)}
                  disabled={busyAction !== null}
                >
                  <X size={13} aria-hidden="true" />
                </button>
              </span>
            ))}
          </div>
        )}
      </SettingsGroup>

      {/* Group 4: Session Defaults */}
      <SettingsGroup
        title="Session Defaults"
        description="Defaults applied whenever Telegram starts a new conversation thread via /new or a first message."
        actions={
          <button
            type="button"
            className="btn-primary"
            onClick={() => void handleSaveConfig()}
            disabled={busyAction !== null}
          >
            {busyAction === "save_config" ? "Saving…" : "Save Configuration"}
          </button>
        }
      >
        <div className="settings-rows-list">
          <SettingsRow
            label="Default Model"
            htmlFor="telegram-default-model"
            description="Choose a Local, Cloud, or @web_llm target, or inherit the daemon's default profile."
          >
            <select
              id="telegram-default-model"
              name="telegram_default_model_id"
              className="select-input"
              style={{ minWidth: 260, maxWidth: "100%" }}
              value={defaultModelDraft}
              onChange={(e) => setDefaultModelDraft(e.target.value)}
              disabled={busyAction !== null}
            >
              <option value="">Use daemon default</option>
              {modelOptions.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </SettingsRow>

          <SettingsRow
            label="Default Coding Mode"
            description="Controls file-write and sandboxed command gating on new Telegram sessions."
          >
            <div role="group" aria-label="Default coding mode" style={{ display: "flex", gap: 6 }}>
              {CODING_MODE_OPTIONS.map((opt) => {
                const isActive = defaultModeDraft === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    aria-pressed={isActive}
                    className={isActive ? "btn-primary btn-xs" : "btn-ghost btn-xs"}
                    onClick={() => setDefaultModeDraft(opt.value)}
                    disabled={busyAction !== null}
                  >
                    {opt.label}
                  </button>
                );
              })}
            </div>
          </SettingsRow>
        </div>
      </SettingsGroup>

      {/* Group 5: Test Connection & Command Reference */}
      <SettingsGroup
        title="Test Connection & Command Reference"
        description="Verify outbound delivery to your whitelisted Telegram account and review remote commands."
        actions={
          <button
            type="button"
            className="btn-ghost"
            onClick={() => void handleTestPing()}
            disabled={!canTestPing || busyAction !== null}
            title={
              !canTestPing
                ? "Save a bot token and at least one whitelisted user ID first."
                : undefined
            }
          >
            <Send size={13} aria-hidden="true" style={{ marginRight: 6, verticalAlign: -2 }} />
            {busyAction === "test_ping" ? "Sending…" : "Send Test Ping"}
          </button>
        }
      >
        {pingResult && (
          <SettingsBanner tone={pingResult.ok ? "ok" : "err"}>{pingResult.message}</SettingsBanner>
        )}

        <div className="settings-kv-grid" aria-label="Telegram bot commands">
          {TELEGRAM_COMMANDS.map((item) => (
            <div key={item.command} className="settings-kv-card">
              <div>
                <code className="tool-name">{item.command}</code>
              </div>
              <div className="settings-row-desc" style={{ marginTop: 6 }}>
                {item.description}
              </div>
            </div>
          ))}
        </div>
      </SettingsGroup>
    </SettingsLayout>
  );
}
