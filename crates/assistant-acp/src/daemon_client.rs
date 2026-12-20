//! Pure-std HTTP/1.1 and RFC 6455 WebSocket client over Unix domain sockets.
//! Zero TCP/UDP sockets so `assistant-acp` runs cleanly inside `bwrap --unshare-net`.

use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use serde_json::Value;
use thiserror::Error;

static NONCE_COUNTER: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Error)]
pub enum DaemonError {
    #[error("daemon socket I/O error at {path}: {source}")]
    Io {
        path: PathBuf,
        #[source]
        source: std::io::Error,
    },
    #[error("HTTP {status} from daemon: {body}")]
    Http { status: u16, body: String },
    #[error("invalid daemon response: {0}")]
    Protocol(String),
    #[error("JSON error: {0}")]
    Json(#[from] serde_json::Error),
}

#[derive(Debug, Clone)]
pub struct DaemonClient {
    sock_path: PathBuf,
    timeout: Duration,
}

impl DaemonClient {
    pub fn new(sock_path: PathBuf) -> Self {
        Self {
            sock_path,
            timeout: Duration::from_secs(60),
        }
    }

    fn connect(&self) -> Result<UnixStream, DaemonError> {
        let stream = UnixStream::connect(&self.sock_path).map_err(|source| DaemonError::Io {
            path: self.sock_path.clone(),
            source,
        })?;
        let _ = stream.set_read_timeout(Some(self.timeout));
        let _ = stream.set_write_timeout(Some(Duration::from_secs(15)));
        Ok(stream)
    }

    pub fn request_json(
        &self,
        method: &str,
        target: &str,
        body: Option<&Value>,
    ) -> Result<(u16, Value), DaemonError> {
        let mut stream = self.connect()?;
        let body_bytes = match body {
            Some(v) => serde_json::to_vec(v)?,
            None => Vec::new(),
        };

        let mut req = format!(
            "{method} {target} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nAccept: application/json\r\n"
        );
        if !body_bytes.is_empty() {
            req.push_str(&format!(
                "Content-Type: application/json\r\nContent-Length: {}\r\n",
                body_bytes.len()
            ));
        } else if matches!(method, "POST" | "PATCH" | "PUT") {
            req.push_str("Content-Length: 0\r\n");
        }
        req.push_str("\r\n");

        stream
            .write_all(req.as_bytes())
            .and_then(|_| {
                if !body_bytes.is_empty() {
                    stream.write_all(&body_bytes)
                } else {
                    Ok(())
                }
            })
            .and_then(|_| stream.flush())
            .map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })?;

