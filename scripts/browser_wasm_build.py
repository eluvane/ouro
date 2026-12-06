#!/usr/bin/env python3
"""Build a checked library with the experimental browser target."""

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from browser_pkg_lock import BrowserPackageLock, BrowserPackageLockError, checked_stat, open_stable_file
from browser_pkg_lock import source_identity as _source_file_identity
from browser_wasm_bindings import (
    BOOL_TYPES, BYTES_INVOKE_EXPORT, LINKER_MEMORY_EXPORT, SCALAR_TYPES, U64_TYPES, WRAPPER_EXPORT, ScalarExport,
    annotate_export_failure, c_entry_name, c_function, check_export_name, export_source_spans, ouro_declarations,
    parse_exports, read_abi_bytes, used_types, wrapper_name,
)
from browser_wasm_target import (
    BROWSER_WASM_BYTES_TARGET, BROWSER_WASM_SCALAR_TARGET, BROWSER_WASM_TARGET, BROWSER_WASM_U64_TARGET, BrowserWasmTarget,
)
from repo_support import decode_source_text, sha256_bytes
from repo_support import sha256_file as digest
from selfhost_module_cache import collect_units, quoted_import_targets
from ourosmith.limits import clean_env


ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
BROWSER = RUNTIME / "browser"
TOOLCHAIN_SOURCE_MOUNTS = ("std", "runtime")
FUEL = "8000"
LLVM_VERSION = BROWSER_WASM_TARGET.llvm_version
EMSCRIPTEN_VERSION = "6.0.8-git"
EMSCRIPTEN_REVISION = "aeb67926e7de656da38bc807d83050af93578758"
BINARYEN_VERSION = "132"
MAX_SOURCE_BYTES = 64 * 1024
MAX_SOURCE_TOTAL_BYTES = 256 * 1024
MAX_SOURCE_FILES = 32
MAX_SOURCE_PATH_BYTES = 512
MAX_MODULE_BYTES = 2 * 1024 * 1024
MAX_RECEIPT_BYTES = 1024 * 1024
MAX_NOTICE_BYTES = 64 * 1024
MAX_DEPFILE_BYTES = 256 * 1024
MAX_C_INPUT_FILES = 1024
MAX_C_INPUT_BYTES = 16 * 1024 * 1024
MAX_C_INPUT_TOTAL_BYTES = 64 * 1024 * 1024
WASM_HEADER = b"\x00asm\x01\x00\x00\x00"
RUNTIME_SOURCES = (RUNTIME / "ouro_rt.c", BROWSER / "freestanding.c")
U64_RUNTIME = BROWSER / "u64.c"
U64_HEADER = RUNTIME / "browser_u64_ops.h"
U64_PROFILE_MARKER = b"#define OURO_BROWSER_U64_V1 1"
ENTRY_COUNT_ENV = "OURO_EMIT_BROWSER_ENTRY_COUNT"
FILE_NAME = re.compile(r"[A-Za-z0-9_.-]+\.ouro\Z")
DEPFILE_TARGET = "browser-input"
DEPFILE_WORD = re.compile(r"(?:\\+[ \t#]?|\$\$|[^\\ \t\r\n#$])+")
DEPFILE_ESCAPE = re.compile(r"(\\+)([ \t#])?|\$\$")


class BrowserBuildError(Exception):
    pass


def run_phase(phase: str, argv: list, cwd: Path, env: dict, output: Path | None = None) -> bytes:
    """Return stdout on success, or stderr when stdout is written to output.

    Raise BrowserBuildError if the process cannot start, times out or exits unsuccessfully.
    """
    try:
        if output is None:
            result = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, timeout=30)
        else:
            with output.open("wb") as stream:
                result = subprocess.run(
                    argv, cwd=cwd, env=env, stdout=stream, stderr=subprocess.PIPE, timeout=30,
                )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise BrowserBuildError(f"{phase}: {error}") from error
    if result.returncode:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise BrowserBuildError(f"{phase}: exit {result.returncode}\n{detail}".rstrip())
    return result.stdout if output is None else result.stderr


def read_u32(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 35, 7):
        if offset >= len(data):
            break
        byte = data[offset]
        offset += 1
        value |= (byte & 127) << shift
        if byte < 128 and value <= 0xffffffff:
            return value, offset
    raise BrowserBuildError("Wasm validation: invalid unsigned LEB128")


def write_u32(value: int) -> bytes:
    encoded = bytearray()
    while value >= 128:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def strip_linker_memory_export(payload: bytes, export_names: tuple[str, ...]) -> tuple[bytes, dict[str, int]]:
    remaining = {name.encode("ascii") for name in export_names}
    function_entries = bytearray()
    function_indices = {}
    memory_seen = False
    count, offset = read_u32(payload, 0)
    if count != len(export_names) + 1:
        raise BrowserBuildError("Wasm validation: expected declared functions and linker memory export")
    for _ in range(count):
        entry_start = offset
        name_byte_count, offset = read_u32(payload, offset)
        name_end = offset + name_byte_count
        if name_end >= len(payload):
            raise BrowserBuildError("Wasm validation: truncated export")
        name, kind = payload[offset:name_end], payload[name_end]
        index, offset = read_u32(payload, name_end + 1)
        if kind == 0 and name in remaining:
            remaining.remove(name)
            function_entries.extend(payload[entry_start:offset])
            function_indices[name.decode("ascii")] = index
        elif kind == 2 and name == LINKER_MEMORY_EXPORT.encode("ascii") and index == 0 and not memory_seen:
            memory_seen = True
        else:
            raise BrowserBuildError("Wasm validation: unexpected linker export")
    if offset != len(payload) or remaining or not memory_seen:
        raise BrowserBuildError("Wasm validation: invalid linker export section")
    return write_u32(len(export_names)) + function_entries, function_indices


