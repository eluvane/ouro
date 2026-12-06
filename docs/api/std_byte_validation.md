# std/byte_validation.ouro

Declarations: 2.

## inductive ByteValidationError

```ouro
inductive ByteValidationError : Type
```

Errors carry the zero-based offset of the first rejected item.

## def byte_validate_16k

```ouro
def byte_validate_16k (input : List Nat) : Either ByteValidationError Nat
```

Check at most 2^12 groups of four octets. Report excess before checking the next item.