        let mut reader = BufReader::new(stream);
        let mut status_line = String::new();
        reader
            .read_line(&mut status_line)
            .map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })?;
        let status = parse_http_status(&status_line)?;

        let mut content_length: Option<usize> = None;
        let mut is_chunked = false;
        loop {
            let mut line = String::new();
            let n = reader
                .read_line(&mut line)
                .map_err(|source| DaemonError::Io {
                    path: self.sock_path.clone(),
                    source,
                })?;
            if n == 0 || line == "\r\n" || line == "\n" {
                break;
            }
            if let Some((name, val)) = line.split_once(':') {
                let lname = name.trim().to_ascii_lowercase();
                let lval = val.trim();
                if lname == "content-length" {
                    content_length = lval.parse::<usize>().ok();
                } else if lname == "transfer-encoding"
                    && lval.to_ascii_lowercase().contains("chunked")
                {
                    is_chunked = true;
                }
            }
        }

        let resp_bytes = if is_chunked {
            read_chunked_body(&mut reader).map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })?
        } else if let Some(len) = content_length {
            let mut buf = vec![0u8; len];
            reader
                .read_exact(&mut buf)
                .map_err(|source| DaemonError::Io {
                    path: self.sock_path.clone(),
                    source,
                })?;
            buf
        } else {
            let mut buf = Vec::new();
            reader
                .read_to_end(&mut buf)
                .map_err(|source| DaemonError::Io {
                    path: self.sock_path.clone(),
                    source,
                })?;
            buf
        };

        if status == 204 || resp_bytes.is_empty() {
            return Ok((status, Value::Null));
        }

        let parsed = match serde_json::from_slice::<Value>(&resp_bytes) {
            Ok(v) => v,
            Err(_) if status >= 400 => {
                let text = String::from_utf8_lossy(&resp_bytes).into_owned();
                return Err(DaemonError::Http { status, body: text });
            }
            Err(e) => return Err(DaemonError::Json(e)),
        };

        if status >= 400 {
            return Err(DaemonError::Http {
                status,
                body: parsed.to_string(),
            });
        }
        Ok((status, parsed))
    }

    pub fn get_json(&self, target: &str) -> Result<Value, DaemonError> {
        self.request_json("GET", target, None).map(|(_, v)| v)
    }

    pub fn post_json(&self, target: &str, body: &Value) -> Result<Value, DaemonError> {
        self.request_json("POST", target, Some(body))
            .map(|(_, v)| v)
    }

    pub fn patch_json(&self, target: &str, body: &Value) -> Result<Value, DaemonError> {
        self.request_json("PATCH", target, Some(body))
            .map(|(_, v)| v)
    }

    pub fn connect_ws(&self, target: &str) -> Result<WsClient, DaemonError> {
        let mut stream =
            UnixStream::connect(&self.sock_path).map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })?;
        let _ = stream.set_read_timeout(Some(Duration::from_secs(15)));
        let _ = stream.set_write_timeout(Some(Duration::from_secs(15)));

        let mut key_bytes = [0u8; 16];
        fill_random(&mut key_bytes);
        let ws_key = base64_encode(&key_bytes);
        let expected_accept = compute_ws_accept(&ws_key);

        let handshake = format!(
            "GET {target} HTTP/1.1\r\n\
             Host: localhost\r\n\
             Upgrade: websocket\r\n\
             Connection: Upgrade\r\n\
             Sec-WebSocket-Key: {ws_key}\r\n\
             Sec-WebSocket-Version: 13\r\n\r\n"
        );
        stream
            .write_all(handshake.as_bytes())
            .and_then(|_| stream.flush())
            .map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })?;

        let mut reader = BufReader::new(stream);
        let mut status_line = String::new();
        reader
            .read_line(&mut status_line)
            .map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })?;
        let status = parse_http_status(&status_line)?;
        if status != 101 {
            return Err(DaemonError::Protocol(format!(
                "WebSocket upgrade rejected with HTTP {status}: {}",
                status_line.trim()
            )));
        }

        let mut accept_header: Option<String> = None;
        loop {
            let mut line = String::new();
            let n = reader
                .read_line(&mut line)
                .map_err(|source| DaemonError::Io {
                    path: self.sock_path.clone(),
                    source,
                })?;
            if n == 0 || line == "\r\n" || line == "\n" {
                break;
            }
            if let Some((name, val)) = line.split_once(':')
                && name.trim().eq_ignore_ascii_case("sec-websocket-accept")
            {
                accept_header = Some(val.trim().to_owned());
            }
        }
        if accept_header.as_deref() != Some(expected_accept.as_str()) {
            return Err(DaemonError::Protocol(
                "WebSocket Sec-WebSocket-Accept mismatch".to_owned(),
            ));
        }

        // Use a short read timeout for prompt streaming so cancel checks remain responsive.
        let _ = reader
            .get_ref()
            .set_read_timeout(Some(Duration::from_millis(250)));

        Ok(WsClient {
            reader,
            sock_path: self.sock_path.clone(),
        })
    }
}

pub enum WsMessage {
    Text(String),
    Timeout,
    Closed,
}

pub struct WsClient {
    reader: BufReader<UnixStream>,
    sock_path: PathBuf,
}

impl WsClient {
    pub fn send_json(&mut self, value: &Value) -> Result<(), DaemonError> {
        let payload = serde_json::to_vec(value)?;
        self.write_frame(0x1, &payload)
    }

    pub fn send_close(&mut self) {
        let _ = self.write_frame(0x8, &[]);
    }

