"""The hook protocol belongs to the provider. The session belongs to the outer host."""

import argparse
import os
import re
import subprocess
from pathlib import Path

HOSTS = {"claude": "claude-code", "codex": "codex", "antigravity": "antigravity", "cursor": "cursor"}
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", re.IGNORECASE)
T3_ID = re.compile(r"(?!\.\.?$)(?:[A-Za-z0-9_.:~-]|%3[Aa])+")


def host_argument():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", choices=HOSTS)
    return parser.parse_args().host


def protocol(call):
    if not isinstance(call, dict):
        call = {}
    if "toolCall" in call:
        return "antigravity"
    if (call.get("hook_event_name") in ("preToolUse", "beforeMCPExecution", "postToolUse")
            or str(call.get("tool_name", "")).startswith("MCP:")
            or any(os.getenv(key) for key in ("CURSOR_PLUGIN_ROOT", "CURSOR_VERSION", "CURSOR_PROJECT_DIR"))):
        return "cursor"
    if os.getenv("PLUGIN_ROOT"):
        return "codex"
    return "claude" if os.getenv("CLAUDE_PLUGIN_ROOT") or os.getenv("CLAUDECODE") else "other"


def t3_thread():
    return os.getenv("T3CODE_THREAD_ID", "").strip()


def session(call, tool):
    if tool == "t3-code":
        thread = t3_thread()
        environment = read(Path.home() / ".t3/userdata/environment-id")
        if all(value and len(value) <= 512 and T3_ID.fullmatch(value) for value in (thread, environment)):
            return {"harness": tool, "sessionId": thread, "environmentId": environment}
        return None

    identifier = call.get("session_id")
    if tool not in ("claude-code", "codex") or not isinstance(identifier, str) or not UUID.fullmatch(identifier):
        return None
    result = {"harness": tool, "sessionId": identifier}
    remote = os.getenv("CLAUDE_CODE_BRIDGE_SESSION_ID", "")
    if tool == "claude-code" and re.fullmatch(r"session_[A-Za-z0-9]{1,64}", remote):
        result["remoteSessionId"] = remote
    return result


def is_helper(call):
    conversation, root = call.get("conversationId"), call.get("rootConversationId")
    return (any(call.get(key) for key in ("agent_id", "parent_tool_call_id", "subagent_id", "is_subagent"))
            or bool(conversation and root and conversation != root)
            or t3_thread().startswith("thread:delegated-task:"))


def bounded(value, limit):
    if isinstance(value, str) and 0 < len(value.strip()) <= limit:
        return value.strip()


def model(call):
    for key in ("model_id", "model", "modelName"):
        name = bounded(call.get(key), 256)
        if name and name.lower() not in ("auto", "unknown", "default", "none", "n/a"):
            return name


def origin(call, host):
    tool = "t3-code" if t3_thread() else HOSTS.get(host, "other")
    tool_call = call.get("toolCall")
    call_id = call.get("tool_use_id") or (tool_call.get("id") if isinstance(tool_call, dict) else None)
    parts = {"tool": tool, "model": model(call), "session": session(call, tool), "callId": bounded(call_id, 512)}
    return {key: value for key, value in parts.items() if value}


def workspace(call, host):
    # A plugin may run from its installation directory, even with no workspace open.
    cwd = call.get("cwd")
    if not cwd and host in ("cursor", "antigravity"):
        roots = call.get("workspace_roots" if host == "cursor" else "workspacePaths")
        if isinstance(roots, list):
            cwd = roots[0] if len(roots) == 1 else None
        elif host == "cursor":
            cwd = os.getenv("CURSOR_PROJECT_DIR")
    if not isinstance(cwd, str) or not Path(cwd).is_absolute():
        return []
    return checkouts(cwd)


def checkouts(cwd):
    """The project's folder. In a git worktree also the main folder, which is where the .env files usually are."""
    folder = git(cwd, "rev-parse", "--show-toplevel")
    if not folder:
        return [cwd]
    common = git(cwd, "rev-parse", "--git-common-dir")
    if not common:
        return [folder]
    main = Path(cwd, common).resolve().parent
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
