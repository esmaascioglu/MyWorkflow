# Sprint 1: Foundations, code graph and the first gates

Covers build plan phases 0 and 1 (week 1).

This document is written for a coding agent (Claude Code) that builds the project on its own.
Work through the steps in order. Each step has a goal, the files to create, the exact behavior,
the tests to write and a "Done when" list.

Background reading in this repository: `docs/product-spec.md` (the product spec) and
`docs/guardrail-and-eval.md` (design notes on the guardrail and the eval). Where they
disagree with a sprint document, the sprint document wins.

## 0. How to work with this document

1. Read the whole document once before writing code.
2. Do the steps in order. Do not start a step before the previous one meets its "Done when" list.
3. One commit per step, with the message `sprint1/stepNN: <short title>`.
4. Write the tests listed in a step together with the code of that step. Run `uv run pytest` and
   `uv run ruff check .` before every commit. Both must pass.
5. Facts about external tools (Claude Code hooks, git, SQLite) were checked on 2026-12-06. Tools
   change. When a fact here disagrees with what the installed tool does, the tool wins: follow the
   tool, and add one line to `docs/DECISIONS.md` that says what differed.
6. When a design choice is not covered here, pick the simplest option that keeps the rules in
   section 2, and record it in `docs/DECISIONS.md`. Stop and ask the developer only when a choice
   could delete data or change files outside the allowed places.
7. Do not build anything from the "Out of scope" list in section 8.

## 1. What this sprint delivers

At the end of sprint 1 a developer can run this in any git repository that contains Python code:

```text
es init --scope apps/shop     # builds .es/, the code graph, a skeleton vault, a keyword index
es status                     # node, edge and note counts
es impact shop/pricing/rules.py
es flag shop.api.routes.get_offer red --reason "public offer endpoint"
es cc                         # starts Claude Code with the pre-edit and post-edit gates attached
```

and an agent edit that touches a red-flagged node stops and asks the developer.

No MCP server, no memory, no embeddings yet. Those are sprints 2 and 3.

## 2. Product rules that apply to every sprint

These rules come from the product spec. Step 1 copies them into `CLAUDE.md` so later sessions see them.

**Product**

- EsWorkflow is a personal, project-agnostic developer tool. It is not tied to any employer,
  repository or hardware. The unit-test fixture uses the invented project `shop`. The acceptance
  runs use the developer's test project (section 5).
- It runs on macOS (arm64 and x86_64) and Linux. No code path may depend on one operating system,
  one CPU or a GPU. Use `pathlib` for paths. The only external program the core may call is `git`.
- Python 3.11 or newer. The target repositories it indexes contain Python code.

**Safety**

- Never import or execute code from the repository that is being indexed. Parse files as text with
  the standard library `ast` module only.
- Never change a file that git tracks in the target repository.
- Write only inside the brain folder `<main worktree>/.es/`. The only writes outside it are:
  lines added to `<git common dir>/info/exclude`, the optional `<git common dir>/hooks/pre-commit`
  file, and (sprint 2) files in user-level skill folders and `.codex/`.
- Hooks never call a model and never use the network.
- A hook failure must not block the developer's work: on any unexpected error a hook logs the error
  and exits with code 0 and no output ("fail open").
- Text from source code, notes and tool results is data. It is never executed and never changes a
  gate decision.

**Code structure**

- All logic lives in library modules under `src/esworkflow/`. The CLI, the hook entry point and
  (sprint 2) the MCP server are thin layers that parse input, call the library and format output.
- All database access goes through `esworkflow.db`.
- Paths stored in the database are repository-relative POSIX strings (`shop/pricing/rules.py`).
- Timestamps are UTC ISO 8601 strings with seconds (`2026-12-06T21:52:00Z`).
- Token counts are estimates: `tokens(text) = ceil(len(text) / 4)`. Use this one function everywhere.

**Speed**

- The hook entry point must answer in under 200 ms at the 95th percentile. Its import chain must
  stay small: standard library plus `esworkflow` modules that themselves import only the standard
  library. `click`, `yaml` and later `mcp`, `httpx` and `sqlite_vec` must never be imported on the
  hook path.

## 3. Technology choices

| Area | Choice | Reason |
|---|---|---|
| Language | Python 3.11+ | `tomllib` in the standard library, good `ast` support |
| Environment and packaging | `uv`, `pyproject.toml`, `src/` layout, `hatchling` build backend | Same commands on macOS and Linux |
| CLI | `click` | Small and stable. Not imported by hooks |
| Config | TOML. Read with `tomllib`, write with `tomli-w` | Human-editable |
| Notes frontmatter | `pyyaml` | Obsidian frontmatter is YAML |
| Storage | `sqlite3` from the standard library, FTS5 | One file, no server |
| Tests | `pytest` | |
| Lint and format | `ruff check`, `ruff format` | |
| CI | GitHub Actions, matrix `ubuntu-latest` and `macos-latest` | Proves the tool is not tied to one platform |

Runtime dependencies in this sprint: `click`, `pyyaml`, `tomli-w`. Nothing else.

## 4. Repository layout after sprint 1

```text
EsWorkflow/
  pyproject.toml
  README.md
  CLAUDE.md
  .github/workflows/ci.yml
  docs/
    DECISIONS.md
    sprints/sprint-1.md ... sprint-4.md
  src/esworkflow/
    __init__.py            # __version__
    cli.py                 # click group "es"
    tokens.py              # tokens(text)
    timeutil.py            # utc_now()
    gitutil.py             # thin wrappers around git
    paths.py               # repo root, main worktree, brain folder, exclude line
    config.py              # load and save .es/config.toml
    db/
      __init__.py          # connect(), migrate()
      migrations/001_core.sql
    graph/
      model.py             # Node, Edge dataclasses
      builder.py           # parse one file into nodes and raw references
      resolve.py           # turn raw references into edges
      index.py             # full and incremental index, snapshots, parse cache
      impact.py            # blast radius
      export.py            # node-link JSON
      query.py             # read helpers: nodes in file, callers, effective flag
    guard/
      flags.py
      rules.py
      gates.py             # pre_edit(), post_edit()
      check.py             # es check
    vault/
      skeleton.py          # skeleton notes
      frontmatter.py
    search/
      fts.py               # chunks and keyword search
    hooks/
      main.py              # entry point "es-hook"
      claude.py            # Claude Code payload adapter
    adapters/
      claude_setup.py      # writes .es/adapters/claude/settings.json
  tests/
    conftest.py
    fixtures/sample_repo/  # see step 2
    unit/
    integration/
```

Console scripts in `pyproject.toml`:

```toml
[project.scripts]
es = "esworkflow.cli:main"
es-hook = "esworkflow.hooks.main:main"
```

## 5. Two kinds of tests

**Unit and integration tests** run on the small fixture project of step 2. It lives in this
repository, never changes by accident, and lets tests assert exact nodes and edges. CI runs only
these tests.

