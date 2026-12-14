# std/byte_validation.ouro

[Module index](README.md) · 3 declarations

## inductive ByteValidationError

```ouro
inductive ByteValidationError : Type
```

Errors carry the zero-based offset of the first rejected item.

## def byte_position_of_powers

```ouro
def byte_position_of_powers : List Nat -> Nat -> Nat
```

Add the power of two for each exponent in the list to a starting offset.

## def byte_validate_16k

```ouro
def byte_validate_16k (input : List Nat) : Either ByteValidationError Nat
```

Check at most 2^12 groups of four octets. Report excess before checking the next item.
