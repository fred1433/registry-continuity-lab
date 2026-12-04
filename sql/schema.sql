-- Target schema for the fictional registry. Every table keeps the source
-- document id in legacy_id: it is the idempotence key of the migration and
-- the way back to the source during reconciliation.
create table owners (
  id                 uuid primary key,
  legacy_id          text not null unique,
  email              text unique,
  full_name          text,
  kennel_name        text,
  kennel_affix       text,
  kennel_approved    boolean,       -- null when the account has no kennel
  password_hash      text,          -- carried as is, never re-hashed
  sso_subject        text unique,   -- third-party sign-in identity
  stripe_customer_id text unique,   -- payment customer reference
  connected_account  text,          -- payout account reference, when the kennel has one
  currency           char(3) not null,
  pack_credits       integer not null default 0,   -- target only: written by payment events
  anonymised_at      timestamptz,
  created_at         timestamptz not null,
  check (anonymised_at is null or (email is null and full_name is null and password_hash is null and sso_subject is null))
);

create table litters (
  id          uuid primary key,
  legacy_id   text not null unique,
  breeder_id  uuid not null references owners(id),
  sire_id     uuid,
  dam_id      uuid,
  whelped_on  date not null,
  created_at  timestamptz not null
);

create table dogs (
  id               uuid primary key,
  legacy_id        text not null unique,
  reg_no           text not null unique,
  name             text not null,
  breed            text not null,
  sex              char(1) not null check (sex in ('M','F')),
  born_on          date not null,
  microchip        text unique,
  litter_id        uuid references litters(id),
  sire_id          uuid references dogs(id),
  dam_id           uuid references dogs(id),
  owner_id         uuid not null references owners(id),
  certificate_path text not null,
  created_at       timestamptz not null
);
alter table litters add foreign key (sire_id) references dogs(id);
alter table litters add foreign key (dam_id) references dogs(id);
create index on dogs(owner_id);

create table ownership_transfers (
  id             uuid primary key,
  legacy_key     text not null unique,     -- <dog legacy id>#<position>
  dog_id         uuid not null references dogs(id),
  seq            integer not null,
  from_owner     uuid not null references owners(id),
  to_owner       uuid not null references owners(id),
  transferred_at timestamptz not null,
  transfer_code  text not null unique,
  unique (dog_id, seq)
);

create table payments (
  id                uuid primary key,
  legacy_id         text not null unique,
  owner_id          uuid not null references owners(id),
  amount_minor      bigint not null check (amount_minor >= 0),
  currency          char(3) not null,
  purpose           text not null,
  provider_ref      text not null unique,
  connected_account text,
  reference         text,
  status            text not null,
  created_at        timestamptz not null
);

create table audit_events (
  id               uuid primary key,
  legacy_id        text not null unique,
  at               timestamptz not null,
  actor_id         uuid references owners(id),
  action           text not null,
  entity           text not null,
  entity_legacy_id text not null,
  meta             jsonb not null default '{}'
);

-- Old public links (printed certificates, QR codes) keep resolving.
create table legacy_links (
  legacy_path text primary key,
  new_path    text not null,
  dog_id      uuid not null references dogs(id)
);

-- Payment provider events already handled: a second delivery is ignored.
create table stripe_events (
  event_id    text primary key,
  type        text not null,
  received_at timestamptz not null default now()
);

-- Migration bookkeeping: one row per pass, written in the same transaction
-- as the batch it describes.
create table migration_checkpoints (
  pass       text primary key,
  last_key   text not null,
  rows_done  integer not null,
  batches    integer not null,
  updated_at timestamptz not null default now()
);
