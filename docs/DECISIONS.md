# Decisions

Design choices not covered by the sprint documents, and places where an installed tool behaved
differently from what a sprint document says. One line each.

- 2026-12-06 · step 3 · `source_roots` lists `<scope>/src` before `<scope>`, because module ids come from the first matching root and the more specific root must win.
- 2026-12-06 · step 3 · The exclude line is `.es/` (as the sprint text names it).
- 2026-12-06 · step 3 · `ruff` excludes `docs/` (ruff format would otherwise rewrite code blocks inside the sprint Markdown) and `tests/fixtures/` (the fixture must stay byte-for-byte stable).
