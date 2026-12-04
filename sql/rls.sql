-- One example policy: a signed-in owner reads their own dogs and nothing else.
alter table dogs enable row level security;
create policy owner_reads_own_dogs on dogs
  for select to authenticated
  using (owner_id = auth.uid());
grant usage on schema public to authenticated;
grant select on dogs to authenticated;
