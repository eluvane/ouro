# std/http_request.ouro

[Module index](README.md) · 4 declarations

## inductive HttpRequestError

```ouro
inductive HttpRequestError : Type
```

## def http_parse_request_head

```ouro
def http_parse_request_head (head : String) (header_limit : Nat) (body_limit : Nat)
    : Either HttpRequestError (Pair HttpReq Nat)
```

The transport supplies only the head before CRLF CRLF. The returned length is the exact number of body bytes to read before dispatching the request.

## inductive HttpRequestProgress

```ouro
inductive HttpRequestProgress : Type
```

## def http_feed_request

```ouro
def http_feed_request (header_limit : Nat) (body_limit : Nat) (state : HttpRequestProgress)
    (chunk : String) : Either HttpRequestError HttpRequestProgress
```

Feed a bounded chunk from the transport. After a complete request, close the connection after writing the reply. Do not dispatch any extra bytes.
