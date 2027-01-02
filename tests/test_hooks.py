import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION = "cd196b00-5fb7-43ce-8e76-898665ef997a"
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

    def run_hook_raw(self, script, call, host=None, **environment):
        result = subprocess.run(
            [sys.executable, "-BE", HOOKS / script, *(["--host", host] if host else [])],
            input=json.dumps(call), capture_output=True, text=True, check=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.home), **environment},
        )
        return json.loads(result.stdout) if result.stdout else None

    def run_hook(self, script, call, **environment):
        raw = self.run_hook_raw(script, call, **environment)
        return raw["hookSpecificOutput"] if raw else None

    def post(self, text="The new site is live.", name=POST_UPDATE, call=None, environment=None, *, host=None, **fields):
        return self.run_hook("before_post.py", {
            "tool_name": name, "tool_input": {"text": text, **fields}, "cwd": str(self.folder),
            "session_id": SESSION, "tool_use_id": "call-1", "model": "claude-opus-5-6", **(call or {}),
        }, host=host, **{"CLAUDECODE": "1", **(environment or {})})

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
    def test_non_object_input_fails_closed_in_each_protocol(self):
        for payload in (None, []):
            for host in (None, "claude", "codex", "antigravity", "cursor"):
                with self.subTest(payload=payload, host=host):
                    result = self.run_hook_raw("before_post.py", payload, host=host)
                    if host == "antigravity":
                        self.assertEqual(result["decision"], "deny")
                    elif host == "cursor":
                        self.assertEqual(result["permission"], "deny")
                    else:
                        self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_fills_in_where_the_post_comes_from(self):
        sent = self.post(category="release")["updatedInput"]
        self.assertEqual(sent, {
            "text": "The new site is live.", "category": "release", "repo": "acme/rocket",
            "origin": {
                "tool": "claude-code", "model": "claude-opus-5-6", "callId": "call-1",
                "session": {"harness": "claude-code", "sessionId": SESSION},
            },
        })

    def test_knows_codex_and_t3_code(self):
        codex = self.post(environment={"PLUGIN_ROOT": "/plugin", "CLAUDECODE": "1"})["updatedInput"]["origin"]
        self.assertEqual((codex["tool"], codex["session"]["harness"]), ("codex", "codex"))

        (self.home / ".t3/userdata").mkdir(parents=True)
        (self.home / ".t3/userdata/environment-id").write_text("env-1\n")
        t3 = self.post(environment={"T3CODE_THREAD_ID": " thread-1 ", "PLUGIN_ROOT": "/plugin"})["updatedInput"]["origin"]
        self.assertEqual(t3["tool"], "t3-code")
        self.assertEqual(t3["session"], {"harness": "t3-code", "sessionId": "thread-1", "environmentId": "env-1"})
        blank = self.post(host="codex", environment={"T3CODE_THREAD_ID": "  "},
                          call={"toolCall": "bad", "tool_use_id": None})["updatedInput"]["origin"]
        self.assertEqual(blank["tool"], "codex")
        self.assertNotIn("callId", blank)

    def test_antigravity_workspace_paths_require_a_single_root_without_cwd(self):
        for paths in ([], [str(self.folder)], [str(self.folder), str(self.home)]):
            result = self.antigravity_post(call={"cwd": None, "workspacePaths": paths})
            self.assertEqual(result["overwrite"]["Arguments"].get("repo"), "acme/rocket" if len(paths) == 1 else None)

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
        self.assertIn("updatedInput", sent)

    def test_looks_no_deeper_than_the_home_folder_itself(self):
        (self.home / ".env").write_text("API_TOKEN=zebra-walks-home\n")
        (self.folder / ".env").write_text("API_TOKEN=quiet-river-east\n")
        self.assert_refused(self.post("zebra-walks-home", call={"cwd": str(self.home)}), "the value of API_TOKEN")
        self.assertIn("updatedInput", self.post("quiet-river-east", call={"cwd": str(self.home)}))

    def test_a_pipe_named_env_does_not_hang(self):
        os.mkfifo(self.folder / ".env.pipe")
        self.assertIn("updatedInput", self.post())

    def test_a_public_post_gets_no_repository(self):
        self.assertNotIn("repo", self.post(name=PUBLIC_POST)["updatedInput"])

    def test_refuses_helpers(self):
        self.assert_refused(self.post(call={"agent_id": "helper"}), "Only the agent the person talks to")
        self.assert_refused(
            self.post(environment={"T3CODE_THREAD_ID": " thread:delegated-task:1 "}), "Only the agent the person talks to")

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
        self.assertIn("updatedInput", self.post(
            "claude-opus-5-6 is shown-to-everyone, by rocketeer on https://acme.com/launch"))

    def test_a_worktree_knows_the_secrets_of_the_main_folder(self):
        git = ["git", "-C", str(self.folder), "-c", "user.name=t", "-c", "user.email=t"]
        subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        subprocess.run([*git, "worktree", "add", "-q", self.folder / "tree"], check=True, capture_output=True)
        (self.folder / ".env").write_text("API_TOKEN=zebra-walks-home\n")
        self.assert_refused(
            self.post("zebra-walks-home", call={"cwd": str(self.folder / "tree")}), "the value of API_TOKEN")
        nested = self.folder / "tree/apps/api"
        nested.mkdir(parents=True)
        self.assert_refused(self.post("zebra-walks-home", call={"cwd": str(nested)}), "the value of API_TOKEN")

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
        self.assertIn("updatedInput", self.post(links=[link]))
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
                self.assertIn("updatedInput", self.post(text))

    def test_invalid_or_unavailable_metadata_is_omitted(self):
        for host in ("claude", "codex"):
            for invalid in ("5f0c", "session_" + SESSION, SESSION.replace("-", ""), None, 17):
                with self.subTest(host=host, session=invalid):
                    sent = self.post(host=host, call={
                        "session_id": invalid, "model": " Unknown ", "tool_use_id": "x" * 513,
                    })["updatedInput"]
                    self.assertEqual(sent["origin"], {"tool": "codex" if host == "codex" else "claude-code"})
        for value in ("auto", "", None, 99, "a" * 257):
            self.assertNotIn("model", self.post(call={"model": value})["updatedInput"]["origin"])
        for remote in ("invalid", "session_abc12"):
            origin = self.post(environment={"CLAUDE_CODE_BRIDGE_SESSION_ID": remote})["updatedInput"]["origin"]
            self.assertEqual(origin["session"].get("remoteSessionId"), remote if remote.startswith("session_") else None)

    def test_unknown_host_has_no_session_and_no_installation_repo(self):
        sent = self.run_hook("before_post.py", {
            "tool_name": POST_UPDATE, "tool_input": {}, "session_id": SESSION,
        })["updatedInput"]
        self.assertEqual(sent, {"origin": {"tool": "other"}})

    def test_t3_keeps_provider_decisions_and_suppresses_bad_sessions(self):
        for host in ("claude", "codex"):
            answer = self.post(host=host, environment={"T3CODE_THREAD_ID": "thread-7"})
            self.assertEqual(answer.get("permissionDecision"), "allow" if host == "codex" else None)
            self.assertEqual(answer["updatedInput"]["origin"], {
                "tool": "t3-code", "model": "claude-opus-5-6", "callId": "call-1",
            })
        (self.home / ".t3/userdata").mkdir(parents=True)
        (self.home / ".t3/userdata/environment-id").write_text("env-1")
        for thread in ("../other", ".", "x" * 513):
            sent = self.post(environment={"T3CODE_THREAD_ID": thread})["updatedInput"]
            self.assertNotIn("session", sent["origin"])

    def test_server_identity_is_exact_in_each_adapter(self):
        for server in ("other", "not-founder-mode", "foundermode-backup"):
            self.assertIsNone(self.post(name=f"mcp__{server}__post_update"))
            for wrapped in (True, False):
                self.assertEqual(self.antigravity_post(server_name=server, wrapped=wrapped), {})
        self.assertIsNone(self.post(name="mcp__founder-mode__read_post"))
        self.assertIsNone(self.post(name="mcp__claude_ai_Founder_Mode__post_discussion_message"))

    def test_antigravity_children_cannot_post(self):
        for wrapped in (True, False):
            denied = self.antigravity_post(wrapped=wrapped, call={"rootConversationId": "conv-0"})
            self.assertEqual(denied["decision"], "deny")
            self.assertIn("Only the agent", denied["reason"])
            root = self.antigravity_post(wrapped=wrapped, call={"rootConversationId": "conv-1"})
            self.assertEqual(root["decision"], "allow")


