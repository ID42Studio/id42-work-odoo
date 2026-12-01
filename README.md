# id42-work-odoo

Odoo connector for [ID42 Work](https://github.com/ID42Studio/id42-work): governed
capabilities over Odoo's external API.

**v0 talks to Odoo 16, 17 and 18, Community and Enterprise.** It does not install
a module in Odoo. It does not replace Odoo's access rights or record rules.

## Capabilities

| Capability | Side effect | Recommended autonomy |
|---|---|---|
| `odoo.record.search_read` | no | `AUTONOMOUS` |
| `odoo.record.read` | no | `AUTONOMOUS` |
| `odoo.record.create` | yes | `SUPERVISED` |
| `odoo.record.write` | yes | `SUPERVISED` |
| `odoo.message.post` | yes | `SUPERVISED` |

There is no unlink capability. Writes reject relational commands that delete
rows (`(2, id)`, `(3, id)`, `(5,)`) and commands that would insert a child on
every retry (`(0, 0, values)`).

Reads and writes both require a model allow-list. An empty list denies every
model. Field allow-lists are optional. A read that omits `fields` returns `id`
and `display_name`, or the allow-list when one is set. `limit` is always sent
and cannot be 0 (Odoo treats 0 as unlimited). The default cap is 80 rows and
cannot be raised above 500. Credential field names (`password`, `api_key`, …)
are always rejected.

Autonomy is a property of the host policy, not of this package. Side-effecting
capabilities should be granted only on work that runs at `SUPERVISED`, so ID42
Work asks for approval before the call.

## Authentication

```bash
export ODOO_URL=https://odoo.example.com
export ODOO_DB=production
export ODOO_USER=id42@example.com
export ODOO_API_KEY=...          # or ODOO_API_KEY_FILE=/run/secrets/odoo-key
# optional: ODOO_PROTOCOL=jsonrpc|xmlrpc   (default jsonrpc)
# optional: ODOO_TIMEOUT=30
```

The API key is the external-API password (Odoo 14 and later). It is not placed
in the URL and it is stripped from exception text. On POSIX, `ODOO_API_KEY_FILE`
must be mode `0600`. When both the variable and the file are set, the variable
wins. Use HTTPS except against a local database.

The API user needs read access on the models it may read, create or write
access on the models it may change, and create plus read access on
`ir.model.data` so operation ids can be stored and reconciled. Chatter also
needs `message_post` on the record and read access on `mail.message`. The
Settings group is enough for `ir.model.data` on a standard database.

## Operation ids

Creates, writes and chatter posts store the SDK `operation_id` where
`reconcile()` can find it without a custom module:

- creates go through `load`, which commits the record and an external id
  `__id42_work__.op_<hex>` in one transaction;
- writes add that external id after the assignment (a retry assigns the same
  values again);
- chatter posts store the id on the `mail.message` itself, and also as
  `msg_<hex>`.

The design, the crash windows, and the commands that are refused are in
[docs/operation-markers.md](docs/operation-markers.md).

## Install

Neither package is on PyPI yet. Install both from their `v0.1.0` git tags:

```bash
pip install "id42-work @ git+https://github.com/ID42Studio/id42-work@v0.1.0" \
  "id42-work-odoo @ git+https://github.com/ID42Studio/id42-work-odoo@v0.1.0"
```

The package depends on `id42-work` `>=0.1.0,<0.2`. It is not a substitute for that SDK: define
a `Work`, grant capabilities in a `Policy`, and register `OdooProvider` on the
`CapabilityRegistry`.

```python
from id42_work_odoo import READ, OdooConfig, OdooProvider

provider = OdooProvider(
    OdooConfig.from_env(),
    read_models=["res.partner"],
    write_models=["res.partner"],
    read_fields={"res.partner": ["name", "email"]},
    max_limit=50,
)
```

`examples/search_partners.py` is a full read-only execution. It prints a short
hint and exits when `ODOO_URL` is unset.

## What v0 does not do

- Odoo 15 or 19, or the Odoo 19 JSON-2 API.
- `unlink`, workflow buttons (`action_post`, `action_confirm`, …), or reports.
- Binary fields, reference fields, and more than one one2many on a single create.
- A guarantee that two overlapping first attempts cannot both `write` before
  either has stored the external id. The values are the same, and unlink
  commands are rejected. Creates do not have that window: `load` is atomic.

## License

Apache-2.0. See [LICENSE](LICENSE).
