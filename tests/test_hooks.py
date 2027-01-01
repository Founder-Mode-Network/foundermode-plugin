import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
HOOKS = ROOT / "hooks"
POST_UPDATE = "mcp__plugin_foundermode_founder-mode__post_update"
PUBLIC_POST = "mcp__founder-mode__create_venture_post"
AGENT_PLUGIN_KEYS = {
    "$schema", "name", "version", "description", "author",
    "homepage", "repository", "license", "keywords", "extensions",
}


class HookTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.folder = self.home / "code/rocket"
        self.folder.mkdir(parents=True)
        for command in (["init", "-q"], ["remote", "add", "origin", "git@github.com:acme/rocket.git"]):
            subprocess.run(["git", "-C", str(self.folder), *command], check=True)

    def run_hook_raw(self, script, call, **environment):
        result = subprocess.run(
            [sys.executable, "-E", HOOKS / script], input=json.dumps(call), capture_output=True, text=True, check=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home), **environment},
        )
        return json.loads(result.stdout) if result.stdout else None

    def run_hook(self, script, call, **environment):
        raw = self.run_hook_raw(script, call, **environment)
        return raw["hookSpecificOutput"] if raw else None

    def post(self, text="The new site is live.", name=POST_UPDATE, call=None, environment=None, **fields):
        return self.run_hook("before_post.py", {
            "tool_name": name, "tool_input": {"text": text, **fields}, "cwd": str(self.folder),
            "session_id": "5f0c", "tool_use_id": "call-1", "model": "claude-opus-5-6", **(call or {}),
        }, **(environment or {}))

    def antigravity_post(
        self, text="The new site is live.", tool_name="post_update", server_name="founder-mode",
        wrapped=True, call=None, environment=None, **fields,
    ):
        if wrapped:
            tool_call = {
                "id": "toolu_01",
                "name": "call_mcp_tool",
                "args": {"ServerName": server_name, "ToolName": tool_name, "Arguments": {"text": text, **fields}},
            }
        else:
            tool_call = {
                "id": "toolu_01",
                "name": f"mcp_{server_name}_{tool_name}",
                "args": {"text": text, **fields},
            }
        payload = {
            "toolCall": tool_call,
            "cwd": str(self.folder),
            "conversationId": "conv-1",
            "modelName": "gemini-4-neon",
            "hookEventName": "PreToolUse",
            **(call or {}),
        }
        return self.run_hook_raw("before_post.py", payload, **(environment or {}))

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

    def test_antigravity_lazy_and_eager_posts(self):
        wrapped = self.antigravity_post(category="release", environment={"PLUGIN_ROOT": "/plugin"})
        self.assertEqual(wrapped, {
            "decision": "allow",
            "overwrite": {
                "Arguments": {
                    "text": "The new site is live.",
                    "category": "release",
                    "repo": "acme/rocket",
                    "origin": {"tool": "antigravity", "model": "gemini-4-neon", "callId": "toolu_01"},
                }
            },
        })

        auto_model = self.antigravity_post(category="progress", call={"modelName": "auto"})
        self.assertNotIn("model", auto_model["overwrite"]["Arguments"]["origin"])

        eager = self.antigravity_post(category="release", wrapped=False, environment={"PLUGIN_ROOT": "/plugin"})
        self.assertEqual(eager["decision"], "allow")
        self.assertEqual(eager["overwrite"]["repo"], "acme/rocket")
        self.assertEqual(eager["overwrite"]["origin"]["tool"], "antigravity")

        (self.home / ".t3/userdata").mkdir(parents=True)
        (self.home / ".t3/userdata/environment-id").write_text("env-1\n")
        in_t3 = self.antigravity_post(
            category="release", environment={"T3CODE_THREAD_ID": "thread-9", "PLUGIN_ROOT": "/plugin"},
        )["overwrite"]["Arguments"]["origin"]
        self.assertEqual(in_t3["tool"], "t3-code")
        self.assertEqual(in_t3["session"], {"harness": "t3-code", "sessionId": "thread-9", "environmentId": "env-1"})

    def test_antigravity_ignores_non_post_tools_and_refuses_secrets_and_errors(self):
        self.assertEqual(self.antigravity_post(server_name="gmail", tool_name="send_email"), {})
        self.assertEqual(self.antigravity_post(tool_name="get_my_projects"), {})
        self.assertEqual(self.antigravity_post(tool_name="post_discussion_message"), {})

        secret = self.antigravity_post("See sk-ant-api03-abcdefghijklmnopqrst for more.")
        self.assertEqual(secret["decision"], "deny")
        self.assertIn("a key or password", secret["reason"])
        self.assertNotIn("sk-ant-api03", json.dumps(secret))

        helper = self.antigravity_post(environment={"T3CODE_THREAD_ID": "thread:delegated-task:1"})
        self.assertEqual(helper["decision"], "deny")
        self.assertIn("Only the agent the person talks to", helper["reason"])

        broken = self.run_hook_raw("before_post.py", {
            "toolCall": {
                "id": "toolu_01",
                "name": "call_mcp_tool",
                "args": {"ServerName": "founder-mode", "ToolName": "post_update", "Arguments": None},
            },
            "cwd": str(self.folder),
        })
        self.assertEqual(broken["decision"], "deny")
        self.assertIn("the check for private values failed", broken["reason"])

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
        config = json.loads((HOOKS / "agent-hooks.json").read_text())["hooks"]
        [pre] = config["PreToolUse"]
        for name in (POST_UPDATE, PUBLIC_POST, "mcp__claude_ai_Founder_Mode__post_discussion_message"):
            self.assertRegex(name, f"^(?:{pre['matcher']})$")
        self.assertNotRegex("mcp__other__post_update", pre["matcher"])
        self.assertEqual(pre["hooks"][0]["onFailure"], "block")

        [post] = config["PostToolUse"]
        for name in ("Bash", "exec_command", "shell_command", "shell", "mcp__t3-code__pull_request_merge", "mcp__t3-code__tool_call"):
            self.assertRegex(name, f"^(?:{post['matcher']})$")
        self.assertNotRegex("Read", post["matcher"])

    def test_antigravity_root_hooks_registration(self):
        config = json.loads((ROOT / "hooks.json").read_text())["founder-mode"]
        [pre] = config["PreToolUse"]
        for name in ("call_mcp_tool", "mcp_founder-mode_post_update", "mcp__founder-mode__create_venture_post"):
            self.assertRegex(name, f"^(?:{pre['matcher']})$")
        self.assertNotRegex("mcp_other_post_update", pre["matcher"])

    def test_hook_command_runs_with_claude_or_codex_plugin_root(self):
        [pre] = json.loads((HOOKS / "agent-hooks.json").read_text())["hooks"]["PreToolUse"]
        command = pre["hooks"][0]["command"]
        payload = json.dumps({
            "tool_name": POST_UPDATE,
            "tool_input": {"text": "The new site is live."},
            "cwd": str(ROOT),
        })
        for env_key in ("CLAUDE_PLUGIN_ROOT", "PLUGIN_ROOT"):
            with self.subTest(env_key):
                result = subprocess.run(
                    ["sh", "-c", command],
                    input=payload,
                    capture_output=True,
                    text=True,
                    check=True,
                    env={"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], env_key: str(ROOT)},
                )
                self.assertEqual(json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"], "allow")


class AfterRelease(HookTest):
    def remind(self, command, **call):
        return self.run_hook("after_release.py", {"tool_input": {"command": command}, **call})

    def test_reminds_after_a_merge_or_release_only(self):
        self.assertIn("post_update", self.remind("cd app && gh pr merge 12 --merge")["additionalContext"])
        self.assertIsNotNone(self.remind("gh release create v1"))
        self.assertIsNone(self.remind("gh pr merge 12 --auto"))
        self.assertIsNone(self.remind("gh pr view 12"))
        self.assertIsNone(self.run_hook("after_release.py", {"tool_input": None}))
        self.assertIsNone(self.remind("gh pr merge 12", agent_id="helper"))
        self.assertIsNone(self.remind("gh pr merge 12", error="exit status 1"))
        self.assertIsNone(self.remind("gh pr merge 12", tool_response={"exitCode": 1}))

    def test_reminds_after_codex_shell_and_t3_pull_request_merge(self):
        codex_shell = self.run_hook("after_release.py", {
            "tool_name": "exec_command",
            "tool_input": {"cmd": "gh pr merge 12 --squash"},
        })
        self.assertIn("post_update", codex_shell["additionalContext"])

        direct = self.run_hook("after_release.py", {
            "tool_name": "mcp__t3-code__pull_request_merge",
            "tool_input": {"number": 366, "expectedHeadSha": "abc123"},
        })
        self.assertIn("post_update", direct["additionalContext"])

        deferred = self.run_hook("after_release.py", {
            "tool_name": "mcp__t3-code__tool_call",
            "tool_input": {"name": "pull_request_merge", "arguments": {"number": 366, "expectedHeadSha": "abc123"}},
        })
        self.assertIn("post_update", deferred["additionalContext"])

        self.assertIsNone(self.run_hook("after_release.py", {
            "tool_name": "mcp__t3-code__pull_request_merge",
            "tool_input": {"number": 366, "expectedHeadSha": "abc123", "auto": True},
        }))
        self.assertIsNone(self.run_hook("after_release.py", {
            "tool_name": "mcp__t3-code__tool_call",
            "tool_input": {"name": "pull_request_merge", "arguments": {"number": 366, "auto": True}},
        }))
        self.assertIsNone(self.run_hook("after_release.py", {
            "tool_name": "mcp__t3-code__tool_call",
            "tool_input": {"name": "pull_request_read", "arguments": {"number": 366}},
        }))
        self.assertIsNone(self.run_hook("after_release.py", {
            "tool_name": "mcp__t3-code__pull_request_merge",
            "tool_input": {"number": 366, "expectedHeadSha": "abc123"},
            "tool_response": {"isError": True},
        }))


class Manifests(unittest.TestCase):
    def read(self, name):
        return json.loads((ROOT / name).read_text())

    def test_both_manifests_carry_the_same_version_and_valid_schema(self):
        agent_manifest = self.read("plugin.json")
        claude_manifest = self.read(".claude-plugin/plugin.json")
        self.assertEqual(agent_manifest["version"], claude_manifest["version"])
        self.assertTrue(set(agent_manifest).issubset(AGENT_PLUGIN_KEYS))
        self.assertTrue((ROOT / claude_manifest["hooks"]).is_file())
        self.assertTrue((ROOT / agent_manifest["extensions"]["com.openai"]["hooks"]).is_file())

    def test_mcp_configs_match_for_claude_codex_and_antigravity(self):
        mcp = self.read("mcp.json")["mcpServers"]["founder-mode"]
        agy_mcp = self.read("mcp_config.json")["mcpServers"]["founder-mode"]
        self.assertEqual(mcp["type"], "streamable-http")
        self.assertEqual(mcp["url"], agy_mcp["url"])

    def test_no_stale_v0_artifacts_or_shadowed_hooks(self):
        self.assertFalse((ROOT / "bin").exists())
        self.assertFalse((ROOT / "native").exists())
        self.assertFalse((HOOKS / "hooks.json").exists())
        for path in (ROOT / "README.md", ROOT / "skills/founder-mode/SKILL.md", HOOKS / "before_post.py", HOOKS / "after_release.py"):
            self.assertNotIn("post_agent_update", path.read_text())


if __name__ == "__main__":
    unittest.main()