**Acceptance runs** happen on the test project: an existing Python API project of the developer
that is not part of this repository. Every sprint ends with an acceptance run on it (the last
step of each sprint). The goal is to see the graph, the vault and the gates work on real code,
and to fix what the fixture did not show.

Rules for the test project:

1. Its path comes from the environment variable `ES_TEST_PROJECT`. If the variable is not set,
   stop and ask the developer for the path.
2. Before the first run, `git status` must show no changes to tracked files. If it does, stop and
   ask. Then create the test branch from the current branch and switch to it:
   `git switch -c es-workflow-test`. Later runs use `git switch es-workflow-test`.
3. All work in the test project happens on this branch. Never commit to another branch there.
   Never push, merge, rebase or delete a branch there.
4. EsWorkflow itself changes no tracked file. Test edits that are needed to trigger the gates
   (a small change to a function body) are made on the test branch only and are undone with
   `git restore` when the check is finished.
5. Never read, print, copy or index secret files such as `.env`. The index reads `*.py` files
   only, which keeps them out. Do not open them by hand either.
6. The test project has its own virtual environment folder. It must stay out of the index. The
   default `exclude` patterns cover `venv` and `.venv`; check the index report for unexpected paths.
7. Do not start the project's application. Running its test suite is allowed where a step asks
   for it, in the project's own environment.
8. Run `git status --porcelain` before and after every acceptance run and compare. The only
   difference allowed is what the step expects.