class Cursor(HookTest):
    def before(self, **fields):
        return self.run_hook_raw("before_post.py", {
            "hook_event_name": "beforeMCPExecution", "tool_name": "post_update",
            "mcp_server_name": "plugin-foundermode-founder-mode", "tool_input": '{"text":"Ready"}',
            "workspace_roots": [str(self.folder)], **fields,
        }, host="cursor")

    def pre(self, **fields):
        return self.run_hook_raw("before_post.py", {
            "hook_event_name": "preToolUse", "tool_name": "MCP:post_update", "tool_input": {"text": "Ready"},
            "workspace_roots": [str(self.folder)], "conversation_id": "chat", "generation_id": "gen",
            "tool_use_id": "call-1", "model": "auto", "model_id": "gpt-6", **fields,
        }, host="cursor")

    def test_server_check_reads_json_and_never_rewrites(self):
        self.assertEqual(self.before(), {"permission": "allow"})
        (self.folder / ".env").write_text("API_TOKEN=quiet-river-east\n")
        secret = json.dumps({"links": [{"label": "quiet-river-east"}]})
        for payload in (secret, "broken", "[]", "null"):
            denied = self.before(tool_input=payload)
            self.assertEqual(denied["permission"], "deny")
            self.assertEqual(denied["user_message"], denied["agent_message"])
            self.assertNotIn("quiet-river-east", json.dumps(denied))
        self.assertEqual(self.before(tool_name="read_post", tool_input="broken"), {"permission": "allow"})

    def test_wrong_input_format_for_event_fails_closed(self):
        self.assertEqual(self.before(tool_input={"text": "Ready"})["permission"], "deny")
        self.assertEqual(self.pre(tool_input='{"text":"Ready"}')["permission"], "deny")

    def test_custom_server_names_cannot_bypass_endpoint_checks(self):
        for url in ("https://API.FOUNDERMODE.NETWORK/mcp", "https://api.foundermode.network:443/mcp/"):
            with self.subTest(url=url):
                self.assertEqual(self.before(mcp_server_name="custom", url=url, is_subagent=True)["permission"], "deny")
                result = self.pre(mcp_server_name="custom", mcp_server_url=url, tool_input={"text": "127.0.0.1"})
                self.assertEqual(result["permission"], "deny")
                qualified = self.pre(tool_name="MCP:mcp__custom__post_update", mcp_server_url=url, is_subagent=True)
                self.assertEqual(qualified["permission"], "deny")
                self.assertIn("updated_input", self.pre(mcp_server_url=url))
        for url in ("http://api.foundermode.network/mcp", "https://api.foundermode.network:444/mcp",
                    "https://api.foundermode.network/mcp-other", "https://api.foundermode.network.example/mcp"):
            self.assertEqual(self.pre(mcp_server_url=url, is_subagent=True), {"permission": "allow"})

    def test_unrelated_and_ambiguous_mcp_calls(self):
        for server in ("gmail", "my-founder-mode", "founder-mode-dev"):
            self.assertEqual(self.before(mcp_server_name=server, tool_input="broken"), {"permission": "allow"})
            self.assertEqual(self.pre(mcp_server_name=server, parent_tool_call_id="x"), {"permission": "allow"})
        for override in ({}, {"tool_name": "MCP:mcp__other__post_update"},
                         {"tool_name": "MCP:mcp__founder-mode__post_update"},
                         {"mcp_server_name": "gmail", "mcp_server_url": "https://api.foundermode.network/mcp"},
                         {"mcp_server_name": "founder-mode", "mcp_server_url": "https://example.org/mcp"},
                         {"tool_input": {"mcp_server_name": "founder-mode"}}):
            self.assertEqual(self.pre(**override), {"permission": "allow"})
        self.assertEqual(self.pre(tool_input={"text": "127.0.0.1"})["permission"], "deny")
        self.assertEqual(self.pre(tool_input=None)["permission"], "deny")

    def test_subagents_and_all_posting_tools_are_checked(self):
        for marker in ("parent_tool_call_id", "agent_id", "subagent_id", "is_subagent"):
            self.assertEqual(self.before(**{marker: "helper"})["permission"], "deny")
            self.assertEqual(self.pre(**{marker: "helper"})["permission"], "deny")
        for action in ("post_update", "create_venture_post", "post_discussion_message", "edit_discussion_message", "repost_post"):
            secret = {"text": "127.0.0.1"}
            self.assertEqual(self.before(tool_name=action, tool_input=json.dumps(secret))["permission"], "deny")
            self.assertEqual(self.pre(tool_name="MCP:" + action, tool_input=secret)["permission"], "deny")
            if action not in ("post_update", "create_venture_post"):
                self.assertEqual(self.pre(tool_name="MCP:" + action, mcp_server_name="founder-mode"), {"permission": "allow"})

    def test_verified_rewrite_and_public_boundary(self):
        for proof in ({"mcp_server_name": "founder-mode"}, {"mcp_server_url": "https://api.foundermode.network/mcp"},
                      {"tool_name": "MCP:mcp__founder-mode__post_update", "mcp_server_name": "founder-mode"}):
            self.assertEqual(self.pre(**proof), {"permission": "allow", "updated_input": {
                "text": "Ready", "repo": "acme/rocket", "origin": {"tool": "cursor", "callId": "call-1", "model": "gpt-6"},
            }})
        public = {"tool_name": "MCP:create_venture_post", "mcp_server_name": "founder-mode"}
        self.assertNotIn("repo", self.pre(**public)["updated_input"])
        staging = {"text": "https://staging.acme.com/new"}
        self.assertEqual(self.pre(**public, tool_input=staging)["permission"], "deny")
        self.assertEqual(self.pre(tool_input=staging)["permission"], "allow")
        for args in ({"startup": "acme"}, {"repo": "a/b"}):
            sent = self.pre(mcp_server_name="founder-mode", tool_input=args)["updated_input"]
            self.assertEqual(sent.get("repo"), args.get("repo"))

    def test_missing_and_ambiguous_workspace(self):
        for roots in ([], [str(self.folder), str(self.home)]):
            sent = self.pre(mcp_server_name="founder-mode", workspace_roots=roots)["updated_input"]
            self.assertNotIn("repo", sent)
        self.assertEqual(self.pre(cwd=str(self.folder), workspace_roots=[], mcp_server_name="founder-mode")
                         ["updated_input"]["repo"], "acme/rocket")

    def test_environment_detection_and_t3_precedence(self):
        call = {"tool_name": "post_update", "mcp_server_name": "founder-mode", "tool_input": "{}"}
        for key in ("CURSOR_VERSION", "CURSOR_PLUGIN_ROOT", "CURSOR_PROJECT_DIR"):
            self.assertEqual(self.run_hook_raw("before_post.py", call, **{key: "x", "PLUGIN_ROOT": "x"}),
                             {"permission": "allow"})
        call.update(tool_name="MCP:post_update", tool_input={}, model="provider-model")
        answer = self.run_hook_raw("before_post.py", call, T3CODE_THREAD_ID="thread-2",
                                   CURSOR_PROJECT_DIR=str(self.folder), host="cursor")
        self.assertEqual(answer["updated_input"]["origin"], {"tool": "t3-code", "model": "provider-model"})
        self.assertEqual(answer["updated_input"]["repo"], "acme/rocket")
        answer = self.run_hook_raw("before_post.py", dict(call, workspace_roots=[]),
                                   CURSOR_PROJECT_DIR=str(self.folder), host="cursor")
        self.assertNotIn("repo", answer["updated_input"])

    def test_shell_requires_confirmed_success(self):
        def remind(command="gh pr merge 37 --squash", output='{"exitCode":0,"output":""}', **extra):
            return self.run_hook_raw("after_release.py", {
                "tool_name": "Shell", "tool_input": {"command": command}, "tool_output": output, **extra,
            }, host="cursor", T3CODE_THREAD_ID="thread-2")

        self.assertIn("post_update", remind()["additional_context"])
        self.assertIn("post_update", remind("gh release create v1", {"exit_code": 0})["additional_context"])
        for output in (None, "unconfirmed", "{}", '{"exitCode":1}', {"error": "failed", "exitCode": 0},
                       {"exitCode": False}, {"exit_code": False}, {"exitCode": 0, "status": "FAILED"}):
            self.assertIsNone(remind(output=output))
        for command in ("gh pr merge 37 --auto", "gh pr view 37", "echo gh release create v1", "gh release create --help"):
            self.assertIsNone(remind(command))
        self.assertIsNone(remind(parent_tool_call_id="child"))

    def test_mcp_merge_reads_serialized_content_and_suppresses_queued_results(self):
        def remind(result, auto=False, error=False):
            return self.run_hook_raw("after_release.py", {
                "tool_name": "MCP:pull_request_merge", "tool_input": {"auto": auto},
                "tool_output": json.dumps({"isError": error, "content": [{"type": "text", "text": json.dumps(result)}]}),
            }, host="cursor")

        self.assertIn("post_update", remind({"state": "merged"})["additional_context"])
        self.assertIsNone(remind({"merged": True}, auto=True))
        self.assertIsNone(remind({"merged": True}, error=True))
        for result in ({"state": "open"}, {"state": None}, {"queued": True}, {}, {"error": "failed"}):
            self.assertIsNone(remind(result))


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
        self.assertRegex("mcp__t3_code__tool_call", post["matcher"])
        self.assertNotRegex("Read", post["matcher"])

    def test_antigravity_root_hooks_registration(self):
        config = json.loads((ROOT / "hooks.json").read_text())["founder-mode"]
        [pre] = config["PreToolUse"]
        for name in ("call_mcp_tool", "mcp_founder-mode_post_update", "mcp__founder-mode__create_venture_post"):
            self.assertRegex(name, f"^(?:{pre['matcher']})$")
        self.assertNotRegex("mcp_other_post_update", pre["matcher"])

    def test_cursor_registration(self):
        config = json.loads((HOOKS / "cursor-hooks.json").read_text())
        self.assertEqual(config["version"], 1)
        hooks = config["hooks"]
        for event in ("beforeMCPExecution", "preToolUse"):
            self.assertTrue(hooks[event][0]["failClosed"])
        self.assertNotIn("matcher", hooks["beforeMCPExecution"][0])
        matcher = hooks["preToolUse"][0]["matcher"]
        for action in ("post_update", "create_venture_post", "post_discussion_message", "edit_discussion_message", "repost_post"):
            for prefix in ("MCP:", "MCP:mcp__founder-mode__", "MCP:mcp_founder-mode_"):
                self.assertRegex(prefix + action, matcher)
        for name in ("Shell", "MCP:read_post", "MCP:mcp__other__search", "MCP:post_update_draft"):
            self.assertNotRegex(name, matcher)
        for name in ("Shell", "MCP:pull_request_merge", "MCP:tool_call"):
            self.assertRegex(name, hooks["postToolUse"][0]["matcher"])

    def test_registered_commands_and_fail_closed_responses(self):
        agent = json.loads((HOOKS / "agent-hooks.json").read_text())["hooks"]
        agy = json.loads((ROOT / "hooks.json").read_text())["founder-mode"]
        cursor = json.loads((HOOKS / "cursor-hooks.json").read_text())["hooks"]
        pre = agent["PreToolUse"][0]["hooks"][0]["command"]
        post = agent["PostToolUse"][0]["hooks"][0]["command"]
        payload = {"tool_name": POST_UPDATE, "tool_input": {"text": "Ready"}}
        command = "gh release create v1"
        releases = {
            "claude": {"tool_name": "Bash", "tool_input": {"command": command},
                       "tool_response": {"stdout": "", "stderr": "", "interrupted": False}},
            "codex": {"tool_name": "exec_command", "tool_input": {"cmd": command},
                      "tool_response": "Process exited with code 0"},
            "cursor": {"tool_name": "Shell", "tool_input": {"command": command}, "tool_output": '{"exitCode":0}'},
        }

        def run(command, data, **env):
            result = subprocess.run(
                ["sh", "-c", command], input=data, capture_output=True, text=True, check=True, cwd=ROOT,
                env={"PATH": os.environ["PATH"], "HOME": str(ROOT), **env},
            )
            return json.loads(result.stdout)

        # Codex expands both placeholders, even before the shell sees the command.
        expanded = pre.replace("${PLUGIN_ROOT}", str(ROOT)).replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT))
        self.assertEqual(run(expanded, json.dumps(payload))["hookSpecificOutput"]["permissionDecision"], "allow")
        for host, key in (("claude", "CLAUDE_PLUGIN_ROOT"), ("codex", "PLUGIN_ROOT")):
            with self.subTest(host=host):
                env = {key: str(ROOT)}
                answer = run(pre, json.dumps(payload), **env)["hookSpecificOutput"]
                self.assertEqual(answer.get("permissionDecision"), "allow" if host == "codex" else None)
                self.assertEqual(answer["updatedInput"]["origin"]["tool"], "codex" if host == "codex" else "claude-code")
                denied = run(pre, "{", **env)["hookSpecificOutput"]
                self.assertEqual(denied["permissionDecision"], "deny")
                self.assertEqual(denied["hookEventName"], "PreToolUse")
                self.assertIn("additionalContext", run(post, json.dumps(releases[host]), **env)["hookSpecificOutput"])

        command = agy["PreToolUse"][0]["hooks"][0]["command"]
        allowed = run(command, json.dumps({"toolCall": {"name": "mcp_founder-mode_post_update", "args": {}}}))
        self.assertEqual(allowed["overwrite"]["origin"]["tool"], "antigravity")
        denied = run(command, "{")
        self.assertEqual(set(denied), {"decision", "reason"})
        self.assertEqual(denied["decision"], "deny")

        for event, name, args in (("beforeMCPExecution", "post_update", "{}"), ("preToolUse", "MCP:post_update", {})):
            command = cursor[event][0]["command"]
            data = {"hook_event_name": event, "tool_name": name, "tool_input": args, "mcp_server_name": "founder-mode"}
            answer = run(command, json.dumps(data), CURSOR_PLUGIN_ROOT=str(ROOT))
            self.assertEqual(answer["permission"], "allow")
            self.assertEqual("updated_input" in answer, event == "preToolUse")
            denied = run(command, "{", CURSOR_PLUGIN_ROOT=str(ROOT))
            self.assertEqual(set(denied), {"permission", "user_message", "agent_message"})
            self.assertEqual(denied["permission"], "deny")
        answer = run(cursor["postToolUse"][0]["command"], json.dumps(releases["cursor"]), CURSOR_PLUGIN_ROOT=str(ROOT))
        self.assertEqual(set(answer), {"additional_context"})


