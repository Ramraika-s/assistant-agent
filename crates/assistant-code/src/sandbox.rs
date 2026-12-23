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
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub timed_out: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub hint: Option<String>,
}

const OFFLINE_HINT_TEXT: &str = "Sandbox network is disabled. Retry coding__code_run with allow_network=true to request one-time user approval.";

/// Split a shell command string into segments separated outside quotes by `&&`, `||`, `;`, `|`, or `\n`.
/// Each token stores `(value, was_quoted)`.
fn split_command_segments(command: &str) -> Vec<Vec<(String, bool)>> {
    let mut segments: Vec<Vec<(String, bool)>> = Vec::new();
    let mut current_seg: Vec<(String, bool)> = Vec::new();
    let mut current = String::new();
    let mut has_token = false;
    let mut was_quoted = false;
    let mut in_single = false;
    let mut in_double = false;

    let flush_token = |seg: &mut Vec<(String, bool)>,
                       tok: &mut String,
                       has: &mut bool,
                       quoted: &mut bool| {
        if *has {
            seg.push((std::mem::take(tok), *quoted));
            *has = false;
            *quoted = false;
        }
    };
    let flush_seg = |segs: &mut Vec<Vec<(String, bool)>>,
                     seg: &mut Vec<(String, bool)>,
                     tok: &mut String,
                     has: &mut bool,
                     quoted: &mut bool| {
        flush_token(seg, tok, has, quoted);
        if !seg.is_empty() {
            segs.push(std::mem::take(seg));
        }
    };

    let mut chars = command.chars().peekable();
    while let Some(ch) = chars.next() {
        if in_single {
            if ch == '\'' {
                in_single = false;
            } else {
                current.push(ch);
            }
            continue;
        }
        if in_double {
            match ch {
                '"' => in_double = false,
                '\\' => {
                    if let Some(&next) = chars.peek() {
                        match next {
                            '"' | '\\' | '$' | '`' => {
                                current.push(chars.next().unwrap());
                            }
                            '\n' => {
                                chars.next();
                            }
                            _ => current.push(ch),
                        }
                    } else {
                        current.push(ch);
                    }
                }
                _ => current.push(ch),
            }
            continue;
        }

        match ch {
            '\'' => {
                in_single = true;
                has_token = true;
                was_quoted = true;
            }
            '"' => {
                in_double = true;
                has_token = true;
                was_quoted = true;
            }
            '\\' => {
                if let Some(next) = chars.next()
                    && next != '\n'
                {
                    has_token = true;
                    current.push(next);
                }
            }
            '&' => {
                if chars.peek() == Some(&'&') {
                    chars.next();
                }
                flush_seg(
                    &mut segments,
                    &mut current_seg,
                    &mut current,
                    &mut has_token,
                    &mut was_quoted,
                );
            }
            '|' => {
                if chars.peek() == Some(&'|') {
                    chars.next();
                }
                flush_seg(
                    &mut segments,
                    &mut current_seg,
                    &mut current,
                    &mut has_token,
                    &mut was_quoted,
                );
            }
            ';' | '\n' => {
                flush_seg(
                    &mut segments,
                    &mut current_seg,
                    &mut current,
                    &mut has_token,
                    &mut was_quoted,
                );
            }
            c if c.is_whitespace() => {
                flush_token(&mut current_seg, &mut current, &mut has_token, &mut was_quoted);
            }
            _ => {
                has_token = true;
                current.push(ch);
            }
        }
    }

    flush_seg(
        &mut segments,
        &mut current_seg,
        &mut current,
        &mut has_token,
        &mut was_quoted,
    );
    segments
}

fn token_basename(tok: &str) -> &str {
    tok.rsplit('/').next().unwrap_or(tok)
}

