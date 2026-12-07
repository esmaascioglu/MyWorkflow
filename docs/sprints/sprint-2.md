# Sprint 2: Brain MCP server, memory, node cards, session review and Codex

Covers build plan phase 2 (week 2).

Written for a coding agent (Claude Code) that builds the project on its own. The working rules of
`docs/sprints/sprint-1.md` section 0 apply unchanged: steps in order, one commit per step
(`sprint2/stepNN: <title>`), tests with every step, external tools win over this document, record
choices in `docs/DECISIONS.md`. Read `CLAUDE.md` first.

## 1. What this sprint delivers

- A local MCP server, `es-mcp`, with eleven tools. The same server serves Claude Code and Codex.
- Node cards with recent memories and the last three mistakes, with a cache.
- Shared memory: notes, mistakes, lessons, handoff, episodes.
- The session review, forced by a stop hook.
- Four skills, installed for both clients.
- The Codex adapter: the same gates for `apply_patch` edits, and `es approve` for red flags.

At the end, a task started in Claude Code can be continued in Codex from the handoff, a red flag
stops both clients, and a session that changed code cannot end without a review.

## 2. What exists after sprint 1 (do not rebuild)

`esworkflow.paths`, `config`, `db` (migration 001), `graph` (builder, index, impact, query, export),
`guard` (flags, path rules, `pre_edit`, `post_edit`, check), `vault.skeleton`, `search.fts`,
`hooks.main` with the Claude adapter, `es` commands `init`, `status`, `index`, `impact`, `why`,
`history`, `flag`, `rule`, `check`, `setup claude`, `cc`.

New runtime dependency in this sprint: `mcp` (the MCP Python SDK). It is imported only by
`esworkflow.mcp.server`, never on the hook path.

## 3. New modules

```text
src/esworkflow/
  sessions.py              # session rows, active session lookup
  secrets.py               # secret patterns
  cards/
    card.py                # build one card
    budget.py              # choose cards for one hook call
    cache.py               # card_cache read, write, invalidate
  memory/
    notes.py
    mistakes.py
    lessons.py
    handoff.py
    episodes.py
  review/review.py         # review_start, review_submit
  vault/generated.py       # handoff.md, past-mistakes.md
  mcp/server.py            # entry point "es-mcp"
  hooks/codex.py           # Codex payload adapter, apply_patch parser
  adapters/
    codex_setup.py
    skills.py              # install the four skills
    templates/             # SKILL.md files, instructions.md
```

Add to `pyproject.toml`: `es-mcp = "esworkflow.mcp.server:main"`.

## 4. Steps

### Step 1. Migration 002

**File.** `db/migrations/002_memory.sql`.

```sql
ALTER TABLE sessions ADD COLUMN last_message TEXT;   -- last assistant message, from the stop hook

CREATE TABLE approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  target TEXT NOT NULL,                -- node id or repo-relative file path
  granted_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  used_by_session TEXT,
  used_at TEXT
);

CREATE TABLE notes (
  id TEXT PRIMARY KEY,                 -- 'n-0001'
  session_id TEXT,
  provider TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('stated','inferred')),
  text TEXT NOT NULL,
  source TEXT NOT NULL,                -- 'agent' | 'developer'
  status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','retired')),
  commit_sha TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE note_nodes (
  note_id TEXT NOT NULL REFERENCES notes(id),
  node_id TEXT NOT NULL,
  PRIMARY KEY (note_id, node_id)
);
CREATE INDEX idx_note_nodes_node ON note_nodes(node_id);

CREATE TABLE lessons (
  id TEXT PRIMARY KEY,                 -- 'L-01'
  text TEXT NOT NULL,
  kind TEXT NOT NULL,
  node_scope TEXT NOT NULL DEFAULT '[]',   -- JSON list of node ids
  count INTEGER NOT NULL DEFAULT 0,
  last_seen TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','proposed','accepted','rejected')),
  proposal TEXT,                       -- JSON, set when status becomes 'proposed'
  promoted_to TEXT,                    -- rule id
  created_at TEXT NOT NULL
);

CREATE TABLE mistakes (
  id TEXT PRIMARY KEY,                 -- 'm-0001'
  session_id TEXT,
  provider TEXT,
  kind TEXT NOT NULL CHECK (kind IN ('missed_caller','broke_invariant','wrong_assumption','skipped_test','scope_creep','other')),
  severity TEXT NOT NULL DEFAULT 'medium' CHECK (severity IN ('low','medium','high')),
  detected_by TEXT NOT NULL CHECK (detected_by IN ('self','check','reviewer','user','ci')),
  what TEXT NOT NULL,
  fix TEXT NOT NULL DEFAULT '',
  lesson_id TEXT REFERENCES lessons(id),
  commit_sha TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE mistake_nodes (
  mistake_id TEXT NOT NULL REFERENCES mistakes(id),
  node_id TEXT NOT NULL,
  PRIMARY KEY (mistake_id, node_id)
);
CREATE INDEX idx_mistake_nodes_node ON mistake_nodes(node_id);

CREATE TABLE reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL UNIQUE,
  provider TEXT,
  changed_nodes TEXT NOT NULL,         -- JSON
  affected_nodes TEXT NOT NULL,
  items TEXT NOT NULL DEFAULT '[]',
  tests_run TEXT NOT NULL DEFAULT '[]',
  skipped TEXT NOT NULL DEFAULT '[]',
  started_at TEXT NOT NULL,
  submitted_at TEXT
);

CREATE TABLE episodes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL UNIQUE,
  provider TEXT,
  branch TEXT,
  started_at TEXT,
  ended_at TEXT,
  summary TEXT,
  nodes TEXT NOT NULL DEFAULT '[]',
  files TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE handoffs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT,
  provider TEXT,
  branch TEXT,
  commit_sha TEXT,
  goal TEXT NOT NULL,
  done TEXT NOT NULL DEFAULT '[]',
  in_progress TEXT NOT NULL DEFAULT '',
  next TEXT NOT NULL DEFAULT '[]',
  decisions TEXT NOT NULL DEFAULT '[]',
  open_questions TEXT NOT NULL DEFAULT '[]',
  resume_cmd TEXT NOT NULL DEFAULT '',
  nodes TEXT NOT NULL DEFAULT '[]',
  mechanical INTEGER NOT NULL DEFAULT 0,   -- 1 when es wrote it because the agent did not
  created_at TEXT NOT NULL,
  consumed_by TEXT
);

CREATE TABLE claims (                  -- filled by vault sync in sprint 3
  id TEXT PRIMARY KEY,
  doc_id TEXT NOT NULL,
  block_id TEXT,
  text TEXT NOT NULL,
  label TEXT NOT NULL,                 -- verified | inferred | question
  node_ids TEXT NOT NULL DEFAULT '[]',
  updated_at TEXT NOT NULL
);

CREATE TABLE card_cache (
  node_id TEXT NOT NULL,
  branch TEXT NOT NULL,
  detail TEXT NOT NULL,                -- 'full' | 'brief'
  card_key TEXT NOT NULL,              -- content hash of the node version the card was built from
  text TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  built_at TEXT NOT NULL,
  PRIMARY KEY (node_id, branch, detail)
);

CREATE TABLE tool_log (                -- MCP tool calls, for the eval
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT,
  provider TEXT,
  tool TEXT NOT NULL,
  node_ids TEXT NOT NULL DEFAULT '[]',
  ms REAL NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL
);
```

