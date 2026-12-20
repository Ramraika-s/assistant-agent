mod mcp;
mod sandbox;

use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};

use assistant_policy::{
    CodingPolicy, PathOp, evaluate_command, evaluate_path, resolve_canonical_path, resolve_home_dir,
};
use clap::{Parser, Subcommand, ValueEnum};
use serde::Serialize;

use crate::sandbox::{BWRAP_BINARY, RunRequest, execute_command};

#[derive(Debug, Parser)]
#[command(
    name = "assistant-code",
    version,
    about = "Policy & bwrap sandbox CLI for assistant-agent"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Debug, Clone, Copy, ValueEnum)]
enum OpArg {
    Read,
    Write,
}

impl From<OpArg> for PathOp {
    fn from(value: OpArg) -> Self {
        match value {
            OpArg::Read => PathOp::Read,
            OpArg::Write => PathOp::Write,
        }
    }
}

#[derive(Debug, Subcommand)]
enum Commands {
    /// Evaluate a shell command against coding policy JSON.
    CheckCommand {
        #[arg(long)]
        policy: PathBuf,
        #[arg(long)]
        command: String,
        #[arg(long)]
        cwd: PathBuf,
    },
    /// Evaluate a file/directory path against coding policy JSON.
    CheckPath {
        #[arg(long)]
        policy: PathBuf,
        #[arg(long)]
        path: String,
        #[arg(long, value_enum)]
        op: OpArg,
    },
    /// Execute a command inside the hardened bwrap sandbox (or unsandboxed when explicitly disabled).
    Run {
        #[arg(long)]
        policy: PathBuf,
        #[arg(long)]
        workspace: PathBuf,
        #[arg(long)]
        cwd: PathBuf,
        #[arg(long)]
        command: String,
        #[arg(long, default_value_t = 60)]
        timeout: u64,
        #[arg(long, action = clap::ArgAction::Set)]
        sandbox: Option<bool>,
        #[arg(long, action = clap::ArgAction::Set)]
        network: Option<bool>,
    },
    /// Run the JSON-RPC 2.0 stdio MCP server exposing coding tools.
    Mcp {
        #[arg(long)]
        policy: PathBuf,
    },
    /// Emit JSON diagnostics for bwrap, Rust toolchain, and inotify limits.
    Doctor,
}

#[derive(Debug, Serialize)]
struct DoctorReport {
    ok: bool,
    bwrap: ToolCheck,
    rustc: ToolCheck,
    cargo: ToolCheck,
    inotify_max_user_watches: Option<u64>,
    binary_path: String,
}

#[derive(Debug, Serialize)]
struct ToolCheck {
    ok: bool,
    path: String,
    version: Option<String>,
    error: Option<String>,
}

