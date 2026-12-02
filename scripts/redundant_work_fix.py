"""Guarded source application for the structural analyzer's literal-list proof.

Source replacement has stronger metadata and race requirements than the shared
JSON report writer. Linux metadata is checked here; unsupported hosts refuse.
The final compare and rename are separate operations, not a filesystem CAS.
"""
from __future__ import annotations

import ast
import hashlib
import io
import os
import stat
import sys
import tempfile
import time
import tokenize
from pathlib import Path

from structural_quality_python_work import python_redundant_work


_RULE = "STRUCT_PY_LITERAL_CONCAT"


class _Refused(ValueError):
    pass


def _fingerprint(metadata):
    return (metadata.st_dev, metadata.st_ino, metadata.st_mode, metadata.st_nlink,
            metadata.st_uid, metadata.st_gid, metadata.st_size,
            metadata.st_mtime_ns, metadata.st_ctime_ns)


def _installed_identity(metadata):
    return _fingerprint(metadata)[:-1]


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _read(fd, limit):
    os.lseek(fd, 0, os.SEEK_SET)
    chunks, count = [], 0
    while count <= limit:
        chunk = os.read(fd, min(65536, limit + 1 - count))
        if not chunk:
            break
        chunks.append(chunk)
        count += len(chunk)
    if count > limit:
        raise _Refused("source exceeds the configured byte limit")
    return b"".join(chunks)


def _attributes(fd):
    names = sorted(os.listxattr(fd))
    if len(names) > 256:
        raise _Refused("too many source metadata attributes to preserve within bounds")
    result, total = {}, 0
    for name in names:
        value = os.getxattr(fd, name)
        total += len(value)
        if total > 1024 * 1024:
            raise _Refused("source metadata exceeds the preservation byte limit")
        result[name] = value
    return result


def _source_path(path, root):
    root = root.resolve(strict=True)
    candidate = path if path.is_absolute() else root / path
    if ".." in candidate.parts or not candidate.is_relative_to(root):
        raise _Refused("source is outside the repository root or has parent traversal")
    parent = root
    directories = [(root, root.lstat())]
    for part in candidate.relative_to(root).parts[:-1]:
        parent /= part
        current = parent.lstat()
        if not stat.S_ISDIR(current.st_mode) or stat.S_ISLNK(current.st_mode):
            raise _Refused("source parent is not a real directory")
        directories.append((parent, current))
    return candidate, root, directories


def _check_directories(directories):
    for directory, previous in directories:
        current = directory.lstat()
        if not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (previous.st_dev, previous.st_ino):
            raise _Refused("source parent changed during fix preparation")


def _check_source(path, fd, original, expected, attributes, limit):
    current = path.lstat()
    if _fingerprint(current) != _fingerprint(original) or _fingerprint(os.fstat(fd)) != _fingerprint(original):
        raise _Refused("source identity or metadata changed during fix preparation")
    if _read(fd, limit) != expected or _attributes(fd) != attributes:
        raise _Refused("source bytes or metadata changed during fix preparation")
    if _fingerprint(path.lstat()) != _fingerprint(original):
        raise _Refused("source changed while verifying the prepared fix")


def _verify_installed(path, expected_stat, data, attributes, limit):
    current = path.lstat()
    if _installed_identity(current) != _installed_identity(expected_stat):
        raise _Refused("installed source identity or metadata changed concurrently")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        if (_fingerprint(os.fstat(fd)) != _fingerprint(current)
                or _read(fd, limit) != data or _attributes(fd) != attributes
                or _fingerprint(path.lstat()) != _fingerprint(current)):
            raise _Refused("unexpected concurrent source bytes or metadata preserved")
    finally:
        os.close(fd)


def _stage(path, data, original, attributes, *, recovery=False):
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.redundant-work-", dir=path.parent)
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
        stage_stat = os.fstat(fd)
        if (stage_stat.st_uid, stage_stat.st_gid) != (original.st_uid, original.st_gid):
            os.fchown(fd, original.st_uid, original.st_gid)
        os.fchmod(fd, stat.S_IMODE(original.st_mode))
        for name in os.listxattr(fd):
            if name not in attributes:
                os.removexattr(fd, name)
        for name, value in attributes.items():
            os.setxattr(fd, name, value)
        modified = original.st_mtime_ns if recovery else max(time.time_ns(), original.st_mtime_ns + 1)
        os.utime(fd, ns=(original.st_atime_ns, modified))
        os.fsync(fd)
        current = os.fstat(fd)
        if ((current.st_mode, current.st_uid, current.st_gid) != (original.st_mode, original.st_uid, original.st_gid)
                or _attributes(fd) != attributes):
            raise _Refused("cannot preserve source permissions, ownership or extended metadata")
        if _read(fd, len(data)) != data:
            raise OSError("prepared source bytes failed verification")
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    else:
        return staged, current
    finally:
        os.close(fd)


