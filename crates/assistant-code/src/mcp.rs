use std::collections::{BTreeMap, VecDeque};
use std::fs::{self, File};
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use assistant_policy::{
    CodingPolicy, CommandDecision, PathOp, PathVerdict, evaluate_command, evaluate_path,
    resolve_canonical_path, resolve_home_dir,
};
use serde::Serialize;
use serde::ser::{SerializeMap, Serializer};
use serde_json::{Value, json};

struct OrderedProperties(Vec<(&'static str, Value)>);

impl Serialize for OrderedProperties {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(self.0.len()))?;
        for (k, v) in &self.0 {
            map.serialize_entry(k, v)?;
        }
        map.end()
    }
}

struct ToolInputSchema {
    properties: OrderedProperties,
    required: Vec<&'static str>,
}

impl Serialize for ToolInputSchema {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        let mut map = serializer.serialize_map(Some(4))?;
        map.serialize_entry("type", "object")?;
        map.serialize_entry("properties", &self.properties)?;
        map.serialize_entry("required", &self.required)?;
        map.serialize_entry("additionalProperties", &false)?;
        map.end()
    }
}

#[derive(Serialize)]
struct ToolDef {
    name: &'static str,
    description: &'static str,
    #[serde(rename = "inputSchema")]
    input_schema: ToolInputSchema,
}

use crate::sandbox::{
    BWRAP_BINARY, RunRequest, build_bwrap_args, build_sanitized_env, detect_foreground_dev_server,
    execute_command, sandbox_cache_dir,
};

const MCP_PROTOCOL_VERSION: &str = "2024-11-05";
const DEFAULT_MAX_READ_LINES: usize = 500;
const MAX_READ_BYTES: usize = 256 * 1024;
const DEFAULT_MAX_GLOB_RESULTS: usize = 200;
const DEFAULT_MAX_GREP_MATCHES: usize = 100;
const DEFAULT_BG_TAIL_LINES: usize = 100;
const MAX_BG_LOG_BYTES: usize = 512 * 1024;
const MAX_DIFF_CHARS: usize = 16_000;
const MAX_REGEX_STEPS: usize = 50_000;
const DEFAULT_IGNORE_DIRS: &[&str] = &[".git", "node_modules", "target", ".venv", "__pycache__"];

static TMP_COUNTER: AtomicU64 = AtomicU64::new(0);
static PROC_COUNTER: AtomicU64 = AtomicU64::new(1);

// ---------------------------------------------------------------------------
// Pure-Rust SHA-256 (FIPS 180-4)
// ---------------------------------------------------------------------------

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

pub fn sha256_hex(data: &[u8]) -> String {
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];
    let bit_len = (data.len() as u64) * 8;
    let mut msg = data.to_vec();
    msg.push(0x80);
    while (msg.len() % 64) != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    let mut w = [0u32; 64];
    for chunk in msg.chunks_exact(64) {
        for (i, slot) in w.iter_mut().take(16).enumerate() {
            let j = i * 4;
            *slot = u32::from_be_bytes([chunk[j], chunk[j + 1], chunk[j + 2], chunk[j + 3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }

        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh] = h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = hh
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(SHA256_K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);

            hh = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
        h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g);
        h[7] = h[7].wrapping_add(hh);
    }

    let mut out = String::with_capacity(64);
    for word in h {
        out.push_str(&format!("{word:08x}"));
    }
    out
}

// ---------------------------------------------------------------------------
// Unified diff generator (compact context diff with bounded output)
// ---------------------------------------------------------------------------

fn unified_diff(old: &str, new: &str, path_label: &str) -> String {
    if old == new {
        return String::new();
    }
    let old_lines: Vec<&str> = old.lines().collect();
    let new_lines: Vec<&str> = new.lines().collect();

    // Trim shared prefix and suffix for fast, clean diff generation.
    let mut prefix = 0usize;
    while prefix < old_lines.len()
        && prefix < new_lines.len()
        && old_lines[prefix] == new_lines[prefix]
    {
        prefix += 1;
    }
    let mut old_end = old_lines.len();
    let mut new_end = new_lines.len();
    while old_end > prefix && new_end > prefix && old_lines[old_end - 1] == new_lines[new_end - 1] {
        old_end -= 1;
        new_end -= 1;
    }

    let ctx = 3usize;
    let hunk_old_start = prefix.saturating_sub(ctx);
    let hunk_new_start = prefix.saturating_sub(ctx);
    let hunk_old_end = (old_end + ctx).min(old_lines.len());
    let hunk_new_end = (new_end + ctx).min(new_lines.len());

    let old_count = hunk_old_end - hunk_old_start;
    let new_count = hunk_new_end - hunk_new_start;
    let header_old = if old_count == 0 {
        0
    } else {
        hunk_old_start + 1
    };
    let header_new = if new_count == 0 {
        0
    } else {
        hunk_new_start + 1
    };

    let mut out = String::new();
    out.push_str(&format!("--- a/{path_label}\n+++ b/{path_label}\n"));
    out.push_str(&format!(
        "@@ -{header_old},{old_count} +{header_new},{new_count} @@\n"
    ));

    for line in &old_lines[hunk_old_start..prefix] {
        out.push(' ');
        out.push_str(line);
        out.push('\n');
    }
    for line in &old_lines[prefix..old_end] {
        out.push('-');
        out.push_str(line);
        out.push('\n');
    }
    for line in &new_lines[prefix..new_end] {
        out.push('+');
        out.push_str(line);
        out.push('\n');
    }
    for line in &old_lines[old_end..hunk_old_end] {
        out.push(' ');
        out.push_str(line);
        out.push('\n');
    }

    if out.len() > MAX_DIFF_CHARS {
        let mut end = MAX_DIFF_CHARS;
        while !out.is_char_boundary(end) {
            end -= 1;
        }
        out.truncate(end);
        out.push_str("\n... [diff truncated]\n");
    }
    out
}

fn count_lines_changed(old: &str, new: &str) -> usize {
    if old == new {
        return 0;
    }
    let old_lines: Vec<&str> = old.lines().collect();
    let new_lines: Vec<&str> = new.lines().collect();
    let mut prefix = 0usize;
    while prefix < old_lines.len()
        && prefix < new_lines.len()
        && old_lines[prefix] == new_lines[prefix]
    {
        prefix += 1;
    }
    let mut old_end = old_lines.len();
    let mut new_end = new_lines.len();
    while old_end > prefix && new_end > prefix && old_lines[old_end - 1] == new_lines[new_end - 1] {
        old_end -= 1;
        new_end -= 1;
    }
    (old_end - prefix).max(new_end - prefix)
}

// ---------------------------------------------------------------------------
// Atomic file write helper
// ---------------------------------------------------------------------------

fn atomic_write_bytes(target: &Path, data: &[u8]) -> io::Result<()> {
    let parent = target
        .parent()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "path has no parent dir"))?;
    fs::create_dir_all(parent)?;
    let seq = TMP_COUNTER.fetch_add(1, Ordering::Relaxed);
    let fname = target
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("file");
    let tmp_path = parent.join(format!(
        ".{fname}.assistant.{}.{seq}.tmp",
        std::process::id()
    ));
    let write_res = (|| -> io::Result<()> {
        let mut f = File::create(&tmp_path)?;
        f.write_all(data)?;
        f.sync_all()?;
        if let Ok(meta) = fs::metadata(target) {
            let _ = fs::set_permissions(&tmp_path, meta.permissions());
        }
        Ok(())
    })();
    if let Err(err) = write_res {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }
    if let Err(err) = fs::rename(&tmp_path, target) {
        let _ = fs::remove_file(&tmp_path);
        return Err(err);
    }
    Ok(())
}

// ---------------------------------------------------------------------------
// Glob matching (supports `*`, `?`, `**`, `[abc]`, `{a,b}`)
// ---------------------------------------------------------------------------

fn expand_glob_braces(pattern: &str) -> Vec<String> {
    if let Some(open) = pattern.find('{')
        && let Some(rel_close) = pattern[open + 1..].find('}')
    {
        let close = open + 1 + rel_close;
        let prefix = &pattern[..open];
        let body = &pattern[open + 1..close];
        let suffix = &pattern[close + 1..];
        let mut out = Vec::new();
        for part in body.split(',') {
            let candidate = format!("{prefix}{part}{suffix}");
            out.extend(expand_glob_braces(&candidate));
        }
        return out;
    }
    vec![pattern.to_string()]
}

fn glob_match_segments(pat: &[char], txt: &[char]) -> bool {
    let (mut pi, mut ti) = (0usize, 0usize);
    let mut star_pi: Option<usize> = None;
    let mut star_ti = 0usize;

    while ti < txt.len() {
        if pi + 1 < pat.len() && pat[pi] == '*' && pat[pi + 1] == '*' {
            // `**/` matches zero or more directories.
            while pi < pat.len() && pat[pi] == '*' {
                pi += 1;
            }
            if pi < pat.len() && pat[pi] == '/' {
                // Match zero segments first.
                if glob_match_segments(&pat[pi + 1..], &txt[ti..]) {
                    return true;
                }
                // Otherwise advance until next '/'.
                let mut next = ti;
                while next < txt.len() {
                    if txt[next] == '/' && glob_match_segments(&pat[pi + 1..], &txt[next + 1..]) {
                        return true;
                    }
                    next += 1;
                }
                return false;
            }
            // Trailing `**` matches everything remaining.
            if pi == pat.len() {
                return true;
            }
            let mut next = ti;
            while next <= txt.len() {
                if glob_match_segments(&pat[pi..], &txt[next..]) {
                    return true;
                }
                next += 1;
            }
            return false;
        }
        if pi < pat.len() && pat[pi] == '?' && txt[ti] != '/' {
            pi += 1;
            ti += 1;
        } else if pi < pat.len() && pat[pi] == '*' {
            star_pi = Some(pi);
            star_ti = ti;
            pi += 1;
        } else if pi < pat.len() && pat[pi] == '[' {
            if let Some((matched, next_pi)) = match_char_class(&pat[pi..], txt[ti])
                && matched
                && txt[ti] != '/'
            {
                pi += next_pi;
                ti += 1;
            } else if let Some(sp) = star_pi
                && txt[star_ti] != '/'
            {
                star_ti += 1;
                ti = star_ti;
                pi = sp + 1;
            } else {
                return false;
            }
        } else if pi < pat.len() && pat[pi] == txt[ti] {
            pi += 1;
            ti += 1;
        } else if let Some(sp) = star_pi
            && txt[star_ti] != '/'
        {
            star_ti += 1;
            ti = star_ti;
            pi = sp + 1;
        } else {
            return false;
        }
    }

    while pi < pat.len() {
        if pat[pi] == '*' {
            pi += 1;
        } else if pi + 1 < pat.len() && pat[pi] == '/' && pat[pi + 1] == '*' {
            pi += 2;
        } else {
            break;
        }
    }
    pi == pat.len()
}

