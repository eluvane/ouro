# Ouro standard library guide

[Choose a module by task](#modules) or look up a declaration in the
[generated signature index](api/README.md). To run a complete example and
compare its output, start with [practical programs](practical_programs.md#runnable-examples).

Imports here assume a file one directory below the repository root.
Adjust paths relative to the importing file. Expression fragments belong
inside definitions with the indicated inputs in scope. Check the
[runtime limits](effects_design.md#runtime-surface) before choosing an IO
operation for a particular host.

## Modules

Each module link opens its signatures. The task links explain how to use them.

| Task | Modules |
| --- | --- |
| Shared types and [results](#fallible-values) | [`std/types.ouro`](api/std_types.md), [`std/prelude.ouro`](api/std_prelude.md), [`std/data.ouro`](api/std_data.md), [`std/result.ouro`](api/std_result.md) |
| [Equality and accessibility](#equality-and-accessibility) | [`std/proofs.ouro`](../std/proofs.ouro), [`std/eq.ouro`](api/std_eq.md), [`std/wf.ouro`](api/std_wf.md) |
| [Function composition](#function-composition) and [callbacks](#callback-sections) | [`std/logic.ouro`](api/std_logic.md) |
| Lists and [iterators](#lazy-iterators) | [`std/collections.ouro`](api/std_collections.md), [`std/iter.ouro`](api/std_iter.md), [`std/range.ouro`](api/std_range.md) |
| Text and [numbers](#numbers) | [`std/string.ouro`](api/std_string.md), [`std/text.ouro`](api/std_text.md), [`std/num.ouro`](api/std_num.md), [`std/format.ouro`](api/std_format.md), [`std/utf8_scalar.ouro`](api/std_utf8_scalar.md) |
| [Bounded counts by domain](#bounded-counts) | [`std/natx.ouro`](api/std_natx.md) |
| [Checked bytes](#checked-bytes), views, hexadecimal and sequential binary reads | [`std/bytes.ouro`](api/std_bytes.md), [`std/byte_view.ouro`](api/std_byte_view.md), [`std/hex.ouro`](api/std_hex.md), [`std/byte_cursor.ouro`](api/std_byte_cursor.md), [`std/leb128.ouro`](api/std_leb128.md) |
| Validate an octet list against the browser's 16 KiB limit | [`std/byte_validation.ouro`](api/std_byte_validation.md) |
| [SHA-256 and HMAC](#one-shot-sha-256-and-hmac), [incremental SHA-256](#incremental-sha-256) | [`std/crypto.ouro`](api/std_crypto.md) |
| [CLI arguments](#cli-arguments) and configuration | [`std/args.ouro`](api/std_args.md), [`std/cli.ouro`](api/std_cli.md), [`std/config.ouro`](api/std_config.md), [`std/configx.ouro`](api/std_configx.md) |
| [IO and runtime actions](effects_design.md#runtime-surface) | [`std/io.ouro`](api/std_io.md), [`std/runtime.ouro`](api/std_runtime.md), [`std/async.ouro`](api/std_async.md), [`std/executable.ouro`](api/std_executable.md) |
| [Files and workspace](#filesystem-workspace-and-config) | [`std/fs.ouro`](api/std_fs.md), [`std/fsx.ouro`](api/std_fsx.md), [`std/fs_walk.ouro`](api/std_fs_walk.md), [`std/fs_bounded.ouro`](api/std_fs_bounded.md), [`std/fs_replace.ouro`](api/std_fs_replace.md), [`std/workspace.ouro`](api/std_workspace.md) |
| [Line processing](#linedata-processors) and [structured data](#json-csv-and-tables) | [`std/lines.ouro`](api/std_lines.md), [`std/json.ouro`](api/std_json.md), [`std/jsonx.ouro`](api/std_jsonx.md), [`std/csv.ouro`](api/std_csv.md), [`std/table.ouro`](api/std_table.md), [`std/tablex.ouro`](api/std_tablex.md) |
| [JSON-RPC](#json-rpc) and [HTTP](#http-messages-and-requests) | [`std/jsonrpc.ouro`](api/std_jsonrpc.md), [`std/http.ouro`](api/std_http.md) |
| [Processes](#process-runners-and-command-workflows) and [reports](#validation-and-reports) | [`std/process.ouro`](api/std_process.md), [`std/processx.ouro`](api/std_processx.md), [`std/validation.ouro`](api/std_validation.md), [`std/report.ouro`](api/std_report.md), [`std/workflow.ouro`](api/std_workflow.md) |

[`std/practical.ouro`](../std/practical.ouro) groups common collection,
text, CLI, file, data, and workflow imports. Import specialized modules
such as `std/crypto.ouro` and `std/http.ouro` separately.

`std/string_prims.ouro` declares the `String` type and its pure primitives.
`std/string.ouro` uses them for text operations, so callers can import string,
byte and crypto helpers independently of platform IO. Import `std/io.ouro` for
IO helpers or `std/runtime.ouro` for raw IO operations. `std/executable.ouro`
supplies the current image-path query.

`std/utf8_scalar.ouro` provides `utf8_scalar_checked` for a scalar-to-UTF-8
conversion that rejects surrogates and out-of-range values. Its
`utf8_scalar_bytes` encoder requires an already validated scalar.
`utf8_prefix_width first second` returns 1 for ASCII, 0 for an invalid prefix,
or the expected width of a multibyte sequence (2 to 4 bytes). Callers must
check that each remaining byte is present and in the range 128 to 191.

`std/natx.ouro` provides `eq_nat_list` for elementwise equality of `List Nat`.
It stops at the first unequal element.

## Equality and accessibility

Import `std/proofs.ouro` to use `Eq`, `refl`, `J`, `Acc` and their eliminators
with the `Nat` and `Unit` from `std/types.ouro`. A plain import exposes these
names alongside the standard prelude. For a qualified reference, import the
module that declares the name with an alias and select its public members.

```ouro
import "../std/prelude.ouro", "../std/proofs.ouro";

def add_zero_left (x : Nat) : Eq Nat (add Z x) x := refl Nat x;
```

The standalone `std/eq.ouro`, `std/wf.ouro` and `std/vec_demo.ouro` examples
each declare their own `Nat`. `std/wf.ouro` also declares its own `Unit` with
constructor `tt`. Use a selective import when a program needs one of these
example types alongside the standard types.

## Function composition

[`std/logic.ouro`](api/std_logic.md) provides `compose A B C after before : A -> C`. It applies
`before` to the input, then `after` to the intermediate value.

```ouro
import "../std/logic.ouro";
import "../std/prelude.ouro";

def twice_then_increment : Nat -> Nat :=
  compose Nat Nat Nat (add 1) (mul 2);
```

`twice_then_increment 4` returns `9`.

## Callback sections

`std/logic.ouro` provides `flip A B C f right left`, which calls an ordinary
binary function as `f left right`. Partially applying `flip A B C f right`
produces a typed `A -> C` callback with the right argument fixed.

For example, `flip Nat Nat Nat sub 2` takes a number and subtracts two
from it. Applying that callback to `5` yields `3`.

## Fallible values

`str_trim_nonempty` in `std/text.ouro` trims both ends of a string and
returns `Nothing` if no text remains. To take the first usable value,
`find_map` in `std/collections.ouro` stops at the first `Just` and returns
`Nothing` if every conversion fails. For example,
`find_map String String str_trim_nonempty [" ", " blue ", "red"]`
returns `Just String "blue"`.

`std/data.ouro` provides `maybe_unwrap_or_else A fallback value` for a
`Maybe A`. The fallback has type `Unit -> A` and is called only for `Nothing`;
`Just x` returns `x`. Use `fromMaybe` when the default is already a value.

`std/result.ouro` treats `Either E A` as a result: `Left` carries the error
and `Right` carries the value. `result_unwrap_or_else E A fallback value`
returns the value on `Right`; on `Left` it calls `fallback : E -> A` with the
original error. The fallback is called only for `Left`. Use `result_bind` to
continue with another fallible operation and `result_map_err` to change an
error type while retaining the result.

`result_ensure E A error predicate result` checks a successful value.
It preserves the original `Right` when the predicate holds and returns
`Left E A error` otherwise. An existing `Left` passes through without
calling the predicate.

`std/data.ouro` provides `maybe_bind A B value next` to continue a `Maybe`
computation. It calls `next : A -> Maybe B` only for `Just`; `Nothing` passes
through without calling it.

```ouro
import "../std/data.ouro";

def next_if_present (value : Nat) : Maybe Nat :=
    match value with
    | Z => Nothing Nat
    | S _ => Just Nat (S value)
    end;

def example : Maybe Nat :=
    maybe_bind Nat Nat (Just Nat 2) next_if_present;
```

`std/collections.ouro` provides `list_traverse_maybe A B f xs` for an ordered
list of fallible conversions. It returns `Just []` for an empty list, `Just`
with all converted values when every call succeeds, or `Nothing` at the first
failure. `list_traverse_result E A B f xs` preserves the first typed error and
does not call `f` on later elements. `list_try_fold_result E A S step initial xs`
and `list_try_fold_maybe A S step initial xs` likewise stop at the first failure;
an empty list returns `Right initial` or `Just initial`. `filter_map` drops
missing values when that is the intended behavior.

## CLI arguments

Run the `argv` action from `std/io.ouro` and pass the full list to
`cli_from_argv`. It skips the program path at index zero. If the list
already starts with the first user argument, use `cli_parse`.

Pass flag names without dashes. A declared flag such as `--verbose` leaves
the next word available as a positional argument. Supply option values as
`--limit 4` or `--limit=4`. Use the `=` form if a value starts with `-`.
Use `--` to treat all following words as positional.

```ouro
import "../std/cli.ouro";

def render_limit (av : List String) : String :=
    let parsed : Args := cli_from_argv ["verbose"] av in
    match cli_required_nat parsed "limit" with
    | Left e => cli_error_message e
    | Right n => str_of_nat n
    end;
```

For `["tool", "--verbose", "--limit", "4"]`, `render_limit` returns
`"4"`. A missing limit returns `"missing required option --limit"`.

For strict parsing, call `args_argv_options_complete` with the same flag
names and full argument list first. This checks whether non-flag long
options have values. Check allowed option names and value types separately.
`cli_required`, `cli_required_nat`, `cli_required_bool`, and
`cli_required_pos` return `Either CliError A`. Handle the error branch
before using the value. Read a bare flag with `cli_flag` and a boolean
value such as `--enabled=false` with `cli_required_bool`.

## Line/data processors

`std/lines.ouro` reads input into memory before operating on a `List String`.
Its stdin helpers call `read_all` from `std/io.ouro`, which accepts up to
256 MiB in 65,536 reads of up to 4,096 bytes. If all reads return data,
`read_all` reads one more byte to check for EOF. Remaining input produces
a diagnostic on stderr and exit status 73. The file helpers use checked reads.

Use `read_all_bounded max_reads` to choose a read budget and retain the bytes
for either outcome. Its result has type `IO StdinReadResult`. An empty read
produces `StdinReadEnd bytes`. Exhausting the budget produces
`StdinReadLimit bytes` and leaves the next byte for a later read. For example,
given `abc` followed by EOF, `read_all_bounded 1` returns
`StdinReadLimit "abc"`. A second call returns `StdinReadEnd ""`.

This expression drops blank lines and lines whose trimmed text starts
with `#`. It then sums the natural numbers in `input : String`.

```ouro
let rows : List String := line_data_lines "#" (lines_from_text input) in
let values : List Nat := line_nat_values rows in
report_render (report_add_nat "sum" (nat_sum values) report_empty)
```

`line_nat_values` splits each remaining line on whitespace and skips fields
that fail to parse. For example, `"2 bad 3"` contributes `5`. For strict
input, use `list_traverse_maybe String Nat str_parse_nat` on the fields
from `line_fields_ws`. To preserve original line numbers for diagnostics,
apply `line_number` before filtering. It counts from one.

Other helpers include `line_nonblank_only`, `line_without_comments`,
`line_field_csv_or`, `line_chunks`, `line_tail`, `line_transform_text`,
and `line_transform_report`.

## Strings and text

The experimental Windows native console adapters preserve exact input and
output bytes. [Effects and IO](effects_design.md#runtime-surface) documents
line limits, EOF, failures, deferred actions, flush, exit, strict Unicode
arguments, and environment lookup behavior.

`std/string_prims.ouro` declares `String` and its pure operations as checked
intrinsics. `std/runtime.ouro` imports those declarations and the checked
Ouro GC runtime required by native `IO Unit` entries. Programs with a
standalone prelude must use the registered `ouro.string` identity. Import
`std/string.ouro` for standard text operations. String lengths and offsets
count bytes. See the [syntax contract for literals](syntax.md#numbers-and-strings).
`str_index_from` returns `Nothing` when its starting offset exceeds the byte
length; an empty pattern can match exactly at the end of the string.

The experimental Windows native backend implements these pure String
intrinsics with byte-preserving managed storage, including embedded NUL.
Byte access outside the string returns zero; slicing clamps the requested
range. Search and ordering compare unsigned bytes. Splitting uses a byte-valued
separator; a Nat above 255 matches no byte. Tokens split on space, tab, CR, and
LF. Byte-list construction takes each Nat modulo 256. Decimal rendering
preserves the complete Nat value, including values beyond machine-word range.

Use `std/text.ouro` for whitespace tokenization (`str_tokens`), trimmed lines
(`str_lines_trimmed`), nonblank lines (`str_nonblank_lines`), splitting at the
last separator (`str_split_last`), prefix or suffix removal, and delimited
extraction (`str_between`). `str_parse_nat` trims its input before parsing.
`str_parse_bool` trims and lowercases the input and accepts `true`/`false`,
`yes`/`no`, `on`/`off`, and `1`/`0`. Both parsers return `Nothing` on failure.

`std/bytes.ouro` provides hex and Base64 helpers. `hex_decode_str` accepts an
even number of hexadecimal digits, in either case, and preserves decoded zero
bytes. Empty input returns `Just ""`. Invalid characters, including whitespace,
and odd-length input return `Nothing`; they are not removed before decoding.

## Checked bytes

Portable code can import `std/byte_validation.ouro` and call
`byte_validate_16k values` on a `List Nat`. It returns the exact length
on success, including `Right 0` for an empty list. A value above 255
returns `ByteValidationInvalidOctet offset`. A list with 16,384 valid
octets followed by another element returns `ByteValidationInputLimit 16384`,
regardless of that next element's value. Offsets start at zero.

`byte_position_of_powers powers start` adds `2^power` to `start` for each
exponent in `powers`. For example, `byte_position_of_powers [2, 0] 3`
returns `8`.

`std/byte_view.ouro` provides immutable views over a validated list.
`byte_view_from_list` checks the input once, up to 16,384 octets, and returns
a `CheckedByteView`. Given `[10, 20, 30]`, a slice at offset 1 with count 2
reads as `20` at relative index 0 and `30` at index 1. Slices share the
original list. Creating one checks its bounds without visiting the source
octets. Reading an element walks the list to its absolute position.

Use `byte_view_slice_exact view offset count` when the caller needs
`ByteView count` in a signature. `byte_view_as_checked count exact` recovers
the dynamic view. A zero-length slice at the end is valid. Reading at the end
returns `ByteViewIndexOutOfBounds index extent`. An invalid slice returns
`ByteViewSliceOutOfBounds offset count extent`, relative to its parent.

For hexadecimal text supplied as ASCII bytes, import `std/hex.ouro`.
`hex_decode_ascii_4k` accepts up to 4,096 encoded digits and returns
the decoded length and bytes. For example, `[48, 48, 97, 70]` (`00aF`)
decodes to two bytes, `[0, 175]`. `HexInvalidDigit` identifies the first
non-hexadecimal byte and `HexOddLength` identifies the last unpaired
digit. An extra element after 4,096 valid digits yields `HexInputLimit 4096`.
All three errors use zero-based offsets into the encoded input. To decode
more data in successive calls, split the input at even offsets and add the
start offset of each chunk to any reported error.

`std/bytes.ouro` provides `CheckedBytes`, an immutable list with a validated
byte range and exact length. Use `bytes_from_list_checked limit values` for
a list of `Nat` values. It rejects the first element outside `0..255` or
the first element beyond `limit`. `bytes_length` reports the number of bytes,
and `bytes_to_list` returns their values.

`Bytes size` carries the same checked bytes with an exact length in its type.
Use `bytes_with_length size checked` to compare the requested length with the
stored length. A mismatch returns `BytesLengthMismatch expected actual`.
`bytes_from_list_exact size values` uses `size` as the validation budget.
It reports an invalid byte or an input-limit error through `BytesLengthInputError`.
A valid short list returns `BytesLengthMismatch`. Use `bytes_to_checked size value`
to pass an indexed value to a codec. Both types store their bytes in an immutable list.

`hex_decode_checked limit text` accepts complete pairs of ASCII hexadecimal
digits in either case. The limit counts bytes in the encoded input.
`BytesError` carries a zero-based offset. `BytesOddHexLength` points to
the unmatched digit. `hex_encode_checked` produces lowercase hexadecimal.

Use `bytes_read_u8` and `bytes_write_u8` for a single byte at an offset.
The 16-, 32- and 64-bit functions take the byte order in their name, for
example `bytes_read_u16_be` and `bytes_write_u16_le`. All readers and writers
require the entire range to fit, including at unaligned offsets. Readers
return exact `Nat` values. Writers check the range before the value, reject
values outside the selected width, and return a new sequence. A
zero-length `bytes_slice_checked` at the end succeeds.

For sequential reads, import `std/byte_cursor.ouro` and start with
`byte_cursor_from_checked bytes`. A successful read returns the exact
unsigned value and a new cursor sharing the unread suffix. The previous
cursor remains valid. The 16-, 32- and 64-bit readers take `ByteBigEndian`
or `ByteLittleEndian`. A short read or advance returns
`ByteCursorTruncated offset requested remaining`.

`byte_cursor_read_uleb128_u32` and `byte_cursor_read_uleb128_u64` read
canonical unsigned LEB128 and return an exact `Nat` with the next cursor.
A missing byte, a redundant final zero group, and excess bits in the final
group each have a distinct error and an absolute byte offset. A continuation
in byte five for U32 or byte ten for U64 is too long. Excess payload bits
take precedence when both rules fail. When the value is a length prefix,
pass it to `byte_cursor_advance` on the returned cursor to check that the
payload fits.

For portable code, import `std/leb128.ouro` directly. Call
`uleb128_read_u32 offset input` or `uleb128_read_u64 offset input` with a
`List Nat`. The offset is the absolute position of its first element, used
in errors. Each function reads at most five or ten elements respectively.
A successful `Uleb128Token consumed digits suffix` gives the number of
bytes read, the base-128 digits from least to most significant, and the
untouched tail. For example, input `[172, 2, 99]` consumes two bytes,
returns digits `[44, 2]` for the value 300, and leaves `[99]`.
An element above 255 within the token returns `ByteLeb128InvalidOctet`.

```ouro
import "../std/bytes.ouro";

def read_network_word (text : String) : Either BytesError Nat :=
    match hex_decode_checked 8 text with
    | Left error => Left BytesError Nat error
    | Right bytes => bytes_read_u32_be bytes 0
    end;
```

The limit of eight counts hexadecimal digits. Reading the word requires
four decoded bytes. These calls illustrate the two checks.

| Input to `read_network_word` | Result |
| --- | --- |
| `"01020304"` | `Right 16909060` |
| `"0102"` | `Left (BytesOutOfBounds 0)` |
| `"010Z"` | `Left (BytesInvalidHexDigit 3)` |
| `"0102030405"` | `Left (BytesInputLimit 8)` |

## One-shot SHA-256 and HMAC

`std/crypto.ouro` writes the SHA-256 message bit length as eight big-endian
bytes. `sha256` and `hmac_sha256` return lowercase hex for whole `String`
inputs. `sha256_bytes` and `hmac_sha256_bytes` return 32 bytes and require each
hashed input to be shorter than `2^64` bits. For HMAC, this includes the key
and the message with its 64-byte inner key block.

Use `sha256_bytes_checked` and `hmac_sha256_bytes_checked` to enforce the
length requirement. They return `Left (Sha256BitLengthExceeded bits)` with
the attempted hash input length before building the padded message.
`be64_len_checked` checks the same limit for a bit count directly.
The length checks assume octets. If the values come from an arbitrary
`List Nat`, validate them with [`bytes_from_list_checked`](#checked-bytes)
before hashing.

## Incremental SHA-256

`std/crypto.ouro` provides a pure incremental digest over binary `String`
chunks, preserving every byte including NUL. Start with `sha256_stream_init`,
pass each chunk to `sha256_stream_update`, then call `sha256_stream_final` for
lowercase hexadecimal output:

```ouro
import "../std/crypto.ouro";

def chunked_digest : Either Sha256StreamError String :=
    let? (Left, Right) : Either Sha256StreamError String do
      let first : Sha256Stream := (sha256_stream_update sha256_stream_init "ab")?;
      let complete : Sha256Stream := (sha256_stream_update first "c")?;
      let digest : String := (sha256_stream_final complete)?;
      digest
    end;
```

`Sha256StreamOf` stores the exact total byte count, eight Word32 hash lanes
and a packed tail of at most 63 bytes. Because its constructor is public,
update and finalization recheck the count, word ranges and tail shape;
these checks do not establish the history of a caller-constructed state.
Finalization leaves the immutable state reusable.

The total must stay below `sha256_stream_byte_limit` (512 MiB). Reaching the
limit returns `Sha256StreamByteLimitExceeded` with the attempted total. Invalid
state shape returns `Sha256StreamInvalidState`; use
`sha256_stream_error_code` or `sha256_stream_error_message` to report it.

Update reads complete 64-byte blocks directly from the input strings and packs
16 big-endian words per block. Finalization builds a bounded byte list for padding.
This API does not read files or bound the caller's chunk allocation, cumulative
allocations or runtime heap.

## Lists and data

[`std/collections.ouro`](api/std_collections.md) extends the small prelude.

| Task | Helpers |
| --- | --- |
| Look up or index items | `nth_maybe`, `map_indexed`, `indexed`, `find_index` |
| Split a list or take a suffix | `split_at`, `chunks_of`, `list_take_last`, `list_drop_last` |
| Compare neighbors | `adjacent_pairs`, `dedup_adjacent` |
| Process optional values and results | `filter_map`, `partition_map`, `list_collect_results` |

`split_at A n xs` returns the first `n` items and the remaining list. For a
count beyond the end, the prefix is the whole list and the suffix is empty.
Its projections reduce to `take A n xs` and `drop A n xs` even when `n` and
`xs` are variables. This lets proofs use reflexivity for either projection.

`list_windows A width xs` returns overlapping, complete windows. Width zero,
an empty input, and a width larger than the input return `[]`; for example,
width two on `[1, 2, 3]` returns `[[1, 2], [2, 3]]`. `adjacent_pairs` returns
the successive pairs `(1, 2)` and `(2, 3)` for that input.

`list_scan A S step initial xs` includes the initial state and every successive
state, so an empty input returns `[initial]`. `list_map_accum A S B step initial xs`
calls `step : S -> A -> Pair S B` once per element in source order and returns
the final state with the output values in that order. On an empty input it
returns `(initial, [])`.

`list_group_by A K eq key xs` puts all equal keys in one group, including
nonadjacent occurrences. Groups follow the first appearance of each key, and
members retain input order. `eq` must be an equivalence relation. This list
implementation searches existing groups for each element, so worst-case work
is quadratic in the input length.

## Lazy iterators

`std/iter.ouro` provides a pure pull iterator with explicit state, item, and
error types. `iter_from_list` wraps an existing list without building another
list. `iter_map`, `iter_filter`, and `iter_take` defer work until a pull;
filtering a rejected item returns a skip step, so one pull never searches an
unbounded prefix. `iter_take` counts emitted items, not skipped source steps.

For the examples below, import `std/iter.ouro` for the iterator operations
and `std/string_prims.ouro` for the error type `String`.

```ouro
let source : Iterator (List Nat) String Nat :=
  iter_from_list String Nat ([1, 2, 3] : List Nat) in
let selected : Iterator (List Nat) String Nat :=
  iter_filter (List Nat) String Nat
  (fun (value : Nat) => eq_nat value 2) source in
collect_list (List Nat) String Nat 4 selected
```

This returns `Right [2]`. The four pulls skip `1`, yield `2`, skip `3`, and
observe the end. With a budget of three, the last observation would fail
with `Left IterPullLimit` even though the filter has already emitted `2`.

`collect_list` returns `Either (IterCollectError E) (List A)`. Each yield,
skip, failure, or end observation costs one pull. A list of `n` items needs
`n + 1` pulls. A source failure returns `IterSourceFailure` and exhaustion
returns `IterPullLimit`. Neither error carries a partial list. Even an empty
source needs one pull. Taking zero items avoids pulling the upstream source,
but observing the end of the resulting iterator still costs one pull.
A custom iterator can run indefinitely. Its pull budget bounds the number
of calls to the step function. Each call can do additional work.

`iter_fold State Error Item Acc step initial max_pulls source` consumes the
same bounded pull sequence without building a list. A skip keeps the
accumulator; a yield applies the pure `step` in source order. The accumulator
is returned only after an end step, while source failure and budget exhaustion
return `IterSourceFailure` and `IterPullLimit` rather than a partial success.
For example, folding `add` over `[1, 2, 3]` with four pulls returns `Right 6`:

```ouro
iter_fold (List Nat) String Nat Nat add Z 4
  (iter_from_list String Nat ([1, 2, 3] : List Nat))
```

Adapters do not build intermediate lists. Materialization builds a reversed
list and allocates another list when reversing it at completion; iterator
wrappers and step results also allocate. Pull traversal is bounded by
`max_pulls`, with callback and source-step costs in addition. No
constant-allocation or automatically fused pipeline is promised.

## Finite Nat ranges

`std/range.ouro` builds finite `Nat` range values for the pull iterator API.
The literal `0..10` constructs `MkNatRange 0 10 1 RangeExclusive`.
`0..=10` uses `RangeInclusive`. Both require literal endpoints. Creating
a range allocates no list of elements. Pass it to `iter_from_nat_range`
and supply an explicit pull budget to `collect_list` or `iter_fold`.

The compiler checks the registered `Nat`, bound, and range representations
before constructing the value. An alias to the registered `NatRange` keeps
that identity. An unrelated type with the same shape does not.

For computed endpoints, choose how to treat the final value.

| Constructor | When the iteration reaches `stop` |
| --- | --- |
| `nat_range_exclusive start stop` | Omit `stop`. Equal endpoints give an empty range. |
| `nat_range_inclusive start stop` | Include `stop` if a step lands on it. Equal endpoints give one item. |

Both start with step one. The range ascends when `start < stop` and descends
when `start > stop`. To change the magnitude, use `nat_range_by step range`.
It returns `Either NatRangeError NatRange`. A zero step gives `RangeZeroStep`.

`iter_from_nat_range` rechecks a public `MkNatRange` value and starts its
cursor at `start`. A directly constructed cursor can resume at any position
within the interval. Pulling it checks both bounds without requiring step
alignment. A forged zero-step cursor yields `IterFail RangeZeroStep`.

This example collects the descending range from five through zero.

```ouro
import "../std/practical.ouro";

def descending_range_example : Bool :=
  match iter_from_nat_range (nat_range_inclusive 5 0) with
  | Left _ => False
  | Right source =>
      match collect_list NatRangeCursor NatRangeError Nat 7 source with
      | Left _ => False
      | Right values =>
          list_eq Nat eq_nat values ([5, 4, 3, 2, 1, 0] : List Nat)
      end
  end;
```

`nat_range_by 3 (nat_range_inclusive 10 0)` yields `10, 7, 4, 1`; it does not
fabricate zero when the step passes the endpoint. An exclusive range `0` to
`10` by `3` yields `0, 3, 6, 9`. The source itself does not materialize a
list. `collect_list` returns a typed pull-limit error when its budget is
exhausted: an empty range needs one pull to observe `IterDone`, and `n`
yields need `n + 1` pulls. Each pull does constant work apart from Nat
arithmetic on the values; collecting allocates the final list as described
above. This lazy, directional API is separate from the eager
`nat_range_count` and `nat_range_closed` helpers in `std/num.ouro`.

## Numbers

[`std/num.ouro`](api/std_num.md) provides the following `Nat` operations.

| Task | Helpers and boundary cases |
| --- | --- |
| Compare or constrain values | `nat_eq`, `nat_lt`, `nat_le`, `nat_compare`, `nat_min`, `nat_max`, `nat_clamp` |
| Divide or take a remainder | `nat_div_checked` and `nat_mod_checked` return `Left` for a zero divisor. |
| Build an ascending list | `nat_range_count start count` takes a count. `nat_range_closed lo hi` includes both endpoints and returns `[]` when `hi < lo`. |
| Summarize a list | `nat_sum`, `nat_product`, `nat_min_list`, `nat_max_list`, `nat_count`, and `nat_mean_floor`. The floor mean of an empty list is zero. |

`nat_min_list` and `nat_max_list` use `fallback` only for an empty list. On a
nonempty list, the result is an element of that list, regardless of `fallback`.
The lower-level `minimum_nat` and `maximum_nat` helpers retain their seeded-fold
behavior.

`runtime/word_u64_ops.ouro` provides checked and wrapping arithmetic on
machine-word values. Checked arithmetic returns `Maybe MachineU64`.
See the [browser library example](tooling.md#browser-library-build) for a
checked multiplication exported to JavaScript.

`std/format.ouro` renders bases 2 through 36 with `show_nat_base`, using lowercase
letters for digits above 9. Other bases use decimal rendering. `show_hex`,
`show_oct`, and `show_bin` add their respective prefixes. `fib_nat` in
`std/natx.ouro` uses one addition per index step and retains the full `Nat` range.

### Bounded counts

`BoundedNat Domain limit` stores an immutable count from zero through `limit`.
Use a distinct type for each domain. `bounded_nat_from_nat` checks the bound
before constructing the count. `bounded_nat_add` requires the same domain and
limit on both operands and checks the sum against that limit. Both operations
return `Left` with `BoundedNatLimitExceeded limit value` if the value exceeds
the limit.
`bounded_nat_to_nat` reads the count as a plain `Nat`.

```ouro
import "../std/natx.ouro";

inductive ByteUnit : Type := | ByteUnitTag : ByteUnit;
inductive PixelUnit : Type := | PixelUnitTag : PixelUnit;

def bytes_at_limit : Either BoundedNatError (BoundedNat ByteUnit 64) :=
    bounded_nat_from_nat ByteUnit 64 64;

def add_buffer_counts (header : BoundedNat ByteUnit 64) (body : BoundedNat ByteUnit 64)
    : Either BoundedNatError (BoundedNat ByteUnit 64) :=
    bounded_nat_add ByteUnit 64 header body;
```

A `BoundedNat PixelUnit 64` cannot be passed to `add_buffer_counts`.

## Filesystem, workspace, and config

Use `std/fsx.ouro` for checked text/config reads and writes, filtered listings,
and remove-if-exists. Use `std/fs.ouro` when the lower-level checked operation
is needed. The [runtime contract](effects_design.md#runtime-surface) owns native
path, reparse-point, byte, failure, and host differences.

`fs_read_checked path` returns `IO (Either FsError String)`. It runs path
and type checks first. Subsequent OS open, length, and read errors yield
`FsOperationFailed` with the path and numeric OS status. A successful read
contains every byte of the captured length. Malformed path text, allocation
or compiler guard failures, and failed raw cleanup remain terminal. See the
[runtime contract](effects_design.md#runtime-surface) for status namespaces.

The experimental `std/fs_bounded.ouro` API
`fs_read_bounded_checked byte_cap path` returns
`IO (Either FsBoundedReadError String)` on the Windows x86-64 native runtime.
It sizes the opened handle and rejects an excessive length before allocating
payload storage. Empty files are accepted with cap zero; all returned bytes,
including NUL, are preserved. The cap is a `Nat` and is not narrowed to a word.
It is a content-byte bound, not a process-memory budget: fixed path/scratch
storage, page rounding and the managed byte list/String also consume memory.

This adapter rejects the final reparse point and directories, uses read-only
sharing, and checks the same handle for early EOF, later growth and a changed
final length. Such changes fail without returning a prefix; a one-byte EOF
probe uses fixed scratch. This is not an atomic snapshot and cannot detect
every rewrite that leaves the size unchanged. Ancestor traversal is not a
confinement guarantee.

OS errors retain their numeric Win32 status; invalid
paths and excessive sizes have typed errors. Raw buffer exhaustion,
adapter-detected storage/progress guards and failed cleanup terminate with status 73 after
attempting all remaining owned cleanup. Shared managed-heap exhaustion remains
process-terminal and is not intercepted by this scope. There is no C-host or
other-platform fallback for this API.

```ouro
import "../std/fs_bounded.ouro";

def read_manifest : IO (Either FsBoundedReadError String) :=
    fs_read_bounded_checked 1048576 "manifest.json";
```

`fs_rename_checked source target` returns `IO (Either FsError Unit)` for
same-volume replacement. It requires an existing source and target parent
and rejects a directory target. `std/fs_replace.ouro` provides
`fs_replace_file source stage backup`, an `IO FsReplaceResult` action.
The result is `FsReplaced` or `FsReplaceFailed os_status`. Retain the backup
until the result and installed bytes are verified. See the
[replacement contract](effects_design.md#runtime-surface) for metadata,
refusal, and recovery conditions.

`fs_kind_checked path` returns `IO (Either FsError FsPathKind)` and classifies
the final path entry without following links. Empty paths yield `FsEmptyPath`.
Regular files, directories, and unsafe entries have distinct constructors.
`FsPathUnavailable` means the OS query could not classify the path. Such
a path can still exist.

```ouro
import "../std/fs.ouro";

def inspect_input : IO (Either FsError FsPathKind) :=
    fs_kind_checked "input.txt";
```

For a checked inventory, use `fs_walk_checked` from `std/fs_walk.ouro`.
It sorts each directory's children, checks resolved paths against the root,
and counts every visited entry, including the root, against a budget of
16,384. Only `FsWalkComplete` carries a list of files. `FsWalkTruncated`,
`FsWalkUnreadable`, and `FsWalkUnsafe` identify the path that stopped the walk.
The simpler `fs_walk` omits the resolved-path checks and returns an empty list
on failure. That result cannot establish that a directory is empty.

The helpers `fsx_list_files_filtered` and `fsx_copy_tree_checked` in
[`std/workspace.ouro`](api/std_workspace.md)
return `FsOperationFailed` when the checked walk is incomplete or unsafe.
Copying starts only after a complete inventory. `fsx_remove_tree_checked`
rejects empty paths with `FsEmptyPath`. Links and reparse points are rejected
before enumerating their children. A later error can leave earlier entries
removed. These helpers do not provide an atomic filesystem snapshot.

```ouro
import "../std/fsx.ouro";

def read_tool_config : IO (Either FsError Config) :=
    fsx_read_config "tool.conf";
```

`std/config.ouro` parses line-based `key=value` entries. It strips text
from the first `#` in each line, skips blank lines and lines without `=`,
and trims keys and values. Later duplicate keys win. `config_get_nat`
and `config_get_bool` distinguish `ConfigMissing` from `ConfigBadNat` and
`ConfigBadBool`. The `_or` variants return the supplied default in both cases.
Use the typed getters if a malformed setting must stop the program.

Use `std/configx.ouro` to collect field errors from `cfg : Config` in one pass.

```ouro
configx_validate_schema cfg
  [ configx_field "input" ConfigAsString
  , configx_field "limit" ConfigAsNat
  , configx_field "enabled" ConfigAsBool
  ]
```

`std/workspace.ouro` pairs a root path with helpers for joining paths and
performing checked file operations. `workspace_file` joins the root and the
supplied path with `path_join`. A joined path can still resolve outside the
root, so callers that need confinement must validate paths separately.

`workspace_make` returns an `IO (Either FsError Workspace)` action that
ensures the root directory exists when it runs. The
[workspace tool example](../samples/examples/workflow_workspace_tool.ouro)
runs that action with `let!`, checks the result, and writes and copies files
using fixed relative paths.

Temp and backup helpers supply paths for callers to manage. Their names can
be predictable, and publication guarantees depend on the operation used.

## JSON, CSV, and tables

`json_string_parse` in `std/json.ouro` decodes a JSON string at a byte offset,
including Unicode escapes. The older runtime entry `prim_json_string_parse`
accepts single-byte escapes such as `\n` and reports the offset of the `u` in
an unsupported `\u` escape.

`std/csv.ouro` accepts LF and CRLF record boundaries. It preserves lone
carriage returns in cells, skips blank lines, and handles commas and
doubled quotes in quoted fields. A quoted field
cannot span input lines. For a record with one field, `csv_print` quotes an
empty or whitespace-only value so `csv_parse` keeps the record.
`std/table.ouro` adds header-aware operations for selecting columns by name.
The examples use `text : String` for CSV or JSON input.

```ouro
let rows : List (List String) := table_from_csv text in
table_col_named rows "status"
```

`table_col_named` omits the header and skips rows missing that cell.
If the header lacks the column, the result is also an empty list. Use
`table_require_col` to distinguish a missing column from one with no data.

`std/tablex.ouro` validates required columns and projects them in the requested
order.

```ouro
tablex_csv_project_required text ["name", "status"]
```

A header-only table is accepted when it contains every required column.
An empty table provides no header. Validation checks column names only.
For a short data row, `table_cell` returns `Nothing` for a missing cell
and projection fills it with an empty string.

`std/jsonx.ouro` adds typed accessors for small JSON documents. Given
`doc : Json`, this expression returns `Just` with the field value when
`name` is a string. A missing field or a different type gives `Nothing`.

```ouro
jsonx_get_string doc "name"
```

`parse_json text` returns `Nothing` on a parse error and `Just JNull` for
the valid input `"null"`. `jsonx_parse_or_null` maps both cases to `JNull`.
The base JSON parser caps recursive structure at 128 levels. JSON string
decoding uses an Ouro byte scanner and a balanced byte builder. Work is linear
and call depth is logarithmic in the string length, including on the C host.

`json_print` escapes every control byte from 0 through 31 in string values and
object keys. It uses the short JSON escapes where available and `\u00xx` for
the remaining control bytes. `parse_json` and `json_print` preserve the
spelling of numbers with an exponent, such as `-0.5E-02`.

Use `parse_json_checked` and `json_print_checked` at a wire boundary.
`MkJsonCodecLimits` takes limits for wire bytes, depth, total values, decoded
bytes per string or key, bytes per number lexeme, fields per object, and work
in that order. Root depth is one, with a ceiling of 128. Object keys count
toward the field limit. Work counts one unit per wire byte and one plus the
shorter key length for each key comparison.

```ouro
let limits : JsonCodecLimits := MkJsonCodecLimits 4096 16 256 512 64 32 8192 in
parse_json_checked limits text
```

Both functions require valid UTF-8 and unique object keys. Errors carry
zero-based byte offsets. On success, `parse_json_checked` returns a `Json`
value and `json_print_checked` returns the complete UTF-8 bytes as `List Nat`.
`json_print_fuel` and `json_print` can substitute `null` at their depth limit.
`json_number_valid` checks the full number grammar and `json_number_to_nat`
converts unsigned integer lexemes with an inclusive bound.
`json_lookup` returns the first matching field, including `Just JNull` for a
present null.

## JSON-RPC

Use `rpc_parse_checked limits text` from `std/jsonrpc.ouro` to decode a
JSON-RPC 2.0 body with explicit JSON limits. `RpcJsonError` reports a codec
failure and `RpcEnvelopeError` reports a protocol failure. For a value already
decoded by a JSON parser, `rpc_decode_envelope` checks the JSON-RPC structure.
`rpc_frame` and `rpc_take` handle LSP `Content-Length` framing separately.
The length counts body bytes. A successful `rpc_take` returns the body
and the remaining input. Pass only the body to `rpc_parse_checked`.

A request with no `id` is an `RpcNotification`. A request with `id: null` is
an `RpcRequest` with `RpcNullId`. Numeric IDs retain their JSON spelling.
Omitted parameters become `RpcNoParams`, and present parameters must be an
array or object. A response must include its ID and exactly one of `result`
and `error`. Error codes use signed decimal integer syntax. An error's `data`
can be omitted or explicitly `null`. A batch must contain at least one item
and contain either calls or responses. A batch error identifies the first
invalid item by its zero-based index.

For a client that issues unique string IDs, `rpc_correlate_responses pending
envelope` consumes matching responses in any order and returns the remaining
pending IDs. Apply the result only on success. Unknown or repeated IDs fail
correlation. Numeric and null IDs decode as valid protocol values and fail the
string-ID correlation policy. The client must keep its pending set current
and reserve retired IDs against reuse across timeouts and reconnects.

## Current executable path

Import `std/executable.ouro` and run `executable_path_checked` to obtain
`IO (Either ExecutablePathError String)` on the experimental Windows native
backend. The result is the fully qualified loaded image path in UTF-8,
queried from Windows when the action runs. Its spelling can retain short
names or an extended-length prefix; it is not a canonical file identity.

The query uses a 32768-unit UTF-16 buffer and rejects truncation. Empty,
malformed or embedded-NUL paths and invalid conversion counts are errors.
`executable_path_error_code` returns a stable category and
`executable_path_error_message` renders a diagnostic. Errors do not expose
a numeric Windows last-error value. A buffer-release failure remains an
error and retains any earlier query or conversion failure. Process-terminal
allocation exhaustion follows the runtime's existing behavior.

The API observes a loaded path; consumers must separately establish file
identity or verify executable bytes when those properties matter. See
[the platform assumptions](tcb.md#current-host-assumptions).

## Process runners and command workflows

Use `std/processx.ouro` for program-plus-argv command specs. On the POSIX
C host, this example requires an external `echo` executable on `PATH`.

```ouro
let cmd : CommandSpec := command_spec "echo" ["ouro"] in
process_stdout_checked cmd
```

Pass the spec directly to a runner. Reserve `command_render` and
`process_plan_render` for display. Choose the runner according to the
streams and exit status the caller needs.

| API | Result for a completed child |
| --- | --- |
| `process_run_spec` | `ProcResult` with the exit code and both captured streams |
| `process_run_spec_checked` | `Right` with the result on exit 0, otherwise `Left (ProcessFailed program status stderr)` |
| `process_run_expected_codes` | `Right` with both captured streams for a listed exit code. An empty list rejects every exit code. |
| `process_stdout_checked` | Only stdout on success, the same `ProcessFailed` on a nonzero exit |
| `process_run_spec_inherited` | `Right` with the exit code, including nonzero codes. The child inherits the parent's streams. |
| `process_run_spec_captured_bounded` | `Right` with a `ProcessCaptureResult`, including for nonzero exits |

Ordinary capture has no timeout argument and does not inherit stdin.
`process_run_inherited` and `process_run_spec_inherited` return
`IO (Either ProcessRunError Nat)`. Their `_checked` variants turn a nonzero
exit into `ProcessExited`. Inherited execution requires native Windows.
The C host reports `ProcessUnavailable` with OS status 120.

Bounded capture accepts timeout, memory, CPU, and stream limits. Its
`_with_input` forms supply exact binary stdin. Timeout, stream overflow,
observed memory violation, OS refusal, and incomplete cleanup are typed
errors. Native Windows and the Windows C adapter support bounded capture.
The POSIX C host returns OS status 120 without launching the child. See
[child processes](effects_design.md#child-processes) and
[bounded capture](effects_design.md#bounded-capture) for platform limits.

`process_run_captured_bounded_at limits directory program arguments` and
`process_run_captured_bounded_at_with_input limits directory program arguments input`
set an explicit child cwd. The `process_run_spec_captured_bounded_at` and
`process_run_spec_captured_bounded_at_with_input` wrappers take the same limits
and directory followed by a `CommandSpec`. They return
`IO (Either ProcessDirectoryError ProcessCaptureResult)`.

`ProcessInvalidDirectory` identifies an invalid path, and
`ProcessDirectoryCapture` retains a capture failure.
`process_directory_error_code` and `process_directory_error_message`
render either case.

Directory validation requires a drive-rooted path or a
double-backslash Windows prefix (including UNC), with strict UTF-8 and no NUL.
Relative and drive-relative paths are refused before checking the limits
or launching a process. The path and arguments stay literal, and the
parent's working directory stays unchanged.

`std/workflow.ouro` composes parsed arguments, config, validation, execution,
and report/error rendering with conventional exit codes. It does not implement
a scheduler or streaming pipeline.

## HTTP messages and requests

`std/http.ouro` provides HTTP message parsing and `http_post url headers body`.
The [runtime contract](effects_design.md#networking) defines Windows transport,
response/error fields, and C-host behavior.

On the C path, [validate-http](../samples/examples/validate_http.ouro) serves
`POST /validate` on `127.0.0.1`. It validates the JSON field `port` as an integer
from 1 to 65535. Build and run it from the repository root with a current C
compiler. If the compiler predates the loopback intrinsic, rebuild it first
with `sh scripts/bootstrap.sh`.

```sh
sh scripts/build_tool.sh samples/examples/validate_http.ouro _build/validate-http
_build/validate-http 8080 1
```

Within five seconds, send a request from another terminal:

```sh
curl -sS --json '{"port":8080}' http://127.0.0.1:8080/validate
```

The response is `200` with `{"ok":true}`. Malformed JSON returns `400`, an
invalid `port` returns `422`, and a body over 4096 bytes returns `413`. The
service exits after accepting one connection in this example. Pass `0` for
the port to let the OS choose it; the bound address is printed to stdout.
See the [loopback contract](effects_design.md#inbound-loopback-service) for
limits. To run the local network check, use
`python scripts/http_loopback_suite.py _build/validate-http`.

## Validation and reports

Use `std/validation.ouro` to collect user-facing errors. Each check passed to
`validation_collect_unit` must produce `Validation String Unit` when the
error type is `String`. Map the successful value from
`validation_require_nonempty` to `Unit`, as in this definition from the
[validation report example](../samples/examples/workflow_validation_report.ouro).

```ouro
import "../std/validation.ouro";

def workflow_validation_errors : Validation String Unit :=
    validation_collect_unit String
      ([ validation_require String "missing --input" False
      , validation_map String String Unit (fun (_ : String) => MkUnit)
      (validation_require_nonempty "empty --name" "")
      , validation_require String "ok" True
      ] : List (Validation String Unit));
```

Use `std/report.ouro` for deterministic key/value summaries. This expression
uses `row_count : Nat` from the caller.

```ouro
report_render
  (report_add_nat "rows" row_count
    (report_add "status" "ok" report_empty))
```

`time_now_nat` parses the timestamp and returns `IO (Maybe Nat)`.
`time_elapsed A act` returns the duration with the action's result. It
substitutes zero for either timestamp that fails to parse. On the
experimental Windows native path, `now` is a deferred action returning
decimal Unix-epoch milliseconds, rounded down. It reads the clock again when
a stored action is reused; wall-clock changes can affect elapsed measurements.

`std/async.ouro` provides sequential Windows native delays. `sleep_s n`
blocks for `n` one-second `Sleep` intervals; `sleep_s 0` makes no OS wait call.
`delay_then A n act` runs `act` afterward and preserves its result. Constructing
or reusing an action does not consume its delay: each execution waits again.
The input stays a full `Nat`, including values beyond 32 or 64 bits; only the
fixed 1000-millisecond interval is converted to a Windows word. Timer precision
and scheduling can affect observed duration. A runtime constant-conversion
failure emits a diagnostic and exits with status 73 before a successor runs.
This helper is blocking and sequential, with no cancellation API or scheduler.
It requires the Windows native backend and launches no external `sleep` command.

## Acceptance programs

The [practical programs](practical_programs.md) and
[sample data CLI](practical_programs.md#build-and-use-the-sample-data-cli) show these modules in
small executable tools.

## Running checks

After [building the toolchain](getting_started.md#build-the-bootstrap-toolchain),
run the two assertion programs from the repository root in a POSIX-compatible
shell. Use explicit filenames because these files end in `_tests.ouro`
and [test discovery](tooling.md#user-tests) looks for `_test.ouro`.

```sh
sh scripts/ouro1.sh test tests/practical_stdlib_tests.ouro
sh scripts/ouro1.sh test tests/workflow_stdlib_tests.ouro
```

The [sample suite](ci.md#validation-matrix) also checks registered examples.
[Anvil](ouro_smith.md) covers generated workflow and runtime compositions.

## Selective import migrations

The public API baseline at `d394c757` still listed the 26 entries below under
paths that no longer exported them. A selective import needs the direct
owner of a declaration. The generated `Point_x` and `Point_y` projections in
`std/record_demo.ouro` remain available.

| Former module | Former names | Current API for callers |
| --- | --- | --- |
| `std/csv.ouro` | `ch_comma` | Import `ch_comma` from `std/char.ouro`. |
| `std/json.ouro` | `ch_at` | `json_ch_at` takes a `String` and a byte offset. The `ch_at` in `std/char.ouro` is the character constant for `@`. |
| `std/fs.ouro` | `fs_walk_map`, `fs_walk_message`, `fs_walk_checked`, `fs_walk_ouro_checked` | Import the same names from `std/fs_walk.ouro`. |
| `std/listx.ouro` | `break_list`, `sort_nat` | Use `span A (fun (x : A) => notb (p x))` and `sort_insert Nat leb_nat` respectively. |
| `std/listx.ouro` | `partition`, `unzip`, `inits`, `tails`, `is_suffix`, `update_nth` | These names have no direct replacement under the old signatures. |
| `std/string.ouro` | `is_ws_or` | Import `is_ws` from `std/char.ouro`. |
| `std/http.ouro` | `curl_h`, `curl_args`, `http_paths`, `http_from_curl`, `http_post_run` | Call `http_post url headers body` to send a request using the current transport. |
| `std/collections.ouro` | `map_indexed_go`, `chunks_of_go`, `adjacent_pairs_go`, `dedup_adjacent_go` | Call `map_indexed`, `chunks_of`, `adjacent_pairs`, or `dedup_adjacent` on the complete list. |
| `std/num.ouro` | `nat_range_count_go` | Use `nat_range_count start count`. |
| `std/text.ouro` | `text_split_ws_codes` | The byte-list helper has no direct replacement. |

## Current limits

Line processing holds input in memory. Config, JSON, CSV, and table helpers
target small tools. Process helpers support captured or inherited streams
with the backend limits documented above.
The [runtime contract](effects_design.md#runtime-surface) and
[stability policy](stability.md#experimental-areas) describe host and pre-1.0
limits.
