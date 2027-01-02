"""Normalize each host's MCP call, check it locally, then answer in its wire format."""

import json
import re
import sys
from typing import NamedTuple
from urllib.parse import urlsplit

from origin import host_argument, is_helper, origin, protocol, repository, workspace
from private_values import find_private_values

POST_TOOLS = (
    "post_update",
    "create_venture_post",
    "post_discussion_message",
    "edit_discussion_message",
    "repost_post",
)
WITH_ORIGIN = ("post_update", "create_venture_post")
SERVER = re.compile(r"(?:plugin[-_:]foundermode[-_:]|claude_ai_)?founder[-_]?mode", re.IGNORECASE)
QUALIFIED = re.compile(rf"mcp__?(.+?)__?({'|'.join(POST_TOOLS)})")


class Post(NamedTuple):
    action: str
    arguments: dict
    rewrite: bool = True
    wrapped: bool = False


def is_founder_mode_url(value):
    if not isinstance(value, str):
        raise TypeError("Expected an MCP server URL")
    url = urlsplit(value)
    return (url.scheme.lower() == "https" and (url.hostname or "").lower() == "api.foundermode.network"
            and url.port in (None, 443) and url.path.rstrip("/") == "/mcp")


def cursor_post(call):
    name = call["tool_name"]
    pre = name.startswith("MCP:") and call.get("hook_event_name") != "beforeMCPExecution"
    action = name.removeprefix("MCP:").strip()
    qualified = QUALIFIED.fullmatch(action)
    if qualified:
        action = qualified[2]
    if action not in POST_TOOLS:
        return None

    # Cursor prefixes the server's own tool name with MCP:. Even a name
    # resembling mcp__founder-mode__post_update is not proof of its source.
    server = call.get("mcp_server_name")
    evidence = [is_founder_mode_url(call[key]) for key in ("mcp_server_url", "url") if call.get(key)]
    if server:
        evidence.append(bool(SERVER.fullmatch(server)))
    if qualified and not SERVER.fullmatch(qualified[1]):
        evidence.append(False)
    if evidence and not any(evidence):
        return None

    arguments = call["tool_input"]
    if not pre:
        arguments = json.loads(arguments)
    # Check ambiguous calls, but only edit when all available evidence agrees.
    return Post(action, arguments, rewrite=pre and bool(evidence) and all(evidence))


def extract(call, host):
    if host == "cursor":
        return cursor_post(call)
    if host == "antigravity":
        name = call["toolCall"]["name"]
        args = call["toolCall"]["args"]
        if name == "call_mcp_tool":
            if not SERVER.fullmatch(args["ServerName"]) or args["ToolName"] not in POST_TOOLS:
                return None
            return Post(args["ToolName"], args["Arguments"], wrapped=True)
    else:
        name = call["tool_name"]
        args = call["tool_input"]

    match = QUALIFIED.fullmatch(name)
    if match and SERVER.fullmatch(match[1]):
        return Post(match[2], args)


def deny(host, reason):
    if host == "antigravity":
        return {"decision": "deny", "reason": reason}
    if host == "cursor":
        return {"permission": "deny", "user_message": reason, "agent_message": reason}
    return {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason,
    }}


def allow(host, post=None, filled=None):
    if host == "cursor":
        return {"permission": "allow", **({"updated_input": filled} if filled else {})}
    if not filled:
        return {} if host == "antigravity" else None
    if host == "antigravity":
        return {"decision": "allow", "overwrite": {"Arguments": filled} if post.wrapped else filled}
    output = {"hookEventName": "PreToolUse", "updatedInput": filled}
    # Codex requires allow for edits. In Claude it would bypass the user's permission prompt.
    if host == "codex":
        output["permissionDecision"] = "allow"
    return {"hookSpecificOutput": output}


def decide(call, host):
    post = extract(call, host)
    if post is None:
        return allow(host)
    if not isinstance(post.arguments, dict):
        raise TypeError("Expected post arguments")
    if is_helper(call):
        return deny(host, "Only the agent the person talks to posts in Founder Mode. Give it your result, and it decides.")

    team = post.action == "post_update"
    folders = workspace(call, host)
    found = find_private_values(post.arguments, folders, team)
    if found:
        return deny(host, f"Not posted, nothing left this computer. Remove from the text: {', '.join(found)}. Then post again.")

    if not post.rewrite or post.action not in WITH_ORIGIN:
        return allow(host)
    filled = {**post.arguments, "origin": origin(call, host)}
    if team and folders and not filled.get("repo") and not filled.get("startup"):
        repo = repository(folders[0])
        if repo:
            filled["repo"] = repo
    return allow(host, post, filled)


if __name__ == "__main__":
    host = host_argument()
    try:
        payload = json.load(sys.stdin)
        host = host or protocol(payload)
        output = decide(payload, host)
    except Exception as error:  # noqa: BLE001
        # Never echo the failed input, which may contain the private value.
        reason = f"Not posted: the check for private values failed ({type(error).__name__}). Tell the person."
        output = deny(host or protocol({}), reason)
    if output is not None:
        print(json.dumps(output))
