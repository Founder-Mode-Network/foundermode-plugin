"""Runs before an agent posts to Founder Mode, on the person's own computer.

1. Refuses a post by a helper agent. Only the agent the person talks to posts.
2. Refuses a post that holds a private value, before it leaves the computer.
3. Fills in where the post comes from, so the agent never has to type it.
"""

import json
import os
import re
import sys

from origin import checkouts, is_antigravity, is_helper, origin, repository
from private_values import find_private_values

POST_TOOLS = (
    "post_update",
    "create_venture_post",
    "post_discussion_message",
    "edit_discussion_message",
    "repost_post",
)
WITH_ORIGIN = ("post_update", "create_venture_post")
FOUNDER_MODE_SERVER = re.compile(r"founder[-_]?mode", re.IGNORECASE)
ACTION_SUFFIX = re.compile(rf"_+({'|'.join(POST_TOOLS)})$")


def extract(call):
    if is_antigravity(call):
        tool_call = call["toolCall"]
        if not isinstance(tool_call, dict):
            raise TypeError("toolCall must be an object")
        name = str(tool_call.get("name") or "")
        args = tool_call.get("args")
        if name == "call_mcp_tool":
            if not isinstance(args, dict):
                raise TypeError("call_mcp_tool args must be an object")
            server = str(args.get("ServerName") or "")
            action = str(args.get("ToolName") or "")
            if not FOUNDER_MODE_SERVER.search(server) or action not in POST_TOOLS:
                return None
            post = args.get("Arguments")
            if not isinstance(post, dict):
                raise TypeError("Arguments must be an object")
            return True, True, action, post
        match = ACTION_SUFFIX.search(name)
        if not match or not FOUNDER_MODE_SERVER.search(name):
            return None
        if not isinstance(args, dict):
            raise TypeError("args must be an object")
        return True, False, match.group(1), args

    name = str(call["tool_name"])
    post = call["tool_input"]
    if not isinstance(post, dict):
        raise TypeError("tool_input must be an object")
    match = ACTION_SUFFIX.search(name)
    action = match.group(1) if match else name.rsplit("__", 1)[-1]
    return False, False, action, post


def decide(call):
    extracted = extract(call)
    if extracted is None:
        return {} if is_antigravity(call) else None
    antigravity, wrapped, action, post = extracted

    if is_helper(call):
        return deny("Only the agent the person talks to posts in Founder Mode. Give it your result, and it decides.", antigravity)

    is_team_post = action == "post_update"
    folders = checkouts(call.get("cwd") or os.getcwd())
    found = find_private_values(post, folders, is_team_post)
    if found:
        return deny(f"Not posted, nothing left this computer. Remove from the text: {', '.join(found)}. Then post again.", antigravity)

    if action not in WITH_ORIGIN:
        return {} if antigravity else None

    filled = {**post, "origin": origin(call)}
    if is_team_post and not post.get("repo") and not post.get("startup"):
        repo = repository(folders[0])
        filled = {**filled, "repo": repo} if repo else filled

    if antigravity:
        return {"decision": "allow", "overwrite": {"Arguments": filled} if wrapped else filled}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": filled}}


def deny(reason, antigravity=False):
    if antigravity:
        return {"decision": "deny", "reason": reason}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}


if __name__ == "__main__":
    antigravity = False
    try:
        payload = json.load(sys.stdin)
        antigravity = is_antigravity(payload)
        output = decide(payload)
    except Exception as error:  # Codex and Antigravity let a post through if a hook crashes, so a crash has to be a refusal.
        output = deny(f"Not posted: the check for private values failed ({type(error).__name__}). Tell the person.", antigravity)
    if output is not None:
        print(json.dumps(output))
