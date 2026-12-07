# Guardrail design: session-end review and mistake log

The guardrail finds the nodes affected by every change that Claude Code or Codex makes, has the agent verify its own work at the end of the session, and writes every mistake to a shared record. The eval is built from these mistake records.

This document is the design note for the guardrail and the eval of EsWorkflow. The current technical details are in the product spec and the sprint documents. Where they disagree, the sprint document wins.

## Design decisions

Three decisions keep the eval from being misleading.

1. **A hook enforces the review, not an instruction.** If code changed and no review record exists, the Stop hook does not let the session end. In Claude Code, a Stop hook can block the end of the session and make Claude continue. To prevent an endless loop, the hook checks `stop_hook_active` ([Claude Code hooks](https://code.claude.com/docs/en/hooks)). In Codex, a Stop hook can also continue the session with a block decision, and a PreToolUse hook can deny an `apply_patch` edit. The last gate does not depend on any hook: `es check --staged` inside `git pre-commit`.
2. **Every mistake record says who caught the mistake.** An agent writes down only the mistakes it notices. If only those are counted, the agent that cannot see its own mistakes gets the best score. The `detected_by` field takes these values: `self`, `check` (a test or a rule), `reviewer` (another pane or the other provider), `user` (a correction or a revert), `ci`.
3. **`past-mistakes.md` is an output, not a source.** Mistakes live in SQLite, the file is generated from there, and agents add entries only through MCP. This way two agents never write to the same file at the same time. The agent does not receive the whole file. It receives at most three records that are similar to the current change.

## Session-end flow

The flow consists of four MCP calls and works the same way in both providers.

1. **`review_start()`**: The brain derives the changed nodes from the difference between the last snapshot and `git diff`. Detection does not depend on a hook. The returned packet contains the changed nodes, the affected nodes one to two hops away, the invariants and flags in their notes, the related tests, and similar past mistakes.
2. **The agent verifies**: It runs the listed tests and decides for each invariant: `holds`, `violated` or `cannot_tell`.
3. **`review_submit(items, skipped, mistakes)`**: The results are stored. Items marked `cannot_tell` and the `skipped` items go to the open questions of the handoff. This call also updates the vectors and the vault notes.
4. **`mistake_log(...)`**: Can also be called in the middle of a session.

Vector similarity does two jobs: it finds past mistakes that are similar to the change, and it brings up the notes about the changed code. It does not prove correctness. Tests and the invariant check do that.

## Mistake log and self-healing

When the same mistake is seen for the third time, it turns into a rule proposal. This is the self-healing part of the system.

Every mistake record has these fields:

- `kind`: `missed_caller`, `broke_invariant`, `wrong_assumption`, `skipped_test`, `scope_creep`, `other`
- `severity`
- `detected_by`: `self`, `check`, `reviewer`, `user`, `ci`
- `provider`
- `node_ids`
- what happened and how it was fixed

Similar mistakes merge under one **lesson**, and its counter goes up. When the same lesson is seen for the third time, the brain turns it into a proposal for a check or a hard rule. The proposal enters the gate only after a person approves it.

## Eval metrics

The number to watch is the escaped mistake rate. The other three metrics help to interpret it.

| Metric | How it is computed | What it says |
| --- | --- | --- |
| Escaped mistake rate | Mistakes found by `user`, `reviewer` or `ci` after the session ended | What the guardrail really missed |
| Mistakes per 100 changed nodes | All mistakes / number of changed nodes, by provider and by `kind` | The base error rate |
| Self-catch rate | `self` records / all mistakes | How reliable the self-review is |
| Repeat rate | Mistakes that fall under an existing lesson / all mistakes | Falls over time if self-healing works |

In the first weeks the number of sessions is small, so the rates are noisy. A trend needs a few weeks.

## Effect on the build plan

The review loop and the mistake log enter week 2, and the MCP server grows to eleven tools.

- **Tools:** `session_close` is removed. `review_start`, `review_submit` and `mistake_log` are added, and `mistake_get` is added to read a mistake record by id. Eleven tools in total.
- **Schema:** The tables `reviews`, `mistakes` and `lessons` are added. The `chunks` table gets the kind `mistake`.
- **Skill:** A fourth skill, `brain-review`: "If code changed, call `review_start` before you finish, verify every item, write everything you skipped or got wrong in `mistakes`, then call `review_submit`."
- **Phases:** Finding similar mistakes by vector is in week 3. Until then, matching is done by node overlap. Week 4 turns into the eval report.
