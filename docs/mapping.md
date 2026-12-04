# Source to target mapping

Every field of the fictional source, where it goes, and which check compares
it. A field that is carried but not compared would let the gate say PASS on
a partial copy; there is none left. `./lab trial C` changes one of them on
purpose (the kennel approval) and the gate blocks.

## users (one document per account)

| Source field | Target column | Transformation | Compared in |
|---|---|---|---|
| `_id` | `owners.legacy_id`, `owners.id` | text; UUIDv5("owner:" + id) | every check (the key) |
| `email` | `owners.email` | as is | facts: owners |
| `fullName` | `owners.full_name` | as is | facts: owners |
| `passwordHash` | `owners.password_hash` | as is, never re-hashed | facts: owners |
| `ssoSubject` | `owners.sso_subject` | as is (third-party sign-in identity) | facts: owners; identities |
| `stripeCustomerId` | `owners.stripe_customer_id` | as is | facts: owners; identities |
| `kennel.name` | `owners.kennel_name` | flattened | facts: owners |
| `kennel.affix` | `owners.kennel_affix` | flattened | facts: owners |
| `kennel.approved` | `owners.kennel_approved` | flattened; null when no kennel | facts: owners (trial C, second case) |
| `connectedAccount` | `owners.connected_account` | as is | facts: owners |
| `currency` | `owners.currency` | as is | facts: owners |
| `createdAt` | `owners.created_at` | instant, compared in UTC to the second | facts: owners |
| `anonymisedAt` | `owners.anonymised_at` | instant; personal fields must be empty | facts: owners; anonymised |

## dogs

| Source field | Target column | Transformation | Compared in |
|---|---|---|---|
| `_id` | `dogs.legacy_id`, `dogs.id` | text; UUIDv5("dog:" + id) | every check (the key) |
| `regNo`, `name`, `breed`, `sex`, `microchip` | same names | as is | facts: dogs; samples |
| `dob` | `dogs.born_on` (date) | the UK calendar date (Europe/London) of the stored instant | facts: dogs; dates; samples |
| `litterId` | `dogs.litter_id` | UUIDv5 of the litter | facts: dogs |
| `sireId`, `damId` | `dogs.sire_id`, `dogs.dam_id` | second pass, once every dog exists | facts: parentage; pedigree; cycles |
| `ownerId` | `dogs.owner_id` | UUIDv5 of the owner | facts: current owner; owner matches last transfer |
| `transfers[i]` (`from`, `to`, `at`, `code`) | `ownership_transfers` row, `seq` = i + 1 | one row per element, `legacy_key` = dog id + "#" + i | facts: transfers; samples |
| `documents[kind=certificate].path` | `legacy_links.legacy_path`; new path in `dogs.certificate_path` | old path kept, new path by UUID | facts: certificate links; trial E over HTTP |
| `createdAt` | `dogs.created_at` | instant | facts: dogs |

## litters

| Source field | Target column | Transformation | Compared in |
|---|---|---|---|
| `_id` | `litters.legacy_id`, `litters.id` | text; UUIDv5("litter:" + id) | every check (the key) |
| `breederId` | `litters.breeder_id` | UUIDv5 of the owner | facts: litters |
| `sireId`, `damId` | `litters.sire_id`, `litters.dam_id` | second pass | facts: litters |
| `whelpedOn` | `litters.whelped_on` (date) | UK calendar date | facts: litters; dates |
| `createdAt` | `litters.created_at` | instant | facts: litters |

## payments

| Source field | Target column | Transformation | Compared in |
|---|---|---|---|
| `_id` | `payments.legacy_id`, `payments.id` | text; UUIDv5 | every check (the key) |
| `userId` | `payments.owner_id` | UUIDv5 of the owner | facts: payments |
| `amountMinor`, `currency` | `amount_minor`, `currency` | integer minor units, never converted | facts: payments; amounts per currency |
| `purpose`, `providerRef`, `connectedAccount`, `reference`, `status` | same meaning, snake_case | as is | facts: payments |
| `createdAt` | `payments.created_at` | instant | facts: payments |

## audit_log

| Source field | Target column | Transformation | Compared in |
|---|---|---|---|
| `_id` | `audit_events.legacy_id`, `audit_events.id` | text; UUIDv5 | every check (the key) |
| `at`, `actorId`, `action`, `entity`, `entityId` | `at`, `actor_id`, `action`, `entity`, `entity_legacy_id` | entity id kept as text | facts: audit; audit history |

## Not migrated, on purpose

- `lab_meta`: the lab's own bookkeeping (which record is the featured one). Not registry data.

## Target only

- `owners.pack_credits`: written by payment events (trial D), starts at 0.
- `audit_events.meta`: empty object; the source has no equivalent.
- `stripe_events`, `migration_checkpoints`: the event ledger and the migration's progress.

## Dates and times

Instants (`createdAt`, `at`, `anonymisedAt`, transfer dates) are compared in
UTC to the second. Date-only fields (`dob`, `whelpedOn`) are compared on the
UK calendar: a value stored at UK midnight in summer time is 23:00 UTC the day
before, and taking its UTC date would move a birthday by one day. The `dates`
check also blocks any date-only value that is not a midnight in UTC or UK
time, because its calendar day is then a guess.

Reconciliation compares facts after these transformations, so a documented
change (a date becoming a `date`, an embedded array becoming rows) is not a
discrepancy, and an undocumented one is.
