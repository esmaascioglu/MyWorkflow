"""Sprint 5 step 9: the edit gates and both clients on TypeScript and JavaScript files."""

import json
import sys
from pathlib import Path

import pytest

from esworkflow.guard import approvals
from esworkflow.guard.flags import set_flag
from esworkflow.hooks.main import run

FIX = Path(__file__).resolve().parents[1] / "fixtures"
ADD = "src.cart.cart.Cart.add"


def claude_payload(repo: Path, name: str, session: str | None = None) -> str:
    data = json.loads((FIX / "payloads" / name).read_text().replace("{repo}", str(repo)))
    if session:
        data["session_id"] = session
    return json.dumps(data)


def codex_payload(repo: Path, patch_name: str, session: str = "codex-ts-1", event="pre") -> str:
    data = json.loads((FIX / "payloads" / "codex-pre-edit-ts.json").read_text())
    data["cwd"] = str(repo)
    data["session_id"] = session
    data["tool_input"]["command"] = (FIX / "patches" / patch_name).read_text()
    if event == "post":
        data["hook_event_name"] = "PostToolUse"
    return json.dumps(data)


def test_codex_patch_on_ts_tsx_and_js_paths():
    from esworkflow.hooks import codex

    files = codex.parse_patch((FIX / "patches" / "ts.patch").read_text())
    assert [(f.path, f.action) for f in files] == [
        ("apps/shop-web/src/cart/cart.ts", "update"),
        ("apps/shop-web/src/ui/Total.tsx", "add"),
        ("apps/shop-web/src/api/client.js", "delete"),
    ]
    assert files[0].hunks[0].old_text.splitlines()[1] == "    this.items.push(cents);"


