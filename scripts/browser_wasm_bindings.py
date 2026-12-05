"""Checked Ouro declarations and C bindings for the browser scalar ABI."""

from dataclasses import dataclass
import json
from pathlib import Path
import re
import stat


BOOL_TYPES = Path("std/types.ouro")
U64_TYPES = Path("runtime/word_u64.ouro")
SCALAR_TYPES = {"bool": (BOOL_TYPES, "Bool"), "u64": (U64_TYPES, "MachineU64")}
C_TYPES = {"bool": "uint32_t", "u64": "uint64_t"}
EXPORT_SOURCE_TYPES = {**{kind: name for kind, (_, name) in SCALAR_TYPES.items()}, "bytes": "List Nat"}
LINKER_MEMORY_EXPORT = "ouro_browser_internal_memory"
WRAPPER_EXPORT = "ouro_browser_typed_entry"
BYTES_INVOKE_EXPORT = "invoke_bytes"
MAX_SCHEMA_BYTES = 64 * 1024
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_NAMED_DECLARATIONS = {"def", "axiom", "inductive", "effect", "intrinsic", "extern", "record"}


def check_export_name(name: str) -> None:
    if not isinstance(name, str) or not IDENTIFIER.fullmatch(name) or name in (LINKER_MEMORY_EXPORT, WRAPPER_EXPORT):
        raise ValueError("export: expected a nonreserved Ouro identifier of 1 to 128 ASCII bytes")


@dataclass(frozen=True)
class ScalarExport:
    name: str
    parameters: tuple[str, ...]
    result: str

    def __post_init__(self) -> None:
        check_export_name(self.name)
        types = (*self.parameters, self.result)
        if len(self.parameters) > 32 or any(not isinstance(item, str) or item not in SCALAR_TYPES for item in types):
            raise ValueError(f"export {self.name}: expected up to 32 bool/u64 parameters and a bool/u64 result")

    def schema(self) -> dict:
        return {"name": self.name, "parameters": list(self.parameters), "result": self.result}


def unique_fields(pairs: list[tuple]) -> dict:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("browser ABI: duplicate JSON field")
    return record


def read_abi_bytes(path: Path) -> bytes:
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError(f"{path}: ABI input must be a regular file")
    with path.open("rb") as stream:
        data = stream.read(MAX_SCHEMA_BYTES + 1)
    if len(data) > MAX_SCHEMA_BYTES:
        raise ValueError(f"{path}: ABI input exceeds {MAX_SCHEMA_BYTES} bytes")
    return data


def parse_exports(path: Path, data: bytes) -> tuple[ScalarExport, ...]:
    try:
        abi = json.loads(data.decode("utf-8"), object_pairs_hook=unique_fields)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValueError(f"{path}: invalid ABI JSON: {error}") from error
    if (not isinstance(abi, dict) or abi.keys() != {"abiVersion", "imports", "exports"}
            or type(abi["abiVersion"]) is not int or abi["abiVersion"] != 1 or abi["imports"] != []):
        raise ValueError(f"{path}: expected browser ABI v1 with an empty imports list")
    entries = abi["exports"]
    if not isinstance(entries, list) or not 1 <= len(entries) <= 64:
        raise ValueError(f"{path}: expected 1 to 64 exports")
    exports = []
    for entry in entries:
        if (not isinstance(entry, dict) or entry.keys() != {"name", "parameters", "result"}
                or not isinstance(entry["parameters"], list)):
            raise ValueError(f"{path}: invalid ABI export declaration")
        exports.append(ScalarExport(entry["name"], tuple(entry["parameters"]), entry["result"]))
    names = {entry.name for entry in exports}
    if len(names) != len(exports):
        raise ValueError(f"{path}: duplicate ABI export name")
    if any(wrapper_name(index) in names for index in range(len(exports))):
        raise ValueError(f"{path}: export name collides with a generated declaration")
    return tuple(exports)


def read_exports(path: Path) -> tuple[ScalarExport, ...]:
    return parse_exports(path, read_abi_bytes(path))


