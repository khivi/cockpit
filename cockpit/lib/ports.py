from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Listener:
    pid: int
    command: str
    port: str
    cwd: Path | None = None


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _lsof(args: list[str], *, partial_ok: bool = False) -> str | None:
    proc = _run(["lsof", *args])
    if proc is None:
        return None
    # lsof exits 1 for both "nothing matched" and errors; empty output is the clean case.
    if proc.returncode == 0 or (
        proc.returncode == 1 and (partial_ok or not proc.stdout.strip())
    ):
        return proc.stdout
    return None


def _fields(out: str) -> list[dict[str, list[str]]]:
    procs: list[dict[str, list[str]]] = []
    for line in out.splitlines():
        if not line:
            continue
        if line[0] == "p":
            procs.append({})
        if procs:
            procs[-1].setdefault(line[0], []).append(line[1:])
    return procs


def all_listeners() -> list[Listener] | None:
    """None: lsof could not be asked. []: nothing listening."""
    out = _lsof(["-nP", "-iTCP", "-sTCP:LISTEN", "-Fpcn"])
    if out is None:
        return None
    sockets = {
        p["p"][0]: (
            p.get("c", ["?"])[0],
            sorted({n.rsplit(":", 1)[-1] for n in p.get("n", [])}),
        )
        for p in _fields(out)
    }
    if not sockets:
        return []
    cwd_out = _lsof(
        ["-a", "-d", "cwd", "-p", ",".join(sockets), "-Fpn"], partial_ok=True
    )
    if cwd_out is None:
        return None
    cwds: dict[str, Path] = {}
    for p in _fields(cwd_out):
        cwd = Path(p.get("n", [""])[0])
        if cwd.is_absolute():
            cwds[p["p"][0]] = cwd
    return [
        Listener(int(pid), command, port, cwds.get(pid))
        for pid, (command, ports) in sockets.items()
        for port in ports
    ]


def _within(path: Path | None, root: Path) -> bool:
    return path is not None and (path == root or root in path.parents)


def listeners_under(root: Path) -> list[Listener] | None:
    found = all_listeners()
    if found is None:
        return None
    root = root.resolve()
    return [x for x in found if _within(x.cwd, root)]


_PUBLISHED = re.compile(r":(\d+)->")


def docker_published() -> dict[str, str]:
    """Host port -> container name; {} when docker is absent or fails."""
    if not shutil.which("docker"):
        return {}
    proc = _run(["docker", "ps", "--format", "{{.Names}}\t{{.Ports}}"])
    if proc is None or proc.returncode != 0:
        return {}
    out: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        name, _, published = line.partition("\t")
        for port in _PUBLISHED.findall(published):
            out.setdefault(port, name)
    return out


def holders(
    port: int,
    listeners: list[Listener],
    worktrees: dict[Path, str],
    docker: dict[str, str],
) -> list[str]:
    key = str(port)
    if key in docker:
        return [f"docker {docker[key]}"]
    deepest_first = sorted(worktrees.items(), key=lambda kv: -len(kv[0].parts))
    labels: list[str] = []
    for x in listeners:
        if x.port != key:
            continue
        owner = next((lbl for p, lbl in deepest_first if _within(x.cwd, p)), None)
        label = (
            f"worktree {owner} ({x.command}, pid {x.pid})"
            if owner is not None
            else f"{x.command} (pid {x.pid})"
        )
        if label not in labels:
            labels.append(label)
    return labels


def describe(listeners: list[Listener]) -> str:
    return ", ".join(f":{x.port} {x.command} (pid {x.pid})" for x in listeners)


def close_warning(worktree: Path) -> str | None:
    listeners = listeners_under(worktree)
    if not listeners:
        return None
    return "still listening from this worktree, close does not stop it: " + describe(
        listeners
    )
