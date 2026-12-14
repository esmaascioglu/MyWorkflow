# Changelog

## 0.2.0 (2026-12-14)

TypeScript and JavaScript next to Python, behind a language adapter layer.

### Languages

- A language registry (`graph/lang/`): every part of the tool asks for a file's language instead
  of checking for `.py`. Python moved behind it unchanged: its graph equals the 0.1.0 golden
  snapshot, node for node and edge for edge.
- TypeScript and JavaScript with the optional extra `esworkflow[typescript]` (`tree-sitter`
  0.27.0 and the official grammars, wheels only; nothing is downloaded at runtime). Functions,
  `const` arrows, classes, methods, interfaces and enums; relative imports with the TypeScript
  extension rules, `index` files, re-exports and `export *`, `const` aliases, CommonJS
  `require`; calls, `new`, JSX components, `this`/`super`, `extends`; path aliases and file lists
  of `tsconfig.json`/`jsconfig.json`, read as data. `[typescript] path_aliases` turns aliases off.
- Without the extra, TypeScript and JavaScript files are skipped and counted, every command works
  and `es status` shows the install command. A Python edit never imports tree-sitter.
- One brain holds every language. Module ids never collide (`~ts`, `~js` suffixes); there are no
  edges between Python and TypeScript.
- Every surface knows the language: the gates (Claude Code and Codex), cards
  (`class (interface), typescript`), the vault, chunks and search, `es why`, `es status`, the
  export, the MCP tools and `es report` (hook latency per language). Output formats only gained
  fields.
- Review packets list TypeScript and JavaScript test files that reach the change (without a run
  command).
- `es init` and `es index` print files, nodes, edges and resolved call shares per language, and
  say when Python files do not parse because the project asks for a newer Python than the one
  running EsWorkflow.
- `docs/adding-a-language.md`, the guide for further languages.

### Speed

- Pass 1 results of non-Python files are cached, and other files are resolved again only when an
  edit changes what they can see of a file (its interface hash). Hooks look node kinds and module
  ids up one at a time, read only their own file hashes, make one git call per snapshot and skip
  edge totals. A new edge index by path.
- TypeScript post-edit p95 under 200 ms on the fixture, on a 2,000-module synthetic project and on
  zustand. Python post-edit got faster (Sphinx: about 290 ms to about 175 ms at p95); Python
  pre-edit is unchanged.

### Upgrading

- Migrations 006 to 008 run on first open, without a re-index: `language` and `source_kind`
  columns, `hook_log.language`, the pass 1 cache, `files.interface_hash` and an edge index.
- A config without `[project] languages` behaves as `["python"]`. `es init` adds a language when
  it finds its files and its parser is installed. The default exclude patterns gained
  `**/*.d.ts`.
- Card and chunk cache formats changed; caches rebuild by themselves.
- The modules `esworkflow.graph.builder` and `esworkflow.graph.resolve` are gone; use
  `esworkflow.graph.lang.python.builder` and `esworkflow.graph.lang.python.resolve`.
- CI runs 4 Linux jobs on every push and the full 12-job matrix (Linux, macOS arm64, macOS
  Intel; Python 3.11 and 3.13; with and without the extra) on main, on tags and by hand.

### Acceptance

- zustand (TypeScript and JavaScript) and Sphinx (Python), both public and pinned:
  `docs/test-runs/sprint-5.md`.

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
