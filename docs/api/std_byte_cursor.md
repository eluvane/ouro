# std/byte_cursor.ouro

[Module index](README.md) · 13 declarations

## inductive ByteOrder

```ouro
inductive ByteOrder : Type
```

## inductive ByteCursorError

```ouro
inductive ByteCursorError : Type
```

Truncation reports the starting offset, requested bytes, and remaining bytes.

## def ByteCursor

```ouro
def ByteCursor : Type
```

A cursor shares the unread suffix of its input. Earlier cursors remain usable.

## def byte_cursor_from_checked

```ouro
def byte_cursor_from_checked (input : CheckedBytes) : ByteCursor
```

## def byte_cursor_offset

```ouro
def byte_cursor_offset (cursor : ByteCursor) : Nat
```

## def byte_cursor_remaining

```ouro
def byte_cursor_remaining (cursor : ByteCursor) : Nat
```

## def byte_cursor_advance

```ouro
def byte_cursor_advance (cursor : ByteCursor) (count : Nat) : Either ByteCursorError ByteCursor
```

## def byte_cursor_read_u8

```ouro
def byte_cursor_read_u8 (cursor : ByteCursor) : Either ByteCursorError (Pair Nat ByteCursor)
```

## def byte_cursor_read_u16

```ouro
def byte_cursor_read_u16 (cursor : ByteCursor) (order : ByteOrder)
    : Either ByteCursorError (Pair Nat ByteCursor)
```

## def byte_cursor_read_u32

```ouro
def byte_cursor_read_u32 (cursor : ByteCursor) (order : ByteOrder)
    : Either ByteCursorError (Pair Nat ByteCursor)
```

## def byte_cursor_read_u64

```ouro
def byte_cursor_read_u64 (cursor : ByteCursor) (order : ByteOrder)
    : Either ByteCursorError (Pair Nat ByteCursor)
```

## def byte_cursor_read_uleb128_u32

```ouro
def byte_cursor_read_uleb128_u32 (cursor : ByteCursor) : Either ByteLeb128Error (Pair Nat ByteCursor)
```

## def byte_cursor_read_uleb128_u64

```ouro
def byte_cursor_read_uleb128_u64 (cursor : ByteCursor) : Either ByteLeb128Error (Pair Nat ByteCursor)
```