def _key(finding):
    return tuple(finding.get(key) for key in ("rule_id", "file", "line", "end_line", "column", "snippet"))


def _candidate(relative, source, requested):
    tree = ast.parse(source, filename=relative)
    compile(tree, relative, "exec", dont_inherit=True)
    before = python_redundant_work(relative, source, tree=tree)
    genuine = {_key(row): row for row in before if row["rule_id"] == _RULE and row.get("safe_fix")}
    selected = {}
    for row in requested:
        if not isinstance(row, dict):
            raise _Refused("malformed supplied finding")
        if row.get("safe_fix") is None:
            continue
        if (any(not isinstance(row.get(key), str) for key in ("rule_id", "file", "snippet"))
                or any(type(row.get(key)) is not int or row[key] < 1 for key in ("line", "end_line", "column"))):
            raise _Refused("malformed supplied rewrite location or source evidence")
        if row.get("rule_id") != _RULE or row.get("confidence") != "PROVEN":
            raise _Refused("the supplied automatic rewrite is not an approved proven rule")
        key = _key(row)
        derived = genuine.get(key)
        if derived is None or derived["safe_fix"] != row["safe_fix"]:
            raise _Refused("supplied rewrite does not match evidence rederived from current source")
        selected[key] = derived
    ordered = sorted(selected.values(), key=lambda row: (row["safe_fix"]["start"], row["safe_fix"]["end"]))
    cursor = 0
    for row in ordered:
        fix = row["safe_fix"]
        if fix["start"] < cursor or source[fix["start"]:fix["end"]] != fix["expected"]:
            raise _Refused("overlapping or stale automatic rewrite spans")
        cursor = fix["end"]
    candidate = source
    for row in reversed(ordered):
        fix = row["safe_fix"]
        candidate = candidate[:fix["start"]] + fix["replacement"] + candidate[fix["end"]:]
    parsed = ast.parse(candidate, filename=relative)
    compile(parsed, relative, "exec", dont_inherit=True)
    after = python_redundant_work(relative, candidate, tree=parsed)
    remaining = sum(row["rule_id"] == _RULE and bool(row.get("safe_fix")) for row in after)
    if remaining != len(genuine) - len(ordered):
        raise _Refused("candidate reanalysis did not eliminate exactly the selected findings")
    return candidate, ordered, after, before


