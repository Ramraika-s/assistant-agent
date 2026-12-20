//! ACP v1 JSON-RPC 2.0 protocol bridge between Zed (stdio) and the host daemon (UDS).

use std::collections::{HashMap, HashSet};
use std::io::{BufRead, Write};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;

use serde_json::{Value, json};

use crate::daemon_client::{DaemonClient, DaemonError, WsMessage};

const AGENT_NAME: &str = "Assistant Agent";
const AGENT_VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Clone)]
pub struct OutWriter {
    inner: Arc<Mutex<Box<dyn Write + Send>>>,
}

impl OutWriter {
    pub fn new(writer: Box<dyn Write + Send>) -> Self {
        Self {
            inner: Arc::new(Mutex::new(writer)),
        }
    }

    pub fn send_json(&self, value: &Value) {
        let Ok(line) = serde_json::to_string(value) else {
            eprintln!("assistant-acp: failed to serialize outbound JSON-RPC message");
            return;
        };
        if let Ok(mut w) = self.inner.lock() {
            let _ = w.write_all(line.as_bytes());
            let _ = w.write_all(b"\n");
            let _ = w.flush();
        }
    }

    pub fn send_response(&self, id: &Value, result: Value) {
        self.send_json(&json!({
            "jsonrpc": "2.0",
            "id": id,
            "result": result,
        }));
    }

    pub fn send_error(&self, id: &Value, code: i64, message: impl Into<String>) {
        self.send_json(&json!({
            "jsonrpc": "2.0",
            "id": id,
            "error": {
                "code": code,
                "message": message.into(),
            }
        }));
    }

    pub fn send_notification(&self, method: &str, params: Value) {
        self.send_json(&json!({
            "jsonrpc": "2.0",
            "method": method,
            "params": params,
        }));
    }

    pub fn send_request(&self, id: u64, method: &str, params: Value) {
        self.send_json(&json!({
            "jsonrpc": "2.0",
            "id": id,
            "method": method,
            "params": params,
        }));
    }
}

#[derive(Debug, Clone)]
struct SessionState {
    model_profile: String,
    web_llm_override: Option<String>, // e.g. "web_llm", "web_llm:gemini", "web_llm:chatgpt"
    coding_mode: String,              // "plan" | "ask" | "code"
    execution_mode: String,           // "individual" | "orchestrator"
}

impl SessionState {
    fn selected_model_value(&self) -> String {
        self.web_llm_override
            .clone()
            .unwrap_or_else(|| self.model_profile.clone())
    }

    fn daemon_mode(&self) -> &'static str {
        if self.execution_mode == "orchestrator" {
            "orchestrator"
        } else {
            "solo"
        }
    }
}

#[derive(Debug, Clone)]
struct ActivePrompt {
    cancelled: Arc<AtomicBool>,
}

#[derive(Debug, Clone)]
struct PendingPermission {
    approval_id: String,
    session_id: String,
    tool_call_id: String,
    tool_name: String,
    title: String,
}

#[derive(Default)]
struct BridgeState {
    sessions: HashMap<String, SessionState>,
    active_prompts: HashMap<String, ActivePrompt>,
    pending_by_rpc_id: HashMap<u64, PendingPermission>,
    pending_by_approval_id: HashMap<String, u64>,
    seen_approval_ids: HashSet<String>,
    tool_args_by_call_id: HashMap<String, Value>,
    subagent_plans: HashMap<String, Vec<Value>>,
}

#[derive(Clone)]
pub struct AcpBridge {
    daemon: DaemonClient,
    out: OutWriter,
    state: Arc<Mutex<BridgeState>>,
    next_rpc_id: Arc<AtomicU64>,
}

impl AcpBridge {
    pub fn new(daemon: DaemonClient, out: OutWriter) -> Self {
        Self {
            daemon,
            out,
            state: Arc::new(Mutex::new(BridgeState::default())),
            next_rpc_id: Arc::new(AtomicU64::new(1)),
        }
    }

    pub fn run_stdio_loop<R: BufRead>(&self, reader: R) {
        let mut prompt_handles = Vec::new();
        for line_res in reader.lines() {
            let line = match line_res {
                Ok(l) => l,
                Err(err) => {
                    eprintln!("assistant-acp: stdin read error: {err}");
                    break;
                }
            };
            let trimmed = line.trim();
            if trimmed.is_empty() {
                continue;
            }
            let msg: Value = match serde_json::from_str(trimmed) {
                Ok(v) => v,
                Err(err) => {
                    eprintln!("assistant-acp: ignoring invalid JSON-RPC line: {err}");
                    continue;
                }
            };

            if let Some(method) = msg.get("method").and_then(Value::as_str) {
                let id = msg.get("id").cloned();
                let params = msg.get("params").cloned().unwrap_or(Value::Null);
                if let Some(handle) = self.handle_incoming_call(method, id, params) {
                    prompt_handles.push(handle);
                }
            } else if let Some(id) = msg.get("id") {
                self.handle_client_response(id, &msg);
            }
        }

        // Signal any still-running prompts to wind down cleanly on EOF.
        if let Ok(st) = self.state.lock() {
            for prompt in st.active_prompts.values() {
                prompt.cancelled.store(true, Ordering::SeqCst);
            }
        }
        for handle in prompt_handles {
            let _ = handle.join();
        }
    }

    fn handle_incoming_call(
        &self,
        method: &str,
        id: Option<Value>,
        params: Value,
    ) -> Option<thread::JoinHandle<()>> {
        match method {
            "initialize" => {
                if let Some(req_id) = id {
                    self.out.send_response(
                        &req_id,
                        json!({
                            "protocolVersion": 1,
                            "agentInfo": {
                                "name": AGENT_NAME,
                                "title": AGENT_NAME,
                                "version": AGENT_VERSION,
                            },
                            "agentCapabilities": {
                                "loadSession": true,
                                "sessionCapabilities": {
                                    "list": {}
                                },
                                "promptCapabilities": {
                                    "image": false,
                                    "audio": false,
                                    "embeddedContext": true
                                }
                            },
                            "authMethods": []
                        }),
                    );
                }
                None
            }
            "authenticate" => {
                if let Some(req_id) = id {
                    // Authentication is enforced transparently by Linux kernel SO_PEERCRED on UDS.
                    self.out.send_response(&req_id, json!({}));
                }
                None
            }
            "session/new" => {
                if let Some(req_id) = id {
                    match self.handle_session_new(&params) {
                        Ok(res) => self.out.send_response(&req_id, res),
                        Err(err) => self.out.send_error(&req_id, -32000, err),
                    }
                }
                None
            }
            "session/list" => {
                if let Some(req_id) = id {
                    match self.handle_session_list(&params) {
                        Ok(res) => self.out.send_response(&req_id, res),
                        Err(err) => self.out.send_error(&req_id, -32000, err),
                    }
                }
                None
            }
            "session/load" => {
                if let Some(req_id) = id {
                    match self.handle_session_load(&params) {
                        Ok(res) => self.out.send_response(&req_id, res),
                        Err(err) => self.out.send_error(&req_id, -32000, err),
                    }
                }
                None
            }
            "session/set_config_option" => {
                if let Some(req_id) = id {
                    match self.handle_set_config_option(&params) {
                        Ok(res) => self.out.send_response(&req_id, res),
                        Err(err) => self.out.send_error(&req_id, -32000, err),
                    }
                }
                None
            }
            "session/set_mode" => {
                if let Some(req_id) = id {
                    match self.handle_set_mode(&params) {
                        Ok(res) => self.out.send_response(&req_id, res),
                        Err(err) => self.out.send_error(&req_id, -32000, err),
                    }
                }
                None
            }
            "session/prompt" => {
                let req_id = id?;
                let bridge = self.clone();
                Some(thread::spawn(move || {
                    bridge.run_session_prompt(&req_id, &params);
                }))
            }
            "session/cancel" => {
                self.handle_session_cancel(&params);
                if let Some(req_id) = id {
                    self.out.send_response(&req_id, json!({}));
                }
                None
            }
            _ => {
                if let Some(req_id) = id {
                    self.out
                        .send_error(&req_id, -32601, format!("Method not found: {method}"));
                }
                None
            }
        }
    }

    fn handle_session_new(&self, params: &Value) -> Result<Value, String> {
        let cwd = params
            .get("cwd")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| {
                std::env::current_dir()
                    .unwrap_or_else(|_| PathBuf::from("."))
                    .to_string_lossy()
                    .into_owned()
            });

        let models = self.fetch_models().unwrap_or_default();
        let default_model = pick_default_model(&models);
        let default_coding_mode = self.fetch_default_coding_mode();
        let default_execution_mode = self.fetch_default_execution_mode();
        let daemon_mode = if default_execution_mode == "orchestrator" {
            "orchestrator"
        } else {
            "solo"
        };

        let title = session_title_from_cwd(&cwd);
        let payload = json!({
            "title": title,
            "model_profile": default_model,
            "mode": daemon_mode,
            "execution_mode": default_execution_mode,
            "coding_mode": default_coding_mode,
            "client_source": "zed",
            "cwd": cwd,
        });
        let created = self
            .daemon
            .post_json("/sessions", &payload)
            .map_err(|e| format!("Failed to create daemon session: {e}"))?;

        let session_id = created
            .get("id")
            .and_then(Value::as_str)
            .ok_or_else(|| "Daemon returned session without id".to_owned())?
            .to_owned();
        let model_profile = created
            .get("model_profile")
            .and_then(Value::as_str)
            .unwrap_or(&default_model)
            .to_owned();
        let coding_mode = created
            .get("coding_mode")
            .and_then(Value::as_str)
            .unwrap_or(&default_coding_mode)
            .to_owned();
        let execution_mode = if created.get("mode").and_then(Value::as_str) == Some("orchestrator")
        {
            "orchestrator".to_owned()
        } else {
            "individual".to_owned()
        };

