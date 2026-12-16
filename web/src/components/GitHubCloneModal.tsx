import { useEffect, useState, type FormEvent } from "react";

import { DaemonApiError } from "../lib/api";
import type { CloneWorkspaceRepoRequest, WorkspaceRepoResponse } from "../types";

interface GitHubCloneModalProps {
  open: boolean;
  onClose: () => void;
  onConfirmClone: (
    payload: Omit<CloneWorkspaceRepoRequest, "session_id">,
  ) => Promise<WorkspaceRepoResponse>;
}

function deriveRepoSlugPreview(rawUrl: string): string {
  const cleaned = rawUrl.trim();
  const httpsMatch = cleaned.match(/^https:\/\/github\.com\/([A-Za-z0-9._-]+)\/([A-Za-z0-9._-]+?)(?:\.git)?\/?$/);
  if (httpsMatch) {
    return `${httpsMatch[1]}__${httpsMatch[2]}`;
  }
  const sshMatch = cleaned.match(/^git@github\.com:([A-Za-z0-9._-]+)\/([A-Za-z0-9._-]+?)(?:\.git)?$/);
  if (sshMatch) {
    return `${sshMatch[1]}__${sshMatch[2]}`;
  }
  return "<owner>__<repo>";
}

export function GitHubCloneModal({
  open,
  onClose,
  onConfirmClone,
}: GitHubCloneModalProps) {
  const [repoUrl, setRepoUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [cloneMode, setCloneMode] = useState<"shallow" | "full">("shallow");
  const [allowPrivateAuth, setAllowPrivateAuth] = useState(false);
  const [cloning, setCloning] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [privateAuthPrompt, setPrivateAuthPrompt] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      setRepoUrl("");
      setBranch("");
      setCloneMode("shallow");
      setAllowPrivateAuth(false);
      setCloning(false);
      setError(null);
      setPrivateAuthPrompt(null);
    }
  }, [open]);

  useEffect(() => {
    if (!open) {
      return;
    }
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !cloning) {
        onClose();
      }
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [cloning, onClose, open]);

  if (!open) {
    return null;
  }

  const runClone = async (usePrivateAuth: boolean) => {
    const trimmedUrl = repoUrl.trim();
    if (!trimmedUrl) {
      setError("Please enter a valid GitHub repository URL.");
      return;
    }
    setCloning(true);
    setError(null);
    setPrivateAuthPrompt(null);
    try {
      await onConfirmClone({
        repo_url: trimmedUrl,
        full_clone: cloneMode === "full",
        allow_private_auth: usePrivateAuth,
        branch: branch.trim() || null,
      });
      onClose();
    } catch (err) {
      if (
        err instanceof DaemonApiError &&
        err.status === 403 &&
        (err.code === "private_repo_auth_required" || /private/i.test(err.detail))
      ) {
        setPrivateAuthPrompt(err.detail);
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setCloning(false);
    }
  };

  const handleSubmit = (event: FormEvent) => {
    event.preventDefault();
    void runClone(allowPrivateAuth);
  };

  const slugPreview = deriveRepoSlugPreview(repoUrl);

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !cloning) {
          onClose();
        }
      }}
    >
      <div
        className="modal-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Clone GitHub Repository"
      >
        <div className="modal-header">
          <div>
            <h2 className="modal-title">Clone GitHub Repository</h2>
            <p className="muted-note">
              Confirm clone target, depth, and credentials before downloading.
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost btn-xs"
            aria-label="Close clone dialog"
            disabled={cloning}
            onClick={onClose}
          >
            ×
          </button>
        </div>

        <form className="modal-body" onSubmit={handleSubmit}>
          <div className="form-field">
            <label className="field-label" htmlFor="github-clone-url">
              GitHub Repository URL
            </label>
            <input
              id="github-clone-url"
              name="github_repo_url"
              type="text"
              className="text-input"
              placeholder="https://github.com/owner/repo"
              value={repoUrl}
              onChange={(e) => setRepoUrl(e.target.value)}
              disabled={cloning}
              autoFocus
            />
          </div>

          <div className="modal-two-col">
            <div className="form-field">
              <label className="field-label" htmlFor="github-clone-mode">
                Clone Depth
              </label>
              <select
                id="github-clone-mode"
                name="github_clone_mode"
                className="select-input"
                value={cloneMode}
                onChange={(e) => setCloneMode(e.target.value as "shallow" | "full")}
                disabled={cloning}
              >
                <option value="shallow">Shallow clone (--depth 1, fast &amp; read-only)</option>
                <option value="full">Full clone (complete history for deeper agent work)</option>
              </select>
            </div>

            <div className="form-field">
              <label className="field-label" htmlFor="github-clone-branch">
                Branch (optional)
              </label>
              <input
                id="github-clone-branch"
                name="github_repo_branch"
                type="text"
                className="text-input"
                placeholder="default branch"
                value={branch}
                onChange={(e) => setBranch(e.target.value)}
                disabled={cloning}
              />
            </div>
          </div>

          <label className="clone-checkbox-row" htmlFor="github-clone-private-auth">
            <input
              id="github-clone-private-auth"
              name="github_allow_private_auth"
              type="checkbox"
              checked={allowPrivateAuth}
              onChange={(e) => setAllowPrivateAuth(e.target.checked)}
              disabled={cloning}
            />
            <span>
              Allow local <code>gh</code> CLI / SSH credentials (required only for private
              repositories)
            </span>
          </label>

          <div className="clone-safety-banner">
            <strong>Destination &amp; Safety:</strong> Clones into{" "}
            <code>runtime/workspace/repos/{slugPreview}</code> with{" "}
            <code>core.hooksPath=/dev/null</code>, <code>120s</code> timeout, and{" "}
            <code>.gitignore</code>-aware recursive file tree indexing.
          </div>

          {privateAuthPrompt && (
            <div className="clone-private-gate" role="alert">
              <div className="clone-private-gate-text">
                <strong>Private Repository Permission Required:</strong> {privateAuthPrompt}
              </div>
              <button
                type="button"
                className="btn-primary btn-xs"
                disabled={cloning}
                onClick={() => {
                  setAllowPrivateAuth(true);
                  void runClone(true);
                }}
              >
                {cloning ? "Retrying Clone..." : "Enable Private Auth & Retry Clone"}
              </button>
            </div>
          )}

          {error && (
            <div className="status-banner status-err" role="alert">
              {error}
            </div>
          )}

          <div className="modal-footer">
            <button
              type="button"
              className="btn-ghost"
              disabled={cloning}
              onClick={onClose}
            >
              Cancel
            </button>
            <button
              type="submit"
              className="btn-primary"
              disabled={cloning || !repoUrl.trim()}
            >
              {cloning ? "Cloning Repository..." : "Confirm & Clone"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