fn is_env_assignment(tok: &str) -> bool {
    let Some((key, _val)) = tok.split_once('=') else {
        return false;
    };
    let mut chars = key.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    (first.is_ascii_alphabetic() || first == '_')
        && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn strip_env_and_wrappers(mut tokens: &[(String, bool)]) -> &[(String, bool)] {
    loop {
        while let Some((tok, quoted)) = tokens.first() {
            if !quoted && is_env_assignment(tok) {
                tokens = &tokens[1..];
            } else {
                break;
            }
        }
        let Some((head, quoted)) = tokens.first() else {
            return tokens;
        };
        if *quoted {
            return tokens;
        }
        match token_basename(head) {
            "command" => {
                tokens = &tokens[1..];
                while let Some((tok, q)) = tokens.first() {
                    if *q {
                        break;
                    }
                    if tok == "--" {
                        tokens = &tokens[1..];
                        break;
                    }
                    if matches!(tok.as_str(), "-p" | "-v" | "-V") {
                        tokens = &tokens[1..];
                    } else {
                        break;
                    }
                }
            }
            "env" => {
                tokens = &tokens[1..];
                while let Some((tok, q)) = tokens.first() {
                    if *q {
                        break;
                    }
                    if tok == "--" {
                        tokens = &tokens[1..];
                        break;
                    }
                    if matches!(tok.as_str(), "-u" | "-C" | "-S" | "--unset" | "--chdir" | "--split-string") {
                        tokens = &tokens[tokens.len().min(2)..];
                    } else if tok.starts_with('-') || is_env_assignment(tok) {
                        tokens = &tokens[1..];
                    } else {
                        break;
                    }
                }
            }
            "time" => {
                tokens = &tokens[1..];
                while let Some((tok, q)) = tokens.first() {
                    if *q {
                        break;
                    }
                    if tok == "--" {
                        tokens = &tokens[1..];
                        break;
                    }
                    if matches!(tok.as_str(), "-f" | "-o") {
                        tokens = &tokens[tokens.len().min(2)..];
                    } else if tok.starts_with('-') {
                        tokens = &tokens[1..];
                    } else {
                        break;
                    }
                }
            }
            "nice" => {
                tokens = &tokens[1..];
                while let Some((tok, q)) = tokens.first() {
                    if *q {
                        break;
                    }
                    if tok == "--" {
                        tokens = &tokens[1..];
                        break;
                    }
                    if tok == "-n" || tok == "--adjustment" {
                        tokens = &tokens[tokens.len().min(2)..];
                    } else if tok.starts_with('-') {
                        tokens = &tokens[1..];
                    } else {
                        break;
                    }
                }
            }
            "nohup" => {
                tokens = &tokens[1..];
                if let Some((tok, q)) = tokens.first()
                    && !q
                    && tok == "--"
                {
                    tokens = &tokens[1..];
                }
            }
            _ => return tokens,
        }
    }
}

fn has_help_or_version_flag(tokens: &[(String, bool)]) -> bool {
    tokens
        .iter()
        .skip(1)
        .any(|(tok, quoted)| !quoted && matches!(tok.as_str(), "--help" | "-h" | "--version" | "-v" | "-V"))
}

fn next_positional_index(tokens: &[(String, bool)], start: usize, value_flags: &[&str]) -> Option<usize> {
    let mut i = start;
    while i < tokens.len() {
        let (tok, quoted) = &tokens[i];
        if *quoted {
            return None;
        }
        if tok == "--" {
            return (i + 1 < tokens.len() && !tokens[i + 1].1).then_some(i + 1);
        }
        if value_flags.contains(&tok.as_str()) {
            i += 2;
            continue;
        }
        if tok.starts_with('-') {
            i += 1;
            continue;
        }
        return Some(i);
    }
    None
}

fn command_uses_network_tool(command: &str) -> bool {
    for seg in split_command_segments(command) {
        let tokens = strip_env_and_wrappers(&seg);
        let Some((head, _)) = tokens.first() else {
            continue;
        };
        match token_basename(head) {
            "npm" | "npx" | "pnpm" | "yarn" | "pip" | "pip3" | "uv" | "cargo" | "curl" | "wget" => {
                return true;
            }
            "git" => {
                let value_flags = [
                    "-C",
                    "-c",
                    "--git-dir",
                    "--work-tree",
                    "--namespace",
                    "--exec-path",
                    "--super-prefix",
                ];
                if let Some(sub_idx) = next_positional_index(tokens, 1, &value_flags)
                    && matches!(
                        tokens[sub_idx].0.as_str(),
                        "clone" | "fetch" | "pull" | "push"
                    )
                {
                    return true;
                }
            }
            _ => {}
        }
    }
    false
}

fn detect_vite_subcommand(tokens: &[(String, bool)], start: usize) -> Option<&'static str> {
    let value_flags = [
        "--config", "-c", "--base", "--mode", "-m", "--logLevel", "-l", "--host", "--port",
        "--outDir",
    ];
    match next_positional_index(tokens, start, &value_flags) {
        None => Some("vite"),
        Some(idx) => match tokens[idx].0.as_str() {
            "dev" => Some("vite dev"),
            "serve" => Some("vite serve"),
            "preview" => Some("vite preview"),
            _ => None,
        },
    }
}