        let sess = SessionState {
            model_profile,
            web_llm_override: None,
            coding_mode,
            execution_mode,
        };
        let config_options = self.build_config_options(&sess, &models);
        let modes_obj = build_legacy_modes(&sess.coding_mode);

        if let Ok(mut st) = self.state.lock() {
            st.sessions.insert(session_id.clone(), sess);
        }

        Ok(json!({
            "sessionId": session_id,
            "configOptions": config_options,
            "modes": modes_obj,
        }))
    }

    fn handle_session_list(&self, params: &Value) -> Result<Value, String> {
        let sessions = self
            .daemon
            .get_json("/sessions?limit=100")
            .map_err(|e| format!("Failed to list sessions: {e}"))?;
        let fallback_cwd = params
            .get("cwd")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| self.fetch_active_workspace());

        let arr = sessions
            .as_array()
            .ok_or_else(|| "Daemon /sessions did not return an array".to_owned())?;

        let items: Vec<Value> = arr
            .iter()
            .filter_map(|s| {
                let sid = s.get("id").and_then(Value::as_str)?;
                let title = s.get("title").and_then(Value::as_str);
                let updated_at = s.get("updated_at").and_then(Value::as_str);
                let mut obj = json!({
                    "sessionId": sid,
                    "cwd": fallback_cwd,
                });
                if let Some(t) = title {
                    obj["title"] = json!(t);
                }
                if let Some(u) = updated_at {
                    obj["updatedAt"] = json!(u);
                }
                Some(obj)
            })
            .collect();

        Ok(json!({
            "sessions": items,
        }))
    }

    fn handle_session_load(&self, params: &Value) -> Result<Value, String> {
        let session_id = params
            .get("sessionId")
            .and_then(Value::as_str)
            .ok_or_else(|| "session/load requires sessionId".to_owned())?;
        let _cwd = params
            .get("cwd")
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| self.fetch_active_workspace());

        let detail = self
            .daemon
            .get_json(&format!("/sessions/{session_id}"))
            .map_err(|e| format!("Failed to load session {session_id}: {e}"))?;
        let messages = self
            .daemon
            .get_json(&format!("/sessions/{session_id}/messages"))
            .unwrap_or_else(|_| json!([]));

        if let Some(arr) = messages.as_array() {
            for msg in arr {
                let role = msg.get("role").and_then(Value::as_str).unwrap_or("");
                let content = msg.get("content").and_then(Value::as_str).unwrap_or("");
                if content.is_empty() {
                    continue;
                }
                let update_kind = match role {
                    "user" => "user_message_chunk",
                    "assistant" => "agent_message_chunk",
                    _ => continue,
                };
                self.emit_session_update(
                    session_id,
                    json!({
                        "sessionUpdate": update_kind,
                        "content": {
                            "type": "text",
                            "text": content,
                        }
                    }),
                );
            }
        }

        let models = self.fetch_models().unwrap_or_default();
        let model_profile = detail
            .get("model_profile")
            .and_then(Value::as_str)
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| pick_default_model(&models));
        let coding_mode = detail
            .get("coding_mode")
            .and_then(Value::as_str)
            .unwrap_or("ask")
            .to_owned();
        let execution_mode = if detail.get("mode").and_then(Value::as_str) == Some("orchestrator") {
            "orchestrator".to_owned()
        } else {
            "individual".to_owned()
        };

        let sess = SessionState {
            model_profile,
            web_llm_override: None,
            coding_mode,
            execution_mode,
        };
        let config_options = self.build_config_options(&sess, &models);
        let modes_obj = build_legacy_modes(&sess.coding_mode);

        if let Ok(mut st) = self.state.lock() {
            st.sessions.insert(session_id.to_owned(), sess);
        }

        Ok(json!({
            "configOptions": config_options,
            "modes": modes_obj,
        }))
    }

    fn handle_set_config_option(&self, params: &Value) -> Result<Value, String> {
        let session_id = params
            .get("sessionId")
            .and_then(Value::as_str)
            .ok_or_else(|| "session/set_config_option requires sessionId".to_owned())?;
        let config_id = params
            .get("configId")
            .and_then(Value::as_str)
            .ok_or_else(|| "session/set_config_option requires configId".to_owned())?;
        let value = params
            .get("value")
            .and_then(Value::as_str)
            .ok_or_else(|| "session/set_config_option requires string value".to_owned())?;

        let mut sess = self.get_or_load_session_state(session_id)?;
        let mut patch = serde_json::Map::new();

        match config_id {
            "model" => {
                if let Some(web_llm_conn) = normalize_web_llm_value(value) {
                    sess.web_llm_override = Some(web_llm_conn);
                } else {
                    sess.web_llm_override = None;
                    sess.model_profile = value.to_owned();
                    patch.insert("model_profile".to_owned(), json!(value));
                }
            }
            "mode" => {
                if !matches!(value, "plan" | "ask" | "code") {
                    return Err(format!("Unsupported coding mode: {value}"));
                }
                sess.coding_mode = value.to_owned();
                patch.insert("coding_mode".to_owned(), json!(value));
            }
            "execution_mode" => {
                let daemon_mode = match value {
                    "individual" | "solo" => {
                        sess.execution_mode = "individual".to_owned();
                        "solo"
                    }
                    "orchestrator" => {
                        sess.execution_mode = "orchestrator".to_owned();
                        "orchestrator"
                    }
                    _ => return Err(format!("Unsupported execution_mode: {value}")),
                };
                patch.insert("mode".to_owned(), json!(daemon_mode));
                patch.insert("execution_mode".to_owned(), json!(sess.execution_mode));
            }
            other => {
                return Err(format!("Unsupported config option: {other}"));
            }
        }

        if !patch.is_empty() {
            self.daemon
                .patch_json(&format!("/sessions/{session_id}"), &Value::Object(patch))
                .map_err(|e| format!("Failed to update session config: {e}"))?;
        }

        let models = self.fetch_models().unwrap_or_default();
        let config_options = self.build_config_options(&sess, &models);
        if let Ok(mut st) = self.state.lock() {
            st.sessions.insert(session_id.to_owned(), sess);
        }

        Ok(json!({
            "configOptions": config_options,
        }))
    }

    fn handle_set_mode(&self, params: &Value) -> Result<Value, String> {
        let session_id = params
            .get("sessionId")
            .and_then(Value::as_str)
            .ok_or_else(|| "session/set_mode requires sessionId".to_owned())?;
        let mode_id = params
            .get("modeId")
            .and_then(Value::as_str)
            .ok_or_else(|| "session/set_mode requires modeId".to_owned())?;
        let res = self.handle_set_config_option(&json!({
            "sessionId": session_id,
            "configId": "mode",
            "value": mode_id,
        }))?;
        if let Some(opts) = res.get("configOptions").cloned() {
            self.emit_session_update(
                session_id,
                json!({
                    "sessionUpdate": "config_option_update",
                    "configOptions": opts,
                }),
            );
        }
        Ok(json!({}))
    }

    fn handle_session_cancel(&self, params: &Value) {
        let Some(session_id) = params.get("sessionId").and_then(Value::as_str) else {
            return;
        };
        if let Ok(st) = self.state.lock()
            && let Some(active) = st.active_prompts.get(session_id)
        {
            active.cancelled.store(true, Ordering::SeqCst);
        }
        if let Err(err) = self
            .daemon
            .post_json(&format!("/sessions/{session_id}/stop"), &json!({}))
        {
            eprintln!("assistant-acp: stop request failed for {session_id}: {err}");
        }
    }

    fn handle_client_response(&self, id: &Value, msg: &Value) {
        let Some(rpc_id) = id.as_u64() else {
            return;
        };
        let pending = if let Ok(mut st) = self.state.lock() {
            let entry = st.pending_by_rpc_id.remove(&rpc_id);
            if let Some(ref p) = entry {
                st.pending_by_approval_id.remove(&p.approval_id);
            }
            entry
        } else {
            None
        };
        let Some(pending) = pending else {
            // Already resolved externally by the Web UI or cancelled — ignore safely.
            return;
        };

        let (decision, diag) = parse_permission_decision_detailed(msg);
        if let Some(reason) = diag {
            eprintln!(
                "assistant-acp: permission response fallback to deny_once for approval {} (session {}, tool_call_id {}): {reason}",
                pending.approval_id, pending.session_id, pending.tool_call_id
            );
        }
        let payload = json!({
            "decision": decision,
            "approved_by": "zed",
        });
        match self.daemon.post_json(
            &format!("/approvals/{}/resolve", pending.approval_id),
            &payload,
        ) {
            Ok(_) => {}
            Err(DaemonError::Http { status: 409, .. }) => {
                // Already resolved by Web UI right before Zed response arrived.
            }
            Err(err) => {
                eprintln!(
                    "assistant-acp: failed to resolve approval {} for session {}: {err}",
                    pending.approval_id, pending.session_id
                );
            }
        }
    }

    fn run_session_prompt(&self, req_id: &Value, params: &Value) {
        let Some(session_id) = params.get("sessionId").and_then(Value::as_str) else {
            self.out
                .send_error(req_id, -32602, "session/prompt requires sessionId");
            return;
        };
        let prompt_text = extract_prompt_text(params.get("prompt"));
        if prompt_text.trim().is_empty() {
            self.out.send_error(
                req_id,
                -32602,
                "session/prompt requires non-empty text prompt",
            );
            return;
        }

        let sess = match self.get_or_load_session_state(session_id) {
            Ok(s) => s,
            Err(err) => {
                self.out.send_error(req_id, -32000, err);
                return;
            }
        };

        let cancelled = Arc::new(AtomicBool::new(false));
        if let Ok(mut st) = self.state.lock() {
            st.active_prompts.insert(
                session_id.to_owned(),
                ActivePrompt {
                    cancelled: cancelled.clone(),
                },
            );
        }

        let mut ws = match self
            .daemon
            .connect_ws(&format!("/ws/sessions/{session_id}"))
        {
            Ok(ws) => ws,
            Err(err) => {
                self.clear_active_prompt(session_id);
                self.out.send_error(
                    req_id,
                    -32000,
                    format!("Failed to connect to daemon session stream: {err}"),
                );
                return;
            }
        };

        let mut connectors: Vec<String> = Vec::new();
        if let Some(ref web_llm) = sess.web_llm_override {
            connectors.push(web_llm.clone());
        }
        let chat_msg = json!({
            "type": "chat",
            "content": prompt_text,
            "model_profile": sess.model_profile,
            "mode": sess.daemon_mode(),
            "connectors": connectors,
        });
        if let Err(err) = ws.send_json(&chat_msg) {
            self.clear_active_prompt(session_id);
            self.out
                .send_error(req_id, -32000, format!("Failed to send prompt: {err}"));
            return;
        }

        let mut streamed_any_content = false;
        let mut stop_reason = "end_turn";
        let mut sent_stop = false;

        loop {
            if cancelled.load(Ordering::SeqCst) && !sent_stop {
                let _ = ws.send_json(&json!({ "type": "stop" }));
                sent_stop = true;
            }

            let raw = match ws.read_message() {
                Ok(WsMessage::Text(t)) => t,
                Ok(WsMessage::Timeout) => continue,
                Ok(WsMessage::Closed) => {
                    if cancelled.load(Ordering::SeqCst) {
                        stop_reason = "cancelled";
                    }
                    break;
                }
                Err(err) => {
                    eprintln!("assistant-acp: WS read error for {session_id}: {err}");
                    if cancelled.load(Ordering::SeqCst) {
                        stop_reason = "cancelled";
                    }
                    break;
                }
            };

            let ev: Value = match serde_json::from_str(&raw) {
                Ok(v) => v,
                Err(_) => continue,
            };
            let ev_type = ev.get("type").and_then(Value::as_str).unwrap_or("");
            match ev_type {
                "content_chunk" => {
                    if let Some(text) = ev.get("text").and_then(Value::as_str)
                        && !text.is_empty()
                    {
                        streamed_any_content = true;
                        self.emit_session_update(
                            session_id,
                            json!({
                                "sessionUpdate": "agent_message_chunk",
                                "content": {
                                    "type": "text",
                                    "text": text,
                                }
                            }),
                        );
                    }
                }
                "reasoning_chunk" => {
                    if let Some(text) = ev.get("text").and_then(Value::as_str)
                        && !text.is_empty()
                    {
                        self.emit_session_update(
                            session_id,
                            json!({
                                "sessionUpdate": "agent_thought_chunk",
                                "content": {
                                    "type": "text",
                                    "text": text,
                                }
                            }),
                        );
                    }
                }
                "tool_call_started" => {
                    let call_id = ev
                        .get("call_id")
                        .and_then(Value::as_str)
                        .unwrap_or("tool-call");
                    let tool_name = ev
                        .get("tool_name")
                        .and_then(Value::as_str)
                        .unwrap_or("tool");
                    let args = ev.get("arguments").cloned().unwrap_or(Value::Null);
                    if is_non_empty_object(&args)
                        && let Ok(mut st) = self.state.lock()
                    {
                        st.tool_args_by_call_id
                            .insert(call_id.to_owned(), args.clone());
                    }
                    let title = format_tool_title(tool_name, &args, None);
                    let locations = extract_locations(&args);
                    let content_blocks = format_command_content(tool_name, &args, None);
                    let mut update = json!({
                        "sessionUpdate": "tool_call",
                        "toolCallId": call_id,
                        "title": title,
                        "kind": infer_tool_kind(tool_name),
                        "status": "in_progress",
                        "rawInput": args,
                    });
                    if !locations.is_empty() {
                        update["locations"] = Value::Array(locations);
                    }
                    if !content_blocks.is_empty() {
                        update["content"] = Value::Array(content_blocks);
                    }
                    self.emit_session_update(session_id, update);
                }
                "tool_call_finished" => {
                    let call_id = ev
                        .get("call_id")
                        .and_then(Value::as_str)
                        .unwrap_or("tool-call");
                    let tool_name = ev
                        .get("tool_name")
                        .and_then(Value::as_str)
                        .unwrap_or("tool");
                    let raw_args = ev.get("arguments").cloned().unwrap_or(Value::Null);
                    let args = if is_non_empty_object(&raw_args) {
                        if let Ok(mut st) = self.state.lock() {
                            st.tool_args_by_call_id
                                .insert(call_id.to_owned(), raw_args.clone());
                        }
                        raw_args
                    } else if let Ok(st) = self.state.lock()
                        && let Some(cached) = st.tool_args_by_call_id.get(call_id)
                    {
                        cached.clone()
                    } else {
                        raw_args
                    };
                    let raw_output = parse_raw_output(ev.get("output"));
                    let base_status = map_tool_status(ev.get("status").and_then(Value::as_str));
                    let status = resolve_raw_output_status(base_status, &raw_output);
                    if status != "pending"
                        && status != "in_progress"
                        && let Ok(mut st) = self.state.lock()
                    {
                        st.tool_args_by_call_id.remove(call_id);
                    }
                    let title = format_tool_title(tool_name, &args, None);
                    let locations = extract_locations(&args);
                    let mut content_blocks: Vec<Value> = Vec::new();
                    if let Some(diff_block) = extract_diff_content(tool_name, &args, &raw_output) {
                        content_blocks.push(diff_block);
                    } else {
                        content_blocks.extend(format_command_content(tool_name, &args, None));
                    }
                    let mut update = json!({
                        "sessionUpdate": "tool_call_update",
                        "toolCallId": call_id,
                        "title": title,
                        "status": status,
                        "rawInput": args,
                        "rawOutput": raw_output,
                    });
                    if !locations.is_empty() {
                        update["locations"] = Value::Array(locations);
                    }
                    if !content_blocks.is_empty() {
                        update["content"] = Value::Array(content_blocks);
                    }
                    self.emit_session_update(session_id, update);
                }
                "subagent_batch_started" => {
                    let entries: Vec<Value> = ev
                        .get("tasks")
                        .and_then(Value::as_array)
                        .map(|tasks| {
                            tasks
                                .iter()
                                .map(|t| {
                                    let role =
                                        t.get("role").and_then(Value::as_str).unwrap_or("Subagent");
                                    let goal = t.get("goal").and_then(Value::as_str).unwrap_or("");
                                    let content = if goal.is_empty() {
                                        role.to_owned()
                                    } else {
                                        format!("{role}: {goal}")
                                    };
                                    json!({
                                        "content": content,
                                        "priority": "medium",
                                        "status": "in_progress",
                                    })
                                })
                                .collect()
                        })
                        .unwrap_or_default();
                    if !entries.is_empty() {
                        if let Ok(mut st) = self.state.lock() {
                            st.subagent_plans
                                .insert(session_id.to_owned(), entries.clone());
                        }
                        self.emit_session_update(
                            session_id,
                            json!({
                                "sessionUpdate": "plan",
                                "entries": entries,
                            }),
                        );
                    }
                }
                "subagent_status" => {
                    let slot = ev.get("slot_index").and_then(Value::as_u64).unwrap_or(0) as usize;
                    let status = match ev.get("status").and_then(Value::as_str).unwrap_or("") {
                        "completed" => "completed",
                        "queued" => "pending",
                        _ => "in_progress",
                    };
                    let role = ev.get("role").and_then(Value::as_str).unwrap_or("Subagent");
                    let updated_entries = if let Ok(mut st) = self.state.lock() {
                        let plan = st.subagent_plans.entry(session_id.to_owned()).or_default();
                        if slot >= plan.len() {
                            plan.resize_with(slot + 1, || {
                                json!({
                                    "content": role,
                                    "priority": "medium",
                                    "status": "pending",
                                })
                            });
                        }
                        if let Some(obj) = plan[slot].as_object_mut() {
                            obj.insert("status".to_owned(), json!(status));
                        }
                        Some(plan.clone())
                    } else {
                        None
                    };
                    if let Some(entries) = updated_entries {
                        self.emit_session_update(
                            session_id,
                            json!({
                                "sessionUpdate": "plan",
                                "entries": entries,
                            }),
                        );
                    }
                }
                "subagent_batch_completed" => {
                    let completed_entries = if let Ok(mut st) = self.state.lock() {
                        st.subagent_plans.remove(session_id).map(|mut plan| {
                            for entry in &mut plan {
                                if let Some(obj) = entry.as_object_mut() {
                                    obj.insert("status".to_owned(), json!("completed"));
                                }
                            }
                            plan
                        })
                    } else {
                        None
                    };
                    if let Some(entries) = completed_entries {
                        self.emit_session_update(
                            session_id,
                            json!({
                                "sessionUpdate": "plan",
                                "entries": entries,
                            }),
                        );
                    }
                }
                "approval_required" => {
                    self.emit_permission_request(session_id, &ev);
                }
                "approval_resolved" => {
                    let approval_id = ev
                        .get("approval_id")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_owned();
                    let pending_entry = if let Ok(mut st) = self.state.lock() {
                        st.pending_by_approval_id
                            .remove(&approval_id)
                            .and_then(|rpc_id| st.pending_by_rpc_id.remove(&rpc_id))
                    } else {
                        None
                    };
                    if let Some(pending) = pending_entry {
                        let tool_name = ev
                            .get("tool_name")
                            .and_then(Value::as_str)
                            .filter(|s| !s.is_empty())
                            .unwrap_or(&pending.tool_name);
                        let decision = ev
                            .get("decision")
                            .or_else(|| ev.get("status"))
                            .and_then(Value::as_str)
                            .unwrap_or("resolved");
                        let raw_args = ev.get("arguments").cloned().unwrap_or(Value::Null);
                        let title = if is_non_empty_object(&raw_args) {
                            format_tool_title(tool_name, &raw_args, None)
                        } else if !pending.title.is_empty() {
                            pending.title.clone()
                        } else {
                            tool_name.to_owned()
                        };
                        let is_denied = decision.contains("deny")
                            || decision == "block"
                            || decision == "denied";
                        let is_failed = is_denied
                            || ev.get("ok") == Some(&Value::Bool(false))
                            || ev
                                .get("exit_code")
                                .and_then(Value::as_i64)
                                .is_some_and(|c| c != 0);
                        let status = if is_failed {
                            "failed"
                        } else if ev.get("ok") == Some(&Value::Bool(true)) {
                            "completed"
                        } else {
                            "in_progress"
                        };
                        let mut update = json!({
                            "sessionUpdate": "tool_call_update",
                            "toolCallId": pending.tool_call_id,
                            "title": title,
                            "status": status,
                        });
                        if is_non_empty_object(&raw_args) {
                            update["rawInput"] = raw_args;
                        }
                        self.emit_session_update(session_id, update);
                    }
                }
                "session_updated" => {
                    if let Some(updated_sess) = ev.get("session")
                        && updated_sess.get("id").and_then(Value::as_str) == Some(session_id)
                    {
                        self.sync_external_session_update(session_id, updated_sess);
                    }
                }
                "assistant_message" => {
                    if !streamed_any_content
                        && let Some(content) = ev.get("content").and_then(Value::as_str)
                        && !content.is_empty()
                    {
                        self.emit_session_update(
                            session_id,
                            json!({
                                "sessionUpdate": "agent_message_chunk",
                                "content": {
                                    "type": "text",
                                    "text": content,
                                }
                            }),
                        );
                    }
                    stop_reason = if cancelled.load(Ordering::SeqCst) {
                        "cancelled"
                    } else {
                        "end_turn"
                    };
                    break;
                }
                "run_stopped" => {
                    stop_reason = "cancelled";
                    break;
                }
                "error" => {
                    let detail = ev
                        .get("detail")
                        .and_then(Value::as_str)
                        .unwrap_or("Daemon error during turn");
                    self.emit_session_update(
                        session_id,
                        json!({
                            "sessionUpdate": "agent_message_chunk",
                            "content": {
                                "type": "text",
                                "text": format!("\n\n[Error: {detail}]"),
                            }
                        }),
                    );
                    stop_reason = "end_turn";
                    break;
                }
                _ => {}
            }
        }

        ws.send_close();
        self.clear_active_prompt(session_id);
        self.out.send_response(
            req_id,
            json!({
                "stopReason": stop_reason,
            }),
        );
    }

    fn emit_permission_request(&self, session_id: &str, ev: &Value) {
        let Some(approval_id) = ev.get("approval_id").and_then(Value::as_str) else {
            return;
        };
        let rpc_id = self.next_rpc_id.fetch_add(1, Ordering::Relaxed);
        let tool_name = ev
            .get("tool_name")
            .and_then(Value::as_str)
            .unwrap_or("tool_call");
        let preview_obj = ev.get("payload_preview").filter(|v| v.is_object());
        let parsed_dry_run = ev
            .get("dry_run_preview")
            .and_then(Value::as_str)
            .and_then(|s| serde_json::from_str::<Value>(s).ok());
        let effective_preview = preview_obj.or(parsed_dry_run.as_ref());

        let tool_call_id = ev
            .get("call_id")
            .or_else(|| effective_preview.and_then(|p| p.get("call_id")))
            .and_then(Value::as_str)
            .filter(|s| !s.trim().is_empty())
            .map(ToOwned::to_owned)
            .unwrap_or_else(|| format!("approval:{approval_id}"));

        let raw_args = ev.get("arguments").cloned().unwrap_or(Value::Null);
        let args = if is_non_empty_object(&raw_args) {
            raw_args
        } else if let Ok(st) = self.state.lock()
            && let Some(cached) = st.tool_args_by_call_id.get(&tool_call_id)
        {
            cached.clone()
        } else {
            extract_clean_input_from_preview(effective_preview)
        };

        let title = format_tool_title(tool_name, &args, effective_preview);
        let content_blocks = format_command_content(tool_name, &args, effective_preview);
        let locations = extract_locations(&args);

        if let Ok(mut st) = self.state.lock() {
            if !st.seen_approval_ids.insert(approval_id.to_owned()) {
                return;
            }
            if is_non_empty_object(&args) {
                st.tool_args_by_call_id
                    .insert(tool_call_id.clone(), args.clone());
            }
            st.pending_by_rpc_id.insert(
                rpc_id,
                PendingPermission {
                    approval_id: approval_id.to_owned(),
                    session_id: session_id.to_owned(),
                    tool_call_id: tool_call_id.clone(),
                    tool_name: tool_name.to_owned(),
                    title: title.clone(),
                },
            );
            st.pending_by_approval_id
                .insert(approval_id.to_owned(), rpc_id);
        }

        let mut tool_call_obj = json!({
            "toolCallId": tool_call_id,
            "title": title,
            "kind": infer_tool_kind(tool_name),
            "status": "pending",
        });
        if is_non_empty_object(&args) {
            tool_call_obj["rawInput"] = args;
        }
        if !locations.is_empty() {
            tool_call_obj["locations"] = Value::Array(locations);
        }
        if !content_blocks.is_empty() {
            tool_call_obj["content"] = Value::Array(content_blocks);
        }

        self.out.send_request(
            rpc_id,
            "session/request_permission",
            json!({
                "sessionId": session_id,
                "toolCall": tool_call_obj,
                "options": [
                    {
                        "optionId": "allow_once",
                        "name": "Allow Once",
                        "kind": "allow_once"
                    },
                    {
                        "optionId": "always_allow",
                        "name": "Always Allow",
                        "kind": "allow_always"
                    },
                    {
                        "optionId": "deny_once",
                        "name": "Deny Once",
                        "kind": "reject_once"
                    },
                    {
                        "optionId": "block",
                        "name": "Block",
                        "kind": "reject_always"
                    }
                ]
            }),
        );
    }

    fn sync_external_session_update(&self, session_id: &str, updated: &Value) {
        let models = self.fetch_models().unwrap_or_default();
        let next_opts = if let Ok(mut st) = self.state.lock() {
            if let Some(sess) = st.sessions.get_mut(session_id) {
                if let Some(mp) = updated.get("model_profile").and_then(Value::as_str) {
                    sess.model_profile = mp.to_owned();
                    sess.web_llm_override = None;
                }
                if let Some(cm) = updated.get("coding_mode").and_then(Value::as_str) {
                    sess.coding_mode = cm.to_owned();
                }
                if let Some(mode) = updated.get("mode").and_then(Value::as_str) {
                    sess.execution_mode = if mode == "orchestrator" {
                        "orchestrator".to_owned()
                    } else {
                        "individual".to_owned()
                    };
                }
                Some(self.build_config_options(sess, &models))
            } else {
                None
            }
        } else {
            None
        };
        if let Some(opts) = next_opts {
            self.emit_session_update(
                session_id,
                json!({
                    "sessionUpdate": "config_option_update",
                    "configOptions": opts,
                }),
            );
        }
    }

    fn emit_session_update(&self, session_id: &str, update: Value) {
        self.out.send_notification(
            "session/update",
            json!({
                "sessionId": session_id,
                "update": update,
            }),
        );
    }

    fn clear_active_prompt(&self, session_id: &str) {
        if let Ok(mut st) = self.state.lock() {
            st.active_prompts.remove(session_id);
        }
    }

    fn get_or_load_session_state(&self, session_id: &str) -> Result<SessionState, String> {
        if let Ok(st) = self.state.lock()
            && let Some(sess) = st.sessions.get(session_id)
        {
            return Ok(sess.clone());
        }
        let detail = self
            .daemon
            .get_json(&format!("/sessions/{session_id}"))
            .map_err(|e| format!("Failed to fetch session {session_id}: {e}"))?;
        let sess = SessionState {
            model_profile: detail
                .get("model_profile")
                .and_then(Value::as_str)
                .unwrap_or("primary")
                .to_owned(),
            web_llm_override: None,
            coding_mode: detail
                .get("coding_mode")
                .and_then(Value::as_str)
                .unwrap_or("ask")
                .to_owned(),
            execution_mode: if detail.get("mode").and_then(Value::as_str) == Some("orchestrator") {
                "orchestrator".to_owned()
            } else {
                "individual".to_owned()
            },
        };
        if let Ok(mut st) = self.state.lock() {
            st.sessions.insert(session_id.to_owned(), sess.clone());
        }
        Ok(sess)
    }

    fn fetch_models(&self) -> Result<Vec<Value>, DaemonError> {
        let val = self.daemon.get_json("/models")?;
        Ok(val.as_array().cloned().unwrap_or_default())
    }

    fn fetch_default_coding_mode(&self) -> String {
        self.daemon
            .get_json("/coding/policy")
            .ok()
            .and_then(|v| {
                v.get("default_coding_mode")
                    .and_then(Value::as_str)
                    .map(ToOwned::to_owned)
            })
            .filter(|m| matches!(m.as_str(), "plan" | "ask" | "code"))
            .unwrap_or_else(|| "ask".to_owned())
    }

    fn fetch_default_execution_mode(&self) -> String {
        self.daemon
            .get_json("/orchestrator/settings")
            .ok()
            .and_then(|v| {
                v.get("default_execution_mode")
                    .and_then(Value::as_str)
                    .map(ToOwned::to_owned)
            })
            .filter(|m| matches!(m.as_str(), "individual" | "orchestrator"))
            .unwrap_or_else(|| "individual".to_owned())
    }

    fn fetch_active_workspace(&self) -> String {
        self.daemon
            .get_json("/coding/policy")
            .ok()
            .and_then(|v| {
                v.get("active_workspace")
                    .and_then(Value::as_str)
                    .map(ToOwned::to_owned)
            })
            .filter(|s| !s.trim().is_empty())
            .unwrap_or_else(|| {
                std::env::current_dir()
                    .unwrap_or_else(|_| PathBuf::from("."))
                    .to_string_lossy()
                    .into_owned()
            })
    }

    fn fetch_web_llm_options(&self) -> Vec<Value> {
        let mut opts = vec![json!({
            "value": "@web_llm",
            "name": "@web_llm (Auto Browser LLM)",
        })];
        if let Ok(status) = self.daemon.get_json("/web-llm/status")
            && let Some(providers) = status.get("providers").and_then(Value::as_object)
        {
            for site in ["gemini", "chatgpt"] {
                if providers
                    .get(site)
                    .and_then(|p| p.get("enabled"))
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
                {
                    let label = if site == "gemini" {
                        "@web_llm:gemini (Gemini Web)"
                    } else {
                        "@web_llm:chatgpt (ChatGPT Web)"
                    };
                    opts.push(json!({
                        "value": format!("@web_llm:{site}"),
                        "name": label,
                    }));
                }
            }
        }
        opts
    }

    fn build_config_options(&self, sess: &SessionState, models: &[Value]) -> Vec<Value> {
        let mut local_opts: Vec<Value> = Vec::new();
        let mut cloud_opts: Vec<Value> = Vec::new();

        for m in models {
            if m.get("hidden_in_selector")
                .and_then(Value::as_bool)
                .unwrap_or(false)
            {
                continue;
            }
            let Some(name) = m.get("name").and_then(Value::as_str) else {
                continue;
            };
            let label = m
                .get("short_label")
                .or_else(|| m.get("display_name"))
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .unwrap_or(name);
            let is_cloud = m.get("is_cloud").and_then(Value::as_bool).unwrap_or(false);
            let opt = json!({
                "value": name,
                "name": label,
            });
            if is_cloud {
                cloud_opts.push(opt);
            } else {
                local_opts.push(opt);
            }
        }

        let web_llm_opts = self.fetch_web_llm_options();
        let mut model_groups: Vec<Value> = Vec::new();
        if !local_opts.is_empty() {
            model_groups.push(json!({
                "group": "local",
                "name": "Local Models",
                "options": local_opts,
            }));
        }
        if !cloud_opts.is_empty() {
            model_groups.push(json!({
                "group": "cloud",
                "name": "Cloud API Models",
                "options": cloud_opts,
            }));
        }
        model_groups.push(json!({
            "group": "web_llm",
            "name": "Browser Web LLM",
            "options": web_llm_opts,
        }));

        vec![
            json!({
                "id": "model",
                "name": "Model",
                "category": "model",
                "type": "select",
                "currentValue": sess.selected_model_value(),
                "options": model_groups,
            }),
            json!({
                "id": "mode",
                "name": "Mode",
                "category": "mode",
                "type": "select",
                "currentValue": sess.coding_mode,
                "options": [
                    { "value": "plan", "name": "Plan", "description": "Read-only planning and analysis" },
                    { "value": "ask", "name": "Ask", "description": "Ask for approval before edits and unknown commands" },
                    { "value": "code", "name": "Code", "description": "Full coding edits inside allowed workspaces" }
                ]
            }),
            json!({
                "id": "execution_mode",
                "name": "Execution Mode",
                "type": "select",
                "currentValue": sess.execution_mode,
                "options": [
                    { "value": "individual", "name": "Individual", "description": "Single main agent" },
                    { "value": "orchestrator", "name": "Orchestrator", "description": "Delegate subtasks using the Web UI subagent pool" }
                ]
            }),
        ]
    }
}

