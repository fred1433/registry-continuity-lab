# AGENTS.md

Instructions for coding assistants working in this repository.

## Commands (identical to README)

- `./lab doctor`: list required binaries; exit 1 if one is missing.
- `./lab up`: start MongoDB (127.0.0.1:27391) and Postgres (127.0.0.1:54391), data in `.run/`.
- `./lab trial A|B|C|D|E|all`: run trials; each writes `results/trial_<X>.json`; exit 1 if any outcome is `unexpected`.
- `./lab results` and `./lab results <X>`: summary, or detail with discrepancies.
- `./lab determinism`: regenerate twice with the seed in `lab.toml`; writes `results/determinism.json`.
- `./lab seed`: regenerate the source data.
- `./lab down`: stop both databases.

## Rules

- All data is fictional. Never add real names, real emails or real payment references.
- Every number written in docs must come from a file in `results/`.
- A migration change is done only when `./lab trial all` returns 0 and `./lab determinism` returns 0.
- Trial C is expected to block. If it passes, the checks have lost the ability to see a wrong owner: treat that as a failure.
- Writes to the target are upserts keyed on `legacy_id` that rewrite every column; never introduce a plain INSERT
  or an `ON CONFLICT DO NOTHING` in `registrylab/migrate.py`.
- A new source field gets a target column, a place in `checks.source_facts` and `checks.TARGET_SQL`, and a line
  in `docs/mapping.md`. A field carried but not compared lets the gate pass on a partial copy.
- Every new table is closed to `anon` and `authenticated` by `sql/rls.sql`; open it only with a policy and a test.
- The checkpoint row and the batch it describes are written in the same transaction.

## Reading a failure

Open `results/trial_<X>.json`: `reconciliation.blocked_by` lists the failed check ids; each check has `diff`
entries `{key, field, source, target}`. `./lab results <X>` prints the same thing.

## Layout

`registrylab/generate.py` source data, `migrate.py` passes and checkpoints, `checks.py` facts and gate,
`trials.py` A to E, `cli.py` commands. SQL in `sql/`. Decisions in `docs/adr/`.
