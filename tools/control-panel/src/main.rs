//! DS Agents operator control panel, backend v0.2 (axum). Serves the static UI, the registry, and the JSON API
//! frozen in the WP contract. Safe actions only: restart allow-listed services, switch the engines active profile,
//! presets. Docker is reached only through the socket proxy (`DOCKER_URL`); nothing here talks to the socket.
//! Every degradation is visible: a failed probe is state "down"/"unknown" with the error text as detail.

mod logic;
mod v2;

use axum::{
    body::Bytes,
    extract::{Path, Request, State},
    http::{header, HeaderName, HeaderValue, Method, StatusCode, Uri},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{delete, get, post, put},
    Json, Router,
};
use logic::{
    csrf_ok, decide, group_of, is_kernel_container, is_kernel_container_name, is_kernel_network_name, list_has_kernel_id,
    looks_like_container_id, preset_name_ok, rfc3339, safe_info, set_active_profile, Decision,
};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::{
    path::{Component, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};

const ORCH: &str = "dsagents-orchestrator-1";
const NOETRIX_CONSOLE: &str = "noetrix-console";

struct Cfg {
    port: u16,
    docker: String,
    noetrix_api: String,
    noetrix_console: String,
    argus: String,
    freellm: String,
    home_host: String,
    engines_host: String,
    engines_file: PathBuf,
    state_dir: PathBuf,
    workspace: PathBuf,
    static_dir: PathBuf,
    registry_dir: PathBuf,
    extra: Vec<String>,
}

struct App {
    cfg: Cfg,
    token: String,
    http: reqwest::Client,
    engines_lock: tokio::sync::Mutex<()>,
    staged_lock: tokio::sync::Mutex<()>,
    audit_lock: tokio::sync::Mutex<()>,
    stats_cache: tokio::sync::Mutex<Option<(Instant, Value)>>,
}

type S = State<Arc<App>>;
type R = Result<Json<Value>, ApiErr>;

fn env(k: &str, d: &str) -> String {
    std::env::var(k).ok().filter(|v| !v.is_empty()).unwrap_or_else(|| d.to_string())
}

fn cfg() -> Cfg {
    let port = env("PANEL_PORT", "8790").parse().expect("PANEL_PORT must be a number");
    Cfg {
        port,
        docker: env("DOCKER_URL", "http://dockerproxy:2375"),
        noetrix_api: env("NOETRIX_API", "http://host.docker.internal:8051"),
        noetrix_console: env("NOETRIX_CONSOLE", "http://host.docker.internal:8052"),
        argus: env("ARGUS_URL", "http://host.docker.internal:8787"),
        freellm: env("FREELLMAPI_URL", "http://host.docker.internal:3001"),
        home_host: env("PANEL_HOME_HOST", "A:/DS_Agents").trim_end_matches('/').to_string(),
        engines_host: env("PANEL_ENGINES_HOST", "A:/DS_Agents/app/ds_agents_engines.json"),
        engines_file: env("ENGINES_FILE", "/data/engines/ds_agents_engines.json").into(),
        state_dir: env("STATE_DIR", "/data/state").into(),
        workspace: env("WORKSPACE_DIR", "/host/workspace").into(),
        static_dir: env("STATIC_DIR", "/app/static").into(),
        registry_dir: env("REGISTRY_DIR", "/app/registry").into(),
        extra: env("PANEL_EXTRA_RESTARTABLE", "").split(',').map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).collect(),
    }
}

// ---------- errors ----------

