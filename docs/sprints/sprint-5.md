# Sprint 5: Language adapters and TypeScript/JavaScript

The first language beyond Python. Background and the options that were considered: the team
document "EsWorkflow beyond Python: options and sprint 5 plan" (2026-12-13).

Written for a coding agent (Claude Code) that builds the project on its own. The working rules of
`docs/sprints/sprint-1.md` section 0 apply unchanged: steps in order, one commit per step
(`sprint5/stepNN: <title>`), tests with every step, external tools win over this document, record
choices in `docs/DECISIONS.md`. Read `CLAUDE.md` first. Facts about tree-sitter and the acceptance
project were checked on 2026-12-13.

## 1. What this sprint delivers

- A language registry. Every part of the tool asks it which language a file belongs to, instead
  of checking for `.py`.
- Python behind the registry, still parsed with the standard library `ast` module and resolved by
  today's resolver. Its graph does not change by a single node or edge.
- A TypeScript/JavaScript adapter: tree-sitter parses the file, query files find definitions and
  references, and a small resolver links only what it can prove. Everything else becomes
  `unresolved:`, as for Python.
- The grammars as an optional install, `esworkflow[typescript]`. Tree-sitter is imported only when
  a TypeScript or JavaScript file is parsed, so Python users pay nothing: no new dependency, no
  import, no extra milliseconds.
- An interoperability contract (section 3), checked by tests at every step.
- Acceptance runs on a public TypeScript project, zustand at a pinned commit (section 8), and a
  regression run on the Python test project.
- A guide for adding the next language.

The default install gets no new runtime dependency. The optional extra adds three packages.

## 2. Rule changes

Step 1 applies these changes to `CLAUDE.md`. They replace the old wording. Every other rule stays.

**Product**, third bullet, new wording:

> Python 3.11 or newer. It indexes Python and, with the optional `typescript` extra, TypeScript
> and JavaScript. Further languages are added as language adapters (`docs/adding-a-language.md`).

**Safety**, first bullet, new wording:

> Never import or execute code from the repository that is being indexed. Parse source files as
> text only: Python with the standard library `ast` module, other languages with tree-sitter from
> an optional extra. Configuration files such as `tsconfig.json` are read as data. Never run a
> compiler, type checker, package manager or language server of the indexed repository.

**Speed**, new last sentence:

> `tree_sitter` and the grammar modules may be imported on the hook path only when the edited file
> belongs to a non-Python language, and only from inside `esworkflow.graph.lang`. A Python edit
> never imports them.

**Test project rules**, new rule 11:

> 11. Sprint 5 adds a second test project for TypeScript. Its path comes from
>     `ES_TEST_PROJECT_TS`. It is a clone of a public project at a pinned commit (sprint 5,
>     section 8). Rules 1 to 10 apply to it, except rule 6: it has no virtual environment, and its
>     dependencies are never installed, so `node_modules` does not exist there.

## 3. Interoperability contract

Each item has a test. The tests live in `tests/integration/test_interop.py`, which step 2 creates
and every later step extends. A step is done only when this file passes in full, on every CI job.

| # | Contract | Checked by |
|---|---|---|
| I1 | **Python is unchanged.** The Python graph equals the golden snapshot. A Python edit never imports `tree_sitter`. The Python hook p95 is within 5 ms of sprint 4 | Golden snapshot test; hook import test; `scripts/bench_hook.py` |
| I2 | **It works without the extra.** TypeScript files are skipped and counted, every command works, `es status` shows one health problem with the install command. Nothing raises | Tests run in the CI job without the extra |
| I3 | **Mixed repositories work.** One brain holds Python and TypeScript nodes. Ids never collide. There are no edges between languages. Each resolver sees only the ids of its own language family | Polyglot fixture (step 4) |
| I4 | **Old brains keep working.** A sprint 4 brain opens, migrates to schema 006 without a re-index, and gives the same answers. A config without `languages` behaves as `["python"]` | Migration test with a stored sprint 4 brain |
| I5 | **Both clients behave the same.** Claude Code `Edit`, `Write` and `MultiEdit`, and Codex `apply_patch`, on `.ts` and `.js` files reach the same gates and get the same decisions | Hook tests with recorded payloads for both clients |
| I6 | **Every surface knows the language.** CLI, hooks, MCP tools, cards, vault, search, export and report handle TypeScript nodes. Output formats only gain fields; no field is renamed or removed | Surface tests (step 10) |
| I7 | **Every platform works.** macOS arm64, macOS x86_64 and Linux, Python 3.11 and 3.13, with and without the extra, installed from wheels only | CI matrix (step 1) |
| I8 | **One set of conventions.** Repository-relative POSIX paths, UTC timestamps, `tokens()`, dotted ids where an ancestor's id is a dotted prefix of its children's ids, fail open | Existing tests, extended to TypeScript |

## 4. Technology choices

