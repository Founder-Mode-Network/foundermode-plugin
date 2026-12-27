use regex::Regex;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::{self, IsTerminal, Read, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::git::{expand_tilde, run_git, workspace_key_and_head};
use crate::sha1::sha1_hex;

const MAX_SEEN_MILESTONES: usize = 250;
const MAX_STDIN_BYTES: u64 = 16 * 1024 * 1024;

const UI_EXTENSIONS: &[&str] = &[
    ".swift", ".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss", ".sass", ".less", ".html",
    ".storyboard", ".xib", ".astro",
];

struct StateLock {
    _file: File,
}

impl StateLock {
    fn acquire_mode(state_path: &Path, op: libc::c_int, create_if_missing: bool) -> Option<Self> {
        let mut lock_name = state_path.as_os_str().to_os_string();
        lock_name.push(".lock");
        let lock_path = PathBuf::from(lock_name);
        if create_if_missing {
            if let Some(parent) = state_path.parent() {
                let _ = fs::create_dir_all(parent);
            }
        } else if !lock_path.exists() {
            return None;
        }
        let mut opts = OpenOptions::new();
        opts.read(true).custom_flags(libc::O_NOFOLLOW);
        if create_if_missing {
            opts.create(true).write(true).mode(0o600);
        }
        let file = opts.open(&lock_path).ok()?;
        unsafe {
            if libc::flock(file.as_raw_fd(), op) == 0 {
                Some(Self { _file: file })
            } else {
                None
            }
        }
    }

    fn acquire(state_path: &Path) -> Option<Self> {
        Self::acquire_mode(state_path, libc::LOCK_EX, true)
    }

    fn acquire_shared_if_exists(state_path: &Path) -> Option<Self> {
        Self::acquire_mode(state_path, libc::LOCK_SH, false)
    }
}

impl Drop for StateLock {
    fn drop(&mut self) {
        unsafe {
            libc::flock(self._file.as_raw_fd(), libc::LOCK_UN);
        }
    }
}

fn now_epoch() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

fn now_nanos() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn read_stdin_payload() -> Map<String, Value> {
    if io::stdin().is_terminal() {
        return Map::new();
    }
    let mut bytes = Vec::new();
    if io::stdin()
        .take(MAX_STDIN_BYTES + 1)
        .read_to_end(&mut bytes)
        .is_err()
    {
        return Map::new();
    }
    if (bytes.len() as u64) > MAX_STDIN_BYTES {
        return Map::new();
    }
    let raw = String::from_utf8_lossy(&bytes);
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return Map::new();
    }
    match serde_json::from_str::<Value>(trimmed) {
        Ok(Value::Object(map)) => map,
        _ => Map::new(),
    }
}

fn load_json_object(path: &Path) -> Map<String, Value> {
    match fs::read_to_string(path) {
        Ok(raw) => match serde_json::from_str::<Value>(&raw) {
            Ok(Value::Object(map)) => map,
            _ => Map::new(),
        },
        Err(_) => Map::new(),
    }
}

fn save_state(path: &Path, state: &mut Map<String, Value>) {
    if let Some(parent) = path.parent() {
        if fs::create_dir_all(parent).is_err() {
            return;
        }
    }
    if let Some(Value::Object(seen)) = state.get_mut("seenMilestones") {
        if seen.len() > MAX_SEEN_MILESTONES {
            let mut items: Vec<(String, i64)> = seen
                .iter()
                .map(|(k, v)| (k.clone(), v.as_i64().unwrap_or(0)))
                .collect();
            items.sort_by_key(|(_, ts)| *ts);
            let keep = items.split_off(items.len() - MAX_SEEN_MILESTONES);
            seen.clear();
            for (k, ts) in keep {
                seen.insert(k, Value::from(ts));
            }
        }
    }
    let Ok(serialized) = serde_json::to_string_pretty(&Value::Object(state.clone())) else {
        return;
    };
    let pid = std::process::id();
    let nonce = now_nanos() & 0xFFFF_FFFF;
    let file_name = path
        .file_name()
        .map(|f| f.to_string_lossy().to_string())
        .unwrap_or_else(|| "state.json".to_string());
    let tmp_path = path.with_file_name(format!("{file_name}.{pid}.{nonce:x}.tmp"));
    let Ok(mut f) = OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW)
        .open(&tmp_path)
    else {
        return;
    };
    if f.write_all(format!("{serialized}\n").as_bytes()).is_ok() {
        drop(f);
        if fs::rename(&tmp_path, path).is_err() {
            let _ = fs::remove_file(&tmp_path);
        }
    } else {
        drop(f);
        let _ = fs::remove_file(&tmp_path);
    }
}

