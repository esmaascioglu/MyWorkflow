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

DEFAULT_ENRICH_COMMAND = (
    "claude",
    "-p",
    "--output-format",
    "json",
    "--tools",
    "",
    "--no-session-persistence",
    "--strict-mcp-config",
    "--disable-slash-commands",
)

# Written commented out by `es init`, so the developer can switch features on.
OPTIONAL_SECTIONS = """
# ---- optional (sprint 3): embeddings, hybrid search, stale notes, enrichment ----
# [embed]
# code = ""                              # model for code; empty: no embeddings for code
# text = ""                              # model for notes, claims, episodes, mistakes
# active = ""                            # one model for both roles (used when code/text unset)
# batch_size = 32
# timeout_seconds = 60
#
# [embed.models.local]
# base_url = "http://127.0.0.1:8080/v1"  # any server that offers /v1/embeddings
# model = "<embedding model id on that server>"
# kind = "local"
# start_command = ["llama-server", "-m", "<model>.gguf", "--embeddings", "--port", "8080"]
#                                        # optional: es starts a local server that is down
#                                        # (MCP server start, es jobs run, es embed, es bench)
#
# [embed.models.hosted-example]
# base_url = "https://api.example-provider.com/v1"
# model = "example-embedding-model"
# api_key_env = "EMBED_API_KEY"          # name of the environment variable, never the key
# kind = "hosted"
# allow_paths = ["docs/", "vault/"]      # only chunks from these paths may be sent;
#                                        # add "memory" to send notes, mistakes, episodes
# price_per_1m_tokens = 0.0
#
# [search]
# rrf_k = 60
# graph_boost = 0.15
#
# [stale]
# similarity_threshold = 0.0             # 0 disables the vector signal
#
# [typescript]
# path_aliases = true                    # follow compilerOptions.paths of tsconfig.json
#
# [enrich]
# enabled = false                        # sends code to your agent provider when on
# command = ["claude", "-p", "--output-format", "json", "--tools", "",
#            "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands"]
# max_nodes = 200
# prompt_version = "v1"
# timeout_seconds = 120
"""

DEFAULT_EXCLUDE = (
    "**/.venv/**",
    "**/venv/**",
    "**/node_modules/**",
    "**/build/**",
    "**/dist/**",
    "**/__pycache__/**",
    "**/.es/**",
    "**/*.d.ts",  # TypeScript declaration files: types only, no code (sprint 5)
)
# Default patterns added after sprint 4. `es init` adds these, and only these, to a config
# written before sprint 5, so a pattern the developer removed on purpose stays removed.
ADDED_EXCLUDE = ("**/*.d.ts",)


@dataclass(frozen=True)
class Config:
    schema: int = 1
    scope: tuple[str, ...] = (".",)
    source_roots: tuple[str, ...] = (".",)
    exclude: tuple[str, ...] = DEFAULT_EXCLUDE
    languages: tuple[str, ...] = ("python",)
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
        project["languages"] = list(self.languages)
        cards = data.setdefault("cards", {})
        cards["min_tokens"] = self.min_tokens
        cards["max_tokens"] = self.max_tokens
        cards["hook_budget_tokens"] = self.hook_budget_tokens
        data.setdefault("guard", {})["approval_minutes"] = self.approval_minutes
        return data

    # ---- optional sections (sprint 3); read from `raw` with defaults ----------------------

    def section(self, name: str) -> dict[str, Any]:
        value = self.raw.get(name, {})
        return value if isinstance(value, dict) else {}

    @property
    def context_window_tokens(self) -> int:
        """The agent's context window, for the session budget of hook context."""
        return max(1, int(self.section("cards").get("context_window_tokens", 200_000)))

    @property
    def session_share(self) -> float:
        """Share of the context window hooks may fill in one session with full cards."""
        return max(0.0, float(self.section("cards").get("session_share", 0.05)))

    @property
    def session_budget_tokens(self) -> int:
        return int(self.context_window_tokens * self.session_share)

    @property
    def embed_active(self) -> str:
        return str(self.section("embed").get("active", "") or "")

    @property
    def embed_code(self) -> str:
        """Model for code chunks and code search (falls back to `active`)."""
        return str(self.section("embed").get("code", "") or "") or self.embed_active

    @property
    def embed_text(self) -> str:
        """Model for notes, claims, episodes and mistakes (falls back to `active`)."""
        return str(self.section("embed").get("text", "") or "") or self.embed_active

    @property
    def embed_roles(self) -> dict[str, str]:
        """{'code': key, 'text': key} for the roles that have a model."""
        return {r: k for r, k in (("code", self.embed_code), ("text", self.embed_text)) if k}

    @property
    def embed_batch_size(self) -> int:
        return max(1, int(self.section("embed").get("batch_size", 32)))

    @property
    def embed_timeout(self) -> float:
        return float(self.section("embed").get("timeout_seconds", 60))

    @property
    def embed_models(self) -> dict[str, dict[str, Any]]:
        models = self.section("embed").get("models", {})
        return (
            {k: v for k, v in models.items() if isinstance(v, dict)}
            if isinstance(models, dict)
            else {}
        )

    @property
    def rrf_k(self) -> int:
        return int(self.section("search").get("rrf_k", 60))

    @property
    def graph_boost(self) -> float:
        return float(self.section("search").get("graph_boost", 0.15))

    @property
    def stale_similarity_threshold(self) -> float:
        return float(self.section("stale").get("similarity_threshold", 0.0))

    @property
    def enrich_enabled(self) -> bool:
        return bool(self.section("enrich").get("enabled", False))

    @property
    def enrich_command(self) -> list[str]:
        command = self.section("enrich").get("command")
        return (
            [str(c) for c in command]
            if isinstance(command, list) and command
            else list(DEFAULT_ENRICH_COMMAND)
        )

    @property
    def path_aliases(self) -> bool:
        """Follow the path aliases of tsconfig.json / jsconfig.json (sprint 5)."""
        return bool(self.section("typescript").get("path_aliases", True))

    @property
    def enrich_max_nodes(self) -> int:
        return int(self.section("enrich").get("max_nodes", 200))

    @property
    def enrich_prompt_version(self) -> str:
        return str(self.section("enrich").get("prompt_version", "v1"))

    @property
    def enrich_timeout(self) -> float:
        return float(self.section("enrich").get("timeout_seconds", 120))