fn build_legacy_modes(current: &str) -> Value {
    json!({
        "currentModeId": current,
        "availableModes": [
            { "id": "plan", "name": "Plan", "description": "Read-only planning and analysis" },
            { "id": "ask", "name": "Ask", "description": "Ask for approval before edits and unknown commands" },
            { "id": "code", "name": "Code", "description": "Full coding edits inside allowed workspaces" }
        ]
    })
}

fn pick_default_model(models: &[Value]) -> String {
    for m in models {
        if !m
            .get("hidden_in_selector")
            .and_then(Value::as_bool)
            .unwrap_or(false)
            && !m.get("is_cloud").and_then(Value::as_bool).unwrap_or(false)
            && let Some(name) = m.get("name").and_then(Value::as_str)
        {
            return name.to_owned();
        }
    }
    models
        .first()
        .and_then(|m| m.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("primary")
        .to_owned()
}

fn normalize_web_llm_value(value: &str) -> Option<String> {
    let trimmed = value.trim().trim_start_matches('@');
    match trimmed {
        "web_llm" => Some("web_llm".to_owned()),
        "web_llm:gemini" => Some("web_llm:gemini".to_owned()),
        "web_llm:chatgpt" => Some("web_llm:chatgpt".to_owned()),
        _ => None,
    }
}

fn session_title_from_cwd(cwd: &str) -> String {
    let name = PathBuf::from(cwd)
        .file_name()
        .map(|s| s.to_string_lossy().into_owned())
        .filter(|s| !s.is_empty());
    match name {
        Some(n) => format!("Zed: {n}"),
        None => "Zed Session".to_owned(),
    }
}

fn extract_prompt_text(prompt: Option<&Value>) -> String {
    let Some(blocks) = prompt.and_then(Value::as_array) else {
        return String::new();
    };
    let mut parts = Vec::new();
    for block in blocks {
        match block.get("type").and_then(Value::as_str) {
            Some("text") => {
                if let Some(text) = block.get("text").and_then(Value::as_str) {
                    parts.push(text.to_owned());
                }
            }
            Some("resource") => {
                if let Some(text) = block
                    .get("resource")
                    .and_then(|r| r.get("text"))
                    .and_then(Value::as_str)
                {
                    parts.push(text.to_owned());
                }
            }
            Some("resource_link") => {
                if let Some(uri) = block.get("uri").and_then(Value::as_str) {
                    parts.push(uri.to_owned());
                }
            }
            _ => {}
        }
    }
    parts.join("\n")
}

fn parse_permission_decision_detailed(msg: &Value) -> (&'static str, Option<String>) {
    if let Some(err) = msg.get("error") {
        return ("deny_once", Some(format!("JSON-RPC error: {err}")));
    }

    let Some(outcome) = msg.get("result").and_then(|r| r.get("outcome")) else {
        return (
            "deny_once",
            Some(format!("missing result.outcome in payload: {msg}")),
        );
    };

    if outcome.as_str() == Some("cancelled") {
        return ("deny_once", None);
    }

    match outcome.get("outcome").and_then(Value::as_str) {
        Some("cancelled") => ("deny_once", None),
        Some("selected") => match outcome.get("optionId").and_then(Value::as_str) {
            Some("allow_once") => ("allow_once", None),
            Some("always_allow" | "allow_always") => ("always_allow", None),
            Some("deny_once" | "reject_once") => ("deny_once", None),
            Some("block" | "reject_always") => ("block", None),
            Some(other) => (
                "deny_once",
                Some(format!("unrecognized selected optionId: {other:?}")),
            ),
            None => (
                "deny_once",
                Some(format!(
                    "selected outcome missing optionId in payload: {msg}"
                )),
            ),
        },
        other => (
            "deny_once",
            Some(format!("unrecognized outcome {other:?} in payload: {msg}")),
        ),
    }
}

#[cfg(test)]
fn parse_permission_decision(msg: &Value) -> &'static str {
    parse_permission_decision_detailed(msg).0
}

