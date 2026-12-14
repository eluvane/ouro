# std/leb128.ouro

[Module index](README.md) · 4 declarations

## inductive ByteLeb128Error

```ouro
inductive ByteLeb128Error : Type
```

Errors carry the absolute byte offset. At the width limit, overflow takes precedence over a continuation bit.

## inductive Uleb128Value

```ouro
inductive Uleb128Value : Type
```

The fields are the consumed byte count, payload digits from least to most significant, and the unchanged unread suffix.

## def uleb128_read_u32

```ouro
def uleb128_read_u32 (offset : Nat) (input : List Nat) : Either ByteLeb128Error Uleb128Value
```

## def uleb128_read_u64

```ouro
def uleb128_read_u64 (offset : Nat) (input : List Nat) : Either ByteLeb128Error Uleb128Value
```
