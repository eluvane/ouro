# std/utf8_scalar.ouro

Pure UTF-8 scalar encoding and byte-prefix validation.

[Module index](README.md) · 4 declarations

## def utf8_scalar_valid

```ouro
def utf8_scalar_valid (value : Nat) : Bool
```

Unicode scalars exclude surrogate code points and values above U+10FFFF.

## def utf8_scalar_bytes

```ouro
def utf8_scalar_bytes (value : Nat) : List Nat
```

The caller must first establish utf8_scalar_valid value.

## def utf8_scalar_checked

```ouro
def utf8_scalar_checked (value : Nat) : Maybe (List Nat)
```

Reject invalid scalars instead of encoding an out-of-range byte sequence.

## def utf8_prefix_width

```ouro
def utf8_prefix_width (first second : Nat) : Nat
```

Return 1 for ASCII, or 0 for an invalid prefix. For a multibyte prefix, return its width after checking the second byte. Each remaining byte must be in 128..191.