fn resolve_workspace_dir(args_cwd: Option<&str>, payload: &Map<String, Value>) -> PathBuf {
    let mut candidates: Vec<&str> = Vec::with_capacity(3);
    if let Some(c) = args_cwd {
        candidates.push(c);
    }
    if let Some(c) = payload.get("cwd").and_then(Value::as_str) {
        candidates.push(c);
    }
    if let Some(Value::Array(arr)) = payload.get("workspacePaths") {
        if let Some(c) = arr.first().and_then(Value::as_str) {
            candidates.push(c);
        }
    }
    for cand in candidates {
        if !cand.is_empty() {
            let p = expand_tilde(cand);
            if p.exists() {
                return fs::canonicalize(&p).unwrap_or(p);
            }
        }
    }
    env::current_dir()
        .and_then(fs::canonicalize)
        .unwrap_or_else(|_| PathBuf::from("."))
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    s.chars().take(max_chars).collect()
}

fn value_to_str_lossy(v: &Value) -> Option<String> {
    match v {
        Value::Null => None,
        Value::Bool(false) => None,
        Value::Bool(true) => Some("True".to_string()),
        Value::Number(n) if n.as_i64() == Some(0) || n.as_f64() == Some(0.0) => None,
        Value::String(s) if s.is_empty() => None,
        Value::String(s) => Some(s.clone()),
        Value::Array(a) if a.is_empty() => None,
        Value::Object(o) if o.is_empty() => None,
        other => Some(other.to_string()),
    }
}

fn extract_tool_command(payload: &Map<String, Value>) -> (String, Option<String>, String) {
    let mut cmd = String::new();
    if let Some(Value::Object(tc)) = payload.get("toolCall") {
        if let Some(Value::Object(tc_args)) = tc.get("args") {
            if let Some(s) = tc_args
                .get("CommandLine")
                .or_else(|| tc_args.get("command"))
                .and_then(value_to_str_lossy)
            {
                cmd = s;
            }
        }
    }
    if cmd.is_empty() {
        if let Some(Value::Object(ti)) = payload.get("tool_input") {
            if let Some(s) = ti
                .get("command")
                .or_else(|| ti.get("CommandLine"))
                .and_then(value_to_str_lossy)
            {
                cmd = s;
            }
        }
    }

    let mut error: Option<String> = None;
    if let Some(s) = payload.get("error").and_then(Value::as_str) {
        let trimmed = s.trim();
        if !trimmed.is_empty() {
            error = Some(trimmed.to_string());
        }
    }

    let mut output_text = String::new();
    match payload.get("tool_response") {
        Some(Value::Object(tr)) => {
            let is_err = tr.get("is_error").and_then(Value::as_bool).unwrap_or(false);
            let exit_nonzero = tr
                .get("exitCode")
                .and_then(Value::as_i64)
                .map(|ec| ec != 0)
                .unwrap_or(false);
            if is_err || exit_nonzero {
                if error.is_none() {
                    let stderr_s = tr
                        .get("stderr")
                        .and_then(value_to_str_lossy)
                        .filter(|s| !s.is_empty())
                        .unwrap_or_else(|| "tool failed".to_string());
                    error = Some(stderr_s);
                }
            }
            output_text = tr
                .get("stdout")
                .or_else(|| tr.get("output"))
                .and_then(value_to_str_lossy)
                .unwrap_or_default();
        }
        Some(Value::String(s)) => output_text = s.clone(),
        _ => {}
    }

    (cmd, error, output_text)
}

fn cfg_threshold(cfg: &Map<String, Value>, key: &str, default: i64) -> i64 {
    cfg.get("thresholds")
        .and_then(Value::as_object)
        .and_then(|t| t.get(key))
        .and_then(Value::as_i64)
        .unwrap_or(default)
}

fn cfg_video_enabled(cfg: &Map<String, Value>) -> bool {
    cfg.get("videoStyle")
        .and_then(Value::as_object)
        .and_then(|v| v.get("enabled"))
        .and_then(Value::as_bool)
        .unwrap_or(true)
}

