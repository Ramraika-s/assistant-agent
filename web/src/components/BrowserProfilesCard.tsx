import { useCallback, useEffect, useRef, useState } from "react";

import { DaemonApiClient } from "../lib/api";
import type { BrowserProfileId, BrowserProfileSummary } from "../types";

export function formatBrowserBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return "0 B";
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  if (bytes < 1024 * 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(1)} MiB`;
  }
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(1)} GiB`;
}

interface BrowserProfilesCardProps {
  client: DaemonApiClient;
  onWebLlmReset?: () => void;
}

type ConfirmAction =
  | { profileId: BrowserProfileId; kind: "clear_cache" }
  | { profileId: BrowserProfileId; kind: "reset_data" };

export function BrowserProfilesCard({
  client,
  onWebLlmReset,
}: BrowserProfilesCardProps) {
  const [profiles, setProfiles] = useState<BrowserProfileSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const loadedOnceRef = useRef(false);
  const [busyProfileId, setBusyProfileId] = useState<BrowserProfileId | null>(null);
  const [confirmAction, setConfirmAction] = useState<ConfirmAction | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadProfiles = useCallback(async () => {
    setLoading(true);
    try {
      const res = await client.getBrowserProfiles();
      setProfiles(Array.isArray(res.profiles) ? res.profiles : []);
      setErrorMsg(null);
    } catch (err) {
      if (loadedOnceRef.current) {
        setErrorMsg(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setLoading(false);
      loadedOnceRef.current = true;
    }
  }, [client]);

  useEffect(() => {
    void loadProfiles();
  }, [loadProfiles]);

  const handleConfirmClearCache = async (profile: BrowserProfileSummary) => {
    if (busyProfileId) {
      return;
    }
    setBusyProfileId(profile.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.clearBrowserProfileCache(profile.id);
      setConfirmAction(null);
      setNotice(
        `Cleared ${formatBrowserBytes(res.cleared_bytes)} cache from ${profile.label} (remaining ${formatBrowserBytes(res.remaining_bytes)}).`,
      );
      await loadProfiles();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProfileId(null);
    }
  };

  const handleConfirmResetData = async (profile: BrowserProfileSummary) => {
    if (busyProfileId) {
      return;
    }
    setBusyProfileId(profile.id);
    setNotice(null);
    setErrorMsg(null);
    try {
      const res = await client.resetBrowserProfileData(profile.id);
      setConfirmAction(null);
      setNotice(
        `Reset all data for ${profile.label} (freed ${formatBrowserBytes(res.cleared_bytes)}).`,
      );
      await loadProfiles();
      if (profile.id === "web_llm") {
        onWebLlmReset?.();
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyProfileId(null);
    }
  };

  return (
    <section className="panel-card" aria-label="Browser Profiles and Cache">
      <div className="panel-header-row">
        <div>
          <h2 className="panel-title">Browser Profiles &amp; Cache</h2>
          <p className="page-subtitle">
            Inspect disk usage and clear caches or reset isolated browser profiles for Web-LLM
            and Browser MCP independently.
          </p>
        </div>
        <button
          type="button"
          className="btn-ghost btn-xs"
          disabled={loading || Boolean(busyProfileId)}
          onClick={() => void loadProfiles()}
        >
          {loading ? "Refreshing..." : "Refresh"}
        </button>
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

      {profiles.length === 0 ? (
        <p className="muted-note">
          {loading ? "Loading browser profiles..." : "No browser profiles reported."}
        </p>
      ) : (
        <div className="browser-profiles-list">
          {profiles.map((profile) => {
            const isEmptyMissing = !profile.exists && profile.total_bytes === 0;
            const isBusy = busyProfileId === profile.id;
            const isConfirmingClear =
              confirmAction?.profileId === profile.id && confirmAction.kind === "clear_cache";
            const isConfirmingReset =
              confirmAction?.profileId === profile.id && confirmAction.kind === "reset_data";
            const statusBadge = profile.is_active
              ? { label: "Active", cls: "pill pill-ok" }
              : profile.exists
                ? { label: "Closed", cls: "pill pill-neutral" }
                : { label: "Not created yet", cls: "pill pill-neutral" };

            return (
              <article
                key={profile.id}
                className="browser-profile-row"
                aria-label={profile.label}
              >
                <div className="browser-profile-main">
                  <div className="browser-profile-title-line">
                    <strong>{profile.label}</strong>
                    <span className={statusBadge.cls}>{statusBadge.label}</span>
                  </div>

                  <code className="tool-name mono-path" title={profile.path}>
                    {profile.path}
                  </code>

                  <div className="browser-profile-sizes">
                    <span className="pill pill-neutral">
                      Total Size: {formatBrowserBytes(profile.total_bytes)}
                    </span>
                    <span className="pill pill-neutral">
                      Cache Size: {formatBrowserBytes(profile.cache_bytes)}
                    </span>
                  </div>
                </div>

                <div className="browser-profile-actions">
                  {isConfirmingClear ? (
                    <div className="browser-profile-confirm">
                      <span className="muted-note">Keep logins &amp; cookies?</span>
                      <button
                        type="button"
                        className="btn-primary btn-xs"
                        disabled={isBusy}
                        onClick={() => void handleConfirmClearCache(profile)}
                      >
                        {isBusy ? "Clearing..." : "Confirm Clear Cache"}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => setConfirmAction(null)}
                      >
                        Cancel
                      </button>
                    </div>
                  ) : isConfirmingReset ? (
                    <div className="browser-profile-confirm">
                      <span className="muted-note">Wipes logins, cookies &amp; cache!</span>
                      <button
                        type="button"
                        className="btn-deny btn-xs"
                        disabled={isBusy}
                        onClick={() => void handleConfirmResetData(profile)}
                      >
                        {isBusy ? "Resetting..." : "Confirm Reset"}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isBusy}
                        onClick={() => setConfirmAction(null)}
                      >
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <>
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        disabled={isEmptyMissing || Boolean(busyProfileId)}
                        title={
                          isEmptyMissing
                            ? "Profile directory has not been created yet."
                            : "Keep logins & cookies"
                        }
                        onClick={() =>
                          setConfirmAction({ profileId: profile.id, kind: "clear_cache" })
                        }
                      >
                        Clear Cache Only
                      </button>
                      <button
                        type="button"
                        className="btn-deny btn-xs"
                        disabled={isEmptyMissing || Boolean(busyProfileId)}
                        title={
                          isEmptyMissing
                            ? "Profile directory has not been created yet."
                            : "Wipes logins, cookies & cache"
                        }
                        onClick={() =>
                          setConfirmAction({ profileId: profile.id, kind: "reset_data" })
                        }
                      >
                        Reset All Data
                      </button>
                    </>
                  )}
                </div>
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
