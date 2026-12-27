# Founder Mode Agent Plugin

Keep founders in the loop **privately** from any coding agent — **Claude Code**, **Antigravity**, **Codex**, **Cursor**, and **T3 Code** — with zero-token milestone gating, deterministic secret redaction, and cheap-model status drafting.

All updates go exclusively to the founder's private **`Home → My agents`** inbox via `https://api.foundermode.network/mcp` (`post_agent_update`). Nothing is ever auto-posted publicly to the Network.

---

## Quick Start

```bash
git clone https://github.com/Founder-Mode-Network/foundermode-plugin.git
cd foundermode-plugin
./scripts/install.sh
```

Or install directly in Claude Code via the marketplace:

```bash
claude plugin marketplace add Founder-Mode-Network/foundermode-plugin
claude plugin install foundermode@foundermode-plugins
```

Verify your setup anytime:

```bash
python3 ./scripts/doctor.py
```

---

## Architecture

1. **Cross-Harness Manifests (Single Source of Truth)**
   - `plugin.json` — Agent Plugins 1.0 / Antigravity / Codex / Cursor root manifest
   - `.claude-plugin/plugin.json` + `.claude-plugin/marketplace.json` — Claude Code plugin & auto-updating marketplace
   - `mcp.json` & `mcp_config.json` — Remote Streamable HTTP MCP server (`https://api.foundermode.network/mcp`)
   - `hooks.json` (Antigravity/Codex root) & `hooks/hooks.json` (Claude Code) — Lightweight lifecycle hooks
   - `config.example.json` — Schema for `~/.foundermode/config.json`

2. **Deterministic Zero-Token Gate (`native/foundermode-gate/` + `scripts/` Python 3 stdlib fallback)**
   - `native/foundermode-gate/` — Single ~1.3 MB Rust binary unifying `milestone`, `redact`, and `context` (~3 ms boring turns, ~10 ms session context, advisory `flock` locking, direct `.git/` reads). Downloaded with SHA-256 verification by `./scripts/install.sh` (or built locally via `--build-native`); **external users never need a compiler** and hooks automatically fall back to the optimized `python3 -S` scripts when no native binary is present.
   - `scripts/session-context.sh` — Collects `{ harness, t3ThreadId, t3EnvironmentId, t3DeepLink, repo, branch, prUrl, recentCommits, changedFilesCount, taskKeysFound, startupMapping, pluginVersion }` (dispatches to `bin/foundermode-gate context` with Python fallback).
   - `scripts/milestone-gate.py` — Zero-dep Stage 1 gate fallback for `PostToolUse` + `Stop`. Respects `mode` (`milestones` | `stuck_only` | `manual`), deduplicates repeat triggers via `~/.foundermode/state.json`, skips boring turns with 0 tokens, and outputs a structured recommendation (`skip` | `text_card` | `screenshot_card` | `explainer_video`) when a real milestone occurs.
   - `scripts/redact-check.py` — Blocks `.env` secrets, API keys (`fmc_`, `sk-`, `ghp_`, AWS, JWT, private keys), private IPs, staging URLs, and PII before any update is posted.
   - `scripts/doctor.py` — Checks manifests, config, native gate status, repo→startup mapping, MCP connectivity, harness wiring, and optional video toolchain.
   - `scripts/install.sh` — 1-command cross-harness symlink installer/updater with SHA-256-verified prebuilt gate download and automatic Python fallback.

3. **Skills & Cheap-Model Subagent**
   - `skills/founder-mode-updates/SKILL.md` — Triage rubric, redaction workflow, privacy guardrails, and cheap-model delegation guide.
   - `agents/fm-reporter.md` — Claude Code subagent pinned to `model: haiku` so flagship Opus sessions never spend expensive tokens drafting 2-sentence status cards.
   - `rules/AGENTS.md` — Compact cross-harness guardrail rule.

4. **Backend / Apple App Contract Delta**
   - See [docs/foundercode-contract-delta.md](./docs/foundercode-contract-delta.md) for the exact optional fields (`session`, `repo`, `taskKey`, `videoUrl`), `get_task` MCP tool, and `"Open in T3"` action button in `AgentUpdateRow`.

---

## Configuration (`~/.foundermode/config.json`)

```json
{
  "schemaVersion": 1,
  "mode": "milestones",
  "videoStyle": {
    "enabled": true,
    "defaultFormat": "product-tour",
    "dailyFormat": "ship-update",
    "theme": "dark",
    "tts": "auto",
    "voice": "alba",
    "maxDurationSeconds": 60,
    "rendererPath": "~/.agents/skills/explainer-video/scripts/render_video.py"
  },
  "repoToVenture": {
    "Founder-Mode-Network/FounderCode": {
      "ventureType": "project",
      "ventureId": 1,
      "ventureName": "Founder Mode",
      "taskKeyPrefix": "FOU"
    }
  }
}
```

Modes:
- `"milestones"` (default): Trigger on PRs, merges, pushes, releases, significant commits, task keys, and blockers.
- `"stuck_only"`: Stay silent except when blocked (`stuck`).
- `"manual"`: Never auto-trigger on hooks; post only when explicitly asked.

---

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
