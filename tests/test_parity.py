#!/usr/bin/env python3
"""Golden parity test matrix between native `foundermode-gate` and Python `-S` fallback.

Ensures 100% identical outputs, exit codes, and state transitions across:
- milestone-gate (boring turns, all milestone signals, error streaks, dedup, malformed/large JSON, git edge cases)
- redact-check (all 22 rules, Luhn, safe emails, allowlist, extraPatterns, Unicode offsets, --sanitize, --file, stdin)
- session-context (worktree, detached HEAD, unborn repo, no remote, dirty tree, .git dir, T3 deep links, harness detection)
- hook dispatch commands in hooks/hooks.json and hooks.json (both native and Python fallback paths)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_ROOT / "scripts"
NATIVE_BIN = PLUGIN_ROOT / "bin" / "foundermode-gate"
HAS_NATIVE = NATIVE_BIN.is_file() and os.access(NATIVE_BIN, os.X_OK)


def run_cmd(
    cmd: List[str],
    *,
    cwd: Path,
    env: Optional[Dict[str, str]] = None,
    stdin_text: Optional[str] = None,
) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    for k in list(merged.keys()):
        if k.startswith(("CLAUDE", "ANTIGRAVITY_", "CODEX_", "CURSOR_", "FOUNDERMODE_", "T3CODE_", "GEMINI_CLI")):
            del merged[k]
    if env:
        merged.update(env)
    return subprocess.run(
        cmd,
        cwd=str(cwd),
        env=merged,
        input=stdin_text,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=15,
        check=False,
    )


def git(repo: Path, *args: str, env: Optional[Dict[str, str]] = None) -> str:
    proc = run_cmd(["git", *args], cwd=repo, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"git {args} failed: {proc.stderr}")
    return proc.stdout.strip()


def make_commit(repo: Path, files: Dict[str, str], msg: str, epoch: Optional[int] = None) -> str:
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    env: Dict[str, str] = {}
    if epoch is not None:
        ts = f"{epoch} +0000"
        env["GIT_AUTHOR_DATE"] = ts
        env["GIT_COMMITTER_DATE"] = ts
    git(repo, "add", ".", env=env)
    git(repo, "commit", "-m", msg, env=env)
    return git(repo, "rev-parse", "HEAD")


def parse_out(text: str) -> Any:
    s = text.strip()
    if not s:
        return ""
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        return text


class TestGoldenParity(unittest.TestCase):
    def _assert_parity(
        self,
        kind: str,
        args: List[str],
        cwd: Path,
        *,
        env: Optional[Dict[str, str]] = None,
        stdin_text: Optional[str] = None,
        expected_rc: Optional[int] = None,
        state_pair: Optional[Tuple[Path, Path]] = None,
    ) -> Tuple[subprocess.CompletedProcess[str], Optional[subprocess.CompletedProcess[str]]]:
        py_prefix = {
            "milestone": [sys.executable, "-S", str(SCRIPTS_DIR / "milestone-gate.py")],
            "redact": [sys.executable, "-S", str(SCRIPTS_DIR / "redact-check.py")],
            "context": [str(SCRIPTS_DIR / "session-context.sh")],
        }[kind]
        py_env = dict(env or {})
        py_env["FOUNDERMODE_FORCE_PYTHON"] = "1"

        py_args = [str(state_pair[0]) if a == "__STATE__" else a for a in args] if state_pair else list(args)
        py_proc = run_cmd(py_prefix + py_args, cwd=cwd, env=py_env, stdin_text=stdin_text)
        if expected_rc is not None:
            self.assertEqual(py_proc.returncode, expected_rc, f"Python failed: {py_proc.stderr}")

        if not HAS_NATIVE:
            return py_proc, None

        nat_prefix = {
            "milestone": [str(NATIVE_BIN), "milestone"],
            "redact": [str(NATIVE_BIN), "redact"],
            "context": [str(NATIVE_BIN), "context", "--plugin-root", str(PLUGIN_ROOT)],
        }[kind]
        nat_args = [str(state_pair[1]) if a == "__STATE__" else a for a in args] if state_pair else list(args)
        nat_proc = run_cmd(nat_prefix + nat_args, cwd=cwd, env=env, stdin_text=stdin_text)

        self.assertEqual(
            nat_proc.returncode,
            py_proc.returncode,
            f"Exit code mismatch ({kind} {args}): py={py_proc.returncode} nat={nat_proc.returncode} stderr={nat_proc.stderr!r}",
        )
        self.assertEqual(
            parse_out(nat_proc.stdout),
            parse_out(py_proc.stdout),
            f"Output mismatch ({kind} {args}):\npy={py_proc.stdout}\nnat={nat_proc.stdout}",
        )
        return py_proc, nat_proc

    def test_milestone_gate_full_parity_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "feat/FOU-42-parity")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "remote", "add", "origin", "git@github.com:Founder-Mode-Network/FounderCode.git")
            old_ts = int(time.time()) - 172800
            make_commit(repo, {"README.md": "hi\n"}, "Initial", epoch=old_ts)

            cfg = root / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "schemaVersion": 1,
                        "mode": "milestones",
                        "videoStyle": {"enabled": True},
                        "thresholds": {
                            "significantCommitFiles": 4,
                            "significantCommitLines": 120,
                            "stuckFailureStreak": 3,
                            "cooldownSeconds": 120,
                            "freshCommitWindowSeconds": 600,
                        },
                    }
                ),
                encoding="utf-8",
            )

            # Boring commands & malformed/large payloads -> fail-open exit 0
            st_b = (root / "st-py-b.json", root / "st-nat-b.json")
            for cmd_str in ["ls -la", "git status", "git tag -l", "git tag --delete v1", "git push --dry-run"]:
                payload = json.dumps({"hook_event_name": "PostToolUse", "cwd": str(repo), "tool_input": {"command": cmd_str}})
                py_p, _ = self._assert_parity(
                    "milestone",
                    ["--harness", "claude-code", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"],
                    repo,
                    stdin_text=payload,
                    expected_rc=0,
                    state_pair=st_b,
                )
                self.assertEqual(py_p.stdout, "")

            for raw in ["", "{broken-json", "[1,2]", '"str"', json.dumps({"cwd": str(repo), "tool_response": {"stdout": "a" * 262144}})]:
                py_p, _ = self._assert_parity(
                    "milestone",
                    ["--harness", "antigravity", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"],
                    repo,
                    stdin_text=raw,
                    expected_rc=0,
                    state_pair=st_b,
                )
                self.assertEqual(json.loads(py_p.stdout), {})

            # Error streak 1, 2, 3 -> stuck -> reset on success -> Stop consumes stuck
            st_e = (root / "st-py-e.json", root / "st-nat-e.json")
            err_payload = json.dumps(
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(repo),
                    "toolCall": {"args": {"CommandLine": "cargo test"}},
                    "tool_response": {"exitCode": 1, "stderr": "compile error"},
                }
            )
            for i in (1, 2, 3):
                py_p, _ = self._assert_parity(
                    "milestone",
                    ["--harness", "cli", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"],
                    repo,
                    stdin_text=err_payload,
                    expected_rc=0,
                    state_pair=st_e,
                )
                self.assertEqual(json.loads(py_p.stdout)["signals"], ["stuck"] if i == 3 else [])

            self._assert_parity(
                "milestone",
                ["--harness", "cli", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"],
                repo,
                stdin_text=json.dumps({"cwd": str(repo), "tool_input": {"command": "ls"}}),
                expected_rc=0,
                state_pair=st_e,
            )
            py_after, _ = self._assert_parity(
                "milestone",
                ["--harness", "cli", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"],
                repo,
                stdin_text=err_payload,
                expected_rc=0,
                state_pair=st_e,
            )
            self.assertEqual(json.loads(py_after.stdout)["signals"], [])

            py_stop, _ = self._assert_parity(
                "milestone",
                ["--harness", "cli", "--event", "Stop", "--cwd", str(repo), "--config", str(cfg), "--state", "__STATE__"],
                repo,
                stdin_text="{}",
                expected_rc=0,
                state_pair=st_e,
            )
            self.assertEqual(json.loads(py_stop.stdout)["kind"], "stuck")

            # All milestone signals + dedup
            for name, cmd_str, out_str, exp_kind in [
                ("pr_create", "gh pr create --title x", "https://github.com/Founder-Mode-Network/FounderCode/pull/91\n", "ready_for_review"),
                ("pr_merge", "gh pr merge 91", "https://github.com/Founder-Mode-Network/FounderCode/pull/91\n", "merged"),
                ("gh_rel", "gh release create v1.0.0", "", "released"),
                ("npm_pub", "npm publish", "", "released"),
                ("git_tag", "git tag v1.0.1", "", "released"),
                ("git_push", "git push origin main", "", "done"),
                ("git_push_tags", "git push --tags", "", "released"),
            ]:
                st = (root / f"st-py-{name}.json", root / f"st-nat-{name}.json")
                pin = json.dumps({"cwd": str(repo), "tool_input": {"command": cmd_str}, "tool_response": {"stdout": out_str}})
                self._assert_parity("milestone", ["--harness", "cli", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"], repo, stdin_text=pin, expected_rc=0, state_pair=st)
                p_first, _ = self._assert_parity("milestone", ["--harness", "cli", "--event", "Stop", "--cwd", str(repo), "--config", str(cfg), "--state", "__STATE__"], repo, stdin_text="{}", expected_rc=0, state_pair=st)
                self.assertEqual(json.loads(p_first.stdout)["kind"], exp_kind)
                # Re-fire deduplicates
                self._assert_parity("milestone", ["--harness", "cli", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"], repo, stdin_text=pin, expected_rc=0, state_pair=st)
                p_dup, _ = self._assert_parity("milestone", ["--harness", "cli", "--event", "Stop", "--cwd", str(repo), "--config", str(cfg), "--state", "__STATE__"], repo, stdin_text="{}", expected_rc=0, state_pair=st)
                self.assertTrue(json.loads(p_dup.stdout)["deduplicated"])

            # Large UI PR (>=2 UI files, >=6 total -> explainer_video) + merge commit + release tag
            repo2 = root / "repo2"
            repo2.mkdir()
            git(repo2, "init", "-b", "main")
            git(repo2, "config", "user.name", "Test")
            git(repo2, "config", "user.email", "test@example.com")
            make_commit(
                repo2,
                {"a.tsx": "1\n", "b.css": "2\n", "c.ts": "3\n", "d.ts": "4\n", "e.ts": "5\n", "f.ts": "6\n"},
                "Ship FOU-88 UI",
            )
            st_ui = (root / "st-py-ui.json", root / "st-nat-ui.json")
            self._assert_parity(
                "milestone",
                ["--harness", "cli", "--event", "PostToolUse", "--config", str(cfg), "--state", "__STATE__"],
                repo2,
                stdin_text=json.dumps({"cwd": str(repo2), "tool_input": {"command": "gh pr create"}}),
                expected_rc=0,
                state_pair=st_ui,
            )
            p_vid, _ = self._assert_parity(
                "milestone",
                ["--harness", "cli", "--event", "Stop", "--cwd", str(repo2), "--config", str(cfg), "--state", "__STATE__"],
                repo2,
                stdin_text="{}",
                expected_rc=0,
                state_pair=st_ui,
            )
            self.assertEqual(json.loads(p_vid.stdout)["action"], "explainer_video")

    def test_redact_check_full_parity_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "redaction": {
                            "blockOnMatch": True,
                            "allowlistedDomains": ["staging.allowed.com", "allowed.dev"],
                            "extraPatterns": [r"\bINTERNAL-\d{4}\b", "[invalid(regex"],
                        }
                    }
                ),
                encoding="utf-8",
            )

            fm_pat = "fmc_" + "AbCdEf1234567890XyZ"
            ant_key = "sk-ant-" + "api03-1234567890abcdefghij123456"
            oai_key = "sk_live_" + "1234567890abcdefghij"
            gen_sk = "sk-" + "1234567890abcdefghij1234"
            gh_tok = "ghp_" + "1234567890abcdefghij1234567890abcdef"
            gh_pat = "github_pat_" + "1234567890abcdefghij1234567890"
            aws_key = "AKIA" + "IOSFODNN7EXAMPLE"
            slack_tok = "xoxb-" + "1234567890-abcdef"
            g_key = "AIza" + "SyDaGmWKa4JsXZ-HjGw7ISLn_3namBGqeQe"
            jwt_tok = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
            priv_key = "-----BEGIN RSA " + "PRIVATE KEY-----"
            luhn_cc = "4532-0151-1283-0366"
            non_luhn = "4532-0151-1283-0367"

            cases = [
                ("Opened PR #281 cleanly. https://github.com/Founder-Mode-Network/FounderCode/pull/281", 0),
                (f"Safe emails dev@example.com bot@users.noreply.github.com non-luhn {non_luhn} public 172.15.0.1 100.63.0.1", 0),
                ("Allowlisted https://staging.allowed.com/ok and https://preview.allowed.dev/ok", 0),
                (f"{fm_pat} {ant_key} {oai_key} {gen_sk} {gh_tok} {gh_pat} {aws_key} {slack_tok} {g_key} {jwt_tok} {priv_key}", 2),
                ("postgres://user:pass@db.host/app API_KEY='supersecretval' DATABASE_URL=postgres://a:b@c/d", 2),
                ("10.0.0.1 192.168.1.5 172.16.0.1 100.64.0.1 127.0.0.1 http://localhost:3000 app.internal db.local corp.lan", 2),
                ("https://staging.foo.com/a https://abc.ngrok-free.app/x https://xyz.trycloudflare.com", 2),
                (f"founder@acme.io SSN 123-45-6789 phone +1 415-555-0199 card {luhn_cc} custom INTERNAL-4242", 2),
                (f"Shipped 🚀 café naïve — leaked {fm_pat} and 10.1.2.3!", 2),
            ]
            for text, exp_rc in cases:
                self._assert_parity("redact", ["--text", text, "--config", str(cfg)], root, expected_rc=exp_rc)
                self._assert_parity("redact", ["--text", text, "--config", str(cfg), "--sanitize"], root, expected_rc=0)

            # blockOnMatch=false & stdin & --file
            cfg_nb = root / "config-nb.json"
            cfg_nb.write_text(json.dumps({"redaction": {"blockOnMatch": False}}), encoding="utf-8")
            self._assert_parity("redact", ["--config", str(cfg_nb)], root, stdin_text=f"Leaked {aws_key}", expected_rc=0)
            draft = root / "draft.txt"
            draft.write_text(f"Token {gh_tok}\n", encoding="utf-8")
            self._assert_parity("redact", ["--file", str(draft), "--config", str(cfg)], root, expected_rc=2)

    def test_session_context_full_parity_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "feat/FOU-42-ctx")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "remote", "add", "origin", "git@github.com:Founder-Mode-Network/FounderCode.git")
            make_commit(repo, {"src/a.ts": "1\n"}, "Init FOU-42\n\nhttps://github.com/Founder-Mode-Network/FounderCode/pull/200")

            wt = root / "wt"
            git(repo, "worktree", "add", "-b", "feat/FOU-55-wt", str(wt))
            (wt / "sub").mkdir()
            make_commit(wt, {"sub/b.ts": "2\n"}, "Fix FOU-55 in worktree")

            detached = root / "detached"
            git(repo, "worktree", "add", "--detach", str(detached))

            unborn = root / "unborn"
            unborn.mkdir()
            git(unborn, "init", "-b", "main")

            no_remote = root / "no-remote"
            no_remote.mkdir()
            git(no_remote, "init", "-b", "main")
            git(no_remote, "config", "user.name", "Test")
            git(no_remote, "config", "user.email", "test@example.com")
            make_commit(no_remote, {"a.txt": "1\n"}, "Commit BAR-12")
            (no_remote / "untracked.txt").write_text("dirty\n", encoding="utf-8")

            plain = root / "plain"
            plain.mkdir()

            cfg = root / "config.json"
            cfg.write_text(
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
            env_id = root / "env-id"
            env_id.write_text("env:abc/123\n", encoding="utf-8")
            state = root / "state.json"
            state.write_text(
                json.dumps({"workspaces": {str(repo.resolve()): {"lastPrUrl": "https://github.com/Founder-Mode-Network/FounderCode/pull/555"}}}),
                encoding="utf-8",
            )

            base_env = {"T3CODE_THREAD_ID": "thr:xyz/9", "FOUNDERMODE_T3_ENV_ID_FILE": str(env_id), "CLAUDECODE": "1"}
            for target_dir, env in [
                (repo, base_env),
                (repo, {**base_env, "FOUNDERMODE_PR_URL": "https://github.com/Founder-Mode-Network/FounderCode/pull/777"}),
                (wt / "sub", {**base_env, "CLAUDECODE": "", "ANTIGRAVITY_X": "1"}),
                (detached, {**base_env, "CLAUDECODE": "", "CODEX_HOME": "/tmp"}),
                (no_remote, {**base_env, "CLAUDECODE": "", "CURSOR_TRACE": "1"}),
                (unborn, {}),
                (plain, {}),
                (repo / ".git", {}),
            ]:
                self._assert_parity(
                    "context",
                    ["--cwd", str(target_dir), "--config", str(cfg), "--state", str(state)],
                    target_dir,
                    env=env,
                    expected_rc=0,
                )

    def test_hook_dispatch_commands_both_paths(self) -> None:
        claude_hooks = json.loads((PLUGIN_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
        agy_hooks = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))

        cc_post_cmd = claude_hooks["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
        agy_post_cmd = agy_hooks["foundermode-milestone-gate"]["PostToolUse"][0]["hooks"][0]["command"]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.json"
            state = root / "state.json"
            cfg.write_text("{}", encoding="utf-8")
            payload = json.dumps({"hook_event_name": "PostToolUse", "cwd": str(root), "tool_input": {"command": "ls"}})

            for force_py in ("", "1"):
                env = {
                    "CLAUDE_PLUGIN_ROOT": str(PLUGIN_ROOT),
                    "FOUNDERMODE_CONFIG": str(cfg),
                    "FOUNDERMODE_STATE": str(state),
                }
                if force_py:
                    env["FOUNDERMODE_FORCE_PYTHON"] = "1"
                p_cc = run_cmd(["/bin/sh", "-c", cc_post_cmd], cwd=PLUGIN_ROOT, env=env, stdin_text=payload)
                self.assertEqual(p_cc.returncode, 0, p_cc.stderr)
                self.assertEqual(p_cc.stdout, "")

                p_agy = run_cmd(["/bin/sh", "-c", agy_post_cmd], cwd=PLUGIN_ROOT, env=env, stdin_text=payload)
                self.assertEqual(p_agy.returncode, 0, p_agy.stderr)
                self.assertEqual(json.loads(p_agy.stdout), {})

    def test_adversarial_security_and_edge_case_regressions(self) -> None:
        """Regression suite for overlapping spans, Unicode/phone bypasses, corrupt binary fallback, and git/state edge cases."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.json"
            cfg.write_text("{}", encoding="utf-8")

            # 1. CRITICAL #1: Overlapping spans must NEVER leak plaintext secret/PII tails
            for raw, forbidden in [
                ("DATABASE_URL=postgres://user:p;secretpass123@10.0.0.1:5432/prod", "secretpass123"),
                ("PASSWORD=https://admin:my'supersecret99@db-host:5432/prod", "supersecret99"),
                ("+4 532-015-1128-30366", "30366"),
            ]:
                py_p, nat_p = self._assert_parity("redact", ["--text", raw, "--config", str(cfg), "--sanitize"], root, expected_rc=0)
                self.assertNotIn(forbidden, py_p.stdout)
                if nat_p:
                    self.assertNotIn(forbidden, nat_p.stdout)
                py_j, _ = self._assert_parity("redact", ["--text", raw, "--config", str(cfg)], root, expected_rc=2)
                self.assertNotIn(forbidden, json.loads(py_j.stdout)["redactedPreview"])

            # 2. HIGH #3: Embedded phone, VT/FF whitespace, Unicode case-folding (ſ / K)
            for raw in [
                "phone+1 415-555-0199",
                "call(415) 555-0199",
                "Call 415-555\x0c0199 now",
                "http://localho\u017ft:3000",
                "https://\u017ftaging.acme.io/x",
                "https://abc.ngro\u212a.io/x",
            ]:
                self._assert_parity("redact", ["--text", raw, "--config", str(cfg)], root, expected_rc=2)

            # 3. HIGH #2: Corrupt/wrong-arch bin/foundermode-gate must cleanly fall back to Python
            fake_root = root / "fake-plugin"
            (fake_root / "bin").mkdir(parents=True)
            fake_bin = fake_root / "bin" / "foundermode-gate"
            fake_bin.write_bytes(b"\x7fELF\x02\x01\x01\x00not-a-valid-host-binary")
            os.chmod(fake_bin, 0o755)
            os.symlink(SCRIPTS_DIR, fake_root / "scripts")
            claude_hooks = json.loads((PLUGIN_ROOT / "hooks" / "hooks.json").read_text(encoding="utf-8"))
            cc_post_cmd = claude_hooks["hooks"]["PostToolUse"][0]["hooks"][0]["command"]
            st_fb = root / "st-fb.json"
            fb_proc = run_cmd(
                ["/bin/sh", "-c", cc_post_cmd],
                cwd=fake_root,
                env={"CLAUDE_PLUGIN_ROOT": str(fake_root), "FOUNDERMODE_CONFIG": str(cfg), "FOUNDERMODE_STATE": str(st_fb)},
                stdin_text=json.dumps({"hook_event_name": "PostToolUse", "cwd": str(root), "tool_input": {"command": "ls"}}),
            )
            self.assertEqual(fb_proc.returncode, 0, fb_proc.stderr)
            self.assertEqual(fb_proc.stdout, "")

            # 4. MEDIUM #8 & #12: Invalid .git file must NOT leak parent repo; multi-URL remote returns first URL
            outer = root / "outer"
            outer.mkdir()
            git(outer, "init", "-b", "main")
            git(outer, "config", "user.name", "T")
            git(outer, "config", "user.email", "t@example.com")
            git(outer, "remote", "add", "origin", "git@github.com:FirstOrg/FirstRepo.git")
            git(outer, "remote", "set-url", "--add", "origin", "git@github.com:SecondOrg/SecondRepo.git")
            make_commit(outer, {"a.txt": "1\n"}, "init")
            inner = outer / "inner"
            inner.mkdir()
            (inner / ".git").write_text("not a gitdir pointer\n", encoding="utf-8")

            py_multi, _ = self._assert_parity("context", ["--cwd", str(outer), "--config", str(cfg)], outer, expected_rc=0)
            self.assertEqual(json.loads(py_multi.stdout)["repo"], "FirstOrg/FirstRepo")
            py_badgit, _ = self._assert_parity("context", ["--cwd", str(inner), "--config", str(cfg)], inner, expected_rc=0)
            self.assertIsNone(json.loads(py_badgit.stdout)["repo"])

            # 5. MEDIUM #9 & #11: Corrupt state.json fails open (exit 0); non-string Stop error & null conversationId match
            corrupt_state_py = root / "corrupt-py.json"
            corrupt_state_nat = root / "corrupt-nat.json"
            corrupt_json = json.dumps({"workspaces": "corrupt", "seenMilestones": "corrupt"})
            corrupt_state_py.write_text(corrupt_json, encoding="utf-8")
            corrupt_state_nat.write_text(corrupt_json, encoding="utf-8")
            stop_payload = json.dumps({"conversationId": None, "terminationReason": "ERROR", "error": {"code": 500}})
            p_st, _ = self._assert_parity(
                "milestone",
                ["--harness", "cli", "--event", "Stop", "--cwd", str(root), "--config", str(cfg), "--state", "__STATE__"],
                root,
                stdin_text=stop_payload,
                expected_rc=0,
                state_pair=(corrupt_state_py, corrupt_state_nat),
            )
            self.assertEqual(json.loads(p_st.stdout)["kind"], "stuck")


if __name__ == "__main__":
    unittest.main()