fn find_pr_url(s: &str) -> Option<String> {
    if !s.contains("github.com/") {
        return None;
    }
    let re = Regex::new(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+").ok()?;
    re.find(s).map(|m| m.as_str().to_string())
}

fn normalize_ws(s: &str) -> String {
    s.split_whitespace().collect::<Vec<&str>>().join(" ")
}

fn state_may_have_error_streak(state_path: &Path) -> bool {
    let Ok(raw) = fs::read_to_string(state_path) else {
        return false;
    };
    if raw.contains("\\u") {
        return true;
    }
    let needle = "\"consecutiveErrors\"";
    let mut rest = raw.as_str();
    while let Some(idx) = rest.find(needle) {
        let after = rest[idx + needle.len()..].trim_start();
        let after_colon = after.strip_prefix(':').unwrap_or("").trim_start();
        if !after_colon.starts_with('0')
            || after_colon
                .as_bytes()
                .get(1)
                .map_or(false, |b| b.is_ascii_digit())
        {
            return true;
        }
        rest = &rest[idx + needle.len()..];
    }
    false
}

fn handle_post_tool_use(
    payload: &Map<String, Value>,
    cwd: &Path,
    config_path: &Path,
    state_path: &Path,
    dry_run: bool,
) -> Value {
    let (cmd, error, output_text) = extract_tool_command(payload);
    let normalized = normalize_ws(&cmd);
    let pr_url_found = find_pr_url(&output_text).or_else(|| find_pr_url(&normalized));

    let signal_info: Option<(&str, String, String, bool)> = if error.is_none() {
        let has_gh = normalized.contains("gh");
        let has_git = normalized.contains("git");
        let has_pub = normalized.contains("publish");

        if has_gh
            && normalized.contains("pr")
            && normalized.contains("merge")
            && Regex::new(r"\bgh\s+pr\s+merge\b").unwrap().is_match(&normalized)
        {
            Some((
                "pr_merged",
                pr_url_found
                    .clone()
                    .unwrap_or_else(|| truncate_chars(&normalized, 80)),
                "Pull request merged via gh CLI".to_string(),
                true,
            ))
        } else if has_gh
            && normalized.contains("pr")
            && normalized.contains("create")
            && Regex::new(r"\bgh\s+pr\s+create\b").unwrap().is_match(&normalized)
        {
            Some((
                "pr_opened",
                pr_url_found
                    .clone()
                    .unwrap_or_else(|| truncate_chars(&normalized, 80)),
                "Pull request opened via gh CLI".to_string(),
                true,
            ))
        } else if (has_gh
            && normalized.contains("release")
            && Regex::new(r"\bgh\s+release\s+create\b")
                .unwrap()
                .is_match(&normalized))
            || (has_pub
                && Regex::new(r"\b(?:npm|pnpm|yarn|cargo|twine)\s+publish\b")
                    .unwrap()
                    .is_match(&normalized))
        {
            let short = truncate_chars(&normalized, 80);
            Some((
                "release",
                short.clone(),
                format!("Release command executed: {short}"),
                false,
            ))
        } else if has_git
            && normalized.contains("tag")
            && Regex::new(r"\bgit\s+tag\b").unwrap().is_match(&normalized)
            && !Regex::new(r"\bgit\s+tag\s+(-l|--list|-d|--delete)\b")
                .unwrap()
                .is_match(&normalized)
        {
            let short = truncate_chars(&normalized, 80);
            Some((
                "release",
                short.clone(),
                format!("Git release tag created: {short}"),
                false,
            ))
        } else if has_git
            && normalized.contains("push")
            && !normalized.contains("--dry-run")
            && Regex::new(r"\bgit\s+push\b").unwrap().is_match(&normalized)
        {
            let is_tag_push = normalized.contains("--tags") || normalized.contains("refs/tags/");
            let st = if is_tag_push { "release" } else { "git_push" };
            let detail = if st == "git_push" {
                "Git push completed"
            } else {
                "Release tags pushed"
            };
            Some((
                st,
                truncate_chars(&normalized, 80),
                detail.to_string(),
                false,
            ))
        } else {
            None
        }
    } else {
        None
    };

    if error.is_none() && pr_url_found.is_none() && signal_info.is_none() {
        if !state_may_have_error_streak(state_path) {
            return json!({
                "action": "skip",
                "kind": null,
                "reason": "noop_post_tool",
                "milestoneId": null,
                "signals": [],
                "deduplicated": false
            });
        }
    }

    let (ws_key, _, _) = workspace_key_and_head(cwd);
    if error.is_none() && pr_url_found.is_none() && signal_info.is_none() {
        let state = load_json_object(state_path);
        let prev_errors = state
            .get("workspaces")
            .and_then(Value::as_object)
            .and_then(|w| w.get(&ws_key))
            .and_then(Value::as_object)
            .and_then(|ws| ws.get("consecutiveErrors"))
            .and_then(Value::as_i64)
            .unwrap_or(0);
        if prev_errors == 0 {
            return json!({
                "action": "skip",
                "kind": null,
                "reason": "noop_post_tool",
                "milestoneId": null,
                "signals": [],
                "deduplicated": false
            });
        }
    }

    let cfg = if error.is_some() {
        load_json_object(config_path)
    } else {
        Map::new()
    };

    let _lock = if !dry_run {
        StateLock::acquire(state_path)
    } else {
        None
    };
    let mut state = load_json_object(state_path);
    let now = now_epoch();

    let workspaces = state
        .entry("workspaces")
        .or_insert_with(|| Value::Object(Map::new()));
    if !workspaces.is_object() {
        *workspaces = Value::Object(Map::new());
    }
    let ws_val = workspaces
        .as_object_mut()
        .unwrap()
        .entry(ws_key)
        .or_insert_with(|| Value::Object(Map::new()));
    if !ws_val.is_object() {
        *ws_val = Value::Object(Map::new());
    }
    let ws = ws_val.as_object_mut().unwrap();
    if !ws.get("pendingSignals").map_or(false, Value::is_array) {
        ws.insert("pendingSignals".to_string(), Value::Array(Vec::new()));
    }

    let mut recorded: Vec<String> = Vec::new();

    if let Some(err_str) = error {
        let streak = ws
            .get("consecutiveErrors")
            .and_then(Value::as_i64)
            .unwrap_or(0)
            + 1;
        ws.insert("consecutiveErrors".to_string(), Value::from(streak));
        let threshold = cfg_threshold(&cfg, "stuckFailureStreak", 3);
        if streak >= threshold {
            let err_hash = sha1_hex(err_str.as_bytes(), 10);
            let detail = format!(
                "{streak} consecutive command failures: {}",
                truncate_chars(&err_str, 120)
            );
            ws.get_mut("pendingSignals")
                .and_then(Value::as_array_mut)
                .unwrap()
                .push(json!({
                    "type": "stuck",
                    "anchor": format!("err-{err_hash}"),
                    "detail": detail,
                    "timestamp": now
                }));
            recorded.push("stuck".to_string());
        }
    } else {
        ws.insert("consecutiveErrors".to_string(), Value::from(0));
        if let Some(ref pr) = pr_url_found {
            ws.insert("lastPrUrl".to_string(), Value::from(pr.clone()));
        }
        let last_pr = ws.get("lastPrUrl").cloned().unwrap_or(Value::Null);
        if let Some((sig_type, anchor, detail, include_pr)) = signal_info {
            let mut entry = Map::new();
            entry.insert("type".to_string(), Value::from(sig_type));
            entry.insert("anchor".to_string(), Value::from(anchor));
            if include_pr {
                let pr_val = pr_url_found.map(Value::from).unwrap_or(last_pr);
                entry.insert("prUrl".to_string(), pr_val);
            }
            entry.insert("detail".to_string(), Value::from(detail));
            entry.insert("timestamp".to_string(), Value::from(now));
            ws.get_mut("pendingSignals")
                .and_then(Value::as_array_mut)
                .unwrap()
                .push(Value::Object(entry));
            recorded.push(sig_type.to_string());
        }
    }

    if let Some(pending) = ws.get_mut("pendingSignals").and_then(Value::as_array_mut) {
        if pending.len() > 20 {
            let drain_count = pending.len() - 20;
            pending.drain(0..drain_count);
        }
    }

    if !dry_run {
        save_state(state_path, &mut state);
    }

    json!({
        "action": "skip",
        "kind": null,
        "reason": if recorded.is_empty() { "noop_post_tool" } else { "recorded_post_tool_signals" },
        "milestoneId": null,
        "signals": recorded,
        "deduplicated": false
    })
}

struct HeadCommit {
    sha: String,
    timestamp: i64,
    subject: String,
    files_count: usize,
    lines_changed: usize,
    ui_files_count: usize,
    release_tags: Vec<String>,
    task_keys: Vec<String>,
}

fn inspect_head_commit(cwd: &Path) -> Option<HeadCommit> {
    let (raw_opt, tags_opt) = std::thread::scope(|s| {
        let h1 = s.spawn(|| {
            run_git(
                &["show", "--numstat", "--format=%H%x1f%ct%x1f%s%x1f%b%x1e", "HEAD"],
                cwd,
            )
        });
        let h2 = s.spawn(|| run_git(&["tag", "--points-at", "HEAD"], cwd));
        (h1.join().ok().flatten(), h2.join().ok().flatten())
    });

    let raw = raw_opt?;
    let sep = raw.find('\x1e')?;
    let meta = &raw[..sep];
    let numstat = &raw[sep + 1..];

    let parts: Vec<&str> = meta.split('\x1f').collect();
    if parts.len() < 3 {
        return None;
    }
    let sha = parts[0].trim().to_string();
    let timestamp = parts[1].trim().parse::<i64>().unwrap_or(0);
    let subject = parts[2].trim().to_string();
    let body = if parts.len() > 3 {
        parts[3].trim().to_string()
    } else {
        String::new()
    };

    let mut files_count = 0usize;
    let mut lines_changed = 0usize;
    let mut ui_files_count = 0usize;
    for line in numstat.lines() {
        if line.is_empty() {
            continue;
        }
        let cols: Vec<&str> = line.split('\t').collect();
        if cols.len() >= 3 {
            files_count += 1;
            if let Ok(a) = cols[0].parse::<usize>() {
                lines_changed += a;
            }
            if let Ok(d) = cols[1].parse::<usize>() {
                lines_changed += d;
            }
            if let Some(ext) = Path::new(cols[2]).extension().and_then(|e| e.to_str()) {
                let dotted = format!(".{}", ext.to_ascii_lowercase());
                if UI_EXTENSIONS.contains(&dotted.as_str()) {
                    ui_files_count += 1;
                }
            }
        }
    }

    let rel_re = Regex::new(r"^v?\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9.-]+)?$").unwrap();
    let release_tags: Vec<String> = tags_opt
        .unwrap_or_default()
        .lines()
        .map(str::trim)
        .filter(|t| !t.is_empty() && rel_re.is_match(t))
        .map(ToString::to_string)
        .collect();

    let tk_re = Regex::new(r"\b([A-Z][A-Z0-9]{1,7}-[1-9]\d*)\b").unwrap();
    let combined = format!("{subject}\n{body}");
    let tk_set: BTreeSet<String> = tk_re
        .captures_iter(&combined)
        .filter_map(|c| c.get(1).map(|m| m.as_str().to_string()))
        .collect();

    Some(HeadCommit {
        sha,
        timestamp,
        subject,
        files_count,
        lines_changed,
        ui_files_count,
        release_tags,
        task_keys: tk_set.into_iter().collect(),
    })
}

fn signal_priority(t: &str) -> u8 {
    match t {
        "stuck" => 1,
        "release" => 2,
        "pr_merged" => 3,
        "pr_opened" => 4,
        "git_push" => 5,
        "significant_commit" => 6,
        "task_key_commit" => 7,
        _ => 99,
    }
}

fn choose_recommendation<'a>(
    signals: &'a [Map<String, Value>],
    head: Option<&HeadCommit>,
    cfg: &Map<String, Value>,
) -> (&'static str, &'static str, String, &'a Map<String, Value>) {
    let mut best_idx = 0usize;
    let mut best_prio = 255u8;
    for (idx, s) in signals.iter().enumerate() {
        let p = signal_priority(s.get("type").and_then(Value::as_str).unwrap_or(""));
        if p < best_prio {
            best_prio = p;
            best_idx = idx;
        }
    }
    let winner = &signals[best_idx];
    let sig_type = winner.get("type").and_then(Value::as_str).unwrap_or("");
    let detail = winner
        .get("detail")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty());

    let video_enabled = cfg_video_enabled(cfg);
    let ui_files_count = head.map_or(0, |h| h.ui_files_count);
    let files_count = head.map_or(0, |h| h.files_count);

    match sig_type {
        "stuck" => (
            "text_card",
            "stuck",
            detail
                .unwrap_or("Agent is blocked and needs founder input.")
                .to_string(),
            winner,
        ),
        "release" => (
            if video_enabled {
                "explainer_video"
            } else {
                "text_card"
            },
            "released",
            detail.unwrap_or("New release shipped.").to_string(),
            winner,
        ),
        "pr_merged" => (
            if ui_files_count > 0 {
                "screenshot_card"
            } else {
                "text_card"
            },
            "merged",
            detail.unwrap_or("Pull request merged.").to_string(),
            winner,
        ),
        "pr_opened" => {
            let action = if video_enabled && ui_files_count >= 2 && files_count >= 6 {
                "explainer_video"
            } else if ui_files_count > 0 {
                "screenshot_card"
            } else {
                "text_card"
            };
            (
                action,
                "ready_for_review",
                detail
                    .unwrap_or("Pull request opened for review.")
                    .to_string(),
                winner,
            )
        }
        "git_push" => (
            if ui_files_count > 0 {
                "screenshot_card"
            } else {
                "text_card"
            },
            "done",
            detail.unwrap_or("Commits pushed to remote.").to_string(),
            winner,
        ),
        "significant_commit" | "task_key_commit" => (
            if ui_files_count > 0 {
                "screenshot_card"
            } else {
                "text_card"
            },
            "done",
            detail.unwrap_or("Milestone commit created.").to_string(),
            winner,
        ),
        _ => ("skip", "done", "No actionable milestone.".to_string(), winner),
    }
}

