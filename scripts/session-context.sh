#!/usr/bin/env bash
# Deterministic zero-token session context collector for Founder Mode Agent Plugin.
# Uses native `bin/foundermode-gate` when installed (~9ms), falling back
# transparently to optimized zero-dep Python 3 stdlib (~53ms).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLUGIN_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
NATIVE_BIN="${PLUGIN_ROOT}/bin/foundermode-gate"

if [[ -z "${FOUNDERMODE_FORCE_PYTHON:-}" && -x "${NATIVE_BIN}" ]]; then
  if "${NATIVE_BIN}" context --plugin-root "${PLUGIN_ROOT}" "$@"; then
    exit 0
  fi
fi

exec python3 -S - "${PLUGIN_ROOT}" "$@" <<'PYEOF'
import json
import os
import re
import subprocess
import sys

TASK_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,7}-[1-9]\d*)\b")
PR_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")
GITHUB_REMOTE_PATTERNS = (
    re.compile(r"^git@[^:]+:([^/]+/[^/]+?)(?:\.git)?$"),
    re.compile(r"^ssh://git@[^/]+/([^/]+/[^/]+?)(?:\.git)?$"),
    re.compile(r"^https?://[^/]+/([^/]+/[^/]+?)(?:\.git)?$"),
)

_SAFE_BYTES = frozenset(
    b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.-~:"
)


def url_quote_colon(s: str) -> str:
    out = []
    for b in s.encode("utf-8"):
        if b in _SAFE_BYTES:
            out.append(chr(b))
        else:
            out.append(f"%{b:02X}")
    return "".join(out)


def parse_args(argv):
    opts = {"cwd": None, "harness": "auto", "config": None, "state": None, "check_gh": False}
    i = 0
    n = len(argv)
    while i < n:
        a = argv[i]
        if a == "--check-gh":
            opts["check_gh"] = True
        elif a in ("--cwd", "--harness", "--config", "--state"):
            if i + 1 < n:
                opts[a[2:]] = argv[i + 1]
                i += 1
        elif a.startswith("--cwd="):
            opts["cwd"] = a.split("=", 1)[1]
        elif a.startswith("--harness="):
            opts["harness"] = a.split("=", 1)[1]
        elif a.startswith("--config="):
            opts["config"] = a.split("=", 1)[1]
        elif a.startswith("--state="):
            opts["state"] = a.split("=", 1)[1]
        i += 1
    return opts


def run_cmd(args, cwd, timeout=1.5):
    try:
        proc = subprocess.run(
            args, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=timeout, check=False,
        )
        return proc.stdout.strip() if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def detect_harness(explicit):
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