Ids such as `m-0001` are the next number for that table, zero padded to four digits (lessons: two).
Allocate them inside the insert transaction.

**Tests.** A sprint 1 database migrates to version 2 without losing rows.

### Step 2. Sessions and secrets

**sessions.py**

- `touch(ctx, session_id, provider, cwd)`: insert or update the row (`worktree`, `branch`,
  `last_seen_at`). Every hook calls it.
- `end(ctx, session_id)`.
- `active(ctx, provider) -> Session`: used by the MCP server, which does not receive a session id
  from the client. Order of lookup:
  1. the environment variable `ES_SESSION_ID`, when set;
  2. the session of this provider with the newest `last_seen_at`, not ended, seen in the last 12 hours;
  3. a new session with id `mcp-<uuid4 hex>` and `provider` from `ES_PROVIDER` (default `cli`).
- Known limit, to state in the README: two sessions of the same client in the same worktree at
  the same time cannot be told apart by the MCP server. Parallel sessions should use separate
  worktrees.

**secrets.py.** `find_secret(text) -> str | None` returns the name of the first matching pattern:

| Name | Pattern |
|---|---|
| private key | `-----BEGIN [A-Z ]*PRIVATE KEY-----` |
| AWS access key | `AKIA[0-9A-Z]{16}` |
| GitHub token | `gh[pousr]_[A-Za-z0-9]{36,}` |
| API key style | `sk-[A-Za-z0-9_-]{20,}` |
| assignment | `(?i)(api[_-]?key|secret|token|passw(or)?d)\s*[:=]\s*\S{8,}` |
| long opaque string | `[A-Za-z0-9+/_=-]{40,}` that contains at least one digit and one letter |

Write tools reject text with a hit and say which pattern matched. Node ids and file paths can be
long: remove known node ids and paths from the text before testing the last pattern.

### Step 3. Notes, mistakes and lessons

**memory/notes.py**

```python
def add_note(ctx, text, kind, node_ids, *, session, source="agent") -> str
def recent_for_node(ctx, node_id, limit=3) -> list[Note]
```

- `text`: one fact, at most 300 characters, no line breaks. Reject otherwise.
- `kind` is `stated` (the developer said it) or `inferred` (the agent concluded it). There is no
  way to store `verified` through this function.
- Every node id must exist in the current graph. Reject unknown ids and name them.
- `recent_for_node`: active notes linked to the node, newest first. If fewer than `limit`, fill
  with notes linked to the node's `contains` parent (the class, then the module).
- After a write: invalidate the card cache (step 5) and create an FTS chunk of kind `note` with
  `ref_id` = note id.

**memory/mistakes.py**

```python
def log_mistake(ctx, kind, what, fix, node_ids, severity, *, detected_by, session) -> MistakeResult
def get(ctx, ids: list[str]) -> list[Mistake]
def for_node(ctx, node_id, limit=3) -> list[Mistake]
```

- `what` at most 400 characters, `fix` at most 400. Secret check on both.
- `for_node` selection order, newest first inside each group, no duplicates, stop at `limit`:
  1. mistakes linked to the node;
  2. mistakes linked to its direct callers and callees;
  3. (sprint 3) mistakes that are similar by vector, marked `similar`.
