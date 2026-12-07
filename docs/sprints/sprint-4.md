# Sprint 4: Test rules, eval report, backup, purge, hardening and the baseline

Covers build plan phase 4 (week 4).

Written for a coding agent (Claude Code) that builds the project on its own. The working rules of
`docs/sprints/sprint-1.md` section 0 apply unchanged: steps in order, one commit per step
(`sprint4/stepNN: <title>`), tests with every step, external tools win over this document, record
choices in `docs/DECISIONS.md`. Read `CLAUDE.md` first.

## 1. What this sprint delivers

- Hard rules of kind `test`: a named test command that must pass.
- `es report`: the eval, computed from the logs that sprints 1 to 3 already write.
- The session budget for hook context, and `es check --context`.
- `es backup` and `es purge`.
- Hardening: concurrency, worktrees, a large synthetic repository, health output.
- Two caches that are added only if the measurements ask for them.
- Documentation and version 0.1.0.
- The measurement protocol for the baseline weeks. Running it is the developer's part.

No new runtime dependencies.

## 2. Steps

### Step 1. Migration 004

```sql
ALTER TABLE handoffs ADD COLUMN rating TEXT;            -- 'good' | 'bad', set by the developer
CREATE TABLE test_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rule_id TEXT NOT NULL,
  session_id TEXT,
  trigger TEXT NOT NULL,               -- 'check' | 'pre-commit' | 'review'
  passed INTEGER NOT NULL,
  seconds REAL NOT NULL,
  output_tail TEXT,                    -- last 40 lines
  created_at TEXT NOT NULL
);
```

Also store the stage timings of the last `es init` in `meta` under the key `init_timings` (JSON
with seconds for graph, skeleton, chunks, and later the time until embeddings were complete).
Change `es init` and the background worker to write it.

### Step 2. Hard rules of kind `test`

**Files.** `guard/rules.py`, `guard/check.py`, `review/review.py`.

`spec` JSON of a test rule:

```json
{"command": ["pytest", "tests/pricing", "-q"],
 "cwd": "apps/shop",
 "paths": ["apps/shop/shop/pricing/**"],
 "nodes": ["shop.pricing.rules.apply_pricing_rules"],
 "timeout_seconds": 300}
```

- `command` is a list of arguments. The CLI accepts a string and splits it with `shlex.split`.
  It is run with `subprocess.run`, never through a shell, with the working directory
  `<worktree root>/<cwd>`.
- A rule applies to a change when a changed file matches one of `paths`, or a changed node is in
  `nodes` or is contained in one of them. A rule with neither `paths` nor `nodes` applies to every change.
- Only the developer can add a test rule, through the CLI. There is no MCP tool for it. The
  command of a rule is therefore always text the developer wrote.

```text
es rule add --kind test --command "pytest tests/pricing -q" --cwd apps/shop \
            --paths "apps/shop/shop/pricing/**" --text "Offer must stay at or below the predicted price"
es lesson accept L-07 --as test --command "pytest tests/pricing -q" --cwd apps/shop
```

Where test rules run:

| Place | Behavior |
|---|---|
| `es check [TARGET]` | Runs every applicable test rule. A failure makes the check fail (severity `block`) or warn (`warn`). `--no-tests` skips them |
| `es check --staged` (pre-commit) | The same, for the staged changes. A blocking failure stops the commit. When a session touched the same nodes in the last 24 hours, log a mistake of kind `broke_invariant` with `detected_by = 'check'` for that session |
| `review_start` | The packet gets a `required_tests` list: rule id, command as one string, working directory. The agent runs them itself |
| `review_submit` | For every required test: when `tests_run` has no entry for it, log a mistake of kind `skipped_test`, `detected_by = 'check'`. When the entry says `passed: false` and the agent logged no mistake for it, log `broke_invariant`, `detected_by = 'check'` |
| Pre-edit and post-edit hooks | Never. Hooks stay fast and run no tests |

- Each run writes a `test_runs` row with the last 40 lines of output.
- A command that is not found, or a timeout, counts as a failure with a clear message.
- Node cards show an applicable test rule in the `invariants` line as
  `<rule text> (<rule id>, test, block)`.

**Tests.** A passing and a failing command (use `python -c "import sys; sys.exit(1)"`), a timeout,
a missing command, path and node matching, the pre-commit path logging a mistake, the review path
logging `skipped_test`.

### Step 3. Session budget for hook context

