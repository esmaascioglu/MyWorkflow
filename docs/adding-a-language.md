# Adding a language

This guide is for contributors who add a language to the code graph. The TypeScript/JavaScript
adapter (sprint 5) is the worked example throughout; its code is in
`src/esworkflow/graph/lang/typescript/`. Read `docs/ARCHITECTURE.md` first for the place of the
graph in the tool, and `docs/DECISIONS.md` (entries "sprint 5") for why the adapter is built the
way it is.

The rules from `CLAUDE.md` bind every adapter:

- Source files are parsed as text, with the standard library (`ast`) or with tree-sitter from an
  optional extra. Configuration files (`tsconfig.json`, `go.mod`, ...) are read as data. Nothing of
  the indexed repository is imported or run: no compiler, type checker, package manager or
  language server.
- Never guess. A reference that is not proven to point at one node becomes `unresolved:<text>`.
  A wrong edge is worse than a missing one: the gates and the review trust the edges.
- The hook path stays small. `tree_sitter` and the grammar modules are imported only inside
  `esworkflow.graph.lang`, and only when a file of that language is parsed. A Python edit never
  imports them. A post-edit hook must stay under 200 ms at the 95th percentile.
- A hook failure never blocks the developer: parse errors and timeouts become data
  (`ParsedFile.error`), never exceptions.

## 1. The pieces

| Piece | TypeScript example | Imports |
|---|---|---|
| Adapter class(es), registered in the registry | `lang/typescript/__init__.py`: `TypeScriptLanguage`, `JavaScriptLanguage` | standard library only |
| Grammar loader entry | `lang/treesitter.py`: `GRAMMARS`, `load` | `tree_sitter`, inside functions |
| Query files and the upstream licenses | `lang/typescript/queries/` | data |
| Pass 1: definitions, bindings, raw references | `lang/typescript/extract.py`, `references.py` | `tree_sitter` through `treesitter` |
| Pass 2: the resolver of the language family | `lang/typescript/resolve.py` | standard library |
| Project configuration read as data (optional) | `lang/typescript/tsconfig.py` | standard library |
| The optional extra with pinned wheels | `pyproject.toml` `[project.optional-dependencies] typescript` | |
| Fixture and hand-written expected graph | `tests/fixtures/sample_repo/apps/shop-web/`, `tests/fixtures/expected/shop-web.graph` | |
| Tests | `tests/integration/test_typescript_graph.py`, `test_typescript_gates.py`, `test_interop.py` | |

Nothing outside `graph/lang/` checks for a file extension. Every other part of the tool asks
`language_for(path)` or `enabled_language_for(ctx, path)` and works with the result. Two things
are still TypeScript-specific outside `graph/lang/` and must be generalised before a second
language uses them: reading project configuration files (section 7) and the test helpers that
name the languages (sections 9 and 10).

## 2. The `Language` protocol

`esworkflow/graph/lang/__init__.py` defines the protocol and the registry:

```python
class Language(Protocol):
    name: str                      # 'typescript'
    family: str                    # 'typescript' (TypeScript and JavaScript share it)
    extensions: tuple[str, ...]    # ('.ts', '.tsx', '.mts', '.cts'), lowercase, with the dot
    install_hint: str | None       # the command that makes available() true

    def available(self) -> bool: ...
    def module_id(self, rel_path: str, source_roots, scopes) -> str: ...
    def parse(self, source, rel_path, module_id, limit_ms=None) -> ParsedFile: ...
    def resolver(self) -> Resolver: ...
    def is_test_file(self, path) -> bool: ...
    def is_test_node(self, node_id, kind, path) -> bool: ...
```

- **`name`** is what the developer writes in `[project] languages` of `.es/config.toml` and what
  the `language` columns of `files`, `nodes` and `hook_log` hold.
- **`family`**: languages of one family share one resolver and may import each other. Each
  resolver sees only the files and ids of its own family, so there are never edges between
  families (contract I3).
- **`available()`** must import nothing. The TypeScript adapter asks
  `treesitter.available(grammar)`, which uses `importlib.util.find_spec`. When it is false, the
  index skips and counts the files, `es init` and `es status` print `install_hint`, and every
  command keeps working (contract I2).