fn is_non_empty_object(val: &Value) -> bool {
    val.as_object().is_some_and(|m| !m.is_empty())
}

fn is_command_tool(tool_name: &str) -> bool {
    matches!(tool_name, "coding.code_run" | "coding.code_bg_start")
}

fn extract_clean_input_from_preview(preview: Option<&Value>) -> Value {
    let Some(p) = preview.and_then(Value::as_object) else {
        return Value::Null;
    };
    let mut out = serde_json::Map::new();
    for key in ["command", "cwd", "path", "timeout_s"] {
        if let Some(v) = p.get(key)
            && !v.is_null()
        {
            out.insert(key.to_owned(), v.clone());
        }
    }
    if out.is_empty() {
        Value::Null
    } else {
        Value::Object(out)
    }
}

fn truncate_single_line(text: &str, max_chars: usize) -> String {
    let one_line = text.lines().next().unwrap_or(text).trim();
    let count = one_line.chars().count();
    if count <= max_chars {
        one_line.to_owned()
    } else {
        let mut s: String = one_line.chars().take(max_chars.saturating_sub(3)).collect();
        s.push_str("...");
        s
    }
}

fn format_tool_title(tool_name: &str, args: &Value, preview: Option<&Value>) -> String {
    if is_command_tool(tool_name)
        && let Some(cmd) = args
            .get("command")
            .or_else(|| preview.and_then(|p| p.get("command")))
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
    {
        return format!("$ {}", truncate_single_line(cmd, 120));
    }
    if let Some(path) = args
        .get("path")
        .or_else(|| preview.and_then(|p| p.get("path")))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        let short = tool_name.split('.').next_back().unwrap_or(tool_name);
        return format!("{short} {path}");
    }
    tool_name.to_owned()
}

