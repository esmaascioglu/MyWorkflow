# Measuring EsWorkflow: the baseline protocol

This folder holds the measurements that show whether the brain helps: weekly reports, targets,
and a small controlled test. `es report` prints counts and rates only, no code names, so its
output can be kept here. Notes that name code of a project stay in that project's
`.es/logs/`.

Commands below run inside the measured project. `ES_REPO` stands for this repository's checkout,
so reports land here: `export ES_REPO=~/Projects/MyWorkflow`.

## Weekly routine

1. Work as usual through `es cc` and `es cx`, in the test project and in daily work.
2. When you find a mistake that the agent did not report, log it at once:

   ```sh
   es mistake add --kind <kind> --what "<what happened>" --node <id> --detected-by user
   ```

   Kinds: `missed_caller`, `broke_invariant`, `wrong_assumption`, `skipped_test`, `scope_creep`,
   `other`. Reverts and corrections count. Without this, the escaped mistake rate is
   meaningless.
3. After resuming from a handoff, rate it: `es handoff rate good` or `es handoff rate bad`.
4. Once a week:

   ```sh
   es report --weeks 1 --out "$ES_REPO/docs/eval/$(date +%F).md"
   es lesson list        # then es lesson accept <id> [--as test --command ...] or es lesson reject <id>
   ```

5. After two weeks run `es report --set-baseline`, and write targets for the escaped mistake
   rate, the stop approval rate and the hook latency into [targets.md](targets.md).

## Controlled test

- [tasks.md](tasks.md): ten past tasks, each with a starting commit and how to tell it is done.
- Each task is run twice from the same commit, in fresh worktrees: once with the brain
  (`es cc`), once without (`claude`).

  ```sh
  git worktree add ../task-01-brain <commit>   && cd ../task-01-brain   && es cc
  git worktree add ../task-01-plain <commit>   && cd ../task-01-plain   && claude
  ```

  Linked worktrees share the brain of the main worktree. The plain run does not load it: plain
  `claude` reads no settings from `.es/`, and the user-level `brain-*` skills apply only where
  the `brain` MCP server is attached. Finish both runs of a task before you log the mistakes
  found by reviewing them, so the brain run cannot learn from the review of the plain run.
- Record each run in [results.md](results.md): mistakes found by reviewing the result (log them
  with `--detected-by reviewer`), the number of tool calls and tokens as the client reports them,
  and whether the task was done.
- Ten tasks are a small sample. State the numbers as observations, not as proof.

## What to tune first

| Observation | Change |
|---|---|
| Stop approval rate near 1 | Fewer red flags, more orange ones |
| Card use low | Lower `cards.max_tokens`, or stop sending cards for watch-level nodes |
| Context added near the session budget | Lower `cards.hook_budget_tokens` |
| Self-catch rate low and escaped rate high | Add test rules for the nodes with the most mistakes |
| Repeat rate not falling | Review lessons, accept the useful ones as rules |

Change one thing at a time, and note the date and the change in the next weekly report, so a
change in the numbers can be traced to it.