- **`parse()`** imports the extractor inside the method. Importing the adapter module must cost
  nothing: the hooks import the registry on every call. It never raises for bad source: it
  returns a `ParsedFile` with `error` set (`SyntaxError: line N`, `ParseTimeout: ...`). The
  `limit_ms` argument is the hook's short limit (`HOOK_PARSE_LIMIT_MS`, 150 ms) or the index's
  (`INDEX_PARSE_LIMIT_MS`, 2,000 ms).
- **`resolver()`** returns the family's `resolve_full` function, also imported inside the method.
- **`is_test_file()` / `is_test_node()`** decide which modules and functions count as tests for
  impact, review packets and the test target of a changed node. TypeScript: files under
  `__tests__/` and files named `*.test.*` or `*.spec.*`; in such a file the module and every
  function or method is a test node.

Register the adapter in `_register_builtin()` at the end of `lang/__init__.py`. A new language is
not enabled by default. `es init` with a new config (or one without `[project] languages`) enables
every language it finds files of whose parser is installed (`brain.detect_languages`). With an
existing config it adds a language only when the last walk skipped that language's files because
the parser was missing and the parser is installed now ("languages: added javascript (their parser
is installed now)"); a developer who installs the extra before the first walk adds the name by
hand.

## 3. Choosing and pinning the grammar

Requirements for a tree-sitter grammar package:

- **Wheels for every supported platform**: macOS arm64, macOS x86_64 and Linux x86_64, for
  Python 3.11 to the newest version in the CI matrix. CI installs wheels only
  (`UV_NO_BUILD_PACKAGE` in `.github/workflows/ci.yml`); add the new package to that list.
- **An ABI that the pinned core loads.** The core is `tree-sitter==0.27.0` (0.26.0 has a known
  crash). `tree-sitter-typescript==0.23.2` is ABI 14 and `tree-sitter-javascript==0.25.0` is
  ABI 15; both load with 0.27.0. Check by loading the grammar and parsing a file on each platform.
- **No downloads at runtime.** Packs that fetch parsers on first use
  (`tree-sitter-language-pack` 1.0 and later) are not allowed: hooks never use the network.
- **A permissive license** (MIT, Apache-2.0, BSD).

Pin exact versions in a new extra named after the language family, for example:

```toml
[project.optional-dependencies]
go = ["tree-sitter==0.27.0", "tree-sitter-go==X.Y.Z"]
```

Then add the grammar to `treesitter.GRAMMARS` (grammar name to module and function) and an
`elif` for its module in `treesitter.load`: `load` chooses the module with an `if`/`else`, and
every module other than `tree_sitter_typescript` currently falls into the branch that imports
`tree_sitter_javascript`. Update the module docstring, which names the extra. The import stays
inside the function, out of every other module. The `install_hint` of the adapter names the
extra: `uv tool install --force 'esworkflow[go]'`.

In `.github/workflows/ci.yml`: add the extra to the matrix (`extra:`), give it a branch in the
"Install" step (which knows only `typescript`; any other value falls through to plain
`uv sync`), add its packages to `UV_NO_BUILD_PACKAGE` and to the module list of the check "the
default install has no tree-sitter". Each extra adds a column to the matrix: with a second extra
the full run has 3 platforms × 2 Pythons × 3 installs = 18 jobs. A push to a branch runs only the
Linux jobs; start the full matrix by hand (`gh workflow run CI --ref <branch>`).

One adapter may use several grammars. TypeScript uses `typescript` for `.ts`, `.mts`, `.cts` and
`tsx` for `.tsx` (`grammar_for(rel_path)`); `available()` is true only when all of them load.

## 4. Query files and their licenses

Queries live in `lang/<family>/queries/*.scm` and are compiled once per grammar and process
(`treesitter.query(grammar, folder, name)`). Start from the upstream `tags.scm` of the grammar
and adapt it. Copy the upstream license next to the queries
(`LICENSE-tree-sitter-javascript`, `LICENSE-tree-sitter-typescript`) and say in the header of
each `.scm` file what it was adapted from.

TypeScript keeps two files:

