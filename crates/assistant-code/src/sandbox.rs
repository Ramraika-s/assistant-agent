use std::collections::BTreeMap;
use std::ffi::OsString;
use std::fs;
use std::io::{self, Read};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use assistant_policy::{CodingPolicy, canonical_protected_dirs, is_within, resolve_canonical_path};
use serde::Serialize;

pub const BWRAP_BINARY: &str = "/usr/bin/bwrap";
pub const MAX_OUTPUT_BYTES: usize = 256 * 1024;
const DEFAULT_SAFE_PATH: &str = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";

const RO_SYSTEM_PATHS: &[&str] = &[
    "/usr",
    "/bin",
    "/lib",
    "/lib64",
    "/sbin",
    "/etc/resolv.conf",
    "/etc/ssl",
    "/etc/pki",
    "/etc/passwd",
    "/etc/group",
    "/etc/hosts",
    "/etc/alternatives",
];

#[derive(Debug, Clone)]
pub struct RunRequest {
    pub workspace: PathBuf,
    pub cwd: PathBuf,
    pub command: String,
    pub timeout_secs: u64,
    pub sandbox_enabled: bool,
    pub network_enabled: bool,
    pub repo_root: PathBuf,
    pub home_dir: PathBuf,
    pub policy: CodingPolicy,
}

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RunResult {
    pub ok: bool,
    pub exit_code: i32,
    pub cwd: String,
    pub stdout: String,
    pub stderr: String,
    pub duration_ms: u64,
    pub truncated: bool,
    pub sandboxed: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub hint: Option<String>,
}

const OFFLINE_HINT_TEXT: &str = "Sandbox network is disabled. Retry coding__code_run with allow_network=true to request one-time user approval.";

/// Return a self-correcting hint when a command fails due to offline/DNS errors while network is disabled.
pub fn detect_offline_network_hint(
    network_enabled: bool,
    exit_code: i32,
    stdout: &str,
    stderr: &str,
) -> Option<String> {
    if network_enabled || exit_code == 0 {
        return None;
    }
    const SIGNATURES: &[&str] = &[
        "eai_again",
        "enotfound",
        "getaddrinfo",
        "temporary failure in name resolution",
        "could not resolve host",
        "network is unreachable",
        "econnrefused",
    ];
    let combined = format!("{}\n{}", stdout.to_ascii_lowercase(), stderr.to_ascii_lowercase());
    if SIGNATURES.iter().any(|sig| combined.contains(sig)) {
        Some(OFFLINE_HINT_TEXT.to_string())
    } else {
        None
    }
}

/// Return true if a host environment variable name matches secret-stripping rules.
pub fn should_strip_env_var(name: &str) -> bool {
    let upper = name.to_ascii_uppercase();
    const SUBSTRINGS: &[&str] = &["KEY", "SECRET", "TOKEN", "PASSWORD", "CREDENTIAL"];
    const PREFIXES: &[&str] = &[
        "AWS_",
        "GITHUB_",
        "GOOGLE_",
        "OPENAI_",
        "ANTHROPIC_",
        "GEMINI_",
    ];
    SUBSTRINGS.iter().any(|sub| upper.contains(sub))
        || PREFIXES.iter().any(|pref| upper.starts_with(pref))
}

