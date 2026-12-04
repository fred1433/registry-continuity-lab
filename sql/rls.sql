-- Closed by default: every table in public gets row level security and loses
-- the default grants to anon and authenticated (a Supabase project grants
-- them on every new table). Owners, payments, audit events, the event ledger
-- and the migration bookkeeping are then unreadable with the public keys.
do $$ declare t record; begin
  for t in select tablename from pg_tables where schemaname = 'public' loop
    execute format('alter table public.%I enable row level security', t.tablename);
    execute format('revoke all on public.%I from anon, authenticated', t.tablename);
  end loop;
end $$;

-- One example policy: a signed-in owner reads their own payments and nothing else.
create policy owner_reads_own_payments on payments
  for select to authenticated
  using (owner_id = auth.uid());
grant select on payments to authenticated;

-- Not decided here: who reads which dogs. A pedigree shows other owners'
-- dogs (sires, dams, ancestors), so dogs stay closed until that rule is
-- written with its own policy, or a view without owner details, and its test.
