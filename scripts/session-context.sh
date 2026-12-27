#!/usr/bin/env bash
# Deterministic zero-token session context collector for Founder Mode Agent Plugin.
# Zero third-party dependencies (bash + Python 3 stdlib).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

exec python3 - "${PLUGIN_ROOT}" "$@" <<'PYEOF'
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional


TASK_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,7}-[1-9]\d*)\b")
PR_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")
GITHUB_REMOTE_PATTERNS = [
    re.compile(r"^git@[^:]+:([^/]+/[^/]+?)(?:\.git)?$"),
    re.compile(r"^ssh://git@[^/]+/([^/]+/[^/]+?)(?:\.git)?$"),
    re.compile(r"^https?://[^/]+/([^/]+/[^/]+?)(?:\.git)?$"),
]


def run_cmd(args: List[str], cwd: Path, timeout: float = 1.5) -> Optional[str]:
    try:
        proc = subprocess.run(
            args,
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def detect_harness(explicit: Optional[str]) -> str:
    if explicit and explicit != "auto":
        return explicit
    env = os.environ
    if env.get("CLAUDE_PLUGIN_ROOT") or env.get("CLAUDECODE") or env.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    if any(k.startswith("ANTIGRAVITY_") for k in env) or env.get("GEMINI_CLI"):
        return "antigravity"
    if any(k.startswith("CODEX_") for k in env):
        return "codex"
    if any(k.startswith("CURSOR_") for k in env):
        return "cursor"
    if env.get("T3CODE_THREAD_ID"):
        return "t3-code"
    return "unknown"


def read_t3_environment_id() -> Optional[str]:
    custom_path = os.environ.get("FOUNDERMODE_T3_ENV_ID_FILE")
    env_file = Path(custom_path).expanduser() if custom_path else Path.home() / ".t3" / "userdata" / "environment-id"
    try:
        if env_file.is_file():
            value = env_file.read_text(encoding="utf-8").strip()
            return value or None
    except OSError:
        return None
    return None


def normalize_repo(remote_url: Optional[str]) -> Optional[str]:
    if not remote_url:
        return None
    url = remote_url.strip()
    for pattern in GITHUB_REMOTE_PATTERNS:
        match = pattern.match(url)
        if match:
            return match.group(1)
    return None


def load_json_file(path: Path) -> Dict[str, Any]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def lookup_startup_mapping(config: Dict[str, Any], repo: Optional[str]) -> Optional[Dict[str, Any]]:
    if not repo:
        return None
    mapping = config.get("repoToVenture")
    if not isinstance(mapping, dict):
        return None
    target = repo.lower()
    for key, value in mapping.items():
        if isinstance(key, str) and key.lower() == target and isinstance(value, dict):
            return value
    return None


def extract_task_keys(texts: List[str], prefix: Optional[str] = None) -> List[str]:
    found = set()
    for text in texts:
        if not text:
            continue
        for match in TASK_KEY_RE.findall(text):
            if prefix:
                if match.startswith(f"{prefix.upper()}-"):
                    found.add(match)
            else:
                found.add(match)
    return sorted(found)


def collect_git_context(cwd: Path, check_gh: bool, state: Dict[str, Any]) -> Dict[str, Any]:
    in_git = run_cmd(["git", "rev-parse", "--is-inside-work-tree"], cwd)
    if in_git != "true":
        return {
            "repo": None,
            "branch": None,
            "prUrl": None,
            "recentCommits": [],
            "changedFilesCount": 0,
            "taskKeysFound": [],
        }

    top_level = run_cmd(["git", "rev-parse", "--show-toplevel"], cwd) or str(cwd)
    remote = run_cmd(["git", "remote", "get-url", "origin"], cwd)
    repo = normalize_repo(remote)

    branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd)
    if branch == "HEAD":
        short_sha = run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd)
        branch = f"detached@{short_sha}" if short_sha else None

    recent_commits: List[Dict[str, Any]] = []
    commit_texts: List[str] = []
    log_raw = run_cmd(
        ["git", "log", "-n", "5", "--format=%H%x1f%h%x1f%s%x1f%cI%x1f%b%x1e"],
        cwd,
    )
    if log_raw:
        for record in log_raw.split("\x1e"):
            record = record.strip()
            if not record:
                continue
            parts = record.split("\x1f")
            if len(parts) < 4:
                continue
            sha, short_sha, subject, timestamp = parts[0], parts[1], parts[2], parts[3]
            body = parts[4].strip() if len(parts) > 4 else ""
            recent_commits.append(
                {
                    "sha": sha,
                    "shortSha": short_sha,
                    "subject": subject,
                    "timestamp": timestamp,
                }
            )
            commit_texts.append(subject)
            if body:
                commit_texts.append(body)

    status_raw = run_cmd(["git", "status", "--porcelain"], cwd)
    working_tree_count = len([line for line in status_raw.splitlines() if line.strip()]) if status_raw else 0

    head_changed_count = 0
    if recent_commits:
        head_files = run_cmd(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "HEAD"], cwd)
        if head_files:
            head_changed_count = len([line for line in head_files.splitlines() if line.strip()])

    changed_files_count = working_tree_count if working_tree_count > 0 else head_changed_count

    pr_url: Optional[str] = os.environ.get("FOUNDERMODE_PR_URL") or None
    if not pr_url:
        # Check recorded state for this workspace
        ws_state = state.get("workspaces", {}).get(top_level, {}) if isinstance(state.get("workspaces"), dict) else {}
        if isinstance(ws_state, dict) and isinstance(ws_state.get("lastPrUrl"), str):
            pr_url = ws_state["lastPrUrl"]
    if not pr_url:
        for text in commit_texts:
            match = PR_URL_RE.search(text)
            if match:
                pr_url = match.group(0)
                break
    if not pr_url and check_gh:
        gh_url = run_cmd(["gh", "pr", "view", "--json", "url", "-q", ".url"], cwd, timeout=2.0)
        if gh_url and gh_url.startswith("https://"):
            pr_url = gh_url

    key_sources = ([branch] if branch else []) + commit_texts
    task_keys = extract_task_keys(key_sources)

    return {
        "repo": repo,
        "branch": branch,
        "prUrl": pr_url,
        "recentCommits": recent_commits,
        "changedFilesCount": changed_files_count,
        "taskKeysFound": task_keys,
    }