- After a write: match to a lesson, invalidate cards, regenerate `past-mistakes.md` (step 7).

**memory/lessons.py**

- Matching in this sprint: a new mistake joins an existing lesson when the kind is equal and the
  two share at least one node id or one file path (through the current node versions). When
  several lessons match, take the one with the newest `last_seen`. Otherwise create a new lesson
  whose text is the first sentence of `what`.
- Joining increases `count`, updates `last_seen`, and unions `node_scope`.
- When `count` reaches 3 and `status` is `open`: set `status = 'proposed'` and store the proposal:

```json
{"check_kind": "review", "text": "<lesson text>", "nodes": ["..."], "severity": "warn"}
```

- `accept(ctx, lesson_id)`: create the rule (`promoted_from_lesson` set), set `status = 'accepted'`
  and `promoted_to`. `reject(ctx, lesson_id)`: `status = 'rejected'`. A rejected lesson still
  counts new mistakes but is never proposed again.
- Only the CLI can accept or reject. No MCP tool does.

**Tests.** Three mistakes of the same kind on the same node produce one lesson with count 3 and
status `proposed`. Accepting it creates a rule. A mistake of another kind creates a second lesson.
Unknown node ids are rejected. A text with a fake key is rejected.

### Step 4. Node card

**File.** `cards/card.py`. This replaces the structural card of sprint 1.

```python
def build_card(ctx, node_id, detail="full") -> Card       # Card(node_id, text, tokens)
```

Full card, fields in this order. A field with no content is left out.

```text
[node] shop.pricing.rules.apply_pricing_rules (function, 19 lines)
flag: orange (pricing-critical)
does: converts the model price to the final offer price
invariants: offer_price <= predicted_price (r-004, review)
callers: 3, flagged: shop.api.routes.get_offer [red]
mistakes (last 3):
  - m-0142 2026-12-02 missed_caller, codex: get_offer was not updated; lesson L-07
recent memories (last 3):
  - 2026-12-03 [stated] region adjustment runs only when the flag is on
tests: tests.pricing.test_rules.test_floor
depends: configured_by PRICING_MARGIN_PCT
recent changes: 2026-11-05 by a teammate, region floor
decisions: ADR-007 margin rules
open: is the floor per region or per state?
```

| Field | Source in this sprint | Added in sprint 3 |
|---|---|---|
| header | node kind, `end_line - start_line + 1` | |
| `flag` | `effective_flag` | |
| `does` | summary of a note anchored to the node, else `node_versions.doc` | |
| `invariants` | active rules of kind `review` whose `spec.nodes` contains the node or an ancestor | `contract.invariants` and `checks` from synced notes |
| `callers` | count of internal callers; the flagged ones by name, at most 3 | |
| `mistakes` | `mistakes.for_node` | vector matches |
| `recent memories` | `notes.recent_for_node` | |
| `tests` | test functions with a `calls` edge to the node, at most 3 | `quality.gaps` from notes |
| `depends` | none | `relations` from synced notes |
| `recent changes` | the snapshot that started the current version: date, then the provider of the session, or the commit author and subject | |
| `decisions` | none | notes of type `decision` anchored to the node |
| `open` | none | claims labeled `question` |

Rules:

- Budget: `cards.max_tokens` (500). Add fields in order. Add list fields line by line. Stop before
  the line that would exceed the budget. Never pad a card to reach `cards.min_tokens`; 150 is the
  expected size of a card for a node with little known about it, not a floor.
- Every line is one line. Cut free text (reasons, notes, mistake text) at 160 characters.
- Lines from a stale note end with ` (stale)` (sprint 3 sets the status).
- Cards state facts. No imperative sentences.
- Brief card, one line: `[node] <id> flag=<level|none> callers=<n> mistakes=<n> (brain.node_card for details)`.

**File.** `cards/budget.py`.

```python
def cards_for_edit(ctx, session_id, touched: list[str], neighbors: list[str]) -> CardSet
```

- Full cards for touched nodes that have a flag, a mistake or a memory, ordered by flag level
  (red, orange, watch, none), then by number of mistakes.
- Stop adding full cards when the total would pass `cards.hook_budget_tokens` (1,500). The rest,
  and flagged neighbors, get brief cards.
- Skip a node when `session_cards` already holds the same card hash for this session.
- Hard cap of 9,500 characters for the whole text.
- Change `guard.gates.pre_edit` to use this. An unflagged node with no mistakes and no memories
  gets no card at all.

**Tests.** Golden-file tests for a full and a brief card. A card with many mistakes and notes stays
at or under 500 tokens and keeps the flag and invariants. Budget test: six touched nodes with long
cards give full cards up to 1,500 tokens and brief cards after that. A second call in the same
session returns nothing new.

### Step 5. Card cache

**File.** `cards/cache.py`.

- `get(ctx, node_id, detail)`: return the cached text when a row exists and its `card_key` equals
  the current `content_hash` of the node. Otherwise build, store and return.
- `invalidate(ctx, node_ids)` and `invalidate_all(ctx)` delete rows.

Every write that can change a card must invalidate it:

| Write | Invalidate |
|---|---|
| flag set or removed | the node and every node it contains; its direct callers and callees (their `callers ... flagged` line) |
| note added or retired | the linked nodes and every node they contain |
| mistake logged | the linked nodes, and their direct callers and callees |
| rule added, removed, accepted from a lesson | all |
| vault sync changed a note (sprint 3) | the nodes in its anchors |
| new node version | nothing to do, the key no longer matches |