struct ApiErr(StatusCode, &'static str, String);

impl IntoResponse for ApiErr {
    fn into_response(self) -> Response {
        (self.0, Json(json!({"ok": false, "code": self.1, "message": self.2}))).into_response()
    }
}

fn err(s: StatusCode, code: &'static str, m: impl Into<String>) -> ApiErr {
    ApiErr(s, code, m.into())
}
fn bad(code: &'static str, m: impl Into<String>) -> ApiErr {
    err(StatusCode::BAD_REQUEST, code, m.into())
}
fn internal(code: &'static str, m: impl Into<String>) -> ApiErr {
    err(StatusCode::INTERNAL_SERVER_ERROR, code, m.into())
}
fn parse<T: for<'a> Deserialize<'a>>(b: &Bytes) -> Result<T, ApiErr> {
    serde_json::from_slice(b).map_err(|e| bad("bad_json", format!("request body: {e}")))
}

// ---------- docker proxy client ----------

async fn docker_get(a: &App, path: &str) -> Result<Value, String> {
    let r = a.http.get(format!("{}{path}", a.cfg.docker)).send().await.map_err(|e| format!("docker proxy: {e}"))?;
    if !r.status().is_success() {
        return Err(format!("docker proxy: HTTP {} for GET {path}", r.status().as_u16()));
    }
    r.json().await.map_err(|e| format!("docker proxy: bad JSON: {e}"))
}

/// Kernel deny-list, layer 2 (M4a contract 13.3; layer 1 is haproxy.cfg.template, which cannot map IDs to names). Every
/// route that takes a container or network name or ID calls this first: a name matching `*-k-*` / `*_sbx_*` is refused
/// without asking docker, and an ID (hex, full or prefix) is resolved through the container list (fail closed: when the
/// list cannot be read, the ID is refused rather than waved through). Refusal is 403 `kernel_denied`.
pub(crate) async fn refuse_kernel(a: &App, id: &str) -> Result<(), ApiErr> {
    let denied = || err(StatusCode::FORBIDDEN, "kernel_denied", "kernel containers and sandbox networks are never shown or proxied");
    if is_kernel_container_name(id) || is_kernel_network_name(id) {
        return Err(denied());
    }
    if looks_like_container_id(id) {
        let list = docker_get(a, "/containers/json?all=1").await.map_err(|m| {
            err(StatusCode::BAD_GATEWAY, "docker_unreachable", format!("cannot rule out a kernel container for an ID while docker is unreachable: {m}"))
        })?;
        if list_has_kernel_id(&list, id) {
            return Err(denied());
        }
    }
    Ok(())
}

/// Err((http status, message)).
async fn docker_restart(a: &App, name: &str) -> Result<(), (u16, String)> {
    let r = a
        .http
        .post(format!("{}/containers/{name}/restart?t=10", a.cfg.docker))
        .timeout(Duration::from_secs(45))
        .send()
        .await
        .map_err(|e| (502, format!("docker proxy: {e}")))?;
    match r.status().as_u16() {
        204 | 200 => Ok(()),
        c => Err((c, format!("docker answered HTTP {c}: {}", r.text().await.unwrap_or_default().trim()))),
    }
}

// ---------- http probes ----------

struct Probe {
    status: Option<u16>,
    body: Option<String>,
    err: Option<String>,
    ms: u128,
}

impl Probe {
    fn up(&self) -> bool {
        self.status.is_some_and(|s| s < 500)
    }
    fn detail(&self) -> String {
        match (&self.status, &self.err) {
            (Some(s), _) => format!("HTTP {s} in {} ms", self.ms),
            (None, Some(e)) => e.clone(),
            _ => "no answer".into(),
        }
    }
}

async fn probe(a: &App, base: &str, path: &str) -> Probe {
    let url = &format!("{base}{path}");
    let t = Instant::now();
    match a.http.get(url).send().await {
        Ok(r) => {
            let s = r.status().as_u16();
            let body = r.text().await.ok().map(|b| b.chars().take(8000).collect());
            Probe { status: Some(s), body, err: None, ms: t.elapsed().as_millis() }
        }
        Err(e) => Probe { status: None, body: None, err: Some(format!("{url}: {e}")), ms: t.elapsed().as_millis() },
    }
}

fn http_service(id: &str, name: &str, group: &str, url: &str, p: &Probe, health: &str, lock: Option<&str>, actions: &[&str]) -> Value {
    json!({
        "id": id, "name": name, "group": group, "kind": "http",
        "state": if p.up() { "up" } else { "down" },
        "health": health,
        "detail": format!("{url} — {}", p.detail()),
        "since": null, "image": null, "project": null,
        "locked": lock.is_some(), "lock_reason": lock, "actions": actions,
    })
}

// ---------- status ----------

/// Docker's list `Status` text ("Up 3 hours (healthy)", "Up 5 s (health: starting)", "Up 1 min (unhealthy)") -> health word.
pub(crate) fn health_from_status(s: &str) -> String {
    if s.contains("(unhealthy)") {
        "unhealthy"
    } else if s.contains("(healthy)") {
        "healthy"
    } else if s.contains("(health: starting)") {
        "starting"
    } else {
        "none"
    }
    .into()
}

/// The container services, and how many kernel containers were left out (they are counted, never described: M4a 13.3).
async fn container_services(a: &App) -> Result<(Vec<Value>, usize), String> {
    let list = docker_get(a, "/containers/json?all=1").await?;
    let mut out = vec![];
    let mut kernels = 0;
    for c in list.as_array().cloned().unwrap_or_default() {
        if is_kernel_container(&c) {
            kernels += 1;
            continue;
        }
        let name = c["Names"][0].as_str().unwrap_or("").trim_start_matches('/').to_string();
        if name.is_empty() {
            continue;
        }
        let project = c["Labels"]["com.docker.compose.project"].as_str().map(String::from);
        let state = match c["State"].as_str() {
            Some(s @ ("running" | "exited" | "restarting")) => s,
            _ => "unknown",
        };
        // No per-container inspect (its Config.Env carries secrets): health comes from the list's Status text, and there
        // is no exact "since" (the Status text, e.g. "Up 3 hours", is shown as the detail instead).
        let health = health_from_status(c["Status"].as_str().unwrap_or(""));
        let since = Value::Null;
        let d = decide(&name, project.as_deref(), &a.cfg.extra);
        let (locked, lock_reason, actions) = match d {
            Decision::Allowed => (false, None, vec!["restart"]),
            Decision::Denied(r) => (true, Some(r), vec![]),
            Decision::NotListed => (true, Some("not on the restart allow-list".to_string()), vec![]),
        };
        out.push(json!({
            "id": name, "name": name, "group": group_of(&name, project.as_deref()), "kind": "container",
            "state": state, "health": health,
            "detail": c["Status"].as_str().unwrap_or(""),
            "since": since, "image": c["Image"], "project": project,
            "locked": locked, "lock_reason": lock_reason, "actions": actions,
        }));
    }
    out.sort_by(|x, y| x["name"].as_str().cmp(&y["name"].as_str()));
    Ok((out, kernels))
}

async fn status(State(a): S) -> R {
    Ok(Json(status_value(&a).await))
}

/// The /api/status document; the history sampler calls this too, so both see the same states.
async fn status_value(a: &App) -> Value {
    let (cont, na, nc, ar, fl) = tokio::join!(
        container_services(a),
        probe(a, &a.cfg.noetrix_api, "/health"),
        probe(a, &a.cfg.noetrix_console, "/"),
        probe(a, &a.cfg.argus, "/"),
        probe(a, &a.cfg.freellm, "/"),
    );
    let (mut services, kernel_containers) = match cont {
        Ok((v, k)) => (v, Some(k)),
        Err(e) => (vec![json!({
            "id": "docker-engine", "name": "docker (via socket proxy)", "group": "panel", "kind": "http",
            "state": "down", "health": "unknown", "detail": e, "since": null, "image": null, "project": null,
            "locked": true, "lock_reason": "the panel cannot list containers until the proxy answers", "actions": [],
        })], None),
    };
    // Noetrix reports its own readiness in /health; no JSON or no "ready" means unknown, not healthy.
    let nh = match na.body.as_deref().and_then(|b| serde_json::from_str::<Value>(b).ok()) {
        Some(v) if na.up() => match v["ready"].as_bool() {
            Some(true) => "healthy",
            Some(false) => "unhealthy",
            None => "unknown",
        },
        _ => "unknown",
    };
    services.push(http_service("noetrix-api", "Noetrix API", "knowledge", &a.cfg.noetrix_api, &na, nh,
        Some("Noetrix API — restart it through the Noetrix console service"), &[]));
    services.push(http_service(NOETRIX_CONSOLE, "Noetrix console (warm service)", "knowledge", &a.cfg.noetrix_console, &nc, "none",
        None, &["restart"]));
    services.push(http_service("argus", "ARGUS", "knowledge", &a.cfg.argus, &ar, "none",
        Some("ARGUS — not restartable from the panel in v0.1"), &[]));
    services.push(http_service("freellmapi-http", "FreeLLMAPI (HTTP)", "models", &a.cfg.freellm, &fl, "none",
        Some("owner's LLM proxy — never restart"), &[]));
    // Kernel containers are never listed; only how many were left out (null when the list could not be read).
    json!({"at": rfc3339(logic::now_secs()), "services": services, "kernel_containers": kernel_containers})
}

async fn restart(State(a): S, Path(id): Path<String>) -> R {
    if id.is_empty() || !id.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-')) {
        return Err(bad("bad_id", "service id has characters outside [A-Za-z0-9_.-]"));
    }
    refuse_kernel(&a, &id).await?;
    // Resolve the compose project label (so a deny rule on the project applies) when docker is reachable.
    let project = match docker_get(&a, "/containers/json?all=1").await {
        Ok(l) => l.as_array().into_iter().flatten().find(|c| c["Names"][0].as_str().is_some_and(|n| n.trim_start_matches('/') == id))
            .and_then(|c| c["Labels"]["com.docker.compose.project"].as_str().map(String::from)),
        Err(_) => None,
    };
    match decide(&id, project.as_deref(), &a.cfg.extra) {
        Decision::Denied(r) => return Err(err(StatusCode::FORBIDDEN, "denied", format!("{id} is locked: {r}"))),
        Decision::NotListed => {
            return Err(err(StatusCode::FORBIDDEN, "not_allowed", format!("{id} is not on the restart allow-list")))
        }
        Decision::Allowed => {}
    }
    if id == NOETRIX_CONSOLE {
        let r = a.http.post(format!("{}/api/service/restart", a.cfg.noetrix_console)).timeout(Duration::from_secs(20)).send().await
            .map_err(|e| err(StatusCode::BAD_GATEWAY, "noetrix_unreachable", format!("Noetrix console: {e}")))?;
        let s = r.status();
        return if s.is_success() {
            Ok(Json(json!({"ok": true, "message": "Noetrix warm service restart requested"})))
        } else {
            Err(err(StatusCode::BAD_GATEWAY, "noetrix_failed", format!("Noetrix console answered HTTP {}", s.as_u16())))
        };
    }
    match docker_restart(&a, &id).await {
        Ok(()) => Ok(Json(json!({"ok": true, "message": format!("{id} restarted")}))),
        Err((404, m)) => Err(err(StatusCode::NOT_FOUND, "not_found", m)),
        Err((_, m)) => Err(err(StatusCode::BAD_GATEWAY, "restart_failed", m)),
    }
}

