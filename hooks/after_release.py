"""Remind the main agent after successful merges and releases."""

import json
import re
import sys

from origin import host_argument, is_helper, protocol

RELEASE = re.compile(r"^\s*(?:cd\s+[^;&|\n]+&&\s*)?gh\s+(?:pr\s+merge|release\s+create)\b")
SKIP = re.compile(r"(?:^|\s)--(?:auto|disable-auto|help|draft)(?:\s|=|$)")
MERGE = re.compile(r"(?:mcp__?.+?__?)?pull_request_merge")
T3_CALL = re.compile(r"mcp__?t3[-_]code__?tool_call")
REMINDER = (
    "Founder Mode: once this is confirmed to work, tell the team with `post_update`. "
    "Use `release` if people can use it now, otherwise add a line to today's `progress`. "
    "Skip it if you already posted this."
)


def results(value):
    """Cursor serializes shell results and MCP content blocks as JSON strings."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return
    if isinstance(value, dict):
        yield value
        for key in ("structuredContent", "content", "text", "result"):
            if key in value:
                yield from results(value[key])
    elif isinstance(value, list):
        for item in value:
            yield from results(item)


def failed(result):
    for key in ("exitCode", "exit_code"):
        code = result.get(key, 0)
        if isinstance(code, bool) or code not in (0, "0"):
            return True
    return (any(result.get(key) for key in ("error", "isError", "is_error", "rejected", "permissionDenied",
                                             "interrupted", "queued", "autoMergeEnabled"))
            or result.get("success") is False
            or str(result.get("status")).lower() in ("error", "failed", "queued", "pending", "cancelled", "canceled"))


def should_remind(call, host):
    if not isinstance(call, dict) or is_helper(call) or failed(call):
        return False
    args = call.get("tool_input")
    if not isinstance(args, dict):
        return False
    cursor = host == "cursor"
    response = call.get("tool_output" if cursor else "tool_response")
    records = list(results(response))
    if any(failed(record) for record in records):
        return False

    name = str(call.get("tool_name") or "").removeprefix("MCP:").strip()
    wrapped = T3_CALL.fullmatch(name) or call.get("tool_name") == "MCP:tool_call"
    if wrapped or MERGE.fullmatch(name):
        if wrapped:
            if args.get("name") != "pull_request_merge":
                return False
            args = args.get("arguments", {})
        if not isinstance(args, dict) or args.get("auto"):
            return False
        for record in records:
            if record.get("merged") is False or ("state" in record and str(record["state"]).lower() != "merged"):
                return False
        return not cursor or any(record.get("merged") is True or str(record.get("state")).lower() == "merged"
                                 for record in records)

    if name not in ("", "Bash", "Shell", "exec_command", "shell_command", "shell"):
        return False
    command = str(args.get("command") or args.get("cmd") or "")
    if not RELEASE.match(command) or SKIP.search(command):
        return False
    if isinstance(response, str) and re.search(r"(?:exited with code|exit code:)\s*-?[1-9]", response, re.IGNORECASE):
        return False
    return not cursor or any("exitCode" in item or "exit_code" in item or item.get("success") is True
                             for item in records)


if __name__ == "__main__":
    host = host_argument()
    try:
        payload = json.load(sys.stdin)
        host = host or protocol(payload)
        if host != "antigravity" and should_remind(payload, host):
            if host == "cursor":
                print(json.dumps({"additional_context": REMINDER}))
            else:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": REMINDER}}))
    except (ValueError, TypeError, RecursionError):
        pass  # An unreadable result cannot confirm a release.
