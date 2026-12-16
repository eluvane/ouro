# Ouro shorthand and type inference

Choose a shorthand below to see how it expands and when an explicit type
is required. The [syntax reference](../syntax.md) defines the underlying
forms. Examples assume the referenced names are in scope. In expansion
pairs, `==` separates equivalent terms. Read the two sides separately.

| Task | Shorthand | Fallback |
| --- | --- | --- |
| Call a function value | [Positional arguments](#positional-parenthesized-calls) and an optional [trailing lambda](#trailing-lambda-calls) | Annotate a callback parameter with `fun (x : T) => …` in the argument list. |
| Reorder arguments | [Named calls](#named-calls-and-public-labels) | Use declaration order for a local function or a dependent parameter list. |
| Omit leading type arguments | [Marked constructors](#marked-constructor-parameters) or [marked definitions](#marked-definition-parameters) | Supply the type arguments explicitly. |
| Bind intermediate values | [Local helpers](#typed-local-helper-declarations), [`where`](#helpers-after-an-expression), or [`let { … }`](#pure-expression-blocks) | Annotate the helper result or the binding. |
| Handle a fallible value | [`let?`](#typed-fallible-blocks) for propagation or [`??`](#maybe-fallback-operator) for a `Maybe` default | State the payload type or match the constructors directly. |

## Grouped imports

Both examples import the same two modules from a file at the repository
root. The multiline example includes a final comma.

```ouro
import "std/io.ouro", "std/string.ouro";
```

```ouro
import
  "std/io.ouro", -- console
  "std/string.ouro",
;
```

A group requires at least one quoted path. Subsequent paths are separated by
commas. A trailing comma is allowed only before the terminating semicolon,
ignoring whitespace and line comments. The historical optional semicolon
remains accepted when there is no trailing comma.

The parser expands `import "a.ouro", "b.ouro";` into two `DImport` nodes
in source order.

```ouro
import "a.ouro";
import "b.ouro";
```

The parser keeps each path's interned identity and retains duplicate
declarations. Dependency collection then loads each canonical path once and
checks cycles across all operands. The group shares the same scope and export
rules as individual imports.

Aliases bind the directly imported source unit. Qualification is resolved by
the compiler before the complete import closure is checked. Aliases remain on
separate single-path declarations:

```ouro
import "a.ouro" as A;
import "b.ouro", "c.ouro";
```

Each of these lines is a separate invalid input.

```ouro
import;
import "a.ouro",,
import "a.ouro", unquoted;
import "a.ouro",                 -- EOF after a comma
import "a.ouro" as A, "b.ouro";
import "a.ouro" as A,;
```

The alias preprocessor rejects a comma after `as A` with `OURO-IMP-001`,
even across a comment. This prevents alias removal from turning a mixed
declaration into a plain group. The declaration parser handles plain groups.
An alias selects direct declarations of its file. Import a transitive
dependency directly to qualify its names. See
[module syntax](../syntax.md#modules-and-imports) for collisions, private
declarations, exposing clauses, and scoped opens.

Dependency scanning distinguishes missing paths from malformed quoted
strings. The direct parser reports a position through `PErr`. The
[parser laws](../../tests/language_ergonomics/parser_laws.ouro) cover
positions for malformed groups. Editor diagnostic ranges require separate
verification.

## Positional parenthesized calls

```ouro
f(a, b)
f(
  a, -- first argument
  b,
)
```

A nonempty argument group after a callee expression lowers left-to-right to
ordinary application:

```text
f(a, b, c,) == ((f a) b) c
f(a,)       == f a
f(a)(b)     == (f a) b
x |> f(a,)  == (f a) x
```

The callee can be any expression of function type, including a local or
higher-order value. The call uses ordinary name resolution and
dependent-function checking.
Unmarked constructors and definitions take explicit type arguments. For
example, [`map`](../../std/prelude.ouro) accepts
`map(Nat, String, f, xs)` when `f : Nat -> String` and `xs : List Nat`.
Inference applies to [marked constructor parameters](#marked-constructor-parameters)
and [marked definition parameters](#marked-definition-parameters).

Existing `f (a)` and `f (a : T)` retain their meanings. Whitespace before the
opening parenthesis is not significant. Argument ascriptions are supported:
`f(a : A, b : B)` lowers to `f (a : A) (b : B)` through `EAscribe`.
Parentheses that are not in application position remain ordinary grouping;
`(a, b)` does not become a tuple.

The parser rejects these forms.

```ouro
f()               -- no implicit Unit argument
f(, a)            -- missing first argument
f(a,, b)          -- missing middle argument
f(host = value)   -- `=` is not a named-argument marker
```

A positional call can supply fewer arguments when the context accepts the
resulting function. A non-function callee, a wrong argument type, or an
unresolved hole still fails checking. The form `f(a b)` passes one argument.
Arguments follow the same evaluation order and binder rules as ordinary
application.

## Trailing lambda calls

After a nonempty positional call group, `{ name -> body }` supplies one
callback argument. The expected function type supplies the parameter type,
as for a short `fun` lambda.

```ouro
def with_value (value : Nat) (callback : Nat -> Nat) : Nat := callback value;
def next : Nat := with_value(2) { value -> S value };
```

The call expands to `with_value 2 (fun value => S value)`. The callback
body is a single expression and runs when the callee applies the callback.
It can contain local bindings, record literals, and updates. A callback
result type alone may leave a record update without a nominal context.
Bind the update with a type, for example
`let changed : Point := { point with x := value } in changed`.

The braces and `->` are required. The parser rejects `f() { x -> x }`,
`f { x -> x }`, `f(a) { x y -> body }`, and a trailing block after a
named call. Use an ordinary lambda argument for a callback that needs
multiple parameters or an explicit parameter type.

## Named calls and public labels

A top-level definition can give a parameter a public call label distinct from
its internal binder. In the definition below, callers use `front` and the
body uses `first`. The `=>` in a typed binder group is contextual. Ordinary
identifiers, including `as`, keep their meaning.

```ouro
def choose (front => first : Nat) (back : Nat) : Nat := first;

def reordered : Nat := choose(back := 2, front := 1);
def shorthand : Nat := let front : Nat := 1 in choose(front :=, back := 2);
```

`front :=` is shorthand for `front := front` in the caller's lexical scope.
Unlabeled parameters use their binder spelling as the public label. A named
call may start with positional arguments, followed by labeled arguments in any
order. It must supply every declared parameter exactly once. The compiler
rejects missing, duplicate, unknown, or ambiguous labels and positional
arguments after a named argument. Ordinary positional full and partial calls
retain their meaning, including for definitions with public labels or marked
type parameters.

Named calls require a direct, resolved top-level definition with no marked
parameters. The type of each declared parameter must be independent of
earlier parameters. For `def id (A : Type) (x : A) : A := x;`, the type
of `x` depends on `A`, so use `id(Nat, Z)`. A result type may still depend
on a parameter. If the definition returns a function, call that function
positionally after supplying the declared parameters.

Use positional calls for local or higher-order callees and ambiguous
parameter types. Declaration-site defaults are unsupported. A call label
does not introduce a binding in the value expression. A local value
shadowing a definition does not inherit its labels. Qualifying a definition
through a module alias leaves the labels unchanged.

The compiler binds the argument expressions once in source order, then
applies the function in declaration order. For `reordered` above, the
expansion has this shape, with fresh local names.

```ouro
let supplied_back : Nat := 2 in
let supplied_front : Nat := 1 in
choose supplied_front supplied_back
```

The checker verifies every argument and the result.

Quality analysis reads only argument values as expressions. Shed retains
known-callee effect and checked-result obligations for named calls while
using unknown positional facts for argument-specific proofs; exact
argument-position precision requires declaration metadata in that analyzer.

## Typed local helper declarations

```ouro
let double (x : Nat) := add x x in
  double value

let identity (A : Type) (x : A) : A := x in
  identity Nat value
```

A parameterized local binding requires typed parameters. Its result type may
be omitted when the checker can infer it from the helper value. It uses the
existing declaration telescope grammar, including grouped binders such as
`(x y : Nat)`. An explicitly annotated helper desugars as:

```text
let f (x : A) (y : B x) : C x y := value in body
==
let f : (x : A) -> (y : B x) -> C x y :=
  fun (x : A) (y : B x) => value
in body
```

Without a result annotation, `let f (x : A) := value in body` desugars to
`let f := fun (x : A) => value in body`. The existing local-binding inference
must infer the complete function type from the typed lambda. A body whose type
cannot be inferred still needs an annotation.

The parser uses `mk_pi_chain` for annotated helpers and
`mk_typed_lam_chain` for both forms, then constructs an ordinary `ELet`.
Earlier parameters scope over later parameter types, the optional result type,
and the helper value. Parameters do not escape into `body`.
The helper name scopes over `body`, not its own value. An identically spelled
outer binding remains available in that value, exactly as with ordinary `let`.
Recursion still requires explicit `fix` and the existing structural checks.

These examples fail parsing or checking.

```ouro
let f x : Nat := x in f value
let f (x : Nat) := fun y => y in f value
let f (hidden : Nat) := hidden in hidden
```

The first lacks a parameter annotation. The second has a nested lambda
with no expected function type. The third uses an out-of-scope parameter.
For the second, `let f (x : Nat) : Nat -> Nat := fun y => y in f value`
gives the nested lambda an expected type.

## Helpers after an expression

```ouro
def double_one : Nat :=
  double one where
    let one : Nat := 1;
    let double (value : Nat) : Nat := add value value;
  end;
```

`expression where let ...; end` places local helpers after their main expression.
The block requires at least one ordinary `let` binding and a semicolon after
every initializer, including the last. Comments and line breaks are allowed.
Typed parameters, grouped binders, and inferred helper results use the same
rules as the local helper declarations above.

The block lowers to sequential lets in source order. The body of
`double_one` above expands to the following expression.

```ouro
let one : Nat := 1 in
let double (value : Nat) : Nat := add value value in
double one
```

Every helper is visible in the main expression. An initializer sees only
earlier helpers and outer bindings. The helper's parameters stay within
that helper. Use explicit `fix` for recursion. The block provides no
implicit or mutual recursion and creates no named-call metadata.

The postfix applies to the complete expression, including pipes and `??`.
For example, `one |> double where … end` puts both helper names in scope
over the pipe. An ordinary lambda still extends to the right.

Parentheses select the whole lambda, or one argument of a larger call.
The final body of an ordinary `let`, scoped `open`, or `do` statement follows
its existing right-extending grammar. Delimited match, handler, and fallible
blocks can take an outer `where` after their closing delimiter. The `where`
owned by record and effect declarations retains its meaning.

This form uses `ELet` and typed `ELam`/`EPi` nodes and the existing checker.
It does not sequence IO or change effect handling. The spanned parser keeps
real ranges for the main expression and each initializer; the outer range
covers the complete `where` expression, without assigning invented positions
to the reordered lets.

Missing bindings, semicolons, or `end`, untyped helper parameters, `let!`,
later-helper references in initializers, and escaping helper or parameter names
are rejected by the existing parser or checker.

## Expected types in short lambdas

The existing `fun x => body` and `fun x y => body` forms use an expected
function type when one is available, for example from a definition, an
annotated local value, or a typed function argument. Lowering also uses each
known parameter type inside the body, so a callback through an unannotated
parameter can retain the type needed by a nested callback or parameterized
match:

```ouro
let apply : ((Nat -> List Nat) -> List Nat) -> List Nat :=
  fun consume => consume (fun value => [value])
in apply (fun (callback : Nat -> List Nat) => callback 0)
```

The checker still validates the complete function and every application.
For dependent function types, the expected codomain follows the lambda's
actual binder name. If renaming could capture another binder, or a domain
contains a hole, an unresolved name, or a shadowed local type name, lowering
does not use that hint; annotate the relevant lambda parameter. An
unannotated lambda without an expected function type still needs an
annotation. Parameterized local helpers still require typed parameters.

## Marked constructor parameters

An inductive family may mark a **leading** prefix of its universe parameters:

```ouro
inductive Box {A : Type} : Type :=
  | MkBox : A -> Box A;

def value : Box Nat := MkBox Z;
def explicit : Box Nat := MkBox Nat Z;
```

The `{A : Type}` group is an opt-in declaration marker. It binds `A` just
like an ordinary parameter and is retained as metadata through parsing and
constructor lookup. Several leading groups may be marked; later ordinary
`(B : Type)` parameters remain explicit. Marked groups must precede all
ordinary parameters and have universe level zero (`Type` or `Type0`). Indexed families
cannot use the marker in this first slice.

With an expected result, the omitted prefix is inserted when that result
is a direct application of the constructor's own family with every family
parameter supplied, and the source supplies exactly the remaining family
parameters and constructor fields. For example, `MkBox Z` at expected
`Box Nat` becomes the ordinary checked call `MkBox Nat Z`.

Without an expected result, a saturated `MkBox Z` can also infer `A` from
the type of `Z`, including in an unannotated local binding. The compiler
uses this narrower rule under three conditions.

1. All family parameters are marked and the constructor has at least one
   field.
2. The first value has a known type in `Type0`. It cannot borrow a hint
   from a later field. Annotate the value or supply the constructor
   parameters when its type is unknown.
3. Each marked parameter occurs directly as the type of a field with a
   usable value-type hint. A field of type `A` can supply `A`. A field of
   type `List A` cannot. Repeated direct fields must give the same finite
   structural hint.

Bound type names must have a known `Type0`
kind in scope; inductive applications and function types need a known `Type0`
shape. Holes, escaped or shadowed names, incomplete hints, and exhausted
scans provide no hint. A type-valued first argument is kept as an explicit
partial call.

A constructor with both marked and ordinary parameters, or with no fields,
can omit its marked parameters only when an expected result type supplies
them. Constructors of indexed families require explicit parameters.

Both paths insert ordinary constructor applications, and the compiler checker
checks the result and every argument. Explicit full and partial calls remain
valid. Local binders shadow global constructor names. This does not infer
parameters of ordinary definitions, search for instances, or solve arbitrary
type equations. Annotate the result or supply constructor parameters when
the bounded hints are unavailable.

## Marked definition parameters

A definition may opt in by marking a leading prefix of its source parameters:

```ouro
def apply {A : Type} {B : Type} (f : A -> B) (x : A) : B := f x;
def example : Nat := apply (fun (n : Nat) => n) Z;
def explicit : Nat := apply Nat Nat (fun (n : Nat) => n) Z;
```

Only leading `{A : Type}` groups are marked. Their domains must be `Type0`;
ordinary `(A : Type)` parameters stay explicit. The compiler stores both the
marked count and the number of declared parameter binders, so a function type
returned by the definition does not become another inferred source argument.

For an omitted prefix, the call must supply exactly the remaining declared
arguments. A known, non-universe type for its first value is required even
when an expected result exists; this keeps an explicit partial call such as
`apply Nat Nat` explicit. A definition with no remaining source arguments may
instead use a known expected result. Later argument types and the expected
result can contribute constraints for the marked parameters. For example,
the following definition has no ordinary parameters. The expected
`List Nat` in `empty_numbers` supplies `Nat` for `A`.

```ouro
def empty_list {A : Type} : List A := Nil A;
def empty_numbers : List Nat := empty_list;
```

The bounded matcher recognizes direct marked type variables, known inductive
or constant heads, their applications, and nondependent function types.
For example, a callback of type `Nat -> Bool` and a `List Nat` argument can
determine `A = Nat` and `B = Bool` in a marked map-like definition. Different
names for callback binders agree when they bind the same occurrences.
In a constructor branch, a field can supply a value hint from the constructor's
declared field type, using the subject's known parameters and earlier fields.
Dependent callback templates, unknown or shadowed hints, holes, conflicting
constraints, and partially supplied value arguments need explicit type
arguments or an annotation. Unmarked definitions use explicit type
parameters. An unknown name cannot determine a type parameter.

When a nested marked call determines all its type parameters from the arguments,
lowering reuses the call if the enclosing argument type agrees with its result.
Context-dependent arguments still receive their expected type.

Lowering inserts ordinary applications in source argument order. The compiler
checker validates the resulting function call and every source argument;
source values occur once in the emitted term. Existing explicit full and
partial calls remain valid. The standard definitions and constructors that
still use ordinary `(A : Type)` declarations retain explicit arguments.

## Pure expression blocks

```ouro
let {
  let base : Nat := value;
  let double (x : Nat) := add x x;
  double base
}
```

The contextual `let {` opener begins an expression block. The block has zero
or more semicolon-terminated local bindings and one mandatory final expression
without a trailing semicolon. The bindings use the ordinary local `let` grammar,
including optional annotations and typed helper parameters. Each binding scopes
over the following bindings and final expression, but not over its own value.
The example lowers to:

```ouro
let base : Nat := value in
let double (x : Nat) := add x x in
double base
```

The parser constructs nested `ELet` nodes; it does not introduce an AST or
checker form. The final expression may itself be a nested block or an ordinary
`let ... in` expression. Values and final expressions keep their usual typing
rules, including when their type is `IO A`. A block does not sequence actions:
standalone expression statements and `let!` are not accepted. Use `do` for
effectful sequencing. Empty blocks, missing final expressions, and a final
semicolon are rejected. Unresolved holes retain their ordinary rejection.

The opener is distinguished from record braces by the preceding `let`.
Ordinary record syntax and existing identifiers such as `block`, `result`,
and `maybe` keep their meanings. Comments and multiline layout are allowed
between tokens. Record literals inside a block still need the same supported
type context as record literals elsewhere.

## Checked destructuring lets

```ouro
def first_number (pair : Pair Nat Nat) : Nat :=
  let (MkPair left _) := pair in left;
```

The equivalent match is `match pair with | MkPair left _ => left end`.
The constructor application `MkPair Nat Nat Z Z` supplies the two type
parameters explicitly. The pattern binds only the two fields.

The pattern is one constructor with flat field names or `_` wildcards, enclosed
in parentheses. It is accepted only when the existing checked `match` for that
single branch is exhaustive. The parser constructs `EMatch` with one `EBranch`;
the compiler checker verifies the subject family, field arity, indices, branch
type, and completeness. A lone `Just` pattern for `Maybe A` is incomplete and
is rejected. Repeated field names are rejected by the parser.

The subject occupies the single match scrutinee and is evaluated once. Field
names scope over the expression after `in`, or the rest of the block after `;`;
they are unavailable in the subject and after the expression. Blocks retain
their mandatory final expression and cannot sequence standalone actions.

The existing bidirectional elaborator obtains family parameters from the
checked subject and infers an unannotated match result from a constructor
branch when that result does not depend on constructor fields. A fully
applied constructor such as `MkPair Nat Nat Z Z` can be used directly.
If the result remains ambiguous, put the destructuring body in an expected
context, such as an explicitly typed definition or
`let selected : Nat := let (MkPair left right) := pair in left in selected`.
Nested patterns, alternatives, guards, and a partial-match fallback are not
provided by this form.

## List literal trailing commas

```text
[x, y,] == [x, y]
[x,]    == [x]
```

After at least one element, a comma immediately before `]` is accepted,
including across whitespace and line comments. The parser builds the same
`EList` elements in the same order. `[,]`, `[x,,]`, and a missing `]` remain
parse errors. Empty lists keep the spelling `[]` and still need an expected
`List A` type.

## List spreads

```text
[first, second, ..rest]  ==  Cons A first (Cons A second rest)
[..rest,]                ==  rest
```

The only spread marker is `..` before one final list tail. The parser makes
an `EListSpread` rather than inserting a call to a user-defined `append`.
Lowering requires the registered nominal `List A` constructor family and
checks every prefix value and the tail at that exact type. When no expected
type is present, a complete type hint from the tail may establish `List A`.
Each prefix value and the tail receive a fresh typed local binding in source
order; fresh IDs exceed the source tree and lowered terms, including IDs in
direct AST inputs. The resulting constructor spine reuses the original tail.
No spread is accepted outside list brackets, and extra elements after the
tail, a second spread, or a second trailing comma are rejected.

## Record field punning

```ouro
{ x, y := next }  -- the x field uses the variable x
```

A record literal still needs a known nominal record type. A bare field name
uses the value with that name in the enclosing lexical scope; it does not
introduce a binder. The record preprocessor expands it to the same constructor
argument as `x := x`, preserving declaration field order. Missing, duplicate,
and unknown fields remain errors.

## Record field destructuring

```ouro
record Point : Type where
  x : Nat;
  y : Nat;
end;

def horizontal (point : Point) : Nat :=
  let { x } : Point := point in x;
```

This local expression form selects distinct fields of a directly named local
nominal record. The annotated subject is evaluated once, then checked accessors
read the selected fields before their names enter the body scope. The selected
names may shadow outer bindings. Unknown and duplicate fields, missing type
context, and a subject of the wrong record type are errors. An `in` body is
required; imported records, renaming, and block-statement destructuring are
outside this form. See [Records](../syntax.md#records) for the full syntax
boundary.

## Functional record update

```ouro
{ person with age := next_age, active := True }
```

With a known nominal result type, update checks the base as that record type,
binds it once, then binds changed values in source order. It constructs the new
record in declaration field order, reading omitted fields from the bound base.
Unknown and repeated fields are errors. A bare update name without `:=` is not
an assignment.

Paths through nominal record fields, such as
`{ person with address.city := next_city, address.zip := next_zip }`, rebuild
each affected nested record. Sibling paths are accepted; exact duplicates and
ancestor/descendant overlaps are errors. Changed right-hand sides are bound
once in source order.

A typed local binding, record-valued field, or explicit
literal ascription `({ city := next_city, zip := saved_zip } : Address)` supplies a nominal
expected type for that value. It does not infer a type for arbitrary call
arguments. Updates without nominal context and dependent record fields remain
unsupported.
For an imported record, the [field's declaring module](../syntax.md#imported-field-types)
determines the type annotation used during reconstruction.

## Typed fallible blocks

Use a fallible block to stop at the first failure of a pure computation.
This example uses the standard `Either` and `Nat` declarations.

```ouro
import "std/types.ouro";

def advance (input : Either Bool Nat) : Either Bool Nat :=
  let? (Left, Right) : Either Bool Nat do
    let value : Nat := input?;
    S value
  end;
```

The body expands to a match. The failure keeps its original payload.
The success branch applies `S` before wrapping the result.

```ouro
match input with
| Left error => Left Bool Nat error
| Right value => Right Bool Nat (S value)
end
```

`let?` is contextual syntax after `let`; `result` and `maybe` remain ordinary
identifiers. The header gives the whole result type and names its failure and
success constructors **in that order**. The type must be a direct application
of a checked two-constructor inductive family.

A Result-shaped family has `E` and `A` parameters, with one-argument failure and
success constructors; a Maybe-shaped family has an `A` parameter, a nullary failure constructor,
and a one-argument success constructor. The header's order defines the roles;
the names are resolved as actual constructors, even when a local term binder
uses the same spelling. The declared order and constructor spelling do not
choose the roles. The checker validates their complete types and every
expanded branch. Standard-library `Either E A`
and `Maybe A` have these shapes; a separate `Result` type is not required.

| Form | On success | On failure |
| --- | --- | --- |
| `let x : B := e?;` | Bind the payload of type `B` to `x` in the rest of the block. | Propagate the failure. |
| `e?;` | Discard the payload and continue. | Propagate the failure. |
| Final `value` | Wrap the payload in the header's success constructor. | No propagation at this step. |
| Final `e?` | Return the checked container directly. | Return the checked failure directly. |

Ordinary local `let` bindings are also allowed. Each propagated expression
uses the same family and, for `Either`, the same error type. Intermediate
success payload types can differ. Omit the annotation on `x` only when
the compiler can determine `B` from `e`. An `IO (Either E A)` action must
first run to produce an `Either E A`. Use
[`match!`](../syntax.md#io-and-do) to handle that action directly.

The bounded lowering rejects a local binding that reuses an outer type name
referenced by the block header, avoiding capture of that type in the result.

Only a postfix `?` at the root of a block binding's value, a standalone
statement, or the final expression propagates. A `?` nested inside an
application, lambda, `do`, or a nested block belongs to that expression's own
boundary and does not escape into the enclosing block. Nested fallible blocks
must state their own header. Bare `?` outside propagation and all unresolved
named or anonymous holes remain rejected. Empty blocks, missing final
expressions, and trailing semicolons are rejected. The block lowers to
ordinary checked `case`, constructor applications, and local lets; it adds no
new kernel form or effect handler.

## Maybe fallback operator

```ouro
def or_zero (count : Maybe Nat) : Nat := count ?? Z;
```

For the registered `ouro.maybe` family, `value` must have type `Maybe A` and
the fallback must have type `A`. `Just payload` returns the payload;
`Nothing` evaluates and returns the fallback. The compiler lowers this to one
checked case over `value`, with the fallback in the `Nothing` branch, so the
source operand occurs once in the emitted term. Both branches are type checked
even when `value` is a known constructor. The spelling of local bindings named
`Nothing` or `Just` does not select the constructor roles; the checked
representation and its ordered constructors do.

`??` associates to the right and binds less tightly than application and
`|>`: `a ?? b ?? c` is `a ?? (b ?? c)`, and `a ?? b |> f` is
`a ?? (b |> f)`. Use `(a ?? b) |> f` to pipe the selected value. A complete
type hint from `value` or an expected result type must determine `A`; an
ambiguous payload needs an annotation. A similarly shaped unrepresented type,
a missing fallback, or a fallback of the wrong type is rejected. This operator
does not propagate failure like the postfix `?` in a typed fallible block.

## Integration and fixtures

The [parser](../../compiler/parser_parse.ouro) expands grouped imports,
positional calls, typed local helpers, pure expression blocks, and ordinary
list literals using `DImport`, `EApp`, `EAscribe`, `ELam`, `EPi`, `ELet`,
and `EList`. [`match!`](../syntax.md#io-and-do) uses `EDo`, `EDoBind`,
and match nodes. Its internal result binding has no source name.

Other forms need information available only after parsing.
[`ENamedCall`](../../compiler/lower_named.ouro) needs the definition's
parameter list. [`EListSpread`](../../compiler/lower_spread.ouro) needs
the nominal list type. [`EFallible`](../../compiler/lower_fallible.ouro)
needs the constructor roles. All three lower to ordinary checked terms.

The [fixture inventory](../../tests/language_ergonomics/cases.json)
includes desugaring pairs, rejected forms, import graph and diagnostic
cases, and formatter round trips. The formatter retains source spelling.
[CI](../ci.md#local-profiles) owns validation commands and gate status.

## Scope

These forms add no re-exports, tuple allocation, declaration-site defaults,
function-level early return, or general effect handling. For language direction and
compatibility, see [Design](../design.md#language-direction) and
[Stability](../stability.md#experimental-areas).

## Compatibility

Lint, strict quality, and analyzer import inventories read every operand,
including multiline groups. Malformed import scans return an input error.
The [bootstrap bridge](../build.md#c-bootstrap) supports grouped imports,
calls, and helpers without rewriting the current source snapshot. In the
compiler modules that `bridge2` checks, write a separate branch for each
`match` alternative. Use `andb`, `orb`, or an explicit `if` instead of `&&`
and `||`. Omit trailing commas and spreads in lists. The resulting compiler
accepts all these forms.

Verify live LSP ranges and navigation separately from parser behavior. The
dedicated parser, formatter, frontend/security, Shed, bootstrap, and PR gates
remain required for toolchain acceptance. See the maintained commands in
[CI](../ci.md#local-profiles).