/// Build the sanitized environment map for child execution inside or outside bwrap.
pub fn build_sanitized_env(
    host_env: impl IntoIterator<Item = (String, String)>,
    home_dir: &Path,
    sandbox_cache_dir: &Path,
    sandboxed: bool,
) -> BTreeMap<String, String> {
    let mut env = BTreeMap::new();
    for (k, v) in host_env {
        if should_strip_env_var(&k) {
            continue;
        }
        // Only carry safe baseline variables into the sandbox environment.
        if sandboxed {
            if matches!(
                k.as_str(),
                "LANG" | "LC_ALL" | "LC_CTYPE" | "TERM" | "TZ" | "USER" | "LOGNAME" | "SHELL"
            ) {
                env.insert(k, v);
            }
        } else {
            env.insert(k, v);
        }
    }

    let mut path_parts: Vec<String> = Vec::new();
    if sandboxed {
        for rel in [
            ".local/bin",
            ".cargo/bin",
            ".rustup/toolchains/stable-x86_64-unknown-linux-gnu/bin",
            ".fnm/aliases/default/bin",
        ] {
            let candidate = home_dir.join(rel);
            if candidate.is_dir() {
                path_parts.push(candidate.to_string_lossy().to_string());
            }
        }
        path_parts.push(DEFAULT_SAFE_PATH.to_string());
        env.insert("PATH".to_string(), path_parts.join(":"));
        env.insert("HOME".to_string(), home_dir.to_string_lossy().to_string());
        env.insert("TMPDIR".to_string(), "/tmp".to_string());

        let rustup_dir = home_dir.join(".rustup");
        if rustup_dir.is_dir() {
            env.insert(
                "RUSTUP_HOME".to_string(),
                rustup_dir.to_string_lossy().to_string(),
            );
        }
        let cargo_dir = home_dir.join(".cargo");
        if cargo_dir.is_dir() {
            env.insert(
                "CARGO_HOME".to_string(),
                cargo_dir.to_string_lossy().to_string(),
            );
        }
    }

    // Cache redirections for package managers inside runtime/sandbox-cache (0700).
    let npm_cache = sandbox_cache_dir.join("npm");
    let pnpm_store = sandbox_cache_dir.join("pnpm");
    let uv_cache = sandbox_cache_dir.join("uv");
    let pip_cache = sandbox_cache_dir.join("pip");
    env.insert(
        "NPM_CONFIG_CACHE".to_string(),
        npm_cache.to_string_lossy().to_string(),
    );
    env.insert(
        "PNPM_STORE_DIR".to_string(),
        pnpm_store.to_string_lossy().to_string(),
    );
    env.insert(
        "UV_CACHE_DIR".to_string(),
        uv_cache.to_string_lossy().to_string(),
    );
    env.insert(
        "PIP_CACHE_DIR".to_string(),
        pip_cache.to_string_lossy().to_string(),
    );

    // Non-interactive defaults so scaffolding CLIs never hang waiting on TTY prompts.
    env.insert("CI".to_string(), "true".to_string());
    env.insert("NPM_CONFIG_YES".to_string(), "true".to_string());
    env.insert("GIT_TERMINAL_PROMPT".to_string(), "0".to_string());

    env
}

pub fn sandbox_cache_dir(repo_root: &Path) -> PathBuf {
    repo_root.join("runtime").join("sandbox-cache")
}

fn ensure_dir_0700(path: &Path) -> io::Result<()> {
    fs::create_dir_all(path)?;
    let mut perms = fs::metadata(path)?.permissions();
    perms.set_mode(0o700);
    fs::set_permissions(path, perms)?;
    Ok(())
}

/// Bind read-only toolchain directories under `$HOME` without exposing credential files.
fn append_toolchain_mounts(args: &mut Vec<OsString>, home_dir: &Path) {
    // `.local`, `.rustup`, `.nvm`, `.fnm`: bind read-only if present.
    for rel in [".local", ".rustup", ".nvm", ".fnm"] {
        let p = home_dir.join(rel);
        if p.is_dir() {
            args.push(OsString::from("--ro-bind"));
            args.push(p.as_os_str().to_os_string());
            args.push(p.as_os_str().to_os_string());
        }
    }

    // For `.cargo`, intentionally avoid mounting `credentials` / `credentials.toml`.
    // Mount only known safe toolchain subdirectories read-only.
    let cargo_root = home_dir.join(".cargo");
    if cargo_root.is_dir() {
        for sub in ["bin", "registry", "git", "config.toml"] {
            let p = cargo_root.join(sub);
            if p.exists() {
                args.push(OsString::from("--ro-bind"));
                args.push(p.as_os_str().to_os_string());
                args.push(p.as_os_str().to_os_string());
            }
        }
    }
}

