# EsWorkflow: Product Spec

Exported from the online product spec on 2026-12-06. Diagrams and wireframes are not part of this export; each one is replaced by a one-line note.

EsWorkflow is a local companion for AI coding agents. It turns a codebase into a graph, links that graph to short notes that people can read, and uses both to guard, review and remember the work that Claude Code or Codex does in the repo.

## Summary

EsWorkflow is a design, not yet a working product. Nothing in this spec has been validated on real code. It is a personal, project-agnostic tool: it belongs to the developer, not to an employer or to one codebase, and it can be used in any repository the developer works in.

- **What it is.** A local "brain" for coding agents. It keeps a code graph, a vault of short notes and a memory of past sessions in one SQLite file. Agents and people reach it through a CLI (`es`), hook scripts and a local MCP server.
- **Who it is for.** Software and ML engineers who use Claude Code or Codex inside an existing codebase, especially one they did not write.
- **What it does.**
  - Explains code: what a function is for, who owns it, why it looks the way it does, how it changed.
  - Guards edits: marks critical code with flags and hard rules, and stops or warns the agent before it changes that code.
  - Reviews work: at the end of each session the agent checks its own change against the notes and tests, and logs every mistake.
  - Remembers: carries the state of the work from one session to the next, and from one provider to the other.
- **How it starts.** One command per repository, `es init`, builds the graph and a first vault in a folder that git ignores.
- **First build.** Three weeks of build and one week of measurement. See Build plan.

## Why this product exists

Coding agents write code fast, but they work without the context that an experienced engineer on the team carries in their head. Five problems follow from that.

| Problem | What EsWorkflow does about it |
| --- | --- |
| The agent changes a function without knowing who calls it or how critical it is. | Computes the affected nodes from the code graph and shows flags before the edit. |
| The reason code looks the way it does lives in people's heads, old pull requests and chat threads. | Keeps short notes per node: purpose, invariants, owner, decisions, recent changes. |
| Every session starts cold. Switching from Claude Code to Codex loses the thread. | Writes a handoff record at the end of each session and reads it at the start of the next, for either provider. |
| Agents repeat the same mistakes, and nobody counts them. | Logs each mistake with who caught it, merges repeats into lessons, and turns frequent lessons into rule proposals. |
| Documentation drifts away from the code. | Stores a hash of the code each note describes and marks the note stale when the code changes. |

The product does not try to make the agent smarter. It gives the agent the right fact at the moment it is about to act, and it checks the result afterwards.

## Goals, non-goals and users

The first version serves one engineer on one machine and works the same way with Claude Code and Codex. It runs on macOS and Linux and does not depend on one kind of hardware.

**Goals**

- Set up any repository with one command, without changing a file that git tracks.
- Show the blast radius of a change before and after the edit.
- Stop the agent at code marked red, and warn at code marked orange.
- Make every session end with a review and a log of mistakes.
- Move the state of the work between sessions and between providers.
- Keep everything on the developer's machine by default.
- Let developers choose their embedding model with a benchmark on their own code.

**Non-goals for the first version**

- It does not replace tests, CI or human code review.
- It is not a hosted service and has no team sharing. Flags and rules belong to one developer.
- It does not merge, push or deploy anything.
- It reads Python only. Other languages come later.
- The nightly "dream" (an agent that reflects on the day and posts ideas) and memory decay are out of scope.
- The graphical UI is a design mock. The first version ships the CLI, the hooks and the MCP server.

**Users and scenarios**

| User | Scenario | What they use |
| --- | --- | --- |
| Engineer new to a codebase | Understand a system in the first week | Graph, notes, `es why`, `es history` |
| Engineer working with an agent | Change code without breaking critical paths | Flags, hard rules, gates, `es impact` |
| Engineer who switches tools | Start in Claude Code, continue in Codex | Handoff record, shared skills, shared MCP |
| Engineer reviewing agent work | See what changed and what was checked | Session review, mistake log, eval report |

## How it works

All logic lives in one Python package with a core library and three thin faces. The agent and the developer never touch the database or the vault directly.

**Components**

- **Core library.** Builds the graph, computes impact, evaluates flags and rules, stores memory, talks to the embedding server.
- **Hook scripts.** Small programs that the agent client runs at fixed moments: before an edit, after an edit, at the end of a turn, at the start of a session. They call the core library directly so they stay fast.
- **MCP server.** A local process that gives the agent tools such as `node_card`, `impact`, `handoff_read` and `review_start`.
- **`es` CLI.** The same functions for the developer in the terminal.
- **SQLite file.** The single store for graph, vectors and memory.
- **Obsidian vault.** Markdown notes that people read and edit. A sync step copies their structured parts into SQLite.
- **Embedding server.** A local or hosted model behind one HTTP API.

**The path of one edit**

1. The developer sends a prompt to Claude Code or Codex.
2. The agent finds the code. It may call `locate` and `node_card`.
3. The agent plans an edit. The pre-edit hook looks up the nodes in that file, their flags and their callers.
4. On a red flag the edit stops and the developer is asked. On an orange flag the agent gets a context card and continues.
5. The edit is written. The post-edit hook re-parses the file and reports the affected nodes.
6. At the end of the session the agent runs a review through the MCP server, logs mistakes and writes a handoff record.
7. The next session, in either provider, starts by reading that record.

> Diagram in the online spec (not exported): architecture · three faces over one core, three stores below

Hooks, the MCP server and the CLI are three ways into the same core library. The core library is the only part that touches the SQLite file, the vault and the embedding server.