// ---------- meta, features ----------

async fn meta(State(a): S) -> R {
    let ping = a.http.get(format!("{}/_ping", a.cfg.docker)).send().await;
    let proxy = if ping.is_ok_and(|r| r.status().is_success()) { "ok" } else { "down" };
    let commit = env("GIT_COMMIT", "");
    let built = std::fs::read_to_string(env("BUILT_AT_FILE", "/app/built_at")).map(|s| s.trim().to_string()).unwrap_or_else(|_| "unknown".into());
    Ok(Json(json!({
        "version": env!("CARGO_PKG_VERSION"), "port": a.cfg.port,
        "build": {"git_commit": if commit.is_empty() { Value::Null } else { json!(commit) }, "built_at": built},
        "docker_proxy": proxy,
    })))
}

async fn features(State(a): S) -> Result<Response, ApiErr> {
    let p = a.cfg.registry_dir.join("features.json");
    let b = tokio::fs::read(&p).await.map_err(|e| err(StatusCode::NOT_FOUND, "registry_missing", format!("{}: {e}", p.display())))?;
    serde_json::from_slice::<Value>(&b).map_err(|e| internal("registry_invalid", format!("features.json is not valid JSON: {e}")))?;
    Ok(([(header::CONTENT_TYPE, "application/json")], b).into_response())
}

// ---------- engines ----------

async fn read_engines(a: &App) -> Result<(String, Value), ApiErr> {
    let t = tokio::fs::read_to_string(&a.cfg.engines_file).await
        .map_err(|e| internal("engines_unreadable", format!("{}: {e}", a.cfg.engines_file.display())))?;
    let v = serde_json::from_str(&t).map_err(|e| internal("engines_invalid", format!("engines file is not valid JSON: {e}")))?;
    Ok((t, v))
}

/// Flatten a tier/role entry to {provider, model, effort}; a "model_from_preferences" tier resolves to the provider's first preference.
fn engine_entry(v: &Value, providers: &Value) -> Value {
    let provider = v["provider"].as_str();
    let model = v["model"].as_str().map(String::from).or_else(|| {
        let pref = v["model_from_preferences"].as_str()?;
        providers[provider?]["model_preferences"][pref][0].as_str().map(String::from)
    });
    json!({"provider": provider, "model": model, "effort": v["effort"].as_str()})
}

async fn engines(State(a): S) -> R {
    let (_, d) = read_engines(&a).await?;
    let mut profiles = Map::new();
    let mut roles: Vec<String> = ["cheap", "strong", "frontier", "judge"].map(String::from).to_vec();
    for (pn, p) in d["profiles"].as_object().into_iter().flatten() {
        let mut m = Map::new();
        for (t, v) in p["tiers"].as_object().into_iter().flatten() {
            m.insert(t.clone(), engine_entry(v, &d["providers"]));
        }
        for (r, v) in p["roles"].as_object().into_iter().flatten() {
            m.insert(r.clone(), engine_entry(if v["primary"].is_object() { &v["primary"] } else { v }, &d["providers"]));
            if !roles.contains(r) {
                roles.push(r.clone());
            }
        }
        profiles.insert(pn.clone(), Value::Object(m));
    }
    let mut providers = Map::new();
    for (n, p) in d["providers"].as_object().into_iter().flatten() {
        providers.insert(n.clone(), json!({"base_url_env": p["base_url_env"].as_str(), "api_key_env": p["api_key_env"].as_str(), "kind": p["kind"].as_str()}));
    }
    Ok(Json(json!({
        "active_profile": d["active_profile"], "profiles": profiles, "providers": providers, "roles": roles,
        "host_file": a.cfg.engines_host,
        "note": "Provider entries show env var NAMES only. A profile switch needs an orchestrator restart to take effect.",
    })))
}

struct Switched {
    previous: String,
    changed: bool,
    backup: Option<String>,
}

/// Targeted edit of the active_profile line, backed up first, written in place (single-file bind mount: no rename).
async fn switch_profile(a: &App, profile: &str) -> Result<Switched, ApiErr> {
    let _g = a.engines_lock.lock().await;
    let (text, doc) = read_engines(a).await?;
    let previous = doc["active_profile"].as_str().unwrap_or("").to_string();
    let (_, new_text) = set_active_profile(&text, profile).map_err(|m| bad("bad_profile", m))?;
    if previous == profile {
        return Ok(Switched { previous, changed: false, backup: None });
    }
    let dir = a.cfg.state_dir.join("backups");
    tokio::fs::create_dir_all(&dir).await.map_err(|e| internal("backup_failed", format!("{}: {e}", dir.display())))?;
    let fname = format!("ds_agents_engines.{}.json", rfc3339(logic::now_secs()).replace([':', '-'], ""));
    tokio::fs::write(dir.join(&fname), &text).await.map_err(|e| internal("backup_failed", format!("{fname}: {e}")))?;
    let backup_host = format!("{}/app/var/panel/backups/{fname}", a.cfg.home_host);
    write_in_place(a, &new_text, &text, &backup_host).await?;
    // Verify; if the file is not what we meant, put the backup content back before reporting.
    let ok = tokio::fs::read_to_string(&a.cfg.engines_file).await.ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .is_some_and(|v| v["active_profile"] == profile);
    if !ok {
        write_in_place(a, &text, &text, &backup_host).await?;
        return Err(internal("verify_failed", "engines file did not verify after the edit; the previous content was restored"));
    }
    Ok(Switched { previous, changed: true, backup: Some(backup_host) })
}

/// Overwrite from offset 0 with no truncate, then cut to the new length and fsync. The file is never empty at any point.
fn overwrite(f: &mut std::fs::File, bytes: &[u8]) -> std::io::Result<()> {
    use std::io::{Seek, SeekFrom, Write};
    f.seek(SeekFrom::Start(0))?;
    f.write_all(bytes)?;
    f.set_len(bytes.len() as u64)?;
    f.sync_all()
}