fn format_command_content(tool_name: &str, args: &Value, preview: Option<&Value>) -> Vec<Value> {
    if !is_command_tool(tool_name) {
        return Vec::new();
    }
    let cmd = args
        .get("command")
        .or_else(|| preview.and_then(|p| p.get("command")))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty());
    let Some(cmd) = cmd else {
        return Vec::new();
    };
    let cwd = args
        .get("cwd")
        .or_else(|| preview.and_then(|p| p.get("cwd")))
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty());
    let sandboxed = preview
        .and_then(|p| p.get("sandboxed"))
        .and_then(Value::as_bool);

    let mut lines = vec![format!("$ {cmd}")];
    if let Some(dir) = cwd {
        lines.push(format!("cwd: {dir}"));
    }
    if let Some(sb) = sandboxed {
        lines.push(format!("sandboxed: {}", if sb { "yes" } else { "no" }));
    }
    vec![json!({
        "type": "content",
        "content": {
            "type": "text",
            "text": lines.join("\n"),
        }
    })]
}

fn resolve_raw_output_status(base_status: &'static str, raw_output: &Value) -> &'static str {
    if let Some(obj) = raw_output.as_object() {
        if obj.get("ok") == Some(&Value::Bool(false)) {
            return "failed";
        }
        if obj
            .get("exit_code")
            .and_then(Value::as_i64)
            .is_some_and(|c| c != 0)
        {
            return "failed";
        }
    }
    base_status
}

fn infer_tool_kind(tool_name: &str) -> &'static str {
    let low = tool_name.to_ascii_lowercase();
    if low.contains("edit") || low.contains("write") || low.contains("patch") {
        "edit"
    } else if low.contains("read") || low.contains("list") || low.contains("view") {
        "read"
    } else if low.contains("search") || low.contains("grep") || low.contains("find") {
        "search"
    } else if low.contains("run") || low.contains("exec") || low.contains("command") {
        "execute"
    } else {
        "other"
    }
}

