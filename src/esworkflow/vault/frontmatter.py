"""YAML frontmatter of vault notes (Obsidian style: a `---` block at the top)."""

from __future__ import annotations

import yaml


def split(text: str) -> tuple[dict, str]:
    """(frontmatter dict, body). A note without frontmatter gives ({}, text)."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        if text.rstrip().endswith("\n---"):
            end = text.rstrip().rfind("\n---")
            head, body = text[4:end], ""
        else:
            return {}, text
    else:
        head, body = text[4:end], text[end + 5 :]
    try:
        data = yaml.safe_load(head) or {}
    except yaml.YAMLError:
        return {}, text
    return (data if isinstance(data, dict) else {}), body


def body_of(text: str) -> str:
    return split(text)[1]


def dump(meta: dict, body: str) -> str:
    head = yaml.safe_dump(
        meta, sort_keys=False, default_flow_style=None, allow_unicode=True, width=100
    )
    return f"---\n{head}---\n{body}"
