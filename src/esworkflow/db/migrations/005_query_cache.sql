-- 005_query_cache: embeddings of search queries (sprint 4 step 8; added because the measured
-- locate p95 with vectors was above 500 ms and the query embedding was the larger part).

CREATE TABLE query_cache (
  query_hash TEXT NOT NULL,            -- sha1 of the normalized query (lowercase, single spaces)
  model_key TEXT NOT NULL,             -- config key + fingerprint of model and query prefix
  embedding BLOB NOT NULL,             -- float32, little endian
  used_at TEXT NOT NULL,
  PRIMARY KEY (query_hash, model_key)
);
CREATE INDEX idx_query_cache_used ON query_cache(used_at);
