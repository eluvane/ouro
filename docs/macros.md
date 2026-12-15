# Expression macros

Expression macros are experimental. A macro is local to one source file.
Put its definition after the imports and before the first ordinary declaration.
End each import and each macro definition with `;`.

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
copies its argument. Use an ordinary `let` at the call site when an argument
must be evaluated only once.

## Templates and scope

The template can use its parameters, decimal natural numbers, character
literals, ordinary, raw, byte and multiline strings, parentheses, function
application and the [numeric and Boolean operators](syntax.md#arithmetic-and-comparisons).
All operators in a template are binary. Write `x-1` or `x - 1` for subtraction.
The spelling `x -1` passes a negative literal, which templates reject.
A call to an earlier macro can occur in a
template or in a call argument. A macro without parameters still requires
parentheses, as in `#macro answer() := 42;` and `#answer()`.

Every parameter must have a distinct name and occur in the template. The
preprocessor checks even unused definitions. It rejects free identifiers,
binding forms, interpolated strings, declarations and directives in a
template. To call a function or constructor, pass it as an argument, as
with `S` above. This keeps name lookup at the call site and prevents a
template from capturing names in an argument. Recursive calls and forward
references are invalid.

Arguments retain the syntax of ordinary expressions. Commas inside balanced
parentheses, brackets or braces do not separate arguments. Comments and
quoted literals are opaque to macro expansion. Empty arguments, trailing
commas and semicolons outside literals or comments are rejected. Write
`#eval(#twice(3))` to expand a macro before static evaluation. A template
or an argument cannot introduce another directive.

Expansion runs after import processing and before record expansion. The
preprocessor has no access to the filesystem or process environment. The
expanded expression still passes through parsing, name resolution and
typechecking. A template that passes its syntax checks can produce a type
error at a call site.

## Limits and diagnostics

A file can define up to 64 macros. Definitions and outermost calls together
are limited to 256 per file. Each macro takes at most 16 parameters, and
calls can nest up to 16 levels. The file has a shared budget of
32,768 bytes for template bodies and rendered calls, including intermediate
expansions. Argument scanning also has a 32,768-step limit per call.

Compiler error `113` reports invalid macro syntax, a duplicate or unknown
name, or a call with the wrong number of arguments. Error `114` reports a
resource limit. The detail is the zero-based byte offset of the enclosing
`#macro` or call. When source origins are retained, the expansion maps to
that call.
