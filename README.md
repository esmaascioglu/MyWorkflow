# EsWorkflow

A local "brain" for AI coding agents. It turns a Python codebase into a code graph, writes a
vault of short notes about it, and uses both to guard the edits that Claude Code makes: code that
you flag red stops the agent and asks you, code flagged orange gives the agent a short card
about the code before it edits.

Everything stays on your machine, in one folder that git ignores. EsWorkflow never changes a file
that git tracks, and it never imports or runs the code it indexes: it parses files as text.

Status: sprint 1 (graph, skeleton vault, keyword search, flags, path rules, Claude Code pre-edit
and post-edit gates, `es check`). The MCP server, memory, handoff and Codex support come later;
see `docs/sprints/`.

## Install

Python 3.11 or newer and `git` are needed. macOS and Linux.

```sh
uv tool install .          # installs the `es` and `es-hook` commands
# or, for development:
uv sync && uv run es --version
```

## Use

Run these inside any git repository that contains Python code:

```text
es init --scope apps/shop     # builds .es/, the code graph, a skeleton vault, a keyword index
es status                     # node, edge and note counts
es impact shop/pricing/rules.py
es flag shop.api.routes.get_offer red --reason "public offer endpoint"
es cc                         # starts Claude Code with the pre-edit and post-edit gates attached
```

`--scope` may be given several times and defaults to the whole repository (`.`). An agent edit
that touches a red-flagged node, or a function that calls or is called by one, now shows Claude
Code's permission prompt with the reason. Orange flags add a node card to the agent's context.

Other commands:

| Command | What it does |
|---|---|
| `es index [--rebuild]` | Catch up with the working tree, refresh notes and chunks |
| `es why TARGET` | Kind, place, flag, callers, callees and tests of a node or file |
| `es history [TARGET]` | Versions of a node or file, or the last snapshots |
| `es flag [NODE LEVEL --reason TEXT]` | List flags, or set `red`, `orange`, `watch`, or `none` to remove |
| `es rule add --kind path --deny GLOB --text TEXT` | A hard rule: agents may not write matching paths |
| `es rule list`, `es rule remove ID` | Built-in rules `r-000` (no edits in `.es/`) and `r-001` (no edits outside the repo) cannot be removed |
| `es check [TARGET] [--staged] [--strict]` | Brain folder, path rules, red flags and syntax of your changes |
| `es check --install-hook` | Adds a git pre-commit hook that runs `es check --staged` |
| `es setup claude` | Writes the Claude Code hook settings (done by `es cc` when missing) |

`es cc` runs `claude --settings .es/adapters/claude/settings.json --append-system-prompt-file
.es/adapters/instructions.md`. Nothing is written to `.claude/`, so a plain `claude` session in the
same repository runs without the brain.

## Where data lives

- `<repository>/.es/` (in the main worktree; linked worktrees share it): `brain.db` (SQLite: graph
  with history, flags, rules, notes registry, keyword index, hook log), `config.toml`, `vault/`
  (open it in Obsidian), `adapters/` and `logs/`.
- One line `.es/` in `.git/info/exclude`, so git ignores the folder. `.gitignore` is not touched.
- Optional: `.git/hooks/pre-commit`, only if you run `es check --install-hook`.

Notes in `.es/vault` that you edit are never overwritten by `es init` or `es index`.

## Remove

```sh
rm -rf .es                                  # the brain folder
# delete the line `.es/` from .git/info/exclude
# delete .git/hooks/pre-commit if you installed it with es check --install-hook
uv tool uninstall esworkflow
```

## Development

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
uv run python scripts/bench_hook.py          # hook latency (median and 95th percentile)
```

Design notes: `docs/product-spec.md`, `docs/guardrail-and-eval.md`, the sprint plans in
`docs/sprints/` and the decision log in `docs/DECISIONS.md`.
