"""Verify the local version-2 package lock for checked browser builds."""

from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from repo_support import windows_reserved_name

LOCK_NAME = "Ouro.lock"
VENDOR_NAME = "_ouro_pkgs"
UPDATE_MARKER = ".ouro-pkg-update"
MAX_LOCK_BYTES = 256 * 1024
MAX_TREE_ENTRIES = 1024
MAX_TREE_BYTES = 64 * 1024 * 1024
MAX_TREE_PATH_BYTES = 512
CHUNK_BYTES = 64 * 1024
PACKAGE_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?")
PACKAGE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PACKAGE_NOTICE = re.compile(
    r"(?:license|copying|notice)(?:-[a-z0-9](?:[a-z0-9_-]|\.[0-9])*)?(?:\.(?:txt|md))?", re.ASCII | re.IGNORECASE,
)


class BrowserPackageLockError(ValueError):
    pass


def source_identity(info: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def checked_stat(root: Path, name: str) -> os.stat_result:
    path = root
    try:
        for component in name.split("/"):
            base = component.split(".", 1)[0].strip(" ")
            if (not component or component.endswith((".", " ")) or windows_reserved_name(base)
                    or any(ord(character) < 32 or character in '<>:"\\|?*' for character in component)):
                raise BrowserPackageLockError(f"locked input {name!r}: invalid path component")
            path = path / component
            info = path.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise BrowserPackageLockError(f"locked input {name!r}: symbolic links and reparse points are unsupported")
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved.relative_to(root).as_posix() != name:
            raise BrowserPackageLockError(f"locked input {name!r}: expected canonical spelling under the project root")
    except (OSError, RuntimeError) as error:
        raise BrowserPackageLockError(f"locked input {name!r}: {error}") from error
    if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
        raise BrowserPackageLockError(f"locked input {name!r}: hard links are unsupported")
    return info


@contextmanager
def open_stable_file(root: Path, name: str, info: os.stat_result):
    if not stat.S_ISREG(info.st_mode):
        raise BrowserPackageLockError(f"locked input {name!r}: expected a regular file")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    before = source_identity(info)
    try:
        with os.fdopen(os.open(root / name, flags), "rb") as stream:
            opened = source_identity(os.fstat(stream.fileno()))
            # Windows can report different ctime values for a path and an open file.
            if opened[:-1] != before[:-1]:
                raise BrowserPackageLockError(f"locked input {name!r}: changed before reading")
            yield stream
            if (source_identity(os.fstat(stream.fileno())) != opened
                    or source_identity(checked_stat(root, name)) != before):
                raise BrowserPackageLockError(f"locked input {name!r}: changed while reading")
    except OSError as error:
        raise BrowserPackageLockError(f"locked input {name!r}: {error}") from error


def read_small_file(root: Path, name: str, limit: int) -> tuple[bytes, tuple]:
    info = checked_stat(root, name)
    if info.st_size > limit:
        raise BrowserPackageLockError(f"locked input {name!r}: file exceeds {limit} bytes")
    with open_stable_file(root, name, info) as stream:
        data = stream.read(info.st_size + 1)
        if len(data) != info.st_size:
            raise BrowserPackageLockError(f"locked input {name!r}: file size changed while reading")
    return data, source_identity(info)


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise BrowserPackageLockError(f"{LOCK_NAME}: duplicate JSON field")
    return result


def invalid_constant(value):
    raise BrowserPackageLockError(f"{LOCK_NAME}: invalid JSON constant {value}")


@dataclass(frozen=True)
class LockedPackage:
    version: str
    digest: str


def read_locked_packages(data: bytes) -> dict[str, LockedPackage]:
    try:
        lock = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields, parse_constant=invalid_constant)
    except BrowserPackageLockError:
        raise
    except (ValueError, RecursionError) as error:
        raise BrowserPackageLockError(f"{LOCK_NAME}: invalid JSON: {error}") from error
    if not isinstance(lock, dict) or type(lock.get("lockVersion")) is not int or lock["lockVersion"] != 2:
        raise BrowserPackageLockError(f"{LOCK_NAME}: expected lockVersion 2")
    packages = lock.get("packages")
    if not isinstance(packages, list) or len(packages) > MAX_TREE_ENTRIES:
        raise BrowserPackageLockError(f"{LOCK_NAME}: expected at most {MAX_TREE_ENTRIES} packages")
    locked = {}
    names = set()
    for entry in packages:
        if not isinstance(entry, dict) or not all(isinstance(entry.get(field), str)
                                                  for field in ("name", "version", "source", "digest")):
            raise BrowserPackageLockError(f"{LOCK_NAME}: expected string name, version, source and digest")
        name, digest = entry["name"], entry["digest"]
        if not PACKAGE_NAME.fullmatch(name) or windows_reserved_name(name):
            raise BrowserPackageLockError(f"{LOCK_NAME}: invalid package name {name!r}")
        if name.casefold() in names:
            raise BrowserPackageLockError(f"{LOCK_NAME}: duplicate package name {name!r}")
        if not PACKAGE_DIGEST.fullmatch(digest):
            raise BrowserPackageLockError(f"{LOCK_NAME}: invalid SHA-256 digest for {name!r}")
        locked[name] = LockedPackage(entry["version"], digest)
        names.add(name.casefold())
    return locked


