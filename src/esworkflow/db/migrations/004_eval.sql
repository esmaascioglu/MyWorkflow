-- 004_eval: handoff ratings and test rule runs (sprint 4).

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