- `definitions.scm` captures candidates with labels `@definition.function`, `@definition.class`,
  `@definition.method`, `@definition.variable`, `@definition.default`, ... and `@name`, `@value`.
- `references.scm` captures scopes, imports, exports, calls, `new`, parameters, declarators,
  heritage clauses and JSX elements.

Rules that helped:

- **The query finds candidates; Python code applies the rules a query cannot express.** For
  TypeScript that is depth (a `const` arrow is a node only at module level or directly in a
  function body), the wrappers around an arrow (`as`, `satisfies`, `!`, parentheses, type
  assertions), `declare` statements, and containment from node ranges. Queries that try to encode
  these get long and fragile.
- **Grammar-specific blocks.** One file serves several grammars; a block between
  `; only: javascript` and `; end only` is used for those grammars only (the JavaScript grammar
  has `field_definition` where TypeScript has `public_field_definition`, and only JavaScript and
  TSX have JSX nodes).
- **One compiled query per grammar.** Compiling costs about 6 to 20 ms. The extractor asks for
  `"definitions+references"`, which `treesitter.query` compiles as one query; the two files use
  distinct capture names, and the extractor ignores matches without a `definition.*` label.
- **Distinct capture names** across files that are compiled together.

## 5. Module ids and collisions

`module_id(rel_path, source_roots, scopes)` gives the id of the file's module node. Every node id
of the file starts with it, and an ancestor's id is a dotted prefix of its children's ids
(contract I8). TypeScript (`ts_module_id`):

1. The path relative to the first matching source root, else the scope folder that holds it, else
   the repository root.
2. Only the language extension is removed. A dot left inside a path segment becomes `_`:
   `tests/basic.test.tsx` becomes `tests.basic_test`.
3. `index` stays a segment: `src/cart/index.ts` is `src.cart.index`, not `src.cart`.

Ids of different files must never collide. `assign_module_ids` settles that for all languages at
once: Python ids never change; a non-Python id that equals or overlaps (is a dotted prefix of, or
has as a prefix) an id given earlier gets `~<extension>` on its last segment (`report~ts`,
`src.money~js`), then `~<extension>2`, `3`, ... Earlier means Python first, then
`COLLISION_ORDER` (`.ts .tsx .mts .cts .js .jsx .mjs .cjs`), then path order. Node names never
contain `~`, so a suffixed id equals no child id. Add the new extensions to `COLLISION_ORDER`.

The overlap rule fires more often than one expects. In zustand, `src/middleware.ts`
(`src.middleware`) and the folder `src/middleware/` overlap, so `src/middleware/devtools.ts`
becomes `src.middleware.devtools~ts`. That is correct and stable; do not try to avoid it.

## 6. Pass 1: one file, no other file

`parse()` returns a `ParsedFile` (`graph/model.py`): the file's `nodes`, its `raw_refs`, its
`bindings`, an `error` and the number of id `collisions` inside the file. Pass 1 never looks at
another file. That is what makes it cacheable: the index keeps the pass 1 result of every
non-Python file in `pass1_cache` (key `<PASS1_FORMAT>:<file hash>` together with the module id)
and resolves dependents again without parsing them. The cache leaves out node `text` and `doc`,
so a resolver must never read them. Bump `pass1_cache.PASS1_FORMAT` when the stored shape
changes.

**Nodes.** Kinds are the shared ones: `module`, `class`, `function`, `method`. The language
construct goes into `source_kind`; cards show it (`class (interface), typescript`) through
`cards.card.kind_label`. TypeScript maps `interface` and `enum` to `class` with
`source_kind = 'interface' | 'enum'`, and `const f = () => {}` to `function` with
`source_kind = 'arrow'`. Write a table of what is a node and what is not before writing code;
sprint 5 section 6 is the TypeScript one. Examples of "not a node": overload signatures (the
declaration with a body is the node), `declare` statements, type aliases, object-literal methods,
and definitions inside an anonymous function (a test callback has no name, so they would collide).

Node text starts at the first decorator or the `export` keyword. `doc` is the first non-empty
line, without `*` and `@tag` lines, of a `/** ... */` comment that ends on the line directly above
the declaration. Line numbers are 1-based and count `\n` only, like
tree-sitter rows (`extract.split_lines`).