def tree_path_bytes(name: str) -> bytes:
    try:
        data = name.encode("utf-8")
    except UnicodeError as error:
        raise BrowserPackageLockError(f"locked input {name!r}: path must be UTF-8") from error
    if len(data) > MAX_TREE_PATH_BYTES:
        raise BrowserPackageLockError(f"locked input {name!r}: path exceeds {MAX_TREE_PATH_BYTES} UTF-8 bytes")
    return data


def tree_entries(root: Path, package_path: str, limit: int) -> dict[str, os.stat_result]:
    if not stat.S_ISDIR(checked_stat(root, package_path).st_mode):
        raise BrowserPackageLockError(f"locked package {package_path!r}: expected a directory")
    pending = [package_path]
    seen = {}
    while pending:
        name = pending.pop()
        info = checked_stat(root, name)
        seen[name] = info
        if len(seen) > limit:
            raise BrowserPackageLockError(f"locked package {package_path!r}: exceeds {MAX_TREE_ENTRIES} total tree entries")
        if stat.S_ISDIR(info.st_mode):
            children = []
            try:
                with os.scandir(root / name) as directory:
                    for child in directory:
                        children.append(f"{name}/{child.name}")
                        if len(seen) + len(pending) + len(children) > limit:
                            raise BrowserPackageLockError(
                                f"locked package {package_path!r}: exceeds {MAX_TREE_ENTRIES} total tree entries")
            except OSError as error:
                raise BrowserPackageLockError(f"locked input {name!r}: {error}") from error
            pending.extend(sorted(children, key=tree_path_bytes, reverse=True))
        elif not stat.S_ISREG(info.st_mode):
            raise BrowserPackageLockError(f"locked input {name!r}: expected a regular file or directory")
    return seen


def hash_package(
    root: Path, prefix: str, entries: dict[str, os.stat_result], captured: dict[str, bytes],
) -> tuple[str, dict[str, str]]:
    result = sha256(b"ouro-pkg-tree-v2\n")
    notices = {}
    files = sorted((tree_path_bytes(name[len(prefix) + 1:]), name, info)
                   for name, info in entries.items() if stat.S_ISREG(info.st_mode))
    for relative, name, info in files:
        notice = sha256() if PACKAGE_NOTICE.fullmatch(name.rpartition("/")[2]) else None
        result.update(f"{len(relative)}:".encode("ascii"))
        result.update(relative)
        result.update(f"{info.st_size}:".encode("ascii"))
        expected = captured.get(name)
        if expected is not None and len(expected) != info.st_size:
            raise BrowserPackageLockError(f"locked source {name!r}: differs from the captured compiler input")
        with open_stable_file(root, name, info) as stream:
            offset = 0
            while offset < info.st_size:
                chunk = stream.read(min(CHUNK_BYTES, info.st_size - offset))
                if not chunk:
                    raise BrowserPackageLockError(f"locked input {name!r}: file size changed while hashing")
                if expected is not None and chunk != expected[offset:offset + len(chunk)]:
                    raise BrowserPackageLockError(f"locked source {name!r}: differs from the captured compiler input")
                result.update(chunk)
                if notice is not None:
                    notice.update(chunk)
                offset += len(chunk)
            if stream.read(1):
                raise BrowserPackageLockError(f"locked input {name!r}: file size changed while hashing")
        if notice is not None:
            notices[relative.decode("utf-8")] = notice.hexdigest()
    return f"sha256:{result.hexdigest()}", notices


