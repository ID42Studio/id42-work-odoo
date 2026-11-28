# Security policy

## Supported versions

Only the latest `0.x` release of this connector receives security fixes. v0 is
an alpha: read the limitations in the README and in
[docs/operation-markers.md](docs/operation-markers.md) before pointing it at a
real database.

## Reporting a vulnerability

Do **not** open a public issue for security problems.

- Prefer the repository's private vulnerability reporting (GitHub, "Security"
  tab), when available.
- Otherwise, email **talkid42studio@gmail.com** with the subject
  `SECURITY: id42-work-odoo`.

Include the affected version, a description, steps to reproduce and the impact
you expect. We aim to acknowledge reports within five business days.

## Scope

In scope: credential leaks, allow-list bypasses, an unlink path, duplicate
creates from a retried operation id, and reconciliation that reports a write as
missing when the external id is present.

Out of scope: Odoo access rights that the API user already has, and a crash
window on `write` that is documented in `docs/operation-markers.md` (the write
is retried with the same values; unlink commands are rejected so that retry
cannot delete rows).
