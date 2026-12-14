-- 008_pass1_cache: pass 1 results of files parsed with tree-sitter (sprint 5 step 11).
-- When an edit makes other files resolve again, their unchanged bindings and references are read
-- from here instead of parsing them again (the post-edit hook budget). Keyed by the file hash
-- and a format string; a row whose key does not match is ignored and replaced. Deleting the
-- table only costs parsing.

CREATE TABLE pass1_cache (
  path TEXT NOT NULL,
  branch TEXT NOT NULL,
  cache_key TEXT NOT NULL,             -- '<PASS1_FORMAT>:<file hash>'
  module_id TEXT NOT NULL,
  data TEXT NOT NULL,                  -- JSON: nodes (without text), raw refs, bindings
  PRIMARY KEY (path, branch)
);

-- The interface of each file (its node ids and kinds, module-level and export bindings, class
-- bases): when an edit leaves it unchanged, no other file needs resolving again. NULL: unknown,
-- so the other files are resolved again (rows from before this migration).
ALTER TABLE files ADD COLUMN interface_hash TEXT;

-- The edges of one file (every resolution reads them): without this index each read scanned
-- every edge of the branch (12 ms at 110,000 edges, on every post-edit hook).
CREATE INDEX idx_edges_path ON edges(branch, path) WHERE valid_to IS NULL;
