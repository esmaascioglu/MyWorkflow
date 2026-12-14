"""Which tsconfig governs a file: `files`, `include` and `exclude` decide, nearest first
(sprint 5 step 12: a demo package beside the project was resolved through the project's
aliases although the project's `include` left it out)."""

import json

from esworkflow.graph.lang.typescript.tsconfig import Configs


def _write(root, rel, data):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def test_include_leaves_a_folder_to_no_config(tmp_path):
    _write(tmp_path, "tsconfig.json", {"include": ["src/**/*", "tests"]})
    configs = Configs(tmp_path, (".",))
    assert configs.governing("src/a/b.ts").path == "tsconfig.json"
    assert configs.governing("tests/x.test.ts").path == "tsconfig.json"
    assert configs.governing("examples/demo/app.jsx") is None


def test_exclude_and_files(tmp_path):
    _write(
        tmp_path,
        "web/tsconfig.json",
        {"files": ["tools/gen.ts"], "include": ["src"], "exclude": ["src/legacy"]},
    )
    configs = Configs(tmp_path, (".",))
    assert configs.governing("web/src/a.ts").path == "web/tsconfig.json"
    assert configs.governing("web/src/legacy/old.ts") is None
    assert configs.governing("web/tools/gen.ts").path == "web/tsconfig.json"
    assert configs.governing("web/tools/other.ts") is None


def test_files_without_include_takes_in_only_the_files(tmp_path):
    _write(tmp_path, "tsconfig.json", {"files": ["main.ts"]})
    configs = Configs(tmp_path, (".",))
    assert configs.governing("main.ts") is not None
    assert configs.governing("src/a.ts") is None


def test_a_parent_config_takes_over_when_the_nearest_leaves_the_file_out(tmp_path):
    _write(tmp_path, "tsconfig.json", {})
    _write(tmp_path, "pkg/tsconfig.json", {"include": ["src"]})
    configs = Configs(tmp_path, (".",))
    assert configs.governing("pkg/src/a.ts").path == "pkg/tsconfig.json"
    assert configs.governing("pkg/scripts/b.ts").path == "tsconfig.json"


def test_no_lists_cover_the_folder_but_not_node_modules(tmp_path):
    _write(tmp_path, "tsconfig.json", {"extends": "./base.json"})
    configs = Configs(tmp_path, (".",))
    assert configs.governing("any/where/a.ts") is not None
    assert configs.governing("a/node_modules/x/index.js") is None


def test_a_broken_config_still_governs(tmp_path):
    (tmp_path / "tsconfig.json").write_text("{ not json")
    configs = Configs(tmp_path, (".",))
    assert configs.governing("src/a.ts").error is not None