fn map_tool_status(raw: Option<&str>) -> &'static str {
    match raw.unwrap_or("") {
        "completed" | "ok" | "success" => "completed",
        "failed" | "error" | "denied" | "blocked" => "failed",
        "pending" | "awaiting_approval" => "pending",
        _ => "in_progress",
    }
}

fn parse_raw_output(val: Option<&Value>) -> Value {
    match val {
        Some(Value::String(s)) => serde_json::from_str::<Value>(s).unwrap_or_else(|_| json!(s)),
        Some(other) => other.clone(),
        None => Value::Null,
    }
}

fn extract_locations(args: &Value) -> Vec<Value> {
    let Some(obj) = args.as_object() else {
        return Vec::new();
    };
    let line = obj
        .get("line")
        .or_else(|| obj.get("start_line"))
        .and_then(Value::as_u64);

    let mut out = Vec::new();
    for key in ["path", "file_path", "filepath", "target_path", "file"] {
        if let Some(p) = obj.get(key).and_then(Value::as_str)
            && !p.trim().is_empty()
        {
            let mut loc = json!({ "path": p });
            if let Some(ln) = line {
                loc["line"] = json!(ln);
            }
            out.push(loc);
            break;
        }
    }
    if out.is_empty()
        && let Some(paths) = obj.get("paths").and_then(Value::as_array)
    {
        for p in paths {
            if let Some(s) = p.as_str()
                && !s.trim().is_empty()
            {
                out.push(json!({ "path": s }));
            }
        }
    }
    out
}

