# std/http_server.ouro

Declarations: 2.

## inductive HttpServeError

```ouro
inductive HttpServeError : Type
```

## def http_serve_loopback

```ouro
def http_serve_loopback (port : Nat) (connections : Nat) (bound : Nat -> IO Unit)
    (handler : HttpReq -> HttpResp) : IO (Either HttpServeError Unit)
```