def used_types(exports: tuple[ScalarExport, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(kind for export in exports for kind in (*export.parameters, export.result)))


def wrapper_name(index: int) -> str:
    return WRAPPER_EXPORT if index == 0 else f"{WRAPPER_EXPORT}_{index}"


@dataclass(frozen=True)
class ExportSourceSpan:
    start_byte: int
    end_byte: int
    line: int
    byte_column: int


def export_source_spans(data: bytes, names: tuple[str, ...]) -> dict[str, ExportSourceSpan]:
    from structural_quality_legacy import lex

    try:
        source = data.decode("utf-8")
        tokens, _ = lex(source, "ouro", collect_comments=False)
    except ValueError:
        return {}
    declarations = {name: [] for name in names}
    for index, token in enumerate(tokens[1:], 1):
        if token.value not in declarations or tokens[index - 1].value not in _NAMED_DECLARATIONS:
            continue
        private = index > 1 and tokens[index - 2].value == "private"
        start = index - (2 if private else 1)
        if start == 0 or tokens[start - 1].value == ";":
            declarations[token.value].append((token, private))
    spans = {}
    for name, candidates in declarations.items():
        if len(candidates) != 1 or candidates[0][1]:
            continue
        token, _ = candidates[0]
        # Lexer positions index decoded text. Map offsets address the captured bytes.
        line_start = source.rfind("\n", 0, token.start) + 1
        start = len(source[:token.start].encode("utf-8"))
        end = start + len(token.value.encode("utf-8"))
        column = len(source[line_start:token.start].encode("utf-8")) + 1
        spans[name] = ExportSourceSpan(start, end, token.line, column)
    return spans


def annotate_export_failure(source: Path, wrapper: str, exports: list[dict], failure: str,
                            *, source_data: bytes | None = None) -> str:
    by_declaration = {wrapper_name(index): export for index, export in enumerate(exports)}
    prefix = f"{wrapper}:"
    matches = set()
    for line in failure.splitlines():
        if line.startswith(prefix):
            identifiers = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", line[len(prefix):])
            matches.update(by_declaration.keys() & identifiers)
    if len(matches) != 1:
        return failure
    declaration, = matches
    export = by_declaration[declaration]
    name = export["name"]
    location = source.as_posix()
    position = export_source_spans(source_data, (name,)).get(name) if source_data is not None else None
    if position is not None:
        location = f"{location}:{position.line}:{position.byte_column}"
    kinds = (*export["parameters"], export["result"])
    signature = " -> ".join(EXPORT_SOURCE_TYPES[kind] for kind in kinds)
    return f"{location}: checking browser export {name} (expected {signature})\n{failure}"


def ouro_declarations(exports: tuple[ScalarExport, ...], imports: dict[str, str]) -> str:
    lines = []
    type_names = {}
    for index, (kind, path) in enumerate(imports.items()):
        alias = f"BrowserTypes{index}"
        lines.append(f'import "{path}" as {alias};')
        type_names[kind] = f"{alias}.{SCALAR_TYPES[kind][1]}"
    for index, export in enumerate(exports):
        names = [f"arg{i}" for i in range(len(export.parameters))]
        params = "".join(f" (arg{i} : {type_names[kind]})" for i, kind in enumerate(export.parameters))
        call = " ".join([f"BrowserProgram.{export.name}", *names])
        lines.append(f"def {wrapper_name(index)}{params} : {type_names[export.result]} :=\n  {call};")
    return "\n".join(lines) + "\n"


def c_entry_name(index: int) -> str:
    return f"ouro_browser_entry_{index}"


def c_function(export: ScalarExport, index: int) -> str:
    params = ", ".join(f"{C_TYPES[kind]} arg{i}" for i, kind in enumerate(export.parameters)) or "void"
    lines = [
        f'__attribute__((export_name("{export.name}")))',
        f"{C_TYPES[export.result]} {c_entry_name(index)}({params})",
        "{",
    ]
    for i, kind in enumerate(export.parameters):
        if kind == "bool":
            lines.extend([f"    if (arg{i} > 1)", "        __builtin_trap();"])
    lines.extend([
        "    ouro_heap_context *scope = ouro_heap_context_enter();",
        f'    ouro_v *result = ouro_export_value(named_entry_index("{wrapper_name(index)}"));',
    ])
    for i, kind in enumerate(export.parameters):
        box = f"ouro_nat_u64(arg{i})" if kind == "u64" else f"ouro_ctor(arg{i} == 1 ? 0 : 1, 0, 0)"
        lines.append(f"    result = ouro_apply(result, {box});")
    if export.result == "bool":
        lines.extend([
            "    if (result == 0 || result->n != 0 || result->tag < 0 || result->tag > 1)",
            "        __builtin_trap();",
            "    uint32_t value = result->tag == 0;",
        ])
    else:
        lines.extend(["    uint64_t value;", "    if (!ouro_nat_to_u64(result, &value))", "        __builtin_trap();"])
    lines.extend(["    ouro_heap_context_leave(scope, 0);", "    return value;", "}", ""])
    return "\n".join(lines)
