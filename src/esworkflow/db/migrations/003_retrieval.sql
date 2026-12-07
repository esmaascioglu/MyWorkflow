-- 003_retrieval: embedding models and caches, enrichment cache, background jobs, vault sync.
-- Vector tables (vec_<slug>) are virtual tables created at run time, one per model.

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