/// In-place replace of a single-file bind mount (rename is impossible there). If `write` fails, `orig` is written back
/// (best effort) and the error names the backup. `write` is a parameter so the rollback can be tested with an injected failure.
fn replace_file(
    path: &std::path::Path,
    new: &str,
    orig: &str,
    backup: &str,
    write: impl Fn(&mut std::fs::File, &[u8]) -> std::io::Result<()>,
) -> Result<(), String> {
    let mut f = std::fs::OpenOptions::new().read(true).write(true).open(path).map_err(|e| format!("{}: {e}", path.display()))?;
    match write(&mut f, new.as_bytes()) {
        Ok(()) => Ok(()),
        Err(e) => match overwrite(&mut f, orig.as_bytes()) {
            Ok(()) => Err(format!("write failed ({e}); the previous content was restored. Backup: {backup}")),
            Err(e2) => Err(format!(
                "write failed ({e}) and the restore failed too ({e2}); the engines file may be damaged. Restore it from the backup: {backup}"
            )),
        },
    }
}

async fn write_in_place(a: &App, new: &str, orig: &str, backup: &str) -> Result<(), ApiErr> {
    let (path, new, orig, backup) = (a.cfg.engines_file.clone(), new.to_string(), orig.to_string(), backup.to_string());
    tokio::task::spawn_blocking(move || replace_file(&path, &new, &orig, &backup, overwrite))
        .await
        .map_err(|e| internal("engines_write_failed", format!("write task: {e}")))?
        .map_err(|m| internal("engines_write_failed", m))
}

#[derive(Deserialize)]
struct SwitchBody {
    profile: String,
    #[serde(default)]
    restart_orchestrator: bool,
}

async fn set_profile(State(a): S, body: Bytes) -> R {
    let b: SwitchBody = parse(&body)?;
    let sw = switch_profile(&a, &b.profile).await?;
    let mut restarted = false;
    let mut message = if sw.changed { format!("active profile is now {}", b.profile) } else { format!("{} was already active; nothing changed", b.profile) };
    if sw.changed && b.restart_orchestrator {
        docker_restart(&a, ORCH).await.map_err(|(_, m)| {
            err(StatusCode::BAD_GATEWAY, "restart_failed", format!(
                "profile WAS switched to {} (backup {}), but the orchestrator restart failed: {m}", b.profile, sw.backup.as_deref().unwrap_or("-")))
        })?;
        restarted = true;
        message.push_str("; orchestrator restarted");
    } else if sw.changed {
        message.push_str("; restart the orchestrator for it to take effect");
    }
    Ok(Json(json!({"ok": true, "previous": sw.previous, "active": b.profile, "backup": sw.backup, "restarted": restarted, "message": message})))
}

// ---------- presets ----------

fn preset_path(a: &App, name: &str) -> Result<PathBuf, ApiErr> {
    if !preset_name_ok(name) {
        return Err(bad("bad_name", "preset name must match ^[A-Za-z0-9 _.-]{1,48}$"));
    }
    Ok(a.cfg.state_dir.join("presets").join(format!("{name}.json")))
}

async fn presets_list(State(a): S) -> R {
    let dir = a.cfg.state_dir.join("presets");
    let mut out: Vec<Value> = vec![];
    if let Ok(mut rd) = tokio::fs::read_dir(&dir).await {
        while let Ok(Some(e)) = rd.next_entry().await {
            let p = e.path();
            if p.extension().and_then(|x| x.to_str()) != Some("json") {
                continue;
            }
            match tokio::fs::read(&p).await.ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok()) {
                Some(v) => out.push(v),
                // An unreadable preset is listed as such instead of vanishing.
                None => out.push(json!({"name": p.file_stem().and_then(|s| s.to_str()).unwrap_or("?"), "created_at": null,
                    "engines_profile": null, "theme": null, "ui": {"motion": null, "density": null, "refresh_s": null},
                    "note": "UNREADABLE preset file (invalid JSON)"})),
            }
        }
    } else if tokio::fs::metadata(&a.cfg.state_dir).await.is_err() {
        return Err(internal("state_missing", format!("state dir {} is not mounted", a.cfg.state_dir.display())));
    }
    out.sort_by(|x, y| x["name"].as_str().cmp(&y["name"].as_str()));
    Ok(Json(json!({"presets": out})))
}

#[derive(Deserialize)]
struct UiIn {
    motion: Option<String>,
    density: Option<String>,
    refresh_s: Option<u32>,
}
#[derive(Deserialize)]
struct PresetIn {
    name: String,
    engines_profile: Option<String>,
    theme: Option<String>,
    ui: Option<UiIn>,
    note: Option<String>,
    staged: Option<Vec<Value>>,
}

fn short(v: &Option<String>, field: &str, max: usize) -> Result<(), ApiErr> {
    match v {
        Some(s) if s.chars().count() > max || s.chars().any(|c| c.is_control()) => Err(bad("bad_field", format!("{field}: at most {max} chars, no control characters"))),
        _ => Ok(()),
    }
}

async fn preset_save(State(a): S, body: Bytes) -> R {
    let p: PresetIn = parse(&body)?;
    let path = preset_path(&a, &p.name)?;
    short(&p.engines_profile, "engines_profile", 64)?;
    short(&p.theme, "theme", 48)?;
    short(&p.note, "note", 300)?;
    let ui = p.ui.unwrap_or(UiIn { motion: None, density: None, refresh_s: None });
    short(&ui.motion, "ui.motion", 24)?;
    short(&ui.density, "ui.density", 24)?;
    if ui.refresh_s.is_some_and(|r| !(1..=3600).contains(&r)) {
        return Err(bad("bad_field", "ui.refresh_s must be 1..3600"));
    }
    if let Some(ep) = &p.engines_profile {
        let (_, d) = read_engines(&a).await?;
        if !d["profiles"].as_object().is_some_and(|m| m.contains_key(ep)) {
            return Err(bad("bad_profile", format!("unknown engines profile '{ep}'")));
        }
    }
    let mut doc = json!({"name": p.name, "created_at": rfc3339(logic::now_secs()), "engines_profile": p.engines_profile, "theme": p.theme,
        "ui": {"motion": ui.motion, "density": ui.density, "refresh_s": ui.refresh_s}, "note": p.note});
    if let Some(items) = &p.staged {
        let ok = v2::validate_preset_staged(&a, items).await?;
        doc["staged"] = ok.into_iter().map(|(k, _, to, note)| json!({"key": k, "to": to, "note": note})).collect();
    }
    let dir = a.cfg.state_dir.join("presets");
    tokio::fs::create_dir_all(&dir).await.map_err(|e| internal("preset_write_failed", format!("{}: {e}", dir.display())))?;
    tokio::fs::write(&path, serde_json::to_vec_pretty(&doc).unwrap()).await.map_err(|e| internal("preset_write_failed", e.to_string()))?;
    Ok(Json(json!({"ok": true})))
}

