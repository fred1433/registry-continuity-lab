"""Reconciliation: the same business facts, read from both sides, normalised
the same way, then compared. Counts alone cannot see a dog attached to the
wrong owner; these facts can."""
import hashlib
import random
from collections import Counter, defaultdict

from .services import mongo, pg


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else ""


def _day(dt):
    return dt.strftime("%Y-%m-%d")


def _s(v):
    return "" if v is None else str(v)


def source_facts():
    db = mongo().registry
    users = list(db.users.find())
    dogs = list(db.dogs.find())
    f = {
        "owners": [(str(u["_id"]), _s(u.get("email")), _s(u.get("fullName")), _s(u.get("googleSub")),
                    _s(u.get("stripeCustomerId")), _s(u.get("passwordHash")), "1" if u.get("anonymisedAt") else "0")
                   for u in users],
        "dogs": [(str(x["_id"]), x["regNo"], x["name"], x["breed"], x["sex"], _day(x["dob"]), _s(x.get("microchip")),
                  _s(x.get("litterId"))) for x in dogs],
        "parentage": [(str(x["_id"]), _s(x.get("sireId")), _s(x.get("damId"))) for x in dogs],
        "current_owner": [(str(x["_id"]), str(x["ownerId"])) for x in dogs],
        "transfers": [(str(x["_id"]), str(i + 1), str(t["from"]), str(t["to"]), _iso(t["at"]), t["code"])
                      for x in dogs for i, t in enumerate(x["transfers"])],
        "litters": [(str(x["_id"]), str(x["breederId"]), str(x["sireId"]), str(x["damId"]), _day(x["whelpedOn"]))
                    for x in db.litters.find()],
        "payments": [(str(p["_id"]), str(p["userId"]), str(p["amountMinor"]), p["currency"], p["purpose"],
                      p["providerRef"], _s(p.get("connectedAccount")), _s(p.get("reference")), p["status"],
                      _iso(p["createdAt"])) for p in db.payments.find()],
        "audit": [(str(a["_id"]), _iso(a["at"]), _s(a.get("actorId")), a["action"], a["entity"], str(a["entityId"]))
                  for a in db.audit_log.find()],
        "certificate_links": [(doc["path"], str(x["_id"])) for x in dogs for doc in x["documents"]
                              if doc["kind"] == "certificate"],
    }
    return f


TARGET_SQL = {
    "owners": """select legacy_id, coalesce(email,''), coalesce(full_name,''), coalesce(google_sub,''),
                 coalesce(stripe_customer_id,''), coalesce(password_hash,''),
                 case when anonymised_at is null then '0' else '1' end from owners""",
    "dogs": """select d.legacy_id, d.reg_no, d.name, d.breed, d.sex, to_char(d.born_on,'YYYY-MM-DD'),
               coalesce(d.microchip,''), coalesce(l.legacy_id,'') from dogs d left join litters l on l.id=d.litter_id""",
    "parentage": """select d.legacy_id, coalesce(s.legacy_id,''), coalesce(m.legacy_id,'') from dogs d
                    left join dogs s on s.id=d.sire_id left join dogs m on m.id=d.dam_id""",
    "current_owner": "select d.legacy_id, o.legacy_id from dogs d join owners o on o.id=d.owner_id",
    "transfers": """select d.legacy_id, t.seq::text, f.legacy_id, o.legacy_id,
                    to_char(t.transferred_at at time zone 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"'), t.transfer_code
                    from ownership_transfers t join dogs d on d.id=t.dog_id join owners f on f.id=t.from_owner
                    join owners o on o.id=t.to_owner""",
    "litters": """select l.legacy_id, b.legacy_id, coalesce(s.legacy_id,''), coalesce(m.legacy_id,''),
                  to_char(l.whelped_on,'YYYY-MM-DD') from litters l join owners b on b.id=l.breeder_id
                  left join dogs s on s.id=l.sire_id left join dogs m on m.id=l.dam_id""",
    "payments": """select p.legacy_id, o.legacy_id, p.amount_minor::text, p.currency, p.purpose, p.provider_ref,
                   coalesce(p.connected_account,''), coalesce(p.reference,''), p.status,
                   to_char(p.created_at at time zone 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"')
                   from payments p join owners o on o.id=p.owner_id""",
    "audit": """select a.legacy_id, to_char(a.at at time zone 'UTC','YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                coalesce(o.legacy_id,''), a.action, a.entity, a.entity_legacy_id
                from audit_events a left join owners o on o.id=a.actor_id""",
    "certificate_links": "select k.legacy_path, d.legacy_id from legacy_links k join dogs d on d.id=k.dog_id",
}

LABELS = {
    "owners": ("owner", ["email", "name", "Google identity", "payment customer", "password hash", "anonymised"]),
    "dogs": ("dog", ["reg no", "name", "breed", "sex", "born", "microchip", "litter"]),
    "parentage": ("dog", ["sire", "dam"]),
    "current_owner": ("dog", ["current owner"]),
    "transfers": ("dog", ["seq", "from", "to", "date", "code"]),
    "litters": ("litter", ["breeder", "sire", "dam", "whelped"]),
    "payments": ("payment", ["owner", "amount", "currency", "purpose", "provider ref", "connected account",
                             "reference", "status", "date"]),
    "audit": ("audit event", ["date", "actor", "action", "entity", "entity id"]),
    "certificate_links": ("old link", ["dog"]),
}


