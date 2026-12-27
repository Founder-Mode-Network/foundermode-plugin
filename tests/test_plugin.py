#!/usr/bin/env python3
"""Automated tests for Founder Mode Agent Plugin MVP."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"


def run_script(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        cwd=str(cwd or PLUGIN_ROOT),
        env=merged_env,
        input=stdin_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
        check=False,
    )


def init_git_repo(repo_dir: Path, *, remote: str = "git@github.com:Founder-Mode-Network/FounderCode.git") -> None:
    def git(*args: str, env: dict[str, str] | None = None) -> None:
        proc = run_script(["git", *args], cwd=repo_dir, env=env)
        if proc.returncode != 0:
            raise RuntimeError(f"git {args} failed: {proc.stderr}")

    git("init", "-b", "feat/FOU-42-agent-updates")
    git("config", "user.name", "Test Founder")
    git("config", "user.email", "test@example.com")
    git("remote", "add", "origin", remote)


def make_commit(
    repo_dir: Path,
    files: dict[str, str],
    message: str,
    *,
    commit_epoch: int | None = None,
) -> str:
    for rel, content in files.items():
        path = repo_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    env: dict[str, str] = {}
    if commit_epoch is not None:
        ts = f"{commit_epoch} +0000"
        env["GIT_AUTHOR_DATE"] = ts
        env["GIT_COMMITTER_DATE"] = ts
    proc = run_script(["git", "add", "."], cwd=repo_dir, env=env)
    assert proc.returncode == 0, proc.stderr
    proc = run_script(["git", "commit", "-m", message], cwd=repo_dir, env=env)
    assert proc.returncode == 0, proc.stderr
    sha_proc = run_script(["git", "rev-parse", "HEAD"], cwd=repo_dir)
    assert sha_proc.returncode == 0
    return sha_proc.stdout.strip()


class TestManifestsAndDocs(unittest.TestCase):
    def test_manifests_valid_and_version_aligned(self) -> None:
        root_manifest = json.loads((PLUGIN_ROOT / "plugin.json").read_text(encoding="utf-8"))
        claude_manifest = json.loads((PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        marketplace = json.loads((PLUGIN_ROOT / ".claude-plugin" / "marketplace.json").read_text(encoding="utf-8"))
        mcp_json = json.loads((PLUGIN_ROOT / "mcp.json").read_text(encoding="utf-8"))
        mcp_config = json.loads((PLUGIN_ROOT / "mcp_config.json").read_text(encoding="utf-8"))
        agy_hooks = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))
        claude_hooks = json.loads((PLUGIN_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        cfg_example = json.loads((PLUGIN_ROOT / "config.example.json").read_text(encoding="utf-8"))

        version = root_manifest["version"]
        self.assertEqual(claude_manifest["version"], version)
        self.assertEqual(marketplace["plugins"][0]["version"], version)

        expected_url = "https://api.foundermode.network/mcp"
        self.assertEqual(mcp_json["mcpServers"]["founder-mode"]["url"], expected_url)
        self.assertEqual(mcp_config["mcpServers"]["founder-mode"]["url"], expected_url)
        self.assertEqual(claude_manifest["mcpServers"]["founder-mode"]["url"], expected_url)

        # Antigravity Stop hook must be flat list; PostToolUse must be grouped with matcher
        gate = agy_hooks["foundermode-milestone-gate"]
        self.assertIsInstance(gate["Stop"], list)
        self.assertIn("command", gate["Stop"][0])
        self.assertIn("matcher", gate["PostToolUse"][0])

        # Claude Code hooks structure
        self.assertIn("Stop", claude_hooks["hooks"])
        self.assertIn("PostToolUse", claude_hooks["hooks"])

        # Config schema
        self.assertIn(cfg_example["mode"], ("milestones", "stuck_only", "manual"))
        self.assertIn("repoToVenture", cfg_example)

    def test_skill_agent_and_contract_delta_exist(self) -> None:
        agent_md = (PLUGIN_ROOT / "agents" / "fm-reporter.md").read_text(encoding="utf-8")
        self.assertIn("model: haiku", agent_md)

        skill_md = (PLUGIN_ROOT / "skills" / "founder-mode-updates" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: founder-mode-updates", skill_md)
        self.assertIn("post_agent_update", skill_md)
        self.assertIn("redact-check.py", skill_md)

        delta_md = (PLUGIN_ROOT / "docs" / "foundercode-contract-delta.md").read_text(encoding="utf-8")
        self.assertIn("get_task", delta_md)
        self.assertIn("Open in T3", delta_md)
        self.assertIn("AgentUpdateRow", delta_md)


class TestSessionContext(unittest.TestCase):
    def test_git_repo_and_t3_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            init_git_repo(repo)
            make_commit(
                repo,
                {"src/app.ts": "export const ok = true;\n"},
                "Implement FOU-42 agent update stream\n\nRefs https://github.com/Founder-Mode-Network/FounderCode/pull/271",
            )
            env_id_file = root / "environment-id"
            env_id_file.write_text("env-abc-123\n", encoding="utf-8")

            cfg_file = root / "config.json"
            cfg_file.write_text(
                json.dumps(
                    {
                        "repoToVenture": {
                            "Founder-Mode-Network/FounderCode": {
                                "ventureType": "project",
                                "ventureId": 7,
                                "ventureName": "Founder Mode",
                                "taskKeyPrefix": "FOU",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )

            proc = run_script(
                [str(SCRIPTS_DIR / "session-context.sh"), "--cwd", str(repo), "--config", str(cfg_file)],
                env={
                    "T3CODE_THREAD_ID": "thr-xyz-999",
                    "FOUNDERMODE_T3_ENV_ID_FILE": str(env_id_file),
                    "CLAUDECODE": "1",
                },
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertEqual(data["harness"], "claude-code")
            self.assertEqual(data["t3ThreadId"], "thr-xyz-999")
            self.assertEqual(data["t3EnvironmentId"], "env-abc-123")
            self.assertEqual(data["t3DeepLink"], "t3code://threads/env-abc-123/thr-xyz-999")
            self.assertEqual(data["repo"], "Founder-Mode-Network/FounderCode")
            self.assertEqual(data["branch"], "feat/FOU-42-agent-updates")
            self.assertEqual(data["prUrl"], "https://github.com/Founder-Mode-Network/FounderCode/pull/271")
            self.assertEqual(data["changedFilesCount"], 1)
            self.assertIn("FOU-42", data["taskKeysFound"])
            self.assertEqual(data["startupMapping"]["ventureId"], 7)
            self.assertEqual(data["pluginVersion"], "0.2.0")
            self.assertEqual(len(data["recentCommits"]), 1)

    def test_non_git_and_non_t3_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plain_dir = root / "plain"
            plain_dir.mkdir()
            env = {
                "T3CODE_THREAD_ID": "",
                "FOUNDERMODE_T3_ENV_ID_FILE": str(root / "does-not-exist"),
                "FOUNDERMODE_CONFIG": str(root / "missing-config.json"),
                "FOUNDERMODE_STATE": str(root / "missing-state.json"),
                "CLAUDECODE": "",
                "CLAUDE_PLUGIN_ROOT": "",
                "CLAUDE_CODE_ENTRYPOINT": "",
                "GEMINI_CLI": "",
            }
            proc = run_script([str(SCRIPTS_DIR / "session-context.sh"), "--cwd", str(plain_dir)], env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            data = json.loads(proc.stdout)
            self.assertIsNone(data["t3ThreadId"])
            self.assertIsNone(data["t3EnvironmentId"])
            self.assertIsNone(data["t3DeepLink"])
            self.assertIsNone(data["repo"])
            self.assertIsNone(data["branch"])
            self.assertEqual(data["recentCommits"], [])
            self.assertEqual(data["changedFilesCount"], 0)
            self.assertEqual(data["taskKeysFound"], [])
            self.assertIsNone(data["startupMapping"])


class TestMilestoneGate(unittest.TestCase):
    def _write_cfg(self, path: Path, mode: str = "milestones", video_enabled: bool = True) -> None:
        path.write_text(
            json.dumps(
                {
                    "schemaVersion": 1,
                    "mode": mode,
                    "videoStyle": {"enabled": video_enabled},
                    "thresholds": {
                        "significantCommitFiles": 4,
                        "significantCommitLines": 120,
                        "stuckFailureStreak": 3,
                        "freshCommitWindowSeconds": 600,
                    },
                }
            ),
            encoding="utf-8",
        )

    def test_skip_on_boring_turn_and_zero_tokens_claude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            init_git_repo(repo)
            # Commit from 2 days ago (not made in this turn)
            old_ts = int(time.time()) - 172800
            make_commit(repo, {"README.md": "hello\n"}, "Initial commit", commit_epoch=old_ts)

            cfg = root / "config.json"
            state = root / "state.json"
            self._write_cfg(cfg)

            proc = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            res = json.loads(proc.stdout)
            self.assertEqual(res["action"], "skip")
            self.assertEqual(res["reason"], "no_milestone")

            # Claude Code harness must emit 0 bytes on skip (0 tokens!)
            cc_proc = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "claude-code",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            self.assertEqual(cc_proc.returncode, 0)
            self.assertEqual(cc_proc.stdout, "")

            # Antigravity harness must emit valid protojson allow on skip
            agy_proc = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "antigravity",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            self.assertEqual(agy_proc.returncode, 0)
            self.assertEqual(json.loads(agy_proc.stdout), {"decision": "allow"})

    def test_pr_opened_and_ui_screenshot_recommendation_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            init_git_repo(repo)
            make_commit(repo, {"Sources/AgentUpdateRow.swift": "struct Row {}\n"}, "Polish agent update row")

            cfg = root / "config.json"
            state = root / "state.json"
            self._write_cfg(cfg)

            # Stage 1: PostToolUse records gh pr create
            post_payload = json.dumps(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(repo),
                    "toolCall": {
                        "name": "run_command",
                        "args": {"CommandLine": "gh pr create --title 'Agent row polish'"},
                    },
                    "tool_response": {
                        "stdout": "https://github.com/Founder-Mode-Network/FounderCode/pull/280\n"
                    },
                }
            )
            p1 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "antigravity",
                    "--event",
                    "PostToolUse",
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=post_payload,
            )
            self.assertEqual(p1.returncode, 0)
            self.assertEqual(json.loads(p1.stdout), {})

            # Stage 2: Stop triggers screenshot_card + ready_for_review
            p2 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            self.assertEqual(p2.returncode, 0, p2.stderr)
            res = json.loads(p2.stdout)
            self.assertEqual(res["action"], "screenshot_card")
            self.assertEqual(res["kind"], "ready_for_review")
            self.assertFalse(res["deduplicated"])
            self.assertEqual(res["prUrl"], "https://github.com/Founder-Mode-Network/FounderCode/pull/280")

            # Stage 3: Re-firing the exact same PR signal on the same HEAD deduplicates!
            run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "antigravity",
                    "--event",
                    "PostToolUse",
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=post_payload,
            )
            p3 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            res3 = json.loads(p3.stdout)
            self.assertEqual(res3["action"], "skip")
            self.assertTrue(res3["deduplicated"])

    def test_git_push_triggers_and_deduplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            init_git_repo(repo)
            old_ts = int(time.time()) - 3600
            make_commit(repo, {"api/handler.ts": "export const ok = 1;\n"}, "Refactor auth middleware", commit_epoch=old_ts)

            cfg = root / "config.json"
            state = root / "state.json"
            self._write_cfg(cfg)

            push_payload = json.dumps(
                {
                    "hook_event_name": "PostToolUse",
                    "cwd": str(repo),
                    "tool_input": {"command": "git push origin feat/FOU-42-agent-updates"},
                }
            )
            p1 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "claude-code",
                    "--event",
                    "PostToolUse",
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=push_payload,
            )
            self.assertEqual(p1.returncode, 0)
            self.assertEqual(p1.stdout, "")

            p2 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            res = json.loads(p2.stdout)
            self.assertEqual(res["action"], "text_card")
            self.assertEqual(res["kind"], "done")
            self.assertIn("git_push", res["signals"])
            self.assertFalse(res["deduplicated"])

            # Repeating the exact same git push on the same HEAD deduplicates
            run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "claude-code",
                    "--event",
                    "PostToolUse",
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=push_payload,
            )
            p3 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            res3 = json.loads(p3.stdout)
            self.assertEqual(res3["action"], "skip")
            self.assertTrue(res3["deduplicated"])

    def test_release_tag_triggers_explainer_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            init_git_repo(repo)
            make_commit(repo, {"CHANGELOG.md": "v1.2.0\n"}, "Release v1.2.0")
            run_script(["git", "tag", "v1.2.0"], cwd=repo)

            cfg = root / "config.json"
            state = root / "state.json"
            self._write_cfg(cfg, mode="milestones", video_enabled=True)

            proc = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            res = json.loads(proc.stdout)
            self.assertEqual(res["action"], "explainer_video")
            self.assertEqual(res["kind"], "released")

    def test_respects_stuck_only_and_manual_modes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            init_git_repo(repo)
            make_commit(repo, {"a.py": "1\n", "b.py": "2\n", "c.py": "3\n", "d.py": "4\n"}, "FOU-99 big backend change")

            cfg = root / "config.json"
            state = root / "state.json"

            # stuck_only ignores non-stuck commits
            self._write_cfg(cfg, mode="stuck_only")
            p1 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ]
            )
            self.assertEqual(json.loads(p1.stdout)["action"], "skip")
            self.assertEqual(json.loads(p1.stdout)["reason"], "mode_stuck_only")

            # stuck_only DOES trigger on genuine stuck error
            p2 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=json.dumps({"terminationReason": "ERROR", "error": "Missing Apple signing cert"}),
            )
            res2 = json.loads(p2.stdout)
            self.assertEqual(res2["action"], "text_card")
            self.assertEqual(res2["kind"], "stuck")

            # manual mode skips even stuck signals
            self._write_cfg(cfg, mode="manual")
            p3 = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "cli",
                    "--event",
                    "Stop",
                    "--cwd",
                    str(repo),
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=json.dumps({"terminationReason": "ERROR", "error": "Blocked"}),
            )
            res3 = json.loads(p3.stdout)
            self.assertEqual(res3["action"], "skip")
            self.assertEqual(res3["reason"], "mode_manual")

    def test_loop_guard_prevents_infinite_continuation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.json"
            state = root / "state.json"
            self._write_cfg(cfg)

            p_agy = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "antigravity",
                    "--event",
                    "Stop",
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=json.dumps({"continuationActive": True, "error": "boom"}),
            )
            self.assertEqual(json.loads(p_agy.stdout), {"decision": "allow"})

            p_cc = run_script(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "milestone-gate.py"),
                    "--harness",
                    "claude-code",
                    "--event",
                    "Stop",
                    "--config",
                    str(cfg),
                    "--state",
                    str(state),
                ],
                stdin_text=json.dumps({"stop_hook_active": True, "error": "boom"}),
            )
            self.assertEqual(p_cc.stdout, "")


class TestRedactCheck(unittest.TestCase):
    def test_clean_message_passes(self) -> None:
        text = "Opened PR #281 adding OAuth scopes for MCP tools; all 18 unit tests pass. https://github.com/Founder-Mode-Network/FounderCode/pull/281"
        proc = run_script([sys.executable, str(SCRIPTS_DIR / "redact-check.py"), "--text", text])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertTrue(data["ok"])
        self.assertFalse(data["blocked"])
        self.assertEqual(data["findingsCount"], 0)

    def test_catches_secrets_ips_staging_and_pii(self) -> None:
        # Constructed dynamically to avoid static literal triggers in source
        fm_pat = "fmc_" + "AbCdEf1234567890XyZ"
        gh_tok = "ghp_" + "1234567890abcdefghij1234567890abcdef"
        aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
        text = (
            f"Deployed with token {fm_pat} and {gh_tok} and {aws_key}, "
            f"DATABASE_URL=postgres://admin:supersecret@10.0.4.12:5432/prod, "
            f"preview at https://staging.foundermode.app/login, "
            f"contact founder@acme-private.io or 415-555-0199."
        )
        proc = run_script([sys.executable, str(SCRIPTS_DIR / "redact-check.py"), "--text", text])
        self.assertEqual(proc.returncode, 2)
        data = json.loads(proc.stdout)
        self.assertFalse(data["ok"])
        self.assertTrue(data["blocked"])

        categories = {f["category"] for f in data["findings"]}
        self.assertIn("secret", categories)
        self.assertIn("private_ip", categories)
        self.assertIn("staging_url", categories)
        self.assertIn("pii", categories)
        # Raw secret must not appear unmasked in preview
        self.assertNotIn(fm_pat, data["redactedPreview"])
        self.assertNotIn(gh_tok, data["redactedPreview"])

    def test_sanitize_flag(self) -> None:
        text = "Check http://localhost:3000 and 192.168.1.42"
        proc = run_script([sys.executable, str(SCRIPTS_DIR / "redact-check.py"), "--text", text, "--sanitize"])
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("localhost:3000", proc.stdout)
        self.assertNotIn("192.168.1.42", proc.stdout)
        self.assertIn("[REDACTED:private_ip]", proc.stdout)


class TestDoctorAndInstall(unittest.TestCase):
    def test_doctor_offline_pass_and_invalid_config_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            good_cfg = root / "config.json"
            good_cfg.write_text((PLUGIN_ROOT / "config.example.json").read_text(encoding="utf-8"), encoding="utf-8")

            proc = run_script(
                [sys.executable, str(SCRIPTS_DIR / "doctor.py"), "--offline", "--json", "--config", str(good_cfg)]
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            report = json.loads(proc.stdout)
            self.assertTrue(report["ok"])
            names = {c["name"] for c in report["checks"]}
            self.assertEqual(names, {"manifests", "config", "mcp", "hooks_and_harnesses", "video_tools_optional"})

            bad_cfg = root / "bad.json"
            bad_cfg.write_text("{not-json", encoding="utf-8")
            bad_proc = run_script(
                [sys.executable, str(SCRIPTS_DIR / "doctor.py"), "--offline", "--json", "--config", str(bad_cfg)]
            )
            self.assertEqual(bad_proc.returncode, 1)
            self.assertFalse(json.loads(bad_proc.stdout)["ok"])

    def test_install_dry_run(self) -> None:
        proc = run_script([str(SCRIPTS_DIR / "install.sh"), "--all", "--dry-run", "--skip-doctor"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("[dry-run]", proc.stdout)
        self.assertIn("Antigravity plugin", proc.stdout)
        self.assertIn("Claude Code local plugin", proc.stdout)


if __name__ == "__main__":
    unittest.main()
