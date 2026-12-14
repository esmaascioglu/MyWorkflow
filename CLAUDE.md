# EsWorkflow

A local "brain" for coding agents: a code graph, a vault of notes and edit gates for Claude Code
(and later Codex), stored in one SQLite file under `<main worktree>/.es/`.

Build plan and step-by-step tasks: `docs/sprints/` (sprint-1.md ... sprint-5.md). Product spec:
`docs/product-spec.md`. Design choices not covered by the sprints go in `docs/DECISIONS.md`.

## Commands

```text
uv sync                 # install the package and dev tools
uv run pytest           # tests
uv run ruff check .     # lint
uv run ruff format .    # format
```

Run `uv run pytest` and `uv run ruff check .` before every commit. Commit messages per sprint step:
`sprintN/stepNN: <short title>`.

## Product rules that apply to every sprint

These rules come from the product spec.

**Product**

- EsWorkflow is a personal, project-agnostic developer tool. It is not tied to any employer,
  repository or hardware. The unit-test fixture uses the invented project `shop`. From sprint 5 on,
  the acceptance runs use public open-source projects cloned at pinned commits (see the test
  project rules below).
- It runs on macOS (arm64 and x86_64) and Linux. No code path may depend on one operating system,
  one CPU or a GPU. Use `pathlib` for paths. The only external program the core may call is `git`.
  The one exception: the embedding server `start_command` the developer sets in `.es/config.toml`
  (see DECISIONS.md).
- Python 3.11 or newer. It indexes Python and, with the optional `typescript` extra, TypeScript
  and JavaScript. Further languages are added as language adapters (`docs/adding-a-language.md`).

**Safety**

- Never import or execute code from the repository that is being indexed. Parse source files as
  text only: Python with the standard library `ast` module, other languages with tree-sitter from
  an optional extra. Configuration files such as `tsconfig.json` are read as data. Never run a
  compiler, type checker, package manager or language server of the indexed repository.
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
  hook path. `tree_sitter` and the grammar modules may be imported on the hook path only when the
  edited file belongs to a non-Python language, and only from inside `esworkflow.graph.lang`. A
  Python edit never imports them.


## Test project rules (acceptance runs)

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
11. Sprint 5 adds a second test project for TypeScript. Its path comes from
    `ES_TEST_PROJECT_TS`. It is a clone of a public project at a pinned commit (sprint 5,
    section 8). Rules 1 to 10 apply to it, except rule 6: it has no virtual environment, and its
    dependencies are never installed, so `node_modules` does not exist there.
12. From sprint 5 on, the Python test project is also a public project cloned at a pinned commit
    (Sphinx, sprint 5 section 8), chosen by the developer's request, instead of the developer's own
    project. Rules 1 to 10 apply, with these differences: there is no virtual environment and its
    dependencies are never installed; its test suite is not run; and because both projects are
    public, `docs/test-runs/sprint-N.md` may name them, their commits and their code.

