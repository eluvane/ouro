"""Find current production sources affected through either revision's quoted imports."""
from __future__ import annotations

from contextlib import contextmanager
import posixpath
import re
import stat
import subprocess
from threading import Timer
from time import monotonic
from typing import TYPE_CHECKING

from ci_gate import valid_changed_path
from fast_check import PRODUCTION
from fast_check_graph import _relative
from ourosmith.limits import clean_env
from redundant_work_support import run_bounded
from repo_support import decode_source_text, sha256_bytes
from selfhost_module_cache import FileDigest, ModulePlan, quoted_import_targets, reverse_dependency_closure

if TYPE_CHECKING:
    from collections.abc import Callable, Collection
    from pathlib import Path

MAX_MODULES = 8192
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_EDGES = 65536
GIT_TIMEOUT = 30


def _git_env() -> dict[str, str]:
    return {**clean_env(), "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
            "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1"}


def _listing(root: Path, *args: str) -> bytes:
    result = run_bounded(["git", "-c", "core.fsmonitor=false", *args], cwd=root,
                         timeout_seconds=GIT_TIMEOUT, max_output_bytes=4 * 1024 * 1024,
                         env=_git_env(), capture_bytes=True)
    if result["status"] != "ok" or result["returncode"] != 0:
        raise ValueError(f"git {args[0]} failed ({result['status']}, {result['returncode']})")
    data = result["stdout"]
    if data and not data.endswith(b"\0"):
        raise ValueError(f"git {args[0]} returned a truncated path list")
    return data


@contextmanager
def _batch(root: Path):
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=root, env=_git_env(),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        deadline = Timer(GIT_TIMEOUT, proc.kill)
        deadline.start()
        try:
            yield proc
            proc.stdin.close()
            if proc.wait(timeout=GIT_TIMEOUT) != 0:
                raise ValueError("git cat-file failed or exceeded its time limit")
        finally:
            deadline.cancel()
            if proc.poll() is None:
                proc.kill()


def _read_blob(proc, oid: bytes, size: int) -> bytes:
    proc.stdin.write(oid + b"\n")
    proc.stdin.flush()
    if proc.stdout.readline(128) != oid + b" blob " + str(size).encode() + b"\n":
        raise ValueError("git cat-file returned a different object or size")
    data = proc.stdout.read(size)
    if len(data) != size or proc.stdout.read(1) != b"\n":
        raise ValueError("git cat-file returned a truncated blob")
    return data


def _source_name(name: str) -> str:
    if (len(name) > 4096 or not name.endswith(".ouro") or not valid_changed_path(name) or "\\" in name
            or ".git" in name.casefold().split("/")):
        raise ValueError(f"invalid Ouro source path {name!r}")
    return name


def _graph(names: Collection[str], read: Callable[[str], bytes], seeds: set[str]):
    roots = {name for name in names if name.startswith(PRODUCTION)}
    pending = sorted(roots, reverse=True)
    modules: dict[str, ModulePlan] = {}
    missing, visited, dependencies, present = set(), set(), set(), set()
    issues = []
    total_bytes = edge_count = edge_bytes = 0
    deadline = monotonic() + GIT_TIMEOUT

    def resolve(owner: str, spelling: str) -> str:
        nonlocal edge_count, edge_bytes
        path = _source_name(_relative(posixpath.dirname(owner), spelling))
        edge_count += 1
        edge_bytes += len(path.encode())
        if edge_count > MAX_EDGES or edge_bytes > MAX_TOTAL_BYTES:
            raise OverflowError("import graph exceeds edge limit")
        return path

    while pending:
        if monotonic() >= deadline:
            raise TimeoutError("import graph exceeds time limit")
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        if len(visited) > MAX_MODULES:
            raise ValueError("import graph exceeds module limit")
        if name not in names:
            missing.add(name)
            continue
        try:
            data = read(name)
            present.add(name)
            total_bytes += len(data)
            if total_bytes > MAX_TOTAL_BYTES:
                raise OverflowError("import graph exceeds source byte limit")
            edges = tuple(dict.fromkeys(quoted_import_targets(decode_source_text(data), name, resolve=resolve)))
        except FileNotFoundError:
            missing.add(name)
            continue
        except (OSError, ValueError) as error:
            issues.append(f"{name}: {error}")
            continue
        digest = sha256_bytes(data)
        modules[name] = ModulePlan(name, FileDigest(name, digest, len(data)), edges, (), digest)
        dependencies.update(edges)
        pending.extend(edges)
    for name in sorted(missing.intersection(dependencies | (roots - seeds))):
        issues.append(f"{name}: missing Ouro source")
    affected = reverse_dependency_closure(sorted(seeds), sorted(modules), modules)
    return roots.intersection(affected), roots.intersection(present), issues


def _base_graph(root: Path, base: str, seeds: set[str]):
    if not re.fullmatch(r"[a-f0-9]{40}", base) or base == "0" * 40:
        raise ValueError("expected a full base commit SHA")
    files = {}
    for row in _listing(root, "ls-tree", "-rlz", base + "^{commit}", "--").split(b"\0"):
        if row.endswith(b".ouro"):
            metadata, name = row.split(b"\t", 1)
            mode, kind, oid, size = metadata.split()
            files[_source_name(name.decode())] = mode, kind, oid, size
    with _batch(root) as proc:
        def read(name):
            mode, kind, oid, raw_size = files[name]
            if mode not in (b"100644", b"100755") or kind != b"blob" or not re.fullmatch(rb"[0-9a-f]{40}", oid):
                raise ValueError("expected a regular Git blob")
            size = int(raw_size)
            if not 0 <= size <= MAX_FILE_BYTES:
                raise ValueError("source exceeds file byte limit")
            try:
                return _read_blob(proc, oid, size)
            except (OSError, ValueError) as error:
                raise RuntimeError(f"cannot read Git blob for {name}: {error}") from error

        return _graph(files, read, seeds)


def _worktree_graph(root: Path, seeds: set[str]):
    listing = _listing(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.ouro")
    names = {_source_name(item.decode()) for item in listing.split(b"\0") if item}

    def read(name):
        path = root / name
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or path.resolve(strict=True) != path:
            raise ValueError("expected a regular file inside the checkout")
        if info.st_size > MAX_FILE_BYTES:
            raise ValueError("source exceeds file byte limit")
        with path.open("rb") as stream:
            data = stream.read(info.st_size + 1)
        after = path.lstat()
        if (len(data) != info.st_size or info.st_size != after.st_size or info.st_ino != after.st_ino
                or info.st_mtime_ns != after.st_mtime_ns or info.st_ctime_ns != after.st_ctime_ns):
            raise ValueError("source changed during import discovery")
        return data

    return _graph(names, read, seeds)


def import_impact(root: Path, base: str, changed: list[str]) -> dict:
    try:
        seeds = {_source_name(name) for name in changed if name.endswith(".ouro")}
        if not seeds:
            return {"roots": [], "issues": []}
        root = root.resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as error:
        return {"roots": [], "issues": [str(error)]}
    issues, affected, current = [], set(), set()
    # Joining edges before traversal can invent a path that existed in neither snapshot.
    for label, probe, args in (("base", _base_graph, (root, base, seeds)), ("worktree", _worktree_graph, (root, seeds))):
        try:
            roots, present, errors = probe(*args)
            affected.update(roots)
            if label == "worktree":
                current = present
            issues.extend(f"{label}: {error}" for error in errors)
        except (OSError, OverflowError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            issues.append(f"{label}: {error}")
    return {"roots": sorted(affected & current), "issues": sorted(issues)}
