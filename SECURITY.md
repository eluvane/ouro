# Security policy

## Reporting a vulnerability

Do not open a public issue for a suspected vulnerability. Submit the report through
[GitHub Private Vulnerability Reporting](https://github.com/eluvane/ouro/security/advisories/new).
The **Security vulnerability** contact in the issue chooser opens the same
form. GitHub shares the report with the repository maintainers.

Remove unrelated secrets from logs and examples before submitting. Include
as much of the following information as you can.

- Affected commit or tag
- Operating system and toolchain version
- Minimal input and exact command
- Observed impact and the affected component
- Logs that show the failure

Maintainers confirm receipt, coordinate the investigation in the private
advisory, and tell reporters when disclosure can proceed. Response times vary.

## Supported versions

Security fixes target `main` until the project announces support for tagged
releases. Check the advisory for affected tags and available backports.
See the [pre-1.0 compatibility policy](docs/stability.md).

## Scope

Security reports may cover the compiler and kernel, C runtime and IO host,
package verification, generated-artifact promotion, GitHub workflows, release
packaging, or other repository-owned tooling.

Ordinary language bugs, confusing diagnostics, performance regressions, and
documentation errors can use the public issue forms unless they create a
security impact.