def from_dict(data: dict[str, Any]) -> Config:
    """Raises ValueError (`UnknownLanguage`) for a language name the registry does not know."""
    from esworkflow.graph.lang import check_names

    project = data.get("project", {})
    cards = data.get("cards", {})
    guard = data.get("guard", {})
    defaults = Config()
    return Config(
        schema=int(data.get("schema", 1)),
        scope=tuple(project.get("scope", defaults.scope)),
        source_roots=tuple(project.get("source_roots", project.get("scope", defaults.scope))),
        exclude=tuple(project.get("exclude", defaults.exclude)),
        languages=check_names(project.get("languages", defaults.languages)),
        min_tokens=int(cards.get("min_tokens", defaults.min_tokens)),
        max_tokens=int(cards.get("max_tokens", defaults.max_tokens)),
        hook_budget_tokens=int(cards.get("hook_budget_tokens", defaults.hook_budget_tokens)),
        approval_minutes=int(guard.get("approval_minutes", defaults.approval_minutes)),
        raw=copy.deepcopy(data),
    )


def load_file(path: Path) -> Config:
    with open(path, "rb") as fh:
        return from_dict(tomllib.load(fh))


def save_file(path: Path, config: Config, *, with_optional: bool = False) -> None:
    """Write the config. `with_optional` appends the optional sections, commented out, for
    the ones the config does not set (used when `es init` creates the file)."""
    import os

    import tomli_w

    text = tomli_w.dumps(config.to_dict())
    optional = ("embed", "search", "stale", "typescript", "enrich")
    if with_optional and not any(k in config.raw for k in optional):
        text = text.rstrip("\n") + "\n" + OPTIONAL_SECTIONS
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _toml_value(value: str | list[str] | tuple[str, ...]) -> str:
    """A TOML string or array of strings (JSON string syntax is valid TOML)."""
    import json

    if isinstance(value, str):
        return json.dumps(value)
    return "[" + ", ".join(json.dumps(str(v)) for v in value) + "]"


def _value_end(lines: list[str], hit: int, end: int) -> int:
    """Index of the last line of the value that starts at `lines[hit]` (an array may span
    lines): the first line that completes a document holding this key alone."""
    for last in range(hit, end):
        try:
            tomllib.loads("\n".join(lines[hit : last + 1]))
        except tomllib.TOMLDecodeError:
            continue
        return last
    raise ValueError(f"cannot find the end of the value at line {hit + 1}")


def set_value(path: Path, table: str, key: str, value: str | list[str] | tuple[str, ...]) -> None:
    """Set `key = value` (a string or a list of strings) in `[table]` by editing the text, so
    comments and layout survive. Replaces a value that spans several lines whole. Adds the
    table at the end when it is missing. The result must parse."""
    import os
    import re

    text = path.read_text(encoding="utf-8")
    line = f"{key} = {_toml_value(value)}"
    lines = text.splitlines()
    header = re.compile(r"^\s*\[([^\[\]]+)\]\s*(#.*)?$")
    start = next(
        (
            i
            for i, row in enumerate(lines)
            if (m := header.match(row)) and m.group(1).strip() == table
        ),
        None,
    )
    if start is None:
        lines += ["", f"[{table}]", line]
    else:
        end = next((i for i in range(start + 1, len(lines)) if header.match(lines[i])), len(lines))
        key_re = re.compile(rf"^\s*{re.escape(key)}\s*=")
        hit = next((i for i in range(start + 1, end) if key_re.match(lines[i])), None)
        if hit is None:
            lines.insert(start + 1, line)
        else:
            lines[hit : _value_end(lines, hit, end) + 1] = [line]
    new = "\n".join(lines) + "\n"
    tomllib.loads(new)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(new, encoding="utf-8")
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
    """Source roots stay Python-only: asked through the Python adapter."""
    from esworkflow.graph.lang import REGISTRY

    return REGISTRY["python"].has_source_packages(scope_dir / "src")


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
