"""Measure the latency of the `es-hook` pre-edit or post-edit gate as the client sees it.

Default: builds the fixture brain in a temporary folder, flags one node orange, and calls the
es-hook script N times as a subprocess with a recorded pre-edit payload.

With `--event post-edit`, each call first changes the file (untimed): the line given by
`--old-string` gets a trailing comment, then loses it again on the next call. So every timed call
re-indexes a real change, as after an agent's edit. The file is restored at the end.

    uv run python scripts/bench_hook.py [-n 200] [--event pre-edit|post-edit]
    uv run python scripts/bench_hook.py --repo /path/to/project --file app/x.py \
        --old-string "    return x"
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parent / "tests" / "fixtures" / "sample_repo"
ES_HOOK = Path(sys.executable).parent / "es-hook"
ES = Path(sys.executable).parent / "es"


def fixture_repo(tmp: Path) -> Path:
    repo = tmp / "repo"
    shutil.copytree(FIXTURE, repo)
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        [
            "-c",
            "user.name=bench",
            "-c",
            "user.email=bench@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "init",
        ],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True)
    subprocess.run(
        [str(ES), "init", "--scope", "apps/shop"], cwd=repo, check=True, capture_output=True
    )
    subprocess.run(
        [str(ES), "flag", "shop.pricing.rules.apply_pricing_rules", "orange", "--reason", "bench"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("-n", type=int, default=200)
    ap.add_argument("--repo", type=Path, help="an initialised repository (default: fixture)")
    ap.add_argument("--file", default="apps/shop/shop/pricing/rules.py")
    ap.add_argument("--old-string", default="    floor = _segment_floor(segment)")
    ap.add_argument("--event", choices=("pre-edit", "post-edit"), default="pre-edit")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        repo = args.repo.resolve() if args.repo else fixture_repo(Path(tmp))
        payload = json.dumps(
            {
                "session_id": "bench",
                "cwd": str(repo),
                "hook_event_name": "PreToolUse" if args.event == "pre-edit" else "PostToolUse",
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": str(repo / args.file),
                    "old_string": args.old_string,
                    "new_string": args.old_string,
                    "replace_all": False,
                },
            }
        )
        target = repo / args.file
        original = target.read_bytes()
        old = args.old_string.encode()
        if args.event == "post-edit" and original.count(old) != 1:
            sys.exit(f"--old-string must occur exactly once in {args.file}")
        times = []
        output = ""
        try:
            for i in range(args.n):
                if args.event == "post-edit":
                    changed = original.replace(old, old + b"  # bench") if i % 2 == 0 else original
                    target.write_bytes(changed)
                # a new session id every call, so the card cache does not hide the card cost
                data = payload.replace('"bench"', f'"bench-{i}"')
                start = time.perf_counter()
                proc = subprocess.run(
                    [str(ES_HOOK), "claude", args.event], input=data, capture_output=True, text=True
                )
                times.append((time.perf_counter() - start) * 1000)
                output = proc.stdout
        finally:
            target.write_bytes(original)
        times.sort()
        p95 = times[max(0, int(round(0.95 * len(times))) - 1)]
        print(
            f"event: {args.event}  calls: {len(times)}  median: {statistics.median(times):.1f} ms  "
            f"p95: {p95:.1f} ms  max: {times[-1]:.1f} ms"
        )
        print("last output:", (output.strip() or "(nothing)")[:300])


if __name__ == "__main__":
    main()
