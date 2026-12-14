-- 007_hook_language: the language of the file an edit hook handled (sprint 5 step 10), for hook
-- latency per language in `es report`. NULL for session hooks and for rows written before.

ALTER TABLE hook_log ADD COLUMN language TEXT;
