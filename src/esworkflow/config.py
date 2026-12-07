"""`.es/config.toml`: load and save. Unknown keys survive a round trip.

Reading uses `tomllib` (standard library). Writing imports `tomli_w` lazily, so hooks that only
read the config never import it.
"""

from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONFIG_NAME = "config.toml"

DEFAULT_EXCLUDE = (
    "**/.venv/**",
    "**/venv/**",
    "**/node_modules/**",
    "**/build/**",
    "**/dist/**",
    "**/__pycache__/**",
    "**/.es/**",
)


@dataclass(frozen=True)
class Config:
    schema: int = 1
    scope: tuple[str, ...] = (".",)
    source_roots: tuple[str, ...] = (".",)
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    min_tokens: int = 150
    max_tokens: int = 500
    hook_budget_tokens: int = 1500
    approval_minutes: int = 10
    raw: dict[str, Any] = field(default_factory=dict, compare=False, hash=False, repr=False)

    def to_dict(self) -> dict[str, Any]:
        data = copy.deepcopy(self.raw)
        data["schema"] = self.schema
        project = data.setdefault("project", {})
        project["scope"] = list(self.scope)
        project["source_roots"] = list(self.source_roots)
        project["exclude"] = list(self.exclude)
        cards = data.setdefault("cards", {})
        cards["min_tokens"] = self.min_tokens
        cards["max_tokens"] = self.max_tokens
        cards["hook_budget_tokens"] = self.hook_budget_tokens
        data.setdefault("guard", {})["approval_minutes"] = self.approval_minutes
        return data


def from_dict(data: dict[str, Any]) -> Config:
    project = data.get("project", {})
    cards = data.get("cards", {})
    guard = data.get("guard", {})
    defaults = Config()
    return Config(
        schema=int(data.get("schema", 1)),
        scope=tuple(project.get("scope", defaults.scope)),
        source_roots=tuple(project.get("source_roots", project.get("scope", defaults.scope))),
        exclude=tuple(project.get("exclude", defaults.exclude)),
        min_tokens=int(cards.get("min_tokens", defaults.min_tokens)),
        max_tokens=int(cards.get("max_tokens", defaults.max_tokens)),
        hook_budget_tokens=int(cards.get("hook_budget_tokens", defaults.hook_budget_tokens)),
        approval_minutes=int(guard.get("approval_minutes", defaults.approval_minutes)),
        raw=copy.deepcopy(data),
    )


def load_file(path: Path) -> Config:
    with open(path, "rb") as fh:
        return from_dict(tomllib.load(fh))


def save_file(path: Path, config: Config) -> None:
    import os

    import tomli_w

    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(tomli_w.dumps(config.to_dict()), encoding="utf-8")
    os.replace(tmp, path)


def load(cwd: Path) -> Config:
    from esworkflow.paths import brain_dir

    return load_file(brain_dir(cwd) / CONFIG_NAME)


def save(cwd: Path, config: Config) -> None:
    from esworkflow.paths import brain_dir

    save_file(brain_dir(cwd) / CONFIG_NAME, config)


def _norm_scope(scope: str) -> str:
    s = Path(scope).as_posix().strip("/")
    return "." if s in ("", ".") else s.removeprefix("./")


def _has_src_packages(scope_dir: Path) -> bool:
    src = scope_dir / "src"
    if not src.is_dir():
        return False
    for child in src.iterdir():
        if child.is_dir() and (child / "__init__.py").is_file():
            return True
        if child.is_file() and child.suffix == ".py":
            return True
    return False


def default_config(repo_root: Path, scopes: list[str] | None) -> tuple[Config, list[str]]:
    """Config for `es init`. Returns the config and messages for the user.

    `<scope>/src` is placed before `<scope>` in `source_roots` because module ids are taken from
    the first matching root, and the more specific root must win.
    """
    norm = [_norm_scope(s) for s in (scopes or ["."])]
    norm = list(dict.fromkeys(norm))
    roots: list[str] = []
    messages: list[str] = []
    for scope in norm:
        scope_dir = repo_root if scope == "." else repo_root / scope
        if _has_src_packages(scope_dir):
            src_root = "src" if scope == "." else f"{scope}/src"
            roots.append(src_root)
            messages.append(f"found Python packages under {src_root}: added it as a source root")
        roots.append(scope)
    return Config(scope=tuple(norm), source_roots=tuple(dict.fromkeys(roots))), messages