def test_red_flag_claude_asks_codex_denies_one_approval_passes_once(shop_web_brain):
    b = shop_web_brain
    set_flag(b.ctx, ADD, "red", "the cart contract", "cli")

    out = json.loads(run(["claude", "pre-edit"], claude_payload(b.repo, "claude-pre-edit-ts.json")))
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "ask"
    assert spec["permissionDecisionReason"].startswith(f"Red flag on {ADD}: the cart contract.")

    denied = json.loads(run(["codex", "pre-edit"], codex_payload(b.repo, "ts.patch")))
    reason = denied["hookSpecificOutput"]["permissionDecisionReason"]
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert f"es approve {ADD}" in reason

    approvals.grant(b.ctx, ADD)
    allowed = json.loads(run(["codex", "pre-edit"], codex_payload(b.repo, "ts.patch")))
    assert "permissionDecision" not in allowed["hookSpecificOutput"]
    context = allowed["hookSpecificOutput"]["additionalContext"]
    assert context.startswith(f"[node] {ADD} (method, typescript, 4 lines)")
    again = json.loads(run(["codex", "pre-edit"], codex_payload(b.repo, "ts.patch")))
    assert again["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_an_unflagged_ts_edit_passes(shop_web_brain):
    b = shop_web_brain
    set_flag(b.ctx, ADD, "red", "the cart contract", "cli")
    assert run(["codex", "pre-edit"], codex_payload(b.repo, "ts-safe.patch")) is None


def test_pre_edit_never_imports_tree_sitter(shop_web_brain):
    """Touched nodes come from the database: no parser in the pre-edit hook."""
    import subprocess

    b = shop_web_brain
    set_flag(b.ctx, ADD, "red", "the cart contract", "cli")
    code = (
        "import sys, json\n"
        "from esworkflow.hooks.main import run\n"
        "out = run(['claude', 'pre-edit'], sys.stdin.read())\n"
        "assert json.loads(out)['hookSpecificOutput']['permissionDecision'] == 'ask'\n"
        "assert 'tree_sitter' not in sys.modules, 'tree_sitter imported'\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        input=claude_payload(b.repo, "claude-pre-edit-ts.json"),
        capture_output=True,
        text=True,
        cwd=b.repo,
    )
    assert result.returncode == 0, result.stderr


def test_post_edit_names_a_flagged_caller_in_another_ts_file(shop_web_brain):
    b = shop_web_brain
    set_flag(b.ctx, "src.cart.cart.Cart.total", "orange", "checkout total", "cli")
    path = b.repo / "apps/shop-web/src/cart/total.ts"
    path.write_text(path.read_text().replace("reduce(sum, 0);", "reduce(sum, 0) + 0;"))
    out = json.loads(
        run(["claude", "post-edit"], claude_payload(b.repo, "claude-post-edit-ts.json"))
    )
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "src.cart.total.cartTotal" in context
    assert "src.cart.cart.Cart.total [orange" in context


def test_card_shows_language_and_source_kind(shop_web_brain):
    from esworkflow.cards.cache import get_with_status

    b = shop_web_brain
    assert get_with_status(b.ctx, "src.cart.total.Priced")[0].text.startswith(
        "[node] src.cart.total.Priced (class (interface), typescript, 3 lines)"
    )
    arrow = get_with_status(b.ctx, "src.cart.total.cartTotal")[0].text
    assert arrow.startswith("[node] src.cart.total.cartTotal (function (arrow), typescript,")
    js = get_with_status(b.ctx, "src.ui.Badge.Badge")[0].text
    assert js.startswith("[node] src.ui.Badge.Badge (function, javascript,")


def test_old_cached_cards_are_rebuilt(shop_web_brain):
    from esworkflow.cards.cache import get_with_status

    b = shop_web_brain
    get_with_status(b.ctx, ADD)
    b.db.execute(
        "UPDATE card_cache SET text = 'old', card_key = (SELECT content_hash FROM node_versions "
        "WHERE node_id = ? AND valid_to IS NULL) WHERE node_id = ?",
        (ADD, ADD),
    )
    card, hit = get_with_status(b.ctx, ADD)
    assert not hit and card.text.startswith(f"[node] {ADD} (method, typescript")


def test_impact_check_and_review_on_typescript(shop_web_brain, monkeypatch):
    from click.testing import CliRunner

    from esworkflow.cli import cli

    b = shop_web_brain
    monkeypatch.chdir(b.repo)
    runner = CliRunner()
    impact = runner.invoke(cli, ["impact", ADD])
    assert impact.exit_code == 0, impact.output
    assert "tests.cart_test" in impact.output and "src.api.offers.bestOffer" in impact.output
    from esworkflow.review.review import review_start

    path = b.repo / "apps/shop-web/src/cart/cart.ts"
    path.write_text(path.read_text().replace("this.items.push(cents);", "this.items.push(1);"))
    post = json.loads(claude_payload(b.repo, "claude-pre-edit-ts.json", "rev-ts"))
    post["hook_event_name"] = "PostToolUse"
    run(["claude", "post-edit"], json.dumps(post))
    check = runner.invoke(cli, ["check"])
    assert check.exit_code == 0, check.output
    packet = review_start(b.ctx, "rev-ts")
    assert ADD in [c["node_id"] for c in packet["changed_nodes"]]
    tests = {test["id"]: test for test in packet["tests"]}
    assert "apps/shop-web/tests/cart.test.ts" in tests  # calls Cart.add
    # the module and its helper `filled` both call Cart.add: the file is listed once
    assert len(tests) == len(packet["tests"])
    assert all(test["command"] is None for test in tests.values())


# ---- I5: the same decisions for both clients, Python and TypeScript in one session ----------


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_i5_python_and_typescript_in_one_session(polyglot_brain, client):
    pytest.importorskip("tree_sitter")
    b = polyglot_brain
    set_flag(b.ctx, ADD, "red", "the cart contract", "cli")
    set_flag(b.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    session = f"i5-{client}"
    if client == "claude":
        ts = claude_payload(b.repo, "claude-pre-edit-ts.json", session)
        py = claude_payload(b.repo, "claude-pre-edit.json", session)
        expected = "ask"
    else:
        ts = codex_payload(b.repo, "ts.patch", session)
        data = json.loads(codex_payload(b.repo, "ts.patch", session))
        data["tool_input"]["command"] = (FIX / "patches" / "red.patch").read_text()
        py = json.dumps(data)
        expected = "deny"
    decisions = []
    for payload in (ts, py):
        out = json.loads(run([client, "pre-edit"], payload))
        decisions.append(out["hookSpecificOutput"]["permissionDecision"])
    assert decisions == [expected, expected]
    approvals.grant(b.ctx, ADD)
    approvals.grant(b.ctx, "shop.api.routes.get_offer")
    for payload in (ts, py):
        out = json.loads(run([client, "pre-edit"], payload))
        assert "permissionDecision" not in out["hookSpecificOutput"]


@pytest.mark.parametrize("tool", ["Write", "MultiEdit"])
def test_i5_write_and_multiedit_on_typescript(shop_web_brain, tool):
    b = shop_web_brain
    set_flag(b.ctx, ADD, "red", "the cart contract", "cli")
    path = b.repo / "apps/shop-web/src/cart/cart.ts"
    if tool == "Write":
        tool_input = {"file_path": str(path), "content": "export class Cart {}\n"}
    else:
        tool_input = {
            "file_path": str(path),
            "edits": [
                {"old_string": "    this.items.push(cents);", "new_string": "    // push"},
                {"old_string": "  #log(message", "new_string": "  #log(text"},
            ],
        }
    payload = {"session_id": "i5-tools", "cwd": str(b.repo), "tool_name": tool}
    payload["tool_input"] = tool_input
    out = json.loads(run(["claude", "pre-edit"], json.dumps(payload)))
    assert out["hookSpecificOutput"]["permissionDecision"] == "ask"