**Errors.** When the tree has an error node, set `error = "SyntaxError: line N"`; the index then
keeps the previous versions of the file's nodes. Grammars reject some valid code. Keep such
errors from costing a whole file when they cannot touch nodes or edges: the TypeScript
extractor ignores errors that lie entirely inside a type-only construct
(`extract.errors_only_in_types`), because no definition or reference is read from types.

**Bindings** say what a name stands for, per scope (`bindings[scope_id][name]`). Scope ids are
the module id, the id of each function or class node, `<owner>#<n>` for the n-th anonymous
function inside a node, and `<module>#exports` for what the module exports. TypeScript uses:

| Kind | Value | Meaning |
|---|---|---|
| `id` | a node id | a definition of this file (Python also uses it for imports) |
| `imp` | `specifier\0name` | an import, resolved in pass 2 (`name` is `*` for a namespace, `default` for a default import) |
| `const` | the module id | a module-level value that is no definition |
| `alias` | a name | `const a = b`: what the module's own binding `b` stands for |
| `local` | | a parameter or local: calls through it stay unresolved |
| `inst` | a dotted chain | a local assigned once from `new C()` or a call: methods of `C` |
| `ref` | a name | exports scope only: `export { a as b }`, the module's own binding `a` |
| `star` | a specifier | exports scope only, under the keys `*<n>`: `export * from '...'` |

The exports scope also holds `id`, `imp` and `const` bindings (`export function`,
`export { a } from`, `export const x = 1`).

**Raw references** (`RawRef`) record what pass 2 must resolve. Each has a `kind` (`import`,
`call`, `inherits`, `reference`; Python also `decorator`), a `form`, the name parts, the source
node, the chain of scopes for name lookup and the line. Calls use the forms Python uses: `chain`
(`a.b.c()`, parts `('a', 'b', 'c')`), `self` (`this.m()`), `super` and `opaque` (anything else that
is called). TypeScript imports use the form `spec` (parts: the specifier string), which the shared
base class does not know: `_TsResolver._resolve_ref` handles `import` refs itself and hands every
other ref to the base. A new language with its own import form does the same. Type positions give
no references.

## 7. Pass 2: the family's resolver

`resolve_full(parsed, known_ids, *, lookup_module, module_paths, aliases, **_options)` turns the
raw references of the files in `parsed` into edges. Accept and ignore unknown keyword options:
the index passes the same options to every family. Most of the machinery is shared:
`_TsResolver` subclasses the Python `_Resolver` (`lang/python/resolve.py`) and overrides what
differs: module lookup by path, import specifiers, exports and re-exports, the global names.

- It returns `Resolution(edges, external, unresolved)` (`lang/python/resolve.py`): the edges with
  their per-file keys, and the external and unresolved ids it created.
- `known_ids` maps every node id of the family to its kind. For families in
  `index.LOOKUP_ONLY_FAMILIES` it is, on every index run, a lazy view with `get` and `in` that
  reads kinds from the database one id at a time; other families get the whole map, so a hook on
  a large repository reads every node kind of the branch. A resolver in that list must never iterate
  or copy `known_ids`: the shared `_Resolver.__init__` does, so `_TsResolver.__init__` passes it an
  empty map and wraps the view instead (`typescript/resolve.py`, the `hasattr(known, "get")`
  branch). `lookup_module(module_id)` returns another file's `ParsedFile` (from `pass1_cache` or
  by parsing) for re-exports and base classes.
- Every result is one of: an internal node id, an external id (`npm:react.useState`,
  `node:fs`, `js:console.log`; Python uses `builtins.len`), or `unresolved:<text>`. Choose a
  prefix for the language's packages and globals and keep it stable.
- Follow chains (re-exports, aliases) for a bounded number of hops (`MAX_HOPS = 5`). An ambiguous
  answer (two `export *` sources provide the name) is unresolved.
- What other files may read of a file must be in its interface hash (`index.interface_hash`:
  node ids and kinds, the bindings of the module scope and of `<module>#exports`, the `inherits`
  references). When an edit leaves it unchanged, no other file is resolved again; when your
  resolver reads anything else of another file, add it to the hash, or dependents keep stale
  edges.

