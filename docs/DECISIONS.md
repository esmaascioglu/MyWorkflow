# Decisions

Design choices not covered by the sprint documents, and places where an installed tool behaved
differently from what a sprint document says. One line each.

- 2026-12-06 · step 3 · `source_roots` lists `<scope>/src` before `<scope>`, because module ids come from the first matching root and the more specific root must win.
- 2026-12-06 · step 3 · The exclude line is `.es/` (as the sprint text names it).
- 2026-12-06 · step 3 · `ruff` excludes `docs/` (ruff format would otherwise rewrite code blocks inside the sprint Markdown) and `tests/fixtures/` (the fixture must stay byte-for-byte stable).
- 2026-12-06 · step 4 · Connections use autocommit (`isolation_level=None`); writes are grouped with `db.transaction()` (BEGIN IMMEDIATE). The built-in rules are inserted by `001_core.sql` itself; rule `r-001` is stored with spec `{"outside_repo": true}`.
- 2026-12-06 · step 5 · Calls and references in a class body (dataclass field annotations, class-level calls) use the class node as their source, not the module: the class is the innermost enclosing definition.
- 2026-12-06 · step 5 · `ParsedFile` also carries the scope `bindings` and the id `collisions`; `resolve_full()` returns edges plus the external and unresolved node ids, `resolve()` keeps the sprint signature. An optional `lookup_module` callback lets the incremental index resolve base classes and re-exports in files it did not re-parse.
- 2026-12-06 · step 5 · A name imported from an indexed module is followed through that module's own imports (package `__init__` re-exports), at most 5 hops. This is resolution by the import rules, not a guess.
- 2026-12-06 · step 5 · Parameters and local variables shadow module-level names, so `def run(helper): helper()` gives `unresolved:helper`, never the module function.
- 2026-12-06 · step 5 · A method call on a module-level constant (`REGION_FACTORS.get(...)`) gives an `unresolved:` call edge plus a `references` edge to the constant's module. Several names from one `from x import a, b` give one `imports` edge per statement.
- 2026-12-06 · step 5 · The assertion "nothing under apps/other is in the graph" is a property of the scope filter and is tested with the index (step 6).
