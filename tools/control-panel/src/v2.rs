//! v0.2 additions: container logs (redacted), stats, status history (background sampler), audit log, settings
//! inventory, Telegram view and staged changes. Everything here is read-only toward the system; the only things it
//! writes are the panel's own state files under `STATE_DIR` (history.jsonl, audit.jsonl, staged.json). Staged values are
//! desired values for the owner's notes and are NEVER applied to the system. Pure rules first, handlers below.

use crate::logic::{group_of, is_kernel_container, now_secs, rfc3339};
use crate::{bad, docker_get, err, internal, parse, refuse_kernel, status_value, App, R, S};
use axum::{
    body::{to_bytes, Body},
    extract::{Path, Query, Request, State},
    http::{Method, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
    Json,
};
use regex::Regex;
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::{
    collections::{BTreeMap, HashMap},
    path::Path as FsPath,
    sync::{Arc, LazyLock},
    time::{Duration, Instant},
};

pub const LOG_IDS: [&str; 3] = ["dsagents-gateway-1", "dsagents-orchestrator-1", "dsa-panel-panel-1"];
pub const STEP_S: i64 = 60;
const HISTORY_DAYS: i64 = 7;
const AUDIT_MAX_BYTES: u64 = 1_000_000;
const AUDIT_KEEP_LINES: usize = 1000;
const MAX_STAGED: usize = 500;
const LINE_MAX_CHARS: usize = 4000;

// ---------- pure: redaction, levels, log frames ----------

static REDACT: LazyLock<Vec<(Regex, &'static str)>> = LazyLock::new(|| {
    [
        (r"\d{6,12}(?::|%3[Aa])[A-Za-z0-9_-]{30,}", "[redacted]"),
        (r"sk-[A-Za-z0-9_-]{16,}", "[redacted]"),
        (r"\b(?:gsk_|AIza|ghp_|xox[bp]-)[A-Za-z0-9_-]{16,}", "[redacted]"),
        (r"(?i)bearer\s+\S+", "[redacted]"),
        (r"(?i)password=\S+", "[redacted]"),
        (r"://([^/\s:@]+):[^@\s/]+@", "://${1}:[redacted]@"),
        (r#"(?i)([?&](?:key|api_key|apikey|token|access_token|password|secret|sig|signature)=)[^&\s"'#]+"#, "${1}[redacted]"),
        // JSON / kwarg / repr secrets: "bot_token": "x", api_key='x', and the JSON-escaped form \"token\": \"x\"
        (r#"(?i)([a-z_]*(?:password|api_?key|token|secret)\\?["']?\s*[:=]\s*\\?["'])[^"'\\]*"#, "${1}[redacted]"),
    ]
    .into_iter()
    .map(|(p, r)| (Regex::new(p).expect("redaction pattern"), r))
    .collect()
});

/// Defensive scrub of a log line: common token and key shapes (bot tokens, sk-/gsk_/AIza/ghp_ keys, Bearer, URL userinfo,
/// secret query values, JSON/kwarg secret fields). A secret split across two lines is invisible per line (known limit).
pub fn redact(s: &str) -> String {
    let mut o = s.to_string();
    for (re, r) in REDACT.iter() {
        o = re.replace_all(&o, *r).into_owned();
    }
    o
}

fn norm_level(s: &str) -> Option<&'static str> {
    match s.to_ascii_lowercase().as_str() {
        "debug" | "trace" => Some("debug"),
        "info" | "notice" => Some("info"),
        "warn" | "warning" => Some("warning"),
        "error" | "err" => Some("error"),
        "critical" | "crit" | "fatal" => Some("critical"),
        _ => None,
    }
}

static LEVEL_KV: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"(?i)\blevel=["']?([a-z]+)"#).unwrap());
static LEVEL_WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\b(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL)\b").unwrap());

/// Level of one log line: a JSON line's `level`/`levelname`/`severity`; else `level=x`; else an UPPERCASE level word in the
/// first 120 chars (ponytail: a message that merely contains "ERROR" up front is highlighted too). None when unknown.
pub fn parse_level(text: &str) -> Option<&'static str> {
    if text.trim_start().starts_with('{') {
        let v: Value = serde_json::from_str(text.trim()).ok()?;
        return ["level", "levelname", "severity", "lvl"].iter().find_map(|k| v[*k].as_str()).and_then(norm_level);
    }
    let head: String = text.chars().take(120).collect();
    LEVEL_KV
        .captures(&head)
        .and_then(|c| norm_level(&c[1]))
        .or_else(|| LEVEL_WORD.captures(&head).and_then(|c| norm_level(&c[1])))
}

/// Split a docker log body into (stream, line). Multiplexed (no TTY): 8-byte header [kind,0,0,0,len_be32] per frame.
pub fn demux(b: &[u8], tty: bool) -> Result<Vec<(&'static str, String)>, String> {
    let mut out = vec![];
    let mut push = |stream: &'static str, payload: &[u8]| {
        for l in String::from_utf8_lossy(payload).split('\n') {
            let l = l.trim_end_matches('\r');
            if !l.is_empty() {
                out.push((stream, l.to_string()));
            }
        }
    };
    if tty {
        push("stdout", b);
        return Ok(out);
    }
    let mut i = 0;
    while i < b.len() {
        if b.len() - i < 8 {
            return Err("truncated docker log frame header".into());
        }
        let n = u32::from_be_bytes([b[i + 4], b[i + 5], b[i + 6], b[i + 7]]) as usize;
        if b[i] > 2 || b[i + 1..i + 4] != [0, 0, 0] {
            return Err(format!("not a docker log stream (bad frame header at byte {i})"));
        }
        let end = i + 8 + n;
        if end > b.len() {
            return Err("truncated docker log frame".into());
        }
        push(if b[i] == 2 { "stderr" } else { "stdout" }, &b[i + 8..end]);
        i = end;
    }
    Ok(out)
}

/// One API log line: `timestamps=1` puts an RFC3339 stamp first; text is redacted, then capped.
pub fn log_line(stream: &str, raw: &str) -> Value {
    let (ts, rest) = match raw.split_once(' ') {
        Some((t, r)) if t.len() >= 20 && t.as_bytes()[0].is_ascii_digit() && t.contains('T') && t.ends_with('Z') => (Some(t), r),
        _ => (None, raw),
    };
    let text: String = redact(rest).chars().take(LINE_MAX_CHARS).collect();
    json!({"ts": ts, "stream": stream, "level": parse_level(rest), "text": text})
}

// ---------- pure: docker stats ----------

fn round1(x: f64) -> f64 {
    (x * 10.0).round() / 10.0
}

