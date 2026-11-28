# Operation markers

Writes from this connector have to be recognizable later. `resume` calls
`OdooProvider.reconcile` with only the SDK `operation_id` (a UUID derived from
the execution and the action id). It does not receive the original parameters.
The probe must answer whether that operation was applied, and it must not
perform the effect again.

v0 does this with data Odoo already stores. No custom module is installed.

## External ids

Every Community and Enterprise database from Odoo 16 through 18 has
`ir.model.data`. That model is the external-id registry: a unique `(module, name)`
pair points at one `(model, res_id)`.

| Piece | Value |
|---|---|
| Module | `__id42_work__` |
| Create or single write | `op_` + 32 hex characters (`UUID.hex` of the operation id) |
| Write of several records | `op_<hex>_0`, `op_<hex>_1`, ... |
| Chatter post | `msg_<hex>`, pointing at the `mail.message` |

The complete id looks like `__id42_work__.op_550e8400e29b41d4a716446655440000`.
Hyphens from the UUID are removed so the name is unambiguous and contains no
spaces (the only character `ir.model.data` rejects).

`__id42_work__` is not an installable addon name. Odoo deletes external ids that
belong to a real module when that module is upgraded, unless `noupdate` is set.
Using a name that can never be installed avoids that sweep. The connector still
sets `noupdate` on every row it creates.

`reconcile` searches `ir.model.data` by that module and name. The row's `model`
and `res_id` are the record the operation touched. The probe returns:

```json
{"model": "res.partner", "ids": [42], "operation_id": "<uuid>", "message_ids": []}
```

`invoke` returns the same shape, so a replay after reconciliation matches a
replay from the journal.

## Why create uses `load`

`Model.create` and `ir.model.data.create` are two external-API calls, and each
call is its own database transaction. A crash between them would leave a record
that `reconcile` cannot see, and a retry would create a second record.

`Model.load` is the public import API. It creates the record and the external
id in one transaction (`_load_records` then `_update_xmlids`). The connector
sends the operation's external id in the `id` column and passes
`context.noupdate = true`. A retry looks the external id up first and, when it
already exists, does not call `load` again. Two overlapping first attempts that
both reach `load` update the same external id instead of inserting two records.

`load` needs field types, so the connector calls `fields_get` and caches it.
Integer fields stay integers. Many2one and many2many values are database ids
(`field/.id`). One2many lines are only `(0, 0, values)`, and each line gets its
own external id (`op_<hex>_l0`, ...) so a repeated import does not duplicate
them. One create call may include one one2many field.

`load` writes the external id with `sudo` inside Odoo. Reading it back still
uses the API user.

## Writes

`write` assigns fields. A second call with the same values is the same
assignment, so a retry is safe for the commands v0 allows:

- a many2many list of ids, sent as `(6, 0, ids)` (replace the relation, do not
  delete the related records);
- `(4, id)` to link;
- `(1, id, values)` to update an existing child with scalar values.

These commands are rejected:

- `(0, 0, values)` on write, because a retry would insert another child;
- `(2, id)`, `(3, id)` and `(5,)` because they unlink or delete.

There is no `unlink` capability. Models that would let a caller forge markers
or change access (`ir.model.data`, `ir.model.access`, `ir.rule`,
`ir.module.module`, `ir.config_parameter`, `res.users`, `res.groups`) cannot be
put on the write allow-list.

After a successful `write`, the connector creates one `ir.model.data` row per
record. That second call is not in the same transaction as the write. If it
does not finish, `invoke` raises `UncertainOutcomeError`. `reconcile` then
either finds the row (`APPLIED`) or does not (`NOT_APPLIED`), and a retry writes
the same values again. The API user must be allowed to create and read
`ir.model.data`. On a standard database the Settings group can.

## Chatter

`message_post` is not idempotent: each call adds a message. The operation id is
therefore stored on the message itself, in the same transaction as the post:

- `message_id` is `<id42-work.<uuid>@id42.work>`;
- the plain-text body ends with a visible line `id42-work:op:<uuid>`.

The line is visible on purpose. Odoo escapes HTML comments, so a hidden marker
would not survive. A person reading the chatter can match the note to the
journal.

The connector then tries to add the `msg_<hex>` external id. If that fails, the
post is still returned as applied, because the message already carries the
operation id. A retry searches the external id, then `message_id`, then the
body token, and does not post again. `reconcile` uses the same lookups and does
not post.

The default subtype is `mail.mt_note` (an internal note). Pass `mail.mt_comment`
only when followers should be notified.

## What the API user needs

- An API key for `ODOO_USER`, used as the external-API password.
- Read access on models in the read allow-list.
- Create or write access on models in the write allow-list.
- Create and read access on `ir.model.data` for writes and for `reconcile`.
- For chatter: permission to call `message_post` on the record, and read access
  on `mail.message`.

Odoo's access rights and record rules still apply. This connector adds allow-lists,
field caps and an audit id. It does not bypass Odoo.