**Project configuration.** A resolver may read the project's configuration as data. TypeScript
reads `compilerOptions.baseUrl`, `compilerOptions.paths`, `files`, `include` and `exclude` from
the governing `tsconfig.json` or `jsconfig.json` (JSONC, `tsconfig.py`): the nearest config up to
the scope root whose file lists take the file in. The index records the configs it read in the
meta key `ts_configs:<branch>` and resolves the family again when one changes. Report what you do
not follow (`extends` is reported once per config) instead of guessing.

The wiring for configuration files is TypeScript-specific today and lives in `graph/index.py`
and `config.py`; a second language that reads project configuration must generalise it first:
`index.scan` collects the files named in `typescript/tsconfig.CONFIG_NAMES`; `_Run.configs()` and
the `aliases=` option build the TypeScript lookup; `_check_configs` and the meta key
`CONFIGS_KEY = "ts_configs:"` are tied to the TypeScript family; `Config.path_aliases` reads the
`[typescript]` section, which is listed in the template `config.OPTIONAL_SECTIONS` and in the section names that `config.save_file` keeps.

## 8. Support levels

Each language is documented with a level. A level is what the adapter delivers, not a switch.

| Level | What works | TypeScript/JavaScript |
|---|---|---|
| 0 Path rules | The files are known by extension: path rules, flags on files, impact of a file | without the extra |
| 1 Structure | Nodes, containment, test detection, cards, vault, search; no call edges | (fallback while call edges are wrong) |
| 2 Calls through relative imports | Calls, `new`, inheritance, imports and re-exports between files of the repository; packages become externals | yes |
| 3 Project-aware | The project's own module resolution read from its configuration | `tsconfig.json` `paths` and file lists; not `extends`, project references, workspaces or package `exports` |

The acceptance target for a level 2 language is at most 2 wrong edges in a hand check of 50
randomly sampled internal call edges. If a language misses it, ship it at level 1 (the resolver
emits no `calls` edges for it) until it is fixed, and record it in `docs/DECISIONS.md`.

## 9. The fixture and the hand-written expected graph

Add a small project to `tests/fixtures/sample_repo/apps/<name>/` that exercises every row of
your node and reference tables, and the traps: overloads, re-exports, an alias, a collision with a
Python module, a test file, a file outside the project configuration's file lists, a parse error
the grammar makes on valid code. TypeScript uses `apps/shop-web/` (about 20 files) and
`apps/polyglot/` (`report.py` and `report.ts` share a module id; `web_link.py` imports the
TypeScript module from Python, which stays unlinked).

Write `tests/fixtures/expected/<name>.graph` **by hand, from reading the fixture, before running
the code**. It is the format of `graph/export.snapshot_text`: one sorted line per internal node
(`node <id> <kind> <path>:<start>-<end> [<source_kind>]`) and per edge
(`edge <type> <source> -> <target>`). A test compares the index of the fixture with it
(`test_graph_equals_the_hand_written_file`) and prints the missing and the extra lines. When the
two disagree, read the source again and decide which one is wrong; never copy the actual output
into the file.

Every problem found later on a real project gets a fixture case that reproduces it (CLAUDE.md,
test project rule 10). The cases from the zustand run are in `src/hooks.ts`,
`tests/cart.test.ts` and `examples/demo.js` of `apps/shop-web`.

Add a brain fixture to `tests/conftest.py`, like `shop_web_brain`. It must skip when the new
language's parser is missing: `shop_web_brain` uses `pytest.importorskip("tree_sitter")`, which is
not enough for a second extra (a CI job with the `typescript` extra has `tree_sitter` but not the
new grammar). Skip on the grammar module or on `language.available()`. Add the new name to the
languages that `polyglot_brain` enables (it lists `python`, `typescript` and `javascript`).

## 10. The interoperability suite

The interoperability contracts (sprint 5 section 3) are the checks every language must keep.
Extend them for the new language; a step is done only when they pass on every CI job (today 3
platforms × Python 3.11 and 3.13 × with and without the extra = 12 jobs; more with another
extra, see section 3).

