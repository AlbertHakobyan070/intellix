//! Pure, hermetic decision logic of the panel: restart allow/deny, CSRF guard, preset names, the targeted
//! `active_profile` edit, time formatting. No I/O here, so every rule is unit-tested below.

use axum::http::HeaderMap;
use regex::Regex;
use serde_json::{Map, Value};

/// Names the v0.1 panel may restart (besides PANEL_EXTRA_RESTARTABLE, for canary tests).
pub const ALLOW: [&str; 3] = ["dsagents-gateway-1", "dsagents-orchestrator-1", "noetrix-console"];

#[derive(Debug, PartialEq)]
pub enum Decision {
    Allowed,
    Denied(String),
    NotListed,
}

/// Plain-English reason a service is deny-listed, or None when no deny rule matches.
/// Substrings that deny: "postgres", "-pg", "dsa-m3b-leg", "freellmapi", "dockerproxy", "dsa-panel".
pub fn deny_reason(name: &str, project: Option<&str>) -> Option<String> {
    let n = name.to_lowercase();
    if n.contains("dsa-m3b-leg") {
        Some("24-hour test running — never touch".into())
    } else if n.contains("postgres") || n.contains("-pg") {
        Some("database — locked in v0.1".into())
    } else if n.contains("freellmapi") {
        Some("owner's LLM proxy — never restart".into())
    } else if n.contains("dockerproxy") || n.contains("dsa-panel") || project == Some("dsa-panel") {
        Some("the panel's own infrastructure — manage it from the host with docker compose -p dsa-panel".into())
    } else {
        None
    }
}

/// The deny-list is checked first and always wins, also over PANEL_EXTRA_RESTARTABLE.
pub fn decide(name: &str, project: Option<&str>, extra: &[String]) -> Decision {
    if let Some(r) = deny_reason(name, project) {
        return Decision::Denied(r);
    }
    if ALLOW.contains(&name) || extra.iter().any(|e| e == name) {
        Decision::Allowed
    } else {
        Decision::NotListed
    }
}

// ---------- kernel deny-list (M4a contract 13.3) ----------
//
// sandboxd names a kernel container `<stack>-k-<project>-<language>-<image id hex[:12]>` (kernel_id_for) and its network
// `<stack>_sbx_<project>`; a kernel's env holds KERNEL_TOKEN. Nothing about a kernel container or network may be shown or
// proxied. The same patterns are enforced in haproxy.cfg.template (by name) and here (by name, by label, and by ID).

/// Container-name marker of a kernel: contract pattern `*-k-*`.
pub const KERNEL_CONTAINER_MARK: &str = "-k-";
/// Network-name marker of a project sandbox network: contract pattern `*_sbx_*`.
pub const KERNEL_NETWORK_MARK: &str = "_sbx_";

/// `*-k-*`, case-insensitive (docker names are case-sensitive, but a deny-list errs towards denying). A leading `/` is
/// ignored: the list API reports names as `/name`.
pub fn is_kernel_container_name(name: &str) -> bool {
    name.trim_start_matches('/').to_ascii_lowercase().contains(KERNEL_CONTAINER_MARK)
}

/// `*_sbx_*`, case-insensitive.
pub fn is_kernel_network_name(name: &str) -> bool {
    name.trim_start_matches('/').to_ascii_lowercase().contains(KERNEL_NETWORK_MARK)
}

/// An entry of docker's container list is a kernel when any of its names matches `*-k-*` or it carries sandboxd's
/// `dsa.kernel=1` label (M4a: Labels = dsa.kernel=1, dsa.stack, ...).
pub fn is_kernel_container(c: &Value) -> bool {
    c["Names"].as_array().into_iter().flatten().filter_map(Value::as_str).any(is_kernel_container_name)
        || c["Labels"]["dsa.kernel"].as_str() == Some("1")
}