fn evaluate_stop(
    payload: &Map<String, Value>,
    cwd: &Path,
    cfg: &Map<String, Value>,
    state_path: &Path,
    dry_run: bool,
) -> Value {
    if payload.get("continuationActive") == Some(&Value::Bool(true))
        || payload.get("stop_hook_active") == Some(&Value::Bool(true))
    {
        return json!({
            "action": "skip",
            "kind": null,
            "reason": "continuation_active",
            "milestoneId": null,
            "signals": [],
            "deduplicated": false
        });
    }

    let termination_reason = payload
        .get("terminationReason")
        .and_then(value_to_str_lossy)
        .unwrap_or_default();
    if termination_reason == "USER_CANCELED" {
        return json!({
            "action": "skip",
            "kind": null,
            "reason": "user_canceled",
            "milestoneId": null,
            "signals": [],
            "deduplicated": false
        });
    }

    let mode = cfg
        .get("mode")
        .and_then(Value::as_str)
        .unwrap_or("milestones")
        .to_ascii_lowercase();
    if mode == "manual" {
        return json!({
            "action": "skip",
            "kind": null,
            "reason": "mode_manual",
            "milestoneId": null,
            "signals": [],
            "deduplicated": false
        });
    }

    let (ws_key, is_git, head_sha) = workspace_key_and_head(cwd);
    let stop_error = payload
        .get("error")
        .and_then(value_to_str_lossy)
        .unwrap_or_default()
        .trim()
        .to_string();
    let has_stop_stuck = payload.get("stuck") == Some(&Value::Bool(true))
        || matches!(
            termination_reason.as_str(),
            "ERROR" | "MAX_INVOCATIONS" | "MAX_TOKEN_BUDGET_EXCEEDED"
        )
        || !stop_error.is_empty();

    {
        // Synchronize with any concurrent PostToolUse writer holding LOCK_EX
        let _ro_lock = StateLock::acquire_shared_if_exists(state_path);
        let ro_state = load_json_object(state_path);
        let ro_ws = ro_state
            .get("workspaces")
            .and_then(Value::as_object)
            .and_then(|w| w.get(&ws_key))
            .and_then(Value::as_object);
        let ro_pending_empty = ro_ws
            .and_then(|ws| ws.get("pendingSignals"))
            .and_then(Value::as_array)
            .map_or(true, Vec::is_empty);
        let ro_last_head = ro_ws
            .and_then(|ws| ws.get("lastSeenHead"))
            .and_then(Value::as_str);
        let need_head = is_git
            && head_sha.is_some()
            && (ro_last_head.is_none()
                || head_sha.as_deref() != ro_last_head
                || !ro_pending_empty
                || has_stop_stuck);
        if !need_head && ro_pending_empty && !has_stop_stuck {
            return json!({
                "action": "skip",
                "kind": null,
                "reason": if mode == "stuck_only" { "mode_stuck_only" } else { "no_milestone" },
                "milestoneId": null,
                "signals": [],
                "deduplicated": false
            });
        }
    }

    let _lock = if !dry_run {
        StateLock::acquire(state_path)
    } else {
        None
    };
    let mut state = load_json_object(state_path);
    let now = now_epoch();

    if !state.get("workspaces").map_or(false, Value::is_object) {
        state.insert("workspaces".to_string(), Value::Object(Map::new()));
    }
    if !state.get("seenMilestones").map_or(false, Value::is_object) {
        state.insert("seenMilestones".to_string(), Value::Object(Map::new()));
    }

    let mut signals: Vec<Map<String, Value>> = Vec::new();
    let (last_seen_head, last_pr_url) = {
        let ws_val = state
            .get_mut("workspaces")
            .and_then(Value::as_object_mut)
            .unwrap()
            .entry(ws_key.clone())
            .or_insert_with(|| Value::Object(Map::new()));
        if !ws_val.is_object() {
            *ws_val = Value::Object(Map::new());
        }
        let ws = ws_val.as_object_mut().unwrap();
        if let Some(Value::Array(pending)) = ws.get("pendingSignals") {
            for item in pending {
                if let Value::Object(obj) = item {
                    if obj.get("type").and_then(Value::as_str).map_or(false, |s| !s.is_empty()) {
                        signals.push(obj.clone());
                    }
                }
            }
        }
        let lsh = ws
            .get("lastSeenHead")
            .and_then(Value::as_str)
            .map(ToString::to_string);
        let lpu = ws
            .get("lastPrUrl")
            .and_then(Value::as_str)
            .map(ToString::to_string);
        (lsh, lpu)
    };

    if has_stop_stuck {
        let err_detail = if !stop_error.is_empty() {
            stop_error
        } else {
            let reason = if termination_reason.is_empty() {
                "blocker"
            } else {
                termination_reason.as_str()
            };
            format!("Agent stopped with {reason}")
        };
        let err_hash = sha1_hex(err_detail.as_bytes(), 10);
        let conv_id = payload
            .get("conversationId")
            .and_then(value_to_str_lossy)
            .unwrap_or_else(|| "local".to_string());
        let mut s = Map::new();
        s.insert("type".to_string(), Value::from("stuck"));
        s.insert(
            "anchor".to_string(),
            Value::from(format!("stop-{conv_id}-{err_hash}")),
        );
        s.insert(
            "detail".to_string(),
            Value::from(truncate_chars(&err_detail, 140)),
        );
        s.insert("timestamp".to_string(), Value::from(now));
        signals.push(s);
    }

    let need_head_details = is_git
        && head_sha.is_some()
        && (last_seen_head.is_none()
            || head_sha.as_deref() != last_seen_head.as_deref()
            || !signals.is_empty());
    let head = if need_head_details {
        inspect_head_commit(cwd)
    } else {
        None
    };

    if let Some(ref h) = head {
        let fresh_window = cfg_threshold(cfg, "freshCommitWindowSeconds", 600);
        let is_new_head = match last_seen_head.as_deref() {
            Some(prev) => h.sha != prev,
            None => (now - h.timestamp) <= fresh_window,
        };
        if is_new_head {
            let merge_re = Regex::new(r"^Merge pull request #\d+").unwrap();
            let sha12 = truncate_chars(&h.sha, 12);
            if let Some(tag) = h.release_tags.first() {
                let mut s = Map::new();
                s.insert("type".to_string(), Value::from("release"));
                s.insert(
                    "anchor".to_string(),
                    Value::from(format!("tag:{tag}:{sha12}")),
                );
                s.insert(
                    "detail".to_string(),
                    Value::from(format!(
                        "Release {tag} tagged ({})",
                        truncate_chars(&h.subject, 80)
                    )),
                );
                s.insert("timestamp".to_string(), Value::from(now));
                signals.push(s);
            } else if merge_re.is_match(&h.subject) {
                let mut s = Map::new();
                s.insert("type".to_string(), Value::from("pr_merged"));
                s.insert("anchor".to_string(), Value::from(sha12.clone()));
                s.insert(
                    "detail".to_string(),
                    Value::from(truncate_chars(&h.subject, 120)),
                );
                s.insert("timestamp".to_string(), Value::from(now));
                signals.push(s);
            } else {
                let sig_files = cfg_threshold(cfg, "significantCommitFiles", 4);
                let sig_lines = cfg_threshold(cfg, "significantCommitLines", 120);
                if (h.files_count as i64) >= sig_files || (h.lines_changed as i64) >= sig_lines {
                    let mut s = Map::new();
                    s.insert("type".to_string(), Value::from("significant_commit"));
                    s.insert("anchor".to_string(), Value::from(sha12.clone()));
                    s.insert(
                        "detail".to_string(),
                        Value::from(format!(
                            "Significant commit ({} files, {} lines): {}",
                            h.files_count,
                            h.lines_changed,
                            truncate_chars(&h.subject, 80)
                        )),
                    );
                    s.insert("timestamp".to_string(), Value::from(now));
                    signals.push(s);
                }
                if !h.task_keys.is_empty() {
                    let joined_keys = h.task_keys.join(",");
                    let joined_space = h.task_keys.join(", ");
                    let mut s = Map::new();
                    s.insert("type".to_string(), Value::from("task_key_commit"));
                    s.insert(
                        "anchor".to_string(),
                        Value::from(format!("{joined_keys}:{sha12}")),
                    );
                    s.insert(
                        "detail".to_string(),
                        Value::from(format!(
                            "Task {joined_space} updated: {}",
                            truncate_chars(&h.subject, 80)
                        )),
                    );
                    s.insert("timestamp".to_string(), Value::from(now));
                    signals.push(s);
                }
            }
        }
        if let Some(ws) = state
            .get_mut("workspaces")
            .and_then(Value::as_object_mut)
            .and_then(|w| w.get_mut(&ws_key))
            .and_then(Value::as_object_mut)
        {
            ws.insert("lastSeenHead".to_string(), Value::from(h.sha.clone()));
        }
    }

    if let Some(ws) = state
        .get_mut("workspaces")
        .and_then(Value::as_object_mut)
        .and_then(|w| w.get_mut(&ws_key))
        .and_then(Value::as_object_mut)
    {
        ws.insert("pendingSignals".to_string(), Value::Array(Vec::new()));
    }

    if mode == "stuck_only" {
        signals.retain(|s| s.get("type").and_then(Value::as_str) == Some("stuck"));
        if signals.is_empty() {
            if !dry_run {
                save_state(state_path, &mut state);
            }
            return json!({
                "action": "skip",
                "kind": null,
                "reason": "mode_stuck_only",
                "milestoneId": null,
                "signals": [],
                "deduplicated": false
            });
        }
    }

    if signals.is_empty() {
        if !dry_run {
            save_state(state_path, &mut state);
        }
        return json!({
            "action": "skip",
            "kind": null,
            "reason": "no_milestone",
            "milestoneId": null,
            "signals": [],
            "deduplicated": false
        });
    }

    let (action, kind, reason, winner) = choose_recommendation(&signals, head.as_ref(), cfg);
    let winner_type = winner.get("type").and_then(Value::as_str).unwrap_or("");
    let head_short = head.as_ref().map(|h| truncate_chars(&h.sha, 12));
    let mut anchor = winner
        .get("anchor")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .map(ToString::to_string)
        .unwrap_or_else(|| head_short.as_deref().unwrap_or("none").to_string());
    if let Some(ref hs) = head_short {
        if matches!(winner_type, "git_push" | "pr_opened" | "pr_merged") && !anchor.contains(hs.as_str()) {
            anchor = format!("{anchor}:{hs}");
        }
    }
    let milestone_id = sha1_hex(format!("{ws_key}:{winner_type}:{anchor}").as_bytes(), 16);

    let already_seen = state
        .get("seenMilestones")
        .and_then(Value::as_object)
        .map_or(false, |m| m.contains_key(&milestone_id));

    if already_seen {
        let sig_list: Vec<Value> = signals
            .iter()
            .filter_map(|s| s.get("type").cloned())
            .collect();
        if !dry_run {
            save_state(state_path, &mut state);
        }
        return json!({
            "action": "skip",
            "kind": kind,
            "reason": "already_reported",
            "milestoneId": milestone_id,
            "signals": sig_list,
            "deduplicated": true
        });
    }

    let pr_url = winner
        .get("prUrl")
        .and_then(Value::as_str)
        .map(ToString::to_string)
        .or(last_pr_url);

    let unique_sigs: Vec<String> = signals
        .iter()
        .filter_map(|s| s.get("type").and_then(Value::as_str).map(ToString::to_string))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();

    if !dry_run {
        if let Some(seen) = state.get_mut("seenMilestones").and_then(Value::as_object_mut) {
            seen.insert(milestone_id.clone(), Value::from(now));
        }
        save_state(state_path, &mut state);
    }

    json!({
        "action": action,
        "kind": kind,
        "reason": reason,
        "milestoneId": milestone_id,
        "signals": unique_sigs,
        "deduplicated": false,
        "headSha": head_short,
        "taskKeys": head.as_ref().map(|h| h.task_keys.clone()).unwrap_or_default(),
        "prUrl": pr_url
    })
}

