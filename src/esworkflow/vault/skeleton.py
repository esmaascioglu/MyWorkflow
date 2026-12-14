"""Skeleton vault: notes that hold only facts read from the code. No model is used.

A note that a person edited is never overwritten: before rewriting a note, the file on disk is
compared with the hash of the file as es wrote it.
"""

from __future__ import annotations

import ast
import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from esworkflow import db, gitutil
from esworkflow.graph import query
from esworkflow.graph.lang import language_for
from esworkflow.timeutil import utc_now
from esworkflow.vault import frontmatter
from esworkflow.vault.files import VAULT, vault_dir, write_atomic  # noqa: F401

HOME = "00-Home.md"
COMPONENTS = "10-Components"
SYMBOLS = "15-Symbols"
EMPTY_FOLDERS = ("90-Sessions", "95-Memory", "_graph")
TOP_SYMBOLS = 30
GENERATOR = "es-skeleton"


@dataclass
class VaultReport:
    written: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    kept_edited: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.written) + len(self.unchanged) + len(self.kept_edited)


def doc_id_for(kind: str, key: str) -> str:
    return hashlib.sha1(f"{kind}:{key}".encode()).hexdigest()[:12]


def sha1_bytes(data: bytes) -> str:
    return "sha1:" + hashlib.sha1(data).hexdigest()


def link(rel_note: str, label: str) -> str:
    return f"[[{rel_note}|{label}]]"


def symbol_note_path(node_id: str) -> str:
    return f"{SYMBOLS}/{node_id}.md"


def component_note_path(package: str) -> str:
    return f"{COMPONENTS}/{package}.md"


# ---- facts from the graph -----------------------------------------------------------------


def _current_nodes(ctx) -> list[dict]:
    rows = ctx.conn.execute(
        "SELECT nv.node_id AS id, n.kind, nv.path, nv.start_line, nv.end_line, nv.doc, "
        "nv.content_hash, nv.text, n.language FROM node_versions nv JOIN nodes n "
        "ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.valid_to IS NULL ORDER BY nv.path, nv.start_line",
        (ctx.branch,),
    ).fetchall()
    return [dict(r) for r in rows]


def _package_of(module_id: str, path: str) -> str:
    language = language_for(path)
    if language is not None and getattr(language, "is_package_init", lambda p: False)(path):
        return module_id
    return module_id.rpartition(".")[0] or PurePosixPath(path).parent.name or "(root)"


def _caller_counts(ctx) -> dict[str, int]:
    rows = ctx.conn.execute(
        "SELECT target, count(DISTINCT source) AS n FROM edges WHERE branch = ? "
        "AND type = 'calls' AND valid_to IS NULL GROUP BY target",
        (ctx.branch,),
    ).fetchall()
    return {r["target"]: r["n"] for r in rows}


def _signature(text: str, kind: str, language: str = "python") -> str:
    lines = text.splitlines()
    if language != "python":
        return _brace_signature(lines)
    keyword = "class " if kind == "class" else "def "
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith((keyword, "async def ")):
            sig = [stripped]
            j = i
            while not sig[-1].rstrip().endswith(":") and j + 1 < len(lines) and len(sig) < 60:
                j += 1
                sig.append(lines[j].strip())
            return " ".join(sig)
    return lines[0].strip() if lines else ""


def _brace_signature(lines: list[str]) -> str:
    """TypeScript and JavaScript: the declaration up to its body (`{` or `=>`), comments and
    decorators skipped."""
    sig: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not sig and (not stripped or stripped.startswith(("/*", "*", "//", "@"))):
            continue
        sig.append(stripped)
        joined = " ".join(sig)
        if "=>" in joined:
            return joined[: joined.index("=>") + 2]
        if stripped.endswith(("{", ";")) or len(sig) >= 20:
            return joined.removesuffix("{").rstrip()
    return " ".join(sig)