- New config key `cards.context_window_tokens` (default 200000) and `cards.session_share`
  (default 0.05).
- `cards/budget.py`: before choosing cards, read the sum of `hook_log.tokens_added` for the
  session. When it has reached `context_window_tokens * session_share`, send brief cards only.
  Red-flag decisions are never affected by the budget; only the amount of context is.
- `es check --context [--session ID]`: for the newest session (or the given one), print tokens
  added by event, the number of full and brief cards, the share of the budget used, and the five
  largest cards.

**Tests.** A session at its budget gets brief cards. A red flag still stops the edit.

### Step 4. `es report`

**File.** `report/report.py`.

```text
es report [--weeks 4] [--provider claude|codex] [--json] [--out FILE]
es report --set-baseline        # stores the current numbers in meta, later reports show the change
```

Group by ISO week and provider. A "session that changed code" is a session with at least one
`session_changes` row. A "changed node" is a distinct `(session_id, node_id)` in `session_changes`.

Agent quality:

| Metric | Computation |
|---|---|
| Sessions, sessions that changed code, changed nodes | counts |
| Mistakes by kind and by `detected_by` | counts from `mistakes` |
| Escaped mistake rate | mistakes with `detected_by` in (`user`, `reviewer`, `ci`), divided by sessions that changed code |
| Mistakes per 100 changed nodes | all mistakes, divided by changed nodes, times 100 |
| Self-catch rate | mistakes with `detected_by = 'self'`, divided by all mistakes |
| Repeat rate | mistakes for which an earlier mistake with the same `lesson_id` exists, divided by all mistakes |
| Review coverage | sessions that changed code and have a submitted review, divided by sessions that changed code |

Guardrail quality:

| Metric | Computation |
|---|---|
| Red-flag stops | `hook_log` rows of event `pre-edit` with decision `ask` or `deny` caused by a flag |
| Stop approval rate | Claude Code: stops with decision `ask` that are followed, in the same session within 120 seconds, by a `post-edit` row on an overlapping node. Codex: `approvals` rows that were used, divided by `deny` stops. This is the proxy for the false stop rate: a value near 1 means the flags stop edits the developer always allows |
| Hook latency | median and 95th percentile of `hook_log.ms`, by event |
| Hook errors | rows with `error` set |
| Context added | mean and 95th percentile of the per-session sum of `tokens_added` |
| Card size | median and 95th percentile of `card_cache.token_count` for full cards |
| Card use | `session_cards` rows for which the same session later has a `session_changes` row or a `tool_log` row that names the node, divided by all `session_cards` rows |
| Card cache hit rate | sum of `cache_hits`, divided by sum of `cards`, from `hook_log` |

Retrieval and memory:

| Metric | Computation |
|---|---|
| Recall@5 | from the newest benchmark. Change `es bench embed` to also write `.es/vault/_bench/latest.json` |
| Handoff success | handoffs rated `good`, divided by rated handoffs. Rated by the developer with `es handoff rate good` or `es handoff rate bad` after resuming a session. Add this command. Unrated handoffs are shown as a count |
| Mechanical handoff share | handoffs with `mechanical = 1`, divided by all |
| Stale note share | notes with `status = 'stale'`, divided by all notes that are not skeleton notes |
| Note coverage | changed nodes that have a note written by a person or by enrichment, divided by changed nodes |
| Setup time | from `meta.init_timings` |

Output rules:

- A ratio with a denominator of 0 is shown as `n/a`, never as 0.
- Show the raw counts next to every rate. In the first weeks the counts are small and the rates
  are noisy; the report must make that visible.
- The terminal output is a set of small tables. `--json` prints one object with the same numbers.
  `--out` writes markdown.
- With a stored baseline, add a column with the change.

**Tests.** Build a database with a fixed set of sessions, changes, mistakes, hook rows and cards,
and assert every number. Empty database: the report prints with `n/a` and no exception.

### Step 5. `es backup`

**File.** `backup.py`.

```text
es backup [--to DIR] [--keep N]
es backup --list
es backup --restore DIR [--force]
```

- Default target: `~/.es-backups/<repo folder name>-<first 8 hex of sha1(main worktree path)>/<UTC timestamp>/`.
- Copy the database with the SQLite online backup API (`sqlite3.Connection.backup`), so a running
  session does not corrupt the copy. Copy `config.toml` and `vault/`. Do not copy `logs/`, `run/`
  or `adapters/`.
- Folder mode 0700, file mode 0600. The backup contains source code and has to be protected like
  the database. Print this once.
