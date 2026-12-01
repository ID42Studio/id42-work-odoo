# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
During `0.x`, minor versions may change the public API.

## [Unreleased]

## [0.1.0] - 2026-12-01

### Changed

- Depend on ID42 Work `0.1.0` through its git tag `v0.1.0` (`>=0.1.0,<0.2`),
  instead of an untagged pre-release commit.

### Added

- v0 connector for Odoo 16, 17 and 18 (Community and Enterprise) over JSON-RPC,
  with XML-RPC optional.
- Capabilities `odoo.record.search_read`, `odoo.record.read` (not side-effecting),
  `odoo.record.create`, `odoo.record.write` and `odoo.message.post` (side-effecting).
- API-key authentication from `ODOO_API_KEY` or `ODOO_API_KEY_FILE`.
- Model allow-lists, optional field allow-lists, and read limits. No unlink.
- Operation ids stored as `__id42_work__` external ids so `reconcile` can find a
  write without a custom Odoo module. Creates use `load` so the record and the
  external id commit together. Chatter posts also store the operation id on
  `mail.message`.
