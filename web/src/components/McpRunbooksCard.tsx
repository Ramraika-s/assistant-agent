import { useState } from "react";

const GOOGLE_CLI_CMD = "daemon/.venv/bin/python scripts/setup_google_oauth.py";
const GITHUB_CLI_CMD = "daemon/.venv/bin/python scripts/setup_github_auth.py";

export function McpRunbooksCard() {
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const handleCopy = async (key: string, text: string) => {
    try {
      if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
      }
      setCopiedKey(key);
      window.setTimeout(() => {
        setCopiedKey((prev) => (prev === key ? null : prev));
      }, 2000);
    } catch {
      setCopiedKey(key);
    }
  };

  return (
    <section className="panel-card" aria-label="Setup and Troubleshooting Runbooks">
      <div className="panel-header-row">
        <div>
          <h2 className="panel-title">Setup &amp; Troubleshooting Runbooks</h2>
          <p className="page-subtitle">
            Step-by-step Cloud Console, PAT scope, multi-account routing, and security checklists.
          </p>
        </div>
      </div>

      <div className="runbooks-stack">
        {/* 1. Google Workspace Setup, Multi-Account & Avoiding 7-Day Token Expiry */}
        <details className="runbook-accordion">
          <summary className="runbook-summary">
            <span>Google Workspace Setup, Multi-Account &amp; Avoiding 7-Day Token Expiry</span>
            <span className="pill pill-mcp">@google</span>
          </summary>
          <div className="runbook-body">
            <ol className="runbook-list">
              <li>
                <strong>Create Desktop OAuth Client:</strong> In Google Cloud Console, set OAuth
                Consent Screen user type to <strong>External</strong> (so personal Gmail accounts
                work), enable <strong>Gmail API</strong>, <strong>Google Calendar API</strong>,
                and <strong>Google Drive API</strong>, then create an OAuth Client ID of type{" "}
                <strong>Desktop app</strong> and upload <code>google_client_secret.json</code> in
                the <code>@google</code> card above.
              </li>
              <li>
                <strong>Avoid 7-Day Token Expiry:</strong> On the OAuth Consent Screen Audience page,
                click <strong>Publish App → In production</strong> (leave verification unverified —
                personal apps allow up to 100 users). During consent, click{" "}
                <em>Advanced → Go to app (unsafe)</em> once per account so refresh tokens stay
                long-lived instead of expiring every 7 days in Testing mode.
              </li>
              <li>
                <strong>Multi-Account Routing:</strong> Leaving <code>account=&quot;&quot;</code>{" "}
                uses your <strong>Default</strong> account; passing{" "}
                <code>account=&quot;all&quot;</code> runs a read-only fan-out across all enabled
                accounts; passing a slug ID (e.g. <code>personal</code>) or display name (e.g.{" "}
                <code>College Gmail</code>) targets that exact account.
              </li>
              <li>
                <strong>Per-Account Controls:</strong> Use <strong>Edit</strong> to rename,{" "}
                <strong>Pause / Resume</strong> to temporarily exclude an account,{" "}
                <strong>Services</strong> checkboxes to toggle Gmail/Calendar/Drive, or{" "}
                <strong>Remove</strong> with <em>Revoke token with Google</em> checked.
              </li>
            </ol>
            <div className="builtin-external-cmd-row">
              <code className="custom-mcp-cmd-code">{GOOGLE_CLI_CMD}</code>
              <button
                type="button"
                className="btn-ghost btn-xs"
                aria-label="Copy Google CLI setup command"
                onClick={() => void handleCopy("google", GOOGLE_CLI_CMD)}
              >
                {copiedKey === "google" ? "Copied" : "Copy CLI Fallback"}
              </button>
            </div>
          </div>
        </details>

        {/* 2. GitHub Fine-Grained PAT Scopes, Multi-Account & Swapping Tokens */}
        <details className="runbook-accordion">
          <summary className="runbook-summary">
            <span>GitHub Fine-Grained PAT Scopes, Multi-Account &amp; Swapping Tokens</span>
            <span className="pill pill-mcp">@github</span>
          </summary>
          <div className="runbook-body">
            <ol className="runbook-list">
              <li>
                <strong>Recommended Fine-Grained PAT Permissions:</strong> Grant{" "}
                <strong>Metadata: Read-only</strong>, <strong>Contents: Read-only</strong> (or{" "}
                <strong>Read &amp; write</strong> for PR merges),{" "}
                <strong>Issues: Read &amp; write</strong>,{" "}
                <strong>Pull requests: Read &amp; write</strong>, and{" "}
                <strong>Actions: Read-only</strong>.
              </li>
              <li>
                <strong>Classic PAT / gh CLI Import:</strong> Use a classic <code>repo</code> PAT or
                run <code>gh auth login</code> and click <strong>Import from gh CLI</strong> when
                working across forks, cross-repo PRs, or organizations that restrict Fine-Grained
                PATs.
              </li>
              <li>
                <strong>Multi-Account &amp; Zero-Downtime Token Rotation:</strong> Connect multiple
                accounts (e.g. <code>personal</code>, <code>work</code>) and click{" "}
                <strong>Swap Token</strong> on any row to rotate its PAT or re-import from{" "}
                <code>gh</code> CLI without losing account settings or history.
              </li>
            </ol>
            <div className="builtin-external-cmd-row">
              <code className="custom-mcp-cmd-code">{GITHUB_CLI_CMD}</code>
              <button
                type="button"
                className="btn-ghost btn-xs"
                aria-label="Copy GitHub CLI setup command"
                onClick={() => void handleCopy("github", GITHUB_CLI_CMD)}
              >
                {copiedKey === "github" ? "Copied" : "Copy CLI Fallback"}
              </button>
            </div>
          </div>
        </details>

        {/* 3. Troubleshooting, Security & Common Fixes */}
        <details className="runbook-accordion">
          <summary className="runbook-summary">
            <span>Troubleshooting, Security &amp; Common Fixes</span>
            <span className="pill pill-neutral">Runbook</span>
          </summary>
          <div className="runbook-body">
            <ul className="runbook-list">
              <li>
                <strong>
                  Google <code>invalid_grant</code> / 7-day expiry:
                </strong>{" "}
                Switch the Cloud Console OAuth Audience from <em>Testing</em> to{" "}
                <strong>In production</strong>, then click <strong>Re-authorize</strong> on the
                account row.
              </li>
              <li>
                <strong>
                  Google <code>403 Access denied</code> / <code>client_user_mismatch</code>:
                </strong>{" "}
                Ensure the Consent Screen user type is <strong>External</strong> (not Internal) and
                either publish to production or add the Gmail address under{" "}
                <strong>Test users</strong>.
              </li>
              <li>
                <strong>
                  GitHub <code>403 Resource not accessible by personal access token</code>:
                </strong>{" "}
                Grant the missing repository permissions or organization PAT approval, or swap to{" "}
                <code>gh</code> CLI / a classic <code>repo</code> PAT.
              </li>
              <li>
                <strong>
                  Custom MCP <code>Connection closed</code>:
                </strong>{" "}
                The daemon service runs with systemd <code>PrivateTmp=yes</code>. Never place MCP
                scripts or sockets under <code>/tmp</code>; use full executable paths under your
                workspace or <code>/usr/bin</code>.
              </li>
              <li>
                <strong>Tier 3 Write Blocked / Forgotten Send PIN:</strong> Verify the per-account{" "}
                <strong>Allow Writes</strong> toggle above, enable the global{" "}
                <strong>External Sends</strong> kill-switch in <strong>Settings</strong>, or use
                the 2-step <strong>OS Polkit (<code>pkexec</code>) PIN Reset</strong> in{" "}
                <strong>Settings</strong>.
              </li>
              <li>
                <strong>Token Security Model:</strong> All secrets are written with{" "}
                <code>0600</code> permissions inside <code>runtime/credentials/</code>, never exposed
                to the LLM, UI, or logs, and protected by runtime exact-secret DLP redaction plus
                Tier 4 shell/URL exfiltration blocks.
              </li>
            </ul>
          </div>
        </details>
      </div>
    </section>
  );
}