    fn write_frame(&mut self, opcode: u8, payload: &[u8]) -> Result<(), DaemonError> {
        let mut frame = Vec::with_capacity(14 + payload.len());
        frame.push(0x80 | (opcode & 0x0f)); // FIN=1

        let len = payload.len();
        if len <= 125 {
            frame.push(0x80 | (len as u8));
        } else if len <= u16::MAX as usize {
            frame.push(0x80 | 126);
            frame.extend_from_slice(&(len as u16).to_be_bytes());
        } else {
            frame.push(0x80 | 127);
            frame.extend_from_slice(&(len as u64).to_be_bytes());
        }

        let mut mask = [0u8; 4];
        fill_random(&mut mask);
        frame.extend_from_slice(&mask);
        for (i, byte) in payload.iter().enumerate() {
            frame.push(byte ^ mask[i % 4]);
        }

        let stream = self.reader.get_mut();
        stream
            .write_all(&frame)
            .and_then(|_| stream.flush())
            .map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })
    }

    pub fn read_message(&mut self) -> Result<WsMessage, DaemonError> {
        let mut assembled: Vec<u8> = Vec::new();
        let mut expecting_continuation = false;

        loop {
            let mut hdr = [0u8; 2];
            match self.reader.read_exact(&mut hdr) {
                Ok(()) => {}
                Err(err)
                    if matches!(
                        err.kind(),
                        std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                    ) =>
                {
                    if !expecting_continuation {
                        return Ok(WsMessage::Timeout);
                    }
                    continue;
                }
                Err(err) if err.kind() == std::io::ErrorKind::UnexpectedEof => {
                    return Ok(WsMessage::Closed);
                }
                Err(source) => {
                    return Err(DaemonError::Io {
                        path: self.sock_path.clone(),
                        source,
                    });
                }
            }

            let fin = (hdr[0] & 0x80) != 0;
            let opcode = hdr[0] & 0x0f;
            let masked = (hdr[1] & 0x80) != 0;
            let len7 = (hdr[1] & 0x7f) as u64;

            let payload_len = match len7 {
                0..=125 => len7 as usize,
                126 => {
                    let mut b = [0u8; 2];
                    self.read_exact_io(&mut b)?;
                    u16::from_be_bytes(b) as usize
                }
                127 => {
                    let mut b = [0u8; 8];
                    self.read_exact_io(&mut b)?;
                    let v = u64::from_be_bytes(b);
                    if v > 32 * 1024 * 1024 {
                        return Err(DaemonError::Protocol(format!(
                            "WebSocket frame too large: {v} bytes"
                        )));
                    }
                    v as usize
                }
                _ => unreachable!(),
            };

            let mask = if masked {
                let mut m = [0u8; 4];
                self.read_exact_io(&mut m)?;
                Some(m)
            } else {
                None
            };

            let mut payload = vec![0u8; payload_len];
            if payload_len > 0 {
                self.read_exact_io(&mut payload)?;
            }
            if let Some(m) = mask {
                for (i, byte) in payload.iter_mut().enumerate() {
                    *byte ^= m[i % 4];
                }
            }

            match opcode {
                0x8 => return Ok(WsMessage::Closed), // Close
                0x9 => {
                    // Ping -> Pong
                    let _ = self.write_frame(0xA, &payload);
                }
                0xA => {
                    // Pong
                }
                0x1 => {
                    assembled.clear();
                    assembled.extend_from_slice(&payload);
                    if fin {
                        let text = String::from_utf8(assembled).map_err(|e| {
                            DaemonError::Protocol(format!("non-UTF-8 WebSocket text frame: {e}"))
                        })?;
                        return Ok(WsMessage::Text(text));
                    }
                    expecting_continuation = true;
                }
                0x0 if expecting_continuation => {
                    assembled.extend_from_slice(&payload);
                    if fin {
                        let text = String::from_utf8(assembled).map_err(|e| {
                            DaemonError::Protocol(format!("non-UTF-8 WebSocket text frame: {e}"))
                        })?;
                        return Ok(WsMessage::Text(text));
                    }
                }
                0x2 => {
                    // Ignore binary frames.
                }
                other => {
                    return Err(DaemonError::Protocol(format!(
                        "unexpected WebSocket opcode: 0x{other:x}"
                    )));
                }
            }
        }
    }

    fn read_exact_io(&mut self, buf: &mut [u8]) -> Result<(), DaemonError> {
        self.reader
            .read_exact(buf)
            .map_err(|source| DaemonError::Io {
                path: self.sock_path.clone(),
                source,
            })
    }
}

fn parse_http_status(status_line: &str) -> Result<u16, DaemonError> {
    let mut parts = status_line.split_whitespace();
    let _proto = parts
        .next()
        .ok_or_else(|| DaemonError::Protocol("empty HTTP status line".to_owned()))?;
    let code = parts
        .next()
        .ok_or_else(|| DaemonError::Protocol(format!("malformed status line: {status_line:?}")))?;
    code.parse::<u16>()
        .map_err(|_| DaemonError::Protocol(format!("invalid HTTP status code: {code:?}")))
}

