-- 006_languages: the language of each file and node (sprint 5 step 4).

ALTER TABLE files ADD COLUMN language TEXT NOT NULL DEFAULT 'python';
ALTER TABLE nodes ADD COLUMN language TEXT NOT NULL DEFAULT 'python';
ALTER TABLE nodes ADD COLUMN source_kind TEXT;   -- 'interface', 'arrow', 'enum', ...

-- `unresolved:` nodes are language-free: their id is their text, so any language may share one.
UPDATE nodes SET language = '' WHERE kind = 'unresolved';
