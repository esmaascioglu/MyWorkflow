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

### Pending: needs the developer (real client sessions)

1. `es setup claude` and `es cc` on the test branch: the eleven `brain` tools are listed; a small
   real change shows the card before the edit and the impact note after it; the stop is blocked
   until `review_submit`; one `note_add`; a handoff at the end.
2. Codex CLI (not installed on this machine at the time of the run): `es setup codex`, trust the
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