fn infer_repo_root(policy_path: &Path) -> PathBuf {
    // Expected layout: <repo>/runtime/coding_policy.json
    if let Some(parent) = policy_path.parent()
        && parent.file_name().and_then(|n| n.to_str()) == Some("runtime")
        && let Some(repo) = parent.parent()
    {
        return repo.to_path_buf();
    }
    // Fallback to executable location: <repo>/crates/target/release/assistant-code or <repo>/bin/assistant-code
    if let Ok(exe) = std::env::current_exe() {
        for anc in exe.ancestors() {
            if anc.join("AGENTS.md").is_file() && anc.join("crates").is_dir() {
                return anc.to_path_buf();
            }
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

fn probe_tool(binary: &str, version_arg: &str) -> ToolCheck {
    match Command::new(binary).arg(version_arg).output() {
        Ok(out) if out.status.success() => {
            let ver = String::from_utf8_lossy(&out.stdout).trim().to_string();
            ToolCheck {
                ok: true,
                path: binary.to_string(),
                version: Some(ver),
                error: None,
            }
        }
        Ok(out) => ToolCheck {
            ok: false,
            path: binary.to_string(),
            version: None,
            error: Some(String::from_utf8_lossy(&out.stderr).trim().to_string()),
        },
        Err(err) => ToolCheck {
            ok: false,
            path: binary.to_string(),
            version: None,
            error: Some(err.to_string()),
        },
    }
}

fn read_inotify_watches() -> Option<u64> {
    fs::read_to_string("/proc/sys/fs/inotify/max_user_watches")
        .ok()
        .and_then(|s| s.trim().parse::<u64>().ok())
}

fn print_json<T: Serialize>(value: &T) {
    match serde_json::to_string_pretty(value) {
        Ok(text) => println!("{text}"),
        Err(err) => eprintln!("{{\"error\":\"serialization failed: {err}\"}}"),
    }
}

fn main() -> ExitCode {
    let cli = Cli::parse();
    let home = resolve_home_dir();

    match cli.command {
        Commands::CheckCommand {
            policy,
            command,
            cwd,
        } => {
            let loaded = match CodingPolicy::load_from_path(&policy) {
                Ok(p) => p,
                Err(err) => {
                    print_json(&serde_json::json!({ "error": err.to_string() }));
                    return ExitCode::from(2);
                }
            };
            let cwd_canon = resolve_canonical_path(&cwd.to_string_lossy(), None, &home);
            let decision = evaluate_command(&loaded, &command, &cwd_canon, &home);
            print_json(&decision);
            ExitCode::SUCCESS
        }
        Commands::CheckPath { policy, path, op } => {
            let loaded = match CodingPolicy::load_from_path(&policy) {
                Ok(p) => p,
                Err(err) => {
                    print_json(&serde_json::json!({ "error": err.to_string() }));
                    return ExitCode::from(2);
                }
            };
            let verdict = evaluate_path(&loaded, &path, op.into(), None, &home);
            print_json(&verdict);
            ExitCode::SUCCESS
        }
        Commands::Run {
            policy,
            workspace,
            cwd,
            command,
            timeout,
            sandbox,
            network,
        } => {
            let loaded = match CodingPolicy::load_from_path(&policy) {
                Ok(p) => p,
                Err(err) => {
                    print_json(&serde_json::json!({
                        "ok": false,
                        "exit_code": 2,
                        "cwd": cwd.display().to_string(),
                        "stdout": "",
                        "stderr": err.to_string(),
                        "duration_ms": 0,
                        "truncated": false,
                        "sandboxed": false
                    }));
                    return ExitCode::from(2);
                }
            };

            let repo_root = infer_repo_root(&policy);
            let req = RunRequest {
                workspace,
                cwd,
                command,
                timeout_secs: timeout,
                sandbox_enabled: sandbox.unwrap_or(loaded.sandbox_enabled),
                network_enabled: network.unwrap_or(loaded.sandbox_network_enabled),
                repo_root,
                home_dir: home,
                policy: loaded,
            };
            let res = execute_command(&req);
            print_json(&res);
            if res.ok {
                ExitCode::SUCCESS
            } else {
                ExitCode::from(1)
            }
        }
        Commands::Mcp { policy } => {
            let repo_root = infer_repo_root(&policy);
            if let Err(err) = mcp::run_stdio_mcp(policy, repo_root) {
                eprintln!("assistant-code mcp failed: {err}");
                return ExitCode::from(1);
            }
            ExitCode::SUCCESS
        }
        Commands::Doctor => {
            let bwrap = probe_tool(BWRAP_BINARY, "--version");
            let rustc = probe_tool("rustc", "--version");
            let cargo = probe_tool("cargo", "--version");
            let watches = read_inotify_watches();
            let bin_path = std::env::current_exe()
                .map(|p| p.display().to_string())
                .unwrap_or_default();
            let ok = bwrap.ok && rustc.ok && cargo.ok;
            let report = DoctorReport {
                ok,
                bwrap,
                rustc,
                cargo,
                inotify_max_user_watches: watches,
                binary_path: bin_path,
            };
            print_json(&report);
            if ok {
                ExitCode::SUCCESS
            } else {
                ExitCode::from(1)
            }
        }
    }
}