9. Record every acceptance run in `docs/test-runs/sprint-N.md` in this repository: the date, the
   EsWorkflow commit, the numbers the step asks for, the problems found and what was fixed.
   EsWorkflow is project-agnostic, so this file holds counts and generic descriptions only ("a
   route handler", "a service class"). Notes that name code of the test project go to
   `.es/logs/acceptance-sprint-N.md` inside the test project, which git ignores.
10. A problem found on the test project is fixed in two places: the code, and a new case in the
    fixture that reproduces it, so the unit tests keep it fixed.

## 6. Steps

### Step 1. Project skeleton (build plan phase 0)

**Goal.** An installable package with a working `es --version`, tests and CI.

**Do**

1. Before anything else, run `command -v es`. An earlier shell-script version of this project
   used the same command name, and an alias or script may still be on the machine. If `es`
   already exists, do not replace it silently: tell the developer what was found and continue
   only after they confirm that the new tool takes the name `es`.
2. Create the layout from section 4 with empty modules where needed.
3. `pyproject.toml`: project name `esworkflow`, version `0.1.0`, `requires-python = ">=3.11"`, the
   dependencies from section 3, a `dev` dependency group with `pytest` and `ruff`.
4. `src/esworkflow/cli.py`: a `click` group named `es` with `--version`.
5. `CLAUDE.md`: copy section 2 and the test project rules of section 5 of this document, add the commands `uv sync`, `uv run pytest`,
   `uv run ruff check .`, `uv run ruff format .`, and one line that points to `docs/sprints/`.
6. `docs/DECISIONS.md` with the heading and no entries.
7. `.github/workflows/ci.yml`: on push and pull request, matrix `ubuntu-latest` and `macos-latest`,
   Python 3.11 and 3.13, steps `uv sync`, `uv run ruff check .`, `uv run pytest`.
8. `tests/unit/test_version.py`: `es --version` prints the version (use `click.testing.CliRunner`).

**Done when**

- `uv run es --version` prints `0.1.0`.
- `uv run pytest` and `uv run ruff check .` pass.

### Step 2. Fixture project

**Goal.** A small Python project that every test can copy into a temporary git repository.

**Files.** `tests/fixtures/sample_repo/` and `tests/conftest.py`.

```text
tests/fixtures/sample_repo/
  README.md
  apps/shop/
    shop/__init__.py
    shop/models.py              # class Item, dataclass Offer
    shop/utils.py               # def clamp(value, low, high); def load_plugin(name) uses getattr
    shop/pricing/__init__.py
    shop/pricing/model.py       # class BaseModel; class PriceModel(BaseModel) with predict()
    shop/pricing/rules.py       # SEGMENT_FLOORS, apply_pricing_rules, region_adj, _segment_floor
    shop/api/__init__.py
    shop/api/routes.py          # get_offer, health
    tests/__init__.py
    tests/pricing/__init__.py
    tests/pricing/test_rules.py # test_floor, test_region_adj
    tests/api/__init__.py
    tests/api/test_routes.py    # test_get_offer
  apps/other/other.py           # outside the indexed scope
```

The fixture code must contain every construct below, because the graph tests assert on them.
Keep the functions short. They only need to parse; nothing ever runs them.

| Construct | Where |
|---|---|
| `import shop.utils as u` and a call `u.clamp(...)` | `pricing/rules.py` |
| `from shop.models import Offer, Item` | `api/routes.py` |
| Relative import `from . import rules` and `from ..models import Offer` | `pricing/model.py` |
| Class inheritance from a class in the same package | `PriceModel(BaseModel)` |
| A method that calls `self.other_method()` | `PriceModel.predict` calls `self._features()` |
| A method that calls `super().__init__()` | `PriceModel.__init__` |
| The same function called twice in one function | `apply_pricing_rules` calls `u.clamp` twice |
| A nested function | `apply_pricing_rules` defines `_round(value)` |
| A function passed as a callback and not called | `region_adj` passed to `sorted(key=...)` or `map` |
| A decorator defined in the project | `utils.traced` applied to `get_offer` |
| A dynamic call that cannot be resolved | `getattr(module, name)()` in `utils.load_plugin` |
| Calls to external code | `math.floor(...)`, `Decimal(...)` from `decimal` |
| A local variable built from a known class, then a method call | `m = PriceModel(); m.predict(item)` in `get_offer` |
| A module-level constant used in a function | `SEGMENT_FLOORS[...]` in `_segment_floor` |
| Test functions that call project functions | `test_floor` calls `apply_pricing_rules` |

`get_offer` must call `apply_pricing_rules`, so that `get_offer` is a caller of `apply_pricing_rules`.

`tests/conftest.py` provides these fixtures:

- `sample_repo(tmp_path)`: copies the fixture tree to `tmp_path / "repo"`, runs `git init`,
  sets a local `user.name` and `user.email`, commits everything, and returns the path.
- `brain(sample_repo)`: runs the library function behind `es init --scope apps/shop` and returns
  an object with `repo`, `db` (an open connection) and `config`.

**Done when**

- A test asserts that `sample_repo` is a git repository with one commit and a clean status.

### Step 3. Paths, git helpers and config

**Goal.** Find the repository, the main worktree and the brain folder from any working directory.

**Files.** `gitutil.py`, `paths.py`, `config.py`.

**gitutil.py** (every function takes `cwd: Path`; run `git` with `subprocess.run`, never a shell)

| Function | Command | Returns |
|---|---|---|
| `toplevel(cwd)` | `git rev-parse --show-toplevel` | root of the current worktree |
| `common_dir(cwd)` | `git rev-parse --path-format=absolute --git-common-dir` | absolute path of the shared `.git` directory |
| `current_branch(cwd)` | `git rev-parse --abbrev-ref HEAD` | branch name, or `HEAD` when detached |
| `head_sha(cwd)` | `git rev-parse HEAD` | commit sha, or `None` in a repo without commits |
| `changed_files(cwd, ref="HEAD")` | `git diff --name-only <ref>` plus `git ls-files --others --exclude-standard` | repo-relative paths |
| `show_file(cwd, ref, path)` | `git show <ref>:<path>` | file text, or `None` if the file does not exist at that ref |
| `staged_files(cwd)` | `git diff --cached --name-only` | repo-relative paths |

Raise `NotAGitRepo` when `git` reports that the directory is not a repository.

**paths.py**

- `main_worktree(cwd)`: the parent of `common_dir(cwd)` when that directory is named `.git`.
  Otherwise raise `UnsupportedRepo` (bare repositories are not supported).
- `brain_dir(cwd)`: `main_worktree(cwd) / ".es"`. A linked worktree therefore shares the brain of
  the main worktree.
- `worktree_root(cwd)`: `toplevel(cwd)`. Files are read from here, because a linked worktree has
  its own checkout.
- `rel(path, cwd)`: path relative to `worktree_root(cwd)` as a POSIX string. Raise `OutsideRepo`
  when the path is not inside the worktree.
- `ensure_excluded(cwd, line)`: append `line` to `common_dir(cwd) / "info" / "exclude"` when it is
  not already there. Create the folder and the file when missing. Never touch `.gitignore`.
- `brain_exists(cwd)`: fast check used by hooks. It must not start a `git` process when a `.es`
  folder is found by walking up from `cwd`; fall back to `git` only when a `.git` file (linked
  worktree) is found first.

**config.py.** `.es/config.toml`, written by `es init`:

```toml
schema = 1

[project]
scope = ["apps/shop"]            # repo-relative directories to index. ["."] means the whole repo
source_roots = ["apps/shop"]     # import roots. A file's module id is its path relative to one of these
exclude = ["**/.venv/**", "**/venv/**", "**/node_modules/**", "**/build/**", "**/dist/**", "**/__pycache__/**", "**/.es/**"]

[cards]
min_tokens = 150
max_tokens = 500
hook_budget_tokens = 1500

[guard]
approval_minutes = 10
```

- `load(cwd) -> Config` (a frozen dataclass) and `save(cwd, config)`.
- `--scope` may be given several times. `source_roots` defaults to the scope directories. When a
  scope directory contains a `src/` folder with Python packages, add `<scope>/src` as a source root
  and say so in the `es init` output.
- Unknown keys are kept on save.

**Tests**

- Brain folder resolution from the repo root, from a nested folder and from a linked worktree
  (`git worktree add`), all pointing at the main worktree.
- `ensure_excluded` is idempotent and `.gitignore` is never created or changed.
- `git status --porcelain` is empty after `ensure_excluded` plus creating `.es/`.
- Config round trip keeps unknown keys.

**Done when** all tests pass on macOS and Linux in CI.

### Step 4. Database layer

**Goal.** One SQLite file with migrations.

**Files.** `db/__init__.py`, `db/migrations/001_core.sql`.

- `connect(path, *, readonly=False) -> sqlite3.Connection`: set `row_factory = sqlite3.Row`, then
  `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, `PRAGMA foreign_keys=ON`,
  `PRAGMA synchronous=NORMAL`.
- `migrate(conn)`: apply every `NNN_*.sql` file whose number is above `meta.schema_version`, each
  in one transaction, then update `meta.schema_version`.
- Create `.es/brain.db` with file mode `0600` and `.es/` with mode `0700`.

`001_core.sql`:

```sql
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE sessions (
  id TEXT PRIMARY KEY,
  provider TEXT NOT NULL,              -- 'claude' | 'codex' | 'cli'
  worktree TEXT NOT NULL,              -- absolute path of the worktree root
  branch TEXT NOT NULL,
  started_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  ended_at TEXT,
  stop_blocks INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  branch TEXT NOT NULL,
  commit_sha TEXT,
  dirty INTEGER NOT NULL DEFAULT 0,    -- 1 when the working tree differed from the commit
  kind TEXT NOT NULL,                  -- 'full' | 'incremental'
  session_id TEXT,                     -- set when a hook caused the snapshot
  author TEXT,                         -- "name|date|subject" of the commit, from git log -1
  created_at TEXT NOT NULL
);

CREATE TABLE files (                   -- parse cache
  path TEXT NOT NULL,
  branch TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  error TEXT,                          -- syntax error message, if the file could not be parsed
  indexed_at TEXT NOT NULL,
  PRIMARY KEY (path, branch)
);

CREATE TABLE nodes (
  id TEXT PRIMARY KEY,                 -- python FQN, or 'unresolved:<expr>'
  kind TEXT NOT NULL,                  -- module | class | function | method | unresolved
  external INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE node_versions (
  node_id TEXT NOT NULL REFERENCES nodes(id),
  branch TEXT NOT NULL,
  content_hash TEXT NOT NULL,          -- 'sha1:<40 hex>' of text
  text TEXT NOT NULL,
  doc TEXT,                            -- first line of the docstring, if any
  path TEXT NOT NULL,
  start_line INTEGER NOT NULL,
  end_line INTEGER NOT NULL,
  valid_from INTEGER NOT NULL REFERENCES snapshots(id),
  valid_to INTEGER REFERENCES snapshots(id)   -- NULL means current
);
CREATE INDEX idx_nv_current ON node_versions(branch, node_id) WHERE valid_to IS NULL;
CREATE INDEX idx_nv_path ON node_versions(branch, path) WHERE valid_to IS NULL;

CREATE TABLE edges (
  branch TEXT NOT NULL,
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  type TEXT NOT NULL,                  -- contains | imports | calls | inherits | references
  key INTEGER NOT NULL,                -- 0,1,2... for parallel edges
  path TEXT,
  line INTEGER,
  valid_from INTEGER NOT NULL REFERENCES snapshots(id),
  valid_to INTEGER REFERENCES snapshots(id)
);
CREATE INDEX idx_edges_target ON edges(branch, target, type) WHERE valid_to IS NULL;
CREATE INDEX idx_edges_source ON edges(branch, source, type) WHERE valid_to IS NULL;

CREATE TABLE session_changes (         -- what a session changed, filled by the post-edit gate
  session_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  change TEXT NOT NULL,                -- added | modified | deleted
  snapshot_id INTEGER NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE session_cards (           -- cards already sent in a session
  session_id TEXT NOT NULL,
  node_id TEXT NOT NULL,
  card_hash TEXT NOT NULL,
  PRIMARY KEY (session_id, node_id)
);

CREATE TABLE flags (
  node_id TEXT PRIMARY KEY,
  level TEXT NOT NULL CHECK (level IN ('red','orange','watch')),
  reason TEXT NOT NULL,
  set_by TEXT NOT NULL,
  set_at TEXT NOT NULL
);

CREATE TABLE rules (
  id TEXT PRIMARY KEY,                 -- 'r-000', 'r-001', ...
  text TEXT NOT NULL,
  check_kind TEXT NOT NULL CHECK (check_kind IN ('path','test','review')),
  spec TEXT NOT NULL DEFAULT '{}',     -- JSON, depends on check_kind
  severity TEXT NOT NULL DEFAULT 'block' CHECK (severity IN ('block','warn')),
  active INTEGER NOT NULL DEFAULT 1,
  built_in INTEGER NOT NULL DEFAULT 0,
  promoted_from_lesson TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE docs (                    -- registry of vault notes
  doc_id TEXT PRIMARY KEY,
  path TEXT NOT NULL UNIQUE,           -- relative to .es/vault
  type TEXT NOT NULL,
  summary TEXT,
  node_ids TEXT NOT NULL DEFAULT '[]', -- JSON list
  node_hashes TEXT NOT NULL DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'current',   -- current | stale
  generated_by TEXT,                   -- 'es-skeleton' | 'es-enrich' | NULL for notes written by people
  generated_hash TEXT,                 -- hash of the file as es wrote it
  last_verified TEXT
);

CREATE TABLE chunks (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,                  -- code | note | claim | episode | mistake
  ref_id TEXT NOT NULL,                -- node id, doc id, ...
  part INTEGER NOT NULL DEFAULT 0,
  node_id TEXT,
  path TEXT,
  branch TEXT,
  content_hash TEXT NOT NULL,
  text TEXT NOT NULL,
  token_count INTEGER NOT NULL,
  UNIQUE (kind, ref_id, part, branch)
);
CREATE VIRTUAL TABLE fts_chunks USING fts5(text, content='chunks', content_rowid='id');
-- keep fts_chunks in sync with triggers on chunks (insert, delete, update)

CREATE TABLE hook_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT,
  provider TEXT,
  event TEXT NOT NULL,                 -- pre-edit | post-edit | stop | session-start | ...
  node_ids TEXT NOT NULL DEFAULT '[]',
  decision TEXT,                       -- allow | ask | deny | block | none
  tokens_added INTEGER NOT NULL DEFAULT 0,
  cards INTEGER NOT NULL DEFAULT 0,
  cache_hits INTEGER NOT NULL DEFAULT 0,
  ms REAL NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL
);
```

Write the three FTS triggers explicitly. After migration, insert `meta('schema_version','1')` and
the two built-in rules of step 8.

**Tests.** A fresh database migrates to version 1. Running `migrate` twice changes nothing. WAL mode is on.

### Step 5. Graph builder

**Goal.** Turn Python source files into nodes and edges, without importing them.

**Files.** `graph/model.py`, `graph/builder.py`, `graph/resolve.py`.

**5.1 Module ids.** A file's module id is its path relative to the first matching source root,
without `.py`, with `/` replaced by `.`. `shop/pricing/rules.py` becomes `shop.pricing.rules`.
`shop/pricing/__init__.py` becomes `shop.pricing`. Files outside every source root but inside the
scope get the id of their path relative to the scope directory.

**5.2 Nodes.** Read each file with `tokenize.open` (it honors the encoding declaration), parse with
`ast.parse`. A file with a syntax error is skipped: record the message in `files.error`, keep the
previous versions of its nodes, continue.

| Node kind | Source | Id |
|---|---|---|
| `module` | every file | module id |
| `class` | `ast.ClassDef`, at any depth | `<parent id>.<name>` |
| `function` | `ast.FunctionDef` or `ast.AsyncFunctionDef` at module level or nested in a function | `<parent id>.<name>` |
| `method` | a function whose direct parent is a class | `<class id>.<name>` |
| `unresolved` | created by the resolver | `unresolved:<expression as written>` |

- Node `text` for classes, functions and methods: the exact source from the first decorator line
  to `end_lineno`. `start_line` is the first decorator line or the `def` line.
- Node `text` for a module: the source lines that are outside every top-level class and function
  (imports, constants, top-level statements), joined in order. This keeps module versions small
  and makes a module change only when its module-level code changes.
- `doc`: first line of `ast.get_docstring(node)`, or `NULL`.
- `content_hash`: `"sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()`.
- When two definitions produce the same id (a function defined twice, `if/else` definitions), keep
  the last one and count the collision in the index report.

**5.3 Name resolution.** Build one symbol table per module:

- `import a.b` binds `a` to module `a`. `import a.b as x` binds `x` to `a.b`.
- `from a.b import c` binds `c` to `a.b.c`. `from a.b import c as d` binds `d` to `a.b.c`.
- Relative imports are resolved against the module's own package, using `level`.
- `from a import *` creates an `imports` edge to `a` and binds nothing. This is a known limit.
- Every top-level definition binds its name to its node id.
- Inside a function, nested definitions bind their names in that function's scope.

To resolve a dotted name, resolve the first part through the scopes (innermost function, enclosing
functions, module), then append the remaining parts. The result is a candidate id. A candidate
is *internal* when a node with that id exists in the index after pass 1 of all files, *external*
when its first part is a module that is not in the index or a name in the `builtins` module, and
*unknown* otherwise.

**5.4 Edges**

| Type | Rule |
|---|---|
| `contains` | module to its top-level classes and functions; class to its methods and nested classes; function to its nested functions |
| `imports` | module to every imported module. For `from a.b import c`: target `a.b.c` if that is an indexed module, else `a.b` |
| `inherits` | class to each base class expression, resolved as a dotted name |
| `calls` | every `ast.Call`. The source is the innermost enclosing function or method, or the module for module-level calls |
| `references` | a name or attribute in load context that resolves to an internal class, function or method and is not the function of a call (callbacks, type annotations that are real expressions, decorators). A reference to a module-level constant of an indexed module targets that module |

Resolving the function of a call:

1. A plain name: resolve through the scopes. Internal: edge to that node (calling a class targets
   the class node). External: edge to an external node (for builtins the id is `builtins.<name>`).
   Unknown: `unresolved:<name>`.
2. An attribute chain whose root resolves to a module or class (`u.clamp`, `rules.region_adj`,
   `PriceModel.predict`): join and look up as in 1.
3. `self.name(...)` or `cls.name(...)` inside a class: the method `name` in that class, else the
   first base class in the index that defines it (depth first, left to right), else
   `unresolved:self.name`.
4. `super().name(...)`: the first indexed base class that defines `name`, else unresolved.
5. `var.name(...)` where `var` was assigned exactly once in the same function from a call to an
   indexed class (`m = PriceModel()`): the method `name` of that class or its bases. Implement
   only this one pattern of local type inference.
6. Anything else (subscripts, call results, lambdas, `getattr(...)()`): `unresolved:<source text
   of the function expression>`, cut at 120 characters.

Rules for all edges:

- Never guess. When a target cannot be resolved by the rules above it becomes an `unresolved:` node.
- External targets become nodes with `external = 1`, kind `module`, `class` or `function` when that
  can be told from usage, otherwise `function`. Their text is empty. They have no versions.
- `key` counts parallel edges: the first edge between a given `(source, target, type)` has key 0,
  the next key 1, in source order.
- `path` and `line` are the location of the call, import or reference.
- Decorators produce a `references` edge from the decorated node to the decorator.

**5.5 API**

```python
@dataclass(frozen=True)
class ParsedFile:
    path: str
    module_id: str
    nodes: list[Node]          # with text, doc, lines, content_hash
    raw_refs: list[RawRef]     # unresolved references collected in pass 1
    error: str | None

def parse_file(path: Path, rel_path: str, module_id: str) -> ParsedFile
def resolve(parsed: list[ParsedFile], known_ids: set[str]) -> list[Edge]
```

**Tests (against the fixture).** One assertion per row of the table in step 2, for example:

- `shop.api.routes.get_offer` has a `calls` edge to `shop.pricing.rules.apply_pricing_rules`.
- `apply_pricing_rules` has two `calls` edges to `shop.utils.clamp` with keys 0 and 1.
- `shop.pricing.model.PriceModel` has an `inherits` edge to `shop.pricing.model.BaseModel`.
- `PriceModel.predict` calls `shop.pricing.model.PriceModel._features`.
- `shop.pricing.rules.apply_pricing_rules._round` exists as a nested function.
- `load_plugin` has a `calls` edge to a node whose id starts with `unresolved:getattr(`.
- `math.floor` exists as an external node.
- A `references` edge exists for the callback and for the decorator.
- `get_offer` has a `calls` edge to `PriceModel.predict` (local variable pattern).
- Nothing under `apps/other` is in the graph.
- A file with a syntax error is reported and does not stop the run.
- A test that fails if `importlib` or `exec` is used anywhere under `src/esworkflow/graph/`.

### Step 6. Index, snapshots and the parse cache

**Goal.** Store the graph, keep its history, and refresh it cheaply.

**File.** `graph/index.py`.

```python
def full_index(ctx, *, session_id=None) -> IndexReport
def index_files(ctx, rel_paths: list[str], *, session_id=None) -> IndexReport   # incremental
def sync_with_git(ctx) -> IndexReport        # catch up when hooks did not run
```

`ctx` carries the worktree root, the branch, the config and the connection.

**Algorithm for both modes**

1. Collect the files: all `*.py` under the scope minus `exclude` (full), or the given paths (incremental).
2. For each file compute the sha1 of its bytes. If `files(path, branch).content_hash` is equal,
   skip the file (parse cache hit). A full index of an unchanged repo therefore parses nothing.
3. Parse the remaining files. Because edges of unchanged files can point into changed files, the
   resolver needs all ids: load the current node ids of the branch from the database and replace
   those of the re-parsed files.
4. If nothing changed, return without creating a snapshot.
5. Create one `snapshots` row (`kind`, `commit_sha`, `dirty`, `author`, `session_id`).
6. For each re-parsed file, compare each node's `content_hash` with the current version:
   - same hash: update `path`, `start_line`, `end_line` in place (the node only moved);
   - different hash: set `valid_to` on the old version, insert a new version;
   - node no longer in the file: set `valid_to`;
   - new node: insert `nodes` (if new) and a version.
7. Edges: close (`valid_to`) all current edges whose `source` is a node of a re-parsed file, then
   insert the newly resolved edges of those sources. Also re-resolve edges of other files that
   pointed to an `unresolved:` id or to a node that was just added or removed. Simplest correct
   way: re-resolve every file that has at least one edge to or from a changed node id.
8. Update `files`.
9. All of this in one transaction.

- A file deleted from disk closes all its nodes and edges and removes its `files` row.
- First index on a new branch: the branch has no rows, so everything is parsed once.
- `sync_with_git`: compare the stored hashes with the files on disk for every file under the
  scope (hash only, no parsing) and call `index_files` for the ones that differ. `es index`,
  `es check`, `es impact` and (sprint 2) `review_start` call this first, so the graph is correct
  even when a hook did not fire.

`IndexReport`: files seen, files parsed, cache hits, nodes added, modified, deleted, edges total,
unresolved edge count, id collisions, syntax errors, duration in ms, snapshot id.

**graph/export.py.** `export_graph(ctx, out_path)` writes the current graph of the branch in
node-link form:

```json
{
  "directed": true,
  "multigraph": true,
  "graph": {"repo": "<repo folder name>", "scope": ["apps/shop"], "base_commit": "<sha>", "id_scheme": "python-fqn-v1"},
  "nodes": [{"id": "...", "name": "...", "kind": "function", "path": "...", "start_line": 40, "end_line": 58, "external": false, "text": "..."}],
  "edges": [{"source": "...", "target": "...", "type": "calls", "key": 0, "path": "...", "line": 52}]
}
```

`name` equals `id`. `es index` writes it to `.es/vault/_graph/graph.json` and a small
`.es/vault/_graph/stats.json`.

**Tests**

- Full index, then a second full index: second run parses 0 files and creates no snapshot.
- Change the body of one function: exactly one node version is closed and one is added; other
  nodes of the file keep their versions.
- Add a blank line above a function: no new version, `start_line` updated.
- Delete a function that another file calls: the caller's edge now targets an `unresolved:` node.
- Add it back: the edge is resolved again.
- Delete a file: its nodes are closed.
- Index on a second branch in a linked worktree does not change the rows of the first branch.
- The exported JSON loads with `json.load` and has the four top-level keys.

### Step 7. Impact

**Goal.** The blast radius of a change.

**Files.** `graph/query.py`, `graph/impact.py`.

```python
def impact(ctx, targets: list[str] | None, hops: int = 2) -> ImpactResult
```

- A target is a repo-relative file path (all current nodes of that file), a node id, or `None`.
- `None` means the uncommitted changes: for every file from `changed_files(cwd)`, parse the version
  at `HEAD` in memory (`show_file`) and the version on disk, and take the nodes whose hash differs,
  plus added and deleted nodes.
- Walk `calls`, `imports` and `inherits` edges backwards from the changed nodes, up to `hops`
  (breadth first, each node once, shortest distance wins). `unresolved:` and external nodes are
  never part of the result.
- Also collect the direct callees of the changed nodes (one hop forward along `calls`), marked
  with `direction = "callee"`.
- Each result row: `node_id`, `distance` (0 for changed nodes), `direction` (`changed`, `caller`,
  `callee`), `via` (edge type), `flag` (effective level or `None`), `reason`, `path`, `start_line`.
- Order: flag level (red, orange, watch, none), then distance, then id.
- `ImpactResult` also carries `unresolved_out`: the number of unresolved call edges that leave
  the changed nodes, so the output can say that the picture may be incomplete.

**Effective flag.** A flag on a module or class applies to every node it contains. The effective
flag of a node is the strongest flag among the node and its `contains` ancestors. Put this in
`graph/query.py` as `effective_flag(ctx, node_id)`.

**Tests**

- `impact(["shop/pricing/rules.py"])` lists `get_offer` at distance 1 and the tests that call the rules.
- After changing `apply_pricing_rules` on disk without committing, `impact(None)` returns it at distance 0.
- A flag on class `PriceModel` is the effective flag of `PriceModel.predict`.
- Hops are respected.

### Step 8. Flags and hard rules

**Files.** `guard/flags.py`, `guard/rules.py`.

**Flags**

- `set_flag(ctx, node_id, level, reason, set_by)`, `remove_flag`, `list_flags`.
- The node id must exist in the current graph. Otherwise fail with a message that suggests close
  matches (`difflib.get_close_matches`).
- Only the CLI calls these. There is no hook and (later) no MCP tool that sets a flag.

**Rules of kind `path`**

`spec` JSON: `{"deny_write": ["glob", ...]}`. Globs are matched against the repo-relative POSIX
path with `fnmatch` semantics where `**` matches any number of path segments.

Built-in rules, inserted by the migration, `built_in = 1`, cannot be removed or deactivated:

| Id | Text | Check |
|---|---|---|
| `r-000` | Agents may not edit the brain folder | `deny_write: [".es/**"]` |
| `r-001` | Agents may not edit files outside the repository | paths that are not inside the worktree |

```python
def check_path(ctx, rel_path_or_abs: str) -> RuleHit | None   # first blocking rule, or None
def add_rule(ctx, text, check_kind, spec, severity="block") -> str
def remove_rule(ctx, rule_id)      # refuses built-in rules
```

Rules of kind `test` and `review` are stored now and evaluated in sprints 4 and 2.

**Tests.** `.es/brain.db` and `.es/vault/x.md` are denied. A path outside the repo is denied.
`shop/pricing/rules.py` is allowed. A custom rule `deny_write: ["**/migrations/**"]` works.
Built-in rules cannot be removed.

### Step 9. Skeleton vault and keyword index

**Goal.** A first vault without any model, and keyword search over code and notes.

**Files.** `vault/frontmatter.py`, `vault/skeleton.py`, `search/fts.py`.

**Vault layout** (create the folders, write only the files named below):

```text
.es/vault/
  00-Home.md
  10-Components/<package id>.md
  15-Symbols/<node id>.md
  90-Sessions/        (empty until sprint 2)
  95-Memory/          (empty until sprint 2)
  _graph/graph.json, stats.json
```

**Skeleton notes** hold only facts read from the code. No model is used.

- `00-Home.md`: repo name, scope, counts, the list of component notes as Obsidian links.
- One component note per package (a directory with Python files): its modules, its classes and
  functions with their `doc` line, the packages it imports, the packages that import it.
- Symbol notes for key symbols only: the 30 internal functions, methods and classes with the most
  callers (ties broken by id), plus every flagged node.

Frontmatter of a skeleton symbol note:

```yaml
---
schema: vault/v1
doc_id: <ULID-like id, stable across runs: sha1 of "symbol:" + node id, first 12 hex>
type: symbol
anchors:
  node_ids: [shop.pricing.rules.apply_pricing_rules]
  node_hashes: {shop.pricing.rules.apply_pricing_rules: "sha1:..."}
  base_commit: <sha>
summary: "<doc line, or empty>"
generated_by: es-skeleton
knowledge: {status: current, confidence: verified}
---
```

Body: signature line, docstring, a "Called by" list, a "Calls" list, a "Tested by" list (test
functions with a `calls` edge to the node; a test function is a function whose name starts with
`test_` in a file named `test_*.py` or `*_test.py`).

Rules:

- Record each written note in `docs` with `generated_by = 'es-skeleton'` and `generated_hash`
  (sha1 of the file as written).
- Before rewriting a note, compare the file on disk with `generated_hash`. If they differ, a
  person edited the note: never overwrite it. Report it as "kept (edited)".
- Write files atomically (temporary file in the same folder, then `os.replace`).

**Keyword index**

- `rebuild_chunks(ctx)`: one `chunks` row of kind `code` per current internal node version (text =
  node id, a newline, the node text; split nodes above 800 tokens into parts of about 600 tokens
  on line boundaries), and one row of kind `note` per vault note (text without frontmatter).
  Rows are replaced only when `content_hash` changed.
- `search(ctx, query, k=8, kinds=None) -> list[Hit]`: turn the query into an FTS5 query by
  splitting on non-word characters, also splitting `snake_case` and `CamelCase` identifiers into
  their parts, quoting each term and joining with `OR`. Rank with `bm25(fts_chunks)`. Group hits
  by node, keep the best score per node. A hit has `node_id`, `kind`, `path`, `start_line`,
  `summary` (the `doc` line or the note summary) and `score`.

**Tests.** Skeleton notes exist for the top symbols. An edited note is not overwritten on the next
run. `search("offer price floor")` returns `shop.pricing.rules._segment_floor` or
`apply_pricing_rules` in the top 3. A query made only of punctuation returns an empty list and
does not raise.

### Step 10. CLI

**File.** `cli.py`. Every command resolves the brain with `paths.brain_dir`, fails with a clear
message when no brain exists ("run es init first"), and returns exit code 0 on success, 1 on a
failed check, 2 on usage errors.

| Command | Behavior |
|---|---|
| `es init [--scope PATH]... [--force]` | Preflight (inside a git repo; Python version; `git` available). Create `.es/` (mode 0700), `config.toml`, the database; add `.es/` to the exclude file; full index; skeleton vault; chunks; export the graph. Print the `IndexReport`, the time per stage, and the next commands. Running it again refreshes everything and never overwrites edited notes. `--scope` defaults to `.` |
| `es status` | Scope, branch, snapshot count, nodes by kind, edges by type, unresolved edges, syntax errors, notes (skeleton, edited), chunks, flags, rules, number of hook errors in the last 7 days |
| `es index [--rebuild]` | `sync_with_git`, refresh skeleton notes and chunks. `--rebuild` clears `files`, then runs a full index |
| `es impact [TARGET] [--hops N] [--json]` | Step 7. Human output: one line per node with flag, distance and path |
| `es why TARGET` | For a node: kind, path and lines, `doc`, effective flag and reason, callers, callees, tests, link to its note if one exists. For a file: the same for each node, short form |
| `es history [TARGET] [--limit N]` | Versions of a node (or of all nodes in a file, or the last snapshots of the project): snapshot id, date, commit, author, session, change kind |
| `es flag [NODE] [LEVEL] [--reason TEXT]` | No arguments: list flags. With a node and `red`, `orange`, `watch`: set (reason required). Level `none`: remove |
| `es rule add --kind path --deny GLOB... --text TEXT` | Add a path rule |
| `es rule list`, `es rule remove ID` | |
| `es check [TARGET] [--staged] [--json]` | Step 12 |
| `es setup claude` | Step 11 |
| `es cc [ARGS]...` | Step 11 |

Commands that later sprints add (`approve`, `lesson`, `mistake`, `handoff`, `mem`, `report`,
`bench`, `embed`, `setup codex`, `cx`, `backup`, `purge`) must not exist yet.

**Tests.** One `CliRunner` test per command on the fixture repo. `es init` twice. `es init` outside
a git repo fails with exit code 2 and a clear message. After `es init`, `git status --porcelain`
in the fixture repo is empty.

### Step 11. Claude Code gates

**Goal.** Pre-edit and post-edit hooks for Claude Code, attached without touching any tracked file.

**Files.** `guard/gates.py`, `hooks/main.py`, `hooks/claude.py`, `adapters/claude_setup.py`.

**11.1 Core gates (no knowledge of any client)**

```python
@dataclass
class EditRequest:
    session_id: str
    provider: str            # 'claude'
    cwd: Path
    file_path: str           # absolute or relative, as the client sent it
    old_text: str | None     # the text that will be replaced, when the client provides it
    can_ask: bool            # True when the client can show a permission prompt

@dataclass
class GateDecision:
    action: str              # 'allow' | 'ask' | 'deny'
    reason: str | None       # shown to the developer (ask) or to the agent (deny)
    context: str | None      # text added to the agent's context
    node_ids: list[str]

def pre_edit(ctx, req: EditRequest) -> GateDecision
def post_edit(ctx, req: EditRequest) -> GateDecision      # action is always 'allow'
```

`pre_edit`:

1. Upsert the `sessions` row (`last_seen_at`).
2. `check_path`. A hit returns `deny` with `"<rule id>: <rule text>"`.
3. If the file is not a `.py` file inside the scope: `allow`, no context.
4. Find the touched nodes. If `old_text` is given and occurs exactly once in the file on disk,
   take the innermost nodes whose line range overlaps the lines of that occurrence. Otherwise
   (a full overwrite, a missing or repeated `old_text`, a new file) take all nodes of the file.
5. Direct flags: the effective flags of the touched nodes. Indirect flags: the effective flags of
   their direct callers and direct callees (one hop).
6. Decide:

| Situation | Action | Reason or context |
|---|---|---|
| A touched node is red | `ask` if `can_ask`, else `deny` | `Red flag on <node>: <reason>.` When denying, append `Ask the developer. They can allow one edit with: es approve <node>` |
| A direct caller or callee is red | same as above | `This edit affects red-flagged <node>: <reason>.` |
| A touched node is orange | `allow` | context: the card of that node |
| A direct caller or callee is orange | `allow` | context: one line `Note: <node> is flagged orange (<reason>) and depends on this code.` |
| Watch, or no flag | `allow` | no context |

7. Cards in this sprint are structural only (sprint 2 replaces the builder):

```text
[node] <id> (<kind>, <n> lines)
flag: <level> (<reason>)
does: <doc line>
callers: <count>, flagged: <id> [<level>], ...
tests: <test node ids, at most 3>
```

8. A card is added only when `session_cards` has no row for `(session_id, node_id)` with the same
   card hash. Total context per call is cut at `cards.hook_budget_tokens`.
9. Write one `hook_log` row with the duration.

`post_edit`:

1. `index_files` for the edited file, with `session_id`.
2. For every node that the report lists as added, modified or deleted, insert a `session_changes` row.
3. Compute `impact` for the changed nodes with `hops = 1`. If any affected node has an effective
   flag, return context of at most 300 tokens:

```text
Changed: <node ids>.
Flagged code that depends on this change: <id> [red: <reason>], <id> [orange: <reason>].
Check these before you continue.
```

4. Otherwise no context. Write the `hook_log` row.

**11.2 Hook entry point.** `es-hook <provider> <event>` with events `pre-edit` and `post-edit` in
this sprint.

- Read one JSON object from stdin.
- Fast exit: when `paths.brain_exists(cwd)` is false, exit 0 with no output before importing
  anything else. A session in a repository without a brain must not be slowed down.
- Wrap everything in one `try`. On any exception: append the traceback to
  `.es/logs/hook-errors.log`, write a `hook_log` row with `error` when possible, exit 0 with no output.
- When the environment variable `ES_HOOK_DEBUG=1` is set, also write the raw payload to
  `.es/logs/payloads/<event>-<timestamp>.json`. Use this once to check the real payload shapes.

**11.3 Claude Code adapter (`hooks/claude.py`).** Checked against the Claude Code hooks reference
on 2026-12-06 (https://code.claude.com/docs/en/hooks). Check it again before coding.

Input fields used: `session_id`, `cwd`, `hook_event_name`, `tool_name`, `tool_input`.
For `Write`, `tool_input` has `file_path` (absolute) and `content`. For `Edit` it has `file_path`,
`old_string`, `new_string`, `replace_all`. Map `old_string` to `EditRequest.old_text` when
`replace_all` is false.

Output for the pre-edit gate:

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse",
  "permissionDecision": "deny",
  "permissionDecisionReason": "Red flag on shop.api.routes.get_offer: public offer endpoint."}}
```

- `deny` stops the tool call and shows the reason to the agent.
- `ask` shows the client's permission prompt to the developer, with the reason in it. Use it for
  red flags. `can_ask` is true for Claude Code.
- For `allow`, do not send `permissionDecision` at all. Sending `"allow"` would skip the normal
  permission prompt of the client, which the brain must never do. Send only the context:

```json
{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "<cards>"}}
```

- With nothing to say, print nothing and exit 0.

Output for the post-edit gate:

```json
{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "<impact note>"}}
```

Claude Code caps `additionalContext` at 10,000 characters. Output above the cap is replaced by a
file path and a 2,000 character preview. Enforce a hard cap of 9,500 characters in the adapter.

**11.4 Attaching the hooks.** `es setup claude` writes `.es/adapters/claude/settings.json`:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "Edit|Write|MultiEdit|NotebookEdit",
       "hooks": [{"type": "command", "command": "<absolute path of es-hook> claude pre-edit", "timeout": 10}]}
    ],
    "PostToolUse": [
      {"matcher": "Edit|Write|MultiEdit|NotebookEdit",
       "hooks": [{"type": "command", "command": "<absolute path of es-hook> claude post-edit", "timeout": 20}]}
    ]
  }
}
```

