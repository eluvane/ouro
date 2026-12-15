# Deriving operations

Use the experimental `#derive TypeName as prefix;` directive after a public
enumeration or record in the same file. Import `std/crypto.ouro` to bring
the standard hash, string, byte and collection functions into scope.
Generated definitions use ordinary Ouro name lookup and typechecking.
Choose a prefix that gives every generated definition a fresh name.

```ouro
import "std/crypto.ouro";

inductive Level : Type := | Normal : Level | High : Level;
#derive Level as level;

record Label : Type where text : String; end;
#derive Label as label;
```

| Generated definition | Type | Behavior |
|---|---|---|
| `prefix_eq` | `T -> T -> Bool` | Compares constructors or record fields. |
| `prefix_serialize` | `T -> String` | Encodes one value in its canonical form. |
| `prefix_parse` | `String -> Maybe T` | Decodes one complete canonical value. |
| `prefix_hash` | `T -> String` | Returns the SHA-256 digest of the canonical bytes as 64 lowercase hex digits. |
| `prefix_values` | `List T` | Lists all constructors of an enumeration in declaration order. |

`level_serialize High` returns `"High"`. The parser uses exact constructor
spellings. Records encode the type name followed by a colon and the value of
each field in declaration order. A record with no fields encodes its type
name alone.

| Record field type | Encoding |
|---|---|
| `Nat` | Unsigned decimal, with `0` for zero and no leading zeros. |
| `Bool` | `true` or `false`. |
| `String` | `s` followed by lowercase hexadecimal pairs for the original bytes. An empty string encodes as `s`. |
| `Unit` | `unit`. |

A label containing `a:b` encodes as `Label:s613a62`. The string field can
contain a separator, a zero byte or UTF-8 text. Unknown constructors, wrong
tags, missing fields, extra fields and noncanonical spellings return
`Nothing`. Changing the record name, field order or field types can change
the encoding. Keep an explicit version if you store it outside the program.

Enumeration constructors must take no arguments. Records may use the four
field types above. A field of another type, a parameterized declaration, a
private declaration or a forward reference causes the compiler to reject the
directive. The [runnable example](../samples/examples/derive.ouro) checks a
record round trip and prints these lines.

```text
Quiet
Urgent
Notice:2:s613a62
```