/// (cpu_pct, mem_bytes, mem_limit, net_rx, net_tx) from one docker stats document. cpu_pct is null when docker gave no
/// previous sample to diff against (it never invents a number).
pub fn stats_summary(v: &Value) -> Value {
    let (cpu, pre) = (&v["cpu_stats"], &v["precpu_stats"]);
    let d = |a: &Value, b: &Value| a.as_f64().zip(b.as_f64()).map(|(x, y)| x - y);
    let ncpu = cpu["online_cpus"].as_f64().or_else(|| cpu["cpu_usage"]["percpu_usage"].as_array().map(|a| a.len() as f64)).unwrap_or(1.0);
    let cpu_pct = match (d(&cpu["cpu_usage"]["total_usage"], &pre["cpu_usage"]["total_usage"]), d(&cpu["system_cpu_usage"], &pre["system_cpu_usage"])) {
        (Some(c), Some(s)) if s > 0.0 && c >= 0.0 && pre["system_cpu_usage"].as_f64().unwrap_or(0.0) > 0.0 => json!(round1(c / s * ncpu * 100.0)),
        _ => Value::Null,
    };
    let m = &v["memory_stats"];
    let inactive = m["stats"]["inactive_file"].as_u64().or_else(|| m["stats"]["total_inactive_file"].as_u64()).unwrap_or(0);
    let mem = m["usage"].as_u64().map(|u| u.saturating_sub(inactive));
    let (mut rx, mut tx) = (0u64, 0u64);
    for n in v["networks"].as_object().into_iter().flat_map(|o| o.values()) {
        rx += n["rx_bytes"].as_u64().unwrap_or(0);
        tx += n["tx_bytes"].as_u64().unwrap_or(0);
    }
    json!({"cpu_pct": cpu_pct, "mem_bytes": mem, "mem_limit": m["limit"].as_u64(), "net_rx": rx, "net_tx": tx})
}

// ---------- pure: status history ----------

#[derive(Debug, PartialEq, Clone)]
pub struct Seg {
    pub from: i64,
    pub to: i64,
    pub state: &'static str,
}

pub fn state_char(state: &str) -> char {
    match state {
        "up" | "running" => 'u',
        "down" | "exited" | "restarting" => 'd',
        _ => '?',
    }
}

fn char_state(c: char) -> &'static str {
    match c {
        'u' => "up",
        'd' => "down",
        _ => "unknown",
    }
}

/// Segments of [from, to] for one service from its sorted samples (t, state char). A sample covers up to the next one when
/// that is within 1.5 steps, else one step; everything not covered (before the first sample, gaps, after the last) is
/// "unknown". Adjacent equal states merge.
pub fn build_segments(samples: &[(i64, char)], from: i64, to: i64, step: i64) -> Vec<Seg> {
    fn push(out: &mut Vec<Seg>, a: i64, b: i64, state: &'static str, from: i64, to: i64) {
        let (a, b) = (a.max(from), b.min(to));
        if a >= b {
            return;
        }
        match out.last_mut() {
            Some(l) if l.state == state && l.to == a => l.to = b,
            _ => out.push(Seg { from: a, to: b, state }),
        }
    }
    let mut out = vec![];
    let mut cur = from;
    for (i, &(t, c)) in samples.iter().enumerate() {
        let end = match samples.get(i + 1) {
            Some(&(n, _)) if (n - t) * 2 <= step * 3 => n,
            _ => t + step,
        };
        if end <= from {
            continue;
        }
        if t >= to {
            break;
        }
        let start = t.max(cur);
        push(&mut out, cur, start, "unknown", from, to);
        push(&mut out, start, end, char_state(c), from, to);
        cur = cur.max(end);
    }
    push(&mut out, cur, to, "unknown", from, to);
    out
}

/// Group of a history service id (the sampler stores ids only). Compose project labels do not change the result for the
/// container names used here, except the four non-container probes.
pub fn history_group(id: &str) -> &'static str {
    match id {
        "noetrix-api" | "noetrix-console" | "argus" => "knowledge",
        "freellmapi-http" => "models",
        "docker-engine" => "panel",
        _ => group_of(id, None),
    }
}

/// One JSONL history line: {"t":unix,"s":{"<id>":"u|d|?"}}.
pub fn history_line(t: i64, services: &[Value]) -> String {
    let s: BTreeMap<&str, String> = services
        .iter()
        .filter_map(|v| Some((v["id"].as_str()?, state_char(v["state"].as_str().unwrap_or("")).to_string())))
        .collect();
    json!({"t": t, "s": s}).to_string()
}

/// (samples sorted by t, number of unparseable lines). A torn last line (append in flight) counts as skipped.
pub fn parse_history(text: &str) -> (Vec<(i64, BTreeMap<String, char>)>, usize) {
    let (mut out, mut skipped) = (vec![], 0);
    for l in text.lines().filter(|l| !l.trim().is_empty()) {
        let parsed = serde_json::from_str::<Value>(l).ok().and_then(|v| {
            let t = v["t"].as_i64()?;
            let m = v["s"].as_object()?.iter().map(|(k, c)| (k.clone(), c.as_str().and_then(|s| s.chars().next()).unwrap_or('?'))).collect();
            Some((t, m))
        });
        match parsed {
            Some(p) => out.push(p),
            None => skipped += 1,
        }
    }
    out.sort_by_key(|p| p.0);
    (out, skipped)
}

/// Keep only lines with t >= keep_from (drops unparseable lines too).
pub fn trim_history(text: &str, keep_from: i64) -> String {
    let mut out = String::new();
    for l in text.lines() {
        if serde_json::from_str::<Value>(l).ok().and_then(|v| v["t"].as_i64()).is_some_and(|t| t >= keep_from) {
            out.push_str(l);
            out.push('\n');
        }
    }
    out
}

pub fn history_json(text: &str, from: i64, to: i64) -> Value {
    let (samples, skipped) = parse_history(text);
    let mut per: BTreeMap<&str, Vec<(i64, char)>> = BTreeMap::new();
    for (t, m) in samples.iter().filter(|(t, _)| *t >= from - 2 * STEP_S && *t <= to) {
        for (id, c) in m {
            per.entry(id).or_default().push((*t, *c));
        }
    }
    let services: Vec<Value> = per
        .iter()
        .map(|(id, s)| {
            let segs: Vec<Value> = build_segments(s, from, to, STEP_S).iter().map(|g| json!({"from": g.from, "to": g.to, "state": g.state})).collect();
            json!({"id": id, "name": id, "group": history_group(id), "segments": segs})
        })
        .collect();
    json!({"step_s": STEP_S, "from": from, "to": to, "samples": samples.len(), "skipped_lines": skipped, "services": services})
}

// ---------- pure: audit ----------

