# Sprint 3: Embeddings, hybrid search, benchmark, vault sync and enrichment

Covers build plan phase 3 (week 3).

Written for a coding agent (Claude Code) that builds the project on its own. The working rules of
`docs/sprints/sprint-1.md` section 0 apply unchanged: steps in order, one commit per step
(`sprint3/stepNN: <title>`), tests with every step, external tools win over this document, record
choices in `docs/DECISIONS.md`. Read `CLAUDE.md` first.

## 1. What this sprint delivers

- An embedding client for any server with the OpenAI-compatible `/v1/embeddings` route, local or hosted.
- Vector storage in the same SQLite file with `sqlite-vec`, and hybrid search behind `locate`.
- `es bench embed`: a benchmark that lets the developer choose a model on their own code.
- Vault sync: notes that people write in Obsidian reach the database, the cards and the review.
- Stale detection for notes.
- Similar-mistake lookup by vector.
- The enrichment job that writes `[inferred]` claims for important nodes, with a cache.
- Background jobs, so `es init` returns fast.

Everything in this sprint is optional at run time. Without an embedding server the product keeps
working with keyword search. This must stay true: no feature of sprints 1 and 2 may start to
depend on vectors.

## 2. Platform rule for this sprint

EsWorkflow never loads a model itself and has no hardware-specific code. It talks HTTP to a server
that the developer starts. Do not add `torch`, `onnxruntime`, `mlx`, `transformers` or any model
runtime as a dependency. Do not write code that checks for a GPU, an operating system or a CPU type.

New runtime dependencies: `sqlite-vec` and `httpx`. Both are imported lazily and never on the
hook path.

For the developer's README (not for code), list servers that offer the route:

