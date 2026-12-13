"""The hook path must stay small: standard library and stdlib-only esworkflow modules."""

import json
import subprocess
import sys

from esworkflow.guard.flags import set_flag

FORBIDDEN = ("click", "yaml", "tomli_w", "mcp", "httpx", "sqlite_vec", "tree_sitter")

SNIPPET = """
import io, json, sys
from esworkflow.hooks import main
payload = sys.stdin.read()
for event in ("session-start", "pre-edit", "post-edit", "stop", "pre-compact", "session-end"):
    main.run(["claude", event], payload)
bad = [m for m in {forbidden!r} if m in sys.modules]
print(json.dumps(bad))
"""


def test_hook_does_not_import_heavy_modules(brain):
    set_flag(brain.ctx, "shop.pricing.rules.apply_pricing_rules", "orange", "x", "cli")
    path = brain.repo / "apps/shop/shop/pricing/rules.py"
    payload = json.dumps(
        {
            "session_id": "imports",
            "cwd": str(brain.repo),
            "tool_name": "Edit",
            "tool_input": {
                "file_path": str(path),
                "old_string": "    floor = _segment_floor(segment)",
                "replace_all": False,
            },
        }
    )
    result = subprocess.run(
        [sys.executable, "-c", SNIPPET.format(forbidden=FORBIDDEN)],
        input=payload,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == []
    rows = brain.db.execute(
        "SELECT event, error FROM hook_log WHERE session_id='imports' ORDER BY id"
    )
    events = [(r["event"], r["error"]) for r in rows]
    assert events == [
        (e, None)
        for e in ("session-start", "pre-edit", "post-edit", "stop", "pre-compact", "session-end")
    ]
