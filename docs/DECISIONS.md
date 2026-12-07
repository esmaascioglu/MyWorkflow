# Decisions

Design choices not covered by the sprint documents, and places where an installed tool behaved
differently from what a sprint document says. One line each.

- 2026-12-06 · step 3 · `source_roots` lists `<scope>/src` before `<scope>`, because module ids come from the first matching root and the more specific root must win.
- 2026-12-06 · step 3 · The exclude line is `.es/` (as the sprint text names it).
- 2026-12-06 · step 3 · `ruff` excludes `docs/` (ruff format would otherwise rewrite code blocks inside the sprint Markdown) and `tests/fixtures/` (the fixture must stay byte-for-byte stable).
- 2026-12-06 · step 4 · Connections use autocommit (`isolation_level=None`); writes are grouped with `db.transaction()` (BEGIN IMMEDIATE). The built-in rules are inserted by `001_core.sql` itself; rule `r-001` is stored with spec `{"outside_repo": true}`.
