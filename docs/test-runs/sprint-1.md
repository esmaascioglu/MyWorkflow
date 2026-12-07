# Sprint 1 acceptance run

Test project: the developer's Python API project (path from `ES_TEST_PROJECT`), on the branch
`es-workflow-test`. This file holds counts and generic descriptions only; notes that name the
project's code are in `.es/logs/acceptance-sprint-1.md` inside the test project.

## Run 1 — 2026-12-06

EsWorkflow commit: `6fd2904` (end of step 13), fixes in the `sprint1/step14` commit.
Machine: macOS x86_64, Python 3.11.

### 1–3. Index, second run, repository state

| | First run (step 13 code) | After the fixes |
|---|---|---|
| Files seen / parsed | 66 / 66 | 66 / 66 (`--force`) |
| Syntax errors | 0 | 0 |
| Id collisions | 0 | 0 |
| Seconds per stage (graph, skeleton, chunks) | **31.08**, 0.26, 0.40 | 0.61, 0.31, 0.14 |
| Second `es init`: files parsed | 0 (66 from cache) | 0 (66 from cache), graph stage 0.15 s |

Graph after the fixes:

- Nodes 1,456: module 66, class 120, function 322, method 357; external module 47, external
  class 3, external function 136; unresolved 405.
- Edges 5,728: calls 3,401, contains 799, imports 494, inherits 26, references 1,008.
- Unresolved edges 774, of which calls 773: **22.7 % of `calls` edges are unresolved.**

`git status --porcelain` was empty before and after every run. `.es/` is the last line of
`.git/info/exclude`; `.gitignore` is byte-for-byte unchanged (same md5). Nothing outside `.es/`
and that exclude line was written. The virtual-environment folder did not show up in the index.

### 4. Graph spot check (five functions)

| Function | Correct edges | Missing | Wrong |
|---|---|---|---|
| A route handler (async, decorated with a router call) | 9 callees, 0 callers (only called by the framework) | 0 | 0 |
| A service function | 2 callers; same-named private helpers in three other modules correctly not linked | 0 | 0 |
| A method of a cache class | 7 callers (`self.get` and test methods through the local-instance rule) | 3 | 0 |
| The helper with the most callers | 47 call edges = 47 call sites found by grep, plus 1 callback reference | 0 | 0 |
| A test method | 2 callees | 0 | 0 |

No wrong edge. The 3 missing edges are calls through module-level instances
(`_cache = Cache(...)` at module level, then `_cache.get(...)` in a function): a known limit,
because step 5 allows local type inference only.

### 5. The 20 most frequent unresolved expressions

All 20 fall under known limits; none is resolvable by the step 5 rules:

- Methods of module-level objects (a logger, a router, a cache instance): 6 expressions,
  about 60 edges.
- Methods of local variables and parameters (lists, dicts, results of other calls): 12
  expressions, about 110 edges.
- Call results and literals (`Path(__file__).resolve`, `", ".join`): 2 expressions.
- A module-level lambda called by name: 1 expression, 18 edges.

### 6. Vault check

51 notes (home, 18 components, 30 top symbols, flagged symbols). All 190 wiki links resolve.
The home note, three component notes and three symbol notes were read: callers and tests match
the code. Found and fixed: multi-line signatures longer than 10 lines were cut off in symbol
notes; `from __future__ import ...` showed up as an external dependency.

### 7. Impact, history, export

`es impact` on a time-utility module with many callers: 168 rows, 37 unresolved calls leaving
the changed nodes (reported). `es history` on a node shows its snapshot. `graph.json` loads and
has 1,456 nodes and 5,728 edges, the same as `es status`.

### 8. Gates, automated part

A route handler flagged red, a service function flagged orange. Pre-edit payloads with real
absolute paths and an `old_string` from inside the function, fed to `es-hook`:

| Case | Result |
|---|---|
| Edit inside the red route handler | `ask` with "Red flag on <node>: <reason>." |
| Edit inside the orange service function | no decision, `additionalContext` with the node card |
| Edit of a file under `.es/` | `deny` with `r-000` |
| Edit in an unrelated function of the red handler's file | nothing printed |
| Edit in an unrelated function of the orange function's file | nothing printed |

### 9. Gates, interactive part

**Pending: to be done by the developer** (`es cc` in the test project, ask for a change to the
red-flagged function, confirm the prompt shows the reason, decline; then a small change to the
orange function and ask the agent what it was told; undo with `git restore`).

### 10. Hook latency on the test project (200 calls, orange card path)

| Code | Median | p95 | Max |
|---|---|---|---|
| Step 13 | 139.7 ms | **206.9 ms** | 472.7 ms |
| After lazy `subprocess` and `difflib` imports, run 1 | 117.9 ms | 152.0 ms | 289.5 ms |
| Same, run 2 | 118.0 ms | 193.3 ms | 265.5 ms |

In-process, the gate itself takes about 9 ms; the rest is interpreter start-up and imports.
The tail is noisy on this machine. Fixture benchmark after the fixes: median 102.7 ms, p95
111.8 ms.

### 11. Obsidian

**Pending: to be done by the developer** (open `.es/vault` in Obsidian, look at the graph view).

### Problems found and fixed

| Problem | Fix | Regression test |
|---|---|---|
| Graph stage took 31 s for 66 files: `ast.get_source_segment` splits the whole file on every call (quadratic) | Slice segments from one line split per file, using `ast`'s own line endings | `test_large_file_parses_in_linear_time`, `test_source_text_with_unicode_and_form_feed` |
| A no-op index reported "0 edges" | Totals are computed on every run | `test_second_full_index_parses_nothing` |
| Signatures over 10 lines cut off in symbol notes | Limit raised to 60 lines | `test_long_signature_is_not_cut` |
| `__future__` imports listed as external dependencies | The builder skips them | `test_future_import_is_not_a_dependency` |
| Hook p95 just over 200 ms | `subprocess` and `difflib` imported lazily | `test_hook_does_not_import_heavy_modules` (import chain) |