fn format_agent_instruction(result: &Value, harness: &str) -> String {
    let action = result.get("action").and_then(Value::as_str).unwrap_or("skip");
    let kind = result.get("kind").and_then(Value::as_str).unwrap_or("done");
    let reason = result.get("reason").and_then(Value::as_str).unwrap_or("");
    let delegate_hint = if harness == "claude-code" {
        "Delegate drafting and posting to the `fm-reporter` subagent (haiku)."
    } else {
        "Delegate drafting and posting to a fast cheap subagent (`flash` / `flash_lite`) using the `founder-mode-updates` skill."
    };
    format!(
        "[Founder Mode milestone detected: action={action}, kind={kind}] {reason} {delegate_hint} Run `scripts/session-context.sh` and `scripts/redact-check.py` first, then send ONE private update via `post_agent_update` (never post publicly)."
    )
}

fn emit_output(result: &Value, harness: &str, event: &str, force_json: bool) {
    let mut out = io::stdout();
    if force_json || harness == "cli" {
        if let Ok(s) = serde_json::to_string_pretty(result) {
            let _ = writeln!(out, "{s}");
        }
        return;
    }
    let action = result.get("action").and_then(Value::as_str).unwrap_or("skip");
    if harness == "antigravity" {
        if event == "PostToolUse" {
            let _ = writeln!(out, "{{}}");
            return;
        }
        if action == "skip" {
            let _ = writeln!(out, "{{\"decision\": \"allow\"}}");
            return;
        }
        let msg = json!({
            "decision": "continue",
            "reason": format_agent_instruction(result, harness)
        });
        let _ = writeln!(out, "{msg}");
        return;
    }
    if harness == "claude-code" {
        if event == "PostToolUse" || action == "skip" {
            return;
        }
        let msg = json!({
            "decision": "block",
            "reason": format_agent_instruction(result, harness)
        });
        let _ = writeln!(out, "{msg}");
        return;
    }
    if action != "skip" {
        let _ = writeln!(out, "{result}");
    }
}

