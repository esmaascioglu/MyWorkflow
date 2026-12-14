"""Path aliases from the governing tsconfig.json (or jsconfig.json), read as data.

Standard library only. The file is read as JSONC text (comments and trailing commas allowed);
nothing of the indexed project is run. Only `compilerOptions.baseUrl`, `compilerOptions.paths`
and the file lists `files`, `include` and `exclude` are used. `extends`, project references and
package `exports` are not followed: a config with `extends` is reported once by the index.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_NAMES = ("tsconfig.json", "jsconfig.json")
MAX_BYTES = 1_000_000
DEFAULT_EXCLUDE = ("node_modules", "bower_components", "jspm_packages")


def _segment(seg: str) -> str:
    return "".join("[^/]*" if c == "*" else "[^/]" if c == "?" else re.escape(c) for c in seg)


def glob_regex(pattern: str, *, directory_tail: str) -> re.Pattern[str]:
    """A tsconfig file pattern (repository-relative) as a regex. `**` is any number of folders,
    `*` and `?` stay inside one segment. A last segment without `.` or a wildcard names a
    folder: `directory_tail` says what it matches below (`/**/*` for include, anything for
    exclude)."""
    parts = [s for s in pattern.split("/") if s not in ("", ".")]
    last = parts[-1] if parts else ""
    is_folder = not parts or ("." not in last and not any(c in last for c in "*?"))
    out = ""
    for i, seg in enumerate(parts):
        if seg == "**":
            out += "(?:[^/]+/)*"
        else:
            out += _segment(seg) + ("/" if i < len(parts) - 1 else "")
    if is_folder:
        out = (out + "/" if out else "") + directory_tail
    return re.compile(out + r"\Z")


@dataclass(frozen=True)
class TsConfig:
    path: str  # repository path of the config file
    base: str  # repository folder that path targets are relative to
    paths: tuple[tuple[str, tuple[str, ...]], ...] = ()  # (pattern, targets), in file order
    extends: bool = False
    error: str | None = None
    files: tuple[str, ...] = ()  # repository paths listed in `files`
    include: tuple[re.Pattern[str], ...] | None = None  # None: every file below the config
    exclude: tuple[re.Pattern[str], ...] = ()

    def covers(self, rel_path: str) -> bool:
        """Whether the config's file lists take in `rel_path` (as tsc: `files` always, then
        `include` minus `exclude`). Without `files` and `include` every file below the config's
        folder is taken in; a config with `extends` and no lists of its own is taken to cover
        its folder (the lists of the base config are not read)."""
        if rel_path in self.files:
            return True
        if self.include is None:
            folder = posixpath.dirname(self.path)
            inside = not folder or rel_path.startswith(folder + "/")
            return inside and not any(x.match(rel_path) for x in self.exclude)
        return any(p.match(rel_path) for p in self.include) and not any(
            x.match(rel_path) for x in self.exclude
        )

    def match(self, spec: str) -> list[str] | None:
        """Repository paths (without extension) a specifier maps to, or None: no alias. Of the
        patterns that match, the one with the longest part before its `*` wins (as tsc)."""
        best: tuple[int, str, tuple[str, ...]] | None = None
        for pattern, targets in self.paths:
            if "*" not in pattern:
                if spec == pattern:
                    best = (len(pattern) + 1, "", targets)
                    break
                continue
            prefix, _, suffix = pattern.partition("*")
            if (
                spec.startswith(prefix)
                and spec.endswith(suffix)
                and len(spec) >= len(prefix) + len(suffix)
            ):
                star = spec[len(prefix) : len(spec) - len(suffix)]
                if best is None or len(prefix) > best[0]:
                    best = (len(prefix), star, targets)
        if best is None:
            return None
        _length, star, targets = best
        out = []
        for target in targets:
            joined = posixpath.normpath(posixpath.join(self.base, target.replace("*", star, 1)))
            if not (joined.startswith("../") or joined == ".." or joined.startswith("/")):
                out.append("" if joined == "." else joined)
        return out


def strip_jsonc(text: str) -> str:
    """JSON from JSONC: comments removed, trailing commas before `}` or `]` removed."""
    out: list[str] = []
    i, n = 0, len(text)
    in_string = False
    while i < n:
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if c == '"':
                in_string = False
            i += 1
            continue
        if c == '"':
            in_string = True
            out.append(c)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(c)
            i += 1
    stripped = "".join(out)
    # trailing commas: a comma followed only by white space and a closing bracket
    result: list[str] = []
    in_string = False
    for j, c in enumerate(stripped):
        if in_string:
            result.append(c)
            if c == '"' and not _escaped(stripped, j):
                in_string = False
            continue
        if c == '"':
            in_string = True
        elif c == ",":
            k = j + 1
            while k < len(stripped) and stripped[k] in " \t\r\n":
                k += 1
            if k < len(stripped) and stripped[k] in "}]":
                continue
        result.append(c)
    return "".join(result)


def _escaped(text: str, j: int) -> bool:
    backslashes = 0
    k = j - 1
    while k >= 0 and text[k] == "\\":
        backslashes += 1
        k -= 1
    return backslashes % 2 == 1


def read_config(root: Path, rel_path: str) -> TsConfig:
    """Parse one config file. Errors are kept on the result, never raised."""
    folder = posixpath.dirname(rel_path)
    try:
        raw = (root / rel_path).read_bytes()[:MAX_BYTES]
        data = json.loads(strip_jsonc(raw.decode("utf-8-sig", "replace")))
    except (OSError, ValueError) as exc:
        return TsConfig(rel_path, folder, error=f"{type(exc).__name__}: {exc}")
    if not isinstance(data, dict):
        return TsConfig(rel_path, folder, error="not a JSON object")
    options = data.get("compilerOptions")
    options = options if isinstance(options, dict) else {}
    base_url = options.get("baseUrl")
    base = folder
    if isinstance(base_url, str):
        base = posixpath.normpath(posixpath.join(folder, base_url))
        base = "" if base == "." else base
    paths = []
    raw_paths = options.get("paths")
    if isinstance(raw_paths, dict):
        for pattern, targets in raw_paths.items():
            if not isinstance(pattern, str) or pattern.count("*") > 1:
                continue
            if isinstance(targets, list):
                good = tuple(t for t in targets if isinstance(t, str) and t.count("*") <= 1)
                if good:
                    paths.append((pattern, good))
    files, include, exclude = _file_lists(folder, data)
    return TsConfig(
        rel_path,
        base,
        tuple(paths),
        extends="extends" in data,
        files=files,
        include=include,
        exclude=exclude,
    )


def _repo_pattern(folder: str, pattern: str) -> str | None:
    joined = posixpath.normpath(posixpath.join(folder, pattern))
    if joined.startswith("../") or joined == ".." or joined.startswith("/"):
        return None
    return "" if joined == "." else joined


def _strings(value) -> list[str] | None:
    if not isinstance(value, list):
        return None
    return [v for v in value if isinstance(v, str)]


def _file_lists(folder: str, data: dict):
    files_raw = _strings(data.get("files"))
    include_raw = _strings(data.get("include"))
    exclude_raw = _strings(data.get("exclude"))
    files = tuple(p for p in (_repo_pattern(folder, f) for f in files_raw or []) if p)
    if include_raw is None:
        # tsc: no `include` means everything when there is no `files` either, else nothing
        include = None if files_raw is None else ()
    else:
        include = tuple(
            glob_regex(p, directory_tail="(?:[^/]+/)*[^/]+")
            for p in (_repo_pattern(folder, i) for i in include_raw)
            if p is not None
        )
    excluded = DEFAULT_EXCLUDE if exclude_raw is None else exclude_raw
    exclude = tuple(
        glob_regex(p, directory_tail=".*")
        for p in (_repo_pattern(folder, x) for x in excluded)
        if p is not None
    )
    if include is None and files_raw is None and exclude_raw is None:
        exclude = tuple(
            glob_regex(f"{folder}/**/{d}" if folder else f"**/{d}", directory_tail=".*")
            for d in DEFAULT_EXCLUDE
        )
    return files, include, exclude


@dataclass
class Configs:
    """The governing config of each folder, found once per run. `scope_roots` are the scope
    folders (`.` for the repository); the search stops at the one that holds the file."""

    root: Path
    scope_roots: tuple[str, ...]
    follow: bool = True  # False: aliases are recognized but not followed (unresolved)
    _by_folder: dict[str, list[TsConfig]] = field(default_factory=dict)
    _read: dict[str, TsConfig] = field(default_factory=dict)

    def _stop_at(self, rel_path: str) -> str:
        best = ""
        for scope in self.scope_roots:
            s = "" if scope in (".", "") else scope.rstrip("/")
            if (not s or rel_path.startswith(s + "/")) and len(s) >= len(best):
                best = s
        return best

    def governing(self, rel_path: str) -> TsConfig | None:
        """The nearest tsconfig.json in the file's folder or a parent (up to the scope root)
        whose file lists take the file in; then the same for jsconfig.json. None: no config
        covers the file (tsc would give it an inferred project, without path aliases)."""
        for config in self._chain(posixpath.dirname(rel_path), self._stop_at(rel_path)):
            if config.error is not None or config.covers(rel_path):
                return config
        return None

    def _chain(self, folder: str, stop: str) -> list[TsConfig]:
        """The configs of `folder` and its parents, nearest first, tsconfig.json before
        jsconfig.json."""
        if folder in self._by_folder:
            return self._by_folder[folder]
        found: list[TsConfig] = []
        for name in CONFIG_NAMES:
            current = folder
            while True:
                candidate = f"{current}/{name}" if current else name
                if (self.root / candidate).is_file():
                    found.append(self.config(candidate))
                if current == stop or not current:
                    break
                current = posixpath.dirname(current)
        self._by_folder[folder] = found
        return found

    def config(self, rel_path: str) -> TsConfig:
        if rel_path not in self._read:
            self._read[rel_path] = read_config(self.root, rel_path)
        return self._read[rel_path]

    def aliases(self, from_path: str, spec: str) -> list[str] | None:
        if spec.startswith(("./", "../")):
            return None
        config = self.governing(from_path)
        if config is None:
            return None
        targets = config.match(spec)
        if targets is None:
            return None
        return targets if self.follow else []

    def read_configs(self) -> list[TsConfig]:
        return list(self._read.values())
