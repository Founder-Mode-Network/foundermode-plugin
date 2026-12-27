---
name: founder-mode-updates
description: >-
  Send concise, redacted private agent updates to Founder Mode (`Home -> My agents`)
  on real milestones or blockers. Covers the triage rubric (skip vs text card vs
  screenshot card vs de-slopped product-tour/ship-update video), deterministic
  session context & redaction scripts, signed media uploads, and cheap-model delegation.
---

# Founder Mode Private Agent Updates

Use this skill when a real engineering milestone completes, when you are genuinely
blocked (`stuck`), or when the milestone gate (`scripts/milestone-gate.py`) recommends
sending an update.

## Non-Negotiable Privacy Rule

- **ONLY** post via `post_agent_update`. Every update goes privately to the founder's
  `Home -> My agents` inbox.
- **NEVER** auto-call `create_venture_post` or publish anything publicly to the
  Founder Mode Network. Founders decide themselves when to tap **Post it** in the app.
- **ALWAYS** run `scripts/redact-check.py` before calling `post_agent_update`. Never
  leak `.env` secrets, API keys, private IPs, staging URLs, or personal PII.

## Triage Rubric (Do Not Spam!)

| Tier | When to use | Format |
| :--- | :--- | :--- |
| **Skip (do not post)** | Routine Q&A, file exploration, small WIP edits, intermediate test runs, anything already reported. | Send nothing (0 tokens). |
| **2-sentence text card** (`text_card`) | PR ready for review (non-UI), PR merged (`merged`), meaningful backend push/commit (`done`), task completed, or **stuck** (`stuck` — triggers a push alert!). | `post_agent_update` with `text` <= 280 chars (1–2 plain sentences) + optional `https://` `link` + `session`/`repo`/`taskKey`. |
| **Screenshot card** (`screenshot_card`) | UI / Apple app / web milestone where one clean screenshot proves the result. | Upload via `create_agent_media_upload` (`PUT` PNG/JPEG/WebP <= 10 MB) and pass `pictureDocumentId` (or public `pictureUrl`) to `post_agent_update`. |
| **Explainer video** (`explainer_video`) | Major shipped feature, multi-screen UX flow, or release (`released`) when `videoStyle.enabled` is `true` in `~/.foundermode/config.json`. | Render a de-slopped **`product-tour`** (founder walkthrough/proposal) or **`ship-update`** (daily before/after summary) clip using the `explainer-video` skill (`tts: auto` -> Qwen3-TTS 1.7B MLX on >= 24 GB Apple Silicon, Kyutai Pocket TTS `alba` on <= 16 GB / CPU; zero ALL CAPS eyebrows, zero neon glassmorphism/confetti). Upload the MP4 (<= 25 MB) via `create_agent_media_upload` and pass `videoDocumentId` to `post_agent_update`. |

### Using `kind` Correctly

- `ready_for_review`: PR or build is ready for the founder to inspect.
- `merged`: PR or branch is merged into main.
- `released`: Version, tag, or deploy is live.
- `done`: Meaningful non-PR milestone or task completed.
- `stuck`: You are genuinely blocked and need a decision or credentials from the founder. **Only `stuck` sends a push notification** — state the exact blocker and what you need in 1–2 plain sentences.

## Cheap-Model Delegation (Zero Flagship Token Waste)

Never burn Opus or Pro flagship tokens drafting status cards:

- **Claude Code**: Invoke the bundled `fm-reporter` subagent (`model: haiku`) and pass it the milestone summary + working directory.
- **Antigravity**: Invoke a subagent with `Model: "flash"` (or `"flash_lite"`) to collect context, draft the <=280-char text, run redaction, and call `post_agent_update`.
- **Other harnesses**: Keep drafting to a single terse tool turn using the deterministic scripts below.

## Step-by-Step Workflow

1. **Collect deterministic context (0 tokens):**
   ```bash
   ./scripts/session-context.sh --cwd "<workspace>" --check-gh
   ```
   Returns `harness`, `t3ThreadId`, `t3EnvironmentId`, `t3DeepLink`, `repo`, `branch`, `prUrl`, `recentCommits`, `changedFilesCount`, `taskKeysFound`, `startupMapping`, and `pluginVersion`.

2. **Read task context when a task key exists:**
   - If the prompt or `taskKeysFound` includes a key like `FOU-12`, call `get_task({ taskKey: "FOU-12" })` (much smaller than pulling the entire roadmap with `get_planning`).

3. **Resolve startup:**
   - Pass `repo` directly to `post_agent_update` (the backend auto-resolves the user's team project from its linked GitHub repo) or pass `ventureType` + `ventureId` from `startupMapping` / `get_my_projects`.

4. **Draft the update (<= 280 chars):**
   - Plain English, 1–2 sentences, concrete outcome first ("Opened PR #42 adding OAuth scopes for MCP tools; all 18 unit tests pass.").
   - No markdown headings, no raw stack traces, no file dumps.
   - Pass `https://` PR/release URLs in `link`. Pass `t3code://` deep links only inside `session.deepLink` (never in `link`).

5. **Run deterministic redaction check (required):**
   ```bash
   python3 ./scripts/redact-check.py --text "<draft text and link>"
   ```
   - Exit `0`: safe to send.
   - Exit `2`: blocked — rewrite or run `--sanitize` and re-check until exit `0`.

6. **Upload optional local screenshot / video:**
   - Call `create_agent_media_upload({ filename, mimeType, fileSizeBytes })` -> `PUT` the local file to the returned `uploadUrl` with the returned `headers` -> pass `pictureDocumentId` or `videoDocumentId` into `post_agent_update`.

7. **Post privately:**
   Call `post_agent_update({ repo?, ventureType?, ventureId?, kind, text, link?, taskKey?, session?, pictureDocumentId?, videoDocumentId? })`.
   If an explicit task key (e.g. `FOU-12`) was completed, optionally update its status with `update_task`.