def private_module(data: bytes, export_names: tuple[str, ...],
                   target=BROWSER_WASM_TARGET) -> tuple[bytes, dict[str, int]]:
    if len(data) > MAX_MODULE_BYTES or not data.startswith(WASM_HEADER):
        raise BrowserBuildError("Wasm validation: invalid module header or size")
    output = bytearray(WASM_HEADER)
    offset = len(WASM_HEADER)
    seen = set()
    function_indices = {}
    initial_pages = target.initial_memory_bytes // target.page_bytes
    maximum_pages = target.max_memory_bytes // target.page_bytes
    expected_memory = b"\x01\x01" + write_u32(initial_pages) + write_u32(maximum_pages)
    while offset < len(data):
        section_id = data[offset]
        section_byte_count, start = read_u32(data, offset + 1)
        end = start + section_byte_count
        if end > len(data) or section_id in (2, 8) or section_id in seen:
            raise BrowserBuildError("Wasm validation: truncated, duplicate, import or start section")
        if section_id:
            seen.add(section_id)
        payload = data[start:end]
        if section_id == 5 and payload != expected_memory:
            raise BrowserBuildError("Wasm validation: linear memory must have the profile limits")
        if section_id == 7:
            function_exports, function_indices = strip_linker_memory_export(payload, export_names)
            if not target.max_buffer_bytes:
                payload = function_exports
        output.append(section_id)
        output.extend(write_u32(len(payload)))
        output.extend(payload)
        offset = end
    if not {5, 7}.issubset(seen):
        raise BrowserBuildError("Wasm validation: missing memory or export section")
    return bytes(output), function_indices


EXPORT_LOOKUP = """int ouro_export_count(void);
const char *ouro_export_name(int index);
ouro_v *ouro_export_value(int index);

static int named_entry_index(const char *expected)
{
    int entry = -1;
    for (int index = 0; index < ouro_export_count(); ++index) {
        const char *name = ouro_export_name(index);
        unsigned int offset = 0;
        while (expected[offset] != 0 && name[offset] == expected[offset])
            ++offset;
        if (expected[offset] == 0 && name[offset] == 0) {
            if (entry >= 0)
                __builtin_trap();
            entry = index;
        }
    }
    if (entry < 0)
        __builtin_trap();
    return entry;
}
"""


def checked_export_lookup(export_name: str) -> str:
    return EXPORT_LOOKUP + f'\nstatic int entry_index(void) {{ return named_entry_index("{export_name}"); }}\n'


def bridge_c(exports: tuple[ScalarExport, ...], target) -> str:
    functions = (c_function(export, index) for index, export in enumerate(exports))
    return "\n".join(('#include "ouro_rt.h"\n', target.c_layout_assertions(), EXPORT_LOOKUP, *functions))


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def publish_bundle(bundle: Path, out: Path, *, recheck=None) -> None:
    for attempt in range(5):
        if out.exists() or out.is_symlink():
            raise BrowserBuildError(f"output: path already exists: {out}")
        if recheck is not None:
            recheck()
        try:
            bundle.rename(out)
        except PermissionError as error:
            if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 4:
                raise
            time.sleep(0.05 * (2 ** attempt))
        else:
            return


def browser_import_target(importer: str, spelling: str, *, root_name: str = "repository") -> str:
    label = f"source {importer}: import {spelling!r}" if importer else f"source {spelling!r}"
    if (len(spelling.encode("utf-8")) > MAX_SOURCE_PATH_BYTES or spelling.startswith("/")
            or any(ord(char) < 32 or char in '<>:"\\|?*' for char in spelling)):
        raise BrowserBuildError(f"{label}: expected a relative .ouro path within {MAX_SOURCE_PATH_BYTES} bytes")
    parts = list(PurePosixPath(importer).parent.parts)
    # The compiler clamps parent traversal at its source root.
    for part in PurePosixPath(spelling).parts:
        if part == "..":
            if not parts:
                raise BrowserBuildError(f"{label}: path crosses the {root_name} root")
            parts.pop()
        elif part.endswith((".", " ")) or PureWindowsPath(part).is_reserved():
            raise BrowserBuildError(f"{label}: invalid path component {part!r}")
        else:
            parts.append(part)
    path = "/".join(parts)
    if len(path.encode("utf-8")) > MAX_SOURCE_PATH_BYTES or PurePosixPath(path).suffix != ".ouro":
        raise BrowserBuildError(f"{label}: expected a relative .ouro path within {MAX_SOURCE_PATH_BYTES} bytes")
    return path


def _read_browser_source(root: Path, name: str, *, canonical_name: bool = False) -> bytes:
    path = root / name
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise BrowserBuildError(f"source {name}: path crosses the source root")
        if resolved != path:
            raise BrowserBuildError(f"source {name}: symbolic links and junctions are unsupported")
        if canonical_name and resolved.relative_to(root).as_posix() != name:
            raise BrowserBuildError(f"source {name}: path must match the file's spelling")
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            raise BrowserBuildError(f"source {name}: expected a regular file")
        if before.st_size > MAX_SOURCE_BYTES:
            raise BrowserBuildError(f"source {name}: file exceeds {MAX_SOURCE_BYTES} bytes")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            original = _source_file_identity(before)
            opened = _source_file_identity(os.fstat(stream.fileno()))
            # Windows can report different ctime fields for a path and an open file.
            if opened[:-1] != original[:-1]:
                raise BrowserBuildError(f"source {name}: file changed during capture")
            data = stream.read(MAX_SOURCE_BYTES + 1)
            if (len(data) != before.st_size or _source_file_identity(os.fstat(stream.fileno())) != opened
                    or _source_file_identity(path.stat()) != original or path.resolve(strict=True) != resolved):
                raise BrowserBuildError(f"source {name}: file changed during capture")
    except (OSError, RuntimeError) as error:
        raise BrowserBuildError(f"source {name}: {error}") from error
    return data


def _toolchain_mount(name: str) -> str:
    first = name.partition("/")[0]
    mount = first.casefold()
    if mount not in TOOLCHAIN_SOURCE_MOUNTS:
        return ""
    if first != mount:
        raise BrowserBuildError(f"source {name}: use the mount name {mount}/")
    return mount


def _check_project_root(root: Path) -> None:
    if not root.is_dir():
        raise BrowserBuildError(f"project root {root}: expected a directory")
    for mount in TOOLCHAIN_SOURCE_MOUNTS:
        try:
            (root / mount).lstat()
        except FileNotFoundError:
            continue
        raise BrowserBuildError(f"project root {root}: {mount}/ is reserved for toolchain modules")


