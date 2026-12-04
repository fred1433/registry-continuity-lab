# Source to target mapping

| Source (document) | Target (table.column) | Transformation |
|---|---|---|
| users._id | owners.legacy_id, owners.id | text; UUIDv5("owner:" + id) |
| users.fullName, email, passwordHash, googleSub, stripeCustomerId | owners.full_name, email, password_hash, google_sub, stripe_customer_id | as is |
| users.kennel.name / affix | owners.kennel_name / kennel_affix | flattened |
| users.anonymisedAt | owners.anonymised_at | as is; personal fields must be empty |
| dogs._id | dogs.legacy_id, dogs.id | text; UUIDv5("dog:" + id) |
| dogs.regNo, name, breed, sex, microchip | dogs.reg_no, name, breed, sex, microchip | as is |
| dogs.dob (datetime, midnight UTC) | dogs.born_on (date) | date part |
| dogs.sireId, damId | dogs.sire_id, dam_id | second pass |
| dogs.ownerId | dogs.owner_id | as is |
| dogs.transfers[i] | ownership_transfers (seq = i + 1) | one row per element, legacy_key = dog id + "#" + i |
| dogs.documents[kind=certificate].path | legacy_links.legacy_path, dogs.certificate_path | old path kept, new path by UUID |
| litters.* | litters.* | sire and dam in a second pass |
| payments.amountMinor, currency | payments.amount_minor, currency | integer minor units, never converted |
| audit_log.* | audit_events.* | entity id kept as text |

Reconciliation compares facts after these transformations, so a documented
change (a date becoming a `date`, an embedded array becoming rows) is not a
discrepancy, and an undocumented one is.
