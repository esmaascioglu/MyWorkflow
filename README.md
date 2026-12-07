# EsWorkflow

A local "brain" for AI coding agents. It turns a Python codebase into a code graph, writes a
vault of short notes about it, and uses both to guard the edits that Claude Code makes: code that
you flag red stops the agent and asks you, code flagged orange gives the agent a short card
about the code before it edits.

Everything stays on your machine, in one folder that git ignores. EsWorkflow never changes a file
that git tracks, and it never imports or runs the code it indexes: it parses files as text.

Status: sprint 3. Sprint 1 built the graph, the skeleton vault, keyword search, flags, path rules,
the Claude Code edit gates and `es check`. Sprint 2 added the `brain` MCP server (eleven tools),
node cards with memories and past mistakes, shared memory, the end-of-session review, four skills
and the Codex adapter. Sprint 3 adds optional embeddings with hybrid search, a benchmark to choose
a model, vault sync for notes you write in Obsidian, stale notes, similar mistakes by vector,
enrichment, and background jobs. See `docs/sprints/`.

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
| `es mem search TEXT` | Hybrid search over notes, claims, episodes and mistakes |
| `es mem sync`, `es mem stale`, `es mem verify NOTE` | Vault sync and stale notes |
| `es embed run`, `es embed use MODEL` | Embeddings (optional) |
| `es bench init`, `es bench embed --models A,B` | Choose an embedding model on your own code |
| `es enrich run`, `es enrich status` | Inferred notes by a language model (off by default) |
| `es jobs run`, `es jobs list`, `es jobs stop` | Background jobs |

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

## Embeddings and hybrid search (optional)

Everything works without embeddings: `locate` and `es mem search` then use keyword search.
EsWorkflow never loads a model itself; it talks HTTP to an embedding server that you start, on
any machine, through the OpenAI-compatible `/v1/embeddings` route.

| Server | Where it runs | Start (check the server's own help for current flags) |
|---|---|---|
| llama.cpp `llama-server` | macOS, Linux, Windows; CPU or GPU | `llama-server -m <model>.gguf --embeddings --pooling <mode> --port 8080` |
| vLLM | Linux with an NVIDIA GPU; Apple Silicon only through the vllm-metal backend (embedding support experimental) | `vllm serve <model> --runner pooling` |
| Ollama and other OpenAI-compatible servers | varies | base URL ending in `/v1` |
| A hosted provider | anywhere | needs an API key; sends chunk text off the machine |

`llama-server` is the reference setup because it behaves the same on every machine; use the
pooling mode the model's publisher recommends. Then, in `.es/config.toml` (es init writes these
sections commented out):

EsWorkflow uses two roles: a **code** model for code chunks and code search, and a **text**
model for notes, claims, episodes and mistakes (`active` sets one model for both):

```toml
[embed]
code = "code-local"
text = "text-local"

[embed.models.code-local]
base_url = "http://127.0.0.1:8081/v1"   # e.g. llama-server with a code embedding model
model = "<code model id on that server>"
kind = "local"

[embed.models.text-local]
base_url = "http://127.0.0.1:8082/v1"   # a second llama-server with a text embedding model
model = "<text model id on that server>"
kind = "local"
```

To have es start a local server that is down, give its model a `start_command` (a list of
arguments, or one string):

```toml
[embed.models.code-local]
base_url = "http://127.0.0.1:8081/v1"
model = "<code model id on that server>"
start_command = ["~/models/embed-servers.sh", "start"]   # or ["llama-server", "-m", ...]
```

es runs it, detached and with its output in `.es/logs/embed-server.log`, when the brain MCP
server starts with a session, and before `es jobs run` (embedding jobs), `es embed run`,
`es embed use` and `es bench embed`, then waits until the server answers. It only starts servers
whose `base_url` is on this machine, never from a hook, and runs one command once for models that
share it. The server keeps running after the session ends; stop it yourself.

"OpenAI-compatible" only names the HTTP request format (`POST /v1/embeddings`); `llama-server`,
vLLM and Ollama all speak it locally, with no account and no cost. The code model also embeds
mistakes and claims, so they can be compared with code (similar past mistakes, outdated claims).

```text
es embed run                      # embed everything now (later runs embed only what changed)
es bench init                     # template eval set in .es/evals/retrieval.jsonl
es bench embed --models a,b       # code search: Recall@k, MRR, latency, throughput
es bench embed --models c,d --role text   # the same for notes, claims, episodes, mistakes
es embed use <model> --role code  # switch a role; the old model serves until the new is ready
es jobs list                      # background work (es init and es index queue embedding)
```

A hosted model (`kind = "hosted"`) takes `api_key_env` (the name of the variable that holds the
key, never the key) and `allow_paths`: only chunks under those paths are sent. Session notes,
mistakes and episodes have no path; they are sent only when `allow_paths` contains `"memory"`.

Vectors need a Python that can load SQLite extensions (`sqlite-vec`). The python.org macOS
installers cannot; a Python from `uv python install` or Homebrew can. `es status` says when
vectors are off for this reason; keyword search keeps working.

## Notes you write, stale notes, enrichment

- Write notes in `.es/vault` with YAML frontmatter (`anchors.node_ids`, `summary`,
  `contract.invariants`, `relations`, `quality.gaps`, `flags`, ...) and claim lines such as
  `- Floors come from config [verified] ^c-001`. `es mem sync` (also run by `es index`, the review
  and, in the background, at session start) brings them into the cards and the review.
- A note with `anchors.node_hashes` becomes stale when that code changes; cards mark its lines
  `(stale)`. `es mem stale` lists them; `es mem verify <note>` stores the current hashes after you
  checked the note.
- `es enrich run [--max-nodes N]` asks a language model (by default the Claude CLI in print mode,
  with no tools) to describe important nodes as `[inferred]` claims. It sends their code to your
  agent provider. With a Claude subscription login it counts against the subscription's usage
  limits, not money; es removes `ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` from the
  command's environment so a pay-per-use key is never used (unless `[enrich] allow_api_key =
  true`). Answers are cached per code version; a note you edited is never overwritten. `[enrich] enabled = true` queues it from
  `es init` and after reviews.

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
