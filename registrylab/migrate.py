"""Document store to Postgres, in resumable batches.

Each batch is read in _id order after the pass checkpoint, written with
INSERT ... ON CONFLICT (legacy_id) DO UPDATE, and the checkpoint moves in the
same transaction. A crash mid-batch rolls the whole batch back; a rerun starts
from the last committed checkpoint, and even without the checkpoint the
upserts cannot create a second copy of a row."""
import json
import os
import sys
import time
import uuid
from zoneinfo import ZoneInfo

from bson import ObjectId
from psycopg.types.json import Jsonb

from .services import mongo, pg

NS = uuid.UUID("6f1c2a0e-3b7d-4c55-9a51-0d6c2b9e7a11")
UK = ZoneInfo("Europe/London")


def uid(entity, key):
    return uuid.uuid5(NS, "%s:%s" % (entity, key))


def _uid_or_none(entity, key):
    return uid(entity, key) if key is not None else None


def _date(dt):
    """A date-only field is the calendar date a UK user typed, whether it was
    stored at midnight UTC or at midnight UK time (23:00 UTC in summer)."""
    return dt.astimezone(UK).date()


class Options:
    def __init__(self, fault_owner_dog=None, fault_kennel_owner=None, slow_pass=None, slow_ms=0):
        self.fault_owner_dog = fault_owner_dog
        self.fault_kennel_owner = fault_kennel_owner
        self.slow_pass = slow_pass
        self.slow_ms = slow_ms


def _owner_row(u, opts):
    k = u.get("kennel") or {}
    approved = k.get("approved")
    if opts.fault_kennel_owner is not None and u["_id"] == opts.fault_kennel_owner:
        approved = not approved                   # deliberate mapping fault for trial C, second case
    return (uid("owner", u["_id"]), str(u["_id"]), u.get("email"), u.get("fullName"), k.get("name"),
            k.get("affix"), approved, u.get("passwordHash"), u.get("ssoSubject"), u.get("stripeCustomerId"),
            u.get("connectedAccount"), u["currency"], u.get("anonymisedAt"), u["createdAt"])


def _litter_row(x):
    return (uid("litter", x["_id"]), str(x["_id"]), uid("owner", x["breederId"]), _date(x["whelpedOn"]),
            x["createdAt"])


def _dog_row(x, opts):
    owner = x["ownerId"]
    if opts.fault_owner_dog is not None and x["_id"] == opts.fault_owner_dog and len(x["transfers"]) >= 2:
        owner = x["transfers"][-2]["to"]          # deliberate mapping fault for trial C
    return (uid("dog", x["_id"]), str(x["_id"]), x["regNo"], x["name"], x["breed"], x["sex"], _date(x["dob"]),
            x.get("microchip"), _uid_or_none("litter", x.get("litterId")), uid("owner", owner),
            "/certificates/%s" % uid("dog", x["_id"]), x["createdAt"])


