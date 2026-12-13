"""The language registry (sprint 5 step 3)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from esworkflow import config
from esworkflow.graph import lang
from esworkflow.graph.index import collect_files, resolve_full
from esworkflow.graph.model import ParsedFile
from esworkflow.graph.scope import in_scope


def test_language_for_by_extension():
    python = lang.language_for("apps/shop/shop/models.py")
    assert python is not None and python.name == "python" and python.family == "python"
    assert lang.language_for("SHOP/MODELS.PY") is python  # extensions compare lowercase
    assert lang.language_for("README.md") is None
    assert lang.language_for("Makefile") is None
    assert lang.language_for(None) is None


def test_python_adapter_keeps_the_sprint_rules():
    python = lang.REGISTRY["python"]
    assert python.available() and python.install_hint is None
    assert python.module_id("apps/shop/shop/__init__.py", ["apps/shop"], []) == "shop"
    assert python.is_test_file("tests/test_rules.py")
    assert python.is_test_file("tests/rules_test.py")
    assert not python.is_test_file("shop/rules.py")
    assert python.is_test_node("tests.test_rules.test_floor", "function", "tests/test_rules.py")
    assert not python.is_test_node("tests.test_rules.helper", "function", "tests/test_rules.py")
    pf = python.parse(b"def f():\n    return 1\n", "m.py", "m")
    assert [n.id for n in pf.nodes] == ["m", "m.f"] and pf.language == "python"
    broken = python.parse(b"\xff\xfe\x00bad", "b.py", "b")
    assert broken.error and not broken.nodes


def test_check_names_validates_and_lists_known_languages():
    assert lang.check_names(["Python", "python"]) == ("python",)
    with pytest.raises(lang.UnknownLanguage) as exc:
        lang.check_names(["python", "cobol"])
    assert "cobol" in str(exc.value) and "python" in str(exc.value)


def test_config_languages_default_and_errors(tmp_path):
    assert config.from_dict({}).languages == ("python",)
    assert config.from_dict({}).to_dict()["project"]["languages"] == ["python"]
    data = {"project": {"languages": ["python"]}}
    assert config.from_dict(data).to_dict()["project"]["languages"] == ["python"]
    with pytest.raises(ValueError, match="known languages: .*python"):
        config.from_dict({"project": {"languages": ["klingon"]}})


def test_files_of_languages_not_enabled_are_out_of_scope(brain):
    (brain.repo / "apps/shop/web.ts").write_text("export const a = 1;\n")
    assert in_scope(brain.ctx, "apps/shop/shop/models.py")
    assert not in_scope(brain.ctx, "apps/shop/web.ts")
    assert not in_scope(brain.ctx, "apps/shop/notes.md")
    assert "apps/shop/web.ts" not in collect_files(brain.ctx)
    brain.ctx.config = replace(brain.ctx.config, languages=())
    assert not in_scope(brain.ctx, "apps/shop/shop/models.py")
    assert collect_files(brain.ctx) == []


def test_resolve_full_groups_files_by_family(monkeypatch):
    calls = []

    class Fake:
        name = family = "fake"
        extensions = (".fake",)
        install_hint = None

        def resolver(self):
            def resolve(files, known, *, lookup_module=None):
                calls.append([pf.path for pf in files])
                from esworkflow.graph.lang.python.resolve import Resolution

                return Resolution(edges=[], external={"fake:x": "module"})

            return resolve

    monkeypatch.setitem(lang.REGISTRY, "fake", Fake())
    py = ParsedFile("a.py", "a", [], [], None)
    fake = ParsedFile("b.fake", "b", [], [], None, language="fake")
    result = resolve_full([py, fake], set())
    assert calls == [["b.fake"]]
    assert result.external == {"fake:x": "module"}
