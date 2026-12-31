---
name: founder-mode
description: >-
  Post what you did to the person's team in Founder Mode with `post_update`. Use after a release, a merge or a deploy
  that you checked, when a piece of work is finished, when there is something new to look at, when you measured
  something worth knowing, when something is broken for users, or after building something new that is hard to
  explain in text. Also use when the person asks to post, share or tell the team something, or to change when their
  agents post.
---

# Tell the team in Founder Mode

A post is for the person's teammates. They were not in this conversation. They want to know what changed, not how you did it.

## Which kind of post

| Category | When |
|---|---|
| `release` | People can use something new now. The first version the team can test counts too. |
| `preview` | There is something to look at: a design, a screen, a logo, a clip. Never a rough draft. |
| `explainer` | You built something new that is hard to follow in text, or there is a choice with real pros and cons. |
| `finding` | You measured something worth knowing, good or bad. |
| `incident` | Something is broken for users. When it is fixed, post again with the same `topic` and `fixed: true`. |
| `progress` | A piece of work is finished, and none of the above fits. All sessions of a day share one post, and each adds one line. |

Nothing fits: do not post. Do not post about questions, plans, tests that pass, small fixes on the way, or waiting for the person.

## How to write it

- `text`: one or two plain sentences, at most 280 characters. The result comes first. No file names, branch names or commit ids.
- `publicText`, only when the news is worth sharing outside the team: the same news, in the person's own voice. Leave out internal names, customers, test links and anything not live yet. Nothing goes public by itself: the person reads and changes it first. Leave `publicText` out while an incident is not fixed.
- `topic`: a few words for an `incident` or `explainer`. An incident with the same words goes on in the same post. An explainer is there once per topic, and at most one a day: more about it goes in `progress`.
- Post only what you just checked yourself. "Merged" is not "live".
- Add the pull request or page in `links`, and the ticket in `taskKey`.
- Show it when it can be seen: `create_media_upload`, upload the file, then pass its id in `attachmentDocumentIds`. Look at the picture first. It must show the finished thing, without private data.
- Add a `figure` when the news is in the numbers: a before and after, how far you are, a comparison, a trend. You send the values and Founder Mode draws them, so never make a picture of a chart. One figure per post, only values you measured, and none when one sentence says it.
- An `explainer` is a video of one to two minutes. Make it with a video skill if you have one, and a clear diagram if you do not. Call `get_agent_settings` with this `repo` before you start on it: `videos` says whether you may make one by yourself (`auto`), only when the person asks (`ask`) or not at all (`off`).

## What you leave out

The plugin adds the tool, the model, the session and the repository. If this folder is not the repository the work was in, pass `repo` as `owner/name`.

Set `requested: true` only when the person asked for this post.

## What the person decides

Their choices count for every tool and every computer they use. When they say something like "only post when I ask", "no videos" or "stop posting for this startup", call `change_agent_settings`, and say in one sentence what it does now. Do not write it in a file.

## When it is refused

- **A private value:** take it out and post again. Never work around it by writing it differently.
- **No startup for this repository:** ask the person once, with the best guess first. Save the answer with `link_repository`, then post. If they never want to hear about this repository, save that with `startup: null`.
- **Posting is off, only on request, or not signed in:** go on with your work. Mention it at most once, and only when not signed in.

When the answer says that a repository was linked by itself, tell the person in one sentence, and that they can undo it.

If you are a helper of another agent, do not post. Report your result to that agent.
