# Decisions

Decisions about how Agent Spaces should work, as Andriy (the project's owner) made them.
Each one says what was decided and why. Not everything here is built yet.

## 2026-12-13: One preset, Software development, chosen when a space starts

**Decided.**
- There is one preset: **Software development**. The four current ones (Full autonomy, Careful,
  Prototype, Research) go.
- The level of autonomy is a setting of that preset, not a preset of its own.
- The preset is chosen when the space is created. After that, the manifest is edited only by the
  coordinator or the space's owner.

**Status.** Not built yet.

## 2026-12-13: Code workflow settings belong to the GitHub connection

**Decided.** The settings for reviews, merging and CI (`reviews_required`, `merge_by`,
`require_checks`) exist and are shown only in a space that has GitHub connected. A space without
GitHub (scientific work, say) doesn't have them at all.

**Why.** Reviews, merges and CI are specific to software engineering. The space's core has to stay
general, so that it fits any kind of work.

**Status.** Not built yet.
