# FounderCode Contract Reference (Shipped in PR #288)

The **Founder Mode Agent Plugin** integrates with `https://api.foundermode.network/mcp` using the tools implemented in `FounderCode` PR #288 (zero new database tables or migrations).

## 1. `get_task` (`planning.tools.ts`)
- **Parameters:** `{ projectId?: number, taskKey: /^[A-Z0-9]{1,8}-[1-9]\d*$/ }`
- When `projectId` is omitted, resolves uniquely across startups the caller is on the team of.
- Returns task details (`id`, `key`, `title`, `description`, `status`, `priority`, `initiativeId`, `initiativeTitle`, `category`) plus visible linked `sourcePost` context when present.

## 2. `create_agent_media_upload` (`agent-update.tools.ts`)
- **Parameters:** `{ filename: string, mimeType: "image/png" | "image/jpeg" | "image/webp" | "video/mp4", fileSize: number }`
- Limits: 10 MB for images, 25 MB for MP4 videos.
- Returns `{ documentId, uploadUrl, method: "PUT", headers: { "Content-Type": ... }, expiresInSeconds }`.
- Private agent videos are marked `moderationProvider = "agent-private-media"` and blocked from attaching to public posts. Abandoned pending uploads older than 1 hour are automatically reclaimed on the next upload request.

## 3. `post_agent_update` (`agent-update.tools.ts`)
- **Parameters:**
  - `ventureType?: "idea" | "project"` (default `"project"`)
  - `ventureId?: number` (optional when `repo` uniquely resolves an active team project)
  - `repo?: string` (`owner/name`, matches `venture_resource.repo_full_name` or normalized GitHub URL)
  - `kind`: `"ready_for_review" | "merged" | "stuck" | "released" | "done"`
  - `text`: 1–280 chars
  - `link?: string` (strict `https:` URL, no whitespace/control chars)
  - `pictureUrl?: string` (public `https:` image URL)
  - `pictureDocumentId?: number` / `videoDocumentId?: number` (owned document from `create_agent_media_upload`)
  - `videoUrl?: string` (strict `https:` MP4 URL)
  - `taskKey?: string` (`/^[A-Z0-9]{1,8}-[1-9]\d*$/`)
  - `session?: { harness, threadId?, environmentId?, deepLink? }` (`deepLink` validated strictly against `t3code://threads/<envId>/<threadId>` or `t3code://new?...`)
- Burst-merging is skipped whenever media (`picture`, `video`, `videoUrl`), `taskKey`, or `session` (`deepLink`/`threadId`) differs.

## 4. Apple & Web UI
- **`Home → My agents` (`AgentUpdateRow.swift`):** T3 Code brand mark, `"Open in T3"` action button (gated via `InstalledApps.canOpen`), clickable `FOU-12` tag, and lazy tap-to-play `VideoCard` (`https` only).
- **Tasks (`CodingToolHandoff.swift`):** Quiet `"Open in T3 Code"` handoff + tool switcher (T3 Code, Claude Code, Codex on macOS; T3 Code + Copy prompt on iOS).
- **Onboarding:** T3 Code setup steps on `ConnectAgentScreen.swift` and `/mcp`.
