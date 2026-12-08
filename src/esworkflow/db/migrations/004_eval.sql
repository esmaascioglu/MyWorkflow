-- 004_eval: handoff ratings, test rule runs, card sizes per session (sprint 4).

ALTER TABLE handoffs ADD COLUMN rating TEXT CHECK (rating IN ('good', 'bad'));  -- set by the developer

CREATE TABLE test_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  rule_id TEXT NOT NULL,
  session_id TEXT,
  trigger TEXT NOT NULL CHECK (trigger IN ('check', 'pre-commit', 'review')),
  passed INTEGER NOT NULL,
  seconds REAL NOT NULL,
  output_tail TEXT,                    -- last 40 lines
  created_at TEXT NOT NULL
);
CREATE INDEX idx_test_runs_rule ON test_runs(rule_id, created_at);
CREATE INDEX idx_test_runs_session ON test_runs(session_id);

-- What was sent, for `es check --context` and `es report` (null on rows from before 004).
ALTER TABLE session_cards ADD COLUMN detail TEXT;      -- full | brief
ALTER TABLE session_cards ADD COLUMN tokens INTEGER;
ALTER TABLE session_cards ADD COLUMN sent_at TEXT;

-- The session budget sums hook_log.tokens_added per session on every pre-edit hook.
CREATE INDEX idx_hook_log_session ON hook_log(session_id, tokens_added);

-- The pre-edit gate checks on every call whether the branch has an index (seed_branch).
CREATE INDEX idx_files_branch ON files(branch);
