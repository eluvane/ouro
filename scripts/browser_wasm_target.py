"""Target profile for the experimental checked browser library build."""

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class BrowserWasmTarget:
    profile: str
    triple: str
    llvm_version: str
    cpu: str
    abi_version: int
    runtime_version: int
    pointer_bits: int
    pointer_alignment_bytes: int
    usize_bits: int
    usize_alignment_bytes: int
    page_bytes: int
    initial_memory_bytes: int
    max_memory_bytes: int
    stack_bytes: int
    max_buffer_bytes: int = 0

    def compiler_flags(self) -> tuple[str, ...]:
        return ("--no-default-config", f"--target={self.triple}", f"-mcpu={self.cpu}")

    def linker_flags(self) -> tuple[str, ...]:
        return (
            "--no-entry",
            "--stack-first",
            "-z", f"stack-size={self.stack_bytes}",
            f"--initial-memory={self.initial_memory_bytes}",
            f"--max-memory={self.max_memory_bytes}",
        )

    def _word_layouts(self) -> tuple[tuple[str, str, int, int, bool], ...]:
        return (
            ("U8", "__UINT8_TYPE__", 8, 1, False),
            ("I32", "__INT32_TYPE__", 32, 4, True),
            ("U32", "__UINT32_TYPE__", 32, 4, False),
            ("U64", "__UINT64_TYPE__", 64, 8, False),
            ("USize", "__SIZE_TYPE__", self.usize_bits, self.usize_alignment_bytes, False),
        )

    def c_layout_assertions(self) -> str:
        checks = [
            '#ifndef __wasm32__',
            '#error Browser target requires wasm32',
            '#endif',
            '_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "wasm32 byte order");',
        ]
        layouts = (("pointer", "void *", self.pointer_bits, self.pointer_alignment_bytes, False), *self._word_layouts())
        for name, c_type, bits, alignment, _ in layouts:
            checks.append(
                f'_Static_assert(sizeof({c_type}) * __CHAR_BIT__ == {bits} && _Alignof({c_type}) == {alignment},'
                f' "wasm32 {name} layout");'
            )
        return "\n".join(checks) + "\n"

    def metadata(self, supported_intrinsics: list[str] | None = None) -> dict[str, object]:
        metadata = {
            "profile": self.profile,
            "triple": self.triple,
            "llvm_version": self.llvm_version,
            "cpu": self.cpu,
            "abi_version": self.abi_version,
            "runtime_version": self.runtime_version,
            "byte_order": "little",
            "pointer": {"bits": self.pointer_bits, "alignment_bytes": self.pointer_alignment_bytes},
            "words": {
                name: {"bits": bits, "alignment_bytes": alignment, "signed": signed}
                for name, _, bits, alignment, signed in self._word_layouts()
            },
            "supported_intrinsics": supported_intrinsics or [],
            "memory": {
                "page_bytes": self.page_bytes,
                "initial_bytes": self.initial_memory_bytes,
                "max_bytes": self.max_memory_bytes,
                "shared": False,
            },
            "stack_bytes": self.stack_bytes,
        }
        if self.max_buffer_bytes:
            metadata["max_buffer_bytes"] = self.max_buffer_bytes
        return metadata


BROWSER_WASM_TARGET = BrowserWasmTarget(
    profile="wasm32-browser-bool-v1",
    triple="wasm32-unknown-emscripten",
    llvm_version="21.1.5",
    cpu="mvp",
    abi_version=1,
    runtime_version=1,
    pointer_bits=32,
    pointer_alignment_bytes=4,
    usize_bits=32,
    usize_alignment_bytes=4,
    page_bytes=64 * 1024,
    initial_memory_bytes=256 * 1024,
    max_memory_bytes=4 * 1024 * 1024,
    stack_bytes=64 * 1024,
)

BROWSER_WASM_U64_TARGET = replace(BROWSER_WASM_TARGET, profile="wasm32-browser-u64-v1")
BROWSER_WASM_SCALAR_TARGET = replace(BROWSER_WASM_TARGET, profile="wasm32-browser-scalar-v1")
BROWSER_WASM_BYTES_TARGET = replace(BROWSER_WASM_TARGET, profile="wasm32-browser-bytes-v1", max_buffer_bytes=16 * 1024)