def read_t3_environment_id():
    custom_path = os.environ.get("FOUNDERMODE_T3_ENV_ID_FILE")
    env_file = os.path.expanduser(custom_path) if custom_path else os.path.join(os.path.expanduser("~"), ".t3", "userdata", "environment-id")
    try:
        with open(env_file, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
            return value or None
    except OSError:
        return None


def normalize_repo(remote_url):
    if not remote_url:
        return None
    url = remote_url.strip()
    for pat in GITHUB_REMOTE_PATTERNS:
        m = pat.match(url)
        if m:
            return m.group(1)
    return None


def load_json_file(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def lookup_startup_mapping(config, repo):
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


def extract_task_keys(texts):
    found = set()
    for text in texts:
        if text:
            for match in TASK_KEY_RE.findall(text):
                found.add(match)
    return sorted(found)


def _read_regular_capped(path, max_bytes):
    try:
        import stat
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        with open(path, "rb") as fh:
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        return raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _find_git_dirs(cwd):
    if os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
        return None
    cur = cwd
    while True:
        if os.path.basename(cur) == ".git":
            return False
        dot_git = os.path.join(cur, ".git")
        if os.path.isdir(dot_git):
            git_dir = dot_git
            toplevel = os.path.realpath(cur)
            break
        if os.path.isfile(dot_git):
            content = _read_regular_capped(dot_git, 65536)
            if content is None:
                return None
            first = content.splitlines()[0].strip() if content.splitlines() else ""
            if first.startswith("gitdir:"):
                raw_dir = first[7:].strip()
                if not raw_dir:
                    return None
                git_dir = raw_dir if os.path.isabs(raw_dir) else os.path.normpath(os.path.join(cur, raw_dir))
                toplevel = os.path.realpath(cur)
                break
            return None
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent

    common_dir = git_dir
    commondir_file = os.path.join(git_dir, "commondir")
    if os.path.isfile(commondir_file):
        rel_raw = _read_regular_capped(commondir_file, 65536)
        if rel_raw is None:
            return None
        rel = rel_raw.strip()
        if rel:
            common_dir = rel if os.path.isabs(rel) else os.path.normpath(os.path.join(git_dir, rel))
    return (toplevel, git_dir, common_dir)


def _read_origin_url(common_dir):
    content = _read_regular_capped(os.path.join(common_dir, "config"), 4 * 1024 * 1024)
    if content is None:
        return False
    in_origin = False
    found_url = None
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith(";"):
            continue
        if line.startswith("[") and line.endswith("]"):
            lower = line.lower()
            if lower.startswith("[include"):
                return False
            in_origin = (lower == '[remote "origin"]')
            continue
        if in_origin and found_url is None and "=" in line:
            k, v = line.split("=", 1)
            if k.strip().lower() == "url":
                found_url = v.strip().strip('"')
    return found_url


def _read_branch(git_dir, common_dir):
    if os.path.isdir(os.path.join(common_dir, "reftable")):
        return None, None
    head_raw_full = _read_regular_capped(os.path.join(git_dir, "HEAD"), 65536)
    if head_raw_full is None:
        return None, None
    head_raw = head_raw_full.strip()
    if head_raw.startswith("ref:"):
        ref = head_raw[4:].strip()
        if ref == "refs/heads/.invalid":
            return None, None
        if ref.startswith("refs/heads/"):
            return ref[11:], False
        return ref, False
    if len(head_raw) >= 7:
        return head_raw[:7], True
    return None, None


def collect_git_context(cwd, check_gh, state):
    found = _find_git_dirs(cwd)
    if found is False:
        return {
            "repo": None, "branch": None, "prUrl": None,
            "recentCommits": [], "changedFilesCount": 0, "taskKeysFound": [],
        }

    if found is None:
        if run_cmd(["git", "rev-parse", "--is-inside-work-tree"], cwd) != "true":
            return {
                "repo": None, "branch": None, "prUrl": None,
                "recentCommits": [], "changedFilesCount": 0, "taskKeysFound": [],
            }
        top_raw = run_cmd(["git", "rev-parse", "--show-toplevel"], cwd) or cwd
        top_level = os.path.realpath(top_raw) if os.path.exists(top_raw) else top_raw
        remote = run_cmd(["git", "remote", "get-url", "origin"], cwd)
        branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd)
        if branch == "HEAD":
            short_sha = run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd)
            branch = f"detached@{short_sha}" if short_sha else None
    else:
        top_level, git_dir, common_dir = found
        remote_res = _read_origin_url(common_dir)
        remote = run_cmd(["git", "remote", "get-url", "origin"], cwd) if remote_res is False else remote_res
        raw_branch, is_detached = _read_branch(git_dir, common_dir)
        if is_detached is None:
            branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd)
            if branch == "HEAD":
                short_sha = run_cmd(["git", "rev-parse", "--short", "HEAD"], cwd)
                branch = f"detached@{short_sha}" if short_sha else None
        else:
            branch = f"detached@{raw_branch}" if (is_detached and raw_branch) else raw_branch

    repo = normalize_repo(remote)

    log_raw = None
    status_raw = None
    p_log = None
    p_status = None
    try:
        p_log = subprocess.Popen(
            ["git", "log", "-n", "5", "--format=%H%x1f%h%x1f%s%x1f%cI%x1f%b%x1e"],
            cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        p_status = subprocess.Popen(
            ["git", "status", "--porcelain"],
            cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
    except OSError:
        if p_log is not None:
            try:
                p_log.kill()
                p_log.wait(timeout=0.5)
            except (OSError, subprocess.SubprocessError):
                pass
            p_log = None
    if p_log is not None:
        try:
            log_out, _ = p_log.communicate(timeout=1.5)
            log_raw = log_out.strip() if p_log.returncode == 0 else None
        except subprocess.TimeoutExpired:
            p_log.kill()
            p_log.communicate()
    if p_status is not None:
        try:
            status_out, _ = p_status.communicate(timeout=1.5)
            status_raw = status_out.strip() if p_status.returncode == 0 else None
        except subprocess.TimeoutExpired:
            p_status.kill()
            p_status.communicate()

    recent_commits = []
    commit_texts = []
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
            recent_commits.append({
                "sha": sha, "shortSha": short_sha, "subject": subject, "timestamp": timestamp,
            })
            commit_texts.append(subject)
            if body:
                commit_texts.append(body)

    if branch and branch.startswith("detached@") and recent_commits:
        branch = f"detached@{recent_commits[0]['shortSha']}"
    if not recent_commits and found is not None:
        if run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd) is None:
            branch = None

    working_tree_count = len([line for line in status_raw.splitlines() if line.strip()]) if status_raw else 0
    head_changed_count = 0
    if working_tree_count == 0 and recent_commits:
        head_files = run_cmd(["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", "HEAD"], cwd)
        if head_files:
            head_changed_count = len([line for line in head_files.splitlines() if line.strip()])

    changed_files_count = working_tree_count if working_tree_count > 0 else head_changed_count

    pr_url = os.environ.get("FOUNDERMODE_PR_URL") or None
    if not pr_url:
        ws_map = state.get("workspaces")
        ws_state = ws_map.get(top_level, {}) if isinstance(ws_map, dict) else {}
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
        "repo": repo, "branch": branch, "prUrl": pr_url,
        "recentCommits": recent_commits, "changedFilesCount": changed_files_count,
        "taskKeysFound": task_keys,
    }


