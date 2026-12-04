# ADR 0001: Relational schema keyed by legacy ids

Status: accepted for the lab.

The source keeps transfers inside the dog document and the kennel inside the
owner document. The target splits them: `dogs`, `ownership_transfers` (one row
per transfer, numbered), `owners` with kennel columns, `litters`, `payments`,
`audit_events`, `legacy_links`.

Every target row keeps `legacy_id`, the source `_id` as text. Target primary
keys are UUIDv5 derived from the entity name and that id, so the same source
record always gets the same UUID: reruns cannot create a second copy, and any
target row can be traced back during reconciliation.

Parent links (sire, dam) are written in a second pass, once every dog exists,
so the migration never depends on the order in which documents were created.

Personal fields of anonymised accounts must stay empty: a table constraint on
`owners` refuses a row that carries both `anonymised_at` and a name, email,
password hash or sign-in identity.

Every source field has a column and a check (`docs/mapping.md`). Password
hashes and third-party sign-in identities are carried as they are. Whether real
hashes can be imported by the target authentication system depends on their
format; that is confirmed on the real data before any move.