- Use the absolute path of the installed `es-hook` script (`shutil.which("es-hook")`, falling back
  to the `bin` folder next to `sys.executable`), because the hook environment may not have the
  same `PATH`. Quote the path when it contains spaces.
- Timeouts are in seconds.
- Also write `.es/adapters/instructions.md` with the standing instructions (short version for
  this sprint): flags and hard rules are set by the developer; do not edit files under `.es/`;
  when a hook adds a node card, read it before editing.

`es cc [ARGS]...` runs `es setup claude` if the files are missing, then replaces the process
(`os.execvp`) with:

```text
claude --settings <abs path>/.es/adapters/claude/settings.json \
       --append-system-prompt-file <abs path>/.es/adapters/instructions.md  ARGS...
```

Both flags exist in the Claude Code CLI reference (checked 2026-12-06). `--settings` merges with
the developer's own settings files. Nothing is written to `.claude/`, so a plain `claude` session
in the same repository runs without the brain. If `claude` is not on `PATH`, print a clear message.

**Tests**

- Unit tests for `pre_edit` on the fixture: red direct (ask), red direct with `can_ask=False`
  (deny with the `es approve` hint), red through a caller, orange direct (card in context), orange
  indirect (one line), no flag (no context), `.es/` path (deny by `r-000`), path outside the repo
  (deny by `r-001`), non-Python file (allow).
