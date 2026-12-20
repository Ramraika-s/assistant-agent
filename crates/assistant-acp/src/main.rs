//! `assistant-acp` — Native Rust ACP v1 stdio bridge to the host `assistant-agent` daemon over UDS.
//!
//! Strictly zero stdout pollution: ONLY newline-delimited JSON-RPC 2.0 frames are written to stdout.
//! All diagnostics go exclusively to stderr.

mod acp;
mod daemon_client;

use std::io::{self, BufReader};
use std::path::PathBuf;

use crate::acp::{AcpBridge, OutWriter};
use crate::daemon_client::DaemonClient;

fn resolve_socket_path() -> PathBuf {
    if let Ok(env_path) = std::env::var("ASSISTANT_ACP_SOCK") {
        let trimmed = env_path.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for anc in exe.ancestors() {
            if anc.join("AGENTS.md").is_file() {
                return anc.join("runtime").join("acp").join("assistant-acp.sock");
            }
        }
    }
    PathBuf::from("runtime/acp/assistant-acp.sock")
}

fn main() {
    let sock_path = resolve_socket_path();
    let daemon = DaemonClient::new(sock_path);
    let out = OutWriter::new(Box::new(io::stdout()));
    let bridge = AcpBridge::new(daemon, out);
    let stdin = io::stdin();
    bridge.run_stdio_loop(BufReader::new(stdin.lock()));
}
