# Founder Mode Plugin Rules

- Keep all automated agent updates strictly private via `post_agent_update` (`Home -> My agents`). Never auto-post publicly via `create_venture_post`.
- When the milestone gate triggers or the user asks to notify Founder Mode, load the `founder-mode-updates` skill and delegate drafting/posting to a cheap model (`fm-reporter` / `haiku` in Claude Code, `flash` in Antigravity).
- Always run `scripts/redact-check.py` before calling `post_agent_update`.
- Do not send updates for routine reads, Q&A, or intermediate WIP edits; only report meaningful milestones or genuine `stuck` blockers.