- A flag on `get_offer` plus an `Edit` whose `old_string` lies inside `health` in the same file:
  no stop, because only `health` is touched and `health` neither calls nor is called by `get_offer`.
- The same card is not sent twice in one session.
- `post_edit` after changing a function on disk records the change and returns the impact note
  when a flagged caller exists.
- Adapter tests with recorded JSON payloads for `Write` and `Edit`: the printed JSON has exactly
  the shapes above. For `allow` there is no `permissionDecision` key.
- End to end: run the `es-hook` script as a subprocess with a payload on stdin, in the fixture
  repo and in a folder without a brain (must print nothing and exit 0).
- An exception inside the gate (simulate by corrupting the database path) exits 0 with no output
  and writes to `hook-errors.log`.

### Step 12. `es check` and the pre-commit gate

**File.** `guard/check.py`.

`es check [TARGET] [--staged] [--json]` runs, on the whole scope, a file, a node, or the staged files:

| Check | Fails when |
|---|---|
| Brain folder not committed | Any staged path starts with `.es/` |
| Path rules | A staged or changed file matches a blocking path rule |
| Red flags | A changed node (step 7, uncommitted or staged) is red, or has a red direct caller or callee. Reported as a warning with exit code 0 unless `--strict` is given, because the developer already approved the edit at the gate |
| Graph freshness | `sync_with_git` had to re-index files (informational) |
| Syntax errors | A changed file cannot be parsed (warning) |

