use regex::Regex;
use serde_json::{json, Map, Value};
use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};

use crate::git::{
    expand_tilde, find_git_dirs, normalize_repo, read_head, read_origin_url, run_cmd_timeout,
    run_git, HeadRef,
};

fn url_quote_colon(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        if b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-' | b'~' | b':') {
            out.push(b as char);
        } else {
            out.push_str(&format!("%{b:02X}"));
        }
    }
    out
}

fn detect_harness(explicit: Option<&str>) -> String {
    if let Some(h) = explicit {
        if !h.is_empty() && h != "auto" {
            return h.to_string();
        }
    }
    let has = |k: &str| env::var(k).map_or(false, |v| !v.is_empty());
    if has("CLAUDE_PLUGIN_ROOT") || has("CLAUDECODE") || has("CLAUDE_CODE_ENTRYPOINT") {
        return "claude-code".to_string();
    }
    if env::vars().any(|(k, _)| k.starts_with("ANTIGRAVITY_")) || has("GEMINI_CLI") {
        return "antigravity".to_string();
    }
    if env::vars().any(|(k, _)| k.starts_with("CODEX_")) {
        return "codex".to_string();
    }
    if env::vars().any(|(k, _)| k.starts_with("CURSOR_")) {
        return "cursor".to_string();
    }
    if has("T3CODE_THREAD_ID") {
        return "t3-code".to_string();
    }
    "unknown".to_string()
}

fn read_t3_environment_id() -> Option<String> {
    let path = env::var("FOUNDERMODE_T3_ENV_ID_FILE")
        .ok()
        .filter(|v| !v.is_empty())
        .map(|s| expand_tilde(&s))
        .unwrap_or_else(|| expand_tilde("~/.t3/userdata/environment-id"));
    let raw = fs::read_to_string(path).ok()?;
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        None
    } else {
        Some(trimmed.to_string())
    }
}

fn load_json_object(path: &Path) -> Map<String, Value> {
    match fs::read_to_string(path) {
        Ok(raw) => match serde_json::from_str::<Value>(&raw) {
            Ok(Value::Object(m)) => m,
            _ => Map::new(),
        },
        Err(_) => Map::new(),
    }
}

fn lookup_startup_mapping<'a>(config: &'a Map<String, Value>, repo: Option<&str>) -> Option<&'a Value> {
    let repo = repo?;
    let mapping = config.get("repoToVenture")?.as_object()?;
    let target = repo.to_ascii_lowercase();
    for (k, v) in mapping {
        if k.to_ascii_lowercase() == target && v.is_object() {
            return Some(v);
        }
    }
    None
}