fn detect_flask_subcommand(tokens: &[(String, bool)], start: usize) -> Option<&'static str> {
    let value_flags = ["-A", "--app", "-e", "--env-file", "--instance-path"];
    if let Some(idx) = next_positional_index(tokens, start, &value_flags)
        && tokens[idx].0 == "run"
    {
        return Some("flask run");
    }
    None
}

fn detect_foreground_dev_server_in_tokens(tokens: &[(String, bool)]) -> Option<&'static str> {
    let tokens = strip_env_and_wrappers(tokens);
    let (head, head_quoted) = tokens.first()?;
    if *head_quoted || has_help_or_version_flag(tokens) {
        return None;
    }

    let bin = token_basename(head);
    match bin {
        "uv" => {
            if let Some((sub, sub_quoted)) = tokens.get(1)
                && !sub_quoted
                && sub == "run"
            {
                let value_flags = [
                    "-p",
                    "--python",
                    "--with",
                    "--group",
                    "--extra",
                    "--directory",
                    "--project",
                    "--env-file",
                    "--package",
                ];
                if let Some(inner_idx) = next_positional_index(tokens, 2, &value_flags) {
                    return detect_foreground_dev_server_in_tokens(&tokens[inner_idx..]);
                }
            }
            None
        }
        "npm" => {
            let value_flags = ["--prefix", "-C", "--workspace", "-w", "--cwd"];
            let idx = next_positional_index(tokens, 1, &value_flags)?;
            match tokens[idx].0.as_str() {
                "start" => Some("npm start"),
                "run" | "run-script" => {
                    let script_idx = next_positional_index(tokens, idx + 1, &value_flags)?;
                    match tokens[script_idx].0.as_str() {
                        "dev" => Some("npm run dev"),
                        "start" => Some("npm run start"),
                        _ => None,
                    }
                }
                _ => None,
            }
        }
        "pnpm" => {
            let value_flags = ["-C", "--dir", "--filter", "-F", "--workspace"];
            let idx = next_positional_index(tokens, 1, &value_flags)?;
            match tokens[idx].0.as_str() {
                "dev" => Some("pnpm dev"),
                "start" => Some("pnpm start"),
                "run" => {
                    let script_idx = next_positional_index(tokens, idx + 1, &value_flags)?;
                    match tokens[script_idx].0.as_str() {
                        "dev" => Some("pnpm run dev"),
                        "start" => Some("pnpm start"),
                        _ => None,
                    }
                }
                _ => None,
            }
        }
        "yarn" => {
            let value_flags = ["--cwd"];
            let idx = next_positional_index(tokens, 1, &value_flags)?;
            match tokens[idx].0.as_str() {
                "dev" => Some("yarn dev"),
                "start" => Some("yarn start"),
                "run" => {
                    let script_idx = next_positional_index(tokens, idx + 1, &value_flags)?;
                    match tokens[script_idx].0.as_str() {
                        "dev" => Some("yarn run dev"),
                        "start" => Some("yarn start"),
                        _ => None,
                    }
                }
                _ => None,
            }
        }
        "next" => {
            let idx = next_positional_index(tokens, 1, &[])?;
            (tokens[idx].0 == "dev").then_some("next dev")
        }
        "npx" => {
            let value_flags = ["-p", "--package", "-c", "--call"];
            let idx = next_positional_index(tokens, 1, &value_flags)?;
            match token_basename(&tokens[idx].0) {
                "next" => {
                    let sub_idx = next_positional_index(tokens, idx + 1, &[])?;
                    (tokens[sub_idx].0 == "dev").then_some("npx next dev")
                }
                "vite" => detect_vite_subcommand(tokens, idx + 1),
                _ => None,
            }
        }
        "vite" => detect_vite_subcommand(tokens, 1),
        "uvicorn" => Some("uvicorn"),
        "flask" => detect_flask_subcommand(tokens, 1),
        "manage.py" => {
            let idx = next_positional_index(tokens, 1, &[])?;
            (tokens[idx].0 == "runserver").then_some("manage.py runserver")
        }
        "cargo" => {
            let mut i = 1;
            while i < tokens.len() {
                let (tok, quoted) = &tokens[i];
                if *quoted {
                    return None;
                }
                if tok.starts_with('+') || tok.starts_with('-') {
                    i += 1;
                    continue;
                }
                return (tok == "watch").then_some("cargo watch");
            }
            None
        }
        _ if bin == "python" || bin == "python3" || bin.starts_with("python3.") => {
            let mut i = 1;
            while i < tokens.len() {
                let (tok, quoted) = &tokens[i];
                if *quoted {
                    return None;
                }
                if tok == "-m" {
                    let (module, mod_quoted) = tokens.get(i + 1)?;
                    if *mod_quoted {
                        return None;
                    }
                    return match module.as_str() {
                        "uvicorn" => Some("uvicorn"),
                        "flask" => detect_flask_subcommand(tokens, i + 2),
                        _ => None,
                    };
                }
                if tok.starts_with('-') {
                    i += 1;
                    continue;
                }
                if token_basename(tok) == "manage.py"
                    && let Some(sub_idx) = next_positional_index(tokens, i + 1, &[])
                    && tokens[sub_idx].0 == "runserver"
                {
                    return Some("manage.py runserver");
                }
                return None;
            }
            None
        }
        _ => None,
    }
}