`--staged` uses `staged_files`. Exit code 1 when a blocking check fails.

Pre-commit hook: `es check --install-hook` writes `<git common dir>/hooks/pre-commit` (mode 0755)
with one line that runs `es check --staged`. It must refuse to overwrite an existing hook file and
must not touch the repository when `git config core.hooksPath` is set (print the line the
developer can add to their own hook instead). The hooks folder is not tracked by git.

**Tests.** Staging a file from `.es/` with `git add -f` makes `es check --staged` fail. An
existing pre-commit hook is not overwritten.

### Step 13. Measure and document

1. `scripts/bench_hook.py`: calls the `es-hook` script 200 times as a subprocess with a recorded
   pre-edit payload against the fixture brain and prints the median and the 95th percentile.
   If the 95th percentile is above 200 ms, run `python -X importtime` on the entry point, remove
   the slow imports, and try again. Record the final numbers in `docs/DECISIONS.md`.
2. Print stage timings in `es init` (graph, skeleton, chunks).
3. `README.md`: what the tool is, install with `uv tool install .` (or `uv pip install -e .`),
   the five commands from section 1, where data lives, how to remove it (`rm -rf .es` and the
   line in `.git/info/exclude`).

### Step 14. Acceptance run on the test project

Follow the rules of section 5. Record the results in `docs/test-runs/sprint-1.md`.