class BrowserPackageLock:
    def __init__(self, root: Path):
        self.root = root
        self.require_no_pending_publication()
        self.lock_bytes, self.lock_identity = read_small_file(root, LOCK_NAME, MAX_LOCK_BYTES)
        self.packages = read_locked_packages(self.lock_bytes)
        self.sources: dict[str, tuple[int, tuple]] = {}
        self.verified: dict[str, str] = {}
        self.components: dict[str, dict] = {}

    def require_no_pending_publication(self) -> None:
        try:
            (self.root / UPDATE_MARKER).lstat()
        except FileNotFoundError:
            return
        except OSError as error:
            raise BrowserPackageLockError(f"{UPDATE_MARKER}: cannot check publication state: {error}") from error
        raise BrowserPackageLockError(f"{UPDATE_MARKER}: package publication or recovery is pending")

    def package_name(self, name: str) -> str:
        parts = name.split("/")
        if parts[0].casefold() != VENDOR_NAME:
            return ""
        if parts[0] != VENDOR_NAME or len(parts) < 3 or parts[1] not in self.packages:
            raise BrowserPackageLockError(f"locked source {name!r}: expected a package listed in {LOCK_NAME}")
        return parts[1]

    def read_source(self, name: str, limit: int) -> bytes:
        self.package_name(name)
        data, identity = read_small_file(self.root, name, limit)
        self.sources[name] = limit, identity
        return data

    def verify(self, captured: dict[str, bytes]) -> dict[str, tuple]:
        self.require_no_pending_publication()
        if read_small_file(self.root, LOCK_NAME, MAX_LOCK_BYTES) != (self.lock_bytes, self.lock_identity):
            raise BrowserPackageLockError(f"{LOCK_NAME}: changed since capture")
        snapshot = {LOCK_NAME: self.lock_identity}
        package_sources = {}
        for name, (limit, identity) in self.sources.items():
            package = self.package_name(name)
            if package:
                package_sources.setdefault(package, {})[name] = captured[name]
            elif read_small_file(self.root, name, limit) != (captured[name], identity):
                raise BrowserPackageLockError(f"locked source {name!r}: changed since capture")
            snapshot[name] = identity

        verified = {}
        components = {}
        entries_left = MAX_TREE_ENTRIES
        bytes_left = MAX_TREE_BYTES
        for package, sources in sorted(package_sources.items()):
            prefix = f"{VENDOR_NAME}/{package}"
            entries = tree_entries(self.root, prefix, entries_left)
            seal = entries.get(f"{prefix}/Ouro.seal")
            if seal is None or not stat.S_ISREG(seal.st_mode):
                raise BrowserPackageLockError(f"locked package {package!r}: expected a regular Ouro.seal")
            entries_left -= len(entries)
            bytes_left -= sum(info.st_size for info in entries.values() if stat.S_ISREG(info.st_mode))
            if bytes_left < 0:
                raise BrowserPackageLockError(f"locked package {package!r}: exceeds {MAX_TREE_BYTES} total file bytes")
            for name in sources:
                if name not in entries or source_identity(entries[name]) != snapshot[name]:
                    raise BrowserPackageLockError(f"locked source {name!r}: changed since capture")
            actual, notices = hash_package(self.root, prefix, entries, sources)
            expected = self.packages[package]
            if actual != expected.digest:
                raise BrowserPackageLockError(f"locked package {package!r}: expected {expected.digest}, found {actual}")
            verified[package] = actual
            components[package] = {"version": expected.version, "notices": notices}
            snapshot.update((name, source_identity(info)) for name, info in entries.items())

        for name, identity in snapshot.items():
            if source_identity(checked_stat(self.root, name)) != identity:
                raise BrowserPackageLockError(f"locked input {name!r}: changed during verification")
        self.require_no_pending_publication()
        self.verified = verified
        self.components = components
        return snapshot

    def receipt(self) -> dict:
        return {"lockVersion": 2, "sha256": sha256(self.lock_bytes).hexdigest(),
                "packages": self.verified, "components": self.components}
