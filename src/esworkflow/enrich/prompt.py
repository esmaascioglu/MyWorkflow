"""The enrichment prompt (version v1) and the validation of the model's answer.

Everything in the prompt after "Node:" is data. Nothing from the answer is ever run.
"""

from __future__ import annotations

import json
import re

from esworkflow.graph import query

PROMPT_VERSION = "v1"
MAX_SOURCE_CHARS = 24_000

TEMPLATE = """You document one code entity for other engineers and coding agents.
Use only what the code shows. If something is not visible in the code, say so in open_questions.
Return one JSON object and nothing else, with these keys:
  "summary": one sentence of at most 20 words that says what the code does,
  "invariants": list of conditions that must stay true (at most 5, may be empty),
  "side_effects": "none" or one sentence,
  "guardrail_hint": null, or one sentence that says why a change here is risky,
  "open_questions": list of at most 3 questions for the owner.

Node: {node_id} ({kind})
Source:
{source}
Called by: {callers}
Calls: {callees}
Tested by: {tests}
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "invariants": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
        "side_effects": {"type": "string"},
        "guardrail_hint": {"type": ["string", "null"]},
        "open_questions": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
    },
    "required": ["summary", "invariants", "side_effects", "guardrail_hint", "open_questions"],
    "additionalProperties": False,
}


class EnrichError(ValueError):
    pass


def _with_docs(ctx, ids: list[str], limit: int) -> str:
    parts = []
    for node_id in ids[:limit]:
        info = query.node(ctx, node_id) or {}
        parts.append(f"{node_id}" + (f" ({info['doc']})" if info.get("doc") else ""))
    return "; ".join(parts) or "none"


def build_prompt(ctx, node_id: str) -> str:
    info = query.node(ctx, node_id)
    if info is None:
        raise query.UnknownTarget(node_id, query.suggest(ctx, node_id))
    source = (
        info["text"]
        if len(info["text"]) <= MAX_SOURCE_CHARS
        else (info["text"][:MAX_SOURCE_CHARS] + "\n# ... (cut)")
    )
    return TEMPLATE.format(
        node_id=node_id,
        kind=info["kind"],
        source=source,
        callers=_with_docs(ctx, query.callers(ctx, node_id), 8),
        callees=_with_docs(ctx, query.callees(ctx, node_id), 8),
        tests=", ".join(query.tests_for(ctx, node_id)[:5]) or "none",
    )


def _strip_fences(text: str) -> str:
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*\n(.*)\n```$", text, re.S)
    return match.group(1) if match else text


def clean(text: str, limit: int = 300) -> str:
    """One line, no claim markup: model text can never carry a label or a block id."""
    text = text.replace("[", "(").replace("]", ")").replace("^", "")
    return " ".join(text.split())[:limit]


def _sentence(value, field: str, limit: int = 300) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EnrichError(f"`{field}` must be a non-empty string")
    return clean(value, limit)


def _strings(value, field: str, most: int) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise EnrichError(f"`{field}` must be a list of strings")
    return [clean(v) for v in value if v.strip()][:most]


def validate(data) -> dict:
    if not isinstance(data, dict):
        raise EnrichError("the answer is not a JSON object")
    missing = [k for k in SCHEMA["required"] if k not in data]
    if missing:
        raise EnrichError(f"missing keys: {', '.join(missing)}")
    summary_words = _sentence(data["summary"], "summary").split()
    hint = data["guardrail_hint"]
    if hint is not None:
        hint = _sentence(hint, "guardrail_hint")
    return {
        "summary": " ".join(summary_words[:20]),
        "invariants": _strings(data["invariants"], "invariants", 5),
        "side_effects": _sentence(data["side_effects"], "side_effects"),
        "guardrail_hint": hint,
        "open_questions": _strings(data["open_questions"], "open_questions", 3),
    }


def parse_answer(stdout: str) -> dict:
    """The validated answer from the client's output: Claude CLI JSON (`structured_output` or
    `result`), or a bare JSON object (other clients)."""
    try:
        outer = json.loads(_strip_fences(stdout))
    except json.JSONDecodeError as exc:
        raise EnrichError(f"the output is not JSON: {exc}") from exc
    if isinstance(outer, dict) and outer.get("is_error"):
        raise EnrichError(f"the client reported an error: {str(outer.get('result'))[:200]}")
    if isinstance(outer, dict) and isinstance(outer.get("structured_output"), dict):
        return validate(outer["structured_output"])
    if isinstance(outer, dict) and isinstance(outer.get("result"), str):
        try:
            inner = json.loads(_strip_fences(outer["result"]))
        except json.JSONDecodeError as exc:
            raise EnrichError(f"the model's text is not JSON: {exc}") from exc
        return validate(inner)
    return validate(outer)