async fn preset_delete(State(a): S, Path(name): Path<String>) -> R {
    let path = preset_path(&a, &name)?;
    match tokio::fs::remove_file(&path).await {
        Ok(()) => Ok(Json(json!({"ok": true}))),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Err(err(StatusCode::NOT_FOUND, "not_found", format!("no preset named '{name}'"))),
        Err(e) => Err(internal("preset_delete_failed", e.to_string())),
    }
}

#[derive(Deserialize, Default)]
struct ApplyBody {
    #[serde(default)]
    restart_orchestrator: bool,
}

async fn preset_apply(State(a): S, Path(name): Path<String>, body: Bytes) -> R {
    let path = preset_path(&a, &name)?;
    let ab: ApplyBody = if body.is_empty() { ApplyBody::default() } else { parse(&body)? };
    let raw = tokio::fs::read(&path).await.map_err(|e| err(StatusCode::NOT_FOUND, "not_found", format!("preset '{name}': {e}")))?;
    let p: Value = serde_json::from_slice(&raw).map_err(|e| internal("preset_invalid", format!("preset '{name}' is not valid JSON: {e}")))?;
    // Validate the staged list first so a bad one cannot leave the preset half applied.
    let staged = match p["staged"].as_array() {
        Some(items) => Some(v2::validate_preset_staged(&a, items).await?),
        None => None,
    };
    let mut applied = Map::new();
    let mut message = format!("preset '{name}' applied");
    if let Some(ep) = p["engines_profile"].as_str() {
        let sw = switch_profile(&a, ep).await?;
        applied.insert("engines_profile".into(), json!(ep));
        if sw.changed && ab.restart_orchestrator {
            docker_restart(&a, ORCH).await.map_err(|(_, m)| err(StatusCode::BAD_GATEWAY, "restart_failed",
                format!("profile WAS switched to {ep}, but the orchestrator restart failed: {m}")))?;
            message.push_str("; orchestrator restarted");
        } else if sw.changed {
            message.push_str("; restart the orchestrator for the profile to take effect");
        }
    }
    if let Some(items) = staged {
        let n = v2::replace_staged(&a, items).await?;
        applied.insert("staged".into(), json!(n));
        message.push_str(&format!("; {n} staged change(s) replaced (not applied to the system)"));
    }
    for k in ["theme", "ui"] {
        if !p[k].is_null() {
            applied.insert(k.into(), p[k].clone());
        }
    }
    Ok(Json(json!({"ok": true, "applied": applied, "message": message})))
}

// ---------- paths ----------

fn item(name: &str, host: Option<String>, cont: Option<&str>, kind: &str, exists: Option<bool>, status: &str, ms: Option<&str>, note: &str) -> Value {
    json!({"name": name, "host_path": host, "container_path": cont, "kind": kind, "exists": exists, "status": status, "milestone": ms, "note": note})
}

async fn paths(State(a): S) -> R {
    let h = &a.cfg.home_host;
    let ex = |p: PathBuf| async move { tokio::fs::metadata(p).await.is_ok() };
    let ws = a.cfg.workspace.clone();
    let (ws_ok, inbox_ok, drop_ok, proj_ok, eng_ok) =
        tokio::join!(ex(ws.clone()), ex(ws.join("inbox")), ex(ws.join("inbox").join("drop")), ex(ws.join("projects")), ex(a.cfg.engines_file.clone()));
    let state_ok = ex(a.cfg.state_dir.clone()).await;
    let f = |p: &str| Some(format!("{h}/{p}"));
    let groups = json!([
        {"group": "Home", "items": [
            item("DS_AGENTS_HOME", Some(h.clone()), None, "folder", None, "active", None, "Root every other host path derives from (config.paths())"),
        ]},
        {"group": "Source checkout (host)", "items": [
            item("app (git checkout)", f("app"), None, "folder", None, "active", None, "Not mounted into the panel; shown for orientation"),
            item("config", f("app/config"), None, "folder", None, "active", None, "ds_agents.config.paths().config"),
            item("cookbooks", f("app/cookbooks"), None, "folder", None, "active", None, "Cookbook content: the T1 drafts since M4; the T2 cookbooks come with M5 (docs/COOKBOOKS.md)"),
            item("skills", f("app/skills"), None, "folder", None, "active", None, "Skill packs"),
            item("engines file", Some(a.cfg.engines_host.clone()), Some(&a.cfg.engines_file.to_string_lossy()), "file", Some(eng_ok), "active", None, "Active profile is switched here, in place, with a backup"),
        ]},
        {"group": "Workspace", "items": [
            item("workspace", f("workspace"), Some(&ws.to_string_lossy()), "folder", Some(ws_ok), "active", None, "Mounted read-only into the panel"),
            item("inbox", f("workspace/inbox"), Some(&ws.join("inbox").to_string_lossy()), "folder", Some(inbox_ok), "active", None, "Files the bot saves from Telegram (workspace/inbox/<date>/...)"),
            item("inbox drop", f("workspace/inbox/drop"), Some(&ws.join("inbox").join("drop").to_string_lossy()), "folder", Some(drop_ok), "active", Some("M4"), "Large files you copy in yourself (Google Drive for desktop or LocalSend); /inbox lists them"),
            item("published projects", f("workspace/projects"), Some(&ws.join("projects").to_string_lossy()), "folder", Some(proj_ok), "active", None, "Deliverables per project: workspace/projects/<id>"),
        ]},
        {"group": "Runtime", "items": [
            item("logs", f("runtime/logs"), None, "folder", None, "active", None, "ds_agents.config.paths().logs"),
            item("cache", f("runtime/cache"), None, "folder", None, "active", None, "ds_agents.config.paths().cache"),
            item("tmp / caches", Some("A:/DS_Vault/caches/tmp".into()), None, "folder", None, "active", None, "Scratch space for tools and sessions"),
            item("images (kernel pins)", f("runtime/images"), None, "folder", None, "active", Some("M4"), "images.v1.json: the kernel images sandboxd may start; written by dsa images build, read-only in sandboxd and the orchestrator"),
            item("host (PC snapshot)", f("runtime/host"), None, "folder", None, "active", Some("M4"), "host_snapshot.json from the dsa-host-snapshot Windows task; sandboxd reads it to decide if the PC has room for kernels"),
        ]},
        {"group": "Docker volumes", "items": [
            item("dsa_cas", None, Some("/srv/dsa/cas"), "volume", None, "active", None, "Content-addressed artifact store; no host path"),
            item("dsa_projects", None, Some("/srv/dsa/projects"), "volume", None, "active", Some("M4"), "Every project's /work (named <stack>_projects, external: compose never creates or deletes it); no host path"),
            item("dsa_egress_grants / dsa_egress_log", None, None, "volume", None, "planned", Some("M4"), "Shared by sandboxd and the egress proxy; unused while egress stays cut"),
            item("dsa_pg", None, Some("/var/lib/postgresql/data"), "volume", None, "active", None, "Postgres data; locked in v0.1"),
        ]},
        {"group": "Panel state", "items": [
            item("panel state", f("app/var/panel"), Some(&a.cfg.state_dir.to_string_lossy()), "folder", Some(state_ok), "active", None, "Presets and engines backups (git-ignored under var/)"),
            item("presets", f("app/var/panel/presets"), Some(&a.cfg.state_dir.join("presets").to_string_lossy()), "folder", None, "active", None, "One JSON file per preset"),
            item("engines backups", f("app/var/panel/backups"), Some(&a.cfg.state_dir.join("backups").to_string_lossy()), "folder", None, "active", None, "Previous engines file content before each switch"),
        ]},
        {"group": "Knowledge and models (services)", "items": [
            item("Noetrix API", Some("http://127.0.0.1:8051".into()), Some(&a.cfg.noetrix_api), "url", None, "active", None, "Grounding service (host)"),
            item("Noetrix console", Some("http://127.0.0.1:8052".into()), Some(&a.cfg.noetrix_console), "url", None, "active", None, "Warm-service management"),
            item("ARGUS", Some("http://127.0.0.1:8787".into()), Some(&a.cfg.argus), "url", None, "active", None, "Research service (host); wired to the bot in M6"),
            item("FreeLLMAPI", Some("http://127.0.0.1:3001".into()), Some(&a.cfg.freellm), "url", None, "active", None, "Owner's free LLM proxy"),
        ]},
        {"group": "Cloud and remote", "items": [
            item("Cloudflare tunnel (Mini App)", None, None, "cloud", None, "planned", Some("M7"), "Public HTTPS entry for the Telegram Mini App console"),
            item("VPS / AWS host", None, None, "cloud", None, "planned", Some("beyond"), "Move of the whole stack off the PC"),
            item("Object storage (CAS offsite)", None, None, "cloud", None, "planned", Some("M10"), "Offsite copy of artifacts and database dumps"),
            item("Managed Postgres", None, None, "cloud", None, "planned", Some("beyond"), "Replaces the local dsa_pg volume"),
        ]},
    ]);
    Ok(Json(json!({"home_host": h, "groups": groups})))
}

