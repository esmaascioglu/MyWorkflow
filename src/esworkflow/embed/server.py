"""Start a local embedding server that is down, with the command the developer configured.

A model in `[embed.models.<key>]` may set `start_command` (a list of arguments, or one string
split like a shell would). When the server at `base_url` does not answer and the URL is local,
the command runs once, detached (its own session, output in `.es/logs/embed-server.log`), and
the caller waits until the server answers or the wait runs out.

Only the CLI and the MCP server call `ensure_running`, never a hook and never the library on its
own. The command comes only from `.es/config.toml`, which the developer writes and git ignores;
text from the indexed repository never reaches it. Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from esworkflow.timeutil import utc_now

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
START_GRACE_SECONDS = 90  # a start newer than this is not repeated; the server may be loading
POLL_SECONDS = 0.5


def start_command(cfg: dict) -> list[str] | None:
    raw = cfg.get("start_command")
    if not raw:
        return None
    if isinstance(raw, str):
        args = shlex.split(raw)
    elif isinstance(raw, list):
        args = [str(a) for a in raw]
    else:
        return None
    args = [os.path.expanduser(a) if a.startswith("~") else a for a in args]
    return args or None


def is_local(base_url: str) -> bool:
    return (urlsplit(base_url).hostname or "") in LOCAL_HOSTS


def is_up(base_url: str, timeout: float = 1.0) -> bool:
    """True when the server answers HTTP. 503 means it is still loading its model."""
    url = base_url.rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout):
            return True
    except urllib.error.HTTPError as exc:
        return exc.code != 503
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _stamp(ctx, args: list[str]) -> Path:
    digest = hashlib.sha1("\0".join(args).encode("utf-8")).hexdigest()[:10]
    return ctx.brain / "run" / f"embed-start-{digest}"


def _recently_started(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < START_GRACE_SECONDS
    except OSError:
        return False


def _log(ctx, text: str) -> None:
    try:
        logs = ctx.brain / "logs"
        logs.mkdir(mode=0o700, exist_ok=True)
        with open(logs / "embed-server.log", "a", encoding="utf-8") as fh:
            fh.write(f"--- {utc_now()} {text}\n")
    except OSError:
        pass


def _launch(ctx, args: list[str], popen: Callable) -> str | None:
    """Run the command detached. Returns an error message, or None when it started."""
    program = args[0]
    if os.sep not in program and shutil.which(program) is None:
        return f"start_command program {program!r} is not on PATH"
    logs = ctx.brain / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    stamp = _stamp(ctx, args)
    stamp.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        with open(logs / "embed-server.log", "a", encoding="utf-8") as out:
            out.write(f"--- {utc_now()} start: {shlex.join(args)}\n")
            out.flush()
            popen(
                args,
                cwd=ctx.root,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                start_new_session=True,
            )
    except OSError as exc:
        return f"start_command failed: {type(exc).__name__}: {exc}"
    stamp.write_text(utc_now() + "\n", encoding="utf-8")
    return None


def ensure_running(
    ctx,
    keys: list[str] | None = None,
    *,
    wait_seconds: float = 30.0,
    popen: Callable = subprocess.Popen,
    up: Callable[[str], bool] = is_up,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """Start the servers that are down and have a `start_command`: those of `keys`, or by
    default those of the configured roles. Returns one line per server it acted on. Never
    raises."""
    try:
        return _ensure(ctx, keys, wait_seconds, popen, up, sleep)
    except Exception as exc:  # noqa: BLE001 - starting a helper must never break a command
        _log(ctx, f"ensure_running failed: {type(exc).__name__}: {exc}")
        return [f"embedding server: could not start ({type(exc).__name__}: {exc})"]


def _ensure(ctx, keys, wait_seconds, popen, up, sleep) -> list[str]:
    if keys is None:
        if not ctx.config.embed_roles:
            return []
        from esworkflow.embed.models import plan

        keys = list(plan(ctx))
    models = ctx.config.embed_models
    messages: list[str] = []
    waiting: dict[str, str] = {}  # base_url -> model key
    started: set[tuple[str, ...]] = set()
    for key in keys:
        cfg = models.get(key) or {}
        base_url = str(cfg.get("base_url") or "")
        args = start_command(cfg)
        if not base_url or args is None or base_url in waiting or up(base_url):
            continue
        if not is_local(base_url):
            messages.append(f"{key}: not started, {base_url} is not on this machine")
            continue
        waiting[base_url] = key
        if tuple(args) in started or _recently_started(_stamp(ctx, args)):
            continue  # this command already runs (or was just started) for another model
        error = _launch(ctx, args, popen)
        if error:
            del waiting[base_url]
            messages.append(f"{key}: {error}")
            _log(ctx, f"{key}: {error}")
            continue
        started.add(tuple(args))
        messages.append(f"{key}: started the embedding server")
    deadline = time.monotonic() + wait_seconds
    while waiting and time.monotonic() < deadline:
        for base_url in [u for u in waiting if up(u)]:
            del waiting[base_url]
        if waiting:
            sleep(POLL_SECONDS)
    for base_url, key in waiting.items():
        line = (
            f"{key}: {base_url} did not answer within {wait_seconds:.0f}s "
            "(see .es/logs/embed-server.log); keyword search still works"
        )
        messages.append(line)
        _log(ctx, line)
    return messages