- Keep the newest `N` backups (default 5), delete older ones.
- `--restore` refuses when `.es/` exists unless `--force` is given, then runs `migrate` and
  `es setup` for the clients found in the manifest.

**Tests.** Backup while a second connection holds a write transaction. Restore into an empty
fixture repo and compare counts. Rotation keeps `N`.

### Step 6. `es purge`

**File.** `purge.py`.

```text
es purge [--yes] [--skills] [--dry-run]
```

Print the plan, then ask for confirmation unless `--yes`:

1. Stop the background worker.
2. Remove `.es/` in the main worktree.
3. Remove from `<git common dir>/info/exclude` exactly the lines that es added (they are recorded
   in the manifest). Leave every other line.
4. Codex files: where es created the file, delete it. Where es merged into an existing file,
   remove only the `brain` entries, or restore the copy from the adapter backup. Remove `.codex/`
   only when it is empty afterwards.
5. The pre-commit hook: delete it only when its content is exactly what es wrote.
6. User-level skills are kept by default, because other repositories may use them. `--skills`
   removes the four skill folders whose `SKILL.md` still has the hash es wrote.
7. Print what was removed and what was kept, and mention that backups under `~/.es-backups/` are
   not touched.

Read the manifest before deleting `.es/`. `--dry-run` prints the plan only.

**Tests.** After `es init`, both setups and the pre-commit hook, `es purge --yes` leaves the
fixture repo with an empty `git status --porcelain`, no `.es/`, and an exclude file without es
lines. A developer-written line in the exclude file survives. A pre-commit hook that the
developer changed is kept.

### Step 7. Hardening

1. **Concurrency.** Test: two processes each add 200 notes and log 50 mistakes against the same
   brain at the same time, while a third runs `es index`. No "database is locked" error, counts
   are exact. Fix by keeping write transactions short and using `BEGIN IMMEDIATE` for writes.
2. **Worktrees.** Integration test: main worktree on `main`, a linked worktree on a feature
   branch. A change in the linked worktree is indexed for the feature branch only. Hooks in the
   linked worktree find the brain. A handoff written there is read in the main worktree.
3. **Large repository.** `scripts/make_synthetic_repo.py` generates a project with about 2,000
   files and 20,000 functions that call each other. Measure and record in `docs/DECISIONS.md`:
   time of `es init` per stage, time of a second `es index`, `es impact` on a hub function, and
   the hook 95th percentile. Fix what is clearly off: missing indexes, per-node queries inside
   loops, re-resolving more files than needed in the incremental index.
4. **Health.** `es status` ends with a health block: hook errors in the last 7 days, failed jobs,
   vectors available or not, stale lock files, schema version, and one line per problem with the
   command that fixes it.
5. **Fail-open audit.** Go through every hook path and confirm that an exception leads to exit
   code 0 and no output. Add a test that injects an exception into each gate function.
6. **Path audit.** A test walks a fixture repo before and after a full scenario (init, both
   setups, sessions, review, enrichment with the fake command, backup) and asserts that no file
   outside `.es/`, the exclude file, the hooks folder and `.codex/` changed, and that
   `git status --porcelain` is empty.

### Step 8. Conditional caches

Add each cache only when the measurement below fails. Otherwise write "not needed" with the
numbers in `docs/DECISIONS.md`.

| Cache | Add when | Design |
|---|---|---|
| Query embedding cache | The 95th percentile of `locate` with vectors is above 500 ms and the embedding call is the larger part | Table `query_cache(query_hash, model_key, embedding, used_at)`, key is the sha1 of the normalized query (lowercase, single spaces). Keep the 1,000 most recently used rows |
| Impact cache | The pre-edit hook 95th percentile is above 200 ms on the synthetic repository and the caller walk is the larger part | Table `impact_cache(branch, node_id, hops, snapshot_id, result)`. A row is valid while no snapshot newer than `snapshot_id` exists for the branch |

Both caches hold derived data. Add them to the test that deletes all caches and compares results.

### Step 9. Documentation and release

- `README.md`: what the tool is; install (`uv tool install .`); quick start; working with Claude
  Code (`es cc`) and Codex (`es cx`, trusting hooks); flags, rules and approvals; the review and
  the mistake log; embeddings (server table from sprint 3, benchmark); where data lives and how
  it is protected; backup, purge, uninstall; known limits (static graph, Python only, one MCP
  session per client and worktree).