/// Hex-only text up to 64 characters: docker accepts such a string as a (prefix of a) container ID.
pub fn looks_like_container_id(s: &str) -> bool {
    !s.is_empty() && s.len() <= 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

/// True when `id` (a full ID or a unique prefix, as docker resolves it) names a kernel in docker's container list.
pub fn list_has_kernel_id(list: &Value, id: &str) -> bool {
    let id = id.to_ascii_lowercase();
    list.as_array().into_iter().flatten().any(|c| c["Id"].as_str().is_some_and(|i| i.to_ascii_lowercase().starts_with(&id)) && is_kernel_container(c))
}

pub fn group_of(name: &str, project: Option<&str>) -> &'static str {
    let n = name.to_lowercase();
    // dsa-m4a-check, dsa-m4b-check: the disposable check stacks of the M4 live acceptance (M4a section 12; M4b live-acceptance note)
    if n.contains("dsa-m3b-leg") || n.contains("dsa-m2b-check") || n.contains("dsa-m4a-check") || n.contains("dsa-m4b-check") || n.starts_with("dsa-test") {
        "tests"
    } else if n.contains("postgres") || n.contains("-pg") {
        "database"
    } else if n.contains("freellmapi") {
        "models"
    } else if n.contains("dockerproxy") || n.contains("dsa-panel") || project == Some("dsa-panel") {
        "panel"
    } else if n.starts_with("dsagents-") {
        "bot"
    } else {
        "other"
    }
}

/// Constant-time equality (no early exit on the first differing byte).
pub fn ct_eq(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |d, (x, y)| d | (x ^ y)) == 0
}

/// Host must be exactly 127.0.0.1:<port> or localhost:<port>. Blocks DNS rebinding and other containers that reach the
/// panel through host.docker.internal (their Host header names that address).
pub fn host_ok(h: &HeaderMap, port: u16) -> bool {
    let ours = [format!("127.0.0.1:{port}"), format!("localhost:{port}")];
    h.get("host").and_then(|v| v.to_str().ok()).is_some_and(|v| ours.iter().any(|o| o == v))
}

/// Guard for every request. Host must be ours. Every non-GET request also needs `X-DSA-Panel: <token>` (the random
/// per-install token from panel.token; the old constant "1" is no longer accepted) and any Origin/Referer must be ours.
pub fn csrf_ok(h: &HeaderMap, port: u16, token: &str, write: bool) -> bool {
    if !host_ok(h, port) {
        return false;
    }
    if !write {
        return true;
    }
    let sent = h.get("x-dsa-panel").and_then(|v| v.to_str().ok()).unwrap_or("");
    if token.is_empty() || !ct_eq(sent.as_bytes(), token.as_bytes()) {
        return false;
    }
    let ours = [format!("http://127.0.0.1:{port}"), format!("http://localhost:{port}")];
    if let Some(o) = h.get("origin") {
        if !o.to_str().map(|o| ours.iter().any(|a| a == o)).unwrap_or(false) {
            return false;
        }
    }
    if let Some(r) = h.get("referer") {
        let ok = r.to_str().map(|r| ours.iter().any(|a| r == a || r.starts_with(&format!("{a}/")))).unwrap_or(false);
        if !ok {
            return false;
        }
    }
    true
}

/// Preset names: ^[A-Za-z0-9 _.-]{1,48}$, and never made only of dots (no "." / "..").
pub fn preset_name_ok(n: &str) -> bool {
    (1..=48).contains(&n.chars().count())
        && n.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, ' ' | '_' | '.' | '-'))
        && !n.chars().all(|c| c == '.')
}

/// Change ONLY the value of the single `"active_profile": "<x>"` line; every other byte stays identical.
/// Rejects profile names that are not keys of `profiles` (parsed from the same text).
/// Returns (previous, new_text).
pub fn set_active_profile(text: &str, new: &str) -> Result<(String, String), String> {
    let doc: Value = serde_json::from_str(text).map_err(|e| format!("engines file is not valid JSON: {e}"))?;
    if !doc["profiles"].as_object().is_some_and(|p| p.contains_key(new)) {
        return Err(format!("unknown profile '{new}'"));
    }
    if new.contains('"') || new.contains('\\') {
        return Err("profile name has characters that cannot be edited in place".into());
    }
    let re = Regex::new(r#"("active_profile"\s*:\s*")([^"\\]*)(")"#).unwrap();
    let mut it = re.captures_iter(text);
    let c = it.next().ok_or("no \"active_profile\" line found in the engines file")?;
    if it.next().is_some() {
        return Err("more than one \"active_profile\" line; refusing a text edit".into());
    }
    let v = c.get(2).unwrap();
    let out = format!("{}{}{}", &text[..v.start()], new, &text[v.end()..]);
    Ok((v.as_str().to_string(), out))
}

/// UTC "YYYY-MM-DDTHH:MM:SSZ" from unix seconds (Hinnant civil-from-days).
pub fn rfc3339(secs: i64) -> String {
    let (days, rem) = (secs.div_euclid(86400), secs.rem_euclid(86400));
    let z = days + 719468;
    let era = z.div_euclid(146097);
    let doe = z - era * 146097;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = yoe + era * 400 + i64::from(m <= 2);
    format!("{y:04}-{m:02}-{d:02}T{:02}:{:02}:{:02}Z", rem / 3600, rem % 3600 / 60, rem % 60)
}

pub fn now_secs() -> i64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs() as i64).unwrap_or(0)
}