def target_facts():
    with pg() as conn:
        return {k: [tuple(r) for r in conn.execute(q).fetchall()] for k, q in TARGET_SQL.items()}


def fingerprint(rows):
    h = hashlib.sha256()
    for r in sorted(rows):
        h.update(("\x1f".join(r) + "\n").encode())
    return h.hexdigest()


def _key(entity, row):
    return row[:2] if entity == "transfers" else row[:1]


def _diff(entity, src, tgt, names):
    a = defaultdict(list)
    b = defaultdict(list)
    for r in src:
        a[_key(entity, r)].append(r)
    for r in tgt:
        b[_key(entity, r)].append(r)
    out = []
    for k in sorted(set(a) | set(b)):
        if sorted(a.get(k, [])) == sorted(b.get(k, [])):
            continue
        sa, tb = a.get(k), b.get(k)
        if not sa or not tb:
            out.append({"key": k[0], "field": "row", "source": "present" if sa else "missing",
                        "target": "present" if tb else "missing"})
        else:
            klen = len(k)
            for i, (x, y) in enumerate(zip(sa[0][klen:], tb[0][klen:])):
                if x != y:
                    out.append({"key": k[0], "field": names[1][i + (klen - 1)] if entity == "transfers" else names[1][i],
                                "source": x, "target": y})
        if len(out) >= 5:
            break
    return out


def _check(cid, label, ok, source=None, target=None, detail="", diff=None):
    return {"id": cid, "label": label, "status": "pass" if ok else "fail", "source": source, "target": target,
            "detail": detail, "diff": diff or []}


