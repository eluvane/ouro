# std/bytes.ouro

Encode bytes as hexadecimal or Base64. The hexadecimal decoder returns `Nothing` for invalid input. The Base64 helpers also look up individual alphabet symbols. `CheckedBytes` holds validated bytes in an immutable list with its length.

[Module index](README.md) · 48 declarations

## def n256

```ouro
def n256 : Nat
```

## def n65536

```ouro
def n65536 : Nat
```

## def n4096

```ouro
def n4096 : Nat
```

## def n262144

```ouro
def n262144 : Nat
```

## def hex_encode_byte

```ouro
def hex_encode_byte (b : Nat) : List Nat
```

## def hex_encode

```ouro
def hex_encode : List Nat -> List Nat
```

## def hex_encode_str

```ouro
def hex_encode_str (s : String) : String
```

## def hex_nibble

```ouro
def hex_nibble (c : Nat) : Maybe Nat
```

## def hex_decode

```ouro
def hex_decode : List Nat -> Maybe (List Nat)
```

## def hex_decode_str

```ouro
def hex_decode_str (s : String) : Maybe String
```

## def b64_alphabet

```ouro
def b64_alphabet : String
```

## def b64_char

```ouro
def b64_char (n : Nat) : Nat
```

## def b64_val

```ouro
def b64_val (c : Nat) : Maybe Nat
```

## def b64_pad

```ouro
def b64_pad : Nat
```

## def b64_quad

```ouro
def b64_quad (n : Nat) (c2 : Nat) (c3 : Nat) : List Nat
```

## def pack3

```ouro
def pack3 (a : Nat) (b : Nat) (c : Nat) : List Nat
```

## def b64_encode

```ouro
def b64_encode : List Nat -> List Nat
```

## def b64_encode_str

```ouro
def b64_encode_str (s : String) : String
```

## def xor_byte

```ouro
def xor_byte (a : Nat) (b : Nat) : Nat
```

## def xor_bytes

```ouro
def xor_bytes : List Nat -> List Nat -> List Nat
```

## def bytes_eq

```ouro
def bytes_eq : List Nat -> List Nat -> Bool
```

## inductive BytesError

```ouro
inductive BytesError : Type
```

## def CheckedBytes

```ouro
def CheckedBytes : Type
```

## def bytes_from_list_checked

```ouro
def bytes_from_list_checked (max_bytes : Nat) (input : List Nat) : Either BytesError CheckedBytes
```

## def bytes_to_list

```ouro
def bytes_to_list (input : CheckedBytes) : List Nat
```

## def bytes_length

```ouro
def bytes_length (input : CheckedBytes) : Nat
```

## inductive BytesLengthError

```ouro
inductive BytesLengthError : Type
```

## def Bytes

```ouro
def Bytes (size : Nat) : Type
```

The checked value retains the runtime length after index erasure.

## def bytes_with_length

```ouro
def bytes_with_length (size : Nat) (input : CheckedBytes) : Either BytesLengthError (Bytes size)
```

## def bytes_from_list_exact

```ouro
def bytes_from_list_exact (size : Nat) (input : List Nat) : Either BytesLengthError (Bytes size)
```

Stop at the first byte beyond the expected length.

## def bytes_to_checked

```ouro
def bytes_to_checked (size : Nat) (input : Bytes size) : CheckedBytes
```

## def bytes_slice_checked

```ouro
def bytes_slice_checked (input : CheckedBytes) (offset : Nat) (count : Nat) : Either BytesError CheckedBytes
```

## def hex_decode_checked

```ouro
def hex_decode_checked (max_input_bytes : Nat) (input : String) : Either BytesError CheckedBytes
```

The limit and error offsets count encoded input bytes. An odd-length error points to the final unmatched digit.

## def hex_encode_checked

```ouro
def hex_encode_checked (input : CheckedBytes) : String
```

## def bytes_read_u8

```ouro
def bytes_read_u8 (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_read_u16_le

```ouro
def bytes_read_u16_le (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_read_u16_be

```ouro
def bytes_read_u16_be (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_read_u32_le

```ouro
def bytes_read_u32_le (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_read_u32_be

```ouro
def bytes_read_u32_be (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_read_u64_le

```ouro
def bytes_read_u64_le (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_read_u64_be

```ouro
def bytes_read_u64_be (input : CheckedBytes) (offset : Nat) : Either BytesError Nat
```

## def bytes_write_u8

```ouro
def bytes_write_u8 (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```

## def bytes_write_u16_le

```ouro
def bytes_write_u16_le (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```

## def bytes_write_u16_be

```ouro
def bytes_write_u16_be (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```

## def bytes_write_u32_le

```ouro
def bytes_write_u32_le (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```

## def bytes_write_u32_be

```ouro
def bytes_write_u32_be (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```

## def bytes_write_u64_le

```ouro
def bytes_write_u64_le (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```

## def bytes_write_u64_be

```ouro
def bytes_write_u64_be (input : CheckedBytes) (offset : Nat) (value : Nat) : Either BytesError CheckedBytes
```
