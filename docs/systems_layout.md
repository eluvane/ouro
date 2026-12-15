# Win64 structure layout

The [layout module](../runtime/win64_layout.ouro) computes the natural
Windows x86-64 layout of records and fixed-size arrays. Use it for an
external function that accepts caller-owned storage by pointer. The platform
prototype determines which layout and access mode the function requires.
The layout is ordinary Ouro data. The [foreign declaration checker](../compiler/primitive_registry.ouro)
continues to validate the calling convention, argument types and return type.

## Describe storage

Build a scalar with `win64_scalar_layout`. Supported kinds are signed and
unsigned 8-, 16-, 32- and 64-bit integers, `F32`, `F64`, `USize` and
`Win64Pointer`. A pointer field stores a `RawPtr U8`. Scalar size and
alignment are 1, 2, 4 or 8 bytes on this target.

`win64_struct_layout fields` places fields in declaration order. It pads
each start to the field alignment and the final size to the largest
alignment. `win64_array_layout element count` uses that element's full
size as the stride, including tail padding. Records and arrays can be
nested. Both constructors return `Either Win64LayoutError Win64Layout`.
Empty records, zero counts and sizes outside `USize` are errors.

```ouro
import "../runtime/win64_layout.ouro";

def example_layout : Either Win64LayoutError Win64Layout :=
    win64_struct_layout [win64_scalar_layout Win64U8,
      win64_scalar_layout Win64Pointer, win64_scalar_layout Win64U16];
```

In this example the three byte offsets are 0, 8 and 16. The record
occupies 24 bytes and requires alignment 8. Use `win64_layout_size` and
`win64_layout_alignment` to obtain those requirements.

## Locate and access fields

`win64_root layout` selects the complete layout. `win64_field parent index`
selects a record field and `win64_element parent index` selects an array
element. Indices start at zero. Both operations preserve the root and return
a typed error on the wrong kind of parent or an invalid index.
`win64_offset location` gives the byte offset from the root.

The [pointer module](../runtime/win64_layout_pointer.ouro) provides two
operations over a live allocation.

- `win64_address base capacity location` returns the selected address as a
  `RawPtr U8`. It checks alignment, nonzero address, the full root size
  against the supplied capacity and the final byte address for overflow.
- `win64_scalar_pointer Win64U16 base capacity location` also checks the
  declared scalar kind and returns a `RawPtr U16`. Apply `raw_load_u16`
  or `raw_store_u16` only with the required permission. Signed, unsigned,
  floating-point and pointer fields have distinct kinds even at equal widths.

These are `Runtime` actions with an `Either Win64LayoutError` result.
The caller supplies the true allocation extent and keeps the allocation live
for every access through the returned pointer. A load requires initialized
bytes. Writes and foreign calls require the permissions and aliasing rules of
the allocation and the function. Reading a pointer field does not establish
the lifetime of its target. The API covers naturally aligned members. Bit
fields, unions, flexible arrays, explicit packing and aggregate-by-value
calls are outside its scope.

## Call a Windows function

The [file metadata adapter](../runtime/platform/windows_file_layout.ouro)
describes `WIN32_FILE_ATTRIBUTE_DATA` as an attribute word, three nested
`FILETIME` records, and two size words in Windows field order.
The [ABI description](../runtime/platform/windows_file_metadata_abi.ouro)
also supplies the allocation size and attribute offset to the native
compiler's file kind and file predicate helpers. The layout tests check
both constants against the computed field layout.
`windows_file_metadata_into path units base capacity` validates the output
buffer and calls `GetFileAttributesExW` with `GetFileExInfoStandard`.
Supply a live, terminated UTF-16 path and a disjoint, writable output
allocation of at least 36 bytes aligned to 4. The path length excludes the
terminator. The synchronous call borrows both addresses through its return.
Success yields the root location for the initialized record. Failure returns
a layout error or a Windows status. The output bytes on failure are unspecified.

On Windows x86-64, run the focused checks from the repository root with a
prepared native builder and GCC-compatible Windows headers.

```powershell
python -B scripts/win32_file_layout.py --builder _build/native/ouro-native-build.exe
```

The [native fixture](../tests/win32_file_layout.ouro) calls the adapter. The
[C fixture](../tests/win32_file_layout.c) checks the declared structure,
calling convention and field offsets against `windows.h`. Both read metadata
for the same file. The runner compares every field, the missing-file status
and the compiler verdicts for an unsupported by-value declaration and direct
use of the private location constructor. It also
runs the [layout tests](../tests/win64_layout_tests.ouro) for nested arrays,
padding, machine overflow, address checks and typed memory access.
