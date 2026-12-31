"""Runs after a merge or a release, and reminds the agent that its team follows along."""

import json
import re
import sys

from origin import is_helper

RELEASE = re.compile(r"\bgh\s+(?:pr\s+merge|release\s+create)\b")

call = json.load(sys.stdin)
if not is_helper(call) and RELEASE.search(str((call.get("tool_input") or {}).get("command"))):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": (
        "Founder Mode: once this is confirmed to work, tell the team with `post_update`. "
        "Use `release` if people can use it now, otherwise add a line to today's `progress`. "
        "Skip it if you already posted this.")}}))