fn match_char_class(pat: &[char], ch: char) -> Option<(bool, usize)> {
    let mut i = 1;
    if i >= pat.len() {
        return None;
    }
    let negate = pat[i] == '!' || pat[i] == '^';
    if negate {
        i += 1;
    }
    let mut matched = false;
    while i < pat.len() && pat[i] != ']' {
        if i + 2 < pat.len() && pat[i + 1] == '-' && pat[i + 2] != ']' {
            if ch >= pat[i] && ch <= pat[i + 2] {
                matched = true;
            }
            i += 3;
        } else {
            if ch == pat[i] {
                matched = true;
            }
            i += 1;
        }
    }
    if i < pat.len() && pat[i] == ']' {
        Some((if negate { !matched } else { matched }, i + 1))
    } else {
        None
    }
}

fn matches_glob(pattern: &str, rel_path: &str) -> bool {
    let expanded = expand_glob_braces(pattern);
    let txt: Vec<char> = rel_path.chars().collect();
    let basename = rel_path.rsplit('/').next().unwrap_or(rel_path);
    let base_chars: Vec<char> = basename.chars().collect();
    for pat_str in expanded {
        let p_chars: Vec<char> = pat_str.chars().collect();
        if pat_str.contains('/') {
            if glob_match_segments(&p_chars, &txt) {
                return true;
            }
        } else if glob_match_segments(&p_chars, &base_chars) || glob_match_segments(&p_chars, &txt)
        {
            return true;
        }
    }
    false
}

fn should_skip_dir(name: &str, pattern: Option<&str>) -> bool {
    if let Some(pat) = pattern
        && pat.contains(name)
    {
        return false;
    }
    DEFAULT_IGNORE_DIRS.contains(&name)
}

