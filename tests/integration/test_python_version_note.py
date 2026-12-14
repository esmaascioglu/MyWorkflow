"""Sprint 5 step 12 (Sphinx run): `ast` reads the syntax of the Python that runs EsWorkflow. A
project that asks for a newer Python gets a note that says so when its files do not parse."""

from esworkflow.brain import init_brain
from esworkflow.graph.index import full_index, required_python, sync_with_git

BROKEN = "apps/shop/shop/modern.py"


def _project(repo, spec: str) -> None:
    (repo / "pyproject.toml").write_text(f'[project]\nname = "shop"\nrequires-python = "{spec}"\n')
    # stands for syntax newer than the running Python (PEP 695 on 3.11): no Python parses it
    (repo / BROKEN).write_text("type Alias[T] = list[T] ::\n")


def _notes(report) -> list[str]:
    return [n for n in report.notes if "did not parse with Python" in n]


def test_a_newer_required_python_is_named(sample_repo):
    _project(sample_repo, ">=3.99,<4")
    ctx = init_brain(sample_repo, scopes=["apps/shop"]).ctx
    report = full_index(ctx)
    [note] = _notes(report)
    assert note.startswith("1 Python file(s)") and ">=3.99,<4 (pyproject.toml)" in note
    assert "--python 3.99" in note
    # the next catch-up still says it: the file keeps its error until it parses
    assert _notes(sync_with_git(ctx))
    ctx.close()


def test_no_note_when_the_running_python_is_new_enough(sample_repo):
    _project(sample_repo, ">=3.8")
    ctx = init_brain(sample_repo, scopes=["apps/shop"]).ctx
    report = full_index(ctx)
    error = ctx.conn.execute("SELECT error FROM files WHERE path = ?", (BROKEN,)).fetchone()[0]
    assert error  # the file is a syntax error, but the running Python is the one asked for
    assert not _notes(report)
    ctx.close()


def test_no_note_without_syntax_errors(sample_repo):
    (sample_repo / "pyproject.toml").write_text('[project]\nrequires-python = ">=3.99"\n')
    ctx = init_brain(sample_repo, scopes=["apps/shop"]).ctx
    assert not _notes(full_index(ctx))
    ctx.close()


def test_required_python_reads_the_lowest_bound(sample_repo):
    ctx = init_brain(sample_repo, scopes=["apps/shop"]).ctx
    for spec, low in ((">=3.12", (3, 12)), ("~=3.13.1", (3, 13)), (">3.11, !=3.12.0", (3, 11))):
        (sample_repo / "pyproject.toml").write_text(f'[project]\nrequires-python = "{spec}"\n')
        assert required_python(ctx)[0] == low
    (sample_repo / "pyproject.toml").write_text("not toml [")
    assert required_python(ctx) is None
    ctx.close()
