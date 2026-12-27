#!/usr/bin/env python3
"""Health check for Founder Mode Agent Plugin.

Verifies manifests & version parity, ~/.foundermode/config.json, repo->startup
mapping, MCP endpoint connectivity & OAuth/PAT readiness, harness hook wiring,
and optional explainer video toolchain. Zero third-party dependencies.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


MCP_URL = "https://api.foundermode.network/mcp"
OAUTH_METADATA_URL = "https://api.foundermode.network/.well-known/oauth-protected-resource"
PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def load_json(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def check_manifests() -> Dict[str, Any]:
    required_files = [
        "plugin.json",
        ".claude-plugin/plugin.json",
        ".claude-plugin/marketplace.json",
        "mcp.json",
        "mcp_config.json",
        "hooks.json",
        "hooks/hooks.json",
    ]
    missing: List[str] = []
    invalid: List[str] = []
    versions: Dict[str, Optional[str]] = {}

    for rel in required_files:
        path = PLUGIN_ROOT / rel
        if not path.is_file():
            missing.append(rel)
            continue
        parsed = load_json(path)
        if parsed is None:
            invalid.append(rel)
            continue
        if rel == "plugin.json":
            versions[rel] = parsed.get("version")
        elif rel == ".claude-plugin/plugin.json":
            versions[rel] = parsed.get("version")
        elif rel == ".claude-plugin/marketplace.json":
            plugins = parsed.get("plugins") or []
            versions[rel] = plugins[0].get("version") if plugins and isinstance(plugins[0], dict) else None

    cargo_toml = PLUGIN_ROOT / "native" / "foundermode-gate" / "Cargo.toml"
    if cargo_toml.is_file():
        m = re.search(r'^version\s*=\s*"([^"]+)"', cargo_toml.read_text(encoding="utf-8"), re.M)
        versions["native/foundermode-gate/Cargo.toml"] = m.group(1) if m else None

    unique_versions = {v for v in versions.values() if v}
    version_mismatch = len(unique_versions) > 1
    ok = not missing and not invalid and not version_mismatch
    detail_parts = []
    if missing:
        detail_parts.append(f"missing: {', '.join(missing)}")
    if invalid:
        detail_parts.append(f"invalid JSON: {', '.join(invalid)}")
    if version_mismatch:
        detail_parts.append(f"version mismatch: {versions}")

    version = next(iter(unique_versions), "unknown")
    return {
        "name": "manifests",
        "status": "pass" if ok else "fail",
        "version": version,
        "detail": f"v{version} ({len(required_files)} manifests valid)" if ok else "; ".join(detail_parts),
    }


def detect_repo(cwd: Path) -> Optional[str]:
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],
            cwd=str(cwd),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1.5,
            check=False,
        )
        if proc.returncode != 0:
            return None
        url = proc.stdout.strip()
        for pat in (
            r"^git@[^:]+:([^/]+/[^/]+?)(?:\.git)?$",
            r"^ssh://git@[^/]+/([^/]+/[^/]+?)(?:\.git)?$",
            r"^https?://[^/]+/([^/]+/[^/]+?)(?:\.git)?$",
        ):
            m = re.match(pat, url)
            if m:
                return m.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def check_config(config_path: Path, cwd: Path) -> Dict[str, Any]:
    if not config_path.is_file():
        return {
            "name": "config",
            "status": "warn",
            "path": str(config_path),
            "detail": f"Not initialized yet ({config_path}). Run scripts/install.sh to initialize.",
            "repoMapped": False,
        }
    cfg = load_json(config_path)
    if cfg is None:
        return {
            "name": "config",
            "status": "fail",
            "path": str(config_path),
            "detail": f"Invalid JSON in {config_path}",
            "repoMapped": False,
        }
    mode = cfg.get("mode", "milestones")
    if mode not in ("milestones", "stuck_only", "manual"):
        return {
            "name": "config",
            "status": "fail",
            "path": str(config_path),
            "detail": f"Unsupported mode '{mode}' (expected milestones | stuck_only | manual)",
            "repoMapped": False,
        }
    mapping = cfg.get("repoToVenture") or {}
    repo = detect_repo(cwd)
    mapped = False
    if repo and isinstance(mapping, dict):
        mapped = any(k.lower() == repo.lower() for k in mapping if isinstance(k, str))
    return {
        "name": "config",
        "status": "pass",
        "path": str(config_path),
        "mode": mode,
        "mappedReposCount": len(mapping) if isinstance(mapping, dict) else 0,
        "currentRepo": repo,
        "repoMapped": mapped,
        "detail": (
            f"mode={mode}, {len(mapping)} repo mapping(s)"
            + (f", current repo '{repo}' {'mapped' if mapped else 'not mapped yet'}" if repo else "")
        ),
    }


def check_mcp_and_auth(offline: bool) -> Dict[str, Any]:
    pat = os.environ.get("FOUNDERMODE_API_KEY") or os.environ.get("FOUNDERMODE_PAT") or ""
    has_pat = pat.startswith("fmc_") and len(pat) >= 20

    if offline:
        return {
            "name": "mcp",
            "status": "pass",
            "endpoint": MCP_URL,
            "authMode": "pat_env" if has_pat else "oauth_2_1_unverified_offline",
            "detail": f"Offline mode — skipped network probe ({'PAT detected in env' if has_pat else 'OAuth 2.1 configured'})",
        }

    # Probe OAuth metadata or MCP endpoint (401 with WWW-Authenticate is healthy OAuth challenge!)
    probe_status: Optional[int] = None
    oauth_challenge = False
    error_msg: Optional[str] = None
    headers = {"User-Agent": "foundermode-plugin-doctor/0.1.0", "Accept": "application/json"}
    if has_pat:
        headers["Authorization"] = f"Bearer {pat}"

    req = urllib.request.Request(OAUTH_METADATA_URL, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=3.0) as resp:
            probe_status = resp.status
    except urllib.error.HTTPError as err:
        probe_status = err.code
        oauth_challenge = bool(err.headers.get("WWW-Authenticate"))
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        error_msg = str(err)

    if error_msg:
        return {
            "name": "mcp",
            "status": "warn",
            "endpoint": MCP_URL,
            "authMode": "pat_env" if has_pat else "oauth_2_1",
            "detail": f"Could not reach {MCP_URL}: {error_msg}",
        }

    if probe_status and (200 <= probe_status < 400 or probe_status in (401, 405)):
        return {
            "name": "mcp",
            "status": "pass",
            "endpoint": MCP_URL,
            "httpStatus": probe_status,
            "authMode": "pat_env" if has_pat else ("oauth_2_1" if (probe_status == 200 or oauth_challenge) else "unknown"),
            "detail": f"Reachable (HTTP {probe_status}); auth={'fmc_ PAT in env' if has_pat else 'OAuth 2.1 ready'}",
        }

    return {
        "name": "mcp",
        "status": "warn",
        "endpoint": MCP_URL,
        "httpStatus": probe_status,
        "detail": f"Unexpected HTTP {probe_status} from {OAUTH_METADATA_URL}",
    }


def check_hooks_and_harnesses() -> Dict[str, Any]:
    home = Path.home()
    antigravity_link = home / ".gemini" / "config" / "plugins" / "foundermode"
    claude_local = home / ".claude" / "plugins" / "local" / "foundermode"
    codex_skill = home / ".codex" / "skills" / "founder-mode-updates"
    cursor_skill = home / ".cursor" / "skills" / "founder-mode-updates"
    t3_env_file = Path(
        os.environ.get("FOUNDERMODE_T3_ENV_ID_FILE") or (home / ".t3" / "userdata" / "environment-id")
    ).expanduser()

    native_bin = PLUGIN_ROOT / "bin" / "foundermode-gate"
    native_version: Optional[str] = None
    if native_bin.is_file() and os.access(native_bin, os.X_OK):
        try:
            proc = subprocess.run(
                [str(native_bin), "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                native_version = proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            native_version = None

    wired = {
        "antigravity": antigravity_link.exists(),
        "claudeCode": claude_local.exists() or (home / ".claude" / "plugins" / "installed_plugins.json").exists(),
        "codex": codex_skill.exists(),
        "cursor": cursor_skill.exists(),
        "t3EnvironmentId": t3_env_file.is_file(),
        "t3ThreadActive": bool(os.environ.get("T3CODE_THREAD_ID")),
        "nativeGate": native_version is not None,
    }

    scripts_ok = all(
        (PLUGIN_ROOT / "scripts" / name).is_file()
        for name in ("session-context.sh", "milestone-gate.py", "redact-check.py", "doctor.py", "install.sh")
    )
    active_harnesses = [k for k in ("antigravity", "claudeCode", "codex", "cursor") if wired[k]]
    status = "pass" if scripts_ok else "fail"
    gate_label = f"native ({native_version})" if native_version else "python3 -S fallback"
    detail = (
        f"scripts ok; gate: {gate_label}; wired harnesses: {', '.join(active_harnesses) if active_harnesses else 'none yet (run scripts/install.sh)'}; "
        f"T3 env-id: {'present' if wired['t3EnvironmentId'] else 'not found'}"
    )
    return {
        "name": "hooks_and_harnesses",
        "status": status,
        "wired": wired,
        "detail": detail,
    }


def check_video_tools(config_path: Path) -> Dict[str, Any]:
    cfg = load_json(config_path) or {}
    renderer_raw = (
        cfg.get("videoStyle", {}).get("rendererPath")
        if isinstance(cfg.get("videoStyle"), dict)
        else None
    ) or "~/.agents/skills/explainer-video/scripts/render_video.py"
    renderer = Path(renderer_raw).expanduser()
    ffmpeg = shutil.which("ffmpeg")
    chrome = (
        shutil.which("google-chrome")
        or shutil.which("chromium")
        or (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            if Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome").is_file()
            else None
        )
    )
    ready = bool(ffmpeg and chrome and renderer.is_file())
    return {
        "name": "video_tools_optional",
        "status": "pass" if ready else "info",
        "optional": True,
        "ffmpeg": bool(ffmpeg),
        "chrome": bool(chrome),
        "rendererPresent": renderer.is_file(),
        "rendererPath": str(renderer),
        "detail": (
            "ffmpeg + Chrome + explainer-video renderer ready"
            if ready
            else f"optional video tools incomplete (ffmpeg={'ok' if ffmpeg else 'missing'}, "
            f"chrome={'ok' if chrome else 'missing'}, renderer={'ok' if renderer.is_file() else 'missing'})"
        ),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Founder Mode Agent Plugin health check.")
    parser.add_argument("--cwd", default=None, help="Workspace directory to inspect.")
    parser.add_argument("--config", default=None, help="Path to ~/.foundermode/config.json.")
    parser.add_argument("--offline", action="store_true", help="Skip live network checks.")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Output JSON report.")
    args = parser.parse_args()

    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else Path.cwd().resolve()
    config_path = Path(
        args.config or os.environ.get("FOUNDERMODE_CONFIG") or (Path.home() / ".foundermode" / "config.json")
    ).expanduser()

    checks = [
        check_manifests(),
        check_config(config_path, cwd),
        check_mcp_and_auth(args.offline),
        check_hooks_and_harnesses(),
        check_video_tools(config_path),
    ]
    failed = [c for c in checks if c["status"] == "fail"]
    report = {
        "ok": len(failed) == 0,
        "pluginRoot": str(PLUGIN_ROOT),
        "checks": checks,
    }

    if args.as_json:
        sys.stdout.write(json.dumps(report, indent=2) + "\n")
    else:
        icons = {"pass": "PASS", "warn": "WARN", "info": "INFO", "fail": "FAIL"}
        print(f"Founder Mode Plugin Doctor ({PLUGIN_ROOT})")
        for check in checks:
            print(f"  [{icons.get(check['status'], 'INFO')}] {check['name']}: {check['detail']}")
        print(f"Result: {'HEALTHY' if report['ok'] else 'ISSUES FOUND'}")

    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