PASSES = [
    # name, source collection, sql, row builder(s) -> list of tuples
    ("owners", "users",
     """insert into owners (id, legacy_id, email, full_name, kennel_name, kennel_affix, kennel_approved,
        password_hash, sso_subject, stripe_customer_id, connected_account, currency, anonymised_at, created_at)
        values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (legacy_id) do update set email=excluded.email, full_name=excluded.full_name,
        kennel_name=excluded.kennel_name, kennel_affix=excluded.kennel_affix,
        kennel_approved=excluded.kennel_approved, password_hash=excluded.password_hash,
        sso_subject=excluded.sso_subject, stripe_customer_id=excluded.stripe_customer_id,
        connected_account=excluded.connected_account, currency=excluded.currency,
        anonymised_at=excluded.anonymised_at, created_at=excluded.created_at""",
     lambda d, o: [_owner_row(d, o)]),
    ("litters", "litters",
     """insert into litters (id, legacy_id, breeder_id, whelped_on, created_at) values (%s,%s,%s,%s,%s)
        on conflict (legacy_id) do update set breeder_id=excluded.breeder_id, whelped_on=excluded.whelped_on,
        created_at=excluded.created_at""",
     lambda d, o: [_litter_row(d)]),
    ("dogs", "dogs",
     """insert into dogs (id, legacy_id, reg_no, name, breed, sex, born_on, microchip, litter_id, owner_id,
        certificate_path, created_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (legacy_id) do update set reg_no=excluded.reg_no, name=excluded.name, breed=excluded.breed,
        sex=excluded.sex, born_on=excluded.born_on, microchip=excluded.microchip, litter_id=excluded.litter_id,
        owner_id=excluded.owner_id, certificate_path=excluded.certificate_path, created_at=excluded.created_at""",
     lambda d, o: [_dog_row(d, o)]),
    ("dog_parents", "dogs",
     "update dogs set sire_id = %s, dam_id = %s where legacy_id = %s",
     lambda d, o: [(_uid_or_none("dog", d.get("sireId")), _uid_or_none("dog", d.get("damId")), str(d["_id"]))]),
    ("litter_parents", "litters",
     "update litters set sire_id = %s, dam_id = %s where legacy_id = %s",
     lambda d, o: [(uid("dog", d["sireId"]), uid("dog", d["damId"]), str(d["_id"]))]),
    ("transfers", "dogs",
     """insert into ownership_transfers (id, legacy_key, dog_id, seq, from_owner, to_owner, transferred_at,
        transfer_code) values (%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (legacy_key) do update set from_owner=excluded.from_owner, to_owner=excluded.to_owner,
        transferred_at=excluded.transferred_at, transfer_code=excluded.transfer_code""",
     lambda d, o: [(uid("transfer", "%s#%d" % (d["_id"], i)), "%s#%d" % (d["_id"], i), uid("dog", d["_id"]), i + 1,
                    uid("owner", t["from"]), uid("owner", t["to"]), t["at"], t["code"])
                   for i, t in enumerate(d["transfers"])]),
    ("payments", "payments",
     """insert into payments (id, legacy_id, owner_id, amount_minor, currency, purpose, provider_ref,
        connected_account, reference, status, created_at) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        on conflict (legacy_id) do update set owner_id=excluded.owner_id, amount_minor=excluded.amount_minor,
        currency=excluded.currency, purpose=excluded.purpose, provider_ref=excluded.provider_ref,
        connected_account=excluded.connected_account, reference=excluded.reference, status=excluded.status,
        created_at=excluded.created_at""",
     lambda d, o: [(uid("payment", d["_id"]), str(d["_id"]), uid("owner", d["userId"]), d["amountMinor"],
                    d["currency"], d["purpose"], d["providerRef"], d.get("connectedAccount"), d.get("reference"),
                    d["status"], d["createdAt"])]),
    ("audit_events", "audit_log",
     """insert into audit_events (id, legacy_id, at, actor_id, action, entity, entity_legacy_id, meta)
        values (%s,%s,%s,%s,%s,%s,%s,%s) on conflict (legacy_id) do update set at=excluded.at,
        actor_id=excluded.actor_id, action=excluded.action, entity=excluded.entity,
        entity_legacy_id=excluded.entity_legacy_id, meta=excluded.meta""",
     lambda d, o: [(uid("audit", d["_id"]), str(d["_id"]), d["at"], _uid_or_none("owner", d.get("actorId")),
                    d["action"], d["entity"], str(d["entityId"]), Jsonb({}))]),
    ("legacy_links", "dogs",
     """insert into legacy_links (legacy_path, new_path, dog_id) values (%s,%s,%s)
        on conflict (legacy_path) do update set new_path=excluded.new_path, dog_id=excluded.dog_id""",
     lambda d, o: [(doc["path"], "/certificates/%s" % uid("dog", d["_id"]), uid("dog", d["_id"]))
                   for doc in d["documents"] if doc["kind"] == "certificate"]),
]


def run(cfg, opts=None, log=None):
    opts = opts or Options()
    log = log or (lambda line: None)
    db = mongo().registry
    size = cfg["run"]["batch_size"]
    summary = {"passes": [], "started": time.time()}
    with pg() as conn:
        for name, coll, sql, build in PASSES:
            t0 = time.perf_counter()
            row = conn.execute("select last_key, rows_done, batches from migration_checkpoints where pass=%s",
                               [name]).fetchone()
            conn.commit()
            last, rows_done, batches = (row if row else (None, 0, 0))
            resumed_from = last
            while True:
                query = {"_id": {"$gt": ObjectId(last)}} if last else {}
                docs = list(db[coll].find(query).sort("_id", 1).limit(size))
                if not docs:
                    break
                log("BATCH_START %s %d" % (name, batches + 1))
                with conn.transaction():
                    with conn.cursor() as cur:
                        rows = [r for d in docs for r in build(d, opts)]
                        if rows:
                            cur.executemany(sql, rows)
                        if opts.slow_pass == name and opts.slow_ms:
                            log("BATCH_WRITTEN %s %d %d" % (name, batches + 1, len(rows)))
                            time.sleep(opts.slow_ms * len(docs) / 1000)   # trial B: rows written, not committed
                        last = str(docs[-1]["_id"])
                        rows_done += len(docs)
                        batches += 1
                        cur.execute("""insert into migration_checkpoints (pass, last_key, rows_done, batches)
                                       values (%s,%s,%s,%s) on conflict (pass) do update set last_key=excluded.last_key,
                                       rows_done=excluded.rows_done, batches=excluded.batches, updated_at=now()""",
                                    [name, last, rows_done, batches])
                log("BATCH_COMMIT %s %d %d" % (name, batches, rows_done))
            summary["passes"].append({"pass": name, "source_docs": rows_done, "batches": batches,
                                      "resumed_from": resumed_from, "seconds": round(time.perf_counter() - t0, 3)})
    summary["seconds"] = round(time.time() - summary.pop("started"), 3)
    return summary


def worker(argv):
    """Entry used by trial B: runs the migration in a child process that can be killed."""
    from .config import load
    opts = Options(slow_pass=os.environ.get("LAB_SLOW_PASS"), slow_ms=int(os.environ.get("LAB_SLOW_MS", "0")))
    summary = run(load(), opts, log=lambda line: (print(line), sys.stdout.flush()))
    print("SUMMARY " + json.dumps(summary))
    sys.stdout.flush()
    return 0