fn read_chunked_body<R: BufRead>(reader: &mut R) -> std::io::Result<Vec<u8>> {
    let mut out = Vec::new();
    loop {
        let mut size_line = String::new();
        let n = reader.read_line(&mut size_line)?;
        if n == 0 {
            break;
        }
        let hex = size_line.split(';').next().unwrap_or("").trim();
        if hex.is_empty() {
            continue;
        }
        let chunk_len = usize::from_str_radix(hex, 16)
            .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
        if chunk_len == 0 {
            // Drain trailing headers until empty line.
            loop {
                let mut trail = String::new();
                if reader.read_line(&mut trail)? == 0 || trail == "\r\n" || trail == "\n" {
                    break;
                }
            }
            break;
        }
        let start = out.len();
        out.resize(start + chunk_len, 0);
        reader.read_exact(&mut out[start..])?;
        let mut crlf = [0u8; 2];
        reader.read_exact(&mut crlf)?;
    }
    Ok(out)
}

fn fill_random(buf: &mut [u8]) {
    let ret = unsafe { libc::getrandom(buf.as_mut_ptr() as *mut libc::c_void, buf.len(), 0) };
    if ret == buf.len() as isize {
        return;
    }
    // Deterministic non-zero fallback if getrandom is unavailable in a restricted sandbox.
    let mut seed = NONCE_COUNTER.fetch_add(1, Ordering::Relaxed) ^ 0x9e37_79b9_7f4a_7c15;
    for byte in buf.iter_mut() {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        *byte = (seed >> 56) as u8;
    }
}

pub(crate) fn compute_ws_accept(client_key: &str) -> String {
    const WS_GUID: &str = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";
    let mut input = Vec::with_capacity(client_key.len() + WS_GUID.len());
    input.extend_from_slice(client_key.as_bytes());
    input.extend_from_slice(WS_GUID.as_bytes());
    let digest = sha1(&input);
    base64_encode(&digest)
}

fn sha1(data: &[u8]) -> [u8; 20] {
    let mut h0: u32 = 0x67452301;
    let mut h1: u32 = 0xEFCDAB89;
    let mut h2: u32 = 0x98BADCFE;
    let mut h3: u32 = 0x10325476;
    let mut h4: u32 = 0xC3D2E1F0;

    let bit_len = (data.len() as u64) * 8;
    let mut msg = data.to_vec();
    msg.push(0x80);
    while (msg.len() % 64) != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    let mut w = [0u32; 80];
    for chunk in msg.chunks_exact(64) {
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }

        let (mut a, mut b, mut c, mut d, mut e) = (h0, h1, h2, h3, h4);
        for (i, word) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A827999),
                20..=39 => (b ^ c ^ d, 0x6ED9EBA1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1BBCDC),
                _ => (b ^ c ^ d, 0xCA62C1D6),
            };
            let temp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(*word);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = temp;
        }
        h0 = h0.wrapping_add(a);
        h1 = h1.wrapping_add(b);
        h2 = h2.wrapping_add(c);
        h3 = h3.wrapping_add(d);
        h4 = h4.wrapping_add(e);
    }

    let mut out = [0u8; 20];
    out[0..4].copy_from_slice(&h0.to_be_bytes());
    out[4..8].copy_from_slice(&h1.to_be_bytes());
    out[8..12].copy_from_slice(&h2.to_be_bytes());
    out[12..16].copy_from_slice(&h3.to_be_bytes());
    out[16..20].copy_from_slice(&h4.to_be_bytes());
    out
}

fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = if chunk.len() > 1 { chunk[1] as u32 } else { 0 };
        let b2 = if chunk.len() > 2 { chunk[2] as u32 } else { 0 };
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        if chunk.len() > 1 {
            out.push(TABLE[((triple >> 6) & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
        if chunk.len() > 2 {
            out.push(TABLE[(triple & 0x3f) as usize] as char);
        } else {
            out.push('=');
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rfc6455_accept_vector_matches() {
        assert_eq!(
            compute_ws_accept("dGhlIHNhbXBsZSBub25jZQ=="),
            "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
        );
    }
}