/// Compute exact `bwrap` argv for a request. Public for thorough unit testing.
pub fn build_bwrap_args(
    req: &RunRequest,
    sanitized_env: &BTreeMap<String, String>,
) -> Vec<OsString> {
    let mut args: Vec<OsString> = vec![
        OsString::from("--die-with-parent"),
        OsString::from("--new-session"),
        OsString::from("--unshare-user"),
        OsString::from("--disable-userns"),
    ];

    if req.network_enabled {
        args.push(OsString::from("--share-net"));
    } else {
        args.push(OsString::from("--unshare-net"));
    }

    // Minimal clean root with read-only system paths.
    for sys_path in RO_SYSTEM_PATHS {
        let p = Path::new(sys_path);
        if !p.exists() {
            continue;
        }
        // Preserve Fedora usr-merge symlinks (/bin, /lib, /lib64, /sbin -> usr/*)
        if matches!(*sys_path, "/bin" | "/lib" | "/lib64" | "/sbin")
            && let Ok(meta) = fs::symlink_metadata(p)
            && meta.file_type().is_symlink()
            && let Ok(target) = fs::read_link(p)
        {
            args.push(OsString::from("--symlink"));
            args.push(target.as_os_str().to_os_string());
            args.push(OsString::from(*sys_path));
            continue;
        }
        args.push(OsString::from("--ro-bind"));
        args.push(OsString::from(*sys_path));
        args.push(OsString::from(*sys_path));
    }

    args.push(OsString::from("--proc"));
    args.push(OsString::from("/proc"));
    args.push(OsString::from("--dev"));
    args.push(OsString::from("/dev"));
    args.push(OsString::from("--tmpfs"));
    args.push(OsString::from("/tmp"));

    // Clean tmpfs `$HOME` so host credentials/configs are completely absent.
    args.push(OsString::from("--tmpfs"));
    args.push(req.home_dir.as_os_str().to_os_string());

    // Read-only toolchain mounts under `$HOME` (explicitly excluding credential files).
    append_toolchain_mounts(&mut args, &req.home_dir);

    // Sandbox cache mount (RW) for npm/pnpm/uv/pip.
    let cache_dir = sandbox_cache_dir(&req.repo_root);
    args.push(OsString::from("--bind"));
    args.push(cache_dir.as_os_str().to_os_string());
    args.push(cache_dir.as_os_str().to_os_string());

    // Mount ONLY the single active workspace read-write.
    let ws_canon = resolve_canonical_path(&req.workspace.to_string_lossy(), None, &req.home_dir);
    args.push(OsString::from("--bind"));
    args.push(ws_canon.as_os_str().to_os_string());
    args.push(ws_canon.as_os_str().to_os_string());

    // Overlay `.git/hooks` read-only inside workspace when policy enables hook protection.
    if req.policy.block_git_hooks_write {
        let hooks_dir = ws_canon.join(".git").join("hooks");
        if hooks_dir.is_dir() {
            args.push(OsString::from("--ro-bind"));
            args.push(hooks_dir.as_os_str().to_os_string());
            args.push(hooks_dir.as_os_str().to_os_string());
        }
    }

    // Mask any protected/blocked directory that falls inside the mounted active workspace.
    let mut masked_paths: Vec<PathBuf> = Vec::new();
    for (_label, prot_path) in canonical_protected_dirs(&req.policy, &req.home_dir) {
        if is_within(&prot_path, &ws_canon) && prot_path != ws_canon && prot_path.exists() {
            masked_paths.push(prot_path);
        }
    }
    let repo_creds = resolve_canonical_path(
        &req.repo_root
            .join("runtime")
            .join("credentials")
            .to_string_lossy(),
        None,
        &req.home_dir,
    );
    if is_within(&repo_creds, &ws_canon) && repo_creds != ws_canon && repo_creds.exists() {
        masked_paths.push(repo_creds);
    }
    masked_paths.sort();
    masked_paths.dedup();
    for masked in masked_paths {
        if masked.is_dir() {
            args.push(OsString::from("--tmpfs"));
            args.push(masked.as_os_str().to_os_string());
        } else {
            args.push(OsString::from("--ro-bind"));
            args.push(OsString::from("/dev/null"));
            args.push(masked.as_os_str().to_os_string());
        }
    }

    let cwd_canon =
        resolve_canonical_path(&req.cwd.to_string_lossy(), Some(&ws_canon), &req.home_dir);
    args.push(OsString::from("--chdir"));
    args.push(cwd_canon.as_os_str().to_os_string());

    // Clear inherited env inside sandbox and re-inject only sanitized keys.
    args.push(OsString::from("--clearenv"));
    for (k, v) in sanitized_env {
        args.push(OsString::from("--setenv"));
        args.push(OsString::from(k));
        args.push(OsString::from(v));
    }

    args.push(OsString::from("--"));
    args.push(OsString::from("/bin/bash"));
    args.push(OsString::from("-c"));
    args.push(OsString::from(&req.command));

    args
}