def main():
    plugin_root = sys.argv[1]
    opts = parse_args(sys.argv[2:])
    cwd_raw = os.path.expanduser(opts["cwd"]) if opts["cwd"] else os.getcwd()
    cwd = os.path.realpath(cwd_raw) if os.path.exists(cwd_raw) else os.path.realpath(os.getcwd())

    home = os.path.expanduser("~")
    config_path = os.path.expanduser(opts["config"] or os.environ.get("FOUNDERMODE_CONFIG") or os.path.join(home, ".foundermode", "config.json"))
    state_path = os.path.expanduser(opts["state"] or os.environ.get("FOUNDERMODE_STATE") or os.path.join(home, ".foundermode", "state.json"))

    config = load_json_file(config_path)
    state = load_json_file(state_path)
    manifest = load_json_file(os.path.join(plugin_root, "plugin.json"))

    t3_thread_id = os.environ.get("T3CODE_THREAD_ID") or None
    t3_env_id = read_t3_environment_id()
    t3_deep_link = (
        f"t3code://threads/{url_quote_colon(t3_env_id)}/{url_quote_colon(t3_thread_id)}"
        if (t3_env_id and t3_thread_id)
        else None
    )

    git_ctx = collect_git_context(cwd, opts["check_gh"], state)
    startup_mapping = lookup_startup_mapping(config, git_ctx["repo"])

    if startup_mapping and isinstance(startup_mapping.get("taskKeyPrefix"), str):
        prefix = startup_mapping["taskKeyPrefix"].strip()
        if prefix:
            filtered = [k for k in git_ctx["taskKeysFound"] if k.startswith(f"{prefix.upper()}-")]
            if filtered:
                git_ctx["taskKeysFound"] = filtered

    result = {
        "harness": detect_harness(opts["harness"]),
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
