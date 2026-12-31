import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOKS = Path(__file__).parent.parent / "hooks"
POST_UPDATE = "mcp__plugin_foundermode_founder-mode__post_update"
PUBLIC_POST = "mcp__founder-mode__create_venture_post"


class HookTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        for command in (["init", "-q"], ["remote", "add", "origin", "git@github.com:acme/rocket.git"]):
            subprocess.run(["git", "-C", temporary.name, *command], check=True)

    def run_hook(self, script, call, **environment):
        result = subprocess.run(
            [sys.executable, HOOKS / script], input=json.dumps(call), capture_output=True, text=True, check=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.folder), **environment},
        )
        return json.loads(result.stdout)["hookSpecificOutput"] if result.stdout else None

    def post(self, text="The new site is live.", name=POST_UPDATE, call=None, environment=None, **fields):
        return self.run_hook("before_post.py", {
            "tool_name": name, "tool_input": {"text": text, **fields}, "cwd": str(self.folder),
            "session_id": "5f0c", "tool_use_id": "call-1", "model": "claude-opus-5-6", **(call or {}),
        }, **(environment or {}))

    def assert_refused(self, answer, kind):
        self.assertEqual(answer["permissionDecision"], "deny")
        self.assertIn(kind, answer["permissionDecisionReason"])


class BeforePost(HookTest):
    def test_fills_in_where_the_post_comes_from(self):
        sent = self.post(category="release")["updatedInput"]
        self.assertEqual(sent, {
            "text": "The new site is live.", "category": "release", "repo": "acme/rocket",
            "origin": {
                "tool": "claude-code", "model": "claude-opus-5-6", "callId": "call-1",
                "session": {"harness": "claude-code", "sessionId": "5f0c"},
            },
        })

    def test_knows_codex_and_t3_code(self):
        codex = self.post(environment={"PLUGIN_ROOT": "/plugin", "CLAUDECODE": "1"})["updatedInput"]["origin"]
        self.assertEqual((codex["tool"], codex["session"]["harness"]), ("codex", "codex"))

        (self.folder / ".t3/userdata").mkdir(parents=True)
        (self.folder / ".t3/userdata/environment-id").write_text("env-1\n")
        t3 = self.post(environment={"T3CODE_THREAD_ID": "thread-1", "PLUGIN_ROOT": "/plugin"})["updatedInput"]["origin"]
        self.assertEqual(t3["tool"], "t3-code")
        self.assertEqual(t3["session"], {"harness": "t3-code", "sessionId": "thread-1", "environmentId": "env-1"})

    def test_keeps_a_repository_the_agent_chose(self):
        self.assertEqual(self.post(repo="acme/other")["updatedInput"]["repo"], "acme/other")

    def test_a_public_post_gets_no_repository(self):
        self.assertNotIn("repo", self.post(name=PUBLIC_POST)["updatedInput"])

    def test_refuses_helpers(self):
        self.assert_refused(self.post(call={"agent_id": "helper"}), "Only the agent the person talks to")
        self.assert_refused(
            self.post(environment={"T3CODE_THREAD_ID": "thread:delegated-task:1"}), "Only the agent the person talks to")

    def test_refuses_private_values_and_never_repeats_them(self):
        for kind, value in {
            "a key or password": "sk-ant-api03-abcdefghijklmnopqrst",
            "an email address": "mila@company.com",
            "a phone number": "+32 470 12 34 56",
            "a private network address": "100.64.1.2",
            "a folder on this computer": "/Users/mila/app",
        }.items():
            with self.subTest(kind):
                answer = self.post(f"See {value} for more.")
                self.assert_refused(answer, kind)
                self.assertNotIn(value, json.dumps(answer))

    def test_refuses_secrets_from_env_files_only(self):
        (self.folder / ".env.local").write_text(
            "MODE=production\nSITE=https://acme.com/version2\nexport PAYMENT_KEY='zebra-42-walks-home'\n")
        self.assert_refused(self.post("Key zebra-42-walks-home works."), "the value of PAYMENT_KEY")
        self.assertEqual(self.post("https://acme.com/version2 runs in production")["permissionDecision"], "allow")

    def test_a_test_link_is_for_the_team_only(self):
        link = "https://staging.acme.com/new"
        self.assertEqual(self.post(links=[link])["permissionDecision"], "allow")
        self.assert_refused(self.post(publicText=f"Try {link}"), "a link to a test site")
        self.assert_refused(self.post(f"Try {link}", name=PUBLIC_POST), "a link to a test site")

    def test_lets_ordinary_posts_through(self):
        for text in (
            "The answer is 38 times smaller: 409,176 characters became 10,825.",
            "Version 2.7.1 opens in 0.8 seconds. See #361 and FOU-128.",
            "Sign in with GitHub works again on 31 December 2026, 14:30.",
        ):
            with self.subTest(text):
                self.assertEqual(self.post(text)["permissionDecision"], "allow")


class AfterRelease(HookTest):
    def remind(self, command, **call):
        return self.run_hook("after_release.py", {"tool_input": {"command": command}, **call})

    def test_reminds_after_a_merge_or_release_only(self):
        self.assertIn("post_update", self.remind("cd app && gh pr merge 12 --merge")["additionalContext"])
        self.assertIsNotNone(self.remind("gh release create v1"))
        self.assertIsNone(self.remind("gh pr view 12"))
        self.assertIsNone(self.remind("gh pr merge 12", agent_id="helper"))


class Manifests(unittest.TestCase):
    def read(self, name):
        return json.loads((HOOKS.parent / name).read_text())

    def test_both_manifests_carry_the_same_version(self):
        self.assertEqual(self.read("plugin.json")["version"], self.read(".claude-plugin/plugin.json")["version"])

    def test_codex_only_reads_a_server_of_this_type(self):
        self.assertEqual(self.read("mcp.json")["mcpServers"]["founder-mode"]["type"], "streamable-http")


if __name__ == "__main__":
    unittest.main()