fn read_bounded<R: Read>(mut reader: R, limit: usize) -> (Vec<u8>, bool) {
    let mut buf = Vec::new();
    let mut chunk = [0u8; 8192];
    let mut truncated = false;
    loop {
        match reader.read(&mut chunk) {
            Ok(0) => break,
            Ok(n) => {
                if buf.len() < limit {
                    let take = (limit - buf.len()).min(n);
                    buf.extend_from_slice(&chunk[..take]);
                    if take < n {
                        truncated = true;
                    }
                } else {
                    truncated = true;
                }
            }
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            Err(_) => break,
        }
    }
    (buf, truncated)
}

fn kill_process_group(child: &mut Child) {
    let pid = child.id() as libc::pid_t;
    unsafe {
        let _ = libc::kill(-pid, libc::SIGTERM);
    }
    let deadline = Instant::now() + Duration::from_millis(200);
    while Instant::now() < deadline {
        if let Ok(Some(_)) = child.try_wait() {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
    unsafe {
        let _ = libc::kill(-pid, libc::SIGKILL);
    }
    let _ = child.wait();
}

pub fn execute_command(req: &RunRequest) -> RunResult {
    let started = Instant::now();
    let cwd_display = req.cwd.display().to_string();

    let cache_dir = sandbox_cache_dir(&req.repo_root);
    if let Err(err) = ensure_dir_0700(&cache_dir) {
        return RunResult {
            ok: false,
            exit_code: -1,
            cwd: cwd_display,
            stdout: String::new(),
            stderr: format!(
                "Failed to prepare sandbox cache '{}': {err}",
                cache_dir.display()
            ),
            duration_ms: started.elapsed().as_millis() as u64,
            truncated: false,
            sandboxed: req.sandbox_enabled,
            hint: None,
        };
    }
    for sub in ["npm", "pnpm", "uv", "pip"] {
        let _ = ensure_dir_0700(&cache_dir.join(sub));
    }

    let sanitized_env = build_sanitized_env(
        std::env::vars(),
        &req.home_dir,
        &cache_dir,
        req.sandbox_enabled,
    );

    let mut cmd = if req.sandbox_enabled {
        let mut c = Command::new(BWRAP_BINARY);
        c.args(build_bwrap_args(req, &sanitized_env));
        c.env_clear();
        c.envs(&sanitized_env);
        c
    } else {
        let mut c = Command::new("/bin/bash");
        c.arg("-c").arg(&req.command);
        c.current_dir(&req.cwd);
        c.env_clear();
        c.envs(&sanitized_env);
        c
    };

    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    unsafe {
        cmd.pre_exec(|| {
            if libc::setsid() == -1 {
                return Err(io::Error::last_os_error());
            }
            Ok(())
        });
    }

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(err) => {
            return RunResult {
                ok: false,
                exit_code: -1,
                cwd: cwd_display,
                stdout: String::new(),
                stderr: format!("Failed to spawn process: {err}"),
                duration_ms: started.elapsed().as_millis() as u64,
                truncated: false,
                sandboxed: req.sandbox_enabled,
                hint: None,
            };
        }
    };

    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();

    let stdout_handle = thread::spawn(move || {
        stdout_pipe
            .map(|r| read_bounded(r, MAX_OUTPUT_BYTES))
            .unwrap_or_default()
    });
    let stderr_handle = thread::spawn(move || {
        stderr_pipe
            .map(|r| read_bounded(r, MAX_OUTPUT_BYTES))
            .unwrap_or_default()
    });

    let timeout = Duration::from_secs(req.timeout_secs.max(1));
    let mut timed_out = false;
    let exit_code = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status.code().unwrap_or(-1),
            Ok(None) => {
                if started.elapsed() >= timeout {
                    timed_out = true;
                    kill_process_group(&mut child);
                    break 124;
                }
                thread::sleep(Duration::from_millis(20));
            }
            Err(_) => {
                kill_process_group(&mut child);
                break -1;
            }
        }
    };

    let (stdout_bytes, out_trunc) = stdout_handle.join().unwrap_or_default();
    let (stderr_bytes, err_trunc) = stderr_handle.join().unwrap_or_default();
    let mut stderr = String::from_utf8_lossy(&stderr_bytes).to_string();
    if timed_out {
        if !stderr.is_empty() && !stderr.ends_with('\n') {
            stderr.push('\n');
        }
        stderr.push_str(&format!(
            "Command timed out after {}s",
            req.timeout_secs.max(1)
        ));
    }

    let stdout = String::from_utf8_lossy(&stdout_bytes).to_string();
    let hint = detect_offline_network_hint(req.network_enabled, exit_code, &stdout, &stderr);

    RunResult {
        ok: exit_code == 0 && !timed_out,
        exit_code,
        cwd: cwd_display,
        stdout,
        stderr,
        duration_ms: started.elapsed().as_millis() as u64,
        truncated: out_trunc || err_trunc,
        sandboxed: req.sandbox_enabled,
        hint,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(prefix: &str) -> Self {
            let id = COUNTER.fetch_add(1, Ordering::Relaxed);
            let dir = std::env::temp_dir().join(format!(
                "assistant-code-sandbox-{prefix}-{}-{id}",
                std::process::id()
            ));
            let _ = fs::remove_dir_all(&dir);
            fs::create_dir_all(&dir).unwrap();
            Self(dir)
        }
    }

    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn arg_strings(args: &[OsString]) -> Vec<String> {
        args.iter()
            .map(|a| a.to_string_lossy().to_string())
            .collect()
    }

    #[test]
    fn env_sanitization_strips_secret_vars() {
        let host = vec![
            ("API_KEY".to_string(), "s1".to_string()),
            ("DUMMY_API_KEY".to_string(), "s2".to_string()),
            ("MY_SECRET_VAL".to_string(), "s3".to_string()),
            ("AUTH_TOKEN".to_string(), "s4".to_string()),
            ("DB_PASSWORD".to_string(), "s5".to_string()),
            ("CLOUD_CREDENTIAL".to_string(), "s6".to_string()),
            ("AWS_ACCESS_KEY_ID".to_string(), "s7".to_string()),
            ("GITHUB_PAT".to_string(), "s8".to_string()),
            ("GOOGLE_OAUTH".to_string(), "s9".to_string()),
            ("OPENAI_ORG".to_string(), "s10".to_string()),
            ("ANTHROPIC_BASE".to_string(), "s11".to_string()),
            ("GEMINI_PROJECT".to_string(), "s12".to_string()),
            ("LANG".to_string(), "en_US.UTF-8".to_string()),
            ("TERM".to_string(), "xterm-256color".to_string()),
        ];

        let home = PathBuf::from("/tmp/mock-home");
        let cache = PathBuf::from("/tmp/mock-cache");
        let env = build_sanitized_env(host, &home, &cache, true);

        for forbidden in [
            "API_KEY",
            "DUMMY_API_KEY",
            "MY_SECRET_VAL",
            "AUTH_TOKEN",
            "DB_PASSWORD",
            "CLOUD_CREDENTIAL",
            "AWS_ACCESS_KEY_ID",
            "GITHUB_PAT",
            "GOOGLE_OAUTH",
            "OPENAI_ORG",
            "ANTHROPIC_BASE",
            "GEMINI_PROJECT",
        ] {
            assert!(!env.contains_key(forbidden), "leaked env var: {forbidden}");
        }
        assert_eq!(env.get("LANG").map(String::as_str), Some("en_US.UTF-8"));
        assert!(env.contains_key("NPM_CONFIG_CACHE"));
        assert!(env.contains_key("PNPM_STORE_DIR"));
        assert!(env.contains_key("UV_CACHE_DIR"));
        assert!(env.contains_key("PIP_CACHE_DIR"));
    }

    #[test]
    fn bwrap_args_network_toggle_hooks_and_masked_creds() {
        let tmp = TempDir::new("argv");
        let repo = tmp.0.join("repo");
        let creds = repo.join("runtime/credentials");
        let hooks = repo.join(".git/hooks");
        let home = tmp.0.join("home");
        fs::create_dir_all(&creds).unwrap();
        fs::create_dir_all(&hooks).unwrap();
        fs::create_dir_all(&home).unwrap();

        let policy = CodingPolicy {
            protected_directories: vec![creds.to_string_lossy().to_string()],
            block_git_hooks_write: true,
            ..CodingPolicy::default()
        };

        let mut req = RunRequest {
            workspace: repo.clone(),
            cwd: repo.clone(),
            command: "echo ok".to_string(),
            timeout_secs: 30,
            sandbox_enabled: true,
            network_enabled: true,
            repo_root: repo.clone(),
            home_dir: home.clone(),
            policy,
        };

        let env = build_sanitized_env(vec![], &home, &sandbox_cache_dir(&repo), true);

        let args_on = arg_strings(&build_bwrap_args(&req, &env));
        assert!(args_on.contains(&"--die-with-parent".to_string()));
        assert!(args_on.contains(&"--new-session".to_string()));
        assert!(args_on.contains(&"--unshare-user".to_string()));
        assert!(args_on.contains(&"--disable-userns".to_string()));
        assert!(args_on.contains(&"--share-net".to_string()));
        assert!(!args_on.contains(&"--unshare-net".to_string()));
        assert!(args_on.contains(&"--clearenv".to_string()));

        // Check .git/hooks ro-bind overlay
        let hooks_str = fs::canonicalize(&hooks)
            .unwrap()
            .to_string_lossy()
            .to_string();
        assert!(
            args_on
                .windows(3)
                .any(|w| w[0] == "--ro-bind" && w[1] == hooks_str && w[2] == hooks_str),
            "missing .git/hooks --ro-bind in {args_on:?}"
        );

        // Check blocked credentials dir inside workspace is masked with --tmpfs
        let creds_str = fs::canonicalize(&creds)
            .unwrap()
            .to_string_lossy()
            .to_string();
        assert!(
            args_on
                .windows(2)
                .any(|w| w[0] == "--tmpfs" && w[1] == creds_str),
            "missing credentials --tmpfs mask in {args_on:?}"
        );

        // Check network OFF toggles to --unshare-net
        req.network_enabled = false;
        let args_off = arg_strings(&build_bwrap_args(&req, &env));
        assert!(args_off.contains(&"--unshare-net".to_string()));
        assert!(!args_off.contains(&"--share-net".to_string()));
    }

    #[test]
    fn bwrap_args_cargo_does_not_mount_credentials_toml() {
        let tmp = TempDir::new("cargo");
        let home = tmp.0.join("home");
        let cargo = home.join(".cargo");
        let ws = tmp.0.join("ws");
        fs::create_dir_all(cargo.join("bin")).unwrap();
        fs::create_dir_all(&ws).unwrap();
        fs::write(
            cargo.join("credentials.toml"),
            "[registry]\ntoken='secret'\n",
        )
        .unwrap();

        let req = RunRequest {
            workspace: ws.clone(),
            cwd: ws.clone(),
            command: "true".to_string(),
            timeout_secs: 10,
            sandbox_enabled: true,
            network_enabled: true,
            repo_root: ws.clone(),
            home_dir: home.clone(),
            policy: CodingPolicy::default(),
        };
        let env = build_sanitized_env(vec![], &home, &sandbox_cache_dir(&ws), true);
        let args = arg_strings(&build_bwrap_args(&req, &env));
        let cargo_str = cargo.to_string_lossy().to_string();
        assert!(
            !args
                .windows(3)
                .any(|w| w[0] == "--ro-bind" && w[1] == cargo_str),
            "must not mount full ~/.cargo directory: {args:?}"
        );
        assert!(
            !args.iter().any(|a| a.contains("credentials.toml")),
            "must not mount credentials.toml: {args:?}"
        );
        let bin_str = cargo.join("bin").to_string_lossy().to_string();
        assert!(
            args.windows(3)
                .any(|w| w[0] == "--ro-bind" && w[1] == bin_str && w[2] == bin_str)
        );
    }

    #[test]
    fn sanitized_env_injects_non_interactive_defaults_and_bwrap_forwards_them() {
        let tmp = TempDir::new("nonint");
        let home = tmp.0.join("home");
        let ws = tmp.0.join("ws");
        fs::create_dir_all(&home).unwrap();
        fs::create_dir_all(&ws).unwrap();

        let env = build_sanitized_env(vec![], &home, &sandbox_cache_dir(&ws), true);
        assert_eq!(env.get("CI").map(String::as_str), Some("true"));
        assert_eq!(env.get("NPM_CONFIG_YES").map(String::as_str), Some("true"));
        assert_eq!(env.get("GIT_TERMINAL_PROMPT").map(String::as_str), Some("0"));

        let req = RunRequest {
            workspace: ws.clone(),
            cwd: ws.clone(),
            command: "true".to_string(),
            timeout_secs: 10,
            sandbox_enabled: true,
            network_enabled: false,
            repo_root: ws.clone(),
            home_dir: home.clone(),
            policy: CodingPolicy::default(),
        };
        let args = arg_strings(&build_bwrap_args(&req, &env));
        for (k, v) in [
            ("CI", "true"),
            ("NPM_CONFIG_YES", "true"),
            ("GIT_TERMINAL_PROMPT", "0"),
        ] {
            assert!(
                args.windows(3)
                    .any(|w| w[0] == "--setenv" && w[1] == k && w[2] == v),
                "missing --setenv {k} {v} in {args:?}"
            );
        }
    }

    #[test]
    fn offline_network_hint_triggers_only_when_disabled_and_nonzero() {
        let signatures = [
            "getaddrinfo EAI_AGAIN registry.npmjs.org",
            "Error: ENOTFOUND example.com",
            "fatal: unable to access: getaddrinfo failed",
            "Temporary failure in name resolution",
            "curl: (6) Could not resolve host: example.com",
            "connect: Network is unreachable",
            "Error: ECONNREFUSED 127.0.0.1:443",
        ];
        for sig in signatures {
            let hint = detect_offline_network_hint(false, 1, "", sig);
            assert_eq!(hint.as_deref(), Some(OFFLINE_HINT_TEXT), "missed {sig}");
            let hint_stdout = detect_offline_network_hint(false, 2, sig, "");
            assert_eq!(
                hint_stdout.as_deref(),
                Some(OFFLINE_HINT_TEXT),
                "missed stdout {sig}"
            );
            assert!(detect_offline_network_hint(true, 1, "", sig).is_none());
            assert!(detect_offline_network_hint(false, 0, "", sig).is_none());
        }
        assert!(detect_offline_network_hint(false, 1, "", "syntax error near token").is_none());
    }
}