/// Detect long-running foreground dev/watch servers that would hang `code_run` until timeout.
pub fn detect_foreground_dev_server(command: &str) -> Option<&'static str> {
    for seg in split_command_segments(command) {
        if let Some(matched) = detect_foreground_dev_server_in_tokens(&seg) {
            return Some(matched);
        }
    }
    None
}

/// Return a self-correcting hint when a command fails due to offline/DNS errors or times out on a network tool while network is disabled.
pub fn detect_offline_network_hint(
    command: &str,
    network_enabled: bool,
    exit_code: i32,
    timed_out: bool,
    stdout: &str,
    stderr: &str,
) -> Option<String> {
    if network_enabled || (exit_code == 0 && !timed_out) {
        return None;
    }
    if timed_out && command_uses_network_tool(command) {
        return Some(OFFLINE_HINT_TEXT.to_string());
    }
    const SIGNATURES: &[&str] = &[
        "eai_again",
        "enotfound",
        "getaddrinfo",
        "temporary failure in name resolution",
        "could not resolve host",
        "network is unreachable",
        "econnrefused",
        "eai_noname",
        "err_socket_timeout",
        "etimedout",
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
    network_enabled: bool,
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

    // Fast-fail retry caps strictly when network is disabled so package managers fail quickly
    // instead of burning 60s on exponential DNS backoff.
    if !network_enabled {
        env.insert("NPM_CONFIG_FETCH_RETRIES".to_string(), "0".to_string());
        env.insert(
            "NPM_CONFIG_FETCH_RETRY_MINTIMEOUT".to_string(),
            "500".to_string(),
        );
        env.insert(
            "NPM_CONFIG_FETCH_RETRY_MAXTIMEOUT".to_string(),
            "1000".to_string(),
        );
        env.insert("PIP_RETRIES".to_string(), "0".to_string());
        env.insert("PIP_DEFAULT_TIMEOUT".to_string(), "5".to_string());
    }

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

fn process_group_alive(pgid: libc::pid_t) -> bool {
    let rc = unsafe { libc::kill(-pgid, 0) };
    if rc == 0 {
        true
    } else {
        io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH)
    }
}

fn kill_process_group(child: &mut Child) {
    let pgid = child.id() as libc::pid_t;
    if pgid <= 0 {
        return;
    }
    unsafe {
        let _ = libc::kill(-pgid, libc::SIGTERM);
    }
    let mut reaped = false;
    let deadline = Instant::now() + Duration::from_millis(250);
    while Instant::now() < deadline {
        if !reaped && matches!(child.try_wait(), Ok(Some(_))) {
            reaped = true;
        }
        if reaped && !process_group_alive(pgid) {
            return;
        }
        thread::sleep(Duration::from_millis(20));
    }
    unsafe {
        let _ = libc::kill(-pgid, libc::SIGKILL);
    }
    if !reaped {
        let _ = child.wait();
    }
    let kill_deadline = Instant::now() + Duration::from_millis(250);
    while Instant::now() < kill_deadline && process_group_alive(pgid) {
        thread::sleep(Duration::from_millis(10));
    }
}

struct ChildGroupGuard {
    child: Option<Child>,
}

impl ChildGroupGuard {
    fn new(child: Child) -> Self {
        Self { child: Some(child) }
    }

    fn child_mut(&mut self) -> &mut Child {
        self.child.as_mut().expect("child already disarmed")
    }

    fn disarm(mut self) {
        self.child = None;
    }
}

impl Drop for ChildGroupGuard {
    fn drop(&mut self) {
        if let Some(child) = self.child.as_mut() {
            kill_process_group(child);
        }
    }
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
            timed_out: false,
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
        req.network_enabled,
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
        .stderr(Stdio::piped())
        .process_group(0);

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
                timed_out: false,
                hint: None,
            };
        }
    };

    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();
    let mut guard = ChildGroupGuard::new(child);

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
        match guard.child_mut().try_wait() {
            Ok(Some(status)) => break status.code().unwrap_or(-1),
            Ok(None) => {
                if started.elapsed() >= timeout {
                    timed_out = true;
                    kill_process_group(guard.child_mut());
                    break 124;
                }
                thread::sleep(Duration::from_millis(20));
            }
            Err(_) => {
                kill_process_group(guard.child_mut());
                break -1;
            }
        }
    };
    guard.disarm();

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
    let hint = detect_offline_network_hint(
        &req.command,
        req.network_enabled,
        exit_code,
        timed_out,
        &stdout,
        &stderr,
    );

    RunResult {
        ok: exit_code == 0 && !timed_out,
        exit_code,
        cwd: cwd_display,
        stdout,
        stderr,
        duration_ms: started.elapsed().as_millis() as u64,
        truncated: out_trunc || err_trunc,
        sandboxed: req.sandbox_enabled,
        timed_out,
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
        let env = build_sanitized_env(host, &home, &cache, true, false);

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

        let env = build_sanitized_env(vec![], &home, &sandbox_cache_dir(&repo), true, true);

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
        let env = build_sanitized_env(vec![], &home, &sandbox_cache_dir(&ws), true, true);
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

        let env = build_sanitized_env(vec![], &home, &sandbox_cache_dir(&ws), true, false);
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
            "getaddrinfo EAI_NONAME registry.npmjs.org",
            "Error: ERR_SOCKET_TIMEOUT",
            "connect ETIMEDOUT 104.16.25.34:443",
        ];
        for sig in signatures {
            let hint = detect_offline_network_hint("echo test", false, 1, false, "", sig);
            assert_eq!(hint.as_deref(), Some(OFFLINE_HINT_TEXT), "missed {sig}");
            let hint_stdout = detect_offline_network_hint("echo test", false, 2, false, sig, "");
            assert_eq!(
                hint_stdout.as_deref(),
                Some(OFFLINE_HINT_TEXT),
                "missed stdout {sig}"
            );
            assert!(detect_offline_network_hint("echo test", true, 1, false, "", sig).is_none());
            assert!(detect_offline_network_hint("echo test", false, 0, false, "", sig).is_none());
        }
        assert!(
            detect_offline_network_hint("echo test", false, 1, false, "", "syntax error near token")
                .is_none()
        );
    }

    #[test]
    fn offline_fast_fail_env_injected_only_when_network_disabled() {
        let home = PathBuf::from("/tmp/mock-home");
        let cache = PathBuf::from("/tmp/mock-cache");
        let offline = build_sanitized_env(vec![], &home, &cache, true, false);
        assert_eq!(
            offline.get("NPM_CONFIG_FETCH_RETRIES").map(String::as_str),
            Some("0")
        );
        assert_eq!(
            offline
                .get("NPM_CONFIG_FETCH_RETRY_MINTIMEOUT")
                .map(String::as_str),
            Some("500")
        );
        assert_eq!(
            offline
                .get("NPM_CONFIG_FETCH_RETRY_MAXTIMEOUT")
                .map(String::as_str),
            Some("1000")
        );
        assert_eq!(offline.get("PIP_RETRIES").map(String::as_str), Some("0"));
        assert_eq!(
            offline.get("PIP_DEFAULT_TIMEOUT").map(String::as_str),
            Some("5")
        );

        let online = build_sanitized_env(vec![], &home, &cache, true, true);
        for key in [
            "NPM_CONFIG_FETCH_RETRIES",
            "NPM_CONFIG_FETCH_RETRY_MINTIMEOUT",
            "NPM_CONFIG_FETCH_RETRY_MAXTIMEOUT",
            "PIP_RETRIES",
            "PIP_DEFAULT_TIMEOUT",
        ] {
            assert!(
                !online.contains_key(key),
                "online env must not inject fast-fail var {key}"
            );
        }
    }

    #[test]
    fn offline_network_hint_triggers_on_network_tool_timeout_only() {
        for cmd in [
            "npm install",
            "pnpm add react",
            "cargo fetch",
            "git clone https://example.com/repo.git",
            "curl https://example.com",
            "pip install requests",
        ] {
            assert_eq!(
                detect_offline_network_hint(cmd, false, 124, true, "", "Command timed out after 5s")
                    .as_deref(),
                Some(OFFLINE_HINT_TEXT),
                "expected timeout hint for {cmd}"
            );
            assert!(
                detect_offline_network_hint(cmd, true, 124, true, "", "Command timed out after 5s")
                    .is_none(),
                "must not hint when network_enabled=true for {cmd}"
            );
        }
        assert!(
            detect_offline_network_hint(
                "sleep 5",
                false,
                124,
                true,
                "",
                "Command timed out after 1s"
            )
            .is_none()
        );
        assert!(
            detect_offline_network_hint(
                "git status",
                false,
                124,
                true,
                "",
                "Command timed out after 1s"
            )
            .is_none()
        );
    }

    #[test]
    fn foreground_dev_server_detection_true_and_false_positives() {
        for dev_cmd in [
            "npm run dev",
            "npm start",
            "pnpm dev",
            "pnpm start",
            "yarn dev",
            "yarn start",
            "next dev",
            "npx next dev",
            "vite",
            "vite dev",
            "vite preview",
            "uvicorn app:app --reload",
            "python -m uvicorn app:app",
            "flask run",
            "python manage.py runserver",
            "cargo watch -x test",
            "cd app && npm run dev",
            "FOO=bar env npm run dev",
            "uv run uvicorn app:app",
        ] {
            assert!(
                detect_foreground_dev_server(dev_cmd).is_some(),
                "expected dev-server match for: {dev_cmd}"
            );
        }

        for safe_cmd in [
            "npm run build",
            "npm test",
            "npm run lint",
            "npm install",
            "npm ci",
            "next build",
            "vite build",
            "vite --mode production build",
            "cargo build",
            "cargo test",
            "pytest",
            "npm run dev -- --help",
            "vite --version",
            "echo \"npm run dev\"",
            "grep \"next dev\" package.json",
            "git status",
        ] {
            assert_eq!(
                detect_foreground_dev_server(safe_cmd),
                None,
                "false positive for: {safe_cmd}"
            );
        }
    }

    #[test]
    fn timeout_kills_entire_process_group_including_grandchildren() {
        let tmp = TempDir::new("pgkill");
        let home = tmp.0.join("home");
        let ws = tmp.0.join("ws");
        fs::create_dir_all(&home).unwrap();
        fs::create_dir_all(&ws).unwrap();

        let req = RunRequest {
            workspace: ws.clone(),
            cwd: ws.clone(),
            command: "sh -c 'sleep 30 & echo $!; wait'".to_string(),
            timeout_secs: 1,
            sandbox_enabled: false,
            network_enabled: false,
            repo_root: ws.clone(),
            home_dir: home,
            policy: CodingPolicy::default(),
        };

        let res = execute_command(&req);
        assert!(res.timed_out, "expected timed_out=true, got {res:?}");
        assert_eq!(res.exit_code, 124);
        assert!(!res.ok);

        let pid: libc::pid_t = res
            .stdout
            .trim()
            .parse()
            .unwrap_or_else(|e| panic!("expected grandchild PID in stdout {:?}: {e}", res.stdout));
        assert!(pid > 0);

        let rc = unsafe { libc::kill(pid, 0) };
        assert_eq!(rc, -1, "grandchild PID {pid} is still alive after timeout");
        assert_eq!(
            io::Error::last_os_error().raw_os_error(),
            Some(libc::ESRCH),
            "expected ESRCH for dead grandchild PID {pid}"
        );
    }
}