// ---------- deliverables ----------

async fn deliverables(State(a): S) -> R {
    let root = a.cfg.workspace.join("projects");
    let root_host = format!("{}/workspace/projects", a.cfg.home_host);
    let mut projects = vec![];
    let mut note = String::from("Files under workspace/projects/<id>, at most 500 per project, 6 levels deep.");
    match tokio::fs::read_dir(&root).await {
        Ok(mut rd) => {
            while let Ok(Some(e)) = rd.next_entry().await {
                if !e.file_type().await.is_ok_and(|t| t.is_dir()) {
                    continue;
                }
                let id = e.file_name().to_string_lossy().to_string();
                let (files, capped) = walk(e.path()).await;
                if capped {
                    note.push_str(&format!(" Project {id} was capped at 500 files."));
                }
                projects.push(json!({"id": id, "files": files}));
            }
            projects.sort_by(|x, y| x["id"].as_str().cmp(&y["id"].as_str()));
        }
        Err(e) => note = format!("no deliverables folder readable at {}: {e}", root.display()),
    }
    Ok(Json(json!({"root_host": root_host, "projects": projects, "note": note})))
}

async fn walk(base: PathBuf) -> (Vec<Value>, bool) {
    let (mut files, mut stack) = (vec![], vec![(base.clone(), 0u8)]);
    while let Some((dir, depth)) = stack.pop() {
        let Ok(mut rd) = tokio::fs::read_dir(&dir).await else { continue };
        while let Ok(Some(e)) = rd.next_entry().await {
            let Ok(t) = e.file_type().await else { continue };
            if t.is_dir() && depth < 6 {
                stack.push((e.path(), depth + 1));
            } else if t.is_file() {
                if files.len() >= 500 {
                    return (files, true);
                }
                let Ok(m) = e.metadata().await else { continue };
                let secs = m.modified().ok().and_then(|x| x.duration_since(std::time::UNIX_EPOCH).ok()).map(|d| d.as_secs() as i64);
                let rel = e.path().strip_prefix(&base).map(|p| p.to_string_lossy().replace('\\', "/")).unwrap_or_default();
                files.push(json!({"path": rel, "size": m.len(), "modified": secs.map(rfc3339)}));
            }
        }
    }
    files.sort_by(|x, y| x["path"].as_str().cmp(&y["path"].as_str()));
    (files, false)
}

// ---------- knowledge ----------

async fn knowledge(State(a): S) -> R {
    let (na, nc, ar) = tokio::join!(
        probe(&a, &a.cfg.noetrix_api, "/health"),
        probe(&a, &a.cfg.noetrix_console, "/"),
        probe(&a, &a.cfg.argus, "/"),
    );
    let s = |p: &Probe| if p.up() { "up" } else { "down" };
    let mut info = na.body.as_deref().and_then(|b| serde_json::from_str::<Value>(b).ok()).map(|v| safe_info(&v)).unwrap_or_default();
    for (k, p) in [("api_probe", &na), ("console_probe", &nc)] {
        info.insert(k.into(), json!(p.detail()));
    }
    let mut ainfo = Map::new();
    ainfo.insert("probe".into(), json!(ar.detail()));
    if let Some(c) = ar.status {
        ainfo.insert("http_status".into(), json!(c));
    }
    Ok(Json(json!({
        "noetrix": {"api_url": a.cfg.noetrix_api, "console_url": a.cfg.noetrix_console, "api_health": s(&na), "console_health": s(&nc), "info": info},
        "argus": {"url": a.cfg.argus, "health": s(&ar), "info": ainfo},
    })))
}

// ---------- static, headers, guard ----------

fn mime(p: &std::path::Path) -> &'static str {
    match p.extension().and_then(|e| e.to_str()).unwrap_or("") {
        "html" => "text/html; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "js" | "mjs" => "text/javascript; charset=utf-8",
        "json" | "map" | "webmanifest" => "application/json",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        "ico" => "image/x-icon",
        "woff2" => "font/woff2",
        "woff" => "font/woff",
        "txt" => "text/plain; charset=utf-8",
        _ => "application/octet-stream",
    }
}