/// Scalar fields of a JSON object (one nested level flattened as "a.b"); anything secret-looking is dropped.
pub fn safe_info(v: &Value) -> Map<String, Value> {
    fn secret(k: &str) -> bool {
        let k = k.to_lowercase();
        ["token", "secret", "key", "password", "auth", "cookie"].iter().any(|s| k.contains(s))
    }
    let mut out = Map::new();
    if let Some(o) = v.as_object() {
        for (k, val) in o.iter().filter(|(k, _)| !secret(k)) {
            match val {
                Value::Object(inner) => {
                    for (k2, v2) in inner.iter().filter(|(k2, v2)| !secret(k2) && !v2.is_object() && !v2.is_array()) {
                        out.insert(format!("{k}.{k2}"), v2.clone());
                    }
                }
                Value::Array(_) => {}
                _ => {
                    out.insert(k.clone(), val.clone());
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use axum::http::HeaderValue;

    fn hm(pairs: &[(&'static str, &'static str)]) -> HeaderMap {
        let mut h = HeaderMap::new();
        for (k, v) in pairs {
            h.insert(*k, HeaderValue::from_static(v));
        }
        h
    }

    #[test]
    fn deny_beats_allow() {
        let extra = vec!["foo-pg".to_string(), "dsagents-postgres-1".to_string(), "canary".to_string()];
        assert_eq!(decide("dsagents-gateway-1", None, &[]), Decision::Allowed);
        assert_eq!(decide("noetrix-console", None, &[]), Decision::Allowed);
        assert_eq!(decide("canary", None, &extra), Decision::Allowed);
        for n in [
            "dsagents-postgres-1",
            "foo-pg",
            "dsa-m3b-leg-leg-1",
            "freellmapi-freellmapi-1",
            "freellmapi-http",
            "dsa-panel-dockerproxy-1",
        ] {
            assert!(matches!(decide(n, None, &extra), Decision::Denied(_)), "{n} must be denied");
        }
        // an allow-listed name that picks up a deny rule through a project label is still denied
        assert!(matches!(decide("dsagents-gateway-1", Some("dsa-panel"), &[]), Decision::Denied(_)));
        assert_eq!(decide("random-box", None, &[]), Decision::NotListed);
    }

    #[test]
    fn check_stack_containers_are_grouped_as_tests() {
        assert_eq!(group_of("dsa-m4a-check-gateway-1", Some("dsa-m4a-check")), "tests");
        assert_eq!(group_of("dsa-m4b-check-postgres-1", Some("dsa-m4b-check")), "tests");
        assert_eq!(group_of("dsagents-sandboxd-1", Some("dsagents")), "bot");
    }

    #[test]
    fn kernel_name_patterns_match_sandboxd_naming() {
        // sandboxd: kernel_id_for = "<stack>-k-<project>-<language>-<hex12>", network = "<stack>_sbx_<project>"
        for n in ["dsagents-k-demo-python-0123456789ab", "dsa-m4a-check-k-p1-r-aabbccddeeff", "/dsagents-k-demo-python-0123456789ab",
            "DSAGENTS-K-DEMO-PYTHON-0123456789AB", "dsa-test-k-denycheck"] {
            assert!(is_kernel_container_name(n), "{n} must be a kernel container");
        }
        for n in ["dsagents-gateway-1", "dsagents-orchestrator-1", "dsagents-postgres-1", "dsa-panel-panel-1", "dsa-panel-dockerproxy-1",
            "dsa-m2b-check-orchestrator-1", "freellmapi-freellmapi-1", "noetrix-ocr-gpu", "rag-docker-bundle-paddleocr-1", "kernel", "k", "-k", "a-k"] {
            assert!(!is_kernel_container_name(n), "{n} must not be a kernel container");
        }
        for n in ["dsagents_sbx_demo", "dsa-m4a-check_sbx_p1", "/dsagents_sbx_demo", "DSAGENTS_SBX_DEMO"] {
            assert!(is_kernel_network_name(n), "{n} must be a sandbox network");
        }
        for n in ["dsagents_dsa_core", "dsa-panel_proxynet", "dsa-panel_default", "freellmapi_default", "sbx", "_sbx", "a_sbx"] {
            assert!(!is_kernel_network_name(n), "{n} must not be a sandbox network");
        }
    }

    #[test]
    fn kernel_is_recognised_in_the_container_list_by_name_or_label() {
        let by_name = serde_json::json!({"Id": "ab12", "Names": ["/dsagents-k-demo-python-0123456789ab"], "Labels": {}});
        let by_label = serde_json::json!({"Id": "cd34", "Names": ["/renamed"], "Labels": {"dsa.kernel": "1", "dsa.stack": "dsagents"}});
        let normal = serde_json::json!({"Id": "ef56", "Names": ["/dsagents-gateway-1"], "Labels": {"com.docker.compose.project": "dsagents"}});
        let not_kernel_label = serde_json::json!({"Id": "ff00", "Names": ["/x"], "Labels": {"dsa.kernel": "0"}});
        assert!(is_kernel_container(&by_name));
        assert!(is_kernel_container(&by_label));
        assert!(!is_kernel_container(&normal));
        assert!(!is_kernel_container(&not_kernel_label));
        assert!(!is_kernel_container(&serde_json::json!({})), "no names, no labels: not a kernel");
    }

    #[test]
    fn kernel_by_id_is_resolved_through_the_list() {
        let full_k = "a".repeat(12) + &"1".repeat(52);
        let full_n = "b".repeat(12) + &"2".repeat(52);
        let list = serde_json::json!([
            {"Id": full_k, "Names": ["/dsagents-k-demo-python-0123456789ab"], "Labels": {}},
            {"Id": full_n, "Names": ["/dsagents-gateway-1"], "Labels": {}},
        ]);
        assert!(list_has_kernel_id(&list, &full_k), "full ID");
        assert!(list_has_kernel_id(&list, &full_k[..12]), "12-character prefix, as `docker ps` prints it");
        assert!(list_has_kernel_id(&list, "aaa"), "short prefix");
        assert!(list_has_kernel_id(&list, &full_k.to_ascii_uppercase()), "case does not hide it");
        assert!(!list_has_kernel_id(&list, &full_n), "a normal container by ID is not refused");
        assert!(!list_has_kernel_id(&list, "bbb"));
        assert!(!list_has_kernel_id(&serde_json::json!([]), &full_k));
        assert!(!list_has_kernel_id(&serde_json::json!({"message": "x"}), &full_k), "not a list: nothing matches");
        assert!(looks_like_container_id(&full_k) && looks_like_container_id("abc"));
        assert!(!looks_like_container_id("") && !looks_like_container_id("dsagents-gateway-1") && !looks_like_container_id(&"a".repeat(65)));
    }

    /// `http-request` rules of the frontend section, in order, as written (comments and blank lines dropped).
    fn frontend_rules(cfg: &str) -> Vec<&str> {
        let mut in_frontend = false;
        let mut rules = vec![];
        for line in cfg.lines() {
            let t = line.trim();
            if !line.starts_with(char::is_whitespace) && !t.is_empty() && !t.starts_with('#') {
                in_frontend = t.starts_with("frontend ");
            } else if in_frontend && t.starts_with("http-request") {
                rules.push(t);
            }
        }
        rules
    }

    /// The double-quoted regex of a haproxy rule (the template uses no escaped quotes in the kernel rules).
    fn rule_regex(rule: &str) -> regex::Regex {
        let (_, rest) = rule.split_once("-m reg").expect("a regex match");
        assert!(rest.trim_start().starts_with("-i "), "the kernel rules are case-insensitive: {rule}");
        let q: Vec<&str> = rest.split('"').collect();
        // the template writes a literal `$` as `\$` (haproxy would otherwise expand it as a variable)
        regex::RegexBuilder::new(&q[1].replace("\\$", "$")).case_insensitive(true).build().expect("the template regex compiles")
    }

    const HAPROXY: &str = include_str!("../haproxy.cfg.template");

    #[test]
    fn proxy_template_denies_kernel_paths_before_every_allow() {
        let rules = frontend_rules(HAPROXY);
        let allows: Vec<usize> = rules.iter().enumerate().filter(|(_, r)| r.starts_with("http-request allow")).map(|(i, _)| i).collect();
        // the kernel rules: container name, network name, container addressed by ID
        let kernel: Vec<usize> = rules.iter().enumerate()
            .filter(|(_, r)| r.contains("-k-") || r.contains("_sbx_") || r.contains("[0-9a-f]")).map(|(i, _)| i).collect();
        assert!(!allows.is_empty(), "the template has allow rules");
        assert_eq!(kernel.len(), 3, "container-name, network-name and container-ID rules: {kernel:?}");
        assert!(kernel.iter().all(|k| allows.iter().all(|a| k < a)), "every kernel rule precedes every allow rule: {rules:#?}");
        assert_eq!(kernel, [0, 1, 2], "the kernel rules are the first three http-request rules");
        for k in &kernel {
            let r = rules[*k];
            assert!(r.starts_with("http-request deny") && r.contains("deny_status 403"), "{r}");
            assert!(r.contains("path,url_dec"), "the path is URL-decoded before matching: {r}");
            assert!(!r.contains(" if { method") && !r.contains("METH_"), "no method restriction: every method is denied: {r}");
        }
        // the catch-all deny still closes the section, and nothing allows after it
        assert!(rules.last().is_some_and(|r| *r == "http-request deny"), "{rules:#?}");
    }

    #[test]
    fn proxy_template_kernel_regexes_hit_kernel_paths_only() {
        let rules = frontend_rules(HAPROXY);
        let (c, n, id) = (rule_regex(rules[0]), rule_regex(rules[1]), rule_regex(rules[2]));
        let full = "0908c3d33f029c4ae463a78a6d97e4de623b0d0659ef390027e3a29bfd85d298";
        for p in [format!("/containers/{full}/json"), format!("/v1.43/containers/{full}/stats"), "/containers/0908c3d33f02/logs".into(),
            "/containers/0908/json".into(), format!("/containers/{}/json", full.to_ascii_uppercase()), format!("/containers/{full}")] {
            assert!(id.is_match(&p), "{p} (a container by ID) must be denied");
        }
        for p in [
            "/containers/dsagents-k-demo-python-0123456789ab/json",
            "/v1.43/containers/dsagents-k-demo-python-0123456789ab/logs",
            "/containers/dsagents-k-demo-python-0123456789ab/stats",
            "/containers/dsagents-k-demo-python-0123456789ab",
            "/containers/dsagents-k-demo-python-0123456789ab/restart",
            "/containers/dsagents-k-demo-python-0123456789ab/exec",
            "/containers/dsagents-k-demo-python-0123456789ab/archive",
            "//containers/dsagents-k-x/json",
            "/v1.43/containers/DSAGENTS-K-X/json",
            "/containers/dsa-test-k-denycheck/logs",
        ] {
            assert!(c.is_match(p), "{p} must be denied");
        }
        for p in ["/networks/dsagents_sbx_demo", "/v1.43/networks/dsagents_sbx_demo", "/networks/dsa-m4a-check_sbx_p1/connect", "/networks/DSAGENTS_SBX_X"] {
            assert!(n.is_match(p), "{p} must be denied");
        }
        for p in [
            "/_ping",
            "/containers/json",
            "/v1.43/containers/json",
            "/containers/dsagents-gateway-1/logs",
            "/containers/dsagents-orchestrator-1/restart",
            "/containers/dsa-panel-panel-1/logs",
            "/containers/dsagents-postgres-1/stats",
            "/containers/rag-docker-bundle-paddleocr-1/stats",
        ] {
            assert!(!c.is_match(p) && !n.is_match(p) && !id.is_match(p), "{p} must not be matched by a kernel rule");
        }
    }

    #[test]
    fn csrf_guard() {
        const TOK: &str = "0123456789abcdef0123456789abcdef";
        let h = |extra: &[(&'static str, &'static str)]| {
            let mut v = vec![("host", "127.0.0.1:8790")];
            v.extend_from_slice(extra);
            hm(&v)
        };
        let post = |m: &HeaderMap| csrf_ok(m, 8790, TOK, true);
        assert!(!post(&h(&[])), "missing token");
        assert!(!post(&h(&[("x-dsa-panel", "1")])), "the old constant '1' is not a token");
        assert!(!post(&h(&[("x-dsa-panel", "0123456789abcdef0123456789abcdee")])), "wrong token");
        assert!(!post(&h(&[("x-dsa-panel", "0123456789abcdef")])), "short token");
        assert!(!csrf_ok(&h(&[("x-dsa-panel", TOK)]), 8790, "", true), "an empty server token never matches");
        assert!(!post(&h(&[("x-dsa-panel", TOK), ("origin", "http://evil.example")])));
        assert!(!post(&h(&[("x-dsa-panel", TOK), ("origin", "null")])));
        assert!(!post(&h(&[("x-dsa-panel", TOK), ("referer", "http://127.0.0.1:8790.evil.example/x")])));
        // a container reaching the panel through host.docker.internal is refused even with the right token
        assert!(!post(&hm(&[("host", "host.docker.internal:8790"), ("x-dsa-panel", TOK)])));
        assert!(!post(&hm(&[("x-dsa-panel", TOK)])), "no Host header");
        assert!(post(&h(&[("x-dsa-panel", TOK)])), "token, no Origin/Referer: non-browser client holding the token");
        assert!(post(&h(&[("x-dsa-panel", TOK), ("origin", "http://127.0.0.1:8790")])));
        assert!(post(&hm(&[("host", "localhost:8790"), ("x-dsa-panel", TOK), ("origin", "http://localhost:8790")])));
        assert!(post(&h(&[("x-dsa-panel", TOK), ("referer", "http://localhost:8790/index.html")])));
        // reads need only the Host rule
        assert!(csrf_ok(&h(&[]), 8790, TOK, false));
        assert!(!csrf_ok(&hm(&[("host", "host.docker.internal:8790")]), 8790, TOK, false));
        assert!(!csrf_ok(&hm(&[("host", "127.0.0.1:9999")]), 8790, TOK, false));
    }

    #[test]
    fn constant_time_compare() {
        assert!(ct_eq(b"abc", b"abc"));
        assert!(!ct_eq(b"abc", b"abd"));
        assert!(!ct_eq(b"abc", b"abcd"));
        assert!(ct_eq(b"", b""));
    }

    #[test]
    fn preset_names() {
        for ok in ["a", "My preset-1.v2_x", &"a".repeat(48)] {
            assert!(preset_name_ok(ok), "{ok}");
        }
        for bad in ["", "../x", "a/b", "a\\b", "..", ".", &"a".repeat(49), "naïve", "x\n", "a:b"] {
            assert!(!preset_name_ok(bad), "{bad:?}");
        }
    }

    const FILE_BAD: &str = "{\n  \"version\": 1,\n  \"active_profile\": \"haiku+noetrix\",\n  \"profiles\": {\n    \"hybrid\": {},\n  },\n}\n";
    const FILE_OK: &str = "{\r\n  \"version\": 1,\r\n  \"active_profile\" : \"haiku+noetrix\",\r\n  \"profiles\": {\"hybrid\": {}, \"haiku+noetrix\": {}}  \r\n}\r\n";

    #[test]
    fn active_profile_edit_is_byte_exact() {
        let (prev, out) = set_active_profile(FILE_OK, "hybrid").unwrap();
        assert_eq!(prev, "haiku+noetrix");
        assert_eq!(out, FILE_OK.replace("\"haiku+noetrix\",\r\n  \"profiles\"", "\"hybrid\",\r\n  \"profiles\""));
        // round trip restores the exact original bytes
        assert_eq!(set_active_profile(&out, "haiku+noetrix").unwrap().1, FILE_OK);
    }

    #[test]
    fn active_profile_rejects_bad_input() {
        assert!(set_active_profile(FILE_OK, "nope").unwrap_err().contains("unknown profile"));
        assert!(set_active_profile(FILE_OK, "").is_err());
        assert!(set_active_profile("not json", "hybrid").is_err());
        assert!(set_active_profile(FILE_BAD, "hybrid").is_err(), "invalid JSON is refused, not guessed at");
        let dup = "{\"active_profile\": \"a\",\n\"active_profile\": \"a\", \"profiles\": {\"a\": {}}}";
        assert!(set_active_profile(dup, "a").is_err());
    }

    #[test]
    fn time_and_info() {
        assert_eq!(rfc3339(0), "1970-01-01T00:00:00Z");
        assert_eq!(rfc3339(1_700_000_000), "2023-11-14T22:13:20Z");
        assert_eq!(rfc3339(1_709_164_800 + 86399), "2024-02-29T23:59:59Z");
        let i = safe_info(&serde_json::json!({"ready": true, "api_key": "x", "route": {"rows": 3, "token_x": "s", "deep": {"a": 1}}, "v": [1]}));
        assert_eq!(Value::Object(i), serde_json::json!({"ready": true, "route.rows": 3}));
    }
}
