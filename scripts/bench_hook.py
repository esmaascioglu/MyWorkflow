"""Measure the latency of the `es-hook` pre-edit gate as the client sees it.

Default: builds the fixture brain in a temporary folder, flags one node orange, and calls the
es-hook script N times as a subprocess with a recorded pre-edit payload.

    uv run python scripts/bench_hook.py [-n 200]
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
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        repo = args.repo.resolve() if args.repo else fixture_repo(Path(tmp))
        payload = json.dumps(
            {
                "session_id": "bench",
                "cwd": str(repo),
                "hook_event_name": "PreToolUse",
                "tool_name": "Edit",
                "tool_input": {
                    "file_path": str(repo / args.file),
                    "old_string": args.old_string,
                    "new_string": args.old_string,
                    "replace_all": False,
                },
            }
        )
        times = []
        output = ""
        for i in range(args.n):
            # a new session id every call, so the card cache does not hide the card cost
            data = payload.replace('"bench"', f'"bench-{i}"')
            start = time.perf_counter()
            proc = subprocess.run(
                [str(ES_HOOK), "claude", "pre-edit"], input=data, capture_output=True, text=True
            )
            times.append((time.perf_counter() - start) * 1000)
            output = proc.stdout
        times.sort()
        p95 = times[max(0, int(round(0.95 * len(times))) - 1)]
        print(
            f"calls: {len(times)}  median: {statistics.median(times):.1f} ms  "
            f"p95: {p95:.1f} ms  max: {times[-1]:.1f} ms"
        )
        print("last output:", (output.strip() or "(nothing)")[:300])


if __name__ == "__main__":
    main()
