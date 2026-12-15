# Compile-time expressions and assertions

Use `#eval(expression)` in a definition body to compute a closed value during compilation. The expression can call pure functions from earlier declarations. It can produce the same constructor data and strings as a [static definition](syntax.md#definitions-and-dependent-functions).

```ouro
import "std/types.ouro";

def invert (value : Bool) : Bool := if value then False else True;
def configured (enabled : Bool) : Bool :=
  if enabled then #eval(invert False) else False;

#assert configured True;
```

`#assert condition;` checks a condition at file scope. Start it at the beginning of a file or after a declaration ending in `;`. The condition must compute to the true constructor of the registered Boolean representation. A false condition fails ordinary proof checking. The compiler checks every assertion even when subsequent code does not refer to it.

The compiler infers the type of the expression inside `#eval` independently of its use. A decimal literal therefore has type `Nat`. The static evaluator cannot produce primitive machine values. With `runtime/native_types.ouro` in scope, use `def byte : U8 := u8_literal (#eval(S Z));` to convert the computed natural number.

An inline expression has access to the declarations preceding its containing definition. Function parameters and enclosing local bindings cannot enter it. The preprocessor rejects a name that an earlier binding pattern in the same definition could bind. Place an expression that refers to named values before an enclosing `open`, or put it in a named `static def` before the function. Quoted strings, raw strings, byte strings and comments retain their contents. Interpolated fields count as references to their named values.

Each directive accepts one expression. Nested directives and semicolons inside the expression are rejected. A file can contain up to 64 evaluation and assertion directives and generate up to 256 KiB of helper code. The evaluator also has a [normalization budget](kernel_design.md#resource-limits). Exhaustion fails compilation.

The compiler emits private static definitions and checks their dependencies, including unused bindings. An axiom, foreign function or runtime action causes rejection. The checked result is ordinary Ouro data. An assertion adds a private proof whose type depends on the Boolean result. [Evaluator](../compiler/static_eval.ouro) · [Runnable example](../samples/examples/comptime.ouro)