def capture_browser_sources(root: Path, *entries: str, mount_toolchain: bool = False,
                            package_lock: BrowserPackageLock | None = None) -> dict[str, bytes]:
    root = root.resolve(strict=True)
    if mount_toolchain:
        _check_project_root(root)
    captured: dict[str, bytes] = {}
    imports_by_source: dict[str, list[str]] = {}
    total_bytes = 0

    def resolve_target(importer: str, spelling: str) -> str:
        name = browser_import_target(importer, spelling, root_name="project" if mount_toolchain else "repository")
        if mount_toolchain and _toolchain_mount(importer) and not _toolchain_mount(name):
            raise BrowserBuildError(f"source {importer}: toolchain mount cannot import project source {name}")
        return name

    def imports(name: str) -> list[str]:
        nonlocal total_bytes
        if name not in captured:
            if len(captured) >= MAX_SOURCE_FILES:
                raise BrowserBuildError(f"source {name}: import closure exceeds {MAX_SOURCE_FILES} files")
            if mount_toolchain and _toolchain_mount(name):
                data = _read_browser_source(ROOT, name, canonical_name=True)
            elif package_lock is not None:
                data = package_lock.read_source(name, MAX_SOURCE_BYTES)
            else:
                data = _read_browser_source(root, name, canonical_name=mount_toolchain)
            total_bytes += len(data)
            if total_bytes > MAX_SOURCE_TOTAL_BYTES:
                raise BrowserBuildError(f"source {name}: import closure exceeds {MAX_SOURCE_TOTAL_BYTES} bytes")
            try:
                imports_by_source[name] = quoted_import_targets(decode_source_text(data), name, resolve=resolve_target)
            except ValueError as error:
                raise BrowserBuildError(f"source {name}: {error}") from error
            captured[name] = data
        return imports_by_source[name]

    chain: list[str] = []

    def traced_imports(name: str) -> Iterator[str]:
        # The iterator keeps this source on the chain while its imports are visited.
        chain.append(name)
        try:
            yield from imports(name)
        except (BrowserBuildError, BrowserPackageLockError) as error:
            if len(chain) == 1:
                raise
            raise type(error)(f"{error}\nimport chain: {' -> '.join(chain)}") from error
        finally:
            chain.pop()

    ordered: dict[str, bytes] = {}
    for entry in entries:
        name = resolve_target("", entry)
        try:
            units = collect_units(name, imports=traced_imports, cycle_error=lambda path: f"source {path}: import cycle")
        except SystemExit as error:
            raise BrowserBuildError(str(error)) from error
        ordered.update((unit, captured[unit]) for unit in units)
    return ordered


def emit_checked_c(compiler: Path, source: Path, sources: dict[str, bytes], declarations: str,
                   work: Path, env: dict, *, exports: list[dict] | None = None) -> Path:
    staged_source = work / source
    wrapper = staged_source.with_name("ouro_browser_library.ouro")
    wrapper_name = wrapper.relative_to(work).as_posix()
    if any(Path(name) == Path(wrapper_name) for name in sources):
        raise BrowserBuildError(f"source {wrapper_name}: path is reserved for the generated wrapper")
    wrapper_text = f'import "{source.name}" as BrowserProgram;\n' + declarations
    try:
        return emit_c(compiler, wrapper_name, {**sources, wrapper_name: wrapper_text.encode("utf-8")}, work, env,
                      library_entries=len(exports) if exports is not None else None)
    except BrowserBuildError as error:
        if exports:
            detail = annotate_export_failure(source, wrapper_name, exports, str(error),
                                             source_data=sources.get(source.as_posix()))
            if detail != str(error):
                raise BrowserBuildError(detail) from error
        raise


def emission_options(library_entries: int | None) -> dict[str, str]:
    options = {"OURO_EMIT_BROWSER_U64": "1"}
    if library_entries is not None:
        options[ENTRY_COUNT_ENV] = str(library_entries)
    return options


def emit_c(compiler: Path, entry: str, sources: dict[str, bytes], work: Path, env: dict, *,
           library_entries: int | None = None) -> Path:
    for name, data in sources.items():
        destination = work / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as stream:
            stream.write(data)
    out = work / "checked.c"
    units = [part for name in sources for part in ("--unit", name)]
    compiler_env = {key: value for key, value in env.items() if key.upper() != ENTRY_COUNT_ENV}
    compiler_env.update(emission_options(library_entries))
    diagnostics = run_phase(
        "Ouro check and C emission",
        [compiler, "check", entry, FUEL, "--emit-c", *units],
        work, compiler_env, out,
    )
    if b"CHECK_OK" not in diagnostics.splitlines() or out.stat().st_size == 0:
        raise BrowserBuildError("Ouro check and C emission: missing checked C output")
    # The legacy emitter substitutes C helpers by bare declaration name.
    with out.open("rb") as generated:
        if any(re.search(rb"\bouro_fast\s*\(", line) for line in generated):
            raise BrowserBuildError("Ouro check and C emission: host fast binding is unsupported by this browser target")
    return out


NODE_VALIDATOR = """
import {readFileSync} from "node:fs";
import {pathToFileURL} from "node:url";
const [modulePath, schemaPath, abiPath] = process.argv.slice(1);
const {compileBrowserModule, instantiateBrowserExports} = await import(pathToFileURL(abiPath).href);
const bytes = readFileSync(modulePath);
const schema = JSON.parse(readFileSync(schemaPath, "utf8"));
const library = instantiateBrowserExports(schema, await compileBrowserModule(bytes));
for (const entry of schema.exports) {
    const call = library.exports[entry.name];
    if (entry.result === "bytes") {
        call(new Uint8Array());
        call(Uint8Array.of(0, 1));
        continue;
    }
    if (!entry.parameters.length) {
        call();
        continue;
    }
    for (const [flag, word] of [[false, 0n], [true, (1n << 64n) - 1n]]) {
        call(...entry.parameters.map(type => type === "u64" ? word : flag));
    }
    if (entry.parameters.includes("u64")) {
        call(...entry.parameters.map(type => type === "u64" ? (1n << 53n) + 1n : false));
    }
}
library.close();
"""