fn walk_files(root: &Path, filter_hint: Option<&str>, out: &mut Vec<PathBuf>, limit: usize) {
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        let mut children: Vec<PathBuf> = entries.filter_map(|e| e.ok().map(|x| x.path())).collect();
        children.sort();
        for child in children {
            if out.len() >= limit {
                return;
            }
            let Ok(meta) = fs::symlink_metadata(&child) else {
                continue;
            };
            if meta.file_type().is_symlink() {
                continue;
            }
            if meta.is_dir() {
                let name = child.file_name().and_then(|n| n.to_str()).unwrap_or("");
                if !should_skip_dir(name, filter_hint) {
                    stack.push(child);
                }
            } else if meta.is_file() {
                out.push(child);
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Lightweight pure-Rust regex matcher (for code_grep)
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
enum RegexNode {
    Literal(char),
    Any,
    Class {
        items: Vec<ClassItem>,
        negated: bool,
    },
    AnchorStart,
    AnchorEnd,
    Seq(Vec<RegexNode>),
    Alt(Vec<RegexNode>),
    Repeat {
        inner: Box<RegexNode>,
        min: usize,
        max: Option<usize>,
    },
}

#[derive(Clone, Debug)]
enum ClassItem {
    Single(char),
    Range(char, char),
    Digit,
    Word,
    Space,
    NotDigit,
    NotWord,
    NotSpace,
}

impl ClassItem {
    fn matches(&self, ch: char) -> bool {
        match self {
            ClassItem::Single(c) => ch == *c,
            ClassItem::Range(a, b) => ch >= *a && ch <= *b,
            ClassItem::Digit => ch.is_ascii_digit(),
            ClassItem::Word => ch.is_ascii_alphanumeric() || ch == '_',
            ClassItem::Space => ch.is_whitespace(),
            ClassItem::NotDigit => !ch.is_ascii_digit(),
            ClassItem::NotWord => !(ch.is_ascii_alphanumeric() || ch == '_'),
            ClassItem::NotSpace => !ch.is_whitespace(),
        }
    }
}

struct RegexParser<'a> {
    chars: &'a [char],
    pos: usize,
}

impl<'a> RegexParser<'a> {
    fn parse(pattern: &str) -> Result<RegexNode, String> {
        let chars: Vec<char> = pattern.chars().collect();
        let mut p = RegexParser {
            chars: &chars,
            pos: 0,
        };
        let node = p.parse_alt()?;
        if p.pos < p.chars.len() {
            return Err(format!(
                "Unexpected token '{}' at position {}",
                p.chars[p.pos], p.pos
            ));
        }
        Ok(node)
    }

    fn peek(&self) -> Option<char> {
        self.chars.get(self.pos).copied()
    }

    fn parse_alt(&mut self) -> Result<RegexNode, String> {
        let mut branches = vec![self.parse_seq()?];
        while self.peek() == Some('|') {
            self.pos += 1;
            branches.push(self.parse_seq()?);
        }
        if branches.len() == 1 {
            Ok(branches.remove(0))
        } else {
            Ok(RegexNode::Alt(branches))
        }
    }

    fn parse_seq(&mut self) -> Result<RegexNode, String> {
        let mut items = Vec::new();
        while let Some(ch) = self.peek() {
            if ch == '|' || ch == ')' {
                break;
            }
            let atom = self.parse_atom()?;
            let repeated = self.parse_quantifier(atom);
            items.push(repeated);
        }
        Ok(RegexNode::Seq(items))
    }

    fn parse_quantifier(&mut self, atom: RegexNode) -> RegexNode {
        match self.peek() {
            Some('*') => {
                self.pos += 1;
                RegexNode::Repeat {
                    inner: Box::new(atom),
                    min: 0,
                    max: None,
                }
            }
            Some('+') => {
                self.pos += 1;
                RegexNode::Repeat {
                    inner: Box::new(atom),
                    min: 1,
                    max: None,
                }
            }
            Some('?') => {
                self.pos += 1;
                RegexNode::Repeat {
                    inner: Box::new(atom),
                    min: 0,
                    max: Some(1),
                }
            }
            _ => atom,
        }
    }

    fn parse_atom(&mut self) -> Result<RegexNode, String> {
        let ch = self.chars[self.pos];
        self.pos += 1;
        match ch {
            '.' => Ok(RegexNode::Any),
            '^' => Ok(RegexNode::AnchorStart),
            '$' => Ok(RegexNode::AnchorEnd),
            '(' => {
                let node = self.parse_alt()?;
                if self.peek() != Some(')') {
                    return Err("Unclosed '(' in regex".to_string());
                }
                self.pos += 1;
                Ok(node)
            }
            '[' => self.parse_class(),
            '\\' => {
                let esc = *self
                    .chars
                    .get(self.pos)
                    .ok_or_else(|| "Trailing backslash in regex".to_string())?;
                self.pos += 1;
                Ok(match esc {
                    'd' => RegexNode::Class {
                        items: vec![ClassItem::Digit],
                        negated: false,
                    },
                    'D' => RegexNode::Class {
                        items: vec![ClassItem::NotDigit],
                        negated: false,
                    },
                    'w' => RegexNode::Class {
                        items: vec![ClassItem::Word],
                        negated: false,
                    },
                    'W' => RegexNode::Class {
                        items: vec![ClassItem::NotWord],
                        negated: false,
                    },
                    's' => RegexNode::Class {
                        items: vec![ClassItem::Space],
                        negated: false,
                    },
                    'S' => RegexNode::Class {
                        items: vec![ClassItem::NotSpace],
                        negated: false,
                    },
                    't' => RegexNode::Literal('\t'),
                    'n' => RegexNode::Literal('\n'),
                    other => RegexNode::Literal(other),
                })
            }
            other => Ok(RegexNode::Literal(other)),
        }
    }

    fn parse_class(&mut self) -> Result<RegexNode, String> {
        let negated = if self.peek() == Some('^') {
            self.pos += 1;
            true
        } else {
            false
        };
        let mut items = Vec::new();
        while let Some(ch) = self.peek() {
            if ch == ']' {
                self.pos += 1;
                return Ok(RegexNode::Class { items, negated });
            }
            self.pos += 1;
            if ch == '\\' {
                let esc = *self
                    .chars
                    .get(self.pos)
                    .ok_or_else(|| "Trailing backslash in char class".to_string())?;
                self.pos += 1;
                items.push(match esc {
                    'd' => ClassItem::Digit,
                    'D' => ClassItem::NotDigit,
                    'w' => ClassItem::Word,
                    'W' => ClassItem::NotWord,
                    's' => ClassItem::Space,
                    'S' => ClassItem::NotSpace,
                    other => ClassItem::Single(other),
                });
            } else if self.peek() == Some('-')
                && let Some(&end) = self.chars.get(self.pos + 1)
                && end != ']'
            {
                self.pos += 2;
                items.push(ClassItem::Range(ch, end));
            } else {
                items.push(ClassItem::Single(ch));
            }
        }
        Err("Unclosed '[' in regex".to_string())
    }
}

fn match_node(
    node: &RegexNode,
    text: &[char],
    pos: usize,
    steps: &mut usize,
    cont: &dyn Fn(usize, &mut usize) -> bool,
) -> bool {
    if *steps >= MAX_REGEX_STEPS {
        return false;
    }
    *steps += 1;
    match node {
        RegexNode::Literal(c) => {
            if pos < text.len() && text[pos] == *c {
                cont(pos + 1, steps)
            } else {
                false
            }
        }
        RegexNode::Any => {
            if pos < text.len() && text[pos] != '\n' {
                cont(pos + 1, steps)
            } else {
                false
            }
        }
        RegexNode::Class { items, negated } => {
            if pos < text.len() {
                let m = items.iter().any(|it| it.matches(text[pos]));
                let ok = if *negated { !m } else { m };
                if ok {
                    return cont(pos + 1, steps);
                }
            }
            false
        }
        RegexNode::AnchorStart => {
            if pos == 0 {
                cont(pos, steps)
            } else {
                false
            }
        }
        RegexNode::AnchorEnd => {
            if pos == text.len() {
                cont(pos, steps)
            } else {
                false
            }
        }
        RegexNode::Seq(nodes) => match_seq(nodes, text, pos, steps, cont),
        RegexNode::Alt(branches) => branches
            .iter()
            .any(|b| match_node(b, text, pos, steps, cont)),
        RegexNode::Repeat { inner, min, max } => {
            match_repeat(inner, *min, *max, 0, text, pos, steps, cont)
        }
    }
}

fn match_seq(
    nodes: &[RegexNode],
    text: &[char],
    pos: usize,
    steps: &mut usize,
    cont: &dyn Fn(usize, &mut usize) -> bool,
) -> bool {
    if nodes.is_empty() {
        return cont(pos, steps);
    }
    match_node(&nodes[0], text, pos, steps, &|next_pos, st| {
        match_seq(&nodes[1..], text, next_pos, st, cont)
    })
}

#[allow(clippy::too_many_arguments)]
fn match_repeat(
    inner: &RegexNode,
    min: usize,
    max: Option<usize>,
    count: usize,
    text: &[char],
    pos: usize,
    steps: &mut usize,
    cont: &dyn Fn(usize, &mut usize) -> bool,
) -> bool {
    if *steps >= MAX_REGEX_STEPS {
        return false;
    }
    if max.is_some_and(|m| count >= m) {
        return cont(pos, steps);
    }
    // Try matching one more occurrence greedily, guarding against zero-width infinite loops.
    let matched_more = match_node(inner, text, pos, steps, &|next_pos, st| {
        if next_pos == pos && count >= min {
            return false;
        }
        match_repeat(inner, min, max, count + 1, text, next_pos, st, cont)
    });
    if matched_more {
        return true;
    }
    if count >= min {
        cont(pos, steps)
    } else {
        false
    }
}

enum LineMatcher {
    Literal(String),
    Regex(RegexNode),
}

impl LineMatcher {
    fn compile(pattern: &str) -> Self {
        let has_meta = pattern.chars().any(|c| {
            matches!(
                c,
                '.' | '*' | '+' | '?' | '^' | '$' | '[' | ']' | '(' | ')' | '|' | '\\'
            )
        });
        if !has_meta {
            return Self::Literal(pattern.to_string());
        }
        match RegexParser::parse(pattern) {
            Ok(node) => Self::Regex(node),
            Err(_) => Self::Literal(pattern.to_string()),
        }
    }

    fn is_match(&self, line: &str) -> bool {
        match self {
            Self::Literal(needle) => line.contains(needle.as_str()),
            Self::Regex(node) => {
                let chars: Vec<char> = line.chars().collect();
                let mut steps = 0usize;
                for start in 0..=chars.len() {
                    if match_node(node, &chars, start, &mut steps, &|_, _| true) {
                        return true;
                    }
                    if steps >= MAX_REGEX_STEPS {
                        return false;
                    }
                }
                false
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Background process group manager (setsid + clean SIGTERM -> SIGKILL)
// ---------------------------------------------------------------------------

struct BgProcess {
    pid: u32,
    cwd: String,
    sandboxed: bool,
    child: Child,
    exit_code: Option<i32>,
    logs: Arc<Mutex<LogBuffer>>,
    _readers: Vec<thread::JoinHandle<()>>,
}

struct LogBuffer {
    bytes: VecDeque<u8>,
    truncated: bool,
}

impl LogBuffer {
    fn new() -> Self {
        Self {
            bytes: VecDeque::new(),
            truncated: false,
        }
    }

    fn push_slice(&mut self, chunk: &[u8]) {
        for &b in chunk {
            if self.bytes.len() >= MAX_BG_LOG_BYTES {
                self.bytes.pop_front();
                self.truncated = true;
            }
            self.bytes.push_back(b);
        }
    }

    fn to_string_lossy(&self) -> (String, bool) {
        let vec: Vec<u8> = self.bytes.iter().copied().collect();
        (String::from_utf8_lossy(&vec).to_string(), self.truncated)
    }

    fn tail_lines(&self, count: usize) -> (String, bool) {
        let (full, trunc) = self.to_string_lossy();
        let lines: Vec<&str> = full.lines().collect();
        if lines.len() <= count {
            (full, trunc)
        } else {
            let slice = &lines[lines.len() - count..];
            (slice.join("\n"), true)
        }
    }
}

fn spawn_log_reader<R: Read + Send + 'static>(
    mut reader: R,
    buf: Arc<Mutex<LogBuffer>>,
) -> thread::JoinHandle<()> {
    thread::spawn(move || {
        let mut chunk = [0u8; 4096];
        loop {
            match reader.read(&mut chunk) {
                Ok(0) => break,
                Ok(n) => {
                    if let Ok(mut guard) = buf.lock() {
                        guard.push_slice(&chunk[..n]);
                    }
                }
                Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
                Err(_) => break,
            }
        }
    })
}

fn kill_pgroup(child: &mut Child, grace_ms: u64) -> Option<i32> {
    if let Ok(Some(status)) = child.try_wait() {
        return status.code();
    }
    let pid = child.id() as libc::pid_t;
    unsafe {
        let _ = libc::kill(-pid, libc::SIGTERM);
    }
    let deadline = Instant::now() + Duration::from_millis(grace_ms);
    while Instant::now() < deadline {
        if let Ok(Some(status)) = child.try_wait() {
            return status.code();
        }
        thread::sleep(Duration::from_millis(25));
    }
    unsafe {
        let _ = libc::kill(-pid, libc::SIGKILL);
    }
    child.wait().ok().and_then(|s| s.code())
}

pub struct BgManager {
    procs: BTreeMap<String, BgProcess>,
}

impl BgManager {
    pub fn new() -> Self {
        Self {
            procs: BTreeMap::new(),
        }
    }

    pub fn start(
        &mut self,
        req: &RunRequest,
        ready_port: Option<u16>,
        ready_pattern: Option<&str>,
        ready_timeout_s: u64,
    ) -> Value {
        let cache_dir = sandbox_cache_dir(&req.repo_root);
        let _ = fs::create_dir_all(&cache_dir);
        for sub in ["npm", "pnpm", "uv", "pip"] {
            let _ = fs::create_dir_all(cache_dir.join(sub));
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
                return json!({
                    "ok": false,
                    "error": format!("Failed to spawn background process: {err}"),
                });
            }
        };

        let pid = child.id();
        let logs = Arc::new(Mutex::new(LogBuffer::new()));
        let mut readers = Vec::new();
        if let Some(stdout) = child.stdout.take() {
            readers.push(spawn_log_reader(stdout, Arc::clone(&logs)));
        }
        if let Some(stderr) = child.stderr.take() {
            readers.push(spawn_log_reader(stderr, Arc::clone(&logs)));
        }

        let proc_id = format!("bg-{}", PROC_COUNTER.fetch_add(1, Ordering::Relaxed));
        let mut ready = ready_port.is_none() && ready_pattern.is_none();
        let pat_matcher = ready_pattern.map(LineMatcher::compile);

        if !ready {
            let timeout = Duration::from_secs(ready_timeout_s.clamp(1, 120));
            let deadline = Instant::now() + timeout;
            while Instant::now() < deadline {
                if let Ok(Some(_)) = child.try_wait() {
                    break;
                }
                let port_ok = ready_port.is_some_and(|port| {
                    let addr = SocketAddr::from(([127, 0, 0, 1], port));
                    TcpStream::connect_timeout(&addr, Duration::from_millis(100)).is_ok()
                });
                let pat_ok = pat_matcher.as_ref().is_some_and(|m| {
                    logs.lock().ok().is_some_and(|g| {
                        let (txt, _) = g.to_string_lossy();
                        txt.lines().any(|l| m.is_match(l))
                    })
                });
                if port_ok || pat_ok {
                    ready = true;
                    break;
                }
                thread::sleep(Duration::from_millis(50));
            }
        }

        let exit_code = child.try_wait().ok().flatten().and_then(|s| s.code());
        let (tail, _) = logs
            .lock()
            .ok()
            .map(|g| g.tail_lines(30))
            .unwrap_or_default();

        self.procs.insert(
            proc_id.clone(),
            BgProcess {
                pid,
                cwd: req.cwd.display().to_string(),
                sandboxed: req.sandbox_enabled,
                child,
                exit_code,
                logs,
                _readers: readers,
            },
        );

        json!({
            "ok": exit_code.is_none() || ready,
            "proc_id": proc_id,
            "pid": pid,
            "cwd": req.cwd.display().to_string(),
            "ready": ready,
            "running": exit_code.is_none(),
            "exit_code": exit_code,
            "sandboxed": req.sandbox_enabled,
            "output_tail": tail,
        })
    }

    pub fn logs(&mut self, proc_id: &str, tail_lines: usize) -> Value {
        let Some(proc) = self.procs.get_mut(proc_id) else {
            return json!({
                "ok": false,
                "error": format!("Unknown background process id: {proc_id}"),
            });
        };
        if proc.exit_code.is_none()
            && let Ok(Some(status)) = proc.child.try_wait()
        {
            proc.exit_code = status.code();
        }
        let running = proc.exit_code.is_none();
        let (logs, truncated) = proc
            .logs
            .lock()
            .ok()
            .map(|g| g.tail_lines(tail_lines.clamp(1, 2000)))
            .unwrap_or_default();
        json!({
            "ok": true,
            "proc_id": proc_id,
            "pid": proc.pid,
            "cwd": proc.cwd,
            "running": running,
            "exit_code": proc.exit_code,
            "sandboxed": proc.sandboxed,
            "logs": logs,
            "truncated": truncated,
        })
    }

    pub fn stop(&mut self, proc_id: &str) -> Value {
        let Some(mut proc) = self.procs.remove(proc_id) else {
            return json!({
                "ok": false,
                "error": format!("Unknown background process id: {proc_id}"),
            });
        };
        let exit_code = if let Some(code) = proc.exit_code {
            Some(code)
        } else {
            kill_pgroup(&mut proc.child, 400)
        };
        json!({
            "ok": true,
            "proc_id": proc_id,
            "pid": proc.pid,
            "stopped": true,
            "exit_code": exit_code,
        })
    }

    pub fn stop_all(&mut self) {
        let ids: Vec<String> = self.procs.keys().cloned().collect();
        for id in ids {
            if let Some(mut proc) = self.procs.remove(&id)
                && proc.exit_code.is_none()
            {
                let _ = kill_pgroup(&mut proc.child, 250);
            }
        }
    }
}

impl Default for BgManager {
    fn default() -> Self {
        Self::new()
    }
}

impl Drop for BgManager {
    fn drop(&mut self) {
        self.stop_all();
    }
}

// ---------------------------------------------------------------------------
// MCP Server State & Tool Handlers
// ---------------------------------------------------------------------------

pub struct McpServer {
    policy_path: PathBuf,
    repo_root: PathBuf,
    home_dir: PathBuf,
    bg: BgManager,
}

impl McpServer {
    pub fn new(policy_path: PathBuf, repo_root: PathBuf, home_dir: PathBuf) -> Self {
        Self {
            policy_path,
            repo_root,
            home_dir,
            bg: BgManager::new(),
        }
    }

    fn load_policy(&self) -> Result<CodingPolicy, String> {
        CodingPolicy::load_from_path(&self.policy_path).map_err(|e| e.to_string())
    }

    fn active_workspace(&self, policy: &CodingPolicy) -> PathBuf {
        policy
            .active_workspace
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .map(|s| resolve_canonical_path(s, Some(&self.home_dir), &self.home_dir))
            .unwrap_or_else(|| self.home_dir.clone())
    }

    fn resolve_target(&self, policy: &CodingPolicy, raw_path: &str) -> PathBuf {
        let base = policy
            .active_workspace
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .map(|s| resolve_canonical_path(s, Some(&self.home_dir), &self.home_dir));
        resolve_canonical_path(raw_path, base.as_deref(), &self.home_dir)
    }

    fn check_path_allowed(
        &self,
        policy: &CodingPolicy,
        raw_path: &str,
        op: PathOp,
        approved_once: bool,
    ) -> Result<PathBuf, Value> {
        match evaluate_path(policy, raw_path, op, None, &self.home_dir) {
            PathVerdict::Allowed => Ok(self.resolve_target(policy, raw_path)),
            PathVerdict::Blocked { reason } => Err(json!({
                "ok": false,
                "blocked": true,
                "error": reason,
            })),
            PathVerdict::RequiresApproval { reason } => {
                if approved_once {
                    Ok(self.resolve_target(policy, raw_path))
                } else {
                    Err(json!({
                        "ok": false,
                        "requires_approval": true,
                        "error": reason,
                    }))
                }
            }
        }
    }

    fn check_command_allowed(
        &self,
        policy: &CodingPolicy,
        command: &str,
        cwd: &Path,
        approved_once: bool,
    ) -> Result<(), Value> {
        match evaluate_command(policy, command, cwd, &self.home_dir) {
            CommandDecision::Allow => Ok(()),
            CommandDecision::Block { reason } => Err(json!({
                "ok": false,
                "blocked": true,
                "error": reason,
            })),
            CommandDecision::RequireApproval {
                matched_commands,
                suggested_pattern,
            } => {
                if approved_once {
                    Ok(())
                } else {
                    Err(json!({
                        "ok": false,
                        "requires_approval": true,
                        "matched_commands": matched_commands,
                        "suggested_pattern": suggested_pattern,
                        "error": "Command requires explicit user approval.",
                    }))
                }
            }
        }
    }

    pub fn call_tool(&mut self, name: &str, args: &Value) -> Value {
        let policy = match self.load_policy() {
            Ok(p) => p,
            Err(err) => return json!({ "ok": false, "error": err }),
        };
        let approved_once = args
            .get("_approved_once")
            .and_then(Value::as_bool)
            .unwrap_or(false);

        match name {
            "code_mkdir" => self.tool_mkdir(&policy, args, approved_once),
            "code_read" => self.tool_read(&policy, args, approved_once),
            "code_edit" => self.tool_edit(&policy, args, approved_once),
            "code_write" => self.tool_write(&policy, args, approved_once),
            "code_glob" => self.tool_glob(&policy, args, approved_once),
            "code_grep" => self.tool_grep(&policy, args, approved_once),
            "code_run" => self.tool_run(&policy, args, approved_once),
            "code_bg_start" => self.tool_bg_start(&policy, args, approved_once),
            "code_bg_logs" => self.tool_bg_logs(args),
            "code_bg_stop" => self.tool_bg_stop(args),
            _ => json!({ "ok": false, "error": format!("Unknown tool: {name}") }),
        }
    }

    fn tool_mkdir(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(raw_path) = args.get("path").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'path'" });
        };
        let target = match self.check_path_allowed(policy, raw_path, PathOp::Write, approved_once) {
            Ok(p) => p,
            Err(err) => return err,
        };
        let created = !target.exists();
        if let Err(err) = fs::create_dir_all(&target) {
            return json!({
                "ok": false,
                "kind": "directory",
                "path": target.display().to_string(),
                "error": err.to_string(),
            });
        }
        json!({
            "ok": true,
            "kind": "directory",
            "path": target.display().to_string(),
            "created": created,
        })
    }

    fn tool_read(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(raw_path) = args.get("path").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'path'" });
        };
        let target = match self.check_path_allowed(policy, raw_path, PathOp::Read, approved_once) {
            Ok(p) => p,
            Err(err) => return err,
        };
        if !target.is_file() {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "error": "File does not exist",
            });
        }
        let raw_bytes = match fs::read(&target) {
            Ok(b) => b,
            Err(err) => {
                return json!({
                    "ok": false,
                    "kind": "file",
                    "path": target.display().to_string(),
                    "error": err.to_string(),
                });
            }
        };
        if raw_bytes.iter().take(4096).any(|&b| b == 0) {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "error": "Refusing to read binary file",
            });
        }
        let text = String::from_utf8_lossy(&raw_bytes);
        let lines: Vec<&str> = text.lines().collect();
        let total_lines = lines.len();
        let start_req = args
            .get("start_line")
            .and_then(Value::as_u64)
            .unwrap_or(1)
            .max(1) as usize;
        let end_req = args
            .get("end_line")
            .and_then(Value::as_u64)
            .map(|v| v as usize)
            .unwrap_or_else(|| start_req.saturating_add(DEFAULT_MAX_READ_LINES - 1));

        let start_line = start_req.min(total_lines.max(1));
        let max_end = start_line
            .saturating_add(DEFAULT_MAX_READ_LINES - 1)
            .min(total_lines);
        let end_line = if total_lines == 0 {
            0
        } else {
            end_req.max(start_line).min(max_end)
        };

        let mut content = String::new();
        let mut truncated = total_lines > end_line;
        if total_lines > 0 {
            for (idx, line) in lines.iter().enumerate().take(end_line).skip(start_line - 1) {
                let formatted = format!("{:>5}| {}\n", idx + 1, line);
                if content.len() + formatted.len() > MAX_READ_BYTES {
                    truncated = true;
                    break;
                }
                content.push_str(&formatted);
            }
        }
        json!({
            "ok": true,
            "kind": "file",
            "path": target.display().to_string(),
            "total_lines": total_lines,
            "start_line": if total_lines == 0 { 0 } else { start_line },
            "end_line": end_line,
            "content": content,
            "truncated": truncated,
        })
    }

    fn tool_edit(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(raw_path) = args.get("path").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'path'" });
        };
        let Some(old_str) = args.get("old_str").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'old_str'" });
        };
        let Some(new_str) = args.get("new_str").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'new_str'" });
        };
        let replace_all = args
            .get("replace_all")
            .and_then(Value::as_bool)
            .unwrap_or(false);

        if old_str.is_empty() {
            return json!({ "ok": false, "error": "old_str must not be empty" });
        }

        let target = match self.check_path_allowed(policy, raw_path, PathOp::Write, approved_once) {
            Ok(p) => p,
            Err(err) => return err,
        };
        if !target.is_file() {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "error": "File does not exist",
            });
        }

        let original = match fs::read_to_string(&target) {
            Ok(s) => s,
            Err(err) => {
                return json!({
                    "ok": false,
                    "kind": "file",
                    "path": target.display().to_string(),
                    "error": err.to_string(),
                });
            }
        };

        let count = original.matches(old_str).count();
        if count == 0 {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "error": "old_str not found in file",
            });
        }
        if count > 1 && !replace_all {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "occurrences": count,
                "error": format!("old_str is ambiguous ({count} matches); provide more context or set replace_all=true"),
            });
        }

        let updated = if replace_all {
            original.replace(old_str, new_str)
        } else {
            original.replacen(old_str, new_str, 1)
        };
        let replacements = if replace_all { count } else { 1 };

        if let Err(err) = atomic_write_bytes(&target, updated.as_bytes()) {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "error": err.to_string(),
            });
        }

        let label = target
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("file");
        let diff = unified_diff(&original, &updated, label);
        let lines_changed = count_lines_changed(&original, &updated);
        let sha = sha256_hex(updated.as_bytes());

        json!({
            "ok": true,
            "kind": "file",
            "path": target.display().to_string(),
            "replacements": replacements,
            "lines_changed": lines_changed,
            "diff": diff,
            "sha256_after": sha,
        })
    }

    fn tool_write(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(raw_path) = args.get("path").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'path'" });
        };
        let Some(content) = args.get("content").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'content'" });
        };
        let target = match self.check_path_allowed(policy, raw_path, PathOp::Write, approved_once) {
            Ok(p) => p,
            Err(err) => return err,
        };
        let created = !target.exists();
        let original = if created {
            String::new()
        } else {
            fs::read_to_string(&target).unwrap_or_default()
        };

        if let Err(err) = atomic_write_bytes(&target, content.as_bytes()) {
            return json!({
                "ok": false,
                "kind": "file",
                "path": target.display().to_string(),
                "error": err.to_string(),
            });
        }

        let label = target
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("file");
        let diff = unified_diff(&original, content, label);
        let sha = sha256_hex(content.as_bytes());

        json!({
            "ok": true,
            "kind": "file",
            "path": target.display().to_string(),
            "created": created,
            "bytes_written": content.len(),
            "diff": diff,
            "sha256_after": sha,
        })
    }

    fn tool_glob(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(pattern) = args.get("pattern").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'pattern'" });
        };
        let cwd_raw = args.get("cwd").and_then(Value::as_str);
        let cwd = if let Some(raw) = cwd_raw {
            match self.check_path_allowed(policy, raw, PathOp::Read, approved_once) {
                Ok(p) => p,
                Err(err) => return err,
            }
        } else {
            let ws = self.active_workspace(policy);
            match self.check_path_allowed(
                policy,
                &ws.to_string_lossy(),
                PathOp::Read,
                approved_once,
            ) {
                Ok(p) => p,
                Err(err) => return err,
            }
        };
        if !cwd.is_dir() {
            return json!({
                "ok": false,
                "cwd": cwd.display().to_string(),
                "error": "Directory does not exist",
            });
        }

        let max_results = args
            .get("max_results")
            .and_then(Value::as_u64)
            .map(|v| (v as usize).clamp(1, 2000))
            .unwrap_or(DEFAULT_MAX_GLOB_RESULTS);

        let mut files = Vec::new();
        walk_files(&cwd, Some(pattern), &mut files, 50_000);
        let mut matches = Vec::new();
        let mut truncated = false;
        for f in files {
            let rel = f
                .strip_prefix(&cwd)
                .unwrap_or(&f)
                .to_string_lossy()
                .replace('\\', "/");
            if matches_glob(pattern, &rel) {
                if matches.len() >= max_results {
                    truncated = true;
                    break;
                }
                matches.push(rel);
            }
        }
        matches.sort();
        json!({
            "ok": true,
            "cwd": cwd.display().to_string(),
            "matches": matches,
            "truncated": truncated,
        })
    }

    fn tool_grep(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(pattern) = args.get("pattern").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'pattern'" });
        };
        if pattern.is_empty() {
            return json!({ "ok": false, "error": "pattern must not be empty" });
        }
        let cwd_raw = args.get("cwd").and_then(Value::as_str);
        let cwd = if let Some(raw) = cwd_raw {
            match self.check_path_allowed(policy, raw, PathOp::Read, approved_once) {
                Ok(p) => p,
                Err(err) => return err,
            }
        } else {
            let ws = self.active_workspace(policy);
            match self.check_path_allowed(
                policy,
                &ws.to_string_lossy(),
                PathOp::Read,
                approved_once,
            ) {
                Ok(p) => p,
                Err(err) => return err,
            }
        };
        if !cwd.is_dir() {
            return json!({
                "ok": false,
                "cwd": cwd.display().to_string(),
                "error": "Directory does not exist",
            });
        }
        let glob_filter = args.get("glob").and_then(Value::as_str);
        let max_matches = args
            .get("max_matches")
            .and_then(Value::as_u64)
            .map(|v| (v as usize).clamp(1, 1000))
            .unwrap_or(DEFAULT_MAX_GREP_MATCHES);

        let matcher = LineMatcher::compile(pattern);
        let mut files = Vec::new();
        walk_files(&cwd, glob_filter, &mut files, 50_000);
        let mut matches = Vec::new();
        let mut truncated = false;

        'outer: for f in files {
            let rel = f
                .strip_prefix(&cwd)
                .unwrap_or(&f)
                .to_string_lossy()
                .replace('\\', "/");
            if let Some(gf) = glob_filter
                && !matches_glob(gf, &rel)
            {
                continue;
            }
            if !evaluate_path(
                policy,
                &f.to_string_lossy(),
                PathOp::Read,
                None,
                &self.home_dir,
            )
            .is_allowed()
                && !approved_once
            {
                continue;
            }
            let Ok(bytes) = fs::read(&f) else {
                continue;
            };
            if bytes.len() > 2 * 1024 * 1024 || bytes.iter().take(4096).any(|&b| b == 0) {
                continue;
            }
            let text = String::from_utf8_lossy(&bytes);
            for (idx, line) in text.lines().enumerate() {
                if matcher.is_match(line) {
                    if matches.len() >= max_matches {
                        truncated = true;
                        break 'outer;
                    }
                    let clipped = if line.len() > 400 {
                        let mut end = 400;
                        while !line.is_char_boundary(end) {
                            end -= 1;
                        }
                        &line[..end]
                    } else {
                        line
                    };
                    matches.push(json!({
                        "path": rel,
                        "line": idx + 1,
                        "text": clipped,
                    }));
                }
            }
        }

        json!({
            "ok": true,
            "cwd": cwd.display().to_string(),
            "matches": matches,
            "truncated": truncated,
        })
    }

    fn build_code_run_request(
        &self,
        policy: &CodingPolicy,
        args: &Value,
        command: &str,
        cwd: PathBuf,
    ) -> RunRequest {
        let allow_network = args
            .get("allow_network")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let require_sandbox = args
            .get("_require_sandbox")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        let timeout_s = args
            .get("timeout_s")
            .and_then(Value::as_u64)
            .unwrap_or(60)
            .clamp(1, 600);
        let ws = self.active_workspace(policy);
        RunRequest {
            workspace: ws,
            cwd,
            command: command.to_string(),
            timeout_secs: timeout_s,
            sandbox_enabled: policy.sandbox_enabled || require_sandbox,
            network_enabled: policy.sandbox_network_enabled || allow_network,
            repo_root: self.repo_root.clone(),
            home_dir: self.home_dir.clone(),
            policy: policy.clone(),
        }
    }

    fn tool_run(&self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(command) = args.get("command").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'command'" });
        };
        let cwd_raw = args
            .get("cwd")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty());
        let cwd = match cwd_raw {
            Some(raw) => match self.check_path_allowed(policy, raw, PathOp::Read, approved_once) {
                Ok(p) => p,
                Err(err) => return err,
            },
            None => self.active_workspace(policy),
        };
        let cmd_check = self.check_command_allowed(policy, command, &cwd, approved_once);
        if let Err(ref err) = cmd_check
            && err.get("blocked").and_then(Value::as_bool) == Some(true)
        {
            return err.clone();
        }
        if let Some(matched) = detect_foreground_dev_server(command) {
            let msg = format!(
                "Foreground dev server '{matched}' cannot run in code_run because it blocks until timeout. Use coding__code_bg_start (with ready_port/ready_pattern) and stop it afterward with coding__code_bg_stop."
            );
            return json!({
                "ok": false,
                "exit_code": 2,
                "cwd": cwd.display().to_string(),
                "stdout": "",
                "stderr": msg,
                "duration_ms": 0,
                "truncated": false,
                "sandboxed": true,
                "hint": msg,
            });
        }
        if let Err(err) = cmd_check {
            return err;
        }
        let allow_network = args
            .get("allow_network")
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if allow_network && !policy.sandbox_network_enabled && !approved_once {
            return json!({
                "ok": false,
                "requires_approval": true,
                "error": "One-shot network access requires explicit user approval.",
            });
        }
        let req = self.build_code_run_request(policy, args, command, cwd);
        let res = execute_command(&req);
        serde_json::to_value(res).unwrap_or_else(|e| json!({ "ok": false, "error": e.to_string() }))
    }

    fn tool_bg_start(&mut self, policy: &CodingPolicy, args: &Value, approved_once: bool) -> Value {
        let Some(command) = args.get("command").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'command'" });
        };
        let cwd = match args.get("cwd").and_then(Value::as_str) {
            Some(raw) => match self.check_path_allowed(policy, raw, PathOp::Read, approved_once) {
                Ok(p) => p,
                Err(err) => return err,
            },
            None => self.active_workspace(policy),
        };
        if let Err(err) = self.check_command_allowed(policy, command, &cwd, approved_once) {
            return err;
        }
        let ready_port = args
            .get("ready_port")
            .and_then(Value::as_u64)
            .and_then(|v| u16::try_from(v).ok());
        let ready_pattern = args.get("ready_pattern").and_then(Value::as_str);
        let ready_timeout_s = args
            .get("ready_timeout_s")
            .and_then(Value::as_u64)
            .unwrap_or(20);
        let ws = self.active_workspace(policy);
        let req = RunRequest {
            workspace: ws,
            cwd,
            command: command.to_string(),
            timeout_secs: 600,
            sandbox_enabled: policy.sandbox_enabled,
            network_enabled: policy.sandbox_network_enabled,
            repo_root: self.repo_root.clone(),
            home_dir: self.home_dir.clone(),
            policy: policy.clone(),
        };
        self.bg
            .start(&req, ready_port, ready_pattern, ready_timeout_s)
    }

    fn tool_bg_logs(&mut self, args: &Value) -> Value {
        let Some(proc_id) = args.get("proc_id").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'proc_id'" });
        };
        let tail_lines = args
            .get("tail_lines")
            .and_then(Value::as_u64)
            .unwrap_or(DEFAULT_BG_TAIL_LINES as u64) as usize;
        self.bg.logs(proc_id, tail_lines)
    }

    fn tool_bg_stop(&mut self, args: &Value) -> Value {
        let Some(proc_id) = args.get("proc_id").and_then(Value::as_str) else {
            return json!({ "ok": false, "error": "Missing required string argument 'proc_id'" });
        };
        self.bg.stop(proc_id)
    }

    fn tool_defs() -> Vec<ToolDef> {
        vec![
            ToolDef {
                name: "code_mkdir",
                description: "Create a directory (including missing parents) inside the workspace after path-policy validation.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![(
                        "path",
                        json!({ "type": "string", "description": "Directory path (supports ~ and relative paths against active workspace)." }),
                    )]),
                    required: vec!["path"],
                },
            },
            ToolDef {
                name: "code_read",
                description: "Read a line-numbered slice of a text file inside the workspace. Required before code_edit on existing files (re-read after compaction). Do NOT use code_run with cat/head/tail.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "path",
                            json!({ "type": "string", "description": "File path to read (relative to workspace or absolute allowed path)." }),
                        ),
                        (
                            "start_line",
                            json!({ "type": "integer", "minimum": 1, "description": "1-based first line number to return (default 1)." }),
                        ),
                        (
                            "end_line",
                            json!({ "type": "integer", "minimum": 1, "description": "1-based inclusive last line number (capped at 500 lines per call)." }),
                        ),
                    ]),
                    required: vec!["path"],
                },
            },
            ToolDef {
                name: "code_edit",
                description: "Atomically apply an exact-match surgical replacement in an existing file. Precondition: read the file with code_read in this session. Fails if old_str is missing or ambiguous unless replace_all=true. Serialize edits—never call twice on the same file in one turn.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "path",
                            json!({ "type": "string", "description": "Existing file path to edit (relative to workspace or absolute allowed path)." }),
                        ),
                        (
                            "old_str",
                            json!({ "type": "string", "description": "Exact verbatim file text to replace without code_read line-number prefixes (e.g. '12 | '); non-empty, include context if ambiguous." }),
                        ),
                        (
                            "new_str",
                            json!({ "type": "string", "description": "Replacement text to write in place of old_str." }),
                        ),
                        (
                            "replace_all",
                            json!({ "type": "boolean", "description": "If true, replace all exact occurrences of old_str (default false)." }),
                        ),
                    ]),
                    required: vec!["path", "old_str", "new_str"],
                },
            },
            ToolDef {
                name: "code_write",
                description: "Atomically create a new file or intentionally overwrite a full file (creates missing parents). Prefer code_edit for modifying existing files.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "path",
                            json!({ "type": "string", "description": "Target file path to create or overwrite." }),
                        ),
                        (
                            "content",
                            json!({ "type": "string", "description": "Complete UTF-8 file contents to write atomically." }),
                        ),
                    ]),
                    required: vec!["path", "content"],
                },
            },
            ToolDef {
                name: "code_glob",
                description: "Fast workspace file discovery by glob pattern (skips .git, node_modules, target, .venv, __pycache__). Do NOT use code_run with find.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "pattern",
                            json!({ "type": "string", "description": "Glob pattern supporting *, ?, **, [abc], and {a,b} (e.g. 'src/**/*.ts')." }),
                        ),
                        (
                            "cwd",
                            json!({ "type": "string", "description": "Optional base directory to search (defaults to active workspace)." }),
                        ),
                        (
                            "max_results",
                            json!({ "type": "integer", "minimum": 1, "maximum": 2000, "description": "Maximum matching file paths to return (1..2000, default 200)." }),
                        ),
                    ]),
                    required: vec!["pattern"],
                },
            },
            ToolDef {
                name: "code_grep",
                description: "Fast literal or regex search across workspace files. Do NOT use code_run with grep/rg.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "pattern",
                            json!({ "type": "string", "description": "Non-empty literal substring or regular expression to match per line." }),
                        ),
                        (
                            "cwd",
                            json!({ "type": "string", "description": "Optional base directory to search (defaults to active workspace)." }),
                        ),
                        (
                            "glob",
                            json!({ "type": "string", "description": "Optional glob filter limiting which files are searched (e.g. '*.rs')." }),
                        ),
                        (
                            "max_matches",
                            json!({ "type": "integer", "minimum": 1, "maximum": 1000, "description": "Maximum line matches to return (1..1000, default 100)." }),
                        ),
                    ]),
                    required: vec!["pattern"],
                },
            },
            ToolDef {
                name: "code_run",
                description: "Run a short-lived shell command in the bwrap sandbox (tests, builds, linters, package managers). Omit cwd or pass '.' (avoid cd chains); pass non-interactive flags (--yes, -y) and avoid pagers. Do NOT use for reading/searching files or long-running servers (use code_bg_start).",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "command",
                            json!({ "type": "string", "description": "Short-lived shell command to run (use non-interactive flags; avoid pagers)." }),
                        ),
                        (
                            "cwd",
                            json!({ "type": "string", "description": "Optional working directory; omit or pass '.' to use active workspace." }),
                        ),
                        (
                            "timeout_s",
                            json!({ "type": "integer", "minimum": 1, "maximum": 600, "description": "Command timeout in seconds (1..600, default 60)." }),
                        ),
                        (
                            "allow_network",
                            json!({ "type": "boolean", "description": "Default false. Set true only when internet is needed while sandbox_network is off; triggers one-shot user approval even in turbo." }),
                        ),
                    ]),
                    required: vec!["command"],
                },
            },
            ToolDef {
                name: "code_bg_start",
                description: "Start a long-running server/watcher in its own process group, optionally waiting for ready_port or ready_pattern. Inspect code_bg_logs on failure/stall before retrying; stop temporary servers with code_bg_stop after verification.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "command",
                            json!({ "type": "string", "description": "Shell command for the long-running server or watcher." }),
                        ),
                        (
                            "cwd",
                            json!({ "type": "string", "description": "Optional working directory; omit or pass '.' to use active workspace." }),
                        ),
                        (
                            "ready_port",
                            json!({ "type": "integer", "minimum": 1, "maximum": 65535, "description": "Optional loopback TCP port on 127.0.0.1 to wait for before returning." }),
                        ),
                        (
                            "ready_pattern",
                            json!({ "type": "string", "description": "Optional literal/regex log line pattern indicating readiness." }),
                        ),
                        (
                            "ready_timeout_s",
                            json!({ "type": "integer", "minimum": 1, "maximum": 120, "description": "Seconds to wait for readiness (1..120, default 20)." }),
                        ),
                    ]),
                    required: vec!["command"],
                },
            },
            ToolDef {
                name: "code_bg_logs",
                description: "Read recent output lines from a background server/watcher started by code_bg_start. Inspect logs on startup failure or stall before retrying.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![
                        (
                            "proc_id",
                            json!({ "type": "string", "description": "Background process ID returned by code_bg_start (e.g. 'bg-1')." }),
                        ),
                        (
                            "tail_lines",
                            json!({ "type": "integer", "minimum": 1, "maximum": 2000, "description": "Number of recent log lines to return (1..2000, default 100)." }),
                        ),
                    ]),
                    required: vec!["proc_id"],
                },
            },
            ToolDef {
                name: "code_bg_stop",
                description: "Stop a background server/watcher process group cleanly (SIGTERM -> SIGKILL). Stop temporary servers after verification unless asked to keep them running.",
                input_schema: ToolInputSchema {
                    properties: OrderedProperties(vec![(
                        "proc_id",
                        json!({ "type": "string", "description": "Background process ID returned by code_bg_start (e.g. 'bg-1')." }),
                    )]),
                    required: vec!["proc_id"],
                },
            },
        ]
    }

    pub fn tool_definitions() -> Value {
        serde_json::to_value(Self::tool_defs()).unwrap_or_else(|_| json!([]))
    }

    pub fn handle_message_json(&mut self, msg: &Value) -> Option<String> {
        let method = msg.get("method").and_then(Value::as_str)?;
        if method == "tools/list" {
            let id_val = msg.get("id").cloned()?;
            #[derive(Serialize)]
            struct ToolsListResult {
                tools: Vec<ToolDef>,
            }
            #[derive(Serialize)]
            struct ToolsListResponse {
                jsonrpc: &'static str,
                id: Value,
                result: ToolsListResult,
            }
            let resp = ToolsListResponse {
                jsonrpc: "2.0",
                id: id_val,
                result: ToolsListResult {
                    tools: Self::tool_defs(),
                },
            };
            return serde_json::to_string(&resp).ok();
        }
        self.handle_message(msg).map(|resp| resp.to_string())
    }

    pub fn handle_message(&mut self, msg: &Value) -> Option<Value> {
        let id = msg.get("id").cloned();
        let method = msg.get("method").and_then(Value::as_str)?;
        let params = msg.get("params").cloned().unwrap_or_else(|| json!({}));

        // Notifications carry no `id` and expect no response.
        let id_val = id?;

        let response = match method {
            "initialize" => {
                let requested = params
                    .get("protocolVersion")
                    .and_then(Value::as_str)
                    .unwrap_or(MCP_PROTOCOL_VERSION);
                let version = if requested.is_empty() {
                    MCP_PROTOCOL_VERSION
                } else {
                    requested
                };
                json!({
                    "jsonrpc": "2.0",
                    "id": id_val,
                    "result": {
                        "protocolVersion": version,
                        "capabilities": {
                            "tools": { "listChanged": false }
                        },
                        "serverInfo": {
                            "name": "assistant-code",
                            "version": env!("CARGO_PKG_VERSION"),
                        }
                    }
                })
            }
            "ping" => json!({
                "jsonrpc": "2.0",
                "id": id_val,
                "result": {}
            }),
            "tools/list" => json!({
                "jsonrpc": "2.0",
                "id": id_val,
                "result": {
                    "tools": Self::tool_definitions()
                }
            }),
            "tools/call" => {
                let Some(name) = params.get("name").and_then(Value::as_str) else {
                    return Some(json!({
                        "jsonrpc": "2.0",
                        "id": id_val,
                        "error": { "code": -32602, "message": "Missing tool name" }
                    }));
                };
                let args = params
                    .get("arguments")
                    .cloned()
                    .unwrap_or_else(|| json!({}));
                let payload = self.call_tool(name, &args);
                let text = serde_json::to_string(&payload).unwrap_or_else(|e| {
                    format!("{{\"ok\":false,\"error\":\"serialization failed: {e}\"}}")
                });
                json!({
                    "jsonrpc": "2.0",
                    "id": id_val,
                    "result": {
                        "content": [{ "type": "text", "text": text }],
                        "isError": false
                    }
                })
            }
            _ => json!({
                "jsonrpc": "2.0",
                "id": id_val,
                "error": {
                    "code": -32601,
                    "message": format!("Method not found: {method}")
                }
            }),
        };

        Some(response)
    }
}

