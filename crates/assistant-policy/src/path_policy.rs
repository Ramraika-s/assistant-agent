use std::collections::VecDeque;
use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::types::{CodingPolicy, PathOp, PathVerdict};

const MAX_SYMLINK_DEPTH: usize = 40;

pub fn resolve_home_dir() -> PathBuf {
    std::env::var_os("HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("/"))
}

pub fn expand_tilde(raw: &str, home: &Path) -> PathBuf {
    if raw == "~" {
        return home.to_path_buf();
    }
    if let Some(rest) = raw.strip_prefix("~/") {
        return home.join(rest);
    }
    PathBuf::from(raw)
}

pub fn normalize_lexical(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for comp in path.components() {
        match comp {
            Component::Prefix(p) => out.push(p.as_os_str()),
            Component::RootDir => out.push(comp.as_os_str()),
            Component::CurDir => {}
            Component::ParentDir => {
                if !out.pop() {
                    out.push(Component::RootDir.as_os_str());
                }
            }
            Component::Normal(part) => out.push(part),
        }
    }
    if out.as_os_str().is_empty() {
        PathBuf::from("/")
    } else {
        out
    }
}

/// Resolve symlinks aggressively, including dangling symlinks and non-existent leaf paths.
///
/// For non-existent paths, canonicalizes the deepest existing ancestor (following any dangling
/// symlinks along the way) and re-joins the remaining components cleanly.
pub fn resolve_canonical_path(raw: &str, base_dir: Option<&Path>, home: &Path) -> PathBuf {
    let expanded = expand_tilde(raw, home);
    let combined = if expanded.is_absolute() {
        expanded
    } else if let Some(base) = base_dir {
        base.join(expanded)
    } else {
        home.join(expanded)
    };
    resolve_path_with_dangling_symlinks(&combined, MAX_SYMLINK_DEPTH)
}

fn resolve_path_with_dangling_symlinks(path: &Path, depth_left: usize) -> PathBuf {
    if depth_left == 0 {
        return normalize_lexical(path);
    }

    // Fast path when the full path already exists on disk (and is not a dangling symlink).
    if let Ok(canon) = fs::canonicalize(path) {
        return canon;
    }

    let mut pending: VecDeque<PathBuf> = path
        .components()
        .map(|c| PathBuf::from(c.as_os_str()))
        .collect();
    let mut resolved = PathBuf::new();

    while let Some(comp) = pending.pop_front() {
        if comp.as_os_str() == "." {
            continue;
        }
        if comp.as_os_str() == ".." {
            if !resolved.pop() {
                resolved.push("/");
            }
            continue;
        }
        let candidate = if resolved.as_os_str().is_empty() {
            comp.clone()
        } else {
            resolved.join(&comp)
        };

        if let Ok(meta) = fs::symlink_metadata(&candidate) {
            if meta.file_type().is_symlink() {
                if let Ok(target) = fs::read_link(&candidate) {
                    let next = if target.is_absolute() {
                        target
                    } else {
                        resolved.join(target)
                    };
                    let mut rebuilt = next;
                    for rem in pending {
                        rebuilt.push(rem);
                    }
                    return resolve_path_with_dangling_symlinks(&rebuilt, depth_left - 1);
                }
            } else if let Ok(canon) = fs::canonicalize(&candidate) {
                resolved = canon;
                continue;
            }
        }
        resolved = candidate;
    }

    normalize_lexical(&resolved)
}

pub fn is_within(path: &Path, root: &Path) -> bool {
    path == root || path.starts_with(root)
}

pub fn is_git_hooks_path(path: &Path) -> bool {
    let parts: Vec<&str> = path
        .components()
        .filter_map(|c| match c {
            Component::Normal(os) => os.to_str(),
            _ => None,
        })
        .collect();
    parts.windows(2).any(|w| w[0] == ".git" && w[1] == "hooks")
}

pub fn canonical_protected_dirs(policy: &CodingPolicy, home: &Path) -> Vec<(String, PathBuf)> {
    policy
        .protected_directories
        .iter()
        .map(|entry| {
            let resolved = resolve_canonical_path(entry, Some(home), home);
            (entry.clone(), resolved)
        })
        .collect()
}

pub fn evaluate_path(
    policy: &CodingPolicy,
    raw_path: &str,
    op: PathOp,
    workspace_override: Option<&Path>,
    home: &Path,
) -> PathVerdict {
    if raw_path.trim().is_empty() {
        return PathVerdict::Blocked {
            reason: "Path must not be empty".to_string(),
        };
    }

    let workspace_owned = workspace_override.map(|p| p.to_path_buf()).or_else(|| {
        policy
            .active_workspace
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .map(|s| resolve_canonical_path(s, Some(home), home))
    });
    let workspace_ref = workspace_owned.as_deref();

    let resolved = resolve_canonical_path(raw_path, workspace_ref, home);
    let lexical = normalize_lexical(&expand_tilde(raw_path, home));

    // 1. Check protected/blocked directories (both resolved and lexical forms).
    for (label, protected) in canonical_protected_dirs(policy, home) {
        if is_within(&resolved, &protected) || is_within(&lexical, &protected) {
            return PathVerdict::Blocked {
                reason: format!(
                    "Path '{}' resolves inside protected directory '{}'",
                    resolved.display(),
                    label
                ),
            };
        }
    }

    // 2. Block writes/edits/creates inside any .git/hooks directory when enabled.
    if op == PathOp::Write
        && policy.block_git_hooks_write
        && (is_git_hooks_path(&resolved) || is_git_hooks_path(&lexical))
    {
        return PathVerdict::Blocked {
            reason: format!(
                "Write access to git hooks directory is blocked: '{}'",
                resolved.display()
            ),
        };
    }

    // 3. Active workspace is allowed (normal .env reads/writes remain permitted).
    if let Some(ws) = workspace_ref {
        let ws_canon = resolve_canonical_path(&ws.to_string_lossy(), Some(home), home);
        if is_within(&resolved, &ws_canon) {
            return PathVerdict::Allowed;
        }
    }

    // 4. Configured allowed directories.
    for entry in &policy.allowed_directories {
        let allowed_root = resolve_canonical_path(entry, Some(home), home);
        if is_within(&resolved, &allowed_root) {
            return PathVerdict::Allowed;
        }
    }

    PathVerdict::RequiresApproval {
        reason: format!(
            "Path '{}' is outside allowed directories and active workspace",
            resolved.display()
        ),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(0);

    struct TempDir(PathBuf);

    impl TempDir {
        fn new(prefix: &str) -> Self {
            let id = COUNTER.fetch_add(1, Ordering::Relaxed);
            let dir = std::env::temp_dir().join(format!(
                "assistant-policy-path-{prefix}-{}-{id}",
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

    #[test]
    fn symlink_escape_to_protected_dir_is_blocked() {
        let tmp = TempDir::new("symlink");
        let home = tmp.0.join("home");
        let ws = home.join("Desktop/project");
        let ssh = home.join(".ssh");
        fs::create_dir_all(&ws).unwrap();
        fs::create_dir_all(&ssh).unwrap();
        fs::write(ssh.join("id_rsa"), "secret").unwrap();

        let escape_link = ws.join("escape_ssh");
        symlink(&ssh, &escape_link).unwrap();

        let policy = CodingPolicy {
            allowed_directories: vec![home.join("Desktop").to_string_lossy().to_string()],
            protected_directories: vec![ssh.to_string_lossy().to_string()],
            active_workspace: Some(ws.to_string_lossy().to_string()),
            ..CodingPolicy::default()
        };

        let verdict_existing =
            evaluate_path(&policy, "escape_ssh/id_rsa", PathOp::Read, None, &home);
        assert!(verdict_existing.is_blocked(), "got {verdict_existing:?}");

        // Non-existent file through symlink into protected dir.
        let verdict_missing =
            evaluate_path(&policy, "escape_ssh/new_key", PathOp::Write, None, &home);
        assert!(verdict_missing.is_blocked(), "got {verdict_missing:?}");
    }

    #[test]
    fn dangling_symlink_into_protected_dir_is_blocked() {
        let tmp = TempDir::new("dangling");
        let home = tmp.0.join("home");
        let ws = home.join("Desktop/project");
        let ssh = home.join(".ssh");
        fs::create_dir_all(&ws).unwrap();
        fs::create_dir_all(&ssh).unwrap();

        let link = ws.join("dangling_key");
        symlink(ssh.join("future_key"), &link).unwrap();

        let policy = CodingPolicy {
            allowed_directories: vec![home.join("Desktop").to_string_lossy().to_string()],
            protected_directories: vec![ssh.to_string_lossy().to_string()],
            active_workspace: Some(ws.to_string_lossy().to_string()),
            ..CodingPolicy::default()
        };

        let verdict = evaluate_path(&policy, "dangling_key", PathOp::Write, None, &home);
        assert!(verdict.is_blocked(), "got {verdict:?}");
    }

    #[test]
    fn git_hooks_write_blocked_but_env_allowed() {
        let tmp = TempDir::new("hooks");
        let home = tmp.0.join("home");
        let ws = home.join("Desktop/repo");
        fs::create_dir_all(ws.join(".git/hooks")).unwrap();

        let policy = CodingPolicy {
            allowed_directories: vec![home.join("Desktop").to_string_lossy().to_string()],
            protected_directories: vec![home.join(".ssh").to_string_lossy().to_string()],
            block_git_hooks_write: true,
            active_workspace: Some(ws.to_string_lossy().to_string()),
            ..CodingPolicy::default()
        };

        // Write to .git/hooks blocked
        let write_hook =
            evaluate_path(&policy, ".git/hooks/pre-commit", PathOp::Write, None, &home);
        assert!(write_hook.is_blocked(), "got {write_hook:?}");

        // Read from .git/hooks allowed
        let read_hook = evaluate_path(&policy, ".git/hooks/pre-commit", PathOp::Read, None, &home);
        assert!(read_hook.is_allowed(), "got {read_hook:?}");

        // Normal workspace .env read and write allowed
        assert!(evaluate_path(&policy, ".env", PathOp::Read, None, &home).is_allowed());
        assert!(evaluate_path(&policy, ".env", PathOp::Write, None, &home).is_allowed());
    }

    #[test]
    fn outside_allowed_dirs_requires_approval() {
        let tmp = TempDir::new("approval");
        let home = tmp.0.join("home");
        let desktop = home.join("Desktop");
        let outside = home.join("Documents/notes.txt");
        fs::create_dir_all(&desktop).unwrap();

        let policy = CodingPolicy {
            allowed_directories: vec![desktop.to_string_lossy().to_string()],
            protected_directories: vec![home.join(".ssh").to_string_lossy().to_string()],
            active_workspace: None,
            ..CodingPolicy::default()
        };

        let verdict = evaluate_path(
            &policy,
            &outside.to_string_lossy(),
            PathOp::Read,
            None,
            &home,
        );
        assert!(
            matches!(verdict, PathVerdict::RequiresApproval { .. }),
            "got {verdict:?}"
        );
    }

    #[test]
    fn non_existent_file_inside_workspace_is_allowed() {
        let tmp = TempDir::new("newfile");
        let home = tmp.0.join("home");
        let ws = home.join("Desktop/app");
        fs::create_dir_all(&ws).unwrap();

        let policy = CodingPolicy {
            allowed_directories: vec![],
            protected_directories: vec![home.join(".ssh").to_string_lossy().to_string()],
            active_workspace: Some(ws.to_string_lossy().to_string()),
            ..CodingPolicy::default()
        };

        let verdict = evaluate_path(&policy, "src/new/deep/file.rs", PathOp::Write, None, &home);
        assert!(verdict.is_allowed(), "got {verdict:?}");
    }
}