None of this exists until a repository is set up. That happens once per repository with `es init`. See [Setting up a repository](#mr9sfxhnhny.48004).

## Core concepts

These terms have one meaning throughout the product.

| Term | Meaning |
| --- | --- |
| Node | One code entity: a module, class, function or method. Its id is the fully qualified Python path. |
| Edge | A directed link between two nodes: contains, imports, calls, inherits or references. |
| Snapshot | The graph at one commit on one branch. |
| Blast radius | The nodes that a change can affect: the changed nodes plus their callers, one or two hops away. |
| Flag | A mark on a node that says how careful the agent must be: red, orange or watch. |
| Hard rule | A project-wide rule that hooks check on every edit, for example "never write outside this directory". |
| Note | A markdown file in the vault that describes one or more nodes. |
| Claim | One sentence in a note, with a label that says how sure it is. |
| Node card | A fixed-format summary of one node, 150 to 500 tokens long, that is given to the agent just before an edit. It carries the flag, the invariants, recent memories and the last three mistakes. |
| Episode | The record of one agent session: what was asked, what changed. |
| Handoff | A short record of where the work stands, written for the next session. |
| Review | The check the agent runs at the end of a session against tests and invariants. |
| Mistake | One logged error by an agent, with who caught it. |
| Lesson | Several similar mistakes merged into one entry with a counter. |
| Vault | The folder of markdown notes, opened in Obsidian. |
| Brain | The whole system: core library, SQLite file, vault and MCP server. |

## Setting up a repository

A repository needs one setup before the brain can help. At the start nothing exists: no graph, no vault, no database. `es init` creates all three in a brain folder inside the repository, and git ignores that folder.

```text
cd <repo root>
es init --scope apps/shop
```

**The brain folder**

```text
<repo root>/.es/
  config.toml     scope, embedding models, card budgets
  brain.db        graph, memory, vectors and caches (SQLite)
  vault/          the Obsidian vault, see Vault documents
```

- There is one `.es/` folder per repository. In a monorepo, `--scope` limits indexing to one project directory. More scopes can be added later.
- `es init` adds the line `.es/` to `.git/info/exclude`. Git then ignores the folder on this machine and no tracked file changes. The shared `.gitignore` is left alone, because a change to it would appear in the team's history.
- In a linked git worktree, `es` finds the main worktree and uses its `.es/` folder. Parallel sessions in separate worktrees share one brain.
- The folder is local to one machine. A second clone needs its own `es init`.

**What `es init` does**

| Step | What happens | Uses a model |
| --- | --- | --- |
| 1. Prepare | Finds the repository root and the scope, creates `.es/`, writes the exclude line and an empty database | No |
| 2. Graph | Parses every Python file in scope and writes nodes, edges and the first snapshot | No |
| 3. Skeleton vault | Writes the home note, one component note per package, and symbol notes for key symbols (the most called nodes). Skeleton notes hold only facts read from the code: signature, docstring, callers, callees and the tests that call the node | No |
| 4. Keyword index | Builds the FTS5 index over code and notes | No |
| 5. Embeddings | Embeds code and notes in the background, if an embedding model is configured | Embedding model |
| 6. Enrichment | When enrichment is switched on, a background job asks the agent client, in non-interactive mode, to write purpose, invariants and guardrail hints for the most important nodes. Every result is stored as an `[inferred]` claim | Agent provider |

Steps 1 to 4 run in the foreground. Steps 5 and 6 run in the background. They can be stopped at any time and continue where they stopped.

**What works after each stage**

- After step 2: `es impact`, flags, hard rules of kind `path`, and the pre-edit and post-edit gates.
- After step 4: `es why` and `locate` with keyword search. Node cards carry structural facts only.
- After step 5: hybrid search and the lookup of similar past mistakes.
- After step 6: node cards with purpose and invariants for the enriched nodes.

**Rules for setup**

- Enrichment order is by risk: flagged nodes first, then the nodes with the most callers. `--max-nodes` caps the first run.
- A node without an enriched note is queued when a session touches it, so coverage grows where the work happens.
- Enrichment sends source code to the agent provider. This is the same provider that already sees the code during normal work. Enrichment also costs tokens, so it has its own cap in `config.toml`.
- `es init` is safe to run again. It skips files whose content hash is unchanged and never overwrites a note that a person edited.
- `es status` reports progress: nodes and edges, notes, the share of nodes with an enriched note, the share of chunks embedded, and the jobs that are waiting.
- No setup time has been measured yet. The expectation is that the graph takes seconds to minutes, and that embeddings and enrichment take longer and depend on the size of the scope.

## Code graph

The codebase is stored as a directed multigraph in node-link form. Every other part of the product refers to code by the node ids defined here.

```json
{
  "directed": true,
  "multigraph": true,
  "graph": {"repo": "demo-shop", "scope": "apps/shop", "base_commit": "a1b2c3d", "id_scheme": "python-fqn-v1"},
  "nodes": [
    {"id": "shop.pricing.rules.apply_pricing_rules",
     "name": "shop.pricing.rules.apply_pricing_rules",
     "kind": "function", "path": "shop/pricing/rules.py",
     "start_line": 40, "end_line": 58, "external": false,
     "text": "def apply_pricing_rules(price, item, features): ..."}
  ],
  "edges": [
    {"source": "shop.api.routes.get_offer",
     "target": "shop.pricing.rules.apply_pricing_rules",
     "type": "calls", "key": 0, "path": "shop/api/routes.py", "line": 52}
  ]
}
```

**Nodes**

| Field | Meaning |
| --- | --- |
| `id` | Fully qualified Python symbol path, as the code imports it. Methods are `module.Class.method`. Nested functions are `module.outer.inner`. |
| `name` | Readable name, equal to `id`. |
| `kind` | `module`, `class`, `function`, `method`, or `unresolved`. |
| `text` | Full source of the definition at `base_commit`. |
| `path`, `start_line`, `end_line` | Where the definition is. |
| `external` | `true` for symbols outside the indexed scope, such as shared libraries. Their `text` is empty. |

**Edges**

| Type | From, to | Notes |
| --- | --- | --- |
| `contains` | module to class or function, class to method | Structure. |
| `imports` | module to imported module or symbol |  |
| `calls` | function or method to the callee | Resolved statically through imports, `self` and class attributes. Best effort. |
| `inherits` | class to base class |  |
| `references` | a symbol that is used but not called | Callbacks, constants, type hints. |

`key` is 0, 1, 2 and so on for parallel edges between the same two nodes. A function that calls another one twice has two `calls` edges.

**Rules**

- The builder parses source files as text with the Python standard library `ast` module. It never imports or runs repository code, and it never changes a file that git tracks.
- A call target that cannot be resolved becomes `unresolved:<expression as written>`. The builder never guesses an id.
- Ids are produced by the builder only. Notes, flags and agents may use an id only if it exists in the graph.

**Snapshots and history**

- Each node version is stored once under the hash of its text, with the first and last snapshot in which it was valid.
- An unchanged node adds no new row, so keeping every snapshot is cheap.
- `es history <node>` reads these versions. A deleted node keeps its past versions.

**Known limits**

- Dynamic calls (`getattr`, dependency injection, plugin registries) stay unresolved. Their real targets are recorded by hand in the note for that node.
- SQL, configuration files, notebooks, data tables and model artifacts are not nodes. They are described in vault notes and linked to nodes with semantic relations.

## Vault documents

The graph records what the code is. The vault records what it means and what to be careful about. Notes are plain markdown files in an Obsidian vault at `.es/vault/`, inside the repository's brain folder, which git ignores.

**Folder structure**

```text
<repo root>/.es/vault/
  00-Home.md                 overview, system map, top 5 things to know
  01-Glossary.md             domain terms as used in the code
  02-Open-Questions.md       every open question, grouped by who can answer
  10-Components/<name>.md    one note per module group or package
  15-Symbols/<node id>.md    key symbols only; the file name is the node id
  20-Data/                   entities, data stores, data flows
  25-ML/                     problem framing, labels, features, models, serving, evaluation
  30-Flows/<flow>.md         critical flows, step by step
  40-Platform/               build, config, observability, testing
  50-Analysis/               trade-offs, bottlenecks, risks, opportunities, hotspots
  60-Decisions/<id>.md       decision records
  90-Sessions/handoff.md     the latest handoff, generated
  95-Memory/past-mistakes.md mistakes and lessons, generated
  _graph/                    graph JSON, stats, node map
  _bench/                    embedding benchmark reports
```

The `25-ML` folder is optional. It exists only when the indexed system contains machine learning.

Right after `es init`, the vault holds skeleton notes with facts read from the code. Purpose, invariants and guardrail hints arrive later: from people, or as `[inferred]` claims from the enrichment job. See [Setting up a repository](#mr9sfxhnhny.48004).

**Note types**

| Type | Holds |
| --- | --- |
| `system`, `component`, `symbol` | The structure of the code, anchored to node ids |
| `data`, `flow` | Data sources and end-to-end flows |
| `decision` | Context, options, the decision and its consequences |
| `episode` | What happened: an agent session, a pull request, an incident |
| `insight` | A proposed finding. It starts as `proposed` and becomes `accepted` only after a person approves it |
| `question` | An open question |
| `glossary` | Domain terms |

**Frontmatter**

Every note starts with the same core fields. Topic-specific details go into optional facets, so a new need adds a facet and does not change the schema.

```yaml
---
schema: vault/v1
doc_id: 01JEX8K2M3Q7            # stable id, independent of the file path
type: symbol
anchors:
  node_ids: [shop.pricing.rules.apply_pricing_rules]
  node_hashes: {shop.pricing.rules.apply_pricing_rules: "sha1:9f3c"}
  base_commit: a1b2c3d
summary: "Converts the model price to the final offer price."
contract:
  inputs: {predicted_price: {type: Decimal, unit: USD}}
  outputs: {offer_price: {type: Decimal, unit: USD}}
  invariants: ["offer_price <= predicted_price"]
  side_effects: none
facets:
  runtime: {path: request, state: stateless}
  config: [PRICING_MARGIN_PCT]
  security: {pii: false}
  ml: {role: serving}
quality:
  tested_by: [tests.pricing.test_rules.test_floor]
  gaps: ["region_adj has no test"]
evolution: {owners: [team-pricing], lifecycle: active}
relations:
  - {type: consumed_by, target: shop.api.routes.get_offer}
flags: {level: orange, reason: "pricing-critical"}
checks:
  - {id: chk-001, rule: "offer never above predicted price", kind: test, severity: block}
knowledge: {status: current, confidence: verified, last_verified: 2026-12-08}
---
```

**Claims**

The body of a note is a list of one-sentence claims. Each claim has a label and an Obsidian block id, so the memory layer can merge, contradict or retire single claims.

```markdown
- Region adjustment runs only when the flag is on. [verified] ^c-001
- Segment floors live in a dict in code, not in config. [inferred] ^c-002
```

**Rules**

- `[verified]` means read in code or proven by a test. `[inferred]` means concluded from names or structure. `[question]` means unknown.
- An agent can add a claim as `[inferred]` or as proposed. Only evidence (code, a test) or a person makes a claim `[verified]`.
- `node_hashes` stores the hash of each node's text when the note was written. When the code changes, the hash no longer matches and the note becomes `stale`.
- Structural relations (calls, imports) live in the graph. Semantic relations (`reads_from`, `writes_to`, `consumed_by`, `configured_by`, `tested_by`) live in the note. The two are never mixed.
- No secrets and no real customer data in notes. A note may say "secret present at \<path>" and nothing more.
- People edit notes in Obsidian. A sync step copies frontmatter and claims into SQLite. Agents and hooks read SQLite, not the markdown files.

## Storage: SQLite

One SQLite file per repository, `.es/brain.db`, holds the graph, the memory, the vectors and the caches. There is no separate graph database and no separate vector database.

```sql
-- graph
snapshots(id, branch, commit_sha, created_at)
nodes(id TEXT PRIMARY KEY, kind, path, start_line, end_line, external)
node_versions(node_id, content_hash, text, valid_from, valid_to)   -- snapshot ids
edges(source, target, type, key, path, line, valid_from, valid_to)
files(path, content_hash, indexed_at)                              -- parse cache

-- sessions
sessions(id, provider, worktree, branch, started_at, last_seen_at, ended_at)

-- guardrails
flags(node_id, level, reason, set_by, set_at)
rules(id, text, check_kind, severity, active, built_in, promoted_from_lesson)
approvals(id, target, granted_at, expires_at, used_by_session)     -- one-time approval of a red-flag edit
reviews(id, session_id, provider, changed_nodes, affected_nodes, items, tests_run, created_at)
mistakes(id, session_id, provider, kind, severity, detected_by,
         what, fix, lesson_id, created_at)
mistake_nodes(mistake_id, node_id)                                 -- lookup by node
lessons(id, text, kind, node_scope, count, last_seen, status, promoted_to)

-- memory
notes(id, session_id, kind, text, source, status, created_at)
note_nodes(note_id, node_id)                                       -- lookup by node
episodes(id, session_id, provider, branch, started_at, ended_at, summary, nodes, files)
handoffs(id, session_id, provider, branch, commit_sha, goal, done, in_progress,
         next, decisions, open_questions, resume_cmd, created_at, consumed_by)
docs(doc_id, path, type, node_ids, node_hashes, status, last_verified)
claims(id, doc_id, block_id, text, label, node_ids, updated_at)

-- retrieval
chunks(id INTEGER PRIMARY KEY, kind, ref_id, node_id, path, branch,
       content_hash, text, token_count, model_id, embedded_at)
vec_chunks USING vec0(chunk_id INTEGER PRIMARY KEY, embedding float[DIM],
                      kind TEXT PARTITION KEY, branch TEXT, top_dir TEXT)
fts_chunks USING fts5(text, content='chunks')

-- caches and jobs
embed_cache(content_hash, model_id, embedding)                     -- reuse across branches
card_cache(node_id, detail, card_key, text, token_count, built_at)
enrich_cache(content_hash, prompt_version, claims, created_at)
jobs(id, kind, target, state, attempts, error, created_at, finished_at)   -- embed and enrich queue

-- bookkeeping
hook_log(id, session_id, provider, event, node_ids, decision, tokens_added, ms, created_at)
meta(key, value)   -- schema_version, embed_model, embed_dim
```

Notes and mistakes are linked to nodes through `note_nodes` and `mistake_nodes`, so a node card can find the last three of each with one indexed query.

**Why SQLite**

- One file is easy to back up, encrypt, inspect and delete.
- Graph queries at repository scale (tens of thousands of nodes) run as recursive queries in milliseconds.
- Vector search uses the `sqlite-vec` extension and keyword search uses the built-in FTS5 module, so hybrid search needs no other service.

**Vector and metadata plan**

- **Chunk kinds.** `code` (one per node; long nodes are split), `claim`, `note`, `episode`, `mistake`.
- **When to embed again.** Only when `content_hash` or `model_id` changes. An unchanged node is never embedded twice.
- **Filter fields.** `kind`, `branch` and `top_dir` are stored in the vector table itself. In `sqlite-vec`, metadata columns can be used in the `WHERE` clause of a nearest-neighbor query, and a partition key shards the index ([sqlite-vec v0.1.6 release notes](https://newreleases.io/project/github/asg017/sqlite-vec/release/v0.1.6)). Everything else stays in `chunks`.
- **Branches.** A search covers the active branch and `main` by default.
- **Deleted code.** The chunk is kept and drops out of search, so history queries still work.
- **Model change.** A new model gets its own vector table. Vectors of different sizes never share a table.

**Operations**

- The file runs in WAL mode with a busy timeout, so several agent sessions can read while one writes.
- `meta.schema_version` drives migrations.
- The file contains source code. It is as sensitive as the repository. See Security and privacy.

## Embeddings and model benchmarking

The product does not ship with a fixed embedding model. Developers pick one by running a benchmark on their own code, and the model can run locally or at a hosted provider.

**One interface for every model**

The core library talks to any server that offers the OpenAI-compatible `/v1/embeddings` route. A model is one entry in the config file.

```toml
[embed]
active = "local"

[embed.models.local]
base_url = "http://127.0.0.1:8080/v1"   # any server that offers /v1/embeddings
model = "<embedding model id on that server>"
kind = "local"

[embed.models.hosted-example]
base_url = "https://api.example-provider.com/v1"
model = "example-embedding-model"
api_key_env = "EMBED_API_KEY"
kind = "hosted"
allow_paths = ["docs/", "vault/"]      # what may leave the machine
```

**Local serving**

- EsWorkflow never loads a model itself. It only calls `/v1/embeddings`, so the product has no hardware-specific code, and the choice of server belongs to the machine it runs on.
- `llama-server` from llama.cpp is the reference setup, because it runs the same way on macOS, Linux and Windows, on CPU or GPU. It serves a GGUF embedding model with the `--embeddings` flag and a pooling mode ([llama.cpp embeddings guide](https://mintlify.com/ggml-org/llama.cpp/inference/embeddings)).
- vLLM is the faster option on a Linux machine with an NVIDIA GPU. On Apple Silicon it needs the vllm-metal backend, whose text embedding support is marked experimental ([vllm-metal docs](https://docs.vllm.ai/projects/vllm-metal/en/latest/text_embedding_pooling/)).
- Any other local server with the same route, Ollama for example, works without code changes.
- Without an embedding server the product still works. `locate` uses keyword search only, and the lookup of similar mistakes by vector is off.

**Hosted providers**

- Off by default. A hosted model receives the text of every chunk it embeds, which means source code leaves the machine.
- `allow_paths` limits what may be sent. Switching a hosted model on is the developer's decision.

**The benchmark: `es bench embed`**

```text
es bench embed --models local-qwen,hosted-example --set evals/retrieval.jsonl
```

1. **Eval set.** A JSONL file with 30 to 50 real questions. Each line has a `query` and the `relevant` node ids. Questions come from the developer's own work, for example "where is the offer price capped?".
2. **Index.** For each model, the tool embeds the same chunks into a temporary vector table.
3. **Query.** It runs every question against each table, with and without keyword search.
4. **Report.** It writes a table to `_bench/` in the vault and prints it in the terminal.

| Metric | Meaning |
| --- | --- |
| Recall@5, Recall@10 | Share of questions whose relevant node is in the top 5 or top 10 |
| MRR | How high the first relevant node ranks on average |
| Query latency p50, p95 | Time to embed one query and search |
| Indexing throughput | Chunks embedded per second |
| Index size | Bytes on disk for the vector table |
| Cost per 1,000 chunks | For hosted models only |

**Choosing and switching**

- Pick the smallest model whose recall is close to the best one and whose latency fits the session-end budget.
- `es embed use <model>` builds a new vector table in the background and switches `meta.embed_model` when it is complete. The old table is dropped afterwards.
- Benchmark results from public leaderboards are a starting point only. The decision is made on the developer's own eval set.

**What is embedded and how it is searched**

- Code nodes, claims, notes, episode summaries and mistakes.
- `locate` combines keyword search and vector search and merges the two ranked lists. Graph neighbors of a strong hit get a small boost.
- Embedding never runs inside a pre-edit or post-edit hook. It runs at session end and in the background.

## Core logic

The core library is a set of small, deterministic procedures. A language model is involved only in the session review, in writing summaries and in the enrichment of notes after setup.

**1. Indexing**

- Full index: walk the scoped directory, parse each Python file, write nodes, edges and a snapshot.
- Incremental index: for a changed file, re-parse it, compare each node's text hash with the stored one, and write new versions only for nodes that changed.
- The index is also rebuilt from `git diff` against the last snapshot, so it stays correct even if a hook did not run.

**2. Impact**

- Input: a file, a node id, or the uncommitted changes.
- Walk the `calls`, `imports` and `inherits` edges backwards from the changed nodes, one and two hops.
- Attach the flag of every node found. Order the result by flag level, then by distance.

**3. Node card**

A node card is the only context that hooks add to the agent on their own. It has a fixed format. Its length follows what is known about the node, between 150 and 500 tokens.

```text
[node] shop.pricing.rules.apply_pricing_rules (function, 19 lines)
flag: orange (pricing-critical)
does: converts the model price to the final offer price
invariants: offer_price <= predicted_price (chk-001, test, block)
callers: 3, flagged: shop.api.routes.get_offer [red]
mistakes (last 3):
  - m-0142 2026-12-02 missed_caller, codex: get_offer was not updated; lesson L-07
recent memories (last 3):
  - 2026-12-03 [stated] region adjustment runs only when the flag is on
  - 2026-12-01 [inferred] segment floors live in a dict in code, not in config (stale)
tests: tests.pricing.test_rules.test_floor; gap: region_adj has no test
depends: configured_by PRICING_MARGIN_PCT
recent changes: 2026-11-05 by a teammate, PR #812, region floor
decisions: ADR-007 margin rules
open: is the floor per region or per state?
```

| Field | Source | Content |
| --- | --- | --- |
| `flag` | Flags | Level and reason |
| `does` | The note summary, or the docstring when no note exists | One line of purpose |
| `invariants` | The note contract and its checks | What must stay true, and the check that enforces it |
| `callers` | Graph | Number of callers, and the flagged ones by name |
| `mistakes` | Mistake log | The last three mistakes that match this code, each with its id |
| `recent memories` | Short notes added during sessions | The last three notes linked to this node, with date and label |
| `tests` | Graph and note | Covering tests and known gaps |
| `depends` | Semantic relations in the note | Config, data and services the node reads or writes |
| `recent changes` | Node history | Who changed the node last, and why if known |
| `decisions` | Decision notes | Linked decision records |
| `open` | Question claims | Open questions about the node |

**Size**

- A card is 150 to 500 tokens. The builder adds fields in the order above until the content ends or the budget is reached. Fields at the end are cut first.
- Size follows knowledge and risk, not only the length of the code. A long helper with no notes gets a short card. A short function with a flag, invariants and past mistakes gets a long one.
- One hook call adds at most 1,500 tokens of cards. Nodes that the edit touches directly get full cards, the most critical first. The remaining nodes get one line each, with the id, the flag and a pointer to `brain.node_card`.
- This keeps the output under the 10,000 characters that Claude Code allows for the context one hook adds. Longer output is replaced by a file path and a preview of the first 2,000 characters ([Claude Code hooks](https://code.claude.com/docs/en/hooks)), which is one more reason to put the most important fields first.

**Recent memories**

- Up to three notes that are linked to the node, newest first. Each line has the date and the label `stated` or `inferred`.
- If fewer than three notes are linked to the node itself, notes linked to its class or module fill the rest.
- These are the short notes that agents and people add during sessions with `note_add`. Claims from vault notes reach the card through `does`, `invariants` and `depends`.

**Mistakes**

- Up to three mistakes, newest first. Each line has the id, the date, the kind, the provider, one line of what happened and the lesson it belongs to.
- Selection order: mistakes on this node, then mistakes on its direct callers and callees, then, when embeddings are on, the most similar mistakes by vector. Mistakes of the last kind are marked `similar`.
- The id is a reference. `brain.mistake_get` returns the full record, including the fix.
- If no mistake matches, the field is left out.

**Other rules**

- There is no status line. When a fact comes from a stale note, its line ends with `(stale)`.
- A card is sent once per session, and again only if its content changed.
- Cards are written as plain facts, not as commands.

**4. Stale detection**

- A note is stale when the stored hash of one of its nodes differs from the current hash.
- With embeddings in place, a second signal is added: the similarity between the changed code and the claims about it drops below a threshold.

**5. Retrieval**

- `locate(query)` runs keyword search first. With embeddings, it also runs vector search and merges both lists.
- Results are node ids with one-line summaries, never full source.

**6. Handoff**

- Written at session end and before context compaction. Read at session start.
- If the agent did not write one, the core library builds a mechanical record from the changed files, the changed nodes and the last prompt.

**7. Session review**

- `review_start` returns the changed nodes, the affected nodes, their invariants and flags, the tests that cover them, and similar past mistakes.
- The agent runs the tests and judges each invariant.
- `review_submit` stores the result, updates vectors and marks stale notes.

**8. Lessons**

- A new mistake is matched to existing lessons by node overlap and, later, by vector similarity.
- A match increases the lesson's counter. At three, the core library proposes a hard rule or a check. A person approves or rejects it.

**9. Caching**

Every cache holds derived data. Deleting a cache changes speed and never changes a result. `es index --rebuild` clears all of them.

| Cache | Key | Dropped when | In the first version |
| --- | --- | --- | --- |
| Parse cache | File path and content hash | The file changes | Yes, phase 1 |
| Card cache | Node id, detail level and the node's content hash | The code, the flag, or a note, claim or mistake linked to the node changes | Yes, phase 2 |
| Embedding cache | Content hash and model id | The model is removed | Yes, phase 3 |
| Enrichment cache | Content hash and prompt version | The prompt version changes | Yes, phase 3 |
| Query embedding cache | Query text and model id | The model changes | Only if `locate` is too slow |
| Impact cache | Node id and snapshot | A new snapshot is written | Only if the pre-edit hook misses its budget |

- The card cache lets the pre-edit hook answer with one indexed read. Every write that changes a card deletes its cache row, so the next read builds the card again.
- The embedding cache means the same text is embedded once, even when it appears on several branches.
- The enrichment cache means an unchanged node is never sent to the agent provider twice.
- The last two caches are added only when measurements ask for them. Hook latency and query latency are tracked from the first phase.
- A semantic cache, which answers a new query with the stored result of a similar one, is not planned. It can return the wrong nodes, and the slow part of a query is the embedding call, which the query embedding cache would already cover.

**Budgets**

| Step | Budget |
| --- | --- |
| Pre-edit and post-edit hooks | Under 200 ms at the 95th percentile, no model calls |
| Node card | 150 to 500 tokens, by what is known about the node |
| Cards added by one hook call | 1,500 tokens in total |
| Context added by hooks | At most 5% of the context window per session |
| Handoff record | About 150 words |
| Session review | One pass, at session end |

## Guardrails

Guardrails act at three moments: before an edit, right after an edit, and at the end of the session. The first two are deterministic. The third is a review by the agent, backed by tests.

**Flags**

| Level | Effect on a direct edit | Effect when a caller or callee is edited |
| --- | --- | --- |
| Red | The edit stops. The developer must approve it. | The developer is told and must approve. |
| Orange | The edit continues. The agent receives the node card first. | The agent receives a short warning. |
| Watch | The edit continues. It is logged. | Logged. |

- Only the developer sets or removes a flag, with `es flag` or in the vault note. Agents have no tool for it.
- A flag has a reason, so the card can say why the code is sensitive.

How the developer approves a red-flag edit depends on the client. In Claude Code the pre-tool hook returns `ask`, and the client shows its own permission prompt. Codex does not support `ask` for this hook, so the gate denies the edit and names the command to run: `es approve <target>`. That approval is valid for one edit and for a few minutes.

**Hard rules**

Hard rules apply to the whole project. Examples:

- Never write outside the project directory.
- Never edit `get_offer` without approval.
- The offer must stay at or below the predicted price.

Each rule has a check kind: `path` (decided from the file path), `test` (a named test must pass), or `review` (the agent must confirm it in the session review). Rules of kind `path` and `test` do not depend on the agent's judgment.

One path rule is built in and cannot be removed: agents may not edit anything under `.es/`. The brain sits inside the working tree, so without this rule an agent's file tools could change notes, flags or the database directly.

**The three gates**

1. **Pre-edit gate.** A hook runs before the edit tool. It maps the target file to nodes, reads their flags, walks one hop of callers, and applies the hard rules. It returns allow, ask or deny, and may add node cards.
2. **Post-edit check.** A hook runs after the edit. It re-parses the file, records the changed nodes, and adds a short impact note if a flagged caller is affected. It cannot undo the edit.
3. **Session review.** When the agent tries to finish and code has changed, a stop hook checks that a review exists for this session. If not, it sends the agent back with the instruction to run one.

Both agent clients support this. In Claude Code, a pre-tool hook can deny a tool call and a stop hook can make the agent continue ([Claude Code hooks](https://code.claude.com/docs/en/hooks)). In Codex, a `PreToolUse` hook can deny an `apply_patch` file edit, and a `Stop` hook that returns a block decision creates a continuation prompt ([Codex hooks](https://learn.chatgpt.com/docs/hooks)).

A last gate does not depend on any agent: a git pre-commit hook runs `es check --staged`. The same check refuses a commit that contains a file from the `.es/` folder.

**Session review**

1. `review_start()` returns a packet: changed nodes, affected nodes, invariants, flags, covering tests, similar past mistakes.
2. The agent runs the listed tests and judges each invariant: `holds`, `violated` or `cannot_tell`.
3. `review_submit(items, skipped, mistakes)` stores the result. Items marked `cannot_tell` or `skipped` become open questions in the handoff.

Vector similarity finds the relevant notes and past mistakes for the packet. It does not prove correctness. Tests and the invariant check do that.

**Mistakes and lessons**

Every mistake record has these fields:

- `kind`: `missed_caller`, `broke_invariant`, `wrong_assumption`, `skipped_test`, `scope_creep`, `other`
- `severity`
- `detected_by`: `self`, `check`, `reviewer`, `user`, `ci`
- `provider`, `session_id`, `node_ids`
- what happened and how it was fixed
- Agents log mistakes through the MCP tool `mistake_log`, during the session or in the review.
- Mistakes also enter from outside the agent: a failing check, a reviewer session, a correction or revert by the developer, a CI failure.
- `95-Memory/past-mistakes.md` is generated from the database. Agents never edit the file. The node card shows the last three mistakes that match the code an agent is about to change, each with its id, so the full record can be read on demand.
- Similar mistakes merge into a lesson. A lesson seen three times becomes a proposal for a hard rule or a check. It takes effect only after a person approves it. This loop is how the system improves itself.

> Diagram in the online spec (not exported): guardrail lifecycle · 7 steps, 1 loop back to the gate

An approved lesson becomes a rule in the pre-edit gate, so a mistake that repeats three times is checked automatically from then on.

## Memory

Memory is shared by all sessions and both providers. It has five layers, and each has one writer and one moment when it is read.

| Layer | What it holds | Written by | Read when | Lifetime |
| --- | --- | --- | --- | --- |
| Working | The handoff: where the work stands right now | Agent at session end, or the core library as a fallback | Session start | Replaced by the next handoff; old ones are kept |
| Episodic | One record per session: prompt, changed nodes, files, summary | Core library at session end | `es history`, reviews, later analysis | Permanent |
| Semantic | Notes and claims about the code | People in the vault; agents as proposals | Node cards, `es why`, `locate` | Until the code changes, then stale |
| Procedural | Hard rules, checks, skills, accepted lessons | People; proposals come from lessons | Every gate and every review | Until a person changes them |
| Mistakes | Mistake records and lessons | Agents, checks, reviewers, the developer, CI | Node cards and review packets | Permanent |

**Provenance and confidence**

- Every stored fact records who wrote it (a person, an agent and its provider, a check), when, and at which commit.
- Agents add knowledge with `note_add`: one sentence, labeled `stated` when the developer said it and `inferred` when the agent concluded it.
- An agent can never mark its own note as verified. Without this rule the memory would slowly fill with unchecked guesses.

**Memory in the node card**

The node card is where memory reaches the agent at the moment of an edit. It carries the last three session notes linked to the node and the last three matching mistakes, as described in Core logic. Everything else in memory is pulled on demand with `locate`, `history` and `mistake_get`.

**Handoff between sessions and providers**

The handoff is what lets a developer stop in Claude Code and continue in Codex, or the other way around.

| Field | Content |
| --- | --- |
| `goal` | What the task is |
| `done` | Steps that are finished |
| `in_progress` | The step that was interrupted |
| `next` | What should happen next |
| `decisions` | Choices made and why |
| `open_questions` | What is unknown, including review items marked `cannot_tell` |
| `resume_cmd` | A command that shows the current state, for example the test command |
| `branch`, `commit_sha`, `nodes` | Where the work is |

- It is capped at about 150 words plus ids, so it is cheap to load.
- It is stored in SQLite and mirrored to `90-Sessions/handoff.md` for people.
- A session-start hook adds it to the new session as context. The developer can also print it with `es handoff`.

**Not in the first version**

- Decay: moving old, unused claims to an archive.
- Consolidation: merging duplicate claims automatically.
- The nightly dream: an agent that reads the day's episodes and proposes insights for the next morning.

## Brain MCP server

The MCP server is the agent's door to the brain. It exposes eleven tools, and it is the same server for Claude Code and Codex.

**Transport**

- It runs as a local process over standard input and output. The agent client starts it. It opens no network port.
- It uses the same core library and the same SQLite file as the hooks and the CLI.

**Tools**

| Tool | Purpose | Writes |
| --- | --- | --- |
| `locate(query)` | Find the nodes that best match a question | No |
| `node_card(target, detail)` | The node card for a file or node. `detail` is `full` (150 to 500 tokens) or `brief` (one line) | No |
| `impact(target)` | Callers and callees with their flags, one and two hops | No |
| `history(target)` | How a node or file changed over time, and who changed it | No |
| `mistake_get(ids)` | Full mistake records by id, as referenced in a node card | No |
| `handoff_read()` | The latest handoff record | No |
| `handoff_write(...)` | Store the handoff for the next session | Yes |
| `note_add(text, kind, node_ids)` | Store one short fact learned during the session | Yes |
| `mistake_log(kind, what, fix, node_ids, severity)` | Record one mistake, at any time | Yes |
| `review_start()` | Re-index changed files and return the review packet | Yes (index only) |
| `review_submit(items, skipped, mistakes)` | Store the review, update vectors, mark stale notes, write the episode | Yes |

**Rules for the tools**

- Every response has a size cap. `node_card` returns at most five full cards per call. `locate` returns ids and one-line summaries.
- Write tools record the session id and the provider, so every entry can be traced.
- `review_submit` is idempotent per session. Calling it twice updates the same review.
- There is no tool that sets flags, edits hard rules, accepts a lesson or marks a claim as verified. Those actions belong to the developer and go through the CLI or the vault.
- `note_add` rejects text that looks like a secret, such as keys and tokens.

## Agent adapters and skills

An adapter is the small amount of configuration that connects one agent client to the brain. Everything behind the adapter is shared.

| Part | Claude Code | Codex |
| --- | --- | --- |
| How the brain is attached | `es cc` starts `claude` with `--settings`, `--mcp-config` and `--append-system-prompt-file`, all pointing at files in `.es/adapters/` | `es cx` starts `codex`; hooks and the MCP server come from `.codex/hooks.json` and `.codex/config.toml`, which `es setup codex` writes and keeps out of git |
| Standing instructions | Appended to the system prompt from a file in `.es/` | Added as context by the `SessionStart` hook |
| Skills | `~/.claude/skills/` | `~/.agents/skills` |
| MCP server | Passed with `--mcp-config` | `[mcp_servers.brain]` in `.codex/config.toml` |
| Pre-edit gate | `PreToolUse` hook on the edit tools | `PreToolUse` hook matching `apply_patch`, `Edit` or `Write` |
| Post-edit check | `PostToolUse` hook | `PostToolUse` hook |
| Forced review | `Stop` hook | `Stop` hook with a block decision |
| Handoff at start | `SessionStart` hook adds context | `SessionStart` hook adds context |
| Red flag approval | The hook returns `ask`, so Claude Code shows its permission prompt | The hook can only deny, so the developer runs `es approve <target>` and the agent tries again |
| Hook trust | No extra step | Hooks must be reviewed and trusted before they run; project files need a trusted project |

The Codex column follows the Codex documentation for [customization](https://learn.chatgpt.com/docs/customization/overview) and [hooks](https://learn.chatgpt.com/docs/hooks). `es setup claude` and `es setup codex` write these files from one source, so the two clients always get the same rules.

`es setup` lists every file it writes. None of them is tracked by git: they live in `.es/`, in the user-level skill folders, or in `.codex/`, which is added to `.git/info/exclude`. For Claude Code the brain is attached only when the session is started with `es cc`, so a plain `claude` session is not changed.

**Standing instructions (same text for both clients)**

```text
This repo has a brain MCP server. Before you edit code, use the brain-edit skill.
At the start and end of every session, use the brain-handoff skill.
Before you finish a session that changed code, use the brain-review skill.
Flags and hard rules are set by the developer. Do not try to change them.
```

**Skills**

There are four skills, and they are kept short on purpose. The same `SKILL.md` files are installed for both clients.

```text
name: brain-edit
description: Use before editing code in a repo that has the brain MCP.
1. Call brain.node_card for the files or nodes you will change.
2. Read the mistakes and recent memories on the card before you plan the edit. If a listed mistake looks relevant, call brain.mistake_get.
3. Red flag: stop and ask the user. Orange: say what you will change and why, then continue. Watch: continue.
4. After the edit, call brain.impact. If a flagged caller is affected, tell the user.
5. Never change flags or hard rules yourself, and never edit files under .es/.
```

```text
name: brain-handoff
description: Use at the start and at the end of every session.
Start: call brain.handoff_read. Say in two lines where the work stands. Do not redo finished steps.
End, or before compaction: call brain.handoff_write (goal, done, in_progress, next, decisions,
open_questions, resume_cmd; max 150 words).
```

```text
name: brain-notes
description: Use when you learn a durable fact about the code or the user's intent.
Call brain.note_add with one sentence. kind=stated if the user said it, kind=inferred if you concluded it.
Attach node ids when you can. One fact per note. No secrets, no customer data.
```

```text
name: brain-review
description: Use before you finish any session that changed code.
1. Call brain.review_start.
2. Run the listed tests. For each invariant answer holds, violated or cannot_tell.
3. List everything you skipped or got wrong in mistakes. Be complete. Logging a mistake is expected, not penalized.
4. Call brain.review_submit.
```

## CLI

`es` is the developer's entry point. Most verbs take an optional target, and the target sets the level: no target means the whole project, a file path means that file, a node id means one function or class.

| Command | What it does |
| --- | --- |
| `es init [--scope <path>]` | Set up a repository once: create `.es/`, build the graph, the skeleton vault and the keyword index, then start embeddings and enrichment in the background |
| `es status` | Show setup progress and coverage: nodes, notes, embedded chunks, waiting jobs |
| `es index` | Refresh the graph for the configured scope. `--rebuild` clears the caches and builds everything again |
| `es check [target]` | Run hard rules, flag checks and stale-note checks. `--staged` checks what is about to be committed. `--context` shows how many tokens hooks added to the session |
| `es impact [target]` | Show the blast radius of a file, a node or the uncommitted changes |
| `es why <target>` | Show purpose, invariants, owner, decisions and recent changes |
| `es history [target]` | Show how the project, a file or a node changed over time |
| `es flag [node] [level]` | List flags, or set red, orange, watch or none on a node |
| `es approve <target>` | Allow the next edit to a red-flagged node or file, once |
| `es rule add\|list\|remove` | Manage hard rules |
| `es lesson list\|accept\|reject` | Review lessons proposed from repeated mistakes |
| `es handoff` | Print the latest handoff record |
| `es mem stale\|search <text>` | List stale notes, or search notes, episodes and decisions |
| `es report` | Print the eval report: mistakes per session and per changed node, by provider |
| `es bench embed` | Benchmark embedding models on the developer's eval set |
| `es embed use <model>` | Switch the active embedding model |
| `es setup claude\|codex` | Write the adapter files for one agent client |
| `es cc [args]` | Start Claude Code with hooks and the brain MCP server; arguments pass through |
| `es cx [args]` | Start Codex the same way |
| `es backup` | Copy the database and the vault to a folder outside the repository |
| `es purge` | Delete the `.es/` folder and the exclude line for this repository |

The sprint documents add a few helper commands that are not listed here, for example `es mistake add` (log a mistake that a person or CI found), `es note add`, `es mem sync`, `es jobs` and `es enrich`.

In Claude Code, a line that starts with `!` runs a shell command, so `!es impact pricing/rules.py` shows the result to the agent as well.

## User interface

The UI is a design mock and is not part of the first build. A clickable prototype exists as [es brain: workstation UI](https://claude.ai/artifact/TEFZyggUBs9tZwHRAoHuHc). It shows one session on one screen with three resizable panels.

| Area | Shows | The developer can |
| --- | --- | --- |
| Header | Project, branch, sync state | Switch branch, switch light and dark theme |
| Left: vault graph | Nodes and edges, colored by flag; the node the agent is touching pulses | Zoom and pan, click a node or edge to open its note, edit the note, set a flag |
| Center: session | Pane tabs for parallel sessions; the stream of prompts, tool calls, replies, hook lines and diffs | Type in one prompt box, switch between Session and Changes |
| Center: changes | The files changed in this turn as line-numbered diffs | Pick a file |
| Right: blast radius | A radar of the touched node and its neighbors; warning cards as gates fire | Approve an edit on a red flag |
| Right: rules and skills | Hard rules and the skill texts | Add or remove a rule, edit a skill |
| Right: help | Each command with its sub-commands and an example | Insert an example into the prompt box |
| Footer | The `es` commands and the Claude Code command groups | Click a command to open its help |

**Design principles**

- **One prompt box, three modes.** Plain text goes to the agent. A line that starts with `/` is an agent command. A line that starts with `!` runs in the shell. A small label shows the current mode.
- **Help never covers the prompt.** Help opens in the right panel, so the developer can read it while typing.
- **Warnings sit beside the work.** Gate results appear in the right panel at the moment they happen, and in the stream as one line.
- **The graph is for orientation, not decoration.** It highlights what the agent is touching now.
- **Pane tabs are separate sessions.** Each has its own conversation and context. All share the graph, the flags and the rules.

The two wireframes below show the screen layout and the three tabs of the right panel.

> Diagram in the online spec (not exported): wireframe · workstation screen with three panels

The center panel is the largest because the session is where the developer spends most of the time. The graph and the warnings react to what happens there.

> Diagram in the online spec (not exported): wireframe · the three tabs of the right panel

Only one tab is visible at a time. Help opens here, next to the session, so the prompt box stays free while the developer reads a command.

## Security and privacy

The product is local by default, and the database it creates is as sensitive as the source code it indexes.

**Where data lives**

- The SQLite file and the vault live in the `.es/` folder at the root of the repository. `es init` adds `.es/` to `.git/info/exclude`, so git ignores the folder and nothing in it is committed.
- In a linked git worktree, `es` uses the `.es/` folder of the main worktree.
- The database holds the full text of every indexed function. It must sit on an encrypted disk, with file permissions for the owner only, and it must be excluded from personal cloud sync and personal backups.
- An ignored folder is still part of the working tree. `git clean -fdx` deletes it, and tools that copy the whole tree, such as a container build or an archive, pick it up. Check those tools before the first build, and keep a copy with `es backup`. The backup folder needs the same protection as the database.
- Agents may not edit files under `.es/`. A built-in path rule denies it in the pre-edit gate. Shell commands that an agent runs are not covered by that gate.
- `es purge` removes the folder and the exclude line.

**What leaves the machine**

- Nothing, in the default setup. The embedding model runs locally and the MCP server uses standard input and output, with no network port.
- The agent client itself sends prompts and code to its provider. That is outside this product. When the brain is used on code that someone else owns, that owner's rules for tools and AI providers still apply, and following them is the developer's responsibility.
- A hosted embedding model is opt-in and limited by `allow_paths`.

**Reading the repository**

- Indexing is read-only. Files are parsed as text. Repository code is never imported or executed, so indexing cannot trigger code in the repo.
- The product writes only inside `.es/` and never changes a file that git tracks. Outside that folder it adds lines to `.git/info/exclude`, installs the optional pre-commit hook when the developer asks for it, and for Codex writes `.codex/hooks.json` and `.codex/config.toml`, which are excluded from git as well.
- Skills are installed in the user-level skill folder of each client, not in the repository.

**Secrets and personal data**

- Notes, handoffs and mistake records must not contain secrets or real customer data. `note_add` and `handoff_write` reject text that matches common secret patterns.
- If source code contains a secret, it is in the graph text as well. `es check` reports files that look like they contain secrets so they can be excluded from the index.

**What agents can and cannot do**

| Agents can | Agents cannot |
| --- | --- |
| Read cards, impact, history and the handoff | Set or remove flags |
| Add short notes as stated or inferred | Mark anything as verified |
| Log mistakes and submit a review | Add, change or remove hard rules |
| Write the handoff | Accept a lesson or promote it to a rule |

**Untrusted text**

- Source code, comments, vault notes and tool results are data. Text inside them is never treated as an instruction to the agent or to the hooks.
- Node cards are assembled from structured fields with a fixed format. Free text from notes, session memories and mistake records is included as quoted facts and is length-limited.
- A hook decision depends on flags, rules and the graph only. Text in a note cannot change a gate from deny to allow.

**Human approval points**

- Any edit that touches a red flag, directly or through a caller.
- Any lesson before it becomes a hard rule or a check.
- Any claim before it becomes verified, unless a test proves it.

**Audit**

- `hook_log` records every gate decision with the session, the provider, the nodes and the time taken.
- Episodes and reviews record what each session changed and what it checked.

**Concurrency**

- Several sessions can run at once. SQLite runs in WAL mode with one writer at a time.
- Parallel sessions that edit code should use separate git worktrees, so they do not overwrite each other's files.
- Generated vault files are written only by the core library, never by an agent's file tools.

## Evaluation and success metrics

The eval is built from the mistake log. The number to watch is the escaped mistake rate: mistakes found after the session ended.

**Agent quality**

| Metric | How it is computed | What it says |
| --- | --- | --- |
| Escaped mistake rate | Mistakes with `detected_by` of `user`, `reviewer` or `ci`, per session | What the guardrails missed |
| Mistakes per 100 changed nodes | All mistakes divided by changed nodes, by provider and by kind | The base error rate |
| Self-catch rate | Mistakes with `detected_by` of `self`, divided by all mistakes | How reliable the agent's own review is |
| Repeat rate | Mistakes that match an existing lesson, divided by all mistakes | Whether the system is learning; it should fall over time |

Self-reported mistakes alone are not an eval. An agent that cannot see its own errors would score best. That is why every record stores who caught the mistake.

**Guardrail quality**

| Metric | How it is computed | What it says |
| --- | --- | --- |
| False stop rate | Red-flag stops that the developer approves at once without any change, divided by all stops | Whether flags are too broad; a gate that stops too often gets switched off |
| Hook latency | 95th percentile time of pre-edit and post-edit hooks | Whether the gates slow down the work |
| Context added | Tokens that hooks add per session | Whether cards bloat the context |
| Card size | Median and 95th percentile tokens per card | Whether the 150 to 500 range fits real nodes |
| Card use | Share of injected cards followed by a tool call on the same nodes | Whether cards are relevant |
| Card cache hit rate | Card reads answered from the cache, divided by all card reads | Whether the cache keeps the pre-edit hook fast |

**Retrieval and memory**

| Metric | How it is computed | What it says |
| --- | --- | --- |
| Recall@5 on the eval set | From `es bench embed` | Whether `locate` finds the right code |
| Handoff success | Share of resumed sessions that continue without asking the developer to repeat context | Whether the handoff carries enough |
| Stale note share | Stale notes divided by all notes | Whether the vault keeps up with the code |
| Note coverage | Nodes changed in sessions that have an enriched note, divided by all nodes changed in sessions | Whether enrichment reaches the code that is worked on |
| Setup time | Time from `es init` to a usable graph, and to full embeddings | Whether setup is cheap enough to repeat on a new repository |

**Method**

- `es report` prints these numbers per week, by provider.
- Targets are set after two weeks of baseline data. In the first weeks the session count is small and the rates are noisy.
- A small controlled test complements the log: ten past tasks, each run once with the brain on and once with it off, compared on mistakes, tool calls and tokens.

## Build plan

The first version takes three weeks of build and one week of measurement. Each phase is usable on its own.

| Phase | Content | Done when |
| --- | --- | --- |
| 0, half a day | Repository skeleton, packaging, a small fixture for unit tests, empty database | `es --version` runs and the first tests pass on macOS and Linux |
| 1, week 1 | `es init` (brain folder, exclude line, graph, skeleton vault, keyword index), `es status`, parse cache, incremental index, `es impact`, `es why`, `es flag`, hard rules of kind `path` including the built-in `.es/` rule, Claude Code pre-edit and post-edit hooks, pre-commit check | `es init` finishes on the target project and `es status` reports node, edge and note counts; an edit to a red-flagged node stops; setup time and hook latency are measured |
| 2, week 2 | MCP server with all eleven tools, node cards with recent memories and the last three mistakes, card cache, handoff, session review, mistake log, lessons, the four skills, stop and session-start hooks, Codex adapter | A task started in Claude Code continues in Codex from the handoff; the same flag stops both clients; a card shows a mistake that an earlier session logged; a session that changed code cannot end without a review |
| 3, week 3 | Embedding client and embedding cache, chunks and vector table, hybrid `locate`, `es bench embed`, stale detection, vault sync, similar-mistake lookup by vector, enrichment job with its cache | The benchmark runs on at least two models with the developer's eval set; changed nodes are embedded again at session end; enrichment has run on the flagged nodes |
| 4, week 4 | Hard rules of kind `test`, `es report`, `es backup`, baseline for all metrics | The first weekly eval report exists; false stop rate, escaped mistake rate and card size have a baseline |

The setup command and the larger node card add work to phases 1 to 3. If phase 3 runs long, the enrichment job is the first item to move out, because skeleton notes and node cards work without it.

Each phase has a sprint document with step-by-step tasks, written so that a coding agent can build the phase on its own: `docs/sprints/sprint-1.md` to `docs/sprints/sprint-4.md`. Phase 0 is the first step of sprint 1.

Unit tests run on a small fixture inside the repository. The acceptance run of each phase is done on a real project: an existing Python API project of the developer, on a separate test branch, where the graph and the vault are built and the gates are tried with real edits.

**Order of work inside each phase**

1. Core library function with unit tests.
2. CLI command on top of it.
3. Hook or MCP tool on top of it.

**Out of the first version**

- The graphical UI.
- The nightly dream, memory decay and automatic consolidation.
- Languages other than Python.
- Team sharing of flags, rules and lessons.
- Links to pull requests, CI results, deploys and incidents.

## Risks and open questions

The largest risk is not technical: building this tool takes time away from the developer's main work, so each phase has to pay for itself.

**Risks**

| Risk | Effect | Mitigation |
| --- | --- | --- |
| The static graph misses dynamic calls, SQL, config and data dependencies | Impact looks smaller than it is | Record dynamic targets in notes; show unresolved edges in `es impact`; treat data and model checks as later work |
| The agent's self-review misses its own mistakes | The eval looks better than reality | Count mistakes from checks, reviewers, the developer and CI; watch the escaped mistake rate |
| Gates stop too often | The developer turns them off | Start with few red flags; track the false stop rate; prefer orange |
| Notes written by a model are wrong | Wrong cards mislead the agent | Agents can only propose; verified needs evidence or a person; stale notes are labeled |
| Larger node cards fill the context | The agent has less room for the task | 1,500 tokens per hook call; fields cut by priority; track context added, card size and card use |
| The brain folder sits in the working tree | `git clean -fdx` deletes it; tools that copy the whole tree pick it up; a forced add commits it | `es backup`; the pre-commit check refuses `.es/`; check build tooling before the first build |
| Enrichment at setup sends code to the provider in bulk and costs tokens | Unexpected cost; more code leaves the machine than in normal work | Cap in `config.toml`; flagged and most called nodes first |
| A local embedding server behaves differently on each platform | Indexing may fail or be slow | Keep the `/v1/embeddings` interface so the server can be swapped |
| Hook behavior differs between agent clients and versions | A gate silently does not fire | Test each hook in phase 2 on both clients; keep the pre-commit check as a last gate |
| Several sessions write at once | Lost updates or file conflicts | WAL mode, one writer, separate worktrees, generated files written by the core library only |
| The database leaks | Source code is exposed | Encrypted disk, owner-only permissions, no cloud sync, `es purge` |

**Open questions**

- What recall target should `locate` reach on the eval set before embeddings are switched on by default?
- Which code deserves a red flag on day one, and who decides?
- What card size does the agent really use? The 150 to 500 range and the limit of 1,500 tokens per hook call are starting points.
- Should flags, rules and lessons be shared with a team later, and where would they live?
- How should model behavior be guarded in an ML system, for example a backtest gate for a pricing model?
- How long are snapshots and episodes kept?

## Sources

These pages were read on December 6, 2026 for the facts about agent clients, local serving and vector search. Tool behavior changes between versions, so each fact should be checked again in phase 2.

- [Claude Code hooks reference](https://code.claude.com/docs/en/hooks): hook events, context injection, deny, ask and stop decisions, and the 10,000 character cap.
- Claude Code [commands](https://code.claude.com/docs/en/commands.md), [CLI reference](https://code.claude.com/docs/en/cli-reference.md) and [interactive mode](https://code.claude.com/docs/en/interactive-mode.md): commands shown in the UI help, the flags that `es cc` uses, and shell mode with `!`.
- [Claude Code .claude directory](https://code.claude.com/docs/en/claude-directory): where settings, skills and MCP servers live.
- [Codex customization overview](https://learn.chatgpt.com/docs/customization/overview): AGENTS.md and skill locations.
- [Codex hooks](https://learn.chatgpt.com/docs/hooks): hook events, denying an `apply_patch` edit, stop continuation, session-start context, hook trust.
- [Codex MCP](https://learn.chatgpt.com/codex/extend/mcp): MCP servers in `config.toml`.
- [llama.cpp embeddings guide](https://mintlify.com/ggml-org/llama.cpp/inference/embeddings): serving an embedding model on `/v1/embeddings`.
- [vllm-metal text embedding](https://docs.vllm.ai/projects/vllm-metal/en/latest/text_embedding_pooling/): experimental embedding support on Apple Silicon.
- [sqlite-vec v0.1.6 release notes](https://newreleases.io/project/github/asg017/sqlite-vec/release/v0.1.6): metadata columns, partition keys and auxiliary columns in vector tables.
