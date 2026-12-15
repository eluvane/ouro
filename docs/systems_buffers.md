# Checked buffer ranges

The [range operations](../compiler/systems/ranges.ouro) fill, copy into and
read slices of a scoped U8 or U32 buffer. They build a closed program for the
[structured buffer executor](architecture.md#structured-buffer-programs).
The executor on Windows x86-64 allocates and releases the storage.

```ouro
import "compiler/systems/ranges.ouro";

def packet_program : Either SystemsRangeError Sys :=
    let packet := MkSystemsBufferRange 0 4 in
    let middle := MkSystemsBufferRange 1 2 in
    systems_buffer_check_ranges SystemsBufferU8 4
      [ BufferRangeFill packet (SystemsBufferByte (u8_literal 0))
      , BufferRangeCopyIn middle [SystemsBufferByte (u8_literal 80), SystemsBufferByte (u8_literal 69)]
      , BufferRangeRead packet
      ];
```

In a source file at the project root, this example returns a checked program.
Import `runtime/systems_buffer.ouro` and `runtime/managed.ouro` in the
Win64 entry module. Pass the successful result to `systems_run_windows`. Its four byte reads are
`0, 80, 69, 0`. The [Win64 example](../tests/native_managed/systems_ranges.ouro)
reads a slice from one allocation and copies the resulting values into another.

## Units and access

`MkSystemsBufferRange start count` describes a half-open range in **elements**.
For U32, elements 1 and 2 have byte offsets 4 and 8. The whole range must fit
the allocation. An empty range may start at its end. Use
`systems_buffer_subrange parent inner` to validate a relative range and
obtain its absolute start. The resulting range is checked against the
allocation when used.

| Operation | Behavior |
|---|---|
| `BufferRangeFill range scalar` | Stores the value in each element under one exclusive loan. |
| `BufferRangeCopyIn range values` | Stores the supplied scalar values under one exclusive loan. Their number must equal the range count. |
| `BufferRangeRead range` | Reads the elements under one shared loan. The executor returns every read in program order. |

Stores must match the layout and can extend the initialized prefix one
element at a time. Reads require every selected element to be initialized.
Empty operations still acquire a loan. An empty fill stores no scalar,
and an empty copy requires an empty input list.

`systems_buffer_check_ranges layout extent operations` validates the extent,
the ranges and the copy inputs. The allocation counts as one operation.
Each range counts as one loan plus one access per element. The existing limit
of 1,024 operations therefore allows 1,022 elements in a single fill.
The byte capacity limit is 65,536, including for U32 buffers. Each range
must fit the remaining operation budget before the tool builds its accesses.
`BufferRangeAt` identifies the one-based range operation. `BufferRangeRejected`
preserves the diagnostic from the check of the expanded program.

To insert a range into a program with other allocations, moves or loans, use
`systems_buffer_range_loan extent owner fresh operation`. Pass the current
owner, its element count and the next fresh loan name. Put the resulting
`SysOp` inside the owner's scope and call `systems_check` on the entire
program. It checks the actual bindings, permissions, bounds of each emitted
access, initialization and total operation budget before execution. An empty
loan has no element access, so the declared extent is its only range check.