def checked_llvm(bin_dir: Path, work: Path, env: dict) -> tuple[Path, Path, dict[str, str]]:
    suffix = ".exe" if os.name == "nt" else ""
    clang, lld = (bin_dir / (name + suffix) for name in ("clang", "lld"))
    evidence = {"clangSha256": digest(clang), "lldSha256": digest(lld)}
    clang_banner = run_phase("Clang version", [clang, "--version"], work, env)
    lld_banner = run_phase("LLD version", [lld, "-flavor", "wasm", "--version"], work, env)
    version = re.escape(LLVM_VERSION.encode())
    if not re.search(rb"^clang version " + version + rb"(?:\s|$)", clang_banner):
        raise BrowserBuildError(f"Clang version: expected {LLVM_VERSION}")
    if not re.search(rb"^LLD " + version + rb"(?:\s|$)", lld_banner):
        raise BrowserBuildError(f"LLD version: expected {LLVM_VERSION}")
    return clang, lld, evidence


def checked_validators(node_command: str, validator: Path, work: Path, env: dict) -> tuple[Path, dict[str, str]]:
    node_location = shutil.which(node_command, path=env.get("PATH"))
    if node_location is None:
        raise BrowserBuildError(f"Node.js validation: executable not found: {node_command}")
    node = Path(node_location).resolve(strict=True)
    validator_hash, node_hash = digest(validator), digest(node)
    validator_version = run_phase("Binaryen version", [validator, "--version"], work, env)
    if validator_version.strip() != f"wasm-opt version {BINARYEN_VERSION}".encode():
        raise BrowserBuildError(f"Binaryen version: expected {BINARYEN_VERSION}")
    node_version = run_phase("Node.js version", [node, "--version"], work, env).strip()
    if not re.fullmatch(rb"v[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?", node_version):
        raise BrowserBuildError("Node.js version: invalid version response")
    return node, {
        "binaryenVersion": BINARYEN_VERSION,
        "binaryenSha256": validator_hash,
        "nodeVersion": node_version.decode("ascii"),
        "nodeSha256": node_hash,
    }


def checked_sysroot(root: Path) -> tuple[Path, dict[Path, tuple]]:
    for file, expected in (("emscripten-version.txt", EMSCRIPTEN_VERSION),
                           ("emscripten-revision.txt", EMSCRIPTEN_REVISION)):
        if (root / file).read_text(encoding="utf-8").strip() != expected:
            raise BrowserBuildError(f"Emscripten {file}: expected {expected}")
    system_lib = root / "system/lib"
    sources = {system_lib / file: () for file in (
        "dlmalloc.c",
        "libc/sbrk.c",
        "libc/emscripten_get_heap_size.c",
        "libc/musl/src/string/strlen.c",
        "libc/musl/src/string/memcpy.c",
        "libc/musl/src/string/memset.c",
    )}
    musl = system_lib / "libc/musl"
    errno_include = (
        musl / "arch/emscripten", musl / "arch/generic", musl / "src/internal",
        musl / "src/include", musl / "include", system_lib / "libc", system_lib / "pthread",
    )
    sources[musl / "src/errno/__errno_location.c"] = (
        "-include", musl / "src/include/features.h",
        *(flag for path in errno_include for flag in ("-idirafter", path)),
    )
    return root / "cache/sysroot", sources


@dataclass(frozen=True)
class BrowserWasmTools:
    clang: Path
    lld: Path
    sdk_root: Path
    sysroot: Path
    sdk_sources: dict[Path, tuple]
    validator: Path
    node: Path
    evidence: dict[str, str]

    def checked_evidence(self, compiler: Path, compiler_hash: str) -> dict[str, str]:
        evidence = {"compilerSha256": compiler_hash, **self.evidence}
        binaries = {"compilerSha256": compiler, "clangSha256": self.clang, "lldSha256": self.lld,
                    "binaryenSha256": self.validator, "nodeSha256": self.node}
        for name, path in binaries.items():
            if digest(path) != evidence[name]:
                raise BrowserBuildError(f"toolchain {path.name}: executable changed during build")
        return evidence


def build_environment() -> dict:
    return clean_env()


def prepare_wasm_tools(llvm_bin: Path, sdk_root: Path, validator: Path, node_command: str,
                       work: Path, env: dict) -> BrowserWasmTools:
    clang, lld, llvm_evidence = checked_llvm(llvm_bin, work, env)
    sysroot, sdk_sources = checked_sysroot(sdk_root)
    node, validator_evidence = checked_validators(node_command, validator, work, env)
    return BrowserWasmTools(clang, lld, sdk_root, sysroot, sdk_sources, validator, node,
                            {**llvm_evidence, **validator_evidence})


def clang_resource_dir(clang: Path, target: BrowserWasmTarget, work: Path, env: dict) -> Path:
    response = run_phase("Clang resource directory", [clang, *target.compiler_flags(), "--print-resource-dir"], work, env)
    paths = response.decode("utf-8").splitlines()
    if len(paths) != 1 or "\0" in paths[0] or not Path(paths[0]).is_absolute():
        raise BrowserBuildError("Clang resource directory: expected a single absolute path")
    resource = Path(paths[0]).resolve(strict=True)
    if not resource.is_dir():
        raise BrowserBuildError("Clang resource directory: expected a directory")
    return resource