def _docstring(text: str) -> str | None:
    try:
        tree = ast.parse(_dedent(text))
    except SyntaxError:
        return None
    if tree.body and isinstance(
        tree.body[0], (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    ):
        return ast.get_docstring(tree.body[0])
    return None


def _dedent(text: str) -> str:
    import textwrap

    return textwrap.dedent(text)


# ---- writing ------------------------------------------------------------------------------


class _Writer:
    def __init__(self, ctx, report: VaultReport):
        self.ctx = ctx
        self.report = report
        self.root = vault_dir(ctx)
        self.registry = {
            r["path"]: dict(r) for r in ctx.conn.execute("SELECT * FROM docs").fetchall()
        }
        self.wanted: set[str] = set()

    def write(self, rel: str, meta: dict, body: str) -> None:
        self.wanted.add(rel)
        path = self.root / rel
        text = frontmatter.dump(meta, body)
        data = text.encode("utf-8")
        existing = self.registry.get(rel)
        if existing is not None and existing.get("generated_by") == "es-enrich" and path.exists():
            self.report.unchanged.append(rel)  # the enriched note replaces the skeleton note
            return
        if path.exists():
            current = path.read_bytes()
            if existing is None or sha1_bytes(current) != existing.get("generated_hash"):
                self.report.kept_edited.append(rel)
                return
            if current == data:
                self.report.unchanged.append(rel)
                self._register(rel, meta, data)
                return
        write_atomic(path, text)
        self.report.written.append(rel)
        self._register(rel, meta, data)

    def _register(self, rel: str, meta: dict, data: bytes) -> None:
        anchors = meta.get("anchors") or {}
        self.ctx.conn.execute(
            "INSERT INTO docs(doc_id, path, type, summary, node_ids, node_hashes, status, "
            "generated_by, generated_hash, last_verified) VALUES (?, ?, ?, ?, ?, ?, 'current', "
            "?, ?, ?) ON CONFLICT(doc_id) DO UPDATE SET path = excluded.path, "
            "type = excluded.type, summary = excluded.summary, node_ids = excluded.node_ids, "
            "node_hashes = excluded.node_hashes, status = 'current', "
            "generated_by = excluded.generated_by, generated_hash = excluded.generated_hash, "
            "last_verified = excluded.last_verified",
            (
                meta["doc_id"],
                rel,
                meta["type"],
                meta.get("summary") or "",
                json.dumps(anchors.get("node_ids", [])),
                json.dumps(anchors.get("node_hashes", {})),
                GENERATOR,
                sha1_bytes(data),
                utc_now(),
            ),
        )

    def remove_unwanted(self) -> None:
        """Delete skeleton notes that are no longer selected, unless a person edited them."""
        for rel, row in self.registry.items():
            if rel in self.wanted or row.get("generated_by") != GENERATOR:
                continue
            path = self.root / rel
            if path.exists() and sha1_bytes(path.read_bytes()) != row.get("generated_hash"):
                continue  # edited: keep the file and its registry row
            if path.exists():
                path.unlink()
            self.ctx.conn.execute("DELETE FROM docs WHERE path = ?", (rel,))
            self.report.removed.append(rel)


def _meta(doc_type: str, doc_id: str, node_ids, hashes, base, summary, language=None) -> dict:
    meta = {
        "schema": "vault/v1",
        "doc_id": doc_id,
        "type": doc_type,
        "anchors": {"node_ids": list(node_ids), "node_hashes": dict(hashes), "base_commit": base},
        "summary": summary or "",
        "generated_by": GENERATOR,
        "knowledge": {"status": "current", "confidence": "verified"},
    }
    if language:
        meta["language"] = language  # sprint 5: one name, or names joined by ", "
    return meta


def select_symbols(ctx, nodes: list[dict], flags: dict) -> list[str]:
    counts = _caller_counts(ctx)
    candidates = [n for n in nodes if n["kind"] in ("function", "method", "class")]
    ranked = sorted(candidates, key=lambda n: (-counts.get(n["id"], 0), n["id"]))
    chosen = [n["id"] for n in ranked[:TOP_SYMBOLS]]
    known = {n["id"] for n in nodes}
    for node_id in sorted(flags):
        if node_id in known and node_id not in chosen:
            chosen.append(node_id)
    return chosen


def write_skeleton(ctx) -> VaultReport:
    report = VaultReport()
    root = vault_dir(ctx)
    for folder in (COMPONENTS, SYMBOLS, *EMPTY_FOLDERS):
        (root / folder).mkdir(parents=True, exist_ok=True)
    nodes = _current_nodes(ctx)
    by_id = {n["id"]: n for n in nodes}
    flags = query.all_flags(ctx)
    base = gitutil.head_sha(ctx.root)
    symbols = select_symbols(ctx, nodes, flags)
    symbol_set = set(symbols)

    def ref(node_id: str) -> str:
        if node_id in symbol_set:
            return link(symbol_note_path(node_id), node_id)
        return f"`{node_id}`"

    # Packages: a directory with Python files.
    modules = [n for n in nodes if n["kind"] == "module"]
    package_of_module: dict[str, str] = {}
    package_dir: dict[str, str] = {}
    package_modules: dict[str, list[dict]] = defaultdict(list)
    for m in modules:
        pkg = _package_of(m["id"], m["path"])
        package_of_module[m["id"]] = pkg
        package_dir.setdefault(pkg, PurePosixPath(m["path"]).parent.as_posix())
        package_modules[pkg].append(m)
    members: dict[str, list[dict]] = defaultdict(list)
    for n in nodes:
        if n["kind"] == "module":
            continue
        mod = next((m for m in _prefixes(n["id"]) if m in package_of_module), None)
        if mod is not None:
            members[package_of_module[mod]].append(n)

    imports: dict[str, set[str]] = defaultdict(set)
    imported_by: dict[str, set[str]] = defaultdict(set)
    external: dict[str, set[str]] = defaultdict(set)
    for r in ctx.conn.execute(
        "SELECT e.source, e.target, n.external FROM edges e LEFT JOIN nodes n ON n.id = e.target "
        "WHERE e.branch = ? AND e.type = 'imports' AND e.valid_to IS NULL",
        (ctx.branch,),
    ):
        src_pkg = package_of_module.get(r["source"])
        if src_pkg is None:
            continue
        tgt_pkg = package_of_module.get(r["target"])
        if tgt_pkg is not None:
            if tgt_pkg != src_pkg:
                imports[src_pkg].add(tgt_pkg)
                imported_by[tgt_pkg].add(src_pkg)
        elif r["external"]:
            external[src_pkg].add(r["target"].split(".")[0])

    writer = _Writer(ctx, report)
    with db.transaction(ctx.conn):
        for pkg in sorted(package_modules):
            mods = sorted(package_modules[pkg], key=lambda m: m["id"])
            init = next((m for m in mods if m["id"] == pkg), None)
            summary = (init or {}).get("doc") or ""
            lines = [f"# {pkg}", "", f"Folder: `{package_dir[pkg]}`", ""]
            if summary:
                lines += [summary, ""]
            lines.append("## Modules")
            for m in mods:
                lines.append(f"- `{m['id']}`" + (f" — {m['doc']}" if m["doc"] else ""))
            lines += ["", "## Classes and functions"]
            for n in sorted(members.get(pkg, []), key=lambda n: n["id"]):
                doc = f" — {n['doc']}" if n["doc"] else ""
                lines.append(f"- {ref(n['id'])} ({n['kind']}){doc}")
            lines += ["", "## Imports"]
            for other in sorted(imports.get(pkg, ())):
                lines.append(f"- {link(component_note_path(other), other)}")
            if external.get(pkg):
                lines.append(f"- external: {', '.join(sorted(external[pkg]))}")
            lines += ["", "## Imported by"]
            for other in sorted(imported_by.get(pkg, ())):
                lines.append(f"- {link(component_note_path(other), other)}")
            meta = _meta(
                "component",
                doc_id_for("component", pkg),
                [m["id"] for m in mods],
                {m["id"]: m["content_hash"] for m in mods},
                base,
                summary,
                ", ".join(sorted({m["language"] or "python" for m in mods})),
            )
            writer.write(component_note_path(pkg), meta, "\n".join(lines) + "\n")

        for node_id in symbols:
            n = by_id[node_id]
            lines = [f"# {node_id}", ""]
            if n["kind"] != "module":
                language = n["language"] or "python"
                lines += [f"```{language}", _signature(n["text"], n["kind"], language), "```", ""]
            facts = (
                f"Kind: {n['kind']} · File: `{n['path']}` lines {n['start_line']}–{n['end_line']}"
            )
            flag = query.effective_flag(ctx, node_id, flags)
            if flag:
                facts += f" · Flag: {flag.level} ({flag.reason})"
            lines += [facts, ""]
            # Python keeps the whole docstring; other languages have the first doc line.
            python = getattr(language_for(n["path"]), "name", None) == "python"
            doc = _docstring(n["text"]) if n["kind"] != "module" and python else n["doc"]
            if doc:
                lines += [doc.strip(), ""]
            pkg = next(
                (package_of_module[m] for m in _prefixes(node_id) if m in package_of_module), None
            )
            if pkg:
                lines += [f"Component: {link(component_note_path(pkg), pkg)}", ""]
            callers = query.callers(ctx, node_id)
            lines.append("## Called by")
            lines += [f"- {ref(c)}" for c in callers] or ["- (none found)"]
            lines += ["", "## Calls"]
            lines += [f"- {ref(c)}" for c in query.callees(ctx, node_id)] or ["- (none found)"]
            lines += ["", "## Tested by"]
            lines += [f"- {ref(t)}" for t in query.tests_for(ctx, node_id)] or ["- (none found)"]
            meta = _meta(
                "symbol",
                doc_id_for("symbol", node_id),
                [node_id],
                {node_id: n["content_hash"]},
                base,
                n["doc"],
                n["language"] or "python",
            )
            writer.write(symbol_note_path(node_id), meta, "\n".join(lines) + "\n")

        counts = {
            "files": len({n["path"] for n in nodes}),
            "modules": len(modules),
            "classes": sum(1 for n in nodes if n["kind"] == "class"),
            "functions": sum(1 for n in nodes if n["kind"] in ("function", "method")),
        }
        lines = [
            f"# {ctx.main_root.name}",
            "",
            f"Scope: {', '.join(f'`{s}`' for s in ctx.config.scope)} · Branch: `{ctx.branch}`"
            + (f" · Commit: `{base[:12]}`" if base else ""),
            "",
            "Files {files} · modules {modules} · classes {classes} · functions and methods "
            "{functions} · symbol notes {symbols}".format(**counts, symbols=len(symbols)),
            "",
            "Generated by `es init` from the code alone. Notes you edit are never overwritten.",
            "",
            "## Components",
        ]
        lines += [f"- {link(component_note_path(p), p)}" for p in sorted(package_modules)]
        if flags:
            lines += ["", "## Flagged code"]
            for node_id, (level, reason) in sorted(flags.items()):
                lines.append(f"- {ref(node_id)} — {level}: {reason}")
        meta = _meta("home", doc_id_for("home", "home"), [], {}, base, "")
        writer.write(HOME, meta, "\n".join(lines) + "\n")
        writer.remove_unwanted()
    return report


def _prefixes(node_id: str):
    parts = node_id.split(".")
    for i in range(len(parts) - 1, 0, -1):
        yield ".".join(parts[:i])
