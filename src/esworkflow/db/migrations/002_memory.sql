-- 002_memory: approvals, notes, mistakes, lessons, reviews, episodes, handoffs, claims,
-- card cache and MCP tool log.

ALTER TABLE sessions ADD COLUMN last_message TEXT;   -- last assistant message, from the stop hook
ALTER TABLE hook_log ADD COLUMN cache_misses INTEGER NOT NULL DEFAULT 0;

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
  submitted_at TEXT,
  last_change_rowid INTEGER NOT NULL DEFAULT 0   -- newest session_changes rowid the review covers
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

CREATE INDEX idx_approvals_target ON approvals(target);
CREATE INDEX idx_mistakes_session ON mistakes(session_id);
CREATE INDEX idx_handoffs_branch ON handoffs(branch, created_at);
CREATE INDEX idx_tool_log_created ON tool_log(created_at);
