# std/hex.ouro

[Module index](README.md) · 3 declarations

## inductive HexDecodeError

```ouro
inductive HexDecodeError : Type
```

## def hex_digit_value

```ouro
def hex_digit_value (code : Nat) : Maybe Nat
```

Return 0..15 for an ASCII hexadecimal digit in either case.

## def hex_decode_ascii_4k

```ouro
def hex_decode_ascii_4k (input : List Nat) : Either HexDecodeError (Pair Nat (List Nat))
```

Decode at most 4,096 ASCII bytes and return the decoded length and bytes. Error offsets count encoded input bytes.