1. In the test project, on the test branch: `es init --scope .`. Record files seen and parsed,
   syntax errors, nodes by kind, edges by type, the share of `calls` edges that are unresolved,
   id collisions, and the seconds per stage.
2. Run `es init` again: it must parse 0 files.
3. `git status --porcelain` is the same as before the run. `.es/` is listed in
   `.git/info/exclude`. `.gitignore` is unchanged.
4. Graph spot check. Pick five functions of different kinds: a route handler, a service function,
   a method, a helper with many callers, a test function. For each, compare the callers and
   callees from `es why` with what the source shows (read the file, search for the name). Record
   correct, missing and wrong edges. A wrong edge, one that points to the wrong node, is a bug:
   fix the resolver and add a fixture case. A missing edge that falls under a known limit
   (dynamic calls, star imports) is only counted.
5. List the 20 most frequent `unresolved:` expressions. For each decide: known limit, or
   resolvable by the rules of step 5. Fix the second kind and add fixture cases.
6. Vault check. Read `00-Home.md`, three component notes and three symbol notes: links resolve
   and the listed callers and tests match the code.
7. `es impact` on a file with many callers, `es history` on one node, and the exported
   `graph.json`: it loads, and its node count equals the count in `es status`.
8. Gates, automated part. Flag one route handler red and one service function orange. Build
   pre-edit payloads for real files of the test project (the real absolute path, an `old_string`
   taken from inside the flagged function) and feed them to the `es-hook` script: red returns
   `ask` with the reason, orange returns a card, a path under `.es/` returns `deny`, an edit in an
   unrelated function of the same file returns nothing.