def main() -> int:
    plugin_root = Path(sys.argv[1])
    parser = argparse.ArgumentParser(description="Collect deterministic Founder Mode session context.")
    parser.add_argument("--cwd", default=None, help="Workspace directory to inspect (defaults to current directory).")
    parser.add_argument("--harness", default="auto", help="Override detected harness name.")
    parser.add_argument("--config", default=None, help="Path to ~/.foundermode/config.json.")
    parser.add_argument("--state", default=None, help="Path to ~/.foundermode/state.json.")
    parser.add_argument("--check-gh", action="store_true", help="Optionally query `gh pr view` if PR URL not found locally.")
    args = parser.parse_args(sys.argv[2:])

    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else Path.cwd().resolve()
    if not cwd.exists():
        cwd = Path.cwd().resolve()

    config_path = Path(
        args.config or os.environ.get("FOUNDERMODE_CONFIG") or (Path.home() / ".foundermode" / "config.json")
    ).expanduser()
    state_path = Path(
        args.state or os.environ.get("FOUNDERMODE_STATE") or (Path.home() / ".foundermode" / "state.json")
    ).expanduser()

    config = load_json_file(config_path)
    state = load_json_file(state_path)
    manifest = load_json_file(plugin_root / "plugin.json")

    t3_thread_id = os.environ.get("T3CODE_THREAD_ID") or None
    t3_env_id = read_t3_environment_id()
    t3_deep_link = (
        f"t3code://threads/{urllib.parse.quote(t3_env_id, safe=':')}/{urllib.parse.quote(t3_thread_id, safe=':')}"
        if (t3_env_id and t3_thread_id)
        else None
    )

    git_ctx = collect_git_context(cwd, args.check_gh, state)
    startup_mapping = lookup_startup_mapping(config, git_ctx["repo"])

    if startup_mapping and isinstance(startup_mapping.get("taskKeyPrefix"), str):
        prefix = startup_mapping["taskKeyPrefix"].strip()
        if prefix:
            filtered = [k for k in git_ctx["taskKeysFound"] if k.startswith(f"{prefix.upper()}-")]
            if filtered:
                git_ctx["taskKeysFound"] = filtered

    result = {
        "harness": detect_harness(args.harness),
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
        "pluginVersion": manifest.get("version", "0.1.0"),
    }

    sys.stdout.write(json.dumps(result, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
PYEOF
