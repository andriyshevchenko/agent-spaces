# Decisions

Decisions about how Agent Spaces should work, as Andriy (the project's owner) made them.
Each one says what was decided and why. Not everything here is built yet.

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
