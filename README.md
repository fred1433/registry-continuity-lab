# Registry continuity lab

A fictional pedigree registry (owners, dogs, sires and dams, litters, ownership
transfers, payments, audit history) moved from a document store (MongoDB) to
Postgres with a Supabase-compatible schema, then reconciled. **Every record is
fictional**: names, emails (`example.test`), microchips (`999`, the test
transponder range), payment references (`pi_test_`, `cus_test_`).

The point is not the copy. It is the proof that nothing changed meaning on the
way: the same business facts read from both sides, normalised the same way,
fingerprinted and compared, so a dog attached to the wrong owner is caught even
when every count matches.

## Prerequisites

- macOS or Linux with `python3` (3.11 or later), `mongod`, `postgres`, `initdb`,
  `pg_ctl`, `curl`, `git`. On macOS: `brew install mongodb-community postgresql@16`.
- No Docker, no cloud account, no API key. Both databases run on 127.0.0.1.

## Run it

```sh
./lab doctor        # what is installed
./lab up            # start MongoDB and Postgres locally (files in .run/)
./lab trial all     # five trials, under a minute on a laptop; results in results/
./lab results       # one line per trial
./lab results C     # the detail of one trial, discrepancies included
./lab determinism   # same seed twice: identical fingerprints
./lab down          # stop both databases
```

The first `./lab` call creates `.venv/` and installs `requirements.txt`.

## The five trials

| | What is done | What must be true |
|---|---|---|
| A | Normal import of the whole registry | Gate PASS on every check below. Queried with the `authenticated` database role as a fictional owner: their own payments visible, another owner's payment not; every other table denied to `anon` and `authenticated` |
| B | The migration is killed with SIGKILL inside a batch, then resumed, then rerun with every checkpoint deleted; then a payment, an audit event and a date of birth are edited in the source and the full rerun runs again | The killed batch is rolled back whole; resume and reruns all PASS; fingerprints identical; the edits arrive and the date of birth keeps its UK date |
| C | One dog is written with the wrong owner, every count unchanged; then, separately, one breeder's kennel approval is written inverted | Gate BLOCKED both times, and the report names the dog and both owners, then the breeder and the field |
| D | The same payment event is delivered twice, concurrently; and an event arrives before its customer has been copied | The effect happens once; a control handler without the event ledger shows it twice, so the test can fail. The early event is not recorded and answered 503; the retry after the copy applies it once |
| E | Old certificate links are requested after the move, as printed and with `?src=qr`, a trailing slash or capitals | Every old link mapped; `301` to the new path, then `200` with the right dog, checked in the page served |

Checks run by A, B and C (`registrylab/checks.py`): counts per business entity;
identical normalised facts for owners, dogs, parentage, current owner,
transfers, litters, payments, audit events and certificate links (SHA-256 per
entity, both sides), covering every field of the source (`docs/mapping.md`
lists each one and the check that compares it); date-only fields compared on
the UK calendar, and blocked when they are not a midnight; no orphan
reference; no duplicate registration, microchip, payment, transfer or audit
event; no dog its own ancestor; sires male, dams female, parents born first;
current owner equals the last transfer recipient; amounts per currency and
status, never summed across currencies; selected personal fields of
anonymised accounts stay cleared while their dogs stay in other dogs'
pedigrees; third-party sign-in identity and payment customer kept per
account; 50 dogs drawn with a fixed seed and compared field by field.

## Reading a failure

`./lab results C` prints the gate, every check, and for a failed check up to
five discrepancies in the form `record  field: source X | target Y`. Trial C
fails on purpose; its outcome is `as expected` because the gate blocks and the
discrepancy points at the right link. Any trial whose outcome reads
`unexpected` makes `./lab trial ...` exit with status 1.

## Resuming

Each batch writes its rows and moves its checkpoint in one transaction
(`migration_checkpoints`). After a crash, run the migration again: it starts
from the last committed batch. If the checkpoints are lost, a full rerun is
still safe: every write is an upsert keyed on the source id (`legacy_id`)
that rewrites every column, so it also carries edits made in the source in
the meantime (trial B).
See `docs/adr/0002-idempotence.md`.

## Where things are

- `lab.toml`: seed and volumes. Change them and rerun; every number in
  `results/` comes from a run.
- `sql/schema.sql`, `sql/rls.sql`: target schema; every table closed to the
  public roles, and one example policy (an owner reads their own payments).
  `sql/local_supabase_shim.sql` recreates locally the roles, `auth.uid()` and
  the default grants a Supabase project already has.
- `registrylab/`: generator, migration, checks, trials, command line.
- `results/`: the archived runs, each stamped with the code version and seed.
- `docs/runbook.md`, `docs/mapping.md`, `docs/adr/`: how to operate it, where
  every field goes, and why it is built this way. `AGENTS.md` repeats the
  commands for coding assistants.

## Limits

Local runs on a laptop, a few thousand fictional records, from a source that
does not change during the copy. The trials prove the method
(reconciliation, resume, blocking, idempotent events, link preservation).
They do not prove the timing of a real platform, a cutover service by
service, or a rollback after new writes: those are rehearsed on an
authorised copy of the real data, and the freeze window is sized from that
rehearsal.