async fn fallback(State(a): S, method: Method, uri: Uri) -> Response {
    let path = uri.path();
    if path.starts_with("/api/") {
        return err(StatusCode::NOT_FOUND, "no_such_route", format!("{method} {path}")).into_response();
    }
    if method != Method::GET && method != Method::HEAD {
        return err(StatusCode::METHOD_NOT_ALLOWED, "method_not_allowed", method.to_string()).into_response();
    }
    let rel = if path == "/" { "index.html" } else { path.trim_start_matches('/') };
    let rel = PathBuf::from(rel);
    if rel.components().any(|c| !matches!(c, Component::Normal(_))) || rel.to_string_lossy().contains('\\') {
        return err(StatusCode::BAD_REQUEST, "bad_path", "path escapes the static root").into_response();
    }
    let full = a.cfg.static_dir.join(&rel);
    match tokio::fs::read(&full).await {
        Ok(b) => ([(header::CONTENT_TYPE, mime(&full)), (header::CACHE_CONTROL, "no-cache")], b).into_response(),
        Err(_) => err(StatusCode::NOT_FOUND, "not_found", format!("/{}", rel.display())).into_response(),
    }
}

async fn guard(State(a): S, req: Request, next: Next) -> Response {
    let write = !matches!(*req.method(), Method::GET | Method::HEAD | Method::OPTIONS);
    let mut res = if !csrf_ok(req.headers(), a.cfg.port, &a.token, write) {
        err(StatusCode::FORBIDDEN, "csrf", "refused: Host must be 127.0.0.1/localhost:<port>; writes need the X-DSA-Panel token and an own Origin/Referer").into_response()
    } else {
        next.run(req).await
    };
    let h = res.headers_mut();
    for (k, v) in [
        ("content-security-policy", "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; font-src 'self'; frame-ancestors 'none'"),
        ("x-content-type-options", "nosniff"),
        ("referrer-policy", "no-referrer"),
    ] {
        h.insert(HeaderName::from_static(k), HeaderValue::from_static(v));
    }
    res
}

/// The write token: 64 hex chars in `<state>/panel.token` (host: app/var/panel/panel.token, mode 0600, mounted only here).
/// Reused across restarts so the desktop shortcut stays valid; created from /dev/urandom on first start. Never logged.
fn load_token(dir: &std::path::Path) -> String {
    use std::io::{Read, Write};
    use std::os::unix::fs::OpenOptionsExt;
    let path = dir.join("panel.token");
    if let Ok(t) = std::fs::read_to_string(&path) {
        let t = t.trim().to_string();
        if t.len() == 64 && t.bytes().all(|b| b.is_ascii_hexdigit()) {
            return t;
        }
    }
    let mut raw = [0u8; 32];
    std::fs::File::open("/dev/urandom").and_then(|mut f| f.read_exact(&mut raw)).expect("cannot read /dev/urandom for the panel token");
    let t: String = raw.iter().map(|b| format!("{b:02x}")).collect();
    std::fs::OpenOptions::new().write(true).create(true).truncate(true).mode(0o600).open(&path)
        .and_then(|mut f| f.write_all(t.as_bytes()).and_then(|_| f.sync_all()))
        .unwrap_or_else(|e| panic!("cannot write the panel token to {}: {e}", path.display()));
    t
}

/// `--healthcheck`: GET /api/meta on loopback with std only (no curl in the runtime image); exit 0 on HTTP 200.
fn healthcheck(port: u16) -> ! {
    use std::io::{Read, Write};
    let ok = std::net::TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_secs(2)).ok().and_then(|mut s| {
        s.set_read_timeout(Some(Duration::from_secs(3))).ok()?;
        s.write_all(format!("GET /api/meta HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\n\r\n").as_bytes()).ok()?;
        let mut buf = String::new();
        s.read_to_string(&mut buf).ok()?;
        buf.starts_with("HTTP/1.0 200").then_some(()).or(buf.starts_with("HTTP/1.1 200").then_some(()))
    });
    std::process::exit(if ok.is_some() { 0 } else { 1 })
}

