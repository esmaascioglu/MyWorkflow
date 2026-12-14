# Architecture

EsWorkflow is one Python package, `esworkflow`, with three thin entry points over a library:

| Entry point | Module | Role |
|---|---|---|
| `es` | `cli.py` (click) | The developer's commands |
| `es-hook <provider> <event>` | `hooks/main.py` | Client hooks; standard library only; fails open |
| `es-mcp` | `mcp/server.py`, `mcp/tools.py` | The `brain` MCP server (eleven tools) |

All state is in `<main worktree>/.es/`: `brain.db` (SQLite, WAL), `config.toml`, `vault/`,
`evals/`, `adapters/`, `logs/`, `run/`. Linked worktrees share it; rows carry the branch.

## Module map

| Package | Modules | What they do |
|---|---|---|
| core | `paths`, `gitutil`, `config`, `db`, `brain`, `sessions`, `jobs`, `tokens`, `timeutil`, `globs`, `jsoncap`, `secrets` | Finding the brain, git calls, config, the connection and migrations, the context object, background worker |
| `graph` | `index`, `pass1_cache`, `query`, `impact`, `scope`, `export`, `model` | Run the language adapters, write snapshots and versioned nodes and edges, callers/callees, blast radius |
| `graph.lang` | `__init__` (protocol, registry, module id collisions), `treesitter`, `python/` (`builder`, `resolve`), `typescript/` (`extract`, `references`, `resolve`, `tsconfig`, `queries/`) | The language adapters: parse one file (pass 1), resolve one language family (pass 2) |
| `guard` | `gates`, `rules`, `flags`, `approvals`, `check`, `testrules` | The edit gates, hard rules (path, review, test), flags, one-time approvals, `es check` |
| `cards` | `card`, `budget`, `cache`, `warm`, `usage` | Node cards, per-edit and per-session budgets, card cache, `es check --context` |
| `memory` | `notes`, `mistakes`, `lessons`, `episodes`, `handoff` | Shared memory and the mistake log |
| `review` | `review` | Review packet and submission at session end |
| `vault` | `skeleton`, `sync`, `stale`, `knowledge`, `frontmatter`, `files`, `generated` | Generated notes, notes people write, stale notes |
| `search` | `fts`, `hybrid` | FTS5 keyword search, rank fusion with vectors |
| `embed` | `client`, `models`, `pipeline`, `chunks`, `store`, `similar`, `bench`, `server`, `query_cache` | Embedding server client, vector tables (`sqlite-vec`), benchmark |
| `enrich` | `job`, `prompt` | `[inferred]` notes from a model command |
| `adapters` | `claude_setup`, `codex_setup`, `skills` | Client settings, skills, the manifest of written files |
| `hooks` | `main`, `claude`, `codex` | Payload parsing and rendering per client |
| other | `overview`, `report/report`, `backup`, `purge` | `es status`/`why`/`history`, `es report`, `es backup`, `es purge` |

## Languages

Every part of the tool asks `graph.lang.language_for(path)` instead of checking for `.py`. The
registry holds one adapter per language (`python`, `typescript`, `javascript`); an adapter gives
the module id of a file, parses it into a `ParsedFile` (nodes, bindings, raw references), names
its test files and returns the resolver of its family. TypeScript and JavaScript are one family
with one resolver, so they import each other; families never link to each other. The index runs
pass 1 per file and pass 2 per family, each resolver seeing only its family's ids.

`graph.lang`, `lang/python` and `lang/typescript/__init__.py` import only the standard library.
Python is parsed with `ast`. TypeScript and JavaScript are parsed with tree-sitter from the
optional `typescript` extra; `lang/treesitter.py` is the only module that imports `tree_sitter`,
inside its functions, so a Python edit never loads it. Without the extra the files are skipped and
counted. Pass 1 results of non-Python files are cached in `pass1_cache`, and a file's interface
hash (`files.interface_hash`) decides whether other files must be resolved again after an edit.
How to add a language: `docs/adding-a-language.md`.

Rules: all database access goes through `esworkflow.db`; stored paths are repository-relative
POSIX strings; timestamps are UTC ISO 8601 with seconds; tokens are `ceil(len(text) / 4)`. The
hook path imports only the standard library and `esworkflow` modules that do the same.

## Tables by migration

