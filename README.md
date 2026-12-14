# EsWorkflow

A local "brain" for AI coding agents (Claude Code and Codex) working on Python, TypeScript and
JavaScript code. It turns the codebase into a code graph with history, keeps a vault of short notes about it, and uses both to
guard the agent's edits:

- code you flag **red** stops the agent and asks you before it is edited;
- code flagged **orange** gives the agent a short card (callers, invariants, past mistakes) first;
- hard rules deny paths, require invariants or run tests;
- a session that changed code reviews itself before it may end, and leaves a handoff for the next;
- mistakes are logged, repeated ones become lessons, and `es report` measures all of it.

Everything stays on your machine, in one folder that git ignores. EsWorkflow never changes a file
that git tracks, and it never imports or runs the code it indexes: it parses files as text.

Version 0.2.0. Design: `docs/product-spec.md`; internals: `docs/ARCHITECTURE.md`; changes:
`CHANGELOG.md`.

## Install

Python 3.11 or newer and `git`. macOS (arm64, x86_64) and Linux.

```sh
uv tool install .                  # installs the `es`, `es-hook` and `es-mcp` commands
uv tool install '.[typescript]'    # the same, plus TypeScript and JavaScript
es --version
```

For development: `uv sync && uv run es --version` (add `--extra typescript` for the second
language family).

The `typescript` extra installs `tree-sitter` and its TypeScript and JavaScript grammars as
wheels (macOS arm64 and x86_64, Linux). Without it, TypeScript and JavaScript files are skipped
and counted, path rules still apply to them, and `es status` shows the install command. Python
files never load tree-sitter.

## Languages

| Language | Level | What works | Known gaps |
|---|---|---|---|
| Python | 3, project-aware | Modules, classes, functions, methods; imports (source roots, relative imports, re-exports), calls, `self`/`super`, inheritance, local instances; tests (pytest) with run commands | Dynamic dispatch, `getattr`, decorators that replace functions, dependency injection; syntax newer than the Python that runs EsWorkflow (the index report says which Python to use) |
| TypeScript, JavaScript (extra `typescript`) | 3, project-aware | Functions, `const` arrows, classes, methods, interfaces and enums; relative imports with the TypeScript extension rules, `index` files, `export ... from` and `export *`, `const` aliases, CommonJS `require`; calls, `new`, JSX components, `this`/`super`, `extends`; `tsconfig.json`/`jsconfig.json` `paths` and file lists; test files (`*.test.*`, `*.spec.*`, `__tests__/`) in review packets | No type inference (method calls on parameters and on call results stay unresolved); `extends`, project references, workspaces and package `exports` are not followed; `module.exports`; no type-level edges; Vue and Svelte files; tests are listed without a run command |

