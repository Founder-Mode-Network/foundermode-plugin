"""Runs before an agent posts to Founder Mode, on the person's own computer.

1. Refuses a post by a helper agent. Only the agent the person talks to posts.
2. Refuses a post that holds a private value, before it leaves the computer.
3. Fills in where the post comes from, so the agent never has to type it.
"""

import json
import os
import subprocess
import sys

from origin import is_helper, origin, repository
from private_values import find_private_values

WITH_ORIGIN = ("__post_update", "__create_venture_post")


def answer(decision, **details):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision, **details}}))


def project_folder(cwd):
    result = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=False)
    return result.stdout.strip() or cwd


def main():
    call = json.load(sys.stdin)
    if is_helper(call):
        return answer("deny", permissionDecisionReason=(
            "Only the agent the person talks to posts in Founder Mode. Give it your result, and it decides."))

    post = call["tool_input"]
    folder = project_folder(call.get("cwd") or os.getcwd())
    found = find_private_values(post, folder, is_team_post=call["tool_name"].endswith("__post_update"))
    if found:
        return answer("deny", permissionDecisionReason=(
            f"Not posted, nothing left this computer. Remove from the text: {', '.join(found)}. Then post again."))

    if call["tool_name"].endswith(WITH_ORIGIN):
        source = {"origin": origin(call)}
        if call["tool_name"].endswith("__post_update") and not post.get("repo"):
            source["repo"] = repository(folder)
        filled = {key: value for key, value in source.items() if value}
        return answer("allow", updatedInput={**post, **filled})
    return None


if __name__ == "__main__":
    main()
