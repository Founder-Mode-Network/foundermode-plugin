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
        self.home = Path(temporary.name)
        self.folder = self.home / "code/rocket"
        self.folder.mkdir(parents=True)
        for command in (["init", "-q"], ["remote", "add", "origin", "git@github.com:acme/rocket.git"]):
            subprocess.run(["git", "-C", str(self.folder), *command], check=True)

    def run_hook(self, script, call, **environment):
        result = subprocess.run(
            [sys.executable, "-E", HOOKS / script], input=json.dumps(call), capture_output=True, text=True, check=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home), **environment},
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

        (self.home / ".t3/userdata").mkdir(parents=True)
        (self.home / ".t3/userdata/environment-id").write_text("env-1\n")
        t3 = self.post(environment={"T3CODE_THREAD_ID": "thread-1", "PLUGIN_ROOT": "/plugin"})["updatedInput"]["origin"]
        self.assertEqual(t3["tool"], "t3-code")
        self.assertEqual(t3["session"], {"harness": "t3-code", "sessionId": "thread-1", "environmentId": "env-1"})

    def test_keeps_a_repository_the_agent_chose(self):
        self.assertEqual(self.post(repo="acme/other")["updatedInput"]["repo"], "acme/other")

    def test_a_chosen_startup_gets_no_repository_of_this_folder(self):
        self.assertNotIn("repo", self.post(startup="patchbay")["updatedInput"])

    def test_works_without_git_and_with_a_strict_python(self):
        sent = self.post(environment={"PATH": "/nowhere", "PYTHONSAFEPATH": "1"})
        self.assertEqual(sent["permissionDecision"], "allow")

    def test_looks_no_deeper_than_the_home_folder_itself(self):
        (self.home / ".env").write_text("API_TOKEN=zebra-walks-home\n")
        (self.folder / ".env").write_text("API_TOKEN=quiet-river-east\n")
        self.assert_refused(self.post("zebra-walks-home", call={"cwd": str(self.home)}), "the value of API_TOKEN")
        self.assertEqual(self.post("quiet-river-east", call={"cwd": str(self.home)})["permissionDecision"], "allow")

    def test_a_pipe_named_env_does_not_hang(self):
        os.mkfifo(self.folder / ".env.pipe")
        self.assertEqual(self.post()["permissionDecision"], "allow")

    def test_a_public_post_gets_no_repository(self):
        self.assertNotIn("repo", self.post(name=PUBLIC_POST)["updatedInput"])

    def test_refuses_helpers(self):
        self.assert_refused(self.post(call={"agent_id": "helper"}), "Only the agent the person talks to")
        self.assert_refused(
            self.post(environment={"T3CODE_THREAD_ID": "thread:delegated-task:1"}), "Only the agent the person talks to")

    def test_refuses_private_values_and_never_repeats_them(self):
        for value, kind in (
            ("sk-ant-api03-abcdefghijklmnopqrst", "a key or password"),
            ("redis://:zebra42@cache:6379/0", "a key or password"),
            ("https://hooks.slack.com/services/T0/B0/x", "a key or password"),
            ("https://api.acme.com/v1?api_key=abc123def", "a key or password"),
            ("Authorization: Bearer abcdef123456789", "a key or password"),
            ("Authorization: Basic bWlsYTpzZWNyZXQ=", "a key or password"),
            ("-----BEGIN PGP PRIVATE KEY BLOCK-----", "a key or password"),
            ("mila@company.com", "an email address"),
            ("+32 470 12 34 56", "a phone number"),
            ("+32 (0)470 12 34 56", "a phone number"),
            ("+32470123456", "a phone number"),
            ("100.64.1.2", "a private network address"),
            ("http://LOCALHOST:3000", "a private network address"),
            ("http://localhost", "a private network address"),
            ("http://studio.local", "a private network address"),
            ("/Users/mila/app", "a folder on this computer"),
            ("C:\\Users\\mila", "a folder on this computer"),
        ):
            with self.subTest(value):
                answer = self.post(f"See {value} for more.")
                self.assert_refused(answer, kind)
                self.assertNotIn(value, json.dumps(answer, ensure_ascii=False))

    def test_refuses_secrets_from_env_files(self):
        (self.folder / "apps/api").mkdir(parents=True)
        (self.folder / "apps/api/.env.local").write_text(
            "MODEL_NAME=claude-opus-5-6\nexport PAYMENT_KEY='zebra-walks-home'\nDB_PASSWORD=quiet-river # production\n"
            "SESSION_TOKEN=slow-comet   \nAUTH_BASE_URL=https://acme.com\nAUTH_COOKIE_PREFIX=rocketeer\n"
            "SLACK_WEBHOOK_URL=https://chat.acme.com/in/zebra\n"
            'SIGNING_SECRET="first long line\nsecond long line"\nNUXT_PUBLIC_KEY=shown-to-everyone\n')
        for value, name in (
            ("zebra-walks-home", "PAYMENT_KEY"), ("quiet-river", "DB_PASSWORD"),
            ("slow-comet", "SESSION_TOKEN"), ("https://chat.acme.com/in/zebra", "SLACK_WEBHOOK_URL"), ("second long line", "SIGNING_SECRET")):
            with self.subTest(name):
                self.assert_refused(self.post(f"It is {value} now."), f"the value of {name}")
        self.assertEqual(self.post(
            "claude-opus-5-6 is shown-to-everyone, by rocketeer on https://acme.com/launch")["permissionDecision"], "allow")

    def test_a_worktree_knows_the_secrets_of_the_main_folder(self):
        git = ["git", "-C", str(self.folder), "-c", "user.name=t", "-c", "user.email=t"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        subprocess.run([*git, "worktree", "add", "-q", self.folder / "tree"], check=True, capture_output=True)
        (self.folder / ".env").write_text("API_TOKEN=zebra-walks-home\n")
        self.assert_refused(
            self.post("zebra-walks-home", call={"cwd": str(self.folder / "tree")}), "the value of API_TOKEN")

    def test_refuses_when_the_check_itself_fails(self):
        self.assert_refused(self.post(call={"tool_input": None}), "the check for private values failed")

    def test_works_outside_a_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertNotIn("repo", self.post(call={"cwd": folder})["updatedInput"])

    def test_reads_every_way_to_write_a_github_remote(self):
        for remote in (
            "https://github.com/acme/app", "ssh://git@github.com:22/acme/app.git", "git@github.com-work:acme/app.git"):
            with self.subTest(remote):
                subprocess.run(["git", "-C", str(self.folder), "remote", "set-url", "origin", remote], check=True)
                self.assertEqual(self.post()["updatedInput"]["repo"], "acme/app")

    def test_a_test_link_is_for_the_team_only(self):
        link = "https://staging.acme.com/new"
        self.assertEqual(self.post(links=[link])["permissionDecision"], "allow")
        self.assert_refused(self.post(publicText=f"Try {link}"), "a link to a test site")
        self.assert_refused(self.post(f"Try {link}", name=PUBLIC_POST), "a link to a test site")

    def test_lets_ordinary_posts_through(self):
        for text in (
            "The answer is 38 times smaller: 409,176 characters became 10,825.",
            "Agents now use Bearer authentication, with authorization checks on every call.",
            "Version 2.7.1 opens in 0.8 seconds. See #361 and FOU-128.",
            "Sign in with GitHub works again on 31 December 2026, 14:30.",
            "The page https://foundermode.network/home/feed and the route /home/settings load again.",
            "Docs: https://docs.acme.com:8443/@acme/sdk, for react@19.0.rc and git@github.com:acme/app.",
            "We went from +1 000 000 to +120 (2026-12) in storage.local and .env.local.",
            "The sk-slovak-translation-bundle is on https://dev.to/acme/launch.",
            f"https://{'a-' * 40}z.com/x",
        ):
            with self.subTest(text):
                self.assertEqual(self.post(text)["permissionDecision"], "allow")


class Registration(unittest.TestCase):
    def test_runs_before_every_kind_of_post_and_blocks_on_failure(self):
        [entry] = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PreToolUse"]
        for name in (POST_UPDATE, PUBLIC_POST, "mcp__claude_ai_Founder_Mode__post_discussion_message"):
            self.assertRegex(name, f"^(?:{entry['matcher']})$")
        self.assertNotRegex("mcp__other__post_update", entry["matcher"])
        self.assertEqual(entry["hooks"][0]["onFailure"], "block")


class AfterRelease(HookTest):
    def remind(self, command, **call):
        return self.run_hook("after_release.py", {"tool_input": {"command": command}, **call})

    def test_reminds_after_a_merge_or_release_only(self):
        self.assertIn("post_update", self.remind("cd app && gh pr merge 12 --merge")["additionalContext"])
        self.assertIsNotNone(self.remind("gh release create v1"))
        self.assertIsNone(self.remind("gh pr view 12"))
        self.assertIsNone(self.run_hook("after_release.py", {"tool_input": None}))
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
