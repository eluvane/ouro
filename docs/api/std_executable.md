# std/executable.ouro

[Module index](README.md) · 1 declaration

## def executable_path_checked

```ouro
def executable_path_checked : IO (Either ExecutablePathError String)
```

Query the fully qualified current Windows image path as UTF-8 when run. Preserve loaded spelling; truncation, conversion and cleanup failures are typed. This path does not establish file identity or executable byte integrity.