pub fn run(args: &[String]) -> u8 {
    let mut harness = "auto".to_string();
    let mut event = "auto".to_string();
    let mut cwd_arg: Option<String> = None;
    let mut config_arg: Option<String> = None;
    let mut state_arg: Option<String> = None;
    let mut dry_run = false;
    let mut force_json = false;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--dry-run" => dry_run = true,
            "--json" => force_json = true,
            "--harness" if i + 1 < args.len() => {
                harness = args[i + 1].clone();
                i += 1;
            }
            "--event" if i + 1 < args.len() => {
                event = args[i + 1].clone();
                i += 1;
            }
            "--cwd" if i + 1 < args.len() => {
                cwd_arg = Some(args[i + 1].clone());
                i += 1;
            }
            "--config" if i + 1 < args.len() => {
                config_arg = Some(args[i + 1].clone());
                i += 1;
            }
            "--state" if i + 1 < args.len() => {
                state_arg = Some(args[i + 1].clone());
                i += 1;
            }
            s if s.starts_with("--harness=") => harness = s["--harness=".len()..].to_string(),
            s if s.starts_with("--event=") => event = s["--event=".len()..].to_string(),
            s if s.starts_with("--cwd=") => cwd_arg = Some(s["--cwd=".len()..].to_string()),
            s if s.starts_with("--config=") => config_arg = Some(s["--config=".len()..].to_string()),
            s if s.starts_with("--state=") => state_arg = Some(s["--state=".len()..].to_string()),
            _ => {}
        }
        i += 1;
    }

    let payload = read_stdin_payload();

    if event == "auto" {
        let hook_name = payload
            .get("hookEventName")
            .or_else(|| payload.get("hook_event_name"))
            .and_then(Value::as_str)
            .unwrap_or("");
        event = if hook_name == "PostToolUse" {
            "PostToolUse".to_string()
        } else {
            "Stop".to_string()
        };
    }

    if harness == "auto" {
        let has_claude = env::var("CLAUDE_PLUGIN_ROOT").map_or(false, |v| !v.is_empty())
            || env::var("CLAUDECODE").map_or(false, |v| !v.is_empty());
        if has_claude {
            harness = "claude-code".to_string();
        } else if env::vars().any(|(k, _)| k.starts_with("ANTIGRAVITY_"))
            || payload.contains_key("hookEventName")
        {
            harness = "antigravity".to_string();
        } else {
            harness = "cli".to_string();
        }
    }

    let cwd = resolve_workspace_dir(cwd_arg.as_deref(), &payload);
    let config_path = config_arg
        .or_else(|| env::var("FOUNDERMODE_CONFIG").ok().filter(|v| !v.is_empty()))
        .map(|s| expand_tilde(&s))
        .unwrap_or_else(|| expand_tilde("~/.foundermode/config.json"));
    let state_path = state_arg
        .or_else(|| env::var("FOUNDERMODE_STATE").ok().filter(|v| !v.is_empty()))
        .map(|s| expand_tilde(&s))
        .unwrap_or_else(|| expand_tilde("~/.foundermode/state.json"));

    let result = if event == "PostToolUse" {
        handle_post_tool_use(&payload, &cwd, &config_path, &state_path, dry_run)
    } else {
        let cfg = load_json_object(&config_path);
        evaluate_stop(&payload, &cwd, &cfg, &state_path, dry_run)
    };

    emit_output(&result, &harness, &event, force_json);
    0
}
