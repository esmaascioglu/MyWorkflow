# EsWorkflow

A local "brain" for AI coding agents. It turns a Python codebase into a code graph, writes a
vault of short notes about it, and uses both to guard the edits that Claude Code makes: code that
you flag red stops the agent and asks you, code flagged orange gives the agent a short card
about the code before it edits.

Everything stays on your machine, in one folder that git ignores. EsWorkflow never changes a file
that git tracks, and it never imports or runs the code it indexes: it parses files as text.

Status: sprint 2. Sprint 1 built the graph, the skeleton vault, keyword search, flags, path rules,
the Claude Code edit gates and `es check`. Sprint 2 adds the `brain` MCP server (eleven tools),
node cards with memories and past mistakes, shared memory (notes, mistakes, lessons, handoff,
episodes), the end-of-session review forced by a stop hook, four skills, and the Codex adapter
with `es approve`. Embeddings and vault sync come in sprint 3; see `docs/sprints/`.

## Install

Python 3.11 or newer and `git` are needed. macOS and Linux.

```sh
uv tool install .          # installs the `es`, `es-hook` and `es-mcp` commands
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
| `es setup claude` | Writes the Claude Code hook settings, MCP config and skills (done by `es cc` when missing) |
| `es setup codex`, `es cx [ARGS]` | The same for Codex |
| `es approve TARGET [--minutes N]`, `es approve --list` | Allow one edit of a red-flagged node or file |
| `es handoff [--json]` | The newest handoff |
| `es note add TEXT [--node ID]` | A fact from you, shown on the node's card |
| `es mistake add --kind K --what TEXT [--node ID] [--detected-by user\|reviewer\|ci]`, `es mistake list` | Log a mistake a person or CI found |
| `es lesson list`, `es lesson accept ID`, `es lesson reject ID` | Repeated mistakes; accepting one creates a review rule |
| `es rule add --kind review --node ID --text TEXT` | An invariant for cards and the session review |
| `es mem search TEXT` | Keyword search over notes, episodes, mistakes and vault notes |

`es cc` runs `claude --settings .es/adapters/claude/settings.json --mcp-config
.es/adapters/claude/mcp.json --append-system-prompt-file .es/adapters/instructions.md`. Nothing is
written to `.claude/` in the repository, so a plain `claude` session there runs without the brain.

`es cx` starts Codex. `es setup codex` writes `.codex/hooks.json` and `.codex/config.toml` in the
repository root (only when git does not track them; existing untracked files are merged and backed
up to `.es/adapters/codex/backup/`) and lists both in `.git/info/exclude`. Codex runs project hooks
only after you trust them: run `/hooks` in Codex once. Codex cannot show a permission prompt from a
hook, so a red flag denies the patch; allow one edit with `es approve <node or file>`.

`es setup claude` and `es setup codex` also install four skills at user level
(`~/.claude/skills/brain-*` and `~/.agents/skills/brain-*`). A skill folder that es did not write
is never overwritten.

### Sessions, review and handoff

- At session start the agent gets the handoff of the previous session (from either client).
- Before an edit it gets node cards: flag, invariants, callers, the last mistakes, recent notes.
- A session that changed code cannot end until it ran the review (`review_start`,
  `review_submit`); after two blocked stops es gives up, logs a mistake and writes a handoff.
- Generated files: `.es/vault/90-Sessions/handoff.md` and `.es/vault/95-Memory/past-mistakes.md`.

Known limit: the MCP server does not receive a session id from the client, so it uses the newest
open session of that client in the worktree. Two sessions of the same client in the same worktree
at the same time cannot be told apart; run parallel sessions in separate worktrees
(`git worktree add`).

## Where data lives

- `<repository>/.es/` (in the main worktree; linked worktrees share it): `brain.db` (SQLite: graph
  with history, flags, rules, notes registry, keyword index, hook log), `config.toml`, `vault/`
  (open it in Obsidian), `adapters/` and `logs/`.
- One line `.es/` in `.git/info/exclude`, so git ignores the folder. `.gitignore` is not touched.
- With Codex: `.codex/hooks.json` and `.codex/config.toml` (also in `.git/info/exclude`).
- Skills: `~/.claude/skills/brain-*/` and `~/.agents/skills/brain-*/`.
- Optional: `.git/hooks/pre-commit`, only if you run `es check --install-hook`.

Notes in `.es/vault` that you edit are never overwritten by `es init` or `es index`.

## Remove

```sh
rm -rf .es                                  # the brain folder
# delete the line `.es/` from .git/info/exclude
# delete .git/hooks/pre-commit if you installed it with es check --install-hook
rm -f .codex/hooks.json .codex/config.toml   # only if es setup codex created them
rm -rf ~/.claude/skills/brain-* ~/.agents/skills/brain-*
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