fn collect_git_context(cwd: &Path, check_gh: bool, state: &Map<String, Value>) -> Value {
    let (top_level, remote, mut branch) = match find_git_dirs(cwd) {
        Some(None) => {
            return json!({
                "repo": null,
                "branch": null,
                "prUrl": null,
                "recentCommits": [],
                "changedFilesCount": 0,
                "taskKeysFound": []
            });
        }
        Some(Some(dirs)) => {
            let remote = match read_origin_url(&dirs.common_dir) {
                Ok(u) => u,
                Err(()) => run_git(&["remote", "get-url", "origin"], cwd),
            };
            let branch = match read_head(&dirs) {
                Some(HeadRef::Branch { name, sha }) => {
                    if sha.is_some() {
                        Some(name)
                    } else {
                        None
                    }
                }
                Some(HeadRef::Detached { sha }) => {
                    Some(format!("detached@{}", &sha[..7.min(sha.len())]))
                }
                None => {
                    let b = run_git(&["rev-parse", "--abbrev-ref", "HEAD"], cwd);
                    if b.as_deref() == Some("HEAD") {
                        run_git(&["rev-parse", "--short", "HEAD"], cwd)
                            .map(|s| format!("detached@{s}"))
                    } else {
                        b
                    }
                }
            };
            (dirs.toplevel.to_string_lossy().to_string(), remote, branch)
        }
        None => {
            if run_git(&["rev-parse", "--is-inside-work-tree"], cwd).as_deref() != Some("true") {
                return json!({
                    "repo": null,
                    "branch": null,
                    "prUrl": null,
                    "recentCommits": [],
                    "changedFilesCount": 0,
                    "taskKeysFound": []
                });
            }
            let top_raw = run_git(&["rev-parse", "--show-toplevel"], cwd)
                .unwrap_or_else(|| cwd.to_string_lossy().to_string());
            let top = fs::canonicalize(&top_raw)
                .unwrap_or_else(|_| PathBuf::from(&top_raw))
                .to_string_lossy()
                .to_string();
            let remote = run_git(&["remote", "get-url", "origin"], cwd);
            let b = run_git(&["rev-parse", "--abbrev-ref", "HEAD"], cwd);
            let branch = if b.as_deref() == Some("HEAD") {
                run_git(&["rev-parse", "--short", "HEAD"], cwd).map(|s| format!("detached@{s}"))
            } else {
                b
            };
            (top, remote, branch)
        }
    };

    let repo = normalize_repo(remote.as_deref());

    let (log_raw, status_raw, diff_raw) = std::thread::scope(|s| {
        let h_log = s.spawn(|| {
            run_git(
                &[
                    "log",
                    "-n",
                    "5",
                    "--format=%H%x1f%h%x1f%s%x1f%cI%x1f%b%x1e",
                ],
                cwd,
            )
        });
        let h_status = s.spawn(|| run_git(&["status", "--porcelain"], cwd));
        let h_diff = s.spawn(|| {
            run_git(
                &["diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "HEAD"],
                cwd,
            )
        });
        (
            h_log.join().ok().flatten(),
            h_status.join().ok().flatten(),
            h_diff.join().ok().flatten(),
        )
    });

    let mut recent_commits: Vec<Value> = Vec::new();
    let mut commit_texts: Vec<String> = Vec::new();
    if let Some(ref raw) = log_raw {
        for rec in raw.split('\x1e') {
            let rec = rec.trim();
            if rec.is_empty() {
                continue;
            }
            let parts: Vec<&str> = rec.split('\x1f').collect();
            if parts.len() < 4 {
                continue;
            }
            let sha = parts[0];
            let short_sha = parts[1];
            let subject = parts[2];
            let timestamp = parts[3];
            let body = if parts.len() > 4 { parts[4].trim() } else { "" };
            recent_commits.push(json!({
                "sha": sha,
                "shortSha": short_sha,
                "subject": subject,
                "timestamp": timestamp
            }));
            commit_texts.push(subject.to_string());
            if !body.is_empty() {
                commit_texts.push(body.to_string());
            }
        }
    }

    if let Some(ref b) = branch {
        if b.starts_with("detached@") {
            if let Some(short) = recent_commits
                .first()
                .and_then(|c| c.get("shortSha"))
                .and_then(Value::as_str)
            {
                branch = Some(format!("detached@{short}"));
            }
        }
    }

    let working_tree_count = status_raw
        .as_deref()
        .map(|s| s.lines().filter(|l| !l.trim().is_empty()).count())
        .unwrap_or(0);
    let head_changed_count = if !recent_commits.is_empty() {
        diff_raw
            .as_deref()
            .map(|s| s.lines().filter(|l| !l.trim().is_empty()).count())
            .unwrap_or(0)
    } else {
        0
    };
    let changed_files_count = if working_tree_count > 0 {
        working_tree_count
    } else {
        head_changed_count
    };

    let mut pr_url: Option<String> = env::var("FOUNDERMODE_PR_URL")
        .ok()
        .filter(|v| !v.is_empty());
    if pr_url.is_none() {
        pr_url = state
            .get("workspaces")
            .and_then(Value::as_object)
            .and_then(|w| w.get(&top_level))
            .and_then(Value::as_object)
            .and_then(|ws| ws.get("lastPrUrl"))
            .and_then(Value::as_str)
            .map(ToString::to_string);
    }
    if pr_url.is_none() {
        let pr_re = Regex::new(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+").unwrap();
        for text in &commit_texts {
            if text.contains("github.com/") {
                if let Some(m) = pr_re.find(text) {
                    pr_url = Some(m.as_str().to_string());
                    break;
                }
            }
        }
    }
    if pr_url.is_none() && check_gh {
        if let Some(gh_url) = run_cmd_timeout("gh", &["pr", "view", "--json", "url", "-q", ".url"], cwd, 2000) {
            if gh_url.starts_with("https://") {
                pr_url = Some(gh_url);
            }
        }
    }

    let tk_re = Regex::new(r"\b([A-Z][A-Z0-9]{1,7}-[1-9]\d*)\b").unwrap();
    let mut keys: BTreeSet<String> = BTreeSet::new();
    if let Some(ref b) = branch {
        for cap in tk_re.captures_iter(b) {
            if let Some(m) = cap.get(1) {
                keys.insert(m.as_str().to_string());
            }
        }
    }
    for text in &commit_texts {
        for cap in tk_re.captures_iter(text) {
            if let Some(m) = cap.get(1) {
                keys.insert(m.as_str().to_string());
            }
        }
    }

    json!({
        "repo": repo,
        "branch": branch,
        "prUrl": pr_url,
        "recentCommits": recent_commits,
        "changedFilesCount": changed_files_count,
        "taskKeysFound": keys.into_iter().collect::<Vec<String>>()
    })
}

pub fn run(args: &[String]) -> u8 {
    let mut cwd_arg: Option<String> = None;
    let mut harness_arg: Option<String> = None;
    let mut config_arg: Option<String> = None;
    let mut state_arg: Option<String> = None;
    let mut plugin_root_arg: Option<String> = None;
    let mut check_gh = false;

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--check-gh" => check_gh = true,
            "--cwd" if i + 1 < args.len() => {
                cwd_arg = Some(args[i + 1].clone());
                i += 1;
            }
            "--harness" if i + 1 < args.len() => {
                harness_arg = Some(args[i + 1].clone());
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
            "--plugin-root" if i + 1 < args.len() => {
                plugin_root_arg = Some(args[i + 1].clone());
                i += 1;
            }
            s if s.starts_with("--cwd=") => cwd_arg = Some(s["--cwd=".len()..].to_string()),
            s if s.starts_with("--harness=") => harness_arg = Some(s["--harness=".len()..].to_string()),
            s if s.starts_with("--config=") => config_arg = Some(s["--config=".len()..].to_string()),
            s if s.starts_with("--state=") => state_arg = Some(s["--state=".len()..].to_string()),
            s if s.starts_with("--plugin-root=") => plugin_root_arg = Some(s["--plugin-root=".len()..].to_string()),
            _ => {}
        }
        i += 1;
    }

    let cwd = if let Some(ref c) = cwd_arg {
        let p = expand_tilde(c);
        if p.exists() {
            fs::canonicalize(&p).unwrap_or(p)
        } else {
            env::current_dir()
                .and_then(fs::canonicalize)
                .unwrap_or_else(|_| PathBuf::from("."))
        }
    } else {
        env::current_dir()
            .and_then(fs::canonicalize)
            .unwrap_or_else(|_| PathBuf::from("."))
    };

    let plugin_root: PathBuf = plugin_root_arg
        .or_else(|| env::var("FOUNDERMODE_PLUGIN_ROOT").ok().filter(|v| !v.is_empty()))
        .or_else(|| env::var("CLAUDE_PLUGIN_ROOT").ok().filter(|v| !v.is_empty()))
        .map(|s| expand_tilde(&s))
        .unwrap_or_else(|| {
            env::current_exe()
                .ok()
                .and_then(|p| p.parent().and_then(|d| d.parent()).map(Path::to_path_buf))
                .unwrap_or_else(|| PathBuf::from("."))
        });

    let config_path = config_arg
        .or_else(|| env::var("FOUNDERMODE_CONFIG").ok().filter(|v| !v.is_empty()))
        .map(|s| expand_tilde(&s))
        .unwrap_or_else(|| expand_tilde("~/.foundermode/config.json"));
    let state_path = state_arg
        .or_else(|| env::var("FOUNDERMODE_STATE").ok().filter(|v| !v.is_empty()))
        .map(|s| expand_tilde(&s))
        .unwrap_or_else(|| expand_tilde("~/.foundermode/state.json"));

    let config = load_json_object(&config_path);
    let state = load_json_object(&state_path);
    let manifest = load_json_object(&plugin_root.join("plugin.json"));

    let t3_thread_id = env::var("T3CODE_THREAD_ID").ok().filter(|v| !v.is_empty());
    let t3_env_id = read_t3_environment_id();
    let t3_deep_link = match (&t3_env_id, &t3_thread_id) {
        (Some(e), Some(t)) => Some(format!(
            "t3code://threads/{}/{}",
            url_quote_colon(e),
            url_quote_colon(t)
        )),
        _ => None,
    };

    let mut git_ctx = collect_git_context(&cwd, check_gh, &state);
    let repo_str = git_ctx
        .get("repo")
        .and_then(Value::as_str)
        .map(ToString::to_string);
    let startup_mapping = lookup_startup_mapping(&config, repo_str.as_deref()).cloned();

    if let Some(Value::Object(ref sm)) = startup_mapping {
        if let Some(prefix_raw) = sm.get("taskKeyPrefix").and_then(Value::as_str) {
            let prefix = prefix_raw.trim();
            if !prefix.is_empty() {
                let want = format!("{}-", prefix.to_ascii_uppercase());
                if let Some(Value::Array(keys)) = git_ctx.get("taskKeysFound") {
                    let filtered: Vec<Value> = keys
                        .iter()
                        .filter(|k| k.as_str().map_or(false, |s| s.starts_with(&want)))
                        .cloned()
                        .collect();
                    if !filtered.is_empty() {
                        git_ctx["taskKeysFound"] = Value::Array(filtered);
                    }
                }
            }
        }
    }

    let plugin_version = manifest
        .get("version")
        .and_then(Value::as_str)
        .unwrap_or("0.1.0");

    let result = json!({
        "harness": detect_harness(harness_arg.as_deref()),
        "t3ThreadId": t3_thread_id,
        "t3EnvironmentId": t3_env_id,
        "t3DeepLink": t3_deep_link,
        "repo": git_ctx["repo"],
        "branch": git_ctx["branch"],
        "prUrl": git_ctx["prUrl"],
        "recentCommits": git_ctx["recentCommits"],
        "changedFilesCount": git_ctx["changedFilesCount"],
        "taskKeysFound": git_ctx["taskKeysFound"],
        "startupMapping": startup_mapping,
        "pluginVersion": plugin_version
    });

    if let Ok(out) = serde_json::to_string_pretty(&result) {
        let _ = writeln!(io::stdout(), "{out}");
    }
    0
}
