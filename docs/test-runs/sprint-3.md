# Sprint 3 acceptance run

Test project: the developer's Python API project (path from `ES_TEST_PROJECT`), branch
`es-workflow-test`. Counts and generic descriptions only; notes that name the project's code are in
`.es/logs/acceptance-sprint-3.md` inside the test project.

## Run 1 — 2026-12-07

EsWorkflow commits: `bd89721` (start of the run) to `76583ea` (end). macOS x86_64 (Intel Core i5,
CPU only), Python 3.11. Embedding servers: llama.cpp `llama-server`, one process per role, started
by EsWorkflow through `start_command` (see below):

| Role | Model | Dimension | Port |
|---|---|---|---|
| code | jina-code-embeddings-0.5b (Q8_0), query and document prefixes | 896 | 8081 |
| text | embeddinggemma-300m (Q8_0), query and document prefixes, input cap 1,200 tokens | 768 | 8082 |

`git status --porcelain` of the test project before the run: one modified tracked file that
predates the run (the developer's own change, left alone at their request). After every step,
and at the end: the same, and nothing else. The one test edit of this run (step 6) was undone
with `git restore`; run 2 made one more, also undone.

### 1–2. Servers and `es embed run`

| Check | Result |
|---|---|
| Both servers stopped, then `es embed run` | started them itself (`start_command`), waited, embedded |
| First run | 1,020 chunks (code 925 + 1 mistake on the code model; notes, episodes, mistake on the text model), 1,097.8 s, 0.9 chunks/s, 0 failed |
| Second run | 0 chunks to do, 0.5 s |
| Re-embedding of the code chunks in the current format (see problem 1) | about 930 chunks, 1,026 s, 0.9 chunks/s |
| Brain MCP server started with both servers down | both servers answering about 3 s after the MCP server started |

### 3–4. Eval set and benchmark

40 questions written by the agent from the project's code and approved by the developer, each
with 1–3 relevant node ids (all checked against the graph). The file stays in the test project.

`es bench embed --models code-local,text-local` (role `code`: code chunks), after problem 1 was
fixed:

| Model | Mode | R@5 | R@10 | MRR | p50 ms | p95 ms | Chunks/s |
|---|---|---|---|---|---|---|---|
| — | fts | 0.88 | 0.97 | 0.715 | 8.9 | 12.9 | — |
| code | vec | 0.90 | 0.97 | 0.804 | 163.7 | 208.1 | cached |
| code | hybrid | **0.97** | 0.97 | **0.874** | 167.6 | 211.5 | cached |
| text | vec | 0.95 | 0.97 | 0.777 | 45.1 | 51.4 | 2.4 |
| text | hybrid | 0.97 | 0.97 | 0.823 | 48.4 | 58.9 | 2.4 |

Hybrid search with the code model is best on every measure (MRR +0.16 over keyword search). The
query latency of the code model (about 165 ms on this CPU) is the cost. The text model is about 2.7
times faster at embedding and nearly as good on code.

### 5. `locate` through the MCP tool layer

| Case | Result |
|---|---|
| Five eval questions, servers up | the relevant node in the top 5 for all five; top hits came from both lists. Over a 25-hit list: 12 vector only, 8 both, 5 keyword only |
| Same five, both servers stopped | keyword results for all five, no error, 0.75 s for the five calls together |

### 6. Vault sync and stale notes

A note written for one function (two invariants, one `[verified]` and one `[question]` claim,
anchored with the function's current hash):

| Check | Result |
|---|---|
| `es mem sync` | 52 notes synced, 2 claims, 0 skipped |
| Card of the node | summary from the note, both invariants, the open question |
| One-line change to the function body, `es index` | `es mem stale` lists the note; the summary, both invariants and the question carry `(stale)` |
| `git restore`, `es index` | no stale notes |

### 7. Enrichment

Run later the same day, with the developer's agreement: see run 3.

### 8. Fresh brain (`es index --rebuild`; the embedding cache is kept)

| Measure | Result |
|---|---|
| Usable graph and keyword index (command returns) | 1.41 s (66 files parsed, 0 from cache) |
| Full embeddings (background worker done, 100% of both models) | 3.0 s after the start |
| Model calls | none: all 1,020 vectors restored from the cache in about 1.6 s (at 0.9 chunks/s a single model call would show) |

The time to full embeddings without a cache is the first run of step 2 (1,097.8 s).

### 9. Hook latency (pre-edit, orange card path, 200 calls)

| Brain | Median | p95 | Max |
|---|---|---|---|
| Fixture | 101.0 ms | 114.3 ms | 137.2 ms |
| Test project, run 1 | 159.1 ms | 173.6 ms | 264.4 ms |
| Test project, run 2 | 159.9 ms | 179.8 ms | 272.4 ms |

Under 200 ms. On the test project p95 is about 10 ms above sprint 2 (162–169 ms), so the margin
is getting smaller; to watch in sprint 4.

### Problems found and fixed

| Problem | Fix |
|---|---|
| Developer request: start the embedding servers with the project | `start_command` per model; started (local servers only) by the MCP server at start and by `es jobs run`, `es embed run`, `es embed use`, `es bench embed`; never by a hook (`bd89721`) |
| 1. A brain upgraded from sprint 2 kept code chunks in the sprint 1 format until `es index`; the first `es embed run` embedded all of them and the next index replaced 928 of 930 | Chunks record their format in `meta`; embedding and the benchmark rebuild old-format chunks first. Fixture test with old-format chunks (`d72a836`) |
| 2. `es bench embed` printed `0.0` chunks/s when every vector came from the cache | Prints `cached` (`d72a836`) |
| 3. The MCP server's start-up log lines were lost (no tool call had opened `mcp.log` yet) | The start thread opens the log first (`76583ea`) |
| Branch review (ultrareview), 10 findings: hosted `allow_paths` bypassed by the benchmark and lesson matching and matched by string prefix; hosted models never ready; model changes under one key kept old vectors or crashed; review could hang for minutes on a stuck server; vault notes could overwrite or delete a CLI flag; a `doc_id` change broke the sync; session start could lose the handoff; `--role` ignored; a crashing job retried forever | All verified and fixed, one test each, every test failing on the old code (`55867d8`) |

## Run 2 — 2026-12-07 (follow-up: note invariants in the review packet)

EsWorkflow commit: `dae7b80`. Same machine, servers and test branch as run 1.
`git status --porcelain` before and after: only the developer's pre-existing modified file.

| Check | Result |
|---|---|
| A session edits the noted function on the test branch (post-edit gate), then `review_start` | `invariants` lists both of the note's invariants for the node, marked `stale: true` (the edit changed the anchored code); the function is in `changed_nodes` |
| Cleanup | edit undone with `git restore`, `es index`: no stale notes |

The packet's `changed_nodes` also lists the node in the developer's pre-existing modified file: the
review covers every uncommitted change in the working tree, not only the session's own edits
(sprint 2 design).

## Run 3 — 2026-12-07 (enrichment, step 7)

EsWorkflow commits: `83e66ac` (first and second run), `5a3be11` (re-run after problem 4),
`7139dd4` (selection after problem 5). Agreed by the developer: the code of the selected nodes is
sent to the agent provider. Command: the Claude CLI in print mode with the subscription login (API
key variables removed). `[enrich] enabled` stayed off, so nothing was queued in the background.
`git status --porcelain` before and after: only the developer's pre-existing modified file.

| Check | Result |
|---|---|
| `es enrich run --max-nodes 20` | 20 notes written, 20 model calls, 0 failed, 176.4 s (about 8.8 s per node) |
| Claim labels in the 20 notes | 198 claims: 138 `[inferred]`, 60 `[question]`; no line with another label |
| Second run | 0 model calls, all 20 from the cache |
| Cached re-run after problem 4 was fixed | 0 written, 20 unchanged; no file content or mtime changed |
| Enrichment of the node with the person's note (run 1, step 6) | the person's note is untouched (same hash); enrichment wrote only its own note for the node, which replaces the skeleton note (1 model call) |
| Selection after problem 5 was fixed (no model call) | 20 nodes picked, none in a test file |

Model calls in total: 21 (20 nodes, plus 1 for the node with the person's note).

| Problem | Fix |
|---|---|
| 4. A cached re-run rewrote all 20 notes with identical text: new mtimes, so the session-start hook queued a needless vault sync, and the report said "20 written" | A note whose text would not change is not written; the report counts it as `unchanged`. Fixture test (`5a3be11`) |
| 5. 4 of the 20 nodes picked by caller count were helpers in test files (every test calls them) | Selection leaves out code in test files; flagged nodes still come first. Fixture test with a helper called by 12 tests, which the old selection picked first (`7139dd4`) |

## Acceptance criteria of sprint 3

| Criterion | Result |
|---|---|
| No model runtime is a dependency; no code branches on OS or hardware | yes: servers are external programs named in the developer's config |
| `embed.active = ""`: every test of sprints 1 and 2 passes | yes (full suite) |
| Fake server: `es bench embed` on two models writes the report | yes (`tests/integration/test_bench.py`); on the test project with two real models |
| `locate` hybrid, keyword fallback when the server is down | yes (step 5) |
| Same text embedded once; a rebuild makes no model call | yes (fixture test; step 8) |
| No SQLite extensions: clear message, keyword search works | fixture test only; this machine's Python loads extensions |
| Hand-written note reaches card and review packet after sync | yes: card (run 1, step 6) and review packet (run 2) |
| Changed node makes its note stale, card shows the marker | yes (step 6) |
| Enrichment: only `[inferred]`/`[question]`, never overwrites an edited note | yes (run 3); overwriting an edited enriched note: fixture test |
| `es init` returns after the keyword index; the rest in the background | yes (step 8, through `es index --rebuild`) |
| Hook p95 under 200 ms | yes: 114 ms fixture, 174–180 ms test project |