def reconcile(cfg, src=None):
    src = src or source_facts()
    tgt = target_facts()
    checks = []
    fps = {}
    counts_ok = all(len(src[e]) == len(tgt[e]) for e in src)
    checks.append(_check("counts", "Record counts per business entity", counts_ok,
                         {e: len(src[e]) for e in src}, {e: len(tgt[e]) for e in tgt}))
    names = {r[0]: r[2] or "anonymised account" for r in src["owners"]}
    names.update({r[0]: "%s %s" % (r[1], r[2]) for r in src["dogs"]})

    def readable(diff):
        for d in diff:
            d["key"] = names.get(d["key"], d["key"])
            d["source"] = names.get(d["source"], d["source"])
            d["target"] = names.get(d["target"], d["target"])
        return diff
    for e in src:
        fs, ft = fingerprint(src[e]), fingerprint(tgt[e])
        fps[e] = {"source": fs, "target": ft}
        checks.append(_check("facts:" + e, "Business facts identical: " + e.replace("_", " "), fs == ft,
                             fs, ft, diff=[] if fs == ft else readable(_diff(e, src[e], tgt[e], LABELS[e]))))

    with pg() as conn:
        q = lambda sql: conn.execute(sql).fetchone()[0]
        orphans = q("""select (select count(*) from dogs d where (d.sire_id is not null and not exists (select 1 from dogs s where s.id=d.sire_id))
                              or (d.dam_id is not null and not exists (select 1 from dogs s where s.id=d.dam_id))
                              or not exists (select 1 from owners o where o.id=d.owner_id))
                     + (select count(*) from ownership_transfers t where not exists (select 1 from dogs d where d.id=t.dog_id))
                     + (select count(*) from payments p where not exists (select 1 from owners o where o.id=p.owner_id))
                     + (select count(*) from legacy_links k where not exists (select 1 from dogs d where d.id=k.dog_id))""")
        dups = q("""select (select count(*) from (select reg_no from dogs group by 1 having count(*)>1) x)
                  + (select count(*) from (select microchip from dogs where microchip is not null group by 1 having count(*)>1) x)
                  + (select count(*) from (select provider_ref from payments group by 1 having count(*)>1) x)
                  + (select count(*) from (select transfer_code from ownership_transfers group by 1 having count(*)>1) x)
                  + (select count(*) from (select legacy_id from audit_events group by 1 having count(*)>1) x)""")
        cycles = q("""with recursive edge(child, parent) as (
                        select id, sire_id from dogs where sire_id is not null
                        union all select id, dam_id from dogs where dam_id is not null),
                      walk(start, cur, path, cyc) as (
                        select id, id, array[id], false from dogs
                        union all
                        select w.start, e.parent, w.path || e.parent, e.parent = any(w.path)
                        from walk w join edge e on e.child = w.cur
                        where not w.cyc and cardinality(w.path) < 40)
                      select count(*) from walk where cyc""")
        sanity = q("""select count(*) from dogs d left join dogs s on s.id=d.sire_id left join dogs m on m.id=d.dam_id
                      where (s.id is not null and (s.sex<>'M' or s.born_on >= d.born_on))
                         or (m.id is not null and (m.sex<>'F' or m.born_on >= d.born_on))""")
        owner_vs_transfer = conn.execute("""select d.reg_no, o.full_name, lt.full_name from dogs d join owners o on o.id=d.owner_id
                      join lateral (select t.to_owner from ownership_transfers t where t.dog_id=d.id order by seq desc limit 1) l on true
                      join owners lt on lt.id=l.to_owner where l.to_owner <> d.owner_id""").fetchall()
        sums_t = dict((f"{c} {s}", int(v)) for c, s, v in conn.execute(
            "select currency, status, sum(amount_minor) from payments group by 1,2").fetchall())
        anon_bad = q("""select count(*) from owners where anonymised_at is not null
                        and (email is not null or full_name is not null or password_hash is not null or google_sub is not null)""")
        anon_links = q("""select count(*) from dogs d join dogs p on p.id in (d.sire_id, d.dam_id)
                          join owners o on o.id=p.owner_id where o.anonymised_at is not null""")
        audit_t = dict(conn.execute("select action, count(*) from audit_events group by 1").fetchall())

    checks.append(_check("orphans", "No reference left pointing at nothing", orphans == 0, None, orphans))
    checks.append(_check("duplicates", "No duplicate registration, microchip, payment, transfer or audit event",
                         dups == 0, None, dups))
    checks.append(_check("cycles", "No dog is its own ancestor", cycles == 0, None, cycles))
    checks.append(_check("pedigree", "Sires male, dams female, parents born before offspring", sanity == 0, None, sanity))
    checks.append(_check("owner_matches_last_transfer", "Current owner is the recipient of the last transfer",
                         not owner_vs_transfer, None, len(owner_vs_transfer),
                         diff=[{"key": r[0], "field": "current owner", "source": "last transfer to " + (r[2] or "?"),
                                "target": "owner set to " + (r[1] or "?")} for r in owner_vs_transfer[:5]]))
    sums_s = Counter()
    for p in src["payments"]:
        sums_s[f"{p[3]} {p[8]}"] += int(p[2])
    checks.append(_check("amounts", "Amounts per currency, never added across currencies",
                         dict(sums_s) == sums_t, dict(sorted(sums_s.items())), dict(sorted(sums_t.items()))))
    audit_s = Counter(a[3] for a in src["audit"])
    checks.append(_check("audit", "Audit history: every event, date and actor kept",
                         dict(audit_s) == audit_t and fps["audit"]["source"] == fps["audit"]["target"],
                         dict(sorted(audit_s.items())), dict(sorted(audit_t.items()))))
    anon_src = sum(1 for o in src["owners"] if o[6] == "1")
    checks.append(_check("anonymised", "Anonymised accounts stay anonymised; their dogs stay in the pedigree",
                         anon_bad == 0 and fps["parentage"]["source"] == fps["parentage"]["target"],
                         {"anonymised_accounts": anon_src}, {"personal_fields_found": anon_bad,
                                                             "pedigree_links_through_them": anon_links}))
    ident_s = (sum(1 for o in src["owners"] if o[3]), sum(1 for o in src["owners"] if o[4]))
    ident_t = (sum(1 for o in tgt["owners"] if o[3]), sum(1 for o in tgt["owners"] if o[4]))
    checks.append(_check("identities", "Each account keeps its Google identity and payment customer",
                         ident_s == ident_t and fps["owners"]["source"] == fps["owners"]["target"],
                         {"google": ident_s[0], "payment_customer": ident_s[1]},
                         {"google": ident_t[0], "payment_customer": ident_t[1]}))
    checks.append(sample_check(cfg, src, tgt))
    gate = "PASS" if all(c["status"] == "pass" for c in checks) else "BLOCKED"
    return {"gate": gate, "checks": checks, "fingerprints": fps,
            "blocked_by": [c["id"] for c in checks if c["status"] == "fail"]}


def sample_check(cfg, src, tgt):
    rng = random.Random(cfg["data"]["seed"] + 50)
    n = cfg["run"]["samples"]
    ids = sorted(r[0] for r in src["dogs"])
    picks = rng.sample(ids, min(n, len(ids)))
    idx = {}
    for side, facts in (("s", src), ("t", tgt)):
        for e in ("dogs", "parentage", "current_owner"):
            for r in facts[e]:
                idx[(side, e, r[0])] = r[1:]
        for r in facts["transfers"]:
            idx.setdefault((side, "transfers", r[0]), []).append(r[1:])
    bad = []
    fields = 0
    for k in picks:
        for e in ("dogs", "parentage", "current_owner", "transfers"):
            a, b = idx.get(("s", e, k)), idx.get(("t", e, k))
            if e == "transfers":
                a, b = sorted(a or []), sorted(b or [])
            fields += len(a) if e != "transfers" else sum(len(x) for x in a)
            if a != b:
                bad.append({"key": k, "field": e.replace("_", " "), "source": str(a), "target": str(b)})
    return _check("samples", "%d dogs drawn at random, compared field by field" % len(picks), not bad,
                  {"dogs": len(picks), "fields": fields}, {"mismatches": len(bad)}, diff=bad[:5])
