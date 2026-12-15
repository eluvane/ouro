# Declaration reflection

`#reflect` makes the shape of an earlier public declaration available as ordinary Ouro data. Select the declaration and a fresh name at the top level. End both the preceding declaration and the directive with `;`. Import `std/types.ouro` or a module that provides its `Nat`, `List` and `Pair` declarations.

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

`build_option_type b"verbose"` yields `Just (List Nat) b"Bool"`. An unknown label yields `Nothing (List Nat)`. A [runnable example](../samples/examples/reflection.ouro) also counts the fields.

```sh
sh scripts/ouro1.sh eval samples/examples/reflection.ouro --print build_option_count
```

The expected output is `S (S Z) : Nat`.

## Metadata values

`#reflect Source as info;` defines `info_name : List Nat` with the source spelling and `info_kind : List Nat` with one of the byte strings below. The type of `info` depends on the declaration.

| Kind | Type of `info` | Contents |
| --- | --- | --- |
| `b"enum"` | `List (Pair (List Nat) (List (List Nat)))` | One row per constructor and an empty argument list for each. |
| `b"inductive"` | `List (Pair (List Nat) (List (List Nat)))` | Each constructor name and its ordered argument types. |
| `b"parameterized"` | `List (Pair (List Nat) (List (List Nat)))` | Constructor rows for a family with named `Type` parameters. `info_parameters : List (List Nat)` gives the ordered parameter names and `info_parameter_count : Nat` gives their count. |
| `b"record"` | `List (Pair (List Nat) (List Nat))` | Each field name and its type. `info_constructor : List Nat` gives the constructor name. |
| `b"function"` | `Pair (List (List Nat)) (List Nat)` | The parameter types in declaration order and the result type. |

Names and types are byte lists, for example `b"jobs"` and `b"List Nat"`. Constructor and field rows follow declaration order. The generator accepts simple type names and applications written as a type name followed by bare arguments. It normalizes spaces in these spellings. Function parameter names and implementation bodies are outside the metadata format.

This experimental form reads supported declarations in the same source file. The compiler rejects unknown, later and private declarations and unsupported shapes. Choose a prefix whose generated names are free. The compiler parses and checks the generated definitions alongside the rest of the module and its imports.
