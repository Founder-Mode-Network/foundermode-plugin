#!/usr/bin/env python3
"""Deterministic zero-token Stage 1 milestone gate for Founder Mode Agent Plugin.

Designed to run in <50ms on Stop and PostToolUse hooks across Antigravity,
Claude Code, Codex, Cursor, or standalone CLI without invoking any LLM.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_CONFIG: Dict[str, Any] = {
    "schemaVersion": 1,
    "mode": "milestones",
    "videoStyle": {
        "enabled": True,
        "theme": "dark",
        "voice": "af_heart",
        "maxDurationSeconds": 60,
        "rendererPath": "~/.agents/skills/explainer-video/scripts/render_video.py",
    },
    "thresholds": {
        "significantCommitFiles": 4,
        "significantCommitLines": 120,
        "stuckFailureStreak": 3,
        "cooldownSeconds": 120,
        "freshCommitWindowSeconds": 600,
    },
    "repoToVenture": {},
}

TASK_KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,7}-[1-9]\d*)\b")
PR_URL_RE = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+")
RELEASE_TAG_RE = re.compile(r"^v?\d+\.\d+(?:\.\d+)?(?:[-+][A-Za-z0-9.-]+)?$")

UI_EXTENSIONS = {
    ".swift",
    ".tsx",
    ".jsx",
    ".vue",
    ".svelte",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".html",
    ".storyboard",
    ".xib",
    ".astro",
}

MAX_SEEN_MILESTONES = 250


def read_stdin_payload() -> Dict[str, Any]:
    if sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read().strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_json(path: Path) -> Dict[str, Any]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except (OSError, json.JSONDecodeError):
        pass
    return {}


def merge_config(user_cfg: Dict[str, Any]) -> Dict[str, Any]:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    for key, val in user_cfg.items():
        if isinstance(val, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(val)
        else:
            cfg[key] = val
    return cfg


def save_state(path: Path, state: Dict[str, Any]) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        seen = state.get("seenMilestones")
        if isinstance(seen, dict) and len(seen) > MAX_SEEN_MILESTONES:
            items = sorted(seen.items(), key=lambda kv: kv[1])
            state["seenMilestones"] = dict(items[-MAX_SEEN_MILESTONES:])
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
        tmp.replace(path)
    except OSError:
        # Fail open on state write issues; never break the agent loop.
        pass


def run_git(args: List[str], cwd: Path) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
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


def resolve_workspace_dir(args_cwd: Optional[str], payload: Dict[str, Any]) -> Path:
    candidates: List[Optional[str]] = [args_cwd, payload.get("cwd")]
    ws_paths = payload.get("workspacePaths")
    if isinstance(ws_paths, list) and ws_paths and isinstance(ws_paths[0], str):
        candidates.append(ws_paths[0])
    for candidate in candidates:
        if candidate:
            path = Path(candidate).expanduser()
            if path.exists():
                return path.resolve()
    return Path.cwd().resolve()


def workspace_key_and_head(cwd: Path) -> Tuple[str, bool, Optional[str]]:
    """Single git invocation returning (workspace_key, is_git_repo, head_sha)."""
    out = run_git(["rev-parse", "--show-toplevel", "HEAD"], cwd)
    if out:
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        if len(lines) >= 2:
            return str(Path(lines[0]).resolve()), True, lines[1]
    top = run_git(["rev-parse", "--show-toplevel"], cwd)
    if top:
        return str(Path(top).resolve()), True, None
    return str(cwd), False, None


def extract_tool_command(payload: Dict[str, Any]) -> Tuple[str, Optional[str], str]:
    """Return (command_str, error_str, output_text) across Antigravity and Claude Code payloads."""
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

    error: Optional[str] = None
    if isinstance(payload.get("error"), str) and payload["error"].strip():
        error = payload["error"].strip()

    output_text = ""
    tool_response = payload.get("tool_response")
    if isinstance(tool_response, dict):
        if tool_response.get("is_error") or (
            isinstance(tool_response.get("exitCode"), int) and tool_response["exitCode"] != 0
        ):
            error = error or str(tool_response.get("stderr") or "tool failed")
        output_text = str(tool_response.get("stdout") or tool_response.get("output") or "")
    elif isinstance(tool_response, str):
        output_text = tool_response

    return cmd, error, output_text


def handle_post_tool_use(
    payload: Dict[str, Any],
    cwd: Path,
    cfg: Dict[str, Any],
    state: Dict[str, Any],
    state_path: Path,
    dry_run: bool,
) -> Dict[str, Any]:
    ws_key, _, _ = workspace_key_and_head(cwd)
    cmd, error, output_text = extract_tool_command(payload)
    now = int(time.time())

    workspaces = state.setdefault("workspaces", {})
    ws = workspaces.setdefault(ws_key, {})
    pending: List[Dict[str, Any]] = ws.setdefault("pendingSignals", [])

    recorded: List[str] = []

    if error:
        streak = int(ws.get("consecutiveErrors", 0)) + 1
        ws["consecutiveErrors"] = streak
        threshold = int(cfg["thresholds"].get("stuckFailureStreak", 3))
        if streak >= threshold:
            err_hash = hashlib.sha1(error.encode("utf-8", errors="ignore")).hexdigest()[:10]
            pending.append(
                {
                    "type": "stuck",
                    "anchor": f"err-{err_hash}",
                    "detail": f"{streak} consecutive command failures: {error[:120]}",
                    "timestamp": now,
                }
            )
            recorded.append("stuck")
    else:
        ws["consecutiveErrors"] = 0
        normalized = " ".join(cmd.split())
        pr_match = PR_URL_RE.search(output_text) or PR_URL_RE.search(normalized)
        if pr_match:
            ws["lastPrUrl"] = pr_match.group(0)

        if re.search(r"\bgh\s+pr\s+merge\b", normalized):
            pending.append(
                {
                    "type": "pr_merged",
                    "anchor": pr_match.group(0) if pr_match else normalized[:80],
                    "prUrl": pr_match.group(0) if pr_match else ws.get("lastPrUrl"),
                    "detail": "Pull request merged via gh CLI",
                    "timestamp": now,
                }
            )
            recorded.append("pr_merged")
        elif re.search(r"\bgh\s+pr\s+create\b", normalized):
            pending.append(
                {
                    "type": "pr_opened",
                    "anchor": pr_match.group(0) if pr_match else normalized[:80],
                    "prUrl": pr_match.group(0) if pr_match else ws.get("lastPrUrl"),
                    "detail": "Pull request opened via gh CLI",
                    "timestamp": now,
                }
            )
            recorded.append("pr_opened")
        elif re.search(r"\bgh\s+release\s+create\b", normalized) or re.search(
            r"\b(npm|pnpm|yarn|cargo|twine)\s+publish\b", normalized
        ):
            pending.append(
                {
                    "type": "release",
                    "anchor": normalized[:80],
                    "detail": f"Release command executed: {normalized[:80]}",
                    "timestamp": now,
                }
            )
            recorded.append("release")
        elif re.search(r"\bgit\s+tag\b", normalized) and not re.search(r"\bgit\s+tag\s+(-l|--list|-d|--delete)\b", normalized):
            pending.append(
                {
                    "type": "release",
                    "anchor": normalized[:80],
                    "detail": f"Git release tag created: {normalized[:80]}",
                    "timestamp": now,
                }
            )
            recorded.append("release")
        elif re.search(r"\bgit\s+push\b", normalized) and "--dry-run" not in normalized:
            is_tag_push = bool(re.search(r"(--tags|refs/tags/)", normalized))
            sig_type = "release" if is_tag_push else "git_push"
            pending.append(
                {
                    "type": sig_type,
                    "anchor": normalized[:80],
                    "detail": "Git push completed" if sig_type == "git_push" else "Release tags pushed",
                    "timestamp": now,
                }
            )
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


def inspect_head_commit(cwd: Path) -> Optional[Dict[str, Any]]:
    meta = run_git(["show", "-s", "--format=%H%x1f%ct%x1f%s%x1f%b", "HEAD"], cwd)
    if not meta:
        return None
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

    numstat = run_git(["show", "--numstat", "--format=", "HEAD"], cwd) or ""
    files: List[str] = []
    lines_changed = 0
    for line in numstat.splitlines():
        cols = line.split("\t")
        if len(cols) >= 3:
            added, deleted, filepath = cols[0], cols[1], cols[2]
            files.append(filepath)
            if added.isdigit():
                lines_changed += int(added)
            if deleted.isdigit():
                lines_changed += int(deleted)

    tags_raw = run_git(["tag", "--points-at", "HEAD"], cwd) or ""
    tags = [t.strip() for t in tags_raw.splitlines() if t.strip()]
    release_tags = [t for t in tags if RELEASE_TAG_RE.match(t)]

    ui_files = [f for f in files if Path(f).suffix.lower() in UI_EXTENSIONS]
    task_keys = sorted(set(TASK_KEY_RE.findall(f"{subject}\n{body}")))

    return {
        "sha": sha,
        "timestamp": commit_ts,
        "subject": subject,
        "body": body,
        "files": files,
        "filesCount": len(files),
        "linesChanged": lines_changed,
        "uiFilesCount": len(ui_files),
        "tags": tags,
        "releaseTags": release_tags,
        "taskKeys": task_keys,
    }


def choose_recommendation(
    signals: List[Dict[str, Any]],
    head: Optional[Dict[str, Any]],
    cfg: Dict[str, Any],
) -> Tuple[str, str, str, Dict[str, Any]]:
    """Return (action, kind, reason, winning_signal)."""
    priority = {
        "stuck": 1,
        "release": 2,
        "pr_merged": 3,
        "pr_opened": 4,
        "git_push": 5,
        "significant_commit": 6,
        "task_key_commit": 7,
    }
    winner = sorted(signals, key=lambda s: priority.get(s["type"], 99))[0]
    sig_type = winner["type"]

    video_enabled = bool(cfg.get("videoStyle", {}).get("enabled", True))
    ui_files_count = int(head["uiFilesCount"]) if head else 0
    files_count = int(head["filesCount"]) if head else 0

    if sig_type == "stuck":
        return ("text_card", "stuck", winner.get("detail") or "Agent is blocked and needs founder input.", winner)

    if sig_type == "release":
        action = "explainer_video" if video_enabled else "text_card"
        return (action, "released", winner.get("detail") or "New release shipped.", winner)

    if sig_type == "pr_merged":
        action = "screenshot_card" if ui_files_count > 0 else "text_card"
        return (action, "merged", winner.get("detail") or "Pull request merged.", winner)

    if sig_type == "pr_opened":
        if video_enabled and ui_files_count >= 2 and files_count >= 6:
            action = "explainer_video"
        elif ui_files_count > 0:
            action = "screenshot_card"
        else:
            action = "text_card"
        return (action, "ready_for_review", winner.get("detail") or "Pull request opened for review.", winner)

    if sig_type == "git_push":
        action = "screenshot_card" if ui_files_count > 0 else "text_card"
        return (action, "done", winner.get("detail") or "Commits pushed to remote.", winner)

    if sig_type in ("significant_commit", "task_key_commit"):
        action = "screenshot_card" if ui_files_count > 0 else "text_card"
        return (action, "done", winner.get("detail") or "Milestone commit created.", winner)

    return ("skip", "done", "No actionable milestone.", winner)


def evaluate_stop(
    payload: Dict[str, Any],
    cwd: Path,
    cfg: Dict[str, Any],
    state: Dict[str, Any],
    state_path: Path,
    dry_run: bool,
) -> Dict[str, Any]:
    # 1. Loop & cancellation guards (zero tokens)
    if payload.get("continuationActive") is True or payload.get("stop_hook_active") is True:
        return {
            "action": "skip",
            "kind": None,
            "reason": "continuation_active",
            "milestoneId": None,
            "signals": [],
            "deduplicated": False,
        }

    termination_reason = str(payload.get("terminationReason") or "")
    if termination_reason == "USER_CANCELED":
        return {
            "action": "skip",
            "kind": None,
            "reason": "user_canceled",
            "milestoneId": None,
            "signals": [],
            "deduplicated": False,
        }

    mode = str(cfg.get("mode", "milestones")).lower()
    if mode == "manual":
        return {
            "action": "skip",
            "kind": None,
            "reason": "mode_manual",
            "milestoneId": None,
            "signals": [],
            "deduplicated": False,
        }

    ws_key, is_git, head_sha = workspace_key_and_head(cwd)
    workspaces = state.setdefault("workspaces", {})
    ws = workspaces.setdefault(ws_key, {})
    seen = state.setdefault("seenMilestones", {})
    now = int(time.time())

    signals: List[Dict[str, Any]] = []
    pending = ws.get("pendingSignals", [])
    if isinstance(pending, list):
        signals.extend(s for s in pending if isinstance(s, dict) and s.get("type"))

    # Explicit stuck signals from stop payload
    stop_error = str(payload.get("error") or "").strip()
    if (
        payload.get("stuck") is True
        or termination_reason in ("ERROR", "MAX_INVOCATIONS", "MAX_TOKEN_BUDGET_EXCEEDED")
        or bool(stop_error)
    ):
        err_detail = stop_error or f"Agent stopped with {termination_reason or 'blocker'}"
        err_hash = hashlib.sha1(err_detail.encode("utf-8", errors="ignore")).hexdigest()[:10]
        signals.append(
            {
                "type": "stuck",
                "anchor": f"stop-{payload.get('conversationId', 'local')}-{err_hash}",
                "detail": err_detail[:140],
                "timestamp": now,
            }
        )

    last_seen_head = ws.get("lastSeenHead")
    need_head_details = is_git and head_sha is not None and (
        last_seen_head is None or head_sha != last_seen_head or bool(signals)
    )
    head = inspect_head_commit(cwd) if need_head_details else None

    if head:
        fresh_window = int(cfg["thresholds"].get("freshCommitWindowSeconds", 600))
        is_new_head = (
            (last_seen_head is not None and head["sha"] != last_seen_head)
            or (last_seen_head is None and (now - head["timestamp"]) <= fresh_window)
        )

        if is_new_head:
            if head["releaseTags"]:
                tag = head["releaseTags"][0]
                signals.append(
                    {
                        "type": "release",
                        "anchor": f"tag:{tag}:{head['sha'][:12]}",
                        "detail": f"Release {tag} tagged ({head['subject'][:80]})",
                        "timestamp": now,
                    }
                )
            elif re.match(r"^Merge pull request #\d+", head["subject"]):
                signals.append(
                    {
                        "type": "pr_merged",
                        "anchor": head["sha"][:12],
                        "detail": head["subject"][:120],
                        "timestamp": now,
                    }
                )
            else:
                sig_files = int(cfg["thresholds"].get("significantCommitFiles", 4))
                sig_lines = int(cfg["thresholds"].get("significantCommitLines", 120))
                if head["filesCount"] >= sig_files or head["linesChanged"] >= sig_lines:
                    signals.append(
                        {
                            "type": "significant_commit",
                            "anchor": head["sha"][:12],
                            "detail": (
                                f"Significant commit ({head['filesCount']} files, "
                                f"{head['linesChanged']} lines): {head['subject'][:80]}"
                            ),
                            "timestamp": now,
                        }
                    )
                if head["taskKeys"]:
                    signals.append(
                        {
                            "type": "task_key_commit",
                            "anchor": f"{','.join(head['taskKeys'])}:{head['sha'][:12]}",
                            "detail": f"Task {', '.join(head['taskKeys'])} updated: {head['subject'][:80]}",
                            "timestamp": now,
                        }
                    )

        # Always advance lastSeenHead so old commits are never re-evaluated
        ws["lastSeenHead"] = head["sha"]

    # Clear consumed pending signals regardless of mode/dedup
    ws["pendingSignals"] = []

    if mode == "stuck_only":
        signals = [s for s in signals if s.get("type") == "stuck"]
        if not signals:
            if not dry_run:
                save_state(state_path, state)
            return {
                "action": "skip",
                "kind": None,
                "reason": "mode_stuck_only",
                "milestoneId": None,
                "signals": [],
                "deduplicated": False,
            }

    if not signals:
        if not dry_run:
            save_state(state_path, state)
        return {
            "action": "skip",
            "kind": None,
            "reason": "no_milestone",
            "milestoneId": None,
            "signals": [],
            "deduplicated": False,
        }

    action, kind, reason, winner = choose_recommendation(signals, head, cfg)
    anchor = winner.get("anchor") or (head["sha"][:12] if head else "none")
    if head and winner["type"] in ("git_push", "pr_opened", "pr_merged") and head["sha"][:12] not in str(anchor):
        anchor = f"{anchor}:{head['sha'][:12]}"
    milestone_id = hashlib.sha1(f"{ws_key}:{winner['type']}:{anchor}".encode("utf-8")).hexdigest()[:16]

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


def format_agent_instruction(result: Dict[str, Any], harness: str) -> str:
    action = result["action"]
    kind = result["kind"]
    reason = result["reason"]
    delegate_hint = (
        "Delegate drafting and posting to the `fm-reporter` subagent (haiku)."
        if harness == "claude-code"
        else "Delegate drafting and posting to a fast cheap subagent (`flash` / `flash_lite`) using the `founder-mode-updates` skill."
    )
    return (
        f"[Founder Mode milestone detected: action={action}, kind={kind}] {reason} "
        f"{delegate_hint} Run `scripts/session-context.sh` and `scripts/redact-check.py` first, "
        f"then send ONE private update via `post_agent_update` (never post publicly)."
    )


def emit_output(result: Dict[str, Any], harness: str, event: str, force_json: bool) -> None:
    if force_json or harness == "cli":
        sys.stdout.write(json.dumps(result, indent=2) + "\n")
        return

    if harness == "antigravity":
        if event == "PostToolUse":
            sys.stdout.write("{}\n")
            return
        if result["action"] == "skip":
            sys.stdout.write(json.dumps({"decision": "allow"}) + "\n")
            return
        sys.stdout.write(
            json.dumps(
                {
                    "decision": "continue",
                    "reason": format_agent_instruction(result, harness),
                }
            )
            + "\n"
        )
        return

    if harness == "claude-code":
        if event == "PostToolUse" or result["action"] == "skip":
            # Silent exit 0 = zero tokens injected into Claude Code
            return
        sys.stdout.write(
            json.dumps(
                {
                    "decision": "block",
                    "reason": format_agent_instruction(result, harness),
                }
            )
            + "\n"
        )
        return

    # Codex / Cursor / generic fallback: only emit when actionable
    if result["action"] != "skip":
        sys.stdout.write(json.dumps(result) + "\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Founder Mode zero-token milestone gate.")
    parser.add_argument(
        "--harness",
        default="auto",
        choices=["auto", "antigravity", "claude-code", "codex", "cursor", "cli"],
        help="Target harness output format.",
    )
    parser.add_argument(
        "--event",
        default="auto",
        choices=["auto", "PostToolUse", "Stop", "check"],
        help="Lifecycle event being evaluated.",
    )
    parser.add_argument("--cwd", default=None, help="Workspace directory override.")
    parser.add_argument("--config", default=None, help="Path to ~/.foundermode/config.json.")
    parser.add_argument("--state", default=None, help="Path to ~/.foundermode/state.json.")
    parser.add_argument("--dry-run", action="store_true", help="Do not mutate state.json.")
    parser.add_argument("--json", dest="force_json", action="store_true", help="Always output raw recommendation JSON.")
    args = parser.parse_args()

    payload = read_stdin_payload()
    event = args.event
    if event == "auto":
        hook_name = str(payload.get("hookEventName") or payload.get("hook_event_name") or "")
        event = "PostToolUse" if hook_name == "PostToolUse" else "Stop"

    harness = args.harness
    if harness == "auto":
        if os.environ.get("CLAUDE_PLUGIN_ROOT") or os.environ.get("CLAUDECODE"):
            harness = "claude-code"
        elif any(k.startswith("ANTIGRAVITY_") for k in os.environ) or "hookEventName" in payload:
            harness = "antigravity"
        else:
            harness = "cli"

    cwd = resolve_workspace_dir(args.cwd, payload)
    config_path = Path(
        args.config or os.environ.get("FOUNDERMODE_CONFIG") or (Path.home() / ".foundermode" / "config.json")
    ).expanduser()
    state_path = Path(
        args.state or os.environ.get("FOUNDERMODE_STATE") or (Path.home() / ".foundermode" / "state.json")
    ).expanduser()

    cfg = merge_config(load_json(config_path))
    state = load_json(state_path)

    if event == "PostToolUse":
        result = handle_post_tool_use(payload, cwd, cfg, state, state_path, args.dry_run)
    else:
        result = evaluate_stop(payload, cwd, cfg, state, state_path, args.dry_run)

    emit_output(result, harness, event, args.force_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