| Migration | Tables (and columns added) |
|---|---|
| `001_core` | `meta`, `sessions`, `snapshots`, `files`, `nodes`, `node_versions`, `edges`, `session_changes`, `session_cards`, `flags`, `rules`, `docs`, `chunks`, `fts_chunks`, `hook_log` |
| `002_memory` | `approvals`, `notes`, `note_nodes`, `lessons`, `mistakes`, `mistake_nodes`, `reviews`, `episodes`, `handoffs`, `claims`, `card_cache`, `tool_log`; `sessions.last_message`, `hook_log.cache_misses` |
| `003_retrieval` | `embed_models`, `embed_cache`, `chunk_vectors`, `enrich_cache`, `jobs` (vector tables `vec_*` are created per model); `docs.mtime`, `docs.frontmatter` |
| `004_eval` | `test_runs`; `handoffs.rating`, `session_cards.detail`, `.tokens`, `.sent_at` |
| `005_query_cache` | `query_cache` |
| `006_languages` | `files.language`, `nodes.language`, `nodes.source_kind` (existing rows: `python`) |
| `007_hook_language` | `hook_log.language` |
| `008_pass1_cache` | `pass1_cache`; `files.interface_hash`; index `idx_edges_path` |

`node_versions` and `edges` carry `valid_from`/`valid_to` snapshot ids, so every past graph can
be read back. Derived data (`files` parse cache, `pass1_cache`, `card_cache`, vectors, `embed_cache`,
`enrich_cache`, `query_cache`) is rebuilt by `es index --rebuild [--drop-caches]`.

## The three gates

1. **Pre-edit** (`gates.pre_edit`, before every write). Path rules first: a denied path is denied.
   Then the touched nodes (from the file and the old text), their effective flags (a flag on a
   class or module covers what it contains) and the flags of their callers and callees. Any red
   flag without an approval gives `ask` (Claude Code shows its permission prompt with the reason)
   or `deny` (Codex, with the `es approve` command in the reason). Otherwise `allow`, with node
   cards for touched and orange neighbour nodes within the edit and session budgets.
2. **Post-edit** (`gates.post_edit`, after every write). Re-indexes the file, records the changed
   nodes in `session_changes`, and tells the agent about flagged callers of what changed.
3. **Stop** (`gates.stop`, when the agent wants to finish). If the session changed nodes that no
   submitted review covers, it blocks with the review instruction. After two blocks it lets the
   session end, logs a mistake and writes a mechanical handoff.

Every gate is wrapped by `hooks/main.run`: an exception is logged to `.es/logs/hook-errors.log`
and `hook_log.error`, and the hook exits 0 with no output. No gate calls a model or the network.

## Data flow of one edit

```text
agent Edit tool ─► client PreToolUse hook ─► es-hook claude pre-edit (stdin JSON)
  hooks/claude.edit_request ─► gates.pre_edit
    rules.check_path ─► graph.index.seed_branch ─► touched_nodes ─► query.effective_flag
    ─► approvals.use ─► cards.budget.cards_for_edit (card_cache, session_cards)
  ─► hook_log row ─► JSON decision (allow + context | ask | deny) on stdout
client writes the file ─► PostToolUse ─► es-hook claude post-edit
  gates.post_edit ─► graph.index.index_files (new snapshot, node_versions, edges)
  ─► session_changes ─► impact_of_nodes(hops=1) ─► context about flagged callers
```

## Data flow of one session end

```text
agent stops ─► Stop hook ─► gates.stop: changes not covered by a review? ─► block with reason
agent ─► MCP review_start ─► packet: changed nodes, callers, invariants, required tests
agent checks, runs tests ─► MCP review_submit
  ─► mistakes (self-reported; violated invariants and missing or failing required tests as
     detected_by 'check') ─► lessons ─► reviews row ─► episode
  ─► after_review: embed the changed code (20 s budget), mark stale notes, queue enrichment
agent ─► MCP handoff_write (the brain-handoff skill) ─► handoffs row, vault handoff.md
agent stops again ─► gates.stop allows
SessionEnd hook ─► gates.session_end ─► sessions.end ─► episode ─► mechanical handoff if the
  agent wrote none
next SessionStart (either client) ─► gates.session_start ─► the handoff as context
```

Background work (embeddings, enrichment, card warming, vault sync) is queued in `jobs` and run
by one detached worker per brain (`es jobs run`, lock in `.es/run/`).
