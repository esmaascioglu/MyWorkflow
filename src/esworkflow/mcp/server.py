"""The brain MCP server, `es-mcp`, over stdio.

Uses the MCP Python SDK v2 (`mcp.server.MCPServer`). Nothing is printed to stdout except the
protocol; logs go to `.es/logs/mcp.log`. The tool logic lives in `esworkflow.mcp.tools`.
"""

from __future__ import annotations

from typing import Any

from mcp.server import MCPServer

from esworkflow.mcp import tools
from esworkflow.review.review import SUBMIT_SHAPE

mcp = MCPServer(
    "brain",
    instructions=(
        "The brain of this repository: code graph, flags, node cards, memory, handoff and the "
        "session review. Flags and hard rules are set by the developer only."
    ),
)


@mcp.tool()
def locate(query: str, k: int = 8) -> dict[str, Any]:
    """Find the code nodes and notes that best match a question or keywords."""
    return tools.call("locate", query=query, k=k)


@mcp.tool()
def node_card(target: str, detail: str = "full") -> dict[str, Any]:
    """Read the node card (flag, invariants, callers, mistakes, memories, tests) of a node id or
    a file path before you edit it."""
    return tools.call("node_card", target=target, detail=detail)


@mcp.tool()
def impact(target: str | None = None, hops: int = 2) -> dict[str, Any]:
    """List the callers and callees affected by a file or node, or by the uncommitted changes
    when target is empty."""
    return tools.call("impact", target=target, hops=hops)


@mcp.tool()
def history(target: str, limit: int = 10) -> dict[str, Any]:
    """Show the recorded versions of a node or of the nodes in a file."""
    return tools.call("history", target=target, limit=limit)


@mcp.tool()
def mistake_get(ids: list[str]) -> dict[str, Any]:
    """Read full mistake records (at most 10 ids such as m-0001) listed on a node card."""
    return tools.call("mistake_get", ids=ids)


@mcp.tool()
def handoff_read() -> dict[str, Any]:
    """Read the handoff the previous session left; call it at the start of a session."""
    return tools.call("handoff_read")


@mcp.tool()
def handoff_write(
    goal: str,
    done: list[str] | None = None,
    in_progress: str = "",
    next: list[str] | None = None,  # noqa: A002 - field name of the handoff
    decisions: list[str] | None = None,
    open_questions: list[str] | None = None,
    resume_cmd: str = "",
) -> dict[str, Any]:
    """Write the handoff for the next session (at most 150 words in total) at the end of a
    session or before compaction."""
    return tools.call(
        "handoff_write",
        goal=goal,
        done=done,
        in_progress=in_progress,
        next=next,
        decisions=decisions,
        open_questions=open_questions,
        resume_cmd=resume_cmd,
    )


@mcp.tool()
def note_add(text: str, kind: str, node_ids: list[str] | None = None) -> dict[str, Any]:
    """Record one durable fact about the code or the developer's intent; kind is stated (the
    developer said it) or inferred (you concluded it)."""
    return tools.call("note_add", text=text, kind=kind, node_ids=node_ids)


@mcp.tool()
def mistake_log(
    kind: str,
    what: str,
    fix: str = "",
    node_ids: list[str] | None = None,
    severity: str = "medium",
) -> dict[str, Any]:
    """Log a mistake you made (kind: missed_caller, broke_invariant, wrong_assumption,
    skipped_test, scope_creep or other); logging mistakes is expected, not penalized."""
    return tools.call(
        "mistake_log", kind=kind, what=what, fix=fix, node_ids=node_ids, severity=severity
    )


@mcp.tool()
def review_start() -> dict[str, Any]:
    """Start the end-of-session review: get the changed and affected nodes, invariants,
    required tests (hard rules), tests and similar past mistakes to verify."""
    return tools.call("review_start")


@mcp.tool(description="Submit the end-of-session review: " + SUBMIT_SHAPE + ".")
def review_submit(
    items: list[dict[str, Any]] | None = None,
    tests_run: list[dict[str, Any]] | None = None,
    skipped: list[str] | None = None,
    mistakes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return tools.call(
        "review_submit", items=items, tests_run=tests_run, skipped=skipped, mistakes=mistakes
    )


def _start_embed_servers() -> None:
    """Start the configured local embedding servers that are down, so `locate` has vectors in
    this session. Runs in a thread: the MCP handshake never waits for it. Never raises."""
    try:
        from esworkflow.brain import open_ctx
        from esworkflow.embed.server import ensure_running

        ctx = open_ctx(tools._cwd())
    except Exception:  # noqa: BLE001 - no brain or an unreadable config: nothing to start
        return
    tools._setup_log(ctx.brain)  # no tool call has opened mcp.log yet
    try:
        for line in ensure_running(ctx, wait_seconds=120):
            tools.log.info("embedding server: %s", line)
    finally:
        ctx.close()


def main() -> None:
    import threading

    threading.Thread(target=_start_embed_servers, name="embed-start", daemon=True).start()
    mcp.run()


if __name__ == "__main__":
    main()
