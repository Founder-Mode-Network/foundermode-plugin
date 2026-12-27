# FounderCode Contract Delta (Backend + Apple App)

The **Founder Mode Agent Plugin MVP** works today against the live MCP endpoint (`https://api.foundermode.network/mcp`) using the existing `post_agent_update`, `get_my_projects`, `get_planning`, and `update_task` tools.

To unlock full T3 Code one-tap resume, targeted single-task lookups, and native explainer video cards, the following small, backward-compatible deltas are needed in `FounderCode`.

---

## 1. Backend MCP: Add `get_task` Tool

**File:** `apps/backend/src/integrations/mcp/tools/planning.tools.ts`

### Why
Currently, `get_planning({ projectId })` returns every initiative, category, and task in the project. When an agent touches `FOU-12` (detected deterministically by `scripts/session-context.sh`), fetching a single task avoids bloating the context window.

### Proposed Schema
```ts
@Tool({
  name: "get_task",
  description:
    "Fetch a single planning task by its human-readable taskKey (e.g. 'FOU-12'), including its initiative, category, status, and description.",
  parameters: z.object({
    projectId: z.number().int().positive().describe("Numeric project ID"),
    taskKey: z.string().regex(/^[A-Z]{2,6}-\d+$/).describe("Human-readable task key, e.g. FOU-12"),
  }),
})
```

### Return Shape
```json
{
  "projectId": 1,
  "task": {
    "id": "123",
    "key": "FOU-12",
    "title": "...",
    "status": "in_progress",
    "initiativeId": "45",
    "initiativeTitle": "...",
    "category": "Agents"
  }
}
```

---

## 2. Backend MCP & Types: Extend `post_agent_update` With Optional Metadata

**Files:**
- `packages/types/src/agent-update.ts`
- `apps/backend/src/integrations/mcp/tools/agent-update.tools.ts`
- `apps/backend/src/modules/notification/agent-update.service.ts`
- `apps/backend/src/modules/notification/agent-update.repository.ts`

### Why
Today `post_agent_update` only accepts `ventureType`, `ventureId`, `kind`, `text`, `link` (strictly `https:`), and `pictureUrl`. Because `link` enforces `https:`, agents cannot attach a `t3code://threads/<environmentId>/<threadId>` deep link, repository identifier, task key, or explainer video clip.

### Proposed Optional Parameters on `postAgentUpdateSchema`
All new fields are optional so existing clients remain 100% compatible:

```ts
const t3DeepLink = z
  .string()
  .max(512)
  .refine(
    (value) => /^t3code:\/\/(?:threads\/[A-Za-z0-9_-]+\/[A-Za-z0-9_-]+|new\?[^\s]+)$/.test(value),
    "Use a valid t3code:// deep link",
  );

const agentSessionSchema = z.object({
  harness: z.enum(["claude-code", "antigravity", "codex", "cursor", "t3-code", "unknown"]),
  threadId: z.string().max(128).optional(),
  environmentId: z.string().max(128).optional(),
  deepLink: t3DeepLink.optional(),
});

// Added to postAgentUpdateSchema:
session: agentSessionSchema.optional().describe("Agent session metadata for one-tap resume (e.g. T3 Code thread)"),
repo: z.string().regex(/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/).max(200).optional().describe("GitHub owner/name"),
taskKey: z.string().regex(/^[A-Z]{2,6}-\d+$/).optional().describe("Related Founder Mode planning task key"),
videoUrl: httpsLink.optional().describe("Public https link to a short MP4 explainer video"),
```

### Storage & Burst Merging (`agent-update.service.ts`)
- Persist `session`, `repo`, `taskKey`, and `videoUrl` inside `notification.metadata` (`AgentUpdateContent`) — **no database migration required** since `notification.metadata` is already `jsonb`.
- Do not burst-merge two updates if either attaches a `picture` or `videoUrl` (same rule already used for `picture`).
- Expose `session`, `repo`, `taskKey`, and `videoUrl` on `AgentUpdateDto` in `packages/types/src/agent-update.ts` and `AgentUpdateService.toDto()`.

---

## 3. Apple App: `"Open in T3"` Action Button in `AgentUpdateRow`

**Files:**
- `apps/apple/Packages/FMModels/Sources/Models/AgentUpdate.swift`
- `apps/apple/Packages/FMFeatures/Sources/Features/Agents/AgentUpdateRow.swift`
- (Regenerate OpenAPI client types in `FMServices` after backend schema update)

### Model Addition (`AgentUpdate.swift`)
```swift
public struct Session: Equatable, Decodable, Sendable {
    public let harness: String
    public let threadId: String?
    public let environmentId: String?
    public let deepLink: URL?
}

// Optional properties on AgentUpdate:
public let session: Session?
public let repo: String?
public let taskKey: String?
public let videoUrl: URL?
```

### UI Action (`AgentUpdateRow.swift`)
In `AgentUpdateRow.actions` (alongside `link` and `"Post it"`):
- Validate `update.session?.deepLink?.scheme == "t3code"`.
- Render a secondary action button:
  ```swift
  if let t3URL = update.session?.deepLink, t3URL.scheme == "t3code" {
      Button { openURL(t3URL) } label: {
          label("Open in T3", systemImage: "terminal")
      }
      .buttonStyle(.plain)
      .accessibilityHint("Resumes this agent thread in T3 Code")
      .accessibilityIdentifier("agents.open-t3-\(update.id)")
  }
  ```
- On macOS, `openURL(t3URL)` opens the exact T3 Code thread immediately. On iOS, gate visibility behind `#if os(macOS)` (or `UIApplication.shared.canOpenURL(t3URL)` with `t3code` in `LSApplicationQueriesSchemes`) so iOS users never see a dead button.
- Optionally show a `taskKey` pill (e.g. `FOU-12`) that navigates directly to the Planning task, and an inline video player thumbnail when `videoUrl != nil`.

---

## Rollout Order
1. **Now (Zero backend changes):** Ship `foundermode-plugin` v0.1.0 against existing `post_agent_update`.
2. **Backend PR:** Add `get_task` + optional `session`/`repo`/`taskKey`/`videoUrl` on `post_agent_update` (JSONB metadata, no DB migration).
3. **Apple PR:** Decode optional fields in `AgentUpdate` and add `"Open in T3"` button in `AgentUpdateRow`.
4. **Plugin v0.2.0:** Pass `session`, `repo`, `taskKey`, and `videoUrl` automatically from `session-context.sh` into `post_agent_update`.
