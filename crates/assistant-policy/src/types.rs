use std::fs;
use std::path::Path;

use serde::{Deserialize, Serialize};
use thiserror::Error;

pub const DEFAULT_ALLOWED_COMMANDS: &[&str] = &[
    "ls",
    "pwd",
    "cat",
    "head",
    "tail",
    "wc",
    "rg",
    "find",
    "which",
    "git status",
    "git diff",
    "git log",
];

pub const DEFAULT_PROTECTED_DIRECTORIES: &[&str] = &["~/.ssh", "~/.gnupg", "~/.aws", "~/.config"];

fn default_true() -> bool {
    true
}

fn default_zed_window_mode() -> String {
    "sidebar".to_string()
}

fn default_coding_mode() -> String {
    "ask".to_string()
}

fn default_allowed_commands() -> Vec<String> {
    DEFAULT_ALLOWED_COMMANDS
        .iter()
        .map(|s| (*s).to_string())
        .collect()
}

fn default_protected_directories() -> Vec<String> {
    DEFAULT_PROTECTED_DIRECTORIES
        .iter()
        .map(|s| (*s).to_string())
        .collect()
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CodingPolicy {
    #[serde(default)]
    pub allowed_directories: Vec<String>,
    #[serde(
        default = "default_protected_directories",
        alias = "blocked_directories"
    )]
    pub protected_directories: Vec<String>,
    #[serde(default = "default_true")]
    pub block_git_hooks_write: bool,
    #[serde(default = "default_allowed_commands")]
    pub allowed_commands: Vec<String>,
    #[serde(default)]
    pub blocked_commands: Vec<String>,
    #[serde(default = "default_true")]
    pub sandbox_enabled: bool,
    #[serde(default = "default_true")]
    pub sandbox_network_enabled: bool,
    #[serde(default = "default_zed_window_mode")]
    pub zed_window_mode: String,
    #[serde(default = "default_coding_mode")]
    pub default_coding_mode: String,
    #[serde(default)]
    pub active_workspace: Option<String>,
}

impl Default for CodingPolicy {
    fn default() -> Self {
        Self {
            allowed_directories: vec!["~/Desktop".to_string()],
            protected_directories: default_protected_directories(),
            block_git_hooks_write: true,
            allowed_commands: default_allowed_commands(),
            blocked_commands: Vec::new(),
            sandbox_enabled: true,
            sandbox_network_enabled: true,
            zed_window_mode: default_zed_window_mode(),
            default_coding_mode: default_coding_mode(),
            active_workspace: None,
        }
    }
}

impl CodingPolicy {
    pub fn load_from_path(path: &Path) -> Result<Self, PolicyError> {
        let raw = fs::read_to_string(path).map_err(|source| PolicyError::ReadPolicy {
            path: path.display().to_string(),
            source,
        })?;
        serde_json::from_str(&raw).map_err(|source| PolicyError::ParsePolicy {
            path: path.display().to_string(),
            source,
        })
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum PathOp {
    Read,
    Write,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "verdict", rename_all = "snake_case")]
pub enum PathVerdict {
    Allowed,
    RequiresApproval { reason: String },
    Blocked { reason: String },
}

impl PathVerdict {
    pub fn is_allowed(&self) -> bool {
        matches!(self, Self::Allowed)
    }

    pub fn is_blocked(&self) -> bool {
        matches!(self, Self::Blocked { .. })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "decision", rename_all = "snake_case")]
pub enum CommandDecision {
    Allow,
    RequireApproval {
        matched_commands: Vec<String>,
        suggested_pattern: String,
    },
    Block {
        reason: String,
    },
}

impl CommandDecision {
    pub fn is_allow(&self) -> bool {
        matches!(self, Self::Allow)
    }

    pub fn is_block(&self) -> bool {
        matches!(self, Self::Block { .. })
    }
}

#[derive(Debug, Error)]
pub enum PolicyError {
    #[error("failed to read policy file '{path}': {source}")]
    ReadPolicy {
        path: String,
        #[source]
        source: std::io::Error,
    },
    #[error("failed to parse policy JSON '{path}': {source}")]
    ParsePolicy {
        path: String,
        #[source]
        source: serde_json::Error,
    },
}