- One sentence in the data section: when the tool is used on code that someone else owns, that
  owner's rules for tools and AI providers apply, and following them is the user's responsibility.
- `docs/ARCHITECTURE.md`: the module map, the tables by migration, the three gates, the data flow
  of one edit and of one session end. Two pages at most.
- `CHANGELOG.md` with version 0.1.0. Tag `v0.1.0`.
- `es --help` and every subcommand help text are complete and have one example each.

### Step 10. Measurement protocol for the baseline (for the developer)

This step produces documents, not features. Write `docs/eval/README.md` with the following content.

**Weekly routine**

1. Work as usual through `es cc` and `es cx`, in the test project and in daily work.
2. When you find a mistake that the agent did not report, log it at once:
   `es mistake add --kind <kind> --what "<what happened>" --node <id> --detected-by user`.
   Reverts and corrections count. Without this, the escaped mistake rate is meaningless.
3. After resuming from a handoff, rate it: `es handoff rate good` or `es handoff rate bad`.
4. Once a week run `es report --weeks 1 --out docs/eval/<date>.md` and `es lesson list`. Accept or
   reject proposed lessons.
5. After two weeks run `es report --set-baseline` and write targets for the escaped mistake rate,
   the stop approval rate and the hook latency into `docs/eval/targets.md`.

**Controlled test**

- `docs/eval/tasks.md`: a template table for ten past tasks: id, description, starting commit,
  how to tell that the task is done.
- Each task is run twice from the same commit in fresh worktrees: once with the brain (`es cc`),
  once without (`claude`).
- Record per run in `docs/eval/results.md`: mistakes found by review of the result (log them with
  `--detected-by reviewer`), number of tool calls and tokens as the client reports them, and
  whether the task was done.
- Ten tasks are a small sample. State the numbers as observations, not as proof.

**What to tune first**

| Observation | Change |
|---|---|
| Stop approval rate near 1 | Fewer red flags, more orange ones |
| Card use low | Lower `cards.max_tokens`, or stop sending cards for watch-level nodes |
| Context added near the session budget | Lower `cards.hook_budget_tokens` |
| Self-catch rate low and escaped rate high | Add test rules for the nodes with the most mistakes |
| Repeat rate not falling | Review lessons, accept the useful ones as rules |

### Step 11. Acceptance run on the test project

Rules in `docs/sprints/sprint-1.md` section 5. Record the results in `docs/test-runs/sprint-4.md`.

1. Add one test rule that uses a fast part of the test project's own test suite, bound to the
   paths it covers. `es check` runs it. Make a small breaking change on the test branch:
   `es check` fails, and a session that touched the code gets a mistake with
   `detected_by = 'check'`. Undo the change.
2. `es report --weeks 4`: every table prints with the data that the acceptance runs of sprints 1
   to 3 produced. Check three numbers by hand against the database.
3. `es check --context` for the last session.
4. `es backup`, then `es backup --list`. Restore the backup into a temporary clone of the test
   project and compare counts with `es status`.
5. `es purge --dry-run` in the test project: the plan lists exactly what EsWorkflow wrote. Do not
   purge the test project for real: its brain holds the data for the baseline weeks. The real
   purge is tested on the fixture.
6. `git status --porcelain` in the test project equals the state before sprint 1, apart from the
   test branch itself. The test branch stays until the developer removes it.

## 3. Acceptance criteria for sprint 4

- [ ] A failing test rule blocks `es check --staged` and logs a mistake for the session that touched the code.
- [ ] `review_submit` logs `skipped_test` when a required test was not run.
- [ ] `es report` prints every metric of step 4, with counts, and handles an empty database.
- [ ] A session at its context budget receives brief cards only; red flags still stop edits.
- [ ] `es backup` works while another process writes; `--restore` brings back a usable brain.
- [ ] `es purge --yes` leaves no trace in the repository; `git status --porcelain` is empty before and after.
- [ ] The path audit test passes.
- [ ] Measurements on the synthetic repository are recorded, and the two conditional caches are
      either added with tests or documented as not needed.
- [ ] CI is green on macOS and Linux.
- [ ] The acceptance run on the test project is recorded in `docs/test-runs/sprint-4.md`.
- [ ] `v0.1.0` is tagged.

## 4. After this sprint

The first version is complete. Not part of it, and not to be started without a new plan: the
graphical UI, the nightly dream agent, memory decay and consolidation, languages other than
Python, team sharing of flags, rules and lessons, and links to pull requests, CI and incidents.
