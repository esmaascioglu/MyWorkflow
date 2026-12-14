# Sprint 5 acceptance runs

Both test projects are public clones at pinned commits (sprint 5, section 8; CLAUDE.md test
project rule 12), so this file names them, their commits and their code. Each clone is on its own
branch `es-workflow-test`. Machine: the development Mac (macOS, x86_64, CPU only), Python 3.11,
with background load (load average 2.3 to 3.2 during the runs).

## Run 1 — zustand (TypeScript and JavaScript) — 2026-12-14

Clone `~/es-acceptance/zustand` (`ES_TEST_PROJECT_TS`), commit
`e76346b36c1e29e4de747996748fda3b22cda6d9`, branch `es-workflow-test`. Its dependencies are not
installed and none of its scripts were run. EsWorkflow from `1d6dc46` (end of step 11), installed
with the `typescript` extra (tree-sitter-typescript 0.23.2); the fixes below were made during the
run and the numbers after "now" are with them.

`git status --porcelain` before: empty. After every item and at the end (after `es purge --yes`):
empty. The test edits (items 6 and 9: a trailing comment on one line of `src/vanilla.ts` and
`src/react.ts`) were undone with `git restore` on those files.

### Item 2: `es init`

| | First run (`1d6dc46`) | Now |
|---|---|---|
| Files | 50 (16 JavaScript, 34 TypeScript) | 50 |
| Nodes | 195 | 147 (37 JavaScript, 110 TypeScript) |
| Edges | 5,539 | 5,292 (226 JavaScript, 5,066 TypeScript) |
| Id collisions | 73 | 0 |
| Syntax errors | 5 | 1 |
| TypeScript call targets: internal / external / unresolved | 8% / 37% / 55% | 18% / 37% / 45% |
| JavaScript call targets | 16% / 49% / 35% | 16% / 50% / 34% |
| Index time | 1.3 s (graph 0.74 s) | graph 0.84 s |

No unexpected paths in the report (`src/`, `tests/`, `examples/` and the root config files only;
no `node_modules`, no `dist`). Of the unresolved TypeScript call targets, almost all are in test
files (in the first run 2,283 of the 2,522 unresolved calls): `expect(...).toBe(...)` chains, methods of locals and
parameters (`api.getState()`, `store.subscribe()`), and the results of calls. These are not
resolved by design (no type inference).

The remaining syntax error is in `tests/ssr.test.tsx` (line 38):
`await vi.importActual<typeof import('react-dom/client')>(...)`. The tsx grammar reads the type
arguments as comparisons. This is a limitation of the grammar, not of EsWorkflow; the file's
previous nodes are kept, as for every syntax error.

### Item 3: definitions

- The overloaded hook `useStore` (three signatures and the implementation in `src/react.ts`) is
  one node (lines 26–37, the implementation).
- The `as`-wrapped store creators `create` (`src/react.ts`) and `createStore`
  (`src/vanilla.ts`) are function nodes.
- The nested `const` functions of `createStoreImpl` (`setState`, `getState`, `getInitialState`,
  `subscribe`) are nodes.
- Test files: 14 of the 14 `*.test.ts(x)` files under `tests/` (including `tests/vanilla/`);
  the helpers `tests/setup.ts` and `tests/test-utils.ts` are not test files, which is right.

### Item 4: hand check of 50 call edges

Internal call edges, sampled with `random.seed(5)` from `graph/export.current_graph` (there is no
`es export` command). Each source line was read, with its imports and the target's definition.

- First run: 50 sampled of 886, **1 wrong**. A component in `examples/demo` imports `create` from
  `'zustand'`; the edge went to `src/react.ts` through the root `tsconfig.json` path alias, but
  that config's `include` (`src/**/*`, `tests/**/*`) does not take in `examples/`. The demo is its
  own package and loads the published package. Fixed (problem 3 below).
- Now: 50 sampled of 884, **0 wrong**. The sample covers aliases through `as`-wrapped constants
  (`devtools`, `persist`, `redux`, `subscribeWithSelector` → their `…Impl` functions), the
  package's own name through the path aliases (`zustand/vanilla`, `zustand/shallow` with its
  `export … from` re-exports), local helper functions of test files, default imports and JSX
  components in `examples/demo`.

### Item 5: path aliases

36 import lines in `src/` and `tests/` name the package by its own name (`'zustand'`,
`'zustand/vanilla'`, `'zustand/middleware'`, ...); 34 of them make import edges (the other two
are `import type`).

| `[typescript] path_aliases` | Own-name imports resolved | Unresolved | TypeScript call targets internal |
|---|---|---|---|
| `false` | 0 | 34 | 4% |
| `true` | 34 | 0 | 18% |

### Item 6: gates (hook level)

