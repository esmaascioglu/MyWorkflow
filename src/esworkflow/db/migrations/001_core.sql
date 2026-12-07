-- 001_core: graph, snapshots, sessions, guard, vault registry, keyword index, hook log.

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  provider TEXT NOT NULL,              -- 'claude' | 'codex' | 'cli'
  worktree TEXT NOT NULL,              -- absolute path of the worktree root
  branch TEXT NOT NULL,
  started_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  ended_at TEXT,
  stop_blocks INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch TEXT NOT NULL,
  commit_sha TEXT,
  dirty INTEGER NOT NULL DEFAULT 0,    -- 1 when the working tree differed from the commit
  kind TEXT NOT NULL,                  -- 'full' | 'incremental'
  session_id TEXT,                     -- set when a hook caused the snapshot
  author TEXT,                         -- "name|date|subject" of the commit, from git log -1
  created_at TEXT NOT NULL
);

CREATE TABLE files (                   -- parse cache
  path TEXT NOT NULL,
  branch TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  error TEXT,                          -- syntax error message, if the file could not be parsed
  indexed_at TEXT NOT NULL,
  PRIMARY KEY (path, branch)
);

CREATE TABLE nodes (
  id TEXT PRIMARY KEY,                 -- python FQN, or 'unresolved:<expr>'
  kind TEXT NOT NULL,                  -- module | class | function | method | unresolved
  external INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE node_versions (
  node_id TEXT NOT NULL REFERENCES nodes(id),
  branch TEXT NOT NULL,
  content_hash TEXT NOT NULL,          -- 'sha1:<40 hex>' of text
  text TEXT NOT NULL,
  doc TEXT,                            -- first line of the docstring, if any
  path TEXT NOT NULL,
  start_line INTEGER NOT NULL,
  end_line INTEGER NOT NULL,
  valid_from INTEGER NOT NULL REFERENCES snapshots(id),
  valid_to INTEGER REFERENCES snapshots(id)   -- NULL means current
);
CREATE INDEX idx_nv_current ON node_versions(branch, node_id) WHERE valid_to IS NULL;
CREATE INDEX idx_nv_path ON node_versions(branch, path) WHERE valid_to IS NULL;

CREATE TABLE edges (
  branch TEXT NOT NULL,
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  type TEXT NOT NULL,                  -- contains | imports | calls | inherits | references
  key INTEGER NOT NULL,                -- 0,1,2... for parallel edges
  path TEXT,
  line INTEGER,
  valid_from INTEGER NOT NULL REFERENCES snapshots(id),
  valid_to INTEGER REFERENCES snapshots(id)
);
CREATE INDEX idx_edges_target ON edges(branch, target, type) WHERE valid_to IS NULL;
CREATE INDEX idx_edges_source ON edges(branch, source, type) WHERE valid_to IS NULL;

CREATE TABLE session_changes (         -- what a session changed, filled by the post-edit gate
  session_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  change TEXT NOT NULL,                -- added | modified | deleted
  snapshot_id INTEGER NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE session_cards (           -- cards already sent in a session
  session_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  card_hash TEXT NOT NULL,
  PRIMARY KEY (session_id, node_id)
);

CREATE TABLE flags (
  node_id TEXT PRIMARY KEY,
  level TEXT NOT NULL CHECK (level IN ('red','orange','watch')),
  reason TEXT NOT NULL,
  set_by TEXT NOT NULL,
  set_at TEXT NOT NULL
);

CREATE TABLE rules (
  id TEXT PRIMARY KEY,                 -- 'r-000', 'r-001', ...
  text TEXT NOT NULL,
  check_kind TEXT NOT NULL CHECK (check_kind IN ('path','test','review')),
  spec TEXT NOT NULL DEFAULT '{}',     -- JSON, depends on check_kind
  severity TEXT NOT NULL DEFAULT 'block' CHECK (severity IN ('block','warn')),
  active INTEGER NOT NULL DEFAULT 1,
  built_in INTEGER NOT NULL DEFAULT 0,
  promoted_from_lesson TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE docs (                    -- registry of vault notes
  doc_id TEXT PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,           -- relative to .es/vault
  type TEXT NOT NULL,
  summary TEXT,
  node_ids TEXT NOT NULL DEFAULT '[]', -- JSON list
  node_hashes TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'current',   -- current | stale
  generated_by TEXT,                   -- 'es-skeleton' | 'es-enrich' | NULL for notes written by people
  generated_hash TEXT,                 -- hash of the file as es wrote it
  last_verified TEXT
);

CREATE TABLE chunks (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                  -- code | note | claim | episode | mistake
  ref_id TEXT NOT NULL,                -- node id, doc id, ...
  part INTEGER NOT NULL DEFAULT 0,
  node_id TEXT,
  path TEXT,
  branch TEXT,
  content_hash TEXT NOT NULL,
  text TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  UNIQUE (kind, ref_id, part, branch)
);
CREATE VIRTUAL TABLE fts_chunks USING fts5(text, content='chunks', content_rowid='id');

CREATE TRIGGER chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO fts_chunks(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO fts_chunks(fts_chunks, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER chunks_au AFTER UPDATE ON chunks BEGIN
  INSERT INTO fts_chunks(fts_chunks, rowid, text) VALUES ('delete', old.id, old.text);
  INSERT INTO fts_chunks(rowid, text) VALUES (new.id, new.text);
END;

CREATE TABLE hook_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT,
  provider TEXT,
  event TEXT NOT NULL,                 -- pre-edit | post-edit | stop | session-start | ...
  node_ids TEXT NOT NULL DEFAULT '[]',
  decision TEXT,                       -- allow | ask | deny | block | none
  tokens_added INTEGER NOT NULL DEFAULT 0,
  cards INTEGER NOT NULL DEFAULT 0,
  cache_hits INTEGER NOT NULL DEFAULT 0,
  ms REAL NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX idx_hook_log_created ON hook_log(created_at);
CREATE INDEX idx_session_changes_session ON session_changes(session_id);

INSERT INTO meta (key, value) VALUES ('schema_version', '1');

INSERT INTO rules (id, text, check_kind, spec, severity, active, built_in, created_at) VALUES
  ('r-000', 'Agents may not edit the brain folder', 'path', '{"deny_write": [".es/**"]}',
   'block', 1, 1, '2026-12-06T00:00:00Z'),
  ('r-001', 'Agents may not edit files outside the repository', 'path', '{"outside_repo": true}',
   'block', 1, 1, '2026-12-06T00:00:00Z');