| Server | Where it runs | Start (check the server's own help for current flags) |
|---|---|---|
| llama.cpp `llama-server` | macOS, Linux, Windows; CPU or GPU | `llama-server -m <model>.gguf --embeddings --pooling <mode> --port 8080` |
| vLLM | Linux with an NVIDIA GPU; Apple Silicon only through the vllm-metal backend, where embedding support is marked experimental | `vllm serve <model> --runner pooling` |
| Ollama and other OpenAI-compatible servers | varies | base URL ending in `/v1` |
| A hosted provider | anywhere | needs an API key; sends chunk text off the machine |

`llama-server` is the reference setup for manual testing because it behaves the same on every
machine. The pooling mode must be the one the model's publisher recommends.

## 3. New modules

```text
src/esworkflow/
  embed/
    client.py              # HTTP client
    models.py              # model registry, vector tables
    store.py               # sqlite-vec loading, insert, KNN
    chunks.py              # chunking for all kinds
    pipeline.py            # embed pending chunks, embedding cache
    bench.py               # es bench embed
  search/hybrid.py         # FTS + vector, rank fusion, graph boost
  vault/sync.py            # frontmatter and claims into the database
  vault/stale.py
  enrich/
    prompt.py
    job.py
  jobs.py                  # queue and worker
```

## 4. Steps

### Step 1. Migration 003 and configuration

**File.** `db/migrations/003_retrieval.sql`.

```sql
CREATE TABLE embed_models (
  model_key TEXT PRIMARY KEY,          -- the key under [embed.models] in config.toml
  server_model TEXT NOT NULL,          -- the model name sent to the server
  dim INTEGER NOT NULL,
  table_name TEXT NOT NULL,            -- vec_<slug>
  status TEXT NOT NULL DEFAULT 'building' CHECK (status IN ('building','ready')),
  created_at TEXT NOT NULL
);

CREATE TABLE embed_cache (
  content_hash TEXT NOT NULL,
  model_key TEXT NOT NULL,
  embedding BLOB NOT NULL,             -- float32, little endian, unit length
  created_at TEXT NOT NULL,
  PRIMARY KEY (content_hash, model_key)
);

CREATE TABLE chunk_vectors (           -- which chunk is stored in which vector table
  chunk_id INTEGER NOT NULL,
  model_key TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  embedded_at TEXT NOT NULL,
  PRIMARY KEY (chunk_id, model_key)
);

CREATE TABLE enrich_cache (
  content_hash TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  result TEXT NOT NULL,                -- JSON returned by the model, after validation
  created_at TEXT NOT NULL,
  PRIMARY KEY (content_hash, prompt_version)
);

CREATE TABLE jobs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,                  -- 'embed' | 'enrich'
  target TEXT NOT NULL,                -- chunk id range, node id, ...
  state TEXT NOT NULL DEFAULT 'queued' CHECK (state IN ('queued','running','done','failed')),
  attempts INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX idx_jobs_state ON jobs(state, kind);

ALTER TABLE docs ADD COLUMN mtime REAL;                 -- file mtime at the last sync
ALTER TABLE docs ADD COLUMN frontmatter TEXT;           -- JSON of the parsed frontmatter
```

Vector tables are virtual tables created at run time, one per model (step 3), not in the migration.

New sections in `.es/config.toml` (all optional; `es init` writes them commented out):

```toml
[embed]
active = ""                            # empty means: no embeddings, keyword search only
batch_size = 32
timeout_seconds = 60

[embed.models.local]
base_url = "http://127.0.0.1:8080/v1"  # any server that offers /v1/embeddings
model = "<embedding model id on that server>"
kind = "local"

[embed.models.hosted-example]
base_url = "https://api.example-provider.com/v1"
model = "example-embedding-model"
api_key_env = "EMBED_API_KEY"          # name of the environment variable, never the key itself
kind = "hosted"
allow_paths = ["docs/", "vault/"]      # only chunks from these paths may be sent
price_per_1m_tokens = 0.0              # optional, used by the benchmark report

[search]
rrf_k = 60
graph_boost = 0.15

[stale]
similarity_threshold = 0.0             # 0 disables the vector signal

[enrich]
enabled = false
command = ["claude", "-p", "--output-format", "json", "--tools", "", "--no-session-persistence"]
max_nodes = 200
prompt_version = "v1"
timeout_seconds = 120
```

### Step 2. Embedding client

**File.** `embed/client.py`.

```python
class EmbedClient:
    def __init__(self, model_cfg): ...
    def embed(self, texts: list[str]) -> list[list[float]]
    def probe(self) -> int          # embeds one short text and returns the dimension
```

- Request: `POST {base_url}/embeddings` with JSON `{"model": <model>, "input": [<texts>]}`.
  When `api_key_env` is set, send `Authorization: Bearer <value of that variable>`. Fail with a
  clear message when the variable is not set.
- Response: `data` is a list of objects with `index` and `embedding`. Sort by `index`. Check that
  the count equals the input count and that all vectors have the same length.
- Normalize every vector to unit length on the client. With unit vectors, the default L2 distance
  of the vector table gives the same order as cosine similarity, and
  `cosine = 1 - distance^2 / 2`. Use this conversion everywhere a similarity is needed.
- Batches of `embed.batch_size`. On HTTP 429, 5xx, timeouts and connection errors: retry up to 3
  times with waits of 1, 4 and 10 seconds. A 4xx other than 429 fails at once and shows the
  response text.
- Texts longer than the model accepts cause errors on some servers. Cut every text at 2,000
  tokens (estimate) before sending.
- Hosted models (`kind = "hosted"`): the caller must filter chunks by `allow_paths` before calling
  `embed`. Chunks without a path (notes, mistakes, episodes) are sent only when `allow_paths`
  contains the special entry `"memory"`. Add this rule to the README.
- The client never logs chunk text or the key.

**Tests.** Use a fake server: a small `http.server` based fixture in `tests/fakes/embed_server.py`
that returns deterministic vectors (hash each lowercase word to a dimension of a 64-dimensional
vector, sum, so texts that share words are close). Tests: batching, ordering by `index`, retry on
a 500 then success, 401 fails without retry, missing key variable, normalization.

No test may need a real model or the network.

### Step 3. Vector store

**File.** `embed/store.py`, `embed/models.py`.

Loading the extension (verify against the `sqlite-vec` Python documentation for the installed version):

```python
import sqlite3, sqlite_vec

def connect_with_vectors(path) -> sqlite3.Connection:
    conn = db.connect(path)
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    return conn
```

- Some Python builds are compiled without support for loadable SQLite extensions. Then
  `enable_load_extension` does not exist or raises. Catch this once and raise `VectorsUnavailable`
  with a message that says: vector search is off, keyword search still works, and the fix is a
  Python build with loadable extension support (for example a Python installed by `uv python
  install` or by Homebrew). `es status` shows this state. Nothing else may fail because of it.
- Only code that needs vectors uses `connect_with_vectors`. Hooks never do.

One vector table per model, created when the model is first used:

```sql
CREATE VIRTUAL TABLE vec_<slug> USING vec0(
  chunk_id INTEGER PRIMARY KEY,
  embedding float[<dim>],
  kind TEXT PARTITION KEY,
  branch TEXT,
  top_dir TEXT
);
```

- `<slug>` is the model key with every character outside `[a-z0-9]` replaced by `_`. `<dim>` comes
  from `EmbedClient.probe()`. Vectors of different sizes never share a table.
- `kind` is a partition key: a query for one kind searches only that partition. `branch` and
  `top_dir` (first path segment below the scope) are metadata columns that can be used in the
  `WHERE` clause of a nearest-neighbor query.
- Insert with `sqlite_vec.serialize_float32(vector)`.
- Nearest neighbors:

```sql
SELECT chunk_id, distance
FROM vec_<slug>
WHERE embedding MATCH :query AND k = :k AND kind = :kind AND branch = :branch;
```

- Check which comparison operators the installed `sqlite-vec` version supports on metadata
  columns. If `IN` is not supported, run one query per branch and merge. If metadata filters fail
  altogether on the installed version, ask for `3 * k` neighbors and filter in Python. Record the
  result in `docs/DECISIONS.md`.
- `sqlite-vec` is before version 1. Pin the version in `pyproject.toml`.

```python
def ensure_table(conn, model_key, dim) -> str
def upsert(conn, table, chunk_id, vector, kind, branch, top_dir)
def delete(conn, table, chunk_ids)
def knn(conn, table, query_vector, k, kind, branches: list[str]) -> list[tuple[int, float]]
def drop_table(conn, table)
```

**Tests.** Create a table with dimension 64, insert vectors from the fake server, query, check
order and filters. Skip these tests with a clear reason when `VectorsUnavailable` is raised, and
add one test that proves the rest of the product works in that state.

### Step 4. Chunks and the embedding pipeline

**File.** `embed/chunks.py`. Extend `rebuild_chunks` from sprint 1 to all kinds:

| Kind | One chunk per | Text |
|---|---|---|
| `code` | current internal node version; nodes above 800 tokens are split into parts of about 600 tokens with 80 tokens overlap, on line boundaries | `# <node id>` line, the `doc` line, then the source |
| `note` | session note (`notes`) and vault note (body without frontmatter, split like code when long) | the text |
| `claim` | claim | the claim text, prefixed with the node ids |
| `episode` | episode | the summary |
| `mistake` | mistake | `<kind>: <what> Fix: <fix> Lesson: <lesson text>` |

`chunks.content_hash` is the sha1 of the chunk text. A chunk row is replaced only when its hash changes.

**File.** `embed/pipeline.py`.

```python
def embed_pending(ctx, *, limit=None, time_budget_s=None) -> EmbedReport
```

1. Do nothing when `embed.active` is empty.
2. Select chunks that have no `chunk_vectors` row for the active model, or whose row has another
   `content_hash`. Branch filter: the current branch and the default branch.
3. For each chunk: look up `embed_cache (content_hash, model_key)`. A hit is reused, so the same
   text on another branch, or after a rebuild, costs no model call.
4. Send the misses to the server in batches. Store each vector in `embed_cache`, in the vector
   table and in `chunk_vectors`.
5. Remove vectors of chunks that no longer exist.
6. Stop when `time_budget_s` is used up and leave the rest for the next run.
7. `EmbedReport`: chunks seen, cache hits, embedded, failed, seconds, chunks per second.

When it runs:

| Trigger | Mode |
|---|---|
| `es init`, `es index` | queue a background job (step 5) |
| `review_submit` | run inline with `time_budget_s = 20` for the chunks of the session's changed nodes, queue the rest |
| `es embed run` | run inline, with a progress line |

Never from a pre-edit or post-edit hook.

**Tests.** Second run embeds nothing. Changing one function embeds one chunk. Deleting the vector
table and rebuilding uses only the cache (the fake server counts requests). A server that is down
gives a report with failures and no exception to the caller.

### Step 5. Background jobs

**File.** `jobs.py`.

- `enqueue(ctx, kind, target)` inserts a row.
- `run_worker(ctx, kinds, *, max_seconds=None)`: takes queued jobs one by one (set `running`,
  then `done` or `failed` with the error; three attempts), until the queue is empty.
- Only one worker per brain: take a lock by creating `.es/run/jobs.lock` with `os.open(...,
  O_CREAT | O_EXCL)`, write the process id, remove it on exit. A lock whose process no longer
  exists is stale and may be replaced.
- `start_background(ctx)`: when jobs are queued and no worker holds the lock, start
  `es jobs run` as a detached child process (`subprocess.Popen` with `start_new_session=True`,
  stdin, stdout and stderr redirected to `.es/logs/jobs.log`). This works the same on macOS and Linux.
- A stopped worker loses nothing: `running` jobs older than 10 minutes go back to `queued`.

CLI: `es jobs run [--kind K]`, `es jobs list`, `es jobs stop` (signals the worker through the pid
in the lock file). `es status` shows queued, running and failed jobs.

`es init` now ends with: full index, skeleton vault, keyword chunks (foreground), then enqueue
embedding jobs (when a model is active) and enrichment jobs (when enabled), start the background
worker, and print how to follow it (`es status`).

### Step 6. Hybrid search

**File.** `search/hybrid.py`. `locate` (MCP) and `es mem search` call this.

```python
def locate(ctx, query: str, k: int = 8, kinds: list[str] | None = None) -> list[Hit]
```

1. Keyword list: `search.fts.search` with the top 30 chunks.
2. Vector list, only when a model is active, its table is `ready`, and vectors are available:
   embed the query (one call), `knn` with `k = 30` per kind for the current branch and the default
   branch. On any error fall back to keyword only and set `hit.source = "fts"`.
3. Fuse with reciprocal rank fusion: for each chunk, `score = sum(1 / (rrf_k + rank))` over the
   lists it appears in, with `rrf_k = 60` and ranks starting at 1.
4. Map chunks to nodes (or to the note, mistake or episode they belong to). A node's score is the
   best score of its chunks.
5. Graph boost: take the five best nodes. For every other candidate node that has a direct
   `calls` edge to or from one of them, add `graph_boost * score_of_that_top_node`. The boost
   re-orders candidates. It never adds a node that no list returned.
6. Return the best `k` with `node_id`, `kind`, `path`, `line`, `summary` (note summary or `doc`
   line), `score` and `source` (`fts`, `vec` or `both`). Never return source text.

The query vector is not cached in this sprint. Measure query latency in the benchmark first.

**Tests.** With the fake server: a query that shares no word with the code but shares words with a
note anchored to a node finds that node through the vector list. With the server down the result
equals the keyword result. Fusion and boost are tested on hand-made lists.

### Step 7. Benchmark: `es bench embed`

**File.** `embed/bench.py`.

```text
es bench embed --models local,hosted-example [--set .es/evals/retrieval.jsonl] [--k 5,10] [--keep]
```

Eval set: one JSON object per line.

```json
{"query": "where is the offer price capped?", "relevant": ["shop.pricing.rules.apply_pricing_rules"]}
```

- The eval set belongs to the repository it asks about, so it lives in that repository's brain
  folder: `.es/evals/retrieval.jsonl` is the default for `--set`.
- `es bench init` writes a template with five example lines to that path and explains that 30 to
  50 real questions from the developer's own work give a useful result.
- Unknown node ids in `relevant` are reported and that line is skipped.

For each model:

1. `probe()` for the dimension. Create a temporary vector table `bench_<slug>`.
2. Embed all `code` chunks of the current branch (the cache is used and filled). Measure chunks per second.
3. For each query, run three modes: `fts` (once, shared by all models), `vec`, `hybrid`. Measure
   the time to embed the query and search.
4. Drop the temporary table unless `--keep` is given.

Metrics per model and mode:

| Metric | Definition |
|---|---|
| Recall@k | share of queries with at least one relevant node in the top k |
| MRR | mean of `1 / rank` of the first relevant node, 0 when none is in the top 30 |
| Query latency p50, p95 | milliseconds, embedding call included |
| Indexing throughput | chunks per second, cache misses only |
| Index size | bytes: `dim * 4 * number of vectors` (stated as an estimate) |
| Cost per 1,000 chunks | from `price_per_1m_tokens` and the token estimate, hosted models only |

Output: a table in the terminal and a markdown report at `.es/vault/_bench/<date>-embed.md` with
the configuration, the table and the ten queries with the worst rank.

`es embed use <model>`: probe, create the model's table with status `building`, embed everything
(background job), set `ready`, then set `embed.active` in the config. The old table is dropped
after the switch. `locate` keeps using the old model until the new one is `ready`.

**Tests.** Run the benchmark with two fake models that differ in quality (the second fake returns
random vectors): the first has higher recall. The report file exists and contains both rows.

### Step 8. Vault sync

**File.** `vault/sync.py`. People edit notes in Obsidian. Agents and hooks read only the database.

```python
def sync_vault(ctx, *, force=False) -> SyncReport
```

1. Walk `.es/vault/**/*.md`. Skip `_graph/`, `_bench/`, `90-Sessions/handoff.md`,
   `95-Memory/past-mistakes.md`.
2. Skip a file whose mtime equals `docs.mtime` (unless `force`).
3. Parse the YAML frontmatter with `yaml.safe_load`. A file without frontmatter, or with invalid
   YAML, is reported and skipped. Never rewrite a person's file to fix it.
4. Recognized frontmatter keys: `schema`, `doc_id`, `type`, `anchors.node_ids`,
   `anchors.node_hashes`, `anchors.base_commit`, `summary`, `contract` (`inputs`, `outputs`,
   `invariants`, `side_effects`), `facets`, `quality` (`tested_by`, `gaps`), `evolution`,
   `relations` (list of `{type, target}`), `flags` (`level`, `reason`), `checks` (list of
   `{id, rule, kind, severity}`), `knowledge`. Unknown keys are kept in `docs.frontmatter`.
5. A note without `doc_id` gets one derived from its path (sha1 of the vault-relative path, first
   12 hex). The file is not changed.
6. Validate node ids against the current graph. Unknown ids are reported as warnings and ignored.
7. Claims: every body line that matches

```text
^- (?P<text>.+?) \[(?P<label>verified|inferred|question)\] \^(?P<block>c-[A-Za-z0-9-]+)\s*$
```

   becomes a `claims` row with id `<doc_id>#<block>` and the note's node ids. Claims that
   disappeared from the file are deleted.
8. Upsert `docs` (summary, node ids, hashes, frontmatter JSON, mtime) and the note chunk.
9. Flags in frontmatter: when a note sets `flags` for exactly one anchored node and the database
   has no flag or a different one, set the flag with `set_by = 'vault:<doc_id>'`. Removing the
   key from the note removes a flag that was set by that note. This is the second way for the
   developer to set a flag. Agents cannot write vault files (rule `r-000`).
10. Invalidate the card cache for every node in the anchors of a changed note.

When it runs: `es mem sync`, at the start of `es index`, in `review_start`, and in the
session-start hook only as an mtime scan that queues changed files (the hook itself must stay fast).

Card and review now use synced notes (see the table in sprint 2, step 4):

- `invariants`: `contract.invariants` and `checks` of notes anchored to the node.
- `tests`: add `quality.gaps` as `gap: ...`.
- `depends`: `relations` as `<type> <target>` and `facets.config` as `configured_by <name>`.
- `decisions`: notes of type `decision` anchored to the node, as `<file name>: <summary>`.
- `open`: claims with label `question` for the node.
- The review packet's `invariants` list includes the same note invariants.

**Tests.** A hand-written note with frontmatter and three claims is synced; the card of the node
shows its invariant, its relation and its open question. Editing the note and syncing again
updates the card. Invalid YAML is reported and nothing else breaks. A note that names an unknown
node id gives a warning.

### Step 9. Stale detection

**File.** `vault/stale.py`.

- A note is stale when, for any node in `anchors.node_hashes`, the stored hash differs from the
  current `content_hash` of that node, or the node no longer exists. Set `docs.status = 'stale'`.
  A note whose hashes all match again becomes `current`.
- Run after every index run that changed nodes, and in `review_submit`.
- Skeleton notes are never stale: they are regenerated instead.
- Cards mark every line that comes from a stale note with ` (stale)`.
- Optional second signal, off by default (`stale.similarity_threshold = 0`): when the threshold
  is above 0 and vectors exist, for each claim of a note whose node changed, compute the cosine
  similarity between the claim vector and the vector of the node's new code chunk. Below the
  threshold, list the claim as "possibly outdated" in `es mem stale`. This signal never sets the
  status by itself.
- `es mem stale`: stale notes with the nodes that changed, and how to clear the state: update the
  note and set the new hash. Add `es mem verify <note path>`: writes the current hashes into
  `anchors.node_hashes` and `knowledge.last_verified` in that note. This is the one case where es
  edits a note written by a person, and only on this explicit command.

**Tests.** Change a function that a note anchors: the note becomes stale and the card line carries
the marker. `es mem verify` clears it.

### Step 10. Similar mistakes by vector

- `mistakes.for_node` gets its third source: embed nothing new at card time. Use the stored vector
  of the node's first code chunk as the query and search the `mistake` partition (`k = 5`). Keep
  matches with cosine similarity of at least 0.60 that are not already in the list, mark them
  `similar`. When vectors are unavailable, skip silently.
- Because this runs when a card is built and cards are built in hooks only on a cache miss, keep
  the vector lookup out of the hook path: the hook builds the card without the third source, and
  a full card with vector matches is built by `node_card` (MCP), by `review_start` and by the
  background worker, which then stores it in the cache. Record this choice in `docs/DECISIONS.md`.
- Lesson matching gets a second rule: same kind and cosine similarity of at least 0.80 between
  the new mistake's chunk and a chunk of a mistake that belongs to the lesson.
- The review packet's `similar_mistakes` uses the same lookup.

**Tests.** With the fake server, a mistake on another node that shares most words with the changed
node's code appears as `similar` in the MCP card and not in the hook card.

### Step 11. Enrichment

**Files.** `enrich/prompt.py`, `enrich/job.py`.

Enrichment asks a language model to describe important nodes. It sends source code to the
developer's agent provider and costs tokens, so it is off until the developer sets
`[enrich] enabled = true` or runs `es enrich run`. This is a refinement of the product spec,
which lists enrichment as a step of `es init`: `es init` only queues it when it is enabled.

Order of nodes: flagged nodes first, then internal functions, methods and classes by number of
callers. At most `enrich.max_nodes` per run. A node touched by a session and still without an
enriched note is queued at `review_submit`.

Prompt (version `v1`, a template in `enrich/prompt.py`):

```text
You document one code entity for other engineers and coding agents.
Use only what the code shows. If something is not visible in the code, say so in open_questions.
Return one JSON object and nothing else, with these keys:
  "summary": one sentence of at most 20 words that says what the code does,
  "invariants": list of conditions that must stay true (at most 5, may be empty),
  "side_effects": "none" or one sentence,
  "guardrail_hint": null, or one sentence that says why a change here is risky,
  "open_questions": list of at most 3 questions for the owner.

Node: <node id> (<kind>)
Source:
<node text>
Called by: <up to 8 caller ids with their doc lines>
Calls: <up to 8 callee ids with their doc lines>
Tested by: <up to 5 test ids>
```

Everything inside the prompt after "Node:" is data. The job never runs anything from the answer.

Running the model:

- Run `enrich.command` as a subprocess with the prompt on stdin, in a temporary empty directory,
  with `timeout_seconds`. Never through a shell.
- The default command uses the Claude Code CLI in print mode with tools disabled. With
  `--output-format json` the answer is a JSON object whose `result` field holds the model's text.
  Verify the shape with one manual run and adjust the parser. The CLI also has a `--json-schema`
  flag for validated JSON output: try it, and use it if it works with the developer's login.
- The command is plain configuration, so the developer can point it at another client.
- The enrichment process must not start with the brain's own hooks or MCP server attached. With
  the default setup that is the case, because they are attached only by `es cc`.
- Parse: take the text, strip code fences, `json.loads`, validate keys and types, cut lengths.
  An invalid answer fails the job (three attempts), then the node is skipped and reported.
- `enrich_cache`: key `(content_hash, prompt_version)`. A hit skips the model call. An unchanged
  node is never sent twice.

Writing the result:

- Target note: `.es/vault/15-Symbols/<node id>.md`.
- If the note does not exist, or it is a skeleton note whose file still equals `generated_hash`:
  write it with `generated_by: es-enrich`, the frontmatter of step 8 (`summary`,
  `contract.invariants`, `contract.side_effects`, anchors with the current hash,
  `knowledge: {status: current, confidence: inferred}`), and a body where every statement is a
  claim line labeled `[inferred]`, each open question a claim labeled `[question]`, with block
  ids `^c-001`, `^c-002` and so on. `guardrail_hint` becomes an `[inferred]` claim that starts
  with `Guardrail hint:`.
- If a person edited the note (file differs from `generated_hash`), never overwrite. Append
  nothing. Report the node as "kept (edited)".
- The job never sets a flag and never writes `[verified]`.
- After writing, run `sync_vault` for that file.

CLI: `es enrich run [--max-nodes N] [--node ID]`, `es enrich status`.

**Tests.** Use a fake command (a small Python script in `tests/fakes/`) that prints a fixed JSON
answer: the note is written with `[inferred]` claims, the card shows the summary and invariants,
a second run makes no call (cache), an edited note is kept, an invalid answer fails the job
without writing. A test asserts that no claim written by enrichment has the label `verified`.

### Step 12. Wire into review and status

- `review_submit` now also: runs `embed_pending` for the changed nodes (20 second budget), runs
  stale detection, queues enrichment for changed nodes without an enriched note (when enabled),
  starts the background worker.
- `es status` adds: active model and its state, vectors available or not, share of chunks
  embedded, notes by status (current, stale), enriched notes, share of internal nodes with an
  enriched note, jobs.
- `es check` adds the stale-note check (a warning): stale notes whose nodes are in the changed set.
- `es index --rebuild` clears `files`, `card_cache` and `chunk_vectors`, and keeps `embed_cache`
  and `enrich_cache`. Add `--drop-caches` to clear those two as well.

### Step 13. Acceptance run on the test project

Rules in `docs/sprints/sprint-1.md` section 5. Record the results in `docs/test-runs/sprint-3.md`
(numbers only).

1. The developer starts one real embedding server on their machine and sets it as the active
   model in the test project's `.es/config.toml`.
2. `es embed run`: record chunks, seconds, chunks per second. Run it again: nothing is embedded.
3. Eval set: with `es bench init`, then 30 or more real questions about the test project in
   `.es/evals/retrieval.jsonl`. The developer writes the questions or approves a draft. The file
   stays in the test project.
4. `es bench embed`: record Recall@5, Recall@10, MRR, latency and throughput for the modes `fts`,
   `vec` and `hybrid`. If a second model is available, run both.
5. `locate` through the MCP server with five of the questions: results come from both lists.
   Stop the embedding server and repeat: keyword results, no error.
6. Vault sync: the developer writes one note by hand for one node, with an invariant and one
   `[question]` claim. After `es mem sync` the card of that node shows both. Change that function
   on the test branch: the note becomes stale and the card line carries the marker. Undo the edit.
7. Enrichment, only if the developer switches it on for this project, because it sends that
   project's code to the agent provider: `es enrich run --max-nodes 20`. Check that the notes hold
   only `[inferred]` and `[question]` claims and that a second run makes no model call.
8. `es init` on a fresh copy of the brain (move `.es/` away first, with the developer's
   agreement, or use `es index --rebuild`): the command returns after the keyword index and the
   background worker finishes the rest. Record the time to a usable graph and to full embeddings.
9. Hook latency (95th percentile) after all of this.

## 5. Acceptance criteria for sprint 3

- [ ] No model runtime is a dependency, and no code branches on operating system or hardware.
- [ ] With `embed.active = ""` every test of sprints 1 and 2 still passes.
- [ ] With the fake server, `es bench embed` runs on two models and writes the report.
- [ ] `locate` returns hybrid results and falls back to keyword search when the server is down.
- [ ] The same text is embedded once: a rebuild makes no model call.
- [ ] A Python build that cannot load SQLite extensions gives a clear message and keyword search works.
- [ ] A note written by hand reaches the card and the review packet after sync.
- [ ] A changed node makes its note stale, and the card shows the marker.
- [ ] Enrichment writes only `[inferred]` and `[question]` claims and never overwrites an edited note.
- [ ] `es init` returns after the keyword index; embedding and enrichment continue in the background.
- [ ] Hook latency (95th percentile) is still under 200 ms. Record the numbers.
- [ ] The acceptance run on the test project is recorded in `docs/test-runs/sprint-3.md`.

## 6. Out of scope for sprint 3

A query embedding cache and an impact cache (add only if the measurements of sprint 4 ask for
them). A semantic cache for queries (not planned). Test rules, report, backup, purge (sprint 4).