def apply_python_fixes(path: Path, root: Path, expected_sha: str, findings: list[dict],
                       max_source_bytes: int = 2 * 1024 * 1024) -> dict:
    """Reprove edits and atomically install validated bytes without executing them."""
    result = {"status": "ok", "changed": False, "fixes": [], "issues": [], "findings": [], "sha256": ""}
    relative, phase = str(path), "fix-preflight"
    fd, staged, recovery, installed_stat = None, None, None, None
    original_bytes = candidate_bytes = rollback_bytes = None
    retain_recovery = False
    try:
        if not sys.platform.startswith("linux") or not hasattr(os, "O_NOFOLLOW"):
            raise _Refused("automatic source replacement requires supported Linux ownership/xattr/ACL metadata")
        if type(max_source_bytes) is not int or max_source_bytes <= 0:
            raise _Refused("invalid source byte limit")
        if not isinstance(findings, list):
            raise _Refused("supplied findings must be a list")
        path, root, directories = _source_path(Path(path), Path(root))
        relative = path.relative_to(root).as_posix()
        original = path.lstat()
        if not stat.S_ISREG(original.st_mode) or original.st_nlink != 1:
            raise _Refused("source must be a regular, non-symlink file with one hard link")
        if not original.st_mode & 0o222 or original.st_mode & (stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX):
            raise _Refused("source is read-only or has unsupported special permission bits")
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
        if _fingerprint(os.fstat(fd)) != _fingerprint(original):
            raise _Refused("source changed while opening it")
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise _Refused("source is locked by another cooperating writer") from exc
        original_bytes = _read(fd, max_source_bytes)
        rollback_bytes = original_bytes
        result["sha256"] = _hash(original_bytes)
        if result["sha256"] != expected_sha:
            raise _Refused("source hash no longer matches the analyzed snapshot")
        attributes = _attributes(fd)
        _check_source(path, fd, original, original_bytes, attributes, max_source_bytes)
        encoding, _ = tokenize.detect_encoding(io.BytesIO(original_bytes).readline)
        source = original_bytes.decode(encoding)
        if source.encode(encoding) != original_bytes:
            raise _Refused("source encoding does not round-trip exactly")
        candidate, selected, after, before = _candidate(relative, source, findings)
        result["findings"] = before
        if not selected:
            return result
        candidate_bytes = candidate.encode(encoding)
        if len(candidate_bytes) > max_source_bytes:
            raise _Refused("candidate exceeds the configured source byte limit")
        phase = "fix-stage"
        staged, staged_stat = _stage(path, candidate_bytes, original, attributes)
        recovery, recovery_stat = _stage(path, original_bytes, original, attributes, recovery=True)
        recovery_attributes = attributes
        _check_directories(directories)
        _verify_installed(staged, staged_stat, candidate_bytes, attributes, max_source_bytes)
        _check_source(path, fd, original, original_bytes, attributes, max_source_bytes)
        phase = "fix-replace"
        os.replace(staged, path)
        staged = None
        installed_stat = staged_stat
        result["changed"] = True
        phase = "fix-recheck"
        # The old descriptor can still detect an in-place edit to the replaced inode.
        observed_original = _read(fd, max_source_bytes)
        if observed_original != original_bytes:
            concurrent_attributes = _attributes(fd)
            concurrent_recovery, concurrent_stat = _stage(path, observed_original, os.fstat(fd), concurrent_attributes, recovery=True)
            recovery.unlink()
            recovery = concurrent_recovery
            recovery_stat, recovery_attributes = concurrent_stat, concurrent_attributes
            rollback_bytes = observed_original
            raise OSError("the original inode changed during replacement; recovery is required")
        installed = path.lstat()
        if _installed_identity(installed) != _installed_identity(staged_stat):
            raise OSError("installed source identity or metadata changed concurrently")
        installed_stat = installed
        _verify_installed(path, installed_stat, candidate_bytes, attributes, max_source_bytes)
        result["sha256"] = _hash(candidate_bytes)
        result["findings"] = after
        result["fixes"] = [{"rule_id": row["rule_id"], "file": relative, "line": row["line"],
                            "end_line": row["end_line"], "before": row["safe_fix"]["expected"],
                            "after": row["safe_fix"]["replacement"], "proof": row["safe_fix"]["proof"]}
                           for row in selected]
    except (OSError, ValueError, SyntaxError, LookupError, RecursionError, tokenize.TokenError) as exc:
        result["status"] = "refused" if isinstance(exc, _Refused) else "error"
        result["issues"].append({"file": relative, "phase": phase, "message": str(exc)})
        if result["changed"] and recovery is not None:
            result["sha256"] = ""
            result["findings"] = []
            retain_recovery = True
            try:
                _verify_installed(path, installed_stat, candidate_bytes, attributes, max_source_bytes)
                _verify_installed(recovery, recovery_stat, rollback_bytes, recovery_attributes, max_source_bytes)
                os.replace(recovery, path)
                recovery = None
                _verify_installed(path, recovery_stat, rollback_bytes, recovery_attributes, max_source_bytes)
                result["changed"] = False
                result["sha256"] = _hash(rollback_bytes)
                if rollback_bytes == original_bytes:
                    result["findings"] = before
            except (OSError, ValueError, RecursionError) as rollback:
                result["issues"].append({"file": relative, "phase": "fix-rollback", "message": str(rollback)})
        if retain_recovery and recovery is not None:
            result["issues"].append({"file": relative, "phase": "fix-recovery",
                                     "message": "original bytes retained at " + recovery.relative_to(root).as_posix()})
    finally:
        if fd is not None:
            os.close(fd)
        if staged is not None:
            try:
                staged.unlink(missing_ok=True)
            except OSError as cleanup:
                result["status"] = "error"
                result["issues"].append({"file": relative, "phase": "fix-cleanup", "message": str(cleanup)})
        if recovery is not None and not retain_recovery:
            try:
                recovery.unlink(missing_ok=True)
            except OSError as cleanup:
                result["status"] = "error"
                result["issues"].append({"file": relative, "phase": "fix-cleanup", "message": str(cleanup)})
    return result
