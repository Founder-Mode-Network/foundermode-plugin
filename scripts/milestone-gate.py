#!/usr/bin/env python3
"""Deterministic zero-token Stage 1 milestone gate for Founder Mode Agent Plugin.

Zero-dependency optimized Python fallback (also python3 -S compatible).
Automatically bypassed when the native `bin/foundermode-gate` accelerator is installed.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time

DEFAULT_THRESHOLDS = {
    "significantCommitFiles": 4,
    "significantCommitLines": 120,
    "stuckFailureStreak": 3,
    "cooldownSeconds": 120,
    "freshCommitWindowSeconds": 600,
}

UI_EXTENSIONS = frozenset({
    ".swift", ".tsx", ".jsx", ".vue", ".svelte", ".css", ".scss",
    ".sass", ".less", ".html", ".storyboard", ".xib", ".astro",
})

MAX_SEEN_MILESTONES = 250
MAX_META_BYTES = 64 * 1024
MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_STDIN_BYTES = 16 * 1024 * 1024

PR_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")
TASK_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,7}-[1-9]\d*)\b")
RELEASE_TAG_RE = re.compile(r"^v?\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9.-]+)?$")
GH_PR_MERGE_RE = re.compile(r"\bgh\s+pr\s+merge\b")
GH_PR_CREATE_RE = re.compile(r"\bgh\s+pr\s+create\b")
GH_RELEASE_RE = re.compile(r"\bgh\s+release\s+create\b")
PKG_PUBLISH_RE = re.compile(r"\b(?:npm|pnpm|yarn|cargo|twine)\s+publish\b")
GIT_TAG_RE = re.compile(r"\bgit\s+tag\b")
GIT_TAG_SKIP_RE = re.compile(r"\bgit\s+tag\s+(-l|--list|-d|--delete)\b")
GIT_PUSH_RE = re.compile(r"\bgit\s+push\b")
GIT_TAG_PUSH_RE = re.compile(r"(--tags|refs/tags/)")
MERGE_PR_SUBJ_RE = re.compile(r"^Merge pull request #\d+")


def parse_args(argv: list[str]) -> dict:
    opts = {
        "harness": "auto",
        "event": "auto",
        "cwd": None,
        "config": None,
        "state": None,
        "dry_run": False,
        "force_json": False,
    }
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg == "--dry-run":
            opts["dry_run"] = True
        elif arg == "--json":
            opts["force_json"] = True
        elif arg in ("--harness", "--event", "--cwd", "--config", "--state"):
            if i + 1 < n:
                opts[arg[2:]] = argv[i + 1]
                i += 1
        elif arg.startswith("--harness="):
            opts["harness"] = arg.split("=", 1)[1]
        elif arg.startswith("--event="):
            opts["event"] = arg.split("=", 1)[1]
        elif arg.startswith("--cwd="):
            opts["cwd"] = arg.split("=", 1)[1]
        elif arg.startswith("--config="):
            opts["config"] = arg.split("=", 1)[1]
        elif arg.startswith("--state="):
            opts["state"] = arg.split("=", 1)[1]
        i += 1
    return opts


def _safe_int(val, default: int) -> int:
    if isinstance(val, bool):
        return default
    if isinstance(val, int):
        return val
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _read_regular_capped(path: str, max_bytes: int) -> str | None:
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


def read_stdin_payload() -> dict:
    if sys.stdin.isatty():
        return {}
    try:
        raw_bytes = sys.stdin.buffer.read(MAX_STDIN_BYTES + 1)
        if len(raw_bytes) > MAX_STDIN_BYTES:
            return {}
        raw = raw_bytes.decode("utf-8", errors="replace").strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def merge_config(user_cfg: dict) -> dict:
    thresholds = DEFAULT_THRESHOLDS.copy()
    if isinstance(user_cfg.get("thresholds"), dict):
        thresholds.update(user_cfg["thresholds"])
    video_style = {"enabled": True}
    if isinstance(user_cfg.get("videoStyle"), dict):
        video_style.update(user_cfg["videoStyle"])
    return {
        "mode": user_cfg.get("mode", "milestones"),
        "videoStyle": video_style,
        "thresholds": thresholds,
    }


class _StateLock:
    def __init__(self, state_path: str, enabled: bool, shared_if_exists: bool = False) -> None:
        self.state_path = state_path
        self.enabled = enabled
        self.shared_if_exists = shared_if_exists
        self.fd: int | None = None

    def __enter__(self):
        if not self.enabled:
            return self
        try:
            import fcntl
            lock_path = f"{self.state_path}.lock"
            if self.shared_if_exists:
                if not os.path.exists(lock_path):
                    return self
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                self.fd = os.open(lock_path, flags)
                fcntl.flock(self.fd, fcntl.LOCK_SH)
            else:
                parent = os.path.dirname(self.state_path)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
                self.fd = os.open(lock_path, flags, 0o600)
                fcntl.flock(self.fd, fcntl.LOCK_EX)
        except (ImportError, OSError):
            if self.fd is not None:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = None
        return self

    def __exit__(self, *_exc):
        if self.fd is not None:
            try:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


def save_state(path: str, state: dict) -> None:
    tmp = None
    created = False
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        seen = state.get("seenMilestones")
        if isinstance(seen, dict) and len(seen) > MAX_SEEN_MILESTONES:
            items = sorted(
                seen.items(),
                key=lambda kv: kv[1] if isinstance(kv[1], (int, float)) and not isinstance(kv[1], bool) else 0,
            )
            state["seenMilestones"] = dict(items[-MAX_SEEN_MILESTONES:])
        tmp = f"{path}.{os.getpid()}.{time.time_ns() & 0xFFFFFFFF:x}.tmp"
        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(tmp, flags, 0o600)
        created = True
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(state, indent=2) + "\n")
        os.replace(tmp, path)
    except OSError:
        if created and tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def run_git(args: list[str], cwd: str) -> str | None:
    import subprocess
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def resolve_workspace_dir(args_cwd: str | None, payload: dict) -> str:
    candidates = [args_cwd, payload.get("cwd")]
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths and isinstance(ws_paths[0], str):
        candidates.append(ws_paths[0])
    for cand in candidates:
        if isinstance(cand, str) and cand:
            expanded = os.path.expanduser(cand)
            if os.path.exists(expanded):
                return os.path.realpath(expanded)
    return os.path.realpath(os.getcwd())


def _is_safe_ref_name(ref_name: str) -> bool:
    if not ref_name or ref_name.startswith("/") or "\x00" in ref_name:
        return False
    parts = ref_name.split("/")
    return all(p not in ("", ".", "..") for p in parts)


def _resolve_ref_sha(git_dir: str, common_dir: str, ref_name: str, depth: int = 0) -> str | None:
    if depth > 8 or not _is_safe_ref_name(ref_name):
        return None
    for base in (git_dir, common_dir):
        ref_path = os.path.join(base, ref_name)
        raw = _read_regular_capped(ref_path, MAX_META_BYTES)
        if raw is not None:
            val = raw.strip()
            if val.startswith("ref:"):
                return _resolve_ref_sha(git_dir, common_dir, val[4:].strip(), depth + 1)
            if len(val) in (40, 64) and all(c in "0123456789abcdefABCDEF" for c in val):
                return val
    packed = os.path.join(common_dir, "packed-refs")
    packed_raw = _read_regular_capped(packed, MAX_CONFIG_BYTES)
    if packed_raw is not None:
        for line in packed_raw.splitlines():
            if line.startswith("#") or line.startswith("^"):
                continue
            parts = line.strip().split(" ", 1)
            if len(parts) == 2 and parts[1] == ref_name and len(parts[0]) in (40, 64):
                return parts[0]
    return None


def _fast_git_info(cwd: str) -> tuple[str, bool, str | None] | None:
    if os.environ.get("GIT_DIR") or os.environ.get("GIT_WORK_TREE"):
        return None
    cur = cwd
    while True:
        if os.path.basename(cur) == ".git":
            return (cwd, False, None)
        dot_git = os.path.join(cur, ".git")
        if os.path.isdir(dot_git):
            git_dir = dot_git
            toplevel = os.path.realpath(cur)
            break
        if os.path.isfile(dot_git):
            content = _read_regular_capped(dot_git, MAX_META_BYTES)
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
            return (cwd, False, None)
        cur = parent

    common_dir = git_dir
    commondir_file = os.path.join(git_dir, "commondir")
    if os.path.isfile(commondir_file):
        rel_raw = _read_regular_capped(commondir_file, MAX_META_BYTES)
        if rel_raw is None:
            return None
        rel = rel_raw.strip()
        if rel:
            common_dir = rel if os.path.isabs(rel) else os.path.normpath(os.path.join(git_dir, rel))

    if os.path.isdir(os.path.join(common_dir, "reftable")):
        return None

    head_raw_full = _read_regular_capped(os.path.join(git_dir, "HEAD"), MAX_META_BYTES)
    if head_raw_full is None:
        return None
    head_raw = head_raw_full.strip()

    if head_raw.startswith("ref:"):
        ref_name = head_raw[4:].strip()
        if ref_name == "refs/heads/.invalid" or not _is_safe_ref_name(ref_name):
            return None
        sha = _resolve_ref_sha(git_dir, common_dir, ref_name)
        return (toplevel, True, sha)
    if len(head_raw) in (40, 64) and all(c in "0123456789abcdefABCDEF" for c in head_raw):
        return (toplevel, True, head_raw)
    return None


def workspace_key_and_head(cwd: str) -> tuple[str, bool, str | None]:
    fast = _fast_git_info(cwd)
    if fast is not None:
        return fast
    out = run_git(["rev-parse", "--show-toplevel", "HEAD"], cwd)
    if out:
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if len(lines) >= 2:
            return os.path.realpath(lines[0]), True, lines[1]
    top = run_git(["rev-parse", "--show-toplevel"], cwd)
    if top:
        return os.path.realpath(top), True, None
    return cwd, False, None


def extract_tool_command(payload: dict) -> tuple[str, str | None, str]:
    cmd = ""
    tool_call = payload.get("toolCall")
    if isinstance(tool_call, dict):
        tc_args = tool_call.get("args")
        if isinstance(tc_args, dict):
            cmd = str(tc_args.get("CommandLine") or tc_args.get("command") or "")

    if not cmd:
        tool_input = payload.get("tool_input")
        if isinstance(tool_input, dict):
            cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or "")

    error: str | None = None
    err_val = payload.get("error")
    if isinstance(err_val, str) and err_val.strip():
        error = err_val.strip()

    output_text = ""
    tool_response = payload.get("tool_response")
    if isinstance(tool_response, dict):
        ec = tool_response.get("exitCode")
        if tool_response.get("is_error") or (isinstance(ec, int) and not isinstance(ec, bool) and ec != 0):
            error = error or str(tool_response.get("stderr") or "tool failed")
        output_text = str(tool_response.get("stdout") or tool_response.get("output") or "")
    elif isinstance(tool_response, str):
        output_text = tool_response

    return cmd, error, output_text


def sha1_hex(text: str, length: int) -> str:
    import hashlib
    return hashlib.sha1(text.encode("utf-8", errors="ignore")).hexdigest()[:length]


def handle_post_tool_use(
    payload: dict,
    cwd: str,
    config_path: str,
    state_path: str,
    dry_run: bool,
) -> dict:
    cmd, error, output_text = extract_tool_command(payload)
    ws_key, _, _ = workspace_key_and_head(cwd)

    if not error:
        normalized = " ".join(cmd.split())
        pr_match = (
            (PR_URL_RE.search(output_text) if "github.com/" in output_text else None)
            or (PR_URL_RE.search(normalized) if "github.com/" in normalized else None)
        )

        sig = None
        if "gh" in normalized or "git" in normalized or "publish" in normalized:
            if GH_PR_MERGE_RE.search(normalized):
                sig = ("pr_merged", pr_match.group(0) if pr_match else normalized[:80], "Pull request merged via gh CLI", True)
            elif GH_PR_CREATE_RE.search(normalized):
                sig = ("pr_opened", pr_match.group(0) if pr_match else normalized[:80], "Pull request opened via gh CLI", True)
            elif GH_RELEASE_RE.search(normalized) or PKG_PUBLISH_RE.search(normalized):
                sig = ("release", normalized[:80], f"Release command executed: {normalized[:80]}", False)
            elif GIT_TAG_RE.search(normalized) and not GIT_TAG_SKIP_RE.search(normalized):
                sig = ("release", normalized[:80], f"Git release tag created: {normalized[:80]}", False)
            elif GIT_PUSH_RE.search(normalized) and "--dry-run" not in normalized:
                is_tag_push = bool(GIT_TAG_PUSH_RE.search(normalized))
                st = "release" if is_tag_push else "git_push"
                sig = (st, normalized[:80], "Git push completed" if st == "git_push" else "Release tags pushed", False)

        if sig is None and pr_match is None:
            ro_state = load_json(state_path)
            workspaces = ro_state.get("workspaces")
            ws = workspaces.get(ws_key) if isinstance(workspaces, dict) else None
            prev_errors = _safe_int(ws.get("consecutiveErrors"), 0) if isinstance(ws, dict) else 0
            if prev_errors == 0:
                return {
                    "action": "skip",
                    "kind": None,
                    "reason": "noop_post_tool",
                    "milestoneId": None,
                    "signals": [],
                    "deduplicated": False,
                }

        with _StateLock(state_path, not dry_run):
            state = load_json(state_path)
            now = int(time.time())
            if not isinstance(state.get("workspaces"), dict):
                state["workspaces"] = {}
            workspaces = state["workspaces"]
            if not isinstance(workspaces.get(ws_key), dict):
                workspaces[ws_key] = {}
            ws = workspaces[ws_key]
            if not isinstance(ws.get("pendingSignals"), list):
                ws["pendingSignals"] = []
            pending = ws["pendingSignals"]
            ws["consecutiveErrors"] = 0
            if pr_match:
                ws["lastPrUrl"] = pr_match.group(0)
            recorded = []
            if sig is not None:
                sig_type, anchor, detail, include_pr = sig
                entry = {"type": sig_type, "anchor": anchor, "detail": detail, "timestamp": now}
                if include_pr:
                    entry["prUrl"] = pr_match.group(0) if pr_match else ws.get("lastPrUrl")
                pending.append(entry)
                recorded.append(sig_type)
            ws["pendingSignals"] = pending[-20:]
            if not dry_run:
                save_state(state_path, state)
        return {
            "action": "skip",
            "kind": None,
            "reason": "recorded_post_tool_signals" if recorded else "noop_post_tool",
            "milestoneId": None,
            "signals": recorded,
            "deduplicated": False,
        }

    cfg = merge_config(load_json(config_path))
    with _StateLock(state_path, not dry_run):
        state = load_json(state_path)
        now = int(time.time())
        if not isinstance(state.get("workspaces"), dict):
            state["workspaces"] = {}
        workspaces = state["workspaces"]
        if not isinstance(workspaces.get(ws_key), dict):
            workspaces[ws_key] = {}
        ws = workspaces[ws_key]
        if not isinstance(ws.get("pendingSignals"), list):
            ws["pendingSignals"] = []
        pending = ws["pendingSignals"]
        streak = _safe_int(ws.get("consecutiveErrors"), 0) + 1
        ws["consecutiveErrors"] = streak
        threshold = _safe_int(cfg["thresholds"].get("stuckFailureStreak"), 3)
        recorded = []
        if streak >= threshold:
            err_hash = sha1_hex(error, 10)
            pending.append({
                "type": "stuck",
                "anchor": f"err-{err_hash}",
                "detail": f"{streak} consecutive command failures: {error[:120]}",
                "timestamp": now,
            })
            recorded.append("stuck")
        ws["pendingSignals"] = pending[-20:]
        if not dry_run:
            save_state(state_path, state)
    return {
        "action": "skip",
        "kind": None,
        "reason": "recorded_post_tool_signals" if recorded else "noop_post_tool",
        "milestoneId": None,
        "signals": recorded,
        "deduplicated": False,
    }


def inspect_head_commit(cwd: str) -> dict | None:
    raw = run_git(["show", "--numstat", "--format=%H%x1f%ct%x1f%s%x1f%b%x1e", "HEAD"], cwd)
    if not raw:
        return None
    sep_idx = raw.find("\x1e")
    if sep_idx == -1:
        return None
    meta = raw[:sep_idx]
    numstat = raw[sep_idx + 1:]
    parts = meta.split("\x1f")
    if len(parts) < 3:
        return None
    sha = parts[0].strip()
    try:
        commit_ts = int(parts[1].strip())
    except ValueError:
        commit_ts = 0
    subject = parts[2].strip()
    body = parts[3].strip() if len(parts) > 3 else ""

    files: list[str] = []
    lines_changed = 0
    ui_count = 0
    for line in numstat.splitlines():
        if not line:
            continue
        cols = line.split("\t")
        if len(cols) >= 3:
            added, deleted, filepath = cols[0], cols[1], cols[2]
            files.append(filepath)
            if added.isdigit():
                lines_changed += int(added)
            if deleted.isdigit():
                lines_changed += int(deleted)
            _, ext = os.path.splitext(filepath)
            if ext.lower() in UI_EXTENSIONS:
                ui_count += 1

    tags_raw = run_git(["tag", "--points-at", "HEAD"], cwd) or ""
    tags = [t.strip() for t in tags_raw.splitlines() if t.strip()]
    release_tags = [t for t in tags if RELEASE_TAG_RE.match(t)]
    task_keys = sorted(set(TASK_KEY_RE.findall(f"{subject}\n{body}")))

    return {
        "sha": sha,
        "timestamp": commit_ts,
        "subject": subject,
        "body": body,
        "files": files,
        "filesCount": len(files),
        "linesChanged": lines_changed,
        "uiFilesCount": ui_count,
        "tags": tags,
        "releaseTags": release_tags,
        "taskKeys": task_keys,
    }


def choose_recommendation(signals: list[dict], head: dict | None, cfg: dict):
    priority = {
        "stuck": 1, "release": 2, "pr_merged": 3, "pr_opened": 4,
        "git_push": 5, "significant_commit": 6, "task_key_commit": 7,
    }
    winner = sorted(signals, key=lambda s: priority.get(s["type"], 99))[0]
    sig_type = winner["type"]
    video_enabled = bool(cfg.get("videoStyle", {}).get("enabled", True))
    ui_files_count = int(head["uiFilesCount"]) if head else 0
    files_count = int(head["filesCount"]) if head else 0

    if sig_type == "stuck":
        return ("text_card", "stuck", winner.get("detail") or "Agent is blocked and needs founder input.", winner)
    if sig_type == "release":
        return ("explainer_video" if video_enabled else "text_card", "released", winner.get("detail") or "New release shipped.", winner)
    if sig_type == "pr_merged":
        return ("screenshot_card" if ui_files_count > 0 else "text_card", "merged", winner.get("detail") or "Pull request merged.", winner)
    if sig_type == "pr_opened":
        if video_enabled and ui_files_count >= 2 and files_count >= 6:
            action = "explainer_video"
        elif ui_files_count > 0:
            action = "screenshot_card"
        else:
            action = "text_card"
        return (action, "ready_for_review", winner.get("detail") or "Pull request opened for review.", winner)
    if sig_type == "git_push":
        return ("screenshot_card" if ui_files_count > 0 else "text_card", "done", winner.get("detail") or "Commits pushed to remote.", winner)
    if sig_type in ("significant_commit", "task_key_commit"):
        return ("screenshot_card" if ui_files_count > 0 else "text_card", "done", winner.get("detail") or "Milestone commit created.", winner)
    return ("skip", "done", "No actionable milestone.", winner)


def evaluate_stop(payload: dict, cwd: str, cfg: dict, state_path: str, dry_run: bool) -> dict:
    if payload.get("continuationActive") is True or payload.get("stop_hook_active") is True:
        return {"action": "skip", "kind": None, "reason": "continuation_active", "milestoneId": None, "signals": [], "deduplicated": False}

    termination_reason = str(payload.get("terminationReason") or "")
    if termination_reason == "USER_CANCELED":
        return {"action": "skip", "kind": None, "reason": "user_canceled", "milestoneId": None, "signals": [], "deduplicated": False}

    mode = str(cfg.get("mode", "milestones")).lower()
    if mode == "manual":
        return {"action": "skip", "kind": None, "reason": "mode_manual", "milestoneId": None, "signals": [], "deduplicated": False}

    ws_key, is_git, head_sha = workspace_key_and_head(cwd)
    raw_stop_err = payload.get("error")
    if isinstance(raw_stop_err, (dict, list)):
        stop_error = json.dumps(raw_stop_err, separators=(",", ":"), sort_keys=True) if raw_stop_err else ""
    else:
        stop_error = str(raw_stop_err or "").strip()
    has_stop_stuck = (
        payload.get("stuck") is True
        or termination_reason in ("ERROR", "MAX_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED")
        or bool(stop_error)
    )

    with _StateLock(state_path, True, shared_if_exists=True):
        ro_state = load_json(state_path)
    ro_ws = ro_state.get("workspaces", {}).get(ws_key, {}) if isinstance(ro_state.get("workspaces"), dict) else {}
    ro_pending = ro_ws.get("pendingSignals", []) if isinstance(ro_ws, dict) and isinstance(ro_ws.get("pendingSignals"), list) else []
    ro_last_head = ro_ws.get("lastSeenHead") if isinstance(ro_ws, dict) and isinstance(ro_ws.get("lastSeenHead"), str) else None
    need_head = is_git and head_sha is not None and (
        ro_last_head is None or head_sha != ro_last_head or bool(ro_pending) or has_stop_stuck
    )
    if not need_head and not ro_pending and not has_stop_stuck:
        return {
            "action": "skip",
            "kind": None,
            "reason": "mode_stuck_only" if mode == "stuck_only" else "no_milestone",
            "milestoneId": None,
            "signals": [],
            "deduplicated": False,
        }

    with _StateLock(state_path, not dry_run):
        state = load_json(state_path)
        if not isinstance(state.get("workspaces"), dict):
            state["workspaces"] = {}
        workspaces = state["workspaces"]
        if not isinstance(workspaces.get(ws_key), dict):
            workspaces[ws_key] = {}
        ws = workspaces[ws_key]
        if not isinstance(state.get("seenMilestones"), dict):
            state["seenMilestones"] = {}
        seen = state["seenMilestones"]
        now = int(time.time())

        signals: list[dict] = []
        pending = ws.get("pendingSignals", [])
        if isinstance(pending, list):
            signals.extend(s for s in pending if isinstance(s, dict) and s.get("type"))

        if has_stop_stuck:
            err_detail = stop_error or f"Agent stopped with {termination_reason or 'blocker'}"
            err_hash = sha1_hex(err_detail, 10)
            conv_id = payload.get("conversationId") or "local"
            signals.append({
                "type": "stuck",
                "anchor": f"stop-{conv_id}-{err_hash}",
                "detail": err_detail[:140],
                "timestamp": now,
            })

        last_seen_head = ws.get("lastSeenHead") if isinstance(ws.get("lastSeenHead"), str) else None
        need_head_details = is_git and head_sha is not None and (
            last_seen_head is None or head_sha != last_seen_head or bool(signals)
        )
        head = inspect_head_commit(cwd) if need_head_details else None

        if head:
            fresh_window = _safe_int(cfg["thresholds"].get("freshCommitWindowSeconds"), 600)
            is_new_head = (
                (last_seen_head is not None and head["sha"] != last_seen_head)
                or (last_seen_head is None and (now - head["timestamp"]) <= fresh_window)
            )
            if is_new_head:
                if head["releaseTags"]:
                    tag = head["releaseTags"][0]
                    signals.append({"type": "release", "anchor": f"tag:{tag}:{head['sha'][:12]}", "detail": f"Release {tag} tagged ({head['subject'][:80]})", "timestamp": now})
                elif MERGE_PR_SUBJ_RE.match(head["subject"]):
                    signals.append({"type": "pr_merged", "anchor": head["sha"][:12], "detail": head["subject"][:120], "timestamp": now})
                else:
                    sig_files = _safe_int(cfg["thresholds"].get("significantCommitFiles"), 4)
                    sig_lines = _safe_int(cfg["thresholds"].get("significantCommitLines"), 120)
                    if head["filesCount"] >= sig_files or head["linesChanged"] >= sig_lines:
                        signals.append({
                            "type": "significant_commit",
                            "anchor": head["sha"][:12],
                            "detail": f"Significant commit ({head['filesCount']} files, {head['linesChanged']} lines): {head['subject'][:80]}",
                            "timestamp": now,
                        })
                    if head["taskKeys"]:
                        signals.append({
                            "type": "task_key_commit",
                            "anchor": f"{','.join(head['taskKeys'])}:{head['sha'][:12]}",
                            "detail": f"Task {', '.join(head['taskKeys'])} updated: {head['subject'][:80]}",
                            "timestamp": now,
                        })
            ws["lastSeenHead"] = head["sha"]

        ws["pendingSignals"] = []

        if mode == "stuck_only":
            signals = [s for s in signals if s.get("type") == "stuck"]
            if not signals:
                if not dry_run:
                    save_state(state_path, state)
                return {"action": "skip", "kind": None, "reason": "mode_stuck_only", "milestoneId": None, "signals": [], "deduplicated": False}

        if not signals:
            if not dry_run:
                save_state(state_path, state)
            return {"action": "skip", "kind": None, "reason": "no_milestone", "milestoneId": None, "signals": [], "deduplicated": False}

        action, kind, reason, winner = choose_recommendation(signals, head, cfg)
        anchor = winner.get("anchor") or (head["sha"][:12] if head else "none")
        if head and winner["type"] in ("git_push", "pr_opened", "pr_merged") and head["sha"][:12] not in str(anchor):
            anchor = f"{anchor}:{head['sha'][:12]}"
        milestone_id = sha1_hex(f"{ws_key}:{winner['type']}:{anchor}", 16)

        if milestone_id in seen:
            if not dry_run:
                save_state(state_path, state)
            return {
                "action": "skip",
                "kind": kind,
                "reason": "already_reported",
                "milestoneId": milestone_id,
                "signals": [s["type"] for s in signals],
                "deduplicated": True,
            }

        if not dry_run:
            seen[milestone_id] = now
            save_state(state_path, state)

        return {
            "action": action,
            "kind": kind,
            "reason": reason,
            "milestoneId": milestone_id,
            "signals": sorted(set(s["type"] for s in signals)),
            "deduplicated": False,
            "headSha": head["sha"][:12] if head else None,
            "taskKeys": head["taskKeys"] if head else [],
            "prUrl": winner.get("prUrl") or ws.get("lastPrUrl"),
        }


def format_agent_instruction(result: dict, harness: str) -> str:
    delegate_hint = (
        "Delegate drafting and posting to the `fm-reporter` subagent (haiku)."
        if harness == "claude-code"
        else "Delegate drafting and posting to a fast cheap subagent (`flash` / `flash_lite`) using the `founder-mode-updates` skill."
    )
    return (
        f"[Founder Mode milestone detected: action={result['action']}, kind={result['kind']}] {result['reason']} "
        f"{delegate_hint} Run `scripts/session-context.sh` and `scripts/redact-check.py` first, "
        f"then send ONE private update via `post_agent_update` (never post publicly)."
    )


def emit_output(result: dict, harness: str, event: str, force_json: bool) -> None:
    if force_json or harness == "cli":
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
        return
    if harness == "antigravity":
        if event == "PostToolUse":
            sys.stdout.write("{}\n")
            return
        if result["action"] == "skip":
            sys.stdout.write('{"decision": "allow"}\n')
            return
        sys.stdout.write(json.dumps({"decision": "continue", "reason": format_agent_instruction(result, harness)}) + "\n")
        return
    if harness == "claude-code":
        if event == "PostToolUse" or result["action"] == "skip":
            return
        sys.stdout.write(json.dumps({"decision": "block", "reason": format_agent_instruction(result, harness)}) + "\n")
        return
    if result["action"] != "skip":
        sys.stdout.write(json.dumps(result) + "\n")


def main() -> int:
    opts = parse_args(sys.argv[1:])
    payload = read_stdin_payload()
    event = opts["event"]
    if event == "auto":
        hook_name = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
        event = "PostToolUse" if hook_name == "PostToolUse" else "Stop"

    harness = opts["harness"]
    if harness == "auto":
        env = os.environ
        if env.get("CLAUDE_PLUGIN_ROOT") or env.get("CLAUDECODE"):
            harness = "claude-code"
        elif any(k.startswith("ANTIGRAVITY_") for k in env) or "hookEventName" in payload:
            harness = "antigravity"
        else:
            harness = "cli"

    cwd = resolve_workspace_dir(opts["cwd"], payload)
    home = os.path.expanduser("~")
    config_path = os.path.expanduser(opts["config"] or os.environ.get("FOUNDERMODE_CONFIG") or os.path.join(home, ".foundermode", "config.json"))
    state_path = os.path.expanduser(opts["state"] or os.environ.get("FOUNDERMODE_STATE") or os.path.join(home, ".foundermode", "state.json"))

    if event == "PostToolUse":
        result = handle_post_tool_use(payload, cwd, config_path, state_path, opts["dry_run"])
    else:
        cfg = merge_config(load_json(config_path))
        result = evaluate_stop(payload, cwd, cfg, state_path, opts["dry_run"])

    emit_output(result, harness, event, opts["force_json"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
