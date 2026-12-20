import { useCallback, useEffect, useRef, useState } from "react";

import { DaemonApiClient, DaemonApiError } from "../lib/api";
import type {
  AuditJobResponse,
  BackupItemResponse,
  CleanupResponse,
  CreateBackupResponse,
  DataFilesListResponse,
  OpsDoctorResponse,
  OpsServiceName,
  OpsStatusResponse,
  ServiceLogsResponse,
  SqliteCheckpointResponse,
  VerifyBackupResponse,
  WorkspaceAttachmentResponse,
  WorkspaceRepoResponse,
} from "../types";

interface OperationsViewProps {
  client: DaemonApiClient;
}

const SERVICE_OPTIONS: Array<{ value: OpsServiceName; label: string }> = [
  { value: "daemon", label: "Daemon (assistant-agent-daemon)" },
  { value: "llm", label: "LLM Router (assistant-agent-llm)" },
  { value: "searxng", label: "SearXNG (assistant-agent-searxng)" },
  { value: "krunner", label: "KRunner (assistant-agent-krunner)" },
  { value: "tray", label: "Tray (assistant-agent-tray)" },
];

const DIRECTORY_ORDER = [
  "backups",
  "screenshots",
  "uploads",
  "browser-artifacts",
  "workspace",
  "browser-profile",
];

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) {
    return "0 B";
  }
  if (bytes < 1024) {
    return `${Math.round(bytes)} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KiB`;
  }
  if (bytes < 1024 * 1024 * 1024) {
    return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
  }
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GiB`;
}

function buildDoctorExportFilename(timestampIso?: string): string {
  const dt = timestampIso ? new Date(timestampIso) : new Date();
  const safeDt = Number.isNaN(dt.getTime()) ? new Date() : dt;
  const pad = (n: number) => String(n).padStart(2, "0");
  const stamp =
    `${safeDt.getUTCFullYear()}${pad(safeDt.getUTCMonth() + 1)}${pad(safeDt.getUTCDate())}` +
    `-${pad(safeDt.getUTCHours())}${pad(safeDt.getUTCMinutes())}${pad(safeDt.getUTCSeconds())}`;
  return `assistant-agent-doctor-${stamp}.json`;
}

function doctorStatusPillClass(status: "pass" | "warn" | "fail"): string {
  if (status === "pass") return "pill pill-ok";
  if (status === "warn") return "pill pill-amber";
  return "pill pill-err";
}

function auditStatusPillClass(status: AuditJobResponse["status"]): string {
  if (status === "passed") return "pill pill-ok";
  if (status === "running") return "pill pill-amber";
  if (status === "failed") return "pill pill-err";
  return "pill pill-neutral";
}

function parseResourceBars(details: Record<string, unknown>): Array<{
  label: string;
  usedText: string;
  pct: number;
}> {
  const bars: Array<{ label: string; usedText: string; pct: number }> = [];
  const ramTotal = typeof details.ram_total_gib === "number" ? details.ram_total_gib : null;
  const ramAvail = typeof details.ram_available_gib === "number" ? details.ram_available_gib : null;
  if (ramTotal && ramTotal > 0 && ramAvail !== null) {
    const used = Math.max(0, ramTotal - ramAvail);
    const pct = Math.min(100, Math.max(0, (used / ramTotal) * 100));
    bars.push({
      label: "System RAM",
      usedText: `${used.toFixed(2)} / ${ramTotal.toFixed(2)} GiB`,
      pct,
    });
  }
  const vramUsed = typeof details.vram_used_mib === "number" ? details.vram_used_mib : null;
  const vramTotal = typeof details.vram_total_mib === "number" ? details.vram_total_mib : null;
  if (vramTotal && vramTotal > 0 && vramUsed !== null) {
    const pct = Math.min(100, Math.max(0, (vramUsed / vramTotal) * 100));
    bars.push({
      label: "iGPU VRAM",
      usedText: `${vramUsed.toFixed(1)} / ${vramTotal.toFixed(1)} MiB`,
      pct,
    });
  }
  const gttUsed = typeof details.gtt_used_mib === "number" ? details.gtt_used_mib : null;
  const gttTotal = typeof details.gtt_total_mib === "number" ? details.gtt_total_mib : null;
  if (gttTotal && gttTotal > 0 && gttUsed !== null) {
    const pct = Math.min(100, Math.max(0, (gttUsed / gttTotal) * 100));
    bars.push({
      label: "iGPU GTT",
      usedText: `${gttUsed.toFixed(1)} / ${gttTotal.toFixed(1)} MiB`,
      pct,
    });
  }
  return bars;
}

export function OperationsView({ client }: OperationsViewProps) {
  // 1. Storage & SQLite WAL Checkpoint state
  const [opsStatus, setOpsStatus] = useState<OpsStatusResponse | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [checkpointing, setCheckpointing] = useState(false);
  const [checkpointResult, setCheckpointResult] = useState<SqliteCheckpointResponse | null>(null);

  // 2. Backup Manager state
  const [backups, setBackups] = useState<BackupItemResponse[]>([]);
  const [backupsLoading, setBackupsLoading] = useState(false);
  const [backupKeep, setBackupKeep] = useState(7);
  const [creatingBackup, setCreatingBackup] = useState(false);
  const [createdBackup, setCreatedBackup] = useState<CreateBackupResponse | null>(null);
  const [verifyingName, setVerifyingName] = useState<string | null>(null);
  const [verifyResults, setVerifyResults] = useState<Record<string, VerifyBackupResponse>>({});
  const [confirmDeleteBackup, setConfirmDeleteBackup] = useState<string | null>(null);
  const [deletingBackup, setDeletingBackup] = useState<string | null>(null);
  const [backupBanner, setBackupBanner] = useState<string | null>(null);
  const [backupError, setBackupError] = useState<string | null>(null);

  // 3. Cleanup Preview & Apply state
  const [cleanupDays, setCleanupDays] = useState(7);
  const [cleanupPreview, setCleanupPreview] = useState<CleanupResponse | null>(null);
  const [cleanupLoading, setCleanupLoading] = useState(false);
  const [applyingCleanup, setApplyingCleanup] = useState(false);
  const [confirmApplyCleanup, setConfirmApplyCleanup] = useState(false);
  const [cleanupBanner, setCleanupBanner] = useState<string | null>(null);
  const [cleanupError, setCleanupError] = useState<string | null>(null);
  const [showProtectedPaths, setShowProtectedPaths] = useState(false);

  // 4. Doctor state
  const [doctorReport, setDoctorReport] = useState<OpsDoctorResponse | null>(null);
  const [doctorRunning, setDoctorRunning] = useState(false);
  const [doctorError, setDoctorError] = useState<string | null>(null);

  // 5. Full-Stack Audit Runner state
  const [auditJob, setAuditJob] = useState<AuditJobResponse>({
    status: "idle",
    job_id: null,
    started_at: null,
    finished_at: null,
    duration_ms: null,
    exit_code: null,
    output_lines: [],
  });
  const [auditStarting, setAuditStarting] = useState(false);
  const [auditError, setAuditError] = useState<string | null>(null);

  // 6. Service Logs state
  const [logService, setLogService] = useState<OpsServiceName>("daemon");
  const [logLines, setLogLines] = useState(50);
  const [logsData, setLogsData] = useState<ServiceLogsResponse | null>(null);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState<string | null>(null);
  const [logsCopied, setLogsCopied] = useState(false);

  // 7. Personal data/ Vault state
  const [dataVault, setDataVault] = useState<DataFilesListResponse | null>(null);
  const [dataLoading, setDataLoading] = useState(false);
  const [dataError, setDataError] = useState<string | null>(null);
  const [dataBanner, setDataBanner] = useState<string | null>(null);
  const [dataSearch, setDataSearch] = useState("");
  const [dataUploadFolder, setDataUploadFolder] = useState("files");
  const [dataUploading, setDataUploading] = useState(false);
  const [dataReindexing, setDataReindexing] = useState(false);
  const [confirmDeleteDataPath, setConfirmDeleteDataPath] = useState<string | null>(null);
  const [deletingDataPath, setDeletingDataPath] = useState<string | null>(null);
  const dataUploadInputRef = useRef<HTMLInputElement | null>(null);

  // 8. Workspace Attachments & Cloned Repositories state
  const [wsAttachments, setWsAttachments] = useState<WorkspaceAttachmentResponse[]>([]);
  const [wsAttachmentsBytes, setWsAttachmentsBytes] = useState(0);
  const [wsRepos, setWsRepos] = useState<WorkspaceRepoResponse[]>([]);
  const [wsReposBytes, setWsReposBytes] = useState(0);
  const [wsLoading, setWsLoading] = useState(false);
  const [wsError, setWsError] = useState<string | null>(null);
  const [wsBanner, setWsBanner] = useState<string | null>(null);
  const [confirmDeleteWsAttId, setConfirmDeleteWsAttId] = useState<string | null>(null);
  const [deletingWsAttId, setDeletingWsAttId] = useState<string | null>(null);
  const [expandedOpsRepoId, setExpandedOpsRepoId] = useState<string | null>(null);
  const [unshallowingRepoId, setUnshallowingRepoId] = useState<string | null>(null);
  const [confirmDeleteRepoId, setConfirmDeleteRepoId] = useState<string | null>(null);
  const [deletingRepoId, setDeletingRepoId] = useState<string | null>(null);

  const loadStatus = useCallback(async () => {
    setStatusLoading(true);
    setStatusError(null);
    try {
      const data = await client.getOpsStatus();
      setOpsStatus(data);
    } catch (err) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setStatusLoading(false);
    }
  }, [client]);

  const loadBackups = useCallback(async () => {
    setBackupsLoading(true);
    setBackupError(null);
    try {
      const data = await client.listBackups();
      setBackups(data.backups);
    } catch (err) {
      setBackupError(err instanceof Error ? err.message : String(err));
    } finally {
      setBackupsLoading(false);
    }
  }, [client]);

  const loadCleanupPreview = useCallback(
    async (daysValue: number) => {
      const clamped = Math.max(0, Math.min(365, Math.floor(daysValue) || 0));
      setCleanupLoading(true);
      setCleanupError(null);
      setConfirmApplyCleanup(false);
      try {
        const data = await client.previewCleanup(clamped);
        setCleanupPreview(data);
      } catch (err) {
        setCleanupError(err instanceof Error ? err.message : String(err));
      } finally {
        setCleanupLoading(false);
      }
    },
    [client],
  );

  const loadAuditStatus = useCallback(async () => {
    try {
      const data = await client.getFullStackAuditStatus();
      setAuditJob(data);
    } catch (err) {
      setAuditError(err instanceof Error ? err.message : String(err));
    }
  }, [client]);

  const loadLogs = useCallback(
    async (service: OpsServiceName, lines: number) => {
      setLogsLoading(true);
      setLogsError(null);
      setLogsCopied(false);
      try {
        const data = await client.getServiceLogs(service, lines);
        setLogsData(data);
      } catch (err) {
        setLogsError(err instanceof Error ? err.message : String(err));
      } finally {
        setLogsLoading(false);
      }
    },
    [client],
  );

  const loadDataVault = useCallback(async () => {
    setDataLoading(true);
    setDataError(null);
    try {
      const res = await client.listDataFiles();
      setDataVault(res);
    } catch (err) {
      if (err instanceof DaemonApiError && err.status === 404) {
        setDataVault(null);
      } else {
        setDataError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setDataLoading(false);
    }
  }, [client]);

  const loadWorkspaceAssets = useCallback(async () => {
    setWsLoading(true);
    setWsError(null);
    try {
      const [attsRes, reposRes] = await Promise.all([
        client.listWorkspaceAttachments(),
        client.listWorkspaceRepos(),
      ]);
      setWsAttachments(attsRes.attachments);
      setWsAttachmentsBytes(attsRes.total_bytes);
      setWsRepos(reposRes.repos);
      setWsReposBytes(reposRes.total_bytes);
    } catch (err) {
      if (err instanceof DaemonApiError && err.status === 404) {
        setWsAttachments([]);
        setWsRepos([]);
      } else {
        setWsError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setWsLoading(false);
    }
  }, [client]);

  useEffect(() => {
    void loadStatus();
    void loadBackups();
    void loadCleanupPreview(7);
    void loadAuditStatus();
    void loadDataVault();
    void loadWorkspaceAssets();
  }, [
    loadAuditStatus,
    loadBackups,
    loadCleanupPreview,
    loadDataVault,
    loadStatus,
    loadWorkspaceAssets,
  ]);

  useEffect(() => {
    void loadLogs(logService, logLines);
  }, [loadLogs, logLines, logService]);

  useEffect(() => {
    if (auditJob.status !== "running") {
      return;
    }
    const timer = window.setInterval(() => {
      void loadAuditStatus();
    }, 2500);
    return () => window.clearInterval(timer);
  }, [auditJob.status, loadAuditStatus]);

  const handleCheckpoint = async () => {
    setCheckpointing(true);
    setStatusError(null);
    try {
      const res = await client.checkpointSqlite();
      setCheckpointResult(res);
      await loadStatus();
    } catch (err) {
      setStatusError(err instanceof Error ? err.message : String(err));
    } finally {
      setCheckpointing(false);
    }
  };

  const handleCreateBackup = async () => {
    const keep = Math.max(1, Math.min(50, Math.floor(backupKeep) || 7));
    setCreatingBackup(true);
    setBackupError(null);
    setBackupBanner(null);
    try {
      const res = await client.createBackup(keep);
      setCreatedBackup(res);
      setBackupBanner(
        `Created backup (${res.databases.length} DB) with ${res.pruned_backups.length} pruned.`,
      );
      await Promise.all([loadBackups(), loadStatus()]);
    } catch (err) {
      setBackupError(err instanceof Error ? err.message : String(err));
    } finally {
      setCreatingBackup(false);
    }
  };

  const handleVerifyBackup = async (backupName: string) => {
    setVerifyingName(backupName);
    setBackupError(null);
    try {
      const res = await client.verifyBackup(backupName);
      setVerifyResults((prev) => ({ ...prev, [backupName]: res }));
    } catch (err) {
      setBackupError(err instanceof Error ? err.message : String(err));
    } finally {
      setVerifyingName(null);
    }
  };

  const handleDeleteBackup = async (backupName: string) => {
    setDeletingBackup(backupName);
    setBackupError(null);
    setBackupBanner(null);
    try {
      const res = await client.deleteBackup(backupName);
      setConfirmDeleteBackup(null);
      setBackupBanner(
        `Deleted ${res.name} (reclaimed ${formatBytes(res.reclaimed_bytes)}).`,
      );
      await Promise.all([loadBackups(), loadStatus()]);
    } catch (err) {
      setBackupError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingBackup(null);
    }
  };

  const handleApplyCleanup = async () => {
    const clamped = Math.max(0, Math.min(365, Math.floor(cleanupDays) || 0));
    setApplyingCleanup(true);
    setCleanupError(null);
    setCleanupBanner(null);
    try {
      const res = await client.applyCleanup(clamped);
      setConfirmApplyCleanup(false);
      setCleanupBanner(
        `Deleted ${res.count} item(s), reclaimed ${formatBytes(res.reclaimed_bytes)}.`,
      );
      await Promise.all([loadCleanupPreview(clamped), loadStatus()]);
    } catch (err) {
      setCleanupError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplyingCleanup(false);
    }
  };

  const handleRunDoctor = async () => {
    setDoctorRunning(true);
    setDoctorError(null);
    try {
      const report = await client.runDoctor();
      setDoctorReport(report);
    } catch (err) {
      setDoctorError(err instanceof Error ? err.message : String(err));
    } finally {
      setDoctorRunning(false);
    }
  };

  const handleExportDoctorJson = () => {
    if (!doctorReport) {
      return;
    }
    const blob = new Blob([JSON.stringify(doctorReport, null, 2)], {
      type: "application/json",
    });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = buildDoctorExportFilename(doctorReport.timestamp_utc);
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  };

  const handleRunAudit = async () => {
    setAuditStarting(true);
    setAuditError(null);
    try {
      const started = await client.runFullStackAudit();
      setAuditJob(started);
    } catch (err) {
      if (err instanceof DaemonApiError && err.status === 409) {
        setAuditError("A full-stack audit is already running; attached to live status.");
        await loadAuditStatus();
      } else {
        setAuditError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setAuditStarting(false);
    }
  };

  const handleCopyLogs = async () => {
    if (!logsData?.log_text) {
      return;
    }
    try {
      await navigator.clipboard.writeText(logsData.log_text);
      setLogsCopied(true);
    } catch {
      setLogsError("Clipboard copy failed in this browser context.");
    }
  };

  const handleReindexVault = async () => {
    setDataReindexing(true);
    setDataError(null);
    setDataBanner(null);
    try {
      const res = await client.reindexDataVault();
      setDataVault({
        data_dir: res.data_dir,
        total: res.total,
        total_bytes: res.total_bytes,
        counts_by_category: res.counts_by_category,
        files: res.files,
      });
      setDataBanner(
        `Reindexed vault: ${res.indexed} indexed, ${res.removed} pruned, ${res.errors} error(s).`,
      );
    } catch (err) {
      setDataError(err instanceof Error ? err.message : String(err));
    } finally {
      setDataReindexing(false);
    }
  };

  const handleUploadVaultFile = async () => {
    const file = dataUploadInputRef.current?.files?.[0];
    if (!file) {
      setDataError("Select a file to upload to the data/ vault.");
      return;
    }
    setDataUploading(true);
    setDataError(null);
    setDataBanner(null);
    try {
      const uploaded = await client.uploadDataFile(file, dataUploadFolder);
      if (dataUploadInputRef.current) {
        dataUploadInputRef.current.value = "";
      }
      setDataBanner(`Uploaded ${uploaded.rel_path} (${uploaded.chunk_count} chunk(s)).`);
      await loadDataVault();
    } catch (err) {
      setDataError(err instanceof Error ? err.message : String(err));
    } finally {
      setDataUploading(false);
    }
  };

  const handleDeleteVaultFile = async (relPath: string) => {
    setDeletingDataPath(relPath);
    setDataError(null);
    setDataBanner(null);
    try {
      await client.deleteDataFile(relPath);
      setConfirmDeleteDataPath(null);
      setDataBanner(`Deleted ${relPath} from data/ vault.`);
      await loadDataVault();
    } catch (err) {
      setDataError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingDataPath(null);
    }
  };

  const handleDeleteWsAttachment = async (attachmentId: string) => {
    setDeletingWsAttId(attachmentId);
    setWsError(null);
    setWsBanner(null);
    try {
      const res = await client.deleteWorkspaceAttachment(attachmentId);
      setConfirmDeleteWsAttId(null);
      setWsBanner(`Deleted workspace attachment ${res.filename}.`);
      await Promise.all([loadWorkspaceAssets(), loadStatus()]);
    } catch (err) {
      setWsError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingWsAttId(null);
    }
  };

  const handleUnshallowOpsRepo = async (repoId: string) => {
    setUnshallowingRepoId(repoId);
    setWsError(null);
    setWsBanner(null);
    try {
      const res = await client.unshallowWorkspaceRepo(repoId);
      setWsBanner(`Upgraded ${res.owner}/${res.repo} to full clone.`);
      await Promise.all([loadWorkspaceAssets(), loadStatus()]);
    } catch (err) {
      setWsError(err instanceof Error ? err.message : String(err));
    } finally {
      setUnshallowingRepoId(null);
    }
  };

  const handleDeleteOpsRepo = async (repoId: string) => {
    setDeletingRepoId(repoId);
    setWsError(null);
    setWsBanner(null);
    try {
      const res = await client.deleteWorkspaceRepo(repoId);
      setConfirmDeleteRepoId(null);
      setWsBanner(`Deleted cloned repository ${res.slug}.`);
      await Promise.all([loadWorkspaceAssets(), loadStatus()]);
    } catch (err) {
      setWsError(err instanceof Error ? err.message : String(err));
    } finally {
      setDeletingRepoId(null);
    }
  };

  const vaultFiles = dataVault?.files ?? [];
  const filteredVaultFiles = dataSearch.trim()
    ? vaultFiles.filter((f) => {
        const q = dataSearch.trim().toLowerCase();
        return (
          f.rel_path.toLowerCase().includes(q) ||
          f.category.toLowerCase().includes(q) ||
          f.file_type.toLowerCase().includes(q)
        );
      })
    : vaultFiles;

  const cleanupItems = cleanupPreview?.items ?? [];
  const cleanupCategories = Object.entries(cleanupPreview?.summary_by_category ?? {});

  return (
    <div className="settings-stack">
      <div className="settings-section-subhead">
        <div>
          <h2 className="settings-section-subhead-title">Operations &amp; Maintenance</h2>
          <p className="page-subtitle">
            Manage SQLite WAL checkpoints, verified backups, retention cleanup, diagnostics,
            audits, and read-only service logs.
          </p>
        </div>
        <div className="page-header-actions">
          <button
            type="button"
            className="btn-ghost"
            onClick={() => {
              void loadStatus();
              void loadBackups();
              void loadCleanupPreview(cleanupDays);
              void loadDataVault();
              void loadWorkspaceAssets();
            }}
          >
            Refresh All
          </button>
        </div>
      </div>

      {/* 1. Runtime Storage & SQLite Maintenance */}
      <section className="panel-card" aria-label="Runtime Storage and SQLite Maintenance">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Runtime Storage &amp; SQLite Maintenance</h2>
            {opsStatus && (
              <p className="muted-note">
                Root: <code>{opsStatus.runtime_dir}</code>
              </p>
            )}
          </div>
          <div className="form-actions">
            {opsStatus && (
              <span
                className={`pill ${
                  opsStatus.daemon_token.mode === "0600" ? "pill-ok" : "pill-amber"
                }`}
              >
                daemon.token:{" "}
                {opsStatus.daemon_token.exists
                  ? opsStatus.daemon_token.mode ?? "present"
                  : "missing"}
              </span>
            )}
            <button
              type="button"
              className="btn-ghost"
              onClick={() => void loadStatus()}
              disabled={statusLoading}
            >
              {statusLoading ? "Refreshing..." : "Refresh Status"}
            </button>
            <button
              type="button"
              className="btn-primary"
              onClick={() => void handleCheckpoint()}
              disabled={checkpointing}
            >
              {checkpointing ? "Checkpointing..." : "Checkpoint SQLite WAL"}
            </button>
          </div>
        </div>

        {statusError && (
          <div className="status-banner status-err" role="alert">
            {statusError}
          </div>
        )}

        {checkpointResult && (
          <div className="status-banner status-ok" role="status">
            WAL checkpoint {checkpointResult.ok ? "complete" : "busy"}:{" "}
            {checkpointResult.checkpointed_frames}/{checkpointResult.log_frames} frames, WAL{" "}
            {formatBytes(checkpointResult.wal_bytes_before)} &rarr;{" "}
            {formatBytes(checkpointResult.wal_bytes_after)}
          </div>
        )}

        {opsStatus && (
          <div className="ops-storage-grid">
            {Object.entries(opsStatus.databases).map(([dbName, stat]) => (
              <article key={dbName} className="ops-metric-card">
                <div className="ops-metric-top">
                  <code>{dbName}</code>
                  <span className={`pill ${stat.exists ? "pill-ok" : "pill-neutral"}`}>
                    {stat.exists ? "active" : "absent"}
                  </span>
                </div>
                <div className="ops-metric-value">{formatBytes(stat.size_bytes)}</div>
                <div className="ops-metric-meta">
                  WAL: {formatBytes(stat.wal_bytes)} &middot; SHM: {formatBytes(stat.shm_bytes)}
                </div>
              </article>
            ))}

            {DIRECTORY_ORDER.filter((d) => d in opsStatus.directories).map((dirName) => {
              const dir = opsStatus.directories[dirName];
              return (
                <article key={dirName} className="ops-metric-card">
                  <div className="ops-metric-top">
                    <code>{dirName}/</code>
                    <span className="pill pill-neutral">{dir.item_count} items</span>
                  </div>
                  <div className="ops-metric-value">{formatBytes(dir.size_bytes)}</div>
                  <div className="ops-metric-meta">
                    {dir.exists ? "Present in runtime/" : "Not created yet"}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* 2. Backup Manager */}
      <section className="panel-card" aria-label="Backup Manager">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Online SQLite Backup Manager</h2>
            <p className="muted-note">
              Atomic <code>VACUUM INTO</code> snapshots with SHA-256 checksums and{" "}
              <code>PRAGMA integrity_check</code>.
            </p>
          </div>
          <div className="ops-controls-row">
            <div className="form-field">
              <label className="field-label" htmlFor="ops-backup-keep">
                Keep latest
              </label>
              <input
                id="ops-backup-keep"
                name="ops_backup_keep"
                type="number"
                min={1}
                max={50}
                className="text-input ops-number-input"
                value={backupKeep}
                onChange={(e) => setBackupKeep(Number(e.target.value))}
              />
            </div>
            <button
              type="button"
              className="btn-primary"
              onClick={() => void handleCreateBackup()}
              disabled={creatingBackup}
            >
              {creatingBackup ? "Creating Backup..." : "Create Backup Now"}
            </button>
          </div>
        </div>

        {backupError && (
          <div className="status-banner status-err" role="alert">
            {backupError}
          </div>
        )}
        {backupBanner && (
          <div className="status-banner status-ok" role="status">
            {backupBanner}
          </div>
        )}

        {createdBackup && (
          <div className="ops-created-summary">
            <strong>Latest Created:</strong>{" "}
            <code>{createdBackup.backup_dir.split("/").pop() ?? createdBackup.backup_dir}</code>{" "}
            ({createdBackup.created_at_utc}) &mdash;{" "}
            {createdBackup.databases
              .map(
                (db) =>
                  `${db.filename} (${formatBytes(db.size_bytes)}, sha256:${db.sha256.slice(0, 10)}, ${db.integrity_check ?? "ok"})`,
              )
              .join("; ")}
          </div>
        )}

        {backupsLoading && backups.length === 0 ? (
          <p className="muted-note">Loading backups...</p>
        ) : backups.length === 0 ? (
          <p className="muted-note">No backups found in runtime/backups/.</p>
        ) : (
          <div className="ops-backup-list">
            {backups.map((b) => {
              const verifyState = verifyResults[b.name];
              const isConfirming = confirmDeleteBackup === b.name;
              const isDeleting = deletingBackup === b.name;
              return (
                <article key={b.name} className="ops-backup-card">
                  <div className="ops-backup-top">
                    <div>
                      <code className="tool-name">{b.name}</code>
                      <div className="ops-metric-meta">
                        {b.created_at_utc ?? "Unknown timestamp"} &middot; Total:{" "}
                        {formatBytes(b.total_size_bytes)}
                      </div>
                    </div>
                    <div className="form-actions">
                      <span
                        className={`pill ${b.manifest_valid ? "pill-ok" : "pill-err"}`}
                      >
                        {b.manifest_valid ? "Manifest OK" : "Manifest Invalid"}
                      </span>
                      {verifyState && (
                        <span
                          className={`pill ${verifyState.ok ? "pill-ok" : "pill-err"}`}
                          title={verifyState.error ?? verifyState.created_at_utc ?? ""}
                        >
                          {verifyState.ok
                            ? `Verified OK (${verifyState.verified_databases.length} DB)`
                            : `Verify Failed: ${verifyState.error ?? "error"}`}
                        </span>
                      )}
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={() => void handleVerifyBackup(b.name)}
                        disabled={verifyingName === b.name}
                      >
                        {verifyingName === b.name ? "Verifying..." : "Verify"}
                      </button>

                      {isConfirming ? (
                        <>
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            disabled={isDeleting}
                            onClick={() => void handleDeleteBackup(b.name)}
                          >
                            {isDeleting ? "Deleting..." : "Confirm"}
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            disabled={isDeleting}
                            onClick={() => setConfirmDeleteBackup(null)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setConfirmDeleteBackup(b.name)}
                        >
                          Delete
                        </button>
                      )}
                    </div>
                  </div>

                  {b.databases.length > 0 && (
                    <div className="ops-backup-dbs">
                      {b.databases.map((db) => (
                        <div key={db.filename} className="ops-db-row">
                          <code>{db.filename}</code>
                          <span>{formatBytes(db.size_bytes)}</span>
                          <code title={db.sha256}>sha256:{db.sha256.slice(0, 12)}&hellip;</code>
                          <span className="pill pill-ok">{db.integrity_check ?? "ok"}</span>
                        </div>
                      ))}
                    </div>
                  )}
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* 3. Runtime Cleanup Preview & Apply */}
      <section className="panel-card" aria-label="Runtime Cleanup Preview and Apply">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Runtime Cleanup Preview &amp; Apply</h2>
            <p className="muted-note">
              Inspect exact ephemeral targets before pruning. Active chat attachments and protected
              directories are never removed.
            </p>
          </div>
          <div className="ops-controls-row">
            <div className="form-field">
              <label className="field-label" htmlFor="ops-cleanup-days">
                Older than (days)
              </label>
              <input
                id="ops-cleanup-days"
                name="ops_cleanup_days"
                type="number"
                min={0}
                max={365}
                className="text-input ops-number-input"
                value={cleanupDays}
                onChange={(e) => setCleanupDays(Number(e.target.value))}
              />
            </div>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => void loadCleanupPreview(cleanupDays)}
              disabled={cleanupLoading}
            >
              {cleanupLoading ? "Scanning..." : "Preview Cleanup"}
            </button>
            {confirmApplyCleanup ? (
              <>
                <button
                  type="button"
                  className="btn-deny"
                  disabled={applyingCleanup || cleanupItems.length === 0}
                  onClick={() => void handleApplyCleanup()}
                >
                  {applyingCleanup
                    ? "Deleting..."
                    : `Confirm Delete (${cleanupItems.length} items, ${formatBytes(cleanupPreview?.reclaimed_bytes ?? 0)})`}
                </button>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={applyingCleanup}
                  onClick={() => setConfirmApplyCleanup(false)}
                >
                  Cancel
                </button>
              </>
            ) : (
              <button
                type="button"
                className="btn-primary"
                disabled={cleanupLoading || cleanupItems.length === 0}
                onClick={() => setConfirmApplyCleanup(true)}
              >
                Apply Cleanup
              </button>
            )}
          </div>
        </div>

        {cleanupError && (
          <div className="status-banner status-err" role="alert">
            {cleanupError}
          </div>
        )}
        {cleanupBanner && (
          <div className="status-banner status-ok" role="status">
            {cleanupBanner}
          </div>
        )}

        {cleanupPreview && (
          <>
            <div className="overview-strip">
              <span className="pill pill-mcp">Candidates: {cleanupPreview.count}</span>
              <span className="pill pill-amber">
                Reclaimable: {formatBytes(cleanupPreview.reclaimed_bytes)}
              </span>
              <span
                className="pill pill-ok"
                title="Uploads referenced by active chat messages are automatically preserved."
              >
                Protected Chat Uploads Skipped: {cleanupPreview.skipped_referenced_uploads}
              </span>
              {cleanupCategories.map(([cat, summary]) => (
                <span key={cat} className="pill pill-neutral">
                  {cat}: {summary.count} ({formatBytes(summary.size_bytes)})
                </span>
              ))}
              <button
                type="button"
                className="btn-ghost btn-xs"
                onClick={() => setShowProtectedPaths((prev) => !prev)}
              >
                {showProtectedPaths ? "Hide Protected Paths" : "Protected Runtime Paths"}
              </button>
            </div>

            {showProtectedPaths && (
              <div className="ops-protected-strip">
                <strong>Protected:</strong>{" "}
                {cleanupPreview.protected_paths.map((p) => (
                  <code key={p} className="tag-chip">
                    {p}
                  </code>
                ))}
                <span className="muted-note">
                  + active <code>staged</code> / <code>applied</code> workspace jobs &amp;
                  referenced chat uploads
                </span>
              </div>
            )}

            {cleanupItems.length === 0 ? (
              <p className="muted-note">
                No ephemeral artifacts older than {cleanupPreview.days} days match cleanup.
              </p>
            ) : (
              <div className="table-wrap">
                <table className="audit-table">
                  <thead>
                    <tr>
                      <th>Relative Path</th>
                      <th>Category</th>
                      <th>Type</th>
                      <th>Size</th>
                      <th>Age (days)</th>
                    </tr>
                  </thead>
                  <tbody>
                    {cleanupItems.map((item) => (
                      <tr key={item.relative_path}>
                        <td>
                          <code>{item.relative_path}</code>
                        </td>
                        <td>
                          <span className="pill pill-neutral">{item.category}</span>
                        </td>
                        <td>{item.kind}</td>
                        <td>{formatBytes(item.size_bytes)}</td>
                        <td>{item.age_days.toFixed(1)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </>
        )}
      </section>

      {/* 4. System Doctor Diagnostics */}
      <section className="panel-card" aria-label="System Doctor Diagnostics">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">System Doctor Diagnostics (8 Checks)</h2>
            {doctorReport && (
              <p className="muted-note">Last run: {doctorReport.timestamp_utc}</p>
            )}
          </div>
          <div className="form-actions">
            {doctorReport && (
              <span className={doctorStatusPillClass(doctorReport.overall_status)}>
                Overall: {doctorReport.overall_status.toUpperCase()}
              </span>
            )}
            <button
              type="button"
              className="btn-primary"
              onClick={() => void handleRunDoctor()}
              disabled={doctorRunning}
            >
              {doctorRunning ? "Running Doctor..." : "Run Doctor"}
            </button>
            <button
              type="button"
              className="btn-ghost"
              onClick={handleExportDoctorJson}
              disabled={!doctorReport}
            >
              Export Diagnostics JSON
            </button>
          </div>
        </div>

        {doctorError && (
          <div className="status-banner status-err" role="alert">
            {doctorError}
          </div>
        )}

        {!doctorReport ? (
          <p className="muted-note">
            Click <strong>Run Doctor</strong> to execute all 8 read-only stack checks.
          </p>
        ) : (
          <div className="ops-doctor-grid">
            {doctorReport.checks.map((chk) => {
              const bars =
                chk.name === "host_resources" ? parseResourceBars(chk.details) : [];
              return (
                <article key={chk.name} className="ops-doctor-card">
                  <div className="ops-backup-top">
                    <code className="tool-name">{chk.name}</code>
                    <span className={doctorStatusPillClass(chk.status)}>
                      {chk.status.toUpperCase()}
                    </span>
                  </div>
                  <div className="system-tool-desc">{chk.summary}</div>

                  {bars.length > 0 && (
                    <div className="ops-resource-bars">
                      {bars.map((bar) => (
                        <div key={bar.label} className="ops-bar-row">
                          <div className="ops-bar-labels">
                            <span>{bar.label}</span>
                            <span>{bar.usedText}</span>
                          </div>
                          <div className="ops-bar-track">
                            <div
                              className="ops-bar-fill"
                              style={{ width: `${bar.pct.toFixed(1)}%` }}
                            />
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  <details className="tool-calls-raw">
                    <summary>Raw details</summary>
                    <pre className="mono-preview">{JSON.stringify(chk.details, null, 2)}</pre>
                  </details>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* 5. Full-Stack E2E Audit Runner */}
      <section className="panel-card" aria-label="Full-Stack Audit Runner">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Full-Stack E2E Audit Runner</h2>
            <p className="muted-note">
              Runs <code>scripts/verify_full_stack_audit.py</code> in the background (single-flight
              guarded).
            </p>
          </div>
          <div className="form-actions">
            <span className={auditStatusPillClass(auditJob.status ?? "idle")}>
              Status: {(auditJob.status ?? "idle").toUpperCase()}
            </span>
            {auditJob.duration_ms !== null && (
              <span className="pill pill-neutral">
                {(auditJob.duration_ms / 1000).toFixed(1)}s
              </span>
            )}
            {auditJob.exit_code !== null && (
              <span className="pill pill-neutral">Exit: {auditJob.exit_code}</span>
            )}
            <button
              type="button"
              className="btn-primary"
              onClick={() => void handleRunAudit()}
              disabled={auditStarting || auditJob.status === "running"}
            >
              {auditJob.status === "running"
                ? "Audit Running..."
                : auditStarting
                  ? "Starting..."
                  : "Run Full-Stack Audit"}
            </button>
          </div>
        </div>

        {auditError && (
          <div className="status-banner status-err" role="alert">
            {auditError}
          </div>
        )}

        {auditJob.job_id && (
          <div className="ops-metric-meta">
            Job ID: <code>{auditJob.job_id}</code>
            {auditJob.started_at && <> &middot; Started: {auditJob.started_at}</>}
            {auditJob.finished_at && <> &middot; Finished: {auditJob.finished_at}</>}
          </div>
        )}

        <pre className="ops-console-pre" aria-label="Full-stack audit output">
          {auditJob.output_lines.length > 0
            ? auditJob.output_lines.join("\n")
            : "No audit output yet. Click Run Full-Stack Audit to start a live verification run."}
        </pre>
      </section>

      {/* 6. Read-Only Service Logs Viewer */}
      <section className="panel-card" aria-label="Service Logs Viewer">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Read-Only Service Logs</h2>
            {logsData && (
              <p className="muted-note">
                Unit: <code>{logsData.unit}</code> (DLP-scrubbed)
              </p>
            )}
          </div>
          <div className="ops-controls-row">
            <div className="form-field">
              <label className="field-label" htmlFor="ops-logs-service">
                Service
              </label>
              <select
                id="ops-logs-service"
                name="ops_logs_service"
                className="select-input"
                value={logService}
                onChange={(e) => setLogService(e.target.value as OpsServiceName)}
              >
                {SERVICE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>
            <div className="form-field">
              <label className="field-label" htmlFor="ops-logs-lines">
                Lines
              </label>
              <select
                id="ops-logs-lines"
                name="ops_logs_lines"
                className="select-input"
                value={logLines}
                onChange={(e) => setLogLines(Number(e.target.value))}
              >
                <option value={50}>50</option>
                <option value={100}>100</option>
                <option value={200}>200</option>
              </select>
            </div>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => void loadLogs(logService, logLines)}
              disabled={logsLoading}
            >
              {logsLoading ? "Loading..." : "Refresh Logs"}
            </button>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => void handleCopyLogs()}
              disabled={!logsData?.log_text}
            >
              {logsCopied ? "Copied" : "Copy Logs"}
            </button>
          </div>
        </div>

        {logsError && (
          <div className="status-banner status-err" role="alert">
            {logsError}
          </div>
        )}

        <pre className="ops-console-pre" aria-label="Service journalctl logs">
          {logsData?.log_text?.trim()
            ? logsData.log_text
            : logsLoading
              ? "Loading journalctl logs..."
              : "(No log lines returned for this unit.)"}
        </pre>
      </section>

      {/* 7. Personal data/ Knowledge Vault */}
      <section className="panel-card" aria-label="Personal Data Knowledge Vault">
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Personal data/ Knowledge Vault</h2>
            <p className="muted-note">
              Hot-indexed files in <code>{dataVault?.data_dir ?? "data"}</code> searchable via{" "}
              <code>data.*</code> tools (hybrid FTS5 + local embeddings).
            </p>
          </div>
          <div className="form-actions">
            {dataVault && (
              <>
                <span className="pill pill-neutral">{dataVault.total} files</span>
                <span className="pill pill-neutral">{formatBytes(dataVault.total_bytes)}</span>
                {Object.entries(dataVault.counts_by_category).map(([cat, count]) => (
                  <span key={cat} className="pill pill-ok">
                    {cat}: {count}
                  </span>
                ))}
              </>
            )}
            <button
              type="button"
              className="btn-primary"
              onClick={() => void handleReindexVault()}
              disabled={dataReindexing || dataLoading}
            >
              {dataReindexing ? "Reindexing..." : "Reindex Vault"}
            </button>
          </div>
        </div>

        {dataError && (
          <div className="status-banner status-err" role="alert">
            {dataError}
          </div>
        )}
        {dataBanner && (
          <div className="status-banner status-ok" role="status">
            {dataBanner}
          </div>
        )}

        <div className="ops-vault-upload-bar">
          <div className="form-field">
            <label className="field-label" htmlFor="ops-data-folder">
              Folder
            </label>
            <select
              id="ops-data-folder"
              name="ops_data_folder"
              className="select-input"
              value={dataUploadFolder}
              onChange={(e) => setDataUploadFolder(e.target.value)}
              disabled={dataUploading}
            >
              <option value="files">files</option>
              <option value="docs">docs</option>
              <option value="pdfs">pdfs</option>
              <option value="images">images</option>
            </select>
          </div>

          <div className="form-field ops-vault-file-field">
            <label className="field-label" htmlFor="ops-data-upload-input">
              Upload file
            </label>
            <input
              ref={dataUploadInputRef}
              id="ops-data-upload-input"
              name="ops_data_upload"
              type="file"
              className="text-input"
              disabled={dataUploading}
            />
          </div>

          <button
            type="button"
            className="btn-ghost"
            onClick={() => void handleUploadVaultFile()}
            disabled={dataUploading}
          >
            {dataUploading ? "Uploading..." : "Upload to Vault"}
          </button>

          <div className="form-field ops-vault-search-field">
            <label className="field-label" htmlFor="ops-data-search">
              Filter vault
            </label>
            <input
              id="ops-data-search"
              name="ops_data_search"
              type="search"
              className="text-input"
              placeholder="Filter by path, category, or type..."
              value={dataSearch}
              onChange={(e) => setDataSearch(e.target.value)}
            />
          </div>
        </div>

        {dataLoading && !dataVault ? (
          <p className="muted-note">Loading data/ vault...</p>
        ) : filteredVaultFiles.length === 0 ? (
          <p className="muted-note">
            {vaultFiles.length === 0
              ? "No user files indexed in data/ yet. Drop files into data/ or upload above."
              : "No vault files match your filter."}
          </p>
        ) : (
          <div className="ops-asset-list">
            {filteredVaultFiles.map((f) => {
              const isConfirming = confirmDeleteDataPath === f.rel_path;
              const isDeleting = deletingDataPath === f.rel_path;
              return (
                <article key={f.rel_path} className="ops-asset-row">
                  <div className="ops-asset-info">
                    <code className="tool-name">{f.rel_path}</code>
                    <div className="ops-metric-meta">
                      <span className="pill pill-neutral">{f.category}</span>{" "}
                      <span className="pill pill-neutral">{f.file_type}</span>{" "}
                      {formatBytes(f.size_bytes)} &middot; {f.chunk_count} chunk(s)
                      {f.parse_error && (
                        <>
                          {" "}
                          <span className="pill pill-err" title={f.parse_error}>
                            Parse Error
                          </span>
                        </>
                      )}
                    </div>
                  </div>
                  <div className="form-actions">
                    {isConfirming ? (
                      <>
                        <button
                          type="button"
                          className="btn-deny btn-xs"
                          disabled={isDeleting}
                          onClick={() => void handleDeleteVaultFile(f.rel_path)}
                        >
                          {isDeleting ? "Deleting..." : "Confirm"}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          disabled={isDeleting}
                          onClick={() => setConfirmDeleteDataPath(null)}
                        >
                          Cancel
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn-ghost btn-xs"
                        onClick={() => setConfirmDeleteDataPath(f.rel_path)}
                      >
                        Delete
                      </button>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      {/* 8. Workspace Attachments & Cloned Repositories */}
      <section
        className="panel-card"
        aria-label="Workspace Attachments and Cloned Repositories"
      >
        <div className="panel-header-row">
          <div>
            <h2 className="panel-title">Workspace Attachments &amp; Cloned Repositories</h2>
            <p className="muted-note">
              Inspect and clean up per-session uploaded files and cloned GitHub repositories in{" "}
              <code>runtime/workspace/</code>.
            </p>
          </div>
          <div className="form-actions">
            <span className="pill pill-neutral">
              {wsAttachments.length} attachments ({formatBytes(wsAttachmentsBytes)})
            </span>
            <span className="pill pill-neutral">
              {wsRepos.length} clones ({formatBytes(wsReposBytes)})
            </span>
            <button
              type="button"
              className="btn-ghost"
              onClick={() => void loadWorkspaceAssets()}
              disabled={wsLoading}
            >
              {wsLoading ? "Refreshing..." : "Refresh Workspace"}
            </button>
          </div>
        </div>

        {wsError && (
          <div className="status-banner status-err" role="alert">
            {wsError}
          </div>
        )}
        {wsBanner && (
          <div className="status-banner status-ok" role="status">
            {wsBanner}
          </div>
        )}

        <div className="ops-subblock">
          <h3 className="ops-subheading">Session Attachments</h3>
          {wsAttachments.length === 0 ? (
            <p className="muted-note">No per-session workspace attachments stored.</p>
          ) : (
            <div className="ops-asset-list">
              {wsAttachments.map((att) => {
                const isConfirming = confirmDeleteWsAttId === att.id;
                const isDeleting = deletingWsAttId === att.id;
                return (
                  <article key={att.id} className="ops-asset-row">
                    <div className="ops-asset-info">
                      <strong>{att.filename}</strong>{" "}
                      <span className="pill pill-neutral">{att.file_type}</span>
                      {att.parse_error && (
                        <>
                          {" "}
                          <span className="pill pill-err" title={att.parse_error}>
                            Parse Error
                          </span>
                        </>
                      )}
                      <div className="ops-metric-meta">
                        Session: {att.session_title || att.session_id} &middot;{" "}
                        {formatBytes(att.size_bytes)}
                      </div>
                    </div>
                    <div className="form-actions">
                      {isConfirming ? (
                        <>
                          <button
                            type="button"
                            className="btn-deny btn-xs"
                            disabled={isDeleting}
                            onClick={() => void handleDeleteWsAttachment(att.id)}
                          >
                            {isDeleting ? "Deleting..." : "Confirm"}
                          </button>
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            disabled={isDeleting}
                            onClick={() => setConfirmDeleteWsAttId(null)}
                          >
                            Cancel
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          onClick={() => setConfirmDeleteWsAttId(att.id)}
                        >
                          Delete
                        </button>
                      )}
                    </div>
                  </article>
                );
              })}
            </div>
          )}
        </div>

        <div className="ops-subblock">
          <h3 className="ops-subheading">Cloned GitHub Repositories</h3>
          {wsRepos.length === 0 ? (
            <p className="muted-note">No GitHub repositories cloned into runtime/workspace/repos/.</p>
          ) : (
            <div className="ops-asset-list">
              {wsRepos.map((repo) => {
                const isTreeOpen = expandedOpsRepoId === repo.id;
                const isConfirming = confirmDeleteRepoId === repo.id;
                const isDeleting = deletingRepoId === repo.id;
                const isUnshallowing = unshallowingRepoId === repo.id;
                return (
                  <article key={repo.id} className="ops-repo-card">
                    <div className="ops-asset-row">
                      <div className="ops-asset-info">
                        <code className="tool-name">
                          {repo.owner}/{repo.repo}
                        </code>{" "}
                        <span className={`pill ${repo.is_full_clone ? "pill-ok" : "pill-amber"}`}>
                          {repo.is_full_clone ? "full" : "shallow"}
                        </span>{" "}
                        {repo.branch && <span className="pill pill-neutral">{repo.branch}</span>}
                        <div className="ops-metric-meta">
                          {repo.file_count} files &middot; {formatBytes(repo.size_bytes)} &middot;{" "}
                          {repo.linked_session_ids.length} session(s)
                        </div>
                      </div>
                      <div className="form-actions">
                        <button
                          type="button"
                          className="btn-ghost btn-xs"
                          aria-expanded={isTreeOpen}
                          onClick={() =>
                            setExpandedOpsRepoId((prev) => (prev === repo.id ? null : repo.id))
                          }
                        >
                          {isTreeOpen ? "Hide Tree" : "File Tree"}
                        </button>
                        {!repo.is_full_clone && (
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            disabled={isUnshallowing || isDeleting}
                            onClick={() => void handleUnshallowOpsRepo(repo.id)}
                          >
                            {isUnshallowing ? "Upgrading..." : "Upgrade to Full Clone"}
                          </button>
                        )}
                        {isConfirming ? (
                          <>
                            <button
                              type="button"
                              className="btn-deny btn-xs"
                              disabled={isDeleting}
                              onClick={() => void handleDeleteOpsRepo(repo.id)}
                            >
                              {isDeleting ? "Deleting..." : "Confirm"}
                            </button>
                            <button
                              type="button"
                              className="btn-ghost btn-xs"
                              disabled={isDeleting}
                              onClick={() => setConfirmDeleteRepoId(null)}
                            >
                              Cancel
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            className="btn-ghost btn-xs"
                            onClick={() => setConfirmDeleteRepoId(repo.id)}
                          >
                            Delete Clone
                          </button>
                        )}
                      </div>
                    </div>
                    {isTreeOpen && (
                      <div className="workspace-tree-drawer">
                        <pre className="mono-preview workspace-tree-pre">
                          {repo.tree_text || "(empty repository)"}
                        </pre>
                      </div>
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
