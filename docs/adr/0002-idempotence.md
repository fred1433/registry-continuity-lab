# ADR 0002: Idempotent, resumable batches

Status: accepted for the lab.

- Every pass reads the source in `_id` order, after its checkpoint, in batches
  of `batch_size` (lab.toml).
- Rows are written with `INSERT ... ON CONFLICT (legacy_id) DO UPDATE`,
  every column rewritten, so a rerun also carries edits made in the source
  since the previous pass.
- The checkpoint row is updated in the same transaction as the batch.

Consequences, checked by trial B: a crash inside a batch leaves no partial
batch (the transaction rolls back); a resume continues from the last committed
batch; a full rerun with the checkpoints deleted produces identical
fingerprints; after a payment, an audit event and a date of birth are edited
in the source, a full rerun passes the gate again.

Payment provider events follow the same rule at runtime: the event id goes
into `stripe_events` in the same transaction as its effect, so a second
delivery is ignored (trial D). When the effect cannot be applied (the
customer is not in the target yet), the transaction rolls back, ledger row
included, and the endpoint answers 503: the provider delivers the event
again, and the retry applies it once.
