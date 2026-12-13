# Decisions

Decisions about how Agent Spaces should work, as Andriy (the project's owner) made them.
Each one says what was decided and why. Not everything here is built yet.

## 2026-12-13: The current task, its list, and who says it is done

**Decided.**
- **Current task** replaces the goal. It has a required field: **acceptance criteria**. People
  view and edit it easily.
- **The coordinator's list**, like "manage todos" in VS Code Copilot: plain items, each not
  started, in progress or done. It runs on trust: the server checks nothing. The coordinator always
  sees the manifest's rules, so it knows what may and may not be done.
- **Proposing that the task is done:** in a hierarchy space the coordinator proposes it; in a
  council (parliament) space it goes to a vote.
- **Deciding it:** only the space's owners mark the task done (achieved), or request changes.

**How it looks** (approved mockups, in the dashboard's own design system):
[working](mockups/current-task-working.png), [proposed done](mockups/current-task-proposed-done.png).
At the top of the chat: the current task, its "done when" line and the list. Done items: a green
check, struck through. In progress: the spinner, in bold. These two looks are frozen: don't change
them. Not started: a thin light circle, 1 px (option G, [mockup](mockups/not-started-G.png)). When the coordinator proposes the task done, a card under the list
says so, with a button to review it.

**Status.** Not built yet.

## 2026-12-13: One preset, Software development, chosen when a space starts

**Decided.**
- For now there is one preset: **Software development**. The four current ones (Full autonomy,
  Careful, Prototype, Research) go. Other kinds of work will get presets of their own later.
- The level of autonomy is a setting of that preset, not a preset of its own.
- The preset is chosen when the space is created. After that, the manifest is edited only by the
  coordinator or the space's owner.

**Status.** Not built yet.

## 2026-12-13: Code workflow settings belong to the GitHub connection

**Decided.** Settings such as "CI must pass" (`require_checks`), and those for reviews and merging
(`reviews_required`, `merge_by`), are the GitHub connection's settings only, not the space's. They
are set in the GitHub connection and exist only while a space has one. A space without GitHub
(scientific work, say) doesn't have them at all.

**Why.** Reviews, merges and CI are specific to software engineering. The space's core has to stay
general, so that it fits any kind of work.

**Status.** Not built yet.