| Area | Choice | Reason |
|---|---|---|
| Parser for TypeScript and JavaScript | `tree-sitter==0.27.0` (py-tree-sitter, MIT) | Wheels for macOS x86_64 and arm64 and Linux, Python 3.11 to 3.15. Avoid 0.26.0: it has a known segfault (#505) |
| Grammars | `tree-sitter-typescript==0.23.2` (ABI 14), `tree-sitter-javascript==0.25.0` (ABI 15), both MIT | Official per-grammar wheels. No network at runtime. Both load with core 0.27.0 (checked) |
| Not chosen | `tree-sitter-language-pack` | Since 1.0 it downloads parsers on first use, and 2.x has no macOS x86_64 wheel |
| Not chosen | Language servers, SCIP indexers | External programs, network downloads, seconds of start-up |
| Query files | Our own, in `graph/lang/typescript/queries/`, adapted from the upstream `tags.scm` with the upstream license next to them | The upstream TypeScript tags query covers only TypeScript-specific forms and relies on the JavaScript one |
| Parse time limit | Pass the source through the read-callback form of `Parser.parse` with a `progress_callback` | `progress_callback` is ignored when the source is passed as bytes (checked with 0.27.0). A stopped parse raises `ValueError("Parsing failed")` |
| `tsconfig.json` | Read with `json` after removing comments and trailing commas | `tsconfig.json` allows both. Never run `tsc` |

Measured on the development Mac (x86_64, warm cache): `import tree_sitter` 9 to 10 ms, each
grammar about 1 ms, parse of a 1,565-line file 13 ms, a tags query 4 ms. The first run after
install takes about 1 s while macOS checks the new libraries.

## 5. Repository layout changes

```text
src/esworkflow/graph/
  lang/
    __init__.py          # Language protocol, registry, language_for(path); standard library only
    python/
      __init__.py        # PythonLanguage
      builder.py         # moved from graph/builder.py, unchanged
      resolve.py         # moved from graph/resolve.py, unchanged
    treesitter.py        # lazy loader, parse with time limit, query runner; the only tree_sitter import
    typescript/
      __init__.py        # TypeScriptLanguage, JavaScriptLanguage (standard library only)
      extract.py         # pass 1: definitions, containment, bindings, raw references
      resolve.py         # pass 2: module paths, imports, re-exports, this/super
      tsconfig.py        # path aliases from one tsconfig.json or jsconfig.json
      queries/
        definitions.scm
        references.scm
        LICENSE-tree-sitter-javascript
        LICENSE-tree-sitter-typescript
  builder.py, resolve.py # thin re-exports for one sprint, then removed (step 13)
tests/fixtures/
  sample_repo/apps/shop-web/   # TypeScript/JavaScript fixture (step 6)
  sample_repo/apps/polyglot/   # id collision between languages (step 4)
  expected/shop.graph          # golden snapshot of the Python graph (step 2)
  expected/shop-web.graph      # hand-written expected TypeScript graph (step 6)
  brains/sprint4.db            # a stored sprint 4 brain for the migration test (step 4)
docs/adding-a-language.md      # step 13
```

`esworkflow.graph.lang`, `lang/python` and `lang/typescript/__init__.py` import only the standard
library. Only `lang/treesitter.py` imports `tree_sitter`, and only inside its functions. The
extractor and resolver modules of a tree-sitter language are imported by the adapter only when it
parses.

## 6. The TypeScript/JavaScript model

Steps 6 to 8 build what this section describes. Where the code needs a choice it does not cover,
pick the option that keeps "never guess" and record it in `docs/DECISIONS.md`.

**Files and grammars**

| Language name | Extensions | Grammar |
|---|---|---|
| `typescript` | `.ts`, `.mts`, `.cts` | `tree_sitter_typescript.language_typescript()` |
| `typescript` | `.tsx` | `tree_sitter_typescript.language_tsx()` |
| `javascript` | `.js`, `.jsx`, `.mjs`, `.cjs` | `tree_sitter_javascript.language()` (it parses JSX) |

`typescript` and `javascript` form one language family. They share one resolver, so a
TypeScript file can import a JavaScript file and the other way round. `*.d.ts` files are left out
by a new default exclude pattern `**/*.d.ts`.

**Module ids.** These use the same function as Python (`module_id_for`, source roots first, then
the scope), with three additions:

1. Only the language extension is removed. A dot left inside a path segment becomes `_`. For
   example, `tests/basic.test.tsx` becomes `tests.basic_test`.
2. `index` stays a segment. `src/cart/index.ts` becomes `src.cart.index`; it does not become
   `src.cart`.
3. Collisions. Python ids never change. A non-Python module whose id is already taken gets
   `~<extension>`, for example `report~ts` or `src.money~js`. The id is taken when a Python
   module has it, or another non-Python file has it and comes first in this order: `.ts .tsx .mts
   .cts .js .jsx .mjs .cjs`, then path order. Children inherit the suffix
   (`report~ts.buildReport`), so the dotted-prefix rule (I8) still holds.

**Nodes**

| Source | Node id | Kind | `source_kind` |
|---|---|---|---|
| The file | module id | `module` | none |
| `function f() {}`, at any depth | `<parent>.f` | `function` (`method` inside a class) | `function` |
| `const f = () => {}` or `const f = function () {}`, at module level or directly in a function body. Seen through parentheses, `as`, `satisfies`, `!` and type assertions | `<parent>.f` | `function` | `arrow` |
| `class C {}`, `abstract class C {}`, `class C` as an expression bound to a `const` | `<parent>.C` | `class` | `class` |
| Method, getter, setter, constructor, an arrow function in a class property, `#private` method | `<class>.m`, `<class>.constructor`, `<class>.#m` | `method` | `method` |
| `interface I {}` | `<module>.I` | `class` | `interface` |
| `enum E {}` | `<module>.E` | `class` | `enum` |
| `export default function () {}` or `export default () => {}` without a name | `<module>.default` | `function` | as above |

Not nodes: overload signatures and other declarations without a body (only the declaration with
a body is a node), `declare` statements, type aliases (they are module-level bindings, like a
Python type alias), object-literal methods (part of the enclosing node), and `namespace` blocks
(their content belongs to the enclosing module). A getter and a setter with the same name collide
like a Python property does: the later one wins and the collision is counted.

Node text starts at the first decorator or the `export` keyword. `doc` is the first non-empty line
of a `/** ... */` comment directly above the declaration, without its `*` and `@tag` lines. When
the tree has an error node, `ParsedFile.error` is set to `SyntaxError: line N`. The index then
keeps the previous versions of the file's nodes, as it does for a Python syntax error.

**References** (pass 1 records them as `RawRef`, in the same forms as Python)

| Source | RawRef |
|---|---|
| `import x from`, `import { a as b } from`, `import * as ns from`, `export ... from`, `require('lit')` with a string literal, `import('lit')` | `import`, with the specifier |
| `f()`, `a.b.c()`, `new C()` | `call`, form `chain` |
| `this.m()` inside a class | `call`, form `self` (parts `('this', 'm')`, `cls_id` set) |
| `super.m()`, `super()` | `call`, form `super` |
| `<Comp />`, `<Ns.Comp />` (capitalized names only; `<div>` is ignored) | `call`, form `chain` |
| `class C extends B` | `inherits` |
| `implements I` | `reference` |
| Anything else that is called, for example `(a || b)()` | `call`, form `opaque` |

Type positions (annotations, generics, `import type`, `export type`) give no edges in this
sprint. Calls inside an anonymous callback belong to the enclosing node. In a test file, that is
usually the module.

**Bindings**

- Module scope: imports and top-level declarations are `id` bindings. Other top-level
  `const`, `let` and `var` are `const` bindings.
- Function scope: parameters and locals are `local`. A local function or a `const` arrow is an
  `id` binding of the nested node. A local assigned once from `new C()` or from a call is an
  `inst` binding, as in Python.
- Block scopes count as the enclosing function scope.

**Resolution (pass 2)**

1. A relative specifier (`./`, `../`) is resolved against the importing file's folder, in this
   order:
   - the exact path, when it has a known extension (`./vanilla.ts`);
   - for `.js`, `.jsx`, `.mjs` and `.cjs`, the same path with `.ts`, `.tsx`, `.mts` and `.cts`
     (the TypeScript ESM convention);
   - the path plus each extension in the table order;
   - `<path>/index` plus each extension.

   The file must be in the index. Otherwise the import is `unresolved:`.
2. A specifier that matches a path alias of the governing `tsconfig.json` or `jsconfig.json` is
   resolved by rule 1 on the alias target (step 8).
3. Any other bare specifier is external: `npm:<specifier>` (`npm:react`,
   `npm:@testing-library/react`). `node:fs` stays `node:fs`. A member used through an external
   import is appended with a dot: `npm:react.useState`.
4. Named and default imports follow the module's exports. This covers `export function`,
   `export const`, `export default`, `export { a as b }` and re-exports
   (`export { a } from`, `export * from`), followed for at most 5 hops. A name that two
   `export *` sources both provide is ambiguous, so it is `unresolved:`.
5. `this.m()` resolves to the method of the class, then up the `extends` chain while every base
   resolves to an internal class. `super.m()` starts at the base class.
6. Calls through an `inst` binding resolve to the method of the class it was created from, when
   that class resolves.
7. Global names (`console`, `Math`, `JSON`, `Object`, `Array`, `Promise`, `Map`, `Set`,
   `Symbol`, `Reflect`, `Date`, `Error`, `Number`, `String`, `Boolean`, `setTimeout`,
   `clearTimeout`, `queueMicrotask`, `structuredClone`, `globalThis`, `window`, `document`,
   `process`) become `js:<name>` externals, as Python builtins become `builtins.<name>`.
8. CommonJS: `const x = require('lit')` binds like a namespace import, and
   `const { a } = require('lit')` like a named import. `module.exports` and `exports.a` are not
   exports in this sprint, so imports of them stay `unresolved:`.

**Out of scope for this sprint:** `tsconfig.json` `extends`, project references, package
`exports` and workspaces, Flow, Vue and Svelte single-file components, `eval` and computed
`require`, type-level edges, and edges between Python and TypeScript.

## 7. Steps

### Step 1. Rules, decision record and CI

1. Apply section 2 to `CLAUDE.md`. Add one entry to `docs/DECISIONS.md`: tree-sitter for
   non-Python languages, Python stays on `ast`, the grammars ship as an optional extra first.
2. `pyproject.toml`:

   ```toml
   [project.optional-dependencies]
   typescript = [
       "tree-sitter==0.27.0",
       "tree-sitter-typescript==0.23.2",
       "tree-sitter-javascript==0.25.0",
   ]
   ```

3. CI matrix: OS `ubuntu-latest`, `macos-latest` (arm64) and one Intel macOS runner (use the
   label GitHub offers today, for example `macos-15-intel`; the tool wins), Python 3.11 and
   3.13, and `extra: [none, typescript]`. The `typescript` jobs run `uv sync --extra typescript`.
   Tests that need tree-sitter call `pytest.importorskip("tree_sitter")`.
4. A CI step in every job: `uv run python -c "import esworkflow.graph"` must not load
   `tree_sitter` (check `sys.modules`).

**Done when**

- CI is green on all 12 jobs. The `none` jobs have no tree-sitter package installed.
- `uv sync` without the extra installs no new package (compare `uv.lock` groups).
- Interoperability: I7.

### Step 2. Golden snapshot and the interoperability suite

1. `graph/export.py` gains `snapshot_text(ctx) -> str`. It returns one line per node
   (`node <id> <kind> <path>:<start>-<end>`) and per edge (`edge <type> <source> -> <target>`),
   sorted. The line format is fixed, so later steps can add fields only at the end.
2. Write `tests/fixtures/expected/shop.graph` from today's code. It is the frozen Python graph.
3. `tests/integration/test_interop.py` with I1: the golden snapshot test, plus the existing hook
   import test with `tree_sitter` added to `FORBIDDEN`.
4. Record the current hook p95 of `scripts/bench_hook.py` on the fixture in `docs/DECISIONS.md`.
   It is the baseline for I1.

**Done when**

- The snapshot test passes on unchanged code and fails when one edge of the fixture is removed
  (check once, by hand).
- Interoperability: I1.

### Step 3. Language registry, Python behind it

1. `graph/lang/__init__.py` defines a `Language` protocol:
   - `name`
   - `family`
   - `extensions`
   - `available() -> bool`
   - `module_id(rel_path, source_roots, scopes) -> str`
   - `parse(source: bytes | str, rel_path, module_id) -> ParsedFile`
   - `resolver() -> Resolver`
   - `is_test_file(path)` and `is_test_node(node_id, kind, path)`
   - `install_hint`

   It also provides `REGISTRY`, `language_for(rel_path) -> Language | None` and
   `enabled(ctx) -> list[Language]`. Standard library only.
2. Move `graph/builder.py` and `graph/resolve.py` to `graph/lang/python/` without changing a line
   of logic. Leave thin re-export modules at the old paths.
3. Replace every Python-only check with the registry:
   - `graph/scope.py`, `graph/index.collect_files`, `guard/gates.py` (pre-edit and post-edit),
     `graph/impact.py`, `guard/check.py`, `graph/query.py` (test detection), `vault/skeleton.py`
     (docstring via `Node.doc`);
   - target detection in `cli.py` and `overview.py`;
   - source-root detection in `config.py`, which stays Python-only and is asked through the
     Python adapter.
4. `ParsedFile` gains `language: str = "python"`. `resolve_full` groups the files by language
   family and calls each family's resolver.
5. Config: `[project] languages`, default `["python"]`. Unknown names are an error with the list
   of known names. A file whose language is not enabled is out of scope, so it keeps path rules
   only.

**Done when**

- `grep -rn '"\.py"\|endswith(".py")' src/esworkflow` finds nothing outside `graph/lang/python/`.
- Golden snapshot identical. Hook p95 within 5 ms of the step 2 baseline. All existing tests pass
  unchanged.
- Interoperability: I1, I4 (a config without `languages`), I8.

### Step 4. Migration 006, ids and resolver isolation

1. `006_languages.sql`:

   ```sql
   ALTER TABLE files ADD COLUMN language TEXT NOT NULL DEFAULT 'python';
   ALTER TABLE nodes ADD COLUMN language TEXT NOT NULL DEFAULT 'python';
   ALTER TABLE nodes ADD COLUMN source_kind TEXT;   -- 'interface', 'arrow', 'enum', ...
   ```

   External nodes created by a resolver carry its language. `unresolved:` nodes stay
   language-free: they can be shared, because their ids are their text.
2. The index writes `language` and `source_kind`. `current_kinds()` returns the language too.
3. Resolver isolation. Each resolver receives only the known ids of its own family. Add a test:
   a Python `import` of a dotted name that exists only as a TypeScript module stays external or
   unresolved.
4. The id collision rule of section 6, written in `graph/lang/__init__.py` so that every adapter
   uses it.
5. Fixture `apps/polyglot/`: `report.py` and `report.ts`, both defining `build_report` /
   `buildReport`. A new conftest fixture `polyglot_brain` indexes `apps/shop`, `apps/shop-web`
   (empty until step 6) and `apps/polyglot`, with all three languages enabled.
6. Store a brain built by the sprint 4 code (commit `517b9b3`) as
   `tests/fixtures/brains/sprint4.db`, and write a migration test that opens it.

**Done when**

- The sprint 4 brain migrates, and `es status`, `es impact` and `node_card` give the same answers
  as before the migration.
- A unit test of the id rule: with `report.py` present, `report.ts` gets `report~ts`. The
  polyglot brain check of the same case waits for the TypeScript adapter (step 6).
- Interoperability: I3 (resolver isolation), I4.

### Step 5. Tree-sitter base, as an optional extra

1. `graph/lang/treesitter.py`:
   - `load(grammar)` imports `tree_sitter` and the grammar module on first use, caches the
     `Language`, `Parser` and compiled queries per process, and raises `GrammarUnavailable` when
     the extra is missing.
   - `parse(language, data, limit_ms)` uses the read-callback form with a `progress_callback`
     that stops at the time limit, and turns `ValueError` into `ParseTimeout`.
   - `captures(query, node)` uses `QueryCursor`.
2. Time limits: 150 ms per file in hooks, 2 s per file in a full index. A timeout is recorded as
   the file's error (`ParseTimeout: <n> ms`), like a syntax error.
3. Without the extra: `available()` is false, files of that language are counted as `skipped` in
   the index report and are not indexed. The `es status` health block shows one problem per
   language, with the fix: `uv tool install --force 'esworkflow[typescript]'` (from a checkout:
   `uv tool install --force '.[typescript]'`).
4. `es init` writes `languages`: always `python`, plus `typescript` and `javascript` when files of
   those languages exist in the scope and the extra is installed. When the extra is missing, it
   writes `python` only and prints the hint once.

**Done when**

- A test with a hostile input (a 24-byte malformed JavaScript file, and a 20,000-line generated
  file with `limit_ms=50`) ends with `ParseTimeout` or a syntax error, never a hang.
- A test with a broken query file: the hook logs the error and exits 0 with no output (fail
  open).
- The no-extra CI jobs show the skip count and the health problem, and no traceback.
- Interoperability: I1 (a Python edit still imports no `tree_sitter`), I2, I7.

### Step 6. TypeScript/JavaScript pass 1 (definitions)

1. Fixture `tests/fixtures/sample_repo/apps/shop-web/`, an invented web frontend for `shop`.
   Each file exists to cover a case:

   ```text
   tsconfig.json       # JSONC: a comment, a trailing comma; baseUrl "."; paths {"@shop/*": ["src/*"]}
   package.json        # name "shop-web" (data only)
   src/index.ts        # export * from './cart/index.ts'; export { formatPrice as price } from './money'
   src/money.ts        # formatPrice: two overload signatures and one implementation; export default class Money
   src/money.js        # a generated twin of money.ts: the id collision money~js
   src/cart/index.ts   # re-exports from './cart' and './total'
   src/cart/base.ts    # export abstract class BaseCart { reset() }
   src/cart/cart.ts    # class Cart extends BaseCart implements Priced: add(), total() calling this.add()
                       # and super.reset(), #log(), handle = () => {}, a getter and setter pair
   src/cart/total.ts   # export const cartTotal = ((items) => { const sum = ...; ... }) as Totaler;
                       # interface Priced; enum Currency; type Line = ...
   src/api/client.js   # CommonJS: const { formatPrice } = require('../money'); function fetchOffer()
   src/api/offers.mjs  # import { cartTotal } from '../cart/total.js'  (.js -> .ts)
   src/ui/CartView.tsx # a JSDoc comment; function CartView() returning <Badge />, <div>; import from '@shop/cart'
   src/ui/Badge.jsx    # a JSX component in JavaScript
   src/types.d.ts      # left out by the default exclude
   tests/cart.test.ts  # it('adds', () => { new Cart().add() }); imports from '@shop/cart/cart'
   tests/__tests__/money.spec.tsx
   node_modules/left-pad/index.js  # must stay out
   dist/index.js                   # must stay out
   ```

2. Write `tests/fixtures/expected/shop-web.graph` by hand from reading the fixture, before the
   extractor exists. Use the line format of step 2 plus the `source_kind` at the end of node
   lines. Edges stay out until step 7.
3. `typescript/extract.py` and `queries/definitions.scm` implement the node rules and
   `doc` of section 6. Containment comes from node ranges.
4. Test files: `*.test.*`, `*.spec.*` and any file under `__tests__/`. In such a file the module
   node and every function count as test nodes.

**Done when**

- Every expected node is found, with the right kind, `source_kind`, lines and `doc`, and no other
  node exists.
- The overload function is one node. The `as`-wrapped arrow is a node. `node_modules`, `dist` and
  `*.d.ts` are absent from the index report.
- In the polyglot brain, `report` is the Python module and `report~ts` the TypeScript one. No
  edge joins them.
- Interoperability: I1, I3 (polyglot brain with `shop-web`), I8 (dotted-prefix test on
  TypeScript ids).

### Step 7. TypeScript/JavaScript resolver

1. `queries/references.scm`, bindings and raw references, then `typescript/resolve.py` with
   resolution rules 1 and 3 to 8 of section 6. The alias rule (2) is step 8. Until then, alias
   imports stay `unresolved:`.
2. Add the edges to `shop-web.graph`, written by hand first. Every `unresolved:` and external
   target appears there too, so the test also proves what is *not* linked.
3. `es index` prints per language: files, nodes, edges, and the share of call targets that are
   internal, external and unresolved.

**Done when**

- The fixture graph equals the expected file: zero wrong edges and zero missing edges.
- The `.js` to `.ts` import, the re-export chain, `this.add()`, `super.reset()`, the `inst` call,
  the JSX component call and the CommonJS destructuring are all linked.
- The ambiguous `export *` case is `unresolved:`.
- Interoperability: I3 (still no cross-language edges), I8.

### Step 8. Path aliases from one tsconfig.json

1. `typescript/tsconfig.py` finds the governing config for a file: the nearest `tsconfig.json`,
   or `jsconfig.json` when there is no `tsconfig.json`, in its folder or a parent, stopping at
   the scope root.
2. It reads `compilerOptions.baseUrl` and `compilerOptions.paths` as JSONC data. Patterns may
   hold one `*`. Targets are tried in order, and the first that resolves by rule 1 wins.
3. `extends` is not followed. When present, the index report says so once per config file.
4. Config option `[typescript] path_aliases = true`. With `false`, alias imports stay unresolved,
   which the acceptance run uses to measure the effect.
5. A change to a config file marks the files it governs for re-resolution on the next `es index`.
   It is not re-parsed by hooks.

**Done when**

- `@shop/cart` and `@shop/cart/cart` resolve in the fixture, and `tests/cart.test.ts` becomes a
  test caller of `Cart.add`.
- A config with `extends` reports it, and does not raise.
- Interoperability: I2 (without the extra, config files are never read).

### Step 9. Gates and clients

1. Pre-edit: unchanged logic. Touched nodes come from the database, so a TypeScript edit needs no
   parser here, and the pre-edit hook never imports `tree_sitter`.
2. Post-edit re-indexes the one file through its adapter. This is the only hook that imports
   tree-sitter, and only for TypeScript and JavaScript files.
3. Codex: `apply_patch` with `*** Update File`, `*** Add File` and `*** Delete File` on `.ts`,
   `.tsx` and `.js` paths. Add recorded payloads under `tests/fixtures/payloads/` for both
   clients.
4. `es impact`, `es check`, `es check --staged` and the review packet work on TypeScript files.
   Required tests come from test callers (step 6, rule 4).
5. Cards show `language` and `source_kind` (`kind: class (interface)`). Bump the card cache key,
   so old cached cards are rebuilt.

**Done when**

- A red flag on `Cart.add` makes the Claude Code pre-edit hook ask and the Codex hook deny with
  the `es approve` command. One approval lets the edit pass once.
- Post-edit context names a flagged caller in another TypeScript file.
- Interoperability: I1, I5 (same decisions for both clients, Python and TypeScript files in one
  session).

### Step 10. Every surface

1. MCP tools: `locate`, `node_card`, `impact`, `history`, `review_start` and `review_submit`
   return TypeScript nodes. Node objects gain `language`.
2. Export JSON: nodes gain `language` and `source_kind`. Nothing is renamed or removed.
3. Vault: generated module notes for TypeScript files. Each note's frontmatter carries
   `language`.
4. Search and embeddings: chunk text starts with the language name. Bump `CHUNK_FORMAT` to `"3"`,
   so the next index rebuilds the chunks.
5. `es status`: node and file counts per language. `es report`: hook latency per language.
6. Retrieval eval: add 5 queries about the TypeScript fixture to the fixture eval set.

**Done when**

- A surface test calls each CLI command, each MCP tool and the export on the polyglot brain, and
  checks that Python and TypeScript nodes appear with their language.
- The new retrieval queries find the expected node in the top 8 with keyword search alone.
- Interoperability: I6.

### Step 11. Speed and robustness

1. `scripts/bench_hook.py --file <path> --old-string <text>` already measures pre-edit. Add a
   `--event post-edit` option. Measure both events for a TypeScript edit on the fixture.
2. `scripts/make_synthetic_repo.py --language typescript`: 2,000 TypeScript modules with the same
   call pattern as the Python one. Measure `es init`, a second `es index` with nothing changed,
   and the hook p95 while editing the hub.
3. Record all numbers in `docs/DECISIONS.md`.

**Done when**

- TypeScript post-edit p95 is under 200 ms on the fixture and on the synthetic repository.
- Python pre-edit and post-edit p95 are within 5 ms of the step 2 baseline.
- If the TypeScript post-edit p95 is over 200 ms after profiling, post-edit stores definitions
  only, and edges are resolved by a background job. This fallback is recorded in
  `docs/DECISIONS.md`.
- Interoperability: I1, I7.

### Step 12. Acceptance runs

Section 8 describes the runs. Record them in `docs/test-runs/sprint-5.md`.

**Done when**

- The numbers meet the targets in section 8.
- Every problem found is fixed in the code and in a new fixture case (test project rule 10).

### Step 13. Documentation, guide and release

1. `docs/adding-a-language.md`, the contributor guide. It covers:
   - the `Language` protocol;
   - choosing the grammar wheel and pinning it in a new extra;
   - query files and their licenses;
   - the module id rule and collisions;
   - pass 1 rules, pass 2 rules and the support levels;
   - the fixture and the hand-written expected graph;
   - the interoperability suite.

   Use the TypeScript adapter as the worked example.
2. README:
   - install with the extra;
   - a support matrix (language, level, what works, known gaps);
   - the "Python only" limit replaced.

   Support levels: 0 path rules, 1 structure, 2 calls through relative imports, 3
   project-aware.
3. `docs/ARCHITECTURE.md`: the registry and the adapter layer in the module map, and migration
   006.
4. Remove the re-export modules `graph/builder.py` and `graph/resolve.py`. Update their imports.
5. `CHANGELOG.md` 0.2.0. Version `0.2.0`. Tag `v0.2.0`.

**Done when**

- A team member who did not build the adapter reviews the guide against the TypeScript code and
  their remarks are fixed.
- Interoperability: the whole suite passes on all 12 CI jobs.

## 8. Acceptance runs

### The TypeScript acceptance project: zustand

| Property | Value (checked 2026-12-13 with the GitHub API) |
|---|---|
| Repository | https://github.com/pmndrs/zustand |
| License | MIT |
| Popularity | about 59,000 stars, active |
| Pinned commit | `e76346b36c1e29e4de747996748fda3b22cda6d9` (2026-12-02) |
| Size | about 100 files; 33 `.ts`/`.tsx` and 16 `.js`/`.jsx`/`.mjs` source files, 2 `.d.ts` |
| Why | Small, both TypeScript and JavaScript, function overloads, `as`-wrapped arrow functions, nested `const` functions, explicit `.ts` import extensions, `export *` re-exports, React components in JSX, Vitest tests, and a `tsconfig.json` with path aliases that the tests use to import the package by its own name |

Setup, once, by the developer or the agent:

```text
export ES_TEST_PROJECT_TS=~/es-acceptance/zustand     # any folder outside this repository
git clone https://github.com/pmndrs/zustand.git "$ES_TEST_PROJECT_TS"
cd "$ES_TEST_PROJECT_TS"
git switch --detach e76346b36c1e29e4de747996748fda3b22cda6d9
git switch -c es-workflow-test
```

Do not install its dependencies (`pnpm install`) and do not run its scripts. Nothing in this
sprint needs them. The project is public, so `docs/test-runs/sprint-5.md` may name it and the
commit. Notes that name its code still go to `.es/logs/acceptance-sprint-5.md` inside the clone.

### Run on zustand

1. `git status --porcelain` before. Install EsWorkflow with the extra.
2. `es init`. Record files, nodes and edges per language, the internal, external and unresolved
   shares of call targets, the number of syntax errors and timeouts, and the index time. Check the
   index report for unexpected paths.
3. Definitions:
   - the overloaded hook function is one node;
   - the `as`-wrapped store creator is a node;
   - nested `const` functions inside the store implementation are nodes;
   - test files are detected.
4. Hand check: 50 call edges with internal targets, sampled at random (`es export` and a fixed
   seed). Read the source for each one and count the wrong edges.
5. Path aliases: run `es index --rebuild` with `[typescript] path_aliases = false`, then with
   `true`. Record how many imports of the package by its own name resolve in each run.
6. Gates in Claude Code (`es cc`):
   - flag the store creation function of the vanilla module red;
   - ask the agent to change its body. Expect the permission prompt. Approve once;
   - check that the post-edit context names flagged callers;
   - ask the agent to stop. Expect the review block, then a review packet that lists the test
     modules that call the changed node;
   - `git restore` the edit.
7. Codex, if the CLI is installed (sprint 2 backlog): the same edit through `es cx` is denied with
   the `es approve` command. If Codex is not installed, write "skipped" and point to the step 9
   tests.
8. `locate`: five natural-language questions about the store, its middleware and persistence.
   Record how many find the expected node in the top 8.
9. Hook p95 per event from `hook_log` for this run.
10. `es purge --yes`, which is allowed here because the clone holds no baseline data. Then
    `git status --porcelain` must equal the state from item 1.

### Regression run on the Python test project (`ES_TEST_PROJECT`)

Changed 2026-12-14 at the developer's request: the Python test project is a public project too,
so that every acceptance run can be repeated by anyone.

| Property | Value (checked 2026-12-14 with the GitHub API) |
|---|---|
| Repository | https://github.com/sphinx-doc/sphinx |
| License | BSD 2-Clause |
| Pinned commit | `7b2c103eaa4cabf0ac47224c444cf0cbc7c745e5` (release `v9.2.0`, 2026-10-21) |
| Size | about 2,060 files; 775 `.py`, 156 `.js` (themes, search and vendored files), no `.ts` |
| Why | A well-known, medium-sized Python code base with packages, tests, decorators and dynamic code, and JavaScript beside it for the polyglot count |

```text
export ES_TEST_PROJECT=~/es-acceptance/sphinx
git clone https://github.com/sphinx-doc/sphinx.git "$ES_TEST_PROJECT"
cd "$ES_TEST_PROJECT"
git switch --detach 7b2c103eaa4cabf0ac47224c444cf0cbc7c745e5
git switch -c es-workflow-test
```

Its dependencies are not installed and its test suite is not run. The project was not indexed
by sprint 4, so step 1 compares with the sprint 4 code (`v0.1.0`) on the same clone.

1. Index the clone with the sprint 4 code (`v0.1.0`, a separate install) and with the new
   version without the extra. Node, edge and file counts, and the graph snapshot, are equal.
2. Install with the extra. If the project contains TypeScript or JavaScript files, enable those
   languages and record their counts only. Python counts stay the same.
3. Python hook p95 within 5 ms of sprint 4.
4. `git status --porcelain` before and after are equal.

### Targets

| Control | Target | If missed |
|---|---|---|
| Python unchanged | Same counts and golden snapshot; p95 within 5 ms | Stop and fix before anything else |
| Hook budget | TypeScript post-edit p95 under 200 ms | Fallback from step 11 |
| No wrong edges | At most 2 of 50 in the hand check | Turn call edges off for the language (level 1) until fixed, and record it |
| Fail open | No hook error blocks the agent | Stop and fix |
| Safety | No tracked file changed; nothing written outside the allowed places | Stop and fix |

## 9. Acceptance criteria for sprint 5

- [ ] The Python graph equals the golden snapshot, and a Python edit never imports `tree_sitter`.
- [ ] Without the extra, every command works, and TypeScript files are skipped with a health hint.
- [ ] A sprint 4 brain migrates without a re-index and gives the same answers.
- [ ] The TypeScript fixture graph equals the hand-written expected file.
- [ ] Python and TypeScript share one brain without id collisions or cross-language edges.
- [ ] Red flags on TypeScript code ask in Claude Code and deny in Codex.
- [ ] Every CLI command, MCP tool, the vault, search and the export handle TypeScript nodes.
- [ ] TypeScript post-edit p95 is under 200 ms; Python p95 is within 5 ms of sprint 4.
- [ ] The interoperability suite passes on all 12 CI jobs.
- [ ] Both acceptance runs are recorded in `docs/test-runs/sprint-5.md`.
- [ ] `docs/adding-a-language.md` is reviewed, and `v0.2.0` is tagged.

## 10. After this sprint

**Making the grammars a default dependency.** This is planned for the first release after sprint
5 that meets all of these:

- both acceptance runs passed;
- CI with the extra was green on every job for the whole sprint;
- no install problem with the grammar wheels was reported.

Then the three packages move from the extra to `dependencies`. The lazy import stays, so Python
users still load nothing, and `esworkflow[typescript]` stays as an empty extra so that existing
install commands keep working. Record the decision in `docs/DECISIONS.md` with the install size
measured on each platform.

**Next languages and levels,** each with its own plan: Go at level 2 (explicit imports,
`go.mod`); TypeScript `extends`, workspaces and package `exports`; level 1 for Rust, Java and C#.
They follow `docs/adding-a-language.md`.

**Not part of this sprint, and not to be started without a new plan:** language servers or SCIP
imports, edges between languages, Vue or Svelte files, and type-level edges.
