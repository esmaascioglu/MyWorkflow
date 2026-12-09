# Changelog

## 0.1.0 (2026-12-08)

The first version: a local brain for Claude Code and Codex on Python repositories.

### Graph and guard (sprint 1)

- `es init`, `es index`: a code graph parsed with `ast` (modules, classes, functions, methods;
  imports, calls, inheritance, references), with snapshots and full history per branch.
- `es why`, `es impact`, `es history`, `es status`.
- Flags (`red`, `orange`, `watch`), path rules, `es check` and the pre-commit hook.
- The skeleton vault and FTS5 keyword search.
- Claude Code pre-edit and post-edit gates through `es cc`; hooks fail open and stay under 200 ms
  at the 95th percentile.

### Memory, review and Codex (sprint 2)

- The `brain` MCP server with eleven tools.
- Node cards with invariants, callers, notes and past mistakes, a card cache and edit budgets.
- Shared memory: notes, mistakes, lessons, episodes, handoffs.
- The end-of-session review with a blocking stop gate; review rules.
- The Codex adapter (`es setup codex`, `es cx`, `es approve`); four skills for both clients.

### Retrieval (sprint 3)

- Optional embeddings through any OpenAI-compatible server, with code and text roles, hybrid
  search and `es bench embed` on your own eval set.
- `start_command` to start a local embedding server.
- Vault sync for notes people write, stale notes, claims, similar mistakes by vector.
- `es enrich` for `[inferred]` notes; background jobs.

### Evaluation, safety and hardening (sprint 4)

- Test rules (`es rule add --kind test`, `es lesson accept --as test`): run by `es check`,
  required by the review, results in `test_runs`.
- A session context budget; `es check --context`.
- `es report`: agent quality, guardrail quality, retrieval and memory per ISO week and provider;
  `--set-baseline`; `es handoff rate`.
- `es backup` (list, rotate, restore) and `es purge` (removes only what es wrote).
- A health block in `es status`.
- A query embedding cache.
- Large repository fixes: index choice in edge queries, `ANALYZE`, faster export.
- New branches start from the graph of an indexed branch.
- Concurrency, fail-open and path audit tests.
- `README.md`, `docs/ARCHITECTURE.md`, `docs/eval/`; every command's help has an example.
