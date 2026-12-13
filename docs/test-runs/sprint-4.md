# Sprint 4 acceptance run

Test project: the developer's Python API project (path from `ES_TEST_PROJECT`), branch
`es-workflow-test`. Counts and generic descriptions only; notes that name the project's code are in
`.es/logs/acceptance-sprint-4.md` inside the test project.

## Run 1 — 2026-12-08

EsWorkflow commits: `fde987c` (start of the run) to the `sprint4/step11` commit (the two fixes
below). macOS x86_64 (Intel Core i5, CPU only), Python 3.11. The brain was migrated from schema 4
to 5 on first open. Embedding servers as in sprint 3 (llama.cpp, code and text roles).

`git status --porcelain` before the run: one modified tracked file that predates the run (the
developer's own change, left alone at their request). After every step and at the end: the same,
and nothing else. The one test edit (step 1) was staged, checked and undone with
`git restore --staged --worktree` on that file only.

### Step 8 measurement (before the run): `locate` through the MCP tool layer

The 40 retrieval eval queries, two passes, both models on CPU:

| | Median | p95 | Query embedding share |
|---|---|---|---|
| Before the query cache | 351.4 ms | 532.6 ms | 68% (median 229 ms, p95 408 ms) |
| With the cache, new queries | 356.7 ms | 426.9 ms | — |
| With the cache, repeated queries | 90.1 ms | 108.1 ms | — |

p95 above 500 ms with the embedding the larger part: the query cache was added (DECISIONS).
80 cache rows afterwards (40 queries × 2 models).

### 1. Test rule

| Check | Result |
|---|---|
| Rule | one unit test file of the project's own suite (a cache class, 12 tests), run with the project's virtual environment, bound to the one module it covers; `--timeout 120` |
| `es check` with no change to that module | rule not applicable; every item `ok`, exit 0 |
| A simulated Claude Code session (real `es-hook` calls: session-start, pre-edit, post-edit) flips one comparison in the class's lookup method | post-edit recorded 2 changed nodes (the method and its class) |
| `es check` (working tree) | `[fail] test rules`, 5 of 12 tests failed, 3.4 s, exit 1; a `test_runs` row with trigger `check`; a stale-note warning for the class's note |
| `es check --staged` after staging that file only | `[fail] test rules`, exit 1; one mistake logged for the session: kind `broke_invariant`, `detected_by = 'check'`, provider `claude`, on both changed nodes; a `test_runs` row with trigger `pre-commit` |
| Undo | `git restore --staged --worktree` on the file; `es index`: 1 file parsed, 2 nodes changed back; `es mem stale`: no stale notes |

The simulated session was closed with `sessions.end` and without a handoff, so the developer's own
newest handoff stays the one the next session starts with. The rule was kept (it runs in about
3 s); `es rule remove r-002` removes it.

### 2. `es report --weeks 4`

All data of the earlier acceptance runs falls in ISO week 2026-W50 (the brain was set up again on
2026-12-07), so one week column per provider prints: `claude` (243 sessions, most of them from
the hook latency benchmarks), `codex` (1) and `cli` (2: MCP tool calls made by scripts without
`ES_PROVIDER`). All three tables printed; rates with nothing to divide show `n/a (0/0)`.

Checked by hand against the database:

| Number in the report | Report | SQL |
|---|---|---|
| sessions that changed code | 3 | 3 |
| changed nodes | 4 | 4 |
| mistakes (by check / by self) | 2 (1 / 1) | 2 (1 / 1) |
| hook errors | 0 of 1,452 | 0 of 1,452 |
| claude pre-edit latency n | 1,441 | 1,441 |
| review coverage | 1 of 3 | 1 |
| card cache hit rate (after the fix) | 1,201 of 1,202 | 1,201 of 1,202 |

### 3. `es check --context`

| Session | Result |
|---|---|
| The newest (the simulated session) | 162 tokens added (session-start), 2% of the 10,000-token budget, no cards |
| The earlier session with a card | 50 tokens; after the fix: "0 full, 0 brief, 1 of unrecorded size (sent before version 0.1.0)" |

### 4. Backup and restore

| Check | Result |
|---|---|
| `es backup` | written to `~/.es-backups/<repo>-<hash>/<UTC stamp>`, 50,835 KiB, schema 5; the notice about source code in backups printed |
| `es backup --list` | 1 backup, 2,989 rows |
| `git clone` of the test project into a temporary folder, `es backup --restore <dir>` there | restored; `.es` mode 0700; `.es/` added to the clone's exclude file; `git status` of the clone empty; Claude settings written |
| `es status --json`, original against clone (paths left out) | 39 of 39 fields equal: 1,456 nodes, 5,728 edges, 66 files, 52 notes, 2 flags, 3 rules, 2 mistakes, 1 handoff, health without problems |

The temporary clone was deleted afterwards.

### 5. `es purge --dry-run`

The plan: remove `.es/`, remove `.es/` from the exclude file, keep the four Claude skills (user
level; `--skills` would remove them); backups not touched. This is exactly what EsWorkflow wrote
here: Codex was never set up on the test project (no `.codex/`, no `~/.agents/skills/brain-*`),
and no pre-commit hook was installed. The manifest predates sprint 4 and has no `exclude` record;
the legacy fallback found the `.es/` line. Nothing was purged.

### 6. Git state

Branch `es-workflow-test`, at the same commit as before the run; `git status --porcelain` shows only
the developer's own change; no stash.

### Problems found and fixed

1. **Card cache hit rate above 100% in `es report`** (1,201 of 633 = 190%). The report divided
   cache hits by cards *sent*; a card is looked up also when it is then not sent (already in the
   session, over budget). Now hits over lookups (hits + misses), as `es status` already did.
   Fixture: a hook row with three lookups and one card sent (`test_report.py`).
2. **`es check --context` showed no cards for sessions from before 0.1.0.** Rows written before
   migration 004 have no `detail` or `tokens` and were counted as neither full nor brief. They are
   now counted as "of unrecorded size". Fixture: a `session_cards` row without detail
   (`test_session_budget.py`).

Not a problem: plain `es check` reports a failing test rule without logging a mistake; mistakes
are logged at commit time (`--staged`), as designed in sprint 2 and stated in the acceptance
criterion.

## Acceptance criteria of sprint 4

| Criterion | Status |
|---|---|
| A failing test rule blocks `es check --staged` and logs a mistake for the session that touched the code | yes: fixture tests and step 1 above |
| `review_submit` logs `skipped_test` when a required test was not run | yes: `tests/unit/test_rule_tests.py` |
| `es report` prints every metric of step 4, with counts, and handles an empty database | yes: fixture tests (fixed and empty databases) and step 2 |
| A session at its context budget receives brief cards only; red flags still stop edits | yes: `tests/unit/test_session_budget.py` |
| `es backup` works while another process writes; `--restore` brings back a usable brain | yes: `tests/integration/test_backup.py` and step 4 |
| `es purge --yes` leaves no trace; `git status --porcelain` empty before and after | yes: `tests/integration/test_purge.py` (fixture); dry run only here |
| The path audit test passes | yes: `tests/integration/test_path_audit.py` |
| Synthetic measurements recorded; the two caches added with tests or documented as not needed | yes: DECISIONS (step 7, step 8): query cache added, impact cache not needed |
| CI is green on macOS and Linux | yes: run 49160298026 on `main` (2026-12-13), Ubuntu and macOS × Python 3.11 and 3.13, all four jobs green; the `sprint-4` and tag runs too |
| The acceptance run is recorded here | yes |
| `v0.1.0` is tagged | yes: tag on `517b9b3`, pushed 2026-12-13 |

## Follow-up — 2026-12-13

`sprint-4`, `main` and `v0.1.0` were pushed; CI was green on all four jobs. GitHub warned that
`actions/checkout@v4` and `astral-sh/setup-uv@v6` target Node.js 20, which it is retiring. Both
were moved to Node.js 24 releases: `actions/checkout@v7` and `astral-sh/setup-uv` v10.4.2.
setup-uv no longer publishes major tags (from v8 on), so it is pinned to the release's commit.
