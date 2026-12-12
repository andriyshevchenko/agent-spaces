# Decisions

Decisions about how Agent Spaces should work, as Andriy (the project's owner) made them.
Each one says what was decided and why. Not everything here is built yet.

## 2026-12-13: Code workflow settings belong to the GitHub connection

**Decided.** The settings for reviews, merging and CI (`reviews_required`, `merge_by`,
`require_checks`) exist and are shown only in a space that has GitHub connected. A space without
GitHub (scientific work, say) doesn't have them at all.

**Why.** Reviews, merges and CI are specific to software engineering. The space's core has to stay
general, so that it fits any kind of work.

**Status.** Not built yet.
