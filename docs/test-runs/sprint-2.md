# Sprint 2 acceptance run

Test project: the developer's Python API project (path from `ES_TEST_PROJECT`), branch
`es-workflow-test`. Counts and generic descriptions only.

## Run 1 — 2026-12-06 (automated part)

EsWorkflow commit: `cea1b37` (end of step 14, automated part). macOS x86_64, Python 3.11.

### Brain upgrade

The sprint 1 brain migrated to schema version 2 on first open, without losing rows: flags (2),
rules (2), graph (1,456 nodes, 5,728 edges) and notes (51) are unchanged. `es index` parsed 0
files. `git status --porcelain` was empty before and after.

### Gates with sprint 2 cards (real files, recorded payloads fed to `es-hook`)

| Case | Client | Result |
|---|---|---|
| Edit inside the red route handler | Claude Code | `ask` with "Red flag on <node>: <reason>." |
| Edit inside the orange service function | Claude Code | full sprint 2 card (header, flag, does, callers) as `additionalContext` |
| Edit in an unrelated function of the red handler's file | Claude Code | nothing printed |
| `apply_patch` hunk inside the red route handler | Codex | `deny` with the reason and the `es approve <node>` hint |

### Hook latency with cards on (pre-edit, orange card path, 200 calls)

| Brain | Median | p95 | Max |
|---|---|---|---|
| Fixture | 112–116 ms | 124–129 ms | 157–190 ms |
| Test project, run 1 | 132.0 ms | 169.0 ms | 205.0 ms |
| Test project, run 2 | 129.4 ms | 161.9 ms | 199.9 ms |

### Claude Code session (2026-12-07, run by the developer with `es cc`, auto mode)

Prompt: add comments to the orange-flagged service function. Hook log, tool log and captured
payloads agree:

| Expected | Result |
|---|---|
| Brain tools available, skills used | `brain-handoff`, `brain-edit`, `brain-review` loaded; tools called: `handoff_read`, `locate`, `node_card`, `impact`, `review_start`, `review_submit` (twice), `handoff_write` |
| Card before the edit | `node_card` returned the card and the agent named the orange flag and its reason before editing. The pre-edit hook sent no second copy, because the card was already sent in that session (one `session_cards` row): the MCP server resolved the same session as the hooks |
| Impact note after the edit | none, correctly: the function has no flagged callers |
| Review | submitted after the edit; one self-logged mistake (`wrong_assumption`: ran the tests with the system Python before the project's environment); a parity test was listed as skipped (needs a local service) |
| Stop | allowed, because the review covered the change (`stop_blocks` 0) |
| Handoff | written by the agent (goal, done, next, decisions, open question, resume command) |
| `note_add` | not called: the agent found no durable fact. Still to check |
| Hook errors | none; pre-edit 29 ms, post-edit 111 ms in-process |

Problems found and fixed:

| Problem | Fix |
|---|---|
| The first `review_submit` was rejected: the agent did not know the allowed mistake kinds | The `review_submit` tool description and the packet instructions now give the exact shapes and the kind list |
| The agent reported tests as `"result": "skipped"/"passed"` instead of `"passed": bool` | Shapes documented as above; a `result` of `failed`/`error` now also counts as a failed test |
| The packet's test command used `python`, so the agent first ran the tests outside the project's environment | The command uses `venv/bin/python` or `.venv/bin/python` (relative to the test's folder) when the project has one |

### Still open

1. Done above, except: one `note_add`, and a real blocked stop (see `docs/BACKLOG.md`).
2. **Deferred, see `docs/BACKLOG.md`.** Codex CLI (not installed at the time of the run): `es setup codex`, trust the
   hooks with `/hooks`, `es cx`. Session start shows the handoff of step 1 and the standing
   instructions; `node_card` for the changed function shows the note and any mistake of step 1;
   a patch on the red-flagged function is denied with the `es approve` hint and passes once after
   `es approve`.
3. `handoff.md` and `past-mistakes.md` hold the entries.
4. `git status --porcelain` shows only the test edits; undo them with `git restore`.
5. Raw hook payloads of both clients captured with `ES_HOOK_DEBUG=1`; the Codex `apply_patch`
   payload is checked against the parser, then saved under `tests/fixtures/payloads/` with paths,
   ids, prompts and code replaced by generic values.
6. Tokens added per session (from `hook_log`).