`es cc` is an interactive Claude Code session that needs a person to answer the permission
prompt, so this run drove the same hook entry point (`es-hook claude ...`) with the payloads
Claude Code sends; the interactive run is left to the developer.

- `es flag src.vanilla.createStore red`, and its caller `src.react.createImpl` orange.
- Pre-edit of the body of `createStore`: `ask`, "Red flag on src.vanilla.createStore: acceptance:
  store creation."
- The edit was applied (as if approved); post-edit context: "Changed: src.vanilla.createStore.
  Flagged code that depends on this change: src.react.createImpl [orange: ...]".
- Stop: `block`, with the brain-review instructions.
- Review packet: 13 test files that call the changed node directly or through `create`, all
  TypeScript, no command. First run: 14 entries, one file twice (problem 4 below).
- `git restore src/vanilla.ts`; flags removed.

### Item 7: Codex

Skipped: the Codex CLI is not installed. The Codex pre-edit denial on TypeScript is covered by the
step 9 tests (`codex-pre-edit-ts.json`).

### Item 8: `locate`

Keyword search only (the embedding servers were not running). Questions and expected nodes were
fixed before the run:

| Question | Expected | Rank |
|---|---|---|
| create a vanilla store with get and set state | `createStoreImpl` | not in top 8 |
| react hook that selects a slice of the store | `useStore` | 3 |
| connect the store to the redux devtools extension | `devtoolsImpl` | 3 |
| persist store state to storage and rehydrate it | `persistImpl` | 4 |
| subscribe to a selected part of the state | `subscribeWithSelectorImpl` | not in top 8 |

3 of 5. zustand has almost no doc comments, and its test modules hold the most text, so they rank
first for keyword queries. Section 8 sets no target for this item.

### Item 9: hook latency

`scripts/bench_hook.py --repo <clone>`, 200 calls each, wall clock per process:

| Event | File | Median | p95 |
|---|---|---|---|
| pre-edit | `src/vanilla.ts` (`createStore`) | 101.7 ms | 108.9 ms |
| post-edit | `src/vanilla.ts` (`createStore`) | 152.4 ms | 167.2 ms |
| post-edit | `src/react.ts` (`createImpl`) | 151.4 ms | 164.5 ms |

From `hook_log` for the run (time inside the hook, without interpreter start): post-edit p95 70 ms
(401 calls), pre-edit p95 20 ms (201 calls). No hook error.

### Item 10: purge

`es purge --yes` removed `.es/` and the `.es/` line of `.git/info/exclude`. `git status
--porcelain` after equals before (empty); the branch and its commit are unchanged.

### Problems found and fixed

Each one is fixed in the code and in a new fixture case under `apps/shop-web`
(test project rule 10).

1. **Parse errors inside types.** The TypeScript grammar rejects a generic call signature on the
   line after another member of an object type (`{ (): T; <U>(s: ...) => U }`, used for
   overloaded hook types). Four files were reported as syntax errors and indexed without their
   new nodes. A parse error that lies entirely inside a type-only construct (type alias,
   interface, type annotation, type arguments or parameters, `declare`) is now not a syntax
   error: definitions and references are never read from types. Fixture: `src/hooks.ts`.
2. **Definitions inside callbacks.** Functions and classes defined inside `it(..., () => { ... })`
   callbacks were named after the module, so the same name in two callbacks collided (73
   collisions, all in test files). Definitions inside an anonymous function are now left out;
   their calls belong to the node around the callback. Fixture: two `it()` callbacks in
   `tests/cart.test.ts`, each defining `count`.
3. **Path aliases outside the config's file lists.** The nearest tsconfig.json governed every file
   below it. Now a config governs a file only if its `files`, `include` and `exclude` take the
   file in (as tsc); otherwise the next config up is tried, and with none the file has no aliases.
   Fixture: `examples/demo.js`, outside the fixture's `include`, imports `@shop/cart` as a package;
   unit tests in `tests/unit/test_tsconfig_files.py`.
4. **A test file listed twice in the review packet.** Two nodes of one test file (the module and a
   top-level helper) both reached the change. Test targets are now listed once. Fixture: the
   helper `filled` in `tests/cart.test.ts`.

A fifth gap, found while reading item 4's sample before the fix: `export const devtools =
devtoolsImpl as unknown as Devtools` was a constant, so every call of `devtools`, `persist`,
`redux` and `subscribeWithSelector` (more than 230 call sites, mostly in tests) was unresolved. A
module-level `const a = b` (through `as`, `satisfies`, parentheses and `!`) is now an alias of the
module's own binding `b`. Fixture: `export const choose = pick as typeof pick` in `src/hooks.ts`,
called from `tests/cart.test.ts`.
