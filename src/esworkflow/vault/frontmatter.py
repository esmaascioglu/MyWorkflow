"""YAML frontmatter of vault notes (Obsidian style: a `---` block at the top)."""

from __future__ import annotations

import yaml

# The C loader (libyaml) when PyYAML was built with it: same result, many times faster.
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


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
        data = yaml.load(head, Loader=_LOADER) or {}  # noqa: S506 - a safe loader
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


class FrontmatterError(ValueError):
    pass


def parse_strict(text: str) -> tuple[dict, str]:
    """(frontmatter, body); raises FrontmatterError when there is none or it is not valid
    YAML mapping. Never changes anything."""
    if not text.startswith("---\n"):
        raise FrontmatterError("no frontmatter (the file does not start with ---)")
    end = text.find("\n---", 4)
    if end == -1:
        raise FrontmatterError("the frontmatter has no closing ---")
    head = text[4:end]
    rest = text[end + 4 :]
    body = rest[1:] if rest.startswith("\n") else rest
    try:
        data = yaml.safe_load(head)
    except yaml.YAMLError as exc:
        raise FrontmatterError(f"invalid YAML: {str(exc).splitlines()[0]}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise FrontmatterError("the frontmatter is not a mapping")
    return data, body