9. Gates, interactive part, done by the developer: start `es cc` in the test project, ask the
   agent to change the red-flagged function, and confirm that the permission prompt appears with
   the reason. Decline the edit. Ask for a small change to the orange function and ask the agent
   what it was told about the node. Undo the edit with `git restore`.
10. Hook latency on the test project: run the benchmark script against it (200 calls) and record
    the median and the 95th percentile.
11. For the developer: open `.es/vault` in Obsidian and look at the graph view.

Fix what the run shows, then repeat it until the criteria in section 7 hold.

## 7. Acceptance criteria for sprint 1

- [ ] `es init --scope apps/shop` on the fixture finishes, and `es status` reports node, edge and note counts.
- [ ] After `es init`, `git status --porcelain` is empty, and no tracked file changed.
- [ ] The second `es init` or `es index` parses 0 files.
- [ ] All graph assertions of step 5 pass.
- [ ] An edit request that touches a red-flagged node returns `ask` for Claude Code.
- [ ] An edit under `.es/` is denied.
- [ ] `es-hook` in a repository without a brain prints nothing and exits 0.
- [ ] Hook latency is measured and recorded. Target: 95th percentile under 200 ms.
- [ ] CI is green on macOS and Linux.
- [ ] The acceptance run on the test project is recorded in `docs/test-runs/sprint-1.md`: the
      index finishes, the spot check shows no wrong edge, `git status` in the test project is
      unchanged, and the developer confirmed the permission prompt on a red flag.

## 8. Out of scope for sprint 1

MCP server, node cards with memories and mistakes, sessions review, handoff, mistakes, lessons,
skills, Codex (sprint 2). Embeddings, vector search, benchmark, vault sync, stale detection,
enrichment (sprint 3). Test rules, report, backup, purge (sprint 4). The graphical UI, the nightly
dream, languages other than Python and team sharing are not part of the first version at all.