| # | Contract | Where it is checked | What to add |
|---|---|---|---|
| I1 | Python is unchanged: golden snapshot `expected/shop.graph`, a Python edit imports no `tree_sitter` | `tests/integration/test_interop.py` | nothing, as long as it passes |
| I1 | Python hook p95 within 5 ms of the recorded baseline (`docs/DECISIONS.md`, sprint 5 step 2) | `scripts/bench_hook.py`, by hand (no test) | a measurement in `docs/DECISIONS.md` |
| I2 | Without the extra, files are skipped and counted, every command works, `es status` shows the install hint, configuration files are never read | `test_interop.py` | the new extension in the skip tests |
| I3 | Mixed repositories: no id collisions, no edges between families | `test_interop.py` | files of the new language in `apps/polyglot` |
| I4 | Old brains migrate without a re-index | `test_interop.py` | a migration only adds columns or tables |
| I5 | Both clients (Claude Code `Edit`, `Write`, `MultiEdit`; Codex `apply_patch`) get the same gate decisions | `tests/integration/test_typescript_gates.py` | recorded payloads for a file of the language (`tests/fixtures/payloads/*-ts.json`) and the same tests |
| I6 | Every surface (CLI, hooks, MCP tools, cards, vault, search, export, report) shows the language | `tests/integration/test_surfaces.py` (`TS_EVALS`) | queries and nodes of the new fixture |
| I7 | Every platform, wheels only | the CI matrix | section 3 |
| I8 | One set of conventions: repository-relative POSIX paths, UTC timestamps, `tokens()`, dotted ids, fail open | the existing tests | run them on the new fixture |

## 11. Speed

Measure before the acceptance run:

```sh
uv run python scripts/bench_hook.py --event post-edit --file apps/shop-web/src/cart/cart.ts \
  --old-string "    this.items.push(cents);"
uv run python scripts/make_synthetic_repo.py /tmp/synth --language typescript
```

The first takes a fixture file and builds that scope's brain; the second makes a 2,000-module
repository for `es init` and hook timings at scale. `make_synthetic_repo.py --language` knows
`python` and `typescript`; add a generator for the new language. What it cost TypeScript to get under 200 ms
(`docs/DECISIONS.md`, sprint 5 step 11): the import of tree-sitter and the grammar (about 30 ms)
and the query compile (about 20 ms) are paid once per hook process, so the rest must be close to
free. Pass 1 of dependents comes from `pass1_cache`, dependents are resolved again only when the
edited file's interface hash changes, and the resolver reads ids one at a time instead of loading
the branch.

## 12. Checklist

- [ ] Adapter class, standard library only, registered; `available()` imports nothing.
- [ ] Grammar wheels checked on every platform; exact pins in a new extra; `GRAMMARS` entry and
      an `elif` in `load`; CI matrix, install step, `UV_NO_BUILD_PACKAGE` and the
      default-install check updated.
- [ ] Query files with the upstream license and a header.
- [ ] Node and reference tables written down (in the plan or `docs/DECISIONS.md`).
- [ ] Module ids, `COLLISION_ORDER`, default exclude patterns for generated files (TypeScript:
      `**/*.d.ts` in `config.DEFAULT_EXCLUDE`, and in `config.ADDED_EXCLUDE` so that existing
      configs get it on the next `es init`).
- [ ] Pass 1 returns errors as data, with the hook time limit.
- [ ] Resolver: never guess, bounded hops, accepts `**_options`; `LOOKUP_ONLY_FAMILIES` if it
      only looks ids up; `interface_hash` covers what it reads of other files.
- [ ] Fixture, hand-written expected graph, brain fixture that skips on the new grammar;
      `polyglot_brain` enables the new language.
- [ ] Project configuration (if any): the TypeScript-only wiring in `index.py` and `config.py`
      generalised (section 7).
- [ ] Interoperability checks extended; every job of the full CI matrix green (started by
      hand).
- [ ] Hook p95 under 200 ms on the fixture and the synthetic repository.
- [ ] An acceptance run on a public project at a pinned commit, recorded in `docs/test-runs/`,
      with the 50-edge hand check.
- [ ] README support matrix and `CHANGELOG.md`.