Levels: 0 path rules only, 1 structure (nodes, no call edges), 2 calls through relative
imports, 3 project-aware (the project's own module resolution, read from its configuration).
TypeScript and JavaScript import each other; there are no edges between Python and them. To add a
language: `docs/adding-a-language.md`.

Vectors (optional, see below) need a Python that can load SQLite extensions. The python.org macOS
installers cannot; a Python from `uv python install` or Homebrew can.

## Quick start

Inside a git repository with Python, TypeScript or JavaScript code:

```text
es init --scope apps/shop     # .es/, the code graph, a skeleton vault, a keyword index
es status                     # counts and a health block with a fix per problem
es why shop.pricing.rules.apply_pricing_rules
es impact shop/pricing/rules.py
es flag shop.pricing.rules.apply_pricing_rules red --reason "prices customers pay"
es cc                         # Claude Code with the brain attached
```

`--scope` may be given several times and defaults to the whole repository. Every command has
`--help` with an example.

`es init` enables each language it finds whose parser is installed (`[project] languages` in
`.es/config.toml`) and prints files, nodes, edges and the share of resolved call targets per
language. TypeScript path aliases from `tsconfig.json` are followed by default
(`[typescript] path_aliases = false` turns that off).

## Working with Claude Code

`es cc [ARGS]` runs `claude --settings .es/adapters/claude/settings.json --mcp-config
.es/adapters/claude/mcp.json --append-system-prompt-file .es/adapters/instructions.md` plus your
arguments (`es cc --continue`). It writes these files with `es setup claude` when they are
missing. Nothing is written to `.claude/` in the repository, so a plain `claude` there runs
without the brain.

The session gets:

- **hooks** (`es-hook`): before an edit, the gates; after it, the graph update; at start, the last
  handoff; at stop, the review requirement; at compaction and end, the episode and handoff;
- **the `brain` MCP server** (`es-mcp`), eleven tools: `locate`, `node_card`, `impact`,
  `history`, `note_add`, `mistake_log`, `mistake_get`, `handoff_read`, `handoff_write`,
  `review_start`, `review_submit`;
- **four skills** at user level (`~/.claude/skills/brain-*`): edit, notes, review, handoff. A skill
  folder that es did not write is never overwritten.

## Working with Codex

`es cx [ARGS]` starts Codex. `es setup codex` writes `.codex/hooks.json` and `.codex/config.toml`
in the repository root, only when git does not track them; existing untracked files are merged
and backed up to `.es/adapters/codex/backup/`. Both are listed in `.git/info/exclude`. Skills go
to `~/.agents/skills/brain-*`.

Codex runs project hooks only after you trust them: run `/hooks` in Codex once. Codex cannot show
a permission prompt from a hook, so a red flag denies the patch; allow one edit with
`es approve <node or file>`.

## Flags, rules and approvals

| Command | What it does |
|---|---|
| `es flag NODE red\|orange\|watch --reason TEXT` | Red asks you before an edit of the node, its callers or callees; orange sends a card; watch only records. `none` removes; `es flag` lists |
| `es approve TARGET [--minutes N]` | Allow one edit of a red node or file within N minutes (Codex cannot show a prompt) |
| `es rule add --kind path --deny GLOB --text TEXT` | Agents may not write matching paths |
| `es rule add --kind review --node ID --text TEXT` | An invariant: shown on cards, checked by the session review |
| `es rule add --kind test --command CMD --paths GLOB --text TEXT` | A test that must pass when matching code changes; `es check` runs it, the review requires it |
| `es rule list`, `es rule remove ID` | Built-in `r-000` (no edits in `.es/`) and `r-001` (no edits outside the repository) stay |
| `es check [--staged] [--strict] [--no-tests]` | Brain folder, path rules, test rules, red flags, syntax and graph freshness of your changes |
| `es check --install-hook` | A git pre-commit hook that runs `es check --staged` |
| `es check --context [--session ID]` | How much hook context a session received, against its budget |

Test rules run without a shell, with a timeout (300 s unless `--timeout`), from the repository root
or `--cwd`. A failing test rule fails `es check` and logs a `broke_invariant` mistake for the
sessions that touched the code.

Hook context has two budgets: `cards.hook_budget_tokens` per edit and a session budget of
`cards.session_share` (5%) of `cards.context_window_tokens` (200,000). A session at its budget
receives brief cards only; red flags still stop edits.

## The review, the mistake log and the report

- A session that changed code cannot end until it ran the review (`review_start`,
  `review_submit`): changed nodes, their callers, invariants and required tests. After two blocked
  stops es gives up, logs a mistake and writes a handoff.
- The next session, in either client, starts with that handoff. Rate it with
  `es handoff rate good|bad`.
- Mistakes the agent reports are logged by the review. Log the ones it missed yourself:
  `es mistake add --kind missed_caller --what "..." --node ID --detected-by user`.
- Mistakes of one kind on the same code (or, with embeddings, similar ones) add up to a lesson. `es lesson list`; `es lesson
  accept ID [--as test --command CMD]` turns it into a review or test rule.
- `es report [--weeks 4] [--provider claude|codex] [--out FILE]` prints agent quality (escaped,
  self-caught and repeated mistakes), guardrail quality (stop approvals, hook latency), retrieval
  and memory, per ISO week and provider. `--set-baseline` stores the numbers to compare against.
  The measurement routine is in `docs/eval/README.md`.

Generated vault files: `.es/vault/90-Sessions/handoff.md` and `.es/vault/95-Memory/past-mistakes.md`.

## Notes, search and enrichment

- Write notes in `.es/vault` (open it in Obsidian) with YAML front matter (`anchors.node_ids`,
  `summary`, `contract.invariants`, ...) and claim lines such as
  `- Floors come from config [verified] ^c-001`. `es mem sync` (also run by `es index` and the
  review) brings them into cards. Notes you edit are never overwritten.
- A note with `anchors.node_hashes` becomes stale when that code changes. `es mem stale` lists
  them; `es mem verify NOTE` records that you checked one.
- `es note add TEXT --node ID` stores a fact; `es mem search TEXT` searches notes, claims,
  episodes and mistakes.
- `es enrich run [--max-nodes N]` asks a language model (by default the Claude CLI in print mode,
  without tools) to describe important nodes as `[inferred]` claims. It sends their code to that
  provider. es removes `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` from the command's
  environment, so a subscription login is used, not a pay-per-use key (unless `[enrich]
  allow_api_key = true`). Off unless you run it or set `[enrich] enabled = true`.

## Embeddings (optional)

Everything works without embeddings: search is then keyword only. EsWorkflow never loads a model;
it calls an embedding server through the OpenAI-compatible `POST /v1/embeddings` route.

| Server | Where it runs | Start (check the server's own help for current flags) |
|---|---|---|
| llama.cpp `llama-server` | macOS, Linux, Windows; CPU or GPU | `llama-server -m <model>.gguf --embeddings --pooling <mode> --port 8081` |
| vLLM | Linux with an NVIDIA GPU (Apple Silicon only through vllm-metal, experimental) | `vllm serve <model> --runner pooling` |
| Ollama and other OpenAI-compatible servers | varies | base URL ending in `/v1` |
| A hosted provider | anywhere | needs an API key; sends chunk text off the machine |

`llama-server` is the reference setup. There are two roles: a **code** model for code chunks,
mistakes and claims, and a **text** model for notes and episodes. In `.es/config.toml`:

```toml
[embed]
code = "code-local"
text = "text-local"

[embed.models.code-local]
base_url = "http://127.0.0.1:8081/v1"
model = "<code model id on that server>"
start_command = ["llama-server", "-m", "<code model>.gguf", "--embeddings", "--port", "8081"]

[embed.models.text-local]
base_url = "http://127.0.0.1:8082/v1"
model = "<text model id on that server>"
```

`start_command` is optional: es starts a local server that is down when the MCP server starts and
before embedding commands, never from a hook. The server keeps running; stop it yourself.

```text
es embed run                                 # embed what has no vector yet (es index queues it)
es bench init                                # template eval set in .es/evals/retrieval.jsonl
es bench embed --models a,b [--role text]    # Recall@k, MRR, latency, throughput on your code
es embed use <model> --role code             # switch; the old model serves until the new is ready
es jobs list                                 # background work
```

Choose the model with the benchmark on your own code: write 30 or more real questions with the
nodes that answer them into the eval set first. Search queries are cached, so a repeated query
does not wait for the model.

A hosted model (`kind = "hosted"`) takes `api_key_env` (the name of the variable, never the key)
and `allow_paths`: only chunks under those paths are sent; memory is sent only when `allow_paths`
contains `"memory"`.

## Where data lives and how it is protected

- `<main worktree>/.es/` (linked worktrees share it), mode 0700: `brain.db` (SQLite: the graph with
  history, flags, rules, notes registry, search index, sessions, mistakes, hook log),
  `config.toml`, `vault/`, `evals/`, `adapters/` and `logs/`.
- One line `.es/` in `.git/info/exclude`; `.gitignore` is not touched.
- With Codex: `.codex/hooks.json` and `.codex/config.toml`, also excluded.
- Skills: `~/.claude/skills/brain-*/` and `~/.agents/skills/brain-*/`.
- Optional: `.git/hooks/pre-commit` (`es check --install-hook`).
- Backups: `~/.es-backups/` (folders 0700, files 0600).

Code is sent off the machine only by what you configure: enrichment (to your agent provider) and a
hosted embedding model (limited by `allow_paths`). Hooks never call a model or the network, and a
hook that fails lets your work go on. Text from code, notes and tool results is treated as data;
it never changes a gate decision.

When you use EsWorkflow on code that someone else owns, that owner's rules for tools and AI
providers apply, and following them is your responsibility.

## Backup, purge, uninstall

```text
es backup [--to DIR] [--keep 5]      # database (consistent while es writes), config, vault, evals
es backup --list
es backup --restore DIR [--force]    # --force first backs up the brain it replaces
es purge --dry-run                   # the plan: exactly what es wrote
es purge [--skills]                  # remove it; files you changed are kept or only cleaned
uv tool uninstall esworkflow
```

`es purge` removes `.es/`, the exclude lines, the Codex files and the pre-commit hook es wrote
(and with `--skills` the unchanged user-level skills). Backups are not touched.

## Known limits

- The graph is static: calls through dynamic dispatch, `getattr`, decorators that replace
  functions or dependency injection are not seen. Treat impact as a lower bound.
- Python, TypeScript and JavaScript only (see Languages). A language needs its parser: the
  `typescript` extra for TypeScript and JavaScript.
- The MCP server gets no session id from the client: it uses the newest open session of that
  client in the worktree. Run parallel sessions of the same client in separate worktrees
  (`git worktree add`).
- Hook latency is mostly Python start-up (about 100 ms); p95 is 110–185 ms on the repositories
  measured, Python and TypeScript (`docs/test-runs/sprint-5.md`).

## Development

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
uv run python scripts/bench_hook.py                      # hook latency (median, p95)
uv run python scripts/make_synthetic_repo.py /tmp/synth  # a 2,000-module repository
uv run python scripts/make_synthetic_repo.py /tmp/synth-ts --language typescript
```

Plans: `docs/sprints/`. Decisions and measurements: `docs/DECISIONS.md`. Acceptance runs:
`docs/test-runs/`. Adding a language: `docs/adding-a-language.md`.