fn pct_decode(s: &str) -> String {
    let b = s.as_bytes();
    let (mut out, mut i) = (Vec::with_capacity(b.len()), 0);
    while i < b.len() {
        match (b[i], b.get(i + 1..i + 3).and_then(|h| std::str::from_utf8(h).ok()).and_then(|h| u8::from_str_radix(h, 16).ok())) {
            (b'%', Some(v)) => {
                out.push(v);
                i += 3;
            }
            (c, _) => {
                out.push(c);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// (action, target) of a write request; action "other" means no panel route matched (not an action the panel performed).
pub fn audit_action(method: &str, path: &str, body: &Value) -> (&'static str, String) {
    let seg: Vec<&str> = path.trim_matches('/').split('/').collect();
    let t = |i: usize| seg.get(i).map(|s| pct_decode(s)).unwrap_or_default();
    let b = |k: &str| body[k].as_str().unwrap_or("").to_string();
    match (method, seg.as_slice()) {
        ("POST", ["api", "services", _, "restart"]) => ("service.restart", t(2)),
        ("POST", ["api", "engines", "active-profile"]) => ("engines.active-profile", b("profile")),
        ("POST", ["api", "presets"]) => ("preset.save", b("name")),
        ("POST", ["api", "presets", _, "apply"]) => ("preset.apply", t(2)),
        ("DELETE", ["api", "presets", _]) => ("preset.delete", t(2)),
        ("PUT", ["api", "staged", _]) => ("staged.put", t(2)),
        ("DELETE", ["api", "staged", _]) => ("staged.delete", t(2)),
        ("DELETE", ["api", "staged"]) => ("staged.clear", String::new()),
        _ => ("other", path.to_string()),
    }
}

/// Append one line; when the file passes `max_bytes`, rewrite it keeping the last `keep` lines (temp file + rename).
pub fn append_capped(path: &FsPath, line: &str, max_bytes: u64, keep: usize) -> std::io::Result<()> {
    use std::io::Write;
    let mut f = std::fs::OpenOptions::new().create(true).append(true).open(path)?;
    f.write_all(line.as_bytes())?;
    f.write_all(b"\n")?;
    f.sync_all()?;
    if f.metadata()?.len() > max_bytes {
        let text = std::fs::read_to_string(path)?;
        let lines: Vec<&str> = text.lines().collect();
        let kept = lines[lines.len().saturating_sub(keep)..].join("\n") + "\n";
        atomic_write(path, kept.as_bytes())?;
    }
    Ok(())
}

/// Temp file in the same directory, fsync, rename over the target (the state dir is a directory mount).
pub fn atomic_write(path: &FsPath, bytes: &[u8]) -> std::io::Result<()> {
    use std::io::Write;
    let tmp = path.with_extension("tmp");
    let mut f = std::fs::File::create(&tmp)?;
    f.write_all(bytes)?;
    f.sync_all()?;
    std::fs::rename(&tmp, path)
}

// ---------- pure: staged validation ----------

fn plain(s: &str, max: usize, multiline: bool) -> bool {
    s.chars().count() <= max && !s.chars().any(|c| c.is_control() && !(multiline && matches!(c, '\n' | '\t')))
}

/// Validate a desired value for `key` against the inventory and return the setting's current value (the "from").
/// Err((code, message)): unknown_key, not_stageable (read-only settings are changed elsewhere), bad_value.
pub fn validate_stage(inv: &Value, key: &str, to: &Value) -> Result<Value, (&'static str, String)> {
    let s = inv["settings"].as_array().and_then(|a| a.iter().find(|s| s["key"] == key)).ok_or(("unknown_key", format!("no setting '{key}' in the inventory")))?;
    let state = s["state"].as_str().unwrap_or("");
    if !matches!(state, "stageable" | "planned") {
        return Err(("not_stageable", format!("{key} is {state}: its value is changed in {}, not staged here", s["where_changed"].as_str().unwrap_or("its source"))));
    }
    let ty = s["type"].as_str().unwrap_or("");
    let ok = match ty {
        "switch" => to.is_boolean(),
        "number" | "duration" => to.as_f64().is_some_and(|n| n.is_finite() && (ty == "number" || n >= 0.0)),
        "select" => to.as_str().is_some_and(|v| s["options"].as_array().is_some_and(|o| o.iter().any(|x| x == v))),
        "text" => to.as_str().is_some_and(|v| plain(v, 2000, true)),
        "path" => to.as_str().is_some_and(|v| plain(v, 300, false)),
        "map" => to.as_object().is_some_and(|o| {
            o.len() <= 50 && o.iter().all(|(k, v)| plain(k, 64, false) && (v.is_number() || v.as_str().is_some_and(|s| plain(s, 200, false))))
        }),
        "list" => to.as_array().is_some_and(|a| a.len() <= 200 && a.iter().all(|x| x.as_str().is_some_and(|v| plain(v, 200, false)))),
        // env var NAMES only: a value with ':' or '-' (a bot token, an sk- key) can never match
        "secret-name" => to.as_str().is_some_and(|v| Regex::new(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$").unwrap().is_match(v)),
        other => return Err(("bad_value", format!("{key} has type '{other}', which the panel cannot validate"))),
    };
    if !ok {
        return Err(("bad_value", format!("{key} expects a value of type {ty}{}", if ty == "select" { format!(" ({})", s["options"]) } else { String::new() })));
    }
    Ok(s["current_value"].clone())
}

fn note_ok(n: &Option<String>) -> Result<(), crate::ApiErr> {
    match n {
        Some(s) if !plain(s, 300, false) => Err(bad("bad_field", "note: at most 300 chars, no control characters")),
        _ => Ok(()),
    }
}

fn stage_err((code, m): (&'static str, String)) -> crate::ApiErr {
    err(if code == "unknown_key" { StatusCode::NOT_FOUND } else { StatusCode::BAD_REQUEST }, code, m)
}

// ---------- state files ----------

async fn read_opt(p: &FsPath) -> Result<Option<String>, crate::ApiErr> {
    match tokio::fs::read_to_string(p).await {
        Ok(t) => Ok(Some(t)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(internal("state_unreadable", format!("{}: {e}", p.display()))),
    }
}

async fn load_inventory(a: &App) -> Result<Value, crate::ApiErr> {
    let p = a.cfg.registry_dir.join("settings_inventory.json");
    let b = tokio::fs::read(&p).await.map_err(|e| err(StatusCode::NOT_FOUND, "registry_missing", format!("{}: {e}", p.display())))?;
    serde_json::from_slice(&b).map_err(|e| internal("registry_invalid", format!("settings_inventory.json is not valid JSON: {e}")))
}

async fn staged_read(a: &App) -> Result<Vec<Value>, crate::ApiErr> {
    let Some(t) = read_opt(&a.cfg.state_dir.join("staged.json")).await? else { return Ok(vec![]) };
    let v: Value = serde_json::from_str(&t).map_err(|e| internal("staged_invalid", format!("staged.json is not valid JSON: {e}")))?;
    Ok(v["changes"].as_array().cloned().unwrap_or_default())
}

async fn staged_write(a: &App, changes: &[Value]) -> Result<(), crate::ApiErr> {
    let path = a.cfg.state_dir.join("staged.json");
    let bytes = serde_json::to_vec_pretty(&json!({"changes": changes})).unwrap();
    tokio::task::spawn_blocking(move || atomic_write(&path, &bytes))
        .await
        .map_err(|e| internal("staged_write_failed", e.to_string()))?
        .map_err(|e| internal("staged_write_failed", format!("staged.json: {e}")))
}

fn qnum(q: &HashMap<String, String>, k: &str, d: i64, min: i64, max: i64) -> Result<i64, crate::ApiErr> {
    let Some(v) = q.get(k) else { return Ok(d) };
    v.parse::<i64>().ok().filter(|n| (min..=max).contains(n)).ok_or_else(|| bad("bad_param", format!("{k} must be an integer in {min}..{max}")))
}

// ---------- handlers: logs, stats ----------

pub async fn logs(State(a): S, Path(id): Path<String>, Query(q): Query<HashMap<String, String>>) -> R {
    refuse_kernel(&a, &id).await?;
    if !LOG_IDS.contains(&id.as_str()) {
        return Err(err(StatusCode::FORBIDDEN, "not_allowed", format!("logs are available only for {}", LOG_IDS.join(", "))));
    }
    let tail = qnum(&q, "tail", 300, 1, 2000)?;
    let since = if q.contains_key("since") { Some(qnum(&q, "since", 0, 0, i64::MAX)?) } else { None };
    let mut url = format!("{}/containers/{id}/logs?stdout=1&stderr=1&timestamps=1&tail={tail}", a.cfg.docker);
    if let Some(s) = since {
        url.push_str(&format!("&since={s}"));
    }
    let r = a.http.get(&url).timeout(Duration::from_secs(10)).send().await.map_err(|e| err(StatusCode::BAD_GATEWAY, "docker_unreachable", format!("docker proxy: {e}")))?;
    match r.status().as_u16() {
        200 => {}
        404 => return Err(err(StatusCode::NOT_FOUND, "not_found", format!("no container {id}"))),
        c => return Err(err(StatusCode::BAD_GATEWAY, "docker_failed", format!("docker answered HTTP {c} for the logs of {id}"))),
    }
    let body = r.bytes().await.map_err(|e| err(StatusCode::BAD_GATEWAY, "docker_failed", format!("docker proxy: {e}")))?;
    // No inspect (Config.Env holds secrets): read as a multiplexed stream; a TTY container's raw text fails the frame
    // header check at byte 0 (a timestamp digit is > 2), and only that error means "raw text".
    let frames = match demux(&body, false) {
        Err(m) if m.starts_with("not a docker log stream") => demux(&body, true),
        r => r,
    };
    let lines: Vec<Value> = frames.map_err(|m| internal("log_stream_invalid", m))?.iter().map(|(s, l)| log_line(s, l)).collect();
    Ok(Json(json!({"id": id, "lines": lines})))
}

pub async fn stats(State(a): S) -> R {
    let mut cache = a.stats_cache.lock().await;
    if let Some((_, v)) = cache.as_ref().filter(|(t, _)| t.elapsed() < Duration::from_secs(5)) {
        return Ok(Json(v.clone()));
    }
    let list = docker_get(&a, "/containers/json").await.map_err(|m| err(StatusCode::BAD_GATEWAY, "docker_unreachable", m))?;
    let mut set = tokio::task::JoinSet::new();
    for c in list.as_array().cloned().unwrap_or_default() {
        if is_kernel_container(&c) {
            continue; // never asked for stats (M4a 13.3); /api/status carries the count
        }
        let name = c["Names"][0].as_str().unwrap_or("").trim_start_matches('/').to_string();
        if name.is_empty() {
            continue;
        }
        let a2 = Arc::clone(&a);
        set.spawn(async move {
            let res = if name.chars().all(|ch| ch.is_ascii_alphanumeric() || matches!(ch, '_' | '.' | '-')) {
                one_stats(&a2, &name).await
            } else {
                Err("container name has characters the proxy does not allow".to_string())
            };
            (name, res)
        });
    }
    let mut containers = vec![];
    while let Some(j) = set.join_next().await {
        let (name, res) = j.map_err(|e| internal("stats_task", e.to_string()))?;
        let mut o = match res {
            Ok(s) => s.as_object().cloned().unwrap_or_default(),
            Err(e) => Map::from_iter([("cpu_pct".into(), Value::Null), ("mem_bytes".into(), Value::Null), ("mem_limit".into(), Value::Null),
                ("net_rx".into(), Value::Null), ("net_tx".into(), Value::Null), ("error".into(), json!(e))]),
        };
        o.insert("id".into(), json!(name));
        o.insert("name".into(), json!(name));
        containers.push(Value::Object(o));
    }
    containers.sort_by(|x, y| x["name"].as_str().cmp(&y["name"].as_str()));
    let v = json!({"at": rfc3339(now_secs()), "containers": containers});
    *cache = Some((Instant::now(), v.clone()));
    Ok(Json(v))
}

/// stream=false WITHOUT one-shot: with one-shot docker leaves precpu_stats zeroed, so CPU % could not be computed; without
/// it docker takes a second sample about a second later. The samples run in parallel and the result is cached for 5 s.
async fn one_stats(a: &App, name: &str) -> Result<Value, String> {
    let r = a.http.get(format!("{}/containers/{name}/stats?stream=false", a.cfg.docker)).timeout(Duration::from_secs(8)).send().await.map_err(|e| format!("docker proxy: {e}"))?;
    if !r.status().is_success() {
        return Err(format!("docker answered HTTP {} for the stats of {name}", r.status().as_u16()));
    }
    Ok(stats_summary(&r.json::<Value>().await.map_err(|e| format!("docker proxy: bad JSON: {e}"))?))
}

// ---------- handlers: history, audit ----------

pub async fn history(State(a): S, Query(q): Query<HashMap<String, String>>) -> R {
    let hours = qnum(&q, "hours", 24, 1, 168)?;
    let to = now_secs();
    let text = read_opt(&a.cfg.state_dir.join("history.jsonl")).await?;
    let mut v = history_json(text.as_deref().unwrap_or(""), to - hours * 3600, to);
    if text.is_none() {
        v["note"] = json!("no history yet: the sampler writes its first sample shortly after the panel starts");
    }
    Ok(Json(v))
}

pub async fn audit_list(State(a): S, Query(q): Query<HashMap<String, String>>) -> R {
    let limit = qnum(&q, "limit", 100, 1, 1000)? as usize;
    let text = read_opt(&a.cfg.state_dir.join("audit.jsonl")).await?.unwrap_or_default();
    let (mut entries, mut skipped) = (vec![], 0);
    for l in text.lines().filter(|l| !l.trim().is_empty()) {
        match serde_json::from_str::<Value>(l) {
            Ok(v) => entries.push(v),
            Err(_) => skipped += 1,
        }
    }
    entries.reverse();
    entries.truncate(limit);
    Ok(Json(json!({"entries": entries, "skipped_lines": skipped})))
}

/// Middleware inside the guard: every write the panel actually performed (a panel route matched) gets one audit line.
pub async fn audit_mw(State(a): S, req: Request, next: Next) -> Response {
    if matches!(*req.method(), Method::GET | Method::HEAD | Method::OPTIONS) {
        return next.run(req).await;
    }
    let (parts, body) = req.into_parts();
    let Ok(bytes) = to_bytes(body, 1 << 20).await else {
        return err(StatusCode::PAYLOAD_TOO_LARGE, "too_large", "request body over 1 MB").into_response();
    };
    let (method, path) = (parts.method.to_string(), parts.uri.path().to_string());
    let (action, target) = audit_action(&method, &path, &serde_json::from_slice(&bytes).unwrap_or(Value::Null));
    let res = next.run(Request::from_parts(parts, Body::from(bytes))).await;
    if action == "other" {
        return res;
    }
    let (rp, rb) = res.into_parts();
    let rbytes = to_bytes(rb, 1 << 20).await.unwrap_or_default();
    let rv: Value = serde_json::from_slice(&rbytes).unwrap_or(Value::Null);
    let message = rv["message"].as_str().or(rv["code"].as_str()).unwrap_or("");
    let line = json!({"at": rfc3339(now_secs()), "action": action, "target": target, "ok": rp.status.is_success(), "message": message}).to_string();
    let path = a.cfg.state_dir.join("audit.jsonl");
    let _g = a.audit_lock.lock().await;
    match tokio::task::spawn_blocking(move || append_capped(&path, &line, AUDIT_MAX_BYTES, AUDIT_KEEP_LINES)).await {
        Ok(Ok(())) => {}
        Ok(Err(e)) => eprintln!("audit write failed: {e}"),
        Err(e) => eprintln!("audit write task failed: {e}"),
    }
    Response::from_parts(rp, Body::from(rbytes))
}

// ---------- handlers: settings, telegram, staged ----------

fn merge_staged(inv: &mut Value, staged: &[Value]) {
    if let Some(arr) = inv["settings"].as_array_mut() {
        for s in arr {
            if let Some(c) = staged.iter().find(|c| c["key"] == s["key"]) {
                s["staged"] = json!({"to": c["to"], "note": c["note"], "at": c["at"]});
            }
        }
    }
}

pub async fn settings(State(a): S) -> R {
    let mut inv = load_inventory(&a).await?;
    let staged = staged_read(&a).await?;
    merge_staged(&mut inv, &staged);
    inv["staged_count"] = json!(staged.len());
    Ok(Json(inv))
}

pub async fn telegram(State(a): S) -> R {
    let mut inv = load_inventory(&a).await?;
    let staged = staged_read(&a).await?;
    merge_staged(&mut inv, &staged);
    let settings: Vec<Value> = inv["settings"].as_array().into_iter().flatten()
        .filter(|s| matches!(s["area"].as_str(), Some("telegram" | "intake" | "questions" | "gates"))).cloned().collect();
    let env_names: Vec<Value> = inv["env_names"].as_array().into_iter().flatten()
        .filter(|e| {
            // Telegram-related: named for it, or defined in the gateway's own code (not the shared PG* / compose variables)
            let (n, note) = (e["name"].as_str().unwrap_or(""), e["note"].as_str().unwrap_or(""));
            n.contains("TELEGRAM") || n.contains("WEBAPP") || note.contains("gateway/")
        })
        .cloned().collect();
    // From the container list (no inspect: its Config.Env holds the bot token); "detail" is docker's Status text.
    let bot = match docker_get(&a, "/containers/json?all=1").await {
        Ok(l) => match l.as_array().into_iter().flatten().find(|c| c["Names"][0].as_str().is_some_and(|n| n.trim_start_matches('/') == "dsagents-gateway-1")) {
            Some(c) => json!({"id": "dsagents-gateway-1", "state": c["State"].as_str().unwrap_or("unknown"),
                "health": crate::health_from_status(c["Status"].as_str().unwrap_or("")), "since": null, "detail": c["Status"]}),
            None => json!({"id": "dsagents-gateway-1", "state": "not found", "health": "unknown", "since": null}),
        },
        Err(e) => json!({"id": "dsagents-gateway-1", "state": "unknown", "health": "unknown", "since": null, "error": e}),
    };
    Ok(Json(json!({
        "settings": settings, "commands": inv["commands"], "env_names": env_names, "bot_container": bot,
        "note": "Values come from the repo (see value_source). Staged values are desired values only; nothing here changes the bot.",
    })))
}

pub async fn staged_list(State(a): S) -> R {
    Ok(Json(json!({"changes": staged_read(&a).await?})))
}

fn key_ok(k: &str) -> Result<(), crate::ApiErr> {
    if k.is_empty() || k.len() > 128 || !k.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-')) {
        return Err(bad("bad_key", "setting key has characters outside [A-Za-z0-9_.-]"));
    }
    Ok(())
}

#[derive(Deserialize)]
struct StagePut {
    #[serde(default)]
    to: Value,
    note: Option<String>,
}

pub async fn staged_put(State(a): S, Path(key): Path<String>, body: axum::body::Bytes) -> R {
    key_ok(&key)?;
    let b: StagePut = parse(&body)?;
    note_ok(&b.note)?;
    let inv = load_inventory(&a).await?;
    let from = validate_stage(&inv, &key, &b.to).map_err(stage_err)?;
    let _g = a.staged_lock.lock().await;
    let mut list = staged_read(&a).await?;
    let entry = json!({"key": key, "from": from, "to": b.to, "note": b.note, "at": rfc3339(now_secs())});
    match list.iter().position(|c| c["key"] == key.as_str()) {
        Some(i) => list[i] = entry,
        None if list.len() >= MAX_STAGED => return Err(bad("too_many", format!("at most {MAX_STAGED} staged changes"))),
        None => list.push(entry),
    }
    staged_write(&a, &list).await?;
    Ok(Json(json!({"ok": true, "message": format!("{key} staged (not applied)")})))
}

pub async fn staged_delete(State(a): S, Path(key): Path<String>) -> R {
    key_ok(&key)?;
    let _g = a.staged_lock.lock().await;
    let mut list = staged_read(&a).await?;
    let n = list.len();
    list.retain(|c| c["key"] != key.as_str());
    if list.len() == n {
        return Err(err(StatusCode::NOT_FOUND, "not_found", format!("nothing staged for '{key}'")));
    }
    staged_write(&a, &list).await?;
    Ok(Json(json!({"ok": true, "message": format!("{key} unstaged")})))
}

pub async fn staged_clear(State(a): S) -> R {
    let _g = a.staged_lock.lock().await;
    let n = staged_read(&a).await?.len();
    staged_write(&a, &[]).await?;
    Ok(Json(json!({"ok": true, "message": format!("{n} staged change(s) cleared")})))
}

/// Preset "staged" entries: validated against the inventory (same rules as PUT). Used by preset save and apply.
pub async fn validate_preset_staged(a: &App, items: &[Value]) -> Result<Vec<(String, Value, Value, Option<String>)>, crate::ApiErr> {
    if items.len() > MAX_STAGED {
        return Err(bad("too_many", format!("at most {MAX_STAGED} staged changes")));
    }
    let inv = load_inventory(a).await?;
    let mut out = vec![];
    for it in items {
        let key = it["key"].as_str().ok_or_else(|| bad("bad_field", "staged[].key must be a string"))?.to_string();
        key_ok(&key)?;
        let note = match &it["note"] {
            Value::Null => None,
            Value::String(s) => Some(s.clone()),
            _ => return Err(bad("bad_field", "staged[].note must be a string")),
        };
        note_ok(&note)?;
        let from = validate_stage(&inv, &key, &it["to"]).map_err(stage_err)?;
        out.push((key, from, it["to"].clone(), note));
    }
    Ok(out)
}

/// Replace the staged list (preset apply). Never touches the system.
pub async fn replace_staged(a: &App, items: Vec<(String, Value, Value, Option<String>)>) -> Result<usize, crate::ApiErr> {
    let _g = a.staged_lock.lock().await;
    let at = rfc3339(now_secs());
    let list: Vec<Value> = items.into_iter().map(|(k, f, t, n)| json!({"key": k, "from": f, "to": t, "note": n, "at": at})).collect();
    staged_write(a, &list).await?;
    Ok(list.len())
}

// ---------- sampler ----------

async fn sample_once(a: &App) -> Result<(), String> {
    let sv = status_value(a).await;
    let line = history_line(now_secs(), sv["services"].as_array().map(|v| v.as_slice()).unwrap_or(&[]));
    let path = a.cfg.state_dir.join("history.jsonl");
    tokio::task::spawn_blocking(move || append_capped(&path, &line, u64::MAX, 0)).await.map_err(|e| e.to_string())?.map_err(|e| e.to_string())
}

async fn trim_once(a: &App) -> Result<(), String> {
    let path = a.cfg.state_dir.join("history.jsonl");
    let keep_from = now_secs() - HISTORY_DAYS * 86400;
    tokio::task::spawn_blocking(move || -> std::io::Result<()> {
        match std::fs::read_to_string(&path) {
            Ok(t) => atomic_write(&path, trim_history(&t, keep_from).as_bytes()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(e) => Err(e),
        }
    })
    .await
    .map_err(|e| e.to_string())?
    .map_err(|e| e.to_string())
}

/// Background task: one status sample every 60 s into history.jsonl, trimmed to 7 days at start and then hourly.
/// Failures go to stderr (visible in the panel's own log view); the next tick tries again.
pub async fn sampler(a: Arc<App>) {
    if let Err(e) = trim_once(&a).await {
        eprintln!("history trim failed: {e}");
    }
    tokio::time::sleep(Duration::from_secs(5)).await;
    let mut iv = tokio::time::interval(Duration::from_secs(STEP_S as u64));
    iv.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
    let mut n = 0u32;
    loop {
        iv.tick().await;
        if let Err(e) = sample_once(&a).await {
            eprintln!("history sample failed: {e}");
        }
        n += 1;
        if n % 60 == 0 {
            if let Err(e) = trim_once(&a).await {
                eprintln!("history trim failed: {e}");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp(name: &str) -> std::path::PathBuf {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        let d = std::env::temp_dir().join(format!("dsa-v2-test-{}-{n}-{name}", std::process::id()));
        std::fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn redaction_covers_every_pattern() {
        let fake = format!("{}:{}", "123456789", "AAFakeFakeFakeFakeFakeFakeFakeFake_-x");
        let line = format!("calling https://api.telegram.org/bot{fake}/getUpdates with key sk-abcdefghijklmnop1234 Authorization: Bearer abc.def password=hunter2 end");
        let r = redact(&line);
        for leak in [&fake[..], "sk-abcdefgh", "abc.def", "hunter2"] {
            assert!(!r.contains(leak), "{leak} leaked: {r}");
        }
        assert!(r.contains("calling https://api.telegram.org/bot[redacted]/getUpdates") && r.ends_with("end"), "{r}");
        let j = redact(r#"{"level":"info","password": "p4ss","msg":"ok"}"#);
        assert!(!j.contains("p4ss") && j.contains("\"msg\":\"ok\""), "{j}");
        assert_eq!(redact("12:34:56 started in 3 s"), "12:34:56 started in 3 s", "plain text is untouched");
    }

    #[test]
    fn redaction_covers_redteam_gaps() {
        let sec = "FAKEsecretVALUE123456";
        let tok = "AAFakeFakeFakeFakeFakeFakeFakeFakeX1";
        let cases = [
            format!("GET /bot123456789%3A{tok}/getMe"),
            format!("connect failed postgresql://dsa_gateway:{sec}@postgres:5432/dsa"),
            format!("GET https://x/v1?api_key={sec}&a=1"),
            format!("GET https://generativelanguage.googleapis.com/v1/models?key=AIza{sec}"),
            format!("GET https://x/y?token={sec}"),
            format!(r#"{{"bot_token": "{sec}"}}"#),
            format!(r#"{{"msg":"cfg {{\"token\": \"{sec}\"}}"}}"#),
            format!("Client(api_key='{sec}')"),
            format!("PGPASSWORD={sec}"),
            format!("key gsk_{sec}"),
            format!("authorization: bearer {sec}"),
        ];
        for c in &cases {
            let r = redact(c);
            assert!(!r.contains(sec) && !r.contains("AAFakeFake"), "leaked: {c} -> {r}");
        }
        assert_eq!(redact("postgresql://u:pw@h/db"), "postgresql://u:[redacted]@h/db", "username kept, password gone");
        assert_eq!(redact("GET /v1?a=1&b=2 took 3 ms"), "GET /v1?a=1&b=2 took 3 ms", "ordinary text untouched");
    }

    #[test]
    fn tty_stream_fails_with_the_raw_text_error() {
        let e = demux(b"2026-11-07T10:00:00Z hello\n", false).unwrap_err();
        assert!(e.starts_with("not a docker log stream"), "{e}");
    }

    #[test]
    fn stage_map_type() {
        let inv = json!({"settings":[{"key":"b.t","state":"stageable","type":"map","current_value":{"T0":1}}]});
        assert!(validate_stage(&inv, "b.t", &json!({"T0": 2})).is_ok());
        assert!(validate_stage(&inv, "b.t", &json!({"T0": "2 CPU"})).is_ok());
        assert_eq!(validate_stage(&inv, "b.t", &json!([1])).unwrap_err().0, "bad_value");
        assert_eq!(validate_stage(&inv, "b.t", &json!({"T0": {"x": 1}})).unwrap_err().0, "bad_value");
    }

    /// The shipped inventory must be stageable as shipped: every stageable/planned setting's own current value passes the
    /// validator for its declared type, and secret-name settings show a variable NAME (never a value).
    #[test]
    fn shipped_inventory_matches_the_validator() {
        let inv: Value = serde_json::from_str(include_str!("../registry/settings_inventory.json")).unwrap();
        let name = Regex::new(r"^[A-Z_][A-Z0-9_]*$").unwrap();
        for s in inv["settings"].as_array().unwrap() {
            let (key, cv) = (s["key"].as_str().unwrap(), &s["current_value"]);
            if matches!(s["state"].as_str(), Some("stageable" | "planned")) && !cv.is_null() {
                if let Err((c, m)) = validate_stage(&inv, key, cv) {
                    panic!("{key}: current value fails its own type validator ({c}): {m}");
                }
            }
            if s["type"] == "secret-name" && !cv.is_null() {
                assert!(name.is_match(cv.as_str().unwrap_or("")), "{key}: secret-name value must be an env var NAME");
            }
            assert!(!cv.to_string().contains("/None"), "{key}: python None leaked into a value");
        }
    }

    #[test]
    fn health_words_from_list_status() {
        assert_eq!(crate::health_from_status("Up 3 hours (healthy)"), "healthy");
        assert_eq!(crate::health_from_status("Up 1 minute (unhealthy)"), "unhealthy");
        assert_eq!(crate::health_from_status("Up 5 seconds (health: starting)"), "starting");
        assert_eq!(crate::health_from_status("Up 2 days"), "none");
    }

    #[test]
    fn log_line_redacts_before_capping_and_keeps_level() {
        let fake = format!("{}:{}", "987654321", "BBFakeFakeFakeFakeFakeFakeFakeFake_-y");
        let l = log_line("stderr", &format!(r#"2026-11-07T10:00:00.123456789Z {{"level":"ERROR","event":"boom","tok":"{fake}"}}"#));
        assert_eq!(l["ts"], "2026-11-07T10:00:00.123456789Z");
        assert_eq!(l["level"], "error");
        assert_eq!(l["stream"], "stderr");
        assert!(!l["text"].as_str().unwrap().contains(&fake));
        let no_ts = log_line("stdout", "plain line");
        assert!(no_ts["ts"].is_null() && no_ts["level"].is_null());
    }

    #[test]
    fn level_parsing() {
        assert_eq!(parse_level(r#"{"level":"warn","m":1}"#), Some("warning"));
        assert_eq!(parse_level(r#"{"levelname":"CRITICAL"}"#), Some("critical"));
        assert_eq!(parse_level(r#"{"severity":"debug"}"#), Some("debug"));
        assert_eq!(parse_level(r#"{"m":"no level"}"#), None);
        assert_eq!(parse_level("{not json"), None);
        assert_eq!(parse_level("2026-01-01 12:00:00 INFO gateway started"), Some("info"));
        assert_eq!(parse_level("ts=1 level=error msg=x"), Some("error"));
        assert_eq!(parse_level("WARNING: slow"), Some("warning"));
        assert_eq!(parse_level("all quiet"), None);
        assert_eq!(parse_level(r#"{"level":"verbose"}"#), None, "unknown names are null, not guessed");
    }

    #[test]
    fn demux_frames_and_tty() {
        let frame = |k: u8, s: &str| [&[k, 0, 0, 0][..], &(s.len() as u32).to_be_bytes(), s.as_bytes()].concat();
        let body = [frame(1, "a\nb\n"), frame(2, "err\r\n")].concat();
        assert_eq!(demux(&body, false).unwrap(), vec![("stdout", "a".into()), ("stdout", "b".into()), ("stderr", "err".into())]);
        assert_eq!(demux(b"x\ny\n", true).unwrap().len(), 2);
        assert!(demux(&body[..body.len() - 2], false).is_err(), "truncated frame is an error");
        assert!(demux(b"plain text no header", false).is_err(), "raw text without a TTY is refused, not mangled");
        assert!(demux(&[], false).unwrap().is_empty());
    }

    #[test]
    fn stats_summary_math() {
        let v = json!({
            "cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 4},
            "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 1000},
            "memory_stats": {"usage": 5000, "limit": 9000, "stats": {"inactive_file": 1000}},
            "networks": {"eth0": {"rx_bytes": 10, "tx_bytes": 20}, "eth1": {"rx_bytes": 1, "tx_bytes": 2}}
        });
        let s = stats_summary(&v);
        assert_eq!(s["cpu_pct"], 80.0); // 200/1000 * 4 * 100
        assert_eq!((s["mem_bytes"].clone(), s["mem_limit"].clone(), s["net_rx"].clone(), s["net_tx"].clone()), (json!(4000), json!(9000), json!(11), json!(22)));
        let one_shot = json!({"cpu_stats": {"cpu_usage": {"total_usage": 300}, "system_cpu_usage": 2000, "online_cpus": 4},
            "precpu_stats": {"cpu_usage": {"total_usage": 0}, "system_cpu_usage": 0}, "memory_stats": {}});
        assert!(stats_summary(&one_shot)["cpu_pct"].is_null(), "no previous sample means null, not a made-up number");
    }

    #[test]
    fn segments_gaps_become_unknown() {
        let s = 60;
        // up for 3 samples, a 5-minute hole, then down
        let samples = [(1000, 'u'), (1060, 'u'), (1120, 'u'), (1420, 'd'), (1480, 'd')];
        let segs = build_segments(&samples, 940, 1600, s);
        let sv: Vec<_> = segs.iter().map(|g| (g.from, g.to, g.state)).collect();
        assert_eq!(sv, vec![(940, 1000, "unknown"), (1000, 1180, "up"), (1180, 1420, "unknown"), (1420, 1540, "down"), (1540, 1600, "unknown")]);
        // segments tile the window with no overlap
        assert!(segs.windows(2).all(|w| w[0].to == w[1].from));
        // no samples at all: one unknown segment
        assert_eq!(build_segments(&[], 0, 100, s), vec![Seg { from: 0, to: 100, state: "unknown" }]);
        // state change without a gap does not leave a hole
        let sv2: Vec<_> = build_segments(&[(0, 'u'), (60, 'd')], 0, 120, s).iter().map(|g| (g.from, g.to, g.state)).collect();
        assert_eq!(sv2, vec![(0, 60, "up"), (60, 120, "down")]);
    }

    #[test]
    fn history_roundtrip_trim_and_torn_line() {
        let services = vec![json!({"id": "a", "state": "up"}), json!({"id": "b", "state": "exited"}), json!({"id": "c", "state": "weird"})];
        let l1 = history_line(1000, &services);
        let l2 = history_line(100, &services);
        let text = format!("{l1}\n{l2}\n{{\"t\": 12");
        let (p, skipped) = parse_history(&text);
        assert_eq!((p.len(), skipped), (2, 1));
        assert_eq!(p[0].0, 100, "sorted by time");
        assert_eq!(p[1].1["a"], 'u');
        assert_eq!(p[1].1["b"], 'd');
        assert_eq!(p[1].1["c"], '?');
        assert_eq!(trim_history(&text, 500), format!("{l1}\n"), "old and torn lines are dropped");
        let j = history_json(&text, 900, 1100);
        assert_eq!(j["step_s"], 60);
        assert_eq!(j["skipped_lines"], 1);
        let a = j["services"].as_array().unwrap().iter().find(|s| s["id"] == "a").unwrap();
        assert_eq!(a["segments"][0]["state"], "unknown");
        assert_eq!(a["group"], "other");
    }

    #[test]
    fn staged_validation() {
        let inv = json!({"settings": [
            {"key": "t.sw", "state": "stageable", "type": "switch", "current_value": false},
            {"key": "t.n", "state": "stageable", "type": "number", "current_value": 5},
            {"key": "t.d", "state": "planned", "type": "duration", "current_value": null},
            {"key": "t.sel", "state": "stageable", "type": "select", "options": ["polling", "webhook"], "current_value": "polling"},
            {"key": "t.sec", "state": "stageable", "type": "secret-name", "current_value": null},
            {"key": "t.list", "state": "stageable", "type": "list", "current_value": ["a"]},
            {"key": "t.ro", "state": "read-only", "type": "number", "current_value": 1, "where_changed": "compose.yaml"},
        ]});
        assert_eq!(validate_stage(&inv, "t.n", &json!(7)).unwrap(), json!(5));
        assert_eq!(validate_stage(&inv, "t.sw", &json!(true)).unwrap(), json!(false));
        assert!(validate_stage(&inv, "t.d", &json!(30)).is_ok(), "planned keys can be staged");
        assert!(validate_stage(&inv, "t.sel", &json!("webhook")).is_ok());
        assert!(validate_stage(&inv, "t.sec", &json!("MY_ENV_NAME")).is_ok());
        assert!(validate_stage(&inv, "t.list", &json!(["x", "y"])).is_ok());
        assert_eq!(validate_stage(&inv, "nope", &json!(1)).unwrap_err().0, "unknown_key");
        let ro = validate_stage(&inv, "t.ro", &json!(2)).unwrap_err();
        assert_eq!(ro.0, "not_stageable");
        assert!(ro.1.contains("compose.yaml"));
        for (k, v) in [("t.sw", json!("yes")), ("t.n", json!("7")), ("t.d", json!(-1)), ("t.sel", json!("carrier-pigeon")), ("t.list", json!("a")), ("t.n", Value::Null)] {
            assert_eq!(validate_stage(&inv, k, &v).unwrap_err().0, "bad_value", "{k} {v}");
        }
        // a secret-name field cannot carry a secret: tokens and keys contain ':' or '-'
        assert_eq!(validate_stage(&inv, "t.sec", &json!("123456789:AAFakeFakeFakeFakeFakeFakeFakeFake")).unwrap_err().0, "bad_value");
        assert_eq!(validate_stage(&inv, "t.sec", &json!("sk-abcdefghijklmnop")).unwrap_err().0, "bad_value");
    }

    #[test]
    fn audit_actions_and_append() {
        let nb = Value::Null;
        assert_eq!(audit_action("POST", "/api/services/dsagents-gateway-1/restart", &nb), ("service.restart", "dsagents-gateway-1".into()));
        assert_eq!(audit_action("POST", "/api/engines/active-profile", &json!({"profile": "hybrid"})), ("engines.active-profile", "hybrid".into()));
        assert_eq!(audit_action("POST", "/api/presets", &json!({"name": "Night"})), ("preset.save", "Night".into()));
        assert_eq!(audit_action("DELETE", "/api/presets/My%20set", &nb), ("preset.delete", "My set".into()));
        assert_eq!(audit_action("POST", "/api/presets/x/apply", &nb), ("preset.apply", "x".into()));
        assert_eq!(audit_action("PUT", "/api/staged/telegram.mode", &nb), ("staged.put", "telegram.mode".into()));
        assert_eq!(audit_action("DELETE", "/api/staged", &nb).0, "staged.clear");
        assert_eq!(audit_action("POST", "/api/unknown", &nb).0, "other");

        let d = tmp("audit");
        let p = d.join("audit.jsonl");
        for i in 0..10 {
            append_capped(&p, &format!("{{\"i\":{i}}}"), 40, 3).unwrap();
        }
        let t = std::fs::read_to_string(&p).unwrap();
        assert!(t.lines().count() <= 5, "capped: {t}");
        assert!(t.lines().last().unwrap().contains("\"i\":9"), "newest line kept");
        assert!(!d.join("audit.tmp").exists(), "no temp file left behind");
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn atomic_write_replaces() {
        let d = tmp("atomic");
        let p = d.join("staged.json");
        atomic_write(&p, b"one").unwrap();
        atomic_write(&p, b"two-longer").unwrap();
        assert_eq!(std::fs::read_to_string(&p).unwrap(), "two-longer");
        assert!(!d.join("staged.tmp").exists());
        std::fs::remove_dir_all(&d).unwrap();
    }

    #[test]
    fn merge_staged_marks_settings() {
        let mut inv = json!({"settings": [{"key": "a"}, {"key": "b"}]});
        merge_staged(&mut inv, &[json!({"key": "b", "to": 3, "note": null, "at": "t"})]);
        assert!(inv["settings"][0]["staged"].is_null());
        assert_eq!(inv["settings"][1]["staged"]["to"], 3);
    }
}
