"""Runs before an agent posts to Founder Mode, on the person's own computer.

1. Refuses a post by a helper agent. Only the agent the person talks to posts.
2. Refuses a post that holds a private value, before it leaves the computer.
3. Fills in where the post comes from, so the agent never has to type it.
"""

import json
import os
import sys

from origin import checkouts, is_helper, origin, repository
from private_values import find_private_values

WITH_ORIGIN = ("__post_update", "__create_venture_post")


def decide(call):
    if is_helper(call):
        return deny("Only the agent the person talks to posts in Founder Mode. Give it your result, and it decides.")

    post = call["tool_input"]
    is_team_post = call["tool_name"].endswith("__post_update")
    folders = checkouts(call.get("cwd") or os.getcwd())
    found = find_private_values(post, folders, is_team_post)
    if found:
        return deny(f"Not posted, nothing left this computer. Remove from the text: {', '.join(found)}. Then post again.")

    if not call["tool_name"].endswith(WITH_ORIGIN):
        return None
    filled = {**post, "origin": origin(call)}
    if is_team_post and not post.get("repo") and not post.get("startup"):
        repo = repository(folders[0])
        filled = {**filled, "repo": repo} if repo else filled
    return {"permissionDecision": "allow", "updatedInput": filled}


def deny(reason):
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


if __name__ == "__main__":
    try:
        decision = decide(json.load(sys.stdin))
    except Exception as error:  # Codex lets the post through when a hook crashes, so a crash has to be a refusal.
        decision = deny(f"Not posted: the check for private values failed ({type(error).__name__}). Tell the person.")
    if decision:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}))