def read_clang_depfile(path: Path) -> list[Path]:
    with path.open("rb") as stream:
        data = stream.read(MAX_DEPFILE_BYTES + 1)
    if len(data) > MAX_DEPFILE_BYTES:
        raise BrowserBuildError(f"Clang depfile {path.name}: size limit exceeded")
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\\\n", " ")
    rule = re.fullmatch(rf"{DEPFILE_TARGET}:[ \t]+([^\r\n\x00]+)\n", text)
    if rule is None:
        raise BrowserBuildError(f"Clang depfile {path.name}: expected a single {DEPFILE_TARGET} rule")

    def unescape(match: re.Match[str]) -> str:
        slashes, special = match.groups()
        if slashes is None:
            return "$"
        if special == "#":
            return slashes[:-1] + special
        if special is None:
            return slashes
        if len(slashes) % 2 == 0:
            raise BrowserBuildError(f"Clang depfile {path.name}: malformed whitespace escape")
        # Clang doubles literal backslashes before adding the whitespace escape.
        return "\\" * (len(slashes) // 2) + special

    dependencies = rule[1]
    dependency_paths = []
    previous_word_end = 0
    for token in DEPFILE_WORD.finditer(dependencies):
        if dependencies[previous_word_end:token.start()].strip(" \t"):
            raise BrowserBuildError(f"Clang depfile {path.name}: unsupported Make escape")
        if len(dependency_paths) == MAX_C_INPUT_FILES:
            raise BrowserBuildError(f"Clang depfile {path.name}: dependency count limit exceeded")
        dependency_paths.append(Path(DEPFILE_ESCAPE.sub(unescape, token[0])))
        previous_word_end = token.end()
    if not dependency_paths or dependencies[previous_word_end:].strip(" \t"):
        raise BrowserBuildError(f"Clang depfile {path.name}: invalid dependency list")
    return dependency_paths


class BrowserCInputs:
    def __init__(self, work: Path, sdk_root: Path, resource_dir: Path):
        self.work = work.resolve(strict=True)
        self.roots = (
            ("generated", self.work), ("runtime", RUNTIME.resolve(strict=True)),
            ("clang-resource", resource_dir), ("emscripten", sdk_root),
        )
        self.files: dict[Path, tuple[str, str, tuple]] = {}
        self.units: dict[str, list[str]] = {}
        self.compile_args: dict[str, list[str]] = {}
        self.link_args: list[str] = []
        self.remaining_bytes = MAX_C_INPUT_TOTAL_BYTES

    def logical_path(self, path: Path) -> str:
        path = path.resolve()
        for prefix, root in self.roots:
            if path == root:
                return prefix
            if path.is_relative_to(root):
                return f"{prefix}/{path.relative_to(root).as_posix()}"
        raise BrowserBuildError(f"Clang dependency outside browser input roots: {path}")

    def portable_args(self, arguments: list) -> list[str]:
        return [self.logical_path(value) if isinstance(value, Path) else value for value in arguments]

    def capture(self, path: Path) -> str:
        captured = self.files.get(path)
        if captured is not None:
            name, _, identity = captured
            if _source_file_identity(path.stat()) != identity:
                raise BrowserBuildError(f"Clang dependency {name}: file changed since capture")
            return name
        name = self.logical_path(path)
        if len(name.encode("utf-8")) > MAX_SOURCE_PATH_BYTES or any(ord(char) < 32 or char == "\\" for char in name):
            raise BrowserBuildError(f"Clang dependency has an unsupported logical path: {name!r}")
        if len(self.files) == MAX_C_INPUT_FILES:
            raise BrowserBuildError("Clang dependencies: file count limit exceeded")
        sha256, identity, byte_count = self._read_input(path, name, min(MAX_C_INPUT_BYTES, self.remaining_bytes))
        self.files[path] = (name, sha256, identity)
        self.remaining_bytes -= byte_count
        return name

    @staticmethod
    def _read_input(path: Path, name: str, limit: int) -> tuple[str, tuple, int]:
        before = path.stat()
        if not stat.S_ISREG(before.st_mode):
            raise BrowserBuildError(f"Clang dependency {name}: expected a regular file")
        if before.st_size > limit:
            raise BrowserBuildError(f"Clang dependency {name}: input size limit exceeded")
        identity = _source_file_identity(before)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            opened = _source_file_identity(os.fstat(stream.fileno()))
            if opened[:-1] != identity[:-1]:
                raise BrowserBuildError(f"Clang dependency {name}: file changed during capture")
            data = stream.read(before.st_size + 1)
            if len(data) != before.st_size or _source_file_identity(os.fstat(stream.fileno())) != opened:
                raise BrowserBuildError(f"Clang dependency {name}: file changed during capture")
        if _source_file_identity(path.stat()) != identity:
            raise BrowserBuildError(f"Clang dependency {name}: file changed during capture")
        return sha256_bytes(data), identity, len(data)

    def _read_unit(self, source: Path, depfile: Path) -> tuple[str, list[str]]:
        source = source.resolve(strict=True)
        paths = dict.fromkeys((self.work / path).resolve(strict=True) for path in read_clang_depfile(depfile))
        if source not in paths:
            raise BrowserBuildError(f"Clang depfile {depfile.name}: missing translation unit {source.name}")
        names = [self.capture(path) for path in paths]
        return self.files[source][0], names

    def add_unit(self, source: Path, depfile: Path) -> None:
        source_name, names = self._read_unit(source, depfile)
        self.units[source_name] = names

    def verify_unit(self, source: Path, depfile: Path) -> None:
        source_name, names = self._read_unit(source, depfile)
        if self.units.get(source_name) != names:
            raise BrowserBuildError(f"Clang dependency closure {source_name}: changed after discovery")

    def verify_inputs(self) -> None:
        for path, (name, sha256, identity) in self.files.items():
            observed, observed_identity, _ = self._read_input(path, name, MAX_C_INPUT_BYTES)
            if observed != sha256 or observed_identity != identity:
                raise BrowserBuildError(f"Clang dependency {name}: file changed during compilation")

    def sha256(self, path: Path) -> str:
        captured = self.files.get(path.resolve(strict=True))
        if captured is None:
            raise BrowserBuildError(f"Clang dependencies: required input not recorded: {path.name}")
        return captured[1]

    def metadata(self) -> dict:
        return {"files": {name: sha for name, sha, _ in self.files.values()}, "translationUnits": self.units,
                "clangArgs": self.compile_args, "lldArgs": self.link_args}


def compile_browser_wasm(checked: Path, bridge: Path, tools: BrowserWasmTools, target: BrowserWasmTarget,
                         exports: tuple[str, ...], wasm: Path, work: Path,
                         env: dict, *, optimize_size: bool = False) -> tuple[BrowserCInputs, dict[str, int], str]:
    sources = {path: () for path in (checked, bridge, *RUNTIME_SOURCES)}
    with checked.open("rb") as source:
        if source.readline(len(U64_PROFILE_MARKER) + 2).rstrip(b"\r\n") == U64_PROFILE_MARKER:
            sources[U64_RUNTIME] = ()
    sources.update(tools.sdk_sources)
    resource = clang_resource_dir(tools.clang, target, work, env)
    inputs = BrowserCInputs(work, tools.sdk_root, resource)
    optimization = "-Oz" if optimize_size else "-O2"
    objects = []
    for path, source_flags in sources.items():
        obj = work / (path.stem + ".o")
        depfile = obj.with_suffix(".d")
        compile_args = [
            *target.compiler_flags(), "-std=c11", optimization, "-D_GNU_SOURCE", "-DNDEBUG",
            "-ffunction-sections", "-fdata-sections", "-ffreestanding", "-fno-builtin",
            "-Werror=implicit-function-declaration", "--sysroot", tools.sysroot,
            "-resource-dir", resource, "-MF", depfile, "-MT", DEPFILE_TARGET, "-I", RUNTIME, *source_flags,
        ]
        run_phase(f"discover C inputs {path.name}", [tools.clang, *compile_args, "-M", path], work, env)
        inputs.add_unit(path, depfile)
        depfile.unlink()
        command = [*compile_args, "-MD", "-c", path, "-o", obj]
        inputs.compile_args[inputs.logical_path(path)] = inputs.portable_args(command)
        run_phase(f"compile {path.name}", [tools.clang, *command], work, env)
        inputs.verify_unit(path, depfile)
        objects.append(obj)
    inputs.verify_inputs()
    linker_out = work / "linked.wasm"
    strip = "--strip-all" if optimize_size else "--strip-debug"
    link = ["-flavor", "wasm", *target.linker_flags(), f"--export-memory={LINKER_MEMORY_EXPORT}",
            strip, *objects, "-o", linker_out]
    inputs.link_args = inputs.portable_args(link)
    run_phase("Wasm link", [tools.lld, *link], work, env)
    module, function_indices = private_module(linker_out.read_bytes(), exports, target)
    wasm.write_bytes(module)
    required_features = run_phase(
        "Binaryen validation",
        [tools.validator, "--mvp-features", "--print-features", wasm, "-o", work / "validated.wasm"],
        work, dict(env, BINARYEN_CORES="1"),
    )
    if required_features.strip():
        raise BrowserBuildError(f"Binaryen validation: non-MVP features {required_features.decode().strip()}")
    return inputs, function_indices, sha256_bytes(module)


def supported_intrinsics(inputs: BrowserCInputs) -> list[str]:
    if U64_RUNTIME not in inputs.files:
        return []
    table = U64_HEADER.read_bytes()
    if sha256_bytes(table) != inputs.sha256(U64_HEADER):
        raise BrowserBuildError("browser U64: operation table changed after compilation")
    keys = re.findall(rb'^\s*X\(\w+, "(ouro\.u64\.[a-z.]+)"\)', table, re.MULTILINE)
    if not keys or len(keys) != len(set(keys)):
        raise BrowserBuildError("browser U64: invalid operation table")
    return [key.decode("ascii") for key in keys]


class BrowserBuildRecipe:
    def __init__(self):
        self.files: dict[str, tuple[Path, bytes]] = {}
        self.notices: dict[str, tuple[Path, str, str | None]] = {}
        scripts = Path(__file__).resolve().parent
        for name in ("browser_wasm_build.py", "browser_wasm_bindings.py", "browser_wasm_target.py",
                     "browser_pkg_lock.py", "repo_support.py", "selfhost_module_cache.py", "structural_quality_legacy.py",
                     "ourosmith/__init__.py", "ourosmith/limits.py"):
            self.capture(f"scripts/{name}", scripts / name)

    def capture(self, name: str, path: Path, data: bytes | None = None) -> bytes:
        if data is None:
            data = path.read_bytes()
        self.files[name] = (path, data)
        return data

    def hashes(self) -> dict[str, str]:
        return {name: sha256_bytes(data) for name, (_, data) in self.files.items()}

    @staticmethod
    def _notice_hash(root: Path, relative: str, name: str) -> str | None:
        try:
            info = checked_stat(root, relative)
        except BrowserPackageLockError as error:
            if isinstance(error.__cause__, FileNotFoundError):
                return None
            raise BrowserBuildError(f"build notice {name}: {error}") from error
        if info.st_size > MAX_NOTICE_BYTES:
            raise BrowserBuildError(f"build notice {name}: file exceeds {MAX_NOTICE_BYTES} bytes")
        try:
            with open_stable_file(root, relative, info) as stream:
                data = stream.read(info.st_size + 1)
                if len(data) != info.st_size:
                    raise BrowserBuildError(f"build notice {name}: file changed during capture")
        except BrowserPackageLockError as error:
            raise BrowserBuildError(f"build notice {name}: {error}") from error
        return sha256_bytes(data)

    def capture_notices(self, checkout: Path, sdk_root: Path) -> dict[str, dict[str, str]]:
        records = {}
        for root, prefix, relative in (
            (checkout, "ouro", "LICENSE"),
            (sdk_root, "emscripten", "LICENSE"),
            (sdk_root, "emscripten", "AUTHORS"),
            (sdk_root, "emscripten", "system/lib/libc/musl/COPYRIGHT"),
        ):
            name = f"{prefix}/{relative}"
            sha256 = self._notice_hash(root, relative, name)
            self.notices[name] = (root, relative, sha256)
            records[name] = {"status": "missing"} if sha256 is None else {"status": "present", "sha256": sha256}
        return records

    def verify(self) -> None:
        for name, (path, expected) in self.files.items():
            info = path.stat()
            if stat.S_ISREG(info.st_mode) and info.st_size == len(expected):
                with path.open("rb") as stream:
                    if stream.read(len(expected) + 1) == expected:
                        continue
            raise BrowserBuildError(f"build input {name}: changed during build")
        for name, (root, relative, expected) in self.notices.items():
            if self._notice_hash(root, relative, name) != expected:
                raise BrowserBuildError(f"build notice {name}: changed during build")


@dataclass(frozen=True)
class LibraryBindings:
    target: BrowserWasmTarget
    type_sources: tuple[str, ...]
    declarations: str
    bridge: str
    wasm_exports: tuple[str, ...]
    abi: dict
    adapter: bytes
    recipe: BrowserBuildRecipe


def library_bindings(source: Path, args: argparse.Namespace) -> LibraryBindings:
    if args.abi is not None and args.signature is not None:
        raise BrowserBuildError("ABI: --signature is only valid with --export")
    recipe = BrowserBuildRecipe()
    if args.signature == "bytes":
        target = BROWSER_WASM_BYTES_TARGET
        check_export_name(args.export)
        wasm_exports = ("input_offset", "output_offset", "buffer_limit", BYTES_INVOKE_EXPORT)
        if args.export in wasm_exports:
            raise BrowserBuildError(f"export {args.export}: name is reserved by the byte adapter")
        import_path = Path(os.path.relpath(BOOL_TYPES, source.parent)).as_posix()
        declarations = (
            f'import "{import_path}" as BrowserTypes;\n'
            f"def {WRAPPER_EXPORT} (input : BrowserTypes.List BrowserTypes.Nat) : "
            f"BrowserTypes.List BrowserTypes.Nat := BrowserProgram.{args.export} input;\n"
        )
        bridge = "\n".join((
            '#include "ouro_rt.h"', target.c_layout_assertions(), EXPORT_LOOKUP,
            f'#define OURO_BROWSER_BYTES_ENTRY "{WRAPPER_EXPORT}"',
            f"#define OURO_BROWSER_BYTES_LIMIT {target.max_buffer_bytes}",
            decode_source_text(recipe.capture("runtime/browser/bytes.c", BROWSER / "bytes.c")),
        ))
        abi = {
            "abiVersion": target.abi_version, "imports": [], "maxBytes": target.max_buffer_bytes,
            "exports": [{"name": args.export, "parameters": ["bytes"], "result": "bytes"}],
        }
        adapter = recipe.capture("runtime/browser/bytes.mjs", BROWSER / "bytes.mjs")
        return LibraryBindings(target, (BOOL_TYPES.as_posix(),), declarations, bridge, wasm_exports, abi, adapter, recipe)
    if args.abi is None:
        kind = args.signature or "bool"
        exports = (ScalarExport(args.export, (kind,), kind),)
        target = BROWSER_WASM_U64_TARGET if kind == "u64" else BROWSER_WASM_TARGET
    else:
        abi_bytes = recipe.capture("requested-abi.json", args.abi, read_abi_bytes(args.abi))
        exports = parse_exports(args.abi, abi_bytes)
        target = BROWSER_WASM_SCALAR_TARGET
    types = used_types(exports)
    imports = {kind: Path(os.path.relpath(SCALAR_TYPES[kind][0], source.parent)).as_posix() for kind in types}
    schema = {"abiVersion": target.abi_version, "imports": [], "exports": [entry.schema() for entry in exports]}
    return LibraryBindings(target, tuple(SCALAR_TYPES[kind][0].as_posix() for kind in types),
                           ouro_declarations(exports, imports), bridge_c(exports, target),
                           tuple(entry.name for entry in exports), schema,
                           recipe.capture("runtime/browser/abi.mjs", BROWSER / "abi.mjs"), recipe)


def debug_export_map(source: Path, data: bytes, bindings: LibraryBindings,
                     function_indices: dict[str, int], module_sha256: str) -> dict:
    names = tuple(export["name"] for export in bindings.abi["exports"])
    spans = export_source_spans(data, names)
    owned_bytes = bool(bindings.target.max_buffer_bytes)
    exports = []
    seen_indices = set()
    for index, name in enumerate(names):
        span = spans.get(name)
        if span is None:
            raise BrowserBuildError(f"debug map: {source.as_posix()}: expected a unique public declaration of {name}")
        wasm_export = BYTES_INVOKE_EXPORT if owned_bytes else name
        function_index = function_indices.get(wasm_export)
        if function_index is None or function_index in seen_indices:
            raise BrowserBuildError(f"debug map: {wasm_export}: expected a unique Wasm function index")
        seen_indices.add(function_index)
        exports.append({
            "name": name,
            "sourceSpan": {"startByte": span.start_byte, "endByte": span.end_byte,
                           "line": span.line, "byteColumn": span.byte_column},
            "checkedEntry": wrapper_name(index),
            "cEntry": BYTES_INVOKE_EXPORT if owned_bytes else c_entry_name(index),
            "wasmExport": wasm_export,
            "functionIndex": function_index,
        })
    return {"kind": "ouro.browser-debug-map.v1", "source": {"path": source.as_posix(), "sha256": sha256_bytes(data)},
            "moduleSha256": module_sha256, "exports": exports}


def build(args: argparse.Namespace) -> None:
    locked = getattr(args, "locked", False)
    if locked and args.project_root is None:
        raise BrowserBuildError("--locked requires --project-root")
    root = ROOT if args.project_root is None else args.project_root.resolve(strict=True)
    mount_toolchain = root != ROOT
    source_path = args.source.resolve(strict=True)
    if not source_path.is_relative_to(root):
        raise BrowserBuildError(f"source {source_path}: expected a program under {root}")
    source = source_path.relative_to(root)
    if locked and Path(os.path.abspath(args.source)) != source_path:
        raise BrowserBuildError(f"source {args.source}: locked builds require an entry path without links")
    if mount_toolchain and _toolchain_mount(source.as_posix()):
        raise BrowserBuildError(f"source {source}: toolchain mounts are reserved for imported modules")
    if source in (BOOL_TYPES, U64_TYPES) or not FILE_NAME.fullmatch(source.name):
        scope = "project" if mount_toolchain else "repository"
        raise BrowserBuildError(f"source: expected a program .ouro file in the {scope}")
    compiler = args.compiler.resolve(strict=True)
    validator = args.wasm_opt.resolve(strict=True)
    out = args.out.absolute()
    if out.exists() or out.is_symlink():
        raise BrowserBuildError(f"output: path already exists: {out}")
    bindings = library_bindings(source, args)
    target = bindings.target
    package_lock = BrowserPackageLock(root) if locked else None
    source_units = capture_browser_sources(root, *bindings.type_sources, source.as_posix(), mount_toolchain=mount_toolchain,
                                           package_lock=package_lock)
    source_hashes = {name: sha256_bytes(data) for name, data in source_units.items()}
    locked_snapshot = package_lock.verify(source_units) if package_lock is not None else None

    def recheck_inputs():
        bindings.recipe.verify()
        if package_lock is not None and package_lock.verify(source_units) != locked_snapshot:
            raise BrowserBuildError("locked package inputs changed since verification")

    out.parent.mkdir(parents=True, exist_ok=True)
    env = build_environment()

    with tempfile.TemporaryDirectory(prefix=".browser-wasm-", dir=out.parent) as temp:
        work = Path(temp)
        sdk_root = args.emscripten_root.resolve(strict=True)
        notices = bindings.recipe.capture_notices(ROOT, sdk_root)
        tools = prepare_wasm_tools(args.llvm_bin.resolve(strict=True), sdk_root, validator, args.node, work, env)
        compiler_hash = digest(compiler)
        checked = emit_checked_c(compiler, source, source_units, bindings.declarations, work, env,
                                 exports=bindings.abi["exports"])
        bridge = work / "entry.c"
        bridge.write_text(bindings.bridge, encoding="utf-8", newline="\n")
        bundle = Path(tempfile.mkdtemp(prefix="publish-", dir=work))
        wasm = bundle / "module.wasm"
        c_inputs, function_indices, module_hash = compile_browser_wasm(
            checked, bridge, tools, target, bindings.wasm_exports, wasm, work, env,
            optimize_size=getattr(args, "optimize_size", False),
        )
        abi = bundle / "abi.json"
        write_json(abi, bindings.abi)
        loader = bundle / "abi.mjs"
        loader.write_bytes(bindings.adapter)
        run_phase(
            "Wasm engine validation",
            [tools.node, "--input-type=module", "-e", NODE_VALIDATOR, wasm, abi, loader],
            work, env,
        )
        tool_evidence = tools.checked_evidence(compiler, compiler_hash)
        artifacts = {path.name: {"sha256": digest(path)} for path in (wasm, abi, loader)}
        if getattr(args, "debug_map", False):
            if artifacts[wasm.name]["sha256"] != module_hash:
                raise BrowserBuildError("debug map: Wasm module changed after reading its exports")
            write_json(bundle / "debug-map.json", debug_export_map(
                source, source_units[source.as_posix()], bindings, function_indices, module_hash,
            ))
        manifest = bundle / "manifest.json"
        write_json(manifest, {
            "kind": "ouro.browser-library.v1",
            "target": target.metadata(supported_intrinsics(c_inputs)),
            "source": {"path": source.as_posix(), "sha256": source_hashes[source.as_posix()]},
            "sourceUnits": source_hashes,
            "buildInputs": bindings.recipe.hashes(),
            "notices": notices,
            **({"packageLock": package_lock.receipt()} if package_lock is not None else {}),
            **({"boolTypesSha256": source_hashes[BOOL_TYPES.as_posix()]} if BOOL_TYPES.as_posix() in bindings.type_sources else {}),
            "checkedC": {"sha256": c_inputs.sha256(checked), "fuel": int(FUEL),
                         "emissionOptions": emission_options(len(bindings.abi["exports"]))},
            "bridgeSha256": c_inputs.sha256(bridge),
            "runtime": {path.name: c_inputs.sha256(path) for path in (*RUNTIME_SOURCES, RUNTIME / "ouro_rt.h")},
            "cInputs": c_inputs.metadata(),
            "toolchain": {"llvmVersion": LLVM_VERSION,
                          "emscriptenVersion": EMSCRIPTEN_VERSION, "emscriptenRevision": EMSCRIPTEN_REVISION,
                          "emscriptenSources": {path.relative_to(sdk_root).as_posix(): c_inputs.sha256(path)
                                                for path in tools.sdk_sources},
                          **tool_evidence},
            "artifacts": artifacts,
        })
        if manifest.stat().st_size > MAX_RECEIPT_BYTES:
            raise BrowserBuildError(f"compiler receipt: exceeds {MAX_RECEIPT_BYTES} bytes")
        publish_bundle(bundle, out, recheck=recheck_inputs)


class SingleOption(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest, None) is not None:
            parser.error(f"duplicate option {option_string}")
        setattr(namespace, self.dest, values)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("source", type=Path)
    parser.add_argument("--project-root", type=Path, action=SingleOption, help="directory containing the program and its local imports")
    parser.add_argument("--locked", action="store_true", help="verify imported package trees against the project's version-2 Ouro.lock")
    parser.add_argument("--debug-map", action="store_true", help="write a local source map for public Wasm function exports")
    parser.add_argument("--optimize-size", action="store_true", help="use Clang -Oz and LLD --strip-all")
    parser.add_argument("--target", choices=("wasm32",), action=SingleOption)
    declarations = parser.add_mutually_exclusive_group(required=True)
    declarations.add_argument("--export", action=SingleOption, help="public unary function name")
    declarations.add_argument("--abi", type=Path, action=SingleOption, help="ABI v1 JSON declarations for public scalar exports")
    parser.add_argument("--signature", choices=(*SCALAR_TYPES, "bytes"), action=SingleOption, help="unary export type (default: bool)")
    parser.add_argument("--compiler", required=True, type=Path, action=SingleOption, help="prepared Ouro C compiler")
    parser.add_argument("--llvm-bin", required=True, type=Path, action=SingleOption, help=f"LLVM {LLVM_VERSION} bin directory")
    parser.add_argument("--emscripten-root", required=True, type=Path, action=SingleOption,
                        help=f"prepared Emscripten {EMSCRIPTEN_VERSION} sources and sysroot headers")
    parser.add_argument("--wasm-opt", required=True, type=Path, action=SingleOption, help=f"Binaryen {BINARYEN_VERSION} validator")
    parser.add_argument("--node", action=SingleOption, help="Node.js command for Wasm validation (default: node)")
    parser.add_argument("--out", required=True, type=Path, action=SingleOption, help="fresh artifact directory")
    args = parser.parse_args()
    if args.locked and args.project_root is None:
        parser.error("--locked requires --project-root")
    if args.node is None:
        args.node = "node"
    try:
        build(args)
    except (BrowserBuildError, OSError, ValueError) as error:
        print(f"BROWSER_BUILD_FAIL: {args.source}: {error}", file=sys.stderr)
        return 1
    print(f"BROWSER_BUILD_OK {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
