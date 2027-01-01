"""Which tool, model and session a post comes from."""

import os
import re
import subprocess
from pathlib import Path


def is_antigravity(call):
    return isinstance(call, dict) and "toolCall" in call


def session(call):
    thread = os.environ.get("T3CODE_THREAD_ID")
    if thread:
        environment = read(Path.home() / ".t3/userdata/environment-id")
        return {"harness": "t3-code", "sessionId": thread, "environmentId": environment} if environment else None
    if is_antigravity(call) or not call.get("session_id"):
        return None
    if tool(call) == "codex":
        return {"harness": "codex", "sessionId": call["session_id"]}
    remote = os.environ.get("CLAUDE_CODE_BRIDGE_SESSION_ID")
    return {"harness": "claude-code", "sessionId": call["session_id"], **({"remoteSessionId": remote} if remote else {})}


def tool(call=None):
    if os.environ.get("T3CODE_THREAD_ID"):
        return "t3-code"
    if is_antigravity(call):
        return "antigravity"
    return "codex" if os.environ.get("PLUGIN_ROOT") else "claude-code"


def is_helper(call):
    return bool(call.get("agent_id")) or os.environ.get("T3CODE_THREAD_ID", "").startswith("thread:delegated-task:")


def model(call):
    name = call.get("model") or call.get("modelName")
    return name if isinstance(name, str) and name and name != "auto" else None


def call_id(call):
    return call.get("tool_use_id") or (call.get("toolCall") or {}).get("id")


def origin(call):
    parts = {"tool": tool(call), "model": model(call), "session": session(call), "callId": call_id(call)}
    return {key: value for key, value in parts.items() if value}


def checkouts(cwd):
    """The project's folder. In a git worktree also the main folder, which is where the .env files usually are."""
    folder = git(cwd, "rev-parse", "--show-toplevel")
    if not folder:
        return [cwd]
    main = Path(cwd, git(cwd, "rev-parse", "--git-common-dir")).resolve().parent
    return [folder] if main == Path(folder).resolve() else [folder, str(main)]


def repository(folder):
    remote = git(folder, "remote", "get-url", "origin")
    match = re.search(r"github\.com[\w.-]*(?::\d+)?[:/]([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+?)(?:\.git)?/?$", remote)
    return match.group(1) if match else None


def git(folder, *command):
    try:
        return subprocess.run(
            ["git", "-C", folder, *command], capture_output=True, text=True, check=False, timeout=2).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def read(path):
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
