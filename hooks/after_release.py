"""Runs after a merge or a release, and reminds the agent that its team follows along."""

import json
import re
import sys

from origin import is_helper

RELEASE = re.compile(r"\bgh\s+(?:pr\s+merge|release\s+create)\b")
AUTO_FLAG = re.compile(r"(?:^|\s)--auto(?:\s|$)")
REMINDER = (
    "Founder Mode: once this is confirmed to work, tell the team with `post_update`. "
    "Use `release` if people can use it now, otherwise add a line to today's `progress`. "
    "Skip it if you already posted this."
)


def failed(call):
    if call.get("error") or call.get("is_error"):
        return True
    response = call.get("tool_response")
    if isinstance(response, dict):
        if response.get("isError") or response.get("is_error") or response.get("error"):
            return True
        exit_code = response.get("exit_code") if "exit_code" in response else response.get("exitCode")
        if isinstance(exit_code, int) and exit_code != 0:
            return True
    return False


def should_remind(call):
    if not isinstance(call, dict) or is_helper(call) or failed(call):
        return False
    tool_input = call.get("tool_input")
    if not isinstance(tool_input, dict):
        return False

    tool_name = str(call.get("tool_name") or "")
    if tool_name.endswith("__pull_request_merge") or tool_name.endswith("_pull_request_merge"):
        return not bool(tool_input.get("auto"))
    if tool_name.endswith("__tool_call") or tool_name.endswith("_tool_call"):
        if tool_input.get("name") != "pull_request_merge":
            return False
        arguments = tool_input.get("arguments")
        return not (isinstance(arguments, dict) and arguments.get("auto"))

    command = str(tool_input.get("command") or tool_input.get("cmd") or "")
    return bool(RELEASE.search(command)) and not bool(AUTO_FLAG.search(command))


if __name__ == "__main__":
    if should_remind(json.load(sys.stdin)):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": REMINDER}}))
