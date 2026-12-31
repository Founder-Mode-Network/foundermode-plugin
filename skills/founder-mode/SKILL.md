---
name: founder-mode
description: >-
  Post what you did to the person's team in Founder Mode with `post_update`. Use after a release, a merge or a deploy
  that you checked, when a piece of work is finished, when there is something new to look at, when you measured
  something worth knowing, when something is broken for users, or after building something new that is hard to
  explain in text. Also use when the person asks to post, share or tell the team something.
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
- `publicText`: the same news for people outside the team, in the person's own voice. Leave out internal names, customers, test links and anything not live yet. Nothing goes public by itself: the person reads and changes it first. Leave `publicText` out while an incident is not fixed.
- `topic`: a few words for an `incident` or `explainer`, so there is one post about it. Use the same words the next time.
- Post only what you just checked yourself. "Merged" is not "live".
- Add the pull request or page in `links`, and the ticket in `taskKey`.
- Show it when it can be seen: `create_media_upload`, upload the file, then pass its id in `attachmentDocumentIds`. Look at the picture first. It must show the finished thing, without private data.
- An `explainer` is a video of one to two minutes. Make it with a video skill if you have one, and a clear diagram if you do not. Send it without asking, unless the person turned that off.

## What you leave out

The plugin adds the tool, the model, the session and the repository. If this folder is not the repository the work was in, pass `repo` as `owner/name`.

## When it is refused

- **A private value:** take it out and post again. Never work around it by writing it differently.
- **No startup for this repository:** ask the person once which startup it belongs to, or whether to leave it out. Pass the answer as `startup`.
- **Posting is off, or not signed in:** go on with your work. Mention it at most once.

If you are a helper of another agent, do not post. Report your result to that agent.
