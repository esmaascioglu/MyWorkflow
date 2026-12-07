# Decisions

Design choices not covered by the sprint documents, and places where an installed tool behaved
differently from what a sprint document says. One line each.

- 2026-12-06 · step 3 · `source_roots` lists `<scope>/src` before `<scope>`, because module ids come from the first matching root and the more specific root must win.
- 2026-12-06 · step 3 · The exclude line is `.es/` (as the sprint text names it).
- 2026-12-06 · step 3 · `ruff` excludes `docs/` (ruff format would otherwise rewrite code blocks inside the sprint Markdown) and `tests/fixtures/` (the fixture must stay byte-for-byte stable).
- 2026-12-06 · step 4 · Connections use autocommit (`isolation_level=None`); writes are grouped with `db.transaction()` (BEGIN IMMEDIATE). The built-in rules are inserted by `001_core.sql` itself; rule `r-001` is stored with spec `{"outside_repo": true}`.
- 2026-12-06 · step 5 · Calls and references in a class body (dataclass field annotations, class-level calls) use the class node as their source, not the module: the class is the innermost enclosing definition.
- 2026-12-06 · step 5 · `ParsedFile` also carries the scope `bindings` and the id `collisions`; `resolve_full()` returns edges plus the external and unresolved node ids, `resolve()` keeps the sprint signature. An optional `lookup_module` callback lets the incremental index resolve base classes and re-exports in files it did not re-parse.
- 2026-12-06 · step 5 · A name imported from an indexed module is followed through that module's own imports (package `__init__` re-exports), at most 5 hops. This is resolution by the import rules, not a guess.
- 2026-12-06 · step 5 · Parameters and local variables shadow module-level names, so `def run(helper): helper()` gives `unresolved:helper`, never the module function.
- 2026-12-06 · step 5 · A method call on a module-level constant (`REGION_FACTORS.get(...)`) gives an `unresolved:` call edge plus a `references` edge to the constant's module. Several names from one `from x import a, b` give one `imports` edge per statement.
- 2026-12-06 · step 5 · The assertion "nothing under apps/other is in the graph" is a property of the scope filter and is tested with the index (step 6).
- 2026-12-06 · step 6 · A module node's text leaves out blank lines, so adding a blank line above a function changes no version (the step 6 test requires it).
- 2026-12-06 · step 6 · A snapshot is created lazily, at the first version or edge write. A run whose files all hit the cache, or whose changed files only moved code, creates none.
- 2026-12-06 · step 6 · Edges are matched by `(source, target, type, key)`: an unchanged edge keeps its row (line and path are updated in place), so edge history only records real changes.
- 2026-12-06 · step 6 · Files to re-resolve after a change: files with an edge to or from an added, modified or deleted node, plus files with an `unresolved:` edge whose text contains the short name of an added node.
- 2026-12-06 · step 6 · Snapshots caused by a hook (`session_id` set) are stored with `dirty = 1` without asking git; other snapshots run `git diff --quiet HEAD -- <scope>`.
- 2026-12-06 · step 6 · Globs (`exclude`, `deny_write`) use fnmatch semantics where `*` also matches `/`, plus `**/` for zero or more segments (`esworkflow/globs.py`). A broad match is the safe side for deny rules.
- 2026-12-06 · step 6 · `esworkflow/brain.py` holds the `Ctx` object (worktree root, brain folder, branch, config, connection) and `init_brain()`, the library function behind `es init`.
- 2026-12-06 · step 7 · `impact(None)` also reports nodes deleted since HEAD (distance 0, path and line from the HEAD version). Their former callers are not found, because their edges now point to `unresolved:` ids; `es check` and later the review cover that case.
- 2026-12-06 · step 9 · Vault links name the file with its extension (`[[10-Components/shop.pricing.md|shop.pricing]]`), because Obsidian would read the part after a dot in a bare name as a file extension.
- 2026-12-06 · step 9 · A component is a folder with Python files; its id is the package's module id (`shop.pricing`), or the folder name for top-level modules.
- 2026-12-06 · step 9 · A skeleton note that is no longer selected (for example a symbol that fell out of the top 30) is deleted, but only when nobody edited it: it can be generated again. An edited note is kept with its registry row.
- 2026-12-06 · step 9 · An existing note file without a registry row (written by a person) is treated like an edited note and never overwritten.
- 2026-12-06 · step 9 · Note chunks are shared by all branches and stored with `branch = ''`, so the `UNIQUE (kind, ref_id, part, branch)` constraint works (NULLs never conflict). Search scores are `-bm25`, higher is better.
- 2026-12-06 · step 10 · `es status` counts nodes with the same definition as `graph.json`: internal nodes with a current version plus the external and unresolved nodes that a current edge touches. So the two counts always agree.
- 2026-12-06 · step 10 · CLI targets: a path that exists relative to the current folder is made repo-relative, and a path that matches the end of exactly one indexed file is expanded (`es impact shop/pricing/rules.py` from the repo root works).
- 2026-12-06 · step 10 · The library behind `es status`, `es why` and `es history` is `esworkflow/overview.py`; `es index` calls `brain.refresh()`.
- 2026-12-06 · step 11 · Hooks reference re-checked: shapes as in the sprint. Differences: the docs no longer describe `MultiEdit` or the `NotebookEdit` input; both are kept in the matcher and treated as full-file edits (all nodes touched), which is the safe side. A fourth decision, `defer`, exists (print mode only) and is not used.
- 2026-12-06 · step 11 · An indirect flag (on a caller or callee) whose flag sits on a node that is already reported directly is left out, so a flagged function does not also warn about its own nested functions.
- 2026-12-06 · step 11 · `MultiEdit`/`Write` give `old_text = None`, as does `Edit` with `replace_all`. `NotebookEdit` uses `notebook_path`; it is not a `.py` file, so only the path rules apply.
- 2026-12-06 · step 11 · A red flag reason names the touched node; when the flag is inherited from a class or module, the reason adds "(The flag is set on <ancestor>.)". Several red findings are joined in one reason.
- 2026-12-06 · step 12 · The pre-commit hook line is `[ -x <abs es> ] && exec <abs es> check --staged || exit 0`: it uses the absolute path (git clients may run hooks with another PATH) and lets the commit through when `es` is no longer installed, so an uninstalled tool never blocks commits.
- 2026-12-06 · step 12 · `es check --strict` makes red flags a failure (exit 1); without it they are warnings, as the sprint says. A TARGET limits the check to that file or node.
- 2026-12-06 · step 13 · Hook latency (pre-edit gate, fixture brain, orange card sent, 200 subprocess calls, macOS x86_64, Python 3.11): first version median 159 ms, p95 175 ms. Most of it was Python start-up (~40 ms), three `git` processes to open the context (~14 ms each) and importing the indexer for the scope check.
- 2026-12-06 · step 13 · Fixes: `paths.fast_layout()` reads the worktree root and branch from `.git/HEAD` when `.git` is a folder next to `.es` (linked worktrees, submodules and `GIT_DIR` fall back to git), and `in_scope` moved to the light module `graph/scope.py`. After: median 115 ms, p95 129 ms (target: p95 under 200 ms). A test guards that the hook path never imports `click`, `yaml` or `tomli_w`.
- 2026-12-06 · step 14 · `ast.get_source_segment` re-splits the whole source on every call; the builder slices segments from one cached line split instead (`split_lines` uses `ast`'s own line endings: `\n`, `\r\n`, `\r`). This took the test project's graph stage from 31 s to 0.6 s.
- 2026-12-06 · step 14 · `from __future__ import ...` is a compiler directive and creates no import edge and no binding.
- 2026-12-06 · step 14 · `subprocess` (in `gitutil`) and `difflib` (in `graph.query`) are imported lazily, which keeps them off the hook path. Hook latency on the test project after the fix: median 118 ms, p95 152–193 ms (two runs); fixture median 103 ms, p95 112 ms.
- 2026-12-06 · step 14 · Known limit, counted rather than fixed: calls through module-level instances (`logger.info`, `router.post`, `_cache.get`). Step 5 allows local type inference only. On the test project this is the largest group of unresolved calls; a candidate for a later sprint.
- 2026-12-06 · sprint 2 step 1 · `db.migrate()` takes an optional `target` version (used by the upgrade test to build a sprint 1 database).
- 2026-12-06 · sprint 2 step 2 · `sessions.active()` looks for the newest open session of the provider **in the current worktree**, because parallel sessions are meant to run in separate worktrees and linked worktrees share one brain.
- 2026-12-06 · sprint 2 step 2 · `find_secret` skips a bare 40-character lowercase hex string (a git commit sha), which notes and handoffs mention often; every other long opaque string with letters and digits is still a hit.
- 2026-12-06 · sprint 2 step 3 · Memory records (notes `n-…`, mistakes, episodes) get FTS chunks with `branch = ''` through `fts.upsert_chunk`; `rebuild_chunks` manages only code chunks and vault-note chunks and leaves memory chunks alone.
- 2026-12-06 · sprint 2 step 3 · Mistakes also reject unknown node ids (like notes). A mistake without node ids never joins an existing lesson (nothing to share), so it starts its own.
- 2026-12-06 · sprint 2 step 3 · `lessons.accept` also accepts an `open` lesson (the proposal is built on the fly); `accepted` and `rejected` lessons cannot be accepted. The rule it creates is a `review` rule with `spec = {"nodes": [...]}` and severity `warn`.
- 2026-12-06 · sprint 2 step 3 · The cache invalidation helpers (step 5) and `past-mistakes.md` (step 7) were written in step 3, because notes and mistakes call them after every write.