pub fn run_stdio_mcp(policy_path: PathBuf, repo_root: PathBuf) -> io::Result<()> {
    let home = resolve_home_dir();
    let mut server = McpServer::new(policy_path, repo_root, home);
    let stdin = io::stdin();
    let stdout = io::stdout();
    let mut reader = BufReader::new(stdin.lock());
    let mut writer = stdout.lock();
    let mut line = String::new();

    loop {
        line.clear();
        let n = reader.read_line(&mut line)?;
        if n == 0 {
            break;
        }
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let msg: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(err) => {
                let resp = json!({
                    "jsonrpc": "2.0",
                    "id": Value::Null,
                    "error": { "code": -32700, "message": format!("Parse error: {err}") }
                });
                writeln!(writer, "{resp}")?;
                writer.flush()?;
                continue;
            }
        };
        if let Some(resp) = server.handle_message_json(&msg) {
            writeln!(writer, "{resp}")?;
            writer.flush()?;
        }
    }

    server.bg.stop_all();
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    static TEST_COUNTER: AtomicU64 = AtomicU64::new(0);

    struct TestEnv {
        root: PathBuf,
        home: PathBuf,
        ws: PathBuf,
        policy_path: PathBuf,
    }

    impl TestEnv {
        fn new(label: &str) -> Self {
            let id = TEST_COUNTER.fetch_add(1, Ordering::Relaxed);
            let root = std::env::temp_dir().join(format!(
                "assistant-code-mcp-{label}-{}-{id}",
                std::process::id()
            ));
            let _ = fs::remove_dir_all(&root);
            let home = root.join("home");
            let ws = home.join("Desktop/proj");
            let runtime = root.join("runtime");
            fs::create_dir_all(&ws).unwrap();
            fs::create_dir_all(&runtime).unwrap();
            fs::create_dir_all(home.join(".ssh")).unwrap();

            let policy = CodingPolicy {
                allowed_directories: vec![home.join("Desktop").to_string_lossy().to_string()],
                protected_directories: vec![home.join(".ssh").to_string_lossy().to_string()],
                sandbox_enabled: false,
                active_workspace: Some(ws.to_string_lossy().to_string()),
                ..CodingPolicy::default()
            };
            let policy_path = runtime.join("coding_policy.json");
            fs::write(&policy_path, serde_json::to_string_pretty(&policy).unwrap()).unwrap();

            Self {
                root,
                home,
                ws,
                policy_path,
            }
        }

        fn server(&self) -> McpServer {
            McpServer::new(
                self.policy_path.clone(),
                self.root.clone(),
                self.home.clone(),
            )
        }
    }

    impl Drop for TestEnv {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    #[test]
    fn sha256_matches_standard_vector() {
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
    }

    #[test]
    fn mcp_initialize_list_and_call_roundtrip() {
        let env = TestEnv::new("rpc");
        let mut srv = env.server();

        let init = srv
            .handle_message(&json!({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": { "protocolVersion": "2024-11-05" }
            }))
            .unwrap();
        assert_eq!(init["result"]["serverInfo"]["name"], "assistant-code");

        // Notification yields no response.
        assert!(
            srv.handle_message(&json!({
                "jsonrpc": "2.0",
                "method": "notifications/initialized"
            }))
            .is_none()
        );

        let list = srv
            .handle_message(&json!({
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {}
            }))
            .unwrap();
        let names: Vec<&str> = list["result"]["tools"]
            .as_array()
            .unwrap()
            .iter()
            .map(|t| t["name"].as_str().unwrap())
            .collect();
        for expected in [
            "code_mkdir",
            "code_read",
            "code_edit",
            "code_write",
            "code_glob",
            "code_grep",
            "code_run",
            "code_bg_start",
            "code_bg_logs",
            "code_bg_stop",
        ] {
            assert!(names.contains(&expected), "missing tool {expected}");
        }

        let call = srv
            .handle_message(&json!({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "code_mkdir",
                    "arguments": { "path": "src/components" }
                }
            }))
            .unwrap();
        let text = call["result"]["content"][0]["text"].as_str().unwrap();
        let payload: Value = serde_json::from_str(text).unwrap();
        assert_eq!(payload["ok"], true);
        assert_eq!(payload["kind"], "directory");
        assert_eq!(payload["created"], true);
        assert!(env.ws.join("src/components").is_dir());
    }

    #[test]
    fn write_read_edit_and_ambiguity_checks() {
        let env = TestEnv::new("rw");
        let mut srv = env.server();

        let w = srv.call_tool(
            "code_write",
            &json!({
                "path": "app/hello.txt",
                "content": "alpha\nbeta\nalpha\n"
            }),
        );
        assert_eq!(w["ok"], true);
        assert_eq!(w["created"], true);
        assert_eq!(w["sha256_after"], sha256_hex(b"alpha\nbeta\nalpha\n"));
        assert!(w["diff"].as_str().unwrap().contains("+alpha"));

        let r = srv.call_tool(
            "code_read",
            &json!({ "path": "app/hello.txt", "start_line": 2, "end_line": 3 }),
        );
        assert_eq!(r["ok"], true);
        assert_eq!(r["total_lines"], 3);
        assert!(r["content"].as_str().unwrap().contains("2| beta"));

        // Missing old_str fails explicitly.
        let miss = srv.call_tool(
            "code_edit",
            &json!({ "path": "app/hello.txt", "old_str": "nope", "new_str": "x" }),
        );
        assert_eq!(miss["ok"], false);

        // Ambiguous match fails explicitly without replace_all.
        let amb = srv.call_tool(
            "code_edit",
            &json!({ "path": "app/hello.txt", "old_str": "alpha", "new_str": "gamma" }),
        );
        assert_eq!(amb["ok"], false);
        assert_eq!(amb["occurrences"], 2);

        // replace_all succeeds atomically.
        let ok_edit = srv.call_tool(
            "code_edit",
            &json!({
                "path": "app/hello.txt",
                "old_str": "alpha",
                "new_str": "gamma",
                "replace_all": true
            }),
        );
        assert_eq!(ok_edit["ok"], true);
        assert_eq!(ok_edit["replacements"], 2);
        assert_eq!(
            fs::read_to_string(env.ws.join("app/hello.txt")).unwrap(),
            "gamma\nbeta\ngamma\n"
        );
    }

    #[test]
    fn glob_and_grep_skip_ignored_dirs_and_match_regex() {
        let env = TestEnv::new("search");
        let mut srv = env.server();

        fs::create_dir_all(env.ws.join("src")).unwrap();
        fs::create_dir_all(env.ws.join("node_modules/pkg")).unwrap();
        fs::write(env.ws.join("src/main.ts"), "export const sum = 42;\n").unwrap();
        fs::write(env.ws.join("src/util.rs"), "fn helper() -> i32 { 7 }\n").unwrap();
        fs::write(
            env.ws.join("node_modules/pkg/index.ts"),
            "export const sum = 0;\n",
        )
        .unwrap();

        let glob_res = srv.call_tool("code_glob", &json!({ "pattern": "**/*.ts" }));
        assert_eq!(glob_res["ok"], true);
        let matches = glob_res["matches"].as_array().unwrap();
        assert_eq!(matches.len(), 1);
        assert_eq!(matches[0], "src/main.ts");

        let grep_res = srv.call_tool(
            "code_grep",
            &json!({ "pattern": "sum\\s*=\\s*\\d+", "glob": "*.ts" }),
        );
        assert_eq!(grep_res["ok"], true);
        let gmatches = grep_res["matches"].as_array().unwrap();
        assert_eq!(gmatches.len(), 1);
        assert_eq!(gmatches[0]["path"], "src/main.ts");
        assert_eq!(gmatches[0]["line"], 1);
    }

    #[test]
    fn protected_paths_and_blocked_commands_denied() {
        let env = TestEnv::new("prot");
        let mut srv = env.server();

        let w = srv.call_tool(
            "code_write",
            &json!({ "path": "~/.ssh/id_rsa", "content": "bad", "_approved_once": true }),
        );
        assert_eq!(w["ok"], false);
        assert_eq!(w["blocked"], true);

        let r = srv.call_tool(
            "code_run",
            &json!({ "command": "sudo id", "_approved_once": true }),
        );
        assert_eq!(r["ok"], false);
        assert_eq!(r["blocked"], true);
    }

    #[test]
    fn bg_start_logs_stop_cleans_up_process_group() {
        let env = TestEnv::new("bg");
        let mut srv = env.server();

        // Pick an ephemeral free port on 127.0.0.1.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        drop(listener);

        let started = srv.call_tool(
            "code_bg_start",
            &json!({
                "command": "echo READY_MARKER && sleep 30",
                "ready_pattern": "READY_MARKER",
                "ready_timeout_s": 5,
                "_approved_once": true
            }),
        );
        assert_eq!(started["ok"], true, "got {started}");
        assert_eq!(started["ready"], true);
        let proc_id = started["proc_id"].as_str().unwrap().to_string();
        let pid = started["pid"].as_u64().unwrap() as i32;

        let logs = srv.call_tool(
            "code_bg_logs",
            &json!({ "proc_id": proc_id, "tail_lines": 10 }),
        );
        assert_eq!(logs["ok"], true);
        assert!(logs["logs"].as_str().unwrap().contains("READY_MARKER"));

        let stopped = srv.call_tool("code_bg_stop", &json!({ "proc_id": proc_id }));
        assert_eq!(stopped["ok"], true);
        assert_eq!(stopped["stopped"], true);

        // Give kernel a brief moment to reap the process group.
        thread::sleep(Duration::from_millis(50));
        let alive = unsafe { libc::kill(-pid, 0) } == 0;
        assert!(!alive, "process group {pid} still alive after stop");
        let _ = port;
    }

    #[test]
    fn code_run_allow_network_per_invocation_and_offline_hint() {
        let env = TestEnv::new("net");
        let mut policy = CodingPolicy::load_from_path(&env.policy_path).unwrap();
        policy.sandbox_network_enabled = false;
        let policy_json = serde_json::to_string_pretty(&policy).unwrap();
        fs::write(&env.policy_path, &policy_json).unwrap();
        let before_bytes = fs::read(&env.policy_path).unwrap();

        let defs = McpServer::tool_definitions();
        let code_run_def = defs
            .as_array()
            .unwrap()
            .iter()
            .find(|t| t["name"] == "code_run")
            .unwrap();
        assert_eq!(
            code_run_def["inputSchema"]["properties"]["allow_network"]["type"],
            "boolean"
        );

        let mut srv = env.server();
        let mut bwrap_policy = policy.clone();
        bwrap_policy.sandbox_enabled = true;
        let dummy_env =
            build_sanitized_env(vec![], &env.home, &sandbox_cache_dir(&env.root), true, false);

        let req_default = srv.build_code_run_request(&bwrap_policy, &json!({}), "echo hi", env.ws.clone());
        assert!(!req_default.network_enabled);
        let args_default: Vec<String> = build_bwrap_args(&req_default, &dummy_env)
            .into_iter()
            .map(|a| a.to_string_lossy().to_string())
            .collect();
        assert!(args_default.contains(&"--unshare-net".to_string()));
        assert!(!args_default.contains(&"--share-net".to_string()));

        let req_allow = srv.build_code_run_request(
            &bwrap_policy,
            &json!({ "allow_network": true }),
            "echo hi",
            env.ws.clone(),
        );
        assert!(req_allow.network_enabled);
        let args_allow: Vec<String> = build_bwrap_args(&req_allow, &dummy_env)
            .into_iter()
            .map(|a| a.to_string_lossy().to_string())
            .collect();
        assert!(!args_allow.contains(&"--unshare-net".to_string()));
        assert!(args_allow.contains(&"--share-net".to_string()));

        // Without _approved_once, allow_network=true fails closed requiring approval.
        let unapproved = srv.call_tool(
            "code_run",
            &json!({ "command": "echo hi", "allow_network": true }),
        );
        assert_eq!(unapproved["ok"], false);
        assert_eq!(unapproved["requires_approval"], true);

        // With _approved_once=true, executes without mutating coding_policy.json.
        let approved = srv.call_tool(
            "code_run",
            &json!({
                "command": "echo NET_OK",
                "allow_network": true,
                "_approved_once": true
            }),
        );
        assert_eq!(approved["ok"], true, "got {approved}");
        assert!(approved["stdout"].as_str().unwrap().contains("NET_OK"));
        assert_eq!(fs::read(&env.policy_path).unwrap(), before_bytes);

        // Non-zero exit with offline DNS error while network is disabled includes self-correcting hint.
        let offline_fail = srv.call_tool(
            "code_run",
            &json!({
                "command": "echo 'getaddrinfo EAI_AGAIN registry.npmjs.org' >&2; exit 1",
                "_approved_once": true
            }),
        );
        assert_eq!(offline_fail["ok"], false);
        assert_eq!(
            offline_fail["hint"],
            "Sandbox network is disabled. Retry coding__code_run with allow_network=true to request one-time user approval."
        );
        assert_eq!(fs::read(&env.policy_path).unwrap(), before_bytes);
    }

    #[test]
    fn code_run_rejects_foreground_dev_server_immediately() {
        let env = TestEnv::new("fgdev");
        let mut srv = env.server();

        let started = Instant::now();
        let res = srv.call_tool("code_run", &json!({ "command": "npm run dev" }));
        assert!(
            started.elapsed() < Duration::from_millis(200),
            "expected instant rejection, took {:?}",
            started.elapsed()
        );
        assert_eq!(res["ok"], false, "got {res}");
        assert_eq!(res["exit_code"], 2);
        assert_eq!(res["duration_ms"], 0);
        assert_eq!(res["sandboxed"], true);
        let hint = res["hint"].as_str().unwrap_or("");
        assert!(hint.contains("coding__code_bg_start"), "got hint: {hint}");
        assert!(hint.contains("coding__code_bg_stop"), "got hint: {hint}");
        assert!(hint.contains("npm run dev"), "got hint: {hint}");
        assert_eq!(res["stderr"].as_str(), Some(hint));

        // Even with allow_network=true, foreground dev servers are redirected before approval.
        let res_net = srv.call_tool(
            "code_run",
            &json!({ "command": "next dev", "allow_network": true }),
        );
        assert_eq!(res_net["ok"], false);
        assert_eq!(res_net["exit_code"], 2);
        assert!(res_net.get("requires_approval").is_none());

        // Quoted reference and safe one-shot commands are NOT rejected by the guardrail.
        let quoted = srv.call_tool(
            "code_run",
            &json!({ "command": "echo \"npm run dev\"", "_approved_once": true }),
        );
        assert_eq!(quoted["ok"], true, "got {quoted}");
        assert!(quoted["stdout"].as_str().unwrap().contains("npm run dev"));

        let safe = srv.call_tool(
            "code_run",
            &json!({ "command": "npm run build --help", "_approved_once": true }),
        );
        assert_ne!(
            safe["hint"]
                .as_str()
                .map(|h| h.contains("coding__code_bg_start")),
            Some(true),
            "unexpected dev-server redirect for npm run build --help: {safe}"
        );
    }

    #[test]
    fn tool_schemas_are_strict_and_ordered() {
        let env = TestEnv::new("schemas");
        let mut srv = env.server();

        let defs = McpServer::tool_definitions();
        let arr = defs.as_array().expect("tool_definitions must be an array");
        assert_eq!(arr.len(), 10, "expected exactly 10 coding tools");

        for tool in arr {
            let name = tool["name"].as_str().unwrap();
            let desc = tool["description"].as_str().unwrap();
            assert!(!desc.trim().is_empty(), "{name}: empty description");
            assert!(
                desc.len() <= 500,
                "{name}: description too long ({} chars)",
                desc.len()
            );

            let schema = &tool["inputSchema"];
            assert_eq!(schema["type"], "object", "{name}: schema type must be object");
            assert_eq!(
                schema["additionalProperties"], false,
                "{name}: additionalProperties must be false"
            );

            let props = schema["properties"].as_object().unwrap();
            for (prop_name, prop_schema) in props {
                let pdesc = prop_schema["description"].as_str().unwrap_or("");
                assert!(
                    !pdesc.trim().is_empty(),
                    "{name}.{prop_name}: missing description"
                );
            }

            if name == "code_run" {
                assert_eq!(props["allow_network"]["type"], "boolean");
            }
        }

        // Verify wire serialization order inside each tool's "properties" object.
        let raw_list = srv
            .handle_message_json(&json!({
                "jsonrpc": "2.0",
                "id": 99,
                "method": "tools/list",
                "params": {}
            }))
            .expect("tools/list must return JSON string");

        let expected_first = [
            ("code_mkdir", "path"),
            ("code_read", "path"),
            ("code_edit", "path"),
            ("code_write", "path"),
            ("code_glob", "pattern"),
            ("code_grep", "pattern"),
            ("code_run", "command"),
            ("code_bg_start", "command"),
            ("code_bg_logs", "proc_id"),
            ("code_bg_stop", "proc_id"),
        ];
        for (tool_name, first_key) in expected_first {
            let marker = format!("\"name\":\"{tool_name}\"");
            let tool_start = raw_list
                .find(&marker)
                .unwrap_or_else(|| panic!("missing {marker} in wire JSON"));
            let props_marker = "\"properties\":{\"";
            let props_rel = raw_list[tool_start..]
                .find(props_marker)
                .unwrap_or_else(|| panic!("missing properties object for {tool_name}"));
            let key_start = tool_start + props_rel + props_marker.len();
            let key_end = raw_list[key_start..]
                .find('"')
                .unwrap_or_else(|| panic!("unterminated first key for {tool_name}"));
            let actual_first = &raw_list[key_start..key_start + key_end];
            assert_eq!(
                actual_first, first_key,
                "{tool_name}: expected first wire property '{first_key}', got '{actual_first}'"
            );
        }
    }
}
