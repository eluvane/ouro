# std/byte_view.ouro

[Module index](README.md) · 9 declarations

## inductive ByteViewError

```ouro
inductive ByteViewError : Type
```

Errors carry the requested range or index and the current view length.

## def CheckedByteView

```ouro
def CheckedByteView : Type
```

Every subview retains the original validated byte list.

## def ByteView

```ouro
def ByteView (size : Nat) : Type
```

The checked view retains the runtime length after index erasure.

## def byte_view_from_list

```ouro
def byte_view_from_list (input : List Nat) : Either ByteValidationError CheckedByteView
```

## def byte_view_length

```ouro
def byte_view_length (view : CheckedByteView) : Nat
```

## def byte_view_slice

```ouro
def byte_view_slice (view : CheckedByteView) (offset : Nat) (count : Nat) : Either ByteViewError CheckedByteView
```

## def byte_view_slice_exact

```ouro
def byte_view_slice_exact (view : CheckedByteView) (offset : Nat) (count : Nat)
    : Either ByteViewError (ByteView count)
```

## def byte_view_as_checked

```ouro
def byte_view_as_checked (size : Nat) (view : ByteView size) : CheckedByteView
```

## def byte_view_read

```ouro
def byte_view_read (view : CheckedByteView) (index : Nat) : Either ByteViewError Nat
```
