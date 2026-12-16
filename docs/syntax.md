# Surface syntax

Each file defines a module. Start with [a checked example](getting_started.md#check-a-module)
or choose a language form below. For an equivalent expansion or a missing
type annotation, see [shorthand and type inference](language/ergonomic_syntax.md).

| Task | Reference |
| --- | --- |
| Bring names into scope | [Imports and visibility](#modules-and-imports) |
| Define a function or supply its arguments | [Dependent functions](#definitions-and-dependent-functions) · [Application and pipes](#application-and-the-pipe-operator) |
| Represent and inspect data | [Inductives and matching](#inductive-data-and-pattern-matching) · [Lists](#lists) · [Records](#records) |
| Generate definitions or compute a value at build time | [Source directives](#source-directives) · [Packed static arrays](#packed-static-arrays) |
| Check a recursive or type-level definition | [Structural recursion](#structural-recursion) · [Universes, axioms, and holes](#universes-axioms-and-holes) |
| Work with literals and host operations | [Numbers and strings](#numbers-and-strings) · [IO](#io-and-do) · [Native declarations](#experimental-native-declarations) |

Read each example separately unless it refers to an earlier declaration.
Expression fragments assume their names are in scope. Import
[`std/types.ouro`](../std/types.ouro) for
`Nat`, `Bool`, `List`, `Pair`, `Maybe`, `Either`, and `Unit`, or
[`std/prelude.ouro`](../std/prelude.ouro) for those types and functions
such as `add` and `map`. Examples that define their own `Nat` stand alone.

## Modules and imports

Each source file is a module. A relative path starts in the importing file's
directory. The `std/` paths below assume a source file at the repository root.
The [`check` command](tooling.md#check-and-evaluate) resolves the import
graph and checks each dependency. A cycle or missing file fails the check,
even if the program never uses an imported name.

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

Use `at` as a bare name or inside `open Lists in ...`. The qualified name
stays `Lists.nth`. The alias has no member `Lists.at`.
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

For a bare name, lookup takes the first applicable choice in this order.

1. A local term binder.
2. A declaration in the current file.
3. The innermost local open that supplies the name.
4. A unique visible imported name.

If the graph includes an alias or selective import, two visible imports
can make the last choice ambiguous. Qualify the name or use a local open.
Plain imports alone reject colliding public declarations, even when some
other declarations are private. Aliases and exposing clauses are local to
the importing file. A local term binder does not change the meaning of
`N.member`, and `N` cannot select a transitive dependency's declarations.

Importing one unit through two spellings of its path selects the same
module. Supplying two source units with the same normalized path is an error.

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

In `def name (x : A) : B := value;`, the compiler checks `value` against
`B` with `x` in scope. The type `B` can refer to `x`.

```ouro
def id (A : Type) (x : A) : A := x;
def apply (A : Type) (B : A -> Type)
          (f : (x : A) -> B x) (x : A) : B x :=
  f x;
```

`A -> B -> C` groups as `A -> (B -> C)`. In `(x : A) -> B x`, the result
type depends on the argument. In `apply` above, `B` is a function that maps
each value of `A` to a type. Supplying `x` to `f` gives a term of type
`B x`. The earlier parameters `A` and `B` are themselves explicit arguments.

An annotation gives the checker an expected type. Here the type of `copy`
supplies the parameter type for the short lambda. The call checks `Z`
against `Nat` and returns a `Nat`.

```ouro
import "std/types.ouro";

def copy : Nat -> Nat := fun x => x;
def copied : Nat := let value : Nat := Z in copy value;
```

Use `static def` for a closed value that must be computed during compilation.
The compiler checks the original program, evaluates the definition, and
checks the resulting value against its type. Later definitions can use it
by name. An explicit type is optional when the body supplies enough type
information. End the preceding declaration with `;` before starting
`static def`. Elsewhere, `static` is an ordinary identifier.

```ouro
import "std/prelude.ouro";

static def row_size : Nat := mul 8 4;
static def widths := Cons Nat row_size (Nil Nat);
```

Static results can contain constructor data and checked string literals.
The compiler rejects function results. Before normalization it checks both
the type and the body for dependencies on axioms, externs or runtime actions.
This includes type aliases and unused bindings. Evaluation
uses the [checker resource limits](kernel_design.md#resource-limits).
Exhaustion is a compile error. Backends receive the computed value in the
ordinary representation for its type.

### Source directives

The experimental directives expand in the module that contains them.
Keep imports first. End each import and top-level directive with `;`.
The compiler parses and checks the expanded declarations along with their
imports.

```ouro
import "std/crypto.ouro";

#macro twice(x) := x + x;
inductive Signal : Type := | Wait : Signal | Ready : Signal;
#reflect Signal as signal_info;
#derive Signal as signal;

def slots : Nat := #eval(#twice(3));
#assert eq_nat slots 6;
```

Both `#reflect` and `#derive` take an earlier public declaration in the
same file. Terminate it with `;` and choose a prefix that gives every
generated definition a fresh name. The two directives share a limit of 64
requests and 256 KiB of generated declarations per file. Each request can
inspect up to 64 KiB and 1,024 declarations preceding it after macro
expansion.

#### Expression macros

Define a macro after the imports and before the first ordinary declaration.
Its name is local to the file.

```ouro
import "std/natx.ouro";

#macro twice(x) := x + x;
#macro four_times(x) := #twice(#twice(x));
#macro apply_twice(f, x) := f (f x);

def double_next (n : Nat) : Nat := #twice(n + 1);
def dozen : Nat := #four_times(3);
def two_more (n : Nat) : Nat := #apply_twice(S, n);
```

`#twice(n + 1)` expands to `((n + 1) + (n + 1))`. The preprocessor
groups each argument and the complete result. Each occurrence of a parameter
copies its argument. Use a `let` at the call site for an argument that must
be evaluated only once.

A template can contain parameters, decimal natural numbers, character
literals, ordinary, raw, byte and multiline strings, parentheses, function
application and [numeric and Boolean operators](#arithmetic-and-comparisons).
All template operators are binary. Write `x-1` or `x - 1` for subtraction.
The spelling `x -1` passes a negative literal, which templates reject.
A template or call argument can call an earlier macro. A macro with zero
parameters still requires parentheses, as in `#macro answer() := 42;`
and `#answer()`.

Every parameter must have a distinct name and occur in the template. The
preprocessor checks unused macro definitions too. It rejects free identifiers,
binding forms, interpolated strings, declarations, recursive calls and forward
references in a template. Pass any function or constructor as an argument,
as with `S` above. Names resolve at the call site.

Arguments use ordinary expression syntax. Commas inside balanced parentheses,
brackets or braces belong to the argument. Expansion preserves comments and
quoted literals. The preprocessor rejects empty arguments, trailing commas
and semicolons outside literals or comments. Use `#eval(#twice(3))` to
expand a macro before static evaluation. Templates and arguments cannot
introduce directives.

Expansion runs after import processing and before record expansion. The
preprocessor reads only its source input. Name resolution and typechecking
can report errors at a call site even when the template passes its syntax
checks.

A file can define up to 64 macros. Definitions and outermost calls together
are limited to 256 per file. Each macro takes at most 16 parameters, and
calls can nest up to 16 levels. Template bodies and rendered calls, including
intermediate expansions, share a 32,768-byte budget per file. Scanning
arguments allows 32,768 steps per call.

Compiler error `113` reports invalid macro syntax, a duplicate or unknown
name, or a call with the wrong number of arguments. Error `114` reports a
resource limit. The detail is the zero-based byte offset of the enclosing
`#macro` or call. When the compiler retains source origins, the expansion
maps to that call.

#### Declaration reflection

`#reflect` exposes declaration metadata as ordinary Ouro data. Import
`std/types.ouro` or a module that provides its `Nat`, `List` and `Pair`.

```ouro
import "std/listx.ouro";

record BuildOptions : Type where
  jobs : Nat;
  verbose : Bool;
end;

#reflect BuildOptions as options;

def build_option_type (label : List Nat) : Maybe (List Nat) :=
    lookup (List Nat) (List Nat) eq_nat_list label options;
```

`build_option_type b"verbose"` yields `Just (List Nat) b"Bool"`. An unknown
label yields `Nothing (List Nat)`. The example also counts the fields.
[Runnable module](../samples/examples/reflection.ouro)

```sh
sh scripts/ouro1.sh eval samples/examples/reflection.ouro --print build_option_count
```

The expected output is `S (S Z) : Nat`.

`#reflect Source as info;` defines `info_name : List Nat` with the source
spelling and `info_kind : List Nat` with one of the byte strings below.
The declaration determines the type of `info`.

| Kind | Type of `info` | Contents |
| --- | --- | --- |
| `b"enum"` | `List (Pair (List Nat) (List (List Nat)))` | One row per constructor with an empty argument list. |
| `b"inductive"` | `List (Pair (List Nat) (List (List Nat)))` | Each constructor name and its ordered argument types. |
| `b"parameterized"` | `List (Pair (List Nat) (List (List Nat)))` | Constructor rows for a family with named `Type` parameters. `info_parameters : List (List Nat)` gives the ordered parameter names and `info_parameter_count : Nat` gives their count. |
| `b"record"` | `List (Pair (List Nat) (List Nat))` | Each field name and its type. `info_constructor : List Nat` gives the constructor name. |
| `b"function"` | `Pair (List (List Nat)) (List Nat)` | The parameter types in declaration order and the result type. |

Names and types are byte lists, for example `b"jobs"` and `b"List Nat"`.
Constructor and field rows follow declaration order. The generator accepts
simple type names and applications written as a type name followed by bare
arguments. It normalizes spaces in these spellings and omits function
parameter names and implementation bodies. Unsupported shapes cause a
compile error.

#### Deriving operations

Use `#derive TypeName as prefix;` on an enumeration with nullary constructors
or a record with the field types listed below. Import `std/crypto.ouro` for
the standard hash, string, byte and collection functions that the generated
definitions call. Parameterized declarations and other field types cause a
compile error.

```ouro
import "std/crypto.ouro";

inductive Level : Type := | Normal : Level | High : Level;
#derive Level as level;

record Label : Type where text : String; end;
#derive Label as label;
```

| Generated definition | Type | Behavior |
| --- | --- | --- |
| `prefix_eq` | `T -> T -> Bool` | Compares constructors or record fields. |
| `prefix_serialize` | `T -> String` | Encodes one value in its canonical form. |
| `prefix_parse` | `String -> Maybe T` | Decodes one complete canonical value. |
| `prefix_hash` | `T -> String` | Returns the SHA-256 digest of the canonical bytes as 64 lowercase hex digits. |
| `prefix_values` | `List T` | Lists all constructors of an enumeration in declaration order. |

`level_serialize High` returns `"High"`. The parser uses exact constructor
spellings. Records encode the type name followed by each field value in
declaration order, with a colon between components. A record with no fields
encodes its type name alone.

| Record field type | Encoding |
| --- | --- |
| `Nat` | Unsigned decimal, with `0` for zero and no leading zeros. |
| `Bool` | `true` or `false`. |
| `String` | `s` followed by lowercase hexadecimal pairs for the original bytes. An empty string encodes as `s`. |
| `Unit` | `unit`. |

A label containing `a:b` encodes as `Label:s613a62`. A string field can
contain a separator, a zero byte or UTF-8 text. Unknown constructors, wrong
tags, missing fields, extra fields and noncanonical spellings return
`Nothing`. Changing the record name, field order or field types can change
the encoding. Keep an explicit version if you store it outside the program.

The example checks a record round trip and prints these lines.
[Runnable module](../samples/examples/derive.ouro)

```text
Quiet
Urgent
Notice:2:s613a62
```

#### Compile-time expressions and assertions

Use `#eval(expression)` inside a definition body to compute a closed value
during compilation. The expression can call pure functions from declarations
that precede the containing definition. It can produce the same constructor
data and strings as a [static definition](#definitions-and-dependent-functions).

```ouro
import "std/types.ouro";

def invert (value : Bool) : Bool := if value then False else True;
def configured (enabled : Bool) : Bool :=
  if enabled then #eval(invert False) else False;

#assert configured True;
```

`#assert condition;` checks a condition at file scope. Start it at the
beginning of a file or after a declaration ending in `;`. The condition
must compute to the true constructor of the registered Boolean
representation. Each assertion adds a private proof whose type depends on
the Boolean result. False fails proof checking, including when later code
has no reference to the assertion.

The compiler infers the type inside `#eval` independently of its use, so a
decimal literal has type `Nat`. To produce a primitive machine value,
convert the computed natural number. With `runtime/native_types.ouro` in
scope, write `def byte : U8 := u8_literal (#eval(S Z));`.

Function parameters and enclosing local bindings are outside the scope of
`#eval`. The preprocessor rejects a name that an earlier binding pattern
in the same definition could bind. Place an expression that refers to named
values before an enclosing `open`, or put it in a named `static def` before
the function. Quoted strings, raw strings, byte strings and comments retain
their contents. Interpolated fields count as references to their named values.

Each directive accepts one expression. Nested directives and semicolons
inside the expression cause a compile error. A file can contain up to 64
evaluation and assertion directives and generate up to 256 KiB of helper
code. Exhausting the [normalization budget](kernel_design.md#resource-limits)
also fails compilation. The compiler emits private static definitions and
checks their dependencies, including unused bindings. An axiom, foreign
function or runtime action causes rejection. The checked result is ordinary
Ouro data. [Evaluator](../compiler/static_eval.ouro) ·
[Runnable module](../samples/examples/comptime.ouro)

### Packed static arrays

[The array module](../runtime/array.ouro) provides immutable, fixed-length
arrays of unsigned machine integers. The length is part of the type.

```ouro
import "runtime/array.ouro", "runtime/operators.ouro";

def generate_table (size : Nat) : Array U16 size := array_repeat_u16 size 258;
static def table : Array U16 256 := generate_table 256;
def lookup (index : Nat) : Maybe U16 := array_get_u16 256 table index;
def total : U16 := for value in table with sum := 0 do sum + value end;

static def squares : Array U8 4 := array_generate_u8 4 (fun (i : Nat) => mul i i);
```

Use the suffix `u8`, `u16`, `u32` or `u64` for all three functions.
`array_generate_u16` takes a length and a function from a zero-based
`Nat` index to a `Nat` value. `array_repeat_u16` takes a length and a
single `Nat` value. Both keep the low 16 bits. The other widths follow
the same rule. `array_get_u16` requires the matching length and returns
`Nothing` for an index at or beyond that length.

The loop visits each element once in increasing index order. The element
has type `U16` here. An empty array returns the initial accumulator. The
sum above wraps at 16 bits and returns `512`. The source type must be
visible as `Array Element size`. If you select individual imports, include
`array_bytes` from the array module. The loop uses this projection once.
`array_bytes U16 256 table` returns the packed bytes as a `String`.

The table above has a 512-byte little-endian payload. The size excludes
code, alignment and any metadata. See [native lowering](architecture.md#machine-words)
for the conditions on direct reads.

### Local type annotations

You can also annotate a lambda binder or local value directly.

```ouro
let copy : Nat -> Nat := fun (x : Nat) => x in copy Z
```

Short lambdas can bind several names, as in `fun x y => body`. An expected
function type can also guide nested callbacks and matches in the lambda
body. If that context is ambiguous or missing, annotate the parameter.
[Ergonomic syntax](language/ergonomic_syntax.md#expected-types-in-short-lambdas)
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

An `inductive` declaration gives a type and the constructors that produce
its values. A `match` inspects one constructor at a time. In `pred`, the
`S` branch binds its single field to `k` for that branch only.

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

Write one flat constructor pattern per subject, with a name or `_` for
each field. The checker verifies the constructor family, field counts,
branch types, and coverage. For example, omitting the `Z` branch leaves
`pred Z` uncovered. Use a second `match` to inspect a field.

### Parameters and indices

A parameter before the colon stays fixed across a family's constructors.
An index in the family type after the colon can vary in their results.
This example uses the shape of the
[equality fixture](../tests/language_ergonomics/support.ouro).

```ouro
import "std/types.ouro";

inductive Equal (A : Type) (x : A) : A -> Type :=
  | Refl : Equal A x x;

def same_zero : Equal Nat Z Z := Refl Nat Z;
```

Here `A` and `x` are parameters. The final argument to `Equal` is an
index. `Refl Nat Z` fixes that index to `Z`, so the same body fails against
`Equal Nat Z (S Z)`. The checker compares types by
[conversion](kernel_design.md#conversion-and-cumulativity).
For example, a reducible definition of zero can stand for `Z`.

### Sharing a match result

For a single subject, separate constructor patterns with `|` before
the arrow to give them one result.

```ouro
import "std/types.ouro";

def at_most (order : Ordering) : Bool :=
    match order with | LT | EQ => True | GT => False end;
```

In a group, write `_` for each constructor field, as in
`| Nothing | Just _ => False`. Use a separate row to name a field.
Every constructor of the subject must occur exactly once. A group
cannot contain a constructor of another type.

### Matching several values

Separate subjects and corresponding patterns with commas. The compiler
expands the rows into nested matches. This example covers all four pairs
of Boolean constructors.

```ouro
import "std/types.ouro";

def both (a b : Bool) : Bool :=
  match a, b with
  | True, True => True
  | True, False => False
  | False, True => False
  | False, False => False
  end;
```

See [`multimatch.ouro`](../samples/examples/multimatch.ouro) for a recursive
case and a three-subject match. A field wildcard `_` ignores one field.
A named field is in scope only in that row's result. Each subject uses the enclosing scope.
Matches with several subjects do not support grouped alternatives or a catch-all row.
Each row must cover every subject. Repeating the same sequence of constructors
is an error, even when the fields have different names. A branchless match
eliminates a single subject of a known empty inductive type.

### Destructuring and conditionals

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

### Omitting marked type parameters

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

For a `fix` with value parameters, lowering selects the first parameter
whose type is not a universe. Put the input you will match on first, after
any leading type parameters. Here `n` is the structural input and `k` is
a strict subterm of `S k`. The call `add k m` decreases that input.
Replacing it with `add n m` fails because `n` is unchanged. Decreasing
only the second argument would also fail.

Supply the recursive function's declared arguments at each recursive call.
The checker rejects a recursive function that escapes as a value. See the
[structural recursion rules](kernel_design.md#inductives-cases-and-structural-recursion)
for nested fixpoints. General recursion is unsupported.

## Universes, axioms, and holes

`Type` and `Type0` name the same universe. Ordinary types such as `Nat`
inhabit it. Each universe inhabits the next one, so `Type` has type
`Type1`. The universe level of a function type is the greater of the
levels of its domain and result type. For example, `Nat -> Nat` inhabits
`Type` and `(A : Type) -> A -> A` inhabits `Type1`.
[Cumulativity](kernel_design.md#conversion-and-cumulativity) lets you use
`Nat` where `Type1` is expected, since `Nat` has type `Type`.

An `axiom` is an explicit assumption. It gives a name a checked type
without supplying an implementation.

```ouro
axiom externalValue : Nat;
```

To request a goal during development, use a hole in expression position.
Write `_` for an anonymous hole or `?name` for a named one. This example
deliberately fails checking.

```ouro
def pending : Nat := ?result;
```

The expected type of `?result` is `Nat`. Replace it with a term of that
type, such as `Z`, to finish the definition. The frontend can report a
goal, but the checker rejects unresolved holes. See the
[named-hole example](../samples/tutorial/04_holes.ouro).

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

An extern has exactly five quoted fields in this order.

| Field | Example | Meaning |
| --- | --- | --- |
| Target | `"windows-x86_64"` | Checked target platform |
| Calling convention | `"win64"` | Ordinary Win64 calls or the experimental `"win64-binary64"` convention below |
| Library | `"kernel32.dll"` | DLL that exports the symbol |
| Symbol | `"GetCurrentProcessId"` | Name to import |
| GC policy | `"maygc"` | `"maygc"` or `"nogc"` |

The parser preserves unknown field values for declaration diagnostics.
Missing or extra fields, unquoted metadata, and a missing final `;` are
parse errors. Variadic extern syntax is unsupported.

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
`ouro.maybe`, `ouro.pair`, `ouro.range-bound`, and `ouro.range`.

The bound role requires a zero-parameter, zero-index inductive with two nullary
constructors. The range role requires a zero-parameter, zero-index inductive
with one constructor of type `Nat -> Nat -> Nat -> RangeBound -> Range`. Its `Nat` and
bound fields must use the registered nominal families.

Parsing retains unknown keys for checker diagnostics. Exactly one quoted key and a
final `;` are required; a type signature or expression body is not part of this
annotation. `representation` is a reserved keyword, and the target remains a
reference for facts and lint.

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

An unsigned integer literal defaults to `Nat` when no machine type is expected.
The `ouro.nat` representation selects the family for integer and character
literals, including the `Nat` input of a machine literal. A module without
that role can use a single family with a nullary zero and unary successor.
If several families have those arities, exactly one must have constructors
of types `N` and `N -> N` for its own family `N`. Assign the representation
explicitly when two families match or a type alias hides the successor domain.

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
remains an identifier under the existing identifier grammar. Typed numeric
suffixes are unsupported.

For native code, import [numeric types](../runtime/numeric_types.ouro).
An annotated definition, a typed `let` or a known parameter type can supply
the machine type. For example, a file in the repository root can define

```ouro
import "runtime/numeric_types.ouro";

def count : U16 := 500;
def temperature : I8 := -25;
def gravity : F32 := 9.81;
def pi : F64 := 3.141592653589793;
def mask : U32 := 0xFF00FF;
def difference (a b : I64) : I64 := i64_sub a b;
def small_count (n : Nat) : Maybe U16 := u16_from_nat n;
```

An integer literal must fit the expected type. For example, `256` for
`U8` and `-129` for `I8` fail during compilation. The minus sign must
touch the first digit. Fractions require a decimal digit on both sides
of the point and an expected `F32` or `F64`. The conversion rounds directly
to the target width, with ties to even. It preserves negative zero and
rejects overflow and more than 1075 fractional digits. Exponent notation
is unsupported.

For computed inputs, `u16_from_nat` returns `Nothing` above 65535.
`i64_sub` wraps on overflow. Use `i64_sub_checked` for a `Maybe I64` result.
See [machine words](architecture.md#machine-words) for the supported
operations and calling conventions.

### Arithmetic and comparisons

```ouro
import "runtime/operators.ouro", "std/natx.ouro";

def area (width height : U32) : U32 := width * height;
def gravity : F32 := 9.81 * 2.0;
def divide (x y : I16) : Maybe I16 := x / y;
def fits (x : U32) : Bool := x <= 255;
def total (n : Nat) : Nat := n * (n + 1) / 2;
```

Function application binds first. The next groups, from tighter to looser,
are `* / %`, then `+ -`, then `< > <= >= ==`, then `&&`, then `||`.
All bind more tightly than `|>` and `??`. Arithmetic and logical operators
associate to the left. Comparisons return `Bool` and cannot be chained.
Write `a < b && b < c` for a pair of tests. Write `x - 1` or `x-1` for subtraction.
In `f -1`, the negative literal is an argument to `f`.

Both sides of `&&` and `||` must typecheck as `Bool`. Evaluation starts
on the left. `False && rhs` returns `False` and `True || rhs` returns `True`
without evaluating `rhs`.

Arithmetic and comparison operands must have the same numeric type. A result annotation or a
typed operand can supply the type of a literal. For a comparison of two
machine literals, annotate one operand, as in `(1 : U8) < 2`. There are
no implicit conversions between widths, signedness or floating-point types.

* With [the machine operators](../runtime/operators.ouro), integer
  `+`, `-` and `*` wrap to the declared width. Integer `/` and `%`
  return `Maybe`. Zero divisors and the signed minimum divided by `-1`
  give `Nothing` for both operations. Signed division truncates toward zero.
* `F32` and `F64` support `+ - * /` and the comparisons. A comparison
  involving NaN gives `False`, including `<=` and `>=`. There is no floating
  remainder operator.
* For `Nat`, the operators use ordinary visible definitions.
  [The prelude](../std/prelude.ouro) supplies `add`, `sub` and `mul`.
  [Nat helpers](../std/natx.ouro) also supply `div_nat`, `mod_nat`,
  `ltb_nat`, `leb_nat` and `eq_nat`. Subtraction stops at zero.
  For a zero divisor, the quotient is zero and the remainder is the dividend.

### Ranges and loops

With the nominal `Nat`, `NatRangeBound`, and `NatRange` representations from
`std/range.ouro`, `0..10` constructs an exclusive range and `0..=10` an
inclusive range. The two endpoints must be `Nat` literals in this syntax;
variables and explicit step magnitudes use `nat_range_exclusive`,
`nat_range_inclusive`, and `nat_range_by`. Both literal forms construct a
step-one `NatRange`, including descending or equal endpoints.

Whitespace may surround the separator; `..=` is one token. A missing endpoint, a nonliteral
endpoint, or a chained separator is rejected. The compiler resolves the
registered nominal roles and ordinary constructor types, so same-spelled
unregistered declarations cannot receive a range literal. See
[finite Nat ranges](practical_stdlib.md#finite-nat-ranges) for iteration and
bounded collection.

A `for` expression accepts computed `Nat` endpoints. It returns the final
accumulator. The body supplies the next value of the same type.

```ouro
import "std/natx.ouro";

def sum (n : Nat) : Nat :=
    for i in 0..n with total := 0 do total + i end;

def digits (first last : Nat) : Nat :=
    for i in first..=last with value := 0 do value * 10 + i end;
```

`sum 10` is `45`. `digits 3 1` is `321`. The step is one toward the
second endpoint. Equal endpoints perform zero iterations with `..` and
one with `..=`. The two binder names must differ. Their scope is the body
only. `for` starts a loop when followed by an identifier and `in`.
The expression requires the registered `Nat` family. It does not construct
an intermediate list or require a `NatRange` value.

### Characters, strings, and bytes

String search uses byte offsets, including bytes after an embedded NUL.
For example, `str_index "a\u{0}b" "b"` returns `Just 2` and
`str_contains "a\u{0}b" "b"` returns `True`. The empty pattern matches at
offset zero. Prefix, suffix, split, token and replacement operations also
use the full byte length. Older C hosts could stop at the first NUL.
To search just that prefix, slice the string at its first NUL before searching.

| Spelling | Type | Value |
| --- | --- | --- |
| `'€'` | `Nat` | One Unicode scalar value, 8364 |
| `"€"` | `String` | Three UTF-8 bytes |
| `"\n"` | `String` | One LF byte |
| `r#"\n"#` | `String` | A backslash followed by `n` |
| `b"\x00\xFF"` | `List Nat` | Two elements, 0 and 255 |

Character literals use single quotes and contain exactly one Unicode scalar.
Several scalars can form a single visible character, so a grapheme cluster
can be too long for a character literal.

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

With LF line endings, this value is the same as `"first\n  second"`.

```ouro
def lines : String := """
  first
    second
  """;
```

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

### Interpolated strings

Write `f"...{name}..."` to insert a value into a string. Import
`std/string_prims.ouro` for the String operations.

```ouro
def build_summary (files : Nat) (target : String) (cached : Bool) : String :=
    f"{target} files={files} cached={cached}";
```

`build_summary 12 "win64" True` returns `"win64 files=12 cached=true"`.
Write one identifier directly between the braces. The compiler resolves
it in the current scope and checks its type. A `String` field contributes
its contents, `Nat` uses decimal digits, and `Bool` uses `true` or
`false`. Plain aliases of these types work as well. Bind an expression
to a local name before interpolating it. Other field types produce a
compile error.

Use `{{` and `}}` for literal braces. Ordinary string escapes also work.
The prefix must touch the opening quote. In `f "text"`, `f` is a function
applied to the ordinary string `"text"`.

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

A local type ascription can supply the missing element type. For example,
`let items := ([] : List Nat) in items` fixes the type before checking
the body. The compiler checks the ascription even if the body ignores
`items`.

Untyped `[]` and ambiguous list literals still require context. If the first
element has no inferable type, annotate the literal or binding; later elements
do not resolve it.
Inference uses a bounded first-element hint. A free local type name
shadowed by a later binding also needs an explicit `List A`
annotation so the earlier type is not rebound under the later name.
Heterogeneous lists are rejected.

A nonempty list may end with a comma; `[]` remains the empty spelling. List
literals lower to the standard `Nil` and `Cons` constructors, and the compiler
checks every element against the selected type. For colliding `List` declarations,
the literal context follows the family registered as `ouro.list`. An unrelated
same-spelled family needs its explicit `Nil` and `Cons` constructors, and its values retain their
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
constructing the `Cons` spine. It builds one `Cons` per prefix value
and reuses the tail list. A spread with no prefix returns the tail directly.
A spread must be the sole final tail inside `[...]`. One comma before `]`
is optional. Nonfinal, multiple, or doubled-comma spreads are syntax errors. See
[Ergonomic syntax](language/ergonomic_syntax.md#list-spreads) for the
lowering boundary.

## Records

The compiler expands a record into a single-constructor inductive type and
accessors. A literal supplies every field. An update starts from a value
and supplies only the fields to change.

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
`Point_x`, `Point_y`, and so on. A record may declare its constructor once.
Generated constructors and accessors belong to the declaring module. Two
modules can each declare `State` with a field `x` and export `A.State_x`
and `B.State_x` through their respective import aliases.
Record literals require a known record type,
and every field must appear exactly once. A bare field name such as `x` means
`x := x`; the value resolves in the ordinary lexical scope. Punned and explicit
fields may be mixed, with comments and a trailing comma. Field order in the
source does not change the constructor's declared field order. Unknown,
duplicate, and missing fields remain errors; an unbound punned value is a
compiler error.

### Selecting fields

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
when available.

When a plain import re-exports `State` and another reachable module declares a
second `State`, record sugar can report `OURO-REC-003` for the bare type even
if a selector hides the second declaration. Import the declaring module
directly with an alias and annotate the literal as `A.State`. Explicit
constructor and accessor calls follow ordinary name resolution.

Without an alias, record sugar retains the existing short
name when unambiguous. If a local binder or explicit use has the same short
name, the compiler attaches an internal record-owner reference to the generated
constructor or accessor. The ordinary `preprocess_records` text-only helper
rejects an expansion that requires this metadata; compile through the checked
source or unit entry point instead.

### Updating fields

`{ origin with x := S Z }` creates a new `Point`, copying every unchanged field.
The expected annotation supplies the nominal record type and the compiler checks
both the base and changed field values against it. Multiple changed fields are
bound in source order; constructor arguments follow declaration order. An
unknown or repeated field is rejected.

A path such as `{ user with address.city := next_city, address.zip := next_zip }` updates
fields inside a nominal record field. Sibling paths are allowed; repeated paths
and a path paired with its ancestor are rejected. The base and changed values
are bound once in source order, while reconstructed constructor fields follow
declaration order.

A typed local binding, a record-valued field, or an explicit
literal ascription such as `({ x := Z, y := Z } : Point)` supplies the expected
nominal type for its own value. That type does not flow into unrelated function
arguments. Updates without a known nominal result type and dependent record
fields remain unsupported.

### Imported field types

For an imported record, a changed field with a single-name type gets its
temporary annotation from the record declaration's import scope. This includes
a type declared there, a unique plain import, a selected local rename, and an
original member qualified by that file's own alias. A same-spelled alias or
type in the updating file cannot change the annotation. The generated name is
limited to that field annotation; it does not expose a hidden constructor,
accessor, or type name to source code.

Each nested record field is resolved against its declaring record's owner, and
reconstruction still requires the necessary record members to be visible to the
updating file. Compound and dependent field types remain unsupported for generated
imported annotations. Nested paths through a type alias that reduces to a record
still need a direct nominal record field type. An ambiguous or hidden owner binding is rejected.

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

Application binds more tightly than `|>`, which binds more tightly than
`??`. For example, `items |> length Nat` means `length Nat items`.
Use parentheses when piping a fallback result, as in
`(maybeItems ?? []) |> length Nat` for `maybeItems : Maybe (List Nat)`.
See the [combined example](../samples/examples/language_ergonomics_core.ouro).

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

The `echo` body uses the same bind as
`io_bind String Unit readLine (fun (line : String) => println line)`.
The first type argument names the payload read by the action. The second
names the payload returned by the rest of the block.

| Statement | Meaning when running the block |
| --- | --- |
| `let action := readLine;` | Bind the action itself. It remains deferred. |
| `let! line := readLine;` | Run the action and bind its `String` result. |
| `println line;` | Run the action, discard its result, and continue. |
| `io_pure Nat 1` | Finish with an action returning `1`. |

A pure binding requires a semicolon and a following statement. Its name
scopes over the remaining statements and is absent from its own value.
The final statement supplies the block's result. For `IO A`, use an
action of type `IO A`. Use `let!` only inside `do`. The parser recognizes
the older `<-` spelling, but the strict project profile rejects it.

Use `match!` to run an action once and match its result. For example,
`report_env` prints the value of an environment variable or `unset` if
the variable is absent.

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

The experimental forms `effect`, `perform`, and `handle` support a restricted
one-shot rewrite. A handler can supply a value to a matching operation
using a direct continuation call. See [Experimental handlers](effects_design.md#experimental-handlers)
for a complete example and the limits of this rewrite.

## Comments and declarations

Line comments start with `--` and extend to the end of the line.

```ouro
-- A normal comment.
-- @entry main
```

`-- @entry` marks a root for repository analyzers. The term's type stays
the same.

Use `;` at the end of top-level declarations. It is optional after a
definition, axiom, inductive, effect, or import without a trailing comma. A
grouped import with a trailing comma requires `;`. Separate inductive
constructor arms with `|`.

## Current limits

Unrestricted recursion, general implicit arguments, and type classes are
outside this surface. See the [design goals](design.md#language-direction)
for the direction of the language and the
[pre-1.0 compatibility policy](stability.md#experimental-areas) when
upgrading existing code.