- Count hits and misses per hook call in `hook_log.cache_hits`.
- Deleting the whole table must never change any card text. Add a test for that: build all cards,
  delete the cache, build again, compare.

**Tests.** After each write type in the table, the next card shows the new fact.

### Step 6. Handoff and episodes

**memory/handoff.py**

```python
def write_handoff(ctx, session, *, goal, done, in_progress, next, decisions, open_questions, resume_cmd) -> int
def read_handoff(ctx, session) -> Handoff | None
def mechanical_handoff(ctx, session, last_message: str | None) -> int
```

- Word count over all text fields. More than 200 words is rejected with a message that asks for a
  shorter version (the target is about 150).
- Secret check on every field.
- `branch`, `commit_sha` and `nodes` (the session's changed nodes) are filled by the function.
- `read_handoff`: the newest handoff of the current branch, else the newest overall. Set
  `consumed_by` to the reading session. A session never reads its own handoff.
- `mechanical_handoff` is the fallback when the agent wrote none: `goal = "unknown, the agent wrote
  no handoff"`, `done` = the changed node ids, `in_progress` = `last_message` cut at 200 characters,
  `open_questions` = the review items marked `cannot_tell` and the skipped items,
  `resume_cmd = "git status && git diff --stat"`, `mechanical = 1`.

**memory/episodes.py.** `write_episode(ctx, session)`: one row per session (upsert) with the
branch, the times, the changed nodes and files, and a summary line built from the handoff goal and
the counts (`changed 4 nodes in 2 files, 1 mistake logged`). Create an FTS chunk of kind `episode`.

### Step 7. Generated vault files

**File.** `vault/generated.py`. Both files are written atomically and only by this module.

`.es/vault/90-Sessions/handoff.md`: the newest handoff as readable markdown, with the session id,
provider, branch and date in the first lines.

`.es/vault/95-Memory/past-mistakes.md`:

```markdown
# Past mistakes

Generated from the brain database. Do not edit this file.

## Lessons

| Id | Kind | Seen | Status | Lesson |
|---|---|---|---|---|
| L-07 | missed_caller | 3 | proposed | Callers of apply_pricing_rules must be updated together |

## Mistakes

### m-0142
2026-12-02, codex, missed_caller, severity medium, detected by reviewer
Nodes: shop.pricing.rules.apply_pricing_rules
What: get_offer was not updated after the signature changed.
Fix: updated the call and added a test.
Lesson: L-07
```

Regenerate after every mistake, lesson change and handoff. Keep the newest 200 mistakes in the file.

### Step 8. Session review

**File.** `review/review.py`.

```python
def review_start(ctx, session) -> dict
def review_submit(ctx, session, items, tests_run, skipped, mistakes) -> dict
```

`review_start`:

1. `sync_with_git`, so the graph matches the files even if a post-edit hook did not run.
2. Changed nodes: the union of `session_changes` for the session and the uncommitted changes
   (`impact(None)` at distance 0). Deduplicate.
3. Affected nodes: `impact` with `hops = 2` from the changed nodes, without the changed ones.
4. Invariants: for each changed or affected node, the `invariants` lines of its card source
   (rules of kind `review`), each with the node id and the rule id.
5. Tests: test functions with a `calls` edge to a changed or affected node, as pytest ids
   (`apps/shop/tests/pricing/test_rules.py::test_floor`; methods as `File::Class::method`), with
   the working directory to run them from. At most 20, changed nodes first.
6. Similar past mistakes: `mistakes.for_node` for each changed node, at most 5 in total.
7. Insert or reset the `reviews` row for the session.
8. Return the packet:

```json
{
  "session_id": "...",
  "changed_nodes": [{"node_id": "...", "change": "modified", "path": "...", "flag": "orange"}],
  "affected_nodes": [{"node_id": "...", "distance": 1, "flag": "red", "reason": "..."}],
  "invariants": [{"node_id": "...", "text": "offer_price <= predicted_price", "rule_id": "r-004"}],
  "tests": [{"id": "apps/shop/tests/pricing/test_rules.py::test_floor", "cwd": "apps/shop"}],
  "similar_mistakes": [{"id": "m-0142", "kind": "missed_caller", "what": "..."}],
  "instructions": "Run the tests. Judge each invariant as holds, violated or cannot_tell, with one line of evidence. List everything you skipped and every mistake you made. Then call review_submit."
}
```

Keep the packet under 8,000 characters: cut lists and set `"truncated": true`.

`review_submit`:

- `items`: `[{"node_id", "invariant", "verdict": "holds"|"violated"|"cannot_tell", "evidence"}]`.
- `tests_run`: `[{"id" or "command", "passed": bool}]`.
- `skipped`: list of strings.
- `mistakes`: `[{"kind", "what", "fix", "node_ids", "severity"}]`, logged with `detected_by = 'self'`.
- Every `violated` item that has no matching entry in `mistakes` is logged as a mistake of kind
  `broke_invariant`, `detected_by = 'check'`.
- A failed test without a mistake entry is logged as `skipped_test` when the agent did not fix it.
- Store the review (`submitted_at`). Calling again for the same session updates the same row
  (idempotent).
- Items with `cannot_tell` and all `skipped` entries are returned as `open_questions` and are put
  into the handoff by the caller.
- Write the episode. (Sprint 3 adds: embed changed nodes, mark stale notes.)
- Return `{"review_id", "mistakes_logged", "open_questions"}`.

**Tests.** Start after a change in the fixture: the packet lists the changed function, `get_offer`
as affected, and `test_floor` as a test. Submit with one violated item and no mistake: one mistake
with `detected_by = 'check'` exists. Submit twice: one review row.

### Step 9. MCP server

**File.** `mcp/server.py`, entry point `es-mcp`.

Use the official MCP Python SDK. On 2026-12-06 the current stable line was v2, whose minimal
server is:

```python
from mcp.server import MCPServer

mcp = MCPServer("brain")

@mcp.tool()
def locate(query: str, k: int = 8) -> dict:
    """Find the nodes that best match a question."""
    ...

def main() -> None:
    mcp.run()          # stdio transport
```

Check the SDK documentation (https://py.sdk.modelcontextprotocol.io/) for the installed version
before coding: the import path changed between v1 (`from mcp.server.fastmcp import FastMCP`) and
v2, and the way to run over stdio must be confirmed there. Pin the major version in
`pyproject.toml` and record it in `docs/DECISIONS.md`.

Rules for every tool:

- The server finds the brain from its working directory. If there is no brain, every tool returns
  `{"error": "no brain in this repository, run es init"}`. It must start even then, because a
  client may launch it in any folder.
- Resolve the session with `sessions.active(ctx, provider)`; the provider comes from the
  environment variable `ES_PROVIDER` that the adapter sets. Use the session's `worktree` and
  `branch` as the context of the call.
- Return a JSON-serializable `dict`. Errors are returned as `{"error": "..."}`, never raised.
- Hard cap of 8,000 characters per response. Cut lists and add `"truncated": true`.
- Write one `tool_log` row per call.
- Nothing is printed to stdout except the protocol. Log to `.es/logs/mcp.log`.
- There is no tool that sets a flag, changes a rule, accepts a lesson or marks anything verified.

| Tool | Arguments | Result | Writes |
|---|---|---|---|
| `locate` | `query: str`, `k: int = 8` | `{"results": [{"node_id", "kind", "path", "line", "summary", "score"}]}` from `search.fts` | No |
| `node_card` | `target: str` (file path or node id), `detail: "full" or "brief" = "full"` | `{"cards": [{"node_id", "text", "tokens"}]}`. At most five full cards; a file with more nodes returns the five with the strongest flags and brief cards for the rest. Also marks them in `session_cards` | No |
| `impact` | `target: str or null`, `hops: int = 2` | `{"changed": [...], "affected": [{"node_id", "distance", "direction", "via", "flag", "reason", "path"}], "unresolved_out": n}` | No |
| `history` | `target: str`, `limit: int = 10` | `{"versions": [{"node_id", "snapshot_id", "created_at", "commit_sha", "by", "change"}]}` | No |
| `mistake_get` | `ids: list[str]` (at most 10) | `{"mistakes": [full records with node ids and lesson text]}` | No |
| `handoff_read` | none | `{"handoff": {...} or null}` | Marks it consumed |
| `handoff_write` | `goal`, `done: list[str]`, `in_progress: str`, `next: list[str]`, `decisions: list[str]`, `open_questions: list[str]`, `resume_cmd: str` | `{"id", "words"}` | Yes |
| `note_add` | `text`, `kind`, `node_ids: list[str] = []` | `{"id"}` | Yes |
| `mistake_log` | `kind`, `what`, `fix = ""`, `node_ids = []`, `severity = "medium"` | `{"id", "lesson_id", "lesson_count"}`, `detected_by = 'self'` | Yes |
| `review_start` | none | the packet of step 8 | Index only |
| `review_submit` | `items`, `tests_run`, `skipped`, `mistakes` | `{"review_id", "mistakes_logged", "open_questions"}` | Yes |

Write each tool's docstring as a one-sentence instruction for the agent, because clients show it
as the tool description.

**Tests**

- Call the tool functions directly (they are plain functions) against the fixture brain.
- One protocol test: start `es-mcp` as a subprocess, connect with the SDK's client over stdio,
  list the tools (eleven names), call `locate`.
- A response larger than the cap is cut and marked.
- Started in a folder without a brain, the server lists its tools and every call returns the error object.

### Step 10. Stop, session-start, session-end and pre-compact hooks (Claude Code)

**Files.** `guard/gates.py` (new functions), `hooks/claude.py`, `adapters/claude_setup.py`.

Core functions:

```python
def session_start(ctx, session_id, provider, cwd, source: str) -> str | None   # context to add
def stop(ctx, session_id, provider, cwd, already_continued: bool, last_message: str | None) -> StopDecision
def session_end(ctx, session_id, provider, cwd) -> None
def pre_compact(ctx, session_id, provider, cwd) -> None
```

`session_start`: touch the session. Build the context (at most 400 tokens):

```text
Brain handoff from the previous session (<provider>, <date>, branch <branch>):
goal: ...
done: ...
in progress: ...
next: ...
open questions: ...
resume: <resume_cmd>
```

When `source` is `compact` or `resume`, use the session's own newest handoff if there is one.
Add nothing when no handoff exists.

`stop`:

1. Store `last_message` on the session row (add a column `last_message` in migration 002).
2. If the session has no `session_changes` rows: allow.
3. If a review of this session exists with `submitted_at` later than the newest `session_changes`
   row: allow.
4. Otherwise block, with this reason, and increase `sessions.stop_blocks`:

```text
This session changed code and has no review yet. Use the brain-review skill now:
call brain.review_start, run the listed tests, judge each invariant, then call brain.review_submit
with everything you skipped and every mistake. Then write the handoff with brain.handoff_write.
```

5. Loop protection: when `stop_blocks` is already 2, allow the stop, log a mistake (`kind =
   'other'`, `what = 'session ended without a review'`, `detected_by = 'check'`) and write a
   mechanical handoff.

`session_end`: end the session, write the episode, and write a mechanical handoff when the
session changed code and wrote no handoff. This hook has a very short time budget in both
clients, so keep it to database writes.

`pre_compact`: write a mechanical handoff for the session, so `session_start` with source
`compact` can bring the state back.

Claude Code adapter (check the hooks reference again before coding):

| Event | Input used | Output |
|---|---|---|
| `SessionStart` | `session_id`, `cwd`, `source` (`startup`, `resume`, `clear`, `compact`, `fork`) | `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "..."}}` |
| `Stop` | `session_id`, `cwd`, `stop_hook_active`, `last_assistant_message` | to block: `{"decision": "block", "reason": "..."}`. To allow: no output |
| `SessionEnd` | `session_id`, `cwd` | none |
| `PreCompact` | `session_id`, `cwd` | none |

Add the four events to `.es/adapters/claude/settings.json` (no matcher, timeouts 10, 10, 5, 10
seconds; `SessionEnd` hooks share a small total budget in Claude Code, so it must finish fast).

`es cc` now also passes the MCP server:

```text
claude --settings .../.es/adapters/claude/settings.json \
       --mcp-config .../.es/adapters/claude/mcp.json \
       --append-system-prompt-file .../.es/adapters/instructions.md  ARGS...
```

`.es/adapters/claude/mcp.json`:

```json
{"mcpServers": {"brain": {"type": "stdio", "command": "<absolute path of es-mcp>", "args": [],
  "env": {"ES_PROVIDER": "claude"}}}}
```

Confirm the JSON shape with the Claude Code MCP documentation or `claude mcp --help`.

**Tests.** `stop` allows when nothing changed, blocks when code changed and no review exists,
allows after `review_submit`, blocks again after a further edit, and gives up after two blocks
with a logged mistake. `session_start` returns the handoff of the other provider. Adapter JSON
shapes are exact.

### Step 11. Skills and standing instructions

**Files.** `adapters/templates/`, `adapters/skills.py`.

`instructions.md` (the same text for both clients):

```text
This repository has a brain MCP server named "brain".
- Before you edit code, use the brain-edit skill.
- At the start and at the end of every session, use the brain-handoff skill.
- When you learn a durable fact about the code or the developer's intent, use the brain-notes skill.
- Before you finish a session that changed code, use the brain-review skill.
- Flags and hard rules are set by the developer. Do not try to change them.
- Do not edit files under .es/.
```

Four skills. Each is a folder with one `SKILL.md` that starts with YAML frontmatter (`name`,
`description`). Both clients read this format.

```markdown
---
name: brain-edit
description: Use before editing code in a repository that has the brain MCP server.
---
1. Call the brain tool node_card for the files or nodes you will change.
2. Read the mistakes and recent memories on the card before you plan the edit. If a listed mistake looks relevant, call mistake_get with its id.
3. Red flag: stop and ask the user. Orange: say what you will change and why, then continue. Watch: continue.
4. After the edit, call impact. If a flagged caller is affected, tell the user.
5. Never change flags or hard rules yourself, and never edit files under .es/.
```

```markdown
---
name: brain-handoff
description: Use at the start and at the end of every session in a repository that has the brain MCP server.
---
Start: call handoff_read. Say in two lines where the work stands. Do not redo finished steps.
End, or before compaction: call handoff_write with goal, done, in_progress, next, decisions, open_questions and resume_cmd. At most 150 words in total.
```

```markdown
---
name: brain-notes
description: Use when you learn a durable fact about the code or the user's intent.
---
Call note_add with one sentence. kind is stated if the user said it, inferred if you concluded it.
Attach node ids when you can. One fact per note. No secrets, no customer data.
```

```markdown
---
name: brain-review
description: Use before you finish any session that changed code.
---
1. Call review_start.
2. Run the listed tests. For each invariant answer holds, violated or cannot_tell, with one line of evidence.
3. List everything you skipped or got wrong in mistakes. Be complete. Logging a mistake is expected, not penalized.
4. Call review_submit.
5. Call handoff_write.
```

Install locations (user level, so nothing is written into the repository):

| Client | Folder |
|---|---|
| Claude Code | `~/.claude/skills/<skill name>/SKILL.md` |
| Codex | `~/.agents/skills/<skill name>/SKILL.md` |

- `install_skills(client)` writes the files and records each written path and its hash in
  `.es/adapters/manifest.json`.
- If a skill folder with the same name exists and its `SKILL.md` was not written by es (hash
  differs from the manifest of any brain, or no manifest entry), do not overwrite it. Report it.
- `es setup claude` and `es setup codex` call it and print every file they wrote.

### Step 12. Codex adapter

**Files.** `hooks/codex.py`, `adapters/codex_setup.py`. Facts below were read from the Codex hooks
and MCP documentation on 2026-12-06 (https://learn.chatgpt.com/docs/hooks,
https://learn.chatgpt.com/codex/extend/mcp). Check both again before coding.

**12.1 Files written by `es setup codex`**

`.codex/hooks.json` in the repository root:

```json
{
  "hooks": {
    "PreToolUse":  [{"matcher": "apply_patch|Edit|Write",
                     "hooks": [{"type": "command", "command": "<abs es-hook> codex pre-edit", "timeout": 10}]}],
    "PostToolUse": [{"matcher": "apply_patch|Edit|Write",
                     "hooks": [{"type": "command", "command": "<abs es-hook> codex post-edit", "timeout": 20}]}],
    "Stop":         [{"hooks": [{"type": "command", "command": "<abs es-hook> codex stop", "timeout": 10}]}],
    "SessionStart": [{"hooks": [{"type": "command", "command": "<abs es-hook> codex session-start", "timeout": 10}]}],
    "SessionEnd":   [{"hooks": [{"type": "command", "command": "<abs es-hook> codex session-end", "timeout": 3}]}],
    "PreCompact":   [{"hooks": [{"type": "command", "command": "<abs es-hook> codex pre-compact", "timeout": 10}]}]
  }
}
```

`.codex/config.toml` in the repository root:

```toml
[mcp_servers.brain]
command = "<absolute path of es-mcp>"
args = []
startup_timeout_sec = 20

[mcp_servers.brain.env]
ES_PROVIDER = "codex"
```

Rules for writing these files:

- If `.codex/hooks.json` or `.codex/config.toml` is tracked by git (`git ls-files --error-unmatch`),
  do not touch it. Print the snippet and tell the developer to add it to `~/.codex/hooks.json` or
  `~/.codex/config.toml` themselves.
- If the file exists and is not tracked, merge: keep everything that is there, add or replace only
  the `brain` entries. Keep a copy of the previous file in `.es/adapters/codex/backup/`.
- Add `.codex/hooks.json` and `.codex/config.toml` to `<git common dir>/info/exclude`.
- Record the written files in `.es/adapters/manifest.json`.
- Codex runs project hooks only in a trusted project, and every new or changed hook must be
  reviewed and trusted by the developer (the `/hooks` command in the Codex CLI). `es setup codex`
  prints this as the next step. es never tries to bypass hook trust.
- Standing instructions reach Codex through the session-start hook: the adapter prepends
  `instructions.md` to the handoff context. `AGENTS.md` is not created or changed.

`es cx [ARGS]...` runs `es setup codex` when the manifest has no Codex entry, then replaces the
process with `codex ARGS...`.

**12.2 Payloads**

Common input fields: `session_id`, `transcript_path`, `cwd`, `hook_event_name`, `model`.
`PreToolUse` adds `turn_id`, `permission_mode`, `tool_name`, `tool_use_id`, `tool_input`.
`PostToolUse` adds `tool_response`.

File edits arrive as `tool_name = "apply_patch"` with the patch text in `tool_input.command`.
The matcher `Edit` or `Write` also matches `apply_patch`, but `tool_name` stays `apply_patch`.
The documentation does not describe the patch format, so first capture real payloads with
`ES_HOOK_DEBUG=1` and write the parser against them. The expected format is:

```text
*** Begin Patch
*** Update File: shop/pricing/rules.py
@@ def apply_pricing_rules(price, item, features):
 context line
-removed line
+added line
*** Add File: shop/new_module.py
+first line
*** Delete File: shop/old.py
*** End Patch
```

An `*** Update File:` section may be followed by `*** Move to: <path>`.

`parse_patch(text) -> list[PatchFile]` with `path`, `action` (`update`, `add`, `delete`, `move`)
and `hunks`, each hunk carrying the old text (context lines plus removed lines, in order).

Pre-edit for Codex:

1. One `EditRequest` per hunk (or one per file for add and delete), with `old_text` from the hunk
   and `can_ask = False`.
2. Combine the decisions: any `deny` wins. Contexts are joined inside the card budget.
3. If parsing fails, fall back to one request per path found by the regular expression
   `^\*\*\* (?:Update|Add|Delete) File: (.+)$`, with `old_text = None`. If no path is found, allow
   and log the payload.

Outputs:

- Deny: `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "..."}}`
- Codex does not support `permissionDecision: "ask"` for this hook. Never send it.
- Context only: `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "..."}}`
- Post-edit context: the same shape with `"hookEventName": "PostToolUse"`.
- Stop: input has `stop_hook_active` and `last_assistant_message`. To continue the turn print
  `{"decision": "block", "reason": "<text>"}`. Codex uses the reason as the next prompt. Plain
  text output is invalid for this event.
- Session start: input has `source`. Output `{"hookSpecificOutput": {"hookEventName":
  "SessionStart", "additionalContext": "..."}}`.

**12.3 Approval of red flags: `es approve`**

Because Codex cannot ask, the gate denies and tells the agent to ask the developer. The developer
then runs:

```text
es approve <node id or file path> [--minutes N]
```

- Inserts an `approvals` row that expires after `guard.approval_minutes` (default 10).
- `pre_edit`, before returning `ask` or `deny` for a red flag, looks for an unused, unexpired
  approval whose target is the touched node, the red-flagged neighbor that caused the stop, or the
  file. If found: mark it used (`used_by_session`, `used_at`) and continue as for an orange flag
  (allow, with the card).
- One approval allows one edit request. The same mechanism works for Claude Code sessions that
  run without a permission prompt.
- Add `es approve` to the CLI. Listing: `es approve --list`.

**Tests**

- `parse_patch` on recorded patches: update, add, delete, move, several files, several hunks.
- A patch that touches a red-flagged function is denied with the `es approve` hint. After
  `es approve <node>`, the same patch is allowed once, and denied again the next time.
- A patch with a hunk inside an unflagged, unrelated function of the same file is allowed.
- Merge logic for an existing untracked `.codex/config.toml`. A tracked file is never changed.
- After `es setup codex`, `git status --porcelain` is empty.

### Step 13. CLI additions

| Command | Behavior |
|---|---|
| `es approve TARGET [--minutes N]`, `es approve --list` | Step 12.3 |
| `es handoff [--json]` | Print the newest handoff |
| `es note add TEXT [--node ID]...` | A note from the developer: `kind = stated`, `source = developer` |
| `es mistake add --kind K --what TEXT [--fix TEXT] [--node ID]... [--severity S] [--detected-by user or reviewer or ci]` | Log a mistake that a person or CI found. Default `--detected-by user`. This is how escaped mistakes enter the eval |
| `es mistake list [--limit N]` | |
| `es lesson list`, `es lesson accept ID`, `es lesson reject ID` | Step 3 |
| `es rule add --kind review --node ID... --text TEXT` | An invariant for the session review and the card |
| `es mem search TEXT` | Keyword search over notes, episodes, mistakes and vault notes |
| `es setup codex`, `es cx [ARGS]...` | Step 12 |
| `es status` | Add: sessions in the last 7 days by provider, reviews, mistakes, lessons by status, cards built and cache hit rate |

`es check --staged`: when a blocking check fails and a session touched the same nodes in the last
24 hours, log a mistake with `detected_by = 'check'` for that session.

### Step 14. End-to-end checks

Automated (integration tests, no real client needed): simulate two sessions by feeding recorded
hook payloads and calling MCP tool functions.

1. Session A (`claude`): session-start, pre-edit and post-edit on `apply_pricing_rules`,
   `note_add`, stop (blocked), `review_start`, `review_submit` with one mistake, `handoff_write`,
   stop (allowed), session-end.
2. Session B (`codex`): session-start returns the handoff of A and the standing instructions.
   `node_card` for `apply_pricing_rules` shows the note and the mistake of A. A patch on
   red-flagged `get_offer` is denied; after `es approve` it passes.
3. `past-mistakes.md` and `handoff.md` exist and contain the entries.

Acceptance run on the test project (rules in `docs/sprints/sprint-1.md` section 5), recorded in
`docs/test-runs/sprint-2.md`. Steps 1 and 2 need real client sessions, so the developer runs them
or watches them:

1. `es cc` in the test project, on the test branch. Check that the eleven tools are listed. Ask
   for a small real change to one function. Expect: the card before the edit, the impact note
   after it, a blocked stop until the review is submitted, one note added with `note_add`, a
   handoff at the end.
2. `es cx` in the same project after trusting the hooks. Expect: the session starts with the
   handoff of step 1 and the standing instructions; `node_card` for the changed function shows
   the note and any mistake of step 1; a patch on a red-flagged function is denied with the
   `es approve` hint, and passes once after `es approve`.
3. `.es/vault/90-Sessions/handoff.md` and `.es/vault/95-Memory/past-mistakes.md` exist and hold
   the entries.
4. `git status --porcelain` shows only the intended test edits. Undo them with `git restore`.
5. Capture raw hook payloads of both clients with `ES_HOOK_DEBUG=1`. Before saving any of them
   under `tests/fixtures/payloads/` in this repository, replace paths, ids, prompts and code with
   generic values, so nothing of the test project enters this repository.
6. Record the hook latency (95th percentile) with cards on, and the tokens added per session.

## 5. Acceptance criteria for sprint 2

- [ ] `es-mcp` lists eleven tools and each returns the documented shape.
- [ ] A node card shows a note and a mistake that an earlier session logged, and stays within 500 tokens.
- [ ] One hook call adds at most 1,500 tokens of cards and at most 9,500 characters.
- [ ] Deleting `card_cache` changes no card text.
- [ ] A session that changed code is blocked at stop until `review_submit`, at most twice.
- [ ] A handoff written in one provider is delivered at session start in the other.
- [ ] The same red flag stops a Claude Code edit (`ask`) and a Codex patch (`deny` plus `es approve`).
- [ ] Three similar mistakes produce a proposed lesson; accepting it creates a rule.
- [ ] No MCP tool can set a flag, change a rule, accept a lesson or mark a claim verified.
- [ ] After `es setup claude` and `es setup codex`, `git status --porcelain` is empty.
- [ ] Hook latency (95th percentile) is still under 200 ms with cards on. Record the numbers.
- [ ] The acceptance run on the test project is recorded in `docs/test-runs/sprint-2.md`.

## 6. Out of scope for sprint 2

Embeddings and vector search, vault sync of notes written by people, stale detection, enrichment
(sprint 3). Test rules, report, backup, purge (sprint 4).
