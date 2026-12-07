# Backlog

Work that was deferred on purpose. Newest first.

## Deferred from sprint 2

- **Codex acceptance run** (sprint 2, step 14, items 2 and 5; deferred by the developer on
  2026-12-07). Install and log in to the Codex CLI, then in the test project: `es setup codex`,
  trust the brain hooks with `/hooks`, `ES_HOOK_DEBUG=1 es cx`. Check that the session starts with
  the standing instructions and the last handoff, that `node_card` shows the notes and mistakes of
  the Claude session, and that a patch on a red-flagged function is denied and passes once after
  `es approve`. Compare the captured `apply_patch` payload with `hooks/codex.py:parse_patch`
  (the patch format is not documented) and save a sanitized copy under
  `tests/fixtures/payloads/`. Record the result in `docs/test-runs/sprint-2.md`.
- **Real blocked stop in Claude Code.** In the first real session the agent ran the review before
  stopping, so the block path was only covered by tests. Check it once by asking the agent to stop
  right after an edit, without a review.
