"""Generate a large synthetic Python project for performance measurements (sprint 4 step 7).

    uv run python scripts/make_synthetic_repo.py /tmp/synth [--files 2000] [--functions 10]

Packages `pkg000` ... hold modules `mod00` ... with `--functions` functions each and one class
with two methods. Every function calls two functions of other modules (imported by name), and
every 10th function also calls the hub `pkg000.mod00.hub`, so the hub has about a tenth of all
functions as callers. The result is committed to a fresh git repository. The code is plain text
generated here; it is never imported or run.
"""

from __future__ import annotations

import argparse
import random
import subprocess
from pathlib import Path

PER_PACKAGE = 50


def module_name(i: int) -> tuple[str, str]:
    return f"pkg{i // PER_PACKAGE:03d}", f"mod{i % PER_PACKAGE:02d}"


def generate(root: Path, files: int, functions: int, seed: int = 7) -> dict:
    rng = random.Random(seed)
    src = root / "src"
    total = 0
    for i in range(files):
        package, module = module_name(i)
        folder = src / package
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "__init__.py").touch()
        imports: dict[str, set[str]] = {}
        bodies = []
        if i == 0:
            bodies.append(
                'def hub(x):\n    """The function everything calls."""\n    return x + 1\n'
            )
            total += 1
        for f in range(functions):
            calls = []
            for _ in range(2):
                j = rng.randrange(files)
                if j == i:
                    continue
                p2, m2 = module_name(j)
                g = rng.randrange(functions)
                imports.setdefault(f"{p2}.{m2}", set()).add(f"f{g:02d}")
                calls.append(f"f{g:02d}(x)")
            if f % 10 == 0 and i != 0:
                imports.setdefault("pkg000.mod00", set()).add("hub")
                calls.append("hub(x)")
            body = "\n".join(f"    x = {c}" for c in calls) or "    pass"
            bodies.append(
                f"def f{f:02d}(x):\n"
                f'    """Step {f} of module {package}.{module}."""\n'
                f"{body}\n"
                f"    return x * {f + 1}\n"
            )
            total += 1
        bodies.append(
            f"class Worker{i}:\n"
            f"    def run(self, x):\n        return f00(x)\n\n"
            f"    def stop(self):\n        return None\n"
        )
        total += 2
        imports.setdefault(f"{package}.{module}", set())
        lines = [
            f"from {mod} import {', '.join(sorted(names))}"
            for mod, names in sorted(imports.items())
            if names and mod != f"{package}.{module}"
        ]
        (folder / f"{module}.py").write_text("\n".join(lines) + "\n\n\n" + "\n\n".join(bodies))
    return {"files": files, "functions": total}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("target", type=Path)
    parser.add_argument("--files", type=int, default=2000)
    parser.add_argument("--functions", type=int, default=10)
    args = parser.parse_args()
    if args.target.exists() and any(args.target.iterdir()):
        raise SystemExit(f"{args.target} is not empty")
    args.target.mkdir(parents=True, exist_ok=True)
    stats = generate(args.target, args.files, args.functions)
    git = ["git", "-c", "user.name=synth", "-c", "user.email=synth@example.invalid",
           "-c", "commit.gpgsign=false"]  # fmt: skip
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=args.target, check=True)
    subprocess.run(["git", "add", "-A"], cwd=args.target, check=True)
    subprocess.run([*git, "commit", "-qm", "synthetic"], cwd=args.target, check=True)
    print(f"{stats['files']} modules, {stats['functions']} functions and methods in {args.target}")


if __name__ == "__main__":
    main()
