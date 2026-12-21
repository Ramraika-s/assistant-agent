import { useCallback, useEffect, useState, type FormEvent } from "react";

import { SlideDrawer } from "./settings/SlideDrawer";
import { DaemonApiClient } from "../lib/api";
import type {
  ExternalSendSecurityStatus,
  ModelProfileSummary,
  PromptSectionResponse,
  ReasoningEffort,
  UserProfileResponse,
} from "../types";

interface SettingsViewProps {
  client: DaemonApiClient;
  models: ModelProfileSummary[];
  userProfile: UserProfileResponse | null;
  onProfileUpdated: (profile: UserProfileResponse) => void;
}

function summarizePromptPreview(text: string): string {
  const cleaned = text.replace(/\s+/g, " ").trim();
  if (!cleaned) {
    return "Empty — click Edit to add instructions.";
  }
  return cleaned.length > 110 ? `${cleaned.slice(0, 107)}…` : cleaned;
}

export function SettingsView({
  client,
  models,
  userProfile,
  onProfileUpdated,
}: SettingsViewProps) {
  const visibleModels = models.filter((m) => !m.hidden_in_selector);

  const [preferredModel, setPreferredModel] = useState(
    userProfile?.preferred_model ?? "primary",
  );
  const [defaultEffort, setDefaultEffort] = useState<ReasoningEffort>(
    userProfile?.default_reasoning_effort ?? "medium",
  );
  const [memoryEnabled, setMemoryEnabled] = useState(userProfile?.memory_enabled ?? true);
  const [autoEpisodic, setAutoEpisodic] = useState(userProfile?.auto_episodic_summary ?? true);
  const [savingDefaults, setSavingDefaults] = useState(false);
  const [defaultsNotice, setDefaultsNotice] = useState<string | null>(null);
  const [defaultsError, setDefaultsError] = useState<string | null>(null);

  const [sections, setSections] = useState<PromptSectionResponse[]>([]);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [composedPreview, setComposedPreview] = useState("");
  const [securityUnlocked, setSecurityUnlocked] = useState(false);
  const [editingPromptKey, setEditingPromptKey] = useState<string | null>(null);
  const [loadingPrompts, setLoadingPrompts] = useState(false);
  const [savingPrompts, setSavingPrompts] = useState(false);
  const [confirmResetAll, setConfirmResetAll] = useState(false);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [promptNotice, setPromptNotice] = useState<string | null>(null);
  const [promptError, setPromptError] = useState<string | null>(null);

  const [securityState, setSecurityState] = useState<ExternalSendSecurityStatus | null>(null);
  const [loadingSecurity, setLoadingSecurity] = useState(false);
  const [togglingExternalSend, setTogglingExternalSend] = useState(false);
  const [securityNotice, setSecurityNotice] = useState<string | null>(null);
  const [securityError, setSecurityError] = useState<string | null>(null);

  const [changePinModalOpen, setChangePinModalOpen] = useState(false);
  const [currentSendPin, setCurrentSendPin] = useState("");
  const [newSendPin, setNewSendPin] = useState("");
  const [confirmSendPin, setConfirmSendPin] = useState("");
  const [savingSendPin, setSavingSendPin] = useState(false);
  const [pinNotice, setPinNotice] = useState<string | null>(null);
  const [pinError, setPinError] = useState<string | null>(null);

  const [polkitModalOpen, setPolkitModalOpen] = useState(false);
  const [polkitConfirmOpen, setPolkitConfirmOpen] = useState(false);
  const [polkitNewPin, setPolkitNewPin] = useState("");
  const [polkitConfirmPin, setPolkitConfirmPin] = useState("");
  const [polkitBusy, setPolkitBusy] = useState(false);
  const [polkitNotice, setPolkitNotice] = useState<string | null>(null);
  const [polkitError, setPolkitError] = useState<string | null>(null);

  useEffect(() => {
    if (userProfile) {
      setPreferredModel(userProfile.preferred_model);
      setDefaultEffort(userProfile.default_reasoning_effort);
      setMemoryEnabled(userProfile.memory_enabled);
      setAutoEpisodic(userProfile.auto_episodic_summary);
    }
  }, [userProfile]);

  useEffect(() => {
    if (!changePinModalOpen && !polkitModalOpen) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setChangePinModalOpen(false);
        setPolkitModalOpen(false);
        setPolkitConfirmOpen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [changePinModalOpen, polkitModalOpen]);

  const applyPromptResponse = (res: {
    sections: PromptSectionResponse[];
    composed_preview: string;
  }) => {
    setSections(res.sections);
    setComposedPreview(res.composed_preview);
    const nextDrafts: Record<string, string> = {};
    for (const s of res.sections) {
      nextDrafts[s.key] = s.content;
    }
    setDrafts(nextDrafts);
  };

  const loadPrompts = useCallback(async () => {
    setLoadingPrompts(true);
    setPromptError(null);
    try {
      const res = await client.getPromptSettings();
      applyPromptResponse(res);
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingPrompts(false);
    }
  }, [client]);

  useEffect(() => {
    void loadPrompts();
  }, [loadPrompts]);

  const loadExternalSendSecurity = useCallback(async () => {
    setLoadingSecurity(true);
    setSecurityError(null);
    try {
      const res = await client.getExternalSendSecurity();
      setSecurityState(res);
    } catch (err) {
      setSecurityError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoadingSecurity(false);
    }
  }, [client]);

  useEffect(() => {
    void loadExternalSendSecurity();
  }, [loadExternalSendSecurity]);

  const handleToggleExternalSend = async (enabled: boolean) => {
    setTogglingExternalSend(true);
    setSecurityNotice(null);
    setSecurityError(null);
    try {
      const updated = await client.toggleExternalSend(enabled);
      setSecurityState(updated);
      setSecurityNotice(
        updated.external_send_enabled
          ? "External sends enabled (Tier 3 approvals + Send PIN still required per send)."
          : "External sends disabled (safe default restored).",
      );
    } catch (err) {
      setSecurityError(err instanceof Error ? err.message : String(err));
    } finally {
      setTogglingExternalSend(false);
    }
  };

  const handleUpdateSendPin = async (event: FormEvent) => {
    event.preventDefault();
    setPinNotice(null);
    setPinError(null);

    const isConfigured = Boolean(securityState?.pin_configured);
    if (isConfigured && !currentSendPin) {
      setPinError("Current Send PIN is required.");
      return;
    }
    if (!newSendPin.trim() || newSendPin.length < 6) {
      setPinError("Send PIN must be at least 6 non-whitespace characters.");
      return;
    }
    if (newSendPin.length > 128) {
      setPinError("Send PIN must be at most 128 characters.");
      return;
    }
    if (newSendPin !== confirmSendPin) {
      setPinError("New Send PIN and confirmation do not match.");
      return;
    }

    const submittedCurrent = isConfigured ? currentSendPin : undefined;
    const submittedNew = newSendPin;
    setCurrentSendPin("");
    setNewSendPin("");
    setConfirmSendPin("");

    setSavingSendPin(true);
    try {
      const updated = await client.updateSendPin({
        new_pin: submittedNew,
        ...(submittedCurrent !== undefined ? { current_pin: submittedCurrent } : {}),
      });
      setSecurityState(updated);
      setPinNotice(isConfigured ? "Send PIN updated." : "Send PIN configured.");
    } catch (err) {
      setPinError(err instanceof Error ? err.message : String(err));
      void client
        .getExternalSendSecurity()
        .then((refreshed) => setSecurityState(refreshed))
        .catch(() => { });
    } finally {
      setSavingSendPin(false);
    }
  };

  const validatePolkitReplacementPin = (): string | null => {
    if (!polkitNewPin && !polkitConfirmPin) {
      return null;
    }
    if (!polkitNewPin.trim() || polkitNewPin.length < 6) {
      return "Replacement Send PIN must be at least 6 non-whitespace characters (or leave blank to clear).";
    }
    if (polkitNewPin.length > 128) {
      return "Replacement Send PIN must be at most 128 characters.";
    }
    if (polkitNewPin !== polkitConfirmPin) {
      return "Replacement Send PIN and confirmation do not match.";
    }
    return null;
  };

  const handleRequestPolkitReset = () => {
    setPolkitNotice(null);
    setPolkitError(null);
    const validationErr = validatePolkitReplacementPin();
    if (validationErr) {
      setPolkitError(validationErr);
      return;
    }
    setPolkitConfirmOpen(true);
  };

  const handleConfirmPolkitReset = async () => {
    setPolkitNotice(null);
    setPolkitError(null);
    const validationErr = validatePolkitReplacementPin();
    if (validationErr) {
      setPolkitError(validationErr);
      setPolkitConfirmOpen(false);
      return;
    }

    const replacement = polkitNewPin ? polkitNewPin : undefined;
    setPolkitNewPin("");
    setPolkitConfirmPin("");
    setPolkitBusy(true);
    try {
      const updated = await client.resetSendPinPolkit(
        replacement ? { new_pin: replacement } : undefined,
      );
      setSecurityState(updated);
      setPolkitConfirmOpen(false);
      setPolkitNotice(
        replacement
          ? "Send PIN reset via OS Polkit authorization."
          : "Send PIN cleared and lockout reset via OS Polkit authorization.",
      );
    } catch (err) {
      setPolkitError(err instanceof Error ? err.message : String(err));
      setPolkitConfirmOpen(false);
    } finally {
      setPolkitBusy(false);
    }
  };

  const handleSaveDefaults = async (event: FormEvent) => {
    event.preventDefault();
    setSavingDefaults(true);
    setDefaultsNotice(null);
    setDefaultsError(null);
    try {
      const updated = await client.updateProfile({
        preferred_model: preferredModel,
        default_reasoning_effort: defaultEffort,
        memory_enabled: memoryEnabled,
        auto_episodic_summary: autoEpisodic,
      });
      onProfileUpdated(updated);
      setDefaultsNotice("Assistant & memory defaults saved.");
    } catch (err) {
      setDefaultsError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingDefaults(false);
    }
  };

  const handleSavePromptSection = async (event: FormEvent, section: PromptSectionResponse) => {
    event.preventDefault();
    if (section.warn_on_edit && !securityUnlocked) {
      return;
    }
    setSavingPrompts(true);
    setPromptNotice(null);
    setPromptError(null);
    try {
      const payload: Record<string, string> = {};
      for (const s of sections) {
        if (s.warn_on_edit && !securityUnlocked) {
          continue;
        }
        payload[s.key] = drafts[s.key] ?? s.content;
      }
      const res = await client.updatePromptSettings(payload);
      applyPromptResponse(res);
      setPromptNotice("System prompt sections saved.");
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    } finally {
      setSavingPrompts(false);
    }
  };

  const handleResetSection = async (sectionKey: string) => {
    setPromptNotice(null);
    setPromptError(null);
    try {
      const res = await client.resetPromptSettings(sectionKey);
      applyPromptResponse(res);
      setPromptNotice(`Reset "${sectionKey}" to default.`);
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleResetAll = async () => {
    setPromptNotice(null);
    setPromptError(null);
    try {
      const res = await client.resetPromptSettings(null);
      applyPromptResponse(res);
      setConfirmResetAll(false);
      setSecurityUnlocked(false);
      setPromptNotice("All prompt sections reset to defaults.");
    } catch (err) {
      setPromptError(err instanceof Error ? err.message : String(err));
    }
  };

  const editingSection = sections.find((s) => s.key === editingPromptKey) ?? null;
  const editingDraft = editingSection ? (drafts[editingSection.key] ?? editingSection.content) : "";
  const isEditingSecurityLocked = Boolean(editingSection?.warn_on_edit && !securityUnlocked);

  return (
    <div className="settings-stack">
      <section className="settings-group" aria-label="Assistant and Memory Defaults">
        <div className="settings-group-header">
          <div className="settings-group-heading">
            <h2 className="settings-group-title">Assistant &amp; Memory Defaults</h2>
            <p className="settings-group-desc">
              Configure default model, thinking level, and local memory persistence.
            </p>
          </div>
        </div>

        <form className="defaults-form" onSubmit={(e) => void handleSaveDefaults(e)}>
          <div className="settings-rows-list">
            <div className="settings-row">
              <div className="settings-row-info">
                <label className="settings-row-label" htmlFor="settings-default-model">
                  Default Model
                </label>
                <span className="settings-row-desc">
                  Preferred model profile for new conversations.
                </span>
              </div>
              <div className="settings-row-control">
                <select
                  id="settings-default-model"
                  name="settings_default_model"
                  className="select-input"
                  value={preferredModel}
                  onChange={(e) => setPreferredModel(e.target.value)}
                  disabled={savingDefaults}
                >
                  {visibleModels.length === 0 ? (
                    <option value={preferredModel}>{preferredModel}</option>
                  ) : (
                    visibleModels.map((m) => (
                      <option key={m.name} value={m.name}>
                        {m.short_label || m.display_name || m.name}
                      </option>
                    ))
                  )}
                </select>
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-row-info">
                <label className="settings-row-label" htmlFor="settings-default-reasoning">
                  Default Thinking Level
                </label>
                <span className="settings-row-desc">
                  Reasoning effort default for models that support effort scaling.
                </span>
              </div>
              <div className="settings-row-control">
                <select
                  id="settings-default-reasoning"
                  name="settings_default_reasoning"
                  className="select-input"
                  value={defaultEffort}
                  onChange={(e) => setDefaultEffort(e.target.value as ReasoningEffort)}
                  disabled={savingDefaults}
                >
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                </select>
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-row-info">
                <label className="settings-row-label" htmlFor="settings-memory-enabled">
                  Enable Persistent Local Memory
                </label>
                <span className="settings-row-desc">
                  Core profile facts + hybrid turn retrieval stored locally in SQLite.
                </span>
              </div>
              <div className="settings-row-control">
                <input
                  id="settings-memory-enabled"
                  name="settings_memory_enabled"
                  type="checkbox"
                  className="settings-switch-input"
                  checked={memoryEnabled}
                  onChange={(e) => setMemoryEnabled(e.target.checked)}
                  disabled={savingDefaults}
                />
              </div>
            </div>

            <div className="settings-row">
              <div className="settings-row-info">
                <label className="settings-row-label" htmlFor="settings-auto-episodic">
                  Auto-Summarize Sessions (Episodic Memory)
                </label>
                <span className="settings-row-desc">
                  Automatically distill long conversations into compact local summaries.
                </span>
              </div>
              <div className="settings-row-control">
                <input
                  id="settings-auto-episodic"
                  name="settings_auto_episodic"
                  type="checkbox"
                  className="settings-switch-input"
                  checked={autoEpisodic}
                  onChange={(e) => setAutoEpisodic(e.target.checked)}
                  disabled={savingDefaults}
                />
              </div>
            </div>
          </div>

          <div className="form-actions">
            <button type="submit" className="btn-primary" disabled={savingDefaults}>
              {savingDefaults ? "Saving..." : "Save Defaults"}
            </button>
          </div>
        </form>

        {defaultsNotice && (
          <div className="status-banner status-ok" role="status">
            {defaultsNotice}
          </div>
        )}
        {defaultsError && (
          <div className="status-banner status-err" role="alert">
            {defaultsError}
          </div>
        )}
      </section>

      <section
        className="settings-group external-send-security-card"
        aria-label="External Send and Write Security"
      >
        <div className="settings-group-header">
          <div className="settings-group-heading">
            <h2 className="settings-group-title">External Send &amp; Write Security (Tier 3)</h2>
            <p className="settings-group-desc">
              Kill-switch and step-up Send PIN required before outbound emails, PR merges, or
              external writes execute.
            </p>
          </div>
          <div className="settings-group-actions">
            <button
              type="button"
              className="btn-ghost btn-xs"
              disabled={loadingSecurity}
              onClick={() => void loadExternalSendSecurity()}
            >
              {loadingSecurity ? "Refreshing..." : "Refresh Security Status"}
            </button>
          </div>
        </div>

        {securityState ? (
          <>
            {securityState.is_locked && (
              <div className="status-banner status-err" role="alert">
                <strong>Send PIN Locked:</strong> Too many failed attempts. Retry in{" "}
                {securityState.retry_after_seconds}s
                {securityState.locked_until ? ` (until ${securityState.locked_until})` : ""}.
              </div>
            )}

            <div className="settings-rows-list">
              <div className="settings-row">
                <div className="settings-row-info">
                  <label className="settings-row-label" htmlFor="settings-external-send-toggle">
                    <span>Enable Tier 3 External Sends &amp; Writes</span>
                    <span
                      className={`pill ${securityState.pin_configured ? "pill-ok" : "pill-warn"}`}
                    >
                      {securityState.pin_configured ? "PIN Configured" : "PIN Not Set"}
                    </span>
                  </label>
                  <span className="settings-row-desc">
                    Read-only and draft actions remain governed by Tier 0/1; turning this OFF blocks
                    all Tier 3 external sends/writes immediately.
                  </span>
                </div>
                <div className="settings-row-control">
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    onClick={() => {
                      setPinNotice(null);
                      setPinError(null);
                      setChangePinModalOpen(true);
                    }}
                  >
                    {securityState.pin_configured ? "Change PIN" : "Set PIN"}
                  </button>
                  <button
                    type="button"
                    className="btn-ghost btn-xs"
                    disabled={!securityState.polkit_available}
                    title={
                      securityState.polkit_available
                        ? "Reset or clear Send PIN via OS Polkit (pkexec)"
                        : "pkexec is unavailable on this host"
                    }
                    onClick={() => {
                      setPolkitNotice(null);
                      setPolkitError(null);
                      setPolkitConfirmOpen(false);
                      setPolkitModalOpen(true);
                    }}
                  >
                    Reset via Polkit
                  </button>
                  <input
                    id="settings-external-send-toggle"
                    name="external_send_enabled"
                    type="checkbox"
                    className="settings-switch-input"
                    checked={securityState.external_send_enabled}
                    disabled={togglingExternalSend}
                    onChange={(e) => void handleToggleExternalSend(e.target.checked)}
                  />
                </div>
              </div>
            </div>

            {securityNotice && (
              <div className="status-banner status-ok" role="status">
                {securityNotice}
              </div>
            )}
            {securityError && (
              <div className="status-banner status-err" role="alert">
                {securityError}
              </div>
            )}
            {pinNotice && !changePinModalOpen && (
              <div className="status-banner status-ok" role="status">
                {pinNotice}
              </div>
            )}
            {polkitNotice && !polkitModalOpen && (
              <div className="status-banner status-ok" role="status">
                {polkitNotice}
              </div>
            )}
          </>
        ) : securityError ? (
          <div className="status-banner status-err" role="alert">
            {securityError}
          </div>
        ) : (
          <p className="muted-note">Loading external send security state...</p>
        )}
      </section>

      <section className="settings-group" aria-label="Modular System Prompt Editor">
        <div className="settings-group-header">
          <div className="settings-group-heading">
            <h2 className="settings-group-title">Modular System Prompt</h2>
            <p className="settings-group-desc">
              Edit individual prompt sections in a spacious side drawer without cluttering settings.
            </p>
          </div>
          <div className="settings-group-actions">
            <button
              type="button"
              className="btn-ghost btn-xs"
              aria-expanded={previewOpen}
              onClick={() => setPreviewOpen((prev) => !prev)}
            >
              {previewOpen ? "Hide Composed Preview" : "Preview Composed System Prompt"}
            </button>
            {confirmResetAll ? (
              <>
                <button
                  type="button"
                  className="btn-deny btn-xs"
                  onClick={() => void handleResetAll()}
                >
                  Confirm Reset All
                </button>
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => setConfirmResetAll(false)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setConfirmResetAll(true)}
              >
                Reset All Prompts
              </button>
            )}
          </div>
        </div>

        {previewOpen && (
          <div className="composed-preview-box">
            <div className="field-label">Composed Static System Prompt</div>
            <pre className="mono-preview">{composedPreview}</pre>
          </div>
        )}

        {loadingPrompts ? (
          <p className="muted-note">Loading prompt sections...</p>
        ) : (
          <div className="settings-rows-list">
            {sections.map((section) => {
              const currentDraft = drafts[section.key] ?? section.content;
              return (
                <div key={section.key} className="settings-row">
                  <div className="settings-row-info">
                    <div className="settings-row-label">
                      <span>{section.title}</span>
                      <span className="char-counter">{currentDraft.length} chars</span>
                      {section.is_customized && (
                        <span className="pill pill-amber">Customized</span>
                      )}
                      {section.warn_on_edit && !securityUnlocked && (
                        <span className="pill pill-neutral">Protected</span>
                      )}
                    </div>
                    <span className="settings-row-desc">
                      {summarizePromptPreview(currentDraft)}
                    </span>
                  </div>
                  <div className="settings-row-control">
                    <button
                      type="button"
                      className="btn-ghost btn-xs"
                      aria-label={`Edit ${section.title}`}
                      onClick={() => setEditingPromptKey(section.key)}
                    >
                      Edit
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {promptNotice && (
          <div className="status-banner status-ok" role="status">
            {promptNotice}
          </div>
        )}
        {promptError && (
          <div className="status-banner status-err" role="alert">
            {promptError}
          </div>
        )}
      </section>

      {/* Change Send PIN Modal */}
      {changePinModalOpen && securityState && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) {
              setChangePinModalOpen(false);
            }
          }}
        >
          <div
            className="modal-dialog"
            role="dialog"
            aria-modal="true"
            aria-label={securityState.pin_configured ? "Change Send PIN" : "Set Send PIN"}
          >
            <div className="modal-header">
              <div>
                <h3 className="modal-title">
                  {securityState.pin_configured
                    ? "Change Send PIN"
                    : "Set 6+ Character Send PIN"}
                </h3>
                <p className="settings-row-desc">
                  Step-up verification for Tier 3 external sends and writes.
                </p>
              </div>
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setChangePinModalOpen(false)}
              >
                Close
              </button>
            </div>
            <form
              className="modal-body"
              noValidate
              onSubmit={(e) => void handleUpdateSendPin(e)}
            >
              <input
                id="settings-send-pin-account"
                name="send_pin_account"
                type="text"
                autoComplete="username"
                value={userProfile?.display_name || "local-operator"}
                readOnly
                className="sr-only"
                aria-hidden="true"
                tabIndex={-1}
              />
              {securityState.pin_configured && (
                <div className="form-field">
                  <label className="field-label" htmlFor="settings-current-send-pin">
                    Current Send PIN
                  </label>
                  <input
                    id="settings-current-send-pin"
                    name="current_send_pin"
                    type="password"
                    autoComplete="current-password"
                    className="text-input"
                    placeholder="Enter current Send PIN"
                    value={currentSendPin}
                    onChange={(e) => setCurrentSendPin(e.target.value)}
                    disabled={savingSendPin || securityState.is_locked}
                  />
                </div>
              )}

              <div className="form-field">
                <label className="field-label" htmlFor="settings-new-send-pin">
                  New Send PIN (6+ chars)
                </label>
                <input
                  id="settings-new-send-pin"
                  name="new_send_pin"
                  type="password"
                  autoComplete="new-password"
                  className="text-input"
                  placeholder="At least 6 characters"
                  value={newSendPin}
                  onChange={(e) => setNewSendPin(e.target.value)}
                  disabled={
                    savingSendPin || (securityState.pin_configured && securityState.is_locked)
                  }
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor="settings-confirm-send-pin">
                  Confirm New Send PIN
                </label>
                <input
                  id="settings-confirm-send-pin"
                  name="confirm_send_pin"
                  type="password"
                  autoComplete="new-password"
                  className="text-input"
                  placeholder="Re-enter new Send PIN"
                  value={confirmSendPin}
                  onChange={(e) => setConfirmSendPin(e.target.value)}
                  disabled={
                    savingSendPin || (securityState.pin_configured && securityState.is_locked)
                  }
                />
              </div>

              {pinNotice && (
                <div className="status-banner status-ok" role="status">
                  {pinNotice}
                </div>
              )}
              {pinError && (
                <div className="status-banner status-err" role="alert">
                  {pinError}
                </div>
              )}

              <div className="modal-footer">
                <button
                  type="button"
                  className="btn-ghost"
                  onClick={() => setChangePinModalOpen(false)}
                >
                  Close
                </button>
                <button
                  type="submit"
                  className="btn-primary"
                  disabled={
                    savingSendPin || (securityState.pin_configured && securityState.is_locked)
                  }
                >
                  {savingSendPin
                    ? "Saving PIN..."
                    : securityState.pin_configured
                      ? "Update Send PIN"
                      : "Set Send PIN"}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Reset Send PIN via OS Polkit Modal */}
      {polkitModalOpen && securityState && (
        <div
          className="modal-backdrop"
          role="presentation"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) {
              setPolkitModalOpen(false);
              setPolkitConfirmOpen(false);
            }
          }}
        >
          <div
            className="modal-dialog"
            role="dialog"
            aria-modal="true"
            aria-label="Reset Send PIN via OS Polkit"
          >
            <div className="modal-header">
              <div>
                <h3 className="modal-title">Forgot PIN? Reset via OS Polkit (pkexec)</h3>
                <p className="settings-row-desc">
                  Authorize with your Fedora user password via OS Polkit to clear a forgotten PIN
                  and unlock any lockout, or optionally set a replacement 6+ character PIN.
                </p>
              </div>
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => {
                  setPolkitModalOpen(false);
                  setPolkitConfirmOpen(false);
                }}
              >
                Close
              </button>
            </div>
            <div className="modal-body">
              <div className="form-field">
                <label className="field-label" htmlFor="settings-polkit-new-pin">
                  Optional Replacement PIN
                </label>
                <input
                  id="settings-polkit-new-pin"
                  name="polkit_new_pin"
                  type="password"
                  autoComplete="new-password"
                  className="text-input"
                  placeholder="Leave blank to clear PIN"
                  value={polkitNewPin}
                  onChange={(e) => setPolkitNewPin(e.target.value)}
                  disabled={polkitBusy || !securityState.polkit_available}
                />
              </div>

              <div className="form-field">
                <label className="field-label" htmlFor="settings-polkit-confirm-pin">
                  Confirm Replacement PIN
                </label>
                <input
                  id="settings-polkit-confirm-pin"
                  name="polkit_confirm_pin"
                  type="password"
                  autoComplete="new-password"
                  className="text-input"
                  placeholder="Repeat replacement PIN"
                  value={polkitConfirmPin}
                  onChange={(e) => setPolkitConfirmPin(e.target.value)}
                  disabled={polkitBusy || !securityState.polkit_available}
                />
              </div>

              {!securityState.polkit_available && (
                <p className="muted-note">
                  <code>pkexec</code> is unavailable on this host; OS Polkit reset is disabled.
                </p>
              )}

              {polkitBusy && (
                <div className="status-banner" role="status">
                  Waiting for OS Polkit authentication prompt...
                </div>
              )}
              {polkitNotice && (
                <div className="status-banner status-ok" role="status">
                  {polkitNotice}
                </div>
              )}
              {polkitError && (
                <div className="status-banner status-err" role="alert">
                  {polkitError}
                </div>
              )}

              <div className="modal-footer">
                {polkitConfirmOpen ? (
                  <>
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={polkitBusy}
                      onClick={() => setPolkitConfirmOpen(false)}
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      className="btn-deny"
                      disabled={polkitBusy || !securityState.polkit_available}
                      onClick={() => void handleConfirmPolkitReset()}
                    >
                      {polkitBusy
                        ? "Waiting for OS Polkit authentication prompt..."
                        : "Confirm Polkit Reset"}
                    </button>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      className="btn-ghost"
                      onClick={() => setPolkitModalOpen(false)}
                    >
                      Close
                    </button>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={polkitBusy || !securityState.polkit_available}
                      onClick={handleRequestPolkitReset}
                    >
                      {polkitBusy
                        ? "Waiting for OS Polkit authentication prompt..."
                        : "Reset PIN via OS Password (pkexec)"}
                    </button>
                  </>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* System Prompt Section Editor Slide-Over Drawer */}
      <SlideDrawer
        open={Boolean(editingSection)}
        onClose={() => setEditingPromptKey(null)}
        title={editingSection?.title ?? "Edit Prompt Section"}
        subtitle={editingSection?.description}
        ariaLabel={editingSection ? `Edit ${editingSection.title}` : "Edit Prompt Section"}
        width="lg"
        headerActions={
          editingSection && (
            <>
              <span className="char-counter">{editingDraft.length} chars</span>
              {editingSection.warn_on_edit && securityUnlocked && (
                <button
                  type="button"
                  className="btn-ghost btn-xs"
                  onClick={() => setSecurityUnlocked(false)}
                >
                  Re-lock
                </button>
              )}
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => void handleResetSection(editingSection.key)}
              >
                Reset
              </button>
            </>
          )
        }
      >
        {editingSection && (
          <form
            className="prompt-sections-form"
            onSubmit={(e) => void handleSavePromptSection(e, editingSection)}
          >
            {editingSection.warn_on_edit && !securityUnlocked && (
              <div className="security-warning-callout" role="note">
                <div>
                  <strong>Security Guardrails Locked:</strong> Weakening these instructions can
                  degrade policy tier honesty, dry-run transparency, and DLP discipline.
                </div>
                <button
                  type="button"
                  className="btn-deny btn-xs"
                  onClick={() => setSecurityUnlocked(true)}
                >
                  I understand — Unlock Security Guardrails
                </button>
              </div>
            )}

            <div className="form-field">
              <label
                className="field-label"
                htmlFor={`prompt-section-${editingSection.key}`}
              >
                {editingSection.title}
              </label>
              <textarea
                id={`prompt-section-${editingSection.key}`}
                name={`prompt_section_${editingSection.key}`}
                className="composer-input prompt-textarea"
                rows={16}
                value={editingDraft}
                readOnly={isEditingSecurityLocked}
                disabled={isEditingSecurityLocked || savingPrompts}
                onChange={(e) =>
                  setDrafts((prev) => ({
                    ...prev,
                    [editingSection.key]: e.target.value,
                  }))
                }
              />
            </div>

            {promptNotice && (
              <div className="status-banner status-ok" role="status">
                {promptNotice}
              </div>
            )}
            {promptError && (
              <div className="status-banner status-err" role="alert">
                {promptError}
              </div>
            )}

            <div className="modal-footer">
              <button
                type="button"
                className="btn-ghost"
                onClick={() => setEditingPromptKey(null)}
              >
                Close
              </button>
              <button
                type="submit"
                className="btn-primary"
                disabled={savingPrompts || isEditingSecurityLocked}
              >
                {savingPrompts ? "Saving..." : "Save Prompt Changes"}
              </button>
            </div>
          </form>
        )}
      </SlideDrawer>
    </div>
  );
}
