# Runbook

## Start, run, stop

```sh
./lab up
./lab trial all
./lab results
./lab down
```

## A trial reports `unexpected`

1. `./lab results <X>`: the failed checks and up to five discrepancies each.
2. The JSON in `results/trial_<X>.json` has every value, the code version and the seed.
3. Fix, then rerun the single trial: `./lab trial <X>`.

## The migration stopped half way

Run it again (`./lab trial A` re-runs it from an empty target; inside your own
code, call `migrate.run` again). It resumes after the last committed batch. If
in doubt, delete the rows of `migration_checkpoints` and rerun everything: the
upserts make it safe, and trial B proves it.

## Go or no go

The gate is PASS only when every check passes. A single discrepancy blocks,
whatever the counts say. Trial C shows what a block looks like.

## Clean up

`./lab down`, then delete `.run/` to remove both local databases.