fn extract_diff_content(tool_name: &str, args: &Value, output: &Value) -> Option<Value> {
    let low = tool_name.to_ascii_lowercase();
    let is_edit_or_write = low.contains("code_edit") || low.contains("code_write");
    if !is_edit_or_write {
        return None;
    }
    let path = args
        .get("path")
        .or_else(|| args.get("file_path"))
        .or_else(|| output.get("path"))
        .and_then(Value::as_str)?;

    let old_text = args
        .get("old_text")
        .or_else(|| args.get("old_string"))
        .or_else(|| args.get("old_content"))
        .or_else(|| output.get("old_text"))
        .or_else(|| output.get("old_content"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let new_text = args
        .get("new_text")
        .or_else(|| args.get("new_string"))
        .or_else(|| args.get("new_content"))
        .or_else(|| args.get("content"))
        .or_else(|| output.get("new_text"))
        .or_else(|| output.get("new_content"))
        .and_then(Value::as_str)?;

    Some(json!({
        "type": "diff",
        "path": path,
        "oldText": old_text,
        "newText": new_text,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufReader, Read};
    use std::os::unix::net::{UnixListener, UnixStream};
    use std::path::Path;
    use std::sync::mpsc;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    use crate::daemon_client::compute_ws_accept;

    #[derive(Clone, Default)]
    struct MockState {
        created_sessions: Arc<Mutex<Vec<Value>>>,
        patched_sessions: Arc<Mutex<Vec<(String, Value)>>>,
        resolved_approvals: Arc<Mutex<Vec<(String, Value)>>>,
        stopped_sessions: Arc<Mutex<Vec<String>>>,
        ws_events: Arc<Mutex<Vec<Value>>>,
        pre_resolve_after_approval: Arc<AtomicBool>,
        simulate_cancel_wait: Arc<AtomicBool>,
    }

    struct CaptureWriter {
        tx: mpsc::Sender<Value>,
        buf: Vec<u8>,
    }

    impl Write for CaptureWriter {
        fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
            self.buf.extend_from_slice(buf);
            while let Some(pos) = self.buf.iter().position(|b| *b == b'\n') {
                let line: Vec<u8> = self.buf.drain(..=pos).collect();
                let s = String::from_utf8_lossy(&line);
                if let Ok(v) = serde_json::from_str::<Value>(s.trim()) {
                    let _ = self.tx.send(v);
                }
            }
            Ok(buf.len())
        }

        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    fn temp_sock_path(label: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        std::env::temp_dir().join(format!(
            "assistant-acp-test-{label}-{}-{nanos}.sock",
            std::process::id()
        ))
    }

    fn write_ws_text_server(stream: &mut UnixStream, value: &Value) {
        let payload = serde_json::to_vec(value).unwrap();
        let mut frame = vec![0x81];
        if payload.len() <= 125 {
            frame.push(payload.len() as u8);
        } else {
            frame.push(126);
            frame.extend_from_slice(&(payload.len() as u16).to_be_bytes());
        }
        frame.extend_from_slice(&payload);
        let _ = stream.write_all(&frame);
        let _ = stream.flush();
    }

    fn read_ws_frame_server(reader: &mut BufReader<UnixStream>) -> Option<String> {
        let mut hdr = [0u8; 2];
        reader.read_exact(&mut hdr).ok()?;
        let opcode = hdr[0] & 0x0f;
        let masked = (hdr[1] & 0x80) != 0;
        let len7 = (hdr[1] & 0x7f) as usize;
        let len = if len7 == 126 {
            let mut b = [0u8; 2];
            reader.read_exact(&mut b).ok()?;
            u16::from_be_bytes(b) as usize
        } else {
            len7
        };
        let mask = if masked {
            let mut m = [0u8; 4];
            reader.read_exact(&mut m).ok()?;
            Some(m)
        } else {
            None
        };
        let mut payload = vec![0u8; len];
        if len > 0 {
            reader.read_exact(&mut payload).ok()?;
        }
        if let Some(m) = mask {
            for (i, b) in payload.iter_mut().enumerate() {
                *b ^= m[i % 4];
            }
        }
        if opcode == 0x8 {
            return None;
        }
        String::from_utf8(payload).ok()
    }

    fn spawn_mock_daemon(label: &str, state: MockState) -> PathBuf {
        let path = temp_sock_path(label);
        let _ = std::fs::remove_file(&path);
        let listener = UnixListener::bind(&path).unwrap();
        thread::spawn(move || {
            for conn in listener.incoming() {
                let Ok(stream) = conn else { break };
                let st = state.clone();
                thread::spawn(move || handle_mock_conn(stream, st));
            }
        });
        path
    }

    fn handle_mock_conn(stream: UnixStream, state: MockState) {
        let mut reader = BufReader::new(stream.try_clone().unwrap());
        let mut req_line = String::new();
        if reader.read_line(&mut req_line).unwrap_or(0) == 0 {
            return;
        }
        let mut parts = req_line.split_whitespace();
        let method = parts.next().unwrap_or("").to_owned();
        let target = parts.next().unwrap_or("").to_owned();

        let mut content_len = 0usize;
        let mut ws_key: Option<String> = None;
        loop {
            let mut line = String::new();
            if reader.read_line(&mut line).unwrap_or(0) == 0 || line == "\r\n" || line == "\n" {
                break;
            }
            if let Some((k, v)) = line.split_once(':') {
                if k.trim().eq_ignore_ascii_case("content-length") {
                    content_len = v.trim().parse().unwrap_or(0);
                } else if k.trim().eq_ignore_ascii_case("sec-websocket-key") {
                    ws_key = Some(v.trim().to_owned());
                }
            }
        }

        if let Some(key) = ws_key {
            let accept = compute_ws_accept(&key);
            let mut ws_stream = stream;
            let resp = format!(
                "HTTP/1.1 101 Switching Protocols\r\n\
                 Upgrade: websocket\r\n\
                 Connection: Upgrade\r\n\
                 Sec-WebSocket-Accept: {accept}\r\n\r\n"
            );
            let _ = ws_stream.write_all(resp.as_bytes());
            let _ = ws_stream.flush();

            // Read chat message from assistant-acp.
            let _chat_raw = read_ws_frame_server(&mut reader);
            let events = state.ws_events.lock().unwrap().clone();
            for ev in events {
                write_ws_text_server(&mut ws_stream, &ev);
                if ev.get("type").and_then(Value::as_str) == Some("approval_required") {
                    if state.pre_resolve_after_approval.load(Ordering::SeqCst) {
                        thread::sleep(Duration::from_millis(40));
                        write_ws_text_server(
                            &mut ws_stream,
                            &json!({
                                "type": "approval_resolved",
                                "approval_id": ev["approval_id"],
                                "tool_name": ev["tool_name"],
                                "decision": "allow_once",
                                "status": "approved"
                            }),
                        );
                    } else {
                        // Wait until POST /approvals/{id}/resolve arrives.
                        for _ in 0..100 {
                            if !state.resolved_approvals.lock().unwrap().is_empty() {
                                break;
                            }
                            thread::sleep(Duration::from_millis(10));
                        }
                    }
                }
            }
            if state.simulate_cancel_wait.load(Ordering::SeqCst) {
                for _ in 0..150 {
                    if !state.stopped_sessions.lock().unwrap().is_empty() {
                        write_ws_text_server(
                            &mut ws_stream,
                            &json!({ "type": "run_stopped", "session_id": "sess-1" }),
                        );
                        break;
                    }
                    thread::sleep(Duration::from_millis(10));
                }
            }
            return;
        }

        let mut body_bytes = vec![0u8; content_len];
        if content_len > 0 {
            let _ = reader.read_exact(&mut body_bytes);
        }
        let body: Value = serde_json::from_slice(&body_bytes).unwrap_or(Value::Null);

        let (status, resp_body) = match (method.as_str(), target.as_str()) {
            ("GET", "/models") => (
                200,
                json!([
                    { "name": "primary", "short_label": "GPT-OSS (20B)", "is_cloud": false, "hidden_in_selector": false },
                    { "name": "cloud:gemini/pro", "short_label": "Gemini Pro", "is_cloud": true, "hidden_in_selector": false }
                ]),
            ),
            ("GET", "/web-llm/status") => (
                200,
                json!({
                    "providers": {
                        "gemini": { "enabled": true },
                        "chatgpt": { "enabled": false }
                    }
                }),
            ),
            ("GET", "/coding/policy") => (
                200,
                json!({
                    "default_coding_mode": "ask",
                    "active_workspace": "/tmp/ws"
                }),
            ),
            ("GET", "/orchestrator/settings") => {
                (200, json!({ "default_execution_mode": "individual" }))
            }
            ("POST", "/sessions") => {
                state.created_sessions.lock().unwrap().push(body.clone());
                (
                    201,
                    json!({
                        "id": "sess-1",
                        "title": body["title"],
                        "model_profile": body["model_profile"],
                        "mode": body["mode"],
                        "coding_mode": body["coding_mode"],
                        "client_source": body["client_source"],
                    }),
                )
            }
            ("GET", "/sessions?limit=100") => (
                200,
                json!([
                    {
                        "id": "sess-web-1",
                        "title": "Web Thread",
                        "model_profile": "primary",
                        "mode": "solo",
                        "client_source": "web",
                        "updated_at": "2026-12-20T05:00:00Z"
                    }
                ]),
            ),
            ("GET", p) if p == "/sessions/sess-1" || p == "/sessions/sess-web-1" => (
                200,
                json!({
                    "id": p.trim_start_matches("/sessions/"),
                    "title": "Loaded",
                    "model_profile": "primary",
                    "mode": "solo",
                    "coding_mode": "ask",
                    "client_source": "web",
                }),
            ),
            ("GET", "/sessions/sess-web-1/messages") => (
                200,
                json!([
                    { "role": "user", "content": "Hello from Web UI" },
                    { "role": "assistant", "content": "Hi from daemon" }
                ]),
            ),
            ("PATCH", p) if p.starts_with("/sessions/") => {
                let sid = p.trim_start_matches("/sessions/").to_owned();
                state
                    .patched_sessions
                    .lock()
                    .unwrap()
                    .push((sid.clone(), body.clone()));
                (200, json!({ "id": sid, "ok": true }))
            }
            ("POST", p) if p.starts_with("/approvals/") && p.ends_with("/resolve") => {
                let aid = p
                    .trim_start_matches("/approvals/")
                    .trim_end_matches("/resolve")
                    .to_owned();
                state
                    .resolved_approvals
                    .lock()
                    .unwrap()
                    .push((aid, body.clone()));
                (200, json!({ "ok": true }))
            }
            ("POST", p) if p.starts_with("/sessions/") && p.ends_with("/stop") => {
                let sid = p
                    .trim_start_matches("/sessions/")
                    .trim_end_matches("/stop")
                    .to_owned();
                state.stopped_sessions.lock().unwrap().push(sid);
                (200, json!({ "ok": true, "stopped": true }))
            }
            _ => (
                404,
                json!({ "detail": format!("not mocked: {method} {target}") }),
            ),
        };

        let bytes = serde_json::to_vec(&resp_body).unwrap();
        let mut s = stream;
        let hdr = format!(
            "HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            bytes.len()
        );
        let _ = s.write_all(hdr.as_bytes());
        let _ = s.write_all(&bytes);
        let _ = s.flush();
    }

    fn make_bridge(sock: &Path) -> (AcpBridge, mpsc::Receiver<Value>) {
        let (tx, rx) = mpsc::channel();
        let out = OutWriter::new(Box::new(CaptureWriter {
            tx,
            buf: Vec::new(),
        }));
        (
            AcpBridge::new(DaemonClient::new(sock.to_path_buf()), out),
            rx,
        )
    }

    fn recv_until<F>(rx: &mpsc::Receiver<Value>, mut pred: F) -> Value
    where
        F: FnMut(&Value) -> bool,
    {
        for _ in 0..80 {
            let v = rx
                .recv_timeout(Duration::from_secs(2))
                .expect("timed out waiting for JSON-RPC message");
            if pred(&v) {
                return v;
            }
        }
        panic!("did not receive matching JSON-RPC message");
    }

    #[test]
    fn initialize_session_new_list_load_and_config_options() {
        let st = MockState::default();
        let sock = spawn_mock_daemon("init", st.clone());
        let (bridge, rx) = make_bridge(&sock);

        assert!(
            bridge
                .handle_incoming_call(
                    "initialize",
                    Some(json!(1)),
                    json!({ "protocolVersion": 1 })
                )
                .is_none()
        );
        let init_resp = rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(init_resp["result"]["protocolVersion"], 1);
        assert_eq!(
            init_resp["result"]["agentCapabilities"]["loadSession"],
            true
        );

        bridge.handle_incoming_call("session/new", Some(json!(2)), json!({ "cwd": "/tmp/ws" }));
        let new_resp = rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(new_resp["result"]["sessionId"], "sess-1");
        let opts = new_resp["result"]["configOptions"].as_array().unwrap();
        assert_eq!(opts.len(), 3);
        let serialized_models = opts[0].to_string();
        assert!(serialized_models.contains("primary"));
        assert!(serialized_models.contains("cloud:gemini/pro"));
        assert!(serialized_models.contains("@web_llm"));
        assert!(serialized_models.contains("@web_llm:gemini"));
        assert_eq!(
            st.created_sessions.lock().unwrap()[0]["client_source"],
            "zed"
        );

        bridge.handle_incoming_call("session/list", Some(json!(3)), json!({}));
        let list_resp = rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(
            list_resp["result"]["sessions"][0]["sessionId"],
            "sess-web-1"
        );

        bridge.handle_incoming_call(
            "session/load",
            Some(json!(4)),
            json!({ "sessionId": "sess-web-1" }),
        );
        let load_resp = recv_until(&rx, |v| v.get("id") == Some(&json!(4)));
        assert!(load_resp["result"]["configOptions"].is_array());

        bridge.handle_incoming_call(
            "session/set_config_option",
            Some(json!(5)),
            json!({ "sessionId": "sess-1", "configId": "mode", "value": "code" }),
        );
        let mode_resp = rx.recv_timeout(Duration::from_secs(2)).unwrap();
        assert_eq!(
            mode_resp["result"]["configOptions"][1]["currentValue"],
            "code"
        );

        let _ = std::fs::remove_file(&sock);
    }

    #[test]
    fn prompt_streams_chunks_tools_locations_diff_and_zed_permission() {
        let st = MockState::default();
        *st.ws_events.lock().unwrap() = vec![
            json!({ "type": "reasoning_chunk", "text": "Thinking..." }),
            json!({ "type": "content_chunk", "text": "Editing file" }),
            json!({
                "type": "tool_call_started",
                "call_id": "c1",
                "tool_name": "coding.code_edit",
                "arguments": { "path": "/tmp/ws/a.rs", "line": 7, "old_text": "foo", "new_text": "bar" }
            }),
            json!({
                "type": "approval_required",
                "approval_id": "app-1",
                "tool_name": "coding.code_edit",
                "dry_run_preview": "edit a.rs"
            }),
            json!({
                "type": "tool_call_finished",
                "call_id": "c1",
                "tool_name": "coding.code_edit",
                "arguments": { "path": "/tmp/ws/a.rs", "line": 7, "old_text": "foo", "new_text": "bar" },
                "output": "{\"ok\":true,\"exit_code\":0,\"stdout\":\"ok\",\"stderr\":\"\"}",
                "status": "completed"
            }),
            json!({ "type": "assistant_message", "content": "Editing file" }),
        ];
        let sock = spawn_mock_daemon("prompt", st.clone());
        let (bridge, rx) = make_bridge(&sock);

        let handle = bridge
            .handle_incoming_call(
                "session/prompt",
                Some(json!(10)),
                json!({ "sessionId": "sess-1", "prompt": [{ "type": "text", "text": "fix a.rs" }] }),
            )
            .unwrap();

        let perm_req = recv_until(&rx, |v| {
            v.get("method") == Some(&json!("session/request_permission"))
        });
        assert_eq!(perm_req["params"]["options"].as_array().unwrap().len(), 4);
        bridge.handle_client_response(
            &perm_req["id"],
            &json!({ "result": { "outcome": { "outcome": "selected", "optionId": "always_allow" } } }),
        );

        let tool_done = recv_until(&rx, |v| {
            v.pointer("/params/update/sessionUpdate") == Some(&json!("tool_call_update"))
                && v.pointer("/params/update/toolCallId") == Some(&json!("c1"))
        });
        assert_eq!(
            tool_done["params"]["update"]["locations"][0]["path"],
            "/tmp/ws/a.rs"
        );
        assert_eq!(tool_done["params"]["update"]["content"][0]["type"], "diff");
        assert_eq!(tool_done["params"]["update"]["rawOutput"]["exit_code"], 0);

        let prompt_resp = recv_until(&rx, |v| v.get("id") == Some(&json!(10)));
        assert_eq!(prompt_resp["result"]["stopReason"], "end_turn");
        assert_eq!(st.resolved_approvals.lock().unwrap()[0].0, "app-1");
        assert_eq!(
            st.resolved_approvals.lock().unwrap()[0].1["decision"],
            "always_allow"
        );

        handle.join().unwrap();
        let _ = std::fs::remove_file(&sock);
    }

    #[test]
    fn web_ui_preresolved_approval_unblocks_without_double_resolve() {
        let st = MockState::default();
        st.pre_resolve_after_approval.store(true, Ordering::SeqCst);
        *st.ws_events.lock().unwrap() = vec![
            json!({
                "type": "approval_required",
                "approval_id": "app-web",
                "tool_name": "coding.code_run",
                "dry_run_preview": "cargo test"
            }),
            json!({ "type": "assistant_message", "content": "Done via Web UI" }),
        ];
        let sock = spawn_mock_daemon("preresolve", st.clone());
        let (bridge, rx) = make_bridge(&sock);

        let handle = bridge
            .handle_incoming_call(
                "session/prompt",
                Some(json!(20)),
                json!({ "sessionId": "sess-1", "prompt": [{ "type": "text", "text": "run tests" }] }),
            )
            .unwrap();

        let perm_req = recv_until(&rx, |v| {
            v.get("method") == Some(&json!("session/request_permission"))
        });
        let prompt_resp = recv_until(&rx, |v| v.get("id") == Some(&json!(20)));
        assert_eq!(prompt_resp["result"]["stopReason"], "end_turn");

        // Late click from Zed after Web UI already resolved must NOT call POST /approvals/.../resolve.
        bridge.handle_client_response(
            &perm_req["id"],
            &json!({ "result": { "outcome": { "outcome": "selected", "optionId": "deny_once" } } }),
        );
        assert!(st.resolved_approvals.lock().unwrap().is_empty());

        handle.join().unwrap();
        let _ = std::fs::remove_file(&sock);
    }

    #[test]
    fn session_cancel_stops_inflight_prompt() {
        let st = MockState::default();
        st.simulate_cancel_wait.store(true, Ordering::SeqCst);
        let sock = spawn_mock_daemon("cancel", st.clone());
        let (bridge, rx) = make_bridge(&sock);

        let handle = bridge
            .handle_incoming_call(
                "session/prompt",
                Some(json!(30)),
                json!({ "sessionId": "sess-1", "prompt": [{ "type": "text", "text": "long task" }] }),
            )
            .unwrap();

        thread::sleep(Duration::from_millis(60));
        bridge.handle_incoming_call("session/cancel", None, json!({ "sessionId": "sess-1" }));

        let resp = recv_until(&rx, |v| v.get("id") == Some(&json!(30)));
        assert_eq!(resp["result"]["stopReason"], "cancelled");
        assert!(!st.stopped_sessions.lock().unwrap().is_empty());

        handle.join().unwrap();
        let _ = std::fs::remove_file(&sock);
    }

    #[test]
    fn parses_exact_zed_v1_request_permission_responses() {
        for (option_id, expected) in [
            ("allow_once", "allow_once"),
            ("always_allow", "always_allow"),
            ("deny_once", "deny_once"),
            ("block", "block"),
        ] {
            let msg = json!({
                "jsonrpc": "2.0",
                "id": 7,
                "result": {
                    "outcome": {
                        "outcome": "selected",
                        "optionId": option_id,
                    }
                }
            });
            assert_eq!(parse_permission_decision(&msg), expected);
            assert_eq!(parse_permission_decision_detailed(&msg), (expected, None));
        }

        let cancelled = json!({
            "jsonrpc": "2.0",
            "id": 7,
            "result": {
                "outcome": {
                    "outcome": "cancelled"
                }
            }
        });
        assert_eq!(
            parse_permission_decision_detailed(&cancelled),
            ("deny_once", None)
        );

        let rpc_err = json!({
            "jsonrpc": "2.0",
            "id": 7,
            "error": {
                "code": -32602,
                "message": "Invalid params"
            }
        });
        let (decision, diag) = parse_permission_decision_detailed(&rpc_err);
        assert_eq!(decision, "deny_once");
        assert!(diag.unwrap().contains("JSON-RPC error"));
    }

    #[test]
    fn coding_command_cards_are_clean_reuse_call_id_and_mark_failure() {
        let st = MockState::default();
        let preview_json = json!({
            "kind": "coding_command",
            "tool_name": "coding.code_run",
            "call_id": "call-cmd-1",
            "command": "echo ACP_ALLOW_ONCE_LIVE_OK",
            "cwd": "/tmp/ws",
            "matched_commands": ["echo ACP_ALLOW_ONCE_LIVE_OK"],
            "suggested_pattern": "echo ACP_ALLOW_ONCE_LIVE_OK",
            "sandboxed": true,
            "coding_mode": "code",
            "choices": ["allow_once", "always_allow", "deny_once", "block"]
        });
        *st.ws_events.lock().unwrap() = vec![
            json!({
                "type": "tool_call_started",
                "call_id": "call-cmd-1",
                "tool_name": "coding.code_run",
                "arguments": { "command": "echo ACP_ALLOW_ONCE_LIVE_OK", "cwd": "/tmp/ws" }
            }),
            json!({
                "type": "tool_call_finished",
                "call_id": "call-cmd-1",
                "tool_name": "coding.code_run",
                "arguments": { "command": "echo ACP_ALLOW_ONCE_LIVE_OK", "cwd": "/tmp/ws" },
                "output": preview_json.to_string(),
                "status": "awaiting_approval"
            }),
            json!({
                "type": "approval_required",
                "approval_id": "app-cmd-1",
                "call_id": "call-cmd-1",
                "tool_name": "coding.code_run",
                "arguments": { "command": "echo ACP_ALLOW_ONCE_LIVE_OK", "cwd": "/tmp/ws" },
                "dry_run_preview": preview_json.to_string(),
                "payload_preview": preview_json
            }),
            json!({
                "type": "approval_required",
                "approval_id": "app-cmd-1",
                "call_id": "call-cmd-1",
                "tool_name": "coding.code_run",
                "arguments": { "command": "echo ACP_ALLOW_ONCE_LIVE_OK", "cwd": "/tmp/ws" },
                "dry_run_preview": preview_json.to_string(),
                "payload_preview": preview_json
            }),
            json!({
                "type": "approval_resolved",
                "approval_id": "app-cmd-1",
                "call_id": "call-cmd-1",
                "tool_name": "coding.code_run",
                "decision": "allow_once",
                "ok": false,
                "exit_code": 2,
                "status": "approved"
            }),
            json!({
                "type": "tool_call_finished",
                "call_id": "call-cmd-1",
                "tool_name": "coding.code_run",
                "arguments": {},
                "output": "{\"ok\":false,\"exit_code\":2,\"stdout\":\"\",\"stderr\":\"boom\"}",
                "status": "completed"
            }),
            json!({ "type": "assistant_message", "content": "Done" }),
        ];
        let sock = spawn_mock_daemon("cmd_card", st.clone());
        let (bridge, rx) = make_bridge(&sock);

        let handle = bridge
            .handle_incoming_call(
                "session/prompt",
                Some(json!(40)),
                json!({ "sessionId": "sess-1", "prompt": [{ "type": "text", "text": "run echo" }] }),
            )
            .unwrap();

        let pending_update = recv_until(&rx, |v| {
            v.pointer("/params/update/sessionUpdate") == Some(&json!("tool_call_update"))
                && v.pointer("/params/update/status") == Some(&json!("pending"))
        });
        assert_eq!(
            pending_update["params"]["update"]["toolCallId"],
            "call-cmd-1"
        );
        assert_eq!(
            pending_update["params"]["update"]["title"],
            "$ echo ACP_ALLOW_ONCE_LIVE_OK"
        );

        let perm_req = recv_until(&rx, |v| {
            v.get("method") == Some(&json!("session/request_permission"))
        });
        assert_eq!(perm_req["params"]["toolCall"]["toolCallId"], "call-cmd-1");
        let perm_title = perm_req["params"]["toolCall"]["title"].as_str().unwrap();
        assert_eq!(perm_title, "$ echo ACP_ALLOW_ONCE_LIVE_OK");
        assert!(!perm_title.contains("matched_commands"));
        assert!(!perm_title.contains("choices"));
        let perm_text = perm_req["params"]["toolCall"]["content"][0]["content"]["text"]
            .as_str()
            .unwrap();
        assert!(perm_text.contains("$ echo ACP_ALLOW_ONCE_LIVE_OK"));
        assert!(perm_text.contains("cwd: /tmp/ws"));
        assert!(perm_text.contains("sandboxed: yes"));
        assert!(!perm_text.contains("matched_commands"));

        bridge.handle_client_response(
            &perm_req["id"],
            &json!({
                "jsonrpc": "2.0",
                "id": perm_req["id"],
                "result": {
                    "outcome": {
                        "outcome": "selected",
                        "optionId": "allow_once"
                    }
                }
            }),
        );

        let mut dup_perm_count = 0usize;
        let final_update = recv_until(&rx, |v| {
            if v.get("method") == Some(&json!("session/request_permission")) {
                dup_perm_count += 1;
            }
            v.pointer("/params/update/sessionUpdate") == Some(&json!("tool_call_update"))
                && v.pointer("/params/update/rawOutput/exit_code") == Some(&json!(2))
        });
        assert_eq!(
            dup_perm_count, 0,
            "duplicate session/request_permission emitted"
        );
        assert_eq!(final_update["params"]["update"]["toolCallId"], "call-cmd-1");
        assert_eq!(final_update["params"]["update"]["status"], "failed");
        assert_eq!(
            final_update["params"]["update"]["rawInput"]["command"],
            "echo ACP_ALLOW_ONCE_LIVE_OK"
        );

        let prompt_resp = recv_until(&rx, |v| v.get("id") == Some(&json!(40)));
        assert_eq!(prompt_resp["result"]["stopReason"], "end_turn");
        assert_eq!(
            st.resolved_approvals.lock().unwrap()[0].1["decision"],
            "allow_once"
        );

        handle.join().unwrap();
        let _ = std::fs::remove_file(&sock);
    }
}