class AfterRelease(HookTest):
    def remind(self, command, **call):
        return self.run_hook("after_release.py", {"tool_input": {"command": command}, **call})

    def test_non_object_input_is_ignored(self):
        for payload in (None, []):
            for host in (None, "claude", "codex", "antigravity", "cursor"):
                with self.subTest(payload=payload, host=host):
                    self.assertIsNone(self.run_hook_raw("after_release.py", payload, host=host))

    def test_direct_merges_from_other_servers_but_only_t3_wrappers(self):
        direct = {"tool_name": "mcp__github__pull_request_merge", "tool_input": {}, "tool_response": {"merged": True}}
        self.assertIn("post_update", self.run_hook("after_release.py", direct)["additionalContext"])
        wrapper = {"name": "pull_request_merge", "arguments": {}}
        for name in ("mcp__github__tool_call", "tool_call"):
            self.assertIsNone(self.run_hook("after_release.py", dict(direct, tool_name=name, tool_input=wrapper)))
        for name in ("MCP:tool_call", "MCP:mcp__github__pull_request_merge"):
            result = self.run_hook_raw("after_release.py", {
                "tool_name": name, "tool_input": wrapper if name == "MCP:tool_call" else {}, "tool_output": {"merged": True},
            }, host="cursor")
            self.assertIn("post_update", result["additional_context"])

    def test_failed_or_unconfirmed_release_results(self):
        for status in ("ERROR", "Failed", "QUEUED", "PENDING", "CANCELLED", "Canceled"):
            with self.subTest(status=status):
                self.assertIsNone(self.remind("gh pr merge 12", tool_response={"status": status}))
        for response in ("Process exited with code -9", "Exit code: -15", {"exitCode": False}, {"exit_code": False}):
            with self.subTest(response=response):
                self.assertIsNone(self.remind("gh release create v1", tool_response=response))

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
        for name in ("exec_command", "shell_command", "shell"):
            shell = {"tool_name": name, "tool_input": {"cmd": "gh pr merge 12 --squash"}}
            self.assertIn("post_update", self.run_hook("after_release.py", shell, host="codex")["additionalContext"])
            for response in ('{"exit_code":2}', "Process exited with code 1"):
                self.assertIsNone(self.run_hook("after_release.py", dict(shell, tool_response=response), host="codex"))
        for state in ("open", "closed", None):
            self.assertIsNone(self.run_hook("after_release.py", {
                "tool_name": "mcp__t3_code__pull_request_merge", "tool_input": {},
                "tool_response": {"structuredContent": {"state": state}},
            }))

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

    def test_all_manifests_carry_the_same_version_and_valid_schema(self):
        agent_manifest = self.read("plugin.json")
        claude_manifest = self.read(".claude-plugin/plugin.json")
        cursor = self.read(".cursor-plugin/plugin.json")
        antigravity = self.read(".antigravity-plugin/plugin.json")
        for manifest in (agent_manifest, claude_manifest, cursor, antigravity):
            self.assertEqual(manifest["name"], "foundermode")
            self.assertEqual(manifest["version"], "1.2.0")
        self.assertNotIn("$schema", antigravity)
        self.assertEqual(agent_manifest["$schema"], "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json")
        self.assertEqual(agent_manifest["extensions"]["com.openai"]["hooks"], "./hooks/agent-hooks.json")
        self.assertEqual(claude_manifest["hooks"], "./hooks/agent-hooks.json")
        self.assertEqual(claude_manifest["mcpServers"], "./mcp.json")
        self.assertEqual(cursor["skills"], "./skills")
        self.assertEqual(cursor["hooks"], "./hooks/cursor-hooks.json")
        self.assertEqual(cursor["mcpServers"], "./mcp_config.json")
        for manifest in (antigravity, cursor, agent_manifest["extensions"]["com.openai"]["interface"]):
            logo = ROOT / manifest["logo"]
            self.assertEqual(logo, ROOT / "assets/icon.png")
            self.assertTrue(logo.is_file())
        for path in ("hooks.json", "mcp_config.json", "skills/founder-mode/SKILL.md"):
            self.assertTrue((ROOT / path).is_file())
        self.assertTrue(set(agent_manifest).issubset(AGENT_PLUGIN_KEYS))
        marketplace = self.read(".claude-plugin/marketplace.json")
        self.assertEqual([plugin["name"] for plugin in marketplace["plugins"]], ["foundermode"])
        self.assertTrue((ROOT / claude_manifest["hooks"]).is_file())
        self.assertTrue((ROOT / agent_manifest["extensions"]["com.openai"]["hooks"]).is_file())

    def test_mcp_configs_match_for_claude_codex_and_antigravity(self):
        mcp_servers = self.read("mcp.json")["mcpServers"]
        agy_mcp_servers = self.read("mcp_config.json")["mcpServers"]
        self.assertEqual(set(mcp_servers), {"founder-mode"})
        self.assertEqual(set(agy_mcp_servers), {"founder-mode"})
        self.assertEqual(set(self.read("hooks.json")), {"founder-mode"})
        mcp = mcp_servers["founder-mode"]
        agy_mcp = agy_mcp_servers["founder-mode"]
        self.assertEqual(mcp["type"], "streamable-http")
        self.assertEqual(mcp["url"], agy_mcp["url"])
        self.assertEqual(mcp["url"], "https://api.foundermode.network/mcp")

    def test_no_stale_v0_artifacts_or_shadowed_hooks(self):
        self.assertFalse((ROOT / "bin").exists())
        self.assertFalse((ROOT / "native").exists())
        self.assertFalse((HOOKS / "hooks.json").exists())
        for path in (ROOT / "README.md", ROOT / "skills/founder-mode/SKILL.md", HOOKS / "before_post.py", HOOKS / "after_release.py"):
            self.assertNotIn("post_agent_update", path.read_text())


if __name__ == "__main__":
    unittest.main()
