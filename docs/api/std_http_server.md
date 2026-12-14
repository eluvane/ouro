# std/http_server.ouro

[Module index](README.md) · 2 declarations

## inductive HttpServeError

```ouro
inductive HttpServeError : Type
```

## def http_serve_loopback

```ouro
def http_serve_loopback (port : Nat) (connections : Nat) (bound : Nat -> IO Unit)
    (handler : HttpReq -> HttpResp) : IO (Either HttpServeError Unit)
```
