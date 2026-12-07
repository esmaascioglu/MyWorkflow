"""Keep a JSON response under a character cap by cutting its longest lists."""

from __future__ import annotations

import json

MAX_CHARS = 8_000


def size(data) -> int:
    return len(json.dumps(data, ensure_ascii=False, default=str))


def cap(data: dict, limit: int = MAX_CHARS) -> dict:
    """Cut the longest top-level lists (one item at a time) until the JSON fits; mark
    `"truncated": true`. Long strings are cut as a last resort."""
    if size(data) <= limit:
        return data
    data = dict(data)
    data["truncated"] = True
    while size(data) > limit:
        lists = [k for k, v in data.items() if isinstance(v, list) and v]
        if not lists:
            break
        longest = max(lists, key=lambda k: size(data[k]))
        data[longest] = data[longest][:-1]
    if size(data) > limit:
        for key, value in sorted(data.items(), key=lambda kv: -size(kv[1])):
            if isinstance(value, str) and len(value) > 200:
                data[key] = value[: max(200, len(value) - (size(data) - limit) - 10)] + "…"
            if size(data) <= limit:
                break
    return data