#[tokio::main]
async fn main() {
    let cfg = cfg();
    if std::env::args().any(|a| a == "--healthcheck") {
        healthcheck(cfg.port);
    }
    let http = reqwest::Client::builder().timeout(Duration::from_secs(2)).build().expect("http client");
    let port = cfg.port;
    let token = load_token(&cfg.state_dir);
    let app = Arc::new(App {
        cfg,
        http,
        token,
        engines_lock: tokio::sync::Mutex::new(()),
        staged_lock: tokio::sync::Mutex::new(()),
        audit_lock: tokio::sync::Mutex::new(()),
        stats_cache: tokio::sync::Mutex::new(None),
    });
    tokio::spawn(v2::sampler(app.clone()));
    let router = Router::new()
        .route("/api/meta", get(meta))
        .route("/api/status", get(status))
        .route("/api/services/{id}/restart", post(restart))
        .route("/api/engines", get(engines))
        .route("/api/engines/active-profile", post(set_profile))
        .route("/api/presets", get(presets_list).post(preset_save))
        .route("/api/presets/{name}/apply", post(preset_apply))
        .route("/api/presets/{name}", delete(preset_delete))
        .route("/api/paths", get(paths))
        .route("/api/deliverables", get(deliverables))
        .route("/api/features", get(features))
        .route("/api/knowledge", get(knowledge))
        .route("/api/logs/{id}", get(v2::logs))
        .route("/api/stats", get(v2::stats))
        .route("/api/history", get(v2::history))
        .route("/api/audit", get(v2::audit_list))
        .route("/api/settings", get(v2::settings))
        .route("/api/telegram", get(v2::telegram))
        .route("/api/staged", get(v2::staged_list).delete(v2::staged_clear))
        .route("/api/staged/{key}", put(v2::staged_put).delete(v2::staged_delete))
        .fallback(fallback)
        .layer(middleware::from_fn_with_state(app.clone(), v2::audit_mw))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app);
    let l = tokio::net::TcpListener::bind(("0.0.0.0", port)).await.expect("bind");
    eprintln!("dsa-panel {} listening on 0.0.0.0:{port}", env!("CARGO_PKG_VERSION"));
    axum::serve(l, router).await.expect("serve");
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmp(name: &str) -> PathBuf {
        let n = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos();
        std::env::temp_dir().join(format!("dsa-panel-test-{}-{n}-{name}", std::process::id()))
    }

    fn test_app(docker: String) -> App {
        let cfg = Cfg {
            port: 8790,
            docker,
            noetrix_api: String::new(),
            noetrix_console: String::new(),
            argus: String::new(),
            freellm: String::new(),
            home_host: String::new(),
            engines_host: String::new(),
            engines_file: PathBuf::new(),
            state_dir: PathBuf::new(),
            workspace: PathBuf::new(),
            static_dir: PathBuf::new(),
            registry_dir: PathBuf::new(),
            extra: vec![],
        };
        App {
            cfg,
            token: String::new(),
            http: reqwest::Client::builder().timeout(Duration::from_secs(2)).build().unwrap(),
            engines_lock: tokio::sync::Mutex::new(()),
            staged_lock: tokio::sync::Mutex::new(()),
            audit_lock: tokio::sync::Mutex::new(()),
            stats_cache: tokio::sync::Mutex::new(None),
        }
    }

    /// A fake docker API on a local port: answers every request with `status` and `body`; counts the requests it saw.
    async fn fake_docker(status: u16, body: String) -> (String, Arc<std::sync::atomic::AtomicUsize>) {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let l = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let url = format!("http://{}", l.local_addr().unwrap());
        let hits = Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let h = hits.clone();
        tokio::spawn(async move {
            loop {
                let Ok((mut s, _)) = l.accept().await else { return };
                h.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
                let mut buf = [0u8; 4096];
                let _ = s.read(&mut buf).await;
                let resp = format!("HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len());
                let _ = s.write_all(resp.as_bytes()).await;
            }
        });
        (url, hits)
    }

    fn code(e: ApiErr) -> (StatusCode, &'static str) {
        (e.0, e.1)
    }

    #[tokio::test]
    async fn kernel_name_is_refused_without_asking_docker() {
        let (url, hits) = fake_docker(200, "[]".into()).await;
        let a = test_app(url);
        for n in ["dsagents-k-demo-python-0123456789ab", "DSAGENTS-K-X", "dsa-test-k-denycheck", "dsagents_sbx_demo"] {
            let e = refuse_kernel(&a, n).await.unwrap_err();
            assert_eq!(code(e), (StatusCode::FORBIDDEN, "kernel_denied"), "{n}");
        }
        assert_eq!(hits.load(std::sync::atomic::Ordering::SeqCst), 0, "a name is decided locally");
        // a normal name passes without a docker call too
        assert!(refuse_kernel(&a, "dsagents-gateway-1").await.is_ok());
        assert_eq!(hits.load(std::sync::atomic::Ordering::SeqCst), 0);
    }

    #[tokio::test]
    async fn kernel_id_is_refused_through_the_container_list() {
        let kid = "a".repeat(12) + &"1".repeat(52);
        let nid = "b".repeat(12) + &"2".repeat(52);
        let list = json!([
            {"Id": kid, "Names": ["/dsagents-k-demo-python-0123456789ab"], "Labels": {"dsa.kernel": "1"}},
            {"Id": nid, "Names": ["/dsagents-gateway-1"], "Labels": {}},
        ]);
        let (url, hits) = fake_docker(200, list.to_string()).await;
        let a = test_app(url);
        for id in [kid.as_str(), &kid[..12], "aaa"] {
            let e = refuse_kernel(&a, id).await.unwrap_err();
            assert_eq!(code(e), (StatusCode::FORBIDDEN, "kernel_denied"), "{id}");
        }
        assert!(refuse_kernel(&a, &nid).await.is_ok(), "a normal container by ID is not refused");
        assert!(refuse_kernel(&a, &nid[..12]).await.is_ok());
        assert_eq!(hits.load(std::sync::atomic::Ordering::SeqCst), 5, "each ID was resolved through the list");
    }

    #[tokio::test]
    async fn id_is_refused_when_docker_cannot_say_whether_it_is_a_kernel() {
        let (url, _) = fake_docker(500, "{}".into()).await;
        let e = refuse_kernel(&test_app(url), &"c".repeat(64)).await.unwrap_err();
        assert_eq!(code(e), (StatusCode::BAD_GATEWAY, "docker_unreachable"), "fail closed, never waved through");
        // nothing listening at all
        let e = refuse_kernel(&test_app("http://127.0.0.1:1".into()), "deadbeef").await.unwrap_err();
        assert_eq!(code(e), (StatusCode::BAD_GATEWAY, "docker_unreachable"));
    }

    #[tokio::test]
    async fn service_list_omits_kernels_and_counts_them() {
        let list = json!([
            {"Id": "a1", "Names": ["/dsagents-k-demo-python-0123456789ab"], "Labels": {}, "State": "running", "Status": "Up 1 minute", "Image": "dsa/ds-py"},
            {"Id": "a2", "Names": ["/renamed"], "Labels": {"dsa.kernel": "1"}, "State": "running", "Status": "Up 1 minute", "Image": "dsa/ds-py"},
            {"Id": "b1", "Names": ["/dsagents-gateway-1"], "Labels": {}, "State": "running", "Status": "Up 1 hour (healthy)", "Image": "dsa/core"},
        ]);
        let (url, _) = fake_docker(200, list.to_string()).await;
        let (services, kernels) = container_services(&test_app(url)).await.unwrap();
        assert_eq!(kernels, 2);
        assert_eq!(services.len(), 1);
        assert_eq!(services[0]["name"], "dsagents-gateway-1");
        assert!(!Value::Array(services).to_string().contains("-k-"), "no kernel detail anywhere in the list");
    }

    #[test]
    fn replace_file_swaps_content_and_shortens() {
        let p = tmp("ok");
        std::fs::write(&p, "a long original content").unwrap();
        replace_file(&p, "short", "a long original content", "bk", overwrite).unwrap();
        assert_eq!(std::fs::read_to_string(&p).unwrap(), "short");
        std::fs::remove_file(&p).unwrap();
    }

    #[test]
    fn failed_write_after_truncate_restores_the_original_bytes() {
        let p = tmp("rollback");
        let orig = "{\"active_profile\": \"a\", \"padding\": \"xxxxxxxxxxxxxxxxxxxxxxxx\"}";
        std::fs::write(&p, orig).unwrap();
        // injected failure with the shape of a mid-write I/O error: truncate, write half, error
        let flaky = |f: &mut std::fs::File, b: &[u8]| -> std::io::Result<()> {
            use std::io::Write;
            f.set_len(0)?;
            f.write_all(&b[..b.len() / 2])?;
            Err(std::io::Error::other("injected disk error"))
        };
        let e = replace_file(&p, "{\"active_profile\": \"b\"}", orig, "A:/backup/x.json", flaky).unwrap_err();
        assert_eq!(std::fs::read_to_string(&p).unwrap(), orig, "original bytes survive");
        assert!(e.contains("injected disk error") && e.contains("restored") && e.contains("A:/backup/x.json"), "{e}");
        std::fs::remove_file(&p).unwrap();
    }

    #[test]
    fn missing_file_is_an_error_not_a_create() {
        let p = tmp("absent");
        assert!(replace_file(&p, "x", "y", "bk", overwrite).is_err());
        assert!(!p.exists(), "replace_file must not create the engines file");
    }

    #[test]
    fn token_is_created_once_and_reused() {
        let d = tmp("tokdir");
        std::fs::create_dir_all(&d).unwrap();
        let t1 = load_token(&d);
        assert_eq!(t1.len(), 64);
        assert!(t1.bytes().all(|b| b.is_ascii_hexdigit()));
        assert_eq!(load_token(&d), t1, "stable across restarts");
        std::fs::write(d.join("panel.token"), "garbage").unwrap();
        let t2 = load_token(&d);
        assert_ne!(t2, t1);
        assert_eq!(t2.len(), 64);
        std::fs::remove_dir_all(&d).unwrap();
    }
}
