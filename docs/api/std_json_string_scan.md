# std/json_string_scan.ouro

Scan a quoted JSON string. The caller supplies the rule for Unicode escapes.

[Module index](README.md) · 6 declarations

## def json_byte_scan_depth

```ouro
def json_byte_scan_depth (fuel : Nat) : Nat
```

## def json_short_escape

```ouro
def json_short_escape (c : Nat) : Maybe Nat
```

## inductive JsonByteProgress

```ouro
inductive JsonByteProgress : Type
```

A balanced composition of byte builders keeps both scanning and final list construction linear without relying on C tail-call optimization.

## def json_byte_scan_tree

```ouro
def json_byte_scan_tree (unicode_escape : String -> Nat -> Pair (Maybe (List Nat)) Nat) (batch_plain_bytes : Bool)
    : Nat -> Pair String Nat -> Nat -> Nat -> JsonByteProgress
```

## def json_byte_scan_result

```ouro
def json_byte_scan_result (prefix : List Nat -> List Nat) (scan : JsonByteProgress) : Pair (Maybe String) Nat
```

## def json_read_quoted_bytes

```ouro
def json_read_quoted_bytes (unicode_escape : String -> Nat -> Pair (Maybe (List Nat)) Nat)
    (s : String) (i : Nat) : Pair (Maybe String) Nat
```

The escape handler starts at the u byte. It returns decoded bytes and the next offset on success, or Nothing and the failing byte offset.
