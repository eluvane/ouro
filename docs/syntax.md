# Surface syntax

Look up source forms accepted by the toolchain. See the
[pre-1.0 compatibility policy](stability.md) when upgrading existing code.

## Modules and imports

Each source file is a module. Resolve import paths from the directory
containing the importing file. In these examples, `std/` paths assume a source
file at the repository root. Each import block is a separate example.

```ouro
import "std/listx.ouro";
import "std/types.ouro" as N;
```

Multiple plain paths can share a declaration, with an optional final comma
before `;`:

```ouro
import "std/string.ouro", "std/listx.ouro",;
```

The parser expands the group into ordered imports. Aliases remain on separate
single-path declarations. [Ergonomic syntax](language/ergonomic_syntax.md#grouped-imports)
explains the desugaring and rejected forms.

### Import aliases

An alias qualifies declarations defined in its imported file. This excerpt
uses the `N` alias declared above.

```ouro
def two : N.Nat := N.S (N.S N.Z);
```

A single-path import can expose chosen direct declarations, with optional
local names and a final comma:

```ouro
import "std/listx.ouro" as Lists exposing (nth as at, foldl,);
```

`at` is available as a bare name and inside `open Lists in ...`;
`Lists.nth` keeps the original qualified name. `Lists.at` is not a member.
`exposing ()` exposes no names. Unlisted members cannot be used bare,
qualified through that alias, or through its local open. Repeating the same
canonical import with different exposing clauses is an error. A selected name
must be declared directly in that file, including a constructor or record
accessor if it is selected. A plain import inherits the names exposed by its
dependencies; a selective import exposes only the selected direct declarations
of its target. An independent plain path can still expose the same declaration.
Every imported declaration and body is checked even when hidden.

Declarations are public by default. Prefix a declaration with `private` to
keep an internal helper available inside its source file without exporting it.

`private` applies to definitions, axioms, inductives, effects, intrinsics,
externs, and records. A private inductive also hides its constructors; a
private effect hides its operations; a private record hides its constructor
and generated accessors. Private members cannot be imported bare, selected
with `exposing`, reached through an alias or local `open`, or inherited by a
plain import of another file. The owner can use them normally, and imported
private declarations and bodies still pass the full checker. `private` does
not apply to `import` or `representation`; explicit re-export control is
separate from visibility.

Plain imports keep unique short names available. A local term binder takes
precedence over a bare module name, followed by a declaration owned by the
current file, an innermost local open, and then a unique imported short name.
When aliases or selective imports occur in the reached graph, a bare name not
selected by these scopes is ambiguous when two visible imports bind it; use an
alias or local open to select the intended declaration. A graph of plain
imports without aliases, selection, or private declarations retains the
existing duplicate-declaration error for a collision; with private declarations,
colliding public names are still rejected. An alias cannot select a declaration only imported
transitively by its file. Aliases and exposing clauses are local to the
importing file, and a local term binder does not change the meaning of
`N.member`.
Two supplied source units with the same normalized path are rejected, even
when their path spellings differ; importing one unit through both spellings
still selects the same module.
Collisions of the legacy `IO`, `io_bind`, and `pure` lowering names report
ambiguity even for qualified uses until those forms carry module-local
operation metadata. Unambiguous `do` programs keep their current behavior.

### Local opens

An expression can open an alias for its own subtree. This excerpt uses the
`N` alias declared above.

```ouro
def one : N.Nat := open N in S Z;
```

`open N in` selects directly owned declarations permitted by that import,
using their exposing-local names when present. An inner open wins over an
outer one; a local term binder or current-file declaration still takes
precedence. The opened names do not escape the expression. Unknown aliases
are rejected. The legacy top-level `open N;` form remains accepted and is
erased during preprocessing; bare names still follow ordinary import lookup,
so it does not resolve collisions or establish expression-local scope. Explicit
re-exports and nested module declarations are not supported.

## Definitions and dependent functions

A definition names a term and its type:

```ouro
def id (A : Type) (x : A) : A := x;
def apply (A : Type) (B : A -> Type)
          (f : (x : A) -> B x) (x : A) : B x :=
  f x;
```

Function types use `->`. A named binder makes the result type dependent on the
argument:

```ouro
(x : A) -> B x
```

Lambdas and local bindings use:

```ouro
fun (x : A) => body
let x : A := value in body
```

Short lambdas such as `fun x => body` and `fun x y => body` use an expected
function type when available. Its parameter types can also guide nested
callbacks and matches in the lambda body; ambiguous or missing context still
requires an annotation. [Ergonomic syntax](language/ergonomic_syntax.md#expected-types-in-short-lambdas)
describes the bounded rule.

A local helper can put its typed parameters next to its name:

```ouro
let twice (x : Nat) := add x x in twice 2
```

This is a non-recursive lambda-binding. Parameterized local helpers require
typed parameters; the result annotation may be omitted when the body type can
be inferred. [Ergonomic syntax](language/ergonomic_syntax.md#typed-local-helper-declarations)
explains their scope and desugaring.

Helpers can also follow their expression:

```ouro
def doubled : Nat :=
  double one where
    let one : Nat := 1;
    let double (value : Nat) := add value value;
  end;
```

Helpers are sequential and non-recursive. Their initializers see earlier
helpers, while the main expression sees them all. A lambda's body extends to
the right; use `(fun ... => ...) where ... end` to wrap the whole lambda.
[Ergonomic syntax](language/ergonomic_syntax.md#helpers-after-an-expression)
explains grouping, delimiters, and scope.

Top-level definitions may use `(public => internal : Type)` to expose a call
label distinct from the binder used in the body. A direct call can then write
`f(public := value)` or `f(public :=)` to use an identically named local value.
See [Named calls and public labels](language/ergonomic_syntax.md#named-calls-and-public-labels)
for the bounded call rule and compatibility with positional arguments.

An expression block groups sequential pure bindings with a final expression:

```ouro
let {
  let first : Nat := value;
  let second (x : Nat) := add first x;
  second 2
}
```

Each binding ends with `;`; the final expression has no trailing semicolon.
The block lowers to nested local `let ... in` expressions. See
[Pure expression blocks](language/ergonomic_syntax.md#pure-expression-blocks)
for scope and rejection rules.

For a checked `Either E A` or `Maybe A` family, a typed fallible block can
propagate a failed value while binding successful payloads:

```ouro
let? (Left, Right) : Either Error Nat do
  let n : Nat := operation?;
  S n
end
```

The header identifies the actual failure and success constructors. See
[Typed fallible blocks](language/ergonomic_syntax.md#typed-fallible-blocks)
for payload inference, boundaries, and rejection rules.

For a registered `Maybe A`, `value ?? fallback` selects the payload of
`Just` or evaluates `fallback` on `Nothing`. It binds less tightly than `|>`
and associates to the right. See [Maybe fallback operator](language/ergonomic_syntax.md#maybe-fallback-operator)
for typing and precedence.

## Inductive data and pattern matching

```ouro
inductive Nat : Type :=
  | Z : Nat
  | S : Nat -> Nat;

def pred (n : Nat) : Nat :=
  match n with
  | Z => Z
  | S k => k
  end;
```

A total constructor pattern can also bind fields in a local expression or a
pure expression block:

```ouro
let (MkPair left right) := pair in add left right
let { let (MkPair left _) := pair; left }
```

This uses the same checked match as `match pair with | MkPair left right => ... end`.
The subject identifies the constructor family, which the pattern must cover.
The compiler can infer a result type from the branch when that type does not
depend on the bound fields. Supply an expected type if inference fails. See
[checked destructuring lets](language/ergonomic_syntax.md#checked-destructuring-lets)
for the exact limits.

An ordinary conditional is a total expression:

```ouro
import "std/types.ouro";

def choose (flag : Bool) (left : Nat) (right : Nat) : Nat :=
  if flag then left else right;
```

`if` requires the registered `ouro.bool` family. The `else` arm is mandatory,
and both arms are checked against the result type even when the condition is a
known constructor. Parenthesize a conditional when passing it as an argument.

Use `if let` to handle one flat constructor pattern:

```ouro
import "std/types.ouro";

def from_maybe (item : Maybe Nat) (fallback : Nat) : Nat :=
  if let Just value := item then value else fallback;
```

The `else` arm is mandatory. Constructor fields may be named or ignored with
`_`; named fields are in scope only in `then`. The subject is evaluated once
as the scrutinee of a complete checked case, and both arms are checked against
the result type. The constructor must belong to the subject's non-indexed
inductive family, and the pattern must name exactly its fields. Nested patterns,
guards, and extraction into the surrounding scope are not part of this form.
Parenthesize `if let` when passing it as an argument.
If the subject's nominal family cannot be determined from its type, ascribe the
subject explicitly.
A result type does not select a subject family; an unresolved subject fails
checking rather than guessing from the pattern.

A family can opt in to omitting a leading universe parameter on saturated
constructor calls:

```ouro
inductive Box {A : Type} : Type :=
  | MkBox : A -> Box A;

def boxed : Box Nat := MkBox Z;      -- inserts Nat
def explicit : Box Nat := MkBox Nat Z;
```

Only leading `{A : Type}` groups on a non-indexed inductive family are marked.
When the expected result is a direct, fully applied `Box Nat`, the compiler
inserts its marked parameter before checking the ordinary constructor call.
A saturated call without that context can also use direct constructor field
value types when every family parameter is marked and reliably witnessed.
Explicit arguments remain valid; unmarked constructors and generic functions
keep their existing explicit-argument rules. See
[Marked constructor parameters](language/ergonomic_syntax.md#marked-constructor-parameters)
for the bounded inference rule.

Definitions can also opt in with leading `{A : Type}` parameters:

```ouro
def identity {A : Type} (value : A) : A := value;
def one : Nat := identity Z;
def explicit : Nat := identity Nat Z;
```

Only exact saturated source calls use bounded value and expected type hints;
explicit calls remain valid. See [Marked definition parameters](language/ergonomic_syntax.md#marked-definition-parameters).

Matches are constructor-based. The current implementation does not provide the
full pattern language of a mature functional language; advanced patterns,
or-patterns, and general wildcard exhaustiveness are outside the maintained
surface.

## Structural recursion

Recursive definitions use an explicit `fix`:

```ouro
def add : Nat -> Nat -> Nat :=
  fix add (n : Nat) (m : Nat) : Nat :=
    match n with
    | Z => m
    | S k => S (add k m)
    end;
```

The compiler checker verifies structural recursion metadata and decreasing
arguments. General unrestricted recursion is not part of the supported Core.

## Universes, axioms, and holes

`Type` classifies ordinary types. The core has universe levels; the surface
keeps the common case compact.

```ouro
axiom externalValue : Nat;
```

Axioms are explicit trusted assumptions. They are not ordinary implementations.

Anonymous holes use `_`; named holes use `?name`:

```ouro
def pending : Nat := ?result;
```

The frontend can report goals for holes, but unresolved holes are rejected by
the packaged checking path. They belong in tutorials and negative fixtures, not
released code.

## Experimental native declarations

`intrinsic` and `extern` declare globals without Ouro bodies, with checked
signatures and explicit native metadata. They are reserved keywords outside
strings and comments. Declaration checking establishes the binding's contract;
the selected backend must also implement it. The experimental Windows backend
supports the operations described in [Architecture](architecture.md#backends-and-runtime)
and rejects unsupported bindings before producing an executable.

```ouro
intrinsic U32 : Type := "ouro.u32";
intrinsic Runtime : Type -> Type := "ouro.runtime";
extern get_pid : Runtime U32 := "windows-x86_64" "win64" "kernel32.dll" "GetCurrentProcessId" "maygc";
```

An intrinsic has one quoted registry key, optionally followed by one
specialization expression before `;`. The specialization is type metadata,
with ordinary name resolution; it is not an executable body. The declared name
alone does not select a primitive.

`ouro.raw.load` and `ouro.raw.store` require a concrete storage specialization.
It must resolve to a registered machine word, raw pointer, or typed raw function
pointer; ordinary inductives, managed values, and closures cannot be loaded or
stored through a generic `(A : Type)` declaration. The operations return
`Runtime` actions. For example, after the declarations above:

```ouro
intrinsic Ptr : Type -> Type := "ouro.raw_ptr";
intrinsic read_word : Ptr U32 -> Runtime U32 := "ouro.raw.load" (U32);
```

The checker preserves the normalized specialization, including through type
aliases. A pointer specialization stores an address; it does not make the
pointed-to object a scalar or establish its lifetime or alignment.

An extern has exactly five quoted fields, in order: target, calling convention,
library, symbol, and GC policy. The initial checked target and convention are
`windows-x86_64` and `win64`; GC policy is `maygc` or `nogc`. Unknown field values
remain intact through parsing so the declaration checker can report an
unsupported value. Missing or extra fields, unquoted metadata, and a missing
final `;` are parse errors. Variadic extern syntax is not supported.

The experimental `win64-binary64` convention passes one to four `U64`
bit patterns in the Win64 floating-point argument registers. The result
uses the floating-point return register and has type `Runtime U64`. The
foreign function determines its numeric behavior. Use `win64` for ordinary
integer `U64` arguments and returns.
[Binary64 contracts](architecture.md#machine-words)

Both forms use the same declaration parser in roots and imports. Their
signatures and intrinsic specializations retain references for facts and lint;
the analysis unit treats them as opaque declarations without body ASTs.

`representation` assigns a native role to an inductive that has already been
checked. It declares no global name or executable body:

```ouro
inductive Natural : Type :=
  | Zero : Natural
  | Succ : Natural -> Natural;
representation Natural := "ouro.nat";
```

The target uses ordinary import alias and local-open resolution. The checker
checks the inductive's shape and rejects duplicate role assignments. The
role keys are `ouro.nat`, `ouro.bool`, `ouro.unit`, `ouro.list`,
`ouro.maybe`, `ouro.pair`, `ouro.range-bound`, and `ouro.range`. The bound
role requires a zero-parameter, zero-index inductive with two nullary
constructors. The range role requires a zero-parameter, zero-index inductive
with one constructor of type `Nat -> Nat -> Nat -> RangeBound -> Range`. Its `Nat` and
bound fields must use the registered nominal families. Parsing retains
unknown keys for checker diagnostics. Exactly one quoted key and a final `;` are required; a type
signature or expression body is not part of this annotation. `representation`
is a reserved keyword, and the target remains a reference for facts and lint.

The standard library and raw runtime use the same registered data types.
`IO A` is a transparent alias of `Runtime A`; `io_pure`, `io_bind`, and `do`
retain their standard-library surface. Native managed `main` can return `U32`,
`Runtime U32`, or `IO Unit`. A pure Unit value is not a native entry action.
Runtime loops and effects do not unfold during type conversion.

### Checked execution erasure

`runtime/checked_erasure.ouro` exports the experimental `apply_erased`
marker. Pass both types, an inline lambda and a closed witness.

```ouro
import "runtime/checked_erasure.ouro", "std/prelude.ouro";

def answer : Nat := apply_erased Nat Nat (fun (_witness : Nat) => 42) Z;
```

The erased parameter can occur in type annotations. A runtime read, including
a match or a read inside a nested closure, is rejected. The checker also
rejects partial applications and indirect continuations in executable terms.
It checks the witness and its type dependencies before emission. An axiom,
extern, runtime action or another erasure marker in that dependency closure
causes rejection. Accepted C and managed Win64 emission skips the witness and
the inline call. Ordinary definitions keep the same conversion rules.

Use `erased_function` in the leading telescope of a named definition to
erase a proof parameter. Its result family can depend on the proof. Each
direct call supplies the logical arguments in order, including the proof.
Calls must reach every parameter in the declared execution telescope.
Erased parameter types and witnesses must be closed.

```ouro
import "runtime/checked_erasure.ouro", "std/prelude.ouro";

def keep_word : Nat -> (proof : Nat) -> Nat :=
    fun (word : Nat) => erased_function Nat (fun (_proof : Nat) => Nat)
      (fun (_proof : Nat) => word);

def answer : Nat := keep_word 42 Z;
```

Only the retained arguments are evaluated at runtime. Bare references and
partial calls to a function with a marked telescope are rejected. An entry
point cannot require erased arguments from the host.
[Execution checking](tcb.md#checked-values)

## Numbers and strings

Natural-number literals elaborate to the current `Nat` representation:

```ouro
def two : Nat := 2;
def thousand : Nat := 1_000;
def mask : Nat := 0xFF_FF;
def bits : Nat := 0b1010_0011;
```

Decimal digits may contain a single `_` between digits. Hexadecimal `0x`/`0X`
and binary `0b`/`0B` use the same `Nat` representation, and their digits may
also be separated by single interior underscores. A base prefix requires at
least one digit. A leading, doubled, or trailing underscore, a digit outside
the selected base, and an identifier suffix are rejected as malformed numeric
tokens; for example `1__0`, `0x_F`, `0b2`, and `12u32`. The spelling `_1`
remains an identifier under the existing identifier grammar. These literals do
not select a machine integer type or perform a narrowing conversion. Typed
numeric suffixes are not supported.

With the nominal `Nat`, `NatRangeBound`, and `NatRange` representations from
`std/range.ouro`, `0..10` constructs an exclusive range and `0..=10` an
inclusive range. The two endpoints must be `Nat` literals in this syntax;
variables and explicit step magnitudes use `nat_range_exclusive`,
`nat_range_inclusive`, and `nat_range_by`. Both literal forms construct a
step-one `NatRange`, including descending or equal endpoints. Whitespace may
surround the separator; `..=` is one token. A missing endpoint, a nonliteral
endpoint, or a chained separator is rejected. The compiler resolves the
registered nominal roles and ordinary constructor types, so same-spelled
unregistered declarations cannot receive a range literal. See
[finite Nat ranges](practical_stdlib.md#finite-nat-ranges) for iteration and
bounded collection.

Character literals use single quotes and produce the existing `Nat` scalar
ordinal. They contain exactly one Unicode scalar, rather than one UTF-8 byte
or one grapheme cluster:

```ouro
def letter : Nat := 'A';
def euro : Nat := '€';
def smile : Nat := '\u{1F600}';
```

Raw characters use canonical UTF-8 (one through four bytes). Escapes are
`\n`, `\t`, `\r`, `\'`, `\"`, `\\`, and `\u{…}` with one through six hex
digits. Unicode scalar values exclude `0xD800..0xDFFF` and values above
`0x10FFFF`; noncanonical or truncated UTF-8 is rejected. Empty literals,
multiple scalars (including a base character plus a combining mark), unknown
escapes, missing quotes, and physical CR/LF are lexical errors. Use `\u{0}`
for NUL. These literals have no implicit `String` or byte-list conversion.
Identifier primes, such as `value'`, retain their existing meaning.

String literals support `\n`, `\t`, `\r`, `\"`, `\\`, and braced Unicode
scalar escapes:

```ouro
def message : String := "hello\n\u{1F600}";
```

`\u{...}` requires 1–6 ASCII hexadecimal digits (either case) and a value
at most `10FFFF` outside the surrogate range `D800..DFFF`. It contributes the
scalar's UTF-8 bytes to the existing byte-based `String`; `\u{0}` contributes
one NUL byte. An unclosed braced escape, invalid digits, and invalid scalars
are lexical errors. Other unknown backslash pairs retain their backslash and
following character. Quoted import paths use the same decoding. Ordinary
quoted strings can contain physical line breaks; they do not strip indentation.

For text containing backslashes or quotes, `r#"..."#` is a raw `String`
literal. It preserves every byte between the delimiters, including physical
line breaks, UTF-8 bytes, and backslashes; `\n` is two bytes rather than a
newline. The first `"#` closes it even when preceded by a backslash. Exactly
one `#` is supported, and an unclosed raw literal is a lexical error. Raw
quoted imports use the same spelling and preserve their path bytes before the
usual path normalization.

```ouro
def path : String := r#"C:\temp\data"#;
def quote : String := r#"say "hello""#;
```

An opt-in multiline `String` starts with `"""` followed immediately by LF or
CRLF. Its closing `"""` begins on a new line after zero or more ASCII spaces
or tabs; source code may follow the closing delimiter on that line. The
opening line break and the one immediately before the closing line are not
part of the value. The exact space/tab prefix before the closing delimiter is
removed from every nonempty content line. A nonempty line without that exact
prefix is a lexical error; an entirely empty line remains empty. Spaces and
tabs are compared as bytes, without converting tab widths. Interior LF and
CRLF sequences and all other bytes survive unchanged.

Backslashes do not introduce escapes in this form, so `\n` is two
bytes. Three quotes in the middle of a content line are data; only a triple
quote at the start of a line after its space/tab prefix closes the literal.
An unclosed delimiter, missing initial line break, or inconsistent indentation
is a lexical error. Ordinary strings and `r#"..."#` keep their existing rules.
Multiline literals are not accepted as import paths.

`b"..."` is a byte-list literal with type `List Nat`. Printable ASCII bytes
`0x20..0x7E` may appear directly, except `"` and `\`, which must be escaped.
It accepts `\n`, `\t`, `\r`, `\"`, `\\`, and exactly two hexadecimal digits
after `\x` (either case). Each `\xHH` contributes one byte, including NUL or
bytes above ASCII. Raw non-ASCII and control bytes, physical line breaks,
unknown escapes, and incomplete hex escapes are lexical errors. An empty byte
literal needs an expected `List Nat` type. Import paths remain `String`
literals; `import b"..."` is rejected.

Import `std/string.ouro` to use the standard `String` type and helpers. A
standalone prelude must declare `intrinsic String : Type := "ouro.string";`.
An opaque `axiom String : Type;` does not authenticate string literals, even
when its name is `String`. Transparent aliases of the registered type work.

Declaration checking resolves literal-table entries to byte sequences before
accepting Core. Missing entries, unresolved literal IDs, and bytes outside
`0..255` are explicit errors. Literal equality preserves every byte, including
embedded NUL; lengths and slice offsets count bytes, so UTF-8 characters can
occupy more than one position.

Type conversion evaluates String intrinsics with reduction rules when their
arguments are concrete. The checked binding selects the operation, and
`representation` bindings select its Nat, Bool, List, and Maybe results.
Transparent aliases keep those identities. The read-only word sum
`ouro.string.sum_u32_le` stays neutral during conversion, as do ordinary axioms,
externs, and Runtime operations.

The [runtime contract](effects_design.md#runtime-surface) covers host IO and
embedded-NUL limits.

## Lists

List literals use an expected `List A` type when one is available:

```ouro
def values : List Nat := [Z, S Z, S (S Z),];
def empty : List Nat := [];
```

A nonempty literal without an expected type can infer its element type from
its first element. Later elements must have that type:

```ouro
def inferred : List Nat := let values := [Z, S Z] in values;
def nested : List (List Nat) := let rows := [[Z], []] in rows;
```

A local type ascription can provide the expected element type.

The compiler checks an expression against its ascribed type even when an
enclosing untyped local binding does not use the expression's value.

Untyped `[]` and ambiguous list literals still require context. If the first
element has no inferable type, annotate the literal or binding; later elements
do not resolve it.
This is a bounded first-element hint, not general type unification. A free
local type name shadowed by a later binding also needs an explicit `List A`
annotation so the earlier type is not rebound under the later name.
Heterogeneous lists are rejected. A nonempty list may end with a comma;
`[]` remains the empty spelling. List literals lower to the standard `Nil`
and `Cons` constructors, and the compiler checks every element against the
selected type. For colliding `List` declarations, the literal context follows
the family registered as `ouro.list`. An unrelated same-spelled family needs
its explicit `Nil` and `Cons` constructors, and its values retain their
nominal type.

A final `..` can reuse an existing list as the tail:

```ouro
def rest : List Nat := [S Z];
def joined : List Nat := [Z, ..rest];
def shared_tail : List Nat := [..rest,];
```

The tail must have the same exact nominal `List A` type. With no expected
type, a direct, unambiguous `List A` type hint from the tail suffices, as in
`let tail := [..rest] in tail`; an untyped empty tail does not. The compiler
binds each prefix value in source order and then the tail once before
constructing the `Cons` spine. It allocates a new cell for each prefix value
and reuses the tail list. A spread with no prefix returns the tail directly.
A spread must be the sole final tail inside `[...]`. One comma before `]`
is optional. Nonfinal, multiple, or doubled-comma spreads are syntax errors. See
[Ergonomic syntax](language/ergonomic_syntax.md#list-spreads) for the
lowering boundary.

## Records

Records are a bounded surface form over a single-constructor inductive type and
generated accessors:

```ouro
record Point : Type where
  x : Nat;
  y : Nat;
end;

def origin : Point := { x := Z, y := Z };
def x : Nat := Z;
def y : Nat := Z;
def sameOrigin : Point := { y, x };
def moved : Point := { origin with x := S Z };
def originX : Nat := origin.x;
def originY : Nat := let { y } : Point := origin in y;
```

The default constructor is `MkPoint`; generated accessor names use
`Point_x`, `Point_y`, and so on. Record literals require a known record type,
and every field must appear exactly once. A bare field name such as `x` means
`x := x`; the value resolves in the ordinary lexical scope. Punned and explicit
fields may be mixed, with comments and a trailing comma. Field order in the
source does not change the constructor's declared field order. Unknown,
duplicate, and missing fields remain errors; an unbound punned value is a
compiler error.

`let { x, y } : Point := value in body` binds selected fields of a local
nominal record in `body`. The annotation is a direct record name, fields are
distinct, and `in` is mandatory. The subject is checked as that record type and
evaluated once; generated accessor calls are checked before the selected names
enter scope. A field binder can shadow an outer name without changing the
subject or another accessor. Comments and a trailing comma are allowed in the
field list. Unknown or repeated fields, a missing nominal annotation, and a
subject of the wrong type are rejected. This form does not infer a record type
from the subject, bind renamed fields, or support imported records.

With an import alias, a literal annotated `A.Point` uses the record declared
by `A`, and `A.point.x` retains `A.point` as its base. Qualified projection
requires the value and record declaration to belong directly to that aliased
file. If `A` declares a value whose record type comes from another file, call
the accessor from the file that declares the record. An unqualified local value
or bare record type backed by an imported record also uses that record's alias
when available. Without an alias, record sugar retains the existing short
name when unambiguous. If a local binder or explicit use has the same short
name, the compiler attaches an internal record-owner reference to the generated
constructor or accessor. The ordinary `preprocess_records` text-only helper
rejects an expansion that requires this metadata; compile through the checked
source or unit entry point instead.

`{ origin with x := S Z }` creates a new `Point`, copying every unchanged field.
The expected annotation supplies the nominal record type and the compiler checks
both the base and changed field values against it. Multiple changed fields are
bound in source order; constructor arguments follow declaration order. An
unknown or repeated field is rejected. A path such as
`{ user with address.city := next_city, address.zip := next_zip }` updates
fields inside a nominal record field. Sibling paths are allowed; repeated paths
and a path paired with its ancestor are rejected. The base and changed values
are bound once in source order, while reconstructed constructor fields follow
declaration order. A typed local binding, a record-valued field, or an explicit
literal ascription such as `({ x := Z, y := Z } : Point)` supplies the expected
nominal type for its own value. That type does not flow into unrelated function
arguments. Updates without a known nominal result type and dependent record
fields remain unsupported.
For an imported record, a changed field with a single-name type gets its
temporary annotation from the record declaration's import scope. This includes
a type declared there, a unique plain import, a selected local rename, and an
original member qualified by that file's own alias. A same-spelled alias or
type in the updating file cannot change the annotation. The generated name is
limited to that field annotation; it does not expose a hidden constructor,
accessor, or type name to source code. Each nested record field is resolved
against its declaring record's owner, and reconstruction still requires the
necessary record members to be visible to the updating file. Compound and
dependent field types remain unsupported for generated imported annotations.
Nested paths through a type alias that reduces to a record still need a direct
nominal record field type. An ambiguous or hidden owner binding is rejected.

General record patterns, anonymous records, row polymorphism, subtyping, and
overloaded field resolution are not implemented.

## Application and the pipe operator

Application is whitespace-separated:

```ouro
f x y
```

Positional arguments may also be comma-separated inside parentheses:

```ouro
f(x, y,)
```

This is left-associated application; a trailing comma is optional.
`f (x y)` still passes one argument, while `f()` is rejected. See
[Ergonomic syntax](language/ergonomic_syntax.md#positional-parenthesized-calls)
for desugaring and compatibility details.

A nonempty positional call may put its last callback in a trailing block:
`with_value(2) { value -> add value 1 }`. This is an ordinary final lambda
argument with one inferred binder. See
[Trailing lambda calls](language/ergonomic_syntax.md#trailing-lambda-calls).

The forward pipe appends its left-hand value as the final argument of the
application on the right:

```ouro
x |> f       -- f x
x |> f a     -- f a x
x |> f |> g  -- g (f x)
```

Use `|>` when the data flow is clearer than nested application and the final
argument convention is obvious.

## IO and `do`

A standard-library IO program can declare `main : IO Unit` as its entry point.
The backend reference lists the supported
[managed native entry types](architecture.md#backends-and-runtime).

A `do` expression sequences actions. Use `let!` for an action's result and
ordinary `let` for a pure value.

```ouro
import "std/io.ouro";

def echo : IO Unit :=
  do let! line := readLine;
     println line;
```

The pure binding requires a semicolon and a following statement. It scopes
over the remaining statements, not its own value. Binding an `IO A` value
leaves that action deferred; use `let!` to run it and bind its result.
The final statement supplies the `do` expression's result. For `IO A`, make it
an action of type `IO A`, such as `io_pure A value` for a pure result.
`let!` is valid only inside a `do` expression. The older `<-` binding spelling
is not accepted by the strict project profile.

Use `match!` to run one `IO` action and match its result directly:

```ouro
import "std/io.ouro";

def report_env (key : String) : IO Unit :=
  match! env_get key with
  | Nothing => println "unset"
  | Just value => println value
  end;
```

This expands to `do let!` followed by an ordinary `match` on the bound
result. The action runs once, and only the selected arm runs. Every arm must
return an action of the same `IO` type. The ordinary pattern and coverage
rules apply. For `Either`, write the error handling in the `Left` arm.

## Effects and handlers

The repository contains a narrow one-shot `effect`, `perform`, and `handle`
slice used by examples and fixtures. It is experimental and does not constitute
a general algebraic-effects implementation.

See [Effects and IO](effects_design.md) for the supported shape and runtime
boundary.

## Comments and declarations

Line comments begin with `--`:

```ouro
-- A normal comment.
-- @entry main
```

`-- @entry` marks a root for repository analyzers; it does not change the term's
type.

Use `;` at the end of top-level declarations. It is optional after a
definition, axiom, inductive, effect, or import without a trailing comma. A
grouped import with a trailing comma requires `;`. Separate inductive
constructor arms with `|`.

## Current limits

The [design goals](design.md#language-direction) and
[stability policy](stability.md#experimental-areas) describe planned and
experimental language areas. Unrestricted recursion, general implicit
arguments, and type classes are outside this surface.
